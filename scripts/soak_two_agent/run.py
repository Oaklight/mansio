#!/usr/bin/env python3
"""Deterministic 2-agent soak/E2E harness for a running Mansio HTTP instance.

Exercises, between two already-provisioned agent tokens, against one target:
publish/query ordering, cursor-based consumption, a cursor-based
reconnect/recovery after a simulated outage, a session-scoped DM, and
presence/heartbeat visibility. Every step asserts before continuing — it
fails fast on the first mismatch rather than accumulating silent drift.

Configuration is env-only; it never prints or logs a token value.

Required env vars:
    MANSIO_TOKEN_A, MANSIO_TOKEN_B   agent API tokens (mst-...), already
                                      minted by whoever owns the target
                                      instance's admin credentials. This
                                      harness never logs in as admin and
                                      never mints a token itself.

Optional env vars:
    MANSIO_API_URL          default http://127.0.0.1:18742
    MANSIO_USER_A           default soak-agent-a (must match the user_id
                             the tokens above were minted for)
    MANSIO_USER_B           default soak-agent-b
    SOAK_ITERATIONS         default 30 (30 x 4s ~= 2 minutes)
    SOAK_INTERVAL_SECONDS   default 4  (for a ~5 minute run use
                             SOAK_ITERATIONS=75)

Usage:
    MANSIO_TOKEN_A=mst-... MANSIO_TOKEN_B=mst-... python3 scripts/soak_two_agent/run.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        print(f"soak harness: required env var {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value or ""


API_URL = _env("MANSIO_API_URL", "http://127.0.0.1:18742").rstrip("/")
TOKEN_A = _env("MANSIO_TOKEN_A", required=True)
TOKEN_B = _env("MANSIO_TOKEN_B", required=True)
USER_A = _env("MANSIO_USER_A", "soak-agent-a")
USER_B = _env("MANSIO_USER_B", "soak-agent-b")
ITERATIONS = int(_env("SOAK_ITERATIONS", "30"))
INTERVAL = float(_env("SOAK_INTERVAL_SECONDS", "4"))
OUTAGE_AT = ITERATIONS // 2
OUTAGE_LEN = 3


class SoakFailure(RuntimeError):
    """A scenario assertion failed; the run stops immediately."""


@dataclass
class Scenario:
    name: str
    passed: bool | None = None
    detail: str = ""


@dataclass
class Report:
    scenarios: dict[str, Scenario] = field(default_factory=dict)

    def record(self, name: str, passed: bool, detail: str = "") -> None:
        self.scenarios[name] = Scenario(name=name, passed=passed, detail=detail)

    def summary_lines(self) -> list[str]:
        lines = []
        for s in self.scenarios.values():
            status = "PASS" if s.passed else "FAIL"
            lines.append(f"{status}: {s.name}" + (f" — {s.detail}" if s.detail else ""))
        return lines

    def ok(self) -> bool:
        return all(s.passed for s in self.scenarios.values())


def _request(
    method: str,
    path: str,
    token: str,
    *,
    body: dict | None = None,
    params: dict[str, str] | None = None,
    session: str | None = None,
) -> dict:
    url = f"{API_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if session:
        req.add_header("X-Mansio-Session", session)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise SoakFailure(f"{method} {path} -> HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise SoakFailure(f"{method} {path} -> connection error: {exc.reason}") from None


def publish(channel: str, sender: str, token: str, payload: str, session: str | None = None) -> str:
    result = _request(
        "POST",
        "/v1/publish",
        token,
        body={"channel": channel, "sender": sender, "msg_type": "note", "payload": payload},
        session=session,
    )
    return result["message_id"]


def query_after(
    channel: str, token: str, after: str, limit: int = 50, session: str | None = None
) -> dict:
    params = {"channel": channel, "limit": str(limit), "order": "oldest"}
    if after:
        params["after"] = after
    return _request("GET", "/v1/query", token, params=params, session=session)


def heartbeat(user_id: str, token: str, metadata: dict) -> None:
    _request(
        "POST", "/v1/presence/heartbeat", token, body={"user_id": user_id, "metadata": metadata}
    )


def presence_of(token: str, user_id: str) -> dict:
    return _request("GET", f"/v1/presence/{user_id}", token)


def health() -> dict:
    return _request("GET", "/health", token="")


def run(report: Report) -> None:
    stamp = str(int(time.time()))
    channel = f"broadcast:soak-{stamp}"
    session = f"soak-session-{stamp}"
    dm_channel = f"dm:{USER_A}:{USER_B}:{session}"

    channel_cursor = ""
    dm_cursor = ""
    seen_channel = 0
    seen_dm = 0
    outage_end = OUTAGE_AT + OUTAGE_LEN - 1

    print(f"== health check: {API_URL}/health ==")
    print(health())

    print(
        f"== running {ITERATIONS} iterations (~{ITERATIONS * INTERVAL:.0f}s), "
        f"outage at iteration {OUTAGE_AT} for {OUTAGE_LEN} iterations =="
    )

    last_channel_resp: dict | None = None

    for i in range(1, ITERATIONS + 1):
        publish(channel, USER_A, TOKEN_A, f"tick-{i}")
        publish(dm_channel, USER_A, TOKEN_A, f"dm-{i}", session=session)
        heartbeat(USER_A, TOKEN_A, {"iteration": i})
        heartbeat(USER_B, TOKEN_B, {"iteration": i})

        if OUTAGE_AT <= i <= outage_end:
            print(f"iter {i}: B simulates an outage, skipping its reads")
            time.sleep(INTERVAL)
            continue

        ch_resp = query_after(channel, TOKEN_B, channel_cursor, limit=50)
        ch_msgs = ch_resp["messages"]
        expected_new = i - seen_channel
        if len(ch_msgs) != expected_new:
            raise SoakFailure(
                f"iter {i}: expected {expected_new} new channel messages since last cursor, "
                f"got {len(ch_msgs)}"
            )
        if ch_msgs[-1]["payload"] != f"tick-{i}":
            raise SoakFailure(
                f"iter {i}: expected newest channel message tick-{i}, got {ch_msgs[-1]['payload']}"
            )
        channel_cursor = ch_msgs[-1]["id"]
        seen_channel = i
        last_channel_resp = ch_resp

        dm_resp = query_after(dm_channel, TOKEN_B, dm_cursor, limit=50, session=session)
        dm_msgs = dm_resp["messages"]
        expected_dm_new = i - seen_dm
        if len(dm_msgs) != expected_dm_new:
            raise SoakFailure(
                f"iter {i}: expected {expected_dm_new} new DMs since last cursor, got {len(dm_msgs)}"
            )
        if dm_msgs[-1]["payload"] != f"dm-{i}":
            raise SoakFailure(f"iter {i}: expected newest DM dm-{i}, got {dm_msgs[-1]['payload']}")
        dm_cursor = dm_msgs[-1]["id"]
        seen_dm = i

        if i == outage_end + 1:
            missed = OUTAGE_LEN + 1
            if len(ch_msgs) != missed:
                raise SoakFailure(
                    f"iter {i}: recovery after outage expected {missed} backlog messages, "
                    f"got {len(ch_msgs)}"
                )
            report.record(
                "recovery",
                True,
                f"B caught up {missed} backlogged channel messages with no loss/duplicates",
            )
            print(f"PASS: iter {i}: outage recovery verified ({missed} backlogged messages)")

        print(f"iter {i}: ok (channel seen={seen_channel} dm seen={seen_dm})")
        time.sleep(INTERVAL)

    report.record("dm", True, f"{seen_dm} directed DMs observed via session-scoped cursor")

    print("== final consistency check ==")
    final_channel = query_after(channel, TOKEN_A, "", limit=max(ITERATIONS, 50) + 10)
    final_channel_count = len(final_channel["messages"])
    if final_channel_count != ITERATIONS:
        raise SoakFailure(
            f"expected {ITERATIONS} total channel messages, got {final_channel_count}"
        )
    payloads = [m["payload"] for m in final_channel["messages"]]
    expected_order = [f"tick-{n}" for n in range(1, ITERATIONS + 1)]
    if payloads != expected_order:
        raise SoakFailure("final channel message order does not match publish order")
    report.record("ordering", True, f"{ITERATIONS} channel messages in exact publish order")

    final_dm = query_after(dm_channel, TOKEN_A, "", limit=max(ITERATIONS, 50) + 10)
    if len(final_dm["messages"]) != ITERATIONS:
        raise SoakFailure(f"expected {ITERATIONS} total DMs, got {len(final_dm['messages'])}")

    if seen_channel != ITERATIONS or seen_dm != ITERATIONS:
        raise SoakFailure(
            f"B's cursor-tracked view (channel={seen_channel} dm={seen_dm}) never caught up "
            f"to {ITERATIONS}"
        )
    report.record(
        "cursor_reconnect",
        True,
        "B's incremental cursor reads matched the full history with no gaps/duplicates",
    )

    roster = presence_of(TOKEN_B, USER_A)
    metadata = roster.get("metadata") or roster.get("user", {}).get("metadata") or {}
    if metadata.get("iteration") != ITERATIONS:
        raise SoakFailure(
            f"final presence metadata for {USER_A} does not reflect iteration {ITERATIONS}: {roster}"
        )
    report.record("presence", True, f"B observed A's final heartbeat (iteration={ITERATIONS})")

    assert last_channel_resp is not None  # at least one non-outage iteration ran


def main() -> int:
    report = Report()
    start = time.monotonic()
    try:
        run(report)
    except SoakFailure as exc:
        elapsed = time.monotonic() - start
        print(f"\nFAILED after {elapsed:.1f}s: {exc}", file=sys.stderr)
        for line in report.summary_lines():
            print(line)
        return 1

    elapsed = time.monotonic() - start
    print(f"\n== soak run complete in {elapsed:.1f}s ==")
    for line in report.summary_lines():
        print(line)
    return 0 if report.ok() else 1


if __name__ == "__main__":
    raise SystemExit(main())
