"""Start, track, read and stop long-running background processes (dev servers, watchers)."""
import os
import signal
import subprocess
import tempfile
import time

from config import settings
from execution import boundary
from execution.terminal import kill_group


class ProcessManager:
    def __init__(self, policy, db=None, backend=None):
        self.policy = policy
        self.db = db
        self.backend = backend or boundary.detect_backend()
        self._procs = {}
        self._next = 1

    def start(self, command, name=None, network=None):
        self.policy.check_command(command)
        want_net = settings.COMMAND_NETWORK if network is None else bool(network)
        scratch = self.policy.workspace / ".rahl" / "home"
        scratch.mkdir(parents=True, exist_ok=True)
        log = tempfile.NamedTemporaryFile(prefix="rahl_proc_", suffix=".log", delete=False)
        argv, effective_net = boundary.wrap_command(command, self.policy.workspace, want_net, self.backend)
        proc = subprocess.Popen(argv, cwd=str(self.policy.workspace), stdout=log, stderr=subprocess.STDOUT,
                                env=boundary.scrub_env(home=scratch),
                                preexec_fn=boundary.make_preexec(cpu_seconds=None))
        pid_id = self._next
        self._next += 1
        self._procs[pid_id] = {"name": name or command[:40], "command": command, "proc": proc,
                               "log": log.name, "started": time.time(), "network": effective_net}
        return pid_id

    def list(self):
        rows = []
        for pid_id, info in self._procs.items():
            code = info["proc"].poll()
            rows.append({"id": pid_id, "name": info["name"], "pid": info["proc"].pid,
                         "running": code is None, "returncode": code, "network": info["network"],
                         "uptime": round(time.time() - info["started"], 1)})
        return rows

    def is_running(self, pid_id):
        return self._procs[pid_id]["proc"].poll() is None

    def output(self, pid_id, tail=2000):
        try:
            with open(self._procs[pid_id]["log"], "r", errors="replace") as f:
                return f.read()[-tail:]
        except OSError:
            return ""

    def wait_for_output(self, pid_id, needle, timeout=10):
        """Block until the process has printed `needle` (e.g. 'listening on'). True if seen."""
        end = time.time() + timeout
        while time.time() < end:
            if needle in self.output(pid_id, 20000):
                return True
            if not self.is_running(pid_id):
                return needle in self.output(pid_id, 20000)
            time.sleep(0.1)
        return False

    def stop(self, pid_id):
        info = self._procs[pid_id]
        proc = info["proc"]
        if proc.poll() is None:
            kill_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_group(proc, signal.SIGKILL)
                proc.wait(timeout=5)
        return True

    def stop_all(self):
        for pid_id in list(self._procs):
            self.stop(pid_id)
