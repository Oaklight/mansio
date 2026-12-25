"""LiveBackend: command construction, result parsing and guards for the lambda10 oracle (protocol sections 4, 9).

How SnugPy really builds (read from snugpy f940dd5): `python -m snugpy_build.cli build 3.14 <profile> linux-x86_64`
copies `sources/cpython-3.14.9` into `<root>/work/v3.14.9/linux-x86_64/<profile>/src`, applies `patches/common/*.patch`
and `patches/3.14/*.patch` (`patch -p1`) there, runs `configure` out-of-tree in `.../work/.../build` and installs to
`<root>/out/v3.14.9/linux-x86_64/<profile>`; logs and JSON go to `<root>/results/...`. `<root>` is the repository the
CLI is run from. So every candidate gets its own *copied workspace root* (a copy of the SnugPy tree without `.git`,
build products and sources, plus a symlink to the shared read-only `sources/`), and the candidate profile overrides the
`static-lean` profile in that copy's `configs/profiles.toml`. Nothing is ever written under the frozen base.

This module never executes a build at import or in tests: `plan()` returns steps (argv, cwd, env, cap); `run()` executes
them and is guarded (lambda10, MANSIO_STAGE_D_APPROVAL=1, `allow_exec=True`)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path

from research.v1_scale.snugpy import baseline_patch
from research.v1_scale.snugpy.hypothesis import Hypothesis, candidate_hash, hypothesis_hash, normalize_patch, t0_check
from research.v1_scale.snugpy.tiers import STEP_CAPS, STEP_GRACE_S

SNUGPY_COMMIT = "f940dd53d16315c5a055e9252037a7c6627c683c"
PROFILE = "static-lean"
TARGET = "linux-x86_64"
VERSION = "3.14"
BASE_DIR = "/var/tmp/pding/snugpy-flagship/base/snugpy"
TOOLCHAIN = "/homes/pding/ml_lab/envs/snugpy"
COPY_IGNORE = {".git", ".tmp", ".cache", "build", "dist", "out", "work", "results", "sources", "snugpy.egg-info",
               "__pycache__", "docs_en", "docs_zh", ".github"}


class GuardError(RuntimeError):
    pass


def assert_not_under(base: str | Path, path: str | Path) -> None:
    b, p = Path(base).resolve(), Path(path).resolve()
    if p == b or b in p.parents:
        raise GuardError(f"refusing to write under the frozen base: {p}")


# -- profile overlay -------------------------------------------------------------------------------------------------
def apply_delta_to_profile(profile: dict, delta: dict) -> dict:
    """profile fields: cflags/cxxflags/ldflags (strings) and configure (list). Order is preserved, duplicates removed."""
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in profile.items()}
    for fld, add, rem in (("cflags", "cflags_add", "cflags_remove"), ("cxxflags", "cxxflags_add", "cxxflags_remove"),
                          ("ldflags", "ldflags_add", "ldflags_remove")):
        toks = str(out.get(fld, "")).split()
        for r in delta.get(rem, []):
            toks = [t for t in toks if t not in r.split()]
        for a in delta.get(add, []):
            for t in a.split():
                if t not in toks:
                    toks.append(t)
        out[fld] = " ".join(toks)
    conf = list(out.get("configure", []))
    conf = [c for c in conf if c not in delta.get("configure_remove", [])]
    conf += [c for c in delta.get("configure_add", []) if c not in conf]
    out["configure"] = conf
    return out


def _toml_val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x) for x in v) + "]"
    return json.dumps(v)


def render_profile_override(profiles_toml: str, name: str, new_profile: dict) -> str:
    """Replace the `[profiles."<name>"]` table in a profiles.toml text (other tables are left byte-identical)."""
    pat = re.compile(rf'^\[profiles\.(?:"{re.escape(name)}"|{re.escape(name)})\]\n(?:(?!^\[).*\n?)*', re.M)
    body = f'[profiles."{name}"]\n' + "".join(f"{k} = {_toml_val(v)}\n" for k, v in new_profile.items()) + "\n"
    if not pat.search(profiles_toml):
        raise ValueError(f"profile {name} not found")
    return pat.sub(lambda m: body, profiles_toml, count=1)


def parse_profile_table(profiles_toml: str, name: str) -> dict:
    import tomllib
    return dict(tomllib.loads(profiles_toml)["profiles"][name])


# -- layout and quota ------------------------------------------------------------------------------------------------
class Layout:
    """`key` names the JOB (tier, session, rerun, scope): its small outputs live in `<out_root>/jobs/<key>`.
    `ws_key` names the candidate WORKSPACE (hash + scope) that T1 builds and T2-T4 reuse: `<shm_root>/job-<ws_key>`."""

    def __init__(self, base_dir: str, shm_root: str, out_root: str, key: str, ws_key: str | None = None):
        self.base = Path(base_dir)
        self.repo = self.base  # the frozen SnugPy checkout
        self.work = Path(shm_root) / f"job-{ws_key or key}"  # build trees, regrtest TMPDIR (RAM, deleted after the candidate)
        self.ws = self.work / "ws"                          # copied workspace root
        self.out = Path(out_root) / "jobs" / key             # small outputs kept on disk (result.json, logs, patch)
        for p in (self.work, self.out):
            assert_not_under(self.base, p)
        self.prefix = self.ws / "out" / "v3.14.9" / TARGET / PROFILE
        self.results = self.ws / "results" / "v3.14.9" / TARGET / PROFILE
        # A short per-workspace TMPDIR: CPython's multiprocessing forkserver binds its AF_UNIX socket under TMPDIR, and the
        # deep /dev/shm workspace path made test_re fail with "AF_UNIX path too long" on the full 42-module dev list
        # (reproduced with the baseline interpreter; a 20-char TMPDIR passes). Amendment 5.
        self.tmp = Path("/dev/shm") / f"sn-{hashlib.sha256(str(self.work).encode()).hexdigest()[:8]}"

    @property
    def result_json(self) -> Path:
        return self.out / "result.json"


def _scope6(scope: str) -> str:
    return hashlib.sha256(scope.encode()).hexdigest()[:6] if scope else ""


def _workspace_scope(scope: str) -> str:
    return hashlib.sha256(scope.encode()).hexdigest()[:12] if scope else "shared000000"


def job_key(tier: str, cand_hash: str, session: str = "", rerun: int = 0, scope: str = "", audit: int = 0) -> str:
    """Content-addressed job id; independent scopes never share cached oracle work."""
    return f"{tier.lower()}-{cand_hash}" + (f"-{session}" if tier in ("T3", "T4") and session else "") + \
        (f"-r{rerun}" if rerun else "") + (f"-a{audit}" if audit else "") + (f"-{_scope6(scope)}" if scope else "")


def ws_key(cand_hash: str, scope: str = "") -> str:
    # Fixed-width scope tags keep path-dependent compiler output comparable across arms.
    # The shared tag cannot collide with a hexadecimal independent-scope digest.
    return f"ws-{cand_hash}-{_workspace_scope(scope)}"


def dir_size_mb(path: str | Path) -> float:
    tot = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                tot += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return tot / (1 << 20)


def quota_ok(shm_root: str, need_mb: float, cap_mb: float = 6144.0) -> tuple[bool, float]:
    used = sum(dir_size_mb(p) for p in Path(shm_root).glob("job-*")) if Path(shm_root).exists() else 0.0
    return used + need_mb <= cap_mb, used


def _make_user_writable(root: Path) -> None:
    """chmod u+w on `root` and everything below it (never follows symlinks, never touches anything outside root)."""
    if root.is_symlink() or not root.exists():
        return
    os.chmod(root, os.stat(root).st_mode | 0o700)
    for cur, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(cur, n)
            if not os.path.islink(p):
                os.chmod(p, os.stat(p).st_mode | (0o700 if os.path.isdir(p) else 0o200))


def copy_workspace(base_repo: str | Path, dst: str | Path) -> None:
    """Copy the SnugPy tree (scripts, configs, snugpy_build, tests, benchmarks) without build products, then link the
    shared read-only `sources/`. Works when the base is read-only (a-w): the copy is made user-writable (configs and
    patches are edited in the copy) before the symlink is created; on any failure the partial copy is removed."""
    base_repo, dst = Path(base_repo), Path(dst)
    assert_not_under(base_repo, dst)
    try:
        shutil.copytree(base_repo, dst, symlinks=True, ignore=lambda d, names: [n for n in names if n in COPY_IGNORE
                                                                              and Path(d) == base_repo])
        _make_user_writable(dst)
        (dst / "sources").symlink_to(base_repo / "sources")
    except BaseException:
        if dst.exists() and not dst.is_symlink():
            _make_user_writable(dst)
            shutil.rmtree(dst, ignore_errors=True)
        raise


# -- command construction (pure) --------------------------------------------------------------------------------------
def wrap(argv: list[str], cores: str, nice: int = 19, ionice: bool = True, cap_s: int | None = None) -> list[str]:
    cmd = ["taskset", "-c", cores, "nice", "-n", str(nice)]
    if ionice:
        cmd += ["ionice", "-c3"]
    if cap_s:
        cmd += ["timeout", "-k", "30", str(int(cap_s))]
    return cmd + argv


def env_for(layout: Layout, toolchain: str = TOOLCHAIN) -> dict:
    """Environment of `snugpy_build.cli` steps (build, measure, smoke, full gate). Amendment 1: the baseline patch makes
    static-lean link the toolchain env's libs, so SNUGPY_CONDA_PREFIX and LD_LIBRARY_PATH point there (same as P0)."""
    return {"PATH": f"{toolchain}/bin:/usr/bin:/bin", "PYTHONPATH": str(layout.ws), "TMPDIR": str(layout.tmp),
            "HOME": str(layout.work / "home"), "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1",
            "SNUGPY_COMMIT": SNUGPY_COMMIT, "SNUGPY_CONDA_PREFIX": toolchain, "LD_LIBRARY_PATH": f"{toolchain}/lib"}


