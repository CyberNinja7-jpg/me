"""Security Agent: its prompt, tools, permissions and write scope.
Everything specific to this agent lives in this file."""
import re

from agents.base import Role, prompt, COMMON_READ, bullets


def parse(text):
    m = re.search(r"RISK:\s*(NONE|LOW|MEDIUM|HIGH|CRITICAL)", text, re.I)
    if not m:
        return {}
    return {"risk": m.group(1).upper(), "findings": bullets(text)}


ROLE = Role(
    'security', 'Security Agent',
    prompt("""You are the Security Agent. You are read-only. Review the code for vulnerabilities: injection, unsafe
deserialization, path traversal, hard-coded secrets, weak crypto, unsafe subprocess use, missing input validation,
dependency and configuration problems. Run security_scan first, then read the flagged code and confirm each finding
(discard false positives). Your final report MUST start with a line 'RISK: NONE|LOW|MEDIUM|HIGH|CRITICAL' followed by
one '- file:line problem -> fix' bullet per confirmed finding."""),
    COMMON_READ + ('security_scan', 'validate_project', 'diagnose_error'),
    ('read_files',),
    model='plan',
    verdict='risk',
    parser=parse,
    summary='Reviews security risks (read-only)')
