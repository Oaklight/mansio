#!/usr/bin/env python3
"""Seed a benchmark database with per-agent queue mailboxes and tokens.

Writes a JSON descriptor (not committed; contains synthetic tokens) with one
entry per agent: user_id, token, channel, and the host supertoken.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import _bootstrap  # noqa: F401
from mansio.backends import SQLiteBackend  # noqa: E402
from mansio.bus import Bus  # noqa: E402
from mansio.token_store import TokenStore  # noqa: E402


def seed(db_path: str, agents: int, *, prefix: str = "mbx", host_user: str = "bench-host") -> dict:
    backend = SQLiteBackend(db_path)
    bus = Bus(backend=backend)
    store = TokenStore(db_path)
    store.register_prefix(prefix, label="benchmark mailbox prefix")
    host = store.create_token(None, label="bench-host-supertoken")
    out = {
        "host_user": host_user,
        "host_token": host["token"],
        "agents": [],
    }
    for i in range(agents):
        user = f"agent-{i:04d}"
        channel = f"{prefix}:{i:04d}"
        token = store.create_token(user, label="bench-agent")["token"]
        bus.create_channel(channel, owner=host_user, visibility="public", stream_type="queue")
        out["agents"].append({"index": i, "user": user, "token": token, "channel": channel})
    backend.close()
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--agents", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--prefix", default="mbx")
    args = parser.parse_args()
    data = seed(args.db, args.agents, prefix=args.prefix)
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    print(f"seeded {len(data['agents'])} agents -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
