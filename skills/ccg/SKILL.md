---
name: ccg
description: >-
  Invoke with /ccg (or $ccg / $ccg-workflow:ccg in Codex) to run the multi-agent
  C+C+G workflow across Antigravity, Claude Code, and Codex: two-stage user-driven
  per-role model/effort/scope selection, deterministic lead architecture planning
  and quota failover, disjoint-file parallel execution, hardened cross-model code
  review, and locked disk-backed checkpoint resume.
---

# `/ccg` Automated Multi-Agent Workflow (Antigravity / Claude Code / Codex)

You are running the `/ccg` workflow. Let the user decide each role's model, reasoning effort, and owned scope in **two concise stages** (Stage 1 before planning; Stage 2 after `.ccg/plan.md`), and drive everything else forward automatically without stalling on unnecessary confirmations.

- Runner script: [ccg_runner.py](./scripts/ccg_runner.py) (with shared stdlib modules `ccg_state.py` & `ccg_roles.py`)
- Prompt, role-assignment & plan templates: [templates.md](./references/templates.md)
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

3. **Dispatch by Host Harness & Safe File Passing**:
   - Always pass `--harness <antigravity|claude-code|codex>` to `init` and `route` (and optionally `doctor`, `config`, `resume`, `decide`, `checkpoint`, `claude-exec`, `codex-exec`, `codex-review`, `gemini-exec`, `gemini-review`, `english`).
   - Always pass `--role-policy required` to `ccg_runner.py init` (the CLI default is `optional` for legacy standalone callers, whereas `/ccg` workflows always enforce user-selected roles).
   - Never interpolate raw user text directly into shell strings — write verbatim text to files first and pass `--goal-file`, `--answer-file`, `--roles-file`, or `--prompt-file`.
   - **If host is `claude-code`**: Read [references/harness-claude-code.md](./references/harness-claude-code.md) now and follow its **host-as-Lead** topology (skipping Antigravity-only `swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`), while enforcing the two-stage role selection protocol, `.ccg/plan.md` contract, `exit 1`/`2`/`42`/`43`/`44`/`45` handling, review promotion, `5_done` completion gate, and Chinese output policy below.
   - **If host is `codex`**: Read [references/harness-codex.md](./references/harness-codex.md) now and follow its **Codex-host** topology (skipping Antigravity-only tools), while enforcing the same two-stage role selection protocol, `.ccg/plan.md` contract, exit-code handling, review promotion, `5_done` completion gate, and Chinese output policy below.
   - **If host is `antigravity`**: Continue directly with the Antigravity workflow sections below (quick summary in [references/harness-antigravity.md](./references/harness-antigravity.md)).

---

## Roles, Default Priority & 3-Tier Automatic Downgrade Matrix (Antigravity Host)

*(The user selects each role's actual engine, model, effort, and scope in Stage 1 & Stage 2. On `exit 42`, automatic failover runs without overwriting `role_assignments`, restoring the user's chosen model once cooldown clears. Default model IDs can be overridden via `CCG_*_MODEL` env vars.)*

| Role | Tier 1 (Primary) | Tier 2 (First Fallback) | Tier 3 (Final Fallback) | Trigger |
| :--- | :--- | :--- | :--- | :--- |
| **Lead Architect (`planning` / 2nd Review)** | **Local Claude Code CLI** (`claude-cli` via `ccg_runner.py claude-exec`) | **Antigravity Claude Opus 5.5** (`claude-opus-5-5-high` via Swarm) | **Gemini 4 Carbon** (`gemini-4-carbon-high`) | Tier 1→2 on `claude-exec` exit `42` / cooldown / not logged in; Tier 2→3 on Opus `quota_remaining == "0%"` (no credits) or `[quota]` error |
| **Implementation & Cross-Review (`implementation` / `review`)** | **Codex CLI** (`gpt-6.2-sol` / `gpt-6.3-astra`) | **Gemini 4 Neon** (`gemini-4-neon-high` Swarm worker) | — | `ccg_runner.py` exit code `42` (`quota_exhausted: true`) or cooldown/unavailable |
| **Frontend, Context & Docs (`implementation.*` / `docs`)** | `gemini-4-carbon-high` / `self` / `research` / `browser` | `gemini-helium-high` | — | Disjoint UI/doc files, multimodal/visual checks |
| **Web / API Offload (Default `off`, User-Authorized Only)** | **`gemini-web`** (`run-task` Task 模式优先 / `run-research`) | **`gemini-api` CLI** (`ccg_runner.py gemini-exec` / `gemini-review`，官方 `GEMINI_API_KEY` 自动兜底) | **`gemini-browser`** (`ask_gemini_web`) → **Local `claude-cli`** (`claude-exec --role review --sandbox read-only`) → Built-in Opus 5.5 (only on `exit 42` or `route` Tier 2) → Carbon / `ext-worker` | Optional offloading for task briefs (出任务书), Deep Research, long-context analysis, frontend/complex code drafts, multimodal inspection, and cross-review (no disk edits; host/Codex/Claude applies & tests) |

### Exit Code Quick Reference

