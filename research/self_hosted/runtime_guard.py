"""Frozen runtime vs candidate target: the coordinator must run a pinned source tree."""

from __future__ import annotations

import hashlib
from pathlib import Path


def src_tree_hash(src: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(src.rglob("*.py")):
        h.update(str(p.relative_to(src)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def assert_frozen_runtime(runtime_src: Path, expected_hash: str, target_paths: list[Path]) -> None:
    """Raise unless the runtime source hash is the pinned one and no candidate tree is the runtime."""
    actual = src_tree_hash(runtime_src)
    if actual != expected_hash:
        raise RuntimeError(f"runtime source changed: {actual[:12]} != pinned {expected_hash[:12]}")
    rt = runtime_src.resolve()
    for t in target_paths:
        t = t.resolve()
        if t == rt or t in rt.parents or rt in t.parents:
            raise RuntimeError(f"candidate worktree {t} overlaps the frozen runtime {rt}")
