"""Message bus: agents talk to each other only through the orchestrator, and everything is recorded."""
import threading
import time
from dataclasses import dataclass
from typing import Optional

KINDS = ("result", "finding", "error", "request", "recommendation", "decision", "reply")


@dataclass
class Message:
    id: int
    ts: float
    sender: str
    recipient: str            # a role name, "orchestrator" or "*" (everyone)
    kind: str
    topic: str
    body: str
    task_id: Optional[str] = None
    reply_to: Optional[int] = None
    handled: bool = False

    def short(self, n=300):
        return f"[{self.kind}] {self.sender} -> {self.recipient} | {self.topic}: {self.body[:n]}"


class MessageBus:
    def __init__(self, db=None, session_id=None):
        self.db = db
        self.session_id = session_id
        self._messages = []
        self._subs = []
        self._lock = threading.RLock()
        self._next = 1

    def subscribe(self, callback):
        self._subs.append(callback)

    def post(self, sender, recipient, kind, topic, body, task_id=None, reply_to=None):
        if kind not in KINDS:
            raise ValueError(f"unknown message kind '{kind}' (use one of {', '.join(KINDS)})")
        with self._lock:
            msg = Message(self._next, time.time(), str(sender), str(recipient), kind, str(topic)[:200],
                          str(body)[:4000], task_id, reply_to)
            self._next += 1
            self._messages.append(msg)
        if self.db is not None:
            self.db.execute(
                "INSERT INTO agent_messages (session_id, ts, sender, recipient, kind, topic, body, task_id, reply_to) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (self.session_id, msg.ts, msg.sender, msg.recipient, kind, msg.topic, msg.body, task_id, reply_to))
        for cb in list(self._subs):
            try:
                cb(msg)
            except Exception:
                pass
        return msg

    def inbox(self, recipient, since_id=0, kinds=None):
        with self._lock:
            return [m for m in self._messages if m.id > since_id and m.recipient in (recipient, "*")
                    and (kinds is None or m.kind in kinds)]

    def history(self, kinds=None):
        with self._lock:
            return [m for m in self._messages if kinds is None or m.kind in kinds]

    def pending_requests(self):
        with self._lock:
            return [m for m in self._messages if m.kind == "request" and not m.handled]

    def mark_handled(self, message_id):
        with self._lock:
            for m in self._messages:
                if m.id == message_id:
                    m.handled = True

    def render(self, messages=None, n=300):
        return "\n".join(m.short(n) for m in (messages if messages is not None else self.history())) or "(no messages)"
