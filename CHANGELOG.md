# 更新日志（Changelog）

本项目的所有重要版本变更均记录在此文件中。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 与语义化版本规范。

## [1.5.0] - 2026-12-24

### 新增（Added）
- **可选提示词脱敏模式（`CCG_CLAUDE_ISOLATION_GUARD=redact` / `--claude-policy redact`）**：
  - 在 `route`、`init`、`claude-exec` 上新增 `--claude-policy off|on|redact|isolate`，并扩展 `CCG_CLAUDE_ISOLATION_GUARD` 支持 `off`（默认）\| `on` \| `redact`。
  - 使用 IANA **RFC 5737**（`198.51.100.101-254`、`203.0.113.101-254`、`192.0.2.101-254`）、**RFC 3849**（`2001:db8:cc00::/112`）文档保留地址段，以及合成私网段 `10.254.0.0/16`（按 `/24` 保留末段）、`fdcc:cc00::/112`、`fe80::cc00:0/112`、`ccgv-hNNN.example.net`、`CCGV_NET_NNN`、`CCGV_SECRET_NNN`（仅存 SHA-256 摘要且永不还原）与个人信息占位符，对发送给 `claude-exec` 的提示词及自动注入内容做单次扫描脱敏，并在回传响应时单次还原非密钥替身；分配前扫描提示词、`.ccg/`、工作区与 `--add-dir` 目录以规避字面冲突，冲突升级代次时对旧会话返回 `exit 45`（`vault_generation_changed` / `action="START_NEW_CLAUDE_SESSION"`）。
  - 映射库持久化于工作区外的状态目录（`CCG_REDACTION_STATE_DIR`，POSIX 默认 `${XDG_STATE_HOME:-~/.local/state}/ccg-workflow/redaction/<workdir-hash>.json`，目录 `0700` / 文件 `0600`；Windows 默认 `%LOCALAPPDATA%\ccg-workflow\redaction\<workdir-hash>.json`，不保证 POSIX 权限；支持 `CCG_VAULT_FILE` 覆盖），并在启动子进程 `claude` 时剥离映射库路径与非白名单中含敏感值的环境变量（为保证子进程可运行，基础系统、运行时与网络环境变量白名单如 `HOME`、`PATH`、`HTTPS_PROXY` 等会原样保留；若代理 URL 自身包含账号密码，不在自动剥离范围内）。
- **纯英文提示词同步子命令（`ccg_runner.py english prepare|commit`）**：
  - `english prepare [--task-id ID]` 按条目脱敏 `.ccg/goal.md`、`.ccg/decisions.md` 与 `resume_*_prompt.txt`，仅输出缺失或过期的 `{id, kind, source_hash, redacted_text, expected_standins}`。
  - `english commit (--input-file PATH | --input-json JSON)` 校验译文无正文 CJK 字符（代码片段/反引号字面量除外并记录在 `quoted_cjk_literals`）、合成替身种类与次数完全匹配、无新增域名且无未脱敏敏感信息后，原子写入 `.ccg/goal.en.md`、`.ccg/decisions.en.md` 与 `resume_<id>_prompt.en.txt`。`decisions.md` 保留原文供用户和 Codex 使用；Claude 仍以简体中文回复。
  - 译文缺失、过期或校验失败时以 **`exit 45`**（`action="UPDATE_ENGLISH_BRIEF_AND_RETRY"`）拦截，不启动 `claude`，不改发中文，也不触发 `exit 42` 降级。
- **写模式防污染硬停守卫与诚实边界上报（`exit 45`）**：
  - 开源版 `redact` 仅保护提示词与自动注入内容，不包含容器文件系统隔离，JSON 输出固定上报 `redaction={"scope":"prompt","workspace_files":"unprotected","replacements":N,...}`。
  - 当 `replacements > 0` 且处于 `--sandbox workspace-write` 时，在启动 `claude` 前以 **`exit 45`**（`reason="redacted_workspace_write"`、`action="USE_READ_ONLY_OR_DISABLE_REDACTION"`）硬停，防止将合成替身写回真实代码；无替换（`replacements == 0`）时允许写模式继续；`--sandbox read-only` 允许运行并在提示词中附加工作区磁盘文件保持原值、未脱敏的明确提示。

