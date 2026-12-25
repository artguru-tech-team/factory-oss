// Playwright browser test for handing an inbox item on to a teammate or an autopilot worker:
// the Send to… dialog (default timeout, viewer disabled, paused worker, failed send with retry), the Delegated and
// Worker queue tabs, the teammate's view (banner, answer, hand back with a required note), an item returned by the
// server's sweep (first in Waiting, "Returned" tag and note), the empty states, a clean console, and no sideways
// scroll at 390 px. Real signed Access logins reach the real server (see setup_inbox_send_browser.py).
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_send_browser.mjs

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
let playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
if (!playwrightPath.endsWith(".mjs") && !playwrightPath.endsWith(".js")) playwrightPath = path.join(playwrightPath, "index.mjs");
const { chromium } = await import(playwrightPath);

const shotsDir = process.env.SHOTS_DIR || "";
if (shotsDir) fs.mkdirSync(shotsDir, { recursive: true });

const proc = spawn("python3", [path.join(__dirname, "setup_inbox_send_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);

const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) {
      try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); }
    }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const ids = info.ids;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) { problems.push(`${name}: ${extra}`); console.log(`  FAIL ${name} ${extra}`); }
  else console.log(`  ok  ${name}`);
};
const shot = async (page, name) => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name), fullPage: false }); };
const state = () => JSON.parse(fs.readFileSync(path.join(info.factoryHome, "inbox.json"), "utf8"));
const item = id => state().items.find(i => i.id === id);
const answers = () => JSON.parse(fs.readFileSync(path.join(info.factoryHome, "answers.json"), "utf8"));

