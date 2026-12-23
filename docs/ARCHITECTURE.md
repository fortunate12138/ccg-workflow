# 架构设计（`docs/ARCHITECTURE.md`）

`ccg-workflow` 将多模型协同开发（**Lead 架构师规划 + 互斥文件并行实现 + 跨模型交叉审查 + 磁盘断点续跑**）封装为一套同时兼容 **Antigravity**、**Claude Code** 与 **OpenAI Codex** 三端宿主的统一工作流。

---

## 1. 单一事实来源与三端同根布局

- **核心共享层（`skills/ccg/`）**：`SKILL.md`、`references/templates.md`、`references/harness-*.md` 与 `scripts/ccg_runner.py` 由三端共用，零代码分叉。
- **仓库根目录即三端插件根目录**：
  - Antigravity 读取根目录 `plugin.json`、`rules/AGENTS.md` 与 `skills/ccg/`；
  - Claude Code 读取 `.claude-plugin/{plugin,marketplace}.json` 并自动发现根目录 `skills/ccg/`；
  - Codex 读取 `.codex-plugin/plugin.json` 与 `.agents/plugins/marketplace.json` 并加载 `./skills/`。
- **向后兼容**：当宿主为 `antigravity` 时，`ccg_runner.py` 所有子命令的 JSON 输出仅做向后兼容的字段加法（新增 `harness`、`harness_reason`、`topology`、`fallback_engine`），原有三层降级与 Swarm 协作逻辑 100% 保持不变。

---

## 2. 五阶段工作流与数据流

```mermaid
flowchart TD
    U["用户输入 /ccg 或 $ccg"] --> R["Step 0: ccg_runner.py status + route + init/resume"]
    R --> P1["Phase 1-2 (1_analyze -> 2_plan): 主控架构师探索代码并撰写 .ccg/plan.md"]
    P1 --> G["Mandatory grill-me 门禁: 向用户确认架构取舍与执行层分工"]
    G --> D["ccg_runner.py decide 落盘 .ccg/decisions.md"]
    D --> P3["Phase 3 (3_execute): 按互斥文件归属表并行执行后端/前端/文档任务"]
    P3 -->|exit 42 额度耗尽| FB["读取 fallback_engine + fallback_prompt_file 自动无缝降级"]
    FB --> P3
    P3 -->|exit 43 阻塞决策| HI["向用户提问 -> decide -> --resume-session 无损续跑"]
    HI --> P3
    P3 --> P4["Phase 4 (4_review): 跨模型交叉审查 (.ccg/reviews/latest.md) + 真实测试验证"]
    P4 -->|存在 Critical/Major| FIX["按审查报告修复并复测"]
    FIX --> P4
    P4 -->|Critical/Major 清零且测试全绿| P5["Phase 5 (5_done): checkpoint --phase 5_done --status completed"]
```

---

## 3. Harness 检测优先级与嵌套进程保护

`ccg_runner.py` 按以下 **7 级确定性优先级**解析当前宿主 `(harness, harness_reason)`：

1. **CLI 显式参数**：`--harness <antigravity|claude-code|codex>`（非 `auto`）→ `reason="flag"`
2. **环境变量**：`CCG_HARNESS` → `reason="env:CCG_HARNESS"`
3. **工作区已存状态**：`<workdir>/.ccg/workflow_state.json` 中的 `harness` 字段（`init` 时写入）→ `reason="state"`
4. **Claude Code 环境标记**：`CLAUDECODE=1` 或 `CLAUDE_CODE_ENTRYPOINT` 存在 → `claude-code`
5. **Codex 环境标记**：`CODEX_THREAD_ID`、`CODEX_SANDBOX`、`CODEX_SANDBOX_NETWORK_DISABLED`、`CODEX_CI` 任一存在 → `codex`
6. **Antigravity 环境标记**：`ANTIGRAVITY_AGENT` 或 `ANTIGRAVITY_CONVERSATION_ID` 任一存在 → `antigravity`
7. **默认兜底**：`antigravity`（保障既有环境向后兼容）→ `reason="default"`

**子进程嵌套保护**：
- 当 `ccg_runner.py claude-exec` 启动子 `claude` 进程时，会在子进程环境中注入 `CCG_HARNESS=claude-code`；启动 `codex-exec` / `codex-review` 时注入 `CCG_HARNESS=codex`，防止父宿主环境标记被子进程误继承。
- 若在 `claude-code` 宿主下调用 `claude-exec`，或在 `codex` 宿主下调用 `codex-exec`，Runner 不会硬阻断，但会在 JSON 输出中附带 `warnings: ["recursive_host_invocation"]` 提醒避免自我递归。

---

## 4. 三端执行拓扑与自动降级链

`ccg_runner.py route --harness <H>` 会探测本机可用 CLI、冷却状态与配置，为三大职责输出确定性引擎与降级链：

