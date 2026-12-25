"""Driver: Stage D `run_d` unchanged, except that agent processes are replaced by shards of G identities each.
  python -m research.real_agents.run --group 16 <run_d args...>
`--group G` is consumed here; all other args go to run_d. With --kill, the selected identity's whole shard is the
fault domain and every claim it held is recorded for lease recovery. The Stage D result is raw evidence; the separate
real_agents postcheck report and this process's exit status are the gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
from pathlib import Path

from research.real_agents import check as trajectory_check
from research.v1_scale.stage_d import run_d

_AGENT_RE = re.compile(r"agent(\d+)\.cfg\.json$")
_ERROR_DIR = "MANSIO_REAL_AGENTS_ERROR_DIR"
_ERROR_PREFIX = "MANSIO_REAL_AGENTS_ERROR_PREFIX"
_CALL_BUDGET = "MANSIO_REAL_AGENTS_CALL_BUDGET"
_CALL_CAP = "MANSIO_REAL_AGENTS_CALL_CAP"


class _Shard:
    def __init__(self, leader, fault_domain=(), shard=None):
        self.leader, self.pid = leader, leader.pid
        self.fault_domain, self.shard = tuple(fault_domain), shard
        self.terminate_called = False
        self.kill_called = False

    @property
    def returncode(self):
        return self.leader.returncode

    def poll(self):
        return self.leader.poll()

    def wait(self, timeout=None):
        return self.leader.wait(timeout=timeout)

    def terminate(self):
        self.terminate_called = True
        self.leader.terminate()

    def kill(self):
        self.leader.kill()

    def send_signal(self, sig):
        if sig != signal.SIGKILL:
            raise SystemExit("shards support only the intentional SIGKILL fault arm")
        self.kill_called = True
        self.leader.send_signal(sig)


class _Member:
    """Handle for a non-leader identity: its fate is its shard's."""

    def __init__(self, leader):
        self.leader, self.pid = leader, leader.pid

    @property
    def fault_domain(self):
        return self.leader.fault_domain

    @property
    def shard(self):
        return self.leader.shard

    @property
    def returncode(self):
        return self.leader.returncode

    def poll(self):
        return self.leader.poll()

    def wait(self, timeout=None):
        return self.leader.wait(timeout=timeout)

    def terminate(self):
        pass  # the leader is terminated by reap()

    def kill(self):
        pass

    def send_signal(self, sig):
        self.leader.send_signal(sig)


def install(group: int, n_agents: int, error_dir: Path, error_prefix: str,
            call_cap: int | None = None):
    leaders: dict[int, _Shard] = {}
    previous = run_d.subprocess.Popen

    def popen(cmd, *a, **kw):
        if not (isinstance(cmd, list) and "research.v1_scale.stage_d.agent_d" in cmd):
            return previous(cmd, *a, **kw)
        cfg = cmd[-1]
        i = int(_AGENT_RE.search(cfg).group(1))
        g = i // group
        if g not in leaders:
            lo, hi = g * group, min(n_agents, (g + 1) * group)
            paths = [_AGENT_RE.sub(f"agent{j}.cfg.json", cfg) for j in range(lo, hi)]
            kw = dict(kw)
            child_env = dict(os.environ if kw.get("env") is None else kw["env"])
            child_env.update({_ERROR_DIR: str(error_dir), _ERROR_PREFIX: error_prefix})
            if call_cap is not None:
                child_env[_CALL_BUDGET] = str(error_dir / f"{error_prefix}.call_budget.json")
                child_env[_CALL_CAP] = str(call_cap)
            kw["env"] = child_env
            if "stdout" in kw:
                kw["stdout"] = open(re.sub(r"agent\d+\.cfg\.json$", f"shard{g}.out", cfg), "w")
            process = previous([sys.executable, "-m", "research.real_agents.shard", *paths], *a, **kw)
            domain = tuple(f"a{j}" for j in range(lo, hi))
            leaders[g] = _Shard(process, domain, g)
            return leaders[g]
        return _Member(leaders[g])

    run_d.subprocess.Popen = popen  # run_d imports `subprocess`; patched for this process only
    return leaders, previous


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def _parser() -> argparse.ArgumentParser:
    ap = run_d.parser()
    ap.add_argument("--group", type=_positive_int, default=16)
    ap.add_argument("--est-call-s", type=float, default=30.0, help="worst-case model call seconds, for the lease guard")
    ap.add_argument("--max-calls", type=_positive_int, default=None,
                    help="scientific total model-call cap; required for live runs")
    return ap


