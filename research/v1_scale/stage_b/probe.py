"""Stage B step 0: bounded Rosetta capacity probe (see STAGE_B_PROBE_PREREGISTRATION.md).

The API key is read from ROSETTA_API_KEY inside this process only and is never printed
or stored.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import statistics
import sys
import threading
import time
from pathlib import Path

HOST = "rosetta.service.oaklight.top"
MODELS = ["inkling-2-small", "nemochonk-nano", "nemochonk-flash", "ergo", "muse-spark-open"]
LEVELS = [2, 4, 8, 12, 16]
PER_MODEL_CAP, TOTAL_CAP = 60, 400
SLOW = {"muse-spark-open"}
_calls = 0
_lock = threading.Lock()


class _Conn(http.client.HTTPSConnection):
    """TLS to HOST (SNI), TCP to ROSETTA_CONNECT_TO (host:port) when set (lambda10 tunnel)."""

    def connect(self) -> None:
        ct = os.environ.get("ROSETTA_CONNECT_TO")
        if not ct:
            return super().connect()
        h, _, p = ct.rpartition(":")
        raw = socket.create_connection((h, int(p)), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def one_call(model: str, wave: str) -> dict:
    global _calls
    with _lock:
        _calls += 1
    key = os.environ.get("ROSETTA_API_KEY") or os.environ["MANSIO_ROSETTA_API_KEY"]
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
            "max_tokens": 64,
            "temperature": 0,
        }
    )
    rec = {"model": model, "wave": wave, "t0": time.time(), "status": None, "err": None}
    try:
        conn = _Conn(HOST, timeout=45, context=ssl.create_default_context())
        conn.request(
            "POST",
            "/v1/chat/completions",
            body,
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        r = conn.getresponse()
        data = r.read(1_048_576)
        rec["status"] = r.status
        rec["hdr_names"] = sorted(
            h.lower() for h, _ in r.getheaders() if "rate" in h.lower() or "retry" in h.lower()
        )
        if r.status == 200:
            j = json.loads(data)
            ch = (j.get("choices") or [{}])[0]
            rec["content_nonempty"] = bool((ch.get("message") or {}).get("content", "").strip())
            rec["finish"] = ch.get("finish_reason")
            u = j.get("usage") or {}
            rec["tokens"] = [u.get("prompt_tokens"), u.get("completion_tokens")]
        else:
            rec["err_body_prefix"] = data[:120].decode("utf-8", "replace")
        conn.close()
    except Exception as exc:  # noqa: BLE001
        rec["err"] = type(exc).__name__
    rec["t1"] = time.time()
    rec["lat"] = rec["t1"] - rec["t0"]
    return rec


def wave(model_list: list[str], wave_id: str) -> list[dict]:
    out: list[dict] = []
    ths = [
        threading.Thread(target=lambda m=m: out.append(one_call(m, wave_id))) for m in model_list
    ]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return out


def overlap(recs: list[dict]) -> int:
    ev = sorted([(r["t0"], 1) for r in recs] + [(r["t1"], -1) for r in recs])
    cur = best = 0
    for _, d in ev:
        cur += d
        best = max(best, cur)
    return best


def clean(recs: list[dict], base: float, model: str) -> bool:
    if any(r["status"] != 200 or r["err"] or not r.get("content_nonempty") for r in recs):
        return False
    lat = sorted(r["lat"] for r in recs)
    p95 = lat[min(len(lat) - 1, int(0.95 * len(lat) + 0.999) - 1)]
    return p95 <= max(3 * base, 20.0 if model in SLOW else 3.0)


def summarize(recs: list[dict]) -> dict:
    lat = [r["lat"] for r in recs]
    return {
        "n": len(recs),
        "status": {
            str(k): sum(1 for r in recs if (r["status"] or r["err"]) == k)
            for k in {(r["status"] or r["err"]) for r in recs}
        },
        "lat_p50": statistics.median(lat) if lat else None,
        "lat_max": max(lat) if lat else None,
        "tokens": sum(
            (r.get("tokens") or [0, 0])[0] + (r.get("tokens") or [0, 0])[1]
            for r in recs
            if r.get("tokens") and None not in r["tokens"]
        ),
    }


def main() -> None:
    from research.v1_scale.hostguard import require_lambda10

    require_lambda10("stage_b/probe.py")
    if not (os.environ.get("ROSETTA_API_KEY") or os.environ.get("MANSIO_ROSETTA_API_KEY")):
        sys.exit("API key env not set")
    out_dir = Path("/var/tmp/pding/mansio-v1-scale/stage_b")
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"started": time.time(), "models": {}}
    all_recs: list[dict] = []
    for model in MODELS:
        m: dict = {"levels": []}
        base_recs = []
        for i in range(3):
            base_recs.append(one_call(model, f"{model}/base{i}"))
        all_recs += base_recs
        ok_base = [r for r in base_recs if r["status"] == 200]
        m["baseline"] = summarize(base_recs)
        if len(ok_base) < 3:
            m["verified_concurrency"] = 0
            m["stopped"] = "baseline failed"
            report["models"][model] = m
            continue
        base = statistics.median(r["lat"] for r in ok_base)
        verified = 1
        used = 3
        for c in LEVELS:
            if used + 2 * c > PER_MODEL_CAP or _calls + 2 * c > TOTAL_CAP:
                m["stopped"] = "call cap"
                break
            recs = []
            for w in range(2):
                recs += wave([model] * c, f"{model}/c{c}/w{w}")
                time.sleep(5)
            used += 2 * c
            all_recs += recs
            ok = clean(recs, base, model)
            m["levels"].append(
                {"c": c, "clean": ok, "achieved_overlap": overlap(recs[:c]), **summarize(recs)}
            )
            if not ok:
                m["stopped"] = f"non-clean at c={c}"
                break
            verified = c
        m["verified_concurrency"] = verified
        report["models"][model] = m
        print(model, "verified", verified, m.get("stopped", "ramp complete"), flush=True)
    total = sum(v["verified_concurrency"] for v in report["models"].values())
    report["sum_verified"] = total
    if total >= 32:
        mix = [m for m, v in report["models"].items() for _ in range(v["verified_concurrency"])]
        recs = wave(mix, "aggregate")
        all_recs += recs
        base = (
            statistics.median(r["lat"] for r in recs if r["status"] == 200) / 2
            if any(r["status"] == 200 for r in recs)
            else 1.0
        )
        report["aggregate"] = {
            "requested": len(mix),
            "achieved_overlap": overlap(recs),
            "clean": all(r["status"] == 200 and not r["err"] for r in recs),
            **summarize(recs),
        }
    report["total_calls"] = _calls
    report["finished"] = time.time()
    p = out_dir / f"probe-{int(report['started'])}.json"
    p.write_text(json.dumps({"report": report, "requests": all_recs}, indent=1))
    print(json.dumps({k: v for k, v in report.items() if k != "models"}, indent=1))
    for k, v in report["models"].items():
        print(
            k,
            v["verified_concurrency"],
            v.get("stopped", ""),
            [(x["c"], x["clean"], x["achieved_overlap"], x["status"]) for x in v["levels"]],
        )
    print("raw:", p)


if __name__ == "__main__":
    main()
