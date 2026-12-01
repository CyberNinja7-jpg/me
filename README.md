# RAHL — autonomous software-engineering agent (stdlib Python, 3.9+)

RAHL plans, writes, runs, tests, repairs, reviews and (with approval) deploys code inside a workspace folder. Work is done by role-restricted agents coordinated by an orchestrator, and **"done" is decided by recorded evidence, not by what a model says.**

## Quick start
    python3 main.py --demo                 # scripted single-agent demo (no API key)
    python3 main.py --demo-build           # scripted multi-agent build/test/repair/review demo
    python3 main.py "task"                 # interactive/one-shot with a real model (set RAHL_API_KEY in .env)
    python3 main.py --build "goal"         # full multi-agent workflow
    python3 main.py --deploy               # gated deploy (needs RAHL_DEPLOY_COMMAND + approval)
    python3 main.py --dashboard            # RAHL Studio web UI on http://127.0.0.1:8765 (live data, can start builds)
    python3 main.py --desktop
    python3 -W error::ResourceWarning -m unittest discover -s tests -t .   # 100 tests

Chat commands: /build /deploy /resume /agents /index (and the existing ones).

## How a build runs
analyze → plan → build → verify → repair → review_fix → finalize. Agents: architect, coder, debugger, tester, security, researcher, reviewer, UI/UX, performance, memory. They talk only through the coordinator (message bus), run in parallel when the task DAG allows, but never two editors at once. Failures are retried, then reassigned (coder↔debugger). Checkpoints in SQLite allow pause / resume / cancel / crash recovery.

## RAHL Studio (web dashboard)
`interface/ui/` holds the UI (15 pages: Dashboard, Workspace, Projects, Code Explorer, Agent Team, Tasks, Testing Center, Deployment, Logs, Memory, Security, Performance, Integrations, Settings). Every page reads `/api/state`, which is built from the real database: workflows, agent runs, task states, recorded test runs, audit trail, executed commands, index, memories. Nothing is simulated.
- `python3 main.py --dashboard` attaches an agent, so the Workspace page can start and cancel a multi-agent build. Loopback only; POSTs need an `X-RAHL` header.
- `api/index.py` + `vercel.json` serve the same UI read-only as a serverless function (no agent, no builds, and the database is empty on a fresh instance). That deployment path is untested.
- Live Projects and hosting are not connected: RAHL only runs your deploy command.

## Evidence rules
- Tests count only when actually executed (pytest/unittest/go/npm). Zero tests = `not_run`, never pass.
- Tester claims without a recorded run, and coder/debugger "completions" with no file change, are rejected.
- Code changed after a review/security audit → that stage is repeated; if it can't complete it is reported as stale, and the verdict is not plain COMPLETE.
- Deploy: command from `RAHL_DEPLOY_COMMAND` only, needs the `deploy` permission AND explicit approval (auto-approve never covers it); incomplete work is never deployed.

## Safety model — read this
Commands run with a scrubbed environment, rlimits, timeouts, secret-file protection and a policy filter. The filter is regex/tokenizer based and is **not a hard sandbox**. Isolation backends: `bwrap` (isolates filesystem + network), `namespace` (network only), `rlimit` (limits only). **Use a container/VM for untrusted goals.**

## Honest limits
- Tested only with scripted models; no real-model run was possible in the build environment.
- Filesystem isolation needs bubblewrap (was not available when tested).
- Non-Python parsing is regex-approximate (no tree-sitter). Index retrieval gives compact context but ranked slightly below plain grep on a small 16-query benchmark.
- NOT implemented: browser, Android and desktop UI automation (needs Playwright/ADB; not testable here). Accessibility checks are static HTML only.
- Research stage is skipped without network permission.

## Layout
main.py · api/ (serverless dashboard entry) · interface/ui/ (web UI) · config/ · core/ (orchestrator, workflow, task_manager, checkpoint, loop_guard) · agents/ (base, bus, roles = registry only, specialist, coordinator, memory_agent; team/ = one file per agent: architect, coder, debugger, tester, security, research, reviewer, ui_ux, performance, memory) · brain/ · coding/ (parsers, project_index) · execution/ · debugging/ · testing/ (test_lab, accessibility, runner, generator) · memory/ · tools/ · research/ · interface/ · security/ · storage/ · plugins/ · workspace/ · tests/
