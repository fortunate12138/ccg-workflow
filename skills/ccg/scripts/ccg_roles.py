from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import PureWindowsPath
from typing import Callable

if __package__:
    from .ccg_state import STATE_SCHEMA_VERSION
else:
    from ccg_state import STATE_SCHEMA_VERSION


VALID_BASE_ROLES = ("planning", "implementation", "review", "docs")
VALID_ROLE_POLICIES = ("required", "optional")
VALID_ENGINES = ("codex-cli", "claude-cli", "swarm", "gemini-api", "host")
ENGINE_EFFORTS = {
    "codex-cli": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "claude-cli": ("low", "medium", "high", "max"),
    "swarm": None,
    "gemini-api": None,
    "host": None,
}
COMMAND_ENGINE_MAP = {
    "codex-exec": "codex-cli",
    "codex-review": "codex-cli",
    "claude-exec": "claude-cli",
    "gemini-exec": "gemini-api",
    "gemini-review": "gemini-api",
}
DEFAULT_COMMAND_ROLE = {
    "codex-exec": "implementation",
    "codex-review": "review",
    "gemini-review": "review",
}

_ROLE_NAME = re.compile(r"(?:%s)(?:\.[a-z0-9_-]+)?" % "|".join(VALID_BASE_ROLES))
_WRITE_ROLES = {"implementation", "docs"}
_NON_MODEL_DIAGNOSTIC = r"(?!\s+(?:output|response|report|result|file|cache|api key)\b)"
_MODEL_OR_EFFORT_ERROR = re.compile(
    r"\b(?:invalid|unknown|unrecognized|unsupported|unavailable|nonexistent)\s+"
    r"(?:requested\s+)?(?:model\b" + _NON_MODEL_DIAGNOSTIC + r"|"
    r"(?:reasoning\s+)?effort\b)"
    r"|\bmodel\b" + _NON_MODEL_DIAGNOSTIC + r"[^\n]{0,100}?\b(?:not found|does not exist|is (?:invalid|unknown|"
    r"(?:not |un)supported|not available))\b"
    r"|\bno such model\b"
    r"|\b(?:reasoning[ _-]+)?effort\b[^\n]{0,100}?\b(?:is (?:invalid|"
    r"(?:not |un)supported)|must be (?:one of|a valid))\b"
    r"|\b(?:invalid|unsupported) value\b[^\n]{0,100}?"
    r"\b(?:model(?:[_-]reasoning[_-]effort)?|reasoning[_ -]effort)\b"
    r"|\b(?:model[_-]not[_-]found|invalid[_-]model|unsupported[_-]reasoning[_-]effort|"
    r"invalid[_-]effort)\b",
    re.IGNORECASE,
)


class RoleValidationError(ValueError):
    exit_code = 2

    def __init__(self, code: str, **details) -> None:
        self.code = code
        self.details = details
        super().__init__(code)

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, "error": self.code, **self.details}


class RoleAssignmentConflictError(RuntimeError):
    exit_code = 2

    def __init__(self, code: str, **details) -> None:
        self.code = code
        self.details = details
        super().__init__(code)

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, "error": self.code, "started": False, **self.details}


class RoleAssignmentRequiredError(RuntimeError):
    exit_code = 43
    action = "ASK_ROLE_ASSIGNMENTS"
    started = False

    def __init__(self, role: str | None, *, command: str | None = None) -> None:
        self.role = self.missing_role = role
        self.details = {
            "role": role, "missing_role": role, "command": command,
            "action": self.action, "started": self.started,
        }
        super().__init__(self.action)

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, **self.details}


def validate_role_name(role: str) -> str:
    if not isinstance(role, str) or _ROLE_NAME.fullmatch(role) is None:
        raise RoleValidationError("invalid_role_name", role=role)
    return role


def _is_write_role(role: str) -> bool:
    return role.partition(".")[0] in _WRITE_ROLES


