"""Project intelligence: a persistent, incremental code index with an import graph and ranked retrieval.

* Incremental: files are re-parsed only when their content hash changes; deleted files are dropped.
* Structured: definitions (functions, classes, methods...) and imports, not just text lines.
* Retrieval: BM25 over definition-level documents fused (reciprocal-rank fusion) with a hashed-embedding
  similarity, then expanded along the import graph. Returns compact excerpts within a size budget.
* Safe: secrets/credential files are never indexed (same rule as the file tools).
"""
import hashlib
import json
import math
import os
import re
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path

from coding.parsers import EXT_LANG, is_test_path, language_of, parse_file
from memory.vector_store import embed
from tools.filesystem import SKIP_DIRS

MAX_FILE_BYTES = 1_000_000
MAX_FILES = 5000
SKIP_EXTRA = {"dist", "build", "target", "out", ".next", ".nuxt", ".gradle", ".idea", ".vscode", ".tox", ".mypy_cache",
              ".pytest_cache", "coverage", "site-packages", ".eggs", "vendor", "bower_components"}
INDEXED_EXT = set(EXT_LANG)

FRAMEWORKS = {
    "django": "Django", "flask": "Flask", "fastapi": "FastAPI", "starlette": "Starlette", "pytest": "pytest",
    "sqlalchemy": "SQLAlchemy", "numpy": "NumPy", "pandas": "pandas", "torch": "PyTorch", "tensorflow": "TensorFlow",
    "requests": "requests", "aiohttp": "aiohttp", "celery": "Celery", "pydantic": "Pydantic", "tkinter": "tkinter",
    "react": "React", "react-dom": "React", "vue": "Vue", "@angular/core": "Angular", "next": "Next.js",
    "express": "Express", "@nestjs/core": "NestJS", "svelte": "Svelte", "jest": "Jest", "mocha": "Mocha",
    "vite": "Vite", "webpack": "webpack", "electron": "Electron", "tailwindcss": "Tailwind CSS", "typescript": "TypeScript",
    "org.springframework": "Spring", "androidx": "Android (AndroidX)", "android": "Android", "org.junit": "JUnit",
    "github.com/gin-gonic/gin": "Gin", "github.com/spf13/cobra": "Cobra", "tokio": "Tokio", "actix_web": "Actix",
    "serde": "Serde", "axum": "Axum", "laravel": "Laravel", "symfony": "Symfony",
}
CONFIG_FILES = {
    "dockerfile": "Docker", "docker-compose.yml": "Docker Compose", "docker-compose.yaml": "Docker Compose",
    "makefile": "Make", "tsconfig.json": "TypeScript config", "pyproject.toml": "Python project", "setup.py": "Python package",
    "setup.cfg": "Python package", "tox.ini": "tox", "pytest.ini": "pytest", ".eslintrc": "ESLint", ".eslintrc.json": "ESLint",
    ".prettierrc": "Prettier", ".gitignore": "git ignore", ".env.example": "env template", "package.json": "npm package",
    "go.mod": "Go module", "cargo.toml": "Cargo", "pom.xml": "Maven", "build.gradle": "Gradle", "build.gradle.kts": "Gradle",
    "androidmanifest.xml": "Android manifest", "requirements.txt": "pip requirements", "gemfile": "Bundler",
    "composer.json": "Composer", "nginx.conf": "nginx", "procfile": "Procfile", ".travis.yml": "Travis CI",
}
ENTRY_NAMES = {"main.py", "app.py", "manage.py", "__main__.py", "wsgi.py", "asgi.py", "cli.py", "server.py", "index.js",
               "server.js", "app.js", "main.js", "index.ts", "main.ts", "main.go", "main.rs", "Main.java", "Program.cs"}