def _validate_scientific_args(a: argparse.Namespace) -> None:
    """Live runs use native unpriced mode with scientific, not commercial, launch gates."""
    if a.dry:
        return
    for name in ("max_in_tokens", "max_out_tokens", "max_tokens", "max_turns", "wall_cap", "est_call_s"):
        if getattr(a, name) <= 0:
            raise SystemExit(f"--{name.replace('_', '-')} must be positive")
    if a.poll_s <= 0 or a.backoff_s <= 0:
        raise SystemExit("live real_agents requires positive --poll-s and --backoff-s for provider backoff")
    if a.price_file or a.estimated_rates or a.preload_usd:
        raise SystemExit("live real_agents requires native unpriced mode: omit --price-file, --estimated-rates and --preload-usd")
    if a.cap != 0:
        raise SystemExit("live real_agents unpriced mode requires --cap 0; USD caps are not scientific gates")
    if a.models != "mansio/nemochonk-flash":
        raise SystemExit("live real_agents is pinned to mansio/nemochonk-flash only; no fallback")
    if not 1 <= a.limit <= 2:
        raise SystemExit("live real_agents needs --limit 1 or 2")
    if a.max_calls is None:
        raise SystemExit("live real_agents requires --max-calls")
    if not a.ledger:
        raise SystemExit("live real_agents requires --ledger so raw scientific metrics survive scratch cleanup")



def _read_jsonl(path: Path, events: list[dict], problems: list[str]) -> None:
    """Read exactly one owned log; callers must not also include it through a broader glob."""
    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        problems.append(f"{path}: unreadable: {exc}")
        return
    for lineno, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
        except ValueError as exc:
            problems.append(f"{path}:{lineno}: malformed JSON: {exc}")
            continue
        if not isinstance(event, dict) or not isinstance(event.get("ev"), str):
            problems.append(f"{path}:{lineno}: event is not an object with a string ev field")
            continue
        events.append(event)


def _model_call_problems(agent_events: dict[str, list[dict]]) -> list[str]:
    """Require a call inside the same agent log and current claim attempt as each productive verdict."""
    problems = []
    for agent, events in agent_events.items():
        open_task, called = None, False
        for event in events:
            ev, task = event.get("ev"), event.get("task")
            if event.get("agent") != agent:
                continue
            if ev == "claim":
                open_task, called = task, False
            elif ev == "call" and task == open_task:
                called = True
            elif ev in ("ack", "release") and task == open_task:
                open_task, called = None, False
            elif (ev == "verdict" and event.get("kind") in ("impl", "adapter")
                  and event.get("verdict") != "blocked" and (task != open_task or not called)):
                problems.append(f"{task}: {event['kind']} verdict by {agent} without its model call")
    return problems


