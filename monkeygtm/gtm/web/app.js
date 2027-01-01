// App shell: data, routing, sidebar, top bar, panels and dialogs.
import { render } from "./vendor/preact.module.js";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "./vendor/hooks.module.js";
import { html, api, ago, store, applyMode, pickedMode } from "./lib.js";
import { Ctx, Icon, Dot, Avatar } from "./components.js";
import { TaskPanel } from "./panel.js";
import { CreateTask, CreateProject } from "./dialogs.js";
import { InboxView } from "./views/inbox-variants.js";
import { BoardView, TasksView } from "./views/tasks.js";
import { ProjectsView, ProjectPage } from "./views/projects.js";
import { BriefsView, DecisionsView, ActivityView } from "./views/misc.js";
import { TeamView } from "./views/team.js";
import { ChatView, chatUnread } from "./views/chat.js";
import { MemoryView } from "./views/memory.js";
import { AnalyticsView } from "./views/analytics.js";
import { OverviewView } from "./views/overview.js";
import { ProductsView } from "./views/products.js";
import { OutreachView, outreachCount } from "./views/outreach.js";
import { ToolboxView } from "./views/toolbox.js";
import { ConnectionsView } from "./views/connections.js";
import { SettingsView } from "./views/settings.js";
import { HomeView, ownerItems, useOverview, goalPace, todayCount } from "./views/home.js";
import { ProductView } from "./views/product.js";
import { ProgressView } from "./views/progress.js";
import { MoreView, MORE } from "./views/more.js";
import { PostsView } from "./views/posts.js";
import { CrmView } from "./views/crm.js";
import { RedditView } from "./views/reddit.js";
import { outreachPick } from "./views/outreach.js";
import { Sidebar, GlobalBar, ChatDrawer, CommandK, PausedBanner, HUBS, SECTION_OF } from "./shell.js";

document.documentElement.dataset.theme = "monkey";
if (!document.documentElement.dataset.mode) applyMode(pickedMode());

// Views were written for the old flat routes: inside a section they get {view: tab, id: item}.
const TAB_VIEW = { list: "tasks", live: "progress" };
function legacyRoute(r) {
  const tabs = { work: 1, team: 1, history: 1, outreach: 1 };
  if (tabs[r.view] && r.id) return { ...r, view: TAB_VIEW[r.id] || r.id, id: r.sub || null };
  if (r.view === "settings" && ["products", "connections", "toolbox"].includes(r.id)) return { ...r, view: r.id, id: r.sub || null };
  return r;
}
// Old links (desktop tray, emails, inside views) map onto the v2 sections.
const LEGACY = { board: ["work", "board"], tasks: ["work", "list"], projects: ["work", "projects"], briefs: ["history", "briefs"],
  decisions: ["history", "decisions"], activity: ["history", "activity"], agents: ["team", "agents"], progress: ["team", "live"],
  connections: ["settings", "connections"], toolbox: ["settings", "toolbox"], crm: ["outreach", "crm"], reddit: ["outreach", "reddit"],
  analytics: ["numbers"], inbox: ["home"], overview: ["home"], today: ["home"], more: ["home"], "new-product": ["products", "new"] };
function parseHash() {
  const raw = (location.hash || "#/home").slice(2);
  const [path, qs] = raw.split("?");
  const parts = path.split("/").filter(Boolean);
  const q = new URLSearchParams(qs || "");
  let view = parts[0] || "home", id = parts[1] || null, sub = parts[2] || null;
  const l = LEGACY[view];
  if (l && (!id || view === "new-product")) { view = l[0]; id = l[1] || null; }
  else if (l && l[1] && view !== "projects") { sub = id; view = l[0]; id = l[1]; } // crm/KEY → outreach/crm/KEY
  return { view, id, sub, task: q.get("task") };
}
function toHash({ view, id, sub, task }) {
  return `#/${view}${id ? "/" + id : ""}${id && sub ? "/" + sub : ""}${task ? "?task=" + task : ""}`;
}

