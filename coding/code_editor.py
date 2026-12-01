"""Apply targeted, backed-up edits to existing files."""
import ast
import difflib
import shutil
import time
from pathlib import Path


class EditError(Exception):
    pass


class CodeEditor:
    def __init__(self, policy):
        self.policy = policy
        self.backup_dir = policy.workspace / ".rahl" / "backups"

    def _backup(self, path):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        dest = self.backup_dir / f"{int(time.time() * 1000)}_{path.name}"
        shutil.copy2(path, dest)
        return dest

    def _check_python(self, path, old_text, new_text):
        if path.suffix != ".py":
            return
        try:
            ast.parse(old_text)
        except SyntaxError:
            return  # file was already broken; do not block repairs
        try:
            ast.parse(new_text)
        except SyntaxError as e:
            raise EditError(f"edit rejected: it would introduce a syntax error ({e.msg} at line {e.lineno})")

    @staticmethod
    def make_diff(old, new, name="file"):
        d = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                         f"a/{name}", f"b/{name}", n=2))
        return d[:6000] or "(no changes)"

    def _commit(self, path, old, new):
        self._check_python(path, old, new)
        self._backup(path)
        path.write_text(new, encoding="utf-8")
        return self.make_diff(old, new, self.policy.relative(path))

    def _load(self, path):
        p = self.policy.resolve_path(path)
        if not p.is_file():
            raise EditError(f"{path} is not a file")
        return p, p.read_text(encoding="utf-8")

    def replace(self, path, old, new, replace_all=False):
        p, text = self._load(path)
        if old == "":
            raise EditError("'old' must not be empty")
        count = text.count(old)
        if count == 0:
            hint = ""
            norm = " ".join(old.split())
            if norm and norm in " ".join(text.split()):
                hint = " (a whitespace-insensitive match exists; check indentation)"
            raise EditError(f"text to replace was not found{hint}")
        if count > 1 and str(replace_all).lower() not in ("true", "1"):
            raise EditError(f"text found {count} times; add more context or set replace_all=true")
        return self._commit(p, text, text.replace(old, new))

    def insert(self, path, line, text):
        """Insert text before the given 1-based line (use total_lines+1 to append)."""
        p, content = self._load(path)
        lines = content.splitlines(True)
        idx = max(0, min(int(line) - 1, len(lines)))
        if lines and idx == len(lines) and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.insert(idx, text if text.endswith("\n") else text + "\n")
        return self._commit(p, content, "".join(lines))

    def delete_lines(self, path, start, end):
        p, content = self._load(path)
        lines = content.splitlines(True)
        s, e = int(start), int(end)
        if s < 1 or e < s or s > len(lines):
            raise EditError(f"invalid line range {s}-{e} (file has {len(lines)} lines)")
        return self._commit(p, content, "".join(lines[:s - 1] + lines[e:]))

    def undo(self, path):
        p = self.policy.resolve_path(path)
        backups = sorted(self.backup_dir.glob(f"*_{p.name}")) if self.backup_dir.exists() else []
        if not backups:
            raise EditError(f"no backup found for {path}")
        shutil.copy2(backups[-1], p)
        backups[-1].unlink()
        return f"Restored {path} from backup"
