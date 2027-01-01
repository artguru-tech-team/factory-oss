// Three inbox layouts to compare: Split (Linear), Focus (one at a time), Triage (Attio table).
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, fmtDate, store } from "../lib.js";
import { Ctx, Icon, Dot, Empty, ErrorLine } from "../components.js";
import { Topbar } from "./inbox.js";
import { RunButton } from "./misc.js";
import { Thread } from "../panel.js";
import { TodoCard, TodoDetails, parseOwnerTask } from "../steps.js";

const TYPE = {
  decision: { label: "Decide", tone: "t-decision" },
  review: { label: "Review", tone: "t-review" },
  move: { label: "Your move", tone: "t-move" },
  brief: { label: "Brief", tone: "t-brief" },
};
const ORDER = { decision: 0, review: 1, move: 2, brief: 3 };

function useItems() {
  const { data, inScope } = useContext(Ctx);
  const items = [];
  data.decisions.filter(d => d.status === "open" && inScope(d)).forEach(d => items.push({ type: "decision", uid: "d" + d.id, key: d.key, title: d.title, productId: d.productId, projectId: d.projectId, createdAt: d.createdAt, by: d.createdBy, d }));
  data.tasks.filter(t => t.status === "review" && inScope(t)).forEach(t => items.push({ type: "review", uid: "t" + t.id, key: t.key, title: t.title, productId: t.productId, projectId: t.projectId, createdAt: t.updatedAt, by: t.agent || t.createdBy, t }));
  data.tasks.filter(t => t.status === "owner" && inScope(t)).forEach(t => items.push({ type: "move", uid: "t" + t.id, key: t.key, title: t.title, productId: t.productId, projectId: t.projectId, createdAt: t.updatedAt, by: t.agent || t.createdBy, t }));
  data.reports.filter(r => !r.readAt && inScope(r)).forEach(r => items.push({ type: "brief", uid: "r" + r.id, key: r.kind === "weekly" ? "Weekly" : "Daily", title: r.title, productId: r.productId, projectId: null, createdAt: r.createdAt, by: "", r }));
  items.sort((a, b) => ORDER[a.type] - ORDER[b.type] || a.createdAt.localeCompare(b.createdAt));
  return items;
}

const Badge = ({ type }) => html`<span class=${"tbadge " + TYPE[type].tone}>${TYPE[type].label}</span>`;

function Context({ item }) {
  const { prodById, projById, go } = useContext(Ctx);
  const p = prodById[item.productId];
  const proj = item.projectId ? projById[item.projectId] : null;
  return html`<span class="ctx">
    ${p ? html`<span class="chip"><${Dot} color=${p.color}/>${p.name}</span>` : html`<span class="chip">All products</span>`}
    ${proj && html`<a class="chip accent" href=${`#/projects/${proj.id}`} onClick=${e => { e.preventDefault(); e.stopPropagation(); go({ view: "projects", id: proj.id }); }}>${proj.name}</a>`}
  </span>`;
}

// One-line summary of what the agent recommends / what the owner is asked to do.
function ask(item) {
  if (item.type === "decision") {
    const r = item.d.options.find(o => o.key === item.d.reco);
    return r ? r.label : "Choose an option";
  }
  if (item.type === "move") {
    const p = parseOwnerTask(item.t.description), left = p.steps.filter(s => !s.done).length;
    return p.steps.length ? `${left} step${left === 1 ? "" : "s"} left${p.minutes ? ` · ${p.minutes.replace(/^~/, "")}` : ""}` : "Do it yourself";
  }
  return { review: "Approve the draft", brief: "Read" }[item.type];
}

// One plain sentence: what the owner has to do with this item.
const JOB = {
  decision: "Pick one option below. Agents plan the work from your choice.",
  review: "Read the draft, then Approve it or Request changes.",
  move: "Only you can do this. Tick each step, then press Mark done.",
  brief: "Read it, then Mark read.",
};
const Job = ({ item }) => html`<div class=${"job " + TYPE[item.type].tone}><b>Your job:</b> ${JOB[item.type]}</div>`;

// Ask the agent about any item except briefs.
function Ask({ item }) {
  if (item.type === "brief") return null;
  const [entityType, entityId] = item.type === "decision" ? ["decision", item.d.id] : ["task", item.t.id];
  return html`<section class="ix-ask"><div class="ix-ask-head"><${Icon} name="agent" size=${14}/>Ask the agent</div>
    <${Thread} key=${item.uid} entityType=${entityType} entityId=${entityId} ask=${true}/></section>`;
}

