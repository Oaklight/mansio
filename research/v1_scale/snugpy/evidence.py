"""Shared evidence store (typed positive / negative / inconclusive records, bounded reads) and the claim registry.

Namespaces per arm: A3 `shared`, A4 `shared` with negatives not readable, A2 `agent:<id>` (private), A1 its own.
All writes are single O_APPEND lines (atomic for small records) or O_EXCL files, so processes need no daemon."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

VERDICTS = ("positive", "negative", "inconclusive")


class EvidenceStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "evidence").mkdir(parents=True, exist_ok=True)
        (self.root / "claims").mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe(ns: str) -> str:
        return ns.replace(":", "_").replace("/", "_")

    def _file(self, ns: str) -> Path:
        return self.root / "evidence" / f"{self._safe(ns)}.jsonl"

    def append(self, ns: str, rec: dict) -> None:
        if rec.get("verdict") not in VERDICTS:
            raise ValueError("verdict must be positive, negative or inconclusive")
        rec = dict(rec, t=rec.get("t", time.time()), ns=ns)
        line = (json.dumps(rec, sort_keys=True) + "\n").encode()
        fd = os.open(self._file(ns), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)

    def read_all(self, ns: str) -> list[dict]:
        p = self._file(ns)
        out = []
        if p.exists():
            for ln in p.read_text().splitlines():
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass  # torn last line
        return out

    def digest(self, ns_list: list[str], family: str | None = None, top_k: int = 5, allow_negatives: bool = True,
               max_neg: int = 12, max_chars: int = 3000, focus: str | None = None) -> tuple[str, list[dict]]:
        """Bounded read: top_k positives (by value) plus all negatives of `family` (capped), as compact text.
        Returns (text, records_shown). With allow_negatives=False (arm A4) no negative or inconclusive record is shown."""
        recs = [r for ns in ns_list for r in self.read_all(ns)]
        pos = sorted((r for r in recs if r["verdict"] == "positive"), key=lambda r: -float(r.get("value", 0)))
        shown: list[dict] = pos[:top_k]
        if allow_negatives:
            neg = [r for r in recs if r["verdict"] in ("negative", "inconclusive")
                   and (family is None or r.get("family") == family)]
            shown += neg[-max_neg:]
        lines = []
        for r in shown:
            lines.append(f"{r['verdict'][:3].upper()} {r['hash']} {r.get('family')} tier={r.get('tier')} "
                         f"cls={r.get('cls', '-')} val={r.get('value', 0)} :: {str(r.get('desc', ''))[:80]}")
        text = "\n".join(lines)[:max_chars]
        return text, shown

    # -- claim registry (O_EXCL by hypothesis hash) --------------------------------------------------------------
    def claim(self, ns: str, h: str, agent: str) -> tuple[bool, str]:
        d = self.root / "claims" / self._safe(ns)
        d.mkdir(parents=True, exist_ok=True)
        p = d / h
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            try:
                return False, p.read_text().strip()
            except OSError:
                return False, "?"
        with os.fdopen(fd, "w") as f:
            f.write(agent)
        return True, agent

    def claimed(self, ns: str, h: str) -> bool:
        return (self.root / "claims" / self._safe(ns) / h).exists()


def known_negative(store: EvidenceStore, ns_list: list[str], h: str, before_t: float) -> bool:
    """True if a negative record for hash h existed in the readable namespaces before `before_t`."""
    return any(r["hash"] == h and r["verdict"] == "negative" and r["t"] < before_t
               for ns in ns_list for r in store.read_all(ns))
