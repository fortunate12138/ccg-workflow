# `ccg-workflow` — 三端兼容（Antigravity / Claude Code / Codex）多模型协同工作流

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)

**[简体中文](./README.md) | [English](./README.en.md)**

`ccg-workflow` 是一套开箱即用的 **`/ccg`（C + C + G）多智能体协同开发与交叉审查工作流**，同一套核心技能与标准库 Runner 原生支持 **Antigravity**、**Claude Code** 与 **OpenAI Codex** 三大宿主环境：

- **两阶段用户驱动的逐角色分工（Two-Stage Role Selection）**：规划前（Stage 1）确认 `planning` 角色，`.ccg/plan.md` 产出后（Stage 2）按 `implementation`、`review`（及可选 `docs`）逐角色由你拍板**引擎/模型 + 推理强度 + 互斥文件范围**，并由 Runner 强制校验执行；
- **并行实现与额度自动降级（Failover）**：外部 CLI 真实限流或额度耗尽（`exit 42`）时自动生成接力提示词并切换下一级模型，**不覆盖你选定的角色分配**，冷却结束后自动恢复原选模型；
- **跨模型交叉审查硬化（Hardened Cross-Review）**：实现完成后强制执行独立 Diff 审计（结论归一化为 `approve` / `request_changes` / `unknown`，仅完整有效审查才原子更新 `.ccg/reviews/latest.md`，支持 `checkpoint --promote-review`）与真实测试验证；
- **跨进程加锁断点续跑与归档（Locked Checkpoints & Archiving）**：基于 `.ccg/workflow_state.lock` 并发安全持久化所有阶段、多待决问题队列、会话 ID 与决策；新流程自动归档旧产物至 `.ccg/runs/<old-id>/`，随时输入 **`继续`** 或重跑 `/ccg` 即可无损恢复。

---

## 三端默认角色分工与自动降级拓扑

各角色均支持按次由用户在 Stage 1 / Stage 2 自定义模型与强度；下表为各宿主的推荐优先级与 `exit 42` 自动降级链：

| 宿主环境 | 主控架构与验收 (`planning`) | 代码实现 (`implementation`) | 交叉代码审查 (`review`) | 前端 UI、长上下文与文档 (`implementation.*` / `docs`) |
| :--- | :--- | :--- | :--- | :--- |
| **Antigravity** | `claude-cli` → `swarm-opus` (`claude-opus-5-5-high`) → `carbon` (`gemini-4-carbon-high`) | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra`) → `swarm-neon` (`gemini-4-neon-high`) | `codex-review` → `reviewer-neon` Swarm | `gemini-4-carbon-high` → `gemini-helium-high` |
| **Claude Code** | `host`（Claude Code 宿主自身担任 Lead） | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra`) → `gemini-api`\* → `host` | `codex-review` → `gemini-review`\* → `host` | `gemini-api`\*（生成草案+宿主落盘） → `host` |
| **OpenAI Codex** | `claude-cli`（经 `claude-exec`） → `host`（Codex 自身） | `host`（Codex 宿主自身实现） | `claude-exec (read-only)` → `gemini-review`\* → `host` | `gemini-api`\*（生成草案+宿主落盘） → `host` |

*\*注：新工作流默认关闭外部 Gemini（`external_gemini_policy: "off"`），仅在用户在工作流中明确授权 `review_only` 或 `all` 后才启用 `gemini-api` 路由或降级。*

---

## 环境要求（所有可选组件均支持优雅降级）

- **必选**：
  - **Python `>= 3.9`**（仅依赖 Python 标准库，**零第三方 `pip` 依赖**）
  - **宿主环境（任选其一或同时安装）**：Antigravity / Claude Code (`2.1+`) / OpenAI Codex CLI (`0.16+`)
