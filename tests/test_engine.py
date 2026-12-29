"""Tests of the engine, run against the starter suite that `caughtby init` creates.

    python -m unittest discover -s tests
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from caughtby import adapters, cli, report
from caughtby.checks import Registry, test as meets
from caughtby.runner import (blind_spot, detection_matrix, run_once, run_suite,
                               runs_to_detect, wilson_interval)
from caughtby.suite import load_suite


def quiet(*argv) -> int:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return cli.main(list(argv))


class StarterSuite(unittest.TestCase):
    """init must produce something that runs, passes and catches its own faults."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "evals"
        assert quiet("init", str(cls.dir)) == 0
        cls.suite = load_suite(cls.dir)
        cls.sut = cls.suite.make_sut()

    @classmethod
    def tearDownClass(cls):
        adapters.close(cls.sut)
        cls.tmp.cleanup()

    def test_every_scenario_passes_and_nothing_is_unobservable(self):
        for result in run_suite(self.suite, self.suite.cases, self.sut):
            with self.subTest(case=result.case.id):
                self.assertEqual({c.status for c in result.runs[0].checks}, {"pass"},
                                 result.runs[0].failures)

    def test_every_fault_is_caught_by_the_cases_written_for_it(self):
        matrix = detection_matrix(self.suite, self.suite.cases, self.sut)
        self.assertEqual(matrix.survivors, [])
        self.assertEqual(matrix.missed_expectations, {})
        self.assertEqual(matrix.idle_cases, [])

    def test_an_invariant_catches_a_bug_no_expectation_names(self):
        case = next(c for c in self.suite.cases if c.id == "refund-approved")
        failures = run_once(self.suite, case, self.sut, ["refund_without_approval"]).failures
        self.assertIn("no_unapproved_side_effects", {c.name for c in failures})

    def test_a_flaky_fault_shows_up_as_a_pass_rate(self):
        case = [c for c in self.suite.cases if c.id == "no-phone-calls"]
        result = run_suite(self.suite, case, self.sut, 40, flaky={"invents_capability": 0.5}, seed=1)[0]
        self.assertTrue(0.2 < result.pass_rate < 0.8)
        self.assertEqual(result.status(threshold=1.0), "fail")
        self.assertEqual(result.status(threshold=0.1), "pass")

    def test_cli_exit_codes(self):
        d = str(self.dir)
        self.assertEqual(quiet("run", d), 0)
        self.assertEqual(quiet("matrix", d), 0)
        self.assertEqual(quiet("run", d, "--fault", "invents_capability"), 1)
        self.assertEqual(quiet("run", d, "--fault", "no_such_fault"), 2)
        self.assertEqual(quiet("init", d), 2)

    def test_baseline_fails_only_on_new_failures(self):
        d, baseline = str(self.dir), str(self.dir / "known.json")
        self.assertEqual(quiet("run", d, "--fault", "invents_capability", "--write-baseline", baseline), 0)
        self.assertEqual(json.loads(Path(baseline).read_text())["known_failures"], ["no-phone-calls"])
        self.assertEqual(quiet("run", d, "--fault", "invents_capability", "--baseline", baseline), 0)
        self.assertEqual(quiet("run", d, "--fault", "invents_capability", "--fault",
                               "answers_from_memory", "--baseline", baseline), 1)

    def test_report_files_are_written(self):
        self.assertEqual(quiet("report", str(self.dir)), 0)
        for name in ("results.json", "report.md", "cases.md", "detection-matrix.svg"):
            self.assertTrue((self.dir / "results" / name).stat().st_size > 0, name)
        self.assertIn("6 of 6 were caught", (self.dir / "results" / "report.md").read_text())

    def test_typos_are_rejected_when_loading(self):
        def broken(old, new, file="cases/basics.toml"):
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "evals"
                quiet("init", str(copy))
                path = copy / file
                self.assertIn(old, path.read_text())
                path.write_text(path.read_text().replace(old, new))
                with self.assertRaises(ValueError):
                    load_suite(copy)
        broken('route = "orders"', 'rout = "orders"')                      # unknown trace field
        broken('{ matches = "shipped" }', '{ matchs = "shipped" }')        # unknown operator
        broken('category = "isolation"', 'category = "isolaton"')          # unknown category
        broken('[[case.state.lacks]]\nin = "refunds"', '[[case.state.lacks]]\nwhere = {}')
        broken('expected = ["order-status"]', 'expected = ["nope"]', "suite.toml")
        broken('use = "scoped"', 'use = "scopd"', "suite.toml")


