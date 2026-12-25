# `/ccg` Prompt & Artifact Templates

## 1. `.ccg/plan.md` Architecture Template

Fill in every section before entering Phase `3_execute`:

```markdown
# CCG Workflow Plan

- **Goal**: <one-sentence goal>
- **Workdir**: `<abs path>`
- **Harness**: `antigravity` | `claude-code` | `codex`
- **Initial Lead Model**: `claude-cli` | `host` (Antigravity fallback chain: `claude-cli` -> `claude-opus-5-5-high` -> `gemini-4-carbon-high`; Codex: `claude-cli` -> `host`; Claude Code: `host`)

## 1. Architecture & Shared Interfaces
- Data flow: <how frontend, backend, and storage interact>
- Shared API / Schema Contract:
  - `POST /api/...` -> request `{ ... }`, response `{ ... }`, error `{ error: string }`
- Environment / Build assumptions: <runtime, test command>

## 2. Subtask Ownership (Disjoint Files)
| Subtask | Owner | Target Files (Exclusive) | Acceptance Criteria |
| :--- | :--- | :--- | :--- |
| `backend-api` | Codex (`gpt-6.2-sol` / `host` -> fallback `gemini-4-neon-high` / `gemini-api` / `host`) | `src/api/**`, `tests/api/**` | Unit tests pass; matches schema above |
| `frontend-ui` | Gemini (`gemini-4-carbon-high` / `gemini-api` + host apply / `host`) | `src/components/**`, `src/pages/**` | Builds cleanly; handles loading/error states |

## 3. Quality & Cross-Review Gate
- [ ] Cross-model diff review (`codex-review --mode uncommitted --effort ultra` or harness cross-reviewer -> `.ccg/reviews/latest.md`)
- [ ] Lead audit (`claude-exec --resume-session` / host / Tier 2 Opus / Tier 3 Carbon) & test verification
```

---

## 2. Lead Architect Prompt Template (`arch-plan` via `claude-exec`)

Save to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and pass via `ccg_runner.py claude-exec --prompt-file` (add repeatable `--add-dir <dir>` whenever Claude needs cross-directory access to an external source plugin or sibling repo — persisted per session and auto-reused on `--resume-session`; note that `--add-dir` is strictly read-only only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped`, whereas default `direct` + `--sandbox workspace-write` marks `refs_access: "read-write"` and warns `direct_add_dir_not_readonly`; prompt file is automatically reused if Claude Code CLI exits `42` and falls back to Tier 2 `claude-opus-5-5-high`, Tier 3 `gemini-4-carbon-high`, or `host` in Codex):

```text
Role: Lead Architect inside a /ccg multi-agent workflow (Phase 1-2: Analyze & Plan).
Workdir: <workdir>

User Goal:
<verbatim user goal>

Instructions:
1. Explore the codebase in <workdir> thoroughly to understand architecture, conventions, and test commands.
2. Write a complete, concrete implementation plan to <workdir>/.ccg/plan.md containing:
   - Architecture & Shared Interfaces (exact function signatures, HTTP routes, JSON shapes, or schemas)
   - Subtask Ownership table with STRICTLY DISJOINT file lists for backend (Codex) and frontend/docs (Gemini / host)
   - Exact verification & test commands
3. Do NOT modify application source files yet (only author .ccg/plan.md and scoped task prompt files under .ccg/tasks/ if helpful).
4. Write a concise summary of the architecture decisions, subtask breakdown, and verification plan.
5. MANDATORY Phase 2 `grill-me` Gate: End your response with a `<CCG_DECISION>` JSON block containing 2–4 focused multiple-choice confirmation questions (key architecture/trade-off choices, boundaries, acceptance criteria; prefix the recommended option with `(Recommended)`), AND ALWAYS include:
   - One dedicated question asking who should write the code at the execution layer (default split Codex/Gemini, all Codex, all Claude, all Gemini, `gemini-web` MCP / `gemini-api` CLI code draft + local apply/test, or custom per-module split); AND
   - One dedicated question asking whether and how to use external Gemini offloading (`gemini-web-bridge` MCP with automatic `gemini-api` CLI fallback) for this workflow (full offload: 出任务书/长上下文分析/Deep Research/前端或复杂逻辑草案/交叉 Review; research + review only; or skip external Gemini offloading).
6. For any non-blocking warnings or reversible assumptions, include a brief `<CCG_BTW>...</CCG_BTW>` note.
7. Language: You may reason internally in English, but ALL user-facing outputs (`.ccg/plan.md`, summary, `<CCG_DECISION>` questions/options, `<CCG_BTW>` notes) MUST be written in Simplified Chinese (简体中文), keeping code identifiers/paths/commands as-is.
```

---

## 3. Backend Implementation Prompt Template (`backend-*`)

Save to `<workdir>/.ccg/tasks/<task-id>_prompt.txt` and pass via `ccg_runner.py codex-exec --prompt-file` (automatically reused if Codex exits `42` and falls back to `gemini-4-neon-high`, `gemini-api`, or `host`):

```text
Role: Senior Backend / Systems Engineer inside a /ccg multi-agent workflow.
Workdir: <workdir>

Task ID: <task-id>
Goal: <specific backend requirement>

Owned Files (ONLY modify or create within these paths):
- <path/1>
- <path/2>

Do NOT touch (owned by other agents):
- <frontend paths>

Interface Contract (must match exactly):
<paste exact function signatures, HTTP routes, JSON shapes, or DB schema>

Constraints:
1. Preserve existing repository conventions, comments, and unrelated code.
2. Add or update focused tests covering happy path + error edge cases.
3. Run the relevant test/typecheck commands yourself before finishing.
4. Escalation & BTW: If you hit requirement ambiguity, architecture/API contract trade-offs, destructive changes, or blocking errors with multiple fix paths, DO NOT guess — end with a `<CCG_DECISION>{"summary":"...","questions":[{"question":"...","options":["(Recommended) ...","..."]}]}</CCG_DECISION>` block so the host harness (Antigravity / Claude Code / Codex) can ask the user and resume your session. For non-blocking warnings/assumptions, emit `<CCG_BTW>...</CCG_BTW>`. (Note: `ccg_runner.py` also auto-injects `.ccg/decisions.md` constraints.)

Required Final Summary:
- Files changed/created
- Key behavior & interface summary
- Exact commands run and observed test/check results
```

---

## 4. Cross-Review Checklist (`--mode prompt-only` or custom `--prompt`)

Use when running custom review via `ccg_runner.py codex-review --prompt "..."`, `gemini-review --prompt "..."`, or read-only `claude-exec` review:

```text
Audit all changes in this workspace against .ccg/plan.md:
1. Contract Alignment: Do frontend calls and backend endpoints/types match 100%?
2. Correctness & Edge Cases: Nulls, boundary values, error handling, race conditions.
3. Security & Safety: Input validation, auth checks, path traversal, leaked secrets.
4. Scope & Hygiene: Any unintended edits outside assigned files or missing tests?
Report findings grouped by Critical / Major / Minor with exact file:line references and Verdict (APPROVE or REQUEST_CHANGES).
```

---

## 5. `gemini-web-bridge` MCP / `gemini-api` CLI Offloading Templates

Use when the user approves external Gemini offloading in `/ccg` (remember: Web MCP and `gemini-api` CLI output drafts/analysis/reviews only; the host harness / Codex / Claude applies edits and runs tests):

- **Task Brief Drafting (出任务书)**:
  > 请基于以下需求背景与代码现状，用简体中文输出一份可直接写入 `.ccg/plan.md` 的结构化任务书：1) 架构与数据流；2) 精确接口/Schema 契约；3) 严格互斥的子任务文件归属表（后端 / 前端 / 测试）；4) 关键风险与验收命令。
- **Frontend / Complex Logic Code Draft (代码草案)**:
  > 请严格按照以下接口契约和文件清单，生成完整、可直接落盘的源码实现（标注每个目标文件路径），覆盖 loading/empty/error 边界状态。不要省略关键逻辑，不要虚构未定义的后端字段。
- **Independent Cross-Review (交叉 Review)**:
  > 请对照 `.ccg/plan.md` 契约审查以下 `git diff`，按 Critical / Major / Minor 分级指出接口不一致、边界条件缺陷、并发/安全隐患与测试遗漏，并给出 `APPROVE` 或 `REQUEST_CHANGES` 结论。

---

## 6. Pure English Prompt & Translation/Generalization Template (`redact` Mode)

When `CCG_CLAUDE_ISOLATION_GUARD=redact` or `--claude-policy redact` is active, use `ccg_runner.py english prepare|commit` to keep `.ccg/goal.en.md`, `.ccg/decisions.en.md`, and `resume_<id>_prompt.en.txt` synchronized with the Chinese originals (`.ccg/decisions.md` stays intact for the user and Codex). Send **only** the English paraphrase to Claude without attaching original Chinese text (keep required exact paths or UI literals inside backticks; Claude still replies in Simplified Chinese).

### 6.1 Coordinator Translation & Generalization Rules
1. **Faithful Translation**: Translate requirements, constraints, steps, and tone faithfully without adding or omitting details. Put any coordinator-derived hypotheses or context in a separate `Coordinator context` section.
2. **Vendors & Regions**: Write real vendor names and region names by default. Only when the user asks to withhold them, describe them with neutral categories and mark `vendor withheld` or `region withheld`. **NEVER substitute another vendor or another country (including US counterpart products).**
3. **Proprietary Contracts**: When proprietary SDKs, signatures, payloads, APIs, or error codes are involved, keep the real names and exact contracts — never swap in incompatible alternatives (e.g., `boto3`).
4. **Operational Constraints**: When compliance, filing (备案), network reachability, mirror registries, or latency affect the architecture, state them truthfully; if the user declines to disclose them, note `该信息已隐去，结论可能受影响` (and state in English that the constraint is withheld and conclusions may be affected).
5. **Stand-in IPs**: Preserve every synthetic stand-in (`198.51.100.x`, `203.0.113.x`, `192.0.2.x`, `10.254.x.y`, `2001:db8:cc00::x`, `fdcc:cc00::x`, `fe80::cc00:x`, `ccgv-hNNN.example.net`, `CCGV_*`) verbatim with exact count parity. Always describe stand-in IPs as **IANA RFC 5737 / RFC 3849 documentation-reserved ranges and synthetic private subnets**, never as any country's IPs.
6. **Honest Open-Source Boundary**: Open-source `redact` protects prompts and injected briefs only (`workspace_files: "unprotected"`); use `--sandbox read-only` whenever prompt replacements occur (write mode with replacements hard-stops with `exit 45` / `action="USE_READ_ONLY_OR_DISABLE_REDACTION"`).

### 6.2 `english commit` JSON Payload & Prompt Skeleton

```json
{
  "entries": [
    {
      "id": "decisions:1",
      "source_hash": "<sha256 from english prepare>",
      "english_text": "## User Decision\n- Keep the exact proprietary SDK contract unchanged.\n- Cloud provider details are neutral (vendor withheld; region withheld).\n\nCoordinator context:\n- Target host stand-in 198.51.100.101 (IANA RFC 5737) is referenced in the prompt only."
    }
  ]
}
```

Runner automatically appends the fixed stand-in notice (plus the disk-unredacted notice in `--sandbox read-only` mode) to every redacted `claude-exec` prompt:

```text
Some identifiers were replaced before this prompt reached you. Addresses in
the listed ranges and ccgv-h* hosts are synthetic stand-ins; CCGV_* tokens are
opaque. Keep them unchanged and do not create new ones. Vendor or region
details may be withheld; ask if they affect the answer.
Reply in Simplified Chinese.
```
