/* ---------- GTM > Today's batch (GTM phase 3) ---------- */
var gtmBatchUI;
function gtmBatchState(){return gtmBatchUI||(gtmBatchUI={prod:null,open:null,filter:"all",editing:{},drafts:{}})}
var GTM_BATCH_TYPE={reddit:"Reddit reply",pitch:"Person to pitch",post:"Social post"};
var GTM_INV_FLOOR=[/guarantee/i,/#1\b/i,/best in the world/i,/\b\d{1,3}(?:,\d{3})+\+? (?:hours|users|customers|sales)/i,/thousands of/i];

function gtmBatchChecks(it,draftOverride){
  const t=String(draftOverride!==undefined?draftOverride:it.draft||""),w=t.trim()?t.trim().split(/\s+/).length:0;
  const out=[{k:"words",l:`Under 75 words (${w})`,ok:w>0&&w<75}];
  if(it.type!=="post"){
    const q=(t.match(/\?/g)||[]).length;
    out.push({k:"q",l:q===1?"One question":`${q} questions`,ok:q===1});
    out.push({k:"link",l:"No link in first message",ok:!/https?:\/\/|www\.|\b[a-z0-9-]+\.(?:com|link|io|money|me|org|net|co|ai|app|dev)\b/i.test(t)});
  }
  const extras=(gtmState().data?.batch?.inventedPatterns||[]).flatMap(p=>{try{return[new RegExp(p,"i")]}catch(_){return[]}});
  out.push({k:"inv",l:"Nothing invented",ok:![...GTM_INV_FLOOR,...extras].some(r=>r.test(t))});
  if(it.type==="pitch"){
    const ok=it.addr?.state==="verified";
    out.push({k:"addr",l:ok?"Verified address":"Address not verified",ok});
  }
  return out;
}
function gtmBatchChips(cs){
  return cs.map(c=>`<span class="gtm-chip ${c.ok?"p":"f"}">${c.ok?"&#10003;":"&times;"} <span class="sr">${c.ok?"Pass: ":"Fail: "}</span>${esc(c.l)}</span>`).join("");
}
function gtmBatchNote(it){
  if(it.note)return it.note;
  if(it.type==="post")return it.route==="scheduled"?`Scheduled for ${it.at||"next slot"}`:`Manual task: post at ${it.at||"scheduled time"}`;
  return "Added to your list. You send it.";
}
function gtmBatchProduct(d){
  const prods=DATA.products||{},gProds=d?.products||{};
  const all=[...new Set([...Object.keys(prods),...Object.keys(gProds)])];
  if(!all.length)return null;
  if(route.product&&route.product!=="all"&&all.includes(route.product))return route.product;
  return all.find(pid=>gProds[pid]?.on)||all[0];
}
function gtmBatchItemHtml(p,it,open,busy,focus){
  const b=gtmBatchState(),ed=!focus&&Boolean(b.editing[it.id]),draft=ed&&b.drafts[it.id]!==undefined?b.drafts[it.id]:it.draft;
  const cs=ed?gtmBatchChecks(it,draft):it.checks||gtmBatchChecks(it),ok=cs.every(c=>c.ok),fin=it.status!=="pending";
  const stBadge=it.status==="approved"?`<span class="gtm-badge on">Approved</span> <span class="gtm-state">${esc(gtmBatchNote(it))}</span>`
    :it.status==="skipped"?'<span class="gtm-badge">Skipped</span>':"";
  const headChip=fin?stBadge:ok?'<span class="gtm-chip p">&#10003; All checks pass</span>':'<span class="gtm-chip f">&times; Check failed</span>';
  const addrInfo=it.type==="pitch"&&it.addr?.source?`<p class="gtm-fallback">Address source: ${esc(it.addr.source)}</p>`:"";
  const recheckInfo=it.type==="pitch"&&it.addr?.state!=="verified"&&it.recheckAt?`<span class="gtm-badge warn">Verification asked</span>`:"";
  const recheckBtn=it.type==="pitch"&&it.addr?.state!=="verified"?`<button class="btn" type="button" data-gtm-batch-recheck="${esc(p)}|${esc(it.id)}" ${busy?"disabled":""}>Re-check address</button>${recheckInfo}`:"";
  const acts=focus?(recheckBtn?`<div class="gtm-acts">${recheckBtn}</div>`:"")
    :`<div class="gtm-acts">${fin?`${stBadge} <button class="linkbtn" type="button" data-gtm-batch-undo="${esc(p)}|${esc(it.id)}" ${busy?"disabled":""}>Undo</button>`:`
      <button class="btn primary" type="button" id="gtm-ap-${esc(it.id)}" data-gtm-batch-approve="${esc(p)}|${esc(it.id)}" ${ok&&!busy?"":"disabled"}>Approve</button>
      <button class="btn" type="button" data-gtm-batch-edit="${esc(p)}|${esc(it.id)}" ${busy?"disabled":""}>${ed?"Done editing":"Edit"}</button>
      <button class="btn" type="button" data-gtm-batch-skip="${esc(p)}|${esc(it.id)}" ${busy?"disabled":""}>Skip</button>
      ${recheckBtn}`}</div>`;
  const body=`<div class="gtm-item-b" id="gtm-b-${esc(it.id)}">
    ${it.why?`<div class="gtm-why"><p class="gtm-lbl">${it.type==="post"?"Why this post":it.type==="pitch"?"Why this person":"Why this thread"}</p>${esc(it.why)}</div>`:""}
    <div><p class="gtm-lbl">Draft${it.type==="post"&&it.at?" ("+esc(it.at)+")":""}</p>${ed?`<textarea class="gtm-ta" id="gtm-ta-${esc(it.id)}" data-gtm-batch-draft="${esc(it.id)}" aria-label="Edit draft" rows="5">${esc(draft)}</textarea>`:`<div class="gtm-draft">${esc(it.draft)}</div>`}${addrInfo}</div>
    <div><p class="gtm-lbl">Safety checks</p><div class="gtm-chips" id="gtm-c-${esc(it.id)}">${gtmBatchChips(cs)}</div><p class="gtm-err" id="gtm-fe-${esc(it.id)}" ${!ok&&!fin?"":"hidden"}>Fix the failing checks before you can approve this.</p></div>
    ${acts}
  </div>`;
  const headEl=focus?`<div class="gtm-item-h" style="cursor:default"><span class="gtm-badge">${GTM_BATCH_TYPE[it.type]||esc(it.type)}</span><span class="t">${esc(it.title)}</span>${headChip}</div>`
    :`<button class="gtm-item-h" type="button" aria-expanded="${open}" aria-controls="gtm-b-${esc(it.id)}" data-gtm-batch-open="${esc(it.id)}"><span class="gtm-badge">${GTM_BATCH_TYPE[it.type]||esc(it.type)}</span><span class="t">${esc(it.title)}</span>${headChip}</button>`;
  return `<div class="gtm-item ${fin?"done":""}" data-gtm-item="${esc(it.id)}">${headEl}${open?body:""}</div>`;
}
function viewGtmBatch(){
  const s=gtmState(),b=gtmBatchState();
  const head=`<div class="gtm-head"><h1>Today's batch</h1><p>The agent prepared these. Nothing goes out until you approve it.</p></div>`;
  if(s.err)return head+`<div class="gtm-banner stop" role="alert"><div><b>Could not load today's batch.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return head+`<div class="gtm-grid">${[1,2,3].map(()=>`<div class="gtm-skel" aria-hidden="true"><i style="width:30%"></i><i style="width:80%"></i><i style="width:60%"></i></div>`).join("")}</div><p class="sr" role="status">Loading today's batch</p>`;
  const d=s.data,p=gtmBatchProduct(d);
  if(!p)return head+`<div class="gtm-empty"><h3>No product yet</h3><p>Add a product in <a href="#/all/settings/sources">Settings &gt; Products &amp; sources</a> first.</p></div>`;
  const pName=DATA.products?.[p]?.name||p,gProd=d.products?.[p];
  if(!gProd?.on)return head+`<div class="gtm-empty"><h3>GTM is off for ${esc(pName)}</h3><p>Switch it on in Settings &gt; Packs to set the goal, the channels and the voice. The agent then prepares a daily batch for you to approve.</p><div class="gtm-acts"><a class="btn primary" href="${navHref("all","settings","packs")}">Open Settings &gt; Packs</a></div></div>`;
  const rec=d.batch?.products?.[p]||{items:[]},items=rec.items||[],sched=d.batch?.scheduler||{state:"not-connected"};
  if(b.prod!==p){b.prod=p;b.open=(items.find(x=>x.status==="pending")||items[0]||{}).id||null;b.filter="all";b.editing={};b.drafts={};}
  const ban=sched.state==="unreachable"?`<div class="gtm-banner warn" role="status"><div class="grow"><b>${esc(sched.name||"Postiz")} is unreachable.</b> Approved posts will become manual tasks with the text and time, so nothing is lost.</div><button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(sched.id||"postiz")}" ${s.busy?"disabled":""}>Retry connection</button></div>`
    :sched.state==="not-connected"?`<div class="gtm-banner info" role="status"><div class="grow"><b>No scheduler is connected.</b> Approved posts become manual tasks with the text and time. <a class="linkbtn" href="${navHref("all","settings","integrations")}">See integrations</a></div></div>`:"";
  const scopeNote=route.product==="all"?`<p class="gtm-fallback" style="margin:0 0 10px">Showing ${esc(pName)}.</p>`:"";
  if(!items.length)return head+scopeNote+ban+`<div class="gtm-empty"><h3>No drafts yet</h3><p>GTM is switched on. The agent has not prepared a batch. It prepares one each morning, or you can run <code>factory gtm batch propose ${esc(p)} --file items.json</code>.</p></div>`;
  const pend=items.filter(x=>x.status==="pending").length,ap=items.filter(x=>x.status==="approved").length,sk=items.filter(x=>x.status==="skipped").length;
  const cnt=t=>items.filter(x=>t==="all"||x.type===t).length,list=items.filter(x=>b.filter==="all"||x.type===b.filter);
  return head+scopeNote+ban+`<div class="gtm-acts" style="margin-bottom:12px"><span class="gtm-state" role="status"><b style="color:var(--paper)">${pend} to review</b>, ${ap} approved, ${sk} skipped</span><span style="margin-left:auto" class="gtm-acts">${pend?`<a class="btn" href="${navHref(p,"gtm","focus")}">Focus mode</a>`:""}<button class="btn primary" type="button" data-gtm-batch-approveall="${esc(p)}" ${pend&&!s.busy?"":"disabled"}>Approve all that pass</button></span></div>
    <div class="gtm-tabs" role="group" aria-label="Filter">${[["all","All"],["reddit","Reddit replies"],["pitch","People to pitch"],["post","Social posts"]].map(([k,l])=>`<button class="ptab" type="button" ${b.filter===k?'aria-current="page"':""} data-gtm-batch-filter="${k}">${l} <span class="fog">${cnt(k)}</span></button>`).join("")}</div>
    <div class="gtm-grid">${list.map(it=>gtmBatchItemHtml(p,it,b.open===it.id,s.busy)).join("")}</div>
    ${!pend?`<div class="gtm-empty" style="margin-top:12px"><h3>Batch done</h3><p>${ap} approved, ${sk} skipped. The next batch is prepared tomorrow morning.</p></div>`:""}`;
}
function gtmBatchAfterDone(p){
  const items=gtmState().data?.batch?.products?.[p]?.items||[];
  const nxt=items.find(x=>x.status==="pending");
  gtmBatchState().open=nxt?nxt.id:null;
}
document.addEventListener("click",e=>{
  const s=gtmState(),b=gtmBatchState();
  const flt=e.target.closest("[data-gtm-batch-filter]");
  if(flt){b.filter=flt.dataset.gtmBatchFilter;renderPreservingDraft();return}
  const op=e.target.closest("[data-gtm-batch-open]");
  if(op){const id=op.dataset.gtmBatchOpen;b.open=b.open===id?null:id;renderPreservingDraft();return}
  const ed=e.target.closest("[data-gtm-batch-edit]");
  if(ed){
    const [p,id]=ed.dataset.gtmBatchEdit.split("|"),it=(s.data?.batch?.products?.[p]?.items||[]).find(x=>x.id===id);
    if(!it)return;
    if(!b.editing[id]){b.editing[id]=true;b.drafts[id]=it.draft;renderPreservingDraft();document.getElementById("gtm-ta-"+id)?.focus();}
    else{
      const draft=b.drafts[id]??it.draft;
      if(draft===it.draft){delete b.editing[id];delete b.drafts[id];renderPreservingDraft();}
      else gtmPost({action:"batch.edit",product:p,id,draft},"Draft saved",()=>{delete b.editing[id];delete b.drafts[id];});
    }
    return;
  }
  const ap=e.target.closest("[data-gtm-batch-approve]");
  if(ap){
    const [p,id]=ap.dataset.gtmBatchApprove.split("|"),it=(s.data?.batch?.products?.[p]?.items||[]).find(x=>x.id===id);
    if(!it||s.busy)return;
    const goApprove=()=>gtmPost({action:"batch.approve",product:p,id},it.type==="post"?"Approved":"Added to your list. You send it.",()=>gtmBatchAfterDone(p));
    if(b.editing[id]&&(b.drafts[id]??it.draft)!==it.draft){
      s.busy=true;renderPreservingDraft();
      ffPostJson("api/gtm",{action:"batch.edit",product:p,id,draft:b.drafts[id]}).then(res=>{
        if(res.gtm)s.data=res.gtm;
        delete b.editing[id];delete b.drafts[id];s.busy=false;goApprove();
      }).catch(err=>{s.busy=false;renderPreservingDraft();toast("Not saved: "+err.message,false,true)});
    }else{delete b.editing[id];delete b.drafts[id];goApprove();}
    return;
  }
  const aa=e.target.closest("[data-gtm-batch-approveall]");
  if(aa){const p=aa.dataset.gtmBatchApproveall;gtmPost({action:"batch.approve_all",product:p},null,res=>{gtmBatchAfterDone(p);if(res)toast(`${res.approved} approved${res.blocked?`, ${res.blocked} blocked by checks`:""}`)});return}
  const sk=e.target.closest("[data-gtm-batch-skip]");
  if(sk){const [p,id]=sk.dataset.gtmBatchSkip.split("|");delete b.editing[id];delete b.drafts[id];gtmPost({action:"batch.skip",product:p,id},"Skipped",()=>gtmBatchAfterDone(p));return}
  const un=e.target.closest("[data-gtm-batch-undo]");
  if(un){const [p,id]=un.dataset.gtmBatchUndo.split("|");gtmPost({action:"batch.undo",product:p,id},"Returned to pending",()=>{b.open=id});return}
  const rc=e.target.closest("[data-gtm-batch-recheck]");
  if(rc){const [p,id]=rc.dataset.gtmBatchRecheck.split("|");gtmPost({action:"batch.recheck",product:p,id},"Asked agent to verify address");}
});
document.addEventListener("input",e=>{
  const ta=e.target.closest?.("[data-gtm-batch-draft]");
  if(!ta)return;
  const id=ta.dataset.gtmBatchDraft,b=gtmBatchState(),d=gtmState().data,p=gtmBatchProduct(d);
  b.drafts[id]=ta.value;
  const it=(d?.batch?.products?.[p]?.items||[]).find(x=>x.id===id);
  if(!it)return;
  const cs=gtmBatchChecks(it,ta.value),ok=cs.every(c=>c.ok);
  const cEl=document.getElementById("gtm-c-"+id),apEl=document.getElementById("gtm-ap-"+id),feEl=document.getElementById("gtm-fe-"+id);
  if(cEl)cEl.innerHTML=gtmBatchChips(cs);
  if(apEl)apEl.disabled=!ok||gtmState().busy;
  if(feEl)feEl.hidden=ok;
});
