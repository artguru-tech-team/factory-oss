// Inbox: everything waiting on the owner.
import { useContext, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, fmtDate } from "../lib.js";
import { Ctx, Icon, StatusIcon, Dot, Empty, ErrorLine } from "../components.js";
import { ReviewActions, CompleteActions } from "../panel.js";

export function Topbar({ title, crumb, onCrumb, children }) {
  return html`<header class="topbar">
    <h1>${crumb && html`<span class="crumb" onClick=${onCrumb}>${crumb}</span><${Icon} name="right" size=${12} class="muted"/>`}${title}</h1>
    <span class="spacer"></span>${children}
  </header>`;
}

function Meta({ item, kind }) {
  const { prodById, projById, go } = useContext(Ctx);
  const p = prodById[item.productId];
  const proj = item.projectId ? projById[item.projectId] : null;
  return html`<div class="icard-head">
    <span class="mono">${item.key}</span>
    <span>${kind}</span>
    ${p ? html`<span class="chip"><${Dot} color=${p.color}/>${p.name}</span>` : html`<span class="chip">All products</span>`}
    ${proj && html`<a class="chip accent" href=${`#/projects/${proj.id}`} onClick=${e => { e.preventDefault(); go({ view: "projects", id: proj.id }); }}>${proj.name}</a>`}
    <span>· ${ago(item.createdAt)}</span>
    ${item.createdBy ? html`<span>· by ${item.createdBy}</span>` : null}
  </div>`;
}

function DecisionCard({ d }) {
  const { act } = useContext(Ctx);
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const reco = d.options.find(o => o.key === d.reco);
  const answer = async choice => {
    setBusy(true); setErr("");
    try { await act(() => api(`/api/decisions/${d.id}/answer`, { method: "POST", body: { choice, note } }), `${d.key} answered`); }
    catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return html`<article class="icard">
    <${Meta} item=${d} kind="Decision"/>
    <div class="icard-title">${d.title}</div>
    ${reco && html`<div class="reco"><b>Recommended: ${reco.label}</b>${d.why ? html` — ${d.why}` : null}</div>`}
    ${(d.effort || d.impact || d.expiresOn) && html`<div class="facts">
      ${d.effort && html`<span>Effort <b>${d.effort}</b></span>`}${d.impact && html`<span>Impact <b>${d.impact}</b></span>`}
      ${d.expiresOn && html`<span>Expires <b>${fmtDate(d.expiresOn)}</b></span>`}</div>`}
    ${d.body && html`<details><summary>Details</summary><${Md} text=${d.body}/></details>`}
    <div class="answer-row">
      <input class="input" placeholder="Note for the agents (optional, overrides the plan)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>
      ${d.options.map(o => html`<button class=${"btn" + (o.key === d.reco ? " primary" : "")} disabled=${busy} onClick=${() => answer(o.key)}>${o.label}</button>`)}
    </div>
    <${ErrorLine} error=${err}/>
  </article>`;
}

function TaskCard({ t, children }) {
  const { openTask } = useContext(Ctx);
  return html`<article class="icard">
    <${Meta} item=${t} kind=${t.status === "review" ? "Review" : "Your move"}/>
    <div class="icard-title link" onClick=${() => openTask(t.id)}><${StatusIcon} status=${t.status}/> ${t.title}</div>
    ${t.description && html`<details open=${t.status === "owner"}><summary>${t.status === "owner" ? "What to do" : "The draft"}</summary><${Md} text=${t.description}/></details>`}
    ${children}
  </article>`;
}

function BriefRow({ r }) {
  const { go, prodById } = useContext(Ctx);
  const p = prodById[r.productId];
  return html`<article class="icard" style="cursor:pointer" onClick=${() => go({ view: "briefs", id: r.id })}>
    <div class="icard-head"><span>${r.kind === "weekly" ? "Weekly review" : r.kind === "daily" ? "Daily brief" : "Research"}</span>
      <span class="chip">${p ? p.name : "All products"}</span><span>· ${ago(r.createdAt)}</span></div>
    <div class="icard-title link">${r.title}</div>
  </article>`;
}

export function InboxView() {
  const { data, inScope, newTask } = useContext(Ctx);
  const decisions = data.decisions.filter(d => d.status === "open" && inScope(d));
  const reviews = data.tasks.filter(t => t.status === "review" && inScope(t));
  const moves = data.tasks.filter(t => t.status === "owner" && inScope(t));
  const briefs = data.reports.filter(r => !r.readAt && inScope(r));
  const answered = data.decisions.filter(d => d.status === "answered" && inScope(d));
  const total = decisions.length + reviews.length + moves.length;
  const Section = ({ title, n, children }) => n ? html`<div class="h-section">${title}<span class="count">${n}</span></div>${children}` : null;

  return html`<${Topbar} title="Inbox"><button class="btn" onClick=${() => newTask()}><${Icon} name="plus" size=${14}/>New task <kbd>C</kbd></button><//>
  <div class="content"><div class="page">
    <h2 class="page-title">${total ? `${total} waiting on you` : "You're all caught up"}</h2>
    <p class="page-sub">${total ? "Decide, review and do. Agents pick up your answers on their next run." : "Agents are working. New decisions show up here."}</p>
    <${Section} title="Decisions" n=${decisions.length}>${decisions.map(d => html`<${DecisionCard} key=${d.id} d=${d}/>`)}<//>
    <${Section} title="Reviews" n=${reviews.length}>${reviews.map(t => html`<${TaskCard} key=${t.id} t=${t}><${ReviewActions} task=${t}/><//>`)}<//>
    <${Section} title="Your moves" n=${moves.length}>${moves.map(t => html`<${TaskCard} key=${t.id} t=${t}><${CompleteActions} task=${t}/><//>`)}<//>
    <${Section} title="Unread briefs" n=${briefs.length}>${briefs.map(r => html`<${BriefRow} key=${r.id} r=${r}/>`)}<//>
    ${!total && !briefs.length && html`<${Empty} title="Inbox zero">Nothing needs you right now.<//>`}
    ${answered.length ? html`<div class="h-section">With agents<span class="count">${answered.length}</span></div>
      ${answered.map(d => html`<article class="icard"><${Meta} item=${d} kind="Decision"/><div class="icard-title">${d.title}</div>
        <div class="answered-note">You chose <b>${(d.options.find(o => o.key === d.answer.choice) || {}).label || d.answer.choice}</b> ${ago(d.answer.at)}${d.answer.note ? html` · “${d.answer.note}”` : null} · an agent picks it up next run</div></article>`)}` : null}
  </div></div>`;
}
