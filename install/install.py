#!/usr/bin/env python3
"""Install, inspect, verify or remove the CCG workflow using only the stdlib."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
VERSION = "1.5.0"
MANIFEST = ".ccg-install.json"
SKILL = Path("skills/ccg")
RUNNER = SKILL / "scripts/ccg_runner.py"
BEGIN = "<!-- BEGIN ccg-workflow (managed by install.py) -->"
END = "<!-- END ccg-workflow -->"
OWNER = b"<!-- ccg-owner:"
ROOTS = {
    "antigravity": ("ANTIGRAVITY_GEMINI_DIR", ".gemini"),
    "claude-code": ("CLAUDE_CONFIG_DIR", ".claude"),
    "codex": ("CODEX_HOME", ".codex"),
}
RULE_NAMES = {"claude-code": "CLAUDE", "codex": "AGENTS"}
# Default runner path first, followed by equivalent expressions in the snippets.
RULE_RUNNERS = {
    "claude-code": (
        b"$HOME/.claude/skills/ccg/scripts/ccg_runner.py",
        b"${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/ccg}/scripts/ccg_runner.py",
    ),
    "codex": (b"$HOME/.agents/skills/ccg/scripts/ccg_runner.py",),
}


@dataclass(frozen=True)
class Destination:
    harness: str
    root: Path
    target: Path
    home: Path

    @property
    def rules(self):
        if self.harness in RULE_NAMES:
            return self.root / (RULE_NAMES[self.harness] + ".md")

    @property
    def snippet(self):
        if self.rules:
            return SOURCE / "harness" / self.harness / (self.rules.stem + ".snippet.md")

    @property
    def owner_path(self):
        # A final symlink will itself be replaced on a forced install.
        return self.target.parent.resolve() / self.target.name

    @property
    def rules_runner(self):
        # Resolve the installation directory, never a runner symlink to the source.
        target = self.owner_path
        runner = target / RUNNER.relative_to(SKILL)
        home = self.home.resolve()
        if target.is_relative_to(home):
            return b"$HOME/" + runner.relative_to(home).as_posix().encode()
        return runner.as_posix().encode()


def absolute(path):
    # Keep the final component intact. Resolving a link before uninstall could
    # turn the link's destination into the directory we are about to remove.
    return Path(os.path.abspath(Path(path).expanduser()))


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="install",
                        choices=("install", "uninstall", "status", "verify"))
    parser.add_argument("--harness", choices=["auto", *ROOTS, "all"], default="auto")
    parser.add_argument("--target", metavar="DIR", type=absolute,
                        help="override the target for a single harness")
    parser.add_argument("--home", metavar="DIR", type=absolute,
                        help="use this home and ignore harness environment variables")
    parser.add_argument("--codex-skills-dir", default="agents", metavar="agents|legacy|DIR")
    parser.add_argument("--write-rules", action="store_true",
                        help="manage a marked block in CLAUDE.md or AGENTS.md")
    parser.add_argument("--mode", choices=("copy", "symlink"), default="copy")
    parser.add_argument("--dry-run", action="store_true", help="plan without writing files")
    parser.add_argument("--force", action="store_true", help="允许替换未托管的目标或冲突文件")
    parser.add_argument("--no-backup", action="store_true", help="skip the backup with --force")
    parser.add_argument("--yes", "-y", action="store_true", help="accept noninteractive defaults")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    home = args.home or Path.home()
    destinations = []
    for harness, (variable, folder) in ROOTS.items():
        if args.harness not in ("auto", "all", harness):
            continue
        override = None if args.home else os.environ.get(variable)
        root = absolute(override) if override else home / folder
        if args.harness == "auto" and not root.is_dir():
            continue
        if args.target:
            target = args.target
        elif harness == "antigravity":
            target = root / "config/plugins/ccg-workflow"
        elif harness == "claude-code" or args.codex_skills_dir == "legacy":
            target = root / "skills/ccg"
        elif args.codex_skills_dir == "agents":
            target = home / ".agents/skills/ccg"
        else:
            target = absolute(args.codex_skills_dir) / "ccg"
        destinations.append(Destination(harness, root, target, home))
    if args.target and len(destinations) != 1:
        parser.error("--target requires exactly one resolved harness")
    return args, destinations


def is_link(path):
    # Directory junctions are traversable even on Python versions without
    # Path.is_junction(). Treat Windows reparse points as links as well.
    if os.name != "nt":
        return path.is_symlink()
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except FileNotFoundError:
        return False


def plugin_warnings(dest):
    try:
        if dest.harness == "codex":
            config = dest.root / "config.toml"
            if config.is_file() and not is_link(config):
                text = config.read_text(encoding="utf-8-sig")
                markets = re.findall(r'(?m)^\s*\[\s*plugins\s*\.\s*"ccg-workflow@([^"\r\n]+)"\s*\]', text)
                if any(name != "ccg-workflow" for name in markets):
                    return ["Another marketplace provides ccg-workflow in config.toml."]
        elif dest.harness == "claude-code":
            plugins = dest.root / "plugins"
            if plugins.is_dir() and not is_link(plugins):
                for directory, names, _ in os.walk(plugins):
                    if "ccg-workflow" in names:
                        return ["Claude Code plugin ccg-workflow and the personal skill "
                                "can create two /ccg entries."]
                    names[:] = [n for n in names if not is_link(Path(directory) / n)]
    except (OSError, UnicodeError):
        return ["Could not check for other ccg-workflow plugins."]
    return []


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def required_files(harness, *, legacy=False):
    names = {"SKILL.md"}
    if not legacy:
        names.add(RUNNER.relative_to(SKILL).as_posix())
    if harness == "antigravity":
        return {"plugin.json"} | {(SKILL / name).as_posix() for name in names}
    return names


def plugin_version():
    for name in sorted(required_files("antigravity")):
        path = checked_path(SOURCE, name)
        if not path.is_file() or is_link(path):
            raise ValueError(f"Missing or invalid required file: {path}")
    plugin = json.loads((SOURCE / "plugin.json").read_text(encoding="utf-8-sig"))
    if not isinstance(plugin, dict) or not isinstance(plugin.get("version"), str):
        raise ValueError("Missing plugin.json version")
    return plugin["version"]


def payload(harness):
    """Map portable manifest paths to files from the allowlisted source tree."""
    files = {}
    if harness == "antigravity":
        base = SOURCE
        folders = ["assets", "rules", "skills", "docs", "examples"]
        top = [SOURCE / name for name in ("plugin.json", "CHANGELOG.md", "SECURITY.md")]
        for path in [*top, *SOURCE.glob("README*.md")]:
            if path.is_file() and not is_link(path):
                files[path.name] = path
    else:
        base = SOURCE / SKILL
        folders = ["."]

    def on_error(error):
        raise error

    for folder in folders:
        root = base / folder
        if not root.is_dir() or is_link(root):
            continue
        for directory, names, filenames in os.walk(root, onerror=on_error):
            parent = Path(directory)
            names[:] = [n for n in names if n != "__pycache__" and not is_link(parent / n)]
            for name in filenames:
                path = parent / name
                if not name.endswith(".pyc") and not is_link(path) and path.is_file():
                    files[path.relative_to(base).as_posix()] = path
    license_file = SOURCE / "LICENSE"
    if license_file.is_file() and not is_link(license_file):
        files["LICENSE"] = license_file
    return dict(sorted(files.items()))


def blocking_parent(target, path):
    """Stop at the first obstruction so we never inspect a link's children."""
    parent = target
    for part in path.relative_to(target).parts[:-1]:
        parent /= part
        if is_link(parent) or (parent.exists() and not parent.is_dir()):
            return parent.relative_to(target).as_posix()
    return None


