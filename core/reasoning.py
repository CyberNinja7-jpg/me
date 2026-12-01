"""Reasoning step: decide the next action from the current context."""
from dataclasses import dataclass, field
from typing import Optional

from brain.response_engine import extract_json


@dataclass
class Decision:
    thought: str = ""
    tool: Optional[str] = None
    args: dict = field(default_factory=dict)
    final: Optional[str] = None
    raw: str = ""
    error: Optional[str] = None


class Reasoner:
    def __init__(self, router, kind="default"):
        self.router = router
        self.kind = kind

    def decide(self, context):
        system, messages = context.build()
        raw = self.router.engine(self.kind).complete(system, messages)
        return self.parse(raw)

    @staticmethod
    def parse(raw):
        data = extract_json(raw)
        if not isinstance(data, dict):
            return Decision(raw=raw, error="reply was not a JSON object")
        thought = str(data.get("thought", ""))
        if data.get("final") is not None:
            return Decision(thought=thought, final=str(data["final"]), raw=raw)
        tool = data.get("tool")
        if not tool or not isinstance(tool, str):
            return Decision(raw=raw, thought=thought,
                            error='JSON must contain either "tool" or "final"')
        args = data.get("args", {})
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return Decision(raw=raw, thought=thought, error='"args" must be a JSON object')
        return Decision(thought=thought, tool=tool, args=args, raw=raw)