// The full content of an item.
function Body({ item }) {
  const { openTask } = useContext(Ctx);
  if (item.type === "decision") {
    const d = item.d, reco = d.options.find(o => o.key === d.reco);
    return html`<div>
      ${reco && html`<div class="reco"><b>Recommended: ${reco.label}</b>${d.why ? html` — ${d.why}` : null}</div>`}
      ${(d.effort || d.impact) && html`<div class="facts">${d.effort && html`<span>Effort <b>${d.effort}</b></span>`}${d.impact && html`<span>Impact <b>${d.impact}</b></span>`}${d.expiresOn && html`<span>Expires <b>${fmtDate(d.expiresOn)}</b></span>`}</div>`}
      ${d.body ? html`<${Md} text=${d.body} class="body-md"/>` : null}
    </div>`;
  }
  if (item.type === "brief") return html`<${Md} text=${item.r.body} class="body-md"/>`;
  const t = item.t;
  if (item.type === "move") return html`<div><${TodoCard} task=${t}/><${TodoDetails} task=${t}/></div>`;
  return html`<div>
    ${t.description ? html`<${Md} text=${t.description} class="body-md"/>` : html`<div class="muted">No description.</div>`}
    <button class="btn ghost" style="margin-top:8px" onClick=${() => openTask(t.id)}><${Icon} name="right" size=${14}/>Open ${t.key}</button>
  </div>`;
}

