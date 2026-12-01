"""Parsers, project index, testing lab, scanners."""
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from coding.parsers import parse_file
from coding.project_index import ProjectIndex
from execution.terminal import Terminal
from security.policy_engine import PolicyEngine
from security.scanner import SecurityScanner
from storage.database import Database
from testing.accessibility import AccessibilityScanner
from testing.test_lab import TestLab as Lab


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.db = Database(":memory:")
        self.policy = PolicyEngine(self.ws)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def put(self, rel, text):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p


class TestParsers(unittest.TestCase):
    def test_python(self):
        p = parse_file("a.py", '"""Doc."""\nimport os\nfrom .x import y\nLIMIT = 1\n\n@deco\ndef f(a: int, b=2) -> str:\n    """Fn."""\n    return "x"\n\nclass C(B):\n    def m(self): pass\n\nif __name__ == "__main__":\n    f(1)\n')
        names = {(s.kind, s.name) for s in p.symbols}
        self.assertTrue({("function", "f"), ("class", "C"), ("method", "m"), ("constant", "LIMIT")} <= names)
        self.assertTrue(p.is_entry); self.assertEqual(p.summary, "Doc.")
        self.assertEqual([i.level for i in p.imports], [0, 1])
        self.assertIn("-> str", next(s for s in p.symbols if s.name == "f").signature)

    def test_other_languages(self):
        ts = parse_file("a.ts", "import x from './x';\nexport function add(a, b) {\n  return a + b;\n}\nexport const sum = (a, b) => a + b;\nclass K {}\n")
        self.assertEqual({s.name for s in ts.symbols}, {"add", "sum", "K"})
        self.assertEqual(next(s for s in ts.symbols if s.name == "sum").end_line, 5)
        self.assertEqual(ts.imports[0].module, "./x")
        go = parse_file("m.go", 'package main\nimport "fmt"\nfunc main() {}\nfunc (s *S) Run() {}\n')
        self.assertTrue(go.is_entry); self.assertEqual({s.name for s in go.symbols}, {"main", "Run"})
        self.assertEqual(parse_file("l.rs", "mod util;\npub fn run() {}\n").imports[0].module, "mod::util")
        self.assertTrue(parse_file("A.java", "public class A { public static void main(String[] a) { } }").is_entry)
        self.assertTrue(parse_file("bad.py", "def (:").syntax_error)


