// DataFast-style growth chart, drawn with Recharts (same library datafa.st uses).
// The app is Preact; this mounts a small React root for the chart only.
// Style taken from datafa.st: gradient area + 3px rounded line, dashed "today" segment,
// dashed previous-period line, orange revenue bars on a right axis, dashed horizontal grid,
// dashed hover cursor, no tick lines.
import { useEffect, useRef } from "./vendor/hooks.module.js";
import { html } from "./lib.js";

const R = window.React, RD = window.ReactDOM, RC = window.Recharts;
const h = (...a) => R.createElement(...a);

const PALETTE = {
  dark: { line: "#E9B949", prev: "#5C5E66", cursor: "#8F8F8F", grid: "rgba(255,255,255,.07)", axis: "rgba(255,255,255,.12)", tick: "#8F8F8F", bar: "#CF9D2E", dotRing: "#000000" },
  // light = the brand's "paper" mode: deeper golds so the line reads on paper (3.4:1)
  light: { line: "#A97B1D", prev: "#8E897C", cursor: "#A8A397", grid: "rgba(0,0,0,.07)", axis: "rgba(0,0,0,.12)", tick: "#6B675C", bar: "#CF9D2E", dotRing: "#ffffff" },
};
// datafa.st visitor gradient stops
const STOPS = [[0, 0.5], [20, 0.25], [40, 0.1], [50, 0.05], [100, 0]];

const isDark = () => document.documentElement.dataset.mode !== "light";

function TipCard({ active, payload, fmtPrimary, fmtRevenue, label, primaryLabel }) {
  if (!active || !payload || !payload.length) return null;
  const row = payload[0].payload;
  const line = (name, value, color, dashed) => h("div", { className: "df-tip-row", key: name },
    h("span", { className: "df-tip-key" }, h("i", { className: "df-tip-sw" + (dashed ? " dashed" : ""), style: { background: dashed ? "transparent" : color, borderColor: color } }), name),
    h("b", null, value));
  return h("div", { className: "df-tip" },
    h("div", { className: "df-tip-date" }, row.full),
    row.primary !== null && row.primary !== undefined ? line(primaryLabel, fmtPrimary(row.primary), row._c.line) : null,
    row.previous !== null && row.previous !== undefined ? line("Previous period", fmtPrimary(row.previous), row._c.prev, true) : null,
    row.revenue !== null && row.revenue !== undefined ? line("Revenue", fmtRevenue(row.revenue), row._c.bar) : null,
    row.isToday ? h("div", { className: "df-tip-note" }, "Today so far") : null);
}

