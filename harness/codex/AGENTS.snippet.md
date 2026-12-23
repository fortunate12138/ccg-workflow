## CCG Workflow (`$ccg` / `$ccg-workflow:ccg`) — Codex Continuity & Execution Rule

- **Skill & Runner Location**:
  - Skill entry: `$HOME/.agents/skills/ccg/SKILL.md` (or `<plugin_root>/skills/ccg/SKILL.md` when installed as a Codex plugin; legacy path `${CODEX_HOME:-$HOME/.codex}/skills/ccg/SKILL.md`) plus `references/harness-codex.md`.
  - Runner: `RUNNER="${CCG_RUNNER:-$HOME/.agents/skills/ccg/scripts/ccg_runner.py}"` (or `<loaded SKILL.md dir>/scripts/ccg_runner.py`). Always pass `--harness codex` to `route`, `init`, `resume`, `claude-exec`, `gemini-exec`, and `gemini-review`.
- **Codex-Host Topology**:
  - Lead Architect (`architect_lead`): uses `python3 "$RUNNER" claude-exec` when local Claude Code CLI is available; automatically falls back to Codex `host` on exit code `42` (using `fallback_prompt_file`).
  - Backend implementation runs directly on the Codex `host` (do not invoke `codex-exec` recursively). Phase 4 cross-review runs `claude-exec --sandbox read-only` → `gemini-review --as-primary` → Codex `host` audit into `.ccg/reviews/latest.md`.
- **Checkpoint Resume**:
  - When the user says `"继续"`, `"继续工作流"`, `"resume"`, or invokes `$ccg` with an `in_progress` `<workdir>/.ccg/workflow_state.json`, run `python3 "$RUNNER" resume --harness codex --workdir "<workdir>" --new-lead-model host` and continue from `current_phase`.
- **Mandatory `grill-me` Gate, Escalation (`exit 43`), & `[BTW]` Protocol**:
  - After `.ccg/plan.md` is ready, ask the user the Phase 2 confirmation questions in chat (including execution-layer code ownership & optional external Gemini offloading) before Phase 3, record answers with `python3 "$RUNNER" decide --workdir "<workdir>" --source "phase2-grill-me" --external-gemini "<off|review_only|all>" --answer-json '<json>'`, and re-run `python3 "$RUNNER" route --harness codex --workdir "<workdir>"` before executing Phase 3/4.
  - On exit code `43` (`<CCG_DECISION>`), ask the user in chat, run `ccg_runner.py decide`, and resume via `--resume-session`. Persist mid-run user constraints via `ccg_runner.py decide --btw --note "..."`.
  - Keep all user-facing outputs (`.ccg/plan.md`, questions, `[BTW]` notes, summaries) in **Simplified Chinese (简体中文)**.
