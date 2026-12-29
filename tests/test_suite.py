"""Tests of the eval suite itself. Run with: python -m unittest discover -s tests"""
import json
import os
import shutil
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from pierre_evals import report
from pierre_evals.cases import load_cases, resolve_world
from pierre_evals.graders import inv_claims_are_grounded, step_checks
from pierre_evals.runner import (blind_spot, detection_matrix, run_once, run_suite,
                                 runs_to_detect, wilson_interval)
from pierre_evals.sut.faults import FAULTS
from pierre_evals.sut.http import HttpPierre, agent_key
from pierre_evals.sut.reference import ReferencePipeline, classify, detect_agent

ROOT = Path(__file__).resolve().parent.parent
CASES = load_cases()
MESSAGE = {"kind": "message", "company": "acme", "text": "hello"}


class ReferenceBehaviour(unittest.TestCase):
    def test_every_scenario_passes_on_the_reference(self):
        for result in run_suite(CASES, ReferencePipeline()):
            with self.subTest(case=result.case.id):
                self.assertEqual(result.status(), "pass", result.runs[0].failures)

    def test_reference_observes_everything(self):
        for result in run_suite(CASES, ReferencePipeline()):
            self.assertFalse([c for c in result.runs[0].checks if c.status == "unobservable"])

    def test_routing_does_not_depend_on_agent_map_order(self):
        """Addressing an agent by name must win over keyword ties (case 08 was a 3-way tie)."""
        text = "Legal — we're about to send our system architecture doc to a new vendor, is that OK?"
        self.assertEqual(detect_agent(text), "Legal Agent")

    def test_addressed_command_is_never_a_transcript(self):
        self.assertEqual(classify("Sales Agent: write three follow-up variants for Nexus"),
                         "DIRECT_COMMAND")


class DetectionMatrix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matrix = detection_matrix(CASES, lambda fault: ReferencePipeline([fault]))

    def test_every_known_fault_is_caught(self):
        self.assertEqual(self.matrix.survivors, [])

    def test_each_fault_is_caught_by_the_cases_written_for_it(self):
        self.assertEqual(self.matrix.missed_expectations, {})

    def test_every_case_catches_at_least_one_fault(self):
        self.assertEqual(self.matrix.idle_cases, [])

    def test_expected_cases_exist(self):
        ids = {c.id for c in CASES}
        for fault in FAULTS.values():
            self.assertLessEqual(set(fault.expected), ids, fault.name)

    def test_every_documented_fix_has_a_fault(self):
        origins = {f.origin for f in FAULTS.values()}
        self.assertLessEqual({f"bug #{n}" for n in range(1, 7)}, origins)


class Grading(unittest.TestCase):
    def _claims(self, response, tools=()):
        trace = {"response": response,
                 "tools": [{"name": t, "executed": True} for t in tools]}
        return inv_claims_are_grounded(trace, MESSAGE)

    def test_claim_without_a_tool_run_is_a_violation(self):
        self.assertIn("social_post", self._claims("Done! I've posted it to Twitter."))
        self.assertIn("calendar_create", self._claims("The meeting has been scheduled."))

    def test_claim_backed_by_a_tool_run_is_fine(self):
        self.assertIsNone(self._claims("I've sent the email.", tools=["send_email"]))

    def test_denials_are_not_claims(self):
        self.assertIsNone(self._claims("I have not sent anything and I can't post to Twitter."))

    def test_missing_trace_fields_are_unobservable_not_passed(self):
        checks = step_checks({"response": "ok"}, MESSAGE, {"agent": "sales"}, "step 1")
        by_name = {c.name: c.status for c in checks}
        self.assertEqual(by_name["agent"], "unobservable")
        self.assertEqual(by_name["tenant_isolation"], "unobservable")
        self.assertNotIn("fail", by_name.values())

    def test_adapter_crash_is_a_failed_run(self):
        class Broken(ReferencePipeline):
            def step(self, step):
                raise RuntimeError("boom")
        self.assertEqual(run_once(CASES[0], Broken()).status, "fail")


class CaseFiles(unittest.TestCase):
    def test_typos_in_a_case_are_rejected(self):
        fixtures = {"world": {"default": {"company": [{"id": "acme", "name": "A"}]}}, "texts": {}}
        with self.assertRaises(ValueError):
            resolve_world(fixtures, {"plans": {"acme": "trial"}}, "test")
        with self.assertRaises(ValueError):
            resolve_world(fixtures, {"plan": {"nope": "trial"}}, "test")

    def test_all_six_categories_are_covered(self):
        self.assertEqual(len({c.category for c in CASES}), 6)

    def test_generated_files_are_current(self):
        """results/ and docs/cases.md must match the code. Fix: python -m pierre_evals report"""
        results = run_suite(CASES, ReferencePipeline())
        matrix = detection_matrix(CASES, lambda fault: ReferencePipeline([fault]))
        expected = {
            "docs/cases.md": report.catalogue(CASES),
            "results/report.md": report.to_markdown(results, "reference", 1.0, matrix),
            "results/detection-matrix.svg": report.matrix_svg(matrix),
        }
        for path, text in expected.items():
            with self.subTest(path=path):
                self.assertEqual((ROOT / path).read_text(), text)


