# Harness Guide: Claude Code (`--harness claude-code`)

When `/ccg` (personal skill) or `/ccg-workflow:ccg` (marketplace plugin) runs inside **Claude Code**, the Claude Code session itself acts as the default **Lead Architect (`host`)**. Antigravity-only primitives (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`) do not exist in Claude Code and **must be skipped**.

---

## 1. Runner Location & Harness Flag

Reuse the `RUNNER` variable already resolved at the top of [SKILL.md](../SKILL.md) (`RUNNER="${CCG_RUNNER:-${CLAUDE_SKILL_DIR}/scripts/ccg_runner.py}"`; if `${CLAUDE_SKILL_DIR}` was not expanded by the host, use `<directory of SKILL.md>/scripts/ccg_runner.py`, e.g., `$HOME/.claude/skills/ccg/scripts/ccg_runner.py` for personal skill installs — do not attach shell `:-` default syntax inside the `CLAUDE_SKILL_DIR` brace expression because Claude Code only substitutes exact `${CLAUDE_SKILL_DIR}`).

- Always pass `--harness claude-code` to `route`, `init`, `config`, `doctor`, `resume`, `decide`, `checkpoint`, `codex-exec`, `codex-review`, `gemini-exec`, and `gemini-review` (or export `CCG_HARNESS=claude-code`; `CLAUDECODE=1` / `CLAUDE_CODE_ENTRYPOINT` is also auto-detected, and `init` persists `"harness": "claude-code"` into `.ccg/workflow_state.json`).
- Always pass `--role-policy required` to `init` so the runner enforces the user's Stage 1 & Stage 2 role choices.
- Do **not** pass `--swarm-models-json` (ignored with a warning in non-Antigravity harnesses).

---

## 2. Default Execution & Failover Topology (`claude-code`)

| Role | Recommended Primary | Fallback 1 | Fallback 2 | How to Execute |
| :--- | :--- | :--- | :--- | :--- |
| **`planning`** | **`host`** (Claude Code itself, `effort: null`) | — (`next_fallback_model: null`) | — | Confirm Stage 1 `planning` (unless user already specified it); current Claude Code session explores `<workdir>` and authors `.ccg/plan.md`. |
| **`implementation` / `review`** | **`codex-cli`** (`gpt-6.2-sol` / `gpt-6.3-astra` via `codex-exec` / `codex-review`) | **`gemini-api`** (`gemini-exec` / `gemini-review`, **only** when `GEMINI_API_KEY` is configured AND user authorized `all` / `review_only`) | **`host`** (Claude Code) | Enforce the user's Stage 2 `role_assignments`. On `exit 42`, fail over with a `[BTW]` notice without overwriting `role_assignments` (restoring the user's choice after cooldown). |
| **`implementation.*` / `docs`** | **`host`** or **`gemini-api`** (draft + host apply when authorized `all`) | **`host`** (Claude Code / native Task subagent) | — | Execute across strictly non-overlapping write scopes. |

> **External Gemini Default-Off & Tightening (`decide --external-gemini` & `CCG_ALLOW_EXTERNAL_GEMINI`)**: New `init` workflows default `external_gemini_policy` to `"off"`. Routing or `exit 42` fallback to `gemini-api` is permitted **only** when the user explicitly authorizes `review_only` or `all` in Stage 2, and `CCG_ALLOW_EXTERNAL_GEMINI` can only **restrict** — never override — a recorded `off` or `review_only` decision.
>
> **Recursive-Host Warning**: Do **not** invoke `ccg_runner.py claude-exec` from inside a Claude Code host session — you are already Claude Code! Invoking `claude-exec` inside `claude-code` emits `warnings: ["recursive_host_invocation"]` and wastes tokens.

---

## 3. Step-by-Step Workflow in Claude Code

### Step 0: Check State, Initialize & Stage 1 Role Selection

```bash
python3 "$RUNNER" status --workdir "<workdir>"
python3 "$RUNNER" route --harness claude-code --workdir "<workdir>"
```

Branch strictly on the `status` result:
- **If `"status": "waiting_user"`**: do **NOT** run `init` (exits `1` `active_workflow`)! Read `pending_decisions` (`.ccg/decisions/pending/<id>.json`, mirrored at `.ccg/decisions/pending.json`), ask the user in chat (`AskUserQuestion` if available), run `ccg_runner.py decide` (with `--decision-id <id>` if >1 pending, `--confirm-recommended` for empty confirmations), and once `pending_ids` is empty, resume via `--resume-session` or continue from `current_phase`.
- **If `"status": "in_progress"`**:
  ```bash
  python3 "$RUNNER" resume --harness claude-code --workdir "<workdir>" --new-lead-model host --reason "claude_code_resume"
  ```
- **Only when `NO_ACTIVE_CCG_WORKFLOW` (or previous workflow is `"completed"`)**: write the verbatim goal to a file and initialize (which archives any old workflow files to `.ccg/runs/<old-id>/`, preserves `.ccg/preferences.md`, writes `.ccg/goal.md`, defaults `external_gemini_policy` to `"off"`, and moves old roles to `previous` for display only):
  ```bash
  python3 "$RUNNER" init --harness claude-code --workdir "<workdir>" --role-policy required --lead-model host --goal-file "<goal-file>"
  ```
- **Stage 1 Role Selection (before planning)**: Ask **only** for `planning` (e.g., `(Recommended) 当前 Claude Code 宿主会话 (host) — 负责代码调研与 .ccg/plan.md` vs. `Codex CLI` if user prefers, or ask only `review` on a pure read-only audit). If the user already specified role models/efforts in their initial prompt, map shorthands (`6.2sol` → `gpt-6.2-sol`, `6.3astra` → `gpt-6.3-astra`) to full IDs, echo in one line, and record immediately via `decide --roles-file`!

### Step 1 & 1.5: `.ccg/plan.md` & Stage 2 Per-Role `grill-me` Gate

1. Explore `<workdir>` per Stage 1 `planning` and write `<workdir>/.ccg/plan.md` (see [templates.md](./templates.md)) with shared interfaces, **strictly disjoint** write scopes, and verification commands:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 2_plan --note "plan authored"
   ```
2. **Mandatory Stage 2 Per-Role Selection & `grill-me` Gate**: Summarize key trade-offs and uncertainties, then ask via `AskUserQuestion` or numbered chat options (skipping roles already specified by the user):
   - **One question per applicable role** — `implementation` (or disjoint sub-roles), `review`, and optional `docs` — combining **engine/model + reasoning effort + owned scope** (2–3 curated combos + `Other`; note that `host` uses `"effort": null` and cannot auto-switch the host UI model; warn once on same-model self-review without blocking).
   - **One separate question for external Gemini** (`off` [default] | `review_only` | `all`; skip on pure local read-only audits).
3. Map shorthands to full IDs, echo in one line, record Stage 2 decisions & roles, and **re-run `route`**:
   ```bash
   python3 "$RUNNER" decide \
     --harness claude-code \
     --workdir "<workdir>" \
     --source "phase2-grill-me" \
     --external-gemini "<off|review_only|all>" \
     --answer-file "<workdir>/.ccg/decisions/phase2_answers.json" \
     --roles-file "<workdir>/.ccg/decisions/stage2_roles.json"
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 3_execute --note "Stage 2 roles & plan confirmed"
   python3 "$RUNNER" route --harness claude-code --workdir "<workdir>"
   ```

### Step 2: Phase 3 Execution & `exit 1` / `2` / `42` / `43` Handling

1. **Dispatch According to Confirmed `role_assignments`**:
   - **`codex-cli` assigned to `implementation`**: omit `--model`/`--effort` so the runner binds `user_decision` directly (conflicting flags exit `2` `role_assignment_conflict`; invalid model/effort exits `1` `CHECK_MODEL_OR_EFFORT` without fallback):
     ```bash
     python3 "$RUNNER" codex-exec \
       --harness claude-code \
       --workdir "<workdir>" \
       --role implementation \
       --task-id "<task-id>" \
       --sandbox workspace-write \
       --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
     ```
   - **`host` assigned**: implement and test directly on the Claude Code host within the assigned `scope`, write `<workdir>/.ccg/tasks/<task-id>.md`, and record `checkpoint --subtask "<task-id>:done:host:<1-line summary>"`.
2. **Quota Failover (`exit 42`)**:
   - Emit a one-line `[BTW]` notice (`role_assignments` stays unchanged). Follow `fallback_engine` (`"gemini-api"` via `gemini-exec --harness claude-code --role <authorized-role>` read-only draft + host apply & test when `external_gemini_policy == "all"`, or `"host"` direct implementation) and record `checkpoint --subtask`.
3. **Escalation (`exit 43`), `[BTW]` & Mid-Run Constraints**:
   - `ASK_ROLE_ASSIGNMENTS` (`started: false`): supply `--role` or record the missing role via `decide --roles-file`.
   - `<CCG_DECISION>`: ask user, run `decide` (`--decision-id <id>` when >1 pending), and resume with `codex-exec --harness claude-code --workdir "<workdir>" --role "<role>" --task-id "<task-id>" --resume-session "<thread_id>" --prompt-file "<resume_prompt_file>"`.
   - Binding mid-run user constraints: `decide --workdir "<workdir>" --note "<constraint>"` (writes to `.ccg/decisions.md`). Non-blocking `<CCG_BTW>` and `decide --btw --note "..."` go only to `.ccg/notes.md`.

### Step 3: Phase 4 Cross-Review & `5_done` Completion Gate

1. Run `python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 4_review`, then execute the Stage 2 `review` assignment:
   - **`codex-cli`**: `python3 "$RUNNER" codex-review --harness claude-code --workdir "<workdir>" --role review --mode uncommitted`
   - **`gemini-api`** (or `exit 42` fallback when `review_only` / `all` is authorized): `python3 "$RUNNER" gemini-review --harness claude-code --workdir "<workdir>" --role review --mode uncommitted --as-primary`
   - **`host`** (or `exit 42` fallback when external Gemini is `off`): write a complete review report with `- **Exit Code**: 0` and a standalone `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES` outside code fences to `<workdir>/.ccg/reviews/host_review.md`, then atomically promote it via:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --promote-review "<workdir>/.ccg/reviews/host_review.md"
     ```
2. Check `out_of_scope_changes`, fix any Critical/Major issues (reusing the confirmed `implementation` assignment without re-asking), run real tests, and pass the completion gate (auto-sets `status="completed"`, or exits `2` `completion_blocked` if blockers remain):
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --note "Cross-review & tests passed"
   ```

---

## 4. Language & Optional Guards

- **Simplified Chinese User Deliverables**: All user-facing outputs (`.ccg/plan.md`, questions, one-line role echoes, `[BTW]` notes, review summaries, and final responses) **must be in Simplified Chinese (简体中文)**.
- **Optional Guards (OFF by default)**: `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) and `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`) both default to `off`.
