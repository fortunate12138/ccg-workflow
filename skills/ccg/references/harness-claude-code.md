# Harness Guide: Claude Code (`--harness claude-code`)

When `/ccg` (personal skill) or `/ccg-workflow:ccg` (marketplace plugin) runs inside **Claude Code**, the Claude Code session itself acts as the **Lead Architect (`host`)**. Antigravity-only primitives (`swarm`, `ask_question`, `invoke_subagent`, `exit_plan_mode`, `open_board`) do not exist in Claude Code and **must be skipped**.

---

## 1. Runner Location & Harness Flag

Reuse the `RUNNER` variable already resolved at the top of [SKILL.md](../SKILL.md) (`RUNNER="${CCG_RUNNER:-${CLAUDE_SKILL_DIR}/scripts/ccg_runner.py}"`; if `${CLAUDE_SKILL_DIR}` was not expanded by the host, use `<directory of SKILL.md>/scripts/ccg_runner.py`, e.g., `$HOME/.claude/skills/ccg/scripts/ccg_runner.py` for personal skill installs — do not attach shell `:-` default syntax inside the `CLAUDE_SKILL_DIR` brace expression because Claude Code only substitutes exact `${CLAUDE_SKILL_DIR}`).

- Always pass `--harness claude-code` to `route`, `init`, `config`, `doctor`, `resume`, `codex-exec`, `codex-review`, `gemini-exec`, and `gemini-review` (or export `CCG_HARNESS=claude-code`; `CLAUDECODE=1` / `CLAUDE_CODE_ENTRYPOINT` is also auto-detected, and `init` persists `"harness": "claude-code"` into `.ccg/workflow_state.json`).
- Do **not** pass `--swarm-models-json` (in non-Antigravity harnesses Swarm model fields are `null`, `quota_checked=false`, and `--swarm-models-json` is ignored with a warning).

---

## 2. Execution & Failover Topology (`claude-code`)

| Role | Primary Engine | Fallback 1 | Fallback 2 | How to Execute |
| :--- | :--- | :--- | :--- | :--- |
| **`architect_lead`** | **`host`** (Claude Code itself) | — (`next_fallback_model: null`) | — | You (the current Claude Code session) perform Phase 1 discovery, author `.ccg/plan.md`, run the Phase 2 `grill-me` gate, orchestrate Phase 3, and verify Phase 4. |
| **`backend_and_review`** | **`codex-cli`** (`codex-exec` / `codex-review`) | **`gemini-api`** (`gemini-exec` / `gemini-review`, when `GEMINI_API_KEY` is configured and external Gemini is allowed) | **`host`** (Claude Code) | Check `route`'s `backend_and_review.engine` first: if `codex-cli`, call `codex-exec` / `codex-review`; if already routed to `gemini-api` or `host` (or on `exit 42`), execute that engine directly without calling `codex-*`. |
| **`frontend_and_context`** | **`gemini-api`** (`gemini-exec`, when `GEMINI_API_KEY` is configured and external Gemini is allowed) | **`host`** (Claude Code / native Task subagent) | — | Optional read-only code/brief drafting via `gemini-exec` (host reviews `report_path`, writes to disk, runs tests, and updates `checkpoint --subtask`), or implement directly on `host` across disjoint files. |

