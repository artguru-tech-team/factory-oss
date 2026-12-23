/* ---------- Today and Pipeline, composed from the renderers of the screens they replaced ---------- */
// Functions only, down to the listeners: the first render() calls them before this file has run.

/* Today: what broke since yesterday (supervisor, uptime, rollbacks) and what shipped this week */
function todayBroke(prod){
  const since=Date.UTC(NOW.getUTCFullYear(),NOW.getUTCMonth(),NOW.getUTCDate()-1);
  const sv=DATA.supervisor||{};
  const found=(sv.findings||[]).filter(f=>f.status==="open"||f.status==="escalated");
  const rows=found.filter(f=>Date.parse(f.first_seen)>=since).map(f=>{
    const job=String(f.signature||"").startsWith("jobrun:")?f.signature.split(":")[1]:"";
    return {bad:f.severity==="crit",title:f.title,detail:f.evidence,
      ask:job?["job",job]:["page","all/agents/supervisor"],href:job?hrefOf("all","health","jobs"):hrefOf("all","agents","supervisor")};
  });
  const up=DATA.uptime||{},page={ask:["page","all/health/uptime"],href:hrefOf("all","health","uptime")};
  const down=(up.groups||[]).flatMap(g=>g.monitors||[]).filter(m=>m.status===0);
  rows.push(...down.map(m=>({bad:true,title:m.name+" is down",detail:m.msg||"The monitor reports down.",...page})));
  const named=new Set(down.map(m=>m.name));
  rows.push(...(up.alerts||[]).filter(a=>a.status===0&&Date.parse(a.at)>=since&&!named.has(a.monitor||a.name))
    .map(a=>({bad:true,title:(a.monitor||a.name)+" went down",detail:a.msg||"",...page})));
  rows.push(...((clData&&clData.releases)||[]).filter(r=>clIsRb(r)&&Date.parse(r.at)>=since&&(prod==="all"||r.product===prod))
    .map(r=>({bad:true,title:clProdMeta(r.product).name+" release "+clRbWord(r),detail:r.note||"",ask:["release",r.product],href:hrefOf("all","ship","changelog","timeline")})));
  const older=found.filter(f=>!(Date.parse(f.first_seen)>=since)).length;
  const list=rows.map(x=>`<div class="pm-row"><div class="main"><div class="t"><span class="pm-dot" style="background:var(--${x.bad?"red":"orange"})"></span> ${esc(x.title)}</div><div class="e">${esc(x.detail)}</div></div>
    <div class="pm-acts">${askButton(x.ask[0],x.ask[1],x.title)}<a class="btn sm" href="${esc(x.href)}" aria-label="Open: ${esc(x.title)}">Open</a></div></div>`).join("");
  // a source that cannot be read is not an all-clear
  const blind=[[sv.error||sv.status==="dead",["all","agents","supervisor"],"the supervisor"],
    [up.error,["all","health","uptime"],"Uptime Kuma"],[clError,["all","ship","changelog","timeline"],"the changelog"]]
    .filter(([bad])=>bad).map(([,view,name])=>`<a href="${hrefOf(...view)}">${name}</a>`);
  const quiet=blind.length?`<p class="meta-line">No current reading from ${blind.join(" and ")}, so a problem may not show here.</p>`
    :list?"":`<p class="meta-line">Nothing new broke.</p>`;
  return `<section class="today-broke"><h2>Broke since yesterday · ${rows.length}</h2>${list}${quiet}
    ${older?`<p class="meta-line">${older} older problem${older===1?" is":"s are"} still open. <a href="${hrefOf("all","agents","supervisor")}">See them</a></p>`:""}</section>`;
}
function todayShipped(prod){
  if(!clData)return "";
  const rows=(clData.releases||[]).filter(r=>r.status==="shipped"&&Date.parse(r.at)>=NOW-7*DAY&&(prod==="all"||r.product===prod));
  const what=r=>{const it=r.items||[],t=it.length?it[0].sentence||it[0].title||"PR #"+it[0].n:"details are still being read";return it.length>1?`${t} and ${it.length-1} more`:t};
  return `<details class="today-shipped" ${todayShippedOpen?"open":""}><summary>Shipped this week · ${rows.length} release${rows.length===1?"":"s"}</summary>
    ${rows.map(r=>`<div class="pm-row"><div class="main"><div class="t">${esc(clProdMeta(r.product).name)} · ${esc(what(r))}</div></div><span class="meta-line">${pmDay(r.at)}</span></div>`).join("")||`<p class="meta-line">Nothing shipped in the last 7 days.</p>`}
    <p class="meta-line"><a href="${hrefOf("all","ship","changelog","timeline")}">Open the changelog</a></p></details>`;
}
var todayShippedOpen,flowPrsOpen;  // a re-render keeps what the owner unfolded

