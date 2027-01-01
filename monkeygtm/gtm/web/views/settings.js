// Product settings: basics, goal, links, business, customer, notes, and data sources.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago, cap } from "../lib.js";
import { Ctx, Icon, Dot, Empty, ErrorLine } from "../components.js";
import { Topbar } from "./inbox.js";
import { BrandKit } from "./brand.js";
import { ProductLogo } from "./products.js";
import { store } from "../lib.js";
import { DailyMix } from "./posts.js";

// Social posts for one product: how many posts a day by kind (owner, 2026-12-01), and the default for every
// posting product. Saves right away (no Save button needed).
function PostsMix({ product }) {
  const { act } = useContext(Ctx);
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const load = () => api("/api/posts").then(x => { setS(x.config); setErr(""); }).catch(e => setErr(e.message));
  useEffect(() => { load(); }, [product.id]);
  const run = (path, body, msg) => act(() => api(path, { method: "POST", body }), msg).then(load).catch(load);
  if (!s) return html`<div class=${err ? "banner" : "muted"}>${err || "Loading…"}</div>`;
  const pc = (s.products || {})[product.id] || {};
  const m = (s.mix || {})[product.id] || {};
  const def = s.daily || {};
  const step = (k, v) => run("/api/posts/settings", { daily: { ...def, [k]: Math.max(0, Math.min(10, v)) } }, "Default mix saved");
  return html`
    <${Section} title="Posts per day" sub=${`How many posts ${product.name} gets each day. They're published at evenly spread times between ${s.day_start} and ${s.day_end}.`}>
      ${!pc.on ? html`<div class="banner">Not in the posts rotation: turn it on in the Posts tab first.</div>` : null}
      <div class="muted" style="margin-bottom:10px">${m.posting ? "Posting: finished posts go out on their own."
        : pc.hold ? "On hold: posts are made for you to score but never scheduled by themselves."
        : !pc.switch ? "Post switch off: posts wait in the Posts tab for your Schedule button."
        : "No channel connected yet: posts wait in the Posts tab."}</div>
      <${DailyMix} pid=${product.id} cfg=${s} run=${run}/>
    <//>
    <${Section} title="Default for every posting product" sub="Products without their own mix use this once they're posting (switch on, channels connected).">
      <div class="po-mix"><div class="po-mix-row">${["static", "carousel", "reel"].map(k => html`<div class="po-mix-k">
        <span>${{ static: "Static", carousel: "Carousel", reel: "Reel" }[k]}</span>
        <div class="po-step"><button class="btn sm" aria-label=${`Fewer ${k}`} disabled=${!def[k]} onClick=${() => step(k, def[k] - 1)}>−</button>
          <b>${def[k]}</b><button class="btn sm" aria-label=${`More ${k}`} disabled=${def[k] >= 10} onClick=${() => step(k, def[k] + 1)}>+</button></div></div>`)}</div></div>
    <//>`;
}

const STAGES = ["idea", "building", "pre-launch", "launched", "growing", "mature"];
const GOAL_METRICS = ["sales", "revenue", "mrr", "customers", "installs", "signups", "trials", "sessions", "organic_clicks"];
const SWATCHES = ["#5e6ad2", "#2f9e6e", "#d9822b", "#c2410c", "#7c3aed", "#0e7490", "#be185d", "#737373"];

function formFrom(p) {
  return {
    name: p.name, tagline: p.tagline || "", description: p.description || "", stage: p.stage || "", status: p.status,
    color: p.color, url: p.url || "", repo: p.repo || "", links: (p.links || []).map(l => ({ ...l })),
    pricing: p.pricing || "", budgetMonthly: p.budgetMonthly ?? "", currency: p.currency || "USD", icp: p.icp || "",
    goalMetric: p.goal.metric || "", goalTarget: p.goal.target ?? "", goalDue: p.goal.due || "", goalNote: p.goal.note || "",
    notes: p.notes || "", hideNumbers: !!p.hideNumbers,
    review: { on: false, branch: "monkeygtm", base: "", reviewer: "", note: "", ...(p.review || {}) },
  };
}

