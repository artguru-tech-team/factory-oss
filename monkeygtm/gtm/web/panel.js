// Task detail: right-side peek panel.
import { useContext, useEffect, useState, useCallback } from "./vendor/hooks.module.js";
import { html, api, Md, ago, fmtTime, statusLabel, PRIORITIES } from "./lib.js";
import { TodoCard, parseOwnerTask } from "./steps.js";
import { Ctx, Icon, StatusIcon, PriorityIcon, Avatar, Menu, Dot, statusItems, priorityItems, assigneeItems, assigneeValue, assigneePatch, assigneeLabel, agentName, ErrorLine } from "./components.js";

export function Thread({ entityType, entityId, onPosted, ask = false }) {
  const { act, data } = useContext(Ctx);
  const [items, setItems] = useState(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api(`/api/comments?entityType=${entityType}&entityId=${entityId}`).then(setItems).catch(() => setItems([])), [entityType, entityId]);
  useEffect(() => { load(); }, [load, data]);
  const canRun = !!data.webhookConfigured;
  const autoWake = canRun && data.schedule && data.schedule.enabled && data.schedule.wake;
  const runNow = () => act(() => api("/api/runs/trigger", { method: "POST", body: { job: "work" } }), "Agent run started: it answers here when done");
  const post = async (andRun = false) => {
    if (!text.trim() || busy) return;
    setBusy(true);
    try {
      await act(() => api("/api/comments", { method: "POST", body: { entityType, entityId, body: text } }),
        autoWake ? "Sent. An agent picks it up in about a minute" : andRun ? null : "Sent. The agent answers on its next run");
      setText(""); load(); onPosted && onPosted();
      if (andRun && !autoWake) await runNow().catch(() => {});
    } catch (_) { /* toast shown, keep text */ } finally { setBusy(false); }
  };
  const last = items && items[items.length - 1];
  const waiting = last && last.author === "owner";
  return html`<div class=${"thread" + (ask ? " ask" : "")}>
    ${items === null ? html`<div class="muted">Loading…</div>` : items.length === 0 ? (ask ? null : html`<div class="muted">No comments yet.</div>`) :
      items.map(c => html`<div class="cmt">
        <${Avatar} who=${c.author === "owner" ? "owner" : "agent"} name=${c.author} size=${22}/>
        <div><div class="cmt-head"><b>${c.author === "owner" ? "You" : agentName(data.team, c.author)}</b>${ago(c.createdAt)}</div><${Md} text=${c.body}/></div>
      </div>`)}
    ${waiting && html`<${WaitLine} autoWake=${autoWake} canRun=${canRun} runNow=${runNow}/>`}
    <div class="composer">
      <textarea placeholder=${ask ? "Ask the agent anything: a question, \"do it yourself\", \"I'm stuck at step 2\"…" : "Leave a comment for the agents…"}
        value=${text} onInput=${e => setText(e.target.value)}
        onKeyDown=${e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) post(canRun); }} aria-label=${ask ? "Ask the agent" : "Comment"}></textarea>
      <div class="composer-foot"><span>${autoWake ? "An agent picks this up within a minute · Ctrl+Enter sends" : canRun ? "Ctrl+Enter sends and runs the agent" : "Agents read this on their next run"}</span>
        <span style="display:flex;gap:6px">
          ${autoWake ? html`<button class="btn primary" disabled=${!text.trim() || busy} onClick=${() => post(false)}>Send</button>` : html`
          <button class="btn" disabled=${!text.trim() || busy} onClick=${() => post(false)}>Send</button>
          ${canRun && html`<button class="btn primary" disabled=${!text.trim() || busy} onClick=${() => post(true)}><${Icon} name="agent" size=${14}/>Send & run agent</button>`}`}
        </span></div>
    </div>
  </div>`;
}

