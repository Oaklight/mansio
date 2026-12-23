"""Write MANIFEST.json for a SnugPy pilot: hashes of the dev regrtest list, the held-out kit, the protocol/rules and the
adapter sources, plus the arm/topology/seed configuration. No secrets, no host paths beyond the base path."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build_manifest(base_manifest_sha: str, protocol_doc: Path | None = None, regrtest: Path | None = None) -> dict:
    regrtest = regrtest or (HERE / "protocol" / "regrtest_dev.txt")
    files = {f"heldout/{p.name}": sha(p) for p in sorted((HERE / "heldout").glob("*.py"))}
    src = {p.name: sha(p) for p in sorted(HERE.glob("*.py"))}
    m = {"base_manifest_sha256": base_manifest_sha, "regrtest_dev": {"file": regrtest.name, "sha256": sha(regrtest),
         "modules": [ln for ln in regrtest.read_text().splitlines() if ln and not ln.startswith("#")]},
         "heldout_kit": files, "adapter_sources": src, "frozen": False,
         "note": "frozen only after P0 confirms the regrtest list and the held-out checksums on baseline-ref 3.14.9"}
    if protocol_doc and protocol_doc.exists():
        m["protocol_sha256"] = sha(protocol_doc)
    return m


if __name__ == "__main__":
    out = build_manifest(sys.argv[1] if len(sys.argv) > 1 else "")
    print(json.dumps(out, indent=1, sort_keys=True))
