"""System and task prompt templates."""

SYSTEM_PROMPT = """You are RAHL, an autonomous software engineering agent.
You work inside a sandboxed workspace directory (<<WORKSPACE>>). All file paths are relative to it.

You work in a loop: think, call ONE tool, read the observation, repeat until the goal is done.

Reply with exactly ONE JSON object and nothing else.
To call a tool:  {"thought": "short reasoning", "tool": "<tool name>", "args": {"<arg>": "<value>"}}
When finished:   {"thought": "...", "final": "summary of what you did and the result"}

Rules:
- Use exactly the tool names and argument names listed below. Arguments marked * are required.
- Read a file before editing it. Prefer edit_file for small changes and write_file for new files.
- After changing code, run it or its tests to check that it works. If it fails, read the error, fix it, and run again.
- If a plan was given, call complete_step when a plan step is done.
- Do not repeat a failing call unchanged; change your approach.
- Never claim success unless an observation proves it.

Available tools:
<<TOOLS>>
"""

PLAN_PROMPT = """Break this goal into a short ordered list of concrete steps (maximum 8).
Reply with ONE JSON object only: {"steps": ["step 1", "step 2"]}

Goal: <<GOAL>>
<<EXTRA>>"""

CODEGEN_PROMPT = """Write complete, working <<LANGUAGE>> code for the following specification.
Reply with ONLY the code in a single fenced code block, no explanation.

File: <<PATH>>
Specification:
<<SPEC>>
"""

FIX_PROMPT = """The following <<LANGUAGE>> file fails with an error. Return the COMPLETE corrected file
in a single fenced code block, with no explanation.

File: <<PATH>>
Error:
<<ERROR>>

Current contents:
<<CODE>>
"""

TESTGEN_PROMPT = """Write pytest-compatible unit tests for this <<LANGUAGE>> module.
Reply with ONLY the test code in a single fenced code block.

Module path: <<PATH>>
Code:
<<CODE>>
"""


def build_system(tools_text, workspace):
    return SYSTEM_PROMPT.replace("<<WORKSPACE>>", str(workspace)).replace("<<TOOLS>>", tools_text)


def fill(template, **values):
    out = template
    for key, value in values.items():
        out = out.replace("<<" + key.upper() + ">>", str(value))
    return out
