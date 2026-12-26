# 更新日志（Changelog）

本项目的所有重要版本变更均记录在此文件中。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 与语义化版本规范。

## [1.6.0] - 2026-12-25

### 新增（Added）
- **两阶段用户驱动的逐角色模型、推理强度与范围选择契约（`ccg_roles.py` + `ccg_runner.py`）**：
  - 新增标准库模块 `skills/ccg/scripts/ccg_roles.py`（延迟导入，保持 `ccg_runner.py --version` 与 `config` 单文件独立可运行），支持四类基础角色（`planning`、`implementation`、`review`、`docs`）及 `<base>.<suffix>` 子角色拆分。
  - 新增 `init --role-policy {required,optional}`（CLI 默认 `optional` 以保持脚本兼容；`SKILL.md` 工作流显式传 `--role-policy required`）、`decide (--roles-file PATH | --roles-json JSON)`，并在 `claude-exec`、`codex-exec`、`codex-review`、`gemini-exec`、`gemini-review` 上新增 `--role ROLE`（默认映射：`codex-exec` → `implementation`，`codex-review` / `gemini-review` → `review`；`claude-exec` 与 `gemini-exec` 在 `required` 下须显式指定 `--role`）。
  - 确定两阶段提问协议：**Stage 1（规划前）**仅确认 `planning`（纯只读审计仅确认 `review`；用户已在首条消息指明时直接映射完整模型 ID、一行复述并记录）；**Stage 2（Step 1.5 `.ccg/plan.md` 完成后）**对 `implementation`、`review` 及（如适用）`docs` 每角色一题确认“引擎/模型 + 推理强度 + 负责范围”，并单独确认外部 Gemini 授权策略（同模型实现与审查时给出自审提示而不阻断；审查后返工沿用 `implementation`；中途变更通过 `decide --roles-file` 对下一次派发生效）。
  - 严格强制用户决定高于 CLI 参数：命令行 `--model` / `--effort` 与已记录分配不一致时以 **`exit 2`**（`role_assignment_conflict`）拒绝启动；命令与分配引擎不符返回 **`exit 2`**（`role_engine_mismatch`）；写角色（`implementation*`、`docs*`）路径/glob 范围重叠返回 **`exit 2`**（`overlapping_write_scope`）；`required` 策略下未分配角色返回 **`exit 43`**（`action="ASK_ROLE_ASSIGNMENTS"`，`started=false`，不写待决文件、不改流程状态）。
  - 所有执行与审查输出统一附带 `role`、`requested_model`、`requested_effort`、`model_source`、`reported_model`（CLI 未上报时为 `null`，不以请求值冒充）与 `assignment_revision`；自动向提示词注入角色范围并在 Git 写任务结束后上报 `out_of_scope_changes`（仅报告，不自动回滚）。
  - 区分真实限额与参数错误：`exit 42` 自动降级**不覆盖** `role_assignments`（仅记录在子任务 `effective_engine` / `effective_model`，冷却结束后自动恢复用户所选模型）；无效模型名或不受支持的推理强度返回 **`exit 1`**（`reason="invalid_model_or_effort"`，`action="CHECK_MODEL_OR_EFFORT"`），绝不误触发 `exit 42` 降级或冷却。
