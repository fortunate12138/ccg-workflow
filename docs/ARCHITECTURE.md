# 架构设计（`docs/ARCHITECTURE.md`）

`ccg-workflow` 将多模型协同开发（**两阶段用户角色选型 + Lead 架构师规划 + 互斥文件并行实现 + 硬化跨模型交叉审查 + 加锁磁盘断点续跑**）封装为一套同时兼容 **Antigravity**、**Claude Code** 与 **OpenAI Codex** 三端宿主的统一工作流。

---

## 1. 单一事实来源、共用标准库模块与三端同根布局

- **核心共享层（`skills/ccg/`）**：
  - `SKILL.md`、`references/templates.md`、`references/harness-*.md` 由三端共用；
  - `scripts/ccg_runner.py` 作为 CLI 入口，按需**延迟导入**同目录下的两个纯标准库模块 `scripts/ccg_state.py`（跨进程文件锁、原子写入、多待决决策队列与 `5_done` 完成门禁）与 `scripts/ccg_roles.py`（角色分配校验、引擎/强度约束、写范围重叠检测、越界文件比对与模型参数错误分类）。延迟导入确保单独复制 `ccg_runner.py` 时，`--version` 与 `config` 仍可独立运行。
- **仓库根目录即三端插件根目录**：
  - Antigravity 读取根目录 `plugin.json`、`rules/AGENTS.md` 与 `skills/ccg/`；
  - Claude Code 读取 `.claude-plugin/{plugin,marketplace}.json` 并自动发现根目录 `skills/ccg/`；
  - Codex 读取 `.codex-plugin/plugin.json` 与 `.agents/plugins/marketplace.json` 并加载 `./skills/`。
- **向后兼容**：状态结构升级至 `schema_version: 2`，同时 `status`、`resume`、`checkpoint` 与 `decide` 完整兼容旧版 v1 `workflow_state.json`。

---

## 2. 五阶段工作流与两阶段角色选择数据流

