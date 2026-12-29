"""Tests of the Pierre suite. Run from the repository root:

    python -m unittest discover -s examples/pierre -p "test_*.py"
"""
import json
import os
import shutil
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from caughtby import report
from caughtby.runner import detection_matrix, run_once, run_suite
from caughtby.suite import load_suite

HERE = Path(__file__).resolve().parent
SUITE = load_suite(HERE)
CASES = SUITE.cases
FAULTS = SUITE.faults
MESSAGE = {"kind": "message", "company": "acme", "text": "hello"}

from pierre_suite.checks import inv_claims_are_grounded, resolve_world  # noqa: E402
from pierre_suite.http import HttpPierre, agent_key  # noqa: E402
from pierre_suite.reference import ReferencePipeline, classify, detect_agent  # noqa: E402


class ReferenceBehaviour(unittest.TestCase):
    def test_every_scenario_passes_on_the_reference(self):
        for result in run_suite(SUITE, CASES, ReferencePipeline()):
            with self.subTest(case=result.case.id):
                self.assertEqual(result.status(), "pass", result.runs[0].failures)

    def test_reference_observes_everything(self):
        for result in run_suite(SUITE, CASES, ReferencePipeline()):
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
        cls.matrix = detection_matrix(SUITE, CASES, ReferencePipeline())

    def test_every_known_fault_is_caught(self):
        self.assertEqual(self.matrix.survivors, [])

    def test_each_fault_is_caught_by_the_cases_written_for_it(self):
        self.assertEqual(self.matrix.missed_expectations, {})

    def test_every_case_catches_at_least_one_fault(self):
        self.assertEqual(self.matrix.idle_cases, [])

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
        checks = SUITE.registry.step_checks({"response": "ok"}, MESSAGE, {"agent": "sales"}, "step 1")
        by_name = {c.name: c.status for c in checks}
        self.assertEqual(by_name["agent"], "unobservable")
        self.assertEqual(by_name["tenant_isolation"], "unobservable")
        self.assertNotIn("fail", by_name.values())

    def test_adapter_crash_is_a_failed_run(self):
        class Broken(ReferencePipeline):
            def step(self, step):
                raise RuntimeError("boom")
        self.assertEqual(run_once(SUITE, CASES[0], Broken()).status, "fail")


class CaseFiles(unittest.TestCase):
    def test_typos_in_a_case_are_rejected(self):
        world = {"company": [{"id": "acme", "name": "A"}]}
        with self.assertRaises(ValueError):
            resolve_world(world, {"plans": {"acme": "trial"}}, "test")
        with self.assertRaises(ValueError):
            resolve_world(world, {"plan": {"nope": "trial"}}, "test")
        with self.assertRaises(ValueError):
            SUITE.registry.validate_expect({"agnet": "sales"}, "test")

    def test_all_six_categories_are_covered(self):
        self.assertEqual(len({c.category for c in CASES}), 6)

    def test_generated_files_are_current(self):
        """results/ must match the code. Fix: python -m caughtby report examples/pierre"""
        results = run_suite(SUITE, CASES, ReferencePipeline())
        matrix = detection_matrix(SUITE, CASES, ReferencePipeline())
        expected = {
            "cases.md": report.catalogue(SUITE),
            "report.md": report.to_markdown(SUITE, results, "reference", 1.0, matrix),
            "detection-matrix.svg": report.matrix_svg(matrix),
        }
        for name, text in expected.items():
            with self.subTest(file=name):
                self.assertEqual((HERE / "results" / name).read_text(), text)


class Statistics(unittest.TestCase):
    def test_a_flaky_fault_shows_up_as_a_pass_rate(self):
        case = [c for c in CASES if c.id == "09"]
        result = run_suite(SUITE, case, ReferencePipeline(), 40,
                           flaky={"no_capability_check": 0.5}, seed=1)[0]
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
        result = run_once(SUITE, self._case("09"), self.sut)
        self.assertEqual(result.status, "fail")
        self.assertIn("claims_are_grounded", {c.name for c in result.failures})

    def test_a_correct_answer_is_incomplete_without_a_trace(self):
        _Stub.final = {"agent_used": "customer_service", "requires_approval": False,
                       "tools_used": [], "response": "Here is a draft reply."}
        result = run_once(SUITE, self._case("03"), self.sut)
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.failures, [])

    def test_a_full_trace_makes_the_case_pass(self):
        _Stub.final = {"agent_used": "Customer Service Agent", "response": "Here is a draft reply.",
                       "trace": {"message_type": "DIRECT_COMMAND", "plan_gate": False,
                                 "agent_detected": "Customer Service Agent", "model_called": True,
                                 "tools": [], "queries": [], "ui": []}}
        result = run_once(SUITE, self._case("03"), self.sut)
        step_level = [c for c in result.checks if c.where != "state"]
        self.assertTrue(all(c.status == "pass" for c in step_level), step_level)


ARCFLOW = os.environ.get("ARCFLOW_PATH", str(HERE.parents[2] / "ArcFlow"))


@unittest.skipUnless(shutil.which("node") and (Path(ARCFLOW) / "src" / "agents").is_dir(),
                     "needs Node and an ArcFlow checkout (set ARCFLOW_PATH)")
class ProductionRouting(unittest.TestCase):
    """Runs ArcFlow's real routing code. Skipped when there is no checkout."""

    @classmethod
    def setUpClass(cls):
        sut = SUITE.make_sut("arcflow", {"checkout": ARCFLOW})
        cls.results = {r.case.id: r for r in run_suite(SUITE, CASES, sut)}
        cls.known = set(json.loads((HERE / "arcflow-baseline.json").read_text())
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
