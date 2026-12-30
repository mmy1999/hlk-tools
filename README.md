# hlk-tools

A CLI and **Model Context Protocol (MCP)** toolkit for **Windows Hardware Lab Kit (HLK / WHQL)** test orchestration and Windows test-machine (SUT) provisioning.

Let AI agents inspect your HLK pools and devices, summarize thousands of tests, load or preview playlists, pick targeted tests with safety previews (`dry_run`), schedule and monitor runs, triage failures, and diagnose/onboard Windows test machines — without touching the slow HLK Studio UI.

> 中文文档请参阅 [README.zh-CN.md](README.zh-CN.md)

---

## Architecture

```text
AI Client (Claude / Cursor / Antigravity / etc.) via stdio
   │
   ▼
hlk-tools: hlk-mcp (MCP server) / hlk | hlk-cli | hlk-tools (Direct CLI)
   └── Shared HLKTools runtime & guardrails
         ├── Transport: local  ──▶ Local 64-bit Windows PowerShell 5.1 persistent worker
         ├── Transport: ssh    ──▶ Paramiko persistent SSH + SFTP worker on remote HLK Controller
         └── Transport: mock   ──▶ In-memory mock HLK lab (for offline demos & CI tests)
               │
               ▼
         HLK ObjectModel (Microsoft.Windows.Kits.Hardware.ObjectModel.dll)
            └── Controller DB ──▶ Test Machines (SUTs)

Optional Provisioning Module (SSH to SUT + Controller)
   ├── diagnose_test_machine   (read-only readiness report)
   └── provision_test_machine  (idempotent, step-selectable, dry_run by default)
```

### Key Design Highlights
- **Zero manual deployment on the HLK Controller**: The PowerShell 5.1 ObjectModel worker (`hlk_worker.ps1`) is embedded in the Python package and synced automatically. No Python, Node, or .NET SDK is needed on the Windows Server Controller VM.
- **Fast persistent worker**: Loads `Microsoft.Windows.Kits.Hardware.ObjectModel.dll` and `DatabaseProjectManager` once per session and speaks framed UTF-8 JSON-RPC over stdin/stdout (hundreds of milliseconds per query, auto-reconnect on drop).
- **Built for huge test suites (1,000–4,000+ tests)**: Progressive disclosure via `summarize_tests` → `search_tests` (regex, status, machine/device, max runtime, pagination) → `get_test_details` → `schedule_tests(dry_run=True)`.
- **Safety guardrails**:
  - `HLK_READ_ONLY=true` mode for risk-free evaluation.
  - `schedule_tests` and `provision_test_machine` default to `dry_run=True`.
  - `HLK_MAX_SCHEDULE_COUNT` prevents accidental mass-queuing.
  - High-risk tests (`CHAOS`, `Reboot`, `Sleep`, `60m+`) are automatically tagged with `risk_flags`.
  - MCP `ToolAnnotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`) on every tool.

---

## Quick Start

### 1. Install (with `uv`)

```bash
git clone https://github.com/mmy1999/hlk-tools.git
cd hlk-tools
uv sync
```

### 2. Configure MCP Client

#### Option A: Remote HLK Controller via SSH (Recommended)

Ensure OpenSSH Server (`sshd`) is running on your Windows HLK Controller and TCP port 22 is allowed in Windows Firewall:

```powershell
# Run as Administrator on the HLK Controller
Get-Service sshd | Start-Service
Set-Service sshd -StartupType Automatic
New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP-Any' -DisplayName 'OpenSSH Server (sshd) Any' `
  -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Any
