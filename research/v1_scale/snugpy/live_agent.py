"""SnugPy agent as its own OS process (P1 live mode). One process = one persistent agent identity: it claims explore tasks from
the shared Mansio queue, runs multi-turn tool loops (`run_snugpy.agent_loop`), reads/writes the shared evidence store and claim
registry, and acks under its own fence. Model access is governed:
  * route allow-list (p1_matrix.route_error): exact ids, no fallback, refused routes stop the process before any call;
  * cross-process in-flight limiter (FileSlots, `live["limit"]` <= 2 in total over all agent processes);
  * Amendment 9 unpriced scientific Governor (no rate file or USD gate; token/call/time caps remain);
  * every non-200 counts toward a 429/5xx burst halt (3 within 60 s -> halt.flag, all agents stop); anomalous 200s (no usage)
    halt after 3 consecutive or 8 total; a failed call is raised to the loop, which RELEASES the task (never an empty ack).
Dry mode (`live["dry"]` is a dict) replaces the network by the deterministic fake model through the same governed path."""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.oracle_backend import SimBackend
from research.v1_scale.snugpy.p1_matrix import MAX_INFLIGHT_TOTAL, route_error
from research.v1_scale.snugpy.run_snugpy import Cfg, Emitter, FakeModel, FlagStop, SafeError, agent_loop
from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor
from research.v1_scale.stage_d.fileslots import FileSlots

MAX_TOKENS = 1024
BURST_N, BURST_WINDOW_S = 3, 60.0
HDR_TASK = re.compile(r"\[\[TASK id=(\S+) kind=\S+ arm=\S+ turn=(\d+)\]\]")


class Halt(Exception):
    pass


class ModelFailure(SafeError):
    pass


def check_live_cfg(live: dict) -> None:
    """Refuse bad routes/limiter or any priced config before any call."""
    if live.get("unpriced") is not True or live.get("usd_basis") != "unpriced_scientific" or live.get("price_file"):
        raise SystemExit("Amendment 9 requires explicit unpriced scientific config and forbids price files")
    cap = live.get("max_model_calls")
    if type(cap) is not int or cap < 1:
        raise SystemExit("a positive cross-process scientific model-call cap is required")
    for m in live["models"]:
        why = route_error(m)
        if why:
            raise SystemExit(why)
    if int(live.get("limit", MAX_INFLIGHT_TOTAL)) > MAX_INFLIGHT_TOTAL:
        raise SystemExit(f"in-flight limit {live.get('limit')} > {MAX_INFLIGHT_TOTAL}")


