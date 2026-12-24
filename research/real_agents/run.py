"""Driver: Stage D `run_d` unchanged, except that agent processes are replaced by shards of G identities each.
  python -m research.real_agents.run --group 16 <run_d args...>
`--group G` is consumed here; all other args go to run_d. Not supported with shards: --kill (needs one pid per agent)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from research.v1_scale.stage_d import run_d

_REAL_POPEN = subprocess.Popen
_AGENT_RE = re.compile(r"agent(\d+)\.cfg\.json$")


class _Member:
    """Handle for a non-leader identity: its fate is its shard's."""

    def __init__(self, leader):
        self.leader, self.pid = leader, leader.pid
        self.returncode = None

    def poll(self):
        return self.leader.poll()

    def wait(self, timeout=None):
        return self.leader.wait(timeout=timeout)

    def terminate(self):
        pass  # the leader is terminated by reap()

    def kill(self):
        pass

    def send_signal(self, sig):
        raise SystemExit("--kill is not supported with shards")


def install(group: int, n_agents: int):
    leaders: dict[int, subprocess.Popen] = {}

    def popen(cmd, *a, **kw):
        if not (isinstance(cmd, list) and "research.v1_scale.stage_d.agent_d" in cmd):
            return _REAL_POPEN(cmd, *a, **kw)
        cfg = cmd[-1]
        i = int(_AGENT_RE.search(cfg).group(1))
        g = i // group
        if g not in leaders:
            lo, hi = g * group, min(n_agents, (g + 1) * group)
            paths = [_AGENT_RE.sub(f"agent{j}.cfg.json", cfg) for j in range(lo, hi)]
            kw = dict(kw)
            if "stdout" in kw:
                kw["stdout"] = open(re.sub(r"agent\d+\.cfg\.json$", f"shard{g}.out", cfg), "w")
            leaders[g] = _REAL_POPEN([sys.executable, "-m", "research.real_agents.shard", *paths], *a, **kw)
            return leaders[g]
        return _Member(leaders[g])

    run_d.subprocess.Popen = popen  # run_d imports `subprocess`; patched for this process only


def main(argv: list[str]) -> None:
    group = 16
    if "--group" in argv:
        k = argv.index("--group")
        group = int(argv[k + 1])
        argv = argv[:k] + argv[k + 2:]
    if "--kill" in argv:
        raise SystemExit("--kill is not supported with shards")
    ap = run_d.parser()
    ap.add_argument("--est-call-s", type=float, default=30.0, help="worst-case model call seconds, for the lease guard")
    a = ap.parse_args(argv)
    if a.limit < 1:
        raise SystemExit("shard mode needs --limit >= 1 (the limiter is the only in-flight bound)")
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
    install(group, a.agents)
    r = run_d.run(a)
    errs = [json.loads(ln) for f in Path(a.out).glob("*.agent*.jsonl") for ln in open(f) if '"identity_error"' in ln]
    if errs:
        print(json.dumps({"identity_errors": [(e["agent"], e["error"][-200:]) for e in errs]}))
    print(json.dumps({k: r[k] for k in ("label", "end_reason", "wall_s", "acked", "verified_results", "units",
                                        "empty_acks", "children_left_running", "request_limited", "queue_backend",
                                        "key_leak_files")}))
    if r.get("key_leak_files"):  # fail closed, as run_d.main does
        raise SystemExit(4)
    if errs:
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
