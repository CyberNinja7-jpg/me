"""Generate new code from a specification using the model."""
import ast
import re

from brain import prompts
from coding.language_support import LanguageSupport


def extract_code(text):
    """Return the largest fenced code block, or the whole text if there is none."""
    blocks = re.findall(r"```[\w+-]*\n(.*?)```", text, re.S)
    if blocks:
        return max(blocks, key=len).rstrip() + "\n"
    return text.strip() + "\n"


class CodeGenerator:
    def __init__(self, router, policy):
        self.router = router
        self.policy = policy

    def _check(self, path, code):
        if LanguageSupport.detect(path) == "python":
            try:
                ast.parse(code)
            except SyntaxError as e:
                return f"{e.msg} at line {e.lineno}"
        return None

    def generate(self, spec, path):
        lang = LanguageSupport.detect(path)
        prompt = prompts.fill(prompts.CODEGEN_PROMPT, language=lang, path=path, spec=spec)
        engine = self.router.engine("code")
        code = extract_code(engine.ask(prompt))
        error = self._check(path, code)
        if error:  # one repair attempt
            retry = prompt + f"\n\nYour previous answer had a syntax error: {error}\nReturn corrected code only."
            code = extract_code(engine.ask(retry))
            error = self._check(path, code)
            if error:
                raise ValueError(f"generated code still has a syntax error: {error}")
        target = self.policy.resolve_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code, encoding="utf-8")
        return f"Generated {self.policy.relative(target)} ({len(code.splitlines())} lines)"
