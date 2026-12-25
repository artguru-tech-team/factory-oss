// Design system: the product's brand kit (products/<p>/brand/), extracted from its repo by the Designer.
// Read-only here: colors, type, logos, radius and shadow, rules, the preview sheet. Agents must use only these.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago, Md } from "../lib.js";
import { Ctx, Icon, ErrorLine } from "../components.js";

const media = (pid, f) => `/media/brand/${pid}/${f.split("/").map(encodeURIComponent).join("/")}`;
const val = v => (v && typeof v === "object" ? v.value || v.hex || "" : String(v || ""));
const src = v => (v && typeof v === "object" ? v.source || "" : (String(v || "").match(/\(([^)]*\.[a-z]+[^)]*)\)/) || [])[1] || "");
const px = v => { const m = val(v).match(/(\d+(?:\.\d+)?)\s*px/); return m ? Math.min(+m[1], 40) : 8; };
const dark = hex => { const h = (hex || "").replace("#", ""); if (h.length < 6) return false;
  const [r, g, b] = [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)); return (r * 299 + g * 587 + b * 114) / 1000 < 140; };
const label = s => s.replace(/[-_]/g, " ").replace(/^\w/, c => c.toUpperCase());

function Swatches({ colors, onCopy }) {
  return html`<div class="bk-sw">${Object.entries(colors).map(([name, c]) => {
    const hex = (c.hex || c.value || "").toUpperCase();
    return html`<button class="bk-swatch" onClick=${() => onCopy(hex)} title=${`${c.role || ""}${c.source ? "\n" + c.source : ""}\nClick to copy`}>
      <span class="bk-chip" style=${`background:${hex}`}><span class=${dark(hex) ? "lt" : "dk"}>${hex}</span></span>
      <b>${label(name)}</b><span class="muted">${c.role || ""}</span></button>`; })}</div>`;
}

