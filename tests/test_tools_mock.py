"""Offline unit tests for hlk-tools using MockTransport (no HLK server required)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from hlk_tools.config import HLKSettings
from hlk_tools.server import create_server


def _call_tool(mcp: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Invoke an MCPServer tool and parse its JSON response."""
    result = asyncio.run(mcp.call_tool(name, arguments or {}))
    # mcp 2.x returns CallToolResult with .structured_content / .content
    if hasattr(result, "structured_content") and isinstance(result.structured_content, dict):
        return result.structured_content
    if hasattr(result, "content"):
        return json.loads(result.content[0].text)
    if isinstance(result, tuple):
        content_list, structured = result
        if isinstance(structured, dict):
            return structured
        return json.loads(content_list[0].text)
    return json.loads(result[0].text)


def test_discovery_and_test_selection_flow() -> None:
    mcp, rt = create_server(HLKSettings(transport="mock"))
    try:
        info = _call_tool(mcp, "get_controller_info")
        assert info["ok"] is True
        assert info["controller_name"] == "MOCK-HLK-CTRL"
        assert info["guardrails"]["transport"] == "mock"

        pools = _call_tool(mcp, "list_pools_and_machines")
        assert pools["ok"] is True
        pool_names = [p["name"] for p in pools["root_pool"]["child_pools"]]
        assert "TestPool" in pool_names
        assert "hdr_test" in pool_names

        projects = _call_tool(mcp, "list_projects")
        assert projects["ok"] is True
        assert any(p["name"] == "gpu_demo" for p in projects["projects"])

        summary = _call_tool(mcp, "summarize_tests", {"project_name": "gpu_demo"})
        assert summary["ok"] is True
        assert summary["total_tests"] == 5
        assert summary["by_status"]["Failed"] == 1

        # Search excluding long CHAOS tests
        fast_tests = _call_tool(
            mcp,
            "search_tests",
            {"project_name": "gpu_demo", "max_runtime_minutes": 30},
        )
        assert fast_tests["ok"] is True
        assert fast_tests["total_matched"] == 4
        assert all("CHAOS" not in t["name"] for t in fast_tests["tests"])

        # Search CHAOS test and verify risk flags
        chaos = _call_tool(
            mcp,
            "search_tests",
            {"project_name": "gpu_demo", "query": "CHAOS"},
        )
        assert chaos["total_matched"] == 1
        flags = chaos["tests"][0]["risk_flags"]
        assert "may_reboot_or_sleep" in flags
        assert "long_running_60m_plus" in flags
    finally:
        rt.close()


def test_playlist_schedule_cancel_and_failure_logs() -> None:
    mcp, rt = create_server(HLKSettings(transport="mock"))
    try:
        playlists = _call_tool(mcp, "list_playlists")
        assert playlists["ok"] is True
        assert len(playlists["playlists"]) == 2

        preview = _call_tool(
            mcp,
            "preview_playlist_matches",
            {"project_name": "gpu_demo", "playlist_path": r"C:\Playlists\codec_playlist.xml"},
        )
        assert preview["ok"] is True
        assert preview["total_matched"] == 2

        loaded = _call_tool(
            mcp,
            "load_playlist",
            {"project_name": "gpu_demo", "playlist_path": r"C:\Playlists\codec_playlist.xml"},
        )
        assert loaded["ok"] is True
        assert loaded["playlist_loaded"] is True

        # Dry run schedule first
        plan = _call_tool(
            mcp,
            "schedule_tests",
            {
                "project_name": "gpu_demo",
                "test_ids": ["test-d3d12-01", "test-hdr-01"],
                "dry_run": True,
            },
        )
        assert plan["ok"] is True
        assert plan["dry_run"] is True
        assert plan["selected_count"] == 2
        assert plan["total_estimated_minutes"] == 12.0

        # Real schedule
        queued = _call_tool(
            mcp,
            "schedule_tests",
            {
                "project_name": "gpu_demo",
                "test_ids": ["test-d3d12-01"],
                "machine_names": ["DESKTOP-MOCK-01"],
                "parameters": {"CustomFlag": "1"},
                "dry_run": False,
            },
        )
        assert queued["ok"] is True
        assert queued["dry_run"] is False
        assert queued["scheduled_count"] == 1

        status = _call_tool(mcp, "get_run_status", {"project_name": "gpu_demo"})
        assert status["ok"] is True
        assert status["counts"]["InQueue"] == 1

        # Cancel queued test
        cancelled = _call_tool(mcp, "cancel_tests", {"project_name": "gpu_demo"})
        assert cancelled["ok"] is True
        assert cancelled["cancelled_count"] == 1

        # Inspect failure logs
        failures = _call_tool(mcp, "get_failure_logs", {"project_name": "gpu_demo"})
        assert failures["ok"] is True
        assert len(failures["failures"]) == 1
        assert "DXGI_ERROR_DEVICE_HUNG" in failures["failures"][0]["tasks"][0]["error_message"]
    finally:
        rt.close()


