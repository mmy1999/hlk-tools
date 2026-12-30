"""Abstract controller transport interface and framing constants."""

from __future__ import annotations

import abc
from typing import Any

READY_PREFIX = "__HLK_READY__:"
RESPONSE_PREFIX = "__HLK_JSON__:"

HIGH_RISK_KEYWORDS = ("chaos", "reboot", "sleep", "hibernate", "fuzz", "pnpdtest", "bugcheck")


def detect_risk_flags(test_name: str, estimated_minutes: float | None = None) -> list[str]:
    """Tag potentially disruptive or very long-running HLK tests for AI/user awareness."""
    flags: list[str] = []
    lower = test_name.lower()
    if any(k in lower for k in ("chaos", "reboot", "sleep", "hibernate", "power")):
        flags.append("may_reboot_or_sleep")
    if any(k in lower for k in ("fuzz", "stress")):
        flags.append("stress_or_fuzz")
    if estimated_minutes is not None and estimated_minutes >= 60:
        flags.append("long_running_60m_plus")
    return flags


class ControllerTransport(abc.ABC):
    """Abstract RPC transport to an HLK Controller worker."""

    @abc.abstractmethod
    def request(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a named worker action and return the structured response dict."""

    @abc.abstractmethod
    def upload_file(self, local_path: str, remote_path: str) -> dict[str, Any]:
        """Upload a local file (e.g., playlist XML) to the Controller host."""

    @abc.abstractmethod
    def download_file(self, remote_path: str, local_path: str) -> dict[str, Any]:
        """Download a file (e.g., .hlkx package or .wtl log) from the Controller host."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release underlying connections or subprocesses."""

    def get_controller_info(self) -> dict[str, Any]:
        """Return metadata about the connected controller."""
        return self.request("ping")