| Exit Code | Meaning | Required Coordinator Action |
| :---: | :--- | :--- |
| `1` | Child CLI error (`child_exit_code`), incomplete stream (`incomplete`), unrecognized review verdict (`unknown_review_verdict`), or invalid model/effort (`action: "CHECK_MODEL_OR_EFFORT"`) | On `CHECK_MODEL_OR_EFFORT`, **do NOT trigger `exit 42` fallback or cooldown** — check/fix the model ID or effort with the user. For other errors, inspect `reason` and `checks`. |
| `2` | Contract or argument error: CLI flag vs. user role conflict (`role_assignment_conflict` / `role_engine_mismatch`), overlapping write scopes (`overlapping_write_scope`), `redacted_planning_requires_read_only`, missing `--decision-id` (>1 pending) or `--confirm-recommended`, `5_done` gate blocked (`completion_blocked`), or invalid `--promote-review` file (`invalid_review_file`) | Child process was NOT started; fix CLI flags, supply `--decision-id` / `--confirm-recommended`, fix the review report header/verdict, or clear `5_done` blockers. |
| `42` | Real quota exhaustion or active cooldown (classified strictly from error events / `stderr` / error-flagged results) | Do NOT stall; emit a one-line `[BTW]` notice ("你选的 X 额度不足，本次由 Y 接手") and fail over (`role_assignments` stays unchanged). |
| `43` | `action: "ASK_ROLE_ASSIGNMENTS"` (`required` policy with unassigned role or omitted `--role` on `claude-exec`/`gemini-exec`; `started: false`, status unchanged) OR `<CCG_DECISION>` escalation (`waiting_user`, subtask `blocked`) | For `ASK_ROLE_ASSIGNMENTS`, ask user for that role and record via `decide --roles-file`; for `<CCG_DECISION>`, ask user → `decide` (`--decision-id`) → `--resume-session`. |
| `44` | Claude infrastructure isolation (`CCG_CLAUDE_ISOLATION_GUARD=on`, `--isolate-claude`, `--claude-policy isolate`, or saved lock) or flag conflict (`CORRECT_ARGUMENTS_AND_RETRY`) | Fix conflicting flags and retry local `claude-cli`, or skip all Claude engines and hand off to Carbon / non-Claude host on isolation. |
| `45` | Prompt `redact` / English brief / write-mode anti-pollution / vault generation guard | **Never trigger `exit 42` fallback**; follow `action` (`USE_READ_ONLY_OR_DISABLE_REDACTION`, `UPDATE_ENGLISH_BRIEF_AND_RETRY`, `START_NEW_CLAUDE_SESSION`, `REVIEW_REDACTION_STATE`). |

---

## CRITICAL: Zero Coordinator Research & Immediate Plan-Mode Handoff

When `architect_lead.engine` is `"claude-cli"` (Tier 1) OR `"swarm-opus"` (`claude-opus-5-5-high`, Tier 2), and your current main session is NOT already running on **Claude Opus 5.5** (for example, your chat is on `Orchestrator (Carbon)` or `Gemini 4 Carbon`):

1. **FORBIDDEN ON COORDINATOR**: Do **NOT** read project source code, do **NOT** run tests or builds (`pytest`, `npm test`, etc.), and do **NOT** analyze the codebase or choose optimization directions yourself. Doing research in Plan Mode burns Carbon quota and prevents Claude from doing the architectural work.
2. **MAX 2 PREFLIGHT STEPS IN PLAN MODE**:
   - Only run `swarm{action:"models", all:true}` + `ccg_runner.py status` / `route` (plus at most **1** quick `ls` or root `README.md` read ONLY if needed to resolve a pointer workspace directory to the real repository root).
   - If Plan Mode is active (you have the `exit_plan_mode` tool), **call `exit_plan_mode` IMMEDIATELY** with a short 3-step execution plan:
     - **If Tier 1 (`claude-cli`)**:
       1. Run `ccg_runner.py init --harness antigravity --role-policy required --lead-model claude-cli` (or `resume`), and confirm/record Stage 1 `planning` role (`decide --roles-file`).
       2. Dispatch Phase 1–2 discovery & `.ccg/plan.md` authoring to local Claude Code CLI via `ccg_runner.py claude-exec --role planning` (auto-fallback to Tier 2 `claude-opus-5-5-high` or Tier 3 `gemini-4-carbon-high` on exit code `42`).
       3. Run Stage 2 per-role confirmation (`implementation`, `review`, optional `docs`, external Gemini), execute tasks in parallel, and pass the Phase 4 dual review & `5_done` gate.
     - **If Tier 2 (`swarm-opus` / `claude-opus-5-5-high`)**:
       1. Run `ccg_runner.py init --harness antigravity --role-policy required --lead-model claude-opus-5-5-high` (or `resume`), and confirm/record Stage 1 `planning` role.
       2. Call `swarm{action:"title", ...}`, `swarm{action:"add", name:"architect", model:"claude-opus-5-5-high", workspace:"inherit", brief:"..."}`, and `swarm{action:"add", name:"monitor", ...}`.
       3. Print `open_board` on its own line.
