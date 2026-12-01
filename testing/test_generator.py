"""Generate unit-test files for Python modules."""
import ast
from pathlib import Path

from brain import prompts
from coding.code_generator import extract_code


class TestGenerator:
    __test__ = False

    def __init__(self, policy, router=None):
        self.policy = policy
        self.router = router

    def _module_name(self, rel):
        return ".".join(Path(rel).with_suffix("").parts)

    def skeleton(self, path):
        """Offline: tests that check every public function/class exists and is callable."""
        p = self.policy.resolve_path(path)
        rel = self.policy.relative(p)
        tree = ast.parse(p.read_text(encoding="utf-8"))
        mod = self._module_name(rel)
        names = [n.name for n in tree.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not n.name.startswith("_")]
        lines = [f'"""Auto-generated tests for {rel}. Add real assertions where marked."""',
                 "import importlib", "import unittest", "", "",
                 f"class Test{''.join(w.capitalize() for w in Path(rel).stem.split('_'))}(unittest.TestCase):",
                 "    def setUp(self):", f"        self.mod = importlib.import_module({mod!r})", "",
                 "    def test_module_imports(self):", "        self.assertIsNotNone(self.mod)", ""]
        for n in names:
            lines += [f"    def test_{n}_exists(self):",
                      f"        self.assertTrue(callable(getattr(self.mod, {n!r})))",
                      "        # TODO: add behaviour assertions", ""]
        lines += ['if __name__ == "__main__":', "    unittest.main()", ""]
        return "\n".join(lines)

    def generate(self, path, use_model=False):
        p = self.policy.resolve_path(path)
        rel = self.policy.relative(p)
        if p.suffix != ".py":
            raise ValueError("test generation currently supports Python files only")
        code = None
        if use_model and self.router is not None:
            prompt = prompts.fill(prompts.TESTGEN_PROMPT, language="python", path=rel,
                                  code=p.read_text(encoding="utf-8"))
            code = extract_code(self.router.engine("code").ask(prompt))
            try:
                ast.parse(code)
            except SyntaxError:
                code = None
        if code is None:
            code = self.skeleton(path)
        out = self.policy.workspace / "tests" / f"test_{p.stem}.py"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(code, encoding="utf-8")
        return f"Wrote {self.policy.relative(out)}"