def dry_transport(cfg: Cfg, aid: str, dry: dict):
    """Fake network: FakeModel over the sim universe; optional scripted failures for the first N calls of this agent."""
    universe = SimBackend(seed=cfg.seed, baseline=cfg.baseline).universe()
    fm = FakeModel(universe, cfg.seed)
    n = {"calls": 0}

    def tr(model, text, max_tokens, timeout):
        n["calls"] += 1
        time.sleep(float(dry.get("latency", 0.0)))
        if dry.get("raise_with_env") and n["calls"] <= int(dry.get("raise_first", 2)):
            # test hook: what http.client raises for a header value ending in CR (its text quotes the value)
            raise ValueError("Invalid header value b'Bearer %s\\r'" % os.environ.get(dry["raise_with_env"], ""))
        if n["calls"] <= int(dry.get("fail_first", 0)):
            return int(dry.get("fail_status", 500)), None
        if dry.get("empty200_every") and n["calls"] % int(dry["empty200_every"]) == 0:
            return 200, {"id": "x", "error": {"type": "dry", "code": "empty"}}
        m = HDR_TASK.search(text)
        task, turn = (m.group(1), int(m.group(2))) if m else ("?", 1)
        r = fm(text, aid=aid, task=task, turn=turn)
        return 200, {"choices": [{"message": {"content": r["text"]}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": max(1, r["in"]), "completion_tokens": max(1, r["out"])}}

    return tr


def make_model(cfg: Cfg, aid: str, model_id: str, run: Path, live: dict, emit, transport):
    gov = Governor(live["ledger"], 0.0, {}, max_in_tokens=int(live.get("max_in_tokens", 60000)),
                   max_out_tokens=int(live.get("max_out_tokens", 20000)), unpriced=True)
    call_tickets = run / "call-tickets"
    call_tickets.mkdir(exist_ok=True)
    call_counter = call_tickets / "counter"
    limiter = FileSlots(run, int(live.get("limit", MAX_INFLIGHT_TOTAL)), "limiter")
    halt_flag, err_path = run / "halt.flag", run / "errors.jsonl"
    st = {"consec": 0, "anoms": 0, "tokens": 0}
    (run / "tokens").mkdir(exist_ok=True)
    tok_file = run / "tokens" / aid

    def record_error(status):
        with open(err_path, "a") as f:
            f.write(json.dumps({"t": time.time(), "agent": aid, "status": status}) + "\n")
        now, recent = time.time(), 0
        for ln in err_path.read_text().splitlines():
            try:
                recent += now - json.loads(ln)["t"] <= BURST_WINDOW_S
            except ValueError:
                pass
        if recent >= BURST_N:
            halt_flag.write_text("error_burst")
            emit(ev="halt", agent=aid, why="error_burst", recent=recent)
            raise Halt("error burst")

    def model(text: str, aid: str = aid, task: str = "", turn: int = 0) -> dict:
        if halt_flag.exists():
            raise Halt("halt flag")
        # Amendment 9: one atomic ticket per attempted model call, including failures.
        # The ticket is retained for audit; flock serializes the check-and-increment.
        import fcntl
        from research.v1_scale.snugpy.run_snugpy import CallBudgetReached
        with open(call_counter, "a+") as counter:
            fcntl.flock(counter, fcntl.LOCK_EX)
            counter.seek(0)
            used = int(counter.read().strip() or 0)
            if used >= int(live["max_model_calls"]):
                raise CallBudgetReached(f"scientific model-call cap {live['max_model_calls']} reached")
            ticket = call_tickets / f"{used + 1:012d}-{os.getpid()}"
            ticket.write_text(json.dumps({"agent": aid, "task": task, "turn": turn, "t": time.time()}))
            counter.seek(0)
            counter.truncate()
            counter.write(str(used + 1))
            counter.flush()
            os.fsync(counter.fileno())
        held = limiter.acquire()
        t0 = time.time()
        t1 = t0
        r, err = None, None
        try:
            r = governed_chat(gov, model_id, text, int(live.get("max_tokens", MAX_TOKENS)), f"{task}|t{turn}", transport,
                              timeout=float(live.get("timeout_s", 120.0)))
        except BudgetExceeded as e:
            halt_flag.write_text("budget")
            emit(ev="halt", agent=aid, why="budget", detail=str(e)[:80])
            raise Halt("budget") from e
        except Exception as e:  # noqa: BLE001 - transport/library error: class name ONLY (its text can quote the Authorization header)
            err = type(e).__name__
        finally:
            t1 = time.time()   # BEFORE the slot is released: a t1 taken after release overlaps the next holder's t0 and
            held.release()     # made the max_inflight check (G8) read 3 although the limiter never allowed more than 2
        if r is None:   # the governed path settled its ledger row in `finally`, so the call must be logged too (G7 compares them)
            emit(ev="model_call", agent=aid, task=task, turn=turn, model=model_id, t0=t0, t1=t1, lim_wait=held.waited_s,
                 status=None, n_in=None, n_out=None, reasoning=None, cached=None, usd=0.0,
                 usd_basis=live["usd_basis"], anomaly=None, error=err)
            record_error(0)
            raise ModelFailure(f"transport error {err}")
        emit(ev="model_call", agent=aid, task=task, turn=turn, model=model_id, t0=t0, t1=t1, lim_wait=held.waited_s,
             status=r["status"], n_in=r["in"], n_out=r["out"], reasoning=r.get("reasoning"), cached=r.get("cached"), usd=r["usd"],
             usd_basis=r.get("usd_basis", live["usd_basis"]), anomaly=r.get("anomaly"))
        if r["status"] != 200:
            record_error(r["status"])
            raise ModelFailure(f"status {r['status']}")
        if r.get("anomaly"):
            st["consec"] += 1
            st["anoms"] += 1
            if st["consec"] >= 3 or st["anoms"] >= 8:
                halt_flag.write_text("anomaly")
                emit(ev="halt", agent=aid, why="anomaly", consecutive=st["consec"], total=st["anoms"])
                raise Halt("anomaly")
            raise ModelFailure("anomalous 200")
        st["consec"] = 0
        st["tokens"] += (r["in"] or 0) + (r["out"] or 0)
        tok_file.write_text(str(st["tokens"]))
        return {"text": r["text"], "in": r["in"], "out": r["out"], "status": 200}

    return model


def verify_runtime(live: dict, run: Path, aid: str) -> dict:
    """The agent must run on the pinned Mansio runtime: the imported mansio_v1 resolves under cfg.live['mansio_repo'] and that
    checkout's HEAD is cfg.live['mansio_head']. The record goes to runtime.<aid>.json (the controller halts a cell on a mismatch)
    and into the agent_start event. A run without a pin (dry/offline) records the path only."""
    import subprocess
    import mansio_v1
    path = Path(mansio_v1.__file__).resolve()
    rec = {"agent": aid, "path": str(path), "repo": live.get("mansio_repo"), "head": None, "clean": None, "ok": True}
    if live.get("mansio_head"):
        repo = Path(live["mansio_repo"]).resolve()
        try:
            rec["head"] = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30,
                                         check=True).stdout.strip()
        except Exception:  # noqa: BLE001
            rec["head"] = None
        try:   # a dirty pinned tree (tracked edits OR untracked files, e.g. a shadowing module) is not the pinned runtime
            rec["clean"] = not subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True,
                                              timeout=60, check=True).stdout.strip()
        except Exception:  # noqa: BLE001
            rec["clean"] = False
        rec["ok"] = path.is_relative_to(repo) and rec["head"] == live["mansio_head"] and rec["clean"] is True
    (run / f"runtime.{aid}.json").write_text(json.dumps(rec))
    return rec


def ensure_leak_terms(cfg: Cfg) -> Cfg:
    """Amendment 7 (2026-12-24): the agent-readable cfg file no longer carries leak_terms (G5 scans that file), so the
    agent recomputes the SAME term set inside its own process from the committed P0 held-out record. The record path is
    a code constant (run_p1.P0_DIR), not config: no held-out name or checksum is written into the run directory."""
    if not cfg.leak_terms:
        dry = (cfg.live or {}).get("dry") or {}
        if dry.get("leak_terms"):
            # offline dry tests only (same injection pattern as fail_first/raise_with_env); a live run never has dry set
            cfg.leak_terms = tuple(dry["leak_terms"])
            return cfg
        from research.v1_scale.snugpy.p1_matrix import leak_terms
        from research.v1_scale.snugpy.run_p1 import P0_DIR
        cfg.leak_terms = tuple(leak_terms(P0_DIR / "heldout-record.txt"))
    return cfg


def main(cfg_path: str) -> None:
    ac = json.load(open(cfg_path))
    cfg = ensure_leak_terms(Cfg(**ac["cfg"]))
    live, run, aid = ac["live"], Path(ac["run_dir"]), ac["agent"]
    if os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") == "1" and socket.gethostname().split(".")[0] == "lambda10":
        raise SystemExit("MANSIO_ALLOW_LOCAL_SMOKE is refused on lambda10")
    check_live_cfg(live)
    emit = Emitter(run / "events.jsonl")
    if live.get("dry") is None:
        if os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") == "1":
            raise SystemExit("MANSIO_ALLOW_LOCAL_SMOKE must not be set for a live agent (review 03298f02)")
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("SnugPy P1 live agent")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise SystemExit("live P1 needs MANSIO_STAGE_D_APPROVAL=1")
    transport = dry_transport(cfg, aid, live["dry"]) if live.get("dry") is not None else http_transport
    model = make_model(cfg, aid, ac["model"], run, live, emit, transport)
    q = MailboxQueue(Path(ac["db"]), lease_ms=int(live.get("agent_lease_ms", 300000)))
    store = EvidenceStore(run / "store")
    rt = verify_runtime(live, run, aid)
    emit(ev="agent_start", agent=aid, pid=os.getpid(), model=ac["model"], dry=live.get("dry") is not None,
         mansio_path=rt["path"], mansio_head=rt["head"], runtime_ok=rt["ok"],
         unpriced=live["unpriced"], usd_basis=live["usd_basis"], max_model_calls=live["max_model_calls"])
    if not rt["ok"]:
        emit(ev="runtime_mismatch", agent=aid, path=rt["path"], head=rt["head"])
        raise SystemExit("agent runtime is not the pinned Mansio checkout")
    try:
        agent_loop(cfg, aid, ac["proj"], q, store, model, emit, FlagStop(run, ac["deadline"]), {"tokens": 0})
    finally:
        emit(ev="agent_exit", agent=aid, pid=os.getpid())


if __name__ == "__main__":
    main(sys.argv[1])