3. **Delegate 100% of Discovery & Planning to Lead Architect**: Pass the user's goal verbatim to `claude-exec --role planning` (Tier 1) or the `architect` Swarm worker (Tier 2) so the selected planning lead performs codebase exploration and `.ccg/plan.md` authoring.

---

## Step 0: Live Quota Check, Initialization & Stage 1 Role Selection

1. Call `swarm{action:"models", all:true}` to inspect live Antigravity `quotas` (save to `<workdir>/.ccg/swarm-models.json` for `claude-exec --swarm-models-file`).
2. Check existing state and compute deterministic routing:
   ```bash
   python3 "$RUNNER" status --workdir "<workdir>"
   python3 "$RUNNER" route --harness antigravity --workdir "<workdir>" --swarm-models-file "<workdir>/.ccg/swarm-models.json"
   ```
3. **Initialize or Resume**:
   - If `status` reports `"status": "waiting_user"`: do **NOT** run `init` (exits `1` `active_workflow`) — read `pending_decisions` (`.ccg/decisions/pending/<id>.json`, mirrored at `.ccg/decisions/pending.json`), ask the user via `ask_question`, run `ccg_runner.py decide` (passing `--decision-id <id>` whenever >1 pending decisions exist), and once `pending_ids` is empty, follow `next_action` / `--resume-session` (see Step 1.5).
   - If `status` reports `"status": "in_progress"`: run
     ```bash
     python3 "$RUNNER" resume --harness antigravity --workdir "<workdir>" --new-lead-model "<architect_lead.selected>" --reason "ccg_resume_or_quota_switch"
     ```
     Read `.ccg/plan.md` and jump straight to `current_phase` without redoing completed subtasks.
   - Otherwise (no state file, or previous workflow is `"completed"`): write the user's verbatim goal to a temporary UTF-8 file first and run:
     ```bash
     python3 "$RUNNER" init \
       --harness antigravity \
       --workdir "<workdir>" \
       --role-policy required \
       --lead-model "<architect_lead.selected>" \
       --goal-file "<path-to-verbatim-goal.txt>"
     ```
     - `init` archives any prior workflow artifacts (`plan.md`, `goal*`, `decisions*`, `notes.md`, `reviews/`) into `.ccg/runs/<old-workflow-id>/` while preserving `.ccg/preferences.md`, writes `.ccg/goal.md`, sets `external_gemini_policy: "off"`, and clears `role_assignments` (moving prior assignments into `role_assignment_meta.previous` for display reference only — **never auto-reused**).
4. If `architect_lead.downgraded` or `backend_and_review.downgraded` is `true`, briefly inform the user which tier is currently available.
5. **Stage 1 Role Selection (Before Planning — Ask ONLY `planning`, or `review` for Pure Read-Only Audits)**:
   - **Standard development / refactoring workflows**: Ask **only one question** for the **`planning`** role via `ask_question`, offering 2–3 curated `engine + model + effort + scope` combinations (e.g., `(Recommended) 本地 Claude Code CLI (opus, high) — 负责代码调研与 .ccg/plan.md 方案`, `Antigravity Claude Opus 5.5 Swarm (claude-opus-5-5-high) — 负责方案规划`, `当前宿主会话 (host)`) plus `Other`. Leave `implementation`, `review`, and `docs` for Stage 2 after `.ccg/plan.md` is written.
   - **Pure read-only audit workflows** (no source changes, no `.ccg/plan.md` implementation phase): Ask **only** for the **`review`** role (and skip external Gemini on pure local read-only audits).
   - **Skip re-asking what the user already specified**: If the user already specified `planning` (or any other roles, e.g., `6.2sol high 实现，6.3astra medium 复查`) in their initial message, map any shorthands (`6.2sol` → `gpt-6.2-sol`, `6.3astra` → `gpt-6.3-astra`) to full canonical IDs, **echo the resolved IDs in one line**, and record them directly via `decide --roles-file`:
     ```bash
     python3 "$RUNNER" decide \
       --workdir "<workdir>" \
       --source "stage1-roles" \
       --roles-file "<workdir>/.ccg/decisions/stage1_roles.json"
     ```
     *(If `--claude-policy redact` / `CCG_CLAUDE_ISOLATION_GUARD=redact` is active, run `english prepare` + `english commit` immediately after `init` / `decide` so `.ccg/goal.en.md` and `.ccg/decisions.en.md` are up to date before calling `claude-exec`.)*

---

## Step 1: Orchestration & 3-Tier `Claude CLI -> Opus -> Carbon` Automatic Failover

Dispatch Phase 1–2 planning according to the user's Stage 1 `planning` choice (or active fallback tier):

