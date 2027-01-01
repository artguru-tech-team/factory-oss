// Home (option A): your numbered list on the left (item 1 open), the team on the right, numbers on top.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, fmtTime, store } from "../lib.js";
import { Ctx, Icon, Dot, Avatar, agentName, ErrorLine } from "../components.js";
import { Thread } from "../panel.js";
import { TodoCard, TodoDetails, parseOwnerTask } from "../steps.js";
import { FocusHome, FocusMode, piles } from "./focus.js";

// The badge and tab title count only what's on today: the full list lives under Later.
export const todayCount = data => piles(data, ownerItems(data)).today.length;

// ------------------------------------------------------------------ shared data helpers

// Portfolio + per-product numbers (30 days). One fetch shared by the sidebar, Home and product pages.
let ovCache = null, ovAt = 0, ovWait = null;
const ovSubs = new Set();
async function loadOverview(force = false) {
  if (!force && ovCache && Date.now() - ovAt < 5 * 60e3) return ovCache;
  if (ovWait) return ovWait;
  ovWait = api("/api/overview?days=30").then(d => { ovCache = d; ovAt = Date.now(); ovSubs.forEach(f => f(d)); return d; })
    .catch(() => ovCache).finally(() => { ovWait = null; });
  return ovWait;
}
export function useOverview() {
  const [ov, setOv] = useState(ovCache);
  useEffect(() => {
    ovSubs.add(setOv); loadOverview().then(d => d && setOv(d));
    const t = setInterval(() => loadOverview(), 5 * 60e3);
    return () => { ovSubs.delete(setOv); clearInterval(t); };
  }, []);
  return ov;
}

// Goal progress and pace: {pct, cur, target, daysLeft, perWeek, onPace}
export function goalPace(product, goal) {
  if (!goal || !goal.target) return null;
  const cur = goal.current || 0;
  const due = goal.due ? new Date(goal.due + "T23:59:59") : null;
  const daysLeft = due ? Math.ceil((due - new Date()) / 86400e3) : null;
  const start = new Date(product.createdAt);
  const pace = due && due > start ? Math.min(1, Math.max(0, (new Date() - start) / (due - start))) : null;
  const left = Math.max(0, goal.target - cur);
  const perWeek = daysLeft && daysLeft > 0 ? left / (daysLeft / 7) : null;
  return { cur, target: goal.target, daysLeft, perWeek, pct: Math.min(1, cur / goal.target), label: goal.label,
    onPace: pace === null ? null : cur / goal.target >= pace - 0.001 };
}

export function Spark({ series, w = 70, h = 24, stretch = false }) {
  const s = series || [];
  if (s.length < 2 || !s.some(p => p.value)) return null;
  const vs = s.map(p => p.value), hi = Math.max(...vs) || 1;
  const pts = s.map((p, i) => [(i / (s.length - 1)) * w, h - 2 - (p.value / hi) * (h - 4)]);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  return html`<svg class="h-spark" width=${stretch ? "100%" : w} height=${h} viewBox=${`0 0 ${w} ${h}`} preserveAspectRatio=${stretch ? "none" : "xMidYMid meet"} aria-hidden="true">
    <path d=${`${d} L${w},${h} L0,${h} Z`} class="h-spark-fill"/><path d=${d} class="h-spark-line"/></svg>`;
}

export const delta = m => {
  if (!m || m.delta === null || m.delta === undefined) return null;
  if (m.key === "avg_position") return html`<span class=${"h-d " + (m.delta < 0 ? "up" : "down")}>${m.delta < 0 ? "better" : "worse"}</span>`;
  const x = m.delta;
  const txt = x >= 4 ? `▲ ${Math.round(x + 1)}×` : `${x >= 0 ? "▲" : "▼"} ${Math.abs(Math.round(x * 100))}%`;
  return html`<span class=${"h-d " + (x >= 0 ? "up" : "down")}>${txt}</span>`;
};

