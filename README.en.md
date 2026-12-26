# `ccg-workflow` — Multi-Model `/ccg` Workflow for Antigravity, Claude Code & Codex

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)

**[简体中文](./README.md) | [English](./README.en.md)**

`ccg-workflow` is a portable, zero-dependency **`/ccg` (C + C + G) multi-agent orchestration workflow** built from a single shared skill and standard-library Python runner (`ccg_runner.py`, `ccg_state.py`, `ccg_roles.py`) that works natively across **Antigravity**, **Claude Code**, and **OpenAI Codex**:

- **Two-Stage User-Driven Per-Role Selection**: You choose each role's **engine/model, reasoning effort, and owned scope** in two focused gates — Stage 1 (`planning` before planning, or `review` on pure read-only audits) and Stage 2 (`implementation`, `review`, and optional `docs` after `.ccg/plan.md`) — strictly enforced by the runner over CLI flags.
- **Deterministic Multi-Tier Quota Failover**: Detects real CLI quota exhaustion and active cooldowns (`exit 42`), emitting ready-to-run handoff briefs for the next fallback tier **without overwriting your `role_assignments`**, and automatically restoring your chosen model once cooldown clears.
- **Hardened Cross-Model Code Review**: Runs an independent diff audit with normalized verdicts (`approve` / `request_changes` / `unknown`, updating `.ccg/reviews/latest.md` atomically only on complete valid reviews, plus `checkpoint --promote-review`) alongside your real test suite and a `5_done` completion gate.
- **Cross-Process Locked Checkpoints & Workflow Archiving**: Protects state and multi-pending decision queues via `.ccg/workflow_state.lock` (`fcntl` / `msvcrt`), archives previous runs under `.ccg/runs/<old-id>/`, and resumes anytime via **`继续`** / **`resume`** or `/ccg`.

---

## Default Role & Failover Topology Across Harnesses

Every role can be customized per run in Stage 1 / Stage 2; the table below shows default priorities and `exit 42` automatic failover chains:

| Host Harness | Lead Architect (`planning`) | Implementation (`implementation`) | Cross-Model Review (`review`) | Frontend, Context & Docs (`implementation.*` / `docs`) |
| :--- | :--- | :--- | :--- | :--- |
| **Antigravity** | `claude-cli` → `swarm-opus` (`claude-opus-5-5-high`) → `carbon` (`gemini-4-carbon-high`) | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra`) → `swarm-neon` (`gemini-4-neon-high`) | `codex-review` → `reviewer-neon` Swarm | `gemini-4-carbon-high` → `gemini-helium-high` |
| **Claude Code** | `host` (Claude Code session acts as Lead) | `codex-cli` (`gpt-6.2-sol` / `gpt-6.3-astra`) → `gemini-api`\* → `host` | `codex-review` → `gemini-review`\* → `host` | `gemini-api`\* (draft + host apply) → `host` |
| **OpenAI Codex** | `claude-cli` (via `claude-exec`) → `host` (Codex) | `host` (Codex implements directly) | `claude-exec (read-only)` → `gemini-review`\* → `host` | `gemini-api`\* (draft + host apply) → `host` |

*\*Note: New workflows default external Gemini to disabled (`external_gemini_policy: "off"`). Routing or failover to `gemini-api` is used only when explicitly authorized (`review_only` or `all`) by the user.*

---

## Prerequisites (Everything Optional Degrades Gracefully)

- **Required**:
  - **Python `>= 3.9`** (standard library only — **zero third-party `pip` dependencies**)
  - **At least one host harness**: Antigravity, Claude Code (`2.1+`), and/or OpenAI Codex CLI (`0.16+`)
- **Optional Integrations (missing binaries, unauthenticated CLIs, or exhausted quotas degrade gracefully without blocking)**:
  - Local **Claude Code CLI** (`claude`) — used as Tier 1 Lead Architect in Antigravity/Codex and cross-reviewer in Codex
  - Local **OpenAI Codex CLI** (`codex`) — used for backend execution and `codex-review` in Antigravity/Claude Code
  - Official **`gemini-api` CLI** + `GEMINI_API_KEY` (defaults to `~/.config/gemini-api/env`) — optional user-authorized headless drafting, multimodal analysis, and `gemini-review` fallback
  - **`gemini-web-bridge` MCP** (`Luckycat133/gemini-web-mcp` / `Walkoud/gemini-browser-mcp`) — optional user-authorized Deep Research & task-brief offloading

---

## Installation

### Option A: Native Plugin Installation (Recommended)

| Harness | Native Installation Commands | Invocation |
| :--- | :--- | :--- |
| **Antigravity** | `git clone https://github.com/fortunate12138/ccg-workflow.git ~/.gemini/config/plugins/ccg-workflow` (upgrade with `git pull`) | `/ccg <goal>` |
| **Claude Code** | Inside Claude Code:<br>`/plugin marketplace add fortunate12138/ccg-workflow`<br>`/plugin install ccg-workflow@ccg-workflow` | Plugin marketplace install uses `/ccg-workflow:ccg <goal>` (personal skill script install uses `/ccg <goal>`) |
| **OpenAI Codex** | In your terminal:<br>`codex plugin marketplace add fortunate12138/ccg-workflow`<br>`codex plugin add ccg-workflow@ccg-workflow` | `$ccg-workflow:ccg <goal>` |