function Chart({ rows, primaryLabel, fmtPrimary, fmtRevenue, fmtRevenueAxis, compact, showRevenue, showPrevious }) {
  const c = isDark() ? PALETTE.dark : PALETTE.light;
  rows = rows.map(r => ({ ...r, _c: c }));
  const last = rows.length - 1;
  const tick = { fill: c.tick, fontSize: 12 };
  return h(RC.ResponsiveContainer, { width: "100%", height: "100%" },
    h(RC.ComposedChart, { data: rows, margin: { top: 12, right: showRevenue ? 0 : 14, left: 0, bottom: 0 } },
      h("defs", null, h("linearGradient", { id: "dfVisitorGradient", x1: 0, y1: 0, x2: 0, y2: 1 },
        STOPS.map(([o, a]) => h("stop", { key: o, offset: o + "%", stopColor: c.line, stopOpacity: a })))),
      h(RC.CartesianGrid, { strokeDasharray: "3 3", vertical: false, stroke: c.grid }),
      h(RC.XAxis, { dataKey: "name", tickLine: false, axisLine: { stroke: c.axis }, tick, dy: 6, minTickGap: 28, interval: "preserveStartEnd" }),
      h(RC.YAxis, { yAxisId: "left", tickLine: false, axisLine: false, tick, tickCount: 6, width: 46, allowDecimals: false,
        domain: [0, m => Math.max(1, Math.ceil(m * 1.1))], tickFormatter: compact }),
      showRevenue ? h(RC.YAxis, { yAxisId: "right", orientation: "right", tickLine: false, axisLine: false, tick, width: 52,
        domain: [0, m => Math.max(1, Math.ceil(m * 1.1))], tickFormatter: fmtRevenueAxis || fmtRevenue }) : null,
      h(RC.Tooltip, { cursor: { stroke: c.cursor, strokeWidth: 1, strokeDasharray: "5 8", opacity: 0.42 }, offset: 30,
        wrapperStyle: { outline: "none", zIndex: 60 }, isAnimationActive: false,
        content: p => h(TipCard, { ...p, fmtPrimary, fmtRevenue, primaryLabel }) }),
      showRevenue ? h(RC.Bar, { yAxisId: "right", dataKey: "revenue", fill: c.bar, maxBarSize: 27, radius: [4, 4, 0, 0], isAnimationActive: false }) : null,
      h(RC.Area, { yAxisId: "left", dataKey: "primary", type: "monotone", stroke: "transparent", strokeWidth: 0, fill: "url(#dfVisitorGradient)",
        fillOpacity: 1, dot: false, activeDot: false, isAnimationActive: false, connectNulls: true }),
      showPrevious ? h(RC.Line, { yAxisId: "left", dataKey: "previous", type: "monotone", stroke: c.prev, strokeOpacity: 0.55, strokeWidth: 2,
        strokeDasharray: "4 6", strokeLinecap: "round", dot: false, activeDot: false, isAnimationActive: false, connectNulls: true }) : null,
      h(RC.Line, { yAxisId: "left", dataKey: "solid", type: "monotone", stroke: c.line, strokeWidth: 3, strokeLinecap: "round",
        dot: false, activeDot: { r: 4.5, fill: c.line, stroke: c.dotRing, strokeWidth: 2 }, isAnimationActive: false, connectNulls: false }),
      h(RC.Line, { yAxisId: "left", dataKey: "dashed", type: "monotone", stroke: c.line, strokeWidth: 3, strokeDasharray: "4 8",
        strokeLinecap: "round", activeDot: false, isAnimationActive: false, connectNulls: false,
        dot: p => p.index === last && p.value !== null && p.value !== undefined
          ? h("circle", { key: "today", cx: p.cx, cy: p.cy, r: 4.5, fill: c.line, stroke: c.dotRing, strokeWidth: 2 })
          : h("g", { key: "d" + p.index }) })));
}

// Preact wrapper: owns a React root for its lifetime.
export function DFChart(props) {
  const ref = useRef(null);
  const root = useRef(null);
  useEffect(() => {
    if (!R || !RD || !RC) return undefined;
    root.current = RD.createRoot(ref.current);
    return () => { const r = root.current; root.current = null; setTimeout(() => r && r.unmount(), 0); };
  }, []);
  useEffect(() => { if (root.current) root.current.render(h(Chart, props)); });
  if (!R || !RD || !RC) return html`<div class="muted" style="padding:40px 0;text-align:center">Chart library failed to load.</div>`;
  return html`<div ref=${ref} class="df-chart" style=${`height:${props.height || 300}px`}></div>`;
}

// Local YYYY-MM-DD (toISOString would shift days in non-UTC timezones).
export const ymd = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

// Build chart rows: one per day of the window, with today's segment split out as dashed (like datafa.st).
export function chartRows({ start, end, series, previousSeries, revenueSeries, fmtDay, fmtFull }) {
  const by = Object.fromEntries((series || []).map(p => [p.date, p.value]));
  const prevVals = (previousSeries || []).reduce((m, p) => (m[p.date] = p.value, m), {});
  const rev = Object.fromEntries((revenueSeries || []).map(p => [p.date, p.value]));
  const days = [];
  for (let d = new Date(start + "T00:00:00"); d <= new Date(end + "T00:00:00"); d.setDate(d.getDate() + 1)) days.push(ymd(d));
  const span = days.length;
  const today = ymd(new Date());
  const endsToday = days[span - 1] === today;
  return days.map((date, i) => {
    const prevDate = new Date(date + "T00:00:00"); prevDate.setDate(prevDate.getDate() - span);
    const v = by[date] ?? 0;
    return {
      date, name: fmtDay(date), full: fmtFull(date), primary: v, isToday: date === today,
      solid: endsToday && i === span - 1 ? null : v,
      dashed: endsToday && i >= span - 2 ? v : null,
      previous: previousSeries && previousSeries.length ? (prevVals[ymd(prevDate)] ?? 0) : null,
      revenue: revenueSeries ? (rev[date] ?? 0) : null,
    };
  });
}
