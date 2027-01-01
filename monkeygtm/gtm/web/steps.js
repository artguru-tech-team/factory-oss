// "Your move" tasks: a checklist the owner can tick, a blocker banner, and what to send back.
// Format agents write (CLAUDE.md):
//   ## To do (~5 min)
//   - [ ] Step one, with the exact URL
//   - [ ] Step two
//   ## Blocked by
//   ACM-6 (merge PR #1)
//   ## When done
//   Comment "submitted" here.
//   ## Details
//   Why, heads-up, context.
import { useContext, useState } from "./vendor/hooks.module.js";
import { html, api, Md, mdInline } from "./lib.js";
import { Ctx, Icon } from "./components.js";

const STEP = /^\s*(?:[-*]\s+\[( |x|X)\]|\d+[.)]|[-*])\s+(.*)$/;

export function parseOwnerTask(desc) {
  const lines = String(desc || "").replace(/\r/g, "").split("\n");
  const out = { minutes: "", steps: [], stepsNote: [], blocked: [], when: [], details: [] };
  let sec = "details";
  lines.forEach((l, i) => {
    const h = l.match(/^#{1,4}\s+(.*)/);
    if (h) {
      const t = h[1].trim();
      const time = t.match(/\(\s*~?\s*([^),]*\d[^),]*)/);
      if (/^(to ?do|your move|steps)\b/i.test(t)) { sec = "steps"; if (time) out.minutes = time[1].trim(); return; }
      if (/^blocked/i.test(t)) { sec = "blocked"; return; }
      if (/^(when (you're |you are )?(done|finished)|send back|done when)/i.test(t)) { sec = "when"; return; }
      sec = "details"; if (!/^(details|context|why)/i.test(t)) out.details.push(l); return;
    }
    // Legacy inline labels: "**Blocked by:** …", "**Send back:** …"
    const lab = l.match(/^\*\*(Blocked by|Send back|When done):?\*\*:?\s*(.*)/i);
    if (lab) { (/^blocked/i.test(lab[1]) ? out.blocked : out.when).push(lab[2]); return; }
    if (sec === "steps") {
      const m = l.match(STEP);
      if (m) out.steps.push({ text: m[2], done: !!m[1] && m[1] !== " ", line: i });
      else if (l.trim()) out.stepsNote.push(l);
      return;
    }
    if (sec === "blocked") { if (l.trim()) out.blocked.push(l); return; }
    if (sec === "when") { if (l.trim()) out.when.push(l); return; }
    out.details.push(l);
  });
  out.details = out.details.join("\n").trim();
  return out;
}

// Toggle one checklist line and return the new description.
function toggleLine(desc, line, done) {
  const lines = String(desc || "").replace(/\r/g, "").split("\n");
  const m = lines[line].match(STEP);
  if (m) lines[line] = `- [${done ? "x" : " "}] ${m[2]}`;
  return lines.join("\n");
}

const KEY = /\b[A-Z]{2,6}-\d+\b/g;

function Blocker({ text }) {
  const { data, openTask } = useContext(Ctx);
  const keys = [...new Set((text.match(KEY) || []))];
  const tasks = keys.map(k => data.tasks.find(t => t.key === k)).filter(Boolean);
  const clear = tasks.length > 0 && tasks.every(t => t.status === "done");
  return html`<div class=${"todo-block " + (clear ? "ok" : "")}>
    <${Icon} name=${clear ? "check" : "x"} size=${14}/>
    <div><b>${clear ? "Unblocked" : "Wait: do this first"}</b> <span dangerouslySetInnerHTML=${{ __html: mdInline(text) }}></span>
      ${tasks.filter(t => t.status !== "done").map(t => html` <button class="chip accent" onClick=${() => openTask(t.id)}>Open ${t.key}</button>`)}</div>
  </div>`;
}

export function TodoCard({ task }) {
  const { act } = useContext(Ctx);
  const p = parseOwnerTask(task.description);
  const [busy, setBusy] = useState(false);
  const doneN = p.steps.filter(s => s.done).length;
  const toggle = async s => {
    if (busy) return;
    setBusy(true);
    try { await act(() => api(`/api/tasks/${task.id}`, { method: "PATCH", body: { description: toggleLine(task.description, s.line, !s.done) } })); }
    finally { setBusy(false); }
  };
  return html`<section class="todo" aria-label="Your to do">
    <header class="todo-head">
      <span class="todo-label">Your to do</span>
      ${p.minutes && html`<span class="todo-meta">${p.minutes.replace(/^~/, "")}</span>`}
      ${p.steps.length ? html`<span class="todo-meta">${doneN}/${p.steps.length} done</span>` : null}
    </header>
    ${p.blocked.length ? html`<${Blocker} text=${p.blocked.join(" ")}/>` : null}
    ${p.steps.length ? html`<ol class="todo-steps">${p.steps.map((s, i) => html`<li class=${s.done ? "done" : ""}>
        <label><input type="checkbox" checked=${s.done} disabled=${busy} onChange=${() => toggle(s)}/>
          <span class="todo-n">${i + 1}</span>
          <span class="todo-text" dangerouslySetInnerHTML=${{ __html: mdInline(s.text) }}></span></label>
      </li>`)}</ol>`
      : html`<div class="muted" style="padding:4px 2px">No checklist on this task. Read the details below, or ask the agent to break it into steps.</div>`}
    ${p.stepsNote.length ? html`<${Md} text=${p.stepsNote.join("\n")} class="todo-note"/>` : null}
    ${p.when.length ? html`<div class="todo-when"><${Icon} name="check" size=${14}/><div><b>When you're done:</b> <span dangerouslySetInnerHTML=${{ __html: mdInline(p.when.join(" ")) }}></span></div></div>` : null}
  </section>`;
}

export function TodoDetails({ task, open = false }) {
  const p = parseOwnerTask(task.description);
  if (!p.details) return null;
  return html`<details class="todo-details" open=${open}><summary>Details and context</summary><${Md} text=${p.details} class="body-md"/></details>`;
}
