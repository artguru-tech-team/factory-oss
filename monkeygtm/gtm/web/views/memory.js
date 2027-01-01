// Memory: what the team has learned. Agents read it at the start of every run; the owner can teach and correct it.
import { useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago } from "../lib.js";
import { Ctx, Icon, Avatar, Dot, Menu, Empty, agentName } from "../components.js";
import { Topbar } from "./inbox.js";

const KINDS = [
  { id: "pref", label: "Your rules", one: "Rule", hint: "How you want things done. Agents always follow these." },
  { id: "win", label: "What worked", one: "Worked", hint: "Results worth repeating." },
  { id: "flop", label: "What didn't work", one: "Didn't work", hint: "Don't try these again without a new angle." },
  { id: "fact", label: "Facts", one: "Fact", hint: "Things about the products, customers and market." },
];

export function MemoryView() {
  const { data, act, product, prodById } = useContext(Ctx);
  const [rows, setRows] = useState(null);
  const [f, setF] = useState({ productId: product === "all" ? "all" : product, kind: "pref", text: "" });
  const load = () => api(`/api/learnings${product === "all" ? "" : `?productId=${encodeURIComponent(product)}`}`).then(setRows).catch(() => setRows([]));
  useEffect(() => { load(); }, [product, data.learningsCount]);
  useEffect(() => { setF(x => ({ ...x, productId: product === "all" ? "all" : product })); }, [product]);
  const save = async () => {
    if (!f.text.trim()) return;
    try { await act(() => api("/api/learnings", { method: "POST", body: f }), "The team will remember that"); setF(x => ({ ...x, text: "" })); load(); }
    catch (_) { /* toast */ }
  };
  const forget = async r => {
    try { await act(() => api(`/api/learnings/${r.id}/remove`, { method: "POST", body: {} }), "Forgotten"); load(); } catch (_) { /* toast */ }
  };
  const prodItems = [{ value: "all", label: "All products", icon: html`<${Dot} color="var(--text-3)"/>` },
    ...data.products.map(p => ({ value: p.id, label: p.name, icon: html`<${Dot} color=${p.color}/>` }))];
  const kind = KINDS.find(k => k.id === f.kind);
  const fp = prodById[f.productId];
  return html`<${Topbar} title="Memory"/>
  <div class="content"><div class="page">
    <p class="page-sub" style="margin-top:0">What the team has learned. <b>Every agent reads this at the start of every run</b>, so it gets sharper over time. Teach it a rule, or delete anything that's wrong.</p>
    <div class="card teach">
      <div class="card-title">Teach the team</div>
      <div class="teach-row">
        <${Menu} label="Kind" value=${f.kind} items=${KINDS.map(k => ({ value: k.id, label: k.one }))} onSelect=${v => setF(x => ({ ...x, kind: v }))}
          trigger=${html`<${Icon} name="memory" size=${14}/>${kind.one}`}/>
        <${Menu} label="Product" value=${f.productId} items=${prodItems} onSelect=${v => setF(x => ({ ...x, productId: v }))}
          trigger=${html`<${Dot} color=${fp ? fp.color : "var(--text-3)"}/>${fp ? fp.name : "All products"}`}/>
        <input class="input" placeholder=${f.kind === "pref" ? "e.g. Never post in French on Reddit" : "What should the team remember?"} value=${f.text}
          onInput=${e => setF(x => ({ ...x, text: e.target.value }))} onKeyDown=${e => { if (e.key === "Enter") save(); }} aria-label="Learning"/>
        <button class="btn primary" disabled=${!f.text.trim()} onClick=${save}>Remember</button>
      </div>
    </div>
    ${rows === null ? html`<div class="muted">Loading…</div>` : !rows.length ? html`<${Empty} title="Nothing learned yet">Agents add what they learn after experiments and when you correct them.<//>` :
      KINDS.map(k => {
        const items = rows.filter(r => r.kind === k.id);
        if (!items.length) return null;
        return html`<div class="h-section">${k.label}<span class="count">${items.length}</span><span class="muted" style="font-weight:400">${k.hint}</span></div>
          <ul class="mem-list">${items.map(r => {
            const p = prodById[r.productId];
            return html`<li>
              <${Avatar} who=${r.author === "owner" ? "owner" : "agent"} name=${r.author} size=${20}/>
              <div class="mem-body"><div>${r.text}</div>
                <div class="sub">${p ? html`<${Dot} color=${p.color}/> ${p.name}` : "All products"} · ${r.author === "owner" ? "you" : agentName(data.team, r.author)} · ${ago(r.createdAt)}${r.source ? ` · from ${r.source}` : ""}</div></div>
              <button class="btn ghost" title="Forget this" aria-label="Forget" onClick=${() => forget(r)}><${Icon} name="trash" size=${14}/></button>
            </li>`;
          })}</ul>`;
      })}
  </div></div>`;
}
