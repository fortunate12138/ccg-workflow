"""Offline coverage for Claude probes, additional directories and mapped wrappers."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

if __package__:
    from ._helpers import RUNNER, RunnerCase
else:
    from _helpers import RUNNER, RunnerCase


MAPPED = {"CCG_CLAUDE_SANDBOX": "mapped"}
EXEC = ("claude-exec", "--task-id", "audit", "--prompt")


class ClaudeProbeTests(RunnerCase):
    def setUp(self):
        super().setUp()
        # Use an existing executable on every platform, but intercept all probes.
        self.env.update(CCG_CLAUDE_BIN=sys.executable, CCG_CODEX_BIN=sys.executable)
        environ = patch.dict(os.environ, self.env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        spec = importlib.util.spec_from_file_location("ccg_runner", RUNNER)
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)

    def test_version_and_auth_retry_once_with_scaled_timeouts(self):
        os.environ["CCG_CLAUDE_PROBE_TIMEOUT_SCALE"] = "1.5"
        timeout = subprocess.TimeoutExpired(["claude"], 1)
        version = subprocess.CompletedProcess([], 0, "Claude 1.2.3", "")
        login = subprocess.CompletedProcess([], 0, '{"loggedIn":true}', "")
        with patch.object(subprocess, "run", side_effect=[timeout, version, timeout, login]) as run:
            binary, label = self.runner.find_claude_binary()
            self.assertEqual(label, "Claude 1.2.3")
            self.assertTrue(self.runner.check_claude_auth(binary, self.env)["logged_in"])
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [22.5, 22.5, 37.5, 37.5])
        self.assertEqual([call.args[0][1:] for call in run.call_args_list],
                         [["--version"], ["--version"], ["auth", "status"], ["auth", "status"]])

    def test_invalid_scale_uses_defaults_and_second_timeout_stops(self):
        for value in ("", "bad", "nan", "inf", "-2", "0"):
            with self.subTest(scale=value):
                os.environ["CCG_CLAUDE_PROBE_TIMEOUT_SCALE"] = value
                with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired([], 1)) as run:
                    with self.assertRaises(RuntimeError):
                        self.runner.find_claude_binary()
                    result = self.runner.check_claude_auth("claude", self.env)
                self.assertFalse(result["logged_in"])
                self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [15, 15, 25, 25])

    def test_other_errors_and_codex_are_not_retried(self):
        with patch.object(subprocess, "run", side_effect=OSError("unavailable")) as run:
            with self.assertRaises(RuntimeError):
                self.runner.find_claude_binary()
            self.assertFalse(self.runner.check_claude_auth("claude", self.env)["logged_in"])
            self.assertEqual(run.call_count, 2)
        os.environ["CCG_CLAUDE_PROBE_TIMEOUT_SCALE"] = "2"
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired([], 1)) as run:
            with self.assertRaises(RuntimeError):
                self.runner.find_codex_binary()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.kwargs["timeout"], 5)


class ClaudeDirectoryTests(RunnerCase):
    def test_readonly_permission_conflicts_stop_before_probing(self):
        for mode in ("bypassPermissions", "acceptEdits", "default", "dontAsk", "auto"):
            with self.subTest(mode=mode):
                error = self.data(*EXEC, "inspect", "--sandbox", "read-only", "--permission-mode", mode, code=2)
                self.assertEqual(error["error"], "conflicting_readonly_permission_mode")
                self.assertFalse((self.home / "claude.version").exists())
                self.assertFalse((self.home / "claude.args").exists())

    def test_invalid_add_dirs_stop_before_probing(self):
        file = self.root / "file"
        file.write_text("text", encoding="utf-8")
        for invalid in (self.root / "missing", file, ""):
            with self.subTest(path=invalid):
                proc = self.run_cli(*EXEC, "audit", "--add-dir", invalid, code=2)
                self.assertIn("--add-dir", proc.stderr)
                result = json.loads(proc.stdout)
                self.assertEqual(result["error"], "invalid_add_dir")
                self.assertFalse(result["started"])
                self.assertIsNone(result["child_exit_code"])
                self.assertFalse((self.home / "claude.version").exists())

    def test_sanitized_consult_blocks_add_dir_even_with_guard_off(self):
        self.data("init", "--goal", "consult")
        original = self.state.read_bytes()
        for guard in ("off", "on"):
            env = {"CCG_CLAUDE_ISOLATION_GUARD": guard}
            args = (*EXEC, "question", "--sanitized-consult", "--add-dir", self.root)
            result = self.data(*args, "--sandbox", "read-only", env=env, code=44)
            self.assertEqual(result["reason"], "sanitized_consult_disallows_add_dir")
            self.assertEqual(result["triggers"], ["sanitized_consult_forbids_add_dir"])
            result = self.data(*args, env=env, code=44)
            self.assertEqual(result["reason"], "sanitized_consult_disallows_add_dir")
            self.assertEqual(result["triggers"], ["sanitized_consult_requires_read_only",
                                                  "sanitized_consult_forbids_add_dir"])
            self.assertEqual(self.state.read_bytes(), original)
        self.assertFalse((self.home / "claude.version").exists())

    def test_corrected_consult_runs_immediately_after_argument_conflict(self):
        self.data("init", "--goal", "consult")
        args = (*EXEC, "question", "--sanitized-consult", "--sandbox", "read-only")
        self.data(*args, "--add-dir", self.project, code=44)
        self.assertEqual(self.data(*args)["exit_code"], 0)
        self.assertFalse(self.data("status")["claude_cli_isolated"])

    def test_direct_passes_unique_absolute_paths_and_preserves_prompt(self):
        first = self.root / "one ref"
        first.mkdir()
        second = self.project / "two"
        second.mkdir()
        link = self.project / "alias"
        alias = "alias" if self.symlink(link, first, directory=True) else first
        prompt = f"Review {self.project} against {first} and {second}"
        env = {"CCG_SANDBOX_WORKSPACE_RO": "stale", "CCG_PROXY": "http://proxy.example.com:8080"}
        result = self.data(*EXEC, prompt, "--sandbox", "read-only", "--add-dir", alias,
                           "--add-dir", ".", "--add-dir", first, "--add-dir", "two", env=env)
        argv = self.child_args("claude")
        self.assertEqual([argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"],
                         [str(first), str(second)])
        self.assertNotIn("--tools", argv)
        self.assertNotIn("CCG_SANDBOX_WORKSPACE_RO=", (self.home / "claude.env").read_text(encoding="utf-8"))
        stdin = (self.home / "claude.stdin").read_text(encoding="utf-8")
        self.assertTrue(stdin.startswith(prompt))
        self.assertNotIn("sandbox wrapper", stdin)
        self.assertEqual(result["claude_sandbox"], {
            "mode": "direct", "workspace": str(self.project), "workspace_access": "read-only",
            "refs": {str(first): str(first), str(second): str(second)},
            "refs_access": "read-only",
            "requested_tools": None, "init_tools": ["Read", "Grep"],
        })
        self.assertNotIn("direct_add_dir_not_readonly", result.get("warnings", []))
        report = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("**Proxy**: `http://proxy.example.com:8080`", report)

    def test_direct_write_warns_about_add_dirs_in_json_and_report(self):
        self.data("init", "--goal", "audit")
        args = (*EXEC, "update", "--sandbox", "workspace-write", "--harness", "claude-code")
        warning = "direct_add_dir_not_readonly"
        self.assertNotIn(warning, self.data(*args)["warnings"])
        for flags in (("--add-dir", self.root), ("--resume-session", "session")):
            with self.subTest(flags=flags):
                result = self.data(*args, *flags)
                self.assertEqual(result["claude_sandbox"]["refs_access"], "read-write")
                self.assertIn(warning, result["warnings"])
                self.assertIn("recursive_host_invocation", result["warnings"])
                report = Path(result["report_path"]).read_text(encoding="utf-8")
                self.assertIn(warning, report)
                self.assertIn("--add-dir", report)

    def test_resume_restores_live_session_dirs_and_respects_explicit_override(self):
        self.data("init", "--goal", "audit")
        live, deleted = self.root / "live", self.root / "deleted"
        live.mkdir()
        deleted.mkdir()
        self.data(*EXEC, "start", "--add-dir", live, "--add-dir", deleted)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        expected = [str(live), str(deleted)]
        self.assertEqual(state["claude_session_add_dirs"]["session"], expected)
        self.assertEqual(state["subtasks"]["audit"]["add_dirs"], expected)
        deleted.rmdir()
        resume = ("claude-exec", "--task-id", "follow", "--prompt", "continue", "--resume-session", "session")
        result = self.data(*resume)
        self.assertEqual(result["claude_sandbox"]["refs"], {str(live): str(live)})
        argv = self.child_args("claude")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(live))
        self.assertNotIn(str(deleted), argv)
        deleted.mkdir()
        self.data(*resume, "--add-dir", deleted)
        self.assertNotIn(str(live), self.child_args("claude"))
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["claude_session_add_dirs"]["session"], [str(deleted)])
        self.assertEqual(state["subtasks"]["follow"]["add_dirs"], [str(deleted)])

    def test_resume_restores_readonly_with_external_dirs_until_explicit_write(self):
        self.data("init", "--goal", "audit")
        ref = self.root / "external"
        ref.mkdir()
        self.data(*EXEC, "start", "--sandbox", "read-only", "--add-dir", ref)
        state = self.data("status")
        self.assertEqual(state["claude_session_add_dirs"]["session"], [str(ref)])
        self.assertEqual(state["claude_session_sandboxes"]["session"], "read-only")
        resume = ("claude-exec", "--task-id", "follow", "--prompt", "continue", "--resume-session", "session")
        error = self.data(*resume, "--permission-mode", "bypassPermissions", code=2)
        self.assertEqual(error["error"], "conflicting_readonly_permission_mode")
        result = self.data(*resume)
        sandbox = result["claude_sandbox"]
        self.assertEqual((sandbox["workspace_access"], sandbox["refs_access"]), ("read-only", "read-only"))
        self.assertNotIn("direct_add_dir_not_readonly", result.get("warnings", []))
        argv = self.child_args("claude")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(ref))
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")
        result = self.data(*resume, "--sandbox", "workspace-write")
        self.assertEqual(result["claude_sandbox"]["refs_access"], "read-write")
        self.assertIn("bypassPermissions", self.child_args("claude"))
        self.assertEqual(self.data("status")["claude_session_sandboxes"]["session"], "workspace-write")

    def test_resume_task_fallback_and_consult_restriction(self):
        self.data("init", "--goal", "audit")
        self.data(*EXEC, "start", "--add-dir", self.root)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        del state["claude_session_add_dirs"]
        del state["claude_session_sandboxes"]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        resume = (*EXEC, "continue", "--resume-session", "session")
        self.data(*resume)
        self.assertIn(str(self.root), self.child_args("claude"))
        self.assertIn("bypassPermissions", self.child_args("claude"))
        blocked = self.data(*resume, "--sanitized-consult", "--sandbox", "read-only", code=44)
        self.assertIn("sanitized_consult_forbids_add_dir", blocked["triggers"])
        self.assertFalse(self.data("status")["claude_cli_isolated"])

    def test_legacy_dirs_require_matching_session_even_when_task_id_matches(self):
        self.data("init", "--goal", "audit")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        for task in ({"claude_session_id": "another"}, {}):
            with self.subTest(task=task):
                state["subtasks"]["audit"] = {**task, "add_dirs": [str(self.root)]}
                self.state.write_text(json.dumps(state), encoding="utf-8")
                result = self.data(*EXEC, "continue", "--resume-session", "session")
                self.assertEqual(result["claude_sandbox"]["refs"], {})
                self.assertNotIn("--add-dir", self.child_args("claude"))

    def test_isolation_scans_add_dir_and_symlink_target_only_when_enabled(self):
        ref = self.root / "internal-42"
        ref.mkdir()
        link = self.project / "alias"
        paths = (ref, link) if self.symlink(link, ref, directory=True) else (ref,)
        patterns = self.root / "patterns"
        patterns.write_text("internal-[0-9]+\n", encoding="utf-8")
        env = {**MAPPED, "CCG_ISOLATION_PATTERNS_FILE": str(patterns)}
        self.data(*EXEC, "check", "--add-dir", ref, env=env)
        env["CCG_CLAUDE_ISOLATION_GUARD"] = "on"
        for path in paths:
            result = self.data(*EXEC, "check", "--add-dir", path, env=env, code=44)
            self.assertIn("internal-42", result["triggers"])


class ClaudeSandboxConfigTests(RunnerCase):
    def test_sandbox_config_and_doctor(self):
        deny = str(self.root / "deny")
        env = {
            **MAPPED, "CCG_CLAUDE_SANDBOX_WORKSPACE": "/work", "CCG_CLAUDE_SANDBOX_REFS_ROOT": "/extras",
            "CCG_CLAUDE_SANDBOX_READONLY_TOOLS": "Read", "CCG_CLAUDE_SANDBOX_WRITE_TOOLS": "Read,Edit",
            "CCG_CLAUDE_SANDBOX_FILE_TOOLS": "0", "CCG_CLAUDE_SANDBOX_RO_ENV": "WRAPPER_RO",
            "CCG_CLAUDE_SANDBOX_DENY_FILE": deny,
        }
        self.assertEqual(self.config(env=env)["claude_sandbox"], {
            "mode": "mapped", "workspace": "/work", "refs_root": "/extras",
            "readonly_tools": "Read", "write_tools": "Read,Edit", "file_tools": False,
            "ro_env": "WRAPPER_RO", "deny_file": deny,
        })
        for settings, mode, enabled in (({}, "direct", True), ({"CCG_CLAUDE_SANDBOX": "on"}, "direct", True),
                                        (MAPPED, "mapped", True), (env, "mapped", False)):
            with self.subTest(mode=mode, enabled=enabled):
                self.assertEqual(self.config(env=settings)["claude_sandbox"]["mode"], mode)
                cli = self.data("doctor", env=settings)["claude_cli"]
                self.assertEqual(cli["sandbox"], mode)
                self.assertIs(cli["file_tools_enabled"], enabled)


class ClaudeMappedSandboxTests(RunnerCase):
    def prompt(self):
        return (self.home / "claude.stdin").read_text(encoding="utf-8")

    def child_env(self):
        lines = (self.home / "claude.env").read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def assert_tools(self, result, expected):
        self.assertEqual(result["claude_sandbox"]["requested_tools"], expected)
        argv = self.child_args("claude")
        if expected is None:
            self.assertNotIn("--tools", argv)
        else:
            self.assertEqual(argv[argv.index("--tools") + 1], expected)

    def test_mapped_write_stream_tools_and_report(self):
        proc = self.run_cli(*EXEC, f"Inspect {self.project}/src", env=MAPPED)
        result = json.loads(proc.stdout)
        self.assert_tools(result, "Read,Glob,Grep,Edit,Write")
        self.assertEqual(result["claude_sandbox"], {
            "mode": "mapped", "workspace": "/workspace", "workspace_access": "read-write",
            "refs": {}, "refs_access": "read-only",
            "requested_tools": "Read,Glob,Grep,Edit,Write", "init_tools": ["Read", "Grep"],
        })
        self.assertEqual(result["stream_metrics"]["init_tools"], ["Read", "Grep"])
        self.assertIn("init session=session model=stub tools=[Read,Grep]", proc.stderr)
        self.assertNotIn("CCG_SANDBOX_WORKSPACE_RO", self.child_env())
        self.assertIn("sandbox wrapper", self.prompt())
        self.assertIn("Inspect /workspace/src", self.prompt())
        report = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("**Proxy**: `managed-by-sandbox-wrapper`", report)
        self.assertIn("**Claude Sandbox**: `" + json.dumps(result["claude_sandbox"]) + "`", report)

    def test_readonly_and_plan_set_ro_env_and_write_removes_it(self):
        for flags in (("--sandbox", "read-only", "--permission-mode", "plan"),
                      ("--permission-mode", "plan")):
            with self.subTest(flags=flags):
                result = self.data(*EXEC, "inspect", *flags, env=MAPPED)
                self.assert_tools(result, "Read,Glob,Grep")
                self.assertEqual(result["claude_sandbox"]["workspace_access"], "read-only")
                self.assertEqual(self.child_env()["CCG_SANDBOX_WORKSPACE_RO"], "1")
        env = {**MAPPED, "CCG_CLAUDE_SANDBOX_RO_ENV": "WRAPPER_RO", "WRAPPER_RO": "old",
               "CCG_CLAUDE_SANDBOX_READONLY_TOOLS": "Read", "CCG_CLAUDE_SANDBOX_WRITE_TOOLS": "Read,Edit"}
        result = self.data(*EXEC, "inspect", "--sandbox", "read-only", env=env)
        self.assert_tools(result, "Read")
        self.assertEqual(self.child_env()["WRAPPER_RO"], "1")
        self.assertNotIn("CCG_SANDBOX_WORKSPACE_RO", self.child_env())
        result = self.data(*EXEC, "update", env=env)
        self.assert_tools(result, "Read,Edit")
        self.assertNotIn("WRAPPER_RO", self.child_env())

    def test_nested_refs_longest_first_aliases_and_boundaries(self):
        first = self.project / "..vendor files!"
        second = self.root / "vendor files"
        first.mkdir()
        second.mkdir()
        link = self.root / "link"
        if not self.symlink(link, second, directory=True):
            link = second
        self.data("decide", "--note", f"See {first}/policy")
        prompt = f"Read {self.project}/src {first}/a {second}/b {link}/c {self.project}-other"
        result = self.data(*EXEC, prompt, "--add-dir", first, "--add-dir", link, "--add-dir", second, env=MAPPED)
        self.assertEqual(result["claude_sandbox"]["refs"], {
            "/refs/vendor_files": str(first), "/refs/vendor_files-2": str(second),
        })
        self.assertEqual(result["claude_sandbox"]["refs_access"], "read-only")
        self.assertNotIn("direct_add_dir_not_readonly", result.get("warnings", []))
        argv = self.child_args("claude")
        self.assertEqual([argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"],
                         [str(first), str(second)])
        self.assertIn(f"Read /workspace/src /refs/vendor_files/a /refs/vendor_files-2/b "
                      f"/refs/vendor_files-2/c {self.project}-other", self.prompt())
        self.assertIn("See /refs/vendor_files/policy", self.prompt())
        self.assertNotIn(str(first), self.prompt())

    def test_custom_roots_and_bounded_aliases(self):
        name = "a" * 60
        refs = [self.root / name, self.project / name, self.root / "!!!"]
        for ref in refs:
            ref.mkdir()
        env = {**MAPPED, "CCG_CLAUDE_SANDBOX_WORKSPACE": "/code", "CCG_CLAUDE_SANDBOX_REFS_ROOT": "/inputs/"}
        args = [part for ref in refs for part in ("--add-dir", ref)]
        result = self.data(*EXEC, f"Audit {self.project}/lib with {refs[2]}/file", *args, env=env)
        self.assertEqual(result["claude_sandbox"]["workspace"], "/code")
        self.assertEqual(result["claude_sandbox"]["refs"], {
            "/inputs/" + name[:48]: str(refs[0]), "/inputs/" + name[:46] + "-2": str(refs[1]),
            "/inputs/dir": str(refs[2]),
        })
        self.assertIn("Audit /code/lib with /inputs/dir/file", self.prompt())
        self.assertNotIn("/workspace", self.prompt())
        self.assertNotIn("/refs/", self.prompt())

    def test_sensitive_workdir_empty_and_refs_only_tool_selection(self):
        for path in (self.home, self.home / ".ssh" / "nested", self.home / ".config" / "gh"):
            with self.subTest(path=path):
                result = self.data(*EXEC, "inspect", "--workdir", path, env=MAPPED)
                self.assertIsNone(result["claude_sandbox"]["workspace"])
                self.assert_tools(result, "")
                self.assertIn("not mounted", self.prompt())
        result = self.data(*EXEC, "inspect", "--workdir", self.home, "--add-dir", self.project, env=MAPPED)
        self.assertIsNone(result["claude_sandbox"]["workspace"])
        self.assert_tools(result, "Read,Glob,Grep")
        self.assertIn("/refs/project", self.prompt())

    def test_deny_file_uses_directory_boundaries_and_direct_ignores_it(self):
        deny = self.root / "deny"
        env = {**MAPPED, "CCG_CLAUDE_SANDBOX_DENY_FILE": str(deny)}
        deny.write_text(f"# deny this subtree\n\n{self.project}\n", encoding="utf-8")
        for path in (self.project, self.project / "src"):
            result = self.data(*EXEC, "inspect", "--workdir", path, env=env)
            self.assertIsNone(result["claude_sandbox"]["workspace"])
            self.assert_tools(result, "")
        result = self.data(*EXEC, "inspect", "--workdir", self.root / "project2", env=env)
        self.assertEqual(result["claude_sandbox"]["workspace"], "/workspace")
        deny.unlink()
        proc = self.run_cli(*EXEC, "inspect", env=env, code=2)
        self.assertIn("CCG_CLAUDE_SANDBOX_DENY_FILE", proc.stderr)
        env["CCG_CLAUDE_SANDBOX"] = "off"
        self.assert_tools(self.data(*EXEC, "inspect", env=env), None)

    def test_denied_add_dirs_stop_before_probe_without_locking_workflow(self):
        self.data("init", "--goal", "audit")
        safe = self.root / "allowed"
        sensitive = self.home / ".ssh" / "nested"
        private = self.root / "denied" / "nested"
        for path in (safe, sensitive, private):
            path.mkdir(parents=True)
        link = self.root / "alias"
        if not self.symlink(link, sensitive, directory=True):
            link = sensitive
        deny = self.root / "deny"
        deny.write_text(f"{private.parent}\n", encoding="utf-8")
        env = {**MAPPED, "CCG_CLAUDE_SANDBOX_DENY_FILE": str(deny)}
        state = self.data("status")
        state["claude_session_add_dirs"] = {"secret": [str(sensitive)], "saved": [str(safe), str(private)]}
        state["subtasks"]["audit"] = {"claude_session_id": "legacy", "add_dirs": [str(private)]}
        self.state.write_text(json.dumps(state), encoding="utf-8")
        for flags in (("--add-dir", safe, "--add-dir", sensitive), ("--add-dir", private),
                      ("--add-dir", link), ("--resume-session", "secret"),
                      ("--resume-session", "saved"), ("--resume-session", "legacy")):
            with self.subTest(flags=flags):
                result = self.data(*EXEC, "inspect", *flags, env=env, code=44)
                self.assertEqual(result["reason"], "sandbox_add_dir_denied")
                self.assertNotIn("claude_sandbox", result)
                self.assertEqual(json.loads(self.state.read_text(encoding="utf-8")), state)
        self.assertFalse((self.home / "claude.version").exists())
        self.assertFalse((self.home / "claude.args").exists())
        result = self.data(*EXEC, "inspect", "--add-dir", safe, env=env)
        self.assertEqual(result["claude_sandbox"]["refs"], {"/refs/allowed": str(safe)})

    def test_resume_only_repeats_note_with_references(self):
        self.data("init", "--goal", "audit")
        self.data(*EXEC, "start", env=MAPPED)
        resume = (*EXEC, f"Continue {self.project}/src", "--resume-session", "session")
        self.data(*resume, env=MAPPED)
        self.assertEqual(self.prompt(), "Continue /workspace/src")
        ref = self.root / "other"
        ref.mkdir()
        self.data(*resume, "--add-dir", ref, env=MAPPED)
        self.data(*resume, env=MAPPED)
        self.assertIn("sandbox wrapper", self.prompt())
        self.assertIn("/refs/other", self.prompt())
        self.assertIn("Continue /workspace/src", self.prompt())

    def test_file_tools_disabled_keeps_path_mapping_and_ro_env(self):
        env = {**MAPPED, "CCG_CLAUDE_SANDBOX_FILE_TOOLS": "0"}
        result = self.data(*EXEC, f"Inspect {self.project}/src", "--sandbox", "read-only", env=env)
        self.assert_tools(result, None)
        self.assertEqual(self.child_env()["CCG_SANDBOX_WORKSPACE_RO"], "1")
        self.assertIn("Inspect /workspace/src", self.prompt())
        self.assertIn("sandbox wrapper", self.prompt())
        self.assertNotIn("Active built-in tools", self.prompt())

    def test_unreported_init_tools_are_distinct_from_an_empty_list(self):
        for tools in (None, []):
            with self.subTest(tools=tools):
                event = {"type": "system", "subtype": "init", "session_id": "session"}
                if tools is not None:
                    event["tools"] = tools
                self.stub(
                    "claude",
                    "if sys.argv[1:] == ['--version']:\n    print('1.2.3')\n    raise SystemExit(0)\n"
                    "sys.stdin.read()\n"
                    f"print({json.dumps(event)!r})\n"
                    "print('{\"type\":\"result\",\"result\":\"ok\"}')\n",
                )
                result = self.data(*EXEC, "inspect", env=MAPPED)
                self.assertEqual(result["session_id"], "session")
                self.assertEqual(result["stream_metrics"]["init_tools"], tools)
                self.assertEqual(result["claude_sandbox"]["init_tools"], tools)
