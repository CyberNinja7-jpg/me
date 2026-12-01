"""Static analysis of source files (deep for Python, line-based for others)."""
import ast
import re

from coding.language_support import LanguageSupport

_BRANCHES = (ast.If, ast.For, ast.While, ast.Try, ast.ExceptHandler, ast.BoolOp,
             ast.IfExp, ast.comprehension, ast.With, ast.AsyncFor, ast.AsyncWith)


def complexity(node):
    return 1 + sum(isinstance(n, _BRANCHES) for n in ast.walk(node))


class CodeAnalyzer:
    LONG_FUNCTION = 50
    HIGH_COMPLEXITY = 10

    def __init__(self, policy):
        self.policy = policy

    def analyze_source(self, source, path="<string>"):
        lang = LanguageSupport.detect(path)
        lines = source.splitlines()
        info = {"path": path, "language": lang, "lines": len(lines),
                "blank_lines": sum(1 for ln in lines if not ln.strip()),
                "todos": len(re.findall(r"\b(TODO|FIXME|XXX)\b", source)), "issues": []}
        if lang != "python":
            return info
        try:
            tree = ast.parse(source)
        except SyntaxError as e:
            info.update(syntax_ok=False, syntax_error=f"{e.msg} (line {e.lineno})")
            info["issues"].append(f"syntax error: {e.msg} at line {e.lineno}")
            return info
        info["syntax_ok"] = True
        funcs, classes, imports = [], [], []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                length = (node.end_lineno or node.lineno) - node.lineno + 1
                cx = complexity(node)
                funcs.append({"name": node.name, "line": node.lineno, "args": [a.arg for a in node.args.args],
                              "length": length, "complexity": cx, "has_docstring": bool(ast.get_docstring(node))})
                if length > self.LONG_FUNCTION:
                    info["issues"].append(f"{node.name}() is long ({length} lines)")
                if cx > self.HIGH_COMPLEXITY:
                    info["issues"].append(f"{node.name}() is complex (cyclomatic {cx})")
            elif isinstance(node, ast.ClassDef):
                classes.append({"name": node.name, "line": node.lineno,
                                "methods": [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]})
            elif isinstance(node, ast.Import):
                imports += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or ".")
            elif isinstance(node, ast.ExceptHandler) and node.type is None:
                info["issues"].append(f"bare 'except:' at line {node.lineno}")
        info.update(functions=funcs, classes=classes, imports=sorted(set(imports)))
        return info

    def analyze(self, path):
        p = self.policy.resolve_path(path)
        return self.analyze_source(p.read_text(encoding="utf-8", errors="replace"), self.policy.relative(p))

    def report(self, path):
        a = self.analyze(path)
        out = [f"{a['path']}: {a['language']}, {a['lines']} lines, {a['todos']} TODO/FIXME"]
        if a.get("syntax_ok") is False:
            out.append(f"SYNTAX ERROR: {a['syntax_error']}")
            return "\n".join(out)
        for c in a.get("classes", []):
            out.append(f"class {c['name']} (line {c['line']}): {', '.join(c['methods']) or 'no methods'}")
        for f in a.get("functions", []):
            out.append(f"def {f['name']}({', '.join(f['args'])}) line {f['line']}, "
                       f"{f['length']} lines, complexity {f['complexity']}")
        if a.get("imports"):
            out.append("imports: " + ", ".join(a["imports"]))
        out += [f"issue: {i}" for i in a["issues"]]
        return "\n".join(out)
