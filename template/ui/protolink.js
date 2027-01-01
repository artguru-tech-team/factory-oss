/* The prototype an Inbox item mentions: a chip on its line and a box inside it, both linking to the
   prototype's page in the factory. Functions only: the first render() runs before this file's own statements. */
function plHref(prod,id,v){return `#/${prodOK(prod)?prod:"all"}/projects/prototypes/${encodeURIComponent(id)}/v${v}`}
function plListHref(prod,project){return `#/${prodOK(prod)?prod:"all"}/projects/prototypes?project=${encodeURIComponent(project||"")}`}
function plDec(s){try{return decodeURIComponent(s)}catch(_){return s}}  // a hand-edited link must not break routing
function plProd(l){return (proj(l.project)||{}).product||"all"}
/* what an item links to, one entry per prototype it names, in the order the text names them.
   kind: ok | old (a newer version replaced the one asked about) | gone (deleted) | list (no id: the project's prototypes) | err */
function plRxs(protos){  // one id pattern per prototype, built once per protos list: every Inbox render matches every item
  if(plRxs.of!==protos){plRxs.of=protos;plRxs.rx=protos.map(p=>[p,new RegExp(`(?:^|[^\\w-])${pmTalkReEsc(p.id)}(?![\\w-])(?:(?: |/)v(\\d+)\\b)?`)])}
  return plRxs.rx;
}
function plRefs(l){
  const text=`${l.title||""}\n${l.context||""}`,protos=DATA.protos||[];
  const named=[];  // [where in the text, id, version or null]
  const cs=/^(\S+) v(\d+) \S+$/.exec(String(l.case||""));  // "<proto> v<N> <case>" from factory proto cases
  if(cs)named.push([-1,cs[1],Number(cs[2])]);
  for(const id of l.none_of||[])named.push([-1,id,null]);
  if(DATA.protoError)return named.length||/prototype/i.test(text)?[{kind:"err"}]:[];
  for(const [p,rx] of plRxs(protos)){
    const m=rx.exec(text);
    if(m)named.push([m.index,p.id,m[1]?Number(m[1]):null]);
  }
  // an id the list does not hold any more, written the way the factory writes one: "Prototype <id> v<N>" or "(rev <N>)"
  for(const m of text.matchAll(/\b[Pp]rototype\s+([a-z0-9]+(?:-[a-z0-9]+){2,})(?: v(\d+)\b| \(rev \d+\))/g))named.push([m.index,m[1],m[2]?Number(m[2]):null]);
  named.sort((a,b)=>a[0]-b[0]);
  const out=[],seen=new Set();
  for(const [,id,v] of named){
    if(seen.has(id))continue;
    seen.add(id);
    const p=protos.find(x=>x.id===id);
    if(!p||!p.versions||!p.versions.length){out.push({kind:"gone",id,v});continue}
    const latest=protoLatest(p).v,asked=v!=null&&p.versions.some(x=>x.v===v)?v:latest;
    out.push({kind:asked<latest?"old":"ok",id,p,asked,latest,how:"id"});
  }
  if(!out.length&&/prototype/i.test(text)){
    const same=protos.filter(p=>l.project&&p.project===l.project&&p.versions&&p.versions.length);
    if(same.length===1){const p=same[0],v=protoLatest(p).v;out.push({kind:"ok",id:p.id,p,asked:v,latest:v,how:"project"})}
    else out.push({kind:"list",project:l.project||"",count:same.length});
  }
  return out;
}
function plIcon(){return '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2.5" y="2.5" width="11" height="11" rx="2.5" stroke="currentColor" stroke-width="1.4"/><path d="M5 8h6M5 10.5h4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>'}
/* the chip on the line: a link beside the row button, so a click opens the prototype and leaves the row closed */
function plChip(l){
  const rs=plRefs(l);
  if(!rs.length)return "";
  const r=rs[0],from=`data-pl-from="${esc(l.id)}"`,more=rs.length>1?`<span class="badge pl-more" ${T(`${rs.length} prototypes: open the item for all of them.`)}>+${rs.length-1}</span>`:"";
  let c;
  if(r.kind==="err")c=`<span class="pchip err" ${T("The prototype list (protos.json) could not be read.")}>Prototype link unavailable</span>`;
  else if(r.kind==="gone")c=`<span class="pchip gone" ${T(`${r.id} no longer exists.`)}>Prototype deleted</span>`;
  else if(r.kind==="list")c=`<a class="pchip" href="${plListHref(plProd(l),r.project)}" ${from} ${T("No single prototype matched: opens the project's prototypes.")}>${plIcon()}Prototypes${r.project?` · ${esc(r.project)}`:""}</a>`;
  else c=`<a class="pchip ${r.kind==="old"?"old":""}" href="${plHref(r.p.product,r.id,r.asked)}" ${from} ${T(r.kind==="old"?`v${r.asked} was replaced by v${r.latest}.`:r.how==="project"?"Matched by project: the item names no prototype id.":"Open this prototype version in the factory.")}>${plIcon()}Prototype <span class="v">v${r.asked}${r.kind==="old"?" · old":""}</span></a>`;
  return `<span class="pline">${c}${more}</span>`;
}
/* the boxes inside the opened item, one per prototype */
function plBoxes(l){return plRefs(l).map(r=>plBox(r,l)).join("")}
function plBox(r,l){
  const lbl=t=>`<span class="lbl">${t}</span>`,from=`data-pl-from="${esc(l.id)}"`;
  if(r.kind==="err")return `<div class="pbox err">${lbl("Prototype")}<span class="meta">The prototype list could not be read, so this link is missing. The answer below still saves.</span><div class="acts"><button class="btn sm" type="button" data-pl-retry>Retry</button></div></div>`;
  if(r.kind==="gone")return `<div class="pbox gone">${lbl("Prototype")}<div class="hd"><span class="nm mono">${esc(r.id)}${r.v!=null?` v${r.v}`:""}</span><span class="badge">Deleted</span></div><span class="meta">This prototype no longer exists in the factory, so there is nothing to open. Answer the question, or ask the agent for a new version.</span></div>`;
  if(r.kind==="list")return `<div class="pbox">${lbl("Prototype")}<span class="meta">The item mentions a prototype but names none, ${r.project?`and project <span class="mono">${esc(r.project)}</span> has ${r.count} prototypes`:"and it belongs to no project"}.</span><div class="acts"><a class="btn sm" href="${plListHref(plProd(l),r.project)}" ${from}>Open the ${r.project?"project's ":""}prototypes</a></div></div>`;
  const pv=r.p.versions.find(x=>x.v===r.asked)||protoLatest(r.p),prod=(DATA.products[r.p.product]||{}).name||r.p.product||"";
  const old=r.kind==="old"?`<div class="pl-old">This item asked about v${r.asked}. v${r.latest} has replaced it. <a class="btn sm" href="${plHref(r.p.product,r.id,r.latest)}" ${from}>Open v${r.latest} instead</a></div>`:"";
  return `<div class="pbox ${r.kind==="old"?"old":""}">${lbl("Prototype"+(r.how==="project"?" · matched by project":""))}
   <div class="hd"><i class="dot ${protoDot(pv.status)}"></i><span class="nm">${esc(r.p.feature)}</span><span class="mono fog">v${r.asked}</span><span class="badge">${esc(PROTO_LABEL[pv.status]||pv.status||"")}</span></div>
   <span class="meta">${esc(prod)} · <span class="mono">${esc(r.id)}</span>${pv.date?` · posted ${ago(pv.date)} ago`:""}${pv.agent?` by ${esc(pv.agent)}`:""}</span>${old}
   <div class="acts"><a class="btn sm primary" href="${plHref(r.p.product,r.id,r.asked)}" ${from}>Open prototype v${r.asked}</a></div></div>`;
}
/* #/<product>/projects/prototypes/<id>/v<N> opens that version's drawer; ?project=<id> keeps that project's prototypes only.
   Both land on Flow's Prototypes drawer, where the prototype page lives. parse() calls it first. */
