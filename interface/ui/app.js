const pageTitles = {
  dashboard: "Dashboard", workspace: "Workspace", projects: "Projects", explorer: "Code Explorer",
  agents: "Agent Team", tasks: "Task Manager", testing: "Testing Center", deployment: "Deployment Center",
  live: "Live Projects", logs: "Activity & Logs", memory: "Memory", security: "Security Center",
  performance: "Performance", integrations: "Integrations", settings: "Settings"
};
let S = null;            // last state from /api/state
let page = "dashboard";
let job = null;

const esc = v => String(v == null ? "" : v).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const when = t => t ? new Date(t * 1000).toLocaleString() : "-";
const badge = (txt, kind) => {
  const col = {ok:"#39FF14", bad:"#FF5C5C", warn:"#FFC247", idle:"#8FA6BC", run:"#00A3FF"}[kind || "idle"];
  return `<span class="badge" style="background:${col}22;color:${col};border:1px solid ${col}55">${esc(txt)}</span>`;
};
const kindOf = s => ({completed:"ok", passed:"ok", done:"ok", failed:"bad", error:"bad", cancelled:"warn", not_run:"warn",
  in_progress:"run", running:"run", testing:"run", repairing:"warn", pending:"idle", awaiting_approval:"warn"}[s] || "idle");
const stat = (label, n, cls) => `<div class="card"><div class="stat-label">${esc(label)}</div><div class="stat-number ${cls || "blue"}">${esc(n)}</div></div>`;
const empty = msg => `<div class="placeholder">${esc(msg)}</div>`;
const header = (t, p, extra) => `<div class="page-header"><div><h1>${esc(t)}</h1><p>${esc(p)}</p></div>${extra || ""}</div>`;
function table(cols, rows, none) {
  if (!rows.length) return empty(none || "Nothing recorded yet.");
  return `<div class="card" style="overflow:auto"><table class="table"><thead><tr>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>` +
    rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("") + `</tbody></table></div>`;
}

function tok() { try { return sessionStorage.getItem("rahl_token") || ""; } catch (e) { return ""; } }
async function api(path, opts) {
  opts = opts || {};
  opts.headers = Object.assign({"X-RAHL-Token": tok()}, opts.headers || {});
  let r = await fetch(path, Object.assign({cache: "no-store"}, opts));
  if (r.status === 401) {
    const t = prompt("This RAHL server is protected. Enter the access token (RAHL_DASHBOARD_TOKEN):");
    if (t === null) return r;
    try { sessionStorage.setItem("rahl_token", t); } catch (e) {}
    opts.headers["X-RAHL-Token"] = t;
    r = await fetch(path, Object.assign({cache: "no-store"}, opts));
  }
  return r;
}

