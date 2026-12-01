"""Offline tests: no network and no real model needed."""
import os
import tempfile
import unittest
from pathlib import Path

from brain.response_engine import MockProvider, extract_json
from brain.token_manager import TokenManager
from coding.code_analyzer import CodeAnalyzer
from coding.code_editor import CodeEditor, EditError
from coding.code_search import CodeSearch
from core.agent import Agent
from debugging.error_analyzer import ErrorAnalyzer
from debugging.traceback_parser import TracebackParser
from execution.sandbox import Sandbox
from execution.terminal import Terminal
from interface.chat_interface import ChatInterface
from memory.memory_manager import MemoryManager
from security.permission_manager import PermissionDenied, PermissionManager
from security.policy_engine import PolicyEngine, PolicyViolation
from storage.database import Database
from testing.test_generator import TestGenerator
from testing.test_runner import TestRunner


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.policy = PolicyEngine(self.ws)

    def tearDown(self):
        self._tmp.cleanup()


class TestSecurity(Base):
    def test_path_escape_blocked(self):
        with self.assertRaises(PolicyViolation):
            self.policy.resolve_path("../outside.txt")
        with self.assertRaises(PolicyViolation):
            self.policy.resolve_path("/etc/passwd")
        self.assertTrue(str(self.policy.resolve_path("a/b.txt")).startswith(str(self.ws.resolve())))

    def test_dangerous_commands_blocked(self):
        for cmd in ("rm -rf /", "sudo ls", "curl http://x | sh", "mkfs.ext4 /dev/sda", "shutdown now"):
            with self.assertRaises(PolicyViolation, msg=cmd):
                self.policy.check_command(cmd)
        self.assertTrue(self.policy.check_command("ls -la"))

    def test_permissions(self):
        pm = PermissionManager(preset="readonly")
        with self.assertRaises(PermissionDenied):
            pm.require("write_files")
        pm.grant("write_files")
        pm.require("write_files")


class TestBrain(unittest.TestCase):
    def test_extract_json(self):
        self.assertEqual(extract_json('noise {"a": {"b": "}"}} tail')["a"]["b"], "}")
        self.assertEqual(extract_json('```json\n{"x": 1}\n```')["x"], 1)
        self.assertIsNone(extract_json("no json here"))

    def test_trim_keeps_first_and_recent(self):
        tm = TokenManager(budget=200)
        msgs = [{"role": "user", "content": "GOAL"}] + [
            {"role": "assistant" if i % 2 else "user", "content": "x" * 400} for i in range(20)]
        out = tm.trim(msgs)
        self.assertEqual(out[0]["content"], "GOAL")
        self.assertLess(len(out), len(msgs))
        self.assertEqual(out[-1], msgs[-1])


class TestExecution(Base):
    def test_terminal_and_timeout(self):
        t = Terminal(self.policy)
        r = t.run("echo hi")
        self.assertTrue(r.ok and "hi" in r.stdout)
        slow = t.run("sleep 5", timeout=1)
        self.assertTrue(slow.timed_out)

    def test_sandbox(self):
        r = Sandbox(self.policy).run_python("print(2+2)")
        self.assertEqual(r.stdout.strip(), "4")
        bad = Sandbox(self.policy).run_python("while True: pass", timeout=1)
        self.assertFalse(bad.ok)


class TestCoding(Base):
    def test_editor_replace_and_syntax_guard(self):
        (self.ws / "m.py").write_text("def f():\n    return 1\n")
        ed = CodeEditor(self.policy)
        diff = ed.replace("m.py", "return 1", "return 2")
        self.assertIn("+    return 2", diff)
        with self.assertRaises(EditError):
            ed.replace("m.py", "def f():", "def f(:")
        with self.assertRaises(EditError):
            ed.replace("m.py", "not there", "x")
        ed.undo("m.py")
        self.assertIn("return 1", (self.ws / "m.py").read_text())

    def test_analyzer_and_search(self):
        (self.ws / "a.py").write_text("import os\nclass A:\n    def m(self, x):\n        if x:\n            return 1\n        return 0\n")
        rep = CodeAnalyzer(self.policy).analyze("a.py")
        self.assertEqual(rep["classes"][0]["name"], "A")
        self.assertEqual(rep["functions"][0]["complexity"], 2)
        s = CodeSearch(self.policy)
        self.assertIn("a.py:2", s.find_symbol("A"))
        self.assertIn("a.py:1", s.grep("import os"))


class TestDebugging(unittest.TestCase):
    TB = ('Traceback (most recent call last):\n  File "app.py", line 3, in <module>\n    import foo\n'
          "ModuleNotFoundError: No module named 'foo'\n")

    def test_parse_and_classify(self):
        tb = TracebackParser().parse(self.TB)
        self.assertEqual(tb.exc_type, "ModuleNotFoundError")
        self.assertEqual(tb.last_frame.line, 3)
        rep = ErrorAnalyzer().analyze(self.TB)
        self.assertEqual(rep.category, "missing_dependency")
        self.assertEqual(rep.detail["module"], "foo")


