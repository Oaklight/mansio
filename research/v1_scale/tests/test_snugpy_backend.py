import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from research.v1_scale.snugpy import live_backend as LB
from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.hypothesis import Hypothesis, hypothesis_hash, t0_check
from research.v1_scale.snugpy.oracle_backend import SimBackend, lease_ms_for, make_candidate

PROFILES = Path.home() / "projects/snugpy/configs/profiles.toml"
SAMPLE = '''[profiles."static-lean"]
description = "x"
configure = ["--disable-shared"]
cflags = "-Oz -fno-ident"
cxxflags = "-Oz"
ldflags = "-no-pie -Wl,--gc-sections"
external_libs = "system"

[profiles.other]
cflags = "-O2"
'''


def test_profile_delta_and_override():
    prof = LB.parse_profile_table(SAMPLE, "static-lean")
    new = LB.apply_delta_to_profile(prof, {"cflags_add": ["-fno-plt"], "cflags_remove": ["-fno-ident"],
                                           "configure_add": ["--with-lto=thin"], "ldflags_add": ["-Wl,-z,norelro"]})
    assert new["cflags"] == "-Oz -fno-plt" and "--with-lto=thin" in new["configure"]
    out = LB.render_profile_override(SAMPLE, "static-lean", new)
    assert LB.parse_profile_table(out, "static-lean")["cflags"] == "-Oz -fno-plt"
    assert LB.parse_profile_table(out, "other")["cflags"] == "-O2"


def test_guard_blocks_base():
    with pytest.raises(LB.GuardError):
        LB.assert_not_under(LB.BASE_DIR, LB.BASE_DIR + "/work/x")
    with pytest.raises(LB.GuardError):
        LB.LiveBackend(shm_root=LB.BASE_DIR + "/shm")
    LB.assert_not_under(LB.BASE_DIR, "/dev/shm/x")


def test_plan_wraps_and_never_executes():
    b = LB.LiveBackend(regrtest_list="")
    cand = make_candidate([{"hash": "abc", "config_delta": {}, "patch": ""}])
    t1 = b.plan("T1", cand, {})
    build = [s for s in t1 if s["name"] == "build"][0]
    assert build["argv"][:3] == ["taskset", "-c", "36-47"] and "ionice" in build["argv"] and "--jobs" in build["argv"]
    t3 = b.plan("T3", cand, {"baseline_py": "/x"})[0]
    assert t3["argv"][2] == "12-15" and t3["exclusive_timing"]
    assert max(s["cap"] for s in b.plan("T4", cand, {})) == 7200
    with pytest.raises(LB.GuardError):
        b.run("T1", cand, {})


def test_parsers_and_ab():
    out = "== Tests result: SUCCESS ==\nResult: SUCCESS\n"
    assert LB.parse_regrtest(out)["ok"]
    bad = "test_x failed (1 failure)\n\n1 test failed:\n    test_x\n\nResult: FAILURE\n"
    r = LB.parse_regrtest(bad)
    assert not r["ok"] and r["failed"] == ["test_x"]
    assert LB.parse_metrics_json(json.dumps({"core_stripped_bytes": 5, "startup_ms_median": 1.0, "rss_kib": 3}))["startup_ms"] == 1.0
    base = [10.0 + 0.01 * (i % 3) for i in range(10)]
    s = LB.ab_stats(base, [x * 0.9 for x in base], [x + 0.005 for x in base])
    assert s["significant"] and s["pairs"] == 10
    s2 = LB.ab_stats(base, [x + 0.001 * (-1) ** i for i, x in enumerate(base)], base)
    assert not s2["significant"]


