// Board (kanban with drag and drop) and Tasks (grouped list).
import { useContext, useState } from "../vendor/hooks.module.js";
import { html, api, STATUSES, fmtDate, ago, overdue, statusLabel, store } from "../lib.js";
import { Ctx, Icon, StatusIcon, PriorityIcon, Avatar, Dot, Empty } from "../components.js";
import { Topbar } from "./inbox.js";

const BOARD_COLS = STATUSES.filter(s => s.id !== "canceled");
const DONE_DAYS = 14;

function visibleTasks(data, inScope) {
  const cutoff = Date.now() - DONE_DAYS * 86400e3;
  return data.tasks.filter(t => inScope(t) && t.status !== "canceled"
    && !(t.status === "done" && t.completedAt && new Date(t.completedAt).getTime() < cutoff));
}
const bySort = (a, b) => a.sort - b.sort || a.id - b.id;

// "Waiting" isn't a status: it's the To do tasks nobody can move yet (gtm/flow.py `parked`), shown apart and
// folded, so To do only holds work an agent can start now.
const WAITING = { id: "waiting", label: "Waiting" };
const HOLD_LABELS = ["blocked", "waiting", "scheduled"];

function columns(statuses, tasks, parked) {
  // what waits on another task first (the owner may be able to free it), then the next to wake up
  const byWake = (a, b) => !parked[a.id].on.length - !parked[b.id].on.length
    || (parked[a.id].until || "9").localeCompare(parked[b.id].until || "9") || bySort(a, b);
  return statuses.flatMap(s => {
    const items = tasks.filter(t => t.status === s.id).sort(bySort);
    return s.id !== "todo" ? [{ ...s, items }] : [
      { ...s, items: items.filter(t => !parked[t.id]) },
      { ...WAITING, items: items.filter(t => parked[t.id]).sort(byWake) }];
  });
}

const waitText = w => (w.on.length ? `after ${w.on.join(", ")}` : w.until ? `wakes ${fmtDate(w.until)}` : "on hold");

function useFold() {
  const [open, setOpen] = useState(store("gtm.waiting") === "open");
  return [open, () => { store("gtm.waiting", open ? "folded" : "open"); setOpen(!open); }];
}

// The folded column in two lines: what wakes up by itself, and what the owner can free now.
function WaitingSummary({ items }) {
  const { data, openTask } = useContext(Ctx);
  if (!items.length) return html`<div class="muted wait-sum">Nothing on hold</div>`;
  const parked = data.parked;
  const keys = [...new Set(items.flatMap(t => parked[t.id].on))];
  const yours = data.tasks.filter(t => keys.includes(t.key) && ["owner", "review"].includes(t.status));
  const alone = items.filter(t => !yours.some(y => parked[t.id].on.includes(y.key)));
  const next = alone.map(t => parked[t.id].until).filter(Boolean).sort()[0];
  return html`<div class="wait-sum">
    ${alone.length ? html`<p><b>${alone.length}</b> wake up by themselves${next ? html`<br/><span class="muted">next: ${fmtDate(next)}</span>` : null}</p>` : null}
    ${yours.length ? html`<p><b>${items.length - alone.length}</b> wait for you:</p>
      ${yours.map(t => html`<button class="chip" onClick=${() => openTask(t.id)} title=${t.title}>${t.key}</button>`)}` : null}
  </div>`;
}

function ViewToggle({ view }) {
  const { go } = useContext(Ctx);
  return html`<div class="seg" role="group" aria-label="Layout">
    <button aria-pressed=${view === "board"} onClick=${() => go({ view: "board" })} title="Board"><${Icon} name="board" size=${15}/></button>
    <button aria-pressed=${view === "tasks"} onClick=${() => go({ view: "tasks" })} title="List"><${Icon} name="list" size=${15}/></button>
  </div>`;
}

function Card({ t, wait, onDragStart, onDragEnd, onDragOver, dropPos, dragging }) {
  const { openTask, projById } = useContext(Ctx);
  const proj = t.projectId ? projById[t.projectId] : null;
  return html`<div class=${"tcard" + (dragging ? " dragging" : "") + (dropPos ? " drop-" + dropPos : "")}
      draggable="true" onDragStart=${onDragStart} onDragEnd=${onDragEnd} onDragOver=${onDragOver}
      onClick=${() => openTask(t.id)} tabIndex="0" onKeyDown=${e => { if (e.key === "Enter") openTask(t.id); }}
      role="button" aria-label=${`${t.key} ${t.title}`}>
    <div class="tcard-top"><span class="mono">${t.key}</span><${Avatar} who=${t.assignee} name=${t.agent} size=${18}/></div>
    <div class="tcard-title">${t.title}</div>
    <div class="tcard-meta">
      ${t.priority ? html`<${PriorityIcon} p=${t.priority}/>` : null}
      ${proj && html`<span class="chip"><${Icon} name="project" size=${11}/>${proj.name}</span>`}
      ${t.labels.slice(0, 2).map(l => html`<span class="chip">${l}</span>`)}
      ${wait ? html`<span class="due"><${Icon} name="calendar" size=${11}/> ${waitText(wait)}</span>`
        : t.dueDate && html`<span class=${"due" + (overdue(t.dueDate) && t.status !== "done" ? " late" : "")}><${Icon} name="calendar" size=${11}/> ${fmtDate(t.dueDate)}</span>`}
      ${t.commentCount ? html`<span><${Icon} name="comment" size=${11}/> ${t.commentCount}</span>` : null}
    </div>
  </div>`;
}

