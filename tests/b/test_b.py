"""B correctness tests (stdlib unittest, no pytest/jsonschema dependency).

Run from the package root:
    python -m unittest discover -s tests/b -v
or: bash tests/b/run.sh

Integration tests need a JDK on PATH; they are skipped otherwise.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.b import executor, oracle, reduction, values  # noqa: E402
from modules.b.config import (ConfigError, check_target_matches_a,  # noqa: E402
                              load_config)
from modules.b.report import (build_execution_document,  # noqa: E402
                              validate_execution_document)
from modules.b.runner import build_runner_source  # noqa: E402
from modules.b.values import (ValueErrorB, arguments_from_a,  # noqa: E402
                              canonical_text, java_string_literal,
                              java_types_from_a, parse_canonical, same_value)

HAS_JDK = shutil.which("javac") is not None and shutil.which("java") is not None


def _analysis():
    return json.loads(
        (ROOT / "outputs/a/handoff/analysis.example.json").read_text(encoding="utf-8"))


def _cfg(name="configs/b/teaching-int-threshold.json"):
    return load_config(ROOT / name, ROOT)


class ValueCodecTests(unittest.TestCase):
    def test_bool_is_not_int(self):
        with self.assertRaises(ValueErrorB):
            values.validate_java_value("int", True)
        with self.assertRaises(ValueErrorB):
            values.validate_java_value("boolean", 1)
        values.validate_java_value("int", 0)
        values.validate_java_value("boolean", False)

    def test_int_range_and_arrays(self):
        values.validate_java_value("int", -(2 ** 31))
        values.validate_java_value("int", 2 ** 31 - 1)
        for bad in (2 ** 31, -(2 ** 31) - 1, 1.0, "4"):
            with self.assertRaises(ValueErrorB):
                values.validate_java_value("int", bad)
        values.validate_java_value("int[]", [1, -2])
        values.validate_java_value("int[]", [])
        for invalid in (None, {}, "[]"):
            with self.assertRaises(ValueErrorB):
                values.validate_java_value("int[]", invalid)
        with self.assertRaises(ValueErrorB):
            values.validate_java_value("boolean[]", [1])

    def test_false_is_a_value_and_not_a_difference(self):
        self.assertTrue(same_value(False, False))
        self.assertFalse(same_value(False, 0))
        self.assertFalse(same_value(False, True))
        self.assertEqual(parse_canonical(canonical_text(False)), False)
        self.assertIs(type(parse_canonical(canonical_text(False))), bool)

    def test_java_literals_and_unicode_safety(self):
        for s in ["Fes", 'a"b\\c', "line\nbreak", "中文", "\U0001f600", "\x01"]:
            lit = java_string_literal(s)
            self.assertTrue(lit.startswith('"') and lit.endswith('"'))
            # No raw CR/LF and no escaping unicode-escape of a line terminator.
            self.assertNotIn("\n", lit)
            self.assertNotIn("\\u000a", lit)
            self.assertNotIn("\\u000d", lit)
        self.assertEqual(java_string_literal("Fes"), '"Fes"')

    def test_declaration_order_is_preserved(self):
        a = _analysis()
        for c in a["candidates"]:
            self.assertEqual(java_types_from_a(c), ["int", "java.lang.String"])
            self.assertEqual(arguments_from_a(c)[0], c["arguments"][0]["value"])
        # A deliberately reordered argument list must be refused.
        broken = copy.deepcopy(a["candidates"][0])
        broken["arguments"][0], broken["arguments"][1] = (
            broken["arguments"][1], broken["arguments"][0])
        with self.assertRaises(ValueErrorB):
            arguments_from_a(broken)

    def test_runner_source_has_all_parameters_in_order(self):
        src = build_runner_source("teaching.Threshold", "decide",
                                  ["int", "java.lang.String"], [5, "allowed"])
        self.assertIn("Integer.valueOf(5)", src)
        self.assertIn('"allowed"', src)
        self.assertIn("int.class, java.lang.String.class", src)
        self.assertLess(src.index("Integer.valueOf(5)"), src.index('"allowed"'))


class ConfigTests(unittest.TestCase):
    def test_config_checks_out(self):
        cfg = _cfg()
        self.assertEqual(cfg["case_kind"], "teaching")
        self.assertFalse(cfg["statistics_eligible"])
        for c in _analysis()["candidates"]:
            check_target_matches_a(cfg, c)

    def test_target_order_mismatch_rejected(self):
        cfg = _cfg()
        cfg["target"]["parameters"] = list(reversed(cfg["target"]["parameters"]))
        with self.assertRaises(ConfigError):
            check_target_matches_a(cfg, _analysis()["candidates"][0])

    def test_trusted_reference_requires_provenance_and_hash(self):
        cfg = json.loads((ROOT / "configs/b/historical-lang51-fes.json").read_text(encoding="utf-8"))
        cfg["oracle"]["provenance_sha256_verified"] = False
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p, ROOT)

    def test_statistics_eligible_refused(self):
        cfg = json.loads((ROOT / "configs/b/teaching-int-threshold.json").read_text(encoding="utf-8"))
        cfg["statistics_eligible"] = True
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p, ROOT)

    def test_source_hash_mismatch_refused(self):
        cfg = json.loads((ROOT / "configs/b/teaching-int-threshold.json").read_text(encoding="utf-8"))
        cfg["versions"]["patch"]["expected_sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p, ROOT)


class OracleTests(unittest.TestCase):
    def _versions(self, b, p, r, statuses=None):
        st = statuses or {"before": "return", "patch": "return", "reference": "return"}
        return {
            role: {"status": st[role],
                   "value": val if st[role] == "return" else None,
                   "class_loading_verified": True,
                   "source_sha256": f"{role}-sha"}
            for role, val in (("before", b), ("patch", p), ("reference", r))
        }

    def _trusted_cfg(self):
        cfg = _cfg("configs/b/historical-lang51-fes.json")
        return cfg

    def test_five_classifications(self):
        cfg = self._trusted_cfg()
        cases = [
            (False, True, False, "patch_regression"),
            (True, False, False, "patch_repair"),
            (True, True, False, "patch_incomplete"),
            (True, "X", False, "patch_new_divergence"),
            (False, False, False, "no_observable_difference"),
        ]
        for b, p, r, want in cases:
            with self.subTest(want=want):
                ex = {"versions": self._versions(b, p, r)}
                o = oracle.evaluate(cfg, ex)
                self.assertEqual(o["status"], "evaluated")
                self.assertEqual(o["classification"], want)
                self.assertNotIn("patch_correct", o)
                self.assertEqual(o["patch_verdict"] != "undetermined", True)

    def test_boolean_false_is_not_a_mismatch_flag(self):
        cfg = self._trusted_cfg()
        o = oracle.evaluate(cfg, {"versions": self._versions(False, True, False)})
        d = o["behavior_difference"]
        self.assertIs(d["before_vs_reference_equal"], True)
        self.assertIs(d["patch_vs_reference_equal"], False)
        self.assertEqual(o["regression_detected"], True)
        self.assertNotEqual(o["classification"], "no_observable_difference")

    def test_untrusted_reference_is_not_evaluated(self):
        cfg = _cfg()  # teaching, trusted=False
        o = oracle.evaluate(cfg, {"versions": self._versions(0, 1, 0)})
        self.assertEqual(o["status"], "not_evaluated")
        self.assertIsNone(o["classification"])
        self.assertEqual(o["patch_verdict"], "undetermined")

    def test_exception_timeout_build_failure_are_undetermined(self):
        cfg = self._trusted_cfg()
        for bad in ("exception", "timeout", "compile_error", "infrastructure_error"):
            with self.subTest(bad=bad):
                st = {"before": "return", "patch": "return", "reference": bad}
                o = oracle.evaluate(cfg, {"versions": self._versions(0, 1, 0, st)})
                self.assertEqual(o["status"], "undetermined")
                self.assertIsNone(o["classification"])
                self.assertEqual(o["patch_verdict"], "undetermined")

    def test_reduction_gate(self):
        cfg = self._trusted_cfg()
        good = oracle.evaluate(cfg, {"versions": self._versions(False, True, False)})
        self.assertTrue(oracle.reduction_eligible(cfg, good)[0])
        cfg2 = _cfg()
        self.assertFalse(oracle.reduction_eligible(cfg2, good)[0])


class ReportTests(unittest.TestCase):
    def test_frozen_top_level_is_exactly_six_fields(self):
        cfg = _cfg()
        doc = build_execution_document(cfg, [{
            "candidate_id": "x", "execution_status": "completed",
            "versions": {r: {"status": "return"} for r in ("before", "patch", "reference")},
            "oracle": {"status": "evaluated", "classification": "patch_regression"},
            "reduction": {"status": "applied"},
        }])
        validate_execution_document(doc)
        self.assertEqual(set(doc), {"schema_version", "case_id", "case_kind",
                                   "run_kind", "statistics_eligible", "results"})
        doc["extra"] = 1
        with self.assertRaises(ValueError):
            validate_execution_document(doc)


@unittest.skipUnless(HAS_JDK, "JDK not on PATH")
class IntegrationTests(unittest.TestCase):
    def _run_candidate(self, cfg, candidate, td, tag):
        cand_dir = Path(td) / tag
        return executor.execute_candidate(cfg, candidate, cand_dir)

    def test_teaching_two_versions_isolated_and_ordered(self):
        cfg = _cfg()
        a = _analysis()
        cand = next(c for c in a["candidates"] if c["arguments"][0]["value"] == 5)
        with tempfile.TemporaryDirectory() as td:
            ex = self._run_candidate(cfg, cand, td, "teaching")
        v = ex["versions"]
        self.assertEqual(ex["java_declaration_order"], ["int", "java.lang.String"])
        self.assertEqual(v["before"]["value"], 0)
        self.assertEqual(v["patch"]["value"], 1)
        self.assertEqual(v["reference"]["status"], "not_configured")
        self.assertTrue(v["before"]["class_loading_verified"])
        self.assertTrue(v["patch"]["class_loading_verified"])
        self.assertNotEqual(v["before"]["class_sha256_from_disk"],
                            v["patch"]["class_sha256_from_disk"])
        self.assertEqual(oracle.evaluate(cfg, ex)["status"], "not_evaluated")

    def test_historical_fes_three_distinct_classes(self):
        cfg = _cfg("configs/b/historical-lang51-fes.json")
        cand = {
            "candidate_id": "test-fes", "case_id": cfg["case_id"],
            "method": {"class_name": cfg["target"]["class_name"],
                       "name": cfg["target"]["method_name"],
                       "signature": "test",
                       "parameters": [{"name": "str", "java_type": "java.lang.String"}],
                       "return_type": "boolean", "is_static": True},
            "arguments": [{"name": "str", "java_type": "java.lang.String", "value": "Fes"}],
        }
        with tempfile.TemporaryDirectory() as td:
            ex = self._run_candidate(cfg, cand, td, "fes")
        v = ex["versions"]
        self.assertEqual([v[r]["value"] for r in ("before", "patch", "reference")],
                         [False, True, False])
        hashes = [v[r]["class_sha256_from_disk"] for r in ("before", "patch", "reference")]
        self.assertEqual(len(set(hashes)), 3, "three versions must load three different classes")
        for r in ("before", "patch", "reference"):
            self.assertTrue(v[r]["class_loading_verified"])
            self.assertIn(f"/{r}/classes/", v[r]["loaded_class_source"])
        o = oracle.evaluate(cfg, ex)
        self.assertEqual(o["classification"], "patch_regression")

    def test_timeout_is_not_a_value(self):
        cfg = _cfg("configs/b/historical-lang51-fes.json")
        cfg["timeouts"]["run_s"] = 0.0001
        cand = {
            "candidate_id": "test-timeout", "case_id": cfg["case_id"],
            "method": {"class_name": cfg["target"]["class_name"],
                       "name": cfg["target"]["method_name"], "signature": "t",
                       "parameters": [{"name": "str", "java_type": "java.lang.String"}],
                       "return_type": "boolean", "is_static": True},
            "arguments": [{"name": "str", "java_type": "java.lang.String", "value": "Fes"}],
        }
        # compile can still succeed; the JVM run is what must time out
        cfg["timeouts"]["compile_s"] = 60
        with tempfile.TemporaryDirectory() as td:
            ex = self._run_candidate(cfg, cand, td, "timeout")
        for r in ("before", "patch", "reference"):
            v = ex["versions"][r]
            self.assertIn(v["status"], ("timeout", "compile_error"))
            self.assertIsNone(v["value"])
        self.assertEqual(oracle.evaluate(cfg, ex)["status"], "undetermined")

    def test_compile_error_is_not_a_value(self):
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "Broken.java"
            bad.write_text("package teaching; public class Broken { this is not java }",
                           encoding="utf-8")
            cfg["versions"]["before"]["source_abs"] = bad
            cfg["versions"]["patch"]["source_abs"] = bad
            cand = _analysis()["candidates"][0]
            ex = self._run_candidate(cfg, cand, td, "broken")
        for r in ("before", "patch"):
            v = ex["versions"][r]
            self.assertEqual(v["status"], "compile_error")
            self.assertIsNone(v["value"])

    def test_exception_is_not_a_value(self):
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "Thrower.java"
            src.write_text(
                "package teaching; public class Thrower { "
                "public static int decide(int score, String label) "
                "{ throw new IllegalStateException(\"boom\"); } }",
                encoding="utf-8")
            cfg["versions"]["before"]["source_abs"] = src
            cfg["versions"]["patch"]["source_abs"] = src
            cfg["target"]["class_name"] = "teaching.Thrower"
            cand = copy.deepcopy(_analysis()["candidates"][0])
            cand["method"]["class_name"] = "teaching.Thrower"
            ex = self._run_candidate(cfg, cand, td, "throwing")
        for r in ("before", "patch"):
            v = ex["versions"][r]
            self.assertEqual(v["status"], "exception")
            self.assertIsNone(v["value"])
            self.assertEqual(v["exception"]["type"], "java.lang.IllegalStateException")

    def test_classpath_mixing_is_detected(self):
        """If a stale dependency class wins, B must refuse the observation."""
        cfg = _cfg("configs/b/historical-lang51-fes.json")
        cand = {
            "candidate_id": "test-mix", "case_id": cfg["case_id"],
            "method": {"class_name": cfg["target"]["class_name"],
                       "name": cfg["target"]["method_name"], "signature": "t",
                       "parameters": [{"name": "str", "java_type": "java.lang.String"}],
                       "return_type": "boolean", "is_static": True},
            "arguments": [{"name": "str", "java_type": "java.lang.String", "value": "Fes"}],
        }
        original = executor._cp

        def reversed_cp(*parts):
            return original(*reversed([p for p in parts if p]))

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(executor, "_cp", reversed_cp):
            ex = self._run_candidate(cfg, cand, td, "mixed")
        for r in ("before", "patch", "reference"):
            v = ex["versions"][r]
            self.assertFalse(v["class_loading_verified"])
            self.assertEqual(v["status"], "infrastructure_error")
            self.assertIsNone(v["value"])


class ReductionTests(unittest.TestCase):
    def test_constraints_reject_too_short_string(self):
        ok, why = reduction.within_constraints(
            "java.lang.String", "", {"java.lang.String": {"min_length": 1, "max_length": 64}})
        self.assertFalse(ok)
        self.assertIn("min_length", why)

    def test_property_check_rejects_lost_distinction(self):
        versions = {
            r: {"status": "return", "value": v, "class_loading_verified": True}
            for r, v in (("before", False), ("patch", False), ("reference", False))
        }
        ok, why, _ = reduction._preserves_property({}, versions, False)
        self.assertFalse(ok)
        self.assertIn("no longer differs", why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
