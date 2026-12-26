# Harness Guide: Codex (`--harness codex`)

When `$ccg` (personal skill) or `$ccg-workflow:ccg` (marketplace plugin) runs inside **OpenAI Codex CLI / Codex App**, Codex itself is the host environment (`host`). Antigravity-only primitives (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`) do not exist in Codex and **must be skipped**.

---

## 1. Runner Location, Harness Flag & Sandbox Network Access

Resolve `RUNNER` relative to `SKILL.md` (`<dir of SKILL.md>/scripts/ccg_runner.py`), with `CCG_RUNNER` override:

```bash
# Personal skill default (~/.agents/skills/ccg) or plugin directory (<plugin_root>/skills/ccg):
RUNNER="${CCG_RUNNER:-$HOME/.agents/skills/ccg/scripts/ccg_runner.py}"
```
*(Legacy Codex skills directory: `${CODEX_HOME:-$HOME/.codex}/skills/ccg/scripts/ccg_runner.py`.)*

- Always pass `--harness codex` to `route`, `init`, `config`, `doctor`, `resume`, `decide`, `checkpoint`, `claude-exec`, `codex-exec`, `codex-review`, `gemini-exec`, and `gemini-review` (or export `CCG_HARNESS=codex`).
- Always pass `--role-policy required` to `init` so the runner enforces the user's Stage 1 & Stage 2 role choices.
- Do **not** pass `--swarm-models-json` (ignored with a warning in non-Antigravity harnesses).
- **Codex Sandbox Network Note**: Codex's default `workspace-write` sandbox may disable outbound network access (`CODEX_SANDBOX_NETWORK_DISABLED=1`), causing child `claude-exec`, `gemini-exec`, or `gemini-review` calls to fail when reaching external APIs. Launch Codex with `-c sandbox_workspace_write.network_access=true` for cross-CLI delegation/review; otherwise the workflow degrades gracefully to the Codex `host`.

---

## 2. Default Execution & Failover Topology (`codex`)

| Role | Recommended Primary | Fallback 1 | Fallback 2 | How to Execute |
| :--- | :--- | :--- | :--- | :--- |
| **`planning`** | **`claude-cli`** (`ccg_runner.py claude-exec --role planning`, when local Claude CLI is ready) | **`host`** (Codex itself, `effort: null`) | — | Confirm Stage 1 `planning` first; on `exit 42` / network block (preserving `role_assignments`), Codex `host` authors `.ccg/plan.md`. |
| **`implementation`** | **`host`** (Codex itself, `effort: null`) | — | — | Codex `host` implements directly within assigned `scope` paths (do not spawn `codex-exec` recursively). |
| **`review`** | **`claude-cli`** (`claude-exec --role review --sandbox read-only`) | **`gemini-api`** (`gemini-review --role review --as-primary`, **only** when authorized `review_only` / `all`) | **`host`** (Codex self-audit) | Cross-model Phase 4 audit promoted atomically to `.ccg/reviews/latest.md`. |
| **`implementation.*` / `docs`** | **`host`** or **`gemini-api`** (draft + host apply when authorized `all`) | **`host`** (Codex itself) | — | Execute across strictly non-overlapping write scopes. |

> **External Gemini Default-Off & Tightening (`decide --external-gemini` & `CCG_ALLOW_EXTERNAL_GEMINI`)**: New `init` workflows default `external_gemini_policy` to `"off"`. `gemini-api` is used **only** when explicitly authorized (`review_only` or `all`) by the user, and `CCG_ALLOW_EXTERNAL_GEMINI` can only **restrict** — never override — a recorded `off` or `review_only` decision.
>
> **Recursive-Host Warning**: Because the host is already Codex, do **not** spawn `ccg_runner.py codex-exec` recursively (emits `warnings: ["recursive_host_invocation"]`).

---

## 3. Step-by-Step Workflow in Codex

### Step 0: Check State, Initialize & Stage 1 Role Selection

```bash
python3 "$RUNNER" status --workdir "<workdir>"
python3 "$RUNNER" route --harness codex --workdir "<workdir>"
```

Branch strictly on `status`:
- **If `"status": "waiting_user"`**: do **NOT** run `init` (exits `1` `active_workflow`)! Read `pending_decisions`, ask the user in chat, run `ccg_runner.py decide` (`--decision-id <id>` when >1 pending, `--confirm-recommended` on empty confirmations), and resume once `pending_ids` is empty.
- **If `"status": "in_progress"`**:
  ```bash
  python3 "$RUNNER" resume --harness codex --workdir "<workdir>" --new-lead-model "<architect_lead.selected>" --reason "codex_resume"
  ```
- **Only when `NO_ACTIVE_CCG_WORKFLOW` (or previous workflow is `"completed"`)**: write the verbatim goal to a file and initialize (archives old workflow artifacts to `.ccg/runs/<old-id>/`, preserves `.ccg/preferences.md`, writes `.ccg/goal.md`, defaults `external_gemini_policy` to `"off"`, and moves prior roles to `previous` for display only):
  ```bash
  python3 "$RUNNER" init --harness codex --workdir "<workdir>" --role-policy required --lead-model "<architect_lead.selected>" --goal-file "<goal-file>"
  ```
- **Stage 1 Role Selection (before planning)**: Ask **only** `planning` in chat (or **only** `review` on pure read-only audits). Skip asking if the user already specified it — map shorthands (`6.2sol` → `gpt-6.2-sol`, `6.3astra` → `gpt-6.3-astra`, etc.) to full IDs, echo in one line, and record via `decide --roles-file`.

### Step 1 & 1.5: `.ccg/plan.md` & Stage 2 Per-Role `grill-me` Gate

1. **If Stage 1 `planning` uses `claude-cli`**:
   Save the planning prompt (see [templates.md](./templates.md); do not embed role-allocation questions in it) to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and run (under `--claude-policy redact`, sync `english prepare|commit` first and omit `--sandbox` or use `--sandbox read-only`, then write Claude's plan text to `.ccg/plan.md`):
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 2_plan
   python3 "$RUNNER" claude-exec \
     --harness codex \
     --workdir "<workdir>" \
     --role planning \
     --task-id "arch-plan" \
     --sandbox workspace-write \
     --prompt-file "<workdir>/.ccg/tasks/arch-plan_prompt.txt"
   ```
   - **On `exit 42`**: Emit a one-line `[BTW]` notice (`role_assignments` preserved), read `fallback_prompt_file`, and author `.ccg/plan.md` on the Codex `host`.
   - **On `exit 44`**: Fix conflicting flags on `CORRECT_ARGUMENTS_AND_RETRY`, or author `.ccg/plan.md` on Codex `host` under isolation.
   - **On `exit 45`**: Never trigger `exit 42` fallback — follow `action` (`UPDATE_ENGLISH_BRIEF_AND_RETRY`, `USE_READ_ONLY_OR_DISABLE_REDACTION`, `START_NEW_CLAUDE_SESSION`, `REVIEW_REDACTION_STATE`).
   - **On `exit 1` with `CHECK_MODEL_OR_EFFORT`**: Invalid model/effort — fix with the user, do not fail over.
2. **If Stage 1 `planning` uses `host`**: Explore `<workdir>` directly on Codex `host` and write `.ccg/plan.md` (`checkpoint --phase 2_plan`).
3. **Mandatory Stage 2 Per-Role Selection & `grill-me` Gate**:
   - Summarize key trade-offs and uncertainties, then ask in chat:
     - **One question per applicable role** (`implementation`, `review`, optional `docs`) combining **engine/model + effort + non-overlapping scope** (2–3 combos + `Other`; warn once on same-model self-review without blocking);
     - **One separate question for external Gemini** (`off` [default] | `review_only` | `all`; skip on pure local read-only audits).
   - Map shorthands to full IDs, echo in one line, record via `decide`, and **re-run `route`**:
     ```bash
     python3 "$RUNNER" decide \
       --harness codex \
       --workdir "<workdir>" \
       --source "phase2-grill-me" \
       --external-gemini "<off|review_only|all>" \
       --answer-file "<workdir>/.ccg/decisions/phase2_answers.json" \
       --roles-file "<workdir>/.ccg/decisions/stage2_roles.json"
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 3_execute --note "Stage 2 roles & plan confirmed"
     python3 "$RUNNER" route --harness codex --workdir "<workdir>"
     ```

### Step 2: Phase 3 Execution, `<CCG_DECISION>` & Notes

1. **Implementation (`host` or assigned engine)**: Implement and test strictly within assigned `scope` paths, then record `checkpoint --workdir "<workdir>" --subtask "<task-id>:done:host:<1-line summary>"`.
2. **Authorized `gemini-api` Drafting (`external_gemini_policy == "all"`)**: Run `gemini-exec --harness codex --workdir "<workdir>" --role "<authorized-role>" --task-id "<task-id>" --prompt-file ...`, review `report_path`, apply & test on Codex `host`, and update `checkpoint --subtask`.
3. **Escalation & Notes**: Resolve `exit 43` via `decide` (`--decision-id <id>` when >1 pending) + `--resume-session` (preserving `--role` and `--sandbox`). Persist binding mid-run user constraints via `decide --workdir "<workdir>" --note "<constraint>"` (`.ccg/decisions.md`); `<CCG_BTW>` and `decide --btw` write only to `.ccg/notes.md`.

### Step 3: Phase 4 Cross-Review & `5_done` Completion Gate

1. Run `python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 4_review`, then execute the Stage 2 `review` assignment:
   - **`claude-cli`**:
     ```bash
     python3 "$RUNNER" claude-exec \
       --harness codex \
       --workdir "<workdir>" \
       --role review \
       --task-id "cross-review" \
       --sandbox read-only \
       --prompt-file "<workdir>/.ccg/tasks/cross-review_prompt.txt"
     ```
     Verify the generated task report (`report_path`, which carries `- **Exit Code**: \`0\`` and `Verdict: APPROVE` / `Verdict: REQUEST_CHANGES`), then promote it atomically via:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --promote-review "<report_path>"
     ```
   - **`gemini-api`** (when assigned or on `exit 42` fallback with `review_only` / `all` authorization):
     ```bash
     python3 "$RUNNER" gemini-review --harness codex --workdir "<workdir>" --role review --mode uncommitted --as-primary
     ```
   - **`host`** (when assigned or on `exit 42` fallback with external Gemini `off`): write the audit with `- **Exit Code**: 0` and a standalone `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES` outside code fences to `<workdir>/.ccg/reviews/host_review.md`, and promote it via `checkpoint --promote-review "<workdir>/.ccg/reviews/host_review.md"`.
2. Resolve every Critical and Major finding (reusing `implementation` without re-asking), re-run tests, and pass the completion gate (auto-sets `status="completed"`, or exits `2` `completion_blocked` if blockers remain):
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --note "Cross-review & tests passed"
   ```

---

## 4. Language & Optional Guards

- **Simplified Chinese User Deliverables**: All user-facing outputs (`.ccg/plan.md`, confirmation questions, one-line role echoes, `[BTW]` notes, review summaries, and final responses) **must be in Simplified Chinese (简体中文)**.
- **Optional Guards (OFF by default)**: `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`, `exit 44` / `exit 45`) and `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) default to `off`. Under `redact`, sync `.ccg/goal.en.md` & `.ccg/decisions.en.md` via `english prepare|commit` first, note that `--role planning` runs read-only, and workspace files on disk remain unredacted (`workspace_files: "unprotected"`).
