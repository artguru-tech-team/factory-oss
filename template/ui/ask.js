/* ---------- Ask panel: a question or "Do it" to an agent about what you look at (factory/ask.py) ---------- */
var askDrafts={};  // {context key: unsent text}. var: hasMsgDraft can run before this line does
function askHasDraft(){return Object.values(askDrafts||{}).some(v=>v.trim())||Boolean((pmTalkDraft||"").trim())||Object.keys(vbLists).some(k=>k.startsWith("ak:")&&vbLists[k].length)}  // holds the 5-minute reload, like the talk box draft
const askKey=c=>c&&c.kind!=="page"?c.kind+":"+c.id:"";  // an item keeps its own draft; the pages share one, which follows you
const askVk=c=>"ak:"+askKey(c);  // the files follow the draft: one list per context
const askUI={ctx:null,route:null,who:null,items:[],err:"",busy:false,timer:null,seq:0};
const ASK_POLL=4e3,ASK_POLL_LATE=20e3;
const askDlg=$("#askPanel");
const ASK_PM={kind:"pm",id:"factory"};  // the factory PM's own talk: pmTalk* in the page script draws and runs it

const askSet=(sel,html)=>{const el=$(sel);if(el._h!==html){el._h=html;el.innerHTML=html;return true}};  // a poll must not close an open select or Details
const askUrl=(path,c)=>c?`${path}?kind=${c.kind}&id=${encodeURIComponent(c.id)}`:path;
const askKinds={session:"Session",release:"Release",job:"Job",item:"Item"};  // their ids say little: the chip shows the name
const askUnsent=m=>m.item&&!m.msg;  // a held "Do it": waits on the owner, or was dropped
const askGone=m=>!m.reply&&!m.state&&Date.now()-Date.parse(m.at)>=864e5;  // the relay forgot it: nothing more is coming
const askWaiting=m=>askUnsent(m)?!m.decision:!m.reply&&!pmTalkFailed(m)&&!askGone(m);
const askHolds=()=>askDlg.open&&(askDlg.contains(document.activeElement)||askUI.ctx?.kind==="pm"&&pmTalk.sending||askUI.items.some(m=>!askUnsent(m)&&askWaiting(m)&&!pmTalkLate(m)));  // the reload would close the panel mid-conversation
// a page id is <product>/<view>: the view stays when a screen moves in the menu, so its conversation follows it
// a tab that is one page is named as the tab: the section in its address is not where you are scrolled to
const askPageLabel=id=>{
  const at=routeOfView(...id.split("/").slice(1));
  if(!at)return id;
  const onePage=ONE_PAGE[at.g+"/"+at.t]&&!(at.g+"/"+at.t==="agents/team"&&!TEAM_SECTIONS.includes(at.s));  // a role drawer is its own screen
  return onePage?GROUPS[at.g].label+" > "+tabDef(at.g,at.t)[1]:at.name;
};
function askPageCtx(){
  const open=flowAskCtx();  // the Flow row drawer is what you look at
  if(open)return open;
  if(teamRole()==="pm")return ASK_PM;
  if(route.id&&proj(route.id))return {kind:"project",id:route.id};
  if(openLever&&document.querySelector(`#main [data-form="${CSS.escape(openLever)}"]`))return {kind:"inbox",id:openLever};
  const [g,t]=route.nav,view=ONE_PAGE[g+"/"+t]&&!teamRole()?[pillsOf(tabDef(g,t))[0][2]]:[route.group,route.tab,route.sec];  // one page, one conversation
  return {kind:"page",id:[route.product||"all",...view].filter(Boolean).join("/")};
}
// above an open drawer the panel has to be modal (the drawer is), else it sits beside a usable page
function askShow(){
  const need=askDlg.classList.contains("big")||!!document.querySelector("dialog:modal:not(#askPanel)");
  if(askDlg.open&&need===askDlg.matches(":modal"))return;
  if(askDlg.open)askDlg.close();
  need?askDlg.showModal():askDlg.show();
}
function askOpen(ctx){
  const row=flowAskCtx();  // from the Flow row drawer, an open panel moves to that row too
  const fresh=!askDlg.open||ctx!==undefined||(row&&askKey(row)!==askKey(askUI.ctx));
  askShow();
  if(fresh)askContext(ctx===undefined?askPageCtx():ctx);
  else if(askUI.ctx?.kind==="pm")$("#pm-askq")?.focus();
  $("#askIn").focus();
}
function askClose(){
  clearTimeout(askUI.timer);askUI.seq++;askDlg.close();askPmLeave();
  // with nothing focused before it, the hidden textarea keeps focus until the next frame and would eat a quick Ctrl-K
  if(askDlg.contains(document.activeElement))document.activeElement.blur();
}
// the talk box stays out of the page once you leave it: a hidden confirm panel must not hold the reload
function askPmLeave(){
  pmTalkBig=false;clearTimeout(pmTalkTimer);
  askDlg.classList.remove("pm","big");$("#askPm").innerHTML="";$("#askCtx")._h=null;
}
function askPm(){
  askDlg.classList.add("pm");
  askSet("#askCtx",`<span class="ask-chip"><span><b>Factory PM</b></span><button type="button" data-ask-rm aria-label="Remove context" title="Remove context">×</button></span>`);
  pmTalkFocus=true;pmTalkErr=null;pmTalkRender();pmTalkLoad();
  // the suggested actions read the sweep: what the agent did today and each product's lifecycle
  pmFetch("api/pm").then(b=>{DATA.pm=DATA.pm?.decisions?{...b,decisions:DATA.pm.decisions}:b;pmTalkRender()}).catch(()=>{});
}
function askContext(ctx,carry){  // carry: the owner edited the chip, so the text in the box moves with them
  const text=$("#askIn").value;
  if(carry&&text){delete askDrafts[askKey(askUI.ctx)];askDrafts[askKey(ctx)]=text}
  const was=askVk(askUI.ctx),now=askVk(ctx),files=vbLists[was];
  if(carry&&files&&was!==now&&!vbLists[now]){files.key=now;vbLists[now]=files;delete vbLists[was]}
  Object.assign(askUI,{ctx,route:null,who:null,items:[],err:""});
  $("#askIn").value=askDrafts[askKey(ctx)]||"";
  if(ctx?.kind==="pm"){clearTimeout(askUI.timer);askUI.seq++;return askPm()}
  if(askDlg.classList.contains("pm")){askPmLeave();askShow()}
  askDraw();askLoad();
}
function askLoad(){
  clearTimeout(askUI.timer);
  const n=++askUI.seq,c=askUI.ctx;
  Promise.all([askUI.route||pmFetch(askUrl("api/ask/route",c)),pmFetch(askUrl("api/ask",c))])
    .then(([r,t])=>{
      if(n!==askUI.seq)return;
      if(!r.agents.some(a=>a.thread===askUI.who))askUI.who=null;  // the picked agent is gone: send where the panel says
      Object.assign(askUI,{route:r,items:t.items,err:""});askDraw();
    })
    .catch(e=>{if(n===askUI.seq){askUI.err=e.message;askDraw()}})
    .finally(()=>{
      const w=askUI.items.filter(askWaiting);
      if(n===askUI.seq&&askDlg.open&&w.length)askUI.timer=setTimeout(askLoad,w.every(m=>askUnsent(m)||pmTalkLate(m))?ASK_POLL_LATE:ASK_POLL);
    });
}
// again: the files of an earlier question sent once more, which leaves the box as it is
function askSend(text,to,mode="ask",again){
  const c=askUI.ctx,k=askKey(c),vk=askVk(c),went=again?[]:vbWent(vk);
  text=(text||"").trim();if(!text&&!went.length&&!again?.length||askUI.busy)return;
  if(!again&&!vbReady(vk))return;
  const files=again?again.length?{files:again.map(f=>({id:f.id}))}:{}:vbBody(vk);
  askUI.busy=true;askUI.err="";
  pmPostTo("api/ask",{text,mode,...files,...(c?{kind:c.kind,id:c.id}:{}),to:to||askUI.who||askUI.route?.rule||undefined})
    .then(r=>{
      if((askDrafts[k]||"").trim()===text){delete askDrafts[k];if(askKey(askUI.ctx)===k)$("#askIn").value=""}
      vbDone(vk,went);
      // a held request is a new Today row: show it and count it now, not at the next build
      // one already listed was perhaps snoozed, and asking again brought it back
      if(r.lever&&proj(r.lever.project)){const had=DATA.levers.find(l=>l.id===r.lever.id);if(had)had.snooze=r.lever.snooze;else DATA.levers.push(r.lever);renderPreservingDraft()}
      askUI.route=null;askLoad();askLevel();
    })
    .catch(e=>{askUI.err="Not sent: "+e.message;askDraw()})
    .finally(()=>{askUI.busy=false});
}
// the line under the composer: what "Do it" would do with this text. The server decides again at send time
function askLevel(){
  const r=askUI.route,d=r?.do,level=r?.agents.find(a=>a.thread===(askUI.who||r.rule))?.level,t=$("#askIn").value.trim(),off=level==="off";
  $("#askDo").disabled=off;
  askSet("#askLv",!d?"":off?`<span class="badge rb">Off</span>Sending an agent is off here, so Do it is refused.`
    :!t?"A Do it that mentions merge, deploy, email or money waits for your yes."
    :level==="ask"||new RegExp(`\\b(${d.words.join("|")})\\b`,"i").test(t)?`<span class="badge warn">Needs your yes</span>Do it files a Today item. Nothing is sent until you approve.`
    :d.paused?`<span class="badge warn">Paused</span>All agents are paused, so Do it is refused.`
    :"Do it sends this to the agent. It must ask you before any merge, deploy, customer email or spend.");
}
// the owner just answered an inbox row: a held request leaves Today, and the panel shows what became of it
function askDecided(id,choice,held){
  if(DATA.levers.find(l=>l.id===id)?.from!=="ask")return;
  DATA.levers=DATA.levers.filter(l=>l.id!==id);
  if(choice!=="approve")toast("Rejected. Nothing was sent.");
  else toast(`Queued for ${held.to}.${held.fellBack?` ${held.fellBack} is closed.`:""}${held.warning?" "+held.warning:""}`,false,held.warning?"warn":false);
  if(askDlg.open)askLoad();
}
function askMsg(m,fmt,readOnly){  // readOnly: the Flow drawer shows the exchange, the panel acts on it
  const mine=`<div class="ask-m me"><div class="who">You · ${m.mode==="do"?"Do it · ":""}${esc(pmTalkTime(m.at))}</div><div class="tx">${esc(m.text)}</div>${vbShow(m.files)}</div>`;
  const fell=m.fellBack?`<div class="ask-m err"><b>${esc(m.fellBack)} was unreachable.</b> Sent to the ${esc(m.to)} instead.</div>`:"";
  if(m.reply)return mine+fell+`<div class="ask-m"><div class="who">${esc(m.to)} · ${esc(pmTalkTime(m.repliedAt))}</div>${pmTalkFmt(m.reply,fmt)}${m.details?`<details><summary>Details</summary>${pmTalkFmt(m.details,fmt)}</details>`:""}</div>`;
  if(askUnsent(m))return mine+fell+(m.decision?`<div class="ask-m sys"><b>${m.decision==="reject"?"Rejected":"Closed without your yes"}.</b> Nothing was sent.</div>`
    :`<div class="ask-m"><span class="badge warn">Needs your yes</span> Filed in Today as ${esc(m.item)}. Nothing is sent to ${esc(m.to)} until you approve.<div class="ask-acts"><a class="btn sm" href="${esc(hrefOf("all","inbox","waiting"))}" data-ask-today="${esc(m.item)}">Open Today</a></div></div>`);
  const url=t3ThreadUrl(m.thread),factory=askUI.route?.factory;
  const open=url?`<a class="btn sm" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open the thread ↗</a>`:"";
  // never for a "Do it": the first agent may still act on it, and two must not
  const toPm=!readOnly&&m.mode!=="do"&&factory&&factory!==m.thread?`<button class="btn sm" type="button" data-ask-pm="${esc(m.id)}" data-ask-to="${esc(factory)}">Send to the factory PM</button>`:"";
  if(pmTalkFailed(m))return mine+fell+`<div class="ask-m err">Not delivered${m.error?": "+esc(m.error):""}.<div class="ask-acts">${!readOnly&&pmTalkCanRetry(m)?`<button class="btn sm" type="button" data-ask-retry="${esc(m.msg)}">Retry</button>`:""}${toPm}</div></div>`;
  if(askGone(m))return mine+fell+`<div class="ask-m sys"><b>Closed: no answer recorded.</b><div class="ask-acts">${open}${toPm}</div></div>`;
  if(pmTalkLate(m))return mine+fell+`<div class="ask-m sys"><b>No answer here yet.</b> ${esc(m.to)} may have answered in its own thread, or be busy.<div class="ask-acts">${open}${toPm}</div></div>`;
  return mine+fell+`<div class="ask-m sys"><span class="pm-spin"></span> ${m.state==="delivered"?`${esc(m.to)} is working on it`:`Sent, waiting for ${esc(m.to)}`}</div>`;
}
function askDraw(){
  const c=askUI.ctx,r=askUI.route,info=r&&r.ctx,page=c&&c.kind==="page",named=c&&askKinds[c.kind];
  const prod=info&&info.product?((DATA.products[info.product]||{}).name||info.product):"";
  askSet("#askCtx",!c?`<span class="ask-chip none">No context</span><button class="btn sm" type="button" data-ask-page>Add this page</button>`
    :`<span class="ask-chip"><span>${page?`Page · <b>${esc(askPageLabel(c.id))}</b>`:named?`${named} · <b>${esc(info?info.label:"…")}</b>`:`<b>${esc(c.id)}</b>`}${prod?" · "+esc(prod):""}${!page&&!named&&info?" · "+esc(info.label):""}</span><button type="button" data-ask-rm aria-label="Remove context" title="Remove context">×</button></span>`);
  const agents=r?r.agents:[],rule=agents.find(a=>a.thread===r.rule),pick=agents.find(a=>a.thread===askUI.who)||rule;
  let why="";
  if(pick){
    why=esc(pick===rule?r.why:`You picked ${pick.name}.${rule?` The rule would pick ${rule.name}: ${r.why}`:""}`);
    if(pick.live===false)why+=pick.thread===r.factory?" It is offline, so the question may not arrive.":" It is offline, so your question goes to the factory PM.";
  }
  askSet("#askWho",!r?"":!pick?`<div class="ask-why">${esc(r.why)}</div>`
    :`<label for="askAgent">Answered by</label><select id="askAgent">${agents.map(a=>`<option value="${esc(a.thread)}" ${a===pick?"selected":""}>${esc(a.name)}${a===rule?" (rule)":""}${a.live===false?" · offline":""}</option>`).join("")}</select><div class="ask-why"><b>Why this agent.</b> ${why}</div>`);
  const th=$("#askTh"),end=th.scrollHeight-th.clientHeight-th.scrollTop<8,fmt=pmTalkContext();
  const body=(askUI.items.length?askUI.items.map(m=>askMsg(m,fmt)).join("")
    :askUI.err?"":!r?`<div class="ask-empty">Loading…</div>`:`<div class="ask-empty">${c?"No question about this yet.":"No context attached. The factory PM answers."}</div>`)
    +(askUI.err?`<div class="ask-m err" role="alert">${esc(askUI.err)}</div>`:"");
  if(askSet("#askTh",body)&&(end||askUI.err))th.scrollTop=th.scrollHeight;
  askSet("#askQs",(c&&!page?["What is blocking this?","Re-run the checks"]:["What needs me today?","Summarize this week"]).map(q=>`<button class="btn sm" type="button" data-ask-q="${esc(q)}">${esc(q)}</button>`).join(""));
  const vk=askVk(c),zone=$("#askZone");
  if(zone.dataset.vzone!==vk||!$("#askFiles").firstChild){  // only on a change: a poll must not stop an open player
    zone.dataset.vzone=vk;$("#askFiles").innerHTML=vbBox(vk);$("#askClip").innerHTML=vbClip(vk);
  }
  askLevel();
}

