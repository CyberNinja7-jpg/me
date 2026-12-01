"""End-to-end: the multi-agent workflow with scripted models but REAL file writes, test runs and evidence."""
import tempfile
import unittest
from pathlib import Path

from agents.roles import ROLES
from brain.response_engine import MockProvider
from config import settings
from core.agent import Agent
from storage.database import Database
from tests.test_agents import RoleMock

GOOD = "def add(a, b):\n    return a + b\n"
BUGGY = "def add(a, b):\n    return a - b\n"
TEST = ("import unittest\nfrom calc import add\n\n\nclass TestAdd(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n    def test_negative(self):\n"
        "        self.assertEqual(add(-1, 1), 0)\n")
PLAN = {"final": "PLAN:\n1. write calc.py with add\n2. test it\nTECH: python stdlib\nRISKS: none"}
WRITE = lambda p, c: {"tool": "write_file", "args": {"path": p, "content": c}}
RUN_TESTS = {"tool": "run_tests", "args": {"path": "tests"}}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.db = Database(":memory:")
        self._saved = (settings.AUTO_APPROVE, settings.DEPLOY_COMMAND, settings.DEPLOY_VERIFY_COMMAND)
        settings.AUTO_APPROVE = False

    def tearDown(self):
        settings.AUTO_APPROVE, settings.DEPLOY_COMMAND, settings.DEPLOY_VERIFY_COMMAND = self._saved
        self.db.close()
        self._tmp.cleanup()

    def agent(self, script, preset="standard", approver=None, **kw):
        self.mock = RoleMock(script)
        return Agent(provider=MockProvider(responder=self.mock), workspace=self.ws, preset=preset, plan=False,
                     db=self.db, approver=approver, **kw)