### Option B: Cross-Platform Transactional Installer (`install.sh` / `install.ps1` / `install.py`)

Clone the repository and use the manifest-tracked transactional installer (installs `ccg_runner.py`, `ccg_state.py`, and `ccg_roles.py`; supports `--dry-run`, idempotent managed rule blocks, SHA-256 verification, automatic backup of locally edited managed files to `<target>.edits-<timestamp>` before upgrade/uninstall, atomic rollback on mid-upgrade failure, and clean uninstall):

```bash
git clone https://github.com/fortunate12138/ccg-workflow.git
cd ccg-workflow

# 1. Preview installation plan with zero disk writes
bash install/install.sh --harness auto --dry-run

# 2. Install into all detected harnesses (~/.gemini, ~/.claude, ~/.codex) and write managed rule blocks
bash install/install.sh --harness auto --write-rules

# 3. Target a specific harness or all three (antigravity | claude-code | codex | all)
bash install/install.sh --harness claude-code --write-rules
bash install/install.sh --harness codex --write-rules
# Legacy Codex skills directory (~/.codex/skills/ccg):
python3 install/install.py install --harness codex --codex-skills-dir legacy --write-rules

# 4. Inspect status & verify file integrity (verify exits 4 if no target installations exist)
python3 install/install.py status --harness all
python3 install/install.py verify --harness all

# 5. Clean uninstall (removes only manifest-tracked files and managed rule blocks)
bash install/install.sh uninstall --harness all
```

On Windows PowerShell:

```powershell
.\install\install.ps1 --harness auto --write-rules
.\install\install.ps1 uninstall --harness auto
```

---

## Usage Examples

### Antigravity & Claude Code

- **Antigravity / Claude Code (personal skill install)**:
  ```text
  /ccg Design and implement JWT authentication + RBAC middleware with parallel frontend/backend tasks and cross-review
  ```
  *(You can also specify role choices directly in your prompt, e.g., `use 6.2sol high for implementation and 6.3astra medium for review` — the Coordinator maps shorthands to full model IDs, echoes them in one line, and records them without re-asking.)*
- **Claude Code (plugin marketplace install — namespaced command)**:
  ```text
  /ccg-workflow:ccg Design and implement JWT authentication + RBAC middleware with parallel frontend/backend tasks and cross-review
  ```

### OpenAI Codex

```text
$ccg Refactor the order state machine, add edge-case unit tests, and run a strict cross-model code review
```
*(Or `$ccg-workflow:ccg <goal>` when installed via the Codex plugin marketplace.)*

### Resuming, Mid-Run Role Updates & Diagnostics

- **Checkpoint Resume**: Type **`继续`** / **`resume`** (or re-run `/ccg` / `$ccg`) in an existing project to continue seamlessly from `.ccg/workflow_state.json`.
- **Mid-Run Role Updates & Notes**: Update role models/efforts for subsequent dispatches via `decide --roles-file`; record binding mid-run constraints into `.ccg/decisions.md` via `decide --note "..."` (or non-blocking side notes into `.ccg/notes.md` via `decide --btw --note "..."`).
- **Early Cooldown Retry**: Pass `--retry-claude` or `--retry-codex` (or ask in chat) to bypass the default 30-minute quota cooldown early.
- **Inspect Active Config & Routing**:
  ```bash
  python3 skills/ccg/scripts/ccg_runner.py --version
  python3 skills/ccg/scripts/ccg_runner.py config --json
  python3 skills/ccg/scripts/ccg_runner.py doctor
  python3 skills/ccg/scripts/ccg_runner.py route --workdir /path/to/your/project
  ```

---

## Configuration Summary

User-confirmed `role_assignments` always take highest precedence; when unassigned (under `--role-policy optional`), settings fall back to CLI flags and `CCG_*` environment variables (see [`examples/ccg.env.example`](./examples/ccg.env.example)):