def _normalize_path_pattern(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a non-empty relative path or glob")
    value = value.replace("\\", "/")
    parts = value.split("/")
    if (value.startswith("/") or PureWindowsPath(value).drive or ".." in parts
            or any(ord(char) < 32 or char in '<>:"|' for char in value)):
        raise ValueError("Expected a portable relative path or glob")
    normalized = "/".join(part for part in parts if part and part != ".")
    if not normalized:
        return "."
    return normalized + ("/" if value.endswith("/") else "")


def _normalize_write_scope(role: str, scope: list[str] | None) -> list[str]:
    if not isinstance(scope, list) or not scope:
        raise RoleValidationError("invalid_write_scope", role=role, scope=scope)
    try:
        return [_normalize_path_pattern(value) for value in scope]
    except ValueError as exc:
        raise RoleValidationError("invalid_write_scope", role=role, scope=scope, reason=str(exc)) from exc


def validate_role_assignment(
    role: str,
    spec: dict,
    *,
    external_gemini_authorized: bool | None = None,
    known_codex_models: set[str] | None = None,
) -> tuple[dict, list[str]]:
    validate_role_name(role)
    if not isinstance(spec, dict):
        raise RoleValidationError("invalid_role_assignment", role=role, assignment=spec)
    engine = spec.get("engine")
    if engine not in VALID_ENGINES:
        raise RoleValidationError("invalid_engine", role=role, engine=engine)
    if engine == "gemini-api" and external_gemini_authorized is False:
        raise RoleValidationError("external_gemini_unauthorized", role=role, engine=engine)

    model = spec.get("model")
    if not isinstance(model, str) or not model.strip() or any(char.isspace() for char in model.strip()):
        raise RoleValidationError("invalid_model", role=role, engine=engine, model=model)
    model = model.strip()
    effort = spec.get("effort")
    allowed = ENGINE_EFFORTS[engine]
    if (allowed is None and effort is not None) or (allowed is not None and effort not in allowed):
        raise RoleValidationError("invalid_effort", role=role, engine=engine, effort=effort,
                                  allowed_efforts=allowed)

    scope = spec.get("scope")
    if _is_write_role(role):
        scope = _normalize_write_scope(role, scope)
    else:
        if scope is None:
            scope = []
        elif isinstance(scope, str):
            scope = [scope]
        if not isinstance(scope, list) or any(not isinstance(item, str) or not item.strip() for item in scope):
            raise RoleValidationError("invalid_scope", role=role, scope=scope)
        scope = list(scope)
    warnings = []
    if engine == "codex-cli" and known_codex_models is not None and model not in known_codex_models:
        warnings.append(f"{role}: Codex model {model!r} is absent from the known model list.")
    return {"engine": engine, "model": model, "effort": effort, "scope": scope}, warnings


def _scope_parts(scope: str) -> tuple[str, ...]:
    if scope == ".":
        return ("**",)
    parts = tuple(scope.rstrip("/").split("/"))
    if scope.endswith("/") or not any(char in scope for char in "*?["):
        return (*parts, "**")
    return parts


def _patterns_share_match(
    left: tuple[str, ...],
    right: tuple[str, ...],
    star: str,
    tokens_share_match: Callable[[str, str], bool],
) -> bool:
    """Walk both glob patterns together. A star can skip or consume a token."""
    todo = [(0, 0, False)]
    seen = set()
    while todo:
        i, j, consumed = todo.pop()
        if (i, j, consumed) in seen:
            continue
        seen.add((i, j, consumed))
        if i == len(left) and j == len(right):
            if consumed:
                return True
            continue
        a = left[i] if i < len(left) else None
        b = right[j] if j < len(right) else None
        if a == star:
            todo.append((i + 1, j, consumed))
        if b == star:
            todo.append((i, j + 1, consumed))
        if a is not None and b is not None and tokens_share_match(a, b):
            todo.append((i if a == star else i + 1, j if b == star else j + 1, True))
    return False


def _glob_tokens(pattern: str) -> tuple[str, ...]:
    # A class first permits an optional negation and a literal initial ']'.
    tokens = []
    index = 0
    while index < len(pattern):
        end = index + 1
        if pattern[index] == "[":
            start = end + (pattern[end:end + 1] == "!")
            start += pattern[start:start + 1] == "]"
            close = pattern.find("]", start)
            if close != -1:
                end = close + 1
        tokens.append(pattern[index:end])
        index = end
    return tuple(tokens)


def _characters_share_match(left: str, right: str) -> bool:
    # Character class membership can only change at one of the endpoints.
    forbidden = {"/", "\\", '\x00'}
    endpoints = {0, *map(ord, left + right), *map(ord, forbidden)}
    candidates = endpoints | {point + 1 for point in endpoints if point < 0x10FFFF}
    return any(
        char not in forbidden and fnmatchcase(char, left) and fnmatchcase(char, right)
        for char in map(chr, candidates)
    )


@lru_cache(maxsize=1024)
def _segments_share_match(left: str, right: str) -> bool:
    if left == "**":
        left = "*"
    if right == "**":
        right = "*"
    if not any(char in left for char in "*?["):
        return fnmatchcase(left, right)
    if not any(char in right for char in "*?["):
        return fnmatchcase(right, left)
    return _patterns_share_match(
        _glob_tokens(left), _glob_tokens(right), "*", _characters_share_match,
    )


def check_write_scope_overlaps(assignments: dict[str, dict]) -> list[dict]:
    writes = []
    for role, spec in assignments.items():
        validate_role_name(role)
        if _is_write_role(role):
            scope = _normalize_write_scope(role, spec.get("scope"))
            writes.append((role, [(item, _scope_parts(item)) for item in scope]))
    overlaps = []
    for index, (role, scope) in enumerate(writes):
        for other_role, other_scope in writes[index + 1:]:
            for pattern, parts in scope:
                for other_pattern, other_parts in other_scope:
                    if _patterns_share_match(parts, other_parts, "**", _segments_share_match):
                        overlaps.append({"roles": [role, other_role], "scopes": [pattern, other_pattern]})
    if overlaps:
        raise RoleValidationError("overlapping_write_scope", overlaps=overlaps)
    return overlaps


def reset_role_assignments_for_init(old_state: dict | None, *, role_policy: str) -> dict:
    """Return role fields to include in the newly initialized workflow."""
    if role_policy not in VALID_ROLE_POLICIES:
        raise RoleValidationError("invalid_role_policy", role_policy=role_policy)
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "role_policy": role_policy,
        "role_assignments": {},
        "role_assignment_meta": {
            "revision": 0,
            "source": None,
            "decided_at": None,
            "previous": deepcopy((old_state or {}).get("role_assignments") or {}),
        },
    }


