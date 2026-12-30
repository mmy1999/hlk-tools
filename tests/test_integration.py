"""Optional read-only live integration tests against a real HLK Controller.

Enable with:
    HLK_INTEGRATION=1 HLK_TRANSPORT=ssh HLK_HOST=... HLK_USER=... HLK_PASSWORD=... uv run pytest -m integration
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import pytest

from hlk_tools.config import HLKSettings
from hlk_tools.server import create_server

pytestmark = pytest.mark.integration


def _call_tool(mcp: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = asyncio.run(mcp.call_tool(name, arguments or {}))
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


@pytest.mark.skipif(os.getenv("HLK_INTEGRATION") != "1", reason="Set HLK_INTEGRATION=1 to run live tests.")
def test_live_readonly_controller_flow() -> None:
    settings = HLKSettings(read_only=True)
    mcp, rt = create_server(settings)
    try:
        info = _call_tool(mcp, "get_controller_info")
        assert info["ok"] is True
        assert info["controller_name"]

        pools = _call_tool(mcp, "list_pools_and_machines")
        assert pools["ok"] is True

        projects = _call_tool(mcp, "list_projects")
        assert projects["ok"] is True

        if projects["projects"]:
            first_proj = projects["projects"][0]["name"]
            summary = _call_tool(mcp, "summarize_tests", {"project_name": first_proj})
            assert summary["ok"] is True
            assert "total_tests" in summary

            search = _call_tool(
                mcp, "search_tests", {"project_name": first_proj, "limit": 5}
            )
            assert search["ok"] is True
            assert len(search["tests"]) <= 5

            targets = _call_tool(mcp, "list_project_targets", {"project_name": first_proj})
            assert targets["ok"] is True

            status = _call_tool(mcp, "get_run_status", {"project_name": first_proj, "limit": 5})
            assert status["ok"] is True

        playlists = _call_tool(mcp, "list_playlists")
        assert playlists["ok"] is True
    finally:
        rt.close()
