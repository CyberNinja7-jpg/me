"""Central settings loaded from environment / .env."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env(path=BASE_DIR / ".env"):
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()


def _bool(name, default=False):
    v = os.getenv(name)
    return default if v is None or v == "" else v.strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


PROVIDER = os.getenv("RAHL_PROVIDER", "anthropic").lower()
_DEFAULT_MODELS = {"gemini": "gemini-flash-latest", "google": "gemini-flash-latest"}
MODEL_NAME = os.getenv("RAHL_MODEL", "") or _DEFAULT_MODELS.get(PROVIDER, "claude-sonnet-5-5")
FAST_MODEL = os.getenv("RAHL_FAST_MODEL", "") or MODEL_NAME
PLAN_MODEL = os.getenv("RAHL_PLAN_MODEL", "") or MODEL_NAME
API_KEY = (os.getenv("RAHL_API_KEY", "") or os.getenv("ANTHROPIC_API_KEY", "")
           or os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
           or os.getenv("OPENAI_API_KEY", ""))
API_BASE_URL = os.getenv("RAHL_API_BASE_URL", "")

WORKSPACE_DIR = Path(os.getenv("RAHL_WORKSPACE", str(BASE_DIR / "workspace")))
DB_PATH = os.getenv("RAHL_DB_PATH", "") or str(BASE_DIR / "rahl.db")
AUDIT_LOG_PATH = os.getenv("RAHL_AUDIT_LOG", "") or str(BASE_DIR / "audit.log")

MAX_TOKENS = _int("RAHL_MAX_TOKENS", 4096)
CONTEXT_TOKEN_BUDGET = _int("RAHL_CONTEXT_BUDGET", 60000)
MAX_STEPS = _int("RAHL_MAX_STEPS", 30)
COMMAND_TIMEOUT = _int("RAHL_COMMAND_TIMEOUT", 60)
PERMISSION_PRESET = os.getenv("RAHL_PERMISSIONS", "") or "standard"

# --- orchestration limits ---
MAX_SECONDS = _int("RAHL_MAX_SECONDS", 1800)          # wall-clock budget per run
MAX_AGENT_RUNS = _int("RAHL_MAX_AGENT_RUNS", 12)      # specialist agents spawned per workflow
AGENT_MAX_STEPS = _int("RAHL_AGENT_MAX_STEPS", 20)    # tool calls per specialist agent
REPAIR_CYCLES = _int("RAHL_REPAIR_CYCLES", 3)         # test -> repair -> retest rounds
AUTO_APPROVE = _bool("RAHL_AUTO_APPROVE", False)      # approve gated actions automatically

# --- execution boundary ---
COMMAND_MODE = os.getenv("RAHL_COMMAND_MODE", "") or "blocklist"   # blocklist | allowlist
SANDBOX = os.getenv("RAHL_SANDBOX", "") or "auto"                 # auto | bwrap | namespace | rlimit
COMMAND_NETWORK = _bool("RAHL_COMMAND_NETWORK", False)            # may run_command reach the network?
MEMORY_LIMIT_MB = _int("RAHL_MEMORY_LIMIT_MB", 0)                 # 0 = unlimited
ALLOW_SENSITIVE = _bool("RAHL_ALLOW_SENSITIVE", False)            # let tools read .env, keys, ...

# --- deployment (never runs without approval and the 'deploy' permission) ---
DEPLOY_COMMAND = os.getenv("RAHL_DEPLOY_COMMAND", "")
DEPLOY_VERIFY_COMMAND = os.getenv("RAHL_DEPLOY_VERIFY_COMMAND", "")
