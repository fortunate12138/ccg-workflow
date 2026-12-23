# 三端宿主兼容指南（`docs/HARNESSES.md`）

`ccg-workflow` 同时支持 **Antigravity**、**Claude Code** 与 **OpenAI Codex** 三种宿主环境。本文档横向对比三端在发现机制、安装方式、调用命令、Runner 寻址与交互原语上的差异。

---

## 1. 三端核心差异速查表

| 维度 | Antigravity | Claude Code (`2.1+`) | OpenAI Codex (`codex-cli 0.16+`) |
| :--- | :--- | :--- | :--- |
| **插件清单** | 根目录 [`plugin.json`](../plugin.json) | [`.claude-plugin/plugin.json`](../.claude-plugin/plugin.json) + [`marketplace.json`](../.claude-plugin/marketplace.json) | [`.codex-plugin/plugin.json`](../.codex-plugin/plugin.json) + [`.agents/plugins/marketplace.json`](../.agents/plugins/marketplace.json) |
| **原生插件安装（推荐）** | `git clone https://github.com/fortunate12138/ccg-workflow.git ~/.gemini/config/plugins/ccg-workflow` | `/plugin marketplace add fortunate12138/ccg-workflow` 后执行 `/plugin install ccg-workflow@ccg-workflow` | `codex plugin marketplace add fortunate12138/ccg-workflow` 后执行 `codex plugin add ccg-workflow@ccg-workflow` |
| **脚本安装默认目标** | `~/.gemini/config/plugins/ccg-workflow`（完整白名单载荷） | `~/.claude/skills/ccg`（仅 `skills/ccg/**` + `LICENSE`） | `~/.agents/skills/ccg`（`--codex-skills-dir legacy` 为 `~/.codex/skills/ccg`） |
| **调用入口** | `/ccg <需求>` | 个人技能安装使用 `/ccg <需求>`；插件市场安装使用带命名空间的 `/ccg-workflow:ccg <需求>` | 个人技能安装使用 `$ccg <需求>`；插件市场安装使用 `$ccg-workflow:ccg <需求>` |
| **常驻规则文件** | 插件内置 [`rules/AGENTS.md`](../rules/AGENTS.md) 自动加载 | 可选 `--write-rules` 写入 `~/.claude/CLAUDE.md` 托管块（源：[`harness/claude-code/CLAUDE.snippet.md`](../harness/claude-code/CLAUDE.snippet.md)） | 可选 `--write-rules` 写入 `~/.codex/AGENTS.md` 托管块（源：[`harness/codex/AGENTS.snippet.md`](../harness/codex/AGENTS.snippet.md)） |
| **宿主检测环境变量** | `ANTIGRAVITY_AGENT`、`ANTIGRAVITY_CONVERSATION_ID`（及默认兜底） | `CLAUDECODE=1`、`CLAUDE_CODE_ENTRYPOINT` | `CODEX_THREAD_ID`、`CODEX_SANDBOX`、`CODEX_SANDBOX_NETWORK_DISABLED`、`CODEX_CI` |
| **`RUNNER` 默认解析** | `$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/scripts/ccg_runner.py` | `${CLAUDE_SKILL_DIR}/scripts/ccg_runner.py`（回退 `$HOME/.claude/skills/ccg/scripts/ccg_runner.py`） | `<SKILL.md 所在目录>/scripts/ccg_runner.py`（个人技能默认 `$HOME/.agents/skills/ccg/scripts/ccg_runner.py`） |
| **主控架构师 (`Lead`)** | `claude-cli` → `swarm-opus` → `carbon` | `host`（Claude Code 自身） | `claude-cli` → `host`（Codex 自身） |
| **后端实现 (`Backend`)** | `codex-cli` → `swarm-neon` | `codex-cli` → `gemini-api` → `host` | `host`（Codex 自身直接实现） |
| **交叉审查 (`Review`)** | `codex-review` → `reviewer-neon` Swarm | `codex-review` → `gemini-review` → `host` | `claude-exec (read-only)` → `gemini-review` → `host` |
| **用户确认门禁交互** | Antigravity `ask_question` 工具 | `AskUserQuestion` 工具或对话选项提问 | 对话选项提问 |

---

## 2. 各端详细安装与使用指引