def merge_role_assignments(
    state: dict,
    incoming: dict[str, dict],
    *,
    source: str = "user_decision",
    external_gemini_authorized: bool | None = None,
    known_codex_models: set[str] | None = None,
) -> tuple[dict, list[str]]:
    """Return an updated state and warnings after validating the whole assignment map."""
    if not isinstance(incoming, dict):
        raise RoleValidationError("invalid_role_assignments", assignments=incoming)
    assignments = {}
    warnings = []
    for role, spec in {**(state.get("role_assignments") or {}), **incoming}.items():
        assignments[role], role_warnings = validate_role_assignment(
            role, spec, external_gemini_authorized=external_gemini_authorized,
            known_codex_models=known_codex_models,
        )
        warnings.extend(role_warnings)
    check_write_scope_overlaps(assignments)

    meta = dict(state.get("role_assignment_meta") or {})
    meta.setdefault("previous", {})
    meta.update(
        revision=meta.get("revision", 0) + 1, source=source,
        decided_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    )
    return {
        **state, "schema_version": STATE_SCHEMA_VERSION, "role_assignments": assignments,
        "role_assignment_meta": meta,
    }, warnings


def format_roles_markdown(assignments: dict, meta: dict) -> str:
    lines = [f"### Role assignments (revision {meta.get('revision', 0)})"]
    if meta.get("source"):
        lines.append(f"- Source: {meta['source']}")
    if meta.get("decided_at"):
        lines.append(f"- Decided at: {meta['decided_at']}")
    for role, spec in sorted(assignments.items()):
        effort = f", effort `{spec['effort']}`" if spec.get("effort") is not None else ""
        lines.append(f"- `{role}`: `{spec['engine']}`, model `{spec['model']}`{effort}")
        for scope in spec.get("scope", []):
            lines.append(f"  - Scope: {scope}")
    return "\n".join(lines) + "\n"


