"""Live AdminServer smoke test for the accounts and groups UI data paths."""

from __future__ import annotations

import urllib.request

from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore


def _text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as response:
        assert response.status == 200
        return response.read().decode("utf-8")


def test_accounts_and_groups_pages_use_live_admin_routes(tmp_path):
    store = TokenStore(str(tmp_path / "ui-smoke.db"))
    store.create_token("alice-user", account_id="acme")
    store.create_token("bob-user", account_id="acme")
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, token_store=store)
    info = admin.start()
    http = HttpClient()
    try:
        assert "render" in _text(f"{info.url}/assets/views/accounts.js")
        assert "render" in _text(f"{info.url}/assets/views/groups.js")

        accounts = http.get(f"{info.url}/api/accounts").json()["accounts"]
        assert len(accounts) == 1
        assert accounts[0]["account_id"] == "acme"
        assert accounts[0]["state"] == "active"
        assert accounts[0]["user_count"] == 2
        assert accounts[0]["token_count"] == 2

        dry_run = http.post(
            f"{info.url}/api/accounts/acme/disable",
            json={"reason": "ui smoke", "dry_run": True},
        ).json()
        assert dry_run["changed"] is True and dry_run["dry_run"] is True
        assert http.get(f"{info.url}/api/accounts/acme").json()["account"]["state"] == "active"

        disabled = http.post(
            f"{info.url}/api/accounts/acme/disable", json={"reason": "ui smoke"}
        ).json()
        assert disabled["state"] == "disabled" and disabled["tokens_affected"] == 2
        assert (
            http.post(f"{info.url}/api/accounts/acme/enable", json={}).json()["state"] == "active"
        )

        quota = http.post(
            f"{info.url}/api/accounts/acme/quota",
            json={"max_tokens": 8, "max_owned_channels": None},
        ).json()
        assert quota["changed"] is True and quota["account"]["max_tokens"] == 8

        created = http.post(
            f"{info.url}/api/groups",
            json={"group_id": "team-a", "account_id": "acme", "name": "Team A"},
        ).json()
        assert created["group"]["group_id"] == "team-a"
        assert (
            http.post(f"{info.url}/api/groups/team-a/members", json={"user_id": "bob-user"}).json()[
                "changed"
            ]
            is True
        )
        detail = http.get(f"{info.url}/api/groups/team-a").json()["group"]
        assert detail["members"] == ["bob-user"]
        assert (
            http.delete(f"{info.url}/api/groups/team-a/members/bob-user").json()["changed"] is True
        )
        assert http.delete(f"{info.url}/api/groups/team-a").json()["members_removed"] == 0
    finally:
        http.close()
        admin.stop()
        bus.close()