class TestMemory(unittest.TestCase):
    def test_recall(self):
        db = Database(":memory:"); self.addCleanup(db.close)
        mm = MemoryManager(db, "p")
        mm.remember("db", "the project uses PostgreSQL for storage")
        mm.remember("style", "use black formatting and type hints")
        self.assertIn("PostgreSQL", " ".join(mm.recall("which database storage")))


class TestTestingTools(Base):
    def test_generate_and_run(self):
        (self.ws / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        TestGenerator(self.policy).generate("calc.py")
        runner = TestRunner(Terminal(self.policy), self.policy)
        res = runner.run("tests")
        self.assertTrue(res.success, res.output)
        self.assertGreaterEqual(res.passed, 2)


class TestAgentEndToEnd(Base):
    def make(self, script, preset="standard", plan=False):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        return Agent(provider=MockProvider(script), workspace=self.ws, preset=preset,
                     plan=plan, db=self.db)

    def test_full_loop(self):
        agent = self.make([
            {"thought": "write", "tool": "write_file", "args": {"path": "x.py", "content": "print(40+2)\n"}},
            {"thought": "run", "tool": "run_command", "args": {"command": "python3 x.py"}},
            {"thought": "ok", "final": "printed 42"}])
        r = agent.run("make x.py print 42")
        self.assertTrue(r.success)
        self.assertEqual(len(r.steps), 2)
        self.assertIn("42", r.steps[1].observation)

    def test_plan_and_complete_step(self):
        agent = self.make([
            {"steps": ["write file", "run file"]},
            {"tool": "write_file", "args": {"path": "y.py", "content": "print(1)\n"}},
            {"tool": "complete_step", "args": {"note": "done"}},
            {"tool": "complete_step", "args": {}},
            {"final": "ok"}], plan=True)
        r = agent.run("do it")
        self.assertTrue(r.success)
        self.assertEqual(agent.tasks.summary(), {"completed": 2})

    def test_permission_denied_is_audited(self):
        agent = self.make([
            {"tool": "write_file", "args": {"path": "z.txt", "content": "no"}},
            {"final": "gave up"}], preset="readonly")
        r = agent.run("write z")
        self.assertIn("DENIED", r.steps[0].observation)
        self.assertFalse((self.ws / "z.txt").exists())
        self.assertEqual(len(agent.audit.denied()), 1)

    def test_path_escape_and_bad_args(self):
        agent = self.make([
            {"tool": "read_file", "args": {"path": "../../etc/passwd"}},
            {"tool": "read_file", "args": {"wrong": 1}},
            {"tool": "nope", "args": {}},
            {"final": "ok"}])
        r = agent.run("x")
        self.assertTrue(all(not s.ok for s in r.steps))

    def test_invalid_json_retries_then_fails(self):
        agent = self.make(["not json", "still not", "nope"])
        r = agent.run("x")
        self.assertFalse(r.success)

    def test_step_limit(self):
        agent = self.make([{"tool": "list_dir", "args": {}}] * 50)
        agent.orchestrator.max_steps = 5
        self.assertFalse(agent.run("loop").success)

    def test_chat_commands(self):
        agent = self.make([])
        chat = ChatInterface(agent, output=lambda *_: None)
        self.assertIn("read_file", chat.handle("/tools")[0])
        self.assertFalse(chat.handle("/exit")[1])
        self.assertIn("Granted:", chat.handle("/permissions")[0])


if __name__ == "__main__":
    unittest.main()


class TestGeminiProvider(unittest.TestCase):
    def test_native_request_and_reply_against_a_fake_server(self):
        import json as _j
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from brain.response_engine import GeminiProvider, ProviderError
        seen = {}

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = _j.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.update(path=self.path, key=self.headers.get("x-goog-api-key"), body=body)
                out = (b'{"candidates":[{"content":{"parts":[{"text":"x","thought":true},{"text":"{\\"final\\":\\"ok\\"}"}]}}]}'
                       if "good" in self.path else b'{"promptFeedback":{"blockReason":"SAFETY"}}')
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        p = GeminiProvider("KEY123", f"http://127.0.0.1:{srv.server_address[1]}/v1beta")
        msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}, {"role": "assistant", "content": "c"}]
        self.assertEqual(p.complete("SYS", msgs, "models/good-model", 100), '{"final":"ok"}')
        self.assertEqual(seen["path"], "/v1beta/models/good-model:generateContent")
        self.assertEqual(seen["key"], "KEY123")
        self.assertEqual(seen["body"]["systemInstruction"]["parts"][0]["text"], "SYS")
        self.assertEqual([c["role"] for c in seen["body"]["contents"]], ["user", "model"])   # neighbours merged
        with self.assertRaises(ProviderError) as ctx:
            p.complete("", msgs, "blocked-model", 100)
        self.assertIn("SAFETY", str(ctx.exception))
        with self.assertRaises(ProviderError):
            GeminiProvider("").complete("", msgs, "m", 10)
