from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from enum import Enum
from pathlib import Path

import pytest

from mansio_v1.elastic import ElasticRunError, ElasticScheduler
from mansio_v1.scheduler import AgentSpec, MailboxQueue, Task


class Status(Enum):
    READY = "ready"
    RETRY = "retry"
    CLOSED = "closed"


class FakeSubscription:
    def __init__(self, hub: FakeReadiness, agent_id: str, project_id: str) -> None:
        self.hub = hub
        self.agent_id = agent_id
        self.project_id = project_id
        self.feedback: list[bool] = []
        self.backoff_until = 0.0

    async def wait(self) -> Status:
        delay = self.backoff_until - asyncio.get_running_loop().time()
        if delay > 0:
            await asyncio.sleep(delay)
        if self.hub.closed or self.hub.scheduler.stop_requested:
            return Status.CLOSED
        return self.hub.status

    def claim_finished(self, *, claimed: bool) -> None:
        self.feedback.append(claimed)
        self.hub.feedback.append((self.agent_id, self.project_id, claimed))
        loop = asyncio.get_running_loop()
        self.backoff_until = loop.time() + (0 if claimed else 0.001)


class FakeReadiness:
    def __init__(self, status: Status = Status.READY) -> None:
        self.status = status
        self.scheduler: ElasticScheduler
        self.subscriptions: dict[tuple[str, str], FakeSubscription] = {}
        self.feedback: list[tuple[str, str, bool]] = []
        self.notifications: list[tuple[str | None, str | None]] = []
        self.closed = False
        self.started = False

    def subscribe(self, agent_id: str, project_id: str) -> FakeSubscription:
        subscription = FakeSubscription(self, agent_id, project_id)
        self.subscriptions[agent_id, project_id] = subscription
        return subscription

    def notify(
        self, agent_id: str | None = None, project_id: str | None = None
    ) -> None:
        self.notifications.append((agent_id, project_id))

    async def start(self) -> FakeReadiness:
        self.started = True
        return self

    async def close(self) -> None:
        self.closed = True


class CountingQueue(MailboxQueue):
    def __init__(self, path: Path, *, lease_ms: int = 5000) -> None:
        super().__init__(path, lease_ms=lease_ms)
        self.connection_threads: set[int] = set()
        self.closed_threads: set[int] = set()
        self.count_lock = threading.Lock()

    def _mbox(self):
        existed = hasattr(self._local, "mbox")
        mbox = super()._mbox()
        if not existed:
            with self.count_lock:
                self.connection_threads.add(threading.get_ident())
        return mbox

    def close_thread(self) -> None:
        existed = hasattr(self._local, "mbox")
        super().close_thread()
        if existed:
            with self.count_lock:
                self.closed_threads.add(threading.get_ident())


def make_scheduler(
    queue: MailboxQueue,
    agents: list[AgentSpec],
    *,
    db_workers: int = 2,
    work_workers: int = 2,
    status: Status = Status.READY,
    max_inflight: int | None = None,
) -> tuple[ElasticScheduler, FakeReadiness]:
    readiness = FakeReadiness(status)
    scheduler = ElasticScheduler(
        queue,
        agents,
        readiness,  # type: ignore[arg-type]
        db_workers=db_workers,
        work_workers=work_workers,
        max_inflight=max_inflight,
    )
    readiness.scheduler = scheduler
    return scheduler, readiness


