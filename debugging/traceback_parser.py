"""Parse Python tracebacks into structured data."""
import re
from dataclasses import dataclass, field

_FRAME = re.compile(r'^\s*File "(?P<file>.+)", line (?P<line>\d+)(?:, in (?P<func>.+))?$')
_EXC = re.compile(r"^(?P<type>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning)|KeyboardInterrupt)(?::\s*(?P<msg>.*))?$")


@dataclass
class Frame:
    file: str
    line: int
    func: str = ""
    code: str = ""


@dataclass
class ParsedTraceback:
    frames: list = field(default_factory=list)
    exc_type: str = ""
    message: str = ""

    @property
    def last_frame(self):
        return self.frames[-1] if self.frames else None


class TracebackParser:
    def parse(self, text):
        """Parse the last traceback (or bare syntax error) found in text."""
        lines = text.splitlines()
        start = 0
        for i, ln in enumerate(lines):
            if ln.startswith("Traceback (most recent call last)"):
                start = i
        lines = lines[start:]
        tb = ParsedTraceback()
        i = 0
        while i < len(lines):
            m = _FRAME.match(lines[i])
            if m:
                code = ""
                if i + 1 < len(lines) and lines[i + 1].startswith("    ") and not _FRAME.match(lines[i + 1]):
                    code = lines[i + 1].strip()
                    i += 1
                tb.frames.append(Frame(m.group("file"), int(m.group("line")), m.group("func") or "", code))
            else:
                e = _EXC.match(lines[i].strip())
                if e:
                    tb.exc_type, tb.message = e.group("type"), (e.group("msg") or "").strip()
            i += 1
        return tb

    def format(self, tb):
        out = [f"{tb.exc_type}: {tb.message}"] if tb.exc_type else ["(no exception found)"]
        for f in tb.frames:
            out.append(f"  {f.file}:{f.line} in {f.func or '<module>'}" + (f"  -> {f.code}" if f.code else ""))
        return "\n".join(out)
