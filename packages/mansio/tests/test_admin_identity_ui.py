"""Identity admin UI: asset serving and a live smoke of the real api.js."""

from __future__ import annotations

import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore

SMOKE = Path(__file__).resolve().parent / "js" / "live_smoke.mjs"


@pytest.fixture()
def server(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-one", account_id="acme")
    bus = Bus(backend=MemoryBackend())
    bus.heartbeat("agent-one", {"runtime": "claude", "pid": 4242, "cwd": "/work/x"})
    admin = AdminServer(bus, port=0, auth_password="secret123", token_store=store)
    info = admin.start()
    yield info.url
    admin.stop()
    bus.close()


def test_the_accounts_view_is_served_and_wired(server):
    with urllib.request.urlopen(f"{server}/assets/views/accounts.js", timeout=5) as resp:
        assert resp.status == 200 and "javascript" in resp.headers["Content-Type"]
        source = resp.read().decode()
        assert "validateNewAccount" in source and "Delete account" in source
        assert "rotateAccountKey" in source
    with urllib.request.urlopen(f"{server}/assets/app.js", timeout=5) as resp:
        app = resp.read().decode()
    assert "views/accounts.js" in app
    assert "'admin-users'" not in app
    assert "{ name: 'users', label: 'Users'" in app


def test_the_retired_admin_users_view_is_not_served(server):
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(f"{server}/assets/views/admin_users.js", timeout=5)
    assert failure.value.code == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_live_smoke_through_the_real_api_client(server):
    result = subprocess.run(
        ["node", str(SMOKE), server, "secret123"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "live smoke ok" in result.stdout
