import json
from pathlib import Path

if __package__:
    from ._helpers import RunnerCase
else:
    from _helpers import RunnerCase


class RunnerWorkflowTests(RunnerCase):
    def test_goal_keeps_package_versions_and_user_text_on_resume(self):
        goal = "upgrade react@19.0.0 and document support@example.com"
        self.data("init", "--goal", goal)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["goal"], goal)
        self.assertEqual(self.data("checkpoint", "--phase", "2_plan")["goal"], goal)
        self.assertEqual(self.data("status")["goal"], goal)
        self.assertIn(goal, self.cli("resume"))

    def test_gemini_decisions_distinguish_opt_in_and_preserve_unrelated_answers(self):
        workdir = self.root / "other"
        flags = ("--workdir", workdir)
        init = self.data("init", *flags, "--goal", "choice", "--harness", "claude-code")
        for key, value, allowed in (
            ("gemini_web_bridge", "不启用外部 Gemini 分流", False),
            ("execution_layer", "Gemini 负责文档", False),
            ("Gemini", "allow external offload", False),
            ("external_gemini", "不使用", False),
            ("external_gemini", "启用外部 Gemini 分流", False),
            ("gemini_web_bridge", "不希望使用", False),
            ("gemini_web_bridge", "使用 Gemini", False),
            ("gemini_web_bridge", "review all changes", False),
            ("external_gemini", "enabled", False),
            ("external_gemini", "全面启用", True),
            ("external_gemini", "disable", False),
            ("external_gemini", "on", False),
            ("external_gemini", "all", True),
            ("external_gemini", "skip", False),
            ("external_gemini", "true", True),
            ("external_gemini", "off", False),
            ("external_gemini", "yes", False),
            ("external_gemini", "deny", False),
            ("external_gemini", "allow", False),
            ("external_gemini", "none", False),
            ("external_gemini", "unknown", False),
        ):
            with self.subTest(key=key, value=value):
                self.data("decide", *flags, "--answer-json", json.dumps({key: value}))
                state = json.loads(Path(init["state_path"]).read_text(encoding="utf-8"))
                self.assertIs(state["external_gemini_allowed"], allowed)
                self.assertEqual(state["external_gemini_policy"], "all" if allowed else "off")
        route = self.data("route", *flags, env={"GEMINI_API_KEY": "example"})
        self.assertEqual(route["frontend_and_context"]["engine"], "host")
        self.assertNotIn("gemini-api", self.cli("resume", *flags))

    def test_structured_gemini_decisions_and_text_scope_precedence(self):
        self.data("init", "--goal", "scope")
        for answers, expected in (
            ({"external_gemini_allowed": False}, "off"),
            ({"external_gemini_allowed": True}, "all"),
            ({"external_gemini_policy": "off"}, "off"),
            ({"external_gemini_policy": "review_only", "external_gemini_allowed": True}, "review_only"),
            ({"external_gemini_policy": "all"}, "all"),
            ({"gemini": "allow", "gemini_scope": "review only"}, "review_only"),
            ({"Gemini": "off", "gemini": "all"}, "off"),
            ({"gemini": "仅调研", "gemini_scope": "不用"}, "off"),
            ({"gemini": "仅用于调研和审查"}, "review_only"),
            ({"gemini": "否，跳过"}, "off"),
            ({"gemini": "启用，仅审查"}, "review_only"),
            ({"gemini": "全部启用"}, "all"),
            ({"gemini": "research + review"}, "review_only"),
            ({"gemini": "deny all"}, "off"),
            ({"gemini": "research and review"}, "review_only"),
            ({"gemini": "false"}, "off"),
            ({"gemini": "review_only"}, "review_only"),
            ({"execution_layer": "Gemini"}, "review_only"),
        ):
            with self.subTest(answers=answers):
                self.data("decide", "--answer-json", json.dumps(answers))
                state = json.loads(self.state.read_text(encoding="utf-8"))
                self.assertEqual(state["external_gemini_policy"], expected)
                self.assertIs(state["external_gemini_allowed"], expected != "off")
        self.data("decide", "--btw", "--external-gemini", "off", "--answer-json", '{"gemini":"all"}')
        self.assertEqual(self.data("status")["external_gemini_policy"], "off")

    def test_gemini_local_only_and_refusals_override_review_keywords(self):
        self.data("init", "--goal", "local review")
        for value in (
            "只在本地审查，不调用外部 Gemini", "仅本地审查", "只在本地审查", "只本地审查",
            "仅审查，不调用 Gemini", "仅审查，不外发", "仅审查，不发送",
            "Local only review", "local-only review", "review only, do not send", "review only, no external",
        ):
            with self.subTest(value=value):
                self.data("decide", "--answer-json", json.dumps({"gemini_scope": value}))
                state = json.loads(self.state.read_text(encoding="utf-8"))
                self.assertEqual(state["external_gemini_policy"], "off")
                self.assertFalse(state["external_gemini_allowed"])

    def test_gemini_limited_and_ambiguous_answers_never_expand_scope(self):
        self.data("init", "--goal", "scope")
        for value, expected in (
            ("全面使用", "all"), ("仅调研", "off"), ("enable all", "all"),
            ("仅用于生成任务书", "off"), ("full offload", "all"), ("allow only research", "off"),
            ("仅交叉检查", "review_only"), ("allow", "review_only"), ("allow research", "review_only"),
            ("review all changes", "review_only"), ("全面启用，只用于调研", "off"),
            ("只允许审阅", "review_only"), ("limited to preview", "off"),
            ("limited to review", "review_only"), ("only research, no review", "off"),
            ("full offload", "all"), ("only research without review", "off"),
            ("enable all only for review", "review_only"), ("不允许审查，只调研", "off"),
        ):
            with self.subTest(value=value):
                self.data("decide", "--answer-json", json.dumps({"gemini_scope": value}))
                state = json.loads(self.state.read_text(encoding="utf-8"))
                self.assertEqual(state["external_gemini_policy"], expected)
        self.data("decide", "--answer-json", '{"gemini":"all","gemini_scope":"only research"}')
        self.assertEqual(self.data("status")["external_gemini_policy"], "off")

    def test_gemini_explicit_values_before_init(self):
        policy_file = self.state.parent / "external_gemini_policy.json"
        for key, values, expected in (
            ("external_gemini_policy", ("off", "none", "false", "0", False), "off"),
            ("external_gemini_allowed", ("true", "1", True), "all"),
            ("gemini", (False, "0", "none"), "off"),
            ("gemini", (True, "1", "all"), "all"),
            ("external_gemini_policy", ("review_only",), "review_only"),
        ):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.data("decide", "--answer-json", json.dumps({key: value}))
                    self.assertEqual(json.loads(policy_file.read_text(encoding="utf-8")), {
                        "external_gemini_policy": expected, "external_gemini_allowed": expected != "off",
                    })
        self.assertFalse(self.state.exists())
        self.data("decide", "--answer-json", '{"gemini":"allow"}')
        self.data("init", "--goal", "review", env={"CCG_ALLOW_EXTERNAL_GEMINI": "all"})
        self.assertEqual(self.data("status")["external_gemini_policy"], "review_only")

    def test_pre_init_gemini_opt_out_is_enforced_and_inherited(self):
        self.data("decide", "--external-gemini", "off", "--answer-json", '{"gemini":"all"}')
        self.assertFalse(self.state.exists())
        self.assertEqual(self.config()["guards"]["allow_external_gemini"], "off")
        self.assertEqual(self.data("gemini-review", code=1)["error"], "external_gemini_not_authorized")
        self.data("init", "--goal", "offline", env={"CCG_ALLOW_EXTERNAL_GEMINI": "all"})
        state = self.data("status")
        self.assertEqual(state["external_gemini_policy"], "off")
        self.assertFalse(state["external_gemini_allowed"])

    def test_pre_init_btw_policy_defers_to_subsequent_workflow_decision(self):
        self.data("decide", "--btw", "--answer-json", '{"gemini_web_bridge":"仅审查"}')
        task = ("gemini-exec", "--task-id", "draft", "--prompt", "test")
        self.assertEqual(self.data(*task, code=1)["error"], "external_gemini_not_authorized")
        self.data("init", "--goal", "local")
        self.assertEqual(self.data("status")["external_gemini_policy"], "review_only")
        self.data("decide", "--external-gemini", "off")
        self.assertEqual(self.data("gemini-review", code=1)["error"], "external_gemini_not_authorized")
        self.assertFalse((self.home / "gemini-api.version").exists())

    def test_denied_gemini_commands_stop_before_reading_prompt_or_probing_cli(self):
        flags = ("--workdir", self.root / "other")
        self.data("init", "--goal", "restricted", *flags)
        env = {"GEMINI_API_KEY": "example"}
        task = ("gemini-exec", "--task-id", "draft", "--prompt-file", self.home / "missing")
        review = ("gemini-review", "--harness", "codex")
        for policy, commands in (("off", [task, review]), ("review_only", [task])):
            self.data("decide", "--external-gemini", policy, *flags)
            for cmd in commands:
                with self.subTest(policy=policy, cmd=cmd):
                    result = self.data(*cmd, *flags, env=env, code=1)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["error"], "external_gemini_not_authorized")
        for suffix in ("version", "args", "stdin"):
            self.assertFalse((self.home / ("gemini-api." + suffix)).exists())

    def test_legacy_gemini_boolean_still_blocks_direct_commands(self):
        self.data("init", "--goal", "legacy")
        state = self.data("status")
        state.pop("external_gemini_policy", None)
        state["external_gemini_allowed"] = False
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.data("gemini-review", code=1)["error"], "external_gemini_not_authorized")
        self.data("decide", "--external-gemini", "all")
        for command in (("gemini-exec", "--task-id", "job", "--prompt", "draft"), ("gemini-review",)):
            result = self.data(*command, env={"CCG_ALLOW_EXTERNAL_GEMINI": "off"}, code=1)
            self.assertEqual(result["error"], "external_gemini_not_authorized")
        self.assertTrue(self.data("status")["external_gemini_allowed"])

    def test_review_only_allows_review_but_blocks_gemini_exec(self):
        self.git("init", "-q")
        self.data("init", "--goal", "review")
        self.data("decide", "--answer-json", '{"external_gemini_policy":"review_only"}')
        env = {"GEMINI_API_KEY": "example"}
        denied = self.data("gemini-exec", "--task-id", "job", "--prompt", "draft", env=env, code=1)
        self.assertEqual(denied["error"], "external_gemini_not_authorized")
        self.assertFalse((self.home / "gemini-api.stdin").exists())
        self.assertTrue(self.data("gemini-review", "--harness", "codex", env=env)["ok"])
        self.assertTrue((self.home / "gemini-api.stdin").exists())

    def test_gemini_uncommitted_reviews_new_text_and_skips_non_sources(self):
        self.git("init", "-q")
        self.data("init", "--goal", "review")
        self.data("decide", "--external-gemini", "review_only")
        (self.project / ".git" / "info" / "exclude").write_text("ignored.txt\n", encoding="utf-8")
        (self.project / "新 file.py").write_text("print('added')\n", encoding="utf-8")
        (self.project / "ignored.txt").write_text("excluded data", encoding="utf-8")
        (self.project / "binary.dat").write_bytes(b"binary data\0text")
        (self.project / "control.dat").write_bytes(b"\x01\x02\x03")
        (self.project / "invalid.dat").write_bytes(b"\xff\xfe")
        (self.state.parent / "private.txt").write_text("internal state", encoding="utf-8")
        outside = self.home / "outside"
        outside.write_text("outside data", encoding="utf-8")
        has_link = self.symlink(self.project / "link", outside)
        env = {"GEMINI_API_KEY": "example"}
        result = self.data("gemini-review", "--mode", "uncommitted", env=env)
        prompt_file = self.home / "gemini-api.stdin"
        prompt = prompt_file.read_text(encoding="utf-8")
        self.assertGreater(result["diff_chars"], 0)
        self.assertFalse(result["diff_truncated"])
        expected = {"binary.dat": "binary", "control.dat": "binary", "invalid.dat": "invalid_utf8"}
        if has_link:
            expected["link"] = "symlink"
        self.assertEqual(result["skipped_untracked_count"], len(expected))
        self.assertEqual({item["path"]: item["reason"] for item in result["skipped_untracked_files"]}, expected)
        self.assertIn("+++ untracked: 新 file.py\nprint('added')", prompt)
        self.assertNotIn("当前无未提交代码差异", prompt)
        for excluded in ("excluded data", "binary.dat", "control.dat", "invalid.dat", "internal state",
                         "+++ untracked: .ccg/", "outside data", "+++ untracked: link"):
            self.assertNotIn(excluded, prompt)
        staged = self.data("gemini-review", "--mode", "staged", env=env)
        self.assertEqual(staged["skipped_untracked_files"], [])
        self.assertEqual(staged["skipped_untracked_count"], 0)
        self.assertNotIn("+++ untracked:", prompt_file.read_text(encoding="utf-8"))

    def test_skipped_untracked_sources_are_reported_locally_even_with_empty_diff(self):
        self.git("init", "-q")
        path = self.project / "src" / "tokenizer.py"
        path.parent.mkdir()
        path.write_text("unreviewed source", encoding="utf-8")
        result = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        self.assertEqual(result["diff_chars"], 0)
        self.assertEqual(result["skipped_untracked_count"], 1)
        self.assertEqual(result["skipped_untracked_files"], [
            {"path": "src/tokenizer.py", "reason": "sensitive_name"},
        ])
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertNotIn("tokenizer.py", prompt)
        self.assertNotIn("unreviewed source", prompt)
        self.assertNotIn("当前无未提交代码差异", prompt)
        report_path = Path(result["review_path"])
        report = report_path.read_text(encoding="utf-8")
        self.assertTrue(result["updated_latest"])
        self.assertEqual(report, report_path.with_name("latest.md").read_text(encoding="utf-8"))
        for fragment in ("1 个", "本地", "src/tokenizer.py", "sensitive_name"):
            self.assertIn(fragment, report)

    def test_untracked_plaintext_credentials_never_enter_review_content(self):
        self.git("init", "-q")
        sample = "sample-value"
        contents = {
            "settings.yaml": f"password: {sample}",
            "settings.ini": "api_key = " + "_".join(("some", "secret", "123")),
            "settings.toml": f"access_key = example-{sample}",
            "settings.local.toml": f"password = {json.dumps(sample)}",
            "settings.json": json.dumps({"client_secret": sample}),
            "headers.txt": f"Authorization: Bearer {sample}",
            "late.ini": "visible preview\n" + "x" * 17000 + f"\nPassWd: '{sample}'",
            "short.txt": "eyJ" + "abc.def.ghi",
            "key.txt": "sk-" + "x-_" * 6,
            "source.txt": "ghp_" + "x_" * 10,
        }
        for index, key in enumerate(("api_key", "API-KEY", "secret", "Token", "privateKey",
                                     "private-key", "access_key", "accessKey", "CLIENT-SECRET")):
            contents[f"config{index}.yaml"] = f"{key}: 'abcdef'"
        for name, content in contents.items():
            (self.project / name).write_text("private preview\n" + content, encoding="utf-8")
        (self.project / "safe.toml").write_text('theme = "light"', encoding="utf-8")
        result = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        self.assertEqual(result["skipped_untracked_count"], len(contents))
        self.assertEqual({item["path"]: item["reason"] for item in result["skipped_untracked_files"]},
                         {name: "sensitive_content" for name in contents})
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertIn('theme = "light"', prompt)
        report = Path(result["review_path"]).read_text(encoding="utf-8")
        self.assertIn("settings.local.toml", report)
        for text in (prompt, report, json.dumps(result)):
            self.assertNotIn(sample, text)
            self.assertNotIn("private preview", text)

    def test_untracked_unquoted_placeholders_remain_reviewable(self):
        self.git("init", "-q")
        placeholders = (
            "<enter value>", "${API_KEY}", "$VAR", "null", "None", "true", "FALSE", "off", "on",
            "auto", "example", "placeholder", "your_key_here", "changeme", "dummy", "xxxxxx", "***",
        )
        content = "\n".join(f"password: {value}  # sample" for value in placeholders)
        (self.project / "defaults.yaml").write_text(content, encoding="utf-8")
        result = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        self.assertEqual(result["skipped_untracked_files"], [])
        self.assertIn(content, (self.home / "gemini-api.stdin").read_text(encoding="utf-8"))

    def test_credential_in_filename_is_masked_in_local_skip_list(self):
        self.git("init", "-q")
        key = "sk-" + "x" * 24
        (self.project / f"{key}.txt").write_text("private", encoding="utf-8")
        result = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        self.assertEqual(result["skipped_untracked_files"], [
            {"path": "[redacted].txt", "reason": "sensitive_name"},
        ])
        self.assertNotIn(key, Path(result["review_path"]).read_text(encoding="utf-8"))
        self.assertNotIn(key, (self.home / "gemini-api.stdin").read_text(encoding="utf-8"))

    def test_untracked_review_omits_sensitive_names_and_credentials_before_clipping(self):
        self.git("init", "-q")
        names = (
            ".env", ".env.local", "prod.env", "config/Auth.JSON", "credentials-prod.json",
            "mySecrets/config.py", "api_token.txt", "client.pem", "server.key", "client.p12",
            "cert.pfx", "vault.kdbx", "id_rsa.pub", "id_ed25519", ".netrc", ".npmrc", ".pypirc",
            "service-account-1.json", "credentials/.env.example",
        )
        for name in names:
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("excluded by name", encoding="utf-8")
        for name in (".env.example", ".example.env"):
            (self.project / name).write_text("sample values", encoding="utf-8")
        contents = {
            "plain.txt": "-----BEGIN " + "RSA PRIVATE KEY-----",
            "split.txt": "x" * (16 * 1024 - 12) + "sk-" + "a" * 16,
            "late.py": "x" * 17000 + "AIza" + "b" * 20,
            ".example.ini": "ghp_" + "c" * 20,
            "session.json": "eyJ" + "d" * 20 + "." + "e" * 10,
        }
        for name, content in contents.items():
            (self.project / name).write_text(content + "\nexcluded by content", encoding="utf-8")
        self.data("gemini-review", "--mode", "uncommitted", env={"GEMINI_API_KEY": "example"})
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertNotIn("excluded by name", prompt)
        self.assertNotIn("excluded by content", prompt)
        for name in names:
            self.assertNotIn(f"+++ untracked: {name}\n", prompt)
        for name, content in contents.items():
            self.assertIn(f"[skipped sensitive untracked file: {name}]", prompt)
            self.assertNotIn(content[:40], prompt)
        for name in (".env.example", ".example.env"):
            self.assertIn(f"+++ untracked: {name}\nsample values", prompt)

    def test_untracked_review_omits_previews_when_scan_limit_is_exceeded(self):
        self.git("init", "-q")
        (self.project / "huge.txt").write_bytes(b"unscanned preview" + b"x" * (1024 * 1024))
        result = self.data("gemini-review", env={"GEMINI_API_KEY": "example"})
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertTrue(result["diff_truncated"])
        self.assertEqual(result["skipped_untracked_files"], [{"path": "huge.txt", "reason": "oversized"}])
        self.assertIn("[skipped oversized untracked file: huge.txt]", prompt)
        self.assertNotIn("unscanned preview", prompt)

    def test_gemini_untracked_previews_respect_file_and_total_limits(self):
        self.git("init", "-q")
        tracked = self.project / "tracked.py"
        tracked.write_text("before\n", encoding="utf-8")
        self.git("add", "tracked.py")
        self.git("-c", "user.name=Test", "-c", "user.email=user@example.com", "commit", "-qm", "fixture")
        tracked.write_text("after\n", encoding="utf-8")
        for index in range(10):
            (self.project / f"file{index}.txt").write_text("文" * 20000 + "end marker", encoding="utf-8")
        env = {"GEMINI_API_KEY": "example"}
        result = self.data("gemini-review", env=env)
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertTrue(result["diff_truncated"])
        self.assertIn("+after", prompt)
        self.assertIn("+++ untracked: file1.txt", prompt)
        self.assertIn("[file truncated]", prompt)
        self.assertNotIn("end marker", prompt)
        self.assertNotIn("\ufffd", prompt)
        for index in range(10):
            (self.project / f"file{index}.txt").write_text("x" * 15000, encoding="utf-8")
        result = self.data("gemini-review", env=env)
        self.assertTrue(result["diff_truncated"])
        self.assertLessEqual(result["diff_chars"], 100000)
        prompt = (self.home / "gemini-api.stdin").read_text(encoding="utf-8")
        self.assertIn("[diff truncated", prompt)
        self.assertNotIn("file9.txt", prompt)
        self.assertIn({"path": "file9.txt", "reason": "diff_limit"}, result["skipped_untracked_files"])

    def test_checkpoint_decide_and_resume(self):
        self.assertEqual(self.cli("status"), "NO_ACTIVE_CCG_WORKFLOW")
        init = self.data("init", "--goal", "workflow", "--harness", "codex")
        self.assertEqual(init["harness"], "codex")
        self.assertEqual(Path(init["state_path"]), self.state)
        self.assertTrue(Path(init["plan_path"]).is_file())
        self.cli("init", "--goal", "refuse overwrite", code=1)
        check = self.data("checkpoint", "--phase", "2_plan", "--status", "waiting_user",
                          "--subtask", "db:pending:host:design", "--note", "plan ready")
        self.assertEqual(check["current_phase"], "2_plan")
        self.assertEqual(check["subtasks"]["db"]["owner"], "host")
        self.assertEqual(check["workflow_id"], init["workflow_id"])
        self.assertEqual(check["harness"], "codex")
        decision = self.data("decide", "--answer-json", '{"db":"sqlite"}', "--note", "confirmed")
        self.assertTrue(decision["recorded"])
        self.assertEqual(decision["next_action"], "CONTINUE_WORKFLOW")
        self.data("decide", "--btw", "--note", "offline only")
        status = self.data("status")
        self.assertEqual(status["status"], "in_progress")
        self.assertEqual(status["harness"], "codex")
        decisions = Path(status["decisions_file"]).read_text(encoding="utf-8")
        self.assertIn("sqlite", decisions)
        self.assertIn("offline only", Path(status["notes_file"]).read_text(encoding="utf-8"))
        brief = self.cli("resume", "--new-lead-model", "host", "--reason", "manual",
                         env={"CLAUDECODE": "1"})
        self.assertIn("**Harness**: `codex` (state)", brief)
        self.assertIn("manual", brief)
        self.assertIn("db", brief)
        self.assertIn("2_plan", brief)
        self.assertEqual(self.data("status")["lead_model"], "host")
        self.assertIn("**Harness**: `claude-code` (flag)", self.cli("resume", "--harness", "claude-code"))
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["harness"], "claude-code")
        self.assertEqual(self.data("route")["harness"], "claude-code")
        self.cli("resume", "--harness", "auto", env={"CCG_HARNESS": "antigravity"})
        self.assertEqual(self.data("status")["harness"], "claude-code")
        done = self.data("checkpoint", "--subtask", "db:done", "--status", "completed")
        self.assertEqual(done["current_phase"], "5_done")
        self.assertIn("completed", self.cli("resume"))

    def test_harness_persists_in_explicit_workdir(self):
        for harness in ("antigravity", "claude-code", "codex"):
            with self.subTest(harness=harness):
                project = self.root / harness
                flags = ("--workdir", project)
                init = self.data("init", *flags, "--goal", "persist", "--harness", harness)
                state = json.loads(Path(init["state_path"]).read_text(encoding="utf-8"))
                self.assertEqual(state["harness"], harness)
                self.assertEqual(init["harness_reason"], "flag")
                if harness == "claude-code":
                    self.assertEqual(state["lead_model"], "host")
                route = self.data("route", *flags, env={"CLAUDECODE": "1"})
                self.assertEqual((route["harness"], route["harness_reason"]), (harness, "state"))
                self.assertEqual(self.data("status", *flags)["active_routing"], route)
                self.assertIn(f"`{harness}` (state)", self.cli("resume", *flags))

    def test_state_commands_accept_uniform_harness_flag(self):
        flags = ("--harness", "codex")
        self.data("init", "--goal", "uniform", *flags)
        self.data("checkpoint", "--phase", "2_plan", *flags)
        self.data("decide", "--external-gemini", "off", *flags)
        state = self.data("status", *flags)
        self.assertEqual((state["harness"], state["current_phase"]), ("codex", "2_plan"))

    def test_legacy_state_without_harness(self):
        self.data("init", "--goal", "legacy")
        state = self.data("status")
        state.pop("harness")
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.data("route")["harness_reason"], "default")
        self.assertEqual(self.data("route", env={"CODEX_CI": "1"})["harness"], "codex")
        self.data("checkpoint", "--phase", "4_review")
        self.assertIn("custom-neon", self.cli("resume", env={"CCG_NEON_MODEL": "custom-neon"}))

    def test_exit_43_records_and_resolves_real_pending_decision(self):
        self.account()
        self.data("init", "--goal", "decision", "--harness", "claude-code")
        question = {"summary": "choose", "questions": [{"question": "storage?", "options": ["local"]}]}
        message = "<CCG_BTW>note</CCG_BTW>\n<CCG_DECISION>" + json.dumps(question) + "</CCG_DECISION>"
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": message}}
        response = self.home / "response"
        response.write_text(json.dumps(event) + "\n", encoding="utf-8")
        args = ("codex-exec", "--task-id", "db")
        pending = self.data(*args, "--prompt", "choose storage", code=43)
        self.assertEqual(pending["exit_code"], 43)
        self.assertEqual(pending["btw_notes"], ["note"])
        self.assertEqual(pending["decision"]["questions"], question["questions"])
        status = self.data("status")
        self.assertEqual(status["status"], "waiting_user")
        self.assertEqual(status["pending_decision_data"]["thread_id"], "thread")
        resolved = self.data("decide", "--answer-json", '{"storage":"local"}')
        self.assertTrue(resolved["resolved_pending"])
        self.assertEqual(resolved["next_action"], "RESUME_CODEX_EXEC")
        self.assertFalse(Path(pending["decision_file"]).exists())
        self.assertEqual(self.data("status")["status"], "in_progress")
        response.unlink()
        self.data(*args, "--resume-session", resolved["thread_id"], "--prompt-file", resolved["resume_prompt_file"])
        self.assertIn("local", (self.home / "codex.stdin").read_text(encoding="utf-8"))
        self.assertIn("thread", self.cli("resume"))
        self.assertEqual(self.data("status")["subtasks"]["db"]["status"], "done")
