"""Default-off, exhaustive CPU attribution for N3 measurements.

The profiler uses nested *owned regions*. Each region assigns its own residual
CPU to its declared component after subtracting child regions; it never assigns
an unexplained process residual to ``idle``. Thread regions use
``time.thread_time_ns()`` and never span an ``await``. Process regions are for
quiescent harness lifecycle boundaries and use process rusage. Async callback
steps are wrapped individually, so one task cannot be charged for another.

``idle_wall_ns`` is a separate wall-clock diagnostic, not CPU. The default
disabled path only checks a Boolean and has no timing or monkeypatch effects.
"""

from __future__ import annotations

import asyncio
import builtins
import contextvars
import functools
import resource
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

COMPONENTS = ("idle", "readiness", "dispatch", "txn", "dependency", "recovery")
LIFECYCLE_PARTS = ("startup_import", "dump_serialization", "parent_monitor")
T = TypeVar("T")


class AttributionError(RuntimeError):
    """CPU regions are unbalanced or reconciliation failed."""


def _process_cpu_ns() -> int:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return int((usage.ru_utime + usage.ru_stime) * 1_000_000_000)


def process_cpu_ns() -> int:
    return _process_cpu_ns()


# Cumulative interpreter/import CPU at the earliest profiling module entry.
MODULE_ENTRY_CPU_NS = _process_cpu_ns()


@dataclass
class _Frame:
    component: str
    lifecycle: str | None
    process: bool
    started_ns: int
    children_ns: int = 0
    active: bool = True
    thread_id: int = 0


_stack: contextvars.ContextVar[tuple[_Frame, ...]] = contextvars.ContextVar(
    "mansio_n3_region_stack", default=()
)
_state_lock = threading.RLock()
_process_lock = threading.RLock()
_enabled_flag = False
_counters: dict[str, int] = {name: 0 for name in COMPONENTS}
_lifecycle: dict[str, int] = {}
_idle_wall_ns = 0
_process_started_ns: int | None = None
_originals: dict[str, Any] = {}


def _put(mapping: dict[str, int], key: str, value: int) -> None:
    mapping[key] = mapping.get(key, 0) + value


def is_enabled() -> bool:
    return _enabled_flag


def current_component(default: str = "dispatch") -> str:
    stack = _stack.get()
    return stack[-1].component if stack else default


def current_lifecycle() -> str | None:
    stack = _stack.get()
    return stack[-1].lifecycle if stack else None


def _active_parent(stack: tuple[_Frame, ...], thread_id: int) -> _Frame | None:
    for frame in reversed(stack):
        if frame.active and (frame.process or frame.thread_id == thread_id):
            return frame
    return None


@contextmanager
def region(
    component: str,
    lifecycle: str | None = None,
    *,
    process: bool = False,
    started_ns: int | None = None,
) -> Iterator[None]:
    """Own a synchronous CPU region; never hold this across an ``await``.

    Nested regions subtract all descendant CPU from their parent. The parent's
    own residual goes to its declared component, making the region tree
    exhaustive instead of relying on a fabricated process residual.
    ``process=True`` is intended for outer harness lifecycle boundaries and is
    serialized with other process regions.
    """
    if component not in COMPONENTS:
        raise ValueError(f"unknown CPU component: {component}")
    if not _enabled_flag:
        yield
        return
    if process:
        _process_lock.acquire()
    previous = _stack.get()
    thread_id = threading.get_ident()
    parent = _active_parent(previous, thread_id)
    lifecycle = lifecycle or (parent.lifecycle if parent else None)
    if process and started_ns is not None:
        started = int(started_ns)
    else:
        started = _process_cpu_ns() if process else time.thread_time_ns()
    frame = _Frame(component, lifecycle, process, started, thread_id=thread_id)
    _stack.set(previous + (frame,))
    try:
        yield
    finally:
        _stack.set(previous)
        if frame.active:
            ended = _process_cpu_ns() if process else time.thread_time_ns()
            elapsed = ended - started
            frame.active = False
            with _state_lock:
                own = elapsed - frame.children_ns
                if own < 0:
                    raise AttributionError(
                        f"negative CPU residual in {component}: {own}ns; "
                        "regions overlap or escape their parent"
                    )
                _put(_counters, component, own)
                if lifecycle is not None:
                    _put(_lifecycle, lifecycle, own)
                active_parent = _active_parent(previous, thread_id)
                if active_parent is not None:
                    active_parent.children_ns += elapsed
            # Charge the profiler's own bookkeeping CPU to this region so it
            # does not appear as an unattributed process residual.
            cleanup_end = _process_cpu_ns() if process else time.thread_time_ns()
            overhead = max(0, cleanup_end - ended)
            if overhead:
                with _state_lock:
                    _put(_counters, component, overhead)
                    if lifecycle is not None:
                        _put(_lifecycle, lifecycle, overhead)
                    active_parent = _active_parent(previous, thread_id)
                    if active_parent is not None:
                        active_parent.children_ns += overhead
        if process:
            _process_lock.release()


