// Briefs, Decisions log, Activity feed, Agents (runs).
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, fmtDate, fmtTime, dayLabel, duration, cap } from "../lib.js";
import { Ctx, Icon, Dot, Empty } from "../components.js";
import { Topbar } from "./inbox.js";

// Starts an agent run through the T3 webhook (the run appears as a new T3 thread).
export function RunButton({ job = "work", label, primary = false }) {
  const { data, act } = useContext(Ctx);
  const [busy, setBusy] = useState(false);
  const off = !data.webhookConfigured;
  const go = async () => {
    setBusy(true);
    try { await act(() => api("/api/runs/trigger", { method: "POST", body: { job } }), "Run started in T3: results land on the Team page"); }
    catch (_) { /* toast shows the reason */ } finally { setBusy(false); }
  };
  return html`<button class=${"btn" + (primary ? " primary" : "")} disabled=${busy || off} onClick=${go}
    title=${off ? "Webhook not set: run gtm webhook set" : `Start a ${job} run now`}>
    <${Icon} name="agent" size=${14}/>${busy ? "Starting…" : label || "Run agents"}</button>`;
}

const kindLabel = k => ({ daily: "Daily brief", weekly: "Weekly review", research: "Research" }[k] || cap(k));

export function BriefsView() {
  const { data, inScope, route, go, act, prodById } = useContext(Ctx);
  const reports = data.reports.filter(inScope);
  const cur = reports.find(r => String(r.id) === String(route.id)) || reports[0];
  useEffect(() => {
    if (cur && !cur.readAt) act(() => api(`/api/reports/${cur.id}/read`, { method: "POST", body: {} })).catch(() => {});
  }, [cur && cur.id]);
  return html`<${Topbar} title="Briefs"/>
  <div class="content" style="overflow:hidden">
    ${!reports.length ? html`<div class="page"><${Empty} title="No briefs yet">The daily run writes a short brief every morning.<//></div>` :
    html`<div class="split">
      <nav class="split-list" aria-label="Briefs">${reports.map(r => {
        const p = prodById[r.productId];
        return html`<button class="split-item" aria-current=${cur && cur.id === r.id} onClick=${() => go({ view: "briefs", id: r.id })}>
          <div class="t">${!r.readAt && html`<span class="unread-dot" aria-label="Unread"></span>`}${r.title}</div>
          <div class="s">${kindLabel(r.kind)} · ${p ? p.name : "All products"} · ${fmtDate(r.createdAt)}</div></button>`;
      })}</nav>
      <article class="split-read">${cur && html`<div class="muted" style="margin-bottom:10px">${kindLabel(cur.kind)} · ${fmtDate(cur.createdAt)} ${fmtTime(cur.createdAt)}</div><${Md} text=${cur.body}/>`}</article>
    </div>`}
  </div>`;
}

export function DecisionsView() {
  const { data, inScope, projById, go } = useContext(Ctx);
  const [open, setOpen] = useState(null);
  const ds = data.decisions.filter(inScope).slice().reverse();
  const tone = s => ({ open: "accent", answered: "amber", resolved: "green", expired: "" }[s]);
  return html`<${Topbar} title="Decisions"/>
  <div class="content"><div class="page wide">
    <p class="page-sub" style="margin-top:0">Every question agents asked, what you chose, and what was done. Last 30 days plus anything still open.</p>
    ${!ds.length ? html`<${Empty} title="No decisions yet"/>` : html`<div class="table-wrap"><table class="table">
      <thead><tr><th>Decision</th><th>Status</th><th>Your answer</th><th>Outcome</th><th>Asked</th></tr></thead>
      <tbody>${ds.map(d => {
        const label = d.answer ? ((d.options.find(o => o.key === d.answer.choice) || {}).label || d.answer.choice) : "";
        const proj = d.projectId ? projById[d.projectId] : null;
        return html`<tr class="click" onClick=${() => setOpen(open === d.id ? null : d.id)}>
          <td><div class="name">${d.title}</div><div class="sub"><span class="mono">${d.key}</span>${proj ? html` · <a href=${`#/projects/${proj.id}`} onClick=${e => { e.stopPropagation(); e.preventDefault(); go({ view: "projects", id: proj.id }); }}>${proj.name}</a>` : null}</div>
            ${open === d.id && d.body ? html`<div style="margin-top:8px"><${Md} text=${d.body}/></div>` : null}</td>
          <td><span class=${"chip " + tone(d.status)}>${cap(d.status)}</span></td>
          <td>${label ? html`<div>${label}</div>${d.answer.note ? html`<div class="sub">“${d.answer.note}”</div>` : null}` : html`<span class="muted">—</span>`}</td>
          <td class="sub">${d.resolution || (d.status === "answered" ? "Waiting on agents" : "—")}</td>
          <td class="sub">${fmtDate(d.createdAt)}</td>
        </tr>`;
      })}</tbody></table></div>`}
  </div></div>`;
}

export function ActivityView() {
  const { product, openTask, go } = useContext(Ctx);
  const [rows, setRows] = useState(null);
  useEffect(() => {
    const qs = product === "all" ? "" : `&productId=${encodeURIComponent(product)}`;
    api(`/api/activity?limit=300${qs}`).then(setRows).catch(() => setRows([]));
  }, [product]);
  const days = [];
  (rows || []).forEach(r => {
    const d = dayLabel(r.createdAt);
    if (!days.length || days[days.length - 1].d !== d) days.push({ d, items: [] });
    days[days.length - 1].items.push(r);
  });
  const ref = r => {
    if (r.entityType === "task" && r.entityId) return html`<span class="ref" onClick=${() => openTask(r.entityId)}>${r.entityKey}</span>`;
    if (r.entityType === "project" && r.entityId) return html`<span class="ref" onClick=${() => go({ view: "projects", id: r.entityId })}>${r.entityKey}</span>`;
    return null;
  };
  return html`<${Topbar} title="Activity"/>
  <div class="content"><div class="page">
    ${rows === null ? html`<div class="muted">Loading…</div>` : !rows.length ? html`<${Empty} title="No activity yet"/>` :
      days.map(g => html`<div class="day">${g.d}</div><ul class="feed">${g.items.map(r => html`<li>
        <time>${fmtTime(r.createdAt)}</time>
        <div><span class="actor">${r.actor === "owner" ? "You" : r.actor || "system"}</span> · ${r.text} ${ref(r)}</div></li>`)}</ul>`)}
  </div></div>`;
}

export function AgentsView() {
  const { data } = useContext(Ctx);
  const runs = data.runs;
  const last = job => runs.find(r => r.job === job);
  const jobs = [
    { id: "daily", label: "Daily run", what: "Signals, pitches, morning brief" },
    { id: "work", label: "Work run", what: "Acts on your answers and comments" },
    { id: "weekly", label: "Weekly review", what: "Numbers, verdicts, weekly report" },
  ];
  const st = s => html`<span class=${"run-" + s}>${s === "ok" ? "Succeeded" : s === "failed" ? "Failed" : "Running"}</span>`;
  return html`<${Topbar} title="Agents">
      <${RunButton} job="daily" label="Run daily"/><${RunButton} job="weekly" label="Run weekly"/><${RunButton} job="work" label="Run work" primary=${true}/>
    <//>
  <div class="content"><div class="page">
    <div class="stats">${jobs.map(j => {
      const r = last(j.id);
      return html`<div class="card"><div class="stat-title"><${Icon} name="agent" size=${14}/>${j.label}</div>
        <div class="stat-val">${r ? html`${st(r.status)} · ${ago(r.finishedAt || r.startedAt)}` : html`<span class="muted">Never run</span>`}</div>
        <div class="muted" style="font-size:12px;margin-top:2px">${r && r.summary ? r.summary : j.what}</div></div>`;
    })}</div>
    <div class="h-section">Recent runs<span class="count">${runs.length}</span></div>
    ${!runs.length ? html`<${Empty} title="No runs yet">Runs appear once the scheduled jobs start (gtm run start / finish).<//>` :
      html`<div class="table-wrap"><table class="table"><thead><tr><th>Job</th><th>Status</th><th>Started</th><th>Duration</th><th>Summary</th></tr></thead>
      <tbody>${runs.map(r => html`<tr><td class="name">${cap(r.job)}</td><td>${st(r.status)}</td><td class="sub">${fmtDate(r.startedAt)} ${fmtTime(r.startedAt)}</td>
        <td class="sub">${duration(r.startedAt, r.finishedAt) || "—"}</td><td>${r.summary || html`<span class="muted">—</span>`}</td></tr>`)}</tbody></table></div>`}
  </div></div>`;
}
