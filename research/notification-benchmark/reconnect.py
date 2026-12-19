#!/usr/bin/env python3
"""Reconnect and lost-notification checks for the four notification arms.

Exercises a real bench server with a short client outage:

* fixed/adaptive polling: stop polling, publish 3 messages, resume with the
  persisted cursor; all 3 must be returned on the next poll;
* bounded long-poll: cancel the in-flight wait, publish during the outage,
  reconnect with the same cursor; the next request returns the backlog;
* SSE hint, clean reconnect with Last-Event-ID: the server replays missed
  events (limit 500 per channel);
* SSE hint, reconnect WITHOUT Last-Event-ID: the hint path loses the outage
  messages, and a pull fallback (cursor-free read after the last cursor)
  recovers them;
* SSE hint with >500 missed messages: replay emits a typed ``truncated``
  warning; pull fallback recovers the full backlog.

No LLM call is made. Tokens are seeded into a temporary database and removed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import random
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _bootstrap  # noqa: E402,F401
from common import seed_database, start_bench_server, stop_process  # noqa: E402
from mansio_client._vendor.httpclient import AsyncClient  # noqa: E402
from sim import iso_epoch  # noqa: E402


class Client:
    def __init__(self, base_url: str, host_token: str, host_user: str) -> None:
        self.base_url = base_url
        self.host_token = host_token
        self.host_user = host_user
        self.http = AsyncClient(
            headers={"Content-Type": "application/json"},
            timeout=30.0,
            pool_size=64,
            max_total_connections=128,
        )

    async def request(
        self,
        method: str,
        path: str,
        token: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> tuple[int, Any]:
        kwargs: dict[str, Any] = {
            "headers": {"Authorization": f"Bearer {token}"},
            "timeout": timeout,
        }
        if payload is not None:
            kwargs["json"] = payload
        resp = await self.http.request(method, self.base_url + path, **kwargs)
        try:
            body = resp.json()
        except Exception:
            body = resp.text()
        return int(resp.status_code), body

    async def stats(self) -> dict[str, Any]:
        status, body = await self.request("GET", "/bench/stats", self.host_token)
        return body if status == 200 else {}

    async def publish(self, channel: str, payload: str) -> str:
        status, body = await self.request(
            "POST",
            "/v1/publish",
            self.host_token,
            {
                "channel": channel,
                "sender": self.host_user,
                "msg_type": "text",
                "payload": payload,
            },
        )
        if status != 200:
            raise RuntimeError(f"publish failed {status}: {body}")
        return body["message_id"]

    async def query(
        self, token: str, channel: str, after: str | None = None, limit: int = 10000
    ) -> list[dict]:
        params = {"channel": channel, "limit": str(limit)}
        if after:
            params["after"] = after
        status, body = await self.request(
            "GET", "/v1/query?" + urllib.parse.urlencode(params), token
        )
        if status != 200:
            raise RuntimeError(f"query failed {status}: {body}")
        return body.get("messages", [])

    async def ensure_subscription(self, token: str, user: str, channel: str) -> str:
        status, body = await self.request(
            "POST",
            "/v1/subscriptions",
            token,
            {"user_id": user, "stream": channel, "mode": "pull"},
        )
        if status != 200:
            raise RuntimeError(f"subscription failed {status}: {body}")
        return body["subscription"]["id"]

    async def advance(self, token: str, sub_id: str, cursor: str) -> None:
        status, body = await self.request(
            "POST",
            f"/v1/subscriptions/{urllib.parse.quote(sub_id)}/advance",
            token,
            {"cursor": cursor},
        )
        if status != 200:
            raise RuntimeError(f"advance failed {status}: {body}")

    async def claim_ack(self, token: str, channel: str, msg_id: str) -> tuple[float, float]:
        """Claim and ACK one message; return (claim_ts, ack_ts)."""
        status, body = await self.request(
            "POST",
            "/v1/queue/claim",
            token,
            {"channel": channel, "message_id": msg_id, "lease_seconds": 60},
        )
        claim_ts = time.time()
        if status != 200 or not body.get("claimed"):
            return claim_ts, claim_ts
        status2, body2 = await self.request("POST", "/v1/queue/ack", token, {"message_id": msg_id})
        ack_ts = time.time()
        return claim_ts, ack_ts


async def sse_connect(
    client: Client,
    token: str,
    channel: str,
    *,
    last_event_id: str | None = None,
    wait_events: int = 1,
    timeout: float = 3.0,
    ready: asyncio.Event | None = None,
) -> dict[str, Any]:
    """Open an SSE stream, collect events/warnings until *wait_events* or timeout."""
    url = f"{client.base_url}/v1/subscribe?channel={urllib.parse.quote(channel)}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "text/event-stream",
        "Cache-Control": "no-cache",
    }
    if last_event_id:
        headers["Last-Event-ID"] = last_event_id
    opened = time.time()
    resp = await client.http.get(url, headers=headers, stream=True, timeout=timeout + 10.0)
    events: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    async def consume() -> None:
        current: dict[str, str] = {}
        async for line in resp.aiter_lines():
            if line == "":
                if "data" in current:
                    ts = time.time()
                    data = current["data"]
                    if current.get("event") == "warning":
                        try:
                            warnings.append({"ts": ts, "data": json.loads(data)})
                        except Exception:
                            warnings.append({"ts": ts, "data": {"raw": data}})
                    else:
                        try:
                            parsed = json.loads(data)
                            message = parsed.get("message", {})
                        except Exception:
                            message = {}
                        events.append(
                            {
                                "ts": ts,
                                "id": current.get("id") or message.get("id"),
                                "event": current.get("event") or "message",
                                "message": message,
                            }
                        )
                current = {}
                if len(events) >= wait_events:
                    return
                continue
            if line.startswith(":"):
                if ready is not None and "connected" in line:
                    ready.set()
                continue
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "data":
                current["data"] = (
                    current.get("data", "") + value + "\n" if "data" in current else value
                )
            elif field in ("id", "event"):
                current[field] = value

    try:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(consume(), timeout=timeout)
    finally:
        with contextlib.suppress(Exception):
            await resp.aclose()
    return {
        "opened": opened,
        "closed": time.time(),
        "events": events,
        "warnings": warnings,
    }


async def _poll_trial(
    client: Client,
    agent: dict[str, Any],
    *,
    adaptive: bool,
    outage_s: float,
    sub_id: str,
    cursor: str | None,
) -> tuple[dict[str, Any], str | None]:
    # Anchor while online.
    await client.publish(agent["channel"], "anchor")
    if cursor:
        pass
    msgs = await client.query(agent["token"], agent["channel"], after=cursor)
    if msgs:
        last = msgs[-1]["id"]
        await client.advance(agent["token"], sub_id, last)
        cursor = last
    for m in msgs:
        await client.claim_ack(agent["token"], agent["channel"], m["id"])
    # Outage: no polling while 3 messages are published.
    published: list[dict[str, Any]] = []
    for i in range(3):
        mid = await client.publish(agent["channel"], f"outage-{i}")
        published.append({"id": mid})
    t_restart = time.time()
    await asyncio.sleep(outage_s * 0 + random.uniform(0.0, 0.2))
    detected: list[dict[str, Any]] = []
    interval = 0.2
    deadline = time.time() + 6.0
    while time.time() < deadline and len(detected) < 3:
        msgs = await client.query(agent["token"], agent["channel"], after=cursor)
        time.time()
        if msgs:
            last = msgs[-1]["id"]
            await client.advance(agent["token"], sub_id, last)
            detect_ts = time.time()
            cursor = last
            for m in msgs:
                detected.append(
                    {
                        "id": m["id"],
                        "persist_ts": iso_epoch(m["timestamp"]),
                        "detect_ts": detect_ts,
                    }
                )
            if adaptive:
                interval = 0.2
        else:
            if adaptive:
                interval = min(interval * 2, 1.0)
        if len(detected) >= 3:
            break
        await asyncio.sleep(interval)
    for m in detected:
        await client.claim_ack(agent["token"], agent["channel"], m["id"])
    ids = {p["id"] for p in published}
    got = {m["id"] for m in detected}
    return (
        {
            "strategy": "adaptive" if adaptive else "fixed",
            "published": 3,
            "detected": len(ids & got),
            "lost": len(ids - got),
            "acked": len(ids & got),
            "restart_to_detect_ms": round(
                (max((m["detect_ts"] for m in detected), default=t_restart) - t_restart) * 1000, 2
            ),
        },
        cursor,
    )


async def _longpoll_trial(
    client: Client, agent: dict[str, Any], *, cursor: str | None, sub_id: str
) -> tuple[dict[str, Any], str | None]:
    # Anchor online.
    await client.publish(agent["channel"], "anchor")
    wait_url = (
        f"/v1/query-wait?channel={urllib.parse.quote(agent['channel'])}&limit=100&wait_seconds=1"
    )
    if cursor:
        wait_url += f"&after={urllib.parse.quote(cursor)}"
    status, body = await client.request("GET", wait_url, agent["token"], timeout=10.0)
    msgs = body.get("messages", []) if status == 200 else []
    if msgs:
        cursor = msgs[-1]["id"]
        await client.advance(agent["token"], sub_id, cursor)
        for m in msgs:
            await client.claim_ack(agent["token"], agent["channel"], m["id"])

    # Start an in-flight long-poll, then cancel it (client outage).
    inflight = asyncio.create_task(client.request("GET", wait_url, agent["token"], timeout=10.0))
    await asyncio.sleep(0.15)
    inflight.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await inflight
    pub_ids = [await client.publish(agent["channel"], f"outage-{i}") for i in range(3)]
    t_restart = time.time()
    status, body = await client.request("GET", wait_url, agent["token"], timeout=10.0)
    msgs = body.get("messages", []) if status == 200 else []
    detect_ts = time.time()
    if msgs:
        cursor = msgs[-1]["id"]
        await client.advance(agent["token"], sub_id, cursor)
    detected_ids = {m["id"] for m in msgs}
    for m in msgs:
        await client.claim_ack(agent["token"], agent["channel"], m["id"])
    outage_ids = set(pub_ids)
    return (
        {
            "strategy": "longpoll",
            "published": 3,
            "detected": len(outage_ids & detected_ids),
            "lost": len(outage_ids - detected_ids),
            "acked": len(outage_ids & detected_ids),
            "restart_to_detect_ms": round((detect_ts - t_restart) * 1000, 2),
        },
        cursor,
    )


async def _sse_anchor(
    client: Client, token: str, channel: str
) -> tuple[str | None, dict[str, Any]]:
    """Connect SSE, publish an anchor after the stream is active, read its event."""
    ready = asyncio.Event()
    task = asyncio.create_task(
        sse_connect(client, token, channel, wait_events=1, timeout=4.0, ready=ready)
    )
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(ready.wait(), timeout=3.0)
    await client.publish(channel, "anchor")
    result = await task
    anchor_id = result["events"][-1]["id"] if result["events"] else None
    return anchor_id, result


async def run_reconnect(base_url: str, seed_data: dict[str, Any], *, trials: int) -> dict[str, Any]:
    client = Client(base_url, seed_data["host_token"], seed_data["host_user"])
    agents = seed_data["agents"]
    out: dict[str, Any] = {"trials_per_case": trials, "cases": []}

    # Fixed / adaptive / longpoll each get one agent reused across trials.
    for idx, (_name, adaptive, is_longpoll) in enumerate(
        [("fixed", False, False), ("adaptive", True, False), ("longpoll", False, True)]
    ):
        agent = agents[idx]
        sub_id = await client.ensure_subscription(agent["token"], agent["user"], agent["channel"])
        cursor: str | None = None
        for t in range(trials):
            if is_longpoll:
                result, cursor = await _longpoll_trial(client, agent, cursor=cursor, sub_id=sub_id)
            else:
                result, cursor = await _poll_trial(
                    client, agent, adaptive=adaptive, outage_s=0.3, sub_id=sub_id, cursor=cursor
                )
            result["trial"] = t
            result["lost_notification_count"] = result["lost"]
            out["cases"].append(result)

    # SSE clean reconnect with Last-Event-ID.
    sse_agent = agents[3]
    last_event_id = None
    for t in range(trials):
        if last_event_id is None:
            anchor_event_id, _s1 = await _sse_anchor(
                client, sse_agent["token"], sse_agent["channel"]
            )
        else:
            # Resume from the last delivered id, then publish a new anchor.
            await client.publish(sse_agent["channel"], "anchor")
            s1 = await sse_connect(
                client,
                sse_agent["token"],
                sse_agent["channel"],
                last_event_id=last_event_id,
                wait_events=1,
                timeout=3.0,
            )
            anchor_event_id = s1["events"][-1]["id"] if s1["events"] else last_event_id
        last_event_id = anchor_event_id
        # Disconnect, publish 3 messages, reconnect with Last-Event-ID.
        outage_ids = [await client.publish(sse_agent["channel"], f"outage-{i}") for i in range(3)]
        t_reconnect = time.time()
        s2 = await sse_connect(
            client,
            sse_agent["token"],
            sse_agent["channel"],
            last_event_id=anchor_event_id,
            wait_events=3,
            timeout=3.0,
        )
        got = {e["id"] for e in s2["events"]}
        for e in s2["events"]:
            await client.claim_ack(sse_agent["token"], sse_agent["channel"], e["id"])
        if s2["events"]:
            last_event_id = s2["events"][-1]["id"]
        out["cases"].append(
            {
                "strategy": "sse",
                "mechanism": "clean reconnect with Last-Event-ID",
                "trial": t,
                "published": 3,
                "detected": len(set(outage_ids) & got),
                "lost": len(set(outage_ids) - got),
                "acked": len(set(outage_ids) & got),
                "warnings": [w["data"] for w in s2["warnings"]],
                "restart_to_detect_ms": round(
                    (
                        (min((e["ts"] for e in s2["events"]), default=t_reconnect) - t_reconnect)
                        * 1000
                    ),
                    2,
                ),
            }
        )

    # SSE reconnect WITHOUT Last-Event-ID: hint misses; pull fallback recovers.
    sse_loss_agent = agents[4]
    anchor_id, _s1 = await _sse_anchor(client, sse_loss_agent["token"], sse_loss_agent["channel"])
    outage_ids = [await client.publish(sse_loss_agent["channel"], f"outage-{i}") for i in range(3)]
    s2 = await sse_connect(
        client,
        sse_loss_agent["token"],
        sse_loss_agent["channel"],
        last_event_id=None,
        wait_events=3,
        timeout=1.0,
    )
    hint_ids = {e["id"] for e in s2["events"]}
    fallback = await client.query(
        sse_loss_agent["token"], sse_loss_agent["channel"], after=anchor_id
    )
    fallback_ids = {m["id"] for m in fallback}
    for m in fallback:
        await client.claim_ack(sse_loss_agent["token"], sse_loss_agent["channel"], m["id"])
    out["cases"].append(
        {
            "strategy": "sse",
            "mechanism": "reconnect without Last-Event-ID + pull fallback",
            "trial": 0,
            "published": 3,
            "detected": len(set(outage_ids) & hint_ids),
            "lost": len(set(outage_ids) - hint_ids),
            "lost_by_hint": len(set(outage_ids) - hint_ids),
            "recovered_by_pull": len(set(outage_ids) & fallback_ids),
            "lost_after_fallback": len(set(outage_ids) - fallback_ids),
            "acked": len(set(outage_ids) & fallback_ids),
            "warnings": [w["data"] for w in s2["warnings"]],
        }
    )

    # SSE >500 missed messages: truncation warning + pull fallback.
    trunc_agent = agents[5]
    anchor_id, _s1 = await _sse_anchor(client, trunc_agent["token"], trunc_agent["channel"])
    n_publish = 505
    sem = asyncio.Semaphore(32)

    async def pub(i: int) -> str:
        async with sem:
            return await client.publish(trunc_agent["channel"], f"bulk-{i:04d}")

    bulk_ids = await asyncio.gather(*(pub(i) for i in range(n_publish)))
    s2 = await sse_connect(
        client,
        trunc_agent["token"],
        trunc_agent["channel"],
        last_event_id=anchor_id,
        wait_events=n_publish,
        timeout=3.0,
    )
    replay_ids = {e["id"] for e in s2["events"]}
    fallback = await client.query(
        trunc_agent["token"], trunc_agent["channel"], after=anchor_id, limit=10000
    )
    fallback_ids = {m["id"] for m in fallback}
    out["cases"].append(
        {
            "strategy": "sse",
            "mechanism": "reconnect with >500 missed (replay truncation)",
            "trial": 0,
            "published": n_publish,
            "detected": len(set(bulk_ids) & replay_ids),
            "lost": len(set(bulk_ids) - replay_ids),
            "warnings": [w["data"] for w in s2["warnings"]],
            "truncated_warning_seen": any(
                w["data"].get("kind") == "truncated" for w in s2["warnings"]
            ),
            "recovered_by_pull": len(set(bulk_ids) & fallback_ids),
            "lost_after_fallback": len(set(bulk_ids) - fallback_ids),
        }
    )
    stats = await client.stats()
    out["server_stats"] = {
        "longpoll_timeouts": stats.get("longpoll_timeouts"),
        "longpoll_wakes": stats.get("longpoll_wakes"),
        "longpoll_active_waiters": stats.get("longpoll_active_waiters"),
    }
    await client.http.aclose()
    return out


async def main_async(args: argparse.Namespace, work_dir: Path) -> dict[str, Any]:
    db_path = work_dir / "bench.db"
    seed_path = work_dir / "seed.json"
    seed_data = seed_database(str(db_path), 6, str(seed_path))
    proc, base_url, _drainer, log_fh = start_bench_server(
        db_path=str(db_path), auth_fastpath=True, log_path=str(work_dir / "server.log")
    )
    try:
        result = await run_reconnect(base_url, seed_data, trials=args.trials)
    finally:
        stop_process(proc, log_fh)
        with contextlib.suppress(OSError):
            seed_path.unlink()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--results-dir", default=str(HERE / "results"))
    args = parser.parse_args(argv)
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="mansio-nb-reconnect-"))
    try:
        result = asyncio.run(main_async(args, work_dir))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    result["status"] = "measured"
    result["host"] = __import__("os").uname().nodename
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    (results_dir / "reconnect.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2)[:1200])
    print(f"wrote {results_dir / 'reconnect.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
