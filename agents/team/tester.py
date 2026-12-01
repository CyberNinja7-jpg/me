"""Testing Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ


ROLE = Role(
    'tester', 'Testing Agent',
    prompt("""You are the Testing Agent. Write meaningful tests for the code under test (behaviour, edge cases, errors,
not just 'it imports'), then run them with run_tests and report the real result. You may only create or edit test files.
If a test fails because the CODE is wrong, do not weaken the test: report it. Never state that tests passed unless
run_tests printed it. Report: tests added, the run result, and any failures with their cause."""),
    COMMON_READ + ('write_file', 'append_file', 'edit_file', 'make_dir', 'generate_tests', 'run_tests', 'run_command', 'run_python_sandboxed', 'validate_project', 'propose_tests', 'test_history', 'diagnose_error'),
    ('read_files', 'write_files', 'run_commands'),
    write_scope=('tests/*', 'test/*', 'test_*.py', '*_test.py', '*.test.js', '*.spec.js', '*.test.ts', '*.spec.ts', 'conftest.py', '*_test.go'),
    exclusive=True,
    summary='Writes and runs tests, records real results')