// "Waiting for an answer" line: shows the live run when one is going.
export function WaitLine({ autoWake, canRun, runNow, what = "answer" }) {
  const { data } = useContext(Ctx);
  const run = (data.runs || []).find(r => r.status === "running");
  if (run) {
    const who = run.agent ? agentName(data.team, run.agent) : "An agent";
    return html`<div class="waiting live"><${Avatar} who=${run.agent || "agent"} size=${18} pulse=${true}/><span><b>${who}</b> is working${run.step ? html`: ${run.step}` : "…"}</span></div>`;
  }
  return html`<div class="waiting"><${Icon} name="agent" size=${14}/>
    <span>${autoWake ? (data.schedule.pendingWake ? "Waking an agent…" : `Waiting for the agent's ${what}. It starts within a minute.`) : `Waiting for the agent's ${what}. It replies on the next run.`}</span>
    ${canRun && !autoWake && html`<button class="btn" onClick=${() => runNow().catch(() => {})}>Run agent now</button>`}</div>`;
}

export function EntityActivity({ entityType, entityId, version }) {
  const [rows, setRows] = useState(null);
  useEffect(() => { api(`/api/activity?entityType=${entityType}&entityId=${entityId}&limit=50`).then(setRows).catch(() => setRows([])); }, [entityType, entityId, version]);
  if (!rows) return null;
  if (!rows.length) return html`<div class="muted">Nothing yet.</div>`;
  return html`<ul class="feed">${rows.map(a => html`<li><time>${ago(a.createdAt)}</time><div><span class="actor">${a.actor === "owner" ? "You" : a.actor || "system"}</span> · ${a.text}</div></li>`)}</ul>`;
}

export function ReviewActions({ task }) {
  const { act } = useContext(Ctx);
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const send = async action => {
    if (action === "changes" && !note.trim()) { setErr("Say what should change first."); return; }
    setErr("");
    try { await act(() => api(`/api/tasks/${task.id}/review`, { method: "POST", body: { action, note } }), action === "approve" ? `${task.key} approved` : `${task.key} sent back`); setNote(""); }
    catch (e) { setErr(e.message); }
  };
  return html`<div>
    <div class="answer-row">
      <input class="input" placeholder="Note (required to send back)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Review note"/>
      <button class="btn" onClick=${() => send("changes")}>Request changes</button>
      <button class="btn primary" onClick=${() => send("approve")}>Approve</button>
    </div><${ErrorLine} error=${err}/></div>`;
}

export function CompleteActions({ task }) {
  const { act } = useContext(Ctx);
  const [link, setLink] = useState("");
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const done = async () => {
    setErr("");
    try { await act(() => api(`/api/tasks/${task.id}/complete`, { method: "POST", body: { link, note } }), `${task.key} done`); }
    catch (e) { setErr(e.message); }
  };
  return html`<div>
    <div class="answer-row">
      <input class="input" placeholder="Link to the result (optional)" value=${link} onInput=${e => setLink(e.target.value)} aria-label="Link"/>
      <input class="input" placeholder="Note (optional)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>
      <button class="btn primary" onClick=${done}><${Icon} name="check" size=${14}/>Mark done</button>
    </div><${ErrorLine} error=${err}/></div>`;
}

