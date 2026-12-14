// Playwright browser test for a new instance: a FACTORY_HOME with no product, project, item or agent.
// Covers:
// - The page opens on Settings > Products & sources, and its checklist (factory doctor) shows the failing check first
//   with a way to fix it
// - The doctor checks run once on the first visit, never per page load (a reload and a second visit only read the
//   saved run), and the Refresh button runs them again
// - Every screen of the menu renders at 1280 px and 390 px with no console error (a failed API call counts), no
//   empty panel, no "undefined" or "NaN", no loading state left, and no horizontal scroll at 390 px
// - Today says there is no product yet; no count badge shows a number
// - Settings > Where did it go? has a row for every old view of the seven-group layout, and every row opens a
//   screen that renders
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_empty_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
let resolvedPlaywright = playwrightPath;
if (!resolvedPlaywright.endsWith(".mjs") && !resolvedPlaywright.endsWith(".js")) {
  resolvedPlaywright = path.join(resolvedPlaywright, "index.mjs");
}
const { chromium } = await import(resolvedPlaywright);

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "empty-shots-"));
if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

const serverProc = spawn("python3", [path.join(__dirname, "setup_empty_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const infoPromise = new Promise((resolve, reject) => {
  let buf = "";
  serverProc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) {
      try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); }
    }
  });
  serverProc.on("error", reject);
  serverProc.on("exit", code => { if (code !== 0 && code !== null) reject(new Error(`setup exited ${code}`)); });
});
const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

let url;
try {
  url = (await infoPromise).url;
} catch (err) {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
}
console.log(`Test environment ready at ${url}`);

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (ok, msg) => { checks++; if (!ok) problems.push(msg); };

// a failed API call counts too: on a new instance every route has to answer
async function newPage(viewport) {
  const page = await browser.newPage({ viewport });
  const errors = [], posts = [];
  page.on("console", m => { if (m.type() === "error") errors.push(`console error: ${m.text()}`); });
  page.on("pageerror", e => errors.push(`page error: ${e.message}`));
  page.on("request", r => { if (r.method() === "POST" && r.url().includes("/api/doctor")) posts.push(r.url()); });
  return { page, errors, posts };
}
const settled = page => page.waitForFunction(
  () => !/Loading|Checking|Sweeping/.test(document.querySelector("#main")?.innerText || ""), null, { timeout: 8000 }).catch(() => {});

// ---- 1. the landing page: the checklist ----
{
  const { page, errors, posts } = await newPage({ width: 1280, height: 900 });
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await page.waitForSelector(".chk-row", { timeout: 20000 });
  await settled(page);
  check(await page.evaluate(() => location.hash) === "#/all/settings/sources", `a new instance opens on ${await page.evaluate(() => location.hash)}`);
  const first = await page.evaluate(() => {
    const row = document.querySelector(".chk-row");
    return { name: row.querySelector("b").textContent, word: row.querySelector(".badge").textContent, text: row.textContent };
  });
  check(first.name === "products" && first.word === "Fix this", `the first row is the failing products check (${first.name}, ${first.word})`);
  check(/factory product set/.test(first.text), "the products row says how to add one");
  const fix = await page.evaluate(() => [...document.querySelectorAll(".chk-fix")].length);
  check(fix > 0, "a failing or optional check shows how to fix it");
  const order = await page.evaluate(() => [...document.querySelectorAll(".chk-row .badge")].map(b => b.textContent));
  const rank = { "Fix this": 0, "Not set up": 1, "Passes": 2 };
  check(order.every((w, i) => i === 0 || rank[order[i - 1]] <= rank[w]), `failing checks come first (${order.join(",")})`);
  check(await page.locator("text=No product yet.").count() === 1, "Products says there is no product yet");
  check(posts.length === 1, `the first visit ran the checks once (${posts.length} POST)`);
  // the saved run is served: a reload and another visit read it and do not run the checks again
  const run = await page.evaluate(async () => (await fetch("api/doctor" + Q)).json());
  check(Boolean(run.at) && run.checks.length > 5 && run.running === false, `GET /api/doctor returns the saved run (${run.checks?.length} checks)`);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForSelector(".chk-row");
  await page.click('[data-group="today"]');
  await page.evaluate(() => { location.hash = "#/all/settings/sources"; });
  await page.waitForSelector(".chk-row");
  await settled(page);
  check(posts.length === 1, `a reload and a second visit did not run the checks (${posts.length} POST)`);
  await page.click("[data-setup-run]");
  await page.waitForFunction(() => document.querySelector("[data-setup-run]") && !document.querySelector("[data-setup-run]").disabled && /last run/.test(document.querySelector(".chk-head")?.textContent || ""), null, { timeout: 20000 });
  check(posts.length === 2, `Refresh ran the checks again (${posts.length} POST)`);
  await page.screenshot({ path: path.join(outDir, "empty-checklist.png"), fullPage: true });
  check(errors.length === 0, `landing: ${errors.join("; ")}`);
  await page.close();
}

// ---- 1b. a run already under way (another tab, or a reload during the first run): the page asks again and ends on the result ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  let gets = 0;
  await page.route(/\/api\/doctor/, async r => {
    if (r.request().method() !== "GET") return r.continue();
    gets++;
    const res = await r.fetch(), body = await res.json();
    await r.fulfill({ response: res, json: gets === 1 ? { ...body, running: true } : body });
  });
  await page.goto(url + "#/all/settings/sources", { waitUntil: "domcontentloaded" });
  const done = await page.waitForFunction(() => /last run/.test(document.querySelector(".chk-head")?.textContent || "") && !document.querySelector("[data-setup-run]")?.disabled, null, { timeout: 10000 }).then(() => true, () => false);
  check(done, `a run under way ends on the result with Refresh enabled (${gets} GET, head: ${await page.evaluate(() => document.querySelector(".chk-head")?.textContent)})`);
  check(errors.length === 0, `run under way: ${errors.join("; ")}`);
  await page.close();
}

