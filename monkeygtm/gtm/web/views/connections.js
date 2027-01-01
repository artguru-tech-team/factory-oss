// Connections: every outside account MonkeyGTM uses (through Composio, plus the Buffer key), live.
// Connect a new account (opens Composio's sign-in), test one with a harmless read, pick which one a feature uses,
// and refresh. Disconnecting happens in Composio itself.
import { useCallback, useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago } from "../lib.js";
import { Ctx, Icon, ErrorLine } from "../components.js";

const STATE = { connected: ["Connected", "c-ok"], broken: ["Needs reconnecting", "c-bad"], missing: ["Not connected", "c-off"] };

function useConnections() {
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback((force = false) => {
    setBusy(true);
    return api("/api/connections" + (force ? "?refresh=1" : "")).then(x => { setS(x); setErr(""); }).catch(e => setErr(e.message)).finally(() => setBusy(false));
  }, []);
  useEffect(() => { load(); }, [load]);
  return { s, err, busy, load };
}

// A one-line status for other pages (People, Reddit): "LinkedIn: Jane Doe ✓ · Manage".
export function ConnectionLine({ toolkit, label }) {
  const [t, setT] = useState(null);
  useEffect(() => { api("/api/connections").then(x => setT(x.toolkits.find(k => k.id === toolkit) || null)).catch(() => {}); }, [toolkit]);
  if (!t) return null;
  const live = t.accounts.filter(a => a.status === "active");
  const pick = live.find(a => a.id === t.picked) || live[0];
  return html`<span class=${"cn-line " + (STATE[t.state] || [])[1]}><i></i>${label || t.label}: ${pick ? html`<b>${pick.name || pick.alias || pick.id}</b>` : (STATE[t.state] || [""])[0]}
    <a href="#/connections">${t.state === "connected" ? "Manage" : "Connect"} →</a></span>`;
}

function Card({ t, reload }) {
  const { act, flash } = useContext(Ctx);
  const [tests, setTests] = useState({});
  const [waiting, setWaiting] = useState(false);
  const [err, setErr] = useState("");
  const [label, tone] = STATE[t.state] || ["", ""];
  const connect = async () => {
    setErr("");
    try { const r = await api(`/api/connections/${t.id}/connect`, { method: "POST", body: {} }); window.open(r.url, "_blank"); setWaiting(true); }
    catch (e) { setErr(e.message); }
  };
  const test = async a => {
    setTests(x => ({ ...x, [a.id]: { busy: true } }));
    try { const r = await api(`/api/connections/${t.id}/test`, { method: "POST", body: { account: a.id } }); setTests(x => ({ ...x, [a.id]: r })); }
    catch (e) { setTests(x => ({ ...x, [a.id]: { ok: false, text: e.message } })); }
  };
  const use = a => act(() => api(`/api/connections/${t.id}/use`, { method: "POST", body: { account: a.id } }), `${t.label} now uses ${a.name || a.id}`).then(() => reload(false)).catch(() => {});
  const choose = ["reddit", "linkedin"].includes(t.id) && t.accounts.filter(a => a.status === "active").length > 0;
  return html`<article class=${"card cn-card " + tone} style=${`--tc:${t.color}`}>
    <div class="cn-h"><i class="cn-badge" style=${`background:${t.color}`}>${t.short}</i>
      <div class="cn-t"><b>${t.label}</b><span class="muted">${t.uses.join(" · ")}</span></div>
      <span class=${"cn-state " + tone}>${label}</span></div>
    <p class="cn-hint muted">${t.hint}</p>
    ${t.accounts.length ? html`<ul class="cn-accs">${t.accounts.map(a => { const r = tests[a.id]; const picked = choose && (t.picked ? t.picked === a.id : a.default);
      return html`<li class=${a.status === "active" ? "" : "bad"}>
        <div class="cn-acc"><b>${a.name || a.alias || a.id}</b><span class="muted mono">${a.id}${a.status !== "active" ? ` · ${a.status}` : ""}</span></div>
        ${choose && a.status === "active" ? (picked ? html`<span class="cn-used">In use</span>` : html`<button class="btn sm ghost" onClick=${() => use(a)}>Use this one</button>`) : null}
        ${["linkedin", "reddit", "facebook"].includes(t.id) && a.status === "active" ? html`<button class="btn sm" disabled=${r && r.busy} onClick=${() => test(a)}>${r && r.busy ? "Testing…" : "Test"}</button>` : null}
        ${a.status !== "active" ? html`<button class="btn sm primary" onClick=${connect}>Reconnect</button>` : null}
        ${r && !r.busy ? html`<div class=${"cn-test " + (r.ok ? "ok" : r.limited ? "warn" : "bad")}>${r.ok ? "✓ " : "! "}${r.text}</div>` : null}
      </li>`; })}</ul>` : null}
    <div class="cn-f">
      <button class=${"btn sm" + (t.state === "connected" ? "" : " primary")} onClick=${connect}><${Icon} name="plus" size=${13}/>${t.state === "connected" ? "Add another account" : "Connect"}</button>
      ${waiting && html`<span class="cn-wait">Finish in your browser, then <button class="linkbtn" onClick=${() => { setWaiting(false); reload(true); flash("Checking again…"); }}>refresh</button></span>`}
    </div>
    <${ErrorLine} error=${err}/>
  </article>`;
}