export function TaskPanel({ id }) {
  const { data, act, closeTask, projById, prodById, go } = useContext(Ctx);
  const task = data.tasks.find(t => String(t.id) === String(id) || t.key === id);
  const [title, setTitle] = useState(task ? task.title : "");
  const [editing, setEditing] = useState(false);
  const [desc, setDesc] = useState(task ? task.description : "");
  const [version, setVersion] = useState(0);
  useEffect(() => { if (task) setTitle(task.title); }, [task && task.title]);

  if (!task) {
    return html`<div class="scrim" onClick=${closeTask}></div><aside class="panel" role="dialog" aria-label="Task">
      <div class="panel-head"><span class="spacer"></span><button class="btn ghost" onClick=${closeTask} aria-label="Close"><${Icon} name="x"/></button></div>
      <div class="panel-body"><div class="muted">This task doesn't exist (or was canceled more than 30 days ago).</div></div></aside>`;
  }
  const patch = async (body, msg) => { await act(() => api(`/api/tasks/${task.id}`, { method: "PATCH", body }), msg); setVersion(v => v + 1); };
  const saveTitle = () => { if (title.trim() && title.trim() !== task.title) patch({ title: title.trim() }).catch(() => setTitle(task.title)); };
  const saveDesc = async () => { try { await patch({ description: desc }); setEditing(false); } catch (_) { /* keep */ } };
  const project = task.projectId ? projById[task.projectId] : null;
  const product = prodById[task.productId];
  const projItems = [{ value: null, label: "No project" }, ...data.projects.filter(p => p.productId === task.productId)
    .map(p => ({ value: p.id, label: `${p.key} · ${p.name}` }))];

  return html`<div class="scrim" onClick=${closeTask}></div>
  <aside class="panel" role="dialog" aria-label=${task.key}>
    <div class="panel-head">
      ${product && html`<${Dot} color=${product.color}/>`}<span>${product ? product.name : task.productId}</span>
      <${Icon} name="right" size=${12}/><span class="mono">${task.key}</span>
      <span class="spacer"></span>
      <span class="muted" style="font-size:12px">Updated ${ago(task.updatedAt)}</span>
      <button class="btn ghost" onClick=${closeTask} aria-label="Close"><${Icon} name="x"/></button>
    </div>
    <div class="panel-body">
      <input class="title-input" value=${title} onInput=${e => setTitle(e.target.value)} onBlur=${saveTitle}
        onKeyDown=${e => { if (e.key === "Enter") e.target.blur(); }} aria-label="Title"/>

      ${task.status === "review" && html`<div class="callout review"><div class="callout-title"><${StatusIcon} status="review"/>Waiting for your review</div><${ReviewActions} task=${task}/></div>`}
      ${task.status === "owner" && html`<div class="callout owner bare"><${TodoCard} task=${task}/><div style="margin-top:10px"><${CompleteActions} task=${task}/></div></div>`}
      <${T3Run} task=${task}/>

      <div class="props">
        <span class="k">Status</span>
        <${Menu} label="Status" value=${task.status} items=${statusItems()} onSelect=${v => patch({ status: v }, `${task.key} → ${statusLabel(v)}`)}
          trigger=${html`<${StatusIcon} status=${task.status}/>${statusLabel(task.status)}`}/>
        <span class="k">Priority</span>
        <${Menu} label="Priority" value=${task.priority} items=${priorityItems()} onSelect=${v => patch({ priority: v })}
          trigger=${html`<${PriorityIcon} p=${task.priority}/>${PRIORITIES[task.priority].label}`}/>
        <span class="k">Assignee</span>
        <${Menu} label="Assignee" value=${assigneeValue(task)} items=${assigneeItems(data.team)} onSelect=${v => patch(assigneePatch(v))}
          trigger=${html`<${Avatar} who=${task.assignee} name=${task.agent} size=${18}/>${assigneeLabel(data.team, task)}`}/>
        <span class="k">Project</span>
        <${Menu} label="Project" value=${task.projectId} items=${projItems} onSelect=${v => patch({ projectId: v || "none" })}
          trigger=${html`<${Icon} name="project" size=${14}/>${project ? project.name : html`<span class="muted">No project</span>`}`}/>
        <span class="k">Due</span>
        <input type="date" value=${task.dueDate || ""} onChange=${e => patch({ dueDate: e.target.value || "" })} aria-label="Due date"/>
        ${task.labels.length ? html`<span class="k">Labels</span><div style="display:flex;gap:4px;flex-wrap:wrap">${task.labels.map(l => html`<span class="chip">${l}</span>`)}</div>` : null}
        ${task.link ? html`<span class="k">Link</span><a href=${task.link} target="_blank" rel="noopener noreferrer" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${task.link}</a>` : null}
      </div>

      <div class="block">
        <div class="block-head">${task.status === "owner" ? "Details" : "Description"}
          ${!editing && html`<button class="btn ghost" onClick=${() => { setDesc(task.description); setEditing(true); }}><${Icon} name="edit" size=${14}/>Edit</button>`}</div>
        ${editing ? html`<textarea class="textarea" style="min-height:160px" value=${desc} onInput=${e => setDesc(e.target.value)} autoFocus aria-label="Description"></textarea>
            <div class="answer-row" style="justify-content:flex-end"><button class="btn" onClick=${() => setEditing(false)}>Cancel</button><button class="btn primary" onClick=${saveDesc}>Save</button></div>`
          : task.status === "owner" && parseOwnerTask(task.description).steps.length
            ? (parseOwnerTask(task.description).details ? html`<${Md} text=${parseOwnerTask(task.description).details}/>` : html`<div class="muted">No extra details.</div>`)
          : task.description ? html`<${Md} text=${task.description}/>` : html`<div class="muted">No description.</div>`}
      </div>

      ${project && html`<div class="block"><div class="block-head">Project</div>
        <a href=${`#/projects/${project.id}`} onClick=${e => { e.preventDefault(); go({ view: "projects", id: project.id }); }}>${project.key} · ${project.name}</a></div>`}

      <div class="block"><div class="block-head">${task.status === "owner" || task.status === "review" ? "Ask the agent" : "Comments"}</div><${Thread} entityType="task" entityId=${task.id} ask=${task.status === "owner" || task.status === "review"} onPosted=${() => setVersion(v => v + 1)}/></div>
      <div class="block"><div class="block-head">Activity</div><${EntityActivity} entityType="task" entityId=${task.id} version=${version + task.updatedAt}/></div>
    </div>
  </aside>`;
}

