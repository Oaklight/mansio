"""Deterministic generator for 8x3 proof - writes results/manifest.json."""

import hashlib
import json
import pathlib
import tempfile

from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, FlockQueue, Task


def main() -> None:
    tmp = pathlib.Path(tempfile.mkdtemp())
    q = FlockQueue(tmp / "queue")
    for proj in ["P1", "P2", "P3"]:
        for i, stage in enumerate(["stage0", "stage1", "stage2"]):
            q.add(Task(id=f"{proj}-{stage}", project_id=proj, title=f"{proj} {stage}", payload={"stage": stage}, requires=[f"{proj}-stage{i - 1}"] if i > 0 else []))
    specs = [
        AgentSpec("A", ["P1", "P2"], lambda t: f"done-{t.id}"),
        AgentSpec("B", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("C", ["P1"], lambda t: f"done-{t.id}"),
        AgentSpec("D", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("E", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("F", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("G", ["P2", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("H", ["P3"], lambda t: f"done-{t.id}"),
    ]
    res = BipartiteScheduler(q, specs).run(timeout_s=3)
    events = open(tmp / "queue" / "events.log").read()
    # stable: sort events by op+id, strip timestamps for determinism
    parsed = [json.loads(line) for line in events.splitlines() if line.strip()]
    stable = [{"op": e["op"], "id": e["id"], "project": e.get("project", ""), "agent": e.get("agent", "")} for e in parsed]
    stable_json = json.dumps(stable, sort_keys=True)
    manifest = {
        "generator": "scripts/gen_manifest.py",
        "count": len(res),
        "events_stable_sha256": hashlib.sha256(stable_json.encode()).hexdigest(),
        "results": [{"project_id": r.project_id, "task_id": r.task_id, "agent_id": r.agent_id, "outcome": r.outcome} for r in sorted(res, key=lambda x: x.task_id)],
        "stable_events": stable,
    }
    out = pathlib.Path("results/manifest.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    print(f"Wrote {out} count={len(res)} sha={manifest['events_stable_sha256']}")


if __name__ == "__main__":
    main()
