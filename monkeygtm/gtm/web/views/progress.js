// Progress: your switches, the week in numbers, and a timeline of every run, ship and revert.
import { useContext, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, fmtTime, dayLabel, store } from "../lib.js";
import { Ctx, Icon, Dot, Avatar, agentName } from "../components.js";
import { ownerItems } from "./home.js";
import { StopRun } from "./team.js";

function Switch({ on, label, sub, onChange }) {
  return html`<label class="switch-row">
    <span class=${"switch" + (on ? " on" : "")}><input type="checkbox" checked=${on} onChange=${e => onChange(e.target.checked)}/><i></i></span>
    <span><b>${label}</b><br/><span class="sub">${sub}</span></span></label>`;
}

const PERIODS = [["today", "Today", 0], ["week", "This week", 7], ["month", "30 days", 30]];

function events(data, sinceIso, productId) {
  const out = [], t0 = new Date(sinceIso).getTime();
  const ge = (x, _) => new Date(x).getTime() >= t0;
  const inP = x => !productId || x.productId === productId;
  const prefix = productId ? ((data.products.find(p => p.id === productId) || {}).prefix || "") + "-" : null;
  data.runs.filter(r => ge(r.startedAt) && (!productId || (r.task && r.task.startsWith(prefix)))).forEach(r => out.push({ kind: "run", at: r.startedAt, r }));
  data.tasks.filter(t => t.status === "done" && t.completedAt && ge(t.completedAt) && inP(t)).forEach(t => out.push({ kind: "ship", at: t.completedAt, t }));
  (data.reverts || []).filter(a => ge(a.createdAt) && inP(a)).forEach(a => out.push({ kind: "revert", at: a.createdAt, a }));
  (data.outages || []).filter(a => ge(a.createdAt)).forEach(a => out.push({ kind: "outage", at: a.createdAt, a }));
  (data.notes || []).filter(a => ge(a.createdAt) && inP(a)).forEach(a => out.push({ kind: "note", at: a.createdAt, a }));
  return out.sort((a, b) => b.at.localeCompare(a.at));
}

function Row({ e }) {
  const { data, openTask } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  if (e.kind === "revert") {
    return html`<div class="tl revert"><span class="tl-av bad">!</span><span class="tl-time">${fmtTime(e.at)}</span>
      <span class="tl-t">Reverted${e.a.entityKey ? ` · ${e.a.entityKey}` : ""}: ${e.a.text}</span></div>`;
  }
  if (e.kind === "outage") {
    return html`<div class="tl off"><span class="tl-av off">⏻</span><span class="tl-time">${fmtTime(e.at)}</span><span class="tl-t">${e.a.text}</span></div>`;
  }
  if (e.kind === "note") {  // a page went down, the agents started something alone, or you stopped it
    const down = e.a.action === "down";
    return html`<div class=${"tl" + (down ? " revert" : "")}><span class=${"tl-av " + (down ? "bad" : "off")}>${down ? "!" : e.a.action === "stopped" ? "■" : e.a.action === "paused" ? "❚❚" : "▶"}</span>
      <span class="tl-time">${fmtTime(e.at)}</span><span class="tl-t">${e.a.text}</span></div>`;
  }
  if (e.kind === "ship") {
    const t = e.t;
    return html`<div class="tl"><${Avatar} who=${t.agent || "agent"} size=${18}/><span class="tl-time">${fmtTime(e.at)}</span>
      <button class="linkbtn tl-t" onClick=${() => openTask(t.id)}><span class="tl-ok">✓</span> ${t.title} <span class="muted">· ${t.key}</span></button>
      ${t.link && /^https?:/.test(t.link) ? html`<a href=${t.link} target="_blank" rel="noopener noreferrer">open ↗</a>` : null}</div>`;
  }
  const r = e.r, who = r.agent ? agentName(data.team, r.agent) : "An agent";
  const what = r.task ? `on ${r.task}` : { daily: "daily run", weekly: "weekly review", watch: "watch run", work: "work run" }[r.job] || r.job;
  return html`<div class=${"tl" + (r.status === "failed" ? " revert" : "")}>
    <${Avatar} who=${r.agent || "agent"} size=${18} pulse=${r.status === "running"}/><span class="tl-time">${fmtTime(e.at)}</span>
    <span class="tl-t"><b>${who}</b> ${r.status === "running" ? html`working ${what}: <span class="muted">${r.step || "starting…"}</span>` : html`${what}${r.status === "failed" ? " failed" : ""}${r.summary ? html`<span class="muted">: ${r.summary}</span>` : ""}`}</span>
    ${r.reply && r.status !== "running" ? html`<button class="linkbtn" onClick=${() => setOpen(o => !o)}>${open ? "hide" : "reply ▸"}</button>` : null}
    ${r.threadUrl && html`<a href=${r.threadUrl} target="_blank" rel="noopener noreferrer">T3 ↗</a>`}
    ${r.status === "running" && html`<${StopRun} run=${r}/>`}
    ${open && html`<div class="tl-reply"><${Md} text=${r.reply} class="body-md"/></div>`}
  </div>`;
}