const Field = ({ label, hint, children, full }) => html`<label class=${"sfield" + (full ? " full" : "")}><span class="sfield-label">${label}</span>${children}${hint ? html`<span class="sfield-hint">${hint}</span>` : null}</label>`;

function Section({ title, sub, children }) {
  return html`<section class="ssection"><div class="ssection-head"><h3>${title}</h3>${sub ? html`<p>${sub}</p>` : null}</div><div class="ssection-body">${children}</div></section>`;
}

function SourceForm({ product, types, initial, onDone }) {
  const { act } = useContext(Ctx);
  const [type, setType] = useState(initial ? initial.type : "ga4");
  const t = types.find(x => x.type === type) || types[0];
  const [name, setName] = useState(initial ? initial.name : "");
  const [cfg, setCfg] = useState(() => {
    const c = { ...(initial ? initial.config : {}) };
    Object.keys(c).forEach(k => { if (typeof c[k] === "object") c[k] = JSON.stringify(c[k], null, 2); });
    return c;
  });
  const [err, setErr] = useState("");
  const save = async () => {
    setErr("");
    try {
      if (initial) await act(() => api(`/api/sources/${initial.id}`, { method: "PATCH", body: { name, config: cfg } }), "Source saved");
      else await act(() => api("/api/sources", { method: "POST", body: { productId: product.id, type, name, config: cfg } }), "Source added");
      onDone();
    } catch (e) { setErr(e.message); }
  };
  return html`<div class="card src-form">
    <div class="sgrid">
      ${!initial && html`<${Field} label="Type"><select class="input" value=${type} onChange=${e => { setType(e.target.value); setCfg({}); }}>
        ${types.map(x => html`<option value=${x.type}>${x.label}${x.via === "composio" ? " · Composio" : x.via === "direct" ? " · direct API" : ""}</option>`)}</select><//>`}
      <${Field} label="Name"><input class="input" value=${name} placeholder=${t.label} onInput=${e => setName(e.target.value)}/><//>
      ${t.fields.map(f => html`<${Field} label=${f.label} full=${f.multiline}>
        ${f.multiline ? html`<textarea class="textarea mono-input" rows="4" placeholder=${f.placeholder || ""} value=${cfg[f.key] || ""} onInput=${e => setCfg({ ...cfg, [f.key]: e.target.value })}></textarea>`
          : html`<input class="input" placeholder=${f.placeholder || ""} value=${cfg[f.key] || ""} onInput=${e => setCfg({ ...cfg, [f.key]: e.target.value })}/>`}<//>`)}
    </div>
    ${t.metrics.length ? html`<div class="muted src-metrics">Brings in: ${t.metrics.map(m => html`<span class="chip">${m}</span>`)}</div>` : null}
    ${type === "manual" && html`<div class="muted src-metrics">No connection: you (or agents) type values below or with <span class="mono">gtm value</span>.</div>`}
    <div class="answer-row" style="justify-content:flex-end"><${ErrorLine} error=${err}/><span style="flex:1"></span>
      <button class="btn" onClick=${onDone}>Cancel</button><button class="btn primary" onClick=${save}>${initial ? "Save source" : "Add source"}</button></div>
  </div>`;
}

function Sources({ product }) {
  const { act, data } = useContext(Ctx);
  const [list, setList] = useState(null);
  const [types, setTypes] = useState([]);
  const [editing, setEditing] = useState(null); // "new" | source
  const [busy, setBusy] = useState(null);
  const [manual, setManual] = useState({ metric: "sales", value: "", date: "" });
  const [mErr, setMErr] = useState("");
  const load = () => api(`/api/sources?productId=${product.id}`).then(r => { setList(r.sources); setTypes(r.types); });
  useEffect(() => { load(); }, [product.id]);
  const run = async (fn, msg, id) => { setBusy(id); try { await act(fn, msg); await load(); } catch (_) { } finally { setBusy(null); } };
  const addManual = async () => {
    setMErr("");
    try { await act(() => api("/api/metrics/manual", { method: "POST", body: { productId: product.id, ...manual } }), "Value saved"); setManual({ ...manual, value: "" }); }
    catch (e) { setMErr(e.message); }
  };
  return html`<${Section} title="Data sources" sub="Where the growth numbers come from. Agents sync them every morning; you can sync any time.">
    ${!data.composioConfigured && html`<div class="callout"><b>Composio isn't connected.</b> Google Analytics, Search Console, Ads and Supabase sources need it.
      Run <span class="mono">.\\gtm.cmd composio key</span> and paste your consumer key (Composio → For You → Sessions & API Key).</div>`}
    ${list === null ? html`<div class="muted">Loading…</div>` : list.length === 0 && editing !== "new" ? html`<${Empty} title="No data sources">Add Google Analytics, Search Console, ads, a SQL query, any Composio tool, or a custom API.<//>` :
      html`<div class="src-list">${list.map(s => editing && editing.id === s.id ? html`<${SourceForm} product=${product} types=${types} initial=${s} onDone=${() => { setEditing(null); load(); }}/>` : html`
        <div class="src-row">
          <span class=${"src-dot " + s.lastStatus} title=${s.lastStatus}></span>
          <div class="src-main"><div class="src-name">${s.name} <span class="muted">· ${s.typeLabel}</span>${!s.enabled ? html` <span class="chip">Off</span>` : null}</div>
            <div class="muted src-meta">${s.type === "manual" ? "Manual entry" : s.lastSyncAt ? `Synced ${ago(s.lastSyncAt)} · ${s.lastRows} values` : "Never synced"}</div>
            ${s.lastError && html`<div class="err">${s.lastError}</div>`}</div>
          ${s.type !== "manual" && html`<button class="btn" disabled=${busy === s.id || !s.enabled} onClick=${() => run(() => api(`/api/sources/${s.id}/sync`, { method: "POST", body: {} }), null, s.id)}>${busy === s.id ? "Syncing…" : "Sync"}</button>`}
          <button class="btn ghost" onClick=${() => run(() => api(`/api/sources/${s.id}`, { method: "PATCH", body: { enabled: !s.enabled } }), s.enabled ? "Source turned off" : "Source turned on")}>${s.enabled ? "Turn off" : "Turn on"}</button>
          <button class="btn ghost" onClick=${() => setEditing(s)}>Edit</button>
          <button class="btn ghost" onClick=${() => { if (window.confirm(`Remove ${s.name} and its stored values?`)) run(() => api(`/api/sources/${s.id}/remove`, { method: "POST", body: {} }), "Source removed"); }}>Remove</button>
        </div>`)}</div>`}
    ${editing === "new" ? html`<${SourceForm} product=${product} types=${types} onDone=${() => { setEditing(null); load(); }}/>`
      : html`<button class="btn" style="margin-top:10px" onClick=${() => setEditing("new")}><${Icon} name="plus" size=${14}/>Add data source</button>`}
    <div class="manual">
      <div class="sfield-label">Type a value by hand</div>
      <div class="answer-row">
        <input class="input" style="max-width:160px" placeholder="metric (e.g. sales)" value=${manual.metric} onInput=${e => setManual({ ...manual, metric: e.target.value })} aria-label="Metric"/>
        <input class="input" style="max-width:120px" inputmode="decimal" placeholder="value" value=${manual.value} onInput=${e => setManual({ ...manual, value: e.target.value })} aria-label="Value"/>
        <input class="input" style="max-width:160px" type="date" value=${manual.date} onInput=${e => setManual({ ...manual, date: e.target.value })} aria-label="Date"/>
        <button class="btn" onClick=${addManual}>Save value</button>
      </div><${ErrorLine} error=${mErr}/>
    </div>
  <//>`;
}

