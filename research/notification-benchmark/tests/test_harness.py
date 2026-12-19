"""Lightweight unit tests for the research notification benchmark helpers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
NB_DIR = HERE.parent
if str(NB_DIR) not in sys.path:
    sys.path.insert(0, str(NB_DIR))

from longpoll import MAX_WAIT_SECONDS, _parse_wait_seconds  # noqa: E402
from mansio_core.contracts import ContractError  # noqa: E402
from sim import iso_epoch, percentile, summarize  # noqa: E402


def test_percentile_nearest_rank_and_summarize() -> None:
    values = [0.1, 0.2, 0.3, 0.4, 0.5]
    assert percentile([], 50) is None
    assert percentile(values, 50) == 0.3
    assert percentile(values, 95) == 0.5
    assert percentile(values, 100) == 0.5
    out = summarize(values)
    assert out["count"] == 5
    assert out["min"] == 0.1 and out["max"] == 0.5
    assert out["p50"] == 0.3


def test_iso_epoch_handles_ms_and_tz() -> None:
    assert iso_epoch("1970-01-01T00:00:01+00:00") == 1.0
    assert iso_epoch("1970-01-01T00:00:01.500000+00:00") == 1.5
    assert iso_epoch("1970-01-01T00:00:00+00:00") == 0.0


def test_parse_wait_seconds_bounds() -> None:
    assert _parse_wait_seconds({}) == 0.0
    assert _parse_wait_seconds({"wait_seconds": ["1.5"]}) == 1.5
    assert _parse_wait_seconds({"wait_seconds": [str(MAX_WAIT_SECONDS)]}) == MAX_WAIT_SECONDS
    for bad in ("-1", "nan", "inf", str(MAX_WAIT_SECONDS + 1), "abc"):
        with pytest.raises(ContractError):
            _parse_wait_seconds({"wait_seconds": [bad]})
