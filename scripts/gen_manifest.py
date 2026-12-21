"""Deterministic generator for 8x3 proof - writes results/manifest.json single-threaded."""

import hashlib
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mansio_v1.scheduler import Task  # noqa: E402
from research.flock_comparator import FlockQueue  # noqa: E402


def main() -> None:
    tmp = pathlib.Path(tempfile.mkdtemp())
    q = FlockQueue(tmp / "queue")
    for proj in ["P1", "P2", "P3"]:
        for i, stage in enumerate(["stage0", "stage1", "stage2"]):
            q.add(Task(id=f"{proj}-{stage}", project_id=proj, title=f"{proj} {stage}", payload={"stage": stage}, requires=[f"{proj}-stage{i - 1}"] if i > 0 else []))
    # deterministic round-robin single-threaded
    agents = ["A", "B", "C", "D", "E", "F", "G", "H"]
    agent_projects = {"A": ["P1", "P2"], "B": ["P1", "P3"], "C": ["P1"], "D": ["P1", "P3"], "E": ["P2"], "F": ["P2"], "G": ["P2", "P3"], "H": ["P3"]}
    results = []
    for _ in range(20):
        claimed = False
        for aid in agents:
            for proj in agent_projects[aid]:
                t = q.claim(aid, proj)
                if t:
                    results.append({"project_id": t.project_id, "task_id": t.id, "agent_id": aid, "outcome": f"done-{t.id}"})
                    q.done(aid, t.id, f"done-{t.id}")
                    claimed = True
                    break
            if claimed:
                break
        if not claimed:
            break
    events = open(tmp / "queue" / "events.log").read()
    parsed = [json.loads(line) for line in events.splitlines() if line.strip()]
    stable = sorted([{"op": e["op"], "id": e["id"], "project": e.get("project", ""), "agent": e.get("agent", "")} for e in parsed], key=lambda x: (x["op"], x["id"]))
    stable_json = json.dumps(stable, sort_keys=True)
    manifest = {
        "count": len(results),
        "events_stable_sha256": hashlib.sha256(stable_json.encode()).hexdigest(),
        "generator": "scripts/gen_manifest.py",
        "results": sorted(results, key=lambda x: x["task_id"]),
        "seed": 42,
        "stable_events": stable,
    }
    out = pathlib.Path("results/manifest.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(f"Wrote {out} count={len(results)} sha={manifest['events_stable_sha256']}")


if __name__ == "__main__":
    main()
