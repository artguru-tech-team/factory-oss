// Focus (2026-12-09): Home shows today's few, not the whole list. One button starts Focus mode:
// one card fills the screen, its steps are a checklist, Enter does the main thing and the next card comes.
// Quick wins (approve / decide) clear in one batch. Later is folded and grouped by product, so one product
// can be done in one go.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, Md, store } from "../lib.js";
import { Ctx, Icon, Dot, ErrorLine } from "../components.js";
import { Thread } from "../panel.js";
import { TodoCard, TodoDetails } from "../steps.js";

const KIND = { decide: "Decide", do: "Do", approve: "Approve" };
const keyOf = it => (it.t || it.d).key;
const SNOOZE = "gtm.notNow";
// Titles often repeat the minutes or the product: "Press 'Request indexing' … (8 min)".
export const shortTitle = it => it.title.replace(/\s*\((?:[^()]*,\s*)?~?\d+\s*min\)/g, "").trim();
const ifApprove = desc => ((desc || "").match(/\*\*If you approve:\*\*\s*(.+)/i) || [])[1] || "";
const stripApprove = desc => (desc || "").replace(/^.*\*\*If you approve:\*\*.*\n?/im, "");

function snoozed() { const s = store(SNOOZE) || {}; return s.day === new Date().toDateString() ? s.ids || [] : []; }
function snooze(uid) {
  const today = new Date().toDateString(), s = store(SNOOZE) || {};
  const ids = s.day === today ? s.ids || [] : [];
  store(SNOOZE, { day: today, ids: [...ids.filter(x => x !== uid), uid] });
}

// The owner's list in three piles: today (the Chaser's picks), quick wins, later.
export function piles(data, items) {
  const later = snoozed();
  const open = items.filter(i => !later.includes(i.uid));
  const c = data.chaser && data.chaser.on ? data.chaser.today : null;
  let today = c && c.picked.length ? c.picked.map(k => open.find(i => keyOf(i) === k)).filter(Boolean) : [];
  if (!c || !c.picked.length) today = open.filter(i => !i.waitsOn.length && i.kind !== "approve").slice(0, 3);
  const inToday = new Set(today.map(i => i.uid));
  const quick = open.filter(i => !inToday.has(i.uid) && !i.waitsOn.length && (i.kind === "approve" || (i.kind === "decide" && i.d.reco)));
  const inQuick = new Set(quick.map(i => i.uid));
  const rest = items.filter(i => !inToday.has(i.uid) && !inQuick.has(i.uid));
  return { today, quick, later: rest, doneToday: c ? c.done.length : 0, pickedToday: c ? c.picked.length : 0 };
}

const mins = list => list.reduce((a, i) => a + i.min, 0);

function Row({ it, onOpen, done = false }) {
  const { prodById } = useContext(Ctx);
  const p = prodById[it.productId];
  return html`<button class=${"fx-row" + (done ? " done" : "")} onClick=${onOpen} title=${it.title}>
    <span class=${"fx-kind k-" + it.kind}>${KIND[it.kind]}</span>
    <span class="fx-row-t">${shortTitle(it)}</span>
    ${p && html`<span class="fx-prod"><${Dot} color=${p.color}/>${p.name}</span>`}
    <span class="fx-min">${it.min}m</span>
  </button>`;
}

// ------------------------------------------------------------------ Home

