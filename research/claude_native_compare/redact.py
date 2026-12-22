#!/usr/bin/env python3
"""Deterministic transcript redaction before committing raw run artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scripts.scan_secrets import PATTERNS as SECRET_PATTERNS

HOME_PATTERN = re.compile(rf"(?:{re.escape(str(Path.home()))})")
REMOTE_HOME_PATTERN = re.compile(r"(?<![A-Za-z0-9_])/root/")
SOCKET_PATTERN = re.compile(r"(?:uds:|/run/user/\d+/cc-socks/)[^\s\"'\\]+")
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ENV_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:MANSIO_TOKEN|MANSIO_USER_ID|MANSIO_ROSETTA_API_KEY|ROSETTA_API_KEY|"
    r"ANTHROPIC_API_KEY|GITHUB_TOKEN|GH_TOKEN)\s*[:=]\s*[^\s,;\"']+"
)
LISTAGENTS_PLACEHOLDER = "[REDACTED: unrelated local sessions/agents list]"


def sanitize_text(text: str, counts: dict[str, int] | None = None) -> str:
    counts = counts if counts is not None else {}

    def _count(key: str, n: int = 1) -> None:
        counts[key] = counts.get(key, 0) + n

    text, n = HOME_PATTERN.subn("$HOME", text)
    if n:
        _count("home_paths", n)
    text, n = REMOTE_HOME_PATTERN.subn("$HOME/", text)
    if n:
        _count("remote_home_paths", n)
    text, n = SOCKET_PATTERN.subn("[REDACTED_SOCKET]", text)
    if n:
        _count("sockets", n)
    text, n = EMAIL_PATTERN.subn("[REDACTED_EMAIL]", text)
    if n:
        _count("emails", n)
    text, n = ENV_SECRET_PATTERN.subn("[REDACTED_ENV_SECRET]", text)
    if n:
        _count("env_secrets", n)
    for name, pattern in SECRET_PATTERNS.items():
        text, n = pattern.subn(f"[REDACTED_SECRET:{name}]", text)
        if n:
            _count(f"secret_{name}", n)
    return text


def _sanitize_jsonl(path: Path, counts: dict[str, int]) -> str:
    listagents_ids: set[str] = set()
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    parsed: list[dict[str, Any] | None] = []
    for line in raw_lines:
        if not line.strip():
            parsed.append(None)
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            parsed.append({"__raw__": line})
            continue
        parsed.append(obj if isinstance(obj, dict) else {"__value__": obj})
    for obj in parsed:
        if not obj:
            continue
        message = obj.get("message")
        compact = json.dumps(message, ensure_ascii=False) if message is not None else ""
        if "'name': 'ListAgents'" in compact or '"name": "ListAgents"' in compact:
            content = (message or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "ListAgents":
                        if isinstance(block.get("id"), str):
                            listagents_ids.add(block["id"])
        if listagents_ids and message is not None:
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_result"
                        and block.get("tool_use_id") in listagents_ids
                    ):
                        block["content"] = LISTAGENTS_PLACEHOLDER
                        counts["listagents_results"] = counts.get("listagents_results", 0) + 1

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return sanitize_text(value, counts)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        return value

    out_lines: list[str] = []
    for obj in parsed:
        if obj is None:
            continue
        if "__raw__" in obj:
            out_lines.append(sanitize_text(str(obj["__raw__"]), counts))
        elif "__value__" in obj:
            out_lines.append(json.dumps(clean(obj["__value__"]), ensure_ascii=False))
        else:
            out_lines.append(json.dumps(clean(obj), ensure_ascii=False))
    return "\n".join(out_lines) + ("\n" if out_lines else "")


def _sanitize_file(src: Path, dst: Path, counts: dict[str, int]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix == ".jsonl":
        dst.write_text(_sanitize_jsonl(src, counts), encoding="utf-8")
    elif src.suffix == ".json":
        try:
            obj = json.loads(src.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            dst.write_text(sanitize_text(src.read_text(encoding="utf-8", errors="replace"), counts), encoding="utf-8")
            return
        def clean(value: Any) -> Any:
            if isinstance(value, str):
                return sanitize_text(value, counts)
            if isinstance(value, list):
                return [clean(v) for v in value]
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items()}
            return value
        dst.write_text(json.dumps(clean(obj), indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    else:
        try:
            text = src.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            dst.write_bytes(src.read_bytes())
            return
        dst.write_text(sanitize_text(text, counts), encoding="utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _display_path(path: Path) -> str:
    """Return a repository-relative or $HOME-relative display path."""
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(Path.cwd().resolve()))
    except ValueError:
        pass
    home = Path.home().resolve()
    try:
        return "$HOME/" + str(resolved.relative_to(home))
    except ValueError:
        return str(resolved)


def redact_tree(raw_dir: Path, out_dir: Path, manifest_path: Path) -> dict[str, Any]:
    raw_dir = raw_dir.resolve()
    out_dir = out_dir.resolve()
    entries: list[dict[str, Any]] = []
    total_counts: dict[str, int] = {}
    for src in sorted(raw_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(raw_dir)
        dst = out_dir / rel
        counts: dict[str, int] = {}
        _sanitize_file(src, dst, counts)
        for k, v in counts.items():
            total_counts[k] = total_counts.get(k, 0) + v
        entries.append(
            {
                "path": str(rel),
                "original_sha256": _sha256(src),
                "sanitized_sha256": _sha256(dst),
                "redactions": counts,
            }
        )
    manifest = {
        "rules": [
            "sanitize_text: replace home directory with $HOME",
            "sanitize_text: replace remote /root/ home paths with $HOME/",
            "redact sockets (uds:/run/user/*/cc-socks)",
            "redact emails",
            "redact env secret assignments and scan_secrets patterns",
            "replace ListAgents tool results with placeholder",
        ],
        "raw_dir": _display_path(raw_dir),
        "sanitized_dir": _display_path(out_dir),
        "counts": total_counts,
        "files": entries,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--manifest", required=True)
    args = parser.parse_args(argv)
    manifest = redact_tree(Path(args.raw_dir), Path(args.out_dir), Path(args.manifest))
    print(json.dumps({"files": len(manifest["files"]), "counts": manifest["counts"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
