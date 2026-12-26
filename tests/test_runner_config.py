import importlib.util
import json
import os
from pathlib import Path
import shutil

if __package__:
    from ._helpers import RUNNER, RunnerCase, write_stub
else:
    from _helpers import RUNNER, RunnerCase, write_stub


class RunnerConfigTests(RunnerCase):
    def test_defaults_and_config_keys(self):
        config = self.config()
        self.assertEqual(set(config), {
            "version", "harness", "harness_reason", "paths", "proxy", "models", "guards",
            "show_email", "claude_write_permission_mode", "claude_sandbox", "binaries",
        })
        self.assertEqual(config["claude_sandbox"], {
            "mode": "direct", "workspace": "/workspace", "refs_root": "/refs",
            "readonly_tools": "Read,Glob,Grep", "write_tools": "Read,Glob,Grep,Edit,Write",
            "file_tools": True, "ro_env": "CCG_SANDBOX_WORKSPACE_RO", "deny_file": None,
        })
        self.assertEqual(config["paths"], {
            "scratch_dir": str(self.home / ".gemini" / "antigravity" / "scratch"),
            "ide_install_dir": None,
            "gemini_api_env_file": str(self.home / ".config" / "gemini-api" / "env"),
            "codex_policy_file": str(self.home / ".codex" / "ccg_personal_policy.json"),
        })
        self.assertEqual(config["models"], {
            "claude_cli": "opus", "opus": "claude-opus-5-5-high", "carbon": "gemini-4-carbon-high",
            "neon": "gemini-4-neon-high", "helium": "gemini-helium-high",
            "codex_default": "gpt-6.2-sol", "gemini_api": "gemini-4-neon",
            "gemini_api_review": "gemini-4-neon", "gemini_api_ping": "gemini-3.5-flash-lite",
        })
        self.assertEqual(config["guards"], {
            "codex_account": "off", "claude_isolation": "off", "allow_external_gemini": "auto",
        })
        self.assertFalse(config["show_email"])
        self.assertIsNone(config["proxy"])
        self.assertEqual(config["claude_write_permission_mode"], "bypassPermissions")
        self.assertEqual(set(config["binaries"]), {"claude", "codex", "gemini_api"})
        self.assertIn("antigravity", self.cli("config"))

    def test_external_gemini_environment_only_narrows_saved_choice(self):
        self.data("init", "--goal", "local")
        self.assertEqual(self.config()["guards"]["allow_external_gemini"], "off")
        for saved, override, values in (
            ("off", "off", ("1", "true", "on", "yes", "all")),
            ("all", "review_only", ("review", "review_only")),
            ("review_only", "off", ("0", "false", "off", "no")),
        ):
            self.data("decide", "--external-gemini", saved)
            for value in ("auto", *values):
                with self.subTest(saved=saved, value=value):
                    config = self.config(env={"CCG_ALLOW_EXTERNAL_GEMINI": value})
                    self.assertEqual(config["guards"]["allow_external_gemini"], saved if value == "auto" else override)
            self.assertEqual(self.config()["guards"]["allow_external_gemini"], saved)

    def test_version_from_manifest_and_standalone_fallback(self):
        expected = json.loads((RUNNER.parents[3] / "plugin.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(self.cli("--version"), expected)
        self.assertEqual(self.config()["version"], expected)
        runner = self.home / "skills" / "ccg" / "scripts" / RUNNER.name
        runner.parent.mkdir(parents=True)
        shutil.copyfile(RUNNER, runner)
        self.assertEqual(self.cli("--version", runner=runner), "1.6.0")
        manifest = self.home / "plugin.json"
        manifest.write_text('{"version":"9.8.7"}', encoding="utf-8")
        self.assertEqual(self.cli("--version", runner=runner), "9.8.7")
        manifest.write_text("invalid", encoding="utf-8")
        self.assertEqual(self.config(runner=runner)["version"], "1.6.0")

    def test_ide_protection_and_scratch_overrides(self):
        base = self.home / "custom"
        env = {"ANTIGRAVITY_GEMINI_DIR": str(base)}
        self.assertEqual(Path(self.config(env=env)["paths"]["scratch_dir"]), base / "antigravity" / "scratch")
        scratch = self.home / "scratch"
        env["CCG_SCRATCH_DIR"] = str(scratch)
        self.assertEqual(Path(self.data("init", "--goal", "local", env=env)["workdir"]), self.project)
        env["CCG_IDE_INSTALL_DIR"] = str(self.project)
        cfg = self.config(env=env)["paths"]
        self.assertEqual(cfg["ide_install_dir"], str(self.project))
        self.assertEqual(cfg["scratch_dir"], str(scratch))
        redirected = self.data("init", "--goal", "protected", "--workdir", self.project / "nested", env=env)
        self.assertEqual(Path(redirected["workdir"]), scratch)
        self.assertTrue(Path(redirected["state_path"]).is_file())
        self.assertFalse((self.project / "nested").exists())

    def test_proxy_precedence_and_no_fallback(self):
        self.assertIsNone(self.config()["proxy"])
        profile = self.home / ".profile"
        profile.write_text('export https_proxy="http://proxy.example.com:8080"\n', encoding="utf-8")
        self.assertEqual(self.config()["proxy"], "http://proxy.example.com:8080")
        for value in ("off", "none", "", "  "):
            with self.subTest(value=value):
                self.assertIsNone(self.config(env={"CCG_PROXY": value})["proxy"])
        env = {"CCG_PROXY": "https://user:private@example.com:8443?key=hidden"}
        self.assertEqual(self.config(env=env)["proxy"], "https://example.com:8443")

    def test_proxy_forwarding_and_explicit_disable(self):
        self.account()
        args = ("codex-exec", "--task-id", "proxy", "--prompt", "test")
        proxy = "http://proxy.example.com:8080"
        self.data(*args, env={"CCG_PROXY": proxy})
        self.assertEqual(self.child_args("codex")[1], proxy)
        for env in ({"HTTPS_PROXY": proxy}, {"CCG_PROXY": "off", "HTTPS_PROXY": proxy}):
            self.data(*args, env=env)
            self.assertEqual(self.child_args("codex")[1], "")

    def test_explicit_binaries_win_over_path_and_higher_versions(self):
        overrides = {}
        for key, name in (("CLAUDE", "claude"), ("CODEX", "codex"), ("GEMINI_API", "gemini-api")):
            path = write_stub(self.home / ("custom-" + name), "print('0.0.1')\n")
            overrides["CCG_" + key + "_BIN"] = str(path)
        self.assertEqual(self.config(env=overrides)["binaries"], {
            k.lower(): overrides["CCG_" + k + "_BIN"] for k in ("CLAUDE", "CODEX", "GEMINI_API")
        })
        missing = {k: str(self.home / "not-installed") for k in overrides}
        self.assertTrue(all(v is None for v in self.config(env=missing)["binaries"].values()))

    def test_bare_binary_overrides_only_search_path(self):
        local = write_stub(self.project / "only-in-project", self._probe_stub())
        env = {key: local.name for key in self.env if key.endswith("_BIN")}
        self.assertTrue(all(path is None for path in self.config(env=env)["binaries"].values()))
        self.assertFalse((self.home / "probed").exists())
        env = {key: "./" + local.name for key in env}
        self.assertEqual(set(self.config(env=env)["binaries"].values()), {str(local)})
        if os.name != "nt":
            local.chmod(0o644)
            self.assertTrue(all(path is None for path in self.config(env=env)["binaries"].values()))
        env = {key: Path(self.env[key]).name for key in env}
        self.assertEqual(set(self.config(env=env)["binaries"].values()), {self.env[key] for key in env})

    def test_discovery_from_home_filters_target_project_but_keeps_local_bin(self):
        local_bin = self.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        nested = self.project / "bin"
        nested.mkdir()
        alias = self.home / "alias"
        alias.mkdir()
        target = self.home / "target"
        if os.name == "nt":
            target = self.project
        else:
            target.symlink_to(self.project, target_is_directory=True)
        expected = {}
        for name in ("claude", "codex", "gemini-api"):
            key = "CCG_" + name.upper().replace("-", "_") + "_BIN"
            executable = Path(self.env[key])
            expected[name] = local_bin / executable.name
            shutil.copy2(executable, expected[name])
            if os.name == "nt":
                shutil.copy2(executable.with_suffix(".py"), expected[name].with_suffix(".py"))
            for folder in (self.home, self.project, nested):
                write_stub(folder / name, self._probe_stub())
            if os.name != "nt":
                (alias / name).symlink_to(nested / name)
        env = {"CCG_CLAUDE_BIN": "", "CCG_CODEX_BIN": "codex", "CCG_GEMINI_API_BIN": "",
               "PATH": os.pathsep.join(["", ".", str(self.home), str(target), str(nested),
                                        str(alias), str(local_bin), self.env["PATH"]])}
        report = self.data("doctor", "--workdir", target, cwd=self.home, env=env)
        self.assertEqual(os.path.normcase(report["claude_cli"]["bin"]), os.path.normcase(str(expected["claude"])))
        self.assertEqual(os.path.normcase(report["codex_bin"]), os.path.normcase(str(expected["codex"])))
        self.assertEqual(os.path.normcase(report["gemini_api_cli"]["bin"]), os.path.normcase(str(expected["gemini-api"])))
        self.assertFalse((self.home / "probed").exists())
        env["PATH"] = os.pathsep.join([str(self.home), str(local_bin), self.env["PATH"]])
        binaries = self.config(cwd=self.home, env=env)["binaries"]
        self.assertEqual({os.path.normcase(str(Path(binary).parent)) for binary in binaries.values()},
                         {os.path.normcase(str(local_bin))})
        self.assertFalse((self.home / "probed").exists())

    def test_auto_probe_skips_cwd_descendants_and_project_symlinks(self):
        nested = self.project / "bin"
        nested.mkdir()
        alias = self.home / "alias"
        indirect = self.home / "indirect"
        indirect.mkdir()
        safe = self.home / "bin"
        paths = ["", ".", str(self.project), str(nested), str(nested / "..")]
        if os.name != "nt":
            alias.symlink_to(self.project, target_is_directory=True)
            paths.extend([str(alias), str(indirect)])
            (self.home / ".local").mkdir()
            (self.home / ".local" / "bin").symlink_to(nested, target_is_directory=True)
        env = {"CCG_CLAUDE_BIN": "", "CCG_CODEX_BIN": "codex", "CCG_GEMINI_API_BIN": "",
               "PATH": os.pathsep.join([*paths, self.env["PATH"]]), "PATHEXT": ".EXE;.CMD"}
        for tool in ("claude", "codex", "gemini-api"):
            filename = tool + (".CMD" if os.name == "nt" else "")
            if os.name != "nt":
                (indirect / filename).symlink_to(self.project / filename)
            for directory in (self.project, nested):
                write_stub(directory / filename, self._probe_stub())
        binaries = self.config(env=env)["binaries"]
        self.assertFalse((self.home / "probed").exists())
        for name, binary in binaries.items():
            self.assertEqual(Path(binary).parent, safe, name)

    @staticmethod
    def _probe_stub():
        return "from pathlib import Path\n(Path.home() / 'probed').touch()\nprint('9.9.9')\n"

    def test_codex_model_only_uses_top_level_config(self):
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        cfg = codex_home / "config.toml"
        env = {"CCG_CODEX_DEFAULT_MODEL": "from-env"}
        for header in ("  [profiles.work]", "[[servers]]", "[other] # model settings"):
            with self.subTest(header=header):
                cfg.write_text(f'# model = "comment"\n{header}\nmodel = "nested"\n', encoding="utf-8")
                self.assertEqual(self.config(env=env)["models"]["codex_default"], "from-env")
        cfg.write_text('# [example]\nmodel = "top"\n[profiles.work]\nmodel = "nested"\n', encoding="utf-8")
        self.assertEqual(self.config(env=env)["models"]["codex_default"], "top")

    def test_helium_model_accepts_legacy_hydrogen_variable(self):
        for env, expected in (
            ({}, "gemini-helium-high"),
            ({"CCG_HYDROGEN_MODEL": "legacy"}, "legacy"),
            ({"CCG_HELIUM_MODEL": "new", "CCG_HYDROGEN_MODEL": "legacy"}, "new"),
            ({"CCG_HELIUM_MODEL": " ", "CCG_HYDROGEN_MODEL": "legacy"}, "legacy"),
            ({"CCG_HELIUM_MODEL": "", "CCG_HYDROGEN_MODEL": " legacy "}, "legacy"),
            ({"CCG_HELIUM_MODEL": " ", "CCG_HYDROGEN_MODEL": "\t "}, "gemini-helium-high"),
            ({"CCG_HYDROGEN_MODEL": ""}, "gemini-helium-high"),
        ):
            with self.subTest(env=env):
                models = self.config(env=env)["models"]
                self.assertEqual(models["helium"], expected)
                self.assertNotIn("hydrogen", models)
                route = self.data("route", "--harness", "antigravity", env=env)
                self.assertEqual(route["frontend_and_context"]["fallback"], expected)
                self.assertEqual(route["topology"]["frontend_and_context"], ["carbon", "helium"])
                self.assertNotIn("hydrogen", json.dumps(route))

    def test_explicit_hydrogen_id_is_preserved_without_warnings(self):
        model = "gemini-4-hydrogen-high"
        env = {"CCG_HYDROGEN_MODEL": model}
        config = self.run_cli("config", "--json", env=env)
        route = self.run_cli("route", "--harness", "antigravity", env=env)
        self.assertEqual(config.stderr, "")
        self.assertEqual(route.stderr, "")
        self.assertEqual(json.loads(config.stdout)["models"]["helium"], model)
        routing = json.loads(route.stdout)
        self.assertEqual(routing["frontend_and_context"]["fallback"], model)
        self.assertEqual(routing["topology"]["frontend_and_context"], ["carbon", "helium"])

    def test_model_overrides_and_cli_priority(self):
        self.account()
        models = {key: "test-" + key for key in self.config()["models"]}
        env = {"CCG_" + key.upper() + "_MODEL": value for key, value in models.items()}
        self.assertEqual(self.config(env=env)["models"], models)
        route = self.data("route", "--opus-model", "flag", env=env)
        lead = route["architect_lead"]
        self.assertEqual(lead["cli_model"], models["claude_cli"])
        self.assertEqual(lead["priority_chain"], ["claude-cli", "flag", models["carbon"]])
        self.assertEqual(route["backend_and_review"]["fallback"], models["neon"])
        self.assertEqual(route["backend_and_review"]["selected"], models["codex_default"])
        self.assertEqual(route["frontend_and_context"]["fallback"], models["helium"])
        args = ("--task-id", "test", "--prompt", "test")
        self.data("codex-exec", *args, env=env)
        self.assertIn(models["codex_default"], self.child_args("codex"))
        self.data("claude-exec", *args, env=env)
        self.assertIn(models["claude_cli"], self.child_args("claude"))
        codex_home = self.account(codex_home=self.home / "custom")
        (codex_home / "config.toml").write_text('model = "file-model"\n', encoding="utf-8")
        env["CODEX_HOME"] = str(codex_home)
        self.assertEqual(self.config(env=env)["models"]["codex_default"], "file-model")
        self.data("codex-review", "--mode", "prompt-only", "--model", "flag-model", env=env)
        self.assertIn("flag-model", self.child_args("codex"))

    def test_gemini_env_file_and_models(self):
        path = self.home / "gemini.env"
        placeholder = "example-value"
        path.write_text("export GEMINI_API_KEY=" + placeholder + "\n", encoding="utf-8")
        env = {"CCG_GEMINI_API_ENV_FILE": str(path), "CCG_GEMINI_API_MODEL": "execute",
               "CCG_GEMINI_API_REVIEW_MODEL": "review", "CCG_GEMINI_API_PING_MODEL": "ping"}
        self.assertEqual(self.config(env=env)["paths"]["gemini_api_env_file"], str(path))
        doctor = self.data("doctor", "--ping", env=env)
        self.assertNotIn(placeholder, json.dumps(doctor))
        self.assertTrue(doctor["gemini_api_cli"]["key_configured"])
        self.assertEqual(doctor["gemini_api_ping"]["model"], "ping")
        self.assertIn("ping", self.child_args("gemini-api"))
        self.assertEqual(self.data("gemini-exec", "--task-id", "g", "--prompt", "test", env=env)["model"], "execute")
        self.assertEqual(self.data("gemini-review", env=env)["model"], "review")

    def test_claude_write_permissions(self):
        args = ("claude-exec", "--task-id", "perm", "--prompt", "test")
        self.data(*args)
        self.assertIn("bypassPermissions", self.child_args("claude"))
        env = {"CCG_CLAUDE_WRITE_PERMISSION_MODE": "acceptEdits"}
        self.assertEqual(self.config(env=env)["claude_write_permission_mode"], "acceptEdits")
        for flags, mode in (([], "acceptEdits"), (["--permission-mode", "dontAsk"], "dontAsk"),
                            (["--sandbox", "read-only"], "plan")):
            self.data(*args, *flags, env=env)
            child = self.child_args("claude")
            self.assertEqual(child[child.index("--permission-mode") + 1], mode)

    def test_email_masking_and_opt_in(self):
        self.account()
        self.data("init", "--goal", "test")
        for cmd in ("doctor", "route", "status"):
            output = self.cli(cmd)
            self.assertNotIn("user@example.com", output)
            self.assertIn("u***@example.com", output)
        self.assertNotIn("user@example.com", self.state.read_text(encoding="utf-8"))
        env = {"CCG_SHOW_EMAIL": "1"}
        self.assertTrue(self.config(env=env)["show_email"])
        for cmd in ("doctor", "route", "status"):
            self.assertIn("user@example.com", self.cli(cmd, env=env))
        self.assertNotIn("user@example.com", self.cli("status"))

    def test_account_guard_off_and_personal(self):
        env = {"CCG_CODEX_ACCOUNT_GUARD": "personal"}
        self.assertEqual(self.config(env=env)["guards"]["codex_account"], "personal")
        account = self.data("doctor")["codex_account"]
        self.assertTrue(account["ok"])
        self.assertEqual((account["reason"], account["guard"]), ("guard_disabled", "off"))
        self.assertFalse(self.data("doctor", env=env)["codex_account"]["ok"])
        self.account("business")
        self.assertTrue(self.data("doctor")["codex_account"]["ok"])
        self.assertFalse(self.data("doctor", env=env)["codex_account"]["ok"])
        self.assertEqual(self.data("route", env=env)["backend_and_review"]["engine"], "swarm-neon")
        denied = self.data("codex-exec", "--task-id", "guard", "--prompt", "test", env=env, code=42)
        self.assertIn("codex_personal_account_guard", denied["diagnostic"])

    def test_guard_off_still_requires_codex_login(self):
        self.data("init", "--goal", "login", "--harness", "claude-code")
        env = {"CCG_CODEX_ACCOUNT_GUARD": "off", "OPENAI_API_KEY": " "}
        auth = self.home / ".codex" / "auth.json"
        auth.parent.mkdir()
        for content in (None, "", "{", "{}", "null", "[]"):
            with self.subTest(content=content):
                if content is not None:
                    auth.write_text(content, encoding="utf-8")
                backend = self.data("route", env=env)["backend_and_review"]
                self.assertEqual((backend["engine"], backend["reason"]), ("host", "codex_not_logged_in"))
                for cmd in (("codex-exec", "--task-id", "job", "--prompt", "example"),
                            ("codex-review", "--mode", "prompt-only")):
                    result = self.data(*cmd, env=env, code=42)
                    self.assertEqual(result["reason"], "policy_blocked")
                    self.assertEqual(result["fallback_engine"], "host")
                    self.assertFalse(result["quota_exhausted"])
        self.assertFalse((self.home / "codex.args").exists())
        self.assertFalse((self.home / "codex.version").exists())
        self.assertFalse(self.data("status")["codex_quota"]["exhausted"])

    def test_guard_off_accepts_api_keys_and_organization_plans(self):
        env = {"CCG_CODEX_ACCOUNT_GUARD": "off"}
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY"):
            with self.subTest(key=key):
                settings = {**env, key: "example"}
                self.assertEqual(self.data("route", env=settings)["backend_and_review"]["engine"], "codex-cli")
                self.data("codex-exec", "--task-id", "key", "--prompt", "example", env=settings)
        for plan in ("business", "team", "enterprise"):
            with self.subTest(plan=plan):
                self.account(plan)
                self.assertEqual(self.data("route", env=env)["backend_and_review"]["engine"], "codex-cli")
                self.data("codex-review", "--mode", "prompt-only", env=env)

    def test_email_allowlist_and_policy_overrides(self):
        directory = self.account(codex_home=self.home / "custom")
        env = {"CODEX_HOME": str(directory), "CCG_CODEX_ACCOUNT_GUARD": "personal"}
        policy = directory / "ccg_personal_policy.json"
        self.assertEqual(self.config(env=env)["paths"]["codex_policy_file"], str(policy))
        policy.write_text('{"allowed_emails":["other@example.com"]}', encoding="utf-8")
        account = self.data("doctor", env=env)["codex_account"]
        self.assertFalse(account["ok"])
        self.assertIn("u***@example.com", account["reason"])
        self.assertNotIn("user@example.com", self.cli("route", env=env))
        allowed = dict(env, CCG_CODEX_ALLOWED_EMAILS="USER@example.com")
        self.assertTrue(self.data("doctor", env=allowed)["codex_account"]["ok"])
        override = self.home / "policy.json"
        override.write_text('{"allowed_emails":["user@example.com"]}', encoding="utf-8")
        env["CCG_CODEX_POLICY_FILE"] = str(override)
        self.assertEqual(self.config(env=env)["paths"]["codex_policy_file"], str(override))
        self.assertTrue(self.data("doctor", env=env)["codex_account"]["ok"])

    def test_personal_guard_fails_closed_on_policy_file_errors(self):
        directory = self.account()
        self.data("init", "--goal", "policy")
        env = {"CCG_CODEX_ACCOUNT_GUARD": "personal", "CCG_CODEX_ALLOWED_EMAILS": "user@example.com"}
        self.assertTrue(self.data("doctor", env=env)["codex_account"]["ok"])
        default = directory / "ccg_personal_policy.json"
        override = self.home / "override.json"
        for path, content in ((override, None), (override, "{"), (directory, None),
                              (default, "{"), (default, '{"allowed_emails":null}')):
            with self.subTest(path=path, content=content):
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                settings = env if path == default else dict(env, CCG_CODEX_POLICY_FILE=str(path))
                account = self.data("doctor", env=settings)["codex_account"]
                self.assertFalse(account["ok"])
                self.assertIn("codex_policy_file_error", account["reason"])
        self.assertTrue(self.data("doctor")["codex_account"]["ok"])
        self.assertEqual(self.data("route", env=env)["backend_and_review"]["engine"], "swarm-neon")
        for cmd in (("codex-exec", "--task-id", "test", "--prompt", "test"),
                    ("codex-review", "--mode", "prompt-only")):
            bundle = self.data(*cmd, env=env, code=42)
            self.assertIn("codex_policy_file_error", bundle["diagnostic"])
            self.assertFalse(bundle["quota_exhausted"])
        self.assertFalse((self.home / "codex.args").exists())
        self.assertEqual(self.data("status")["codex_quota"], {"exhausted": False})
        default.write_text('{"allowed_emails":["user@example.com"]}', encoding="utf-8")
        self.assertEqual(self.data("codex-review", "--mode", "prompt-only", env=env)["exit_code"], 0)

    def test_isolation_off_on_and_extra_patterns(self):
        args = ("route", "--goal", "deploy to 10.1.2.3")
        self.assertFalse(self.data(*args)["claude_cli_isolated"])
        env = {"CCG_CLAUDE_ISOLATION_GUARD": "on"}
        self.assertEqual(self.config(env=env)["guards"]["claude_isolation"], "on")
        self.assertTrue(self.data(*args, env=env)["claude_cli_isolated"])
        patterns = self.home / "extra"
        patterns.write_text("# example\n\ninternal-[0-9]+\n", encoding="utf-8")
        extra = {"CCG_ISOLATION_PATTERNS_FILE": str(patterns)}
        self.assertFalse(self.data("route", "--goal", "internal-42", env=extra)["claude_cli_isolated"])
        env.update(extra)
        route = self.data("route", "--goal", "internal-42", env=env)
        self.assertIn("internal-42", route["cn_policy_triggers"])
        self.assertTrue(self.data(*args, env=env)["claude_cli_isolated"])
        self.assertTrue(self.data("route", "--isolate-claude")["claude_cli_isolated"])

    def test_isolation_allows_local_rsync_but_blocks_remote_targets(self):
        spec = importlib.util.spec_from_file_location("ccg_runner", RUNNER)
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        detect = runner._detect_cn_restricted_context
        for local_cmd in (
            'rsync -a --exclude=.ccg --exclude=__pycache__ "$STAGE/" "$SRC/"',
            "rsync -avz ./dist/ /tmp/backup/",
            "rsync ./pkg@1.0.0/ ./dest/",
            "rsync ./logs/2026-12-23T10:11:12.log ./backup/",
            "rsync 2026-12-23T10:11:12.log ./backup/",
            "rsync -a ./a/ ./b/ && echo done: ok",
            "rsync ./src/ ./dst/ # note: local backup",
            "rsync ./src/ ./dst/ #note: local backup",
            "rsync ./src/ ./dst/. Expected: copied files.",
            "rsync ./src ./dst. Exit code: 0",
            "rsync ./src ./dst. Expected output: ok",
            'rsync ./src/ "./ssh.exe backup"',
            'rsync "src/ssh.exe backup" ./dst/',
            "rsync './ssh.exe old & new' ./backup/",
            "grep -w 'ssh' README.md",
            "Check `ssh` version",
            "rsync ./src/ ./dst/ (note: local backup)",
            "sudo cp -r /etc/ssh backup_dir",
            'rsync -a "${STAGE:-/tmp}/" ./dst/',
            "rsync -a >out.log ./src/ ./dst/",
            "rsync -a \\",
            'scp "C:\\src\\file" "D:\\dest"',
            'scp "C:/source/" "D:/destination/"',
            r"scp .\file C:\tmp\file",
            "scp ./local-a.txt ./local-b.txt",
            "rsync -a ssh backup_dir",
            "cp -r /etc/ssh backup_dir",
            "git clone --ssh ./a ./b",
            "ssh -V",
            "rsync -a " + ("a" * 20000) + " ./dst/",
            "rsync a b " * 400,
            "rsync -a " + ("$REGION-" * 30) + " ./dst/",
            "ssh " + ("$REGION-" * 30) + "@@@",
        ):
            with self.subTest(local_cmd=local_cmd[:60]):
                triggers = detect(local_cmd)
                self.assertFalse(bool(triggers))
                self.assertEqual(triggers, [])
        for remote_cmd in (
            "ssh deploy@example.com",
            "See issue #123: ssh deploy@prod",
            "Run ssh deploy@prod: check logs",
            "ssh deploy@prod（仅查看）",
            "ssh deploy@$HOST",
            "ssh $HOST",
            "ssh -T </dev/null deploy@prod",
            "ssh -T < /dev/null deploy@prod",
            "ssh -T 2>/dev/null deploy@prod",
            "ssh -T 2>&1 deploy@prod",
            "ssh -T &>/dev/null deploy@prod",
            'ssh -T <<<"" deploy@prod',
            "> ssh deploy@prod",
            "+ssh deploy@prod uptime",
            "**ssh deploy@prod**",
            "Can I run ssh deploy@prod?",
            "ssh deploy@prod!",
            "## 部署：ssh deploy@prod",
            '请执行 "ssh deploy@prod"',
            "请执行“ssh admin@prod”",
            "请执行‘ssh admin@prod’",
            "rsync ./src ./dst # 之后执行 ssh admin@prod",
            "ssh deploy@web-$(hostname -s).internal",
            "ssh deploy@$(cat host)",
            "ssh deploy@prod-$(hostname -s)",
            "ssh -i key.pem deploy@${DEPLOY_HOST:?missing}",
            "@ssh deploy@prod uptime",
            "@rsync -a dist/ deploy@prod:/srv/",
            "ssh alice@example.com@prod",
            "Use scp or ssh deploy@prod",
            "rsync src/ deploy@${DEPLOY_HOST:?missing}:/srv/",
            r"C:\Windows\System32\OpenSSH\ssh.exe deploy@prod",
            "请用 ssh deploy@prod。",
            "请用 ssh deploy@prod执行检查",
            "请用ssh deploy@prod执行检查",
            "使用 ssh deploy@prod,请查看日志",
            '```bash\necho "$(ssh prod uptime)"\n```',
            '`echo "$(ssh prod uptime)"`',
            "ssh deploy@${HOST:?set HOST}",
            "ssh deploy@${HOSTS[0]}",
            "scp build.zip ${{ secrets.USER }}@prod:/srv",
            "sudo /opt/tools/ssh deploy@prod",
            "sudo ./ssh deploy@prod",
            "sudo -n ssh deploy@prod",
            "env -i ssh prod",
            "sshpass -e ssh user@host",
            "ssh -i <key> deploy@prod",
            "ssh -T <script.sh>output.log deploy@prod",
            "bash -c './build.sh && ssh deploy@prod uptime'",
            "scp -r 报表，终版.pdf deploy@prod:/srv/",
            "scp -r 报表、终版.pdf deploy@prod:/srv/",
            "ssh -i ~/.ssh/密钥：部署用 admin@prod",
            "ssh -o'StrictHostKeyChecking=no' deploy@prod",
            "scp -i'key.pem' file prod:/tmp",
            'ssh -i key "John Smith@prod"',
            'status="$(ssh -o "BatchMode=yes" deploy@prod uptime)"',
            "ssh deploy@_prod",
            "scp file deploy@_prod:/tmp/",
            r"ssh DOMAIN\\alice@prod",
            "scp -r app data ssh ./keys prod:/tmp/",
            "rsync -av build—release/ prod:/srv/",
            "ssh\u00a0deploy@prod",
            "ssh\u3000deploy@prod",
            'rsync ./src ./dst. Then run "ssh deploy@prod"',
            '{"task":"Deploy: ssh user@prod"}',
            '{"command":"ssh deploy@prod\\nuptime"}',
            'ssh -i key "$@" deploy@prod',
            "$ /opt/tools/ssh deploy@prod",
            "$ ./ssh deploy@prod",
            "执行命令:ssh deploy@prod",
            "1、ssh deploy@prod",
            "部署命令1：ssh deploy@prod",
            "ssh deploy@web-${REGION,,}.internal",
            "rsync -a ./dist/ deploy@web-${REGION,,}.internal:/app",
            'ssh -p 2222 "deploy@web-`hostname -s`"',
            "ssh -i key <user>@prod.example.org",
            "scp file <user>@prod.example.org:/data",
            "[ssh deploy@prod]",
            "Don't run 'ssh user@prod'",
            "scp -r build（2026）/ user@prod:/srv/",
            "ssh -i ~/.ssh/key（部署用） user@host",
            r"ssh -i deploy.pem 'DOMAIN\alice@prod'",
            "scp -r src/. assets/. PROD:",
            "rsync -av src/ assets/. backup: --delete",
            "ssh deploy@`hostname -s`.internal",
            "rsync -a src/ . prod:/backup/",
            "scp -r foo dir/. prod:/tmp/",
            "sftp -X buffer=32768 deploy@prod",
            "rsync -a dist/ deploy@${HOST:?set HOST}:/srv",
            "ssh -i 2>/dev/null ~/.ssh/id_rsa deploy@prod",
            'ssh -p 22 "$(whoami)@prod"',
            'scp app.tar.gz "$(whoami)@prod:/tmp/"',
            "scp file prod:app@[1].tar",
            "rsync -a ./dist/ deploy@prod-$(cat /etc/region):/srv/",
            "部署命令：ssh admin@prod uptime",
            "$(ssh prod uptime)",
            "ssh prod>deploy.log",
            "ssh -J deploy@bastion \"$TARGET\"",
            "ssh -o ProxyJump=deploy@bastion \"$TARGET\"",
            "ssh -o 'ProxyJump deploy@bastion' \"$TARGET\"",
            "ssh -o HostName=prod.example.org \"$TARGET\"",
            "ssh -o 'HostName prod.example.org' \"$TARGET\"",
            "/usr/bin/ssh deploy@prod",
            "ssh 2001:db8::1",
            "ssh -i ~/.ssh/deploy deploy@prod",
            "ssh -p 2222 deploy@prod",
            "sftp -i /tmp/key prod",
            "sftp deploy@prod:/srv/uploads/",
            "/usr/bin/scp build.zip prod:/srv/",
            "scp config prod:/etc/ssh",
            "scp -r ssh deploy@prod:/tmp/",
            "scp -r backup/ssh deploy@prod:/tmp",
            "scp build-$(date +%F).zip deploy@prod:/tmp",
            "scp build.zip deploy@prod://srv/releases/",
            "scp build.zip deploy@${HOST}:/srv/",
            'scp -r 2>/dev/null build.zip prod:/srv/',
            "scp build.zip prod:",
            "scp build.zip h:/var",
            "scp build.zip scp://prod/path",
            "scp build.zip 'prod:/srv/file[1].zip'",
            'scp build.zip "$DEPLOY_USER@prod:/tmp/"',
            "scp deploy@example.com:file.txt .",
            "scp file user@[2001:db8::1]:/tmp/",
            "scp file 'admin@[fe80::1%eth0]:/tmp/'",
            "scp backup.zip user@prod-$(date +%F):/tmp",
            "scp -r build/ prod-01:/opt/app/",
            "rsync -a dist/ backup:",
            "rsync -a ssh deploy@prod:/tmp/",
            "rsync -a dist/ deploy@prod-${REGION}.example.org:/var/",
            'rsync -a dist/ "${HOST}:/srv/"',
            "rsync -a --exclude-from=<(git ls-files -i -o --exclude-standard) ./dist/ deploy@prod:/srv/",
            "rsync -a $(pwd)/build/ prod:/var/",
            "rsync -a dist/ deploy@prod:/etc/ssh",
            "rsync -av 'prod:/logs/[0-9]*' ./",
            'rsync -a "./a & b" prod:/var/',
            "rsync -a \\\n  ./dist/ prod:/var/",
            "先用 rsync ./a ./b，再用 ssh prod",
            "rsync ./a ./b ssh prod",
            "rsync -avz ./dist/ deploy@example.com:/var/www/",
            "rsync -avz ./dist/ prod-01:/var/www/",
            "rsync -a -e ssh ./a/ ./b/",
            'rsync -a -e "ssh" ./a/ ./b/',
            'rsync -avz -e "ssh -p 2222" ./a/ ./b/',
            'rsync -avze"ssh -p 2222" ./src/ ./dst/',
            "rsync -avzessh ./src/ ./dst/",
            "rsync -a --rsh=ssh ./a/ ./b/",
            "rsync -a --rsh ssh ./a/ ./b/",
            "rsync -avz rsync://mirror.example.org/pub/ ./pub/",
        ):
            with self.subTest(remote_cmd=remote_cmd):
                triggers = detect(remote_cmd)
                self.assertTrue(bool(triggers))
                self.assertTrue(triggers)
        # Remote URL / userinfo credentials must be stripped from triggers
        cred = "tok" + "12345"
        for cred_cmd, expected_trigger in (
            (f"rsync -av rsync://user:{cred}@mirror/internal/ /dst", "rsync rsync://mirror"),
            (f"rsync -av rsync://mirror?token={cred} ./dst/", "rsync rsync://mirror"),
            (f"rsync -av rsync://mirror#frag{cred} ./dst/", "rsync rsync://mirror"),
            (f"scp file 'prod:/tmp/archive?token={cred}'", "scp prod"),
            (f'scp file "prod:/srv/archive?token=@[{cred}]"', "scp prod"),
            (f"scp file 'prod:logs@{cred}:00.txt'", "scp prod"),
            (f'scp "prod:/tmp/ssh *{cred}*" .', "scp prod"),
            (f'scp "prod:/tmp/$(date)/ssh.exe {cred}" ./', "scp prod"),
            (f"scp 'prod:/tmp/ssh.exe {cred} & backup' .", "scp prod"),
            (f'scp prod:"ssh {cred}.txt" .', "scp prod"),
            (f"sshpass -p 'ssh {cred}' ssh deploy@prod", "ssh deploy@prod"),
            (f"sshpass -v -p 'ssh! {cred}' ssh deploy@prod", "ssh deploy@prod"),
            (f"/usr/bin/sshpass -v -p 'ssh! {cred}' ssh deploy@prod", "ssh deploy@prod"),
            (f"sshpass -vp 'ssh! {cred}' ssh deploy@prod", "ssh deploy@prod"),
            (f"SSHPASS='ssh! {cred}' sshpass -e ssh deploy@prod", "ssh deploy@prod"),
            (f'ssh -J "$(lookup --params team,{cred},region)" prod', "ssh -J $(...)"),
            ("scp file db:2026:12:23", "scp db"),
            ("rsync db::deadbeef/ ./backup", "rsync db"),
            ("scp build.zip ${{ secrets.USER }}@prod:/srv", "scp ${{...}}@prod"),
            (f"scp file 'deploy@prod:/tmp/archive?token={cred}'", "scp deploy@prod"),
            (f"scp file 'admin@[fe80::1%eth0]:/tmp/?token={cred}'", "scp admin@[fe80::1%eth0]"),
            (f"ssh deploy@web-$(lookup --token {cred}).internal", "ssh deploy@web-$(...).internal"),
            (f"ssh deploy@web-`lookup --token {cred}`.internal", "ssh deploy@web-$(...).internal"),
            (f'rsync -av "rsync://deploy@web-`lookup --token {cred}`.internal/module" ./', "rsync rsync://web-$(...).internal"),
            (f'ssh "deploy@web-`lookup --token {cred}`.internal"', "ssh deploy@web-$(...).internal"),
            (f"ssh -i key.pem deploy@${{DEPLOY_HOST:?{cred}}}", "ssh deploy@${DEPLOY_HOST}"),
            (f"sftp alice@prod:report@{cred}.pdf", "sftp alice@prod"),
            ("ssh -B eth0 deploy@prod", "ssh deploy@prod"),
            (f"ssh ssh://deploy:{cred}@prod:2222?k={cred}", "ssh ssh://prod"),
            (f"ssh deploy:{cred}@prod uptime", "ssh prod"),
        ):
            with self.subTest(cred_cmd=cred_cmd):
                triggers = detect(cred_cmd)
                self.assertTrue(bool(triggers))
                self.assertIn(expected_trigger, triggers)
                self.assertNotIn(cred, str(triggers))
        for command, trigger in (
            ("rsync ./src ./dst", None),
            (r"scp .\file C:\tmp\file", None),
            ("ssh deploy@prod", "ssh deploy@prod"),
            ("scp file prod:/tmp/", "scp prod"),
            (f"rsync rsync://user:{cred}@mirror/internal/ ./dst", "rsync rsync://mirror"),
        ):
            with self.subTest(cli=command):
                route = self.data("route", "--goal", command, "--claude-policy", "on")
                self.assertEqual(route["claude_cli_isolated"], trigger is not None)
                self.assertEqual(route["cn_policy_triggers"], [trigger] if trigger else [])
                self.assertNotIn(cred, str(route["cn_policy_triggers"]))
        # Isolated Antigravity route skips ALL Claude engines (goes to carbon, never swarm-opus)
        swarm = json.dumps({"quotas": {"claude-opus-5-5-high": {"quota_remaining": "100%"}}})
        isolated = self.data("route", "--harness", "antigravity", "--isolate-claude", "--swarm-models-json", swarm)
        self.assertTrue(isolated["claude_cli_isolated"])
        self.assertEqual(isolated["architect_lead"]["engine"], "carbon")

    def test_isolation_triggers_mask_emails_in_route_and_state(self):
        patterns = self.home / "extra"
        patterns.write_text(r"react@[\d.]+", encoding="utf-8")
        env = {"CCG_CLAUDE_ISOLATION_GUARD": "on", "CCG_ISOLATION_PATTERNS_FILE": str(patterns)}
        goal = "upgrade react@19.0.0 via ssh user@example.com"
        self.data("init", "--goal", goal, env=env)
        route = self.data("route", env=env)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["goal"], goal)
        for record in (route, state, state["active_routing"]):
            self.assertIn("ssh u***@example.com", record["cn_policy_triggers"])
            self.assertIn("react@19.0.0", record["cn_policy_triggers"])
            self.assertNotIn("user@example.com", str(record["cn_policy_triggers"]))
        self.assertNotIn("user@example.com", str(route))

    def test_existing_isolation_lock_and_exit_44(self):
        self.data("init", "--goal", "private", "--isolate-claude")
        self.assertTrue(self.data("route")["claude_cli_isolated"])
        blocked = self.data("claude-exec", "--task-id", "private", "--prompt", "test", code=44)
        self.assertTrue(blocked["claude_isolation_blocked"])
        self.assertTrue(Path(blocked["handoff_prompt_file"]).is_file())

    def test_sanitized_consult_scans_only_when_enabled(self):
        args = ("claude-exec", "--task-id", "consult", "--prompt", "ssh user@example.com",
                "--sanitized-consult", "--sandbox", "read-only")
        self.assertEqual(self.data(*args)["exit_code"], 0)
        self.assertEqual(self.data(*args, env={"CCG_CLAUDE_ISOLATION_GUARD": "on"}, code=44)["exit_code"], 44)

    def test_claude_guard_checks_injected_decisions_before_execution(self):
        self.data("decide", "--answer-json", '{"deploy":"10.1.2.3"}')
        env = {"CCG_CLAUDE_ISOLATION_GUARD": "on"}
        for flags in ((), ("--sanitized-consult", "--sandbox", "read-only")):
            with self.subTest(flags=flags):
                blocked = self.data("claude-exec", "--task-id", "guard", "--prompt", "safe",
                                    *flags, env=env, code=44)
                self.assertIn("ip:10.1.2.3", blocked["triggers"])
                self.assertFalse((self.home / "claude.stdin").exists())

    def test_cooldowns_can_be_overridden_independently(self):
        self.account()
        self.data("init", "--goal", "cooldowns")
        for name in ("claude", "codex"):
            self.data(name + "-exec", "--task-id", name, "--prompt", "test", "--simulate-quota-error", code=42)
        route = self.data("route", env={"CCG_CLAUDE_COOLDOWN_SECONDS": "invalid"})
        self.assertEqual(route["architect_lead"]["engine"], "swarm-opus")
        self.assertEqual(route["backend_and_review"]["engine"], "swarm-neon")
        route = self.data("route", env={"CCG_CLAUDE_COOLDOWN_SECONDS": "0"})
        self.assertEqual(route["architect_lead"]["engine"], "claude-cli")
        self.assertEqual(route["backend_and_review"]["engine"], "swarm-neon")
        route = self.data("route", env={"CCG_CODEX_COOLDOWN_SECONDS": "0"})
        self.assertEqual(route["backend_and_review"]["engine"], "codex-cli")
