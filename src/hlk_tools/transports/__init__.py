"""Transport factory."""

from __future__ import annotations

from hlk_tools.config import HLKSettings
from hlk_tools.transports.base import ControllerTransport
from hlk_tools.transports.local import LocalTransport
from hlk_tools.transports.mock import MockTransport
from hlk_tools.transports.ssh import SshTransport


def create_transport(settings: HLKSettings) -> ControllerTransport:
    """Instantiate the configured HLK Controller transport."""
    if settings.transport == "mock":
        return MockTransport()
    if settings.transport == "ssh":
        return SshTransport(settings)
    return LocalTransport(settings)


__all__ = [
    "ControllerTransport",
    "LocalTransport",
    "MockTransport",
    "SshTransport",
    "create_transport",
]