- **跨进程状态锁、多待决决策队列、旧流程归档与 `5_done` 完成门禁（`ccg_state.py`）**：
  - 新增标准库模块 `skills/ccg/scripts/ccg_state.py`，基于 `<workdir>/.ccg/workflow_state.lock`（POSIX `fcntl.flock` / Windows `msvcrt.locking`）保护所有状态与决策并发写入；`workflow_id` 附加随机十六进制后缀防同秒碰撞，后台过期任务遇到 `workflow_id` 不一致时返回 `stale_workflow: true` 而不覆盖新状态；锁超时仍保留任务报告并返回 `state_saved: false`。
  - 支持多条并发待决问题（`.ccg/decisions/pending/<decision-id>.json`，同时维护 `.ccg/decisions/pending.json` 指向最早一条未决问题以兼容旧脚本）：新增 `decide --decision-id ID`（多于一条待决时必传，漏传返回 `exit 2` `decision_id_required`）与 `decide --confirm-recommended`（空答案确认推荐项时必传）；`exit 43` 在同一把锁内原子记录子任务 `status="blocked"` 与待决文件，全部待决问题解决后才退出 `waiting_user`。
  - `init` 在初始化新工作流前自动将旧流程的 `plan.md`、`goal*`、`decisions*`、`notes.md`、`reviews/` 归档至 `.ccg/runs/<old-workflow-id>/`（保留长期偏好文件 `.ccg/preferences.md`），并将上一轮 `role_assignments` 移入 `role_assignment_meta.previous`（仅供展示参考，绝不自动沿用）。
  - `checkpoint --phase 5_done`（或 `--status completed`）新增完成门禁校验：存在未决问题、未解决冲突或处于 `running` / `in_progress` / `partial` / `blocked` / `fallback_pending` 的子任务时以 **`exit 2`**（`completion_blocked`）拦截并列出 `blockers`；校验通过时 `--phase 5_done` 自动将 `status` 同步设为 `completed`。
- **审查可靠性硬化与 `checkpoint --promote-review`**：
  - 新增 `checkpoint --promote-review FILE`：校验独立审查报告（要求常规非符号链接文件、剥离 CommonMark 代码围栏与 `## Prompt` / `## Errors / Stderr` 区块后含 `- **Exit Code**: 0`、归一化结论为 `approve` 或 `request_changes` 且无 `<CCG_DECISION>`）后原子晋升至 `.ccg/reviews/latest.md`（不合规返回 `exit 2` `invalid_review_file`）。
  - 审查结论统一归一化为 `approve` | `request_changes` | `unknown`（`unknown` 返回 `exit 1` `unknown_review_verdict`，绝不当作通过）；仅完整退出、结论有效且无待决问题的审查才更新 `latest.md`。
  - 区分精确 Diff 审查（`gemini-review` 上报 `files_reviewed`）与智能体只读审查（`codex-review` 上报 `files_in_scope`）；支持尚未产生首次提交（unborn `HEAD`）仓库的暂存区 Diff 审查；当存在 `.ccg/plan.md` 或 `.ccg/decisions.md` 时，`codex-review` 自动切换为 `codex exec -s read-only` 以完整注入方案、决策与范围。
- **能力摘要、稳定英文条目 ID 与统一结果信封**：
  - `route` 与 `doctor` 输出新增 `capabilities` 摘要（Codex 默认模型与可选强度、Claude 可选强度与沙箱模式、当前生效的 `external_gemini_policy` 与 `role_policy`）。
  - 执行与审查子命令统一返回 `exit_code`、`child_exit_code`、`started`、`resumable`、`status`、`reason`、`action` 与 `checks`（`process`、`model`、`writeback`、`verify`）。
  - `english prepare|commit` 升级为稳定条目 ID，当 `source_hash` 未变时自动复用并迁移已有英文译文。
- **安装器事务回滚、本地修改自动备份与分层跨平台 CI**：
  - `install/install.py` 同步安装并校验 `ccg_state.py` 与 `ccg_roles.py`；升级或卸载前比对 `.ccg-install.json` SHA-256，发现用户手工修改过的受管文件时自动备份至 `<target>.edits-<UTC时间戳>/`（记录于 `backed_up_files`，无需 `--force` 即可安全重装修复）；引入 `InstallTransaction`，中途任意写入失败时自动完整回滚（`rollback: "restored"`）。
  - GitHub Actions CI 升级为分层矩阵：PR 与 `main` 推送运行静态检查 + 4 组核心矩阵（Ubuntu 3.9/3.12、macOS 3.12、Windows 3.12）并自动取消同分支旧任务；每周定时、`v*` 标签与手动触发运行完整 10 组跨平台矩阵；测试套件改用跨平台 Python 替身 + Windows `.cmd` 包装器并将隔离规则检测改为进程内直测以大幅提速。

