// Posts: the creative studio. The Designer makes posts every few hours; you score them out of 10 and
// say why, and each product's post switch decides whether finished posts get scheduled by themselves.
import { useCallback, useContext, useEffect, useState } from "../vendor/hooks.module.js";
import { html, api, ago, store } from "../lib.js";
import { Ctx, Dot, Icon } from "../components.js";
import { ChannelsDialog } from "./channels.js";
import { ProductLogo } from "./products.js";

const PLAT = {
  instagram: { label: "Instagram", short: "IG", color: "#d6249f" },
  facebook: { label: "Facebook", short: "FB", color: "#1877f2" },
  tiktok: { label: "TikTok", short: "TT", color: "#111111" },
  x: { label: "X", short: "X", color: "#111111" },
  threads: { label: "Threads", short: "TH", color: "#111111" },
  linkedin: { label: "LinkedIn", short: "IN", color: "#0a66c2" },
};
const RATIO = { feed: "4 / 5", square: "1 / 1", story: "9 / 16", landscape: "1.91 / 1" };
const STATUS = { ready: "To schedule", draft: "Draft", scheduled: "Scheduled", publishing: "Posting…",
  published: "Posted", failed: "Failed", rejected: "Rejected" };
const TABS = [["score", "To score"], ["ready", "To schedule"], ["scheduled", "Scheduled"], ["published", "Posted"], ["all", "All"]];