askDlg.addEventListener("click",e=>{
  const t=e.target;let x;
  if(t.closest("[data-ask-close]"))return askClose();
  if(t.closest("[data-ask-rm]"))return askContext(null,askUI.ctx?.kind!=="pm");
  if(t.closest("#askPm a[href^='#']:not([data-pm-see-today])"))return void setTimeout(askClose);  // a link leaves for its page
  if(t.closest("[data-ask-page]"))return askContext(askPageCtx(),true);
  if(x=t.closest("[data-ask-q]")){askDrafts[askKey(askUI.ctx)]=$("#askIn").value=x.dataset.askQ;askLevel();return $("#askIn").focus()}
  if(t.closest("#askDo"))return askSend($("#askIn").value,null,"do");
  // the link goes to Today; already there, nothing would redraw. An unsaved answer on another row is left alone
  if(x=t.closest("[data-ask-today]")){askClose();if(!dirty){openLever=x.dataset.askToday;render()}return}
  if(x=t.closest("[data-ask-retry]"))return void relayRetry(x.dataset.askRetry).then(askLoad).catch(e=>{askUI.err=e.message;askDraw()});
  if(x=t.closest("[data-ask-pm]")){const m=askUI.items.find(i=>i.id===x.dataset.askPm);if(m)askSend(m.text,x.dataset.askTo,m.mode,m.files||[])}
});
askDlg.addEventListener("change",e=>{if(e.target.id==="askAgent"){askUI.who=e.target.value;askDraw()}});
askDlg.addEventListener("input",e=>{if(e.target.id==="askIn"){askDrafts[askKey(askUI.ctx)]=e.target.value;askLevel()}});
askDlg.addEventListener("submit",e=>{e.preventDefault();if(e.target.matches("[data-pm-askf]"))return pmTalkSubmit();askSend($("#askIn").value)});
askDlg.addEventListener("cancel",e=>{e.preventDefault();pmTalkBig?pmTalkToggleBig(false):askClose()});
const askCtrlK=e=>(e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k";
askDlg.addEventListener("keydown",e=>{
  e.stopPropagation();  // the page's shortcuts (j/k, 1-4, Ctrl+Enter saves an inbox answer) must not act under the panel
  if(askCtrlK(e)){e.preventDefault();$(askUI.ctx?.kind==="pm"?"#pm-askq":"#askIn")?.focus()}
  else if(e.key==="Escape"){e.preventDefault();pmTalkBig?pmTalkToggleBig(false):askClose()}
  else if(e.key==="Enter"&&e.target.id==="pm-askq"&&!e.shiftKey&&!e.isComposing){e.preventDefault();pmTalkSubmit()}
  else if(e.key==="Enter"&&e.target.id==="askIn"&&!e.shiftKey&&!e.isComposing){e.preventDefault();askSend($("#askIn").value)}
});
document.addEventListener("keydown",e=>{
  // focus outside the panel: close it only when nothing else used the key (a modal or an open menu gets it first)
  if(e.key==="Escape"&&askDlg.open){if(!e.defaultPrevented&&!document.querySelector("dialog:modal,:popover-open"))askClose();return}
  const slash=e.key==="/"&&!e.metaKey&&!e.ctrlKey&&!e.altKey&&!e.target.closest?.("input,textarea,select,[contenteditable]");
  if(slash||askCtrlK(e)){e.preventDefault();askOpen()}
});
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-ask-kind]");
  if(b)askOpen({kind:b.dataset.askKind,id:b.dataset.askId});
  else if(e.target.closest("#askBtn"))askOpen();
});
addEventListener("hashchange",()=>{  // registered after the page's own handler, so route and drawers are current
  flowShut();  // a link or Back leaves the Flow row drawer: first, else the panel stays modal over the next page
  if(!askDlg.open)return;
  askShow();
  if(askUI.ctx&&askUI.ctx.kind==="page"&&askUI.ctx.id!==askPageCtx().id)askContext(askPageCtx());
});
