/* ---------- Settings > Products & sources: the factory doctor checklist (factory/doctor.py), the products, the growth metric sources ----------
   Functions only: a new instance opens on this page, so its first render() runs before this file's own statements. */
var setupUI;  // var with no value, for the same reason
function setupState(){return setupUI||(setupUI={data:null,err:"",busy:false})}
// the checks can call the network: the page shows the last run, and only the button (or a first visit, when none ran yet) starts one
function setupRun(){
  const s=setupState();
  if(s.busy)return;
  s.busy=true;s.err="";
  if(route.view==="setup")render();
  pmPostTo("api/doctor",{}).then(d=>{s.data=d},e=>{s.err=e.message}).finally(()=>{s.busy=false;if(route.view==="setup")render()});
}
// a run another tab or an earlier load started: ask again every 2 s while this page is open, so the result shows and Refresh comes back
function setupPoll(){
  const s=setupState();
  if(s.poll||!(s.data&&s.data.running))return;
  s.poll=setTimeout(()=>{
    s.poll=null;
    if(route.view!=="setup"||s.busy)return;
    pmFetch("api/doctor").then(d=>{s.data=d},()=>{}).finally(()=>{if(route.view==="setup")render()});
  },2000);
}
function setupLoad(){
  const s=setupState();
  setupPoll();
  if(s.data||s.err||s.busy)return;
  s.busy=true;
  pmFetch("api/doctor").then(d=>{s.data=d},e=>{s.err=e.message}).finally(()=>{
    s.busy=false;
    if(s.data&&!s.data.at&&!s.data.running)setupRun();  // never run on this instance: the first visit runs them once
    else if(route.view==="setup")render();
  });
}
function setupWhen(at){return (at.slice(0,10)===new Date().toISOString().slice(0,10)?"":at.slice(5,10)+" ")+hm(at)+" UTC"}
function setupRow(c){
  const dot={fail:"d-failed",off:"d-quota",ok:"d-running"},word={fail:"Fix this",off:"Not set up",ok:"Passes"};
  return `<div class="chk-row"><i class="dot ${dot[c.state]}"></i><div class="main"><b>${esc(c.check)}</b> <span class="badge${c.state==="fail"?" rb":c.state==="off"?" warn":""}" ${Tf(c.state==="off"?"Nothing is set up for this check. It is optional.":c.state==="fail"?"This check failed. The line below says why.":"This check passed.")}>${word[c.state]}</span>
    <div class="fog">${esc(c.detail)}</div>${c.fix?`<div class="chk-fix">How to fix: ${esc(c.fix)}</div>`:""}</div></div>`;
}
function setupChecklist(){
  const s=setupState(),d=s.data,rows=d?d.checks:[],rank={fail:0,off:1,ok:2};
  const bad=rows.filter(c=>c.state==="fail").length,off=rows.filter(c=>c.state==="off").length,busy=s.busy||Boolean(d&&d.running);
  const sum=s.err?`Could not run the checks: ${esc(s.err)}`
    :busy?"Checking…"
    :!d?"Loading…"
    :`${rows.length-bad-off} of ${rows.length} checks pass${bad?`, ${bad} to fix`:""}${off?`, ${off} not set up (optional)`:""} · last run ${d.at?setupWhen(d.at):"not saved"}`;
  const list=rows.length?`<div class="box" style="padding:0">${rows.slice().sort((a,b)=>rank[a.state]-rank[b.state]).map(setupRow).join("")}</div>`:busy||s.err||!d?"":skelBox("Checking");
  return `<div class="chk-head"><span class="fog" ${Tf("The checks that factory doctor runs. They can read the network, so this is the last run: Refresh runs them again.")}>${sum}</span><button class="btn" type="button" data-setup-run ${busy?"disabled":""}>Refresh</button></div>${list}`;
}
function setupProducts(){
  const keys=Object.keys(DATA.products);
  if(!keys.length)return `<div class="box"><b style="color:var(--paper)">No product yet.</b><div class="fog" style="margin-top:4px">A product is what the factory works on: its repos and workspaces. Add the first with <span class="mono">factory product set &lt;key&gt; --name &lt;name&gt; --workspace &lt;path&gt; --repo &lt;owner/repo&gt;</span>, then Refresh the checklist.</div></div>`;
  return `<div class="box" style="padding:0">${keys.map(k=>{const n=DATA.projects.filter(p=>p.product===k).length;
    return `<div class="chk-row"><div class="main"><b>${esc(DATA.products[k].name)}</b> <span class="mono fog">${esc(k)}</span><div class="fog">${n} project${n===1?"":"s"}</div></div></div>`}).join("")}</div>`;
}
function setupSources(){
  if(!Object.keys(DATA.products).length)return `<div class="fog">Metric sources are set per product, so there is none to show yet.</div>`;
  const d=grD();
  if(grError)return `<div class="pm-err"><span>Could not load the growth sources: ${esc(grError)}</span><button class="btn" type="button" data-gr-reload>Retry</button></div>`;
  if(grLoading||!d)return skelBox("Loading sources");
  const body=Object.keys(d.products).length?grSrc(d)
    :`<div class="box"><b style="color:var(--paper)">No metric source yet.</b><div class="fog" style="margin-top:4px">A source gives a product the metric the growth agent works on. Set one with <span class="mono">factory config set growth.source.&lt;product&gt;</span>.</div></div>`;
  return `<div class="chk-head" style="justify-content:flex-end"><button class="btn" type="button" data-gr-reload>Refresh</button></div>${body}`;
}
function viewSetup(){
  return pageSec("checks","Setup checklist",setupChecklist())+pageSec("products","Products",setupProducts())+pageSec("sources","Metric sources",setupSources());
}
// Today on an instance with no product: say where to start
function setupBanner(){
  return Object.keys(DATA.products).length?"":`<div class="banner warn"><b style="color:var(--paper)">This factory has no product yet.</b> <a href="${hrefOf("all","agents","growth","src")}" style="text-decoration:underline;text-underline-offset:3px">Start with Settings &gt; Products &amp; sources</a>. It lists what is missing.</div>`;
}
document.addEventListener("click",e=>{if(e.target.closest("[data-setup-run]"))setupRun()});
