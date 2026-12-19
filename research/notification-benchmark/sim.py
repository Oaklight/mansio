"""Async simulator for synthetic Mansio notification arms.

Each agent owns one queue mailbox stream (``mbx:<index>``), a token, and a
notification strategy:

* ``fixed``    -- full query every 200 ms while idle;
* ``adaptive`` -- full query with exponential backoff on empty results
                  (200 ms base, x2, 1 s cap), reset to base on a hit;
* ``longpoll`` -- bounded long-poll against the isolated ``/v1/query-wait``
                  prototype (2 s bound by default);
* ``sse``      -- persistent SSE subscription used only as a hint; the
                  message is claimed/processed/ACKed on the queue at the next
                  safe point.

All arms share the same queue delivery contract: a message is *detected* by
the notification strategy, *delivered* to the runtime at the earliest safe
point at or after detection (idle immediately; busy at ``busy_until``),
claimed with a lease, *processed* after a simulated fixed work duration, and
then explicitly *ACKed* with ``/v1/queue/ack``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from _bootstrap import REPO_ROOT  # noqa: F401
from mansio_client._vendor.httpclient import AsyncClient
from mansio_client._vendor.sse import AsyncSSEClient


def iso_epoch(ts: str) -> float:
    """Parse an ISO-8601 server timestamp to epoch seconds."""
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (deterministic for small samples)."""
    if not values:
        return None
    ordered = sorted(values)
    if pct <= 0:
        return ordered[0]
    if pct >= 100:
        return ordered[-1]
    import math

    index = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[index]


def summarize(values: list[float]) -> dict[str, Any]:
    """Return count/min/mean/p50/p95/p99/max for a latency list."""
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 6),
        "mean": round(sum(values) / len(values), 6),
        "p50": round(percentile(values, 50) or 0.0, 6),
        "p95": round(percentile(values, 95) or 0.0, 6),
        "p99": round(percentile(values, 99) or 0.0, 6),
        "max": round(max(values), 6),
    }


@dataclass
class AgentSpec:
    index: int
    user: str
    token: str
    channel: str


@dataclass
class StrategyConfig:
    name: str
    fixed_interval_s: float = 0.2
    adaptive_base_s: float = 0.2
    adaptive_cap_s: float = 1.0
    adaptive_factor: float = 2.0
    longpoll_wait_s: float = 2.0
    query_limit: int = 100


@dataclass
class SimConfig:
    base_url: str
    host_token: str
    host_user: str
    strategy: StrategyConfig
    agents: list[AgentSpec]
    work_s: float = 0.005
    busy_s: float = 0.3
    publish_concurrency: int = 32
    publish_stagger_s: float = 0.15
    poll_timeout_s: float = 15.0
    round_timeout_s: float = 90.0
    seed: int = 20261218
    profile: str = "synthetic"


@dataclass
class SimStats:
    samples: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    polls_total: int = 0
    polls_empty: int = 0
    longpoll_requests: int = 0
    longpoll_empty: int = 0
    sse_events: int = 0
    sse_warnings: list[dict[str, Any]] = field(default_factory=list)
    cursor_advance_s: list[float] = field(default_factory=list)


