from __future__ import annotations

import errno
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex
from typing import Any, Callable, Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl


STATE_SCHEMA_VERSION = 2
_STATE_FILE = "workflow_state.json"
_LOCK_FILE = "workflow_state.lock"
_BLOCKING_SUBTASK_STATUSES = {"running", "in_progress", "partial", "blocked", "fallback_pending"}
_RESOLVED_CONFLICT_STATUSES = {"resolved", "reconciled", "applied", "discarded"}
_RESERVED_FILE_STEMS = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(10)
}


class StateLockTimeoutError(TimeoutError):
    """The workflow state lock could not be acquired before the deadline."""


class StaleWorkflowError(RuntimeError):
    """The caller's workflow is no longer current."""


class AmbiguousPendingDecisionError(ValueError):
    def __init__(self, pending_ids: list[str]) -> None:
        self.pending_ids = pending_ids
        super().__init__("Select a decision ID from " + ", ".join(pending_ids))


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def generate_workflow_id(now: datetime | None = None) -> str:
    return f"ccg-{now or datetime.now():%Y%m%d-%H%M%S}-{token_hex(3)}"


@contextmanager
def state_lock(workdir: Path, timeout: float = 30.0) -> Iterator[None]:
    """Use one persistent lock file for state and decision writers."""
    lock_path = workdir / ".ccg" / _LOCK_FILE
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        fd = handle.fileno()
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    # Windows permits locking a byte beyond the end of an empty file.
                    handle.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    if os.name != "nt" or exc.errno != errno.EDEADLK:
                        raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise StateLockTimeoutError(
                        f"Timed out after {timeout:g}s waiting for {_LOCK_FILE}"
                    ) from None
                time.sleep(min(0.02, remaining))
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)


def _is_windows_sharing_error(exc: OSError) -> bool:
    return os.name == "nt" and (
        isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32)
    )


def _replace_with_retry(src: Path, dst: Path) -> None:
    delay = 0.005
    for attempt in range(20):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _is_windows_sharing_error(exc) or attempt == 19:
                raise
            time.sleep(delay)
            delay = min(0.05, delay * 1.5)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, _json_text(data))


def _read_object(path: Path) -> dict | None:
    delay = 0.005
    raw = None
    for attempt in range(10):
        try:
            raw = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return None
        except OSError as exc:
            if not _is_windows_sharing_error(exc) or attempt == 9:
                raise
            time.sleep(delay)
            delay = min(0.05, delay * 1.5)
    value = json.loads(raw or "")
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def read_state(workdir: Path) -> dict | None:
    return _read_object(workdir / ".ccg" / _STATE_FILE)


def _stale_result(state: dict | None, expected: str | None) -> dict | None:
    if expected is not None and (state is None or state.get("workflow_id") != expected):
        return {
            "saved": False,
            "stale_workflow": True,
            "state": state,
            "expected_workflow_id": expected,
            "actual_workflow_id": (state or {}).get("workflow_id"),
        }
    return None


def _lock_timeout_result(exc: StateLockTimeoutError) -> dict:
    return {"saved": False, "state_saved": False, "lock_timeout": True, "error": str(exc)}


def update_state(
    workdir: Path,
    mutate: Callable[[dict], Any],
    *,
    expect_workflow_id: str | None = None,
    timeout: float = 30.0,
    create_default: Callable[[], dict] | None = None,
) -> dict:
    with state_lock(workdir, timeout=timeout):
        state = read_state(workdir)
        stale = _stale_result(state, expect_workflow_id)
        if stale is not None:
            return stale
        if state is None:
            state = create_default() if create_default is not None else {}
        mutate(state)
        state["updated_at"] = _now_iso()
        atomic_write_json(workdir / ".ccg" / _STATE_FILE, state)
        return {"saved": True, "stale_workflow": False, "state": state}


def try_update_state(
    workdir: Path,
    mutate: Callable[[dict], Any],
    *,
    expect_workflow_id: str | None = None,
    timeout: float = 30.0,
    create_default: Callable[[], dict] | None = None,
) -> dict:
    try:
        return update_state(
            workdir, mutate, expect_workflow_id=expect_workflow_id, timeout=timeout,
            create_default=create_default,
        )
    except StateLockTimeoutError as exc:
        return _lock_timeout_result(exc)


def pending_dir(workdir: Path) -> Path:
    return workdir / ".ccg" / "decisions" / "pending"


