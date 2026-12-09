/* ---------- Ask panel: a question to an agent about what you look at (factory/ask.py) ---------- */
var askDraft="";  // var: hasMsgDraft can run before this line does
function askHasDraft(){return !!(askDraft||"").trim()}  // holds the 5-minute reload, like the talk box draft
const askUI={ctx:null,route:null,who:null,items:[],err:"",busy:false,timer:null,seq:0};
const ASK_POLL=4e3,ASK_POLL_LATE=20e3;
const askDlg=$("#askPanel");

const askSet=(sel,html)=>{const el=$(sel);if(el._h!==html){el._h=html;el.innerHTML=html;return true}};  // a poll must not close an open select or Details
const askUrl=(path,c)=>c?`${path}?kind=${c.kind}&id=${encodeURIComponent(c.id)}`:path;
const askWaiting=m=>!m.reply&&!pmTalkFailed(m);
function askPageCtx(){
  if(route.id&&proj(route.id))return {kind:"project",id:route.id};
  if(openLever&&document.querySelector(`#main [data-form="${CSS.escape(openLever)}"]`))return {kind:"inbox",id:openLever};
  return {kind:"page",id:[route.product||"all",route.group,route.tab,route.sec].filter(Boolean).join("/")};
}
// above an open drawer the panel has to be modal (the drawer is), else it sits beside a usable page
function askShow(){
  const need=!!document.querySelector("dialog:modal:not(#askPanel)");
  if(askDlg.open&&need===askDlg.matches(":modal"))return;
  if(askDlg.open)askDlg.close();
  need?askDlg.showModal():askDlg.show();
}
function askOpen(ctx){
  const fresh=!askDlg.open||ctx!==undefined;
  askShow();
  if(fresh)askContext(ctx===undefined?askPageCtx():ctx);
  $("#askIn").value=askDraft;$("#askIn").focus();
}
function askClose(){clearTimeout(askUI.timer);askUI.seq++;askDlg.close()}
function askContext(ctx){Object.assign(askUI,{ctx,route:null,who:null,items:[],err:""});askDraw();askLoad()}
function askLoad(){
  clearTimeout(askUI.timer);
  const n=++askUI.seq,c=askUI.ctx;
  Promise.all([askUI.route||pmFetch(askUrl("api/ask/route",c)),pmFetch(askUrl("api/ask",c))])
    .then(([r,t])=>{if(n===askUI.seq){Object.assign(askUI,{route:r,items:t.items,err:""});askDraw()}})
    .catch(e=>{if(n===askUI.seq){askUI.err=e.message;askDraw()}})
    .finally(()=>{
      const w=askUI.items.filter(askWaiting);
      if(n===askUI.seq&&askDlg.open&&w.length)askUI.timer=setTimeout(askLoad,w.every(pmTalkLate)?ASK_POLL_LATE:ASK_POLL);
    });
}
function askSend(text,to){
  text=(text||"").trim();if(!text||askUI.busy)return;
  const c=askUI.ctx;askUI.busy=true;askUI.err="";
  pmPostTo("api/ask",{text,...(c?{kind:c.kind,id:c.id}:{}),to:to||askUI.who||askUI.route?.rule||undefined})
    .then(()=>{if(askDraft.trim()===text){askDraft="";$("#askIn").value=""}askUI.route=null;askLoad()})
    .catch(e=>{askUI.err="Not sent: "+e.message;askDraw()})
    .finally(()=>{askUI.busy=false});
}
function askMsg(m,fmt){
  const mine=`<div class="ask-m me"><div class="who">You · ${esc(pmTalkTime(m.at))}</div><div class="tx">${esc(m.text)}</div></div>`;
  const fell=m.fellBack?`<div class="ask-m err"><b>${esc(m.fellBack)} was unreachable.</b> Sent to the ${esc(m.to)} instead.</div>`:"";
  if(m.reply)return mine+fell+`<div class="ask-m"><div class="who">${esc(m.to)} · ${esc(pmTalkTime(m.repliedAt))}</div>${pmTalkFmt(m.reply,fmt)}${m.details?`<details><summary>Details</summary>${pmTalkFmt(m.details,fmt)}</details>`:""}</div>`;
  if(pmTalkFailed(m))return mine+fell+`<div class="ask-m err">Not delivered${m.error?": "+esc(m.error):""}. ${pmTalkCanRetry(m)?`<button class="btn sm" type="button" data-ask-retry="${esc(m.msg)}">Retry</button>`:""}</div>`;
  if(pmTalkLate(m)){
    const url=t3ThreadUrl(m.thread),pm=askUI.route?.factory;
    return mine+fell+`<div class="ask-m sys"><b>No answer here yet.</b> ${esc(m.to)} may have answered in its own thread, or be busy.<div class="ask-acts">${url?`<a class="btn sm" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open the thread ↗</a>`:""}${pm&&pm!==m.thread?`<button class="btn sm" type="button" data-ask-pm="${esc(m.id)}">Send to the factory PM</button>`:""}</div></div>`;
  }
  return mine+fell+`<div class="ask-m sys"><span class="pm-spin"></span> ${m.state==="delivered"?`${esc(m.to)} is working on it`:`Sent, waiting for ${esc(m.to)}`}</div>`;
}
function askDraw(){
  const c=askUI.ctx,r=askUI.route,info=r&&r.ctx,page=c&&c.kind==="page";
  const prod=info&&info.product?((DATA.products[info.product]||{}).name||info.product):"";
  askSet("#askCtx",!c?`<span class="ask-chip none">No context</span><button class="btn sm" type="button" data-ask-page>Add this page</button>`
    :`<span class="ask-chip"><span>${page?`Page · <b>${esc(info?info.label:c.id)}</b>`:`<b>${esc(c.id)}</b>`}${prod?" · "+esc(prod):""}${!page&&info?" · "+esc(info.label):""}</span><button type="button" data-ask-rm aria-label="Remove context" title="Remove context">×</button></span>`);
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
  askSet("#askQs",(c&&!page?["What is blocking this?"]:["What needs me today?","Summarize this week"]).map(q=>`<button class="btn sm" type="button" data-ask-q="${esc(q)}">${esc(q)}</button>`).join(""));
}