@contextmanager
def wall_region(component: str) -> Iterator[None]:
    """Measure wall time without calling it CPU; safe across ``await`` when
    used as ``async with wall_region(...)`` (the context manager itself is
    synchronous and performs no timing call in user code).
    """
    if component not in COMPONENTS:
        raise ValueError(f"unknown wall component: {component}")
    global _idle_wall_ns
    if not _enabled_flag:
        yield
        return
    started = time.monotonic_ns()
    try:
        yield
    finally:
        elapsed = time.monotonic_ns() - started
        with _state_lock:
            _idle_wall_ns += elapsed


def instrument(component: str, *, inherit: bool = True) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorate a synchronous function with an owned CPU region.

    With ``inherit=True`` (default), an outer region supplies the component;
    this lets ReadinessHub scans keep mailbox lookups in ``readiness``. Use
    ``inherit=False`` for public operations whose N3 definition is fixed.
    """
    def decorate(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapped(*args: Any, **kwargs: Any) -> T:
            if not _enabled_flag:
                return fn(*args, **kwargs)
            selected = current_component(component) if inherit else component
            with region(selected):
                return fn(*args, **kwargs)
        return wrapped
    return decorate


def wrap_thread_target(target: Callable[..., T]) -> Callable[..., T]:
    """Capture the creator's region stack for a new thread target.

    Thread bootstrap outside the wrapper remains owned by the outer lifecycle
    region, while all target execution and nested regions join the same tree.
    """
    captured = _stack.get()
    @functools.wraps(target)
    def wrapped(*args: Any, **kwargs: Any) -> T:
        previous = _stack.get()
        _stack.set(captured)
        try:
            return target(*args, **kwargs)
        finally:
            _stack.set(previous)
    return wrapped


def context_initializer() -> Callable[[], None]:
    """Return a ThreadPoolExecutor initializer capturing the creator stack."""
    captured = _stack.get()
    def initialize() -> None:
        _stack.set(captured)
    return initialize


def _install_asyncio() -> None:
    # Handle objects use __slots__, so wrap the callback rather than tagging
    # the Handle; callback CPU is charged to the scheduler context active when
    # the callback was scheduled.
    loop_type = asyncio.BaseEventLoop
    _originals["call_soon"] = loop_type.call_soon
    _originals["call_later"] = loop_type.call_later
    _originals["call_at"] = loop_type.call_at

    def wrap_callback(callback: Callable[..., Any]) -> Callable[..., Any]:
        component = current_component()
        lifecycle = current_lifecycle()

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            with region(component, lifecycle):
                return callback(*args, **kwargs)

        return wrapped

    def call_soon(self: asyncio.BaseEventLoop, callback: Callable[..., Any], *args: Any, context: Any = None) -> asyncio.events.Handle:
        return _originals["call_soon"](self, wrap_callback(callback), *args, context=context)

    def call_later(self: asyncio.BaseEventLoop, delay: float, callback: Callable[..., Any], *args: Any, context: Any = None) -> asyncio.events.Handle:
        return _originals["call_later"](self, delay, wrap_callback(callback), *args, context=context)

    def call_at(self: asyncio.BaseEventLoop, when: float, callback: Callable[..., Any], *args: Any, context: Any = None) -> asyncio.events.Handle:
        return _originals["call_at"](self, when, wrap_callback(callback), *args, context=context)

    loop_type.call_soon = call_soon  # type: ignore[method-assign]
    loop_type.call_later = call_later  # type: ignore[method-assign]
    loop_type.call_at = call_at  # type: ignore[method-assign]


def _install_import_hook() -> None:
    _originals["import"] = builtins.__import__
    def measured_import(name: str, *args: Any, **kwargs: Any) -> Any:
        with region("dispatch", "startup_import"):
            return _originals["import"](name, *args, **kwargs)
    builtins.__import__ = measured_import


def enable() -> None:
    """Enable attribution and async/import wrappers; idempotent."""
    global _enabled_flag
    with _state_lock:
        if _enabled_flag:
            return
        _install_asyncio()
        _install_import_hook()
        _enabled_flag = True


def disable() -> None:
    """Restore all monkeypatches; counters remain available in snapshot()."""
    global _enabled_flag
    with _state_lock:
        if not _enabled_flag:
            return
        _enabled_flag = False
        loop_type = asyncio.BaseEventLoop
        loop_type.call_soon = _originals["call_soon"]
        loop_type.call_later = _originals["call_later"]
        loop_type.call_at = _originals["call_at"]
        builtins.__import__ = _originals["import"]
        _originals.clear()


def reset(*, include_startup: bool = False) -> None:
    """Reset counters and set the process reconciliation baseline.

    ``include_startup=True`` assigns cumulative CPU before this module's first
    import to dispatch/startup_import, as required by the lifecycle protocol.
    Call from the earliest harness entry with no active region in this thread.
    """
    global _process_started_ns, _idle_wall_ns
    if _stack.get():
        raise AttributionError("reset requires no active region in the calling thread")
    with _state_lock:
        for name in COMPONENTS:
            _counters[name] = 0
        _lifecycle.clear()
        _idle_wall_ns = 0
        _process_started_ns = 0 if include_startup else _process_cpu_ns()
        if include_startup:
            _put(_counters, "dispatch", MODULE_ENTRY_CPU_NS)
            _put(_lifecycle, "startup_import", MODULE_ENTRY_CPU_NS)


def attribute_cpu(component: str, cpu_ns: int, lifecycle: str | None = None) -> None:
    """Explicitly attribute already-measured CPU (e.g. startup before reset)."""
    if not _enabled_flag:
        return
    if component not in COMPONENTS:
        raise ValueError(f"unknown CPU component: {component}")
    if lifecycle is not None and lifecycle not in {"startup_import", "dump_serialization", "parent_monitor"}:
        raise ValueError(f"unknown lifecycle part: {lifecycle}")
    if cpu_ns < 0:
        raise ValueError("CPU attribution must be nonnegative")
    with _state_lock:
        _put(_counters, component, int(cpu_ns))
        if lifecycle is not None:
            _put(_lifecycle, lifecycle, int(cpu_ns))


def finish_process_region(ended_ns: int | None = None) -> bool:
    """Close the active process region at an explicit rusage point.

    The final harness dump calls this with the child's rusage CPU so the root
    region's own residual absorbs all unmeasured lifecycle/dump preparation
    CPU measured by the same rusage sample used for Core's resources metric.
    """
    stack = _stack.get()
    index = next(
        (i for i in range(len(stack) - 1, -1, -1) if stack[i].process and stack[i].active),
        None,
    )
    if index is None:
        return False
    frame = stack[index]
    before = stack[:index]
    ended = _process_cpu_ns() if ended_ns is None else int(ended_ns)
    elapsed = max(0, ended - frame.started_ns)
    frame.active = False
    _stack.set(before)
    with _state_lock:
        own = max(0, elapsed - frame.children_ns)
        _put(_counters, frame.component, own)
        if frame.lifecycle is not None:
            _put(_lifecycle, frame.lifecycle, own)
    return True


def snapshot(process_ended_ns: int | None = None) -> dict[str, Any]:
    """Return raw counters and an unmodified reconciliation residual.

    Nonzero residual is evidence of uncovered work, not permission to relabel
    it. Harness export must fail closed instead of forcing residual to zero.
    """
    with _state_lock:
        ended = _process_cpu_ns() if process_ended_ns is None else int(process_ended_ns)
        started = _process_started_ns if _process_started_ns is not None else ended
        components = dict(_counters)
        total = sum(components.values())
        measured = max(0, ended - started)
        return {
            "cpu_ns_per_component": components,
            "total_cpu_ns": total,
            "process_cpu_ns": measured,
            "residual_cpu_ns": measured - total,
            "lifecycle_cpu_ns": dict(_lifecycle),
            "idle_wall_ns": _idle_wall_ns,
            "process_started_ns": started,
            "process_ended_ns": ended,
            "enabled": _enabled_flag,
        }


def reconciliation_error_ns() -> int:
    """Return absolute unassigned CPU; zero is required for N3 export."""
    return abs(int(snapshot()["residual_cpu_ns"]))


__all__ = [
    "COMPONENTS",
    "LIFECYCLE_PARTS",
    "MODULE_ENTRY_CPU_NS",
    "AttributionError",
    "attribute_cpu",
    "context_initializer",
    "current_component",
    "current_lifecycle",
    "disable",
    "enable",
    "finish_process_region",
    "instrument",
    "is_enabled",
    "process_cpu_ns",
    "reconciliation_error_ns",
    "region",
    "reset",
    "snapshot",
    "wall_region",
    "wrap_thread_target",
]