class TestWorkflow(Base):
    def happy_script(self, code=GOOD):
        return {"architect": [PLAN], "coder": [WRITE("calc.py", code), {"final": "created calc.py"}],
                "tester": [WRITE("tests/test_calc.py", TEST), RUN_TESTS, {"final": "wrote tests and ran them"}],
                "reviewer": [{"final": "VERDICT: APPROVE"}], "security": [{"final": "RISK: NONE"}]}

    def test_happy_path_is_verified_by_a_real_test_run(self):
        a = self.agent(self.happy_script())
        r = a.build("build calc.py with an add function")
        self.assertEqual(r.verdict, "COMPLETE", r.report)
        self.assertTrue((self.ws / "calc.py").exists() and (self.ws / "tests" / "test_calc.py").exists())
        row = a.lab.last_run(r.workflow_id)
        self.assertEqual(row["status"], "passed")
        self.assertGreaterEqual(len(a.lab.results_of(row["id"])), 2)           # real per-test results were recorded
        self.assertIn("verified: yes", r.report)
        self.assertTrue(Path(r.report_path).exists())
        self.assertEqual(r.summary["tasks"].get("completed"), len(a.coordinator.tasks.all()))
        self.assertIn("architecture:plan", " ".join(x["key"] for x in a.memory.project.all("architecture")))

    def test_failing_tests_trigger_repair_and_a_real_retest(self):
        script = self.happy_script(BUGGY)
        script["debugger"] = [{"tool": "edit_file", "args": {"path": "calc.py", "old": "a - b", "new": "a + b"}},
                              {"final": "root cause: subtraction instead of addition; fixed"}]
        a = self.agent(script)
        r = a.build("build calc.py with an add function")
        runs = a.lab.runs(r.workflow_id)
        self.assertEqual([x["status"] for x in reversed(runs)][:2], ["failed", "passed"])      # failed first, then passed
        self.assertIn("a + b", (self.ws / "calc.py").read_text())
        self.assertEqual(r.verdict, "COMPLETE WITH WARNINGS" if r.warnings else "COMPLETE", r.report)
        self.assertIn("Fix failing tests", r.report)
        self.assertTrue(any(t.agent == "debugger" for t in a.coordinator.tasks.all()))
        self.assertIn("test_add", r.report)                                                       # failure evidence was reported

    def test_implementation_that_changes_nothing_is_rejected_and_retried(self):
        script = self.happy_script()
        script["coder"] = [{"final": "implemented everything, all done"},          # claims success, wrote nothing
                           WRITE("calc.py", GOOD), {"final": "now actually created calc.py"}]
        a = self.agent(script)
        r = a.build("build calc.py")
        coder = next(t for t in a.coordinator.tasks.all() if "Implement" in t.title)
        self.assertEqual(coder.attempts, 2)
        self.assertTrue(any("no file changes" in n for n in a.coordinator.meta[coder.id].notes))
        self.assertTrue((self.ws / "calc.py").exists())

    def test_unfixable_bug_is_reported_incomplete_not_success(self):
        script = self.happy_script(BUGGY)
        script["debugger"] = [{"final": "I think it is fine now"}] * 6                          # claims a fix, changes nothing
        a = self.agent(script, max_steps=10)
        r = a.build("build calc.py", )
        self.assertEqual(r.verdict, "INCOMPLETE")
        self.assertFalse(r.success)
        self.assertTrue(any("tests are not verified" in b for b in r.blocking))
        self.assertIn("verified: NO", r.report)

    def test_tester_claiming_pass_without_running_is_rejected(self):
        script = self.happy_script()
        script["tester"] = [WRITE("tests/test_calc.py", TEST), {"final": "all tests passed!"},        # claim, no run
                            RUN_TESTS, {"final": "ran them this time"}]
        a = self.agent(script)
        r = a.build("build calc.py")
        tester = next(t for t in a.coordinator.tasks.all() if t.agent == "tester")
        self.assertEqual(tester.attempts, 2)
        self.assertTrue(any("no test run was recorded" in n for n in a.coordinator.meta[tester.id].notes))
        self.assertEqual(r.verdict, "COMPLETE", r.report)

    def test_no_tests_run_means_incomplete(self):
        script = self.happy_script()
        script["tester"] = [{"final": "tests pass, trust me"}] * 6
        a = self.agent(script)
        r = a.build("build calc.py")
        self.assertEqual(r.verdict, "INCOMPLETE")
        self.assertIn("NOT_RUN", r.report)                       # the lab recorded that nothing executed
        self.assertIn("verified: NO", r.report)
        self.assertIn("no recorded run backs this up", r.report)

    def test_high_security_risk_blocks(self):
        script = self.happy_script()
        script["security"] = [{"final": "RISK: HIGH\n- calc.py:2 eval of input -> remove"}]
        r = self.agent(script).build("build calc.py")
        self.assertEqual(r.verdict, "INCOMPLETE")
        self.assertTrue(any("HIGH" in b for b in r.blocking))

    def test_review_requests_changes_then_coder_fixes_and_rereview(self):
        script = self.happy_script()
        script["reviewer"] = [{"final": "VERDICT: CHANGES_REQUESTED\n- calc.py:1 add a docstring -> explain args"},
                              {"final": "VERDICT: APPROVE"}]
        script["coder"] = [WRITE("calc.py", GOOD), {"final": "created calc.py"},
                           WRITE("calc.py", '"""Calculator."""\n' + GOOD), {"final": "added docstring"}]
        script["security"] = [{"final": "RISK: NONE"}] * 2
        a = self.agent(script)
        r = a.build("build calc.py")
        self.assertEqual(r.verdict, "COMPLETE", r.report)
        self.assertIn('"""Calculator."""', (self.ws / "calc.py").read_text())
        titles = [t.title for t in a.coordinator.tasks.all()]
        self.assertTrue(any("Address review findings" in t for t in titles) and any("Re-review" in t for t in titles))
        self.assertGreaterEqual(len(a.lab.runs(r.workflow_id)), 2)                               # tests re-run after the fix

    def test_security_is_repeated_when_code_changes_after_the_audit(self):
        script = self.happy_script(BUGGY)
        script["debugger"] = [{"tool": "edit_file", "args": {"path": "calc.py", "old": "a - b", "new": "a + b"}}, {"final": "fixed"}]
        script["security"] = [{"final": "RISK: NONE"}, {"final": "RISK: LOW\n- none -> none"}]
        a = self.agent(script)
        r = a.build("build calc.py")
        self.assertTrue(any("Security re-check" in t.title for t in a.coordinator.tasks.all()))

    def test_failed_recheck_is_reported_not_hidden(self):
        script = self.happy_script(BUGGY)
        script["debugger"] = [{"tool": "edit_file", "args": {"path": "calc.py", "old": "a - b", "new": "a + b"}}, {"final": "fixed"}]
        script["security"] = [{"final": "RISK: NONE"}] + [{"final": "no risk line"}] * 6        # the re-check never produces a valid report
        r = self.agent(script).build("build calc.py")
        self.assertTrue(any("Security re-check" in w and "stale" in w for w in r.warnings), r.warnings)
        self.assertNotEqual(r.verdict, "COMPLETE")

    def test_review_is_repeated_after_a_bug_fix(self):
        script = self.happy_script(BUGGY)
        script["debugger"] = [{"tool": "edit_file", "args": {"path": "calc.py", "old": "a - b", "new": "a + b"}}, {"final": "fixed"}]
        script["reviewer"] = [{"final": "VERDICT: APPROVE"}] * 2
        script["security"] = [{"final": "RISK: NONE"}] * 2
        a = self.agent(script)
        r = a.build("build calc.py")
        self.assertTrue(any("Re-review after changes" in t.title for t in a.coordinator.tasks.all()))
        self.assertEqual(r.verdict, "COMPLETE", r.report)

    def test_report_shows_the_real_error_when_the_model_fails(self):
        class Boom(MockProvider):
            def complete(self, *a, **k):
                raise RuntimeError("HTTP 404: models/gemini-x is not found")
        a = Agent(provider=Boom([]), workspace=str(self.ws), preset="standard", plan=False, db=self.db)
        r = a.build("build calc.py")
        self.assertNotEqual(r.verdict, "COMPLETE")
        self.assertIn("Why stages failed", r.report)
        self.assertIn("models/gemini-x is not found", r.report)

    def test_research_skipped_without_network_permission(self):
        a = self.agent(self.happy_script())
        r = a.build("build calc.py")
        self.assertIn("research", r.report.lower())
        self.assertFalse(any(t.agent == "research" for t in a.coordinator.tasks.all()))

    def test_resume_keeps_finished_stages_and_retries_the_rest(self):
        bad = "not json"
        s1 = self.happy_script()
        s1["coder"] = [bad] * 12
        s1["debugger"] = [bad] * 12
        a1 = self.agent(s1)
        r1 = a1.build("build calc.py")
        self.assertEqual(r1.verdict, "INCOMPLETE")
        a2 = self.agent(self.happy_script())                                                      # healthy model after a restart
        r2 = a2.resume_workflow(r1.workflow_id)
        self.assertEqual(r2.verdict, "COMPLETE", r2.report)
        self.assertEqual(len(self.mock.briefs("architect")), 0)                                   # finished work not redone
        self.assertTrue((self.ws / "calc.py").exists())


