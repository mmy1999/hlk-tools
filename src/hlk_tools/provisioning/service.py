"""Test-machine (SUT) diagnostics and idempotent HLK Client provisioning service."""

from __future__ import annotations

import contextlib
import datetime
from importlib import resources
from typing import Any

from hlk_tools.config import ClientProfile, HLKSettings
from hlk_tools.errors import HLKError
from hlk_tools.models import ClientDiagnosticReport, DiagnosticCheck
from hlk_tools.provisioning.ssh_client import run_remote_ps_json
from hlk_tools.transports.base import ControllerTransport


def _load_script(name: str) -> str:
    return (
        resources.files("hlk_tools.provisioning")
        .joinpath("scripts", name)
        .read_text(encoding="utf-8")
    )


def _flatten_machines(pool: dict[str, Any]) -> list[dict[str, Any]]:
    machines = list(pool.get("machines", []))
    for child in pool.get("child_pools", []):
        machines.extend(_flatten_machines(child))
    return machines


class ProvisioningService:
    """Coordinates read-only diagnostics and optional provisioning between Controller and SUT."""

    def __init__(self, settings: HLKSettings, transport: ControllerTransport) -> None:
        self._settings = settings
        self._transport = transport

    def resolve_client_profile(
        self,
        *,
        client_alias: str | None = None,
        client_host: str | None = None,
        client_user: str | None = None,
        client_password: str | None = None,
        client_key_path: str | None = None,
        client_port: int = 22,
    ) -> ClientProfile:
        if client_alias:
            profiles = self._settings.load_client_profiles()
            if client_alias not in profiles:
                raise HLKError(
                    "CLIENT_ALIAS_NOT_FOUND",
                    f"Client alias '{client_alias}' not found in HLK_CLIENTS_FILE.",
                    hint=f"Known aliases: {', '.join(sorted(profiles)) or '(none configured)'}. Or pass client_host and client_user directly.",
                )
            base = profiles[client_alias]
            return ClientProfile(
                host=client_host or base.host,
                port=client_port if client_host else base.port,
                user=client_user or base.user,
                password=client_password or base.password,
                key_path=client_key_path or base.key_path,
                description=base.description,
            )
        if not client_host or not client_user:
            raise HLKError(
                "MISSING_CLIENT_CREDENTIALS",
                "Provide either client_alias (from HLK_CLIENTS_FILE) or both client_host and client_user.",
            )
        return ClientProfile(
            host=client_host,
            port=client_port,
            user=client_user,
            password=client_password,
            key_path=client_key_path,
        )

    def diagnose_test_machine(self, profile: ClientProfile) -> dict[str, Any]:
        ctrl_info = self._transport.get_controller_info()
        ctrl_name = ctrl_info.get("controller_name") or self._settings.controller_name or ""
        ctrl_ip = self._settings.host or ""

        if self._settings.transport == "mock":
            return self._mock_diagnose(profile, ctrl_name, ctrl_ip)

        raw = run_remote_ps_json(
            host=profile.host,
            port=profile.port,
            user=profile.user,
            password=profile.password,
            key_path=profile.key_path,
            script_text=_load_script("diagnose_client.ps1"),
            input_payload={"controller_ip": ctrl_ip, "controller_name": ctrl_name},
        )

        # Cross-check Controller registration
        pools_data = self._transport.request("list_pools_and_machines")
        all_machines = _flatten_machines(pools_data.get("root_pool", {}))
        hostname = raw.get("hostname", "")
        reg = next((m for m in all_machines if m["name"].lower() == hostname.lower()), None)

        checks: list[DiagnosticCheck] = []

        # 1. Admin privileges
        is_admin = bool(raw.get("is_admin"))
        checks.append(
            DiagnosticCheck(
                name="admin_privileges",
                status="pass" if is_admin else "fail",
                summary="SSH account has local Administrator privileges."
                if is_admin
                else "SSH account is NOT a local Administrator.",
                remediation=None if is_admin else "Use an Administrator account for HLK Client installation.",
            )
        )

        # 2. Network & hostname resolution
        ping_ok = raw.get("ping_controller")
        resolved = raw.get("resolved_ctrl_ips") or []
        smb_ok = raw.get("smb_445_open")
        net_ok = (ping_ok is not False) and bool(resolved) and (smb_ok is not False)
        checks.append(
            DiagnosticCheck(
                name="controller_connectivity",
                status="pass" if net_ok else "fail",
                summary=(
                    f"Controller '{ctrl_name}' resolves to {resolved}, ping={ping_ok}, SMB 445={smb_ok}."
                ),
                details={
                    "ping_controller": ping_ok,
                    "resolved_controller_ips": resolved,
                    "smb_445_open": smb_ok,
                    "network_profiles": raw.get("network_profiles", []),
                },
                remediation=None
                if net_ok
                else "Run provision_test_machine with steps=['sync_hosts', 'configure_network'].",
            )
        )

        # 3. Share accessibility
        share_ok = raw.get("share_readable")
        checks.append(
            DiagnosticCheck(
                name="hlk_install_share",
                status="pass" if share_ok else "warn",
                summary=f"Share {raw.get('share_path')} readable={share_ok}.",
                remediation=None
                if share_ok
                else "Expected in WORKGROUP without cached credentials; provision_test_machine mounts with credentials during install.",
            )
        )

        # 4. Time drift
        with contextlib.suppress(KeyError, ValueError, TypeError):
            client_utc = datetime.datetime.fromisoformat(raw["utc_time"])
            drift_s = abs((datetime.datetime.now(datetime.UTC) - client_utc).total_seconds())
            checks.append(
                DiagnosticCheck(
                    name="clock_sync",
                    status="pass" if drift_s < 300 else "warn",
                    summary=f"Clock offset vs local host is {int(drift_s)}s.",
                    remediation=None
                    if drift_s < 300
                    else "Sync time between Controller and SUT (w32tm /resync).",
                )
            )

        # 5. HLK Client service & Controller registration
        svc = raw.get("hlk_service", {})
        svc_running = svc.get("exists") and svc.get("status") == "Running"
        if svc_running and reg and reg.get("status") == "Ready":
            hlk_status = "pass"
            hlk_summary = f"HLKsvc Running; registered on Controller in pool '{reg['pool']}' (Ready)."
            hlk_hint = None
        elif svc_running and reg:
            hlk_status = "warn"
            hlk_summary = f"HLKsvc Running; registered in pool '{reg['pool']}' with status '{reg['status']}'."
            hlk_hint = "Use move_machine / set_machine_status to move out of Default Pool and set Ready."
        elif svc_running:
            hlk_status = "warn"
            hlk_summary = "HLKsvc is Running, but machine was not found on Controller yet."
            hlk_hint = "Check bidirectional hosts resolution and wait 1-2 minutes for heartbeat."
        else:
            hlk_status = "fail"
            hlk_summary = f"HLK Client service not running (status={svc.get('status')})."
            hlk_hint = "Run provision_test_machine with steps=['sync_hosts', 'install_client']."

        checks.append(
            DiagnosticCheck(
                name="hlk_client_status",
                status=hlk_status,
                summary=hlk_summary,
                details={"service": svc, "controller_registration": reg},
                remediation=hlk_hint,
            )
        )

        # 6. HLK local accounts
        accounts = raw.get("hlk_accounts", [])
        llu = next((a for a in accounts if a["name"] == "DTMLLUAdminUser"), None)
        llu_ok = bool(llu and llu.get("exists") and llu.get("enabled"))
        checks.append(
            DiagnosticCheck(
                name="hlk_local_accounts",
                status="pass" if llu_ok else "warn",
                summary="DTMLLUAdminUser exists and is enabled."
                if llu_ok
                else "DTMLLUAdminUser missing or disabled (created automatically by HLK Client installer).",
                details={"accounts": accounts},
            )
        )

        # 7. Driver & graphics test prerequisites
        sb = raw.get("secure_boot")
        ts = bool(raw.get("testsigning"))
        al = bool(raw.get("autologon_enabled"))
        checks.append(
            DiagnosticCheck(
                name="test_environment_flags",
                status="info",
                summary=f"SecureBoot={sb}, TestSigning={ts}, KernelDebug={raw.get('kernel_debug')}, AutoLogon={al}.",
                details={
                    "secure_boot": sb,
                    "testsigning": ts,
                    "kernel_debug": bool(raw.get("kernel_debug")),
                    "autologon_enabled": al,
                    "autologon_user": raw.get("autologon_user", ""),
                    "os": f"{raw.get('os_caption')} ({raw.get('os_version')})",
                    "domain": raw.get("domain"),
                },
            )
        )

        has_fail = any(c.status == "fail" for c in checks)
        has_warn = any(c.status == "warn" for c in checks)
        overall = "blocked" if has_fail else ("needs_attention" if has_warn else "ready")

        report = ClientDiagnosticReport(
            client_host=profile.host,
            client_hostname=hostname,
            controller_host=ctrl_ip or None,
            controller_hostname=ctrl_name or None,
            overall_status=overall,
            checks=checks,
        )
        return report.model_dump()

    def provision_test_machine(
        self,
        profile: ClientProfile,
        *,
        steps: list[str],
        dry_run: bool = True,
        target_pool: str | None = None,
        autologon_user: str | None = None,
        autologon_password: str | None = None,
    ) -> dict[str, Any]:
        ctrl_info = self._transport.get_controller_info()
        ctrl_name = ctrl_info.get("controller_name") or self._settings.controller_name or ""
        ctrl_ip = self._settings.host or ""

        if self._settings.transport == "mock":
            return {
                "dry_run": dry_run,
                "client_host": profile.host,
                "steps": steps,
                "ok": True,
                "actions": [
                    {
                        "step": s,
                        "status": "would_apply" if dry_run else "applied",
                        "summary": f"[mock] {'Would execute' if dry_run else 'Executed'} step '{s}' on {profile.host}.",
                    }
                    for s in steps
                ],
                "target_pool": target_pool,
            }

        client_steps = [s for s in steps if s != "onboard_to_pool"]
        res = run_remote_ps_json(
            host=profile.host,
            port=profile.port,
            user=profile.user,
            password=profile.password,
            key_path=profile.key_path,
            script_text=_load_script("provision_client.ps1"),
            input_payload={
                "dry_run": dry_run,
                "steps": client_steps,
                "controller_ip": ctrl_ip,
                "controller_name": ctrl_name,
                "controller_user": self._settings.user or "",
                "controller_password": self._settings.password or "",
                "autologon_user": autologon_user or "",
                "autologon_password": autologon_password or "",
            },
            timeout=600,
        )

        # Bidirectional hosts entry on Controller if sync_hosts was requested and we have SSH access to Controller
        if "sync_hosts" in steps and self._settings.transport == "ssh" and self._settings.host and self._settings.user:
            client_hostname = res.get("hostname")
            if client_hostname:
                ctrl_sync_ps = r"""
$ErrorActionPreference = 'Stop'
$cfg = [Console]::In.ReadToEnd().Trim() | ConvertFrom-Json
$hostsPath = 'C:\Windows\System32\drivers\etc\hosts'
$lines = @(Get-Content -Path $hostsPath -ErrorAction SilentlyContinue)
$ip = [string]$cfg.client_ip
$hn = [string]$cfg.client_hostname
$exists = $lines | Where-Object { $_ -match "^\s*$([regex]::Escape($ip))\s+$([regex]::Escape($hn))(\s|$)" }
if ($exists) {
    $st = 'skipped'; $msg = "Controller hosts already maps $hn -> $ip."
} elseif ([bool]$cfg.dry_run) {
    $st = 'would_apply'; $msg = "Would add '$ip $hn' to Controller hosts file."
} else {
    $filtered = @($lines | Where-Object { $_ -notmatch "\s$([regex]::Escape($hn))\s+# managed by hlk-tools$" })
    $filtered += "$ip`t$hn`t# managed by hlk-tools"
    Set-Content -Path $hostsPath -Value $filtered -Encoding ASCII
    $st = 'applied'; $msg = "Updated Controller hosts with $hn -> $ip."
}
[Console]::Out.WriteLine('__HLK_JSON__:' + (@{ step='sync_controller_hosts'; status=$st; summary=$msg } | ConvertTo-Json -Compress))
"""
                ctrl_action = run_remote_ps_json(
                    host=self._settings.host,
                    port=self._settings.port,
                    user=self._settings.user,
                    password=self._settings.password,
                    key_path=self._settings.key_path,
                    script_text=ctrl_sync_ps,
                    input_payload={
                        "dry_run": dry_run,
                        "client_ip": profile.host,
                        "client_hostname": client_hostname,
                    },
                )
                res.setdefault("actions", []).append(ctrl_action)

        # Optional onboarding to pool on Controller
        if "onboard_to_pool" in steps and target_pool:
            client_hostname = res.get("hostname")
            if dry_run:
                res.setdefault("actions", []).append(
                    {
                        "step": "onboard_to_pool",
                        "status": "would_apply",
                        "summary": f"Would move '{client_hostname}' into pool '{target_pool}' and set status Ready.",
                    }
                )
            elif client_hostname:
                self._transport.request(
                    "move_machine",
                    {
                        "machine_name": client_hostname,
                        "target_pool": target_pool,
                        "create_pool_if_missing": True,
                    },
                )
                self._transport.request(
                    "set_machine_status",
                    {"machine_name": client_hostname, "status": "Ready"},
                )
                res.setdefault("actions", []).append(
                    {
                        "step": "onboard_to_pool",
                        "status": "applied",
                        "summary": f"Moved '{client_hostname}' into pool '{target_pool}' and set status Ready.",
                    }
                )

        return res

    @staticmethod
    def _mock_diagnose(profile: ClientProfile, ctrl_name: str, ctrl_ip: str) -> dict[str, Any]:
        report = ClientDiagnosticReport(
            client_host=profile.host,
            client_hostname="DESKTOP-MOCK-01",
            controller_host=ctrl_ip or "127.0.0.1",
            controller_hostname=ctrl_name or "MOCK-HLK-CTRL",
            overall_status="ready",
            checks=[
                DiagnosticCheck(
                    name="admin_privileges",
                    status="pass",
                    summary="[mock] SSH account has local Administrator privileges.",
                ),
                DiagnosticCheck(
                    name="controller_connectivity",
                    status="pass",
                    summary="[mock] Controller resolves, ping=True, SMB 445=True.",
                ),
                DiagnosticCheck(
                    name="hlk_client_status",
                    status="pass",
                    summary="[mock] HLKsvc Running; registered in pool 'TestPool' (Ready).",
                ),
                DiagnosticCheck(
                    name="hlk_local_accounts",
                    status="pass",
                    summary="[mock] DTMLLUAdminUser exists and is enabled.",
                ),
            ],
        )
        return report.model_dump()
