"""Persistent SSH + SFTP transport to a remote Windows HLK Controller.

Uses an authenticated loopback TCP socket inside hlk_worker.ps1 tunneled over
Paramiko `direct-tcpip` so zero extra firewall ports are opened and Windows
OpenSSH stdin pipe quirks are completely avoided.
"""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import threading
import uuid
from pathlib import Path
from typing import Any

import paramiko

from hlk_tools.config import HLKSettings
from hlk_tools.errors import HLKError, TransportError
from hlk_tools.transports.base import READY_PREFIX, RESPONSE_PREFIX, ControllerTransport
from hlk_tools.worker import load_worker_script

POWERSHELL_64 = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


class SshTransport(ControllerTransport):
    """Maintains a persistent SSH session with a tunneled loopback RPC worker."""

    def __init__(self, settings: HLKSettings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._client: paramiko.SSHClient | None = None
        self._proc_stdout: Any = None
        self._proc_stderr: Any = None
        self._rpc_chan: paramiko.Channel | None = None
        self._rpc_reader: Any = None
        self._rpc_writer: Any = None
        self._session_token: str = ""
        self._ready_info: dict[str, Any] | None = None

    def _connect_ssh_locked(self) -> paramiko.SSHClient:
        if not self._settings.host or not self._settings.user:
            raise TransportError(
                "MISSING_SSH_CONFIG",
                "HLK_HOST and HLK_USER are required when HLK_TRANSPORT=ssh.",
                hint="Set HLK_HOST and HLK_USER (plus HLK_KEY_PATH or HLK_PASSWORD) in your environment or .env file.",
            )

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs: dict[str, Any] = {
            "hostname": self._settings.host,
            "port": self._settings.port,
            "username": self._settings.user,
            "timeout": self._settings.ssh_timeout,
        }
        if self._settings.key_path:
            connect_kwargs["key_filename"] = str(Path(self._settings.key_path).expanduser())
        if self._settings.password:
            connect_kwargs["password"] = self._settings.password
            if not self._settings.key_path:
                connect_kwargs["look_for_keys"] = False
                connect_kwargs["allow_agent"] = False

        try:
            client.connect(**connect_kwargs)
        except Exception as exc:
            raise TransportError(
                "SSH_CONNECT_FAILED",
                f"Failed to connect to HLK Controller {self._settings.user}@{self._settings.host}:{self._settings.port}: {exc}",
                hint="Verify sshd is running on the HLK Controller and TCP port 22 is allowed in Windows Firewall.",
            ) from exc

        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
        return client

    def _sync_worker_script_locked(self, client: paramiko.SSHClient) -> str:
        script_text, digest = load_worker_script()
        sftp = client.open_sftp()
        try:
            remote_dir = ".hlk_tools"
            try:
                sftp.stat(remote_dir)
            except FileNotFoundError:
                sftp.mkdir(remote_dir)

            remote_rel = posixpath.join(remote_dir, f"hlk_worker_{digest}.ps1")
            need_upload = False
            try:
                sftp.stat(remote_rel)
            except FileNotFoundError:
                need_upload = True

            if need_upload:
                with sftp.open(remote_rel, "wb") as fh:
                    fh.write(b"\xef\xbb\xbf" + script_text.encode("utf-8"))

            remote_abs = sftp.normalize(remote_rel)
        finally:
            sftp.close()

        if remote_abs.startswith("/") and len(remote_abs) > 2 and remote_abs[2] == ":":
            remote_abs = remote_abs[1:]
        return remote_abs.replace("/", "\\")

    def _is_alive_locked(self) -> bool:
        if self._client is None or self._rpc_chan is None:
            return False
        transport = self._client.get_transport()
        if transport is None or not transport.is_active():
            return False
        return not self._rpc_chan.closed

    def _start_locked(self) -> None:
        if self._is_alive_locked():
            return
        self._stop_locked()

        client = self._connect_ssh_locked()
        try:
            remote_script = self._sync_worker_script_locked(client)
            # Keep POWERSHELL_64 unquoted so the command works under both cmd.exe and pwsh DefaultShell
            extra_args: list[str] = []
            if self._settings.controller_name:
                extra_args.append(f'-ControllerName "{self._settings.controller_name}"')
            if self._settings.studio_dir:
                extra_args.append(f'-StudioDir "{self._settings.studio_dir}"')
            extra = (" " + " ".join(extra_args)) if extra_args else ""
            full_cmd = (
                f"{POWERSHELL_64} -NoProfile -NonInteractive -ExecutionPolicy Bypass "
                f'-File "{remote_script}"{extra}'
            )

            _, stdout, stderr = client.exec_command(full_cmd)
            stdout.channel.settimeout(self._settings.command_timeout)
            self._client = client
            self._proc_stdout = stdout
            self._proc_stderr = stderr

            ready_frame = self._read_frame_from(stdout, READY_PREFIX, is_binary=False)
            ready_data = ready_frame.get("data", {})
            port = int(ready_data["port"])
            self._session_token = str(ready_data["token"])
            self._ready_info = ready_data

            transport = client.get_transport()
            assert transport is not None
            rpc_chan = transport.open_channel("direct-tcpip", ("127.0.0.1", port), ("127.0.0.1", 0))
            rpc_chan.settimeout(self._settings.command_timeout)
            self._rpc_chan = rpc_chan
            self._rpc_reader = rpc_chan.makefile("rb")
            self._rpc_writer = rpc_chan.makefile("wb")
        except Exception:
            client.close()
            self._stop_locked()
            raise

    def _read_frame_from(self, stream: Any, prefix: str, *, is_binary: bool) -> dict[str, Any]:
        noise: list[str] = []
        while True:
            try:
                raw = stream.readline()
            except TimeoutError as exc:
                self._stop_locked()
                raise TransportError(
                    "WORKER_TIMEOUT",
                    f"Timed out waiting for response from HLK worker after {self._settings.command_timeout}s.",
                    hint="The HLK Controller may be busy or a connection dropped. The worker will auto-restart on the next call.",
                ) from exc

            if not raw:
                err_text = ""
                with contextlib.suppress(OSError, paramiko.SSHException):
                    if self._proc_stderr is not None:
                        err_text = self._proc_stderr.read().decode("utf-8", errors="replace").strip()
                self._stop_locked()
                raise TransportError(
                    "WORKER_DISCONNECTED",
                    "Remote HLK PowerShell worker exited unexpectedly.",
                    hint="Check HLK Controller services (HLKsvc, MSSQLSERVER, WTTServer) and ObjectModel DLL installation.",
                    details={"stderr": err_text[:2000], "stdout_tail": noise[-10:]},
                )

            line = raw.decode("utf-8", errors="replace") if is_binary else raw
            stripped = line.strip()
            if stripped.startswith(prefix):
                data = json.loads(stripped[len(prefix) :])
                if not data.get("ok", True):
                    err = data.get("error", {})
                    raise HLKError(
                        err.get("code", "WORKER_ERROR"),
                        err.get("message", "Unknown HLK worker error"),
                        hint=err.get("hint"),
                        details=err.get("details"),
                    )
                return data
            if stripped:
                noise.append(stripped)

    def _stop_locked(self) -> None:
        if self._rpc_writer is not None:
            with contextlib.suppress(OSError, paramiko.SSHException):
                self._rpc_writer.close()
        if self._rpc_reader is not None:
            with contextlib.suppress(OSError, paramiko.SSHException):
                self._rpc_reader.close()
        if self._rpc_chan is not None:
            with contextlib.suppress(OSError, paramiko.SSHException):
                self._rpc_chan.close()
        if self._client is not None:
            with contextlib.suppress(OSError, paramiko.SSHException):
                self._client.close()
        self._client = None
        self._proc_stdout = None
        self._proc_stderr = None
        self._rpc_chan = None
        self._rpc_reader = None
        self._rpc_writer = None
        self._session_token = ""
        self._ready_info = None

    def request(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            for attempt in range(2):
                self._start_locked()
                req = {
                    "id": uuid.uuid4().hex[:8],
                    "token": self._session_token,
                    "action": action,
                    "params": params or {},
                }
                try:
                    payload = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
                    self._rpc_writer.write(payload)
                    self._rpc_writer.flush()
                    frame = self._read_frame_from(self._rpc_reader, RESPONSE_PREFIX, is_binary=True)
                    return frame.get("data", {})
                except TransportError:
                    self._stop_locked()
                    if attempt == 1:
                        raise
                except OSError as exc:
                    self._stop_locked()
                    if attempt == 1:
                        raise TransportError(
                            "SSH_IO_ERROR",
                            f"SSH worker I/O error: {exc}",
                        ) from exc
            raise TransportError("SSH_RETRY_EXHAUSTED", "Failed communicating with HLK SSH worker.")

    def upload_file(self, local_path: str, remote_path: str) -> dict[str, Any]:
        src = Path(local_path).expanduser().resolve()
        if not src.is_file():
            raise HLKError("FILE_NOT_FOUND", f"Local file not found: {src}")

        with self._lock:
            self._start_locked()
            assert self._client is not None
            sftp = self._client.open_sftp()
            try:
                norm = remote_path.replace("\\", "/")
                sftp_path = "/" + norm if len(norm) >= 2 and norm[1] == ":" else norm
                parent = posixpath.dirname(sftp_path)
                if parent and parent not in ("/", "."):
                    self._ensure_remote_dir(sftp, parent)

                sftp.put(str(src), sftp_path)
                size = os.path.getsize(src)
            finally:
                sftp.close()
        return {"local_path": str(src), "remote_path": remote_path, "bytes": size}

    def download_file(self, remote_path: str, local_path: str) -> dict[str, Any]:
        dst = Path(local_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self._start_locked()
            assert self._client is not None
            sftp = self._client.open_sftp()
            try:
                norm = remote_path.replace("\\", "/")
                sftp_path = "/" + norm if len(norm) >= 2 and norm[1] == ":" else norm
                try:
                    sftp.get(sftp_path, str(dst))
                except FileNotFoundError as exc:
                    raise HLKError("FILE_NOT_FOUND", f"Remote file not found on Controller: {remote_path}") from exc
                size = os.path.getsize(dst)
            finally:
                sftp.close()
        return {"remote_path": remote_path, "local_path": str(dst), "bytes": size}

    @staticmethod
    def _ensure_remote_dir(sftp: paramiko.SFTPClient, remote_dir: str) -> None:
        parts = remote_dir.strip("/").split("/")
        cur = "/" if remote_dir.startswith("/") else ""
        for idx, part in enumerate(parts):
            cur = f"{cur}{part}" if cur.endswith("/") or cur == "" else f"{cur}/{part}"
            if idx == 0 and part.endswith(":"):
                continue
            try:
                sftp.stat(cur)
            except FileNotFoundError:
                sftp.mkdir(cur)

    def close(self) -> None:
        with self._lock:
            self._stop_locked()
