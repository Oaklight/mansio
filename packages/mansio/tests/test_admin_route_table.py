"""Pin the admin route table: exact (method, path pattern) set and order."""

from __future__ import annotations

import pytest
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus

SERVE_UI = [
    (("GET",), r"^/assets/(.+)$"),
    (("GET",), r"^/$"),
    (("GET",), r"^/api/auth\-check$"),
    (("POST",), r"^/api/login$"),
    (("POST",), r"^/api/logout$"),
    (("GET",), r"^/api/stats$"),
    (("GET",), r"^/api/stats/throughput$"),
    (("GET",), r"^/api/channels$"),
    (("GET",), r"^/api/channels/([^/]+)$"),
    (("GET",), r"^/api/config$"),
    (("PATCH",), r"^/api/config$"),
    (("GET",), r"^/api/messages$"),
    (("POST",), r"^/api/messages$"),
    (("GET",), r"^/api/subscriptions$"),
    (("GET",), r"^/api/system$"),
    (("GET",), r"^/api/prefixes$"),
    (("POST",), r"^/api/prefixes$"),
    (("DELETE",), r"^/api/prefixes/([^/]+)$"),
    (("GET",), r"^/api/users$"),
    (("POST",), r"^/api/users$"),
    (("GET",), r"^/api/users/([^/]+)$"),
    (("DELETE",), r"^/api/users/([^/]+)$"),
    (("POST",), r"^/api/users/([^/]+)/deprovision$"),
    (("GET",), r"^/api/users/([^/]+)/tokens$"),
    (("POST",), r"^/api/users/([^/]+)/tokens$"),
    (("GET",), r"^/api/tokens$"),
    (("POST",), r"^/api/tokens$"),
    (("DELETE",), r"^/api/tokens/([^/]+)$"),
    (("POST",), r"^/api/tokens/([^/]+)/rotate$"),
    (("GET",), r"^/api/accounts$"),
    (("POST",), r"^/api/accounts$"),
    (("GET",), r"^/api/accounts/([^/]+)$"),
    (("POST",), r"^/api/accounts/([^/]+)/disable$"),
    (("POST",), r"^/api/accounts/([^/]+)/enable$"),
    (("POST",), r"^/api/accounts/([^/]+)/quota$"),
    (("GET",), r"^/api/accounts/([^/]+)/keys$"),
    (("POST",), r"^/api/accounts/([^/]+)/keys$"),
    (("DELETE",), r"^/api/accounts/([^/]+)/keys/([^/]+)$"),
    (("POST",), r"^/api/accounts/([^/]+)/keys/([^/]+)/rotate$"),
    (("GET",), r"^/api/groups$"),
    (("POST",), r"^/api/groups$"),
    (("GET",), r"^/api/groups/([^/]+)$"),
    (("DELETE",), r"^/api/groups/([^/]+)$"),
    (("POST",), r"^/api/groups/([^/]+)/members$"),
    (("DELETE",), r"^/api/groups/([^/]+)/members/([^/]+)$"),
    (("GET",), r"^/api/me$"),
    (("GET",), r"^/api/admin\-users$"),
    (("POST",), r"^/api/admin\-users$"),
    (("PATCH",), r"^/api/admin\-users/([^/]+)$"),
    (("POST",), r"^/api/admin\-users/([^/]+)/password$"),
    (("GET",), r"^/api/me/agent$"),
    (("PUT",), r"^/api/me/agent$"),
    (("DELETE",), r"^/api/me/agent$"),
    (("POST",), r"^/api/me/token$"),
]


@pytest.mark.parametrize("serve_ui", [True, False])
def test_route_table_is_unchanged(serve_ui: bool) -> None:
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, serve_ui=serve_ui)
    actual = [(tuple(route.methods), route.pattern.pattern) for route in admin._app._routes]
    bus.close()
    assert actual == SERVE_UI
