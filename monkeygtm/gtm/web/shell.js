// Shell v2 (brand v2, 2026-11-26): sidebar with product switcher, global bar with section tabs,
// ⌘K jump, ⌘J chat drawer. Sections: Home · Work · Posts · Outreach · Numbers · Team, then History · Memory · Settings.
import { useContext, useEffect, useMemo, useRef, useState } from "./vendor/hooks.module.js";
import { html, api, ago, pickedMode } from "./lib.js";
import { Ctx, Icon, Dot, Avatar } from "./components.js";
import { ownerItems, useOverview, goalPace, todayCount, budgetWait } from "./views/home.js";
import { chatUnread, ChatView } from "./views/chat.js";
import { outreachCount } from "./views/outreach.js";
import { ProductLogo } from "./views/products.js";

export const NAV = [
  { id: "home", label: "Home", icon: "home" },
  { id: "work", label: "Work", icon: "board" },
  { id: "posts", label: "Posts", icon: "image" },
  { id: "outreach", label: "Outreach", icon: "people" },
  { id: "numbers", label: "Numbers", icon: "chart" },
  { id: "team", label: "Team", icon: "agent" },
];
export const FOOT = [
  { id: "history", label: "History", icon: "history" },
  { id: "memory", label: "Memory", icon: "memory" },
  { id: "settings", label: "Settings", icon: "gear" },
];
// Sections with tabs. Each tab names the view the app renders for it.
export const HUBS = {
  work: { label: "Work", tabs: [["board", "Board"], ["list", "List"], ["projects", "Projects"]] },
  team: { label: "Team", tabs: [["live", "Live & runs"], ["agents", "Agents"]] },
  history: { label: "History", tabs: [["briefs", "Briefs"], ["decisions", "Decisions"], ["activity", "Activity"]] },
  settings: { label: "Settings", tabs: [["products", "Products"], ["connections", "Connections"], ["toolbox", "Toolbox"]] },
  outreach: { label: "Outreach", tabs: [["crm", "People"], ["reddit", "Reddit"]] },
};
// Which sidebar item a view belongs to.
export const SECTION_OF = {
  home: "home", product: "home", chat: "home",
  work: "work", projects: "work",
  posts: "posts", outreach: "outreach", numbers: "numbers",
  team: "team", history: "history", memory: "memory", settings: "settings", products: "settings",
};

// Agent → pose (brand/logo/states). Running agents show their job pose, idle ones sleep.
const POSE = { builder: "coding", designer: "designing", analyst: "analytics", scout: "research", strategist: "terminal",
  reporter: "reporting", community: "talking", connector: "talking", copywriter: "reporting", editor: "designing" };
// Each agent has its own mascot (brand/logo/agents); job poses (logo/states) are the fallback.
export const agentSrc = id => "/static/img/agents/" + id + ".png";
export const poseSrc = (agentId, running) => `/static/img/states/${running ? POSE[agentId] || "building" : "idle"}.png`;

function SideItem({ n, on, badge, live }) {
  return html`<a class="sx-nav" href=${"#/" + n.id} aria-current=${on ? "page" : null}>
    <${Icon} name=${n.icon} size=${15}/><span class="sx-l">${n.label}</span>
    ${live ? html`<span class="live-dot" title="An agent is working"></span>` : null}
    ${badge ? html`<span class="sx-count">${badge}</span>` : null}</a>`;
}

function ProductSwitch() {
  const { data, product, setProduct, go } = useContext(Ctx);
  const ov = useOverview();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return;
    const off = e => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener("mousedown", off);
    return () => document.removeEventListener("mousedown", off);
  }, [open]);
  const cur = data.products.find(p => p.id === product);
  const active = data.products.filter(p => p.status === "active");
  const pick = id => { setProduct(id); setOpen(false); };
  return html`<div class="sx-switch" ref=${ref}>
    <button class="sx-switch-btn" onClick=${() => setOpen(!open)} aria-expanded=${open}>
      ${cur ? html`<${ProductLogo} p=${cur} size=${18}/>` : html`<${Icon} name="grid" size=${14}/>`}
      <span class="sx-sw-l">${cur ? cur.name : "All products"}</span><${Icon} name="chevron" size=${12}/></button>
    ${open && html`<div class="sx-pop">
      <button class=${"sx-pi" + (!cur ? " on" : "")} onClick=${() => pick("all")}><${Icon} name="grid" size=${13}/><span class="sx-pi-l">All products</span></button>
      ${active.map(p => {
        const g = !p.hideNumbers && ov && goalPace(p, ov.products[p.id] && ov.products[p.id].goal);
        const mine = ownerItems(data, p.id).length;
        return html`<button class=${"sx-pi" + (product === p.id ? " on" : "")} onClick=${() => pick(p.id)}>
          <${ProductLogo} p=${p} size=${20}/><span class="sx-pi-l">${p.name}</span>
          ${mine ? html`<em>${mine}</em>` : null}
          <i class=${"sx-goal" + (g && g.onPace === false ? " warn" : "")}><b style=${`width:${g ? Math.max(4, g.pct * 100) : 0}%`}></b></i></button>`;
      })}
      <div class="sx-pop-foot">
        ${cur && html`<a href=${"#/product/" + cur.id} onClick=${() => setOpen(false)}>${cur.name} page</a>`}
        <a href="#/settings/products" onClick=${() => setOpen(false)}>Manage</a>
        <a href="#/products/new" onClick=${() => setOpen(false)}>+ Add</a></div>
    </div>`}
  </div>`;
}