export function FocusHome({ items, onFocus }) {
  const { data, prodById } = useContext(Ctx);
  const { today, quick, later, doneToday, pickedToday } = piles(data, items);
  const [showLater, setShowLater] = useState(false);
  const c = data.chaser || {};
  const byProd = {};
  later.forEach(i => { (byProd[i.productId] = byProd[i.productId] || []).push(i); });
  const allDone = pickedToday > 0 && !today.length;
  return html`<div class="fx-home">
    <section class="fx-today">
      <div class="fx-today-h">
        <div><div class="fx-eyebrow">Today</div>
          <h2>${allDone ? "Done for today." : today.length ? `${today.length} thing${today.length > 1 ? "s" : ""} · about ${mins(today)} min` : "Nothing for you today."}</h2>
          <div class="fx-sub">${allDone ? "Anything below is a bonus." : "Only these. The rest can wait."}
            ${c.on && c.streak ? html` · <b>${c.streak}</b>-day streak` : null}</div></div>
        <span class="spacer"></span>
        ${today.length ? html`<button class="btn primary fx-go" onClick=${() => onFocus(today)}><${Icon} name="play" size=${14}/>Start</button>` : null}
      </div>
      ${pickedToday ? html`<div class="fx-bar" aria-label=${`${doneToday} of ${pickedToday} done`}>${Array.from({ length: pickedToday }, (_, i) => html`<i class=${i < doneToday ? "on" : ""}></i>`)}</div>` : null}
      ${today.length ? html`<div class="fx-rows">${today.map((it, n) => html`<${Row} key=${it.uid} it=${it} onOpen=${() => onFocus(today, n)}/>`)}</div>` : null}
    </section>

    ${quick.length ? html`<section class="fx-card">
      <div class="fx-card-h"><div><b>Quick wins</b> <span class="muted">${quick.length} · ~${mins(quick)} min · approve or pick</span></div>
        <span class="spacer"></span><button class="btn" onClick=${() => onFocus(quick)}><${Icon} name="bolt" size=${14}/>Rapid fire</button></div>
      <div class="fx-rows">${quick.slice(0, 3).map((it, n) => html`<${Row} key=${it.uid} it=${it} onOpen=${() => onFocus(quick, n)}/>`)}</div>
      ${quick.length > 3 ? html`<div class="fx-more muted">+${quick.length - 3} more in Rapid fire</div>` : null}
    </section>` : null}

    ${later.length ? html`<section class="fx-card fx-later">
      <div class="fx-card-h"><button class="linkbtn fx-fold" aria-expanded=${showLater} onClick=${() => setShowLater(s => !s)}>
        <${Icon} name=${showLater ? "chevron-up" : "chevron-down"} size=${14}/><b>Later</b> <span class="muted">${later.length} · not today</span></button></div>
      <div class="fx-batches">${Object.entries(byProd).sort((a, b) => b[1].length - a[1].length).map(([pid, list]) => {
        const p = prodById[pid];
        return html`<button class="fx-batch" onClick=${() => onFocus(list.filter(i => !i.waitsOn.length).concat(list.filter(i => i.waitsOn.length)))}
          title=${`Do ${p ? p.name : "these"} in one go`}>${p && html`<${Dot} color=${p.color}/>`}<span>${p ? p.name : "All"}</span><b>${list.length}</b><span class="muted">${mins(list)}m</span></button>`;
      })}</div>
      ${showLater ? html`<div class="fx-rows">${later.map(it => html`<${Row} key=${it.uid} it=${it} onOpen=${() => onFocus(later, later.indexOf(it))}/>`)}</div>` : null}
    </section>` : null}
  </div>`;
}

// ------------------------------------------------------------------ Focus mode

