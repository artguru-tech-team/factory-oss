// Team: the five agents, what each is doing right now, the live work feed, the Analyst's watch list,
// the schedule and the run history.
import { useContext, useState } from "../vendor/hooks.module.js";
import { html, api, ago, fmtDate, fmtTime, duration, cap, Md } from "../lib.js";
import { Ctx, Icon, Avatar, Empty, agentName } from "../components.js";
import { poseSrc, agentSrc } from "../shell.js";
import { Topbar } from "./inbox.js";
import { untilText } from "../shell.js";

// Stop one run that's going: the agent stops at its next step (gtm/control.py).
export function StopRun({ run, label = "Stop" }) {
  const { act } = useContext(Ctx);
  const stop = () => {
    if (!confirm(`Stop this ${run.task || run.job + " run"}? The agent stops at its next step and puts its task back to To do.`)) return;
    act(() => api(`/api/runs/${run.id}/stop`, { method: "POST", body: {} }), "Stopped").catch(() => {});
  };
  return html`<button class="btn ghost stop-btn" onClick=${stop} title="Stop this run"><${Icon} name="x" size=${13}/>${label}</button>`;
}
import { RunButton } from "./misc.js";

const JOB_LABEL = { daily: "Daily run", work: "Work run", weekly: "Weekly review", watch: "Watch run" };

function when(s, job, c) {
  if (job === "chase") return c ? `picks at ${c.morning}, chases every ${c.chaseEveryHours} h, scores at ${c.evening}` : "";
  if (job === "triage") return "checks new Your-move tasks every few hours";
  if (!s) return "";
  return {
    daily: `daily at ${s.daily}`,
    weekly: `${cap(s.weekly.day)} at ${s.weekly.time}`,
    watch: `mornings at ${s.watch} when the numbers move`,
    work: `at ${(s.workTimes || []).join(", ")}${s.wake ? " and a minute after your replies" : ""}`,
  }[job] || job;
}

