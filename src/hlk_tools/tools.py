"""Shared HLK runtime and tool handler implementations reused by both MCP server and CLI."""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from hlk_tools.config import HLKSettings
from hlk_tools.errors import GuardrailError, HLKError
from hlk_tools.provisioning.service import ProvisioningService
from hlk_tools.transports import ControllerTransport, create_transport
from hlk_tools.wtl_parser import parse_wtl_file

MACHINE_STATUSES: tuple[str, ...] = ("Ready", "NotReady")
EXPORT_HLKX_MODES: tuple[str, ...] = ("full", "partial_tests", "partial_results")
PROVISIONING_STEPS: tuple[str, ...] = (
    "sync_hosts",
    "configure_network",
    "install_client",
    "configure_power",
    "enable_testsigning",
    "configure_autologon",
    "onboard_to_pool",
)

ProvisioningStep = Literal[
    "sync_hosts",
    "configure_network",
    "install_client",
    "configure_power",
    "enable_testsigning",
    "configure_autologon",
    "onboard_to_pool",
]


class HLKRuntime:
    """Holds settings, transport, provisioning service, and guardrail helpers."""

    def __init__(self, settings: HLKSettings, transport: ControllerTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport or create_transport(settings)
        self.provisioning = ProvisioningService(settings, self.transport)

    def require_writable(self, action: str) -> None:
        if self.settings.read_only:
            raise GuardrailError(
                "READ_ONLY_MODE",
                f"Action '{action}' is blocked because HLK_READ_ONLY=true.",
                hint="Set HLK_READ_ONLY=false to enable mutating HLK operations.",
            )

    def require_provisioning_enabled(self) -> None:
        self.require_writable("provision_test_machine")
        if not self.settings.enable_provisioning:
            raise GuardrailError(
                "PROVISIONING_DISABLED",
                "Test-machine provisioning is disabled (HLK_ENABLE_PROVISIONING=false).",
                hint="Set HLK_ENABLE_PROVISIONING=true to allow remote test-machine setup changes. diagnose_test_machine remains available.",
            )

    def run(self, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            data = fn()
            return {"ok": True, **data}
        except HLKError as exc:
            return exc.to_dict()
        except Exception as exc:  # noqa: BLE001
            return HLKError("INTERNAL_ERROR", str(exc)).to_dict()

    def close(self) -> None:
        self.transport.close()


class HLKTools:
    """Protocol-agnostic HLK tool handlers shared by the MCP server and CLI."""

    def __init__(self, runtime: HLKRuntime) -> None:
        self.rt = runtime

    # ---- 1. Controller & Machine Pool Tools ----

    def get_controller_info(self) -> dict[str, Any]:
        """Return HLK Controller hostname, HLK ObjectModel version, active transport, and guardrail settings."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            info = rt.transport.get_controller_info()
            info["guardrails"] = {
                "transport": rt.settings.transport,
                "read_only": rt.settings.read_only,
                "max_schedule_count": rt.settings.max_schedule_count,
                "enable_provisioning": rt.settings.enable_provisioning,
            }
            return info

        return rt.run(_call)

    def list_pools_and_machines(self) -> dict[str, Any]:
        """List all HLK machine pools and registered test machines with their OS, pool, and Ready/NotReady status."""
        rt = self.rt
        return rt.run(lambda: rt.transport.request("list_pools_and_machines"))

    def move_machine(
        self,
        machine_name: str,
        target_pool: str,
        create_pool_if_missing: bool = False,
    ) -> dict[str, Any]:
        """Move a registered test machine into a target HLK machine pool (e.g. out of 'Default Pool')."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("move_machine")
            return rt.transport.request(
                "move_machine",
                {
                    "machine_name": machine_name,
                    "target_pool": target_pool,
                    "create_pool_if_missing": create_pool_if_missing,
                },
            )

        return rt.run(_call)

    def set_machine_status(
        self,
        machine_name: str,
        status: Literal["Ready", "NotReady"],
        timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Set a test machine's HLK status to 'Ready' or 'NotReady'."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("set_machine_status")
            return rt.transport.request(
                "set_machine_status",
                {"machine_name": machine_name, "status": status, "timeout_ms": timeout_ms},
            )

        return rt.run(_call)

    # ---- 2. Project & Target Tools ----

    def list_projects(self) -> dict[str, Any]:
        """List all HLK projects on the Controller, including status, product instance count, and whether a playlist is loaded."""
        rt = self.rt
        return rt.run(lambda: rt.transport.request("list_projects"))

    def create_project(
        self,
        project_name: str,
        is_windows_driver_project: bool = False,
    ) -> dict[str, Any]:
        """Create a new HLK project on the Controller."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("create_project")
            return rt.transport.request(
                "create_project",
                {
                    "project_name": project_name,
                    "is_windows_driver_project": is_windows_driver_project,
                },
            )

        return rt.run(_call)

    def delete_project(self, project_name: str, confirm: bool = False) -> dict[str, Any]:
        """Permanently delete an HLK project and its results. Requires confirm=True."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("delete_project")
            if not confirm:
                raise GuardrailError(
                    "CONFIRMATION_REQUIRED",
                    f"Refusing to delete project '{project_name}' without confirm=True.",
                    hint="Confirm with the user and re-invoke with confirm=True.",
                )
            return rt.transport.request("delete_project", {"project_name": project_name})

        return rt.run(_call)

    def list_available_targets(
        self,
        pool_name: str | None = None,
        machine_name: str | None = None,
        target_type: str | None = None,
        keyword: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Discover available devices, drivers, or systems on test machines that can be added to a project."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "list_available_targets",
                {
                    "pool_name": pool_name,
                    "machine_name": machine_name,
                    "target_type": target_type,
                    "keyword": keyword,
                    "limit": limit,
                },
            )
        )

    def list_project_targets(self, project_name: str) -> dict[str, Any]:
        """List targets (devices/GPUs/systems) already added to an HLK project, along with their machine and PCI/Hardware key."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request("list_project_targets", {"project_name": project_name})
        )

    def add_target_to_project(
        self,
        project_name: str,
        machine_name: str,
        target_key: str,
        product_instance_name: str | None = None,
    ) -> dict[str, Any]:
        """Add a target (identified by machine_name and target_key from list_available_targets) to an HLK project."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("add_target_to_project")
            return rt.transport.request(
                "add_target_to_project",
                {
                    "project_name": project_name,
                    "machine_name": machine_name,
                    "target_key": target_key,
                    "product_instance_name": product_instance_name,
                },
            )

        return rt.run(_call)

    # ---- 3. Playlist Tools ----

    def list_playlists(self, dirs: list[str] | None = None) -> dict[str, Any]:
        """Discover HLK playlist XML files available on the Controller host."""
        rt = self.rt
        search_dirs = dirs or rt.settings.parsed_playlist_dirs()
        return rt.run(lambda: rt.transport.request("list_playlists", {"dirs": search_dirs}))

    def upload_playlist(self, local_path: str, remote_path: str) -> dict[str, Any]:
        """Upload a local playlist XML file to the HLK Controller host (via SFTP in ssh mode, or copy in local mode)."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("upload_playlist")
            return rt.transport.upload_file(local_path, remote_path)

        return rt.run(_call)

    def preview_playlist_matches(
        self,
        project_name: str,
        playlist_path: str,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Preview which tests in a project match a given playlist XML without modifying the project."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "preview_playlist_matches",
                {
                    "project_name": project_name,
                    "playlist_path": playlist_path,
                    "limit": limit,
                },
            )
        )

    def load_playlist(
        self,
        project_name: str,
        playlist_path: str,
        remove_existing_tests_not_in_playlist: bool = False,
        disable_feature_detection: bool = False,
    ) -> dict[str, Any]:
        """Load and apply an HLK playlist XML file onto a project via PlaylistManager.LoadPlaylist."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("load_playlist")
            return rt.transport.request(
                "load_playlist",
                {
                    "project_name": project_name,
                    "playlist_path": playlist_path,
                    "remove_existing_tests_not_in_playlist": remove_existing_tests_not_in_playlist,
                    "disable_feature_detection": disable_feature_detection,
                },
            )

        return rt.run(_call)

    def unload_playlist(self, project_name: str) -> dict[str, Any]:
        """Unload the currently active playlist from an HLK project."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("unload_playlist")
            return rt.transport.request("unload_playlist", {"project_name": project_name})

        return rt.run(_call)

    # ---- 4. Smart Test Discovery, Scheduling & Logs ----

    def summarize_tests(self, project_name: str) -> dict[str, Any]:
        """Aggregate a project's tests by status, category prefix, machine, and total estimated runtime. Use this first on large projects."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request("summarize_tests", {"project_name": project_name})
        )

    def search_tests(
        self,
        project_name: str,
        query: str | None = None,
        status: str | None = None,
        machine_name: str | None = None,
        target_keyword: str | None = None,
        max_runtime_minutes: float | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Search and filter tests in a project by regex/keyword, status (NotRun/Passed/Failed/InQueue/Running), target machine/device, and max runtime."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "search_tests",
                {
                    "project_name": project_name,
                    "query": query,
                    "status": status,
                    "machine_name": machine_name,
                    "target_keyword": target_keyword,
                    "max_runtime_minutes": max_runtime_minutes,
                    "offset": offset,
                    "limit": min(limit, 200),
                },
            )
        )

    def get_test_details(self, project_name: str, test_id: str) -> dict[str, Any]:
        """Inspect a single test's description, required parameters, targets, risk flags, and recent run results."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "get_test_details", {"project_name": project_name, "test_id": test_id}
            )
        )

    def schedule_tests(
        self,
        project_name: str,
        test_ids: list[str],
        machine_names: list[str] | None = None,
        target_key: str | None = None,
        parameters: dict[str, str] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Asynchronously queue selected tests by test id or instance_id. Defaults to dry_run=True to preview runtime, target devices, and risk flags before execution."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            if not test_ids:
                raise HLKError("EMPTY_TEST_LIST", "test_ids must contain at least one test ID.")
            if not dry_run:
                rt.require_writable("schedule_tests")
                if len(test_ids) > rt.settings.max_schedule_count:
                    raise GuardrailError(
                        "BATCH_LIMIT_EXCEEDED",
                        f"Requested {len(test_ids)} tests, exceeding HLK_MAX_SCHEDULE_COUNT={rt.settings.max_schedule_count}.",
                        hint="Split into smaller batches or increase HLK_MAX_SCHEDULE_COUNT.",
                    )
            return rt.transport.request(
                "schedule_tests",
                {
                    "project_name": project_name,
                    "test_ids": test_ids,
                    "machine_names": machine_names or [],
                    "target_key": target_key,
                    "parameters": parameters or {},
                    "dry_run": dry_run,
                },
            )

        return rt.run(_call)

    def get_run_status(
        self,
        project_name: str,
        status: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Check project execution status, Pass/Fail/Running/InQueue counts, and latest test results."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "get_run_status",
                {"project_name": project_name, "status": status, "limit": min(limit, 200)},
            )
        )

    def cancel_tests(
        self,
        project_name: str,
        result_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Cancel running or queued test results in a project. If result_ids is omitted, cancels all active runs in the project."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            rt.require_writable("cancel_tests")
            return rt.transport.request(
                "cancel_tests",
                {"project_name": project_name, "result_ids": result_ids or []},
            )

        return rt.run(_call)

    def get_failure_logs(
        self,
        project_name: str,
        result_id: str | None = None,
        test_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Fetch failed test results with failed task error messages, bugcheck flag, and attached log filenames (e.g. Te.wtl)."""
        rt = self.rt
        return rt.run(
            lambda: rt.transport.request(
                "get_failure_logs",
                {
                    "project_name": project_name,
                    "result_id": result_id,
                    "test_id": test_id,
                    "limit": min(limit, 50),
                },
            )
        )

    def parse_wtl_log(
        self,
        project_name: str | None = None,
        result_id: str | None = None,
        log_name: str | None = None,
        remote_log_path: str | None = None,
        local_log_path: str | None = None,
        keyword: str | None = None,
        include_messages: bool = False,
        max_errors: int = 50,
        max_warnings: int = 20,
        max_messages: int = 50,
        context_messages: int = 5,
    ) -> dict[str, Any]:
        """Extract and parse a Windows Test Log (.wtl / WTT-Logger XML) into structured rollup counts, failed subtests, errors with source file/line/HRESULT, warnings, and surrounding context messages. Provide either (project_name + result_id), remote_log_path on the Controller, or local_log_path."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            parse_kwargs = {
                "keyword": keyword,
                "include_messages": include_messages,
                "max_errors": min(max_errors, 200),
                "max_warnings": min(max_warnings, 100),
                "max_messages": min(max_messages, 200),
                "context_messages": min(context_messages, 20),
            }
            if local_log_path:
                src = Path(local_log_path).expanduser().resolve()
                if not src.is_file():
                    raise HLKError("FILE_NOT_FOUND", f"Local log file not found: {src}")
                parsed = parse_wtl_file(src, **parse_kwargs)
                return {"source": "local_file", "local_log_path": str(src), **parsed}

            extracted_meta: dict[str, Any] = {}
            temp_remote_path: str | None = None
            target_remote_path: str | None = remote_log_path

            if not target_remote_path:
                if not project_name or not result_id:
                    raise HLKError(
                        "MISSING_LOG_SOURCE",
                        "Provide either (project_name and result_id), remote_log_path, or local_log_path.",
                    )
                extracted_meta = rt.transport.request(
                    "extract_result_log",
                    {
                        "project_name": project_name,
                        "result_id": result_id,
                        "log_name": log_name or "",
                    },
                )
                target_remote_path = extracted_meta["remote_path"]
                temp_remote_path = target_remote_path

            with tempfile.TemporaryDirectory(prefix="hlk_wtl_") as tmp_dir:
                local_tmp = Path(tmp_dir) / Path(target_remote_path.replace("\\", "/")).name
                try:
                    rt.transport.download_file(target_remote_path, str(local_tmp))
                    parsed = parse_wtl_file(local_tmp, **parse_kwargs)
                finally:
                    if temp_remote_path:
                        with contextlib.suppress(Exception):
                            rt.transport.request("delete_temp_file", {"path": temp_remote_path})

            resp: dict[str, Any] = {
                "source": "test_result" if extracted_meta else "remote_file",
                **parsed,
            }
            if extracted_meta:
                resp.update(
                    {
                        "project_name": extracted_meta.get("project_name"),
                        "result_id": extracted_meta.get("result_id"),
                        "test_name": extracted_meta.get("test_name"),
                        "result_status": extracted_meta.get("result_status"),
                        "log_name": extracted_meta.get("log_name"),
                        "task_name": extracted_meta.get("task_name"),
                        "available_logs": extracted_meta.get("available_logs", []),
                    }
                )
            else:
                resp["remote_log_path"] = target_remote_path
            return resp

        return rt.run(_call)

    def export_hlkx(
        self,
        project_name: str,
        output_path: str,
        mode: Literal["full", "partial_tests", "partial_results"] = "full",
        test_ids: list[str] | None = None,
        result_ids: list[str] | None = None,
        supplemental_dir: str | None = None,
        download_to_local_path: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Package and export an HLK project (full or partial tests/results) into an .hlkx submission package via PackageWriter. Optionally downloads the .hlkx file to the local machine."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            if not dry_run:
                rt.require_writable("export_hlkx")
            res = rt.transport.request(
                "export_hlkx",
                {
                    "project_name": project_name,
                    "output_path": output_path,
                    "mode": mode,
                    "test_ids": test_ids or [],
                    "result_ids": result_ids or [],
                    "supplemental_dir": supplemental_dir or "",
                    "dry_run": dry_run,
                },
            )
            if not dry_run and download_to_local_path:
                dl = rt.transport.download_file(res["output_path"], download_to_local_path)
                res["downloaded_local_path"] = dl["local_path"]
                res["downloaded_bytes"] = dl["bytes"]
            return res

        return rt.run(_call)

    # ---- 5. Test-Machine (SUT) Diagnostics & Provisioning ----

    def list_configured_clients(self) -> dict[str, Any]:
        """List test-machine aliases configured in HLK_CLIENTS_FILE (never exposes passwords)."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            profiles = rt.settings.load_client_profiles()
            items = [
                {
                    "alias": alias,
                    "host": p.host,
                    "port": p.port,
                    "user": p.user,
                    "auth": "key" if p.key_path else ("password" if p.password else "default"),
                    "description": p.description or "",
                }
                for alias, p in sorted(profiles.items())
            ]
            return {"clients_file": rt.settings.clients_file, "clients": items}

        return rt.run(_call)

    def diagnose_test_machine(
        self,
        client_alias: str | None = None,
        client_host: str | None = None,
        client_user: str | None = None,
        client_password: str | None = None,
        client_key_path: str | None = None,
        client_port: int = 22,
    ) -> dict[str, Any]:
        """Run a read-only HLK readiness check on a Windows test machine (admin check, DNS/hosts, SMB 445, HLKsvc, DTMLLUAdminUser, SecureBoot/testsigning, Controller registration)."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            profile = rt.provisioning.resolve_client_profile(
                client_alias=client_alias,
                client_host=client_host,
                client_user=client_user,
                client_password=client_password,
                client_key_path=client_key_path,
                client_port=client_port,
            )
            return rt.provisioning.diagnose_test_machine(profile)

        return rt.run(_call)

    def provision_test_machine(
        self,
        steps: list[ProvisioningStep],
        dry_run: bool = True,
        client_alias: str | None = None,
        client_host: str | None = None,
        client_user: str | None = None,
        client_password: str | None = None,
        client_key_path: str | None = None,
        client_port: int = 22,
        target_pool: str | None = None,
        autologon_user: str | None = None,
        autologon_password: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently configure a Windows test machine for HLK (bidirectional hosts, Private network/SMB, silent HLK Client install, power settings, testsigning, optional AutoLogon, pool onboarding). Defaults to dry_run=True."""
        rt = self.rt

        def _call() -> dict[str, Any]:
            if not dry_run:
                rt.require_provisioning_enabled()
            profile = rt.provisioning.resolve_client_profile(
                client_alias=client_alias,
                client_host=client_host,
                client_user=client_user,
                client_password=client_password,
                client_key_path=client_key_path,
                client_port=client_port,
            )
            return rt.provisioning.provision_test_machine(
                profile,
                steps=list(steps),
                dry_run=dry_run,
                target_pool=target_pool,
                autologon_user=autologon_user,
                autologon_password=autologon_password,
            )

        return rt.run(_call)
