"""Stage C workload: multi-module jobs. s0-s2 are independent modules (parallelizable),
s3 integrates all three. Hidden tests come from a reference implementation."""

from __future__ import annotations

import json
import random
import re

NAMES = ["Widget", "gadget", "Sprocket", "  bolt ", "NUT", "washer", "Gear", "cog wheel", "Spring"]
TAGS = ["", "hw", "HW", "misc", "Tools", " tools "]


def consts(job: int, seed: int) -> dict:
    r = random.Random(seed * 1009 + job)
    return {"T": r.choice([5000, 10000, 20000]), "D": r.choice([10, 20, 25])}


# ---- reference implementations (ground truth for the oracle) ----
def ref_parse(lines):
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        f = ln.split(",")
        if len(f) not in (3, 4):
            continue
        name, qty, price = f[0].strip(), f[1].strip(), f[2].strip()
        if not name or not re.fullmatch(r"[0-9]+", qty) or int(qty) < 1:
            continue
        m = re.fullmatch(r"([0-9]+)(?:\.([0-9]{1,2}))?", price)
        if not m:
            continue
        cents = int(m.group(1)) * 100 + int((m.group(2) or "0").ljust(2, "0"))
        tag = f[3].strip().lower() if len(f) == 4 else ""
        out.append({"name": name, "qty": int(qty), "cents": cents, "tag": tag})
    return out


def ref_normalize(recs):
    seen: dict = {}
    for r in recs:
        nm = " ".join(r["name"].split()).lower()
        k = (nm, r["tag"].strip().lower())
        if k in seen:
            seen[k]["qty"] += r["qty"]
            seen[k]["cents"] = max(seen[k]["cents"], r["cents"])
        else:
            seen[k] = {"name": nm, "qty": r["qty"], "cents": r["cents"], "tag": k[1]}
    return list(seen.values())


