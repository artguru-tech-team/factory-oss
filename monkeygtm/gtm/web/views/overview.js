// Overview: every product at a glance. Portfolio totals, one card per product (goal, chart, numbers,
// experiments, board, data), what waits on the owner, the last agent run and this week's activity.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago, fmtDate, fmtTime, store, cap } from "../lib.js";
import { Ctx, Icon, Empty, ErrorLine } from "../components.js";
import { Topbar } from "./inbox.js";
import { RunButton } from "./misc.js";
import { fmtValue } from "./analytics.js";
import { DFChart, chartRows } from "../chart.js";

const PERIODS = [7, 30, 90];
const PORTFOLIO = ["sessions", "organic_impressions", "sales", "revenue"];
const CARD_METRICS = ["sessions", "organic_impressions", "sales", "revenue", "avg_position", "installs", "signups", "mrr"];
const SHORT = { organic_impressions: "Impressions", organic_clicks: "Search clicks", avg_position: "Avg. position", installs: "Installs", new_users: "New users", key_events: "Key events" };
const dayFmt = d => new Date(d + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
const fullFmt = d => new Date(d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });

function greeting() {
  const h = new Date().getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

function Delta({ m }) {
  if (!m || m.delta === null || m.delta === undefined) return null;
  const good = m.lowerIsBetter ? m.delta < 0 : m.delta > 0;
  if (Math.abs(m.delta) < 0.005) return html`<span class="d flat">flat</span>`;
  if (m.lowerIsBetter && m.key === "avg_position") return html`<span class=${"d " + (good ? "up" : "down")}>${good ? "better" : "worse"}</span>`;
  return html`<span class=${"d " + (good ? "up" : "down")}>${m.delta > 0 ? "+" : ""}${(m.delta * 100).toFixed(0)}%</span>`;
}

function Spark({ m }) {
  const s = (m && m.series) || [];
  if (!s.length || !s.some(p => p.value)) return html`<svg class="ov-spark" viewBox="0 0 150 34" preserveAspectRatio="none"><path d="M0,32 L150,32" class="ov-spark-empty"/></svg>`;
  const vs = s.map(p => p.value), hi = Math.max(...vs) || 1;
  const pts = s.map((p, i) => [(i / Math.max(1, s.length - 1)) * 150, 32 - (p.value / hi) * 28]);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  return html`<svg class="ov-spark" viewBox="0 0 150 34" preserveAspectRatio="none"><path d=${`${d} L150,34 L0,34 Z`} class="ov-spark-fill"/><path d=${d} class="ov-spark-line"/></svg>`;
}

function goalView(product, goal) {
  if (!goal || !goal.target) return null;
  const cur = goal.current || 0;
  const due = goal.due ? new Date(goal.due + "T23:59:59") : null;
  const daysLeft = due ? Math.ceil((due - new Date()) / 86400e3) : null;
  const start = new Date(product.createdAt);
  const pace = due && due > start ? Math.min(1, Math.max(0, (new Date() - start) / (due - start))) : null;
  const left = Math.max(0, goal.target - cur);
  const perWeek = daysLeft && daysLeft > 0 ? left / (daysLeft / 7) : null;
  const onPace = pace === null ? null : cur / goal.target >= pace - 0.001;
  return { cur, daysLeft, pace, left, perWeek, onPace, pct: Math.min(1, cur / goal.target) };
}

function ProductCard({ p, data, ov, days }) {
  const { go, act, data: all, setProduct } = useContext(Ctx);
  const metrics = (ov && ov.metrics) || [];
  const byKey = Object.fromEntries(metrics.map(m => [m.key, m]));
  const currency = p.currency || "USD";
  const goal = ov && ov.goal;
  const g = goalView(p, goal);
  const main = byKey.sessions || byKey.users || metrics[0];
  const revenue = byKey.revenue;
  const tasks = all.tasks.filter(t => t.productId === p.id);
  const parked = all.parked || {};
  const count = st => tasks.filter(t => t.status === st && !parked[t.id]).length;
  const waiting = tasks.filter(t => parked[t.id]).length;
  const projects = all.projects.filter(x => x.productId === p.id);
  const active = projects.filter(x => x.status === "active");
  const planned = projects.filter(x => x.status === "planned" || x.status === "idea").length;
  const sources = (ov && ov.sources) || [];
  const lastSync = sources.map(s => s.lastSyncAt).filter(Boolean).sort().pop();
  const failed = sources.filter(s => s.lastStatus === "failed").length;
  const domain = (p.url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");

  if (p.status === "parked") {
    return html`<section class="card ov-prod parked">
      <div class="ov-ph"><div class="ov-pico" style=${`background:${p.color}`}>${p.name[0]}</div>
        <div><div class="ov-pname">${p.name}<span class="ov-pill">Parked</span></div>
          <div class="ov-ptag">${[p.tagline, domain].filter(Boolean).join(" · ")} · no agent work while parked</div></div>
        <div class="ov-pact"><a class="btn ghost" href=${`#/settings/${p.id}`}>Settings</a>
          <button class="btn" onClick=${() => act(() => api(`/api/products/${p.id}`, { method: "PATCH", body: { status: "active" } }), `${p.name} is active again`)}>Un-park</button></div></div>
    </section>`;
  }

  const rows = main ? chartRows({
    start: data.start, end: data.end, series: main.series,
    previousSeries: (main.previousSeries || []).length ? main.previousSeries : null,
    revenueSeries: revenue && main.key !== "revenue" && (revenue.series || []).some(x => x.value) ? revenue.series : null,
    fmtDay: dayFmt, fmtFull: fullFmt,
  }) : [];
  const showRevenue = rows.length && rows[0].revenue !== null;
  const shown = CARD_METRICS.map(k => byKey[k]).filter(Boolean).slice(0, 6);

  return html`<section class="card ov-prod">
    <div class="ov-ph">
      <div class="ov-pico" style=${`background:${p.color}`}>${p.name[0]}</div>
      <div><div class="ov-pname">${p.name}${p.stage ? html`<span class=${"ov-pill" + (["launched", "growing", "mature"].includes(p.stage) ? " live" : "")}>${cap(p.stage)}</span>` : null}</div>
        <div class="ov-ptag">${[p.tagline, domain].filter(Boolean).join(" · ") || html`<a href=${`#/settings/${p.id}`}>Add a tagline and website</a>`}</div></div>
      <div class="ov-pact">
        <button class="btn ghost" onClick=${() => { setProduct(p.id); go({ view: "board" }); }}>Board</button>
        <a class="btn ghost" href=${`#/analytics/${p.id}`}>Analytics</a>
        <a class="btn" href=${`#/settings/${p.id}`} aria-label=${`${p.name} settings`}><${Icon} name="gear" size=${14}/></a>
      </div>
    </div>

    ${g ? html`<div class="ov-goalrow"><span>Goal</span><b>${fmtValue(g.cur, goal, currency)}</b>
        <span>of ${fmtValue(goal.target, goal, currency)} ${goal.label.toLowerCase()}${goal.due ? ` by ${fmtDate(goal.due)}` : ""}</span>
        <span class="r">${g.daysLeft !== null ? (g.daysLeft >= 0 ? `${g.daysLeft} days left` : `${-g.daysLeft} days overdue`) : ""}${g.perWeek && g.left ? ` · needs ~${g.perWeek < 10 ? g.perWeek.toFixed(1) : Math.round(g.perWeek)} a week` : ""}${g.onPace === true ? " · on pace" : ""}</span></div>
      <div class="ov-gbar"><i style=${`width:${g.pct * 100}%`}></i>${g.pace !== null ? html`<span class="pace" style=${`left:${g.pace * 100}%`} title="Where you should be today"></span>` : null}</div>`
    : html`<div class="ov-goalrow"><span class="muted">No goal yet.</span> <a href=${`#/settings/${p.id}`}>Set one</a></div>`}

    ${metrics.length ? html`<div class="ov-body">
      <div>
        <div class="df-legend"><span><i class="sw line"></i>${main ? main.label : ""}</span>
          ${rows.length && rows[0].previous !== null ? html`<span><i class="sw prev"></i>Previous ${days} days</span>` : null}
          ${showRevenue ? html`<span><i class="sw bar"></i>Revenue</span>` : null}</div>
        ${main && html`<${DFChart} rows=${rows} height=${150} primaryLabel=${main.label} showRevenue=${showRevenue}
          showPrevious=${rows.length && rows[0].previous !== null}
          fmtPrimary=${v => fmtValue(v, main, currency)} fmtRevenue=${v => fmtValue(v, { unit: "money", agg: "sum" }, currency)}
          compact=${v => fmtValue(v, { ...main, agg: "sum" }, currency)}/>`}
      </div>
      <div class="ov-minis">${shown.map(m => html`<div class="ov-mini"><div class="l">${SHORT[m.key] || m.label}</div><div class="v">${fmtValue(m.current, m, currency)}<${Delta} m=${m}/></div></div>`)}</div>
    </div>` : html`<div class="ov-nodata">No numbers yet. <a href=${`#/settings/${p.id}`}>Connect a data source</a> to see traffic and sales here.</div>`}

    <div class="ov-pfoot">
      <span><span class="k">Experiments</span> ${active.length ? active.slice(0, 2).map(x => html`<a class="chip" href=${`#/projects/${x.id}`}><span class="sd solid"></span>${x.name}</a>`) : html`<span class="muted">none active</span>`}${planned ? html` <span class="muted">+${planned} planned</span>` : null}</span>
      <span><span class="k">Board</span> ${[count("review") && `${count("review")} in review`, count("owner") && `${count("owner")} your move${count("owner") > 1 ? "s" : ""}`, count("todo") && `${count("todo")} to do`, waiting && `${waiting} waiting`, count("in_progress") && `${count("in_progress")} in progress`].filter(Boolean).join(" · ") || html`<span class="muted">empty</span>`}</span>
      <span><span class="k">Data</span> ${sources.length ? html`${sources.map(s => html`<span class=${"src-dot " + s.lastStatus} title=${`${s.name}: ${s.lastStatus}`}></span>`)} ${failed ? html`<span class="err-inline">${failed} failing</span>` : html`<span>${sources.length} source${sources.length > 1 ? "s" : ""}${lastSync ? ` synced ${ago(lastSync)}` : ""}</span>`}` : html`<a href=${`#/settings/${p.id}`}>Add a source</a>`}</span>
    </div>
  </section>`;
}

function AddProduct({ startOpen = false }) {
  const { act } = useContext(Ctx);
  const [open, setOpen] = useState(startOpen);
  const [f, setF] = useState({ name: "", url: "" });
  const [err, setErr] = useState("");
  const save = async () => {
    setErr("");
    if (!f.name.trim()) { setErr("Give it a name."); return; }
    try {
      const p = await act(() => api("/api/products", { method: "POST", body: { id: f.name, name: f.name.trim(), url: f.url.trim() } }), `${f.name} added`);
      location.hash = `#/settings/${p.id}`;
    } catch (e) { setErr(e.message); }
  };
  if (!open) return html`<button class="ov-addp" onClick=${() => setOpen(true)}><${Icon} name="plus"/>Add a product · then ask agents to research it and draft its first experiments</button>`;
  return html`<div class="card ov-addform">
    <input class="input" placeholder="Product name" value=${f.name} autoFocus onInput=${e => setF({ ...f, name: e.target.value })} onKeyDown=${e => { if (e.key === "Enter") save(); }} aria-label="Product name"/>
    <input class="input" placeholder="https://website (optional)" value=${f.url} onInput=${e => setF({ ...f, url: e.target.value })} aria-label="Website"/>
    <button class="btn" onClick=${() => setOpen(false)}>Cancel</button><button class="btn primary" onClick=${save}>Add product</button>
    <${ErrorLine} error=${err}/>
  </div>`;
}

function Waiting() {
  const { data, openTask, go, prodById } = useContext(Ctx);
  const items = [
    ...data.tasks.filter(t => t.status === "review").map(t => ({ k: "rev", label: "Review", key: t.key, title: t.title, at: t.updatedAt, p: t.productId, on: () => openTask(t.id), sub: t.agent ? `${t.agent}` : "" })),
    ...data.tasks.filter(t => t.status === "owner").map(t => ({ k: "mov", label: "Your move", key: t.key, title: t.title, at: t.updatedAt, p: t.productId, on: () => openTask(t.id), sub: "" })),
    ...data.decisions.filter(d => d.status === "open").map(d => {
      const r = d.options.find(o => o.key === d.reco);
      return { k: "dec", label: "Decide", key: d.key, title: d.title, at: d.createdAt, p: d.productId, on: () => go({ view: "inbox" }), sub: r ? `Recommended: ${r.label}` : "" };
    }),
  ];
  return html`<div class="ov-h">Waiting on you<span class="n">${items.length}</span><span class="sp"></span><a href="#/inbox">Inbox →</a></div>
    ${items.length ? html`<div class="card ov-wait">${items.slice(0, 8).map(i => html`<button class="ov-wrow" onClick=${i.on}>
        <span class=${"ov-tb " + i.k}>${i.label}</span>
        <div><div class="wt">${i.title}</div>${i.sub ? html`<div class="ov-reco">${i.sub}</div>` : null}
          <div class="wm"><span class="mono">${i.key}</span> · ${(prodById[i.p] || {}).name || "All"} · ${ago(i.at)}</div></div></button>`)}
      ${items.length > 8 ? html`<a class="ov-more" href="#/inbox">+${items.length - 8} more in the inbox</a>` : null}</div>`
      : html`<div class="card ov-empty">Nothing waits on you. Agents are working.</div>`}`;
}

function LastRun() {
  const { data } = useContext(Ctx);
  const r = data.runs[0];
  return html`<div class="card ov-agent">
    <div class="t"><${Icon} name="agent" size=${14}/>${r ? html`Last agent run · ${cap(r.job)} · <span class=${"run-" + r.status}>${r.status === "ok" ? "Succeeded" : r.status === "failed" ? "Failed" : "Running"}</span> · ${ago(r.finishedAt || r.startedAt)}` : "No agent runs yet"}</div>
    ${r && r.summary ? html`<div class="s">${r.summary}</div>` : null}
    ${!data.webhookConfigured ? html`<div class="t" style="margin-top:8px">Run agents isn't set up (no t3 command or webhook)</div>` : null}
  </div>`;
}

function ThisWeek() {
  const { openTask, go } = useContext(Ctx);
  const [rows, setRows] = useState(null);
  useEffect(() => { api("/api/activity?limit=7").then(setRows).catch(() => setRows([])); }, []);
  return html`<div class="ov-h" style="margin-top:18px">Recent activity<span class="sp"></span><a href="#/activity">All →</a></div>
    <div class="card"><ul class="ov-feed">${rows === null ? html`<li><span></span><span class="muted">Loading…</span></li>` :
      rows.length ? rows.map(r => html`<li><time>${fmtTime(r.createdAt)}</time><div><b>${r.actor === "owner" ? "You" : r.actor || "system"}</b> ${r.text}</div></li>`)
        : html`<li><span></span><span class="muted">Nothing yet.</span></li>`}</ul></div>`;
}

export function OverviewView() {
  const { data, act, prodById } = useContext(Ctx);
  const [days, setDays] = useState(Number(store("gtm.overview.days")) || 30);
  const [ov, setOv] = useState(null);
  const [err, setErr] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [tab, setTab] = useState(store("gtm.overview.tab") || "");
  const pickTab = id => { setTab(id); store("gtm.overview.tab", id); };
  const load = () => api(`/api/overview?days=${days}`).then(r => { setOv(r); setErr(""); }).catch(e => setErr(e.message));
  useEffect(() => { load(); }, [days, data.now]);
  const per = d => { setDays(d); store("gtm.overview.days", String(d)); };
  const sync = async () => { setSyncing(true); try { await act(() => api("/api/sync", { method: "POST", body: {} }), "Synced"); await load(); } catch (_) { } finally { setSyncing(false); } };

  // active products first, parked last; the selected tab falls back to the first product
  const products = [...data.products].sort((a, b) => (a.status === "parked") - (b.status === "parked"));
  const current = tab === "new" || products.some(p => p.id === tab) ? tab : (products[0] || {}).id;
  const selected = products.find(p => p.id === current);
  const waitingBy = {};
  data.tasks.filter(t => t.status === "review" || t.status === "owner").forEach(t => { waitingBy[t.productId] = (waitingBy[t.productId] || 0) + 1; });
  data.decisions.filter(d => d.status === "open").forEach(d => { waitingBy[d.productId] = (waitingBy[d.productId] || 0) + 1; });
  const live = products.filter(p => p.status === "active");
  const parked = products.filter(p => p.status === "parked");
  const waiting = data.decisions.filter(d => d.status === "open").length + data.tasks.filter(t => t.status === "review" || t.status === "owner").length;
  const lastRun = data.runs[0];
  const port = ov ? Object.fromEntries(ov.portfolio.map(m => [m.key, m])) : {};
  const goals = ov ? live.map(p => ({ p, goal: ov.products[p.id] && ov.products[p.id].goal })).filter(x => x.goal && x.goal.target) : [];
  const onPace = goals.filter(x => { const g = goalView(x.p, x.goal); return g && g.onPace; }).length;
  const exps = data.projects.filter(x => (prodById[x.productId] || {}).status === "active" && ["active", "planned", "idea", "paused"].includes(x.status))
    .sort((a, b) => (a.status === "active" ? 0 : 1) - (b.status === "active" ? 0 : 1) || a.id - b.id);

  return html`<${Topbar} title="Overview">
      <div class="seg" role="group" aria-label="Period">${PERIODS.map(d => html`<button aria-pressed=${days === d} onClick=${() => per(d)} style="padding:3px 10px">${d}d</button>`)}</div>
      <button class="btn" onClick=${sync} disabled=${syncing}><${Icon} name="activity" size=${14}/>${syncing ? "Syncing…" : "Sync all"}</button>
      <${RunButton} job="work" label="Run agents" primary=${true}/>
    <//>
  <div class="content"><div class="page wide ov">
    ${err && html`<div class="banner">${err}</div>`}
    <div class="ov-hello">
      <div><h2>${greeting()}</h2>
        <p><b>${live.length} product${live.length === 1 ? "" : "s"} live</b>${parked.length ? `, ${parked.length} parked` : ""} · <b>${waiting} thing${waiting === 1 ? "" : "s"}</b> waiting on you${lastRun ? ` · agents last ran ${ago(lastRun.finishedAt || lastRun.startedAt)}` : ""}</p></div>
      ${ov && html`<span class="when">${fmtDate(ov.start)} – ${fmtDate(ov.end)}</span>`}
    </div>

    <div class="ov-kpis">
      ${PORTFOLIO.map(k => { const m = port[k]; return html`<div class="ov-kpi">
        <div class="l">${m ? m.label : { sessions: "Visitors", organic_impressions: "Search impressions", sales: "Sales", revenue: "Revenue" }[k]}</div>
        <div class="v">${m ? fmtValue(m.current, m) : "—"}<${Delta} m=${m}/>${m && !m.current && (k === "sales" || k === "revenue") ? html`<span class="d flat">none yet</span>` : null}</div>
        <${Spark} m=${m}/></div>`; })}
      <div class="ov-kpi"><div class="l"><span>Goals</span><span>${goals.length ? `${onPace} of ${goals.length} on pace` : ""}</span></div>
        ${goals.length ? html`<div class="v">${Math.round(goals.reduce((s, x) => s + Math.min(1, (x.goal.current || 0) / x.goal.target), 0) / goals.length * 100)}%<span class="d flat">${goals.map(x => `${x.p.name} ${fmtValue(x.goal.current || 0, x.goal)}/${fmtValue(x.goal.target, x.goal)}`).join(" · ")}</span></div>
          <div class="ov-goalmini"><i style=${`width:${goals.reduce((s, x) => s + Math.min(1, (x.goal.current || 0) / x.goal.target), 0) / goals.length * 100}%`}></i></div>`
          : html`<div class="v">—</div><div class="muted" style="font-size:12px;margin-top:6px">Set a goal in a product's settings</div>`}</div>
    </div>

    <div class="ov-grid">
      <div>
        <div class="ov-h ov-tabs-row">Products<span class="n">${products.length}</span>
          <div class="ov-tabs" role="tablist" aria-label="Products">
            ${products.map(p => html`<button role="tab" aria-selected=${current === p.id} class=${"ov-tab" + (p.status === "parked" ? " parked" : "")} onClick=${() => pickTab(p.id)}>
              <span class="dot" style=${`background:${p.color}`}></span>${p.name}${waitingBy[p.id] ? html`<span class="ov-tab-n" title="waiting on you">${waitingBy[p.id]}</span>` : null}</button>`)}
            <button role="tab" aria-selected=${current === "new"} class="ov-tab add" onClick=${() => pickTab("new")} aria-label="Add a product" title="Add a product"><${Icon} name="plus" size=${13}/></button>
          </div>
        </div>
        ${current === "new" ? html`<${AddProduct} startOpen=${true}/>`
          : !ov ? html`<div class="card ov-empty">Loading…</div>`
          : selected ? html`<${ProductCard} key=${selected.id} p=${selected} data=${ov} ov=${ov.products[selected.id]} days=${days}/>`
          : html`<${Empty} title="No products yet"/>`}

        <div class="ov-h" style="margin-top:22px">Experiments<span class="n">${exps.length}</span><span class="sp"></span><a href="#/projects">All projects →</a></div>
        ${exps.length ? html`<div class="table-wrap"><table class="table ov-tbl">
          <thead><tr><th>Experiment</th><th>Product</th><th>Status</th><th>Progress</th><th>Health</th><th>Tasks</th><th>Due</th></tr></thead>
          <tbody>${exps.map(x => { const pp = prodById[x.productId]; const hasT = x.target !== null && x.target !== undefined;
            const cur = x.latest ? x.latest.value : (x.baseline || 0); const pct = hasT && x.target ? Math.max(0, Math.min(1, cur / x.target)) : 0;
            return html`<tr class="click" onClick=${() => { location.hash = `#/projects/${x.id}`; }}>
              <td><div class="name">${x.name}</div><div class="sub mono">${x.key}</div></td>
              <td class="nowrap"><span class="dot" style=${`background:${pp.color}`}></span> ${pp.name}</td>
              <td><span class=${"ov-st" + (x.status === "active" ? " active" : "")}>${cap(x.status)}</span></td>
              <td>${hasT ? html`<div class="ov-prog"><i style=${`width:${pct * 100}%`}></i></div><div class="sub">${fmtValue(cur, { agg: "sum" })} / ${fmtValue(x.target, { agg: "sum" })} ${x.unit || ""}</div>` : html`<span class="muted">—</span>`}</td>
              <td class="nowrap">${x.health ? html`<span class=${"pill health " + x.health}>${cap(x.health)}</span>` : html`<span class="muted">${x.status === "active" ? "No update" : "—"}</span>`}</td>
              <td class="muted">${x.taskCounts.done}/${x.taskCounts.total}</td>
              <td class="muted nowrap">${x.dueDate ? fmtDate(x.dueDate) : "—"}</td></tr>`; })}</tbody></table></div>`
          : html`<div class="card ov-empty">No experiments yet. Agents pitch them in the inbox.</div>`}
      </div>
      <div>
        <${Waiting}/>
        <${LastRun}/>
        <${ThisWeek}/>
      </div>
    </div>
  </div></div>`;
}