```mermaid
flowchart TD
    U["用户输入 /ccg 或 $ccg"] --> R["Step 0: status + route + init (--role-policy required, 归档旧流程)"]
    R --> S1["Stage 1 角色确认: 仅确认 planning (纯只读审计仅确认 review) -> decide --roles-file"]
    S1 --> P1["Phase 1-2 (1_analyze -> 2_plan): 规划角色探索代码并产出 .ccg/plan.md"]
    P1 --> S2["Step 1.5 Stage 2 确认: 逐角色确认 implementation / review / docs + 外部 Gemini 策略"]
    S2 --> D["ccg_runner.py decide 落盘 decisions.md 与 role_assignments"]
    D --> P3["Phase 3 (3_execute): 按互斥 scope 并行执行，Runner 强制校验 --role 与模型/强度"]
    P3 -->|exit 42 真实限额| FB["保留 role_assignments 不变，按 fallback_engine + fallback_prompt_file 自动接力"]
    FB --> P3
    P3 -->|exit 43 阻塞决策| HI["子任务原子标为 blocked -> 问用户 -> decide --decision-id -> --resume-session"]
    HI --> P3
    P3 --> P4["Phase 4 (4_review): 交叉审查 (结论归一化 + 原子更新/晋升 latest.md) + 真实测试"]
    P4 -->|request_changes 或有 Critical/Major| FIX["沿用已确认的 implementation 角色返工修复"]
    FIX --> P4
    P4 -->|approve 且测试全绿| P5["Phase 5 (5_done): evaluate_completion_gate 通过并自动置 status=completed"]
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

## 4. 角色分配契约（`ccg_roles.py`）与三端降级拓扑

### 4.1 角色分配与校验规则

`workflow_state.json`（`schema_version: 2`）维护 `role_policy`（`required` | `optional`）、`role_assignments` 与 `role_assignment_meta{revision, source, decided_at, previous}`：
- 基础角色为 `planning`、`implementation`、`review`、`docs`（可带 `.<suffix>` 拆分子角色）；`init` 清空分配并将旧分配移入 `previous`（仅供展示参考）。
- 引擎与强度校验：`codex-cli` 支持 `low..ultra`；`claude-cli` 支持 `low..max`；`swarm`、`gemini-api`、`host` 的 `effort` 必须为 `null`（`gemini-api` 还须满足当前工作流的 `external_gemini_policy` 授权）。
- 写角色（`implementation*`、`docs*`）必须声明非空相对路径或 glob `scope`，且任意两写角色之间不得存在路径/通配符交集（重叠返回 `exit 2` `overlapping_write_scope`）。
- 派发优先级：已记录角色分配（`model_source="user_decision"`）高于 CLI 参数（不一致返回 `exit 2` `role_assignment_conflict`；命令引擎不符返回 `exit 2` `role_engine_mismatch`）；`required` 下未分配返回 `exit 43` `ASK_ROLE_ASSIGNMENTS`（`started: false`）；模型名无效或强度不支持返回 `exit 1` `CHECK_MODEL_OR_EFFORT`（不降级）；真实限额 `exit 42` 自动降级但保留 `role_assignments` 不变。

### 4.2 三端默认执行拓扑与自动降级链

`ccg_runner.py route --harness <H>` 会结合当前角色分配、本机可用 CLI、冷却状态与 `external_gemini_policy`（新工作流默认 `"off"`，且 `CCG_ALLOW_EXTERNAL_GEMINI` 只能收紧不能放宽），输出确定性引擎与降级链：

| 职责角色 | `antigravity` 宿主 | `claude-code` 宿主（Claude 即宿主） | `codex` 宿主（Codex 即宿主） |
| :--- | :--- | :--- | :--- |
| **`architect_lead`（`planning`）** | `claude-cli` → `swarm-opus` (`claude-opus-5-5-high`) → `carbon` (`gemini-4-carbon-high`) | `host`（宿主自身直接担任 Tier 1 Lead，`next_fallback_model: null`） | `claude-cli`（经 `claude-exec`，就绪时） → `host`（Codex 自身规划） |
| **`backend_and_review`（`implementation` / `review`）** | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra`) → `swarm-neon` (`gemini-4-neon-high`) | `codex-cli` → `gemini-api`（已授权且配置 Key 时） → `host` | **实现**：`host`（Codex 自写代码）<br>**审查**：`claude-cli`（`claude-exec --sandbox read-only`） → `gemini-api`（已授权时） → `host` |
| **`frontend_and_context`（`implementation.*` / `docs`）** | `carbon` (`gemini-4-carbon-high`) → `helium` (`gemini-helium-high`) | `gemini-api`（授权 `all` 时生成草案并由宿主落盘验证） → `host` | `gemini-api`（授权 `all` 时生成草案并由宿主落盘验证） → `host` |

> 注：在 `claude-code` 与 `codex` 宿主下，Antigravity 专属 Swarm 配额字段输出为 `null`、`quota_checked=false`；若传入 `--swarm-models-json` 会被自动忽略并记录 `warnings`。

---

## 5. `claude-exec --add-dir`、沙箱包装器与提示词脱敏（`redact`）

1. **跨目录附加引用（`claude-exec --add-dir <dir>`，可重复）**：
   - 目录不存在或非目录时返回退出码 `2`。`--add-dir` **仅在 `--sandbox read-only` 或 `CCG_CLAUDE_SANDBOX=mapped` 模式下保证只读**；默认 `direct` 模式配合 `workspace-write` 时会标记 `refs_access: "read-write"` 并发出 `direct_add_dir_not_readonly` 告警。
   - 挂载列表按会话持久化至 `workflow_state.json`，`--resume-session` 自动复用；严禁与 `--sanitized-consult` 同传（退出码 `44`）。