function NewInline({ status, onDone }) {
  const { act, defaultProduct } = useContext(Ctx);
  const [title, setTitle] = useState("");
  const submit = async () => {
    if (!title.trim()) { onDone(); return; }
    try {
      await act(() => api("/api/tasks", { method: "POST", body: { productId: defaultProduct, title, status, assignee: status === "owner" ? "owner" : "agent" } }), "Task created");
      setTitle("");
    } catch (_) { /* toast; keep text */ }
  };
  return html`<div class="col-new"><input class="input" autoFocus placeholder="Task title, then Enter" value=${title}
    onInput=${e => setTitle(e.target.value)} onKeyDown=${e => { if (e.key === "Enter") submit(); if (e.key === "Escape") onDone(); }}
    onBlur=${() => { if (!title.trim()) onDone(); }} aria-label=${`New task in ${statusLabel(status)}`}/></div>`;
}

export function BoardView() {
  const { data, inScope, act, flash } = useContext(Ctx);
  const [open, toggle] = useFold();
  const [drag, setDrag] = useState(null);     // task id
  const [drop, setDrop] = useState(null);     // {status, beforeId|null}
  const [adding, setAdding] = useState(null); // status
  const tasks = visibleTasks(data, inScope);
  const parked = data.parked || {};
  const cols = columns(BOARD_COLS, tasks, parked);

  const overCard = (e, col, t) => {
    if (col.id === WAITING.id) return;
    e.preventDefault(); e.stopPropagation();
    const r = e.currentTarget.getBoundingClientRect();
    const after = e.clientY > r.top + r.height / 2;
    const idx = col.items.findIndex(x => x.id === t.id);
    const next = after ? col.items[idx + 1] : t;
    setDrop({ status: col.id, beforeId: next ? next.id : null });
  };
  const doDrop = async (e, col) => {
    e.preventDefault();
    const id = drag; const target = drop && drop.status === col.id ? drop : { status: col.id, beforeId: null };
    setDrag(null); setDrop(null);
    if (!id) return;
    const items = col.items.filter(x => x.id !== id);
    const i = target.beforeId ? items.findIndex(x => x.id === target.beforeId) : items.length;
    const prev = items[i - 1], next = items[i];
    const sort = prev && next ? (prev.sort + next.sort) / 2 : prev ? prev.sort + 1000 : next ? next.sort - 1000 : 0;
    const t = data.tasks.find(x => x.id === id);
    const wake = col.id === "todo" && parked[id]; // out of Waiting: start it now, unless another task is in its way
    if (wake && wake.on.length) { flash(`${t.key} still waits for ${wake.on.join(", ")}`); return; }
    if (!wake && t.status === col.id && Math.abs(t.sort - sort) < 1e-9) return;
    const body = { status: col.id, sort, ...(wake ? { labels: t.labels.filter(l => !HOLD_LABELS.includes(l.toLowerCase())) } : {}) };
    try { await act(() => api(`/api/tasks/${id}`, { method: "PATCH", body }), wake || t.status !== col.id ? `${t.key} → ${col.label}` : null); }
    catch (_) { /* toast */ }
  };

  return html`<${Topbar} title="Board"><${ViewToggle} view="board"/><//>
  <div class="content"><div class="board">
    ${cols.map(col => col.id === WAITING.id ? html`<section class="col col-wait" aria-label=${col.label}>
      <div class="col-head"><${StatusIcon} status=${col.id}/>${col.label}<span class="n">${col.items.length}</span>
        <button class="btn ghost" onClick=${toggle} aria-expanded=${open} aria-label=${open ? "Fold Waiting" : "Show the waiting tasks"} title=${open ? "Fold" : "Show all"}><${Icon} name=${open ? "chevron-up" : "chevron-down"} size=${14}/></button></div>
      ${!open ? html`<${WaitingSummary} items=${col.items}/>` : html`<div class="col-body">
        ${col.items.map(t => html`<${Card} key=${t.id} t=${t} wait=${parked[t.id]} dragging=${drag === t.id}
          onDragStart=${e => { setDrag(t.id); e.dataTransfer.effectAllowed = "move"; try { e.dataTransfer.setData("text/plain", t.key); } catch (_) {} }}
          onDragEnd=${() => { setDrag(null); setDrop(null); }}/>`)}
      </div>`}
    </section>` : html`<section class=${"col" + (drop && drop.status === col.id && drag ? " drop" : "")} aria-label=${col.label}
        onDragOver=${e => { e.preventDefault(); if (!drop || drop.status !== col.id) setDrop({ status: col.id, beforeId: null }); }}
        onDrop=${e => doDrop(e, col)}>
      <div class="col-head"><${StatusIcon} status=${col.id}/>${col.label}<span class="n">${col.items.length}</span>
        <button class="btn ghost" onClick=${() => setAdding(col.id)} aria-label=${`Add task to ${col.label}`} title="Add task"><${Icon} name="plus" size=${14}/></button></div>
      ${adding === col.id && html`<${NewInline} status=${col.id} onDone=${() => setAdding(null)}/>`}
      <div class="col-body">
        ${col.items.map(t => html`<${Card} key=${t.id} t=${t} dragging=${drag === t.id}
          dropPos=${drag && drag !== t.id && drop && drop.status === col.id && drop.beforeId === t.id ? "before" : null}
          onDragStart=${e => { setDrag(t.id); e.dataTransfer.effectAllowed = "move"; try { e.dataTransfer.setData("text/plain", t.key); } catch (_) {} }}
          onDragEnd=${() => { setDrag(null); setDrop(null); }}
          onDragOver=${e => overCard(e, col, t)}/>`)}
        ${!col.items.length && html`<div class="muted" style="padding:10px 4px;font-size:12px">${col.id === "done" ? `Nothing shipped in the last ${DONE_DAYS} days` : "Empty"}</div>`}
      </div>
    </section>`)}
  </div></div>`;
}

