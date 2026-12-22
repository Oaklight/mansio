"""CLI for the minimal Mansio-backed background-swarm adapter."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import inspect
import json
import sys
import time
from pathlib import Path
from typing import Any

from .adapter import SwarmWorker, collect_reports, publish_task
from .handlers import SelfOrganizingHandler, StaticHandler

try:
    from mansio_v1.mailbox import Mailbox
except ModuleNotFoundError:  # pragma: no cover - package bootstrap normally prevents
    src = Path(__file__).resolve().parents[2] / "src"
    sys.path.insert(0, str(src))
    from mansio_v1.mailbox import Mailbox


def _load_handler(
    spec: str,
    *,
    agent_id: str,
    collector_id: str,
    peers: list[str],
    mode: str,
    options: dict[str, Any] | None = None,
) -> Any:
    if spec == "static":
        return StaticHandler()
    if spec in ("self-organizing", "self"):
        return SelfOrganizingHandler(peers)
    if spec in ("model", "open-ended-model"):
        from .model_handler import make_handler

        factory = make_handler
        extra = dict(options or {})
        extra.update(
            {
                "agent_id": agent_id,
                "collector_id": collector_id,
                "peers": peers,
                "mode": mode,
            }
        )
        return factory(**extra)
    if ":" not in spec:
        raise ValueError(
            "handler must be 'static', 'self-organizing', 'model', "
            "or 'path.py:factory'"
        )
    target, factory_name = spec.rsplit(":", 1)
    if target.endswith(".py") or Path(target).exists():
        path = Path(target).resolve()
        module_name = f"_swarm_handler_{abs(hash(str(path)))}"
        module_spec = importlib.util.spec_from_file_location(module_name, path)
        if module_spec is None or module_spec.loader is None:
            raise ValueError(f"cannot load handler module from {path}")
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
    else:
        module = importlib.import_module(target)
    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise ValueError(f"handler factory not callable: {spec}")
    base_kwargs = {
        "agent_id": agent_id,
        "collector_id": collector_id,
        "peers": peers,
        "mode": mode,
    }
    signature = inspect.signature(factory)
    accepts_var_kw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in signature.parameters.values()
    )
    if accepts_var_kw:
        base_kwargs.update(dict(options or {}))
    else:
        for key, value in (options or {}).items():
            if key in signature.parameters:
                base_kwargs[key] = value
    return factory(**base_kwargs)


def _parse_peers(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def cmd_publish(args: argparse.Namespace) -> int:
    dependencies = _parse_peers(args.dependencies)
    payload: dict[str, Any] = {}
    if args.payload:
        payload = json.loads(args.payload)
        if not isinstance(payload, dict):
            raise ValueError("--payload must be a JSON object")
    with Mailbox(args.db) as mailbox:
        message = publish_task(
            mailbox,
            task_id=args.task_id,
            recipient=args.recipient,
            objective=args.objective,
            sender=args.sender,
            parent_task_id=args.parent_task_id,
            dependencies=dependencies,
            payload=payload,
            depth=args.depth,
            mode=args.mode,
            kind=args.kind,
            events_path=args.events,
        )
    print(
        json.dumps(
            {
                "message_id": message.id,
                "recipient": message.recipient,
                "task_id": args.task_id,
                "status": message.status,
            },
            sort_keys=True,
        )
    )
    return 0


def cmd_run_agent(args: argparse.Namespace) -> int:
    peers = _parse_peers(args.peers)
    if not peers:
        peers = [args.agent_id]
    if args.agent_id not in peers:
        peers.append(args.agent_id)
    handler = _load_handler(
        args.handler,
        agent_id=args.agent_id,
        collector_id=args.collector,
        peers=peers,
        mode=args.mode,
        options={
            "board_id": args.board_id,
            "model": args.model,
            "claude_bin": args.claude_bin,
            "calls_dir": args.calls_dir or None,
            "max_turns": args.model_max_turns,
            "max_budget_usd": args.max_budget_usd,
            "call_timeout_s": args.call_timeout_s,
            "parse_retries": args.parse_retries,
        },
    )
    stop_file = Path(args.stop_file) if args.stop_file else None
    start = time.monotonic()
    processed = 0
    errors = 0
    idle_streak = 0
    exit_reason = "max_turns"
    with SwarmWorker(
        args.agent_id,
        args.db,
        args.cas_root,
        handler,
        collector_id=args.collector,
        team=peers,
        events_path=args.events,
        lease_ms=args.lease_ms,
        mode=args.mode,
        board_id=args.board_id,
    ) as worker:
        while True:
            if stop_file is not None and stop_file.exists():
                exit_reason = "stop_file"
                break
            if args.max_turns is not None and processed >= args.max_turns:
                exit_reason = "max_turns"
                break
            if args.deadline_seconds > 0 and time.monotonic() - start >= args.deadline_seconds:
                exit_reason = "deadline"
                break
            turn = worker.poll_once()
            if turn.status == "acked":
                processed += 1
                idle_streak = 0
            elif turn.status == "idle":
                idle_streak += 1
                if args.idle_exit_after and idle_streak >= args.idle_exit_after:
                    exit_reason = "idle"
                    break
                if args.poll_interval > 0:
                    time.sleep(args.poll_interval)
            elif turn.status == "stale_fence":
                idle_streak += 1
                if args.poll_interval > 0:
                    time.sleep(args.poll_interval)
            else:
                errors += 1
                if errors >= args.max_errors:
                    exit_reason = "errors"
                    break
                if args.poll_interval > 0:
                    time.sleep(args.poll_interval)
    print(
        json.dumps(
            {
                "agent_id": args.agent_id,
                "processed": processed,
                "errors": errors,
                "exit_reason": exit_reason,
                "pid": __import__("os").getpid(),
            },
            sort_keys=True,
        )
    )
    return 0 if errors == 0 else 1


def cmd_collect(args: argparse.Namespace) -> int:
    result = collect_reports(
        args.db,
        args.cas_root,
        collector_id=args.collector,
        caller=args.caller,
    )
    text = json.dumps(result, sort_keys=True, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("publish", help="publish one Mansio task/message")
    publish.add_argument("--db", required=True)
    publish.add_argument("--task-id", required=True)
    publish.add_argument("--recipient", required=True)
    publish.add_argument("--objective", required=True)
    publish.add_argument("--sender", default="controller")
    publish.add_argument("--parent-task-id")
    publish.add_argument("--dependencies", default="")
    publish.add_argument("--payload", default="")
    publish.add_argument("--depth", type=int, default=0)
    publish.add_argument("--mode", default="static")
    publish.add_argument("--kind", default="task", choices=["task", "message", "report"])
    publish.add_argument("--events")
    publish.set_defaults(func=cmd_publish)

    run = sub.add_parser("run-agent", help="run one agent polling loop as its own process")
    run.add_argument("--agent-id", required=True)
    run.add_argument("--db", required=True)
    run.add_argument("--cas-root", required=True)
    run.add_argument("--collector", default="collector")
    run.add_argument("--peers", default="")
    run.add_argument("--events")
    run.add_argument("--mode", default="static")
    run.add_argument("--handler", default="static")
    run.add_argument("--board-id", default=None)
    run.add_argument("--model", default="sonnet")
    run.add_argument("--claude-bin", default="claude")
    run.add_argument("--calls-dir", default="")
    run.add_argument("--model-max-turns", type=int, default=18)
    run.add_argument("--max-budget-usd", type=float, default=1.2)
    run.add_argument("--call-timeout-s", type=float, default=300.0)
    run.add_argument("--parse-retries", type=int, default=2)
    run.add_argument("--lease-ms", type=int, default=60_000)
    run.add_argument("--poll-interval", type=float, default=0.02)
    run.add_argument("--max-turns", type=int)
    run.add_argument("--idle-exit-after", type=int, default=0)
    run.add_argument("--max-errors", type=int, default=3)
    run.add_argument("--stop-file")
    run.add_argument("--deadline-seconds", type=float, default=0)
    run.set_defaults(func=cmd_run_agent)

    collect = sub.add_parser("collect", help="collect report messages and artifacts")
    collect.add_argument("--db", required=True)
    collect.add_argument("--cas-root", required=True)
    collect.add_argument("--collector", default="collector")
    collect.add_argument("--caller")
    collect.add_argument("--out")
    collect.set_defaults(func=cmd_collect)

    bounded = sub.add_parser(
        "run-bounded", help="run the bounded static and/or self-organizing experiment"
    )
    bounded.add_argument("--outdir", required=True)
    bounded.add_argument("--mode", choices=["static", "self-organizing", "both"], default="both")
    bounded.add_argument("--agents", type=int, default=3)
    bounded.add_argument("--timeout", type=float, default=60.0)
    bounded.add_argument("--lease-ms", type=int, default=10_000)
    bounded.set_defaults(func=_cmd_run_bounded)
    return parser


def _cmd_run_bounded(args: argparse.Namespace) -> int:
    from .experiment import run_bounded_experiment

    result = run_bounded_experiment(
        args.outdir,
        mode=args.mode,
        agents=args.agents,
        timeout=args.timeout,
        lease_ms=args.lease_ms,
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    ok = all(summary.get("ok") for summary in result.values())
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