def test_many_logical_agents_use_bounded_threads_and_connections(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = CountingQueue(tmp_path / "bounded.db")
        total = 128
        for index in range(total):
            queue.add(Task(id=f"T{index}", project_id="P", title="work"))
        lock = threading.Lock()
        active_agents: set[str] = set()
        work_threads: set[int] = set()
        active = 0
        peak = 0
        remaining = total
        violations: list[str] = []
        scheduler: ElasticScheduler

        def make_fn(agent_id: str):
            def fn(task: Task) -> str:
                nonlocal active, peak, remaining
                with lock:
                    if agent_id in active_agents:
                        violations.append(f"concurrent agent: {agent_id}")
                    active_agents.add(agent_id)
                    active += 1
                    peak = max(peak, active)
                    work_threads.add(threading.get_ident())
                time.sleep(0.002)
                with lock:
                    active_agents.remove(agent_id)
                    active -= 1
                    remaining -= 1
                    if remaining == 0:
                        scheduler.request_stop()
                return f"done:{task.id}"

            return fn

        agents = [AgentSpec(f"A{i}", ["P"], make_fn(f"A{i}")) for i in range(total)]
        scheduler, _ = make_scheduler(
            queue, agents, db_workers=3, work_workers=2
        )
        results = await scheduler.run(timeout_s=5)
        assert len(results) == total
        assert len({result.task_id for result in results}) == total
        assert not violations
        assert peak <= 2
        assert len(work_threads) <= 2
        main_thread = threading.get_ident()
        assert len(queue.connection_threads - {main_thread}) <= 3
        assert queue.closed_threads
        assert queue.closed_threads <= queue.connection_threads
        assert not work_threads & queue.connection_threads
        connection = queue._mbox()._conn
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert all(
            queue._mbox().get(f"T{index}").status == "acked"  # type: ignore[union-attr]
            for index in range(total)
        )
        assert not [
            thread
            for thread in threading.enumerate()
            if thread.name.startswith(("mansio-elastic-db-", "mansio-elastic-work"))
        ]

    asyncio.run(scenario())


def test_sync_backpressure_precedes_claim_and_prevents_lease_queueing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "backpressure.db", lease_ms=5000)
        total = 8
        for index in range(total):
            queue.add(Task(id=f"T{index}", project_id="P", title="work"))
        started = 0
        remaining = total
        lock = threading.Lock()
        finish = threading.Event()
        scheduler: ElasticScheduler

        def fn(task: Task) -> str:
            nonlocal started, remaining
            with lock:
                started += 1
            assert finish.wait(5)
            with lock:
                remaining -= 1
                if remaining == 0:
                    scheduler.request_stop()
            return "ok"

        agents = [AgentSpec(f"A{i}", ["P"], fn) for i in range(total)]
        scheduler, _ = make_scheduler(
            queue, agents, db_workers=4, work_workers=2
        )
        running = asyncio.create_task(scheduler.run(timeout_s=10))
        for _ in range(400):
            with lock:
                if started == 2:
                    break
            await asyncio.sleep(0.005)
        with lock:
            assert started == 2
        await asyncio.sleep(0.05)
        claimed = queue._mbox().list_messages(status="claimed")
        assert len(claimed) == 2
        finish.set()
        results = await running
        assert len(results) == total
        assert scheduler.stats.stale_acks == 0

    asyncio.run(scenario())


def test_project_rotation_is_fair_with_one_bounded_agent(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "fair.db")
        for project in ("P1", "P2"):
            for index in range(4):
                queue.add(Task(id=f"{project}-{index}", project_id=project, title="work"))
        sequence: list[str] = []
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            sequence.append(task.project_id)
            if len(sequence) == 8:
                scheduler.request_stop()
            return "ok"

        scheduler, _ = make_scheduler(
            queue, [AgentSpec("A", ["P1", "P2"], fn)], db_workers=1, work_workers=1
        )
        results = await scheduler.run(timeout_s=2)
        assert len(results) == 8
        assert sequence == ["P1", "P2"] * 4

    asyncio.run(scenario())


def _result_of(queue: MailboxQueue, task_id: str) -> str | None:
    message = queue._mbox().get(task_id)
    return message.result if message is not None and message.status == "acked" else None


