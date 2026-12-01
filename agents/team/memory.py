"""Memory Agent: deterministic, no model calls.
Everything specific to this agent lives in this file."""
from agents.base import Role


ROLE = Role(
    'memory', 'Memory Agent',
    'Maintains project context from the message bus. Not model-driven.',
    (),
    (),
    uses_model=False,
    summary='Organizes project knowledge (no model calls)')
