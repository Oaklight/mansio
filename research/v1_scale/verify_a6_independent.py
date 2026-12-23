"""Independent re-derivation of A6 O1-O5 (+C0-overlap exclusion) from raw cells; shares no code with verdicts_a6.py.
usage: verify_a6_independent.py RAW_A6_DIR a6_verdicts.json a6_overlap.json"""
import glob
import hashlib
import json
import sys
from pathlib import Path

raw, vpath, opath = sys.argv[1:4]
V = json.load(open(vpath))
OV = json.load(open(opath))
cells = []
for f in sorted(glob.glob(raw + "/*/*/*.json")):
    d = json.load(open(f))
    d["_tree"] = f.split("/")[-3]
    d["_file"] = f
    cells.append(d)
bad = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name, detail)
    if not ok:
        bad.append(name)


# checksums: every raw file matches the recorded sha256
rec = V["raw_sha256"]
mism = [k for k, v in rec.items() if hashlib.sha256(Path(raw, k).read_bytes()).hexdigest() != v]
check("raw sha256 of all cells match recorded", not mism and len(rec) == len(cells) == 96, f"{len(cells)} cells, mismatches={mism[:2]}")


def key(d):
    c = d["cell"]
    return (d["_tree"], c["system"], c["n"], c["hist_per_agent"], c["fault"], c["poll_s"])


def ok_cell(d):  # sustained definition
    rw = d["ready_wait_ms"].get("p95")
    return (d["end_reason"] == "drained" and d["counts"]["verified"] == d["counts"]["n_tasks"]
            and rw is not None and rw == rw and rw <= 4000.0)


def metrics(d):
    cv = d["counts"]["verified"]
    return {"peak5": d["timing"]["peak5s_tps"], "hit_p99": d["ops"]["claim_hit"]["p99_ms"], "rw": d["ready_wait_ms"]["p95"],
            "cpu": d["resources"]["cpu_per_verified_task_ms"] if cv else float("nan")}


def groups(excl):
    g = {}
    for d in cells:
        if (d["_tree"], d["cell_id"], d["cell"]["poll_s"]) in excl:
            continue
        g.setdefault(key(d), {})[d["cell"]["seed"]] = d
    return g


def o2(g):
    out = {}
    for sysn in ("mansio", "indexed_pl"):
        for poll in (0.02, 0.25):
            for h in (0, 20):
                ok = {n: len(s) >= 2 and all(ok_cell(x) for x in s.values())
                      for (t, sy, n, hh, f, p), s in g.items() if t == "opt" and sy == sysn and hh == h and not f and p == poll}
                out[f"{sysn}|{poll}|{h}"] = max([n for n, v in ok.items() if v], default=None)
    return out


def sign(a, b, better_high):
    if a != a or b != b or a == b:
        return 0
    return 1 if (a > b) == better_high else -1


def cmpverd(g, ka, kb):
    res = {}
    for m, hi in (("peak5", True), ("hit_p99", False), ("rw", False), ("cpu", False)):
        sg = [sign(metrics(g[ka][s])[m], metrics(g[kb][s])[m], hi) for s in sorted(set(g[ka]) & set(g[kb]))]
        res[m] = "worse" if sg and all(x < 0 for x in sg) else "better" if sg and all(x > 0 for x in sg) else "none"
    return res


def o3(g):
    out = {}
    for poll in (0.02, 0.25):
        for h in (0, 20):
            worse = []
            for n in (128, 256, 1024):
                ka, kb = ("opt", "mansio", n, h, "", poll), ("opt", "indexed_pl", n, h, "", poll)
                if ka in g and kb in g and sum(v == "worse" for v in cmpverd(g, ka, kb).values()) >= 3:
                    worse.append(n)
            out[f"{poll}|{h}"] = (worse, len(worse) >= 2)
    return out


def o4(g):
    out = {}
    for n in (128, 256):
        for h in (0, 20):
            ka, kb = ("opt", "mansio", n, h, "", 0.02), ("ctrl", "mansio", n, h, "", 0.02)
            out[f"{n}|{h}"] = cmpverd(g, ka, kb)
    return out


# O1
dr = [d for d in cells if d["end_reason"] == "drained"]
viol = [d["cell_id"] for d in dr if d["counts"]["wrong_result"] or d["checks"]["dep_order_violations"]
        or d["checks"]["double_accepted_ack"] or d["counts"]["missing_rows"] or not d["checks"]["all_verified"]]
check("O1 supported, 83 drained, no violations", not viol and len(dr) == 83 == V["ALL"]["O1"]["drained"], f"{len(dr)} drained")