> **External Gemini Authorization (`CCG_ALLOW_EXTERNAL_GEMINI` & `--external-gemini`)**: Routing or `exit 42` fallback to `gemini-api` honors the user's Phase 2 `grill-me` authorization (`off` | `review_only` | `all`) and `CCG_ALLOW_EXTERNAL_GEMINI` (unset = follow Phase 2 decision; `0`/`off`/`false` = disable completely; `review_only` = allow `gemini-review` only while coding falls back to `host`; `1`/`on`/`true`/`all` = allow both `gemini-exec` and `gemini-review`).
>
> **Recursive-Host Warning**: Do **not** invoke `ccg_runner.py claude-exec` from inside a Claude Code host session — you are already Claude Code! Invoking `claude-exec` inside `claude-code` emits `warnings: ["recursive_host_invocation"]` and wastes tokens. (`ccg_runner.py` also injects `CCG_HARNESS=codex` when spawning `codex-exec`/`codex-review` so child processes never misdetect the parent's `CLAUDECODE=1` environment.)

---

## 3. Step-by-Step Workflow in Claude Code

### Step 0: Check State & Route

```bash
python3 "$RUNNER" status --workdir "<workdir>"
python3 "$RUNNER" route --harness claude-code --workdir "<workdir>"
```

Branch strictly on the `status` result:
- **If `"status": "waiting_user"`** (paused on an earlier `exit 43` decision): do **NOT** run `init`! Read `<workdir>/.ccg/decisions/pending.json`, ask the user the pending questions in chat (`AskUserQuestion` if available), run `python3 "$RUNNER" decide --workdir "<workdir>" --answer-json '<user_answers_json>'`, and resume the paused CLI session using the returned `resume_prompt_file` + `--resume-session` (or continue from `current_phase` on the host).
- **If `"status": "in_progress"`**: resume from `current_phase` without redoing completed subtasks:
  ```bash
  python3 "$RUNNER" resume --harness claude-code --workdir "<workdir>" --new-lead-model host --reason "claude_code_resume"
  ```
- **Only when `NO_ACTIVE_CCG_WORKFLOW` (or a previous workflow is already `"completed"` and a new goal starts)**: initialize the workflow:
  ```bash
  python3 "$RUNNER" init --harness claude-code --workdir "<workdir>" --lead-model host --goal "<concise user goal>"
  ```

### Step 1 & 1.5: Architecture Plan (`.ccg/plan.md`) & Mandatory `grill-me` Confirmation

1. Explore `<workdir>` directly as Lead Architect and write `<workdir>/.ccg/plan.md` using the structure in [templates.md](./templates.md) (exact shared interfaces + **strictly disjoint** owned file lists per subtask + verification commands).
2. Update checkpoint to Phase 2:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 2_plan --note "plan authored on claude-code host"
   ```
3. **Mandatory Phase 2 `grill-me` Gate**: Before editing application code, ask the user 2–4 concise multiple-choice confirmation questions in chat (use Claude Code's `AskUserQuestion` tool if available in your toolset; otherwise present clear numbered options in chat and wait for the user's reply). Always include:
   - **Execution-layer code ownership** (default split: backend → Codex CLI, frontend/docs → Gemini API draft or Claude Code host; all Codex; all Claude host; or custom per-module split).
   - **External Gemini (`gemini-api` CLI / `gemini-web-bridge` MCP) offloading scope** (enable for task briefs / research / drafts / extra review & fallback, or disable external Gemini for this run).
4. Persist the user's answers (including the explicit external Gemini policy `off` | `review_only` | `all`) and **recompute `route`** before entering Phase 3:
   ```bash
   python3 "$RUNNER" decide --workdir "<workdir>" --source "phase2-grill-me" --external-gemini "<off|review_only|all>" --answer-json '<user_answers_json>'
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 3_execute --note "grill-me confirmed"
   python3 "$RUNNER" route --harness claude-code --workdir "<workdir>"
   ```
   *(Important: Always re-run `route` after `decide` — do **not** reuse the Step 0 pre-decision `route` output, because if the user declined external Gemini (`off`) or chose `review_only`, `route` updates `backend_and_review` and `frontend_and_context` engines accordingly; you may also pass `"external_gemini_policy": "off"|"review_only"|"all"` inside `--answer-json`.)*

### Step 2: Phase 3 Execution & `exit 42` / `exit 43` Handling

1. **Dispatch According to Post-`decide` `route` (`backend_and_review.engine`)**:
   - **If `route` already selected `"gemini-api"` or `"host"`** (e.g. Codex CLI is not installed, unauthenticated, or in cooldown): skip `codex-exec` and run the `"gemini-api"` or `"host"` branch in item 2 directly!
   - **If `route` selected `"codex-cli"`**: write the scoped prompt (see [templates.md](./templates.md)) to `<workdir>/.ccg/tasks/<task-id>_prompt.txt` and run:
     ```bash
     python3 "$RUNNER" codex-exec \
       --harness claude-code \
       --workdir "<workdir>" \
       --task-id "<task-id>" \
       --sandbox workspace-write \
       --effort xhigh \
       --prompt-file "<workdir>/.ccg/tasks/<task-id>_prompt.txt"
     ```
     *(Never invoke `codex` directly; keep the default `--timeout 3600`.)*

2. **Fallback Execution (`exit 42` `"quota_exhausted": true` or Pre-Routed `gemini-api` / `host`)**:
   When `codex-exec` exits `42`, read `fallback_engine`, `fallback_model`, and `fallback_prompt_file` from its JSON output (note: `gemini-api` for coding is only selected when Phase 2 policy / `CCG_ALLOW_EXTERNAL_GEMINI` allows coding offload, i.e., `all`; under `review_only` or `off`, coding falls straight back to `host`):
   - **`"gemini-api"`**: Run
     ```bash
     python3 "$RUNNER" gemini-exec \
       --harness claude-code \
       --workdir "<workdir>" \
       --task-id "<task-id>" \
       --model "<fallback_model_or_gemini-4-neon>" \
       --prompt-file "<fallback_or_task_prompt_file>"
     ```
     `gemini-exec` **only produces read-only code drafts and patch proposals** (it never edits local workspace files directly) and writes `<task-id>_gemini_report.md`, returning its exact path in the JSON `report_path` field. Read `report_path`, combine the draft with live repository source context to apply edits to the owned files on the Claude Code host, run real tests/verification, and **always** update the subtask status:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --subtask "<task-id>:done:gemini-api:<1-line summary>"
     ```
   - **`"host"`**: Read `<fallback_or_task_prompt_file>`, implement and test the subtask directly on the Claude Code host within the owned file list, save a concise summary to `<workdir>/.ccg/tasks/<task-id>.md`, and record:
     ```bash
     python3 "$RUNNER" checkpoint --workdir "<workdir>" --subtask "<task-id>:done:host:<1-line summary>"
     ```

3. **Handling `exit 43` (`"needs_user_decision": true`, `<CCG_DECISION>`)**:
   When `codex-exec` emits `<CCG_DECISION>{...}</CCG_DECISION>`, `ccg_runner.py` saves `.ccg/decisions/pending.json`, sets workflow status to `waiting_user`, and exits `43`:
   1. Present the `decision.questions` to the user in chat (`AskUserQuestion` if available).
   2. Record the user's answer and generate `resume_prompt_file`:
      ```bash
      python3 "$RUNNER" decide --workdir "<workdir>" --answer-json '<user_answers_json>'
      ```
   3. Resume the exact Codex thread losslessly:
      ```bash
      python3 "$RUNNER" codex-exec \
        --harness claude-code \
        --workdir "<workdir>" \
        --task-id "<task-id>" \
        --resume-session "<thread_id>" \
        --prompt-file "<resume_prompt_file>"
      ```

4. **`<CCG_BTW>` & Mid-Run Constraints**:
   - Relay any `btw_notes` returned by `ccg_runner.py` as a brief `[BTW]` line without stopping.
   - If the user adds a mid-run constraint, persist it immediately via `python3 "$RUNNER" decide --workdir "<workdir>" --btw --note "<constraint>"` (auto-injected into subsequent CLI calls).

### Step 3: Phase 4 Cross-Review & Completion (`4_review` -> `5_done`)

1. **Dispatch Cross-Review According to `route` (`backend_and_review.review_engine`, falling back to `backend_and_review.engine` if absent)**:
   *(Important: Always inspect `backend_and_review.review_engine` from the post-`decide` `route` output first, falling back to `backend_and_review.engine` only if `review_engine` is absent — for example, when the user selected `review_only`, Codex is unavailable, and `gemini-api` is configured, `route` returns `engine == "host"` for coding alongside `review_engine == "gemini-api"` for review so the authorized independent Gemini cross-review is not skipped.)*
   - **If `review_engine` (or fallback `engine`) selected `"codex-cli"`**: run
     ```bash
     python3 "$RUNNER" codex-review --harness claude-code --workdir "<workdir>" --mode uncommitted --effort ultra
     ```
   - **If `review_engine` already selected `"gemini-api"` / `"host"`, or `codex-review` exits `42`**:
     - If `fallback_engine` (or `review_engine`) is `"gemini-api"` (allowed when Phase 2 policy / `CCG_ALLOW_EXTERNAL_GEMINI` is `review_only` or `all`): run `python3 "$RUNNER" gemini-review --harness claude-code --workdir "<workdir>" --mode uncommitted --as-primary` (collects tracked `git diff` plus untracked text files; inspect any binary/oversized files or privacy-filtered files reported in JSON `skipped_untracked_files` / `skipped_untracked_count` manually on the host).
     - If `"host"`: perform a strict contract-by-contract review of `git diff` and new files against `.ccg/plan.md` on the host (or via an independent read-only subagent) and write Critical / Major / Minor findings + Verdict to `<workdir>/.ccg/reviews/latest.md`.
2. Fix all Critical and Major issues, run the project's real test/build suite, and close the workflow:
   ```bash
   python3 "$RUNNER" checkpoint --workdir "<workdir>" --phase 5_done --status completed --note "Cross-review & tests passed"
   ```

---

## 4. Language & Optional Guards

- **Simplified Chinese User Deliverables**: Prompts to `codex-exec` / `gemini-exec` may be in English, but **all user-facing outputs** (`.ccg/plan.md`, confirmation questions, `[BTW]` notes, review summaries, and final responses) **must be in Simplified Chinese (简体中文)**.
- **Optional Guards (OFF by default)**: `CCG_CODEX_ACCOUNT_GUARD` (`off` | `personal`) and `CCG_CLAUDE_ISOLATION_GUARD` (`off` | `on` | `redact`, with per-call `--claude-policy off|on|redact|isolate`) both default to `off`. Note that open-source `redact` applies only to `claude-exec` prompts (`workspace_files: "unprotected"`, `exit 45` on write-mode replacements or stale English briefs); in a `claude-code` host session where the host itself is Lead, `claude-exec` is normally not invoked.