// The owner's brake: pause every agent, for a while or until resumed (gtm/control.py).
const PAUSE_FOR = [["1 hour", { minutes: 60 }], ["4 hours", { minutes: 240 }], ["Until tomorrow morning", "morning"], ["Until I resume", {}]];
const morning = () => { const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(8, 0, 0, 0);
  const p = n => String(n).padStart(2, "0"); return { until: `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T08:00` }; };
export const untilText = u => { if (!u) return "until you resume"; const d = new Date(u);
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? `until ${t}` : `until ${d.toLocaleDateString([], { weekday: "short" })} ${t}`; };

export function PauseControl() {
  const { data, act } = useContext(Ctx);
  const [open, setOpen] = useState(false);
  const c = data.control || {};
  if (c.paused) return html`<button class="btn pause-on" onClick=${() => act(() => api("/api/control/resume", { method: "POST", body: {} }), "Agents back to work").catch(() => {})}
    title="Let the agents work again"><${Icon} name="bolt" size=${14}/>Resume agents</button>`;
  const pause = body => { setOpen(false); act(() => api("/api/control/pause", { method: "POST", body }), "Agents paused").catch(() => {}); };
  const live = data.runs.filter(r => r.status === "running").length;
  return html`<div class="menu"><button class="btn" onClick=${() => setOpen(!open)} title="Stop every agent for a while"><span class="pause-ico" aria-hidden="true"></span>Pause</button>
    ${open && html`<div class="menu-pop right" onMouseLeave=${() => setOpen(false)}>
      <div class="menu-note">Pause every agent. No run starts, nothing gets posted${live ? `, and the ${live} run${live > 1 ? "s" : ""} going now stop${live > 1 ? "" : "s"} at the next step` : ""}.</div>
      ${PAUSE_FOR.map(([label, b]) => html`<button class="menu-item" onClick=${() => pause(b === "morning" ? morning() : b)}><span>${label}</span></button>`)}</div>`}</div>`;
}

export function PausedBanner() {
  const { data, act } = useContext(Ctx);
  const c = data.control || {};
  const w = budgetWait(data);
  if (!c.paused && w && w.limit) return html`<div class="paused-bar" role="status"><span class="pause-ico" aria-hidden="true"></span>
    <span><b>${w.head}</b> ${w.rest}</span></div>`;
  if (!c.paused) return null;
  return html`<div class="paused-bar" role="status"><span class="pause-ico" aria-hidden="true"></span>
    <span><b>Agents paused</b> ${untilText(c.until)}. Nothing starts or gets posted; numbers, page checks and emails keep going.</span>
    <button class="btn" onClick=${() => act(() => api("/api/control/resume", { method: "POST", body: {} }), "Agents back to work").catch(() => {})}>Resume now</button></div>`;
}

function LiveBox({ data }) {
  const runs = data.runs.filter(r => r.status === "running");
  const wake = data.schedule && data.schedule.pendingWake;
  const s = data.schedule || {};
  if ((data.control || {}).paused && !runs.length) return html`<a class="sx-live idle" href="#/team/agents"><span class="pause-ico" aria-hidden="true"></span>
    <span><b>Agents paused</b><small>${untilText(data.control.until)}</small></span></a>`;
  const w = budgetWait(data);
  if (!runs.length && wake && w && w.limit) return html`<a class="sx-live idle" href="#/team" title=${w.head + " " + w.rest}><span class="pause-ico" aria-hidden="true"></span>
    <span><b>Reply noted</b><small>An agent starts at ${w.until}</small></span></a>`;
  if (!runs.length && !wake) return html`<a class="sx-live idle" href="#/team" title=${w ? w.head + " " + w.rest : ""}><img src="/static/img/states/idle.png" alt=""/>
    <span><b>${w && w.limit ? "Waiting for Claude" : s.enabled ? "Team resting" : "Agents paused"}</b><small>${w && w.limit ? `until ${w.until}` : w ? w.short : s.enabled ? `Autopilot ${s.autopilot ? "on" : "off"}` : "Turn on in Team"}</small></span></a>`;
  if (!runs.length) return html`<a class="sx-live" href="#/team"><span class="live-dot"></span><span><b>Waking an agent…</b></span></a>`;
  return html`<a class="sx-live" href="#/team">${runs.slice(0, 2).map(r => {
    const a = r.agent ? data.team.find(x => x.id === r.agent) : null;
    return html`<span class="sx-live-row"><img src=${agentSrc(r.agent)} onError=${e => { e.target.onerror = null; e.target.src = poseSrc(r.agent, true); }} alt=""/>
      <span><b>${a ? a.name : "An agent"}</b><small>${r.step || r.job || "working…"}</small></span></span>`;
  })}</a>`;
}

