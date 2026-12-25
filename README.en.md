# `ccg-workflow` — Multi-Model `/ccg` Workflow for Antigravity, Claude Code & Codex

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)

**[简体中文](./README.md) | [English](./README.en.md)**

`ccg-workflow` is a portable, zero-dependency **`/ccg` (C + C + G) multi-agent orchestration workflow** built from a single shared skill and standard-library Python runner that works natively across **Antigravity**, **Claude Code**, and **OpenAI Codex**:

- **Lead Architecture & Disjoint-File Planning**: Explores your repository, authors a concrete `.ccg/plan.md` with shared interface contracts and **strictly disjoint file ownership**, and aligns with you via a `grill-me` confirmation gate before touching code.
- **Deterministic Multi-Tier Quota Failover**: Automatically detects CLI availability, cooldowns, and quota exhaustion (`exit 42`), emitting ready-to-run handoff prompts for the next fallback tier without stalling.
- **Mandatory Cross-Model Code Review**: Runs an independent diff audit (Critical / Major / Minor + Verdict) alongside your real test suite before closing the workflow.
- **Disk-Backed Checkpoints & Lossless Resume**: Persists phases, subtasks, CLI session/thread IDs, and user decisions under `<workdir>/.ccg/` so you can resume anytime.

---

## Role & Failover Topology Across Harnesses

| Host Harness | Lead Architect (`architect_lead`) | Backend Coding (`backend`) | Cross-Model Review (`review`) | Frontend & Long Context (`frontend_and_context`) |
| :--- | :--- | :--- | :--- | :--- |
| **Antigravity** | `claude-cli` → `swarm-opus` (`claude-opus-5-5-high`) → `carbon` (`gemini-4-carbon-high`) | `codex-cli` → `swarm-neon` (`gemini-4-neon-high`) | `codex-review` → `reviewer-neon` Swarm | `gemini-4-carbon-high` → `gemini-helium-high` |
| **Claude Code** | `host` (Claude Code session acts as Lead) | `codex-cli` → `gemini-api` → `host` | `codex-review` → `gemini-review` → `host` | `gemini-api` (draft + host apply) → `host` |
| **OpenAI Codex** | `claude-cli` (via `claude-exec`) → `host` (Codex) | `host` (Codex implements directly) | `claude-exec (read-only)` → `gemini-api` → `host` | `gemini-api` (draft + host apply) → `host` |

---

## Prerequisites (Everything Optional Degrades Gracefully)

- **Required**:
  - **Python `>= 3.9`** (standard library only — **zero third-party `pip` dependencies**)
  - **At least one host harness**: Antigravity, Claude Code (`2.1+`), and/or OpenAI Codex CLI (`0.16+`)
- **Optional Integrations (missing binaries, unauthenticated CLIs, or exhausted quotas degrade gracefully without blocking)**:
  - Local **Claude Code CLI** (`claude`) — used as Tier 1 Lead Architect in Antigravity/Codex and cross-reviewer in Codex
  - Local **OpenAI Codex CLI** (`codex`) — used for backend execution and `codex-review` in Antigravity/Claude Code
  - Official **`gemini-api` CLI** + `GEMINI_API_KEY` (defaults to `~/.config/gemini-api/env`) — optional headless drafting, multimodal analysis, and `gemini-review` fallback
  - **`gemini-web-bridge` MCP** (`Luckycat133/gemini-web-mcp` / `Walkoud/gemini-browser-mcp`) — optional Deep Research & task-brief offloading

---

## Installation

### Option A: Native Plugin Installation (Recommended)

| Harness | Native Installation Commands | Invocation |
| :--- | :--- | :--- |
| **Antigravity** | `git clone https://github.com/fortunate12138/ccg-workflow.git ~/.gemini/config/plugins/ccg-workflow` (upgrade with `git pull`) | `/ccg <goal>` |
| **Claude Code** | Inside Claude Code:<br>`/plugin marketplace add fortunate12138/ccg-workflow`<br>`/plugin install ccg-workflow@ccg-workflow` | Plugin marketplace install uses `/ccg-workflow:ccg <goal>` (personal skill script install uses `/ccg <goal>`) |
| **OpenAI Codex** | In your terminal:<br>`codex plugin marketplace add fortunate12138/ccg-workflow`<br>`codex plugin add ccg-workflow@ccg-workflow` | `$ccg-workflow:ccg <goal>` |

### Option B: Cross-Platform Installer (`install.sh` / `install.ps1` / `install.py`)

