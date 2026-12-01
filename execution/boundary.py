"""The execution boundary: scrubbed environment, resource limits and network isolation.

Backends, strongest first (RAHL_SANDBOX=auto picks the first that works on this machine):
  bwrap      bubblewrap: read-only system, writable workspace only, no network unless allowed
  namespace  `unshare --net`: private network namespace (no network); filesystem is NOT isolated
  rlimit     resource limits only (CPU, file size, optional memory); no network isolation
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

from config import settings
from config.permissions import SAFE_ENV_NAMES, SECRET_ENV_PATTERN, SECRET_ENV_PREFIXES

_SECRET_RE = re.compile(SECRET_ENV_PATTERN, re.I)
_backend_cache = {}


def scrub_env(extra=None, home=None):
    """Environment for child processes: only known-safe names, never anything that looks secret."""
    env = {}
    for k, v in os.environ.items():
        if k not in SAFE_ENV_NAMES:
            continue
        if k.startswith(SECRET_ENV_PREFIXES) or _SECRET_RE.search(k):
            continue
        env[k] = v
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["HOME"] = str(home) if home else tempfile.gettempdir()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for k, v in (extra or {}).items():
        env[k] = str(v)
    return env


def _probe(argv):
    try:
        r = subprocess.run(argv, capture_output=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def detect_backend(preferred=None):
    """Return the best available backend name. Cached per preference."""
    pref = (preferred or settings.SANDBOX or "auto").lower()
    if pref in _backend_cache:
        return _backend_cache[pref]
    order = ["bwrap", "namespace", "rlimit"] if pref == "auto" else [pref, "rlimit"]
    chosen = "rlimit"
    for name in order:
        if name == "bwrap" and shutil.which("bwrap") and _probe(
                ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "--dev", "/dev", "true"]):
            chosen = "bwrap"
            break
        if name == "namespace" and shutil.which("unshare") and _probe(
                ["unshare", "--net", "--map-root-user", "--", "true"]):
            chosen = "namespace"
            break
        if name == "rlimit":
            break
    _backend_cache[pref] = chosen
    return chosen


def wrap_command(argv_or_shell, workspace, network, backend):
    """Build the final argv. argv_or_shell is a shell string (run via sh -c) or an argv list.

    Returns (argv, effective_network). effective_network is True when the command can reach the network.
    """
    inner = ["sh", "-c", argv_or_shell] if isinstance(argv_or_shell, str) else list(argv_or_shell)
    if backend == "bwrap":
        argv = ["bwrap", "--ro-bind", "/", "/", "--bind", str(workspace), str(workspace), "--dev", "/dev",
                "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/root", "--tmpfs", "/home",
                "--chdir", str(workspace), "--die-with-parent", "--new-session"]
        if not network:
            argv.append("--unshare-net")
        return argv + inner, bool(network)
    if backend == "namespace" and not network:
        return ["unshare", "--net", "--map-root-user", "--"] + inner, False
    return inner, True


def make_preexec(cpu_seconds=None, memory_mb=None, file_mb=100, new_session=True):
    """preexec_fn applying resource limits in the child (POSIX only)."""
    def apply():
        if new_session:
            os.setsid()
        try:
            import resource
            if cpu_seconds:
                resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds), int(cpu_seconds) + 2))
            mem = memory_mb if memory_mb is not None else settings.MEMORY_LIMIT_MB
            if mem:
                resource.setrlimit(resource.RLIMIT_AS, (int(mem) * 1024 * 1024,) * 2)
            if file_mb:
                resource.setrlimit(resource.RLIMIT_FSIZE, (int(file_mb) * 1024 * 1024,) * 2)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except Exception:
            pass
    return apply


def describe():
    b = detect_backend()
    return {"backend": b, "network_isolation": b in ("bwrap", "namespace"),
            "filesystem_isolation": b == "bwrap", "python": sys.version.split()[0]}
