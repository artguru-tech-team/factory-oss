// Playwright browser test for the one-page tabs and the role drawers (docs/design/p7-moved-actions.md).
// Covers:
// - Agents > Live holds Control and Sessions; Team has the four role rows, the org chart and the timeline
// - Every role drawer opens from its row and from its old address, closes back to Team, and keeps its actions
// - Support outputs: kinds, state filter, approve, edit, save, cancel, discard inside the drawer
// - The factory PM in the Ask panel: "/" opens it, the chip is removable, the morning-run note, Details, "see Today"
//   (the talk box's send and suggested actions are clicked in test_pm_browser.mjs)
// - Spend & quota, Health and Policies: sections in order, their controls still work
// - Desktop and 320 px: no console error, no sideways scroll
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/agents-shots node tests/test_agents_browser.mjs

import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const pw = process.env.PLAYWRIGHT;
const { chromium } = await import(/\.m?js$/.test(pw) ? pw : path.join(pw, "index.mjs"));
const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "agents-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const server = spawn("python3", [path.join(__dirname, "setup_pm_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "ignore"],
});
process.on("exit", () => server.kill("SIGTERM"));
const info = await new Promise((resolve, reject) => {
  let buf = "";
  server.stdout.on("data", c => { buf += c; if (buf.includes("\n")) resolve(JSON.parse(buf.split("\n")[0])); });
  server.on("exit", code => reject(new Error(`setup exited ${code}`)));
});
const cli = (...a) => execFileSync(path.join(repoRoot, "bin", "factory"), a, { env: { ...process.env, FACTORY_HOME: info.factoryHome }, encoding: "utf8" });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (ok, msg) => { checks++; if (!ok) problems.push(msg); };

async function open(width, hash = "", before) {
  const page = await browser.newPage({ viewport: { width, height: 800 } });
  page.on("pageerror", e => problems.push(`page error: ${e.message}`));
  page.on("console", m => {
    if (m.type() === "error" && !/Content Security Policy|Failed to load resource/.test(m.text())) problems.push(`console error: ${m.text()}`);
  });
  if (before) await before(page);
  await page.goto(info.url + hash, { waitUntil: "networkidle" });
  return page;
}
const go = async (page, hash) => { await page.evaluate(h => { location.hash = h; }, hash); await page.waitForTimeout(500); };
const hashIs = page => page.evaluate(() => location.hash);
const secs = page => page.evaluate(() => [...document.querySelectorAll("#main .pg-sec")].map(e => e.id.slice(4)).join());
const sideways = page => page.evaluate(() => Math.max(document.documentElement.scrollWidth - innerWidth,
  ...[...document.querySelectorAll("dialog[open] .dw-body, #askPanel[open]")].map(e => e.scrollWidth - e.clientWidth)));
const drawer = page => page.evaluate(() => document.querySelector("#flowSide").open ? document.querySelector("#flowSideTitle").textContent : "");

// support outputs are a weekly run this seed does not have: serve two items and record the writes
const soItems = [
  { id: "c1", kind: "content", title: "Export guide", format: "article", hook: "I cannot export", chats: 3, flags: [], state: "draft" },
  { id: "f1", kind: "faq", title: "Pricing", question: "How much?", answer: "See the plans.", chats: 2, flags: [], state: "draft" },
];
const soPosts = [];
const fakeSupport = page => page.route("**/api/support-outputs*", r => {
  if (r.request().method() === "POST") {
    const b = r.request().postDataJSON(), it = soItems.find(i => i.id === b.id);
    soPosts.push(b);
    if (it) it.state = { approve: "approved", edit: "edited", discard: "discarded" }[b.action] || it.state;
    return r.fulfill({ status: 200, contentType: "application/json", body: '{"ok":true}' });
  }
  return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: soItems }) });
});

// the seed has no quota account: serve one and record the writes
const fakeQuota = (page, posts = []) => page.route("**/api/quota*", r => {
  if (r.request().method() === "POST") { posts.push(r.request().postDataJSON()); return r.fulfill({ status: 200, contentType: "application/json", body: '{"ok":true}' }); }
  return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ errors: [], route: { pick: null, open: 0, total: 1, later: [], skipped: [] },
    accounts: [{ id: "a1", name: "Worker one", driver: "antigravity", stale: false, checkedAt: new Date().toISOString(),
      families: { gemini: { status: "ok", left: 50, out: false, source: "t3", window: "", at: null, resetsAt: null } } }] }) });
});
// nor any session that can receive a message
const addSession = page => page.evaluate(() => {
  DATA.relayConfigured = true;
  DATA.agents.push({ hc: "zz9", who: "Builder", via: "t3", provider: "test", model: "", state: "run", thread: "t-disputes", canReceive: true, at: DATA.builtAt });
  render();
});