// The platform never got the file: Cloudflare gave us no working link. The post keeps its slot and tries again by itself.
const noLink = r => r.state === "failed" && (r.error || "").startsWith("no working public link");
const when = iso => {
  if (!iso) return "";
  const d = new Date(iso), today = new Date();
  const day = d.toDateString() === today.toDateString() ? "Today"
    : d.toDateString() === new Date(Date.now() + 864e5).toDateString() ? "Tomorrow"
    : d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  return `${day} ${d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
};
const tone = n => (n >= 8 ? "good" : n >= 6 ? "mid" : "bad");

function PlatPill({ ch, dim }) {
  const p = PLAT[ch.platform] || { short: ch.platform.slice(0, 2).toUpperCase(), color: "#666" };
  return html`<span class=${"po-plat" + (dim || !ch.enabled ? " off" : "")} title=${`${p.label || ch.platform} · ${ch.handle || ch.name} · via ${ch.via}${ch.enabled ? "" : " (off)"}`}>
    <i style=${`background:${p.color}`}>${p.short}</i>${ch.handle || ch.name}</span>`;
}

function Toggle({ on, onChange, label }) {
  return html`<label class="po-toggle" title=${label}>
    <span class=${"switch" + (on ? " on" : "")}><input type="checkbox" checked=${on} aria-label=${label} onChange=${e => onChange(e.target.checked)}/><i></i></span></label>`;
}

function ScoreBar({ post, onScore }) {
  const [hover, setHover] = useState(0);
  const show = hover || post.score || 0;
  return html`<div class="po-score" onMouseLeave=${() => setHover(0)} role="radiogroup" aria-label="Score out of 10">
    ${[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => html`<button type="button" role="radio" aria-checked=${post.score === n}
      class=${"po-s" + (n <= show ? " lit " + tone(show) : "") + (post.score === n ? " picked" : "")}
      onMouseEnter=${() => setHover(n)} onClick=${() => onScore(n)} title=${`${n}/10`}>${n}</button>`)}
  </div>`;
}

function PostCard({ post, i, chans, prod, run, onZoom }) {
  const [note, setNote] = useState(post.feedback || "");
  const [pick, setPick] = useState(post.score || 0);
  const [open, setOpen] = useState(false);
  const dirty = (pick && pick !== post.score) || note !== (post.feedback || "");
  const img = post.media[0];
  const save = () => run(`/api/posts/${post.id}/score`, { score: pick, feedback: note }, `Scored ${post.key} ${pick}/10`);
  const res = Object.values(post.results || {});
  const waits = post.status === "scheduled" && new Date(post.scheduledAt) < Date.now() && res.some(noLink);
  const failed = res.filter(r => r.state === "skipped" || (r.state === "failed" && !(waits && noLink(r))));  // skipped: a broken channel, retried daily
  const links = res.filter(r => r.link);
  return html`<article class=${"po-card st-" + post.status} style=${`--i:${Math.min(i, 12)}`}>
    <button class="po-media" style=${`aspect-ratio:${RATIO[post.format] || "4 / 5"}`} onClick=${() => onZoom(post)} title="Open full size">
      ${img && (img.kind === "video" ? html`<video src=${img.url} muted loop playsinline preload="metadata"></video>`
        : html`<img src=${img.url} alt=${post.title} loading="lazy"/>`)}
      <span class=${"po-badge " + post.status}>${STATUS[post.status] || post.status}</span>
      ${post.kind === "carousel" ? html`<span class="po-count" title="Carousel: open it to swipe">▦ ${post.media.length} slides</span>`
        : post.kind === "reel" ? html`<span class="po-count">▶ Reel</span>` : null}
      ${post.score ? html`<span class=${"po-grade " + tone(post.score)}>${post.score}</span>` : null}
    </button>
    <div class="po-body">
      <div class="po-meta"><${Dot} color=${prod ? prod.color : "#999"}/><span>${prod ? prod.name : post.productId}</span>
        <span class="muted">· ${post.key} · ${ago(post.createdAt)}</span></div>
      <h3 class="po-title">${post.title}</h3>
      ${post.concept && html`<p class="po-concept">${post.concept}</p>`}
      <p class=${"po-cap" + (open ? " open" : "")} onClick=${() => setOpen(o => !o)} title=${open ? "" : "Show the whole caption"}>${post.caption}</p>
      <div class="po-chans">${chans.length ? chans.map(c => html`<${PlatPill} ch=${c}/>`) : html`<span class="muted">No channel yet: download and post by hand</span>`}</div>
      ${post.scheduledAt && post.status === "scheduled" ? html`<div class="po-when"><${Icon} name="calendar" size=${14}/> ${when(post.scheduledAt)}</div>` : null}
      ${waits ? html`<div class="po-when"><${Icon} name="history" size=${14}/> No public link right now (Cloudflare). It keeps trying by itself.</div>` : null}
      ${post.status === "published" ? html`<div class="po-when ok"><${Icon} name="check" size=${14}/> Posted ${post.publishedAt ? ago(post.publishedAt) : ""}
        ${links.map(l => html` <a href=${l.link} target="_blank" rel="noopener noreferrer">${(PLAT[l.platform] || {}).short || l.platform} ↗</a>`)}</div>` : null}
      ${failed.length ? html`<div class="po-err">${failed.map(f => html`<div><b>${(PLAT[f.platform] || {}).label || f.platform}:</b> ${noLink(f) ? "no public link for the file (Cloudflare)" : f.error}</div>`)}</div>` : null}
      <div class="po-rate">
        <div class="po-rate-h"><b>Your score</b>${post.selfScore ? html`<span class="muted">Designer gave it ${post.selfScore}</span>` : null}</div>
        <${ScoreBar} post=${{ ...post, score: pick }} onScore=${setPick}/>
        <textarea class="input po-note" rows="2" placeholder="What works, what doesn't? The Designer reads this before every run."
          value=${note} onInput=${e => setNote(e.target.value)}></textarea>
        ${dirty ? html`<button class="btn primary sm" disabled=${!pick} onClick=${save}>${pick ? `Save ${pick}/10` : "Pick a score"}</button>` : null}
      </div>
      <div class="po-actions">
        ${["ready", "draft", "failed"].includes(post.status) && chans.length ? html`<button class="btn sm primary" onClick=${() => run(`/api/posts/${post.id}/schedule`, {}, `${post.key} scheduled at the next free slot`)}>Schedule</button>` : null}
        ${post.status === "scheduled" ? html`<button class="btn sm" onClick=${() => run(`/api/posts/${post.id}/unschedule`, {}, `${post.key} unscheduled`)}>Unschedule</button>` : null}
        ${img ? html`<a class="btn sm" href=${img.url} download=${`${post.key}${img.url.slice(img.url.lastIndexOf("."))}`}>Download</a>` : null}
        ${!["published", "publishing", "rejected"].includes(post.status) ? html`<button class="btn sm ghost" onClick=${() => run(`/api/posts/${post.id}/reject`, {}, `${post.key} rejected`)}>Reject</button>` : null}
      </div>
    </div>
  </article>`;
}

// Posts per day by kind (owner, 2026-12-01). Saves on each change; "reset" goes back to the default mix.
const KIND_LABEL = { static: "Static", carousel: "Carousel", reel: "Reel" };
export function DailyMix({ pid, cfg, run, compact }) {
  const m = (cfg.mix || {})[pid] || { daily: { static: 0, carousel: 0, reel: 0 } };
  const made = (cfg.madeToday || {})[pid] || {};
  const set = (k, v) => run(`/api/posts/products/${pid}`, { daily: { ...m.daily, [k]: Math.max(0, Math.min(10, v)) } },
    `${KIND_LABEL[k]}: ${Math.max(0, Math.min(10, v))} a day`);
  const total = Object.values(m.daily).reduce((a, b) => a + b, 0);
  return html`<div class=${"po-mix" + (compact ? " compact" : "")}>
    <div class="po-mix-h"><b>${total} a day</b>
      <span class="sub">${m.posting ? `posted at ${(m.slots || []).join(" · ")}` : "made for you to score (not posting yet)"}</span>
      ${m.custom ? html`<button class="btn sm ghost" title="Use the default mix" onClick=${() => run(`/api/posts/products/${pid}`, { daily: {} }, "Back to the default mix")}>Reset</button>` : null}</div>
    <div class="po-mix-row">${["static", "carousel", "reel"].map(k => html`<div class="po-mix-k">
      <span>${KIND_LABEL[k]}<small>${made[k] || 0} made today</small></span>
      <div class="po-step"><button class="btn sm" aria-label=${`Fewer ${k}`} disabled=${!m.daily[k]} onClick=${() => set(k, m.daily[k] - 1)}>−</button>
        <b>${m.daily[k]}</b><button class="btn sm" aria-label=${`More ${k}`} disabled=${m.daily[k] >= 10} onClick=${() => set(k, m.daily[k] + 1)}>+</button></div></div>`)}</div>
  </div>`;
}

// One compact row per product (owner, 2 Dec: the cards were too big and blocky).
function ProductRow({ p, cfg, chans, fb, run, onChannels }) {
  const pc = (cfg.products || {})[p.id] || {};
  const live = chans.filter(c => c.enabled);
  const names = [...new Set(live.map(c => (PLAT[c.platform] || {}).label || c.platform))];
  const avg = (fb.perProduct || {})[p.id];
  const m = (cfg.mix || {})[p.id] || { daily: { static: 0, carousel: 0, reel: 0 } };
  const made = (cfg.madeToday || {})[p.id] || {};
  const total = Object.values(m.daily).reduce((a, b) => a + b, 0);
  const setK = (k, v) => { v = Math.max(0, Math.min(10, v));
    run(`/api/posts/products/${p.id}`, { daily: { ...m.daily, [k]: v } }, `${p.name} · ${KIND_LABEL[k]}: ${v} a day`); };
  const sw = !live.length ? "Connect a channel first" : pc.switch
    ? `On: finished posts go on ${names.join(", ")} at the next free slot (you can still unschedule)`
    : "Off: posts wait for your Schedule button";
  return html`<tr class=${pc.on ? "" : "out"}>
    <td class="pp-name"><span class="pp-n"><${ProductLogo} p=${p} size=${18}/><b>${p.name}</b>
      ${avg ? html`<span class=${"po-avg " + tone(avg.avg)} title=${`Your average score · ${avg.n} scored`}>${avg.avg}</span>` : null}</span></td>
    <td><button class="pp-ch" onClick=${onChannels} title=${chans.length ? "Manage channels" : "Connect channels"}>
      ${chans.length ? chans.map(c => { const pl = PLAT[c.platform] || { short: c.platform.slice(0, 2).toUpperCase(), label: c.platform };
          return html`<i class=${c.enabled ? "" : "off"} title=${`${pl.label} · ${c.handle || c.name}${c.enabled ? "" : " (off)"}`}>${pl.short}</i>`; })
        : html`<span class="pp-add"><${Icon} name="plus" size=${12}/>Connect</span>`}</button></td>
    <td title=${sw}><span class=${live.length ? "" : "pp-dis"}><${Toggle} on=${!!pc.switch} label="Auto-post" onChange=${v => run(`/api/posts/products/${p.id}`, { switch: v },
      v ? `${p.name}: new posts get scheduled by themselves` : `${p.name}: new posts wait for you`)}/></span></td>
    ${["static", "carousel", "reel"].map(k => html`<td class="pp-k" title=${`${made[k] || 0} made today`}>${pc.on ? html`<span class="pp-step">
      <button aria-label=${`Fewer ${k}`} disabled=${!m.daily[k]} onClick=${() => setK(k, m.daily[k] - 1)}>−</button>
      <b class=${m.daily[k] ? "" : "zero"}>${m.daily[k]}</b>
      <button aria-label=${`More ${k}`} disabled=${m.daily[k] >= 10} onClick=${() => setK(k, m.daily[k] + 1)}>+</button></span>
      ${m.daily[k] ? html`<small class=${(made[k] || 0) >= m.daily[k] ? "done" : ""}>${made[k] || 0}/${m.daily[k]}</small>` : null}` : html`<span class="muted">–</span>`}</td>`)}
    <td class="pp-day">${pc.on ? html`<b>${total}</b><span class="muted" title=${m.posting ? `Posted at ${(m.slots || []).join(", ")}` : "Made for you to score (not posting yet)"}>
      ${m.posting ? (m.slots || []).join(" · ") : "to score"}</span>
      ${m.custom ? html`<button class="pp-reset" title="Back to the default mix" onClick=${() => run(`/api/posts/products/${p.id}`, { daily: {} }, "Back to the default mix")}><${Icon} name="history" size=${12}/></button>` : null}` : null}</td>
    <td class="pp-on"><${Toggle} on=${!!pc.on} label="In the posts runs" onChange=${v => run(`/api/posts/products/${p.id}`, { on: v },
      v ? `${p.name} is in the rotation` : `${p.name} left the rotation`)}/></td>
  </tr>`;
}

function ProductTable({ prods, cfg, chansOf, fb, run, setChFor }) {
  return html`<section class="pp-wrap"><table class="pp">
    <thead><tr><th>Product</th><th>Channels</th><th title="Finished posts get scheduled by themselves">Auto-post</th>
      <th>Static</th><th>Carousel</th><th>Reel</th><th>Per day</th><th title="Takes part in the posts runs">In runs</th></tr></thead>
    <tbody>${prods.map(p => html`<${ProductRow} key=${p.id} p=${p} cfg=${cfg} chans=${chansOf(p.id)} fb=${fb} run=${run} onChannels=${() => setChFor(p.id)}/>`)}</tbody>
  </table></section>`;
}

export function PostsView() {
  const { data, act, prodById, flash } = useContext(Ctx);
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState(store("gtm.posts.tab") || "score");
  const [pid, setPid] = useState("");
  const [zoom, setZoom] = useState(null);
  const { route } = useContext(Ctx);
  const [chFor, setChFor] = useState(route.id || null); // #/posts/<product> opens its channels
  const load = useCallback(() => api("/api/posts").then(x => { setS(x); setErr(""); }).catch(e => setErr(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  useEffect(() => {
    const k = e => { if (e.key === "Escape") setZoom(null); };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, []);
  const run = (path, body, msg) => act(() => api(path, { method: "POST", body }), msg).then(load).catch(() => load());
  if (!s) return html`<div class="page"><div class=${err ? "banner" : "muted"}>${err || "Loading posts…"}</div></div>`;

  const cfg = s.config, fb = s.feedback || {}, img = cfg.images || {};
  const chansOf = id => s.channels.filter(c => c.productId === id);
  const prods = data.products.filter(p => (cfg.products[p.id] || {}).on || chansOf(p.id).length);
  const inP = x => !pid || x.productId === pid;
  const all = s.posts.filter(inP);
  const pick = {
    score: all.filter(p => !p.score && !["rejected"].includes(p.status)),
    ready: all.filter(p => ["ready", "draft", "failed"].includes(p.status)),
    scheduled: all.filter(p => ["scheduled", "publishing"].includes(p.status)).sort((a, b) => (a.scheduledAt || "").localeCompare(b.scheduledAt || "")),
    published: all.filter(p => p.status === "published"),
    all: all.filter(p => p.status !== "rejected"),
  };
  const list = pick[tab] || pick.all;
  const running = data.runs.find(r => r.job === "posts" && r.status === "running");
  const lastRun = data.runs.find(r => r.job === "posts");
  const trend = fb.avgRecent && fb.avgBefore ? +(fb.avgRecent - fb.avgBefore).toFixed(1) : null;
  const week = s.posts.filter(p => p.status === "published" && p.publishedAt && Date.now() - new Date(p.publishedAt) < 7 * 864e5).length;
  const imgTone = { ok: "good", limited: "mid", down: "bad" }[img.status] || "";

  return html`<div class="page home posts">
    <header class="po-hero">
      <div class="po-hero-t">
        <h1>Posts</h1>
        <p>Every posting product gets its daily mix (static, carousel, reel), made every ${cfg.every_hours} hours while your PC is on.${" "}<b>Score each one.</b> Your notes are what it reads first next time.</p>
      </div>
      <div class="po-hero-a">
        ${running ? html`<span class="po-live"><span class="live-dot"></span> Designing now${running.step ? `: ${running.step}` : "…"}</span>`
          : html`<button class="btn primary" onClick=${() => run("/api/posts/run", {}, "Designer started: posts land here in ~15 min")}><${Icon} name="bolt" size=${14}/> Make posts now</button>`}
        <label class="po-rot" title="Posts runs every few hours"><input type="checkbox" checked=${!!cfg.enabled}
          onChange=${e => run("/api/posts/settings", { enabled: e.target.checked }, e.target.checked ? "Posts runs on" : "Posts runs paused")}/> every ${cfg.every_hours} h</label>
        <span class="muted po-last">${lastRun ? `Last run ${ago(lastRun.startedAt)}` : "No run yet"}</span>
      </div>
    </header>

    <section class="po-stats">
      <div class="po-stat big"><span class="po-k">Your average</span>
        <span class=${"po-v " + (fb.avgRecent ? tone(fb.avgRecent) : "")}>${fb.avgRecent ?? "–"}<small>/10</small></span>
        <span class="po-k2">${trend === null ? "last 10 scored" : html`<span class=${trend >= 0 ? "up" : "down"}>${trend >= 0 ? "▲" : "▼"} ${Math.abs(trend)}</span> vs the 20 before`}</span></div>
      <button class="po-stat" onClick=${() => setTab("score")}><span class="po-k">To score</span><span class="po-v">${pick.score.length}</span><span class="po-k2">waiting for your grade</span></button>
      <button class="po-stat" onClick=${() => setTab("scheduled")}><span class="po-k">Scheduled</span><span class="po-v">${pick.scheduled.length}</span><span class="po-k2">${pick.scheduled[0] ? `next ${when(pick.scheduled[0].scheduledAt)}` : "nothing queued"}</span></button>
      <button class="po-stat" onClick=${() => setTab("published")}><span class="po-k">Posted</span><span class="po-v">${week}</span><span class="po-k2">in the last 7 days</span></button>
      <div class="po-stat"><span class="po-k">Image model</span><span class=${"po-v sm " + imgTone}>${{ ok: "Working", limited: "Limited", down: "Down", unknown: "Not tried" }[img.status] || img.status}</span>
        <span class="po-k2" title=${img.note}>Antigravity${img.checkedAt ? ` · ${ago(img.checkedAt)}` : ""}${img.note ? ` · ${img.note}` : ""}</span></div>
      ${s.paidImages && s.paidImages.keySet && html`<div class="po-stat" title=${`Gemini key, ${s.paidImages.model} at $${s.paidImages.price}/image. Caps: $${s.paidImages.monthly}/month, $${s.paidImages.daily}/day, ${s.paidImages.perRun} per run. Used only when Antigravity is out.`}>
        <span class="po-k">Paid images</span>
        <span class=${"po-v sm " + (!s.paidImages.enabled ? "" : s.paidImages.month >= s.paidImages.monthly * 0.999 ? "bad" : s.paidImages.month >= s.paidImages.monthly * 0.8 ? "mid" : "good")}>$${s.paidImages.month.toFixed(2)}<small> / $${s.paidImages.monthly}</small></span>
        <span class="po-k2">${s.paidImages.enabled ? `${s.paidImages.imagesMonth} images this month · today $${s.paidImages.today.toFixed(2)} of $${s.paidImages.daily}` : "switched off"}</span></div>`}
    </section>

    <${ProductTable} prods=${prods} cfg=${cfg} chansOf=${chansOf} fb=${fb} run=${run} setChFor=${setChFor}/>
    ${chFor && prodById[chFor] && html`<${ChannelsDialog} product=${prodById[chFor]} linked=${chansOf(chFor)} onChange=${load}
      onClose=${() => { setChFor(null); if (route.id) location.hash = "#/posts"; }}/>`}

    <nav class="po-tabs" aria-label="Filter posts">
      ${TABS.map(([id, label]) => html`<button class=${"po-tab" + (tab === id ? " on" : "")} aria-pressed=${tab === id}
        onClick=${() => { setTab(id); store("gtm.posts.tab", id); }}>${label}<span>${pick[id].length}</span></button>`)}
      <span class="spacer"></span>
      <select class="input h-select" value=${pid} onChange=${e => setPid(e.target.value)} aria-label="Product">
        <option value="">All products</option>${prods.map(p => html`<option value=${p.id}>${p.name}</option>`)}</select>
    </nav>

    ${list.length ? html`<section class="po-grid">${list.map((p, i) => html`<${PostCard} key=${p.id + ":" + p.updatedAt} post=${p} i=${i}
        chans=${s.channels.filter(c => p.channelIds.includes(c.id))} prod=${prodById[p.productId]} run=${run} onZoom=${setZoom}/>`)}</section>`
      : html`<div class="po-empty"><div class="po-empty-art" aria-hidden="true"><i></i><i></i><i></i></div>
          <b>${tab === "score" ? "Nothing to score right now" : "No posts here yet"}</b>
          <span class="muted">${s.posts.length ? "Try another tab." : "The first posts run starts by itself within 3 hours, or press Make posts now."}</span></div>`}

    ${zoom && html`<div class="po-zoom" onClick=${() => setZoom(null)} role="dialog" aria-label=${zoom.title}>
      ${zoom.media[0].kind === "video" ? html`<video src=${zoom.media[0].url} controls autoplay></video>`
        : zoom.media.length > 1 ? html`<div class="po-slides" onClick=${e => e.stopPropagation()} aria-label="Carousel slides: scroll sideways">
            ${zoom.media.map((m, i) => html`<figure><img src=${m.url} alt=${`${zoom.title}, slide ${i + 1}`}/><figcaption>${i + 1} / ${zoom.media.length}</figcaption></figure>`)}</div>`
        : html`<img src=${zoom.media[0].url} alt=${zoom.title}/>`}
      <div class="po-zoom-cap" onClick=${e => e.stopPropagation()}><b>${zoom.key} · ${zoom.title}</b><p>${zoom.caption}</p>
        <button class="btn sm" onClick=${() => navigator.clipboard.writeText(zoom.caption).then(() => flash("Caption copied"))}>Copy caption</button></div>
    </div>`}
  </div>`;
}
