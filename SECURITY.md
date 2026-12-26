# 安全政策（Security Policy）

## 支持的版本

| 版本 | 安全更新支持 |
| :--- | :---: |
| `1.6.x` | 支持 |
| `1.5.x` | 支持 |
| `1.4.x` | 支持 |
| `1.3.x` | 支持 |
| `< 1.3.0` | 不支持（内部历史版本） |

---

## 报告安全漏洞

如果你在 `ccg-workflow` 中发现了潜在的安全漏洞（例如命令注入、安装器路径越界删除、凭据泄露风险等），**请勿直接在公开 Issue 中披露完整利用细节**：

1. **推荐渠道**：通过 GitHub 仓库的 **Private Vulnerability Reporting（私密漏洞报告）** 提交：  
   `https://github.com/fortunate12138/ccg-workflow/security/advisories/new`
2. 若属于不包含敏感利用载荷的一般性安全加固建议，可直接提交公开 GitHub Issue 讨论。

维护者会在收到报告后尽快确认影响范围、制定修复方案并在发布补丁后致谢。

---

## 安全模型与使用注意事项

### 1. 无头子 CLI 写权限模式（`bypassPermissions` 警示）

- 当 `ccg_runner.py claude-exec` 以 `--sandbox workspace-write`（默认写模式）启动本地 Claude Code CLI 时，为防止后台无头子进程因等待交互式终端确认而永久挂起，默认会传递 `--permission-mode bypassPermissions`。
- 当使用 `--sandbox read-only`（如只读架构审计、交叉审查或 `redact` 模式下的 `--role planning`）时，Runner 强制使用只读的 `plan` 权限模式。
- **加固建议**：
  - 仅在受信任的代码仓库与分支上运行写模式 `/ccg` 工作流；
  - 如需收紧默认写权限，可导出环境变量 `CCG_CLAUDE_WRITE_PERMISSION_MODE=acceptEdits`（或在单次调用时显式传入 `--permission-mode acceptEdits`）。

### 2. 凭据、隐私与 `.ccg/` 状态隔离

- **切勿提交密钥与运行态目录**：请确保业务项目将 `.ccg/`、`.env` 等列入 `.gitignore`。`<workdir>/.ccg/`（及历史归档目录 `.ccg/runs/<old-id>/`）中可能包含用户目标原文（`goal.md`）、任务提示词、代码 Diff 片段与会话元数据。
- **外部模型分流默认关闭与单向收紧边界**：`v1.6.0` 起，新建工作流（`init`）默认将 `external_gemini_policy` 设为 `"off"`（禁用外部 Gemini），仅在用户显式授权 `review_only` 或 `all` 后才允许调用；且环境变量 `CCG_ALLOW_EXTERNAL_GEMINI` 只能收紧权限，**无法覆盖或放宽**工作流中已记录的 `off` 或 `review_only` 拒绝/限制。启用 `gemini-web-bridge` MCP 或 `gemini-api` CLI 分流时，严禁向外部服务发送真实 API 密钥、私钥或生产凭据（注意 `gemini-exec` 与 `gemini-review` 会附带未脱敏的 `decisions.md`、`plan.md` 或 `git diff`）。`~/.config/gemini-api/env`（或 `CCG_GEMINI_API_ENV_FILE`）中的 `GEMINI_API_KEY` 在 `doctor` 与 `config` 输出中始终自动掩码。
- **邮箱默认脱敏**：`route`、`doctor` 与 `status` 默认通过掩码输出账号邮箱（如 `a***@example.com`），仅在显式设置 `CCG_SHOW_EMAIL=1` 时显示明文。

### 3. 可选运行时策略与提示词脱敏边界（默认关闭）

