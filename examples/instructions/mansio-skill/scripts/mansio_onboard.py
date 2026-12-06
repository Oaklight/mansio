#!/usr/bin/env python3
"""Onboarding helper for the Mansio skill (stdlib only).

Subcommands:
  check     verify MANSIO_URL / MANSIO_USER_ID / MANSIO_TOKEN against the server
  register  (operator) create a user id and its first token via the admin API
  channel   create a channel if it does not exist yet

The token is never printed to the terminal and never taken from argv.
``register`` writes it to a 0600 env file; ``check`` and ``channel`` read the
three variables from the environment.
"""

from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
CHANNEL_RE = re.compile(r"^[^\s/]{1,128}$")  # the server applies the full rule


def _env() -> tuple[str, str, str]:
    url = os.environ.get("MANSIO_URL", "").rstrip("/")
    user = os.environ.get("MANSIO_USER_ID", "")
    token = os.environ.get("MANSIO_TOKEN", "")
    missing = [
        n
        for n, v in (("MANSIO_URL", url), ("MANSIO_USER_ID", user), ("MANSIO_TOKEN", token))
        if not v
    ]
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


def cmd_check(_: argparse.Namespace) -> int:
    url, user, token = _env()
    if not USER_ID_RE.match(user):
        print(f"FAIL user id {user!r} does not match {USER_ID_RE.pattern}")
        return 1
    opener = urllib.request.build_opener()
    status, body = _call(opener, "GET", f"{url}/v1/channels", token)
    if status == 401:
        print("FAIL token rejected (401)")
        return 1
    if status == 403:
        print(f"FAIL forbidden (403): {body.get('error', body)}")
        return 1
    if status != 200:
        print(f"FAIL GET /v1/channels -> {status}")
        return 1
    status, body = _call(opener, "POST", f"{url}/v1/presence/heartbeat", token, {"user_id": user})
    if status == 403:
        print(
            f"FAIL token is not bound to {user!r}: {body.get('message') or body.get('error') or body}"
        )
        return 1
    if status not in (200, 201, 204):
        print(f"FAIL POST /v1/presence/heartbeat -> {status}")
        return 1
    print(f"OK {url} accepts {user} (token bound to this id)")
    return 0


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
        sys.exit(f"admin login failed ({status}): {body.get('error', body)}")
    status, body = _call(
        opener, "POST", f"{url}/api/users", body={"user_id": args.user_id, "label": args.label}
    )
    if status == 409:
        sys.exit(f"{args.user_id} already exists; ask the operator to issue another token for it")
    if status != 201:
        sys.exit(f"register failed ({status}): {body.get('message') or body.get('error') or body}")
    token = body["token"]["token"]
    path = os.path.expanduser(args.out or f"~/.config/mansio/{args.user_id}.env")
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(
            f"MANSIO_URL={args.api_url or url}\nMANSIO_USER_ID={args.user_id}\nMANSIO_TOKEN={token}\n"
        )
    print(f"registered {args.user_id}; credentials in {path} (mode 600)")
    print("load them with: set -a; . " + path + "; set +a")
    return 0


def cmd_channel(args: argparse.Namespace) -> int:
    if not CHANNEL_RE.match(args.name):
        sys.exit("invalid channel name")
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
    print(f"FAIL {status}: {resp.get('message') or resp.get('error') or resp}")
    return 1


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    r = sub.add_parser("register")
    r.add_argument("user_id")
    r.add_argument("--url", help="admin base URL (default MANSIO_URL)")
    r.add_argument("--api-url", help="API URL written to the env file (default: same as --url)")
    r.add_argument("--label", default="skill onboarding")
    r.add_argument("--out", help="env file path (default ~/.config/mansio/<user>.env)")
    r.set_defaults(fn=cmd_register)
    c = sub.add_parser("channel")
    c.add_argument("name")
    c.add_argument("--visibility", choices=["public", "private"], default="public")
    c.set_defaults(fn=cmd_channel)
    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
