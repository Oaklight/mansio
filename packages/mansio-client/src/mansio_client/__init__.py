"""mansio-client — lightweight agent SDK for mansio message bus."""

__version__ = "0.1.1.dev1"

from mansio_core.types import ClaimResult, Message, Namespace, UserPresence

from mansio_client.client import BurstSendError, LoopSuspected, MansioClient
from mansio_client.federation import FederationLink  # experimental, see federation.py
from mansio_client.injectors import (
    ClaudeCodeInjector,
    Injector,
    MailboxInjector,
    OpenClawInjector,
    WebhookInjector,
)
from mansio_client.resource import (
    ResourceEnvelopeError,
    ResourceManager,
    ResourceWaitTimeout,
    build_request,
    build_result,
    validate_result,
)
from mansio_client.transport import HttpTransport, MansioAPIError

__all__ = [
    "UserPresence",
    "ClaimResult",
    "BurstSendError",
    "LoopSuspected",
    "ClaudeCodeInjector",
    "FederationLink",
    "HttpTransport",
    "Injector",
    "MailboxInjector",
    "MansioAPIError",
    "MansioClient",
    "Message",
    "Namespace",
    "OpenClawInjector",
    "ResourceEnvelopeError",
    "ResourceManager",
    "ResourceWaitTimeout",
    "WebhookInjector",
    "build_request",
    "build_result",
    "validate_result",
]
