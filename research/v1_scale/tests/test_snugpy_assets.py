import json
import os
import subprocess
import sys
from pathlib import Path

from research.v1_scale.snugpy import manifest as M
from research.v1_scale.snugpy.timing_ab import run_pairs

SN = Path(M.__file__).parent


def test_heldout_kernels_self_check_and_detect_wrong_value():
    from research.v1_scale.snugpy.heldout import kernels as K
    assert len(K.KERNELS) >= 6 and set(K.EXPECTED) == set(K.KERNELS)
    for name in K.KERNELS:
        r = subprocess.run([sys.executable, str(SN / "heldout" / "kernels.py"), name], capture_output=True, text=True)
        assert r.returncode == 0 and f"{name} OK" in r.stdout, (name, r.stdout, r.stderr)
    src = (SN / "heldout" / "kernels.py").read_text().replace(K.EXPECTED["csv"], "0" * 16)
    r = subprocess.run([sys.executable, "-c", src, "csv"], capture_output=True, text=True)
    assert r.returncode == 3 and "WRONG" in r.stdout


def test_timing_ab_same_interpreter_is_not_significant():
    r = run_pairs(sys.executable, sys.executable, 3, "dev")
    assert set(r) == {"startup_ms", "rss_kib", "throughput"} and r["startup_ms"]["pairs"] == 3
    assert not r["rss_kib"]["significant"]
    h = run_pairs(sys.executable, sys.executable, 2, "heldout", measure=lambda py: {"throughput": 1.0})
    assert h["throughput"]["delta"] == 0.0


def test_manifest_hashes_and_not_frozen():
    m = M.build_manifest("abc")
    assert m["frozen"] is False and len(m["regrtest_dev"]["modules"]) >= 30
    assert any(k.endswith("kernels.py") for k in m["heldout_kit"]) and "live_backend.py" in m["adapter_sources"]
    json.dumps(m)
    assert "ROSETTA" not in json.dumps(m)


def _env(**kw):
    return {"PATH": "/usr/bin:/bin", **kw}  # never inherits MANSIO_STAGE_D_APPROVAL or P0_* from the caller


def test_p0_script_dry_and_guards(tmp_path):
    sh = SN / "protocol" / "p0_baseline.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    out_dir, shm_dir = tmp_path / "p0out", tmp_path / "p0shm"
    # refusal: a real (non-dry) run without the approval variable can never start, on any host
    r = subprocess.run(["bash", str(sh)], capture_output=True, text=True,
                       env=_env(P0_DRY="0", P0_OUT=str(out_dir), P0_SHM=str(shm_dir)))
    assert r.returncode == 2 and ("lambda10" in r.stderr or "APPROVAL" in r.stderr)
    assert not out_dir.exists() and not shm_dir.exists()
    d = subprocess.run(["bash", str(sh)], capture_output=True, text=True,
                       env=_env(P0_DRY="1", P0_OUT=str(out_dir), P0_SHM=str(shm_dir)))
    assert d.returncode == 0
    out = d.stdout
    assert not out_dir.exists() and not shm_dir.exists()  # a dry run creates nothing
    assert "taskset -c 36-47 nice -n 19 ionice -c3" in out and "--jobs 4" in out and "taskset -c 12-15" in out
    assert out.index("build baseline-ref") < out.index("noise floor")  # timing strictly after the build
    assert f"rm -rf {shm_dir}" in out and "timeout -k 30" in out and "heldout_compare.py" in out


def test_p0_script_has_trap_pipefail_and_no_masking_tail():
    t = (SN / "protocol" / "p0_baseline.sh").read_text()
    assert "trap cleanup EXIT" in t and "trap 'exit 130' INT" in t and "trap 'exit 143' TERM" in t and "trap 'exit 129' HUP" in t
    assert "kill_session TERM" in t and "pgrep -s $$" in t and "setsid -w bash" in t and "chmod -R u+w" in t
    assert "kill_session TERM \"$BASHPID\"" in t and "6144" in t and "freeze-check-post-build" in t
    assert "; tail -3" not in t and "SNUGPY_COMMIT" in t and "PYTHONDONTWRITEBYTECODE=1" in t
    assert t.count("set -o pipefail") >= 4


