"""FastMCP server exposing Windows HLK orchestration and test-machine provisioning tools."""

from __future__ import annotations

import argparse
import atexit
from collections.abc import Callable
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from mcp.types import ToolAnnotations

from hlk_tools import __version__
from hlk_tools.config import HLKSettings
from hlk_tools.tools import HLKRuntime, HLKTools
from hlk_tools.transports import ControllerTransport


def _annotations(
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> ToolAnnotations:
    if "read_only_hint" in ToolAnnotations.model_fields:
        return ToolAnnotations(
            read_only_hint=read_only,
            destructive_hint=destructive,
            idempotent_hint=idempotent,
            open_world_hint=open_world,
        )
    return ToolAnnotations(  # type: ignore[call-arg]
        readOnlyHint=read_only,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=open_world,
    )


READ_ONLY = _annotations(read_only=True, destructive=False, idempotent=True, open_world=False)
WRITE_IDEMPOTENT = _annotations(read_only=False, destructive=False, idempotent=True, open_world=False)
WRITE_MUTATING = _annotations(read_only=False, destructive=False, idempotent=False, open_world=False)
DESTRUCTIVE = _annotations(read_only=False, destructive=True, idempotent=False, open_world=False)


def create_server(
    settings: HLKSettings | None = None,
    transport: ControllerTransport | None = None,
) -> tuple[MCPServer, HLKRuntime]:
    """Create a configured MCPServer instance and its runtime."""
    cfg = settings or HLKSettings()
    rt = HLKRuntime(cfg, transport=transport)
    atexit.register(rt.close)
    tools = HLKTools(rt)

    mcp = MCPServer(
        "hlk-tools",
        instructions=(
            "Windows Hardware Lab Kit (HLK / WHQL) orchestration server. "
            "For projects with hundreds or thousands of tests, ALWAYS start with "
            "`summarize_tests` before calling `search_tests` with targeted filters. "
            "Before scheduling tests, call `schedule_tests` with `dry_run=True` to review "
            "selected tests, target devices/machines, estimated runtime, and risk flags."
        ),
    )

    registrations: list[tuple[Callable[..., dict[str, Any]], ToolAnnotations]] = [
        # ---- 1. Controller & Machine Pool Tools ----
        (tools.get_controller_info, READ_ONLY),
        (tools.list_pools_and_machines, READ_ONLY),
        (tools.move_machine, WRITE_IDEMPOTENT),
        (tools.set_machine_status, WRITE_IDEMPOTENT),
        # ---- 2. Project & Target Tools ----
        (tools.list_projects, READ_ONLY),
        (tools.create_project, WRITE_MUTATING),
        (tools.delete_project, DESTRUCTIVE),
        (tools.list_available_targets, READ_ONLY),
        (tools.list_project_targets, READ_ONLY),
        (tools.add_target_to_project, WRITE_MUTATING),
        # ---- 3. Playlist Tools ----
        (tools.list_playlists, READ_ONLY),
        (tools.upload_playlist, WRITE_MUTATING),
        (tools.preview_playlist_matches, READ_ONLY),
        (tools.load_playlist, WRITE_IDEMPOTENT),
        (tools.unload_playlist, WRITE_IDEMPOTENT),
        # ---- 4. Smart Test Discovery, Scheduling & Logs ----
        (tools.summarize_tests, READ_ONLY),
        (tools.search_tests, READ_ONLY),
        (tools.get_test_details, READ_ONLY),
        (tools.schedule_tests, WRITE_MUTATING),
        (tools.get_run_status, READ_ONLY),
        (tools.cancel_tests, DESTRUCTIVE),
        (tools.get_failure_logs, READ_ONLY),
        (tools.parse_wtl_log, READ_ONLY),
        (tools.export_hlkx, WRITE_MUTATING),
        # ---- 5. Test-Machine (SUT) Diagnostics & Provisioning ----
        (tools.list_configured_clients, READ_ONLY),
        (tools.diagnose_test_machine, READ_ONLY),
        (tools.provision_test_machine, DESTRUCTIVE),
    ]
    for handler, tool_annotations in registrations:
        mcp.tool(annotations=tool_annotations)(handler)

    # ---- 6. Built-in MCP Prompts ----

    @mcp.prompt()
    def select_tests_by_intent(project_name: str, intent: str) -> str:
        """Guide the AI to inspect a large HLK project, select tests matching user intent, and preview before scheduling."""
        return (
            f"You are helping run Windows HLK tests in project '{project_name}'.\n"
            f"User intent: {intent}\n\n"
            "Follow this workflow:\n"
            "1. Call `list_project_targets` and `summarize_tests` to understand the devices, machines, and test categories.\n"
            "2. Use `search_tests` (or `preview_playlist_matches` if a playlist applies) with targeted filters to select matching tests.\n"
            "3. For any selected test with special config or parameters, call `get_test_details`.\n"
            "4. Call `schedule_tests` with `dry_run=True` first and present a clear table of selected tests, target machine/device, estimated total runtime, and any risk flags.\n"
            "5. Only call `schedule_tests(..., dry_run=False)` after the user confirms."
        )

    @mcp.prompt()
    def triage_hlk_failures(project_name: str) -> str:
        """Guide the AI to gather and categorize failed HLK test results."""
        return (
            f"Triage all failed HLK tests in project '{project_name}':\n"
            "1. Call `get_run_status(project_name=..., status='Failed')`.\n"
            "2. Call `get_failure_logs(project_name=...)` to extract failed task errors, bugcheck flags, and log filenames.\n"
            "3. Call `parse_wtl_log(project_name=..., result_id=...)` on key failures to inspect exact HRESULTs, assertions, and preceding log messages.\n"
            "4. Group failures by suspected root cause (driver crash/TDR, missing parameter/config, environment issue, known HLK errata) and propose next steps."
        )

    @mcp.prompt()
    def onboard_new_test_machine(client_host: str, target_pool: str) -> str:
        """Guide the AI to diagnose and safely onboard a Windows test machine into an HLK pool."""
        return (
            f"Onboard test machine '{client_host}' into HLK pool '{target_pool}':\n"
            "1. Call `diagnose_test_machine` first to inspect connectivity, admin rights, HLKsvc, local accounts, and test flags.\n"
            "2. Based on failed/warn checks, call `provision_test_machine` with `dry_run=True` and only the needed steps.\n"
            "3. Show the dry-run plan to the user, and after confirmation run with `dry_run=False`.\n"
            "4. Re-run `diagnose_test_machine` and `list_pools_and_machines` to confirm the machine is Ready."
        )

    return mcp, rt


def main() -> None:
    """CLI entrypoint for the MCP server (`hlk-mcp`, runs over stdio)."""
    parser = argparse.ArgumentParser(
        prog="hlk-mcp",
        description=(
            "hlk-tools MCP server (stdio transport) for Windows HLK / WHQL "
            "test orchestration and test-machine provisioning."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_known_args()
    mcp, _ = create_server()
    mcp.run(transport="stdio")


__all__ = ["HLKRuntime", "HLKTools", "create_server", "main"]


if __name__ == "__main__":
    main()
