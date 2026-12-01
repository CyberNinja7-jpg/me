"""Run one role as an agent: restricted tools, restricted permissions, write-scope guard, own loop."""
import fnmatch
import json
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from agents.bus import KINDS, MessageBus
from agents.roles import ROLE_NAMES, ROLES, Role
from config import settings
from core.orchestrator import Orchestrator
from core.task_manager import TaskManager
from security.policy_engine import PolicyViolation
from tools.tool_registry import Tool


@dataclass
class AgentContext:
    """Everything specialists share. Built once by the Agent."""
    router: object
    registry: object
    permissions: object
    policy: object
    audit: object
    db: object
    sessions: object
    checkpoints: object
    bus: MessageBus
    on_event: Optional[object] = None
    approver: Optional[object] = None
    index: Optional[object] = None


@dataclass
class AgentResult:
    role: str
    task_id: Optional[str]
    success: bool
    status: str
    summary: str
    steps: int = 0
    files_changed: list = field(default_factory=list)
    tools_used: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)         # parsed verdict / risk / plan
    error: str = ""
    run_id: str = ""
    session_id: str = ""
    elapsed: float = 0.0
    denied: int = 0                                  # tool calls refused by permissions/policy/scope
    reused: bool = False


def path_in_scope(policy, scope, path):
    if not scope:
        return False
    if "*" in scope:
        return True
    rel = policy.relative(policy.resolve_path(path)).replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in scope)


class SpecialistAgent:
    def __init__(self, role, ctx):
        self.role = role if isinstance(role, Role) else ROLES[role]
        self.ctx = ctx
        self.orchestrator = None

    # ---- tools ------------------------------------------------------------
    def _write_guard(self, tool, args):
        path = args.get("path")
        if path is None:
            return
        if not path_in_scope(self.ctx.policy, self.role.write_scope, path):
            raise PolicyViolation(f"the {self.role.name} role may not write '{path}' "
                                  f"(allowed: {', '.join(self.role.write_scope) or 'nothing, read-only'})")

    def _messaging_tools(self, task_id):
        bus, me = self.ctx.bus, self.role.name

        def post_message(to, kind, topic, body):
            if to not in ROLE_NAMES + ("orchestrator", "*"):
                raise ValueError(f"unknown recipient '{to}'")
            m = bus.post(me, to, kind, topic, body, task_id)
            return f"Posted message #{m.id} to {to}."

        def read_messages():
            msgs = bus.inbox(me, kinds=("request", "recommendation", "finding", "decision", "reply", "result"))
            return bus.render(msgs[-15:], 400)

        def request_analysis(role, question):
            if role not in ROLE_NAMES or role in (me, "memory"):
                raise ValueError(f"cannot request analysis from '{role}'. Roles: "
                                 f"{', '.join(r for r in ROLE_NAMES if r not in (me, 'memory'))}")
            m = bus.post(me, role, "request", question[:80], question, task_id)
            return f"Request #{m.id} sent to the orchestrator for the {role} agent. Continue with your own task."

        return [
            Tool("post_message", post_message, "Send a finding/recommendation/decision/error to another agent (relayed by the orchestrator).",
                 {"to": "role name, 'orchestrator' or '*'", "kind": f"one of {', '.join(KINDS)}",
                  "topic": "short subject", "body": "message text"}, ["to", "kind", "topic", "body"]),
            Tool("read_messages", read_messages, "Read messages other agents sent you.", {}, []),
            Tool("request_analysis", request_analysis, "Ask the orchestrator to have another specialist analyse something.",
                 {"role": "specialist role", "question": "what you need analysed"}, ["role", "question"]),
        ]

    def build_registry(self, task_id=None):
        names = list(self.role.tools)
        guard = self._write_guard if self.role.write_scope else None
        registry = self.ctx.registry.subset(names, write_guard=guard, extra=self._messaging_tools(task_id))
        if not self.role.write_scope:        # read-only role: strip every writing tool outright
            for n in [n for n, t in registry._tools.items() if t.writes]:
                del registry._tools[n]
        return registry

    # ---- run ----------------------------------------------------------------
    def run(self, title, brief="", task_id=None, workflow_id=None):
        run_id = uuid.uuid4().hex[:10]
        started = time.time()
        db = self.ctx.db
        if db is not None:
            db.execute("INSERT INTO agent_runs (id, session_id, workflow_id, role, task_id, status, started, steps) "
                       "VALUES (?,?,?,?,?,?,?,0)", (run_id, None, workflow_id, self.role.name, task_id, "running", started))
        permissions = self.ctx.permissions.restricted(self.role.permissions)
        orch = Orchestrator(
            self.ctx.router, self.build_registry(task_id), permissions, self.ctx.policy, self.ctx.audit,
            TaskManager(), sessions=self.ctx.sessions, max_steps=self.role.max_steps or settings.AGENT_MAX_STEPS,
            on_event=self.ctx.on_event, checkpoints=self.ctx.checkpoints, approver=self.ctx.approver,
            agent_name=self.role.name, max_seconds=min(settings.MAX_SECONDS, 900),
            system_extra=f"\nYou are the {self.role.title} (role '{self.role.name}').\n" + self.role.prompt,
            model_kind=self.role.model)
        self.orchestrator = orch
        try:
            res = orch.run(title, memory_context=brief, context_label="Brief from the orchestrator")
        except Exception as e:                       # a crashing agent must not take the workflow down
            res = None
            error = f"{type(e).__name__}: {e}"
        if res is None:
            result = AgentResult(self.role.name, task_id, False, "failed", "", error=error, run_id=run_id,
                                 elapsed=time.time() - started)
        else:
            tools = Counter(s.tool for s in res.steps)
            changed = []
            for s in res.steps:
                if s.ok and self.ctx.registry.has(s.tool) and self.ctx.registry.get(s.tool).writes and "path" in s.args:
                    if s.args["path"] not in changed:
                        changed.append(s.args["path"])
            result = AgentResult(
                self.role.name, task_id, res.success, res.status, res.final, steps=len(res.steps),
                files_changed=changed, tools_used=dict(tools), data=self.role.parse(res.final) if res.success else {},
                error=res.error, run_id=run_id, session_id=res.session_id, elapsed=res.elapsed,
                denied=sum(1 for s in res.steps if not s.ok and (s.observation.startswith("DENIED"))))
        if db is not None:
            db.execute("UPDATE agent_runs SET status=?, ended=?, steps=?, error=?, summary=?, files=?, session_id=? "
                       "WHERE id=?", ("done" if result.success else "failed", time.time(), result.steps, result.error,
                                      result.summary[:2000], json.dumps(result.files_changed), result.session_id, run_id))
        return result

    def cancel(self):
        if self.orchestrator:
            self.orchestrator.cancel()
