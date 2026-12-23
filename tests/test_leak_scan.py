"""Black-box checks with synthetic inputs built only in temporary directories."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCANNER = Path(__file__).resolve().parents[1] / "tools/leak_scan.py"


class LeakScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "tree"
        self.root.mkdir()

    def scan(self, *args, roots=None, code=1):
        command = [sys.executable, str(SCANNER), *map(str, roots or [self.root]), *map(str, args)]
        process = subprocess.run(command, cwd=self.temp, text=True, encoding="utf-8",
                                 capture_output=True, timeout=15)
        self.assertEqual(process.returncode, code, (process.stdout, process.stderr))
        self.assertFalse(process.stderr)
        return process.stdout

    def test_every_rule_and_masked_json(self):
        dummy = "z" * 32
        cases = [
            ("unix-home", "/ho" + "me/sample"),
            ("unix-home", "/Use" + "rs/sample"),
            ("windows-home", "C:" + "\\Users" + "\\sample"),
            ("windows-home", "C:" + "\\\\Users" + "\\\\sample"),
            ("loopback-port", "127." + "0.0.1:" + "4321"),
            ("email", "dev" + "@private.invalid"),
            ("email", "dev" + "@sub.example.com"),
            ("sk-key", "sk-" + dummy),
            ("google-key", "AI" + "za" + dummy),
            ("jwt", "ey" + "J" + dummy + "." + dummy + "." + dummy),
            ("pem-private-key", "-----BEGIN " + "PRIVATE KEY-----"),
            ("pem-private-key", "-----BEGIN " + "OPENSSH PRIVATE KEY-----"),
        ]
        cases += [("github-token", "gh" + prefix + "_" + dummy) for prefix in "pousr"]
        cases += [("credential", field + " = " + quote + "z" * 8 + quote)
                  for field in ("api_key", "secret", "token", "password")
                  for quote in ("'", '"')]
        (self.root / "fixture").write_text("\n".join(text for _, text in cases), encoding="utf-8")
        output = self.scan("--json")
        report = json.loads(output)
        self.assertEqual(report["count"], len(cases))
        self.assertEqual(len(report["findings"]), len(cases))
        for line, (rule, value) in enumerate(cases, 1):
            with self.subTest(line=line, rule=rule):
                finding = report["findings"][line - 1]
                self.assertEqual(finding["file"], "fixture")
                self.assertEqual(finding["line"], line)
                self.assertEqual(finding["rule"], rule)
                self.assertIn("***", finding["masked"])
                self.assertNotIn(value, output)
        self.assertNotIn(dummy, output)

    def test_allowlisted_domains_and_clean_exit(self):
        domains = ("users.noreply.github.com", "example.com", "example.org", "EXAMPLE.NET")
        public = ["sample+123@" + domain for domain in domains]
        (self.root / "public.txt").write_text("\n".join(public), encoding="utf-8")
        (self.root / "other.txt").write_text("password" + ' = "short" + "more"\n', encoding="utf-8")
        self.assertEqual(self.scan(code=0), "")
        self.assertEqual(json.loads(self.scan("--json", code=0))["count"], 0)

    def test_deny_literal_file_and_regex_allow_is_per_match(self):
        words = ["dynamic" + suffix for suffix in ("-one", ".two", "[three]", "-four")]
        word_file = self.temp / "list"
        word_file.write_text("\n" + words[3] + "\n", encoding="utf-8")
        (self.root / "data.txt").write_text(" ".join(words), encoding="utf-8")
        args = ["--deny", *words[:2], "--deny", words[2], "--deny-file", word_file]
        output = self.scan(*args)
        self.assertEqual(output.count("data.txt:1:deny"), 4)
        for word in words:
            self.assertNotIn(word, output)
        output = self.scan(*args, "--allow", "one$", "two$", "--allow", "three")
        self.assertEqual(output.count("data.txt:1:deny"), 1)
        self.scan(*args, "--allow", "^dynamic", code=0)

    def test_plain_text_output_never_quotes_the_secret_or_line(self):
        value = "sk-" + "abc" * 12
        (self.root / "file.txt").write_text("ok\ncontext " + value + " end", encoding="utf-8")
        output = self.scan()
        self.assertIn("file.txt:2:sk-key", output)
        self.assertIn("***", output)
        self.assertNotIn(value, output)
        self.assertNotIn("context", output)

    def test_sensitive_filenames_are_redacted(self):
        word = "synthetic" + "Name"
        (self.root / (word + ".txt")).write_text(word, encoding="utf-8")
        output = self.scan("--deny", word)
        self.assertNotIn(word, output)
        self.assertIn(".txt:1:deny", output)

    def test_multiple_files_and_roots_skip_binary_and_internal_directories(self):
        word = "runtime" + "Literal"
        for name in (".ccg", "nested/.git"):
            path = self.root / name
            path.mkdir(parents=True)
            (path / "secret.txt").write_text(word, encoding="utf-8")
        (self.root / "binary").write_bytes(b"\0" + word.encode())
        (self.root / "invalid").write_bytes(b"\xff\xfe" + word.encode())
        self.scan("--deny", word, code=0)
        file = self.temp / "single.txt"
        file.write_text(word, encoding="utf-8")
        (self.root / "nested/file.txt").write_text(word, encoding="utf-8")
        output = self.scan("--deny", word, roots=[self.root, file])
        self.assertEqual(output.count(":1:deny"), 2)
        self.assertIn("nested/file.txt:1:deny", output)
        self.assertIn("single.txt:1:deny", output)

    def test_scanner_and_fixtures_are_clean(self):
        self.scan(roots=[SCANNER, Path(__file__).resolve()], code=0)


if __name__ == "__main__":
    unittest.main()
