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
