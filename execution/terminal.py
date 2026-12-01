"""Run shell commands inside the workspace: policy-checked, isolated, cancellable and logged."""
import os
import resource
import signal
import subprocess
import threading
import time
from dataclasses import dataclass

from config import settings
from execution import boundary

MAX_OUTPUT = 20000


@dataclass
class CommandResult:
    command: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration: float
    cancelled: bool = False
    cpu: float = 0.0
    backend: str = ""
    network: bool = False

    @property
    def ok(self):
        return self.returncode == 0 and not self.timed_out and not self.cancelled

    def to_text(self):
        parts = []
        if self.stdout.strip():
            parts.append(self.stdout.rstrip())
        if self.stderr.strip():
            parts.append("[stderr]\n" + self.stderr.rstrip())
        body = "\n".join(parts) or "(no output)"
        if self.cancelled:
            status = "CANCELLED"
        elif self.timed_out:
            status = "TIMED OUT"
        else:
            status = f"exit code {self.returncode}"
        return f"{body}\n[{status}, {self.duration:.2f}s]"


def _clip(text):
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return text[:half] + "\n...[output truncated]...\n" + text[-half:]


def kill_group(proc, sig=signal.SIGKILL):
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except Exception:
            pass


class Terminal:
    def __init__(self, policy, monitor=None, db=None, backend=None):
        self.policy = policy
        self.monitor = monitor
        self.db = db
        self.session_id = None
        self.backend = backend or boundary.detect_backend()
        self._cancel = threading.Event()
        self._active = set()
        self._lock = threading.Lock()
        self.scratch = self.policy.workspace / ".rahl" / "home"

    # ---- control --------------------------------------------------------
    def cancel_all(self):
        """Stop every running command (and refuse to start new ones until reset_cancel())."""
        self._cancel.set()
        with self._lock:
            for proc in list(self._active):
                kill_group(proc)

    def reset_cancel(self):
        self._cancel.clear()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    # ---- running --------------------------------------------------------
    def run(self, command, timeout=None, cwd=None, env_extra=None, network=None):
        """Run a shell command. network=None uses RAHL_COMMAND_NETWORK; True/False overrides it."""
        self.policy.check_command(command)
        timeout = float(timeout or settings.COMMAND_TIMEOUT)
        want_net = settings.COMMAND_NETWORK if network is None else bool(network)
        workdir = self.policy.resolve_path(cwd) if cwd else self.policy.workspace
        self.scratch.mkdir(parents=True, exist_ok=True)
        env = boundary.scrub_env(env_extra, home=self.scratch)
        argv, effective_net = boundary.wrap_command(command, self.policy.workspace, want_net, self.backend)
        if self._cancel.is_set():
            return self._finish(command, workdir, -15, "", "cancelled before start", False, True, 0.0, 0.0, effective_net)
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.time()
        proc = subprocess.Popen(argv, cwd=str(workdir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env,
                                preexec_fn=boundary.make_preexec(cpu_seconds=int(timeout * 2) + 5))
        with self._lock:
            self._active.add(proc)
        timed_out = False
        out = err = ""
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if self._cancel.is_set():
                        kill_group(proc)
                    elif time.time() - start > timeout:
                        timed_out = True
                        kill_group(proc)
                    else:
                        continue
                    out, err = proc.communicate()
                    break
        finally:
            with self._lock:
                self._active.discard(proc)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        rc = proc.returncode if proc.returncode is not None else -1
        return self._finish(command, workdir, rc, out or "", err or "", timed_out,
                            self._cancel.is_set() and not timed_out, time.time() - start, cpu, effective_net)

    def _finish(self, command, workdir, rc, out, err, timed_out, cancelled, duration, cpu, network):
        res = CommandResult(command, rc, _clip(out), _clip(err), timed_out, duration,
                            cancelled=cancelled, cpu=cpu, backend=self.backend, network=network)
        if self.monitor:
            self.monitor.record(res)
        if self.db is not None:
            self.db.execute(
                "INSERT INTO executions (session_id, ts, command, cwd, returncode, duration, cpu, timed_out, "
                "cancelled, backend, network, stdout, stderr) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.session_id, time.time(), command[:2000], self.policy.relative(workdir), rc, duration, cpu,
                 int(timed_out), int(cancelled), self.backend, int(network), res.stdout[-4000:], res.stderr[-4000:]))
        return res
