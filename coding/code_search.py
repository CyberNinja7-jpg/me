"""Search the codebase by text, regex or symbol name."""
import ast
import fnmatch
import os
import re

from tools.filesystem import SKIP_DIRS

MAX_FILE_BYTES = 1_000_000


class CodeSearch:
    def __init__(self, policy):
        self.policy = policy

    def _files(self, path=".", glob="*"):
        base = self.policy.resolve_path(path)
        if base.is_file():
            yield base
            return
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if fnmatch.fnmatch(f, glob):
                    p = os.path.join(root, f)
                    if not self.policy.allow_sensitive and self.policy.is_sensitive(f):
                        continue
                    try:
                        if os.path.getsize(p) <= MAX_FILE_BYTES:
                            yield self.policy.resolve_path(p)
                    except OSError:
                        continue

    @staticmethod
    def _read(p):
        try:
            data = p.read_bytes()
        except OSError:
            return None
        if b"\0" in data[:2048]:
            return None
        return data.decode("utf-8", errors="replace")

    def grep(self, pattern, path=".", regex=False, glob="*", ignore_case=True, max_results=100):
        flags = re.I if str(ignore_case).lower() not in ("false", "0") else 0
        pat = re.compile(pattern if str(regex).lower() in ("true", "1") else re.escape(pattern), flags)
        out = []
        for p in self._files(path, glob):
            text = self._read(p)
            if text is None:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if pat.search(line):
                    out.append(f"{self.policy.relative(p)}:{i}: {line.strip()[:200]}")
                    if len(out) >= int(max_results):
                        out.append("...[more results truncated]")
                        return "\n".join(out)
        return "\n".join(out) or "No matches."

    def find_symbol(self, name, path="."):
        found = []
        generic = re.compile(
            r"\b(function|class|def|fn|func|interface|struct|enum|type|trait)\s+" + re.escape(name) + r"\b"
            r"|\b(const|let|var)\s+" + re.escape(name) + r"\s*=")
        for p in self._files(path):
            text = self._read(p)
            if text is None:
                continue
            rel = self.policy.relative(p)
            if p.suffix == ".py":
                try:
                    tree = ast.parse(text)
                except SyntaxError:
                    tree = None
                if tree:
                    for n in ast.walk(tree):
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name:
                            kind = "class" if isinstance(n, ast.ClassDef) else "function"
                            found.append(f"{rel}:{n.lineno}: {kind} {name}")
                        elif isinstance(n, ast.Assign):
                            for t in n.targets:
                                if isinstance(t, ast.Name) and t.id == name:
                                    found.append(f"{rel}:{n.lineno}: variable {name}")
                    continue
            for i, line in enumerate(text.splitlines(), 1):
                if generic.search(line):
                    found.append(f"{rel}:{i}: {line.strip()[:160]}")
        return "\n".join(found) or f"No definition of '{name}' found."
