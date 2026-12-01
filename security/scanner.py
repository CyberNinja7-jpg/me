"""Static security scanner: Python (AST) plus pattern rules for other languages. Findings include file:line.

This finds common mistakes; it is not a substitute for a professional audit, and a clean scan is not proof of safety.
"""
import ast
import re
from dataclasses import dataclass
from pathlib import Path

SEV_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


@dataclass
class Finding:
    severity: str
    rule: str
    file: str
    line: int
    message: str
    snippet: str = ""

    def to_text(self):
        return f"[{self.severity.upper()}] {self.file}:{self.line} {self.rule}: {self.message}" + (f"\n    {self.snippet}" if self.snippet else "")


SECRET_PATTERNS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key id"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "private key"),
    (re.compile(r"ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"), "GitHub token"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "API secret key"),
]
ASSIGN_SECRET = re.compile(r"""(?i)\b(password|passwd|secret|api[_-]?key|token|auth[_-]?token|private[_-]?key)\b\s*[:=]\s*['"]([^'"\s]{8,})['"]""")
PLACEHOLDER = re.compile(r"(?i)(example|changeme|your[_-]|xxx|<.*>|\*{3,}|placeholder|dummy|test|fake|sample|\$\{|%\()")
JS_RULES = [
    (re.compile(r"\beval\s*\("), "high", "js-eval", "eval() executes arbitrary code"),
    (re.compile(r"\.innerHTML\s*=|document\.write\s*\("), "medium", "js-xss", "writes unescaped HTML (XSS risk)"),
    (re.compile(r"child_process.*\b(exec|execSync)\s*\(|\bexec(Sync)?\s*\(\s*[`'\"].*\$\{"), "high", "js-command-injection", "shell command built from input"),
    (re.compile(r"rejectUnauthorized\s*:\s*false"), "high", "js-tls-off", "TLS certificate verification disabled"),
    (re.compile(r"Math\.random\(\).*(token|secret|password|key)", re.I), "medium", "js-weak-random", "Math.random is not cryptographically secure"),
]
GENERIC_RULES = [
    (re.compile(r"(?i)\bSELECT\b.*\bFROM\b.*['\"]\s*\+\s*\w+|\bexecute\(\s*f?['\"].*(%s|\{).*['\"]\s*%"), "high", "sql-injection", "SQL built by string concatenation/formatting"),
    (re.compile(r"(?i)verify\s*=\s*False|InsecureSkipVerify:\s*true"), "high", "tls-off", "TLS certificate verification disabled"),
]


