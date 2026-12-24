"""Environment adaptation of the baseline-ref for lambda10 (protocol amendment 1, NON-PRODUCTION).

`static-lean` declares external_libs="system" (Debian 12 -dev packages). lambda10 is Ubuntu 22.04 without openssl/sqlite/ffi
headers and without root, so that profile builds without _ssl/_sqlite3/_ctypes and the startup metric
(`import asyncio, ssl, sqlite3`) fails. The adaptation changes ONLY that one key of the static-lean profile, in the isolated
copied workspace, to "conda" (headers/libs of the toolchain env, SNUGPY_CONDA_PREFIX). It is applied identically to every
arm and to the baseline-ref; absolute size/RSS are therefore NOT production numbers. Production `main` is never touched.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

PROFILE = "static-lean"
FROM, TO = 'external_libs = "system"', 'external_libs = "conda"'


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def apply(ws: str | Path) -> dict:
    """Edit ws/configs/profiles.toml in place; exactly one replacement inside the [profiles."static-lean"] section."""
    p = Path(ws) / "configs" / "profiles.toml"
    text = p.read_text()
    before = hashlib.sha256(text.encode()).hexdigest()
    m = re.search(r'(?ms)^\[profiles\."%s"\]\n(.*?)(?=^\[|\Z)' % re.escape(PROFILE), text)
    if not m or m.group(1).count(FROM) != 1:
        raise SystemExit(f"baseline_patch: expected exactly one `{FROM}` in [profiles.\"{PROFILE}\"]; refusing")
    new = text[:m.start(1)] + m.group(1).replace(FROM, TO) + text[m.end(1):]
    p.write_text(new)
    return {"patch": "static-lean external_libs system->conda", "profiles_sha256_before": before,
            "profiles_sha256_after": hashlib.sha256(new.encode()).hexdigest(),
            "script_sha256": sha256(Path(__file__)), "non_production_absolute_size_rss": True}


if __name__ == "__main__":
    rec = apply(sys.argv[1])
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(rec, indent=1) + "\n")
    print(json.dumps(rec))