- **Proxy**: `CCG_PROXY="http://127.0.0.1:<port>"` (`off` / `none` disables proxy; unset reads `~/.profile` proxy exports with **no hardcoded fallback port**).
- **Default Model Overrides**: `CCG_CLAUDE_CLI_MODEL`, `CCG_OPUS_MODEL`, `CCG_CARBON_MODEL`, `CCG_NEON_MODEL`, `CCG_HELIUM_MODEL`, `CCG_CODEX_DEFAULT_MODEL`, `CCG_GEMINI_API_MODEL`, `CCG_GEMINI_API_REVIEW_MODEL`.
- **External Gemini Authorization & Optional Guards**:
  - `CCG_ALLOW_EXTERNAL_GEMINI`: narrows/restricts external `gemini-api` CLI usage. Starting in `v1.6.0`, new `init` workflows default `external_gemini_policy` to `"off"`, and the effective policy is always the **stricter** of the recorded workflow decision and `CCG_ALLOW_EXTERNAL_GEMINI` (the env var can never override a recorded `off` or `review_only` denial);
  - `CCG_CODEX_ACCOUNT_GUARD=personal` (`off` by default): enforces personal Codex workspace plans + optional allowlist in [`examples/ccg_personal_policy.example.json`](./examples/ccg_personal_policy.example.json);
  - `CCG_CLAUDE_ISOLATION_GUARD=off|on|redact` (`off` by default; per-call `--claude-policy off|on|redact|isolate` or `--isolate-claude` overrides):
    - `on` / `--isolate-claude`: screens non-loopback IPs, SSH targets, and domestic cloud identifiers before invoking `claude-exec` (`exit 44`);
    - `redact`: open-source **prompt-only** redaction (IANA RFC 5737/3849 & `10.254.0.0/16` stand-ins + `ccg_runner.py english prepare|commit` English brief protocol). **Workspace files on disk remain unredacted** (`workspace_files: "unprotected"`). Because `init --goal` writes `.ccg/goal.md`, sync `.ccg/goal.en.md` first under `redact`; `--role planning` automatically runs read-only under `redact`, and write mode with prompt replacements fails closed with `exit 45` (`action: "USE_READ_ONLY_OR_DISABLE_REDACTION"`). Mapping state is stored outside the workspace under `CCG_REDACTION_STATE_DIR` (or `CCG_VAULT_FILE`).
- **Cross-Directory Audits & Optional Sandbox Wrapper**:
  - `claude-exec --add-dir <dir>` (repeatable): grants cross-directory access to external directories/repos (strictly read-only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped`), persisted per session and auto-reused on `--resume-session`;
  - `CCG_CLAUDE_SANDBOX=off|mapped` (default `off` leaves standard `claude` unchanged; `mapped` adapts to custom container/bwrap sandbox wrappers via `CCG_CLAUDE_SANDBOX_*`, plus `CCG_CLAUDE_PROBE_TIMEOUT_SCALE` to scale CLI probe timeouts).

See **[`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)**, **[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)**, and **[`docs/HARNESSES.md`](./docs/HARNESSES.md)** for full reference tables. *(Note: By default, `/ccg` prompts require agents to write user-facing plans and summaries in Simplified Chinese.)*

---

## Runner Exit Codes

| Exit Code | Meaning | Automated Handling |
| :---: | :--- | :--- |
| `1` | Child CLI failure (`child_exit_code`), incomplete stream (`incomplete`), unrecognized review verdict (`unknown_review_verdict`), or invalid model/effort (`action: "CHECK_MODEL_OR_EFFORT"`) | `CHECK_MODEL_OR_EFFORT` **never triggers quota fallback or cooldown** — fix the model ID or reasoning effort; inspect `reason` and `checks` for other failures. |
| `2` | Contract or argument error: CLI flag vs. user role conflict (`role_assignment_conflict` / `role_engine_mismatch`), overlapping write scopes (`overlapping_write_scope`), missing `--decision-id` with >1 pending decisions, `5_done` gate blocked (`completion_blocked`), or invalid `--promote-review` file | Child CLI is not started; fix flags, supply `--decision-id` / `--confirm-recommended`, or resolve `5_done` blockers and retry. |
| `42` | Real rate limit, quota exhaustion, or active cooldown on Claude/Codex CLI | Emits `quota_exhausted: true`, `fallback_engine`, `fallback_model`, and `fallback_prompt_file` for immediate failover with a one-line `[BTW]` notice (`role_assignments` preserved). |
| `43` | Unassigned role under `--role-policy required` (`action: "ASK_ROLE_ASSIGNMENTS"`, `started: false`), or child CLI emitted `<CCG_DECISION>` | For `ASK_ROLE_ASSIGNMENTS`, ask user and record via `decide --roles-file`; for `<CCG_DECISION>`, atomically marks subtask `blocked` and queues `.ccg/decisions/pending/<id>.json`, then resumes via `decide` (`--decision-id`) + `--resume-session`. |
| `44` | Optional Claude infrastructure isolation guard triggered (`CCG_CLAUDE_ISOLATION_GUARD=on`, `--isolate-claude`, `--claude-policy isolate`, or locked workflow state), or mutually exclusive flags | Blocks `claude-exec` before launch: policy isolation routes to Gemini or the non-Claude host; argument conflicts return `action: "CORRECT_ARGUMENTS_AND_RETRY"`. |
| `45` | Prompt redaction / English brief guard failure (`redacted_workspace_write`, missing/stale/invalid English brief or CJK body, `vault_generation_changed`, stand-in pool exhausted, or unsafe vault path) | **Returned as-is without launching `claude` or emitting an `exit 42` fallback bundle**: follow the returned `action` (`USE_READ_ONLY_OR_DISABLE_REDACTION`, `UPDATE_ENGLISH_BRIEF_AND_RETRY`, `START_NEW_CLAUDE_SESSION`, `REVIEW_REDACTION_STATE`) and retry. |

