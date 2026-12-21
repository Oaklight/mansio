#!/usr/bin/env python3
"""Real two-agent Mansio v1 E2E over the SQLite WAL mailbox.

Flow: user -> alice (solve 6*7) -> bob (verify artifact) -> alice (final
confirmation) -> user, with artifact references carried in typed envelopes and
verified through LocalCas at every hop.

The only model call is Rosetta ``inkling-2-small`` through the documented TLS
tunnel (``127.0.0.1:18443`` with SNI ``rosetta.service.oaklight.top``).
Results are printed as one JSON object; the API key is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

from mansio_v1.artifacts import LocalCas  # noqa: E402
from mansio_v1.envelope import Envelope  # noqa: E402
from mansio_v1.mailbox import Mailbox  # noqa: E402
from mansio_v1.rosetta import (  # noqa: E402
    DEFAULT_CONNECT_TO,
    DEFAULT_MODEL,
    DEFAULT_ROSETTA_HOST,
    RosettaChatAdapter,
    parse_connect_to,
)
from mansio_v1.runtime import ArtifactPayload, TurnRequest, TurnResult  # noqa: E402
from mansio_v1.worker import AgentWorker  # noqa: E402


def run_two_agent_e2e(
    *,
    workdir: Path,
    model: str = DEFAULT_MODEL,
    host: str = DEFAULT_ROSETTA_HOST,
    connect_to: str | None = None,
    max_tokens: int = 512,
    timeout: float = 90.0,
    lease_ms: int = 180_000,
) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    db = workdir / "mansio.db"
    cas = LocalCas(workdir / "cas", db_path=db)
    box = Mailbox(db)
    t0 = time.time()

    def alice_prompt(request: TurnRequest) -> str:
        if request.artifact_content is not None:
            body = request.artifact_content.decode("utf-8", errors="replace")
            return (
                "Confirm the verifier artifact below. Reply with OK only if "
                f'its JSON has "pass": true, otherwise FAIL.\nArtifact: {body}'
            )
        return f"Task: {request.text}\nReply with only the integer answer."

    def bob_prompt(request: TurnRequest) -> str:
        body = (
            request.artifact_content.decode("utf-8", errors="replace")
            if request.artifact_content is not None
            else ""
        )
        return (
            "You are a verifier. Check whether the JSON artifact answer is the "
            f'correct result for "6*7". Reply with PASS or FAIL only.\n'
            f"Artifact: {body}"
        )

    def alice_response(request: TurnRequest, content: str) -> TurnResult:
        if request.artifact_content is not None:
            ok = content.upper().startswith("OK")
            return TurnResult(
                text=content,
                artifact=ArtifactPayload(
                    request.artifact_content, "application/json"
                ),
                reply_to="user" if ok else None,
            )
        payload = json.dumps(
            {"answer": content.strip(), "producer": "alice"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return TurnResult(
            text=content.strip(),
            artifact=ArtifactPayload(payload, "application/json"),
            reply_to="bob",
        )

    def bob_response(request: TurnRequest, content: str) -> TurnResult:
        verdict = content.strip()
        payload = json.dumps(
            {
                "verdict": verdict,
                "pass": verdict.upper().startswith("PASS"),
                "reviewed_digest": (
                    request.artifact.digest if request.artifact is not None else None
                ),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return TurnResult(
            text=verdict,
            artifact=ArtifactPayload(payload, "application/json"),
            reply_to="alice",
        )

    alice_adapter = RosettaChatAdapter(
        name="alice-rosetta",
        model=model,
        host=host,
        connect_to=connect_to,
        max_tokens=max_tokens,
        timeout=timeout,
        prompt_builder=alice_prompt,
        response_builder=alice_response,
    )
    # Run a live probe before enabling the verified safe point; the static
    # adapter construction alone never claims verified capabilities.
    probe_caps = alice_adapter.probe()
    probe_meta = alice_adapter.last_response_metadata
    bob_adapter = RosettaChatAdapter(
        name="bob-rosetta",
        model=model,
        host=host,
        connect_to=connect_to,
        max_tokens=max_tokens,
        timeout=timeout,
        prompt_builder=bob_prompt,
        response_builder=bob_response,
        capabilities=replace(probe_caps, runtime="bob-rosetta"),
    )
    turns = []
    artifacts = []
    with (
        AgentWorker(
            "alice", box, alice_adapter, db_path=db, cas=cas, lease_ms=lease_ms
        ) as alice,
        AgentWorker(
            "bob", box, bob_adapter, db_path=db, cas=cas, lease_ms=lease_ms
        ) as bob,
    ):
        box.enqueue(
            "alice",
            Envelope(text="Compute 6*7.").to_body(),
            sender="user",
            message_id="task-1",
        )
        deadline = time.time() + timeout * 3
        while time.time() < deadline:
            progressed = False
            for name, worker, adapter in (
                ("alice", alice, alice_adapter),
                ("bob", bob, bob_adapter),
            ):
                result = worker.poll_once()
                if result.status == "acked":
                    meta = adapter.last_response_metadata or {}
                    turns.append(
                        {
                            "agent": name,
                            "message_id": result.message_id,
                            "fence": result.fence,
                            "reused_effect": result.reused_effect,
                            "reply_to": result.reply_to,
                            "reply_message_id": result.reply_message_id,
                            "response_model": meta.get("model"),
                            "finish_reason": meta.get("finish_reason"),
                            "usage": meta.get("usage"),
                        }
                    )
                    progressed = True
                elif result.status not in ("idle",):
                    raise RuntimeError(
                        f"{name} returned {result.status}: {result.detail}"
                    )
            if not box.list_messages(recipient="alice", status="pending") and not (
                box.list_messages(recipient="bob", status="pending")
            ):
                if box.list_messages(recipient="user", status="pending"):
                    break
            if not progressed and box.list_messages(recipient="user", status="pending"):
                break
            if not progressed:
                time.sleep(0.05)

        messages = box.list_messages()
        message_view = [
            {
                "id": m.id,
                "recipient": m.recipient,
                "sender": m.sender,
                "status": m.status,
                "revision": m.revision,
                "attempt": m.attempt,
                "fence": m.fence,
            }
            for m in messages
        ]
        final = [
            m
            for m in box.list_messages(recipient="user", status="pending")
            if m.sender == "alice"
        ]
        final_env = Envelope.from_body(final[-1].body) if final else None
        final_artifact = None
        if final_env is not None and final_env.artifact is not None:
            content = cas.resolve(final_env.artifact, "user")
            final_artifact = {
                "digest": final_env.artifact.digest,
                "size": len(content),
                "content": json.loads(content.decode("utf-8")),
                "uri": final_env.artifact.uri,
            }
        for m in messages:
            env = None
            try:
                env = Envelope.from_body(m.body)
            except Exception:
                pass
            if env is not None and env.artifact is not None and m.status == "acked":
                artifacts.append(
                    {
                        "message_id": m.id,
                        "sender": m.sender,
                        "recipient": m.recipient,
                        "digest": env.artifact.digest,
                        "size": env.artifact.size,
                        "producer": env.artifact.producer,
                    }
                )

    def _usage_ok(meta: dict | None) -> bool:
        if not isinstance(meta, dict):
            return False
        usage = meta.get("usage")
        if not isinstance(usage, dict):
            return False
        total = usage.get("total_tokens")
        return isinstance(total, int) and total > 0

    probe_view = {
        "ok": probe_meta is not None,
        "response_model": probe_meta.get("model") if probe_meta else None,
        "finish_reason": probe_meta.get("finish_reason") if probe_meta else None,
        "usage": probe_meta.get("usage") if probe_meta else None,
        "http_status": probe_meta.get("http_status") if probe_meta else None,
    }
    ok = bool(
        final_env is not None
        and final_env.text.upper().startswith("OK")
        and final_env.hop == 3
        and final_env.revises is not None
        and final_artifact is not None
        and final_artifact["content"].get("pass") is True
        and len(turns) == 3
        and all(m["status"] in ("acked", "pending") for m in message_view)
        and len([m for m in message_view if m["status"] == "acked"]) == 3
        and probe_view["response_model"] == model
        and _usage_ok(probe_view)
        and all(
            t["response_model"] == model and _usage_ok(t)
            for t in turns
        )
    )
    return {
        "ok": ok,
        "model": model,
        "host": host,
        "probe": probe_view,
        "api_key_recorded": False,
        "connect_to": (
            parse_connect_to(connect_to)
            if connect_to
            else parse_connect_to(
                os.environ.get("MANSIO_ROSETTA_CONNECT_TO", DEFAULT_CONNECT_TO)
            )
        ),
        "db": str(db),
        "elapsed_s": round(time.time() - t0, 3),
        "turns": turns,
        "messages": message_view,
        "artifacts": artifacts,
        "gateway_errors": [],
        "final": {
            "text": final_env.text if final_env else None,
            "hop": final_env.hop if final_env else None,
            "revises": final_env.revises if final_env else None,
            "artifact": final_artifact,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--host", default=DEFAULT_ROSETTA_HOST)
    parser.add_argument("--connect-to", default=None)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()
    workdir = (
        Path(args.workdir)
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="mansio-v1-e2e-", dir="/tmp"))
    )
    try:
        result = run_two_agent_e2e(
            workdir=workdir,
            model=args.model,
            host=args.host,
            connect_to=args.connect_to,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