def resolve_role_for_command(command: str, explicit_role: str | None, state: dict | None) -> str | None:
    """Pick an explicit role or a command default. Binding enforces the state's policy."""
    return validate_role_name(explicit_role) if explicit_role is not None else DEFAULT_COMMAND_ROLE.get(command)


def resolve_execution_binding(
    command: str,
    state: dict | None,
    *,
    explicit_role: str | None = None,
    cli_model: str | None = None,
    cli_effort: str | None = None,
    fallback_model: str | None = None,
    fallback_effort: str | None = None,
    fallback_source: str = "builtin",
) -> dict:
    if command not in COMMAND_ENGINE_MAP:
        raise RoleValidationError("invalid_command", command=command)
    engine = COMMAND_ENGINE_MAP[command]
    state = state or {}
    role = resolve_role_for_command(command, explicit_role, state)
    assigned = (state.get("role_assignments") or {}).get(role)
    if assigned is None:
        if state.get("role_policy") == "required":
            raise RoleAssignmentRequiredError(role, command=command)
        return {
            "role": role, "engine": engine, "requested_model": cli_model or fallback_model,
            "requested_effort": cli_effort or fallback_effort,
            "model_source": "cli_flag" if cli_model else fallback_source,
            "assignment_revision": None, "scope": [],
        }

    expected_engine = assigned["engine"]
    model = assigned["model"]
    effort = assigned.get("effort")
    if engine != expected_engine:
        raise RoleAssignmentConflictError(
            "role_engine_mismatch", role=role, command=command, expected_engine=expected_engine,
            expected_commands=[cmd for cmd, target in COMMAND_ENGINE_MAP.items() if target == expected_engine],
            expected_model=model, expected_effort=effort,
        )
    if (cli_model is not None and cli_model != model) or (cli_effort is not None and cli_effort != effort):
        raise RoleAssignmentConflictError(
            "role_assignment_conflict", role=role, command=command, expected_engine=engine,
            expected_model=model, expected_effort=effort, requested_model=cli_model,
            requested_effort=cli_effort,
        )
    return {
        "role": role, "engine": engine, "requested_model": model, "requested_effort": effort,
        "model_source": "user_decision",
        "assignment_revision": (state.get("role_assignment_meta") or {}).get("revision"),
        "scope": list(assigned.get("scope", [])),
    }


def _scope_matches_path(parts: tuple[str, ...], path: tuple[str, ...]) -> bool:
    # Each position is the number of path components consumed so far.
    positions = {0}
    for pattern in parts:
        if not positions:
            return False
        if pattern == "**":
            positions = set(range(min(positions), len(path) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(path) and fnmatchcase(path[i], pattern)}
    return len(path) in positions


def find_out_of_scope_changes(changed_paths: list[str], scope: list[str]) -> list[str]:
    patterns = [_scope_parts(_normalize_path_pattern(value)) for value in scope]
    unexpected = []
    for path in changed_paths:
        try:
            parts = tuple(_normalize_path_pattern(path).rstrip("/").split("/"))
        except ValueError:
            unexpected.append(path)
            continue
        if not any(_scope_matches_path(pattern, parts) for pattern in patterns):
            unexpected.append(path)
    return unexpected


def classify_model_or_effort_error(text: str) -> bool:
    """Recognize model or effort errors in a diagnostic supplied by the caller."""
    return bool(_MODEL_OR_EFFORT_ERROR.search(text))
