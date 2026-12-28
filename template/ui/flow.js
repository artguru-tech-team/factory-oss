/* ---------- Pipeline > Flow: one row per item across the stages (factory/flow.py) ---------- */
var flowUI;  // var with no value: the first render() runs before this line
function flowState(){
  if(flowUI)return flowUI;
  let saved={};
  try{saved=JSON.parse(sessionStorage.getItem("factory.flow"))||{}}catch(_){/* storage blocked: start unfiltered */}
  return flowUI={data:null,err:"",loading:false,kind:saved.kind||"all",wait:!!saved.wait};  // filters outlive the 5-minute reload
}
function flowLoad(again){  // resolves to why a refresh of a shown table failed, if it did
  const f=flowState();
  if(!again&&(f.data||f.err||f.loading))return;
  f.loading=true;
  return pmFetch("api/flow").then(d=>{f.data=d;f.err=""},e=>{
    if(f.data)return e.message;  // what is shown stays
    f.err=e.message;
  })
    .finally(()=>{f.loading=false;if(route.view==="flow")renderPreservingDraft()});
}
const flowProd=k=>k?(DATA.products[k]||{}).name||k:"no product";
const flowWhen=at=>at?(at.slice(0,10)===new Date().toISOString().slice(0,10)?"":at.slice(5,10)+" ")+hm(at):"never";
const flowAge=r=>r.stuck?"stuck":r.age||"unknown";
const flowType=r=>`<span class="badge${r.type==="bug"?" rb":""}">${r.type}</span>`;
// a row waits on the owner: an open question on it, or a PR on it that waits on the owner
const flowWaitsAny=r=>r.waitsOnYou||flowPrs(r).some(dqWaits);
const flowWaits=r=>r.waitsOnYou?'<span class="badge warn">waits on you</span> ':"";
function flowRow(r,stages){
  const cells=stages.map((name,i)=>{
    if(r.type==="bug"&&i<3)return `<td class="flow-st flow-skip" title="A bug skips ${esc(name)}">-</td>`;
    if(i===r.stage){
      const tip=`${name}: ${r.age?r.age+" in this stage":"when it got here is unknown"}${r.limitDays!=null?`, limit ${r.limitDays} days`:""}${r.over?" (over)":""}${r.stuck?". The bug board marks it stuck.":""}`;
      const fit=name==="Idea"?`<button type="button" class="linkbtn flow-fit" data-flow-side="fit" aria-label="Fit check for ${esc(r.title)}">Fit check</button>`:"";
      return `<td class="flow-st"><span class="flow-age${r.over?" flow-over":r.stuck?" flow-stuck":""}" ${Tf(tip)} aria-label="${esc(tip)}">${esc(flowAge(r))}</span>${fit}</td>`;
    }
    const done=i<r.stage;
    return `<td class="flow-st"><i class="flow-dot${done?"":" flow-todo"}" role="img" aria-label="${esc(name)}: ${done?"passed":"not reached"}"></i></td>`;
  }).join("");
  return `<tr data-flow-id="${esc(r.id)}" tabindex="0" aria-haspopup="dialog"><td ${T("The item, its id and its product. Open the row for its history and past conversations.")}>${flowType(r)} <span class="flow-t">${esc(r.title)}</span><div class="flow-id"><span class="mono">${esc(r.id)}</span> · ${esc(flowProd(r.product))}</div>${flowTags(r)}</td>${cells}
<td ${T("Who has it: the live session's role, else the product PM, else you.")}><span class="badge${r.owner.kind==="agent"?" issue":" builder"}">${r.owner.kind}</span> ${esc(r.owner.name)}</td>
<td ${T("The next action: your open question on it, else what the product manager or the agent step says.")}>${flowWaits(r)}<span${r.waitsOnYou?' class="flow-t"':""}>${esc(r.next)}</span></td>
<td>${flowAskBtn(r,"Ask")}</td></tr>`;
}
const flowCtx=r=>({kind:r.project?"project":"item",id:r.project||r.id});
const flowAskBtn=(r,label)=>{const c=flowCtx(r);return `<button class="btn sm" type="button" data-ask-kind="${c.kind}" data-ask-id="${esc(c.id)}" aria-label="Ask about ${esc(r.title)}">${label}</button>`};
function viewFlow(prod){
  const f=flowState(),d=f.data;
  const slipped=`<button type="button" class="pill" data-flow-side="sweep" ${T("What the PM sweep found slipping: finished but open, quiet, late, prototypes not marked built.")}>Slipped${DATA.pm&&DATA.pm.findings?` · ${pmOpen().length}`:""}</button>`;
  // the drawers and the PR list do not need the table: they stay reachable when it cannot be read
  if(f.err)return `<div class="flow-bar"><button type="button" class="pill" data-flow-side="idea">Idea</button><button type="button" class="pill" data-flow-side="protos">Prototypes</button>${slipped}</div>${flowOtherPrs([],prod)}<div class="banner stop" role="alert" style="margin-top:12px"><span>Flow could not be loaded: ${esc(f.err)}</span><button class="btn sm" type="button" data-flow-retry style="margin-left:auto">Retry</button></div>`;
  if(!d)return `<p class="meta-line" role="status">Loading the flow…</p>`;
  const scoped=d.rows.filter(r=>prod==="all"||r.product===prod);
  const typed=scoped.filter(r=>f.kind==="all"||r.type===f.kind);
  const rows=typed.filter(r=>!f.wait||flowWaitsAny(r));
  const pill=(on,attr,label)=>`<button type="button" class="pill" aria-current="${on}" ${attr}>${label}</button>`;
  const bar=[["all","All"],["feature","Features"],["bug","Bugs"]].map(([k,l])=>pill(f.kind===k,`data-flow-kind="${k}"`,l)).join("")
    +pill(f.wait,`data-flow-wait ${T("Show only the items that wait on you: an open question, or a PR that needs your OK.")}`,`Waiting on me · ${typed.filter(flowWaitsAny).length}`)
    +slipped;
  const side={Idea:["idea","Open the signals and the fit check."],Prototype:["protos","Open every prototype and its versions."]};
  const head=s=>side[s]?`<th scope="col" class="flow-st"><button type="button" class="flow-hd" data-flow-side="${side[s][0]}" ${T(side[s][1])}>${esc(s)}</button></th>`
    :`<th scope="col" class="flow-st" ${T("Stage: "+s+". The age sits in the item's current stage.")}>${esc(s)}</th>`;
  const warn=d.warnings.length?`<div class="banner warn flow-warn" role="status"><span><b style="color:var(--paper)">Some sources could not be read, so this list may be incomplete.</b> ${d.warnings.map(esc).join(" · ")}</span></div>`:"";
  // with no PM run the table has no project rows: list the projects themselves, as the sprint board did
  const bare=d.asOf.pm?[]:(DATA.projects||[]).filter(p=>p.kind==="build"&&!p.closedAt&&!p.parked&&(prod==="all"||p.product===prod)&&!d.rows.some(r=>r.project===p.id));
  const unplaced=bare.length?`<div class="flow-bare" style="margin:0 0 12px"><h2 style="margin:16px 0 8px">Projects with no stage yet · ${bare.length}</h2><ul style="margin:0;padding-left:18px;font-size:13px;line-height:1.9">${bare.map(p=>`<li><a href="${cardHref(p.product,p.id)}">${esc(p.name)}</a> <span class="fog">· ${esc(flowProd(p.product))}</span></li>`).join("")}</ul></div>`:"";
  return `<div class="flow-bar">${bar}<span class="meta-line" style="margin-left:auto" ${Tf("Items shown, those over their stage limit, and when the stored project and bug data was read.")}>${rows.length} item${rows.length===1?"":"s"} · ${rows.filter(r=>r.over).length} over limit · projects as of ${esc(flowWhen(d.asOf.pm))} · bugs as of ${esc(flowWhen(d.asOf.board))} UTC</span></div>${warn}${unplaced}
<div class="panel flow-box" tabindex="0" role="region" aria-label="Flow table"><table class="flow">
<colgroup><col style="width:200px">${d.stages.map(()=>'<col style="width:60px">').join("")}<col style="width:112px"><col><col style="width:62px"></colgroup>
<thead><tr><th scope="col">Item</th>${d.stages.map(head).join("")}<th scope="col">Owner</th><th scope="col">Next action</th><th scope="col"><span class="sr-only">Ask</span></th></tr></thead>
<tbody>${rows.map(r=>flowRow(r,d.stages)).join("")||`<tr><td colspan="${d.stages.length+4}"><div class="empty">${scoped.length?"Nothing matches these filters.":bare.length?"No stage is known until the product manager has run.":"Nothing is in the flow yet."}</div></td></tr>`}</tbody></table></div>${flowOtherPrs(d.rows,prod)}`;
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

/* ---------- the row drawer: stage, owner, time, the next action, past questions and history ---------- */
var flowItem;  // {id, d, err, busy} while the drawer is open. var: askPageCtx can run before this line does
const flowDlg=$("#flowDrawer");
function flowAskCtx(){
  const r=flowItem&&flowItem.d&&flowDlg.open&&flowItem.d.row;
  return r?flowCtx(r):null;
}
function flowShut(){if(flowDlg.open)flowDlg.close()}
function flowOpen(id){
  flowItem={id,d:null,err:"",busy:false};
  flowDraw();flowDlg.showModal();flowItemLoad();
}
function flowItemLoad(){
  const it=flowItem;
  pmFetch("api/flow/item?id="+encodeURIComponent(it.id)).then(d=>{it.d=d;it.err=""},e=>{it.err=e.message})
    .finally(()=>{it.busy=false;if(it===flowItem)flowDraw()});
}
function flowBody(it){
  const d=it.d,r=d.row,a=d.action,limit=r.limitDays;
  const used=r.over?100:limit&&r.days!=null?Math.min(100,Math.round(r.days/limit*100)):null;
  const href=r.project&&proj(r.project)?cardHref(r.product,r.project):/^https:\/\//.test(r.url||"")?r.url:"";
  const busy=it.busy?"disabled":"";
  const life=((DATA.pm&&DATA.pm.lifecycle)||[]).find(x=>x.id===r.id),prs=flowPrs(r);
  const acts=(a&&a.kind==="validate"?`<button class="btn sm primary" type="button" data-flow-act ${busy}>Validate v${esc(String(a.v))}</button>${a.url?`<a class="btn sm" href="${esc(a.url)}" target="_blank" rel="noopener">Open the prototype ↗</a>`:""}`
    :a&&a.kind==="unstick"?`<button class="btn sm primary" type="button" data-flow-act ${busy}>Unstick</button>`:"")
    +(a&&a.undo?`<button class="btn sm" type="button" data-flow-undo ${busy}>Undo unstick</button>`:"")+(life?pmAgentBtn(life.agent):"")
    +(r.question?`<a class="btn sm" href="${esc(hrefOf("all","inbox","waiting"))}" data-ask-today="${esc(r.question)}">Answer in Today</a>`:"")
    +flowAskBtn(r,"Ask about this")
    +(href?`<a class="btn sm" href="${esc(href)}"${href[0]==="#"?"":' target="_blank" rel="noopener noreferrer"'}>${r.project?"Open the project":"Open the issue ↗"}</a>`:"");
  // no undo exists for a validation: this line is the guard, so it names exactly what the button approves
  const note=!a?"":a.kind==="validate"?`Validate approves the prototype "${a.name}" (${a.proto}), version ${a.v}. There is no undo.`
    :a.kind==="asked"?`Your answer on ${a.item} waits for its agent, so Unstick is not offered yet.`:a.kind==="snoozed"?`Your question ${a.item} is snoozed, so Unstick is not offered until you answer it.`:a.kind==="sent"?`Your question ${a.item} is with someone else, so Unstick is not offered until it is answered or you take it back.`:a.kind==="nudged"?`Unstuck on ${a.at.slice(0,10)}: waiting for the result.`:"Unstick sends the agent this stage needs. It never merges.";
  const fmt=pmTalkContext(),none=t=>`<p class="meta-line">${t}</p>`;
  return `<div class="dw-title">${esc(r.title)}</div>
${d.warnings.length?`<div class="banner warn" role="status"><span>${d.warnings.map(esc).join(" · ")}</span></div>`:""}
<dl class="flow-facts"><div><dt>Stage</dt><dd>${esc(d.stages[r.stage])}</dd></div><div><dt>Owner</dt><dd>${esc(r.owner.name)}</dd></div>
<div><dt>In stage</dt><dd class="${r.over?"flow-late":""}">${esc(flowAge(r))} · ${limit!=null?`limit ${esc(String(limit))}d`:"no limit"}${r.over?" · over":""}</dd></div></dl>
${used!=null?`<div class="flow-meter${r.over?" flow-over":""}" role="img" aria-label="${r.over?"Over":used+"% of"} the stage limit"><i style="width:${used}%"></i></div>`:""}
<div class="box flow-next"><h2>Next action</h2><p>${flowWaits(r)}${esc(r.next)}</p>${note?none(esc(note)):""}<div class="ask-acts">${acts}</div>${life?pmAgentPanel(life.agent):""}</div>
${prs.length?`<h2>Pull requests</h2><div class="ask-acts">${prs.map(p=>`<button class="btn sm" type="button" data-k="${esc(p.repo+"#"+p.n)}">#${p.n} ${esc(p.title||"")}</button>`).join("")}</div>`:""}
<h2>Conversations about this item</h2>
<div class="flow-conv">${!d.asks?none("They could not be read."):d.asks.map(m=>askMsg(m,fmt,true)).join("")||none("No question about this item yet.")}</div>
<h2>History</h2>${!d.history?none("It could not be read."):`${none(esc(d.history.note))}<ol class="flow-tl">${d.history.items.map(h=>`<li>${esc(h.text)} <span class="mono">${esc(h.at.slice(0,10))} ${hm(h.at)}</span></li>`).join("")}</ol>`}`;
}
function flowDraw(){
  const it=flowItem,r=it.d&&it.d.row;
  $("#flowDwTitle").innerHTML=r?`${flowType(r)} <span class="mono">${esc(r.id)}</span> · ${esc(flowProd(r.product))}`:`<span class="mono">${esc(it.id)}</span>`;
  $("#flowDwBody").innerHTML=(it.err?`<div class="banner stop" role="alert"><span>This item could not be loaded: ${esc(it.err)}</span></div>`:"")
    +(it.d?flowBody(it):it.err?"":`<p class="meta-line" role="status">Loading…</p>`);
}
// the button posts to the endpoint its own page uses; the server checks the state again
function flowAct(undo){
  const it=flowItem,a=it.d.action,id=it.d.row.id;
  if(it.busy)return;
  if(!undo&&a&&a.kind==="validate"){
    const p=(DATA.protos||[]).find(x=>x.id===a.proto),pv=p&&p.versions&&p.versions.find(x=>x.v===a.v);
    if(a.hasCases||(pv&&Array.isArray(pv.cases)&&pv.cases.length>0)){
      if(!pv){ffToast("This version is newer than the page. Reload the page to see its cases.",false,true);return}
      if(a.cases&&!pv.cases)pv.cases=a.cases;
      flowShut();
      openProtoDrawer(a.proto,a.v);
      return;
    }
  }
  it.busy=true;flowDraw();
  const post=undo?pmPost({action:"unstick",feature:id,undo:true}).then(()=>{pmLoaded=false;return "Undone"})
    :a.kind==="validate"
    ?pmPostTo("api/protos",{id:a.proto,v:a.v,action:"validate"}).then(b=>{
      const p=DATA.protos.find(p=>p.id===a.proto);  // the Prototypes page shows it before the next build
      if(p&&p.versions[0].v===a.v)p.versions[0]={...b.version,token:p.versions[0].token};
      return b.delivered?`Validated. Sent to ${b.to}.`:`Validated: ${b.why||"no message sent"}.`;
    })
    :pmPost({action:"unstick",feature:id}).then(b=>{pmLoaded=false;return pmUnstickMsg(b)});
  let said="";
  post.then(msg=>ffToast(said=msg),e=>ffToast(said="Not done: "+e.message,false,true)).finally(()=>{
    flowItemLoad();
    // one toast says both: a second one would cover the action's result
    flowLoad(true).then(why=>{if(why)ffToast(`${said.replace(/\.?$/,".")} The table was not refreshed: ${why}`,false,true)});
  });
}
document.addEventListener("click",e=>{
  const tr=e.target.closest("tr[data-flow-id]");
  if(tr&&!e.target.closest("a,button"))flowOpen(tr.dataset.flowId);
});
document.addEventListener("keydown",e=>{
  if((e.key==="Enter"||e.key===" ")&&e.target.matches?.("tr[data-flow-id]")){e.preventDefault();flowOpen(e.target.dataset.flowId)}
});
flowDlg.addEventListener("click",e=>{
  const t=e.target.closest("[data-ask-today]");
  if(t){if(e.metaKey||e.ctrlKey||e.shiftKey||e.button)return;e.preventDefault();if(openInboxItem(t.dataset.askToday))flowDlg.close()}  // Today, with that row open
  else if(e.target===flowDlg||e.target.closest("[data-flow-close]"))flowDlg.close();
  else if(e.target.closest("[data-flow-act]"))flowAct();
  else if(e.target.closest("[data-flow-undo]"))flowAct(true);
  else if(e.target.closest("[data-k]"))flowDlg.close();  // the PR panel is not a dialog: it cannot open over this one
});
// the redraw after an action replaced the row, so the browser cannot give the focus back by itself
flowDlg.addEventListener("close",()=>{if(!flowDlg.open&&!document.body.classList.contains("open"))document.querySelector(`tr[data-flow-id="${CSS.escape(flowItem.id)}"]`)?.focus()});
// what was just asked shows. The reload replaces the button that had the focus, so the drawer takes it
askDlg.addEventListener("close",()=>{if(flowDlg.open&&!askDlg.open){flowDlg.querySelector(".dw-body").focus();flowItemLoad()}});