def test_quota_and_jobkey():
    d = tempfile.mkdtemp()
    try:
        assert LB.quota_ok(d, 100, 6144)[0]
        assert not LB.quota_ok(d, 7000, 6144)[0]
    finally:
        shutil.rmtree(d)
    assert LB.job_key("T3", "h", "s1") == "t3-h-s1" and LB.job_key("T1", "h", "s1") == "t1-h"
    legacy_scope = hashlib.sha256(b"independent").hexdigest()[:6]
    assert LB.job_key("T1", "h", scope="independent") == f"t1-h-{legacy_scope}"
    assert len(LB.ws_key("h", "")) == len(LB.ws_key("h", "independent"))
    assert LB.ws_key("h", "") != LB.ws_key("h", "independent")
    assert not LB.ws_key("h", "").rsplit("-", 1)[1].isalnum() or not all(c in "0123456789abcdef" for c in LB.ws_key("h", "").rsplit("-", 1)[1])
    assert lease_ms_for("T1") == (1800 + 600 + 900 + 3 * 60 + 300) * 1000


def test_prepare_copies_without_touching_base(tmp_path):
    base = tmp_path / "base"
    (base / "configs").mkdir(parents=True)
    (base / "configs" / "profiles.toml").write_text(SAMPLE)
    (base / "snugpy_build").mkdir()
    (base / "snugpy_build" / "x.py").write_text("")
    (base / "sources").mkdir()
    (base / ".git").mkdir()
    b = LB.LiveBackend(base_dir=str(base), shm_root=str(tmp_path / "shm"), out_root=str(tmp_path / "out"))
    h = Hypothesis("F5", "p", {}, patch="--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n")
    cand = make_candidate([{"hash": hypothesis_hash(h), "config_delta": {"cflags_add": ["-fno-plt"]}, "patch": h.patch}])
    L = b.prepare(cand, {})
    assert (L.ws / "sources").is_symlink() and not (L.ws / ".git").exists()
    assert "-fno-plt" in (L.ws / "configs/profiles.toml").read_text()
    assert list((L.ws / "patches/3.14").glob("*.patch"))
    assert "-fno-plt" not in (base / "configs/profiles.toml").read_text()
    b.cleanup(cand, {})
    assert not L.work.exists()


def test_sim_and_t0_and_evidence(tmp_path):
    b = SimBackend(seed=3)
    u = b.universe()
    c = make_candidate([u[0]])
    assert all(b.run(t, c, {"session": "s"})["ok"] for t in ("T1", "T2", "T3", "T4"))
    assert b.run("T1", c, {}) == b.run("T1", c, {})  # deterministic
    assert t0_check(Hypothesis("F2", "d", {"configure_add": ["--disable-test-modules"]})) == (False, "t0:forbidden_configure")
    es = EvidenceStore(str(tmp_path))
    es.append("ns", {"h": "a", "family": "F1", "verdict": "negative", "t": 1.0})
    assert es.claim("ns", "a", "ag1") == (True, "ag1") and es.claim("ns", "a", "ag2") == (False, "ag1")


def test_candidate_profile_is_independent_of_member_order(tmp_path):
    """Review 03298f02: candidate_hash is order-independent, so candidate_profile must apply deltas in a canonical order."""
    b = LB.LiveBackend(base_dir=str(tmp_path / "b"), shm_root=str(tmp_path / "s"), out_root=str(tmp_path / "o"))
    a = {"family": "F1", "config_delta": {"cflags_add": ["-fa"]}}
    c = {"family": "F1", "config_delta": {"cflags_add": ["-fc"]}}
    p1 = b.candidate_profile(SAMPLE, {"members": [a, c]})
    p2 = b.candidate_profile(SAMPLE, {"members": [c, a]})
    assert p1 == p2 and p1["cflags"].split() == ["-Oz", "-fno-ident", "-fc", "-fa"]


def test_oracle_tmpdir_is_short_and_used_by_every_env(tmp_path):
    """Amendment 5: the oracle TMPDIR is a short /dev/shm path (forkserver AF_UNIX socket); deep TMPDIR made test_re fail."""
    L = LB.Layout(str(tmp_path / "b"), "/dev/shm/snugpy-flagship/p1", str(tmp_path / "o"), "t1-abcdef",
                  "ws-" + "a" * 16 + "-444fa6")
    assert str(L.tmp).startswith("/dev/shm/sn-") and len(str(L.tmp)) <= 24
    assert LB.run_env_for(L)["TMPDIR"] == str(L.tmp) and LB.env_for(L)["TMPDIR"] == str(L.tmp)


