"""Scripted fake model for offline/dry runs (no network). Solves from the reference source with configurable
mutations so that repair (R1) and adapter (R2) paths and multi-turn tool use are exercised.

inject = {"<gid>": ["edge", None, ...]}  mutation per attempt index (None/missing = correct)
         {"adapter:<gid>": [...]} for adapter attempts;  "p_wrong": float, "p_kinds": [...], "seed": int
fail_calls = {"<task_id>": n}  first n calls for that task answer HTTP `fail_status` (default 500; cross-process marker files)
empty200 = N  first N calls answer 200 without usage
latency = seconds per call"""

from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

from research.v1_scale.stage_d import spec as S

HDR = re.compile(r"\[\[TASK id=(\S+) unit=(\S+) kind=(\S+) pkg=(\S+) attempt=(\d+)\]\]")


def _count(wd: Path, name: str) -> int:
    p = wd / name
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
    return n


def make_transport(pset: S.ProjectSet, cfg: dict, wd: Path):
    inj = cfg.get("inject", {})
    wd = Path(wd)
    wd.mkdir(parents=True, exist_ok=True)

    def mutation(task_id, kind, gid, attempt):
        key = f"adapter:{gid}" if kind == "adapter" else gid
        lst = inj.get(key, [])
        if attempt < len(lst):
            return lst[attempt]
        if kind == "impl" and attempt == 0 and cfg.get("p_wrong", 0) > 0:
            rng = random.Random(f"{cfg.get('seed', 0)}:{task_id}")
            if rng.random() < cfg["p_wrong"]:
                return rng.choice(cfg.get("p_kinds", ["wrong_hidden"]))
        return None

    def tr(model, text, max_tokens, timeout):
        time.sleep(cfg.get("latency", 0.01))
        m = HDR.search(text)
        if not m:
            return 200, {"choices": [{"message": {"content": "no header"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": len(text) // 4, "completion_tokens": 3}}
        task_id, kind, gid, attempt = m.group(1), m.group(3), m.group(4), int(m.group(5))
        ne = cfg.get("empty200", 0)
        if ne and _count(wd, "empty200-count") < ne:
            return 200, {"id": "x", "error": {"type": "dry_test", "code": "empty"}}
        nf = cfg.get("fail_calls", {}).get(task_id, 0)
        if nf and _count(wd, "fails-" + task_id) < nf:
            return int(cfg.get("fail_status", 500)), None
        if cfg.get("record"):
            with open(wd / "prompts.jsonl", "a") as f:
                f.write(json.dumps({"task": task_id, "has_memory": "MEMORY OF EARLIER" in text,
                                    "n_chars": len(text), "n_turn_lines": text.count("\n[turn ")}) + "\n")
        pkg = pset.pkgs[gid]
        mut = mutation(task_id, kind, gid, attempt)
        tx = text.split("TRANSCRIPT:", 1)[-1] if "TRANSCRIPT:" in text else ""
        turns = [ln for ln in tx.splitlines() if ln.startswith("[turn")]
        last = turns[-1] if turns else ""
        writes = sum(1 for ln in turns if "tool write_file" in ln)

        def write(mu):
            return {"tool": "write_file", "args": {"path": f"{pkg.module}.py", "content": S.pkg_source(pset, pkg, mu)}}

        if not turns:
            call = write(mut)
        elif "tool write_file" in last:
            call = {"tool": "run_lint", "args": {}}
        elif "tool run_lint" in last:
            call = write(None) if ("lint: FAIL" in last and writes == 1) else {"tool": "run_public_tests", "args": {}}
        elif "tool run_public_tests" in last:
            call = write(None) if ("public: FAIL" in last and writes == 1) else {"tool": "submit", "args": {}}
        else:
            call = {"tool": "submit", "args": {}}
        body = "```tool\n" + json.dumps(call) + "\n```"
        return 200, {"choices": [{"message": {"content": body}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": len(text) // 4, "completion_tokens": max(1, len(body) // 4)}}

    return tr