/* Pipeline > Launch & grow > Releases: the loops under the releases */
function launchLoops(){
  const rows=(DATA.projects||[]).filter(p=>p.kind==="loop"&&!p.closedAt).map(p=>{
    const e=(p.exps||[]).length>1?p.exps.at(-1):null;
    const last=p.running?`${p.running} · running`:e?`${e[0]} · ${e[2]?"kept":"discarded"}`:"none yet";
    return `<tr><td><a href="${cardHref(p.product,p.id)}">${esc(p.name)}</a></td><td>${esc(p.metric||"")}</td><td class="mono">${p.exps&&p.exps.length?fmtV(stats(p).best,p.unit):"–"} → ${p.target!=null?fmtV(p.target,p.unit):"–"}</td><td>${esc(last)}</td></tr>`;
  }).join("");
  return `<h2 style="margin-top:24px">Growth loops and experiments</h2>${rows
    ?`<div class="pm-lc"><table class="pm-prio"><tr><th>Loop</th><th>Metric</th><th>Now → target</th><th>Last experiment</th></tr>${rows}</table></div>`
    :`<p class="meta-line">No loop is open.</p>`}<p class="meta-line"><a href="${hrefOf("all","agents","growth","exps")}">All experiments</a></p>`;
}

/* Pipeline > Projects > Roadmap: the PM's proposed order under the Now, Next, Later columns */
function roadmapPrio(prod){
  return `<h2 style="margin-top:24px">Proposed Now order</h2>`+pmPart("prio",d=>viewPmPrio({...d,priority:d.priority.filter(x=>prod==="all"||x.product===prod)}));
}

/* Pipeline > Flow: the drawers behind the Idea and Prototype columns and the Slipped button */
function flowSideTitle(id){return {idea:"Idea: signals and fit check",fit:"Fit check",protos:"Prototypes",sweep:"Slipped"}[id]||""}
function flowSideBody(id){
  if(id==="protos")return viewProtos(route.product);
  if(id==="sweep")return pmPart("sweep",viewPmSweep);
  const fit=`<h2>Fit check</h2>`+viewFit(route.product);
  return id==="fit"?fit:`<h2>Signals</h2>`+pmPart("sig",d=>viewPmSig(d)+flowRestore(d))+fit;
}
function flowRestore(d){
  const rows=d.signals.filter(s=>s.hidden&&!pmHandled["sig:"+s.id]);
  return rows.length?`<div class="pm-grp"><h2>Ignored or accepted <span class="ct">${rows.length}</span></h2>${rows.map(s=>`<div class="pm-row"><div class="main"><div class="t"><span class="pm-tag">${esc(s.src)}</span>${esc(s.title)}</div></div>
    <div class="pm-acts"><button class="btn" type="button" data-flow-restore="${esc(s.id)}" ${pmBusy.has("sig:"+s.id)?"disabled":""}>Restore</button></div></div>`).join("")}</div>`:"";
}
// called on every render: the open drawers repaint with the page behind them. #flowSide also holds the role drawers
function flowSync(){
  const dlg=$("#flowSide");
  if(!dlg||!dlg.showModal)return;
  if(typeof flowItem!=="undefined"&&flowItem&&$("#flowDrawer").open)flowDraw();
  const role=teamRole(),id=role||(route.view==="flow"?route.id:""),title=role?roleTitle(role):flowSideTitle(id);
  if(!title){
    if(dlg.open){
      if(dlg.contains($("#toast")))document.body.appendChild($("#toast"));  // a message outlives the drawer
      dlg.close();$("#flowSideBody").innerHTML="";dlg.dataset.id="";
    }
    return;
  }
  const body=$("#flowSideBody"),same=dlg.dataset.id===id,at=same?body.parentElement.scrollTop:0,about=same&&body.querySelector(".role-about")?.open;
  $("#flowSideTitle").textContent=title;
  dlg.dataset.id=id;
  body.innerHTML=role?roleBody(role):flowSideBody(id);
  if(about)body.querySelector(".role-about")?.setAttribute("open","");  // a redraw must not fold it shut
  if(!dlg.open)dlg.showModal();
  body.parentElement.scrollTop=at;
}

