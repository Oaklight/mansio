"""Execution-host policy: every formal experiment, benchmark, performance test, real-model run and large-scale
test runs on lambda10. The development host (pding-x1) only develops, runs light unit tests, analyses results and
compiles the paper. Entry points call `require_lambda10()` before doing any work."""

import socket

HOST = "lambda10"


def require_lambda10(what: str) -> None:
    """No environment variable bypasses this (MANSIO_ALLOW_LOCAL_SMOKE is only honoured by dry/offline code paths, which never
    call this function). A live run on any other host is refused, review 03298f02."""
    host = socket.gethostname()
    if host != HOST:
        raise SystemExit(f"{what} runs only on {HOST} (host={host}); wait for lambda10 or report, do not run locally")