def _postcheck(result: dict, out: Path, label: str, agents: int, limit: int,
               leaders: dict[int, _Shard], *, unpriced: bool = False,
               token_caps: tuple[int, int] | None = None, call_cap: int | None = None) -> dict:
    events, problems, agent_events = [], [], {}
    _read_jsonl(out / f"{label}.controller.jsonl", events, problems)
    for i in range(agents):
        current = []
        _read_jsonl(out / f"{label}.agent{i}.jsonl", current, problems)
        agent_events[f"a{i}"] = current
        events.extend(current)
        sidecar = out / f"{label}.agent{i}.error.jsonl"
        if sidecar.exists():
            _read_jsonl(sidecar, events, problems)
    try:
        problems.extend(trajectory_check.check(events, limit, require_model_calls=False))
    except (KeyError, TypeError, ValueError) as exc:
        problems.append(f"trajectory checker could not parse events: {type(exc).__name__}: {exc}")

    def require(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    require(result.get("end_reason") == "all_done", f"end_reason is {result.get('end_reason')!r}, not 'all_done'")
    require(result.get("empty_acks") == 0, f"empty_acks is {result.get('empty_acks')!r}")
    units = result.get("units")
    require(isinstance(units, dict) and units.get("open") == 0, f"open units: {units!r}")
    require(isinstance(units, dict) and units.get("verified", 0) > 0,
            f"no oracle-verified productive units: {units!r}")
    metrics = result.get("metrics")
    require(isinstance(metrics, dict), "metrics are missing")
    if isinstance(metrics, dict):
        require(metrics.get("duplicate_acks") == 0, f"duplicate_acks is {metrics.get('duplicate_acks')!r}")
        require(metrics.get("lost_tasks") == 0, f"lost_tasks is {metrics.get('lost_tasks')!r}")
        require(metrics.get("isolation_violations") == 0,
                f"isolation_violations is {metrics.get('isolation_violations')!r}")
        require(metrics.get("calls", 0) > 0, "no model calls recorded for productive work")
        if call_cap is not None:
            require(metrics.get("calls", 0) <= call_cap,
                    f"model calls {metrics.get('calls')} exceed scientific cap {call_cap}")
    if unpriced:
        require(result.get("usd_basis") == "unpriced_scientific", "unpriced metadata basis is missing")
        require("price_file_sha256" not in result and "price_file" not in result,
                "unpriced evidence contains price-file metadata")
        ledger = result.get("ledger")
        require(isinstance(ledger, dict) and ledger.get("unpriced") is True
                and ledger.get("usd_budget_enforced") is False
                and ledger.get("usd_basis") == "unpriced_scientific",
                "unpriced ledger metadata is missing")
        if isinstance(ledger, dict):
            if token_caps is not None:
                require(tuple(ledger.get("token_caps", ())) == token_caps,
                        f"ledger token caps {ledger.get('token_caps')} != {token_caps}")
            by_model = ledger.get("by_model", {})
            calls = [e for e in events if e.get("ev") == "call"]
            ledger_path = Path(result["ledger_path"]) if result.get("ledger_path") else None
            if ledger_path is not None:
                try:
                    rows = [json.loads(line) for line in ledger_path.read_text().splitlines() if line.strip()]
                except (OSError, ValueError) as exc:
                    problems.append(f"raw scientific ledger is unreadable: {type(exc).__name__}")
                    rows = []
                settles = [r for r in rows if r.get("k") == "settle"]
                reserves = [r for r in rows if r.get("k") == "reserve"]
                require(len(settles) == len(reserves) == len(calls),
                        "raw ledger reserve/settle rows do not match call events")
                require(all(r.get("unpriced") is True for r in rows),
                        "raw scientific ledger contains a priced row")
                require(all(isinstance(r.get("lat_ms"), (int, float)) and r.get("lat_ms") >= 0
                            for r in settles), "raw ledger latency metrics are incomplete")
            for model in {e.get("model") for e in calls}:
                expected = [e for e in calls if e.get("model") == model]
                actual = by_model.get(model, {})
                require(actual.get("calls") == len(expected), f"{model}: ledger call count is incomplete")
                require(actual.get("in") == sum(e.get("n_in") or 0 for e in expected),
                        f"{model}: ledger input tokens are incomplete")
                require(actual.get("out") == sum(e.get("n_out") or 0 for e in expected),
                        f"{model}: ledger output tokens are incomplete")
                require(actual.get("non200") == sum(e.get("status") != 200 for e in expected),
                        f"{model}: ledger status metrics are incomplete")
            if call_cap is not None:
                budget_path = out / f"{label}.call_budget.json"
                try:
                    budget = json.loads(budget_path.read_text())
                except (OSError, ValueError) as exc:
                    problems.append(f"scientific call budget is unreadable: {type(exc).__name__}")
                else:
                    reserves = [r for r in rows if r.get("k") == "reserve"] if ledger_path is not None else []
                    require(budget.get("cap") == call_cap
                            and ((ledger_path is not None and budget.get("calls") == len(reserves))
                                 or (ledger_path is None and budget.get("calls") == metrics.get("calls"))),
                            f"call budget {budget} does not match ledger reserves/cap {call_cap}")
            require(isinstance(metrics, dict) and metrics.get("tokens") == sum(
                (e.get("n_in") or 0) + (e.get("n_out") or 0) for e in events
                if e.get("ev") == "call" and e.get("status") == 200),
                "scientific token metrics do not match call events")
    problems.extend(_model_call_problems(agent_events))
    require(result.get("children_left_running") == 0, "child processes left running")
    require(result.get("children_needing_sigkill") == 0, "child processes needed SIGKILL during shutdown")
    require(result.get("key_leak_files") == [], f"key_leak_files is {result.get('key_leak_files')!r}")
    faults = result.get("faults")
    require(isinstance(faults, list), "faults are missing")
    controller_faults = [e for e in events if e.get("ev") == "fault"]
    if isinstance(faults, list):
        keys = lambda f, agent: (f.get(agent), f.get("task"), f.get("attempt"), f.get("fence"), f.get("shard"))
        recorded = sorted(keys(f, "killed") for f in faults if isinstance(f, dict))
        emitted = sorted(keys(e, "agent") for e in controller_faults)
        require(recorded == emitted, f"result/controller fault mismatch: {recorded!r} != {emitted!r}")
    known_fault_agents = {a for leader in leaders.values() for a in leader.fault_domain}
    require(all(e.get("agent") in known_fault_agents for e in controller_faults),
            "fault recorded for an identity outside the shard map")
    started = {e.get("agent") for e in events if e.get("ev") == "agent_start"}
    expected = {f"a{i}" for i in range(agents)}
    require(started == expected, f"agent_start set {sorted(started)!r} != expected {sorted(expected)!r}")

    returncodes = {}
    for group, leader in leaders.items():
        rc = leader.poll()
        returncodes[str(group)] = rc
        require(rc is not None, f"shard {group} has no exit status")
        if rc is not None:
            expected = (rc == 0 or (rc == -signal.SIGTERM and leader.terminate_called)
                        or (rc == -signal.SIGKILL and leader.kill_called))
            require(expected, f"shard {group} exited unexpectedly with status {rc}")
        domain = set(leader.fault_domain)
        group_faults = [e for e in controller_faults if e.get("agent") in domain]
        require(bool(group_faults) == leader.kill_called,
                f"shard {group} intentional-kill marker does not match its fault records")
        require(all(e.get("shard") == leader.shard for e in group_faults),
                f"shard {group} fault record has the wrong shard identity")
    claimed = {e.get("agent") for e in events if e.get("ev") == "claim"}
    acknowledged = {(e.get("agent"), e.get("task")) for e in events if e.get("ev") == "ack" and e.get("ok")}
    productive = {e.get("agent") for e in events if e.get("ev") == "verdict"
                  and e.get("verdict") == "verified" and not e.get("dup")
                  and (e.get("agent"), e.get("task")) in acknowledged}
    report = {"label": label, "passed": not problems, "problems": problems,
              "shard_returncodes": returncodes, "event_count": len(events),
              "active_identities": len(claimed), "productive_identities": len(productive),
              "call_cap": call_cap, "token_caps": token_caps,
              "usd_basis": result.get("usd_basis"),
              "scientific_metrics": ({"calls": metrics.get("calls"), "tokens": metrics.get("tokens"),
                                      "wall_s": result.get("wall_s"),
                                      "tokens_in_committed": result.get("ledger", {}).get("tokens_in_committed"),
                                      "tokens_out_reasoning_committed": result.get("ledger", {}).get(
                                          "tokens_out_reasoning_committed")} if unpriced else None),
              "evidence_scope": ("harness mechanics only; scripted dry output is not model-quality evidence"
                                 if result.get("dry") else "live request-limited smoke; not capacity evidence")}
    path = out / f"{label}.real_agents.postcheck.json"
    with path.open("x") as f:
        json.dump(report, f, indent=1)
        f.write("\n")
    return report


def main(argv: list[str]) -> None:
    a = _parser().parse_args(argv)
    if a.agents < 1:
        raise SystemExit("shard mode needs --agents >= 1")
    if a.limit < 1:
        raise SystemExit("shard mode needs --limit >= 1 (the limiter is the only in-flight bound)")
    _validate_scientific_args(a)
    if a.dry and a.dry_config:
        try:
            dry_config = json.loads(a.dry_config)
        except ValueError as exc:
            raise SystemExit(f"--dry-config must be a JSON object: {exc}") from exc
        if not isinstance(dry_config, dict):
            raise SystemExit("--dry-config must be a JSON object; null/scalars/arrays can select unsafe modes")
    # A claim's lease keeps running while its identity waits (FIFO) for a limiter slot before every turn. Without renewal
    # the lease must outlast the worst-case task: turns x ceil(N/L) x call time.
    need_ms = int(a.max_turns * -(-a.agents // a.limit) * a.est_call_s * 1000)
    if a.lease_ms < need_ms:
        print(f"[real_agents] raising --lease-ms {a.lease_ms} -> {need_ms} (turns x ceil(N/L) x est_call_s)", file=sys.stderr)
        a.lease_ms = need_ms
    if not a.dry and not a.cores:
        a.cores = "36-47"  # same live defaults as run_d.main
    if not a.dry and a.nice == 0:
        a.nice = 19
    out = Path(a.out)
    label = a.label or f"{a.topology}-k{a.agents}"
    out.mkdir(parents=True, exist_ok=True)
    if not a.dry and Path(a.ledger).exists():
        raise SystemExit("live real_agents requires a fresh --ledger path; refusing to mix scientific evidence")
    if any(p.name.startswith(f"{label}.") for p in out.iterdir()):
        raise SystemExit("artifacts exist for this label; use a fresh label to preserve evidence")
    leaders, previous = install(a.group, a.agents, out, label, call_cap=a.max_calls)
    try:
        r = run_d.run(a)
    finally:
        run_d.subprocess.Popen = previous
    if not a.price_file:
        r["ledger_path"] = a.ledger or ""
    report = _postcheck(r, out, label, a.agents, a.limit, leaders,
                        unpriced=not bool(a.price_file),
                        token_caps=(a.max_in_tokens, a.max_out_tokens) if not a.price_file else None,
                        call_cap=a.max_calls)
    print(json.dumps({k: r[k] for k in ("label", "end_reason", "wall_s", "acked", "verified_results", "units",
                                        "empty_acks", "children_left_running", "request_limited", "queue_backend",
                                        "key_leak_files")}))
    print(json.dumps({"real_agents_postcheck": report}))
    if r.get("key_leak_files"):  # fail closed, as run_d.main does
        raise SystemExit(4)
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