Clone the repository and use the manifest-tracked installer (supports `--dry-run`, idempotent managed rule blocks, SHA-256 verification, and clean uninstall):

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

# 4. Inspect status & verify file integrity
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
- **Claude Code (plugin marketplace install — namespaced command)**:
  ```text
  /ccg-workflow:ccg Design and implement JWT authentication + RBAC middleware with parallel frontend/backend tasks and cross-review
  ```

### OpenAI Codex

```text
$ccg Refactor the order state machine, add edge-case unit tests, and run a strict cross-model code review
```
*(Or `$ccg-workflow:ccg <goal>` when installed via the Codex plugin marketplace.)*

### Resuming & Diagnostics

- **Checkpoint Resume**: Type **`继续`** / **`resume`** (or re-run `/ccg` / `$ccg`) in an existing project to continue seamlessly from `.ccg/workflow_state.json`.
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

All settings are controlled via optional `CCG_*` environment variables (see [`examples/ccg.env.example`](./examples/ccg.env.example)):

- **Proxy**: `CCG_PROXY="http://127.0.0.1:<port>"` (`off` / `none` disables proxy; unset reads `~/.profile` proxy exports with **no hardcoded fallback port**).
- **Model Overrides**: `CCG_CLAUDE_CLI_MODEL`, `CCG_OPUS_MODEL`, `CCG_CARBON_MODEL`, `CCG_NEON_MODEL`, `CCG_HELIUM_MODEL`, `CCG_CODEX_DEFAULT_MODEL`, `CCG_GEMINI_API_MODEL`, `CCG_GEMINI_API_REVIEW_MODEL`.
- **External Gemini Fallback & Optional Guards**:
  - `CCG_ALLOW_EXTERNAL_GEMINI`: controls whether routing / `exit 42` fallback may use the external `gemini-api` CLI (unset follows the Phase 2 `grill-me` user decision `off` / `review_only` / `all`; set `0`/`off`/`false` to disable completely, `review_only` for review-only, or `1`/`on`/`true`/`all` to allow all);
  - `CCG_CODEX_ACCOUNT_GUARD=personal` (`off` by default): enforces personal Codex workspace plans + optional allowlist in [`examples/ccg_personal_policy.example.json`](./examples/ccg_personal_policy.example.json);
  - `CCG_CLAUDE_ISOLATION_GUARD=off|on|redact` (`off` by default; per-call `--claude-policy off|on|redact|isolate` or `--isolate-claude` overrides):
    - `on` / `--isolate-claude`: screens non-loopback IPs, SSH targets, and domestic cloud identifiers before invoking `claude-exec` (`exit 44`);
    - `redact`: open-source **prompt-only** redaction (IANA RFC 5737/3849 & `10.254.0.0/16` stand-ins + `ccg_runner.py english prepare|commit` English brief protocol). **Workspace files on disk remain unredacted** (`workspace_files: "unprotected"`); when any replacement occurs under `--sandbox workspace-write`, `claude-exec` fails closed with `exit 45` (`action: "USE_READ_ONLY_OR_DISABLE_REDACTION"`) to avoid writing stand-ins into real code, while `--sandbox read-only` runs with an explicit disk-unredacted notice. Mapping state is stored outside the workspace under `CCG_REDACTION_STATE_DIR` (or `CCG_VAULT_FILE`).
- **Cross-Directory Audits & Optional Sandbox Wrapper**:
  - `claude-exec --add-dir <dir>` (repeatable): grants cross-directory access to external directories/repos (strictly read-only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped`), persisted per session and auto-reused on `--resume-session`;
  - `CCG_CLAUDE_SANDBOX=off|mapped` (default `off` leaves standard `claude` unchanged; `mapped` adapts to custom container/bwrap sandbox wrappers via `CCG_CLAUDE_SANDBOX_*`, plus `CCG_CLAUDE_PROBE_TIMEOUT_SCALE` to scale CLI probe timeouts).

See **[`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)**, **[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)**, and **[`docs/HARNESSES.md`](./docs/HARNESSES.md)** for full reference tables. *(Note: By default, `/ccg` prompts require agents to write user-facing plans and summaries in Simplified Chinese.)*

---

## Runner Exit Codes

