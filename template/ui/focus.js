/* ---------- Inbox Focus mode: one waiting item at a time, full width, keys first ----------
   The queue order and its words are in focus-order.js. Answering and snoozing go through the Inbox's own requests
   (ibPostAnswer, snzSave), so roles, held asks and the snooze rules are the Inbox's. Functions and var only:
   the first render() calls these before this file has run. A click on an open Inbox row opens Focus on that item first (FOCUS.pin). */
var FOCUS={sig:null,opener:null,open:false,prod:"all",pin:null,skipped:[],skips:[],total:0,sel:null,cur:null,card:null,ro:false,busy:false,snz:false,n:{answered:0,snoozed:0},from:null,solo:null};
var INBOX_ERR=false;  // the last refresh of the open items failed
function focusOn(){return Boolean(FOCUS&&FOCUS.open)}
function focusCur(){return FOCUS.card}

// "ok", or why Focus cannot open: nothing waits, the roles are still loading, or a load failed
function focusState(prod){
  if(INBOX_ERR||TM.err)return "error";
  if(tmWanted()&&!TM.data)return "loading";
  return openLevers(prod).length?"ok":"empty";
}
function focusTip(st){
  return {ok:"Answer what waits on you one item at a time, the item that unblocks the most first.",empty:"Nothing waits on you.",loading:"The inbox is still loading.",error:"The inbox could not be loaded. Retry first."}[st];
}
function focusButton(prod){
  const st=focusState(prod);
  return `<button type="button" class="btn focus-btn" data-focus-open ${st==="ok"?"":"disabled"} ${T(focusTip(st))}>Focus</button>`;
}
function focusBanner(){
  if(!(INBOX_ERR||TM.err))return "";
  return `<div class="banner stop focus-err" role="alert">Could not load the inbox${TM.err?`: ${esc(TM.err)}`:""}. What you see may be out of date. <button type="button" class="btn sm" data-focus-retry>Retry</button></div>`;
}
function focusRetry(){
  INBOX_ERR=false;
  if(TM.err)teamLoad();
  pollInbox();
  renderPreservingDraft();
}
function focusSetErr(v){
  if(INBOX_ERR===v)return;
  INBOX_ERR=v;
  renderPreservingDraft();
  if(focusOn())focusDraw();
}

// when a snooze comes back, in the browser's time zone
function snzBackAt(until){return focusLocalAt(until)}

