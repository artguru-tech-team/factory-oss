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

try {
  // ---- Live: Control and Sessions on one page ----
  const page = await open(1280, "#/all/agents/live", fakeSupport);
  check(await secs(page) === "control,sessions", `Live sections: ${await secs(page)}`);
  check(await page.locator("#sec-control [data-ctrl-act='cap-inc']").count() === 1, "Live: no daily cap stepper");
  check(await page.locator("#sec-sessions .agents-tbl").count() === 1, "Live: no sessions table");
  const capPost = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/"), { timeout: 5000 }).catch(() => null);
  await page.click("#sec-control [data-ctrl-act='cap-inc']");
  check(Boolean(await capPost), "Live: the cap stepper posts nothing");
  await page.screenshot({ path: path.join(outDir, "live-1280.png"), fullPage: true });
  // Control redraws the page: a half-typed session message under it must stay
  // the seed has no sessions: add one that can receive a message
  await page.evaluate(() => {
    DATA.relayConfigured = true;
    DATA.agents.push({ hc: "zz9", who: "Builder", via: "t3", provider: "test", model: "", state: "run", thread: "t-disputes", canReceive: true, at: DATA.builtAt });
    render();
  });
  await page.click("#sec-sessions [data-agent-msg]:not([disabled])");
  const box = "#sec-sessions textarea[data-agent-input]";
  await page.fill(box, "half typed message");
  await page.click('#sec-control .ctrl-fchip[aria-pressed="false"] >> nth=0');
  check(await page.inputValue(box) === "half typed message", `Live: a Control redraw loses the session message: "${await page.inputValue(box)}"`);
  check(await page.locator("#sec-sessions [data-agent-form] button[type=submit]").isEnabled(), "Live: Send is disabled after the redraw");
  await page.click("#sec-sessions .panel-close-btn");

  // ---- Team: role rows, org chart, timeline ----
  await go(page, "#/all/agents/team");
  const rows = await page.locator(".role-row b").allInnerTexts();
  check(rows.join() === "Supervisor,Product manager,Growth,Support sweep", `Team role rows: ${rows}`);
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

  // ---- Supervisor drawer keeps its live toggle when there is a run ----
  await go(page, "#/all/agents/team/supervisor");
  if (await page.locator("#flowSideBody [data-sv-live]").count()) await page.click("#flowSideBody [data-sv-live]");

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
  const lv = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/levels"), { timeout: 5000 }).catch(() => null);
  await page.click('#sec-levels [data-lv-set][data-lvl="off"]:not([disabled]):not(.locked-on) >> nth=0');
  check(Boolean(await lv), "Policies: an action level saves");
  const bp = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/board"), { timeout: 5000 }).catch(() => null);
  await page.click("#sec-intake [data-bautopromote]");
  check(Boolean(await bp), "Policies: Auto-promote saves");
  check(await page.locator("#sec-intake #boardRules").isVisible(), "Policies: intake rules list is open");
  check(await page.locator("#sec-comms [data-rc-product]").count() > 0 && await page.locator("#sec-comms .rc-rules-grid").count() === 1, "Policies: comms rules and product selector");
  const gw = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/growth"), { timeout: 5000 }).catch(() => null);
  await page.click('#sec-growth [data-gr="weights"]');
  check(Boolean(await gw), "Policies: growth weights save");
  // the reply redraws the section: type only after it
  await page.waitForFunction(() => document.querySelector("#toast").textContent.includes("Weights saved"));
  await page.waitForFunction(() => !document.querySelector('#sec-growth [data-gr="weights"]').disabled);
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
  await page.close();

  // ---- 320 px ----
  const phone = await open(320, "#/all/agents/live", fakeSupport);
  for (const h of ["agents/live", "agents/team", "agents/team/supervisor", "agents/team/pm", "agents/team/growth", "agents/team/content", "factory/spend", "factory/health", "settings/policies"]) {
    await go(phone, `#/all/${h}`);
    const over = await sideways(phone);
    check(over <= 0, `320: ${h} scrolls sideways by ${over}px`);
    await phone.screenshot({ path: path.join(outDir, `${h.replace(/\//g, "_")}-320.png`) });
  }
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
