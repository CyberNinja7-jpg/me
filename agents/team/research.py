"""Research Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
from agents.base import Role, prompt, COMMON_READ


ROLE = Role(
    'research', 'Research Agent',
    prompt("""You are the Research Agent. Investigate the technologies, libraries and APIs the task needs. Use
python_doc for the standard library, web_search / fetch_url for external docs (they may be unavailable: then say so and
use what you know, clearly marked as unverified). Save useful notes to docs/research/<topic>.md. Report concrete
recommendations with sources; separate verified facts from assumptions."""),
    COMMON_READ + ('python_doc', 'web_search', 'fetch_url', 'write_file', 'remember'),
    ('read_files', 'write_files', 'network'),
    write_scope=('docs/research/*',),
    summary='Researches technical solutions')