def test_sync_dependency_reads_stay_on_db_pool_and_preserve_order(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = CountingQueue(tmp_path / "dependencies.db")
        projects = ("P0", "P1", "P2")
        requires: dict[str, list[str]] = {}
        for p, project in enumerate(projects):
            for stage in range(3):
                task_id = f"{project}-s{stage}"
                deps = [f"{project}-s{stage - 1}"] if stage else []
                if stage == 2:
                    deps.append(f"{projects[(p + 1) % 3]}-s1")
                requires[task_id] = deps
                queue.add(
                    Task(
                        id=task_id,
                        project_id=project,
                        title="work",
                        requires=deps,
                    )
                )
        remaining = len(requires)
        violations: list[str] = []
        work_threads: set[int] = set()
        lock = threading.Lock()
        scheduler: ElasticScheduler

        def fn(task: Task) -> str:
            nonlocal remaining
            with lock:
                work_threads.add(threading.get_ident())
            dependency_results = [
                scheduler.db_blocking(_result_of, queue, dependency)
                for dependency in task.requires
            ]
            if any(result is None for result in dependency_results):
                violations.append(task.id)
            with lock:
                remaining -= 1
                if remaining == 0:
                    scheduler.request_stop()
            return task.id + ":" + "|".join(sorted(result or "MISSING" for result in dependency_results))

        agents = [AgentSpec(f"A{i}", list(projects), fn) for i in range(4)]
        scheduler, readiness = make_scheduler(
            queue, agents, db_workers=2, work_workers=2
        )
        results = await scheduler.run(timeout_s=5)
        assert len(results) == len(requires)
        assert not violations
        assert readiness.notifications == [(None, None)] * len(requires)
        assert not work_threads & queue.connection_threads
        for task_id, deps in requires.items():
            expected_deps = sorted(queue._mbox().get(dep).result for dep in deps)  # type: ignore[union-attr]
            message = queue._mbox().get(task_id)
            assert message is not None and message.status == "acked"
            assert message.result == task_id + ":" + "|".join(expected_deps)

    asyncio.run(scenario())


def test_graceful_stop_waits_for_running_function_and_ack(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "graceful.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        started = asyncio.Event()
        finish = asyncio.Event()

        async def fn(task: Task) -> str:
            started.set()
            await finish.wait()
            return "finished"

        scheduler, _ = make_scheduler(
            queue, [AgentSpec("A", ["P"], fn)], max_inflight=1
        )
        running = asyncio.create_task(scheduler.run(timeout_s=5))
        await started.wait()
        scheduler.request_stop()
        await asyncio.sleep(0.02)
        assert not running.done()
        finish.set()
        results = await running
        assert len(results) == 1 and results[0].outcome == "finished"
        message = queue._mbox().get("T")
        assert message is not None and message.status == "acked"
        assert scheduler.stats.done == 1
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 1

    asyncio.run(scenario())


def test_stop_during_claim_releases_receipt_without_calling_fn(tmp_path: Path) -> None:
    class BlockingClaimQueue(MailboxQueue):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self.entered = threading.Event()
            self.proceed = threading.Event()
            self.block = True

        def claim(self, agent_id: str, project_id: str | None = None):
            if self.block:
                self.block = False
                self.entered.set()
                assert self.proceed.wait(5)
            return super().claim(agent_id, project_id)

    async def scenario() -> None:
        queue = BlockingClaimQueue(tmp_path / "stop-claim.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        calls: list[str] = []
        scheduler, readiness = make_scheduler(
            queue, [AgentSpec("A", ["P"], lambda task: calls.append(task.id) or "ok")]
        )
        running = asyncio.create_task(scheduler.run(timeout_s=5))
        assert await asyncio.to_thread(queue.entered.wait, 5)
        scheduler.request_stop()
        queue.proceed.set()
        results = await running
        assert results == [] and calls == []
        assert scheduler.stats.released == 1
        message = queue._mbox().get("T")
        assert message is not None and message.status == "pending"
        assert readiness.feedback == [("A", "P", True)]

    asyncio.run(scenario())


def test_claim_exception_releases_readiness_credit_exactly_once() -> None:
    class BrokenQueue:
        def claim(self, agent_id: str, project: str):
            raise RuntimeError("claim failed")

        def close_thread(self) -> None:
            pass

    async def scenario() -> None:
        scheduler, readiness = make_scheduler(
            BrokenQueue(),  # type: ignore[arg-type]
            [AgentSpec("A", ["P"], lambda task: "unused")],
            db_workers=1,
            work_workers=1,
        )
        with pytest.raises(ElasticRunError, match="claim failed"):
            await scheduler.run(timeout_s=1)
        assert readiness.feedback == [("A", "P", False)]
        assert readiness.closed

    asyncio.run(scenario())


def test_closed_and_unknown_readiness_never_claim(tmp_path: Path) -> None:
    async def scenario() -> None:
        for status in (Status.CLOSED, "unknown"):
            queue = MailboxQueue(tmp_path / f"{status}.db")
            queue.add(Task(id="T", project_id="P", title="work"))
            scheduler, readiness = make_scheduler(
                queue, [AgentSpec("A", ["P"], lambda task: "bad")], status=status  # type: ignore[arg-type]
            )
            if status == Status.CLOSED:
                assert await scheduler.run(timeout_s=1) == []
            else:
                with pytest.raises(ElasticRunError, match="unknown readiness"):
                    await scheduler.run(timeout_s=1)
            message = queue._mbox().get("T")
            assert message is not None
            assert (message.status, message.attempt, message.fence) == ("pending", 0, 0)
            assert readiness.feedback == []

    asyncio.run(scenario())


def test_stale_ack_is_rejected_and_current_receipt_can_finish(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "stale.db", lease_ms=1000)
        queue.add(Task(id="T", project_id="P", title="work"))
        started = asyncio.Event()
        finish = asyncio.Event()

        async def fn(task: Task) -> str:
            started.set()
            await finish.wait()
            return "stale"

        scheduler, _ = make_scheduler(
            queue, [AgentSpec("A", ["P"], fn)], db_workers=2, work_workers=1
        )
        running = asyncio.create_task(scheduler.run(timeout_s=5))
        await started.wait()
        await asyncio.sleep(1.1)
        current = await scheduler.db(queue.claim, "B", "P")
        assert current is not None
        finish.set()
        for _ in range(100):
            if scheduler.stats.stale_acks:
                break
            await asyncio.sleep(0.01)
        assert scheduler.stats.stale_acks == 1
        assert not running.done()
        await scheduler.db(queue.done, "B", "T", "current", claim=current.claim)
        scheduler.request_stop()
        assert await running == []
        assert scheduler.errors == []
        assert scheduler.results == []
        message = queue._mbox().get("T")
        assert message is not None
        assert (message.status, message.result) == ("acked", "current")

    asyncio.run(scenario())


def test_base_exception_releases_claim_before_propagating(tmp_path: Path) -> None:
    class Fatal(BaseException):
        pass

    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "fatal.db")
        queue.add(Task(id="T", project_id="P", title="work"))

        async def fn(task: Task) -> str:
            raise Fatal("fatal")

        scheduler, _ = make_scheduler(queue, [AgentSpec("A", ["P"], fn)])
        with pytest.raises(ElasticRunError) as caught:
            await scheduler.run(timeout_s=1)
        assert any(isinstance(error, Fatal) for error in caught.value.errors)
        assert scheduler.stats.released == 1
        message = queue._mbox().get("T")
        assert message is not None and message.status == "pending"

    asyncio.run(scenario())


def test_validation_and_single_use(tmp_path: Path) -> None:
    queue = MailboxQueue(tmp_path / "validation.db")
    readiness = FakeReadiness()
    with pytest.raises(ValueError, match="at least one project"):
        ElasticScheduler(queue, [AgentSpec("A", [], lambda task: "ok")], readiness)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="positive"):
        ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], lambda task: "ok")],
            readiness,  # type: ignore[arg-type]
            db_workers=0,
        )

    async def scenario() -> None:
        scheduler, readiness = make_scheduler(queue, [])
        readiness.scheduler = scheduler
        assert await scheduler.run(timeout_s=1) == []
        with pytest.raises(RuntimeError, match="single-use"):
            await scheduler.run(timeout_s=1)

    asyncio.run(scenario())