function App() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [route, setRoute] = useState(parseHash());
  const [product, setProduct] = useState(store("gtm.product") || "all");
  const [dialog, setDialog] = useState(null); // {type:"task", preset} | {type:"project"}
  const [toast, setToast] = useState("");
  const [chat, setChat] = useState(false);
  const [kx, setKx] = useState(false);
  const [loadedAt, setLoadedAt] = useState(null);
  const [mode, setModeNow] = useState(document.documentElement.dataset.mode || "dark");
  const setMode = useCallback(pick => setModeNow(applyMode(pick)), []);
  const toastTimer = useRef(null);

  const refresh = useCallback(async () => {
    try {
      const d = await api("/api/bootstrap");
      if (d.webVersion) {
        if (window.__webVersion && window.__webVersion !== d.webVersion) {
          const a = document.activeElement;
          if (!(a && /INPUT|TEXTAREA|SELECT/.test(a.tagName) && a.value)) { location.reload(); return; }
        }
        window.__webVersion = d.webVersion;
      }
      setData(d); setError(""); setLoadedAt(new Date().toISOString());
    } catch (e) { setError(`Couldn't reach the GTM server: ${e.message}`); }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);
  // No pick yet: follow Windows when its light/dark setting changes.
  useEffect(() => {
    const mq = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)");
    if (!mq || !mq.addEventListener) return;
    const on = () => { if (!pickedMode()) setModeNow(applyMode(null)); };
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    const busy = () => {
      const a = document.activeElement;
      return a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT");
    };
    const vis = () => { if (document.visibilityState === "visible" && !busy()) refresh(); };
    document.addEventListener("visibilitychange", vis);
    return () => { window.removeEventListener("hashchange", onHash); document.removeEventListener("visibilitychange", vis); };
  }, [refresh]);
  // Poll: every 4 s while an agent works or is being woken (live feed), otherwise every 30 s.
  const live = !!data && (data.runs.some(r => r.status === "running") || !!(data.schedule && data.schedule.pendingWake));
  useEffect(() => {
    const busy = () => {
      const a = document.activeElement;
      return a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT") && a.value;
    };
    const t = setInterval(() => { if (document.visibilityState === "visible" && !busy()) refresh(); }, live ? 4000 : 30000);
    return () => clearInterval(t);
  }, [refresh, live]);

  const go = useCallback(next => { location.hash = toHash({ view: "home", id: null, task: null, ...next }); }, []);
  const openTask = useCallback(id => { const r = parseHash(); location.hash = toHash({ ...r, task: id }); }, []);
  const closeTask = useCallback(() => { const r = parseHash(); location.hash = toHash({ ...r, task: null }); }, []);

  const flash = useCallback(msg => {
    setToast(msg); clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(""), 2600);
  }, []);

  // Run a mutation, refresh, report errors. Returns the result or throws (so forms can keep input).
  const act = useCallback(async (fn, okMsg) => {
    try {
      const res = await fn();
      await refresh();
      if (okMsg) flash(okMsg);
      return res;
    } catch (e) { flash(e.message); throw e; }
  }, [refresh, flash]);

  const pickProduct = id => { setProduct(id); store("gtm.product", id); };

  // keyboard: c = new task, Esc closes panel/dialog
  useEffect(() => {
    const onKey = e => {
      const t = e.target;
      const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
      if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) { e.preventDefault(); setKx(v => !v); return; }
      if ((e.ctrlKey || e.metaKey) && (e.key === "j" || e.key === "J")) { e.preventDefault(); setChat(v => !v); return; }
      if (e.key === "Escape") {
        if (kx) { setKx(false); return; }
        if (dialog) { setDialog(null); return; }
        if (parseHash().task) { closeTask(); return; }
        if (chat) { setChat(false); return; }
      }
      if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "c") { e.preventDefault(); setDialog({ type: "task", preset: {} }); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dialog, closeTask, kx, chat]);

  const ctx = useMemo(() => {
    if (!data) return null;
    const inScope = x => product === "all" || x.productId === product || x.productId === "all";
    const prodById = Object.fromEntries(data.products.map(p => [p.id, p]));
    const projById = Object.fromEntries(data.projects.map(p => [p.id, p]));
    const defaultProduct = (product !== "all" && product) || (data.products.find(p => p.status === "active") || data.products[0] || {}).id;
    return {
      data, product, inScope, prodById, projById, defaultProduct, route: legacyRoute(route),
      go, openTask, closeTask, act, refresh, flash, setProduct: pickProduct, mode, setMode,
      newTask: (preset = {}) => setDialog({ type: "task", preset }),
      newProject: () => setDialog({ type: "project" }),
    };
  }, [data, product, route, go, openTask, closeTask, act, refresh, flash, mode, setMode]); // pickProduct is stable enough (setState + store)

  if (!data) {
    return html`<div class="page"><div class=${error ? "banner" : "muted"}>${error || "Loading…"}</div></div>`;
  }

  const todo = todayCount(data);
  document.title = (todo ? `(${todo}) ` : "") + "MonkeyGTM";

  // Which view to show: sections with tabs pick by tab, the rest by name.
  const r = route;
  const hubKey = HUBS[r.view] ? r.view : null;
  let tab = null, View;
  if (hubKey === "work") { tab = ["board", "list", "projects"].includes(r.id) ? r.id : "board"; View = { board: BoardView, list: TasksView, projects: ProjectsView }[tab]; }
  else if (hubKey === "team") { tab = r.id === "agents" ? "agents" : "live"; View = tab === "agents" ? TeamView : ProgressView; }
  else if (hubKey === "history") { tab = ["briefs", "decisions", "activity"].includes(r.id) ? r.id : "briefs"; View = { briefs: BriefsView, decisions: DecisionsView, activity: ActivityView }[tab]; }
  else if (hubKey === "outreach") { tab = r.id === "crm" || r.id === "reddit" ? r.id : outreachPick(data); View = tab === "reddit" ? RedditView : CrmView; }
  else if (hubKey === "settings") {
    if (r.id && !["products", "connections", "toolbox"].includes(r.id)) View = SettingsView; // #/settings/<product>
    else { tab = r.id || "products"; View = { products: ProductsView, connections: ConnectionsView, toolbox: ToolboxView }[tab]; }
  } else View = { home: HomeView, posts: PostsView, numbers: AnalyticsView, memory: MemoryView, chat: ChatView, product: ProductView,
    products: ProductsView, projects: ProjectPage, briefs: BriefsView, decisions: DecisionsView, activity: ActivityView }[r.view] || HomeView;
  const section = SECTION_OF[r.view] || (["briefs", "decisions", "activity"].includes(r.view) ? "history" : "home");

  return html`<${Ctx.Provider} value=${ctx}>
    <div class="app v2">
      <${Sidebar} section=${section} loadedAt=${loadedAt}/>
      <main class=${"main" + (hubKey ? " in-hub" : "")}>
        <${GlobalBar} route=${r} hubKey=${hubKey} tab=${View === SettingsView ? "products" : tab} onSearch=${() => setKx(true)} onChat=${() => setChat(!chat)} chatOpen=${chat}/>
        ${error && html`<div class="banner" style="margin:8px 16px 0">${error} (showing the last good data)</div>`}
        <${PausedBanner}/>
        <div class="view"><${View} key=${r.view + (r.id || "") + (tab || "")}/></div>
      </main>
    </div>
    ${chat && html`<${ChatDrawer} onClose=${() => setChat(false)}/>`}
    ${kx && html`<${CommandK} onClose=${() => setKx(false)} onChat=${() => setChat(true)}/>`}
    ${route.task && html`<${TaskPanel} key=${route.task} id=${route.task}/>`}
    ${dialog && dialog.type === "task" && html`<${CreateTask} preset=${dialog.preset} onClose=${() => setDialog(null)}/>`}
    ${dialog && dialog.type === "project" && html`<${CreateProject} onClose=${() => setDialog(null)}/>`}
    ${toast && html`<div class="toast" role="status">${toast}</div>`}
  <//>`;
}

render(html`<${App}/>`, document.getElementById("app"));