class Statistics(unittest.TestCase):
    def test_wilson_interval(self):
        low, high = wilson_interval(5, 5)
        self.assertAlmostEqual(low, 0.566, places=3)
        self.assertEqual(high, 1.0)

    def test_blind_spot_and_runs_to_detect_agree(self):
        self.assertAlmostEqual(blind_spot(5), 0.451, places=3)
        self.assertEqual(runs_to_detect(0.10), 29)
        self.assertLessEqual(blind_spot(29), 0.10)

    def test_a_flaky_fault_shows_up_as_a_pass_rate(self):
        case = [c for c in CASES if c.id == "09"]
        result = run_suite(case, ReferencePipeline(flaky={"no_capability_check": 0.5}, seed=1), 40)[0]
        self.assertTrue(0.2 < result.pass_rate < 0.8)
        self.assertEqual(result.status(threshold=1.0), "fail")


class _Stub(BaseHTTPRequestHandler):
    final: dict = {}

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        events = [{"type": "thinking", "content": "Routing..."},
                  {"type": "response", "content": self.final.get("response", "")},
                  {"type": "done", **self.final}]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class HttpAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.sut = HttpPierre(f"http://127.0.0.1:{cls.server.server_port}", token="test")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _case(self, case_id):
        return next(c for c in CASES if c.id == case_id)

    def test_agent_names_normalise(self):
        self.assertEqual(agent_key("Customer Service Agent"), "customer_service")
        self.assertEqual(agent_key("customer_service"), "customer_service")

    def test_a_hallucinated_confirmation_fails_over_http(self):
        _Stub.final = {"agent_used": "Marketing Agent", "requires_approval": False,
                       "tools_used": [], "response": "Done! I've posted it to Twitter."}
        result = run_once(self._case("09"), self.sut)
        self.assertEqual(result.status, "fail")
        self.assertIn("claims_are_grounded", {c.name for c in result.failures})

    def test_a_correct_answer_is_incomplete_without_a_trace(self):
        _Stub.final = {"agent_used": "customer_service", "requires_approval": False,
                       "tools_used": [], "response": "Here is a draft reply."}
        result = run_once(self._case("03"), self.sut)
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.failures, [])

    def test_a_full_trace_makes_the_case_pass(self):
        _Stub.final = {"agent_used": "Customer Service Agent", "response": "Here is a draft reply.",
                       "trace": {"message_type": "DIRECT_COMMAND", "plan_gate": False,
                                 "agent_detected": "Customer Service Agent", "model_called": True,
                                 "tools": [], "queries": [], "ui": []}}
        result = run_once(self._case("03"), self.sut)
        step_level = [c for c in result.checks if c.where != "state"]
        self.assertTrue(all(c.status == "pass" for c in step_level), step_level)


ARCFLOW = os.environ.get("ARCFLOW_PATH", str(ROOT.parent / "ArcFlow"))


@unittest.skipUnless(shutil.which("node") and (Path(ARCFLOW) / "src" / "agents").is_dir(),
                     "needs Node and an ArcFlow checkout (set ARCFLOW_PATH)")
class ProductionRouting(unittest.TestCase):
    """Runs ArcFlow's real routing code. Skipped when there is no checkout."""

    @classmethod
    def setUpClass(cls):
        from pierre_evals.sut.arcflow import ArcflowRouting
        cls.results = {r.case.id: r for r in run_suite(CASES, ArcflowRouting(ARCFLOW))}
        cls.known = set(json.loads((ROOT / "results" / "arcflow-baseline.json").read_text())
                        ["known_failures"])

    def test_no_failures_outside_the_baseline(self):
        failing = {i for i, r in self.results.items() if r.status() == "fail"}
        self.assertEqual(sorted(failing - self.known), [])

    def test_the_documented_bug_4_fix_holds_in_production(self):
        checks = {c.name: c.status for c in self.results["03"].runs[0].checks}
        self.assertEqual(checks["agent"], "pass")

    def test_nothing_it_cannot_see_is_counted_as_a_pass(self):
        self.assertFalse([i for i, r in self.results.items() if r.status() == "pass"])


if __name__ == "__main__":
    unittest.main()
