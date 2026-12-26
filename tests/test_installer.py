"""Isolated CLI tests. No harness configuration comes from the developer's home."""

import hashlib
import io
import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "install/install.py"
MANIFEST = ".ccg-install.json"
BEGIN = b"<!-- BEGIN ccg-workflow (managed by install.py) -->"
END = b"<!-- END ccg-workflow -->"
RUNNER = Path("scripts/ccg_runner.py")
SHARED_MODULES = (Path("scripts/ccg_state.py"), Path("scripts/ccg_roles.py"))
TARGETS = {
    "antigravity": ".gemini/config/plugins/ccg-workflow",
    "claude-code": ".claude/skills/ccg",
    "codex": ".agents/skills/ccg",
}


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8", errors="replace"))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()
        self.home = self.temp / "test home"
        self.source = self.temp / "source"
        self.script = self.source / "install/install.py"
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(INSTALLER, self.script)
        self.skill = self.source / "skills/ccg"
        self.targets = {name: self.home / path for name, path in TARGETS.items()}
        self.env = dict(os.environ, HOME=str(self.temp), USERPROFILE=str(self.temp),
                        PYTHONDONTWRITEBYTECODE="1",
                        ANTIGRAVITY_GEMINI_DIR=str(self.temp / "ag-env"),
                        CLAUDE_CONFIG_DIR=str(self.temp / "cc-env"),
                        CODEX_HOME=str(self.temp / "cx-env"))
        put(self.source / "plugin.json", '{"version":"9.8.7"}')
        put(self.skill / "SKILL.md", "a sample skill")
        put(self.skill / RUNNER, "#!/usr/bin/env python3\n")
        for module in SHARED_MODULES:
            put(self.skill / module, f"# sample {module.name}\n")
        put(self.skill / "references/template.md", "template")
        put(self.source / "LICENSE", "sample license")
        for name in ("claude-code/CLAUDE", "codex/AGENTS"):
            put(self.source / ("harness/" + name + ".snippet.md"), "first line\nsecond line\n")

    def cli(self, *args, code=0, script=None, use_home=True):
        command = [sys.executable, str(script or self.script), *map(str, args), "--json"]
        if use_home:
            command.extend(("--home", str(self.home)))
        else:
            self.assertIn("--target", command)
        process = subprocess.run(command, cwd=self.temp, env=self.env, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(process.returncode, code, (command, process.stdout, process.stderr))
        if code == 2:
            self.assertIn("error:", process.stderr)
            return
        data = json.loads(process.stdout)
        if data.get("status") == "no_targets":
            self.assertEqual(set(data), {"action", "dry_run", "results", "status", "message"})
        else:
            self.assertEqual(set(data), {"action", "dry_run", "results"})
        self.assertEqual(data["dry_run"], "--dry-run" in command)
        for entry in data["results"]:
            self.assertEqual(set(entry), {"harness", "target", "mode", "status", "files",
                                           "backup", "backed_up_files", "rollback", "managed_blocks",
                                           "rules_snippet_path", "warnings"})
        return data

    def one(self, harness, *args, **kwargs):
        results = self.cli(*args, "--harness", harness, **kwargs)["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["harness"], harness)
        return results[0]

    def link(self, source, dest):
        try:
            dest.symlink_to(source, target_is_directory=source.is_dir())
        except OSError:
            if os.name == "nt":
                self.skipTest("Windows symlinks unavailable")
            raise

    def test_real_source_all_harnesses(self):
        data = self.cli("--harness", "all", "-y", script=INSTALLER)
        self.assertEqual(data["action"], "install")
        self.assertEqual({entry["harness"] for entry in data["results"]}, set(TARGETS))
        for harness, path in self.targets.items():
            skill = path / "skills/ccg" if harness == "antigravity" else path
            self.assertTrue((skill / "SKILL.md").is_file())
            for script in (RUNNER, *SHARED_MODULES):
                self.assertTrue((skill / script).is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE((skill / RUNNER).stat().st_mode), 0o755)
            self.assertFalse((path / "tests").exists())
            self.assertEqual(read_json(path / MANIFEST)["plugin_version"],
                             read_json(REPO / "plugin.json")["version"])
        self.cli("verify", "--harness", "all", script=INSTALLER)
        self.cli("uninstall", "--harness", "all", script=INSTALLER)
        self.assertFalse(any(path.exists() for path in self.targets.values()))

    def test_native_wrapper_forwards_args_and_exit_status(self):
        if os.name == "nt":
            shell = shutil.which("pwsh") or shutil.which("powershell")
            if not shell:
                self.skipTest("PowerShell unavailable")
            wrapper = [shell, "-NoProfile", "-NonInteractive", "-File", str(INSTALLER.with_suffix(".ps1"))]
        else:
            wrapper = ["sh", str(INSTALLER.with_suffix(".sh"))]
        args = ["--home", str(self.home), "--harness", "claude-code", "--json"]
        for action, code in (("install", 0), ("verify", 0), ("uninstall", 0), ("verify", 4)):
            result = subprocess.run([*wrapper, action, *args], cwd=self.temp, env=self.env,
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(json.loads(result.stdout)["action"], action)
        self.assertFalse(self.targets["claude-code"].exists())

    def test_dry_run_is_read_only(self):
        before = set(self.temp.rglob("*"))
        data = self.cli("install", "--harness", "all", "--write-rules", "--dry-run")
        self.assertEqual(len(data["results"]), 3)
        self.assertTrue(all(entry["files"] for entry in data["results"]))
        self.assertEqual(set(self.temp.rglob("*")), before)
        self.one("codex", "--write-rules")
        rules = self.home / ".codex/AGENTS.md"
        original = rules.read_bytes()
        self.one("codex", "uninstall", "--dry-run")
        self.assertEqual(original, rules.read_bytes())
        self.one("codex", "verify")

    def test_each_harness_manifest_and_whitelist(self):
        extras = {"README.md", "README.en.md", "SECURITY.md", "CHANGELOG.md", "assets/logo.svg",
                  "examples/demo.env", "rules/AGENTS.md", "docs/topic/intro.md", "skills/other/SKILL.md"}
        excluded = {"tests/test.py", "CONTRIBUTING.md", ".git/config", "skills/ccg/__pycache__/x",
                    "skills/ccg/scripts/code.pyc", "docs/__pycache__/x", "docs/code.pyc"}
        for name in extras | excluded:
            put(self.source / name, name)
        for harness, target in self.targets.items():
            with self.subTest(harness=harness):
                result = self.one(harness)
                self.assertEqual(Path(result["target"]), target)
                self.assertEqual(result["status"], "installed")
                expected = {"SKILL.md", "references/template.md"}
                expected.update(path.as_posix() for path in (RUNNER, *SHARED_MODULES))
                if harness == "antigravity":
                    expected = {"skills/ccg/" + p for p in expected} | extras | {"plugin.json"}
                    self.assertIsNone(result["rules_snippet_path"])
                else:
                    self.assertTrue(Path(result["rules_snippet_path"]).is_file())
                expected.add("LICENSE")
                actual = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
                self.assertEqual(actual, expected | {MANIFEST})
                manifest = read_json(target / MANIFEST)
                self.assertEqual(set(manifest), {"installer_version", "plugin_version", "harness",
                                                  "mode", "source", "installed_at", "files", "managed_blocks"})
                self.assertEqual(manifest["plugin_version"], "9.8.7")
                self.assertEqual(manifest["harness"], harness)
                self.assertEqual(manifest["mode"], "copy")
                self.assertEqual(manifest["files"], result["files"])
                self.assertEqual({item["path"] for item in manifest["files"]}, expected)
                for item in manifest["files"]:
                    self.assertEqual(hashlib.sha256((target / item["path"]).read_bytes()).hexdigest(),
                                     item["sha256"])
                self.assertEqual(self.one(harness, "status")["files"], result["files"])
                self.one(harness, "verify")
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())

    def test_auto_uses_existing_config_roots_and_home_wins(self):
        for variable in ("CLAUDE_CONFIG_DIR", "ANTIGRAVITY_GEMINI_DIR", "CODEX_HOME"):
            Path(self.env[variable]).mkdir()
        self.assertEqual(self.cli()["results"], [])
        self.assertFalse(self.home.exists())
        (self.home / ".claude").mkdir(parents=True)
        custom = self.temp / "custom target"
        self.assertEqual(self.cli("--target", custom)["results"][0]["harness"], "claude-code")
        self.assertTrue((custom / "SKILL.md").exists())
        (self.home / ".gemini").mkdir()
        results = self.cli("--harness", "auto")["results"]
        self.assertEqual({r["harness"] for r in results}, {"antigravity", "claude-code"})
        self.assertFalse(self.targets["codex"].exists())
        self.cli("--target", custom, code=2)

    def test_verify_auto_without_targets(self):
        result = self.cli("verify", "--harness", "auto", code=4)
        self.assertEqual(result["status"], "no_targets")
        self.assertEqual(result["results"], [])
        process = subprocess.run([sys.executable, str(self.script), "verify", "--home", str(self.home)],
                                 cwd=self.temp, env=self.env, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(process.returncode, 4)
        self.assertIn("No existing harness configuration found", process.stdout)
        self.assertIn(result["message"], process.stdout)
        self.assertFalse(self.home.exists())

    def test_config_environment_with_explicit_temp_target(self):
        for harness, variable, rule in (("claude-code", "CLAUDE_CONFIG_DIR", "CLAUDE.md"),
                                        ("codex", "CODEX_HOME", "AGENTS.md")):
            target = self.temp / harness
            self.one(harness, "--target", target, "--write-rules", use_home=False)
            self.assertIn(BEGIN, (Path(self.env[variable]) / rule).read_bytes())
        self.assertEqual(self.cli("status")["results"], [])

    def test_environment_default_targets_without_writes(self):
        parse = runpy.run_path(str(self.script))["parse_args"]
        with patch.dict(os.environ, self.env):
            _, destinations = parse(["--harness", "all", "--dry-run"])
            self.assertEqual([dest.target for dest in destinations], [
                self.temp / "ag-env/config/plugins/ccg-workflow",
                self.temp / "cc-env/skills/ccg",
                self.temp / ".agents/skills/ccg",
            ])
            _, legacy = parse(["--harness", "codex", "--codex-skills-dir", "legacy", "--dry-run"])
            self.assertEqual(legacy[0].target, self.temp / "cx-env/skills/ccg")

    def test_legacy_and_custom_codex_skills(self):
        custom = self.temp / "my skills"
        for choice, path in (("legacy", self.home / ".codex/skills"), (custom, custom)):
            result = self.one("codex", "--codex-skills-dir", choice)
            self.assertEqual(Path(result["target"]), path / "ccg")
            self.assertTrue((path / "ccg/SKILL.md").exists())
            self.one("codex", "uninstall", "--codex-skills-dir", choice)
            self.assertFalse((path / "ccg").exists())

    def test_codex_legacy_rules_use_installed_runner(self):
        options = ("--codex-skills-dir", "legacy")
        self.one("codex", "install", *options, "--write-rules", script=INSTALLER)
        path = self.home / ".codex/AGENTS.md"
        data = path.read_bytes()
        block = data.split(BEGIN, 1)[1].split(END, 1)[0]
        installed = b"$HOME/.codex/skills/ccg/scripts/ccg_runner.py"
        default = b"$HOME/.agents/skills/ccg/scripts/ccg_runner.py"
        self.assertIn(b"${CCG_RUNNER:-" + installed + b"}", block)
        self.assertNotIn(default, block)
        self.assertEqual(self.one("codex", "verify", *options, script=INSTALLER)["status"], "verified")
        put(path, data.replace(installed, default))
        failed = self.one("codex", "verify", *options, script=INSTALLER, code=4)
        self.assertIn(path.name, str(failed["warnings"]))

    def test_claude_rules_use_custom_runner_outside_home(self):
        target = self.temp / "custom target"
        options = ("--target", target)
        self.one("claude-code", "install", *options, "--write-rules", script=INSTALLER)
        data = (self.home / ".claude/CLAUDE.md").read_bytes()
        block = data.split(BEGIN, 1)[1].split(END, 1)[0]
        installed = (target / RUNNER).as_posix().encode()
        self.assertIn(b"${CCG_RUNNER:-" + installed + b"}", block)
        result = self.one("claude-code", "verify", *options, script=INSTALLER)
        self.assertEqual(result["status"], "verified")

    def test_status_tamper_repair_and_remove(self):
        target = self.targets["codex"]
        self.assertEqual(self.one("codex", "status")["status"], "not-installed")
        self.one("codex", "verify", code=4)
        self.one("codex")
        self.one("codex", "verify")
        put(target / "SKILL.md", "tampered")
        self.assertIn("SKILL.md", str(self.one("codex", "verify", code=4)["warnings"]))
        (target / RUNNER).unlink()
        self.one("codex", "verify", code=4)
        put(target / "private/keep.txt", "mine")
        (self.skill / "references/template.md").unlink()
        repaired = self.one("codex")
        self.assertEqual([entry["path"] for entry in repaired["backed_up_files"]], ["SKILL.md"])
        self.assertEqual(Path(repaired["backed_up_files"][0]["backup_path"]).read_bytes(), b"tampered")
        self.one("codex", "verify")
        self.assertFalse((target / "references").exists())
        manifest = read_json(target / MANIFEST)
        self.one("codex", "uninstall")
        for entry in manifest["files"]:
            self.assertFalse((target / entry["path"]).exists())
        self.assertFalse((target / "scripts").exists())
        self.assertFalse((target / MANIFEST).exists())
        self.assertEqual((target / "private/keep.txt").read_bytes(), b"mine")
        self.one("codex", "uninstall")

    def test_upgrade_and_uninstall_back_up_local_edits(self):
        target = self.targets["codex"]
        obsolete = "references/template.md"
        module = SHARED_MODULES[0].as_posix()
        self.assertEqual(self.one("codex")["backed_up_files"], [])
        put(target / obsolete, b"edited obsolete\xff\r\n")
        put(target / module, b"edited module\xff\r\n")
        (self.skill / obsolete).unlink()

        planned = self.one("codex", "--dry-run")
        self.assertEqual(planned["backed_up_files"], [])
        self.assertFalse(list(target.parent.glob("ccg.edits-*")))
        result = self.one("codex")
        backups = result["backed_up_files"]
        self.assertEqual([entry["path"] for entry in backups], [obsolete, module])
        obsolete_backup, module_backup = (Path(entry["backup_path"]) for entry in backups)
        root = module_backup.parent.parent
        self.assertEqual(root.parent, target.parent)
        self.assertRegex(root.name, r"^ccg\.edits-\d{8}T\d{12}Z$")
        self.assertEqual(obsolete_backup, root / obsolete)
        self.assertEqual(obsolete_backup.read_bytes(), b"edited obsolete\xff\r\n")
        self.assertEqual(module_backup.read_bytes(), b"edited module\xff\r\n")
        self.assertEqual((target / module).read_bytes(), (self.skill / module).read_bytes())
        self.assertFalse((target / obsolete).exists())

        put(target / module, b"another edit\0")
        planned = self.one("codex", "uninstall", "--dry-run")
        self.assertEqual(planned["backed_up_files"], [])
        self.assertEqual((target / module).read_bytes(), b"another edit\0")
        result = self.one("codex", "uninstall", "--force", "--no-backup")
        self.assertFalse(target.exists())
        self.assertEqual([entry["path"] for entry in result["backed_up_files"]], [module])
        uninstall_backup = Path(result["backed_up_files"][0]["backup_path"])
        self.assertEqual(uninstall_backup.read_bytes(), b"another edit\0")
        self.assertEqual(module_backup.read_bytes(), b"edited module\xff\r\n")

    def test_upgrade_hashless_legacy_entry_preserves_its_bytes(self):
        target = self.targets["codex"]
        self.one("codex")
        path = target / MANIFEST
        legacy = read_json(path)
        skill = next(entry for entry in legacy["files"] if entry["path"] == "SKILL.md")
        del skill["sha256"]
        put(path, json.dumps(legacy))
        put(target / "SKILL.md", b"legacy local edit\xff")
        self.one("codex", "verify", code=4)

        upgraded = self.one("codex")
        self.assertEqual([entry["path"] for entry in upgraded["backed_up_files"]], ["SKILL.md"])
        self.assertEqual(Path(upgraded["backed_up_files"][0]["backup_path"]).read_bytes(), b"legacy local edit\xff")
        self.one("codex", "verify")

    def test_uninstall_backs_up_modified_symlink_contents(self):
        target = self.targets["codex"]
        installed = self.one("codex", "--mode", "symlink")
        if installed["mode"] != "symlink":
            self.skipTest("Windows symlinks unavailable")
        module = SHARED_MODULES[0]
        self.assertTrue((target / module).is_symlink())
        put(self.skill / module, b"edited through symlink\xff")
        self.one("codex", "verify", code=4)
        result = self.one("codex", "uninstall")
        entry, = result["backed_up_files"]
        self.assertEqual(entry["path"], module.as_posix())
        backup = Path(entry["backup_path"])
        self.assertFalse(backup.is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual((self.skill / module).read_bytes(), b"edited through symlink\xff")
        put(self.skill / module, "next source revision")
        self.assertEqual(backup.read_bytes(), b"edited through symlink\xff")

    def test_upgrade_staging_failure_leaves_previous_installation_untouched(self):
        target = self.targets["codex"]
        self.one("codex")
        put(self.source / "LICENSE", "replacement license")
        original = {path: path.read_bytes() for path in target.rglob("*") if path.is_file()}
        main = runpy.run_path(str(self.script))["main"]
        write_text = Path.write_text

        def fail_manifest_write(path, data, **kwargs):
            if path.name == MANIFEST:
                write_text(path, "{", **kwargs)
                raise OSError("injected partial manifest write")
            return write_text(path, data, **kwargs)

        output = io.StringIO()
        with patch.object(Path, "write_text", fail_manifest_write), patch("sys.stdout", output):
            code = main(["install", "--harness", "codex", "--home", str(self.home), "--json"])
        self.assertEqual(code, 1)
        result, = json.loads(output.getvalue())["results"]
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["rollback"], "not_needed")
        self.assertIn("injected partial manifest write", result["warnings"])
        self.assertEqual({path: path.read_bytes() for path in target.rglob("*") if path.is_file()}, original)
        self.assertFalse(list(target.parent.glob(".ccg-install-*")))
        self.one("codex", "verify")

    def test_upgrade_rolls_back_payload_manifest_and_rules_on_write_failures(self):
        target = self.targets["codex"]
        rules = self.home / ".codex/AGENTS.md"
        put(rules, b"keep these rules\xff\r\n")
        self.one("codex", "--write-rules")
        put(target / "SKILL.md", b"local skill edit\xff")
        put(target / "private/keep", b"unrelated\0")
        put(self.source / "LICENSE", "replacement license")
        put(self.skill / "new/deep/tool", "new tool")
        (self.skill / "references/template.md").unlink()
        (self.skill / SHARED_MODULES[0]).write_bytes(b"new state")
        put(self.source / "harness/codex/AGENTS.snippet.md", "updated rules")
        original_rules = rules.read_bytes()

        def snapshot():
            return {path.relative_to(target): path.read_bytes() if path.is_file() else None
                    for path in target.rglob("*")}

        original = snapshot()
        main = runpy.run_path(str(self.script))["main"]
        replace = Path.replace
        for failure in ("second payload file", "manifest", "rules"):
            with self.subTest(failure=failure):
                written = []

                def fail_replace(path, destination):
                    if destination == target / MANIFEST and failure == "manifest":
                        raise OSError("injected manifest failure")
                    if destination.is_relative_to(target) and len(written) == 1 and failure == "second payload file":
                        raise PermissionError("injected payload failure")
                    replaced = replace(path, destination)
                    written.append(destination)
                    if destination == rules and failure == "rules":
                        raise OSError("injected rules failure")
                    return replaced

                output = io.StringIO()
                with patch.object(Path, "replace", fail_replace), patch("sys.stdout", output):
                    code = main(["install", "--harness", "codex", "--home", str(self.home), "--write-rules", "--json"])
                self.assertEqual(code, 1)
                self.assertIn(target / "LICENSE", written)
                result, = json.loads(output.getvalue())["results"]
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["rollback"], "restored")
                self.assertIn("injected", " ".join(result["warnings"]))
                self.assertEqual(snapshot(), original)
                self.assertEqual(rules.read_bytes(), original_rules)
                self.assertFalse(list(self.home.rglob(".ccg-install-*")))
                backup, = result["backed_up_files"]
                self.assertEqual(Path(backup["backup_path"]).read_bytes(), original[Path("SKILL.md")])

        self.one("codex", "--write-rules")
        self.one("codex", "verify")

    def test_upgrade_unmanaged_files_require_force_and_full_backup(self):
        target = self.targets["codex"]
        self.one("codex")
        original = (target / MANIFEST).read_bytes()
        put(target / "private/keep.txt", "keep")
        put(self.source / "LICENSE", "updated")
        conflicts = ("references/notes.txt", "scripts/new.py")
        for name in conflicts:
            put(target / name, "mine")
            put(self.skill / name, "incoming")

        result = self.one("codex", "--write-rules", code=3)
        self.assertEqual(result["status"], "conflict")
        for name in conflicts:
            self.assertIn(name, result["warnings"])
            self.assertEqual((target / name).read_bytes(), b"mine")
        self.assertEqual((target / MANIFEST).read_bytes(), original)
        self.assertEqual((target / "LICENSE").read_bytes(), b"sample license")
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.one("codex", "--force", "--dry-run")
        self.assertFalse(list(target.parent.glob("ccg.bak-*")))

        result = self.one("codex", "--force")
        backup = Path(result["backup"])
        self.assertEqual((backup / MANIFEST).read_bytes(), original)
        self.assertEqual((backup / "LICENSE").read_bytes(), b"sample license")
        self.assertEqual((target / "LICENSE").read_bytes(), b"updated")
        for name in conflicts:
            self.assertEqual((backup / name).read_bytes(), b"mine")
            self.assertEqual((target / name).read_bytes(), b"incoming")
        for root in (target, backup):
            self.assertEqual((root / "private/keep.txt").read_bytes(), b"keep")
        self.one("codex", "verify")

    def test_upgrade_checks_unmanaged_ancestors_before_any_changes(self):
        target = self.targets["codex"]
        (self.skill / "references/template.md").unlink()
        put(self.skill / "obsolete", "old")
        self.one("codex")
        put(target / "references", "my notes")
        put(target / "scripts/nested", "my scripts")
        put(target / "private/keep", "keep")
        (self.skill / "obsolete").unlink()
        put(self.source / "LICENSE", "updated")
        put(self.skill / "references/new.md", "new")
        put(self.skill / "scripts/nested/deeper/tool", "tool")

        def snapshot(root):
            return {p.relative_to(root): p.read_bytes() if p.is_file() else None
                    for p in root.rglob("*")}

        original = snapshot(target)
        conflict = self.one("codex", "--write-rules", code=3)
        self.assertEqual(conflict["status"], "conflict")
        self.assertIn("references", conflict["warnings"])
        self.assertIn("scripts/nested", conflict["warnings"])
        self.assertEqual(snapshot(target), original)
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.one("codex", "--force", "--dry-run")
        self.assertEqual(snapshot(target), original)
        self.assertFalse(list(target.parent.glob("ccg.bak-*")))

        result = self.one("codex", "--force")
        self.assertEqual(snapshot(Path(result["backup"])), original)
        self.assertEqual((target / "references/new.md").read_bytes(), b"new")
        self.assertEqual((target / "scripts/nested/deeper/tool").read_bytes(), b"tool")
        self.assertEqual((target / "private/keep").read_bytes(), b"keep")
        self.assertFalse((target / "obsolete").exists())
        self.one("codex", "verify")

    def test_upgrade_managed_file_becomes_directory_without_force(self):
        target = self.targets["codex"]
        put(self.skill / "old", "old file")
        self.one("codex")
        (self.skill / "old").unlink()
        put(self.skill / "old/nested/new", "new file")
        self.assertIsNone(self.one("codex")["backup"])
        self.assertEqual((target / "old/nested/new").read_bytes(), b"new file")
        self.one("codex", "verify")

    def test_upgrade_broken_link_ancestor_without_backup(self):
        target = self.targets["codex"]
        self.one("codex")
        missing = self.temp / "missing"
        self.link(missing, target / "extra")
        put(self.skill / "extra/new", "new file")
        self.assertIn("extra", self.one("codex", code=3)["warnings"])
        self.assertTrue((target / "extra").is_symlink())
        self.assertIsNone(self.one("codex", "--force", "--no-backup")["backup"])
        self.assertFalse((target / "extra").is_symlink())
        self.assertEqual((target / "extra/new").read_bytes(), b"new file")
        self.assertFalse(missing.exists())
        self.one("codex", "verify")

    def test_upgrade_directory_conflict_without_backup(self):
        target = self.targets["claude-code"]
        self.one("claude-code")
        put(target / "new/child", "mine")
        put(target / "keep", "unrelated")
        put(self.skill / "new", "incoming")
        self.one("claude-code", code=3)
        self.assertEqual((target / "new/child").read_bytes(), b"mine")
        result = self.one("claude-code", "--force", "--no-backup")
        self.assertIsNone(result["backup"])
        self.assertFalse(list(target.parent.glob("ccg.bak-*")))
        self.assertEqual((target / "new").read_bytes(), b"incoming")
        self.assertEqual((target / "keep").read_bytes(), b"unrelated")
        self.one("claude-code", "verify")

    def test_upgrade_dangling_link_is_an_unmanaged_conflict(self):
        target = self.targets["antigravity"]
        self.one("antigravity")
        missing = self.temp / "missing"
        put(self.skill / "new", "incoming")
        self.link(missing, target / "skills/ccg/new")
        self.one("antigravity", code=3)
        self.assertTrue((target / "skills/ccg/new").is_symlink())
        result = self.one("antigravity", "--force")
        self.assertTrue((Path(result["backup"]) / "skills/ccg/new").is_symlink())
        self.assertEqual((target / "skills/ccg/new").read_bytes(), b"incoming")
        self.assertFalse(missing.exists())
        self.one("antigravity", "verify")

    def test_conflict_backup_and_force(self):
        self.cli("--harness", "all", "--target", self.temp / "invalid", code=2)
        self.cli("--target", self.temp / "zero", code=2)
        for backup in (True, False):
            target = self.temp / f"unmanaged-{backup}"
            put(target / "plugin.json", "original")
            args = ("--target", target, "--yes")
            self.assertEqual(self.one("antigravity", *args, code=3)["status"], "conflict")
            self.one("antigravity", *args, "--force", "--dry-run")
            self.assertEqual((target / "plugin.json").read_bytes(), b"original")
            self.assertFalse(list(self.temp.glob(target.name + ".bak-*")))
            options = [] if backup else ["--no-backup"]
            result = self.one("antigravity", *args, "--force", *options)
            self.assertEqual(read_json(target / "plugin.json")["version"], "9.8.7")
            if backup:
                saved = Path(result["backup"])
                self.assertEqual(saved.parent, target.parent)
                self.assertRegex(saved.name, r"^unmanaged-True\.bak-\d{8}-\d{6}$")
                self.assertEqual((saved / "plugin.json").read_bytes(), b"original")
            else:
                self.assertIsNone(result["backup"])
                self.assertFalse(list(self.temp.glob(target.name + ".bak-*")))

    def test_rules_insert_replace_and_remove_preserves_user_bytes(self):
        for harness, rule in (("claude-code", ".claude/CLAUDE.md"), ("codex", ".codex/AGENTS.md")):
            path = self.home / rule
            original = b"\xef\xbb\xbf# Keep this  \r\n\r\n"
            suffix = b"\r\nmore user text\n\xff"
            put(path, original)
            first = self.one(harness, "--write-rules")
            self.assertIsNone(first["rules_snippet_path"])
            self.assertEqual(first["managed_blocks"], [
                {"file": str(path), "begin": BEGIN.decode(), "end": END.decode()}])
            owner = f"<!-- ccg-owner: {self.targets[harness].resolve()} -->".encode()
            header = original + BEGIN + b"\r\n" + owner + b"\r\n"
            inserted = path.read_bytes()
            self.assertEqual(inserted, header + b"first line\r\nsecond line\r\n" + END + b"\r\n")
            self.one(harness, "--write-rules")
            self.assertEqual(path.read_bytes(), inserted)
            put(path, inserted + suffix)
            put(self.source / "harness" / harness / (path.stem + ".snippet.md"), "new text")
            self.one(harness, "--write-rules")
            updated = path.read_bytes()
            self.assertEqual(updated, header + b"new text\r\n" + END + b"\r\n" + suffix)
            self.one(harness)
            self.assertEqual(path.read_bytes(), updated)
            self.one(harness, "uninstall")
            self.assertEqual(path.read_bytes(), original + suffix)
            self.assertFalse(self.targets[harness].exists())

    def test_codex_rules_ownership_prevents_cross_install_and_uninstall(self):
        path = self.home / ".codex/AGENTS.md"
        agents = self.targets["codex"]
        legacy = self.home / ".codex/skills/ccg"
        options = ("--codex-skills-dir", "legacy")
        put(path, "keep me\n")
        self.one("codex", "--write-rules")
        original = path.read_bytes()
        self.assertIn(f"<!-- ccg-owner: {agents.resolve()} -->".encode(), original)
        conflict = self.one("codex", *options, "--write-rules", code=3)
        self.assertEqual(conflict["status"], "conflict")
        self.assertIn(str(agents.resolve()), "\n".join(conflict["warnings"]))
        self.assertFalse(legacy.exists())
        self.assertEqual(path.read_bytes(), original)
        self.one("codex", "verify")

        self.one("codex", *options, "--write-rules", "--force")
        updated = path.read_bytes()
        self.assertIn(f"<!-- ccg-owner: {legacy.resolve()} -->".encode(), updated)
        self.assertEqual(updated.count(b"<!-- ccg-owner:"), 1)
        self.assertIn(path.name, str(self.one("codex", "verify", code=4)["warnings"]))
        self.one("codex", "--write-rules", code=3)
        removed = self.one("codex", "uninstall")
        self.assertIn(str(legacy.resolve()), "\n".join(removed["warnings"]))
        self.assertFalse(agents.exists())
        self.assertEqual(path.read_bytes(), updated)
        self.one("codex", "verify", *options)
        self.one("codex", "uninstall", *options)
        self.assertEqual(path.read_bytes(), b"keep me\n")

    def test_rules_without_owner_or_with_missing_owner_manifest(self):
        path = self.home / ".claude/CLAUDE.md"
        old_block = BEGIN + b"\nold rules\n" + END + b"\n"
        missing = self.temp / "removed"
        put(path, BEGIN + f"\n<!-- ccg-owner: {missing} -->\n".encode() + END + b"\n")
        self.one("claude-code", "--write-rules")
        owner = f"<!-- ccg-owner: {self.targets['claude-code'].resolve()} -->".encode()
        self.assertIn(owner, path.read_bytes())
        put(path, old_block)
        self.one("claude-code", "verify")
        self.one("claude-code", "--write-rules")
        self.assertIn(owner, path.read_bytes())
        put(path, old_block)
        self.one("claude-code", "uninstall")
        self.assertEqual(path.read_bytes(), b"")

    def test_rules_without_final_newline_and_missing_snippet(self):
        path = self.home / ".codex/AGENTS.md"
        put(path, "no final newline")
        self.one("codex", "--write-rules")
        self.one("codex", "uninstall")
        self.assertEqual(path.read_bytes(), b"no final newline")
        (self.source / "harness/codex/AGENTS.snippet.md").unlink()
        missing = self.one("codex", "--write-rules")
        self.assertIn("snippet", str(missing["warnings"]))
        self.assertEqual(missing["managed_blocks"], [])
        self.assertEqual(path.read_bytes(), b"no final newline")

    def test_ambiguous_rules_do_not_overwrite_user_text(self):
        path = self.home / ".claude/CLAUDE.md"
        for content in (BEGIN + b"\nnotes", END + BEGIN, BEGIN + END + BEGIN + END):
            put(path, content)
            self.one("claude-code", "--write-rules", code=1)
            self.assertEqual(path.read_bytes(), content)
            self.assertFalse(self.targets["claude-code"].exists())

    def test_required_and_optional_source_files(self):
        (self.source / "LICENSE").unlink()
        self.one("antigravity")
        for path in (self.source / "plugin.json", self.skill / "SKILL.md",
                     *(self.skill / script for script in (RUNNER, *SHARED_MODULES))):
            content = path.read_bytes()
            path.unlink()
            self.one("codex", code=1)
            self.assertFalse(self.targets["codex"].exists())
            put(path, content)

    def test_missing_source_runner_leaves_installation_untouched(self):
        target = self.targets["codex"]
        self.one("codex")
        original = (target / MANIFEST).read_bytes()
        (self.skill / RUNNER).unlink()
        put(self.source / "LICENSE", "updated")
        result = self.one("codex", "--force", "--write-rules", code=1)
        self.assertIn(RUNNER.name, str(result["warnings"]))
        self.assertEqual((target / MANIFEST).read_bytes(), original)
        self.assertEqual((target / "LICENSE").read_bytes(), b"sample license")
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.one("codex", "verify")

    def test_filtered_runner_fails_before_writing(self):
        main = runpy.run_path(str(self.script))["main"]
        output = io.StringIO()
        with patch("os.walk", return_value=[(self.skill, [], ["SKILL.md"])]), patch("sys.stdout", output):
            code = main(["--harness", "all", "--home", str(self.home), "--json"])
        self.assertEqual(code, 1)
        for result in json.loads(output.getvalue())["results"]:
            self.assertEqual(result["status"], "error")
            self.assertIn(RUNNER.name, str(result["warnings"]))
        self.assertFalse(self.home.exists())

    def test_read_only_same_name_warnings(self):
        config = self.home / ".codex/config.toml"
        own = '[plugins."ccg-workflow@ccg-workflow"]\n'
        put(config, own + '# [plugins."ccg-workflow@another"]')
        self.assertEqual(self.one("codex")["warnings"], [])
        text = own + '[plugins."ccg-workflow@another"]\nenabled = true\n'
        put(config, text)
        self.assertIn("ccg-workflow", str(self.one("codex")["warnings"]))
        self.assertEqual(config.read_bytes(), text.encode())
        plugin = self.home / ".claude/plugins/cache/sample/ccg-workflow/1.2"
        plugin.mkdir(parents=True)
        self.assertIn("/ccg", str(self.one("claude-code")["warnings"]))
        self.assertTrue(plugin.is_dir())

    def test_source_in_place_never_copied_or_removed(self):
        for harness, target in (("antigravity", self.source), ("codex", self.skill)):
            for action in ("install", "verify", "status", "uninstall"):
                result = self.one(harness, action, "--target", target, "--force")
                self.assertEqual(result["status"], "in-place")
                self.assertFalse((target / MANIFEST).exists())
                self.assertTrue((self.skill / "SKILL.md").exists())

    def test_symlinks_copy_transition_and_source_safety(self):
        (self.skill / RUNNER).chmod(0o755)
        for harness, target in self.targets.items():
            result = self.one(harness, "--mode", "symlink")
            skill = target / "skills/ccg" if harness == "antigravity" else target
            if os.name == "nt" and result["mode"] == "copy":
                self.assertTrue(result["warnings"])
                self.one(harness, "verify")
                self.one(harness, "uninstall")
                continue
            self.assertTrue((skill / "SKILL.md").is_symlink())
            self.assertTrue((skill / RUNNER).is_symlink())
            self.assertEqual(self.one(harness, "status")["mode"], "symlink")
            self.one(harness, "verify")
            self.one(harness, "--mode", "copy")
            self.assertFalse((skill / "SKILL.md").is_symlink())
            self.one(harness, "--mode", "symlink")
            self.one(harness, "uninstall")
            self.assertFalse(target.exists())
            self.assertEqual((self.skill / "SKILL.md").read_bytes(), b"a sample skill")

    def test_windows_symlink_denied_falls_back_to_copy(self):
        stage_files = runpy.run_path(str(self.script))["stage_files"]
        stage = self.temp / "stage"
        sources = {"SKILL.md": self.skill / "SKILL.md", "LICENSE": self.source / "LICENSE"}
        result = {"mode": "symlink", "warnings": []}
        with patch.object(sys, "platform", "win32"), patch.object(Path, "symlink_to", side_effect=OSError):
            stage_files(stage, sources, result)
        self.assertEqual(result["mode"], "copy")
        self.assertTrue(result["warnings"])
        for name, path in sources.items():
            self.assertFalse((stage / name).is_symlink())
            self.assertEqual((stage / name).read_bytes(), path.read_bytes())

    def test_unmanaged_target_link_is_backed_up_without_following_it(self):
        external = self.temp / "other"
        put(external / "SKILL.md", "original")
        target = self.temp / "linked"
        self.link(external, target)
        self.one("codex", "--target", target, code=3)
        result = self.one("codex", "--target", target, "--force")
        self.assertEqual(Path(result["backup"]).resolve(), external)
        self.assertFalse(target.is_symlink())
        self.one("codex", "uninstall", "--target", target)
        self.assertEqual((external / "SKILL.md").read_bytes(), b"original")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_symlink_does_not_chmod_source_runner(self):
        runner = self.skill / RUNNER
        runner.chmod(0o644)
        result = self.one("codex", "--mode", "symlink")
        self.assertTrue(result["warnings"])
        self.assertEqual(stat.S_IMODE(runner.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((self.targets["codex"] / RUNNER).stat().st_mode), 0o755)
        self.assertTrue((self.targets["codex"] / "SKILL.md").is_symlink())
        self.one("codex", "verify")

    def test_link_in_isolated_home_cannot_redirect_config_writes(self):
        external = self.temp / "other"
        external.mkdir()
        self.home.mkdir()
        self.link(external, self.home / ".codex")
        self.one("codex", "--write-rules", code=1)
        self.assertFalse(list(external.iterdir()))
        self.assertFalse(self.targets["codex"].exists())

    def test_incomplete_manifest_fails_verification(self):
        self.one("codex")
        path = self.targets["codex"] / MANIFEST
        data = read_json(path)
        data["files"] = []
        put(path, json.dumps(data))
        self.one("codex", "verify", code=4)
        self.one("codex", "uninstall", code=1)
        self.assertTrue((path.parent / "SKILL.md").exists())

    def test_verify_requires_runner_and_shared_modules_on_disk_and_in_manifest(self):
        self.cli("--harness", "all")
        for harness, target in self.targets.items():
            prefix = Path("skills/ccg") if harness == "antigravity" else Path()
            manifest_path = target / MANIFEST
            for script in (RUNNER, *SHARED_MODULES):
                with self.subTest(harness=harness, script=script):
                    name = (prefix / script).as_posix()
                    installed = target / name
                    record = next(item for item in read_json(manifest_path)["files"] if item["path"] == name)
                    self.assertEqual(record["sha256"], hashlib.sha256(installed.read_bytes()).hexdigest())
                    put(installed, "tampered")
                    self.assertIn(name, str(self.one(harness, "verify", code=4)["warnings"]))
                    installed.unlink()
                    self.assertIn(name, str(self.one(harness, "verify", code=4)["warnings"]))
                    self.one(harness)
                    self.one(harness, "verify")

                    manifest = read_json(manifest_path)
                    manifest["files"] = [item for item in manifest["files"] if item["path"] != name]
                    put(manifest_path, json.dumps(manifest))
                    self.assertIn(name, str(self.one(harness, "verify", code=4)["warnings"]))
                    installed.unlink()
                    # Older releases did not include the shared modules.
                    upgraded = self.one(harness)
                    self.assertIn(record, upgraded["files"])
                    self.one(harness, "verify")

            removed = self.one(harness, "uninstall")
            self.assertEqual(removed["backed_up_files"], [])
            self.assertFalse(target.exists())

    def test_uninstall_rejects_unsafe_manifest_before_deleting(self):
        self.one("codex", "--write-rules")
        target = self.targets["codex"]
        sentinel = target.parent / "outside"
        put(sentinel, BEGIN + b"\nkeep\n" + END)
        path = target / MANIFEST
        original = path.read_bytes()
        for bad_path in ("../outside", str(sentinel), "C:/outside", "..\\outside", None):
            data = json.loads(original)
            if bad_path is None:
                data["managed_blocks"][0]["file"] = str(sentinel)
            else:
                data["files"].append({"path": bad_path, "sha256": "0" * 64})
            put(path, json.dumps(data))
            self.one("codex", "uninstall", code=1)
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertIn(BEGIN, sentinel.read_bytes())
            self.assertIn(BEGIN, (self.home / ".codex/AGENTS.md").read_bytes())

    def test_directory_links_cannot_redirect_operations(self):
        self.one("codex")
        target = self.targets["codex"]
        external = self.temp / "external"
        (target / "scripts").rename(external)
        self.link(external, target / "scripts")
        for action, code in (("verify", 4), ("uninstall", 1), ("install", 3)):
            self.one("codex", action, code=code)
            self.assertTrue((external / RUNNER.name).exists())
        put(self.skill / RUNNER, "updated")
        result = self.one("codex", "--force")
        self.assertTrue((Path(result["backup"]) / "scripts").is_symlink())
        self.assertFalse((target / "scripts").is_symlink())
        self.assertEqual((external / RUNNER.name).read_bytes(), b"#!/usr/bin/env python3\n")
        self.assertEqual((target / RUNNER).read_bytes(), b"updated")
        self.one("codex", "verify")

    def test_linked_rules_cannot_redirect_uninstall(self):
        self.one("codex", "--write-rules")
        path = self.home / ".codex/AGENTS.md"
        external = self.temp / "external"
        path.rename(external)
        self.link(external, path)
        self.one("codex", "uninstall", code=1)
        self.assertIn(BEGIN, external.read_bytes())


if __name__ == "__main__":
    unittest.main()
