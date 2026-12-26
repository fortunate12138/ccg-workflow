"""Run the real CLI against a disposable project and offline CLI stand-ins."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / "skills" / "ccg" / "scripts" / "ccg_runner.py"
_STUB = r"""
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name.removesuffix(".py")
home = Path.home()
args = sys.argv[1:]

def emit(**event):
    print(json.dumps(event))

if args[:1] == ["--version"]:
    (home / (name + ".version")).touch()
    print(name, "1.2.3")
elif args[:1] == ["auth"]:
    emit(loggedIn=True, authMethod="test", subscriptionType="test")
elif args[:1] == ["login"]:
    print("Logged in as user@example.com")
else:
    (home / (name + ".args")).write_text(
        "\n".join([os.getenv("CCG_HARNESS", ""), os.getenv("HTTPS_PROXY", ""), *args]) + "\n",
        encoding="utf-8",
    )
    (home / (name + ".stdin")).write_text(sys.stdin.read(), encoding="utf-8")
    if name == "claude":
        (home / "claude.env").write_text(
            "".join(f"{key}={value}\n" for key, value in os.environ.items()), encoding="utf-8",
        )
        if "stream-json" in args:
            emit(type="system", subtype="init", session_id="session", model="stub", tools=["Read", "Grep"])
        emit(type="result", session_id="session", result="CCG_CLAUDE_PING_OK")
    elif name == "codex":
        fixture = home / "response"
        if args[:2] == ["exec", "review"]:
            output = Path(args[args.index("-o") + 1])
            output.write_text("Verdict: APPROVE\n", encoding="utf-8")
        else:
            emit(type="thread.started", thread_id="thread")
            if fixture.is_file():
                print(fixture.read_text(encoding="utf-8"))
            else:
                reply = "Verdict: APPROVE" if "End with Verdict:" in (home / "codex.stdin").read_text(encoding="utf-8") else "CCG_PING_OK"
                emit(type="item.completed", item={"type": "agent_message", "text": reply})
            emit(type="turn.completed")
    else:
        reply = "CCG_GEMINI_API_PING_OK"
        if "Verdict" in (home / "gemini-api.stdin").read_text(encoding="utf-8"):
            reply = "Verdict: APPROVE"
        emit(id="interaction", status="completed",
             steps=[{"type": "model_output", "content": [{"type": "text", "text": reply}]}])
"""


def write_stub(path, source):
    """Write a Python CLI and return the platform's executable entry point."""
    prologue = (
        "import sys\n"
        "for stream in (sys.stdin, sys.stdout, sys.stderr):\n"
        "    stream.reconfigure(encoding='utf-8', errors='replace')\n"
    )
    if os.name == "nt":
        wrapper = path if path.suffix.lower() == ".cmd" else path.with_suffix(".cmd")
        script = wrapper.with_suffix(".py")
        script.write_text(prologue + source, encoding="utf-8")
        # Use the interpreter running unittest, even when Python is absent from PATH.
        executable = sys.executable.replace("%", "%%")
        wrapper.write_text(f'@"{executable}" "%~dp0{script.name}" %*\n', encoding="utf-8")
        return wrapper
    interpreter = sys.executable
    shebang = f"#!{interpreter}" if " " not in interpreter else "#!/usr/bin/env python3"
    path.write_text(shebang + "\n" + prologue + source, encoding="utf-8")
    path.chmod(0o755)
    return path


def isolated_env(home):
    """Start with only platform essentials. No inherited credentials, proxies or host markers."""
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "LANG")
           if k in os.environ}
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    paths = [str(bin_dir), str(Path(sys.executable).parent), os.defpath]
    git = shutil.which("git")
    if git:
        paths.append(str(Path(git).parent))
    env.update(HOME=str(home), USERPROFILE=str(home),
               PATH=os.pathsep.join(paths))
    for name in ("claude", "codex", "gemini-api"):
        path = write_stub(bin_dir / name, _STUB)
        # Never probe a system-wide model CLI accidentally.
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
            capture_output=True, encoding="utf-8", errors="replace", timeout=20,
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
                       capture_output=True, encoding="utf-8", errors="replace", check=True, timeout=10)

    def symlink(self, link, target, *, directory=False):
        """Exercise symlinks when the platform grants the required privilege."""
        try:
            link.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 1314):
                raise
            return False
        return True

    def stub(self, name, source):
        return write_stub(Path(self.env["CCG_" + name.upper().replace("-", "_") + "_BIN"]), source)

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
