/* ---------- Projects > Flow: one row per item across the stages (factory/flow.py) ---------- */
var flowUI;  // var with no value: the first render() runs before this line
function flowState(){
  if(flowUI)return flowUI;
  let saved={};
  try{saved=JSON.parse(sessionStorage.getItem("factory.flow"))||{}}catch(_){/* storage blocked: start unfiltered */}
  return flowUI={data:null,err:"",loading:false,kind:saved.kind||"all",wait:!!saved.wait};  // filters outlive the 5-minute reload
}
function flowLoad(){
  const f=flowState();
  if(f.data||f.err||f.loading)return;
  f.loading=true;
  pmFetch("api/flow").then(d=>{f.data=d},e=>{f.err=e.message})
    .finally(()=>{f.loading=false;if(route.view==="flow")renderPreservingDraft()});
}
const flowProd=k=>k?(DATA.products[k]||{}).name||k:"no product";
const flowWhen=at=>at?(at.slice(0,10)===new Date().toISOString().slice(0,10)?"":at.slice(5,10)+" ")+hm(at):"never";
function flowRow(r,stages){
  const cells=stages.map((name,i)=>{
    if(r.type==="bug"&&i<3)return `<td class="flow-st flow-skip" title="A bug skips ${esc(name)}">-</td>`;
    if(i===r.stage){
      const tip=`${name}: ${r.age?r.age+" in this stage":"when it got here is unknown"}${r.limitDays!=null?`, limit ${r.limitDays} days`:""}${r.over?" (over)":""}${r.stuck?". The bug board marks it stuck.":""}`;
      return `<td class="flow-st"><span class="flow-age${r.over?" flow-over":r.stuck?" flow-stuck":""}" ${Tf(tip)} aria-label="${esc(tip)}">${esc(r.stuck?"stuck":r.age||"unknown")}</span></td>`;
    }
    const done=i<r.stage;
    return `<td class="flow-st"><i class="flow-dot${done?"":" flow-todo"}" role="img" aria-label="${esc(name)}: ${done?"passed":"not reached"}"></i></td>`;
  }).join("");
  const href=r.project&&proj(r.project)?cardHref(r.product,r.project):/^https:\/\//.test(r.url||"")?r.url:"";
  const title=href?`<a class="flow-t" href="${esc(href)}"${href[0]==="#"?"":' target="_blank" rel="noopener noreferrer"'}>${esc(r.title)}</a>`:`<span class="flow-t">${esc(r.title)}</span>`;
  return `<tr data-flow-id="${esc(r.id)}"><td ${T("The item, its id and its product.")}><span class="badge${r.type==="bug"?" rb":""}">${r.type}</span> ${title}<div class="flow-id"><span class="mono">${esc(r.id)}</span> · ${esc(flowProd(r.product))}</div></td>${cells}
<td ${T("Who has it: the live session's role, else the product PM, else you.")}><span class="badge${r.owner.kind==="agent"?" issue":" builder"}">${r.owner.kind}</span> ${esc(r.owner.name)}</td>
<td ${T("The next action: your open question on it, else what the product manager or the agent step says.")}>${r.waitsOnYou?'<span class="badge warn">waits on you</span> ':""}<span${r.waitsOnYou?' class="flow-t"':""}>${esc(r.next)}</span></td>
<td><button class="btn sm" type="button" data-ask-kind="${r.project?"project":"item"}" data-ask-id="${esc(r.project||r.id)}" aria-label="Ask about ${esc(r.title)}">Ask</button></td></tr>`;
}
function viewFlow(prod){
  const f=flowState(),d=f.data;
  if(f.err)return `<div class="banner stop" role="alert" style="margin-top:12px"><span>Flow could not be loaded: ${esc(f.err)}</span><button class="btn sm" type="button" data-flow-retry style="margin-left:auto">Retry</button></div>`;
  if(!d)return `<p class="meta-line" role="status">Loading the flow…</p>`;
  const scoped=d.rows.filter(r=>prod==="all"||r.product===prod);
  const typed=scoped.filter(r=>f.kind==="all"||r.type===f.kind);
  const rows=typed.filter(r=>!f.wait||r.waitsOnYou);
  const pill=(on,attr,label)=>`<button type="button" class="pill" aria-current="${on}" ${attr}>${label}</button>`;
  const bar=[["all","All"],["feature","Features"],["bug","Bugs"]].map(([k,l])=>pill(f.kind===k,`data-flow-kind="${k}"`,l)).join("")
    +pill(f.wait,`data-flow-wait ${T("Show only the items that wait on your answer.")}`,`Waiting on me · ${typed.filter(r=>r.waitsOnYou).length}`);
  const warn=d.warnings.length?`<div class="banner warn" role="status"><span><b style="color:var(--paper)">Some sources could not be read, so this list may be incomplete.</b> ${d.warnings.map(esc).join(" · ")}</span></div>`:"";
  return `<div class="flow-bar">${bar}<span class="meta-line" style="margin-left:auto" ${Tf("Items shown, those over their stage limit, and when the stored project and bug data was read.")}>${rows.length} item${rows.length===1?"":"s"} · ${rows.filter(r=>r.over).length} over limit · projects as of ${esc(flowWhen(d.asOf.pm))} · bugs as of ${esc(flowWhen(d.asOf.board))} UTC</span></div>${warn}
<div class="panel flow-box" tabindex="0" role="region" aria-label="Flow table"><table class="flow">
<colgroup><col style="width:200px">${d.stages.map(()=>'<col style="width:60px">').join("")}<col style="width:112px"><col><col style="width:62px"></colgroup>
<thead><tr><th scope="col">Item</th>${d.stages.map(s=>`<th scope="col" class="flow-st" ${T("Stage: "+s+". The age sits in the item's current stage.")}>${esc(s)}</th>`).join("")}<th scope="col">Owner</th><th scope="col">Next action</th><th scope="col"><span class="sr-only">Ask</span></th></tr></thead>
<tbody>${rows.map(r=>flowRow(r,d.stages)).join("")||`<tr><td colspan="${d.stages.length+4}"><div class="empty">${scoped.length?"Nothing matches these filters.":"Nothing is in the flow yet."}</div></td></tr>`}</tbody></table></div>`;
}
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-flow-kind],[data-flow-wait],[data-flow-retry]");
  if(!b)return;
  const f=flowState();
  if(b.dataset.flowKind)f.kind=b.dataset.flowKind;
  else if("flowWait" in b.dataset)f.wait=!f.wait;
  else f.err="";
  try{sessionStorage.setItem("factory.flow",JSON.stringify({kind:f.kind,wait:f.wait}))}catch(_){/* kept in memory only */}
  render();
});
// read again on the next visit
addEventListener("hashchange",()=>{if(flowUI&&route.view!=="flow")Object.assign(flowUI,{data:null,err:""})});
