// Connect a product's social channels: link accounts already connected (Composio Instagram and Facebook Pages,
// Buffer for TikTok, X, LinkedIn, Threads), connect a new one, turn one off, or unlink it.
import { useContext, useEffect, useState, useCallback } from "../vendor/hooks.module.js";
import { html, api } from "../lib.js";
import { Ctx, Icon, ErrorLine } from "../components.js";
import { Shell } from "../dialogs.js";

export const PLAT = {
  instagram: { label: "Instagram", short: "IG", color: "#d6249f" },
  facebook: { label: "Facebook", short: "FB", color: "#1877f2" },
  tiktok: { label: "TikTok", short: "TT", color: "#111111" },
  x: { label: "X", short: "X", color: "#111111" },
  threads: { label: "Threads", short: "TH", color: "#111111" },
  linkedin: { label: "LinkedIn", short: "IN", color: "#0a66c2" },
};

const Badge = ({ platform }) => {
  const p = PLAT[platform] || { short: platform.slice(0, 2).toUpperCase(), color: "#666" };
  return html`<i class="ch-badge" style=${`background:${p.color}`} title=${p.label}>${p.short}</i>`;
};

export function ChannelsDialog({ product, linked, onClose, onChange }) {
  const { act, prodById } = useContext(Ctx);
  const [av, setAv] = useState(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState("");
  const [waiting, setWaiting] = useState(false); // after opening a sign-in link
  const load = useCallback(() => {
    setAv(null); setErr("");
    api("/api/channels/available").then(setAv).catch(e => { setErr(e.message); setAv({ accounts: [], errors: [] }); });
  }, []);
  useEffect(() => { load(); }, [load]);

  const post = async (path, body, msg, key) => {
    setBusy(key || path);
    try { await act(() => api(path, { method: "POST", body }), msg); await onChange(); if (path === "/api/channels") load(); }
    catch (e) { setErr(e.message); } finally { setBusy(""); }
  };
  const link = a => post("/api/channels", { productId: product.id, platform: a.platform, name: a.name, via: a.via,
    account: a.account, externalId: a.externalId, handle: a.handle }, `${a.name} linked to ${product.name}`, a.externalId);
  const unlink = c => { if (confirm(`Unlink ${c.handle || c.name} from ${product.name}? Posts already scheduled there stay scheduled.`))
    post(`/api/channels/${c.id}/remove`, {}, `${c.handle || c.name} unlinked`, "rm" + c.id); };
  const toggle = c => post(`/api/channels/${c.id}`, { enabled: !c.enabled }, c.enabled ? `${c.handle || c.name} turned off` : `${c.handle || c.name} turned on`, "t" + c.id);
  const connect = async platform => {
    setBusy("c" + platform); setErr("");
    try { const r = await api("/api/channels/connect", { method: "POST", body: { platform } }); window.open(r.url, "_blank"); setWaiting(true); }
    catch (e) { setErr(e.message); } finally { setBusy(""); }
  };

  const mine = new Set(linked.map(c => `${c.via}:${c.platform}:${c.externalId}`));
  const accounts = (av ? av.accounts : []).filter(a => !mine.has(`${a.via}:${a.platform}:${a.externalId}`))
    .filter(a => !q || (a.name + " " + a.handle).toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => (a.linkedTo.length - b.linkedTo.length) || a.platform.localeCompare(b.platform) || a.name.localeCompare(b.name));

  return html`<${Shell} title=${`${product.name} · social channels`} onClose=${onClose} foot=${html`<${ErrorLine} error=${err}/><span style="flex:1"></span>
      <button class="btn primary" onClick=${onClose}>Done</button>`}>
    <div class="ch-body">
      <section>
        <h3 class="ch-h">Linked to ${product.name}<span class="muted">${linked.length}</span></h3>
        ${linked.length ? html`<ul class="ch-list">${linked.map(c => html`<li class=${c.enabled ? "" : "off"}>
            <${Badge} platform=${c.platform}/>
            <div class="ch-n"><b>${c.handle || c.name}</b><span class="muted">${(PLAT[c.platform] || {}).label || c.platform} · via ${c.via === "buffer" ? "Buffer" : "Composio"}${c.enabled ? "" : " · off"}</span></div>
            <button class="btn sm" disabled=${busy === "t" + c.id} onClick=${() => toggle(c)}>${c.enabled ? "Turn off" : "Turn on"}</button>
            <button class="btn sm ghost" aria-label=${"Unlink " + (c.handle || c.name)} title="Unlink" disabled=${busy === "rm" + c.id} onClick=${() => unlink(c)}><${Icon} name="x" size=${14}/></button>
          </li>`)}</ul>`
          : html`<div class="ch-empty">Nothing linked yet. Pick an account below: the Designer's posts can then be scheduled on it.</div>`}
      </section>

      <section>
        <h3 class="ch-h">Your connected accounts
          <span style="flex:1"></span>
          ${av && av.accounts.length > 6 ? html`<input class="input ch-q" placeholder="Search…" value=${q} onInput=${e => setQ(e.target.value)} aria-label="Search accounts"/>` : null}
          <button class="btn sm ghost" onClick=${load} disabled=${!av} title="Check again"><${Icon} name="activity" size=${14}/>Refresh</button></h3>
        ${!av ? html`<div class="ch-loading"><span class="ch-spin"></span>Checking your Instagram, Facebook and Buffer accounts… (about 10 s)</div>`
          : accounts.length ? html`<ul class="ch-list ch-avail">${accounts.map(a => html`<li>
              <${Badge} platform=${a.platform}/>
              <div class="ch-n"><b>${a.name}</b><span class="muted">${(PLAT[a.platform] || {}).label} · via ${a.via === "buffer" ? "Buffer" : "Composio"}
                ${a.linkedTo.length ? html` · <span class="ch-used">used by ${a.linkedTo.map(id => (prodById[id] || {}).name || id).join(", ")}</span>` : ""}</span></div>
              <button class="btn sm" disabled=${busy === a.externalId} onClick=${() => link(a)}>${busy === a.externalId ? "Linking…" : "Link"}</button>
            </li>`)}</ul>`
          : html`<div class="ch-empty">${q ? "No match." : "Every connected account is already linked here."}</div>`}
        ${av && av.errors.length ? html`<div class="ch-warn">${av.errors.map(e => html`<div>${e}</div>`)}</div>` : null}
      </section>

      <section class="ch-new">
        <h3 class="ch-h">Not in the list?</h3>
        <div class="ch-grid">
          ${["instagram", "facebook"].map(pl => html`<button class="ch-connect" disabled=${busy === "c" + pl} onClick=${() => connect(pl)}>
            <${Badge} platform=${pl}/><span><b>Connect ${PLAT[pl].label}</b><span class="muted">${pl === "instagram"
              ? "A Business or Creator account (linked to a Facebook Page)" : "Log in once: all the Pages you manage show up"}</span></span></button>`)}
          <a class="ch-connect" href="https://publish.buffer.com/channels/connect" target="_blank" rel="noopener noreferrer">
            <i class="ch-badge" style="background:#231f20">B</i><span><b>TikTok, X, LinkedIn, Threads</b><span class="muted">${av && !av.buffer ? "Buffer isn't connected yet: ask the agents" : "Add the channel in Buffer (free plan)"}</span></span></a>
        </div>
        ${waiting && html`<div class="ch-tip">Finish signing in in your browser, then press <button class="linkbtn" onClick=${() => { setWaiting(false); load(); }}>Refresh</button>. The new account shows up here.</div>`}
      </section>
    </div>
  <//>`;
}