const nf = v => (v === null || v === undefined ? "—" : Math.round(v * 10) / 10 === Math.round(v) ? Math.round(v).toLocaleString() : (Math.round(v * 10) / 10).toLocaleString());

// "today 11:00" from the autopilot times.
export function nextRun(s) {
  if (!s || !s.enabled) return null;
  const times = [...(s.workTimes || []), s.daily].filter(Boolean).sort();
  const hm = new Date().toTimeString().slice(0, 5);
  const t = times.find(x => x > hm);
  return t ? t : times[0] ? `tomorrow ${times[0]}` : null;
}

// ------------------------------------------------------------------ the owner's list

const KIND = { decide: { label: "Decide", tone: "k-decide" }, do: { label: "Do", tone: "k-do" }, approve: { label: "Approve", tone: "k-approve" } };
const mins = t => { const m = parseOwnerTask(t.description).minutes; const n = m && parseInt(m.replace(/\D+/g, ""), 10); return n || 5; };
const SNOOZE = "gtm.notNow";
const snoozed = () => { const s = store(SNOOZE) || {}; const today = new Date().toDateString(); return s.day === today ? s.ids || [] : []; };

export function ownerItems(data, productId = null) {
  const items = [];
  const inP = x => !productId || x.productId === productId;
  data.decisions.filter(d => d.status === "open" && inP(d)).forEach(d => items.push({ kind: "decide", uid: "d" + d.id, title: d.title, productId: d.productId, at: d.createdAt, min: 1, d }));
  data.tasks.filter(t => t.status === "owner" && inP(t)).forEach(t => items.push({ kind: "do", uid: "t" + t.id, title: t.title, productId: t.productId, at: t.updatedAt, min: mins(t), t }));
  data.tasks.filter(t => t.status === "review" && inP(t)).forEach(t => items.push({ kind: "approve", uid: "t" + t.id, title: t.title, productId: t.productId, at: t.updatedAt, min: 2, t }));
  const later = snoozed(), order = { decide: 0, do: 1, approve: 2 };
  const prio = x => (x.t && x.t.priority === 1 ? 0 : 1);
  // The server ranks the list (gtm/flow.py): what unblocks the most first, then deadlines and size.
  const rank = Object.fromEntries((data.focus || []).map((f, i) => [f.uid, { ...f, i }]));
  items.forEach(x => { const f = rank[x.uid]; x.rank = f ? f.i : 999; x.why = f ? f.why : ""; x.waitsOn = f ? f.waitsOn : []; x.unblocks = f ? f.unblocks : []; });
  return items.sort((a, b) => later.includes(a.uid) - later.includes(b.uid) || a.rank - b.rank || prio(a) - prio(b) || order[a.kind] - order[b.kind] || a.min - b.min || a.at.localeCompare(b.at));
}

// "**If you approve:** …" line the agents put at the top of a Review task.
function ifApprove(desc) {
  const m = (desc || "").match(/\*\*If you approve:\*\*\s*(.+)/i);
  return m ? m[1].trim() : "";
}
const stripApprove = desc => (desc || "").replace(/^.*\*\*If you approve:\*\*.*\n?/im, "");

