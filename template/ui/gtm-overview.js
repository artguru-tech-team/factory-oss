/* ---------- GTM > Overview and Turn on GTM by hand dialog (GTM phase 4) ---------- */
var gtmSetupUI;
function gtmSetupState(){return gtmSetupUI||(gtmSetupUI={product:null,pos:"",cust:"",voice:"",goal:100,channels:["reddit","pitch","post"],err:""})}
const GTM_CIRCLES=[
  [1,"Friends and family","People who know you. Ask for the first sales and honest feedback."],
  [2,"Community","People in groups and threads where your customer already talks."],
  [3,"Strangers (cold)","People who have never heard of you. Needs cold email, so it comes last."],
];
const GTM_CHANNELS_LIST=[["reddit","Reddit replies"],["pitch","People to pitch"],["post","Social posts"],["community","Community servers"],["cold","Cold email (needs Sellbird, later)"]];
const GTM_VERDICT_HINT={
  scale:"Scale: the agent doubles daily actions here next week.",
  change:"Change: the agent tries a new angle and restarts the count.",
  kill:"Kill: the agent stops this channel and frees its slots.",
};
function gtmFmtN(n){return Number(n||0).toLocaleString("en-US")}
function gtmSetupOffEmpty(pid,pName){
  return `<div class="gtm-empty"><h3>GTM is off for ${esc(pName)}</h3><p>Switch it on to set the goal, the channels and the voice. The agent then prepares a daily batch for you to approve.</p><div class="gtm-acts" style="justify-content:center"><a class="btn primary" href="${navHref(pid,"settings","agent")}" data-gtm-ag-go="run">Let the agent set this up</a><button class="btn" type="button" data-gtm-open-setup="${esc(pid)}">Turn on GTM by hand</button><a class="btn" href="${navHref(pid,"settings","packs")}">Open Settings &gt; Packs</a></div></div>`;
}
function gtmSetupOpen(pid){
  const u=gtmSetupState(),cur=gtmState().data?.products?.[pid]?.context||{};
  Object.assign(u,{product:pid,pos:cur.positioning||"",cust:cur.customer||"",voice:cur.voice||"",goal:100,channels:["reddit","pitch","post"],err:""});
  gtmSetupRender();
  const dlg=document.getElementById("gtmSetupDlg");
  if(dlg&&!dlg.open)dlg.showModal();
  document.getElementById("gtmSetPos")?.focus();
}
function gtmSetupRender(){
  const dlg=document.getElementById("gtmSetupDlg");
  if(!dlg)return;
  const u=gtmSetupState(),s=gtmState(),pName=DATA.products?.[u.product]?.name||u.product||"";
  const ready=Boolean(u.pos.trim()&&u.cust.trim())&&!s.busy;
  dlg.innerHTML=`<form class="gtm-dlg-f" id="gtmSetupForm" method="dialog" novalidate>
    <div><h2 id="gtmSetupTitle">Turn on GTM for ${esc(pName)}</h2><p class="fog" style="margin:2px 0 0">Three short steps. You can change them later.</p></div>
    <div class="gtm-gain" style="display:grid;gap:6px"><b>Do not want to fill this in?</b><span>An agent can read the repo and your analytics, find out if ${esc(pName)} is a new launch or already live, and set up every field below. You only approve.</span><div class="acts"><button type="button" class="btn primary" data-gtm-agent-from-dlg="${esc(u.product)}">Let the agent set this up</button></div></div>
    <div class="gtm-pfield"><span class="flabel">1. Product context</span>
      <label class="gtm-lbl" for="gtmSetPos">Positioning</label><textarea class="gtm-ta" id="gtmSetPos" rows="2" placeholder="What it is, in one sentence" required>${esc(u.pos)}</textarea>
      <label class="gtm-lbl" for="gtmSetCust">Target customer</label><textarea class="gtm-ta" id="gtmSetCust" rows="2" placeholder="Who buys it" required>${esc(u.cust)}</textarea>
      <label class="gtm-lbl" for="gtmSetVoice">Voice</label><textarea class="gtm-ta" id="gtmSetVoice" rows="2" placeholder="How the drafts should sound">${esc(u.voice)}</textarea>
    </div>
    <div class="gtm-pfield"><label class="flabel" for="gtmSetGoal">2. Goal</label>
      <div class="gtm-acts"><span class="gtm-code">0</span><span class="fog">to</span><input class="gtm-in" id="gtmSetGoal" type="number" min="1" value="${esc(u.goal)}" style="width:100px;flex:none"><span class="gtm-hint">The Rule of 100 assumes 100.</span></div>
    </div>
    <div class="gtm-pfield"><span class="flabel">3. Channels</span>
      ${GTM_CHANNELS_LIST.map(([id,name])=>{
        const dis=id==="cold",chk=!dis&&u.channels.includes(id);
        return `<label class="gtm-chk ${dis?"dis":""}"><input type="checkbox" name="gtmSetCh" value="${esc(id)}" ${dis?"disabled":(chk?"checked":"")}> ${esc(name)}</label>`;
      }).join("")}
    </div>
    <p class="gtm-err" id="gtmSetErr" role="alert" ${u.err?"":"hidden"}>${esc(u.err)}</p>
    <div class="gtm-acts" style="justify-content:flex-end"><button type="button" class="btn" data-gtm-setup-cancel>Cancel</button><button type="submit" class="btn primary" id="gtmSetSubmit" ${ready?"":"disabled"}>${s.busy?"Saving...":"Turn on GTM"}</button></div>
  </form>`;
}
function viewGtmOverview(){
  const s=gtmState(),head=`<div class="gtm-head"><h1>GTM overview</h1></div>`;
  if(s.err)return head+`<div class="gtm-banner stop" role="alert"><div><b>Could not load GTM overview.</b> ${esc(s.err)}</div><button class="btn sm" type="button" data-gtm-reload>Retry</button></div>`;
  if(!s.data)return head+`<div class="gtm-grid">${[1,2,3].map(()=>`<div class="gtm-skel" aria-hidden="true"><i style="width:30%"></i><i style="width:80%"></i><i style="width:60%"></i></div>`).join("")}</div><p class="sr" role="status">Loading GTM overview</p>`;
  const d=s.data,p=gtmBatchProduct(d);
  if(!p)return head+`<div class="gtm-empty"><h3>No product yet</h3><p>Add a product in <a href="#/all/settings/sources">Settings &gt; Products &amp; sources</a> first.</p></div>`;
  const pName=DATA.products?.[p]?.name||p,g=d.products?.[p];
  const scopeNote=route.product==="all"?`<p class="gtm-fallback" style="margin:0 0 10px">Showing ${esc(pName)}.</p>`:"";
  if(!g?.on)return head+scopeNote+gtmSetupOffEmpty(p,pName);
  const cm=g.mode,isNew=cm==="zero",goal=g.goal||{},goalN=goal.count||100,prog=goal.progress??0,rem=Math.max(0,goalN-prog);
  const pct=Math.min(100,Math.round(prog/Math.max(1,goalN)*100));
  const unit=goal.unit||"customers",unitCap=unit.charAt(0).toUpperCase()+unit.slice(1);
  const ints=gtmIntMap(d),sched=d.batch?.scheduler||{},batchItems=d.batch?.products?.[p]?.items||[];
  const ampOk=ints.amplitude?.state==="connected"||Boolean(g.sources?.analytics),seoOk=ints.openseo?.state==="connected";
  const sub=isNew?`Goal: the first ${goalN} ${unit}, counted from zero, for ${pName}.`:`${g.stageName?g.stageName+". ":""}Goal: ${goalN} ${unit} ${cm==="today"?"counted from today":"beyond today's baseline"} for ${pName}.`;
  const schedBan=sched.state==="unreachable"?`<div class="gtm-banner warn" role="status"><div class="grow"><b>${esc(sched.name||"Postiz")} is unreachable.</b> Approved posts become manual tasks until it is back.</div><button class="btn sm" type="button" data-gtm-int-op="check" data-gtm-id="${esc(sched.id||"postiz")}" ${s.busy?"disabled":""}>Retry</button></div>`:"";
  const goalTitle=isNew?esc(unitCap):`${esc(unitCap)}, ${esc(goal.title||"")}`;
  const goalHint=cm==="baseline"?`Today's baseline is ${gtmFmtN(goal.base??0)}. The goal counts only what is added beyond it. ${rem} to go.`
    :cm==="today"?`No baseline, so there is no reference to compare with. ${rem} to go.`
    :`${ampOk?"Counted from analytics.":"Amplitude is not connected, so this number is typed by hand."} ${rem} to go.`;
  const goalCard=`<section class="gtm-card" aria-labelledby="gtm-goal">
    <div class="gtm-card-h"><h2 id="gtm-goal" style="margin:0;font-size:14px">${goalTitle}</h2><span class="sp fog mono">${prog} of ${goalN}</span></div>
    <div class="gtm-big mono">${prog}<span class="fog" style="font-size:16px"> / ${goalN}</span></div>
    <div class="gtm-bar" role="progressbar" aria-valuenow="${prog}" aria-valuemin="0" aria-valuemax="${goalN}" aria-label="${esc(unit)}"><i style="width:${pct}%"></i></div>
    <p class="gtm-hint">${esc(goalHint)} <button class="linkbtn" type="button" data-gtm-log-cust="${esc(p)}" ${s.busy?"disabled":""}>${isNew?"Log one paying customer":"Log one new"}</button> <a class="linkbtn" href="${navHref(p,"settings","agent")}" data-gtm-ag-go="goal">Let the agent set the goal</a></p>
  </section>`;
  const bl=g.baseline||{},bm=bl.mode;
  const blCard=isNew?"":cm==="today"
    ?`<div class="gtm-banner warn" style="margin-top:12px" role="status"><div class="grow"><b>No baseline.</b> Counting from today, so there is no before and after, and the day-100 verdict has no reference.</div><button class="btn sm" type="button" data-gtm-measure-baseline="${esc(p)}">Measure a baseline now</button></div>
      <section class="gtm-card" aria-labelledby="gtm-lost-h"><div class="gtm-card-h"><h3 id="gtm-lost-h">${bm==="none"?"What you lose with no baseline":"What changes if you choose no baseline"}</h3></div>
        <ul class="gtm-tight no">${(bl.lost||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul>
        ${bl.recommend?`<div class="gtm-gain"><b>Recommendation</b>${esc(bl.recommend)}</div>`:""}</section>`
    :`<section class="gtm-card" style="margin-top:12px" aria-labelledby="gtm-bl"><div class="gtm-card-h"><h2 id="gtm-bl" style="margin:0;font-size:14px">Baseline</h2><span class="gtm-badge ${bm==="edit"?"warn":"on"}">${bm==="edit"?"Edited by you":"Kept"}</span></div>
      <div class="gtm-stats">${Object.values(bl.metrics||{}).map(m=>`<div class="gtm-stat"><div class="v">${gtmFmtN(m.value)}</div><div class="k">${esc(m.label)}</div></div>`).join("")}</div>
      <p class="gtm-hint">${esc(bl.source||"Measured baseline")}${bl.window?" ("+esc(bl.window)+")":""}. The counters below count only what you add beyond this. <a class="linkbtn" href="${navHref(p,"settings","agent")}" data-gtm-ag-go="tab:baseline">Open baseline</a> <a class="linkbtn" href="${navHref(p,"settings","agent")}" data-gtm-ag-go="tab:analysis">Open agent analysis</a></p></section>`;
  const sideChip=!isNew&&g.side?`<span class="gtm-badge on">Growing first: ${esc(g.side==="brand"?"brand side":g.side==="creator"?"creator side":"both sides")}</span>`:"";
  const circlesHtml=(g.circles||[]).map((c,i)=>{
    const [,title,desc]=GTM_CIRCLES[i]||[c.n,`Circle ${c.n}`,""],here=g.circle===c.n;
    return `<div class="gtm-card ${here?"hl":""}"><div class="gtm-card-h"><span class="gtm-circle-n">${c.n}</span><h3>${esc(title)}</h3>${here?'<span class="gtm-badge sp on">You are here</span>':""}</div>
      <p class="fog" style="font-size:12px">${esc(desc)}</p>
      <div class="gtm-stat"><div class="v">${gtmFmtN(c.count)}</div><div class="k">${isNew?"paying customers":"new beyond baseline"}</div></div>
      ${c.locked?`<p class="gtm-fallback">Cold circle: ${esc(c.locked)}. Until then pitches are drafts you send yourself.</p>`:""}</div>`;
  }).join("");
  const ruleBanner=`<div class="gtm-banner info" style="margin-top:12px" role="status"><div class="grow">${isNew?"<b>Rule: no big launch before 100 paying customers.</b> No Product Hunt, no press, no ads. Stay small and talk to people until you get there.":"<b>Rule: no launch announcement. The product is live.</b> No Product Hunt, no press, no ads as a launch. The agent grows it with small moves and you can see each one in the counters below."}</div></div>`;
  const r100Hint=cm==="baseline"?"Do 100 new actions in each channel, beyond what you already did before today. At day 100 you pick Scale, Change or Kill."
    :cm==="today"?"Do 100 real actions in each channel, counted from today. There is no baseline, so earlier work is not separated out."
    :"A new launch counts from zero. Do 100 real actions in each channel. At day 100 you pick Scale, Change or Kill.";
  const seoBan=!seoOk?`<div class="gtm-banner info" role="status"><div class="grow"><b>OpenSEO is not connected.</b> Install it to see rank changes and AI-answer visibility next to each channel, and to base the day-100 verdict on data.</div><a class="btn sm" href="${navHref(p,"settings","integrations")}">See what you gain</a></div>`:"";
  const activeChans=(g.channels||[]).filter(c=>c.on);
  const chansHtml=activeChans.length?activeChans.map(c=>{
    const tgt=c.target||100,done=Math.min(tgt,c.done||0),d100=Boolean(c.verdictAllowed);
    const prep=batchItems.filter(b=>b.type===c.id).length,ap=batchItems.filter(b=>b.type===c.id&&b.status==="approved").length;
    const seoBlock=seoOk?(g.sources?.seo?`<div class="gtm-stat"><div class="v">${esc(String(g.sources.seo.value))}</div><div class="k">${esc(g.sources.seo.name||"SEO")}</div></div>`:`<p class="gtm-hint">${c.id==="pitch"?"No search data. This channel is direct outreach.":"No SEO reading yet."}</p>`):`<p class="gtm-hint">Rank and AI-answer numbers need OpenSEO.</p>`;
    const vHint=d100?(c.verdict?GTM_VERDICT_HINT[c.verdict]:"Round complete. Pick one."):`Unlocks at day 100 (${Math.max(1,100-(c.day||0))} days left).`;
    const prevRound=c.rounds?.length?` Previous round: ${c.rounds[c.rounds.length-1].verdict} (${c.rounds[c.rounds.length-1].done}/${c.rounds[c.rounds.length-1].target}).`:"";
    return `<section class="gtm-card" data-gtm-ch="${esc(c.id)}" aria-label="${esc(c.name)}"><div class="gtm-ch">
      <div><div class="gtm-card-h"><h3>${esc(c.name)}</h3>${c.rounds?.length?`<span class="gtm-badge">Round ${c.rounds.length+1}</span>`:""}</div>
        <div class="gtm-stat" style="margin-top:6px"><div class="v">${done}/${tgt}</div><div class="k">${esc(c.unit)}</div></div>
        <div class="gtm-bar sm" style="margin-top:6px"><i style="width:${Math.min(100,Math.round(done/tgt*100))}%"></i></div></div>
      <div class="gtm-stats"><div class="gtm-stat"><div class="v">${prep}</div><div class="k">prepared today</div></div><div class="gtm-stat"><div class="v">${ap}</div><div class="k">approved today</div></div><div class="gtm-stat"><div class="v">Day ${c.day??1}</div><div class="k">of 100</div></div>${c.beforeToday!==null&&c.beforeToday!==undefined?`<div class="gtm-stat"><div class="v">${gtmFmtN(c.beforeToday)}</div><div class="k">${esc(c.beforeLabel||"before today, not counted")}</div></div>`:""}</div>
      <div>${seoBlock}</div></div>
      <div class="gtm-chrow"><div class="gtm-acts"><span class="flabel" id="gtm-v-${esc(c.id)}">Day-100 verdict</span>
        <div class="gtm-seg" role="group" aria-labelledby="gtm-v-${esc(c.id)}">${["Scale","Change","Kill"].map(lbl=>{
          const val=lbl.toLowerCase();
          return `<button type="button" aria-pressed="${c.verdict===val}" ${d100&&!s.busy?"":"disabled"} data-gtm-verdict="${esc(p)}|${esc(c.id)}|${val}">${lbl}</button>`;
        }).join("")}</div>
        <span class="gtm-hint">${esc(vHint+prevRound)}</span></div></div></section>`;
  }).join(""):`<div class="gtm-empty"><h3>No channels switched on yet</h3><p>Enable a channel with <code>factory gtm channels set ${esc(p)} reddit on</code>.</p></div>`;
  return `<div class="gtm-head"><h1>GTM overview</h1><p>${esc(sub)}</p></div>${scopeNote}${schedBan}${goalCard}${blCard}
    <h2 style="margin:20px 0 8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">Three circles ${sideChip}</h2>
    <div class="gtm-grid" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr))">${circlesHtml}</div>${ruleBanner}
    <h2 style="margin:20px 0 8px">Rule of 100 by channel</h2>
    <p class="gtm-hint" style="margin:0 0 10px">${esc(r100Hint)} <a class="linkbtn" href="${navHref(p,"settings","agent")}" data-gtm-ag-go="grp:rl">Let the agent set the targets</a></p>${seoBan}<div class="gtm-grid">${chansHtml}</div>`;
}
document.addEventListener("click",e=>{
  const os=e.target.closest("[data-gtm-open-setup]");
  if(os){gtmSetupOpen(os.dataset.gtmOpenSetup);return}
  if(e.target.closest("[data-gtm-setup-cancel]")){document.getElementById("gtmSetupDlg")?.close();return}
  const lc=e.target.closest("[data-gtm-log-cust]");
  if(lc){gtmPost({action:"customer.log",product:lc.dataset.gtmLogCust},"Customer logged");return}
  const vd=e.target.closest("[data-gtm-verdict]");
  if(vd){
    const [product,channel,choice]=vd.dataset.gtmVerdict.split("|");
    gtmPost({action:"verdict",product,channel,choice},choice==="change"?"Channel restarted for a new round":"Verdict saved: "+choice);
    return;
  }
  const mb=e.target.closest("[data-gtm-measure-baseline]");
  if(mb){
    const pid=mb.dataset.gtmMeasureBaseline,canKeep=gtmState().data?.products?.[pid]?.baseline?.canMeasureAgain;
    toast(canKeep?`Run: factory gtm baseline keep ${pid}`:`Run: factory gtm baseline set ${pid} --file measured.json`);
  }
});
document.addEventListener("input",e=>{
  const form=e.target.closest?.("#gtmSetupForm");
  if(!form)return;
  const u=gtmSetupState();
  u.pos=document.getElementById("gtmSetPos")?.value||"";
  u.cust=document.getElementById("gtmSetCust")?.value||"";
  u.voice=document.getElementById("gtmSetVoice")?.value||"";
  u.goal=Number(document.getElementById("gtmSetGoal")?.value)||100;
  const btn=document.getElementById("gtmSetSubmit");
  if(btn)btn.disabled=!(u.pos.trim()&&u.cust.trim())||gtmState().busy;
});
document.addEventListener("change",e=>{
  const form=e.target.closest?.("#gtmSetupForm");
  if(!form||e.target.name!=="gtmSetCh")return;
  gtmSetupState().channels=[...form.querySelectorAll('[name="gtmSetCh"]:checked')].map(x=>x.value);
});
document.addEventListener("submit",e=>{
  const form=e.target.closest?.("#gtmSetupForm");
  if(!form)return;
  e.preventDefault();
  const u=gtmSetupState(),s=gtmState();
  if(s.busy)return;
  if(!u.pos.trim()||!u.cust.trim()){u.err="Positioning and target customer are required.";gtmSetupRender();return}
  u.err="";s.busy=true;
  const btn=document.getElementById("gtmSetSubmit");if(btn)btn.disabled=true;
  ffPostJson("api/gtm",{action:"on",product:u.product,positioning:u.pos,customer:u.cust,voice:u.voice,goal:Math.max(1,Math.floor(u.goal||100)),channels:u.channels})
    .then(b=>{
      if(b.gtm)s.data=b.gtm;
      s.loaded=true;
      document.getElementById("gtmSetupDlg")?.close();
      toast("GTM is on for "+(DATA.products?.[u.product]?.name||u.product));
    })
    .catch(err=>{u.err=err.message;gtmSetupRender()})
    .finally(()=>{s.busy=false;renderPreservingDraft()});
});
