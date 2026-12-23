"""Verified-result store on a shared directory: content-addressed objects, per-package `latest` pointers.
Objects are written by the agent that earned the verdict (O_EXCL: a second identical artifact is a duplicate);
pointers are moved only by the controller."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def normalize(code: str) -> str:
    out = []
    for ln in code.splitlines():
        s = ln.rstrip()
        if not s.strip() or s.strip().startswith("#"):
            continue
        out.append(s)
    return "\n".join(out)


def content_hash(code: str) -> str:
    return hashlib.sha256(normalize(code).encode()).hexdigest()[:16]


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "objects").mkdir(parents=True, exist_ok=True)
        (self.root / "latest").mkdir(parents=True, exist_ok=True)

    def put(self, code: str) -> tuple[str, bool]:
        """Returns (hash, duplicate). duplicate=True if an object with the same normalized content already exists."""
        h = content_hash(code)
        p = self.root / "objects" / h
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return h, True
        with os.fdopen(fd, "w") as f:
            f.write(code)
        return h, False

    def get(self, h: str) -> str:
        return (self.root / "objects" / h).read_text()

    def set_latest(self, gid: str, h: str) -> None:
        tmp = self.root / "latest" / f".{gid}.tmp"
        tmp.write_text(h)
        os.replace(tmp, self.root / "latest" / gid)

    def latest_hash(self, gid: str) -> str | None:
        p = self.root / "latest" / gid
        try:
            return p.read_text().strip() or None
        except FileNotFoundError:
            return None

    def accepted(self, pset, gids: list[str]) -> dict[str, str]:
        out = {}
        for g in gids:
            h = self.latest_hash(g)
            if h:
                out[pset.pkgs[g].module] = self.get(h)
        return out
