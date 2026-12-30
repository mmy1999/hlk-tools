"""Configuration and optional test-machine profile registry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ClientProfile(BaseModel):
    """SSH connection profile for a Windows HLK test machine (SUT)."""

    host: str
    port: int = 22
    user: str
    password: str | None = None
    key_path: str | None = None
    description: str | None = None


class HLKSettings(BaseSettings):
    """Settings loaded from environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_prefix="HLK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    transport: Literal["local", "ssh", "mock"] = Field(
        default="local",
        description="Controller transport backend: 'local', 'ssh', or 'mock'.",
    )

    # SSH controller settings
    host: str | None = Field(default=None, description="HLK Controller SSH host/IP.")
    port: int = Field(default=22, description="HLK Controller SSH port.")
    user: str | None = Field(default=None, description="HLK Controller SSH username.")
    password: str | None = Field(default=None, description="HLK Controller SSH password.")
    key_path: str | None = Field(default=None, description="Path to SSH private key.")
    ssh_timeout: int = Field(default=20, description="SSH connect timeout in seconds.")
    command_timeout: int = Field(default=120, description="Per-RPC timeout in seconds.")

    # HLK Controller paths / overrides
    controller_name: str | None = Field(
        default=None,
        description="Override HLK Controller hostname passed to DatabaseProjectManager.",
    )
    studio_dir: str | None = Field(
        default=None,
        description="Override HLK Studio directory containing ObjectModel DLLs.",
    )
    playlist_dirs: str = Field(
        default="",
        description="Comma-separated directories on Controller to search for playlist XML files.",
    )

    # Safety guardrails
    read_only: bool = Field(
        default=False,
        description="If true, block all mutating operations (create, load, schedule, cancel, provision).",
    )
    max_schedule_count: int = Field(
        default=50,
        ge=1,
        le=5000,
        description="Maximum number of test instances allowed in a single schedule_tests call.",
    )
    enable_provisioning: bool = Field(
        default=True,
        description="Enable mutating test-machine provisioning tools (diagnose stays available).",
    )
    clients_file: str | None = Field(
        default=None,
        description="Optional JSON file mapping test-machine aliases to SSH profiles.",
    )

    def parsed_playlist_dirs(self) -> list[str]:
        if not self.playlist_dirs.strip():
            return []
        return [d.strip() for d in self.playlist_dirs.split(",") if d.strip()]

    def load_client_profiles(self) -> dict[str, ClientProfile]:
        if not self.clients_file:
            return {}
        path = Path(self.clients_file).expanduser()
        if not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {name: ClientProfile.model_validate(cfg) for name, cfg in raw.items()}
