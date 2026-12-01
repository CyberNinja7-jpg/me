"""Specialist agents, message bus, coordinator: roles, scopes, parallelism, recovery, dedupe, memory."""
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agents.bus import MessageBus
from agents.roles import ROLES
from agents.specialist import SpecialistAgent
from brain.response_engine import MockProvider
from core.agent import Agent
from core.task_manager import TaskState
from storage.database import Database


class RoleMock:
    """Thread-safe scripted model keyed by the agent's role. script[role] = list of replies (dict/str/callable)."""

    def __init__(self, script, delay=0.0, default=None):
        self.script = {k: list(v) for k, v in script.items()}
        self.delay = delay
        self.lock = threading.Lock()
        self.seen = []                      # (role, first user message)
        self.default = default

    def __call__(self, system, messages):
        m = re.search(r"\(role '(\w+)'\)", system or "")
        role = m.group(1) if m else "main"
        with self.lock:
            self.seen.append((role, messages[0]["content"], len(messages)))
            q = self.script.get(role, [])
            reply = q.pop(0) if q else (self.default or {"final": "nothing more to do"})
        if self.delay:
            time.sleep(self.delay)
        return reply(system, messages) if callable(reply) else reply

    def briefs(self, role):
        return [b for r, b, _ in self.seen if r == role]


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.db = Database(":memory:")

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def make(self, script, delay=0.0, preset="standard", **kw):
        self.mock = RoleMock(script, delay)
        self.agent = Agent(provider=MockProvider(responder=self.mock), workspace=self.ws, preset=preset,
                           plan=False, db=self.db, **kw)
        return self.agent


class TestRoles(Base):
    def test_ten_roles_defined(self):
        self.assertEqual(set(ROLES), {"architect", "coder", "debugger", "tester", "security", "research",
                                      "reviewer", "ui_ux", "performance", "memory"})

    def test_read_only_roles_have_no_writing_tools(self):
        agent = self.make({})
        ctx = agent.agent_context(MessageBus())
        for name in ("security", "reviewer", "performance"):
            reg = SpecialistAgent(name, ctx).build_registry()
            writers = [n for n in reg.names() if reg.get(n).writes]
            self.assertEqual(writers, [], f"{name} must not have write tools")

    def test_misconfigured_read_only_role_is_still_stripped(self):
        from agents.roles import Role
        agent = self.make({})
        sneaky = Role("sneaky", "Sneaky", "x", ("read_file", "write_file", "delete_file", "edit_file"), ("read_files",))
        reg = SpecialistAgent(sneaky, agent.agent_context(MessageBus())).build_registry()
        self.assertEqual([n for n in reg.names() if reg.get(n).writes], [])
        self.assertIn("read_file", reg.names())

    def test_tester_can_only_write_tests(self):
        agent = self.make({"tester": [
            {"tool": "write_file", "args": {"path": "src.py", "content": "x=1"}},
            {"tool": "write_file", "args": {"path": "tests/test_x.py", "content": "def test_a():\n    assert 1\n"}},
            {"final": "wrote a test"}]})
        res = SpecialistAgent("tester", agent.agent_context(MessageBus())).run("write tests")
        self.assertTrue(res.success)
        self.assertFalse((self.ws / "src.py").exists())
        self.assertTrue((self.ws / "tests" / "test_x.py").exists())
        self.assertEqual(res.denied, 1)
        self.assertEqual(res.files_changed, ["tests/test_x.py"])

    def test_role_permissions_intersect_with_granted(self):
        agent = self.make({"coder": [{"tool": "write_file", "args": {"path": "a.py", "content": "x"}},
                                     {"final": "x"}]}, preset="readonly")
        res = SpecialistAgent("coder", agent.agent_context(MessageBus())).run("write")
        self.assertEqual(res.denied, 1)                         # the role may write, the user did not grant it
        self.assertFalse((self.ws / "a.py").exists())

    def test_architect_writes_docs_only(self):
        agent = self.make({"architect": [
            {"tool": "write_file", "args": {"path": "app.py", "content": "x"}},
            {"tool": "write_file", "args": {"path": "docs/ARCHITECTURE.md", "content": "# Design"}},
            {"final": "PLAN:\n1. build core\n2. build cli\nTECH: python stdlib\nRISKS: none"}]})
        res = SpecialistAgent("architect", agent.agent_context(MessageBus())).run("design")
        self.assertTrue((self.ws / "docs" / "ARCHITECTURE.md").exists() and not (self.ws / "app.py").exists())
        self.assertEqual(res.data["plan"], ["build core", "build cli"])

    def test_verdict_parsing(self):
        r = ROLES["reviewer"].parse("VERDICT: CHANGES_REQUESTED\n- a.py:3 bug -> fix\n- b.py:9 style -> rename")
        self.assertEqual(r["verdict"], "CHANGES_REQUESTED"); self.assertEqual(len(r["issues"]), 2)
        self.assertEqual(ROLES["security"].parse("RISK: HIGH\n- x.py:1 eval -> remove")["risk"], "HIGH")
        self.assertEqual(ROLES["reviewer"].parse("looks fine"), {})


