"""Thin CLI entrypoint exposing all hlk-tools capabilities directly from the command line."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Sequence
from typing import Any, TextIO

from pydantic import ValidationError

from hlk_tools import __version__
from hlk_tools.config import HLKSettings
from hlk_tools.errors import HLKError
from hlk_tools.tools import (
    EXPORT_HLKX_MODES,
    MACHINE_STATUSES,
    PROVISIONING_STEPS,
    HLKRuntime,
    HLKTools,
)

# Canonical mapping of CLI subcommand name -> HLKTools method name (all 27 MCP tools).
SUBCOMMAND_TO_TOOL: dict[str, str] = {
    # 1. Controller & Machine Pools
    "get-controller-info": "get_controller_info",
    "list-pools-and-machines": "list_pools_and_machines",
    "move-machine": "move_machine",
    "set-machine-status": "set_machine_status",
    # 2. Projects & Targets
    "list-projects": "list_projects",
    "create-project": "create_project",
    "delete-project": "delete_project",
    "list-available-targets": "list_available_targets",
    "list-project-targets": "list_project_targets",
    "add-target-to-project": "add_target_to_project",
    # 3. Playlists
    "list-playlists": "list_playlists",
    "upload-playlist": "upload_playlist",
    "preview-playlist-matches": "preview_playlist_matches",
    "load-playlist": "load_playlist",
    "unload-playlist": "unload_playlist",
    # 4. Smart Test Discovery, Scheduling, Logs & Packaging
    "summarize-tests": "summarize_tests",
    "search-tests": "search_tests",
    "get-test-details": "get_test_details",
    "schedule-tests": "schedule_tests",
    "get-run-status": "get_run_status",
    "cancel-tests": "cancel_tests",
    "get-failure-logs": "get_failure_logs",
    "parse-wtl-log": "parse_wtl_log",
    "export-hlkx": "export_hlkx",
    # 5. Test-Machine (SUT) Diagnostics & Provisioning
    "list-configured-clients": "list_configured_clients",
    "diagnose-test-machine": "diagnose_test_machine",
    "provision-test-machine": "provision_test_machine",
}

_ROOT_EPILOG = """\
Commands (snake_case MCP tool names are also accepted as aliases):

  Controller & Machine Pools:
    get-controller-info       Show Controller name, HLK version, transport, and guardrails
    list-pools-and-machines   List all machine pools and registered test machines
    move-machine              Move a test machine into a target pool
    set-machine-status        Set a test machine status to Ready or NotReady

  Projects & Targets:
    list-projects             List all HLK projects on the Controller
    create-project            Create a new HLK project
    delete-project            Permanently delete a project (requires --confirm)
    list-available-targets    Discover devices/drivers/systems available on machines
    list-project-targets      List targets already added to a project
    add-target-to-project     Add a discovered target to a project

  Playlists:
    list-playlists            Scan Controller directories for playlist XML files
    upload-playlist           Upload a local playlist XML file to the Controller
    preview-playlist-matches  Preview tests matching a playlist without modifying project
    load-playlist             Load and apply a playlist XML onto a project
    unload-playlist           Unload the active playlist from a project

  Tests, Scheduling, Logs & Packaging:
    summarize-tests           Aggregate project tests by status, category, machine, runtime
    search-tests              Filter project tests by regex, status, machine, target, runtime
    get-test-details          Inspect a single test's parameters, targets, risk flags, runs
    schedule-tests            Preview (default --dry-run) or queue selected tests (--execute)
    get-run-status            Check project status, Pass/Fail/Running/InQueue counts, results
    cancel-tests              Cancel active runs by result ID or all active runs in project
    get-failure-logs          Fetch failed test results, task errors, and attached log names
    parse-wtl-log             Extract and parse a .wtl log from result, Controller, or file
    export-hlkx               Export a project into an .hlkx package (with optional download)

  Test-Machine (SUT) Diagnostics & Provisioning:
    list-configured-clients   List test-machine aliases configured in HLK_CLIENTS_FILE
    diagnose-test-machine     Run a read-only HLK readiness check on a test machine
    provision-test-machine    Configure a test machine (default --dry-run; --execute to apply)

