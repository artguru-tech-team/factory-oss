/* Notes on a shared prototype link (feature f11). share_serve.py inlines this under a nonce when the link takes notes.
   It talks to /s/<token>/notes of its own link and to the prototype frame (annotator.js) by postMessage. Every text
   it shows is set with textContent: a note is never read as HTML. */
(function(){
 "use strict";
 var cfg=JSON.parse(document.getElementById("cfg").textContent);
 var S={notes:[],annot:false,vp:innerWidth<600?"phone":"desktop",draft:null,err:false,busy:false,hl:null,asked:null,
        name:(function(){try{return localStorage.getItem("fa-name")||""}catch(e){return""}})()};
 var frame=document.getElementById("proto"),wrap=document.getElementById("fwrap"),stage=document.getElementById("stage");
 function h(tag,attrs,kids){var e=document.createElement(tag);for(var k in attrs||{}){var v=attrs[k];if(v==null||v===false)continue;
  if(k==="text")e.textContent=v;else if(k.slice(0,2)==="on")e.addEventListener(k.slice(2),v);else e.setAttribute(k,v===true?"":v)}
  (kids||[]).forEach(function(c){if(c)e.append(c)});return e}
 function toast(t){document.querySelectorAll(".toast").forEach(function(x){x.remove()});var d=h("div",{"class":"toast",role:"status",text:t});document.body.append(d);setTimeout(function(){d.remove()},4000)}
 function api(body){
  return fetch(cfg.base+"/notes",{method:body?"POST":"GET",credentials:"same-origin",headers:body?{"Content-Type":"application/json"}:{},body:body?JSON.stringify(body):undefined})
   .then(function(r){return r.json().catch(function(){return{}}).then(function(b){if(!r.ok)throw new Error(b.error||("HTTP "+r.status));return b})});
 }
 function send(m){if(frame.contentWindow)frame.contentWindow.postMessage(m,"*")}
 var pinned=function(){return S.notes.filter(function(n){return n.sel})};
 function pins(){
  send({fa:"mode",on:S.annot});
  send({fa:"pins",hl:S.hl,k:1/(+frame.dataset.s||1),draft:S.draft&&S.draft.pin&&!S.draft.edit?S.draft.pin:null,
   pins:pinned().map(function(n,i){return{id:n.id,no:i+1,sel:n.sel,dx:n.dx,dy:n.dy,cls:"ext"}})});
 }
 function layout(){
  var W=S.vp==="phone"?390:1280,H=S.vp==="phone"?760:800,avail=stage.clientWidth,s=Math.min(1,avail/W);
  frame.style.width=W+"px";frame.style.height=H+"px";frame.style.transform="scale("+s+")";
  frame.style.left=Math.max(0,(avail-W*s)/2)+"px";wrap.style.height=H*s+"px";frame.dataset.s=s;
 }
 function tools(){
  var t=document.getElementById("tools");t.replaceChildren();
  var seg=h("div",{"class":"seg",role:"group","aria-label":"Screen size"},["desktop","phone"].map(function(v){
   return h("button",{type:"button","aria-pressed":String(S.vp===v),text:v==="desktop"?"Desktop":"Phone",onclick:function(){S.vp=v;draw()}})}));
  t.append(seg,
   h("button",{type:"button","class":"btn sm"+(S.annot?" on":""),"aria-pressed":String(S.annot),id:"addNotes",text:S.annot?"Adding notes":"Add notes",onclick:function(){
    if(!S.annot&&!S.name){S.asked={annot:true};return draw()}S.annot=!S.annot;S.draft=null;draw()}}),
   h("button",{type:"button","class":"btn sm",id:"pageNote",text:"Page note",onclick:function(){
    if(!S.name){S.asked={page:true};return draw()}S.draft={pin:null,text:""};S.err=false;draw()}}));
 }
 function when(iso){var d=new Date(iso);return isNaN(d)?"":d.toLocaleString([], {day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"})}
 function side(){
  var a=document.getElementById("side");a.replaceChildren(h("h2",{text:"Your notes · "+S.notes.length}));
  if(!S.notes.length){a.append(h("div",{"class":"empty"},[h("b",{text:"No notes yet"}),document.createTextNode("Press Add notes and click the spot you want to comment on. You only see your own notes.")]));return}
  var no=0;
  S.notes.forEach(function(n){
   var num=n.sel?String(++no):"¶";
   a.append(h("div",{"class":"nt","data-note":n.id,style:S.hl===n.id?"background:rgba(99,102,241,.12)":null},[
    h("span",{"class":"nn","aria-hidden":"true",text:num}),
    h("div",{},[h("div",{"class":"t",text:n.text}),h("div",{"class":"m",text:n.by+" · "+when(n.at)+" · "+(n.sel?"placed on the "+n.vp+" view":"whole page")}),
     h("div",{"class":"acts"},[
      h("button",{type:"button","class":"btn sm",text:"Edit",onclick:function(){S.draft={pin:n.sel?{sel:n.sel,dx:n.dx,dy:n.dy}:null,text:n.text,edit:n.id};S.err=false;draw()}}),
      h("button",{type:"button","class":"btn sm",text:"Delete",onclick:function(){api({action:"delete",note:n.id}).then(function(){S.notes=S.notes.filter(function(x){return x.id!==n.id});draw();toast("Note deleted.")}).catch(function(e){toast("Not deleted: "+e.message)})}})])])]));
  });
  a.append(h("div",{"class":"m",style:"font-size:12px;color:#8a8f98;margin-top:6px",text:"Saved. The team sees them. You only see your own notes."}));
 }
 function dialogs(){
  document.querySelectorAll(".dlg").forEach(function(x){x.remove()});
  if(S.asked){
   var inp=h("input",{id:"outName",maxlength:"40",placeholder:"Your name",autocomplete:"name","aria-label":"Your name"}),
       err=h("div",{"class":"err",id:"nameErr",hidden:true,text:"Type a name of 2 letters or more."});
   var ok=function(){var v=inp.value.trim();if(v.length<2){err.hidden=false;return}S.name=v;try{localStorage.setItem("fa-name",v)}catch(e){}
    var p=S.asked;S.asked=null;S.annot=true;if(p.page)S.draft={pin:null,text:""};else if(p.pin)S.draft={pin:p.pin,text:""};draw()};
   inp.addEventListener("keydown",function(e){if(e.key==="Enter")ok()});
   document.body.append(h("div",{"class":"dlg"},[h("div",{"class":"card",role:"dialog","aria-modal":"true","aria-labelledby":"nmT"},[
    h("h3",{id:"nmT",text:"Who is writing?"}),h("p",{"class":"fog",style:"font-size:13px;margin:0 0 10px",text:"The team sees this name next to your notes. No account needed."}),
    inp,err,h("div",{"class":"row"},[h("button",{type:"button","class":"btn",text:"Cancel",onclick:function(){S.asked=null;S.annot=false;draw()}}),
     h("button",{type:"button","class":"btn",id:"saveName",style:"background:#e4f222;color:#08090a;border-color:#e4f222",text:"Start adding notes",onclick:ok})])])]));
   inp.focus();return;
  }
  if(!S.draft)return;
  var d=S.draft,ta=h("textarea",{id:"noteTxt",maxlength:"1000","aria-label":d.pin?"What should change here?":"A note about the whole page"}),
      cnt=h("span",{"class":"fog",style:"font-size:11.5px",id:"noteCount"}),ne=h("div",{"class":"err",id:"noteErr",hidden:true,text:"Write what should change first."});
  ta.value=d.text||"";cnt.textContent=ta.value.length+" / 1000";
  ta.addEventListener("input",function(){d.text=ta.value;cnt.textContent=ta.value.length+" / 1000";ne.hidden=true});
  var save=function(){
   var txt=(d.text||"").trim();if(!txt){ne.hidden=false;ta.focus();return}
   if(S.busy)return;S.busy=true;
   var body=d.edit?{action:"edit",note:d.edit,text:txt}:{action:"add",text:txt,pin:d.pin,vp:S.vp,name:S.name};
   api(body).then(function(b){S.busy=false;S.err=false;
    if(d.edit)S.notes=S.notes.map(function(x){return x.id===b.note.id?b.note:x});else S.notes.push(b.note);
    S.draft=null;draw();toast("Note saved. The team will see it.")
   }).catch(function(e){S.busy=false;S.err=e.message||"the factory did not answer";draw()});
  };
  ta.addEventListener("keydown",function(e){if(e.key==="Enter"&&(e.metaKey||e.ctrlKey))save()});
  var kids=[h("h3",{text:d.pin?"What should change here?":"A note about the whole page"}),ta,ne];
  if(S.err)kids.push(h("div",{"class":"alert",role:"alert"},[document.createTextNode("Your note was not saved: "+S.err+". Your text is still here. "),
   h("button",{type:"button","class":"btn sm",text:"Try again",onclick:save})]));
  kids.push(h("div",{"class":"row"},[cnt,h("span",{"class":"sp"}),h("button",{type:"button","class":"btn",text:"Cancel",onclick:function(){S.draft=null;S.err=false;draw()}}),
   h("button",{type:"button","class":"btn",id:"saveNote",style:"background:#e4f222;color:#08090a;border-color:#e4f222",text:d.edit?"Save":"Add note",onclick:save})]));
  document.body.append(h("div",{"class":"dlg"},[h("div",{"class":"card",role:"dialog","aria-modal":"true","aria-label":d.pin?"Pinned note":"Page note"},kids)]));
  ta.focus();ta.setSelectionRange(ta.value.length,ta.value.length);
 }
 function draw(){
  stage.classList.toggle("annot",S.annot);document.getElementById("hint").hidden=!S.annot;
  tools();side();dialogs();layout();pins();
 }
 addEventListener("message",function(e){
  if(e.source!==frame.contentWindow||!e.data||typeof e.data!=="object")return;
  var d=e.data;
  if(d.fa==="ready")pins();
  else if(d.fa==="pick"&&S.annot&&typeof d.sel==="string"){
   var pin={sel:d.sel.slice(0,400),dx:+d.dx||0,dy:+d.dy||0};
   if(!S.name){S.asked={pin:pin};return draw()}
   S.draft={pin:pin,text:""};S.err=false;draw();
  }
  else if(d.fa==="pin"){S.hl=S.hl===d.id?null:d.id;draw();var el=document.querySelector('[data-note="'+CSS.escape(String(d.id))+'"]');if(el)el.scrollIntoView({block:"nearest"})}
  else if(d.fa==="esc"){if(S.draft){S.draft=null;S.err=false}else S.annot=false;draw()}
 });
 document.addEventListener("keydown",function(e){
  if(e.key!=="Escape")return;
  if(S.asked){S.asked=null;S.annot=false}else if(S.draft){S.draft=null;S.err=false}else if(S.annot)S.annot=false;else return;draw();
 });
 document.getElementById("startOver").addEventListener("click",function(){frame.src=cfg.base+"/p";toast("Back to the start. Your notes are kept.")});
 addEventListener("resize",layout);
 draw();
 api().then(function(b){S.notes=b.notes||[];draw()}).catch(function(){});
})();