class TestCoordinator(Base):
    def test_dag_order_results_flow_and_memory(self):
        agent = self.make({
            "architect": [{"final": "PLAN:\n1. write hello.py\nTECH: python\nRISKS: none"}],
            "coder": [{"tool": "write_file", "args": {"path": "hello.py", "content": "print('hi')\n"}},
                      {"final": "created hello.py"}],
            "reviewer": [{"final": "VERDICT: APPROVE\n"}]})
        co = agent.make_coordinator()
        a = co.add_task("Design", "architect", "design a hello app")
        c = co.add_task("Implement", "coder", "build it", depends_on=[a])
        r = co.add_task("Review", "reviewer", "review it", depends_on=[c])
        summary = co.run_all()
        self.assertEqual(summary["tasks"], {"completed": 3})
        self.assertIn("created hello.py", self.mock.briefs("reviewer")[0])     # dependency result reached the reviewer
        self.assertIn("write hello.py", self.mock.briefs("coder")[0])          # architect's plan reached the coder
        self.assertTrue(any(m.kind == "result" for m in agent.bus.history()))
        self.assertIn("hello.py", " ".join(agent.memory.recall("hello.py created")))   # memory agent recorded it
        rows = self.db.query("SELECT role, status FROM agent_runs ORDER BY started")
        self.assertEqual([x["role"] for x in rows], ["architect", "coder", "reviewer"])
        self.assertTrue(all(x["status"] == "done" for x in rows))

    def test_read_only_agents_run_in_parallel(self):
        agent = self.make({"reviewer": [{"final": "VERDICT: APPROVE"}],
                           "security": [{"final": "RISK: NONE"}],
                           "performance": [{"final": "measured nothing"}]}, delay=0.4)
        co = agent.make_coordinator(max_parallel=3)
        for t, role in (("Review", "reviewer"), ("Audit", "security"), ("Perf", "performance")):
            co.add_task(t, role)
        t0 = time.time()
        co.run_all()
        self.assertLess(time.time() - t0, 0.95)       # serial would take >= 1.2s
        self.assertEqual(co.tasks.summary(), {"completed": 3})

    def test_editors_never_overlap(self):
        active, overlap = [0], []
        lock = threading.Lock()

        def slow_final(system, messages):
            with lock:
                active[0] += 1
                overlap.append(active[0])
            time.sleep(0.2)
            with lock:
                active[0] -= 1
            return {"final": "done"}
        agent = self.make({"coder": [slow_final, slow_final], "debugger": [slow_final]}, delay=0)
        co = agent.make_coordinator(max_parallel=3)
        co.add_task("Code A", "coder"); co.add_task("Code B", "coder", "different"); co.add_task("Fix", "debugger")
        co.run_all()
        self.assertEqual(max(overlap), 1)

    def test_failure_is_retried_with_context_then_reassigned(self):
        bad = "this is not json"
        agent = self.make({"coder": [bad, bad, bad, bad, bad, bad],             # coder never produces valid output
                           "debugger": [{"final": "fixed it as the debugger"}]})
        co = agent.make_coordinator()
        t = co.add_task("Implement", "coder", "build")
        co.run_all()
        self.assertEqual(t.state, TaskState.COMPLETED)
        self.assertEqual(t.attempts, 3)
        self.assertEqual(co.meta[t.id].role, "debugger")                         # reassigned after two failures
        self.assertTrue(any("PREVIOUS ATTEMPT FAILED" in b for b in self.mock.briefs("debugger")))
        self.assertTrue(any(e["event"] == "agent_reassigned" for e in co.timeline))

    def test_permanent_failure_blocks_dependents_but_not_unrelated_work(self):
        bad = "garbage"
        agent = self.make({"coder": [bad] * 20, "debugger": [bad] * 20, "reviewer": [{"final": "VERDICT: APPROVE"}]})
        co = agent.make_coordinator()
        c = co.add_task("Implement", "coder")
        r = co.add_task("Review impl", "reviewer", depends_on=[c])
        other = co.add_task("Independent review", "reviewer", "other thing")
        co.run_all()
        self.assertEqual(c.state, TaskState.FAILED)
        self.assertEqual(r.state, TaskState.CANCELLED)
        self.assertEqual(other.state, TaskState.COMPLETED)

    def test_agent_crash_does_not_kill_workflow(self):
        def boom(system, messages):
            raise RuntimeError("provider exploded")
        agent = self.make({"reviewer": [boom, boom, boom], "security": [{"final": "RISK: LOW\n- x -> y"}]})
        co = agent.make_coordinator()
        a = co.add_task("Review", "reviewer"); b = co.add_task("Audit", "security")
        co.run_all()
        self.assertEqual(a.state, TaskState.FAILED)
        self.assertEqual(b.state, TaskState.COMPLETED)

    def test_review_without_verdict_is_rejected_then_retried(self):
        agent = self.make({"reviewer": [{"final": "looks fine to me"}, {"final": "VERDICT: APPROVE"}]})
        co = agent.make_coordinator()
        t = co.add_task("Review", "reviewer")
        co.run_all()
        self.assertEqual(t.state, TaskState.COMPLETED); self.assertEqual(t.attempts, 2)

    def test_request_analysis_becomes_deduped_followup(self):
        ask = {"tool": "request_analysis", "args": {"role": "security", "question": "is the login safe?"}}
        agent = self.make({
            "coder": [ask, ask, {"final": "done"}],                                # asks twice
            "security": [{"final": "RISK: LOW\n- none -> none"}]})
        co = agent.make_coordinator()
        co.add_task("Implement", "coder")
        co.run_all()
        followups = [t for t in co.tasks.all() if "asks:" in t.title]
        self.assertEqual(len(followups), 1)                                       # duplicate request not scheduled twice
        self.assertEqual(followups[0].state, TaskState.COMPLETED)
        self.assertEqual(len(co.ctx.bus.pending_requests()), 0)

    def test_request_budget(self):
        qs = [{"tool": "request_analysis", "args": {"role": "security", "question": f"q{i}"}} for i in range(6)]
        agent = self.make({"coder": qs + [{"final": "done"}], "security": [{"final": "RISK: NONE"}] * 6})
        co = agent.make_coordinator(max_requests=2)
        co.add_task("Implement", "coder")
        co.run_all()
        self.assertLessEqual(len([t for t in co.tasks.all() if "asks:" in t.title]), 2)

    def test_agent_run_budget(self):
        agent = self.make({"reviewer": [{"final": "VERDICT: APPROVE"}] * 5})
        co = agent.make_coordinator(max_agent_runs=2)
        for i in range(4):
            co.add_task(f"Review {i}", "reviewer", f"unique {i}")
        co.run_all()
        s = co.tasks.summary()
        self.assertEqual(s.get("completed"), 2); self.assertEqual(s.get("cancelled"), 2)

    def test_identical_analysis_is_not_repeated_but_edits_invalidate(self):
        agent = self.make({"reviewer": [{"final": "VERDICT: APPROVE"}] * 4,
                           "coder": [{"tool": "write_file", "args": {"path": "a.py", "content": "x=1\n"}},
                                     {"final": "wrote a.py"}]})
        co = agent.make_coordinator(max_parallel=1)
        r1 = co.add_task("Review", "reviewer", "same")
        r2 = co.add_task("Review", "reviewer", "same", depends_on=[r1])            # identical -> reused
        c = co.add_task("Implement", "coder", depends_on=[r2])
        r3 = co.add_task("Review", "reviewer", "same", depends_on=[c])             # after an edit -> must re-run
        co.run_all()
        reviewer_runs = [r for r, _, _ in self.mock.seen if r == "reviewer"]
        self.assertEqual(len(reviewer_runs), 2)
        self.assertTrue(co.results[r2.id].reused); self.assertFalse(co.results[r3.id].reused)

    def test_cancel_stops_workflow(self):
        agent = self.make({"reviewer": [{"tool": "list_dir", "args": {}}] * 5}, delay=0.2)
        co = agent.make_coordinator()
        a = co.add_task("Review", "reviewer"); b = co.add_task("Audit", "security", depends_on=[a])
        threading.Timer(0.3, co.cancel).start()
        t0 = time.time()
        co.run_all()
        self.assertLess(time.time() - t0, 5)
        self.assertIn(b.state, (TaskState.CANCELLED,))

    def test_snapshot_and_restore_keeps_finished_work(self):
        agent = self.make({"reviewer": [{"final": "VERDICT: APPROVE"}], "security": [{"final": "RISK: NONE"}]})
        co = agent.make_coordinator()
        a = co.add_task("Review", "reviewer"); b = co.add_task("Audit", "security", depends_on=[a])
        co.run_all()
        snap = co.snapshot()
        snap["tasks"]["tasks"][1]["state"] = "in_progress"                         # simulate a crash mid-task
        agent2 = self.make({"security": [{"final": "RISK: LOW\n- a -> b"}]})
        co2 = agent2.make_coordinator()
        co2.restore(json.loads(json.dumps(snap)))
        co2.run_all()
        self.assertEqual(co2.tasks.summary(), {"completed": 2})
        self.assertEqual(len([r for r, _, _ in self.mock.seen if r == "reviewer"]), 0)   # finished work not redone

    def test_status_board(self):
        agent = self.make({"reviewer": [{"final": "VERDICT: APPROVE"}]})
        co = agent.make_coordinator()
        co.add_task("Review", "reviewer")
        co.run_all()
        board = {a["role"]: a for a in co.status_board()}
        self.assertEqual(board["reviewer"]["status"], "done"); self.assertEqual(board["reviewer"]["runs"], 1)
        self.assertIn("reviewer", co.render_board())