### 变更（Changed）
- **完全向后兼容 `off` 与 `on`**：默认仍为 `CCG_CLAUDE_ISOLATION_GUARD=off`（不启用脱敏或英文 Brief 校验）；`on` 行为保持不变（继续以 `exit 44` 隔离分流）；显式 `--isolate-claude` 始终优先于环境变量，与 `--claude-policy off|redact` 冲突时返回 `exit 44`（`reason="conflicting_claude_policy"`、`action="CORRECT_ARGUMENTS_AND_RETRY"`）；旧工作流中已锁定的 `claude_cli_isolated` 仅在显式传入 `--claude-policy redact` 时清除。
- **翻译与中性泛化规范**：在 `SKILL.md`、`rules/AGENTS.md` 与 `references/templates.md` 中明确纯英文提示词转述规则——忠实翻译原意、主控推断单列 `Coordinator context`、厂商/区域默认照实写（用户要求隐去时标注 `vendor withheld` / `region withheld`，严禁替换为另一家厂商或另一个国家/美国对应产品）、专有 SDK/API/签名/错误码保持真实契约、合规/备案/网络/镜像/时延影响如实说明或显式标注已隐去且可能影响结论。
- 同步五份三端插件/市场清单、安装器、CI 与配置文档版本号至 `1.5.0`，并在 `SECURITY.md` 支持版本表中新增 `1.5.x`。

## [1.4.1] - 2026-12-23

### 修复（Fixed）
- 将基础设施隔离 Guard 对 `ssh`/`sftp`/`scp`/`rsync` 远程命令的识别改为严格线性时间 `O(N)` 的命令参数解析器：正确识别带选项/包装命令的 `ssh`/`sftp`（如 `-i <key>`、`-B`、`-X`、`sudo`/`env`/`sshpass`、重定向与进程替换）以及 `scp`/`rsync` 远程目标（`user@host`、`host:`、`host:path`、方括号 IPv6 `%zone`、动态变量/命令替换主机、`scp://`/`rsync://`、`-e ssh`/`--rsh`），同时脱敏触发记录中的 URL 凭据、远程路径、查询参数与动态表达式内容，不再误拦纯本地命令（如 `rsync -a --exclude=...`、Windows 盘符路径、含 `@` 或时间戳的本地路径），并消除长文本与正则回溯风险。

### 变更（Changed）
- 明确全链路 **Tier 1 本地 `claude-cli` 优先原则**：当当前路由既未隔离 Claude（`claude_cli_isolated` 为 `false`）也未降级至 Tier 3（`architect_lead.engine != "carbon"`）时，主控规划、Phase 4 独立复查以及外部 Gemini（`gemini-web` / `gemini-api` / `gemini-browser`）不可用时的兜底均优先调用本地 `ccg_runner.py claude-exec`（并传入最新配额数据）；仅当 `claude-exec` 返回 `exit 42`（按 `fallback_engine` 分流）或 `route` 选中 Tier 2 时才降级至 Antigravity 内置 Opus 5.5；区分 `exit 44` 的参数冲突（`CORRECT_ARGUMENTS_AND_RETRY`）与基础设施隔离（跳过所有 Claude 引擎交由 Carbon / `ext-worker` 处理）。

## [1.4.0] - 2026-12-23

### 新增（Added）
- 可用 `CCG_HELIUM_MODEL` 指定 Antigravity 前端与长上下文角色的备用模型。新变量优先于已弃用的别名 `CCG_HYDROGEN_MODEL`。两者的空串或纯空白值都视为未设置。

### 变更（Changed）
- 前端备用模型从 `gemini-4-hydrogen-high` 改为 `gemini-helium-high`，`route` 中的备用角色名改为 `helium`。Carbon 仍是首选模型。
- 如果只设置了旧变量，Runner 会原样使用它的值，不打印弃用警告。例如，设置过 `CCG_HYDROGEN_MODEL=gemini-4-hydrogen-high` 的用户仍会使用 Hydrogen。取消该设置即可使用新默认值。
- `config --json` 将 `models.hydrogen` 改名为 `models.helium`，不再输出旧键。读取该字段的脚本需要同步更新。

