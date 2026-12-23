# CCG Workflow Auto-Failover & Continuity Rule

1. **`/ccg` Skill & Script Location (Portable Tri-Harness Resolution)**:
   - Universal rule: `RUNNER` is `scripts/ccg_runner.py` inside the directory containing `skills/ccg/SKILL.md` (`CCG_RUNNER` overrides).
   - Antigravity default:
     - Skill: `$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/SKILL.md`
     - Runner: `${CCG_RUNNER:-$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/scripts/ccg_runner.py}`
   - Claude Code / Codex:
     - Claude Code: `${CCG_RUNNER:-${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/ccg}/scripts/ccg_runner.py}` (see `references/harness-claude-code.md`).
     - Codex: `${CCG_RUNNER:-$HOME/.agents/skills/ccg/scripts/ccg_runner.py}` or `<loaded SKILL.md dir>/scripts/ccg_runner.py` (see `references/harness-codex.md`).

2. **Automatic Quota Downgrade Rules (`Claude CLI -> Opus -> Carbon`, `Codex -> Neon`)**:
   - **Lead Architect 3-Tier Priority in Antigravity (`claude-cli` → `claude-opus-5-5-high` → `gemini-4-carbon-high`, overridable via `CCG_*_MODEL`)**:
     - When running `/ccg`, check `swarm{action:"models", all:true}` + `ccg_runner.py route --harness antigravity`.
     - **Tier 1 (Primary)**: Always prioritize local **Claude Code CLI** via `ccg_runner.py claude-exec` (never invoke `claude` directly). Pass repeatable `--add-dir <dir>` whenever auditing directories outside `<workdir>` (saved per session and auto-reused on `--resume-session`; `--add-dir` is guaranteed read-only only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped`, whereas default `direct` + `--sandbox workspace-write` marks `refs_access: "read-write"` with `direct_add_dir_not_readonly`, so use `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped` when auditing external read-only directories). When `CCG_CLAUDE_SANDBOX=mapped` (default `off`) is enabled, `<workdir>` maps to `/workspace` (read-only/read-write per `--sandbox`) and `--add-dir` paths map read-only to `/refs/<alias>` with built-in file tools (`Read`/`Glob`/`Grep` + `Edit`/`Write` in write mode; no Shell/Bash) — **NEVER** downgrade Tier 1 to Tier 2 merely because Shell/Bash is absent (run shell builds/tests via Antigravity / Codex).
     - **Tier 2 (First Fallback)**: If `claude-exec` exits with **`42`** (`quota_exhausted: true`) or `route` reports Tier 2 (`"swarm-opus"`), automatically fall back to Antigravity's built-in `claude-opus-5-5-high` via Swarm `architect` worker using `fallback_prompt_file`.
     - **Tier 3 (Final Fallback)**: If BOTH `claude-cli` and Antigravity `claude-opus-5-5-high` (`0%` without credits or `[quota]`) are exhausted, automatically downgrade/switch to `gemini-4-carbon-high` (via `swarm{action:"model", ...}` in Swarm mode, or directly after user dropdown switch + `"继续"`).
   - **Backend & Cross-Review (`Codex CLI -> Neon`)**:
     - Never invoke `codex` directly; always use `ccg_runner.py` (`codex-exec` / `codex-review`). Whenever `ccg_runner.py` exits with **`42`** (`quota_exhausted: true`) or `route` reports `"swarm-neon"`, immediately dispatch to the fallback engine (`gemini-4-neon-high` Swarm worker in Antigravity, or `gemini-api` / `host` in Claude Code & Codex) using the emitted `fallback_prompt_file` instead of stalling.

3. **Checkpoint Resume**:
   - Whenever the user asks to continue an interrupted workflow (`"继续"`, `"继续工作流"`, `"resume"`, or `/ccg` with an existing `in_progress` `.ccg/workflow_state.json`), read `SKILL.md` above and run `ccg_runner.py resume --workdir "<workdir>" --new-lead-model "<current-model>"` to continue from `current_phase`.

4. **Zero-Research Fast Handoff on Orchestrator (Antigravity)**:
   - When `/ccg` is invoked on `Orchestrator` and `route` selects Tier 1 (`claude-cli`) or Tier 2 (`claude-opus-5-5-high`), the Coordinator in Plan Mode must NOT read project code or run tests itself — only check `swarm{action:"models", all:true}` + `ccg_runner.py route` (and at most 1 workspace root pointer check) and immediately call `exit_plan_mode` to dispatch `ccg_runner.py claude-exec` (Tier 1) or spawn the `claude-opus-5-5-high` `architect` Swarm worker (Tier 2).

5. **Mandatory Phase 2 `grill-me` Gate, Unified Escalation (`exit 43`), & `[BTW]` Protocol**:
   - **Phase 2 Mandatory Confirmation & Dynamic Code-Ownership + External Gemini Allocation**: After `.ccg/plan.md` is authored, always run a `grill-me`-style confirmation with the user (`ask_question` in Antigravity, `AskUserQuestion`/chat in Claude Code, chat in Codex) — MUST include:
     1. A dedicated question asking who should write the code at the execution layer (Codex / Claude / Gemini / external Gemini draft + local apply / per-module split) so the user can dynamically adjust ownership per task; AND
     2. A dedicated question asking how to allocate **`gemini-web-bridge` MCP** (`gemini-web` primary, with automatic fallback to official **`gemini-api` CLI** via `ccg_runner.py gemini-exec` / `gemini-review` → `gemini-browser`) for this workflow — e.g. offloading **任务书拆解、Deep Research 调研、长上下文分析、前端/复杂逻辑代码草案、交叉 Review** while the host / Codex / Claude owns disk edits and test verification, or skipping external Gemini offloading for this task.
     Record answers via `ccg_runner.py decide`, and strictly follow the user's chosen allocation in Phase 3 (`3_execute`) and Phase 4 (`4_review`).
   - **Blocking Escalation (`exit 43` / `[DECISION]`)**: Across Antigravity/Swarm, Claude CLI, and Codex CLI, any requirement ambiguity, architecture choice, destructive change, or multi-path blocking error MUST pause and escalate to the user. When `ccg_runner.py` exits with **`43`** (`needs_user_decision: true`), ask the user, run `ccg_runner.py decide`, and resume the exact CLI session losslessly via `--resume-session`.
   - **Non-blocking `[BTW]` & Mid-run Interjection**: Report minor warnings/assumptions/auto-downgrades as brief `[BTW]` updates without stalling; whenever the user interjects mid-run with new constraints, persist them via `ccg_runner.py decide --btw --note "..."` into `.ccg/decisions.md` (auto-injected into subsequent CLI runs) and sync active Swarm workers.
   - **Language Policy**: Prompts sent to `claude-exec` / `codex-exec` may be in English, but ALL user-facing outputs (`.ccg/plan.md`, confirmation questions & options, `[BTW]` reports, `<CCG_DECISION>`/`<CCG_BTW>` text, summaries, and final deliverables) MUST be in Simplified Chinese (简体中文).

6. **Optional Claude Code CLI Infrastructure Information Isolation Guard (`CCG_CLAUDE_ISOLATION_GUARD=off|on`, OFF by default, `exit 44`)**:
   - **Default (`off`)**: Disabled by default. Enable globally via `CCG_CLAUDE_ISOLATION_GUARD=on` (with optional custom regex file `CCG_ISOLATION_PATTERNS_FILE`), or enable explicitly per workflow/call via `--isolate-claude` on `route` / `init` (which always takes effect).
   - **Behavior When Enabled**: Prevents non-loopback IP addresses, SSH/SCP targets, `.cn` domains, and domestic cloud/infrastructure identifiers from being sent to `claude-exec` (`route --goal "..."` routes Lead away from `claude-cli`; `claude-exec` blocks with **`exit 44`**). Gemini or the non-Claude host handles those operations directly (`gemini-exec`, `gemini-review`, and Codex CLI are unaffected). For pure de-identified architectural questions, strip all IP/server/infrastructure tokens and consult via `claude-exec --sanitized-consult --sandbox read-only --workdir /tmp` (note: `--sanitized-consult` is incompatible with `--add-dir` and always exits `44`).

7. **Optional Codex CLI Personal-Account Guard (`CCG_CODEX_ACCOUNT_GUARD=off|personal`, OFF by default)**:
   - **Default (`off`)**: Disabled by default (account emails in `route`/`doctor` output are masked by default unless `CCG_SHOW_EMAIL=1`).
   - **Behavior When Enabled (`CCG_CODEX_ACCOUNT_GUARD=personal`)**: Before invoking Codex CLI (`codex-exec` / `codex-review`), `ccg_runner.py` checks `${CODEX_HOME:-~/.codex}/auth.json` to ensure a personal workspace plan (`plus` / `pro` / `free`) with no `business` / `team` / `enterprise` / `edu` workspace token residue, and optionally matches `CCG_CODEX_ALLOWED_EMAILS` or `CCG_CODEX_POLICY_FILE` (default `${CODEX_HOME:-~/.codex}/ccg_personal_policy.json`). Any non-personal workspace or mismatch automatically blocks Codex CLI and downgrades to the fallback engine (`swarm-neon`, `gemini-api`, or `host`).