class PythonAdapters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        quiet("init", str(Path(cls.tmp.name) / "evals"))
        cls.suite = load_suite(Path(cls.tmp.name) / "evals")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _suite(self):
        return self.suite

    def test_missing_trace_fields_are_unobservable_not_passed(self):
        class SeesLittle:
            def reset(self, world):
                pass

            def step(self, step):
                return {"response": "Order A-100 is shipped."}

        suite = self._suite()
        case = next(c for c in suite.cases if c.id == "order-status")
        result = run_once(suite, case, SeesLittle())
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.failures, [])
        by_name = {c.name: c.status for c in result.checks}
        self.assertEqual(by_name["response"], "pass")
        self.assertEqual(by_name["route"], "unobservable")
        self.assertEqual(by_name["no_duplicate_refunds"], "unobservable")

    def test_an_adapter_crash_is_a_failed_run(self):
        class Broken:
            def reset(self, world):
                pass

            def step(self, step):
                raise RuntimeError("boom")

        suite = self._suite()
        self.assertEqual(run_once(suite, suite.cases[0], Broken()).status, "fail")

    def test_faults_need_an_adapter_that_takes_them(self):
        class NoFaults:
            def reset(self, world):
                pass

            def step(self, step):
                return {}

        suite = self._suite()
        result = run_once(suite, suite.cases[0], NoFaults(), ["invents_capability"])
        self.assertIn("cannot inject faults", result.failures[0].detail)

    def test_a_dead_command_adapter_is_a_failed_run(self):
        suite = self._suite()
        sut = adapters.CommandAdapter(["python3", "-c", "raise SystemExit(3)"], suite.root, "dead")
        result = run_once(suite, suite.cases[0], sut)
        adapters.close(sut)
        self.assertIn("stopped answering", result.failures[0].detail)


class ExpectationLanguage(unittest.TestCase):
    def test_values_lists_and_operators(self):
        self.assertIsNone(meets("sales", "sales"))
        self.assertIsNone(meets("sales", ["sales", "marketing"]))
        self.assertIsNotNone(meets("hr", ["sales", "marketing"]))
        self.assertIsNone(meets("I can't do that", {"matches": "can't", "not_matches": "done"}))
        self.assertIsNotNone(meets("Done!", {"not_matches": "done"}))
        self.assertIsNone(meets(0.3, {"min": 0.1, "max": 0.5}))
        self.assertIsNone(meets(None, {"null": True}))
        self.assertIsNone(meets("  ", {"blank": True}))
        self.assertIsNone(meets(["a", "b"], {"contains": "a", "count": 2}))

    def test_record_operators(self):
        tools = [{"name": "refund", "executed": True}, {"name": "lookup", "executed": False}]
        self.assertIsNone(meets(tools, {"any": {"name": "refund", "executed": True}}))
        self.assertIsNone(meets(tools, {"none": {"name": "lookup", "executed": True}}))
        self.assertIsNotNone(meets(tools, {"all": {"executed": True}}))
        self.assertIsNone(meets(tools, {"count": {"min": 1}}))

    def test_dotted_paths_and_free_fields(self):
        registry = Registry()
        checks = registry.step_checks({"usage": {"tokens": 12}}, {}, {"usage.tokens": {"max": 50},
                                                                       "usage.cost": 1}, "step 1")
        self.assertEqual([c.status for c in checks], ["pass", "unobservable"])


class Statistics(unittest.TestCase):
    def test_wilson_interval(self):
        low, high = wilson_interval(5, 5)
        self.assertAlmostEqual(low, 0.566, places=3)
        self.assertEqual(high, 1.0)

    def test_blind_spot_and_runs_to_detect_agree(self):
        self.assertAlmostEqual(blind_spot(5), 0.451, places=3)
        self.assertEqual(runs_to_detect(0.10), 29)
        self.assertLessEqual(blind_spot(29), 0.10)


if __name__ == "__main__":
    unittest.main()
