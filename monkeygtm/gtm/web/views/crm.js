// People: the Connector's CRM (Attio style). Per product, real people worth pitching, a pipeline from suggested
// to won, and a record panel with why, angle, the drafted message and the timeline. The owner sends every message.
import { useCallback, useContext, useEffect, useMemo, useState } from "../vendor/hooks.module.js";
import { html, api, ago, cap, store } from "../lib.js";
import { Ctx, Icon, Dot, Empty, ErrorLine } from "../components.js";
import { ConnectionLine } from "./connections.js";

const STAGE = {
  suggested: { label: "Suggested", tone: "s-sug" }, approved: { label: "Approved", tone: "s-app" },
  drafted: { label: "To send", tone: "s-dra" }, contacted: { label: "Contacted", tone: "s-con" },
  replied: { label: "Replied", tone: "s-rep" }, meeting: { label: "Meeting", tone: "s-mee" },
  won: { label: "Won", tone: "s-won" }, lost: { label: "Lost", tone: "s-los" }, skipped: { label: "Skipped", tone: "s-ski" },
};
const BOARD = ["suggested", "approved", "drafted", "contacted", "replied", "meeting", "won"];
const KIND_ICON = { customer: "◎", partner: "⇄", investor: "$", press: "✎", creator: "★", advisor: "◆", community: "◉" };
const today = () => new Date().toISOString().slice(0, 10);
const due = l => l.nextDue && ["contacted", "replied", "meeting"].includes(l.stage) && l.nextDue <= today();
const TABS = [
  ["review", "To review", l => l.stage === "suggested"],
  ["send", "To send", l => l.stage === "drafted" || l.stage === "approved"],
  ["follow", "Follow up", due],
  ["active", "In progress", l => ["contacted", "replied", "meeting"].includes(l.stage)],
  ["all", "All open", l => !["won", "lost", "skipped"].includes(l.stage)],
  ["closed", "Closed", l => ["won", "lost", "skipped"].includes(l.stage)],
];

const hue = s => { let h = 0; for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) % 360; return h; };
function Face({ name, size = 28 }) {
  const ini = name.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join("");
  return html`<span class="cr-face" style=${`width:${size}px;height:${size}px;font-size:${size * .38}px;background:hsl(${hue(name)} 45% 42%)`}>${ini}</span>`;
}
const StagePill = ({ s }) => html`<span class=${"cr-stage " + (STAGE[s] || {}).tone}>${(STAGE[s] || { label: s }).label}</span>`;
const Fit = ({ v }) => v ? html`<span class="cr-fit" title=${`Fit ${v}/10`}><span class="cr-fitbar"><i style=${`width:${v * 10}%`}></i></span>${v}</span>` : html`<span class="muted">—</span>`;

// ------------------------------------------------------------------ record panel

