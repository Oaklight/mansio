"""Shard entry point that knows the group-commit systems; otherwise the v1_scale shard."""

from __future__ import annotations

import sys

import research.v1_scale.shard as base
from research.a7_batch.systems import make_system

if __name__ == "__main__":
    base.make_system = make_system
    base.main(sys.argv[1])