def test_guardrails_block_unsafe_mutations() -> None:
    # Read-only mode blocks writes but allows dry_run and reads
    mcp, rt = create_server(HLKSettings(transport="mock", read_only=True))
    try:
        assert _call_tool(mcp, "list_projects")["ok"] is True
        dry = _call_tool(
            mcp,
            "schedule_tests",
            {"project_name": "gpu_demo", "test_ids": ["test-d3d12-01"], "dry_run": True},
        )
        assert dry["ok"] is True

        blocked = _call_tool(
            mcp,
            "schedule_tests",
            {"project_name": "gpu_demo", "test_ids": ["test-d3d12-01"], "dry_run": False},
        )
        assert blocked["ok"] is False
        assert blocked["error"]["code"] == "READ_ONLY_MODE"

        blocked_create = _call_tool(mcp, "create_project", {"project_name": "should_fail"})
        assert blocked_create["ok"] is False
        assert blocked_create["error"]["code"] == "READ_ONLY_MODE"
    finally:
        rt.close()

    # Batch limit & delete confirmation & disabled provisioning
    mcp2, rt2 = create_server(
        HLKSettings(transport="mock", max_schedule_count=1, enable_provisioning=False)
    )
    try:
        too_many = _call_tool(
            mcp2,
            "schedule_tests",
            {
                "project_name": "gpu_demo",
                "test_ids": ["test-d3d12-01", "test-hdr-01"],
                "dry_run": False,
            },
        )
        assert too_many["ok"] is False
        assert too_many["error"]["code"] == "BATCH_LIMIT_EXCEEDED"

        no_confirm = _call_tool(mcp2, "delete_project", {"project_name": "gpu_demo"})
        assert no_confirm["ok"] is False
        assert no_confirm["error"]["code"] == "CONFIRMATION_REQUIRED"

        prov_blocked = _call_tool(
            mcp2,
            "provision_test_machine",
            {
                "steps": ["sync_hosts"],
                "dry_run": False,
                "client_host": "10.0.0.2",
                "client_user": "Admin",
            },
        )
        assert prov_blocked["ok"] is False
        assert prov_blocked["error"]["code"] == "PROVISIONING_DISABLED"
    finally:
        rt2.close()


def test_client_alias_and_provisioning_mock(tmp_path: Path) -> None:
    clients_file = tmp_path / "clients.json"
    clients_file.write_text(
        json.dumps(
            {
                "gpu-sut-1": {
                    "host": "10.0.0.34",
                    "user": "PC",
                    "description": "Test GPU machine",
                }
            }
        ),
        encoding="utf-8",
    )
    mcp, rt = create_server(HLKSettings(transport="mock", clients_file=str(clients_file)))
    try:
        listed = _call_tool(mcp, "list_configured_clients")
        assert listed["ok"] is True
        assert len(listed["clients"]) == 1
        assert listed["clients"][0]["alias"] == "gpu-sut-1"

        diag = _call_tool(mcp, "diagnose_test_machine", {"client_alias": "gpu-sut-1"})
        assert diag["ok"] is True
        assert diag["overall_status"] == "ready"
        assert diag["client_host"] == "10.0.0.34"

        prov = _call_tool(
            mcp,
            "provision_test_machine",
            {
                "client_alias": "gpu-sut-1",
                "steps": ["sync_hosts", "install_client", "onboard_to_pool"],
                "target_pool": "TestPool",
                "dry_run": True,
            },
        )
        assert prov["ok"] is True
        assert prov["dry_run"] is True
        assert len(prov["actions"]) == 3
    finally:
        rt.close()


