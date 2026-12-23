"""Execution-host policy: every formal experiment, benchmark, performance test, real-model run and large-scale
test runs on lambda10. The development host (pding-x1) only develops, runs light unit tests, analyses results and
compiles the paper. Entry points call `require_lambda10()` before doing any work."""

import os
import socket

HOST = "lambda10"


def require_lambda10(what: str) -> None:
    host = socket.gethostname()
    if host != HOST and os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") != "1":
        raise SystemExit(f"{what} runs only on {HOST} (host={host}); wait for lambda10 or report, do not run locally")