- **可选增强组件（未安装、未登录或额度耗尽时均自动降级，绝不阻塞工作流）**：
  - 本地 **Claude Code CLI**（`claude`，用于 Antigravity / Codex 宿主下的主控架构规划与只读交叉审查）
  - 本地 **OpenAI Codex CLI**（`codex`，用于 Antigravity / Claude Code 宿主下的后端实现与 `codex-review`）
  - 官方 **`gemini-api` CLI** + `GEMINI_API_KEY`（默认读取 `~/.config/gemini-api/env`，经用户授权后用于长上下文分析与独立 Diff 审查）
  - **`gemini-web-bridge` MCP**（如 `Luckycat133/gemini-web-mcp` / `Walkoud/gemini-browser-mcp`，经用户授权后可选用于出任务书、Deep Research 与草案分流）

---

## 安装指南

### 方式一：各宿主原生插件方式（推荐）

| 宿主 | 原生安装命令 | 调用语法 |
| :--- | :--- | :--- |
| **Antigravity** | `git clone https://github.com/fortunate12138/ccg-workflow.git ~/.gemini/config/plugins/ccg-workflow`（升级：`git pull`） | `/ccg <需求>` |
| **Claude Code** | 在 Claude Code 内执行：<br>`/plugin marketplace add fortunate12138/ccg-workflow`<br>`/plugin install ccg-workflow@ccg-workflow` | 插件市场安装使用 `/ccg-workflow:ccg <需求>`（个人技能脚本安装使用 `/ccg <需求>`） |
| **OpenAI Codex** | 在终端执行：<br>`codex plugin marketplace add fortunate12138/ccg-workflow`<br>`codex plugin add ccg-workflow@ccg-workflow` | `$ccg-workflow:ccg <需求>` |

### 方式二：跨平台安装脚本（`install.sh` / `install.ps1` / `install.py`）

克隆仓库后，可使用内置事务型安装器按需安装到任意一端或全部已安装宿主（自动安装 `ccg_runner.py`、`ccg_state.py`、`ccg_roles.py` 并记录 `.ccg-install.json` SHA-256 清单；升级或卸载前自动备份用户手工修改过的受管文件至 `<target>.edits-<timestamp>`，中途异常自动回滚）：

```bash
git clone https://github.com/fortunate12138/ccg-workflow.git
cd ccg-workflow

# 1. 预览安装计划（零磁盘写入）
bash install/install.sh --harness auto --dry-run

# 2. 自动检测本机已存在的宿主（~/.gemini, ~/.claude, ~/.codex）并安装，同时写入常驻规则托管块
bash install/install.sh --harness auto --write-rules

# 3. 也可以指定单一宿主或全部三端（antigravity | claude-code | codex | all）
bash install/install.sh --harness claude-code --write-rules
bash install/install.sh --harness codex --write-rules
# 若使用旧版 Codex 技能目录（~/.codex/skills/ccg）：
python3 install/install.py install --harness codex --codex-skills-dir legacy --write-rules

# 4. 查看安装状态与文件哈希校验（未找到任何已安装宿主时 verify 返回退出码 4）
python3 install/install.py status --harness all
python3 install/install.py verify --harness all

# 5. 干净卸载（仅删除清单内文件并移除 CLAUDE.md / AGENTS.md 中的托管块，绝不越界）
bash install/install.sh uninstall --harness all
```

Windows PowerShell 用户可直接运行：

```powershell
.\install\install.ps1 --harness auto --write-rules
.\install\install.ps1 uninstall --harness auto
```

---

## 快速上手

### 1. 在 Antigravity 或 Claude Code 中调用

- **Antigravity / Claude Code（个人技能安装）**：
  ```text
  /ccg 帮我设计并实现用户鉴权与 RBAC 权限模块，前后端并行开发并完成交叉 Code Review
  ```
  *(也可直接在需求中指明角色偏好，例如：`用 6.2sol high 实现，6.3astra medium 复查`——主控会将简称映射为完整模型 ID、一行复述并记录，不重复追问。)*
- **Claude Code（插件市场安装，使用带命名空间的命令）**：
  ```text
  /ccg-workflow:ccg 帮我设计并实现用户鉴权与 RBAC 权限模块，前后端并行开发并完成交叉 Code Review
  ```