Run `hlk <command> --help` for detailed options on any command.
"""


class _CLIUsageError(Exception):
    """Raised for semantic CLI argument errors (exits with code 2)."""


def _add_global_options(parser: argparse.ArgumentParser, *, for_subparser: bool) -> None:
    """Register global output, connection, and guardrail options.

    Adding them to both root (real defaults) and subparsers (SUPPRESS defaults)
    allows flags like `--json` or `--transport mock` before or after the subcommand.
    """
    sup = argparse.SUPPRESS
    hidden = sup if for_subparser else None

    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=sup if for_subparser else False,
        help="Emit structured JSON to stdout (including structured error payloads).",
    )

    if for_subparser:
        group: Any = parser
    else:
        group = parser.add_argument_group(
            "connection & guardrail overrides (default: HLK_* env vars / .env)"
        )

    group.add_argument(
        "--transport",
        choices=("local", "ssh", "mock"),
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_TRANSPORT backend (local, ssh, mock).",
    )
    group.add_argument(
        "--host",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_HOST (SSH Controller hostname/IP).",
    )
    group.add_argument(
        "--port",
        type=int,
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_PORT (SSH port).",
    )
    group.add_argument(
        "--user",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_USER (SSH username).",
    )
    group.add_argument(
        "--password",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_PASSWORD (SSH password).",
    )
    group.add_argument(
        "--key-path",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_KEY_PATH (SSH private key path).",
    )
    group.add_argument(
        "--controller-name",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_CONTROLLER_NAME.",
    )
    group.add_argument(
        "--studio-dir",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_STUDIO_DIR.",
    )
    group.add_argument(
        "--playlist-dirs",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_PLAYLIST_DIRS (comma-separated Controller dirs).",
    )
    group.add_argument(
        "--clients-file",
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_CLIENTS_FILE (JSON file of SUT client aliases).",
    )
    group.add_argument(
        "--read-only",
        dest="read_only",
        action="store_true",
        default=sup if for_subparser else None,
        help=hidden or "Force read-only guardrail mode (block all mutating actions).",
    )
    group.add_argument(
        "--no-read-only",
        dest="read_only",
        action="store_false",
        default=sup if for_subparser else None,
        help=hidden or "Disable read-only guardrail mode (override HLK_READ_ONLY=true).",
    )
    group.add_argument(
        "--max-schedule-count",
        type=int,
        default=sup if for_subparser else None,
        help=hidden or "Override HLK_MAX_SCHEDULE_COUNT.",
    )
    group.add_argument(
        "--enable-provisioning",
        dest="enable_provisioning",
        action="store_true",
        default=sup if for_subparser else None,
        help=hidden or "Enable mutating test-machine provisioning.",
    )
    group.add_argument(
        "--disable-provisioning",
        dest="enable_provisioning",
        action="store_false",
        default=sup if for_subparser else None,
        help=hidden or "Disable mutating test-machine provisioning.",
    )


def _flatten_list(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    items: list[str] = []
    for raw in values:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                items.append(cleaned)
    return items


def _parse_parameters(
    pairs: list[str] | None,
    json_str: str | None,
) -> dict[str, str] | None:
    if not pairs and not json_str:
        return None
    params: dict[str, str] = {}
    if json_str:
        try:
            loaded = json.loads(json_str)
        except json.JSONDecodeError as exc:
            raise _CLIUsageError(f"Invalid --parameters-json value: {exc}") from exc
        if not isinstance(loaded, dict):
            raise _CLIUsageError("--parameters-json must be a JSON object mapping strings to strings.")
        for key, val in loaded.items():
            params[str(key)] = str(val)
    for item in pairs or []:
        if "=" not in item:
            raise _CLIUsageError(f"Invalid --param '{item}': expected KEY=VALUE format.")
        key, val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise _CLIUsageError(f"Invalid --param '{item}': key cannot be empty.")
        params[key] = val
    return params


def _add_project_arg(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    parser.add_argument(
        "--project",
        "--project-name",
        dest="project_name",
        required=required,
        help="HLK project name.",
    )


def _add_client_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--client-alias",
        default=None,
        help="Client alias configured in HLK_CLIENTS_FILE.",
    )
    parser.add_argument("--client-host", default=None, help="SUT SSH hostname or IP.")
    parser.add_argument("--client-user", default=None, help="SUT SSH username.")
    parser.add_argument("--client-password", default=None, help="SUT SSH password.")
    parser.add_argument("--client-key-path", default=None, help="SUT SSH private key path.")
    parser.add_argument("--client-port", type=int, default=22, help="SUT SSH port (default: 22).")


def _add_dry_run_default_true(parser: argparse.ArgumentParser, action_label: str) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=True,
        help=f"Preview without applying changes (default for {action_label}).",
    )
    group.add_argument(
        "--execute",
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help=f"Actually execute {action_label} (disables default dry-run).",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the full CLI ArgumentParser covering all 27 HLK tools."""
    parser = argparse.ArgumentParser(
        prog="hlk",
        description="Command-line interface for Windows HLK / WHQL orchestration (hlk-tools).",
        epilog=_ROOT_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    _add_global_options(parser, for_subparser=False)

    shared = argparse.ArgumentParser(add_help=False)
    _add_global_options(shared, for_subparser=True)

    subparsers = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        required=True,
    )

    def add_cmd(
        name: str,
        handler: Callable[[HLKTools, argparse.Namespace], dict[str, Any]],
        description: str,
    ) -> argparse.ArgumentParser:
        tool_name = SUBCOMMAND_TO_TOOL[name]
        aliases = [tool_name] if tool_name != name else []
        sub = subparsers.add_parser(
            name,
            aliases=aliases,
            parents=[shared],
            description=description,
        )
        sub.set_defaults(_handler=handler, _canonical_command=name)
        return sub

    # ---- 1. Controller & Machine Pool Tools ----

    add_cmd(
        "get-controller-info",
        lambda tools, _: tools.get_controller_info(),
        "Return HLK Controller hostname, HLK ObjectModel version, active transport, and guardrail settings.",
    )

    add_cmd(
        "list-pools-and-machines",
        lambda tools, _: tools.list_pools_and_machines(),
        "List all HLK machine pools and registered test machines with OS, pool, and Ready/NotReady status.",
    )

    p = add_cmd(
        "move-machine",
        lambda tools, args: tools.move_machine(
            machine_name=args.machine_name,
            target_pool=args.target_pool,
            create_pool_if_missing=args.create_pool_if_missing,
        ),
        "Move a registered test machine into a target HLK machine pool.",
    )
    p.add_argument("--machine", "--machine-name", dest="machine_name", required=True, help="Test machine name.")
    p.add_argument("--target-pool", required=True, help="Destination HLK machine pool name.")
    p.add_argument(
        "--create-pool-if-missing",
        action="store_true",
        default=False,
        help="Create the target pool automatically if it does not exist.",
    )

    p = add_cmd(
        "set-machine-status",
        lambda tools, args: tools.set_machine_status(
            machine_name=args.machine_name,
            status=args.status,
            timeout_ms=args.timeout_ms,
        ),
        "Set a test machine's HLK status to Ready or NotReady.",
    )
    p.add_argument("--machine", "--machine-name", dest="machine_name", required=True, help="Test machine name.")
    p.add_argument("--status", choices=MACHINE_STATUSES, required=True, help="Target status (Ready or NotReady).")
    p.add_argument(
        "--timeout-ms",
        type=int,
        default=30000,
        help="Status transition timeout in milliseconds (default: 30000).",
    )

    # ---- 2. Project & Target Tools ----

    add_cmd(
        "list-projects",
        lambda tools, _: tools.list_projects(),
        "List all HLK projects on the Controller, including status and playlist state.",
    )

    p = add_cmd(
        "create-project",
        lambda tools, args: tools.create_project(
            project_name=args.project_name,
            is_windows_driver_project=args.is_windows_driver_project,
        ),
        "Create a new HLK project on the Controller.",
    )
    _add_project_arg(p)
    p.add_argument(
        "--windows-driver",
        "--is-windows-driver-project",
        dest="is_windows_driver_project",
        action="store_true",
        default=False,
        help="Mark the new project as a Windows driver project.",
    )

    p = add_cmd(
        "delete-project",
        lambda tools, args: tools.delete_project(
            project_name=args.project_name,
            confirm=args.confirm,
        ),
        "Permanently delete an HLK project and its results (requires --confirm).",
    )
    _add_project_arg(p)
    p.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help="Required confirmation flag to permanently delete the project.",
    )

    p = add_cmd(
        "list-available-targets",
        lambda tools, args: tools.list_available_targets(
            pool_name=args.pool_name,
            machine_name=args.machine_name,
            target_type=args.target_type,
            keyword=args.keyword,
            limit=args.limit,
        ),
        "Discover available devices, drivers, or systems on test machines.",
    )
    p.add_argument("--pool", "--pool-name", dest="pool_name", default=None, help="Filter by pool name.")
    p.add_argument("--machine", "--machine-name", dest="machine_name", default=None, help="Filter by machine name.")
    p.add_argument("--target-type", default=None, help="Filter by target type (e.g. Device, Driver, System).")
    p.add_argument("--keyword", default=None, help="Filter targets matching keyword in name or key.")
    p.add_argument("--limit", type=int, default=50, help="Maximum targets to return (default: 50).")

    p = add_cmd(
        "list-project-targets",
        lambda tools, args: tools.list_project_targets(project_name=args.project_name),
        "List targets already added to an HLK project.",
    )
    _add_project_arg(p)

    p = add_cmd(
        "add-target-to-project",
        lambda tools, args: tools.add_target_to_project(
            project_name=args.project_name,
            machine_name=args.machine_name,
            target_key=args.target_key,
            product_instance_name=args.product_instance_name,
        ),
        "Add a discovered target to an HLK project.",
    )
    _add_project_arg(p)
    p.add_argument("--machine", "--machine-name", dest="machine_name", required=True, help="Test machine name.")
    p.add_argument("--target-key", required=True, help="Target hardware/PCI key from list-available-targets.")
    p.add_argument(
        "--product-instance-name",
        default=None,
        help="Optional product instance name to attach the target to.",
    )

    # ---- 3. Playlist Tools ----

    p = add_cmd(
        "list-playlists",
        lambda tools, args: tools.list_playlists(dirs=_flatten_list(args.dirs)),
        "Discover HLK playlist XML files available on the Controller host.",
    )
    p.add_argument(
        "--dir",
        "--dirs",
        dest="dirs",
        nargs="+",
        action="extend",
        default=None,
        help="Controller directory paths to scan (repeatable or comma-separated).",
    )

    p = add_cmd(
        "upload-playlist",
        lambda tools, args: tools.upload_playlist(
            local_path=args.local_path,
            remote_path=args.remote_path,
        ),
        "Upload a local playlist XML file to the HLK Controller host.",
    )
    p.add_argument("--local-path", required=True, help="Local playlist XML path.")
    p.add_argument("--remote-path", required=True, help="Destination path on the Controller.")

    p = add_cmd(
        "preview-playlist-matches",
        lambda tools, args: tools.preview_playlist_matches(
            project_name=args.project_name,
            playlist_path=args.playlist_path,
            limit=args.limit,
        ),
        "Preview which tests in a project match a playlist XML without modifying the project.",
    )
    _add_project_arg(p)
    p.add_argument("--playlist-path", required=True, help="Playlist XML path on the Controller.")
    p.add_argument("--limit", type=int, default=50, help="Maximum matched tests to return (default: 50).")

    p = add_cmd(
        "load-playlist",
        lambda tools, args: tools.load_playlist(
            project_name=args.project_name,
            playlist_path=args.playlist_path,
            remove_existing_tests_not_in_playlist=args.remove_existing_tests_not_in_playlist,
            disable_feature_detection=args.disable_feature_detection,
        ),
        "Load and apply an HLK playlist XML file onto a project.",
    )
    _add_project_arg(p)
    p.add_argument("--playlist-path", required=True, help="Playlist XML path on the Controller.")
    p.add_argument(
        "--remove-existing-tests-not-in-playlist",
        action="store_true",
        default=False,
        help="Remove existing tests not listed in the playlist.",
    )
    p.add_argument(
        "--disable-feature-detection",
        action="store_true",
        default=False,
        help="Disable feature detection when loading the playlist.",
    )

    p = add_cmd(
        "unload-playlist",
        lambda tools, args: tools.unload_playlist(project_name=args.project_name),
        "Unload the currently active playlist from an HLK project.",
    )
    _add_project_arg(p)

    # ---- 4. Smart Test Discovery, Scheduling & Logs ----

    p = add_cmd(
        "summarize-tests",
        lambda tools, args: tools.summarize_tests(project_name=args.project_name),
        "Aggregate a project's tests by status, category prefix, machine, and total runtime.",
    )
    _add_project_arg(p)

    p = add_cmd(
        "search-tests",
        lambda tools, args: tools.search_tests(
            project_name=args.project_name,
            query=args.query,
            status=args.status,
            machine_name=args.machine_name,
            target_keyword=args.target_keyword,
            max_runtime_minutes=args.max_runtime_minutes,
            offset=args.offset,
            limit=args.limit,
        ),
        "Search and filter tests in a project by regex, status, machine/device, and max runtime.",
    )
    _add_project_arg(p)
    p.add_argument("--query", default=None, help="Case-insensitive regex/keyword filter on test name.")
    p.add_argument("--status", default=None, help="Filter by status (NotRun, Passed, Failed, InQueue, Running).")
    p.add_argument("--machine", "--machine-name", dest="machine_name", default=None, help="Filter by machine name.")
    p.add_argument("--target-keyword", default=None, help="Filter by target device name or key.")
    p.add_argument("--max-runtime-minutes", type=float, default=None, help="Filter by max estimated runtime (minutes).")
    p.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0).")
    p.add_argument("--limit", type=int, default=50, help="Page size, capped at 200 (default: 50).")

    p = add_cmd(
        "get-test-details",
        lambda tools, args: tools.get_test_details(
            project_name=args.project_name,
            test_id=args.test_id,
        ),
        "Inspect a single test's description, parameters, targets, risk flags, and recent results.",
    )
    _add_project_arg(p)
    p.add_argument("--test-id", required=True, help="Test ID or instance_id.")

    def _run_schedule_tests(tools: HLKTools, args: argparse.Namespace) -> dict[str, Any]:
        test_ids = _flatten_list(args.test_ids) or []
        machine_names = _flatten_list(args.machine_names)
        parameters = _parse_parameters(args.param, args.parameters_json)
        return tools.schedule_tests(
            project_name=args.project_name,
            test_ids=test_ids,
            machine_names=machine_names,
            target_key=args.target_key,
            parameters=parameters,
            dry_run=args.dry_run,
        )

    p = add_cmd(
        "schedule-tests",
        _run_schedule_tests,
        "Preview (default --dry-run) or asynchronously queue selected tests (--execute).",
    )
    _add_project_arg(p)
    p.add_argument(
        "--test-id",
        "--test-ids",
        dest="test_ids",
        nargs="+",
        action="extend",
        required=True,
        help="Test IDs or instance_ids to schedule (repeatable, space- or comma-separated).",
    )
    p.add_argument(
        "--machine",
        "--machine-names",
        dest="machine_names",
        nargs="+",
        action="extend",
        default=None,
        help="Optional target machine names (repeatable, space- or comma-separated).",
    )
    p.add_argument("--target-key", default=None, help="Optional target hardware/PCI key filter.")
    p.add_argument(
        "--param",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Test parameter override in KEY=VALUE form (repeatable).",
    )
    p.add_argument(
        "--parameters-json",
        default=None,
        help="JSON object of test parameter overrides (merged with --param).",
    )
    _add_dry_run_default_true(p, "schedule-tests")

    p = add_cmd(
        "get-run-status",
        lambda tools, args: tools.get_run_status(
            project_name=args.project_name,
            status=args.status,
            limit=args.limit,
        ),
        "Check project execution status, Pass/Fail/Running/InQueue counts, and latest results.",
    )
    _add_project_arg(p)
    p.add_argument("--status", default=None, help="Filter results by status (Passed, Failed, Running, InQueue, Canceled).")
    p.add_argument("--limit", type=int, default=50, help="Maximum results to return, capped at 200 (default: 50).")

    p = add_cmd(
        "cancel-tests",
        lambda tools, args: tools.cancel_tests(
            project_name=args.project_name,
            result_ids=_flatten_list(args.result_ids),
        ),
        "Cancel running or queued test results in a project (or all active runs if no IDs given).",
    )
    _add_project_arg(p)
    p.add_argument(
        "--result-id",
        "--result-ids",
        dest="result_ids",
        nargs="+",
        action="extend",
        default=None,
        help="Specific result IDs to cancel (omit to cancel all active runs in the project).",
    )

    p = add_cmd(
        "get-failure-logs",
        lambda tools, args: tools.get_failure_logs(
            project_name=args.project_name,
            result_id=args.result_id,
            test_id=args.test_id,
            limit=args.limit,
        ),
        "Fetch failed test results with failed task errors, bugcheck flag, and attached log filenames.",
    )
    _add_project_arg(p)
    p.add_argument("--result-id", default=None, help="Optional specific result ID.")
    p.add_argument("--test-id", default=None, help="Optional specific test ID.")
    p.add_argument("--limit", type=int, default=20, help="Maximum failures to return, capped at 50 (default: 20).")

    p = add_cmd(
        "parse-wtl-log",
        lambda tools, args: tools.parse_wtl_log(
            project_name=args.project_name,
            result_id=args.result_id,
            log_name=args.log_name,
            remote_log_path=args.remote_log_path,
            local_log_path=args.local_log_path,
            keyword=args.keyword,
            include_messages=args.include_messages,
            max_errors=args.max_errors,
            max_warnings=args.max_warnings,
            max_messages=args.max_messages,
            context_messages=args.context_messages,
        ),
        "Extract and parse a Windows Test Log (.wtl) from a test result, Controller path, or local file.",
    )
    _add_project_arg(p, required=False)
    p.add_argument("--result-id", default=None, help="Test result instance ID (used with --project).")
    p.add_argument("--log-name", default=None, help="Specific log filename to extract (e.g. Te.wtl).")
    p.add_argument("--remote-log-path", default=None, help="Existing .wtl path on the Controller.")
    p.add_argument("--local-log-path", default=None, help="Local .wtl file path to parse offline.")
    p.add_argument("--keyword", default=None, help="Filter log messages containing keyword.")
    p.add_argument(
        "--include-messages",
        action="store_true",
        default=False,
        help="Include informational log messages in output.",
    )
    p.add_argument("--max-errors", type=int, default=50, help="Maximum errors to return (default: 50).")
    p.add_argument("--max-warnings", type=int, default=20, help="Maximum warnings to return (default: 20).")
    p.add_argument("--max-messages", type=int, default=50, help="Maximum messages to return (default: 50).")
    p.add_argument(
        "--context-messages",
        type=int,
        default=5,
        help="Preceding context messages per error (default: 5).",
    )

    p = add_cmd(
        "export-hlkx",
        lambda tools, args: tools.export_hlkx(
            project_name=args.project_name,
            output_path=args.output_path,
            mode=args.mode,
            test_ids=_flatten_list(args.test_ids),
            result_ids=_flatten_list(args.result_ids),
            supplemental_dir=args.supplemental_dir,
            download_to_local_path=args.download_to_local_path,
            dry_run=args.dry_run,
        ),
        "Package and export an HLK project into an .hlkx submission package.",
    )
    _add_project_arg(p)
    p.add_argument("--output-path", required=True, help="Output .hlkx path on the Controller.")
    p.add_argument(
        "--mode",
        choices=EXPORT_HLKX_MODES,
        default="full",
        help="Export scope: full, partial_tests, or partial_results (default: full).",
    )
    p.add_argument(
        "--test-id",
        "--test-ids",
        dest="test_ids",
        nargs="+",
        action="extend",
        default=None,
        help="Test IDs for partial_tests mode.",
    )
    p.add_argument(
        "--result-id",
        "--result-ids",
        dest="result_ids",
        nargs="+",
        action="extend",
        default=None,
        help="Result IDs for partial_results mode.",
    )
    p.add_argument("--supplemental-dir", default=None, help="Optional supplemental content folder on Controller.")
    p.add_argument("--download-to-local-path", default=None, help="Optional local path to download exported .hlkx.")
    p.add_argument("--dry-run", action="store_true", default=False, help="Preview export without writing package.")

    # ---- 5. Test-Machine (SUT) Diagnostics & Provisioning ----

    add_cmd(
        "list-configured-clients",
        lambda tools, _: tools.list_configured_clients(),
        "List test-machine aliases configured in HLK_CLIENTS_FILE (never exposes passwords).",
    )

    p = add_cmd(
        "diagnose-test-machine",
        lambda tools, args: tools.diagnose_test_machine(
            client_alias=args.client_alias,
            client_host=args.client_host,
            client_user=args.client_user,
            client_password=args.client_password,
            client_key_path=args.client_key_path,
            client_port=args.client_port,
        ),
        "Run a read-only HLK readiness check on a Windows test machine.",
    )
    _add_client_args(p)

    def _run_provision_test_machine(tools: HLKTools, args: argparse.Namespace) -> dict[str, Any]:
        steps = _flatten_list(args.steps) or []
        invalid = [s for s in steps if s not in PROVISIONING_STEPS]
        if invalid:
            valid_list = ", ".join(PROVISIONING_STEPS)
            raise _CLIUsageError(
                f"Invalid provisioning step(s): {', '.join(invalid)}. Valid steps: {valid_list}"
            )
        if not steps:
            raise _CLIUsageError("At least one provisioning step is required.")
        return tools.provision_test_machine(
            steps=steps,  # type: ignore[arg-type]
            dry_run=args.dry_run,
            client_alias=args.client_alias,
            client_host=args.client_host,
            client_user=args.client_user,
            client_password=args.client_password,
            client_key_path=args.client_key_path,
            client_port=args.client_port,
            target_pool=args.target_pool,
            autologon_user=args.autologon_user,
            autologon_password=args.autologon_password,
        )

    p = add_cmd(
        "provision-test-machine",
        _run_provision_test_machine,
        "Idempotently configure a Windows test machine for HLK (defaults to --dry-run).",
    )
    p.add_argument(
        "--step",
        "--steps",
        dest="steps",
        nargs="+",
        action="extend",
        required=True,
        help=f"Provisioning step(s) to run (repeatable or comma-separated). Choices: {', '.join(PROVISIONING_STEPS)}.",
    )
    _add_dry_run_default_true(p, "provision-test-machine")
    _add_client_args(p)
    p.add_argument("--target-pool", default=None, help="Target HLK pool for onboard_to_pool step.")
    p.add_argument("--autologon-user", default=None, help="Username for configure_autologon step.")
    p.add_argument("--autologon-password", default=None, help="Password for configure_autologon step.")

    return parser


