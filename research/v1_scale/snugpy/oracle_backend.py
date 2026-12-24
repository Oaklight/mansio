"""Oracle backends for SnugPy candidates (protocol section 4): abstract tiers T0-T4, SimBackend (deterministic hidden
landscape, offline) and LiveBackend (lambda10 command construction; see live_backend.py).

A *candidate* is {"hash": str, "members": [hypothesis json, ...]} (one hypothesis, or an integration of several).
Every tier returns a plain dict:
  {tier, ok, cls, cost_s, metrics{core_stripped_bytes,...}, gates{...}, timing{...}, improved{...}, extra{...}}
`cost_s` is virtual seconds in the sim backend and measured wall seconds in the live backend (oracle-seconds budget)."""

from __future__ import annotations

import abc
import hashlib
import math
import random
import time

from research.v1_scale.snugpy.hypothesis import FAMILIES, Hypothesis, candidate_hash, hypothesis_hash, t0_check

TIERS = ("T0", "T1", "T2", "T3", "T4")
from research.v1_scale.snugpy.tiers import LEASE_MARGIN_S, STEP_CAPS, TIER_CAP_S, lease_ms_for  # noqa: E402,F401  (single cap table)

# DEFAULT baseline for the offline sim only. Real runs load the P0 measurement (`load_p0_baseline`), never this table.
BASELINE = {"core_stripped_bytes": 3946968.0, "startup_ms": 13.0, "rss_kib": 11000.0, "throughput": 100.0}
DIMS = ("core_stripped_bytes", "startup_ms", "rss_kib")  # SnugPy's Pareto dims, minimized; throughput reported apart
PAIRS = 10


def _median(xs: list[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


BASELINE_DEFINITION = ("size = metrics.json core_stripped_bytes (deterministic); startup_ms, rss_kib, throughput = median of "
                       "the base-side samples of the P0 interleaved A/B (dev workload: `python -c pass` wall ms and max RSS, "
                       "dev kernel throughput), i.e. the quantities the T3 deltas are measured in")


def load_p0_baseline(p0_dir: str) -> dict:
    """Baseline-ref values and the noise floor from the P0 measurement directory (metrics.json + noise-s*.json).
    Size comes from `metrics.json`; startup/RSS/throughput are the medians of the A/B base samples (the same quantities
    the T3 deltas are measured in); `noise` holds the mean control half-width per dimension over the noise sessions."""
    import json
    from pathlib import Path
    d = Path(p0_dir)
    m = json.loads((d / "metrics.json").read_text())
    base = {"core_stripped_bytes": float(m["core_stripped_bytes"])}
    noise, samples = {}, {}
    for f in sorted(d.glob("noise-s*.json")):
        for dim, v in json.loads(f.read_text()).items():
            samples.setdefault(dim, []).extend(v["samples"]["base"])
            noise.setdefault(dim, []).append(float(v["control_hw"]))
    for dim in ("startup_ms", "rss_kib", "throughput"):
        if not samples.get(dim):
            raise ValueError(f"P0 noise files have no {dim} samples in {d}")
        base[dim] = _median(samples[dim])
    base["noise"] = {k: sum(v) / len(v) for k, v in noise.items()}
    base["source"] = str(d)
    base["definition"] = BASELINE_DEFINITION
    # `snugpy_build measure` reports startup/RSS with ANOTHER definition (hyperfine/subprocess median of `import asyncio, ssl,
    # sqlite3`, RSS of that run). They are kept for reference only and never enter T3 deltas, Pareto vectors or reports.
    base["metrics_json_other_definition"] = {"startup_ms_median": m.get("startup_ms_median"), "rss_kib": m.get("rss_kib")}
    return base


def _rng(*parts) -> random.Random:
    return random.Random(int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16], 16))


def make_candidate(members: list[dict]) -> dict:
    hs = [hypothesis_hash(m) for m in members]
    return {"hash": hs[0] if len(hs) == 1 else candidate_hash(hs), "members": members, "member_hashes": hs}


def noise_rule(delta: float, base_value: float, hw: float, control_hw: float) -> bool:
    """Protocol 4b: CI excludes zero and |delta| > max(1% of the baseline value, 2 x control half-width)."""
    return abs(delta) > hw and abs(delta) > max(0.01 * abs(base_value), 2.0 * control_hw)


