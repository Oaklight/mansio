import glob
import json

from research.real_agents import check as C
from research.real_agents import run as R
from research.v1_scale.stage_d import run_d


def test_shards_run_identities_in_few_processes(tmp_path, monkeypatch):
    pf = tmp_path / "p.json"
    pf.write_text(json.dumps({"mansio/gpt-6-luna": {"in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0, "source": "TEST-free",
                                                     "verified": True}}))
    monkeypatch.setattr(run_d.subprocess, "Popen", run_d.subprocess.Popen)  # restore after install() patches it
    R.main(["--group", "4", "--dry", "--out", str(tmp_path / "out"), "--price-file", str(pf), "--scratch", str(tmp_path),
            "--agents", "8", "--limit", "2", "--topology", "inter", "--m", "2", "--k", "3", "--wall-cap", "90",
            "--backoff-s", "0.01", "--poll-s", "0.05", "--oracle-limit-s", "1.0", "--dry-config", '{"latency":0.01}'])
    ev = [json.loads(ln) for f in glob.glob(str(tmp_path / "out" / "*.agent*.jsonl")) for ln in open(f)]
    starts = [e for e in ev if e["ev"] == "agent_start"]
    assert len({e["agent"] for e in starts}) == 8 and len({e["pid"] for e in starts}) == 2
    assert C.check(ev, 2) == []
