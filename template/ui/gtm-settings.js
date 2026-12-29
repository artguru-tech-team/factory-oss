
/* ---------- Settings > Packs and Settings > Integrations (GTM phase 2) ---------- */
var gtmUI;  // var: render() may run in minimal vm or before this file's statements
function gtmState(){return gtmUI||(gtmUI={data:null,core:null,off:false,loaded:false,loading:false,err:"",busy:false,connectId:null,keyDraft:"",keyErr:""})}
const GTM_OFF="The GTM pack is off for every product. Switch it on for a product in Settings > Packs.";
function gtmLoad(){
  const s=gtmState();
  if(s.loading)return;
  s.loading=true;s.err="";s.off=false;
  // core route: Settings > Packs must still switch packs while /api/gtm answers 404 (gtm off for every product)
  Promise.all([pmFetch("api/gtm").then(d=>{s.data=d},e=>{s.data=null;if(e.body?.packOff)s.off=true;else s.err=e.message||"Failed to load GTM state"}),
    pmFetch("api/packs").then(d=>{s.core=d.packs||[]},()=>{s.core=null})])
    .then(()=>{s.loaded=true;if(s.off)s.err=GTM_OFF})
    .finally(()=>{s.loading=false;if(["gtm-packs","gtm-integrations","gtm-agent","gtm-overview","gtm-batch","gtm-focus"].includes(route.view))renderPreservingDraft()});
}
function gtmPost(body,okMsg,onOk){
  const s=gtmState();
  if(s.busy)return;
  s.busy=true;s.keyErr="";renderPreservingDraft();
  ffPostJson("api/gtm",body).then(b=>{
    if(b.gtm)s.data=b.gtm;
    s.loaded=true;
    if(body.action==="integration"&&body.op==="connect"){
      const st=b.integration?.state;
      if(st==="connected"){s.connectId=null;s.keyDraft="";toast(okMsg)}
      else{s.connectId=null;s.keyDraft="";toast(`${b.integration?.name||body.id}: ${st||"unreachable"}`,false,"warn")}
    }else{
      if(body.action==="integration"&&body.op==="disconnect"){s.connectId=null;s.keyDraft=""}
      if(onOk)onOk(b);
      if(okMsg)toast(okMsg);
    }
  }).catch(e=>{
    if(s.connectId)s.keyErr=e.message;
    toast("Not saved: "+e.message,false,true);
  }).finally(()=>{s.busy=false;renderPreservingDraft()});
}
function gtmIntMap(d){return Object.fromEntries((d?.integrations||[]).map(i=>[i.id,i]))}
function gtmCorePacks(s){
  const prods=Object.entries(DATA.products||{});
  const cards=(s.core||[]).filter(k=>k.ok).map(k=>{
    const onSet=new Set(k.on_products||[]);
    const matrix=prods.length?`<div class="gtm-matrix">${prods.map(([pid,po])=>{
      const on=onSet.has(pid);
      return `<div class="gtm-mrow"><span>${esc(po.name||pid)}</span><button type="button" class="gtm-sw" role="switch" aria-checked="${on}" aria-label="${esc(k.name)} for ${esc(po.name||pid)}" data-gtm-pack="${esc(k.name)}" data-gtm-prod="${esc(pid)}" data-gtm-on="${on?0:1}" ${s.busy?"disabled":""}></button></div>`;
    }).join("")}</div>`:`<p class="gtm-fallback">No product yet. Add one in Settings &gt; Products &amp; sources.</p>`;
    return `<section class="gtm-card" aria-labelledby="gtm-pk-${esc(k.name)}"><div class="gtm-card-h"><h3 id="gtm-pk-${esc(k.name)}">${esc(k.name)}</h3></div><div><p class="gtm-lbl">Switched on for</p>${matrix}</div></section>`;
  }).join("");
  return `<div class="gtm-head"><h1>Packs</h1><p>A pack is a set of jobs. Switch each pack on for the products that need it.</p></div><div class="gtm-banner info"><div>GTM is off for every product. Switch it on for one to see what each pack does and the tools it uses.</div></div><div class="gtm-grid two">${cards}</div>`;
}
function viewGtmPacks(){
  const s=gtmState();
  if(s.off&&s.core)return gtmCorePacks(s);
  if(s.err)return `<div class="gtm-banner stop" role="alert"><div><b>Could not load packs.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return skelBox("Loading packs");
  const d=s.data,ints=gtmIntMap(d),prods=Object.entries(DATA.products||{});
  const cards=(d.packs||[]).map(k=>{
    const onSet=new Set(k.products||[]),n=onSet.size,later=Boolean(k.later);
    const miss=(k.ints||[]).filter(id=>ints[id]?.state!=="connected"&&id!=="buffer");
    const matrix=later?`<p class="gtm-fallback">Built in: always on for every product. It becomes a pack you can switch per product later.</p>`
      :prods.length?`<div class="gtm-matrix">${prods.map(([pid,po])=>{
        const on=onSet.has(pid);
        return `<div class="gtm-mrow"><span>${esc(po.name||pid)}</span><button type="button" class="gtm-sw" role="switch" aria-checked="${on}" aria-label="${esc(k.name)} for ${esc(po.name||pid)}" data-gtm-pack="${esc(k.id)}" data-gtm-prod="${esc(pid)}" data-gtm-on="${on?0:1}" ${s.busy?"disabled":""}></button></div>`;
      }).join("")}</div>`:`<p class="gtm-fallback">No product yet. Add one in Settings &gt; Products &amp; sources.</p>`;
    const badge=later?'<span class="gtm-badge">Built in</span>'
      :`<span class="gtm-badge on">Enforced</span><span class="gtm-badge sp ${n?"on":"off"}">${n} of ${prods.length} product${prods.length===1?"":"s"}</span>`;
    return `<section class="gtm-card" aria-labelledby="gtm-pk-${esc(k.id)}">
      <div class="gtm-card-h"><h3 id="gtm-pk-${esc(k.id)}">${esc(k.name)}</h3>${k.isNew?'<span class="gtm-badge new">New</span>':""}${badge}</div>
      <p class="gtm-purpose">${esc(k.purpose)}</p>
      <div><p class="gtm-lbl">${later?"Availability":"Switched on for"}</p>${matrix}</div>
      <div class="gtm-two-col"><div><p class="gtm-lbl">Does alone</p><ul class="gtm-tight ok">${(k.alone||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></div><div><p class="gtm-lbl">Needs your OK</p><ul class="gtm-tight ask">${(k.ask||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></div></div>
      <div><p class="gtm-lbl">Uses</p><div class="gtm-chips">${(k.ints||[]).map(id=>{
        const ok=ints[id]?.state==="connected";
        return `<span class="gtm-badge ${ok?"on":""}"><span class="gtm-dot ${ok?"g":""}"></span>${esc(ints[id]?.name||id)}</span>`;
      }).join("")}</div>${miss.length?`<p class="gtm-fallback" style="margin-top:6px">Works without ${esc(miss.map(id=>ints[id]?.name||id).join(", "))}, with manual steps. <a class="linkbtn" href="${navHref(route.product,"settings","integrations")}">See what you gain</a></p>`:""}</div>
    </section>`;
  }).join("");
  const agBanner=`<div class="gtm-banner info" style="align-items:center"><div class="grow"><b>Let an agent set up the packs.</b><br><span class="fog">It reads the repo and your analytics, finds out if the product is a new launch or already live, and proposes which packs to switch on. You only approve.</span></div><a class="btn sm" href="${navHref(route.product,"settings","agent")}" data-gtm-ag-go="run">Let the agent set this up</a></div>`;
  return `<div class="gtm-head"><h1>Packs</h1><p>A pack is a set of jobs. Switch each pack on for the products that need it. Each pack lists the tools it uses and what it does without asking.</p></div>${agBanner}<div class="gtm-grid two">${cards}</div>`;
}
function viewGtmIntegrations(){
  const s=gtmState();
  if(s.err)return `<div class="gtm-banner stop" role="alert"><div><b>Could not load integrations.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return skelBox("Loading integrations");
  const d=s.data,ints=d.integrations||[],byId=gtmIntMap(d),packs=d.packs||[],prio=d.priority||[];
  const nc=ints.filter(i=>i.state!=="connected"&&i.mode!=="later"&&!(i.alt&&byId[i.alt]?.state==="connected"));
  const top=prio.map(id=>nc.find(i=>i.id===id)).filter(Boolean).slice(0,3);
  const ban=top.length?`<div class="gtm-banner info" role="status"><div><b>Connect these ${top.length} to unlock ${esc(top.map(i=>i.unlock).join(", ").replace(/, ([^,]*)$/," and $1"))}.</b><br><span class="fog">${esc(top.map(i=>i.name).join(", "))}. Everything still works by hand until then.</span></div></div>`
    :`<div class="gtm-banner info" role="status"><div><b>Everything the packs need is connected.</b> Sellbird is the only one left, and it is not available yet.</div></div>`;
  const cards=ints.map(i=>{
    const st=i.state||"not-connected",conn=st==="connected",down=st==="unreachable",wait=st==="awaiting-owner";
    const users=packs.filter(k=>(k.ints||[]).includes(i.id));
    const badge=i.mode==="later"?'<span class="gtm-badge warn">Later</span>'
      :down?'<span class="gtm-badge bad"><span class="gtm-dot r"></span>Unreachable</span>'
      :wait?'<span class="gtm-badge warn"><span class="gtm-dot o"></span>Awaiting owner</span>'
      :conn?'<span class="gtm-badge on"><span class="gtm-dot g"></span>Connected</span>'
      :'<span class="gtm-badge"><span class="gtm-dot"></span>Not set up</span>';
    const acts=i.mode==="later"?"":i.mode==="consent"
      ?(wait||conn?`<button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Check</button><button class="btn sm" type="button" data-gtm-int-op="disconnect" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>${wait?"Cancel":"Disconnect"}</button>`
        :`<button class="btn sm" type="button" data-gtm-int-op="request-consent" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Request consent</button>`)
      :(conn?`<button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Check</button><button class="btn sm" type="button" data-gtm-int-op="disconnect" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Disconnect</button>`
        :down?`<button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Retry</button><button class="btn sm" type="button" data-gtm-int-op="disconnect" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Disconnect</button>`
        :`<a class="btn sm" href="${navHref(route.product,"settings","agent")}" data-gtm-ag-go="in:${esc(i.id)}">Let the agent connect it</a><button class="btn sm" type="button" data-gtm-open-connect="${esc(i.id)}" ${s.busy?"disabled":""}>Connect</button>`);
    const connForm=s.connectId===i.id?`<form class="gtm-connect" data-gtm-connect-form="${esc(i.id)}">
      <label class="gtm-lbl" for="gtm-key-${esc(i.id)}">Secret name in secrets/ (value never stored here)</label>
      <div class="gtm-acts"><input class="gtm-in" id="gtm-key-${esc(i.id)}" type="text" value="${esc(s.keyDraft)}" placeholder="${esc(i.defaultKey||"secret-name")}" autocomplete="off"><button class="btn sm primary" type="submit" ${s.busy?"disabled":""}>Save &amp; check</button><button class="btn sm" type="button" data-gtm-connect-cancel ${s.busy?"disabled":""}>Cancel</button></div>
      <p class="gtm-fallback">Run <code>factory secret set ${esc(s.keyDraft||i.defaultKey||"<name>")}</code> first.</p>
      ${s.keyErr?`<p class="gtm-err" role="alert">${esc(s.keyErr)}</p>`:""}
    </form>`:"";
    const stBan=down?`<div class="gtm-banner stop" role="alert"><div class="grow"><b>${esc(i.name)} does not answer.</b> ${esc(i.error?`Check said: ${i.error.replace(/[.\s]+$/,"")}.`:"Check failed.")} ${esc(i.fb)}</div><button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(i.id)}" ${s.busy?"disabled":""}>Retry</button></div>`
      :wait?`<div class="gtm-banner warn" role="status"><div class="grow"><b>Needs your click on the vendor page.</b>${i.askItem?` Inbox item <span class="gtm-code">${esc(i.askItem)}</span> is waiting.`:""} Grant access on ${esc(i.name)}, then click Check.</div></div>`:"";
    const gain=conn?`<p class="gtm-fallback">If you disconnect: ${esc(i.fb)}</p>`
      :`<div class="gtm-gain"><b>${i.mode==="later"?"What you will gain":"What you gain by installing "+esc(i.name)}</b>${esc(i.gain[0])}.<ul>${(i.gain||[]).slice(1).map(g=>`<li>${esc(g)}</li>`).join("")}</ul></div><p class="gtm-fallback">Without it: ${esc(i.fb)}</p>`;
    return `<section class="gtm-card" data-gtm-int="${esc(i.id)}" aria-labelledby="gtm-in-${esc(i.id)}">
      <div class="gtm-card-h"><h3 id="gtm-in-${esc(i.id)}">${esc(i.name)}</h3>${badge}<span class="sp gtm-acts">${acts}</span></div>
      <p class="gtm-purpose">${esc(i.what)}${i.keyName&&st!=="not-connected"?` <span class="gtm-code">${esc(i.keyName)}</span>`:""}</p>
      ${connForm}${stBan}
      <div><p class="gtm-lbl">Used by</p><div class="gtm-chips">${users.map(k=>`<span class="gtm-badge">${esc(k.name)}</span>`).join("")}</div></div>
      ${gain}
      <details class="gtm-steps"><summary>Connect steps</summary><ol>${(i.steps||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ol>${i.mode==="later"?"":`<p style="margin-top:6px"><span class="fog">URL: </span><code class="gtm-code">${esc(i.url)}</code></p>`}</details>
    </section>`;
  }).join("");
  const agBan=`<div class="gtm-banner" style="align-items:center"><div class="grow"><b>Not sure what to connect?</b><br><span class="fog">The agent checks your setup and proposes what to connect for each product. When a vendor page needs your click, you click Allow. You type nothing.</span></div><a class="btn sm" href="${navHref(route.product,"settings","agent")}" data-gtm-ag-go="run">Let the agent set this up</a></div>`;
  return `<div class="gtm-head"><h1>Integrations</h1><p>Tools the packs can use. Connect only what you want. Each pack has a manual fallback.</p></div>${ban}${agBan}<div class="gtm-grid two">${cards}</div>`;
}
document.addEventListener("click",e=>{
  const s=gtmState();
  if(e.target.closest("[data-gtm-reload]")){s.loaded=false;gtmLoad();return}
  const pk=e.target.closest("[data-gtm-pack]");
  if(pk){
    const pack=pk.dataset.gtmPack,product=pk.dataset.gtmProd,on=pk.dataset.gtmOn==="1";
    if(s.busy)return;
    s.busy=true;renderPreservingDraft();
    ffPostJson("api/packs",{pack,product,on}).then(()=>{toast(`${pack} ${on?"on":"off"} for ${DATA.products[product]?.name||product}`)},
      e=>toast("Not saved: "+e.message,false,true)).finally(()=>{s.busy=false;gtmLoad()});
    return;
  }
  const oc=e.target.closest("[data-gtm-open-connect]");
  if(oc){
    const id=oc.dataset.gtmOpenConnect,cur=gtmIntMap(s.data)[id];
    s.connectId=id;s.keyDraft=cur?.keyName||cur?.defaultKey||"";s.keyErr="";renderPreservingDraft();
    document.getElementById("gtm-key-"+id)?.focus();return;
  }
  if(e.target.closest("[data-gtm-connect-cancel]")){s.connectId=null;s.keyErr="";renderPreservingDraft();return}
  const opBtn=e.target.closest("[data-gtm-int-op]");
  if(opBtn){
    const op=opBtn.dataset.gtmIntOp,id=opBtn.dataset.gtmId;
    const prod=route.product&&route.product!=="all"?route.product:Object.keys(DATA.products||{})[0];
    gtmPost({action:"integration",op,id,...(op==="request-consent"&&prod?{product:prod}:{})},`${id}: ${op}`);
  }
});
document.addEventListener("input",e=>{
  if(e.target.id&&e.target.id.startsWith("gtm-key-"))gtmState().keyDraft=e.target.value;
});
document.addEventListener("submit",e=>{
  const f=e.target.closest("[data-gtm-connect-form]");
  if(!f)return;
  e.preventDefault();
  const id=f.dataset.gtmConnectForm,keyName=(gtmState().keyDraft||"").trim();
  if(!keyName){gtmState().keyErr="Enter the secret name in secrets/.";renderPreservingDraft();return}
  gtmPost({action:"integration",op:"connect",id,keyName},`${id} connected`);
});