### 变更（Changed）
- **【行为变更】新工作流默认关闭外部 Gemini 且禁止环境变量放宽已记录的拒绝**：`init` 新建工作流默认写入 `external_gemini_policy="off"`（未包含该字段的旧版 `workflow_state.json` 保持原有兼容行为）；环境变量 `CCG_ALLOW_EXTERNAL_GEMINI` 改为与已记录策略取**更严格**的一方（只能收紧，不能覆盖用户在工作流中已记录的 `off` 或 `review_only` 限制）。
- **【行为变更】`init` 落盘 `.ccg/goal.md` 与 `redact` 模式规划只读化**：传入 `--goal` 或 `--goal-file` 时，`init` 会将目标原文写入 `.ccg/goal.md`；因此在启用 `--claude-policy redact` / `CCG_CLAUDE_ISOLATION_GUARD=redact` 时，首次调用 `claude-exec` 前须先通过 `english prepare|commit` 同步 `.ccg/goal.en.md`（否则返回 `exit 45` `UPDATE_ENGLISH_BRIEF_AND_RETRY`），且 `redact` 模式下 `--role planning` 强制走只读（显式传 `--sandbox workspace-write` 返回 `exit 2` `redacted_planning_requires_read_only`），由 Claude 输出方案正文、主控写入 `.ccg/plan.md`。
- **【行为变更】子进程退出码归一化与备注分流**：未经 Runner 验证的子进程原始退出码（即便碰巧为 `42`–`45`）统一归一化为 Runner `exit_code: 1` 并保留在 `child_exit_code` 中；模型的 `<CCG_BTW>` 与 `decide --btw` 非阻塞附注统一写入 `.ccg/notes.md`（不混入自动注入的 `.ccg/decisions.md`；需作为硬约束注入后续会话的中途要求请使用不带 `--btw` 的 `decide --note`）。
- **【行为变更】安装器 `verify` 空目标返回退出码 `4`**：当 `install.py verify`（含 `--harness auto`）未检测到任何已安装目标时，现在返回退出码 `4`（`status="no_targets"` 或 `"not-installed"`），不再静默返回 `0`。
- 更新文档与路由快照中的 Codex 高阶模型示例为 `gpt-6.3-astra`（默认主力仍为 `gpt-6.2-sol`，Antigravity Helium 备用模型 ID 保持 `gemini-helium-high`）；同步五份插件清单、安装器、Runner、CI 与文档版本号至 `1.6.0`。

### 修复（Fixed）
- **修复额度耗尽误判与冷却计时刷新缺陷**：额度检测仅检查错误事件（`turn.failed`、`error`）、`stderr` 与标记失败的最终结果，不再因模型读取了包含 `"429 too many requests"` 字样的源码或工具输出而误判为 `exit 42`；仅真实额度耗尽才写入 `exhausted_at`，冷却期内重试、缺少可执行文件（`binary_missing`）或账号策略拦截（`policy_blocked`）不再重置冷却时间或污染额度状态；`route` 探测结束后在状态锁内重读最新状态再落盘，防止覆盖并发更新。
- **修复流式空输出假成功与 Codex 超时丢结果问题**：JSON 流式执行要求收到完成事件且正文非空（空流或仅初始化事件判为 `status="incomplete"`、`exit 1`；`error` 后正常完成则保留成功并记录 `warnings`）；捕获所有 Codex 子进程 `TimeoutExpired`，超时后仍完整保存已捕获输出、`thread_id` 与报告文件并将子任务标为 `failed`；续跑 Codex 会话时如实标记沙箱继承警告。
- **修复中文任务名文件覆盖与审查围栏误判**：纯 ASCII 任务 ID 保持原文件名不变，经清洗的非 ASCII（如中文）任务 ID 自动追加短哈希后缀避免不同中文任务互相覆盖；审查结论提取自动屏蔽 CommonMark 围栏代码块与报告头部的 `## Prompt` 区块，无效分支/提交引用直接报错返回 `exit 2` 而不再当作空 Diff 放行。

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