// an item opened from a link or a search goes first even when it is snoozed or sent to someone (f9)
function focusQueue(){
  let q=focusOrder(openLevers(FOCUS.prod),FOCUS.skipped);
  const x=FOCUS.pin&&!q.some(l=>l.id===FOCUS.pin)&&DATA.levers.find(l=>l.id===FOCUS.pin&&!answers[l.id]);
  if(x)q=[x].concat(q);
  return focusPin(q,FOCUS.pin);
}
// true when Focus opened. id: an Inbox row clicked, shown first; the rest keep their ranked order
function focusOpen(id){
  const prod=prodOK(route.product)?route.product:"all";
  if(focusState(prod)!=="ok")return false;
  const open=openLevers(prod);
  if(id&&!open.some(l=>l.id===id))return false;
  focusReset({opener:id||null,prod,pin:id||null});
  FOCUS.total=open.length;
  focusShow();
  return true;
}
// a fresh Focus session; o: what differs from the defaults
function focusReset(o){Object.assign(FOCUS,{sig:null,opener:null,open:true,prod:"all",pin:null,skipped:[],skips:[],sel:null,cur:null,card:null,busy:false,snz:false,n:{answered:0,snoozed:0},from:null,solo:null},o)}
// a picked option or a note in the card that is not saved yet
function focusDraft(){return focusOn()&&Boolean(FOCUS.card)&&!FOCUS.ro&&(FOCUS.sel!=null||Boolean($("#fcNote")?.value.trim()))}
// inline: an unsaved answer in an Inbox row, which counts too. FOCUS.busy: "save" or "snooze" until the reply, with the card locked
function focusLeaveOk(inline){
  if(!inline&&FOCUS.busy==="snooze")return true;  // Snooze has already asked
  return !(inline||focusDraft())||confirm(!inline&&FOCUS.busy?"Your answer is still being saved. Leave anyway?":"Discard your unsaved answer?");
}
function focusShow(){
  document.body.classList.add("focus-on");
  $(".app").inert=true;$("#bottombar").inert=true;
  $("#focus").hidden=false;
  focusDraw();
}
function focusClose(){
  FOCUS.open=false;FOCUS.snz=false;FOCUS.sig=null;
  document.body.classList.remove("focus-on");
  $(".app").inert=false;$("#bottombar").inert=false;
  $("#focus").hidden=true;$("#focus").innerHTML="";$("#focusSnz").hidden=true;$("#focusSnz").innerHTML="";
  renderPreservingDraft();  // a half-typed Inbox answer stays
  // back to the search box or the row Focus was opened from, else to the Focus button
  (FOCUS.from==="search"&&$("#ibFind")||FOCUS.opener&&$(`#main [data-focus-row="${CSS.escape(FOCUS.opener)}"]`)||$("#main [data-focus-open]"))?.focus();
}
// id: the item on screen, whose link Copy link (L) copies
function focusHead(left,total,id){
  const done=total?Math.round((total-left)/total*100):100;
  return `<div class="fc-head"><span class="fc-left">${left?`${left} of ${total} left`:"Focus"}</span><span class="fc-bar" aria-hidden="true"><i style="width:${done}%"></i></span>${id?`<button class="btn" type="button" data-copy-link="${esc(id)}" aria-label="Copy the link to ${esc(id)}">${linkIcon()}<span class="lnk-l">Copy link</span> <kbd>L</kbd></button>`:""}<button class="btn" type="button" data-fa="exit">Exit <kbd>Esc</kbd></button></div>`;
}
/* what the person has in the card, to put back after a redraw: scroll, note with its caret, message, and what has focus */
function focusKeep(){
  const f=$("#focus"),b=f.querySelector(".fc-body"),n=$("#fcNote"),a=document.activeElement,m=$("#fcMsg");
  const k=a&&f.contains(a)?(a.id?"#"+a.id:a.dataset.fa?`[data-fa="${a.dataset.fa}"]${a.dataset.k!=null?`[data-k="${a.dataset.k}"]`:""}`:null):null;
  return {top:b?b.scrollTop:0,note:n?n.value:"",s:n?n.selectionStart:0,e:n?n.selectionEnd:0,d:n?n.selectionDirection:"none",nt:n?n.scrollTop:0,msg:m?m.textContent:"",k};
}
function focusPut(keep,same){
  const f=$("#focus"),b=f.querySelector(".fc-body"),n=$("#fcNote");
  if(b)b.scrollTop=same?keep.top:0;
  if(!same)return;
  if(n&&keep.note)n.value=keep.note;
  const t=keep.k&&f.querySelector(keep.k);
  if(t)t.focus({preventScroll:true});
  if(n&&keep.note){n.setSelectionRange(keep.s,keep.e,keep.d);n.scrollTop=keep.nt}
  if(keep.msg)focusErr(keep.msg);
  if(b)b.scrollTop=keep.top;  // focus() can move it
}
function focusDraw(){
  if(!FOCUS.open)return;
  if(FOCUS.solo)return focusSoloDraw();
  const q=focusQueue(),f=$("#focus");
  if(!q.length){
    FOCUS.card=null;FOCUS.cur=null;
    const sn=DATA.levers.filter(l=>snzAsleep(l)&&tmMine(l)&&(FOCUS.prod==="all"||proj(l.project).product===FOCUS.prod)).sort(snzSoonest);
    const html=`${focusHead(0,0)}<div class="fc-body"><div class="fc-clear"><h2>Inbox clear</h2><p class="fog" style="margin:0">Nothing is waiting on you right now.</p>
      <div class="fc-tallies"><div><b data-n="answered">${FOCUS.n.answered}</b><span>answered</span></div><div><b data-n="snoozed">${FOCUS.n.snoozed}</b><span>snoozed</span></div><div><b data-n="skipped">${FOCUS.skips.length}</b><span>skipped</span></div></div>
      <p class="fog" style="margin:0" id="fcNextBack">${sn.length?`Next snoozed item returns <b>${esc(snzBackAt(sn[0].snooze.until))}</b> (${esc(sn[0].title)}).`:"Nothing is snoozed, so nothing is coming back."}</p>
      <button class="btn primary" type="button" data-fa="exit">Back to inbox <kbd>Esc</kbd></button></div></div>`;
    if(FOCUS.sig===html)return;
    FOCUS.sig=html;f.innerHTML=html;
    f.querySelector(".btn.primary")?.focus();
    return;
  }
  const l=q[0],same=FOCUS.cur===l.id;
  if(!same){FOCUS.cur=l.id;FOCUS.sel=null}
  FOCUS.card=l;
  const ro=dlViewer()||Boolean(tmWhyNot(l));  // a viewer, or an item this login may not answer: read only, as in the Inbox
  FOCUS.ro=ro;
  const p=proj(l.project),prod=DATA.products[p?.product]?.name||p?.product||"",left=q.length;
  FOCUS.total=Math.max(FOCUS.total,left);
  const snzWhy=ro?"":snzWhyNot(l);
  const opts=l.options.map(([v,t],k)=>`<button type="button" class="fc-opt" role="radio" aria-checked="${FOCUS.sel===k}" data-fa="pick" data-k="${k}">${k<4?`<kbd>${k+1}</kbd>`:`<span class="fc-nokey"></span>`}<span class="lbl">${esc(t)}</span>${v===l.reco?`<span class="badge rec">Recommended</span>`:""}</button>`).join("");
  const t3=focusT3(l);
  const due=focusDueText(l,new Date()),soon=l.due&&focusDueAt(l)-Date.now()<2*864e5;
  // the card as a string; the poll and window focus redraw it every few seconds, and an unchanged card is left alone
  const html=`${focusHead(left,FOCUS.total,findOn()?l.id:null)}
   <div class="fc-body"><article class="fc-card%SWAP%" data-id="${esc(l.id)}" tabindex="-1">
    <div class="fc-chips"><span class="badge unb" ${T(focusUnbTip(l))}>Unblocks: ${esc(focusUnbText(l.unblocks))}</span><span class="badge ${soon?"due":""}" ${T("The soonest due day of an unfinished phase of its project.")}>${esc(due)}</span><span class="badge">${esc(prod)}${p?" · "+esc(p.name):""}</span><span class="badge mono">${esc(l.id)}</span>${snzAsleep(l)?`<span class="badge snz">Snoozed until ${esc(snzBackAt(l.snooze.until))}</span>`:""}${dlActive(l)?`<span class="badge">Sent to ${esc(dlName(l.delegation.to))}</span>`:""}</div>
    <div class="fc-first" id="fcFirst">${FOCUS.pin===l.id&&FOCUS.from?`<b>Opened from ${FOCUS.from==="search"?"search":"a link"}.</b> ${focusLinkWhy(l)}`:`<b>Why this is first.</b> ${esc(FOCUS.pin===l.id?"You opened this one from the Inbox. The rest follow, most blocked first.":focusWhy(l,q.slice(1),FOCUS.skipped,new Date()))}`}</div>
    <h2>${esc(l.title)}</h2>
    ${l.short?`<p class="fc-q">${esc(l.short)}</p>`:""}
    ${plBoxes(l)}<div class="fc-ctx">${dlBanner(l)}<p style="margin:0">${renderContext(l.context)}</p></div>
    ${l.why?`<p class="fc-agent">${esc(l.why)}${l.from?` <span class="mono">· ${esc(l.from)}</span>`:""}</p>`:""}
    ${ro?`<p class="fc-ro" role="note">${esc(tmWhyNot(l)||"You are a viewer: you can read this item. The owner or a member answers it.")}</p>`
      :`<div class="fc-opts" role="radiogroup" aria-label="Options">${opts}</div>
    <textarea id="fcNote" placeholder="Anything the agent should know (optional)" aria-label="Optional note" ${FOCUS.busy?"readonly":""}></textarea>`}
    <div class="fc-msg" id="fcMsg" role="alert"></div>
   </article></div>
   <div class="fc-foot"><div class="fc-acts">
    ${ro?"":`<button class="btn" type="button" data-fa="snooze" ${snzWhy?`disabled ${T(snzWhy)}`:""}>Snooze <kbd>S</kbd></button>`}
    <button class="btn" type="button" data-fa="next">Next <kbd>N</kbd></button>
    ${t3}
    ${ro?"":`<button class="btn primary" type="button" data-fa="answer" ${FOCUS.busy?"disabled":""}>${FOCUS.busy?FOCUS.busy==="snooze"?"Snoozing…":"Saving…":`Answer <kbd>↵</kbd>`}</button>`}</div>
    <div class="fc-hints" aria-hidden="true">${ro?"":`<span><kbd>1</kbd>-<kbd>${Math.min(4,l.options.length)}</kbd> pick</span><span><kbd>Enter</kbd> answer</span><span><kbd>S</kbd> snooze</span>`}<span><kbd>N</kbd> next, to the end</span>${t3?`<span><kbd>T</kbd> open in T3</span>`:""}${findOn()?`<span><kbd>L</kbd> copy link</span>`:""}<span><kbd>Esc</kbd> exit</span></div></div>`;
  if(same&&FOCUS.sig===html)return;
  FOCUS.sig=html;
  const keep=same?focusKeep():null;
  f.innerHTML=html.replace("%SWAP%",()=>same?"":" swap");
  if(same)focusPut(keep,true);
  else{focusPut(null,false);f.querySelector(".fc-card").focus({preventScroll:true})}
}
// Open in T3 for the item in Focus: the Inbox row's address (t3ThreadUrl) in a new tab. Without an open session it stays,
// greyed, with the reason; without T3 (DATA.t3 null) there is nothing, as on Inbox rows
function focusT3(l){
  if(!DATA.t3||dlViewer()&&dlHolds(l))return "";
  const note=!l.thread?"No T3 session yet":(DATA.t3.closed||[]).includes(l.thread)?"Session closed in T3":"",inner=`${ICON_EXT}Open in T3 <kbd>T</kbd>`;
  return `<span class="fc-t3">${note
    ?`<span class="btn dis" id="fcT3" role="link" aria-disabled="true" aria-describedby="fcT3note">${inner}</span><span class="note" id="fcT3note">${note}</span>`
    :`<a class="btn" id="fcT3" href="${esc(t3ThreadUrl(l.thread))}" target="_blank" rel="noopener noreferrer" aria-label="Open in T3: session of ${esc(l.id)}">${inner}</a>`}</span>`;
}
function focusT3Open(){
  const b=$("#fcT3");if(!b)return;
  if(b.tagName==="A")b.click();
  else focusErr(`${$("#fcT3note").textContent}: there is nothing to open in T3 for this item.`);
}
function focusErr(m){const e=$("#fcMsg");if(e)e.textContent=m}
function focusPick(k){
  const l=focusCur();if(!l||FOCUS.ro||FOCUS.busy||k>=l.options.length)return;
  FOCUS.sel=k;document.activeElement?.blur?.();
  $("#focus").querySelectorAll(".fc-opt").forEach((b,x)=>b.setAttribute("aria-checked",x===k));
  focusErr("");
}
function focusAnswer(){
  const l=focusCur();if(!l||FOCUS.ro||FOCUS.busy||FOCUS.snz)return;
  const why=tmWhyNot(l);
  if(why)return focusErr(why);
  if(FOCUS.sel==null)return focusErr(`Pick an option first: press 1 to ${Math.min(4,l.options.length)}.`);
  const [choice,label]=l.options[FOCUS.sel],note=$("#fcNote").value;
  // the reply can come after Focus was closed, or opened on another item: it must leave that item alone
  const n=FOCUS.n,mine=()=>FOCUS.n===n,left=()=>{if(FOCUS.cur===l.id)FOCUS.cur=null},
    done=()=>{if(mine())FOCUS.busy=false},
    fail=(m,more="")=>{focusDraw();if(focusOn()&&mine()&&FOCUS.cur===l.id)focusErr(m+more);else toast(`${l.title}: ${m}`,false,true)};
  focusErr("");FOCUS.busy="save";focusDraw();
  ibPostAnswer(l.id,choice,note).then(({r,b})=>{
    done();
    if(r.status===403&&!b.refused&&!b.error?.includes("key")){signedOut=true;return fail("Signed out: your login expired, so answers cannot be saved. Reload the page to sign in again.")}
    if(r.status===409){  // answered or closed elsewhere: it leaves the queue
      DATA.levers=DATA.levers.filter(x=>x.id!==l.id);left();toast(closedMsg(b));focusDraw();return;
    }
    if(!r.ok)return fail(`Not saved: ${b.error||"the server answered "+r.status}.`," Your answer is still here; try again.");
    ibAnswerSaved(l.id,choice,b);
    n.answered++;left();
    toast("Answered: "+label);
    focusDraw();
  },()=>{done();fail("Not saved: the server did not answer."," Your answer is still here; try again.")});
}
function focusNext(){
  const l=focusCur();if(!l||FOCUS.busy||FOCUS.snz||!focusLeaveOk())return;
  const alone=focusQueue().length===1;
  if(FOCUS.pin===l.id)FOCUS.pin=null;
  if(!levOpen(l)){  // an item opened from a link or search that is not in the queue (snoozed, sent, applied, routed): it leaves
    FOCUS.cur=null;FOCUS.total=Math.max(0,FOCUS.total-1);toast("Skipped. It is not in your queue, so it leaves Focus.");focusDraw();return;
  }
  FOCUS.skipped=FOCUS.skipped.filter(x=>x!==l.id).concat(l.id);
  if(!FOCUS.skips.includes(l.id))FOCUS.skips.push(l.id);
  FOCUS.cur=null;
  toast(alone?"Skipped. It is the only one left.":"Moved to the end of the queue.");
  focusDraw();
}
function focusSnoozeOptions(){
  const t=focusSnoozeTimes(new Date());
  return [["1 h",t.hour],["Tonight",t.tonight],["Tomorrow",t.tomorrow],["Next week",t.nextWeek]].filter(o=>o[1]).map(([n,u])=>[n,u,focusLocalAt(u)]);  // no Tonight from 21:00
}
function focusSnoozeOpen(){
  const l=focusCur();if(!l||FOCUS.ro||FOCUS.busy||FOCUS.snz)return;
  const why=snzWhyNot(l);
  if(why)return focusErr(why);
  FOCUS.snz=true;
  const s=$("#focusSnz");
  s.innerHTML=`<div class="fc-sheet"><h3>Snooze until</h3>${focusSnoozeOptions().map(([n,,when],k)=>`<button type="button" class="fc-opt" data-fa="snz" data-k="${k}"><kbd>${k+1}</kbd><span class="lbl">${n}</span><span class="when">${esc(when)}</span></button>`).join("")}<button class="btn" type="button" data-fa="snzx">Cancel <kbd>Esc</kbd></button></div>`;
  s.hidden=false;s.querySelector(".fc-opt").focus();
}
function focusSnoozeClose(){
  FOCUS.snz=false;$("#focusSnz").hidden=true;$("#focusSnz").innerHTML="";
  $("#focus [data-fa=snooze]")?.focus({preventScroll:true});
}
function focusSnooze(k){
  const l=focusCur(),o=focusSnoozeOptions()[k];if(!l||!o||!focusLeaveOk())return;
  focusSnoozeClose();
  const n=FOCUS.n,done=()=>{if(FOCUS.n===n)FOCUS.busy=false};
  focusErr("");FOCUS.busy="snooze";focusDraw();
  snzSave(l.id,{until:o[1]},b=>{
    done();n.snoozed++;
    if(FOCUS.n!==n&&FOCUS.cur===l.id&&focusDraft())FOCUS.pin=l.id;  // opened again with a new draft: it stays
    else{
      if(FOCUS.cur===l.id)FOCUS.cur=null;  // it may be on another item by now
      if(FOCUS.pin===l.id)FOCUS.pin=null;  // else focusQueue puts the snoozed item back in front
    }
    toast("Snoozed until "+snzBackAt(b.snooze.until));
    focusDraw();
  },msg=>{done();focusDraw();if(focusOn()&&FOCUS.cur===l.id)focusErr(msg);else toast(`${l.title}: ${msg}`,false,true)});
}

