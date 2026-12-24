"""P0 helper: compare the held-out checksums recorded on baseline-ref (3.14.9) with the kit's EXPECTED values.
Usage: heldout_compare.py <record_file> <out_json>. Lines of the record file: `<name> RECORD <checksum>` (missing or
malformed lines count as failed kernels). Writes <out_json> first, then exits 3 if any kernel differs or is missing."""
import json
import sys
from pathlib import Path

from research.v1_scale.snugpy.heldout import kernels as K


def compare(text: str) -> dict:
    got = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "RECORD":
            got[parts[0]] = parts[2]
    diff = {n: {"expected": K.EXPECTED.get(n), "baseline_ref": got.get(n)} for n in K.KERNELS if got.get(n) != K.EXPECTED.get(n)}
    return {"baseline_ref": got, "expected": K.EXPECTED, "differ": diff, "ok": not diff}


if __name__ == "__main__":
    res = compare(Path(sys.argv[1]).read_text() if Path(sys.argv[1]).exists() else "")
    Path(sys.argv[2]).write_text(json.dumps(res, indent=1, sort_keys=True))
    if res["differ"]:
        for n, d in res["differ"].items():
            print(f"held-out kernel {n} differs: expected {d['expected']} baseline-ref {d['baseline_ref']}")
        sys.exit(3)
    print("held-out checksums confirmed on baseline-ref")