class TestDeploy(Base):
    def script(self):
        return {"architect": [PLAN], "coder": [WRITE("calc.py", GOOD), {"final": "ok"}],
                "tester": [WRITE("tests/test_calc.py", TEST), RUN_TESTS, {"final": "ran"}],
                "reviewer": [{"final": "VERDICT: APPROVE"}], "security": [{"final": "RISK: NONE"}]}

    def test_not_approved_means_not_deployed(self):
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        a = self.agent(self.script(), preset="full", approver=lambda info: False)
        r = a.build("build calc.py", deploy=True)
        self.assertFalse((self.ws / "deployed.txt").exists())
        self.assertIn("not approved", r.report)

    def test_auto_approve_does_not_cover_deploy(self):
        settings.AUTO_APPROVE = True
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        a = self.agent(self.script(), preset="full")                                               # no approver
        r = a.build("build calc.py", deploy=True)
        self.assertFalse((self.ws / "deployed.txt").exists())

    def test_needs_deploy_permission(self):
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        a = self.agent(self.script(), preset="standard", approver=lambda info: True)
        r = a.build("build calc.py", deploy=True)
        self.assertFalse((self.ws / "deployed.txt").exists())
        self.assertIn("permission is not granted", r.report)

    def test_approved_deploy_runs_and_is_verified(self):
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        settings.DEPLOY_VERIFY_COMMAND = "test -f deployed.txt"
        a = self.agent(self.script(), preset="full", approver=lambda info: True)
        r = a.build("build calc.py", deploy=True)
        self.assertTrue((self.ws / "deployed.txt").exists())
        self.assertIn("deployed and verified", r.report)

    def test_deploy_without_verification_is_flagged_unverified(self):
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        settings.DEPLOY_VERIFY_COMMAND = ""
        a = self.agent(self.script(), preset="full", approver=lambda info: True)
        r = a.build("build calc.py", deploy=True)
        self.assertIn("NOT verified", r.report)

    def test_incomplete_work_is_never_deployed(self):
        settings.DEPLOY_COMMAND = "echo deployed > deployed.txt"
        s = self.script(); s["tester"] = [{"final": "tests pass"}] * 6
        a = self.agent(s, preset="full", approver=lambda info: True)
        r = a.build("build calc.py", deploy=True)
        self.assertFalse((self.ws / "deployed.txt").exists())


if __name__ == "__main__":
    unittest.main()