def test_host_fault_classifies_path_too_long(tmp_path):
    b = LB.LiveBackend(base_dir=str(tmp_path / "b"), shm_root=str(tmp_path / "s"), out_root=str(tmp_path / "o"),
                       regrtest_list="")
    assert b._host_fault("OSError: AF_UNIX path too long") == "host:path_too_long"
    assert b._host_fault("File name too long") == "host:path_too_long"
    assert b._host_fault("test_re failed: assertion") is None


def test_hash_preserves_build_sensitive_order_and_patch_bytes():
    from research.v1_scale.snugpy.hypothesis import candidate_hash
    first = {"family": "F1", "description": "first", "config_delta": {"cflags_add": ["-O2", "-O3"]}, "patch": ""}
    reordered = dict(first, config_delta={"cflags_add": ["-O3", "-O2"]})
    duplicated = dict(first, config_delta={"cflags_add": ["-O2", "-O3", "-O2"]})
    assert len({hypothesis_hash(first), hypothesis_hash(reordered), hypothesis_hash(duplicated)}) == 3
    patch = "--- a/Objects/x.c\n+++ b/Objects/x.c\n@@ -1 +1 @@\n-a  \n+b\n"
    assert hypothesis_hash({"patch": patch}) != hypothesis_hash({"patch": patch.replace("-a  ", "-a")})
    assert hypothesis_hash({"patch": patch}) == hypothesis_hash({"patch": patch.rstrip("\n")})
    assert candidate_hash([hypothesis_hash(first), hypothesis_hash(reordered)]) == candidate_hash([
        hypothesis_hash(reordered), hypothesis_hash(first)])
    assert candidate_hash([hypothesis_hash(first), hypothesis_hash(first)]) != candidate_hash([hypothesis_hash(first)])


def test_candidate_profile_ignores_description_but_not_member_identity():
    b = LB.LiveBackend(base_dir="/tmp/b", shm_root="/tmp/s", out_root="/tmp/o")
    a = {"family": "F1", "description": "a", "config_delta": {"cflags_add": ["-O2", "-O3"]}}
    c = {"family": "F1", "description": "c", "config_delta": {"cflags_remove": ["-O3"]}}
    p1 = b.candidate_profile(SAMPLE, {"members": [a, c]})
    p2 = b.candidate_profile(SAMPLE, {"members": [dict(a, description="different"), c]})
    assert p1 == p2


def test_live_candidate_rejects_unimplemented_and_aliased_payloads():
    from research.v1_scale.snugpy.live_backend import validate_live_candidate
    member = {"family": "F3", "description": "strip", "config_delta": {"post": ["strip-debug"]}, "patch": ""}
    cand = make_candidate([member])
    assert validate_live_candidate(cand) == "t0:live_post_pack_unimplemented"
    member = {"family": "F1", "description": "flag", "config_delta": {"cflags_add": ["-O2"]}, "patch": ""}
    cand = make_candidate([member])
    assert validate_live_candidate(cand) is None
    cand["members"][0]["config_delta"]["cflags_add"].append("-O3")
    assert validate_live_candidate(cand) == "t0:member_hashes_mismatch"
    malformed = make_candidate([{"family": "F5", "description": "bad", "config_delta": {}, "patch": "not a diff"}])
    assert validate_live_candidate(malformed) == "t0:patch_no_files"
    assert validate_live_candidate({"hash": "x", "members": [], "member_hashes": []}) == "t0:empty_candidate"
    reordered = make_candidate([member, dict(member, config_delta={"cflags_add": ["-O3"]})])
    reordered["members"].reverse()
    reordered["member_hashes"].reverse()
    assert validate_live_candidate(reordered) is None
    reordered["member_hashes"].pop()
    assert validate_live_candidate(reordered) == "t0:member_hashes_mismatch"
    reordered["member_hashes"] = ["bad", 1]
    assert validate_live_candidate(reordered) == "t0:member_hashes_mismatch"