function Fonts({ fonts, pid, name }) {
  const roles = Object.entries(fonts || {}).filter(([, f]) => f && f.family);
  const faces = roles.flatMap(([, f]) => (f.files || []).map(file =>
    `@font-face{font-family:"${f.family}";src:url("${media(pid, file)}");font-weight:${(f.weights || [400]).slice(-1)[0]};font-display:swap}`)).join("");
  const links = [...new Set(roles.map(([, f]) => f.googleFontsUrl).filter(u => u && /^https:\/\/fonts\.googleapis\.com\//.test(u)))];
  return html`${faces && html`<style>${faces}</style>`}${links.map(u => html`<link rel="stylesheet" href=${u}/>`)}
    <div class="bk-fonts">${roles.map(([role, f]) => html`<div class="bk-font">
      <div class="bk-fs" style=${`font-family:"${f.family}",system-ui;font-weight:${(f.weights || [600]).slice(-1)[0]};letter-spacing:${/heading|display|logo/.test(role) ? "-.02em" : "0"}`}>
        ${role === "mono" ? "0123 {code}" : role === "body" ? "The quick brown fox jumps over the lazy dog." : name}</div>
      <div class="bk-fm"><b>${f.family}</b><span class="muted">${label(role)} · ${(f.weights || []).join(", ") || "—"}${f.letterSpacing ? " · " + f.letterSpacing : ""}</span></div>
    </div>`)}</div>`;
}

// The tile behind a logo: the background it was made for (a hex, or a palette color named in its note).
function logoBg(bgText, colors) {
  const t = (bgText || "").toLowerCase();
  if (!t || /\bany\b/.test(t.split(/[(,;]/)[0])) return null;
  const first = t.split(/[,;/]| or /)[0];
  const hex = first.match(/#[0-9a-f]{6}\b/);
  if (hex) return hex[0];
  const names = Object.keys(colors || {}).sort((a, b) => b.length - a.length);
  const words = " " + first.replace(/[^a-z0-9]+/g, " ") + " ";
  const hit = names.find(n => words.includes(" " + n.replace(/[^a-z0-9]+/g, " ") + " "));
  if (hit) return colors[hit].hex || colors[hit].value;
  if (/dark|black|ink|charcoal|night/.test(first)) return "#121214";
  return null; // light or transparent: checkerboard
}

function Logos({ logos, pid, colors }) {
  return html`<div class="bk-logos">${(logos || []).map(l => {
    const bg = logoBg(l.background, colors);
    return html`<a class="bk-logo" href=${media(pid, l.file)} target="_blank" rel="noopener" title=${l.source || l.file}>
      <span class="bk-lp" style=${bg ? `background:${bg}` : ""}><img src=${media(pid, l.file)} alt=${l.variant || l.file} loading="lazy"/></span>
      <b>${l.file.split("/").pop()}</b><span class="muted">${l.variant || ""}${l.background ? " · on " + l.background : ""}</span></a>`; })}</div>`;
}

export function BrandKit({ product }) {
  const { act, flash, openTask } = useContext(Ctx);
  const [b, setB] = useState(null);
  const [err, setErr] = useState("");
  const [notes, setNotes] = useState(false);
  const load = () => api(`/api/products/${product.id}/brand`).then(setB).catch(e => setErr(e.message));
  useEffect(() => { setB(null); load(); }, [product.id]);
  useEffect(() => { if (b && /[?&]s=brand/.test(location.hash)) { const el = document.getElementById("brand"); el && el.scrollIntoView({ block: "start" }); } }, [!!b]);
  const copy = hex => { try { navigator.clipboard.writeText(hex); flash(`${hex} copied`); } catch { flash(hex); } };
  const refresh = async () => {
    try { const t = await act(() => api(`/api/products/${product.id}/brand-refresh`, { method: "POST", body: {} }), "The Designer will rebuild it from the repo"); load(); openTask(t.id); }
    catch (e) { setErr(e.message); }
  };
  const head = html`<div class="ssection-head"><h3 id="brand">Design system</h3>
    <p>The brand kit agents must use for posts and pages: taken from the product's own code, every value with its source. Never guessed.</p></div>`;
  if (!b) return html`<section class="ssection">${head}<div class="ssection-body">${err ? html`<${ErrorLine} error=${err}/>` : html`<div class="muted">Loading…</div>`}</div></section>`;
  if (!b.exists) return html`<section class="ssection">${head}<div class="ssection-body"><div class="bk-empty">
      <${Icon} name="image" size=${22}/><div><b>No design system yet</b><br/><span class="muted">The Designer extracts colors, fonts and logos from ${product.repo ? "the repo" : "the website"} into <code>${b.folder}/</code>.</span></div>
      ${b.task ? html`<button class="btn" onClick=${() => openTask(b.task.id)}>${b.task.key} · ${b.task.status === "in_progress" ? "in progress" : "queued"}</button>`
        : html`<button class="btn primary" onClick=${refresh}>Build it</button>`}</div></div></section>`;

  const t = b.tokens || {};
  const radius = Object.entries(t.radius || {});
  const shadow = Object.entries(t.shadow || {});
  const s = t.source || {};
  return html`<section class="ssection bk">${head}<div class="ssection-body">
    <div class="bk-bar">
      <span class="muted"><${Icon} name="link" size=${13}/> ${s.repo || "source unknown"}${s.commit ? html` @ <code>${String(s.commit).slice(0, 7)}</code>` : ""} · updated ${ago(b.updatedAt)}</span>
      <span style="flex:1"></span>
      ${b.sheet && html`<a class="btn sm" href=${media(product.id, "sheet.png")} target="_blank" rel="noopener"><${Icon} name="image" size=${13}/>Full sheet</a>`}
      <button class="btn sm" onClick=${refresh}><${Icon} name="activity" size=${13}/>Ask to refresh</button>
    </div>
    ${b.sheet && html`<a class="bk-sheet" href=${media(product.id, "sheet.png")} target="_blank" rel="noopener"><img src=${media(product.id, "sheet.png")} alt=${product.name + " brand sheet"} loading="lazy"/></a>`}

    <h4 class="bk-h">Colors <span class="muted">click to copy</span></h4>
    <${Swatches} colors=${t.colors || {}} onCopy=${copy}/>
    ${t.dark && Object.keys(t.dark).length ? html`<h4 class="bk-h">Dark theme</h4><div class="bk-darkwrap"><${Swatches} colors=${t.dark} onCopy=${copy}/></div>` : null}

    <h4 class="bk-h">Typography</h4>
    <${Fonts} fonts=${t.fonts} pid=${product.id} name=${product.name}/>

    ${(t.logos || []).length ? html`<h4 class="bk-h">Logos <span class="muted">${t.logos.length}</span></h4><${Logos} logos=${t.logos} pid=${product.id} colors=${{ ...(t.colors || {}), ...(t.dark || {}) }}/>` : null}

    ${radius.length || shadow.length ? html`<h4 class="bk-h">Shape</h4><div class="bk-shapes">
      ${radius.map(([k, v]) => html`<div class="bk-shape" title=${src(v)}><i style=${`border-radius:${px(v)}px`}></i><b>${label(k)}</b><span class="muted">${val(v).split(" (")[0]}</span></div>`)}
      ${shadow.map(([k, v]) => html`<div class="bk-shape" title=${src(v)}><i class="sh" style=${/hard/i.test(k) ? "box-shadow:0 4px 0 var(--text);border:2px solid var(--text)" : "box-shadow:0 6px 18px rgba(0,0,0,.25)"}></i><b>${label(k)} shadow</b><span class="muted">${val(v).split(" (")[0]}</span></div>`)}
    </div>` : null}

    ${Array.isArray(t.rules) && t.rules.length ? html`<h4 class="bk-h">Rules</h4><ul class="bk-list">${t.rules.map(r => html`<li>${r}</li>`)}</ul>` : null}
    ${Array.isArray(t.unknown) && t.unknown.length ? html`<h4 class="bk-h">Not found in the code</h4><div class="bk-unk">${t.unknown.map(u => html`<span>${u}</span>`)}</div>` : null}

    ${b.notes && html`<button class="linkbtn bk-more" onClick=${() => setNotes(!notes)}>${notes ? "Hide" : "Show"} the full brand notes (brand.md)</button>
      ${notes && html`<div class="bk-notes"><${Md} text=${b.notes}/></div>`}`}
    <${ErrorLine} error=${err}/>
  </div></section>`;
}