def build_settings(args: argparse.Namespace) -> HLKSettings:
    """Construct HLKSettings from env/.env plus any explicit CLI overrides."""
    override_fields = (
        "transport",
        "host",
        "port",
        "user",
        "password",
        "key_path",
        "controller_name",
        "studio_dir",
        "playlist_dirs",
        "clients_file",
        "read_only",
        "max_schedule_count",
        "enable_provisioning",
    )
    overrides: dict[str, Any] = {}
    for field in override_fields:
        value = getattr(args, field, None)
        if value is not None:
            overrides[field] = value
    return HLKSettings(**overrides)


def _format_kv_tree(data: Any, indent: int = 0) -> list[str]:
    """Clean ASCII YAML-like fallback formatter for structured dicts/lists."""
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(data, dict):
        if not data:
            return [f"{pad}{{}}"]
        for key, val in data.items():
            if isinstance(val, (dict, list)):
                if not val:
                    empty = "{}" if isinstance(val, dict) else "[]"
                    lines.append(f"{pad}{key}: {empty}")
                else:
                    lines.append(f"{pad}{key}:")
                    lines.extend(_format_kv_tree(val, indent + 1))
            else:
                lines.append(f"{pad}{key}: {val}")
    elif isinstance(data, list):
        if not data:
            return [f"{pad}[]"]
        for item in data:
            if isinstance(item, dict):
                first = True
                for key, val in item.items():
                    prefix = f"{pad}- " if first else f"{pad}  "
                    first = False
                    if isinstance(val, (dict, list)):
                        if not val:
                            empty = "{}" if isinstance(val, dict) else "[]"
                            lines.append(f"{prefix}{key}: {empty}")
                        else:
                            lines.append(f"{prefix}{key}:")
                            lines.extend(_format_kv_tree(val, indent + 2))
                    else:
                        lines.append(f"{prefix}{key}: {val}")
            elif isinstance(item, list):
                lines.append(f"{pad}-")
                lines.extend(_format_kv_tree(item, indent + 1))
            else:
                lines.append(f"{pad}- {item}")
    else:
        lines.append(f"{pad}{data}")
    return lines