### 2.1 Antigravity

- **推荐方式（直接 Git 克隆）**：
  ```bash
  git clone https://github.com/fortunate12138/ccg-workflow.git ~/.gemini/config/plugins/ccg-workflow
  ```
  后续升级只需在该目录执行 `git pull`。若你的 Antigravity 配置目录通过 `ANTIGRAVITY_GEMINI_DIR` 自定义，请将 `~/.gemini` 替换为 `$ANTIGRAVITY_GEMINI_DIR`。
- **使用方式**：在对话框输入 `/ccg <你的需求>`。建议主会话选择 `Gemini 4 Carbon (High)` 或 `Orchestrator (Carbon)`，触发零调研快速交接逻辑，由 Tier 1 本地 Claude Code CLI 或 Tier 2 Opus Swarm Worker 承担架构规划。

### 2.2 Claude Code

- **方式 A：原生插件市场（推荐）**
  在 Claude Code 中依次执行：
  ```text
  /plugin marketplace add fortunate12138/ccg-workflow
  /plugin install ccg-workflow@ccg-workflow
  ```
  安装后使用带命名空间的 `/ccg-workflow:ccg <需求>` 触发（注：个人技能安装 `~/.claude/skills/ccg` 时才使用无命名空间的 `/ccg <需求>`），`${CLAUDE_SKILL_DIR}` 会由 Claude Code 自动展开。
- **方式 B：安装为个人技能（`~/.claude/skills/ccg`）**
  ```bash
  bash install/install.sh --harness claude-code --write-rules
  ```
  - `--write-rules` 会在 `${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md` 中幂等写入一段带 `<!-- BEGIN ccg-workflow (managed by install.py) -->` 标记的常驻规则块，支持输入“继续”时自动从 `.ccg/workflow_state.json` 断点恢复；卸载时会自动移除该托管块，不改动文件中的其他内容。

### 2.3 OpenAI Codex

- **方式 A：原生插件市场（推荐）**
  ```bash
  codex plugin marketplace add fortunate12138/ccg-workflow
  codex plugin add ccg-workflow@ccg-workflow
  ```
  安装后在 Codex 中通过 `$ccg-workflow:ccg <需求>` 调用。
- **方式 B：安装为用户技能（`~/.agents/skills/ccg`）**
  ```bash
  bash install/install.sh --harness codex --write-rules
  ```
  - 默认安装至新版技能目录 `~/.agents/skills/ccg`（调用语法 `$ccg <需求>`）；若使用旧版目录结构，可加 `--codex-skills-dir legacy` 安装至 `${CODEX_HOME:-~/.codex}/skills/ccg`。
  - `--write-rules` 会在 `${CODEX_HOME:-~/.codex}/AGENTS.md` 中幂等写入托管规则块。
  - **沙箱联网提示**：Codex 默认的 `workspace-write` 沙箱可能禁止出站网络访问，会导致在 Codex 内调用 `claude-exec` 或 `gemini-exec` / `gemini-review` 失败；如需启用跨 CLI 规划与交叉审查，启动 Codex 时请允许沙箱联网（例如 `-c sandbox_workspace_write.network_access=true`），否则工作流会自动优雅退回 Codex 宿主自身执行。

---

## 3. 同名插件/技能并存冲突说明

- **Codex 同名插件冲突**：如果你此前在 Codex 中安装过其他市场来源的同名插件（例如 `ccg-workflow@<其他市场>`，技能名同样为 `ccg`），运行 `install.py --harness codex` 时会只读检测 `$CODEX_HOME/config.toml` 并输出 `warnings` 告警（安装器**绝不会**擅自修改或删除已有插件）。建议先执行 `codex plugin remove ccg-workflow@<旧市场名>`，或统一只保留一种安装方式，避免两个 `$ccg` 技能重名覆盖。
- **Claude Code 插件与个人技能重复**：如果同时通过 `/plugin install` 安装了插件、又用 `install.py --harness claude-code` 安装了 `~/.claude/skills/ccg` 个人技能，Claude Code 中会同时出现 `/ccg-workflow:ccg` 与 `/ccg` 两个入口。只保留其中一种即可（运行 `python3 install/install.py uninstall --harness claude-code` 可干净移除个人技能副本）。