- `CCG_CODEX_ACCOUNT_GUARD`（默认 `off`）与 `CCG_CLAUDE_ISOLATION_GUARD`（默认 `off`，支持 `off` | `on` | `redact`）均为客户端侧辅助策略开关，用于帮助有特定合规、数据最小化或账号隔离需求的开发者做本地路由与提示词处理，**不能替代**操作系统级网络防火墙、容器沙箱或最小权限凭据管理。
- **开源版 `redact` 模式的明确边界（仅保护提示词，工作区文件未受保护）**：
  - 开源版不包含容器级文件系统镜像隔离，因此 `CCG_CLAUDE_ISOLATION_GUARD=redact`（或 `--claude-policy redact`）**仅对发送给 `claude-exec` 的提示词与自动注入内容进行脱敏**（JSON 结果中显式标注 `redaction.scope="prompt"` 与 `redaction.workspace_files="unprotected"`），**工作区磁盘文件保持原值未脱敏**；当 Claude 通过文件工具直接读取磁盘文件时，仍可看到工作区文件中的原始文本。此外，Claude Code CLI 自身附加的上下文（如工作目录名、git 状态、账号邮箱等）不经过 Runner 提示词脱敏层。
  - `init` 传入目标时会写入 `.ccg/goal.md`，因此 `redact` 模式下首次派发 `claude-exec` 前须通过 `english prepare|commit` 生成经校验的 `.ccg/goal.en.md`（缺失或过期会以退出码 **`45`** `UPDATE_ENGLISH_BRIEF_AND_RETRY` 拦截），且 `--role planning` 在 `redact` 下强制只读（显式传 `--sandbox workspace-write` 返回退出码 **`2`** `redacted_planning_requires_read_only`）。
  - 为防止 Claude 将提示词中的合成替身（如 RFC 5737/3849 文档地址、`10.254.0.0/16`、`ccgv-hNNN.example.net` 或 `CCGV_*` 占位符）写回真实源码，当提示词存在至少一处替换（`replacements > 0`）且处于 `--sandbox workspace-write` 写模式时，Runner 会在启动 `claude` 前以退出码 **`45`**（`action="USE_READ_ONLY_OR_DISABLE_REDACTION"`）硬停；仅只读运行（`--sandbox read-only`，并在提示词中附加磁盘文件未脱敏提示）或零替换场景下允许继续。
  - 映射库默认存于工作区外部的独立状态目录（POSIX：`${XDG_STATE_HOME:-~/.local/state}/ccg-workflow/redaction/<workdir-hash>.json`，目录 `0700`、文件 `0600`；Windows：`%LOCALAPPDATA%\ccg-workflow\redaction\<workdir-hash>.json`，位于用户目录但不保证 POSIX 权限），严禁置于工作区内或作为符号链接；密钥（`CCGV_SECRET_*`）在映射库中仅存 SHA-256 摘要且永不还原。

### 4. 安装器安全边界、本地改动备份与事务回滚

- `install/install.py` 将所有受管文件（含 `ccg_runner.py`、`ccg_state.py`、`ccg_roles.py`）的路径与 SHA-256 记录在目标目录内的 `.ccg-install.json`，拒绝跟随符号链接目标或跨父目录符号链接写入，并在 `CLAUDE.md` / `AGENTS.md` 中严格限定带 `ccg-owner` 标记的托管块范围。
- **用户本地改动保护**：升级（重装）或执行 `uninstall` 前，安装器会比对已安装文件与 `.ccg-install.json` 中的 SHA-256；若受管文件曾被用户在本地修改过，会先自动将其备份到同级 `<target>.edits-<UTC时间戳>/` 目录（并在输出 `backed_up_files` 中报告备份路径），既不破坏免 `--force` 的重装修复体验，也防止静默丢失本地修改。
- **事务原子性与回滚**：所有安装、升级、规则块改写与卸载均在同文件系统的 `InstallTransaction` 暂存事务中执行；若中途任意步骤发生 I/O 或权限异常，安装器会自动逆序还原全部已替换文件与规则块（`rollback: "restored"`）。
- **严格校验与不越界卸载**：执行 `uninstall` 时**仅删除安装清单登记的文件并移除属于当前安装路径的托管块**；遇到未受管的非空目标目录或未受管冲突路径会以退出码 `3` 中止（需 `--force` 才会在完整备份后替换）；执行 `verify` 时若文件缺失、哈希不符或未检测到任何已安装宿主目标（`no_targets` / `not-installed`），统一返回非零退出码 `4`。
