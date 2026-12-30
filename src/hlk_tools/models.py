"""Pydantic data models for HLK tools responses and requests."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class MachineInfo(BaseModel):
    name: str
    pool: str
    status: str
    os: str = ""
    os_edition: str = ""
    last_heartbeat: str | None = None


class MachinePoolInfo(BaseModel):
    name: str
    path: str
    machine_count: int = 0
    machines: list[MachineInfo] = Field(default_factory=list)
    child_pools: list[MachinePoolInfo] = Field(default_factory=list)


class TargetInfo(BaseModel):
    name: str
    key: str
    target_type: str
    machine: str
    is_ready: bool | None = None
    driver_status: str | None = None
    product_instance: str | None = None


class ProjectSummary(BaseModel):
    name: str
    status: str
    playlist_loaded: bool = False
    product_instance_count: int = 0
    creation_time: str | None = None
    modified_time: str | None = None


class TestItem(BaseModel):
    id: str
    instance_id: str | None = None
    name: str
    status: str
    execution_state: str | None = None
    estimated_runtime_minutes: float | None = None
    estimated_runtime: str | None = None
    test_type: str | None = None
    requires_special_config: bool = False
    are_filters_applied: bool = False
    targets: list[dict[str, str]] = Field(default_factory=list)
    parameters: dict[str, str] = Field(default_factory=dict)
    risk_flags: list[str] = Field(default_factory=list)


class TestResultItem(BaseModel):
    instance_id: str | None = None
    test_id: str
    test_name: str
    status: str
    machine: str | None = None
    target_name: str | None = None
    target_key: str | None = None
    schedule_time: str | None = None
    start_time: str | None = None
    completion_time: str | None = None
    has_bugchecked: bool = False
    are_filters_applied: bool = False


class DiagnosticCheck(BaseModel):
    name: str
    status: Literal["pass", "warn", "fail", "info"]
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    remediation: str | None = None


class ClientDiagnosticReport(BaseModel):
    client_host: str
    client_hostname: str | None = None
    controller_host: str | None = None
    controller_hostname: str | None = None
    overall_status: Literal["ready", "needs_attention", "blocked"]
    checks: list[DiagnosticCheck] = Field(default_factory=list)
