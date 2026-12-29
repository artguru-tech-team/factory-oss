// Playwright browser test: a link to an inbox item (an ask id) opens that item from Today > Waiting on me itself.
// The links come from the Ask panel (a PM reply, a held "Do it") and the PM talk action. Each must open the item's row,
// on the tab that holds it, and scroll it into view. Already on the Waiting screen the address does not change, so
// the old handler set the same hash and nothing happened.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_item_links_browser.mjs

import { spawn } from "node:child_process";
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

const proc = spawn("python3", [path.join(__dirname, "setup_inbox_item_links_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) { try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); } }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const { ids } = info;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) { problems.push(`${name}: ${extra}`); console.log(`  FAIL ${name}: ${extra}`); } else console.log(`  ok  ${name}`);
};

const at = new Date().toISOString();
// the Ask panel's messages: a PM reply that mentions every kind of item, and a held "Do it" filed as a Today item
const askItems = [
  { id: "m1", text: "Where is it?", to: "PM", at, repliedAt: at,
    reply: `Look at ${ids.other}, ${ids.last}, ${ids.person}, ${ids.worker} and ${ids.answered}.` },
  { id: "m2", text: "Do it", to: "PM", at, mode: "do", item: ids.last },
];

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errors = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  await page.route(u => u.pathname === "/api/ask", r => r.fulfill({ json: { items: askItems } }));

  const start = async () => {
    await page.goto("about:blank");  // a goto to the same address with another hash would keep the page and its open panel
    await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "networkidle" });
    await page.waitForSelector(`[data-lever="${ids.open}"]`);
    await page.click("#askBtn");
    await page.waitForSelector("#askTh .pm-ref");
  };
  const state = id => page.evaluate(id => {
    const row = document.querySelector(`.ib[data-id="${id}"], .it[data-id="${id}"]`);
    const r = row?.getBoundingClientRect();
    return { hash: location.hash, found: !!row, open: !!row?.classList.contains("open"),
      inView: !!r && r.top >= 0 && r.top < innerHeight };
  }, id);
  // the addresses come from the page's own router, not from a copy of its format here
  const hashOf = tab => page.evaluate(t => hrefOf("all", "inbox", t), tab);
  const link = id => `#askTh a.pm-ref:text-is("${id}")`;
  const expectOpen = async (name, id, tab) => {
    const hash = await hashOf(tab);
    await page.waitForTimeout(400);
    const s = await state(id);
    check(`${name}: row opens`, s.found && s.open, JSON.stringify(s));
    check(`${name}: on the tab that holds it`, s.hash === hash, `${s.hash} vs ${hash}`);
    check(`${name}: row is on screen`, s.inView, JSON.stringify(s));
  };

  // 1. a link to an open item, from the Waiting screen
  await start();
  await page.click(link(ids.other));
  await expectOpen("open item from Waiting", ids.other, "waiting");

  // 2. a link to an item far down the list scrolls to it
  await start();
  await page.click(link(ids.last));
  await expectOpen("last item from Waiting", ids.last, "waiting");
  if (shotsDir) await page.screenshot({ path: path.join(shotsDir, "inbox-item-link-last.png") });
  // a background refresh redraws the page: it must not pull the owner back to the row
  await page.evaluate(() => { scrollTo(0, 0); render(); });
  await page.waitForTimeout(200);
  check("a redraw after the jump leaves the scroll alone", await page.evaluate(() => scrollY) === 0);

  // 3. items on other tabs: the link switches tab and opens them
  await start();
  await page.click(link(ids.person));
  await expectOpen("item sent to a person", ids.person, "delegated");
  await start();
  await page.click(link(ids.worker));
  await expectOpen("item in a worker queue", ids.worker, "queue");
  await start();
  const linked = await page.locator(link(ids.answered)).count() === 1;
  check("an answered item's id is a link", linked, "the build gives the decision log no item id, so the link is not drawn");
  if (linked) {
    await page.click(link(ids.answered));
    await page.waitForTimeout(400);
    const s = await state(ids.answered);  // a decision row has nothing to expand: it is found, in view and highlighted
    check("answered item: Decisions tab, row on screen", s.hash === await hashOf("history") && s.found && s.inView, JSON.stringify(s));
  }

  // 4. "Open Today" on a held request
  await start();
  await page.click(`#askTh [data-ask-today="${ids.last}"]`);
  await expectOpen("Open Today from a held request", ids.last, "waiting");

  // 5. the PM talk action "Open <id>"
  await start();
  await page.evaluate(id => {
    const m = { id: "pm1", kind: "pm-reply", text: `${id} is still open`, at: new Date().toISOString() };
    pmTalk.items = [m];
    pmTalkActionRun(pmTalkKey(m), 0);
  }, ids.other);
  await expectOpen("PM action Open <id>", ids.other, "waiting");

  check("no console or page errors", errors.length === 0, errors.join(" | "));
  await page.close();
} finally {
  await browser.close();
  cleanup();
}

if (problems.length) {
  console.error("FAILED:\n" + problems.join("\n"));
  process.exit(1);
}
console.log("inbox item links browser test: ALL CHECKS PASSED");
