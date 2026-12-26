"""Acceptance tests for dispatch, checkpointing and model output verification."""

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import importlib
import json
from pathlib import Path
import time
from unittest.mock import patch

if __package__:
    from ._helpers import RUNNER, RunnerCase
else:
    from _helpers import RUNNER, RunnerCase


def message(text):
    return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}


def question(text):
    return "<CCG_DECISION>" + json.dumps({
        "summary": text, "questions": [{"question": text, "options": ["(Recommended) local"]}],
    }) + "</CCG_DECISION>"


class RunnerReliabilityTests(RunnerCase):
    def codex(self, task="job", *flags, **kwargs):
        return self.data("codex-exec", "--task-id", task, "--prompt", "Do the task.", *flags, **kwargs)

    def events(self, engine, events, *, child=0, stderr="", before=""):
        self.stub(engine, (
            "import json, time\nfrom pathlib import Path\n"
            "if sys.argv[1:] == ['--version']:\n    print('1.2.3')\n    raise SystemExit(0)\n"
            "if sys.argv[1:3] == ['login', 'status']:\n    print('Logged in')\n    raise SystemExit(0)\n"
            "sys.stdin.read()\n"
            + before
            + "".join(f"print({json.dumps(event)!r}, flush=True)\n" for event in events)
            + f"print({stderr!r}, file=sys.stderr)\nraise SystemExit({child})\n"
        ))

    def assign(self, incoming, **kwargs):
        return self.data("decide", "--roles-json", json.dumps(incoming), **kwargs)

    def test_shared_state_and_roles_are_importable_together(self):
        import sys

        with patch.object(sys, "path", [str(RUNNER.parent), *sys.path]):
            state = importlib.import_module("ccg_state")
            roles = importlib.import_module("ccg_roles")
        self.assertEqual(Path(state.__file__).parent, RUNNER.parent)
        self.assertEqual(Path(roles.__file__).parent, RUNNER.parent)
        self.assertEqual(roles.reset_role_assignments_for_init(None, role_policy="optional")["schema_version"],
                         state.STATE_SCHEMA_VERSION)

    def test_assigned_models_and_efforts_reach_cli_and_roles_file_is_readable(self):
        self.account()
        self.data("init", "--goal", "dispatch", "--role-policy", "required")
        roles = self.root / "roles.json"
        roles.write_text(json.dumps({
            "implementation": {"engine": "codex-cli", "model": "gpt-6.2-sol", "effort": "high", "scope": ["src/"]},
            "review": {"engine": "codex-cli", "model": "gpt-6.3-astra", "effort": "medium", "scope": ["all changes"]},
        }), encoding="utf-8")
        decided = self.data("decide", "--roles-file", roles)
        self.assertTrue(decided["english_sync_required"])
        self.assertIn("gpt-6.3-astra", Path(decided["decisions_file"]).read_text(encoding="utf-8"))

        for role, model, effort in (("implementation", "gpt-6.2-sol", "high"), ("review", "gpt-6.3-astra", "medium")):
            with self.subTest(role=role):
                result = (self.codex() if role == "implementation"
                          else self.data("codex-review", "--mode", "prompt-only"))
                args = self.child_args("codex")
                self.assertEqual(args[args.index("-m") + 1], model)
                self.assertIn(f'model_reasoning_effort="{effort}"', args)
                self.assertEqual((result["role"], result["model_source"], result["assignment_revision"]),
                                 (role, "user_decision", 1))
                self.assertEqual((result["requested_model"], result["requested_effort"]), (model, effort))
                self.assertIsNone(result["reported_model"])
                self.assertIn("Assigned scope", (self.home / "codex.stdin").read_text(encoding="utf-8"))

    def test_role_conflicts_and_required_binding_do_not_start_cli(self):
        self.account()
        self.data("init", "--goal", "strict", "--role-policy", "required")
        before = self.state.read_bytes()
        missing = self.codex(code=43)
        self.assertEqual(missing["action"], "ASK_ROLE_ASSIGNMENTS")
        self.assertFalse(missing["started"])
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse((self.state.parent / "decisions" / "pending.json").exists())
        implementation = {"engine": "codex-cli", "model": "gpt-6.2-sol", "effort": "high", "scope": ["src/"]}
        self.assign({"implementation": implementation})
        for result, error in (
            (self.codex("job", "--model", "gpt-6.3-astra", code=2), "role_assignment_conflict"),
            (self.codex("job", "--effort", "low", code=2), "role_assignment_conflict"),
            (self.data("claude-exec", "--task-id", "job", "--role", "implementation", "--prompt", "work", code=2),
             "role_engine_mismatch"),
            (self.assign({"docs": {**implementation, "scope": ["src/docs/"]}}, code=2), "overlapping_write_scope"),
        ):
            self.assertEqual(result["error"], error)
            self.assertFalse(result["started"])
        self.assertFalse((self.home / "codex.version").exists())
        self.assertFalse((self.home / "claude.version").exists())
        self.data("init", "--force", "--goal", "optional")
        self.assertTrue(self.codex()["started"])

    def test_quota_fallback_uses_effective_model_then_recovers_assigned_model(self):
        self.account()
        self.data("init", "--goal", "quota", "--role-policy", "required")
        self.assign({"implementation": {"engine": "codex-cli", "model": "gpt-6.2-sol", "effort": "high", "scope": ["."]}})
        before = self.data("status")["role_assignments"]
        self.events("codex", [{"type": "turn.failed", "error": {"message": "429 Too Many Requests"}}], child=1)
        fallback = self.codex(code=42)
        status = self.data("status")
        task = status["subtasks"]["job"]
        self.assertEqual(status["role_assignments"], before)
        self.assertTrue(task["fallback_pending"])
        self.assertTrue(fallback["notify_user"])
        self.assertEqual((task["effective_engine"], task["effective_model"]),
                         (fallback["fallback_engine"], fallback["fallback_model"]))
        self.events("codex", [message("Recovered"), {"type": "turn.completed", "model": "gpt-6.2-sol"}])
        result = self.codex(env={"CCG_CODEX_COOLDOWN_SECONDS": "0"})
        self.assertEqual(result["reported_model"], "gpt-6.2-sol")
        self.assertEqual(result["requested_model"], "gpt-6.2-sol")
        self.assertFalse(self.data("status")["subtasks"]["job"]["fallback_pending"])

    def test_invalid_model_or_effort_takes_priority_over_quota_diagnostics(self):
        self.account()
        self.data("init", "--goal", "wrong model")
        for error in ("Invalid model requested", "Unsupported reasoning effort"):
            with self.subTest(error=error):
                self.events("codex", [{"type": "turn.failed", "message": error}], child=1, stderr="429 Too Many Requests")
                result = self.codex(code=1)
                self.assertEqual(result["action"], "CHECK_MODEL_OR_EFFORT")
                self.assertEqual(result["child_exit_code"], 1)
                self.assertFalse(self.data("status")["codex_quota"]["exhausted"])

    def test_init_archives_artifacts_and_previous_roles(self):
        first = self.data("init", "--goal", "First")
        self.assign({"review": {"engine": "codex-cli", "model": "gpt-6.3-astra", "effort": "medium"}})
        previous = self.data("status")["role_assignments"]
        ccg = self.state.parent
        artifacts = {"goal.en.md": "English goal", "decisions/extra.json": "{}", "notes.md": "Notes",
                     "reviews/latest.md": "Review", "preferences.md": "Keep"}
        for name, value in artifacts.items():
            (ccg / name).write_text(value, encoding="utf-8")
        goal = self.root / "goal.md"
        goal.write_text("第二个目标", encoding="utf-8")
        second = self.data("init", "--force", "--goal-file", goal, "--role-policy", "required")
        self.assertNotEqual(first["workflow_id"], second["workflow_id"])
        archive = ccg / "runs" / first["workflow_id"]
        self.assertEqual(Path(second["archive_path"]), archive)
        for name, value in artifacts.items():
            base = ccg if name == "preferences.md" else archive
            self.assertEqual((base / name).read_text(encoding="utf-8"), value)
        for name in ("plan.md", "decisions.md", "goal.md"):
            self.assertTrue((archive / name).is_file())
        self.assertEqual((ccg / "goal.md").read_text(encoding="utf-8"), "第二个目标")
        state = self.data("status")
        self.assertEqual(state["role_assignments"], {})
        self.assertEqual(state["role_assignment_meta"]["previous"], previous)

    def test_concurrent_checkpoints_and_pending_decisions(self):
        self.account()
        self.data("init", "--goal", "concurrency")
        with ThreadPoolExecutor(max_workers=20) as pool:
            updates = [pool.submit(self.data, "checkpoint", "--subtask", f"task-{i}:done") for i in range(20)]
            for update in updates:
                update.result()
            self.events("codex", [message("<CCG_BTW>notes only</CCG_BTW>\n" + question("choose")),
                                  {"type": "turn.completed"}])
            pending = [pool.submit(self.codex, name, code=43) for name in ("first", "second")]
            decisions = [future.result() for future in pending]
        state = self.data("status")
        self.assertTrue(all(state["subtasks"][f"task-{i}"]["status"] == "done" for i in range(20)))
        ids = {entry["decision_id"] for entry in decisions}
        self.assertEqual(len(ids), 2)
        self.assertEqual({record["id"] for record in state["pending_decisions"]}, ids)
        ambiguous = self.data("decide", "--answer-json", '{"choice":"local"}', code=2)
        self.assertEqual(set(ambiguous["pending_ids"]), ids)
        for name in ("first", "second"):
            self.assertEqual(state["subtasks"][name]["status"], "blocked")
            self.assertIn(f"`{name}` (blocked", self.cli("resume"))
        blocked = self.data("checkpoint", "--phase", "5_done", code=2)
        self.assertEqual({item["type"] for item in blocked["blockers"]}, {"pending_decision", "subtask"})
        self.assertEqual(self.data("decide", "--decision-id", decisions[0]["decision_id"], code=2)["error"],
                         "confirm_recommended_required")
        self.data("decide", "--decision-id", decisions[0]["decision_id"], "--confirm-recommended")
        self.assertEqual(self.data("status")["status"], "waiting_user")
        self.data("decide", "--answer-json", '{"choice":"local"}')
        self.assertEqual(self.data("status")["status"], "in_progress")
        self.assertNotIn("notes only", (self.state.parent / "decisions.md").read_text(encoding="utf-8"))
        self.assertIn("notes only", (self.state.parent / "notes.md").read_text(encoding="utf-8"))
        done = self.data("checkpoint", "--phase", "5_done", "--subtask", "first:done", "--subtask", "second:done")
        self.assertEqual(done["status"], "completed")

    def test_completion_gate_rejects_legacy_and_current_unfinished_state(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({
            "workflow_id": "older-workflow", "status": "in_progress", "subtasks": {
                name: {"status": name} for name in ("running", "in_progress", "partial", "blocked", "fallback_pending")
            } | {"legacy-fallback": {"status": "pending", "fallback_pending": True}},
            "writeback_conflicts": {"older": {"path": "src/a", "status": "pending"}},
        }), encoding="utf-8")
        before = self.state.read_bytes()
        self.assertIn("older-workflow", self.cli("resume"))
        result = self.data("checkpoint", "--phase", "5_done", code=2)
        self.assertEqual(len(result["blockers"]), 7)
        self.assertEqual(self.state.read_bytes(), before)

    def test_streams_require_final_text_and_completion(self):
        self.account()
        self.data("init", "--goal", "streams")
        for events, status in (
            ([], "incomplete"),
            ([{"type": "thread.started", "thread_id": "test"}], "incomplete"),
            ([message("early output")], "incomplete"),
            ([message("partial output"), {"type": "turn.failed", "message": "failed"}], "failed"),
        ):
            with self.subTest(events=events):
                self.events("codex", events)
                result = self.codex(code=1)
                self.assertEqual(result["status"], status)
                self.assertEqual(self.data("status")["subtasks"]["job"]["status"], status)
        self.events("codex", [{"type": "error", "message": "reconnecting"}, message("reply"), {"type": "turn.completed"}])
        self.assertIn("reconnecting", self.codex()["warnings"])
        self.events("claude", [{"type": "system", "subtype": "init", "session_id": "session"}])
        self.assertEqual(self.data("claude-exec", "--task-id", "claude", "--prompt", "test", code=1)["status"], "incomplete")

    def test_tool_content_cannot_trigger_quota_and_child_codes_are_normalized(self):
        self.account()
        self.data("init", "--goal", "failure")
        for child in (42, 43, 44, 45):
            with self.subTest(child=child):
                self.events("codex", [{
                    "type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "429 too many requests"},
                }, message("Documentation example: 429 too many requests")], child=child)
                result = self.codex(code=1)
                self.assertEqual((result["exit_code"], result["child_exit_code"]), (1, child))
                self.assertFalse(self.data("status")["codex_quota"]["exhausted"])
        self.events("claude", [
            {"type": "assistant", "message": {"content": [{"text": "429 too many requests"}]}},
            {"type": "result", "result": "Documentation example: 429 too many requests"},
        ], child=42)
        result = self.data("claude-exec", "--task-id", "claude", "--prompt", "test", code=1)
        self.assertEqual(result["child_exit_code"], 42)
        self.assertFalse(self.data("status")["claude_quota"]["exhausted"])

    def test_claude_cooldown_keeps_original_timestamp_and_missing_binary_is_distinct(self):
        self.data("init", "--goal", "cooldown")
        command = ("claude-exec", "--task-id", "claude", "--prompt", "test")
        self.events("claude", [{"type": "result", "is_error": True, "result": "rate limit", "api_error_status": 429}], child=1)
        first = self.data(*command, code=42)
        self.assertEqual(first["reason"], "quota_exhausted")
        state = self.data("status")
        initial = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()
        state["claude_quota"]["exhausted_at"] = initial
        self.state.write_text(json.dumps(state), encoding="utf-8")
        for flags in ((), ("--retry-claude",), ("--retry-claude",)):
            result = self.data(*command, *flags, code=42)
            self.assertEqual(result["reason"], "quota_exhausted" if flags else "cooldown_active")
            self.assertEqual(self.data("status")["claude_quota"]["exhausted_at"], initial)
        self.data("init", "--force", "--goal", "missing")
        missing = self.data(*command, env={"CCG_CLAUDE_BIN": str(self.home / "missing")}, code=42)
        self.assertEqual(missing["reason"], "binary_missing")
        self.assertFalse(missing["quota_exhausted"])
        self.assertFalse(self.data("status")["claude_quota"]["exhausted"])

    def test_codex_timeout_keeps_thread_partial_report_and_marks_task_failed(self):
        self.account()
        self.data("init", "--goal", "timeout")
        self.events("codex", [], before=(
            f"print({json.dumps(dict(type='thread.started', thread_id='slow-thread'))!r}, flush=True)\n"
            + f"print({json.dumps(message('partial output'))!r}, flush=True)\n"
            + "time.sleep(2)\n"
        ))
        result = self.codex("slow", "--timeout", "1", code=1)
        self.assertEqual((result["reason"], result["thread_id"]), ("timeout", "slow-thread"))
        self.assertTrue(result["resumable"])
        self.assertIn("partial output", Path(result["report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.data("status")["subtasks"]["slow"]["status"], "failed")

    def test_old_model_result_does_not_update_reinitialized_or_deleted_workflow(self):
        self.account()
        for replace in (True, False):
            with self.subTest(replace=replace):
                self.data("init", "--force", "--goal", "old")
                started = self.home / "started"
                released = self.home / "released"
                started.unlink(missing_ok=True)
                released.unlink(missing_ok=True)
                self.events("codex", [message(question("old decision")), {"type": "turn.completed"}], before=(
                    "(Path.home() / 'started').touch()\n"
                    "for _ in range(500):\n"
                    "    if (Path.home() / 'released').exists():\n        break\n"
                    "    time.sleep(0.02)\n"
                ))
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.codex, "old-task", code=43)
                    deadline = time.monotonic() + 10
                    while not started.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    try:
                        self.assertTrue(started.exists())
                        if replace:
                            self.data("init", "--force", "--goal", "new")
                        else:
                            self.state.unlink()
                    finally:
                        released.touch()
                    result = future.result()
                self.assertTrue(result["stale_workflow"])
                self.assertFalse(result["state_saved"])
                self.assertTrue(Path(result["report_path"]).is_file())
                self.assertFalse((self.state.parent / "decisions" / "pending.json").exists())
                if replace:
                    self.assertNotIn("old-task", self.data("status")["subtasks"])
                else:
                    self.assertFalse(self.state.exists())

    def test_review_latest_updates_only_for_valid_reports_and_unborn_diff_is_nonempty(self):
        self.account()
        self.git("init", "-q")
        (self.project / "staged.txt").write_text("hello\n", encoding="utf-8")
        self.git("add", "staged.txt")
        self.data("init", "--goal", "review")
        self.data("decide", "--external-gemini", "review_only")
        gemini = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        self.assertEqual(gemini["files_reviewed"], ["staged.txt"])
        self.assertGreater(gemini["diff_chars"], 0)
        latest = Path(gemini["latest_path"])
        original = latest.read_bytes()
        for events, reason in (
            ([], "missing_final_output"),
            ([message("````markdown\n```\nVerdict: APPROVE\n````"), {"type": "turn.completed"}], "unknown_review_verdict"),
            ([{"type": "turn.failed", "message": "failure"}], "child_failed"),
        ):
            self.events("codex", events)
            result = self.data("codex-review", code=1)
            self.assertEqual(result["reason"], reason)
            self.assertEqual(latest.read_bytes(), original)
            self.assertTrue(Path(result["review_path"]).is_file())
        self.assertEqual(self.data("codex-review", "--mode", "base", "--target", "missing", code=2)["error"],
                         "invalid_review_target")
        self.assertEqual(self.data("gemini-review", "--mode", "base", code=2)["error"], "review_target_required")
        self.assertEqual(latest.read_bytes(), original)
        self.events("codex", [message("~~~ example\nVerdict: APPROVE\n~~~\nVerdict: REQUEST_CHANGES"), {"type": "turn.completed"}])
        result = self.data("codex-review")
        self.assertEqual(result["runner"], "codex exec -s read-only")
        self.assertEqual(result["verdict"], "request_changes")
        self.assertEqual(result["files_in_scope"], ["staged.txt"])
        self.assertNotIn("files_reviewed", result)
        self.assertNotEqual(latest.read_bytes(), original)

    def test_promote_reads_agent_response_and_rejects_blocking_or_failed_reports(self):
        self.data("init", "--goal", "promote")
        report = self.root / "review.md"
        good = (
            "# Report\n- **Exit Code**: `0`\n\n## Prompt\n\n````text\n"
            "## Agent Response\nVerdict: REQUEST_CHANGES\n" + question("quoted") + "\n````\n\n"
            "## Agent Response\n\nVerdict: APPROVE\n\n## Errors / Stderr\nVerdict: REQUEST_CHANGES\n"
        )
        report.write_text(good, encoding="utf-8")
        self.data("checkpoint", "--promote-review", report)
        latest = self.state.parent / "reviews" / "latest.md"
        for bad in (good.replace("`0`", "`1`"),
                    good.replace("Verdict: APPROVE", question("actual")),
                    good.replace("Verdict: APPROVE", "```\nVerdict: APPROVE\n```")):
            report.write_text(bad, encoding="utf-8")
            self.assertEqual(self.data("checkpoint", "--promote-review", report, code=2)["error"], "invalid_review_file")
            self.assertEqual(latest.read_text(encoding="utf-8"), good)

    def test_task_filenames_keep_ascii_and_disambiguate_chinese(self):
        self.account()
        self.assertEqual(Path(self.codex("task-1")["report_path"]).name, "task-1.md")
        one = Path(self.codex("文档")["report_path"])
        two = Path(self.codex("实现")["report_path"])
        self.assertNotEqual(one.name, two.name)
        self.assertTrue(one.name.isascii() and two.name.isascii())
        self.assertTrue(one.is_file() and two.is_file())

    def test_native_review_receives_eof_and_reports_selected_files(self):
        self.account()
        self.git("init", "-q")
        self.git("-c", "user.name=Test", "-c", "user.email=user@example.com", "commit", "--allow-empty", "-qm", "fixture")
        (self.project / "sample.py").write_text("value = 1\n", encoding="utf-8")
        review = self.data("codex-review")
        self.assertEqual(review["runner"], "codex exec review")
        self.assertEqual((review["verdict"], review["files_in_scope"]), ("approve", ["sample.py"]))
        self.assertTrue(review["updated_latest"])
        self.assertEqual((self.home / "codex.stdin").read_text(encoding="utf-8"), "")
        self.data("decide", "--note", "check the decision")
        agentic = self.data("codex-review")
        self.assertEqual(agentic["runner"], "codex exec -s read-only")
        self.assertIn("check the decision", (self.home / "codex.stdin").read_text(encoding="utf-8"))

    def test_scope_reports_changes_and_resume_warns_about_sandbox(self):
        self.account()
        self.git("init", "-q")
        self.data("init", "--goal", "scope")
        self.assign({"implementation": {"engine": "codex-cli", "model": "gpt-6.2-sol", "effort": "high", "scope": ["src/"]}})
        self.events("codex", [message("Changes saved"), {"type": "turn.completed"}], before=(
            "Path('src').mkdir(exist_ok=True)\nPath('src/allowed.py').write_text('ok', encoding='utf-8')\n"
            "Path('outside.txt').write_text('changed', encoding='utf-8')\n"
        ))
        result = self.codex("scope", "--resume-session", "previous", "--sandbox", "read-only")
        self.assertEqual(result["out_of_scope_changes"], ["outside.txt"])
        self.assertIn("sandbox cannot be verified", " ".join(result["warnings"]))
        self.assertTrue((self.project / "outside.txt").is_file())

    def test_state_lock_timeout_preserves_the_completed_report(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import sys

        self.account()
        self.data("init", "--goal", "locked")
        before = self.state.read_bytes()
        with patch.object(sys, "path", [str(RUNNER.parent), *sys.path]):
            runner = importlib.import_module("ccg_runner")
            state_module = importlib.import_module("ccg_state")
            with patch.object(runner, "CODEX_HOME", self.home / ".codex"), patch.dict("os.environ", self.env, clear=True):
                args = runner.build_parser().parse_args([
                    "codex-exec", "--workdir", str(self.project), "--task-id", "locked", "--prompt", "test",
                ])
                result = StringIO()
                with patch.object(state_module, "try_update_state", return_value={
                    "saved": False, "state_saved": False, "lock_timeout": True,
                }), redirect_stdout(result):
                    self.assertEqual(runner.cmd_codex_exec(args), 0)
        payload = json.loads(result.getvalue())
        self.assertTrue(payload["lock_timeout"])
        self.assertFalse(payload["state_saved"])
        self.assertIn("CCG_PING_OK", Path(payload["report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.state.read_bytes(), before)