class TestMessageBus(unittest.TestCase):
    def test_inbox_filtering_and_persistence(self):
        db = Database(":memory:"); self.addCleanup(db.close)
        bus = MessageBus(db, "w1")
        seen = []
        bus.subscribe(seen.append)
        bus.post("coder", "reviewer", "request", "look", "please look at a.py")
        bus.post("coder", "*", "decision", "use sqlite", "chosen for simplicity")
        bus.post("coder", "security", "finding", "x", "y")
        self.assertEqual(len(bus.inbox("reviewer")), 2)
        self.assertEqual(len(bus.inbox("reviewer", kinds=("request",))), 1)
        self.assertEqual(len(seen), 3)
        self.assertEqual(db.query("SELECT COUNT(*) n FROM agent_messages")[0]["n"], 3)
        with self.assertRaises(ValueError):
            bus.post("a", "b", "gossip", "t", "b")


if __name__ == "__main__":
    unittest.main()


class TestOneFilePerAgent(unittest.TestCase):
    def test_every_agent_is_defined_in_its_own_file(self):
        import importlib
        from pathlib import Path
        from agents.roles import ROLES
        team = Path(__file__).resolve().parent.parent / "agents" / "team"
        for name, role in ROLES.items():
            self.assertTrue((team / f"{name}.py").exists(), name)
            self.assertIs(importlib.import_module(f"agents.team.{name}").ROLE, role)
        self.assertNotIn("architect", (Path(__file__).resolve().parent.parent / "agents" / "roles.py").read_text().split("ROLES =")[0].replace("import architect", ""))
