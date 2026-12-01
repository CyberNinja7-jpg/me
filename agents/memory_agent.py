"""Memory Agent: deterministic (no model calls). Listens on the bus, records decisions and results,
and builds briefs so other agents do not redo work. Persists project context across runs."""
import re
import time

from agents.bus import Message
from agents.specialist import AgentResult


def _norm(text):
    return re.sub(r"\W+", " ", text.lower()).strip()


class MemoryAgent:
    name = "memory"

    def __init__(self, memory, policy=None):
        self.memory = memory
        self.policy = policy
        self.events = []

    def attach(self, bus):
        bus.subscribe(self.observe)

    # ---- recording --------------------------------------------------------
    def observe(self, msg: Message):
        self.events.append(msg.id)
        if msg.kind == "decision":
            self.memory.project.add_decision(f"{msg.sender}: {msg.topic}: {msg.body}"[:600])
        elif msg.kind in ("result", "finding", "recommendation"):
            key = f"{msg.kind}:{msg.sender}:{_norm(msg.topic)[:60]}"
            self.memory.remember(key, msg.body[:500])
        elif msg.kind == "error":
            self.memory.project.remember(f"error:{msg.sender}:{_norm(msg.topic)[:60]}", msg.body[:500], kind="error")

    def record_architecture(self, plan_lines, tech=""):
        if plan_lines:
            self.memory.project.remember("architecture:plan", "\n".join(plan_lines)[:1500], kind="architecture")
        if tech:
            self.memory.project.remember("architecture:tech", tech[:500], kind="architecture")

    def record_outcome(self, goal, success, report):
        self.memory.record_run(goal, report, success)

    # ---- recall -------------------------------------------------------------
    def brief(self, task_text, k=4):
        lines = []
        arch = self.memory.project.recall("architecture:plan", "architecture")
        if arch:
            lines.append("Architecture plan:\n" + arch)
        tech = self.memory.project.recall("architecture:tech", "architecture")
        if tech:
            lines.append("Technology: " + tech)
        decisions = self.memory.project.decisions()[-3:]
        if decisions:
            lines.append("Recent decisions:\n" + "\n".join("- " + d for d in decisions))
        related = self.memory.recall(task_text, k)
        if related:
            lines.append("Related earlier findings:\n" + "\n".join("- " + r[:300] for r in related))
        return "\n\n".join(lines)

    def history(self, limit=10):
        return [r["key"] + " -> " + r["value"] for r in self.memory.project.all("run")][-limit:]

    # ---- as a task for the coordinator --------------------------------------
    def run_task(self, title, brief="", task_id=None):
        text = self.brief(title) or "(no prior project context)"
        self.snapshot_to_file()
        return AgentResult("memory", task_id, True, "completed", text)

    def snapshot_to_file(self):
        """Human-readable copy of the project context in the workspace, so it survives and can be reviewed."""
        if self.policy is None:
            return None
        path = self.policy.workspace / ".rahl" / "project_context.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = [f"# Project context (updated {time.strftime('%Y-%m-%d %H:%M:%S')})", ""]
        for title, kind in (("Architecture", "architecture"), ("Decisions", "decision"), ("Run history", "run"),
                            ("Errors seen", "error")):
            rows = self.memory.project.all(kind)
            if rows:
                body += [f"## {title}"] + [f"- **{r['key']}**: {r['value'][:300]}" for r in rows[-15:]] + [""]
        path.write_text("\n".join(body), encoding="utf-8")
        return str(path)
