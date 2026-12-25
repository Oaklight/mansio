"""Versioned, atomic, bounded, claim-fenced checkpoints for interrupted Stage D attempts."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

VERSION = 1
MAX_BYTES = 1 << 20


class StaleCheckpointError(PermissionError):
    """A newer queue claim owns the checkpoint; the stale worker must not read/adopt/overwrite it."""


def fingerprint(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class CheckpointStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / f"{_key_hash(key)}.json"

    @contextmanager
    def _locked(self, key: str):
        # Save and conditional close share a per-task lock across processes/threads.
        with (self.root / f"{_key_hash(key)}.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _read(self, key: str) -> dict | None:
        path = self._path(key)
        if not path.exists():
            return None
        if path.stat().st_size > MAX_BYTES:
            raise ValueError(f"checkpoint too large: {path.name}")
        state = json.loads(path.read_text())
        if (not isinstance(state, dict) or state.get("version") != VERSION
                or state.get("key_sha256") != _key_hash(key) or state.get("status") != "in_progress"
                or not isinstance(state.get("workspace"), dict) or not isinstance(state.get("claim"), dict)
                or not isinstance(state.get("fingerprint"), str)):
            raise ValueError(f"checkpoint identity/status mismatch: {path.name}")
        claim = state["claim"]
        if (set(claim) != {"attempt", "fence"}
                or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in claim.values())):
            raise ValueError(f"checkpoint claim is invalid: {path.name}")
        return state

    @staticmethod
    def _claim_order(claim: dict) -> tuple[int, int]:
        return claim["attempt"], claim["fence"]

    def load(self, key: str, expected_fingerprint: str, claim: dict | None = None) -> dict | None:
        with self._locked(key):
            state = self._read(key)
            if state is None:
                return None
            if state.get("fingerprint") != expected_fingerprint:
                raise ValueError(f"checkpoint fingerprint mismatch: {self._path(key).name}")
            if claim is not None and self._claim_order(state["claim"]) > self._claim_order(claim):
                raise StaleCheckpointError(f"checkpoint belongs to a newer claim: {self._path(key).name}")
            return state["workspace"]

    def save(self, key: str, expected_fingerprint: str, workspace: dict, claim: dict, *, adopt: bool = False) -> str:
        if set(claim) != {"attempt", "fence"} or not all(isinstance(v, int) and v >= 0 for v in claim.values()):
            raise ValueError("checkpoint claim must contain nonnegative attempt/fence")
        state = {"version": VERSION, "key_sha256": _key_hash(key), "fingerprint": expected_fingerprint,
                 "status": "in_progress", "claim": claim, "workspace": workspace}
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > MAX_BYTES:
            raise ValueError("checkpoint exceeds bounded size")
        with self._locked(key):
            existing = self._read(key)
            if existing is not None and existing["claim"] != claim:
                existing_order = self._claim_order(existing["claim"])
                claim_order = self._claim_order(claim)
                adoption = adopt and claim_order > existing_order
                if not adoption:
                    raise StaleCheckpointError(f"checkpoint belongs to another claim: {self._path(key).name}")
            fd, tmp_name = tempfile.mkstemp(prefix=".checkpoint-", dir=self.root)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_name, self._path(key))
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        return hashlib.sha256(raw).hexdigest()

    def close(self, key: str, claim: dict) -> bool | None:
        """True if this claim closed its checkpoint; False if absent; None if a newer claim owns it."""
        with self._locked(key):
            state = self._read(key)
            if state is None:
                return False
            if state["claim"] != claim:
                return None
            self._path(key).unlink()
            return True
