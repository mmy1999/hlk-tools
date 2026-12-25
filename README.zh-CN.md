# hlk-mcp（Windows HLK / WHQL MCP 服务器）

一个面向 **Windows Hardware Lab Kit (HLK / WHQL)** 的 **Model Context Protocol (MCP)** 服务器，支持让 AI 自动完成：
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
uv sync
```

### 2. 在 MCP 客户端中接入

```json
{
  "mcpServers": {
    "hlk": {
      "command": "uv",
      "args": ["--directory", "/path/to/hlk_mcp", "run", "hlk-mcp"],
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

## 测试验证

```bash
# 离线单元测试（MockTransport）
uv sync --extra dev
uv run pytest -m "not integration" -v
uv run ruff check src tests
```
