"""Read, write, list and delete files inside the workspace."""
import shutil

MAX_READ = 200_000
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".rahl", ".sandbox", ".venv", "venv"}


class FileSystemTool:
    def __init__(self, policy):
        self.policy = policy

    def read_file(self, path, start=None, end=None):
        p = self.policy.resolve_path(path, purpose="read")
        if not p.is_file():
            raise FileNotFoundError(f"{path} is not a file")
        data = p.read_bytes()
        if b"\0" in data[:2048]:
            return f"[binary file, {len(data)} bytes]"
        text = data.decode("utf-8", errors="replace")
        if start is not None or end is not None:
            lines = text.splitlines()
            s = max(int(start or 1), 1)
            e = int(end) if end else len(lines)
            text = "\n".join(f"{i}: {ln}" for i, ln in enumerate(lines[s - 1:e], s))
        if len(text) > MAX_READ:
            text = text[:MAX_READ] + "\n...[truncated]"
        return text

    def write_file(self, path, content):
        p = self.policy.resolve_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        p.write_text(content, encoding="utf-8")
        verb = "Overwrote" if existed else "Created"
        return f"{verb} {self.policy.relative(p)} ({len(content)} chars, {content.count(chr(10)) + 1} lines)"

    def append_file(self, path, content):
        p = self.policy.resolve_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(content)
        return f"Appended {len(content)} chars to {self.policy.relative(p)}"

    def list_dir(self, path=".", recursive=False):
        base = self.policy.resolve_path(path)
        if not base.is_dir():
            raise NotADirectoryError(f"{path} is not a directory")
        out = []
        if str(recursive).lower() in ("true", "1", "yes"):
            for p in sorted(base.rglob("*")):
                if any(part in SKIP_DIRS for part in p.relative_to(base).parts):
                    continue
                out.append(str(p.relative_to(base)) + ("/" if p.is_dir() else ""))
                if len(out) >= 500:
                    out.append("...[truncated]")
                    break
        else:
            for p in sorted(base.iterdir()):
                if p.name in SKIP_DIRS:
                    continue
                out.append(p.name + ("/" if p.is_dir() else ""))
        return "\n".join(out) or "(empty)"

    def make_dir(self, path):
        p = self.policy.resolve_path(path)
        p.mkdir(parents=True, exist_ok=True)
        return f"Created directory {self.policy.relative(p)}"

    def delete_file(self, path, recursive=False):
        p = self.policy.resolve_path(path)
        if p == self.policy.workspace:
            raise PermissionError("refusing to delete the workspace root")
        if not p.exists():
            raise FileNotFoundError(f"{path} does not exist")
        if p.is_dir():
            if str(recursive).lower() in ("true", "1", "yes"):
                shutil.rmtree(p)
            else:
                p.rmdir()
        else:
            p.unlink()
        return f"Deleted {path}"

    def exists(self, path):
        return self.policy.resolve_path(path).exists()
