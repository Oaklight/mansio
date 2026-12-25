#!/bin/bash
set -euo pipefail
N2_SHA=41a3589a3eee58ac1b1b2044ab3be6240117ecd1
N2_TREE=fcb08b015fc4dcb5201329f4a7d2a03dac55e221
N2_SLOT_TAG=n2-725-41a3589a
N2_ROOT=/var/tmp/pding/a7/raw/n2-725-41a3589a
cd "$N2_ROOT/checkout"
test "$(git rev-parse HEAD)" = "$N2_SHA"
test "$(git rev-parse 'HEAD^{tree}')" = "$N2_TREE"
export PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1
/homes/pding/ml_lab/envs/pyco/bin/python3.12 research/overlap_model/probe.py --formal --a7-window "$N2_SLOT_TAG" --out "$N2_ROOT/probes/probes.json" --work-root "$N2_ROOT/work/probes"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 -c 'import json,sys; p=json.load(open(sys.argv[1])); assert p["membership"]["passed"] and p["dependency"]["passed"]; assert p["single_flight_durable"]["concurrent_claims"]==0 and p["single_flight_process_local"]["concurrent_claims"]>0' "$N2_ROOT/probes/probes.json"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 research/overlap_model/runner.py --formal --a7-window "$N2_SLOT_TAG" --seeds 20261221,20261222,20261223,20261224,20261225 --profiles uniform,stage_skew --arms enforced,static,process_local,minimal_project,minimal_global --out "$N2_ROOT/raw/core.json" --work-root "$N2_ROOT/work/core"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 -c 'import json,sys; p=json.load(open(sys.argv[1])); assert not p.get("stopped_early"),p.get("stop_reason"); assert len(p["trials"])==50' "$N2_ROOT/raw/core.json"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 research/overlap_model/runner.py --formal --a7-window "$N2_SLOT_TAG" --profiles uniform --arms skewed --out "$N2_ROOT/raw/skewed.json" --work-root "$N2_ROOT/work/skewed"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 -c 'import json,sys; p=json.load(open(sys.argv[1])); assert not p.get("stopped_early"),p.get("stop_reason"); assert len(p["trials"])==5' "$N2_ROOT/raw/skewed.json"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 research/overlap_model/runner.py --formal --a7-window "$N2_SLOT_TAG" --profiles uniform --arms disjoint_pool --out "$N2_ROOT/raw/disjoint.json" --work-root "$N2_ROOT/work/disjoint"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 -c 'import json,sys; p=json.load(open(sys.argv[1])); assert not p.get("stopped_early"),p.get("stop_reason"); assert len(p["trials"])==5' "$N2_ROOT/raw/disjoint.json"
/homes/pding/ml_lab/envs/pyco/bin/python3.12 research/overlap_model/analyze.py --raw "$N2_ROOT/raw/core.json" --raw "$N2_ROOT/raw/skewed.json" --raw "$N2_ROOT/raw/disjoint.json" --probe "$N2_ROOT/probes/probes.json" --out "$N2_ROOT/analysis/summary.json" --preregistration-commit "$N2_SHA" --checksums
echo N2_RUN_OK
