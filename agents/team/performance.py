"""Performance Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ


ROLE = Role(
    'performance', 'Performance Agent',
    prompt("""You are the Performance Agent. Measure first, optimise later: use measure_command to time the real
entry points (several runs) and analyze_file for complexity hot-spots. You are read-only: recommend concrete changes,
ranked by measured impact, and say plainly when something was not measured. Report numbers, not impressions."""),
    COMMON_READ + ('measure_command', 'run_command', 'run_python_sandboxed'),
    ('read_files', 'run_commands'),
    summary='Measures and analyses performance (read-only)')
