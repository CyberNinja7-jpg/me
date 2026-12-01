"""Classify errors and suggest likely causes and fixes."""
import re
from dataclasses import dataclass, field

from debugging.traceback_parser import TracebackParser


@dataclass
class ErrorReport:
    category: str
    summary: str
    likely_cause: str = ""
    suggestions: list = field(default_factory=list)
    file: str = ""
    line: int = 0
    exc_type: str = ""
    detail: dict = field(default_factory=dict)

    def to_text(self):
        loc = f" at {self.file}:{self.line}" if self.file else ""
        out = [f"[{self.category}] {self.summary}{loc}"]
        if self.likely_cause:
            out.append(f"Likely cause: {self.likely_cause}")
        out += [f"- {s}" for s in self.suggestions]
        return "\n".join(out)


class ErrorAnalyzer:
    def __init__(self):
        self.parser = TracebackParser()

    def analyze(self, text):
        tb = self.parser.parse(text)
        exc, msg = tb.exc_type, tb.message
        frame = tb.last_frame
        # For SyntaxError the interesting location is the file the interpreter points at.
        file, line = (frame.file, frame.line) if frame else ("", 0)
        rep = ErrorReport("unknown", (f"{exc}: {msg}" if exc else "unrecognised error output"),
                          file=file, line=line, exc_type=exc)

        if exc in ("ModuleNotFoundError", "ImportError") and "No module named" in msg:
            mod = re.search(r"No module named '([^']+)'", msg)
            name = mod.group(1).split(".")[0] if mod else "?"
            rep.category, rep.detail = "missing_dependency", {"module": name}
            rep.likely_cause = f"module '{name}' is not installed or the file is not where the import expects"
            rep.suggestions = [f"pip install {name}", "check for a typo or a wrong relative import"]
        elif exc == "ImportError":
            rep.category = "import_error"
            rep.likely_cause = "the name does not exist in that module (typo, circular import, or version mismatch)"
            rep.suggestions = ["check the spelling of the imported name", "look for circular imports"]
        elif exc in ("SyntaxError", "IndentationError", "TabError"):
            rep.category = "syntax"
            rep.likely_cause = msg or "invalid syntax"
            rep.suggestions = ["check brackets/quotes are balanced and colons are present",
                               "check indentation is consistent (no mixed tabs and spaces)"]
        elif exc == "NameError":
            n = re.search(r"name '([^']+)'", msg)
            rep.category, rep.detail = "name_error", {"name": n.group(1) if n else ""}
            rep.likely_cause = "a variable or function is used before it is defined or is misspelled"
            rep.suggestions = ["define or import it before use", "check the spelling"]
        elif exc == "AttributeError":
            rep.category = "attribute_error"
            rep.likely_cause = "the object has no such attribute (wrong type, None value, or typo)"
            rep.suggestions = ["print type() of the object", "check whether a value is unexpectedly None"]
        elif exc == "TypeError":
            rep.category = "type_error"
            rep.likely_cause = "wrong argument count/type, or an operation on incompatible types"
            rep.suggestions = ["compare the call with the function signature", "check types of operands"]
        elif exc in ("KeyError", "IndexError"):
            rep.category = "lookup_error"
            rep.likely_cause = "the key or index does not exist in the container"
            rep.suggestions = ["use .get() or check bounds first", "print the container before the failing line"]
        elif exc == "ZeroDivisionError":
            rep.category = "math_error"
            rep.likely_cause = "division by zero"
            rep.suggestions = ["guard the divisor against zero"]
        elif exc in ("FileNotFoundError", "IsADirectoryError", "NotADirectoryError"):
            rep.category = "file_error"
            rep.likely_cause = "the path is wrong or relative to a different working directory"
            rep.suggestions = ["list the directory to confirm the file exists", "use a path relative to the workspace"]
        elif exc == "PermissionError":
            rep.category = "permission"
            rep.likely_cause = "the process may not access that path"
            rep.suggestions = ["check file permissions or choose another location"]
        elif exc == "AssertionError" or re.search(r"\b(\d+) failed\b|FAILED \(", text):
            rep.category = "test_failure"
            rep.likely_cause = "an assertion or test did not hold"
            rep.suggestions = ["read the failing assertion's expected vs actual values", "fix the code, not the test, unless the test is wrong"]
        elif "Cannot find module" in text or "ReferenceError" in text:
            rep.category = "node_error"
            rep.likely_cause = "missing npm package or undefined variable"
            rep.suggestions = ["run npm install", "check variable names and imports"]
        elif re.search(r"command not found|not recognized", text):
            rep.category = "missing_command"
            rep.likely_cause = "the program is not installed or not on PATH"
            rep.suggestions = ["install it or use the correct command name (e.g. python3)"]
        elif exc:
            rep.category = "runtime_error"
            rep.likely_cause = "unhandled exception"
            rep.suggestions = ["read the traceback from the bottom up, starting at the last frame"]
        return rep
