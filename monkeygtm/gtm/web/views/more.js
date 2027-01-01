// More: everything that isn't daily. One tap away, out of the way.
import { useContext } from "../vendor/hooks.module.js";
import { html } from "../lib.js";
import { Ctx, Icon, Dot } from "../components.js";

export const MORE = [
  { id: "board", label: "Board", icon: "board", sub: "Every task, by column" },
  { id: "projects", label: "Projects", icon: "project", sub: "Experiments and campaigns" },
  { id: "analytics", label: "Numbers", icon: "chart", sub: "Traffic, search, sales" },
  { id: "team", label: "Team", icon: "agent", sub: "The 5 agents and their runs" },
  { id: "memory", label: "Memory", icon: "memory", sub: "What the agents remember" },
  { id: "briefs", label: "Briefs", icon: "brief", sub: "Daily and weekly reports" },
  { id: "decisions", label: "Past decisions", icon: "decision", sub: "What you chose" },
  { id: "activity", label: "Activity log", icon: "activity", sub: "Everything that happened" },
];

export function MoreView() {
  const { data, product, setProduct } = useContext(Ctx);
  return html`<div class="page more">
    <header class="today-hero"><div><h1>More</h1><p class="today-sub">You rarely need these. Home and Progress cover the day.</p></div></header>
    <div class="more-grid">${MORE.map(m => html`<a class="more-tile" href=${"#/" + m.id}>
      <${Icon} name=${m.icon} size=${20}/><b>${m.label}</b><span class="sub">${m.sub}</span></a>`)}</div>
    <h2 class="more-h">Products <a class="more-h-a" href="#/products">Manage →</a></h2>
    <div class="more-prods">
      <button class=${"chip big" + (product === "all" ? " on" : "")} onClick=${() => setProduct("all")}>All products</button>
      ${data.products.map(p => html`<span class="more-prod">
        <button class=${"chip big" + (product === p.id ? " on" : "")} onClick=${() => setProduct(p.id)}><${Dot} color=${p.color} dim=${p.status === "parked"}/>${p.name}${p.status === "parked" ? " (parked)" : ""}</button>
        <a href=${"#/settings/" + p.id} title=${p.name + " settings"}><${Icon} name="gear" size=${14}/></a></span>`)}
    </div>
    <p class="sub">The product you pick filters Board, Projects, Numbers and the logs.</p>
  </div>`;
}