### Tier 1: `claude-cli` (Local Claude Code CLI — Highest Priority)
- Never invoke `claude` directly; always use `ccg_runner.py claude-exec --role planning` so role enforcement, sessions, reports, cooldowns, and exit-42 fallbacks are tracked automatically.
- Save the Phase 1–2 architect prompt (see [templates.md](./references/templates.md); do **not** ask Claude to embed role-allocation questions in `.ccg/plan.md`) to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and run (omit `--model` / `--effort` when `role_assignments.planning` is recorded so the runner binds `user_decision` directly without risk of a `role_assignment_conflict`):
  ```bash
  python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 2_plan
  python3 "$RUNNER" claude-exec \
    --harness antigravity \
    --workdir "<workdir>" \
    --role planning \
    --task-id "arch-plan" \
    --sandbox workspace-write \
    --swarm-models-file "<workdir>/.ccg/swarm-models.json" \
    --prompt-file "<workdir>/.ccg/tasks/arch-plan_prompt.txt"
  ```
  - **Note on `redact` mode (`--claude-policy redact` / `CCG_CLAUDE_ISOLATION_GUARD=redact`)**: Under `redact`, `--role planning` **must** run read-only — omit `--sandbox` (which auto-selects `read-only` for redacted planning) or pass `--sandbox read-only` (explicitly passing `--sandbox workspace-write` with `redact` + `planning` exits **`2`** `redacted_planning_requires_read_only`). Claude outputs the Simplified Chinese plan body in its response, and the Coordinator writes it to `<workdir>/.ccg/plan.md`.
  - Use `--resume-session <session_id>` for follow-up turns (always re-supply `--role` and `--sandbox`).
  - Use `--sandbox read-only` for pure read-only audits/reviews (`plan` permission mode).
  - **Cross-directory audits (`--add-dir <dir>`) & Optional Sandbox Wrapper (`CCG_CLAUDE_SANDBOX=off|mapped`)**:
    - Pass repeatable `--add-dir <dir>` whenever Claude needs to inspect directories outside `<workdir>` (persisted per session for `--resume-session`; incompatible with `--sanitized-consult`, which exits **`44`**).
    - **Read-only guarantee difference (`direct` vs. `mapped`)**: `--add-dir` is guaranteed **read-only** only under `--sandbox read-only` OR `CCG_CLAUDE_SANDBOX=mapped` (mounting at `/refs/<alias>`). In default `direct` mode (`CCG_CLAUDE_SANDBOX=off`) + `--sandbox workspace-write`, standard `claude` can also write to `--add-dir` (`refs_access: "read-write"`, warning `direct_add_dir_not_readonly`) — always use `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped` when auditing external read-only directories.
    - When `CCG_CLAUDE_SANDBOX=mapped` is enabled (`Read,Glob,Grep` / `+Edit,Write`, no Shell/Bash), **NEVER** downgrade Tier 1 `claude-cli` to Tier 2 `Opus` merely because Shell/Bash is absent; Antigravity / Codex runs shell builds & tests.
  - **Wait for completion**: `claude-exec` / `codex-exec` / `codex-review` default to `--timeout 3600` (`0` = unlimited; `claude-exec` `--stall-timeout` defaults to `420`). Never pass artificial short timeouts unless the user asks.
- **Automatic Tier 1 → Tier 2/3 Failover (`exit_code == 42`)**:
  - Whenever `ccg_runner.py claude-exec` exits with **`42`** (`"quota_exhausted": true`):
    - Emit a one-line `[BTW]` notice to the user; `role_assignments` remains intact so your user's choice resumes automatically after cooldown.
    - Read `fallback_tier`, `fallback_engine`, `fallback_model`, and `fallback_prompt_file`:
      - `fallback_tier == 2` (`"swarm-opus"` / `"claude-opus-5-5-high"`): spawn the Tier 2 Swarm `architect` worker pinned to `claude-opus-5-5-high` (plus `monitor` + `open_board`) to read `<fallback_prompt_file>` and continue.
      - `fallback_tier == 3` (`"carbon"` / `"gemini-4-carbon-high"`): continue on `gemini-4-carbon-high` (directly if already on Carbon, or via Swarm) using `<fallback_prompt_file>`.
  - Pass `--retry-claude` to `route` or `claude-exec` later to test early quota recovery.

### Tier 2: `swarm-opus` (`claude-opus-5-5-high`, Antigravity Built-in Claude Quota)
- Used when selected by the user in Stage 1, or when `claude-cli` is unavailable/cooling down and Antigravity Opus has quota (`!= "0%"` or credits):
  - If your current chat is NOT Opus (recommended: main chat stays on `Orchestrator (Carbon)` or `Gemini 4 Carbon`):
    - `swarm{action:"title", title:"CCG: <short goal>"}`
    - `swarm{action:"add", name:"architect", model:"claude-opus-5-5-high", workspace:"inherit", brief:"..."}` (instruct `architect` to load `$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/SKILL.md`, write `.ccg/plan.md` with strictly disjoint file ownership, hand back to `@coordinator` for Step 1.5 Stage 2 role confirmation, and then coordinate Phase 3/4).
    - **Always** add `monitor` in the same turn:
      `swarm{action:"add", name:"monitor", brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}`
    - Output `open_board` on its own line.
- **Automatic Tier 2 → Tier 3 Mid-Workflow Switch (`Opus -> Carbon`)**:
  - If `architect` fails on quota or receives `[quota]` (wait until `waiting` if `working`):
    1. `swarm{action:"model", name:"architect", model:"gemini-4-carbon-high"}` (preserves history — never `kill` + `add`).
    2. `python3 "$RUNNER" resume --workdir "<workdir>" --new-lead-model gemini-4-carbon-high --reason opus_quota_exhausted`
    3. Emit a one-line `[BTW]` notice that Opus switched to `Gemini 4 Carbon (High)`.

