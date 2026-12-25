// Reddit: the Community agent drafts replies to fresh threads and own posts; you approve each one (Approve posts it
// with your Reddit account, within the daily limit), skip it with a reason, or post it yourself and paste the link.
import { useCallback, useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago, store } from "../lib.js";
import { Ctx, Icon, Dot, Empty, ErrorLine } from "../components.js";
import { ConnectionLine } from "./connections.js";

const TABS = [
  ["review", "To review", i => i.status === "suggested"],
  ["queued", "Waiting to post", i => ["queued", "posting", "failed"].includes(i.status)],
  ["posted", "Posted", i => i.status === "posted"],
  ["closed", "Skipped · removed", i => ["skipped", "removed"].includes(i.status)],
  ["all", "All", () => true],
];
const ST = { suggested: ["To review", "s-sug"], queued: ["Waiting", "s-dra"], posting: ["Posting…", "s-dra"], posted: ["Posted", "s-won"],
  failed: ["Failed", "s-los"], skipped: ["Skipped", "s-ski"], removed: ["Removed by mods", "s-los"] };
const chips = s => (s || []).map(x => html`<span class="rd-chip">${x}</span>`);

function ItemCard({ it, prod, reload }) {
  const { act } = useContext(Ctx);
  const [body, setBody] = useState(it.body);
  const [title, setTitle] = useState(it.title);
  const [mode, setMode] = useState(null); // "skip" | "manual"
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { setBody(it.body); setTitle(it.title); }, [it.id, it.updatedAt]);
  const dirty = body !== it.body || title !== it.title;
  const post = async (path, b, msg) => {
    setBusy(true); setErr("");
    try { const r = await act(() => api(`/api/reddit/items/${it.key}/${path}`, { method: "POST", body: b }), msg); setMode(null); setNote(""); reload(); return r; }
    catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const approve = async () => {
    if (dirty) await post("edit", { body, title: it.kind === "post" ? title : undefined }, "Draft saved");
    if (!confirm(`Post this ${it.kind} on r/${it.subreddit} with your Reddit account?`)) return;
    const r = await post("approve", {}, null);
    if (r && r.queued) setErr(`Queued: ${r.why}. It goes out by itself when allowed.`);
    else if (r && r.ok === false) setErr(r.error);
  };
  const [label, tone] = ST[it.status] || [it.status, ""];
  const editable = ["suggested", "queued", "failed"].includes(it.status);
  const words = body.trim().split(/\s+/).filter(Boolean).length;
  return html`<article class=${"card rd-card" + (it.status === "posted" ? " done" : "")} style=${`--pc:${(prod || {}).color || "#ea580c"}`}>
    <div class="rd-top">
      <span class="rd-sub">r/${it.subreddit}</span><span class=${"rd-kind " + it.kind}>${it.kind === "reply" ? "Reply" : "Post"}</span>
      <span class="cr-pchip"><${Dot} color=${(prod || {}).color}/>${(prod || {}).name || it.productId}</span>
      <span class="spacer"></span>${it.fit ? html`<span class="cr-fit" title="Fit"><span class="cr-fitbar"><i style=${`width:${it.fit * 10}%`}></i></span>${it.fit}</span>` : null}
      <span class=${"cr-stage " + tone}>${label}</span><span class="mono muted">${it.key}</span>
    </div>
    ${it.kind === "reply" ? html`<a class="rd-thread" href=${it.thread.url} target="_blank" rel="noopener noreferrer">
        <b>${it.thread.title}</b><span class="muted">${it.thread.author ? `u/${it.thread.author} · ` : ""}${it.thread.score ?? "?"} upvotes · ${it.thread.comments ?? "?"} comments${it.thread.createdAt ? " · " + it.thread.createdAt : ""} ↗</span></a>` : null}
    <div class="rd-why"><span><b>Why:</b> ${it.why}</span><span><b>Sub rules:</b> ${it.rules}</span></div>
    ${it.kind === "post" ? (editable ? html`<input class="input rd-title" value=${title} maxlength="300" onInput=${e => setTitle(e.target.value)} aria-label="Post title"/>` : html`<div class="rd-ptitle">${it.title}</div>`) : null}
    ${editable ? html`<textarea class="textarea rd-body" rows=${Math.min(14, Math.max(5, body.split("\n").length + 2))} value=${body} onInput=${e => setBody(e.target.value)} aria-label="Draft"></textarea>
        <div class="rd-meta muted">${words} words${dirty ? " · edited" : ""}${it.error ? html` · <span class="cr-due">${it.error}</span>` : ""}</div>`
      : html`<div class="rd-text">${it.body}</div>`}
    ${it.status === "posted" || it.status === "removed" ? html`<div class="rd-res">
        <span><b>${it.score ?? "—"}</b> upvotes</span><span><b>${it.comments ?? "—"}</b> replies</span>
        <span class="muted">${it.postedBy === "owner" ? "posted by you" : "posted on your OK"} · ${ago(it.postedAt)}${it.checkedAt ? ` · checked ${ago(it.checkedAt)}` : ""}</span>
        <span class="spacer"></span>${it.postedUrl && html`<a class="btn sm" href=${it.postedUrl} target="_blank" rel="noopener noreferrer">Open on Reddit ↗</a>`}</div>` : null}
    ${mode ? html`<div class="cr-ask"><label>${mode === "skip" ? "Why skip? (the agent learns from it)" : "Link to what you posted"}
        <input class="input" autoFocus value=${note} placeholder=${mode === "skip" ? "too promotional, wrong sub…" : "https://www.reddit.com/r/…/comments/…"} onInput=${e => setNote(e.target.value)}/></label>
        <div class="row"><button class="btn sm" onClick=${() => setMode(null)}>Cancel</button>
        <button class="btn sm primary" disabled=${busy || (mode === "manual" && !note.trim())} onClick=${() => mode === "skip" ? post("skip", { note }, "Skipped") : post("manual", { url: note }, "Marked posted")}>${mode === "skip" ? "Skip" : "Save"}</button></div></div>`
      : editable ? html`<div class="rd-actions">
        <button class="btn primary" disabled=${busy} onClick=${approve}><${Icon} name="check" size=${14}/>${it.status === "failed" ? "Try again" : it.status === "queued" ? "Post as soon as allowed" : "Approve & post"}</button>
        ${dirty && html`<button class="btn" disabled=${busy} onClick=${() => post("edit", { body, title: it.kind === "post" ? title : undefined }, "Draft saved")}>Save draft</button>`}
        <button class="btn" onClick=${() => { navigator.clipboard && navigator.clipboard.writeText((it.kind === "post" ? title + "\n\n" : "") + body); setMode("manual"); window.open(it.kind === "reply" ? it.thread.url : `https://www.reddit.com/r/${it.subreddit}/submit`, "_blank"); }}>Copy & post myself</button>
        <span class="spacer"></span><button class="btn ghost" onClick=${() => setMode("skip")}>Skip</button></div>` : null}
    <${ErrorLine} error=${err}/>
  </article>`;
}

