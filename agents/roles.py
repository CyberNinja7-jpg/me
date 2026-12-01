"""Registry of the ten agents. Each agent is defined in its own file under agents/team/;
this module only collects them. Shared types live in agents/base.py."""
from agents.base import COMMON_READ, CONTRACT, EDIT_TOOLS, Role          # re-exported for convenience
from agents.team import architect, coder, debugger, memory, performance, research, reviewer, security, tester, ui_ux

ROLES = {m.ROLE.name: m.ROLE for m in (architect, coder, debugger, tester, security, research, reviewer, ui_ux,
                                      performance, memory)}
ROLE_NAMES = tuple(ROLES)
FALLBACKS = {"coder": "debugger", "debugger": "coder"}     # who takes over after repeated failure
