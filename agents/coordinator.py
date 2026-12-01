"""Coordinator: runs a DAG of agent tasks, in parallel where safe, with evaluation, recovery and reassignment."""
import hashlib
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Callable, Optional

from agents.roles import FALLBACKS, ROLES
from agents.specialist import AgentResult, SpecialistAgent
from config import settings
from core.task_manager import TaskState


@dataclass
class TaskMeta:
    role: str
    brief: str = ""
    critical: bool = True
    soft_depends: list = field(default_factory=list)   # wait for these to settle, but do not need them to succeed
    evaluate: Optional[Callable] = None                # (AgentResult) -> (ok: bool, note: str)
    key: str = ""
    original_role: str = ""
    notes: list = field(default_factory=list)


# Only analysis roles may have their identical, repeated tasks de-duplicated. Test runs and
# measurements are never reused, and any file change clears the cache.
CACHEABLE = {"architect", "research", "security", "reviewer"}


def _norm(t):
    return re.sub(r"\W+", " ", t.lower()).strip()


class Coordinator:
    def __init__(self, ctx, tasks, memory_agent, workflow_id, max_parallel=3, max_agent_runs=None,
                 max_attempts=3, max_requests=4, max_seconds=None, on_event=None, cancel_hooks=None):
        self.ctx = ctx
        self.tasks = tasks
        self.memory_agent = memory_agent
        self.workflow_id = workflow_id
        self.max_parallel = max(1, max_parallel)
        self.max_agent_runs = max_agent_runs or settings.MAX_AGENT_RUNS
        self.max_attempts = max_attempts
        self.max_requests = max_requests
        self.max_seconds = max_seconds or settings.MAX_SECONDS
        self.on_event = on_event
        self.cancel_hooks = list(cancel_hooks or [])
        self.meta = {}
        self.results = {}                    # task_id -> latest AgentResult
        self.runs_used = 0
        self.requests_made = 0
        self.agents = {}                     # role -> status record
        self.timeline = []                   # ordered record of what happened
        self._running = {}                   # future -> (task, specialist)
        self._cancelled = threading.Event()
        self._cache = {}                     # (role, key) -> AgentResult, to avoid duplicate work

    # ---- building -----------------------------------------------------------
    def add_task(self, title, role, brief="", depends_on=(), soft_depends=(), critical=True, evaluate=None):
        if role not in ROLES:
            raise ValueError(f"unknown role '{role}'")
        task = self.tasks.add(title, agent=role, depends_on=[t.id if hasattr(t, "id") else t for t in depends_on])
        key = hashlib.sha1(f"{role}|{_norm(title)}|{_norm(brief)}".encode()).hexdigest()[:12]
        self.meta[task.id] = TaskMeta(role=role, brief=brief, critical=critical, original_role=role, key=key,
                                      soft_depends=[t.id if hasattr(t, "id") else t for t in soft_depends],
                                      evaluate=evaluate)
        return task

    def _emit(self, kind, **data):
        self.timeline.append({"ts": time.time(), "event": kind, **{k: v for k, v in data.items() if k != "result"}})
        if self.on_event:
            try:
                self.on_event(kind, data)
            except Exception:
                pass

    # ---- status ----------------------------------------------------------------
    def _set_agent(self, role, status, task=None, steps=0, error=""):
        rec = self.agents.setdefault(role, {"role": role, "status": "idle", "task": None, "runs": 0, "failures": 0,
                                            "started": None, "ended": None, "error": ""})
        rec.update(status=status, task=task.title if task else rec["task"], error=error)
        if status == "running":
            rec["runs"] += 1
            rec["started"] = time.time()
        elif status in ("done", "failed"):
            rec["ended"] = time.time()
            if status == "failed":
                rec["failures"] += 1

    def status_board(self):
        return [dict(v) for v in self.agents.values()]

    def render_board(self):
        out = []
        for a in self.status_board():
            out.append(f"{a['role']:<12} {a['status']:<8} runs={a['runs']} fails={a['failures']}"
                       + (f"  last task: {a['task']}" if a["task"] else ""))
        return "\n".join(out) or "(no agents have run)"

    # ---- scheduling ---------------------------------------------------------------
    def _settled(self, task_id):
        t = self.tasks.get(task_id)
        return t is not None and t.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED)

    def _eligible(self):
        ready = [t for t in self.tasks.ready()
                 if all(self._settled(s) for s in self.meta[t.id].soft_depends)]
        return [t for t in ready if t.id not in {rt.id for rt, _ in self._running.values()}]

    def _can_start(self, task):
        role = ROLES[self.meta[task.id].role]
        if len(self._running) >= self.max_parallel:
            return False
        if role.exclusive and any(ROLES[self.meta[rt.id].role].exclusive for rt, _ in self._running.values()):
            return False                                  # two editors at once would clobber each other
        return True

    def cancel(self):
        self._cancelled.set()
        for _, spec in list(self._running.values()):
            if spec is not None:
                spec.cancel()
        for hook in self.cancel_hooks:
            try:
                hook()
            except Exception:
                pass

    # ---- one task -------------------------------------------------------------------
    def _brief_for(self, task):
        meta = self.meta[task.id]
        parts = []
        mem = self.memory_agent.brief(task.title) if self.memory_agent else ""
        if mem:
            parts.append("PROJECT CONTEXT (from the Memory agent):\n" + mem)
        for dep_id in task.depends_on + meta.soft_depends:
            res = self.results.get(dep_id)
            dep = self.tasks.get(dep_id)
            if res and dep and dep.state == TaskState.COMPLETED:
                parts.append(f"RESULT of earlier task '{dep.title}' ({res.role}):\n{res.summary[:1500]}")
        index = getattr(self.ctx, "index", None)
        if index is not None and meta.role not in ("memory",):
            try:
                snippet = index.retrieve_context(task.title + " " + meta.brief[:200], budget_chars=2500, k=3)
                if snippet:
                    parts.append("RELEVANT CODE (from the project index; read the file for more):\n" + snippet)
            except Exception:
                pass
        if meta.brief:
            parts.append("TASK DETAILS:\n" + meta.brief)
        inbox = self.ctx.bus.inbox(meta.role, kinds=("request", "recommendation"))
        if inbox:
            parts.append("MESSAGES FOR YOU:\n" + self.ctx.bus.render(inbox[-5:], 300))
        return "\n\n".join(parts)

    def _execute(self, task, spec):
        meta = self.meta[task.id]
        brief = self._brief_for(task)
        if meta.role == "memory":
            return self.memory_agent.run_task(task.title, brief, task.id)
        return spec.run(task.title, brief, task.id, self.workflow_id)

    def _start(self, task, pool):
        meta = self.meta[task.id]
        cached = self._cache.get((meta.role, meta.key)) if meta.role in CACHEABLE else None
        if cached is not None:                                       # same role, same task, same brief: reuse
            self.tasks.start(task, meta.role)
            res = AgentResult(**{**cached.__dict__, "task_id": task.id, "reused": True})
            self.results[task.id] = res
            self.tasks.complete(task, res.summary[:500])
            self._emit("agent_reused", role=meta.role, task=task.title)
            return
        self.tasks.start(task, meta.role)
        self.runs_used += 1
        self._set_agent(meta.role, "running", task)
        self._emit("agent_start", role=meta.role, task=task.title, attempt=task.attempts)
        spec = SpecialistAgent(meta.role, self.ctx) if meta.role != "memory" else None
        fut = pool.submit(self._execute, task, spec)
        self._running[fut] = (task, spec)

    def _evaluate(self, task, result):
        meta = self.meta[task.id]
        if not result.success:
            return False, result.error or f"agent ended with status {result.status}"
        if not result.summary.strip():
            return False, "agent returned an empty report"
        role = ROLES[meta.role]
        if role.verdict == "review" and "verdict" not in result.data:
            return False, "review did not include 'VERDICT: APPROVE|CHANGES_REQUESTED'"
        if role.verdict == "risk" and "risk" not in result.data:
            return False, "security report did not include 'RISK: ...'"
        if meta.evaluate is not None:
            try:
                return meta.evaluate(result)
            except Exception as e:
                return False, f"evaluator error: {e}"
        return True, ""

    def _handle(self, task, spec, fut):
        meta = self.meta[task.id]
        try:
            result = fut.result()
        except Exception as e:                                        # crash in the agent: recorded, not fatal
            result = AgentResult(meta.role, task.id, False, "failed", "", error=f"{type(e).__name__}: {e}")
        result.task_id = task.id
        self.results[task.id] = result
        ok, note = self._evaluate(task, result)
        if ok:
            self._set_agent(meta.role, "done", task)
            self.tasks.complete(task, result.summary[:500])
            if result.files_changed:
                self._cache.clear()              # the code changed: earlier reviews/scans are now stale
            elif meta.role in CACHEABLE:
                self._cache[(meta.role, meta.key)] = result
            self.ctx.bus.post(meta.role, "orchestrator", "result", task.title, result.summary, task.id)
            self._emit("agent_done", role=meta.role, task=task.title, steps=result.steps, files=result.files_changed)
            self._process_requests(task)
            return
        # ---- failure: retry, then reassign, then give up ----
        self._set_agent(meta.role, "failed", task, error=note)
        self.ctx.bus.post(meta.role, "orchestrator", "error", task.title, note or "failed", task.id)
        self._emit("agent_failed", role=meta.role, task=task.title, error=note, attempt=task.attempts)
        budget_left = self.runs_used < self.max_agent_runs and not self._cancelled.is_set()
        if task.attempts < self.max_attempts and budget_left:
            new_role = meta.role
            if task.attempts >= 2 and meta.role in FALLBACKS:
                new_role = FALLBACKS[meta.role]
                self._emit("agent_reassigned", task=task.title, from_role=meta.role, to_role=new_role)
            meta.notes.append(f"attempt {task.attempts} by {meta.role} failed: {note}")
            meta.brief += (f"\n\nPREVIOUS ATTEMPT FAILED ({meta.role}): {note}\nLast report: "
                           f"{result.summary[:600]}\nDo not repeat the same approach.")
            meta.role = new_role
            self.tasks.fail(task, note)
            self.tasks.retry(task, agent=new_role)
            return
        self.tasks.fail(task, note or "failed")

    def _process_requests(self, source_task):
        """Turn agents' 'request_analysis' messages into follow-up tasks (de-duplicated, budgeted)."""
        for msg in self.ctx.bus.pending_requests():
            if msg.recipient not in ROLES or msg.recipient == "memory":
                self.ctx.bus.mark_handled(msg.id)
                continue
            if self.requests_made >= self.max_requests or self.runs_used >= self.max_agent_runs:
                self.ctx.bus.mark_handled(msg.id)
                self.ctx.bus.post("orchestrator", msg.sender, "reply", msg.topic,
                                  "Request declined: analysis budget exhausted.", msg.task_id, msg.id)
                continue
            key = (msg.recipient, _norm(msg.body))
            dup = next((t for t in self.tasks.all() if self.meta.get(t.id)
                        and (self.meta[t.id].role, _norm(self.meta[t.id].brief or t.title)) == key), None)
            self.ctx.bus.mark_handled(msg.id)
            if dup is not None:
                self.ctx.bus.post("orchestrator", msg.sender, "reply", msg.topic,
                                  "Already being handled by an existing task; see its result.", msg.task_id, msg.id)
                continue
            self.requests_made += 1
            child = self.add_task(f"{msg.sender} asks: {msg.topic}", msg.recipient, brief=msg.body, critical=False)
            child.parent_id = source_task.id
            self._emit("request_scheduled", sender=msg.sender, role=msg.recipient, topic=msg.topic)

    # ---- main loop -----------------------------------------------------------------
    def run_all(self):
        started = time.time()
        with ThreadPoolExecutor(max_workers=self.max_parallel, thread_name_prefix="rahl-agent") as pool:
            while True:
                if self._cancelled.is_set():
                    break
                if time.time() - started > self.max_seconds:
                    self._emit("timeout", seconds=self.max_seconds)
                    self.cancel()
                    break
                for t in self.tasks.blocked():                          # a needed dependency failed for good
                    self.tasks.cancel(t, "dependency failed")
                    self._emit("task_blocked", task=t.title)
                for t in self._eligible():
                    if self.runs_used >= self.max_agent_runs:
                        self.tasks.cancel(t, "agent run budget exhausted")
                        self._emit("budget_exhausted", task=t.title)
                    elif self._can_start(t):
                        self._start(t, pool)
                if not self._running:
                    if not self._eligible():
                        break                                           # nothing running, nothing runnable
                    continue
                done, _ = wait(list(self._running), timeout=0.3, return_when=FIRST_COMPLETED)
                for fut in done:
                    task, spec = self._running.pop(fut)
                    self._handle(task, spec, fut)
                    self._checkpoint()
            for fut in list(self._running):                              # cancelled: collect stragglers
                task, spec = self._running.pop(fut)
                try:
                    self._handle(task, spec, fut)
                except Exception:
                    pass
        if self._cancelled.is_set():
            self.tasks.cancel_all("workflow cancelled")
        self._checkpoint()
        return self.summary()

    # ---- persistence ------------------------------------------------------------------
    def snapshot(self):
        return {"workflow_id": self.workflow_id, "tasks": self.tasks.snapshot(), "runs_used": self.runs_used,
                "requests_made": self.requests_made,
                "meta": {tid: {"role": m.role, "brief": m.brief, "critical": m.critical, "key": m.key,
                               "original_role": m.original_role, "soft_depends": m.soft_depends, "notes": m.notes}
                         for tid, m in self.meta.items()},
                "results": {tid: {"role": r.role, "success": r.success, "summary": r.summary[:3000],
                                  "files_changed": r.files_changed, "data": r.data, "steps": r.steps,
                                  "error": r.error} for tid, r in self.results.items()}}

    def _checkpoint(self):
        if self.ctx.checkpoints is not None:
            self.ctx.checkpoints.save(self.workflow_id, "coordinator", self.snapshot())

    def restore(self, snap, evaluators=None):
        """Rebuild from a snapshot: finished work is kept, anything interrupted goes back to pending."""
        self.tasks.restore(snap["tasks"])
        self.runs_used = snap.get("runs_used", 0)
        self.requests_made = snap.get("requests_made", 0)
        for tid, m in snap["meta"].items():
            ev = evaluators(m["original_role"]) if callable(evaluators) else (evaluators or {}).get(tid)
            self.meta[tid] = TaskMeta(role=m["original_role"], brief=m["brief"], critical=m["critical"], key=m["key"],
                                      original_role=m["original_role"], soft_depends=m["soft_depends"],
                                      notes=m.get("notes", []), evaluate=ev)
        for tid, r in snap.get("results", {}).items():
            self.results[tid] = AgentResult(r["role"], tid, r["success"], "completed" if r["success"] else "failed",
                                            r["summary"], steps=r.get("steps", 0), files_changed=r.get("files_changed", []),
                                            data=r.get("data", {}), error=r.get("error", ""))
        for t in self.tasks.all():
            if t.state != TaskState.COMPLETED:
                self.tasks.reopen(t)               # interrupted, failed or cancelled work is retried; finished work is kept
        self.runs_used = 0
        self._cancelled.clear()

    def summary(self):
        counts = self.tasks.summary()
        return {"tasks": counts, "progress": self.tasks.progress(), "runs_used": self.runs_used,
                "agents": self.status_board(),
                "failed": [t.title for t in self.tasks.all() if t.state == TaskState.FAILED],
                "cancelled": [t.title for t in self.tasks.all() if t.state == TaskState.CANCELLED]}
