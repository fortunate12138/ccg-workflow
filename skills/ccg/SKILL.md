---
name: ccg
description: >-
  Invoke with /ccg (or $ccg / $ccg-workflow:ccg in Codex) to run the multi-agent
  C+C+G workflow across Antigravity, Claude Code, and Codex: deterministic lead
  architecture planning and quota failover, disjoint-file parallel execution,
  cross-model code review, human-in-the-loop plan confirmation (grill-me), and
  disk-backed checkpoint resume.
---

# `/ccg` Automated Multi-Agent Workflow (Antigravity / Claude Code / Codex)

You are running the `/ccg` workflow. Follow these steps automatically without stalling to ask unnecessary confirmation questions.

Runner script: [ccg_runner.py](./scripts/ccg_runner.py)  
Prompt & plan templates: [templates.md](./references/templates.md)  
Harness topology guides: [harness-antigravity.md](./references/harness-antigravity.md) | [harness-claude-code.md](./references/harness-claude-code.md) | [harness-codex.md](./references/harness-codex.md)

---

## Harness Detection & Runner Path (Read First)

1. **Determine Current Host Harness (`antigravity` | `claude-code` | `codex`)**:
   - **`claude-code`**: Running inside Claude Code (`CLAUDECODE=1`, `CLAUDE_CODE_ENTRYPOINT`, or `${CLAUDE_SKILL_DIR}` is set).
   - **`codex`**: Running inside OpenAI Codex CLI/App (`CODEX_THREAD_ID`, `CODEX_SANDBOX`, `CODEX_SANDBOX_NETWORK_DISABLED`, or `CODEX_CI` is set, or invoked via `$ccg` / `$ccg-workflow:ccg`).
   - **`antigravity`**: Running inside Antigravity (`ANTIGRAVITY_AGENT` or `ANTIGRAVITY_CONVERSATION_ID` is set, or native Antigravity tools `swarm` / `ask_question` / `invoke_subagent` are available; also the runner's default fallback).
   - Explicit override: `CCG_HARNESS` env var or `--harness <antigravity|claude-code|codex>` CLI flag always wins (`init` persists `harness` into `.ccg/workflow_state.json`).

2. **Resolve `RUNNER` Path (Universal Rule: `<directory of this SKILL.md>/scripts/ccg_runner.py`, `CCG_RUNNER` overrides)**:
   - **Antigravity (POSIX)**:
     ```bash
     RUNNER="${CCG_RUNNER:-$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/scripts/ccg_runner.py}"
     ```
     *(Windows PowerShell: `$RUNNER = if ($env:CCG_RUNNER) { $env:CCG_RUNNER } else { "$env:USERPROFILE\.gemini\config\plugins\ccg-workflow\skills\ccg\scripts\ccg_runner.py" }`)*
   - **Claude Code (Plugin or Personal Skill)**:
     ```bash
     RUNNER="${CCG_RUNNER:-${CLAUDE_SKILL_DIR}/scripts/ccg_runner.py}"
     ```
     *(Note: Claude Code only expands the exact `${CLAUDE_SKILL_DIR}` token without `:-` defaults. If you see an unexpanded literal `${CLAUDE_SKILL_DIR}`, resolve `RUNNER` from the directory containing this `SKILL.md` — personal skill install default is `$HOME/.claude/skills/ccg/scripts/ccg_runner.py`.)*
   - **Codex (Plugin or Personal Skill)**:
     ```bash
     # Prefer <directory of this loaded SKILL.md>/scripts/ccg_runner.py; personal skill default:
     RUNNER="${CCG_RUNNER:-$HOME/.agents/skills/ccg/scripts/ccg_runner.py}"
     ```

3. **Dispatch by Host Harness**:
   - Always pass `--harness <antigravity|claude-code|codex>` to `init` and `route` (and optionally `doctor`, `config`, `resume`, `claude-exec`, `codex-exec`, `codex-review`, `gemini-exec`, `gemini-review`).
   - **If host is `claude-code`**: Read [references/harness-claude-code.md](./references/harness-claude-code.md) now and follow its **host-as-Lead** execution topology. **Skip Antigravity-only tool calls** (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`), while enforcing the shared `.ccg/plan.md` contract, Phase 2 `grill-me` gate (ask in chat / `AskUserQuestion` + `ccg_runner.py decide`), `exit 42`/`43`/`44`/`45` handling, and Chinese output policy below.
   - **If host is `codex`**: Read [references/harness-codex.md](./references/harness-codex.md) now and follow its **Codex-host** execution topology. **Skip Antigravity-only tool calls** (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`), while enforcing the shared `.ccg/plan.md` contract, Phase 2 `grill-me` gate (ask in chat + `ccg_runner.py decide`), `exit 42`/`43`/`44`/`45` handling, and Chinese output policy below.
   - **If host is `antigravity`**: Continue directly with the Antigravity workflow sections below (quick summary in [references/harness-antigravity.md](./references/harness-antigravity.md)).

---

## Roles & 3-Tier Automatic Downgrade Matrix (Antigravity Host)

*(All default model IDs below can be overridden via environment variables: `CCG_CLAUDE_CLI_MODEL`, `CCG_OPUS_MODEL`, `CCG_CARBON_MODEL`, `CCG_NEON_MODEL`, `CCG_HELIUM_MODEL`, `CCG_CODEX_DEFAULT_MODEL`, `CCG_GEMINI_API_MODEL`, `CCG_GEMINI_API_REVIEW_MODEL`.)*

| Role | Tier 1 (Primary) | Tier 2 (First Fallback) | Tier 3 (Final Fallback) | Trigger |
| :--- | :--- | :--- | :--- | :--- |
| **Lead Architect (`C`)** | **Local Claude Code CLI** (`claude-cli` via `ccg_runner.py claude-exec`) | **Antigravity Claude Opus 5.5** (`claude-opus-5-5-high` via Swarm) | **Gemini 4 Carbon** (`gemini-4-carbon-high`) | Tier 1→2 on `claude-exec` exit `42` / cooldown / not logged in; Tier 2→3 on Opus `quota_remaining == "0%"` (no credits) or `[quota]` error |
| **Backend & Cross-Review (`C`)** | **Codex CLI** (`gpt-6.2-sol` / `gpt-6.2-astra`) | **Gemini 4 Neon** (`gemini-4-neon-high` Swarm worker) | — | `ccg_runner.py` exit code `42` (`quota_exhausted: true`) or cooldown/unavailable |
| **Frontend & Context (`G`)** | `gemini-4-carbon-high` / `self` / `research` / `browser` | `gemini-helium-high` | — | Disjoint UI files, multimodal/visual checks |
| **Web / API Offload (`gemini-web` → `gemini-api` CLI)** | **`gemini-web`** (`run-task` Task 模式优先 / `run-research`) | **`gemini-api` CLI** (`ccg_runner.py gemini-exec` / `gemini-review`，官方 `GEMINI_API_KEY` 自动兜底) | **`gemini-browser`** (`ask_gemini_web`) → **Local `claude-cli`** (`claude-exec --sandbox read-only`) → Built-in Opus 5.5 (only on `exit 42` or `route` Tier 2) → Carbon / `ext-worker` | Optional offloading for task briefs (出任务书), Deep Research, long-context analysis, frontend/complex code drafts, multimodal inspection, and cross-review (no disk edits; main/Codex/Claude applies & tests) |

---

## CRITICAL: Zero Coordinator Research & Immediate Plan-Mode Handoff

When `architect_lead.engine` is `"claude-cli"` (Tier 1) OR `"swarm-opus"` (`claude-opus-5-5-high`, Tier 2), and your current main session is NOT already running on **Claude Opus 5.5** (for example, your chat is on `Orchestrator (Carbon)` or `Gemini 4 Carbon`):

1. **FORBIDDEN ON COORDINATOR**: Do **NOT** read project source code, do **NOT** run tests or builds (`pytest`, `npm test`, etc.), and do **NOT** analyze the codebase or choose optimization directions yourself. Doing research in Plan Mode burns Carbon quota and prevents Claude from doing the architectural work.
2. **MAX 2 PREFLIGHT STEPS IN PLAN MODE**:
   - Only run `swarm{action:"models", all:true}` + `ccg_runner.py status` / `route` (plus at most **1** quick `ls` or root `README.md` read ONLY if needed to resolve a pointer workspace directory to the real repository root).
   - If Plan Mode is active (you have the `exit_plan_mode` tool), **call `exit_plan_mode` IMMEDIATELY** with a short 3-step execution plan:
     - **If Tier 1 (`claude-cli`)**:
       1. Run `ccg_runner.py init --harness antigravity --lead-model claude-cli` (or `resume`).
       2. Dispatch Phase 1–2 discovery & `.ccg/plan.md` authoring to local Claude Code CLI via `ccg_runner.py claude-exec` (auto-fallback to Tier 2 `claude-opus-5-5-high` or Tier 3 `gemini-4-carbon-high` on exit code `42`).
       3. Execute parallel backend (`codex-exec` → `neon`) + frontend (`Gemini`) tasks and Phase 4 dual review.
     - **If Tier 2 (`swarm-opus` / `claude-opus-5-5-high`)**:
       1. Run `ccg_runner.py init --harness antigravity --lead-model claude-opus-5-5-high` (or `resume`).
       2. Call `swarm{action:"title", ...}`, `swarm{action:"add", name:"architect", model:"claude-opus-5-5-high", workspace:"inherit", brief:"..."}`, and `swarm{action:"add", name:"monitor", ...}`.
       3. Print `open_board` on its own line.
3. **Delegate 100% of Discovery & Planning to Lead Architect**: Pass the user's goal verbatim to `claude-exec` (Tier 1) or the `architect` Swarm worker (Tier 2) so Claude performs codebase exploration, direction selection, `.ccg/plan.md` authoring, backend dispatch coordination, and Phase 4 review.

---

## Step 0: Live Quota Check & Deterministic 3-Tier Routing

1. Call `swarm{action:"models", all:true}` to inspect live Antigravity `quotas`.
2. Check existing state and compute the deterministic 3-tier routing decision:
   ```bash
   python3 "$RUNNER" status --workdir "<workdir>"
   python3 "$RUNNER" route --harness antigravity --workdir "<workdir>" --swarm-models-json '<swarm_models_output>'
   ```
3. **Initialize or Resume**:
   - If `status` reports `"status": "waiting_user"`: do **NOT** run `init` — read `<workdir>/.ccg/decisions/pending.json`, ask the user via `ask_question`, run `ccg_runner.py decide`, and resume the paused CLI session via `--resume-session` (see Step 1.5).
   - If `status` reports `"status": "in_progress"`: run
     ```bash
     python3 "$RUNNER" resume --harness antigravity --workdir "<workdir>" --new-lead-model "<architect_lead.selected>" --reason "ccg_resume_or_quota_switch"
     ```
     Read `.ccg/plan.md` and jump straight to `current_phase` without redoing completed subtasks.
   - Otherwise: run
     ```bash
     python3 "$RUNNER" init --harness antigravity --workdir "<workdir>" --lead-model "<architect_lead.selected>" --goal "<concise user goal>"
     ```
4. If `architect_lead.downgraded` or `backend_and_review.downgraded` is `true`, briefly inform the user which tier/downgrade is active (`Claude CLI -> Opus 5.5 -> Carbon` and/or `Codex -> Neon`) and continue immediately.

---

## Step 1: Orchestration & 3-Tier `Claude CLI -> Opus -> Carbon` Automatic Failover

Choose the execution topology based on `architect_lead.engine` (`tier`):

### Tier 1: `architect_lead.engine == "claude-cli"` (Local Claude Code CLI — Highest Priority)
- Never invoke `~/.local/bin/claude` directly; always use `ccg_runner.py claude-exec` so sessions, reports, cooldowns, and exit-42 fallbacks are tracked automatically.
- Save the Phase 1–2 architect prompt (see [templates.md](./references/templates.md)) to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and run:
  ```bash
  python3 "$RUNNER" claude-exec \
    --workdir "<workdir>" \
    --task-id "arch-plan" \
    --sandbox workspace-write \
    --effort high \
    --prompt-file "<workdir>/.ccg/tasks/arch-plan_prompt.txt"
  ```
  - Use `--resume-session <session_id>` for follow-up turns (e.g., Phase 4 lead audit/verification or complex architectural fixes).
  - Use `--sandbox read-only` for pure read-only audits/reviews (`plan` permission mode; in optional mapped sandbox wrapper mode this mounts `/workspace` read-only with `Read,Glob,Grep`, whereas default `--sandbox workspace-write` mounts `/workspace` read-write with `Read,Glob,Grep,Edit,Write`).
  - **Cross-directory audits (`--add-dir <dir>`) & Optional Sandbox Wrapper (`CCG_CLAUDE_SANDBOX=off|mapped`)**:
    - Whenever Claude needs to read or audit directories outside `<workdir>` (e.g., an external source plugin or sibling repository), pass repeatable `--add-dir <dir>` to `ccg_runner.py claude-exec`. Added directories are persisted per session/subtask and automatically reused on `--resume-session` (`--add-dir` is forbidden together with `--sanitized-consult` and exits **`44`**).
    - **Read-only guarantee difference (`direct` vs. `mapped`)**: `--add-dir` is guaranteed **read-only** only when running with `--sandbox read-only` OR `CCG_CLAUDE_SANDBOX=mapped` (where each `--add-dir` mounts read-only at `/refs/<alias>`). In the default `direct` mode (`CCG_CLAUDE_SANDBOX=off`) combined with `--sandbox workspace-write` (default `bypassPermissions`), standard `claude` also has write access to `--add-dir` paths (Runner marks `refs_access: "read-write"` and emits a `direct_add_dir_not_readonly` warning in JSON output) — therefore, **use `--sandbox read-only` or enable `CCG_CLAUDE_SANDBOX=mapped`** whenever auditing external directories that must remain read-only.
    - When users opt into a custom container/bwrap sandbox wrapper (`CCG_CLAUDE_SANDBOX=mapped`), `<workdir>` maps to `/workspace` (`CCG_CLAUDE_SANDBOX_WORKSPACE`) and each `--add-dir` mounts read-only at `/refs/<alias>` (`CCG_CLAUDE_SANDBOX_REFS_ROOT`) with file tools (`Read,Glob,Grep` / `+Edit,Write`) and no Shell/Bash — **NEVER** downgrade Tier 1 `claude-cli` to Tier 2 `Opus` merely because Shell/Bash is absent in a mapped sandbox wrapper; Tier 1 performs full file reading, auditing, `.ccg/plan.md` authoring, and file edits directly via file tools while Antigravity / Codex runs shell builds & tests.
  - **Wait for completion (no artificial time-slicing or short timeouts)**: `claude-exec` / `codex-exec` / `codex-review` default to `--timeout 3600` (1 hour; pass `--timeout 0` for unlimited) and `claude-exec` streams live `[claude-exec +MM:SS]` tool/text progress to stderr/task logs. **NEVER pass a shorter `--timeout` override (e.g. `--timeout 240` or `600`)** unless the user explicitly asks for one. Let the background task run to completion and wait for its reactive completion notification instead of splitting a cohesive task into artificial 5–6 minute slices (check `task.log` for live `[claude-exec +MM:SS]` lines before assuming a stall).
- **Automatic Tier 1 → Tier 2/3 Failover (`exit_code == 42`)**:
  - Whenever `ccg_runner.py claude-exec` exits with **`42`** (`"quota_exhausted": true`):
    - Do **NOT** stop or ask the user! Read `fallback_tier`, `fallback_engine`, `fallback_model`, and `fallback_prompt_file` from the JSON output:
    - If `fallback_tier == 2` (`fallback_model == "claude-opus-5-5-high"` / `fallback_engine == "swarm-opus"`): immediately spawn the Tier 2 Swarm `architect` worker pinned to `claude-opus-5-5-high` (plus `monitor` + `open_board`) and instruct it to read `<fallback_prompt_file>` and continue seamlessly.
    - If `fallback_tier == 3` (`fallback_model == "gemini-4-carbon-high"` / `fallback_engine == "carbon"`): immediately continue on Tier 3 `gemini-4-carbon-high` (directly if already on Carbon, or via Swarm) using `<fallback_prompt_file>`.
  - To test if Claude Code CLI quota has recovered later, pass `--retry-claude` to `route` or `claude-exec`.

### Tier 2: `architect_lead.engine == "swarm-opus"` (`claude-opus-5-5-high`, Antigravity Built-in Claude Quota)
- When `claude-cli` is unavailable/in cooldown and Antigravity Opus has quota (`!= "0%"` or credits):
  - If your current chat is NOT Opus (recommended: main chat stays on `Orchestrator (Carbon)` or `Gemini 4 Carbon`):
    - `swarm{action:"title", title:"CCG: <short goal>"}`
    - `swarm{action:"add", name:"architect", model:"claude-opus-5-5-high", workspace:"inherit", brief:"..."}` (instruct `architect` to load `$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/SKILL.md`, execute Phase 1–2 planning in `.ccg/plan.md` with strictly disjoint file ownership, drive Codex or request `@coordinator` to spawn `neon` on exit code `42`, and coordinate completion).
    - Optionally `swarm{action:"add", name:"frontend", model:"gemini-4-carbon-high", workspace:"inherit", brief:"..."}` once `.ccg/plan.md` file boundaries are settled.
    - **Always** add the monitor in the same turn that creates the Swarm:
      `swarm{action:"add", name:"monitor", brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}`
    - End that turn by outputting `open_board` on its own line.
- **Automatic Tier 2 → Tier 3 Mid-Workflow Switch (`Opus -> Carbon`)**:
  - If the `architect` Swarm worker fails on quota or receives a `[quota]` warning (wait if `working` until `waiting`):
    1. Immediately call `swarm{action:"model", name:"architect", model:"gemini-4-carbon-high"}` (keeps full conversation history — never `kill` and re-`add`!).
    2. Run `python3 "$RUNNER" resume --workdir "<workdir>" --new-lead-model gemini-4-carbon-high --reason opus_quota_exhausted`.
    3. Tell the user concisely that Antigravity Opus hit quota and switched automatically to `Gemini 4 Carbon (High)`.
  - If you are the Coordinator on Opus inside a Swarm and receive `[quota]`, call `swarm{action:"model", model:"gemini-4-carbon-high"}`.

### Tier 3: `architect_lead.engine == "carbon"` (`gemini-4-carbon-high`, Final Fallback)
- Used when BOTH local `claude-cli` AND Antigravity `claude-opus-5-5-high` are exhausted/unavailable.
- Execute Phase 1 (`1_analyze`) and Phase 2 (`2_plan`) directly in this conversation (writing `.ccg/plan.md` with strictly disjoint files and updating `ccg_runner.py checkpoint --phase 3_execute`), and use `invoke_subagent` (`self`) for Gemini frontend work — unless Codex falls back to Neon (Step 2), in which case spin up a Swarm worker on `gemini-4-neon-high`.

---

## Step 1.5: Mandatory `grill-me` Plan Gate, Unified Escalation (`exit 43`) & `[BTW]` Protocol

All three engines (**Antigravity / Swarm**, **Claude Code CLI**, and **Codex CLI**) follow the same tiered human-in-the-loop contract:

1. **Mandatory Phase 2 `grill-me` Plan Confirmation Gate (Every Workflow)**:
   - Immediately after `.ccg/plan.md` is written (whether by Tier 1 `claude-cli`, Tier 2 `Opus`, Tier 3 `Carbon`, or a Claude Code / Codex host), **DO NOT** jump straight into Phase 3 (`3_execute`).
   - Run a concise `grill-me`-style alignment interview via `ask_question` (or the host's chat question mechanism in Claude Code / Codex) covering the key architecture/design choices, file boundaries, trade-offs, acceptance criteria, **AND two mandatory allocation questions every workflow**:
     1. **Execution-layer code ownership**: asking the user who should write the code for this task (e.g., `(Recommended) 按方案默认分工（后端 → Codex，前端 → Gemini）`, `全部交给 Codex CLI 编写`, `全部交给 Claude 编写`, `全部交给 Gemini 编写`, `由 gemini-web MCP 生成完整代码草案 → 主控/Codex/Claude 落盘并跑测试`, or custom per-module allocation via `Other`).
     2. **`gemini-web-bridge` MCP + `gemini-api` CLI offloading scope**: asking the user which cognitive/drafting tasks should be delegated to `gemini-web` (with automatic fallback to official **`gemini-api` CLI** via `ccg_runner.py gemini-exec` / `gemini-review` → `gemini-browser`) for this run (e.g., `(Recommended) 启用 gemini-web MCP（失败自动兜底官方 gemini-api CLI）承担【出任务书/长上下文分析/Deep Research/前端或复杂逻辑草案/交叉 Review】，主控/Codex/Claude 负责落盘改文件与跑测试`, `仅用于 Deep Research 调研与 Phase 4 交叉 Review`, `本次不启用外部 Gemini 分流（全走本地 CLI / 内置模型）`, or custom split via `Other`).
   - Record the user's confirmed answers and chosen allocations into `<workdir>/.ccg/decisions.md` before starting Phase 3 (and strictly follow the user's choices in Phase 3 & Phase 4):
     ```bash
     python3 "$RUNNER" decide --workdir "<workdir>" --source "phase2-grill-me" --answer-json '<json>'
     ```
   - `ccg_runner.py` automatically injects `.ccg/decisions.md` into all subsequent fresh `claude-exec` and `codex-exec` prompts.

2. **Tiered Runtime Escalation (Blocking vs. `[BTW]`)**:
   - **Blocking → Pause & Ask (`ask_question` / `exit_code == 43`)**: Triggered on requirement ambiguity, architecture/library choices, destructive changes (deleting files, breaking API/schema contracts, data migrations), or blocking errors with multiple fix paths.
     - **Antigravity / Swarm workers**: Stop guessing; post `@coordinator [DECISION]` with options + recommendation. Coordinator calls `ask_question`, runs `ccg_runner.py decide`, and replies to `@worker` on the board.
     - **Claude CLI / Codex CLI**: Emit `<CCG_DECISION>{"summary":"...","questions":[...]}</CCG_DECISION>`. `ccg_runner.py` saves `<workdir>/.ccg/decisions/pending.json`, sets `status="waiting_user"`, and exits with **`43`** (`"needs_user_decision": true`).
     - **Lossless Resume on `exit_code == 43`**:
       1. Read `decision` from the JSON output (or `pending.json`) and ask the user (`ask_question` in Antigravity, `AskUserQuestion`/chat in Claude Code, chat in Codex).
       2. Record the decision and generate the resume prompt:
          ```bash
          python3 "$RUNNER" decide --workdir "<workdir>" --answer-json '<user_answers_json>'
          ```
       3. Resume the exact CLI session losslessly using the returned `resume_prompt_file` + `session_id` / `thread_id`:
          - Claude CLI: `ccg_runner.py claude-exec --workdir "<workdir>" --task-id "<task_id>" --resume-session "<session_id>" --prompt-file "<resume_prompt_file>"`
          - Codex CLI: `ccg_runner.py codex-exec --workdir "<workdir>" --task-id "<task_id>" --resume-session "<thread_id>" --prompt-file "<resume_prompt_file>"`
   - **Non-blocking → Lightweight `[BTW]` Side Report**: Triggered on minor warnings, automatic quota downgrades, or reversible small assumptions.
     - Relay a brief `[BTW]` line to the user without stalling execution (`<CCG_BTW>...</CCG_BTW>` from CLI output is automatically appended to `.ccg/decisions.md` and returned in `btw_notes`).
   - **Mid-run User Interjection (`[BTW]` Constraint Sync)**: Whenever the user interjects mid-workflow with a new constraint or preference, immediately persist it:
     ```bash
     python3 "$RUNNER" decide --workdir "<workdir>" --btw --note "<user constraint>"
     ```
     and broadcast `@worker [BTW 约束更新]` to any active Swarm workers (subsequent fresh CLI runs inherit `.ccg/decisions.md` automatically).

3. **Language Policy (English Prompting OK → Chinese User Deliverables Mandatory)**:
   - Prompts and technical instructions sent to `claude-exec` (and `codex-exec`) may be written in **English**.
   - **ALL user-facing outputs** — including `.ccg/plan.md`, `ask_question` (`grill-me`) questions & options, `[BTW]` status notes, `<CCG_DECISION>` / `<CCG_BTW>` content, review summaries, and final deliverables presented to the user — **MUST be in Simplified Chinese (简体中文)** (code identifiers, file paths, and commands stay verbatim).

4. **Optional Claude Code CLI Isolation & Prompt-Only Redaction Guard (`CCG_CLAUDE_ISOLATION_GUARD=off|on|redact`, OFF by default, `exit_code == 44` / `45`)**:
   - **Default (`off`) & CLI Policy Override (`--claude-policy off|on|redact|isolate`)**:
     - Disabled by default (`CCG_CLAUDE_ISOLATION_GUARD=off`). When `off`, `ccg_runner.py` does not scan goal/prompt keywords or require English briefs, unless `--isolate-claude` / `--claude-policy` is explicitly passed to `route`, `init`, or `claude-exec` (or `claude_cli_isolated` is already locked in `workflow_state.json`).
     - `--isolate-claude` is equivalent to `--claude-policy isolate` and always takes priority; combining `--isolate-claude` with `--claude-policy off|redact` exits **`44`** (`reason="conflicting_claude_policy"`, `action="CORRECT_ARGUMENTS_AND_RETRY"`). An existing `claude_cli_isolated` lock is NOT cleared automatically by env alone — pass `--claude-policy redact` explicitly to clear `claude_cli_isolated` and `cn_policy_triggers`.
   - **Isolation Mode (`CCG_CLAUDE_ISOLATION_GUARD=on` or `--isolate-claude` / `--claude-policy isolate`, `exit_code == 44`)**:
     - Prevents non-loopback IPv4 addresses, `ssh`/`sftp`/`scp`/`rsync` remote targets, `.cn` domains, and domestic cloud/infrastructure identifiers (plus any custom regexes from `CCG_ISOLATION_PATTERNS_FILE`) from being passed to `claude-exec`.
     - `ccg_runner.py route --goal "<goal>"` automatically routes Lead away from `claude-cli`, and `claude-exec` blocks with **`exit_code == 44`** before launching `claude`. If a remote server's region/sensitivity is uncertain while `on` is enabled, confirm with the user first.
     - When isolated, handle infrastructure/IP/SSH operations directly on Gemini (or the non-Claude host); for pure de-identified architectural questions, strip all IP/host/infrastructure tokens and invoke `claude-exec --sanitized-consult --sandbox read-only --workdir /tmp` (still scanned when `CCG_CLAUDE_ISOLATION_GUARD=on`; `--sanitized-consult` cannot be combined with `--add-dir` and always exits `44`). Codex CLI and `gemini-exec` / `gemini-review` are unaffected.
   - **Prompt-Only Redaction Mode (`CCG_CLAUDE_ISOLATION_GUARD=redact` or `--claude-policy redact`, `exit_code == 45`)**:
     - **Honest Open-Source Boundary**: Open-source `redact` has no container filesystem mirror — it redacts **prompts and auto-injected briefs only** and reports `redaction={"scope":"prompt","workspace_files":"unprotected","replacements":N,"counts":{...},"unresolved":[...],"standin_ranges":[...],"generation":G,"quoted_cjk_literals":[...]}`. Workspace files on disk keep their original values.
     - **Stand-in Ranges & Vault Isolation**: Public IPv4 maps to **IANA RFC 5737** documentation pools (`198.51.100.101-254`, `203.0.113.101-254`, `192.0.2.101-254`), private IPv4 maps into synthetic private `10.254.0.0/16` (preserving the last octet per `/24`), IPv6 maps to **IANA RFC 3849** `2001:db8:cc00::/112` / ULA `fdcc:cc00::/112` / link-local `fe80::cc00:0/112`, CIDR networks map to `CCGV_NET_NNN`, remote/registered domains map to `ccgv-hNNN.example.net`, secrets map to `CCGV_SECRET_NNN` (SHA-256 only, never restored), and personal info maps to `CCGV_{EMAIL,ID,PHONE,HOME,USER}_NNN`. **Never describe stand-in IPs as any country's IPs.** Mapping vaults live outside `<workdir>` in `CCG_REDACTION_STATE_DIR` (POSIX default `${XDG_STATE_HOME:-~/.local/state}/ccg-workflow/redaction/<workdir-hash>.json` with `0700`/`0600`; Windows `%LOCALAPPDATA%\ccg-workflow\redaction`, POSIX permissions not guaranteed; `CCG_VAULT_FILE` overrides).
     - **Write-Mode Anti-Pollution Guard & Read-Only Notice**:
       - If `replacements > 0` under `--sandbox workspace-write`, `claude-exec` hard-stops **before launching `claude`** with **`exit_code == 45`** (`reason="redacted_workspace_write"`, `action="USE_READ_ONLY_OR_DISABLE_REDACTION"`) so stand-ins are never written into real source files. Write mode is allowed only when `replacements == 0`.
       - Under `--sandbox read-only`, execution is allowed even with replacements and appends an explicit note that workspace files on disk are NOT redacted and keep original values.
       - If vault alias collision increments `generation` before resuming an older Claude session, `claude-exec` exits **`45`** (`reason="vault_generation_changed"`, `action="START_NEW_CLAUDE_SESSION"`). **`exit 45` is returned as-is and NEVER triggers `exit 42` model fallback.**
     - **English-Only Brief Sync (`ccg_runner.py english prepare|commit`)**:
       - Before running `claude-exec` in `redact` mode (and after every `decide` / `--btw` update or `exit 43` resume prompt generation), synchronize English briefs so Claude receives English-only prompts (without attaching original Chinese) while `.ccg/decisions.md` keeps original text for the user and Codex and Claude still replies in **Simplified Chinese (简体中文)**:
         ```bash
         python3 "$RUNNER" english prepare --workdir "<workdir>" [--task-id "<id>"] [--add-dir "<dir>"] --json
         # Translate ONLY the missing/stale entries returned in `entries`, keeping all stand-ins identical:
         python3 "$RUNNER" english commit --workdir "<workdir>" --input-json '<entries_json>' --json
         ```
       - `english commit` verifies zero CJK outside backticks/code fences (reported in `quoted_cjk_literals`), exact `expected_standins` kind & count parity, zero newly invented domains, and zero unredacted sensitive data, then atomically writes `.ccg/goal.en.md`, `.ccg/decisions.en.md`, and `resume_<id>_prompt.en.txt`. If any required English brief is missing, stale, or fails validation during `claude-exec`, Runner exits **`45`** (`action="UPDATE_ENGLISH_BRIEF_AND_RETRY"`) without launching `claude` or falling back to Chinese.
     - **Mandatory Translation & Neutral Generalization Rules (for `redact` / English Prompting)**:
       1. Faithfully translate all requirements, constraints, steps, and tone without adding or omitting anything; place any coordinator inferences separately under `Coordinator context`.
       2. State vendor names and region names truthfully by default. Only when the user asks to withhold them, replace with neutral categories and mark `vendor withheld` or `region withheld`.
       3. **NEVER substitute another vendor or another country (including US counterpart products).**
       4. When proprietary SDKs, signatures, payloads, APIs, or error codes are required, provide the real names and exact contracts — never replace them with incompatible implementations (e.g., `boto3`).
       5. When compliance, filing (备案), network reachability, mirror registries, or latency affect the design, state them truthfully; if the user prefers not to disclose them, state clearly: `该信息已隐去，结论可能受影响` (and note in the English prompt that the detail is withheld and conclusions may be affected).
       6. Always describe stand-in IPs as **IANA RFC 5737 / RFC 3849 documentation-reserved ranges and synthetic private subnets**, never as any country's IPs.

---

## Step 2: Backend & Cross-Review with `Codex -> Neon` Automatic Failover

> **Optional Codex Personal-Account Guard (OFF by default)**: By default (`CCG_CODEX_ACCOUNT_GUARD=off`), `ccg_runner.py` imposes no account plan restriction (and masks any reported email unless `CCG_SHOW_EMAIL=1`). Set `CCG_CODEX_ACCOUNT_GUARD=personal` to verify `${CODEX_HOME:-~/.codex}/auth.json` is authenticated to a personal workspace (`plus`/`pro`/`free`) with no `business`/`team`/`enterprise`/`edu` token residue, and optionally enforce an email allowlist via `CCG_CODEX_ALLOWED_EMAILS` or `CCG_CODEX_POLICY_FILE` (default `${CODEX_HOME:-~/.codex}/ccg_personal_policy.json`). When enabled, any non-personal workspace or mismatch automatically blocks Codex CLI and downgrades to the fallback engine (`swarm-neon` in Antigravity, or `gemini-api` / `host` in Claude Code).

1. **Primary Engine (`codex-cli`)**:
   - Backend coding: save scoped prompt (see [templates.md](./references/templates.md)) and run:
     ```bash
     python3 "$RUNNER" codex-exec \
       --workdir "<workdir>" \
       --task-id "<task-id>" \
       --sandbox workspace-write \
       --model gpt-6.2-sol \
       --effort xhigh \
       --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
     ```
     (Default model can also be set via `CCG_CODEX_DEFAULT_MODEL` or `~/.codex/config.toml`; use `-m gpt-6.2-astra --effort high` for hard architectural/algorithmic problems; use `--resume-session <thread_id>` for follow-ups.)
   - Cross-model review (Phase 4):
     ```bash
     python3 "$RUNNER" codex-review --workdir "<workdir>" --mode uncommitted --effort ultra
     ```
2. **Automatic `Codex -> Neon` Fallback (`exit_code == 42` or `backend_and_review.engine == "swarm-neon"`)**:
   - Whenever `ccg_runner.py codex-exec` or `codex-review` exits with **`42`** (`"quota_exhausted": true`) — or `route` already selected `"swarm-neon"`:
     - Do **NOT** stop or ask the user! Read `fallback_engine`, `fallback_model`, and `fallback_prompt_file` from the JSON output.
     - In Antigravity (`fallback_engine == "swarm-neon"`), dispatch a Swarm worker pinned to **`model: "gemini-4-neon-high"`** (or your `CCG_NEON_MODEL` override; if no Swarm exists yet, create it in one turn with `swarm{action:"title", ...}`, the Neon worker, AND `monitor`, then output `open_board` on its own line):
       - For coding (`backend-neon`): `workspace:"inherit"` (on disjoint files in `.ccg/plan.md`), instruct it to read `<fallback_prompt_file>`, implement & test the backend task, save its summary to `<expected_report_path>`, and post completion to `@coordinator`.
       - For cross-review (`reviewer-neon`): `workspace:"inherit"`, instruct it to read `<fallback_prompt_file>` (`read-only` audit, no source edits), inspect `git diff` / files, write findings to `<workdir>/.ccg/reviews/latest.md`, and report Critical/Major/Minor + Verdict to `@coordinator`.
     - After the Neon worker completes, record the checkpoint:
       ```bash
       python3 "$RUNNER" checkpoint --workdir "<workdir>" --subtask "<task-id>:done:neon:<1-line summary>"
       ```
   - To test if Codex quota has recovered later, pass `--retry-codex` to `route`, `codex-exec`, or `codex-review`.

---

## Step 2.5: `gemini-web-bridge` MCP Offloading with `gemini-api` CLI Auto-Fallback (When Approved in `grill-me` or Pre-Phase-2)

When the user selects external Gemini offloading (or explicitly asks to offload task briefs / research upfront):
1. **Primary (`gemini-web` — Headless `Luckycat133/gemini-web-mcp`, Default: Task Mode `run-task`)**:
   - **Task Brief Drafting (出任务书) & Long-Context Analysis**: Call `gemini-web-bridge_gemini-web` → **`run-task`** (`model: "neon"` or `"carbon"`, `thinking_level: "high"`, `wait_seconds: 120` — keep `<=120s` under Antigravity's 180s MCP timeout; if still running, poll `get-operation(wait_seconds=120)` with the returned `operation_id` without resubmitting) to draft `.ccg/plan.md` task briefs, interface contracts, or analyze large specs/docs.
   - **Deep Research**: Call `gemini-web-bridge_gemini-web` → **`run-research`** (poll `get-operation` if an `operation_id` is returned; never resubmit duplicates).
   - **Frontend / Complex Logic Code Drafts**: Call **`run-task`** (`model: "neon"` or `"carbon"`, `thinking_level: "high"`) with the exact interface contract & owned file boundaries to generate complete code drafts (use `ask-gemini` only when passing local image/file multimodal `inputs`); **Antigravity / Codex CLI / Claude CLI** then reviews, applies edits to disk, and runs real builds/tests.
   - **Cross-Review**: Call **`run-task`** with the `git diff` + `.ccg/plan.md` contract to produce an independent Critical / Major / Minor audit.
2. **Tier 2 Automatic Fallback (`gemini-api` CLI — Official `GEMINI_API_KEY`, Zero Cookie/MCP-Timeout Issues)**:
   - Whenever `gemini-web` returns `AUTH_REQUIRED` / `NO_COOKIE` / `INVALID_COOKIE`, hits quota/filter limits, or times out — **immediately fall back to official `gemini-api` CLI via `ccg_runner.py`** (automatically reads `CCG_GEMINI_API_ENV_FILE`, default `~/.config/gemini-api/env`) and report a brief `[BTW]` note:
     - **Task Briefs / Long-Context / Code Drafts / Multimodal (`-i`)**:
       ```bash
       python3 "$RUNNER" gemini-exec \
         --workdir "<workdir>" \
         --task-id "<task-id>" \
         --model gemini-4-neon \
         --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
       ```
       (Pass `-i <file>` for PDFs/screenshots; `--model gemini-4-carbon` for hard architecture; `--model gemini-3.5-flash-lite` for ultra-fast summaries; `--resume-interaction <id>` for follow-ups. For Deep Research fallback, run `gemini-api agent run "<query>" --agent deep-research-preview-04-2026 --background`.)
     - **Independent Cross-Review**:
       ```bash
       python3 "$RUNNER" gemini-review --workdir "<workdir>" --mode uncommitted --model gemini-4-neon
       ```
       (Writes to `.ccg/reviews/gemini_api_latest.md`; add `--as-primary` when replacing `.ccg/reviews/latest.md`.)
   - **Unaffected by Claude infrastructure isolation (`exit 44`)**: Safe to use for architecture drafts, log analysis, and multimodal UI checks without consuming Antigravity built-in quotas.
3. **Tier 3 Fallback (`gemini-browser` → Active Lead Tier: Local `claude-cli` First when available → Built-in Host / `ext-worker`)**:
   - If both `gemini-web` and `gemini-api` CLI are unavailable, try `gemini-web-bridge_gemini-browser` → `ask_gemini_web`. If still unavailable, **first inspect the active route (`route` / `workflow_state.json`)**:
     - If `claude_cli_isolated` is `true` (e.g., via `route --isolate-claude`, `init --isolate-claude`, or `CCG_CLAUDE_ISOLATION_GUARD=on`), **skip all Claude engines** (both local `claude-cli` and built-in Opus 5.5) and hand off directly to a permitted non-Claude engine (**Carbon** or `ext-worker`).
     - If the active route already selected Tier 3 (`architect_lead.engine == "carbon"`, e.g., local `claude-cli` is cooling down and Opus quota is `0%`), **respect Tier 3** (**Carbon** / `ext-worker`) rather than re-dispatching to exhausted Opus.
     - Otherwise (not isolated and not already downgraded to Tier 3), **ALWAYS prioritize Tier 1 local `claude-cli` (`ccg_runner.py claude-exec --sandbox read-only --swarm-models-json '<fresh swarm models JSON>'` — or save fresh `swarm{action:"models", all:true}` output to a file first and pass `--swarm-models-file`) first**.
   - **Distinguish `exit 42` vs `exit 44` vs `exit 45`**:
     - Only fall back to Antigravity built-in Opus 5.5 (Tier 2) or Carbon (Tier 3) / `ext-worker` when `claude-exec` exits **`42`** (following the returned `fallback_engine` computed from fresh Swarm quota data) or `route` selects Tier 2/3 (never dispatch to Opus when `claude_cli_isolated` is `true` or Tier 3 was selected).
     - When `claude-exec` exits **`44`**, check `action` in the JSON output: if `action == "CORRECT_ARGUMENTS_AND_RETRY"` (invalid/denied `--add-dir`, `--sanitized-consult` conflict, or `--isolate-claude` + `--claude-policy off|redact` conflict), fix the arguments and retry local `claude-cli`; if `action == "HANDLE_CN_OR_IP_WITH_GEMINI_AND_SANITIZE_BEFORE_CLAUDE"` (infrastructure isolation), skip **all** Claude engines (both local `claude-cli` and built-in Opus 5.5) and hand off directly to a permitted non-Claude engine (**Carbon** or `ext-worker`).
     - When `claude-exec` exits **`45`** (redaction / English brief / write-mode guard / `vault_generation_changed`), **never trigger `exit 42` model fallback** — resolve the returned `action` (`UPDATE_ENGLISH_BRIEF_AND_RETRY`, `USE_READ_ONLY_OR_DISABLE_REDACTION`, `START_NEW_CLAUDE_SESSION`, or `REVIEW_REDACTION_STATE`) and retry local `claude-cli`.
   - **Strict Boundary**: Never send secrets / API keys / `.env` credentials to external Gemini services; neither Web MCP nor `gemini-api` CLI edits disk files or runs tests directly.

---

## Step 3: Mandatory Dual Quality Gate (`4_review` -> `5_done`)

Before marking the workflow finished:
1. Run cross-review (`ccg_runner.py codex-review`, automatically failing over on exit code `42` per your host harness); if the user enabled external Gemini cross-review in Phase 2, also run an independent `gemini-web` `run-task` diff audit in parallel (falling back to `ccg_runner.py gemini-review` → `gemini-browser` → active Lead tier: **local `claude-cli` read-only review** with fresh Swarm quota data first when `claude_cli_isolated` is `false` and `architect_lead.engine != "carbon"`, or directly to non-Claude **Carbon** / `ext-worker` when `claude_cli_isolated` is `true` or Tier 3 was already selected; note in the report if fallback shares the Lead model).
2. Read `<workdir>/.ccg/reviews/latest.md` and run the project's real build / unit tests / typecheck commands. For Lead Architect / second independent verification, **first inspect the active route (`claude_cli_isolated` and `architect_lead.engine`)**: if `claude_cli_isolated` is `true` or `architect_lead.engine == "carbon"` (Tier 3 already selected), skip Claude engines and verify with **Carbon** / `ext-worker`; otherwise **always prioritize Tier 1 local `claude-cli`** — use a fresh `ccg_runner.py claude-exec --sandbox read-only --swarm-models-json '<fresh swarm models JSON>'` session for an independent audit (or `--resume-session` with `--sandbox read-only` for Lead Architect acceptance), and NEVER route review to Antigravity built-in Opus 5.5 unless `claude-exec` exited `42` (following the returned `fallback_engine`) or `route` selected Tier 2 (on `exit 44`, fix arguments and retry local `claude-cli` if `action == "CORRECT_ARGUMENTS_AND_RETRY"`, or hand off to non-Claude Carbon on policy isolation).
3. Resolve every Critical and Major issue and re-verify tests pass.
4. Close the workflow checkpoint:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --status completed --note "Dual review & tests passed"
   ```
   (If running inside an Antigravity Swarm with `monitor`, post `[done] <summary>` with no `@` before reporting to the user.)
