# Harness Guide: Codex (`--harness codex`)

When `$ccg` (personal skill) or `$ccg-workflow:ccg` (marketplace plugin) runs inside **OpenAI Codex CLI / Codex App**, Codex itself is the host environment (`host`). Antigravity-only primitives (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`) do not exist in Codex and **must be skipped**.

---

## 1. Runner Location, Harness Flag & Sandbox Network Access

When Codex loads this skill, it provides the path to `SKILL.md`. Resolve `RUNNER` relative to that directory (`<dir of SKILL.md>/scripts/ccg_runner.py`), with `CCG_RUNNER` override:

```bash
# Personal skill default (~/.agents/skills/ccg) or plugin directory (<plugin_root>/skills/ccg):
RUNNER="${CCG_RUNNER:-$HOME/.agents/skills/ccg/scripts/ccg_runner.py}"
```
*(If installed into the legacy Codex skills directory, use `${CODEX_HOME:-$HOME/.codex}/skills/ccg/scripts/ccg_runner.py`.)*

- Always pass `--harness codex` to `route`, `init`, `config`, `doctor`, `resume`, `claude-exec`, `codex-exec`, `codex-review`, `gemini-exec`, and `gemini-review` (or export `CCG_HARNESS=codex`; `CODEX_THREAD_ID` / `CODEX_SANDBOX` / `CODEX_CI` is also auto-detected, and `init` persists `"harness": "codex"` into `.ccg/workflow_state.json`).
- Do **not** pass `--swarm-models-json` (ignored with a warning in non-Antigravity harnesses).
- **Codex Sandbox Network Note**: Codex's default `workspace-write` sandbox may disable outbound network access (`CODEX_SANDBOX_NETWORK_DISABLED=1`), which will cause child `claude-exec`, `gemini-exec`, or `gemini-review` calls to fail when reaching external APIs. Launch Codex with outbound sandbox network enabled (for example `-c sandbox_workspace_write.network_access=true`) if you want cross-CLI delegation/review; if outbound network is restricted, the workflow degrades gracefully to the Codex `host` itself.

---

## 2. Execution & Failover Topology (`codex`)

| Role | Primary Engine | Fallback 1 | Fallback 2 | How to Execute |
| :--- | :--- | :--- | :--- | :--- |
| **`architect_lead`** | **`claude-cli`** (`ccg_runner.py claude-exec`, when local Claude Code CLI is ready) | **`host`** (Codex itself) | — | If `route` selects `claude-cli`, delegate Phase 1–2 planning to `claude-exec`; on `exit 42` / network block (or if `claude-cli` is not installed/authenticated), Codex `host` authors `.ccg/plan.md` directly. |
| **`backend_and_review` (Coding)** | **`host`** (Codex itself) | — | — | Codex `host` implements backend/systems tasks directly within owned file boundaries. |
| **`backend_and_review` (Review)** | **`claude-cli`** (`claude-exec --sandbox read-only`) | **`gemini-api`** (`gemini-review --as-primary`, when `GEMINI_API_KEY` is configured and external Gemini is allowed) | **`host`** (Codex self-audit) | Cross-model Phase 4 diff review prefers Claude CLI, then Gemini API CLI, then Codex `host` audit written to `.ccg/reviews/latest.md`. |
| **`frontend_and_context`** | **`gemini-api`** (`gemini-exec`, when `GEMINI_API_KEY` is configured and external Gemini is allowed) | **`host`** (Codex itself) | — | Read-only UI/long-context drafts via `gemini-exec` (inspect returned JSON `report_path`, apply & test on disk on Codex `host`, and update `checkpoint --subtask`), or implement directly on `host`. |

> **External Gemini Authorization (`CCG_ALLOW_EXTERNAL_GEMINI` & `--external-gemini`)**: Routing or fallback to `gemini-api` respects the user's Phase 2 `grill-me` authorization (`off` | `review_only` | `all`) and `CCG_ALLOW_EXTERNAL_GEMINI` (unset = follow Phase 2 decision; `0`/`off`/`false` = disable completely; `review_only` = allow `gemini-review` only; `1`/`on`/`true`/`all` = allow both `gemini-exec` and `gemini-review`).
>
> **Recursive-Host Warning**: Because the host is already Codex, do **not** spawn `ccg_runner.py codex-exec` from inside a Codex host session (doing so emits `warnings: ["recursive_host_invocation"]`). Execute backend tasks directly in the host session. When `ccg_runner.py` launches `claude-exec`, it automatically sets `CCG_HARNESS=claude-code` in the child environment so nested invocations never misdetect the parent's `CODEX_*` markers.

---

## 3. Step-by-Step Workflow in Codex

### Step 0: Check State & Route

```bash
python3 "$RUNNER" status --workdir "<workdir>"
python3 "$RUNNER" route --harness codex --workdir "<workdir>"
```

Branch strictly on the `status` result:
- **If `"status": "waiting_user"`** (paused on an earlier `exit 43` `<CCG_DECISION>`): do **NOT** run `init`! Read `<workdir>/.ccg/decisions/pending.json`, ask the user the pending questions in chat, run `python3 "$RUNNER" decide --workdir "<workdir>" --answer-json '<user_answers_json>'`, and resume the paused CLI session using the returned `resume_prompt_file` + `--resume-session` (or continue from `current_phase` on the Codex host).
- **If `"status": "in_progress"`**: resume from `current_phase` without redoing completed subtasks:
  ```bash
  python3 "$RUNNER" resume --harness codex --workdir "<workdir>" --new-lead-model "<architect_lead.selected>" --reason "codex_resume"
  ```
- **Only when `NO_ACTIVE_CCG_WORKFLOW` (or a previous workflow is already `"completed"` and a new goal starts)**: initialize the workflow:
  ```bash
  python3 "$RUNNER" init --harness codex --workdir "<workdir>" --lead-model "<architect_lead.selected>" --goal "<concise user goal>"
  ```

### Step 1 & 1.5: Architecture Plan (`.ccg/plan.md`) & Mandatory `grill-me` Confirmation

1. **If `architect_lead.engine == "claude-cli"`**:
   Write the Phase 1–2 prompt (see [templates.md](./templates.md)) to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and run:
   ```bash
   python3 "$RUNNER" claude-exec \
     --harness codex \
     --workdir "<workdir>" \
     --task-id "arch-plan" \
     --sandbox workspace-write \
     --effort high \
     --prompt-file "<workdir>/.ccg/tasks/arch-plan_prompt.txt"
   ```
   *(Pass repeatable `--add-dir <dir>` if `claude-exec` needs cross-directory access to an external directory or sibling repo; added dirs are persisted per session for `--resume-session` and cannot be combined with `--sanitized-consult`, which exits `44`. Note that `--add-dir` is strictly read-only only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped` — in default `direct` mode with `--sandbox workspace-write`, Claude CLI can also write to `--add-dir`, flagged via `refs_access: "read-write"` and `direct_add_dir_not_readonly`. If `CCG_CLAUDE_SANDBOX=mapped` is enabled and `claude-exec` runs with file tools only and no Shell/Bash, do not downgrade `claude-cli` — Codex `host` runs shell builds & tests.)*
   - **On `exit 42` (`"quota_exhausted": true`, `fallback_engine == "host"`)**: Read `fallback_prompt_file` and author `<workdir>/.ccg/plan.md` directly on the Codex host without stalling.
   - **On `exit 44`** (only when optional `CCG_CLAUDE_ISOLATION_GUARD=on`, `--isolate-claude`, or `--claude-policy isolate` is active, or when conflicting flags emit `CORRECT_ARGUMENTS_AND_RETRY`): fix conflicting flags if `action == "CORRECT_ARGUMENTS_AND_RETRY"`, otherwise Codex host takes over planning directly.
   - **On `exit 45`** (only when `CCG_CLAUDE_ISOLATION_GUARD=redact` or `--claude-policy redact` is active): do **not** treat as `exit 42` quota failover — follow `action` (`UPDATE_ENGLISH_BRIEF_AND_RETRY` via `ccg_runner.py english prepare|commit`; `USE_READ_ONLY_OR_DISABLE_REDACTION` when write mode has prompt replacements because open-source `redact` leaves workspace files on disk unprotected; `START_NEW_CLAUDE_SESSION` on `vault_generation_changed`; or `REVIEW_REDACTION_STATE`).
   - **On `exit 43` (`"needs_user_decision": true`)**: `claude-exec` emitted the Phase 2 `<CCG_DECISION>` confirmation block (saved in `.ccg/decisions/pending.json` with workflow status `waiting_user`) — present those questions directly to the user in Step 1.5 below!