export function Sidebar({ section, loadedAt }) {
  const { data, mode, setMode } = useContext(Ctx);
  const light = mode === "light";
  const todo = todayCount(data);
  const working = data.runs.some(r => r.status === "running");
  const badge = { home: todo, posts: data.postsToScore || 0, outreach: outreachCount(data) };
  return html`<aside class="sx" aria-label="Navigation">
    <div class="sx-top"><a class="sx-mark" href="#/home" title="MonkeyGTM"><img src=${light ? "/static/img/monkey-head.svg" : "/static/img/monkey-head-rim.svg"} alt="MonkeyGTM"/></a><${ProductSwitch}/></div>
    <nav class="sx-main">${NAV.map(n => html`<${SideItem} n=${n} on=${section === n.id} badge=${badge[n.id]} live=${n.id === "team" && working}/>`)}</nav>
    <div class="sx-foot">
      <${LiveBox} data=${data}/>
      ${FOOT.map(n => html`<${SideItem} n=${n} on=${section === n.id}/>`)}
      <div class="sx-sync-row"><div class="sx-sync" title=${loadedAt || ""}>Synced ${ago(loadedAt)}</div>
        <button class="sx-mode" onClick=${() => setMode(light ? "dark" : "light")} title=${light ? "Dark mode" : "Light mode"}
          aria-label=${light ? "Switch to dark mode" : "Switch to light mode"}><${Icon} name=${light ? "moon" : "sun"} size=${14}/></button></div>
    </div>
  </aside>`;
}

const TITLES = { home: "Home", posts: "Posts", numbers: "Numbers", memory: "Memory", product: "Product", chat: "Chat", products: "Products", projects: "Work" };

