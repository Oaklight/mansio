"""Human-as-agent: an account links an existing agent and mints a token for it."""

from __future__ import annotations

import json
import uuid

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import accounts as account_ops
from mansio.token_store import TokenStore

# Runtime-generated credentials: no password literal lives in the repository.
ROOT_PASSWORD = f"root-{uuid.uuid4().hex}"
ALICE_PASSWORD = f"alice-{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _fresh_denials():
    account_ops._DENIAL_AUDITS.clear()
    yield
    account_ops._DENIAL_AUDITS.clear()


@pytest.fixture()
def world(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-one", account_id="acme")
    store.create_token("agent-two", account_id="beta")
    bus = Bus(backend=MemoryBackend())
    server = AdminServer(bus, port=0, auth_password=ROOT_PASSWORD, token_store=store)
    info = server.start()
    root = HttpClient()
    assert root.post(f"{info.url}/api/login", json={"password": ROOT_PASSWORD}).status_code == 200
    assert (
        root.post(
            f"{info.url}/api/accounts",
            json={"account_id": "acme", "username": "alice", "password": ALICE_PASSWORD},
        ).status_code
        == 201
    )
    alice = HttpClient()
    alice.post(f"{info.url}/api/login", json={"username": "alice", "password": ALICE_PASSWORD})
    yield info.url, store, bus, root, alice
    root.close()
    alice.close()
    server.stop()
    bus.close()


def _audit(bus, msg_type=None):
    return bus.query("_system:audit", msg_type=msg_type, limit=100)


class TestLink:
    def test_account_admin_links_an_agent_of_its_account(self, world):
        url, store, bus, _, alice = world
        assert alice.get(f"{url}/api/me/agent").json() == {"agent": None}
        linked = alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        assert linked.status_code == 200
        body = linked.json()
        assert body["changed"] is True and body["agent"]["accounts"] == ["acme"]
        assert alice.get(f"{url}/api/me/agent").json()["agent"]["user_id"] == "agent-one"
        assert alice.get(f"{url}/api/me").json()["user"]["agent_id"] == "agent-one"
        again = alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"}).json()
        assert again["changed"] is False and "audit_event_id" not in again
        event = _audit(bus, "account_agent_linked")
        assert len(event) == 1
        assert json.loads(event[0].payload)["actor"] == "acme"

    @pytest.mark.parametrize("user_id", ["agent-two", "ghost-user"])
    def test_foreign_and_tokenless_agents_are_refused(self, world, user_id):
        url, store, _, _, alice = world
        assert alice.put(f"{url}/api/me/agent", json={"user_id": user_id}).status_code == 403
        assert store.get_login_by_username("alice")["agent_id"] is None

    def test_a_revoked_agent_id_cannot_be_claimed(self, world):
        url, store, _, _, alice = world
        store.delete_user("agent-one")
        assert alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"}).status_code == 403

    def test_unlink(self, world):
        url, store, bus, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        unlinked = alice.delete(f"{url}/api/me/agent").json()
        assert unlinked["changed"] is True
        assert alice.get(f"{url}/api/me/agent").json() == {"agent": None}
        assert alice.delete(f"{url}/api/me/agent").json()["changed"] is False
        assert len(_audit(bus, "account_agent_unlinked")) == 1

    def test_root_may_link_any_agent_that_has_tokens(self, world):
        url, store, _, root, _ = world
        assert root.put(f"{url}/api/me/agent", json={"user_id": "agent-two"}).status_code == 200
        assert root.put(f"{url}/api/me/agent", json={"user_id": "ghost-user"}).status_code == 404

    def test_bad_input_and_csrf(self, world):
        url, store, _, _, alice = world
        assert alice.put(f"{url}/api/me/agent", json={"user_id": "Bad Id"}).status_code == 400
        assert alice.put(f"{url}/api/me/agent", json={}).status_code == 400
        headers = {"Origin": "http://evil.example"}
        assert (
            alice.put(
                f"{url}/api/me/agent", json={"user_id": "agent-one"}, headers=headers
            ).status_code
            == 403
        )
        assert store.get_login_by_username("alice")["agent_id"] is None

    def test_a_legacy_session_has_nothing_to_link(self, tmp_path):
        bus = Bus(backend=MemoryBackend())
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("agent-one")
        server = AdminServer(
            bus, port=0, auth_password=ROOT_PASSWORD
        )  # no token store: legacy login
        info = server.start()
        try:
            http = HttpClient()
            http.post(f"{info.url}/api/login", json={"password": ROOT_PASSWORD})
            assert http.get(f"{info.url}/api/me/agent").status_code == 503
            http.close()
        finally:
            server.stop()
            bus.close()

    def test_an_auth_off_session_has_no_admin_user_to_link(self, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("agent-one")
        bus = Bus(backend=MemoryBackend())
        server = AdminServer(bus, port=0, token_store=store)  # no password: NO_AUTH principal
        info = server.start()
        try:
            http = HttpClient()
            assert http.get(f"{info.url}/api/me/agent").status_code == 400
            assert (
                http.put(f"{info.url}/api/me/agent", json={"user_id": "agent-one"}).status_code
                == 400
            )
            assert http.post(f"{info.url}/api/me/token", json={}).status_code == 400
            http.close()
        finally:
            server.stop()
            bus.close()


class TestRootAndEdges:
    """Pinned security behaviour of the link and the mint."""

    def test_root_mint_for_a_single_account_agent(self, world):
        url, _, _, root, _ = world
        root.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        created = root.post(f"{url}/api/me/token", json={})
        assert created.status_code == 201 and created.json()["token"]["account_id"] == "acme"

    def test_root_mint_for_a_two_account_agent_is_refused(self, world):
        url, store, _, root, _ = world
        store.create_token("agent-one", account_id="beta")  # now in acme and beta
        assert root.put(f"{url}/api/me/agent", json={"user_id": "agent-one"}).status_code == 200
        before = len(store.list_tokens())
        assert root.post(f"{url}/api/me/token", json={}).status_code == 403
        assert len(store.list_tokens()) == before

    def test_root_mint_after_the_agents_tokens_were_revoked_is_404(self, world):
        url, store, _, root, _ = world
        root.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        store.delete_user("agent-one")
        assert root.post(f"{url}/api/me/token", json={}).status_code == 404
        assert store.list_user_tokens("agent-one") == []

    def test_foreign_and_tokenless_refusals_are_byte_identical(self, world):
        url, _, _, _, alice = world
        foreign = alice.put(f"{url}/api/me/agent", json={"user_id": "agent-two"})
        tokenless = alice.put(f"{url}/api/me/agent", json={"user_id": "ghost-user"})
        assert foreign.status_code == tokenless.status_code == 403
        assert foreign.text == tokenless.text

    def test_mint_and_unlink_check_the_origin(self, world):
        url, store, _, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        before = len(store.list_tokens())
        headers = {"Origin": "http://evil.example"}
        assert alice.post(f"{url}/api/me/token", json={}, headers=headers).status_code == 403
        assert alice.delete(f"{url}/api/me/agent", headers=headers).status_code == 403
        assert len(store.list_tokens()) == before
        assert store.get_login_by_username("alice")["agent_id"] == "agent-one"

    def test_label_over_the_limit_is_400(self, world):
        url, store, _, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        before = len(store.list_tokens())
        assert alice.post(f"{url}/api/me/token", json={"label": "x" * 121}).status_code == 400
        assert alice.post(f"{url}/api/me/token", json={"label": "x" * 120}).status_code == 201
        assert len(store.list_tokens()) == before + 1

    def test_a_legacy_session_with_a_token_store_is_refused_by_the_operations(self, tmp_path):
        from mansio.authz import ChannelAuthorizer
        from mansio.operations import OperationContext, OperationError
        from mansio.operations import human_agent as ops
        from mansio.principal import Principal

        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("agent-one")
        bus = Bus(backend=MemoryBackend())
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
        )
        try:
            for call in (
                lambda: ops.agent_get(ctx, Principal.admin()),
                lambda: ops.agent_link(ctx, Principal.admin(), "agent-one"),
                lambda: ops.agent_unlink(ctx, Principal.admin()),
                lambda: ops.agent_token(ctx, Principal.admin(), ""),
            ):
                with pytest.raises(OperationError) as failure:
                    call()
                assert failure.value.kind == "bad_request"
        finally:
            bus.close()


class TestMyToken:
    def test_no_link_is_a_400(self, world):
        url, store, _, _, alice = world
        before = len(store.list_tokens())
        assert alice.post(f"{url}/api/me/token", json={}).status_code == 400
        assert len(store.list_tokens()) == before

    def test_mints_for_the_linked_agent_in_its_account_and_audits_without_the_token(self, world):
        url, store, bus, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        created = alice.post(f"{url}/api/me/token", json={"label": "laptop"})
        assert created.status_code == 201
        token = created.json()["token"]
        assert token["user_id"] == "agent-one" and token["account_id"] == "acme"
        assert token["token"].startswith("mst-") and token["label"] == "laptop"
        assert store.validate(token["token"]) == "agent-one"
        event = _audit(bus, "account_token_issued")[0]
        assert json.loads(event.payload)["actor"] == "acme"
        assert event.metadata["account_id"] == "acme"
        everything = json.dumps(
            [e.payload for e in _audit(bus)] + [e.metadata for e in _audit(bus)]
        )
        assert token["token"] not in everything

    def test_a_link_that_stopped_being_valid_mints_nothing(self, world):
        url, store, _, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        store.delete_user("agent-one")  # root revoked every token of the agent
        assert alice.post(f"{url}/api/me/token", json={}).status_code == 403
        assert store.list_user_tokens("agent-one") == []

    def test_quota_and_disabled_account_rules_apply(self, world):
        url, store, _, root, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        assert store.set_account_quotas("acme", {"max_tokens": 1}) is not None
        denied = alice.post(f"{url}/api/me/token", json={})
        assert denied.status_code == 403 and denied.json()["error"] == "Quota Exceeded"
        assert store.set_account_quotas("acme", {"max_tokens": None}) is not None
        root.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        store.set_account_state("acme", "disabled", actor="root")
        assert root.post(f"{url}/api/me/token", json={}).status_code == 403  # root too
        assert alice.post(f"{url}/api/me/token", json={}).status_code == 401  # its login is off
        store.set_account_state("acme", "active", actor="root")
        assert alice.post(f"{url}/api/me/token", json={}).status_code == 401  # session revoked
        again = HttpClient()
        assert (
            again.post(
                f"{url}/api/login", json={"username": "alice", "password": ALICE_PASSWORD}
            ).status_code
            == 200
        )
        assert again.post(f"{url}/api/me/token", json={}).status_code == 201
        again.close()

    def test_the_token_is_never_listed_back_or_in_the_link_documents(self, world):
        url, _, _, _, alice = world
        alice.put(f"{url}/api/me/agent", json={"user_id": "agent-one"})
        token = alice.post(f"{url}/api/me/token", json={}).json()["token"]["token"]
        for path in ("/api/me", "/api/me/agent", "/api/tokens"):
            assert token not in alice.get(f"{url}{path}").text
