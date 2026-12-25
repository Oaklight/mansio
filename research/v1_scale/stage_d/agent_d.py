"""Stage D agent process. One process per agent. A failed model call releases the task (never an empty ack); the
anomaly halt follows agent_c (3 consecutive or 8 total); a shared in-flight limiter bounds model requests; a 429/5xx
burst (3 within 60 s) halts the whole run through a flag file. Integrate/release tasks run no model call: the agent
only blocks on the oracle."""

from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_d import spec as S
from research.v1_scale.stage_d.checkpoint import CheckpointStore, fingerprint
from research.v1_scale.stage_d.fileslots import FileSlots
from research.v1_scale.stage_d.oracle import Oracle
from research.v1_scale.stage_d.store import Store
from research.v1_scale.stage_d.tools import Workspace, parse_tool

MAX_TOKENS = 2048
GATES = "_gates"
PROTOCOL = ("Reply with exactly ONE tool call per turn, as a fenced block:\n```tool\n"
            '{"tool": "<name>", "args": {...}}\n```\n'
            "Tools: list(), read_file(path), write_file(path, content), run_lint(), run_public_tests() (limited runs), "
            "submit(). Only the package module may be written. Call submit() when the module is final.")


class Halt(Exception):
    pass


class ModelFailure(Exception):
    pass


def build_prompt(pset, pkg, task_id, unit, kind, attempt, upstream, feedback, memory, transcript, max_public) -> str:
    parts = [f"[[TASK id={task_id} unit={unit} kind={kind} pkg={pkg.gid} attempt={attempt}]]",
             "You are a software engineer agent working in a sandboxed workspace.", PROTOCOL,
             f"You may run the public tests at most {max_public} times.", "SPEC:", S.spec_text(pset, pkg)]
    if kind == "adapter":
        parts.append("This package passed its own tests but deviates on cross-package contract inputs "
                     "(duplicate keys, empty lists, large values). Fix the deviation without changing the interface.")
    if upstream:
        parts.append("UPSTREAM RECORDS (typed, verified):")
        parts += [json.dumps(u, sort_keys=True) for u in upstream]
    if feedback:
        parts.append("FEEDBACK FROM THE PREVIOUS ATTEMPT: " + json.dumps(feedback, sort_keys=True))
    if memory:
        parts.append("MEMORY OF EARLIER TASKS (cumulative arm): " + memory)
    parts.append("TRANSCRIPT:")
    parts += transcript
    return "\n".join(parts)


