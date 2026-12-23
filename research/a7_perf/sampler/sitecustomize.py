"""Wall-clock stack sampler for v1_scale shard processes (no harness edits).

Put this directory first on PYTHONPATH and set A7_PROFILE_DIR. Only processes whose argv contains
``research.v1_scale.shard`` sample. A daemon thread records, every ``A7_PROFILE_MS`` (default 10 ms), the stack of
every other thread, and rewrites ``<dir>/shard-<pid>.json`` every 5 s (survives SIGTERM/SIGKILL of the shard).

Each sample is classified (see ``_classify``): ``work`` (no project frame; excluded), ``gate`` (leaf in the
writer-admission functions) or ``other`` (reported by innermost project function:line).
This is wall-clock sampling: a thread blocked in sqlite (commit/fsync) shows under the Python line that called it.
"""

from __future__ import annotations

import collections
import json
import os
import sys
import threading
import time

_DIR = os.environ.get("A7_PROFILE_DIR")
try:  # sys.argv is not final when ``-m`` modules import sitecustomize; the kernel cmdline is
    with open("/proc/self/cmdline", "rb") as _fh:
        _ARGV = _fh.read().replace(b"\0", b" ").decode(errors="replace")
except OSError:
    _ARGV = " ".join(sys.argv)


def _classify(frame):
    """Return (category, key). A thread with no mansio_v1/queues frame is an agent doing simulated work or
    sleeping between polls (``work``, excluded). Otherwise the innermost project frame is the key; a leaf in the
    writer-admission functions is category ``gate`` (lock wait, including time.sleep which has no Python frame)."""
    stack = []
    f = frame
    while f is not None:
        stack.append((f.f_code.co_filename, f.f_code.co_name, f.f_lineno))
        f = f.f_back
    inner = next(((c, n, ln) for c, n, ln in stack if "mansio_v1" in c or c.endswith("queues.py")), None)
    if inner is None:
        return "work", "agent:work_or_poll_sleep"
    cat = "gate" if stack[0][1] in ("_begin_immediate", "_acquire_gate") else "other"
    return cat, f"{os.path.basename(inner[0])}:{inner[1]}:{inner[2]}"


def _run(period: float) -> None:
    me = threading.get_ident()
    counts: collections.Counter = collections.Counter()
    cats: collections.Counter = collections.Counter()
    n = 0
    last = time.monotonic()
    out = os.path.join(_DIR, f"shard-{os.getpid()}.json")
    while True:
        time.sleep(period)
        for tid, frame in sys._current_frames().items():
            if tid == me:
                continue
            cat, key = _classify(frame)
            cats[cat] += 1
            if cat != "work":
                counts[(cat, key)] += 1
        n += 1
        if time.monotonic() - last > 5:
            last = time.monotonic()
            tmp = out + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({"pid": os.getpid(), "ticks": n, "period_s": period, "cats": dict(cats),
                           "top": [[c, k, v] for (c, k), v in counts.most_common(60)]}, fh)
            os.replace(tmp, out)


if _DIR and "research.v1_scale.shard" in _ARGV:
    os.makedirs(_DIR, exist_ok=True)
    threading.Thread(target=_run, args=(float(os.environ.get("A7_PROFILE_MS", "10")) / 1000,),
                     daemon=True, name="a7-sampler").start()
