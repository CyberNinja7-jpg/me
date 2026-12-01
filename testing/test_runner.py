"""Run the project's test suite and parse the outcome."""
import re
import subprocess
import sys
from dataclasses import dataclass


@dataclass
class TestResult:
    __test__ = False  # not a pytest test class
    success: bool
    passed: int
    failed: int
    errors: int
    total: int
    runner: str
    output: str

    def summary(self):
        status = "PASSED" if self.success else "FAILED"
        return (f"{status} ({self.runner}): {self.total} tests, {self.passed} passed, "
                f"{self.failed} failed, {self.errors} errors")

    def to_text(self):
        return self.summary() + "\n\n" + self.output[-6000:]


class TestRunner:
    __test__ = False

    def __init__(self, terminal, policy):
        self.terminal = terminal
        self.policy = policy
        self._has_pytest = None

    def has_pytest(self):
        if self._has_pytest is None:
            r = subprocess.run([sys.executable, "-c", "import pytest"], capture_output=True)
            self._has_pytest = r.returncode == 0
        return self._has_pytest

    def run(self, path=".", timeout=120):
        target = self.policy.relative(self.policy.resolve_path(path))
        env = {"PYTHONPATH": str(self.policy.workspace), "PYTHONDONTWRITEBYTECODE": "1"}
        if self.has_pytest():
            cmd, runner = f"{sys.executable} -m pytest -q -x --no-header {target}", "pytest"
        else:
            start = target if target != "." else "."
            if start.endswith(".py"):
                cmd = f"{sys.executable} -m unittest -v {start[:-3].replace('/', '.')}"
            else:
                cmd = f"{sys.executable} -m unittest discover -v -s {start}"
            runner = "unittest"
        res = self.terminal.run(cmd, timeout=timeout, env_extra=env)
        return self.parse(res.stdout + "\n" + res.stderr, runner, res.returncode, res.timed_out)

    @staticmethod
    def parse(output, runner, returncode=0, timed_out=False):
        passed = failed = errors = total = 0
        if runner == "pytest":
            for n, word in re.findall(r"(\d+) (passed|failed|errors?|error)", output):
                n = int(n)
                if word == "passed":
                    passed = n
                elif word == "failed":
                    failed = n
                else:
                    errors = n
            total = passed + failed + errors
        else:
            m = re.search(r"Ran (\d+) tests?", output)
            total = int(m.group(1)) if m else 0
            f = re.search(r"failures=(\d+)", output)
            e = re.search(r"errors=(\d+)", output)
            failed = int(f.group(1)) if f else 0
            errors = int(e.group(1)) if e else 0
            passed = max(total - failed - errors, 0)
        if total == 0 and returncode == 0 and not timed_out:
            return TestResult(False, 0, 0, 0, 0, runner, "No tests were found.\n" + output)
        ok = returncode == 0 and not timed_out and failed == 0 and errors == 0
        if timed_out:
            output += "\n[test run timed out]"
        return TestResult(ok, passed, failed, errors, total, runner, output)