### 2. 在 OpenAI Codex 中调用

```text
$ccg 帮我重构订单状态机模块，补齐边界单元测试并做一次严格交叉审查
```
*(若通过 Codex 插件市场安装，也可使用 `$ccg-workflow:ccg <需求>`。)*

### 3. 断点续跑、角色调整与环境诊断

- **断点续跑**：会话中断、切换模型或额度恢复后，直接发送 **`继续`**（或再次执行 `/ccg` / `$ccg`），工作流会自动读取 `<workdir>/.ccg/workflow_state.json` 从当前阶段继续，已完成子任务不会重复执行。
- **中途更新角色或追加约束**：中途想更换后续任务的模型/强度可通过 `decide --roles-file` 更新（对下一次派发生效）；需要注入后续会话的硬约束通过 `decide --note "..."` 写入 `.ccg/decisions.md`（非阻塞旁注通过 `decide --btw --note "..."` 写入 `.ccg/notes.md`）。
- **提前重试冷却中的 CLI**：默认限流冷却 30 分钟；若额度已恢复，可在命令或对话中指定重新尝试（底层对应 `--retry-claude` / `--retry-codex`）。
- **环境诊断**：
  ```bash
  python3 skills/ccg/scripts/ccg_runner.py config
  python3 skills/ccg/scripts/ccg_runner.py doctor
  python3 skills/ccg/scripts/ccg_runner.py route --workdir /path/to/your/project
  ```

---

## 配置概览

用户在工作流中确认的 `role_assignments` 优先级最高；未分配（`optional` 策略）时可通过 CLI 参数或 `CCG_*` 环境变量按需调整（无需修改任何源码）：

- **代理配置**：`CCG_PROXY="http://127.0.0.1:<port>"`（或设为 `off` 强制直连；未设置时自动读取 `~/.profile`，无硬编码端口）。
- **默认模型覆盖**：`CCG_CLAUDE_CLI_MODEL`、`CCG_OPUS_MODEL`、`CCG_CARBON_MODEL`、`CCG_NEON_MODEL`、`CCG_HELIUM_MODEL`、`CCG_CODEX_DEFAULT_MODEL`、`CCG_GEMINI_API_MODEL` 等。
- **外部 Gemini 授权与可选安全策略**：
  - `CCG_ALLOW_EXTERNAL_GEMINI`：收紧或限制外部 `gemini-api` CLI 的可用范围。`v1.6.0` 起新建工作流默认 `external_gemini_policy="off"`；环境变量与工作流已记录的策略始终**取更严格的一方**（即环境变量只能收紧范围，**不能**覆盖用户在工作流中已记录的 `off` 或 `review_only` 拒绝/限制）；
  - `CCG_CODEX_ACCOUNT_GUARD=personal`（默认 `off`）：限制仅在个人 Codex 工作区下调用 Codex CLI；
  - `CCG_CLAUDE_ISOLATION_GUARD=off|on|redact`（默认 `off`；可通过 `--claude-policy off|on|redact|isolate` 或 `--isolate-claude` 按次覆盖）：
    - `on` / `--isolate-claude`：启用 Claude CLI 基础设施信息（IP / SSH / 国内云标识）隔离分流（`exit 44`）；
    - `redact`：开源版**仅对提示词与自动注入内容**做脱敏（IANA RFC 5737/3849 与 `10.254.0.0/16` 替身 + `ccg_runner.py english prepare|commit` 纯英文提示词协议），**工作区磁盘文件保持原值未脱敏**（`workspace_files: "unprotected"`）；`init --goal` 会写入 `.ccg/goal.md`，因此 `redact` 下需先同步 `.ccg/goal.en.md`，且 `--role planning` 自动走只读模式（提示词发生替换时若处于 `workspace-write` 会以 `exit 45` 硬停防止替身污染代码）。映射库存于工作区外的 `CCG_REDACTION_STATE_DIR`（支持 `CCG_VAULT_FILE` 覆盖）。