class AgentSim:
    """One synthetic mailbox agent with a notification strategy."""

    def __init__(self, sim: ScenarioSim, spec: AgentSpec) -> None:
        self.sim = sim
        self.index = spec.index
        self.user = spec.user
        self.token = spec.token
        self.channel = spec.channel
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.cursor: str | None = None
        self.sub_id: str | None = None
        self.busy_until: float = 0.0
        self.active_phase: str = "idle"
        self.active_round: int = -1
        self.polls_total = 0
        self.polls_empty = 0
        self.longpoll_requests = 0
        self.longpoll_empty = 0
        self.sse_events = 0
        self.seen: set[str] = set()
        self.connected = asyncio.Event()
        self.started = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.sse_client: AsyncSSEClient | None = None
        self._deliver_tasks: set[asyncio.Task] = set()
        self._rng = random.Random(sim.config.seed + spec.index * 7919)

    # ── setup ────────────────────────────────────────────────────

    async def create_subscription(self) -> None:
        status, body = await self.sim.request(
            "POST",
            "/v1/subscriptions",
            self.token,
            {"user_id": self.user, "stream": self.channel, "mode": "pull"},
            timeout=30.0,
        )
        if status != 200:
            raise RuntimeError(f"subscription create failed: {status} {body}")
        self.sub_id = body["subscription"]["id"]

    # ── notification strategies ──────────────────────────────────

    async def run(self) -> None:
        name = self.sim.config.strategy.name
        try:
            if name in ("fixed", "adaptive"):
                await self._poll_loop()
            elif name == "longpoll":
                await self._longpoll_loop()
            elif name == "sse":
                await self._sse_loop()
            else:
                raise ValueError(f"unknown strategy {name!r}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.sim.stats.errors.append(
                {"agent": self.user, "where": "loop", "error": f"{type(exc).__name__}: {exc}"}
            )

    async def _poll_loop(self) -> None:
        cfg = self.sim.config.strategy
        adaptive = cfg.name == "adaptive"
        interval = cfg.adaptive_base_s if adaptive else cfg.fixed_interval_s
        # Random phase avoids a synthetic thundering herd and samples uniform
        # polling phase for fixed-interval arms.
        await asyncio.sleep(self._rng.uniform(0.0, interval))
        self.started.set()
        while True:
            url = f"/v1/query?channel={urllib.parse.quote(self.channel)}&limit={cfg.query_limit}"
            if self.cursor:
                url += f"&after={urllib.parse.quote(self.cursor)}"
            status, body = await self.sim.request(
                "GET", url, self.token, timeout=self.sim.config.poll_timeout_s
            )
            now = time.time()
            if status != 200 or not isinstance(body, dict):
                self.sim.stats.errors.append(
                    {"agent": self.user, "where": "poll", "status": status, "body": str(body)[:200]}
                )
                await asyncio.sleep(interval)
                continue
            messages = body.get("messages") or []
            self.polls_total += 1
            self.sim.stats.polls_total += 1
            if messages:
                if adaptive:
                    interval = cfg.adaptive_base_s
                await self._on_detected(messages, now)
            else:
                self.polls_empty += 1
                self.sim.stats.polls_empty += 1
                if adaptive:
                    interval = min(interval * cfg.adaptive_factor, cfg.adaptive_cap_s)
            await asyncio.sleep(interval)

    async def _longpoll_loop(self) -> None:
        cfg = self.sim.config.strategy
        self.started.set()
        while True:
            url = (
                f"/v1/query-wait?channel={urllib.parse.quote(self.channel)}"
                f"&limit={cfg.query_limit}&wait_seconds={cfg.longpoll_wait_s}"
            )
            if self.cursor:
                url += f"&after={urllib.parse.quote(self.cursor)}"
            status, body = await self.sim.request(
                "GET", url, self.token, timeout=cfg.longpoll_wait_s + 10.0
            )
            now = time.time()
            if status != 200 or not isinstance(body, dict):
                self.sim.stats.errors.append(
                    {
                        "agent": self.user,
                        "where": "longpoll",
                        "status": status,
                        "body": str(body)[:200],
                    }
                )
                await asyncio.sleep(0.1)
                continue
            self.longpoll_requests += 1
            self.sim.stats.longpoll_requests += 1
            messages = body.get("messages") or []
            if messages:
                await self._on_detected(messages, now)
            else:
                self.longpoll_empty += 1
                self.sim.stats.longpoll_empty += 1

    async def _sse_loop(self) -> None:
        async def transport(
            url: str, *, headers=None, stream=True, timeout=30.0, verify=True, **_kw
        ):
            response = await self.sim.http.get(
                url, headers=headers, stream=True, timeout=timeout, verify=verify
            )
            if getattr(response, "ok", False):
                self.connected.set()
                self.started.set()
            return response

        url = (
            f"{self.sim.config.base_url}/v1/subscribe"
            f"?channel={urllib.parse.quote(self.channel)}&user_id={urllib.parse.quote(self.user)}"
        )
        client = AsyncSSEClient(
            url,
            headers=self.headers,
            timeout=45.0,
            retry_interval=1000,
            max_retries=-1,
            transport=transport,
        )
        self.sse_client = client
        try:
            async for event in client:
                now = time.time()
                if event.event == "warning":
                    try:
                        warn = json.loads(event.data)
                    except Exception:
                        warn = {"raw": event.data}
                    self.sim.stats.sse_warnings.append({"agent": self.user, "warning": warn})
                    continue
                try:
                    payload = json.loads(event.data)
                    message = payload["message"]
                except Exception as exc:  # noqa: BLE001
                    self.sim.stats.errors.append(
                        {"agent": self.user, "where": "sse-parse", "error": str(exc)}
                    )
                    continue
                self.sse_events += 1
                self.sim.stats.sse_events += 1
                await self._on_detected([message], now)
        finally:
            await client.close()

    # ── detection → delivery → process → ACK ─────────────────────

    async def _on_detected(self, messages: list[dict[str, Any]], detect_ts: float) -> None:
        fresh = [m for m in messages if m.get("id") not in self.seen]
        if not fresh:
            return
        notify_ts = detect_ts
        last_id = fresh[-1]["id"]
        if self.sim.config.strategy.name in ("fixed", "adaptive", "longpoll"):
            if self.sub_id is not None:
                t0 = time.time()
                try:
                    await self.sim.request(
                        "POST",
                        f"/v1/subscriptions/{urllib.parse.quote(self.sub_id)}/advance",
                        self.token,
                        {"cursor": last_id},
                        timeout=15.0,
                    )
                    self.sim.stats.cursor_advance_s.append(time.time() - t0)
                except Exception as exc:  # noqa: BLE001
                    self.sim.stats.errors.append(
                        {"agent": self.user, "where": "advance", "error": str(exc)}
                    )
            self.cursor = last_id
            # AgentDelivery.pull commits the cursor advance before returning
            # the messages to its caller, so the agent observes the message
            # only after this commit completes.
            detect_ts = time.time()
        for message in fresh:
            mid = message["id"]
            if mid in self.seen:
                continue
            self.seen.add(mid)
            persist_ts = iso_epoch(message["timestamp"])
            safe_point_ts = max(detect_ts, self.busy_until)
            task = asyncio.create_task(
                self._deliver(message, persist_ts, notify_ts, detect_ts, safe_point_ts)
            )
            self._deliver_tasks.add(task)
            task.add_done_callback(self._deliver_tasks.discard)

    async def _deliver(
        self,
        message: dict[str, Any],
        persist_ts: float,
        notify_ts: float,
        detect_ts: float,
        safe_point_ts: float,
    ) -> None:
        mid = message["id"]
        phase = self.active_phase
        rnd = self.active_round
        try:
            wait = safe_point_ts - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            delivery_ts = time.time()
            status, body = await self.sim.request(
                "POST",
                "/v1/queue/claim",
                self.token,
                {"channel": self.channel, "message_id": mid, "lease_seconds": 60},
                timeout=30.0,
            )
            claim_ts = time.time()
            if status != 200 or not isinstance(body, dict) or not body.get("claimed"):
                self.sim.stats.errors.append(
                    {
                        "agent": self.user,
                        "where": "claim",
                        "msg": mid,
                        "status": status,
                        "body": str(body)[:200],
                    }
                )
                self.sim.record_sample(
                    {
                        "agent": self.user,
                        "msg_id": mid,
                        "phase": phase,
                        "round": rnd,
                        "persist_ts": persist_ts,
                        "notify_ts": notify_ts,
                        "detect_ts": detect_ts,
                        "safe_point_ts": safe_point_ts,
                        "delivery_ts": delivery_ts,
                        "claim_ts": claim_ts,
                        "processed_ts": None,
                        "ack_ts": None,
                        "acked": False,
                        "error": "claim_failed",
                    }
                )
                return
            claim_result = body.get("result") or {}
            claimed_msg = claim_result.get("message") or {}
            canonical_id = claimed_msg.get("id", mid)
            if self.sim.config.work_s > 0:
                await asyncio.sleep(self.sim.config.work_s)
            processed_ts = time.time()
            status2, body2 = await self.sim.request(
                "POST",
                "/v1/queue/ack",
                self.token,
                {"message_id": canonical_id},
                timeout=30.0,
            )
            ack_ts = time.time()
            acked = status2 == 200 and isinstance(body2, dict) and bool(body2.get("acked"))
            if not acked:
                self.sim.stats.errors.append(
                    {
                        "agent": self.user,
                        "where": "ack",
                        "msg": canonical_id,
                        "status": status2,
                        "body": str(body2)[:200],
                    }
                )
            self.sim.record_sample(
                {
                    "agent": self.user,
                    "msg_id": canonical_id,
                    "phase": phase,
                    "round": rnd,
                    "persist_ts": persist_ts,
                    "notify_ts": notify_ts,
                    "detect_ts": detect_ts,
                    "safe_point_ts": safe_point_ts,
                    "delivery_ts": delivery_ts,
                    "claim_ts": claim_ts,
                    "processed_ts": processed_ts,
                    "ack_ts": ack_ts,
                    "acked": acked,
                    "error": None,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.sim.stats.errors.append(
                {
                    "agent": self.user,
                    "where": "deliver",
                    "msg": mid,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            self.sim.record_sample(
                {
                    "agent": self.user,
                    "msg_id": mid,
                    "phase": phase,
                    "round": rnd,
                    "persist_ts": persist_ts,
                    "notify_ts": notify_ts,
                    "detect_ts": detect_ts,
                    "safe_point_ts": safe_point_ts,
                    "delivery_ts": None,
                    "claim_ts": None,
                    "processed_ts": None,
                    "ack_ts": None,
                    "acked": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    async def shutdown(self) -> None:
        if self.sse_client is not None:
            with contextlib.suppress(Exception):
                self.sse_client.stop()
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(
                    asyncio.gather(self.task, return_exceptions=True), timeout=3.0
                )
        if self._deliver_tasks:
            await asyncio.wait_for(
                asyncio.gather(*self._deliver_tasks, return_exceptions=True), timeout=3.0
            )


class ScenarioSim:
    """Runs one (strategy, agent count) scenario against a live server."""

    def __init__(self, config: SimConfig) -> None:
        self.config = config
        self.stats = SimStats()
        self.http = AsyncClient(
            headers={"Content-Type": "application/json"},
            timeout=30.0,
            pool_size=max(32, min(2048, len(config.agents) * 2 + 16)),
            max_total_connections=max(256, len(config.agents) * 3 + 64),
        )
        self.agent_sims = [AgentSim(self, spec) for spec in config.agents]
        self._done_event = asyncio.Event()
        self._done_ids: set[str] = set()
        self._sample_ids: dict[str, dict[str, Any]] = {}

    async def request(
        self,
        method: str,
        path: str,
        token: str | None,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> tuple[int, Any]:
        url = f"{self.config.base_url}{path}"
        headers = {"Authorization": f"Bearer {token}"} if token else None
        kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout}
        if payload is not None:
            kwargs["json"] = payload
        response = await self.http.request(method, url, **kwargs)
        status = int(response.status_code)
        try:
            body = response.json()
        except Exception:
            body = response.text()
        return status, body

    def record_sample(self, sample: dict[str, Any]) -> None:
        self.stats.samples.append(sample)
        self._sample_ids.setdefault(sample["msg_id"], sample)
        self._done_ids.add(sample["msg_id"])
        self._done_event.set()

    async def start_agents(self, create_subscriptions: bool) -> None:
        strategy = self.config.strategy.name
        if create_subscriptions:
            sem = asyncio.Semaphore(64)

            async def sub(agent: AgentSim) -> None:
                async with sem:
                    await agent.create_subscription()

            await asyncio.gather(*(sub(a) for a in self.agent_sims))
        for agent in self.agent_sims:
            agent.task = asyncio.create_task(agent.run(), name=f"{strategy}-{agent.index}")

    async def wait_ready(self) -> None:
        strategy = self.config.strategy.name
        if strategy == "sse":
            await asyncio.wait_for(
                asyncio.gather(*(a.connected.wait() for a in self.agent_sims)), timeout=60.0
            )
            await asyncio.sleep(0.1)
        elif strategy == "longpoll":
            await asyncio.wait_for(
                asyncio.gather(*(a.started.wait() for a in self.agent_sims)), timeout=30.0
            )
            # Wait until every agent's first long-poll is parked on the server,
            # so the idle window measures steady-state timeout cycles rather
            # than the staggered startup of 1000 subscriptions/queries.
            need = len(self.agent_sims)
            deadline = time.time() + 60.0
            while time.time() < deadline:
                try:
                    stats = await self._fetch_server_stats()
                    if stats.get("longpoll_active_waiters", 0) >= need:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.05)
        else:
            # Wait for one completed poll per agent so every poll cursor and
            # subscription is initialized before measuring idle behavior.
            deadline = time.time() + 60.0
            while time.time() < deadline:
                if all(a.polls_total >= 1 for a in self.agent_sims):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)

    async def _fetch_server_stats(self) -> dict[str, Any]:
        import urllib.request

        def fetch() -> dict[str, Any]:
            with urllib.request.urlopen(
                self.config.base_url + "/bench/stats", timeout=10.0
            ) as resp:
                return json.loads(resp.read().decode())

        return await asyncio.to_thread(fetch)

    def snapshot_poll_counters(self) -> dict[str, int]:
        return {
            "polls_total": sum(a.polls_total for a in self.agent_sims),
            "polls_empty": sum(a.polls_empty for a in self.agent_sims),
            "longpoll_requests": sum(a.longpoll_requests for a in self.agent_sims),
            "longpoll_empty": sum(a.longpoll_empty for a in self.agent_sims),
            "sse_events": sum(a.sse_events for a in self.agent_sims),
        }

    async def publish_one(self, agent: AgentSim, payload: str) -> str:
        status, body = await self.request(
            "POST",
            "/v1/publish",
            self.config.host_token,
            {
                "channel": agent.channel,
                "sender": self.config.host_user,
                "msg_type": "text",
                "payload": payload,
            },
            timeout=30.0,
        )
        if status != 200:
            raise RuntimeError(f"publish failed for {agent.channel}: {status} {body}")
        return str(body["message_id"])

    async def run_round(self, phase: str, round_index: int) -> dict[str, Any]:  # noqa: C901
        agents = self.agent_sims
        for agent in agents:
            agent.active_phase = phase
            agent.active_round = round_index
            if phase == "idle":
                agent.busy_until = 0.0
        sem = asyncio.Semaphore(self.config.publish_concurrency)
        kicking = time.time()

        rng = random.Random(self.config.seed + len(self.agent_sims) * 31 + round_index * 7)

        async def publish_for(agent: AgentSim) -> str:
            async with sem:
                if self.config.publish_stagger_s > 0 and len(agents) > 1:
                    await asyncio.sleep(rng.uniform(0.0, self.config.publish_stagger_s))
                if phase == "busy":
                    # The busy turn starts at the safe point before this
                    # message is persisted, so detection lands mid-turn.
                    agent.busy_until = time.time() + self.config.busy_s
                payload = f"{phase}-r{round_index}-{agent.user}-{kicking}"
                return await self.publish_one(agent, payload)

        deadline = time.time() + self.config.round_timeout_s
        tasks = [asyncio.create_task(publish_for(a)) for a in agents]
        done, pending = await asyncio.wait(tasks, timeout=max(0.5, deadline - time.time()))
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            self.stats.errors.append(
                {
                    "where": "publish",
                    "error": f"publish phase timed out with {len(pending)} pending",
                }
            )
        results = []
        for task in tasks:
            if task.cancelled():
                results.append(RuntimeError("publish cancelled"))
            elif task.exception() is not None:
                results.append(task.exception())
            else:
                results.append(task.result())
        published: list[str] = []
        failures = 0
        for res in results:
            if isinstance(res, Exception):
                failures += 1
                self.stats.errors.append(
                    {"where": "publish", "error": f"{type(res).__name__}: {res}"}
                )
            else:
                published.append(res)
        if not published:
            return {"published": 0, "completed": 0, "failures": failures, "timed_out": True}
        ids = set(published)
        while time.time() < deadline:
            if ids <= self._done_ids:
                break
            self._done_event.clear()
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._done_event.wait(), timeout=min(0.5, remaining))
        completed = len(ids & self._done_ids)
        return {
            "published": len(published),
            "completed": completed,
            "missing": len(ids - self._done_ids),
            "failures": failures,
            "timed_out": completed < len(ids),
        }

    async def shutdown(self) -> None:
        await asyncio.gather(*(a.shutdown() for a in self.agent_sims), return_exceptions=True)
        # close_all_nowait avoids a wait_closed() hang on half-closed pooled
        # keep-alive sockets during scenario teardown; the process reuses the
        # same shared client across at most one scenario.
        try:
            await asyncio.wait_for(self.http.aclose(), timeout=3.0)
        except (asyncio.TimeoutError, Exception):
            with contextlib.suppress(Exception):
                self.http._pool.close_all_nowait()  # noqa: SLF001
