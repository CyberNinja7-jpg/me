"""Task state machine with dependencies, assignment, history and snapshots (thread-safe)."""
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class TaskState(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    IN_PROGRESS = "in_progress"
    AWAITING_APPROVAL = "awaiting_approval"
    TESTING = "testing"
    REPAIRING = "repairing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


S = TaskState
TRANSITIONS = {
    S.PENDING: {S.PLANNING, S.IN_PROGRESS, S.FAILED, S.CANCELLED},
    S.PLANNING: {S.PENDING, S.IN_PROGRESS, S.FAILED, S.CANCELLED},
    S.IN_PROGRESS: {S.AWAITING_APPROVAL, S.TESTING, S.REPAIRING, S.COMPLETED, S.FAILED, S.CANCELLED},
    S.AWAITING_APPROVAL: {S.IN_PROGRESS, S.FAILED, S.CANCELLED},
    S.TESTING: {S.IN_PROGRESS, S.REPAIRING, S.COMPLETED, S.FAILED, S.CANCELLED},
    S.REPAIRING: {S.IN_PROGRESS, S.TESTING, S.COMPLETED, S.FAILED, S.CANCELLED},
    S.COMPLETED: set(),
    S.FAILED: {S.PENDING},          # retry / reassign
    S.CANCELLED: set(),
}
TERMINAL = {S.COMPLETED, S.CANCELLED}
ACTIVE = {S.PLANNING, S.IN_PROGRESS, S.AWAITING_APPROVAL, S.TESTING, S.REPAIRING}


class InvalidTransition(Exception):
    pass


# Backwards-compatible names used by older code.
class TaskStatus:
    PENDING = "pending"
    RUNNING = "in_progress"
    DONE = "completed"
    FAILED = "failed"


@dataclass
class Task:
    title: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    state: TaskState = TaskState.PENDING
    result: Optional[str] = None
    agent: Optional[str] = None
    parent_id: Optional[str] = None
    depends_on: list = field(default_factory=list)
    attempts: int = 0
    history: list = field(default_factory=list)      # [(ts, from, to, note)]
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @property
    def status(self):
        return self.state.value

    def to_dict(self):
        d = dict(id=self.id, title=self.title, state=self.state.value, result=self.result, agent=self.agent,
                 parent_id=self.parent_id, depends_on=list(self.depends_on), attempts=self.attempts,
                 history=[list(h) for h in self.history], created_at=self.created_at, updated_at=self.updated_at)
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(title=d["title"], id=d["id"], state=TaskState(d["state"]), result=d.get("result"),
                   agent=d.get("agent"), parent_id=d.get("parent_id"), depends_on=list(d.get("depends_on") or []),
                   attempts=d.get("attempts", 0), history=[tuple(h) for h in d.get("history", [])],
                   created_at=d.get("created_at", time.time()), updated_at=d.get("updated_at", time.time()))


class TaskManager:
    def __init__(self, db=None):
        self.db = db
        self.session_id = None
        self._tasks = []
        self._lock = threading.RLock()

    # ---- lifecycle ------------------------------------------------------
    def reset(self, session_id=None):
        with self._lock:
            self.session_id = session_id
            self._tasks = []

    def add(self, title, agent=None, depends_on=None, parent=None):
        with self._lock:
            task = Task(title=title, agent=agent, depends_on=list(depends_on or []),
                        parent_id=parent.id if isinstance(parent, Task) else parent)
            self._tasks.append(task)
            self._persist(task)
            return task

    def get(self, task_id):
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    return t
        return None

    def all(self):
        with self._lock:
            return list(self._tasks)

    def _persist(self, task):
        task.updated_at = time.time()
        if self.db is not None:
            self.db.execute(
                "INSERT OR REPLACE INTO tasks (id, session_id, title, status, result, created_at, updated_at, "
                "agent, parent_id, depends_on, attempts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (task.id, self.session_id, task.title, task.state.value, task.result, task.created_at,
                 task.updated_at, task.agent, task.parent_id, json.dumps(task.depends_on), task.attempts))

    # ---- transitions ----------------------------------------------------
    def transition(self, task, new_state, note=""):
        new_state = TaskState(new_state)
        with self._lock:
            if new_state == task.state:
                return task
            if new_state not in TRANSITIONS[task.state]:
                raise InvalidTransition(f"{task.id} '{task.title}': {task.state.value} -> {new_state.value} is not allowed")
            task.history.append((time.time(), task.state.value, new_state.value, note))
            task.state = new_state
            self._persist(task)
            return task

    def start(self, task, agent=None):
        with self._lock:
            if agent:
                task.agent = agent
            if task.state == S.PENDING:
                task.attempts += 1
                self.transition(task, S.IN_PROGRESS, "started")
            elif task.state in (S.PLANNING, S.REPAIRING, S.TESTING, S.AWAITING_APPROVAL):
                self.transition(task, S.IN_PROGRESS, "resumed")
            return task

    def complete(self, task, result=None):
        with self._lock:
            if task.state in TERMINAL:
                return task
            if task.state in (S.PENDING, S.FAILED):
                if task.state == S.FAILED:
                    self.transition(task, S.PENDING, "reopened")
                self.transition(task, S.IN_PROGRESS, "implicit start")
            task.result = result
            return self.transition(task, S.COMPLETED, "completed")

    def fail(self, task, error=None):
        with self._lock:
            if task.state in TERMINAL or task.state == S.FAILED:
                return task
            task.result = error
            return self.transition(task, S.FAILED, error or "failed")

    def cancel(self, task, note="cancelled"):
        with self._lock:
            if task.state in TERMINAL:
                return task
            if task.state == S.FAILED:
                return task
            return self.transition(task, S.CANCELLED, note)

    def retry(self, task, agent=None):
        """FAILED -> PENDING so it can be run again (optionally by a different agent)."""
        with self._lock:
            if task.state == S.FAILED:
                self.transition(task, S.PENDING, "retry" + (f" with {agent}" if agent else ""))
            if agent:
                task.agent = agent
            self._persist(task)
            return task

    def reopen(self, task, note="reopened for resume"):
        """Explicitly revive a failed/cancelled task (used when resuming a workflow). Attempts restart."""
        with self._lock:
            if task.state in (S.COMPLETED, S.PENDING):
                return task
            task.history.append((time.time(), task.state.value, S.PENDING.value, note))
            task.state = S.PENDING
            task.attempts = 0
            self._persist(task)
            return task

    # ---- dependency queries --------------------------------------------
    def ready(self):
        """PENDING tasks whose dependencies have all completed."""
        with self._lock:
            done = {t.id for t in self._tasks if t.state == S.COMPLETED}
            return [t for t in self._tasks if t.state == S.PENDING and all(d in done for d in t.depends_on)]

    def blocked(self):
        """PENDING tasks that can never run because a dependency failed or was cancelled."""
        with self._lock:
            dead = {t.id for t in self._tasks if t.state in (S.FAILED, S.CANCELLED)}
            return [t for t in self._tasks if t.state == S.PENDING and any(d in dead for d in t.depends_on)]

    def is_finished(self):
        with self._lock:
            return all(t.state in TERMINAL or t.state == S.FAILED for t in self._tasks)

    def progress(self):
        with self._lock:
            total = len(self._tasks)
            done = sum(1 for t in self._tasks if t.state == S.COMPLETED)
            return {"total": total, "completed": done, "percent": (100 * done // total) if total else 0}

    # ---- legacy single-agent helpers -----------------------------------
    def current(self):
        with self._lock:
            for t in self._tasks:
                if t.state in ACTIVE:
                    return t
        return None

    def next_pending(self):
        with self._lock:
            for t in self._tasks:
                if t.state == S.PENDING:
                    return t
        return None

    def start_next(self):
        with self._lock:
            task = self.next_pending()
            if task:
                self.start(task)
            return task

    def complete_current(self, result=None):
        with self._lock:
            task = self.current() or self.start_next()
            if task:
                self.complete(task, result)
            return task

    def finish_all(self, success=True, result=None):
        with self._lock:
            for t in self._tasks:
                if t.state in TERMINAL or t.state == S.FAILED:
                    continue
                (self.complete if success else self.fail)(t, result)

    def cancel_all(self, note="cancelled"):
        with self._lock:
            for t in self._tasks:
                self.cancel(t, note)

    # ---- reporting / snapshots -----------------------------------------
    def summary(self):
        counts = {}
        with self._lock:
            for t in self._tasks:
                counts[t.state.value] = counts.get(t.state.value, 0) + 1
        return counts

    ICONS = {"pending": "[ ]", "planning": "[?]", "in_progress": "[~]", "awaiting_approval": "[?]",
             "testing": "[t]", "repairing": "[r]", "completed": "[x]", "failed": "[!]", "cancelled": "[-]"}

    def render(self):
        with self._lock:
            return "\n".join(
                f"{self.ICONS[t.state.value]} {t.title}" + (f"  <{t.agent}>" if t.agent else "")
                + (f"  ({t.state.value})" if t.state.value not in ("pending", "completed") else "")
                for t in self._tasks)

    def snapshot(self):
        with self._lock:
            return {"session_id": self.session_id, "tasks": [t.to_dict() for t in self._tasks]}

    def restore(self, snap):
        with self._lock:
            self.session_id = snap.get("session_id")
            self._tasks = [Task.from_dict(d) for d in snap.get("tasks", [])]
            for t in self._tasks:
                self._persist(t)