// One ticket, one T3 thread: start it, watch it, read the agent's final reply here.
function T3Run({ task }) {
  const { data, act } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  const runs = (data.runs || []).filter(r => r.task === task.key);
  const live = runs.find(r => r.status === "running");
  const last = live || runs[0];
  const canStart = data.runVia === "t3" && task.assignee === "agent" && ["backlog", "todo", "in_progress"].includes(task.status) && !live;
  if (!last && !canStart) return null;
  const start = () => act(() => api(`/api/tasks/${task.id}/run`, { method: "POST", body: {} }),
    `${task.key} started in T3: results land here`).catch(() => {});
  const who = last && last.agent ? agentName(data.team, last.agent) : "An agent";
  const link = last && last.threadUrl ? html`<a class="t3-link" href=${last.threadUrl} target="_blank" rel="noopener noreferrer">Open in T3 ↗</a>` : null;
  return html`<div class=${"t3run" + (live ? " live" : "")}>
    ${live ? html`<div class="t3run-head"><${Avatar} who=${live.agent || "agent"} size=${20} pulse/>
        <span><b>${who}</b> is on it in T3${live.step ? html`: <span class="muted">${live.step}</span>` : " · starting…"}</span>
        <span class="spacer"></span>${link}</div>`
      : last ? html`<div class="t3run-head"><span class=${"run-" + last.status}>${last.status === "ok" ? "Done in T3" : "T3 run failed"}</span>
        <span class="muted">${ago(last.finishedAt || last.startedAt)}${last.agent ? " · " + who : ""}</span>
        <span class="spacer"></span>${link}
        ${last.reply && html`<button class="btn ghost" onClick=${() => setOpen(o => !o)}>${open ? "Hide reply" : "Read reply"}</button>`}
        ${canStart && html`<button class="btn" onClick=${start}><${Icon} name="agent" size=${14}/>Run again</button>`}</div>
        ${open && last.reply && html`<div class="t3run-reply"><${Md} text=${last.reply}/></div>`}`
      : html`<div class="t3run-head"><span class="muted">An agent can do this ticket now, in its own T3 thread.</span>
        <span class="spacer"></span><button class="btn primary" onClick=${start}><${Icon} name="agent" size=${14}/>Run in T3</button></div>`}
  </div>`;
}
