"""State machine, checkpoints, pause/resume/cancel, approvals and the loop guard."""
import tempfile
import unittest
from pathlib import Path

from brain.response_engine import MockProvider
from config import settings
from core.agent import Agent
from core.loop_guard import LoopGuard
from core.task_manager import InvalidTransition, TaskManager, TaskState
from storage.database import Database


class TestStateMachine(unittest.TestCase):
    def test_valid_and_invalid_transitions(self):
        tm = TaskManager()
        t = tm.add("a")
        with self.assertRaises(InvalidTransition):
            tm.transition(t, TaskState.COMPLETED)           # pending -> completed is not allowed
        tm.start(t)
        tm.transition(t, TaskState.AWAITING_APPROVAL)
        tm.transition(t, TaskState.IN_PROGRESS)
        tm.transition(t, TaskState.TESTING)
        tm.transition(t, TaskState.REPAIRING)
        tm.transition(t, TaskState.TESTING)
        tm.complete(t, "ok")
        self.assertEqual(t.state, TaskState.COMPLETED)
        with self.assertRaises(InvalidTransition):
            tm.transition(t, TaskState.IN_PROGRESS)         # completed is terminal
        self.assertGreaterEqual(len(t.history), 6)

    def test_dependencies_retry_and_snapshot(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        tm = TaskManager(db)
        a = tm.add("a"); b = tm.add("b", depends_on=[a.id]); c = tm.add("c", depends_on=[b.id])
        self.assertEqual([t.title for t in tm.ready()], ["a"])
        tm.start(a); tm.fail(a, "boom")
        self.assertEqual({t.title for t in tm.blocked()}, {"b"})
        tm.retry(a, agent="debugger"); tm.start(a); self.assertEqual(a.attempts, 2)
        tm.complete(a, "fine")
        self.assertEqual([t.title for t in tm.ready()], ["b"])
        snap = tm.snapshot()
        tm2 = TaskManager(); tm2.restore(snap)
        if getattr(tm2, "db", None) is not None:
            self.addCleanup(tm2.db.close)
        self.assertEqual([t.state for t in tm2.all()], [t.state for t in tm.all()])
        self.assertEqual(tm2.progress()["completed"], 1)


class TestLoopGuard(unittest.TestCase):
    def test_warns_then_stops(self):
        g = LoopGuard()
        verdicts = [g.record("read_file", {"path": "x"}, True, "same") for _ in range(5)]
        self.assertIsNone(verdicts[0]); self.assertEqual(verdicts[2][0], "warn"); self.assertEqual(verdicts[4][0], "stop")

    def test_consecutive_failures(self):
        g = LoopGuard()
        out = [g.record("run_command", {"command": f"c{i}"}, False, f"err{i}") for i in range(6)]
        self.assertEqual(out[-1][0], "stop")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.db = Database(":memory:")

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def agent(self, script, preset="standard", approver=None, **kw):
        return Agent(provider=MockProvider(script), workspace=self.ws, preset=preset, plan=False, db=self.db,
                     approver=approver, **kw)


class TestRunControl(Base):
    def test_pause_then_resume_in_a_new_agent(self):
        script = [{"tool": "write_file", "args": {"path": "a.txt", "content": "1"}},
                  {"tool": "write_file", "args": {"path": "b.txt", "content": "2"}},
                  {"tool": "write_file", "args": {"path": "c.txt", "content": "3"}},
                  {"final": "all three written"}]
        a1 = self.agent(script)
        orig = a1.orchestrator.execute_tool

        def pausing(decision, sid):
            out = orig(decision, sid)
            if decision.args.get("path") == "b.txt":
                a1.orchestrator.request_pause()
            return out
        a1.orchestrator.execute_tool = pausing
        r1 = a1.run("write three files")
        self.assertEqual(r1.status, "paused")
        self.assertTrue((self.ws / "b.txt").exists() and not (self.ws / "c.txt").exists())
        # a brand-new agent (simulating a restart) resumes from the database checkpoint
        a2 = self.agent([{"tool": "write_file", "args": {"path": "c.txt", "content": "3"}}, {"final": "done after resume"}])
        r2 = a2.resume(r1.session_id)
        self.assertTrue(r2.success, r2.final)
        self.assertTrue((self.ws / "c.txt").exists())
        resumed_first_msg = a2.router.provider.calls[0]["messages"]
        self.assertTrue(any("a.txt" in m["content"] for m in resumed_first_msg))   # history restored

    def test_cancel_stops_run(self):
        a = self.agent([{"tool": "list_dir", "args": {}}] * 10)
        orig = a.orchestrator.execute_tool
        a.orchestrator.execute_tool = lambda d, s: (a.cancel(), orig(d, s))[1]
        r = a.run("x")
        self.assertEqual(r.status, "cancelled")
        self.assertEqual(a.tasks.summary().get("cancelled"), 1)

    def test_crash_recovery_after_model_failure(self):
        class Boom(MockProvider):
            def complete(self, *a, **k):
                if len(self.calls) >= 1:
                    raise RuntimeError("network down")
                return super().complete(*a, **k)
        a = Agent(provider=Boom([{"tool": "write_file", "args": {"path": "a.txt", "content": "1"}}]),
                  workspace=self.ws, preset="standard", plan=False, db=self.db)
        r = a.run("do it")
        self.assertEqual(r.status, "failed")
        self.assertTrue(r.resumable)
        a2 = self.agent([{"final": "recovered"}])
        self.assertTrue(a2.resume(r.session_id).success)

    def test_loop_is_stopped(self):
        a = self.agent([{"tool": "list_dir", "args": {}}] * 20)
        r = a.run("loop")
        self.assertEqual(r.status, "failed")
        self.assertIn("loop", r.final)
        self.assertLessEqual(len(r.steps), 6)

    def test_time_budget(self):
        a = self.agent([{"tool": "list_dir", "args": {"path": "."}}] * 3, max_seconds=-1)
        a.orchestrator.max_seconds = 0.0001
        import time as _t; _t.sleep(0.01)
        self.assertEqual(a.run("slow").status, "failed")


class TestApprovals(Base):
    def setUp(self):
        super().setUp()
        self._saved = settings.AUTO_APPROVE
        settings.AUTO_APPROVE = False

    def tearDown(self):
        settings.AUTO_APPROVE = self._saved
        super().tearDown()

    def test_consequential_command_needs_approval(self):
        asked = []
        a = self.agent([{"tool": "run_command", "args": {"command": "git push origin main"}}, {"final": "x"}],
                       approver=lambda info: asked.append(info) or False)
        r = a.run("push")
        self.assertEqual(len(asked), 1)
        self.assertIn("NEEDS APPROVAL", r.steps[0].observation)
        self.assertEqual(len(a.audit.denied()), 1)

    def test_no_approver_means_denied(self):
        a = self.agent([{"tool": "run_command", "args": {"command": "rm -r build"}}, {"final": "x"}])
        r = a.run("x")
        self.assertIn("NEEDS APPROVAL", r.steps[0].observation)

    def test_approved_action_runs(self):
        a = self.agent([{"tool": "run_command", "args": {"command": "rm -r build"}}, {"final": "x"}],
                       approver=lambda info: True)
        (self.ws / "build").mkdir()
        r = a.run("clean")
        self.assertTrue(r.steps[0].ok, r.steps[0].observation)
        self.assertFalse((self.ws / "build").exists())

    def test_deploy_always_asks_even_with_auto_approve(self):
        settings.AUTO_APPROVE = True
        a = self.agent([{"tool": "deploy", "args": {}}, {"final": "x"}], preset="full")
        r = a.run("deploy")
        self.assertIn("NEEDS APPROVAL", r.steps[0].observation)


if __name__ == "__main__":
    unittest.main()
