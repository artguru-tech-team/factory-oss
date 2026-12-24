// Product page: Home for one product. Goal and pace, numbers, what's on you, projects, the agents.
import { useContext } from "../vendor/hooks.module.js";
import { html } from "../lib.js";
import { Ctx, Icon, Dot } from "../components.js";
import { useOverview, goalPace, Spark, delta, NeedsYou, WorkingNow, PlanToday, Shipped, Started } from "./home.js";

const nf = v => (v === null || v === undefined ? "—" : (Math.round(v * 10) / 10).toLocaleString());
const FUNNEL = [["organic_impressions", "seen on Google"], ["sessions", "visits"], ["installs", "installs"], ["signups", "sign-ups"], ["leads", "leads"], ["checkouts", "checkouts"], ["sales", "sales"]];
const HEALTH = { on_track: ["On track", "h-ok"], at_risk: ["At risk", "h-risk"], off_track: ["Off track", "h-bad"] };

function Numbers({ p, m }) {
  const by = Object.fromEntries((m || []).map(x => [x.key, x]));
  const show = ["sessions", "organic_impressions", "organic_clicks", "avg_position"].filter(k => by[k]);
  const steps = FUNNEL.filter(([k]) => by[k] && by[k].current !== null && by[k].current !== undefined);
  const hi = Math.max(1, ...steps.map(([k]) => by[k].current || 0));
  return html`<section class="hbox"><div class="hbox-h">Numbers · 30 days<span class="spacer"></span><a class="h-small" href="#/analytics">All numbers →</a></div>
    ${show.length ? html`<div class="p-nums">${show.map(k => html`<div><span class="h-kl">${by[k].label}</span><b>${nf(by[k].current)}</b>${delta(by[k])}</div>`)}</div>`
      : html`<div class="muted">No data source yet. Ask the agents to connect one.</div>`}
    ${by.sessions && html`<div class="p-chart"><${Spark} series=${by.sessions.series} w=${360} h=${70} stretch=${true}/></div>`}
    ${steps.length > 1 && html`<div class="p-funnel">${steps.map(([k, label]) => html`<div><span class="p-fbar" style=${`height:${Math.max(3, ((by[k].current || 0) / hi) * 46)}px;background:${p.color}`}></span>
      <b>${nf(by[k].current)}</b><span class="muted">${label}</span></div>`)}</div>`}
  </section>`;
}

function Projects({ p }) {
  const { data, go } = useContext(Ctx);
  const ps = data.projects.filter(x => x.productId === p.id && ["active", "planned", "paused"].includes(x.status))
    .sort((a, b) => (a.status === "active" ? 0 : 1) - (b.status === "active" ? 0 : 1));
  return html`<section class="hbox"><div class="hbox-h">Projects · ${ps.length}<span class="spacer"></span><a class="h-small" href="#/projects">All →</a></div>
    ${ps.length ? ps.map(x => { const h = HEALTH[x.health] || [x.status === "active" ? "Active" : x.status[0].toUpperCase() + x.status.slice(1), "h-none"];
      return html`<button class="linkbtn p-proj" onClick=${() => go({ view: "projects", id: x.id })}>
        <span class=${"p-health " + h[1]}>${h[0]}</span><span class="p-proj-t">${x.name}</span>
        ${x.target ? html`<span class="muted">${nf(x.latest ? x.latest.value : 0)} / ${nf(x.target)}</span>` : null}</button>`; })
      : html`<div class="muted">No projects yet.</div>`}
  </section>`;
}

export function ProductView() {
  const { data, route } = useContext(Ctx);
  const ov = useOverview();
  const p = data.products.find(x => x.id === route.id);
  if (!p) return html`<div class="page"><div class="muted">No product "${route.id}".</div></div>`;
  const po = ov && ov.products[p.id];
  const g = goalPace(p, po && po.goal);
  return html`<div class="page home">
    <header class="h-head">
      <div class="p-title"><${Dot} color=${p.color}/><h1>${p.name}</h1>${p.tagline && html`<span class="muted p-tag">${p.tagline}</span>`}</div>
      <span class="spacer"></span>
      ${p.url && html`<a class="btn" href=${p.url} target="_blank" rel="noopener noreferrer">${p.url.replace(/^https?:\/\//, "")} ↗</a>`}
      <a class="btn" href=${"#/settings/" + p.id} title="Product settings"><${Icon} name="gear" size=${14}/></a>
    </header>
    <section class="hbox p-goal">
      ${g ? html`<div class="row"><b>Goal: ${nf(g.target)} ${g.label.toLowerCase()}${p.goal && p.goal.due ? ` by ${new Date(p.goal.due + "T00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" })}` : ""}</b>
          <span class="spacer"></span>${g.onPace !== null && html`<span class=${"p-health " + (g.onPace ? "h-ok" : "h-risk")}>${g.onPace ? "On pace" : "Behind"}</span>`}</div>
        <div class=${"h-bar big" + (g.onPace === false ? " warn" : "")}><i style=${`width:${Math.max(1.5, g.pct * 100)}%`}></i></div>
        <div class="muted">${nf(g.cur)} so far${g.daysLeft !== null ? ` · ${g.daysLeft} days left` : ""}${g.perWeek ? ` · need about ${nf(Math.ceil(g.perWeek * 10) / 10)} a week` : ""}</div>`
      : html`<div class="row"><b>No goal yet</b><span class="spacer"></span><a class="btn" href=${"#/settings/" + p.id}>Set a goal</a></div>
        <div class="muted">A goal lets the agents pick the work that moves it.</div>`}
    </section>
    <div class="h-cols">
      <div><${Numbers} p=${p} m=${po && po.metrics}/><${Projects} p=${p}/></div>
      <div class="h-side"><${NeedsYou} productId=${p.id} title=${`On you for ${p.name}`}/><${WorkingNow} productId=${p.id}/><${Started} productId=${p.id}/><${PlanToday} productId=${p.id}/>
        <${Shipped} productId=${p.id} since=${24 * 7} title="Shipped this week"/></div>
    </div>
  </div>`;
}