| 职责角色 | `antigravity` 宿主 | `claude-code` 宿主（Claude 即宿主） | `codex` 宿主（Codex 即宿主） |
| :--- | :--- | :--- | :--- |
| **`architect_lead`（主控架构与规划）** | `claude-cli` → `swarm-opus` (`claude-opus-5-5-high`) → `carbon` (`gemini-4-carbon-high`) | `host`（宿主自身直接担任 Tier 1 Lead，`next_fallback_model: null`） | `claude-cli`（经 `claude-exec`，就绪时） → `host`（Codex 自身规划） |
| **`backend_and_review`（后端开发与交叉审查）** | `codex-cli` → `swarm-neon` (`gemini-4-neon-high`) | `codex-cli`（`codex-exec` / `codex-review`） → `gemini-api`（`gemini-exec` / `gemini-review`，配置 `GEMINI_API_KEY` 时） → `host` | **开发**：`host`（Codex 自写后端）<br>**审查**：`claude-cli`（`claude-exec --sandbox read-only`） → `gemini-api` → `host` |
| **`frontend_and_context`（前端 UI 与长上下文）** | `carbon` / `hydrogen`（原生子智能体或 Swarm） | `gemini-api`（配置 Key 时生成草案并由宿主落盘验证） → `host` | `gemini-api`（生成草案并由宿主落盘验证） → `host` |

> 注：在 `claude-code` 与 `codex` 宿主下，Antigravity 专属 Swarm 配额字段输出为 `null`、`quota_checked=false`；若传入 `--swarm-models-json` 会被自动忽略并记录 `warnings`。

---

## 5. `claude-exec --add-dir` 与可选路径映射沙箱包装器模式

1. **跨目录附加引用（`claude-exec --add-dir <dir>`，可重复）**：
   - 当主控架构师或审查任务需要访问 `<workdir>` 之外的目录（如外部插件目录、兄弟仓库或公共协议库）时，可向 `claude-exec` 传入一个或多个 `--add-dir <dir>`（目录不存在或非目录时返回退出码 `2`）。
   - **只读保证边界（`direct` vs. `mapped`）**：`--add-dir` **仅在 `--sandbox read-only` 或 `CCG_CLAUDE_SANDBOX=mapped` 模式下保证只读**；在默认 `direct` 模式（`CCG_CLAUDE_SANDBOX=off`）配合 `--sandbox workspace-write`（默认 `bypassPermissions`）时，标准 Claude CLI 对 `--add-dir` 目录同样具备写入能力（Runner 会在 JSON 输出中标记 `refs_access: "read-write"` 并发出 `direct_add_dir_not_readonly` 告警）。因此审计外部只读目录时，请务必使用 `--sandbox read-only` 或开启 `CCG_CLAUDE_SANDBOX=mapped`。
   - 挂载列表会按会话与子任务持久化至 `workflow_state.json`（`claude_session_add_dirs` 与 `subtasks.<id>.add_dirs`），后续通过 `--resume-session` 续跑时若未显式重传 `--add-dir` 将自动复用。
   - 参数互斥：严禁将 `--sanitized-consult` 与 `--add-dir` 同时传入（始终以退出码 **`44`** 拒绝，`trigger="sanitized_consult_forbids_add_dir"`）；当 `CCG_CLAUDE_ISOLATION_GUARD=on` 时，`--add-dir` 路径也会一并接受隔离规则扫描。

2. **默认 `direct` 模式 vs. 可选 `mapped` 沙箱包装器模式（`CCG_CLAUDE_SANDBOX`）**：
   - **`direct` 模式（默认，`CCG_CLAUDE_SANDBOX=off`）**：面向标准 `claude` CLI，Runner 仅原样透传 `--add-dir <宿主机绝对路径>`，不改写提示词、不注入沙箱前缀说明、不附加 `--tools` 限制。
   - **`mapped` 模式（可选，`CCG_CLAUDE_SANDBOX=mapped`）**：面向使用自定义容器 / bubblewrap 沙箱包装器封装 `claude` 的用户（将可安全挂载的 `<workdir>` 映射至 `CCG_CLAUDE_SANDBOX_WORKSPACE` 默认 `/workspace`，将各 `--add-dir` 只读映射至 `CCG_CLAUDE_SANDBOX_REFS_ROOT/<alias>` 默认 `/refs/<alias>`；自动拒绝挂载 `/`、`/etc`、`$HOME`、`~/.ssh` 等敏感根目录及 `CCG_CLAUDE_SANDBOX_DENY_FILE` 自定义前缀）。Runner 会自动把提示词中的宿主机路径改写为沙箱内路径、注入简短挂载说明、按读写模式传递 `--tools` 文件工具白名单（`Read,Glob,Grep` 或 `Read,Glob,Grep,Edit,Write`）并在只读时导出 `CCG_CLAUDE_SANDBOX_RO_ENV=1`。在此模式下，即使沙箱内无 Shell/Bash 工具，也**不会**将 Tier 1 `claude-cli` 降级——文件读取、架构规划与编辑由文件工具直接完成，Shell 构建与测试交由外部宿主（Antigravity / Codex）执行。

