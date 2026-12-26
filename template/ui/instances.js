/* ---------- Instance picker: the instances this person is in; choosing one opens that instance's own page ---------- */
var instList;  // var with no value: the first render() runs before this line
function instPick(where){  // the picker, or "" while this person is in one instance
  if(!instList||instList.instances.length<2)return "";
  const sel=`<select class="select inst-pick" aria-label="Instance" ${T("Each instance has its own products, projects, Today items, decisions and policies. Choosing one opens its page.")}>`
    +instList.instances.map(i=>`<option value="${esc(i.id)}"${i.id===instList.current?" selected":""}>${esc(i.name)}</option>`).join("")+"</select>";
  return where==="side"?`<div class="inst-wrap">${sel}</div>`:sel;
}
document.addEventListener("change",e=>{
  if(e.target.classList?.contains("inst-pick"))location.href="/i/"+encodeURIComponent(e.target.value)+"/"+location.search+location.hash;  // the key and the screen go along
});
fetch("api/instances"+Q).then(r=>r.ok?r.json():Promise.reject(r)).then(b=>{instList=b;renderPreservingDraft()},()=>{});  // not signed in or one instance: no picker

/* ---------- Create an instance: People & instances, for an owner on instance #1 (the server refuses anyone else) ---------- */
const IC={f:{name:"",productName:"",ownerName:"",ownerEmail:"",sample:true},busy:false,err:"",made:null};
function instCreateHtml(){
  if(!instList?.current||DATA.machineRoutes===false||!TM.data?.me?.owner)return "";  // one instance, or not on instance #1
  const f=IC.f,fld=(k,label,type,ph)=>`<div class="fld"><label for="ic-${k}">${label}</label><input id="ic-${k}" type="${type}" required maxlength="80" placeholder="${ph}" data-ic-f="${k}" value="${esc(f[k])}" autocomplete="off"></div>`;
  return `<div class="box" style="margin-top:14px"><h2>Create a new instance</h2>
   <p class="fog" style="font-size:12.5px;margin:0 0 12px">It starts with one owner, one product and the default policies, and has its own people, projects, Today items and decisions. Its owner signs in at its own link; you are not on it unless you name yourself.</p>
   <form class="tm-form" data-ic-form>
    ${fld("name","Instance name","text","Northwind Lab")}${fld("productName","First product","text","Ledger Lite")}
    ${fld("ownerName","Owner name","text","Sam Lee")}${fld("ownerEmail","Owner email","email","sam@example.com")}
    <label class="check" style="grid-column:1/-1;font-size:12.5px;display:flex;gap:8px;align-items:center"><input type="checkbox" data-ic-sample ${f.sample?"checked":""}> <span>Add sample items, projects and an agent for the first product. Its owner keeps or removes them on Today.</span></label>
    <div class="tm-chips" style="align-self:end"><button type="submit" class="btn primary" ${IC.busy?"disabled":""} ${T("Create the instance with this owner and first product.")}>Create instance</button></div>
   </form>
   ${IC.made?`<p class="ok" style="font-size:12.5px;margin:8px 0 0" role="status">Created ${esc(IC.made.name)}. ${esc(IC.made.owner)} signs in at <a href="/i/${encodeURIComponent(IC.made.id)}/">/i/${esc(IC.made.id)}/</a>.</p>`:""}
   ${IC.err?`<p style="color:#f3a3a3;font-size:12.5px;margin:8px 0 0" role="alert">${esc(IC.err)}</p>`:""}</div>`;
}
document.addEventListener("input",e=>{const k=e.target.dataset?.icF;if(k)IC.f[k]=e.target.value});
document.addEventListener("change",e=>{if(e.target.matches?.("[data-ic-sample]"))IC.f.sample=e.target.checked});
document.addEventListener("submit",e=>{
  if(!e.target.closest("[data-ic-form]"))return;
  e.preventDefault();
  if(IC.busy)return;
  IC.busy=true;IC.err="";IC.made=null;render();
  ffPostJson("api/instances",IC.f)
    .then(b=>{IC.busy=false;IC.made=b.created;IC.f={name:"",productName:"",ownerName:"",ownerEmail:"",sample:true};instList={instances:b.instances,current:b.current};ffToast("Instance created.");render()})
    .catch(err=>{IC.busy=false;IC.err=err.message;render()});
});

/* ---------- Starter content banner: the owner of a new instance removes or keeps its sample content ---------- */
var starterBusy=false;  // var: the first render() calls starterBanner() before this file's own statements
function starterBanner(){
  if(!DATA.starter||!dlOwner())return "";
  const dis=starterBusy?"disabled":"";
  return `<div class="banner starter-banner" data-starter-banner role="status"><span><b style="color:var(--paper)">Starter content.</b> This instance has sample items, projects and an agent for its first product. Remove them, or keep them as your own.</span><span class="starter-acts"><button type="button" class="btn sm" data-starter="remove" ${dis}>Remove sample content</button><button type="button" class="btn sm" data-starter="keep" ${dis}>Keep it</button></span></div>`;
}
function starterPost(action){
  if(starterBusy)return;
  starterBusy=true;renderPreservingDraft();
  ffPostJson("api/starter",{action})
    .then(b=>{starterBusy=false;DATA.starter=false;
      const r=b.removed||{},has=(list,id)=>(list||[]).includes(id);  // the built page lists them until the next build
      DATA.levers=DATA.levers.filter(l=>!has(r.items,l.id));const at=new Date().toISOString();DATA.projects=DATA.projects.map(p=>has(r.projects,p.id)&&!p.closedAt?{...p,closedAt:at,closeNote:"Sample content removed."}:p);DATA.agents=DATA.agents.filter(a=>!has(r.agents,a.hc));
      render();const kept=(r.kept||[]).length;ffToast(action!=="remove"?"Sample content kept.":"Sample content removed. The policies and the product stay"+(kept?`, and ${kept===1?"a sample project you used stays":"the sample projects you used stay"} open.`:"."));pollInbox()})
    .catch(err=>{starterBusy=false;
      if(err.status===400&&/no sample content/.test(err.message)){DATA.starter=false;render();ffToast("The sample content was already removed or kept.");return}  // a page built before that
      renderPreservingDraft();ffToast(err.message||"The server did not answer",false,true)});
}
document.addEventListener("click",e=>{const b=e.target.closest?.("[data-starter]");if(b)starterPost(b.dataset.starter)});