def ref_summarize(recs, T, D):
    g: dict = {}
    for r in recs:
        t = r["tag"] or "none"
        a = g.setdefault(t, [0, 0])
        a[0] += r["qty"] * r["cents"]
        a[1] += 1
    return {t: [(v[0] - v[0] // D) if v[0] >= T else v[0], v[1]] for t, v in g.items()}


def ref_report(lines, T, D):
    s = ref_summarize(ref_normalize(ref_parse(lines)), T, D)
    rows = sorted(s.items(), key=lambda kv: (-kv[1][0], kv[0]))
    fmt = lambda c: f"${c // 100}.{c % 100:02d}"  # noqa: E731
    return [f"{t}: {fmt(v[0])} ({v[1]})" for t, v in rows] + [f"TOTAL: {fmt(sum(v[0] for v in s.values()))}"]


# ---- tasks ----
def build(seed: int = 20261222, jobs: int = 3):
    tasks = []
    for j in range(jobs):
        for s in range(4):
            tasks.append({"id": f"j{j}-s{s}", "job": j, "stage": s,
                          "deps": [f"j{j}-s{k}" for k in range(3)] if s == 3 else [], "c": consts(j, seed)})
    return tasks


FN = {0: "parse", 1: "normalize", 2: "summarize", 3: "report"}


def fname(t) -> str:
    return f"j{t['job']}_{FN[t['stage']]}"


def spec_text(t) -> str:
    c = t["c"]
    n = fname(t)
    if t["stage"] == 0:
        return (
            f"Write `{n}(lines)`; `lines` is a list of str. Process in order. Strip each line; skip it if empty or "
            "if it starts with '#'. Split on ',' ; skip the line unless it has exactly 3 or 4 fields. name=field0 "
            "stripped (skip if empty). qty=field1 stripped, must be digits only (no sign) and >= 1, else skip. "
            "price=field2 stripped, must match digits with an optional '.' and 1 or 2 decimal digits (e.g. '3', "
            "'3.5', '3.50'), else skip; convert to integer cents ('3.5' is 350). tag=field3 stripped and lowercased "
            "if present, else ''. Return a list of dicts with exactly the keys name, qty (int), cents (int), tag, "
            "in line order."
        )
    if t["stage"] == 1:
        return (
            f"Write `{n}(recs)`; `recs` is a list of dicts with keys name, qty, cents, tag. Normalize each name by "
            "collapsing runs of whitespace to one space, stripping, and lowercasing; normalize tag by stripping and "
            "lowercasing. Records with the same (name, tag) merge into one: qty is the sum, cents is the maximum. "
            "Return the merged dicts (same four keys) ordered by first appearance."
        )
    if t["stage"] == 2:
        return (
            f"Write `{n}(recs)`; `recs` is a list of dicts with keys name, qty, cents, tag. Group by tag, using "
            "'none' for an empty tag. For each group: gross = sum of qty*cents; count = number of records; total = "
            f"gross if gross < {c['T']} else gross - gross // {c['D']}. Return a dict mapping tag to the list "
            "[total, count]."
        )
    return (
        f"Write `{n}(lines)` returning a list of str, using the three artifacts below (copy their sources into your "
        f"module unchanged). Compute rows = {fname({**t, 'stage': 2})}({fname({**t, 'stage': 1})}"
        f"({fname({**t, 'stage': 0})}(lines))). Sort rows by total descending, then tag ascending. Each row is "
        "`<tag>: $<dollars>.<2-digit cents> (<count>)` with total in cents split by integer division and modulo "
        "100. Append a final line `TOTAL: $<dollars>.<cents>` = sum of the totals. For no rows return only the "
        "TOTAL line, `TOTAL: $0.00`."
    )


def prompt(t, dep_artifacts) -> str:
    p = ("You write Python modules. Reply with ONE ```python code block containing a complete module with "
         "all needed function definitions, no tests, no prints, standard library only.\n\nTask: " + spec_text(t))
    if dep_artifacts:
        p += "\n\nArtifacts:\n" + "\n\n".join(f"```python\n{a}\n```" for a in dep_artifacts)
    return p


def _line(r):
    kind = r.random()
    if kind < 0.08:
        return ""
    if kind < 0.14:
        return "# note, 1, 2"
    if kind < 0.22:
        return f"{r.choice(NAMES)},{r.choice(['x', '0', '-2', '1.5'])},{r.randint(1, 9)}"
    if kind < 0.28:
        return f"{r.choice(NAMES)},{r.randint(1, 5)},{r.choice(['abc', '1.234', '.5', '2.', ''])}"
    if kind < 0.32:
        return f"{r.choice(NAMES)},{r.randint(1, 5)}"
    price = r.choice([str(r.randint(1, 90)), f"{r.randint(1, 90)}.{r.randint(1, 9)}", f"{r.randint(1, 90)}.{r.randint(0, 99):02d}"])
    tail = f",{r.choice(TAGS)}" if r.random() < 0.7 else ""
    return f" {r.choice(NAMES)} ,{r.randint(1, 60)}, {price} {tail}"


def inputs(t, seed: int, n: int) -> list:
    r = random.Random(seed * 7919 + t["job"] * 31 + t["stage"])
    out = []
    for _ in range(n):
        lines = [_line(r) for _ in range(r.randint(0, 14))]
        if t["stage"] in (0, 3):
            out.append(lines)
        else:
            recs = ref_parse(lines)
            if t["stage"] == 1:  # un-normalized records
                for x in recs:
                    x["name"] = r.choice(["  ", "", " "]) + x["name"].upper()
                    x["tag"] = x["tag"].upper()
            out.append(recs)
    return out


def expected(t, xs):
    c = t["c"]
    return json.loads(json.dumps([
        (ref_parse, ref_normalize, lambda x: ref_summarize(x, c["T"], c["D"]),
         lambda x: ref_report(x, c["T"], c["D"]))[t["stage"]](x) for x in xs]))


def public_inputs(t):
    return inputs(t, 1, 4)


def hidden_inputs(t):
    return inputs(t, 99, 24)