function AgentCard({ a, schedule }) {
  const { go, data, act } = useContext(Ctx);
  const off = ((data.control || {}).off || {})[a.id];
  const flip = on => act(() => api("/api/control/agent", { method: "POST", body: { agent: a.id, on } }),
    on ? `${a.name} is back on` : `${a.name} switched off`).catch(() => {});
  return html`<div class=${"agent-card" + (a.working ? " working" : "") + (off ? " off" : "")}>
    <div class="agent-top">
      <img class="agent-pose" src=${agentSrc(a.id)} onError=${e => { e.target.onerror = null; e.target.src = poseSrc(a.id, true); }} alt="" title=${a.working ? "Working" : "Resting"}/>
      <div style="min-width:0"><div class="agent-name">${a.name}</div><div class="agent-role">${a.role}</div></div>
      <button class=${"ag-sw" + (off ? "" : " on")} role="switch" aria-checked=${!off} aria-label=${`${a.name} on`} onClick=${() => flip(!!off)}
        title=${off ? `Switch ${a.name} back on` : `Switch ${a.name} off: its runs don't start, shared runs skip its part`}><i></i></button>
    </div>
    ${off && html`<div class="agent-off-note">Switched off ${untilText(off.until)}</div>`}
    <div class=${"agent-status" + (a.working ? " on" : "")}>
      ${a.working ? html`<span class="live-dot"></span><span>${a.step || "Starting…"}</span>`
        : html`<span>Idle${a.lastActiveAt ? ` · last active ${ago(a.lastActiveAt)}` : " · not started yet"}</span>`}
    </div>
    <p class="agent-does">${a.does}</p>
    <div class="agent-foot">
      <span title="Activity in the last 7 days">${a.actionsThisWeek} actions this week</span>
      ${a.openTasks ? html`<button class="chip accent" onClick=${() => go({ view: "tasks" })}>${a.openTasks} open task${a.openTasks > 1 ? "s" : ""}</button>` : null}
    </div>
    <div class="agent-when"><${Icon} name="calendar" size=${12}/>${a.jobs.map(j => when(schedule, j, data.chaser)).join(" · ")}</div>
  </div>`;
}

function NowCard() {
  const { data, openTask } = useContext(Ctx);
  const run = data.runs.find(r => r.status === "running");
  if (!run) return null;
  const steps = data.steps.filter(s => s.runId === run.id).slice(0, 8);
  const who = run.agent ? agentName(data.team, run.agent) : "An agent";
  const byKey = k => data.tasks.find(t => t.key === k);
  return html`<section class="now-card" aria-live="polite">
    <div class="now-head"><span class="live-dot"></span><b>${who}</b> is on ${run.task ? run.task : "the " + (JOB_LABEL[run.job] || run.job).toLowerCase()} · started ${ago(run.startedAt)}
      <span class="spacer" style="flex:1"></span><${StopRun} run=${run}/></div>
    ${steps.length ? html`<ol class="now-steps">${steps.map((s, i) => html`<li class=${i === 0 ? "cur" : ""}>
        <${Avatar} who=${s.agent || "agent"} size=${16}/><span>${s.text}</span>
        ${s.entityKey && byKey(s.entityKey) ? html`<button class="ref" onClick=${() => openTask(byKey(s.entityKey).id)}>${s.entityKey}</button>` : s.entityKey ? html`<span class="mono muted">${s.entityKey}</span>` : null}
        <time>${fmtTime(s.createdAt)}</time></li>`)}</ol>`
      : html`<div class="muted">Getting started…</div>`}
  </section>`;
}

function Watching() {
  const { data, act, prodById } = useContext(Ctx);
  const open = data.alerts.filter(a => a.status === "open");
  const done = data.alerts.filter(a => a.status !== "open").slice(0, 6);
  const tone = { jump: "green", first: "green", drop: "red", source: "amber", goal: "amber" };
  const label = { jump: "Up", first: "New", drop: "Down", source: "Data", goal: "Goal" };
  const dismiss = a => act(() => api(`/api/alerts/${a.id}/dismiss`, { method: "POST", body: {} }), "Dismissed").catch(() => {});
  const row = (a, closed) => html`<li class=${"alert" + (closed ? " closed" : "")}>
    <span class=${"chip " + (tone[a.kind] || "")}>${label[a.kind] || a.kind}</span>
    <div><div>${a.text.replace(/^[^:]+:\s*/, "")}</div>
      <div class="sub">${(prodById[a.productId] || {}).name || a.productId} · ${ago(a.createdAt)}${closed ? html` · ${a.status === "done" ? `${agentName(data.team, a.handledBy)}: ${a.note || "handled"}` : "dismissed"}` : ""}</div></div>
    ${!closed && html`<button class="btn ghost" title="Not worth a look" onClick=${() => dismiss(a)}><${Icon} name="x" size=${13}/></button>`}
  </li>`;
  return html`<div class="card">
    <div class="card-title" style="display:flex;align-items:center;gap:6px"><${Avatar} who="analyst" size=${16}/>Analyst is watching<span class="spacer" style="flex:1"></span>
      <span class="muted" style="font-size:11.5px">${open.length ? `${open.length} to look into` : "nothing unusual"}</span></div>
    ${!open.length && !done.length ? html`<div class="muted" style="font-size:12.5px">Every morning the numbers are pulled and compared with the week before. Big jumps, drops, failing data sources and goals falling behind show up here, and the Analyst digs in.</div>` : html`
    <ul class="alerts">${open.map(a => row(a, false))}${done.map(a => row(a, true))}</ul>`}
  </div>`;
}

function Feed() {
  const { data, openTask } = useContext(Ctx);
  const byKey = k => data.tasks.find(t => t.key === k);
  const groups = [];
  data.steps.forEach(s => {
    if (!groups.length || groups[groups.length - 1].runId !== s.runId) groups.push({ runId: s.runId, items: [] });
    groups[groups.length - 1].items.push(s);
  });
  return html`<div class="card">
    <div class="card-title">Live work feed</div>
    ${!groups.length ? html`<div class="muted" style="font-size:12.5px">While an agent works, each step shows up here: what it's reading, drafting or shipping.</div>` :
      groups.slice(0, 5).map(g => {
        const run = data.runs.find(r => r.id === g.runId);
        return html`<div class="feed-run"><div class="feed-run-head">${run ? `${JOB_LABEL[run.job] || run.job} · ${fmtDate(run.startedAt)} ${fmtTime(run.startedAt)}` : `Run ${g.runId}`}
            ${run && run.status === "running" ? html`<span class="chip green">live</span>` : null}</div>
          <ul class="steps">${g.items.slice(0, 10).map(s => html`<li><${Avatar} who=${s.agent || "agent"} size=${16}/>
            <span>${s.text}${s.entityKey && byKey(s.entityKey) ? html` <button class="ref" onClick=${() => openTask(byKey(s.entityKey).id)}>${s.entityKey}</button>` : ""}</span>
            <time>${fmtTime(s.createdAt)}</time></li>`)}</ul></div>`;
      })}
  </div>`;
}

function Schedule() {
  const { data, act } = useContext(Ctx);
  const s = data.schedule;
  const set = body => act(() => api("/api/schedule", { method: "POST", body }), "Saved").catch(() => {});
  const [times, setTimes] = useState(((s || {}).workTimes || []).join(", "));
  if (!s) return null;
  const saveTimes = () => {
    const list = times.split(/[,\s]+/).map(t => t.trim()).filter(Boolean);
    if (list.join(",") !== (s.workTimes || []).join(",")) set({ work_times: list });
  };
  return html`<div class="card">
    <div class="card-title">How the team runs</div>
    ${!data.webhookConfigured && html`<div class="banner" style="margin-bottom:8px">Agents can't start: install T3 Code's <code>t3</code> command (or run <code>gtm webhook set</code>).</div>`}
    <label class="switch-row"><input type="checkbox" checked=${s.wake} onChange=${e => set({ wake_on_reply: e.target.checked })}/>
      <span><b>Wake on reply</b><br/><span class="sub">When you answer, approve, comment or chat, an agent starts within a minute.</span></span></label>
    <label class="switch-row"><input type="checkbox" checked=${s.enabled} onChange=${e => set({ enabled: e.target.checked })}/>
      <span><b>Run on a schedule</b><br/><span class="sub">Watch ${s.watch} · daily ${s.daily} · weekly ${cap(s.weekly.day)} ${s.weekly.time} · autopilot ${(s.workTimes || []).join(", ")}, between ${s.active[0]} and ${s.active[1]}. Change times with <code>gtm schedule set</code>.</span></span></label>
    <label class="switch-row"><input type="checkbox" checked=${s.autopilot} onChange=${e => set({ autopilot: e.target.checked })}/>
      <span><b>Ship on their own</b><br/><span class="sub">Merge, deploy and publish on our own sites. Off: anything public waits in Review for you.</span></span></label>
    <label class="switch-row"><input type="checkbox" checked=${s.chain} onChange=${e => set({ chain: e.target.checked })}/>
      <span><b>Keep going while there's work</b><br/><span class="sub">Start the next run right away when work is left.</span></span></label>
    <div class="sched-edit">
      <span>Work runs at</span><input class="input" value=${times} onInput=${e => setTimes(e.target.value)} onBlur=${saveTimes}
        onKeyDown=${e => e.key === "Enter" && e.target.blur()} placeholder="11:00, 15:00, 19:00" aria-label="Work run times"/>
      <span>Most runs a day</span><select class="input" value=${s.maxRuns} onChange=${e => set({ max_work_runs: +e.target.value })} aria-label="Most work runs a day">
        ${[...new Set([0, 2, 4, 6, 8, 10, 12, s.maxRuns])].sort((x, y) => x - y).map(n => html`<option value=${n}>${n === 0 ? "Only the set times" : n}</option>`)}</select>
    </div>
    <div class="sub" style="margin-top:6px">To stop everything at once, use <b>Pause</b> at the top. Agents run inside T3 Code, so keep it open.</div>
  </div>`;
}

// The Chaser: how and when it finds you. Saves right away.
const CH_LABEL = { email: "Email", whatsapp: "WhatsApp", telegram: "Telegram" };
function ChaserCard() {
  const { data, act } = useContext(Ctx);
  const c = data.chaser;
  if (!c) return null;
  const set = (body, msg = "Saved") => act(() => api("/api/chaser", { method: "POST", body }), msg).catch(() => {});
  const flip = ch => {
    const next = c.channels.includes(ch) ? c.channels.filter(x => x !== ch) : [...c.channels, ch];
    if (next.length) set({ channels: next });
  };
  const quiet = c.quietUntil && new Date(c.quietUntil) > new Date();
  const time = k => html`<input class="input" type="time" value=${c[k]} aria-label=${k === "morning" ? "Morning pick" : "Evening scorecard"}
    onChange=${e => e.target.value && e.target.value !== c[k] && set({ [k]: e.target.value })}/>`;
  return html`<div class="card">
    <div class="card-title">How the Chaser finds you</div>
    <div class="ch-row">${Object.keys(CH_LABEL).map(ch => html`<button class=${"btn sm" + (c.channels.includes(ch) ? " on" : "")}
        aria-pressed=${c.channels.includes(ch)} onClick=${() => flip(ch)}
        title=${c.ready[ch] ? "" : `Not set up yet: gtm chaser test ${ch} tells you how`}>${CH_LABEL[ch]}${c.ready[ch] ? "" : " (set up)"}</button>`)}</div>
    <div class="sched-edit">
      <span>Picks your list at</span>${time("morning")}
      <span>Scorecard at</span>${time("evening")}
      <span>Chase every</span><select class="input" value=${c.chaseEveryHours} onChange=${e => set({ chase_every_hours: +e.target.value })} aria-label="Hours between chases">
        ${[...new Set([1, 2, 3, 4, c.chaseEveryHours])].sort((x, y) => x - y).map(h => html`<option value=${h}>${h} h</option>`)}</select>
      <span>Things a day</span><select class="input" value=${c.dailyMax} onChange=${e => set({ daily_max: +e.target.value })} aria-label="Things a day">
        ${[1, 2, 3, 4, 5].map(n => html`<option value=${n}>${n}</option>`)}</select>
    </div>
    <div class="ch-row" style="margin-top:8px">
      ${quiet ? html`<button class="btn sm" onClick=${() => set({ loud: true }, "The Chaser is back")}>Quiet until ${fmtTime(c.quietUntil)} · end it</button>`
        : html`<button class="btn sm" onClick=${() => set({ quiet_hours: 24 }, "Quiet for 24 h")}>Quiet for a day</button>`}
      <button class="btn sm" onClick=${() => set({ test: "all" }, "Test sent")}>Send a test</button>
    </div>
    ${c.triage && html`<div class="ch-tri">
      <div class="sub"><b>Does it really need you?</b> ${c.triage.movedThisWeek} handed to agents · ${c.triage.keptThisWeek} kept for you this week${c.triage.pending ? ` · ${c.triage.pending} to check` : ""}</div>
      ${(c.triage.recent || []).slice(-5).reverse().map(r => html`<div class="ch-tri-row"><span class=${"chip" + (r.verdict === "owner" ? "" : " accent")}>${r.verdict === "owner" ? "you" : r.verdict === "unlock" ? `after ${r.unlock}` : r.agent}</span>
        <span class="mono">${r.key}</span><span class="muted ch-tri-why" title=${r.why}>${r.why}</span></div>`)}
    </div>`}
    <div class="sub" style="margin-top:6px">Streak ${c.streak} · best ${c.best} · ${c.cleared} cleared. Switch it off with its switch above.
      ${c.channels.includes("email") ? " It replaces the 09:30 / 19:45 digest while it emails you." : ""}</div>
  </div>`;
}

export function TeamView() {
  const { data } = useContext(Ctx);
  const runs = data.runs;
  const st = s => html`<span class=${"run-" + s}>${s === "ok" ? "Succeeded" : s === "failed" ? "Failed" : "Running"}</span>`;
  return html`<${Topbar} title="Team">
      <${RunButton} job="watch" label="Check numbers"/><${RunButton} job="daily" label="Run daily"/><${RunButton} job="work" label="Run work" primary=${true}/>
    <//>
  <div class="content"><div class="page wide team-page">
    <${NowCard}/>
    <div class="agents-grid">${data.team.map(a => html`<${AgentCard} a=${a} schedule=${data.schedule}/>`)}</div>
    <div class="team-cols">
      <div><${Feed}/></div>
      <div><${Watching}/><${ChaserCard}/><${Schedule}/></div>
    </div>
    <div class="h-section">Recent runs<span class="count">${runs.length}</span></div>
    ${!runs.length ? html`<${Empty} title="No runs yet">Runs appear once an agent starts.<//>` :
      html`<div class="table-wrap"><table class="table"><thead><tr><th>Run</th><th>Lead</th><th>Status</th><th>Started</th><th>Duration</th><th>Summary</th></tr></thead>
      <tbody>${runs.map(r => html`<tr><td class="name">${r.task ? html`<span class="mono">${r.task}</span>` : JOB_LABEL[r.job] || cap(r.job)}
          ${r.threadUrl && html`<a class="t3-link" href=${r.threadUrl} target="_blank" rel="noopener noreferrer" title="Open the T3 thread">T3 ↗</a>`}</td>
        <td>${r.agent ? html`<span style="display:inline-flex;gap:6px;align-items:center"><${Avatar} who=${r.agent} size=${18}/>${agentName(data.team, r.agent)}</span>` : html`<span class="muted">—</span>`}</td>
        <td>${st(r.status)}${r.status === "running" ? html` <${StopRun} run=${r}/>` : null}</td><td class="sub">${fmtDate(r.startedAt)} ${fmtTime(r.startedAt)}</td>
        <td class="sub">${duration(r.startedAt, r.finishedAt) || "—"}</td><td>${r.summary || html`<span class="muted">—</span>`}
          ${r.reply && r.status !== "running" && html`<details class="run-reply"><summary>Final reply</summary><${Md} text=${r.reply}/></details>`}</td></tr>`)}</tbody></table></div>`}
  </div></div>`;
}