def format_human_result(command: str, result: dict[str, Any]) -> str:
    """Format a successful tool result into concise human-readable text."""
    body = {k: v for k, v in result.items() if k != "ok"}

    if command == "list-pools-and-machines" and "root_pool" in body:
        lines = [f"Controller: {body.get('controller_name', '')}"]

        def _walk_pool(pool: dict[str, Any], depth: int) -> None:
            pad = "  " * depth
            lines.append(f"{pad}[Pool] {pool.get('name')} ({pool.get('machine_count', 0)} machines)")
            for m in pool.get("machines", []):
                lines.append(
                    f"{pad}  - {m.get('name')} | {m.get('status')} | {m.get('os', '')}"
                )
            for child in pool.get("child_pools", []):
                _walk_pool(child, depth + 1)

        _walk_pool(body["root_pool"], 0)
        return "\n".join(lines)

    if command == "list-projects" and "projects" in body:
        projects = body["projects"]
        if not projects:
            return "No HLK projects found."
        lines = [f"Projects ({len(projects)}):"]
        for proj in projects:
            pl = "playlist" if proj.get("playlist_loaded") else "no-playlist"
            lines.append(
                f"  - {proj.get('name')} | {proj.get('status')} | instances={proj.get('product_instance_count', 0)} | {pl}"
            )
        return "\n".join(lines)

    if command == "search-tests" and "tests" in body:
        tests = body["tests"]
        lines = [
            f"Project: {body.get('project_name')} | Matched: {body.get('total_matched', len(tests))} (showing {len(tests)}, offset={body.get('offset', 0)})"
        ]
        for t in tests:
            flags = f" flags={','.join(t['risk_flags'])}" if t.get("risk_flags") else ""
            rt_min = t.get("estimated_runtime_minutes")
            rt_str = f"{rt_min}m" if rt_min is not None else "?"
            lines.append(
                f"  - {t.get('id')} | {t.get('status')} | {rt_str} | {t.get('name')}{flags}"
            )
        return "\n".join(lines)

    if command == "diagnose-test-machine" and "checks" in body:
        lines = [
            f"Client: {body.get('client_host')} ({body.get('client_hostname') or 'unknown'}) -> Controller: {body.get('controller_hostname') or ''}",
            f"Overall Status: {body.get('overall_status')}",
        ]
        for chk in body["checks"]:
            tag = str(chk.get("status", "info")).upper()
            lines.append(f"  [{tag}] {chk.get('name')}: {chk.get('summary')}")
            if chk.get("remediation"):
                lines.append(f"         Remediation: {chk['remediation']}")
        return "\n".join(lines)

    if command == "provision-test-machine" and "actions" in body:
        mode = "DRY-RUN" if body.get("dry_run") else "EXECUTED"
        lines = [f"Provisioning ({mode}) on {body.get('client_host', '')}:"]
        for act in body["actions"]:
            lines.append(f"  - [{act.get('status')}] {act.get('step')}: {act.get('summary')}")
        return "\n".join(lines)

    return "\n".join(_format_kv_tree(body))


