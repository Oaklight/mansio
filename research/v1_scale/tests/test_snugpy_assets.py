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


def test_p0_script_dry_and_guards():
    sh = SN / "protocol" / "p0_baseline.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    r = subprocess.run(["bash", str(sh)], capture_output=True, text=True, env={**os.environ, "P0_DRY": "0"})
    assert r.returncode == 2 and ("lambda10" in r.stderr)  # refuses on a non-lambda10 host
    d = subprocess.run(["bash", str(sh)], capture_output=True, text=True, env={**os.environ, "P0_DRY": "1"})
    assert d.returncode == 0
    out = d.stdout
    assert "taskset -c 36-47 nice -n 19 ionice -c3" in out and "--jobs 4" in out and "taskset -c 12-15" in out
    assert out.index("build baseline-ref") < out.index("noise floor")  # timing strictly after the build
    assert "/dev/shm/snugpy-flagship/p0" in out and "rm -rf /dev/shm/snugpy-flagship/p0" in out