/* row tags, row PRs, and the PRs no row carries or that wait on the owner */
function flowTags(r){
  const tag={finished:"finished, still open",quiet:"quiet",late:"late",proto:"prototype not built"};
  const yours=flowPrs(r).some(dqWaits)?'<span class="badge warn flow-tag flow-pr-you">PR waits on you</span>':"";
  return yours+(r.project?pmOpen().filter(f=>f.project===r.project&&tag[f.group])
    .map(f=>`<button type="button" class="badge warn flow-tag" data-flow-side="sweep" ${T(f.title+": "+f.evidence)}>${tag[f.group]}</button>`).join(""):"");
}
function flowPrKeys(r){
  const p=r.project&&proj(r.project)||{};
  return [...p.prs||[],...p.phasePrs||[],...(r.pr?[r.pr]:[])].map(k=>k.toLowerCase());
}
function flowPrs(r){
  const keys=flowPrKeys(r);
  return DATA.queue&&DATA.queue.products?dqBuildAllPrs(DATA.queue).filter(p=>keys.includes((p.repo+"#"+p.n).toLowerCase())):[];
}
function flowOtherPrs(rows,prod){
  const q=DATA.queue,tied=new Set(rows.flatMap(flowPrKeys));
  const n=q&&q.products?dqBuildAllPrs(q).filter(p=>(prod==="all"||p.p===prod)&&!dqOnRow(p,tied)).length:null;
  return `<details class="flow-prs" ${flowPrsOpen??route.id==="prs"?"open":""}><summary>Other PRs${n===null?"":` · ${n}`}</summary><div class="dq">${viewDevelopQueue(prod,"list",tied)}</div></details>`;
}

document.addEventListener("click",e=>{
  const side=e.target.closest("[data-flow-side]");
  if(side){location.hash=hrefOf(route.product,"projects","flow")+"/"+side.dataset.flowSide;return}
  const s=e.target.closest("[data-flow-restore]");
  if(s)pmUndoAct("sig:"+s.dataset.flowRestore,{action:"unhide",signal:s.dataset.flowRestore});
});
// toggle does not bubble, so the capture phase hears it
document.addEventListener("toggle",e=>{
  if(e.target.classList?.contains("flow-prs"))flowPrsOpen=e.target.open;
  if(e.target.classList?.contains("today-shipped"))todayShippedOpen=e.target.open;
},true);
addEventListener("hashchange",()=>{if(route.id==="prs")flowPrsOpen=undefined});
const flowSideDlg=$("#flowSide");
const flowSideShut=()=>{location.hash=navHref(route.product,route.nav[0],route.nav[1])};  // the tab under the drawer
flowSideDlg.addEventListener("cancel",e=>{e.preventDefault();flowSideShut()});
flowSideDlg.addEventListener("click",e=>{if(e.target===flowSideDlg||e.target.closest("[data-flow-side-close]"))flowSideShut()});