def checked_path(target, name, check_parents=True):
    """Never follow parent links or accept paths relative to a different drive."""
    if (not isinstance(name, str) or "\\" in name or ":" in name or "\0" in name
            or name.casefold() == MANIFEST or any(part in ("", ".", "..") for part in name.split("/"))):
        raise ValueError("Unsafe file path in installation")
    path = target / name
    if check_parents and (is_link(target) or blocking_parent(target, path)):
        raise ValueError(f"{target} 中存在不安全的父目录。")
    return path


def managed_block(dest):
    return {"file": str(dest.rules), "begin": BEGIN, "end": END}


def read_manifest(dest, *, upgrading=False):
    path = dest.target / MANIFEST
    if is_link(dest.target):
        raise ValueError("Refusing to follow a linked target")
    if not dest.target.is_dir():
        return None
    if is_link(path):
        raise ValueError("Refusing to follow a linked manifest")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("harness") != dest.harness
            or data.get("mode") not in ("copy", "symlink")
            or not isinstance(data.get("source"), str)
            or not isinstance(data.get("files"), list)):
        raise ValueError("Invalid installation manifest or wrong harness")
    names = set()
    for item in data["files"]:
        if (not isinstance(item, dict) or not isinstance(item.get("sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            raise ValueError("Invalid file entry in installation manifest")
        # Upgrades inspect parents against the incoming paths before any writes.
        checked_path(dest.target, item.get("path"), check_parents=not upgrading)
        names.add(item["path"])
    # Older installations without a runner can still be upgraded or removed.
    required = required_files(dest.harness, legacy=True)
    if not required <= names or len(names) != len(data["files"]):
        raise ValueError("Missing or duplicate files in installation manifest")
    # Only the rule file computed from the current harness is writable outside
    # the target. Never take its path or delimiters on trust from a manifest.
    blocks = data.get("managed_blocks")
    if blocks != [] and (not dest.rules or blocks != [managed_block(dest)]):
        raise ValueError("Unexpected managed rules path or markers. Check --home.")
    return data


def block_owner(data):
    """Validate the markers and read ownership only inside the managed block."""
    begin, end = BEGIN.encode(), END.encode()
    if begin not in data and end not in data:
        return None
    if data.count(begin) != 1 or data.count(end) != 1 or data.index(begin) > data.index(end):
        raise ValueError("Ambiguous managed rule markers. Rules file left unchanged.")
    body = data[data.index(begin) + len(begin):data.index(end)]
    if OWNER not in body:
        return None  # Legacy block.
    lines = [line.strip() for line in body.splitlines() if line.strip().startswith(OWNER)]
    if len(lines) != 1 or not lines[0].endswith(b"-->"):
        raise ValueError("规则块中的 ccg-owner 标记不明确，已保留原文件。")
    name = lines[0].removeprefix(OWNER).lstrip().removesuffix(b"-->").removesuffix(b" ")
    owner = Path(name.decode("utf-8"))
    if not owner.is_absolute():
        raise ValueError("规则块中的 ccg-owner 必须是绝对路径。")
    return owner


def edit_block(data, snippet, owner):
    """Edit only the marker-delimited bytes, retaining existing line endings."""
    begin, end = BEGIN.encode(), END.encode()
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    if snippet is not None:
        body = snippet.replace(b"\r\n", b"\n").strip(b"\n").replace(b"\n", newline)
        if begin in body or end in body or OWNER in body:
            raise ValueError("Unexpected managed block markers in rules snippet")
        name = str(owner).encode("utf-8")
        if b"\n" in name or b"\r" in name or b"-->" in name:
            raise ValueError("安装路径无法安全写入 ccg-owner 标记。")
        block = newline.join((begin, OWNER + b" " + name + b" -->", body, end))
    if begin not in data and end not in data:
        if snippet is None:
            return data
        # If the last user line is unterminated, put the separator before
        # the block instead of after it so removal can restore that line.
        if data and not data.endswith(b"\n"):
            return data + newline + block
        return data + block + newline
    prefix, suffix = data.split(begin)[0], data.split(end)[1]
    if snippet is not None:
        return prefix + block + suffix
    if suffix.startswith(b"\r\n"):
        suffix = suffix[2:]
    elif suffix.startswith(b"\n"):
        suffix = suffix[1:]
    elif not suffix and prefix.endswith(newline):
        prefix = prefix[:-len(newline)]
    return prefix + suffix


def plan_rules(dest, result, *, uninstall=False, force=False):
    path = dest.rules
    if not path:
        return None
    if uninstall:
        if not result["managed_blocks"]:
            return None
        snippet = None
    else:
        if not dest.snippet.is_file() or is_link(dest.snippet):
            result["warnings"].append(f"Missing rules snippet: {dest.snippet}")
            return None
        snippet = dest.snippet.read_bytes()
        runner = dest.rules_runner
        defaults = RULE_RUNNERS[dest.harness]
        # Keep Claude's plugin-aware fallback intact for the default install.
        if runner != defaults[0]:
            for default in defaults:
                snippet = snippet.replace(default, runner)
    if is_link(path):
        raise ValueError(f"Refusing to edit linked rules file: {path}")
    original = path.read_bytes() if path.exists() else b""
    owner = block_owner(original)
    target = dest.owner_path
    if owner is not None and owner != target:
        if uninstall:
            result["warnings"].append(f"{path} 的规则块归另一处安装 {owner} 所有，已保留。")
            return None
        if not force and (owner / MANIFEST).is_file():
            result["status"] = "conflict"
            result["warnings"].append(f"{path} 的规则块归另一处安装 {owner} 所有。使用 --force 可接管。")
            return None
    updated = edit_block(original, snippet, target)
    if not uninstall:
        result["managed_blocks"] = [managed_block(dest)]
        result["rules_snippet_path"] = None
    return updated if original != updated else None


def write_rules(dest, data):
    if data is None:
        return
    path = dest.rules
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        replacement = Path(temp) / path.name
        replacement.write_bytes(data)
        if path.exists():
            shutil.copymode(path, replacement)
        replacement.replace(path)


def remove_files(target, entries):
    """Unlink only listed leaves, then prune just their empty parent directories."""
    directories = set()
    for item in entries:
        path = checked_path(target, item["path"])
        path.unlink(missing_ok=True)
        for parent in path.parents:
            if parent == target:
                break
            directories.add(parent)
    for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def stage_files(stage, sources, result):
    for name, source in sources.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        runner = os.name == "posix" and source == SOURCE / RUNNER
        if result["mode"] == "symlink":
            if runner and stat.S_IMODE(source.stat().st_mode) != 0o755:
                result["warnings"].append("Copying the runner to set 0755 without chmod on the source.")
            else:
                try:
                    path.symlink_to(source)
                    continue
                except (OSError, NotImplementedError):
                    if sys.platform != "win32":
                        raise
                    result["mode"] = "copy"
                    result["warnings"].append("Windows symlinks unavailable. Falling back to copy.")
                    for link in stage.rglob("*"):
                        if link.is_symlink():
                            link.unlink()
                    return stage_files(stage, sources, result)
        shutil.copy2(source, path)
        if runner:
            path.chmod(0o755)


def file_records(sources, stage=None):
    return [{"path": name, "sha256": digest(stage / name if stage else path)}
            for name, path in sources.items()]


def swap_entry(staged, target, saved):
    """Keep the original entry recoverable until the swap succeeds."""
    target.rename(saved)
    try:
        staged.rename(target)
    except OSError:
        saved.rename(target)
        raise


def install(args, dest, result, previous):
    target = dest.target
    version = plugin_version()
    unmanaged = previous is None and (is_link(target) or target.exists())
    if unmanaged and not args.force:
        result["status"] = "conflict"
        result["warnings"].append("Unmanaged target exists. Use --force to replace it.")
        return 3

    sources = payload(dest.harness)
    missing = required_files(dest.harness).difference(sources)
    if missing:
        raise ValueError("安装内容缺少必需文件 " + ", ".join(sorted(missing)))

    merge = previous is not None or (args.no_backup and not is_link(target) and target.is_dir())
    installed = previous["files"] if previous else []
    managed = {item["path"] for item in installed}
    obsolete = [item for item in installed if item["path"] not in sources]
    blocked = set()
    conflicts = set()
    for name in sources:
        path = checked_path(target, name, check_parents=False)
        if not merge:
            continue
        parent = blocking_parent(target, path)
        if parent:
            # An old managed leaf becoming a directory is removed below.
            if parent not in managed:
                blocked.add(parent)
        elif name not in managed and (is_link(path) or path.exists()):
            conflicts.add(name)
    conflicts.update(blocked)
    if conflicts and not args.force:
        result["status"] = "conflict"
        result["warnings"].append("以下路径与未托管文件冲突。使用 --force 可备份后替换。")
        result["warnings"].extend(sorted(conflicts))
        return 3
    for item in obsolete:
        parent = blocking_parent(target, target / item["path"])
        if parent and parent not in blocked:
            raise ValueError(f"{target} 中的父目录 {parent} 不安全。")
    if (unmanaged or conflicts) and not args.no_backup:
        backup = target.with_name(target.name + datetime.now().strftime(".bak-%Y%m%d-%H%M%S"))
        if backup.exists() or is_link(backup):
            raise ValueError(f"Backup already exists: {backup}")
        result["backup"] = str(backup)

    rules = plan_rules(dest, result, force=args.force) if args.write_rules else None
    if result["status"] == "conflict":
        return 3
    if args.dry_run:
        result["files"] = file_records(sources)
        result["status"] = "planned"
        return 0

    if not args.target:
        dest.root.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "payload"
        stage.mkdir()
        stage_files(stage, sources, result)
        result["files"] = file_records(sources, stage)
        manifest = {
            "installer_version": VERSION,
            "plugin_version": version,
            "harness": dest.harness,
            "mode": result["mode"],
            "source": str(SOURCE),
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "files": result["files"],
            "managed_blocks": result["managed_blocks"],
        }
        (stage / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if unmanaged and not merge:
            saved = Path(result["backup"]) if result["backup"] else Path(temp) / "original"
            swap_entry(stage, target, saved)
        elif not merge:
            stage.rename(target)
        else:
            # Retain unrelated files on updates. Replacing individual leaves
            # also avoids following old symlinks on a switch back to copy.
            if result["backup"]:
                backup = Path(temp) / "backup"
                shutil.copytree(target, backup, symlinks=True)
                backup.rename(result["backup"])
            # Move the obstruction itself, never the contents of a linked directory.
            for index, name in enumerate(sorted(blocked)):
                (target / name).rename(Path(temp) / f"parent-{index}")
            remove_files(target, obsolete)
            for index, name in enumerate([*sources, MANIFEST]):
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if name in conflicts and (is_link(path) or path.is_dir()):
                    # A file cannot directly replace a directory or a Windows directory link.
                    swap_entry(stage / name, path, Path(temp) / f"conflict-{index}")
                else:
                    (stage / name).replace(path)
    write_rules(dest, rules)
    result["status"] = "installed"
    return 0


def rules_runner_matches(dest, data):
    body = data.split(BEGIN.encode(), 1)[1].split(END.encode(), 1)[0]
    prefix = b"${CCG_RUNNER:-"
    if prefix not in body:
        return True  # Older snippets may have no runner override.
    runner = dest.rules_runner
    defaults = RULE_RUNNERS[dest.harness]
    expected = defaults if runner == defaults[0] else (runner,)
    return any(prefix + path + b"}" in body for path in expected)


def verify(dest, manifest, result):
    failed = sorted(required_files(dest.harness).difference(item["path"] for item in manifest["files"]))
    for item in manifest["files"]:
        name = item["path"]
        path = checked_path(dest.target, name)
        if is_link(path):
            base = Path(manifest["source"])
            if dest.harness != "antigravity" and name != "LICENSE":
                base /= SKILL
            if manifest["mode"] != "symlink" or path.resolve() != (base / name).resolve():
                failed.append(name)
                continue
        if not path.is_file() or digest(path) != item["sha256"]:
            failed.append(name)
    if manifest["managed_blocks"]:
        path = dest.rules
        if is_link(path) or not path.is_file():
            failed.append(path.name)
        else:
            data = path.read_bytes()
            if (BEGIN.encode() not in data or block_owner(data) not in (None, dest.owner_path)
                    or not rules_runner_matches(dest, data)):
                failed.append(path.name)
    result["warnings"].extend(f"Verification failed: {name}" for name in failed)
    result["status"] = "verify-failed" if failed else "verified"
    return 4 if failed else 0


def run(args, dest, result):
    target = dest.target
    if args.home:
        # A link inside an isolated home must not redirect config reads,
        # managed rules or default skill directories into the real home.
        for parent in (dest.root, target.parent):
            if parent.is_relative_to(args.home) and not parent.resolve().is_relative_to(args.home.resolve()):
                raise ValueError(f"Directory link escapes --home: {parent}")
    result["warnings"].extend(plugin_warnings(dest))
    resolved = target.resolve()
    if resolved in (SOURCE, SOURCE / SKILL):
        plugin_version()
        result["status"] = "in-place"
        return 0
    if resolved in (SOURCE / SKILL).parents or resolved.is_relative_to(SOURCE / SKILL):
        raise ValueError("Target would overwrite the installer source")
    if args.action == "install" and is_link(target):
        # A target link is an unmanaged entry, even if it points at an
        # installation. With --force move the link itself, never its contents.
        return install(args, dest, result, None)
    previous = read_manifest(dest, upgrading=args.action == "install")
    if previous:
        result["managed_blocks"] = previous["managed_blocks"]
        if args.action != "install":
            result.update(mode=previous["mode"], files=previous["files"])
    if args.action == "install":
        return install(args, dest, result, previous)
    if not previous:
        result["status"] = "not-installed"
        return 4 if args.action == "verify" else 0
    if args.action == "verify":
        return verify(dest, previous, result)
    if args.action == "uninstall":
        rules = plan_rules(dest, result, uninstall=True)
        if not args.dry_run:
            write_rules(dest, rules)
            remove_files(target, previous["files"])
            (target / MANIFEST).unlink()
            if not any(target.iterdir()):
                target.rmdir()
        result["status"] = "planned" if args.dry_run else "uninstalled"
    else:
        result["status"] = "installed"
    return 0


def main(argv=None):
    args, destinations = parse_args(argv)
    results = []
    code = 0
    for dest in destinations:
        result = {
            "harness": dest.harness, "target": str(dest.target), "mode": args.mode,
            "status": "error", "files": [], "backup": None, "managed_blocks": [],
            "rules_snippet_path": str(dest.snippet) if dest.snippet else None,
            "warnings": [],
        }
        try:
            outcome = run(args, dest, result)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            result["warnings"].append(str(exc))
            outcome = 4 if args.action == "verify" else 1
            if outcome == 4:
                result["status"] = "verify-failed"
        code = max(code, outcome)
        results.append(result)
    if args.json:
        print(json.dumps({"action": args.action, "dry_run": args.dry_run, "results": results}))
    else:
        if not results:
            print("No existing harness configuration found. Select a harness or use --harness all.")
        for result in results:
            print(f"{result['harness']}: {result['status']} {result['target']} ({result['mode']})")
            if result["backup"]:
                print("Backup:", result["backup"])
            if result["rules_snippet_path"]:
                print("Rules snippet:", result["rules_snippet_path"])
            for warning in result["warnings"]:
                print("Warning:", warning, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