document.addEventListener("click",e=>{
  const o=e.target.closest("[data-focus-open]");
  if(o){focusOpen();return}
  if(e.target.closest("[data-focus-retry]")){focusRetry();return}
  const row=e.target.closest("[data-focus-row]");
  // a half-typed inline answer, or a Focus that cannot open: the row expands inline as before, through its chevron
  if(row){if(dirty||!focusOpen(row.dataset.focusRow))row.closest(".ib")?.querySelector(".ib-exp")?.click();return}
  const b=e.target.closest("[data-fa]");if(!b||!focusOn())return;
  const a=b.dataset.fa;
  if(a==="pick")focusPick(+b.dataset.k);
  else if(a==="answer")focusAnswer();
  else if(a==="next")focusNext();
  else if(a==="snooze")focusSnoozeOpen();
  else if(a==="snz")focusSnooze(+b.dataset.k);
  else if(a==="snzx")focusSnoozeClose();
  else if(a==="exit"){if(focusLeaveOk())focusClose()}
  else if(a==="rest"){FOCUS.solo=null;FOCUS.pin=null;FOCUS.from=null;FOCUS.cur=null;FOCUS.total=openLevers(FOCUS.prod).length;focusDraw()}
  else if(a==="decisions"){const id=FOCUS.solo.id;focusClose();openInboxItem(id)}
  else if(a==="find"){const d=b.dataset.q;focusClose();findSet(d)}
});
// capture phase on window: while Focus is open the page's own keys (j/k, s, 1-4, N, /) must not reach it
// Tab stays inside the overlay, or inside the snooze sheet while it is open
function focusTrap(e){
  const root=FOCUS.snz?$("#focusSnz"):$("#focus"),
    tabs=[...root.querySelectorAll("button:not([disabled]),textarea,[href]")].filter(x=>x.offsetParent!==null||x===document.activeElement);
  if(!tabs.length)return;
  const first=tabs[0],last=tabs[tabs.length-1],a=document.activeElement;
  if(!root.contains(a)||a===root.querySelector(".fc-card")){e.preventDefault();(e.shiftKey?last:first).focus();return}
  if(e.shiftKey&&a===first){e.preventDefault();last.focus()}
  else if(!e.shiftKey&&a===last){e.preventDefault();first.focus()}
}
addEventListener("keydown",e=>{
  if(!focusOn()||e.altKey)return;
  if(e.key==="Tab"){focusTrap(e);return}
  const k=e.key,typing=/TEXTAREA|INPUT|SELECT/.test(e.target.tagName||"");
  e.stopPropagation();
  if(FOCUS.snz){
    if(k==="Escape"){e.preventDefault();focusSnoozeClose()}
    else if(/^[1-4]$/.test(k)){e.preventDefault();focusSnooze(+k-1)}
    return;
  }
  if(k==="Escape"){e.preventDefault();if(typing)e.target.blur();else if(focusLeaveOk())focusClose();return}
  if((k==="l"||k==="L")&&!typing&&!e.metaKey&&!e.ctrlKey){const c=$("#focus [data-copy-link]");if(c){e.preventDefault();copyItemLink(c.dataset.copyLink)}return}
  if((e.metaKey||e.ctrlKey)&&k==="Enter"){e.preventDefault();focusAnswer();return}
  if(e.metaKey||e.ctrlKey||typing||!FOCUS.card)return;
  if(/^[1-4]$/.test(k)){e.preventDefault();focusPick(+k-1)}
  else if(k==="Enter"&&!/^(BUTTON|A)$/.test(e.target.tagName)){e.preventDefault();focusAnswer()}
  else if(k==="s"||k==="S"){e.preventDefault();focusSnoozeOpen()}
  else if(k==="n"||k==="N"){e.preventDefault();focusNext()}
  else if(k==="t"||k==="T"){e.preventDefault();focusT3Open()}
},true);