function hint(item) {
  if (item.kind === "decide") { const r = item.d.options.find(o => o.key === item.d.reco); return r ? `Suggested: ${r.label}` : "Pick one option"; }
  if (item.kind === "do") { const p = parseOwnerTask(item.t.description), next = p.steps.find(s => !s.done); return next ? next.text.replace(/[*`]/g, "") : "Only you can do this"; }
  return ifApprove(item.t.description) || "Agents finished this. It needs your OK.";
}

function Item({ item, n, open, onToggle, first = false }) {
  const { act, prodById, openTask } = useContext(Ctx);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [noteOpen, setNoteOpen] = useState(false);
  const [back, setBack] = useState(false);
  const [ask, setAsk] = useState(false);
  const p = prodById[item.productId];
  const run = async (fn, msg) => { setBusy(true); setErr(""); try { await act(fn, msg); } catch (e) { setErr(e.message); } finally { setBusy(false); } };
  const answer = o => run(() => api(`/api/decisions/${item.d.id}/answer`, { method: "POST", body: { choice: o.key, note } }), `Done: ${o.label}. Agents plan it now`);
  const approve = () => run(() => api(`/api/tasks/${item.t.id}/review`, { method: "POST", body: { action: "approve", note: "" } }), "Approved: agents ship it in a minute");
  const sendBack = () => {
    if (!back) { setBack(true); return; }
    if (!note.trim()) { setErr("Say in one line what should change."); return; }
    run(() => api(`/api/tasks/${item.t.id}/review`, { method: "POST", body: { action: "changes", note } }), "Sent back: agents redo it next run");
  };
  const done = () => run(() => api(`/api/tasks/${item.t.id}/complete`, { method: "POST", body: { note, link: "" } }), "Nice. Marked done");
  const notNow = () => {
    const s = store(SNOOZE) || {}, today = new Date().toDateString();
    const ids = s.day === today ? s.ids || [] : [];
    store(SNOOZE, { day: today, ids: [...ids.filter(x => x !== item.uid), item.uid] });
    onToggle(true);
  };
  const stop = f => e => { e.stopPropagation(); f(); };
  const reco = item.d && item.d.options.find(o => o.key === item.d.reco);
  let main = null;
  if (!open) {
    if (item.kind === "decide") main = reco ? html`<button class="btn primary" disabled=${busy} title=${"Answer: " + reco.label} onClick=${stop(() => answer(reco))}>Go with it</button>` : html`<button class="btn">Choose</button>`;
    else if (item.kind === "approve") main = html`<button class="btn primary" disabled=${busy} onClick=${stop(approve)}>Approve</button>`;
    else main = item.waitsOn.length ? null : html`<button class=${"btn" + (first ? " primary" : "")} onClick=${stop(onToggle)}>Start</button>`;
  }
  const waiting = item.waitsOn.length > 0;
  return html`<li class=${"hi" + (open ? " open" : "") + (first ? " first" : "") + (waiting ? " waiting" : "")}>
    <div class="hi-row" role="button" tabIndex="0" onClick=${() => onToggle()} onKeyDown=${e => { if (e.key === "Enter" && e.target === e.currentTarget) onToggle(); }}>
      <span class="hi-n">${n}</span><span class=${"kind " + KIND[item.kind].tone}>${KIND[item.kind].label}</span>
      <span class="hi-title"><span class="hi-line">${first && html`<span class="hi-start">Start here</span>`}<b>${item.title}</b>${p ? html`<span class="muted"> · ${p.name}</span>` : null}</span>
        ${item.why && html`<span class=${"hi-whyline" + (waiting ? " wait" : "")}>${item.why}</span>`}
        ${!open && !waiting && html`<span class="hi-hint">${hint(item)}</span>`}</span>
      ${item.kind === "do" && html`<span class="hi-min">${item.min} min</span>`}
      ${main}
    </div>
    ${open && html`<div class="hi-body">
      ${item.kind === "decide" && html`<div>
        ${item.d.why && html`<p class="hi-why">Why: ${item.d.why}</p>`}
        <div class="hi-opts">${item.d.options.map(o => html`<div class=${"hi-opt" + (o.key === item.d.reco ? " reco" : "")}>
          ${o.key === item.d.reco && html`<span class="kind k-approve">Suggested</span>`}<span class="hi-opt-t">${o.label}</span>
          <button class=${"btn" + (o.key === item.d.reco ? " primary" : "")} disabled=${busy} onClick=${() => answer(o)}>Choose</button></div>`)}</div>
        ${(item.d.effort || item.d.impact) && html`<p class="hi-facts">${item.d.effort && html`<span>Your effort: <b>${item.d.effort}</b></span>`}${item.d.impact && html`<span>Impact: <b>${item.d.impact}</b></span>`}</p>`}
        ${item.d.body && html`<details class="hi-more"><summary>Read the full brief</summary><${Md} text=${item.d.body} class="body-md"/></details>`}
      </div>`}
      ${item.kind === "do" && html`<div><${TodoCard} task=${item.t}/><${TodoDetails} task=${item.t}/>
        <div class="hi-done"><span class="spacer"></span><button class="btn primary" disabled=${busy} onClick=${done}><${Icon} name="check" size=${14}/>I did it</button></div></div>`}
      ${item.kind === "approve" && html`<div>
        ${ifApprove(item.t.description) && html`<p class="hi-if"><b>If you approve:</b> ${ifApprove(item.t.description)}</p>`}
        <div class="hi-draft">${item.t.description ? html`<${Md} text=${stripApprove(item.t.description)} class="body-md"/>` : html`<span class="muted">No details.</span>`}</div>
        ${item.t.link && /^https?:/.test(item.t.link) && html`<p><a href=${item.t.link} target="_blank" rel="noopener noreferrer">Open what they made ↗</a></p>`}
        <div class="hi-done"><button class="btn" disabled=${busy} onClick=${sendBack}>${back ? "Send back with this note" : "Send back…"}</button><span class="spacer"></span>
          <button class="btn primary" disabled=${busy} onClick=${approve}><${Icon} name="check" size=${14}/>Approve</button></div>
      </div>`}
      ${(noteOpen || back) && html`<input class="input" autoFocus placeholder=${back ? "What should change? (one line)" : "A note for the agents"} value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>`}
      <${ErrorLine} error=${err}/>
      <div class="hi-links">
        <button class="linkbtn" onClick=${() => setAsk(a => !a)}><${Icon} name="chat" size=${13}/>${ask ? "Hide" : "Ask the agents"}</button>
        ${item.kind === "decide" && !noteOpen && html`<button class="linkbtn" onClick=${() => setNoteOpen(true)}>Add a note</button>`}
        <button class="linkbtn" onClick=${notNow}>Not now</button>
        ${item.t && html`<button class="linkbtn" onClick=${() => openTask(item.t.id)}>Open ticket</button>`}
      </div>
      ${ask && html`<div class="hi-ask"><${Thread} entityType=${item.d ? "decision" : "task"} entityId=${item.d ? item.d.id : item.t.id} ask=${true}/></div>`}
    </div>`}
  </li>`;
}

export function NeedsYou({ productId = null, title = "Needs you" }) {
  const { data } = useContext(Ctx);
  const [, bump] = useState(0);
  const items = ownerItems(data, productId);
  const [openUid, setOpenUid] = useState(undefined);
  const openId = openUid === undefined ? null : openUid; // v2: compact list, open on click
  return html`<section class="hbox">
    <div class="hbox-h">${title} · ${items.length}<span class="spacer"></span>${items.length > 1 ? "what unblocks the most first" : ""}</div>
    ${items.length ? html`<ol class="hlist">${items.map((it, i) => html`<${Item} key=${it.uid} item=${it} n=${i + 1} open=${it.uid === openId} first=${i === 0 && !it.waitsOn.length && items.length > 1}
        onToggle=${skip => { if (skip === true) { bump(x => x + 1); setOpenUid(null); return; } setOpenUid(it.uid === openId ? null : it.uid); }}/>`)}</ol>`
      : html`<div class="h-empty"><span class="h-empty-mark"><${Icon} name="check" size=${20}/></span>Nothing needs you. The agents keep going.</div>`}
  </section>`;
}

// ------------------------------------------------------------------ right column

export function WorkingNow({ productId = null }) {
  const { data } = useContext(Ctx);
  const runs = data.runs.filter(r => r.status === "running" && (!productId || (r.task && r.task.startsWith((data.products.find(p => p.id === productId) || {}).prefix + "-"))));
  if (!runs.length) return null;
  return html`<section class="hbox live"><div class="hbox-h">Working now</div>${runs.map(r => html`<div class="h-work">
    <${Avatar} who=${r.agent || "agent"} size=${20} pulse=${true}/>
    <div class="h-work-main"><div><b>${r.agent ? agentName(data.team, r.agent) : "An agent"}</b>${r.task ? ` · ${r.task}` : ""}<span class="muted"> · ${ago(r.startedAt).replace(" ago", "")}</span></div>
      <div class="muted">${r.step || "Starting…"}</div>
      ${r.threadUrl && html`<a class="h-small" href=${r.threadUrl} target="_blank" rel="noopener noreferrer">Watch in T3 ↗</a>`}</div>
  </div>`)}</section>`;
}

// Work the agents started on their own recommendation ("start, then tell"). One click stops and undoes it.
export function Started({ productId = null }) {
  const { data, act, prodById } = useContext(Ctx);
  const [arm, setArm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const cutoff = new Date(Date.now() - 14 * 86400e3).toISOString();
  const rows = data.decisions.filter(d => d.auto && !d.stoppedAt && (!productId || d.productId === productId)
    && (d.status !== "resolved" || new Date(d.resolvedAt || d.createdAt).toISOString() >= cutoff)).reverse();
  if (!rows.length) return null;
  const stop = async d => {
    if (arm !== d.id) { setArm(d.id); return; }
    setBusy(true); setErr("");
    try { await act(() => api(`/api/decisions/${d.id}/stop`, { method: "POST", body: { note: "" } }), "Stopped. Agents undo it in a minute"); }
    catch (e) { setErr(e.message); } finally { setBusy(false); setArm(null); }
  };
  return html`<section class="hbox"><div class="hbox-h">Started without you · ${rows.length}</div>
    ${rows.map(d => {
      const tag = d.key.toLowerCase(), ts = data.tasks.filter(t => (t.labels || []).some(l => l.toLowerCase() === tag));
      const done = ts.filter(t => t.status === "done").length, pick = d.options.find(o => d.answer && o.key === d.answer.choice);
      const p = prodById[d.productId];
      return html`<div class="h-auto"><div class="h-auto-main">
          <div class="h-auto-t">${p && html`<${Dot} color=${p.color}/>`}<b>${d.title}</b></div>
          <div class="muted" title=${d.why ? "Why: " + d.why : ""}>${ts.length ? `${done} of ${ts.length} done` : d.status === "answered" ? "agents plan it next run" : pick ? pick.label : ""}</div></div>
        <button class=${"btn" + (arm === d.id ? " danger" : "")} disabled=${busy} onClick=${() => stop(d)} title="Cancel its tasks and ask the agents to undo what went live">${arm === d.id ? "Stop and undo?" : "Stop"}</button></div>`; })}
    <${ErrorLine} error=${err}/>
    <div class="h-note">Agent-only, free and reversible. Nothing here costs money or posts as you.</div>
  </section>`;
}

export function PlanToday({ productId = null }) {
  const { data, prodById, openTask } = useContext(Ctx);
  const tasksByKey = Object.fromEntries(data.tasks.map(t => [t.key, t]));
  const rows = (data.plan || []).map(s => ({ ...s, items: s.items.filter(i => !productId || i.productId === productId) }))
    .filter(s => !productId || s.items.length);
  if (!rows.length) return null;
  return html`<section class="hbox"><div class="hbox-h">Agents' plan today</div>
    ${rows.map(s => html`<div class="h-plan"><span class="h-time">${s.time}</span><div class="h-plan-main">
      ${s.kind === "email" ? html`<span class="muted">Email you what's left</span>`
        : s.kind === "chase-morning" ? html`<span class="muted">Chaser picks today's few for you</span>`
        : s.kind === "chase-evening" ? html`<span class="muted">Chaser scores your day</span>`
        : s.items.length ? s.items.slice(0, 4).map(i => html`<button class="linkbtn h-plan-item" onClick=${() => tasksByKey[i.key] && openTask(tasksByKey[i.key].id)}>
            ${prodById[i.productId] && html`<${Dot} color=${prodById[i.productId].color}/>`}<span>${i.key} ${i.title}</span>${i.blocked ? html`<span class="muted"> (blocked)</span>` : null}</button>`)
        : html`<span class="muted">Check for new work</span>`}
      ${s.items.length > 4 ? html`<span class="muted">+${s.items.length - 4} more</span>` : null}</div></div>`)}
    <div class="h-note">A forecast from the queue. The agents decide in each run.</div>
  </section>`;
}

export function Shipped({ productId = null, since = 36, title = "Shipped since yesterday" }) {
  const { data } = useContext(Ctx);
  const cutoff = new Date(Date.now() - since * 3600e3).toISOString();
  const done = data.tasks.filter(t => t.status === "done" && t.completedAt && new Date(t.completedAt).toISOString() >= cutoff && (!productId || t.productId === productId))
    .sort((a, b) => b.completedAt.localeCompare(a.completedAt));
  return html`<section class="hbox"><div class="hbox-h">${title} · ${done.length}</div>
    ${done.length ? done.slice(0, 6).map(t => html`<div class="h-ship"><${Icon} name="check" size=${13}/><span class="h-ship-t">${t.title}</span>
      ${t.link && /^https?:/.test(t.link) ? html`<a href=${t.link} target="_blank" rel="noopener noreferrer" title="Open">↗</a>` : null}</div>`)
      : html`<div class="muted">Nothing yet.</div>`}
    ${done.length > 6 ? html`<a class="h-small" href="#/progress">+${done.length - 6} more on Progress</a>` : null}
  </section>`;
}

// ------------------------------------------------------------------ top

function greeting() { const h = new Date().getHours(); return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"; }

export function RunNow() {
  const { data, act } = useContext(Ctx);
  const [busy, setBusy] = useState(false);
  const live = data.runs.some(r => r.status === "running" && !r.task);
  const go = async () => { setBusy(true); try { await act(() => api("/api/runs/trigger", { method: "POST", body: { job: "work" } }), "Agents started"); } catch (_) {} finally { setBusy(false); } };
  return html`<button class="btn" disabled=${busy || live || !data.webhookConfigured} onClick=${go} title="Start a work run now">
    <${Icon} name="bolt" size=${14}/>${live ? "Running…" : "Run now"}</button>`;
}

// The Claude budget (gtm/budget.py): a reached limit (every start waits for its reset), or why scheduled runs
// wait their turn (the owner is busy in Claude, or the agents are ahead of their weekly share).
export const budgetWait = data => {
  const b = data.budget;
  if (!b) return null;
  const hm = u => new Date(u).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (b.limit) return { limit: true, until: hm(b.limit.until), short: `Waiting for Claude · until ${hm(b.limit.until)}`,
    head: `Claude's ${b.limit.kind} limit is reached.`, rest: `Agents wait until ${hm(b.limit.until)}, then carry on by themselves. Nothing to do.` };
  if (b.hold) return { limit: false, short: "Waiting their turn", head: "Claude budget:", rest: b.hold + "." };
  return null;
};

export function AutopilotPill() {
  const { data } = useContext(Ctx);
  const s = data.schedule || {}, next = nextRun(s), w = budgetWait(data);
  if ((data.control || {}).paused) return html`<a class="h-pill" href="#/team/agents" title="Resume with the button at the top"><span class="pause-ico" style="color:var(--gold-ink)"></span>Agents paused</a>`;
  if (w && w.limit) return html`<a class="h-pill" href="#/team/agents" title=${w.head + " " + w.rest}><span class="pause-ico" style="color:var(--gold-ink)"></span>${w.short}</a>`;
  return html`<a class="h-pill" href="#/progress" title=${w ? w.head + " " + w.rest : "Autopilot settings on Progress"}><span class=${"pill-dot" + (s.enabled && s.autopilot ? " on" : "")}></span>
    ${s.enabled ? `Autopilot ${s.autopilot ? "on" : "off"}${w ? " · waiting their turn" : next ? ` · next ${next}` : ""}` : "Agents paused"}</a>`;
}

function Kpis({ pid = null }) {
  const { data } = useContext(Ctx);
  const ov = useOverview();
  if (!ov) return html`<div class="h-kpis"><div class="h-kpi muted">Loading numbers…</div></div>`;
  const by = Object.fromEntries((ov.portfolio || []).map(m => [m.key, m]));
  const tiles = [];
  if (by.sessions && !pid) tiles.push(html`<a class="h-kpi" href="#/analytics"><span class="h-kl">Visitors · 30 days</span><b>${nf(by.sessions.current)}</b>${delta(by.sessions)}<${Spark} series=${by.sessions.series}/></a>`);
  if (by.organic_impressions && !pid) tiles.push(html`<a class="h-kpi" href="#/analytics"><span class="h-kl">Google impressions</span><b>${nf(by.organic_impressions.current)}</b>${delta(by.organic_impressions)}<${Spark} series=${by.organic_impressions.series}/></a>`);
  data.products.filter(p => p.status === "active" && !p.hideNumbers && (!pid || p.id === pid)).forEach(p => {
    const g = goalPace(p, ov.products[p.id] && ov.products[p.id].goal);
    if (!g) return;
    tiles.push(html`<a class="h-kpi" href=${"#/product/" + p.id}><span class="h-kl"><${Dot} color=${p.color}/>${p.name} · ${nf(g.target)} ${g.label.toLowerCase()}</span>
      <b>${nf(g.cur)} <span class="muted h-of">/ ${nf(g.target)}</span></b>
      <div class=${"h-bar" + (g.onPace === false ? " warn" : "")}><i style=${`width:${Math.max(2, g.pct * 100)}%`}></i></div>
      <span class=${"h-pace" + (g.onPace === false ? " behind" : "")}>${g.onPace === false ? "behind pace" : g.onPace ? "on pace" : ""}${g.daysLeft !== null ? ` · ${g.daysLeft} days left` : ""}</span></a>`);
  });
  return html`<div class="h-kpis">${tiles}</div>`;
}

// "Your PC was off 09:12–14:40: missed 2 runs" (shown for 12 hours).
function Outage() {
  const { data } = useContext(Ctx);
  const o = (data.outages || [])[0];
  if (!o || Date.now() - new Date(o.createdAt).getTime() > 12 * 3600e3) return null;
  return html`<div class="h-outage"><span class="h-outage-i">⏻</span><span>${o.text}</span><span class="muted">${ago(o.createdAt)}</span></div>`;
}

// "globex.example/fr returns 404 · GLO-11 fixes it" (from the production check, gtm/health.py).
function Down() {
  const { data } = useContext(Ctx);
  const down = (data.health && data.health.down) || [];
  if (!down.length) return null;
  return html`${down.map(d => html`<div class="h-outage down"><span class="h-outage-i">!</span>
    <span><b>${d.url.replace(/^https?:\/\//, "")}</b> ${d.problem}${d.task ? ` · ${d.task} fixes it in the next run` : ""}</span><span class="muted">${ago(d.since)}</span></div>`)}`;
}

// The Chaser's strip: today's few, ticked as you clear them, the streak and the last 7 days.
export function ChaserToday() {
  const { data, openTask } = useContext(Ctx);
  const c = data.chaser;
  if (!c || !c.on) return null;
  const t = c.today, byKey = Object.fromEntries(data.tasks.map(x => [x.key, x]));
  const quiet = c.quietUntil && new Date(c.quietUntil) > new Date();
  const left = t.open.length, n = t.picked.length;
  const msg = quiet ? `Quiet until ${fmtTime(c.quietUntil)}` : !n ? (t.result === "clean" ? "Nothing to chase today" : `Picks your few at ${c.morning}`)
    : !left ? "Done for today" : `${n - left} of ${n} done · next chase in ≤${c.chaseEveryHours} h`;
  const moved = (c.triage || {}).movedThisWeek || 0;
  return html`<section class="hchase" aria-label="The Chaser">
    <div class="hchase-who"><${Avatar} who="chaser" size=${22}/><b>Chaser</b><span class="muted">${msg}${moved ? ` · ${moved} handed to agents this week` : ""}</span></div>
    ${n ? html`<div class="hchase-picks">${t.picked.map(k => {
      const done = t.done.includes(k), task = byKey[k];
      return html`<button class=${"hchase-k" + (done ? " done" : "")} disabled=${!task} onClick=${() => task && openTask(task.id)}
        title=${task ? task.title : k}>${done ? html`<${Icon} name="check" size=${12}/>` : null}${k}</button>`;
    })}</div>` : null}
    <span class="spacer"></span>
    <div class="hchase-streak" title=${`Best ${c.best} · cleared ${c.cleared} so far`}>
      <span class="hchase-week" aria-label="Last 7 days">${c.week.map(r => html`<i class=${r || "none"} title=${r || "no list"}></i>`)}</span>
      <b>${c.streak}</b><span class="muted">day streak</span></div>
  </section>`;
}

export function HomeView() {
  const { data, product } = useContext(Ctx);
  const pid = product && product !== "all" ? product : null;
  const items = ownerItems(data, pid);
  const [focus, setFocus] = useState(null);
  const [more, setMore] = useState(() => !!store("gtm.home.more"));
  const since = new Date(Date.now() - 36 * 3600e3).toISOString();
  const shipped = data.tasks.filter(t => t.status === "done" && t.completedAt && new Date(t.completedAt).toISOString() >= since).length;
  useEffect(() => { // #/home?focus=today (the Chaser's email button) opens Focus mode on today's list
    const want = (new URLSearchParams(location.hash.split("?")[1] || "")).get("focus");
    if (!want) return;
    const pl = piles(data, items), q = want === "quick" ? pl.quick : pl.today.length ? pl.today : pl.quick;
    if (q.length) setFocus({ queue: q, start: 0 });
    history.replaceState(null, "", location.hash.split("?")[0]);
  }, []);
  const toggleMore = e => { setMore(e.target.open); store("gtm.home.more", e.target.open ? 1 : 0); };
  return html`<div class="page home">
    <header class="h-head">
      <div><h1>${greeting()}</h1>
        <p class="muted">${shipped ? `Agents shipped ${shipped} since yesterday.` : "The agents keep going."}</p></div>
      <span class="spacer"></span><${AutopilotPill}/><${RunNow}/>
    </header>
    <${Outage}/><${Down}/>
    <div class="h-cols">
      <${FocusHome} items=${items} onFocus=${(queue, start = 0) => queue.length && setFocus({ queue, start })}/>
      <div class="h-side"><${WorkingNow} productId=${pid}/><${Started} productId=${pid}/><${Shipped} productId=${pid}/></div>
    </div>
    <details class="fx-numbers" open=${more} onToggle=${toggleMore}><summary>Numbers and the agents' plan</summary>
      <${Kpis} pid=${pid}/><${PlanToday} productId=${pid}/></details>
    ${focus ? html`<${FocusMode} queue=${focus.queue} start=${focus.start} items=${items} onClose=${() => setFocus(null)}/>` : null}
  </div>`;
}
