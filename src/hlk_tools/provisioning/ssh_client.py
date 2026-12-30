"""Thin SSH helper for executing one-shot PowerShell scripts on Windows hosts."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import paramiko

from hlk_tools.errors import TransportError
from hlk_tools.transports.base import RESPONSE_PREFIX

POWERSHELL_64 = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def run_remote_ps_json(
    *,
    host: str,
    user: str,
    password: str | None = None,
    key_path: str | None = None,
    port: int = 22,
    script_text: str,
    input_payload: dict[str, Any] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Upload a temporary PowerShell script via SFTP, pass JSON on stdin, and parse __HLK_JSON__ output."""
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs: dict[str, Any] = {
        "hostname": host,
        "port": port,
        "username": user,
        "timeout": 15,
    }
    if key_path:
        kwargs["key_filename"] = str(Path(key_path).expanduser())
    if password:
        kwargs["password"] = password
        if not key_path:
            kwargs["look_for_keys"] = False
            kwargs["allow_agent"] = False

    try:
        client.connect(**kwargs)
    except Exception as exc:
        raise TransportError(
            "CLIENT_SSH_CONNECT_FAILED",
            f"Failed to SSH into {user}@{host}:{port}: {exc}",
            hint="Verify OpenSSH Server (sshd) is running and TCP port 22 is allowed on the target Windows machine.",
        ) from exc

    remote_rel = ".hlk_tools_oneshot.ps1"
    try:
        sftp = client.open_sftp()
        try:
            with sftp.open(remote_rel, "wb") as fh:
                fh.write(b"\xef\xbb\xbf" + script_text.encode("utf-8"))
            remote_abs = sftp.normalize(remote_rel)
        finally:
            sftp.close()

        if remote_abs.startswith("/") and len(remote_abs) > 2 and remote_abs[2] == ":":
            remote_abs = remote_abs[1:]
        win_path = remote_abs.replace("/", "\\")

        # Keep POWERSHELL_64 unquoted so the command works under both cmd.exe and pwsh DefaultShell
        cmd = f'{POWERSHELL_64} -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{win_path}"'
        stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        if input_payload is not None:
            stdin.write(json.dumps(input_payload, ensure_ascii=False))
        stdin.channel.shutdown_write()

        out_text = stdout.read().decode("utf-8", errors="replace")
        err_text = stderr.read().decode("utf-8", errors="replace").strip()

        for line in out_text.splitlines():
            stripped = line.strip()
            if stripped.startswith(RESPONSE_PREFIX):
                return json.loads(stripped[len(RESPONSE_PREFIX) :])

        raise TransportError(
            "REMOTE_SCRIPT_NO_JSON",
            f"Remote PowerShell script on {host} did not emit a structured response.",
            details={"stdout": out_text[:1500], "stderr": err_text[:1500]},
        )
    finally:
        with contextlib.suppress(OSError, paramiko.SSHException):
            sftp = client.open_sftp()
            try:
                sftp.remove(remote_rel)
            finally:
                sftp.close()
        client.close()