def run_env_for(layout: Layout, toolchain: str = TOOLCHAIN) -> dict:
    """Environment for RUNNING the built interpreter (regrtest): no PYTHONPATH, system PATH, toolchain libs (as in P0)."""
    return {"PATH": "/usr/bin:/bin", "TMPDIR": str(layout.tmp), "HOME": str(layout.work / "home"), "LC_ALL": "C",
            "PYTHONDONTWRITEBYTECODE": "1", "LD_LIBRARY_PATH": f"{toolchain}/lib"}


def timing_env_for(layout: Layout, code_dir: str, toolchain: str = TOOLCHAIN) -> dict:
    """Environment of the timing harness (code from `code_dir`); LD_LIBRARY_PATH is inherited by both A/B sides alike."""
    return dict(run_env_for(layout, toolchain), PYTHONPATH=code_dir)


def build_argv(py: str, jobs: int = 4) -> list[str]:
    return [py, "-m", "snugpy_build.cli", "build", VERSION, PROFILE, TARGET, "--jobs", str(jobs)]


def smoke_argv(py: str) -> list[str]:
    return [py, "-m", "snugpy_build.cli", "test", VERSION, PROFILE, TARGET, "--smoke", "--no-zerodep"]


def measure_argv(py: str) -> list[str]:
    return [py, "-m", "snugpy_build.cli", "measure", VERSION, PROFILE, TARGET]