def test_idle_rotation_prevents_empty_project_starvation(tmp_path: Path) -> None:
    from mansio_v1.readiness import ReadinessHub

    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "rotate.db", lease_ms=5000)
        queue.add(Task(id="T1", project_id="P1", title="work"))
        hub = ReadinessHub(
            tmp_path / "rotate.db", min_interval_s=0.005, max_interval_s=0.04
        )
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P0", "P1"], fn)],
            hub,
            db_workers=1,
            work_workers=1,
            idle_rotation_s=0.05,
        )
        results = await scheduler.run(timeout_s=2.0)
        assert [r.task_id for r in results] == ["T1"]
        assert _result_of(queue, "T1") == "ok"
        queue.close_thread()

    asyncio.run(scenario())


def test_idle_rotation_must_be_positive(tmp_path: Path) -> None:
    queue = MailboxQueue(tmp_path / "rotate_validation.db")
    with pytest.raises(ValueError, match="idle_rotation_s"):
        ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], lambda task: "ok")],
            FakeReadiness(),  # type: ignore[arg-type]
            idle_rotation_s=0,
        )



class InflightQueue(MailboxQueue):
    """Delay durable claims to exercise bounded shutdown."""

    def __init__(self, path: Path, *, lease_ms: int = 5000) -> None:
        super().__init__(path, lease_ms=lease_ms)
        self.active = 0
        self.peak = 0
        self.calls = 0
        self.inflight_lock = threading.Lock()
        self.claim_started = threading.Event()
        self.claim_release = threading.Event()

    def _enter(self) -> None:
        with self.inflight_lock:
            self.active += 1
            self.calls += 1
            self.peak = max(self.peak, self.active)

    def _exit(self) -> None:
        with self.inflight_lock:
            self.active -= 1

    def claim(self, agent_id: str, project_id: str | None = None):
        self._enter()
        try:
            self.claim_started.set()
            assert self.claim_release.wait(5)
            return super().claim(agent_id, project_id)
        finally:
            self._exit()

    def done(self, *args, **kwargs) -> None:
        self._enter()
        try:
            return super().done(*args, **kwargs)
        finally:
            self._exit()

    def release(self, *args, **kwargs) -> None:
        self._enter()
        try:
            return super().release(*args, **kwargs)
        finally:
            self._exit()


