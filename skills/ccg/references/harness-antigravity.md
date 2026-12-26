# Harness Guide: Antigravity (`--harness antigravity`)

This document summarizes the Antigravity-native execution topology for `/ccg`. Full operational details remain in the main [SKILL.md](../SKILL.md) body (Step 0 through Step 3).

## 1. Discovery & Runner Path

- **Detection**: Selected when `ANTIGRAVITY_AGENT` or `ANTIGRAVITY_CONVERSATION_ID` is present, when `--harness antigravity` / `CCG_HARNESS=antigravity` is passed, or as the default fallback (`reason="default"`).
- **Runner Path**:
  ```bash
  RUNNER="${CCG_RUNNER:-$HOME/.gemini/config/plugins/ccg-workflow/skills/ccg/scripts/ccg_runner.py}"
  ```
  *(Windows PowerShell: `$env:USERPROFILE\.gemini\config\plugins\ccg-workflow\skills\ccg\scripts\ccg_runner.py`)*

## 2. Default Role Priority & 3-Tier Failover Topology

*(Actual role engines, models, efforts, and scopes are chosen by the user in Stage 1 & Stage 2 and recorded via `decide --roles-file`; `exit 42` failover preserves `role_assignments` and restores the user's choice once cooldown clears.)*

| Role | Tier 1 (Primary) | Tier 2 (Fallback 1) | Tier 3 (Fallback 2) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **`planning` / 2nd Review** | `claude-cli` (`ccg_runner.py claude-exec --role planning`) | `swarm-opus` (`claude-opus-5-5-high` Swarm `architect` worker) | `carbon` (`gemini-4-carbon-high` via `swarm{action:"model"}` or main session) | Strictly prefer Tier 1 local `claude-cli` when available; Tier 2 built-in Opus 5.5 is used ONLY when chosen by user or on `exit 42` / `route` Tier 2 |
| **`implementation` / `review`** | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra` via `codex-exec` / `codex-review`) | `swarm-neon` (`gemini-4-neon-high` Swarm worker) | — | Automatic failover on `exit 42` (`fallback_engine="swarm-neon"`) with a `[BTW]` notice; invalid model/effort exits `1` (`CHECK_MODEL_OR_EFFORT`) without fallback |
| **`implementation.*` / `docs`** | `carbon` (`gemini-4-carbon-high` / `invoke_subagent`) | `helium` (`gemini-helium-high`) | — | Parallel UI, context & doc tasks on strictly non-overlapping write scopes |

## 3. Antigravity-Specific Primitives

- **Zero-Research Fast Handoff & Two-Stage Role Selection**:
  - In Plan Mode on `Orchestrator` / `Carbon`, run only `swarm{action:"models", all:true}` + `ccg_runner.py status` / `route` and call `exit_plan_mode` immediately without reading project source code or running tests.
  - Initialize with `ccg_runner.py init --harness antigravity --role-policy required --goal-file ...` (archives prior run artifacts into `.ccg/runs/<old-id>/` and defaults `external_gemini_policy` to `"off"`).
  - **Stage 1 (before planning)**: Ask only `planning` via `ask_question` (or only `review` on pure read-only audits; skip asking if already specified by the user — map shorthands to full IDs, echo in one line, and record via `decide --roles-file`).
  - **Stage 2 (Step 1.5, after `.ccg/plan.md`)**: Ask one `ask_question` item per applicable role (`implementation`, `review`, optional `docs`) combining model + effort + disjoint scope, plus a separate question for `--external-gemini off|review_only|all`.
- **Swarm Lifecycle & Review Promotion**: Always spawn `monitor` (`swarm_monitor` skill) alongside Swarm workers and emit `open_board` on its own line; switch exhausted workers via `swarm{action:"model", ...}` rather than `kill` + `add`. Have `reviewer-neon` write its report (with `- **Exit Code**: 0` and `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES`) to a candidate file first, then promote it via `ccg_runner.py checkpoint --promote-review <file>`, and close with `ccg_runner.py checkpoint --phase 5_done`.
- **Escalation, Notes & Guards**: Pass `--decision-id <id>` to `decide` when multiple pending decisions exist (`--confirm-recommended` for empty confirmations). Binding mid-run user constraints use `decide --note "..."` (`.ccg/decisions.md`), while `<CCG_BTW>` and `decide --btw` go to `.ccg/notes.md`. User-facing outputs must be in **Simplified Chinese (简体中文)**. Both `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`) and `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) default to `off` (`redact` is prompt-only, `workspace_files: "unprotected"`, and forces `--role planning` to read-only).