function ProductReddit({ p, pc, st, onSave }) {
  const [edit, setEdit] = useState(false);
  const [f, setF] = useState({ subreddits: pc.subreddits.join(", "), keywords: pc.keywords.join(", "), brief: pc.brief, target: pc.target });
  return html`<div class=${"cr-prod" + (pc.on ? " on" : "")} style=${`--pc:${p.color}`}>
    <div class="cr-prod-h"><${Dot} color=${p.color}/><b>${p.name}</b><span class="spacer"></span>
      <label class="po-toggle" title="Reddit list"><span class=${"switch" + (pc.on ? " on" : "")}><input type="checkbox" checked=${pc.on} aria-label=${"Reddit for " + p.name}
        onChange=${e => onSave(p.id, { on: e.target.checked }, e.target.checked ? `${p.name}: the Community agent drafts ${pc.target} Reddit items` : `${p.name}: Reddit off`)}/><i></i></span></label></div>
    ${pc.on ? html`<div class="cr-prod-n"><span><b>${st.suggested}</b>/${pc.target} to review</span><span><b>${st.posted}</b> posted</span><span><b>${st.score}</b> upvotes</span></div>`
      : html`<div class="muted cr-prod-off">Off. Turn it on and the Community agent drafts replies and posts for you to approve.</div>`}
    ${edit ? html`<div class="cr-prod-e">
        <label>Subreddits<input class="input" value=${f.subreddits} placeholder="coffee, espresso, Cafe" onInput=${e => setF({ ...f, subreddits: e.target.value })}/></label>
        <label>Keywords<input class="input" value=${f.keywords} placeholder="best grinder, where to buy beans" onInput=${e => setF({ ...f, keywords: e.target.value })}/></label>
        <label>What to look for<textarea class="textarea" rows="2" value=${f.brief} onInput=${e => setF({ ...f, brief: e.target.value })}></textarea></label>
        <label class="row">Drafts to keep in review <input class="input" type="number" min="1" max="20" style="width:70px" value=${f.target} onInput=${e => setF({ ...f, target: e.target.value })}/></label>
        <div class="row"><button class="btn sm" onClick=${() => setEdit(false)}>Cancel</button><button class="btn sm primary" onClick=${() => { onSave(p.id, { ...f, target: +f.target || 5 }, "Saved"); setEdit(false); }}>Save</button></div></div>`
      : html`<button class="linkbtn cr-prod-b" onClick=${() => setEdit(true)}><span>${pc.subreddits.length ? chips(pc.subreddits.map(x => "r/" + x)) : "Pick subreddits and keywords →"}${pc.keywords.length ? html`<span class="muted"> · ${pc.keywords.join(", ")}</span>` : ""}</span></button>`}
  </div>`;
}