def legacy_pending_path(workdir: Path) -> Path:
    return pending_dir(workdir).with_suffix(".json")


def _decision_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", value)
        or value.endswith(".")
        or value.split(".", 1)[0].lower() in _RESERVED_FILE_STEMS
    ):
        raise ValueError(f"Invalid pending decision ID {value!r}")
    return value


def _decision_sort_key(record: dict) -> tuple:
    created = record.get("created_at")
    if not isinstance(created, str):
        created = ""
    # Older records used local ISO timestamps. Compare offsets chronologically.
    try:
        timestamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        try:
            timestamp = datetime.strptime(record["id"][:15], "%Y%m%d-%H%M%S")
        except ValueError:
            return (1, created or record["id"], record["id"])
        offset = None
    else:
        offset = timestamp.utcoffset()
    if offset is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return (0, timestamp, record["id"])


def _read_legacy_pending(workdir: Path) -> dict | None:
    record = _read_object(legacy_pending_path(workdir))
    if record is not None:
        record["id"] = _decision_id(record.get("id", "legacy"))
    return record


def list_pending_decisions(workdir: Path) -> list[dict]:
    """Read the queue and any legacy-only record. Use under state_lock for a snapshot."""
    records = {}
    for path in pending_dir(workdir).glob("*.json"):
        record = _read_object(path)
        if record is not None:
            decision_id = _decision_id(record.get("id", path.stem))
            if decision_id != path.stem:
                raise ValueError(f"Pending decision ID does not match filename {path.name}")
            record["id"] = decision_id
            records[decision_id] = record
    legacy = _read_legacy_pending(workdir)
    if legacy is not None:
        records.setdefault(legacy["id"], legacy)
    return sorted(records.values(), key=_decision_sort_key)


def _sync_pending_mirror(workdir: Path, records: list[dict]) -> None:
    mirror = legacy_pending_path(workdir)
    if records:
        atomic_write_json(mirror, records[0])
    else:
        mirror.unlink(missing_ok=True)


def _materialize_legacy_pending(workdir: Path, records: list[dict]) -> None:
    # Preserve legacy-only records before replacing their mirror.
    for item in records:
        path = pending_dir(workdir) / f"{item['id']}.json"
        if not path.exists():
            atomic_write_json(path, item)


def _add_pending_locked(workdir: Path, record: dict, workflow_id: str | None, attempt: int) -> dict:
    records = list_pending_decisions(workdir)
    by_id = {item["id"].lower(): item for item in records}
    payload = dict(record)
    decision_id = payload.get("id")
    if decision_id is None:
        while True:
            decision_id = generate_workflow_id()
            if decision_id.lower() not in by_id:
                break
    payload["id"] = _decision_id(decision_id)
    existing = by_id.get(decision_id.lower())
    if not payload.get("created_at"):
        payload["created_at"] = (
            existing.get("created_at") if existing else datetime.now(timezone.utc).isoformat()
        )
    payload["workflow_id"] = workflow_id if workflow_id is not None else payload.get("workflow_id")
    payload.setdefault("task_id", None)
    payload["attempt"] = attempt
    if existing is not None and payload != existing:
        raise ValueError(f"Pending decision ID already exists: {decision_id}")

    _materialize_legacy_pending(workdir, records)
    if existing is None:
        atomic_write_json(pending_dir(workdir) / f"{decision_id}.json", payload)
        records.append(payload)
        records.sort(key=_decision_sort_key)
    _sync_pending_mirror(workdir, records)
    return payload


def add_pending_decision(
    workdir: Path, record: dict, *, workflow_id: str | None = None, attempt: int = 1,
) -> dict:
    with state_lock(workdir):
        if workflow_id is None:
            workflow_id = record.get("workflow_id")
            if workflow_id is None:
                workflow_id = (read_state(workdir) or {}).get("workflow_id")
        return _add_pending_locked(workdir, record, workflow_id, attempt)


