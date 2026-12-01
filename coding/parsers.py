"""Source parsers: symbols and imports per language.

Python is parsed with the real `ast` module (exact). Other languages use careful regular expressions, which are
good enough to index definitions and imports but are approximate (no tree-sitter is available offline).
"""
import ast
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath


@dataclass
class Symbol:
    name: str
    kind: str                 # function | method | class | constant | interface | type | enum | struct | trait
    line: int
    end_line: int
    signature: str = ""
    doc: str = ""
    parent: str = ""
    body_hash: str = ""       # structural hash of the body (Python), used for clone detection


@dataclass
class ImportRef:
    module: str               # as written, e.g. "os.path", "./util", "crate::db"
    line: int
    level: int = 0            # Python relative-import dots
    names: tuple = ()         # Python: names imported from the module


@dataclass
class Parsed:
    language: str
    symbols: list = field(default_factory=list)
    imports: list = field(default_factory=list)
    summary: str = ""
    is_entry: bool = False
    is_test: bool = False
    syntax_error: str = ""
    lines: int = 0


EXT_LANG = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
            ".ts": "typescript", ".tsx": "typescript", ".vue": "vue", ".svelte": "svelte", ".go": "go",
            ".rs": "rust", ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".cs": "csharp", ".php": "php",
            ".rb": "ruby", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp", ".sql": "sql",
            ".html": "html", ".htm": "html", ".css": "css", ".scss": "css", ".sh": "shell", ".md": "markdown",
            ".json": "json", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".xml": "xml", ".gradle": "gradle"}


def language_of(path):
    return EXT_LANG.get(PurePosixPath(str(path)).suffix.lower(), "")


def is_test_path(path):
    p = str(path).replace("\\", "/").lower()
    name = p.rsplit("/", 1)[-1]
    return (name.startswith("test_") or name.endswith(("_test.py", "_test.go", ".test.js", ".test.ts", ".spec.js",
                                                         ".spec.ts", ".test.tsx", ".spec.tsx", "test.java", "tests.cs"))
            or "/tests/" in "/" + p or "/test/" in "/" + p or "/__tests__/" in "/" + p)


# ---------------------------------------------------------------- Python
class _Anon(ast.NodeTransformer):
    """Replace identifiers/constants so structurally identical code hashes equal (type-2 clones)."""
    def visit_Name(self, n):
        return ast.copy_location(ast.Name(id="_", ctx=n.ctx), n)

    def visit_arg(self, n):
        return ast.copy_location(ast.arg(arg="_", annotation=None), n)

    def visit_Constant(self, n):
        return ast.copy_location(ast.Constant(value=type(n.value).__name__), n)

    def visit_Attribute(self, n):
        self.generic_visit(n)
        n.attr = "_"
        return n


def _body_hash(node):
    body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant)
                                         and isinstance(b.value.value, str))]      # ignore docstring
    if len(body) < 3 and sum(1 for _ in ast.walk(node)) < 25:
        return ""                                                                    # too small to be a meaningful clone
    try:
        import copy
        dumped = "".join(ast.dump(_Anon().visit(copy.deepcopy(b))) for b in body)
    except Exception:
        return ""
    return hashlib.sha1(dumped.encode()).hexdigest()[:16]


def _sig(node):
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = "..."
    ret = ""
    if getattr(node, "returns", None) is not None:
        try:
            ret = " -> " + ast.unparse(node.returns)
        except Exception:
            pass
    deco = "".join("@" + ast.unparse(d).split("(")[0] + " " for d in getattr(node, "decorator_list", []))
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else ("class" if isinstance(node, ast.ClassDef) else "def")
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"{deco}class {node.name}({bases})" if bases else f"{deco}class {node.name}"
    return f"{deco}{prefix} {node.name}({args}){ret}"


def _first_line(text):
    return (text or "").strip().splitlines()[0][:200] if (text or "").strip() else ""


