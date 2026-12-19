"""Make a v0 checkout importable read-only for the auth diagnosis harness.

The v1 repository contains no runtime code yet. This harness imports the v0
packages from an external checkout and never writes to it. Set MANSIO_V0_ROOT
or pass --v0-root; the default is the isolated benchmark worktree on this
host.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_V0_ROOT = Path("/home/pding/projects/mansio-wt-notification-benchmark-20261218")
PACKAGE_ROOTS = (
    ("mansio-core", "src"),
    ("mansio", "src"),
    ("mansio-client", "src"),
)


def v0_root_from_env() -> Path:
    return Path(os.environ.get("MANSIO_V0_ROOT", str(DEFAULT_V0_ROOT)))


def add_v0_paths(root: Path | str | None = None) -> Path:
    """Prepend the three v0 package source roots to sys.path; return root."""
    base = Path(root) if root is not None else v0_root_from_env()
    for name, sub in reversed(PACKAGE_ROOTS):
        path = base / "packages" / name / sub
        if not path.is_dir():
            raise FileNotFoundError(f"v0 package source not found: {path}")
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)
    return base
