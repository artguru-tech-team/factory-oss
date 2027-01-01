// Shared UI pieces: icons, status/priority glyphs, avatars, dropdown menus.
import { createContext } from "./vendor/preact.module.js";
import { useContext, useEffect, useRef, useState } from "./vendor/hooks.module.js";
import { html, STATUSES, PRIORITIES, statusLabel, cap } from "./lib.js";
import { LUCIDE } from "./icons.js";

export const Ctx = createContext(null);

const P = { fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" };
const paths = {
  inbox: html`<path d="M3 12.5h4l1.5 2.5h3l1.5-2.5h4"/><path d="M4.5 5.5h11l2 7v3.5a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 16v-3.5z"/>`,
  board: html`<rect x="3" y="3.5" width="4" height="13" rx="1.2"/><rect x="8.5" y="3.5" width="4" height="9" rx="1.2"/><rect x="14" y="3.5" width="3" height="6" rx="1.2"/>`,
  list: html`<path d="M7 5.5h10M7 10h10M7 14.5h10"/><circle cx="3.8" cy="5.5" r=".6"/><circle cx="3.8" cy="10" r=".6"/><circle cx="3.8" cy="14.5" r=".6"/>`,
  project: html`<path d="M10 2.8 17 6.6v6.8L10 17.2 3 13.4V6.6z"/><path d="M3 6.6 10 10.4l7-3.8M10 10.4v6.8"/>`,
  brief: html`<path d="M5 2.8h7l3.5 3.5V17a.7.7 0 0 1-.7.7H5a.7.7 0 0 1-.7-.7V3.5a.7.7 0 0 1 .7-.7z"/><path d="M12 2.8v3.5h3.5M7 10h6M7 13h6"/>`,
  decision: html`<path d="m4 10.5 3.5 3.5L16 5.5"/>`,
  activity: html`<path d="M2.5 10h3l2.5-6 4 12 2.5-6h3"/>`,
  agent: html`<rect x="4" y="6" width="12" height="9.5" rx="2.5"/><path d="M10 6V3.5"/><circle cx="10" cy="3" r=".8"/><circle cx="7.6" cy="10.5" r=".9"/><circle cx="12.4" cy="10.5" r=".9"/>`,
  plus: html`<path d="M10 4v12M4 10h12"/>`,
  x: html`<path d="m5 5 10 10M15 5 5 15"/>`,
  chevron: html`<path d="m7 8 3 3 3-3"/>`,
  "chevron-down": html`<path d="m7 8 3 3 3-3"/>`,
  "chevron-up": html`<path d="m7 12 3-3 3 3"/>`,
  reddit: html`<circle cx="10" cy="11.5" r="5.2"/><circle cx="14.6" cy="4.8" r="1.3"/><path d="m10 6.3.9-3 3.4.9"/><circle cx="8" cy="11" r=".8" fill="currentColor"/><circle cx="12" cy="11" r=".8" fill="currentColor"/><path d="M8 13.6c1.2.8 2.8.8 4 0"/>`,
  people: html`<circle cx="7.5" cy="7" r="2.6"/><path d="M2.8 16c.4-2.8 2.3-4.4 4.7-4.4s4.3 1.6 4.7 4.4"/><circle cx="14" cy="7.8" r="2.1"/><path d="M13.4 11.7c2 .1 3.4 1.5 3.8 4.3"/>`,
  dots: html`<circle cx="5" cy="10" r="1.2" fill="currentColor"/><circle cx="10" cy="10" r="1.2" fill="currentColor"/><circle cx="15" cy="10" r="1.2" fill="currentColor"/>`,
  pause: html`<path d="M8 5v10M12 5v10"/>`,
  play: html`<path d="M7 5l8 5-8 5z"/>`,
  box: html`<path d="M3.5 6.5 10 3l6.5 3.5v7L10 17l-6.5-3.5z"/><path d="M3.5 6.5 10 10l6.5-3.5M10 10v7"/>`,
  right: html`<path d="m8 5 5 5-5 5"/>`,
  comment: html`<path d="M4 4.5h12a1 1 0 0 1 1 1v7.5a1 1 0 0 1-1 1H9l-3.5 3v-3H4a1 1 0 0 1-1-1V5.5a1 1 0 0 1 1-1z"/>`,
  calendar: html`<rect x="3" y="4.5" width="14" height="12" rx="1.5"/><path d="M3 8.5h14M7 2.8v3M13 2.8v3"/>`,
  link: html`<path d="M8.5 11.5a3 3 0 0 0 4.2 0l2.6-2.6a3 3 0 0 0-4.2-4.2l-.8.8"/><path d="M11.5 8.5a3 3 0 0 0-4.2 0l-2.6 2.6a3 3 0 0 0 4.2 4.2l.8-.8"/>`,
  search: html`<circle cx="9" cy="9" r="5"/><path d="m16.5 16.5-3.8-3.8"/>`,
  check: html`<path d="m4.5 10.5 3.5 3.5 7.5-8"/>`,
  edit: html`<path d="M12.5 4.5l3 3L7 16H4v-3z"/>`,
  grid: html`<rect x="3" y="3" width="6" height="6" rx="1.4"/><rect x="11" y="3" width="6" height="6" rx="1.4"/><rect x="3" y="11" width="6" height="6" rx="1.4"/><rect x="11" y="11" width="6" height="6" rx="1.4"/>`,
  chart: html`<path d="M3.5 16.5h13"/><path d="M5.5 13.5v-3M9 13.5V6.5M12.5 13.5v-5M16 13.5V4"/>`,
  chat: html`<path d="M3.5 5a1.5 1.5 0 0 1 1.5-1.5h10A1.5 1.5 0 0 1 16.5 5v7a1.5 1.5 0 0 1-1.5 1.5H8.5L5 16.5v-3H5A1.5 1.5 0 0 1 3.5 12z"/><path d="M7 7.5h6M7 10h4"/>`,
  memory: html`<path d="M7.5 3.5a2.5 2.5 0 0 0-2.5 2.5v.3A2.5 2.5 0 0 0 3.5 10.5a2.5 2.5 0 0 0 1.5 2.3V13a2.5 2.5 0 0 0 2.5 2.5h.5a2 2 0 0 0 2-2V5.5a2 2 0 0 0-2-2z"/><path d="M12.5 3.5A2.5 2.5 0 0 1 15 6v.3a2.5 2.5 0 0 1 1.5 4.2 2.5 2.5 0 0 1-1.5 2.3V13a2.5 2.5 0 0 1-2.5 2.5H12a2 2 0 0 1-2-2"/>`,
  bolt: html`<path d="M11 2.5 4.5 11H10l-1 6.5L15.5 9H10z"/>`,
  trash: html`<path d="M4 6h12M8 6V4.5h4V6M6 6l.7 10h6.6L14 6"/>`,
  image: html`<rect x="3" y="3.5" width="14" height="13" rx="2"/><circle cx="7.5" cy="8" r="1.5"/><path d="m3.5 14.5 4-4 3 3 2-2 4 4"/>`,
  gear: html`<circle cx="10" cy="10" r="2.6"/><path d="M10 2.8v2M10 15.2v2M2.8 10h2M15.2 10h2M4.9 4.9l1.4 1.4M13.7 13.7l1.4 1.4M4.9 15.1l1.4-1.4M13.7 6.3l1.4-1.4"/>`,
};
// Lucide (24-px grid, like T3). Old hand-drawn paths stay as a fallback for names Lucide lacks.
const LP = { fill: "none", stroke: "currentColor", "stroke-width": 1.75, "stroke-linecap": "round", "stroke-linejoin": "round" };
export const Icon = ({ name, size = 16, class: cls = "" }) => LUCIDE[name]
  ? html`<svg class=${"icon " + cls} width=${size} height=${size} viewBox="0 0 24 24" aria-hidden="true" ...${LP} dangerouslySetInnerHTML=${{ __html: LUCIDE[name] }}></svg>`
  : html`<svg class=${"icon " + cls} width=${size} height=${size} viewBox="0 0 20 20" aria-hidden="true" ...${P}>${paths[name]}</svg>`;

export function StatusIcon({ status, size = 14 }) {
  const c = `var(--st-${status})`;
  const ring = (extra = "") => html`<circle cx="7" cy="7" r="5.5" fill="none" stroke=${c} stroke-width="1.5" stroke-dasharray=${extra}/>`;
  let inner = null;
  if (status === "backlog") return html`<svg class="st" width=${size} height=${size} viewBox="0 0 14 14" aria-label=${statusLabel(status)}>${ring("2 1.6")}</svg>`;
  if (status === "in_progress") inner = html`<path d="M7 3.5a3.5 3.5 0 0 1 0 7z" fill=${c}/>`;
  if (status === "review") inner = html`<path d="M7 3.5a3.5 3.5 0 1 1-3.5 3.5H7z" fill=${c}/>`;
  if (status === "owner") inner = html`<circle cx="7" cy="7" r="3" fill=${c}/>`;
  if (status === "done") return html`<svg class="st" width=${size} height=${size} viewBox="0 0 14 14" aria-label="Done"><circle cx="7" cy="7" r="6" fill=${c}/><path d="m4.4 7.2 1.8 1.8 3.5-3.7" fill="none" stroke="var(--surface)" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  if (status === "canceled") return html`<svg class="st" width=${size} height=${size} viewBox="0 0 14 14" aria-label="Canceled"><circle cx="7" cy="7" r="6" fill=${c}/><path d="m5 5 4 4M9 5 5 9" stroke="var(--surface)" stroke-width="1.5" stroke-linecap="round"/></svg>`;
  if (status === "waiting") inner = html`<path d="M7 4.2V7l1.8 1.1" fill="none" stroke=${c} stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>`;
  return html`<svg class="st" width=${size} height=${size} viewBox="0 0 14 14" aria-label=${statusLabel(status)}>${ring()}${inner}</svg>`;
}

export function PriorityIcon({ p, size = 14 }) {
  if (p === 1) return html`<svg class="prio" width=${size} height=${size} viewBox="0 0 14 14" aria-label="Urgent"><rect x="1" y="1" width="12" height="12" rx="3" fill="var(--urgent)"/><path d="M7 3.8v4" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/><circle cx="7" cy="10.1" r=".95" fill="#fff"/></svg>`;
  if (!p) return html`<svg class="prio" width=${size} height=${size} viewBox="0 0 14 14" aria-label="No priority"><path d="M2.5 7h2M6 7h2M9.5 7h2" stroke="var(--text-3)" stroke-width="1.4" stroke-linecap="round"/></svg>`;
  const lit = { 2: 3, 3: 2, 4: 1 }[p];
  return html`<svg class="prio" width=${size} height=${size} viewBox="0 0 14 14" aria-label=${PRIORITIES[p].label}>
    ${[0, 1, 2].map(i => html`<rect x=${1.5 + i * 4} y=${9 - i * 3} width="3" height=${3 + i * 3} rx="1" fill=${i < lit ? "var(--text-2)" : "var(--line-strong)"}/>`)}
  </svg>`;
}

// who: "owner" | "agent" (any agent) | an agent id (scout, builder…). name: the agent id when who is "agent".
export function Avatar({ who = "agent", name = "", size = 20, pulse = false }) {
  const ctx = useContext(Ctx);
  if (who === "owner") return html`<span class="avatar owner" style=${`width:${size}px;height:${size}px`} title="You">ME</span>`;
  const id = who === "agent" ? name : who;
  const a = id && ctx && (ctx.data.team || []).find(x => x.id === id);
  if (a) return html`<span class=${"avatar named" + (pulse ? " pulse" : "")} title=${`${a.name}: ${a.role}`}
    style=${`width:${size}px;height:${size}px;--av:url(/static/img/agents/${a.id}.png);font-size:${Math.max(9, Math.round(size * 0.48))}px`}>${a.name[0]}</span>`;
  return html`<span class="avatar agent" style=${`width:${size}px;height:${size}px`} title=${name ? `Agent: ${name}` : "Any agent"}><${Icon} name="agent" size=${size - 6}/></span>`;
}
export const agentName = (team, id) => ((team || []).find(a => a.id === id) || {}).name || (id ? cap(id) : "Agent");

export const Dot = ({ color, dim }) => html`<span class="dot" style=${`background:${color}`} data-dim=${dim ? "1" : null}></span>`;

export function Chip({ children, tone = "", title }) {
  return html`<span class=${"chip " + tone} title=${title}>${children}</span>`;
}

export function Empty({ title, children }) {
  return html`<div class="empty"><div class="empty-title">${title}</div>${children ? html`<div class="empty-text">${children}</div>` : null}</div>`;
}

// A small dropdown menu: trigger + popover with selectable items.
export function Menu({ trigger, items, onSelect, value, label, align = "left", class: cls = "" }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return;
    const close = e => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    const key = e => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", key, true);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", key, true); };
  }, [open]);
  const shown = items.filter(i => !q || String(i.label).toLowerCase().includes(q.toLowerCase()));
  return html`<div class=${"menu " + cls} ref=${ref}>
    <button type="button" class="menu-trigger" aria-haspopup="listbox" aria-expanded=${open} aria-label=${label}
      onClick=${e => { e.stopPropagation(); setOpen(!open); setQ(""); }}>${trigger}</button>
    ${open && html`<div class=${"menu-pop " + align} role="listbox" onClick=${e => e.stopPropagation()}>
      ${items.length > 7 && html`<input class="menu-search" placeholder="Filter…" value=${q} autoFocus onInput=${e => setQ(e.target.value)}/>`}
      ${shown.map(it => html`<button type="button" role="option" aria-selected=${it.value === value}
          class=${"menu-item" + (it.value === value ? " on" : "")}
          onClick=${() => { setOpen(false); onSelect(it.value); }}>
          ${it.icon || null}<span>${it.label}</span>${it.value === value ? html`<${Icon} name="check" size=${14} class="menu-check"/>` : null}
        </button>`)}
      ${!shown.length && html`<div class="menu-empty">No match</div>`}
    </div>`}
  </div>`;
}

export const statusItems = (withCanceled = true) => STATUSES.filter(s => withCanceled || s.id !== "canceled")
  .map(s => ({ value: s.id, label: s.label, icon: html`<${StatusIcon} status=${s.id}/>` }));
export const priorityItems = () => PRIORITIES.map(p => ({ value: p.id, label: p.label, icon: html`<${PriorityIcon} p=${p.id}/>` }));
// Menu values: "owner", "agent" (any agent) or "agent:<id>". assigneePatch() turns one into task fields.
export const assigneeItems = (team = []) => [
  { value: "owner", label: "You", icon: html`<${Avatar} who="owner" size=${18}/>` },
  { value: "agent", label: "Any agent", icon: html`<${Avatar} who="agent" size=${18}/>` },
  ...team.map(a => ({ value: "agent:" + a.id, label: `${a.name} · ${a.role}`, icon: html`<${Avatar} who=${a.id} size=${18}/>` })),
];
export const assigneeValue = t => (t.assignee === "owner" ? "owner" : t.agent ? "agent:" + t.agent : "agent");
export const assigneePatch = v => (v === "owner" ? { assignee: "owner" } : v === "agent" ? { assignee: "agent", agent: "" } : { assignee: "agent", agent: v.slice(6) });
export const assigneeLabel = (team, t) => (t.assignee === "owner" ? "You" : t.agent ? agentName(team, t.agent) : "Any agent");

export function ErrorLine({ error }) {
  return error ? html`<div class="err" role="alert">${error}</div>` : null;
}
