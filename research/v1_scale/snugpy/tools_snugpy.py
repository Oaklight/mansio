"""Agent tool surface for the SnugPy flagship: list, read_file, read_evidence, write_patch, propose, submit.
The agent never gets a shell, never sees held-out kit, protocol, secrets or run state, and cannot write anywhere but
its in-memory patch overlay. Reads are confined to an allowlist of the frozen base."""

from __future__ import annotations

import json
import re
from pathlib import Path

from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.hypothesis import Hypothesis, hypothesis_hash, t0_check

TOOLS = ("list", "read_file", "read_evidence", "write_patch", "propose", "submit")
READ_ALLOW = ("configs/", "docs/", "benchmarks/workloads/", "snugpy_build/", "scripts/", "README.md",
              "sources/cpython-3.14.9/configure.ac", "sources/cpython-3.14.9/Makefile.pre.in",
              "sources/cpython-3.14.9/Modules/", "sources/cpython-3.14.9/Python/", "sources/cpython-3.14.9/Objects/",
              "sources/cpython-3.14.9/Include/", "sources/cpython-3.14.9/Misc/NEWS.d/")
# denied by path COMPONENT (case-insensitive), not by substring: `Modules/_pickle.c` or a file called `protocols.py` stays
# readable, while any component named like the held-out kit, the protocol, VCS/secret/cache dirs or run state is blocked
READ_DENY_EXACT = frozenset({"protocol", ".git", ".tmp", ".cache", "results", "run_state"})
READ_DENY_PREFIX = ("heldout", "held-out", "held_out", ".env")
MAX_READ = 6000
_FENCE = re.compile(r"```tool\s*\n(.*?)```", re.S)


def parse_tool(text: str) -> tuple[str, dict] | None:
    for m in _FENCE.finditer(text or ""):
        try:
            j = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(j, dict) and j.get("tool") in TOOLS and isinstance(j.get("args", {}), dict):
            return j["tool"], j.get("args", {})
    return None


def read_allowed(rel: str) -> bool:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts or "\x00" in rel:
        return False
    for part in Path(rel).parts:
        low = part.lower()
        if low in READ_DENY_EXACT or low.startswith(READ_DENY_PREFIX):
            return False
    return any(rel == a or rel.startswith(a) for a in READ_ALLOW)


class SnugTools:
    def __init__(self, base: str | Path | None, store: EvidenceStore, ns: str, readable: list[str], agent: str,
                 allow_negatives: bool = True, share_claims: bool = True, max_proposals: int = 2,
                 allowed_families: tuple | None = None):
        self.base = Path(base).resolve() if base else None
        self.store, self.ns, self.readable, self.agent = store, ns, readable, agent
        self.allow_negatives, self.share_claims, self.max_proposals = allow_negatives, share_claims, max_proposals
        self.patches: dict[str, str] = {}
        self.proposals: list[dict] = []
        self.dups: list[dict] = []
        self.rejected: list[dict] = []
        self.submitted = False
        self.allowed_families = tuple(allowed_families) if allowed_families else None

    def call(self, name: str, args: dict) -> str:
        """Never raises: an agent-supplied bad argument, missing file or permission error is returned as text."""
        try:
            fn = getattr(self, "_t_" + str(name), None)
            if fn is None:
                return "error: unknown tool"
            return str(fn(**args))[:MAX_READ]
        except TypeError as e:
            return f"error: bad arguments ({e})"[:200]
        except Exception as e:  # noqa: BLE001 - tool surface must not crash the agent loop
            return f"error: tool failed ({type(e).__name__})"

    def _t_list(self, path: str = "") -> str:
        if self.base is None:
            return "error: no base"
        rel = path.strip("/")
        if rel and not (read_allowed(rel + "/x") or read_allowed(rel)):
            return "error: path not readable"
        d = (self.base / rel).resolve()
        if self.base not in d.parents and d != self.base:
            return "error: path not readable"
        names = []
        for p in sorted(d.iterdir()) if d.is_dir() else []:
            r = str(p.relative_to(self.base)) + ("/" if p.is_dir() else "")
            if read_allowed(r) or (p.is_dir() and any(a.startswith(r) for a in READ_ALLOW)):
                names.append(r)
        return "\n".join(names[:200]) or "(empty)"

    def _t_read_file(self, path: str) -> str:
        if self.base is None or not read_allowed(path):
            return "error: path not readable"
        p = (self.base / path).resolve()
        if self.base not in p.parents or not p.is_file() or not read_allowed(str(p.relative_to(self.base))):
            return "error: path not readable"  # symlinks must resolve to an allowed path too
        return p.read_text(errors="replace")

    def _t_read_evidence(self, family: str | None = None) -> str:
        text, _ = self.store.digest(self.readable, family=family, allow_negatives=self.allow_negatives)
        return text or "(no evidence yet)"

    def _t_write_patch(self, name: str, diff: str) -> str:
        if not re.fullmatch(r"[a-z0-9_-]{1,24}", name or ""):
            return "error: bad patch name"
        if len(diff) > 60000:
            return "error: patch too large"
        self.patches[name] = diff
        return f"stored patch {name} ({len(diff)} bytes)"

    def _t_propose(self, family: str, description: str, config_delta: dict | None = None, patch_ref: str = "",
                   expected_effect: dict | None = None, risk: str = "medium") -> str:
        if self.allowed_families and family not in self.allowed_families:
            return f"error: family {family} is not allowed in this tier; use one of {', '.join(self.allowed_families)}"
        if len(self.proposals) >= self.max_proposals:
            return "error: proposal limit reached; call submit"
        member = Hypothesis(family, description, config_delta or {}, self.patches.get(patch_ref, ""),
                            expected_effect or {}, risk).to_json()
        ok, why = t0_check(Hypothesis.from_json(member))
        h = hypothesis_hash(member)
        if not ok:
            self.rejected.append({"hash": h, "why": why})
            return f"rejected by T0: {why}"
        won, owner = self.store.claim(self.ns, h, self.agent)
        if not won:
            self.dups.append({"hash": h, "owner": owner})
            return f"already claimed by {owner} (hash {h}); propose something else"
        self.proposals.append({"hash": h, "member": member})
        return f"accepted {h}; queued for the oracle"

    def _t_submit(self) -> str:
        self.submitted = True
        return "submitted"