### Tier 3: `carbon` (`gemini-4-carbon-high`, Final Fallback)
- Used when selected by the user or when BOTH `claude-cli` and `claude-opus-5-5-high` are exhausted. Author `.ccg/plan.md` directly in the current session (`checkpoint --phase 2_plan`), then proceed to Step 1.5.

---

## Step 1.5: Stage 2 Per-Role Selection, `grill-me` Plan Gate, Escalation (`exit 43`) & `[BTW]`

1. **Mandatory Stage 2 Per-Role Selection & `grill-me` Confirmation (After `.ccg/plan.md`, Before `3_execute`)**:
   - Summarize the architect's key design choices, trade-offs, and biggest uncertainties in a few sentences, then ask the user via `ask_question` (or chat/`AskUserQuestion` in Claude Code & Codex). Skip any role the user already explicitly specified in their initial prompt (just echo it once):
     1. **One question per applicable role — combining `engine/model + reasoning effort + owned scope`** (2–3 curated options tailored to `.ccg/plan.md` + `Other`; if `role_assignment_meta.previous` has a prior choice, you may label it `(上次选择)` for reference only, **never** skip asking):
        - **`implementation`** (mandatory; or split into disjoint sub-roles such as `implementation.backend` and `implementation.frontend` when parallel work helps — write scopes **must never overlap**);
        - **`review`** (mandatory; recommend cross-model review different from `implementation`);
        - **`docs`** (ask **only** if `.ccg/plan.md` includes documentation, rule, or template deliverables).
     2. **One separate question for external Gemini authorization** (`--external-gemini off|review_only|all`; skip on pure local read-only audits):
        - `off` (default: do not use external Gemini);
        - `review_only` (use `gemini-web` / `gemini-review` only for Phase 4 cross-review);
        - `all` (allow task briefs, Deep Research, long-context analysis, code drafts, and cross-review).
     3. Include any architectural `<CCG_DECISION>` questions raised by the planner in the same question batch (do not invent extra questions if none were raised).
   - **Shorthand Mapping, One-Line Echo, Self-Review Warning & Engine Validation**:
     - Map user shorthands (`6.2sol` → `gpt-6.2-sol`, `6.3astra` → `gpt-6.3-astra`, `opus` → `opus` on `claude-cli` or `claude-opus-5-5-high` on `swarm`, `carbon` → `gemini-4-carbon-high`, `neon` → `gemini-4-neon-high`, `helium` → `gemini-helium-high`) to full canonical IDs and **echo them in one line** before recording.
     - Valid engine / effort combinations enforced by `ccg_roles.py`:
       - `codex-cli`: `effort` in `low | medium | high | xhigh | max | ultra` (unknown uncached model IDs emit a non-blocking warning).
       - `claude-cli`: `effort` in `low | medium | high | max`.
       - `swarm`: `effort` must be `null` (effort is part of the Swarm model ID).
       - `gemini-api`: `effort` must be `null` (requires `external_gemini_policy != "off"`, and non-`review*` roles require `all`; otherwise `decide` exits **`2`** `external_gemini_unauthorized`).
       - `host`: `effort` must be `null` (note upfront to the user that the runner cannot switch the host UI model dropdown automatically).
     - Write roles (`implementation*`, `docs*`) must declare non-empty relative path/glob `scope` lists with zero overlap (overlap exits **`2`** `overlapping_write_scope`).
     - If `implementation` and `review` use the **same model**, warn once ("这是自审，复查将使用独立只读会话") without blocking.
   - **Record Stage 2 Decisions & Role Assignments** (see JSON template in [templates.md](./references/templates.md) §2.5):
     ```bash
     python3 "$RUNNER" decide \
       --workdir "<workdir>" \
       --source "phase2-grill-me" \
       --external-gemini "<off|review_only|all>" \
       --answer-file "<workdir>/.ccg/decisions/phase2_answers.json" \
       --roles-file "<workdir>/.ccg/decisions/stage2_roles.json"
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 3_execute --note "Stage 2 roles & plan confirmed"
     ```
     *(In `claude-code` and `codex` hosts, re-run `route` after `decide` so fallback chains reflect the recorded `external_gemini_policy`. For rework after Phase 4 review, reuse the recorded `implementation` assignment without re-asking; if the user changes their mind mid-run, run `decide --roles-file` to update the next dispatch.)*

