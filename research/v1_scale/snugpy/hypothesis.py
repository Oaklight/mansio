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

# -- T0 whitelists (protocol 4, T0): every token a hypothesis can put on a compiler/linker/configure command line, and every
# path a patch can touch, must match an explicit pattern. Anything else is rejected before it reaches a build.
_FLAG = r"[A-Za-z0-9_=+.,:-]"
_CFLAG_OK = re.compile(r"^-(?:O(?:[0-3sz]|fast|g)|f[a-z0-9]%s*|m[a-z0-9]%s*|W[a-z0-9]%s*|D[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.+-]*)?"
                       r"|U[A-Za-z_][A-Za-z0-9_]*|g[a-z0-9=]*|std=[a-z0-9+]+)$" % (_FLAG, _FLAG, _FLAG))
_CFLAG_BAD = re.compile(r"^-f(?:plugin|use-ld|sanitize|profile-(?:generate|use)|prefix-map|file-prefix-map|debug-prefix-map)"
                        r"|^-fno-(?:integrated-as)$|plugin|wrapper|specs=|@|^-Wp,|^-Wa,|^-Wl,")
_LDFLAG_OK = re.compile(r"^(?:-Wl,%s+|-flto(?:=[a-z0-9]+)?|-fno-lto|-fuse-ld=(?:lld|gold|bfd)|-no-pie|-pie|-static-pie|-O[0-3sz]"
                        r"|-fno-[a-z-]+|-fvisibility=[a-z]+)$" % _FLAG)
_LDFLAG_BAD = re.compile(r"rpath|dynamic-linker|plugin|wrapper|--(?:sysroot|version-script|script)|-T|@|-Wl,-(?:L|l|y|R)|-Wl,--defsym"
                         r"|-Wl,--(?:library|undefined-version)|-Wl,-?-?Map|-Wl,(?:-o\b|--output|--dependency-file|--print-map|--reproduce|--cref"
                         r"|--thinlto-cache-dir|--save-temps)|\.\.|/")
_CONF_OK = re.compile(r"^--(?:enable|disable|with|without)-[a-z0-9][a-z0-9-]*(?:=[A-Za-z0-9_.,+-]+)?$")
_PATCH_ROOTS = ("Python/", "Objects/", "Modules/", "Include/", "Parser/", "Programs/", "Lib/", "configure.ac",
                "Makefile.pre.in", "pyconfig.h.in")
_PATCH_BAD_LINES = re.compile(r"^(?:GIT binary patch|Binary files |new file mode 120000|new mode 120000|old mode 120000|"
                              r"rename (?:from|to) |copy (?:from|to) |similarity index |\*\*\* |index \S+ 120000)", re.M)
_PATCH_INDEX_BAD = re.compile(r"^Index: *(?:/|\S*\.\.|\S*\\)", re.M)
# files whose change would weaken or bypass the compatibility gate itself, or run code at every interpreter start
_GATE_TOOLING = re.compile(r"^Lib/(?:unittest/|test|doctest\.py$|site\.py$|sitecustomize|usercustomize|idlelib/idle_test/|"
                           r"lib2to3/tests/|regrtest)")


def _tokens(vals: list[str]) -> list[str]:
    return [t for v in vals for t in v.split()]


def _whitelist_check(h: "Hypothesis") -> str | None:
    d = h.config_delta
    for key in ("cflags_add", "cxxflags_add"):
        for t in _tokens(d.get(key, [])):
            if not _CFLAG_OK.match(t) or _CFLAG_BAD.search(t) or ".." in t or "/" in t:
                return "t0:flag_not_whitelisted"
    for t in _tokens(d.get("ldflags_add", [])):
        if not _LDFLAG_OK.match(t) or _LDFLAG_BAD.search(t):
            return "t0:ldflag_not_whitelisted"
    for key in ("cflags_remove", "cxxflags_remove", "ldflags_remove"):
        for t in _tokens(d.get(key, [])):
            if not re.fullmatch(r"-[A-Za-z0-9_=+.,:/@-]+", t):
                return "t0:flag_remove_malformed"
    for key in ("configure_add", "configure_remove"):
        for opt in d.get(key, []):
            if not _CONF_OK.match(opt):
                return "t0:configure_not_whitelisted"
    return None


def _patch_check(patch: str) -> str | None:
    if "\x00" in patch:
        return "t0:patch_nul"
    if _PATCH_BAD_LINES.search(patch):
        return "t0:patch_binary_symlink_or_rename"
    if _PATCH_INDEX_BAD.search(patch):
        return "t0:patch_bad_index_path"
    files = re.findall(r"^(?:---|\+\+\+) (\S+)", patch, re.M)
    if not files:
        return "t0:patch_no_files"
    for f in files:
        if f == "/dev/null":
            continue
        if not f.startswith(("a/", "b/")):
            return "t0:patch_bad_path"
        rel = f[2:]
        if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel or not rel.startswith(_PATCH_ROOTS):
            return "t0:patch_path_not_whitelisted"
        if _GATE_TOOLING.match(rel):
            return "t0:test_edit" if rel.startswith(("Lib/test", "Lib/idlelib/idle_test/", "Lib/lib2to3/tests/")) \
                else "t0:patch_gate_tooling"
    for m in re.findall(r"^diff --git a/(\S+) b/(\S+)", patch, re.M):
        if any(".." in x.split("/") or x.startswith("/") or not x.startswith(_PATCH_ROOTS) for x in m):
            return "t0:patch_path_not_whitelisted"
        if any(_GATE_TOOLING.match(x) for x in m):
            return "t0:patch_gate_tooling"
    return None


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
    bad = _whitelist_check(h)
    if bad:
        return False, bad
    if h.patch.strip():
        bad = _patch_check(h.patch)
        if bad:
            return False, bad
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
