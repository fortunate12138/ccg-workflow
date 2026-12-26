# `/ccg` Prompt, Role Assignment & Artifact Templates

## 1. `.ccg/plan.md` Architecture Template

Fill in every applicable section before entering Phase `3_execute` (write scopes for parallel roles must be strictly disjoint so Stage 2 role questions have clean boundaries):

```markdown
# CCG Workflow Plan

- **Goal**: <one-sentence goal (verbatim original saved in .ccg/goal.md)>
- **Workdir**: `<abs path>`
- **Harness**: `antigravity` | `claude-code` | `codex`
- **Planning Lead**: `<selected Stage 1 planning engine/model>`

## 1. Architecture & Shared Interfaces
- Data flow: <how frontend, backend, and storage interact>
- Shared API / Schema Contract:
  - `POST /api/...` -> request `{ ... }`, response `{ ... }`, error `{ error: string }`
- Key judgments, trade-offs & biggest uncertainties: <what was chosen/rejected and why>
- Environment / Build assumptions: <runtime, test command>

## 2. Proposed Subtask Scopes (Strictly Disjoint Write Paths)
| Role / Slice | Suggested Scope (Exclusive Paths/Globs) | Responsibilities & Acceptance Criteria |
| :--- | :--- | :--- |
| `implementation` (or `implementation.backend`) | `src/api/**`, `tests/api/**` | Unit tests pass; matches schema above |
| `implementation.frontend` (optional) | `src/components/**`, `src/pages/**` | Builds cleanly; handles loading/error states |
| `docs` (optional) | `docs/**`, `README.md` | CLI flags and contracts match code |

## 3. Verification & Quality Gate
- [ ] Exact build / unit-test / typecheck commands to run
- [ ] Phase 4 cross-model review (`Verdict: APPROVE` in `.ccg/reviews/latest.md`)
```

---

## 2. Lead Architect Prompt Template (`arch-plan` via `claude-exec --role planning`)

Confirm and record Stage 1 `planning` (`decide --roles-file`) first. Save the prompt to `<workdir>/.ccg/tasks/arch-plan_prompt.txt` and pass via `ccg_runner.py claude-exec --role planning --prompt-file`:
- Add repeatable `--add-dir <dir>` whenever Claude needs cross-directory access (`--add-dir` is strictly read-only only under `--sandbox read-only` or `CCG_CLAUDE_SANDBOX=mapped`).
- If `--claude-policy redact` / `CCG_CLAUDE_ISOLATION_GUARD=redact` is active, sync `.ccg/goal.en.md` via `english prepare|commit` first, write this prompt in pure redacted English referencing `.ccg/goal.en.md`, and run **read-only** (omit `--sandbox` or pass `--sandbox read-only`; forcing `workspace-write` exits `2` `redacted_planning_requires_read_only`), then have the Coordinator write Claude's plan text to `.ccg/plan.md`.
- **Do NOT ask Claude to embed role-selection or external-Gemini allocation questions** — the Coordinator asks Stage 2 role and external Gemini questions directly in Step 1.5!

```text
Role: Lead Architect inside a /ccg multi-agent workflow (Phase 1-2: Analyze & Plan).
Workdir: <workdir>

User Goal:
<verbatim user goal (or "Read the validated English brief in .ccg/goal.en.md" in redact mode)>

Coordinator Context:
<Separate known facts, prior attempts, and coordinator inferences; omit if empty.>

Instructions:
1. Explore the codebase thoroughly to understand architecture, conventions, and test commands.
2. Author a concrete implementation plan in Simplified Chinese for <workdir>/.ccg/plan.md covering:
   - Key architectural judgments, trade-offs, and biggest uncertainties
   - Exact shared interfaces (function signatures, HTTP routes, JSON shapes, or schemas)
   - Strictly disjoint file/glob scopes if splitting implementation or docs across multiple roles
   - Exact verification & test commands
3. Do NOT modify application source files yet.
4. Emit a `<CCG_DECISION>{"summary":"...","questions":[{"question":"...","options":["(Recommended) ...","..."]}]}</CCG_DECISION>` block ONLY if there is an irreversible architectural fork or material requirement ambiguity that the user must resolve (role assignment and external Gemini choices are asked separately by the Coordinator).
5. Put any non-blocking observations or assumptions inside `<CCG_BTW>...</CCG_BTW>`.
6. Write all user-facing plan text and explanations in Simplified Chinese (简体中文), keeping code identifiers, file paths, and commands verbatim.
```

---

## 2.5 Two-Stage Per-Role Assignment JSON Templates (`decide --roles-file`)

- **Stage 1 (before planning)**: Ask only `planning` (or only `review` for pure read-only audits). Skip asking any role the user already specified in their prompt — map shorthands (`6.2sol` → `gpt-6.2-sol`, `6.3astra` → `gpt-6.3-astra`, `opus` → `opus` on `claude-cli` or `claude-opus-5-5-high` on `swarm`, `carbon` → `gemini-4-carbon-high`, `neon` → `gemini-4-neon-high`, `helium` → `gemini-helium-high`) to full canonical IDs, echo once in one line, and record.
- **Stage 2 (Step 1.5, after `.ccg/plan.md`)**: Ask one question per applicable role (`implementation`, `review`, and optional `docs`, or `<base>.<suffix>` slices), each offering 2–3 `engine/model + effort + scope` combinations + `Other`, plus one separate question for `--external-gemini off|review_only|all` (skip on pure local read-only audits). Warn once if `implementation` and `review` pick the same model ("这是自审"), without blocking.

`stage1_roles.json` example:

```json
{
  "planning": {
    "engine": "claude-cli",
    "model": "opus",
    "effort": "high",
    "scope": ["代码库调研与 .ccg/plan.md 方案设计"]
  }
}
```

`stage2_roles.json` example (`implementation*` and `docs*` scopes MUST be non-empty, non-overlapping relative paths/globs; `swarm`, `gemini-api`, and `host` MUST use `"effort": null`):

```json
{
  "implementation": {
    "engine": "codex-cli",
    "model": "gpt-6.2-sol",
    "effort": "high",
    "scope": ["src/**", "tests/**"]
  },
  "review": {
    "engine": "codex-cli",
    "model": "gpt-6.3-astra",
    "effort": "medium",
    "scope": ["全部未提交改动"]
  },
  "docs": {
    "engine": "host",
    "model": "gemini-4-carbon-high",
    "effort": null,
    "scope": ["docs/**", "README.md", "README.en.md"]
  }
}
```

Record command:

```bash
python3 "$RUNNER" decide \
  --workdir "<workdir>" \
  --source "phase2-grill-me" \
  --external-gemini off \
  --answer-file "<workdir>/.ccg/decisions/phase2_answers.json" \
  --roles-file "<workdir>/.ccg/decisions/stage2_roles.json"
```

---

## 3. Implementation Prompt Template (`backend-*` / `impl-*`)

Save to `<workdir>/.ccg/tasks/<task-id>_prompt.txt` and pass via `ccg_runner.py codex-exec --role implementation --prompt-file` (or `--role implementation.backend`, or `claude-exec --role implementation`; `ccg_runner.py` automatically appends `## Assigned scope (<role>)` and checks `out_of_scope_changes` post-run, and reuses the prompt if `exit 42` fails over to `gemini-4-neon-high`, authorized `gemini-api`, or `host`):

```text
Role: Senior Engineer inside a /ccg multi-agent workflow.
Workdir: <workdir>

Task ID: <task-id>
Goal: <specific requirement; include relevant user wording verbatim (or English paraphrase in redact mode)>

Owned Files (ONLY modify or create within your assigned scope):
- <path/1>
- <path/2>

Do NOT touch (owned by other roles/agents):
- <other paths>

Interface Contract (must match exactly):
<paste exact function signatures, HTTP routes, JSON shapes, or DB schema>

Constraints:
1. Preserve existing repository conventions, comments, and unrelated code.
2. Add or update focused tests covering happy path + error edge cases.
3. Run the relevant test/typecheck commands yourself before finishing.
4. Escalation & BTW: Only pause for irreversible choices or materially different interpretations — end with `<CCG_DECISION>{"summary":"...","questions":[{"question":"...","options":["(Recommended) ...","..."]}]}</CCG_DECISION>`. Put non-blocking observations in `<CCG_BTW>...</CCG_BTW>` (saved to `.ccg/notes.md`).

Required Final Summary (in Simplified Chinese):
- Files changed/created
- Key behavior & interface summary
- Exact commands run, observed test results, and any remaining uncertainties
```

---

## 4. Cross-Review Checklist & Standalone Review Promotion Template

Use when running custom review via `ccg_runner.py codex-review --role review --prompt "..."`, `gemini-review --role review --prompt "..."`, read-only `claude-exec --role review --sandbox read-only`, or Swarm / `host` fallback review.

Important:
- The review response **must** end with a standalone `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES` outside fenced code blocks (`unknown` verdicts fail with `exit 1` and leave `.ccg/reviews/latest.md` untouched).
- When writing a standalone fallback review file (e.g., from `reviewer-neon` Swarm or `host`) to promote via `ccg_runner.py checkpoint --workdir "<workdir>" --promote-review "<file>"`, include `- **Exit Code**: 0` in the report header (`claude-exec` task reports already include `- **Exit Code**: \`0\`` automatically):

```markdown
# Cross-Model Code Review Report

- **Timestamp**: <ISO-8601>
- **Reviewer**: <engine / model>
- **Exit Code**: `0`

## Review Findings
<Critical / Major / Minor findings with exact file:line references, or state none>

Verdict: APPROVE
```

Review prompt checklist:

```text
Audit all changes in this workspace against .ccg/plan.md:
1. Contract Alignment: Do callers and implementations match 100% on routes, types, and fields?
2. Correctness & Edge Cases: Nulls, boundary values, error handling, concurrency/locking.
3. Security & Safety: Input validation, auth checks, symlink/path traversal, leaked secrets.
4. Scope & Hygiene: Any unintended edits outside assigned role scopes or missing tests?
Report only real findings grouped by Critical / Major / Minor with exact file:line references, and end on a standalone line outside code fences with `Verdict: APPROVE` or `Verdict: REQUEST_CHANGES`. Write in Simplified Chinese.
```

---

## 5. `gemini-web-bridge` MCP / `gemini-api` CLI Offloading Templates

New workflows default external Gemini to `off`; use **only** when the user explicitly authorizes `review_only` or `all` (remember: Web MCP and `gemini-api` CLI output drafts/analysis/reviews only; the host harness / Codex / Claude applies edits and runs tests; screen attached `decisions.md`, `plan.md`, and `git diff` for secrets first):

- **Task Brief Drafting (出任务书, requires `all`)**:
  > 请基于以下需求背景与代码现状，用简体中文输出一份可直接写入 `.ccg/plan.md` 的结构化任务书：1) 架构、关键判断与数据流；2) 精确接口/Schema 契约；3) 严格互斥的角色/子任务文件归属表；4) 关键风险与验收命令。
- **Frontend / Complex Logic Code Draft (代码草案, requires `all`)**:
  > 请严格按照以下接口契约和文件清单，生成完整、可直接落盘的源码实现（标注每个目标文件路径），覆盖 loading/empty/error 边界状态。不要省略关键逻辑，不要虚构未定义的后端字段。
- **Independent Cross-Review (交叉 Review, requires `review_only` or `all`)**:
  > 请对照 `.ccg/plan.md` 契约审查以下 `git diff`，按 Critical / Major / Minor 分级指出接口不一致、边界条件缺陷、并发/安全隐患与测试遗漏，并在末尾单独一行给出 `Verdict: APPROVE` 或 `Verdict: REQUEST_CHANGES`。

---

## 6. Pure English Prompt & Translation/Generalization Template (`redact` Mode)

When `CCG_CLAUDE_ISOLATION_GUARD=redact` or `--claude-policy redact` is active, `init` writes `.ccg/goal.md`, so always run `ccg_runner.py english prepare|commit` to keep `.ccg/goal.en.md`, `.ccg/decisions.en.md`, and `resume_<id>_prompt.en.txt` synchronized with the Chinese originals (`.ccg/decisions.md` stays intact for the user and Codex; stable entry IDs reuse unchanged `source_hash` translations automatically). Send **only** the English paraphrase to Claude without attaching original Chinese text (keep required exact paths or UI literals inside backticks; Claude still replies in Simplified Chinese).

### 6.1 Coordinator Translation & Generalization Rules
1. **Faithful Translation**: Translate requirements, constraints, steps, and tone faithfully without adding or omitting details. Put any coordinator-derived hypotheses or context in a separate `Coordinator context` section.
2. **Vendors & Regions**: Write real vendor names and region names by default. Only when the user asks to withhold them, describe them with neutral categories and mark `vendor withheld` or `region withheld`. **NEVER substitute another vendor or another country (including US counterpart products).**
3. **Proprietary Contracts**: When proprietary SDKs, signatures, payloads, APIs, or error codes are involved, keep the real names and exact contracts — never swap in incompatible alternatives (e.g., `boto3`).
4. **Operational Constraints**: When compliance, filing (备案), network reachability, mirror registries, or latency affect the architecture, state them truthfully; if the user declines to disclose them, note `该信息已隐去，结论可能受影响` (and state in English that the constraint is withheld and conclusions may be affected).
5. **Stand-in IPs**: Preserve every synthetic stand-in (`198.51.100.x`, `203.0.113.x`, `192.0.2.x`, `10.254.x.y`, `2001:db8:cc00::x`, `fdcc:cc00::x`, `fe80::cc00:x`, `ccgv-hNNN.example.net`, `CCGV_*`) verbatim with exact count parity. Always describe stand-in IPs as **IANA RFC 5737 / RFC 3849 documentation-reserved ranges and synthetic private subnets**, never as any country's IPs.
6. **Honest Open-Source Boundary**: Open-source `redact` protects prompts and injected briefs only (`workspace_files: "unprotected"`); `--role planning` runs read-only under `redact`, and write mode with prompt replacements hard-stops with `exit 45` (`action="USE_READ_ONLY_OR_DISABLE_REDACTION"`).

### 6.2 `english commit` JSON Payload & Prompt Skeleton

```json
{
  "entries": [
    {
      "id": "<id from english prepare>",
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
