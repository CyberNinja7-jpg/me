"""Propose and apply fixes for errors, validated before they are written."""
import ast
from dataclasses import dataclass

from brain import prompts
from coding.code_generator import extract_code
from coding.language_support import LanguageSupport
from debugging.error_analyzer import ErrorAnalyzer


@dataclass
class FixResult:
    applied: bool
    message: str
    diff: str = ""


class FixEngine:
    def __init__(self, router, editor, policy):
        self.router = router
        self.editor = editor
        self.policy = policy
        self.analyzer = ErrorAnalyzer()

    def suggest_command(self, error_text):
        """Rule-based, no model: a shell command that would likely help, or None."""
        rep = self.analyzer.analyze(error_text)
        if rep.category == "missing_dependency":
            return f"pip install {rep.detail.get('module', '')}"
        if rep.category == "node_error" and "Cannot find module" in error_text:
            return "npm install"
        return None

    def auto_fix(self, path, error_text):
        """Ask the model for a corrected version of the whole file and apply it if valid."""
        p = self.policy.resolve_path(path)
        if not p.is_file():
            return FixResult(False, f"{path} is not a file")
        old = p.read_text(encoding="utf-8")
        rep = self.analyzer.analyze(error_text)
        prompt = prompts.fill(prompts.FIX_PROMPT, language=LanguageSupport.detect(path), path=path,
                              error=error_text[-3000:] + "\n\nAnalysis: " + rep.to_text(), code=old)
        new = extract_code(self.router.engine("code").ask(prompt))
        if new.strip() == old.strip():
            return FixResult(False, "model returned the file unchanged")
        if p.suffix == ".py":
            try:
                ast.parse(new)
            except SyntaxError as e:
                return FixResult(False, f"proposed fix has a syntax error: {e.msg} (line {e.lineno})")
        diff = self.editor._commit(p, old, new)
        return FixResult(True, f"Applied fix to {path}", diff)
