"""Offline, disposable workspaces only. Exercise the real runner and its on-disk protocol."""

import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat

if __package__:
    from ._helpers import RUNNER, RunnerCase
else:
    from _helpers import RUNNER, RunnerCase


class RedactionTests(RunnerCase):
    def setUp(self):
        super().setUp()
        self.ccg = self.state.parent
        self.ccg.mkdir()
        self.folder = self.home / "vault"
        self.env.update(CCG_CLAUDE_ISOLATION_GUARD="redact", CCG_REDACTION_STATE_DIR=str(self.folder))
        self.stdin = self.home / "claude.stdin"
        self.args = ("claude-exec", "--task-id", "job")
        self.ro = (*self.args, "--sandbox", "read-only")

    def prepare(self, *args):
        return self.data("english", "prepare", "--workdir", self.project, "--json", *args)["entries"]

    def commit(self, entries, code=0):
        return self.data("english", "commit", "--input-json", json.dumps({"entries": entries}), code=code)

    def file(self, name, content):
        path = self.ccg / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content, encoding="utf-8")
        return path

    def assert_blocked(self, *args, action="UPDATE_ENGLISH_BRIEF_AND_RETRY"):
        result = self.data(*args, code=45)
        self.assertEqual(result["exit_code"], 45)
        self.assertEqual(result["action"], action)
        self.assertNotIn("fallback_prompt_file", result)
        self.assertFalse(any(self.ccg.rglob("*fallback*")))
        self.assertFalse(self.stdin.exists())
        self.assertFalse((self.home / "claude.version").exists())
        return result

    def test_policy_aliases_conflicts_and_old_lock(self):
        goal = "国内ip ssh 10.2.3.4"
        for value in ("off", "0", "false", "no", "on", "1", "true", "yes", "redact"):
            env = {"CCG_CLAUDE_ISOLATION_GUARD": value}
            config = self.config(env=env)
            expected = "on" if value in ("on", "1", "true", "yes") else "redact" if value == "redact" else "off"
            self.assertEqual(config["guards"]["claude_isolation"], expected)
            self.assertEqual(config["claude_isolation_guard"], expected)
            self.assertEqual(Path(config["redaction_state_dir"]), self.folder)
            self.assertEqual(self.data("route", "--goal", goal, env=env)["claude_cli_isolated"], expected == "on")
        for args in (("init", "--goal", goal), ("route",), (*self.args, "--prompt", "test")):
            for value in ("redact", "off"):
                result = self.data(*args, "--isolate-claude", "--claude-policy", value, code=44)
                self.assertEqual(result["action"], "CORRECT_ARGUMENTS_AND_RETRY")
        self.assertFalse(self.state.exists())
        self.data("init", "--goal", goal, "--claude-policy", "isolate")
        self.assertTrue(self.data("route")["claude_cli_isolated"])
        self.data(*self.args, "--prompt", "中文", code=44)
        self.assertFalse(self.data("route", "--claude-policy", "redact")["claude_cli_isolated"])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertFalse(state["claude_cli_isolated"])
        self.assertEqual(state["cn_policy_triggers"], [])
        self.data(*self.args, "--prompt", "中文", "--isolate-claude", code=44)
        self.assertFalse(self.stdin.exists())

    def test_off_does_not_need_english_on_still_blocks(self):
        self.file("decisions.md", "原文 10.2.3.4")
        self.env.pop("CCG_CLAUDE_ISOLATION_GUARD")
        self.env.pop("CCG_REDACTION_STATE_DIR")
        result = self.data(*self.args, "--prompt", "中文")
        self.assertNotIn("redaction", result)
        self.assertIn("原文 10.2.3.4", self.stdin.read_text(encoding="utf-8"))
        self.assertFalse(self.folder.exists())
        self.data(*self.args, "--prompt", "safe", "--claude-policy", "on", code=44)

    def test_readonly_prompt_env_local_response_and_report(self):
        self.stub(
            "claude",
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "home = Path.home()\n"
            "with (home / 'env').open('a', encoding='utf-8') as output:\n"
            "    print(dict(os.environ), sys.argv, file=output)\n"
            "if '--version' in sys.argv:\n"
            "    print('1.0.0')\n"
            "else:\n"
            "    data = sys.stdin.read()\n"
            "    (home / 'claude.stdin').write_text(data, encoding='utf-8')\n"
            "    print(json.dumps(dict(type='result', session_id='session', result=data.split('\\n---')[0])))\n",
        )
        key = "sk-" + "a" * 32
        values = ["8.8.4.4", "10.12.3.10", "10.12.3.101", "2001:4860::42", "fd12::10",
                  "fe80::999", "server.example.org", key]
        self.env["COPIED_PROMPT"] = " ".join(values)
        prompt = ("ssh server.example.org\napi.server.example.org 8.8.4.4:80 10.12.3.10 10.12.3.101 "
                  "[2001:4860::42]:80 fd12::10 [fe80::999%eth0] 10.3.0.0/16 token=" + key)
        result = self.data(*self.ro, "--prompt", prompt)
        sent = self.stdin.read_text(encoding="utf-8")
        for value in values:
            self.assertNotIn(value, sent + (self.home / "env").read_text(encoding="utf-8"))
        self.assertIn("Workspace files on disk are NOT redacted and keep original values, which may differ "
                      "from the synthetic stand-ins in this prompt.", sent)
        for value in ("198.51.100.101:80", "10.254.0.10 10.254.0.101", "[2001:db8:cc00::1]:80",
                      "fdcc:cc00::1", "[fe80::cc00:1%eth0]", "api.ccgv-h001.example.net", "CCGV_NET_001"):
            self.assertIn(value, sent)
        report = result["redaction"]
        self.assertEqual((report["scope"], report["workspace_files"]), ("prompt", "unprotected"))
        self.assertEqual(report["replacements"], 10)
        self.assertEqual(report["counts"], {"HOST": 2, "IP": 6, "NET": 1, "SECRET": 1})
        self.assertEqual(report["unresolved"], [])
        self.assertTrue(report["standin_ranges"])
        restored = prompt.replace(key, "CCGV_SECRET_001")
        self.assertEqual(result["agent_message"], restored)
        task = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn(restored, task)
        self.assertNotIn(key, task)
        vault, = self.folder.glob("*.json")
        self.assertNotIn(key, vault.read_text(encoding="utf-8"))
        self.assertNotIn(self.project, vault.parents)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(vault.stat().st_mode), 0o600)

    def test_write_guard_before_probe_or_fallback(self):
        for args in ((), ("--sandbox", "workspace-write"), ("--permission-mode", "plan")):
            result = self.assert_blocked(*self.args, "--prompt", "review 10.1.2.3", "--simulate-quota-error",
                                         *args, action="USE_READ_ONLY_OR_DISABLE_REDACTION")
            self.assertEqual(result["redaction"]["replacements"], 1)
        self.file("decisions.md", "Use 10.1.2.3")
        entries = self.prepare()
        self.commit([dict(e, english_text=e["redacted_text"]) for e in entries])
        self.assert_blocked(*self.args, "--prompt", "review", action="USE_READ_ONLY_OR_DISABLE_REDACTION")

    def test_no_replacements_allowed_to_write(self):
        prompt = ("Check 127.0.0.1 ::1 0.0.0.0 :: 255.255.255.0 169.254.169.254 192.0.2.3 2001:db8::1 "
                  "10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 10.254.0.0/16 "
                  "2001:db8:cc00::/112 fdcc:cc00::/112 fe80::cc00:0/112")
        result = self.data(*self.args, "--sandbox", "workspace-write", "--prompt", prompt)
        self.assertEqual(result["redaction"]["replacements"], 0)
        self.assertIn(prompt, self.stdin.read_text(encoding="utf-8"))

    def test_bad_vault_or_prompt_stops_before_probe(self):
        vault = self.home / "state.json"
        self.env["CCG_VAULT_FILE"] = str(vault)
        self.assert_blocked(*self.ro, "--prompt", "中文")
        for bad in ("{", "{}", "null", '{"version":1,"entries":[null],"generation":1,"sessions":{}}'):
            vault.write_text(bad, encoding="utf-8")
            self.assert_blocked(*self.ro, "--prompt", "review", action="REVIEW_REDACTION_STATE")
        vault.unlink()
        if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
            locked = self.project / "unreadable.txt"
            locked.write_text("secret", encoding="utf-8")
            locked.chmod(0)
            self.addCleanup(lambda: locked.chmod(0o644) if locked.exists() else None)
            self.assert_blocked(*self.ro, "--prompt", "review", action="REVIEW_REDACTION_STATE")

    def test_english_checks_are_atomic_and_repeat_on_exec(self):
        goal = self.file("goal.md", "检查 8.8.4.4 8.8.4.4")
        decisions = self.file("decisions.md", "## 一\nssh Example.ORG\napi.Example.ORG")
        self.assert_blocked(*self.ro, "--prompt", "check")
        entries = self.prepare()
        self.assertEqual([e["kind"] for e in entries], ["goal", "decisions"])
        goal_text = "Check 198.51.100.101 198.51.100.101"
        decision_text = "ssh ccgv-h001.example.net\napi.CCGV-H001.EXAMPLE.NET"
        good = [dict(entries[0], english_text=goal_text), dict(entries[1], english_text=decision_text)]
        for bad in (decision_text + " 中文", decision_text + " 8.8.8.8", decision_text + " ssh other.example.net",
                    decision_text + " api.ccgv-h001.example.net", decision_text.splitlines()[0],
                    decision_text.replace("api.", "web."), decision_text + " token=fake-value"):
            result = self.commit([good[0], dict(good[1], english_text=bad)], code=45)
            self.assertEqual(result["action"], "UPDATE_ENGLISH_BRIEF_AND_RETRY")
            self.assertFalse((self.ccg / "goal.en.md").exists())
        self.commit([dict(good[0], source_hash="wrong"), good[1]], code=45)
        self.commit([dict(good[0], english_text=goal_text.split(" ", 1)[1].split()[0]), good[1]], code=45)
        self.commit(good)
        self.assertEqual(self.prepare(), [])
        self.file("decisions.en.md", (self.ccg / "decisions.en.md").read_text(encoding="utf-8") + "中文")
        self.assert_blocked(*self.ro, "--prompt", "review")
        self.assertEqual([e["kind"] for e in self.prepare()], ["decisions"])
        self.commit(good)
        decisions.write_text("## 一\nssh Example.ORG\napi.Example.ORG\n## 二\n追加", encoding="utf-8")
        self.assertEqual(len(self.prepare()), 1)
        self.assert_blocked(*self.ro, "--prompt", "review")
        goal.write_text("新目标", encoding="utf-8")
        self.assertEqual(len(self.prepare()), 2)
        self.commit(good, code=45)

    def test_english_resume_and_codex_originals(self):
        self.file("goal.md", "目标")
        self.file("decisions.md", "决定")
        resume = self.file("decisions/resume_job_prompt.txt", "继续")
        self.file("decisions/resume_other_prompt.txt", "无关")
        entries = self.prepare("--task-id", "job")
        self.assertEqual(len(entries), 3)
        for entry in entries:
            entry["english_text"] = "Translated " + entry["kind"] + " " + chr(96) + "标签" + chr(96)
        incoming = self.home / "input.json"
        incoming.write_text(json.dumps(entries), encoding="utf-8")
        result = self.data("english", "commit", "--input-file", incoming)
        self.assertIn("标签", result["quoted_cjk_literals"])
        self.assertEqual(self.prepare("--task-id", "job"), [])
        self.assertTrue(resume.with_suffix(".en.txt").is_file())
        result = self.data(*self.ro, "--resume-session", "session", "--prompt-file", resume)
        sent = self.stdin.read_text(encoding="utf-8")
        for value in ("Translated goal", "Translated decisions", "Translated resume"):
            self.assertIn(value, sent)
        for value in ("继续", "目标", "决定", "ccg-en:", "source_hash"):
            self.assertNotIn(value, sent)
        self.assertIn("标签", result["redaction"]["quoted_cjk_literals"])
        self.account()
        self.data("codex-exec", "--task-id", "local", "--prompt", "test")
        self.assertIn("决定", (self.home / "codex.stdin").read_text(encoding="utf-8"))

    def test_networks_reservations_and_pii(self):
        ref = self.root / "ref"
        ref.mkdir()
        (ref / "sample").write_text("198.51.100.101 10.254.0.8 ccgv-h001.example.net", encoding="utf-8")
        digest = hashlib.sha256(b"test").hexdigest()[:20] + "a13800138000b" + "f" * 31
        self.file("goal.md", "ssh edge.example.org\nmail sample" + "@edge.example.org 电话13800138000 "
                  "证件110101199001011234 " + digest + " CCGV_ORG_001_v2 "
                  "8.8.4.4/32 8\\.8\\.4\\.4 2606:4700::42/128 2001:4860::/32 "
                  "172.18.9.10 172.18.9.101 100.64.8.1 192.168.5.3 10.4.1.5 "
                  "user=sample " + "/home" + "/sample/project")
        entry, = self.prepare("--add-dir", ref)
        text = entry["redacted_text"]
        for value in ("ccgv-h002.example.net", "CCGV_EMAIL_001", "CCGV_PHONE_001", "CCGV_ID_001", digest,
                      "CCGV_ORG_001_v2", "198.51.100.102/32", r"198\.51\.100\.102", "2001:db8:cc00::1/128",
                      "CCGV_NET_001", "10.254.1.10 10.254.1.101 10.254.2.1 10.254.3.3 10.254.4.5",
                      "CCGV_USER_001", "CCGV_HOME_001/project"):
            self.assertIn(value, text)
        self.assertNotIn("sample", text)
        self.assertEqual(entry["expected_standins"]["CCGV_ORG_001"], 1)
        self.assertNotIn("CCGV_PHONE_002", text)

    def test_login_and_email_same_host_and_quoted_code(self):
        self.file("goal.md", "ssh -i key -p 22 deploy@example.org contact@example.org\n"
                  "Check `界面` and\n```text\n文件\n```\nCCGV_ORG_001_v2")
        entry, = self.prepare()
        text = entry["redacted_text"]
        self.assertIn("CCGV_USER_001" + "@ccgv-h001.example.net CCGV_EMAIL_001", text)
        self.assertNotIn("contact", text)
        self.commit([dict(entry, english_text=text.replace("CCGV_ORG_001_v2", "v2"))], code=45)
        translated = self.project / "translated.json"
        translated.write_text(json.dumps([dict(entry, english_text=text)]), encoding="utf-8")
        result = self.data("english", "commit", "--input-file", translated)
        self.assertIn("界面", result["quoted_cjk_literals"])
        self.assertIn("文件", "".join(result["quoted_cjk_literals"]))
        self.assertEqual(self.prepare(), [])
        translated.write_text('"ccgv-h001.example.net"', encoding="utf-8")
        self.assertEqual(len(self.prepare()), 1)

    def test_default_state_path_and_reject_workflow_vault(self):
        self.env.pop("CCG_REDACTION_STATE_DIR")
        base = self.home / "local-state"
        self.env.update(LOCALAPPDATA=str(base), XDG_STATE_HOME=str(base))
        expected = base / "ccg-workflow" / "redaction"
        self.assertEqual(Path(self.config()["redaction_state_dir"]), expected)
        self.file("goal.md", "Review 8.8.4.4")
        self.prepare()
        self.assertEqual(len(list(expected.glob("*.json"))), 1)
        self.env["CCG_VAULT_FILE"] = str(self.ccg / "vault.json")
        unsafe = self.data("english", "prepare", code=45)
        self.assertEqual(unsafe["reason"], "unsafe_vault_path")
        self.assertEqual(unsafe["action"], "REVIEW_REDACTION_STATE")
        self.assertFalse((self.ccg / "vault.json").exists())

    def test_secrets_complete_and_truncated_pem(self):
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        body = ["A" * 64, "B" * 64, "C" * 39 + "="]
        for sep in ("\n", "\\n"):
            for tail in ([], [end]):
                self.file("goal.md", "https://name:example-pass@example.org/ token=fake-value\n"
                          + sep.join([begin, *body, *tail]))
                entry, = self.prepare()
                text = entry["redacted_text"]
                self.assertEqual(len(re.findall("CCGV_SECRET_", text)), 3)
                for value in (*body, "example-pass", "fake-value", "PRIVATE KEY"):
                    self.assertNotIn(value, text)
                self.commit([dict(entry, english_text=text)])

    def test_derived_files_do_not_retire_active_aliases_but_answers_do(self):
        self.data("init", "--goal", "国内ip 8.8.4.4")
        goal, = self.prepare()
        self.commit([dict(goal, english_text="Review the destination at 198.51.100.101.")])
        first = self.data(*self.ro, "--prompt", "Review 8.8.4.4")
        generation = first["redaction"]["generation"]
        for name in ("plan.md", "tasks/test.md", "reviews/latest.md", "sample.en.md"):
            self.file(name, "198.51.100.101")
        args = (*self.ro, "--resume-session", "session", "--prompt", "Review 8.8.4.4")
        self.assertEqual(self.data(*args)["redaction"]["generation"], generation)
        self.file("tasks/job_answers.json", '"198.51.100.101"')
        blocked = self.data(*args, code=45)
        self.assertEqual(blocked["reason"], "vault_generation_changed")
        self.assertNotIn("fallback_prompt_file", blocked)
        goal, = self.prepare()
        self.commit([dict(goal, english_text="Review the destination at 198.51.100.102.")])
        result = self.data(*self.ro, "--prompt", "Review 8.8.4.4")
        self.assertGreater(result["redaction"]["generation"], generation)
        self.assertIn("198.51.100.102", self.stdin.read_text(encoding="utf-8"))

    def test_exhausted_pool(self):
        nets = " ".join(
            f"{prefix}.{suffix}"
            for prefix in ("198.51.100", "203.0.113", "192.0.2")
            for suffix in ("96/27", "128/25")
        )
        self.file("goal.md", f"{nets} 8.8.8.8")
        result = self.data("english", "prepare", code=45)
        self.assertEqual(result["reason"], "standin_pool_exhausted")
        self.assertNotIn("fallback_prompt_file", result)

    def test_env_whitelist_preserves_home_path_and_strips_custom_secrets(self):
        secret = "sk-" + "b" * 24
        self.env.update(
            USER="sampleuser",
            CCG_PROXY="http://proxy.example.org:8080",
            CUSTOM_SECRET="leak-" + secret,
            CUSTOM_HOME_LEAK=str(self.home) + "/private",
        )
        prompt = (
            f"Inspect {self.home}/work as sampleuser via https://proxy.example.org/ "
            f"with token={secret}"
        )
        self.data(*self.ro, "--prompt", prompt)
        sent = self.stdin.read_text(encoding="utf-8")
        for sensitive in (str(self.home), "sampleuser", "proxy.example.org", secret):
            self.assertNotIn(sensitive, sent)
        child_env = {}
        for line in (self.home / "claude.env").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                child_env[k] = v
        self.assertEqual(child_env.get("HOME"), str(self.home))
        self.assertIn(str(self.home / "bin"), child_env.get("PATH", ""))
        self.assertEqual(child_env.get("USER"), "sampleuser")
        self.assertEqual(child_env.get("HTTPS_PROXY"), "http://proxy.example.org:8080")
        self.assertEqual(child_env.get("HTTP_PROXY" if os.name == "nt" else "http_proxy"), "http://proxy.example.org:8080")
        self.assertEqual(child_env.get("CCG_HARNESS"), "claude-code")
        self.assertIn("CCG_CLAUDE_BIN", child_env)
        self.assertIn("CLAUDE_STREAM_IDLE_TIMEOUT_MS", child_env)
        for stripped in ("CCG_VAULT_FILE", "CCG_REDACTION_STATE_DIR", "CUSTOM_SECRET", "CUSTOM_HOME_LEAK"):
            self.assertNotIn(stripped, child_env)

    def test_pem_arbitrary_widths_truncated_and_prose_boundaries(self):
        openssh_begin = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
        rsa_begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
        bare_begin = "-----BEGIN " + "PRIVATE KEY-----"
        bare_end = "-----END " + "PRIVATE KEY-----"
        body70 = ["A" * 70, "B" * 70, "C" * 24 + "=="]
        body76 = ["D" * 76, "E" * 76, "F" * 16]
        cases = [
            "\n".join([openssh_begin, *body70]) + "\nPlease review this config.",
            "\n".join([rsa_begin, *body76]),
            '{"key": "' + "\\n".join([openssh_begin, *body70]) + '"}',
        ]
        for idx, payload in enumerate(cases):
            self.file("goal.md", payload)
            entry, = self.prepare()
            text = entry["redacted_text"]
            self.assertIn("CCGV_SECRET_", text)
            for chunk in (body70 if idx != 1 else body76):
                self.assertNotIn(chunk, text)
            self.assertNotIn("PRIVATE KEY", text)
            if idx == 0:
                self.assertIn("Please review this config.", text)
            self.commit([dict(entry, english_text=text)])
        prose = (
            f"Reject bare {bare_begin} headers.\n"
            f"Keys begin with {bare_begin} and conclude with {bare_end} in normal prose.\n"
            f"{bare_begin}\nshortbody\n{bare_end}"
        )
        self.file("goal.md", prose)
        entry, = self.prepare()
        self.assertEqual(entry["redacted_text"], prose)
        self.assertNotIn("CCGV_SECRET_", entry["redacted_text"])
        self.commit([dict(entry, english_text=prose)])

    def test_secret_priority_over_user_span_and_alias_guard(self):
        key = "sk-" + "a" * 24
        self.file("goal.md", f"Check user=prefix_{key}")
        entry, = self.prepare()
        text = entry["redacted_text"]
        self.assertNotIn(key, text)
        self.assertIn("CCGV_SECRET_", text)
        vault_file, = self.folder.glob("*.json")
        vault_raw = vault_file.read_text(encoding="utf-8")
        self.assertNotIn(key, vault_raw)
        vault_data = json.loads(vault_raw)
        self.assertTrue(vault_data["entries"])
        self.assertTrue(all(e["kind"] == "SECRET" for e in vault_data["entries"]))

        spec = importlib.util.spec_from_file_location("ccg_runner_mod", str(RUNNER))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        vault = mod._Vault({"version": 1, "generation": 1, "entries": [], "sessions": {}})
        redacted = vault.redact(f"user=prefix_{key}")
        self.assertNotIn(key, redacted)
        self.assertNotIn(key, json.dumps(vault.data))
        self.assertNotIn(key, vault.restore(redacted))
        forced = vault._alias("USER", f"prefix_{key}", False)
        self.assertTrue(forced.startswith("CCGV_SECRET_"))
        self.assertNotIn(key, json.dumps(vault.data))
        self.assertNotIn(key, vault.restore(forced))

    def test_credential_false_positive_tightening(self):
        benign = (
            "Check basic configuration and basic workflow.\n"
            "Support Bearer authentication.\n"
            "Set token = None, password: required, secret = placeholder, "
            "pwd = xxxxxxxx, " + "api_" + "key = '<your-key>', token = short7.\n"
            "api_key = os.getenv('KEY'); token = process.env.API_TOKEN; "
            "secret = getenv('S'); pwd = self.secret_key; token = load_token(cfg)\n"
            'check("password=", "hello") and check(\'password=\', \'hello\')'
        )
        self.file("goal.md", benign)
        entry, = self.prepare()
        self.assertEqual(entry["redacted_text"], benign)
        self.assertNotIn("CCGV_SECRET_", entry["redacted_text"])
        self.commit([dict(entry, english_text=benign)])

        self.file("goal.md", "Clone ssh://git" + "@example.org/org/repo.git")
        entry, = self.prepare()
        self.assertNotIn("CCGV_SECRET_", entry["redacted_text"])

        real_secrets = (
            "Authorization: Bearer plainword\n"
            "Authorization: Basic dXNlcjpwYXNz\n"
            "Bearer tok_12345678\n"
            "Basic dXNlcjpwYXNz==\n"
            '{"password": "my-real-secret-val"}\n'
            "Use token=my-real-secret-tok."
        )
        self.file("goal.md", real_secrets)
        entry, = self.prepare()
        text = entry["redacted_text"]
        self.assertEqual(len(re.findall("CCGV_SECRET_", text)), 6)
        for secret in ("plainword", "dXNlcjpwYXNz", "tok_12345678", "my-real-secret-val", "my-real-secret-tok"):
            self.assertNotIn(secret, text)
        self.assertTrue(text.endswith("."))
        self.commit([dict(entry, english_text=text)])

    def test_write_guard_active_standins_and_inline_prompt_no_self_collision(self):
        first = self.data(*self.ro, "--prompt", "Inspect 8.8.4.4 and ssh app.example.org")
        gen = first["redaction"]["generation"]
        second = self.data(*self.ro, "--prompt", "Inspect 198.51.100.101 and api.ccgv-h001.example.net")
        self.assertEqual(second["redaction"]["generation"], gen)
        self.stdin.unlink()
        if (self.home / "claude.version").exists():
            (self.home / "claude.version").unlink()
        prompt_file = self.file("tasks/t2_prompt.en.txt", "Inspect 198.51.100.101 and api.ccgv-h001.example.net")
        blocked = self.assert_blocked(
            *self.args, "--sandbox", "workspace-write", "--prompt-file", prompt_file,
            action="USE_READ_ONLY_OR_DISABLE_REDACTION",
        )
        self.assertEqual(blocked["reason"], "redacted_workspace_write")
        sub_only = self.file("tasks/t3_prompt.en.txt", "Inspect api.ccgv-h001.example.net")
        self.assert_blocked(
            *self.args, "--sandbox", "workspace-write", "--prompt-file", sub_only,
            action="USE_READ_ONLY_OR_DISABLE_REDACTION",
        )

    def test_domain_two_char_tld_allows_abbreviations(self):
        self.file("goal.md", "检查例如、即、美国等说明")
        entry, = self.prepare()
        self.commit([dict(entry, english_text="Check abbreviations, e.g., i.e., and U.S. rules.")])
        self.assertEqual(self.prepare(), [])
        self.commit([dict(entry, english_text="Check unexpected example.io domain.")], code=45)
        self.commit([dict(entry, english_text="Check unexpected example.xn--p1ai domain.")], code=45)

    def test_decisions_section_removal_prunes_without_deadlock(self):
        decisions = self.file("decisions.md", "## 一\n保留条目\n## 二\n待删除条目")
        entries = self.prepare()
        self.assertEqual(len(entries), 2)
        self.commit([
            dict(entries[0], english_text="Keep section one."),
            dict(entries[1], english_text="Remove section two."),
        ])
        decisions.write_text("## 一\n保留条目\n", encoding="utf-8")
        self.assert_blocked(*self.ro, "--prompt", "review")
        prepared = self.data("english", "prepare", "--workdir", self.project, "--json")
        self.assertEqual(prepared["entries"], [])
        self.assertIn(str(self.ccg / "decisions.en.md"), prepared["written"])
        self.assertEqual(prepared.get("pruned"), [entries[1]["id"]])
        content = (self.ccg / "decisions.en.md").read_text(encoding="utf-8")
        self.assertIn(entries[0]["id"], content)
        self.assertNotIn(entries[1]["id"], content)
        result = self.data(*self.ro, "--prompt", "review")
        self.assertEqual(result["exit_code"], 0)

    def test_legacy_decision_translations_migrate_by_source_hash_after_reorder(self):
        decisions = self.file("decisions.md", "## First\n确定起点\n## Second\n确定终点")
        entries = self.prepare()
        legacy = [
            {**entry, "id": f"decisions:{index}", "english_text": text}
            for index, (entry, text) in enumerate(zip(entries, ("Set the start.", "Set the end.")), 1)
        ]
        # Start from an existing positional-ID file, then change the source order.
        self.file("decisions.en.md", "\n".join(
            f"<!-- ccg-en: {json.dumps({'id': item['id'], 'source_hash': item['source_hash']})} -->"
            f"\n{item['english_text']}\n" for item in legacy
        ))
        decisions.write_text("## Second\n确定终点\n## First\n确定起点", encoding="utf-8")
        self.assertEqual(self.prepare(), [])
        migrated = (self.ccg / "decisions.en.md").read_text(encoding="utf-8")
        for item in entries:
            self.assertIn(item["id"], migrated)
        self.assertNotIn("decisions:1", migrated)
        self.assertLess(migrated.index("Set the end."), migrated.index("Set the start."))
        self.commit(legacy)
        self.assertEqual(self.prepare(), [])

    def test_reserve_files_treats_add_dir_ccg_as_unprepared(self):
        ref = self.root / "ref"
        (ref / ".ccg" / "tasks").mkdir(parents=True)
        (ref / ".ccg" / "plan.md").write_text("198.51.100.101", encoding="utf-8")
        (ref / ".ccg" / "tasks" / "t1.md").write_text("ccgv-h001.example.net", encoding="utf-8")
        self.file("goal.md", "ssh edge.example.org and 8.8.4.4")
        entry, = self.prepare("--add-dir", ref)
        self.assertIn("198.51.100.102", entry["redacted_text"])
        self.assertIn("ccgv-h002.example.net", entry["redacted_text"])

    def test_validate_does_not_pollute_vault_domains(self):
        self.file("decisions.md", "## One\nCheck partner.example.org\n## Two\nMention partner.example.org")
        entries = self.prepare()
        self.assertEqual(len(entries), 2)
        self.commit([dict(e, english_text=e["redacted_text"]) for e in entries])
        en_path = self.ccg / "decisions.en.md"
        en_path.write_text(
            en_path.read_text(encoding="utf-8").replace("Check partner.example.org", "ssh partner.example.org", 1),
            encoding="utf-8",
        )
        pending = self.prepare()
        self.assertEqual([e["id"] for e in pending], [entries[0]["id"]])

    def test_redact_fallback_preserves_notes_and_redacts_header(self):
        repo = self.home / "repo"
        (repo / ".ccg").mkdir(parents=True)
        state_file = repo / ".ccg" / "workflow_state.json"
        state_file.write_text(
            json.dumps({
                "claude_quota": {
                    "exhausted": True,
                    "exhausted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "reason": f"rate_limit on 8.8.4.4 at {self.home}",
                }
            }),
            encoding="utf-8",
        )
        result = self.data(
            *self.ro, "--workdir", repo, "--prompt", "Review 8.8.4.4", code=42,
        )
        fb_text = Path(result["fallback_prompt_file"]).read_text(encoding="utf-8")
        self.assertIn("Some identifiers were replaced before this prompt reached you.", fb_text)
        self.assertIn("Workspace files on disk are NOT redacted", fb_text)
        self.assertIn("- **Workdir**: `.`", fb_text)
        self.assertIn("- **Expected Report Path**: `.ccg/tasks/job.md`", fb_text)
        self.assertNotIn(str(self.home), fb_text)
        self.assertNotIn("8.8.4.4", fb_text)
        self.assertIn("CCGV_HOME_", fb_text)
        self.assertIn("198.51.100.101", fb_text)

    def test_ipv4_dot_and_alpha_boundaries(self):
        self.file("goal.md", r"Check OID 10.1.2.3.4, escaped 10\.1\.2\.3\.4, prefix foo.8.8.8.8, and real 8.8.4.4.")
        entry, = self.prepare()
        text = entry["redacted_text"]
        self.assertIn("OID 10.1.2.3.4", text)
        self.assertIn(r"10\.1\.2\.3\.4", text)
        self.assertIn("foo.8.8.8.8", text)
        self.assertIn("198.51.100.101.", text)
        self.assertNotIn("8.8.4.4", text)
        self.commit([dict(entry, english_text=text)])

    def test_rfc5737_doc_cidrs_do_not_exhaust_pool(self):
        self.file("docs.md", "Stand-in pools: 198.51.100.0/24, 203.0.113.0/24, 192.0.2.0/24, literal 198.51.100.101.\n")
        self.file("goal.md", "Inspect 8.8.4.4 cleanly.")
        entry, = self.prepare()
        self.assertIn("198.51.100.102", entry["redacted_text"])
        self.assertNotIn("8.8.4.4", entry["redacted_text"])
        narrow = " ".join(
            f"{prefix}.{suffix}"
            for prefix in ("198.51.100", "203.0.113", "192.0.2")
            for suffix in ("96/27", "128/25")
        )
        self.file("narrow.md", narrow + "\n")
        self.file("goal.md", "Inspect 8.8.8.8 cleanly.")
        err = self.data("english", "prepare", "--workdir", self.project, "--json", code=45)
        self.assertEqual(err["reason"], "standin_pool_exhausted")
        self.assertEqual(err["action"], "REVIEW_REDACTION_STATE")

    def test_cjk_adjacent_ascii_boundaries(self):
        pw1 = "val" + "987654321"
        pw2 = "dbp" + "876543210"
        cases = [
            ("使用" + "pass" + "word=" + pw1,
             lambda t: t.replace("使用", "Use "),
             (pw1,), ("CCGV_SECRET_",)),
            ("数据库postgres://app:" + pw2 + "@db.example.org",
             lambda t: t.replace("数据库", "Database "),
             (pw2, "db.example.org"), ("CCGV_SECRET_", "ccgv-h001.example.net")),
            ("访问https://ci.example.org/x",
             lambda t: t.replace("访问", "Visit "),
             ("ci.example.org",), ("ccgv-h", ".example.net")),
            ("登录deploy@8.8.4.4",
             lambda t: t.replace("登录", "Login "),
             ("deploy", "8.8.4.4"), ("CCGV_USER_", "198.51.100.101")),
        ]
        for source, to_en, hidden, expected in cases:
            self.file("goal.md", source)
            entry, = self.prepare()
            text = entry["redacted_text"]
            for secret in hidden:
                self.assertNotIn(secret, text)
            for marker in expected:
                self.assertIn(marker, text)
            self.commit([dict(entry, english_text=to_en(text))])
        vault_file, = self.folder.glob("*.json")
        vault_raw = vault_file.read_text(encoding="utf-8")
        self.assertNotIn(pw1, vault_raw)
        self.assertNotIn(pw2, vault_raw)

    def test_common_credential_names_escaped_json_and_pass_false_positives(self):
        val = "sec" + "123456789"
        patterns = [
            "SECRET_" + "KEY=" + val,
            "PG" + "PASSWORD=" + val,
            "access" + "Token: " + val,
            "client" + "Secret: " + val,
            "db" + "Password=" + val,
            "MY_DB_" + "PASS=" + val,
            "MYSQL_ROOT_" + "PWD=" + val,
            "SMTP_AUTH_" + "PASS=" + val,
            r'{\"pass' + r'word\": \"' + val + r'\"}',
        ]
        for expr in patterns:
            self.file("goal.md", "配置" + expr)
            entry, = self.prepare()
            self.assertNotIn(val, entry["redacted_text"], expr)
            self.assertIn("CCGV_SECRET_", entry["redacted_text"], expr)
            self.commit([dict(entry, english_text="Configure " + entry["redacted_text"].replace("配置", "", 1))])
            self.assert_blocked(
                *self.args, "--sandbox", "workspace-write", "--prompt", "Configure " + expr,
                action="USE_READ_ONLY_OR_DISABLE_REDACTION",
            )
        vault_file, = self.folder.glob("*.json")
        self.assertNotIn(val, vault_file.read_text(encoding="utf-8"))

        benign = "Set bypass=12345678 and compass: 12345678"
        self.file("goal.md", benign)
        entry, = self.prepare()
        self.assertEqual(entry["redacted_text"], benign)
        self.assertNotIn("CCGV_SECRET_", entry["redacted_text"])
        self.commit([dict(entry, english_text=benign)])
        if os.name != "nt":
            res = self.data(*self.args, "--sandbox", "workspace-write", "--prompt", benign)
            self.assertEqual(res["redaction"]["replacements"], 0)

    def test_home_path_and_user_prose_false_positives(self):
        benign = "Edit src/" + "home" + "/index.tsx where user: string, user: int, and User: Fix login bug"
        self.file("goal.md", benign)
        entry, = self.prepare()
        self.assertEqual(entry["redacted_text"], benign)
        self.commit([dict(entry, english_text=benign)])
        if os.name != "nt":
            res = self.data(*self.args, "--sandbox", "workspace-write", "--prompt", benign)
            self.assertEqual(res["redaction"]["replacements"], 0)
        real = "Check /home" + "/alice_dev/app with user: alice_dev"
        self.file("goal.md", real)
        entry, = self.prepare()
        self.assertIn("CCGV_HOME_", entry["redacted_text"])
        self.assertIn("CCGV_USER_", entry["redacted_text"])
        self.assertNotIn("alice_dev", entry["redacted_text"])
        pw = "pw" + "987654321"
        self.file("goal.md", "user: alice_dev pass" + "word: " + pw)
        entry, = self.prepare()
        self.assertIn("CCGV_USER_", entry["redacted_text"])
        self.assertIn("CCGV_SECRET_", entry["redacted_text"])
        self.assertNotIn("alice_dev", entry["redacted_text"])
        self.assertNotIn(pw, entry["redacted_text"])

