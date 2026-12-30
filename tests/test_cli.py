"""Offline unit and smoke tests for the hlk CLI entrypoint (zero live HLK calls)."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from hlk_tools.cli import SUBCOMMAND_TO_TOOL, run_cli
from hlk_tools.config import HLKSettings
from hlk_tools.server import create_server
from hlk_tools.tools import HLKRuntime, HLKTools


def _invoke(
    argv: list[str],
    *,
    runtime: HLKRuntime | None = None,
) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    code = run_cli(argv, runtime=runtime, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_covers_every_registered_mcp_tool() -> None:
    mcp, rt = create_server(HLKSettings(transport="mock"))
    try:
        mcp_tool_names = {t.name for t in asyncio.run(mcp.list_tools())}
    finally:
        rt.close()

    assert set(SUBCOMMAND_TO_TOOL.values()) == mcp_tool_names
    assert len(SUBCOMMAND_TO_TOOL) == 27


def test_root_help_version_and_usage_errors() -> None:
    code, out, err = _invoke(["--help"])
    assert code == 0
    assert err == ""
    for subcmd in SUBCOMMAND_TO_TOOL:
        assert subcmd in out

    code, out, err = _invoke(["--version"])
    assert code == 0
    assert "hlk " in out

    # Missing subcommand -> argparse exit code 2
    code, _, err = _invoke([])
    assert code == 2
    assert "required" in err.lower() or "usage:" in err.lower()

    # Unknown subcommand -> exit code 2
    code, _, _ = _invoke(["nonexistent-command"])
    assert code == 2


@pytest.mark.parametrize("subcmd,tool_name", list(SUBCOMMAND_TO_TOOL.items()))
def test_every_subcommand_and_snake_alias_help(subcmd: str, tool_name: str) -> None:
    code, out, err = _invoke([subcmd, "--help"])
    assert code == 0
    assert err == ""
    assert "--json" in out

    code_alias, out_alias, err_alias = _invoke([tool_name, "--help"])
    assert code_alias == 0
    assert err_alias == ""
    assert "--json" in out_alias


def test_global_flags_before_and_after_subcommand() -> None:
    code1, out1, err1 = _invoke(["--transport", "mock", "--json", "get-controller-info"])
    assert code1 == 0
    assert err1 == ""
    data1 = json.loads(out1)
    assert data1["ok"] is True
    assert data1["controller_name"] == "MOCK-HLK-CTRL"

    code2, out2, err2 = _invoke(["get-controller-info", "--transport", "mock", "--json"])
    assert code2 == 0
    assert err2 == ""
    data2 = json.loads(out2)
    assert data2 == data1

    # Snake-case MCP tool name alias also works
    code3, out3, err3 = _invoke(["list_projects", "--transport", "mock", "--json"])
    assert code3 == 0
    assert err3 == ""
    data3 = json.loads(out3)
    assert data3["ok"] is True
    assert any(p["name"] == "gpu_demo" for p in data3["projects"])


def test_all_27_subcommands_wire_directly_to_hlk_tools_handlers(tmp_path: Path) -> None:
    """Verify argument parsing and direct handler wiring for all 27 MCP tools via mocks."""
    cases: list[tuple[list[str], str, dict[str, Any]]] = [
        (["get-controller-info"], "get_controller_info", {}),
        (["list-pools-and-machines"], "list_pools_and_machines", {}),
        (
            [
                "move-machine",
                "--machine",
                "NEW-SUT-01",
                "--target-pool",
                "TestPool",
                "--create-pool-if-missing",
            ],
            "move_machine",
            {
                "machine_name": "NEW-SUT-01",
                "target_pool": "TestPool",
                "create_pool_if_missing": True,
            },
        ),
        (
            [
                "set-machine-status",
                "--machine-name",
                "NEW-SUT-01",
                "--status",
                "Ready",
                "--timeout-ms",
                "15000",
            ],
            "set_machine_status",
            {"machine_name": "NEW-SUT-01", "status": "Ready", "timeout_ms": 15000},
        ),
        (["list-projects"], "list_projects", {}),
        (
            ["create-project", "--project", "demo_proj", "--windows-driver"],
            "create_project",
            {"project_name": "demo_proj", "is_windows_driver_project": True},
        ),
        (
            ["delete-project", "--project", "demo_proj", "--confirm"],
            "delete_project",
            {"project_name": "demo_proj", "confirm": True},
        ),
        (
            [
                "list-available-targets",
                "--pool",
                "TestPool",
                "--machine",
                "DESKTOP-MOCK-01",
                "--target-type",
                "Device",
                "--keyword",
                "Graphics",
                "--limit",
                "10",
            ],
            "list_available_targets",
            {
                "pool_name": "TestPool",
                "machine_name": "DESKTOP-MOCK-01",
                "target_type": "Device",
                "keyword": "Graphics",
                "limit": 10,
            },
        ),
        (
            ["list-project-targets", "--project", "gpu_demo"],
            "list_project_targets",
            {"project_name": "gpu_demo"},
        ),
        (
            [
                "add-target-to-project",
                "--project",
                "gpu_demo",
                "--machine",
                "DESKTOP-MOCK-01",
                "--target-key",
                r"PCI\VEN_1234",
                "--product-instance-name",
                "Win11",
            ],
            "add_target_to_project",
            {
                "project_name": "gpu_demo",
                "machine_name": "DESKTOP-MOCK-01",
                "target_key": r"PCI\VEN_1234",
                "product_instance_name": "Win11",
            },
        ),
        (
            ["list-playlists", "--dir", r"C:\Playlists,D:\More"],
            "list_playlists",
            {"dirs": [r"C:\Playlists", r"D:\More"]},
        ),
        (
            [
                "upload-playlist",
                "--local-path",
                "local.xml",
                "--remote-path",
                r"C:\Playlists\remote.xml",
            ],
            "upload_playlist",
            {"local_path": "local.xml", "remote_path": r"C:\Playlists\remote.xml"},
        ),
        (
            [
                "preview-playlist-matches",
                "--project",
                "gpu_demo",
                "--playlist-path",
                r"C:\Playlists\codec_playlist.xml",
                "--limit",
                "25",
            ],
            "preview_playlist_matches",
            {
                "project_name": "gpu_demo",
                "playlist_path": r"C:\Playlists\codec_playlist.xml",
                "limit": 25,
            },
        ),
        (
            [
                "load-playlist",
                "--project",
                "gpu_demo",
                "--playlist-path",
                r"C:\Playlists\codec_playlist.xml",
                "--remove-existing-tests-not-in-playlist",
                "--disable-feature-detection",
            ],
            "load_playlist",
            {
                "project_name": "gpu_demo",
                "playlist_path": r"C:\Playlists\codec_playlist.xml",
                "remove_existing_tests_not_in_playlist": True,
                "disable_feature_detection": True,
            },
        ),
        (
            ["unload-playlist", "--project", "gpu_demo"],
            "unload_playlist",
            {"project_name": "gpu_demo"},
        ),
        (
            ["summarize-tests", "--project", "gpu_demo"],
            "summarize_tests",
            {"project_name": "gpu_demo"},
        ),
        (
            [
                "search-tests",
                "--project",
                "gpu_demo",
                "--query",
                "HEVC",
                "--status",
                "Failed",
                "--machine",
                "DESKTOP-MOCK-01",
                "--target-keyword",
                "Graphics",
                "--max-runtime-minutes",
                "30.5",
                "--offset",
                "5",
                "--limit",
                "20",
            ],
            "search_tests",
            {
                "project_name": "gpu_demo",
                "query": "HEVC",
                "status": "Failed",
                "machine_name": "DESKTOP-MOCK-01",
                "target_keyword": "Graphics",
                "max_runtime_minutes": 30.5,
                "offset": 5,
                "limit": 20,
            },
        ),
        (
            ["get-test-details", "--project", "gpu_demo", "--test-id", "test-d3d12-01"],
            "get_test_details",
            {"project_name": "gpu_demo", "test_id": "test-d3d12-01"},
        ),
        (
            [
                "schedule-tests",
                "--project",
                "gpu_demo",
                "--test-id",
                "t1,t2",
                "--test-id",
                "t3",
                "--machine",
                "M1",
                "M2",
                "--target-key",
                "KEY1",
                "--parameters-json",
                '{"A": "1", "B": "2"}',
                "--param",
                "B=override",
                "--param",
                "C=3",
            ],
            "schedule_tests",
            {
                "project_name": "gpu_demo",
                "test_ids": ["t1", "t2", "t3"],
                "machine_names": ["M1", "M2"],
                "target_key": "KEY1",
                "parameters": {"A": "1", "B": "override", "C": "3"},
                "dry_run": True,
            },
        ),
        (
            [
                "get-run-status",
                "--project",
                "gpu_demo",
                "--status",
                "Failed",
                "--limit",
                "15",
            ],
            "get_run_status",
            {"project_name": "gpu_demo", "status": "Failed", "limit": 15},
        ),
        (
            ["cancel-tests", "--project", "gpu_demo", "--result-ids", "r1,r2"],
            "cancel_tests",
            {"project_name": "gpu_demo", "result_ids": ["r1", "r2"]},
        ),
        (
            [
                "get-failure-logs",
                "--project",
                "gpu_demo",
                "--result-id",
                "res-1",
                "--test-id",
                "test-1",
                "--limit",
                "5",
            ],
            "get_failure_logs",
            {
                "project_name": "gpu_demo",
                "result_id": "res-1",
                "test_id": "test-1",
                "limit": 5,
            },
        ),
        (
            [
                "parse-wtl-log",
                "--project",
                "gpu_demo",
                "--result-id",
                "res-hevc-fail-01",
                "--log-name",
                "Te.wtl",
                "--keyword",
                "frame",
                "--include-messages",
                "--max-errors",
                "10",
                "--max-warnings",
                "5",
                "--max-messages",
                "15",
                "--context-messages",
                "3",
            ],
            "parse_wtl_log",
            {
                "project_name": "gpu_demo",
                "result_id": "res-hevc-fail-01",
                "log_name": "Te.wtl",
                "remote_log_path": None,
                "local_log_path": None,
                "keyword": "frame",
                "include_messages": True,
                "max_errors": 10,
                "max_warnings": 5,
                "max_messages": 15,
                "context_messages": 3,
            },
        ),
        (
            [
                "export-hlkx",
                "--project",
                "gpu_demo",
                "--output-path",
                r"C:\Out\pkg.hlkx",
                "--mode",
                "partial_tests",
                "--test-id",
                "t1",
                "--supplemental-dir",
                r"C:\Supp",
                "--download-to-local-path",
                str(tmp_path / "pkg.hlkx"),
                "--dry-run",
            ],
            "export_hlkx",
            {
                "project_name": "gpu_demo",
                "output_path": r"C:\Out\pkg.hlkx",
                "mode": "partial_tests",
                "test_ids": ["t1"],
                "result_ids": None,
                "supplemental_dir": r"C:\Supp",
                "download_to_local_path": str(tmp_path / "pkg.hlkx"),
                "dry_run": True,
            },
        ),
        (["list-configured-clients"], "list_configured_clients", {}),
        (
            [
                "diagnose-test-machine",
                "--client-alias",
                "gpu-sut-1",
                "--client-host",
                "10.0.0.34",
                "--client-user",
                "Admin",
                "--client-port",
                "2222",
            ],
            "diagnose_test_machine",
            {
                "client_alias": "gpu-sut-1",
                "client_host": "10.0.0.34",
                "client_user": "Admin",
                "client_password": None,
                "client_key_path": None,
                "client_port": 2222,
            },
        ),
        (
            [
                "provision-test-machine",
                "--step",
                "sync_hosts,install_client",
                "--step",
                "onboard_to_pool",
                "--client-alias",
                "gpu-sut-1",
                "--target-pool",
                "TestPool",
                "--execute",
            ],
            "provision_test_machine",
            {
                "steps": ["sync_hosts", "install_client", "onboard_to_pool"],
                "dry_run": False,
                "client_alias": "gpu-sut-1",
                "client_host": None,
                "client_user": None,
                "client_password": None,
                "client_key_path": None,
                "client_port": 22,
                "target_pool": "TestPool",
                "autologon_user": None,
                "autologon_password": None,
            },
        ),
    ]

    assert {tool for _, tool, _ in cases} == set(SUBCOMMAND_TO_TOOL.values())

    rt = HLKRuntime(HLKSettings(transport="mock"))
    try:
        for argv, method_name, expected_kwargs in cases:
            with patch.object(
                HLKTools,
                method_name,
                return_value={"ok": True, "wired": method_name},
            ) as mocked:
                code, out, err = _invoke([*argv, "--json"], runtime=rt)
            assert code == 0, f"{argv} failed: {err}"
            assert err == ""
            assert json.loads(out) == {"ok": True, "wired": method_name}
            mocked.assert_called_once_with(**expected_kwargs)
    finally:
        rt.close()


def test_mock_end_to_end_flows_human_and_json(tmp_path: Path) -> None:
    clients_file = tmp_path / "clients.json"
    clients_file.write_text(
        json.dumps({"gpu-sut-1": {"host": "10.0.0.34", "user": "PC", "description": "Mock SUT"}}),
        encoding="utf-8",
    )

    rt = HLKRuntime(HLKSettings(transport="mock", clients_file=str(clients_file)))
    try:
        # Human-readable pools & projects & search
        code, out, err = _invoke(["list-pools-and-machines"], runtime=rt)
        assert code == 0 and err == ""
        assert "MOCK-HLK-CTRL" in out and "DESKTOP-MOCK-01" in out

        code, out, err = _invoke(["list-projects"], runtime=rt)
        assert code == 0 and "gpu_demo" in out

        code, out, err = _invoke(
            ["search-tests", "--project", "gpu_demo", "--query", "CHAOS"],
            runtime=rt,
        )
        assert code == 0 and "may_reboot_or_sleep" in out

        # Default dry-run schedule
        code, out, err = _invoke(
            [
                "schedule-tests",
                "--project",
                "gpu_demo",
                "--test-id",
                "test-d3d12-01",
                "--json",
            ],
            runtime=rt,
        )
        assert code == 0
        plan = json.loads(out)
        assert plan["ok"] is True and plan["dry_run"] is True and plan["selected_count"] == 1

        # Execute schedule -> check run status -> cancel
        code, out, _ = _invoke(
            [
                "schedule-tests",
                "--project",
                "gpu_demo",
                "--test-id",
                "test-d3d12-01",
                "--execute",
                "--json",
            ],
            runtime=rt,
        )
        assert code == 0
        assert json.loads(out)["scheduled_count"] == 1

        code, out, _ = _invoke(["cancel-tests", "--project", "gpu_demo", "--json"], runtime=rt)
        assert code == 0
        assert json.loads(out)["cancelled_count"] == 1

        # Parse .wtl from mock result
        code, out, _ = _invoke(
            [
                "parse-wtl-log",
                "--project",
                "gpu_demo",
                "--result-id",
                "res-hevc-fail-01",
                "--json",
            ],
            runtime=rt,
        )
        assert code == 0
        wtl = json.loads(out)
        assert wtl["ok"] is True and wtl["errors"][0]["err_code"] == "0x887a0006"

        # Export .hlkx with local download
        local_hlkx = tmp_path / "out.hlkx"
        code, out, _ = _invoke(
            [
                "export-hlkx",
                "--project",
                "gpu_demo",
                "--output-path",
                r"C:\HLKExport\gpu_demo.hlkx",
                "--download-to-local-path",
                str(local_hlkx),
                "--json",
            ],
            runtime=rt,
        )
        assert code == 0
        exp = json.loads(out)
        assert exp["ok"] is True and local_hlkx.is_file()

        # Diagnose & dry-run provision SUT via alias
        code, out, _ = _invoke(["diagnose-test-machine", "--client-alias", "gpu-sut-1"], runtime=rt)
        assert code == 0 and "Overall Status: ready" in out

        code, out, _ = _invoke(
            [
                "provision-test-machine",
                "--client-alias",
                "gpu-sut-1",
                "--steps",
                "sync_hosts,onboard_to_pool",
                "--target-pool",
                "TestPool",
            ],
            runtime=rt,
        )
        assert code == 0 and "DRY-RUN" in out
    finally:
        rt.close()


def test_guardrails_and_clean_exit_codes() -> None:
    # Read-only guardrail -> exit 1 + structured JSON error
    code, out, err = _invoke(
        [
            "--transport",
            "mock",
            "--read-only",
            "--json",
            "create-project",
            "--project",
            "blocked_proj",
        ]
    )
    assert code == 1
    assert err == ""
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "READ_ONLY_MODE"

    # Human error output goes to stderr with Hint
    code, out, err = _invoke(
        ["--transport", "mock", "delete-project", "--project", "gpu_demo"]
    )
    assert code == 1
    assert out == ""
    assert "CONFIRMATION_REQUIRED" in err
    assert "Hint:" in err

    # Batch limit exceeded
    code, out, _ = _invoke(
        [
            "--transport",
            "mock",
            "--max-schedule-count",
            "1",
            "schedule-tests",
            "--project",
            "gpu_demo",
            "--test-ids",
            "test-d3d12-01",
            "test-hdr-01",
            "--execute",
            "--json",
        ]
    )
    assert code == 1
    assert json.loads(out)["error"]["code"] == "BATCH_LIMIT_EXCEEDED"

    # Provisioning disabled guardrail
    code, out, _ = _invoke(
        [
            "--transport",
            "mock",
            "--disable-provisioning",
            "provision-test-machine",
            "--step",
            "sync_hosts",
            "--client-host",
            "10.0.0.2",
            "--client-user",
            "Admin",
            "--execute",
            "--json",
        ]
    )
    assert code == 1
    assert json.loads(out)["error"]["code"] == "PROVISIONING_DISABLED"


def test_semantic_cli_validation_errors_exit_2() -> None:
    # Bad --param format
    code, out, _ = _invoke(
        [
            "--transport",
            "mock",
            "schedule-tests",
            "--project",
            "gpu_demo",
            "--test-id",
            "test-d3d12-01",
            "--param",
            "NO_EQUALS_SIGN",
            "--json",
        ]
    )
    assert code == 2
    assert json.loads(out)["error"]["code"] == "INVALID_ARGUMENTS"

    # Bad --parameters-json
    code, _, err = _invoke(
        [
            "--transport",
            "mock",
            "schedule-tests",
            "--project",
            "gpu_demo",
            "--test-id",
            "test-d3d12-01",
            "--parameters-json",
            "[1, 2]",
        ]
    )
    assert code == 2
    assert "Usage error" in err

    # Invalid provisioning step
    code, out, _ = _invoke(
        [
            "--transport",
            "mock",
            "provision-test-machine",
            "--step",
            "not_a_real_step",
            "--json",
        ]
    )
    assert code == 2
    assert json.loads(out)["error"]["code"] == "INVALID_ARGUMENTS"

    # Invalid HLKSettings constraint (max_schedule_count >= 1)
    code, out, _ = _invoke(
        ["--transport", "mock", "--max-schedule-count", "0", "list-projects", "--json"]
    )
    assert code == 2
    assert json.loads(out)["error"]["code"] == "INVALID_CONFIG"


def test_subprocess_cli_smoke() -> None:
    proc_help = subprocess.run(
        [sys.executable, "-m", "hlk_tools.cli", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_help.returncode == 0
    assert "list-projects" in proc_help.stdout

    proc_run = subprocess.run(
        [sys.executable, "-m", "hlk_tools.cli", "--transport", "mock", "get-controller-info", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_run.returncode == 0
    data = json.loads(proc_run.stdout)
    assert data["ok"] is True
    assert data["controller_name"] == "MOCK-HLK-CTRL"