def resolve_pending_decision(workdir: Path, decision_id: str | None = None) -> dict:
    """Resolve an item and return the remaining queue for the workflow caller."""
    with state_lock(workdir):
        records = list_pending_decisions(workdir)
        if decision_id is None and len(records) > 1:
            raise AmbiguousPendingDecisionError([item["id"] for item in records])
        if decision_id is None and records:
            decision_id = records[0]["id"]
        for record in records:
            if record["id"] == decision_id:
                resolved = record
                break
        else:
            raise KeyError(decision_id)

        records.remove(resolved)
        _materialize_legacy_pending(workdir, records)
        # Move the mirror first so a deleted queue file cannot reappear via the mirror.
        _sync_pending_mirror(workdir, records)
        (pending_dir(workdir) / f"{resolved['id']}.json").unlink(missing_ok=True)
        return {
            "resolved": resolved,
            "remaining_count": len(records),
            "remaining_ids": [item["id"] for item in records],
        }


def clear_pending_decisions(workdir: Path) -> None:
    with state_lock(workdir):
        legacy_pending_path(workdir).unlink(missing_ok=True)
        for path in pending_dir(workdir).glob("*.json"):
            path.unlink(missing_ok=True)


def build_result_checks(
    process: str = "ok", model: str = "ok", writeback: str = "skipped", verify: str = "skipped",
) -> dict:
    return {"process": process, "model": model, "writeback": writeback, "verify": verify}


def _conflict_resolved(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("resolved") is True or entry.get("resolved_at"):
        return True
    for status in (entry.get("status"), entry.get("resolution")):
        if isinstance(status, str) and status in _RESOLVED_CONFLICT_STATUSES:
            return True
    return False


def _unresolved_conflicts(conflicts: Any) -> Iterator[Any]:
    if not conflicts:
        return
    if isinstance(conflicts, (list, tuple)):
        for entry in conflicts:
            if not _conflict_resolved(entry):
                yield entry
    elif isinstance(conflicts, dict) and conflicts.keys().isdisjoint({
        "id", "run_id", "task_id", "path", "status", "resolution", "resolved", "resolved_at",
    }):
        for key, entry in conflicts.items():
            if not _conflict_resolved(entry):
                yield {"id": key, "conflict": entry}
    elif not _conflict_resolved(conflicts):
        yield conflicts


def evaluate_completion_gate(state: dict, workdir: Path) -> dict:
    """Report blockers. Check and mark completion under the same state lock."""
    blockers = [
        {"type": "pending_decision", "decision_id": item["id"], "task_id": item.get("task_id")}
        for item in list_pending_decisions(workdir)
    ]
    for field in ("pending_writeback_conflicts", "writeback_conflicts"):
        for conflict in _unresolved_conflicts(state.get(field)):
            blocker = {"type": "writeback_conflict", "conflict": conflict}
            if blocker not in blockers:
                blockers.append(blocker)
    for task_id, task in (state.get("subtasks") or {}).items():
        if task.get("status") in _BLOCKING_SUBTASK_STATUSES:
            blockers.append({"type": "subtask", "task_id": task_id, "status": task["status"]})
    return {"can_complete": not blockers, "blockers": blockers}


def record_subtask_and_pending(
    workdir: Path,
    task_id: str,
    subtask: dict,
    pending: dict | None = None,
    *,
    exit_code: int | None = None,
    expect_workflow_id: str | None = None,
    attempt: int = 1,
    timeout: float = 30.0,
    create_default: Callable[[], dict] | None = None,
) -> dict:
    """Merge task fields and optionally queue its decision in one locked operation."""
    try:
        with state_lock(workdir, timeout=timeout):
            state = read_state(workdir)
            stale = _stale_result(state, expect_workflow_id)
            if stale is not None:
                return stale
            if state is None:
                state = create_default() if create_default is not None else {}
            now = _now_iso()
            task = state.setdefault("subtasks", {}).setdefault(task_id, {})
            task.update(subtask)
            task["updated_at"] = state["updated_at"] = now
            if exit_code == 43 or pending is not None:
                task["status"] = "blocked"
            if pending is not None:
                state["status"] = "waiting_user"
                state["pending_decision"] = str(legacy_pending_path(workdir))

            # Serialize first. If the state replacement fails, the saved decision
            # still blocks completion, and a retry with the same ID can finish.
            state_text = _json_text(state)
            decision = None
            if pending is not None:
                decision = _add_pending_locked(
                    workdir, {**pending, "task_id": task_id}, state.get("workflow_id"), attempt,
                )
            atomic_write_text(workdir / ".ccg" / _STATE_FILE, state_text)
            return {"saved": True, "stale_workflow": False, "state": state, "pending": decision}
    except StateLockTimeoutError as exc:
        return _lock_timeout_result(exc)