*(Installer `install/install.py` exit codes: `0` success, `1` runtime error, `2` invalid arguments, `3` unmanaged target directory conflict, `4` integrity verification failure or `no_targets` when no harness installation is found.)*

---

## Security

- **`bypassPermissions` Warning**: In `workspace-write` mode, `claude-exec` defaults to `--permission-mode bypassPermissions` so headless background runs do not hang on interactive TTY prompts (`--sandbox read-only` uses `plan`). Run write tasks only in trusted repositories, or set `CCG_CLAUDE_WRITE_PERMISSION_MODE=acceptEdits` to tighten permissions.
- **Secrets & Privacy**: Never commit API keys, `.env` files, `auth.json`, or `<workdir>/.ccg/` state directories. Account emails in `route` / `doctor` are masked by default (`CCG_SHOW_EMAIL=0`), new workflows default external Gemini to `off`, and both optional guards default to `off`. If you opt into open-source `CCG_CLAUDE_ISOLATION_GUARD=redact`, note that it protects prompts and auto-injected context only — workspace files on disk remain unprotected (see [`SECURITY.md`](./SECURITY.md)).
- See **[`SECURITY.md`](./SECURITY.md)** for vulnerability reporting and threat notes.

---

## FAQ

**1. What if another plugin named `ccg-workflow` is already installed in Codex or Claude Code?**  
The installer checks existing Codex/Claude plugin configurations in read-only mode and emits a non-destructive warning if another `ccg-workflow` plugin (exposing a `ccg` skill) is present. To avoid duplicate `/ccg` or `$ccg` entries, either remove the older plugin (`codex plugin remove ccg-workflow@<other-marketplace>`) or stick to a single installation method (native plugin *or* personal skill).

**2. Model names change over time — how do I update them without editing code?**  
You can pick any model ID directly per role during Stage 1 / Stage 2 (`decide --roles-file`), or override defaults globally via `CCG_CLAUDE_CLI_MODEL`, `CCG_OPUS_MODEL`, `CCG_CARBON_MODEL`, `CCG_NEON_MODEL`, `CCG_HELIUM_MODEL`, `CCG_CODEX_DEFAULT_MODEL`, or `CCG_GEMINI_API_MODEL` (see [`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)).

**3. Why do `claude-exec` or `gemini-exec` calls fail with network errors inside a Codex host?**  
Codex's default `workspace-write` sandbox may disable outbound network access, preventing child CLIs from reaching external APIs. Launch Codex with sandbox network access enabled (for example `codex -c sandbox_workspace_write.network_access=true`) if you want cross-CLI planning or `gemini-review`; otherwise, the workflow gracefully falls back to the Codex host itself.

**4. Is Windows supported?**  
`install.ps1` / `install.py` (with automatic symlink-to-copy fallback), `msvcrt`-backed state locking, and core `ccg_runner.py` workflows are tested across Python 3.9–3.12 on Windows CI, while POSIX-specific `/proc` inspection and process-group signal cleanup apply only on Linux and macOS.

---

## Contributing & License

Contributions are welcome! Please see **[`CONTRIBUTING.md`](./CONTRIBUTING.md)** for test and pre-PR leak-scan instructions, and **[`CHANGELOG.md`](./CHANGELOG.md)** for release history.

Released under the **[MIT License](./LICENSE)**.
