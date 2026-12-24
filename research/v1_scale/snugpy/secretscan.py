"""Runtime redaction scan: the API key lives only in this process' environment. After a cell, every text output of the run
directory is searched for the key VALUE (and its CR/LF-stripped form). The key is compared, never printed; only file names
are reported."""
from __future__ import annotations

import os
from pathlib import Path

KEY_VARS = ("ROSETTA_API_KEY", "MANSIO_ROSETTA_API_KEY")


def current_keys() -> list[str]:
    out = []
    for v in KEY_VARS:
        k = os.environ.get(v)
        if k:
            for form in {k, k.strip(), k.replace("\r", "").replace("\n", "")}:
                if len(form) >= 8:
                    out.append(form)
    return sorted(set(out))


def scan_paths(paths, root: str | Path, keys: list[str] | None = None) -> list[str]:
    """Same scan over an explicit file list (e.g. only one run's outputs); returns paths relative to root."""
    keys = current_keys() if keys is None else keys
    if not keys:
        return []
    kb = [k.encode() for k in keys]
    root, hits = Path(root), []
    for p in sorted(Path(x) for x in paths):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if any(k in data for k in kb):
            hits.append(str(p.relative_to(root)))
    return hits


def scan_dir(run_dir: str | Path, keys: list[str] | None = None) -> list[str]:
    """Relative paths of files under run_dir that contain a key value. Reads every regular file (text and binary)."""
    root = Path(run_dir)
    return scan_paths((p for p in root.rglob("*") if not p.is_symlink() and p.is_file()), root, keys)
