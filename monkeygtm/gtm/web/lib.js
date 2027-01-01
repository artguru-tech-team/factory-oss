// Shared helpers: API, markdown, time, constants.
import { h } from "./vendor/preact.module.js";
import htm from "./vendor/htm.module.js";

export const html = htm.bind(h);

export async function api(path, { method = "GET", body } = {}) {
  const opts = { method, cache: "no-store", headers: {} };
  if (method !== "GET") {
    opts.headers = { "Content-Type": "application/json", "X-GTM": "1" };
    opts.body = JSON.stringify(body || {});
  }
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  return data;
}

// ---------------------------------------------------------------- markdown (escape first, http(s) links only)
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
}

export const mdInline = s => inline(s);
const li = t => { const m = t.match(/^\[( |x|X)\]\s+(.*)/); return m ? `<li class="md-check"><input type="checkbox" disabled${m[1] !== " " ? " checked" : ""}> ${inline(m[2])}</li>` : `<li>${inline(t)}</li>`; };

export function md(src) {
  const L = String(src || "").replace(/\r/g, "").split("\n");
  const out = [];
  let i = 0;
  const isBlock = l => /^(#{1,6}\s|```|\s*[-*]\s|\s*\d+[.)]\s|>|\s*\|)/.test(l);
  while (i < L.length) {
    const l = L[i];
    if (/^```/.test(l)) {
      const b = []; i++;
      while (i < L.length && !/^```/.test(L[i])) b.push(L[i++]);
      i++; out.push(`<pre><code>${esc(b.join("\n"))}</code></pre>`); continue;
    }
    if (/^\s*\|/.test(l) && /^\s*\|?\s*:?-{2,}/.test(L[i + 1] || "")) {
      const cells = r => r.trim().replace(/^\||\|$/g, "").split("|").map(c => inline(c.trim()));
      const head = cells(l); i += 2;
      const rows = [];
      while (i < L.length && /^\s*\|/.test(L[i])) rows.push(cells(L[i++]));
      out.push(`<div class="md-table"><table><thead><tr>${head.map(c => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
      continue;
    }
    let m;
    if ((m = l.match(/^(#{1,6})\s+(.*)/))) { out.push(`<h${Math.min(m[1].length + 2, 6)}>${inline(m[2])}</h${Math.min(m[1].length + 2, 6)}>`); i++; continue; }
    if (/^\s*[-*]\s+/.test(l)) {
      const it = []; while (i < L.length && /^\s*[-*]\s+/.test(L[i])) it.push(L[i++].replace(/^\s*[-*]\s+/, ""));
      out.push(`<ul>${it.map(li).join("")}</ul>`); continue;
    }
    if (/^\s*\d+[.)]\s+/.test(l)) {
      const it = []; while (i < L.length && /^\s*\d+[.)]\s+/.test(L[i])) it.push(L[i++].replace(/^\s*\d+[.)]\s+/, ""));
      out.push(`<ol>${it.map(t => `<li>${inline(t)}</li>`).join("")}</ol>`); continue;
    }
    if (/^>\s?/.test(l)) {
      const q = []; while (i < L.length && /^>\s?/.test(L[i])) q.push(L[i++].replace(/^>\s?/, ""));
      out.push(`<blockquote>${inline(q.join(" "))}</blockquote>`); continue;
    }
    if (!l.trim()) { i++; continue; }
    const p = [L[i++]];
    while (i < L.length && L[i].trim() && !isBlock(L[i])) p.push(L[i++]);
    out.push(`<p>${p.map(inline).join("<br>")}</p>`);
  }
  return out.join("");
}

export const Md = ({ text, class: cls = "" }) =>
  html`<div class=${"md " + cls} dangerouslySetInnerHTML=${{ __html: md(text) }}></div>`;

// ---------------------------------------------------------------- time
export function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)}d ago`;
  return fmtDate(iso);
}
export function fmtDate(v) {
  if (!v) return "";
  const d = /^\d{4}-\d{2}-\d{2}$/.test(v) ? new Date(v + "T00:00:00") : new Date(v);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }) });
}
export const fmtTime = iso => new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
export function dayLabel(iso) {
  const d = new Date(iso), t = new Date();
  const key = x => x.toDateString();
  if (key(d) === key(t)) return "Today";
  const y = new Date(t); y.setDate(t.getDate() - 1);
  if (key(d) === key(y)) return "Yesterday";
  return d.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
}
export function duration(a, b) {
  if (!a || !b) return "";
  const s = Math.max(0, (new Date(b) - new Date(a)) / 1000);
  return s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.round(s / 60)}m` : `${(s / 3600).toFixed(1)}h`;
}
const localToday = () => { const t = new Date(); return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`; };
export const overdue = d => d && d < localToday();

// ---------------------------------------------------------------- constants
export const STATUSES = [
  { id: "backlog", label: "Ideas" },
  { id: "todo", label: "To do" },
  { id: "in_progress", label: "In progress" },
  { id: "review", label: "Review" },
  { id: "owner", label: "Your move" },
  { id: "done", label: "Done" },
  { id: "canceled", label: "Canceled" },
];
export const statusLabel = id => (STATUSES.find(s => s.id === id) || { label: id }).label;
export const PRIORITIES = [
  { id: 0, label: "No priority" }, { id: 1, label: "Urgent" }, { id: 2, label: "High" },
  { id: 3, label: "Medium" }, { id: 4, label: "Low" },
];
export const PROJECT_STATUSES = ["idea", "planned", "active", "paused", "done", "killed"];
export const PROJECT_KINDS = ["experiment", "campaign", "ongoing"];
export const HEALTH = [
  { id: "on_track", label: "On track" }, { id: "at_risk", label: "At risk" }, { id: "off_track", label: "Off track" },
];
export const cap = s => (s ? s[0].toUpperCase() + s.slice(1).replace(/_/g, " ") : "");

export function store(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch (_) { return null; }
  return value;
}

// Light / dark mode. The owner's pick is kept as "gtm.mode"; with none it follows Windows
// (index.html applies it before the first paint).
export const systemMode = () => (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
export const pickedMode = () => { const m = store("gtm.mode"); return m === "light" || m === "dark" ? m : null; };
export function applyMode(pick) { // "light" | "dark" | null (follow Windows); returns the mode now shown
  try { if (pick) localStorage.setItem("gtm.mode", pick); else localStorage.removeItem("gtm.mode"); } catch (_) {}
  const m = pick || systemMode();
  document.documentElement.dataset.mode = m;
  return m;
}
