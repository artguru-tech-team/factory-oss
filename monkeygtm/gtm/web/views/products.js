// Products: every product on one page. How set up each one is, what it's chasing, and the actions:
// add (with its research kicked off), research, park / activate, remove a mistake.
import { useContext, useEffect, useState, useCallback } from "../vendor/hooks.module.js";
import { html, api, cap } from "../lib.js";
import { Ctx, Icon, Dot, Empty, ErrorLine, Menu } from "../components.js";
import { Shell } from "../dialogs.js";
import { useOverview, goalPace, ownerItems } from "./home.js";

const GOAL_METRICS = ["sales", "revenue", "mrr", "customers", "installs", "signups", "trials", "sessions", "organic_clicks"];
const nf = v => (v === null || v === undefined ? "—" : (Math.round(v * 10) / 10).toLocaleString());
const host = u => (u || "").replace(/^https?:\/\//, "").replace(/\/$/, "");

function useSetup() {
  const [s, setS] = useState(null);
  const load = useCallback(() => api("/api/products/setup").then(setS).catch(() => setS({})), []);
  useEffect(() => { load(); }, [load]);
  return [s, load];
}

// ------------------------------------------------------------------ add

export function AddProductDialog({ onClose, onAdded }) {
  const { act, go } = useContext(Ctx);
  const [f, setF] = useState({ name: "", url: "", repo: "", goalMetric: "", goalTarget: "", research: true });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = k => e => setF(x => ({ ...x, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  const submit = async () => {
    if (!f.name.trim()) { setErr("Give it a name."); return; }
    if (f.goalMetric && !f.goalTarget) { setErr("Add a target for the goal, or pick No goal."); return; }
    setBusy(true); setErr("");
    try {
      const r = await act(() => api("/api/products", { method: "POST", body: { ...f, goalTarget: f.goalTarget === "" ? null : f.goalTarget } }),
        f.research ? `${f.name.trim()} added · the Strategist starts its research` : `${f.name.trim()} added`);
      onClose(); onAdded && onAdded(r.product.id);
      if (!onAdded) go({ view: "products" });
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const onKey = e => { if (e.key === "Enter") submit(); };
  return html`<${Shell} title="Add a product" onClose=${onClose} foot=${html`<${ErrorLine} error=${err}/><span style="flex:1"></span>
      <button class="btn" onClick=${onClose}>Cancel</button>
      <button class="btn primary" disabled=${busy} onClick=${submit}>${busy ? "Adding…" : "Add product"}</button>`}>
    <div class="form-grid pr-form">
      <label class="full">Name<input class="input" autoFocus value=${f.name} onInput=${set("name")} onKeyDown=${onKey} placeholder="e.g. Globex"/></label>
      <label>Website<input class="input" value=${f.url} onInput=${set("url")} onKeyDown=${onKey} placeholder="globex.example"/></label>
      <label>Code repo <span class="muted">optional</span><input class="input" value=${f.repo} onInput=${set("repo")} placeholder="https://github.com/you/repo"/></label>
      <label>Goal <span class="muted">optional</span><select class="input" value=${f.goalMetric} onChange=${set("goalMetric")}>
        <option value="">No goal yet</option>${GOAL_METRICS.map(m => html`<option value=${m}>${cap(m)}</option>`)}</select></label>
      <label>Target<input class="input" inputmode="decimal" value=${f.goalTarget} onInput=${set("goalTarget")} placeholder="50" disabled=${!f.goalMetric}/></label>
      <label class="full pr-check"><input type="checkbox" checked=${f.research} onChange=${set("research")}/>
        <span><b>Ask the agents to research it now</b><br/><span class="muted">The Strategist fills its brief, customer, competitors, positioning and channels, then pitches the first experiments to your inbox.</span></span></label>
    </div>
  <//>`;
}

// ------------------------------------------------------------------ card

function Ring({ done, total, color }) {
  const r = 15, c = 2 * Math.PI * r, pct = total ? done / total : 0;
  return html`<svg class="pr-ring" viewBox="0 0 36 36" width="40" height="40" role="img" aria-label=${`${done} of ${total} set up`}>
    <circle cx="18" cy="18" r=${r} class="track"/>
    <circle cx="18" cy="18" r=${r} class="fill" style=${`stroke:${color};stroke-dasharray:${c * pct} ${c}`}/>
    <text x="18" y="22" text-anchor="middle">${done}/${total}</text></svg>`;
}

function Step({ s, p, onKickoff, kickoff }) {
  const { openTask } = useContext(Ctx);
  let fix = null;
  if (!s.done) {
    if (s.fix === "settings") fix = html`<a class="pr-fix" href=${"#/settings/" + p.id}>Add</a>`;
    else if (s.fix === "sources") fix = html`<a class="pr-fix" href=${"#/settings/" + p.id}>Connect</a>`;
    else if (s.fix === "brand") fix = html`<a class="pr-fix" href=${"#/settings/" + p.id + "?s=brand"}>See</a>`;
    else if (s.fix === "posts") fix = html`<a class="pr-fix" href=${"#/posts/" + p.id}>Connect</a>`;
    else if (s.fix === "kickoff") fix = kickoff
      ? html`<button class="pr-fix" onClick=${() => openTask(kickoff.id)}>${kickoff.key}</button>`
      : p.status === "active" ? html`<button class="pr-fix" onClick=${onKickoff}>Ask agents</button>` : null;
  }
  return html`<li class=${s.done ? "ok" : s.optional ? "opt" : "todo"}>
    <span class="pr-tick" aria-hidden="true">${s.done ? html`<${Icon} name="check" size=${12}/>` : ""}</span>
    <span class="pr-sl">${s.label}${s.optional && !s.done ? html`<span class="muted"> · optional</span>` : ""}</span>
    ${s.detail && html`<span class="muted pr-sd">${s.detail}</span>`}${fix}</li>`;
}

function ProductCard({ p, s, ov, i, fresh, reload }) {
  const { data, act, go } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  const g = goalPace(p, ov && ov.goal);
  const waiting = ownerItems(data, p.id).length;
  const parked = p.status === "parked";
  const kickoff = s && s.kickoff && !["done", "canceled"].includes(s.kickoff.status) ? s.kickoff : null;
  const run = async (path, msg, confirmText) => {
    if (confirmText && !confirm(confirmText)) return;
    try { await act(() => api(`/api/products/${p.id}/${path}`, { method: "POST", body: {} }), msg); reload(); } catch {}
  };
  const doKickoff = () => run("kickoff", `Research for ${p.name} is queued · the Strategist picks it up next`);
  const items = [
    { value: "settings", label: "Settings", icon: html`<${Icon} name="gear" size=${14}/>` },
    parked ? { value: "activate", label: "Activate (agents work on it again)", icon: html`<${Icon} name="play" size=${14}/>` }
      : { value: "park", label: "Park (agents stop working on it)", icon: html`<${Icon} name="pause" size=${14}/>` },
    { value: "remove", label: "Remove (only if added by mistake)", icon: html`<${Icon} name="x" size=${14}/>` },
  ];
  const onMenu = v => {
    if (v === "settings") go({ view: "settings", id: p.id });
    if (v === "park") run("park", `${p.name} parked`, `Park ${p.name}? Agents stop working on it. Nothing is deleted, and you can activate it again any time.`);
    if (v === "activate") run("activate", `${p.name} is active again`);
    if (v === "remove") run("remove", `${p.name} removed`, `Remove ${p.name} for good? This only works if nothing has been done on it yet.`);
  };
  const todo = s ? s.steps.filter(x => !x.done && !x.optional).length : 0;
  return html`<article class=${"card pr-card" + (parked ? " parked" : "") + (fresh ? " fresh" : "")} style=${`--pc:${p.color};--i:${i}`}>
    <div class="pr-top">
      <div class="pr-id">
        <span class="pr-badge" style=${`background:${p.color}`}>${p.prefix}</span>
        <div><a class="pr-name" href=${"#/product/" + p.id}>${p.name}</a>
          <div class="pr-sub">${p.url ? html`<a href=${p.url} target="_blank" rel="noopener noreferrer">${host(p.url)} ↗</a>` : html`<span class="muted">No website yet</span>`}
            ${p.stage ? html` · ${cap(p.stage)}` : ""}</div></div>
      </div>
      ${s ? html`<${Ring} done=${s.done} total=${s.total} color=${p.color}/>` : null}
    </div>
    ${p.tagline ? html`<p class="pr-tag">${p.tagline}</p>` : html`<p class="pr-tag muted">No tagline yet${kickoff ? ": the research will add one" : ""}.</p>`}

    <div class="pr-goal">
      ${g ? html`<div class="pr-gl"><span>Goal · ${nf(g.cur)} of ${nf(g.target)} ${g.label.toLowerCase()}</span>
          ${g.onPace !== null ? html`<span class=${"p-health " + (g.onPace ? "h-ok" : "h-risk")}>${g.onPace ? "On pace" : "Behind"}</span>` : null}</div>
        <div class=${"h-bar" + (g.onPace === false ? " warn" : "")}><i style=${`width:${Math.max(1.5, g.pct * 100)}%`}></i></div>`
      : html`<div class="pr-gl"><span class="muted">No goal yet</span><a class="pr-fix" href=${"#/settings/" + p.id}>Set one</a></div>`}
    </div>

    <div class="pr-stats">
      <a href=${"#/product/" + p.id}><b>${waiting}</b><span>on you</span></a>
      <a href="#/board"><b>${s ? s.counts.open : "—"}</b><span>open tasks</span></a>
      <a href="#/progress"><b>${s ? s.counts.doneWeek : "—"}</b><span>done this week</span></a>
    </div>

    ${s && html`<button class="pr-setup-t" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        ${s.ready ? html`<span class="pr-ready"><${Icon} name="check" size=${12}/>Ready</span>` : html`<span class="pr-need">${todo} to set up</span>`}
        <span class="muted">Setup checklist</span><span style="flex:1"></span><${Icon} name=${open ? "chevron-up" : "chevron-down"} size=${14}/></button>
      ${open && html`<ul class="pr-steps">${s.steps.map(x => html`<${Step} s=${x} p=${p} kickoff=${kickoff} onKickoff=${doKickoff}/>`)}</ul>`}`}

    <div class="pr-foot">
      ${parked ? html`<button class="btn sm" onClick=${() => onMenu("activate")}>Activate</button>`
        : kickoff ? html`<span class="pr-live"><span class="live-dot"></span>Research ${kickoff.status === "in_progress" ? "in progress" : "queued"}</span>`
        : s && !s.files.brief ? html`<button class="btn sm primary" onClick=${doKickoff}>Research it</button>`
        : html`<a class="btn sm" href=${"#/product/" + p.id}>Open</a>`}
      <span style="flex:1"></span>
      <a class="btn sm ghost" href=${"#/settings/" + p.id} aria-label=${p.name + " settings"} title="Settings"><${Icon} name="gear" size=${14}/></a>
      <${Menu} label=${p.name + " actions"} align="right" items=${items} onSelect=${onMenu} trigger=${html`<${Icon} name="dots" size=${14}/>`} class="pr-menu"/>
    </div>
  </article>`;
}

// ------------------------------------------------------------------ v2 row (compact table, owner 2026-11-26)

// The product's own mark from its brand kit (products/<p>/brand/logos), else a quiet monogram.
const MARKS = ["mark-app-icon-128.png", "mark-app-icon.png", "app-icon.svg", "mark.svg", "favicon.svg", "site-icon-270.jpg", "apple-icon.png", "favicon.png"];
export function ProductLogo({ p, size = 28 }) {
  const [i, setI] = useState(0);
  const box = `width:${size}px;height:${size}px;min-width:${size}px;max-width:${size}px;flex:0 0 ${size}px`;
  if (i >= MARKS.length) return html`<span class="pl-logo mono" style=${box}>${(p.prefix || p.name).slice(0, 2)}</span>`;
  return html`<span class="pl-logo" style=${box}><img src=${`/media/brand/${p.id}/logos/${MARKS[i]}`} alt="" onError=${() => setI(i + 1)}/></span>`;
}

function ProductRow({ p, s, ov, reload }) {
  const { data, act, go } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  const g = p.hideNumbers ? null : goalPace(p, ov && ov.goal);
  const waiting = ownerItems(data, p.id).length;
  const parked = p.status === "parked";
  const kickoff = s && s.kickoff && !["done", "canceled"].includes(s.kickoff.status) ? s.kickoff : null;
  const run = async (path, msg, confirmText) => {
    if (confirmText && !confirm(confirmText)) return;
    try { await act(() => api(`/api/products/${p.id}/${path}`, { method: "POST", body: {} }), msg); reload(); } catch {}
  };
  const doKickoff = () => run("kickoff", `Research for ${p.name} is queued · the Strategist picks it up next`);
  const items = [
    { value: "open", label: "Product page", icon: html`<${Icon} name="external" size=${14}/>` },
    parked ? { value: "activate", label: "Activate (agents work on it again)", icon: html`<${Icon} name="play" size=${14}/>` }
      : { value: "park", label: "Park (agents stop working on it)", icon: html`<${Icon} name="pause" size=${14}/>` },
    { value: "remove", label: "Remove (only if added by mistake)", icon: html`<${Icon} name="trash" size=${14}/>` },
  ];
  const onMenu = v => {
    if (v === "open") go({ view: "product", id: p.id });
    if (v === "park") run("park", `${p.name} parked`, `Park ${p.name}? Agents stop working on it. Nothing is deleted, and you can activate it again any time.`);
    if (v === "activate") run("activate", `${p.name} is active again`);
    if (v === "remove") run("remove", `${p.name} removed`, `Remove ${p.name} for good? This only works if nothing has been done on it yet.`);
  };
  const todo = s ? s.steps.filter(x => !x.done && !x.optional).length : 0;
  const stop = e => e.stopPropagation();
  return html`<tr class=${"pl-row" + (parked ? " parked" : "")} onClick=${() => go({ view: "settings", id: p.id })} title=${p.name + " settings"}>
      <td><div class="pl-p"><${ProductLogo} p=${p}/><div class="pl-n"><b>${p.name}</b>
        ${p.url ? html`<a href=${p.url} target="_blank" rel="noopener noreferrer" onClick=${stop}>${host(p.url)}</a>` : html`<span class="muted">No website yet</span>`}</div></div></td>
      <td class="pl-dim">${parked ? "Parked" : p.stage ? cap(p.stage) : "—"}</td>
      <td>${g ? html`<div class="pl-goal"><span class="pl-gb"><i style=${`width:${Math.max(1.5, g.pct * 100)}%`}></i></span>
          <span class="pl-gt">${nf(g.cur)} / ${nf(g.target)} ${g.label.toLowerCase()}</span></div>`
        : p.hideNumbers ? html`<span class="pl-dim">Numbers hidden</span>`
        : html`<a class="pl-dim" href=${"#/settings/" + p.id} onClick=${stop}>Set a goal</a>`}</td>
      <td class=${"pl-pace" + (g && g.onPace === false ? " bad" : "")}>${g && g.onPace !== null ? (g.onPace ? "on pace" : "behind") : ""}</td>
      <td class=${"pl-num" + (waiting ? "" : " z")}>${waiting}</td>
      <td class=${"pl-num" + (s && s.counts.open ? "" : " z")}>${s ? s.counts.open : "—"}</td>
      <td class=${"pl-num" + (s && s.counts.doneWeek ? "" : " z")}>${s ? s.counts.doneWeek : "—"}</td>
      <td onClick=${stop}>${kickoff ? html`<span class="pl-dim"><span class="live-dot"></span> researching</span>`
        : parked ? html`<button class="btn sm" onClick=${() => onMenu("activate")}>Activate</button>`
        : s && !s.files.brief ? html`<button class="btn sm" onClick=${doKickoff}>Research it</button>`
        : s ? html`<button class=${"pl-setup" + (s.ready ? " ok" : "")} onClick=${() => setOpen(!open)} aria-expanded=${open} title="Setup checklist">
            ${s.ready ? html`<${Icon} name="check" size=${14}/>` : `${todo} to finish`}</button>` : null}</td>
      <td class="pl-act" onClick=${stop}><${Menu} label=${p.name + " actions"} align="right" items=${items} onSelect=${onMenu} trigger=${html`<${Icon} name="dots" size=${15}/>`} class="pr-menu"/></td>
    </tr>
    ${open && s && html`<tr class="pl-steps"><td colspan="9"><ul class="pr-steps">${s.steps.map(x => html`<${Step} s=${x} p=${p} kickoff=${kickoff} onKickoff=${doKickoff}/>`)}</ul></td></tr>`}`;
}

// ------------------------------------------------------------------ page

export function ProductsView() {
  const { data, route } = useContext(Ctx);
  const ov = useOverview();
  const [setup, reload] = useSetup();
  const [adding, setAdding] = useState(route.id === "new");
  const [fresh, setFresh] = useState(null);
  const [tab, setTab] = useState("active");
  useEffect(() => { reload(); }, [data, reload]); // refresh after any change
  const active = data.products.filter(p => p.status === "active");
  const parked = data.products.filter(p => p.status === "parked");
  const shown = tab === "active" ? active : tab === "parked" ? parked : data.products;
  const ready = setup ? active.filter(p => setup[p.id] && setup[p.id].ready).length : null;
  const close = () => { setAdding(false); if (route.id === "new") location.hash = "#/products"; };

  return html`<div class="page pr-page pl-page">
    <div class="pl-bar">
      <div class="pl-seg" role="tablist" aria-label="Filter">
        ${[["active", "Active", active.length], ["parked", "Parked", parked.length], ["all", "All", data.products.length]].map(([id, l, n]) =>
          html`<button role="tab" aria-selected=${tab === id} onClick=${() => setTab(id)}>${l}<span>${n}</span></button>`)}
      </div>
      <span class="pl-sub">Agents only work on active products${ready !== null && active.length && ready < active.length ? ` · ${active.length - ready} to finish setting up` : ""}</span>
      <button class="btn primary" onClick=${() => setAdding(true)}><${Icon} name="plus" size=${14}/>Add product</button>
    </div>

    ${!data.products.length && html`<div class="pr-flow" aria-label="How a new product gets going">
      ${[["1", "Add it", "Name and website. A goal if you have one."], ["2", "Agents research it", "Brief, customer, competitors, positioning, channels."],
         ["3", "You decide", "First experiments land in your inbox."], ["4", "They ship", "Pages, posts and PRs, checked in production."]]
        .map(([n, t, d]) => html`<div><span class="pr-n">${n}</span><b>${t}</b><span class="muted">${d}</span></div>`)}
    </div>`}

    ${shown.length ? html`<table class="pl-table">
        <thead><tr><th>Product</th><th>Stage</th><th>Goal</th><th></th><th class="pl-num">On you</th><th class="pl-num">Open</th><th class="pl-num">Done 7d</th><th>Setup</th><th></th></tr></thead>
        <tbody>${shown.map(p => html`<${ProductRow} key=${p.id} p=${p} s=${setup && setup[p.id]} ov=${ov && ov.products[p.id]} reload=${reload}/>`)}</tbody>
      </table>`
      : html`<${Empty} title=${tab === "parked" ? "Nothing parked" : "No products yet"}>${tab === "parked" ? "Park a product from its ⋯ menu to pause all agent work on it." : "Add your first product to get the agents going."}<//>`}

    ${adding && html`<${AddProductDialog} onClose=${close} onAdded=${id => { setTab("active"); setFresh(id); reload(); if (route.id === "new") location.hash = "#/products"; }}/>`}
  </div>`;
}
