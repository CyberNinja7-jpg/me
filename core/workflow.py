"""Development workflow: analyse -> plan -> build -> verify -> repair -> review-fix -> finalize (-> deploy).

Runs specialist agents through the Coordinator (parallel where safe). The final verdict is computed from
recorded evidence (real test runs, scans, task states), never from what an agent says about itself.
Every phase is idempotent and checkpointed, so a stopped or crashed workflow can be resumed.
"""
import re
import time
import uuid
from dataclasses import dataclass, field

from agents.roles import ROLES
from config import settings
from config.permissions import Permission
from core.task_manager import TaskState

PHASES = ["analyze", "plan", "build", "verify", "repair", "review_fix", "finalize"]
FRONTEND = (".html", ".htm", ".css", ".scss", ".js", ".jsx", ".tsx", ".vue", ".svelte")
UI_WORDS = re.compile(r"\b(ui|ux|interface|web ?page|website|frontend|front-end|html|css|dashboard|landing|react|vue|form)\b", re.I)


def _is_test_file(path):
    p = str(path).replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    return p.startswith(("tests/", "test/")) or name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js"))


@dataclass
class WorkflowResult:
    success: bool
    verdict: str                 # COMPLETE | COMPLETE WITH WARNINGS | INCOMPLETE
    workflow_id: str
    report: str
    report_path: str = ""
    blocking: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)


