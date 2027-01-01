/* Annotation layer for a prototype page (feature f11). The server appends it to the prototype file when the page that
   frames it asks for notes (the dashboard drawer, a shared link with notes on). It runs inside the sandboxed frame and
   talks to that page only by postMessage: {fa: kind, ...}. From the page: mode {on}, pins {pins:[{id,no,sel,dx,dy,cls}],
   hl, draft:{sel,dx,dy}|null, k: 1 / the scale the page shows the frame at}, show {id}. To the page: ready, pick {sel,dx,dy,x,y}, pin {id}, missing {ids}, esc, shown
   {id, ok}. It writes nothing but its own overlay; note text never enters this frame. */
(function(){
 "use strict";
 if(window.__fa||window.parent===window)return;
 window.__fa=1;
 var on=false,pins=[],hl=null,draft=null,hover=null,layer=null,queued=false,k=1;
 var css="#__fa{position:absolute;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none}"+
  "#__fa .p{position:absolute;transform:translate(-50%,-100%);pointer-events:auto;display:flex;align-items:center;justify-content:center;min-width:24px;height:24px;padding:0 6px;border-radius:12px 12px 12px 2px;border:2px solid #08090a;background:#e4f222;color:#08090a;font:600 12px/1 system-ui,sans-serif;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.35)}"+
  "#__fa .p.ext{background:#6366f1;color:#fff}#__fa .p.sent{background:#8a8f98}#__fa .p.ans{background:#27a644;color:#fff}"+
  "#__fa .p.draft{background:#fff;border-style:dashed}#__fa .p.hl{outline:3px solid #fff;outline-offset:2px}"+
  "html.__fa-on,html.__fa-on *{cursor:crosshair!important}.__fa-hover{outline:2px solid #e4f222!important;outline-offset:1px!important}";
 function post(m){m.fa=m.fa||"";window.parent.postMessage(m,"*")}
 function okId(id){return/^[A-Za-z][\w-]{0,80}$/.test(id)&&document.querySelectorAll("#"+id).length===1}
 // a CSS path from the nearest ancestor with a unique id (or the body): tag:nth-of-type(k) steps
 function pathOf(el){
  var parts=[];
  for(var e=el;e&&e.nodeType===1&&e!==document.documentElement;e=e.parentElement){
   if(e.id&&okId(e.id)){parts.unshift("#"+e.id);return parts.join(">")}
   if(e===document.body){parts.unshift("body");return parts.join(">")}
   var k=1,tag=e.tagName.toLowerCase();
   for(var s=e.previousElementSibling;s;s=s.previousElementSibling)if(s.tagName===e.tagName)k++;
   parts.unshift(/^[a-z][a-z0-9-]*$/.test(tag)?tag+":nth-of-type("+k+")":"*");
  }
  return parts.length?"body>"+parts.join(">"):"body";
 }
 function pick(el,x,y){
  while(el&&el!==document.body&&(pathOf(el).length>400||el.closest("#__fa")))el=el.parentElement;
  el=el||document.body;
  var r=el.getBoundingClientRect(),dx=r.width?(x-r.left)/r.width:.5,dy=r.height?(y-r.top)/r.height:.5;
  var c=function(v){return Math.round(Math.min(1,Math.max(0,v))*1000)/1000};
  post({fa:"pick",sel:pathOf(el),dx:c(dx),dy:c(dy),x:Math.round(x),y:Math.round(y)});
 }
 function find(sel){try{return document.querySelector(sel)}catch(e){return null}}
 function place(){
  queued=false;
  if(!layer||!layer.isConnected){layer=document.createElement("div");layer.id="__fa";(document.body||document.documentElement).appendChild(layer)}
  var miss=[],all=pins.slice();
  if(draft)all.push({id:"__draft",no:"+",sel:draft.sel,dx:draft.dx,dy:draft.dy,cls:"draft"});
  var have={};for(var i=0;i<layer.children.length;i++)have[layer.children[i].dataset.id]=layer.children[i];
  var keep={};
  all.forEach(function(p){
   var el=find(p.sel);if(!el||!el.getClientRects().length){if(p.id!=="__draft")miss.push(p.id);return}
   var r=el.getBoundingClientRect(),b=have[p.id];
   if(!b){b=document.createElement(p.id==="__draft"?"span":"button");b.dataset.id=p.id;if(b.tagName==="BUTTON")b.type="button";layer.appendChild(b)}
   b.className="p "+(p.cls||"")+(p.id===hl?" hl":"");b.textContent=String(p.no);
   if(p.id!=="__draft")b.setAttribute("aria-label","Note "+p.no);
   // the page may show this frame scaled down: k keeps a pin the same size on screen
   b.style.cssText="font-size:"+12*k+"px;min-width:"+24*k+"px;height:"+24*k+"px;padding:0 "+6*k+"px;border-width:"+2*k+"px;border-radius:"+12*k+"px "+12*k+"px "+12*k+"px "+2*k+"px";
   b.style.left=(r.left+window.scrollX+p.dx*r.width)+"px";b.style.top=(r.top+window.scrollY+p.dy*r.height)+"px";keep[p.id]=1;
  });
  Object.keys(have).forEach(function(k){if(!keep[k])have[k].remove()});
  return miss;
 }
 var lastMiss="";
 function sync(){var m=place(),s=m.join(",");if(s!==lastMiss){lastMiss=s;post({fa:"missing",ids:m})}}
 function later(){if(!queued){queued=true;requestAnimationFrame(sync)}}
 function setOn(v){
  on=!!v;document.documentElement.classList.toggle("__fa-on",on);
  if(!on&&hover){hover.classList.remove("__fa-hover");hover=null}
 }
 function block(e){if(on&&!(e.target.closest&&e.target.closest("#__fa"))){e.preventDefault();e.stopImmediatePropagation()}}
 ["mousedown","mouseup","pointerdown","pointerup","dblclick","submit","touchstart","touchend","auxclick"].forEach(function(t){document.addEventListener(t,block,{capture:true,passive:false})});
 document.addEventListener("click",function(e){
  var b=e.target.closest&&e.target.closest("#__fa .p");
  if(b){e.preventDefault();e.stopImmediatePropagation();if(b.dataset.id!=="__draft")post({fa:"pin",id:b.dataset.id});return}
  if(!on)return;
  e.preventDefault();e.stopImmediatePropagation();
  pick(e.target.nodeType===1?e.target:e.target.parentElement,e.clientX,e.clientY);
 },true);
 document.addEventListener("mouseover",function(e){
  if(!on||!e.target.classList||e.target===document.body||e.target===document.documentElement||(e.target.closest&&e.target.closest("#__fa")))return;
  if(hover)hover.classList.remove("__fa-hover");hover=e.target;hover.classList.add("__fa-hover");
 },true);
 document.addEventListener("keydown",function(e){
  if(e.key==="Escape"){post({fa:"esc"});return}
  if(on&&(e.key==="Enter"||e.key===" ")&&document.activeElement&&document.activeElement!==document.body){
   e.preventDefault();e.stopImmediatePropagation();
   var r=document.activeElement.getBoundingClientRect();pick(document.activeElement,r.left+r.width/2,r.top+r.height/2);
  }
 },true);
 window.addEventListener("message",function(e){
  if(e.source!==window.parent||!e.data||typeof e.data!=="object")return;
  var d=e.data;
  if(d.fa==="mode")setOn(d.on);
  else if(d.fa==="pins"){k=typeof d.k==="number"&&d.k>=1&&d.k<=6?d.k:1;pins=Array.isArray(d.pins)?d.pins.filter(function(p){return p&&typeof p.sel==="string"}):[];hl=d.hl||null;draft=d.draft&&typeof d.draft.sel==="string"?d.draft:null;sync()}
  else if(d.fa==="show"){var p=pins.filter(function(x){return x.id===d.id})[0],el=p&&find(p.sel);
   if(el&&el.getClientRects().length){el.scrollIntoView({block:"center"});hl=d.id;sync()}post({fa:"shown",id:d.id,ok:!!(el&&el.getClientRects().length)})}
 });
 var st=document.createElement("style");st.textContent=css;(document.head||document.documentElement).appendChild(st);
 addEventListener("resize",later);addEventListener("scroll",later,true);
 setInterval(later,700); // the prototype's own scripts move things: keep each pin on its element
 post({fa:"ready"});
})();