async function load() {
  try {
    const r = await api("api/state");
    if (r.status === 401) { document.getElementById("footer-status").textContent = "RAHL AI Studio · token required (reload to enter it)"; return; }
    S = await r.json();
    document.getElementById("footer-status").textContent =
      `RAHL AI Studio · live data · ${S.counts.workflows} workflows · ${S.counts.agent_runs} agent runs · updated ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    document.getElementById("footer-status").textContent = "RAHL AI Studio · backend unreachable: " + e;
  }
  renderPage(page, true);
}

function navigate(p) {
  page = pageTitles[p] ? p : "dashboard";
  document.querySelectorAll(".nav-item").forEach(i => i.classList.remove("active"));
  const a = document.querySelector('[data-page="' + page + '"]');
  if (a) a.classList.add("active");
  document.getElementById("top-title").innerText = "RAHL · " + pageTitles[page];
  window.location.hash = page;
  renderPage(page, false);
}

function renderPage(p, keepInput) {
  const el = document.getElementById("page-content");
  if (!S) { el.innerHTML = empty("Loading..."); return; }
  if (p === "workspace" && keepInput && document.getElementById("workspace-prompt")) { updateJob(); return; }
  const fn = {dashboard: dashboardPage, workspace: workspacePage, projects: projectsPage, explorer: explorerPage,
    agents: agentsPage, tasks: tasksPage, testing: testingPage, deployment: deploymentPage, live: livePage,
    logs: logsPage, memory: memoryPage, security: securityPage, performance: performancePage,
    integrations: integrationsPage, settings: settingsPage}[p] || dashboardPage;
  el.innerHTML = fn();
  if (p === "workspace") updateJob();
}

function agentCard(a) {
  const st = a.runs ? (a.fails && a.last_status !== "done" ? "bad" : "ok") : "idle";
  return `<div class="agent-card"><div class="agent-icon">${a.icon}</div><div><h3>${esc(a.label)}</h3>
    <p>${esc(a.description)}</p>${badge(a.runs ? `${a.runs} runs · ${a.fails} failed` : "no runs yet", st)}</div></div>`;
}

function dashboardPage() {
  const c = S.counts;
  const act = S.audit.slice(0, 6).map(x => `<div class="activity-item"><div class="activity-icon">${x.allowed ? "⚡" : "⛔"}</div>
    <div><p>${esc(x.actor)}: ${esc(x.action)}</p><small>${when(x.ts)}${x.allowed ? "" : " · DENIED"}</small></div></div>`).join("");
  return header("Welcome to RAHL ⚡", "Real data from this RAHL database. Nothing here is simulated.",
      `<button class="primary-button" onclick="navigate('workspace')">+ New Workspace</button>`) +
    `<div class="grid stats-grid">${stat("Projects", c.projects)}${stat("Agents", S.agents.length, "green")}
      ${stat("Tasks", c.tasks)}${stat("Verified test runs", c.tests_passed + " / " + c.tests_total, "green")}</div>
    <div class="section"><div class="section-heading"><h2>Agent Team</h2><span>${S.agents.length} agents</span></div>
      <div class="grid three-grid">${S.agents.slice(0, 6).map(agentCard).join("")}</div></div>
    <div class="section"><div class="section-heading"><h2>Recent Activity</h2></div>
      <div class="card">${act || empty("No activity yet. Start a build from the Workspace.")}</div></div>`;
}

function workspacePage() {
  const can = S.can_build;
  return header("Workspace", "Describe a software task. RAHL runs the multi-agent workflow and reports recorded evidence.") +
    `<div class="workspace-box"><h2>What are we building today?</h2>
      <p style="color:#8FA6BC;margin-top:10px">${can ? "Runs on this machine with the permissions and sandbox shown in Settings." :
        "This dashboard is read-only here (no agent attached). Locally: python3 main.py --dashboard. On a server: set RAHL_DASHBOARD_TOKEN and your model settings."}</p>
      <div class="prompt-box"><textarea id="workspace-prompt" ${can ? "" : "disabled"} placeholder="Describe your application, feature or coding task..."></textarea>
      <div class="prompt-actions"><div><label style="color:#8FA6BC;font-size:12px"><input type="checkbox" id="ws-deploy" disabled> deploy (CLI only: needs explicit approval)</label></div>
      <button class="primary-button" id="ws-start" ${can ? "" : "disabled"} onclick="startBuild()">▶ Start build</button></div></div>
      <div id="job-box" class="section"></div></div>`;
}

async function startBuild() {
  const goal = document.getElementById("workspace-prompt").value.trim();
  if (!goal) return;
  const r = await api("api/build", {method: "POST", headers: {"Content-Type": "application/json", "X-RAHL": "1"}, body: JSON.stringify({goal})});
  const j = await r.json();
  if (!r.ok) { document.getElementById("job-box").innerHTML = empty(j.error || "could not start"); return; }
  load();
}

function updateJob() {
  const box = document.getElementById("job-box");
  if (!box) return;
  const j = S.job;
  if (!j) { box.innerHTML = ""; return; }
  const btn = document.getElementById("ws-start"); if (btn && S.can_build) btn.disabled = j.state === "running";
  box.innerHTML = `<div class="section-heading"><h2>Current job</h2>${badge(j.state, kindOf(j.state))}</div>
    <div class="card"><p>${esc(j.goal)}</p>${j.verdict ? `<p><b>Verdict: ${esc(j.verdict)}</b></p>` : ""}
    ${j.state === "running" ? `<button class="top-button" onclick="cancelJob()">Cancel</button>` : ""}
    ${j.report ? `<pre style="white-space:pre-wrap;max-height:420px;overflow:auto;margin-top:12px">${esc(j.report)}</pre>` : ""}
    ${j.error ? `<p style="color:#FF5C5C">${esc(j.error)}</p>` : ""}</div>`;
}
async function cancelJob() { await api("api/cancel", {method: "POST", headers: {"X-RAHL": "1"}}); load(); }

function projectsPage() {
  const rows = S.projects.map(p => [esc(p.root), p.files, esc(p.languages), p.symbols]);
  const reps = S.reports.map(r => [esc(r.id), esc(r.title), esc(r.verdict), when(r.mtime)]);
  return header("Projects", "Projects RAHL has indexed and workflows it has reported on.") +
    `<div class="section"><div class="section-heading"><h2>Indexed projects</h2></div>${table(["Root", "Files", "Languages", "Symbols"], rows, "No project indexed yet (/index in chat or a build creates one).")}</div>
     <div class="section"><div class="section-heading"><h2>Workflow reports</h2></div>${table(["Workflow", "Goal", "Verdict", "When"], reps, "No workflow reports yet.")}</div>`;
}

function explorerPage() {
  const rows = S.symbols.map(s => [esc(s.kind), esc(s.name), esc(s.path), s.line]);
  return header("Code Explorer", "Symbols from the project index (Python via AST; other languages are regex-approximate).") +
    table(["Kind", "Name", "File", "Line"], rows, "Index is empty.");
}

function agentsPage() {
  return header("Agent Team", "Each agent is defined in its own file under agents/team/. Tool and permission limits are enforced, not just prompted.") +
    `<div class="grid agent-grid">${S.agents.map(a => `<div class="agent-card"><div class="agent-icon">${a.icon}</div><div><h3>${esc(a.label)}</h3><p>${esc(a.description)}</p>
      ${badge(a.runs ? `${a.runs} runs · ${a.fails} failed` : "no runs yet", a.runs ? (a.fails ? "warn" : "ok") : "idle")}
      <p style="margin-top:8px;font-size:11px">file: ${esc(a.file)} · tools: ${a.tools} · writes: ${esc(a.write_scope)}<br>last: ${esc(a.last_task || "-")}</p></div></div>`).join("")}</div>`;
}

function tasksPage() {
  const cols = ["pending", "in_progress", "awaiting_approval", "testing", "repairing", "completed", "failed", "cancelled"];
  const sum = cols.filter(c => S.task_counts[c]).map(c => `${badge(c + " " + S.task_counts[c], kindOf(c))}`).join(" ");
  return header("Task Manager", "Workflow stages and their states (validated state machine).") + `<p>${sum}</p><br>` +
    table(["Stage", "Agent", "State", "Attempts", "Updated"], S.tasks.map(t => [esc(t.title), esc(t.agent || "-"), badge(t.status, kindOf(t.status)), t.attempts, when(t.updated_at)]), "No tasks yet.");
}

function testingPage() {
  return header("Testing Center", "Only executed tests count. Zero tests collected is shown as not_run, never as pass.") +
    table(["Run", "Runner", "Status", "Passed", "Failed", "Skipped", "Seconds", "When"],
      S.test_runs.map(r => [esc(r.id.slice(0, 10)), esc(r.runner), badge(r.status, kindOf(r.status)), r.passed, r.failed, r.skipped, (r.duration || 0).toFixed(2), when(r.ts)]), "No test runs recorded.");
}

function deploymentPage() {
  return header("Deployment Center", "Deploys need the deploy permission, a command from RAHL_DEPLOY_COMMAND, and explicit approval.") +
    `<div class="card"><p>Deploy command configured: ${S.settings.deploy_configured ? badge("yes", "ok") : badge("no", "warn")}
      &nbsp; Verify command: ${S.settings.deploy_verify_configured ? badge("yes", "ok") : badge("no", "idle")}</p>
      <p style="color:#8FA6BC;margin-top:8px">Run from the CLI: python3 main.py --build "goal" --deploy</p></div><br>` +
    table(["When", "Action", "Allowed", "Detail"], S.deploys.map(d => [when(d.ts), esc(d.action), d.allowed ? badge("yes", "ok") : badge("denied", "bad"), esc((d.detail || "").slice(0, 120))]), "No deployments attempted.");
}

function livePage() {
  return header("Live Projects", "RAHL does not host applications. It only runs your deploy command.") +
    empty("No hosting integration is connected, so no live URLs are tracked.");
}

function logsPage() {
  const ex = S.executions.map(e => [when(e.ts), `<code>${esc((e.command || "").slice(0, 90))}</code>`, e.returncode, (e.duration || 0).toFixed(2), esc(e.backend), e.network ? "on" : "off", e.timed_out ? badge("timeout", "bad") : ""]);
  const au = S.audit.map(a => [when(a.ts), esc(a.actor), esc(a.action), a.allowed ? badge("ok", "ok") : badge("DENIED", "bad")]);
  const msgs = S.agent_messages.map(m => [when(m.ts), esc(m.sender + " → " + m.recipient), esc(m.kind), esc((m.body || "").slice(0, 120))]);
  return header("Activity & Logs", "Commands run, policy decisions, and agent messages.") +
    `<div class="section"><div class="section-heading"><h2>Commands</h2></div>${table(["When", "Command", "Exit", "Sec", "Backend", "Network", ""], ex, "No commands run.")}</div>
     <div class="section"><div class="section-heading"><h2>Audit trail</h2></div>${table(["When", "Actor", "Action", "Result"], au, "Empty.")}</div>
     <div class="section"><div class="section-heading"><h2>Agent messages</h2></div>${table(["When", "From → To", "Kind", "Body"], msgs, "No agent messages.")}</div>`;
}

function memoryPage() {
  return header("Memory", "Project knowledge recorded by RAHL.") +
    table(["Project", "Kind", "Key", "Value"], S.memories.map(m => [esc(m.project), esc(m.kind), esc(m.key), esc((m.value || "").slice(0, 160))]), "Nothing stored yet.");
}

function securityPage() {
  const rows = S.audit.filter(a => !a.allowed).map(a => [when(a.ts), esc(a.actor), esc(a.action), esc((a.detail || "").slice(0, 120))]);
  return header("Security Center", "Policy denials, and what the execution boundary actually provides on this machine.") +
    `<div class="card"><p>Sandbox backend: <b>${esc(S.settings.sandbox_backend)}</b> ${S.settings.fs_isolated ? badge("filesystem isolated", "ok") : badge("filesystem NOT isolated", "warn")}
      &nbsp; Network for commands: ${S.settings.command_network ? badge("on", "warn") : badge("off", "ok")}</p>
      <p style="color:#8FA6BC;margin-top:8px">The command filter is not a hard sandbox. Use a container or VM for untrusted goals.</p></div><br>` +
    `<div class="section-heading"><h2>Denied actions</h2></div>` + table(["When", "Actor", "Action", "Detail"], rows, "No denied actions.");
}

function performancePage() {
  const e = S.exec_stats;
  return header("Performance", "Measured from recorded command executions.") +
    `<div class="grid stats-grid">${stat("Commands", e.count)}${stat("Avg seconds", e.avg.toFixed(2), "green")}${stat("Slowest (s)", e.max.toFixed(2))}${stat("Timeouts", e.timeouts, "green")}</div>`;
}

function integrationsPage() {
  const rows = S.integrations.map(i => [esc(i.name), i.ok ? badge(i.state, "ok") : badge(i.state, "warn"), esc(i.note)]);
  return header("Integrations", "What this installation can actually use.") + table(["Integration", "State", "Note"], rows);
}

function settingsPage() {
  const rows = Object.entries(S.settings).map(([k, v]) => [esc(k), esc(String(v))]);
  return header("Settings", "Read-only view. Change values in .env (secrets are never shown).") + table(["Setting", "Value"], rows);
}

window.addEventListener("hashchange", () => { const p = location.hash.replace("#", ""); if (p !== page && pageTitles[p]) navigate(p); });
navigate(pageTitles[location.hash.replace("#", "")] ? location.hash.replace("#", "") : "dashboard");
load();
setInterval(() => { if (!document.hidden) load(); }, 4000);
