"""Local 64-bit Windows PowerShell 5.1 persistent worker transport."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from hlk_tools.config import HLKSettings
from hlk_tools.errors import HLKError, TransportError
from hlk_tools.transports.base import READY_PREFIX, RESPONSE_PREFIX, ControllerTransport
from hlk_tools.worker import load_worker_script

POWERSHELL_64 = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


class LocalTransport(ControllerTransport):
    """Runs hlk_worker.ps1 locally and communicates over an authenticated 127.0.0.1 TCP socket."""

    def __init__(self, settings: HLKSettings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._sock: socket.socket | None = None
        self._reader: Any = None
        self._writer: Any = None
        self._session_token: str = ""
        self._ready_info: dict[str, Any] | None = None

    def _ensure_script(self) -> Path:
        script_text, digest = load_worker_script()
        target = Path(tempfile.gettempdir()) / f"hlk_tools_worker_{digest}.ps1"
        if not target.exists():
            target.write_text(script_text, encoding="utf-8-sig")
        return target

    def _start_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._sock is not None:
            return
        self._stop_locked()

        if os.name != "nt":
            raise TransportError(
                "UNSUPPORTED_OS",
                "Local HLK transport requires 64-bit Windows with HLK Studio/Controller installed.",
                hint="Use HLK_TRANSPORT=ssh to connect to a Windows HLK Controller, or HLK_TRANSPORT=mock for offline testing.",
            )
        if not Path(POWERSHELL_64).exists():
            raise TransportError(
                "POWERSHELL_NOT_FOUND",
                f"64-bit Windows PowerShell 5.1 not found at {POWERSHELL_64}.",
            )

        script_path = self._ensure_script()
        env = os.environ.copy()
        if self._settings.controller_name:
            env["HLK_CONTROLLER_NAME"] = self._settings.controller_name
        if self._settings.studio_dir:
            env["HLK_STUDIO_DIR"] = self._settings.studio_dir

        self._proc = subprocess.Popen(
            [
                POWERSHELL_64,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        assert self._proc.stdout is not None
        ready = self._read_frame_from(self._proc.stdout, READY_PREFIX, is_binary=False)
        ready_data = ready.get("data", {})
        port = int(ready_data["port"])
        self._session_token = str(ready_data["token"])
        self._ready_info = ready_data

        sock = socket.create_connection(("127.0.0.1", port), timeout=self._settings.command_timeout)
        self._sock = sock
        self._reader = sock.makefile("rb")
        self._writer = sock.makefile("wb")

    def _read_frame_from(self, stream: Any, prefix: str, *, is_binary: bool) -> dict[str, Any]:
        noise: list[str] = []
        while True:
            raw = stream.readline()
            if not raw:
                stderr_text = ""
                if self._proc is not None and self._proc.stderr is not None:
                    with contextlib.suppress(OSError):
                        stderr_text = self._proc.stderr.read().strip()
                self._stop_locked()
                raise TransportError(
                    "WORKER_EXITED",
                    "Local HLK PowerShell worker exited unexpectedly.",
                    hint="Verify HLK Studio/Controller is installed and ObjectModel DLLs are accessible.",
                    details={"stderr": stderr_text[:2000], "stdout_tail": noise[-10:]},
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
        for obj in (self._writer, self._reader, self._sock):
            if obj is not None:
                with contextlib.suppress(OSError):
                    obj.close()
        self._writer = None
        self._reader = None
        self._sock = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                with contextlib.suppress(OSError):
                    self._proc.kill()
            self._proc = None
        self._session_token = ""
        self._ready_info = None

    def request(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._start_locked()
            req = {
                "id": uuid.uuid4().hex[:8],
                "token": self._session_token,
                "action": action,
                "params": params or {},
            }
            try:
                payload = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
                self._writer.write(payload)
                self._writer.flush()
            except OSError as exc:
                self._stop_locked()
                raise TransportError(
                    "WORKER_WRITE_FAILED",
                    f"Failed writing request to local HLK worker: {exc}",
                ) from exc

            frame = self._read_frame_from(self._reader, RESPONSE_PREFIX, is_binary=True)
            return frame.get("data", {})

    def upload_file(self, local_path: str, remote_path: str) -> dict[str, Any]:
        src = Path(local_path).expanduser().resolve()
        if not src.is_file():
            raise HLKError("FILE_NOT_FOUND", f"Local file not found: {src}")
        dst = Path(remote_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"local_path": str(src), "remote_path": str(dst), "bytes": dst.stat().st_size}

    def download_file(self, remote_path: str, local_path: str) -> dict[str, Any]:
        src = Path(remote_path).expanduser().resolve()
        if not src.is_file():
            raise HLKError("FILE_NOT_FOUND", f"Controller file not found: {src}")
        dst = Path(local_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src != dst:
            shutil.copy2(src, dst)
        return {"remote_path": str(src), "local_path": str(dst), "bytes": dst.stat().st_size}

    def close(self) -> None:
        with self._lock:
            self._stop_locked()
