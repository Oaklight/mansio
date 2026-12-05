"""Shared vocabulary and limits for the ``resource.*`` envelope.

Both the server validator (``mansio.operations.validation``) and the client
helper (``mansio_client.resource``) build or check the same envelope, so the
constants live here instead of being duplicated.  Importing this module adds
no runtime dependency beyond the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

RESOURCE_MSG_TYPE = "resource"
RESOURCE_KINDS = frozenset({"resource.request", "resource.result"})
REQUEST_STATUSES = ("requested", "cancel")
RESULT_STATUSES = ("running", "succeeded", "failed", "cancelled")
RESOURCE_STATUSES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "resource.request": REQUEST_STATUSES,
        "resource.result": RESULT_STATUSES,
    }
)
RESOURCE_TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
RESOURCE_VALUES = ("tool", "board", "hpc")
RESOURCE_JSON_MAX_BYTES = 8192
RESOURCE_JOB_ID_MAX_CHARS = 128
RESOURCE_JOB_ID_RE = re.compile(rf"^[A-Za-z0-9._-]{{1,{RESOURCE_JOB_ID_MAX_CHARS}}}\Z")
RESOURCE_REQUEST_MSG_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
RESOURCE_CORRELATION_MAX_CHARS = 128