2. **Multi-Pending Runtime Escalation (`exit_code == 43`) vs. `[BTW]` & Mid-Run Constraints**:
   - **`exit 43` with `action == "ASK_ROLE_ASSIGNMENTS"`**: Model was NOT started (`started: false`), and workflow status was not changed. Supply the missing `--role` flag or ask the user for that role's assignment, record via `decide --roles-file`, and retry.
   - **`exit 43` with `<CCG_DECISION>` (`needs_user_decision: true`)**: Runner atomically marks the subtask `blocked` and writes `.ccg/decisions/pending/<decision_id>.json` (mirroring the oldest unresolved item at `.ccg/decisions/pending.json`), setting workflow `status="waiting_user"`.
     1. Read `decision` (and `decision_id`) from JSON output (or `status`'s `pending_decisions`) and ask the user.
     2. Record the answer via `decide` — pass `--decision-id <decision_id>` whenever >1 pending decisions exist (omitting it exits **`2`** `decision_id_required` with `pending_ids`), and pass `--confirm-recommended` when confirming with an empty answer object (omitting it exits **`2`** `confirm_recommended_required`):
        ```bash
        python3 "$RUNNER" decide \
          --workdir "<workdir>" \
          --decision-id "<decision_id>" \
          --answer-file "<workdir>/.ccg/decisions/<task_id>_answers.json"
        ```
        *(Workflow remains `waiting_user` until all pending decisions are resolved. If `redact` mode is active for Claude, sync `english prepare|commit` first and use `resume_<decision_id>_prompt.en.txt`.)*
     3. Resume the exact CLI session losslessly, preserving `--role` and `--sandbox`:
        - Claude CLI: `ccg_runner.py claude-exec --workdir "<workdir>" --role "<role>" --task-id "<task_id>" --resume-session "<session_id>" --sandbox "<sandbox>" --swarm-models-file "<workdir>/.ccg/swarm-models.json" --prompt-file "<resume_prompt_file>"`
        - Codex CLI: `ccg_runner.py codex-exec --workdir "<workdir>" --role "<role>" --task-id "<task_id>" --resume-session "<thread_id>" --sandbox "<sandbox>" --prompt-file "<resume_prompt_file>"` *(Note: Codex `exec resume` inherits existing thread sandbox settings and emits an honest unverified-sandbox warning.)*
   - **Separation of `.ccg/decisions.md` vs. `.ccg/notes.md` vs. `.ccg/preferences.md`**:
     - `.ccg/decisions.md`: Binding user decisions, role tables, and binding mid-run user constraints recorded via `ccg_runner.py decide --note "<constraint>"` (auto-injected into subsequent CLI runs; broadcast `@worker [BTW 约束更新]` to active Swarm workers).
     - `.ccg/notes.md`: Non-blocking model `<CCG_BTW>...</CCG_BTW>` observations and non-binding side notes recorded via `ccg_runner.py decide --btw --note "..."` (never auto-injected as user commands; relay useful items to the user as a one-line `[BTW]`).
     - `.ccg/preferences.md`: Optional long-term user preferences written only when explicitly requested by the user (preserved across `init` archiving, never used to skip per-run role selection).

3. **Language Policy (English Prompting OK → Chinese User Deliverables Mandatory)**:
   - Prompts to `claude-exec` / `codex-exec` may be in English (and must be validated English paraphrases under `--claude-policy redact`), while **ALL user-facing outputs** (`.ccg/plan.md`, questions & options, one-line role echoes, `[BTW]` lines, `<CCG_DECISION>` / `<CCG_BTW>`, review reports, final summaries) **MUST be in Simplified Chinese (简体中文)**.

4. **Optional Claude Code CLI Isolation & Prompt-Only Redaction Guard (`CCG_CLAUDE_ISOLATION_GUARD=off|on|redact`, OFF by default, `exit_code == 44` / `45`)**:
   - **Default (`off`) & CLI Policy Override (`--claude-policy off|on|redact|isolate`)**:
     - Disabled by default (`CCG_CLAUDE_ISOLATION_GUARD=off`). `--isolate-claude` equals `--claude-policy isolate` and takes priority; combining `--isolate-claude` with `--claude-policy off|redact` exits **`44`** (`action="CORRECT_ARGUMENTS_AND_RETRY"`). An existing `claude_cli_isolated` lock is cleared only by explicitly passing `--claude-policy redact`.
   - **Isolation Mode (`on` / `--isolate-claude` / `--claude-policy isolate`, `exit_code == 44`)**:
     - Blocks non-loopback IPv4 addresses, `ssh`/`sftp`/`scp`/`rsync` remote targets, `.cn` domains, and domestic cloud identifiers (`CCG_ISOLATION_PATTERNS_FILE`) before launching `claude`. Hand off infrastructure work to Gemini or the non-Claude host; for pure de-identified questions, strip all infra tokens and use `claude-exec --role <role> --sanitized-consult --sandbox read-only --workdir /tmp` (incompatible with `--add-dir`).
   - **Prompt-Only Redaction Mode (`redact` / `--claude-policy redact`, `exit_code == 45`)**:
     - **Honest Open-Source Boundary**: Open-source `redact` protects **prompts and auto-injected briefs only** (`redaction={"scope":"prompt","workspace_files":"unprotected",...}`); workspace files on disk remain unredacted. Stand-ins use **IANA RFC 5737 / RFC 3849** documentation ranges, synthetic private `10.254.0.0/16`, `fdcc:cc00::/112`, `fe80::cc00:0/112`, `ccgv-hNNN.example.net`, and `CCGV_*` (`CCGV_SECRET_*` never restored). Never describe stand-in IPs as any country's IPs. Vault state lives outside `<workdir>` in `CCG_REDACTION_STATE_DIR` (`CCG_VAULT_FILE` overrides).
     - **Read-Only Planning & Write-Mode Guard**: Under `redact`, `--role planning` requires read-only (`redacted_planning_requires_read_only` exit `2` if `workspace-write` is forced). For other roles, any replacement under `--sandbox workspace-write` exits **`45`** (`reason="redacted_workspace_write"`, `action="USE_READ_ONLY_OR_DISABLE_REDACTION"`) before launching `claude`; `--sandbox read-only` appends an explicit disk-unredacted notice. `vault_generation_changed` exits **`45`** (`action="START_NEW_CLAUDE_SESSION"`). **`exit 45` NEVER triggers `exit 42` fallback.**
     - **English-Only Brief Sync (`ccg_runner.py english prepare|commit`) & Translation Rules**:
       ```bash
       python3 "$RUNNER" english prepare --workdir "<workdir>" [--task-id "<id>"] [--add-dir "<dir>"] --json
       # Translate ONLY missing/stale entries (stable IDs auto-reuse matching source_hash translations):
       python3 "$RUNNER" english commit --workdir "<workdir>" --input-file "<outside-workdir-translations.json>" --json
       ```
       - Missing, stale, or CJK-containing English briefs exit **`45`** (`action="UPDATE_ENGLISH_BRIEF_AND_RETRY"`).
       - Translate requirements, constraints, steps, and tone faithfully; isolate coordinator inferences under `Coordinator context`; state vendor/region names truthfully by default (or neutral `vendor withheld` / `region withheld` when requested — **never substitute another vendor or country, including US counterparts**); keep real proprietary SDK/API/signature/error contracts; state compliance/filing/network/mirror/latency impacts truthfully (or note `该信息已隐去，结论可能受影响`).

---

## Step 2: Implementation & Cross-Review Execution (`Codex -> Neon` & Scope Tracking)

> **Optional Codex Personal-Account Guard (OFF by default)**: Set `CCG_CODEX_ACCOUNT_GUARD=personal` to verify `${CODEX_HOME:-~/.codex}/auth.json` uses a personal plan (`plus`/`pro`/`free`) with no `business`/`team`/`enterprise`/`edu` token residue and optional `CCG_CODEX_ALLOWED_EMAILS` / `CCG_CODEX_POLICY_FILE`. Mismatches block Codex (`policy_blocked`, without marking quota exhausted) and fail over cleanly.

1. **Dispatching Assigned Roles (`codex-cli` / `claude-cli` / `swarm` / `host`)**:
   - When `role_assignments` defines `implementation` (or `implementation.<slice>`), omit `--model` and `--effort` (or pass the exact assigned values — passing conflicting values exits **`2`** `role_assignment_conflict`; calling the wrong engine command exits **`2`** `role_engine_mismatch`):
     ```bash
     python3 "$RUNNER" codex-exec \
       --harness antigravity \
       --workdir "<workdir>" \
       --role implementation \
       --task-id "<task-id>" \
       --sandbox workspace-write \
       --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
     ```
     *(Common Codex models selectable by the user include `gpt-6.2-sol` and `gpt-6.3-astra` via `--model`; `ccg_runner.py` uses `--model`, never `-m`. Runner auto-appends `## Assigned scope (<role>)` and reports post-run `out_of_scope_changes` on write tasks without rolling back.)*
   - Cross-model review (Phase 4, `--role` defaults to `review`):
     ```bash
     python3 "$RUNNER" codex-review --harness antigravity --workdir "<workdir>" --role review --mode uncommitted
     ```
     *(Non-Git directories require `--mode prompt-only --prompt "..."`; invalid `--target` refs fail with exit **`2`** `invalid_review_target`; unborn `HEAD` diffs staged files automatically; when `.ccg/plan.md` or `.ccg/decisions.md` exists, `codex-review` automatically runs `codex exec -s read-only` so plan, decisions, and scope are injected, reporting `files_in_scope`.)*
2. **Automatic `Codex -> Neon` Fallback (`exit_code == 42` or `backend_and_review.engine == "swarm-neon"`)**:
   - Emit a one-line `[BTW]` notice (`role_assignments` stays unchanged) and dispatch a Swarm worker pinned to **`model: "gemini-4-neon-high"`** (with `monitor` + `open_board` if creating the Swarm):
     - For coding (`backend-neon`): read `<fallback_prompt_file>`, edit only assigned `scope` files, run tests, write `<expected_report_path>`, and run `checkpoint --subtask "<task-id>:done:neon:<1-line summary>"`.
     - For cross-review (`reviewer-neon`): read `<fallback_prompt_file>` (`read-only` audit), write findings to a dedicated candidate file (e.g., `<workdir>/.ccg/reviews/neon_review_<ts>.md`) including a `- **Exit Code**: 0` header line and a standalone `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES` outside code fences, then verify and promote it atomically via:
       ```bash
       python3 "$RUNNER" checkpoint \
         --workdir "<workdir>" \
         --subtask "<review-task-id>:done:neon:<1-line summary>" \
         --promote-review "<workdir>/.ccg/reviews/neon_review_<ts>.md"
       ```
   - Pass `--retry-codex` later to test early Codex quota recovery.

---

## Step 2.5: External Gemini Offloading (`gemini-web` → `gemini-api` CLI, Default `off`)

**Disabled by default (`external_gemini_policy: "off"`).** Use **only** when the user explicitly authorized `review_only` or `all` in Stage 2 (or upfront). `CCG_ALLOW_EXTERNAL_GEMINI` can only restrict — never override — a recorded `off` or `review_only` decision. Note that `gemini-exec` attaches `.ccg/decisions.md` and `gemini-review` attaches raw `git diff` (including safe untracked UTF-8 files `<=16 KiB` in `uncommitted` mode; skipped files are listed in `skipped_untracked_files`), `.ccg/plan.md`, and `.ccg/decisions.md` unredacted — screen for secrets/credentials before sending!

1. **Primary (`gemini-web` — `Luckycat133/gemini-web-mcp`, `run-task` / `run-research`)**:
   - Task briefs, long-context analysis, and code drafts (requires `all`): `run-task` (`wait_seconds: 120`, poll `get-operation(wait_seconds=120)` on `operation_id`); Deep Research (requires `all`): `run-research`.
   - Cross-review (`review_only` or `all`): `run-task` with `git diff` + `.ccg/plan.md`.
2. **Tier 2 Automatic Fallback (`gemini-api` CLI — Official `GEMINI_API_KEY`)**:
   - On `gemini-web` cookie/auth/quota/timeout failure, switch to `ccg_runner.py` with a `[BTW]` note:
     - Read-only drafts / multimodal (`-i`, requires `all` and explicit `--role` under `required`, e.g., an authorized auxiliary role like `--role planning.research`):
       ```bash
       python3 "$RUNNER" gemini-exec \
         --workdir "<workdir>" \
         --role "<authorized-role>" \
         --task-id "<task-id>" \
         --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
       ```
     - Independent cross-review (`--role` defaults to `review`; reports exact `files_reviewed` and normalized `verdict`):
       ```bash
       python3 "$RUNNER" gemini-review --workdir "<workdir>" --role review --mode uncommitted
       ```
       *(Add `--as-primary` when replacing an existing `.ccg/reviews/latest.md`. `PASS` / `PASS_WITH_MINOR` normalize to `approve`, `BLOCK` normalizes to `request_changes`, and `unknown` exits **`1`** without updating `latest.md`.)*
3. **Tier 3 Fallback (`gemini-browser` → Active Lead Tier)**:
   - Try `gemini-web-bridge_gemini-browser` → `ask_gemini_web`; if unavailable, check `claude_cli_isolated` and `architect_lead.engine`: skip Claude engines to Carbon / `ext-worker` if isolated or on Tier 3, otherwise prioritize Tier 1 local `claude-exec --role <role> --sandbox read-only --swarm-models-file "<workdir>/.ccg/swarm-models.json"` (falling back to Tier 2 Opus only on `exit 42`, handling `exit 44`/`45` per the table above).

---

## Step 3: Hardened Dual Quality Gate & Completion Gate (`4_review` -> `5_done`)

First run `python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 4_review`.

1. **Execute Assigned Cross-Review & Optional Lead Second Review**:
   - Run the user's Stage 2 `review` assignment (`codex-review --role review`, `claude-exec --role review --sandbox read-only`, `gemini-review --role review --as-primary`, or Swarm/host review). If `review` is assigned to `codex-cli` and you also run a secondary Lead Architect audit on local `claude-cli`, assign/pass a distinct sub-role (such as `--role review.lead`) so it does not collide with `review`'s `codex-cli` binding.
   - **Atomic `latest.md` Promotion**: `codex-review` and `gemini-review` update `.ccg/reviews/latest.md` **only** when complete (`exit_code == 0`), free of `<CCG_DECISION>`, and carrying a valid normalized verdict (`approve` or `request_changes`; CommonMark code fences and `## Prompt` blocks are stripped before parsing). For reviews generated via `claude-exec`, Swarm (`reviewer-neon` / `architect`), `gemini-web`, or `host`, ensure the report file contains `- **Exit Code**: 0` and a standalone `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES`, then promote it via:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --promote-review "<review-report-file>"
     ```
2. **Run Real Tests & Inspect Scope**: Read `<workdir>/.ccg/reviews/latest.md`, check any `out_of_scope_changes` reported during Phase 3, and run the project's real build, test, and typecheck suite.
3. **Rework & Re-Verify**: If the review returns `request_changes` or any Critical/Major issues exist, fix them **reusing the user's confirmed `implementation` role assignment** (no need to re-ask role selection), then re-run tests and review until `approve` with zero Critical/Major findings.
4. **Pass the `5_done` Completion Gate**:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --note "Dual review & tests passed"
   ```
   - `checkpoint --phase 5_done` automatically sets `status="completed"` when clean, or exits **`2`** (`completion_blocked`, listing `blockers`) if any pending decisions, unresolved conflicts, or `running`/`in_progress`/`partial`/`blocked`/`fallback_pending` subtasks remain.
   - Inside an Antigravity Swarm with `monitor`, post `[done] <summary>` with no `@` before reporting to the user in Simplified Chinese.
