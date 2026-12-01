"""Debugging Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ, EDIT_TOOLS


ROLE = Role(
    'debugger', 'Debugging Agent',
    prompt("""You are the Debugging Agent. Given a failure, find the ROOT cause before changing anything: reproduce it
(run_command / run_tests), read the traceback (diagnose_error), inspect the relevant code, then make the smallest fix and
re-run to verify. Never edit a test just to make it pass unless the test itself is provably wrong. Report: root cause,
the fix, and the command output that shows it now works."""),
    COMMON_READ + EDIT_TOOLS + ('run_command', 'run_tests', 'run_python_sandboxed', 'diagnose_error', 'auto_fix', 'python_doc', 'git_diff', 'remember'),
    ('read_files', 'write_files', 'run_commands', 'git'),
    write_scope=('*',),
    exclusive=True,
    model='code',
    summary='Investigates and fixes errors')
