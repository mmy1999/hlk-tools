# hlk-tools（Windows HLK / WHQL 测试编排与 MCP 工具集）

一个面向 **Windows Hardware Lab Kit (HLK / WHQL)** 的命令行工具与 **Model Context Protocol (MCP)** 服务器，支持让 AI 或脚本自动完成：
- 查看 HLK 机器池、测试机和待测硬件/显卡（Target）
- 在上千个 WHQL 测试项中先聚合概览、再按意图或 Playlist 精准选测
- `dry_run` 预览清单与风险标记后再异步下发调度、追踪状态、提取失败日志与**解析 `.wtl` 日志正文**
- 通过 `PackageWriter` 导出完整或部分 **`.hlkx` 提交包**（支持自动下载回本机）
- 对 Windows 测试机（SUT）执行只读体检与幂等环境部署（双向 `hosts`、网络/SMB、静默装 HLK Client、电源策略、`testsigning`、自动入池）

---

## 架构特点

1. **三种传输后端解耦 (`HLK_TRANSPORT`)**：
   - `ssh`：本机通过 Paramiko 持久 SSH + SFTP 连接远程 Windows Server HLK Controller（**Controller 虚拟机零额外依赖**，不需要装 Python/Node/.NET SDK）。
   - `local`：直接在装有 HLK Controller / Studio 的 Windows 本机运行，开箱即用。
   - `mock`：内置纯内存模拟 HLK 环境，无真机也可体验和跑单测。
2. **持久 PowerShell 5.1 ObjectModel Worker**：
   - `hlk_worker.ps1` 内嵌打包在 Python 包里，自动同步到远端，启动时仅加载一次 `Microsoft.Windows.Kits.Hardware.ObjectModel.dll` 和 `DatabaseProjectManager`，后续查询百毫秒级响应，断线自动重连。
3. **专为上千测项与多机多卡场景优化**：
   - 渐进式披露：`summarize_tests` → `search_tests`（支持正则、状态、机器/设备名、最大预计耗时、分页）→ `get_test_details` → `schedule_tests(dry_run=True)`。
   - 明确区分 `target_key` 与 `machine_name`，避免多卡项目中下发错目标。
4. **内置安全护栏**：
   - `HLK_READ_ONLY=true` 一键只读试用；
   - `schedule_tests`、`provision_test_machine` 默认 `dry_run=True`；
   - `HLK_MAX_SCHEDULE_COUNT` 限制单次最大下发数量；
   - 自动给 `CHAOS` / `Sleep` / `Reboot` / 超 60 分钟用例打 `risk_flags`；
   - `delete_project` 强制要求 `confirm=True`。

---

## 快速开始

### 1. 安装依赖

```bash
git clone https://github.com/mmy1999/hlk-tools.git
cd hlk-tools
uv sync
```

### 2. 在 MCP 客户端中接入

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

> 建议在 HLK Controller 上开启 OpenSSH Server 开机自启：`Set-Service sshd -StartupType Automatic`，并尽量使用 SSH 公钥免密登录。

### 3. 可选：管理多台测试机别名 (`clients.json`)

可以通过 `HLK_CLIENTS_FILE` 指定一个本地 JSON 文件（已被 `.gitignore` 忽略，不会被提交到 Git）：

```json
{
  "gpu-sut-1": {
    "host": "192.168.1.101",
    "port": 22,
    "user": "Administrator",
    "key_path": "~/.ssh/id_rsa",
    "description": "Win11 24H2 GPU Test Machine"
  }
}
```

之后直接对 AI 说：
- “帮我体检一下 `gpu-sut-1` 的 HLK 环境状态”
- “把 `gpu-sut-1` 接入 `TestPool` 池，先 `dry_run` 看一下会改什么”
- “分析项目 `Test1` 里所有 `H264` 且耗时不超过 30 分钟的 `NotRun` 用例，先预览下发清单”

---

## 直接命令行调用（CLI：`hlk` / `hlk-cli` / `hlk-tools`）

无需启动 MCP 服务器，也可通过轻量命令行入口 `hlk`（别名 `hlk-cli` / `hlk-tools`，或 `python -m hlk_tools.cli`）直接调用全部 27 个 MCP 工具能力，复用同一套 `HLKTools` 底层实现与安全护栏，适合人工排查、脚本自动化或 Codex / Antigravity / Trae 等直接执行命令的编码 Agent：

- **命令名**：支持 kebab-case（如 `list-projects`、`schedule-tests`）及与 MCP 工具一致的 snake_case 别名（如 `list_projects`、`schedule_tests`）。
- **配置与覆盖**：默认读取环境变量 `HLK_*` / `.env`，也支持在子命令前后传入 `--transport`、`--host`、`--user`、`--key-path`、`--read-only`、`--clients-file` 等覆盖参数。
- **结构化输出与退出码**：加 `--json` 输出结构化 JSON（失败时同样输出结构化错误对象）；退出码 `0` 表示成功，`1` 表示 HLK/传输/护栏错误，`2` 表示命令行参数或配置错误。

```bash
# 查看全部子命令与参数说明
uv run hlk --help
uv run hlk schedule-tests --help

# 使用内置 mock 后端离线体验（不触碰真实 HLK）
uv run hlk --transport mock get-controller-info --json
uv run hlk --transport mock list-pools-and-machines
uv run hlk --transport mock summarize-tests --project gpu_demo --json
uv run hlk --transport mock search-tests --project gpu_demo --status NotRun --max-runtime-minutes 30 --json

# 调度默认 dry-run 预览，确认后加 --execute 才真正下发
uv run hlk --transport mock schedule-tests --project gpu_demo --test-id test-d3d12-01,test-hdr-01 --json
uv run hlk --transport mock schedule-tests --project gpu_demo --test-id test-d3d12-01 --param CustomFlag=1 --execute --json

# 失败日志提取、.wtl 日志解析与 .hlkx 导出
uv run hlk --transport mock get-failure-logs --project gpu_demo --json
uv run hlk --transport mock parse-wtl-log --project gpu_demo --result-id res-hevc-fail-01 --json
uv run hlk --transport mock export-hlkx --project gpu_demo --output-path 'C:\HLKExport\gpu_demo.hlkx' --dry-run --json

# 测试机（SUT）只读体检与 dry-run 环境配置
uv run hlk --transport mock --clients-file ./clients.json diagnose-test-machine --client-alias gpu-sut-1
uv run hlk --transport mock --clients-file ./clients.json provision-test-machine --client-alias gpu-sut-1 --steps sync_hosts,onboard_to_pool --target-pool TestPool

# 连接真实远程 HLK Controller（示例：只读模式）
uv run hlk --transport ssh --host 192.168.1.100 --user your-user --key-path ~/.ssh/id_rsa --read-only list-projects --json
```

---

## 测试验证

```bash
# 离线单元测试（MockTransport）
uv sync --extra dev
uv run pytest -m "not integration" -v
uv run ruff check src tests
```
