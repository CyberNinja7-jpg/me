"""RAHL Studio dashboard: the web UI (interface/ui/) wired to the real database.

Everything shown comes from recorded data (workflows, agent runs, test runs, audit, executions). Without an
attached agent the dashboard is read-only; with one (python3 main.py --dashboard) the Workspace page can start
a multi-agent build in the background. Only the loopback interface is served and POSTs need a custom header."""
import hmac
import html
import json
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from config import settings

UI_DIR = Path(__file__).resolve().parent / "ui"

PAGES = [
    ("dashboard", "Dashboard", "⌂"), ("workspace", "Workspace", "▣"), ("projects", "Projects", "📁"),
    ("explorer", "Code Explorer", "⌘"), ("agents", "Agent Team", "◈"), ("tasks", "Task Manager", "☷"),
    ("testing", "Testing Center", "🧪"), ("deployment", "Deployment Center", "🚀"), ("live", "Live Projects", "🌐"),
    ("logs", "Activity & Logs", "≡"), ("memory", "Memory", "🧠"), ("security", "Security Center", "🔐"),
    ("performance", "Performance", "⚡"), ("integrations", "Integrations", "🔌"), ("settings", "Settings", "⚙"),
]
ICONS = {"orchestrator": "🧠", "architect": "🏗️", "coder": "💻", "debugger": "🐛", "tester": "🧪",
         "security": "🔐", "research": "🔎", "reviewer": "📝", "ui_ux": "🎨", "performance": "⚡", "memory": "🧠"}
LABELS = {"orchestrator": "Orchestrator", "coder": "Coder", "debugger": "Debugger", "tester": "Tester", "security": "Security", "performance": "Performance", "memory": "Memory", "architect": "Architect", "research": "Researcher", "reviewer": "Code Reviewer", "ui_ux": "UI/UX"}
ORDER = ["orchestrator", "architect", "coder", "debugger", "tester", "security", "research", "reviewer",
         "ui_ux", "performance", "memory"]


