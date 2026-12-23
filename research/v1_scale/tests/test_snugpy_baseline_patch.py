import shutil
from pathlib import Path

import pytest

from research.v1_scale.snugpy import baseline_patch as bp

SRC = Path("/home/pding/projects/snugpy/configs/profiles.toml")
KEY = 'configure = []\nexternal_libs = "system"'
SAMPLE = ('[profiles.static]\nexternal_libs = "system"\n\n[profiles."static-lean"]\n' + KEY +
          '\nexperimental = true\n\n[profiles.macos-static]\nexternal_libs = "environment"\n')


def mk(tmp_path, text):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "profiles.toml").write_text(text)
    return tmp_path


def test_changes_only_static_lean(tmp_path):
    rec = bp.apply(mk(tmp_path, SAMPLE))
    assert (tmp_path / "configs" / "profiles.toml").read_text() == SAMPLE.replace(KEY, 'configure = []\nexternal_libs = "conda"')
    assert rec["profiles_sha256_before"] != rec["profiles_sha256_after"]


def test_refuses_when_key_missing(tmp_path):
    with pytest.raises(SystemExit):
        bp.apply(mk(tmp_path, SAMPLE.replace(KEY, "configure = []")))


@pytest.mark.skipif(not SRC.exists(), reason="production checkout not present")
def test_real_profile_one_replacement(tmp_path):
    (tmp_path / "configs").mkdir()
    shutil.copy(SRC, tmp_path / "configs" / "profiles.toml")
    bp.apply(tmp_path)
    assert (tmp_path / "configs" / "profiles.toml").read_text().count('external_libs = "conda"') == 1


def test_p0_script_applies_patch_and_ld_path():
    s = (Path(bp.__file__).parent / "protocol" / "p0_baseline.sh").read_text()
    for needle in ("snugpy.baseline_patch", 'SNUGPY_CONDA_PREFIX="$TC"', 'LD_LIBRARY_PATH="$TC/lib"', "baseline-patch.json"):
        assert needle in s