function plRoute(){
  const m=location.hash.match(/^#\/([^/?]+)\/projects\/prototypes(?:\/([^/?]+)\/v(\d+)|\?project=([^&]*))$/);
  if(!m)return null;
  protoStatus="all";
  protoSearch="";
  if(m[2]){plGo={id:plDec(m[2]),v:Number(m[3])};plProject=""}
  else plProject=plDec(m[4]);
  return {redirect:hrefOf(prodOK(m[1])?m[1]:"all","projects","prototypes")};
}
/* the list reached from a project link: which project it keeps, and the way to every prototype */
function plProjectBar(){
  if(!plProject)return "";
  return `<div class="pl-back" role="status"><span>Prototypes of project <span class="mono">${esc(plProject)}</span> only</span><button class="btn sm" type="button" data-pl-allp>Show all</button></div>`;
}
/* on the prototype page reached from an item: which item, and the way back to it */
function plBack(){
  if(!plFrom)return "";
  const l=DATA.levers.find(x=>x.id===plFrom);
  return `<div class="pl-back" role="status"><span>Opened from Inbox item <span class="mono">${esc(plFrom)}</span>${l?` · ${esc(l.title)}`:""}</span><button class="btn sm" type="button" data-pl-back>Back to the item</button></div>`;
}
document.addEventListener("click",e=>{
  const a=e.target.closest("a[data-pl-from]");
  if(a){if(e.button||e.ctrlKey||e.metaKey||e.shiftKey)return;if(!navOk()){e.preventDefault();return}plFrom=a.dataset.plFrom;plFromProd=route.product||"all";if(typeof focusOn==="function"&&focusOn())focusClose();return}  // a new tab keeps this one as it is; a link in the Focus card leaves Focus
  if(e.target.closest("[data-pl-back]")){const id=plFrom;plFrom=null;if(!openInboxItem(id,plFromProd))plFrom=id;return}
  if(e.target.closest("[data-pl-allp]")){plProject="";render();return}
  if(e.target.closest("[data-pl-retry]")&&navOk())location.reload();
});
addEventListener("hashchange",()=>{if(!/\/protos$|\/projects\/prototypes\b/.test(location.hash)){plFrom=null;plProject=""}});  // left the prototype page
