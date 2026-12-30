/* ---------- Inbox search box and item links, on the page (f9) ----------
   The matching is in inbox-find.js. Search looks in every tab and product (Waiting on me, snoozed, Delegated,
   Worker queue, Decisions); a result opens Focus on the item (focusLink). An item's link is <page>/i/<id>: the server
   sends the owner back here with ?open=<id> and refuses anyone else. Functions and var only: render() calls these
   before this file has run. */
var FIND;  // {q}: what is typed in the search box; unset until the first keystroke
function findQ(){return FIND?FIND.q:""}
function linkIcon(){return '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M6.5 9.5l3-3M7 4.5l1.2-1.2a2.6 2.6 0 0 1 3.7 3.7L10.7 8.2M9 11.5l-1.2 1.2a2.6 2.6 0 0 1-3.7-3.7L5.3 7.8"/></svg>'}
function findOn(){return dlOwner()&&!dlViewer()}  // links and search are the owner's
function itemUrl(id){return new URL("i/"+id,location.origin+location.pathname).href}
function idChip(id,html){
  return `<button type="button" class="idc" data-copy-link="${esc(id)}" aria-label="Copy the link to ${esc(id)}" ${T("Copy the link to "+id)}><span>${html||esc(id)}</span>${linkIcon()}</button>`;
}
function copyItemLink(id){
  const u=itemUrl(id),done=()=>toast("Link copied: "+u),fallback=()=>{
    const t=document.createElement("textarea");t.value=u;t.style.position="fixed";t.style.opacity="0";document.body.appendChild(t);t.select();
    let ok=false;try{ok=document.execCommand("copy")}catch(_){}
    t.remove();ok?done():toast("Could not copy. The link is "+u,false,true);
  };
  if(navigator.clipboard&&isSecureContext)navigator.clipboard.writeText(u).then(done,fallback);else fallback();
}
// the prototype an item is about: its context links /prototypes/<id>/v<N>
function findProto(l){  // the prototype the item's chip links (plRefs), so search finds what the row shows
  const r=plRefs(l).find(x=>x.kind==="ok"||x.kind==="old");
  return r?{name:r.p.feature||r.id,v:r.asked}:null;
}
// every item the owner can look up: the page's items, then the answered ones only the decision log still holds
function findPool(){
  const out=[],seen=new Set(),pname=id=>proj(id)?.name||id,prodOf=id=>{const p=proj(id);return DATA.products[p?.product]?.name||p?.product||""};
  for(const l of DATA.levers){
    seen.add(l.id);
    const tab=answers[l.id]?"history":inboxTabOf(l.id),st=tab==="history"?"done":tab==="waiting"?(snzAsleep(l)?"snz":"wait"):"sent",pr=findProto(l);
    out.push({id:l.id,title:l.title,short:l.short,project:pname(l.project),prod:prodOf(l.project),proto:pr?pr.name:"",v:pr?.v,st,tab,kind:l.kind,at:l.at,l});
  }
  for(const r of DATA.log||[]){
    if(!r.item||seen.has(r.item))continue;
    seen.add(r.item);
    out.push({id:r.item,title:r.text,short:"",project:pname(r.project),prod:prodOf(r.project),proto:"",st:"done",tab:"history",at:r.at,choice:r.choice});
  }
  return out;
}
function findBadge(x){
  const l=x.l;
  if(x.st==="snz")return `<span class="badge snz">Snoozed until ${esc(snzBackAt(l.snooze.until))}</span>`;
  if(x.st==="sent")return `<span class="badge">Sent to ${esc(dlName(l.delegation.to))}</span>`;
  if(x.st==="done")return `<span class="badge done">Answered${x.choice?": "+esc(x.choice):""}</span>`;
  return "";
}
function findRow(hit,q){
  const x=hit.item,k=hit.kind;
  return `<div class="ib ${x.st==="done"?"done":""}" data-id="${esc(x.id)}"><div class="ib-top">
    <button class="ib-row" type="button" data-find-open="${esc(x.id)}">${leverIcon(x.st==="done"?"applied":x.st==="snz"?"snoozed":x.kind||"action")}<span style="min-width:0"><span class="t">${k==="title"?findMark(x.title,q,esc):esc(x.title)}</span>${x.proto?`<span class="find-proto">Prototype <span>${k==="prototype"?findMark(x.proto,q,esc):esc(x.proto)}</span> v${x.v}</span>`:""}<br><span class="s">${x.prod?esc(x.prod)+" · ":""}${k==="project"?findMark(x.project,q,esc):esc(x.project)}${x.short?" · "+esc(x.short):""} ${findBadge(x)}</span><span class="find-why">Matched <b>${findKindName(k)}</b> · in ${{waiting:"Waiting on me",delegated:"Delegated",queue:"Worker queue",history:"Decisions"}[x.tab]}</span></span><span class="when">${ago(x.at)}</span></button>
    ${idChip(x.id,k==="id"?findMark(x.id,q,esc):"")}</div></div>`;
}
function findBox(){
  return `<div class="ib-find" role="search"><svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="7" cy="7" r="4.8"/><path d="M10.6 10.6 14 14"/></svg>
    <input id="ibFind" type="search" autocomplete="off" spellcheck="false" value="${esc(findQ())}" placeholder="Search an id (a3702), a title, a prototype or a project" aria-label="Search the inbox by item id, title, prototype name or project name">
    ${findQ()?`<button type="button" class="btn sm clr" data-find-clear>Clear <span class="kbd">Esc</span></button>`:`<span class="keyh kbd" aria-hidden="true">#</span>`}</div>`;
}
function findResults(){
  const q=findQuery(findQ()),r=findItems(findPool(),findQ()),shown=esc(findQ().trim());
  if(!r.length)return `<div class="find-none" role="status"><b>No item matches “${shown}”.</b><span>Search looks at item ids (a3702 or just 3702), titles, prototype names and project names, in every tab.</span><button type="button" class="btn sm" data-find-clear>Clear the search</button></div>`;
  return `<div class="find-h" role="status"><b>${r.length} match${r.length>1?"es":""}</b> for “${shown}” in every tab and product. <span class="enter"><span class="kbd">↵</span> opens the first.</span></div>${r.map(h=>findRow(h,q)).join("")}`;
}
// set the query and show it in Today > Waiting on me, with the caret in the box
function findSet(q){
  FIND={q};
  const want=hrefOf("all","inbox","waiting");
  if(location.hash!==want)location.hash=want;else render();
  setTimeout(()=>{const i=$("#ibFind");if(i){i.focus();i.setSelectionRange(i.value.length,i.value.length)}});
}
document.addEventListener("input",e=>{if(e.target.id==="ibFind"){FIND={q:e.target.value};renderPreservingDraft()}});
document.addEventListener("keydown",e=>{
  if(focusOn()||e.altKey||e.metaKey||e.ctrlKey)return;
  if(e.target.id==="ibFind"){
    if(e.key==="Escape"){e.preventDefault();e.stopPropagation();if(findQ()){FIND={q:""};renderPreservingDraft()}else e.target.blur()}
    else if(e.key==="Enter"){e.preventDefault();const r=findItems(findPool(),findQ());if(r.length)focusLink(r[0].item.id,"search");else if(findQuery(findQ()))toast("No match to open.")}
    return;
  }
  if(e.key==="#"&&!/TEXTAREA|INPUT|SELECT/.test(e.target.tagName||"")&&$("#ibFind")){e.preventDefault();$("#ibFind").focus()}
},true);
document.addEventListener("click",e=>{
  const c=e.target.closest("[data-copy-link]");
  if(c){e.preventDefault();e.stopPropagation();copyItemLink(c.dataset.copyLink);return}
  const o=e.target.closest("[data-find-open]");
  if(o){e.preventDefault();focusLink(o.dataset.findOpen,"search");return}
  if(e.target.closest("[data-find-clear]")){e.preventDefault();FIND={q:""};renderPreservingDraft();$("#ibFind")?.focus()}
},true);
/* /i/<id> came back as ?open=<id>: drop it from the address (a reload must not open it again), then open Focus once
   the roles are known (Focus needs them to tell what waits on whom) */
(function(){
  const sp=new URLSearchParams(location.search),id=sp.get("open");
  if(!id)return;
  sp.delete("open");
  try{history.replaceState(null,"",location.pathname+(sp.size?"?"+sp:"")+location.hash)}catch(_){}
  let tries=0;
  (function go(){
    if(tmWanted()&&!TM.data&&!TM.err&&tries++<100)return setTimeout(go,100);
    if(!findOn())return toast("Links to inbox items open only for the owner.",false,true);
    focusLink(id,"link");
  })();
})();
