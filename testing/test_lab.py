"""Testing lab: runs tests for real and records evidence. Nothing is reported as passed unless it executed.

Every run stores: command, environment, duration, exit code, per-test results with failure evidence.
Statuses are kept strictly apart: PASSED / FAILED / ERROR (executed), SKIPPED (not executed),
and runs with status 'not_run' (nothing was collected). Proposed scenarios are never counted as results.
"""
import json
import platform
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field

EXECUTED = ("passed", "failed", "error")


@dataclass
class TestOutcome:
    __test__ = False
    name: str
    status: str                       # passed | failed | error | skipped
    evidence: str = ""
    duration: float = 0.0
    category: str = "unit"


@dataclass
class LabRun:
    __test__ = False
    id: str
    status: str                       # passed | failed | error | not_run
    category: str
    runner: str
    command: str
    duration: float
    exit_code: int
    results: list = field(default_factory=list)
    output_tail: str = ""
    env: dict = field(default_factory=dict)

    @property
    def counts(self):
        c = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c

    @property
    def executed(self):
        return sum(1 for r in self.results if r.status in EXECUTED)

    def summary(self):
        c = self.counts
        return (f"{self.status.upper()} [{self.runner}, run {self.id}]: executed {self.executed} "
                f"({c['passed']} passed, {c['failed']} failed, {c['error']} errors), {c['skipped']} skipped, "
                f"{self.duration:.2f}s")

    def to_text(self):
        out = [self.summary()]
        for r in self.results:
            if r.status in ("failed", "error"):
                out.append(f"  {r.status.upper()} {r.name}: {r.evidence[:300]}")
        if self.status in ("failed", "error", "not_run"):
            out.append("--- output tail ---\n" + self.output_tail[-2500:])
        return "\n".join(out)


