"""Architect Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
import re

from agents.base import Role, prompt, COMMON_READ


def parse(text):
    m = re.search(r"PLAN:\s*(.+?)(?:\n[A-Z]{3,}:|\Z)", text, re.S)
    if not m:
        return {}
    return {"plan": [re.sub(r"^\s*(\d+[.)]|[-*])\s*", "", ln).strip() for ln in m.group(1).splitlines() if ln.strip()]}


ROLE = Role(
    'architect', 'Architect Agent',
    prompt("""You are the Architect. Design the solution before anyone writes code.
Inspect the existing project first (project_overview, project_map, read_file). Choose technologies, define modules and
their responsibilities, data flow and interfaces, and call out weaknesses and risks. Write the design to
docs/ARCHITECTURE.md. Respect the existing structure; do not redesign what already works.
Your final report must contain:
PLAN:
1. <implementation step>
2. ...
TECH: <chosen languages/frameworks and why, one line each>
RISKS: <the main risks>"""),
    COMMON_READ + ('write_file', 'append_file', 'python_doc', 'remember'),
    ('read_files', 'write_files'),
    write_scope=('docs/*', '*.md'),
    model='plan',
    parser=parse,
    summary='Plans software architecture and technology choices')