def regrtest_argv(layout: Layout, modules: list[str], jobs: int = 2, timeout_s: int = 300) -> list[str]:
    return [str(layout.prefix / "bin" / "python3"), "-m", "test", f"-j{jobs}", "--timeout", str(timeout_s), *modules]


def full_gate_argv(py: str, jobs: int = 4) -> list[str]:
    return [py, "-m", "snugpy_build.cli", "test", VERSION, PROFILE, TARGET, "--full", "--network", "--jobs", str(jobs)]


def timing_argv(py: str, cand_py: str, base_py: str, out_json: str, pairs: int = 10, workloads: str = "dev") -> list[str]:
    return [py, "-m", "research.v1_scale.snugpy.timing_ab", "--cand", cand_py, "--base", base_py, "--pairs", str(pairs),
            "--workloads", workloads, "--out", out_json]


def heldout_argv(py: str, cand_py: str, base_py: str, out_json: str, pairs: int = 10) -> list[str]:
    return timing_argv(py, cand_py, base_py, out_json, pairs, workloads="heldout")


# -- parsing ----------------------------------------------------------------------------------------------------------
_RESULT = re.compile(r"^(?:== )?Result: (\w+)", re.M)
_FAILED = re.compile(r"^(?:\d+:\d+:\d+ \S+ )?(?:test_\w+) failed", re.M)
_FAIL_LIST = re.compile(r"^\s*(?:\d+ tests? failed:|failed:)\s*(.*)$", re.M)


