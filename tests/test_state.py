from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "ccg" / "scripts"))
import ccg_state as state


def _worker(action: str, workdir: Path, name: str) -> None:
    if action == "hold":
        with state.state_lock(workdir):
            print("locked", flush=True)
            sys.stdin.readline()
        return

    sys.stdin.readline()
    if action == "checkpoint":
        def mutate(current: dict) -> None:
            time.sleep(0.01)
            current.setdefault("subtasks", {})[name] = {"status": "done"}

        result = state.update_state(workdir, mutate, expect_workflow_id="workflow")
        if not result["saved"]:
            raise RuntimeError(result)
    elif action == "ask":
        state.add_pending_decision(
            workdir, {"id": f"ask-{name}", "task_id": f"task-{name}",
                      "created_at": f"2026-01-01T00:00:0{name}+00:00"},
            workflow_id="workflow", attempt=int(name),
        )
    else:
        raise ValueError(action)


class StateTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.workdir = Path(temp.name)
        self.ccg = self.workdir / ".ccg"
        self.path = self.ccg / "workflow_state.json"

    def _spawn(self, action: str, name: str = "") -> subprocess.Popen:
        child = subprocess.Popen(
            [sys.executable, "-B", __file__, "--worker", action, str(self.workdir), name],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8",
        )

        def reap() -> None:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)

        self.addCleanup(reap)
        return child

    def _finish(self, child: subprocess.Popen) -> None:
        _, errors = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, errors)

    def _run_workers(self, action: str, names: list[str]) -> None:
        workers = [self._spawn(action, name) for name in names]
        for worker in workers:
            worker.stdin.write("go\n")
            worker.stdin.flush()
        for worker in workers:
            self._finish(worker)

    def test_schema_and_workflow_id(self) -> None:
        self.assertEqual(state.STATE_SCHEMA_VERSION, 2)
        stamp = datetime(2026, 3, 4, 5, 6, 7)
        with mock.patch.object(state, "token_hex", side_effect=["123abc", "654def"]) as suffix:
            self.assertEqual(state.generate_workflow_id(stamp), "ccg-20260304-050607-123abc")
            self.assertEqual(state.generate_workflow_id(stamp), "ccg-20260304-050607-654def")
            self.assertEqual(suffix.call_args_list, [mock.call(3), mock.call(3)])
        self.assertRegex(state.generate_workflow_id(), r"^ccg-\d{8}-\d{6}-[0-9a-f]{6}$")
        self.assertTrue(issubclass(state.StaleWorkflowError, RuntimeError))

    def test_atomic_utf8_and_cleanup_on_failed_replace(self) -> None:
        with mock.patch.object(state.os, "fsync", wraps=os.fsync) as fsync:
            state.atomic_write_text(self.path, "第一行\n第二行\n")
            fsync.assert_called_once()
        original = self.path.read_bytes()
        self.assertEqual(original, "第一行\n第二行\n".encode("utf-8"))
        with mock.patch.object(state.os, "replace", side_effect=OSError("replace failed")) as replace:
            with self.assertRaisesRegex(OSError, "replace failed"):
                state.atomic_write_json(self.path, {"label": "草稿"})
            self.assertEqual(replace.call_args.args[0].parent, self.path.parent)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.ccg.iterdir()), [self.path])
        state.atomic_write_json(self.path, ["已保存"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), ["已保存"])

    def test_read_create_update_and_failed_mutation(self) -> None:
        self.assertIsNone(state.read_state(self.workdir))
        create = mock.Mock(return_value={"workflow_id": "workflow", "notes": ["keep"]})
        result = state.update_state(
            self.workdir, lambda data: data.update(goal="示例"), create_default=create,
        )
        self.assertTrue(result["saved"])
        self.assertFalse(result["stale_workflow"])
        self.assertEqual(state.read_state(self.workdir), result["state"])
        datetime.fromisoformat(result["state"]["updated_at"])
        self.assertEqual(result["state"]["notes"], ["keep"])
        self.assertTrue((self.ccg / "workflow_state.lock").exists())

        def fail(data: dict) -> None:
            data["goal"] = "invalid"
            raise RuntimeError("mutation failed")

        with self.assertRaisesRegex(RuntimeError, "mutation failed"):
            state.update_state(self.workdir, fail, create_default=create)
        create.assert_called_once_with()
        self.assertEqual(state.read_state(self.workdir), result["state"])
        state.atomic_write_text(self.path, "{")
        with self.assertRaises(json.JSONDecodeError):
            state.update_state(self.workdir, lambda data: data.clear())
        self.assertEqual(self.path.read_bytes(), b"{")

    def test_stale_workflow_never_mutates_or_writes(self) -> None:
        current = {"workflow_id": "ccg-20260101-010203", "updated_at": "original"}
        state.atomic_write_json(self.path, current)
        original = self.path.read_bytes()
        mutate = mock.Mock()
        create = mock.Mock()
        stale = state.try_update_state(
            self.workdir, mutate, expect_workflow_id="older", create_default=create,
        )
        self.assertEqual(stale, {
            "saved": False, "stale_workflow": True, "state": current,
            "expected_workflow_id": "older", "actual_workflow_id": current["workflow_id"],
        })
        mutate.assert_not_called()
        create.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_deleted_workflow_rejects_background_updates_and_decisions(self) -> None:
        workflow_id = "background-workflow"
        state.atomic_write_json(self.path, {"workflow_id": workflow_id})
        self.path.unlink()

        mutate = mock.Mock()
        updated = state.update_state(self.workdir, mutate, expect_workflow_id=workflow_id)
        recorded = state.record_subtask_and_pending(
            self.workdir, "task", {"status": "done"}, {"id": "ask"}, expect_workflow_id=workflow_id,
        )
        for result in (updated, recorded):
            self.assertEqual(result, {
                "saved": False, "stale_workflow": True, "state": None,
                "expected_workflow_id": workflow_id, "actual_workflow_id": None,
            })
        mutate.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertFalse(state.legacy_pending_path(self.workdir).exists())
        self.assertEqual(state.list_pending_decisions(self.workdir), [])

    def test_lock_timeout_and_reacquisition_across_processes(self) -> None:
        child = self._spawn("hold")
        self.assertEqual(child.stdout.readline().strip(), "locked")
        mutate = mock.Mock()
        with self.assertRaises(state.StateLockTimeoutError):
            state.update_state(self.workdir, mutate, timeout=0)
        result = state.try_update_state(self.workdir, mutate, timeout=0.04)
        self.assertEqual(result, {
            "saved": False, "state_saved": False, "lock_timeout": True,
            "error": "Timed out after 0.04s waiting for workflow_state.lock",
        })
        blocked = state.record_subtask_and_pending(self.workdir, "task", {}, timeout=0)
        self.assertTrue(blocked["lock_timeout"])
        mutate.assert_not_called()
        self.assertIsNone(state.read_state(self.workdir))
        self._finish(child)
        with self.assertRaisesRegex(RuntimeError, "release on failure"):
            with state.state_lock(self.workdir, timeout=0):
                raise RuntimeError("release on failure")
        self.assertTrue(state.try_update_state(self.workdir, mutate, timeout=0)["saved"])
        self.assertTrue((self.ccg / "workflow_state.lock").is_file())

    def test_twenty_processes_update_distinct_subtasks(self) -> None:
        state.atomic_write_json(self.path, {"workflow_id": "workflow", "goal": "keep", "subtasks": {}})
        names = [f"task-{index}" for index in range(20)]
        self._run_workers("checkpoint", names)
        saved = state.read_state(self.workdir)
        self.assertEqual(saved["goal"], "keep")
        self.assertEqual(saved["workflow_id"], "workflow")
        self.assertEqual(saved["subtasks"], {name: {"status": "done"} for name in names})

    def test_windows_lock_retries_and_unlocks_byte_zero(self) -> None:
        calls = []

        def locking(fd: int, mode: int, length: int) -> None:
            calls.append((mode, length, os.lseek(fd, 0, os.SEEK_CUR)))
            if len(calls) == 1:
                raise OSError(errno.EACCES, "byte in use")

        windows = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
        with mock.patch.object(state, "os", SimpleNamespace(name="nt")), mock.patch.object(
            state, "msvcrt", windows, create=True,
        ), mock.patch.object(state.time, "sleep") as backoff:
            with state.state_lock(self.workdir):
                self.assertEqual(calls, [(2, 1, 0), (2, 1, 0)])
            backoff.assert_called_once()
        self.assertEqual(calls[-1], (0, 1, 0))
        self.assertTrue((self.ccg / "workflow_state.lock").exists())

    def test_concurrent_decisions_require_an_id_and_advance_mirror(self) -> None:
        self._run_workers("ask", ["2", "1"])
        directory = state.pending_dir(self.workdir)
        mirror = state.legacy_pending_path(self.workdir)
        self.assertEqual(directory, self.ccg / "decisions" / "pending")
        self.assertEqual(mirror, self.ccg / "decisions" / "pending.json")
        self.assertEqual({file.name for file in directory.iterdir()}, {"ask-1.json", "ask-2.json"})
        pending = state.list_pending_decisions(self.workdir)
        self.assertEqual([item["id"] for item in pending], ["ask-1", "ask-2"])
        for index, decision in enumerate(pending, start=1):
            self.assertEqual(decision["workflow_id"], "workflow")
            self.assertEqual(decision["task_id"], f"task-{index}")
            self.assertEqual(decision["attempt"], index)
        self.assertEqual(json.loads(mirror.read_text(encoding="utf-8")), pending[0])
        with self.assertRaises(state.AmbiguousPendingDecisionError) as raised:
            state.resolve_pending_decision(self.workdir)
        self.assertEqual(raised.exception.pending_ids, ["ask-1", "ask-2"])
        with self.assertRaises(KeyError):
            state.resolve_pending_decision(self.workdir, "unknown")
        self.assertEqual(state.resolve_pending_decision(self.workdir, "ask-1"), {
            "resolved": pending[0], "remaining_count": 1, "remaining_ids": ["ask-2"],
        })
        self.assertEqual(json.loads(mirror.read_text(encoding="utf-8")), pending[1])
        self.assertEqual(state.resolve_pending_decision(self.workdir), {
            "resolved": pending[1], "remaining_count": 0, "remaining_ids": [],
        })
        self.assertFalse(mirror.exists())
        self.assertEqual(list(directory.iterdir()), [])

    def test_legacy_only_migration_order_and_clear(self) -> None:
        mirror = state.legacy_pending_path(self.workdir)
        legacy = {"id": "older", "created_at": "2026-01-01T08:03:00+08:00", "task_id": "review"}
        state.atomic_write_json(mirror, legacy)
        self.assertEqual(state.list_pending_decisions(self.workdir), [legacy])
        state.atomic_write_json(self.path, {"workflow_id": "workflow"})
        newer = state.add_pending_decision(self.workdir, {
            "id": "newer", "created_at": "2026-01-01T00:04:00Z", "task_id": "docs",
        })
        self.assertEqual(newer["workflow_id"], "workflow")
        self.assertEqual(state.list_pending_decisions(self.workdir), [legacy, newer])
        self.assertTrue((state.pending_dir(self.workdir) / "older.json").is_file())
        state.clear_pending_decisions(self.workdir)
        state.clear_pending_decisions(self.workdir)
        self.assertEqual(state.list_pending_decisions(self.workdir), [])
        self.assertFalse(mirror.exists())
        self.assertTrue((self.ccg / "workflow_state.lock").exists())

    def test_resolve_legacy_only_and_preserve_legacy_written_beside_queue(self) -> None:
        mirror = state.legacy_pending_path(self.workdir)
        state.atomic_write_json(mirror, {"summary": "Before the upgrade"})
        self.assertEqual(state.resolve_pending_decision(self.workdir)["resolved"]["id"], "legacy")
        for index in (1, 2):
            state.add_pending_decision(self.workdir, {"id": f"20260101-00000{index}_task"})
            item = state.pending_dir(self.workdir) / f"20260101-00000{index}_task.json"
            state.atomic_write_json(item, {"id": item.stem})
        state.atomic_write_json(mirror, {"id": "20260101-000003_task"})
        result = state.resolve_pending_decision(self.workdir, "20260101-000002_task")
        self.assertEqual(result["remaining_ids"], ["20260101-000001_task", "20260101-000003_task"])
        self.assertEqual(len(state.list_pending_decisions(self.workdir)), 2)

    def test_decision_ids_are_safe_and_retries_idempotent(self) -> None:
        for bad in ("../escape", "bad/name", "bad\\name", "drive:relative", "NUL.note", "dot."):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                state.add_pending_decision(self.workdir, {"id": bad})
        original = {"id": "question", "task_id": "example"}
        decision = state.add_pending_decision(self.workdir, original)
        self.assertEqual(state.add_pending_decision(self.workdir, original), decision)
        with self.assertRaises(ValueError):
            state.add_pending_decision(self.workdir, {"id": "QUESTION", "task_id": "different"})
        new = state.add_pending_decision(self.workdir, {"task_id": "generated"})
        self.assertRegex(new["id"], r"^ccg-\d{8}-\d{6}-[0-9a-f]{6}$")
        self.assertEqual(len(state.list_pending_decisions(self.workdir)), 2)

    def test_completion_gate_for_each_blocker_and_result_checks(self) -> None:
        current = {"subtasks": {"done": {"status": "done"}, "failed": {"status": "failed"}}}
        self.assertEqual(state.evaluate_completion_gate(current, self.workdir), {
            "can_complete": True, "blockers": [],
        })
        for status in ("running", "in_progress", "partial", "blocked", "fallback_pending"):
            with self.subTest(status=status):
                result = state.evaluate_completion_gate({"subtasks": {"task": {"status": status}}}, self.workdir)
                self.assertFalse(result["can_complete"])
                self.assertEqual(result["blockers"], [{"type": "subtask", "task_id": "task", "status": status}])
        current["pending_writeback_conflicts"] = {"run-open": {}}
        current["writeback_conflicts"] = [{"path": "src/note.txt", "resolution": "applied"}]
        state.add_pending_decision(self.workdir, {"id": "ask", "task_id": "question"})
        result = state.evaluate_completion_gate(current, self.workdir)
        self.assertFalse(result["can_complete"])
        self.assertEqual([item["type"] for item in result["blockers"]], ["pending_decision", "writeback_conflict"])
        state.resolve_pending_decision(self.workdir)
        current["pending_writeback_conflicts"]["run-open"]["status"] = "discarded"
        self.assertTrue(state.evaluate_completion_gate(current, self.workdir)["can_complete"])
        self.assertEqual(state.build_result_checks(), {
            "process": "ok", "model": "ok", "writeback": "skipped", "verify": "skipped",
        })
        self.assertEqual(state.build_result_checks("failed", "incomplete", "partial", "ok"), {
            "process": "failed", "model": "incomplete", "writeback": "partial", "verify": "ok",
        })

    def test_record_subtask_and_decision_under_one_lock(self) -> None:
        state.atomic_write_json(self.path, {
            "workflow_id": "workflow", "subtasks": {"task": {"status": "running", "owner": "engine"}},
        })
        with mock.patch.object(state, "state_lock", wraps=state.state_lock) as lock:
            result = state.record_subtask_and_pending(
                self.workdir, "task", {"status": "done", "artifact": "report.md"},
                {"id": "ask", "task_id": "incorrect"}, exit_code=43, attempt=2,
                expect_workflow_id="workflow",
            )
            lock.assert_called_once_with(self.workdir, timeout=30.0)
        saved = state.read_state(self.workdir)
        self.assertEqual(saved, result["state"])
        self.assertEqual(saved["status"], "waiting_user")
        self.assertEqual(saved["subtasks"]["task"]["status"], "blocked")
        self.assertEqual(saved["subtasks"]["task"]["owner"], "engine")
        self.assertEqual(saved["subtasks"]["task"]["artifact"], "report.md")
        decision, = state.list_pending_decisions(self.workdir)
        self.assertEqual(decision, result["pending"])
        self.assertEqual((decision["workflow_id"], decision["task_id"], decision["attempt"]), ("workflow", "task", 2))

        rejected = state.record_subtask_and_pending(
            self.workdir, "task", {"status": "done"}, {"id": "stale"}, expect_workflow_id="previous",
        )
        self.assertTrue(rejected["stale_workflow"])
        self.assertEqual(state.read_state(self.workdir), saved)
        self.assertEqual(state.list_pending_decisions(self.workdir), [decision])
        state.record_subtask_and_pending(self.workdir, "other", {"status": "done"}, exit_code=43)
        self.assertEqual(state.read_state(self.workdir)["subtasks"]["other"]["status"], "blocked")

    def test_failed_state_save_keeps_decision_available_for_retry(self) -> None:
        original_write = state.atomic_write_text

        def fail_state_write(path: Path, text: str) -> None:
            if path == self.path:
                raise OSError("state write failed")
            original_write(path, text)

        decision = {"id": "ask"}
        with mock.patch.object(state, "atomic_write_text", side_effect=fail_state_write):
            with self.assertRaisesRegex(OSError, "state write failed"):
                state.record_subtask_and_pending(self.workdir, "task", {}, decision)
        self.assertIsNone(state.read_state(self.workdir))
        self.assertFalse(state.evaluate_completion_gate({}, self.workdir)["can_complete"])
        result = state.record_subtask_and_pending(self.workdir, "task", {}, decision)
        self.assertEqual(state.list_pending_decisions(self.workdir), [result["pending"]])
        self.assertEqual(state.read_state(self.workdir)["subtasks"]["task"]["status"], "blocked")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        _worker(sys.argv[2], Path(sys.argv[3]), sys.argv[4])
    else:
        unittest.main()
