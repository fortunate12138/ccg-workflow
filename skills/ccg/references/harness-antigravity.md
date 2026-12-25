# Harness Guide: Antigravity (`--harness antigravity`)

This document summarizes the Antigravity-native execution topology for `/ccg`. Full operational details remain in the main [SKILL.md](../SKILL.md) body (Step 0 through Step 3).

## 1. Discovery & Runner Path

- **Detection**: Selected when `ANTIGRAVITY_AGENT` or `ANTIGRAVITY_CONVERSATION_ID` is present, when `--harness antigravity` / `CCG_HARNESS=antigravity` is passed, or as the default fallback (`reason="default"`).
- **Runner Path**:
  ```bash
  RUNNER="${CCG_RUNNER:-$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/scripts/ccg_runner.py}"
  ```
  *(Windows PowerShell: `$env:USERPROFILE\.gemini\config\plugins\ccg-workflow\skills\ccg\scripts\ccg_runner.py`)*

## 2. Role & 3-Tier Failover Topology

| Role | Tier 1 (Primary) | Tier 2 (Fallback 1) | Tier 3 (Fallback 2) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **`architect_lead`** | `claude-cli` (`ccg_runner.py claude-exec`) | `swarm-opus` (`claude-opus-5-5-high` Swarm `architect` worker) | `carbon` (`gemini-4-carbon-high` via `swarm{action:"model"}` or main session) | Strictly prefer Tier 1 local `claude-cli` for planning, second review, and offload fallback; Tier 2 built-in Opus 5.5 is used ONLY on `exit 42` / `route` Tier 2 |
| **`backend_and_review`** | `codex-cli` (`codex-exec` / `codex-review`) | `swarm-neon` (`gemini-4-neon-high` Swarm worker) | — | Automatic failover on `exit 42` (`fallback_engine="swarm-neon"`) using `fallback_prompt_file` |
| **`frontend_and_context`** | `carbon` (`gemini-4-carbon-high` / `invoke_subagent`) | `helium` (`gemini-helium-high`) | — | Parallel UI & multimodal tasks on strictly disjoint files |

## 3. Antigravity-Specific Primitives

- **Zero-Research Fast Handoff**: On `Orchestrator` / `Carbon` in Plan Mode, run only `swarm{action:"models", all:true}` + `ccg_runner.py status` / `route` and call `exit_plan_mode` immediately so Tier 1 (`claude-cli`) or Tier 2 (`swarm-opus`) owns discovery and `.ccg/plan.md` authoring (see [SKILL.md — CRITICAL section](../SKILL.md)).
- **Swarm Lifecycle**: Whenever spawning Swarm workers (`architect`, `backend-neon`, `reviewer-neon`, `frontend`), always add the `monitor` worker (`swarm_monitor` skill) in the same turn and emit `open_board` on its own line. Switch exhausted workers in-place via `swarm{action:"model", ...}` rather than `kill` + `add`.
- **Human-in-the-Loop (`ask_question`)**: Use Antigravity's `ask_question` tool for the mandatory Phase 2 `grill-me` gate and for any `exit 43` (`<CCG_DECISION>`) or `@coordinator [DECISION]` runtime escalations, persisting answers via `ccg_runner.py decide`.
- **Language & Guards**: User-facing outputs must be in **Simplified Chinese (简体中文)**. Both `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`, per-call `--claude-policy off|on|redact|isolate`) and `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) default to `off`.
  - **`exit 44` vs `exit 45`**: `exit 44` handles infrastructure isolation (`on` / `--isolate-claude` → hand off to Carbon, skipping all Claude engines) or argument conflicts (`CORRECT_ARGUMENTS_AND_RETRY`); `exit 45` handles prompt-only `redact` guards (`UPDATE_ENGLISH_BRIEF_AND_RETRY` via `ccg_runner.py english prepare|commit`, `USE_READ_ONLY_OR_DISABLE_REDACTION` when write mode has prompt replacements, `START_NEW_CLAUDE_SESSION` on `vault_generation_changed`, or `REVIEW_REDACTION_STATE`) and **never** triggers `exit 42` failover. Open-source `redact` protects prompts only (`redaction.workspace_files == "unprotected"`).
