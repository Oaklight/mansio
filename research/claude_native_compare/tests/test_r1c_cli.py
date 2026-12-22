from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _run(tmp: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = {"PYTHONPATH": f"{ROOT / 'src'}:{ROOT}", "PATH": "/usr/bin:/bin", "HOME": str(tmp)}
    base = [
        sys.executable,
        "-m",
        "research.claude_native_compare.iteration3.mansio_r1c_cli",
        "--db",
        str(tmp / "m.db"),
        "--events",
        str(tmp / "ev.jsonl"),
        "--claims-dir",
        str(tmp / "claims"),
    ]
    return subprocess.run(base + args, capture_output=True, text=True, env=env, check=False)


def test_r1c_cli_claim_send_inbox_release_reclaim_ack(tmp_path: Path) -> None:
    assert _run(tmp_path, ["init"]).returncode == 0
    claimed = _run(tmp_path, ["next", "--agent", "sender", "--task", "R1C_handoff_probe"])
    assert claimed.returncode == 0 and '"claimed"' in claimed.stdout
    handoff = tmp_path / "handoff.txt"
    handoff.write_text("R1C_handoff_probe digest d nonce n sender sender", encoding="utf-8")
    sent = _run(tmp_path, ["send", "--agent", "sender", "--task", "R1C_handoff_probe", "--to", "receiver", "--content-file", str(handoff)])
    assert sent.returncode == 0 and '"sent"' in sent.stdout
    inbox = _run(tmp_path, ["inbox", "--agent", "receiver"])
    assert inbox.returncode == 0 and "R1C_handoff_probe" in inbox.stdout
    assert _run(tmp_path, ["release", "--agent", "sender", "--task", "R1C_handoff_probe"]).returncode == 0
    next_receiver = _run(tmp_path, ["wait-next", "--agent", "receiver", "--task", "R1C_handoff_probe", "--timeout", "3"])
    assert next_receiver.returncode == 0
    result = tmp_path / "recovered.json"
    result.write_text('{"ok": true}', encoding="utf-8")
    publish = _run(tmp_path, ["publish", "--agent", "receiver", "--task", "R1C_handoff_probe", "--content-file", str(result)])
    assert publish.returncode == 0 and '"acked"' in publish.stdout