3. **探测重试与诊断字段**：
   - Claude CLI `--version`（15s）与登录鉴权探测（25s）内置自动重试（可通过 `CCG_CLAUDE_PROBE_TIMEOUT_SCALE` 调整超时倍率）。
   - `doctor` 输出 `claude_cli.sandbox`（`"direct"` \| `"mapped"`）；`config --json` 输出 `claude_sandbox` 配置块；`claude-exec` 结果与报告记录 `claude_sandbox{mode, workspace, workspace_access, refs, requested_tools, init_tools}` 及流式 `system/init` 事件上报的 `init_tools`。

---

## 6. `.ccg/` 磁盘状态目录结构

每个目标工作区下的 `<workdir>/.ccg/` 保存完整的断点、计划、决策与审查产物（建议通过 `.gitignore` 忽略，不提交至业务仓库）：

```text
<workdir>/.ccg/
├── workflow_state.json                 # 当前阶段 (1_analyze..5_done)、harness、主控模型、冷却期、子任务状态与会话 ID
├── plan.md                             # 权威架构设计、共享接口契约与严格互斥的文件归属表
├── decisions.md                        # 用户在 grill-me 门禁确认的决议及运行中追加的 [BTW] 约束（自动注入后续子 CLI）
├── decisions/
│   ├── pending.json                    # 子 CLI 触发 exit 43 (<CCG_DECISION>) 时待用户回答的结构化问题
│   ├── resolved_<id>.json              # 已归档的历史问答记录
│   └── resume_<id>_prompt.txt          # ccg_runner.py decide 生成的无损续跑提示词
├── tasks/
│   ├── <task-id>_prompt.txt            # 派发给子 CLI 的作用域提示词
│   ├── <task-id>.md                    # 子任务执行摘要报告
│   ├── <task-id>_gemini_report.md      # gemini-exec 只读草案/分析输出（由返回 JSON 的 report_path 指向）
│   └── <task-id>_*_fallback_prompt.md  # exit 42 时自动生成的跨引擎接力提示词
└── reviews/
    ├── latest.md                       # Phase 4 主交叉审查报告（Critical / Major / Minor + Verdict）
    ├── codex_review_<timestamp>.md     # Codex 历史审查存档
    └── gemini_api_latest.md            # gemini-review 独立审查输出
```

> 注：`gemini-review --mode uncommitted` 收集未跟踪文本文件时，若因隐私规则或体积限制跳过部分未跟踪文件，会在输出 JSON 中返回 `skipped_untracked_files` 与 `skipped_untracked_count`，提示宿主人工补充核查。

---

## 7. 退出码契约（Exit Codes）

### 7.1 `ccg_runner.py` 退出码

| 退出码 | 含义 | JSON 关键字段与宿主标准动作 |
| :---: | :--- | :--- |
| `0` | 执行成功 | `ok: true`，读取结果并推进 `checkpoint`。 |
| `1` | 一般运行错误 | 查看 `stderr` / 错误信息并修复环境问题。 |
| `2` | CLI 参数错误 | 例如传入不存在或非目录的 `--add-dir` 路径，修正参数后重试。 |
| `42` | 外部 CLI 限流 / 额度耗尽 / 冷却中 | `quota_exhausted: true`、`fallback_engine`、`fallback_model`、`fallback_prompt_file`。**不中断提问**，立即按 `fallback_engine` 切换至下一级引擎接力执行。 |
| `43` | 子 CLI 请求人工决策（`<CCG_DECISION>`） | `needs_user_decision: true`、`decision`（亦保存在 `.ccg/decisions/pending.json`）。向用户展示选项 → 调用 `ccg_runner.py decide` → 用 `--resume-session` 无损恢复原会话。 |
| `44` | Claude CLI 隔离拦截或脱敏咨询参数互斥 | 当 `--sanitized-consult` 与 `--add-dir` 同时传入时始终触发；或当 `CCG_CLAUDE_ISOLATION_GUARD=on` / `--isolate-claude` 启用且检测到非回环 IP / SSH / 国内云标识时触发，自动交由 Gemini 或非 Claude 宿主处理。 |

### 7.2 `install/install.py` 安装器退出码

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 安装 / 卸载 / 校验 / 状态查询成功 |
| `1` | 文件系统或运行时错误 |
| `2` | CLI 参数组合非法（例如 `--harness all` 同时指定单一 `--target`） |
| `3` | 目标目录已存在且不包含 `.ccg-install.json` 安装清单（需传入 `--force` 备份覆盖） |
| `4` | `verify` 完整性校验失败（文件缺失或哈希不匹配） |
