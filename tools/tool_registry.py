"""Register tools and dispatch calls by name. Supports per-role subsets with path guards."""
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

from config.permissions import Permission


class ToolError(Exception):
    """Raised for bad tool calls (unknown tool, bad arguments)."""


@dataclass
class Tool:
    name: str
    func: Callable
    description: str
    params: dict = field(default_factory=dict)      # arg name -> help text
    required: list = field(default_factory=list)
    permission: Optional[Permission] = None
    requires_approval: bool = False                 # pause for approval unless RAHL_AUTO_APPROVE
    always_ask: bool = False                        # approval is mandatory, even with auto-approve
    writes: bool = False                            # modifies files (subject to a role's write scope)


class ToolRegistry:
    def __init__(self):
        self._tools = {}

    def register(self, name, func, description, params=None, required=None, permission=None,
                 requires_approval=False, always_ask=False, writes=False):
        writes = writes or permission == Permission.WRITE_FILES
        self._tools[name] = Tool(name, func, description, dict(params or {}), list(required or []),
                                 permission, requires_approval, always_ask, writes)
        return self._tools[name]

    def has(self, name):
        return name in self._tools

    def get(self, name):
        if name not in self._tools:
            raise ToolError(f"unknown tool '{name}'. Available: {', '.join(sorted(self._tools))}")
        return self._tools[name]

    def names(self):
        return sorted(self._tools)

    def subset(self, names, write_guard=None, extra=None):
        """A new registry with only `names` (plus `extra` Tool objects). write_guard(tool, args) may raise."""
        sub = ToolRegistry()
        for n in names:
            if n not in self._tools:
                continue
            t = self._tools[n]
            if write_guard is not None and t.writes:
                t = replace(t, func=self._guarded(t, write_guard))
            sub._tools[n] = t
        for t in extra or []:
            sub._tools[t.name] = t
        return sub

    @staticmethod
    def _guarded(tool, guard):
        func = tool.func

        def wrapped(**kwargs):
            guard(tool, kwargs)
            return func(**kwargs)
        return wrapped

    def describe(self):
        lines = []
        for name in self.names():
            t = self._tools[name]
            sig = ", ".join(p + ("*" if p in t.required else "") for p in t.params)
            lines.append(f"- {name}({sig}): {t.description}")
            for p, h in t.params.items():
                if h:
                    lines.append(f"    {p}: {h}")
        lines.append("- complete_step(note): Mark the current plan step as done.")
        return "\n".join(lines)

    def approval_reason(self, name, args, policy=None):
        """Why this call needs approval, or None."""
        tool = self._tools.get(name)
        if tool is None:
            return None
        if tool.always_ask:
            return f"'{name}' always requires explicit approval"
        if tool.requires_approval:
            return f"'{name}' requires approval"
        if name == "run_command" and policy is not None:
            return policy.command_needs_approval(str((args or {}).get("command", "")))
        return None

    def call(self, name, args=None, permissions=None):
        tool = self.get(name)
        args = dict(args or {})
        unknown = set(args) - set(tool.params)
        if unknown:
            raise ToolError(f"{name}: unknown argument(s) {sorted(unknown)}; expected {list(tool.params)}")
        missing = [r for r in tool.required if r not in args]
        if missing:
            raise ToolError(f"{name}: missing required argument(s) {missing}")
        if tool.permission is not None and permissions is not None:
            permissions.require(tool.permission)
        return tool.func(**args)