class Dashboard:
    def __init__(self, db=None, monitor=None, agent=None, workspace=None, token=None):
        self.token = token or None            # when set, every /api/ call must send it in X-RAHL-Token
        self.db = db if db is not None else getattr(agent, "db", None)
        self.monitor = monitor or getattr(agent, "monitor", None)
        self.agent = agent
        self.workspace = Path(workspace) if workspace else (agent.policy.workspace if agent else Path(settings.WORKSPACE_DIR))
        self._job = None
        self._lock = threading.Lock()

    # ---- data ----
    def _q(self, sql, params=()):
        if self.db is None:
            return []
        try:
            return self.db.query(sql, params)
        except Exception:
            return []

    def _agents(self):
        from agents.roles import ROLES
        runs = {r["role"]: r for r in self._q(
            "SELECT role, COUNT(*) AS runs, SUM(CASE WHEN status NOT IN ('done','completed') THEN 1 ELSE 0 END) AS fails "
            "FROM agent_runs GROUP BY role")}
        last = {}
        for r in self._q("SELECT role, status, summary FROM agent_runs ORDER BY started"):
            last[r["role"]] = r
        out = []
        for name in ORDER:
            role = ROLES.get(name)
            r = runs.get(name, {})
            first = role.summary if role else "Plans, assigns, monitors and recovers the agent team."
            out.append({
                "name": name, "label": LABELS.get(name, role.title.replace(" Agent", "") if role else name.title()),
                "icon": ICONS.get(name, "◈"), "description": first,
                "runs": r.get("runs", 0) or 0, "fails": r.get("fails", 0) or 0,
                "last_status": last.get(name, {}).get("status", ""), "last_task": (last.get(name, {}).get("summary") or "")[:80],
                "file": f"agents/team/{name}.py" if role else "core/orchestrator.py",
                "tools": len(role.tools) if role else 0,
                "write_scope": ", ".join(role.write_scope) if role and role.write_scope else "read-only",
            })
        return out

    def _reports(self):
        d = self.workspace / ".rahl" / "reports"
        out = []
        if d.is_dir():
            for f in sorted(d.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
                text = f.read_text(errors="replace")
                title = (text.splitlines() or [""])[0].replace("# RAHL report:", "").strip()
                verdict = ""
                for ln in text.splitlines()[:6]:
                    if ln.startswith("**Verdict:"):
                        verdict = ln.split("**")[1].replace("Verdict:", "").strip()
                out.append({"id": f.stem, "title": title, "verdict": verdict, "mtime": f.stat().st_mtime})
        return out

    def _test_runs(self):
        rows = self._q("SELECT id, runner, status, duration, ts FROM test_runs ORDER BY ts DESC LIMIT 25")
        for r in rows:
            c = {x["status"]: x["n"] for x in self._q(
                "SELECT status, COUNT(*) AS n FROM test_results WHERE run_id=? GROUP BY status", (r["id"],))}
            r.update(passed=c.get("passed", 0), failed=c.get("failed", 0) + c.get("error", 0), skipped=c.get("skipped", 0))
        return rows

    def _integrations(self):
        from execution import boundary
        d = boundary.describe()
        has = lambda x: shutil.which(x) is not None
        return [
            {"name": f"Model provider ({settings.PROVIDER})", "ok": bool(settings.API_KEY) or settings.PROVIDER != "anthropic",
             "state": "configured" if (settings.API_KEY or settings.PROVIDER != "anthropic") else "no API key", "note": settings.MODEL_NAME},
            {"name": "Sandbox", "ok": d["filesystem_isolation"], "state": d["backend"],
             "note": "filesystem isolated" if d["filesystem_isolation"] else "network isolation only" if d["network_isolation"] else "resource limits only"},
            {"name": "git", "ok": has("git"), "state": "found" if has("git") else "missing", "note": "history and diffs"},
            {"name": "pytest", "ok": has("pytest") or has("python3"), "state": "found" if has("pytest") else "unittest fallback", "note": "test runner"},
            {"name": "Deploy command", "ok": bool(settings.DEPLOY_COMMAND), "state": "configured" if settings.DEPLOY_COMMAND else "not set", "note": "RAHL_DEPLOY_COMMAND"},
            {"name": "Browser / Android / desktop automation", "ok": False, "state": "not implemented", "note": "needs Playwright / ADB; not built"},
        ]

    def state(self):
        from execution import boundary
        d = boundary.describe()
        tcounts = {r["status"]: r["n"] for r in self._q("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
        runs = self._q("SELECT COUNT(DISTINCT workflow_id) AS w, COUNT(*) AS n FROM agent_runs")
        tests = self._test_runs()
        ex = self._q("SELECT COUNT(*) AS n, AVG(duration) AS a, MAX(duration) AS m, SUM(timed_out) AS t FROM executions")
        ex = ex[0] if ex else {}
        projects = self._q("SELECT root, COUNT(*) AS files, GROUP_CONCAT(DISTINCT language) AS languages, SUM(lines) AS lines "
                           "FROM index_files GROUP BY root")
        for p in projects:
            p["symbols"] = (self._q("SELECT COUNT(*) AS n FROM index_symbols WHERE root=?", (p["root"],)) or [{"n": 0}])[0]["n"]
        audit = self._q("SELECT ts, actor, action, detail, allowed FROM audit ORDER BY id DESC LIMIT 60")
        return {
            "name": "RAHL", "status": "live", "pages": PAGES, "can_build": self.agent is not None,
            "counts": {"workflows": (runs[0]["w"] if runs else 0) or 0, "agent_runs": (runs[0]["n"] if runs else 0) or 0,
                       "tasks": sum(tcounts.values()), "projects": len(projects),
                       "tests_total": len(tests), "tests_passed": sum(1 for t in tests if t["status"] == "passed")},
            "task_counts": tcounts,
            "agents": self._agents(),
            "tasks": self._q("SELECT title, agent, status, attempts, updated_at FROM tasks ORDER BY updated_at DESC LIMIT 60"),
            "test_runs": tests,
            "projects": projects, "reports": self._reports(),
            "symbols": self._q("SELECT kind, name, path, line FROM index_symbols WHERE kind IN ('class','function','method') "
                               "ORDER BY id DESC LIMIT 120"),
            "audit": audit,
            "deploys": [a for a in audit if "deploy" in (a["action"] or "").lower()],
            "executions": self._q("SELECT ts, command, returncode, duration, backend, network, timed_out FROM executions "
                                  "ORDER BY id DESC LIMIT 25"),
            "exec_stats": {"count": ex.get("n") or 0, "avg": ex.get("a") or 0.0, "max": ex.get("m") or 0.0,
                           "timeouts": ex.get("t") or 0},
            "agent_messages": self._q("SELECT ts, sender, recipient, kind, body FROM agent_messages ORDER BY id DESC LIMIT 30"),
            "memories": self._q("SELECT project, kind, key, value FROM memories ORDER BY id DESC LIMIT 40"),
            "sessions": self._q("SELECT id, goal, status, created_at FROM sessions ORDER BY created_at DESC LIMIT 10"),
            "integrations": self._integrations(),
            "settings": {      # never includes secrets
                "provider": settings.PROVIDER, "model": settings.MODEL_NAME, "permissions": settings.PERMISSION_PRESET,
                "command_mode": settings.COMMAND_MODE, "sandbox_backend": d["backend"], "fs_isolated": d["filesystem_isolation"],
                "command_network": settings.COMMAND_NETWORK, "auto_approve": settings.AUTO_APPROVE,
                "max_agent_runs": settings.MAX_AGENT_RUNS, "repair_cycles": settings.REPAIR_CYCLES,
                "deploy_configured": bool(settings.DEPLOY_COMMAND), "deploy_verify_configured": bool(settings.DEPLOY_VERIFY_COMMAND),
                "workspace": str(self.workspace), "token_protected": bool(self.token),
            },
            "job": self.job(),
        }

    # ---- background build ----
    def job(self):
        with self._lock:
            return dict(self._job) if self._job else None

    def start_build(self, goal):
        if self.agent is None:
            return False, "no agent attached: start the dashboard with python3 main.py --dashboard"
        goal = (goal or "").strip()
        if not goal or len(goal) > 4000:
            return False, "goal must be 1-4000 characters"
        with self._lock:
            if self._job and self._job["state"] == "running":
                return False, "a build is already running"
            self._job = {"goal": goal, "state": "running", "started": time.time(), "verdict": "", "report": "", "error": ""}

        def run():
            try:
                r = self.agent.build(goal)
                upd = {"state": "completed" if r.success else "failed", "verdict": r.verdict, "report": r.report}
            except Exception as e:                       # report it, never hide it
                upd = {"state": "failed", "error": f"{type(e).__name__}: {e}"}
            with self._lock:
                self._job.update(upd)
        threading.Thread(target=run, daemon=True, name="rahl-build").start()
        return True, "started"

    def cancel_build(self):
        if self.agent is None or not self.job() or self.job()["state"] != "running":
            return False
        self.agent.cancel()
        return True

    # ---- rendering ----
    def render_text(self):
        s = self.state()
        fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t or 0))
        out = ["=== RAHL dashboard ===", "", "Recent sessions:"]
        out += [f"  {r['id']}  {r['status']:<8} {fmt(r['created_at'])}  {(r['goal'] or '')[:60]}" for r in s["sessions"]] or ["  (none)"]
        out += ["", "Tasks: " + (", ".join(f"{k}={v}" for k, v in s["task_counts"].items()) or "none"),
                f"Workflows: {s['counts']['workflows']}  agent runs: {s['counts']['agent_runs']}  "
                f"test runs passed: {s['counts']['tests_passed']}/{s['counts']['tests_total']}"]
        if self.monitor and s["exec_stats"]["count"]:
            out.append("Executions: " + self.monitor.report())
        out += ["", "Agents:"] + [f"  {a['label']:<14} runs={a['runs']} failed={a['fails']}" for a in s["agents"]]
        out += ["", "Recent audit entries:"]
        out += [f"  {fmt(r['ts'])}  {'ok ' if r['allowed'] else 'DENIED'} {r['actor']}: {r['action']}" for r in s["audit"][:15]] or ["  (none)"]
        return "\n".join(out)

    def render_html(self):
        page = (UI_DIR / "index.html").read_text(encoding="utf-8")
        js = (UI_DIR / "app.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
        return page.replace("/*__APP_JS__*/", js)

    # ---- server ----
    SECURITY_HEADERS = {
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
    }

    def respond(self, method, path, headers, body=b""):
        """Pure request handler shared by the local server and the serverless entry point.
        Returns (status, content_type, bytes)."""
        js = lambda code, obj: (code, "application/json", json.dumps(obj, default=str).encode("utf-8"))
        if self.token and path.startswith("/api/") and not path.startswith("/api/health"):
            if not hmac.compare_digest(str(headers.get("X-RAHL-Token") or ""), self.token):
                return js(401, {"error": "token required", "auth": True})
        if method == "GET":
            if path.startswith("/api/state"):
                return js(200, self.state())
            if path.startswith("/api/health"):
                return js(200, {"ok": True})
            return 200, "text/html; charset=utf-8", self.render_html().encode("utf-8")
        if method == "POST":
            if headers.get("X-RAHL") != "1":                          # blocks cross-site form posts
                return js(403, {"error": "missing X-RAHL header"})
            if path.startswith("/api/build"):
                try:
                    goal = json.loads(body[:20000] or b"{}").get("goal", "")
                except (ValueError, AttributeError):
                    return js(400, {"error": "bad JSON"})
                ok, msg = self.start_build(goal)
                return js(202 if ok else (501 if self.agent is None else 409),
                          {"ok": ok, "message": msg, "error": None if ok else msg})
            if path.startswith("/api/cancel"):
                return js(200, {"ok": self.cancel_build()})
        return js(404, {"error": "not found"})

    def make_handler(self):
        dash = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self, method):
                n = int(self.headers.get("Content-Length") or 0) if method == "POST" else 0
                code, ctype, data = dash.respond(method, self.path, self.headers, self.rfile.read(min(n, 20000)) if n else b"")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in dash.SECURITY_HEADERS.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

            def log_message(self, *args):
                pass

        return Handler

    def serve(self, port=8765, host="127.0.0.1"):
        server = ThreadingHTTPServer((host, port), self.make_handler())
        print(f"RAHL Studio on http://{host}:{server.server_address[1]}  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
