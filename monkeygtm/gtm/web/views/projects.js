// Projects: table and project page (properties, metric chart, tasks, decisions, comments, activity).
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, Md, fmtDate, ago, cap, PROJECT_STATUSES, PROJECT_KINDS, HEALTH } from "../lib.js";
import { Ctx, Icon, StatusIcon, PriorityIcon, Avatar, Dot, Menu, Empty } from "../components.js";
import { Topbar } from "./inbox.js";
import { Thread, EntityActivity } from "../panel.js";

const healthLabel = h => (HEALTH.find(x => x.id === h) || { label: "No update" }).label;
const num = v => (v === null || v === undefined ? "—" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 }));

function Progress({ p }) {
  if (p.target === null || p.target === undefined) return html`<span class="muted">—</span>`;
  const base = p.baseline ?? 0, cur = p.latest ? p.latest.value : base;
  const pct = p.target === base ? 0 : Math.max(0, Math.min(1, (cur - base) / (p.target - base)));
  return html`<div><div class="progress" role="meter" aria-valuemin=${base} aria-valuemax=${p.target} aria-valuenow=${cur}><i style=${`width:${pct * 100}%`}></i></div>
    <div class="progress-label">${num(cur)} / ${num(p.target)}${p.unit ? " " + p.unit : ""}</div></div>`;
}

const ProjStatus = ({ s }) => html`<span class=${"chip" + (s === "active" ? " accent" : s === "done" ? " green" : s === "killed" ? " red" : "")}>${cap(s)}</span>`;
const Health = ({ h }) => h ? html`<span class=${"pill health " + h}>${healthLabel(h)}</span>` : html`<span class="muted">—</span>`;