function Record({ id, onClose, reload, prodById }) {
  const { act, flash } = useContext(Ctx);
  const [l, setL] = useState(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [note, setNote] = useState("");
  const [ask, setAsk] = useState(null); // {action, label} waiting for a note
  const load = useCallback(() => api(`/api/crm/leads/${id}`).then(x => { setL(x); setMsg(x.message || ""); }).catch(e => setErr(e.message)), [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { const k = e => { if (e.key === "Escape") onClose(); }; window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k); }, [onClose]);
  const post = async (path, body, okMsg) => {
    setErr("");
    try { const x = await act(() => api(`/api/crm/leads/${id}/${path}`, { method: "POST", body }), okMsg); setL(x); setMsg(x.message || ""); reload(); return x; }
    catch (e) { setErr(e.message); }
  };
  const move = (action, okMsg, noteText = "") => post("move", { action, note: noteText }, okMsg).then(() => setAsk(null));
  const copyOpen = async () => {
    try { await navigator.clipboard.writeText(msg); } catch {}
    flash("Message copied: paste it in LinkedIn");
    if (l.person.linkedin) window.open(l.person.linkedin, "_blank");
  };
  if (!l) return html`<div class="scrim" onClick=${onClose}></div><aside class="panel cr-panel"><div class="panel-body">${err ? html`<${ErrorLine} error=${err}/>` : html`<div class="muted">Loading…</div>`}</div></aside>`;
  const p = l.person, prod = prodById[l.productId] || {};
  const actions = {
    suggested: [["approve", "Approve", "primary", "Approved: the Connector drafts the message"], ["skip", "Skip", "", null]],
    approved: [["skip", "Skip", "", null]],
    drafted: [["sent", "Mark sent", "primary", "Marked sent · follow-up reminder set"], ["skip", "Skip", "", null]],
    contacted: [["replied", "They replied", "primary", null], ["meeting", "Meeting booked", "", "Meeting booked"], ["lost", "Lost", "", null]],
    replied: [["meeting", "Meeting booked", "primary", "Meeting booked"], ["won", "Won", "", "Won 🎉"], ["lost", "Lost", "", null]],
    meeting: [["won", "Won", "primary", "Won 🎉"], ["lost", "Lost", "", null]],
    won: [["reopen", "Reopen", "", "Reopened"]], lost: [["reopen", "Reopen", "", "Reopened"]], skipped: [["reopen", "Reopen", "", "Reopened"]],
  }[l.stage] || [];
  const noteFor = { skip: "Why skip? (the Connector learns from it)", lost: "What happened?", replied: "What did they say?" };
  return html`<div class="scrim" onClick=${onClose}></div>
  <aside class="panel cr-panel" role="dialog" aria-label=${p.name}>
    <div class="panel-head"><span class="mono">${l.key}</span><${StagePill} s=${l.stage}/><span class="spacer"></span>
      <button class="btn ghost" onClick=${onClose} aria-label="Close"><${Icon} name="x" size=${14}/></button></div>
    <div class="panel-body">
      <div class="cr-hero"><${Face} name=${p.name} size=${56}/>
        <div><h2>${p.name}</h2><div class="cr-hl">${p.headline || [p.role, p.company].filter(Boolean).join(" · ")}</div>
          <div class="cr-links">
            ${p.linkedin && html`<a class="cr-li" href=${p.linkedin} target="_blank" rel="noopener noreferrer"><b>in</b> LinkedIn</a>`}
            ${p.website && html`<a href=${p.website} target="_blank" rel="noopener noreferrer"><${Icon} name="link" size=${12}/>Website</a>`}
            ${p.email && html`<a href=${"mailto:" + p.email}>✉ ${p.email}</a>`}
            ${p.sourceUrl && html`<a href=${p.sourceUrl} target="_blank" rel="noopener noreferrer" title=${p.sourceUrl}><${Icon} name="search" size=${12}/>Where we found them</a>`}
          </div></div></div>

      <div class="cr-props">
        <span class="k">Product</span><span><${Dot} color=${prod.color}/> ${prod.name || l.productId}${l.otherProducts.length ? html`<span class="muted"> · also on ${l.otherProducts.map(x => (prodById[x] || {}).name || x).join(", ")}</span>` : ""}</span>
        <span class="k">Kind</span><span>${KIND_ICON[l.kind] || ""} ${cap(l.kind)}</span>
        <span class="k">Fit</span><span><${Fit} v=${l.fit}/></span>
        ${p.location && html`<span class="k">Location</span><span>${p.location}</span>`}
        ${l.nextStep && html`<span class="k">Next</span><span class=${due(l) ? "cr-due" : ""}>${l.nextStep}${l.nextDue ? ` · ${l.nextDue}` : ""}</span>`}
      </div>

      <div class="cr-why"><div><span class="cr-lab">Why them</span><p>${l.why}</p></div>
        ${l.angle && html`<div><span class="cr-lab">Angle</span><p>${l.angle}</p></div>`}</div>

      ${["drafted", "contacted", "replied", "meeting"].includes(l.stage) || l.message ? html`<div class="cr-msg">
        <div class="cr-msg-h"><span class="cr-lab">Message · ${l.channel}</span><span class="spacer"></span>
          ${msg !== (l.message || "") && html`<button class="btn sm" onClick=${() => post("message", { message: msg }, "Message saved")}>Save</button>`}</div>
        <textarea class="textarea" rows="7" value=${msg} onInput=${e => setMsg(e.target.value)} aria-label="Message"></textarea>
        <div class="cr-msg-a"><span class="muted">${msg.trim().split(/\s+/).filter(Boolean).length} words · you send it, the agents never do</span><span class="spacer"></span>
          <button class="btn sm primary" onClick=${copyOpen} disabled=${!msg.trim()}><${Icon} name="link" size=${13}/>${p.linkedin && l.channel === "linkedin" ? "Copy & open LinkedIn" : "Copy message"}</button></div>
      </div>` : l.stage === "approved" ? html`<div class="cr-wait"><span class="ch-spin"></span>The Connector is drafting the message (next prospects run, within ~20 min).</div>` : null}

      ${ask ? html`<div class="cr-ask"><label>${noteFor[ask.action] || "Note"}<textarea class="textarea" rows="2" autoFocus value=${note} onInput=${e => setNote(e.target.value)}></textarea></label>
          <div class="row"><button class="btn sm" onClick=${() => setAsk(null)}>Cancel</button>
          <button class="btn sm primary" onClick=${() => move(ask.action, ask.label + (note ? "" : ""), note).then(() => setNote(""))}>${ask.label}</button></div></div>`
        : html`<div class="cr-actions">${actions.map(([a, label, tone, okMsg]) => html`<button class=${"btn " + tone} onClick=${() => okMsg ? move(a, okMsg) : setAsk({ action: a, label })}>${label}</button>`)}</div>`}
      <${ErrorLine} error=${err}/>

      <div class="cr-tl-h"><span class="cr-lab">Timeline</span></div>
      <div class="cr-note"><input class="input" placeholder="Add a note…" value=${note && !ask ? note : ""} onInput=${e => !ask && setNote(e.target.value)}
        onKeyDown=${e => { if (e.key === "Enter" && note.trim() && !ask) post("note", { body: note }, "Note added").then(() => setNote("")); }} aria-label="Add a note"/></div>
      <ol class="cr-tl">${(l.touches || []).map(t => html`<li class=${"t-" + t.kind}><span class="dot"></span>
        <div><div class="cr-tl-m"><b>${t.author === "owner" ? "You" : cap(t.author)}</b> · ${cap(t.kind)} · ${ago(t.at)}</div><div class="cr-tl-b">${t.body}</div></div></li>`)}</ol>
    </div>
  </aside>`;
}

// ------------------------------------------------------------------ product strip

function ProductPitch({ p, pc, st, onSave }) {
  const [edit, setEdit] = useState(false);
  const [f, setF] = useState({ target: pc.target, brief: pc.brief, kinds: pc.kinds });
  const kinds = ["customer", "partner", "investor", "press", "creator", "advisor", "community"];
  return html`<div class=${"cr-prod" + (pc.on ? " on" : "")} style=${`--pc:${p.color}`}>
    <div class="cr-prod-h"><${Dot} color=${p.color}/><b>${p.name}</b><span class="spacer"></span>
      <label class="po-toggle" title="Pitch list"><span class=${"switch" + (pc.on ? " on" : "")}><input type="checkbox" checked=${pc.on} aria-label=${"Pitch list for " + p.name}
        onChange=${e => onSave(p.id, { on: e.target.checked }, e.target.checked ? `${p.name}: the Connector finds ${pc.target} people` : `${p.name}: pitch list off`)}/><i></i></span></label></div>
    ${pc.on ? html`<div class="cr-prod-n"><span><b>${st.suggested}</b>/${pc.target} to review</span><span><b>${st.open}</b> open</span><span><b>${st.won}</b> won</span></div>
      <div class="cr-prod-bar"><i style=${`width:${Math.min(100, st.suggested / pc.target * 100)}%`}></i></div>`
      : html`<div class="muted cr-prod-off">Off. Turn it on and the Connector suggests ${pc.target} people to pitch.</div>`}
    ${edit ? html`<div class="cr-prod-e">
        <label>Who to look for<textarea class="textarea" rows="2" value=${f.brief} placeholder="e.g. Cafe owners and baristas in Lyon; roasters" onInput=${e => setF({ ...f, brief: e.target.value })}></textarea></label>
        <div class="cr-kinds">${kinds.map(k => html`<button class=${"chip" + (f.kinds.includes(k) ? " on" : "")} onClick=${() => setF({ ...f, kinds: f.kinds.includes(k) ? f.kinds.filter(x => x !== k) : [...f.kinds, k] })}>${KIND_ICON[k]} ${cap(k)}</button>`)}</div>
        <label class="row">People to keep in review <input class="input" type="number" min="1" max="50" style="width:70px" value=${f.target} onInput=${e => setF({ ...f, target: e.target.value })}/></label>
        <div class="row"><button class="btn sm" onClick=${() => setEdit(false)}>Cancel</button><button class="btn sm primary" onClick=${() => { onSave(p.id, { ...f, target: +f.target || 10 }, "Saved"); setEdit(false); }}>Save</button></div></div>`
      : html`<button class="linkbtn cr-prod-b" onClick=${() => setEdit(true)}><span>${pc.brief ? html`<span class="muted">Looking for: </span>${pc.brief}` : "Tell the Connector who to look for →"}${pc.kinds.length ? html`<span class="muted"> · ${pc.kinds.join(", ")}</span>` : ""}</span></button>`}
  </div>`;
}

// ------------------------------------------------------------------ page

export function CrmView() {
  const { data, act, route, prodById } = useContext(Ctx);
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState(store("gtm.crm.tab") || "review");
  const [view, setView] = useState(store("gtm.crm.view") || "table");
  const [pid, setPid] = useState("");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(route.id || null);
  const load = useCallback(() => api("/api/crm").then(x => { setS(x); setErr(""); }).catch(e => setErr(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  const saveProd = (id, body, msg) => act(() => api(`/api/crm/products/${id}`, { method: "POST", body }), msg).then(load).catch(() => {});
  const runNow = () => act(() => api("/api/crm/run", { method: "POST", body: {} }), "The Connector is looking for people now").then(load).catch(() => {});
  const pick = t => { setTab(t); store("gtm.crm.tab", t); };
  const pickView = v => { setView(v); store("gtm.crm.view", v); };
  const close = () => { setOpen(null); if (route.id) location.hash = "#/crm"; };

  const leads = s ? s.leads : [];
  const shown = useMemo(() => {
    const f = (TABS.find(t => t[0] === tab) || TABS[0])[2];
    const ql = q.toLowerCase();
    return leads.filter(l => (!pid || l.productId === pid) && (view === "board" || f(l))
      && (!ql || `${l.person.name} ${l.person.headline} ${l.person.company}`.toLowerCase().includes(ql)))
      .sort((a, b) => (due(b) - due(a)) || ((b.fit || 0) - (a.fit || 0)) || (b.updatedAt > a.updatedAt ? 1 : -1));
  }, [leads, tab, pid, q, view]);
  if (!s) return html`<div class="page"><div class=${err ? "banner" : "muted"}>${err || "Loading people…"}</div></div>`;

  const prods = data.products.filter(p => p.status === "active");
  const count = t => leads.filter(l => (!pid || l.productId === pid) && t[2](l)).length;
  const anyOn = Object.values(s.config.products).some(x => x.on);
  const run = (data.runs || []).find(r => r.job === "prospects" && r.status === "running");

  return html`<div class="page cr-page">
    <header class="cr-hero-h">
      <div><h1>People</h1><p>Real people worth pitching each product to. The <b>Connector</b> finds them and drafts the message; <b>you</b> approve and send.</p>
        <div class="cn-lines"><${ConnectionLine} toolkit="linkedin"/><span class="muted">People come from public web research (LinkedIn doesn't let apps search people).</span></div></div>
      <div class="cr-hero-a">
        ${run ? html`<span class="pr-live"><span class="live-dot"></span>${run.step || "The Connector is working"}</span>`
          : html`<button class="btn primary" disabled=${!anyOn} title=${anyOn ? "" : "Turn on a product's pitch list first"} onClick=${runNow}><${Icon} name="search" size=${14}/>${anyOn ? "Find people now" : "Switch a product on below first"}</button>`}
      </div>
    </header>

    <div class="cr-stats">
      <button onClick=${() => pick("review")}><b>${s.toReview}</b><span>to review or send</span></button>
      <button onClick=${() => pick("follow")} class=${s.due ? "warn" : ""}><b>${s.due}</b><span>follow-ups due</span></button>
      <button onClick=${() => pick("active")}><b>${leads.filter(l => ["contacted", "replied", "meeting"].includes(l.stage)).length}</b><span>in conversation</span></button>
      <button onClick=${() => pick("closed")}><b>${leads.filter(l => l.stage === "won").length}</b><span>won</span></button>
    </div>

    <section class="cr-prods">${prods.map(p => html`<${ProductPitch} key=${p.id} p=${p} pc=${s.config.products[p.id]} st=${s.perProduct[p.id]} onSave=${saveProd}/>`)}</section>

    <div class="cr-bar">
      ${view === "table" && html`<div class="cr-tabs" role="tablist">${TABS.map(t => html`<button role="tab" aria-selected=${tab === t[0]} onClick=${() => pick(t[0])}>${t[1]}<span>${count(t)}</span></button>`)}</div>`}
      <span class="spacer"></span>
      <input class="input cr-q" placeholder="Search people…" value=${q} onInput=${e => setQ(e.target.value)} aria-label="Search people"/>
      <select class="input cr-sel" value=${pid} onChange=${e => setPid(e.target.value)} aria-label="Product"><option value="">All products</option>${prods.map(p => html`<option value=${p.id}>${p.name}</option>`)}</select>
      <div class="seg" role="group" aria-label="View"><button aria-pressed=${view === "table"} onClick=${() => pickView("table")}>Table</button><button aria-pressed=${view === "board"} onClick=${() => pickView("board")}>Board</button></div>
    </div>

    ${!leads.length ? html`<${Empty} title=${anyOn ? "No one yet" : "Turn on a pitch list"}>${anyOn ? "The Connector's first run finds people for the products that are on. Press Find people now to start it." : "Switch on a product above: the Connector then finds 10 real people to pitch it to, each with where it found them."}<//>`
      : view === "table" ? (shown.length ? html`<div class="cr-table-w"><table class="cr-table">
          <thead><tr><th>Person</th><th>Product</th><th>Kind</th><th>Fit</th><th>Stage</th><th>Next</th><th>Last touch</th></tr></thead>
          <tbody>${shown.map(l => { const pr = prodById[l.productId] || {}; return html`<tr onClick=${() => setOpen(l.key)} class=${open === l.key ? "on" : ""} tabindex="0" onKeyDown=${e => { if (e.key === "Enter") setOpen(l.key); }}>
            <td><div class="cr-who"><${Face} name=${l.person.name}/><div><b>${l.person.name}</b><span>${l.person.headline || l.person.company}</span></div></div></td>
            <td><span class="cr-pchip"><${Dot} color=${pr.color}/>${pr.name}</span></td>
            <td class="cr-kind">${KIND_ICON[l.kind]} ${cap(l.kind)}</td>
            <td><${Fit} v=${l.fit}/></td>
            <td><${StagePill} s=${l.stage}/></td>
            <td class=${"cr-next" + (due(l) ? " cr-due" : "")}>${l.stage === "suggested" ? html`<span class="muted">Approve or skip</span>` : l.stage === "drafted" ? "Send the message" : l.nextStep || "—"}${l.nextDue && !["won", "lost", "skipped"].includes(l.stage) ? html`<span> · ${l.nextDue}</span>` : ""}</td>
            <td class="muted">${l.lastTouchAt ? ago(l.lastTouchAt) : "—"}</td></tr>`; })}</tbody></table></div>`
        : html`<${Empty} title="Nothing here">Try another tab or product.<//>`)
      : html`<div class="cr-board">${BOARD.map(st => { const col = shown.filter(l => l.stage === st); return html`<div class="cr-col">
          <div class="cr-col-h"><${StagePill} s=${st}/><span class="muted">${col.length}</span></div>
          ${col.map(l => html`<button class="cr-card" onClick=${() => setOpen(l.key)}>
            <div class="cr-who"><${Face} name=${l.person.name} size=${24}/><div><b>${l.person.name}</b><span>${l.person.headline || l.person.company}</span></div></div>
            <div class="cr-card-f"><span class="cr-pchip"><${Dot} color=${(prodById[l.productId] || {}).color}/>${(prodById[l.productId] || {}).name}</span><${Fit} v=${l.fit}/></div>
            ${due(l) && html`<div class="cr-due">Follow-up due</div>`}</button>`)}</div>`; })}</div>`}

    ${open && html`<${Record} key=${open} id=${open} onClose=${close} reload=${load} prodById=${prodById}/>`}
  </div>`;
}