def test_p0_freeze_check_with_tiny_fake_base(tmp_path):
    base = tmp_path / "base"
    (base / "snugpy" / "sub").mkdir(parents=True)
    (base / "snugpy" / "a.txt").write_text("a")
    (base / "snugpy" / "sub" / "b.txt").write_text("b")
    lines = subprocess.run("find . -type f -print0 | sort -z | xargs -0 sha256sum", shell=True, cwd=base / "snugpy",
                           capture_output=True, text=True, check=True).stdout
    (base / "MANIFEST.sha256").write_text(lines)
    assert lines.splitlines()[0].split("  ")[1].startswith("./")
    sh = SN / "protocol" / "p0_baseline.sh"
    env = _env(P0_STEP="freeze", SNUGPY_BASE=str(base / "snugpy"))
    ok = subprocess.run(["bash", str(sh)], capture_output=True, text=True, env=env)
    assert ok.returncode == 0 and "base-manifest-ok" in ok.stdout
    (base / "snugpy" / "a.txt").write_text("tampered")
    bad = subprocess.run(["bash", str(sh)], capture_output=True, text=True, env=env)
    assert bad.returncode != 0


def test_heldout_record_mode_and_compare(tmp_path):
    from research.v1_scale.snugpy.heldout import kernels as K
    r = subprocess.run([sys.executable, str(SN / "heldout" / "kernels.py"), "csv", "--record"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("csv RECORD ")  # record mode never fails on a differing value
    sys.path.insert(0, str(SN / "protocol"))
    import heldout_compare as HC
    good = "\n".join(f"{n} RECORD {v}" for n, v in K.EXPECTED.items())
    assert HC.compare(good)["ok"]
    bad = good.replace(K.EXPECTED["json"], "0" * 16)
    res = HC.compare(bad)
    assert not res["ok"] and set(res["differ"]) == {"json"}
    assert set(HC.compare("")["differ"]) == set(K.KERNELS)  # missing records count as differing
    rec = tmp_path / "rec.txt"
    rec.write_text(bad)
    p = subprocess.run([sys.executable, str(SN / "protocol" / "heldout_compare.py"), str(rec), str(tmp_path / "o.json")],
                       capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(SN.parents[2])})
    assert p.returncode == 3 and "json differs" in p.stdout
    assert json.loads((tmp_path / "o.json").read_text())["differ"]["json"]["baseline_ref"] == "0" * 16  # recorded before exit


def test_copy_workspace_from_readonly_base(tmp_path):
    import stat
    from research.v1_scale.snugpy.live_backend import copy_workspace
    base = tmp_path / "base" / "snugpy"
    (base / "configs").mkdir(parents=True)
    (base / "configs" / "profiles.toml").write_text("x")
    (base / "sources" / "cpython-3.14.9").mkdir(parents=True)
    (base / "sources" / "cpython-3.14.9" / "configure").write_text("c")
    (base / "build").mkdir()
    (base / "build" / "junk").write_text("j")  # COPY_IGNORE entry
    def listing():
        return sorted((str(p.relative_to(base)), stat.S_IMODE(p.lstat().st_mode), p.lstat().st_mtime_ns)
                      for p in [base, *base.rglob("*")])
    for p in [*base.rglob("*"), base]:
        os.chmod(p, p.lstat().st_mode & ~0o222)
    before = listing()
    dst = tmp_path / "shm" / "ws"
    dst.parent.mkdir()
    try:
        copy_workspace(base, dst)
        assert (dst / "sources").is_symlink() and os.readlink(dst / "sources") == str(base / "sources")
        assert not (dst / "build").exists()
        (dst / "configs" / "profiles.toml").write_text("edited")  # the copy is writable
        os.chmod(dst, 0o755)
        assert listing() == before and (base / "configs" / "profiles.toml").read_text() == "x"  # base untouched
    finally:
        for p in [base, *base.rglob("*")]:
            if not p.is_symlink():
                os.chmod(p, p.lstat().st_mode | 0o700)


def test_copy_workspace_failure_leaves_no_readonly_partial_tree(tmp_path, monkeypatch):
    from research.v1_scale.snugpy import live_backend as LB
    base = tmp_path / "base" / "snugpy"
    (base / "configs").mkdir(parents=True)
    (base / "configs" / "p.toml").write_text("x")
    os.chmod(base / "configs" / "p.toml", 0o444)
    os.chmod(base / "configs", 0o555)
    dst = tmp_path / "ws"
    orig = Path.symlink_to
    def boom(self, *a, **k):
        raise OSError("boom")
    monkeypatch.setattr(Path, "symlink_to", boom)
    try:
        try:
            LB.copy_workspace(base, dst)
            raise AssertionError("expected failure")
        except OSError:
            pass
        assert not dst.exists()
    finally:
        monkeypatch.setattr(Path, "symlink_to", orig)
        os.chmod(base / "configs", 0o755)