export function GlobalBar({ route, hubKey, tab, onSearch, onChat, chatOpen }) {
  const { data, newTask, newProject, prodById } = useContext(Ctx);
  const [menu, setMenu] = useState(false);
  const hub = HUBS[hubKey];
  const unread = chatUnread(data);
  let title = hub ? hub.label : TITLES[route.view] || route.view;
  if (route.view === "product" && prodById[route.id]) title = prodById[route.id].name;
  return html`<header class="gx">
    <h1>${title}</h1>
    ${hub && html`<nav class="gx-tabs">${hub.tabs.map(([id, label]) => html`<a href=${`#/${hubKey}/${id}`} aria-current=${tab === id ? "page" : null}>${label}</a>`)}</nav>`}
    ${route.view === "projects" && route.id ? html`<nav class="gx-tabs"><a href="#/work/projects">← Projects</a></nav>` : null}
    <span class="spacer"></span>
    <${PauseControl}/>
    <button class="gx-search" onClick=${onSearch}><${Icon} name="search" size=${13}/><span>Search or jump…</span><kbd>Ctrl K</kbd></button>
    <button class=${"btn" + (chatOpen ? " on" : "")} onClick=${onChat} title="Chat with the team (Ctrl J)"><${Icon} name="chat" size=${14}/>Chat${unread ? html`<span class="sx-count">${unread}</span>` : null}</button>
    <div class="menu"><button class="btn primary" onClick=${() => setMenu(!menu)}><${Icon} name="plus" size=${14}/>New</button>
      ${menu && html`<div class="menu-pop right" onMouseLeave=${() => setMenu(false)}>
        <button class="menu-item" onClick=${() => { setMenu(false); newTask(); }}><span>Task</span><kbd>C</kbd></button>
        <button class="menu-item" onClick=${() => { setMenu(false); newProject(); }}><span>Project</span></button>
        <a class="menu-item" href="#/products/new" onClick=${() => setMenu(false)}><span>Product</span></a></div>`}</div>
  </header>`;
}

export function ChatDrawer({ onClose }) {
  return html`<div class="dx-dim" onClick=${onClose}></div>
  <aside class="dx chat-dx" aria-label="Chat"><button class="dx-x" onClick=${onClose} title="Close (Esc)"><${Icon} name="x" size=${14}/></button><${ChatView}/></aside>`;
}

// ⌘K: jump to a section, a task, a project, a product; or run an action.
export function CommandK({ onClose, onChat }) {
  const { data, go, openTask, newTask, newProject, setProduct, act, mode, setMode } = useContext(Ctx);
  const [q, setQ] = useState("");
  const [i, setI] = useState(0);
  const inp = useRef(null);
  useEffect(() => { inp.current && inp.current.focus(); }, []);
  const all = useMemo(() => {
    const out = [];
    [...NAV, ...FOOT].forEach(n => out.push({ k: "Go to", t: n.label, run: () => (location.hash = "#/" + n.id) }));
    Object.entries(HUBS).forEach(([h, v]) => v.tabs.forEach(([id, l]) => out.push({ k: "Go to", t: `${v.label} › ${l}`, run: () => (location.hash = `#/${h}/${id}`) })));
    out.push({ k: "Action", t: "New task", run: () => newTask() });
    out.push({ k: "Action", t: "New project", run: () => newProject() });
    out.push({ k: "Action", t: "New product", run: () => (location.hash = "#/products/new") });
    out.push({ k: "Action", t: "Chat with the team", run: onChat });
    out.push({ k: "Action", t: mode === "light" ? "Dark mode" : "Light mode", run: () => setMode(mode === "light" ? "dark" : "light") });
    if (pickedMode()) out.push({ k: "Action", t: "Light or dark: follow Windows", run: () => setMode(null) });
    out.push((data.control || {}).paused
      ? { k: "Action", t: "Resume all agents", run: () => act(() => api("/api/control/resume", { method: "POST", body: {} }), "Agents back to work") }
      : { k: "Action", t: "Pause all agents", run: () => act(() => api("/api/control/pause", { method: "POST", body: {} }), "Agents paused") });
    out.push({ k: "Action", t: "Start a work run now", run: () => act(() => api("/api/runs/trigger", { method: "POST", body: { job: "work" } }), "Agent run started") });
    data.products.forEach(p => {
      out.push({ k: "Product", t: `Show only ${p.name}`, run: () => setProduct(p.id) });
      out.push({ k: "Settings", t: `${p.name} settings`, run: () => (location.hash = "#/settings/" + p.id) });
    });
    out.push({ k: "Product", t: "Show all products", run: () => setProduct("all") });
    data.decisions.filter(d => d.status === "open").forEach(d => out.push({ k: "Decision", t: `${d.key} ${d.title}`, run: () => (location.hash = "#/home") }));
    data.projects.forEach(p => out.push({ k: "Project", t: `${p.key || ""} ${p.name}`.trim(), run: () => go({ view: "projects", id: p.id }) }));
    data.tasks.filter(t => t.status !== "canceled").forEach(t => out.push({ k: "Task", t: `${t.key} ${t.title}`, run: () => openTask(t.id), done: t.status === "done" }));
    return out;
  }, [data, mode]);
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const hits = (words.length ? all.filter(x => words.every(w => (x.k + " " + x.t).toLowerCase().includes(w))) : all.filter(x => x.k !== "Task" && x.k !== "Project")).slice(0, 9);
  const pick = x => { onClose(); setTimeout(x.run, 0); };
  const key = e => {
    if (e.key === "ArrowDown") { e.preventDefault(); setI(Math.min(i + 1, hits.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setI(Math.max(i - 1, 0)); }
    else if (e.key === "Enter" && hits[i]) { e.preventDefault(); pick(hits[i]); }
    else if (e.key === "Escape") onClose();
  };
  return html`<div class="dx-dim" onClick=${onClose}></div>
  <div class="kx" role="dialog" aria-label="Search or jump">
    <div class="kx-in"><${Icon} name="search" size=${15}/><input ref=${inp} placeholder="Search tasks, projects, products, actions…" value=${q}
      onInput=${e => { setQ(e.target.value); setI(0); }} onKeyDown=${key}/><kbd>Esc</kbd></div>
    <div class="kx-list">${hits.length ? hits.map((x, n) => html`<button class=${"kx-row" + (n === i ? " on" : "")} onMouseEnter=${() => setI(n)} onClick=${() => pick(x)}>
      <span class="kx-k">${x.k}</span><span class=${"kx-t" + (x.done ? " muted" : "")}>${x.t}</span>${n === i ? html`<kbd>↵</kbd>` : null}</button>`)
      : html`<div class="kx-none">Nothing matches "${q}"</div>`}</div>
  </div>`;
}
