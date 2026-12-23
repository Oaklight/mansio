"""Recheck the archived C0 evidence offline: ledger completeness, result/ledger agreement, secrets scan."""

import json
import re
import sys
from pathlib import Path

d = Path(sys.argv[1])
L = [json.loads(x) for x in (d / "ledger.jsonl").read_text().splitlines()]
R = json.loads((d / "c0-result.json").read_text())
A = json.loads((d / "c0-usage-accounting.json").read_text())
res = [r for r in L if r["k"] == "reserve"]
sett = {r["id"]: r for r in L if r["k"] == "settle"}
pre = [r for r in L if r["k"] == "preload"]
checks = {
    "reserve_ids_unique": len({r["id"] for r in res}) == len(res),
    "every_reserve_settled": all(r["id"] in sett for r in res),
    "no_orphan_settle": set(sett) <= {r["id"] for r in res},
    "preload_rows": len(pre) == 4,
    "all_http_200": all(s["status"] == 200 for s in sett.values()),
    "ledger_lines": len(L) == len(pre) + len(res) + len(sett),
    "total_matches_result": abs(sum(r["usd"] for r in pre) + sum(s["usd"] for s in sett.values())
                                - R["ledger"]["total_usd"]) < 1e-5,
    "calls_match_result": {m: v["calls"] for m, v in R["ledger"]["by_model"].items()}
    == {m: sum(1 for r in res if r["model"] == m) for m in R["ledger"]["by_model"]},
    "verified_matches_records": all(v["verified"] == sum(1 for x in v["records"] if x.get("verified"))
                                    for v in R["per_model"].values()),
    "accounting_tokens_match": A["totals"]["in_tokens"] == sum(s["in"] for s in sett.values()),
    "usd_basis_is_estimate": R["usd_basis"] == "estimate",
    "within_enforced_cap_on_assumed_rates": R["ledger"]["total_usd"] <= R["ledger"]["enforced_cap_usd"],
}
txt = "".join((d / f).read_text() for f in ("ledger.jsonl", "c0-result.json", "run.log", "c0-usage-accounting.json"))
checks["no_secret_patterns"] = not re.search(r"sk-[A-Za-z0-9]{8,}|[Bb]earer\s+[A-Za-z0-9]|[Aa]uthorization", txt)
print(json.dumps(checks, indent=1))
sys.exit(0 if all(checks.values()) else 1)