export function RedditView() {
  const { data, act, prodById } = useContext(Ctx);
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState(store("gtm.reddit.tab") || "review");
  const [pid, setPid] = useState("");
  const [user, setUser] = useState(null);
  const load = useCallback(() => api("/api/reddit").then(x => { setS(x); setErr(""); }).catch(e => setErr(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  if (!s) return html`<div class="page"><div class=${err ? "banner" : "muted"}>${err || "Loading Reddit…"}</div></div>`;
  const saveProd = (id, b, msg) => act(() => api(`/api/reddit/products/${id}`, { method: "POST", body: b }), msg).then(load).catch(() => {});
  const saveCfg = (b, msg) => act(() => api("/api/reddit/settings", { method: "POST", body: b }), msg).then(load).catch(() => {});
  const pick = t => { setTab(t); store("gtm.reddit.tab", t); };
  const cfg = s.config;
  const prods = data.products.filter(p => p.status === "active");
  const f = (TABS.find(t => t[0] === tab) || TABS[0])[2];
  const shown = s.items.filter(i => (!pid || i.productId === pid) && f(i));
  const anyOn = Object.values(cfg.products).some(x => x.on);
  const run = (data.runs || []).find(r => r.job === "reddit" && r.status === "running");
  const ups = s.items.filter(i => i.status === "posted").reduce((a, i) => a + (i.score || 0), 0);

  return html`<div class="page cr-page rd-page">
    <header class="cr-hero-h rd-hero">
      <div><h1>Reddit</h1><p>The <b>Community</b> agent finds threads where people ask for what you make and drafts helpful replies and posts. <b>Nothing goes out until you press Approve.</b></p>
        <div class="rd-acct">${user === null ? html`<${ConnectionLine} toolkit="reddit" label="Posting as"/>
            <span class="muted"> · max ${cfg.per_day} a day, ${cfg.gap_minutes} min apart, 1 per subreddit a day</span>`
          : html`<input class="input" style="width:180px;height:26px" placeholder="your Reddit username" value=${user} onInput=${e => setUser(e.target.value)}/>
            <button class="btn sm primary" onClick=${() => { saveCfg({ username: user }, "Username saved"); setUser(null); }}>Save</button><button class="btn sm" onClick=${() => setUser(null)}>Cancel</button>`}</div></div>
      <div class="cr-hero-a">${run ? html`<span class="pr-live"><span class="live-dot"></span>${run.step || "Community is drafting"}</span>`
        : html`<button class="btn primary" disabled=${!anyOn} title=${anyOn ? "" : "Turn Reddit on for a product first"} onClick=${() => act(() => api("/api/reddit/run", { method: "POST", body: {} }), "The Community agent is looking for threads").then(load).catch(() => {})}><${Icon} name="search" size=${14}/>${anyOn ? "Find threads now" : "Switch a product on below first"}</button>`}</div>
    </header>

    <div class="cr-stats">
      <button onClick=${() => pick("review")}><b>${s.toReview}</b><span>to review</span></button>
      <button onClick=${() => pick("queued")}><b>${s.queued}</b><span>waiting to post</span></button>
      <button onClick=${() => pick("posted")}><b>${s.postedToday}/${cfg.per_day}</b><span>posted today</span></button>
      <button onClick=${() => pick("posted")}><b>${ups}</b><span>upvotes on what you posted</span></button>
    </div>

    <section class="cr-prods">${prods.map(p => html`<${ProductReddit} key=${p.id} p=${p} pc=${cfg.products[p.id]} st=${s.perProduct[p.id]} onSave=${saveProd}/>`)}</section>

    <div class="cr-bar">
      <div class="cr-tabs" role="tablist">${TABS.map(t => html`<button role="tab" aria-selected=${tab === t[0]} onClick=${() => pick(t[0])}>${t[1]}<span>${s.items.filter(i => (!pid || i.productId === pid) && t[2](i)).length}</span></button>`)}</div>
      <span class="spacer"></span>
      ${tab === "posted" && html`<button class="btn sm" onClick=${() => act(() => api("/api/reddit/refresh", { method: "POST", body: {} }), "Scores updated").then(load).catch(() => {})}>Update scores</button>`}
      <select class="input cr-sel" value=${pid} onChange=${e => setPid(e.target.value)} aria-label="Product"><option value="">All products</option>${prods.map(p => html`<option value=${p.id}>${p.name}</option>`)}</select>
    </div>

    ${shown.length ? html`<div class="rd-list">${shown.map(i => html`<${ItemCard} key=${i.key} it=${i} prod=${prodById[i.productId]} reload=${load}/>`)}</div>`
      : html`<${Empty} title=${!anyOn ? "Turn Reddit on for a product" : tab === "review" ? "Nothing to review" : "Nothing here"}>${!anyOn
          ? "Switch on a product above and pick a few subreddits: the Community agent drafts replies and posts for you to approve."
          : tab === "review" ? "New drafts arrive with the next Reddit run (every 12 h), or press Find threads now." : "Try another tab."}<//>`}
  </div>`;
}
