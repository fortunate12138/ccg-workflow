"""Run the real CLI against a disposable project and offline CLI stand-ins."""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / "skills" / "ccg" / "scripts" / "ccg_runner.py"
POSIX_STUBS = unittest.skipIf(os.name == "nt", "CLI stubs require a POSIX shell")

_STUB = r"""#!/bin/sh
tool=$(basename "$0")
case "$1" in
    --version) : > "$HOME/$tool.version"; echo "$tool 1.2.3"; exit 0 ;;
    auth) echo '{"loggedIn":true,"authMethod":"test","subscriptionType":"test"}'; exit 0 ;;
    login) echo 'Logged in as user@example.com'; exit 0 ;;
esac
printf '%s\n' "$CCG_HARNESS" "$HTTPS_PROXY" "$@" > "$HOME/$tool.args"
cat > "$HOME/$tool.stdin"
case "$tool" in
    claude)
        env > "$HOME/$tool.env"
        if test "$3" = stream-json; then
            echo '{"type":"system","subtype":"init","session_id":"session","model":"stub","tools":["Read","Grep"]}'
        fi
        echo '{"type":"result","session_id":"session","result":"CCG_CLAUDE_PING_OK"}' ;;
    codex)
        echo '{"type":"thread.started","thread_id":"thread"}'
        if test -f "$HOME/response"; then
            cat "$HOME/response"
        else
            echo '{"type":"item.completed","item":{"type":"agent_message","text":"CCG_PING_OK"}}'
        fi ;;
    gemini-api)
        echo '{"id":"interaction","status":"completed","steps":[{"type":"model_output","content":[{"type":"text","text":"CCG_GEMINI_API_PING_OK"}]}]}' ;;
esac
"""


def isolated_env(home):
    """Start with only platform essentials. No inherited credentials, proxies or host markers."""
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATHEXT", "TEMP", "TMP", "LANG")
           if k in os.environ}
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1",
               PATH=os.pathsep.join([str(bin_dir), os.defpath]))
    for name in ("claude", "codex", "gemini-api"):
        path = bin_dir / name
        if os.name != "nt":
            path.write_text(_STUB, encoding="utf-8")
            path.chmod(0o755)
        # In particular, never probe a system-wide Codex installation.
        env["CCG_" + name.upper().replace("-", "_") + "_BIN"] = str(path)
    return env


class RunnerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.project.mkdir()
        self.env = isolated_env(self.home)
        self.state = self.project / ".ccg" / "workflow_state.json"

    def run_cli(self, *args, env=None, code=0, runner=RUNNER, cwd=None):
        proc = subprocess.run(
            [sys.executable, str(runner), *map(str, args)],
            cwd=cwd or self.project, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(proc.returncode, code, f"{args}\n{proc.stdout}\n{proc.stderr}")
        return proc

    def cli(self, *args, **kwargs):
        return self.run_cli(*args, **kwargs).stdout.strip()

    def data(self, *args, **kwargs):
        return json.loads(self.cli(*args, **kwargs))

    def config(self, *args, **kwargs):
        return self.data("config", "--json", *args, **kwargs)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.project, env=self.env,
                       capture_output=True, check=True, timeout=10)

    def child_args(self, name):
        return (self.home / (name + ".args")).read_text(encoding="utf-8").splitlines()

    def account(self, plan="plus", codex_home=None):
        directory = codex_home or self.home / ".codex"
        directory.mkdir(exist_ok=True)
        claims = {"email": "user@example.com", "https://api.openai.com/auth": {"chatgpt_plan_type": plan}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        auth = {"auth_mode": "chatgpt", "tokens": {"id_token": f"stub.{payload}.stub"}}
        (directory / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
        return directory
