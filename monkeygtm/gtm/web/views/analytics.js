// Analytics: growth metrics for all products or one (dropdown), with period, KPI tiles, chart, goal, sources.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, fmtDate, ago, store } from "../lib.js";
import { Ctx, Icon, Dot, Empty, Menu } from "../components.js";
import { Topbar } from "./inbox.js";
import { DFChart, chartRows } from "../chart.js";

const PERIODS = [7, 30, 90];

export function fmtValue(v, m, currency = "USD") {
  if (v === null || v === undefined) return "—";
  if (m && m.unit === "money") {
    try { return new Intl.NumberFormat(undefined, { style: "currency", currency, currencyDisplay: "narrowSymbol", maximumFractionDigits: v >= 1000 || Number.isInteger(v) ? 0 : 2 }).format(v); }
    catch (_) { return "$" + v.toFixed(0); }
  }
  if (m && m.agg === "avg") return v.toFixed(1);
  if (Math.abs(v) >= 10000) return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(v);
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function Delta({ m }) {
  if (m.delta === null || m.delta === undefined) return html`<span class="delta muted">no prior data</span>`;
  const good = m.lowerIsBetter ? m.delta < 0 : m.delta > 0;
  const flat = Math.abs(m.delta) < 0.005;
  const pct = `${m.delta > 0 ? "+" : ""}${(m.delta * 100).toFixed(Math.abs(m.delta) < 0.1 ? 1 : 0)}%`;
  return html`<span class=${"delta " + (flat ? "flat" : good ? "up" : "down")}>${pct}</span>`;
}

function Spark({ series, w = 120, h = 32 }) {
  if (!series || series.length < 2) return html`<svg class="spark" width=${w} height=${h}></svg>`;
  const vs = series.map(p => p.value);
  const lo = Math.min(...vs), hi = Math.max(...vs) || 1;
  const x = i => (i / (series.length - 1)) * (w - 2) + 1;
  const y = v => h - 2 - ((v - lo) / (hi - lo || 1)) * (h - 4);
  const d = series.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  return html`<svg class="spark" width=${w} height=${h} viewBox=${`0 0 ${w} ${h}`} aria-hidden="true">
    <path d=${`${d} L${x(series.length - 1)},${h} L${x(0)},${h} Z`} class="spark-fill"/>
    <path d=${d} class="spark-line"/></svg>`;
}

function GrowthChart({ m, revenue, start, end, currency }) {
  if (!(m.series || []).length) return html`<div class="muted" style="padding:60px 0;text-align:center">No ${m.label.toLowerCase()} data in this period.</div>`;
  const showRevenue = !!revenue && m.key !== "revenue" && (revenue.series || []).some(p => p.value);
  const showPrevious = (m.previousSeries || []).length > 0;
  const rows = chartRows({
    start, end, series: m.series, previousSeries: showPrevious ? m.previousSeries : null,
    revenueSeries: showRevenue ? revenue.series : null,
    fmtDay: d => new Date(d + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" }),
    fmtFull: d => new Date(d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" }),
  });
  const money = { unit: "money", agg: "sum" };
  return html`<div>
    <div class="df-legend">
      <span><i class="sw line"></i>${m.label}</span>
      ${showPrevious && html`<span><i class="sw prev"></i>Previous period</span>`}
      ${showRevenue && html`<span><i class="sw bar"></i>Revenue</span>`}
    </div>
    <${DFChart} rows=${rows} height=${300} primaryLabel=${m.label} showRevenue=${showRevenue} showPrevious=${showPrevious}
      fmtPrimary=${v => fmtValue(v, m, currency)} fmtRevenue=${v => fmtValue(v, money, currency)}
      fmtRevenueAxis=${v => { try { return new Intl.NumberFormat(undefined, { style: "currency", currency, currencyDisplay: "narrowSymbol", notation: v >= 10000 ? "compact" : "standard", maximumFractionDigits: 0 }).format(v); } catch (_) { return "$" + Math.round(v); } }}
      compact=${v => fmtValue(v, { ...m, agg: m.agg === "avg" ? "avg" : "sum" }, currency)}/>
  </div>`;
}

function GoalCard({ goal, currency }) {
  if (!goal) return null;
  const pct = goal.pct === null || goal.pct === undefined ? null : Math.min(1, goal.pct);
  const daysLeft = goal.due ? Math.ceil((new Date(goal.due + "T23:59:59") - new Date()) / 86400e3) : null;
  return html`<div class="card goal">
    <div class="goal-head"><span class="card-title">Goal</span>${goal.note ? html`<span class="goal-note">${goal.note}</span>` : null}
      ${daysLeft !== null ? html`<span class="muted goal-due">${daysLeft >= 0 ? `${daysLeft} days left` : `${-daysLeft} days overdue`} · ${fmtDate(goal.due)}</span>` : null}</div>
    <div class="goal-nums"><span class="big-num">${fmtValue(goal.current, goal, currency)}</span>
      <span class="muted">of ${fmtValue(goal.target, goal, currency)} ${goal.label.toLowerCase()}</span>
      ${pct !== null ? html`<span class="goal-pct">${Math.round(goal.pct * 100)}%</span>` : null}</div>
    <div class="progress wide goal-bar"><i style=${`width:${(pct || 0) * 100}%`}></i></div>
  </div>`;
}

export function AnalyticsView() {
  const { data, product: sideProduct, act, prodById, route } = useContext(Ctx);
  const [product, setProduct] = useState(route.id || store("gtm.analytics.product") || (sideProduct !== "all" ? sideProduct : "all"));
  const [days, setDays] = useState(Number(store("gtm.analytics.days")) || 30);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState("");
  const [focus, setFocus] = useState(null);
  const [syncing, setSyncing] = useState(false);
  const load = () => api(`/api/analytics?productId=${encodeURIComponent(product)}&days=${days}`).then(r => { setRes(r); setErr(""); }).catch(e => setErr(e.message));
  useEffect(() => { load(); }, [product, days]);
  const pick = v => { setProduct(v); store("gtm.analytics.product", v); setFocus(null); };
  const per = v => { setDays(v); store("gtm.analytics.days", String(v)); };
  const sync = async () => {
    setSyncing(true);
    try {
      const r = await act(() => api("/api/sync", { method: "POST", body: { productId: product === "all" ? null : product } }));
      const failed = r.results.filter(x => !x.ok).length;
      await load();
      return failed;
    } catch (_) { return null; } finally { setSyncing(false); }
  };
  const p = product !== "all" ? prodById[product] : null;
  const currency = (p && p.currency) || "USD";
  const metrics = res ? res.metrics : [];
  const cur = metrics.find(m => m.key === focus) || metrics[0];
  const items = [{ value: "all", label: "All products" }, ...data.products.filter(x => !x.hideNumbers).map(x => ({ value: x.id, label: x.name, icon: html`<${Dot} color=${x.color} dim=${x.status === "parked"}/>` }))];

  return html`<${Topbar} title="Analytics">
      <${Menu} label="Product" value=${product} items=${items} onSelect=${pick} align="right" class="product-pick"
        trigger=${html`${p ? html`<${Dot} color=${p.color}/>` : null}${p ? p.name : "All products"}<${Icon} name="chevron" size=${14}/>`}/>
      <div class="seg" role="group" aria-label="Period">${PERIODS.map(d => html`<button aria-pressed=${days === d} onClick=${() => per(d)} style="padding:3px 10px">${d}d</button>`)}</div>
      <button class="btn" onClick=${sync} disabled=${syncing}><${Icon} name="activity" size=${14}/>${syncing ? "Syncing…" : "Sync now"}</button>
    <//>
  <div class="content"><div class="page wide analytics">
    ${err && html`<div class="banner">${err}</div>`}
    ${!res ? html`<div class="muted">Loading…</div>` : html`
      ${res.goal && html`<${GoalCard} goal=${res.goal} currency=${currency}/>`}
      ${!metrics.length ? html`<${Empty} title="No numbers yet">Add a data source in ${p ? html`<a href=${`#/settings/${p.id}`}>${p.name} settings</a>` : "a product's settings"}, then Sync now. You can also type values by hand there.<//>` : html`
        <div class="kpis">${metrics.map(m => html`<button class=${"kpi" + (cur && cur.key === m.key ? " on" : "")} onClick=${() => setFocus(m.key)} aria-pressed=${cur && cur.key === m.key}>
          <div class="kpi-label">${m.label}</div>
          <div class="kpi-row"><span class="kpi-val">${fmtValue(m.current, m, currency)}</span><${Delta} m=${m}/></div>
          <${Spark} series=${m.series}/>
        </button>`)}</div>
        ${cur && html`<div class="card chart-card"><div class="chart-head"><span class="card-title">${cur.label} per day</span>
          <span class="muted">${fmtDate(res.start)} – ${fmtDate(res.end)} · ${cur.agg === "sum" ? "total" : cur.agg === "last" ? "latest" : "average"} ${fmtValue(cur.current, cur, currency)}</span></div>
          <${GrowthChart} m=${cur} revenue=${metrics.find(x => x.key === "revenue")} start=${res.start} end=${res.end} currency=${currency}/></div>`}
        ${product === "all" && res.byProduct.length > 0 && html`<div class="h-section">By product</div>
          <div class="table-wrap"><table class="table"><thead><tr><th>Product</th>${metrics.map(m => html`<th>${m.label}</th>`)}</tr></thead>
          <tbody>${res.byProduct.map(row => { const pp = prodById[row.productId]; return html`<tr class="click" onClick=${() => pick(row.productId)}>
            <td class="name">${pp && html`<${Dot} color=${pp.color}/>`} ${pp ? pp.name : row.productId}</td>
            ${metrics.map(m => html`<td>${fmtValue(row.values[m.key] ?? null, m, (pp && pp.currency) || "USD")}</td>`)}</tr>`; })}</tbody></table></div>`}
      `}
      <div class="h-section">Data sources</div>
      ${!res.sources.length ? html`<div class="muted">No data sources yet. ${p ? html`<a href=${`#/settings/${p.id}`}>Add one in ${p.name} settings</a>.` : "Add them in each product's settings."}</div>` :
        html`<div class="sources-strip">${res.sources.map(s => html`<a class="src-chip" href=${`#/settings/${s.productId}`} title=${s.lastError || ""}>
          <span class=${"src-dot " + s.lastStatus}></span>${s.name}<span class="muted">${s.lastSyncAt ? ago(s.lastSyncAt) : "never synced"}</span></a>`)}</div>`}
    `}
  </div></div>`;
}