export function ConnectionsView() {
  const { s, err, busy, load } = useConnections();
  if (!s) return html`<div class="page"><div class=${err ? "banner" : "muted"}>${err || "Checking your connections…"}</div></div>`;
  const n = s.toolkits.filter(t => t.state === "connected").length;
  const broken = s.toolkits.filter(t => t.state === "broken").length;
  return html`<div class="page cn-page">
    <header class="cn-head">
      <div><h1>Connections</h1><p>${n} of ${s.toolkits.length} connected${broken ? html` · <b class="c-bad-t">${broken} need reconnecting</b>` : ""} · checked ${ago(s.checkedAt)}. Everything goes through <b>your</b> Composio account.</p></div>
      <div class="cn-head-a"><a class="btn" href="https://dashboard.composio.dev" target="_blank" rel="noopener noreferrer">Open Composio ↗</a>
        <button class="btn primary" disabled=${busy} onClick=${() => load(true)}><${Icon} name="activity" size=${14}/>${busy ? "Checking…" : "Refresh all"}</button></div>
    </header>
    ${!s.composio.ok && html`<div class="banner">Composio isn't reachable: ${s.composio.error || "no consumer key"}. Run <code>bin/gtm composio key</code> to set it.</div>`}
    <div class="cn-grid">${s.toolkits.map(t => html`<${Card} key=${t.id} t=${t} reload=${load}/>`)}
      <article class=${"card cn-card " + (s.buffer.ok && !s.buffer.error ? "c-ok" : "c-off")} style="--tc:#231f20">
        <div class="cn-h"><i class="cn-badge" style="background:#231f20">B</i><div class="cn-t"><b>Buffer</b><span class="muted">Posts on TikTok, X, LinkedIn, Threads</span></div>
          <span class=${"cn-state " + (s.buffer.ok && !s.buffer.error ? "c-ok" : "c-off")}>${s.buffer.ok ? (s.buffer.error ? "Key rejected" : "Connected") : "Not connected"}</span></div>
        <p class="cn-hint muted">An API key (free plan, ~100 calls a day). Channels are added in Buffer.</p>
        ${s.buffer.channels && html`<ul class="cn-accs">${s.buffer.channels.map(c => html`<li class=${c.off ? "bad" : ""}><div class="cn-acc"><b>${c.name}</b><span class="muted">${c.service}${c.off ? " · disconnected in Buffer" : ""}</span></div></li>`)}</ul>`}
        ${s.buffer.error && html`<div class="cn-test bad">! ${s.buffer.error}</div>`}
        <div class="cn-f"><a class="btn sm" href="https://publish.buffer.com/channels/connect" target="_blank" rel="noopener noreferrer"><${Icon} name="plus" size=${13}/>Add a channel in Buffer</a></div>
      </article>
    </div>
    <p class="muted cn-foot">To remove an account, disconnect it in Composio (Open Composio → Connected accounts), then press Refresh all.</p>
  </div>`;
}