- **跨目录审计与可选沙箱包装器（Sandbox Wrapper）**：
  - `claude-exec --add-dir <dir>`（可重复）：授权跨目录访问外部仓库/目录（在 `--sandbox read-only` 或 `CCG_CLAUDE_SANDBOX=mapped` 下保证只读挂载），按会话持久化并在 `--resume-session` 时自动复用；
  - `CCG_CLAUDE_SANDBOX=off|mapped`（默认 `off` 对标准 `claude` 零改动；设为 `mapped` 时配合 `CCG_CLAUDE_SANDBOX_*` 适配自定义容器/bwrap 路径映射沙箱包装器，另有 `CCG_CLAUDE_PROBE_TIMEOUT_SCALE` 可调整 CLI 探测超时倍率）。

完整环境变量表与默认值请查阅 **[`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)**（示例文件见 [`examples/ccg.env.example`](./examples/ccg.env.example)）。架构与三端差异详见 **[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)** 与 **[`docs/HARNESSES.md`](./docs/HARNESSES.md)**。

---

## 核心退出码说明（`ccg_runner.py`）

| 退出码 | 触发场景 | 自动处理机制 |
| :---: | :--- | :--- |
| `1` | 子进程失败（原退出码记入 `child_exit_code`）、流式输出未完成（`incomplete`）、审查结论无法识别（`unknown_review_verdict`）或模型/强度无效（`action: "CHECK_MODEL_OR_EFFORT"`） | `CHECK_MODEL_OR_EFFORT` **不触发额度降级、不进入冷却**，提示修正模型名或推理强度；其余按 `reason` 与 `checks` 排障。 |
| `2` | 契约或参数拦截：CLI 与已记录角色冲突（`role_assignment_conflict` / `role_engine_mismatch`）、写范围重叠（`overlapping_write_scope`）、多条待决未传 `--decision-id`、`5_done` 完成门禁未过（`completion_blocked`）或 `--promote-review` 报告不合规 | 模型未启动；修正参数、补齐 `--decision-id` / `--confirm-recommended` 或清空完成门禁阻塞项后重试。 |
| `42` | 本地 Claude CLI 或 Codex CLI 触发真实限流、额度耗尽或处于冷却期 | 输出 `quota_exhausted: true`、`fallback_engine` 与 `fallback_prompt_file`，用一行 `[BTW]` 告知后无缝切换下一级引擎（保留 `role_assignments` 不变）。 |
| `43` | `required` 策略下角色尚未分配（`action: "ASK_ROLE_ASSIGNMENTS"`，`started: false`），或子 CLI 输出 `<CCG_DECISION>` 请求用户拍板 | 角色未分配时补问并运行 `decide --roles-file`；`<CCG_DECISION>` 原子将子任务标为 `blocked` 并存入 `.ccg/decisions/pending/<id>.json`，用户回答经 `decide`（多条带 `--decision-id`）记录后通过 `--resume-session` 无损恢复。 |
| `44` | 启用基础设施信息隔离 Guard（`CCG_CLAUDE_ISOLATION_GUARD=on`、`--isolate-claude`、`--claude-policy isolate` 或旧隔离锁），或参数互斥 | 在启动 `claude` 前拦截：策略隔离自动转交 Gemini 或非 Claude 宿主执行；参数冲突返回 `action: "CORRECT_ARGUMENTS_AND_RETRY"`。 |
| `45` | `redact` 提示词脱敏守卫拦截：写模式存在替换（`redacted_workspace_write`）、英文 Brief 缺失/过期/含正文中文或替身不匹配、`vault_generation_changed`、映射池耗尽或映射库路径不安全 | **原样返回，不启动 `claude`，也不触发 `exit 42` 降级**：按 `action`（如 `USE_READ_ONLY_OR_DISABLE_REDACTION`、`UPDATE_ENGLISH_BRIEF_AND_RETRY`、`START_NEW_CLAUDE_SESSION`、`REVIEW_REDACTION_STATE`）处理后重试。 |

*(安装器 `install/install.py` 退出码：`0` 成功、`1` 运行时错误、`2` 参数非法、`3` 未受管目录冲突、`4` 完整性校验失败或未找到任何已安装目标 `no_targets`。)*

---

## 安全说明

- **`bypassPermissions` 提示**：为避免无头子进程在后台因交互式权限弹窗挂死，`claude-exec --sandbox workspace-write` 默认向 Claude CLI 传递 `bypassPermissions`（只读审查 `--sandbox read-only` 使用 `plan` 模式）。仅建议在受信任的代码仓库中使用，或通过 `CCG_CLAUDE_WRITE_PERMISSION_MODE=acceptEdits` 收紧写权限。
- **密钥与隐私保护**：切勿将 API Key、`.env`、`auth.json` 或业务仓库下的 `.ccg/` 状态目录提交至公开 Git 仓库。`route` 与 `doctor` 默认对账号邮箱进行掩码处理（`CCG_SHOW_EMAIL=0`），新建工作流默认关闭外部 Gemini，两个可选 Guard 默认均为 `off`。若启用开源版 `CCG_CLAUDE_ISOLATION_GUARD=redact`，请注意其仅保护提示词与注入内容，工作区磁盘文件保持原值未受保护（详见 [`SECURITY.md`](./SECURITY.md)）。
- 更多安全策略与漏洞上报方式请参阅 **[`SECURITY.md`](./SECURITY.md)**。

---

## 常见问题（FAQ）

**1. Codex 或 Claude Code 中已经安装过另一个同名的 `ccg-workflow` 插件怎么办？**  
安装器在 `--harness codex` 或 `--harness claude-code` 下会只读检测已有配置并给出 `warnings` 提示（不会擅自覆盖或删除你现有的插件）。若本机存在来自其他市场的同名 `ccg-workflow` 插件（技能名也是 `ccg`），建议先移除旧插件（如 `codex plugin remove ccg-workflow@<旧市场名>`），或仅保留插件安装与技能脚本安装中的一种，以免出现两个同名入口。

**2. 未来模型升级或模型 ID 变更后需要改代码吗？**  
不需要。每轮工作流中你都可以在 Stage 1 / Stage 2 直接选择任意模型 ID（如 `gpt-6.2-sol`、`gpt-6.3-astra`、`claude-opus-5-5-high`、`gemini-4-carbon-high` 等），也可以导出 `CCG_*_MODEL` 环境变量（或在 `~/.codex/config.toml` 中设置 `model`）替换全局默认值，详见 [`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)。