## [1.3.0] - 2026-12-23

首个公开发布的开源版本，实现 **Antigravity + Claude Code + OpenAI Codex** 三端宿主全面兼容与零硬编码可移植化。

### 新增（Added）
- **三端同根插件与市场清单**：在保持 `skills/ccg/` 单一事实来源的前提下，新增 `.claude-plugin/plugin.json`、`.claude-plugin/marketplace.json`、`.codex-plugin/plugin.json`、`.agents/plugins/marketplace.json`，与根目录 Antigravity `plugin.json` 共享 `1.3.0` 版本契约。
- **三端宿主自适应路由与拓扑**：`ccg_runner.py` 新增 7 级宿主自动检测、`--harness` 参数、`CCG_HARNESS` 环境变量、嵌套子进程环境标记以及 `config [--json]`、`--version` 接口；新增 `references/harness-{antigravity,claude-code,codex}.md` 与常驻规则片段 `harness/{claude-code/CLAUDE.snippet.md,codex/AGENTS.snippet.md}`。
- **跨目录引用与可选路径映射沙箱包装器**：`claude-exec` 新增可重复 `--add-dir <dir>` 参数（在 `--sandbox read-only` 或 `CCG_CLAUDE_SANDBOX=mapped` 下保证只读；按会话持久化，`--resume-session` 自动复用，与 `--sanitized-consult` 互斥校验）；新增可选的 `CCG_CLAUDE_SANDBOX=off|mapped` 路径映射沙箱包装器模式及 `CCG_CLAUDE_SANDBOX_*` 系列变量（默认 `off` 对标准 `claude` 零改动）；新增 Claude CLI 版本与鉴权探测自动重试（`CCG_CLAUDE_PROBE_TIMEOUT_SCALE`）及流式 `init_tools` / `claude_sandbox` 诊断记录。
- **跨平台标准库安装器（`install/`）**：新增 `install.py`、`install.sh`、`install.ps1`，支持 `--harness auto|antigravity|claude-code|codex|all`、`--dry-run`、`--write-rules` 幂等托管规则块、`.ccg-install.json` SHA-256 校验、同名插件只读冲突告警以及不越界卸载。
- **零泄露扫描器与跨平台测试矩阵**：新增 `tools/leak_scan.py`、`tests/` 完整单元测试套件及 GitHub Actions（Ubuntu / macOS / Windows × Python 3.9–3.12）持续集成。
- **双语文档与配置体系**：新增中英双语 `README.md` / `README.en.md`、`docs/{CONFIGURATION,ARCHITECTURE,HARNESSES}.md`、`examples/`、`SECURITY.md`、`CONTRIBUTING.md` 与 MIT `LICENSE`。

### 变更（Changed）
- **全面可移植化与隐私保护**：移除所有本地路径与本地代理兜底端口；新增 `CCG_SCRATCH_DIR`、`CCG_IDE_INSTALL_DIR`、`CCG_PROXY` 及全套 `CCG_*_MODEL` 环境变量；`route` 与 `doctor` 输出中的账号邮箱默认自动掩码（`CCG_SHOW_EMAIL=1` 时才显示明文）。
- **可选 Guard 默认关闭**：Codex 个人工作区账号策略（`CCG_CODEX_ACCOUNT_GUARD=off|personal`）与 Claude CLI 基础设施信息隔离 Guard（`CCG_CLAUDE_ISOLATION_GUARD=off|on`，退出码 `44`）均改为可选功能且默认 `off`（显式 `--isolate-claude` 仍始终生效）。

## [1.2.0] - internal

- 内部原型基线：实现 Antigravity 单宿主 `/ccg` 三层主控降级（`Claude CLI -> Opus -> Carbon`）、`Codex -> Neon` 自动切换、`.ccg/` 磁盘断点续跑、`grill-me` 决策门禁（`exit 43`）与 `gemini-api` CLI 兜底。