def test_parse_wtl_log_and_export_hlkx(tmp_path: Path) -> None:
    mcp, rt = create_server(HLKSettings(transport="mock"))
    try:
        # 1. Parse .wtl directly from a failed test result via mock transport
        wtl = _call_tool(
            mcp,
            "parse_wtl_log",
            {
                "project_name": "gpu_demo",
                "result_id": "res-hevc-fail-01",
                "keyword": "frame 4120",
            },
        )
        assert wtl["ok"] is True
        assert wtl["format"] == "wtt_logger_xml"
        assert wtl["rollup"]["failed"] == 1
        assert wtl["error_count"] == 1
        assert wtl["errors"][0]["err_code"] == "0x887a0006"
        assert wtl["errors"][0]["file"] == "hevc_stress.cpp"
        assert len(wtl["errors"][0]["preceding_messages"]) == 2
        assert len(wtl["messages"]) == 1

        # 2. Parse a truncated local UTF-16LE .wtl file (simulating crash before </WTT-Logger>)
        truncated_xml = (
            '<?xml version="1.0" encoding="UTF-16" ?>\n'
            "<WTT-Logger>\n"
            '<StartTest Title="D3D12::CrashCase" />\n'
            '<Msg UserText="Submitting corrupted command list" />\n'
            '<Error UserText="Device removed during present" ErrCode="0x887a0005" />\n'
        ).encode("utf-16")
        local_wtl = tmp_path / "crashed.wtl"
        local_wtl.write_bytes(truncated_xml)
        local_parsed = _call_tool(mcp, "parse_wtl_log", {"local_log_path": str(local_wtl)})
        assert local_parsed["ok"] is True
        assert local_parsed["truncated"] is True
        assert local_parsed["failed_tests"][0]["result"] == "Truncated/Crashed"
        assert local_parsed["errors"][0]["err_code"] == "0x887a0005"

        # 3. Export .hlkx (dry_run + full + download to local path)
        dry_exp = _call_tool(
            mcp,
            "export_hlkx",
            {
                "project_name": "gpu_demo",
                "output_path": r"C:\HLKExport\gpu_demo",
                "dry_run": True,
            },
        )
        assert dry_exp["ok"] is True
        assert dry_exp["dry_run"] is True
        assert dry_exp["output_path"].endswith(".hlkx")

        local_hlkx = tmp_path / "downloaded.hlkx"
        exp = _call_tool(
            mcp,
            "export_hlkx",
            {
                "project_name": "gpu_demo",
                "output_path": r"C:\HLKExport\gpu_demo.hlkx",
                "download_to_local_path": str(local_hlkx),
            },
        )
        assert exp["ok"] is True
        assert exp["dry_run"] is False
        assert local_hlkx.is_file()
        assert exp["downloaded_bytes"] == local_hlkx.stat().st_size
    finally:
        rt.close()

    # 4. Read-only mode blocks real export_hlkx
    mcp_ro, rt_ro = create_server(HLKSettings(transport="mock", read_only=True))
    try:
        blocked = _call_tool(
            mcp_ro,
            "export_hlkx",
            {"project_name": "gpu_demo", "output_path": r"C:\HLKExport\blocked.hlkx"},
        )
        assert blocked["ok"] is False
        assert blocked["error"]["code"] == "READ_ONLY_MODE"
    finally:
        rt_ro.close()
