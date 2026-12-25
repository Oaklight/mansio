"""Price table + append-only cost ledger + hard budget governor (cross-thread/process via flock).

The ledger holds no prompt text, headers or keys. Cost is computed from provider-reported usage and the
supplied rates. Planning rates yield estimates, not provider charges.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from dataclasses import dataclass


class BudgetExceeded(RuntimeError):
    pass


class PriceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Price:
    in_per_mtok: float
    out_per_mtok: float
    cached_in_per_mtok: float
    source: str


def load_prices(path: str, models: list[str], require_verified: bool = True) -> dict[str, Price]:
    """Price file: {model: {in_usd_per_mtok, out_usd_per_mtok, [cached_in_usd_per_mtok], source, verified}}.
    The file lives outside the repository; only its sha256 is recorded in results."""
    raw = json.load(open(path))
    out = {}
    for m in models:
        e = raw.get(m)
        if not e:
            raise PriceError(f"no price entry for {m}")
        if require_verified and e.get("verified") is not True:
            raise PriceError(f"price for {m} is not marked verified")
        for k in ("in_usd_per_mtok", "out_usd_per_mtok"):
            if not isinstance(e.get(k), (int, float)) or e[k] < 0:
                raise PriceError(f"bad {k} for {m}")
        out[m] = Price(float(e["in_usd_per_mtok"]), float(e["out_usd_per_mtok"]),
                       float(e.get("cached_in_usd_per_mtok", e["in_usd_per_mtok"])), str(e.get("source", "")))
    return out


def est_in_tokens(text: str) -> int:
    return len(text) // 3 + 64  # conservative upper estimate (chars/3)


def cost_usd(p: Price, n_in: int, n_out: int, n_cached: int = 0) -> float:
    uncached = max(0, n_in - n_cached)
    return (uncached * p.in_per_mtok + n_cached * p.cached_in_per_mtok + n_out * p.out_per_mtok) / 1e6


class Governor:
    """cap_usd is the hard total including probes/preloads; margin shrinks the enforced cap."""

    def __init__(self, ledger_path: str, cap_usd: float, prices: dict[str, Price] | None = None,
                 margin: float = 0.10, max_in_tokens: int | None = None,
                 max_out_tokens: int | None = None, unpriced: bool | None = None):
        self.max_in_tokens = max_in_tokens  # price-independent caps (out includes reasoning)
        self.max_out_tokens = max_out_tokens
        self.path = ledger_path
        self.lock_path = ledger_path + ".lock"
        self.cap = cap_usd
        self.enforced = cap_usd * (1.0 - margin)
        self.prices = prices or {}
        # Native unpriced scientific mode: no rates/price lookup or USD cap
        # enforcement, but token caps and real provider usage accounting stay.
        self.unpriced = (not self.prices) if unpriced is None else bool(unpriced)
        open(self.path, "a").close()

    def _with_lock(self):
        f = open(self.lock_path, "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    def _rows(self) -> list[dict]:
        rows = []
        with open(self.path) as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
        return rows

    @staticmethod
    def committed(rows: list[dict]) -> float:
        settled = {r["id"]: r for r in rows if r["k"] == "settle"}
        tot = 0.0
        for r in rows:
            if r["k"] == "preload":
                tot += r["usd"]
            elif r["k"] == "reserve":
                s = settled.get(r["id"])
                tot += s["usd"] if s else r["usd"]  # unsettled reservation stays fully charged
        return tot

    @staticmethod
    def token_use(rows: list[dict]) -> tuple[int, int]:
        """(input, output+reasoning) tokens: settled usage where known, else the reservation's worst case."""
        settled = {r["id"]: r for r in rows if r["k"] == "settle"}
        ti = to = 0
        for r in rows:
            if r["k"] != "reserve":
                continue
            s = settled.get(r["id"])
            if s and s.get("in") is not None:
                ti += s["in"]
                to += (s["out"] or 0) + (s.get("reasoning") or 0)
            else:
                ti += r.get("est_in", 0)
                to += r.get("max_out", 0)
        return ti, to

    def spent(self) -> float:
        f = self._with_lock()
        try:
            return self.committed(self._rows())
        finally:
            f.close()

    def _append(self, rec: dict) -> None:
        with open(self.path, "a") as g:
            g.write(json.dumps(rec) + "\n")
            g.flush()
            os.fsync(g.fileno())

    def preload(self, model: str, n_in: int, n_out: int, usd: float, note: str) -> None:
        f = self._with_lock()
        try:
            self._append({"k": "preload", "t": time.time(), "model": model, "in": n_in, "out": n_out,
                          "usd": usd, "note": note})
        finally:
            f.close()

    def reserve(self, model: str, prompt_text: str, max_out: int, tag: str = "") -> tuple[str, float]:
        ei = est_in_tokens(prompt_text)
        if self.unpriced:
            usd = 0.0
        else:
            p = self.prices[model]
            usd = cost_usd(p, ei, max_out)
        f = self._with_lock()
        try:
            rows = self._rows()
            if not self.unpriced and self.committed(rows) + usd > self.enforced:
                raise BudgetExceeded(f"cap {self.cap} (enforced {self.enforced:.4f}) would be exceeded")
            ti, to = self.token_use(rows)
            if (self.max_in_tokens is not None and ti + ei > self.max_in_tokens) or (
                    self.max_out_tokens is not None and to + max_out > self.max_out_tokens):
                raise BudgetExceeded(f"token cap would be exceeded (in {ti}+{ei}, out {to}+{max_out})")
            rid = uuid.uuid4().hex[:12]
            rec = {"k": "reserve", "id": rid, "t": time.time(), "model": model, "usd": usd,
                   "est_in": ei, "max_out": max_out, "tag": tag}
            if self.unpriced:
                rec["unpriced"] = True
            self._append(rec)
            return rid, usd
        finally:
            f.close()

    def settle(self, rid: str, model: str, status, n_in, n_out, n_cached, n_reasoning, lat_ms: float,
               billed_unknown: bool = False, reserved_usd: float = 0.0) -> float:
        """HTTP 200 with usage: charge usage. 4xx/429/5xx: charge 0 (assumed unbilled; unverified).
        Timeout/connection error (status None): keep the reservation (may have been billed)."""
        if self.unpriced:
            usd = 0.0
            if status == 200 and n_in is not None:
                basis = "usage"
            elif status is None or billed_unknown or status == 200:
                basis = "reservation_kept"
            else:
                basis = "assumed_unbilled"
        else:
            p = self.prices[model]
            if status == 200 and n_in is not None:
                usd = cost_usd(p, n_in, n_out or 0, n_cached or 0)
                basis = "usage"
            elif status is None or billed_unknown or status == 200:
                usd, basis = reserved_usd, "reservation_kept"
            else:
                usd, basis = 0.0, "assumed_unbilled"
        f = self._with_lock()
        try:
            rec = {"k": "settle", "id": rid, "t": time.time(), "model": model, "status": status,
                   "in": n_in, "out": n_out, "cached": n_cached, "reasoning": n_reasoning,
                   "usd": usd, "basis": basis, "lat_ms": round(lat_ms, 1)}
            if self.unpriced:
                rec["unpriced"] = True
            self._append(rec)
        finally:
            f.close()
        return usd

    def summary(self) -> dict:
        f = self._with_lock()
        try:
            rows = self._rows()
        finally:
            f.close()
        by: dict = {}
        sett = {r["id"]: r for r in rows if r["k"] == "settle"}
        for r in rows:
            if r["k"] == "preload":
                d = by.setdefault(r["model"], {"calls": 0, "in": 0, "out": 0, "cached": 0, "reasoning": 0, "usd": 0.0,
                                               "non200": 0, "preload_calls": 0})
                d["preload_calls"] += 1
                d["in"] += r["in"]
                d["out"] += r["out"]
                d["usd"] += r["usd"]
            elif r["k"] == "reserve":
                s = sett.get(r["id"])
                d = by.setdefault(r["model"], {"calls": 0, "in": 0, "out": 0, "cached": 0, "reasoning": 0, "usd": 0.0,
                                               "non200": 0, "preload_calls": 0})
                d["calls"] += 1
                if s:
                    d["in"] += s["in"] or 0
                    d["out"] += s["out"] or 0
                    d["cached"] += s["cached"] or 0
                    d["reasoning"] += s["reasoning"] or 0
                    d["usd"] += s["usd"]
                    d["non200"] += s["status"] != 200
                else:
                    d["usd"] += r["usd"]
                    d["non200"] += 1
        ti, to = self.token_use(rows)
        sett_all = [r for r in rows if r["k"] == "settle"]
        kept = [r["id"] for r in sett_all if r.get("basis") == "reservation_kept"]
        res_by_id = {r["id"]: r for r in rows if r["k"] == "reserve"}
        phantom_out = sum(res_by_id[i]["max_out"] for i in kept if i in res_by_id)
        return {"reservation_kept_calls": len(kept), "reservation_kept_out_tokens": phantom_out,
                "total_usd": round(self.committed(rows), 6), "cap_usd": self.cap,
                "tokens_in_committed": ti, "tokens_out_reasoning_committed": to,
                "token_caps": [self.max_in_tokens, self.max_out_tokens],
                "enforced_cap_usd": self.enforced, "unpriced": self.unpriced,
                "usd_basis": "unpriced_scientific" if self.unpriced else "priced",
                "usd_budget_enforced": not self.unpriced, "by_model": by}
