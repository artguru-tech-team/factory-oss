/* ---------- Settings > Agent setup (GTM phase 6) ---------- */
var gtmAgentUI;
function gtmAgentState(){return gtmAgentUI||(gtmAgentUI={prod:null,tab:"proposals",keepTab:false,showCmd:true,editId:null,hl:null,scroll:null,blVals:{},poll:null})}
var GTM_AG_STEPS=[
  ["repo","Repo","Reading the repo: README, docs and recent commits"],
  ["analytics","Analytics","Reading analytics: users, signups and traffic"],
  ["channels","Channels","Checking existing channels and integrations"],
  ["baseline","Baseline","Measuring the baseline"],
  ["stage","Stage","Detecting the product stage"],
  ["proposals","Proposals","Drafting one proposal per setting, and a plan"],
];
var GTM_AG_GROUPS=[["sg","Stage, baseline and goal"],["pk","Packs"],["in","Integrations"],["cx","Product context"],["ci","Circles"],["ch","Channels"],["rl","Rule of 100 targets"]];
var GTM_STAGE_PLAY={
  new:"New-launch playbook: counters start at zero, the goal is the first 100 paying customers, and there is no big launch before you get there.",
  live:"Live-product playbook: no launch announcement, counters are measured from your baseline, the Rule of 100 counts new actions beyond it, and the goal is growth, not first customers.",
  est:"Established playbook: same as a live product, and targets are a lift over the 8-week average, not a count from zero.",
};
function gtmAgAllProducts(d){return [...new Set([...Object.keys(DATA.products||{}),...Object.keys(d?.setup?.products||{}),...Object.keys(d?.products||{})])]}
function gtmAgentProduct(d){
  const all=gtmAgAllProducts(d),ag=gtmAgentState(),prev=ag.prod;
  if(!all.length)return null;
  const picked=route.product&&route.product!=="all"&&all.includes(route.product)?route.product:(ag.prod&&all.includes(ag.prod)?ag.prod:all[0]);
  if(prev!==picked){ag.prod=picked;ag.editId=null;if(!ag.keepTab)ag.tab="proposals";}
  ag.keepTab=false;
  return picked;
}
function gtmAgStopPoll(){const ag=gtmAgentState();if(ag.poll){clearTimeout(ag.poll);ag.poll=null;}}
function gtmAgEnsurePoll(p,phase){
  const ag=gtmAgentState();
  if(route.view!=="gtm-agent"||phase!=="running"){gtmAgStopPoll();return;}
  if(ag.poll)return;
  ag.poll=setTimeout(()=>{
    ag.poll=null;
    if(route.view!=="gtm-agent")return;
    pmFetch("api/gtm").then(d=>{
      gtmState().data=d;gtmState().loaded=true;
      if(route.view==="gtm-agent"){renderPreservingDraft();if(d?.setup?.products?.[p]?.run?.phase==="running")gtmAgEnsurePoll(p,"running");}
    }).catch(()=>{});
  },350);
}
function gtmAgDomId(id){return String(id).replace(/[^a-zA-Z0-9_-]/g,"-")}
function gtmAgStepsHtml(run){
  const doneById=Object.fromEntries((run.steps||[]).map(s=>[s.id,s])),phase=run.phase,failId=phase==="failed"?(run.error?.step||""):"";
  const list=[...GTM_AG_STEPS,...(run.steps||[]).filter(s=>!GTM_AG_STEPS.some(d=>d[0]===s.id)).map(s=>[s.id,s.label||s.id,s.note||""])];
  const activeId=phase==="running"?(run.resumeFrom&&!doneById[run.resumeFrom]?run.resumeFrom:(list.find(d=>!doneById[d[0]])?.[0]||"")):"";
  return list.map(([id,lbl,defDesc])=>{
    const done=doneById[id],cur=phase==="running"&&id===activeId,bad=phase==="failed"&&id===failId;
    const gl=done?'<span style="color:var(--green)" aria-hidden="true">&#10003;</span>':cur?'<span class="gtm-spin" aria-hidden="true"></span>':bad?'<span style="color:var(--red)" aria-hidden="true">&times;</span>':'<span class="gtm-dot" aria-hidden="true"></span>';
    return `<li class="${done||cur||bad?"":"wait"}"><span class="gl">${gl}</span><span class="tx"><b>${esc(done?.label||lbl)}</b><span>${esc(done?done.note:bad?(run.error?.message||defDesc):defDesc)}</span></span></li>`;
  }).join("");
}
function gtmAgRunCard(p,pName,rec,d){
  const s=gtmState(),run=rec.run||{phase:"idle",steps:[]},phase=run.phase||"idle",steps=run.steps||[],total=Math.max(GTM_AG_STEPS.length,steps.length),doneN=steps.length;
  const offline=d?.setup?.dispatcher==="offline",dispFix=d?.setup?.dispatcherFix||"factory config set assign.dispatcher <threadId>";
  if(phase==="idle"){
    return `<section class="gtm-card hl" aria-live="polite" data-gtm-ag-phase="idle"><div class="gtm-card-h"><h3>Let the agent set this up for ${esc(pName)}</h3></div>
      <p class="gtm-purpose">It reads three places, read-only: the repo, your analytics and your existing channels. Then it proposes every setting with a reason and the command it would run. You approve, change or reject each one. It writes nothing until you apply.</p>
      <div class="gtm-chips"><span class="gtm-badge">Repo</span><span class="gtm-badge">Analytics</span><span class="gtm-badge">Channels &amp; integrations</span></div>
      ${offline?`<p class="gtm-hint">No dispatcher is online right now. Configure one with <code class="gtm-code">${esc(dispFix)}</code>, or set up by hand.</p>`:""}
      <div class="gtm-acts"><button class="btn primary" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Let the agent set this up</button><button class="linkbtn" type="button" data-gtm-ag-byhand="${esc(p)}">Set it up by hand instead</button></div></section>`;
  }
  if(phase==="running"){
    return `<section class="gtm-card" aria-live="polite" data-gtm-ag-phase="running"><div class="gtm-card-h"><h3>The agent is working on ${esc(pName)}</h3><span class="gtm-badge warn sp">Running, step ${Math.min(doneN+1,total)} of ${total}</span></div>
      <ol class="gtm-runlog">${gtmAgStepsHtml(run)}</ol>
      <div class="gtm-bar sm" role="progressbar" aria-valuenow="${doneN}" aria-valuemin="0" aria-valuemax="${total}" aria-label="Agent progress"><i style="width:${Math.round(Math.min(doneN,total)/total*100)}%"></i></div>
      <div class="gtm-acts"><span class="gtm-hint">Read-only so far. Nothing has changed.</span><button class="btn sm" style="margin-left:auto" type="button" data-gtm-ag-cancel="${esc(p)}" ${s.busy?"disabled":""}>Cancel run</button></div></section>`;
  }
  if(phase==="failed"){
    const errMsg=run.error?.message||"Setup run failed.",errStep=run.error?.step||"";
    return `<div class="gtm-banner stop" role="alert"><div class="grow"><b>The agent stopped at step ${Math.min(doneN+1,total)} of ${total}${errStep?" ("+esc(errStep)+")":""}.</b> ${errMsg?esc(/[.!?]$/.test(errMsg)?errMsg:errMsg+".")+" ":""}${doneN} step${doneN===1?"":"s"} ${doneN===1?"is":"are"} done and nothing was changed.</div><button class="btn sm primary" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Retry</button></div>
      <section class="gtm-card" aria-live="polite" data-gtm-ag-phase="failed"><div class="gtm-card-h"><h3>What the agent read before it stopped</h3></div><ol class="gtm-runlog">${gtmAgStepsHtml(run)}</ol>
      <div class="gtm-acts"><button class="btn primary" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Retry the run</button><button class="linkbtn" type="button" data-gtm-ag-byhand="${esc(p)}">Set it up by hand instead</button><span class="gtm-hint">Retry reuses completed steps. Only the failed step runs again.</span></div></section>`;
  }
  if(phase==="applying"){
    return `<section class="gtm-card" aria-live="polite" data-gtm-ag-phase="applying"><div class="gtm-card-h"><span class="gtm-spin" aria-hidden="true"></span><h3>Applying to the factory</h3></div><p class="gtm-hint">Running the accepted commands one by one.</p></section>`;
  }
  if(phase==="applied"){
    const log=rec.log||[],gtmOn=Boolean(d?.products?.[p]?.on);
    return `<section class="gtm-card hl" aria-live="polite" data-gtm-ag-phase="applied"><div class="gtm-card-h"><span style="color:var(--green)" aria-hidden="true">&#10003;</span><h3>Applied to ${esc(pName)}</h3><span class="gtm-badge on sp">${log.length} command${log.length===1?"":"s"} ran</span></div>
      <p class="gtm-purpose">${esc(rec.summary)}</p>
      <div class="gtm-acts">${gtmOn?`<a class="btn primary" href="${navHref(p,"gtm","overview")}">Open GTM overview</a><a class="btn" href="${navHref(p,"gtm","batch")}">Open Today's batch</a>`:""}<button class="btn" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Run the agent again</button></div>
      <details class="gtm-steps"><summary>Commands that ran</summary><ol>${log.map(c=>`<li><code class="gtm-code">${esc(c)}</code> <span class="fog">ok</span></li>`).join("")}</ol></details></section>`;
  }
  const rows=rec.rows||[],errBan=rec.applyError?`<div class="gtm-banner stop" role="alert"><div class="grow"><b>Apply stopped${rec.applyError.rowId?` at ${esc(rec.applyError.rowId)}`:""}.</b> ${esc(rec.applyError.message)} Earlier rows stayed applied.</div></div>`:"";
  return `${errBan}<section class="gtm-card" aria-live="polite" data-gtm-ag-phase="proposed"><div class="gtm-card-h"><span style="color:var(--green)" aria-hidden="true">&#10003;</span><h3>The agent proposed ${rows.length} setting${rows.length===1?"":"s"} for ${esc(pName)}</h3><span class="sp"><button class="btn sm" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Run again</button></span></div>
    <p class="gtm-hint">Read-only run complete. Nothing is applied yet.</p>
    ${steps.length?`<details class="gtm-steps"><summary>What it read</summary><ol>${steps.map(x=>`<li><b style="color:var(--paper);font-weight:510">${esc(x.label||x.id)}.</b> ${esc(x.note)}</li>`).join("")}</ol></details>`:""}</section>`;
}
function gtmAgStageStrip(rec,d){
  const stMeta=rec.stage||{},eff=rec.effectiveStage||stMeta.detected||"live",stages=d?.stages||{new:"New launch",live:"Live with users",est:"Established"};
  const th=d?.thresholds||{new_active:100,new_days:90,est_active:10000,est_months:12},ch=Boolean(stMeta.detected&&eff!==stMeta.detected);
  const stName=stages[eff]||eff,detName=stages[stMeta.detected]||stMeta.detected||"",conf=stMeta.conf?String(stMeta.conf).toLowerCase():"high",ev=stMeta.evidence||[];
  return `<section class="gtm-card" aria-labelledby="gtm-ag-stg"><div class="gtm-card-h"><span class="gtm-badge new">Stage</span><h3 id="gtm-ag-stg">${esc(stName)}</h3><span class="gtm-badge sp ${ch?"warn":"on"}">${ch?"Changed by you":"Detected, "+esc(conf)+" confidence"}</span></div>
    ${stMeta.why?`<p class="gtm-purpose">${esc(stMeta.why)}</p>`:""}
    ${ev.length?`<div class="gtm-evs">${ev.map(e=>`<div class="gtm-stat"><div class="v">${esc(e.v)}</div><div class="k">${esc(e.k)}</div></div>`).join("")}</div>`:""}
    <div class="gtm-banner info" style="margin:0"><div class="grow"><b>${esc(stName)}.</b> ${esc(GTM_STAGE_PLAY[eff]||"")}</div></div>
    <p class="gtm-hint">Stage rules: New launch is under ${gtmFmtN(th.new_active)} active users or under ${gtmFmtN(th.new_days)} days old. Live is ${gtmFmtN(th.new_active)} or more active users. Established is ${gtmFmtN(th.est_active)} or more active users and ${gtmFmtN(th.est_months)} months of data.</p>
    ${rec.analysisStale?`<p class="gtm-hint">The analysis tab was written for ${esc(detName)}. Run the agent again to rewrite it for ${esc(stName)}.</p>`:""}</section>`;
}
function gtmAgFormatVal(r,rec){
  const tok=r.effectiveToken??r.token,opt=(r.options||[]).find(o=>o.key===tok)||r.options?.[0];
  if(r.kind==="context")return opt?.text||opt?.label||tok;
  if(r.kind==="baseline"&&tok==="edit"&&rec.baseline?.editedMetrics)return `${opt?.label||tok} (${Object.entries(rec.baseline.editedMetrics).map(([k,v])=>`${k}: ${gtmFmtN(v)}`).join(", ")})`;
  const eff=rec.effectiveStage||rec.stage?.detected||"live",blMode=((rec.rows||[]).find(x=>x.id==="baseline")?.effectiveToken)||"keep";
  if(r.kind==="goal"){
    const unit=r.extra?.unit||(eff==="new"?"paying customers":"customers"),bm=r.extra?.baseMetric;
    if(eff==="new")return `${tok} paying customers, counted from zero`;
    if(blMode==="none")return `+${tok} ${unit}, counted from today with no baseline`;
    if(bm&&rec.baseline?.metrics?.[bm])return `+${tok} ${unit} beyond today's ${gtmFmtN(rec.baseline.editedMetrics?.[bm]??rec.baseline.metrics[bm].value)}`;
    return `${tok} ${unit}`;
  }
  if(r.kind==="rule100"){
    const bAct=rec.baseline?.actions?.[r.target]||0;
    if(eff==="new")return `${tok} actions from zero`;
    if(blMode==="none")return `${tok} actions counted from today`;
    return bAct?`${tok} new actions beyond the ${bAct} already done`:`${tok} new actions`;
  }
  return opt?.label||tok;
}
function gtmAgRowHtml(r,p,rec){
  const ag=gtmAgentState(),s=gtmState(),stt=r.status||"pending",tok=r.effectiveToken??r.token,done=rec.run?.phase==="applied",ed=ag.editId===r.id&&!done;
  const L={pending:["Proposed",""],accepted:["Accepted","on"],edited:["Changed by you","warn"],rejected:["Rejected","bad"],same:["No change","off"]};
  const lab=done?(stt==="accepted"||stt==="edited"?["Applied","on"]:stt==="pending"?["Not applied","off"]:L[stt]||["",""]):(L[stt]||["Proposed",""]);
  const domId=gtmAgDomId(r.id),selId="gtm-ag-sel-"+domId,dis=s.busy?"disabled":"";
  const acts=done?"":stt==="pending"
    ?`<button class="btn sm primary" type="button" data-gtm-ag-acc="${esc(p)}|${esc(r.id)}" ${dis}>Accept</button><button class="btn sm" type="button" data-gtm-ag-edit="${esc(r.id)}" aria-expanded="${ed}" ${dis}>${ed?"Done":"Edit"}</button><button class="btn sm danger" type="button" data-gtm-ag-rej="${esc(p)}|${esc(r.id)}" ${dis}>${r.id==="baseline"?"No baseline":"Reject"}</button>`
    :`<button class="btn sm" type="button" data-gtm-ag-edit="${esc(r.id)}" aria-expanded="${ed}" ${dis}>${ed?"Done":"Edit"}</button>${stt!=="same"?`<button class="linkbtn" type="button" data-gtm-ag-undo="${esc(p)}|${esc(r.id)}" ${dis}>Undo</button>`:""}`;
  return `<div class="gtm-arow ${ag.hl===r.id?"hl":""}" id="gtm-row-${esc(domId)}" data-gtm-ag-row="${esc(r.id)}" data-gtm-ag-st="${esc(stt)}" role="group" aria-label="${esc(r.label)}"><div class="gtm-ar-main">
    <div class="gtm-ar-top"><span class="gtm-ar-l">${esc(r.label)}</span><span class="gtm-ar-v">${esc(gtmAgFormatVal(r,rec))}</span><span class="gtm-badge ${lab[1]}">${esc(lab[0])}</span></div>
    <p class="gtm-ar-why">${esc(r.reason)}</p>
    <div class="gtm-ar-meta">${r.src?`<span class="gtm-badge">Read: ${esc(r.src)}</span>`:""}${r.cur!=null?`<span class="gtm-hint">Now: ${esc(r.cur)}</span>`:""}${r.needsOwner?'<span class="gtm-badge warn">Needs your click on a vendor page</span>':""}</div>
    ${ed?`<div class="gtm-pfield"><label class="gtm-lbl" for="${esc(selId)}">Pick another option</label><select class="gtm-sel" id="${esc(selId)}" data-gtm-ag-sel="${esc(p)}|${esc(r.id)}" ${dis}>${(r.options||[]).map(o=>`<option value="${esc(o.key)}" ${o.key===tok?"selected":""}>${esc(o.label)}</option>`).join("")}</select>${r.id==="baseline"?`<button class="linkbtn" type="button" style="justify-self:start" data-gtm-ag-tab="baseline">Edit baseline numbers in Baseline tab</button>`:""}</div>`:""}
    ${ag.showCmd&&r.command?`<div class="gtm-cmd"><span class="gtm-tagp">Proposed command</span><code class="gtm-code">${esc(r.command)}</code></div>`:""}
  </div><div class="gtm-ar-acts">${acts}</div></div>`;
}
function gtmAgProposalsTab(p,rec){
  const ag=gtmAgentState(),s=gtmState(),rows=rec.rows||[],done=rec.run?.phase==="applied",cts=rec.counts||{};
  const pend=cts.pending??0,acc=cts.accepted??0,edt=cts.edited??0,rej=cts.rejected??0,same=cts.same??0,nApply=acc+edt;
  const top=`<div class="gtm-banner info" style="margin:0"><div class="grow"><b>This changes factory settings only.</b> The agent never sends a message, posts, merges, or picks Scale, Change or Kill. Every draft in Today's batch still needs your approval and every safety check still blocks a failing draft.</div></div>
    <div class="gtm-banner" style="margin:0;justify-content:space-between;align-items:center"><div class="grow"><b>Show the command for each setting</b><br><span class="fog">Exact CLI command each setting runs.</span></div><button type="button" class="gtm-sw" role="switch" aria-checked="${ag.showCmd}" aria-label="Show commands" data-gtm-ag-cmd></button></div>`;
  const groups=GTM_AG_GROUPS.map(([k,t])=>{
    const rs=rows.filter(r=>r.grp===k);if(!rs.length)return "";
    const dn=rs.filter(r=>(r.status||"pending")!=="pending").length;
    return `<section class="gtm-card gtm-gcard" id="gtm-grp-${esc(k)}" data-gtm-ag-grpcard="${esc(k)}" aria-labelledby="gtm-gh-${esc(k)}"><div class="gtm-card-h"><h3 id="gtm-gh-${esc(k)}">${esc(t)}</h3><span class="sp gtm-acts"><span class="gtm-badge ${dn===rs.length?"on":""}">${dn} of ${rs.length} decided</span>${done?"":`<button class="btn sm" type="button" data-gtm-ag-grp="${esc(p)}|${esc(k)}" ${dn===rs.length||s.busy?"disabled":""}>Accept group</button>`}</span></div>${rs.map(r=>gtmAgRowHtml(r,p,rec)).join("")}</section>`;
  }).join("");
  const bar=done?"":`<div class="gtm-sbar" role="region" aria-label="Decide and apply"><span class="grow"><b style="color:var(--paper)">${pend} left to decide.</b> ${acc} accepted, ${edt} changed, ${rej} rejected, ${same} unchanged.${pend?" Undecided settings stay as they are.":""}</span>
    <button class="btn ${pend?"primary":""}" type="button" data-gtm-ag-acceptall="${esc(p)}" ${pend&&!s.busy?"":"disabled"}>Accept all (${pend})</button>
    <button class="btn ${pend?"":"primary"}" type="button" data-gtm-ag-apply="${esc(p)}" ${nApply&&!s.busy?"":"disabled"}>Apply ${nApply} setting${nApply===1?"":"s"}</button></div>`;
  return `<div class="gtm-grid">${top}${groups}</div>${bar}`;
}
function gtmAgBaselineTab(p,pName,rec,d){
  const ag=gtmAgentState(),s=gtmState(),eff=rec.effectiveStage||rec.stage?.detected||"live",bl=rec.baseline,metrics=bl?.metrics||{},mEntries=Object.entries(metrics);
  if(eff==="new")return `<section class="gtm-card"><h3>No baseline needed</h3><p class="gtm-purpose">${esc(pName)} is a new launch. There is nothing to measure before today, so every counter starts at 0 and the Rule of 100 counts from zero. If you change the stage to Live with users, the agent measures a baseline instead.</p></section>`;
  if(!bl||!mEntries.length)return `<section class="gtm-card"><h3>No baseline measured</h3><p class="gtm-purpose">${esc(bl?.note||"Analytics was not connected during setup, so no baseline numbers were measured. You can track from today or connect analytics and run setup again.")}</p></section>`;
  const mode=(rec.rows||[]).find(r=>r.id==="baseline")?.effectiveToken||"keep",edit=mode==="edit",none=mode==="none",done=rec.run?.phase==="applied",draftVals=ag.blVals[p]||{};
  const valOf=k=>edit&&draftVals[k]!==undefined?draftVals[k]:(bl.editedMetrics?.[k]??metrics[k].value),traffic=bl.traffic||[],mx=Math.max(1,...traffic.map(t=>Number(t.value)||0));
  const acts=Object.entries(bl.actions||{}).filter(([,v])=>v>0),chNames=Object.fromEntries((d?.channels||[]).map(c=>[c.id,c.name]));
  const opt=(k,t,desc,isRec)=>`<button type="button" class="gtm-opt" role="radio" aria-checked="${mode===k}" data-gtm-bl-mode="${esc(p)}|${k}" ${done||s.busy?"disabled":""}><b>${esc(t)}${isRec?' <span class="gtm-badge new">Recommended</span>':""}</b><span>${esc(desc)}</span></button>`;
  const choose=`<div role="radiogroup" aria-label="Baseline choice" class="gtm-opts">${opt("keep","Keep the measured baseline","The Rule of 100 counts 100 new actions beyond what you already did. You can compare before and after.",true)}${opt("edit","Edit the numbers","Fix a number the agent got wrong, for example a seasonal spike. The agent then uses yours.",false)}${opt("none","No baseline: track from today","Counters start at 0 today. Nothing is compared with the past.",false)}</div>`;
  const mets=`<section class="gtm-card" style="${none?"opacity:.55":""}"><div class="gtm-card-h"><h3>Measured by the agent</h3></div>
    <p class="gtm-hint">${esc(bl.source||"Analytics")}${bl.window?", "+esc(bl.window):""}.${bl.note?" "+esc(bl.note):""}</p>
    <div class="gtm-mt">${mEntries.map(([k,m])=>`<label for="gtm-bl-${esc(k)}" style="font-weight:400">${esc(m.label)}</label>${edit&&!done?`<input class="gtm-in" id="gtm-bl-${esc(k)}" type="number" min="0" value="${esc(valOf(k))}" data-gtm-bl-val="${esc(p)}|${esc(k)}">`:`<b class="mono" style="color:var(--paper)">${gtmFmtN(valOf(k))}</b>`}`).join("")}</div>
    ${traffic.length?`<div><p class="gtm-lbl">Visits per week by channel</p><div class="gtm-grid" style="gap:6px">${traffic.map(t=>`<div class="gtm-tr"><span>${esc(t.label)}</span><div class="gtm-bar sm"><i style="width:${Math.round((Number(t.value)||0)/mx*100)}%"></i></div><span class="mono">${gtmFmtN(t.value)}</span></div>`).join("")}</div></div>`:""}
    ${acts.length?`<div><p class="gtm-lbl">Outreach actions already done in the last 90 days</p><div class="gtm-chips">${acts.map(([k,v])=>`<span class="gtm-badge">${esc(chNames[k]||k)}: ${gtmFmtN(v)}</span>`).join("")}</div></div>`:""}
    ${edit&&!done?`<div class="gtm-acts"><button class="btn sm primary" type="button" data-gtm-bl-save="${esc(p)}" ${s.busy?"disabled":""}>Save numbers</button><button class="btn sm" type="button" data-gtm-bl-reset="${esc(p)}" ${s.busy?"disabled":""}>Reset to measured</button><span class="gtm-hint">Your numbers replace the measured ones.</span></div>`:""}</section>`;
  const lostCard=`<section class="gtm-card ${none?"hl":""}"><div class="gtm-card-h"><h3>${none?"What you lose with no baseline":"What changes if you choose no baseline"}</h3></div>
    <div class="gtm-two-lists"><div><p class="gtm-lbl">Lost</p><ul class="gtm-tight no">${(d?.lost||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></div>
    <div><p class="gtm-lbl">Stays the same</p><ul class="gtm-tight ok"><li>Drafts, approvals and safety checks work exactly the same.</li><li>Counters still run from today.</li><li>You can add a baseline later. It then uses today's numbers, or older ones if analytics still holds the history.</li></ul></div></div>
    <div class="gtm-gain"><b>The agent recommends keeping the measured baseline.</b>It stores ${mEntries.length} aggregate count${mEntries.length===1?"":"s"} from analytics you already have. It holds no user-level data and tracks nothing new. If you or your users do not want any baseline, choose "No baseline" and the factory stores nothing.</div></section>`;
  return `<div class="gtm-grid">${choose}${mets}${lostCard}</div>`;
}
function gtmAgAnalysisTab(p,rec,d){
  const s=gtmState(),an=rec.analysis;
  if(!an)return `<section class="gtm-card"><h3>No analysis yet</h3><p class="gtm-purpose">Run the agent setup to generate an analysis.</p></section>`;
  const stages=d?.stages||{new:"New launch",live:"Live with users",est:"Established"},eff=rec.effectiveStage||rec.stage?.detected||an.stageFor;
  const staleBan=rec.analysisStale?`<div class="gtm-banner warn" role="status" style="margin:0"><div class="grow"><b>This analysis was written for ${esc(stages[an.stageFor]||an.stageFor)}.</b> You changed the stage to ${esc(stages[eff]||eff)}. Run the agent again to rewrite it.</div><button class="btn sm" type="button" data-gtm-ag-run="${esc(p)}" ${s.busy?"disabled":""}>Run again</button></div>`:"";
  const lines=an.first?.lines||[];
  return `<div class="gtm-grid">${staleBan}
    <section class="gtm-card hl"><div class="gtm-card-h"><span class="gtm-badge new">Grow first</span><h3>${esc(an.first?.title||"")}</h3></div><p class="gtm-purpose">${esc(an.first?.why||"")}</p>${lines.length?`<div class="gtm-stats">${lines.map(l=>`<div class="gtm-stat"><div class="v">${esc(l.v)}</div><div class="k">${esc(l.k)}</div></div>`).join("")}</div>`:""}</section>
    <section class="gtm-card gtm-gcard" aria-labelledby="gtm-ag-mv"><div class="gtm-card-h"><h3 id="gtm-ag-mv">Ranked moves</h3></div>${(an.moves||[]).map((m,i)=>`<div class="gtm-rk"><span class="gtm-circle-n">${i+1}</span><div><p style="margin:0;color:var(--paper);font-weight:510;font-size:13px">${esc(m.title)}</p><p class="gtm-ar-why" style="margin:4px 0 8px">${esc(m.why)}</p><div class="gtm-acts"><span class="gtm-mchip">Moves: ${esc(m.metric)} <b>${esc(m.from)}</b><span>to</span><i>${esc(m.to)}</i></span><span class="gtm-badge">${esc(m.n)}</span></div></div></div>`).join("")}</section>
    <div class="gtm-two-lists"><section class="gtm-card"><div class="gtm-card-h"><h3>What the agent would not do</h3></div><ul class="gtm-tight no">${(an.not||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></section><section class="gtm-card"><div class="gtm-card-h"><h3>Risks it watches</h3></div><ul class="gtm-tight rk2">${(an.risks||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></section></div>
    <div class="gtm-acts">${rec.planOk?'<span class="gtm-badge on">&#10003; Plan accepted</span><span class="gtm-hint">The agent turns these moves into Today\'s batch.</span>':`<button class="btn primary" type="button" data-gtm-ag-plan="${esc(p)}" ${s.busy?"disabled":""}>Use this plan for Today's batch</button>`}</div></div>`;
}
function viewGtmAgent(){
  const s=gtmState(),ag=gtmAgentState();
  const head=`<div class="gtm-head"><h1>Agent setup</h1><p>An agent sets up packs, integrations, circles, channels and Rule of 100 targets for a product. It reads, proposes with a reason and the command it would run, and you only approve. Nothing needs typing.</p></div>`;
  if(s.err)return head+`<div class="gtm-banner stop" role="alert"><div><b>Could not load agent setup.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return head+`<div class="gtm-grid">${[1,2,3].map(()=>`<div class="gtm-skel" aria-hidden="true"><i style="width:30%"></i><i style="width:85%"></i><i style="width:60%"></i></div>`).join("")}</div><p class="sr" role="status">Loading agent setup</p>`;
  const d=s.data,all=gtmAgAllProducts(d),p=gtmAgentProduct(d);
  if(!p)return head+`<div class="gtm-empty"><h3>No product yet</h3><p>Add a product in <a href="#/all/settings/sources">Settings &gt; Products &amp; sources</a> first.</p></div>`;
  const stages=d.stages||{new:"New launch",live:"Live with users",est:"Established"};
  const picker=`<div class="gtm-tabs" role="group" aria-label="Product">${all.map(id=>{
    const rec=d.setup?.products?.[id],st=rec?.effectiveStage||d.products?.[id]?.stage?.value,stLbl=st?(stages[st]||st):"";
    return `<button class="ptab" type="button" ${p===id?'aria-current="page"':""} data-gtm-ag-prod="${esc(id)}">${esc(DATA.products?.[id]?.name||id)}${stLbl?` <span class="fog">${esc(stLbl)}</span>`:""}</button>`;
  }).join("")}</div>`;
  const rec=d.setup?.products?.[p]||{product:p,run:{phase:"idle",steps:[]},rows:[],counts:{},decisions:{},log:[],summary:""},phase=rec.run?.phase||"idle";
  gtmAgEnsurePoll(p,phase);
  const pName=DATA.products?.[p]?.name||p;
  let out=head+picker+gtmAgRunCard(p,pName,rec,d);
  if(["proposed","applying","applied"].includes(phase)&&(rec.rows?.length||rec.analysis)){
    const tabs=`<div class="gtm-seg" role="group" aria-label="Agent setup sections" style="margin:14px 0">${[["proposals","Proposals ("+(rec.rows||[]).length+")"],["baseline","Baseline"],["analysis","Agent analysis"]].map(([k,l])=>`<button type="button" aria-pressed="${ag.tab===k}" data-gtm-ag-tab="${k}">${esc(l)}</button>`).join("")}</div>`;
    out+=`<div style="height:12px"></div>${gtmAgStageStrip(rec,d)}${tabs}`+(ag.tab==="baseline"?gtmAgBaselineTab(p,pName,rec,d):ag.tab==="analysis"?gtmAgAnalysisTab(p,rec,d):gtmAgProposalsTab(p,rec));
    if(ag.scroll&&phase==="proposed"&&ag.tab==="proposals"){
      const target=ag.scroll;ag.scroll=null;
      setTimeout(()=>{document.getElementById(target.startsWith("grp:")?"gtm-grp-"+gtmAgDomId(target.slice(4)):"gtm-row-"+gtmAgDomId(target))?.scrollIntoView?.({block:"center"});},0);
    }
  }
  return out;
}
document.addEventListener("click",e=>{
  const ag=gtmAgentState(),go=e.target.closest("[data-gtm-ag-go]");
  if(go){
    const v=go.dataset.gtmAgGo||"";ag.editId=null;
    if(v.startsWith("tab:")){ag.tab=v.slice(4);ag.keepTab=true;ag.hl=null;ag.scroll=null;}
    else if(v&&v!=="run"){ag.tab="proposals";ag.keepTab=true;ag.hl=v.startsWith("grp:")?null:v;ag.scroll=v;}
    return;
  }
  const dlgBtn=e.target.closest("[data-gtm-agent-from-dlg]");
  if(dlgBtn){const pid=dlgBtn.dataset.gtmAgentFromDlg;document.getElementById("gtmSetupDlg")?.close();ag.prod=pid;ag.editId=null;location.hash=navHref(pid,"settings","agent");return;}
  if(route.view!=="gtm-agent")return;
  const prodBtn=e.target.closest("[data-gtm-ag-prod]");
  if(prodBtn){const pid=prodBtn.dataset.gtmAgProd;ag.prod=pid;ag.tab="proposals";ag.editId=null;ag.hl=null;ag.scroll=null;const h=navHref(pid,"settings","agent");if(location.hash!==h)location.hash=h;else renderPreservingDraft();return;}
  const tabBtn=e.target.closest("[data-gtm-ag-tab]");if(tabBtn){ag.tab=tabBtn.dataset.gtmAgTab;ag.editId=null;renderPreservingDraft();return;}
  if(e.target.closest("[data-gtm-ag-cmd]")){ag.showCmd=!ag.showCmd;renderPreservingDraft();return;}
  const runBtn=e.target.closest("[data-gtm-ag-run]");if(runBtn){const p=runBtn.dataset.gtmAgRun;ag.editId=null;ag.tab="proposals";gtmPost({action:"setup.run",product:p},"Agent setup started",()=>gtmAgEnsurePoll(p,"running"));return;}
  const cancelBtn=e.target.closest("[data-gtm-ag-cancel]");if(cancelBtn){gtmAgStopPoll();gtmPost({action:"setup.cancel",product:cancelBtn.dataset.gtmAgCancel},"Setup run cancelled");return;}
  const bhBtn=e.target.closest("[data-gtm-ag-byhand]");if(bhBtn){const p=bhBtn.dataset.gtmAgByhand;if(gtmState().data?.products?.[p]?.on)toast("GTM is already on for "+(DATA.products?.[p]?.name||p));else gtmSetupOpen(p);return;}
  const accBtn=e.target.closest("[data-gtm-ag-acc]");if(accBtn){const [p,rowId]=accBtn.dataset.gtmAgAcc.split("|");ag.editId=null;gtmPost({action:"setup.decide",product:p,rowId,status:"accepted"},"Accepted");return;}
  const editBtn=e.target.closest("[data-gtm-ag-edit]");if(editBtn){const id=editBtn.dataset.gtmAgEdit;ag.editId=ag.editId===id?null:id;renderPreservingDraft();if(ag.editId)document.getElementById("gtm-ag-sel-"+gtmAgDomId(id))?.focus();return;}
  const rejBtn=e.target.closest("[data-gtm-ag-rej]");if(rejBtn){const [p,rowId]=rejBtn.dataset.gtmAgRej.split("|");ag.editId=null;gtmPost(rowId==="baseline"?{action:"setup.decide",product:p,rowId,status:"edited",token:"none"}:{action:"setup.decide",product:p,rowId,status:"rejected"},rowId==="baseline"?"No baseline selected":"Rejected");return;}
  const undoBtn=e.target.closest("[data-gtm-ag-undo]");if(undoBtn){const [p,rowId]=undoBtn.dataset.gtmAgUndo.split("|");ag.editId=null;gtmPost({action:"setup.decide",product:p,rowId,status:"pending"},"Decision cleared");return;}
  const grpBtn=e.target.closest("[data-gtm-ag-grp]");if(grpBtn){const [p,grp]=grpBtn.dataset.gtmAgGrp.split("|");gtmPost({action:"setup.accept_all",product:p,grp},"Group accepted");return;}
  const allBtn=e.target.closest("[data-gtm-ag-acceptall]");if(allBtn){ag.editId=null;gtmPost({action:"setup.accept_all",product:allBtn.dataset.gtmAgAcceptall},"Accepted all. Nothing is applied until you press Apply.");return;}
  const applyBtn=e.target.closest("[data-gtm-ag-apply]");if(applyBtn){const p=applyBtn.dataset.gtmAgApply;ag.editId=null;gtmPost({action:"setup.apply",product:p},"Applied for "+(DATA.products?.[p]?.name||p),()=>scrollTo(0,0));return;}
  const blMode=e.target.closest("[data-gtm-bl-mode]");
  if(blMode){
    const [p,mode]=blMode.dataset.gtmBlMode.split("|");
    if(mode==="keep"){delete ag.blVals[p];gtmPost({action:"setup.decide",product:p,rowId:"baseline",status:"accepted",token:"keep"},"Baseline kept");}
    else if(mode==="none"){gtmPost({action:"setup.decide",product:p,rowId:"baseline",status:"edited",token:"none"},"No baseline: track from today");}
    else{const bl=gtmState().data?.setup?.products?.[p]?.baseline;if(bl?.metrics)ag.blVals[p]=Object.fromEntries(Object.entries(bl.metrics).map(([k,m])=>[k,bl.editedMetrics?.[k]??m.value]));gtmPost({action:"setup.decide",product:p,rowId:"baseline",status:"edited",token:"edit"},"Edit baseline numbers");}
    return;
  }
  const blSave=e.target.closest("[data-gtm-bl-save]");
  if(blSave){
    const p=blSave.dataset.gtmBlSave,bl=gtmState().data?.setup?.products?.[p]?.baseline;if(!bl?.metrics)return;
    const vals=Object.fromEntries(Object.entries(bl.metrics).map(([k,m])=>[k,Math.max(0,Math.floor(Number(ag.blVals[p]?.[k]??bl.editedMetrics?.[k]??m.value)||0))]));
    gtmPost({action:"setup.decide",product:p,rowId:"baseline",status:"edited",values:vals},"Baseline numbers saved");return;
  }
  const blReset=e.target.closest("[data-gtm-bl-reset]");
  if(blReset){const p=blReset.dataset.gtmBlReset,bl=gtmState().data?.setup?.products?.[p]?.baseline;if(bl?.metrics)ag.blVals[p]=Object.fromEntries(Object.entries(bl.metrics).map(([k,m])=>[k,m.value]));gtmPost({action:"setup.decide",product:p,rowId:"baseline",status:"accepted",token:"keep"},"Reset to measured baseline");return;}
  const planBtn=e.target.closest("[data-gtm-ag-plan]");if(planBtn)gtmPost({action:"setup.plan",product:planBtn.dataset.gtmAgPlan,ok:true},"Plan accepted for Today's batch");
});
document.addEventListener("change",e=>{
  const sel=e.target.closest?.("[data-gtm-ag-sel]");if(!sel||route.view!=="gtm-agent")return;
  const [p,rowId]=sel.dataset.gtmAgSel.split("|");
  gtmPost({action:"setup.decide",product:p,rowId,status:"edited",token:sel.value},"Option updated");
});
document.addEventListener("input",e=>{
  const inp=e.target.closest?.("[data-gtm-bl-val]");if(!inp||route.view!=="gtm-agent")return;
  const [p,k]=inp.dataset.gtmBlVal.split("|"),ag=gtmAgentState();
  ag.blVals[p]=ag.blVals[p]||{};ag.blVals[p][k]=Math.max(0,Math.floor(Number(inp.value)||0));
});