| Exit Code | Meaning | Automated Handling |
| :---: | :--- | :--- |
| `42` | Rate limit, quota exhaustion, or active cooldown on Claude/Codex CLI | Emits `quota_exhausted: true`, `fallback_engine`, `fallback_model`, and `fallback_prompt_file` for immediate failover. |
| `43` | Child CLI emitted `<CCG_DECISION>` requiring user input | Saves `.ccg/decisions/pending.json`, asks the user, records via `ccg_runner.py decide`, and resumes losslessly with `--resume-session`. |
| `44` | Optional Claude infrastructure isolation guard triggered (`CCG_CLAUDE_ISOLATION_GUARD=on`, `--isolate-claude`, `--claude-policy isolate`, or locked workflow state), or mutually exclusive flags (`--sanitized-consult` + `--add-dir`, `--isolate-claude` + `--claude-policy off\|redact`) | Blocks `claude-exec` before launch: policy isolation routes to Gemini or the non-Claude host; argument conflicts return `action: "CORRECT_ARGUMENTS_AND_RETRY"`. |
| `45` | Prompt redaction / English brief guard failure (`redacted_workspace_write`, missing/stale/invalid English brief or CJK body, `vault_generation_changed`, stand-in pool exhausted, or unsafe vault path) | **Returned as-is without launching `claude` or emitting an `exit 42` fallback bundle**: follow the returned `action` (`USE_READ_ONLY_OR_DISABLE_REDACTION`, `UPDATE_ENGLISH_BRIEF_AND_RETRY`, `START_NEW_CLAUDE_SESSION`, `REVIEW_REDACTION_STATE`) and retry. |

*(Installer `install/install.py` exit codes: `0` success, `1` runtime error, `2` invalid arguments, `3` unmanaged target directory conflict, `4` integrity verification failure.)*

---

## Security

- **`bypassPermissions` Warning**: In `workspace-write` mode, `claude-exec` defaults to `--permission-mode bypassPermissions` so headless background runs do not hang on interactive TTY prompts (`--sandbox read-only` uses `plan`). Run write tasks only in trusted repositories, or set `CCG_CLAUDE_WRITE_PERMISSION_MODE=acceptEdits` to tighten permissions.
- **Secrets & Privacy**: Never commit API keys, `.env` files, `auth.json`, or `<workdir>/.ccg/` state directories. Account emails in `route` / `doctor` are masked by default (`CCG_SHOW_EMAIL=0`), and both optional guards default to `off`. If you opt into open-source `CCG_CLAUDE_ISOLATION_GUARD=redact`, note that it protects prompts and auto-injected context only — workspace files on disk remain unprotected (see [`SECURITY.md`](./SECURITY.md)).
- See **[`SECURITY.md`](./SECURITY.md)** for vulnerability reporting and threat notes.

---

## FAQ

**1. What if another plugin named `ccg-workflow` is already installed in Codex or Claude Code?**  
The installer checks existing Codex/Claude plugin configurations in read-only mode and emits a non-destructive warning if another `ccg-workflow` plugin (exposing a `ccg` skill) is present. To avoid duplicate `/ccg` or `$ccg` entries, either remove the older plugin (`codex plugin remove ccg-workflow@<other-marketplace>`) or stick to a single installation method (native plugin *or* personal skill).

**2. Model names change over time — how do I update them without editing code?**  
Every built-in model ID is just a default. Override any role via `CCG_CLAUDE_CLI_MODEL`, `CCG_OPUS_MODEL`, `CCG_CARBON_MODEL`, `CCG_NEON_MODEL`, `CCG_HELIUM_MODEL`, `CCG_CODEX_DEFAULT_MODEL`, or `CCG_GEMINI_API_MODEL` (see [`docs/CONFIGURATION.md`](./docs/CONFIGURATION.md)).

**3. Why do `claude-exec` or `gemini-exec` calls fail with network errors inside a Codex host?**  
Codex's default `workspace-write` sandbox may disable outbound network access, preventing child CLIs from reaching external APIs. Launch Codex with sandbox network access enabled (for example `codex -c sandbox_workspace_write.network_access=true`) if you want cross-CLI planning or `gemini-review`; otherwise, the workflow gracefully falls back to the Codex host itself.

**4. Is Windows supported?**  
Windows support is **experimental**: `install.ps1` / `install.py` (with automatic symlink-to-copy fallback) and core `ccg_runner.py` workflows are tested on Windows CI, while POSIX-specific `/proc` inspection and process-group signal cleanup apply only on Linux and macOS.

---

## Contributing & License

Contributions are welcome! Please see **[`CONTRIBUTING.md`](./CONTRIBUTING.md)** for test and pre-PR leak-scan instructions, and **[`CHANGELOG.md`](./CHANGELOG.md)** for release history.

Released under the **[MIT License](./LICENSE)**.
