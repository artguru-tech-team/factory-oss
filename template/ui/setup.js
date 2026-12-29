/* ---------- Settings > Products & sources: the factory doctor checklist (factory/doctor.py), GitHub access (added instances), the products, the growth metric sources ----------
   Functions only: a new instance opens on this page, so its first render() runs before this file's own statements. */
var setupUI;  // var with no value, for the same reason
var ghUI;
function setupState(){return setupUI||(setupUI={data:null,err:"",busy:false})}
function ghState(){return ghUI||(ghUI={data:null,err:"",loading:false,saving:false,checking:false,removing:false,replacing:false,removed:false,saveErr:"",checkErr:"",checkRejected:false,repoErr:"",repoBusy:false,repoDraft:"",repoProd:""})}
function ghTokenUrl(){return "https://github.com/settings/personal-access-tokens/new"}
function ghNeeds(){return ["Read access to pull requests, issues and contents.","Issue write, only where the owner wants intake to open issues."]}
function ghLoad(force=false){
  if(DATA.machineRoutes!==false)return;
  const s=ghState();
  if(!force&&(s.data||s.err||s.loading))return;
  s.loading=true;s.err="";
  if(force&&route.view==="setup")renderPreservingDraft();
  pmFetch("api/github-access").then(d=>{
    s.data=d;s.err="";
    if(d&&d.productRepos)DATA.productRepos=d.productRepos;
    DATA.githubAllowed=Boolean(d&&d.connected);
    if(!s.repoProd&&d&&Array.isArray(d.products)&&d.products.length)s.repoProd=d.products[0].key;
  },e=>{s.err=e.message||"Could not load GitHub access"}).finally(()=>{
    s.loading=false;
    if(route.view==="setup")renderPreservingDraft();
  });
}
function ghAgo(iso){
  if(!iso)return "";
  const ms=Date.parse(iso);
  if(!Number.isFinite(ms))return iso;
  const m=Math.max(0,Math.round((Date.now()-ms)/60000));
  if(m<1)return "just now";
  if(m<60)return `${m} minute${m===1?"":"s"} ago`;
  const h=Math.round(m/60);
  if(h<24)return `${h} hour${h===1?"":"s"} ago`;
  const d=Math.round(h/24);
  return `${d} day${d===1?"":"s"} ago`;
}
// the checks can call the network: the page shows the last run, and only the button (or a first visit, when none ran yet) starts one
function setupRun(){
  if(DATA.machineRoutes===false)return;
  const s=setupState();
  if(s.busy)return;
  s.busy=true;s.err="";
  if(route.view==="setup")render();
  pmPostTo("api/doctor",{}).then(d=>{s.data=d},e=>{s.err=e.message}).finally(()=>{s.busy=false;if(route.view==="setup")render()});
}
// a run another tab or an earlier load started: ask again every 2 s while this page is open, so the result shows and Refresh comes back
function setupPoll(){
  if(DATA.machineRoutes===false)return;
  const s=setupState();
  if(s.poll||!(s.data&&s.data.running))return;
  s.poll=setTimeout(()=>{
    s.poll=null;
    if(route.view!=="setup"||s.busy)return;
    pmFetch("api/doctor").then(d=>{s.data=d},()=>{}).finally(()=>{if(route.view==="setup")render()});
  },2000);
}
function setupLoad(){
  if(DATA.machineRoutes===false){ghLoad();return;}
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
function ghCard(){
  if(DATA.machineRoutes!==false){
    return `<div class="box" data-testid="gh-card" style="margin-top:16px">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:8px">
        <b style="color:var(--paper)">GitHub access</b>
        <span class="badge rec">Machine login</span>
      </div>
      <div class="fog" style="font-size:13px">This instance uses the machine’s GitHub login. There is no token to manage here.</div>
    </div>`;
  }
  const s=ghState(),d=s.data;
  const headBase=`<div><b style="color:var(--paper)">GitHub access</b><div class="fog" style="font-size:12px;margin-top:2px">Used by this instance only. Other instances never share it.</div></div>`;
  if(s.loading&&!d){
    return `<div class="box" data-testid="gh-card" style="margin-top:16px">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:10px">${headBase}<span class="badge">Loading…</span></div>
      <div class="fog" style="font-size:13px">Checking GitHub access…</div>
    </div>`;
  }
  if(s.err&&!d){
    return `<div class="box" data-testid="gh-card" style="margin-top:16px">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:10px">${headBase}<span class="badge rb">Error</span></div>
      <div class="banner stop" role="alert" style="margin:0 0 10px">${esc(s.err)}</div>
      <button type="button" class="btn sm" data-act="gh-reload">Retry</button>
    </div>`;
  }
  const repos=(d&&Array.isArray(d.repos))?d.repos:[];
  const hiddenRepos=repos.filter(r=>r.visible===false).map(r=>r.repo);
  const connected=Boolean(d&&d.connected);
  const canEdit=Boolean(d&&d.canEdit);
  const login=d&&d.login?d.login:"";
  const isRejected=connected&&(s.checkRejected||Boolean(d&&d.rejected));
  const rejectMsg=s.checkErr||(d&&d.rejected&&d.error)||"";
  const savedText=d&&d.savedAt?ghAgo(d.savedAt):"";
  const stateBadge=s.saving||s.checking?`<span class="badge">Checking…</span>`
    :isRejected?`<span class="badge rb">Rejected</span>`
    :connected&&hiddenRepos.length?`<span class="badge warn">Needs attention</span>`
    :connected?`<span class="badge rec">Connected</span>`
    :s.saveErr?`<span class="badge rb">Rejected</span>`
    :`<span class="badge warn">Not connected</span>`;
  const head=`<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:10px">${headBase}${stateBadge}</div>`;

  if(!canEdit){
    const connText=login?`Connected as <b style="color:var(--paper)">${esc(login)}</b>`:`<b style="color:var(--paper)">Connected</b>`;
    const note=connected
      ?(isRejected
        ?`<div class="banner stop" role="alert" data-testid="gh-rejected" style="margin:0"><b style="color:var(--paper)">GitHub rejected the saved token.</b> ${esc(rejectMsg)}</div>`
        :`<div class="banner" data-testid="gh-connected" style="margin:0;${hiddenRepos.length?"box-shadow:inset 0 0 0 1px rgba(242,153,74,.5)":"box-shadow:inset 0 0 0 1px rgba(39,166,68,.4);background:rgba(39,166,68,.07)"}">${connText}${savedText?`, saved ${esc(savedText)}`:""}.${!login?" Check again (owner) to refresh the GitHub login.":""}${hiddenRepos.length?` The token cannot see <b style="color:var(--paper)">${esc(hiddenRepos.join(", "))}</b>.`:""}</div>`)
      :`<div class="banner warn" data-testid="gh-not-connected" style="margin:0"><b style="color:var(--paper)">Not connected.</b> GitHub pages (board, pull requests, cost history) show no data until an owner adds a token.</div>`;
    return `<div class="box" data-testid="gh-card" style="margin-top:16px">${head}${note}<p class="fog" style="font-size:12px;margin:8px 0 0">Only owners can add, replace or remove the token.</p></div>`;
  }

  const form=label=>`<form id="ghForm" autocomplete="off" style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap">
      <div class="fld" style="flex:1 1 200px;min-width:0"><label for="ghToken">${label}</label>
        <input id="ghToken" name="token" type="password" autocomplete="new-password" spellcheck="false" placeholder="github_pat_…" required ${s.saving?"disabled":""}></div>
      <button type="submit" class="btn primary" ${s.saving?"disabled":""}>${s.saving?"Saving…":"Save token"}</button>
      ${s.replacing?`<button type="button" class="btn" data-act="gh-cancel" ${s.saving?"disabled":""}>Cancel</button>`:""}
    </form>
    <p class="fog" style="font-size:12px;margin:8px 0 0"><a href="${ghTokenUrl()}" target="_blank" rel="noopener" style="color:var(--lime)">Create a fine-grained token on GitHub ↗</a> · Write-only: after saving, the page never shows the token again.</p>`;
  const needs=`<ul style="margin:0 0 12px;padding-left:18px;color:var(--mist);font-size:13px">${ghNeeds().map(n=>`<li style="margin:2px 0">${n}</li>`).join("")}</ul>`;

  let body="";
  if(s.saving){
    body=`<div class="banner" role="status" data-testid="gh-saving" style="margin:0 0 12px"><span class="pm-spin" aria-hidden="true" style="display:inline-block;vertical-align:-2px;margin-right:6px"></span>Checking the token with GitHub and against ${repos.length} repo${repos.length===1?"":"s"}…</div>`+form(s.replacing?"New fine-grained token":"Fine-grained token");
  }else if(connected&&!s.replacing){
    const connText=login?`Connected as <b style="color:var(--paper)">${esc(login)}</b>`:`<b style="color:var(--paper)">Connected</b>`;
    body=`<div class="banner" data-testid="gh-connected" style="margin:0 0 12px;box-shadow:inset 0 0 0 1px rgba(39,166,68,.4);background:rgba(39,166,68,.07)">${connText}${savedText?`, saved ${esc(savedText)}`:""}.</div>`;
    if(isRejected){
      body+=`<div class="banner stop" role="alert" data-testid="gh-rejected" style="margin:0 0 12px"><b style="color:var(--paper)">GitHub rejected the saved token.</b> ${esc(rejectMsg)}</div>`;
    }else if(s.checkErr){
      body+=`<div class="banner stop" role="alert" data-testid="gh-check-err" style="margin:0 0 12px"><b style="color:var(--paper)">Could not check the saved token.</b> ${esc(s.checkErr)}</div>`;
    }
    if(!login&&!isRejected){
      body+=`<div class="banner warn" role="status" data-testid="gh-login-unchecked" style="margin:0 0 12px"><b style="color:var(--paper)">Connected</b> without a verified GitHub login. Use <b style="color:var(--paper)">Check again</b> to refresh it.
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap"><button type="button" class="btn sm" data-act="gh-recheck"${s.checking?" disabled":""}>${s.checking?"Checking…":"Check again"}</button></div></div>`;
    }
    if(hiddenRepos.length){
      body+=`<div class="banner warn" role="alert" data-testid="gh-hidden" style="margin:0 0 12px"><b style="color:var(--paper)">The token cannot see ${esc(hiddenRepos.join(", "))}.</b> Open the token on GitHub, add ${hiddenRepos.length===1?"this repository":"these repositories"} under “Repository access”, and give it read access to pull requests, issues and contents. Then check again.
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap"><a class="btn sm" href="${ghTokenUrl()}" target="_blank" rel="noopener">Open GitHub ↗</a><button type="button" class="btn sm" data-act="gh-recheck"${s.checking?" disabled":""}>${s.checking?"Checking…":"Check again"}</button></div></div>`;
    }
    const unchecked=repos.filter(r=>r.visible==null);
    if(unchecked.length&&login){  // a check that timed out or hit a limit: say why, offer a retry
      body+=`<div class="banner warn" role="status" data-testid="gh-unchecked" style="margin:0 0 12px"><b style="color:var(--paper)">Not checked yet:</b> ${unchecked.map(r=>`<span class="mono">${esc(r.repo)}</span>${r.error?` (${esc(r.error)})`:""}`).join(", ")}
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap"><button type="button" class="btn sm" data-act="gh-recheck"${s.checking?" disabled":""}>${s.checking?"Checking…":"Check again"}</button></div></div>`;
    }
    body+=`<div style="display:flex;gap:8px;flex-wrap:wrap"><button type="button" class="btn" data-act="gh-replace">Replace token</button><button type="button" class="btn danger" data-act="gh-remove"${s.removing?" disabled":""}>${s.removing?"Removing…":"Remove"}</button></div>`;
  }else{
    if(s.saveErr){
      body+=`<div class="banner stop" role="alert" data-testid="gh-rejected" style="margin:0 0 12px"><b style="color:var(--paper)">${s.rejected?`GitHub rejected ${s.replacing?"the new":"this"} token.`:`${s.replacing?"The new token was":"The token was"} not saved.`}</b> ${esc(s.saveErr)}</div>`;
    }
    if(s.removed&&!s.replacing){
      body+=`<div class="banner warn" role="status" data-testid="gh-removed" style="margin:0 0 12px"><b style="color:var(--paper)">Token removed.</b> It is deleted from this instance. GitHub pages now show no data until a new token is saved.</div>`;
    }
    if(d&&d.unreadable&&!s.replacing){
      body+=`<div class="banner stop" role="alert" style="margin:0 0 12px">${esc(d.unreadable)}</div>`;
    }
    if(s.replacing){
      body+=`<div class="banner" role="status" style="margin:0 0 12px">The current token${login?` (<b style="color:var(--paper)">${esc(login)}</b>)`:""} stays in use until the new one is accepted.</div>`;
    }else{
      body+=`<p style="margin:0 0 6px;color:var(--mist);font-size:13px"><b style="color:var(--paper)">Nothing is connected.</b> Without a token this instance shows no pull requests, no board and no cost history. Each repo needs:</p>`+needs;
    }
    body+=form(s.replacing?"New fine-grained token":"Fine-grained token");
  }
  return `<div class="box" data-testid="gh-card" style="margin-top:16px">${head}${body}</div>`;
}
function setupProducts(){
  const keys=Object.keys(DATA.products);
  if(!keys.length)return `<div class="box"><b style="color:var(--paper)">No product yet.</b><div class="fog" style="margin-top:4px">A product is what the factory works on: its repos and workspaces. Add the first with <span class="mono">factory product set &lt;key&gt; --name &lt;name&gt; --workspace &lt;path&gt; --repo &lt;owner/repo&gt;</span>, then Refresh the checklist.</div></div>`;
  if(DATA.machineRoutes!==false){
    return `<div class="box" style="padding:0">${keys.map(k=>{const n=DATA.projects.filter(p=>p.product===k).length;
      return `<div class="chk-row"><div class="main"><b>${esc(DATA.products[k].name)}</b> <span class="mono fog">${esc(k)}</span><div class="fog">${n} project${n===1?"":"s"}</div></div></div>`}).join("")}</div>`;
  }
  const s=ghState(),d=s.data,canEdit=Boolean(d&&d.canEdit),connected=Boolean(d&&d.connected);
  const products=(d&&Array.isArray(d.products))?d.products:keys.map(k=>({key:k,name:DATA.products[k].name||k}));
  const repos=(d&&Array.isArray(d.repos))?d.repos:keys.flatMap(k=>(DATA.productRepos?.[k]||[]).map(r=>({product:k,productName:DATA.products[k].name||k,repo:r,visible:null})));
  const rows=[];
  for(const p of products){
    const mine=repos.filter(r=>r.product===p.key);
    if(!mine.length){
      rows.push(`<tr><td style="color:var(--paper);font-weight:510">${esc(p.name)}</td><td class="fog">No repo yet</td><td><span class="badge">—</span></td>${canEdit?"<td></td>":""}</tr>`);
      continue;
    }
    for(const r of mine){
      const st=!d?"<span class=\"badge\">Checking…</span>"
        :!connected?"<span class=\"badge\">No token</span>"
        :r.visible===true?"<span class=\"badge rec\">Visible</span>"
        :r.visible===false?"<span class=\"badge rb\">Token cannot see it</span>"
        :`<span class="badge" title="${esc(r.error||"Not checked yet")}">Not checked</span>`;
      rows.push(`<tr><td style="color:var(--paper);font-weight:510">${esc(r.productName)}</td><td class="mono">${esc(r.repo)}</td><td>${st}</td>${canEdit?`<td style="text-align:right"><button type="button" class="btn sm danger" data-act="repo-remove" data-product="${esc(r.product)}" data-repo="${esc(r.repo)}" aria-label="Remove ${esc(r.repo)}">Remove</button></td>`:""}</tr>`);
    }
  }
  const selProd=products.some(p=>p.key===s.repoProd)?s.repoProd:(products[0]?.key||"");
  const addForm=canEdit&&products.length?`<form id="repoForm" autocomplete="off" style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;padding:12px 14px;border-top:.5px solid var(--graphite)">
      <div class="fld" style="flex:1 1 200px;min-width:0"><label for="repoName">Add a repo to a product</label>
        <input id="repoName" name="repo" placeholder="owner/name, e.g. acme/app" required maxlength="100" spellcheck="false" value="${esc(s.repoDraft||"")}" ${s.repoBusy?"disabled":""}></div>
      <div class="fld" style="flex:0 1 180px;min-width:140px"><label for="repoProd">Product</label>
        <select id="repoProd" ${s.repoBusy?"disabled":""}>${products.map(p=>`<option value="${esc(p.key)}"${selProd===p.key?" selected":""}>${esc(p.name)}</option>`).join("")}</select></div>
      <button type="submit" class="btn primary" ${s.repoBusy?"disabled":""}>${s.repoBusy?"Checking…":"Add and check"}</button>
      ${s.repoErr?`<div style="flex:1 1 100%;color:var(--red);font-size:12px" role="alert" data-testid="repo-err">${esc(s.repoErr)}</div>`:""}
    </form>`:"";
  return `<div class="box" style="padding:0"><div style="overflow-x:auto;max-width:100%"><table class="tbl"><thead><tr><th>Product</th><th>Repo</th><th>GitHub access</th>${canEdit?"<th></th>":""}</tr></thead><tbody>${rows.join("")}</tbody></table></div>${addForm}</div>
    <p class="fog" style="font-size:12px;margin:8px 0 0">Products belong to the instance. Each product reads one or more GitHub repos. Repos are read with this instance’s own token only.</p>`;
}
function setupSources(){
  if(!Object.keys(DATA.products).length)return `<div class="fog">Metric sources are set per product, so there is none to show yet.</div>`;
  const d=grD();
  if(grOff)return `<div class="fog">The growth pack is off for every product, so no metric source is read. Turn it on with <span class="mono">factory pack on growth --product &lt;id&gt;</span>, then <button class="btn" type="button" data-gr-reload>Refresh</button></div>`;
  if(grError)return `<div class="pm-err"><span>Could not load the growth sources: ${esc(grError)}</span><button class="btn" type="button" data-gr-reload>Retry</button></div>`;
  if(grLoading||!d)return skelBox("Loading sources");
  const body=Object.keys(d.products).length?grSrc(d)
    :`<div class="box"><b style="color:var(--paper)">No metric source yet.</b><div class="fog" style="margin-top:4px">A source gives a product the metric the growth agent works on. Set one with <span class="mono">factory config set growth.source.&lt;product&gt;</span>.</div></div>`;
  return `<div class="chk-head" style="justify-content:flex-end"><button class="btn" type="button" data-gr-reload>Refresh</button></div>${body}`;
}
function viewSetup(){
  if(DATA.machineRoutes===false){
    return ghCard()+pageSec("products","Products",setupProducts())+pageSec("sources","Metric sources",setupSources());
  }
  return ghCard()+pageSec("checks","Setup checklist",setupChecklist())+pageSec("products","Products",setupProducts())+pageSec("sources","Metric sources",setupSources());
}
// Today on an instance with no product: say where to start
function setupBanner(){
  return Object.keys(DATA.products).length?"":`<div class="banner warn"><b style="color:var(--paper)">This factory has no product yet.</b> <a href="${hrefOf("all","agents","growth","src")}" style="text-decoration:underline;text-underline-offset:3px">Start with Settings &gt; Products &amp; sources</a>. It lists what is missing.</div>`;
}
function ghSyncAccess(d){
  const s=ghState();
  s.data=d;s.err="";
  if(d&&d.productRepos)DATA.productRepos=d.productRepos;
  DATA.githubAllowed=Boolean(d&&d.connected);
  if(!DATA.githubAllowed){
    DATA.prs={};
    if(DATA.board){DATA.board.cards=[];DATA.board.fetchedAt=null;DATA.board.githubAllowed=false;}
    boardLoaded=false;
  }
}
document.addEventListener("input",e=>{
  if(e.target.id==="repoName")ghState().repoDraft=e.target.value;
});
document.addEventListener("change",e=>{
  if(e.target.id==="repoProd")ghState().repoProd=e.target.value;
});
document.addEventListener("click",e=>{
  if(e.target.closest("[data-setup-run]")){setupRun();return;}
  const actBtn=e.target.closest("[data-act]");
  if(!actBtn)return;
  const act=actBtn.dataset.act,s=ghState();
  if(act==="gh-reload"){s.checkErr="";s.checkRejected=false;ghLoad(true);return;}
  if(act==="gh-replace"){s.replacing=true;s.saveErr="";s.removed=false;render();$("#ghToken")?.focus();return;}
  if(act==="gh-cancel"){s.replacing=false;s.saveErr="";render();return;}
  if(act==="gh-remove"){
    if(s.removing)return;
    s.removing=true;s.saveErr="";s.err="";render();
    ffPostJson("api/github-access",{action:"remove"}).then(d=>{
      s.removing=false;s.replacing=false;s.removed=true;s.checkErr="";s.checkRejected=false;ghSyncAccess(d);
      ffToast("Token removed from this instance.");render();
    },err=>{
      s.removing=false;render();ffToast(err.message||"Could not remove token",false,true);
    });
    return;
  }
  if(act==="gh-recheck"){
    if(s.checking)return;
    s.checking=true;s.checkErr="";s.checkRejected=false;render();
    ffPostJson("api/github-access",{action:"check"}).then(d=>{
      s.checking=false;s.checkErr="";s.checkRejected=false;ghSyncAccess(d);
      const hidden=(d.repos||[]).filter(r=>r.visible===false);
      ffToast(hidden.length?`Still cannot see ${hidden.map(r=>r.repo).join(", ")}.`:"The token can now see every repo.",false,Boolean(hidden.length));
      render();
    },err=>{
      s.checking=false;s.checkErr=err.message||"Could not check token";s.checkRejected=!!err.body?.rejected;
      render();
      ffToast(s.checkRejected?"GitHub rejected the saved token. Replace or remove it.":s.checkErr,false,true);
    });
    return;
  }
  if(act==="repo-remove"){
    const product=actBtn.dataset.product,repo=actBtn.dataset.repo;
    if(!product||!repo||s.repoBusy)return;
    s.repoBusy=true;s.repoErr="";renderPreservingDraft();
    ffPostJson("api/github-access",{action:"remove-repo",product,repo}).then(d=>{
      s.repoBusy=false;ghSyncAccess(d);
      ffToast(`Removed ${repo} from this instance.`);renderPreservingDraft();
    },err=>{
      s.repoBusy=false;s.repoErr=err.message||"Could not remove repo";renderPreservingDraft();
    });
  }
});
document.addEventListener("submit",e=>{
  if(e.target.id==="ghForm"){
    e.preventDefault();
    const s=ghState();
    if(s.saving)return;
    const inp=$("#ghToken");
    const token=inp?inp.value:"";
    if(inp)inp.value="";
    s.saving=true;s.saveErr="";s.removed=false;
    render();
    ffPostJson("api/github-access",{action:"save",token}).then(d=>{
      s.saving=false;s.replacing=false;s.saveErr="";s.checkErr="";s.checkRejected=false;s.removed=false;ghSyncAccess(d);
      const hidden=(d.repos||[]).filter(r=>r.visible===false);
      if(hidden.length){
        ffToast(`Saved as ${d.login}, but the token cannot see ${hidden.map(r=>r.repo).join(", ")}.`,false,true);
      }else{
        ffToast(`Connected as ${d.login}. GitHub data will load on the next refresh.`);
      }
      render();
    },err=>{
      s.saving=false;s.saveErr=err.message||"The token was not saved.";s.rejected=!!err.body?.rejected;
      render();
      ffToast(s.rejected?(s.replacing?"GitHub rejected the new token. The old one is still in use.":"Token rejected by GitHub. Nothing was saved."):(s.replacing?"The new token was not saved. The old one is still in use.":"Nothing was saved."),false,true);
    });
    return;
  }
  if(e.target.id==="repoForm"){
    e.preventDefault();
    const s=ghState();
    if(s.repoBusy)return;
    const repo=($("#repoName")?.value||s.repoDraft||"").trim();
    const product=$("#repoProd")?.value||s.repoProd||"";
    s.repoBusy=true;s.repoErr="";renderPreservingDraft();
    ffPostJson("api/github-access",{action:"add-repo",product,repo}).then(d=>{
      s.repoBusy=false;s.repoErr="";s.repoDraft="";ghSyncAccess(d);
      ffToast(`Added ${repo}. The token can read it.`);
      render();
    },err=>{
      s.repoBusy=false;s.repoErr=err.message||"Could not add repo.";
      renderPreservingDraft();
    });
  }
});
