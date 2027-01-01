// Chat with the team: one running conversation. Agents answer on their next run (within a minute
// when "wake on reply" is on).
import { useContext, useEffect, useRef, useState } from "../vendor/hooks.module.js";
import { html, api, Md, ago, store } from "../lib.js";
import { Ctx, Icon, Avatar, agentName } from "../components.js";
import { WaitLine } from "../panel.js";
import { Topbar } from "./inbox.js";

const IDEAS = [
  "What should I focus on today?",
  "How is Globex doing this week?",
  "What did the team do since yesterday?",
  "Find 3 Reddit threads where people ask for something like Acme",
];

export const chatUnread = data => {
  const seen = Number(store("gtm.chatSeen") || 0);
  return (data.messages || []).filter(m => m.author !== "owner" && m.id > seen).length;
};

export function ChatView() {
  const { data, act } = useContext(Ctx);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef(null);
  const msgs = data.messages || [];
  const lastId = msgs.length ? msgs[msgs.length - 1].id : 0;
  useEffect(() => { store("gtm.chatSeen", String(lastId)); if (end.current) end.current.scrollIntoView({ block: "end" }); }, [lastId]);
  const canRun = !!data.webhookConfigured;
  const autoWake = canRun && data.schedule && data.schedule.enabled && data.schedule.wake;
  const send = async body => {
    body = (body || "").trim();
    if (!body || busy) return;
    setBusy(true);
    try { await act(() => api("/api/chat", { method: "POST", body: { body } })); setText(""); }
    catch (_) { /* toast */ } finally { setBusy(false); }
  };
  const runNow = () => act(() => api("/api/runs/trigger", { method: "POST", body: { job: "work" } }), "Agent run started");
  const waiting = msgs.length && msgs[msgs.length - 1].author === "owner";
  return html`<${Topbar} title="Chat"><span class="muted" style="font-size:12px">The whole team reads this. The best-placed agent answers.</span><//>
  <div class="content chat-wrap">
    <div class="chat">
      ${!msgs.length && html`<div class="chat-empty">
        <div class="chat-faces">${data.team.map(a => html`<${Avatar} who=${a.id} size=${30}/>`)}</div>
        <div class="empty-title">Ask the team anything</div>
        <div class="muted">Questions, ideas, "do this for me". Agents can read your numbers, tasks and briefs, and they turn requests into tasks.</div>
        <div class="chat-ideas">${IDEAS.map(i => html`<button class="chip" onClick=${() => send(i)}>${i}</button>`)}</div>
      </div>`}
      ${msgs.map(m => m.author === "owner"
        ? html`<div class="msg me"><div class="bubble"><${Md} text=${m.body}/></div><div class="msg-meta">${ago(m.createdAt)}</div></div>`
        : html`<div class="msg them"><${Avatar} who=${m.author} size=${26}/><div><div class="msg-meta"><b>${agentName(data.team, m.author)}</b> · ${ago(m.createdAt)}</div>
            <div class="bubble"><${Md} text=${m.body}/></div></div></div>`)}
      ${waiting ? html`<${WaitLine} autoWake=${autoWake} canRun=${canRun} runNow=${runNow} what="reply"/>` : null}
      <div ref=${end}></div>
    </div>
    <div class="chat-compose">
      <div class="composer">
        <textarea placeholder="Message the team…  (Enter sends, Shift+Enter for a new line)" value=${text} onInput=${e => setText(e.target.value)} aria-label="Message"
          onKeyDown=${e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(text); } }}></textarea>
        <div class="composer-foot"><span>${autoWake ? "An agent answers within a minute or two" : canRun ? "Agents answer on their next run" : "Agents can't start yet: they see this on their next run"}</span>
          <button class="btn primary" disabled=${!text.trim() || busy} onClick=${() => send(text)}><${Icon} name="chat" size=${14}/>Send</button></div>
      </div>
    </div>
  </div>`;
}
