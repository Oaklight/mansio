"""Offline transport for dry tests: returns reference solutions with synthetic usage. No network."""

from __future__ import annotations

import inspect
import re

from research.v1_scale.stage_c import workload as W


def solution_src(job: int, stage: int, c: dict) -> str:
    base = {0: W.ref_parse, 1: W.ref_normalize, 2: W.ref_summarize, 3: W.ref_report}
    names = {0: "parse", 1: "normalize", 2: "summarize", 3: "report"}
    out = ["import re", ""]
    for s in range(stage + 1) if stage == 3 else [stage]:
        src = inspect.getsource(base[s])
        src = src.replace(f"def ref_{names[s]}(", f"def j{job}_{names[s]}__full(")
        src = re.sub(r"ref_(parse|normalize|summarize)\(", lambda m: f"j{job}_{m.group(1)}__full(", src)
        out.append(src)
    return "\n".join(out)


def fake_transport(model, text, max_tokens, timeout):
    m = re.search(r"Write `j(\d+)_(\w+)\(", text)
    job, fn = int(m.group(1)), m.group(2)
    stage = {"parse": 0, "normalize": 1, "summarize": 2, "report": 3}[fn]
    c = W.consts(job, 20261222)
    if stage == 3:
        src = _full(job, c)
    elif stage == 2:
        src = f"def j{job}_summarize(recs):\n    return j{job}_summarize__full(recs, {c['T']}, {c['D']})\n"
        src = solution_src(job, 2, c) + "\n" + src
    else:
        src = solution_src(job, stage, c)
        src += f"\ndef j{job}_{fn}(x):\n    return j{job}_{fn}__full(x)\n"
    body = f"```python\n{src}\n```"
    return 200, {"choices": [{"message": {"content": body}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": len(text) // 4, "completion_tokens": len(body) // 4}}


def _full(job, c):
    parts = [solution_src(job, 0, c), solution_src(job, 1, c), solution_src(job, 2, c)]
    parts.append(
        f"def j{job}_parse(x):\n    return j{job}_parse__full(x)\n"
        f"def j{job}_normalize(x):\n    return j{job}_normalize__full(x)\n"
        f"def j{job}_summarize(x):\n    return j{job}_summarize__full(x, {c['T']}, {c['D']})\n"
        f"def j{job}_report(lines):\n"
        f"    s = j{job}_summarize(j{job}_normalize(j{job}_parse(lines)))\n"
        "    rows = sorted(s.items(), key=lambda kv: (-kv[1][0], kv[0]))\n"
        "    f = lambda c: f'${c // 100}.{c % 100:02d}'\n"
        "    return [f'{t}: {f(v[0])} ({v[1]})' for t, v in rows] + [f'TOTAL: {f(sum(v[0] for v in s.values()))}']\n")
    return "\n".join(parts)