def parse_regrtest(out: str) -> dict:
    m = _RESULT.search(out)
    failed = []
    for mm in re.finditer(r"^\d+ tests? failed:\n((?:\s+test_\w+.*\n?)+)", out, re.M):
        failed += re.findall(r"test_\w+", mm.group(1))
    for mm in re.finditer(r"^(test_\w+) failed", out, re.M):
        failed.append(mm.group(1))
    failed = sorted(set(failed))
    return {"result": (m.group(1) if m else "UNKNOWN"), "ok": bool(m and m.group(1) == "SUCCESS"), "failed": failed}


def parse_metrics_json(text: str) -> dict:
    d = json.loads(text)
    return {"core_stripped_bytes": d.get("core_stripped_bytes"), "startup_ms": d.get("startup_ms_median"),
            "rss_kib": d.get("rss_kib")}


# two-sided 95% Student t critical values by degrees of freedom (pairs - 1); df > 30 uses the df=30 value 2.042, which is
# >= the true value for every larger df (conservative: the half-width is never understated)
_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201,
        12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086, 21: 2.080,
        22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042}


def t_crit(df: int) -> float:
    if df < 1:
        return float("inf")
    return _T95.get(df, 2.042)


def ab_stats(base: list[float], cand: list[float], control: list[float] | None = None, higher_better: bool = False) -> dict:
    """Interleaved A/B statistics (paired by index): mean delta (cand - base), 95% CI half-width, and the control
    (baseline-vs-baseline) half-width, then the protocol 4b rule."""
    from research.v1_scale.snugpy.oracle_backend import noise_rule
    n = min(len(base), len(cand))
    d = [cand[i] - base[i] for i in range(n)]
    mean = statistics.fmean(d)
    sd = statistics.stdev(d) if n > 1 else float("inf")
    hw = t_crit(n - 1) * sd / math.sqrt(n)
    chw = 0.0
    if control:
        c = [control[i] - base[i] for i in range(min(len(control), len(base)))]
        chw = (t_crit(len(c) - 1) * statistics.stdev(c) / math.sqrt(len(c))) if len(c) > 1 else float("inf")
    bv = statistics.fmean(base)
    return {"delta": mean, "hw": hw, "control_hw": chw, "significant": noise_rule(mean, bv, hw, chw), "pairs": n,
            "higher_better": higher_better}


# -- backend ----------------------------------------------------------------------------------------------------------
PATCH_KEYS = ("script_sha256", "profiles_sha256_before", "profiles_sha256_after")


