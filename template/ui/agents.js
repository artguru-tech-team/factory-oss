/* Agents, Factory and Settings: the tabs that are one page, and the role drawers on Agents > Team.
   Functions only: the first render() runs before this file's own statements. */
function pageSec(id,title,html){return `<section class="pg-sec" id="sec-${id}">${title?`<h2>${title}</h2>`:""}${html}</section>`}
function viewPage(key){
  if(key==="agents/live")return pageSec("control","",viewControl())+pageSec("sessions","Sessions",viewAgents("all"));
  if(key==="agents/team")return teamRoles()+pageSec("chart","",viewOrg());
  if(key==="factory/spend")return spendPage();
  if(key==="factory/health")return pageSec("jobs","Jobs",viewJobs())+pageSec("uptime","Uptime",viewUptime())
    +["infra","incidents"].map(t=>pageSec(t,"",viewPlaceholder({group:"health",tab:t,sec:null,product:route.product}))).join("");
  return policiesPage();
}
function teamRoles(){
  const by=ogById();
  const rows=[["supervisor","Supervisor"],["pm","Product manager"],["growth","Growth"],["support","Support sweep"]].map(([id,name])=>{
    const a=by[id];
    return `<div class="role-row"><i class="dot ${a?{ok:"d-running",late:"d-quota",failing:"d-failed"}[a.status]||"d-unknown":"d-unknown"}"></i><div class="main"><b>${name}</b><div class="fog">${a?esc(a.when):"No record yet"}</div></div><div class="og-track">${a?ogDots(a):""}</div>
      <a class="btn sm" data-role-open="${id}" href="${esc(navHref(route.product,"agents","team",ROLE_DRAWER[id]))}">Open</a></div>`;
  });
  return `<div class="box" style="padding:0;margin-top:16px">${rows.join("")}</div>`;
}
function spendPage(){
  const warn=tokWarnBanner(),broken=warn&&!tokSourcesLoaded();
  const tok=id=>pageSec(id,"",broken&&id!=="sources"?"":viewTokens("all",id));  // Token sources explains the broken one
  // one time window and one source warning for the whole page; most sections bring their own heading
  return `<div class="role-acts" style="justify-content:flex-end">${tokPeriodPills()}</div>${warn}`
    +pageSec("spend","",viewTokens("all","spend"))
    +pageSec("quota","Quota",viewQuota("accounts"))
    +pageSec("dispatcher","",QB.data?viewQuota("dispatcher"):"")
    +tok("by-day")+tok("by-agent")+pageSec("by-pr","By PR and issue",viewTokens("all","by-pr"))+tok("sources");
}
function policiesPage(){
  const b=DATA.board;
  return pageSec("levels","Action levels",viewLevels())
    +(DATA.machineRoutes===false?"":pageSec("review","Review routing",viewReviewRouting()))
    +pageSec("intake","Intake rules",b?boardRulesStrip(b,true):`<p class="fog">No intake board in this build.</p>`)
    +(DATA.machineRoutes===false?"":pageSec("comms","Release comms rules",commsRules()))
    +pageSec("growth","Growth steering",grError||grOff?viewGrowth():grD()&&!grLoading?grSteer(grD()):skelBox("Loading growth"));
}
function commsRules(){
  if(commsLoading||commsError)return viewReleaseComms("all");  // its loading and retry states
  const all=DATA.comms?.products||{},keys=Object.keys(all);
  if(!keys.length)return viewReleaseComms("all");
  if(!all[rcProduct])rcProduct=keys[0];
  return `<div class="rc">${rcProductTabs(keys)}${rcRulesHtml(all[rcProduct].rules||{})}</div>`;
}

/* The role drawers. They share the #flowSide dialog: flowSync() paints it from the address on every render. */
function roleTitle(id){return id?{supervisor:"Supervisor",pm:"Product manager",growth:"Growth","growth-history":"Growth","growth-runs":"Growth"}[id]||"Support sweep":""}
function roleBody(id){
  const org=id==="supervisor"||id==="pm"?id:id.startsWith("growth")?"growth":"support",a=ogById()[org];
  const body=org==="supervisor"?viewSupervisorTab()
    :org==="pm"?`<div class="role-acts"><button class="btn primary" type="button" data-ask-kind="pm" data-ask-id="factory">Talk to the PM</button></div>${pmPart("brief",viewPmToday)}`
    :org==="growth"?`<div class="role-acts">${[["growth","Today"],["growth-history","History"],["growth-runs","Runs"]].map(([s,l])=>`<a class="btn sm" href="${esc(navHref(route.product,"agents","team",s))}" ${s===id?'aria-current="page"':""}>${l}</a>`).join("")}</div>${viewGrowth()}`
    :viewSupportOutputs();
  return body+(a?`<details class="role-about"><summary>About this role</summary>${ogAbout(a)}</details>`:"");
}
