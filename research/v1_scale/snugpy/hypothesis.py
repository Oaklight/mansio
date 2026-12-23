"""Typed SnugPy hypothesis, canonical hash and T0 rules (protocol section 3 and 4, tier T0).

A hypothesis is a config delta on the baseline profile and/or a unified-diff patch. T0 is a free static check:
schema, allowed keys, forbidden changes (stdlib pruning, test edits, non-3.14.9, other interpreters, inference engines).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

FAMILIES = ("F1", "F2", "F3", "F4", "F5")
FAMILY_NAMES = {"F1": "compile/link flags", "F2": "configure options", "F3": "post-link/layout",
                "F4": "packaging-only", "F5": "source patch"}
BASE_VERSION = "3.14.9"
# keys allowed in config_delta per family; values are lists of strings
ALLOWED_KEYS = {
    "F1": {"cflags_add", "cflags_remove", "cxxflags_add", "cxxflags_remove", "ldflags_add", "ldflags_remove"},
    "F2": {"configure_add", "configure_remove"},
    "F3": {"post"},
    "F4": {"pack"},
    "F5": set(),
}
POST_OPS = {"strip-all", "strip-unneeded", "strip-debug", "relink-icf-all", "relink-gc-sections", "sstrip"}
PACK_OPS = {"pyc-compile", "xz-level-9e", "xz-level-6", "drop-pycache"}
RISKS = ("low", "medium", "high")

# stdlib pruning / test-removal and behaviour-changing switches are not optimisations here (plan rule 4/5)
_FORBIDDEN_CONFIGURE = re.compile(r"disable-test-modules|without-ensurepip|without-pymalloc|disable-gil|enable-gil"
                                  r"|without-freelists|with-pydebug|disable-ipv6|without-(?!doc-strings)[a-z-]+")
_FORBIDDEN_WORDS = re.compile(r"\b(pypy|micropython|pocketpy|monty|rustpython|graalpy|jython|ironpython|vllm|llama\.cpp|"
                              r"onnx|tensorrt|ggml|transformers)\b", re.I)
_PATCH_PATHS = re.compile(r"^(?:---|\+\+\+) [ab]/(\S+)", re.M)


@dataclass(frozen=True)
class Hypothesis:
    family: str
    description: str
    config_delta: dict = field(default_factory=dict)
    patch: str = ""
    expected_effect: dict = field(default_factory=dict)
    risk: str = "medium"

    @staticmethod
    def from_json(d: dict) -> "Hypothesis":
        return Hypothesis(family=str(d.get("family", "")), description=str(d.get("description", ""))[:300],
                          config_delta=d.get("config_delta") or {}, patch=str(d.get("patch") or ""),
                          expected_effect=d.get("expected_effect") or {}, risk=str(d.get("risk", "medium")))

    def to_json(self) -> dict:
        return {"family": self.family, "description": self.description, "config_delta": self.config_delta,
                "patch": self.patch, "expected_effect": self.expected_effect, "risk": self.risk}


def canonical_delta(delta: dict) -> str:
    norm = {}
    for k in sorted(delta):
        v = delta[k]
        norm[k] = sorted(set(map(str, v))) if isinstance(v, (list, tuple, set)) else v
    return json.dumps(norm, sort_keys=True, separators=(",", ":"))


def normalize_patch(patch: str) -> str:
    return "\n".join(ln.rstrip() for ln in patch.strip().splitlines())


def hypothesis_hash(h: Hypothesis | dict) -> str:
    """sha256 over canonical config_delta and normalized patch (family/description do not enter the hash)."""
    d = h.to_json() if isinstance(h, Hypothesis) else h
    raw = canonical_delta(d.get("config_delta") or {}) + "\n--patch--\n" + normalize_patch(str(d.get("patch") or ""))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def candidate_hash(member_hashes: list[str]) -> str:
    """Hash of an integrated candidate: order-independent over its members."""
    return hashlib.sha256("|".join(sorted(set(member_hashes))).encode()).hexdigest()[:16]


def t0_check(h: Hypothesis) -> tuple[bool, str]:
    """Returns (ok, reason). Reasons are stable short codes used as failure classes."""
    if h.family not in FAMILIES:
        return False, "t0:bad_family"
    if h.risk not in RISKS:
        return False, "t0:bad_risk"
    if not isinstance(h.config_delta, dict) or not isinstance(h.patch, str):
        return False, "t0:schema"
    if not h.config_delta and not h.patch.strip():
        return False, "t0:empty"
    if h.family == "F5" and not h.patch.strip():
        return False, "t0:f5_needs_patch"
    if h.family != "F5" and h.patch.strip():
        return False, "t0:patch_outside_f5"
    bad = set(h.config_delta) - ALLOWED_KEYS[h.family]
    if bad:
        return False, "t0:key_not_allowed:" + ",".join(sorted(bad))
    for k, v in h.config_delta.items():
        if not isinstance(v, list) or not all(isinstance(x, str) and 0 < len(x) <= 200 for x in v):
            return False, "t0:schema_values"
    if h.family == "F3" and not set(h.config_delta.get("post", [])) <= POST_OPS:
        return False, "t0:unknown_post_op"
    if h.family == "F4" and not set(h.config_delta.get("pack", [])) <= PACK_OPS:
        return False, "t0:unknown_pack_op"
    for opt in h.config_delta.get("configure_add", []):
        if _FORBIDDEN_CONFIGURE.search(opt):
            return False, "t0:forbidden_configure"
    blob = h.description + canonical_delta(h.config_delta) + h.patch
    if _FORBIDDEN_WORDS.search(blob):
        return False, "t0:other_interpreter_or_engine"
    if re.search(r"3\.1[0-35-9]\.\d|3\.15", blob) and BASE_VERSION not in blob:
        return False, "t0:non_3_14_9"
    for path in _PATCH_PATHS.findall(h.patch):
        if path.startswith(("Lib/test/", "Lib/idlelib/idle_test/", "tests/")) or "/test/" in path and path.startswith("Lib/"):
            return False, "t0:test_edit"
        if path.startswith(("configs/versions.toml", "configs/release-selection.toml")):
            return False, "t0:pinned_config"
    if re.search(r"^deleted file mode", h.patch, re.M) and re.search(r"^--- a/Lib/", h.patch, re.M):
        return False, "t0:stdlib_removal"
    if len(h.patch) > 60000:
        return False, "t0:patch_too_large"
    return True, "ok"
