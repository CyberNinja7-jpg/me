"""RAHL entry point.

Examples:
  python3 main.py                         interactive chat
  python3 main.py "build a todo CLI"      run one goal and exit
  python3 main.py --demo                  offline demo with a scripted mock model
  python3 main.py --dashboard             status web page on http://127.0.0.1:8765
  python3 main.py --desktop               small desktop window
"""
import argparse
import os
import sys

from brain.response_engine import MockProvider, build_provider
from config import settings
from core.agent import Agent
from interface.chat_interface import ChatInterface
from interface.dashboard import Dashboard
from storage.database import Database

DEMO_SCRIPT = [
    {"steps": ["Write hello.py", "Run it and check the output"]},
    {"thought": "Create the script", "tool": "write_file",
     "args": {"path": "hello.py", "content": "print('Hello from RAHL')\n"}},
    {"thought": "Step done", "tool": "complete_step", "args": {"note": "hello.py written"}},
    {"thought": "Run it", "tool": "run_command", "args": {"command": "python3 hello.py"}},
    {"thought": "Step done", "tool": "complete_step", "args": {"note": "output verified"}},
    {"thought": "Finished", "final": "Created hello.py and ran it; it printed 'Hello from RAHL'."},
]


def _role_responder():
    """Scripted models for the offline multi-agent demo (a real run uses a real model instead)."""
    import re
    import threading
    lock = threading.Lock()
    code = "def add(a, b):\n    return a - b\n"          # deliberately buggy: the debugger must fix it
    test = ("import unittest\nfrom calc import add\n\n\nclass TestAdd(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
    script = {
        "architect": [{"final": "PLAN:\n1. write calc.py with add()\n2. test it\nTECH: python stdlib\nRISKS: none"}],
        "coder": [{"tool": "write_file", "args": {"path": "calc.py", "content": code}}, {"final": "created calc.py"}],
        "tester": [{"tool": "write_file", "args": {"path": "tests/test_calc.py", "content": test}},
                   {"tool": "run_tests", "args": {"path": "tests"}}, {"final": "wrote a test and ran it"}],
        "debugger": [{"tool": "edit_file", "args": {"path": "calc.py", "old": "a - b", "new": "a + b"}},
                     {"final": "root cause: add() subtracted; changed to addition"}],
        "reviewer": [{"final": "VERDICT: APPROVE"}] * 2,
        "security": [{"final": "RISK: NONE"}] * 2,
    }

    def responder(system, messages):
        m = re.search(r"\(role '(\w+)'\)", system or "")
        with lock:
            q = script.get(m.group(1) if m else "", [])
            return q.pop(0) if q else {"final": "nothing more to do"}
    return responder


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="rahl", description="RAHL autonomous coding agent")
    p.add_argument("goal", nargs="*", help="goal to run (omit for interactive chat)")
    p.add_argument("--provider", help="anthropic | openai | mock (default from .env)")
    p.add_argument("--model", help="model name (default from .env)")
    p.add_argument("--workspace", help="workspace directory")
    p.add_argument("--permissions", choices=["readonly", "standard", "full"], help="permission preset")
    p.add_argument("--no-plan", action="store_true", help="skip the planning step")
    p.add_argument("--quiet", action="store_true", help="do not print each tool call")
    p.add_argument("--build", action="store_true", help="run the goal through the multi-agent workflow")
    p.add_argument("--deploy", action="store_true", help="with --build: deploy at the end if configured and approved")
    p.add_argument("--demo", action="store_true", help="offline demo using a scripted mock model")
    p.add_argument("--demo-build", action="store_true", help="offline demo of the multi-agent workflow (scripted models, real tests)")
    p.add_argument("--dashboard", action="store_true", help="serve the status dashboard")
    p.add_argument("--desktop", action="store_true", help="open the desktop window")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1", help="dashboard bind address (non-loopback forces read-only)")
    p.add_argument("--read-only", action="store_true", help="dashboard: show data only, never start builds")
    return p.parse_args(argv)


def build_agent(args):
    if args.demo_build:
        return Agent(provider=MockProvider(responder=_role_responder()), workspace=args.workspace, preset="standard",
                     plan=False, db=Database(":memory:"))
    if args.demo:
        return Agent(provider=MockProvider(list(DEMO_SCRIPT)), workspace=args.workspace,
                     preset="standard", plan=True, db=Database(":memory:"))
    if args.model:
        settings.MODEL_NAME = args.model
    provider = build_provider(args.provider)
    return Agent(provider=provider, workspace=args.workspace, preset=args.permissions,
                 plan=not args.no_plan)


def main(argv=None):
    args = parse_args(argv)
    agent = build_agent(args) if not args.dashboard else None
    if args.dashboard:
        # An agent can run commands, so it is attached only on loopback. A public host (e.g. Render) is read-only.
        public = args.host not in ("127.0.0.1", "localhost", "::1")
        token = os.getenv("RAHL_DASHBOARD_TOKEN", "")
        if args.read_only or (public and len(token) < 12):
            if public and not args.read_only:
                print("Public host without RAHL_DASHBOARD_TOKEN (12+ characters): dashboard is READ-ONLY.")
            Dashboard(Database()).serve(port=args.port, host=args.host)
            return 0
        if public:
            settings.AUTO_APPROVE = False
            print("Public host with token: builds enabled. Commands run on THIS server.")
        try:
            agent = build_agent(args)
        except Exception as e:
            print(f"Dashboard is read-only (no agent: {e})")
        Dashboard(agent.db if agent else Database(), agent=agent, token=token if public else None).serve(port=args.port, host=args.host)
        return 0
    if args.desktop:
        from interface.desktop import DesktopApp
        DesktopApp(agent).run()
        return 0
    chat = ChatInterface(agent, verbose=not args.quiet)
    if args.demo_build:
        r = agent.build("write calc.py with an add(a, b) function and test it")
        print(f"\n{r.verdict}  (report: {r.report_path})\n\n{r.report}")
        return 0 if r.success else 1
    if args.build and args.goal:
        r = agent.build(" ".join(args.goal), deploy=args.deploy)
        print(f"\n{r.verdict}  (report: {r.report_path})\n\n{r.report}")
        return 0 if r.success else 1
    if args.goal or args.demo:
        goal = " ".join(args.goal) or "Create hello.py that prints a greeting, then run it"
        text, _ = chat.handle(goal)
        print(text)
        return 0
    if not settings.API_KEY and args.provider in (None, "anthropic") and settings.PROVIDER == "anthropic":
        print("Note: no API key found. Add RAHL_API_KEY=... to .env, or try: python3 main.py --demo")
    chat.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
