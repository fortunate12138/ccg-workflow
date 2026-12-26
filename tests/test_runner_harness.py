import json
from pathlib import Path

if __package__:
    from ._helpers import RunnerCase
else:
    from _helpers import RunnerCase


class HarnessTests(RunnerCase):
    def test_flag_environment_state_and_inherited_markers(self):
        markers = {"CLAUDECODE": "1", "CODEX_CI": "1", "ANTIGRAVITY_AGENT": "1"}
        self.data("init", "--goal", "test", "--harness", "codex")
        for args, env, harness, reason in (
            (["--harness", "claude-code"], dict(markers, CCG_HARNESS="antigravity"), "claude-code", "flag"),
            (["--harness", "auto"], dict(markers, CCG_HARNESS="antigravity"), "antigravity", "env:CCG_HARNESS"),
            ([], markers, "codex", "state"),
            ([], dict(markers, CCG_HARNESS="auto"), "codex", "state"),
        ):
            with self.subTest(args=args, env=env):
                cfg = self.config(*args, env=env)
                self.assertEqual((cfg["harness"], cfg["harness_reason"]), (harness, reason))
        self.assertEqual(self.data("route", env=markers)["harness_reason"], "state")

    def test_all_host_markers_and_default(self):
        ag = {"ANTIGRAVITY_CONVERSATION_ID": "x"}
        codex = dict(ag, CODEX_THREAD_ID="x")
        for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            cfg = self.config(env={**codex, name: "1"})
            self.assertEqual((cfg["harness"], cfg["harness_reason"]), ("claude-code", "env:" + name))
        for name in ("CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_CI"):
            cfg = self.config(env={**ag, name: ""})
            self.assertEqual((cfg["harness"], cfg["harness_reason"]), ("codex", "env:" + name))
        for name in ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID"):
            cfg = self.config(env={name: "1"})
            self.assertEqual((cfg["harness"], cfg["harness_reason"]), ("antigravity", "env:" + name))
        for env in ({}, {"CLAUDECODE": "0", "CODEX_HOME": str(self.home), "ANTIGRAVITY_GEMINI_DIR": str(self.home)}):
            cfg = self.config(env=env)
            self.assertEqual((cfg["harness"], cfg["harness_reason"]), ("antigravity", "default"))

    def test_route_and_doctor_for_each_host(self):
        self.account()
        for harness, lead, backend, frontend in (
            ("antigravity", "claude-cli", "codex-cli", "carbon"),
            ("claude-code", "host", "codex-cli", "host"),
            ("codex", "claude-cli", "host", "host"),
        ):
            with self.subTest(harness=harness):
                flags = ["--harness", harness]
                doctor = self.data("doctor", *flags)
                self.assertEqual((doctor["harness"], doctor["harness_reason"]), (harness, "flag"))
                route = self.data("route", *flags)
                self.assertEqual(route["harness"], harness)
                self.assertEqual(route["harness_reason"], "flag")
                for role, engine in (("architect_lead", lead), ("backend_and_review", backend),
                                     ("frontend_and_context", frontend)):
                    self.assertEqual(route[role]["engine"], engine)
                    self.assertIn(engine, route["topology"][role])
                if harness == "claude-code":
                    self.assertEqual(route["architect_lead"]["tier"], 1)
                    self.assertIsNone(route["architect_lead"]["next_fallback_model"])
                if harness == "codex":
                    self.assertEqual(route["architect_lead"]["next_fallback_model"], "host")
                    self.assertEqual(route["backend_and_review"]["review_engine"], "claude-cli")
                    self.assertEqual(route["topology"]["review"], ["claude-cli", "gemini-api", "host"])

    def test_network_disabled_codex_routes_to_host_without_probing_claude(self):
        env = {"GEMINI_API_KEY": "example"}
        reason = "codex_sandbox_network_disabled"
        for value in ("1", " True ", "YES"):
            with self.subTest(value=value):
                env["CODEX_SANDBOX_NETWORK_DISABLED"] = value
                route = self.data("route", env=env)
                self.assertEqual(route["harness"], "codex")
                for role in ("architect_lead", "backend_and_review", "frontend_and_context"):
                    self.assertEqual((route[role]["engine"], route[role]["selected"]), ("host", "host"))
                    self.assertEqual(route[role]["reason"], reason)
                review = route["backend_and_review"]
                self.assertEqual((review["review_engine"], review["review_selected"]), ("host", "host"))
                self.assertIsNone(route["architect_lead"]["next_fallback_model"])
                self.assertFalse((self.home / "claude.version").exists())
        other = self.data("route", "--harness", "claude-code", env=env)
        self.assertEqual(other["frontend_and_context"]["engine"], "gemini-api")
        env["CODEX_SANDBOX_NETWORK_DISABLED"] = "0"
        online = self.data("route", env=env)
        self.assertEqual(online["architect_lead"]["engine"], "claude-cli")
        self.assertEqual(online["backend_and_review"]["review_engine"], "claude-cli")
        self.assertEqual(online["frontend_and_context"]["engine"], "gemini-api")

    def test_antigravity_legacy_contract_and_tier_selection(self):
        missing = str(self.home / "missing")
        env = {"CCG_CLAUDE_BIN": missing, "CCG_CODEX_BIN": missing}
        args = ("route", "--harness", "antigravity", "--opus-model", "op", "--carbon-model", "ca",
                "--neon-model", "ne")
        route = self.data(*args, env=env)
        self.assertTrue({"workdir", "quota_checked", "claude_cli_isolated", "cn_policy_triggers",
                         "architect_lead", "backend_and_review", "frontend_and_context"} <= route.keys())
        lead = route["architect_lead"]
        self.assertTrue({"priority_chain", "primary", "secondary", "fallback", "tier", "engine", "selected",
                         "cli_model", "next_fallback_model", "downgraded", "reason"} <= lead.keys())
        self.assertTrue({"primary", "fallback", "engine", "selected", "downgraded", "reason"}
                        <= route["backend_and_review"].keys())
        self.assertTrue({"selected", "fallback"} <= route["frontend_and_context"].keys())
        self.assertFalse(route["quota_checked"])
        self.assertEqual(lead["priority_chain"], ["claude-cli", "op", "ca"])
        self.assertEqual((lead["tier"], lead["engine"], lead["selected"]), (2, "swarm-opus", "op"))
        self.assertEqual(route["backend_and_review"]["engine"], "swarm-neon")
        self.assertEqual(route["backend_and_review"]["selected"], "ne")
        quotas = json.dumps({"quotas": {"op": {"quota_remaining": "0%"}}})
        route = self.data(*args, "--swarm-models-json", quotas, env=env)
        self.assertTrue(route["quota_checked"])
        lead = route["architect_lead"]
        self.assertEqual((lead["tier"], lead["engine"], lead["selected"]), (3, "carbon", "ca"))

    def test_non_swarm_hosts_ignore_swarm_inputs(self):
        for harness in ("claude-code", "codex"):
            for flag in ("--swarm-models-json", "--swarm-models-file"):
                route = self.data("route", "--harness", harness, flag, "invalid")
                self.assertIn(flag, route["warnings"][0])
                self.assertFalse(route["quota_checked"])
                self.assertIsNone(route["architect_lead"]["secondary"])
                for role in ("architect_lead", "backend_and_review", "frontend_and_context"):
                    self.assertIsNone(route[role]["fallback"])
                    self.assertNotIn("gemini-4-", json.dumps(route[role]))
                    self.assertNotIn("gemini-helium-", json.dumps(route[role]))

    def test_external_cli_unavailable_and_gemini_readiness(self):
        self.account()
        missing = str(self.home / "missing")
        env = {"CCG_CLAUDE_BIN": missing, "CCG_CODEX_BIN": missing, "CCG_GEMINI_API_MODEL": "api",
               "CCG_GEMINI_API_REVIEW_MODEL": "review"}
        for key, engine in (("", "host"), ("example", "gemini-api")):
            env["GEMINI_API_KEY"] = key
            claude = self.data("route", "--harness", "claude-code", env=env)
            codex = self.data("route", "--harness", "codex", env=env)
            self.assertEqual(claude["backend_and_review"]["engine"], engine)
            self.assertEqual(codex["architect_lead"]["engine"], "host")
            self.assertEqual(codex["backend_and_review"]["engine"], "host")
            self.assertEqual(codex["backend_and_review"]["review_engine"], engine)
            for route in (claude, codex):
                self.assertEqual(route["frontend_and_context"]["engine"], engine)
        self.assertEqual(claude["backend_and_review"]["selected"], "api")
        self.assertEqual(codex["backend_and_review"]["review_selected"], "review")
        env["CCG_GEMINI_API_BIN"] = missing
        self.assertEqual(self.data("route", "--harness", "codex", env=env)["frontend_and_context"]["engine"], "host")

    def test_gemini_opt_out_applies_to_route_and_all_fallbacks(self):
        self.git("init", "-q")
        self.data("init", "--goal", "offline", "--harness", "claude-code")
        self.data("decide", "--answer-json", '{"gemini_web_bridge":"不启用外部 Gemini 分流"}')
        missing = str(self.home / "missing")
        env = {"CCG_CODEX_BIN": missing, "CCG_CLAUDE_BIN": missing, "GEMINI_API_KEY": "example"}
        task = ("--task-id", "job", "--prompt", "test")
        for setting, engine in ((None, "host"), ("auto", "host"), ("on", "host"), ("off", "host")):
            with self.subTest(setting=setting):
                if setting:
                    env["CCG_ALLOW_EXTERNAL_GEMINI"] = setting
                for harness, field in (("claude-code", "engine"), ("codex", "review_engine")):
                    route = self.data("route", "--harness", harness, env=env)
                    self.assertEqual(route["frontend_and_context"]["engine"], engine)
                    self.assertEqual(route["backend_and_review"][field], engine)
                    self.assertEqual("gemini-api" in str(route["topology"]), engine == "gemini-api")
                for args in (("codex-exec", *task), ("codex-review", "--mode", "uncommitted"),
                             ("claude-exec", *task, "--harness", "codex", "--sandbox", "read-only")):
                    bundle = self.data(*args, "--simulate-quota-error", env=env, code=42)
                    self.assertEqual(bundle["fallback_engine"], engine)
        self.assertFalse(self.data("status")["external_gemini_allowed"])
        self.assertNotIn("gemini-api", self.cli("resume"))

    def test_review_only_routes_and_fallbacks_keep_coding_local(self):
        self.git("init", "-q")
        self.data("init", "--goal", "review", "--harness", "claude-code")
        self.data("decide", "--external-gemini", "review_only")
        env = {"CCG_CLAUDE_BIN": str(self.home / "missing"), "GEMINI_API_KEY": "example",
               "CCG_GEMINI_API_REVIEW_MODEL": "review-model"}
        for harness in ("claude-code", "codex"):
            with self.subTest(harness=harness):
                route = self.data("route", "--harness", harness, env=env)
                backend = route["backend_and_review"]
                self.assertEqual((backend["engine"], route["frontend_and_context"]["engine"]), ("host", "host"))
                self.assertEqual((backend["review_engine"], backend["review_selected"]),
                                 ("gemini-api", "review-model"))
                for role in ("backend_and_review", "frontend_and_context"):
                    self.assertNotIn("gemini-api", route["topology"][role])
                self.assertIn("gemini-api", route["topology"]["review"])
        task = ("--task-id", "job", "--prompt", "example")
        for args, expected in (
            (("codex-exec", *task), "host"),
            (("codex-review", "--mode", "uncommitted"), "gemini-api"),
            (("claude-exec", *task, "--harness", "codex", "--sandbox", "read-only"), "gemini-api"),
        ):
            bundle = self.data(*args, "--simulate-quota-error", env=env, code=42)
            self.assertEqual(bundle["fallback_engine"], expected)

    def test_gemini_harness_flags_and_policy_environment_precedence(self):
        self.git("init", "-q")
        self.data("init", "--goal", "scope", "--harness", "claude-code")
        task = ("gemini-exec", "--task-id", "job", "--prompt", "draft", "--harness", "antigravity")
        review = ("gemini-review", "--harness", "codex")
        self.data("decide", "--external-gemini", "off")
        for cmd in (task, review):
            blocked = self.data(*cmd, env={"GEMINI_API_KEY": "example", "CCG_ALLOW_EXTERNAL_GEMINI": "all"}, code=1)
            self.assertEqual(blocked["error"], "external_gemini_not_authorized")
        self.data("decide", "--external-gemini", "all")
        env = {"GEMINI_API_KEY": "example"}
        for override in ("review", "review_only"):
            with self.subTest(override=override):
                env["CCG_ALLOW_EXTERNAL_GEMINI"] = override
                self.assertEqual(self.data(*task, env=env, code=1)["error"], "external_gemini_not_authorized")
                result = self.data(*review, env=env)
                self.assertEqual((result["harness"], result["harness_reason"]), ("codex", "flag"))
        env["CCG_ALLOW_EXTERNAL_GEMINI"] = "all"
        result = self.data(*task, env=env)
        self.assertEqual((result["harness"], result["harness_reason"]), ("antigravity", "flag"))
        self.assertEqual(self.data("status")["external_gemini_policy"], "all")

    def test_missing_codex_exec_and_review_return_fallback_bundles(self):
        self.account()
        self.git("init", "-q")
        self.data("init", "--goal", "missing binary")
        self.data("decide", "--external-gemini", "all")
        env = {"CCG_CODEX_BIN": str(self.home / "missing"), "GEMINI_API_KEY": "example"}
        for harness, allowed, engine in (("antigravity", "off", "swarm-neon"), ("claude-code", "off", "host"),
                                         ("claude-code", "on", "gemini-api"), ("codex", "on", "gemini-api")):
            for args in (("codex-exec", "--task-id", "missing", "--prompt", "offline"),
                         ("codex-review", "--mode", "uncommitted")):
                with self.subTest(harness=harness, args=args, allowed=allowed):
                    env["CCG_ALLOW_EXTERNAL_GEMINI"] = allowed
                    bundle = self.data(*args, "--harness", harness, env=env, code=42)
                    self.assertEqual(bundle["exit_code"], 42)
                    self.assertEqual(bundle["reason"], "binary_missing")
                    self.assertFalse(bundle["quota_exhausted"])
                    self.assertEqual(bundle["fallback_engine"], engine)
                    self.assertTrue(Path(bundle["fallback_prompt_file"]).is_file())
        self.assertFalse((self.home / "codex.args").exists())
        self.assertEqual(self.data("status")["codex_quota"], {"exhausted": False})
        self.assertEqual(self.data("codex-exec", "--task-id", "retry", "--prompt", "test")["exit_code"], 0)

    def test_unusable_codex_version_probe_returns_exit_42(self):
        self.account()
        self.data("init", "--goal", "broken probe")
        self.stub("codex", "raise SystemExit(1)\n")
        for args in (("codex-exec", "--task-id", "broken", "--prompt", "test"),
                     ("codex-review", "--mode", "prompt-only")):
            bundle = self.data(*args, "--harness", "claude-code", code=42)
            self.assertEqual(bundle["reason"], "binary_missing")
            self.assertFalse(bundle["quota_exhausted"])
            self.assertEqual(bundle["fallback_engine"], "host")
        self.assertEqual(self.data("status")["codex_quota"], {"exhausted": False})

    def test_codex_rate_limit_starts_cooldown_without_extending_it_on_retries(self):
        self.account()
        self.data("init", "--goal", "rate limit")
        self.stub("codex", "if sys.argv[1:] == ['--version']:\n"
                  "    print('1.2.3')\n    raise SystemExit(0)\n"
                  "print('429 Too Many Requests', file=sys.stderr)\nraise SystemExit(1)\n")
        for cmd in (("codex-exec", "--task-id", "limited", "--prompt", "test"),
                    ("codex-review", "--mode", "prompt-only")):
            with self.subTest(cmd=cmd):
                result = self.data(*cmd, "--retry-codex", code=42)
                self.assertTrue(result["quota_exhausted"])
                quota = self.data("status")["codex_quota"]
                self.assertTrue(quota["exhausted"])
                self.assertIn("exhausted_at", quota)
                retry = self.data(*cmd, code=42)
                self.assertTrue(retry["quota_exhausted"])
                self.assertIn("cooldown_active", retry["reason"])
                self.assertEqual(self.data("status")["codex_quota"], quota)

    def test_codex_review_fallback_preserves_scope(self):
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("-c", "user.name=Test", "-c", "user.email=user@example.com", "commit", "--allow-empty", "-qm", "fixture")
        env = {"GEMINI_API_KEY": "example"}
        for mode, target, engine in (("commit", "HEAD", "host"), ("prompt-only", None, "host"),
                                     ("base", "main", "gemini-api"), ("uncommitted", None, "gemini-api")):
            with self.subTest(mode=mode):
                flags = ("--target", target) if target else ()
                bundle = self.data("codex-review", "--mode", mode, *flags, "--prompt", "review focus",
                                   "--harness", "claude-code", "--simulate-quota-error", env=env, code=42)
                self.assertEqual((bundle["mode"], bundle["fallback_engine"]), (mode, engine))
                if engine == "host":
                    self.assertEqual((bundle["action"], bundle["fallback_model"]), ("FALLBACK_TO_HOST", "host"))
                brief = Path(bundle["fallback_prompt_file"]).read_text(encoding="utf-8")
                self.assertIn(mode, brief)
                self.assertIn("review focus", brief)
                if target:
                    self.assertIn(target, brief)

    def test_quota_bundles_for_all_harnesses(self):
        env = {"CCG_SIMULATE_CLAUDE_QUOTA": "1", "CCG_SIMULATE_CODEX_QUOTA": "1",
               "CCG_OPUS_MODEL": "op", "CCG_CARBON_MODEL": "ca", "CCG_NEON_MODEL": "ne"}
        task = ("--task-id", "job", "--prompt", "offline")
        for harness in ("antigravity", "claude-code", "codex"):
            for cmd, args, engine, model in (
                ("claude-exec", task, "swarm-opus", "op"),
                ("claude-exec", (*task, "--swarm-models-json", "{}"), "carbon", "ca"),
                ("codex-exec", task, "swarm-neon", "ne"),
                ("codex-review", ("--mode", "prompt-only"), "swarm-neon", "ne"),
            ):
                with self.subTest(harness=harness, cmd=cmd, engine=engine):
                    bundle = self.data(cmd, *args, "--harness", harness, env=env, code=42)
                    self.assertTrue(bundle["quota_exhausted"])
                    self.assertEqual(bundle["exit_code"], 42)
                    if harness != "antigravity":
                        engine = model = "host"
                        self.assertNotIn("SWARM", bundle["action"])
                    self.assertEqual((bundle["fallback_engine"], bundle["fallback_model"]), (engine, model))
                    brief = Path(bundle["fallback_prompt_file"]).read_text(encoding="utf-8")
                    self.assertIn(model, brief)
                    if (cmd, harness) in (("claude-exec", "claude-code"), ("codex-exec", "codex")):
                        self.assertIn("recursive_host_invocation", bundle["warnings"])

    def test_gemini_quota_fallback_and_state(self):
        env = {"CCG_SIMULATE_CODEX_QUOTA": "1", "GEMINI_API_KEY": "example",
               "CCG_GEMINI_API_MODEL": "api", "CCG_GEMINI_API_REVIEW_MODEL": "review"}
        self.git("init", "-q")
        self.data("init", "--goal", "fallback", "--harness", "claude-code")
        self.data("decide", "--external-gemini", "all")
        for cmd, args, model in (("codex-exec", ("--task-id", "test", "--prompt", "test"), "api"),
                                 ("codex-review", ("--mode", "uncommitted"), "review")):
            data = self.data(cmd, *args, env=env, code=42)
            self.assertEqual(data["harness_reason"], "state")
            self.assertEqual(data["fallback_engine"], "gemini-api")
            self.assertEqual(data["fallback_model"], model)
            self.assertEqual(self.data("status")["codex_quota"]["fallback_model"], model)
            self.assertIn(model, Path(data["fallback_prompt_file"]).read_text(encoding="utf-8"))

    def test_gemini_coding_fallback_requests_only_a_text_draft(self):
        bundle = self.data("codex-exec", "--harness", "claude-code", "--task-id", "job",
                           "--prompt", "add validation", "--simulate-quota-error",
                           env={"GEMINI_API_KEY": "example"}, code=42)
        self.assertEqual(bundle["fallback_engine"], "gemini-api")
        brief = Path(bundle["fallback_prompt_file"]).read_text(encoding="utf-8")
        for instruction in ("gemini-exec", "只返回文本", "不能修改本地文件、执行 shell 命令或运行测试",
                            "完整代码草稿", "补丁块", "测试清单", "宿主", "审查草稿", "写入本地磁盘",
                            "并运行测试", "add validation"):
            self.assertIn(instruction, brief)
        for forbidden in ("Execute the exact engineering task", "Save a concise", "workspace-write"):
            self.assertNotIn(forbidden, brief)

    def test_codex_host_uses_host_for_planning_and_gemini_for_read_only_review(self):
        env = {"CCG_SIMULATE_CLAUDE_QUOTA": "1", "GEMINI_API_KEY": "example",
               "CCG_GEMINI_API_REVIEW_MODEL": "review"}
        self.data("init", "--goal", "test", "--harness", "codex")
        self.data("decide", "--external-gemini", "review_only")
        args = ("claude-exec", "--task-id", "test", "--prompt", "test")
        plan = self.data(*args, code=42, env=env)
        self.assertEqual(plan["fallback_engine"], "host")
        self.data("checkpoint", "--phase", "4_review")
        bundle = self.data(*args, "--sandbox", "read-only", code=42, env=env)
        self.assertEqual((bundle["fallback_engine"], bundle["fallback_model"]), ("gemini-api", "review"))
        self.assertEqual(self.data("status")["lead_model"], "host")

    def test_child_markers_and_recursive_warnings(self):
        self.account()
        task = ("--task-id", "job", "--prompt", "offline")
        for cmd, args, binary, harness in (("claude-exec", task, "claude", "claude-code"),
                                           ("codex-exec", task, "codex", "codex"),
                                           ("codex-review", ("--mode", "prompt-only"), "codex", "codex")):
            with self.subTest(cmd=cmd):
                env = {"CCG_HARNESS": "antigravity", "CLAUDECODE": "1", "CODEX_CI": "1"}
                result = self.data(cmd, *args, env=env)
                self.assertEqual(self.child_args(binary)[0], harness)
                self.assertNotIn("recursive_host_invocation", result.get("warnings", []))
                if cmd.endswith("-exec"):
                    result = self.data(cmd, *args, "--harness", harness, env=env)
                    self.assertEqual(result["warnings"], ["recursive_host_invocation"])
                    self.assertEqual(result["exit_code"], 0)