askDlg.addEventListener("click",e=>{
  const t=e.target;let x;
  if(t.closest("[data-ask-close]"))return askClose();
  if(t.closest("[data-ask-rm]"))return askContext(null);
  if(t.closest("[data-ask-page]"))return askContext(askPageCtx());
  if(x=t.closest("[data-ask-q]")){askDraft=$("#askIn").value=x.dataset.askQ;return $("#askIn").focus()}
  if(x=t.closest("[data-ask-retry]"))return void relayRetry(x.dataset.askRetry).then(askLoad).catch(e=>{askUI.err=e.message;askDraw()});
  if(x=t.closest("[data-ask-pm]")){const m=askUI.items.find(i=>i.id===x.dataset.askPm);if(m)askSend(m.text,askUI.route.factory)}
});
askDlg.addEventListener("change",e=>{if(e.target.id==="askAgent"){askUI.who=e.target.value;askDraw()}});
askDlg.addEventListener("input",e=>{if(e.target.id==="askIn")askDraft=e.target.value});
askDlg.addEventListener("submit",e=>{e.preventDefault();askSend(askDraft)});
askDlg.addEventListener("cancel",e=>{e.preventDefault();askClose()});
const askCtrlK=e=>(e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k";
askDlg.addEventListener("keydown",e=>{
  e.stopPropagation();  // the page's shortcuts (j/k, 1-4, Ctrl+Enter saves an inbox answer) must not act under the panel
  if(askCtrlK(e)){e.preventDefault();$("#askIn").focus()}
  else if(e.key==="Escape"){e.preventDefault();askClose()}
  else if(e.key==="Enter"&&e.target.id==="askIn"&&!e.shiftKey&&!e.isComposing){e.preventDefault();askSend(askDraft)}
});
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&askDlg.open)return askClose();
  const slash=e.key==="/"&&!e.metaKey&&!e.ctrlKey&&!e.altKey&&!e.target.closest?.("input,textarea,select,[contenteditable]");
  if(slash||askCtrlK(e)){e.preventDefault();askOpen()}
});
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-ask-kind]");
  if(b)askOpen({kind:b.dataset.askKind,id:b.dataset.askId});
  else if(e.target.closest("#askBtn"))askOpen();
});
addEventListener("hashchange",()=>{  // registered after the page's own handler, so route and drawers are current
  if(!askDlg.open)return;
  askShow();
  if(askUI.ctx&&askUI.ctx.kind==="page"&&askUI.ctx.id!==askPageCtx().id)askContext(askPageCtx());
});