class SecurityScanner:
    def __init__(self, policy, index=None):
        self.policy = policy
        self.index = index

    def _files(self, path="."):
        base = self.policy.resolve_path(path)
        if base.is_file():
            yield base
            return
        if self.index is not None:
            self.index.ensure_fresh()
            for f in self.index.files():
                if f["language"] and f["language"] not in ("markdown",) and f["path"].startswith("" if path in (".", "") else path):
                    yield self.policy.workspace / f["path"]
        else:
            for p in base.rglob("*"):
                if p.is_file() and p.suffix in (".py", ".js", ".ts", ".go", ".java", ".php", ".rb", ".sh") and ".rahl" not in p.parts:
                    yield p

    def scan_python(self, rel, source):
        out = []
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return out
        lines = source.splitlines()

        def add(sev, rule, node, msg):
            ln = getattr(node, "lineno", 1)
            out.append(Finding(sev, rule, rel, ln, msg, lines[ln - 1].strip()[:140] if 0 < ln <= len(lines) else ""))

        def call_name(n):
            f = n.func
            parts = []
            while isinstance(f, ast.Attribute):
                parts.append(f.attr); f = f.value
            if isinstance(f, ast.Name):
                parts.append(f.id)
            return ".".join(reversed(parts))

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = call_name(node)
                kw = {k.arg: k.value for k in node.keywords if k.arg}
                if name in ("eval", "exec"):
                    add("high", "py-eval", node, f"{name}() runs arbitrary code")
                elif name in ("pickle.loads", "pickle.load", "marshal.loads", "shelve.open"):
                    add("high", "py-deserialize", node, "unsafe deserialization of untrusted data can execute code")
                elif name == "yaml.load" and "Loader" not in kw:
                    add("high", "py-yaml-load", node, "yaml.load without a safe Loader; use yaml.safe_load")
                elif name in ("os.system", "os.popen"):
                    add("medium", "py-os-system", node, "shell command; prefer subprocess with an argument list")
                elif name.startswith("subprocess.") and isinstance(kw.get("shell"), ast.Constant) and kw["shell"].value is True:
                    add("high" if node.args and not isinstance(node.args[0], ast.Constant) else "medium", "py-shell-true", node,
                        "subprocess with shell=True (command injection risk if input is untrusted)")
                elif name in ("hashlib.md5", "hashlib.sha1"):
                    add("low", "py-weak-hash", node, f"{name.split('.')[-1]} is weak; do not use for passwords or signatures")
                elif name in ("tempfile.mktemp",):
                    add("medium", "py-mktemp", node, "tempfile.mktemp is racy; use NamedTemporaryFile/mkstemp")
                elif name.endswith(".run") and name.startswith(("app", "flask")) and isinstance(kw.get("debug"), ast.Constant) and kw["debug"].value is True:
                    add("high", "py-debug-server", node, "debug server enabled (remote code execution via debugger)")
                elif isinstance(kw.get("verify"), ast.Constant) and kw["verify"].value is False:
                    add("high", "py-tls-off", node, "TLS verification disabled (verify=False)")
                elif name.endswith(".execute") and node.args and isinstance(node.args[0], (ast.JoinedStr, ast.BinOp)):
                    add("high", "py-sql-injection", node, "SQL built with string formatting; use parameters")
                elif name == "random.random" or name.startswith("random.rand"):
                    pass
            elif isinstance(node, ast.ExceptHandler) and node.type is None and all(isinstance(b, ast.Pass) for b in node.body):
                add("low", "py-bare-except-pass", node, "bare except that silently swallows every error")
            elif isinstance(node, ast.Assert) and "test" not in rel.lower():
                add("info", "py-assert", node, "assert is removed under python -O; do not use it for validation")
        return out

    def scan_text(self, rel, text, lang):
        out = []
        for i, line in enumerate(text.splitlines(), 1):
            hit = False
            for rx, label in SECRET_PATTERNS:
                if rx.search(line):
                    out.append(Finding("critical", "hardcoded-secret", rel, i, f"{label} committed in source (value redacted)"))
                    hit = True
                    break
            m = None if hit else ASSIGN_SECRET.search(line)        # one secret finding per line
            if m and not PLACEHOLDER.search(m.group(2)):
                out.append(Finding("high", "hardcoded-secret", rel, i, f"hard-coded value for '{m.group(1)}' (value redacted)"))
            for rx, sev, rule, msg in GENERIC_RULES + (JS_RULES if lang in ("javascript", "typescript", "vue", "svelte") else []):
                if rx.search(line):
                    out.append(Finding(sev, rule, rel, i, msg, line.strip()[:140]))
        return out

    def scan(self, path="."):
        findings = []
        n = 0
        for p in self._files(path):
            try:
                rel = self.policy.relative(p)
                if self.policy.is_sensitive(rel):
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            n += 1
            lang = {".py": "python", ".js": "javascript", ".ts": "typescript", ".go": "go", ".java": "java"}.get(p.suffix, "")
            findings += self.scan_python(rel, text) if lang == "python" else []
            findings += self.scan_text(rel, text, lang)
        if self.index is not None:
            for f in self.index.config_report()["findings"]:
                if any(w in f for w in ("secrets", "root", "pinned")):
                    findings.append(Finding("low" if "pinned" in f else "medium", "config", "(project)", 0, f))
        findings.sort(key=lambda f: (-SEV_ORDER[f.severity], f.file, f.line))
        return n, findings

    def report(self, path="."):
        n, findings = self.scan(path)
        top = max((f.severity for f in findings), key=lambda s: SEV_ORDER[s], default="none")
        counts = {s: sum(1 for f in findings if f.severity == s) for s in SEV_ORDER if any(f.severity == s for f in findings)}
        head = f"Scanned {n} files. Highest severity: {top.upper()}. Counts: {counts or 'none'}."
        return head + ("\n" + "\n".join(f.to_text() for f in findings[:40]) if findings else
                       "\nNo findings from the built-in rules (this is not proof the code is safe).")