**3. 在 Codex 宿主中运行时，为什么调用 `claude-exec` 或 `gemini-exec` 会报网络错误并回退？**  
Codex 默认的 `workspace-write` 沙箱可能禁止出站网络访问，导致子进程无法连接外部 API。若希望在 Codex 内使用跨 CLI 架构规划或 `gemini-review` 交叉审查，请在启动 Codex 时开启沙箱网络权限（例如 `codex -c sandbox_workspace_write.network_access=true`）；若保持离线沙箱，工作流也会自动优雅退回由 Codex 宿主自身完成规划与审查。

**4. Windows 系统支持情况如何？**  
Python 标准库安装器（`install.ps1` / `install.py`，符号链接无权限时自动回退为文件复制）、基于 `msvcrt` 的跨进程状态锁与核心工作流均在 GitHub Actions Windows CI（Python 3.9–3.12）上持续验证；部分基于 POSIX `/proc` 与进程组信号的子进程树清理特性仅在 Linux / macOS 下完整生效。

---

## 贡献与开源协议

欢迎提交 Issue 与 Pull Request！参与开发前请阅读 **[`CONTRIBUTING.md`](./CONTRIBUTING.md)**（包含单元测试与推送前零泄露扫描说明）。版本变更记录见 **[`CHANGELOG.md`](./CHANGELOG.md)**。

本项目基于 **[MIT License](./LICENSE)** 开源。