/* ---------- Focus on one item from a link (/i/<id>) or a search result (f9) ----------
   An open item goes first in the queue, also when snoozed or sent on; an answered one shows a read-only card
   (GET api/inbox/item when the page no longer holds it); an unknown id says so and opens nothing. */
function focusLinkWhy(l){
  if(snzAsleep(l))return `It was snoozed until ${esc(snzBackAt(l.snooze.until))}; answering it now ends the snooze.`;
  const d=dlActive(l);
  if(d)return `You sent it to ${esc(dlName(d.to))} (back ${esc(dlStamp(Date.parse(d.sentAt)+d.timeoutH*36e5))} UTC). Answering it yourself takes it back.`;
  return "The rest of the queue follows in its usual order.";
}
function focusLink(id,from){
  id=String(id).toLowerCase();
  const l=DATA.levers.find(x=>x.id===id),a=answers[id];
  focusReset({from});
  FOCUS.total=openLevers("all").length;
  if(l&&!a){FOCUS.pin=id;if(!levOpen(l))FOCUS.total++}
  else if(l){const o=l.options.find(x=>x[0]===a.choice);FOCUS.solo={id,kind:"answered",item:{...l,answer:{choice:o?o[1]:a.choice||a.note||"resolved",note:a.note||"",at:a.at,by:answerBy(a),who:a.by?.name}}}}
  else{
    FOCUS.solo={id,kind:"loading"};
    fetch("api/inbox/item?id="+encodeURIComponent(id)+(K?"&k="+encodeURIComponent(K):""))
      .then(r=>r.json().catch(()=>({})).then(b=>{
        if(!FOCUS.open||FOCUS.solo?.id!==id)return;  // exited, or another item opened meanwhile
        FOCUS.solo=r.status===404?{id,kind:"missing"}:r.ok&&b.state==="answered"?{id,kind:"answered",item:b}
          :{id,kind:"error",msg:r.ok?"It was added after this page was built. Reload the page to answer it.":b.error||"the server answered "+r.status};
        FOCUS.sig=null;focusDraw();
      }),()=>{if(FOCUS.open&&FOCUS.solo?.id===id){FOCUS.solo={id,kind:"error",msg:"the server did not answer"};FOCUS.sig=null;focusDraw()}});
  }
  focusShow();
}
function focusSoloDraw(){
  const s=FOCUS.solo,f=$("#focus"),n=openLevers(FOCUS.prod).length;
  const rest=n?`<button class="btn primary" type="button" data-fa="rest">Focus on what waits (${n})</button>`:`<button class="btn primary" type="button" data-fa="exit">Back to inbox <kbd>Esc</kbd></button>`;
  let html;
  if(s.kind==="answered"){
    const l=s.item,p=proj(l.project),prod=DATA.products[p?.product]?.name||p?.product||"",an=l.answer;
    const others=(l.options||[]).map(o=>o[1]).filter(t=>t!==an.choice);
    const who={you:"You answered",default:"The agent's default",closed:"Closed by the factory"}[an.by]||esc(an.who||"Someone")+" answered";
    html=`${focusHead(0,0,l.id)}<div class="fc-body"><article class="fc-card" tabindex="-1" data-id="${esc(l.id)}">
      <div class="fc-chips"><span class="badge">Answered</span><span class="badge">${esc(prod)}${p?" · "+esc(p.name):""}</span><span class="badge mono">${esc(l.id)}</span></div>
      <div class="fc-first"><b>Opened from ${FOCUS.from==="search"?"search":"a link"}.</b> This item is already answered, so it is not in the queue and nothing here can change it.</div>
      <h2>${esc(l.title)}</h2>${l.short?`<p class="fc-q">${esc(l.short)}</p>`:""}
      <div class="fc-done"><span><b>${who}${an.at?" "+esc(focusLocalAt(an.at)):""}:</b> ${esc(an.choice)}</span>${an.note&&an.note!==an.choice?`<span>Note: “${esc(an.note)}”</span>`:""}${others.length?`<span class="fog">Other options were: ${others.map(esc).join(", ")}.</span>`:""}</div>
     </article></div>
     <div class="fc-foot"><div class="fc-acts"><button class="btn" type="button" data-fa="decisions">Open in Decisions</button>${rest}</div></div>`;
  }else if(s.kind==="loading"){
    html=`${focusHead(0,0,null)}<div class="fc-body"><div class="fc-clear" role="status"><h2>Opening ${esc(s.id)}…</h2></div></div>`;
  }else{
    const digits=s.id.replace(/^[a-z]/,"");
    html=`${focusHead(0,0,null)}<div class="fc-body"><div class="fc-clear" role="alert">${s.kind==="missing"
      ?`<h2>No inbox item ${esc(s.id)}</h2><p class="fog" style="margin:0">The id may have a typo, or the item was removed. Nothing was opened.</p>`
      :`<h2>Could not open ${esc(s.id)}</h2><p class="fog" style="margin:0">${esc(s.msg)}.</p>`}
      <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center"><button class="btn" type="button" data-fa="find" data-q="${esc(digits)}">Search the inbox for ${esc(digits)}</button>${rest}</div></div></div>`;
  }
  if(FOCUS.sig===html)return;
  FOCUS.sig=html;FOCUS.card=null;FOCUS.cur=null;f.innerHTML=html;
  (f.querySelector(".fc-card")||f.querySelector(".fc-clear .btn.primary")||f.querySelector(".fc-clear .btn"))?.focus({preventScroll:true});
}