try {
  // ---- Live: Control and Sessions on one page ----
  const page = await open(1280, "#/all/agents/live", fakeSupport);
  check(await secs(page) === "control,sessions", `Live sections: ${await secs(page)}`);
  check(await page.locator("#sec-control [data-ctrl-act='cap-inc']").count() === 1, "Live: no daily cap stepper");
  check(await page.locator("#sec-sessions .agents-tbl").count() === 1, "Live: no sessions table");
  const capVal = () => page.locator("#sec-control .ctrl-stepper:has([data-ctrl-act='cap-inc']) .val").innerText();
  const capWas = Number(await capVal());
  await page.click("#sec-control [data-ctrl-act='cap-inc']");
  await page.waitForFunction(n => [...document.querySelectorAll("#sec-control .ctrl-stepper")].some(s => s.querySelector("[data-ctrl-act='cap-inc']") && Number(s.querySelector(".val").textContent) === n), capWas + 1, { timeout: 5000 }).catch(() => {});
  check(Number(await capVal()) === capWas + 1, `Live: the daily cap stepper shows ${await capVal()}, wanted ${capWas + 1}`);
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(800);
  check(Number(await capVal()) === capWas + 1, `Live: the daily cap is not saved (${await capVal()} after reload)`);
  await page.screenshot({ path: path.join(outDir, "live-1280.png"), fullPage: true });
  // Control redraws the page: a half-typed session message under it must stay
  await addSession(page);
  await page.click("#sec-sessions [data-agent-msg]:not([disabled])");
  const box = "#sec-sessions textarea[data-agent-input]";
  await page.fill(box, "half typed message");
  await page.click('#sec-control .ctrl-fchip[aria-pressed="false"] >> nth=0');
  check(await page.inputValue(box) === "half typed message", `Live: a Control redraw loses the session message: "${await page.inputValue(box)}"`);
  check(await page.locator("#sec-sessions [data-agent-form] button[type=submit]").isEnabled(), "Live: Send is disabled after the redraw");
  // a redraw while the message is on its way: it must not stay in the box for a second click
  const sent = [];
  await page.route("**/api/messages*", async r => {
    if (r.request().method() !== "POST") return r.fulfill({ status: 200, contentType: "application/json", body: "[]" });
    sent.push(r.request().postDataJSON().text);
    await new Promise(res => setTimeout(res, 1500));
    return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ id: "m9", at: new Date().toISOString(), text: sent.at(-1), state: "sent" }) });
  });
  const send = "#sec-sessions [data-agent-form] button[type=submit]";
  await page.fill(box, "ship it");
  await page.click(send);
  await page.click('#sec-control .ctrl-fchip[aria-pressed="false"] >> nth=0');
  check(await page.locator(send).isDisabled(), "Live: Send is enabled while the message is still on its way");
  await page.waitForTimeout(2200);
  check(await page.inputValue(box) === "", `Live: the sent message stays in the box: "${await page.inputValue(box)}"`);
  check(await page.locator(send).isDisabled(), "Live: Send is enabled on an empty box after a send");
  await page.click(send, { force: true });
  await page.waitForTimeout(300);
  check(sent.join("|") === "ship it", `Live: posted ${JSON.stringify(sent)}`);
  // closing the panel keeps what was typed, as the Ask panel does
  await page.fill(box, "kept for later");
  await page.click("#sec-sessions .panel-close-btn");
  await page.click("#sec-sessions [data-agent-msg]:not([disabled])");
  check(await page.inputValue(box) === "kept for later", "Live: reopening the session loses the draft");
  await page.fill(box, "");
  await page.unroute("**/api/messages*");
  await page.click("#sec-sessions .panel-close-btn");

  // ---- Team: role rows, org chart, timeline ----
  await go(page, "#/all/agents/team");
  const rows = await page.locator(".role-row b").allInnerTexts();
  check(rows.join() === "Supervisor,Product manager,Growth,Support sweep", `Team role rows: ${rows}`);
  const dots = await page.evaluate(() => {
    const by = ogById(), ids = ["supervisor", "pm", "growth", "support"], was = ids.map(i => by[i]?.status);
    ["ok", "late", "failing", "ok"].forEach((s, i) => { if (by[ids[i]]) by[ids[i]].status = s; });
    render();
    const out = [...document.querySelectorAll(".role-row .dot")].map((d, i) => by[ids[i]] ? d.className.replace("dot ", "") : "none");
    ids.forEach((id, i) => { if (by[id]) by[id].status = was[i]; });
    render();
    return out;
  });
  check(dots.join() === "d-running,d-quota,d-failed,d-running", `Team: role dots for ok, late, failing, ok are ${dots}`);
  check(await page.locator("#sec-chart .og-cols").count() === 1 && await page.locator("#sec-timeline .og-tl").count() === 1, "Team: org chart and timeline");
  await page.click("#ogExplain");
  check(await page.locator("#ogWrap.explain").count() === 1, "Team: Explain");
  await page.click('#sec-timeline [data-ogtk="fail"]');
  check(await page.locator('#sec-timeline [data-ogtk="fail"].on').count() === 1, "Team: timeline filter");
  await page.screenshot({ path: path.join(outDir, "team-1280.png") });

  // a role with outputs has one drawer; its card text is "About this role"
  for (const [row, title, hash, has] of [
    ["supervisor", "Supervisor", "#/all/agents/team/supervisor", "#flowSideBody .banner, #flowSideBody [data-sv-live]"],
    ["pm", "Product manager", "#/all/agents/team/pm", '#flowSideBody [data-ask-kind="pm"]'],
    ["growth", "Growth", "#/all/agents/team/growth", "#flowSideBody [data-gr-reload]"],
    ["support", "Support sweep", "#/all/agents/team/content", "#flowSideBody [data-so-card]"],
  ]) {
    await page.click(`[data-role-open="${row}"]`);
    await page.waitForSelector(has, { timeout: 5000 }).catch(() => {});
    check(await drawer(page) === title && await hashIs(page) === hash, `${row}: Open shows ${await drawer(page)} at ${await hashIs(page)}`);
    check(await page.locator(has).count() > 0, `${row}: the drawer lacks ${has}`);
    check(await page.locator("#flowSideBody .role-about").count() === 1, `${row}: no About this role`);
    await page.screenshot({ path: path.join(outDir, `role-${row}-1280.png`) });
    await page.click("[data-flow-side-close]");
    await page.waitForFunction(() => !document.querySelector("#flowSide").open);
    check(await hashIs(page) === "#/all/agents/team/chart", `${row}: closing lands on ${await hashIs(page)}`);
  }
  // the org card of such a role opens the same drawer, any other role keeps its side panel
  await page.click('#sec-chart [data-og-id="growth"]');
  await page.waitForTimeout(300);
  check(await drawer(page) === "Growth", "the Growth card opens the Growth drawer");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#flowSide").open);
  await page.click('#sec-chart [data-og-id="builder"]');
  await page.waitForSelector("#ogDrawer.on", { timeout: 5000 });
  check((await page.locator("#ogDrawer").innerText()).includes("Builder"), "the Builder card opens its side panel");
  await page.click("#ogTlBtn");
  await page.waitForTimeout(600);
  check(await hashIs(page) === "#/all/agents/team/timeline" && await page.evaluate(() => document.querySelector("#sec-timeline").getBoundingClientRect().top < innerHeight / 2), "Show on timeline scrolls to it");
  await page.evaluate(() => scrollTo(0, 0));
  await page.click('#sec-chart [data-og-id="builder"]');
  await page.waitForSelector("#ogDrawer.on", { timeout: 5000 });
  await page.click("#ogTlBtn");
  await page.waitForTimeout(600);
  check(await page.evaluate(() => document.querySelector("#sec-timeline").getBoundingClientRect().top < innerHeight / 2), "Show on timeline does nothing the second time");

  // from "About this role", another role's card opens over the page, not behind the drawer
  await go(page, "#/all/agents/team/pm");
  await page.click("#flowSideBody .role-about summary");
  const other = page.locator('#flowSideBody .role-about [data-og-id]:not([data-og-id="pm"]):not([data-og-id="supervisor"]):not([data-og-id="growth"]):not([data-og-id="support"])').first();
  if (await other.count()) {
    await other.click();
    await page.waitForSelector("#ogDrawer.on", { timeout: 5000 });
    check(await drawer(page) === "", "a linked role keeps the role drawer open over it");
    await page.click("#ogClose");
  } else check(false, "About this role links to no other role");

  // ---- Growth drawer: Today and Runs, Refresh ----
  await go(page, "#/all/agents/team/growth");
  const gr = page.waitForRequest(r => r.url().includes("/api/growth"), { timeout: 5000 }).catch(() => null);
  await page.click("#flowSideBody [data-gr-reload]");
  check(Boolean(await gr), "Growth: Refresh reads again");
  await page.click('#flowSideBody .role-acts a:has-text("Runs")');
  await page.waitForTimeout(500);
  check(await hashIs(page) === "#/all/agents/team/growth-runs" && (await page.locator("#flowSideBody").innerText()).includes("Log"), "Growth: Runs");

  // ---- Growth history: finished tests, filters, totals ----
  await page.click('#flowSideBody .role-acts a:has-text("History")');
  await page.waitForTimeout(500);
  check(await hashIs(page) === "#/all/agents/team/growth-history", "Growth: History has its own address");
  const ideas = path.join(info.factoryHome, "ideas.json");
  fs.writeFileSync(ideas, JSON.stringify(["Keep <b>me</b>", "Pinned", "Stop me"].map((title, k) => ({ title, impact: 9 - k, confidence: 5, effort: 1, money: false, why: "x".repeat(300) }))));
  cli("growth", "propose", "zgrow", "--file", ideas);
  const reload = async () => { await page.click("#flowSideBody [data-gr-reload]"); await page.waitForTimeout(700); };
  await reload();
  check((await page.locator("#flowSideBody").innerText()).includes("No finished test yet"), "Growth history: empty state");
  cli("growth", "metrics", "zgrow", "--name", "orders", "--value", "14");
  cli("growth", "start", "zgrow-1");
  await new Promise(r => setTimeout(r, 1100)); // an "after" is a reading later than the start, to the second
  cli("growth", "metrics", "zgrow", "--name", "orders", "--value", "18");
  cli("growth", "result", "zgrow-1", "--delta", "+4", "--n", "61", "--why", "fewer asks");
  cli("growth", "verdict", "zgrow-1", "keep");
  cli("growth", "pin", "zgrow-3");
  cli("growth", "start", "zgrow-3");
  cli("growth", "stop", "zgrow-3");
  await reload();
  const cards = page.locator("#flowSideBody .gr-test");
  check(await cards.count() === 2, `Growth history: ${await cards.count()} cards, not 2`);
  const kept = await page.locator("#flowSideBody .gr-test.kept").innerText();
  check(kept.includes("Keep <b>me</b>") && /Before\s*14/.test(kept) && /After\s*18/.test(kept) && kept.includes("+4"), `Growth history: kept card: ${kept}`);
  const stopped = await page.locator("#flowSideBody .gr-test.stopped").innerText();
  check(stopped.includes("no result") && stopped.includes("You pinned zgrow-3 over the agent's pick zgrow-2"), `Growth history: stopped card: ${stopped}`);
  check((await page.locator("#flowSideBody .gr-stats").innerText()).includes("0 of 1"), "Growth history: pins kept");
  await page.screenshot({ path: path.join(outDir, "growth-history.png") });
  await page.click('#flowSideBody [data-gr="hist"][data-o="kept"]');
  check(await cards.count() === 1, "Growth history: the outcome filter");
  await page.click('#flowSideBody [data-gr="hist"][data-o="rolled-back"]');
  check((await page.locator("#flowSideBody").innerText()).includes("No test matches these filters"), "Growth history: no match");
  await page.click('#flowSideBody [data-gr="hist"][data-o=""]');
  await page.selectOption("#flowSideBody [data-gr-hist]", "zgrow");
  check(await cards.count() === 2 && await page.inputValue("#flowSideBody [data-gr-hist]") === "zgrow", "Growth history: the product filter");

  // ---- Support drawer ----
  await go(page, "#/all/agents/team/content");
  await page.click('#flowSideBody [data-so="edit"][data-id="c1"]');
  await page.click('#flowSideBody [data-so="cancel"][data-id="c1"]');
  check(await page.locator("#flowSideBody textarea[data-so-draft]").count() === 0, "Support: Cancel closes the editor");
  await page.click('#flowSideBody [data-so="edit"][data-id="c1"]');
  await page.fill('#flowSideBody textarea[data-so-draft="c1"]', "A better hook");
  await page.click('#flowSideBody [data-so="save"][data-id="c1"]');
  await page.waitForFunction(() => document.querySelector('[data-so-chip="c1"]')?.textContent === "edited");
  check(await page.evaluate(() => Boolean(document.querySelector("#flowSide #toast"))), "Support: the toast shows inside the drawer");
  await page.click('#flowSideBody [data-so="approve"][data-id="c1"]');
  await page.waitForFunction(() => document.querySelector('[data-so-chip="c1"]')?.textContent === "approved");
  await page.click('#flowSideBody [data-so-tab="faq"]');
  await page.waitForTimeout(400);
  check(await hashIs(page) === "#/all/agents/team/faq" && await drawer(page) === "Support sweep", `Support: Sales FAQ at ${await hashIs(page)}`);
  await page.click('#flowSideBody [data-so="discard"][data-id="f1"]');
  await page.waitForTimeout(400);
  await page.click('#flowSideBody [data-so-state="discarded"]');
  check((await page.locator('[data-so-chip="f1"]').textContent()) === "discarded", "Support: discarded filter");
  check(soPosts.map(p => p.action).join() === "edit,approve,discard", `Support writes: ${soPosts.map(p => p.action)}`);
  for (const t of ["battle", "help"]) {
    await go(page, `#/all/agents/team/${t}`);
    check(await drawer(page) === "Support sweep" && await page.locator(`#flowSideBody [data-so-tab="${t}"][aria-pressed="true"]`).count() === 1, `Support: old address ${t}`);
  }
  const soGet = page.waitForRequest(r => r.url().includes("/api/support-outputs"), { timeout: 5000 }).catch(() => null);
  await page.click("#flowSideBody [data-so-reload]");
  check(Boolean(await soGet), "Support: Refresh reads again");

  // ---- the factory PM in the Ask panel ----
  cli("pm", "thread", "t-pm-1");
  const at = new Date().toISOString().replace(/\.\d+Z/, "Z");
  await page.route("**/api/pm/talk*", r => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
    set: true, live: true, thread: "t-pm-1", items: [
      { id: "p", kind: "pm-ping", at, state: "delivered", text: "Morning run done: 1 gate. Report what you did.", parts: [{ text: "1 reply waits", cmd: "factory pm today" }] },
      { id: "r", kind: "pm-reply", at, text: "All quiet.", details: "Nothing else to say." },
    ] }) }));
  await go(page, "#/all/agents/team/pm");
  await page.keyboard.press("/");
  await page.waitForSelector("#askPm .pm-ev", { timeout: 5000 });
  check((await page.locator("#askCtx").innerText()).includes("Factory PM"), "'/' on the PM drawer opens the factory PM");
  check(await page.locator("#askForm").isHidden(), "the plain Ask composer shows beside the PM's");
  await page.click("#askPm .pm-ev [data-pm-det]");
  check((await page.locator("#askPm").innerText()).includes("factory pm today"), "morning run: show commands");
  await page.click("#askPm .pm-det-btn");
  check((await page.locator("#askPm").innerText()).includes("Nothing else to say."), "reply: Details");
  await page.fill("#pm-askq", "half a thought");
  check(await page.evaluate(() => askHasDraft()), "a PM draft holds the reload");
  await page.screenshot({ path: path.join(outDir, "pm-panel-1280.png") });
  await page.click("#askPm [data-pm-see-today]");
  await page.waitForFunction(() => !document.querySelector("#askPanel").open);
  check(await drawer(page) === "Product manager", "see Today keeps the PM drawer");
  await page.click('#flowSideBody [data-ask-kind="pm"]');
  check(await page.locator("#pm-askq").inputValue() === "half a thought", "the draft survives closing the panel");
  await page.fill("#pm-askq", "");
  await page.click("#askCtx [data-ask-rm]");
  check(await page.locator("#askForm").isVisible() && await page.locator("#askPm [data-pm-talk]").count() === 0, "removing the chip gives back the plain composer");
  await page.click("[data-ask-close]");
  // from elsewhere, "see Today" goes to the PM drawer
  await go(page, "#/all/agents/team");
  await page.click('[data-role-open="pm"]');
  await page.click('#flowSideBody [data-ask-kind="pm"]');
  await page.waitForSelector("#askPm .pm-ev");
  await page.evaluate(() => { location.hash = "#/all/factory/health"; });
  await page.waitForTimeout(400);
  await page.click("#askPm [data-pm-see-today]");
  await page.waitForFunction(() => document.querySelector("#flowSide").open && !document.querySelector("#askPanel").open);
  check(await hashIs(page) === "#/all/agents/team/pm", `see Today from another page lands on ${await hashIs(page)}`);
  await page.unroute("**/api/pm/talk*");
  // a talk that cannot load says so instead of loading forever
  await page.route("**/api/pm/talk*", r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"talk is down"}' }));
  await page.reload({ waitUntil: "networkidle" });
  await page.click('#flowSideBody [data-ask-kind="pm"]');
  await page.waitForFunction(() => document.querySelector("#askPm").textContent.includes("talk is down"), null, { timeout: 5000 })
    .then(() => check(true, ""), () => check(false, "a failed talk load shows no error"));
  await page.unroute("**/api/pm/talk*");
  await page.click("[data-ask-close]");

  // ---- Spend & quota ----
  const qbPosts = [];
  await fakeQuota(page, qbPosts);
  await go(page, "#/all/factory/spend");
  check(await secs(page) === "spend,quota,dispatcher,by-day,by-agent,by-pr,sources", `Spend sections: ${await secs(page)}`);
  await page.click('#tokTimePills [data-period="30d"]');
  check(await page.locator('#tokTimePills [data-period="30d"][aria-current="true"]').count() === 1, "Spend: the time window switches");
  await page.click("#sec-spend [data-budget-edit]");
  check(await page.locator("#sec-spend [data-budget-form]").count() === 1, "Spend: Change opens the budget form");
  await page.fill("#bgt-amt", "125");
  await page.click('#tokTimePills [data-period="7d"]');
  check(await page.inputValue("#bgt-amt") === "125", "Spend: the time window loses the typed budget");
  await page.click("#sec-spend [data-budget-cancel]");
  check(await page.locator("#sec-spend [data-budget-form]").count() === 0, "Spend: Cancel closes it");
  // one time window for the whole page, "By PR and issue" included
  // this seed has no readable token source: an empty but healthy one shows each section's window
  await page.evaluate(() => { window.__tk0 = [DATA.tokenWarnings, DATA.prCosts]; DATA.tokenWarnings = []; DATA.prCosts = { rows: [], projects: [], summary: { totalUsd: 0 } }; render(); });
  await page.click('#tokTimePills [data-period="30d"]');
  const prText = await page.locator("#sec-by-pr").innerText();
  check(await page.locator("#main .time-pills").count() === 1, `Spend: ${await page.locator("#main .time-pills").count()} time switches on the page`);
  check(/30d/.test(prText) && !/7d/.test(prText), `Spend: By PR and issue keeps its own window: ${prText.slice(0, 160)}`);
  await page.click('#tokTimePills [data-period="7d"]');
  await page.evaluate(() => { [DATA.tokenWarnings, DATA.prCosts] = window.__tk0; render(); });
  // a hand quota entry survives the other controls of the page
  await page.waitForSelector('#sec-quota [data-qb-edit="a1|gemini"]', { timeout: 5000 });
  await page.click('#sec-quota [data-qb-edit="a1|gemini"]');
  const until = new Date(Date.now() + 30 * 864e5).toISOString().slice(0, 10);
  await page.selectOption("#qb-st", "out");
  await page.fill("#qb-left", "7");
  await page.fill("#qb-until", until);
  const typed = async () => [await page.inputValue("#qb-st"), await page.inputValue("#qb-left"), await page.inputValue("#qb-until")].join();
  await page.click('#tokTimePills [data-period="30d"]');
  check(await typed() === `out,7,${until}`, `Spend: the time window loses the quota entry: ${await typed()}`);
  await page.click("#sec-spend [data-budget-edit]");
  check(await typed() === `out,7,${until}`, `Spend: the budget editor loses the quota entry: ${await typed()}`);
  // Escape closes the editor you are in, not both
  await page.focus("#qb-left");
  await page.keyboard.press("Escape");
  check(await page.locator("[data-qb-form]").count() === 0 && await page.locator("[data-budget-form]").count() === 1, "Spend: Escape in the quota editor closes the budget editor");
  await page.click('#sec-quota [data-qb-edit="a1|gemini"]');
  check(await typed() === "ok,50,", `Spend: a cancelled quota entry comes back: ${await typed()}`);
  if (!(await page.locator("#bgt-amt").count())) await page.click("#sec-spend [data-budget-edit]");
  await page.focus("#bgt-amt");
  await page.keyboard.press("Escape");
  check(await page.locator("[data-qb-form]").count() === 1 && await page.locator("[data-budget-form]").count() === 0, "Spend: Escape in the budget editor closes the quota editor");
  if (!(await page.locator("#qb-st").count())) await page.click('#sec-quota [data-qb-edit="a1|gemini"]');
  await page.selectOption("#qb-st", "out");
  await page.fill("#qb-until", until);
  await page.click('#tokTimePills [data-period="7d"]');
  await page.click('[data-qb-form] button[type="submit"]');
  await page.waitForSelector("[data-qb-form]", { state: "detached", timeout: 5000 }).catch(() => {});
  check(qbPosts.length === 1 && qbPosts[0].out === true && qbPosts[0].until === `${until}T00:00:00Z`, `Spend: Save posted ${JSON.stringify(qbPosts)}`);
  // a broken token source hides only what it feeds, not the page about the sources
  await page.evaluate(() => { window.__tk = [DATA.tokenWarnings, DATA.tokenSourcesLoaded]; DATA.tokenWarnings = ["source unreadable"]; DATA.tokenSourcesLoaded = false; render(); });
  check((await page.locator("#sec-sources").innerText()).includes("agents outside T3") && (await page.locator("#sec-by-day").innerText()).trim() === "", "Spend: a broken source hides Token sources");
  await page.evaluate(() => { [DATA.tokenWarnings, DATA.tokenSourcesLoaded] = window.__tk; render(); });
  await page.screenshot({ path: path.join(outDir, "spend-1280.png"), fullPage: true });

  // ---- Health ----
  await go(page, "#/all/factory/health");
  check(await secs(page) === "jobs,uptime,infra,incidents", `Health sections: ${await secs(page)}`);
  check(await page.locator('#sec-infra a:has-text("Where did it go?")').count() === 1, "Health: the marked sections keep their links");
  await page.screenshot({ path: path.join(outDir, "health-1280.png"), fullPage: true });

  // ---- Policies ----
  await go(page, "#/all/settings/policies");
  await page.waitForSelector("#sec-comms .rc", { timeout: 8000 }).catch(() => {});
  check(await secs(page) === "levels,review,intake,comms,growth", `Policies sections: ${await secs(page)}`);
  check((await page.locator("#sec-review h2").first().innerText()) === "Review routing", "Review routing is the second section");
  const off = page.locator('#sec-levels [data-lv-set][data-lvl="off"]:not([disabled]):not(.locked-on)').first();
  const offKey = await off.getAttribute("data-lvk");
  const lv = page.waitForResponse(r => r.request().method() === "POST" && r.url().includes("/api/levels"), { timeout: 5000 }).catch(() => null);
  await off.click();
  check((await lv)?.ok(), "Policies: an action level is not saved");
  await page.waitForTimeout(500);
  check(await page.locator(`#sec-levels [data-lvk="${offKey}"]`).getAttribute("aria-checked") === "true", "Policies: the saved action level does not show");
  const apWas = await page.locator("#sec-intake [data-bautopromote]").isChecked();
  const bp = page.waitForResponse(r => r.request().method() === "POST" && r.url().includes("/api/board"), { timeout: 5000 }).catch(() => null);
  await page.click("#sec-intake [data-bautopromote]");
  check((await bp)?.ok(), "Policies: Auto-promote is not saved");
  await page.waitForTimeout(500);
  check(await page.locator("#sec-intake [data-bautopromote]").isChecked() === !apWas, "Policies: Auto-promote does not keep its new state");
  check(await page.locator("#sec-intake #boardRules").isVisible(), "Policies: intake rules list is open");
  check(await page.locator("#sec-comms [data-rc-product]").count() > 0 && await page.locator("#sec-comms .rc-rules-grid").count() === 1, "Policies: comms rules and product selector");
  const impact = '#sec-growth [data-gr-w="impact"]';
  await page.fill(impact, "2.5");
  // the seed has no open PR, so no Review routing filter: an Action levels filter redraws the same page
  await page.click('#sec-levels [data-lv-filter="ask"]');
  await page.click('#sec-levels [data-lv-filter="all"]');
  check(await page.inputValue(impact) === "2.5", `Policies: another section's filter loses the typed weight: ${await page.inputValue(impact)}`);
  await page.fill(impact, "2.5");
  const gw = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/growth"), { timeout: 5000 }).catch(() => null);
  await page.click('#sec-growth [data-gr="weights"]');
  check((await gw)?.postDataJSON().impact === 2.5, "Policies: the typed growth weight is not the one saved");
  // the reply redraws the section: type only after it
  await page.waitForFunction(() => document.querySelector("#toast").textContent.includes("Weights saved"));
  await page.waitForFunction(() => !document.querySelector('#sec-growth [data-gr="weights"]').disabled);
  check(await page.inputValue(impact) === "2.5", `Policies: the saved weight does not show: ${await page.inputValue(impact)}`);
  // a default-applied choice being changed: the note and the pick survive another section's redraw
  const answers = [];
  await page.route("**/api/answers*", r => { answers.push(r.request().postDataJSON()); return r.fulfill({ status: 200, contentType: "application/json", body: "{}" }); });
  await page.evaluate(() => {
    DATA.levers.push({ id: "zzd", project: "healthy", title: "Which store", applied: true, reco: "a", options: [["a", "A"], ["b", "B"]], at: DATA.builtAt, why: "reversible" });
    render();
  });
  const chg = '[data-lv-default="zzd"]';
  await page.click(`${chg} [data-lever]`);
  await page.check(`${chg} input[value="b"]`);
  await page.fill(`${chg} textarea`, "take B, it is cheaper");
  await page.click("#sec-intake [data-bautopromote]");
  await page.waitForTimeout(800);
  check(await page.inputValue(`${chg} textarea`) === "take B, it is cheaper", `Policies: Auto-promote loses the Change note: "${await page.inputValue(`${chg} textarea`)}"`);
  check(await page.isChecked(`${chg} input[value="b"]`), "Policies: Auto-promote loses the picked option");
  await page.click(`${chg} button[type="submit"]`);
  await page.waitForTimeout(500);
  check(answers[0]?.zzd?.choice === "b" && answers[0]?.zzd?.note === "take B, it is cheaper", `Policies: Save answer posted ${JSON.stringify(answers)}`);
  await page.click(`${chg} [data-lever]`);
  check(await page.inputValue(`${chg} textarea`) === "", "Policies: a saved note comes back as a draft");
  await page.fill(`${chg} textarea`, "never mind");
  await page.click(`${chg} [data-lever]`);
  await page.click(`${chg} [data-lever]`);
  check(await page.inputValue(`${chg} textarea`) === "", "Policies: a closed note comes back");
  await page.click(`${chg} [data-lever]`);
  await page.unroute("**/api/answers*");
  await page.fill('#sec-growth [data-gr-new="label"]', "No popups");
  await page.fill('#sec-growth [data-gr-new="tag"]', "popup");
  // another section of the same page redraws it: the half-typed rule must stay
  const redraw = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/levels"), { timeout: 5000 }).catch(() => null);
  await page.click('#sec-levels [data-lv-set][data-lvl="allowed"]:not([disabled]):not(.locked-on) >> nth=0');
  check(Boolean(await redraw), "Policies: the second level change did not save");
  await page.waitForTimeout(800);
  check(await page.inputValue('#sec-growth [data-gr-new="label"]') === "No popups", "Policies: an action level change loses the typed growth rule");
  await page.click('#sec-growth [data-gr="rule_add"]');
  await page.waitForSelector('#sec-growth [data-gr="rule_remove"]', { timeout: 5000 });
  check(await page.inputValue('#sec-growth [data-gr-new="label"]') === "", "Policies: the rule fields keep the added rule");
  await page.click('#sec-growth [data-gr="rule_remove"]');
  await page.waitForSelector('#sec-growth [data-gr="rule_remove"]', { state: "detached", timeout: 5000 });
  await page.screenshot({ path: path.join(outDir, "policies-1280.png"), fullPage: true });
  // the Ask chip names the tab, not the section in the address
  await page.locator("#sec-growth").scrollIntoViewIfNeeded();
  await page.keyboard.press("/");
  await page.waitForSelector("#askCtx .ask-chip", { timeout: 5000 });
  const chip = await page.locator("#askCtx").innerText();
  check(chip.includes("Settings > Policies") && !chip.includes("Action levels"), `Policies: the Ask chip says "${chip}"`);
  await page.click("[data-ask-close]");
  // the product in the address picks the comms rules (the seed has comms for one product: add a second)
  await page.evaluate(() => { DATA.comms.products.store = { ...DATA.comms.products.acme }; render(); });
  const keys = await page.locator("#sec-comms [data-rc-product]").evaluateAll(els => els.map(e => e.dataset.rcProduct));
  check(keys.length > 1, `Policies: one comms product only (${keys})`);
  await go(page, `#/${keys.at(-1)}/ship/comms/rules`);
  await page.waitForSelector("#sec-comms .rc", { timeout: 8000 }).catch(() => {});
  check(await page.locator(`#sec-comms [data-rc-product="${keys.at(-1)}"].active`).count() === 1, `Policies: ${keys.at(-1)} in the address, ${await page.locator("#sec-comms [data-rc-product].active").getAttribute("data-rc-product")} selected`);
  await page.close();

  // ---- 320 px ----
  const phone = await open(320, "#/all/agents/live", async p => { await fakeSupport(p); await fakeQuota(p); });
  for (const h of ["agents/live", "agents/team", "agents/team/supervisor", "agents/team/pm", "agents/team/growth", "agents/team/growth-history", "agents/team/content", "factory/spend", "factory/health", "settings/policies"]) {
    await go(phone, `#/all/${h}`);
    const over = await sideways(phone);
    check(over <= 0, `320: ${h} scrolls sideways by ${over}px`);
    await phone.screenshot({ path: path.join(outDir, `${h.replace(/\//g, "_")}-320.png`) });
  }
  // the same pages with something in them: an open session panel and an open quota entry
  await go(phone, "#/all/agents/live");
  await addSession(phone);
  await phone.click("#sec-sessions [data-agent-msg]:not([disabled])");
  check(await sideways(phone) <= 0, "320: an open session message panel scrolls sideways");
  await go(phone, "#/all/factory/spend");
  await phone.click('#sec-quota [data-qb-edit="a1|gemini"]');
  check(await sideways(phone) <= 0, "320: an open quota entry scrolls sideways");
  await go(phone, "#/all/agents/team/pm");
  await phone.click('#flowSideBody [data-ask-kind="pm"]');
  await phone.waitForSelector("#askPm [data-pm-talk]");
  await phone.waitForTimeout(500);
  check(await sideways(phone) <= 0, "320: the PM panel scrolls sideways");
  await phone.screenshot({ path: path.join(outDir, "pm-panel-320.png") });
  await phone.close();
} catch (e) {
  problems.push(`test crashed: ${e.stack || e}`);
}

await browser.close();
server.kill("SIGTERM");
console.log(`agents browser test: ${checks} checks, ${problems.length} problem(s)`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log(`PASS. screenshots in ${outDir}`);