class TestIndex(Base):
    def project(self):
        self.put("app/__init__.py", "")
        self.put("app/main.py", '"""Entry."""\nfrom app import util\nfrom .models import User\n\ndef run():\n    return util.helper(User())\n\nif __name__ == "__main__":\n    run()\n')
        self.put("app/util.py", "from app.models import User\n\ndef helper(u):\n    return u\n")
        self.put("app/models.py", "from app import util\n\nclass User:\n    pass\n")                    # cycle util <-> models
        self.put("app/old.py", "def legacy_thing():\n    value = 1\n    return value\n")                                    # never imported
        self.put("tests/test_main.py", "from app.main import run\n\ndef test_run():\n    assert run()\n")
        self.put(".env", "SECRET_KEY=abcdef123456789\n")
        return ProjectIndex(self.db, self.policy)

    def test_incremental_update(self):
        ix = self.project()
        r1 = ix.update(); self.assertGreater(r1["reparsed"], 0)
        r2 = ix.update(); self.assertEqual((r2["reparsed"], r2["removed"]), (0, 0))
        self.put("app/util.py", "def helper(u):\n    return 2\n")
        self.assertEqual(ix.update()["reparsed"], 1)
        (self.ws / "app" / "old.py").unlink()
        self.assertEqual(ix.update()["removed"], 1)

    def test_secrets_are_never_indexed(self):
        ix = self.project(); ix.update()
        self.assertNotIn(".env", [f["path"] for f in ix.files()])

    def test_graph_cycles_impact_orphans(self):
        ix = self.project(); ix.update()
        self.assertIn("app/util.py", ix.dependencies("app/main.py"))
        self.assertIn("app/main.py", ix.dependents("app/util.py"))
        self.assertEqual(ix.cycles(), [["app/models.py", "app/util.py"]])
        self.assertIn("app/main.py", ix.impact("app/models.py"))
        self.assertEqual(ix.orphans(), ["app/old.py"])
        self.assertEqual(ix.entry_points(), ["app/main.py"])

    def test_duplicates_and_dead_code(self):
        body = "    total = 0\n    for x in items:\n        if x > 0:\n            total += x\n        else:\n            total -= 1\n    return total\n"
        self.put("a.py", "def sum_pos(items):\n" + body)
        self.put("b.py", "def count_up(values):\n" + body.replace("items", "values").replace("x", "v").replace("total", "acc"))
        self.put("c.py", "def other(items):\n    return [i * 2 for i in items]\n\nprint(other([1]))\n")
        ix = ProjectIndex(self.db, self.policy); ix.update()
        dups = [d for d in ix.find_duplicates() if d["kind"] == "function"]
        self.assertEqual(len(dups), 1)
        self.assertEqual(len(dups[0]["locations"]), 2)
        names = {d["name"] for d in ix.dead_code()}
        self.assertTrue({"sum_pos", "count_up"} <= names); self.assertNotIn("other", names)

    def test_frameworks_and_dependencies(self):
        self.put("requirements.txt", "flask==3.0\nrequests\n")
        self.put("package.json", '{"dependencies": {"react": "18"}, "devDependencies": {"jest": "29"}}')
        self.put("app.py", "from flask import Flask\n")
        ix = ProjectIndex(self.db, self.policy); ix.update()
        self.assertTrue({"Flask", "React", "Jest", "requests"} <= set(ix.frameworks()))
        self.assertEqual(ix.dependency_files()["requirements.txt"]["unpinned"], ["requests"])

    def test_search_finds_concepts_and_stays_fresh(self):
        ix = self.project(); ix.update()
        self.put("app/billing.py", '"""Invoice and payment handling."""\n\ndef charge_customer(card, amount):\n    """Charge a credit card for an invoice."""\n    return amount\n')
        hits = ix.search("charge a credit card invoice")                 # no explicit update(): freshness check must notice
        self.assertEqual(hits[0]["path"], "app/billing.py")
        self.assertEqual(hits[0]["name"], "charge_customer")

    def test_retrieve_context_respects_budget_and_is_smaller_than_files(self):
        ix = self.project(); ix.update()
        ctx = ix.retrieve_context("user models helper", budget_chars=300)
        self.assertLessEqual(len(ctx), 400)

    def test_git_history(self):
        ix = ProjectIndex(self.db, self.policy)
        self.assertFalse(ix.git_history()["repo"])
        self.put("a.py", "x = 1\n")
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin"}
        for cmd in (["init"], ["add", "-A"], ["commit", "-m", "first commit"]):
            subprocess.run(["git", *cmd], cwd=self.ws, env=env, capture_output=True)
        g = ix.git_history()
        self.assertTrue(g["repo"]); self.assertEqual(g["commits"][0]["subject"], "first commit")

    def test_overview_mentions_key_facts(self):
        ix = self.project()
        text = ix.overview()
        for needle in ("python", "app/main.py", "Import cycles: 1 found", "app/old.py"):
            self.assertIn(needle, text)


