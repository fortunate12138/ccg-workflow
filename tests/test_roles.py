from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "ccg" / "scripts"))
import ccg_roles as roles


def _codex(model: str, effort: str, scope: list[str]) -> dict:
    return {"engine": "codex-cli", "model": model, "effort": effort, "scope": scope}


class RoleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.implementation = _codex("gpt-6.2-sol", "high", ["src/**", "tests/**"])
        self.review = _codex("gpt-6.3-astra", "medium", ["All uncommitted changes"])
        self.required = roles.reset_role_assignments_for_init(None, role_policy="required")
        self.assigned, warnings = roles.merge_role_assignments(self.required, {
            "implementation": self.implementation, "review": self.review,
        })
        self.assertEqual(warnings, [])

    def test_role_names_and_policies(self) -> None:
        self.assertEqual(roles.VALID_BASE_ROLES, ("planning", "implementation", "review", "docs"))
        self.assertEqual(roles.VALID_ROLE_POLICIES, ("required", "optional"))
        for name in (*roles.VALID_BASE_ROLES, "implementation.api_2", "docs.ui-copy", "review.0"):
            self.assertEqual(roles.validate_role_name(name), name)
        for name in ("engine", "implementationish", "implementation.", "planning.a.b", "docs.Upper", " review"):
            with self.subTest(name=name), self.assertRaises(roles.RoleValidationError) as raised:
                roles.validate_role_name(name)
            self.assertEqual(raised.exception.to_dict(), {
                "exit_code": 2, "error": "invalid_role_name", "role": name,
            })
        with self.assertRaises(roles.RoleValidationError) as raised:
            roles.reset_role_assignments_for_init(None, role_policy="auto")
        self.assertEqual(raised.exception.code, "invalid_role_policy")

    def test_validate_engines_efforts_and_models(self) -> None:
        self.assertEqual(roles.VALID_ENGINES, ("codex-cli", "claude-cli", "swarm", "gemini-api", "host"))
        expected_efforts = {
            "codex-cli": ("low", "medium", "high", "xhigh", "max", "ultra"),
            "claude-cli": ("low", "medium", "high", "max"),
            "swarm": None, "gemini-api": None, "host": None,
        }
        self.assertEqual(roles.ENGINE_EFFORTS, expected_efforts)
        for engine, efforts in expected_efforts.items():
            base = {"engine": engine, "model": "example-model", "scope": "Read the proposal"}
            for effort in efforts or (None,):
                with self.subTest(engine=engine, effort=effort):
                    spec, warnings = roles.validate_role_assignment(
                        "planning", {**base, "effort": effort}, external_gemini_authorized=True,
                    )
                    self.assertEqual(spec, {**base, "effort": effort, "scope": ["Read the proposal"]})
                    self.assertEqual(warnings, [])
            for invalid in (("extreme", None) if efforts else ("low", "none")):
                with self.subTest(engine=engine, invalid=invalid):
                    with self.assertRaises(roles.RoleValidationError) as raised:
                        roles.validate_role_assignment("review", {**base, "effort": invalid})
                    self.assertEqual(raised.exception.code, "invalid_effort")
                    self.assertEqual(raised.exception.details["engine"], engine)
        with self.assertRaises(roles.RoleValidationError) as raised:
            roles.validate_role_assignment("review", {**self.review, "engine": "other"})
        self.assertEqual(raised.exception.code, "invalid_engine")
        for value in ("", "two words", None):
            with self.subTest(model=value), self.assertRaises(roles.RoleValidationError) as raised:
                roles.validate_role_assignment("review", {**self.review, "model": value})
            self.assertEqual(raised.exception.code, "invalid_model")

    def test_codex_unknown_model_warns_and_external_gemini_requires_authorization(self) -> None:
        normalized, warnings = roles.validate_role_assignment(
            "implementation", self.implementation, known_codex_models={"gpt-6.3-astra"},
        )
        self.assertEqual(normalized, self.implementation)
        self.assertEqual(len(warnings), 1)
        self.assertIn("gpt-6.2-sol", warnings[0])
        _, warnings = roles.validate_role_assignment("review", self.review, known_codex_models={"gpt-6.3-astra"})
        self.assertEqual(warnings, [])
        gemini = {"engine": "gemini-api", "model": "gemini-example", "effort": None}
        with self.assertRaises(roles.RoleValidationError) as raised:
            roles.validate_role_assignment("review", gemini, external_gemini_authorized=False)
        self.assertEqual(raised.exception.code, "external_gemini_unauthorized")
        for authorization in (True, None):
            spec, _ = roles.validate_role_assignment("review", gemini, external_gemini_authorized=authorization)
            self.assertEqual(spec, {**gemini, "scope": []})
        selected, _ = roles.merge_role_assignments(
            self.assigned, {"review": gemini}, external_gemini_authorized=True,
        )
        with self.assertRaises(roles.RoleValidationError) as raised:
            roles.merge_role_assignments(selected, {}, external_gemini_authorized=False)
        self.assertEqual(raised.exception.code, "external_gemini_unauthorized")

    def test_write_scope_normalizes_and_rejects_invalid_paths(self) -> None:
        normalized, _ = roles.validate_role_assignment(
            "implementation.backend", _codex("model-id", "high", ["./src\\api\\**", "docs//", "a file.md"]),
        )
        self.assertEqual(normalized["scope"], ["src/api/**", "docs/", "a file.md"])
        for scope in (None, [], "src", [" "], [1], ["../src"], ["src/../tests"], ["/root"], ["C:\\src"], ["\\\\server\\src"]):
            with self.subTest(scope=scope), self.assertRaises(roles.RoleValidationError) as raised:
                roles.validate_role_assignment("docs.handbook", _codex("model-id", "high", scope))
            self.assertEqual(raised.exception.code, "invalid_write_scope")

    def test_write_scope_overlap_checks_all_roles_and_glob_intersections(self) -> None:
        pairs = [
            ("src/**", "src/foo.py"),
            ("docs/", "docs/README.md"),
            ("src", "src/nested/file.py"),
            ("src/file.py", "src/file.py"),
            ("**", "docs/README.md"),
            ("*", "README.md"),
            ("src/*", "src/file.py"),
            ("src/**/*_test.py", "src/test_*.py"),
            ("src/**/test[ab].py", "src/test[b-d].py"),
            ("lib/*-test/", "lib/api-test/src/file.py"),
            ("a/[a-f]?.txt", "a/[!a-e]x.txt"),
            (".", "src/**"),
        ]
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                with self.assertRaises(roles.RoleValidationError) as raised:
                    roles.check_write_scope_overlaps({
                        "implementation.api": {"scope": [left]}, "docs.guide": {"scope": [right]},
                    })
                self.assertEqual(raised.exception.code, "overlapping_write_scope")
                self.assertEqual(raised.exception.details["overlaps"], [
                    {"roles": ["implementation.api", "docs.guide"], "scopes": [left, right]},
                ])
        for left, right in [
            ("src/**", "tests/**"), ("src", "src2/main.py"),
            ("src/*", "src/deep/main.py"), ("src/*.py", "src/*.ts"),
            ("src/[a-c].py", "src/[d-z].py"), ("src/[!a-c].py", "src/[a-c].py"),
        ]:
            with self.subTest(left=left, right=right):
                self.assertEqual(roles.check_write_scope_overlaps({
                    "implementation.api": {"scope": [left]}, "implementation.ui": {"scope": [right]},
                    "review": {"scope": ["**"]},
                }), [])

    def test_merge_lifecycle_and_markdown(self) -> None:
        updated, warnings = roles.merge_role_assignments(
            self.assigned, {"docs": _codex("docs-model", "low", ["docs/"])}, source="followup",
            known_codex_models={"gpt-6.2-sol", "gpt-6.3-astra"},
        )
        self.assertEqual(len(warnings), 1)
        self.assertEqual(updated["role_assignments"]["implementation"], self.implementation)
        self.assertNotIn("docs", self.assigned["role_assignments"])
        meta = updated["role_assignment_meta"]
        self.assertEqual(meta["revision"], 2)
        self.assertEqual(meta["source"], "followup")
        datetime.fromisoformat(meta["decided_at"])
        markdown = roles.format_roles_markdown(updated["role_assignments"], meta)
        for text in ("revision 2", "followup", "implementation", "gpt-6.2-sol", "high", "docs/"):
            self.assertIn(text, markdown)
        with self.assertRaises(roles.RoleValidationError) as raised:
            roles.merge_role_assignments(updated, {"docs.notes": _codex("model-id", "high", ["docs/README.md"])})
        self.assertEqual(raised.exception.code, "overlapping_write_scope")
        self.assertEqual(updated["role_assignment_meta"]["revision"], 2)
        self.assertNotIn("docs.notes", updated["role_assignments"])

        reset = roles.reset_role_assignments_for_init(updated, role_policy="optional")
        self.assertEqual(reset["schema_version"], 2)
        self.assertEqual(reset["role_policy"], "optional")
        self.assertEqual(reset["role_assignments"], {})
        self.assertEqual(reset["role_assignment_meta"], {
            "revision": 0, "source": None, "decided_at": None, "previous": updated["role_assignments"],
        })
        reset["role_assignment_meta"]["previous"]["review"]["scope"].clear()
        self.assertEqual(updated["role_assignments"]["review"], self.review)
        self.assertEqual(roles.resolve_execution_binding("codex-exec", reset, fallback_model="fresh")["requested_model"],
                         "fresh")

    def test_exact_assigned_bindings_outrank_fallback_and_allow_matching_flags(self) -> None:
        for command, role, spec in [
            ("codex-exec", "implementation", self.implementation),
            ("codex-review", "review", self.review),
        ]:
            for flags in ({}, {"cli_model": spec["model"], "cli_effort": spec["effort"]}):
                with self.subTest(command=command, flags=flags):
                    binding = roles.resolve_execution_binding(
                        command, self.assigned, fallback_model="fallback", fallback_effort="low", **flags,
                    )
                    self.assertEqual(binding, {
                        "role": role, "engine": "codex-cli", "requested_model": spec["model"],
                        "requested_effort": spec["effort"], "model_source": "user_decision",
                        "assignment_revision": 1, "scope": spec["scope"],
                    })
                    binding["scope"].clear()
                    self.assertEqual(self.assigned["role_assignments"][role]["scope"], spec["scope"])
        source = self.assigned["role_assignments"]["implementation"]
        self.assigned.setdefault("subtasks", {})["example"] = {
            "status": "fallback_pending", "effective_engine": "host", "effective_model": "other-model",
        }
        self.assertEqual(roles.resolve_execution_binding("codex-exec", self.assigned)["requested_model"], source["model"])
        self.assertEqual(source, self.implementation)

    def test_dispatch_conflict_payloads_and_engine_command_mappings(self) -> None:
        self.assertEqual(roles.COMMAND_ENGINE_MAP, {
            "codex-exec": "codex-cli", "codex-review": "codex-cli", "claude-exec": "claude-cli",
            "gemini-exec": "gemini-api", "gemini-review": "gemini-api",
        })
        self.assertEqual(roles.DEFAULT_COMMAND_ROLE, {
            "codex-exec": "implementation", "codex-review": "review", "gemini-review": "review",
        })
        for flags in ({"cli_model": "different"}, {"cli_effort": "low"}, {"cli_model": ""}):
            with self.subTest(flags=flags), self.assertRaises(roles.RoleAssignmentConflictError) as raised:
                roles.resolve_execution_binding("codex-exec", self.assigned, **flags)
            details = raised.exception.to_dict()
            self.assertEqual(details["error"], "role_assignment_conflict")
            self.assertEqual(details["exit_code"], 2)
            self.assertFalse(details["started"])
            self.assertEqual(details["expected_model"], "gpt-6.2-sol")
            self.assertEqual(details["expected_effort"], "high")
        with self.assertRaises(roles.RoleAssignmentConflictError) as raised:
            roles.resolve_execution_binding("gemini-review", self.assigned, cli_model="different")
        self.assertEqual(raised.exception.code, "role_engine_mismatch")
        self.assertEqual(raised.exception.details["expected_engine"], "codex-cli")
        self.assertEqual(raised.exception.details["expected_commands"], ["codex-exec", "codex-review"])

    def test_required_policy_and_exact_subroles(self) -> None:
        for command, explicit_role, missing in [
            ("codex-exec", "implementation.backend", "implementation.backend"),
            ("claude-exec", None, None), ("gemini-exec", None, None),
            ("codex-review", "review.secondary", "review.secondary"),
        ]:
            with self.subTest(command=command, explicit_role=explicit_role):
                self.assertEqual(roles.resolve_role_for_command(command, explicit_role, self.assigned), missing)
                with self.assertRaises(roles.RoleAssignmentRequiredError) as raised:
                    roles.resolve_execution_binding(command, self.assigned, explicit_role=explicit_role)
                self.assertEqual(raised.exception.to_dict(), {
                    "exit_code": 43, "action": "ASK_ROLE_ASSIGNMENTS", "started": False,
                    "role": missing, "missing_role": missing, "command": command,
                })
        with self.assertRaises(roles.RoleAssignmentRequiredError) as raised:
            roles.resolve_execution_binding("codex-exec", self.required, cli_model="selected")
        self.assertEqual(raised.exception.missing_role, "implementation")
        self.assertEqual(self.required["role_assignments"], {})
        assignments, _ = roles.merge_role_assignments(self.assigned, {
            "implementation.backend": _codex("backend-model", "xhigh", ["backend/"]),
            "planning": {"engine": "claude-cli", "model": "opus", "effort": "max", "scope": "Draft plan"},
        })
        self.assertEqual(roles.resolve_execution_binding(
            "codex-exec", assignments, explicit_role="implementation.backend",
        )["requested_model"], "backend-model")
        self.assertEqual(roles.resolve_execution_binding(
            "claude-exec", assignments, explicit_role="planning",
        )["requested_effort"], "max")

    def test_optional_and_no_state_preserve_cli_and_fallback_order(self) -> None:
        for current in (None, {}, {"role_policy": "optional", "role_assignments": {"implementation": self.implementation}}):
            with self.subTest(state=current):
                kwargs = {
                    "explicit_role": "implementation.missing", "fallback_model": "configured",
                    "fallback_effort": "medium", "fallback_source": "config_toml",
                }
                self.assertEqual(roles.resolve_execution_binding("codex-exec", current, **kwargs), {
                    "role": "implementation.missing", "engine": "codex-cli", "requested_model": "configured",
                    "requested_effort": "medium", "model_source": "config_toml", "assignment_revision": None, "scope": [],
                })
                binding = roles.resolve_execution_binding("codex-exec", current, cli_model="flag", **kwargs)
                self.assertEqual(binding["requested_model"], "flag")
                self.assertEqual(binding["model_source"], "cli_flag")
                binding = roles.resolve_execution_binding("codex-exec", current, cli_effort="high", **kwargs)
                self.assertEqual(binding["requested_effort"], "high")
                self.assertEqual(binding["model_source"], "config_toml")
        self.assertEqual(roles.resolve_execution_binding("gemini-exec", None, fallback_source="env")["model_source"],
                         "env")
        self.assertIsNone(roles.resolve_execution_binding("claude-exec", None)["role"])
        self.assertEqual(roles.resolve_execution_binding("gemini-review", None)["role"], "review")

    def test_scope_drift_reports_original_paths_and_matches_glob_depth(self) -> None:
        changed = [
            "src\\api.py", "./src/nested/api.py", "docs/README.md", "assets/logo1.png",
            "assets/nested/logo1.png", "scripts/example.py", "src-extra/main.py", "README.md",
            "../outside.txt",
        ]
        expected = ["assets/nested/logo1.png", "src-extra/main.py", "../outside.txt"]
        self.assertEqual(roles.find_out_of_scope_changes(
            changed, ["src/**", "docs/", "assets/logo?.png", "scripts", "README.md"],
        ), expected)
        self.assertEqual(roles.find_out_of_scope_changes(changed, []), changed)
        self.assertEqual(roles.find_out_of_scope_changes(["test.py", "src/test.py"], ["**/test.py"]), [])
        self.assertEqual(roles.find_out_of_scope_changes(["top", "nested/top"], ["."]), [])

    def test_classify_model_and_effort_errors(self) -> None:
        for text in [
            "MODEL NOT FOUND", "The model `model.id` does not exist", "invalid model name",
            "Unsupported reasoning effort", "Invalid effort: top", "model_not_found", "No such model",
            "The reasoning effort target is not supported", "invalid value 'top' for 'model_reasoning_effort'",
        ]:
            with self.subTest(text=text):
                self.assertTrue(roles.classify_model_or_effort_error(text))
        for text in [
            "Rate limit exceeded for this model", "429 too many requests", "model context length exceeded",
            "the file does not exist", "invalid model output", "model output file does not exist",
            "model API key not found", "unsupported tool choice", "process timed out", "",
        ]:
            with self.subTest(text=text):
                self.assertFalse(roles.classify_model_or_effort_error(text))


if __name__ == "__main__":
    unittest.main()
