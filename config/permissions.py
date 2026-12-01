"""Permission levels, presets and the command blocklist."""
from enum import Enum


class Permission(str, Enum):
    READ_FILES = "read_files"
    WRITE_FILES = "write_files"
    RUN_COMMANDS = "run_commands"
    NETWORK = "network"
    GIT = "git"
    INSTALL = "install"    # install dependencies (needs network)
    DEPLOY = "deploy"      # run the configured deployment command


PRESETS = {
    "readonly": {Permission.READ_FILES},
    "standard": {Permission.READ_FILES, Permission.WRITE_FILES,
                 Permission.RUN_COMMANDS, Permission.GIT},
    "full": set(Permission),
}

DEFAULT_PERMISSIONS = PRESETS["readonly"]

# Regexes (case-insensitive) for shell commands the agent may never run.
BLOCKED_COMMAND_PATTERNS = [
    r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-r\s+-f|-f\s+-r)[a-z]*\s+(/|~|\$home|\*|\.\.)",
    r"\bmkfs(\.|\b)",
    r"\bdd\s+if=",
    r":\(\)\s*\{",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r"\bsudo\b",
    r"(curl|wget)[^|;]*\|\s*(sudo\s+)?(ba|z)?sh\b",
    r">\s*/dev/(sd|nvme|hd)",
    r"\bchmod\s+-R\s+0?777\s+/",
    r"\bkill\s+-9\s+-1\b",
]

# Files the agent must not read through its tools unless RAHL_ALLOW_SENSITIVE=true.
SENSITIVE_PATH_PATTERNS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    ".ssh", ".aws", ".gnupg", ".netrc", ".npmrc", ".pypirc", ".git-credentials", "credentials",
    "credentials.json", "secrets.json", "secrets.yml", "secrets.yaml", "*.kdbx",
]
SENSITIVE_ALLOWED_SUFFIXES = (".example", ".sample", ".template", ".dist")

# Absolute locations commands may never touch (unless the path is inside the workspace).
FORBIDDEN_ABSOLUTE_PREFIXES = [
    "/root", "/home", "/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/ssh", "/var/lib/docker",
    "/proc/kcore", "/dev/sd", "/dev/nvme", "/dev/mem", "/boot", "/sys/kernel",
]

# Used when RAHL_COMMAND_MODE=allowlist: the only programs a command may start directly.
ALLOWED_EXECUTABLES = {
    "python", "python3", "pip", "pip3", "pytest", "node", "npm", "npx", "yarn", "pnpm", "tsc",
    "go", "cargo", "rustc", "javac", "java", "gradle", "mvn", "make", "cmake", "gcc", "g++", "clang",
    "git", "ls", "cat", "head", "tail", "wc", "grep", "find", "sort", "uniq", "diff", "echo", "printf",
    "mkdir", "touch", "cp", "mv", "pwd", "true", "false", "test", "sleep", "env", "which", "sh", "bash",
    "sed", "awk", "tr", "cut", "tee", "xargs", "curl", "php", "ruby", "dotnet",
}

# Environment variables are never passed to child processes if they match.
SECRET_ENV_PATTERN = r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|SESSION)"
SECRET_ENV_PREFIXES = ("RAHL_", "ANTHROPIC_", "OPENAI_", "AWS_", "AZURE_", "GOOGLE_", "GH_", "GITHUB_")
SAFE_ENV_NAMES = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "TMPDIR", "PYTHONIOENCODING",
                  "VIRTUAL_ENV", "NODE_PATH", "GOPATH", "GOROOT", "GOCACHE", "GOFLAGS", "CARGO_HOME",
                  "RUSTUP_HOME", "JAVA_HOME", "NVM_DIR", "SHELL", "USER", "LOGNAME", "HOME"}

# Commands that are legitimate but consequential: they pause for approval (RAHL_AUTO_APPROVE=true skips this).
APPROVAL_COMMAND_PATTERNS = [
    r"\bgit\s+push\b", r"\bgit\s+reset\s+--hard\b", r"\bgit\s+clean\b", r"\bgit\s+rebase\b",
    r"\bnpm\s+publish\b", r"\btwine\s+upload\b", r"\bcargo\s+publish\b",
    r"\bdocker\s+(push|rm|rmi|system\s+prune)\b", r"\bkubectl\s+(apply|delete|replace|scale)\b",
    r"\bterraform\s+(apply|destroy)\b", r"\bhelm\s+(install|upgrade|uninstall)\b",
    r"\bdrop\s+(table|database)\b", r"\brm\s+-[a-z]*r",
]