2. **`direct` 模式 vs. `mapped` 沙箱包装器模式（`CCG_CLAUDE_SANDBOX`）**：
   - `direct`（默认 `off`）透传宿主机路径；`mapped` 将 `workdir` 映射至 `/workspace`、`--add-dir` 映射至 `/refs/<alias>` 并传递文件工具白名单（无 Shell/Bash 时由宿主运行测试，不触发 Tier 1 降级）。
3. **开源版提示词脱敏流水线（`redact`）与 `english prepare|commit`**：

```mermaid
flowchart LR
    S["本地中文原文 (.ccg/goal.md, decisions.md, resume_*.txt)"] --> P["english prepare: 稳定条目 ID + 冲突预留 + 单次脱敏"]
    P --> T["主控仅翻译缺失/过期条目为英文"]
    T --> C["english commit: 校验替身/无正文CJK/无敏感泄漏 -> 原子写 *.en.*"]
    C --> X["claude-exec (redact): 注入英文 Brief + 角色范围 + 剥离敏感环境变量"]
    X -->|role=planning 且传了 workspace-write| E2P["exit 2: redacted_planning_requires_read_only"]
    X -->|其他角色 replacements > 0 且 workspace-write| E45W["exit 45: redacted_workspace_write"]
    X -->|read-only 或 replacements == 0| CL["启动 claude-cli (read-only 附磁盘未脱敏提示)"]
    CL --> R["单次还原响应/stderr/报告中的非密钥替身 (CCGV_SECRET_* 永不还原)"]
```

   - 开源版 `redact` 仅保护提示词与自动注入内容（`redaction.workspace_files == "unprotected"`），映射库存于工作区外 `CCG_REDACTION_STATE_DIR`（`CCG_VAULT_FILE` 可覆盖）。

---

## 6. `.ccg/` 磁盘状态锁与目录结构

所有对 `workflow_state.json` 与待决队列的写入均通过持久锁文件 `.ccg/workflow_state.lock`（POSIX `fcntl.flock` / Windows `msvcrt.locking`）按“加锁 → 重读并核对 `workflow_id` → 仅修改自身字段 → 同目录临时文件 `fsync` + `os.replace` → 解锁”执行；模型运行与网络探测期间绝不持锁：

```text
<workdir>/.ccg/
├── workflow_state.json                 # schema_version=2 状态、harness、role_assignments、冷却期、子任务与会话 ID
├── workflow_state.lock                 # 跨进程互斥锁文件（持久保留，不删除）
├── plan.md                             # 权威架构设计、共享接口契约与严格互斥的文件归属表
├── goal.md / goal.en.md                # init 写入的用户目标原文，及 redact 模式下同步的英文译本
├── decisions.md / decisions.en.md      # 用户确认的决议、角色分配表与硬约束（及 redact 英文译本）
├── notes.md                            # 模型 <CCG_BTW> 输出与 decide --btw 非阻塞旁注（不作为指令自动注入）
├── preferences.md                      # 可选：用户明确要求跨流程保留的长期偏好（init 归档时保留不动）
├── runs/
│   └── <old-workflow-id>/              # init 新建流程时自动归档的上一轮 plan/goal/decisions/notes/reviews
├── decisions/
│   ├── pending/
│   │   └── <decision-id>.json          # 多待决问题队列（绑定 workflow_id、task_id、attempt）
│   ├── pending.json                    # 指向最早一条未决问题的兼容镜像（队列清空时自动移除）
│   ├── resolved_<id>.json              # 已解决问答归档
│   └── resume_<id>_prompt.txt / .en.txt # decide 生成的无损续跑提示词（redact 模式下配套 .en.txt）
├── tasks/
│   ├── <task-id>_prompt.txt            # 派发给子 CLI 的作用域提示词
│   ├── <task-id>.md                    # 子任务执行摘要报告（非 ASCII 任务名自动附加短哈希防碰撞）
│   ├── <task-id>_gemini_report.md      # gemini-exec 只读草案/分析输出
│   └── <task-id>_*_fallback_prompt.md  # exit 42 时自动生成的跨引擎接力提示词
└── reviews/
    ├── latest.md                       # Phase 4 权威审查报告（仅完整有效审查或 --promote-review 原子写入）
    ├── codex_review_<ts>-<attempt>.md  # Codex 唯一审查存档
    ├── gemini_review_<ts>-<attempt>.md # Gemini 唯一审查存档
    └── gemini_api_latest.md            # gemini-review 最新有效审查副本
```

