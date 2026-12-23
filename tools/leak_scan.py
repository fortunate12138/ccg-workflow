#!/usr/bin/env python3
"""Scan text files for likely leaks without echoing the source lines."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

SKIP = {".git", ".ccg"}
PUBLIC_DOMAINS = {"users.noreply.github.com", "example.com", "example.org", "example.net"}
RULES = {
    "unix-home": re.compile(r"/(?:home|Users)/[\w.][\w.-]*"),
    "windows-home": re.compile(r"(?i)C:\\+Users\\+[\w.][\w.-]*"),
    "loopback-port": re.compile(r"(?<![\d.])127\.0\.0\.1:\d{1,5}\b"),
    "email": re.compile(r"[\w.%+~-]{1,64}@([\w-]+(?:\.[\w-]+)*\.[a-zA-Z]{2,})\b"),
    "sk-key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    "google-key": re.compile(r"AIza[A-Za-z0-9_-]{20,}"),
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    "jwt": re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"),
    "pem-private-key": re.compile(r"-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY-----"),
    "credential": re.compile(
        r"""(?i)\b(?:api_key|secret|token|password)\s*=\s*(?:"[^"]{8,}"|'[^']{8,}')"""
    ),
}


def walk(root):
    if SKIP.intersection(root.parts) or root.is_symlink():
        return
    if root.is_file():
        yield root
        return

    def on_error(error):
        raise error

    for parent, names, files in os.walk(root, onerror=on_error):
        names[:] = sorted(name for name in names if name not in SKIP)
        for name in sorted(files):
            path = Path(parent) / name
            if name not in SKIP and not path.is_symlink() and path.is_file():
                yield path


def matches(line, denied):
    for rule, pattern in RULES.items():
        for match in pattern.finditer(line):
            if rule == "email" and match[1].lower() in PUBLIC_DOMAINS:
                continue
            yield rule, match[0]
    for word in denied:
        if word in line:
            yield "deny", word


def mask(value):
    return value[:2] + "***" + value[-2:] if len(value) >= 8 else "***"


def scan(roots, denied, allowed):
    for root in roots:
        for path in walk(root):
            data = path.read_bytes()
            if b"\0" in data:
                continue
            try:
                lines = data.decode("utf-8-sig").splitlines()
            except UnicodeDecodeError:
                continue
            # Paths may also contain the value being reported.
            if path.is_absolute():
                path = path.relative_to(root if path != root else root.parent)
            label = path.as_posix()
            for _, value in matches(label, denied):
                label = label.replace(value, mask(value))
            for number, line in enumerate(lines, 1):
                for rule, value in matches(line, denied):
                    if any(regex.search(value) for regex in allowed):
                        continue
                    yield {"file": label, "line": number, "rule": rule, "masked": mask(value)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("roots", type=Path, metavar="ROOT", nargs="+")
    parser.add_argument("--deny", action="extend", nargs="+", default=[], metavar="TOKEN")
    parser.add_argument("--deny-file", action="append", type=Path, default=[], metavar="FILE",
                        help="read one additional literal per line")
    parser.add_argument("--allow", action="extend", nargs="+", default=[], metavar="REGEX",
                        help="ignore individual matches satisfying a regular expression")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        denied = set(args.deny)
        for path in args.deny_file:
            denied.update(path.read_text(encoding="utf-8-sig").splitlines())
        denied.discard("")
        allowed = [re.compile(expr) for expr in args.allow]
        findings = list(scan(args.roots, sorted(denied), allowed))
    except (OSError, UnicodeError, re.error) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps({"findings": findings, "count": len(findings)}))
    else:
        for item in findings:
            print("{file}:{line}:{rule} {masked}".format(**item))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