export function ProjectsView() {
  const { data, inScope, go, newProject, prodById } = useContext(Ctx);
  const projects = data.projects.filter(inScope);
  const order = { active: 0, planned: 1, idea: 2, paused: 3, done: 4, killed: 5 };
  projects.sort((a, b) => order[a.status] - order[b.status] || a.id - b.id);
  return html`<${Topbar} title="Projects"><button class="btn primary" onClick=${newProject}><${Icon} name="plus" size=${14}/>New project</button><//>
  <div class="content"><div class="page wide">
    ${!projects.length ? html`<${Empty} title="No projects yet">Projects are experiments, campaigns or ongoing channels. Each has a metric and a target.<//>` :
    html`<div class="table-wrap"><table class="table">
      <thead><tr><th>Project</th><th>Product</th><th>Kind</th><th>Status</th><th>Health</th><th>Progress</th><th>Tasks</th><th>Due</th></tr></thead>
      <tbody>${projects.map(p => {
        const prod = prodById[p.productId];
        return html`<tr class="click" onClick=${() => go({ view: "projects", id: p.id })} tabIndex="0" onKeyDown=${e => { if (e.key === "Enter") go({ view: "projects", id: p.id }); }}>
          <td><div class="name">${p.name}</div><div class="sub mono">${p.key}${p.legacyId ? ` · ${p.legacyId}` : ""}${p.channel ? ` · ${p.channel}` : ""}</div></td>
          <td>${prod && html`<span class="pill"><${Dot} color=${prod.color} dim=${prod.status === "parked"}/>${prod.name}</span>`}</td>
          <td>${cap(p.kind)}</td><td><${ProjStatus} s=${p.status}/></td><td><${Health} h=${p.health}/></td>
          <td><${Progress} p=${p}/></td>
          <td class="muted">${p.taskCounts.done}/${p.taskCounts.total}</td>
          <td class="muted">${p.dueDate ? fmtDate(p.dueDate) : "—"}</td>
        </tr>`;
      })}</tbody></table></div>`}
  </div></div>`;
}

function Chart({ points, baseline, target, unit }) {
  if (!points.length) return html`<div class="muted" style="padding:28px 0;text-align:center">No data yet. Agents record values with <span class="mono">gtm metric</span>.</div>`;
  const W = 560, H = 180, L = 40, R = 12, T = 12, B = 24;
  const vals = points.map(p => p.value).concat([baseline, target].filter(v => v !== null && v !== undefined));
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (lo === hi) { lo -= 1; hi += 1; }
  const pad = (hi - lo) * 0.1; lo -= pad; hi += pad;
  const t0 = new Date(points[0].date).getTime(), t1 = new Date(points[points.length - 1].date).getTime();
  const x = d => points.length === 1 ? L + (W - L - R) / 2 : L + ((new Date(d).getTime() - t0) / (t1 - t0 || 1)) * (W - L - R);
  const y = v => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p.date).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  const ticks = [lo + pad, (lo + hi) / 2, hi - pad];
  const hline = (v, label, color) => v === null || v === undefined ? null : html`<g>
    <line x1=${L} x2=${W - R} y1=${y(v)} y2=${y(v)} stroke=${color} stroke-dasharray="4 4" stroke-width="1"/>
    <text x=${W - R} y=${y(v) - 4} text-anchor="end" style=${`fill:${color}`}>${label} ${num(v)}</text></g>`;
  return html`<svg class="chart" viewBox=${`0 0 ${W} ${H}`} width="100%" role="img" aria-label=${`Metric over time, latest ${num(points[points.length - 1].value)} ${unit || ""}`}>
    ${ticks.map(v => html`<g><line x1=${L} x2=${W - R} y1=${y(v)} y2=${y(v)} stroke="var(--line)"/><text x=${L - 6} y=${y(v) + 3} text-anchor="end">${num(v)}</text></g>`)}
    ${hline(baseline, "Baseline", "var(--text-3)")}${hline(target, "Target", "var(--green)")}
    <path d=${path} fill="none" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    ${points.map(p => html`<circle cx=${x(p.date)} cy=${y(p.value)} r="3" fill="var(--surface)" stroke="var(--accent)" stroke-width="2"><title>${fmtDate(p.date)}: ${num(p.value)} ${unit || ""}${p.note ? ` · ${p.note}` : ""}</title></circle>`)}
    <text x=${L} y=${H - 6}>${fmtDate(points[0].date)}</text>
    ${points.length > 1 && html`<text x=${W - R} y=${H - 6} text-anchor="end">${fmtDate(points[points.length - 1].date)}</text>`}
  </svg>`;
}

function EditableText({ label, value, onSave, placeholder }) {
  const [edit, setEdit] = useState(false);
  const [v, setV] = useState(value || "");
  if (edit) return html`<div><textarea class="textarea" style="min-height:110px" value=${v} autoFocus onInput=${e => setV(e.target.value)} aria-label=${label}></textarea>
    <div class="answer-row" style="justify-content:flex-end"><button class="btn" onClick=${() => setEdit(false)}>Cancel</button>
    <button class="btn primary" onClick=${async () => { try { await onSave(v); setEdit(false); } catch (_) {} }}>Save</button></div></div>`;
  return html`<div class="block"><div class="block-head">${label}<button class="btn ghost" onClick=${() => { setV(value || ""); setEdit(true); }}><${Icon} name="edit" size=${14}/>Edit</button></div>
    ${value ? html`<${Md} text=${value}/>` : html`<div class="muted">${placeholder}</div>`}</div>`;
}

export function ProjectPage() {
  const { data, route, go, act, openTask, prodById, newTask } = useContext(Ctx);
  const p = data.projects.find(x => String(x.id) === String(route.id));
  const [points, setPoints] = useState([]);
  const [version, setVersion] = useState(0);
  useEffect(() => { if (p) api(`/api/projects/${p.id}/metrics`).then(setPoints).catch(() => setPoints([])); }, [p && p.id, p && p.latest && p.latest.date, p && p.latest && p.latest.value]);
  if (!p) return html`<${Topbar} title="Not found" crumb="Projects" onCrumb=${() => go({ view: "projects" })}/><div class="content"><div class="page"><${Empty} title="This project doesn't exist"/></div></div>`;

  const prod = prodById[p.productId];
  const patch = async (body, msg) => { await act(() => api(`/api/projects/${p.id}`, { method: "PATCH", body }), msg); setVersion(v => v + 1); };
  const tasks = data.tasks.filter(t => t.projectId === p.id && t.status !== "canceled").sort((a, b) => a.status.localeCompare(b.status));
  const decisions = data.decisions.filter(d => d.projectId === p.id);

  return html`<${Topbar} title=${p.name} crumb="Projects" onCrumb=${() => go({ view: "projects" })}>
      <button class="btn" onClick=${() => newTask({ productId: p.productId, projectId: p.id })}><${Icon} name="plus" size=${14}/>Add task</button><//>
  <div class="content"><div class="page">
    <div class="proj-head"><span class="proj-icon"><${Icon} name="project" size=${18}/></span>
      <div><h2 class="page-title">${p.name}</h2><div class="muted mono">${p.key}${p.legacyId ? ` · ${p.legacyId}` : ""}</div></div></div>
    <div class="prop-row">
      ${prod && html`<span class="chip"><${Dot} color=${prod.color}/>${prod.name}</span>`}
      <${Menu} label="Status" value=${p.status} items=${PROJECT_STATUSES.map(s => ({ value: s, label: cap(s) }))} onSelect=${v => patch({ status: v }, `Status → ${cap(v)}`)}
        trigger=${html`Status: <b>${cap(p.status)}</b>`}/>
      <${Menu} label="Health" value=${p.health} items=${[{ value: "", label: "No update" }, ...HEALTH.map(h => ({ value: h.id, label: h.label }))]} onSelect=${v => patch({ health: v })}
        trigger=${html`<span class=${"pill health " + (p.health || "")}>${healthLabel(p.health)}</span>`}/>
      <${Menu} label="Kind" value=${p.kind} items=${PROJECT_KINDS.map(k => ({ value: k, label: cap(k) }))} onSelect=${v => patch({ kind: v })}
        trigger=${html`${cap(p.kind)}`}/>
      ${p.channel && html`<span class="chip">${p.channel}</span>`}
      <label class="chip" style="cursor:pointer">Due <input type="date" style="all:unset;cursor:pointer" value=${p.dueDate || ""} onChange=${e => patch({ dueDate: e.target.value || "" })} aria-label="Due date"/></label>
    </div>

    <div class="grid-2">
      <div>
        ${p.hypothesis && html`<div class="card"><div class="card-title">Hypothesis</div><div class="md">${p.hypothesis}</div></div>`}
        <div class="card"><${EditableText} label="Description" value=${p.description} placeholder="No description." onSave=${v => patch({ description: v })}/></div>
        ${p.decision && html`<div class="card"><div class="card-title">Decision</div><div>${p.decision}</div></div>`}
      </div>
      <div>
        <div class="card">
          <div class="card-title">${p.metric || "Metric"}</div>
          <div style="display:flex;align-items:baseline;gap:8px"><span class="big-num">${p.latest ? num(p.latest.value) : "—"}</span>
            <span class="muted">${p.target !== null && p.target !== undefined ? `of ${num(p.target)}` : ""} ${p.unit || ""}</span></div>
          <div class="muted" style="font-size:12px">${p.latest ? `Updated ${fmtDate(p.latest.date)}` : "No values recorded"}</div>
          <${Chart} points=${points} baseline=${p.baseline} target=${p.target} unit=${p.unit}/>
        </div>
      </div>
    </div>

    <div class="h-section" style="margin-top:28px">Tasks<span class="count">${tasks.length}</span></div>
    ${tasks.length ? html`<div class="table-wrap"><table class="table"><tbody>${tasks.map(t => html`<tr class="click" onClick=${() => openTask(t.id)}>
        <td style="width:24px"><${StatusIcon} status=${t.status}/></td><td class="mono muted" style="width:70px">${t.key}</td>
        <td>${t.title}</td><td style="width:30px"><${PriorityIcon} p=${t.priority}/></td><td style="width:30px"><${Avatar} who=${t.assignee} size=${20}/></td></tr>`)}</tbody></table></div>`
      : html`<${Empty} title="No tasks in this project"/>`}

    ${decisions.length ? html`<div class="h-section">Decisions<span class="count">${decisions.length}</span></div>
      <div class="table-wrap"><table class="table"><tbody>${decisions.map(d => html`<tr>
        <td class="mono muted" style="width:60px">${d.key}</td><td>${d.title}</td>
        <td style="width:110px">${cap(d.status)}</td><td style="width:180px" class="muted">${d.answer ? (d.options.find(o => o.key === d.answer.choice) || {}).label || d.answer.choice : "—"}</td></tr>`)}</tbody></table></div>` : null}

    <div class="grid-2" style="margin-top:24px">
      <div><div class="block-head">Comments</div><${Thread} entityType="project" entityId=${p.id} onPosted=${() => setVersion(v => v + 1)}/></div>
      <div><div class="block-head">Activity</div><${EntityActivity} entityType="project" entityId=${p.id} version=${version + p.updatedAt}/></div>
    </div>
  </div></div>`;
}