---

## 7. 退出码契约（Exit Codes）

### 7.1 `ccg_runner.py` 退出码

| 退出码 | 含义 | JSON 关键字段与宿主标准动作 |
| :---: | :--- | :--- |
| `0` | 执行成功 | `ok: true`，检查 `checks` 与 `out_of_scope_changes` 并推进 `checkpoint`。 |
| `1` | 子进程或校验失败 | 统一返回 `child_exit_code`、`reason`、`checks`：`action: "CHECK_MODEL_OR_EFFORT"` 表示模型名或强度无效（**不降级、不进入冷却**）；`status: "incomplete"` 表示流未完成或空输出；`unknown_review_verdict` 表示审查缺少明确结论。 |
| `2` | CLI 参数或契约阻断 | `role_assignment_conflict` / `role_engine_mismatch` / `overlapping_write_scope` / `redacted_planning_requires_read_only` / `decision_id_required` / `confirm_recommended_required` / `completion_blocked`（`5_done` 门禁）/ `invalid_review_file`（`--promote-review`）。修正后重试。 |
| `42` | 外部 CLI 真实限流 / 额度耗尽 / 冷却中 | `quota_exhausted: true`、`fallback_engine`、`fallback_model`、`fallback_prompt_file`。用一行 `[BTW]` 告知用户后立即按 `fallback_engine` 切换接力（`role_assignments` 保持不变）。 |
| `43` | 角色未分配（`ASK_ROLE_ASSIGNMENTS`）或子 CLI 请求决策（`<CCG_DECISION>`） | `ASK_ROLE_ASSIGNMENTS`（`started: false`）：向用户确认角色并 `decide --roles-file`；`<CCG_DECISION>`：子任务原子标为 `blocked`，问用户 → `decide`（多条带 `--decision-id`）→ `--resume-session` 恢复。 |
| `44` | Claude CLI 隔离拦截或参数互斥 | 参数冲突返回 `action: "CORRECT_ARGUMENTS_AND_RETRY"`；策略隔离（`on` / `--isolate-claude` / 已有锁）交由 Gemini 或非 Claude 宿主处理。 |
| `45` | `redact` 脱敏、英文 Brief 校验或写模式防污染拦截 | **原样返回，不启动 `claude`，不生成 `exit 42` 降级包**。按 `action`（`USE_READ_ONLY_OR_DISABLE_REDACTION`、`UPDATE_ENGLISH_BRIEF_AND_RETRY`、`START_NEW_CLAUDE_SESSION`、`REVIEW_REDACTION_STATE`）处理。 |

### 7.2 `install/install.py` 安装器退出码

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 安装 / 升级（含自动备份受管文件的本地修改至 `<target>.edits-<timestamp>`）/ 卸载 / 校验 / 状态查询成功 |
| `1` | 文件系统或运行时错误（`InstallTransaction` 自动逆序回滚已改动文件，`rollback: "restored"`） |
| `2` | CLI 参数组合非法（例如 `--harness all` 同时指定单一 `--target`） |
| `3` | 目标目录已存在但无 `.ccg-install.json`，或升级遇到未受管冲突路径（需传入 `--force` 完整备份后替换） |
| `4` | `verify` 完整性校验失败（文件缺失、SHA-256 不匹配，或未找到任何已安装目标 `no_targets` / `not-installed`） |
