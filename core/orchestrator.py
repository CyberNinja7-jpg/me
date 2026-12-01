"""Orchestrator: the controlled loop that drives one agent (think -> check -> act -> observe).

Provides: a task state machine, per-step checkpoints (pause / resume / crash recovery), cancellation,
approval gates, loop prevention, step and wall-clock budgets, and an audit trail.
"""
import json
import threading
import time
import uuid
from dataclasses import dataclass, field

from brain import prompts
from config import settings
from core.context_manager import ContextManager
from core.loop_guard import LoopGuard
from core.reasoning import Reasoner
from core.task_manager import TaskState
from security.permission_manager import PermissionDenied
from security.policy_engine import PolicyViolation
from tools.tool_registry import ToolError

BUILTIN_COMPLETE_STEP = "complete_step"


@dataclass
class StepRecord:
    number: int
    thought: str
    tool: str
    args: dict
    observation: str
    ok: bool


@dataclass
class RunResult:
    success: bool
    final: str
    session_id: str
    steps: list = field(default_factory=list)
    error: str = ""
    status: str = "completed"        # completed | failed | cancelled | paused
    elapsed: float = 0.0

    @property
    def resumable(self):
        return self.status in ("paused", "failed", "cancelled")


class Orchestrator:
    def __init__(self, router, registry, permissions, policy, audit, tasks, sessions=None, max_steps=30,
                 on_event=None, checkpoints=None, approver=None, agent_name="main", max_seconds=None,
                 system_extra="", cancel_hooks=None, model_kind="default"):
        self.router = router
        self.registry = registry
        self.permissions = permissions
        self.policy = policy
        self.audit = audit
        self.tasks = tasks
        self.sessions = sessions
        self.max_steps = max_steps
        self.on_event = on_event
        self.checkpoints = checkpoints
        self.approver = approver                  # callable(info: dict) -> bool
        self.agent_name = agent_name
        self.max_seconds = max_seconds if max_seconds is not None else settings.MAX_SECONDS
        self.system_extra = system_extra
        self.cancel_hooks = list(cancel_hooks or [])
        self.reasoner = Reasoner(router, model_kind)
        self._pause = threading.Event()
        self._cancel = threading.Event()

    # ---- control ---------------------------------------------------------
    @property
    def stop_requested(self):          # backwards compatibility
        return self._cancel.is_set()

    @stop_requested.setter
    def stop_requested(self, value):
        (self._cancel.set if value else self._cancel.clear)()

    def request_pause(self):
        """Stop after the current step, checkpoint, and return status 'paused' (resume() continues it)."""
        self._pause.set()

    def cancel(self):
        self._cancel.set()
        for hook in self.cancel_hooks:
            try:
                hook()
            except Exception:
                pass

    def _reset_control(self):
        self._pause.clear()
        self._cancel.clear()

    def emit(self, kind, **data):
        if self.on_event:
            try:
                self.on_event(kind, dict(data, agent=self.agent_name))
            except Exception:
                pass

    # ---- one tool call -----------------------------------------------------
    def _approve(self, name, args, reason, session_id):
        """Returns (approved, message)."""
        reason_text = reason or "approval required"
        always = self.registry.has(name) and self.registry.get(name).always_ask
        if settings.AUTO_APPROVE and not always:
            self.audit.log("approval", f"auto:{name}", reason_text, True, session_id)
            return True, ""
        task = self.tasks.current()
        if task is not None and task.state == TaskState.IN_PROGRESS:
            self.tasks.transition(task, TaskState.AWAITING_APPROVAL, f"{name}: {reason_text}")
        info = {"tool": name, "args": args, "reason": reason_text, "agent": self.agent_name}
        self.emit("approval_needed", **info)
        approved = False
        if self.approver is not None:
            try:
                approved = bool(self.approver(info))
            except Exception:
                approved = False
        if task is not None and task.state == TaskState.AWAITING_APPROVAL:
            self.tasks.transition(task, TaskState.IN_PROGRESS if approved else TaskState.FAILED,
                                  "approved" if approved else "denied")
            if not approved:
                self.tasks.retry(task)       # denial must not poison the whole run
                self.tasks.start(task)
        self.audit.log("approval", f"{'granted' if approved else 'denied'}:{name}", reason_text, approved, session_id)
        if approved:
            return True, ""
        return False, f"NEEDS APPROVAL: {reason_text}. The action was not run. Choose another approach or ask the user."

    def execute_tool(self, decision, session_id):
        """Run one tool call. Returns (observation_text, ok)."""
        name, args = decision.tool, decision.args
        if name == BUILTIN_COMPLETE_STEP:
            task = self.tasks.complete_current(str(args.get("note", "")))
            self.tasks.start_next()
            self.audit.log(self.agent_name, "complete_step", args, True, session_id)
            return (f"Marked step done: {task.title}" if task else "No active step."), True
        try:
            if not self.registry.has(name):
                raise ToolError(f"unknown tool '{name}'. Available: {', '.join(self.registry.names())}")
            tool = self.registry.get(name)
            if tool.permission is not None:
                self.permissions.require(tool.permission)       # fail before asking for approval
            reason = self.registry.approval_reason(name, args, self.policy)
            if reason:
                ok, msg = self._approve(name, args, reason, session_id)
                if not ok:
                    return msg, False
            result = self.registry.call(name, args, self.permissions)
            self.audit.log(self.agent_name, f"tool:{name}", json.dumps(args, default=str)[:500], True, session_id)
            return ("" if result is None else str(result)) or "(no output)", True
        except (PermissionDenied, PolicyViolation) as e:
            self.audit.log(self.agent_name, f"tool:{name}", f"DENIED: {e}", False, session_id)
            return f"DENIED: {e}", False
        except ToolError as e:
            self.audit.log(self.agent_name, f"tool:{name}", f"bad call: {e}", False, session_id)
            return f"ERROR: {e}", False
        except Exception as e:  # tool bugs and runtime errors become observations
            self.audit.log(self.agent_name, f"tool:{name}", f"error: {type(e).__name__}: {e}", True, session_id)
            return f"ERROR: {type(e).__name__}: {e}", False

    # ---- running -----------------------------------------------------------
    def _system(self):
        system = prompts.build_system(self.registry.describe(), self.policy.workspace)
        return system + ("\n" + self.system_extra if self.system_extra else "")

    def run(self, goal, plan_steps=None, session_id=None, memory_context="", context_label="Relevant notes from memory"):
        if session_id is None:
            label = goal if self.agent_name == "main" else f"[{self.agent_name}] {goal}"
            session_id = self.sessions.create(label[:500]) if self.sessions else uuid.uuid4().hex[:12]
        self._reset_control()
        self.tasks.reset(session_id)
        steps = list(plan_steps or [])
        for s in (steps or [goal]):
            self.tasks.add(s)
        self.tasks.start_next()
        ctx = ContextManager(self._system(), self.router.token_manager)
        first = f"Goal: {goal}"
        if steps:
            first += "\n\nPlan:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
        if memory_context:
            first += f"\n\n{context_label}:\n{memory_context}"
        ctx.add_user(first)
        state = {"goal": goal, "plan": steps, "step": 0, "bad_format": 0, "elapsed": 0.0}
        self.audit.log(self.agent_name, "run_start", goal, True, session_id)
        return self._loop(ctx, state, session_id, [])

    def resume(self, session_id, extra_instruction=""):
        """Continue a paused, cancelled, failed or crashed run from its latest checkpoint."""
        if self.checkpoints is None:
            raise RuntimeError("checkpoints are not enabled")
        cp = self.checkpoints.latest(session_id)
        if cp is None:
            raise LookupError(f"no checkpoint for session {session_id}")
        data = cp["state"]
        self._reset_control()
        self.tasks.restore(data["tasks"])
        for t in self.tasks.all():                      # an interrupted step is retried, not abandoned
            if t.state in (TaskState.FAILED,):
                self.tasks.retry(t)
        if self.tasks.current() is None:
            self.tasks.start_next()
        ctx = ContextManager(self._system(), self.router.token_manager)
        ctx.messages = [dict(m) for m in data["messages"]]
        ctx.add_user("Run resumed from a checkpoint." + (f" {extra_instruction}" if extra_instruction else "")
                     + " Continue where you left off.")
        state = dict(data["state"])
        self.audit.log(self.agent_name, "run_resume", f"checkpoint {cp['id']} step {state.get('step')}", True, session_id)
        if self.sessions:
            self.sessions.set_status(session_id, "running")
        return self._loop(ctx, state, session_id, [])

    def _checkpoint(self, ctx, state, session_id, label, started):
        if self.checkpoints is None:
            return
        state = dict(state, elapsed=state.get("elapsed", 0.0))
        self.checkpoints.save(session_id, label, {
            "state": state, "messages": ctx.messages, "tasks": self.tasks.snapshot(),
            "agent": self.agent_name})

    def _loop(self, ctx, state, session_id, records):
        started = time.time()
        base_elapsed = state.get("elapsed", 0.0)
        guard = LoopGuard()
        while state["step"] < self.max_steps:
            state["elapsed"] = base_elapsed + (time.time() - started)
            if self._cancel.is_set():
                return self._finish(session_id, "cancelled", "Cancelled.", records, "cancelled", ctx, state, started)
            if self._pause.is_set():
                return self._finish(session_id, "paused", "Paused. Resume to continue.", records, "", ctx, state, started)
            if self.max_seconds and state["elapsed"] > self.max_seconds:
                return self._finish(session_id, "failed", f"Time budget exhausted ({self.max_seconds}s).",
                                    records, "time budget", ctx, state, started)
            try:
                decision = self.reasoner.decide(ctx)
            except Exception as e:
                return self._finish(session_id, "failed", f"Model call failed: {e}", records, str(e), ctx, state, started)

            if decision.error:
                state["bad_format"] += 1
                ctx.add_assistant(decision.raw)
                ctx.add_user('Invalid reply: ' + decision.error + '. Reply with exactly one JSON object: '
                             '{"thought": "...", "tool": "...", "args": {...}} or {"thought": "...", "final": "..."}.')
                if state["bad_format"] >= 3:
                    return self._finish(session_id, "failed", "The model kept returning invalid replies.",
                                        records, "invalid format", ctx, state, started)
                continue

            ctx.add_assistant(decision.raw)
            if self.sessions:
                self.sessions.add_message(session_id, "assistant", decision.raw)

            if decision.final is not None:
                self.emit("final", text=decision.final)
                return self._finish(session_id, "completed", decision.final, records, "", ctx, state, started)

            state["step"] += 1
            number = state["step"]
            self.emit("tool", number=number, thought=decision.thought, tool=decision.tool, args=decision.args)
            observation, ok = self.execute_tool(decision, session_id)
            records.append(StepRecord(number, decision.thought, decision.tool, decision.args, observation, ok))
            self.emit("observation", number=number, tool=decision.tool, ok=ok, text=observation)
            ctx.add_observation(decision.tool, observation, ok)
            if self.sessions:
                self.sessions.add_message(session_id, "user", observation[:4000])
            verdict = guard.record(decision.tool, decision.args, ok, observation)
            self._checkpoint(ctx, state, session_id, f"step {number}", started)
            if verdict:
                level, text = verdict
                if level == "stop":
                    return self._finish(session_id, "failed", text, records, "loop detected", ctx, state, started)
                ctx.add_user(text)

        return self._finish(session_id, "failed", f"Reached the step limit ({self.max_steps}) without finishing.",
                            records, "step limit", ctx, state, started)

    def _finish(self, session_id, status, final, records, error, ctx, state, started):
        state["elapsed"] = state.get("elapsed", 0.0)
        elapsed = time.time() - started
        if status == "completed":
            self.tasks.finish_all(True, final)
        elif status == "cancelled":
            self.tasks.cancel_all("cancelled")
        elif status == "failed":
            self.tasks.finish_all(False, error)
        label = {"completed": "final", "paused": "paused", "cancelled": "cancelled", "failed": "failed"}[status]
        self._checkpoint(ctx, state, session_id, label, started)
        if self.sessions:
            self.sessions.set_status(session_id, "done" if status == "completed" else status)
        self.audit.log(self.agent_name, "run_end", f"{status}: {final[:300]}", status == "completed", session_id)
        return RunResult(success=status == "completed", final=final, session_id=session_id, steps=records,
                         error=error, status=status, elapsed=elapsed)
