import json
import os
from pathlib import Path
import shutil

if __package__:
    from ._helpers import POSIX_STUBS, RUNNER, RunnerCase
else:
    from _helpers import POSIX_STUBS, RUNNER, RunnerCase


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

    def test_external_gemini_environment_overrides_saved_choice(self):
        self.data("init", "--goal", "local")
        self.assertEqual(self.config()["guards"]["allow_external_gemini"], "auto")
        for saved, override, values in (
            ("off", "all", ("1", "true", "on", "yes", "all")),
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
        self.assertEqual(self.cli("--version", runner=runner), "1.4.0")
        manifest = self.home / "plugin.json"
        manifest.write_text('{"version":"9.8.7"}', encoding="utf-8")
        self.assertEqual(self.cli("--version", runner=runner), "9.8.7")
        manifest.write_text("invalid", encoding="utf-8")
        self.assertEqual(self.config(runner=runner)["version"], "1.4.0")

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

    @POSIX_STUBS
    def test_proxy_forwarding_and_explicit_disable(self):
        self.account()
        args = ("codex-exec", "--task-id", "proxy", "--prompt", "test")
        proxy = "http://proxy.example.com:8080"
        self.data(*args, env={"CCG_PROXY": proxy})
        self.assertEqual(self.child_args("codex")[1], proxy)
        for env in ({"HTTPS_PROXY": proxy}, {"CCG_PROXY": "off", "HTTPS_PROXY": proxy}):
            self.data(*args, env=env)
            self.assertEqual(self.child_args("codex")[1], "")

    @POSIX_STUBS
    def test_explicit_binaries_win_over_path_and_higher_versions(self):
        overrides = {}
        for key, name in (("CLAUDE", "claude"), ("CODEX", "codex"), ("GEMINI_API", "gemini-api")):
            path = self.home / ("custom-" + name)
            path.write_text("#!/bin/sh\necho '0.0.1'\n", encoding="utf-8")
            path.chmod(0o755)
            overrides["CCG_" + key + "_BIN"] = str(path)
        self.assertEqual(self.config(env=overrides)["binaries"], {
            k.lower(): overrides["CCG_" + k + "_BIN"] for k in ("CLAUDE", "CODEX", "GEMINI_API")
        })
        missing = {k: str(self.home / "not-installed") for k in overrides}
        self.assertTrue(all(v is None for v in self.config(env=missing)["binaries"].values()))

    @POSIX_STUBS
    def test_bare_binary_overrides_only_search_path(self):
        local = self.project / "only-in-project"
        local.write_text('#!/bin/sh\necho invoked > "$HOME/probed"\necho 9.0.0\n', encoding="utf-8")
        local.chmod(0o755)
        env = {key: local.name for key in self.env if key.endswith("_BIN")}
        self.assertTrue(all(path is None for path in self.config(env=env)["binaries"].values()))
        self.assertFalse((self.home / "probed").exists())
        env = {key: "./" + local.name for key in env}
        self.assertEqual(set(self.config(env=env)["binaries"].values()), {str(local)})
        local.chmod(0o644)
        self.assertTrue(all(path is None for path in self.config(env=env)["binaries"].values()))
        env = {key: Path(self.env[key]).name for key in env}
        self.assertEqual(set(self.config(env=env)["binaries"].values()), {self.env[key] for key in env})

    @POSIX_STUBS
    def test_discovery_from_home_filters_target_project_but_keeps_local_bin(self):
        local_bin = self.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        nested = self.project / "bin"
        nested.mkdir()
        alias = self.home / "alias"
        alias.mkdir()
        target = self.home / "target"
        target.symlink_to(self.project, target_is_directory=True)
        for name in ("claude", "codex", "gemini-api"):
            shutil.copy2(self.home / "bin" / name, local_bin / name)
            for folder in (self.home, self.project, nested):
                candidate = folder / name
                candidate.write_text('#!/bin/sh\necho invoked > "$HOME/probed"\necho 9.9.9\n', encoding="utf-8")
                candidate.chmod(0o755)
            (alias / name).symlink_to(nested / name)
        env = {"CCG_CLAUDE_BIN": "", "CCG_CODEX_BIN": "codex", "CCG_GEMINI_API_BIN": "",
               "PATH": os.pathsep.join(["", ".", str(self.home), str(target), str(nested),
                                        str(alias), str(local_bin), os.defpath])}
        report = self.data("doctor", "--workdir", target, cwd=self.home, env=env)
        self.assertEqual(report["claude_cli"]["bin"], str(local_bin / "claude"))
        self.assertEqual(report["codex_bin"], str(local_bin / "codex"))
        self.assertEqual(report["gemini_api_cli"]["bin"], str(local_bin / "gemini-api"))
        self.assertFalse((self.home / "probed").exists())
        env["PATH"] = os.pathsep.join([str(self.home), str(local_bin), os.defpath])
        binaries = self.config(cwd=self.home, env=env)["binaries"]
        self.assertEqual({Path(binary).parent for binary in binaries.values()}, {local_bin})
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
            if os.name == "nt":
                (safe / filename).write_text("@echo 1.2.3\n", encoding="utf-8")
                script = '@echo invoked > "%USERPROFILE%\\probed"\n@echo 9.9.9\n'
            else:
                (indirect / filename).symlink_to(self.project / filename)
                script = '#!/bin/sh\necho invoked > "$HOME/probed"\necho 9.9.9\n'
            for directory in (self.project, nested):
                candidate = directory / filename
                candidate.write_text(script, encoding="utf-8")
                candidate.chmod(0o755)
        binaries = self.config(env=env)["binaries"]
        self.assertFalse((self.home / "probed").exists())
        for name, binary in binaries.items():
            self.assertEqual(Path(binary).parent, safe, name)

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

    @POSIX_STUBS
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

    @POSIX_STUBS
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

    @POSIX_STUBS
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

    @POSIX_STUBS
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

    @POSIX_STUBS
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
        self.assertIn("codex_personal_account_guard", denied["reason"])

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
                    self.assertEqual(result["reason"], "codex_not_logged_in")
                    self.assertEqual(result["fallback_engine"], "host")
                    self.assertFalse(result["quota_exhausted"])
        self.assertFalse((self.home / "codex.args").exists())
        self.assertFalse((self.home / "codex.version").exists())
        self.assertFalse(self.data("status")["codex_quota"]["exhausted"])

    @POSIX_STUBS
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

    @POSIX_STUBS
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

    @POSIX_STUBS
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
            self.assertIn("codex_policy_file_error", bundle["reason"])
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

    @POSIX_STUBS
    def test_sanitized_consult_scans_only_when_enabled(self):
        args = ("claude-exec", "--task-id", "consult", "--prompt", "ssh user@example.com",
                "--sanitized-consult", "--sandbox", "read-only")
        self.assertEqual(self.data(*args)["exit_code"], 0)
        self.assertEqual(self.data(*args, env={"CCG_CLAUDE_ISOLATION_GUARD": "on"}, code=44)["exit_code"], 44)

    @POSIX_STUBS
    def test_claude_guard_checks_injected_decisions_before_execution(self):
        self.data("decide", "--answer-json", '{"deploy":"10.1.2.3"}')
        env = {"CCG_CLAUDE_ISOLATION_GUARD": "on"}
        for flags in ((), ("--sanitized-consult", "--sandbox", "read-only")):
            with self.subTest(flags=flags):
                blocked = self.data("claude-exec", "--task-id", "guard", "--prompt", "safe",
                                    *flags, env=env, code=44)
                self.assertIn("ip:10.1.2.3", blocked["triggers"])
                self.assertFalse((self.home / "claude.stdin").exists())

    @POSIX_STUBS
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
