"""Structured error types with actionable hints for AI agents."""

from __future__ import annotations

from typing import Any


class HLKError(Exception):
    """Base error with machine-readable code and remediation hint."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
            },
        }
        if self.hint:
            payload["error"]["hint"] = self.hint
        if self.details:
            payload["error"]["details"] = self.details
        return payload


class GuardrailError(HLKError):
    """Raised when a safety guardrail (read-only mode, batch limit, disabled module) blocks an action."""


class TransportError(HLKError):
    """Raised when communication with the local or remote HLK worker fails."""
