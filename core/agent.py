"""Top-level Agent: wires every subsystem together and runs goals."""
from pathlib import Path

from brain.model_router import ModelRouter
from coding.code_analyzer import CodeAnalyzer
from coding.code_editor import CodeEditor
from coding.code_generator import CodeGenerator
from coding.code_search import CodeSearch
from coding.project_index import ProjectIndex
from coding.project_mapper import ProjectMapper
from config import settings
from config.permissions import Permission
import uuid

from agents.bus import MessageBus
from agents.coordinator import Coordinator
from agents.memory_agent import MemoryAgent
from agents.specialist import AgentContext
from core.checkpoint import CheckpointStore
from core.orchestrator import Orchestrator
from core.planner import Planner
from core.task_manager import TaskManager
from debugging.error_analyzer import ErrorAnalyzer
from debugging.fix_engine import FixEngine
from execution.execution_monitor import ExecutionMonitor
from execution.process_manager import ProcessManager
from execution.sandbox import Sandbox
from execution.terminal import Terminal
from memory.memory_manager import MemoryManager
from plugins.plugin_manager import PluginManager
from research.documentation_reader import DocumentationReader
from research.web_researcher import WebResearcher
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from security.policy_engine import PolicyEngine
from security.scanner import SecurityScanner
from storage.database import Database
from storage.session_store import SessionStore
from testing.accessibility import AccessibilityScanner
from testing.test_generator import TestGenerator
from testing.test_lab import TestLab
from testing.test_runner import TestRunner
from testing.validation_engine import ValidationEngine
from tools.browser_tool import BrowserTool
from tools.filesystem import FileSystemTool
from tools.git_tool import GitTool
from tools.deploy_tool import DeployTool
from tools.terminal_tool import TerminalTool
from tools.tool_registry import ToolRegistry

R, W, X, N, G, I, D = (Permission.READ_FILES, Permission.WRITE_FILES, Permission.RUN_COMMANDS,
                       Permission.NETWORK, Permission.GIT, Permission.INSTALL, Permission.DEPLOY)