def main(cfg_path: str) -> None:
    cfg = json.load(open(cfg_path))
    pset = S.build(**cfg["spec"])
    aid, model = cfg["agent"], cfg["model"]
    run = Path(cfg["run_dir"])
    log = open(cfg["log"], "a", buffering=1)

    def emit(**kw):
        kw.setdefault("agent", aid)
        kw.setdefault("t", time.time())
        log.write(json.dumps(kw) + "\n")

    q = MailboxQueue(Path(cfg["db"]), lease_ms=cfg["lease_ms"])
    store = Store(cfg["store"])
    unpriced = bool(cfg.get("unpriced")) or not cfg.get("price_file")
    prices = {} if unpriced else load_prices(
        cfg["price_file"], [model], require_verified=not cfg["estimated_rates"]
    )
    gov = Governor(cfg["ledger"], cfg["cap_usd"], prices, max_in_tokens=cfg["max_in_tokens"],
                   max_out_tokens=cfg["max_out_tokens"], unpriced=unpriced)
    if cfg.get("dry") is not None:
        from research.v1_scale.stage_d import dry
        transport = dry.make_transport(pset, cfg["dry"], run / "dry")
    else:
        transport = http_transport
    slots = FileSlots(run, cfg["oracle_slots"], "oracle")
    limiter = FileSlots(run, cfg["limit"], "limiter") if cfg.get("limit") else None
    oracle = Oracle(pset, slots, limit_s=cfg["oracle_limit_s"], cost_reps=cfg["cost_reps"], emit=emit, agent=aid,
                    require_isolation=cfg.get("dry") is None)
    halt_flag, stop_flag, err_path = run / "halt.flag", run / "stop.flag", run / "errors.jsonl"
    ro = sqlite3.connect(cfg["db"], isolation_level=None, timeout=5)
    st = {"consec": 0, "anoms": 0, "errs": 0}
    memory: list[str] = []

    def record_error(status):
        with open(err_path, "a") as f:
            f.write(json.dumps({"t": time.time(), "agent": aid, "status": status}) + "\n")
        now = time.time()
        recent = 0
        for ln in err_path.read_text().splitlines():
            try:
                if now - json.loads(ln)["t"] <= 60:
                    recent += 1
            except ValueError:
                pass
        if recent >= 3:
            halt_flag.write_text("error_burst")
            emit(ev="halt", why="error_burst", recent=recent)
            raise Halt("error burst")

    def call_model(text, tag):
        if halt_flag.exists():
            raise Halt("halt flag")
        held = limiter.acquire() if limiter else None
        t0 = time.time()
        r, err = None, None
        try:
            r = governed_chat(gov, model, text, cfg.get("max_tokens", MAX_TOKENS), tag, transport)
        except BudgetExceeded:
            raise
        except Exception as e:  # noqa: BLE001 - class name ONLY: an http.client ValueError can quote the Authorization header
            err = type(e).__name__
        finally:
            if held:
                held.release()
        if r is None:   # the governed path already settled its ledger row, so the call is logged as well
            emit(ev="call", task=tag.split("|")[0], tag=tag, model=model, t0=t0, t1=time.time(),
                 lim_wait=held.waited_s if held else 0.0, status=None, n_in=None, n_out=None, usd=0.0, error=err)
            record_error(0)
            raise ModelFailure(f"transport error {err}")
        emit(ev="call", task=tag.split("|")[0], tag=tag, model=model, t0=t0, t1=time.time(), lim_wait=held.waited_s if held else 0.0,
             status=r["status"], n_in=r["in"], n_out=r["out"], usd=r["usd"], anomaly=r.get("anomaly"))
        s = r["status"]
        if s != 200:   # every non-200 (None, 3xx, 4xx incl. 400/401/403/404, 429, 5xx) counts toward the burst halt
            st["errs"] += 1
            record_error(s)
            raise ModelFailure(f"status {s}")
        if r.get("anomaly"):
            st["consec"] += 1
            st["anoms"] += 1
            if st["consec"] >= 3 or st["anoms"] >= 8:
                emit(ev="anomaly_halt", consecutive=st["consec"], total=st["anoms"])
                halt_flag.write_text("anomaly")
                raise Halt("anomaly")
            raise ModelFailure("anomalous 200")
        st["consec"] = 0
        st["errs"] = 0
        if s != 200:
            raise ModelFailure(f"status {s}")
        return r

    def gate_result(rid):
        m = q._mbox().get(rid)
        return json.loads(m.result) if m is not None and m.status == "acked" and m.result else None

    def solve(task_id, payload, pkg, accepted, upstream, queue_attempt: int, fence: int) -> dict:
        kind, attempt = payload["kind"], payload["attempt"]
        claim = {"attempt": queue_attempt, "fence": fence}
        accepted_fp = {module: hashlib.sha256(code.encode()).hexdigest()
                       for module, code in sorted(accepted.items())}
        fp = fingerprint({"task": task_id, "unit": payload["unit"], "kind": kind, "target": payload["target"],
                          "attempt": attempt, "spec": S.spec_text(pset, pkg), "accepted": accepted_fp,
                          "prev": payload.get("prev"), "max_public": cfg["max_public"], "max_turns": cfg["max_turns"]})
        checkpoints = CheckpointStore(run / "checkpoints")
        saved = checkpoints.load(task_id, fp, claim)
        extra_files = saved.get("files", {}) if saved else {}
        if saved and (not isinstance(extra_files, dict)
                      or set(extra_files) - {"SPEC.md", f"{pkg.module}.py"}
                      or not all(isinstance(v, str) for v in extra_files.values())):
            raise ValueError("checkpoint contains unexpected writable paths")
        ws = Workspace(pset, pkg.gid, accepted, oracle, task_id, max_public=cfg["max_public"], extra_files=extra_files)
        ws.files["SPEC.md"] = S.spec_text(pset, pkg)  # SPEC is read-only, never restored from writable state
        transcript: list[str] = []
        proto, first_turn = 0, 1
        if saved:
            transcript = saved["transcript"]
            scalar_fields = ("proto", "turn", "written", "submitted", "public_runs")
            if (not isinstance(transcript, list) or not all(isinstance(x, str) for x in transcript)
                    or len(transcript) > 2 * cfg["max_turns"]
                    or any(field not in saved for field in scalar_fields)
                    or not isinstance(saved["proto"], int) or isinstance(saved["proto"], bool)
                    or not isinstance(saved["turn"], int) or isinstance(saved["turn"], bool)
                    or not isinstance(saved["written"], bool) or not isinstance(saved["submitted"], bool)
                    or not isinstance(saved["public_runs"], int) or isinstance(saved["public_runs"], bool)):
                raise ValueError("checkpoint transcript/scalar state is invalid")
            proto, first_turn = saved["proto"], saved["turn"] + 1
            ws.written, ws.submitted = saved["written"], saved["submitted"]
            ws.public_runs, ws.last_public = saved["public_runs"], saved.get("last_public")
            if (not 0 <= proto <= 2 or not 1 <= first_turn <= cfg["max_turns"] + 1
                    or not 0 <= ws.public_runs <= cfg["max_public"]
                    or (ws.last_public is not None and not isinstance(ws.last_public, dict))):
                raise ValueError("checkpoint turn/public-test bounds are invalid")
            emit(ev="checkpoint", action="load", task=task_id, turn=first_turn - 1,
                 queue_attempt=queue_attempt, fence=fence)
            # One bounded model-contact call per reclaim proves the resumer participated. Its tool is deliberately
            # NOT executed: restored post-turn state is retained and no public-test/write side effect is repeated.
            resume_text = build_prompt(pset, pkg, task_id, payload["unit"], kind, attempt, upstream,
                                       payload.get("prev"), " | ".join(memory[-6:]) if cfg.get("cumulative") else "",
                                       transcript, cfg["max_public"])
            call_model(resume_text, f"{task_id}|resume")
            emit(ev="checkpoint", action="resume_call", task=task_id, queue_attempt=queue_attempt, fence=fence)
            adopted = checkpoints.save(task_id, fp, saved, claim, adopt=True)
            emit(ev="checkpoint", action="adopt", checkpoint=adopted, task=task_id,
                 queue_attempt=queue_attempt, fence=fence)
            if ws.submitted:
                return {"code": ws.code, "turns": len(transcript), "ws": ws}

        def save_checkpoint(turn: int) -> None:
            digest = checkpoints.save(task_id, fp, {"files": ws.files, "transcript": transcript, "proto": proto,
                                                    "turn": turn, "written": ws.written, "submitted": ws.submitted,
                                                    "public_runs": ws.public_runs, "last_public": ws.last_public}, claim)
            emit(ev="checkpoint", action="save", checkpoint=digest, task=task_id, turn=turn,
                 queue_attempt=queue_attempt, fence=fence)

        for turn in range(first_turn, cfg["max_turns"] + 1):
            text = build_prompt(pset, pkg, task_id, payload["unit"], kind, attempt, upstream, payload.get("prev"),
                                " | ".join(memory[-6:]) if cfg.get("cumulative") else "", transcript, cfg["max_public"])
            r = call_model(text, f"{task_id}|t{turn}")
            tool = parse_tool(r["text"])
            if tool is None:
                proto += 1
                transcript.append(f"[turn {turn}] protocol error: no valid tool call")
                if proto >= 2:
                    break
                save_checkpoint(turn)
                continue
            t0 = time.time()
            res = ws.call(*tool)
            emit(ev="tool", task=task_id, tool=tool[0], t0=t0, t1=time.time())
            transcript.append(f"[turn {turn}] tool {tool[0]} -> {res}")
            save_checkpoint(turn)
            if ws.submitted:
                break
        # Expected failures/releases and successful ACKs close in main. Unexpected exceptions/SIGKILL leave the last
        # atomic checkpoint; oracle verification happens before any normal close.
        return {"code": ws.code if ws.written else None, "turns": len(transcript), "ws": ws}

    def close_checkpoint(task_id: str, attempt: int, fence: int) -> None:
        closed = CheckpointStore(run / "checkpoints").close(task_id, {"attempt": attempt, "fence": fence})
        if closed:
            emit(ev="checkpoint", action="close", task=task_id, queue_attempt=attempt, fence=fence)
        elif closed is None:
            emit(ev="checkpoint", action="close_skipped_stale", task=task_id, queue_attempt=attempt, fence=fence)


    def result_for(task_id, payload, got) -> dict:
        kind, unit_id, target, attempt = payload["kind"], payload["unit"], payload["target"], payload["attempt"]
        unit = pset.unit(unit_id)
        pkg = pset.pkgs[target]
        gates = {rid: gate_result(rid) for rid in got.requires if rid.startswith("g.")}
        base = {"unit": unit_id, "kind": kind, "attempt": attempt, "target": target}
        if any(g is None or g.get("verdict") != "verified" for g in gates.values()):
            return {**base, "verdict": "blocked", "cls": "upstream", "public_ok": None}
        if kind in ("int", "release"):
            accepted = store.accepted(pset, pset.closure(target))
            v = oracle.verify_contract(unit, accepted, task_id)
            res = {**base, "verdict": "verified" if v["ok"] else "failed", "cls": v["cls"], "culprit": v["culprit"],
                   "detail": v["detail"], "public_ok": None}
            if not v["ok"] and (v["cls"] == "timeout" or random.Random(f"{cfg['audit_seed']}:{task_id}").random() < cfg["audit_frac"]):
                if v["status"] != "precheck":
                    a = oracle.verify_contract(unit, accepted, task_id, limit_s=cfg["oracle_limit_s"] * 5, queued=False)
                    emit(ev="audit", task=task_id, orig=v["cls"], rerun_ok=a["ok"], rerun_cls=a["cls"])
            return res
        upstream = [g for g in gates.values()]
        acc = store.accepted(pset, [g for g in pset.closure(target) if g != target])
        sol = solve(task_id, payload, pkg, acc, upstream, got.claim.attempt, got.fence)
        code = sol["code"]
        if not code:
            return {**base, "verdict": "failed", "cls": "no_submission", "public_ok": None, "turns": sol["turns"]}
        pub = oracle.run_public(target, code, acc, task_id)
        v = oracle.verify_unit(target, code, acc, task_id, extra_contract=(kind == "adapter"))
        res = {**base, "verdict": "verified" if v["ok"] else "failed", "cls": v["cls"], "detail": v["detail"],
               "public_ok": pub["ok"], "turns": sol["turns"]}
        if v["ok"]:
            h, dup = store.put(code)
            res.update(hash=h, dup=dup, module=pkg.module, func=pkg.func, sig=S.signature(pkg),
                       public={"n": pub["n"], "ok": pub["ok"]})
        elif v["status"] != "precheck" and (v["cls"] == "timeout" or random.Random(f"{cfg['audit_seed']}:{task_id}").random() < cfg["audit_frac"]):
            a = oracle.verify_unit(target, code, acc, task_id, limit_s=cfg["oracle_limit_s"] * 5, queued=False,
                                   extra_contract=(kind == "adapter"))
            emit(ev="audit", task=task_id, orig=v["cls"], rerun_ok=a["ok"], rerun_cls=a["cls"])
        if cfg.get("cumulative"):
            memory.append(f"{unit_id}:{res['verdict']}")
        return res

    allowed = cfg["allowed"]
    rot = 0
    idle_t0 = None
    emit(ev="agent_start", pid=os.getpid(), allowed=allowed, model=model)
    try:
        while time.time() < cfg["deadline"] and not stop_flag.exists() and not halt_flag.exists():
            order = [allowed[0]] + allowed[1:] if cfg["policy"] == "home" else allowed[rot:] + allowed[:rot]
            got = None
            for pn in order:
                got = q.claim(aid, pn)
                if got:
                    if cfg["policy"] != "home":
                        rot = (allowed.index(pn) + 1) % len(allowed)
                    break
            if not got:
                if idle_t0 is None:
                    idle_t0 = time.time()
                time.sleep(cfg["poll_s"])
                continue
            if idle_t0 is not None:
                try:
                    waiting = ro.execute("SELECT count(*) FROM mailbox_messages WHERE status IN ('pending','claimed') "
                                         "AND recipient != ?", (GATES,)).fetchone()[0] > 1
                except sqlite3.OperationalError:
                    waiting = True
                emit(ev="idle", t0=idle_t0, t1=time.time(), waiting=waiting)
                idle_t0 = None
            task_id = got.id
            emit(ev="claim", task=task_id, proj=got.project_id, attempt=got.claim.attempt, fence=got.fence)
            try:
                res = result_for(task_id, got.payload, got)
            except BudgetExceeded as exc:
                emit(ev="budget", why=str(exc)[:100])
                q.release(aid, task_id, claim=got.claim)
                close_checkpoint(task_id, got.claim.attempt, got.fence)
                emit(ev="release", task=task_id, why="budget")
                break
            except ModelFailure as exc:
                q.release(aid, task_id, claim=got.claim)
                close_checkpoint(task_id, got.claim.attempt, got.fence)
                emit(ev="release", task=task_id, why=str(exc)[:60])
                time.sleep(min(30.0, cfg["backoff_s"] * (2 ** min(st["errs"], 4))))
                continue
            except Halt as exc:
                try:
                    q.release(aid, task_id, claim=got.claim)
                except PermissionError:
                    pass  # a newer claimant owns any checkpoint now
                else:
                    close_checkpoint(task_id, got.claim.attempt, got.fence)
                emit(ev="release", task=task_id, why=f"halt:{exc}")
                break
            emit(ev="verdict", task=task_id, unit=res["unit"], kind=res["kind"], verdict=res["verdict"], cls=res.get("cls"),
                 hash=res.get("hash"), dup=res.get("dup", False), public_ok=res.get("public_ok"))
            try:
                q.done(aid, task_id, json.dumps(res, sort_keys=True), claim=got.claim)
            except PermissionError as exc:
                emit(ev="ack", task=task_id, ok=False, why=str(exc)[:80])  # leave checkpoint for the current claimant
            else:
                close_checkpoint(task_id, got.claim.attempt, got.fence)
                emit(ev="ack", task=task_id, ok=True)
    finally:
        if idle_t0 is not None:
            emit(ev="idle", t0=idle_t0, t1=time.time(), waiting=False)
        emit(ev="agent_exit", pid=os.getpid())


if __name__ == "__main__":
    main(sys.argv[1])
