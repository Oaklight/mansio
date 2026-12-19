"""Make the worktree packages importable without touching the environment.

The harness must measure this worktree's source, not the editable install that
may point at another checkout. Importing this module prepends the three
package source roots from the repository that contains this file.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOTS = [
    REPO_ROOT / "packages" / "mansio-core" / "src",
    REPO_ROOT / "packages" / "mansio" / "src",
    REPO_ROOT / "packages" / "mansio-client" / "src",
]

for _root in reversed(PACKAGE_ROOTS):
    _text = str(_root)
    if _text not in sys.path:
        sys.path.insert(0, _text)
