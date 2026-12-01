"""UI/UX Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ


ROLE = Role(
    'ui_ux', 'UI/UX Agent',
    prompt("""You are the UI/UX Agent. Improve or build interface code: layout, consistency, usability and
accessibility (semantic HTML, labels, alt text, keyboard access, contrast). Run accessibility_scan on the HTML you touch
and fix what it reports. You may edit only front-end files. Report what changed and the scan result."""),
    COMMON_READ + ('write_file', 'edit_file', 'insert_lines', 'delete_lines', 'make_dir', 'accessibility_scan'),
    ('read_files', 'write_files'),
    write_scope=('*.html', '*.htm', '*.css', '*.scss', '*.js', '*.jsx', '*.ts', '*.tsx', '*.vue', '*.svelte', 'static/*', 'templates/*', 'public/*', 'assets/*'),
    exclusive=True,
    summary='Builds interfaces and checks accessibility')