def test_max_inflight_defaults_and_validation(tmp_path: Path) -> None:
    queue = MailboxQueue(tmp_path / "inflight-validation.db")
    readiness = FakeReadiness()
    scheduler = ElasticScheduler(
        queue,
        [AgentSpec("A", ["P"], lambda task: "ok")],
        readiness,  # type: ignore[arg-type]
        db_workers=2,
    )
    assert scheduler.max_inflight == 128
    explicit = ElasticScheduler(
        queue,
        [AgentSpec("A", ["P"], lambda task: "ok")],
        readiness,  # type: ignore[arg-type]
        db_workers=2,
        max_inflight=128,
    )
    assert explicit.max_inflight == 128
    for value in (0, -1):
        with pytest.raises(ValueError, match="max_inflight"):
            ElasticScheduler(
                queue,
                [AgentSpec("A", ["P"], lambda task: "ok")],
                readiness,  # type: ignore[arg-type]
                max_inflight=value,
            )


def test_max_inflight_bounds_submitted_work_and_acks_once(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "inflight-success.db")
        total = 12
        for index in range(total):
            queue.add(Task(id=f"T{index}", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            await asyncio.sleep(0.001)
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec(f"A{index}", ["P"], fn) for index in range(total)],
            readiness,  # type: ignore[arg-type]
            db_workers=2,
            work_workers=2,
            max_inflight=3,
        )
        readiness.scheduler = scheduler
        original_db = scheduler.db
        active = 0
        peak = 0

        async def metered_db(fn, *args, **kwargs):
            nonlocal active, peak
            if getattr(fn, "__name__", "") not in {"claim", "done", "release"}:
                return await original_db(fn, *args, **kwargs)
            active += 1
            peak = max(peak, active)
            try:
                return await original_db(fn, *args, **kwargs)
            finally:
                active -= 1

        scheduler.db = metered_db  # type: ignore[method-assign]
        running = asyncio.create_task(scheduler.run(timeout_s=10))
        for _ in range(500):
            if len(scheduler.results) == total:
                break
            await asyncio.sleep(0.01)
        scheduler.request_stop()
        results = await running
        assert len(results) == total
        assert len({result.task_id for result in results}) == total
        assert peak == 3
        assert active == 0
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 3
        for index in range(total):
            row = queue._mbox().get(f"T{index}")
            assert row is not None
            assert (row.status, row.result, row.attempt) == ("acked", "ok", 1)
        queue.close_thread()

    asyncio.run(scenario())