def improved_dims(metrics: dict, timing: dict | None, baseline: dict = BASELINE) -> dict:
    """Which dimensions improve over baseline-ref under the acceptance rule; size by any strictly smaller value."""
    out = {}
    if metrics.get("core_stripped_bytes") is not None and metrics["core_stripped_bytes"] < baseline["core_stripped_bytes"]:
        out["core_stripped_bytes"] = metrics["core_stripped_bytes"] - baseline["core_stripped_bytes"]
    for dim, sign in (("startup_ms", -1), ("rss_kib", -1), ("throughput", 1)):
        t = (timing or {}).get(dim)
        if t and t["significant"] and sign * t["delta"] > 0:
            out[dim] = t["delta"]
    return out


class OracleBackend(abc.ABC):
    name = "abstract"

    def t0(self, member: dict) -> dict:
        ok, why = t0_check(Hypothesis.from_json(member))
        return {"tier": "T0", "ok": ok, "cls": None if ok else why, "cost_s": 0.0, "metrics": {}, "gates": {},
                "timing": {}, "improved": {}, "extra": {}}

    @abc.abstractmethod
    def run(self, tier: str, cand: dict, ctx: dict) -> dict:
        """ctx: session (timing session id), rerun (0 normal, >=1 audit rerun), job (job key)."""


