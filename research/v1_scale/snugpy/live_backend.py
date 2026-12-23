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

import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path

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
    def __init__(self, base_dir: str, shm_root: str, out_root: str, key: str):
        self.base = Path(base_dir)
        self.repo = self.base  # the frozen SnugPy checkout
        self.work = Path(shm_root) / f"job-{key}"          # build trees, regrtest TMPDIR (RAM, deleted after the job)
        self.ws = self.work / "ws"                          # copied workspace root
        self.out = Path(out_root) / "jobs" / key             # small outputs kept on disk (result.json, logs, patch)
        for p in (self.work, self.out):
            assert_not_under(self.base, p)
        self.prefix = self.ws / "out" / "v3.14.9" / TARGET / PROFILE
        self.results = self.ws / "results" / "v3.14.9" / TARGET / PROFILE
        self.tmp = self.work / "tmp"

    @property
    def result_json(self) -> Path:
        return self.out / "result.json"


def job_key(tier: str, cand_hash: str, session: str = "", rerun: int = 0) -> str:
    return f"{tier.lower()}-{cand_hash}" + (f"-{session}" if tier in ("T3", "T4") and session else "") + \
        (f"-r{rerun}" if rerun else "")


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
    return {"PATH": f"{toolchain}/bin:/usr/bin:/bin", "PYTHONPATH": str(layout.ws), "TMPDIR": str(layout.tmp),
            "HOME": str(layout.work / "home"), "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}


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


def ab_stats(base: list[float], cand: list[float], control: list[float] | None = None, higher_better: bool = False) -> dict:
    """Interleaved A/B statistics (paired by index): mean delta (cand - base), 95% CI half-width, and the control
    (baseline-vs-baseline) half-width, then the protocol 4b rule."""
    from research.v1_scale.snugpy.oracle_backend import noise_rule
    n = min(len(base), len(cand))
    d = [cand[i] - base[i] for i in range(n)]
    mean = statistics.fmean(d)
    sd = statistics.stdev(d) if n > 1 else float("inf")
    t = {5: 2.78, 6: 2.57, 7: 2.45, 8: 2.36, 9: 2.31, 10: 2.26, 15: 2.14, 20: 2.09}.get(n, 2.0)
    hw = t * sd / math.sqrt(n)
    chw = 0.0
    if control:
        c = [control[i] - base[i] for i in range(min(len(control), len(base)))]
        chw = (2.26 * statistics.stdev(c) / math.sqrt(len(c))) if len(c) > 1 else float("inf")
    bv = statistics.fmean(base)
    return {"delta": mean, "hw": hw, "control_hw": chw, "significant": noise_rule(mean, bv, hw, chw), "pairs": n,
            "higher_better": higher_better}


# -- backend ----------------------------------------------------------------------------------------------------------
class LiveBackend:
    name = "live"

    def __init__(self, base_dir: str = BASE_DIR, shm_root: str = "/dev/shm/snugpy-flagship", out_root: str = "",
                 build_cores: str = "36-47", timing_cores: str = "12-15", toolchain: str = TOOLCHAIN,
                 harness_py: str = "/homes/pding/ml_lab/envs/pyco/bin/python3.12", jobs: int = 4,
                 regrtest_list: str = "", allow_exec: bool = False, quota_mb: float = 6144.0,
                 code_dir: str = "/var/tmp/pding/snugpy-flagship/code"):
        self.base_dir, self.shm_root, self.out_root = base_dir, shm_root, out_root
        self.build_cores, self.timing_cores, self.toolchain = build_cores, timing_cores, toolchain
        self.py, self.jobs, self.allow_exec, self.quota_mb = harness_py, jobs, allow_exec, quota_mb
        self.code_dir = code_dir
        self.regrtest = [ln.strip() for ln in (Path(regrtest_list).read_text().splitlines() if regrtest_list else [])
                         if ln.strip() and not ln.startswith("#")]
        assert_not_under(base_dir, shm_root)
        assert_not_under(base_dir, out_root or "/var/tmp/pding/snugpy-flagship/out")

    def layout(self, tier: str, cand: dict, ctx: dict) -> Layout:
        return Layout(self.base_dir, self.shm_root, self.out_root or "/var/tmp/pding/snugpy-flagship/out",
                      job_key(tier, cand["hash"], ctx.get("session", ""), int(ctx.get("rerun", 0))))

    def candidate_profile(self, profiles_toml: str, cand: dict) -> dict:
        prof = parse_profile_table(profiles_toml, PROFILE)
        for m in cand["members"]:
            prof = apply_delta_to_profile(prof, m.get("config_delta") or {})
        return prof

    def plan(self, tier: str, cand: dict, ctx: dict | None = None) -> list[dict]:
        """Steps for one tier (no side effects). Build steps run on build cores; timing steps on timing cores."""
        ctx = ctx or {}
        L = self.layout(tier, cand, ctx)
        env = env_for(L, self.toolchain)
        tc_py = f"{self.toolchain}/bin/python3"
        steps = []
        if tier == "T1":
            steps += [{"name": "copy", "kind": "py", "fn": "prepare", "cap": 600},
                      {"name": "build", "argv": wrap(build_argv(tc_py, self.jobs), self.build_cores, cap_s=1800), "cwd": str(L.ws),
                       "env": env, "cap": 1800, "parse": "build"},
                      {"name": "measure_size", "argv": wrap(measure_argv(tc_py), self.build_cores, cap_s=900), "cwd": str(L.ws),
                       "env": env, "cap": 900, "parse": "metrics"}]
        elif tier == "T2":
            steps += [{"name": "smoke", "argv": wrap(smoke_argv(tc_py), self.build_cores, cap_s=900), "cwd": str(L.ws), "env": env,
                       "cap": 900, "parse": "smoke"},
                      {"name": "regrtest_dev", "argv": wrap(regrtest_argv(L, self.regrtest), self.build_cores, cap_s=1200),
                       "cwd": str(L.ws), "env": env, "cap": 1200, "parse": "regrtest"}]
        elif tier == "T3":
            out = str(L.out / "timing.json")
            steps += [{"name": "timing_ab", "argv": wrap(timing_argv(self.py, str(L.prefix / "bin" / "python3"),
                                                                     ctx.get("baseline_py", ""), out), self.timing_cores, cap_s=900),
                       "cwd": str(L.ws), "env": dict(env, PYTHONPATH=self.code_dir), "cap": 900,
                       "parse": "timing", "exclusive_timing": True}]
        elif tier == "T4":
            out = str(L.out / "heldout.json")
            steps += [{"name": "full_gate", "argv": wrap(full_gate_argv(tc_py, self.jobs), self.build_cores, cap_s=7200),
                       "cwd": str(L.ws), "env": env, "cap": 7200, "parse": "gate_full"},
                      {"name": "heldout", "argv": wrap(heldout_argv(self.py, str(L.prefix / "bin" / "python3"),
                                                                 ctx.get("baseline_py", ""), out),
                                                       self.timing_cores, cap_s=900), "cwd": str(L.ws), "env": env, "cap": 900,
                       "parse": "heldout", "exclusive_timing": True}]
        else:
            raise ValueError(tier)
        return steps

    def prepare(self, cand: dict, ctx: dict) -> Layout:
        """Create the isolated workspace for one candidate (T1). Raises GuardError if it would touch the base."""
        L = self.layout("T1", cand, ctx)
        ok, used = quota_ok(self.shm_root, 700.0, self.quota_mb)
        if not ok:
            raise GuardError(f"/dev/shm quota: {used:.0f} MB used of {self.quota_mb:.0f} MB")
        L.tmp.mkdir(parents=True, exist_ok=True)
        (L.work / "home").mkdir(exist_ok=True)
        L.out.mkdir(parents=True, exist_ok=True)
        copy_workspace(self.base_dir, L.ws)
        pt = (L.ws / "configs" / "profiles.toml")
        text = pt.read_text()
        pt.write_text(render_profile_override(text, PROFILE, self.candidate_profile(text, cand)))
        for m in cand["members"]:
            if m.get("patch", "").strip():
                d = L.ws / "patches" / VERSION
                d.mkdir(parents=True, exist_ok=True)
                (d / f"cand-{hash(m['patch']) & 0xffffffff:08x}.patch").write_text(m["patch"] if m["patch"].endswith("\n") else m["patch"] + "\n")
        return L

    def cleanup(self, cand: dict, ctx: dict, tier: str = "T1") -> None:
        L = self.layout(tier, cand, ctx)
        shutil.rmtree(L.work, ignore_errors=True)

    def run(self, tier: str, cand: dict, ctx: dict) -> dict:
        if not self.allow_exec:
            raise GuardError("LiveBackend.run needs allow_exec=True (lambda10 live mode only)")
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("SnugPy live oracle")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise GuardError("needs MANSIO_STAGE_D_APPROVAL=1")
        t0 = time.time()
        res = {"tier": tier, "ok": True, "cls": None, "cost_s": 0.0, "metrics": {}, "gates": {}, "timing": {},
               "improved": {}, "extra": {"live": True}}
        L = self.layout(tier, cand, ctx)
        if L.result_json.exists():  # idempotent re-claim: completed job output is reused, never rebuilt
            r = json.loads(L.result_json.read_text())
            r["extra"]["reused"] = True
            return r
        try:
            for step in self.plan(tier, cand, ctx):
                if step.get("kind") == "py":
                    self.prepare(cand, ctx)
                    continue
                p = subprocess.run(step["argv"], cwd=step["cwd"], env=step["env"], capture_output=True, text=True,
                                   timeout=step["cap"] + 60)
                (L.out).mkdir(parents=True, exist_ok=True)
                (L.out / f"{step['name']}.log").write_text((p.stdout or "")[-20000:] + (p.stderr or "")[-5000:])
                kind = step.get("parse")
                if kind == "metrics":
                    res["metrics"] = parse_metrics_json((L.results / "metrics.json").read_text())
                elif kind in ("timing", "heldout") and p.returncode == 0:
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
                    return self._fail(res, L, f"{step['name']}_failed" if kind != "build" else "build_error", t0)
            res["cost_s"] = round(time.time() - t0, 2)
            L.out.mkdir(parents=True, exist_ok=True)
            tmp = L.out / "result.json.tmp"
            tmp.write_text(json.dumps(res))
            os.replace(tmp, L.result_json)
            return res
        finally:
            if tier in ("T3", "T4"):
                pass  # the T1 tree is kept for T2-T4 of the same candidate and deleted by the controller (cleanup)

    def _fail(self, res: dict, L: Layout, cls: str, t0: float, failed: list | None = None) -> dict:
        res.update(ok=False, cls=cls, cost_s=round(time.time() - t0, 2))
        if failed:
            res["extra"]["failed"] = failed
        L.out.mkdir(parents=True, exist_ok=True)
        (L.out / "result.json").write_text(json.dumps(res))
        return res
