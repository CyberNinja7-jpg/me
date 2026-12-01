"""Validate that a change meets its goal: syntax, required files, tests, custom commands."""
import ast
import os
from pathlib import Path
from dataclasses import dataclass, field

from tools.filesystem import SKIP_DIRS


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class ValidationReport:
    checks: list = field(default_factory=list)

    @property
    def ok(self):
        return all(c.ok for c in self.checks)

    def to_text(self):
        lines = [f"{'PASS' if c.ok else 'FAIL'}  {c.name}" + (f": {c.detail}" if c.detail else "")
                 for c in self.checks]
        lines.append("OVERALL: " + ("PASS" if self.ok else "FAIL"))
        return "\n".join(lines)


class ValidationEngine:
    def __init__(self, policy, terminal=None, test_runner=None):
        self.policy = policy
        self.terminal = terminal
        self.test_runner = test_runner

    def check_syntax(self, path="."):
        base = self.policy.resolve_path(path)
        bad, count = [], 0
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if f.endswith(".py"):
                    count += 1
                    full = os.path.join(root, f)
                    try:
                        ast.parse(Path(full).read_text(encoding="utf-8", errors="replace"))
                    except SyntaxError as e:
                        bad.append(f"{self.policy.relative(full)}:{e.lineno} {e.msg}")
        return CheckResult("python syntax", not bad, "; ".join(bad) or f"{count} files OK")

    def check_files(self, expected):
        missing = [f for f in expected if not self.policy.resolve_path(f).exists()]
        return CheckResult("expected files", not missing, ("missing: " + ", ".join(missing)) if missing else "all present")

    def check_tests(self, path="."):
        if self.test_runner is None:
            return CheckResult("tests", True, "skipped (no runner)")
        r = self.test_runner.run(path)
        return CheckResult("tests", r.success, r.summary())

    def check_command(self, command, expect_in_output=None):
        if self.terminal is None:
            return CheckResult(f"run: {command}", False, "no terminal")
        r = self.terminal.run(command)
        ok = r.ok and (expect_in_output is None or expect_in_output in r.stdout)
        return CheckResult(f"run: {command}", ok, r.to_text().splitlines()[0][:200] if r.to_text() else "")

    def validate(self, expected_files=None, run_tests=False, commands=None):
        rep = ValidationReport([self.check_syntax()])
        if expected_files:
            rep.checks.append(self.check_files(expected_files))
        if run_tests:
            rep.checks.append(self.check_tests())
        for c in commands or []:
            rep.checks.append(self.check_command(c))
        return rep