export function TasksView() {
  const { data, inScope, openTask, projById, newTask, prodById, product } = useContext(Ctx);
  const [q, setQ] = useState("");
  const [showDone, setShowDone] = useState(false);
  const [open, toggle] = useFold();
  const parked = data.parked || {};
  const tasks = data.tasks.filter(t => inScope(t) && (showDone || (t.status !== "done" && t.status !== "canceled"))
    && (!q || (t.title + " " + t.key).toLowerCase().includes(q.toLowerCase())));
  const groups = columns(STATUSES, tasks, parked).filter(g => g.items.length);
  const folded = g => g.id === WAITING.id && !open && !q; // a search looks inside Waiting too
  return html`<${Topbar} title="Tasks">
      <input class="input" style="width:200px;height:28px" placeholder="Filter tasks…" value=${q} onInput=${e => setQ(e.target.value)} aria-label="Filter tasks"/>
      <button class="btn ghost" aria-pressed=${showDone} onClick=${() => setShowDone(!showDone)}>${showDone ? "Hide done" : "Show done"}</button>
      <${ViewToggle} view="tasks"/>
      <button class="btn primary" onClick=${() => newTask()}><${Icon} name="plus" size=${14}/>New task</button>
    <//>
    <div class="content">
      ${!groups.length && html`<div class="page"><${Empty} title=${q ? "No tasks match" : "No tasks yet"}>Press C to create one, or let the agents fill this up.<//></div>`}
      ${groups.map(g => html`<section class="lgroup" aria-label=${g.label}>
        <div class="lgroup-head"><${StatusIcon} status=${g.id}/>${g.label}<span class="n">${g.items.length}</span>
          ${g.id === WAITING.id && !q && html`<button class="btn ghost" onClick=${toggle} aria-expanded=${open}>${open ? "Fold" : "Show all"}</button>`}</div>
        ${folded(g) ? html`<${WaitingSummary} items=${g.items}/>` : g.items.map(t => {
          const proj = t.projectId ? projById[t.projectId] : null;
          const p = prodById[t.productId];
          return html`<div class="lrow" role="button" tabIndex="0" onClick=${() => openTask(t.id)} onKeyDown=${e => { if (e.key === "Enter") openTask(t.id); }}>
            <span class="prio-cell"><${PriorityIcon} p=${t.priority}/></span>
            <${StatusIcon} status=${g.id}/>
            <span class="key mono">${t.key}</span>
            <span class="title">${t.title}</span>
            <span class="right">
              ${product === "all" && p && html`<span class="chip"><${Dot} color=${p.color}/>${p.name}</span>`}
              ${proj && html`<span class="chip"><${Icon} name="project" size=${11}/>${proj.name}</span>`}
              ${parked[t.id] ? html`<span class="chip">${waitText(parked[t.id])}</span>`
                : t.dueDate && html`<span class=${"chip" + (overdue(t.dueDate) && t.status !== "done" ? " red" : "")}>${fmtDate(t.dueDate)}</span>`}
            </span>
            <span class="date" title=${t.updatedAt}>${ago(t.updatedAt)}</span>
            <${Avatar} who=${t.assignee} name=${t.agent} size=${20}/>
          </div>`;
        })}
      </section>`)}
    </div>`;
}