class TestLab:
    __test__ = False

    def __init__(self, db, terminal, policy):
        self.db = db
        self.terminal = terminal
        self.policy = policy
        self.session_id = None
        self._pytest = None

    def has_pytest(self):
        if self._pytest is None:
            self._pytest = subprocess.run([sys.executable, "-c", "import pytest"], capture_output=True).returncode == 0
        return self._pytest

    # ---- parsing ----------------------------------------------------------
    @staticmethod
    def parse_pytest(text, category="unit"):
        out = []
        for m in re.finditer(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\s+(\S+)(?:\s+-\s+(.*))?$", text, re.M):
            st = {"PASSED": "passed", "XPASS": "passed", "XFAIL": "skipped", "SKIPPED": "skipped",
                  "FAILED": "failed", "ERROR": "error"}[m.group(1)]
            out.append(TestOutcome(m.group(2), st, (m.group(3) or "")[:500], category=category))
        for m in re.finditer(r"^SKIPPED\s+\[\d+\]\s+(\S+?):(\d+):\s*(.*)$", text, re.M):    # "SKIPPED [1] file.py:3: reason"
            out.append(TestOutcome(f"{m.group(1)}:{m.group(2)}", "skipped", m.group(3)[:300], category=category))
        return out

    @staticmethod
    def parse_unittest(text, category="unit"):
        out = []
        for m in re.finditer(r"^(\w+) \(([\w.]+)\).*? \.\.\. (ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$", text, re.M):
            word = m.group(3)
            st = ("passed" if word in ("ok", "unexpected success") else "failed" if word == "FAIL"
                  else "error" if word == "ERROR" else "skipped")
            out.append(TestOutcome(m.group(2), st, "" if st == "passed" else word, category=category))
        for blk in re.finditer(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)\n-+\n(.*?)(?=\n={10,}|\n-{10,}\nRan )", text, re.M | re.S):
            for o in out:
                if o.name == blk.group(2) and o.status in ("failed", "error"):
                    o.evidence = blk.group(3).strip().splitlines()[-1][:500] if blk.group(3).strip() else o.evidence
        return out

    @staticmethod
    def parse_go(text, category="unit"):
        return [TestOutcome(m.group(2), {"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}[m.group(1)],
                            category=category, duration=float(m.group(3)))
                for m in re.finditer(r"^\s*--- (PASS|FAIL|SKIP): (\S+) \(([\d.]+)s\)", text, re.M)]

    # ---- running -----------------------------------------------------------
    def _command(self, target):
        ws = self.policy.workspace
        if (ws / "package.json").exists() and not list(ws.rglob("test_*.py")):
            return "npm test --silent", "npm"
        if (ws / "go.mod").exists() and not list(ws.rglob("test_*.py")):
            return "go test ./... -v", "go"
        if self.has_pytest():
            return f"{sys.executable} -m pytest -q -rA --tb=short -p no:cacheprovider {target}", "pytest"
        mod = target[:-3].replace("/", ".") if target.endswith(".py") else None
        return (f"{sys.executable} -m unittest -v {mod}" if mod else
                f"{sys.executable} -m unittest discover -v -s {target} -t ."), "unittest"

    def run(self, path=".", category="unit", timeout=120):
        target = self.policy.relative(self.policy.resolve_path(path))
        command, runner = self._command(target)
        res = self.terminal.run(command, timeout=timeout, env_extra={"PYTHONPATH": str(self.policy.workspace)}, network=False)
        text = res.stdout + "\n" + res.stderr
        results = (self.parse_pytest(text, category) if runner == "pytest" else self.parse_go(text, category)
                   if runner == "go" else self.parse_unittest(text, category) if runner == "unittest" else [])
        run = LabRun(uuid.uuid4().hex[:10], "", category, runner, command, res.duration, res.returncode, results,
                     text[-4000:], {"python": platform.python_version(), "platform": platform.platform(),
                                    "sandbox": res.backend, "cwd": str(self.policy.workspace), "runner": runner})
        executed = run.executed
        if res.timed_out:
            run.status, run.output_tail = "error", text[-3000:] + "\n[test run timed out]"
        elif executed == 0:
            run.status = "error" if res.returncode not in (0, 5) else "not_run"      # nothing executed: never 'passed'
            if runner == "npm" and res.returncode == 0:
                run.status = "passed"
                run.results = [TestOutcome("npm test", "passed", "exit code 0 (per-test detail unavailable)", category=category)]
        elif res.returncode == 0 and run.counts["failed"] == 0 and run.counts["error"] == 0:
            run.status = "passed"
        else:
            run.status = "failed" if run.counts["failed"] or res.returncode else "error"
        self._store(run, target)
        return run

    def _store(self, run, root):
        self.db.execute(
            "INSERT INTO test_runs (id, session_id, root, ts, category, runner, command, env, duration, exit_code, status, note) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.id, self.session_id, root, time.time(), run.category, run.runner, run.command, json.dumps(run.env),
             run.duration, run.exit_code, run.status, run.output_tail))
        self.db.executemany(
            "INSERT INTO test_results (run_id, name, description, category, status, duration, evidence, reason) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(run.id, r.name, "", r.category, r.status, r.duration, r.evidence, "") for r in run.results])

    # ---- queries ----------------------------------------------------------------
    def runs(self, session_id=None, limit=20):
        sql, args = "SELECT * FROM test_runs", ()
        if session_id:
            sql, args = sql + " WHERE session_id=?", (session_id,)
        return self.db.query(sql + " ORDER BY ts DESC, rowid DESC LIMIT ?", args + (limit,))

    def last_run(self, session_id=None):
        rows = self.runs(session_id, 1)
        return rows[0] if rows else None

    def results_of(self, run_id):
        return self.db.query("SELECT name, status, evidence FROM test_results WHERE run_id=?", (run_id,))

    def history(self, name=None, limit=15):
        if name:
            rows = self.db.query(
                "SELECT r.ts, r.id, t.status, t.evidence FROM test_results t JOIN test_runs r ON r.id=t.run_id "
                "WHERE t.name LIKE ? ORDER BY r.ts DESC LIMIT ?", (f"%{name}%", limit))
            return "\n".join(f"{time.strftime('%H:%M:%S', time.localtime(r['ts']))} run {r['id']}: {r['status']}"
                             + (f" ({r['evidence'][:80]})" if r["evidence"] else "") for r in rows) or "No history for that test."
        rows = self.runs(limit=limit)
        return "\n".join(
            f"{time.strftime('%H:%M:%S', time.localtime(r['ts']))} run {r['id']} {r['status'].upper():8} {r['runner']:9} "
            f"{r['duration']:.2f}s  {r['command'][-60:]}" for r in rows) or "No test runs recorded."

    def regressions(self, session_id=None):
        """Tests that passed in the previous run and fail in the latest one."""
        rows = self.runs(session_id, 2)
        if len(rows) < 2:
            return []
        now = {r["name"]: r["status"] for r in self.results_of(rows[0]["id"])}
        before = {r["name"]: r["status"] for r in self.results_of(rows[1]["id"])}
        return sorted(n for n, s in now.items() if s in ("failed", "error") and before.get(n) == "passed")

    def verified(self, session_id=None):
        """(ok, note): was a test run actually executed, and did it pass? The only trustworthy source for 'tests pass'."""
        row = self.last_run(session_id)
        if row is None:
            return False, "no test run was recorded"
        n = self.db.query("SELECT COUNT(*) n FROM test_results WHERE run_id=? AND status IN ('passed','failed','error')", (row["id"],))[0]["n"]
        if row["status"] == "passed" and n > 0:
            return True, f"run {row['id']}: {n} tests executed and passed"
        return False, f"latest run {row['id']} status={row['status']}, {n} tests executed"

    def propose(self, index, path=None, limit=25):
        """Candidate scenarios derived from public definitions. These are PROPOSALS: status 'not_run', never results."""
        out = []
        q = "SELECT path, name, kind, signature, doc, line FROM index_symbols WHERE root=? AND kind IN ('function','class')"
        for s in index.db.query(q, (index.root,)):
            if s["name"].startswith("_") or s["path"].startswith(("tests/", "test/")) or "/tests/" in s["path"]:
                continue
            if path and not s["path"].startswith(path):
                continue
            args = re.findall(r"\(([^)]*)\)", s["signature"])
            nargs = len([a for a in (args[0].split(",") if args else []) if a.strip() and a.strip() not in ("self", "cls")])
            what = s["doc"] or s["name"]
            out.append({"target": f"{s['path']}:{s['line']} {s['name']}", "status": "not_run",
                        "scenarios": [f"returns the expected result for typical input ({what})"] +
                                     ([f"handles empty/None/boundary values for its {nargs} argument(s)",
                                       "raises a clear error on invalid input"] if nargs else [])})
            if len(out) >= limit:
                break
        return out
