# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-30

### Added

- MCP server (`hlk-mcp`, stdio transport) exposing 27 tools for Windows Hardware Lab Kit (HLK / WHQL)
  test orchestration and test-machine (SUT) provisioning.
- Thin direct CLI (`hlk`, `hlk-cli`, `hlk-tools`, and `python -m hlk_tools.cli`) reusing the same
  `HLKTools` handlers and guardrails as the MCP server.
- Three Controller transports: `local` (persistent 64-bit Windows PowerShell 5.1 ObjectModel worker),
  `ssh` (Paramiko persistent SSH/SFTP worker), and `mock` (in-memory offline HLK lab).
- Progressive test discovery (`summarize_tests`, `search_tests`, `get_test_details`), playlist
  handling, dry-run-by-default scheduling, run monitoring, failure log extraction, `.wtl` log
  parsing, and `.hlkx` package export.
- Test-machine diagnostics and idempotent provisioning with a local `clients.json` profile registry.
- Safety guardrails: `HLK_READ_ONLY` mode, `HLK_MAX_SCHEDULE_COUNT`, default `dry_run=True`,
  risk flags for high-risk tests, and MCP tool annotations.
- Offline unit test suite using `MockTransport` and GitHub Actions CI running `pytest` and `ruff`.
