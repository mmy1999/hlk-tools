"""Embedded PowerShell worker loader."""

from __future__ import annotations

import hashlib
from importlib import resources


def load_worker_script() -> tuple[str, str]:
    """Return (script_text, short_sha256) for the embedded HLK PowerShell worker."""
    text = (
        resources.files("hlk_tools.worker")
        .joinpath("hlk_worker.ps1")
        .read_text(encoding="utf-8")
    )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return text, digest