class DevelopmentWorkflow:
    def __init__(self, agent, workflow_id=None, deploy=False, max_repair=None, max_review_cycles=1, max_parallel=3):
        self.agent = agent
        self.wid = workflow_id or uuid.uuid4().hex[:12]
        self.deploy = deploy
        self.max_repair = settings.REPAIR_CYCLES if max_repair is None else max_repair
        self.max_review_cycles = max_review_cycles
        self.max_parallel = max_parallel
        self.state = {"goal": "", "phase": 0, "tasks": {}, "repair_done": 0, "review_done": 0, "baseline_runs": 0,
                      "skipped": [], "started": time.time(), "deploy": deploy, "edit_epoch": 0,
                      "security_epoch": -1, "review_epoch": -1, "notes": []}
        self.co = None

    # ------------------------------------------------------------------ plumbing
    def _emit(self, kind, **data):
        self.agent._emit(kind, dict(data, agent="workflow"))

    def _setup(self):
        a = self.agent
        self.co = a.make_coordinator(self.wid, max_parallel=self.max_parallel)
        a.lab.session_id = self.wid
        a.terminal.session_id = self.wid
        a.terminal.reset_cancel()
        return self.co

    def _save(self):
        self.agent.checkpoints.save(self.wid + ":wf", f"phase {self.state['phase']}", self.state)

    def _eval_changes(self, result):
        if not result.files_changed:
            return False, "the task made no file changes; an implementation or fix that changes nothing is not accepted"
        return True, ""

    def _evaluator_for(self, role):
        return {"architect": self._eval_architect, "tester": self._eval_tester,
                "coder": self._eval_changes, "debugger": self._eval_changes}.get(role)

    def _eval_architect(self, result):
        return (bool(result.data.get("plan")), "the architect report must contain a 'PLAN:' list")

    def _eval_tester(self, result):
        if len(self.agent.lab.runs(self.wid, 1000)) <= self.state["baseline_runs"]:
            return False, "no test run was recorded for this task; a claim that tests passed is not accepted without a run"
        return True, ""

    def _ensure(self, key, title, role, brief="", depends=(), soft=(), critical=True):
        """Create a task once (idempotent across resume). Dependencies are given by key."""
        if key in self.state["tasks"]:
            return self.co.tasks.get(self.state["tasks"][key])
        ev = self._evaluator_for(role)
        t = self.co.add_task(title, role, brief, depends_on=[self.co.tasks.get(self.state["tasks"][d]) for d in depends if d in self.state["tasks"]],
                             soft_depends=[self.state["tasks"][s] for s in soft if s in self.state["tasks"]], critical=critical, evaluate=ev)
        self.state["tasks"][key] = t.id
        return t

    def _task(self, key):
        tid = self.state["tasks"].get(key)
        return self.co.tasks.get(tid) if tid else None

    def _result(self, key):
        t = self._task(key)
        return self.co.results.get(t.id) if t else None

    def _done(self, key):
        t = self._task(key)
        return t is not None and t.state == TaskState.COMPLETED

    def _run(self):
        summary = self.co.run_all()
        self._track_edits()
        self._save()
        return summary

    def _track_edits(self):
        """Count edits to non-test code so reviews/scans that predate them can be repeated."""
        seen = set(self.state.get("counted", []))
        for tid, res in self.co.results.items():
            if tid in seen:
                continue
            seen.add(tid)
            if any(not _is_test_file(f) for f in res.files_changed):
                self.state["edit_epoch"] += 1
        self.state["counted"] = sorted(seen)

    def _changed_files(self):
        files = []
        for res in self.co.results.values():
            for f in res.files_changed:
                if f not in files:
                    files.append(f)
        return files

    # ------------------------------------------------------------------ phases
    def phase_analyze(self):
        a = self.agent
        a.index.update()
        self.state["overview"] = a.index.overview()
        a.index.write_context_file()
        self._ensure("memory", "Load project context", "memory", critical=False)
        self._run()

    def phase_plan(self):
        goal = self.state["goal"]
        arch = self._ensure("architect", "Design the solution", "architect",
                            f"GOAL: {goal}\n\nExisting project overview:\n{self.state.get('overview', '')[:1500]}\n\n"
                            "If the goal is ambiguous or incomplete, state your assumptions explicitly and use sensible defaults.",
                            depends=["memory"])
        if self.agent.permissions.has(Permission.NETWORK):
            self._ensure("research", "Research the technologies", "research",
                         f"Investigate what is needed for: {goal}. Keep it short and cite sources.", soft=["architect"],
                         depends=["architect"], critical=False)
        elif "research" not in self.state["skipped"]:
            self.state["skipped"].append("research")
            self.state["notes"].append("Research stage skipped: network permission is not granted.")
        self._run()
        res = self._result("architect")
        if res and res.data.get("plan"):
            tech = re.search(r"TECH:\s*(.+)", res.summary)
            self.agent.memory_agent.record_architecture(res.data["plan"], tech.group(1) if tech else "")

    def phase_build(self):
        res = self._result("architect")
        plan = res.data.get("plan", []) if res else []
        brief = (f"GOAL: {self.state['goal']}\n\nIMPLEMENT THIS PLAN:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(plan, 1))
                 if plan else f"GOAL: {self.state['goal']}")
        self._ensure("coder", "Implement the solution", "coder", brief, depends=["architect"], soft=["research"])
        self._run()

    def phase_verify(self):
        if not self._done("coder"):
            return
        self.state["baseline_runs"] = len(self.agent.lab.runs(self.wid, 1000))
        changed = self._changed_files()
        goal = self.state["goal"]
        self._ensure("reviewer", "Review the implementation", "reviewer",
                     f"Review the new code against this goal: {goal}\nChanged files: {', '.join(changed) or 'unknown'}", depends=["coder"])
        self._ensure("tester", "Write and run tests", "tester",
                     f"Write tests for: {goal}\nChanged files: {', '.join(changed) or 'unknown'}\n"
                     "Run them with run_tests and report the real result.", depends=["coder"])
        self._ensure("security", "Security audit", "security", f"Audit the implementation of: {goal}", depends=["coder"])
        if UI_WORDS.search(goal) or any(f.endswith(FRONTEND) for f in changed):
            self._ensure("ui_ux", "UI/UX and accessibility review", "ui_ux",
                         "Review and improve the interface code; run accessibility_scan on HTML files.", depends=["coder"], critical=False)
        if self.agent.index.entry_points():
            self._ensure("performance", "Measure performance", "performance",
                         "Time the main entry point with measure_command and report numbers.", depends=["tester"], critical=False)
        self._run()
        if self._done("security"):
            self.state["security_epoch"] = self.state["edit_epoch"]
        if self._done("reviewer"):
            self.state["review_epoch"] = self.state["edit_epoch"]

    def _tests_ok(self):
        return self.agent.lab.verified(self.wid)

    def phase_repair(self):
        """Debug until the recorded test run passes (or the cycle budget is spent). Re-tests are real runs by the lab."""
        lab = self.agent.lab
        while self.state["repair_done"] < self.max_repair:
            ok, note = self._tests_ok()
            row = lab.last_run(self.wid)
            if ok or row is None or row["status"] == "not_run":
                break
            n = self.state["repair_done"] + 1
            evidence = lab.runs(self.wid, 1)[0]
            failing = [r for r in lab.results_of(evidence["id"]) if r["status"] in ("failed", "error")]
            brief = (f"The latest recorded test run FAILED (cycle {n}/{self.max_repair}).\n"
                     + "\n".join(f"- {r['name']}: {r['evidence'][:300]}" for r in failing[:10])
                     + f"\n\nOutput tail:\n{evidence['note'][-1800:]}\n\nFind the root cause in the CODE, fix it, and verify.")
            key = f"debug{n}"
            self._ensure(key, f"Fix failing tests (cycle {n})", "debugger", brief)
            self._run()
            self.state["repair_done"] = n
            run = lab.run(".")                         # the retest is a real execution, not an agent's claim
            self._emit("retest", cycle=n, status=run.status, summary=run.summary())
            self._save()

    def phase_review_fix(self):
        res = self._result("reviewer")
        while (res and res.data.get("verdict") == "CHANGES_REQUESTED" and self.state["review_done"] < self.max_review_cycles
               and self._done("coder")):
            n = self.state["review_done"] + 1
            issues = "\n".join("- " + i for i in res.data.get("issues", [])[:15])
            self._ensure(f"fix_review{n}", f"Address review findings (round {n})", "coder",
                         f"A reviewer requested changes:\n{issues}\nFix each real problem; do not refactor unrelated code.")
            self._run()
            self.state["review_done"] = n
            if self.agent.lab.last_run(self.wid):
                self.agent.lab.run(".")
            self._ensure(f"rereview{n}", f"Re-review after fixes (round {n})", "reviewer",
                         f"Re-review. Previously requested changes:\n{issues}\nVerify each was addressed.", depends=[f"fix_review{n}"])
            self._run()
            res = self._result(f"rereview{n}")
            if res:
                self.state["review_epoch"] = self.state["edit_epoch"]
            self._save()

    def phase_finalize(self):
        a = self.agent
        # code changed after the security audit or review? repeat them once
        if self._done("security") and self.state["edit_epoch"] > self.state["security_epoch"] and "security_recheck" not in self.state["tasks"]:
            self._ensure("security_recheck", "Security re-check after changes", "security",
                         "Code changed after the first audit. Re-audit the changed files.", depends=["coder"])
            self._run()
            self.state["security_epoch"] = self.state["edit_epoch"]
        if self._done("reviewer") and self.state["edit_epoch"] > self.state["review_epoch"] and "review_recheck" not in self.state["tasks"]:
            self._ensure("review_recheck", "Re-review after changes", "reviewer",
                         "Code changed after the first review (for example by a bug fix). Review the current code again.", depends=["coder"])
            self._run()
            if self._done("review_recheck"):
                self.state["review_epoch"] = self.state["edit_epoch"]
        # final proof: if code changed since the last recorded test run, run again
        last = a.lab.last_run(self.wid)
        if last is None or self.state["edit_epoch"] > self.state.get("tested_epoch", -1):
            if last is not None or self._done("coder"):
                a.lab.run(".")
        self.state["tested_epoch"] = self.state["edit_epoch"]
        self.state["syntax"] = a.validator.check_syntax(".")
        self._save()

    # ------------------------------------------------------------------ verdict + report
    def _latest_review(self):
        for key in ("review_recheck", "rereview%d" % self.state["review_done"], "reviewer"):
            if key in self.state["tasks"] and self._done(key):
                return self._result(key)
        return self._result("reviewer")

    def _risk(self):
        for key in ("security_recheck", "security"):
            r = self._result(key)
            if r and self._done(key):
                return r.data.get("risk", "UNKNOWN"), r.data.get("findings", [])
        return "NOT RUN", []

    def evaluate(self):
        blocking, warnings = [], []
        for key in ("architect", "coder", "tester"):
            t = self._task(key)
            if t is None or t.state != TaskState.COMPLETED:
                blocking.append(f"critical stage '{key}' did not complete ({t.state.value if t else 'never started'})")
        ok, note = self._tests_ok()
        if not ok:
            blocking.append(f"tests are not verified: {note}")
        syn = self.state.get("syntax")
        if syn is not None and not syn.ok:
            blocking.append(f"syntax errors: {syn.detail}")
        risk, _ = self._risk()
        if risk in ("HIGH", "CRITICAL"):
            blocking.append(f"security audit reports {risk} risk")
        elif risk in ("MEDIUM", "UNKNOWN", "NOT RUN"):
            warnings.append(f"security risk is {risk}")
        rv = self._latest_review()
        if rv is None or not (self._done("reviewer")):
            warnings.append("code review did not complete")
        elif rv.data.get("verdict") == "CHANGES_REQUESTED":
            warnings.append("reviewer still requests changes after the allowed fix rounds")
        if self.state["edit_epoch"] > self.state["review_epoch"] and self._done("reviewer"):
            warnings.append("code changed after the last review")
        core = {self.state["tasks"].get(k) for k in ("architect", "coder", "tester")}
        for t in self.co.tasks.all():                      # nothing that failed may disappear from the report
            if t.state in (TaskState.FAILED, TaskState.CANCELLED) and t.id not in core:
                stale = " (results from before the latest edits are stale)" if t.title.endswith("changes") or "re-" in t.title.lower() else ""
                warnings.append(f"stage did not complete: {t.title} [{t.state.value}]{stale}")
        verdict = "INCOMPLETE" if blocking else ("COMPLETE WITH WARNINGS" if warnings else "COMPLETE")
        return verdict, blocking, warnings

    def phase_deploy(self, verdict):
        """Deployment never runs without the 'deploy' permission AND explicit approval (auto-approve is ignored)."""
        a = self.agent
        out = {"attempted": False, "note": ""}
        if not self.deploy:
            return out
        if verdict == "INCOMPLETE":
            out["note"] = "not deploying: the work is incomplete"
        elif not settings.DEPLOY_COMMAND:
            out["note"] = "no deployment configured (set RAHL_DEPLOY_COMMAND)"
        elif not a.permissions.has(Permission.DEPLOY):
            out["note"] = "the 'deploy' permission is not granted"
        else:
            info = {"tool": "deploy", "args": {}, "agent": "workflow",
                    "reason": f"deploy using the configured command: {settings.DEPLOY_COMMAND}"}
            ok = bool(a.approver(info)) if a.approver else False
            a.audit.log("approval", f"{'granted' if ok else 'denied'}:deploy", info["reason"], ok, self.wid)
            if not ok:
                out["note"] = "deployment was not approved"
            else:
                out.update(attempted=True, output=a.deployer.deploy())
                out["verified"] = "VERIFIED" in out["output"]
                out["note"] = "deployed and verified" if out["verified"] else (
                    "deployed, but success is NOT verified" if "DEPLOYED" in out["output"] else "deployment failed")
        a.audit.log("workflow", "deploy_stage", out["note"], out["attempted"], self.wid)
        return out

    def build_report(self, verdict, blocking, warnings, deploy):
        a, co, lab = self.agent, self.co, self.agent.lab
        L = [f"# RAHL report: {self.state['goal']}", "", f"**Verdict: {verdict}**  (workflow `{self.wid}`, "
             f"{time.time() - self.state['started']:.0f}s, {co.runs_used} agent runs)", ""]
        if blocking:
            L += ["## Blocking problems"] + [f"- {b}" for b in blocking] + [""]
        if warnings:
            L += ["## Warnings"] + [f"- {w}" for w in warnings] + [""]
        reasons = []
        for t in co.tasks.all():
            if t.state in (TaskState.FAILED,) and t.result and str(t.result) not in reasons:
                reasons.append(str(t.result))
        if reasons:                                   # the real cause (model/API errors, tool failures), not just "failed"
            L += ["## Why stages failed"] + [f"- {r[:600]}" for r in reasons[:6]] + [""]
        L += ["## Stages", "| stage | agent | state | attempts | steps | files |", "|---|---|---|---|---|---|"]
        for t in co.tasks.all():
            r = co.results.get(t.id)
            L.append(f"| {t.title} | {co.meta[t.id].role} | {t.state.value} | {t.attempts} | {r.steps if r else '-'} | "
                     f"{', '.join(r.files_changed) if r and r.files_changed else '-'} |")
        L += ["", "## Test evidence (recorded runs only)"]
        runs = lab.runs(self.wid, 20)
        if not runs:
            L.append("- NO TEST RUN WAS RECORDED. Nothing can be claimed about test results.")
        for row in reversed(runs):
            res = lab.results_of(row["id"])
            c = {s: sum(1 for x in res if x["status"] == s) for s in ("passed", "failed", "error", "skipped")}
            L.append(f"- run `{row['id']}` {row['status'].upper()} via {row['runner']}: {c['passed']} passed, {c['failed']} failed, "
                     f"{c['error']} errors, {c['skipped']} skipped ({row['duration']:.2f}s)")
            for x in res:
                if x["status"] in ("failed", "error"):
                    L.append(f"    - {x['status']} {x['name']}: {x['evidence'][:160]}")
        reg = lab.regressions(self.wid)
        if reg:
            L.append(f"- regressions between the last two runs: {', '.join(reg)}")
        ok, note = self._tests_ok()
        L.append(f"- **verified: {'yes' if ok else 'NO'}** ({note})")
        L += ["", "## Review"]
        rv = self._latest_review()
        L.append(f"- verdict: {rv.data.get('verdict', 'none') if rv else 'not run'}" + "".join(f"\n    - {i}" for i in (rv.data.get("issues", [])[:8] if rv else [])))
        risk, findings = self._risk()
        L += ["", "## Security", f"- risk: {risk}"] + [f"    - {f}" for f in findings[:8]]
        scan = a.scanner.report(".")
        L.append("- built-in scan: " + scan.splitlines()[0])
        perf = self._result("performance")
        L += ["", "## Performance"]
        if perf and "measure_command" in perf.tools_used:
            L.append("- measured: " + perf.summary[:400])
        else:
            L.append("- not measured" + (" (agent produced no measurements)" if perf else " (stage did not run)"))
        claim = self._result("tester")
        if claim and re.search(r"\bpass(ed|es)?\b", claim.summary, re.I) and not ok:
            L += ["", "## Unverified claims", "- the tester reported passing tests, but no recorded run backs this up."]
        if self.state["skipped"] or self.state["notes"]:
            L += ["", "## Notes", *[f"- {s}" for s in self.state["notes"]]]
            L += [f"- skipped stage: {s}" for s in self.state["skipped"]]
        if deploy.get("note"):
            L += ["", "## Deployment", f"- {deploy['note']}"]
        files = self._changed_files()
        L += ["", "## Files changed", *([f"- {f}" for f in files] or ["- none"]), "", "## Agents", "```", co.render_board(), "```"]
        return "\n".join(L)

    def _finish(self):
        verdict, blocking, warnings = self.evaluate()
        deploy = self.phase_deploy(verdict)
        report = self.build_report(verdict, blocking, warnings, deploy)
        path = self.agent.policy.workspace / ".rahl" / "reports" / f"{self.wid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report, encoding="utf-8")
        a = self.agent
        a.memory_agent.record_outcome(self.state["goal"], verdict != "INCOMPLETE", f"{verdict}: " + "; ".join(blocking or warnings)[:300])
        a.memory_agent.snapshot_to_file()
        a.audit.log("workflow", "workflow_end", f"{verdict} ({self.wid})", verdict != "INCOMPLETE", self.wid)
        self.state["phase"] = len(PHASES)
        self._save()
        return WorkflowResult(verdict != "INCOMPLETE", verdict, self.wid, report, str(path), blocking, warnings,
                              {"tasks": self.co.tasks.summary(), "agent_runs": self.co.runs_used, "deploy": deploy})

    # ------------------------------------------------------------------ entry points
    def _drive(self):
        try:
            while self.state["phase"] < len(PHASES):
                name = PHASES[self.state["phase"]]
                self._emit("phase", name=name)
                getattr(self, "phase_" + name)()
                self.state["phase"] += 1
                self._save()
        except Exception as e:                                        # never lose the run to a bug: report what we have
            self.state["notes"].append(f"workflow stopped by an internal error in phase '{PHASES[min(self.state['phase'], len(PHASES) - 1)]}': {type(e).__name__}: {e}")
        return self._finish()

    def run(self, goal):
        self._setup()
        self.state["goal"] = goal
        self.agent.audit.log("workflow", "workflow_start", goal, True, self.wid)
        return self._drive()

    def resume(self):
        """Continue this workflow id from its last checkpoint: finished stages are kept, the rest are retried."""
        a = self.agent
        cp = a.checkpoints.latest(self.wid + ":wf")
        snap = a.checkpoints.latest(self.wid)
        if cp is None or snap is None:
            raise LookupError(f"no checkpoint for workflow {self.wid}")
        self.state = cp["state"]
        self._setup()
        self.co.restore(snap["state"], self._evaluator_for)
        a.audit.log("workflow", "workflow_resume", self.state["goal"], True, self.wid)
        self.state["phase"] = 0          # every phase is idempotent: finished tasks are kept, the rest are retried
        return self._drive()