// ---- 2. every screen, desktop and phone ----
const routes = [];
{
  const { page } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
  routes.push(...await page.evaluate(() => Object.entries(GROUPS).flatMap(([g, G]) => G.tabs.flatMap(t =>
    pillsOf(t).map(([s]) => `#/all/${g}/${t[0]}${s ? "/" + s : ""}`)))));
  await page.close();
}
console.log(`${routes.length} screens`);
check(routes.length >= 55, `the menu lists ${routes.length} screens`);

// what an honest empty screen never shows
const BAD_TEXT = /\b(undefined|NaN|Infinity|null)\b|\[object/;
for (const [name, width, height] of [["1280", 1280, 900], ["390", 390, 844]]) {
  const { page, errors } = await newPage({ width, height });
  for (const hash of routes) {
    const before = errors.length;
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => document.querySelector("#main .tabs-wrap"), null, { timeout: 8000 }).catch(() => {});
    await settled(page);
    await page.waitForTimeout(150);
    const got = await page.evaluate(() => {
      const main = document.querySelector("#main"), out = [];
      const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      for (const e of main.querySelectorAll(".box,.panel,.card,.gr-card,.pm-card,.pm-empty,.pg-sec,section,table,.skel-box")) {
        if (!shown(e)) continue;
        if (e.innerText.trim() === "" && !e.querySelector("svg,img,canvas,input,select,textarea,button,a"))
          out.push(`empty ${e.tagName.toLowerCase()}.${e.className}`);
        if (e.tagName === "TABLE" && e.querySelectorAll("tr").length < 2) out.push(`table with no row: ${e.innerText.slice(0, 40).replace(/\n/g, "|")}`);
      }
      const text = main.innerText;
      const bad = text.match(/\b(undefined|NaN|Infinity|null)\b|\[object/);
      if (bad) out.push(`"${bad[0]}" in ${text.slice(Math.max(0, bad.index - 30), bad.index + 30).replace(/\n/g, " ")}`);
      const wait = text.match(/Loading|Checking|Sweeping/);
      if (wait) out.push(`still "${wait[0]}"`);
      return { out, text: text.trim().length, over: document.documentElement.scrollWidth - innerWidth,
        counts: [...document.querySelectorAll("#side .cnt, #bottombar .cnt")].map(c => c.textContent) };
    });
    check(got.text > 0, `${hash} at ${name}: renders nothing`);
    check(got.out.length === 0, `${hash} at ${name}: ${got.out.join("; ")}`);
    check(got.counts.length === 0, `${hash} at ${name}: a count badge shows ${got.counts.join(",")} with nothing in the factory`);
    if (width === 390) check(got.over <= 0, `${hash} at 390: horizontal scroll of ${got.over}px`);
    check(errors.length === before, `${hash} at ${name}: ${errors.slice(before).join("; ")}`);
  }
  await page.close();
}

// ---- 3. Today points to the checklist ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#main .banner.warn");
  const banner = await page.evaluate(() => ({ text: document.querySelector("#main .banner.warn").textContent, href: document.querySelector("#main .banner.warn a")?.getAttribute("href") }));
  check(/no product yet/.test(banner.text), `Today says there is no product yet (${banner.text})`);
  check(banner.href === "#/all/settings/sources", `Today links to the checklist (${banner.href})`);
  await page.screenshot({ path: path.join(outDir, "empty-today.png") });
  check(errors.length === 0, `today: ${errors.join("; ")}`);
  await page.close();
}

// ---- 4. Where did it go? ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await page.waitForSelector(".cov-page");
  const rows = await page.evaluate(() => OLD_WAY.map(([name, , view, note]) => ({ name, view, note: note || "" })));
  // the old paths of the seven-group layout are the left column of the table in the nav test
  const navTest = fs.readFileSync(path.join(__dirname, "test_nav_browser.mjs"), "utf8");
  const old = navTest.match(/const MOVED = `([^`]*)`/)[1].trim().split("\n").map(l => l.split(" ")[0]);
  check(old.length === 70, `${old.length} old views listed in the nav test`);
  const have = new Set(rows.map(r => r.view));
  for (const o of old) check(have.has(o), `Where did it go? has no row for the old view ${o}`);
  check(rows.every(r => r.name && (r.view || r.note)), "every row names its old screen and either a new place or what became of it");
  const links = await page.evaluate(() => [...document.querySelectorAll("a.cov-page")].map(a => a.getAttribute("href")));
  const gone = rows.filter(r => !r.view || r.note).length;
  check(links.length === rows.length - gone, `${links.length} links for ${rows.length} rows, ${gone} without a place`);
  for (const href of [...new Set(links)]) {
    const before = errors.length;
    await page.goto(url + href, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => document.querySelector("#main .tabs-wrap"), null, { timeout: 8000 }).catch(() => {});
    const got = await page.evaluate(() => ({ hash: location.hash, text: [...document.querySelectorAll("#main > :not(.tabs-wrap):not(.secrow):not(.how-banner)")].map(e => e.textContent).join("").trim().length }));
    check(got.text > 0, `${href} (${got.hash}) renders nothing`);
    check(errors.length === before, `${href}: ${errors.slice(before).join("; ")}`);
  }
  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await page.waitForSelector(".cov-page");
  await page.screenshot({ path: path.join(outDir, "empty-coverage.png"), fullPage: true });
  await page.close();
}

await browser.close();
cleanup();
console.log(`empty instance browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("empty instance browser test: no problems");
