"""Git operations inside the workspace (argument lists, no shell)."""
import subprocess


class GitTool:
    def __init__(self, policy):
        self.policy = policy

    def _git(self, *args, check=False):
        cmd = ["git", "-c", "user.name=RAHL", "-c", "user.email=rahl@localhost", *args]
        try:
            proc = subprocess.run(cmd, cwd=str(self.policy.workspace), capture_output=True,
                                  text=True, timeout=60)
        except FileNotFoundError:
            raise RuntimeError("git is not installed")
        out = (proc.stdout + ("\n" + proc.stderr if proc.stderr.strip() else "")).strip()
        if check and proc.returncode != 0:
            raise RuntimeError(out or f"git {' '.join(args)} failed")
        return out or "(no output)"

    def init(self):
        return self._git("init")

    def status(self):
        return self._git("status", "--short", "--branch")

    def diff(self, path=None, staged=False):
        args = ["diff"] + (["--staged"] if str(staged).lower() in ("true", "1") else [])
        if path:
            args += ["--", str(self.policy.resolve_path(path))]
        out = self._git(*args)
        return out[:20000]

    def log(self, n=10):
        return self._git("log", f"-{int(n)}", "--oneline")

    def commit(self, message, add_all=True):
        if str(add_all).lower() not in ("false", "0"):
            self._git("add", "-A", check=True)
        return self._git("commit", "-m", message)

    def branch(self, name=None):
        return self._git("checkout", "-b", name) if name else self._git("branch", "--list")
