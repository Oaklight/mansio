"""Shard entry that installs the A7 variant, then runs the unmodified v1_scale shard."""

from __future__ import annotations

import sys

from research.a7_wal import variants
from research.v1_scale import shard as base_shard


def main() -> None:
    variants.install()
    orig_dump = base_shard.dump

    def dump(cfg, stats):  # type: ignore[no-untyped-def]
        # add the A7 snapshot to the shard's output JSON (written by the base dump)
        orig_dump(cfg, stats)
        import json
        import os

        try:
            d = json.load(open(cfg["out"]))
            d["a7"] = variants.snapshot()
            tmp = cfg["out"] + ".a7tmp"
            json.dump(d, open(tmp, "w"))
            os.replace(tmp, cfg["out"])
        except (OSError, ValueError):
            pass

    base_shard.dump = dump
    base_shard.main(sys.argv[1])


if __name__ == "__main__":
    main()