// Product dropdown at the top of the settings menu (logo + name).
function ProductPick({ product }) {
  const { data, go } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const off = e => { if (!e.target.closest(".st-pick")) setOpen(false); };
    document.addEventListener("mousedown", off);
    return () => document.removeEventListener("mousedown", off);
  }, [open]);
  return html`<div class="st-pick">
    <button class="st-pick-btn" onClick=${() => setOpen(!open)} aria-expanded=${open} aria-label="Product">
      <${ProductLogo} p=${product} size=${20}/><span class="st-l">${product.name}</span><${Icon} name="chevron" size=${14}/></button>
    ${open && html`<div class="st-pick-pop">${data.products.map(p => html`<button class=${"st-ni" + (p.id === product.id ? " on" : "")}
        onClick=${() => { setOpen(false); go({ view: "settings", id: p.id }); }}>
      <${ProductLogo} p=${p} size=${18}/><span class="st-l">${p.name}</span>${p.status === "parked" ? html`<em>parked</em>` : null}</button>`)}</div>`}
  </div>`;
}

export function SettingsView() {
  const { data, route, act, go } = useContext(Ctx);
  const product = data.products.find(p => p.id === route.id) || data.products[0];
  const [f, setF] = useState(product ? formFrom(product) : null);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => { if (product) setF(formFrom(product)); }, [product && product.id]);
  if (!product || !f) return html`<${Topbar} title="Settings"/><div class="content"><div class="page"><${Empty} title="No product"/></div></div>`;
  const set = k => e => setF({ ...f, [k]: e.target ? e.target.value : e });
  const dirty = JSON.stringify(f) !== JSON.stringify(formFrom(product));
  const save = async () => {
    setSaving(true); setErr("");
    try {
      const body = { ...f, goalTarget: f.goalTarget === "" ? null : f.goalTarget, budgetMonthly: f.budgetMonthly === "" ? null : f.budgetMonthly,
        goalDue: f.goalDue || "", links: f.links.filter(l => l.url.trim()) };
      await act(() => api(`/api/products/${product.id}`, { method: "PATCH", body }), "Settings saved");
    } catch (e) { setErr(e.message); } finally { setSaving(false); }
  };
  const link = (i, k, v) => setF({ ...f, links: f.links.map((l, j) => j === i ? { ...l, [k]: v } : l) });

  // v2: T3-style settings: a compact menu on the left, one section on the right.
  const SECS = [
    ["basics", "General", "box"], ["goal", "Goal & numbers", "chart"], ["links", "Links", "link"], ["code", "Code changes", "board"],
    ["business", "Business", "bolt"], ["customer", "Customer", "people"], ["brand", "Brand kit", "image"], ["posts", "Social posts", "calendar"], ["sources", "Data sources", "activity"],
    ["notes", "Notes", "edit"],
  ];
  const want = (new URLSearchParams((location.hash.split("?")[1]) || "")).get("s") || store("gtm.settings.sec") || "basics";
  const [sec, setSec] = useState(SECS.some(s => s[0] === want) ? want : "basics");
  const pick = id => { setSec(id); store("gtm.settings.sec", id); };
  const cur = SECS.find(s => s[0] === sec);

  return html`<div class="st-wrap">
  <nav class="st-nav" aria-label="Product settings">
    <${ProductPick} product=${product}/>
    ${SECS.map(([id, label, icon]) => html`<button class=${"st-ni" + (sec === id ? " on" : "")} onClick=${() => pick(id)}>
      <${Icon} name=${icon} size=${15}/><span class="st-l">${label}</span></button>`)}
  </nav>
  <div class="st-main">
    <header class="st-head"><div><h2>${cur[1]}</h2></div><span class="spacer"></span>
      ${dirty ? html`<span class="muted st-unsaved">Unsaved changes</span>` : null}
      <button class="btn primary" disabled=${!dirty || saving} onClick=${save}>${saving ? "Saving…" : dirty ? "Save" : "Saved"}</button></header>
    ${err && html`<div class="banner">${err}</div>`}
    ${sec === "basics" && html`<${Section} title="General" sub="What this product is, in a line agents can reuse.">
      <div class="sgrid">
        <${Field} label="Name"><input class="input" value=${f.name} onInput=${set("name")}/><//>
        <${Field} label="Stage"><select class="input" value=${f.stage} onChange=${set("stage")}><option value="">—</option>${STAGES.map(s => html`<option value=${s}>${cap(s)}</option>`)}</select><//>
        <${Field} label="Tagline" full><input class="input" value=${f.tagline} placeholder="What it does, in one line" onInput=${set("tagline")}/><//>
        <${Field} label="Description" full><textarea class="textarea" rows="3" value=${f.description} onInput=${set("description")}></textarea><//>
        <${Field} label="Status" hint="Parked products get no agent work."><select class="input" value=${f.status} onChange=${set("status")}><option value="active">Active</option><option value="parked">Parked</option></select><//>
        <${Field} label="Colour"><div class="swatches">${SWATCHES.map(c => html`<button type="button" class=${"swatch" + (f.color === c ? " on" : "")} style=${`background:${c}`} aria-label=${c} aria-pressed=${f.color === c} onClick=${() => setF({ ...f, color: c })}></button>`)}</div><//>
      </div>
    <//>`}
    ${sec === "goal" && html`<${Section} title="Goal" sub="The one number this product is chasing. Numbers tracks progress against it.">
      <div class="sgrid">
        <${Field} label="Metric"><select class="input" value=${f.goalMetric} onChange=${set("goalMetric")}><option value="">No goal</option>${GOAL_METRICS.map(m => html`<option value=${m}>${cap(m)}</option>`)}</select><//>
        <${Field} label="Target"><input class="input" inputmode="decimal" value=${f.goalTarget} placeholder="50" onInput=${set("goalTarget")}/><//>
        <${Field} label="By"><input class="input" type="date" value=${f.goalDue} onInput=${set("goalDue")}/><//>
        <${Field} label="In words"><input class="input" value=${f.goalNote} placeholder="First 50 sales" onInput=${set("goalNote")}/><//>
      </div>
    <//>
    <${Section} title="Visibility" sub="Agents keep tracking it either way. This only changes what you see.">
      <label class="st-switch"><span class=${"switch" + (!f.hideNumbers ? " on" : "")}><input type="checkbox" checked=${!f.hideNumbers}
          onChange=${e => setF({ ...f, hideNumbers: !e.target.checked })} aria-label="Show in Numbers"/><i></i></span>
        <span><b>Show ${f.name || "this product"} in Numbers and cards</b>
          <span class="muted">Off: left out of the Numbers page, the "All products" totals, the goal cards on Home and the goal bars.</span></span></label>
    <//>`}
    ${sec === "links" && html`<${Section} title="Links" sub="Where it lives. Agents use the repo for pull requests and the website for audits.">
      <div class="sgrid">
        <${Field} label="Website"><input class="input" value=${f.url} placeholder="https://acme.example" onInput=${set("url")}/><//>
        <${Field} label="Git repo"><input class="input" value=${f.repo} placeholder="https://github.com/you/repo" onInput=${set("repo")}/><//>
      </div>
      ${f.links.map((l, i) => html`<div class="link-row"><input class="input" placeholder="Label" value=${l.label} onInput=${e => link(i, "label", e.target.value)} aria-label="Link label"/>
        <input class="input" placeholder="https://" value=${l.url} onInput=${e => link(i, "url", e.target.value)} aria-label="Link URL"/>
        <button class="btn ghost" aria-label="Remove link" onClick=${() => setF({ ...f, links: f.links.filter((_, j) => j !== i) })}><${Icon} name="x" size=${14}/></button></div>`)}
      <button class="btn ghost" onClick=${() => setF({ ...f, links: [...f.links, { label: "", url: "" }] })}><${Icon} name="plus" size=${14}/>Add link (docs, demo, socials…)</button>
    <//>`}
    ${sec === "code" && html`<${Section} title="Code changes" sub="Where the agents put code they write for this product.">
      <div class="rv-modes" role="radiogroup" aria-label="Where code changes go">
        <button type="button" role="radio" aria-checked=${!f.review.on} class=${"rv-mode" + (!f.review.on ? " on" : "")} onClick=${() => setF({ ...f, review: { ...f.review, on: false } })}>
          <b>Autopilot</b><span>Agents open a PR, check it, merge, deploy and test production (ship.md).</span></button>
        <button type="button" role="radio" aria-checked=${f.review.on} class=${"rv-mode" + (f.review.on ? " on" : "")} onClick=${() => setF({ ...f, review: { ...f.review, on: true } })}>
          <b>Review branch</b><span>Agents only push to their own branch. One PR waits for a person to check and merge. Nothing deploys.</span></button>
      </div>
      ${f.review.on && html`<div class="sgrid" style="margin-top:12px">
        <${Field} label="Agents' branch" hint="Created from the target if it doesn't exist."><input class="input mono-input" value=${f.review.branch} placeholder="monkeygtm" onInput=${e => setF({ ...f, review: { ...f.review, branch: e.target.value } })}/><//>
        <${Field} label="PR goes into" hint="Empty = the repo's default branch."><input class="input mono-input" value=${f.review.base} placeholder="staging" onInput=${e => setF({ ...f, review: { ...f.review, base: e.target.value } })}/><//>
        <${Field} label="Reviewer (GitHub username)" hint="Asked to review the PR."><input class="input" value=${f.review.reviewer} placeholder="octocat" onInput=${e => setF({ ...f, review: { ...f.review, reviewer: e.target.value } })}/><//>
        <${Field} label="Note for the agents"><input class="input" value=${f.review.note} placeholder="Sam merges; production stays my call" onInput=${e => setF({ ...f, review: { ...f.review, note: e.target.value } })}/><//>
      </div>
      ${/github\.com\/[^/]+\/[^/]+/.test(f.repo) && f.review.branch ? html`<a class="btn sm" style="margin-top:10px" target="_blank" rel="noopener noreferrer"
        href=${f.repo.replace(/\.git$/, "").replace(/\/$/, "") + "/pulls?q=is%3Apr+is%3Aopen+head%3A" + encodeURIComponent(f.review.branch)}>Open the review PR ↗</a>` : null}`}
    <//>`}
    ${sec === "business" && html`<${Section} title="Business" sub="Pricing and what you're willing to spend on growth each month.">
      <div class="sgrid">
        <${Field} label="Pricing" full><input class="input" value=${f.pricing} placeholder="$9/month, $90/year" onInput=${set("pricing")}/><//>
        <${Field} label="Monthly growth budget"><input class="input" inputmode="decimal" value=${f.budgetMonthly} placeholder="200" onInput=${set("budgetMonthly")}/><//>
        <${Field} label="Currency"><select class="input" value=${f.currency} onChange=${set("currency")}>${["USD", "EUR", "GBP", "TND", "AED"].map(c => html`<option>${c}</option>`)}</select><//>
      </div>
    <//>`}
    ${sec === "customer" && html`<${Section} title="Customer" sub="Who buys, in a few lines. The full research lives in products/${product.id}/icp.md.">
      <textarea class="textarea" rows="6" value=${f.icp} placeholder="Who buys it, in one line…" onInput=${set("icp")}></textarea>
    <//>`}
    ${sec === "brand" && html`<${BrandKit} product=${product}/>`}
    ${sec === "posts" && html`<${PostsMix} product=${product}/>`}
    ${sec === "sources" && html`<${Sources} product=${product}/>`}
    ${sec === "notes" && html`<${Section} title="Notes" sub="Anything agents should always keep in mind.">
      <textarea class="textarea" rows="6" value=${f.notes} onInput=${set("notes")}></textarea>
    <//>`}
  </div></div>`;
}
