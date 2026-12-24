// Create dialogs: task and project.
import { useContext, useState } from "./vendor/hooks.module.js";
import { html, api, PRIORITIES, statusLabel, cap, PROJECT_KINDS, PROJECT_STATUSES } from "./lib.js";
import { Ctx, Icon, StatusIcon, PriorityIcon, Avatar, Menu, Dot, statusItems, priorityItems, assigneeItems, assigneeValue, assigneePatch, assigneeLabel, ErrorLine } from "./components.js";

export function Shell({ title, onClose, children, foot }) {
  return html`<div class="dialog-scrim" onMouseDown=${e => { if (e.target === e.currentTarget) onClose(); }}>
    <div class="dialog" role="dialog" aria-modal="true" aria-label=${title}>
      <div class="dialog-head">${title}<span style="flex:1"></span><button class="btn ghost" onClick=${onClose} aria-label="Close"><${Icon} name="x" size=${14}/></button></div>
      ${children}
      <div class="dialog-foot">${foot}</div>
    </div></div>`;
}

export function CreateTask({ preset = {}, onClose }) {
  const { data, act, defaultProduct, openTask } = useContext(Ctx);
  const [f, setF] = useState({ productId: preset.productId || defaultProduct, title: "", description: "",
    status: preset.status || "backlog", priority: 0, assignee: preset.status === "owner" ? "owner" : "agent", agent: preset.agent || "",
    projectId: preset.projectId || null });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const product = data.products.find(p => p.id === f.productId);
  const project = data.projects.find(p => p.id === f.projectId);
  const submit = async (openAfter) => {
    if (!f.title.trim()) { setErr("Give it a title."); return; }
    setBusy(true); setErr("");
    try {
      const t = await act(() => api("/api/tasks", { method: "POST", body: f }), "Task created");
      onClose();
      if (openAfter) openTask(t.id);
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return html`<${Shell} title="New task" onClose=${onClose} foot=${html`
      <${ErrorLine} error=${err}/><span style="flex:1"></span>
      <button class="btn" onClick=${() => submit(true)} disabled=${busy}>Create and open</button>
      <button class="btn primary" onClick=${() => submit(false)} disabled=${busy}>Create task</button>`}>
    <div class="dialog-body">
      <input class="title-input" placeholder="Task title" value=${f.title} autoFocus onInput=${e => set("title", e.target.value)}
        onKeyDown=${e => { if (e.key === "Enter") submit(false); }} aria-label="Title"/>
      <textarea placeholder="Add a description (markdown)…" value=${f.description} onInput=${e => set("description", e.target.value)} aria-label="Description"></textarea>
    </div>
    <div class="dialog-props">
      <${Menu} label="Product" value=${f.productId} items=${data.products.map(p => ({ value: p.id, label: p.name, icon: html`<${Dot} color=${p.color}/>` }))}
        onSelect=${v => setF(x => ({ ...x, productId: v, projectId: null }))} trigger=${html`<${Dot} color=${product ? product.color : "#999"}/>${product ? product.name : "Product"}`}/>
      <${Menu} label="Status" value=${f.status} items=${statusItems(false)} onSelect=${v => set("status", v)}
        trigger=${html`<${StatusIcon} status=${f.status}/>${statusLabel(f.status)}`}/>
      <${Menu} label="Priority" value=${f.priority} items=${priorityItems()} onSelect=${v => set("priority", v)}
        trigger=${html`<${PriorityIcon} p=${f.priority}/>${PRIORITIES[f.priority].label}`}/>
      <${Menu} label="Assignee" value=${assigneeValue(f)} items=${assigneeItems(data.team)} onSelect=${v => setF(x => ({ ...x, agent: "", ...assigneePatch(v) }))}
        trigger=${html`<${Avatar} who=${f.assignee} name=${f.agent} size=${16}/>${assigneeLabel(data.team, f)}`}/>
      <${Menu} label="Project" value=${f.projectId} onSelect=${v => set("projectId", v)}
        items=${[{ value: null, label: "No project" }, ...data.projects.filter(p => p.productId === f.productId).map(p => ({ value: p.id, label: `${p.key} · ${p.name}` }))]}
        trigger=${html`<${Icon} name="project" size=${14}/>${project ? project.name : "Project"}`}/>
    </div>
  <//>`;
}

export function CreateProject({ onClose }) {
  const { data, act, defaultProduct, go } = useContext(Ctx);
  const [f, setF] = useState({ productId: defaultProduct, name: "", kind: "experiment", status: "planned", channel: "",
    hypothesis: "", metric: "", unit: "", baseline: "", target: "", dueDate: "" });
  const [err, setErr] = useState("");
  const set = k => e => setF(x => ({ ...x, [k]: e.target.value }));
  const submit = async () => {
    if (!f.name.trim()) { setErr("Give it a name."); return; }
    try {
      const body = { ...f, baseline: f.baseline === "" ? null : f.baseline, target: f.target === "" ? null : f.target, dueDate: f.dueDate || null };
      const p = await act(() => api("/api/projects", { method: "POST", body }), "Project created");
      onClose(); go({ view: "projects", id: p.id });
    } catch (e) { setErr(e.message); }
  };
  return html`<${Shell} title="New project" onClose=${onClose} foot=${html`<${ErrorLine} error=${err}/><span style="flex:1"></span>
      <button class="btn" onClick=${onClose}>Cancel</button><button class="btn primary" onClick=${submit}>Create project</button>`}>
    <div class="form-grid">
      <label class="full">Name<input class="input" autoFocus value=${f.name} onInput=${set("name")} placeholder="e.g. Community launch"/></label>
      <label>Product<select class="input" value=${f.productId} onChange=${set("productId")}>${data.products.map(p => html`<option value=${p.id}>${p.name}</option>`)}</select></label>
      <label>Kind<select class="input" value=${f.kind} onChange=${set("kind")}>${PROJECT_KINDS.map(k => html`<option value=${k}>${cap(k)}</option>`)}</select></label>
      <label>Status<select class="input" value=${f.status} onChange=${set("status")}>${PROJECT_STATUSES.map(k => html`<option value=${k}>${cap(k)}</option>`)}</select></label>
      <label>Channel<input class="input" value=${f.channel} onInput=${set("channel")} placeholder="e.g. Forum"/></label>
      <label class="full">Hypothesis<textarea class="textarea" value=${f.hypothesis} onInput=${set("hypothesis")} placeholder="If we do X for Y, we get Z."></textarea></label>
      <label>Metric<input class="input" value=${f.metric} onInput=${set("metric")} placeholder="e.g. Sales from UTM"/></label>
      <label>Unit<input class="input" value=${f.unit} onInput=${set("unit")} placeholder="e.g. sales"/></label>
      <label>Baseline<input class="input" inputmode="decimal" value=${f.baseline} onInput=${set("baseline")}/></label>
      <label>Target<input class="input" inputmode="decimal" value=${f.target} onInput=${set("target")}/></label>
      <label>Due<input class="input" type="date" value=${f.dueDate} onInput=${set("dueDate")}/></label>
    </div>
  <//>`;
}
