#!/usr/bin/env python3
"""Turn benchmark JSON artifacts into Markdown tables for the report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def _ms(summary: dict[str, Any] | None) -> str:
    if not summary or not summary.get("count"):
        return "-"
    return "/".join(f"{summary.get(k, 0.0) * 1000:.1f}" for k in ("p50", "p95", "p99"))


def _ms_from_ms(summary: dict[str, Any] | None) -> str:
    if not summary or not summary.get("count"):
        return "-"
    return "/".join(f"{summary.get(k, 0.0):.1f}" for k in ("p50", "p95", "p99"))


def _sec(summary: dict[str, Any] | None) -> str:
    if not summary or not summary.get("count"):
        return "-"
    return "/".join(f"{summary.get(k, 0.0):.2f}" for k in ("p50", "p95", "p99"))


def load(name: str) -> Any | None:
    path = RESULTS / name
    if not path.exists():
        return None
    return json.loads(path.read_text())


def strategy_table(profile: str) -> list[str]:
    summary = load(f"summary_{profile}.json")
    if summary is None:
        return [f"_No summary_{profile}.json found._"]
    lines = [
        "| strategy | agents | published | samples | acked | persist→detect idle p50/p95/p99 ms | persist→detect busy p50/p95/p99 ms | safe-point→delivery p50/p95/p99 ms | persist→processed p50/p95/p99 ms | processed→ACK p50/p95/p99 ms | empty polls/s/agent (meas/theory) | srv CPU % | srv peak RSS MiB | client peak RSS MiB |",
        "|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|---:|",
    ]
    order = {"fixed": 0, "adaptive": 1, "longpoll": 2, "sse": 3}
    rows = sorted(summary["scenarios"], key=lambda s: (s["agents"], order.get(s["strategy"], 9)))
    for s in rows:
        idle = s["latency"].get("idle", {})
        busy = s["latency"].get("busy", {})
        overall = s["latency"].get("overall", {})
        rel = s["reliability"]
        res = s["resources"]
        idle_win = s["idle_window"]
        lines.append(
            "| "
            + " | ".join(
                [
                    s["strategy"],
                    str(s["agents"]),
                    str(rel.get("published", 0)),
                    str(overall.get("messages", 0)),
                    str(rel.get("acked", 0)),
                    _ms(idle.get("persist_to_detect")),
                    _ms(busy.get("persist_to_detect")),
                    _ms(overall.get("safe_point_to_delivery")),
                    _ms(overall.get("persist_to_processed")),
                    _ms(overall.get("processed_to_ack")),
                    f"{idle_win['empty_polls_per_sec_per_agent']:.2f} / {idle_win['empty_polls_theoretical_per_sec_per_agent']:.2f}",
                    f"{res.get('server_cpu_percent')}"
                    if res.get("server_cpu_percent") is not None
                    else "-",
                    f"{res.get('sampler_peak_hwm_mib', 0):.1f}",
                    f"{res.get('client_peak_rss_mib', 0):.1f}",
                ]
            )
            + " |"
        )
    return lines


def detail_table(profile: str) -> list[str]:
    summary = load(f"summary_{profile}.json")
    if summary is None:
        return []
    lines = [
        "| strategy | agents | wait → notify (wire) ms | wait → detect (after cursor commit) ms | detect → safe point ms | safe point → delivery ms | persist → delivery ms | persist → ACK ms |",
        "|---|---:|---|---|---|---|---|---|",
    ]
    order = {"fixed": 0, "adaptive": 1, "longpoll": 2, "sse": 3}
    rows = sorted(summary["scenarios"], key=lambda s: (s["agents"], order.get(s["strategy"], 9)))
    for s in rows:
        o = s["latency"].get("overall", {})
        lines.append(
            "| "
            + " | ".join(
                [
                    s["strategy"],
                    str(s["agents"]),
                    _ms(o.get("persist_to_notify")),
                    _ms(o.get("persist_to_detect")),
                    _ms(o.get("detect_to_safe_point")),
                    _ms(o.get("safe_point_to_delivery")),
                    _ms(o.get("persist_to_delivery")),
                    _ms(o.get("persist_to_ack")),
                ]
            )
            + " |"
        )
    return lines


def adapter_table() -> list[str]:
    data = load("adapters.json")
    if data is None:
        return ["_No adapters.json found._"]
    lines = [
        "| runtime / mechanism | safe_point_class | persist→detect p50/p95/p99 ms | safe_point→delivery p50/p95/p99 ms | processed/ACK definition | empty polls/s | srv CPU % / peak RSS MiB | reconnect/lost-notification | status / evidence |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for _mech, entry in data["mechanisms"].items():
        meta = entry["meta"]
        pending = entry.get("pending", {})
        armed = entry.get("armed_idle", {})
        # safe-point pending is the right safe_point->delivery row; armed idle shows empty poll rate.
        empty = armed.get("empty_polls_per_sec", {})
        empty_txt = _sec(empty) if empty.get("count") else "-"
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{meta['runtime']}: {meta['mechanism']}",
                    meta["safe_point_class"],
                    _ms_from_ms(pending.get("persist_to_detect_ms")),
                    _ms_from_ms(pending.get("safe_point_to_delivery_ms")),
                    "5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed",
                    empty_txt,
                    (
                        f"{meta['server_resources']['server_cpu_percent']} / "
                        f"{meta['server_resources']['server_peak_rss_mib']}"
                        if meta.get("server_resources")
                        else "-"
                    ),
                    "not per-adapter; transport answers in Reconnect table",
                    meta.get("status", ""),
                ]
            )
            + " |"
        )
    return lines


def reconnect_table() -> list[str]:
    data = load("reconnect.json")
    if data is None:
        return ["_No reconnect.json found._"]
    lines = [
        "| strategy / mechanism | trials | published | detected | lost | recovered by pull | lost after fallback | restart→detect p50/p95/p99 ms | warnings |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for case in data["cases"]:
        key = case["strategy"] + (" / " + case["mechanism"] if case.get("mechanism") else "")
        grouped.setdefault(key, []).append(case)
    for key, cases in grouped.items():
        pub = sum(c.get("published", 0) for c in cases)
        det = sum(c.get("detected", 0) for c in cases)
        lost = sum(c.get("lost", 0) for c in cases)
        rec = sum(c.get("recovered_by_pull", 0) for c in cases)
        after = sum(c.get("lost_after_fallback", 0) for c in cases)
        lat = [
            c["restart_to_detect_ms"] for c in cases if c.get("restart_to_detect_ms") is not None
        ]
        if lat:
            ordered = sorted(lat)
            import math

            def pct(p: float, ordered: list[float] = ordered) -> float:
                idx = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
                return ordered[idx]

            lat_txt = f"{pct(50):.1f}/{pct(95):.1f}/{pct(99):.1f}"
        else:
            lat_txt = "-"
        warnings = sorted(
            {
                str(w.get("kind"))
                for c in cases
                for w in (c.get("warnings") or [])
                if isinstance(w, dict)
            }
        )
        lines.append(
            "| "
            + " | ".join(
                [
                    key,
                    str(len(cases)),
                    str(pub),
                    str(det),
                    str(lost),
                    str(rec),
                    str(after),
                    lat_txt,
                    ", ".join(warnings) or "-",
                ]
            )
            + " |"
        )
    return lines


def auth_compare_table() -> list[str]:
    fast = load("summary_fast.json")
    real = load("summary_real.json")
    if fast is None or real is None:
        return ["_Both summary_fast.json and summary_real.json are needed for comparison._"]
    keys = ("fixed", "adaptive", "longpoll", "sse")
    fmap = {(s["strategy"], s["agents"]): s for s in fast["scenarios"]}
    rmap = {(s["strategy"], s["agents"]): s for s in real["scenarios"]}
    lines = [
        "| strategy | agents | fast empty/s/agent | real empty/s/agent | fast persist→detect p50 ms | real persist→detect p50 ms | fast srv CPU % | real srv CPU % | fast acked/samples | real acked/samples |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for agents in sorted(
        {s["agents"] for s in fast["scenarios"]} | {s["agents"] for s in real["scenarios"]}
    ):
        for strategy in keys:
            f = fmap.get((strategy, agents))
            r = rmap.get((strategy, agents))
            if not f and not r:
                continue

            def eras(entry: dict[str, Any] | None, fn: Any) -> str:
                if not entry:
                    return "-"
                try:
                    return str(fn(entry))
                except Exception:
                    return "-"

            def p50_detect(entry: dict[str, Any]) -> str:
                d = entry["latency"]["overall"].get("persist_to_detect", {})
                return f"{d.get('p50', 0.0) * 1000:.1f}" if d.get("count") else "-"

            def ack_ratio(entry: dict[str, Any]) -> str:
                rel = entry["reliability"]
                return f"{rel.get('acked', 0)}/{rel.get('samples', 0)}"

            lines.append(
                "| "
                + " | ".join(
                    [
                        strategy,
                        str(agents),
                        eras(
                            f, lambda e: f"{e['idle_window']['empty_polls_per_sec_per_agent']:.2f}"
                        ),
                        eras(
                            r, lambda e: f"{e['idle_window']['empty_polls_per_sec_per_agent']:.2f}"
                        ),
                        eras(f, p50_detect),
                        eras(r, p50_detect),
                        eras(f, lambda e: f"{e['resources'].get('server_cpu_percent')}"),
                        eras(r, lambda e: f"{e['resources'].get('server_cpu_percent')}"),
                        eras(f, ack_ratio),
                        eras(r, ack_ratio),
                    ]
                )
                + " |"
            )
    return lines


def auth_microbench_table() -> list[str]:
    data = load("auth_microbench.json")
    if data is None:
        return ["_No auth_microbench.json found._"]
    lines = [
        "| tokens | auth profile | seq rps | seq p50 ms | conc rps | conc p50/p95/p99 ms | server CPU % |",
        "|---:|---|---:|---:|---:|---|---:|",
    ]
    for case in data["cases"]:
        seq = case["sequential"]
        conc = case["concurrent"]
        lines.append(
            "| "
            + " | ".join(
                [
                    str(case["tokens"]),
                    case["auth_profile"],
                    f"{seq['rps']:.1f}",
                    f"{seq['latency_ms'].get('p50', 0):.2f}",
                    f"{conc['rps']:.1f}",
                    _ms_from_ms(conc["latency_ms"]),
                    f"{case['server_cpu_percent']}",
                ]
            )
            + " |"
        )
    return lines


def full_markdown() -> str:
    parts: list[str] = []
    for profile in ("fast", "real"):
        parts.append(f"### Synthetic strategies — auth_profile={profile}\n")
        parts.extend(strategy_table(profile))
        parts.append("")
        parts.append(f"#### Phase detail — auth_profile={profile}\n")
        parts.extend(detail_table(profile))
        parts.append("")
    parts.append("### Auth profile comparison (fast vs real)\n")
    parts.extend(auth_compare_table())
    parts.append("")
    parts.append("### Auth cost microbenchmark (empty GET /v1/query, 100 concurrent)\n")
    parts.extend(auth_microbench_table())
    parts.append("")
    parts.append("### Runtime adapters\n")
    parts.extend(adapter_table())
    parts.append("")
    parts.append("### Reconnect and lost-notification\n")
    parts.extend(reconnect_table())
    return "\n".join(parts)


def main() -> int:
    text = full_markdown()
    out = RESULTS / "tables.md"
    out.write_text(text)
    print(text)
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
