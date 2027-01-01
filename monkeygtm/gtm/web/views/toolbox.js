// Toolbox: the skills, MCP servers, plugins and services the agents work with, why they're there, and the proof
// they were used (every task comment, run step and log line that names one). Read-only.
import { useCallback, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago } from "../lib.js";
import { Icon, Avatar } from "../components.js";

const KIND = { job: "Job", skill: "Skill", mcp: "MCP", plugin: "Plugin", service: "Service", tool: "Tool" };
const FILTERS = [["all", "All"], ["skills", "Skills"], ["mcp", "MCP & plugins"], ["services", "Services"]];

function Uses({ u }) {
  const [open, setOpen] = useState(false);
  if (!u.count) return html`<span class="tb-use none">Not used yet</span>`;
  return html`<span class="tb-use-w">
    <button class="tb-use" aria-expanded=${open} onClick=${() => setOpen(!open)}>Used ${u.count}× · ${ago(u.last)}<${Icon} name=${open ? "chevron-up" : "chevron-down"} size=${12}/></button>
    ${open && html`<ul class="tb-refs">${u.refs.map(r => html`<li>
      <span class="tb-ref-h">${r.task ? html`<a href=${"#/toolbox?task=" + r.task}>${r.where}</a>` : html`<b>${r.where}</b>`}
        ${r.who ? html`<span class="muted"> · ${r.who}</span>` : ""}<span class="muted"> · ${ago(r.at)}</span></span>
      <span class="tb-ref-t">${r.text}</span></li>`)}
      ${u.count > u.refs.length ? html`<li class="muted">+ ${u.count - u.refs.length} older</li>` : null}</ul>`}
  </span>`;
}

function Row({ i }) {
  return html`<li class="tb-row">
    <div class="tb-row-h"><code class="tb-name">${i.name}</code><span class=${"tb-kind k-" + i.kind}>${KIND[i.kind] || i.kind}</span>
      ${i.scope ? html`<span class="muted tb-small">${i.scope}</span>` : null}${i.version ? html`<span class="muted tb-small">v${i.version}</span>` : null}
      <span class="tb-sp"></span><${Uses} u=${i.usage}/></div>
    ${i.desc ? html`<p class="tb-desc">${i.desc}</p>` : null}
    ${i.story ? html`<p class="tb-story">${i.added ? html`<b>${i.added}</b> · ` : ""}${i.story}${i.link ? html` <a href=${i.link}>Open →</a>` : ""}</p>` : null}
    ${i.wiredIn && i.wiredIn.length ? html`<p class="tb-wired">Named in ${i.wiredIn.map((w, n) => html`${n ? ", " : ""}<span class="mono">${w}</span>`)}</p>` : null}
  </li>`;
}

function Pack({ p, skills }) {
  const [more, setMore] = useState(false);
  const by = Object.fromEntries(skills.map(s => [s.id, s]));
  const members = p.members.map(id => by[id] || { id, usage: { count: 0 }, wiredIn: [] })
    .sort((a, b) => (b.usage.count - a.usage.count) || ((b.wiredIn.length ? 1 : 0) - (a.wiredIn.length ? 1 : 0)));
  const lead = p.lead && by[p.lead];
  return html`<article class="card tb-pack">
    <div class="tb-pack-h"><div><h3>${p.name}</h3>
      <p class="muted">${p.members.length} skills · <b>${p.used} used</b> · ${p.wired} wired into the jobs${p.added ? ` · added ${p.added}` : ""}</p></div>
      ${p.source && p.source.startsWith("http") ? html`<a class="btn sm" href=${p.source} target="_blank" rel="noopener noreferrer">Source ↗</a>` : null}</div>
    ${p.story ? html`<div class="tb-what"><b>What was done with it</b><p>${p.story}</p></div>` : null}
    ${p.rules && p.rules.length ? html`<ul class="tb-rules">${p.rules.map(r => html`<li><${Icon} name="check" size=${12}/>${r}</li>`)}</ul>` : null}
    <div class="tb-chips">${members.slice(0, more ? 99 : 14).map(m => html`<span class=${"tb-chip" + (m.usage.count ? " used" : m.wiredIn.length ? " wired" : "")}
        title=${(m.desc || "") + (m.usage.count ? `\nUsed ${m.usage.count}×` : m.wiredIn.length ? "\nWired in, not used yet" : "\nInstalled, not wired in")}>
        ${m.id}${m.usage.count ? html`<i>${m.usage.count}</i>` : null}</span>`)}
      ${members.length > 14 ? html`<button class="linkbtn" onClick=${() => setMore(!more)}>${more ? "Less" : `+ ${members.length - 14} more`}</button>` : null}</div>
    ${p.used ? html`<details class="tb-det"><summary>Where it was used</summary><ul class="tb-list">${members.filter(m => m.usage.count).map(m => html`<${Row} key=${m.id} i=${m}/>`)}</ul></details>` : null}
    ${lead ? html`<p class="tb-wired">Every use starts with <code>${lead.id}</code> (used ${lead.usage.count}×).</p>` : null}
  </article>`;
}

function JobCard({ j }) {
  return html`<article class="card tb-job">
    <div class="tb-job-h"><code>${j.id}</code><span class="tb-av">${j.agents.map(a => html`<${Avatar} who=${a} size=${20}/>`)}</span></div>
    <p class="tb-desc">${j.desc}</p>
    <div class="tb-job-f">${j.uses.length ? html`<span class="muted">Uses </span>${j.uses.map(u => html`<span class="tb-chip">${u}</span>`)}` : html`<span class="muted">No extra skills</span>`}
      <span class="tb-sp"></span><${Uses} u=${j.usage}/></div>
  </article>`;
}