def _emit_error(
    payload: dict[str, Any],
    *,
    json_output: bool,
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    if json_output:
        stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return
    err = payload.get("error", {})
    code = err.get("code", "ERROR")
    message = err.get("message", "Unknown error")
    stderr.write(f"Error [{code}]: {message}\n")
    hint = err.get("hint")
    if hint:
        stderr.write(f"Hint: {hint}\n")


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    runtime: HLKRuntime | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the HLK CLI and return a clean process exit code.

    Exit codes:
      0   - Command succeeded (`ok: true`)
      1   - HLK / transport / guardrail / runtime error (`ok: false`)
      2   - CLI argument or configuration validation error
      130 - Interrupted by Ctrl+C
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()

    try:
        with contextlib.ExitStack() as stack:
            if stdout is not None:
                stack.enter_context(contextlib.redirect_stdout(out))
            if stderr is not None:
                stack.enter_context(contextlib.redirect_stderr(err))
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 1

    json_output = bool(getattr(args, "json_output", False))
    canonical_cmd = str(getattr(args, "_canonical_command", args.command))
    handler: Callable[[HLKTools, argparse.Namespace], dict[str, Any]] = args._handler

    owns_runtime = runtime is None
    rt = runtime
    try:
        if rt is None:
            settings = build_settings(args)
            rt = HLKRuntime(settings)
        tools = HLKTools(rt)
        result = handler(tools, args)
    except _CLIUsageError as exc:
        if json_output:
            _emit_error(
                HLKError("INVALID_ARGUMENTS", str(exc)).to_dict(),
                json_output=True,
                stdout=out,
                stderr=err,
            )
        else:
            err.write(f"Usage error: {exc}\n")
        return 2
    except (ValidationError, ValueError) as exc:
        if json_output:
            _emit_error(
                HLKError("INVALID_CONFIG", str(exc)).to_dict(),
                json_output=True,
                stdout=out,
                stderr=err,
            )
        else:
            err.write(f"Configuration error: {exc}\n")
        return 2
    except HLKError as exc:
        _emit_error(exc.to_dict(), json_output=json_output, stdout=out, stderr=err)
        return 1
    except KeyboardInterrupt:
        err.write("Interrupted.\n")
        return 130
    finally:
        if owns_runtime and rt is not None:
            rt.close()

    if not result.get("ok", False):
        _emit_error(result, json_output=json_output, stdout=out, stderr=err)
        return 1

    if json_output:
        out.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    else:
        out.write(format_human_result(canonical_cmd, result) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    """Console script entrypoint for `hlk` / `hlk-cli`."""
    raise SystemExit(run_cli(argv))


if __name__ == "__main__":
    main()