class TestLabRuns(Base):
    def lab(self):
        return Lab(self.db, Terminal(self.policy), self.policy)

    def test_parsers(self):
        py = Lab.parse_pytest("PASSED t.py::test_a\nFAILED t.py::test_b - assert 1 == 2\nSKIPPED [1] t.py:3: no\n")
        self.assertEqual([(o.name, o.status) for o in py], [("t.py::test_a", "passed"), ("t.py::test_b", "failed"), ("t.py:3", "skipped")])
        ut = Lab.parse_unittest("test_a (m.T.test_a) ... ok\ntest_b (m.T.test_b) ... FAIL\ntest_c (m.T.test_c) ... ERROR\ntest_d (m.T.test_d) ... skipped 'x'\n")
        self.assertEqual([o.status for o in ut], ["passed", "failed", "error", "skipped"])
        self.assertEqual(Lab.parse_go("--- PASS: TestA (0.01s)\n--- FAIL: TestB (0.02s)\n")[1].status, "failed")

    def test_real_runs_history_and_regression(self):
        self.put("calc.py", "def add(a, b):\n    return a + b\n")
        self.put("tests/test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n")
        lab = self.lab(); lab.session_id = "s1"
        r1 = lab.run("tests")
        self.assertEqual((r1.status, r1.executed), ("passed", 2))
        self.assertTrue(lab.verified("s1")[0])
        self.put("calc.py", "def add(a, b):\n    return a - b\n")
        r2 = lab.run("tests")
        self.assertEqual(r2.status, "failed")
        self.assertEqual(lab.regressions("s1"), ["tests/test_calc.py::test_add"])
        self.assertFalse(lab.verified("s1")[0])
        self.assertIn("FAILED", lab.history()); self.assertIn("failed", lab.history("test_add"))
        self.assertEqual(self.db.query("SELECT COUNT(*) n FROM test_runs")[0]["n"], 2)
        self.assertIn("python", self.db.query("SELECT env FROM test_runs")[0]["env"])

    def test_no_tests_is_not_a_pass(self):
        self.put("x.py", "x = 1\n")
        lab = self.lab(); lab.session_id = "s"
        self.assertEqual(lab.run(".").status, "not_run")
        self.assertFalse(lab.verified("s")[0])
        self.assertEqual(Lab(self.db, Terminal(self.policy), self.policy).verified("other")[1], "no test run was recorded")

    def test_collection_error_is_error_not_pass(self):
        self.put("tests/test_bad.py", "import does_not_exist\n\ndef test_x():\n    pass\n")
        r = self.lab().run("tests")
        self.assertIn(r.status, ("failed", "error")); self.assertNotEqual(r.status, "passed")

    def test_propose_is_never_a_result(self):
        self.put("calc.py", "def add(a, b):\n    '''Add.'''\n    return a + b\n")
        ix = ProjectIndex(self.db, self.policy); ix.update()
        props = self.lab().propose(ix)
        self.assertEqual(props[0]["status"], "not_run")
        self.assertEqual(self.db.query("SELECT COUNT(*) n FROM test_results")[0]["n"], 0)


class TestScanners(Base):
    def test_security_findings_and_redaction(self):
        self.put("app.py", 'import subprocess, yaml, pickle, hashlib\nAPI_KEY = "sk-live-abcdefghijklmnopqrstuvwx"\npassword = "changeme-example"\n'
                 'def f(cmd, db, d):\n    subprocess.run(cmd, shell=True)\n    yaml.load(d)\n    pickle.loads(d)\n    eval(d)\n    hashlib.md5(d)\n'
                 '    db.execute("SELECT * FROM t WHERE id=" + d)\n    requests.get(u, verify=False)\n')
        self.put(".env", "TOKEN=should-not-be-read-0123456789\n")
        text = SecurityScanner(self.policy).report(".")
        for rule in ("py-shell-true", "py-yaml-load", "py-deserialize", "py-eval", "py-weak-hash", "py-sql-injection", "py-tls-off", "hardcoded-secret"):
            self.assertIn(rule, text)
        self.assertNotIn("abcdefghijklmnopqrstuvwx", text)                 # secret values are redacted
        self.assertNotIn("should-not-be-read", text)
        self.assertEqual(text.count("hardcoded-secret"), 1)                # the placeholder 'changeme-example' is ignored

    def test_clean_code_has_no_findings(self):
        self.put("ok.py", "import subprocess\n\ndef f(a):\n    return subprocess.run(['ls', a], check=True)\n")
        n, findings = SecurityScanner(self.policy).scan(".")
        self.assertEqual(findings, [])

    def test_js_rules(self):
        self.put("a.js", "el.innerHTML = userInput;\neval(x);\n")
        _, f = SecurityScanner(self.policy).scan(".")
        self.assertEqual({x.rule for x in f}, {"js-xss", "js-eval"})

    def test_accessibility(self):
        bad = "<html><body><img src=a.png><input type=text><a href='#'></a><h1>x</h1><h3>y</h3><button></button></body></html>"
        out = AccessibilityScanner(self.policy).scan_html("p.html", bad)
        text = "\n".join(out)
        for rule in ("img-alt", "form-label", "html-lang", "page-title", "heading-order", "button-name", "a-name"):
            self.assertIn(rule, text)
        good = ("<html lang=en><head><title>T</title><meta name=viewport content='width=device-width'></head><body><h1>A</h1>"
                "<label for=n>Name</label><input id=n><img src=a.png alt='logo'><a href='/x'>Go</a></body></html>")
        self.assertEqual(AccessibilityScanner(self.policy).scan_html("g.html", good), [])