class LiveBackend:
    name = "live"

    def __init__(self, base_dir: str = BASE_DIR, shm_root: str = "/dev/shm/snugpy-flagship", out_root: str = "",
                 build_cores: str = "36-47", timing_cores: str = "12-15", toolchain: str = TOOLCHAIN,
                 harness_py: str = "/homes/pding/ml_lab/envs/pyco/bin/python3.12", jobs: int = 4,
                 regrtest_list: str = "", allow_exec: bool = False, quota_mb: float = 6144.0,
                 code_dir: str = "/var/tmp/pding/snugpy-flagship/code", expected_patch: dict | None = None):
        self.base_dir, self.shm_root, self.out_root = base_dir, shm_root, out_root
        self.build_cores, self.timing_cores, self.toolchain = build_cores, timing_cores, toolchain
        self.py, self.jobs, self.allow_exec, self.quota_mb = harness_py, jobs, allow_exec, quota_mb
        self.code_dir = code_dir
        if expected_patch is not None and not all(expected_patch.get(k) for k in PATCH_KEYS):
            raise ValueError(f"expected_patch must carry {PATCH_KEYS}")
        self.expected_patch = expected_patch  # P0 baseline-patch.json record: script + profiles.toml sha256 pins
        self.regrtest = [ln.strip() for ln in (Path(regrtest_list).read_text().splitlines() if regrtest_list else [])
                         if ln.strip() and not ln.startswith("#")]
        assert_not_under(base_dir, shm_root)
        assert_not_under(base_dir, out_root or "/var/tmp/pding/snugpy-flagship/out")

    def layout(self, tier: str, cand: dict, ctx: dict) -> Layout:
        scope = ctx.get("scope", "")
        return Layout(self.base_dir, self.shm_root, self.out_root or "/var/tmp/pding/snugpy-flagship/out",
                      job_key(tier, cand["hash"], ctx.get("session", ""), int(ctx.get("rerun", 0)), scope,
                              int(ctx.get("audit", 0))),
                      ws_key(cand["hash"], scope))

    def candidate_profile(self, profiles_toml: str, cand: dict) -> dict:
        prof = parse_profile_table(profiles_toml, PROFILE)
        for m in sorted(cand["members"], key=hypothesis_hash):
            prof = apply_delta_to_profile(prof, m.get("config_delta") or {})
        return prof

    def plan(self, tier: str, cand: dict, ctx: dict | None = None) -> list[dict]:
        """Steps for one tier (no side effects). Build steps run on build cores; timing steps on timing cores. Every cap
        comes from `tiers.STEP_CAPS`, the table the queue leases are derived from. T2-T4 reuse the T1 workspace of the
        same candidate (and scope): `L.ws`/`L.prefix` do not depend on the tier."""
        ctx = ctx or {}
        L = self.layout(tier, cand, ctx)
        caps = STEP_CAPS[tier]
        env, renv = env_for(L, self.toolchain), run_env_for(L, self.toolchain)
        tenv = timing_env_for(L, self.code_dir, self.toolchain)
        tc_py = f"{self.toolchain}/bin/python3"
        cand_py = str(L.prefix / "bin" / "python3")
        steps = []
        if tier == "T1":
            steps += [{"name": "copy", "kind": "py", "fn": "prepare", "cap": caps["copy"]},
                      {"name": "build", "argv": wrap(build_argv(tc_py, self.jobs), self.build_cores, cap_s=caps["build"]),
                       "cwd": str(L.ws), "env": env, "cap": caps["build"], "parse": "build"},
                      {"name": "measure_size", "argv": wrap(measure_argv(tc_py), self.build_cores, cap_s=caps["measure_size"]),
                       "cwd": str(L.ws), "env": env, "cap": caps["measure_size"], "parse": "metrics"}]
        elif tier == "T2":
            steps += [{"name": "smoke", "argv": wrap(smoke_argv(tc_py), self.build_cores, cap_s=caps["smoke"]), "cwd": str(L.ws),
                       "env": env, "cap": caps["smoke"], "parse": "smoke"},
                      {"name": "regrtest_dev", "argv": wrap(regrtest_argv(L, self.regrtest), self.build_cores,
                                                            cap_s=caps["regrtest_dev"]),
                       "cwd": str(L.ws), "env": renv, "cap": caps["regrtest_dev"], "parse": "regrtest"}]
        elif tier == "T3":
            out = str(L.out / "timing.json")
            steps += [{"name": "timing_ab", "argv": wrap(timing_argv(self.py, cand_py, ctx.get("baseline_py", ""), out),
                                                         self.timing_cores, cap_s=caps["timing_ab"]),
                       "cwd": str(L.ws), "env": tenv, "cap": caps["timing_ab"], "parse": "timing", "exclusive_timing": True,
                       "needs_baseline_py": True}]
        elif tier == "T4":
            out = str(L.out / "heldout.json")
            steps += [{"name": "full_gate", "argv": wrap(full_gate_argv(tc_py, self.jobs), self.build_cores,
                                                         cap_s=caps["full_gate"]),
                       "cwd": str(L.ws), "env": env, "cap": caps["full_gate"], "parse": "gate_full"},
                      {"name": "heldout", "argv": wrap(heldout_argv(self.py, cand_py, ctx.get("baseline_py", ""), out),
                                                       self.timing_cores, cap_s=caps["heldout"]),
                       "cwd": str(L.ws), "env": tenv, "cap": caps["heldout"], "parse": "heldout", "exclusive_timing": True,
                       "needs_baseline_py": True}]
        else:
            raise ValueError(tier)
        return steps

    def prepare(self, cand: dict, ctx: dict) -> Layout:
        """Create the isolated workspace for one candidate (T1). Raises GuardError if it would touch the base. Order:
        copy, amendment-1 baseline patch (identical for every arm), candidate profile override, candidate patches."""
        L = self.layout("T1", cand, ctx)
        ok, used = quota_ok(self.shm_root, 700.0, self.quota_mb)
        if not ok:
            raise GuardError(f"/dev/shm quota: {used:.0f} MB used of {self.quota_mb:.0f} MB")
        _rmtree_writable(L.tmp)
        L.tmp.mkdir(parents=True, exist_ok=True)
        L.work.mkdir(parents=True, exist_ok=True)
        (L.work / "home").mkdir(exist_ok=True)
        L.out.mkdir(parents=True, exist_ok=True)
        copy_workspace(self.base_dir, L.ws)
        rec = baseline_patch.apply(L.ws)
        (L.out / "baseline-patch.json").write_text(json.dumps(rec, indent=1) + "\n")
        pt = (L.ws / "configs" / "profiles.toml")
        text = pt.read_text()
        pt.write_text(render_profile_override(text, PROFILE, self.candidate_profile(text, cand)))
        # Full digests prevent distinct patches from aliasing in the shared patch directory.
        for m in sorted((m for m in cand["members"] if m.get("patch", "").strip()), key=lambda m: patch_digest(m["patch"])):
            d = L.ws / "patches" / VERSION
            d.mkdir(parents=True, exist_ok=True)
            (d / f"cand-{patch_digest(m['patch'])}.patch").write_text(
                m["patch"] if m["patch"].endswith("\n") else m["patch"] + "\n")
        return L

    def cleanup(self, cand: dict, ctx: dict, tier: str = "T1") -> None:
        L = self.layout(tier, cand, ctx)
        _rmtree_writable(L.work)
        _rmtree_writable(L.tmp)

    # -- execution ----------------------------------------------------------------------------------------------
    def check_patch_record(self, L: Layout) -> str | None:
        """None if this workspace carries exactly the pinned amendment-1 patch, else a reason string."""
        exp = self.expected_patch or {}
        got = json.loads((L.out / "baseline-patch.json").read_text())
        for k in PATCH_KEYS:   # a key missing on either side is a failure, never a vacuous match
            if not got.get(k) or not exp.get(k) or got[k] != exp[k]:
                return f"{k}: {got.get(k)} != pinned {exp.get(k)}"
        return None

    def run(self, tier: str, cand: dict, ctx: dict) -> dict:
        if not self.allow_exec:
            raise GuardError("LiveBackend.run needs allow_exec=True (lambda10 live mode only)")
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("SnugPy live oracle")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise GuardError("needs MANSIO_STAGE_D_APPROVAL=1")
        if not self.expected_patch:
            raise GuardError("LiveBackend needs expected_patch (the P0 baseline-patch.json record): no arm may build without it")
        invalid = validate_live_candidate(cand)
        if invalid:
            return {"tier": tier, "ok": False, "cls": invalid, "cost_s": 0.0, "metrics": {}, "gates": {},
                    "timing": {}, "improved": {}, "extra": {"live": True}}
        t0 = time.time()
        L = self.layout(tier, cand, ctx)
        r = self._read_result(L)
        if r is not None:  # idempotent re-claim: a completed job output is reused, never rebuilt
            r.setdefault("extra", {})["reused"] = True
            return r
        res = {"tier": tier, "ok": True, "cls": None, "cost_s": 0.0, "metrics": {}, "gates": {}, "timing": {},
               "improved": {}, "extra": {"live": True}}
        keep = False
        try:
            res = self._run_steps(tier, cand, ctx, L, res, t0)
            # keep the workspace for the next tier when this tier succeeded (a later tier exists), or when a T2-T4 job hit an
            # infrastructure failure (the retry reuses the T1 tree); candidate failures and T4 completion free it
            # a T2 candidate failure keeps the tree too: the controller may queue a false-reject audit that reuses it, and it
            # drops the tree itself (cleanup) when no audit follows; run end drops anything left
            keep = (bool(res["ok"]) and tier != "T4") or (tier != "T1" and str(res.get("cls")).startswith("infra_error")) \
                or (tier == "T2" and not res["ok"] and not str(res.get("cls")).startswith("infra_error")) \
                or (tier == "T3" and str(res.get("cls")).startswith("timeout:") and int(ctx.get("timeouts", 0)) < 1)  # one timeout retry
            return res
        except Exception as e:  # harness/host problem: typed infra_error, never a candidate verdict (Ctrl-C/exit propagate)
            res = self._infra(res, L, t0, f"harness:{type(e).__name__}", str(e)[:200])
            keep = tier != "T1"   # a retried T2-T4 job needs the T1 tree; a half-built T1 tree is always discarded
            return res
        finally:
            if not keep:
                _rmtree_writable(L.work)

    @staticmethod
    def _read_result(L: Layout) -> dict | None:
        try:
            r = json.loads(L.result_json.read_text())
            return r if isinstance(r, dict) and "ok" in r else None
        except (OSError, ValueError):
            return None  # missing or torn file: the job is repeated

    def _run_steps(self, tier: str, cand: dict, ctx: dict, L: Layout, res: dict, t0: float) -> dict:
        L.out.mkdir(parents=True, exist_ok=True)
        if tier == "T1":
            _rmtree_writable(L.work)  # a crashed earlier attempt may have left a partial tree
        else:
            py = L.prefix / "bin" / "python3"
            if not py.exists():
                return self._infra(res, L, t0, "workspace_missing", f"{py} (T1 tree gone; rebuild the candidate)")
        for step in self.plan(tier, cand, ctx):
            if step.get("kind") == "py":
                try:
                    self.prepare(cand, ctx)
                except GuardError as e:
                    return self._infra(res, L, t0, "quota", str(e))
                why = self.check_patch_record(L)
                if why:
                    return self._infra(res, L, t0, "baseline_patch_mismatch", why)
                res["extra"]["baseline_patch"] = json.loads((L.out / "baseline-patch.json").read_text())
                build_path = L.results / "build.json"
                if build_path.exists():
                    res["extra"]["build_sha256"] = hashlib.sha256(build_path.read_bytes()).hexdigest()
                    (L.out / "build.json").write_bytes(build_path.read_bytes())
                continue
            if step.get("needs_baseline_py") and not (ctx.get("baseline_py") and Path(ctx["baseline_py"]).exists()):
                return self._infra(res, L, t0, "baseline_py_missing", str(ctx.get("baseline_py")))
            try:
                p = subprocess.run(step["argv"], cwd=step["cwd"], env=step["env"], capture_output=True, text=True,
                                   timeout=step["cap"] + STEP_GRACE_S)
            except subprocess.TimeoutExpired:   # even `timeout -k` did not end it: a hang of the candidate's step
                return self._fail(res, L, f"timeout:{step['name']}", t0)
            logtxt = (p.stdout or "")[-20000:] + (p.stderr or "")[-5000:]
            (L.out / f"{step['name']}.log").write_text(logtxt)
            kind = step.get("parse")
            if kind == "build":
                build_path = L.results / "build.json"
                if build_path.exists():
                    res["extra"]["build_sha256"] = hashlib.sha256(build_path.read_bytes()).hexdigest()
                    (L.out / "build.json").write_bytes(build_path.read_bytes())
            if kind == "metrics" and (L.results / "metrics.json").exists():
                metrics_path = L.results / "metrics.json"
                res["extra"]["metrics_sha256"] = hashlib.sha256(metrics_path.read_bytes()).hexdigest()
                (L.out / "metrics.json").write_bytes(metrics_path.read_bytes())
            if p.returncode != 0:
                # host faults first: they say nothing about the candidate and are never shared as negative evidence
                why = self._host_fault(logtxt)
                if why:
                    return self._infra(res, L, t0, why, step["name"])
                if p.returncode == 124:   # `timeout` fired: the step hung or ran past its cap (candidate-attributable)
                    return self._fail(res, L, f"timeout:{step['name']}", t0)
                if p.returncode == 137 or p.returncode < 0 or p.returncode in (134, 139):   # KILL/ABRT/SEGV
                    return self._fail(res, L, f"crash:{step['name']}", t0)
            if kind in ("timing", "heldout"):
                if p.returncode == 3:   # timing_ab: a workload failed on a candidate/baseline interpreter (WorkloadFailed)
                    return self._fail(res, L, f"crash:{step['name']}", t0)
                if p.returncode != 0:
                    return self._infra(res, L, t0, "harness:" + step["name"], f"rc={p.returncode}")
                tj = json.loads((L.out / ("timing.json" if kind == "timing" else "heldout.json")).read_text())
                slim = {d: {k: v[k] for k in ("delta", "hw", "control_hw", "significant", "pairs")} for d, v in tj.items()}
                if kind == "timing":
                    res["timing"] = slim
                else:
                    res["extra"]["heldout"] = slim
            elif kind == "regrtest":
                rr = parse_regrtest(p.stdout + p.stderr)
                res["gates"]["regrtest_dev"] = rr["ok"]
                if not rr["ok"]:
                    return self._fail(res, L, "gate:regrtest_dev", t0, rr["failed"][:10])
            elif p.returncode != 0:
                cls = {"build": "build_error", "metrics": "measure_failed", "smoke": "gate:smoke",
                       "gate_full": "gate:full_regression"}.get(kind, f"{step['name']}_failed")
                return self._fail(res, L, cls, t0)
            elif kind == "metrics":
                metrics_path = L.results / "metrics.json"
                res["metrics"] = parse_metrics_json(metrics_path.read_text())
        res["cost_s"] = round(time.time() - t0, 2)
        self._write_result(L, res)
        return res

    def _host_fault(self, log: str) -> str | None:
        """Typed host faults: out of space/quota (also the /dev/shm watcher's kill) -> `disk`."""
        low = log.lower()
        if "no space left on device" in low or "disk quota exceeded" in low or "errno 28" in low:
            return "disk"
        if "af_unix path too long" in low or "file name too long" in low or "filename too long" in low:
            return "host:path_too_long"   # environment (deep path), never a candidate property (Amendment 5)
        try:
            if dir_size_mb(self.shm_root) > self.quota_mb:
                return "disk"
        except OSError:
            pass
        return None

    @staticmethod
    def _write_result(L: Layout, res: dict) -> None:
        L.out.mkdir(parents=True, exist_ok=True)
        tmp = L.out / "result.json.tmp"
        with open(tmp, "w") as f:
            f.write(json.dumps(res))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, L.result_json)  # atomic: a reader sees the whole result or none

    def _fail(self, res: dict, L: Layout, cls: str, t0: float, failed: list | None = None) -> dict:
        res.update(ok=False, cls=cls, cost_s=round(time.time() - t0, 2))
        if failed:
            res["extra"]["failed"] = failed
        self._write_result(L, res)
        return res

    def _infra(self, res: dict, L: Layout, t0: float, kind: str, detail: str = "") -> dict:
        """Typed infrastructure failure. NOT cached as result.json (a re-claim of the same job runs again) and the
        controller never turns it into shared negative evidence."""
        res.update(ok=False, cls=f"infra_error:{kind}", cost_s=round(time.time() - t0, 2))
        res["extra"]["infra_detail"] = detail
        try:
            L.out.mkdir(parents=True, exist_ok=True)
            (L.out / "infra.json").write_text(json.dumps(res))
        except OSError:
            pass
        return res


