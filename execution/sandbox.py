"""Isolated execution for untrusted Python snippets (throwaway dir, no network, resource limits)."""
import os
import shutil
import subprocess
import sys
import time
import uuid

from execution import boundary
from execution.terminal import CommandResult, _clip, kill_group


class Sandbox:
    def __init__(self, policy, backend=None):
        self.policy = policy
        self.root = policy.workspace / ".sandbox"
        self.backend = backend or boundary.detect_backend()

    def run_python(self, code, timeout=10, memory_mb=512, network=False):
        self.root.mkdir(parents=True, exist_ok=True)
        workdir = self.root / uuid.uuid4().hex[:8]
        workdir.mkdir()
        script = workdir / "snippet.py"
        script.write_text(code, encoding="utf-8")
        env = boundary.scrub_env({"PYTHONIOENCODING": "utf-8"}, home=workdir)
        argv, effective_net = boundary.wrap_command([sys.executable, "-I", str(script)],
                                                    self.policy.workspace, network, self.backend)
        start, timed_out = time.time(), False
        proc = subprocess.Popen(argv, cwd=str(workdir), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, preexec_fn=boundary.make_preexec(int(timeout) + 1, memory_mb))
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_group(proc)
            out, err = proc.communicate()
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        rc = proc.returncode if proc.returncode is not None else -9
        return CommandResult("python snippet", rc, _clip(out or ""), _clip(err or ""), timed_out,
                             time.time() - start, backend=self.backend, network=effective_net)