export function ToolboxView() {
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [f, setF] = useState("all");
  const [q, setQ] = useState("");
  const load = useCallback(force => { setBusy(true); return api("/api/toolbox" + (force ? "?refresh=1" : "")).then(x => { setD(x); setErr(""); }).catch(e => setErr(e.message)).finally(() => setBusy(false)); }, []);
  useEffect(() => { load(false); }, [load]);
  if (!d) return html`<div class="page"><div class=${err ? "banner" : "muted"}>${err || "Looking at the toolbox…"}</div></div>`;

  const ql = q.toLowerCase();
  const hit = i => !ql || `${i.id} ${i.desc || ""} ${i.story || ""}`.toLowerCase().includes(ql);
  const standalone = d.skills.filter(s => !s.pack && hit(s));
  const mcps = [...d.mcps, ...d.plugins];
  const usedMcps = mcps.filter(m => (m.wiredIn.length || m.usage.count || m.story) && hit(m));
  const idleMcps = mcps.filter(m => !(m.wiredIn.length || m.usage.count || m.story));
  const services = d.services.filter(hit);
  const packs = d.packs.filter(p => !ql || p.members.some(m => m.includes(ql)) || p.name.toLowerCase().includes(ql));
  const show = k => f === "all" || f === k;
  const top = [...d.skills, ...mcps, ...d.services].filter(i => i.usage.count).sort((a, b) => b.usage.count - a.usage.count).slice(0, 5);
  const wired = d.skills.filter(s => s.wiredIn.length).length;

  return html`<div class="page tb-page">
    <header class="cn-head">
      <div><h1>Toolbox</h1><p>What the agents work with, why it's there, and <b>proof they used it</b> (every task comment, run step and log line that names it).</p></div>
      <div class="cn-head-a"><button class="btn" disabled=${busy} onClick=${() => load(true)}><${Icon} name="activity" size=${14}/>${busy ? "Checking…" : "Refresh"}</button></div>
    </header>
    <div class="tb-stats">
      <div><b>${d.jobs.length}</b><span>agent jobs</span></div>
      <div><b>${wired}</b><span>skills wired in</span></div>
      <div><b>${usedMcps.length}</b><span>MCP servers & plugins in use</span></div>
      <div><b>${d.services.filter(s => s.usage.count).length}</b><span>services</span></div>
      <div class="tb-top"><span>Most used</span>${top.map(t => html`<span class="tb-chip used">${t.id}<i>${t.usage.count}</i></span>`)}</div>
    </div>
    <div class="tb-filter"><div class="seg" role="group" aria-label="Show">${FILTERS.map(([k, l]) => html`<button aria-pressed=${f === k} onClick=${() => setF(k)}>${l}</button>`)}</div>
      <input class="input" style="max-width:240px" placeholder="Search a skill or tool" value=${q} onInput=${e => setQ(e.target.value)}/></div>

    ${f === "all" && !ql ? html`<h2 class="tb-h">The agents' jobs <span class="muted">(skills in this repo, one per scheduled run)</span></h2>
      <div class="tb-jobs">${d.jobs.map(j => html`<${JobCard} key=${j.id} j=${j}/>`)}</div>` : null}

    ${show("skills") && packs.length ? html`<h2 class="tb-h">Skill packs <span class="muted">(repos you gave, installed and adapted)</span></h2>
      ${packs.map(p => html`<${Pack} key=${p.id} p=${p} skills=${d.skills.concat(d.other.map(o => ({ ...o, usage: { count: 0 }, wiredIn: [] })))}/>`)}` : null}
    ${show("skills") && standalone.length ? html`<h2 class="tb-h">Other skills</h2><ul class="card tb-list">${standalone.map(s => html`<${Row} key=${s.id} i=${s}/>`)}</ul>` : null}
    ${show("mcp") && usedMcps.length ? html`<h2 class="tb-h">MCP servers & plugins</h2><ul class="card tb-list">${usedMcps.map(s => html`<${Row} key=${s.kind + s.id} i=${s}/>`)}</ul>` : null}
    ${show("services") && services.length ? html`<h2 class="tb-h">Services & tools <a class="more-h-a" href="#/connections">Accounts →</a></h2><ul class="card tb-list">${services.map(s => html`<${Row} key=${s.id} i=${s}/>`)}</ul>` : null}

    <details class="tb-det tb-idle"><summary>On this PC but not used by MonkeyGTM: ${d.other.filter(o => !o.pack).length} skills, ${idleMcps.length} MCP servers & plugins</summary>
      <p class="muted">Installed for other projects. Agents ignore them until a job or CLAUDE.md names them.</p>
      <div class="tb-chips">${d.other.filter(o => !o.pack).map(o => html`<span class="tb-chip dim" title=${o.desc}>${o.id}</span>`)}</div>
      <div class="tb-chips">${idleMcps.map(m => html`<span class="tb-chip dim" title=${m.kind + (m.scope ? " · " + m.scope : "")}>${m.id}</span>`)}</div>
    </details>
    <p class="muted cn-foot">Adopting something new? Add its story to <code>toolbox.json</code>. Agents: name the skill or tool in your run step or task comment, so it shows here.${d.seoVersion ? ` seo-skills pinned at ${d.seoVersion}.` : ""}</p>
  </div>`;
}