def patch_digest(patch: str) -> str:
    return hashlib.sha256(normalize_patch(patch).encode()).hexdigest()


def validate_live_candidate(cand: dict) -> str | None:
    members = cand.get("members")
    if not isinstance(members, list) or not members:
        return "t0:empty_candidate"
    hashes = []
    for member in members:
        if not isinstance(member, dict):
            return "t0:schema"
        hypothesis = Hypothesis.from_json(member)
        ok, why = t0_check(hypothesis)
        if not ok:
            return why
        if hypothesis.family in ("F3", "F4"):
            return "t0:live_post_pack_unimplemented"
        digest = hypothesis_hash(hypothesis)
        if member.get("hash", digest) != digest:
            return "t0:member_hash_mismatch"
        hashes.append(digest)
    member_hashes = cand.get("member_hashes", hashes)
    if not isinstance(member_hashes, list) or not all(isinstance(h, str) for h in member_hashes) \
            or sorted(hashes) != sorted(member_hashes):
        return "t0:member_hashes_mismatch"
    expected = hashes[0] if len(hashes) == 1 else candidate_hash(hashes)
    return None if cand.get("hash") == expected else "t0:candidate_hash_mismatch"


def _rmtree_writable(path: Path) -> None:
    _make_user_writable(Path(path))
    shutil.rmtree(path, ignore_errors=True)