def parse_python(source, path=""):
    out = Parsed("python", lines=len(source.splitlines()))
    out.is_test = is_test_path(path)
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        out.syntax_error = f"{e.msg} (line {e.lineno})"
        return out
    out.summary = _first_line(ast.get_docstring(tree))
    for node in tree.body:
        if isinstance(node, ast.If):
            t = node.test
            if isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__":
                out.is_entry = True

    def visit(body, parent=""):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.symbols.append(Symbol(node.name, "method" if parent else "function", node.lineno,
                                          node.end_lineno or node.lineno, _sig(node), _first_line(ast.get_docstring(node)),
                                          parent, _body_hash(node)))
            elif isinstance(node, ast.ClassDef):
                out.symbols.append(Symbol(node.name, "class", node.lineno, node.end_lineno or node.lineno, _sig(node),
                                          _first_line(ast.get_docstring(node)), parent))
                visit(node.body, node.name)
            elif isinstance(node, ast.Assign) and not parent:
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) > 1:
                        out.symbols.append(Symbol(t.id, "constant", node.lineno, node.end_lineno or node.lineno, t.id))
    visit(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.imports.append(ImportRef(a.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            out.imports.append(ImportRef(node.module or "", node.lineno, node.level, tuple(a.name for a in node.names)))
    return out


# ---------------------------------------------------------------- JS / TS
_JS_IMPORT = [re.compile(r"""^\s*import\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]""", re.M),
              re.compile(r"""\brequire\(\s*['"]([^'"]+)['"]\s*\)"""),
              re.compile(r"""\bimport\(\s*['"]([^'"]+)['"]\s*\)"""),
              re.compile(r"""^\s*export\s+[^'"\n]*?\s+from\s+['"]([^'"]+)['"]""", re.M)]
_JS_DEFS = [
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+([A-Za-z_$][\w$]*)\s*(\([^)]*\))", re.M), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", re.M), "class"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", re.M), "function"),
    (re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)", re.M), "interface"),
    (re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*[=<]", re.M), "type"),
    (re.compile(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)", re.M), "enum"),
]


def _line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def _block_end(lines, start):
    """Line (1-based) where a brace-delimited block starting at `start` ends; falls back to start."""
    first = lines[start - 1] if 0 < start <= len(lines) else ""
    if "{" not in first and ("=>" in first or first.rstrip().endswith(";")):
        return start                                  # one-line definition (expression-bodied arrow, declaration)
    depth, seen = 0, False
    for i in range(start - 1, min(len(lines), start + 400)):
        for ch in lines[i]:
            if ch == "{":
                depth += 1
                seen = True
            elif ch == "}":
                depth -= 1
        if seen and depth <= 0:
            return i + 1
    return start


def _comment_before(lines, line):
    i = line - 2
    while i >= 0 and not lines[i].strip():
        i -= 1
    if i >= 0:
        s = lines[i].strip()
        if s.startswith("//"):
            return s.lstrip("/ ").strip()[:200]
        if s.endswith("*/"):
            j = i
            while j >= 0 and "/*" not in lines[j]:
                j -= 1
            body = " ".join(x.strip(" */") for x in lines[max(j, 0):i + 1]).strip()
            return body[:200]
        if s.startswith("#"):
            return s.lstrip("# ").strip()[:200]
    return ""


def parse_js(source, path="", language="javascript"):
    out = Parsed(language, lines=len(source.splitlines()))
    out.is_test = is_test_path(path)
    lines = source.splitlines()
    for rx in _JS_IMPORT:
        for m in rx.finditer(source):
            out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    for rx, kind in _JS_DEFS:
        for m in rx.finditer(source):
            line = _line_of(source, m.start(1))
            sig = f"{kind} {m.group(1)}" + (m.group(2) if m.lastindex and m.lastindex >= 2 and kind == "function" else "")
            out.symbols.append(Symbol(m.group(1), kind, line, _block_end(lines, line), sig, _comment_before(lines, line)))
    out.symbols.sort(key=lambda s: s.line)
    first = next((ln.strip() for ln in lines if ln.strip()), "")
    if first.startswith(("//", "/*", "*")):
        out.summary = first.lstrip("/* ").strip()[:200]
    out.is_entry = bool(re.search(r"\blisten\(|createRoot\(|ReactDOM\.render|new Vue\(|app\.listen", source))
    return out


# ---------------------------------------------------------------- Go / Rust / JVM / C / others
def parse_go(source, path=""):
    out = Parsed("go", lines=len(source.splitlines()), is_test=is_test_path(path))
    lines = source.splitlines()
    for m in re.finditer(r"^func\s+(?:\((\w+\s+\*?(\w+))\)\s+)?(\w+)\s*(\([^)]*\))", source, re.M):
        line = _line_of(source, m.start())
        out.symbols.append(Symbol(m.group(3), "method" if m.group(2) else "function", line, _block_end(lines, line),
                                  f"func {m.group(3)}{m.group(4)}", _comment_before(lines, line), m.group(2) or ""))
    for m in re.finditer(r"^type\s+(\w+)\s+(struct|interface)", source, re.M):
        line = _line_of(source, m.start())
        out.symbols.append(Symbol(m.group(1), m.group(2), line, _block_end(lines, line), f"type {m.group(1)} {m.group(2)}",
                                  _comment_before(lines, line)))
    block = re.search(r"^import\s*\((.*?)\)", source, re.M | re.S)
    for m in re.finditer(r'"([^"]+)"', block.group(1) if block else ""):
        out.imports.append(ImportRef(m.group(1), _line_of(source, block.start(1) + m.start())))
    for m in re.finditer(r'^import\s+(?:\w+\s+)?"([^"]+)"', source, re.M):
        out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    out.is_entry = bool(re.search(r"^package\s+main\b", source, re.M) and re.search(r"^func\s+main\s*\(", source, re.M))
    return out


def parse_rust(source, path=""):
    out = Parsed("rust", lines=len(source.splitlines()), is_test=is_test_path(path))
    lines = source.splitlines()
    for m in re.finditer(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\w+)\s*(<[^>]*>)?\s*(\([^)]*\))", source, re.M):
        line = _line_of(source, m.start(1))
        out.symbols.append(Symbol(m.group(1), "function", line, _block_end(lines, line), f"fn {m.group(1)}{m.group(3)}",
                                  _comment_before(lines, line)))
    for m in re.finditer(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait)\s+(\w+)", source, re.M):
        line = _line_of(source, m.start(2))
        out.symbols.append(Symbol(m.group(2), m.group(1), line, _block_end(lines, line), f"{m.group(1)} {m.group(2)}",
                                  _comment_before(lines, line)))
    for m in re.finditer(r"^\s*(?:pub\s+)?use\s+([\w:]+)", source, re.M):
        out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    for m in re.finditer(r"^\s*(?:pub\s+)?mod\s+(\w+)\s*;", source, re.M):
        out.imports.append(ImportRef("mod::" + m.group(1), _line_of(source, m.start())))
    out.is_entry = bool(re.search(r"^\s*fn\s+main\s*\(", source, re.M))
    return out


def parse_jvm(source, path="", language="java"):
    out = Parsed(language, lines=len(source.splitlines()), is_test=is_test_path(path))
    lines = source.splitlines()
    for m in re.finditer(r"^\s*(?:(?:public|private|protected|internal|abstract|final|open|data|sealed|static)\s+)*"
                         r"(class|interface|enum|object|record)\s+(\w+)", source, re.M):
        line = _line_of(source, m.start(2))
        out.symbols.append(Symbol(m.group(2), "class" if m.group(1) in ("class", "object", "record") else m.group(1),
                                  line, _block_end(lines, line), f"{m.group(1)} {m.group(2)}", _comment_before(lines, line)))
    if language == "java":
        rx = re.compile(r"^\s*(?:(?:public|private|protected|static|final|abstract|synchronized)\s+)+[\w<>\[\],\s?]+?\s+(\w+)\s*(\([^)]*\))\s*(?:throws[^{]*)?\{", re.M)
    else:
        rx = re.compile(r"^\s*(?:(?:public|private|protected|internal|override|suspend|open)\s+)*fun\s+(?:<[^>]*>\s*)?(?:\w+\.)?(\w+)\s*(\([^)]*\))", re.M)
    for m in rx.finditer(source):
        line = _line_of(source, m.start(1))
        out.symbols.append(Symbol(m.group(1), "method", line, _block_end(lines, line), f"{m.group(1)}{m.group(2)}",
                                  _comment_before(lines, line)))
    for m in re.finditer(r"^\s*import\s+(?:static\s+)?([\w.]+)", source, re.M):
        out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    out.is_entry = bool(re.search(r"static\s+void\s+main\s*\(|^\s*fun\s+main\s*\(", source, re.M))
    return out


def parse_c(source, path="", language="c"):
    out = Parsed(language, lines=len(source.splitlines()), is_test=is_test_path(path))
    lines = source.splitlines()
    for m in re.finditer(r"^[A-Za-z_][\w\s\*&:<>,]*?\s+\**(\w+)\s*(\([^;{)]*\))\s*\{", source, re.M):
        if m.group(1) in ("if", "for", "while", "switch", "return", "else"):
            continue
        line = _line_of(source, m.start(1))
        out.symbols.append(Symbol(m.group(1), "function", line, _block_end(lines, line), f"{m.group(1)}{m.group(2)}",
                                  _comment_before(lines, line)))
    for m in re.finditer(r"^\s*(?:typedef\s+)?(struct|class|enum)\s+(\w+)", source, re.M):
        line = _line_of(source, m.start(2))
        out.symbols.append(Symbol(m.group(2), m.group(1), line, _block_end(lines, line), f"{m.group(1)} {m.group(2)}"))
    for m in re.finditer(r'^\s*#\s*include\s+"([^"]+)"', source, re.M):
        out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    out.is_entry = bool(re.search(r"\bint\s+main\s*\(", source))
    return out


def parse_generic(source, path="", language=""):
    out = Parsed(language, lines=len(source.splitlines()), is_test=is_test_path(path))
    if language == "sql":
        for m in re.finditer(r"^\s*create\s+(?:or\s+replace\s+)?(table|view|function|procedure|index)\s+(?:if\s+not\s+exists\s+)?([\w.\"]+)", source, re.M | re.I):
            out.symbols.append(Symbol(m.group(2).strip('"'), m.group(1).lower(), _line_of(source, m.start()),
                                      _line_of(source, m.start()), f"create {m.group(1).lower()} {m.group(2)}"))
    elif language == "php":
        for m in re.finditer(r"^\s*(?:abstract\s+|final\s+)?(class|interface|trait)\s+(\w+)", source, re.M):
            out.symbols.append(Symbol(m.group(2), m.group(1), _line_of(source, m.start()), _line_of(source, m.start()),
                                      f"{m.group(1)} {m.group(2)}"))
        for m in re.finditer(r"^\s*(?:public\s+|private\s+|protected\s+|static\s+)*function\s+(\w+)\s*(\([^)]*\))", source, re.M):
            out.symbols.append(Symbol(m.group(1), "function", _line_of(source, m.start()), _line_of(source, m.start()),
                                      f"function {m.group(1)}{m.group(2)}"))
        for m in re.finditer(r"""^\s*(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]""", source, re.M):
            out.imports.append(ImportRef(m.group(1), _line_of(source, m.start())))
    elif language == "ruby":
        for m in re.finditer(r"^\s*(class|module)\s+(\w+)", source, re.M):
            out.symbols.append(Symbol(m.group(2), "class", _line_of(source, m.start()), _line_of(source, m.start()), f"{m.group(1)} {m.group(2)}"))
        for m in re.finditer(r"^\s*def\s+(?:self\.)?(\w+[?!]?)", source, re.M):
            out.symbols.append(Symbol(m.group(1), "function", _line_of(source, m.start()), _line_of(source, m.start()), f"def {m.group(1)}"))
    elif language == "csharp":
        for m in re.finditer(r"^\s*(?:(?:public|private|internal|protected|static|abstract|sealed|partial)\s+)*(class|interface|struct|enum|record)\s+(\w+)", source, re.M):
            out.symbols.append(Symbol(m.group(2), m.group(1), _line_of(source, m.start()), _line_of(source, m.start()), f"{m.group(1)} {m.group(2)}"))
    elif language == "shell":
        for m in re.finditer(r"^\s*(?:function\s+)?(\w+)\s*\(\)\s*\{", source, re.M):
            out.symbols.append(Symbol(m.group(1), "function", _line_of(source, m.start()), _line_of(source, m.start()), f"{m.group(1)}()"))
    elif language in ("html", "markdown"):
        m = re.search(r"<title>([^<]*)</title>" if language == "html" else r"^#\s+([^\n]+)", source, re.M)
        out.summary = (m.group(1).strip()[:200] if m else "")
    return out


def parse_file(path, source):
    lang = language_of(path)
    if lang == "python":
        return parse_python(source, str(path))
    if lang in ("javascript", "typescript", "vue", "svelte"):
        if lang in ("vue", "svelte"):
            m = re.search(r"<script[^>]*>(.*?)</script>", source, re.S)
            source = m.group(1) if m else ""
        return parse_js(source, str(path), "typescript" if lang == "typescript" else lang if lang in ("vue", "svelte") else "javascript")
    if lang == "go":
        return parse_go(source, str(path))
    if lang == "rust":
        return parse_rust(source, str(path))
    if lang in ("java", "kotlin"):
        return parse_jvm(source, str(path), lang)
    if lang in ("c", "cpp"):
        return parse_c(source, str(path), lang)
    return parse_generic(source, str(path), lang)
