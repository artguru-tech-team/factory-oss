/* ---------- Inbox Focus mode: the order of the queue and the words about it ----------
   Pure functions, no page globals: tests/test_focus.py loads this file alone in node.
   An item is a lever of the page: its `unblocks` {agents, projects, prs}, `unblocksNames` of those names and
   `due` (a day, or null) come from build.focus_data. Functions only: the first render() calls them before this file has run. */
function focusScore(l){const u=l.unblocks||{};return (u.agents|0)+(u.projects|0)+(u.prs|0)}
// the end of its UTC day; no deadline is Infinity, so it sorts last
function focusDueAt(l){const t=l.due?Date.parse(l.due+"T23:59:59Z"):NaN;return isNaN(t)?Infinity:t}
function focusCmp(a,b){return a<b?-1:a>b?1:0}
// the queue order of two items: most blocked, then the sooner deadline, then the one asked first
function focusRank(a,b){return focusCmp(focusScore(b),focusScore(a))||focusCmp(focusDueAt(a),focusDueAt(b))||focusCmp(String(a.at),String(b.at))}
/* levers: the open items. skipped: ids sent to the end with N, oldest skip first; skipped items follow in skip order. */
function focusOrder(levers,skipped){
  const sk=skipped||[];
  const fresh=levers.filter(l=>!sk.includes(l.id)).sort(focusRank);
  return fresh.concat(sk.map(id=>levers.find(l=>l.id===id)).filter(Boolean));
}
// a clicked item opens first for this Focus session; the rest keep their ranked order behind it
function focusPin(queue,id){
  const i=id?queue.findIndex(l=>l.id===id):-1;
  return i<=0?queue:[queue[i]].concat(queue.slice(0,i),queue.slice(i+1));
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
// the Unblocks badge's tooltip: the counts and the handles, project names and repo#number PRs behind them
function focusUnbTip(l){
  const u=l&&l.unblocks||{},n=l&&l.unblocksNames||{},p=[];
  const add=(count,word,names)=>{
    if(!count)return;
    const list=(names||[]).filter(Boolean);
    p.push(focusPlural(count,word)+(list.length?" ("+list.join(", ")+")":""));
  };
  add(u.agents|0,"agent",n.agents);
  add(u.projects|0,"project",n.projects);
  add(u.prs|0,"PR",n.prs);
  return p.length?"Waiting on this answer: "+p.join("; ")+".":"Nothing waits on this answer yet.";
}
// "Due today", "Due in 3 d", "Overdue by 2 d", or "No deadline"; now is a Date
function focusDueText(l,now){
  if(!l.due)return "No deadline";
  const d=Math.round((Date.parse(l.due+"T00:00:00Z")-Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate()))/864e5);
  return d<0?"Overdue by "+(-d)+" d":d===0?"Due today":"Due in "+d+" d";
}
/* the "why this is first" line for the first item of the queue; rest is the queue behind it, skipped is the ids sent to the end */
function focusWhy(first,rest,skipped,now){
  const sk=skipped||[],n=focusScore(first),nx=rest.find(x=>!sk.includes(x.id));
  if(sk.includes(first.id))return "Skipped earlier. It went to the end of the queue and is back because everything else is handled.";
  if(!rest.length)return "Last one. Nothing else is waiting on you.";
  // an item you skipped would have come before this one: do not claim this is the most blocked
  if(rest.some(x=>sk.includes(x.id)&&focusRank(x,first)<0))return "Next after the ones you skipped. It unblocks "+focusUnbText(first.unblocks)+".";
  if(n===0)return "Nothing is blocked on these. They are ordered by deadline, then by how long they have waited.";
  if(!nx)return "Most blocked first. It unblocks "+focusUnbText(first.unblocks)+"; the rest were skipped.";
  const m=focusScore(nx);
  if(n>m)return "Most blocked first. It unblocks "+focusUnbText(first.unblocks)+", the next item unblocks "+m+".";
  if(first.due&&!nx.due)return "Tie on "+n+", this one has a deadline. "+focusDueText(first,now)+"; the next has none.";
  if(first.due&&focusDueAt(first)<focusDueAt(nx))return "Tie on "+n+", due sooner. "+focusDueText(first,now)+", the next: "+focusDueText(nx,now).toLowerCase()+".";
  if(first.due)return "Tie on "+n+", same deadline; it has waited longer.";
  return "Tie on "+n+", and no deadline tells them apart. It has waited longer.";
}
// "Thu 12 Nov, 20:00" in the browser's time zone, from a UTC timestamp
function focusLocalAt(iso){
  const d=new Date(iso),D=["Sun","Mon","Tue","Wed","Thu","Fri","Sat"],M=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"],z=n=>String(n).padStart(2,"0");
  return D[d.getDay()]+" "+d.getDate()+" "+M[d.getMonth()]+", "+z(d.getHours())+":"+z(d.getMinutes());
}
/* the snooze times, as UTC timestamps the server takes (within 14 days), from the browser's local clock:
   one hour from now; tonight 20:00 (once 20:00 is under an hour away or past: three hours from now on the hour, at the latest 23:00;
   from 21:00 on tonight is null, the sheet does not offer it); tomorrow 09:00; next week 09:00 seven days ahead */
function focusSnoozeTimes(now){
  const iso=t=>new Date(Math.floor(t/1e3)*1e3).toISOString().replace(".000Z","Z"),H=36e5,y=now.getFullYear(),m=now.getMonth(),d=now.getDate();
  let tonight=new Date(y,m,d,20).getTime();
  if(now.getTime()>=new Date(y,m,d,21).getTime())tonight=null;
  else if(tonight-now.getTime()<H)tonight=Math.min(Math.ceil((now.getTime()+3*H)/H)*H,new Date(y,m,d,23).getTime());
  return {hour:iso(now.getTime()+H),tonight:tonight===null?null:iso(tonight),tomorrow:iso(new Date(y,m,d+1,9).getTime()),nextWeek:iso(new Date(y,m,d+7,9).getTime())};
}