```

Then add the `hlk-mcp` MCP server entrypoint to your MCP client config:

```json
{
  "mcpServers": {
    "hlk": {
      "command": "uv",
      "args": ["--directory", "/path/to/hlk-tools", "run", "hlk-mcp"],
      "env": {
        "HLK_TRANSPORT": "ssh",
        "HLK_HOST": "192.168.1.100",
        "HLK_USER": "your-user",
        "HLK_KEY_PATH": "~/.ssh/id_rsa",
        "HLK_READ_ONLY": "false",
        "HLK_MAX_SCHEDULE_COUNT": "50"
      }
    }
  }
}
```

#### Option B: Local Mode (Running Directly on HLK Controller / Studio Host)

```json
{
  "mcpServers": {
    "hlk": {
      "command": "uv",
      "args": ["--directory", "/path/to/hlk-tools", "run", "hlk-mcp"],
      "env": {
        "HLK_TRANSPORT": "local"
      }
    }
  }
}
```

#### Option C: Offline Mock Mode (No HLK Required)

```json
{
  "mcpServers": {
    "hlk": {
      "command": "uv",
      "args": ["--directory", "/path/to/hlk-tools", "run", "hlk-mcp"],
      "env": {
        "HLK_TRANSPORT": "mock"
      }
    }
  }
}
```

---

## Direct CLI Usage (`hlk` / `hlk-cli` / `hlk-tools`)

Every MCP tool is also exposed through a thin command-line entrypoint (`hlk`, aliases `hlk-cli` / `hlk-tools`, or `python -m hlk_tools.cli`) that reuses the exact same `HLKTools` handlers and safety guardrails — no MCP server required. This works for humans, CI scripts, and any CLI-capable coding agent (Codex, Antigravity, Trae, etc.).

- **Subcommands**: Use kebab-case (`list-projects`, `schedule-tests`) or the exact snake_case MCP tool name (`list_projects`, `schedule_tests`).
- **Configuration**: Reads `HLK_*` environment variables and `.env`, with optional CLI overrides (`--transport`, `--host`, `--user`, `--key-path`, `--read-only`, `--max-schedule-count`, `--clients-file`, etc.) accepted before or after the subcommand.
- **Structured output**: Add `--json` (before or after the subcommand) for machine-readable JSON on stdout, including structured error payloads (`{"ok": false, "error": {...}}`).
- **Exit codes**: `0` = success, `1` = HLK / transport / guardrail error, `2` = CLI argument or config error, `130` = interrupted.

```bash
# Show all 27 subcommands and global options
uv run hlk --help
uv run hlk schedule-tests --help

# Offline demo with built-in mock HLK lab (no real Controller required)
uv run hlk --transport mock get-controller-info --json
uv run hlk --transport mock list-pools-and-machines
uv run hlk --transport mock list-projects --json

# Inspect tests progressively and preview before scheduling (dry-run is the default)
uv run hlk --transport mock summarize-tests --project gpu_demo --json
uv run hlk --transport mock search-tests --project gpu_demo --status NotRun --max-runtime-minutes 30 --json
uv run hlk --transport mock schedule-tests --project gpu_demo --test-id test-d3d12-01,test-hdr-01 --json

# Execute scheduling explicitly (passes --execute / --no-dry-run)
uv run hlk --transport mock schedule-tests --project gpu_demo --test-id test-d3d12-01 --param CustomFlag=1 --execute --json
uv run hlk --transport mock get-run-status --project gpu_demo --json

# Triage failures, parse .wtl logs, and export .hlkx packages
uv run hlk --transport mock get-failure-logs --project gpu_demo --json
uv run hlk --transport mock parse-wtl-log --project gpu_demo --result-id res-hevc-fail-01 --keyword "frame 4120" --json
uv run hlk --transport mock export-hlkx --project gpu_demo --output-path 'C:\HLKExport\gpu_demo.hlkx' --dry-run --json

# Diagnose or dry-run provision a Windows test machine (SUT)
uv run hlk --transport mock --clients-file ./clients.json list-configured-clients --json
uv run hlk --transport mock --clients-file ./clients.json diagnose-test-machine --client-alias gpu-sut-1
uv run hlk --transport mock --clients-file ./clients.json provision-test-machine --client-alias gpu-sut-1 --steps sync_hosts,onboard_to_pool --target-pool TestPool

# Connect to a real remote HLK Controller via SSH (uses .env or explicit flags)
uv run hlk --transport ssh --host 192.168.1.100 --user your-user --key-path ~/.ssh/id_rsa --read-only list-projects --json

