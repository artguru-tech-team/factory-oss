/* ---------- Inbox search: find an item by id, prototype name, project name or title (f9) ----------
   Pure functions only (render() calls them before this file has run), no page globals: tests/test_inbox_find.py loads this file alone in node. The page gives each item
   as {id, title, project (its name), proto (prototype name or ""), st}; st is "wait", "snz", "sent" or "done". */
// "a3702", "A3702", "#3702", "3702" and a pasted item link (…/i/a3702) all give the same query
function findQuery(raw){
  const q=String(raw||"").trim(),m=q.match(/\/i\/([a-z]\d+)\b/i);
  return (m?m[1]:q).replace(/^#/,"").toLowerCase();
}
// the matches of a query, each {item, kind, rank}: an id first (exact before partial), then prototype name, project
// name and title; an item is listed once, under its strongest match; waiting before snoozed, delegated and answered
function findItems(items,raw){
  const q=findQuery(raw);if(!q)return [];
  const m=q.match(/^([a-z]?)(\d+)$/),idQ=m&&(m[1]||m[2].length>1)?m:null,out=[],
    has=s=>q.length>=2&&String(s||"").toLowerCase().includes(q);  // one bare digit is too wide
  for(const it of items){
    const id=String(it.id).toLowerCase();
    let hit=null;
    if(idQ&&(!idQ[1]||id[0]===idQ[1])&&id.slice(1).includes(idQ[2]))hit={kind:"id",rank:id.slice(1)===idQ[2]?0:1};
    else if(has(it.proto))hit={kind:"prototype",rank:2};
    else if(has(it.project))hit={kind:"project",rank:3};
    else if(has(it.title))hit={kind:"title",rank:4};
    if(hit)out.push({item:it,...hit});
  }
  const st={wait:0,snz:1,sent:2,done:3};
  return out.sort((a,b)=>a.rank-b.rank||(st[a.item.st]??9)-(st[b.item.st]??9));
}
// text with the first match of q in <mark>; esc escapes the rest
function findMark(text,q,esc){
  const s=String(text||""),i=q?s.toLowerCase().indexOf(q):-1;
  return i<0?esc(s):esc(s.slice(0,i))+"<mark>"+esc(s.slice(i,i+q.length))+"</mark>"+esc(s.slice(i+q.length));
}
function findKindName(k){return {id:"item id",prototype:"prototype name",project:"project name",title:"title"}[k]}
