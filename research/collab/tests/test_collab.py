"""Local deterministic tests for the collaboration research harness.

No network or model calls are made. The mailbox module under test is the
repository's own ``src/mansio_v1/mailbox.py`` (the PR #594 source tree on
lambda10 is checked by the same blob in the run manifest).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

COLLAB_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(COLLAB_DIR))

import model_client as mc  # noqa: E402
import protocols as proto_mod  # noqa: E402
import workload as wl  # noqa: E402

MAILBOX_SRC = str(REPO_ROOT / "src")


def _response(content: str, usage: dict | None = None, status: int = 200, ok: bool = True) -> dict:
    parsed = None
    if ok:
        parsed = {
            "model": "inkling-2-small",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": content},
                }
            ],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    return {
        "ok": ok,
        "http_status": status,
        "latency_ms": 1.0,
        "error_type": None if ok else "HTTPStatus",
        "error": None if ok else f"status {status}",
        "parsed": parsed,
        "raw_head": "",
    }


class FakeGateway:
    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def chat_completion(self, payload: dict, *, timeout_s=None) -> dict:
        self.calls.append(payload)
        if not self.responses:
            return _response("0")
        return self.responses.pop(0)


def _limiter() -> mc.FairRateLimiter:
    return mc.FairRateLimiter(
        global_concurrency=4,
        per_model_concurrency=2,
        min_start_interval_s=0.0,
        max_requests_per_minute=0,
        max_tokens_per_minute=0,
    )


def test_jobs_are_deterministic_dependent_chains():
    jobs_a = wl.build_jobs(4, 20261219)
    jobs_b = wl.build_jobs(4, 20261219)
    assert jobs_a == jobs_b
    assert len(jobs_a) == 4
    for job in jobs_a:
        payload = wl.initial_payload(job)
        assert payload["stage"] == 0
        # stage 0 input is the base value in the prompt; stage outputs chain.
        assert str(job["base"]) in payload["prompt"]
        expected = job["expected_stages"]
        next1 = wl.next_payload(payload, expected[0])
        assert next1 is not None and next1["stage"] == 1
        assert f"n = {expected[0]}" in next1["prompt"]
        next2 = wl.next_payload(next1, expected[1])
        assert next2 is not None and next2["stage"] == 2
        assert f"n = {expected[1]}" in next2["prompt"]
        assert wl.next_payload(next2, expected[2]) is None
        assert wl.parse_int_answer(expected[2]) is not None


def test_parse_int_answer_is_strict_after_wrapping_cleanup():
    assert wl.parse_int_answer(" 42 ") == 42
    assert wl.parse_int_answer("`-17`") == -17
    assert wl.parse_int_answer('"83".') == 83
    assert wl.parse_int_answer("```text\n9\n```") == 9
    assert wl.parse_int_answer("42 because") is None
    assert wl.parse_int_answer("") is None
    assert wl.parse_int_answer(None) is None


def test_protocols_single_flight_and_dependency_chain(tmp_path):
    job = wl.build_jobs(1, 7)[0]
    for protocol_name in ("mansio_v1", "sqlite_polling"):
        db = tmp_path / f"{protocol_name}.db"
        parent = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=5000, agent_id="parent", init_schema=True
        )
        workers = [
            proto_mod.make_protocol(
                protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=5000, agent_id=f"a{i}", init_schema=False
            )
            for i in range(3)
        ]
        try:
            parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
            item = workers[0].claim("a0")
            assert item is not None and item.stage == 0 and item.attempt == 1
            # Another worker sees no available work while the claim is live.
            assert workers[1].claim("a1") is None
            result0 = job["expected_stages"][0]
            workers[0].complete(item, "a0", result0, wl.next_payload(item.payload, result0))
            item1 = workers[1].claim("a1")
            assert item1 is not None and item1.stage == 1
            assert wl.input_from_prompt(item1.payload["prompt"]) == int(result0)
            result1 = job["expected_stages"][1]
            workers[1].complete(item1, "a1", result1, wl.next_payload(item1.payload, result1))
            item2 = workers[2].claim("a2")
            assert item2 is not None and item2.stage == 2
            assert wl.input_from_prompt(item2.payload["prompt"]) == int(result1)
            result2 = job["expected_stages"][2]
            workers[2].complete(item2, "a2", result2, None)
            finals = parent.final_results()
            assert finals == {job["job_id"]: result2}
            # Terminal message cannot be claimed again.
            assert workers[0].claim("a0") is None
        finally:
            for w in workers:
                w.close()
            parent.close()


def test_protocols_stale_completion_rejected_and_naive_ablation(tmp_path):
    job = wl.build_jobs(1, 8)[0]
    for protocol_name in ("mansio_v1", "sqlite_polling"):
        db = tmp_path / f"stale-{protocol_name}.db"
        parent = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="parent", init_schema=True
        )
        a = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="A", init_schema=False
        )
        b = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="B", init_schema=False
        )
        try:
            parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
            item_a = a.claim("A")
            assert item_a is not None
            time.sleep(0.25)
            item_b = b.claim("B")
            assert item_b is not None, protocol_name
            assert item_b.message_id == item_a.message_id
            assert item_b.attempt == 2 and item_b.fence > item_a.fence
            next_payload = wl.next_payload(item_a.payload, job["expected_stages"][0])
            try:
                a.complete(item_a, "A", job["expected_stages"][0], next_payload)
                raise AssertionError("old completion should have been rejected")
            except proto_mod.StaleCompletion:
                pass
            b.complete(item_b, "B", job["expected_stages"][0], next_payload)
            next_item = parent.claim("C")
            assert next_item is not None and next_item.stage == 1
        finally:
            for p in (a, b, parent):
                p.close()
    # Naive ablation has no lease recovery: B cannot take over and A's late
    # completion is accepted without a lease/fence check.
    db = tmp_path / "stale-naive.db"
    parent = proto_mod.make_protocol(
        "sqlite_polling_naive", db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="parent", init_schema=True
    )
    a = proto_mod.make_protocol(
        "sqlite_polling_naive", db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="A", init_schema=False
    )
    b = proto_mod.make_protocol(
        "sqlite_polling_naive", db, mailbox_src=MAILBOX_SRC, lease_ms=120, agent_id="B", init_schema=False
    )
    try:
        parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
        item_a = a.claim("A")
        time.sleep(0.25)
        assert b.claim("B") is None
        a.complete(item_a, "A", job["expected_stages"][0], wl.next_payload(item_a.payload, job["expected_stages"][0]))
        next_item = parent.claim("C")
        assert next_item is not None and next_item.stage == 1
    finally:
        for p in (a, b, parent):
            p.close()


def test_model_caller_retries_521_and_synthetic_injection():
    fake = FakeGateway([_response("", status=521, ok=False), _response("17")])
    caller = mc.ModelCaller(
        client=fake,
        limiter=_limiter(),
        max_attempts=3,
        retry_backoff_s=0.0,
        inject_521_calls=frozenset(),
    )
    res = caller.generate(model="inkling-2-small", prompt="x", seed=1)
    assert res["ok"] and res["content"] == "17"
    assert res["retries"] == 1
    assert len(res["attempts"]) == 2
    assert res["attempts"][0]["http_status"] == 521
    assert res["attempts"][1]["http_status"] == 200
    assert res["usage"]["total_tokens"] == 15
    assert caller.observed_http_521 == 1

    fake2 = FakeGateway([_response("23")])
    caller2 = mc.ModelCaller(
        client=fake2,
        limiter=_limiter(),
        max_attempts=2,
        retry_backoff_s=0.0,
        inject_521_calls=frozenset({0}),
    )
    res2 = caller2.generate(model="inkling-2-small", prompt="x", seed=1)
    assert res2["ok"] and res2["content"] == "23"
    assert res2["retries"] == 1
    assert caller2.synthetic_521_attempts == 1
    assert res2["attempts"][0]["synthetic_fault"] is True
    assert len(fake2.calls) == 1  # only the retry reached the gateway


def test_model_caller_does_not_retry_4xx():
    fake = FakeGateway([_response("", status=401, ok=False)])
    caller = mc.ModelCaller(
        client=fake, limiter=_limiter(), max_attempts=3, retry_backoff_s=0.0
    )
    res = caller.generate(model="inkling-2-small", prompt="x", seed=1)
    assert not res["ok"]
    assert len(fake.calls) == 1
    assert caller.retries == 0


def test_metrics_helpers():
    assert wl.gini([2, 2, 2]) == 0.0
    assert wl.gini([0, 0, 0]) == 0.0
    assert wl.gini([10, 0, 0]) > 0.0
    stats = wl.ms_stats([1.0, 2.0, 3.0, 4.0])
    assert stats["count"] == 4 and stats["p50"] == 2.0 and stats["p95"] == 4.0
    assert wl.ms_stats([]) == {"count": 0}


class PromptSolvingGateway:
    """Fake gateway that solves the deterministic stage prompt without network."""

    _PATTERNS = [
        (
            "final",
            __import__("re").compile(
                r"Compute \(\(n \* (\d+) \+ (\d+)\) mod (\d+)\) \+ (\d+), where n = ([+-]?\d+)\."
            ),
        ),
        (
            "mod",
            __import__("re").compile(
                r"Compute \(n \* (\d+) \+ (\d+)\) mod (\d+), where n = ([+-]?\d+)\."
            ),
        ),
        (
            "stage0",
            __import__("re").compile(
                r"Compute \(n \* (\d+) \+ (\d+)\) mod (\d+), where n = ([+-]?\d+)\."
            ),
        ),
    ]

    def __init__(self) -> None:
        self.calls = 0
        self._lock = threading.Lock()

    def chat_completion(self, payload: dict, *, timeout_s=None) -> dict:
        with self._lock:
            self.calls += 1
        prompt = payload["messages"][0]["content"]
        text = prompt.split(". Reply")[0]
        import re

        match = re.fullmatch(
            r"Compute \(\(n \* (\d+) \+ (\d+)\) mod (\d+)\) \+ (\d+), where n = ([+-]?\d+)",
            text,
        )
        if match:
            a, b, m, add, n = (int(x) for x in match.groups())
            value = ((n * a + b) % m) + add
        else:
            match = re.fullmatch(
                r"Compute \(n \* (\d+) \+ (\d+)\) mod (\d+), where n = ([+-]?\d+)", text
            )
            assert match, text
            a, b, m, n = (int(x) for x in match.groups())
            value = (n * a + b) % m
        return _response(str(value))


def test_inprocess_trial_completes_dependent_jobs_for_both_protocols(tmp_path):
    import argparse

    args = argparse.Namespace(
        suite="core",
        mailbox_src=MAILBOX_SRC,
        lease_ms=10000,
        poll_sleep_ms=2.0,
        max_tokens=32,
        temperature=0.0,
        reasoning_effort="low",
        call_timeout_s=5.0,
        max_model_attempts=2,
        retry_backoff_s=0.0,
        global_concurrency=4,
        per_model_concurrency=2,
        min_start_interval_s=0.0,
        max_rpm=0,
        max_tpm=0,
        trial_timeout_s=15.0,
        trial_max_calls=50,
        trial_max_tokens=20000,
        suite_budget_s=60.0,
    )
    import collab_harness as ch

    for protocol in ("mansio_v1", "sqlite_polling"):
        trial_dir = tmp_path / f"trial-{protocol}"
        trial_dir.mkdir()
        trial = ch.InProcessTrial(
            args=args,
            client=PromptSolvingGateway(),
            seed=20261219,
            protocol_name=protocol,
            agent_count=3,
            jobs_count=3,
            stage_models=["inkling-2-small"] * 3,
            model_config_name="homogeneous_inkling",
            trial_id=f"local-{protocol}",
            trial_dir=trial_dir,
        )
        result = trial.run()
        assert result["status"] == "complete", result
        metrics = result["metrics"]
        assert metrics["completed_jobs"] == 3
        assert metrics["oracle_success"] == 3
        assert metrics["oracle_success_rate"] == 1.0
        assert metrics["duplicate_stage_completions"] == 0
        assert metrics["logical_calls"] == 9
        assert metrics["tokens_total"]["total_tokens"] == 9 * 15
        assert metrics["tokens_per_oracle_success"] == 45.0
        assert metrics["cost_usd"] is None
        assert sum(metrics["fairness"]["completions_per_agent"].values()) == 9
        for job in result["jobs_detail"]:
            assert job["completed"] and job["all_dependencies_consistent"]


def test_model_caller_retries_truncated_or_empty_content():
    truncated = _response("")
    truncated["parsed"]["choices"][0]["finish_reason"] = "length"
    fake = FakeGateway([truncated, _response("31")])
    caller = mc.ModelCaller(client=fake, limiter=_limiter(), max_attempts=2, retry_backoff_s=0.0)
    res = caller.generate(model="muse-spark-open", prompt="x", seed=1)
    assert res["ok"] and res["content"] == "31"
    assert res["retries"] == 1
    assert res["attempts"][0]["error_type"] == "TruncatedResponse"
    assert res["attempts"][0]["http_status"] == 200
    # Spent tokens from the truncated attempt are still counted.
    assert res["usage"]["total_tokens"] == 30

    empty = _response("")
    fake2 = FakeGateway([empty, _response("5")])
    caller2 = mc.ModelCaller(client=fake2, limiter=_limiter(), max_attempts=2, retry_backoff_s=0.0)
    res2 = caller2.generate(model="inkling-2-small", prompt="x", seed=1)
    assert res2["ok"] and res2["retries"] == 1
    assert res2["attempts"][0]["error_type"] == "EmptyContent"


def test_model_caller_honors_retry_after_and_records_sleep():
    throttled = {
        "ok": False,
        "http_status": 429,
        "latency_ms": 1.0,
        "error_type": "HTTPStatus",
        "error": '{"error":{"message":"Concurrent requests above 32. Retry in 0.01 seconds."}}',
        "parsed": None,
        "raw_head": "",
    }
    fake = FakeGateway([throttled, _response("7")])
    caller = mc.ModelCaller(
        client=fake,
        limiter=_limiter(),
        max_attempts=2,
        retry_backoff_s=0.0,
        max_retry_after_s=1.0,
    )
    res = caller.generate(model="inkling-2-small", prompt="x", seed=1)
    assert res["ok"] and res["content"] == "7"
    assert res["retries"] == 1
    assert res["attempts"][0]["http_status"] == 429
    assert 0.005 <= res["attempts"][0]["retry_sleep_s"] <= 0.02
    import collab_harness as ch

    trimmed = ch.trim_attempt({"attempt": 1, "retry_sleep_s": 0.25, "ok": False})
    assert trimmed["retry_sleep_s"] == 0.25


def test_stale_completion_with_differing_payload_has_no_side_effect(tmp_path):
    job = wl.build_jobs(1, 11)[0]
    expected = job["expected_stages"][0]
    wrong = str(int(expected) + 1)
    for protocol_name in ("mansio_v1", "sqlite_polling"):
        db = tmp_path / f"stale-side-{protocol_name}.db"
        parent = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=100, agent_id="parent", init_schema=True
        )
        a = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=100, agent_id="A", init_schema=False
        )
        b = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=100, agent_id="B", init_schema=False
        )
        c = proto_mod.make_protocol(
            protocol_name, db, mailbox_src=MAILBOX_SRC, lease_ms=100, agent_id="C", init_schema=False
        )
        try:
            parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
            item_a = a.claim("A")
            time.sleep(0.22)
            item_b = b.claim("B")
            assert item_b is not None
            try:
                a.complete(item_a, "A", wrong, wl.next_payload(item_a.payload, wrong))
                raise AssertionError("stale completion should be rejected")
            except proto_mod.StaleCompletion:
                pass
            # The rejected stale attempt must not enqueue the next stage.
            assert c.claim("C") is None
            b.complete(item_b, "B", expected, wl.next_payload(item_b.payload, expected))
            next_item = c.claim("C")
            assert next_item is not None and next_item.stage == 1
            assert wl.input_from_prompt(next_item.payload["prompt"]) == int(expected)
        finally:
            for p in (a, b, c, parent):
                p.close()


def test_timeout_records_in_flight_call_and_joins_threads(tmp_path):
    import argparse
    import collab_harness as ch

    class SlowGateway:
        def __init__(self):
            self.calls = 0

        def chat_completion(self, payload, *, timeout_s=None):
            self.calls += 1
            time.sleep(0.25)
            return _response("1")

    args = argparse.Namespace(
        suite="core",
        mailbox_src=MAILBOX_SRC,
        lease_ms=10000,
        poll_sleep_ms=2.0,
        max_tokens=32,
        temperature=0.0,
        reasoning_effort="low",
        call_timeout_s=0.5,
        max_model_attempts=3,
        retry_backoff_s=0.0,
        max_retry_after_s=1.0,
        global_concurrency=4,
        per_model_concurrency=2,
        min_start_interval_s=0.0,
        max_rpm=0,
        max_tpm=0,
        trial_timeout_s=0.15,
        trial_max_calls=20,
        trial_max_tokens=20000,
        suite_budget_s=30.0,
    )
    trial_dir = tmp_path / "timeout-trial"
    trial_dir.mkdir()
    trial = ch.InProcessTrial(
        args=args,
        client=SlowGateway(),
        seed=20261219,
        protocol_name="mansio_v1",
        agent_count=1,
        jobs_count=1,
        stage_models=["inkling-2-small"] * 3,
        model_config_name="homogeneous_inkling",
        trial_id="timeout-local",
        trial_dir=trial_dir,
    )
    result = trial.run()
    metrics = result["metrics"]
    assert result["status"] == "timeout"
    assert metrics["threads_alive_after_join"] == 0
    assert metrics["in_flight_calls_at_timeout"] == 1
    assert metrics["logical_calls"] == 1
    assert metrics["oracle_success"] == 0
    agents = {a["agent_id"]: a for a in result["agents"]}
    assert agents["agent-0"]["claims"] == 1
    assert agents["agent-0"]["model_calls"] == 1
    assert sum(metrics["fairness"]["completions_per_agent"].values()) == 0
    # The timed-out trial's call is accounted even though it finished after
    # the timeout deadline.
    metric_tokens = metrics["tokens_total"]["total_tokens"]
    assert metric_tokens == 15


def test_truncated_retry_records_sleep_and_cancels_during_backoff():
    truncated = _response("")
    truncated["parsed"]["choices"][0]["finish_reason"] = "length"
    fake = FakeGateway([truncated, _response("9")])
    caller = mc.ModelCaller(client=fake, limiter=_limiter(), max_attempts=2, retry_backoff_s=0.0)
    res = caller.generate(model="muse-spark-open", prompt="x", seed=1)
    assert res["ok"] and res["attempts"][0]["retry_sleep_s"] == 0.0

    cancel = threading.Event()

    class CancelDuringCall(FakeGateway):
        def chat_completion(self, payload, *, timeout_s=None):
            cancel.set()
            return super().chat_completion(payload, timeout_s=timeout_s)

    slow = CancelDuringCall([truncated, _response("9")])
    caller2 = mc.ModelCaller(
        client=slow,
        limiter=_limiter(),
        max_attempts=3,
        retry_backoff_s=5.0,
        cancel_event=cancel,
    )
    started = time.monotonic()
    res2 = caller2.generate(model="muse-spark-open", prompt="x", seed=1)
    assert time.monotonic() - started < 1.0
    assert not res2["ok"]
    assert len(res2["attempts"]) == 1
    assert res2["attempts"][0]["error_type"] == "TruncatedResponse"
