## CCG Workflow (`/ccg`) — Claude Code Continuity & Execution Rule

- **Skill & Runner Location**:
  - Skill entry: `${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/ccg}/SKILL.md` and `${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/ccg}/references/harness-claude-code.md` (when installed as a plugin, `/ccg-workflow:ccg` or `/ccg` automatically sets `${CLAUDE_SKILL_DIR}`).
  - Runner: `RUNNER="${CCG_RUNNER:-${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/ccg}/scripts/ccg_runner.py}"`. Always pass `--harness claude-code` to `route`, `init`, `resume`, `codex-exec`, `codex-review`, `gemini-exec`, and `gemini-review`.
- **Host-as-Lead Topology**:
  - In Claude Code, the host session itself is the Lead Architect (`architect_lead.engine == "host"` — do not invoke `claude-exec` recursively).
  - Dispatch backend implementation and Phase 4 cross-review via `python3 "$RUNNER" codex-exec` / `codex-review` (never call `codex` directly). On exit code `42` (`quota_exhausted: true`), follow `fallback_engine` (`"gemini-api"` via `gemini-exec`/`gemini-review`, or `"host"` directly) using `fallback_prompt_file`.
- **Checkpoint Resume**:
  - When the user says `"继续"`, `"继续工作流"`, `"resume"`, or invokes `/ccg` with an `in_progress` `<workdir>/.ccg/workflow_state.json`, run `python3 "$RUNNER" resume --harness claude-code --workdir "<workdir>" --new-lead-model host` and continue from `current_phase`.
- **Mandatory `grill-me` Gate, Escalation (`exit 43`), & `[BTW]` Protocol**:
  - After writing `.ccg/plan.md`, pause before Phase 3 to ask confirmation questions (including execution-layer code ownership & optional external Gemini offloading) via `AskUserQuestion` or chat, record answers with `python3 "$RUNNER" decide --workdir "<workdir>" --source "phase2-grill-me" --external-gemini "<off|review_only|all>" --answer-json '<json>'`, and re-run `python3 "$RUNNER" route --harness claude-code --workdir "<workdir>"` before dispatching Phase 3/4 tasks.
  - When a sub-CLI exits `43` (`<CCG_DECISION>`), ask the user, run `ccg_runner.py decide`, and resume via `--resume-session`. Persist mid-run user constraints via `ccg_runner.py decide --btw --note "..."`.
  - Keep all user-facing outputs (`.ccg/plan.md`, questions, `[BTW]` notes, summaries) in **Simplified Chinese (简体中文)**.
