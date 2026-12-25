import json

import pytest
from research.v1_scale.stage_d.checkpoint import CheckpointStore, StaleCheckpointError


def test_atomic_roundtrip_bounds_and_stale_close(tmp_path):
    store = CheckpointStore(tmp_path)
    claim = {"attempt": 1, "fence": 10}
    digest = store.save("task", "fp", {"turn": 2, "files": {"x.py": "pass"}}, claim)
    assert len(digest) == 64 and store.load("task", "fp")["turn"] == 2
    assert store.close("task", {"attempt": 2, "fence": 20}) is None
    assert store.load("task", "fp") is not None
    assert store.close("task", claim) is True and store.close("task", claim) is False
    with pytest.raises(ValueError, match="fingerprint"):
        store.save("task", "fp", {}, claim)
        store.load("task", "other")
    with pytest.raises(ValueError, match="bounded size"):
        store.save("large", "fp", {"data": "x" * (1 << 20)}, claim)
    with pytest.raises(ValueError, match="attempt/fence"):
        store.save("claim", "fp", {}, {"attempt": -1, "fence": 0})


def test_malformed_and_oversized_checkpoint_fail_closed(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("task", "fp", {"turn": 1}, {"attempt": 1, "fence": 1})
    path = next(tmp_path.glob("*.json"))
    path.write_text(json.dumps({"version": 1, "status": "in_progress"}))
    with pytest.raises(ValueError, match="identity/status"):
        store.load("task", "fp")
    path.write_bytes(b"x" * ((1 << 20) + 1))
    with pytest.raises(ValueError, match="too large"):
        store.load("task", "fp")



def test_stale_claim_cannot_load_save_or_adopt_newer_state(tmp_path):
    store = CheckpointStore(tmp_path)
    old = {"attempt": 1, "fence": 10}
    new = {"attempt": 2, "fence": 20}
    store.save("task", "fp", {"turn": 1}, old)
    store.save("task", "fp", {"turn": 2}, old)  # same claim may advance its own checkpoint
    assert store.load("task", "fp", old)["turn"] == 2
    assert store.load("task", "fp", new)["turn"] == 2  # newer claimant may inspect before adoption
    with pytest.raises(StaleCheckpointError):
        store.save("task", "fp", {"turn": 3}, new)  # ordinary save cannot skip adoption
    adopted = store.save("task", "fp", {"turn": 2}, new, adopt=True)
    assert len(adopted) == 64
    with pytest.raises(StaleCheckpointError):
        store.load("task", "fp", old)
    with pytest.raises(StaleCheckpointError):
        store.save("task", "fp", {"turn": 100}, old)
    with pytest.raises(StaleCheckpointError):
        store.save("task", "fp", {"turn": 100}, old, adopt=True)
    assert store.load("task", "fp", new)["turn"] == 2