// The owner's actions for an item. `size` = "lg" for the focus layout.
function Actions({ item, size = "", onDone }) {
  const { act } = useContext(Ctx);
  const [note, setNote] = useState("");
  const [link, setLink] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const run = async (fn, msg) => {
    setBusy(true); setErr("");
    try { await act(fn, msg); onDone && onDone(); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const b = "btn " + size;
  if (item.type === "decision") {
    const d = item.d;
    return html`<div class="acts">
      <input class="input" placeholder="Note for the agents (optional, overrides the plan)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>
      <div class="acts-row">${d.options.map(o => html`<button class=${b + (o.key === d.reco ? " primary" : "")} disabled=${busy}
        onClick=${() => run(() => api(`/api/decisions/${d.id}/answer`, { method: "POST", body: { choice: o.key, note } }), `${d.key}: ${o.label}`)}>${o.label}</button>`)}</div>
      <${ErrorLine} error=${err}/></div>`;
  }
  if (item.type === "review") {
    const t = item.t;
    const send = action => {
      if (action === "changes" && !note.trim()) { setErr("Say what should change first."); return; }
      run(() => api(`/api/tasks/${t.id}/review`, { method: "POST", body: { action, note } }), action === "approve" ? `${t.key} approved` : `${t.key} sent back`);
    };
    return html`<div class="acts">
      <input class="input" placeholder="Note (required to send back)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>
      <div class="acts-row"><button class=${b} disabled=${busy} onClick=${() => send("changes")}>Request changes</button>
        <button class=${b + " primary"} disabled=${busy} onClick=${() => send("approve")}>Approve</button></div>
      <${ErrorLine} error=${err}/></div>`;
  }
  if (item.type === "move") {
    const t = item.t;
    return html`<div class="acts">
      <input class="input" placeholder="Paste a link to the result, if there is one (optional)" value=${link} onInput=${e => setLink(e.target.value)} aria-label="Link"/>
      <div class="acts-row"><button class=${b + " primary"} disabled=${busy}
        onClick=${() => run(() => api(`/api/tasks/${t.id}/complete`, { method: "POST", body: { link, note } }), `${t.key} done`)}><${Icon} name="check" size=${14}/>Mark done</button></div>
      <${ErrorLine} error=${err}/></div>`;
  }
  return html`<div class="acts"><div class="acts-row"><button class=${b + " primary"} disabled=${busy}
    onClick=${() => run(() => api(`/api/reports/${item.r.id}/read`, { method: "POST", body: {} }), "Marked read")}>Mark read</button></div></div>`;
}

// ------------------------------------------------------------------ A. Split (Linear inbox)
function Split({ items }) {
  const [sel, setSel] = useState(items[0] ? items[0].uid : null);
  const cur = items.find(i => i.uid === sel) || items[0];
  const idx = cur ? items.indexOf(cur) : -1;
  useEffect(() => {
    const key = e => {
      if (/INPUT|TEXTAREA/.test(document.activeElement.tagName)) return;
      if ((e.key === "j" || e.key === "ArrowDown") && items[idx + 1]) { e.preventDefault(); setSel(items[idx + 1].uid); }
      if ((e.key === "k" || e.key === "ArrowUp") && items[idx - 1]) { e.preventDefault(); setSel(items[idx - 1].uid); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [idx, items]);
  const next = () => { const n = items[idx + 1] || items[idx - 1]; setSel(n ? n.uid : null); };
  return html`<div class="split ix-split">
    <nav class="split-list" aria-label="Inbox items">${items.map(i => html`<button class="ix-row" aria-current=${cur && i.uid === cur.uid} onClick=${() => setSel(i.uid)}>
      <div class="ix-row-top"><${Badge} type=${i.type}/><span class="mono muted">${i.key}</span><span class="muted ix-age">${ago(i.createdAt)}</span></div>
      <div class="ix-row-title">${i.title}</div>
      <div class="ix-row-ask">${ask(i)}</div>
    </button>`)}</nav>
    <article class="split-read ix-detail">${cur && html`
      <div class="ix-detail-head"><${Badge} type=${cur.type}/><span class="mono muted">${cur.key}</span><${Context} item=${cur}/>
        <span class="muted">${ago(cur.createdAt)}${cur.by ? ` · by ${cur.by}` : ""}</span></div>
      <h2 class="ix-detail-title">${cur.title}</h2>
      <${Job} item=${cur}/>
      <div class="ix-detail-body"><${Body} item=${cur}/></div>
      <div class="ix-detail-acts"><${Actions} key=${cur.uid} item=${cur} onDone=${next}/></div>
      <${Ask} item=${cur}/>
      <div class="muted ix-hint">j / k to move between items</div>`}
    </article>
  </div>`;
}

// ------------------------------------------------------------------ B. Focus (one at a time)
function Focus({ items }) {
  const [skipped, setSkipped] = useState([]);
  const queue = items.filter(i => !skipped.includes(i.uid)).concat(items.filter(i => skipped.includes(i.uid)));
  const cur = queue[0];
  const total = items.length;
  const [doneCount, setDoneCount] = useState(0);
  const pct = total + doneCount ? (doneCount / (total + doneCount)) * 100 : 0;
  return html`<div class="page ix-focus">
    <div class="ix-progress"><span><b>${total}</b> left${doneCount ? ` · ${doneCount} done this session` : ""}</span><div class="progress wide"><i style=${`width:${pct}%`}></i></div></div>
    ${cur && html`<article class="ix-focus-card">
      <div class="ix-detail-head"><${Badge} type=${cur.type}/><span class="mono muted">${cur.key}</span><${Context} item=${cur}/><span class="muted">${ago(cur.createdAt)}</span></div>
      <h2 class="ix-focus-title">${cur.title}</h2>
      <${Job} item=${cur}/>
      <div class=${"ix-focus-body" + (cur.type === "move" ? " move" : "")}><${Body} item=${cur}/></div>
      <${Actions} key=${cur.uid} item=${cur} size="lg" onDone=${() => setDoneCount(n => n + 1)}/>
      <${Ask} item=${cur}/>
      ${total > 1 && html`<button class="btn ghost ix-skip" onClick=${() => setSkipped(s => [...s.filter(x => x !== cur.uid), cur.uid])}>Skip for now<${Icon} name="right" size=${14}/></button>`}
    </article>`}
    ${queue.length > 1 && html`<div class="ix-upnext"><div class="muted">Up next</div>${queue.slice(1, 4).map(i => html`<div class="ix-upnext-row"><${Badge} type=${i.type}/>${i.title}</div>`)}
      ${queue.length > 4 ? html`<div class="muted">+${queue.length - 4} more</div>` : null}</div>`}
  </div>`;
}

// ------------------------------------------------------------------ C. Triage (Attio table)
function Triage({ items }) {
  const { act } = useContext(Ctx);
  const [open, setOpen] = useState(null);
  const withReco = items.filter(i => i.type === "decision" && i.d.reco);
  const acceptAll = async () => {
    if (!window.confirm(`Accept the recommendation on ${withReco.length} decision${withReco.length > 1 ? "s" : ""}?`)) return;
    for (const i of withReco) {
      try { await act(() => api(`/api/decisions/${i.d.id}/answer`, { method: "POST", body: { choice: i.d.reco, note: "" } })); } catch (_) { break; }
    }
  };
  const quick = i => {
    if (i.type === "decision" && i.d.reco) return act(() => api(`/api/decisions/${i.d.id}/answer`, { method: "POST", body: { choice: i.d.reco, note: "" } }), `${i.key}: ${ask(i)}`);
    if (i.type === "review") return act(() => api(`/api/tasks/${i.t.id}/review`, { method: "POST", body: { action: "approve", note: "" } }), `${i.key} approved`);
    if (i.type === "brief") return act(() => api(`/api/reports/${i.r.id}/read`, { method: "POST", body: {} }), "Marked read");
    setOpen(i.uid); return null;
  };
  const quickLabel = i => i.type === "decision" ? (i.d.reco ? "Accept" : "Open") : i.type === "review" ? "Approve" : i.type === "brief" ? "Read" : "Open";
  return html`<div class="page wide">
    ${withReco.length > 1 && html`<div class="ix-bulk"><span><b>${withReco.length}</b> decisions have a recommendation.</span>
      <button class="btn" onClick=${acceptAll}><${Icon} name="check" size=${14}/>Accept all recommendations</button></div>`}
    <div class="table-wrap"><table class="table ix-table">
      <thead><tr><th style="width:96px">Type</th><th>Item</th><th>Agent recommends</th><th>Effort</th><th>Impact</th><th style="width:150px"></th></tr></thead>
      <tbody>${items.map(i => html`
        <tr class="click" onClick=${() => setOpen(open === i.uid ? null : i.uid)}>
          <td><${Badge} type=${i.type}/></td>
          <td><div class="name">${i.title}</div><div class="sub"><span class="mono">${i.key}</span> · ${ago(i.createdAt)}</div></td>
          <td>${ask(i)}</td>
          <td class="sub">${i.type === "decision" ? i.d.effort || "—" : "—"}</td>
          <td class="sub">${i.type === "decision" ? i.d.impact || "—" : "—"}</td>
          <td style="text-align:right;white-space:nowrap" onClick=${e => e.stopPropagation()}>
            <button class="btn primary" onClick=${() => quick(i)}>${quickLabel(i)}</button>
            <button class="btn ghost" aria-label="Details" aria-expanded=${open === i.uid} onClick=${() => setOpen(open === i.uid ? null : i.uid)}><${Icon} name="chevron" size=${14}/></button>
          </td>
        </tr>
        ${open === i.uid && html`<tr class="ix-expand"><td></td><td colspan="5"><${Job} item=${i}/><${Body} item=${i}/><${Actions} key=${i.uid} item=${i} onDone=${() => setOpen(null)}/><${Ask} item=${i}/></td></tr>`}`)}
      </tbody></table></div>
  </div>`;
}

// ------------------------------------------------------------------ switcher
const VARIANTS = [{ id: "split", label: "A · Split" }, { id: "focus", label: "B · Focus" }, { id: "triage", label: "C · Triage" }];

export function InboxView() {
  const { newTask } = useContext(Ctx);
  const items = useItems();
  const fromUrl = new URLSearchParams((location.hash.split("?")[1]) || "").get("layout");
  const saved = fromUrl || store("gtm.inboxVariant");
  const [v, setV] = useState(VARIANTS.some(x => x.id === saved) ? saved : "split");
  const pick = id => { setV(id); store("gtm.inboxVariant", id); };
  const Layout = { split: Split, focus: Focus, triage: Triage }[v];
  return html`<${Topbar} title=${html`Inbox <span class="count quiet" style="margin-left:4px">${items.length}</span>`}>
      <div class="seg" role="group" aria-label="Inbox layout">${VARIANTS.map(x => html`<button aria-pressed=${v === x.id} onClick=${() => pick(x.id)} style="padding:3px 10px">${x.label}</button>`)}</div>
      <button class="btn" onClick=${() => newTask()}><${Icon} name="plus" size=${14}/>New task</button>
      <${RunButton} job="work" label="Run agents" primary=${true}/>
    <//>
    <div class="content" style=${v === "split" ? "overflow:hidden" : ""}>
      ${items.length ? html`<${Layout} items=${items}/>` : html`<div class="page"><${Empty} title="Inbox zero">Nothing needs you right now. Agents are working.<//></div>`}
    </div>`;
}