class TestExecutionBoundary(Base):
    def test_secrets_not_in_child_env_and_network_blocked(self):
        import os
        os.environ["RAHL_TEST_SECRET_TOKEN"] = "hunter2"
        self.addCleanup(os.environ.pop, "RAHL_TEST_SECRET_TOKEN", None)
        t = Terminal(self.policy)
        self.assertNotIn("hunter2", t.run("env").stdout)
        if t.backend in ("namespace", "bwrap"):
            r = t.run("""python3 -c "import socket; socket.create_connection(('1.1.1.1',53),2)" """, timeout=15)
            self.assertFalse(r.ok)
        else:
            self.skipTest("no network-isolation backend on this machine")

    def test_policy_blocks_escapes(self):
        for cmd in ("cat /etc/shadow", "cat ../x", "ls ~/.ssh", "cat .env", "echo hi > /etc/x", "echo a >> ~/x", "rm -rf /", "sudo ls"):
            self.assertFalse(self.policy.is_command_allowed(cmd), cmd)
        for cmd in ("ls -la", "echo hi > out.txt", "python3 x.py 2>&1 | head", "cat .env.example", "ls > /dev/null 2>&1"):
            self.assertTrue(self.policy.is_command_allowed(cmd), cmd)

    def test_allowlist_mode(self):
        p = PolicyEngine(self.ws, command_mode="allowlist")
        self.assertTrue(p.is_command_allowed("python3 -c 'print(1)'"))
        self.assertFalse(p.is_command_allowed("nc -l 9999"))
        self.assertFalse(p.is_command_allowed("echo $(whoami)"))

    def test_sensitive_files_blocked_for_read_tool(self):
        from tools.filesystem import FileSystemTool
        self.put(".env", "K=v\n"); self.put(".env.example", "K=\n")
        fs = FileSystemTool(self.policy)
        self.assertEqual(fs.read_file(".env.example"), "K=\n")
        with self.assertRaises(Exception):
            fs.read_file(".env")

    def test_cancel_and_timeout(self):
        t = Terminal(self.policy); out = []
        th = threading.Thread(target=lambda: out.append(t.run("sleep 30", timeout=60))); th.start()
        time.sleep(0.5); t.cancel_all(); th.join(5)
        self.assertTrue(out[0].cancelled); self.assertLess(out[0].duration, 3)
        t.reset_cancel()
        t0 = time.time(); r = t.run("sleep 60 & sleep 60", timeout=1)
        self.assertTrue(r.timed_out); self.assertLess(time.time() - t0, 4)

    def test_sandbox_limits(self):
        from execution.sandbox import Sandbox
        sb = Sandbox(self.policy)
        self.assertEqual(sb.run_python("print(6*7)").stdout.strip(), "42")
        self.assertFalse(sb.run_python("x = [0] * 10**9").ok)
        self.assertFalse(sb.run_python("while True: pass", timeout=1).ok)

    def test_executions_are_logged(self):
        t = Terminal(self.policy, db=self.db); t.session_id = "s"
        t.run("echo hi")
        row = self.db.query("SELECT * FROM executions")[0]
        self.assertEqual((row["session_id"], row["returncode"]), ("s", 0)); self.assertIn("hi", row["stdout"])


if __name__ == "__main__":
    unittest.main()