g = groups(set())
# O2
mine = o2(g)
theirs = {}
for k, v in V["ALL"]["O2"].items():
    sy, poll = k.split("|poll=")
    for h, c in v["ceiling_by_H"].items():
        theirs[f"{sy}|{float(poll)}|{int(h)}"] = c
check("O2 ceilings equal committed", all(mine.get(k) == theirs.get(k) for k in theirs), json.dumps({k: mine[k] for k in sorted(mine) if k.startswith("mansio|0.02")}))
check("O2 history independence (mansio ceiling H=20 >= H=0, both polls)",
      all(mine[f"mansio|{p}|20"] >= mine[f"mansio|{p}|0"] for p in (0.02, 0.25)))
# O3
m3 = o3(g)
t3 = {k.replace("H=0N|poll=", "").replace("H=20N|poll=", ""): v for k, v in V["ALL"]["O3"].items()}
agree = True
for k, v in V["ALL"]["O3"].items():
    h = 20 if "H=20N" in k else 0
    poll = k.split("poll=")[1]
    mw, mh = m3[f"{float(poll)}|{h}"]
    agree &= (mw == v["N_with_ge3_worse"] and mh == v["headline_not_competitive"])
check("O3 per-N worse lists and headlines equal committed", agree, str({k: m3[k] for k in sorted(m3)}))
# O4
m4 = o4(g)
ag4 = all(m4[f"{k.split('|')[0][2:]}|{20 if 'H=20N' in k else 0}"] == {x: ("none" if r[y]["verdict"] == "no consistent difference" else r[y]["verdict"])
          for x, y in (("peak5", "peak5"), ("hit_p99", "hit_p99"), ("rw", "rw_p95"), ("cpu", "cpu_task"))}
          for k, r in V["ALL"]["O4"].items())
check("O4 verdicts equal committed", ag4)
# O5
ok5 = True
for d in cells:
    if d["cell"]["fault"]:
        p95 = d["recovery"]["p95"]
        ok5 &= (d["checks"]["all_verified"] and d["counts"]["final_status"].get("dead", 0) == 0 and d["checks"]["double_accepted_ack"] == 0
                and d["recovery"]["reclaims"] > 0 and p95 == p95 and p95 <= 5.0)
nf = sum(1 for d in cells if d["cell"]["fault"])
check("O5 all 24 fault cells pass (verified, no dead/double ack, reclaims>0, p95<=5 s)", ok5 and nf == 24, f"{nf} fault cells, max p95={max(d['recovery']['p95'] for d in cells if d['cell']['fault']):.2f}")
check("O5 committed says all 8 groups supported", all(v["supported"] for v in V["ALL"]["O5"].values()))
# overlap sensitivity
excl = {("opt" if c["tree"].startswith("opt") else "ctrl", c["cell"], 0.02) for c in OV["overlapped_a6_cells"]}
ge = groups(excl)
check("overlap exclusion removes exactly 3 cells", sum(len(s) for s in g.values()) - sum(len(s) for s in ge.values()) == 3)
m3e, m4e, m2e = o3(ge), o4(ge), o2(ge)
check("O2 unchanged without overlap cells", m2e == mine)
chg3 = {k: (m3[k][0], m3e[k][0]) for k in m3 if m3[k] != m3e[k]}
chg4 = {k: (m4[k][x], m4e[k][x]) for k in m4 for x in m4[k] if m4[k][x] != m4e[k][x]}
claimed = V["c0_overlap_sensitivity"]["verdict_fields_that_change"]
cw, co = claimed["O3"]["with"]["H=0N|poll=0.02"]["worse_N"], claimed["O3"]["without"]["H=0N|poll=0.02"]["worse_N"]
check("overlap: changed O3 entries equal committed (with/without lists)", chg3 == {"0.02|0": (cw, co)}, str(chg3))
c4w, c4o = claimed["O4"]["with"]["N=128|H=0N"]["peak5"], claimed["O4"]["without"]["N=128|H=0N"]["peak5"]
norm = lambda v: "none" if v == "no consistent difference" else v  # noqa: E731
check("overlap: changed O4 entries equal committed", chg4 == {"128|0": (norm(c4w), norm(c4o))} and set(chg4) == {"128|0"}, str(chg4))
check("overlap: no O3 headline flips", all(m3[k][1] == m3e[k][1] for k in m3))
check("overlap: only committed fields changed (O3, O4)", set(claimed) == {"O3", "O4"})
print("\nFAILED:", bad if bad else "none")
sys.exit(1 if bad else 0)