def test_max_inflight_bounded_shutdown_releases_every_slot(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = InflightQueue(tmp_path / "inflight-stop.db")
        total = 12
        for index in range(total):
            queue.add(Task(id=f"T{index}", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler = ElasticScheduler(
            queue,
            [AgentSpec(f"A{index}", ["P"], lambda task: "ok") for index in range(total)],
            readiness,  # type: ignore[arg-type]
            db_workers=3,
            work_workers=3,
            max_inflight=3,
        )
        readiness.scheduler = scheduler
        running = asyncio.create_task(scheduler.run(timeout_s=10))
        assert await asyncio.to_thread(queue.claim_started.wait, 2)
        for _ in range(100):
            with queue.inflight_lock:
                if queue.calls >= 3:
                    break
            await asyncio.sleep(0.01)
        with queue.inflight_lock:
            assert queue.calls == 3
            assert queue.active == 3
            assert queue.peak == 3
        scheduler.request_stop()
        queue.claim_release.set()
        await running
        with queue.inflight_lock:
            assert queue.active == 0
            assert queue.peak <= 3
        assert scheduler.stats.released >= 1
        assert scheduler.stats.done == 0
        assert scheduler.results == []
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 3
        queue.close_thread()

    asyncio.run(scenario())


def test_max_inflight_released_after_empty_claim(tmp_path: Path) -> None:
    class EmptyQueue(MailboxQueue):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self.empty_seen = threading.Event()

        def claim(self, agent_id: str, project_id: str | None = None):
            task = super().claim(agent_id, project_id)
            if task is None:
                self.empty_seen.set()
            return task

    async def scenario() -> None:
        queue = EmptyQueue(tmp_path / "inflight-empty.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()

        async def fn(task: Task) -> str:
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
            max_inflight=1,
        )
        readiness.scheduler = scheduler
        running = asyncio.create_task(scheduler.run(timeout_s=5))
        assert await asyncio.to_thread(queue.empty_seen.wait, 2)
        scheduler.request_stop()
        results = await running
        assert len(results) == 1
        assert scheduler.stats.empty_claims >= 1
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 1
        queue.close_thread()

    asyncio.run(scenario())


def test_max_inflight_released_after_claim_exception(tmp_path: Path) -> None:
    class BrokenQueue:
        def claim(self, agent_id: str, project: str):
            raise RuntimeError("claim failed")

        def close_thread(self) -> None:
            pass

    async def scenario() -> None:
        scheduler, readiness = make_scheduler(
            BrokenQueue(),  # type: ignore[arg-type]
            [AgentSpec("A", ["P"], lambda task: "unused")],
            db_workers=1,
            work_workers=1,
        )
        scheduler.max_inflight = 1
        with pytest.raises(ElasticRunError, match="claim failed"):
            await scheduler.run(timeout_s=1)
        assert readiness.feedback == [("A", "P", False)]
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 1

    asyncio.run(scenario())


def test_max_inflight_released_after_execution_exception(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "inflight-execution-error.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            raise ValueError("execution failed")

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
            max_inflight=1,
        )
        readiness.scheduler = scheduler
        results = await scheduler.run(timeout_s=2)
        assert len(results) == 1
        assert results[0].outcome == "error:execution failed"
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 1
        queue.close_thread()

    asyncio.run(scenario())


def test_max_inflight_stop_after_acquire_before_claim_submission(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = MailboxQueue(tmp_path / "inflight-preclaim-stop.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], lambda task: "unused")],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
            max_inflight=1,
        )
        readiness.scheduler = scheduler
        original_db = scheduler.db
        submitting = asyncio.Event()
        proceed = asyncio.Event()

        async def gated_db(fn, *args, **kwargs):
            if getattr(fn, "__name__", "") == "claim":
                submitting.set()
                await proceed.wait()
            return await original_db(fn, *args, **kwargs)

        scheduler.db = gated_db  # type: ignore[method-assign]
        running = asyncio.create_task(scheduler.run(timeout_s=5))
        await submitting.wait()
        # The semaphore is held here, but the durable claim has not been submitted.
        assert scheduler._inflight_slots is not None
        assert scheduler._inflight_slots._value == 0
        scheduler.request_stop()
        proceed.set()
        assert await running == []
        assert scheduler.stats.released == 1
        assert scheduler.stats.done == 0
        assert scheduler._inflight_slots._value == 1
        queue.close_thread()

    asyncio.run(scenario())


class FlakyDoneQueue(MailboxQueue):
    def __init__(self, path: Path, failures: list[Exception]) -> None:
        super().__init__(path)
        self.failures = list(failures)
        self.done_calls = 0

    def done(self, *args, **kwargs) -> None:
        self.done_calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return super().done(*args, **kwargs)


class FlakyClaimQueue(MailboxQueue):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.claim_calls = 0
        self.fail_next = True

    def claim(self, agent_id: str, project_id: str | None = None):
        self.claim_calls += 1
        if self.fail_next:
            self.fail_next = False
            raise sqlite3.OperationalError("database is locked")
        return super().claim(agent_id, project_id)


def test_ack_lock_error_retries_then_commits_once(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = FlakyDoneQueue(
            tmp_path / "ack-retry.db",
            [sqlite3.OperationalError("database is locked")],
        )
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
        )
        readiness.scheduler = scheduler
        results = await scheduler.run(timeout_s=2)
        assert len(results) == 1
        assert queue.done_calls == 2
        assert scheduler.stats.lock_retries == 1
        assert scheduler.stats.done == 1
        assert scheduler.stats.errors == 0
        assert scheduler.errors == []
        row = queue._mbox().get("T")
        assert row is not None
        assert (row.status, row.result, row.attempt) == ("acked", "ok", 1)
        queue.close_thread()

    asyncio.run(scenario())


def test_ack_committed_then_lock_error_replays_without_duplicate(tmp_path: Path) -> None:
    class AmbiguousQueue(MailboxQueue):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self.done_calls = 0
            self.committed = False

        def done(self, *args, **kwargs) -> None:
            self.done_calls += 1
            super().done(*args, **kwargs)
            if not self.committed:
                self.committed = True
                raise sqlite3.OperationalError("database is locked")

    async def scenario() -> None:
        queue = AmbiguousQueue(tmp_path / "ack-ambiguous.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
        )
        readiness.scheduler = scheduler
        results = await scheduler.run(timeout_s=2)
        assert len(results) == 1
        assert queue.done_calls == 2
        assert scheduler.stats.lock_retries == 1
        assert scheduler.stats.done == 1
        assert scheduler.stats.errors == 0
        row = queue._mbox().get("T")
        assert row is not None
        assert (row.status, row.result, row.attempt, row.fence) == ("acked", "ok", 1, 1)
        queue.close_thread()

    asyncio.run(scenario())


def test_ack_stale_permission_error_is_not_retried(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = FlakyDoneQueue(
            tmp_path / "ack-stale.db", [PermissionError("stale fence")]
        )
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            return "stale"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
        )
        readiness.scheduler = scheduler
        assert await scheduler.run(timeout_s=2) == []
        assert queue.done_calls == 1
        assert scheduler.stats.stale_acks == 1
        assert scheduler.stats.lock_retries == 0
        assert scheduler.stats.done == 0
        assert scheduler.errors == []
        queue.close_thread()

    asyncio.run(scenario())


def test_ack_three_lock_errors_remain_fatal(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = FlakyDoneQueue(
            tmp_path / "ack-exhausted.db",
            [sqlite3.OperationalError("database is locked") for _ in range(3)],
        )
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
        )
        readiness.scheduler = scheduler
        with pytest.raises(ElasticRunError, match="database is locked"):
            await scheduler.run(timeout_s=2)
        assert queue.done_calls == 3
        assert scheduler.stats.lock_retries == 2
        assert scheduler.stats.done == 0
        assert scheduler.stats.errors == 1
        queue.close_thread()

    asyncio.run(scenario())


def test_claim_lock_error_is_nonfatal_then_next_claim_succeeds(tmp_path: Path) -> None:
    async def scenario() -> None:
        queue = FlakyClaimQueue(tmp_path / "claim-retry.db")
        queue.add(Task(id="T", project_id="P", title="work"))
        readiness = FakeReadiness()
        scheduler: ElasticScheduler

        async def fn(task: Task) -> str:
            scheduler.request_stop()
            return "ok"

        scheduler = ElasticScheduler(
            queue,
            [AgentSpec("A", ["P"], fn)],
            readiness,  # type: ignore[arg-type]
            db_workers=1,
        )
        readiness.scheduler = scheduler
        results = await scheduler.run(timeout_s=2)
        assert len(results) == 1
        assert queue.claim_calls >= 2
        assert scheduler.stats.lock_retries == 1
        assert scheduler.stats.empty_claims == 1
        assert scheduler.stats.errors == 0
        assert scheduler.errors == []
        row = queue._mbox().get("T")
        assert row is not None and row.status == "acked"
        queue.close_thread()

    asyncio.run(scenario())