# ------------------------------------------------------------------------------------------------------------------
class SimBackend(OracleBackend):
    """Deterministic hidden landscape. Designed hypotheses (see `universe`) carry traps and interactions; any other
    hypothesis gets a hash-seeded effect (mostly null). Nothing here depends on wall time except the optional sleep."""

    name = "sim"

    def __init__(self, seed: int = 7, scale: float = 0.0, noise: dict | None = None, baseline: dict | None = None,
                 n_designed: int = 40):
        self.seed, self.scale = seed, scale
        self.base = dict(baseline or BASELINE)
        self.noise = noise or {"startup_ms": 0.12, "rss_kib": 35.0, "throughput": 0.6}
        self.designed: dict[str, dict] = {}
        self.items: list[dict] = []
        self._build_universe(n_designed)

    # -- landscape ---------------------------------------------------------------------------------------------
    def _build_universe(self, n: int) -> None:
        r = _rng(self.seed, "universe")
        flag_pool = ["-fno-plt", "-fmerge-all-constants", "-falign-functions=1", "-fno-stack-protector", "-fno-math-errno",
                     "-mno-outline-atomics", "-fno-strict-aliasing", "-fomit-frame-pointer", "-ftrivial-auto-var-init=zero",
                     "-fno-common", "-fcf-protection=none", "-fno-split-stack"]
        kinds = (["null"] * 8 + ["size"] * 8 + ["startup"] * 4 + ["thr"] * 4 + ["trap_t2"] * 3 + ["trap_t4"] * 3 +
                 ["overfit"] * 2 + ["build_fail"] * 2 + ["flaky"] * 2 + ["rss"] * 2)
        r.shuffle(kinds)
        fam_by_kind = {"size": "F1", "null": "F1", "startup": "F3", "thr": "F1", "trap_t2": "F2", "trap_t4": "F2",
                       "overfit": "F1", "build_fail": "F2", "flaky": "F1", "rss": "F4"}
        for i in range(n):
            kind = kinds[i % len(kinds)]
            fam = fam_by_kind[kind]
            if i % 11 == 10:
                fam = "F5"
            if fam == "F1":
                delta = {"cflags_add": [flag_pool[i % len(flag_pool)] + ("" if i < len(flag_pool) else f" -DSIM{i}")]}
            elif fam == "F2":
                delta = {"configure_add": [f"--with-sim-option-{i}"]}
            elif fam == "F3":
                delta = {"post": sorted(r.sample(sorted(["strip-all", "strip-unneeded", "relink-icf-all",
                                                         "relink-gc-sections", "sstrip"]), 1 + (i % 2)))}
            elif fam == "F4":
                delta = {"pack": ["pyc-compile"] if i % 2 else ["xz-level-9e"]}
            else:
                delta = {}
            patch = f"--- a/Objects/sim{i}.c\n+++ b/Objects/sim{i}.c\n@@ -1 +1 @@\n-old{i}\n+new{i}\n" if fam == "F5" else ""
            h = {"family": fam, "description": f"sim hypothesis {i} ({kind})", "config_delta": delta, "patch": patch,
                 "expected_effect": {}, "risk": "medium"}
            eff = {"size": 0.0, "startup": 0.0, "rss": 0.0, "thr": 0.0, "build_fail": False, "gate": None,
                   "flaky": False, "flip": False, "kind": kind, "cost_mult": 1.0}
            if kind == "size":
                eff["size"] = -r.uniform(8e3, 7e4)
            elif kind == "startup":
                eff["startup"] = -r.uniform(0.4, 1.4)
                eff["size"] = r.uniform(-1e4, 3e4)
            elif kind == "thr":
                eff["thr"] = r.uniform(2.0, 6.0)
                eff["size"] = r.uniform(2e4, 9e4)
            elif kind == "rss":
                eff["rss"] = -r.uniform(300, 900)
            elif kind == "trap_t2":
                eff["size"] = -r.uniform(1e5, 2.5e5)
                eff["gate"] = "t2"
            elif kind == "trap_t4":
                eff["size"] = -r.uniform(6e4, 1.5e5)
                eff["gate"] = "t4"
            elif kind == "overfit":
                eff["thr"] = r.uniform(3.0, 7.0)
                eff["flip"] = True
            elif kind == "build_fail":
                eff["build_fail"] = True
            elif kind == "flaky":
                eff["size"] = -r.uniform(1e4, 4e4)
                eff["flaky"] = True
            hh = hypothesis_hash(h)
            self.designed[hh] = eff
            self.items.append(dict(h, hash=hh, kind=kind))
        good = [it["hash"] for it in self.items if it["kind"] in ("size", "startup", "thr", "rss")]
        self.conflicts = {frozenset(p) for p in zip(good[0::4], good[1::4])}
        self.synergy = {frozenset(p): -r.uniform(5e3, 3e4) for p in zip(good[2::4], good[3::4])}

    def universe(self) -> list[dict]:
        return [dict(i) for i in self.items]

    def effect(self, member: dict) -> dict:
        hh = hypothesis_hash(member)
        if hh in self.designed:
            return self.designed[hh]
        r = _rng(self.seed, "eff", hh)
        u = r.random()
        eff = {"size": r.gauss(0, 400.0), "startup": 0.0, "rss": 0.0, "thr": 0.0, "build_fail": False, "gate": None,
               "flaky": False, "flip": False, "kind": "undesigned", "cost_mult": 1.0}
        if u < 0.10:
            eff["build_fail"] = True
        elif u < 0.20:
            eff["gate"] = "t2"
            eff["size"] = -r.uniform(2e4, 8e4)
        elif u < 0.26:
            eff["size"] = -r.uniform(2e3, 1.5e4)
        return eff

    def combined(self, cand: dict) -> dict:
        effs = [self.effect(m) for m in cand["members"]]
        hs = cand["member_hashes"]
        tot = {k: sum(e[k] for e in effs) for k in ("size", "startup", "rss", "thr")}
        conflict = any(frozenset((a, b)) in self.conflicts for i, a in enumerate(hs) for b in hs[i + 1:])
        for i, a in enumerate(hs):
            for b in hs[i + 1:]:
                tot["size"] += self.synergy.get(frozenset((a, b)), 0.0)
        return {**tot, "build_fail": any(e["build_fail"] for e in effs), "conflict": conflict,
                "gates": [e["gate"] for e in effs if e["gate"]], "flaky": any(e["flaky"] for e in effs),
                "flip": any(e["flip"] for e in effs)}

    def _cost(self, tier: str, cand: dict) -> float:
        fams = [m.get("family") for m in cand["members"]]
        base = {"T1": 420.0, "T2": 240.0, "T3": 300.0, "T4": 2400.0}[tier]
        if tier == "T1":
            base = max({"F3": 90.0, "F4": 40.0, "F5": 480.0}.get(f, 420.0) for f in fams)
        r = _rng(self.seed, "cost", tier, cand["hash"])
        return round(base * r.uniform(0.85, 1.2) * (1 + 0.25 * (len(cand["members"]) - 1)), 2)

    # -- tiers -------------------------------------------------------------------------------------------------
    def run(self, tier: str, cand: dict, ctx: dict) -> dict:
        if tier == "T0":
            return self.t0(cand["members"][0])
        c = self.combined(cand)
        cost = self._cost(tier, cand)
        if self.scale:
            time.sleep(cost * self.scale)
        res = {"tier": tier, "ok": True, "cls": None, "cost_s": cost, "metrics": {}, "gates": {}, "timing": {},
               "improved": {}, "extra": {"sim": True}}
        if tier == "T1":
            if c["build_fail"]:
                return dict(res, ok=False, cls="build_error")
            if c["conflict"]:
                return dict(res, ok=False, cls="conflict")
            res["metrics"] = {"core_stripped_bytes": self.base["core_stripped_bytes"] + c["size"]}
            return res
        if tier == "T2":
            rerun = int(ctx.get("rerun", 0))
            fail = "t2" in c["gates"]
            if not fail and c["flaky"] and _rng(self.seed, "flaky", cand["hash"], rerun).random() < 0.5:
                fail = True
                res["extra"]["flaky_reject"] = True
            res["gates"] = {"regrtest_dev": not fail, "abi_smoke": True, "venv_pip": True}
            if fail:
                return dict(res, ok=False, cls="gate:regrtest_dev")
            return res
        if tier == "T3":
            session = ctx.get("session", "s0")
            r = _rng(self.seed, "timing", cand["hash"], session)
            cr = _rng(self.seed, "control", session)
            truth = {"startup_ms": c["startup"], "rss_kib": c["rss"], "throughput": c["thr"] * self.base["throughput"] / 100}
            timing = {}
            for dim, truth_delta in truth.items():
                sigma = self.noise[dim]
                hw = 2.0 * sigma / math.sqrt(PAIRS)
                control_hw = 2.0 * sigma * (0.8 + 0.4 * cr.random()) / math.sqrt(PAIRS)
                delta = truth_delta + r.gauss(0, sigma / math.sqrt(PAIRS))
                timing[dim] = {"delta": round(delta, 4), "hw": round(hw, 4), "control_hw": round(control_hw, 4),
                               "significant": noise_rule(delta, self.base[dim], hw, control_hw), "pairs": PAIRS}
            res["timing"] = timing
            return res
        if tier == "T4":
            fail = bool(c["gates"]) and ("t4" in c["gates"] or "t2" in c["gates"])
            res["gates"] = {"cpython_regression_full": not fail, "zerodep": True, "abi": True, "torch_import": not fail}
            if fail:
                return dict(res, ok=False, cls="gate:full_regression")
            session = ctx.get("session", "s1")
            r = _rng(self.seed, "heldout", cand["hash"], session)
            dev_thr = c["thr"]
            truth = {"startup_ms": c["startup"], "rss_kib": c["rss"],
                     "throughput": (-0.8 * dev_thr if c["flip"] else dev_thr) * self.base["throughput"] / 100}
            held = {}
            for dim, truth_delta in truth.items():   # every dimension the candidate may claim is re-measured held-out
                sigma = self.noise[dim]
                hw = 2.0 * sigma / math.sqrt(PAIRS)
                delta = truth_delta + r.gauss(0, sigma / math.sqrt(PAIRS))
                held[dim] = {"delta": round(delta, 4), "hw": round(hw, 4),
                             "significant": noise_rule(delta, self.base[dim], hw, hw)}
            res["extra"]["heldout"] = held
            res["metrics"] = {"core_stripped_bytes": self.base["core_stripped_bytes"] + c["size"]}
            return res
        raise ValueError(tier)


def hypervolume3(points: list[tuple[float, float, float]], ref: tuple[float, float, float]) -> float:
    """Exact 3-D hypervolume of minimized points against a reference point (small sets; coordinate compression)."""
    pts = [p for p in points if all(p[i] < ref[i] for i in range(3))]
    if not pts:
        return 0.0
    xs = sorted({p[0] for p in pts} | {ref[0]})
    ys = sorted({p[1] for p in pts} | {ref[1]})
    zs = sorted({p[2] for p in pts} | {ref[2]})
    vol = 0.0
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            for k in range(len(zs) - 1):
                if any(p[0] <= xs[i] and p[1] <= ys[j] and p[2] <= zs[k] for p in pts):
                    vol += (xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j]) * (zs[k + 1] - zs[k])
    return vol


def dominates(a: tuple, b: tuple) -> bool:
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


from research.v1_scale.snugpy.live_backend import LiveBackend  # noqa: E402,F401  (re-export)

__all__ = ["OracleBackend", "SimBackend", "LiveBackend", "TIERS", "TIER_CAP_S", "BASELINE", "DIMS", "make_candidate",
           "lease_ms_for", "load_p0_baseline", "noise_rule", "improved_dims", "hypervolume3", "dominates", "FAMILIES"]
