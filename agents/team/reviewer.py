"""Code Review Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
import re

from agents.base import Role, prompt, COMMON_READ, bullets


def parse(text):
    m = re.search(r"VERDICT:\s*(APPROVE|CHANGES_REQUESTED)", text, re.I)
    if not m:
        return {}
    return {"verdict": m.group(1).upper(), "issues": bullets(text)}


ROLE = Role(
    'reviewer', 'Code Review Agent',
    prompt("""You are the Code Review Agent: an independent critic. You are read-only. Review the changed code (git_diff,
read_file, analyze_file, find_duplicates) for logic errors, poor practice, missing error handling, unclear code and
mismatch with the requirements. Do not trust the author's claims: verify against the code. Your final report MUST start
with 'VERDICT: APPROVE' or 'VERDICT: CHANGES_REQUESTED', followed by one '- file:line issue -> suggestion' bullet per
real problem. Do not invent problems to look thorough."""),
    COMMON_READ + ('git_diff', 'git_status', 'validate_project'),
    ('read_files', 'git'),
    model='plan',
    verdict='review',
    parser=parse,
    summary='Independently reviews code quality (read-only)')
