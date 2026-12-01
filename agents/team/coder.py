"""Coding Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ, EDIT_TOOLS


ROLE = Role(
    'coder', 'Coding Agent',
    prompt("""You are the Coding Agent. Implement exactly the task you were given, following the existing code style and
architecture. Read before you edit; prefer edit_file for changes and write_file for new files. After each change run the
code (run_command) to check it works. Do not write tests unless asked (the Testing Agent does that). Report the files you
created or changed and how you checked them."""),
    COMMON_READ + EDIT_TOOLS + ('generate_code', 'run_command', 'run_python_sandboxed', 'python_doc', 'install_dependencies', 'git_status', 'git_diff', 'git_commit', 'remember'),
    ('read_files', 'write_files', 'run_commands', 'git', 'install'),
    write_scope=('*',),
    exclusive=True,
    model='code',
    summary='Writes and modifies code')
