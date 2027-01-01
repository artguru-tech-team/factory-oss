/* ---------- GTM > Focus mode: one pending draft at a time, reuses focus.js shell classes & key pattern (GTM phase 4) ---------- */
var gtmFocusUI;
function gtmFocusState(){return gtmFocusUI||(gtmFocusUI={prod:null,idx:0})}
function viewGtmFocus(){
  const s=gtmState(),f=gtmFocusState();
  const head=`<div class="gtm-head"><h1>Focus mode</h1></div>`;
  if(s.err)return head+`<div class="gtm-banner stop" role="alert"><div><b>Could not load focus mode.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return head+`<div class="gtm-skel" aria-hidden="true"><i style="width:30%"></i><i style="width:80%"></i><i style="width:60%"></i></div><p class="sr" role="status">Loading focus mode</p>`;
  const d=s.data,p=gtmBatchProduct(d);
  if(!p)return head+`<div class="gtm-empty"><h3>No product yet</h3><p>Add a product in <a href="#/all/settings/sources">Settings &gt; Products &amp; sources</a> first.</p></div>`;
  const pName=DATA.products?.[p]?.name||p,gProd=d.products?.[p];
  if(!gProd?.on)return head+gtmSetupOffEmpty(p,pName);
  if(f.prod!==p){f.prod=p;f.idx=0}
  const items=d.batch?.products?.[p]?.items||[],q=items.filter(x=>x.status==="pending"),sched=d.batch?.scheduler||{};
  if(!q.length){
    return `<div class="gtm-focus"><div class="fc-head"><span class="fc-left">Focus</span><span class="fc-bar" aria-hidden="true"><i style="width:100%"></i></span><a class="btn" href="${navHref(p,"gtm","batch")}">Back to Today's batch <kbd>Esc</kbd></a></div>
      <div class="fc-body"><div class="fc-clear"><h2>Nothing left</h2><p class="fog" style="margin:0">You went through the whole batch for ${esc(pName)}.</p><a class="btn primary" href="${navHref(p,"gtm","batch")}">Back to Today's batch</a></div></div></div>`;
  }
  const idx=f.idx%q.length,it=q[idx],doneN=items.length-q.length,pct=items.length?Math.round(doneN/items.length*100):0;
  const ok=(it.checks||gtmBatchChecks(it)).every(c=>c.ok);
  const ban=sched.state==="unreachable"?`<div class="gtm-banner warn" role="status"><div class="grow"><b>${esc(sched.name||"Postiz")} is unreachable.</b> Posts become manual tasks.</div></div>`:"";
  return `<div class="gtm-focus">
    <div class="fc-head"><span class="fc-left" role="status">${q.length} left &middot; card ${idx+1} of ${q.length}</span><span class="fc-bar" aria-hidden="true"><i style="width:${pct}%"></i></span><a class="btn" href="${navHref(p,"gtm","batch")}">Exit <kbd>Esc</kbd></a></div>
    <div class="fc-body"><article class="fc-card" tabindex="-1">${ban}${gtmBatchItemHtml(p,it,true,s.busy,true)}${!ok?`<p class="gtm-hint">A failing draft can't be approved here. Skip it, or fix it in <a class="linkbtn" href="${navHref(p,"gtm","batch")}" data-gtm-open-in-batch="${esc(it.id)}">Today's batch</a>.</p>`:""}</article></div>
    <div class="fc-foot"><div class="fc-acts">
      <button class="btn" type="button" data-gtm-batch-skip="${esc(p)}|${esc(it.id)}" ${s.busy?"disabled":""}>Skip <kbd>S</kbd></button>
      <button class="btn" type="button" data-gtm-focus-next="${esc(p)}" ${s.busy?"disabled":""}>Next <kbd>N</kbd></button>
      <button class="btn primary" type="button" id="gtm-ap-${esc(it.id)}" data-gtm-batch-approve="${esc(p)}|${esc(it.id)}" ${ok&&!s.busy?"":"disabled"}>Approve <kbd>A</kbd></button>
    </div><div class="fc-hints" aria-hidden="true"><span><kbd>A</kbd> approve</span><span><kbd>S</kbd> skip</span><span><kbd>N</kbd> next</span><span><kbd>Esc</kbd> exit</span></div></div>
  </div>`;
}
function gtmFocusNext(p){
  const q=(gtmState().data?.batch?.products?.[p]?.items||[]).filter(x=>x.status==="pending");
  if(!q.length)return;
  if(q.length===1){toast("Only one pending draft left.");return}
  const f=gtmFocusState();f.idx=(f.idx+1)%q.length;
  renderPreservingDraft();
}
document.addEventListener("click",e=>{
  const nxt=e.target.closest("[data-gtm-focus-next]");
  if(nxt){gtmFocusNext(nxt.dataset.gtmFocusNext);return}
  const ob=e.target.closest("[data-gtm-open-in-batch]");
  if(ob)gtmBatchState().open=ob.dataset.gtmOpenInBatch;
});
addEventListener("keydown",e=>{
  if(route.view!=="gtm-focus"||e.altKey||e.metaKey||e.ctrlKey||e.repeat)return;
  if(typeof focusOn==="function"&&focusOn())return;
  if(document.querySelector("dialog[open]"))return;
  const t=e.target;
  if(t&&(/INPUT|TEXTAREA|SELECT/.test(t.tagName||"")||t.isContentEditable))return;
  const k=(e.key||"").toLowerCase();
  if(k!=="a"&&k!=="s"&&k!=="n"&&e.key!=="Escape")return;
  const s=gtmState(),d=s.data;if(!d)return;
  const p=gtmBatchProduct(d);if(!p||!d.products?.[p]?.on)return;
  if(e.key==="Escape"){e.preventDefault();e.stopPropagation();location.hash=navHref(p,"gtm","batch");return}
  const q=(d.batch?.products?.[p]?.items||[]).filter(x=>x.status==="pending");
  if(!q.length||s.busy)return;
  const it=q[gtmFocusState().idx%q.length];if(!it)return;
  if(k==="a"){
    e.preventDefault();e.stopPropagation();
    const ok=(it.checks||gtmBatchChecks(it)).every(c=>c.ok);
    if(ok)gtmPost({action:"batch.approve",product:p,id:it.id},it.type==="post"?"Approved":"Added to your list. You send it.");
  }else if(k==="s"){
    e.preventDefault();e.stopPropagation();
    gtmPost({action:"batch.skip",product:p,id:it.id},"Skipped");
  }else if(k==="n"){
    e.preventDefault();e.stopPropagation();
    gtmFocusNext(p);
  }
},true);
