/* ---------- Inbox Focus mode: the order of the queue and the words about it ----------
   Pure functions, no page globals: tests/test_focus.py loads this file alone in node.
   An item is a lever of the page: its `unblocks` {agents, projects, prs} and `due` (a day, or null) come from
   build.focus_data. Functions only: the first render() calls them before this file has run. */
function focusScore(l){const u=l.unblocks||{};return (u.agents|0)+(u.projects|0)+(u.prs|0)}
// the end of its UTC day; no deadline is Infinity, so it sorts last
function focusDueAt(l){const t=l.due?Date.parse(l.due+"T23:59:59Z"):NaN;return isNaN(t)?Infinity:t}
function focusCmp(a,b){return a<b?-1:a>b?1:0}
/* levers: the open items. skipped: ids sent to the end with N, oldest skip first.
   Most blocked first, then the sooner deadline, then the one asked first; skipped items follow in skip order. */
function focusOrder(levers,skipped){
  const sk=skipped||[];
  const fresh=levers.filter(l=>!sk.includes(l.id))
    .sort((a,b)=>focusCmp(focusScore(b),focusScore(a))||focusCmp(focusDueAt(a),focusDueAt(b))||focusCmp(String(a.at),String(b.at)));
  return fresh.concat(sk.map(id=>levers.find(l=>l.id===id)).filter(Boolean));
}
function focusPlural(n,w){return n+" "+w+(n===1?"":"s")}
function focusUnbText(u){
  u=u||{};
  const p=[];
  if(u.agents)p.push(focusPlural(u.agents,"agent"));
  if(u.projects)p.push(focusPlural(u.projects,"project"));
  if(u.prs)p.push(focusPlural(u.prs,"PR"));
  return p.length?p.join(", "):"nothing yet";
}
// "Due today", "Due in 3 d", "Overdue by 2 d", or "No deadline"; now is a Date
function focusDueText(l,now){
  if(!l.due)return "No deadline";
  const d=Math.round((Date.parse(l.due+"T00:00:00Z")-Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate()))/864e5);
  return d<0?"Overdue by "+(-d)+" d":d===0?"Due today":"Due in "+d+" d";
}
/* the "why this is first" line for the first item of the queue; rest is the queue behind it, skipped is the ids sent to the end */
function focusWhy(first,rest,skipped,now){
  const sk=skipped||[],n=focusScore(first),nx=rest[0];
  if(sk.includes(first.id))return "Skipped earlier. It went to the end of the queue and is back because everything else is handled.";
  if(!nx)return "Last one. Nothing else is waiting on you.";
  if(n===0)return "Nothing is blocked on these. They are ordered by deadline, then by how long they have waited.";
  if(sk.includes(nx.id))return "Most blocked first. It unblocks "+focusUnbText(first.unblocks)+"; the rest were skipped.";
  const m=focusScore(nx);
  if(n>m)return "Most blocked first. It unblocks "+focusUnbText(first.unblocks)+", the next item unblocks "+m+".";
  if(first.due&&!nx.due)return "Tie on "+n+", this one has a deadline. "+focusDueText(first,now)+"; the next has none.";
  if(first.due&&focusDueAt(first)<focusDueAt(nx))return "Tie on "+n+", due sooner. "+focusDueText(first,now)+", the next: "+focusDueText(nx,now).toLowerCase()+".";
  return "Tie on "+n+", and no deadline tells them apart. It has waited longer.";
}
// "1 h" and "tonight" as UTC timestamps (the server takes those within 14 days); tomorrow and next week are days, see snzPresets
function focusSnoozeTimes(now){
  const iso=t=>new Date(Math.floor(t/1e3)*1e3).toISOString().replace(".000Z","Z"),H=36e5;
  let tonight=Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate(),18);
  if(tonight-now.getTime()<H)tonight=Math.ceil((now.getTime()+3*H)/H)*H; // it is already evening: three hours from now, on the hour
  return {hour:iso(now.getTime()+H),tonight:iso(tonight)};
}