export function FocusMode({ queue, start = 0, items, onClose }) {
  const { act, prodById, openTask } = useContext(Ctx);
  const [uids] = useState(() => queue.map(i => i.uid));
  const [skipped, setSkipped] = useState(() => uids.slice(0, start));
  const [cleared, setCleared] = useState(0);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [back, setBack] = useState(false);
  const [ask, setAsk] = useState(false);
  const live = uids.map(u => items.find(i => i.uid === u)).filter(Boolean); // done ones drop out on refresh
  const order = [...live.filter(i => !skipped.includes(i.uid)), ...live.filter(i => skipped.includes(i.uid))];
  const it = order[0];
  const total = uids.length, left = live.length;
  useEffect(() => { setNote(""); setBack(false); setAsk(false); setErr(""); }, [it && it.uid]);
  const run = async (fn, msg) => {
    setBusy(true); setErr("");
    try { await act(fn, msg); setCleared(n => n + 1); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const next = () => it && setSkipped(s => [...s.filter(x => x !== it.uid), it.uid]);
  const later = () => { if (!it) return; snooze(it.uid); setSkipped(s => [...s, it.uid]); setCleared(n => n); };
  const doIt = () => run(() => api(`/api/tasks/${it.t.id}/complete`, { method: "POST", body: { note, link: "" } }), "Done. Next one");
  const approve = () => run(() => api(`/api/tasks/${it.t.id}/review`, { method: "POST", body: { action: "approve", note: "" } }), "Approved. Next one");
  const sendBack = () => {
    if (!back) { setBack(true); return; }
    if (!note.trim()) { setErr("One line: what should change?"); return; }
    run(() => api(`/api/tasks/${it.t.id}/review`, { method: "POST", body: { action: "changes", note } }), "Sent back");
  };
  const answer = o => run(() => api(`/api/decisions/${it.d.id}/answer`, { method: "POST", body: { choice: o.key, note } }), `Chosen: ${o.label}`);
  const handOff = () => run(async () => {
    await api("/api/comments", { method: "POST", body: { entityType: "task", entityId: it.t.id,
      body: "Owner: I think an agent can do this. Try it with our tools (Composio, APIs, MCPs, the browser). If it truly needs me, put it back to Your move and say exactly which step is mine." } });
    return api(`/api/tasks/${it.t.id}`, { method: "PATCH", body: { status: "todo", assignee: "agent", agent: it.t.agent && it.t.agent !== "chaser" ? it.t.agent : "builder" } });
  }, "Handed to the agents");
  const reco = it && it.d && it.d.options.find(o => o.key === it.d.reco);
  const primary = !it ? onClose : it.kind === "do" ? (it.waitsOn.length ? next : doIt) : it.kind === "approve" ? approve : reco ? () => answer(reco) : null;

  useEffect(() => {
    const onKey = e => {
      const typing = /^(INPUT|TEXTAREA|SELECT|BUTTON|A|SUMMARY)$/.test(e.target.tagName) && e.key !== "Escape";
      if (e.key === "Escape") { e.preventDefault(); onClose(); return; }
      if (typing || busy || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Enter" && primary) { e.preventDefault(); primary(); }
      else if (e.key === "ArrowRight" || e.key === "j") next();
      else if (e.key === "n") later();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const p = it && prodById[it.productId];
  return html`<div class="fx-overlay" role="dialog" aria-modal="true" aria-label="Focus mode">
    <div class="fx-top">
      <div class="fx-dots" aria-label=${`${total - left} of ${total} cleared`}>${uids.map(u => html`<i class=${!live.find(i => i.uid === u) ? "on" : it && it.uid === u ? "cur" : ""}></i>`)}</div>
      <span class="muted">${total - left} of ${total} cleared</span><span class="spacer"></span>
      <button class="btn ghost" onClick=${onClose} aria-label="Close focus mode"><${Icon} name="x" size=${16}/><kbd>Esc</kbd></button>
    </div>
    ${!it ? html`<div class="fx-stage"><div class="fx-done">
        <div class="fx-done-mark"><${Icon} name="check" size=${28}/></div>
        <h2>All clear.</h2><p class="muted">${cleared ? `${cleared} off your plate.` : "Nothing left in this batch."} The agents take it from here.</p>
        <button class="btn primary fx-go" onClick=${onClose}>Back to Home</button></div></div>`
    : html`<div class="fx-stage"><article class="fx-focus">
      <div class="fx-meta"><span class=${"fx-kind k-" + it.kind}>${KIND[it.kind]}</span>
        ${p && html`<span class="fx-prod"><${Dot} color=${p.color}/>${p.name}</span>`}
        <span class="fx-min">~${it.min} min</span><span class="mono muted">${keyOf(it)}</span></div>
      <h1 class="fx-title">${shortTitle(it)}</h1>
      ${it.why ? html`<p class=${"fx-why" + (it.waitsOn.length ? " wait" : "")}>${it.why}</p>` : null}

      ${it.kind === "do" && html`<div class="fx-body"><${TodoCard} task=${it.t}/><${TodoDetails} task=${it.t}/></div>`}
      ${it.kind === "approve" && html`<div class="fx-body">
        ${ifApprove(it.t.description) ? html`<p class="fx-if"><b>If you approve:</b> ${ifApprove(it.t.description)}</p>` : html`<p class="fx-if">The agents finished this. It goes out when you approve.</p>`}
        ${it.t.link && /^https?:/.test(it.t.link) ? html`<p><a href=${it.t.link} target="_blank" rel="noopener noreferrer">Open what they made ↗</a></p>` : null}
        ${it.t.description ? html`<details class="fx-draft"><summary>Read the draft</summary><${Md} text=${stripApprove(it.t.description)} class="body-md"/></details>` : null}
      </div>`}
      ${it.kind === "decide" && html`<div class="fx-body">
        ${it.d.why ? html`<p class="fx-if">${it.d.why}</p>` : null}
        <div class="fx-opts">${[...it.d.options].sort((a, b) => (b.key === it.d.reco) - (a.key === it.d.reco)).map(o => html`
          <button class=${"fx-opt" + (o.key === it.d.reco ? " fx-sugg" : "")} disabled=${busy} onClick=${() => answer(o)}>
            ${o.key === it.d.reco ? html`<span class="fx-reco">Suggested · Enter</span>` : null}<span>${o.label}</span></button>`)}</div>
        ${it.d.body ? html`<details class="fx-draft"><summary>Read the full brief</summary><${Md} text=${it.d.body} class="body-md"/></details>` : null}
      </div>`}

      ${back ? html`<input class="input" autoFocus placeholder="What should change? (one line)" value=${note} onInput=${e => setNote(e.target.value)} aria-label="Note"/>` : null}
      <${ErrorLine} error=${err}/>
      <div class="fx-actions">
        ${it.kind === "do" && !it.waitsOn.length ? html`<button class="btn primary fx-go" disabled=${busy} onClick=${doIt}><${Icon} name="check" size=${15}/>I did it <kbd>Enter</kbd></button>` : null}
        ${it.kind === "approve" ? html`<button class="btn primary fx-go" disabled=${busy} onClick=${approve}><${Icon} name="check" size=${15}/>Approve <kbd>Enter</kbd></button>
          <button class="btn" disabled=${busy} onClick=${sendBack}>${back ? "Send back with this note" : "Send back…"}</button>` : null}
        <span class="spacer"></span>
        <button class="btn ghost" disabled=${busy} onClick=${later} title="Hide it until tomorrow">Not today <kbd>N</kbd></button>
        <button class="btn ghost" disabled=${busy} onClick=${next}>Skip <kbd>→</kbd></button>
      </div>
      <div class="fx-links">
        ${it.kind === "do" ? html`<button class="linkbtn" disabled=${busy} onClick=${handOff}><${Icon} name="agent" size=${13}/>An agent could do this</button>` : null}
        <button class="linkbtn" onClick=${() => setAsk(a => !a)}><${Icon} name="chat" size=${13}/>${ask ? "Hide" : "Ask the agents"}</button>
        ${it.t ? html`<button class="linkbtn" onClick=${() => { onClose(); openTask(it.t.id); }}>Open the full ticket</button>` : null}
      </div>
      ${ask ? html`<div class="fx-ask"><${Thread} entityType=${it.d ? "decision" : "task"} entityId=${it.d ? it.d.id : it.t.id} ask=${true}/></div>` : null}
    </article></div>`}
  </div>`;
}
