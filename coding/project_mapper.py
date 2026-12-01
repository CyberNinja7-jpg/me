"""Build a map of the project: tree, languages, entry points."""
import os
from collections import Counter

from coding.language_support import LanguageSupport
from tools.filesystem import SKIP_DIRS

ENTRY_NAMES = {"main.py", "app.py", "manage.py", "__main__.py", "index.js", "server.js", "main.go",
               "main.rs", "package.json", "pyproject.toml", "setup.py", "Makefile", "requirements.txt",
               "Cargo.toml", "go.mod", "README.md"}


class ProjectMapper:
    def __init__(self, policy):
        self.policy = policy

    def tree(self, path=".", depth=3, max_entries=300):
        base = self.policy.resolve_path(path)
        lines, count = [], 0

        def walk(d, level):
            nonlocal count
            if level > depth:
                return
            try:
                entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(), e.name.lower()))
            except OSError:
                return
            for e in entries:
                if e.name in SKIP_DIRS:
                    continue
                if count >= max_entries:
                    return
                count += 1
                lines.append("  " * (level - 1) + e.name + ("/" if e.is_dir() else ""))
                if e.is_dir():
                    walk(e.path, level + 1)

        walk(base, 1)
        if count >= max_entries:
            lines.append("...[truncated]")
        return "\n".join(lines) or "(empty)"

    def stats(self, path="."):
        base = self.policy.resolve_path(path)
        langs, loc, files = Counter(), Counter(), 0
        for root, dirs, fs in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in fs:
                files += 1
                full = os.path.join(root, f)
                lang = LanguageSupport.detect(full)
                langs[lang] += 1
                if LanguageSupport.is_code(full):
                    try:
                        with open(full, "r", errors="replace") as fh:
                            loc[lang] += sum(1 for _ in fh)
                    except OSError:
                        pass
        return {"files": files, "languages": dict(langs), "lines_of_code": dict(loc)}

    def entry_points(self, path="."):
        base = self.policy.resolve_path(path)
        found = []
        for root, dirs, fs in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in fs:
                if f in ENTRY_NAMES:
                    found.append(self.policy.relative(os.path.join(root, f)))
        return sorted(found)

    def summary(self, path="."):
        s = self.stats(path)
        langs = ", ".join(f"{k}: {v}" for k, v in sorted(s["languages"].items(), key=lambda x: -x[1])) or "none"
        loc = sum(s["lines_of_code"].values())
        return (f"{s['files']} files; languages: {langs}; ~{loc} lines of code\n"
                f"key files: {', '.join(self.entry_points(path)) or 'none'}\n\n{self.tree(path)}")
