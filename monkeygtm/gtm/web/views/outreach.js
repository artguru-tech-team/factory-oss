// Outreach: every way the agents reach people, in one place. People (LinkedIn/email pitches, the Connector)
// and Reddit (replies and posts, the Community agent). Opens on the channel that has something waiting for you.
import { useContext } from "../vendor/hooks.module.js";
import { html, store } from "../lib.js";
import { Ctx, Icon } from "../components.js";
import { CrmView } from "./crm.js";
import { RedditView } from "./reddit.js";

export const OUTREACH = [
  { id: "crm", label: "People", sub: "Pitch by LinkedIn or email", icon: "people", count: d => d.crmToReview || 0, agent: "Connector" },
  { id: "reddit", label: "Reddit", sub: "Replies and posts", icon: "reddit", count: d => d.redditToReview || 0, agent: "Community" },
];
export const outreachCount = d => OUTREACH.reduce((a, c) => a + c.count(d), 0);

// Which channel #/outreach opens: the only one with something waiting, else the last one you used.
export function outreachPick(d) {
  const waiting = OUTREACH.filter(c => c.count(d));
  if (waiting.length === 1) return waiting[0].id;
  const last = store("gtm.outreach");
  return OUTREACH.some(c => c.id === last) ? last : "crm";
}

export function OutreachView() {
  const { data, route } = useContext(Ctx);
  const tab = route.view === "reddit" || route.view === "crm" ? route.view : outreachPick(data);
  if (route.view === "outreach") history.replaceState(null, "", "#/" + tab);
  store("gtm.outreach", tab);
  const runs = (data.runs || []).filter(r => r.status === "running");
  return html`<div class="or-wrap">
    <nav class="or-bar" aria-label="Outreach channels">
      <span class="or-title">Outreach</span>
      ${OUTREACH.map(c => {
        const n = c.count(data);
        const live = runs.some(r => r.job === (c.id === "crm" ? "prospects" : "reddit"));
        return html`<a class="or-tab" href=${"#/" + c.id} aria-current=${tab === c.id ? "page" : null}>
          <${Icon} name=${c.icon} size=${15}/><span class="or-l"><b>${c.label}</b><small>${c.sub}</small></span>
          ${live ? html`<span class="live-dot" title=${c.agent + " is working"}></span>` : null}
          ${n ? html`<span class="count" title="Waiting for you">${n}</span>` : null}</a>`;
      })}
      <a class="or-more" href="#/connections" title="Accounts used to post and read">Accounts →</a>
    </nav>
    ${tab === "reddit" ? html`<${RedditView}/>` : html`<${CrmView}/>`}
  </div>`;
}
