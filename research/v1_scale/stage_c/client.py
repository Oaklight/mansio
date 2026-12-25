"""Governed chat call. Key from env only (MANSIO_ROSETTA_API_KEY or ROSETTA_API_KEY); never logged."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time

from research.v1_scale.stage_b.pipeline import HOST, _Conn
from research.v1_scale.stage_c.ledger import BudgetExceeded, Governor


def http_transport(model: str, text: str, max_tokens: int, timeout: float) -> tuple[int | None, dict | None]:
    key = os.environ.get("MANSIO_ROSETTA_API_KEY") or os.environ["ROSETTA_API_KEY"]
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": text}], "max_tokens": max_tokens})
    try:
        c = _Conn(HOST, timeout=timeout, context=ssl.create_default_context())
        c.request("POST", "/v1/chat/completions", body,
                  {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read(1 << 20)
        c.close()
        try:
            return r.status, json.loads(data)
        except ValueError:
            return r.status, None
    except (OSError, http.client.HTTPException):
        return None, None


def governed_chat(gov: Governor, model: str, text: str, max_tokens: int, tag: str = "",
                  transport=http_transport, timeout: float = 90.0) -> dict:
    """Reserve -> call -> settle. Raises BudgetExceeded before any network I/O if the cap would be hit."""
    rid, rusd = gov.reserve(model, text, max_tokens, tag)
    t0 = time.time()
    status, j = None, None
    try:
        status, j = transport(model, text, max_tokens, timeout)
    finally:
        u = (j or {}).get("usage") or {}
        det_in = u.get("prompt_tokens_details") or {}
        det_out = u.get("completion_tokens_details") or {}
        n_in, n_out = u.get("prompt_tokens"), u.get("completion_tokens")
        n_cached = det_in.get("cached_tokens") or 0
        n_reasoning = det_out.get("reasoning_tokens") or 0
        usd = gov.settle(rid, model, status, n_in, n_out, n_cached,
                         n_reasoning, (time.time() - t0) * 1000, reserved_usd=rusd)
    anomaly = None
    if status == 200 and n_in is None:  # 200 without usage: record the shape only (no content, no headers)
        err = (j or {}).get("error") if isinstance(j, dict) else None
        anomaly = {"body_parsed": j is not None, "keys": sorted(j)[:8] if isinstance(j, dict) else None,
                   "n_choices": len((j or {}).get("choices") or []) if isinstance(j, dict) else None,
                   "error_type": str((err or {}).get("type", ""))[:40] if isinstance(err, dict) else None,
                   "error_code": str((err or {}).get("code", ""))[:40] if isinstance(err, dict) else None}
    msg = (((j or {}).get("choices") or [{}])[0].get("message") or {})
    return {"model": model, "status": status, "text": msg.get("content") or "", "in": n_in, "out": n_out,
            "cached": n_cached, "reasoning": n_reasoning, "usd": usd,
            "usd_basis": "unpriced_scientific" if gov.unpriced else "priced",
            "lat_s": time.time() - t0, "anomaly": anomaly,
            "finish": (((j or {}).get("choices") or [{}])[0]).get("finish_reason")}


__all__ = ["BudgetExceeded", "governed_chat", "http_transport"]