# Equivalent entrypoints
uv run hlk-cli --transport mock list-projects --json
uv run hlk-tools --transport mock list-projects --json
uv run python -m hlk_tools.cli --transport mock list-projects --json
```

---

## Tool Reference

### Controller & Machine Pools
| Tool | Mode | Description |
| :--- | :--- | :--- |
| `get_controller_info` | Read-only | Controller name, HLK ObjectModel version, active transport & guardrails |
| `list_pools_and_machines` | Read-only | All pools and registered test machines (OS, status, heartbeat) |
| `move_machine` | Write | Move a machine into a target pool (optionally creating the pool) |
| `set_machine_status` | Write | Switch a machine between `Ready` and `NotReady` |

### Projects & Targets
| Tool | Mode | Description |
| :--- | :--- | :--- |
| `list_projects` | Read-only | List all HLK projects, status, and playlist state |
| `create_project` | Write | Create a new HLK project |
| `delete_project` | Destructive | Permanently delete a project (requires `confirm=True`) |
| `list_available_targets` | Read-only | Discover devices/drivers/systems on test machines |
| `list_project_targets` | Read-only | List targets already added to a project (with machine & PCI/Hardware key) |
| `add_target_to_project` | Write | Add a discovered target to a project |

### Playlists & Smart Test Selection
| Tool | Mode | Description |
| :--- | :--- | :--- |
| `list_playlists` | Read-only | Scan Controller directories for HLK playlist XML files |
| `upload_playlist` | Write | Upload a local playlist XML to the Controller via SFTP/copy |
| `preview_playlist_matches` | Read-only | Preview tests matching a playlist without modifying the project |
| `load_playlist` / `unload_playlist` | Write | Load or unload a playlist via `PlaylistManager` |
| `summarize_tests` | Read-only | Aggregate tests by status, category prefix, machine, and total runtime |
| `search_tests` | Read-only | Filter tests by regex, status, machine/target, max runtime, and pagination |
| `get_test_details` | Read-only | Inspect description, parameters, targets, risk flags, and recent results |

### Scheduling, Monitoring, Logs & Packaging
| Tool | Mode | Description |
| :--- | :--- | :--- |
| `schedule_tests` | Write (`dry_run=True` default) | Preview or asynchronously queue selected tests (supports `machine_names`, `target_key`, `parameters`) |
| `get_run_status` | Read-only | Check project status, Pass/Fail/Running/InQueue counts, and latest results |
| `cancel_tests` | Destructive | Cancel active runs by `result_ids` (or all active runs in a project) |
| `get_failure_logs` | Read-only | Extract failed task error messages, bugcheck status, and attached log filenames (e.g. `Te.wtl`) |
| `parse_wtl_log` | Read-only | Extract and parse `.wtl` (WTT-Logger XML) logs from a test result, Controller path, or local file into rollup counts, failed subtests, HRESULT/file/line errors, warnings, and context messages |
| `export_hlkx` | Write | Package and export an HLK project (`full`, `partial_tests`, or `partial_results`) into an `.hlkx` submission package via `PackageWriter`, with optional local download |

### Test-Machine (SUT) Diagnostics & Provisioning (Optional)
| Tool | Mode | Description |
| :--- | :--- | :--- |
| `list_configured_clients` | Read-only | List test-machine aliases configured in `HLK_CLIENTS_FILE` (without exposing passwords) |
| `diagnose_test_machine` | Read-only | Check admin rights, DNS/hosts, SMB 445, `HLKInstall` share, clock drift, `HLKsvc`, `DTMLLUAdminUser`, `SecureBoot`, `testsigning`, `AutoLogon`, and Controller registration |
| `provision_test_machine` | Destructive (`dry_run=True` default) | Idempotently run selected steps: `sync_hosts`, `configure_network`, `install_client`, `configure_power`, `enable_testsigning`, `configure_autologon`, `onboard_to_pool` |

---

## Development & Testing

```bash
# Install dev dependencies
uv sync --extra dev

# Run offline unit tests (uses MockTransport, zero external dependencies)
uv run pytest -m "not integration" -v

# Lint
uv run ruff check src tests

# Optional: run read-only live integration test against a real HLK Controller
$env:HLK_INTEGRATION="1"
$env:HLK_TRANSPORT="ssh"
$env:HLK_HOST="192.168.1.100"
$env:HLK_USER="your-user"
$env:HLK_PASSWORD="your-password"
uv run pytest -m integration -v
```

## License

MIT
