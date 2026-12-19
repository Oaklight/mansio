#!/usr/bin/env python3
"""Onboarding helper for the Mansio skill (Python standard library only).

Subcommands:
  detect         report installed runtimes, binaries and connection variables
  install        run ``mansio-agent install`` for a runtime, then doctor --json
  skill-install  copy this skill into a Claude Code skills directory
  check          verify MANSIO_URL / MANSIO_USER_ID / MANSIO_TOKEN
  smoke          ensure the self namespace, then publish and read back on self:<user>/notebook
  register       (operator) create a user id and its first token via the admin API
  channel        create a stream from a full <namespace>/<stream> address

Every subcommand that can fail prints one JSON object (``--json`` on
``check``) or a compact text line, and exits non-zero on failure.  Paths use
``pathlib`` and ``shutil``, so the script runs on Linux, macOS and Windows.
The token is never printed, never read from argv, and env files are parsed
here instead of being sourced by a POSIX shell.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
CHANNEL_RE = re.compile(r"^(?:project|tenant|self):[^:/\s]+/[^:/\s]+$")
_ENV_NAMES = ("MANSIO_URL", "MANSIO_USER_ID", "MANSIO_TOKEN")
_RUNTIME_CONFIGS = {
    "claude-code": Path(".claude") / "settings.json",
    "codex": Path(".codex") / "config.toml",
}


def _emit(payload: dict, code: int = 1) -> int:
    """Print *payload* as JSON and return *code*."""
    print(json.dumps(payload, sort_keys=True))
    return code


def _load_env_file(path: str | None) -> None:
    """Read KEY=VALUE lines into the environment (existing values win)."""
    if not path:
        return
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        sys.exit(f"cannot read env file {path}: {exc}")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip("\"'")
        if name and name not in os.environ:
            os.environ[name] = value


def _env() -> tuple[str, str, str]:
    url = os.environ.get("MANSIO_URL", "").rstrip("/")
    user = os.environ.get("MANSIO_USER_ID", "")
    token = os.environ.get("MANSIO_TOKEN", "")
    missing = [n for n, v in zip(_ENV_NAMES, (url, user, token), strict=True) if not v]
    if missing:
        sys.exit(f"missing environment: {', '.join(missing)}")
    return url, user, token


def _call(opener, method: str, url: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with opener.open(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": raw.decode(errors="replace")[:200]}
    except urllib.error.URLError as exc:
        sys.exit(f"cannot reach {url}: {exc.reason}")


def _error_text(body: dict) -> str:
    return str(body.get("message") or body.get("error") or body)


def cmd_detect(_: argparse.Namespace) -> int:
    home = Path.home()
    runtimes = []
    for name, rel in _RUNTIME_CONFIGS.items():
        user_config = home / rel
        project_config = Path.cwd() / rel
        runtimes.append(
            {
                "name": name,
                "user_config": str(user_config),
                "user_installed": user_config.is_file(),
                "project_config": str(project_config),
                "project_installed": project_config.is_file(),
            }
        )
    payload = {
        "ok": shutil.which("mansio-agent") is not None,
        "binaries": {
            name: shutil.which(name)
            for name in ("mansio", "mansio-client", "mansio-mcp", "mansio-agent")
        },
        "runtimes": runtimes,
        "env": {name: bool(os.environ.get(name)) for name in _ENV_NAMES},
        "platform": sys.platform,
    }
    return _emit(payload, 0)


def _redact(text: str) -> str:
    """Remove the active token from captured output."""
    token = os.environ.get("MANSIO_TOKEN", "")
    return text.replace(token, "***") if token else text


def _run_agent(command: list[str], env: dict[str, str]) -> dict:
    """Run ``mansio-agent`` and return a JSON-able result (no secrets echoed)."""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed binary, list argv, no shell
            command, capture_output=True, text=True, timeout=180, env=env, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "returncode": None, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": _redact(proc.stdout.strip()[-4000:]),
        "stderr": _redact(proc.stderr.strip()[-2000:]),
    }


def cmd_install(args: argparse.Namespace) -> int:
    agent = shutil.which("mansio-agent")
    if agent is None:
        return _emit(
            {
                "ok": False,
                "step": "find mansio-agent",
                "fix": "pip install mansio-client  (or pipx install mansio-client)",
            },
            2,
        )
    user_id = args.user_id or os.environ.get("MANSIO_USER_ID", "")
    if not user_id:
        return _emit({"ok": False, "step": "id", "fix": "pass --id or set MANSIO_USER_ID"}, 2)
    if not USER_ID_RE.match(user_id):
        return _emit({"ok": False, "step": "id", "detail": user_id, "fix": USER_ID_RE.pattern}, 2)
    command = [agent, "install", args.runtime, "--scope", args.scope, "--id", user_id]
    url = args.url or os.environ.get("MANSIO_URL")
    if url:
        command += ["--url", url]
    if args.no_wake:
        command.append("--no-wake")
    if args.dry_run:
        command.append("--dry-run")
    env = dict(os.environ)
    install = _run_agent(command, env)
    doctor = _run_agent([agent, "doctor", args.runtime, "--json"], env)
    try:
        doctor_data = json.loads(doctor.get("stdout", "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        doctor_data = None
    payload = {
        "ok": install["ok"] and (doctor_data or {}).get("ok", False),
        "install": install,
        "doctor": doctor_data if doctor_data is not None else doctor,
        "next": [
            "restart the runtime so it loads the MCP server",
            "Codex only: review the installed hook with /hooks before it runs",
        ],
    }
    return _emit(payload, 0 if payload["ok"] else 1)


def cmd_skill_install(args: argparse.Namespace) -> int:
    source = Path(__file__).resolve().parent.parent
    dest = Path(args.dest).expanduser() if args.dest else None
    if dest is None:
        base = Path.cwd() if args.project else Path.home()
        dest = base / ".claude" / "skills" / "mansio"
    if dest.exists() and not args.force:
        return _emit(
            {
                "ok": False,
                "step": "copy skill",
                "detail": str(dest),
                "fix": "re-run with --force to overwrite",
            },
            1,
        )
    try:
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / "SKILL.md", dest / "SKILL.md")
        scripts = dest / "scripts"
        scripts.mkdir(exist_ok=True)
        shutil.copy2(source / "scripts" / "mansio_onboard.py", scripts / "mansio_onboard.py")
    except OSError as exc:
        return _emit({"ok": False, "step": "copy skill", "error": str(exc)}, 1)
    return _emit({"ok": True, "dest": str(dest)}, 0)


def cmd_check(args: argparse.Namespace) -> int:
    url, user, token = _env()
    results: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        results.append({"name": name, "ok": ok, "detail": detail})

    if not USER_ID_RE.match(user):
        add("user id", False, f"{user!r} does not match {USER_ID_RE.pattern}")
    else:
        add("user id", True, user)

    opener = urllib.request.build_opener()
    if all(r["ok"] for r in results):
        status, body = _call(opener, "GET", f"{url}/v1/channels", token)
        add("reachable", status == 200, f"GET /v1/channels -> {status}")
        if status not in (200,):
            add("detail", False, _error_text(body))
        else:
            status, body = _call(
                opener, "POST", f"{url}/v1/presence/heartbeat", token, {"user_id": user}
            )
            if status in (200, 201, 204):
                add("heartbeat", True, user)
                add("token/id binding", True, f"token acts as {user!r}")
            elif status == 403:
                add(
                    "token/id binding",
                    False,
                    f"token is not bound to {user!r}: {_error_text(body)}",
                )
            else:
                add("heartbeat", False, f"POST /v1/presence/heartbeat -> {status}")
    ok = all(r["ok"] for r in results)
    if args.json:
        return _emit({"ok": ok, "checks": results}, 0 if ok else 1)
    for item in results:
        print(f"{'OK' if item['ok'] else 'FAIL'} {item['name']}: {item['detail']}")
    return 0 if ok else 1


def cmd_smoke(_: argparse.Namespace) -> int:
    url, user, token = _env()
    opener = urllib.request.build_opener()
    results = []
    channel = f"self:{user}/notebook"

    status, body = _call(opener, "POST", f"{url}/v1/namespaces", token, {"template": "self"})
    namespace_ok = status in (200, 201, 409)
    results.append(
        {
            "name": "ensure self namespace",
            "ok": namespace_ok,
            "detail": (
                f"self:{user} ready (POST /v1/namespaces -> {status})"
                if namespace_ok
                else f"POST /v1/namespaces -> {status}: {_error_text(body)}"
            ),
        }
    )

    if namespace_ok:
        payload_text = f"mansio skill smoke {os.getpid()}"
        status, body = _call(
            opener,
            "POST",
            f"{url}/v1/publish",
            token,
            {"channel": channel, "sender": user, "msg_type": "note", "payload": payload_text},
        )
        message_id = body.get("message_id") if status in (200, 201) else None
        results.append(
            {
                "name": "publish note",
                "ok": message_id is not None,
                "detail": message_id or f"POST /v1/publish -> {status}: {_error_text(body)}",
            }
        )
        if message_id:
            query = urllib.parse.urlencode({"channel": channel, "limit": 20, "order": "newest"})
            status, body = _call(opener, "GET", f"{url}/v1/query?{query}", token)
            found = any(
                (m.get("id") or m.get("message_id")) == message_id
                for m in (body.get("messages") or [])
            )
            results.append(
                {
                    "name": "read back",
                    "ok": status == 200 and found,
                    "detail": (
                        f"{message_id} {'seen' if found else 'not seen'} "
                        f"(GET /v1/query -> {status})"
                    ),
                }
            )
    ok = all(r["ok"] for r in results)
    return _emit({"ok": ok, "checks": results}, 0 if ok else 1)


def cmd_register(args: argparse.Namespace) -> int:
    if not USER_ID_RE.match(args.user_id):
        sys.exit(f"user id must match {USER_ID_RE.pattern}")
    url = (args.url or os.environ.get("MANSIO_URL", "")).rstrip("/")
    if not url:
        sys.exit("pass --url or set MANSIO_URL (the admin port, not the API port)")
    password = os.environ.get("MANSIO_ADMIN_PASSWORD") or getpass.getpass("admin password: ")
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    status, body = _call(opener, "POST", f"{url}/api/login", body={"password": password})
    if status != 200:
        sys.exit(f"admin login failed ({status}): {_error_text(body)}")
    status, body = _call(
        opener, "POST", f"{url}/api/users", body={"user_id": args.user_id, "label": args.label}
    )
    if status == 409:
        sys.exit(f"{args.user_id} already exists; ask the operator to issue another token for it")
    if status != 201:
        sys.exit(f"register failed ({status}): {_error_text(body)}")
    token = body["token"]["token"]
    path = (
        Path(args.out).expanduser()
        if args.out
        else Path.home() / ".config" / "mansio" / f"{args.user_id}.env"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        sys.exit(f"refusing to overwrite {path}; remove it or pass --out")
    with path.open("x", encoding="utf-8") as fh:
        fh.write(
            f"MANSIO_URL={args.api_url or url}\nMANSIO_USER_ID={args.user_id}\nMANSIO_TOKEN={token}\n"
        )
    with contextlib.suppress(OSError):  # honoured on POSIX; a no-op on Windows
        path.chmod(0o600)
    print(f"registered {args.user_id}; credentials in {path}")
    print(f"load it with: python3 {Path(__file__).name} check --env-file {path}")
    return 0


def cmd_channel(args: argparse.Namespace) -> int:
    if not CHANNEL_RE.match(args.name):
        sys.exit(
            "invalid channel address; expected <namespace>/<stream>, e.g. "
            "project:mansio/tasks or self:<user>/notebook"
        )
    url, user, token = _env()
    opener = urllib.request.build_opener()
    quoted = urllib.parse.quote(args.name, safe="")
    status, _ = _call(opener, "GET", f"{url}/v1/channels/{quoted}/meta", token)
    if status == 200:
        print(f"{args.name} already exists")
        return 0
    body = {"name": args.name, "owner": user, "visibility": args.visibility}
    status, resp = _call(opener, "POST", f"{url}/v1/channels", token, body)
    if status in (200, 201):
        print(f"created {args.name} ({args.visibility})")
        return 0
    print(f"FAIL {status}: {_error_text(resp)}")
    return 1


def _env_parent(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--env-file", default=None, help="read KEY=VALUE lines (existing env wins)")


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("detect").set_defaults(fn=cmd_detect)

    i = sub.add_parser("install")
    i.add_argument("runtime", choices=sorted(_RUNTIME_CONFIGS))
    i.add_argument("--id", dest="user_id", default=None, help="agent id (or MANSIO_USER_ID)")
    i.add_argument("--scope", choices=["project", "user"], default="project")
    i.add_argument("--url", default=None, help="server URL (or MANSIO_URL)")
    i.add_argument("--no-wake", action="store_true", help="skip the runtime's Stop wake hook")
    i.add_argument("--dry-run", action="store_true", help="print the diff; write nothing")
    _env_parent(i)
    i.set_defaults(fn=cmd_install)

    s = sub.add_parser("skill-install")
    s.add_argument("--dest", default=None, help="skills directory for this skill")
    s.add_argument("--project", action="store_true", help="install into ./.claude/skills")
    s.add_argument("--force", action="store_true", help="overwrite an existing install")
    s.set_defaults(fn=cmd_skill_install)

    c = sub.add_parser("check")
    c.add_argument("--json", action="store_true", help="print one JSON object")
    _env_parent(c)
    c.set_defaults(fn=cmd_check)

    m = sub.add_parser("smoke")
    _env_parent(m)
    m.set_defaults(fn=cmd_smoke)

    r = sub.add_parser("register")
    r.add_argument("user_id")
    r.add_argument("--url", help="admin base URL (default MANSIO_URL)")
    r.add_argument("--api-url", help="API URL written to the env file (default: same as --url)")
    r.add_argument("--label", default="skill onboarding")
    r.add_argument("--out", help="env file path (default ~/.config/mansio/<user>.env)")
    r.set_defaults(fn=cmd_register)

    ch = sub.add_parser("channel")
    ch.add_argument("name", help="Full stream address, e.g. project:mansio/tasks")
    ch.add_argument("--visibility", choices=["public", "private"], default="public")
    _env_parent(ch)
    ch.set_defaults(fn=cmd_channel)

    args = p.parse_args()
    _load_env_file(getattr(args, "env_file", None))
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
