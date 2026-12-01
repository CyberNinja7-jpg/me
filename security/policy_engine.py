"""Policy engine: workspace confinement, sensitive files, and the command rules."""
import fnmatch
import os
import re
import shlex
from pathlib import Path

from config import settings
from config.permissions import (ALLOWED_EXECUTABLES, APPROVAL_COMMAND_PATTERNS, BLOCKED_COMMAND_PATTERNS, FORBIDDEN_ABSOLUTE_PREFIXES,
                                SENSITIVE_ALLOWED_SUFFIXES, SENSITIVE_PATH_PATTERNS)


class PolicyViolation(Exception):
    """Raised when an action breaks a policy rule."""


class PolicyEngine:
    def __init__(self, workspace=None, blocked_patterns=None, extra_rules=None,
                 command_mode=None, allow_sensitive=None):
        self.workspace = Path(workspace or settings.WORKSPACE_DIR).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        patterns = blocked_patterns if blocked_patterns is not None else BLOCKED_COMMAND_PATTERNS
        self._patterns = [re.compile(p, re.I) for p in patterns]
        self.extra_rules = list(extra_rules or [])   # callables(command) -> reason | None
        self._approval = [re.compile(p, re.I) for p in APPROVAL_COMMAND_PATTERNS]
        self.command_mode = (command_mode or settings.COMMAND_MODE).lower()
        self.allow_sensitive = settings.ALLOW_SENSITIVE if allow_sensitive is None else allow_sensitive

    # ---- paths ----------------------------------------------------------
    def is_inside(self, full):
        full = Path(full)
        return full == self.workspace or self.workspace in full.parents

    def is_sensitive(self, path):
        p = Path(str(path))
        name = p.name
        if name.endswith(SENSITIVE_ALLOWED_SUFFIXES):
            return False
        parts = [x for x in p.parts if x not in ("/", "")]
        for pat in SENSITIVE_PATH_PATTERNS:
            if fnmatch.fnmatch(name, pat) or any(fnmatch.fnmatch(part, pat) for part in parts):
                return True
        return False

    def resolve_path(self, path, purpose=None):
        """Resolve inside the workspace. purpose='read' additionally refuses sensitive files."""
        p = Path(str(path))
        full = (p if p.is_absolute() else self.workspace / p).resolve()
        if not self.is_inside(full):
            raise PolicyViolation(f"path escapes the workspace: {path}")
        if purpose == "read" and not self.allow_sensitive and self.is_sensitive(full.relative_to(self.workspace)):
            raise PolicyViolation(f"'{path}' looks like a secret/credential file; reading it is blocked "
                                  f"(set RAHL_ALLOW_SENSITIVE=true to override)")
        return full

    def relative(self, full):
        try:
            return str(Path(full).resolve().relative_to(self.workspace)) or "."
        except ValueError:
            return str(full)

    # ---- commands -------------------------------------------------------
    @staticmethod
    def tokenize(command):
        """Shell-aware tokens, with operators (&&, ||, ;, |, >, (, ) ...) as separate tokens."""
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)

    def _check_path_token(self, tok):
        if not tok or tok.startswith("-") and "=" not in tok:
            return
        candidates = [tok]
        if "=" in tok:
            candidates.append(tok.split("=", 1)[1])
        for c in candidates:
            if not c or not (("/" in c) or c.startswith("~") or c in ("..", ".env") or c.startswith("$HOME")):
                continue
            expanded = os.path.expanduser(c.replace("$HOME", "~"))
            base = Path(expanded)
            full = (base if base.is_absolute() else self.workspace / base)
            full = Path(os.path.normpath(str(full)))
            try:
                full = full.resolve()
            except OSError:
                pass
            if self.is_inside(full):
                if not self.allow_sensitive and self.is_sensitive(full.relative_to(self.workspace)):
                    raise PolicyViolation(f"command touches a sensitive file: {c}")
                continue
            if ".." in Path(c).parts:
                raise PolicyViolation(f"command path leaves the workspace: {c}")
            sfull = str(full)
            for prefix in FORBIDDEN_ABSOLUTE_PREFIXES:
                if sfull == prefix or sfull.startswith(prefix.rstrip("/") + "/") or (prefix.endswith("sd") and sfull.startswith(prefix)):
                    raise PolicyViolation(f"command touches a protected location: {c}")
            if re.match(r"^/proc/[^/]+/(environ|mem|maps)$", sfull):
                raise PolicyViolation(f"command touches a protected location: {c}")
            if not self.allow_sensitive and self.is_sensitive(full):
                raise PolicyViolation(f"command touches a sensitive file: {c}")

    def _check_redirect_target(self, tok):
        """Output redirection may only write inside the workspace (or /dev/null)."""
        if tok in ("/dev/null", "/dev/stdout", "/dev/stderr") or tok.isdigit() or tok.startswith("&"):
            return
        p = Path(os.path.expanduser(tok))
        full = Path(os.path.normpath(str(p if p.is_absolute() else self.workspace / p)))
        if not self.is_inside(full):
            raise PolicyViolation(f"redirection writes outside the workspace: {tok}")

    def check_command(self, command):
        if not command or not command.strip():
            raise PolicyViolation("empty command")
        for pat in self._patterns:
            if pat.search(command):
                raise PolicyViolation(f"command blocked by policy: {command!r}")
        try:
            tokens = self.tokenize(command)
        except ValueError as e:
            raise PolicyViolation(f"could not parse command ({e})")
        ops = {"&&", "||", ";", "|", "&", ";;", "|&"}
        expect_exe = True
        redirect_next = False
        for tok in tokens:
            if redirect_next:
                redirect_next = False
                self._check_redirect_target(tok)
                continue
            if tok in ops:
                expect_exe = True
                continue
            if set(tok) <= set("<>()&|;"):          # redirection / grouping operators
                if self.command_mode == "allowlist" and tok in ("(", ")"):
                    raise PolicyViolation("subshells are not allowed in allowlist mode")
                if ">" in tok and not tok.endswith("&"):
                    redirect_next = True        # the next token is a write target
                continue
            if expect_exe:
                expect_exe = False
                if "=" in tok.split("/")[0] and not tok.startswith(("/", ".")):
                    expect_exe = True               # VAR=value prefix
                    continue
                if self.command_mode == "allowlist":
                    exe = os.path.basename(tok)
                    inside = ("/" in tok) and self.is_inside((self.workspace / tok).resolve())
                    if exe not in ALLOWED_EXECUTABLES and not inside:
                        raise PolicyViolation(f"'{exe}' is not on the allowlist (RAHL_COMMAND_MODE=allowlist)")
            self._check_path_token(tok)
        if self.command_mode == "allowlist" and ("`" in command or "$(" in command):
            raise PolicyViolation("command substitution is not allowed in allowlist mode")
        for rule in self.extra_rules:
            reason = rule(command)
            if reason:
                raise PolicyViolation(reason)
        return True

    def is_command_allowed(self, command):
        try:
            return self.check_command(command)
        except PolicyViolation:
            return False

    def command_needs_approval(self, command):
        """Return the matching reason if a human must approve this command first, else None."""
        for pat in self._approval:
            if pat.search(command or ""):
                return f"command matches a consequential pattern ({pat.pattern})"
        return None
