"""SnugPy agent as its own OS process (P1 live mode). One process = one persistent agent identity: it claims explore tasks from
the shared Mansio queue, runs multi-turn tool loops (`run_snugpy.agent_loop`), reads/writes the shared evidence store and claim
registry, and acks under its own fence. Model access is governed:
  * route allow-list (p1_matrix.route_error): exact ids, no fallback, refused routes stop the process before any call;
  * cross-process in-flight limiter (FileSlots, `live["limit"]` <= 2 in total over all agent processes);
  * Governor ledger (zero-rate free routes only: any route with a non-zero price is refused);
  * every non-200 counts toward a 429/5xx burst halt (3 within 60 s -> halt.flag, all agents stop); anomalous 200s (no usage)
    halt after 3 consecutive or 8 total; a failed call is raised to the loop, which RELEASES the task (never an empty ack).
Dry mode (`live["dry"]` is a dict) replaces the network by the deterministic fake model through the same governed path."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.oracle_backend import SimBackend
from research.v1_scale.snugpy.p1_matrix import MAX_INFLIGHT_TOTAL, route_error
from research.v1_scale.snugpy.run_snugpy import Cfg, Emitter, FakeModel, FlagStop, agent_loop
from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_d.fileslots import FileSlots

MAX_TOKENS = 1024
BURST_N, BURST_WINDOW_S = 3, 60.0
HDR_TASK = re.compile(r"\[\[TASK id=(\S+) kind=\S+ arm=\S+ turn=(\d+)\]\]")


class Halt(Exception):
    pass


class ModelFailure(Exception):
    pass


def check_live_cfg(live: dict) -> None:
    """Refuse before any call: bad routes, a limiter above the total cap, a non-free price."""
    for m in live["models"]:
        why = route_error(m)
        if why:
            raise SystemExit(why)
    if int(live.get("limit", MAX_INFLIGHT_TOTAL)) > MAX_INFLIGHT_TOTAL:
        raise SystemExit(f"in-flight limit {live.get('limit')} > {MAX_INFLIGHT_TOTAL}")


def free_prices(price_file: str, models: list[str]) -> dict:
    prices = load_prices(price_file, sorted(set(models)), require_verified=False)
    for m, p in prices.items():
        if p.in_per_mtok or p.out_per_mtok or p.cached_in_per_mtok:
            raise SystemExit(f"route {m} has a non-zero price: P1 uses free routes only")
    return prices


def dry_transport(cfg: Cfg, aid: str, dry: dict):
    """Fake network: FakeModel over the sim universe; optional scripted failures for the first N calls of this agent."""
    universe = SimBackend(seed=cfg.seed, baseline=cfg.baseline).universe()
    fm = FakeModel(universe, cfg.seed)
    n = {"calls": 0}

    def tr(model, text, max_tokens, timeout):
        n["calls"] += 1
        time.sleep(float(dry.get("latency", 0.0)))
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
    prices = free_prices(live["price_file"], [model_id])
    gov = Governor(live["ledger"], float(live.get("cap_usd", 0.01)), prices, max_in_tokens=int(live.get("max_in_tokens", 60000)),
                   max_out_tokens=int(live.get("max_out_tokens", 20000)))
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
        held = limiter.acquire()
        t0 = time.time()
        try:
            r = governed_chat(gov, model_id, text, int(live.get("max_tokens", MAX_TOKENS)), f"{task}|t{turn}", transport,
                              timeout=float(live.get("timeout_s", 120.0)))
        except BudgetExceeded as e:
            halt_flag.write_text("budget")
            emit(ev="halt", agent=aid, why="budget", detail=str(e)[:80])
            raise Halt("budget") from e
        finally:
            held.release()
        emit(ev="model_call", agent=aid, task=task, turn=turn, model=model_id, t0=t0, t1=time.time(), lim_wait=held.waited_s,
             status=r["status"], n_in=r["in"], n_out=r["out"], usd=r["usd"], anomaly=r.get("anomaly"))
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


def main(cfg_path: str) -> None:
    ac = json.load(open(cfg_path))
    cfg = Cfg(**ac["cfg"])
    live, run, aid = ac["live"], Path(ac["run_dir"]), ac["agent"]
    check_live_cfg(live)
    emit = Emitter(run / "events.jsonl")
    if live.get("dry") is None and os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") != "1":
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("SnugPy P1 live agent")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise SystemExit("live P1 needs MANSIO_STAGE_D_APPROVAL=1")
    transport = dry_transport(cfg, aid, live["dry"]) if live.get("dry") is not None else http_transport
    model = make_model(cfg, aid, ac["model"], run, live, emit, transport)
    q = MailboxQueue(Path(ac["db"]), lease_ms=int(live.get("agent_lease_ms", 120000)))
    store = EvidenceStore(run / "store")
    emit(ev="agent_start", agent=aid, pid=os.getpid(), model=ac["model"], dry=live.get("dry") is not None)
    try:
        agent_loop(cfg, aid, ac["proj"], q, store, model, emit, FlagStop(run, ac["deadline"]), {"tokens": 0})
    finally:
        emit(ev="agent_exit", agent=aid, pid=os.getpid())


if __name__ == "__main__":
    main(sys.argv[1])