const login = async (who, width = 1280, height = 900) => {
  const ctx = await browser.newContext({
    viewport: { width, height },
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", d => { errors.push(`unexpected dialog: ${d.message()}`); d.dismiss(); });
  return { ctx, page, errors };
};
const go = async (page, tab) => {
  await page.goto(`${info.url}#/all/inbox/${tab}`, { waitUntil: "networkidle" });
  await page.waitForSelector(".tabs [data-gtab]");
  await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
};
const tab = async (page, name) => { await page.click(`[data-gtab="${name}"]`); await page.waitForTimeout(150); };
const rowOf = (page, id) => page.locator(`[data-id="${id}"]`);
const overflow = page => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const tabNames = page => page.$$eval(".tabs [data-gtab]", els => els.map(e => e.dataset.gtab));
const pillAll = page => page.$eval(`#main [data-inbox-prod="all"] .mono`, e => e.textContent);
const tabCount = (page, name) => page.$eval(`.tabs [data-gtab="${name}"] .sd-n`, e => e.textContent);
const order = page => page.$$eval("#main .ib", els => els.map(e => e.dataset.id));

try {
  // ---------------- the owner ----------------
  const o = await login("olive");
  await go(o.page, "waiting");
  check("owner sees Waiting on me, Delegated, Worker queue, Decisions", (await tabNames(o.page)).join() === "waiting,delegated,queue,decisions", (await tabNames(o.page)).join());
  const waitOrder = await order(o.page);
  check("returned items come first in Waiting", waitOrder[0] === ids.late && waitOrder.includes(ids.open), waitOrder.join());
  check("what was sent is not in the owner's Waiting list", !waitOrder.includes(ids.toSam) && !waitOrder.includes(ids.queued), waitOrder.join());
  const noSnooze = await o.page.evaluate(id => snzWhyNot(DATA.levers.find(x => x.id === id)), ids.toSam);
  check("the project page offers no Snooze on a sent item", /take it back first/.test(noSnooze), noSnooze);
  check("the returned item carries an orange Returned tag", (await rowOf(o.page, ids.late).locator(".badge.ret").innerText()) === "Returned");
  await rowOf(o.page, ids.late).locator("[data-lever]").click();
  const banner = await rowOf(o.page, ids.late).locator(".sd-note.ret").innerText();
  check("returned banner names who did not answer, and when", /Returned to you\./.test(banner) && /Lina Haddad did not answer in 72 h/.test(banner) && /Jo set this up, ask her\./.test(banner), banner);
  const hist = await rowOf(o.page, ids.late).locator(".sd-hist").innerText();
  check("history shows the send and the return", /sent it to Lina Haddad \(returns after 72 h\)/.test(hist) && /Returned to you: Lina Haddad did not answer in 72 h/.test(hist), hist);
  check("a returned item can be sent again", (await rowOf(o.page, ids.late).locator("[data-dl-send]").count()) === 1);
  await shot(o.page, "01-owner-waiting-returned-1280.png");
  await rowOf(o.page, ids.late).locator("[data-lever]").click();

  // the gate cannot be sent
  await rowOf(o.page, ids.gate).locator("[data-lever]").click();
  check("a gate shows the lock line and no Send button", (await rowOf(o.page, ids.gate).locator(".sd-lock").count()) === 1 && (await rowOf(o.page, ids.gate).locator("[data-dl-send]").count()) === 0);
  await rowOf(o.page, ids.gate).locator("[data-lever]").click();
  // an ask the factory files itself and acts on (a merge batch) cannot be sent either
  await rowOf(o.page, ids.system).locator("[data-lever]").click();
  check("a system-filed ask shows the lock line and no Send button", (await rowOf(o.page, ids.system).locator(".sd-lock").count()) === 1 && (await rowOf(o.page, ids.system).locator("[data-dl-send]").count()) === 0);
  await rowOf(o.page, ids.system).locator("[data-lever]").click();

  // send dialog
  await rowOf(o.page, ids.open).locator("[data-lever]").click();
  await rowOf(o.page, ids.open).locator("[data-dl-send]").click();
  await o.page.waitForSelector("#sendDlg[open]");
  check("dialog opens on Teammate, Send is off until someone is picked", (await o.page.locator("#sendDlg [data-sd-mode=person]").getAttribute("aria-pressed")) === "true" && (await o.page.locator("[data-sd-go]").isDisabled()));
  check("the viewer cannot be picked", await o.page.locator('#sendDlg input[value="jo"]').isDisabled());
  check("the owner is not in the list", (await o.page.locator('#sendDlg input[value="olive"]').count()) === 0);
  check("the default return time is 24 h and marked", (await o.page.locator("#sdTmo").inputValue()) === "24" && /24 h \(default\)/.test(await o.page.locator("#sdTmo option:checked").innerText()));
  check("timeout options are 24, 48, 72 h and 1 week", (await o.page.$$eval("#sdTmo option", os => os.map(x => x.value))).join() === "24,48,72,168");
  const carry = await o.page.locator(".sd-carry").innerText();
  check("Travels with it lists links and history", /2 links/.test(carry) && /the full history \(1 event\)/.test(carry), carry);
  await o.page.locator('#sendDlg input[value="sam"]').check();
  await o.page.fill("#sdNote", "Sam, you know checkout best.");
  check("Send says to whom", (await o.page.locator("[data-sd-go]").innerText()) === "Send to Sam");
  await shot(o.page, "02-send-dialog-teammate-1280.png");
  // a failed send leaves the dialog open
  await o.page.route("**/api/inbox/send*", r => r.fulfill({ status: 502, contentType: "application/json", body: JSON.stringify({ error: "the server did not answer (502)" }) }));
  await o.page.click("[data-sd-go]");
  await o.page.waitForSelector(".sd-err");
  check("a failed send leaves the dialog open with a retry", (await o.page.locator("#sendDlg[open]").count()) === 1 && (await o.page.locator("[data-sd-go]").innerText()) === "Try again" && /Nothing was sent/.test(await o.page.locator(".sd-err").innerText()));
  check("the note survives the failed send", (await o.page.inputValue("#sdNote")) === "Sam, you know checkout best.");
  check("nothing was saved by the failed send", !item(ids.open).delegation);
  await shot(o.page, "03-send-dialog-error-1280.png");
  await o.page.unroute("**/api/inbox/send*");
  // the browser logs the 502 we forced; that one console error is expected
  const keepErrors = o.errors.filter(e => !/status of 502/.test(e));
  o.errors.length = 0; o.errors.push(...keepErrors);
  await o.page.selectOption("#sdTmo", "48");
  await o.page.click("[data-sd-go]");
  await o.page.waitForSelector("#sendDlg:not([open])", { state: "attached" });
  const sent = item(ids.open).delegation;
  check("the send is saved with the note and the timeout", sent.to.id === "sam" && sent.timeoutH === 48 && sent.note === "Sam, you know checkout best." && sent.status === "waiting", JSON.stringify(sent));
  check("the item left Waiting", !(await order(o.page)).includes(ids.open));
  await o.page.waitForSelector(".toast");
  check("the toast says where it went", /Sent to Sam Rivera\. It is in Delegated/.test(await o.page.locator("#toast").innerText()));

  // worker dialog: a paused worker warns
  await rowOf(o.page, ids.second).locator("[data-lever]").click();
  await rowOf(o.page, ids.second).locator("[data-dl-send]").click();
  await o.page.waitForSelector("#sendDlg[open]");
  await o.page.click("[data-sd-mode=worker]");
  await o.page.locator('#sendDlg input[value="deps-bot"]').check();
  check("a paused worker shows a warning, and can still be picked", /deps-bot is paused/.test(await o.page.locator(".sd-warn").innerText()) && !(await o.page.locator("[data-sd-go]").isDisabled()));
  await shot(o.page, "04-send-dialog-worker-paused-1280.png");
  await o.page.locator('#sendDlg input[value="fix-lane"]').check();
  check("a running worker shows no warning", (await o.page.locator(".sd-warn").count()) === 0);
  await o.page.fill("#sdNote", "Pick Board.");
  await o.page.click("[data-sd-go]");
  await o.page.waitForSelector("#sendDlg:not([open])", { state: "attached" });
  check("the worker send is queued", item(ids.second).delegation.status === "queued" && item(ids.second).delegation.to.id === "fix-lane");

  // Delegated tab
  await tab(o.page, "delegated");
  const del = await order(o.page);
  check("Delegated lists what is out with people, not workers", del.includes(ids.open) && del.includes(ids.toSam) && del.includes(ids.toLina) && !del.includes(ids.second), del.join());
  const lateBar = await rowOf(o.page, ids.toLina).locator(".sd-timebar").getAttribute("class");
  check("the bar turns orange when little time is left", /late/.test(lateBar), lateBar);
  await rowOf(o.page, ids.toSam).locator("[data-dl-open]").click();
  const sub = await rowOf(o.page, ids.toSam).locator(".s").innerText();
  check("a row says who has it and when it comes back", /with Sam Rivera/.test(sub) && /back to you in 18 h/.test(sub), sub);
  await o.page.click(`[data-dl-nudge="${ids.toSam}"]`);
  await o.page.waitForFunction(id => /nudged Sam Rivera/.test(document.querySelector(`[data-id="${id}"] .sd-hist`)?.innerText || ""), ids.toSam);
  check("Nudge stamps nudgedAt and adds a history line", Boolean(item(ids.toSam).delegation.nudgedAt));
  await o.page.selectOption(`[data-dl-retime="${ids.toSam}"]`, "72");
  await o.page.waitForFunction(id => /changed the return time to 72 h/.test(document.querySelector(`[data-id="${id}"] .sd-hist`)?.innerText || ""), ids.toSam);
  check("changing Return after saves the new timeout", item(ids.toSam).delegation.timeoutH === 72);
  await shot(o.page, "05-owner-delegated-1280.png");
  check("the product filter counts the delegated list", await pillAll(o.page) === await tabCount(o.page, "delegated"), `${await pillAll(o.page)} vs ${await tabCount(o.page, "delegated")}`);
  await o.page.locator(`#main [data-inbox-prod]:not([data-inbox-prod="all"])`).first().click();
  check("a product filter stays on the delegated list", o.page.url().endsWith("/today/delegated") && !o.page.url().includes("#/all/"), o.page.url());
  await o.page.click(`#main [data-inbox-prod="all"]`);
  check("All products stays on the delegated list", o.page.url().endsWith("#/all/today/delegated"), o.page.url());
  await o.page.click(`[data-dl-takeback="${ids.toSam}"]`);
  await o.page.waitForFunction(id => !document.querySelector(`[data-id="${id}"]`), ids.toSam);
  check("Take it back clears the delegation", !item(ids.toSam).delegation);

  // Worker queue
  await tab(o.page, "queue");
  const q = await order(o.page);
  check("Worker queue lists queued, picked, done and returned", [ids.queued, ids.second, ids.picked, ids.done, ids.workerReturn].every(x => q.includes(x)), q.join());
  const label = async id => rowOf(o.page, id).locator(".sd-state").innerText();
  check("each row has its state", (await label(ids.queued)) === "Queued" && (await label(ids.picked)) === "Picked up" && (await label(ids.done)) === "Done" && (await label(ids.workerReturn)) === "Returned to you");
  check("a paused worker says so on its queued row", /worker paused/.test(await rowOf(o.page, ids.queued).locator(".s").innerText()));
  await rowOf(o.page, ids.done).locator("[data-dl-open]").click();
  const doneBox = await rowOf(o.page, ids.done).locator(".sd-note.done").innerText();
  const doneLink = await rowOf(o.page, ids.done).locator(".sd-note.done a").getAttribute("href");
  check("a done row shows the result and its PR link", /Opened PR #417/.test(doneBox) && doneLink === "https://github.com/acme/app/pull/417", doneBox + " " + doneLink);
  await rowOf(o.page, ids.workerReturn).locator("[data-dl-open]").click();
  check("a returned row shows why", /money path/.test(await rowOf(o.page, ids.workerReturn).locator(".sd-note.ret").innerText()));
  await shot(o.page, "06-owner-worker-queue-1280.png");
  check("the product filter counts the queue list", await pillAll(o.page) === await tabCount(o.page, "queue"), `${await pillAll(o.page)} vs ${await tabCount(o.page, "queue")}`);
  await o.page.locator(`#main [data-inbox-prod]:not([data-inbox-prod="all"])`).first().click();
  check("a product filter stays on the queue list", o.page.url().endsWith("/today/queue") && !o.page.url().includes("#/all/"), o.page.url());
  await o.page.click(`#main [data-inbox-prod="all"]`);
  check("All products stays on the queue list", o.page.url().endsWith("#/all/today/queue"), o.page.url());
  await rowOf(o.page, ids.second).locator("[data-dl-open]").click();
  await o.page.click(`[data-dl-takeback="${ids.second}"]`);
  await o.page.waitForFunction(id => !document.querySelector(`[data-id="${id}"]`), ids.second);
  check("a queued item can be taken back", !item(ids.second).delegation);
  const waitAfter = await (async () => { await tab(o.page, "waiting"); return order(o.page); })();
  check("a returned worker item is in Waiting with its tag", waitAfter.includes(ids.workerReturn) && (await rowOf(o.page, ids.workerReturn).locator(".badge.ret").count()) === 1);

  // the sweep, from the CLI, is the only thing that returns on a timeout
  const py = `import json,sys,datetime;p=sys.argv[1]+"/inbox.json";d=json.load(open(p))
for i in d["items"]:
    if i["id"]==sys.argv[2]:
        i["delegation"]["sentAt"]=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
json.dump(d,open(p,"w"))`;
  spawnSync("python3", ["-c", py, info.factoryHome, ids.sweep], { env: { ...process.env, FACTORY_HOME: info.factoryHome } });
  check("before the sweep the item is still with Sam", Boolean(item(ids.sweep).delegation));
  const sw2 = spawnSync("python3", [info.bin, "inbox", "sweep"], { env: { ...process.env, FACTORY_HOME: info.factoryHome } });
  check("factory inbox sweep returns it", sw2.status === 0 && /returned 1 item: /.test(sw2.stdout.toString()) && sw2.stdout.toString().includes(ids.sweep), sw2.stdout.toString() + sw2.stderr.toString());
  await o.page.evaluate(() => pollInbox());
  await o.page.waitForFunction(id => document.querySelector(`[data-id="${id}"] .badge.ret`), ids.sweep);
  const afterSweep = await order(o.page);
  check("the swept item is back in Waiting, among the first", afterSweep.slice(0, 3).includes(ids.sweep), afterSweep.join());
  await rowOf(o.page, ids.sweep).locator("[data-lever]").click();
  check("its banner says Sam did not answer in 24 h", /Sam Rivera did not answer in 24 h/.test(await rowOf(o.page, ids.sweep).locator(".sd-note.ret").innerText()));
  const sweepCount = (await rowOf(o.page, ids.sweep).locator(".sd-hist li").allInnerTexts()).filter(t => /did not answer/.test(t)).length;
  check("one history line for the return", sweepCount === 1, String(sweepCount));
  await shot(o.page, "07-owner-swept-return-1280.png");

  // empty states
  for (const [t, big] of [["waiting", "Nothing waits on you."], ["delegated", "Nothing is out with a teammate."], ["queue", "The worker queue is empty."]]) {
    await tab(o.page, t);
    await o.page.evaluate(() => { DATA.levers = []; render(); });
    check(`${t} has its own empty state`, (await o.page.locator("#main .empty .sd-big").innerText()) === big);
    if (t === "delegated") await shot(o.page, "08-owner-empty-delegated-1280.png");
  }
  check("owner page: console stays clean", o.errors.length === 0, o.errors.join(" | "));
  await o.ctx.close();

  // ---------------- a teammate: Sam, the PM ----------------
  const s = await login("sam");
  await go(s.page, "waiting");
  check("a teammate sees Waiting on me and Decisions only", (await tabNames(s.page)).join() === "waiting,decisions", (await tabNames(s.page)).join());
  const sOrder = await order(s.page);
  check("Sam's Waiting list holds what was sent to Sam", sOrder.includes(ids.handback) && sOrder.includes(ids.open), sOrder.join());
  check("an item sent to someone else is not in Sam's list", !sOrder.includes(ids.toLina));
  const tag = await rowOf(s.page, ids.handback).locator(".badge.del").innerText();
  check("the row says Sent by the owner and when it goes back", /^Sent by the owner · back in 2\d h$/.test(tag), tag);
  await rowOf(s.page, ids.handback).locator("[data-lever]").click();
  const sb = await rowOf(s.page, ids.handback).locator(".sd-note.sent").innerText();
  check("the banner carries the owner's note and the deadline", /owner sent you this/.test(sb) && /Jo set this up, ask her\./.test(sb) && /If you do not answer by/.test(sb) && /goes straight to/.test(sb), sb);
  const sHist = await rowOf(s.page, ids.handback).locator(".sd-hist").innerText();
  check("history says The owner, not You", /The owner sent it to Sam Rivera/.test(sHist) && !/\bYou\b/.test(sHist), sHist);
  const holderWhy = await s.page.evaluate(id => snzWhyNot(DATA.levers.find(x => x.id === id)), ids.handback);
  check("the holder is told only the owner can snooze", holderWhy === "Only the owner can snooze.", holderWhy);
  await shot(s.page, "09-teammate-waiting-1280.png");
  // hand back needs a note
  await rowOf(s.page, ids.handback).locator("[data-dl-hb]").click();
  await s.page.click(`[data-dl-hb-go="${ids.handback}"]`);
  check("handing back without a note is refused", /Say why/.test(await s.page.locator("#dlHbMsg").innerText()) && Boolean(item(ids.handback).delegation));
  await s.page.fill("#dlHbNote", "I do not know this one: Jo set it up.");
  // a snooze change elsewhere (a poll, or its time came) redraws the page: the note being typed stays
  await s.page.evaluate(() => snzRedraw());
  const kept = [await s.page.inputValue("#dlHbNote"), await s.page.evaluate(() => document.activeElement?.id)];
  check("a snooze redraw keeps the hand-back note and focus", kept.join() === "I do not know this one: Jo set it up.,dlHbNote", kept.join());
  await shot(s.page, "10-teammate-hand-back-1280.png");
  await s.page.click(`[data-dl-hb-go="${ids.handback}"]`);
  await s.page.waitForFunction(id => !document.querySelector(`[data-id="${id}"]`), ids.handback);
  const back = item(ids.handback);
  check("handing back returns it to the owner with the note", !back.delegation && back.returned.why === "handback" && back.returned.note === "I do not know this one: Jo set it up.", JSON.stringify(back.returned));
  await tab(s.page, "decisions");
  check("Sam's History tab opens", (await s.page.locator("#main").innerText()).includes("Decision log"));
  check("teammate page: console stays clean", s.errors.length === 0, s.errors.join(" | "));
  await s.ctx.close();

  // ---------------- a teammate who is only a reviewer: Lina answers ----------------
  const l = await login("lina");
  await go(l.page, "waiting");
  const lOrder = await order(l.page);
  check("Lina, who is not a PM, sees the item sent to her", lOrder.includes(ids.toLina), lOrder.join());
  await rowOf(l.page, ids.toLina).locator("[data-lever]").click();
  await rowOf(l.page, ids.toLina).locator('input[name="c"][value="a"]').check();
  await rowOf(l.page, ids.toLina).locator("textarea[name=note]").fill("Two scripts still call it.");
  await rowOf(l.page, ids.toLina).locator("button[type=submit]").click();
  await l.page.waitForFunction(id => /Answered by Lina Haddad/.test(document.querySelector(`[data-id="${id}"]`)?.innerText || ""), ids.toLina);
  const a = answers()[ids.toLina];
  check("her answer is saved with her name and goes to the agent", a.choice === "a" && a.by.id === "lina" && a.note === "Two scripts still call it.", JSON.stringify(a));
  check("the item keeps a history line for the answer", /answered: Keep it|answered: Quarantine/.test(item(ids.toLina).history.map(h => h.text).join("|")) || item(ids.toLina).history.some(h => /^answered:/.test(h.text)));
  check("reviewer page: console stays clean", l.errors.length === 0, l.errors.join(" | "));
  await l.ctx.close();

  // ---------------- c3: a member sends to a viewer, who reads it and answers nothing ----------------
  const ms = await login("sam");
  await go(ms.page, "waiting");
  await rowOf(ms.page, ids.open).locator("[data-lever]").click();
  check("a member has no Send to… on an item sent to them", (await rowOf(ms.page, ids.open).locator("[data-dl-send]").count()) === 0);
  await rowOf(ms.page, ids.pmItem).locator("[data-lever]").click();
  check("a member sees Send to… on an item that waits on them", (await rowOf(ms.page, ids.pmItem).locator("[data-dl-send]").count()) === 1);
  await rowOf(ms.page, ids.pmItem).locator("[data-dl-send]").click();
  await ms.page.waitForSelector("#sendDlg[open]");
  check("a member picks a person, not a worker", (await ms.page.locator("[data-sd-mode=worker]").count()) === 0);
  check("a viewer can be picked and says what they get", !(await ms.page.locator('#sendDlg input[value="vic"]').isDisabled()) && /reads it, cannot answer/.test(await ms.page.locator("#sendDlg .sd-who").innerText()));
  await ms.page.locator('#sendDlg input[value="vic"]').check();
  await ms.page.fill("#sdNote", "For your information.");
  await ms.page.click("[data-sd-go]");
  await ms.page.waitForSelector("#sendDlg:not([open])", { state: "attached" });
  const toVic = item(ids.pmItem).delegation;
  check("the member's send is saved, by the member", toVic.to.id === "vic" && toVic.by === "sam", JSON.stringify(toVic));
  await ms.ctx.close();
  const vw = await login("vic");
  await go(vw.page, "waiting");
  check("the viewer's Today shows the item", (await order(vw.page)).includes(ids.pmItem), (await order(vw.page)).join());
  await rowOf(vw.page, ids.pmItem).locator("[data-lever]").click();
  const roBanner = await rowOf(vw.page, ids.pmItem).locator("[data-readonly]").innerText();
  check("it says Sam sent it to read, and that a viewer cannot answer", /Sam Rivera sent you this to read/.test(roBanner) && /cannot answer/.test(roBanner), roBanner);
  check("the viewer has no answer options, no Save answer and no note box", (await rowOf(vw.page, ids.pmItem).locator('input[name="c"], button[type=submit], textarea[name=note]').count()) === 0);
  check("the viewer has no Send to… and no Hand back", (await rowOf(vw.page, ids.pmItem).locator("[data-dl-send], [data-dl-hb]").count()) === 0);
  const refused = await vw.page.evaluate(async id => (await fetch("api/inbox/answer", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ [id]: { choice: "a" } }) })).status, ids.pmItem);
  check("the server refuses the viewer's answer anyway", refused === 403, String(refused));
  await shot(vw.page, "14-viewer-today-read-only-1280.png");
  check("viewer page: console stays clean", vw.errors.filter(e => !/status of 403/.test(e)).length === 0, vw.errors.join(" | "));
  await vw.ctx.close();

  // ---------------- c5: the owner invites from People; the link is there when no mail is set up ----------------
  const pe = await login("olive");
  await pe.page.goto(`${info.url}#/all/settings/team`, { waitUntil: "networkidle" });
  await pe.page.waitForSelector("[data-tm-add]");
  await pe.page.fill("#tmEmail", "nia@example.com");
  await pe.page.click("[data-tm-invite]");  // no name: the browser asks for one and nothing is sent
  check("an invite without a name is not sent", (await pe.page.locator("[data-tm-invited]").count()) === 0 && !Object.values(JSON.parse(fs.readFileSync(path.join(info.factoryHome, "config.json"), "utf8")).team.people).some(p => p.email === "nia@example.com"));
  await pe.page.fill("#tmName", "Nia Haddad");
  await pe.page.selectOption("#tmRole", "member");
  await pe.page.click("[data-tm-invite]");
  await pe.page.waitForSelector("[data-tm-invited]");
  const inv = await pe.page.locator("[data-tm-invited]").innerText();
  check("an invite shows who, the role and that no mail was sent", /nia@example\.com is invited as member/.test(inv) && /No mail was sent/.test(inv), inv);
  check("the link to copy is this instance's page", (await pe.page.inputValue("[data-tm-link]")) === info.url, await pe.page.inputValue("[data-tm-link]"));
  const row = pe.page.locator("tr", { hasText: "Nia Haddad" });
  check("the person shows in People as Invited, with role Member", (await row.locator(".badge.warn").innerText()) === "Invited" && (await row.locator("[data-tm-orgrole]").inputValue()) === "member");
  const invitedCfg = JSON.parse(fs.readFileSync(path.join(info.factoryHome, "config.json"), "utf8")).team.people;
  check("the config holds status invited, who and when", Object.values(invitedCfg).some(p => p.email === "nia@example.com" && p.status === "invited" && p.invitedBy === "olive" && p.invitedAt));
  await pe.page.locator("[data-tm-invited]").scrollIntoViewIfNeeded();
  await pe.page.mouse.move(0, 0);
  await pe.page.evaluate(() => document.activeElement?.blur());
  await shot(pe.page, "15-people-invited-1280.png");
  // the last owner cannot be demoted from the screen
  check("the only owner's role select is off", await pe.page.locator('[data-tm-orgrole="olive"]').isDisabled());
  // a role change from the screen
  await pe.page.selectOption('[data-tm-orgrole="jo"]', "viewer");
  await pe.page.waitForFunction(() => TM.data.people.find(p => p.id === "jo").role === "viewer");
  check("the owner makes Jo a viewer from People", JSON.parse(fs.readFileSync(path.join(info.factoryHome, "config.json"), "utf8")).team.people.jo.role === "viewer");
  check("people page: console stays clean", pe.errors.length === 0, pe.errors.join(" | "));
  await pe.ctx.close();

  // ---------------- Sam is demoted to viewer while still holding items ----------------
  const cfgFile = path.join(info.factoryHome, "config.json");
  const cfg = JSON.parse(fs.readFileSync(cfgFile, "utf8"));
  cfg.team.people.sam.projects = { checkout: "viewer" };
  fs.writeFileSync(cfgFile, JSON.stringify(cfg));
  const dm = await login("sam");
  await go(dm.page, "waiting");
  const dmOrder = await order(dm.page);
  check("a holder demoted to viewer no longer has the sent item in Waiting", Boolean(item(ids.open).delegation) && !dmOrder.includes(ids.open), dmOrder.join());
  await shot(dm.page, "13-demoted-holder-1280.png");
  check("demoted page: console stays clean", dm.errors.length === 0, dm.errors.join(" | "));
  await dm.ctx.close();

  // ---------------- 390 px: no sideways scroll ----------------
  const m = await login("olive", 390, 844);
  await go(m.page, "waiting");
  for (const t of ["waiting", "delegated", "queue"]) {
    await tab(m.page, t);
    for (const id of (await order(m.page)).slice(0, 3)) await rowOf(m.page, id).locator("[data-lever],[data-dl-open]").first().click();
    const ov = await overflow(m.page);
    check(`390 px ${t}: no sideways scroll`, ov <= 0, String(ov));
    await shot(m.page, `11-owner-${t}-390.png`);
  }
  await tab(m.page, "waiting");
  const firstOpen = (await order(m.page)).find(id => id === ids.open || id === ids.second || id === ids.empty);
  await rowOf(m.page, firstOpen).locator("[data-lever]").click().catch(() => {});
  if (await rowOf(m.page, firstOpen).locator("[data-dl-send]").count() === 0) await rowOf(m.page, firstOpen).locator("[data-lever]").click();
  await rowOf(m.page, firstOpen).locator("[data-dl-send]").click();
  await m.page.waitForSelector("#sendDlg[open]");
  await m.page.locator('#sendDlg input[value="lina"]').check();
  check("390 px send dialog: no sideways scroll", (await overflow(m.page)) <= 0);
  const dlgBox = await m.page.locator("#sendDlg").boundingBox();
  check("390 px send dialog fits the screen", dlgBox.x >= 0 && dlgBox.x + dlgBox.width <= 390 && dlgBox.y >= 0 && dlgBox.y + dlgBox.height <= 844, JSON.stringify(dlgBox));
  await shot(m.page, "12-send-dialog-390.png");
  check("390 px: console stays clean", m.errors.length === 0, m.errors.join(" | "));
  await m.ctx.close();
} catch (err) {
  problems.push(`test crashed: ${err.stack || err}`);
  console.log(err.stack || err);
} finally {
  await browser.close();
  cleanup();
}

if (problems.length) {
  console.error(`\n${problems.length} problem(s):\n- ` + problems.join("\n- "));
  process.exit(1);
}
console.log("\nall inbox send browser checks passed");
