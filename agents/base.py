"""Shared building blocks for every agent definition. Nothing agent-specific lives here."""
from dataclasses import dataclass
from typing import Callable, Optional

COMMON_READ = ("read_file", "list_dir", "search_code", "find_symbol", "analyze_file", "project_map", "recall",
               "project_overview", "index_search", "retrieve_context", "import_graph", "find_duplicates", "dead_code",
               "git_history")
EDIT_TOOLS = ("write_file", "append_file", "edit_file", "insert_lines", "delete_lines", "undo_edit",
              "make_dir", "delete_file")

CONTRACT = """
Work rules:
- Use only the tools you were given. Do not claim anything you did not observe a tool output prove.
- Report test or build outcomes only if a tool you ran printed them. If you did not run it, say "not run".
- You may talk to other agents only through post_message / request_analysis; the orchestrator relays them.
- Finish with {"final": "..."} as soon as your task is done. Keep the final report factual and short.
"""


@dataclass(frozen=True)
class Role:
    """What an agent is allowed to do. Powers are enforced by tool filtering, permission intersection and a
    write scope, not just by the prompt."""
    name: str
    title: str
    prompt: str
    tools: tuple
    permissions: tuple
    write_scope: tuple = ()          # glob patterns; ("*",) = anywhere in the workspace; () = read-only
    exclusive: bool = False          # at most one exclusive agent may run at a time (they edit shared files)
    max_steps: int = 0               # 0 = RAHL_AGENT_MAX_STEPS
    model: str = "default"           # which router kind to use (default/plan/code/fast)
    uses_model: bool = True
    verdict: str = ""                # "", "review" or "risk": the contract the final report must follow
    summary: str = ""               # one line shown in the dashboard
    parser: Optional[Callable] = None  # this agent's own report parser (set in its own file)

    def parse(self, text):
        """Extract the structured verdict from a final report, using this agent's own parser."""
        return self.parser(text) if self.parser else {}


def prompt(body):
    return body.strip() + "\n" + CONTRACT


def bullets(text):
    import re
    return [ln.strip("-* ").strip() for ln in text.splitlines() if re.match(r"^\s*[-*\d]", ln) and len(ln.strip()) > 3]