class Agent:
    def __init__(self, provider=None, workspace=None, preset=None, plan=True, on_event=None,
                 db=None, project="default", max_steps=None, load_plugins=True, approver=None,
                 max_seconds=None):
        self.workspace = Path(workspace or settings.WORKSPACE_DIR)
        self.plan_enabled = plan
        self.on_event = on_event
        self.db = db or Database()
        self.policy = PolicyEngine(self.workspace)
        self.permissions = PermissionManager(preset=preset or settings.PERMISSION_PRESET)
        self.audit = AuditLogger(self.db, settings.AUDIT_LOG_PATH)
        self.sessions = SessionStore(self.db)
        self.router = ModelRouter(provider=provider)
        self.monitor = ExecutionMonitor()
        self.terminal = Terminal(self.policy, self.monitor, db=self.db)
        self.processes = ProcessManager(self.policy, db=self.db)
        self.checkpoints = CheckpointStore(self.db)
        self.approver = approver
        self.memory = MemoryManager(self.db, project)
        self.tasks = TaskManager(self.db)
        self.planner = Planner(self.router)
        self.researcher = WebResearcher()
        self.index = ProjectIndex(self.db, self.policy)
        self.lab = TestLab(self.db, self.terminal, self.policy)
        self.scanner = SecurityScanner(self.policy, self.index)
        self.a11y = AccessibilityScanner(self.policy)
        self.registry = ToolRegistry()
        self._register_tools()
        self.plugins = PluginManager()
        if load_plugins:
            self.plugins.load_all(self.registry, self)
        self.orchestrator = Orchestrator(
            self.router, self.registry, self.permissions, self.policy, self.audit, self.tasks,
            sessions=self.sessions, max_steps=max_steps or settings.MAX_STEPS, on_event=self._emit,
            checkpoints=self.checkpoints, approver=self.approver, max_seconds=max_seconds,
            cancel_hooks=[self.terminal.cancel_all, self.processes.stop_all])
        self.last_result = None

    # ---- events -------------------------------------------------------
    def _emit(self, kind, data):
        if self.on_event:
            self.on_event(kind, data)

    def set_event_handler(self, handler):
        self.on_event = handler

    # ---- tool wiring --------------------------------------------------
    def _register_tools(self):
        reg, pol = self.registry, self.policy
        fs, editor = FileSystemTool(pol), CodeEditor(pol)
        search, analyzer, mapper = CodeSearch(pol), CodeAnalyzer(pol), ProjectMapper(pol)
        term, git = TerminalTool(self.terminal), GitTool(pol)
        browser, sandbox = BrowserTool(self.researcher), Sandbox(pol)
        runner = TestRunner(self.terminal, pol)
        testgen = TestGenerator(pol, self.router)
        validator = ValidationEngine(pol, self.terminal, runner)
        generator = CodeGenerator(self.router, pol)
        fixer = FixEngine(self.router, editor, pol)
        errors, docs = ErrorAnalyzer(), DocumentationReader(pol, self.researcher)
        self.editor, self.runner, self.fixer, self.validator = editor, runner, fixer, validator

        reg.register("read_file", fs.read_file, "Read a text file. Optional line range.",
                     {"path": "file path", "start": "first line (1-based)", "end": "last line"}, ["path"], R)
        reg.register("write_file", fs.write_file, "Create or overwrite a file with the given content.",
                     {"path": "file path", "content": "full file content"}, ["path", "content"], W)
        reg.register("append_file", fs.append_file, "Append text to a file.",
                     {"path": "file path", "content": "text to append"}, ["path", "content"], W)
        reg.register("list_dir", fs.list_dir, "List a directory.",
                     {"path": "directory (default .)", "recursive": "true/false"}, [], R)
        reg.register("make_dir", fs.make_dir, "Create a directory.", {"path": "directory path"}, ["path"], W)
        reg.register("delete_file", fs.delete_file, "Delete a file or empty directory.",
                     {"path": "path", "recursive": "true to delete a non-empty directory"}, ["path"], W)
        reg.register("edit_file", editor.replace,
                     "Replace exact text in a file (must match once unless replace_all). Python edits that break syntax are rejected.",
                     {"path": "file path", "old": "exact text to replace", "new": "replacement text",
                      "replace_all": "true to replace every occurrence"}, ["path", "old", "new"], W)
        reg.register("insert_lines", editor.insert, "Insert text before a 1-based line number.",
                     {"path": "file path", "line": "line number", "text": "text to insert"},
                     ["path", "line", "text"], W)
        reg.register("delete_lines", editor.delete_lines, "Delete an inclusive range of lines.",
                     {"path": "file path", "start": "first line", "end": "last line"}, ["path", "start", "end"], W)
        reg.register("undo_edit", editor.undo, "Restore a file from its latest backup.",
                     {"path": "file path"}, ["path"], W)
        reg.register("search_code", search.grep, "Search file contents for text or a regex.",
                     {"pattern": "text or regex", "path": "dir or file", "regex": "true if pattern is a regex",
                      "glob": "filename filter e.g. *.py"}, ["pattern"], R)
        reg.register("find_symbol", search.find_symbol, "Find where a function/class/variable is defined.",
                     {"name": "symbol name", "path": "dir to search"}, ["name"], R)
        reg.register("analyze_file", analyzer.report, "Static analysis: functions, classes, complexity, syntax.",
                     {"path": "file path"}, ["path"], R)
        reg.register("project_map", mapper.summary, "Overview of the project: files, languages, tree.",
                     {"path": "directory (default .)"}, [], R)
        reg.register("run_command", term.run_command, "Run a shell command in the workspace.",
                     {"command": "shell command", "timeout": "seconds"}, ["command"], X)
        reg.register("run_python_sandboxed", lambda code, timeout=10: sandbox.run_python(code, float(timeout)).to_text(),
                     "Run a Python snippet in an isolated, resource-limited sandbox.",
                     {"code": "python source", "timeout": "seconds"}, ["code"], X)
        reg.register("run_tests", lambda path=".", category="unit": self.lab.run(path, category).to_text(),
                     "Run the test suite for real (pytest/unittest/go/npm) and record the result as evidence.",
                     {"path": "test file or dir", "category": "unit|integration|regression|api|ui"}, [], X)
        reg.register("test_history", self.lab.history, "History of recorded test runs, or of one test by name.",
                     {"name": "test name filter", "limit": "rows"}, [], R)
        reg.register("propose_tests", lambda path=None: "\n".join(
                         f"- {p['target']}  [{p['status']}]\n    " + "\n    ".join(p["scenarios"])
                         for p in self.lab.propose(self.index, path)) or "No definitions to propose tests for.",
                     "Candidate test scenarios from the code. These are proposals, never results.",
                     {"path": "limit to a path prefix"}, [], R)
        reg.register("project_overview", lambda: self.index.overview(),
                     "Architecture summary: languages, frameworks, entry points, modules, hubs, cycles, tests, git.", {}, [], R)
        reg.register("index_search", lambda query, k=8: "\n".join(
                         f"{h['path']}:{h['line']}  {h['kind']} {h['name']}  {h['signature'][:90]}  [{h['why']}]"
                         for h in self.index.search(query, int(k))) or "No matches.",
                     "Ranked search over definitions and files (better than grep for concepts).",
                     {"query": "what you are looking for", "k": "max results"}, ["query"], R)
        reg.register("retrieve_context", lambda query, budget=5000: self.index.retrieve_context(query, int(budget)) or "No matches.",
                     "Compact code excerpts relevant to a query, without reading whole files.",
                     {"query": "topic", "budget": "max characters"}, ["query"], R)
        reg.register("import_graph", lambda path: (lambda d, r, i: f"{path} imports: {', '.join(d) or '-'}\n"
                         f"imported by: {', '.join(r) or '-'}\nwould be affected by a change: {', '.join(i) or '-'}")(
                         self.index.dependencies(path), self.index.dependents(path), self.index.impact(path)),
                     "What a file depends on, what depends on it, and the blast radius of changing it.",
                     {"path": "file path"}, ["path"], R)
        reg.register("find_duplicates", lambda: "\n".join(f"[{d['kind']}, {d['size']} lines] " + " == ".join(d["locations"])
                                                             for d in self.index.find_duplicates()) or "No duplicates found.",
                     "Duplicated functions (structural) and repeated code blocks.", {}, [], R)
        reg.register("dead_code", lambda: "\n".join(f"{d['path']}:{d['line']} {d['kind']} {d['name']}"
                                                       for d in self.index.dead_code()) or "No unused definitions found (name-based).",
                     "Definitions never referenced elsewhere (name-based; dynamic use is not detected).", {}, [], R)
        reg.register("git_history", lambda path=None, n=10: (lambda g: "not a git repository" if not g["repo"] else
                         "\n".join(f"{c['hash']} {c['when']} {c['author']}: {c['subject']}" for c in g["commits"])
                         + "\nhotspots: " + ", ".join(f"{p} ({n})" for p, n in g["hotspots"][:5]))(self.index.git_history(path, n)),
                     "Recent commits and most-changed files.", {"path": "limit to a path", "n": "commits"}, [], R)
        reg.register("security_scan", lambda path=".": self.scanner.report(path),
                     "Static security scan (secrets, injection, unsafe calls, TLS, config).", {"path": "dir or file"}, [], R)
        reg.register("accessibility_scan", lambda path=".": self.a11y.scan(path),
                     "Static accessibility checks on HTML files.", {"path": "dir or file"}, [], R)
        reg.register("measure_command", self.measure_command,
                     "Time a command several times: wall time (min/median/max) and CPU.",
                     {"command": "shell command", "runs": "repetitions (default 5)"}, ["command"], X)
        reg.register("generate_tests", testgen.generate, "Create a test file for a Python module.",
                     {"path": "module path", "use_model": "true to have the model write them"}, ["path"], W)
        reg.register("validate_project", lambda expected_files="", run_tests=False: validator.validate(
                         [f.strip() for f in str(expected_files).split(",") if f.strip()],
                         str(run_tests).lower() in ("true", "1")).to_text(),
                     "Check syntax, that files exist, and optionally run tests.",
                     {"expected_files": "comma-separated paths", "run_tests": "true/false"}, [], R)
        reg.register("diagnose_error", lambda output: errors.analyze(output).to_text(),
                     "Analyse an error/traceback and suggest causes and fixes.",
                     {"output": "error text"}, ["output"], R)
        reg.register("auto_fix", lambda path, error: (lambda r: r.message + ("\n" + r.diff if r.diff else ""))(
                         fixer.auto_fix(path, error)),
                     "Ask the model to repair a file given its error output.",
                     {"path": "file path", "error": "error output"}, ["path", "error"], W)
        reg.register("generate_code", generator.generate, "Have the model write a new file from a spec.",
                     {"spec": "what the code must do", "path": "target file"}, ["spec", "path"], W)
        deployer = DeployTool(pol, self.terminal)
        self.deployer = deployer
        reg.register("install_dependencies", deployer.install_dependencies,
                     "Install project dependencies from requirements.txt/package.json/go.mod/Cargo.toml (needs network).",
                     {"path": "project directory (default .)"}, [], I, requires_approval=True)
        reg.register("deploy", deployer.deploy,
                     "Run the configured deployment command and its verification step. Always needs approval.",
                     {}, [], D, always_ask=True)
        reg.register("git_status", git.status, "git status.", {}, [], G)
        reg.register("git_diff", git.diff, "git diff.", {"path": "optional file", "staged": "true/false"}, [], G)
        reg.register("git_log", git.log, "Recent commits.", {"n": "count"}, [], G)
        reg.register("git_commit", git.commit, "Stage everything and commit.",
                     {"message": "commit message"}, ["message"], G)
        reg.register("git_init", git.init, "Initialise a git repository.", {}, [], G)
        reg.register("fetch_url", browser.fetch_url, "Download a web page as text.",
                     {"url": "http(s) URL", "max_chars": "limit"}, ["url"], N)
        reg.register("web_search", browser.web_search, "Search the web.",
                     {"query": "search terms", "n": "number of results"}, ["query"], N)
        reg.register("python_doc", docs.python_doc, "Look up Python documentation for a module/function.",
                     {"name": "e.g. os.path.join"}, ["name"], None)
        reg.register("remember", self.memory.remember, "Store a fact for future runs.",
                     {"key": "short name", "value": "the fact"}, ["key", "value"], None)
        reg.register("recall", self.memory.recall_text, "Search stored memory.",
                     {"query": "what to look for"}, ["query"], None)

    def measure_command(self, command, runs=5):
        runs = max(1, min(int(runs), 20))
        res = [self.terminal.run(command, timeout=60) for _ in range(runs)]
        walls = sorted(r.duration for r in res)
        failed = sum(1 for r in res if not r.ok)
        return (f"{runs} runs of `{command}`: wall min {walls[0]:.3f}s / median {walls[len(walls) // 2]:.3f}s / max {walls[-1]:.3f}s; "
                f"avg cpu {sum(r.cpu for r in res) / runs:.3f}s; failed runs: {failed}/{runs}"
                + ("" if not failed else f"\nfirst failure: {next(r for r in res if not r.ok).to_text()[:300]}"))

    # ---- multi-agent -----------------------------------------------------
    def agent_context(self, bus):
        return AgentContext(router=self.router, registry=self.registry, permissions=self.permissions,
                            policy=self.policy, audit=self.audit, db=self.db, sessions=self.sessions,
                            checkpoints=self.checkpoints, bus=bus, on_event=self._emit, approver=self.approver,
                            index=self.index)

    def make_coordinator(self, workflow_id=None, **kw):
        """A coordinator wired to this agent's tools, permissions, memory and audit log."""
        wid = workflow_id or uuid.uuid4().hex[:12]
        self.bus = MessageBus(self.db, wid)
        self.memory_agent = MemoryAgent(self.memory, self.policy)
        self.memory_agent.attach(self.bus)
        tm = TaskManager(self.db)
        tm.reset(wid)
        self.coordinator = Coordinator(self.agent_context(self.bus), tm, self.memory_agent, wid,
                                       on_event=self._emit, cancel_hooks=[self.terminal.cancel_all,
                                                                          self.processes.stop_all], **kw)
        return self.coordinator

    # ---- running ------------------------------------------------------
    def make_plan(self, goal):
        steps = self.planner.plan(goal)
        self._emit("plan", {"steps": steps})
        return steps

    def run(self, goal, plan=None):
        use_plan = self.plan_enabled if plan is None else plan
        steps = self.make_plan(goal) if use_plan else []
        if len(steps) <= 1:
            steps = []
        self.terminal.reset_cancel()
        sid = self.sessions.create(goal)
        self.terminal.session_id = sid
        result = self.orchestrator.run(goal, plan_steps=steps, session_id=sid,
                                       memory_context=self.memory.context_for(goal))
        self.memory.record_run(goal, result.final, result.success)
        self.last_result = result
        return result

    def build(self, goal, deploy=False, workflow_id=None):
        """Multi-agent workflow: plan, build, test, repair, review, secure, report (and deploy when approved)."""
        from core.workflow import DevelopmentWorkflow
        self.workflow = DevelopmentWorkflow(self, workflow_id=workflow_id, deploy=deploy)
        return self.workflow.run(goal)

    def resume_workflow(self, workflow_id):
        from core.workflow import DevelopmentWorkflow
        self.workflow = DevelopmentWorkflow(self, workflow_id=workflow_id)
        return self.workflow.resume()

    def resume(self, session_id=None):
        """Continue a paused / cancelled / failed run from its latest checkpoint."""
        if session_id is None:
            rows = self.sessions.list_sessions(1)
            if not rows:
                raise LookupError("no sessions to resume")
            session_id = rows[0]["id"]
        self.terminal.reset_cancel()
        self.terminal.session_id = session_id
        result = self.orchestrator.resume(session_id)
        self.last_result = result
        return result

    def pause(self):
        self.orchestrator.request_pause()

    def cancel(self):
        self.orchestrator.cancel()

    def stop(self):
        self.cancel()