export function ProgressView() {
  const { data, act, prodById } = useContext(Ctx);
  const [period, setPeriod] = useState(store("gtm.progress.period") || "week");
  const [pid, setPid] = useState(null);
  const s = data.schedule || {}, email = data.email || {}, health = data.health || {};
  const set = (body, msg) => act(() => api("/api/schedule", { method: "POST", body }), msg).catch(() => {});
  const days = (PERIODS.find(p => p[0] === period) || PERIODS[1])[2];
  const since = days ? new Date(Date.now() - days * 86400e3).toISOString() : new Date(new Date().toDateString()).toISOString();
  const ev = events(data, since, pid);
  const shipped = ev.filter(e => e.kind === "ship").length, runs = ev.filter(e => e.kind === "run").length, reverts = ev.filter(e => e.kind === "revert").length;
  const days_ = [];
  ev.forEach(e => { const d = dayLabel(e.at); if (!days_.length || days_[days_.length - 1].d !== d) days_.push({ d, items: [] }); days_[days_.length - 1].items.push(e); });
  return html`<div class="page home">
    <header class="h-head"><div><h1>Progress</h1><p class="muted">Every run, every ship, every revert.</p></div><span class="spacer"></span>
      <select class="input h-select" value=${period} onChange=${e => { setPeriod(e.target.value); store("gtm.progress.period", e.target.value); }} aria-label="Period">
        ${PERIODS.map(([id, label]) => html`<option value=${id}>${label}</option>`)}</select>
      <select class="input h-select" value=${pid || ""} onChange=${e => setPid(e.target.value || null)} aria-label="Product">
        <option value="">All products</option>${data.products.filter(p => p.status === "active").map(p => html`<option value=${p.id}>${p.name}</option>`)}</select>
    </header>
    <section class="hbox p-switches">
      <${Switch} on=${!!(s.enabled && s.autopilot)} label="Agents ship on their own"
        sub=${`${(s.workTimes || []).join(" · ")}, and a minute after you reply. They merge, deploy and check production; you get only what needs a human.`}
        onChange=${v => set(v ? { enabled: true, autopilot: true } : { autopilot: false }, v ? "Autopilot on" : "Autopilot off: anything public waits for your OK")}/>
      <${Switch} on=${!!s.chain} label="Keep going while there's work"
        sub=${`When a run ends and left work the agents can do, the next one starts right away (at most ${s.maxRuns || 6} runs a day). Blocked tasks never start a run.`}
        onChange=${v => set({ chain: v }, v ? "Agents keep going while work is left" : "Agents run only at the set times")}/>
      <${Switch} on=${!!email.enabled} label="Email me what to do"
        sub=${`${(email.times || []).join(" · ")} to ${email.to || "your inbox"}, only when something needs you.${email.last ? ` Last sent ${ago(email.last)}.` : ""}`}
        onChange=${v => set({ email: v }, v ? "Reminder emails on" : "Reminder emails off")}/>
    </section>
    <div class="p-stats p-sys"><span>${health.checkedAt ? html`Live pages: <b class=${(health.down || []).length ? "bad" : ""}>${(health.down || []).length ? `${health.down.length} down` : `all ${health.checked} up`}</b> · checked ${ago(health.checkedAt)}` : "Live pages: first check at 08:00"}</span>
      <span>${data.backup ? html`Database copy: <b>${data.backup.day}</b> · ${data.backup.count} kept` : "Database copy: none yet"}</span></div>
    <div class="p-stats"><span><b>${shipped}</b> shipped</span><span><b>${runs}</b> runs</span>
      <span class=${reverts ? "bad" : ""}><b>${reverts}</b> reverted</span><span><b>${ownerItems(data, pid).length}</b> waiting on you</span></div>
    <section class="hbox">${days_.length ? days_.map(g => html`<div class="tl-day"><div class="tl-day-h">${g.d}</div>${g.items.map(e => html`<${Row} e=${e}/>`)}</div>`)
      : html`<div class="muted">Nothing in this period.</div>`}</section>
    ${data.reports[0] && html`<section class="hbox"><details><summary><b>Latest brief</b> <span class="muted">· ${data.reports[0].title} · ${ago(data.reports[0].createdAt)}</span></summary>
      <${Md} text=${data.reports[0].body} class="body-md"/></details></section>`}
  </div>`;
}