2. **If `architect_lead.engine == "host"`**:
   Explore `<workdir>` directly on the Codex host and write `<workdir>/.ccg/plan.md` with exact shared interfaces, **strictly disjoint** file ownership, and verification commands.
3. **Mandatory Phase 2 `grill-me` Gate**:
   - Before entering Phase 3, present 2–4 concise multiple-choice confirmation questions to the user in chat (including **execution-layer code ownership** and **optional external Gemini offloading scope**) and wait for the user's reply.
   - Record the user's confirmed answers (passing `--external-gemini <off|review_only|all>` or `"external_gemini_policy": "off"|"review_only"|"all"` in `--answer-json`) and **recompute `route`** so Phase 3 & Phase 4 reflect the confirmed external Gemini scope:
     ```bash
     python3 "$RUNNER" decide --workdir "<workdir>" --source "phase2-grill-me" --external-gemini "<off|review_only|all>" --answer-json '<user_answers_json>'
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 3_execute --note "grill-me confirmed"
     python3 "$RUNNER" route --harness codex --workdir "<workdir>"
     ```
     *(Important: Do **not** rely on the pre-decision Step 0 `route` snapshot after `decide` — re-running `route` ensures `off` or `review_only` policies immediately update `frontend_and_context` and review fallback routing.)*
   - *(If a `claude-exec` session paused with `exit 43` mid-task and needs to continue after the user's answer, resume it via `claude-exec --harness codex --workdir "<workdir>" --task-id "<task_id>" --resume-session "<session_id>" --prompt-file "<resume_prompt_file>"`.)*

### Step 2: Phase 3 Execution & `<CCG_DECISION>` / `<CCG_BTW>` Protocol

1. **Backend Implementation (`host`)**:
   Implement and test backend tasks directly in Codex according to `.ccg/plan.md` owned file boundaries, then record progress:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --subtask "<task-id>:done:host:<1-line summary>"
   ```
2. **Frontend / Context Offloading (`gemini-api` → `host`)**:
   - If the post-`decide` `route` selects `gemini-api` (Phase 2 policy / `CCG_ALLOW_EXTERNAL_GEMINI` is `all` and `gemini-api` is available), draft UI or long-context tasks via:
     ```bash
     python3 "$RUNNER" gemini-exec \
       --harness codex \
       --workdir "<workdir>" \
       --task-id "<task-id>" \
       --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
     ```
     (Omit `--model` so the runner respects `CCG_GEMINI_API_MODEL`, or pass `--model <frontend_and_context.selected>` from `route`.)
     `gemini-exec` **only produces read-only code drafts and patch proposals** (it never edits local workspace files directly) and writes `<task-id>_gemini_report.md`, returning its exact path in the JSON `report_path` field. Read `report_path`, combine the draft with live repository source context to apply edits to the owned files on the Codex host, run real tests/verification, and update the subtask status:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --subtask "<task-id>:done:gemini-api:<1-line summary>"
     ```
   - Otherwise implement directly on the Codex host and record `checkpoint --subtask "<task-id>:done:host:<1-line summary>"`.
3. **Escalation & `[BTW]`**:
   - Whenever a blocking ambiguity or destructive choice arises (or any child `claude-exec` exits `43` with `<CCG_DECISION>`), stop guessing, ask the user in chat with clear options (recommended option first), record the answer via `ccg_runner.py decide`, and resume if applicable.
   - Report non-blocking assumptions/fallbacks as brief `[BTW]` lines; persist mid-run user constraints via `python3 "$RUNNER" decide --workdir "<workdir>" --btw --note "<constraint>"`.

### Step 3: Phase 4 Cross-Review & Completion (`4_review` -> `5_done`)

1. **Dispatch According to Post-`decide` `route` (`backend_and_review.review_engine`, falling back to `backend_and_review.engine` if absent)**:
   If `review_engine` selects `"claude-cli"` (or `claude-cli` is available), run an independent read-only audit against `.ccg/plan.md` (see checklist in [templates.md](./templates.md)):
   ```bash
   python3 "$RUNNER" claude-exec \
     --harness codex \
     --workdir "<workdir>" \
     --task-id "cross-review" \
     --sandbox read-only \
     --effort high \
     --prompt "Audit all uncommitted git diff changes and untracked files against .ccg/plan.md (Contract Alignment, Correctness & Edge Cases, Security & Safety, Scope & Hygiene). Group findings by Critical / Major / Minor with file:line references and end with Verdict: APPROVE or REQUEST_CHANGES."
   ```
   Copy or save the review report to `<workdir>/.ccg/reviews/latest.md` (pass repeatable `--add-dir <dir>` with `--sandbox read-only` when auditing against external read-only reference directories).
2. **Fallback Cross-Review (`gemini-api` → `host`)**:
   - If `review_engine` already selected `"gemini-api"` / `"host"`, or `claude-exec` exits **`42`** (or **`44`**):
     - If `review_engine` / `fallback_engine` is `"gemini-api"` (when `GEMINI_API_KEY` is configured and Phase 2 policy / `CCG_ALLOW_EXTERNAL_GEMINI` is `review_only` or `all`), run:
       ```bash
       python3 "$RUNNER" gemini-review --harness codex --workdir "<workdir>" --mode uncommitted --as-primary
       ```
       *(Note: `gemini-review --mode uncommitted --as-primary` collects tracked `git diff` changes and untracked text files; any binary, oversized, or privacy-skipped untracked files — reported in JSON `skipped_untracked_files` / `skipped_untracked_count` — should be manually verified by the Codex host.)*
     - Otherwise (`fallback_engine == "host"`), audit `git diff` and new files against every contract in `.ccg/plan.md` directly on the Codex host and write findings to `<workdir>/.ccg/reviews/latest.md`.
3. Resolve every Critical and Major finding, re-run tests, and close the workflow:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --status completed --note "Cross-review & tests passed"
   ```

---

## 4. Language & Optional Guards

- **Simplified Chinese User Deliverables**: Internal prompts may be in English, but **all user-facing outputs** (`.ccg/plan.md`, confirmation questions, `[BTW]` notes, review summaries, and final responses) **must be in Simplified Chinese (简体中文)**.
- **Optional Guards (OFF by default)**: `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`, `exit 44` / `exit 45`, per-call `--claude-policy off|on|redact|isolate`) and `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) both default to `off`. When using `redact` with `claude-exec` (e.g., Phase 1 planning or Phase 4 `--sandbox read-only` cross-review), sync English briefs via `ccg_runner.py english prepare|commit` first (Codex itself continues reading the original `.ccg/decisions.md`), and note that open-source `redact` protects prompts only (`workspace_files: "unprotected"`) and hard-stops write mode with `exit 45` (`USE_READ_ONLY_OR_DISABLE_REDACTION`) whenever replacements occur.