def split_identifier(text):
    """'getUserName' / 'get_user_name' / 'HTTPServer2' -> ['get','user','name'], etc."""
    words = []
    for chunk in re.split(r"[^A-Za-z0-9]+", text):
        words += [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", chunk)]
    return words


STOPWORDS = {"the", "and", "for", "from", "with", "that", "this", "are", "how", "what", "which", "into", "when", "where",
             "does", "can", "not", "was", "were", "has", "have", "its", "their", "them", "all", "any", "one", "use", "used",
             "using", "get", "set", "new", "out", "off", "per", "via", "etc", "should", "would", "could", "each", "other"}


def stem(t):
    if len(t) > 5 and t.endswith("ies"):
        return t[:-3] + "y"
    for suf in ("ing", "ed", "es", "s"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[:-len(suf)]
    return t


def tokenize(text):
    out = []
    for raw in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        low = raw.lower()
        parts = split_identifier(raw)
        for w in ([low] + (parts if len(parts) > 1 else [])):
            if w not in STOPWORDS and len(w) > 1:
                out.append(stem(w))
    return out


class ProjectIndex:
    def __init__(self, db, policy):
        self.db = db
        self.policy = policy
        self.root = str(policy.workspace)
        self._text_cache = {}
        self._bm25 = None
        self._fingerprint = None

    # ------------------------------------------------------------------ building
    def _walk(self):
        base = self.policy.workspace
        found = []
        for dirpath, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in SKIP_EXTRA and not d.endswith(".egg-info")]
            for f in files:
                p = Path(dirpath) / f
                rel = str(p.relative_to(base)).replace(os.sep, "/")
                if p.suffix.lower() not in INDEXED_EXT and f.lower() not in CONFIG_FILES:
                    continue
                if self.policy.is_sensitive(rel) and not self.policy.allow_sensitive:
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size > MAX_FILE_BYTES:
                    continue
                found.append((rel, p, st))
                if len(found) >= MAX_FILES:
                    return found
        return found

    def update(self, force=False):
        """Bring the index up to date. Returns counts: scanned, reparsed, unchanged, removed."""
        existing = {r["path"]: r for r in self.db.query("SELECT path, hash, mtime FROM index_files WHERE root=?", (self.root,))}
        seen, reparsed, unchanged = set(), 0, 0
        for rel, p, st in self._walk():
            seen.add(rel)
            old = existing.get(rel)
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:2048]:
                continue
            digest = hashlib.sha1(data).hexdigest()
            if old and old["hash"] == digest and not force:
                unchanged += 1
                continue
            self._index_file(rel, data.decode("utf-8", errors="replace"), digest, st.st_mtime)
            reparsed += 1
        removed = [p for p in existing if p not in seen]
        for p in removed:
            self._drop(p)
        if reparsed or removed:
            self._resolve_imports()
            self._bm25 = None
        self._fingerprint = self._current_fingerprint()
        return {"scanned": len(seen), "reparsed": reparsed, "unchanged": unchanged, "removed": len(removed)}

    def _current_fingerprint(self):
        return hash(tuple(sorted((rel, st.st_mtime_ns, st.st_size) for rel, _, st in self._walk())))

    def ensure_fresh(self, max_age=None):
        """Re-index only if a file was added, removed or modified (cheap stat-based check, not a timer)."""
        if self._fingerprint is None or self._current_fingerprint() != self._fingerprint:
            return self.update()
        return None

    def _drop(self, rel):
        for table in ("index_files", "index_symbols", "index_imports"):
            self.db.execute(f"DELETE FROM {table} WHERE root=? AND path=?", (self.root, rel))
        self._text_cache.pop(rel, None)

    def _index_file(self, rel, source, digest, mtime):
        self._drop(rel)
        parsed = parse_file(rel, source)
        meta = {"entry": parsed.is_entry or Path(rel).name in ENTRY_NAMES, "test": parsed.is_test or is_test_path(rel),
                "syntax_error": parsed.syntax_error}
        self.db.execute("INSERT OR REPLACE INTO index_files (root, path, hash, language, lines, mtime, summary, indexed_at, meta) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (self.root, rel, digest, parsed.language or language_of(rel), parsed.lines, mtime,
                         parsed.summary, time.time(), json.dumps(meta)))
        self.db.executemany(
            "INSERT INTO index_symbols (root, path, name, kind, line, end_line, signature, doc, parent, body_hash) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(self.root, rel, s.name, s.kind, s.line, s.end_line, s.signature, s.doc, s.parent, s.body_hash)
             for s in parsed.symbols])
        self.db.executemany(
            "INSERT INTO index_imports (root, path, module, target, line) VALUES (?,?,?,?,?)",
            [(self.root, rel, json.dumps([i.module, i.level, list(i.names)]), None, i.line) for i in parsed.imports])

    # ------------------------------------------------------------------ import resolution
    def _resolve_imports(self):
        paths = {r["path"] for r in self.db.query("SELECT path FROM index_files WHERE root=?", (self.root,))}
        by_dir = defaultdict(list)
        for p in paths:
            by_dir[str(Path(p).parent).replace("\\", "/")].append(p)
        go_mod = self._go_module()
        rows = self.db.query("SELECT id, path, module FROM index_imports WHERE root=?", (self.root,))
        updates = []
        for r in rows:
            module, level, names = json.loads(r["module"])
            targets = self._resolve_one(r["path"], module, level, names, paths, by_dir, go_mod)
            updates.append((json.dumps(sorted(targets)) if targets else None, r["id"]))
        self.db.executemany("UPDATE index_imports SET target=? WHERE id=?", updates)

    def _go_module(self):
        gm = self.policy.workspace / "go.mod"
        if gm.exists():
            m = re.search(r"^module\s+(\S+)", gm.read_text(errors="replace"), re.M)
            return m.group(1) if m else ""
        return ""

    def _resolve_one(self, src, module, level, names, paths, by_dir, go_mod):
        lang = language_of(src)
        srcdir = str(Path(src).parent).replace("\\", "/")
        srcdir = "" if srcdir == "." else srcdir

        def join(*parts):
            return "/".join(p for p in parts if p).replace("//", "/")

        found = set()
        if lang == "python":
            if level:
                base = Path(srcdir or ".")
                for _ in range(level - 1):
                    base = base.parent
                prefix = str(base).replace("\\", "/")
                prefix = "" if prefix == "." else prefix
                mod_path = join(prefix, module.replace(".", "/")) if module else prefix
                cands = [mod_path]
                bases = [mod_path]
            else:
                mod_path = module.replace(".", "/")
                roots = {""} | {join(*Path(srcdir).parts[:i]) for i in range(1, len(Path(srcdir).parts) + 1)} if srcdir else {""}
                cands = [join(r, mod_path) for r in roots]
                bases = cands
            for c in cands:
                for t in (c + ".py", join(c, "__init__.py")):
                    if t in paths:
                        found.add(t)
            for n in names:                                    # from pkg import submodule
                for b in bases:
                    for t in (join(b, n) + ".py", join(b, n, "__init__.py")):
                        if t in paths:
                            found.add(t)
            return found
        if lang in ("javascript", "typescript", "vue", "svelte"):
            if not module.startswith("."):
                return found
            base = os.path.normpath(join(srcdir, module)).replace("\\", "/")
            for ext in ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte", "/index.ts", "/index.tsx", "/index.js", "/index.jsx"):
                if base + ext in paths:
                    found.add(base + ext)
                    break
            return found
        if lang == "go":
            if go_mod and module.startswith(go_mod):
                d = module[len(go_mod):].strip("/")
                return {p for p in by_dir.get(d, []) if p.endswith(".go") and not p.endswith("_test.go")}
            return found
        if lang == "rust":
            if module.startswith("mod::"):
                name = module[5:]
                for t in (join(srcdir, name + ".rs"), join(srcdir, name, "mod.rs")):
                    if t in paths:
                        found.add(t)
            elif module.startswith(("crate::", "self::", "super::")):
                parts = [x for x in module.split("::")[1:] if x]
                for k in range(len(parts), 0, -1):
                    for root in ("src", srcdir, ""):
                        for t in (join(root, *parts[:k]) + ".rs", join(root, *parts[:k], "mod.rs")):
                            if t in paths:
                                found.add(t)
                    if found:
                        break
            return found
        if lang in ("java", "kotlin"):
            tail = module.replace(".", "/")
            for ext in (".java", ".kt"):
                for p in paths:
                    if p.endswith("/" + tail + ext) or p == tail + ext:
                        found.add(p)
            return found
        if lang in ("c", "cpp"):
            for t in (join(srcdir, module), module):
                if t in paths:
                    found.add(t)
                    break
            return found
        if lang == "php":
            t = os.path.normpath(join(srcdir, module)).replace("\\", "/")
            if t in paths:
                found.add(t)
        return found

    # ------------------------------------------------------------------ graph queries
    def files(self):
        return self.db.query("SELECT path, language, lines, summary, meta FROM index_files WHERE root=? ORDER BY path", (self.root,))

    def _edges(self):
        edges = defaultdict(set)
        external = defaultdict(set)
        for r in self.db.query("SELECT path, module, target FROM index_imports WHERE root=?", (self.root,)):
            if r["target"]:
                for t in json.loads(r["target"]):
                    if t != r["path"]:
                        edges[r["path"]].add(t)
            else:
                module, level, _ = json.loads(r["module"])
                if module and not level and not module.startswith((".", "mod::", "crate::", "self::", "super::")):
                    external[r["path"]].add(module.split("/")[0].split(".")[0] if not module.startswith("@") else "/".join(module.split("/")[:2]))
        return edges, external

    def dependencies(self, path):
        edges, _ = self._edges()
        return sorted(edges.get(path, ()))

    def dependents(self, path):
        edges, _ = self._edges()
        return sorted(p for p, ts in edges.items() if path in ts)

    def impact(self, path, limit=200):
        """Everything that (transitively) depends on `path`: what could break if it changes."""
        edges, _ = self._edges()
        rev = defaultdict(set)
        for s, ts in edges.items():
            for t in ts:
                rev[t].add(s)
        seen, stack = set(), [path]
        while stack and len(seen) < limit:
            cur = stack.pop()
            for d in rev.get(cur, ()):
                if d not in seen:
                    seen.add(d)
                    stack.append(d)
        return sorted(seen)

    def cycles(self):
        """Strongly connected components with more than one file (Tarjan, iterative)."""
        edges, _ = self._edges()
        nodes = set(edges) | {t for ts in edges.values() for t in ts}
        index, low, onstack, stack, sccs, counter = {}, {}, set(), [], [], [0]
        for start in sorted(nodes):
            if start in index:
                continue
            work = [(start, iter(sorted(edges.get(start, ()))))]
            index[start] = low[start] = counter[0]; counter[0] += 1
            stack.append(start); onstack.add(start)
            while work:
                node, it = work[-1]
                advanced = False
                for nxt in it:
                    if nxt not in index:
                        index[nxt] = low[nxt] = counter[0]; counter[0] += 1
                        stack.append(nxt); onstack.add(nxt)
                        work.append((nxt, iter(sorted(edges.get(nxt, ()))))); advanced = True
                        break
                    elif nxt in onstack:
                        low[node] = min(low[node], index[nxt])
                if advanced:
                    continue
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    comp = []
                    while True:
                        w = stack.pop(); onstack.discard(w); comp.append(w)
                        if w == node:
                            break
                    if len(comp) > 1:
                        sccs.append(sorted(comp))
        return sorted(sccs)

    def entry_points(self):
        out = []
        for f in self.files():
            meta = json.loads(f["meta"] or "{}")
            if meta.get("entry") and not meta.get("test"):
                out.append(f["path"])
        for name, label in (("package.json", "main/scripts"), ):
            pj = self.policy.workspace / name
            if pj.exists():
                try:
                    data = json.loads(pj.read_text())
                    if data.get("main"):
                        out.append(f"{data['main']} (package.json main)")
                    for k in ("start", "dev", "build", "test"):
                        if k in data.get("scripts", {}):
                            out.append(f"npm run {k}: {data['scripts'][k]}")
                except ValueError:
                    pass
        return sorted(set(out))

    def orphans(self):
        """Source files nothing imports and that are not entry points, tests or config: candidates for obsolete code."""
        edges, _ = self._edges()
        imported = {t for ts in edges.values() for t in ts}
        out = []
        for f in self.files():
            meta = json.loads(f["meta"] or "{}")
            if f["language"] not in ("python", "javascript", "typescript", "go", "rust", "java", "kotlin"):
                continue
            if f["path"] in imported or meta.get("entry") or meta.get("test"):
                continue
            if Path(f["path"]).name in ("__init__.py", "conftest.py", "setup.py") or f["lines"] < 3:
                continue
            out.append(f["path"])
        return sorted(out)

    def hubs(self, n=5):
        edges, _ = self._edges()
        indeg = Counter(t for ts in edges.values() for t in ts if not t.endswith("__init__.py"))
        return indeg.most_common(n)

    # ------------------------------------------------------------------ frameworks / deps / config
    def dependency_files(self):
        out = {}
        ws = self.policy.workspace

        def read(name):
            p = ws / name
            return p.read_text(errors="replace") if p.exists() else None
        t = read("requirements.txt")
        if t is not None:
            deps = [re.split(r"[=<>!~\[; ]", ln.strip())[0] for ln in t.splitlines() if ln.strip() and not ln.startswith(("#", "-"))]
            out["requirements.txt"] = {"deps": deps, "unpinned": [d for d, ln in zip(deps, [x for x in t.splitlines() if x.strip() and not x.startswith(("#", "-"))]) if "==" not in ln]}
        t = read("pyproject.toml")
        if t is not None:
            try:
                import tomllib
                data = tomllib.loads(t)
                deps = [re.split(r"[=<>!~\[; ]", d.strip())[0] for d in data.get("project", {}).get("dependencies", [])]
                deps += list(data.get("tool", {}).get("poetry", {}).get("dependencies", {}))
                out["pyproject.toml"] = {"deps": [d for d in deps if d != "python"]}
            except Exception:
                out["pyproject.toml"] = {"deps": []}
        t = read("package.json")
        if t is not None:
            try:
                data = json.loads(t)
                out["package.json"] = {"deps": sorted(data.get("dependencies", {})), "dev": sorted(data.get("devDependencies", {}))}
            except ValueError:
                out["package.json"] = {"deps": [], "error": "invalid JSON"}
        t = read("go.mod")
        if t is not None:
            out["go.mod"] = {"deps": re.findall(r"^\s*(?:require\s+)?([\w.\-/]+\.[\w.\-/]+)\s+v[\w.\-+]+", t, re.M)}
        t = read("Cargo.toml")
        if t is not None:
            sec = re.search(r"\[dependencies\](.*?)(?:\n\[|\Z)", t, re.S)
            out["Cargo.toml"] = {"deps": re.findall(r"^(\w[\w\-]*)\s*=", sec.group(1), re.M) if sec else []}
        t = read("pom.xml")
        if t is not None:
            out["pom.xml"] = {"deps": re.findall(r"<artifactId>([^<]+)</artifactId>", t)}
        for g in ("build.gradle", "build.gradle.kts"):
            t = read(g)
            if t is not None:
                out[g] = {"deps": re.findall(r"""(?:implementation|api|compileOnly|testImplementation)\s*\(?\s*['"]([^'"]+)['"]""", t)}
        t = read("composer.json")
        if t is not None:
            try:
                out["composer.json"] = {"deps": sorted(json.loads(t).get("require", {}))}
            except ValueError:
                pass
        t = read("Gemfile")
        if t is not None:
            out["Gemfile"] = {"deps": re.findall(r"^\s*gem\s+['\"]([^'\"]+)", t, re.M)}
        return out

    def frameworks(self):
        found = set()
        deps = set()
        for info in self.dependency_files().values():
            deps |= {d.lower() for d in info.get("deps", []) + info.get("dev", [])}
        _, external = self._edges()
        mods = {m.lower() for ms in external.values() for m in ms}
        for key, label in FRAMEWORKS.items():
            k = key.lower()
            if k in deps or k in mods or any(d.startswith(k + ".") or d.startswith(k + ":") for d in deps | mods):
                found.add(label)
        names = {Path(f["path"]).name.lower() for f in self.files()}
        if "androidmanifest.xml" in names:
            found.add("Android")
        if "manage.py" in names and "Django" not in found and any("django" in d for d in deps):
            found.add("Django")
        return sorted(found)

    def config_report(self):
        ws = self.policy.workspace
        found, findings = [], []
        for dirpath, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in SKIP_EXTRA]
            for f in files:
                rel = str((Path(dirpath) / f).relative_to(ws)).replace(os.sep, "/")
                low = f.lower()
                if low in CONFIG_FILES:
                    found.append({"path": rel, "kind": CONFIG_FILES[low]})
                elif rel.startswith(".github/workflows/") and low.endswith((".yml", ".yaml")):
                    found.append({"path": rel, "kind": "GitHub Actions"})
        names = {c["path"] for c in found}
        if not (ws / ".gitignore").exists() and any(ws.iterdir()):
            findings.append("no .gitignore")
        if (ws / ".env").exists():
            ign = (ws / ".gitignore").read_text(errors="replace") if (ws / ".gitignore").exists() else ""
            if ".env" not in ign:
                findings.append(".env exists but is not listed in .gitignore (risk of committing secrets)")
        for c in found:
            if c["kind"] == "Docker":
                txt = (ws / c["path"]).read_text(errors="replace")
                if not re.search(r"^\s*USER\s+(?!root)", txt, re.M):
                    findings.append(f"{c['path']}: container runs as root (no USER instruction)")
                if re.search(r"^\s*FROM\s+\S+:latest\b|^\s*FROM\s+[^:\s@]+\s*$", txt, re.M):
                    findings.append(f"{c['path']}: base image is not pinned to a version")
        for name, info in self.dependency_files().items():
            if info.get("unpinned"):
                findings.append(f"{name}: {len(info['unpinned'])} dependencies are not pinned ({', '.join(info['unpinned'][:4])}...)")
        if not self.test_locations()["files"]:
            findings.append("no test files found")
        if not any(Path(n).name.lower().startswith("readme") for n in (p.name for p in ws.iterdir())):
            findings.append("no README")
        return {"files": found, "findings": findings}

    def test_locations(self):
        files = [f["path"] for f in self.files() if json.loads(f["meta"] or "{}").get("test")]
        dirs = sorted({str(Path(p).parent) for p in files})
        return {"files": files, "dirs": dirs}

    # ------------------------------------------------------------------ duplicates / dead code
    def _read(self, rel):
        row = self.db.query("SELECT hash FROM index_files WHERE root=? AND path=?", (self.root, rel))
        digest = row[0]["hash"] if row else ""
        cached = self._text_cache.get(rel)
        if cached and cached[0] == digest:
            return cached[1]
        try:
            text = (self.policy.workspace / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        if len(self._text_cache) > 400:
            self._text_cache.clear()
        self._text_cache[rel] = (digest, text)
        return text

    def find_duplicates(self, min_lines=6, limit=15):
        """Python: functions with the same structure (names/constants ignored). Other languages: repeated line blocks."""
        groups = defaultdict(list)
        for r in self.db.query("SELECT path, name, line, end_line, body_hash FROM index_symbols WHERE root=? AND body_hash != '' AND body_hash IS NOT NULL", (self.root,)):
            groups[r["body_hash"]].append(r)
        out = []
        for h, items in groups.items():
            if len(items) > 1 and (items[0]["end_line"] - items[0]["line"] + 1) >= 4:
                out.append({"kind": "function", "size": items[0]["end_line"] - items[0]["line"] + 1,
                            "locations": [f"{i['path']}:{i['line']} {i['name']}" for i in items]})
        windows = defaultdict(set)
        for f in self.files():
            if f["language"] in ("python", "markdown", "json", "yaml", "toml", "xml", "html", "css", "sql"):
                if f["language"] == "python":
                    continue                          # Python is covered structurally above
            if f["language"] in ("markdown", "json", "yaml", "toml", "xml"):
                continue
            lines = [ln.strip() for ln in self._read(f["path"]).splitlines()]
            keep = [(i + 1, re.sub(r"\s+", " ", ln)) for i, ln in enumerate(lines)
                    if ln and not ln.startswith(("//", "#", "*", "/*")) and len(ln) > 3 and ln not in ("{", "}", "});", "end")]
            for i in range(len(keep) - min_lines + 1):
                blob = "\n".join(x[1] for x in keep[i:i + min_lines])
                windows[hashlib.sha1(blob.encode()).hexdigest()].add((f["path"], keep[i][0]))
        seen_pairs = set()
        for h, locs in windows.items():
            if len(locs) > 1:
                files = tuple(sorted({p for p, _ in locs}))
                key = (files, min(l for _, l in locs) // 10)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                out.append({"kind": "block", "size": min_lines, "locations": [f"{p}:{l}" for p, l in sorted(locs)][:6]})
        out.sort(key=lambda d: (-d["size"], -len(d["locations"])))
        return out[:limit]

    def dead_code(self, limit=30):
        """Definitions whose name is never used anywhere else (name-based, so dynamic use is not detected)."""
        counts = Counter()
        for f in self.files():
            if f["language"] in ("markdown", "json", "yaml", "toml", "xml", "html", "css"):
                continue
            counts.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", self._read(f["path"])))
        test_paths = {f["path"] for f in self.files() if json.loads(f["meta"] or "{}").get("test")}
        out = []
        for s in self.db.query("SELECT path, name, kind, line, signature, parent FROM index_symbols WHERE root=? "
                               "AND kind IN ('function','class','method') ORDER BY path, line", (self.root,)):
            n = s["name"]
            if (s["path"] in test_paths or n.startswith(("test", "__")) or n in ("main", "setUp", "tearDown", "run")
                    or s["signature"].startswith("@") or (s["kind"] == "method" and not n.startswith("_"))):
                continue
            if counts[n] <= 1:
                out.append({"path": s["path"], "name": n, "kind": s["kind"], "line": s["line"]})
        return out[:limit]

    # ------------------------------------------------------------------ git
    def git_history(self, path=None, n=10):
        def git(*args):
            try:
                r = subprocess.run(["git", *args], cwd=str(self.policy.workspace), capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                return None
            return r.stdout if r.returncode == 0 else None
        if git("rev-parse", "--is-inside-work-tree") is None:
            return {"repo": False, "commits": [], "hotspots": [], "authors": 0}
        fmt = "%h|%an|%ar|%s"
        args = ["log", f"-{int(n)}", f"--pretty=format:{fmt}"] + (["--", str(path)] if path else [])
        commits = [dict(zip(("hash", "author", "when", "subject"), ln.split("|", 3)))
                   for ln in (git(*args) or "").splitlines() if ln.count("|") >= 3]
        names = (git("log", "-300", "--name-only", "--pretty=format:") or "").split()
        hotspots = Counter(x for x in names if x).most_common(8)
        authors = len(set((git("log", "-300", "--pretty=format:%an") or "").splitlines()))
        return {"repo": True, "commits": commits, "hotspots": hotspots, "authors": authors}

    # ------------------------------------------------------------------ retrieval
    def _build_search(self):
        docs = []
        for s in self.db.query("SELECT path, name, kind, line, end_line, signature, doc, parent FROM index_symbols WHERE root=?", (self.root,)):
            text = " ".join([s["name"]] * 3 + [s["signature"], s["doc"], s["parent"], s["path"]])
            docs.append({"type": "symbol", "path": s["path"], "name": s["name"], "kind": s["kind"], "line": s["line"],
                         "end": s["end_line"], "sig": s["signature"], "doc": s["doc"], "tokens": tokenize(text), "text": text})
        for f in self.files():
            imports = [json.loads(r["module"])[0] for r in self.db.query(
                "SELECT module FROM index_imports WHERE root=? AND path=?", (self.root, f["path"]))]
            head = " ".join([f["path"], f["path"], f["summary"] or "", " ".join(imports)])
            body = self._read(f["path"])[:20000] if f["language"] not in ("json", "yaml", "toml", "xml", "") else ""
            names = " ".join(s["name"] for s in self.db.query(
                "SELECT name FROM index_symbols WHERE root=? AND path=?", (self.root, f["path"])))
            text = head + " " + names
            docs.append({"type": "file", "path": f["path"], "name": Path(f["path"]).name, "kind": "file", "line": 1,
                         "end": f["lines"], "sig": f["summary"] or "", "doc": f["summary"] or "",
                         "tokens": tokenize(text + " " + body), "text": text + " " + body[:2000]})
        df = Counter()
        for d in docs:
            df.update(set(d["tokens"]))
        avg = (sum(len(d["tokens"]) for d in docs) / len(docs)) if docs else 1
        for d in docs:
            d["vec"] = embed(d["text"])
        self._bm25 = {"docs": docs, "df": df, "avg": avg or 1}

    def _bm25_scores(self, qtokens):
        b = self._bm25
        n = len(b["docs"])
        scores = []
        for d in b["docs"]:
            tf = Counter(d["tokens"])
            s = 0.0
            for t in set(qtokens):
                if t in tf:
                    idf = math.log(1 + (n - b["df"][t] + 0.5) / (b["df"][t] + 0.5))
                    s += idf * (tf[t] * 2.5) / (tf[t] + 1.5 * (0.25 + 0.75 * len(d["tokens"]) / b["avg"]))
            scores.append(s)
        return scores

    def search(self, query, k=8):
        """Ranked hits (best definition per relevant file). Files are ranked by BM25 over their body and
        definitions, weighted by how many distinct query terms they cover, fused with embedding similarity."""
        self.ensure_fresh()
        if self._bm25 is None:
            self._build_search()
        docs = self._bm25["docs"]
        q = tokenize(query)
        if not docs or not q:
            return []
        qset = set(q)
        bm = self._bm25_scores(q)
        qv = embed(query)
        files = {}
        for i, d in enumerate(docs):
            f = files.setdefault(d["path"], {"file_bm": 0.0, "cov": 0.0, "best_sym": None, "best_sym_bm": 0.0, "vs": 0.0})
            if d["type"] == "file":
                f["file_bm"] = bm[i]
                f["cov"] = len(qset & set(d["tokens"])) / len(qset)
                f["vs"] = sum(a * c for a, c in zip(qv, d["vec"]))
            elif bm[i] > f["best_sym_bm"]:
                f["best_sym_bm"], f["best_sym"] = bm[i], d
        scored = {}
        for p, f in files.items():
            agg = f["file_bm"] * (1 + f["cov"]) ** 2 + 0.6 * f["best_sym_bm"]
            if agg > 0:
                scored[p] = agg
        order1 = sorted(scored, key=lambda p: -scored[p])
        order2 = sorted(scored, key=lambda p: -files[p]["vs"])
        fused = defaultdict(float)
        for r, p in enumerate(order1[:60]):
            fused[p] += 1.0 / (60 + r)
        for r, p in enumerate(order2[:60]):
            fused[p] += 0.4 / (60 + r)
        ranked = sorted(fused, key=lambda p: -fused[p])[:k]
        hits = []
        for p in ranked:
            f = files[p]
            sym = f["best_sym"]
            if sym is not None and f["best_sym_bm"] > 0:
                hits.append({"path": p, "name": sym["name"], "kind": sym["kind"], "line": sym["line"], "end_line": sym["end"],
                             "signature": sym["sig"], "doc": sym["doc"], "score": round(fused[p] * 1000, 2), "why": "match"})
            else:
                hits.append({"path": p, "name": Path(p).name, "kind": "file", "line": 1, "end_line": 0, "signature": "",
                             "doc": "", "score": round(fused[p] * 1000, 2), "why": "file match"})
        # graph expansion: a top hit's direct imports are probably relevant too
        edges, _ = self._edges()
        have = {h["path"] for h in hits}
        extra = []
        for h in hits[:3]:
            for nb in sorted(edges.get(h["path"], ()))[:2]:
                if nb not in have and nb not in {e["path"] for e in extra}:
                    extra.append({"path": nb, "name": Path(nb).name, "kind": "file", "line": 1, "end_line": 0, "signature": "",
                                  "doc": "", "score": 0.0, "why": f"imported by {h['path']}"})
        return hits + extra[:2]

    def retrieve_context(self, query, budget_chars=6000, k=6, excerpt_lines=30):
        """Compact, budgeted excerpts for the query, so agents need not read whole files."""
        hits = self.search(query, k)
        out, used = [], 0
        for h in hits:
            if h["kind"] == "file":
                body = f"{h['path']} ({h['why']})"
            else:
                lines = self._read(h["path"]).splitlines()
                end = min(h["end_line"] or h["line"], h["line"] + excerpt_lines - 1)
                excerpt = "\n".join(f"{n}: {lines[n - 1]}" for n in range(h["line"], min(end, len(lines)) + 1))
                body = f"{h['path']}:{h['line']}  {h['signature']}\n{excerpt}"
            if used + len(body) > budget_chars:
                break
            out.append(body)
            used += len(body)
        return "\n\n".join(out)

    # ------------------------------------------------------------------ summaries
    def stats(self):
        files = self.files()
        langs = Counter(f["language"] for f in files if f["language"])
        loc = Counter()
        for f in files:
            if f["language"] not in ("markdown", "json", "yaml", "toml", "xml", "html", "css", ""):
                loc[f["language"]] += f["lines"]
        nsym = self.db.query("SELECT COUNT(*) n FROM index_symbols WHERE root=?", (self.root,))[0]["n"]
        return {"files": len(files), "languages": dict(langs), "lines_of_code": dict(loc), "symbols": nsym}

    def modules(self):
        """Top-level directories with file counts and the most descriptive file summary."""
        mods = defaultdict(lambda: {"files": 0, "lines": 0, "summaries": []})
        for f in self.files():
            top = f["path"].split("/")[0] if "/" in f["path"] else "(root)"
            m = mods[top]
            m["files"] += 1
            m["lines"] += f["lines"]
            if f["summary"] and len(m["summaries"]) < 2:
                m["summaries"].append(f["summary"].splitlines()[0][:100])
        return dict(mods)

    def overview(self):
        self.update()
        st = self.stats()
        if not st["files"]:
            return "The workspace has no indexed source files yet."
        edges, _ = self._edges()
        lines = [f"{st['files']} files, {st['symbols']} definitions. Languages: " +
                 ", ".join(f"{k} ({st['lines_of_code'].get(k, 0)} lines)" for k in sorted(st["languages"], key=lambda x: -st["languages"][x])[:6])]
        fw = self.frameworks()
        lines.append("Frameworks/libraries: " + (", ".join(fw) if fw else "none detected"))
        deps = self.dependency_files()
        lines.append("Dependency files: " + (", ".join(f"{k} ({len(v.get('deps', []))})" for k, v in deps.items()) or "none"))
        eps = self.entry_points()
        lines.append("Entry points: " + ("; ".join(eps[:6]) if eps else "none found"))
        tl = self.test_locations()
        lines.append(f"Tests: {len(tl['files'])} files in " + (", ".join(tl["dirs"][:4]) if tl["dirs"] else "no test directory"))
        lines.append("Modules:")
        for name, m in sorted(self.modules().items()):
            lines.append(f"  {name}: {m['files']} files, {m['lines']} lines" + (f" - {m['summaries'][0]}" if m["summaries"] else ""))
        hubs = self.hubs()
        if hubs:
            lines.append("Most-depended-on files: " + ", ".join(f"{p} ({n})" for p, n in hubs))
        cyc = self.cycles()
        lines.append("Import cycles: " + (f"{len(cyc)} found: " + " | ".join(" <-> ".join(c[:4]) for c in cyc[:3]) if cyc else "none"))
        orph = self.orphans()
        if orph:
            lines.append(f"Possibly obsolete (never imported): {', '.join(orph[:6])}" + (" ..." if len(orph) > 6 else ""))
        g = self.git_history(n=3)
        if g["repo"] and g["commits"]:
            lines.append(f"Git: {g['authors']} author(s); latest: " + "; ".join(f"{c['hash']} {c['subject'][:50]}" for c in g["commits"]))
        elif g["repo"]:
            lines.append("Git: repository with no commits yet")
        cfg = self.config_report()
        if cfg["findings"]:
            lines.append("Config findings: " + "; ".join(cfg["findings"][:4]))
        return "\n".join(lines)

    def write_context_file(self):
        """Persist the architectural summary so it survives across sessions and can be read by humans."""
        path = self.policy.workspace / ".rahl" / "project_overview.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Project overview (generated)\n\n```\n" + self.overview() + "\n```\n", encoding="utf-8")
        return str(path)
