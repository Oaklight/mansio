#!/usr/bin/env python3
"""Small dependency-free tracked-file secret scan for CI.

Scans all git-tracked files (and optionally an environment secret value) for
common credential patterns. Prints only file/line/pattern category, never the
matched value. Exits 1 on any finding.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "aws-access-key": re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
    "github-token": re.compile(
        r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"
    ),
    "openai-like-key": re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"),
    "slack-token": re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}"),
    "google-api-key": re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9])"),
    "bearer-token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
    "jwt": re.compile(
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    ),
    "credential-assignment": re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"
        r"(?:api[_-]?key|secret[_-]?key|secret|password|token|access[_-]?key)"
        r"(?![A-Za-z0-9_])"
        r"\s*[:=]\s*['\"][A-Za-z0-9._/+=-]{10,}['\"]"
    ),
    "unquoted-credential-assignment": re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"
        r"(?:api[_-]?key|secret[_-]?key|secret|token|access[_-]?key)"
        r"(?![A-Za-z0-9_])"
        r"\s*[:=]\s*"
        r"(?!(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|"
        r"stored_hash|stored_token|none|null|true|false)\s*(?:$|[,;}\]]))"
        r"[A-Za-z0-9./+=-]{8,}(?=\s*(?:#|$)|[,;}\]])"
    ),
    "password-assignment": re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:password|passwd|pwd)(?![A-Za-z0-9_])\s*[:=]\s*"
        r"(?:['\"][^'\"]{6,}['\"]|"
        r"(?!(?:password|passwd|pwd|secret|none|null|true|false)\s*(?:$|[,;}\]]))"
        r"[A-Za-z0-9._/+-]{6,}(?=\s*(?:#|$)|[,;}\]]))"
    ),
}


def tracked_files(root: Path) -> list[Path]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "-z"],
            stderr=subprocess.DEVNULL,
        )
        return [root / p.decode("utf-8") for p in out.split(b"\0") if p]
    except (subprocess.SubprocessError, OSError):
        return sorted(
            p
            for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts
        )


def scan_text(text: str) -> list[tuple[int, str]]:
    findings: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append((lineno, name))
    return findings


def scan_files(root: Path) -> list[str]:
    findings: list[str] = []
    for path in tracked_files(root):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, name in scan_text(text):
            rel = path.relative_to(root)
            findings.append(f"{rel}:{lineno}: {name}")
    return findings


def scan_env_values(root: Path, env_names: Sequence[str]) -> list[str]:
    findings: list[str] = []
    values = [
        (name, os.environ.get(name, "").strip())
        for name in env_names
        if len(os.environ.get(name, "").strip()) >= 8
    ]
    if not values:
        return findings
    for path in tracked_files(root):
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        for name, value in values:
            if value.encode("utf-8") in data:
                rel = path.relative_to(root)
                findings.append(f"{rel}: contains value of {name}")
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = ROOT
    deny_env: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--deny-env" and i + 1 < len(args):
            deny_env.append(args[i + 1])
            i += 2
        else:
            root = Path(args[i]).resolve()
            i += 1
    findings = scan_files(root) + scan_env_values(root, deny_env)
    if findings:
        for finding in findings:
            print(f"ERROR: possible secret: {finding}", file=sys.stderr)
        print(f"secret scan FAILED ({len(findings)} findings)", file=sys.stderr)
        return 1
    print(f"secret scan OK ({len(tracked_files(root))} tracked files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
