// Playwright check for the Org chart view (Agents → Org chart).
// The tab opens from the nav, the owner sits above four lead columns, the Explain toggle shows
// each agent's job on its card (and survives a reload through localStorage), a card opens the
// drawer (what it does, reports to, command, last actions), the timeline lists one lane per
// agent and its filters change the dots. No console errors, and at 390 px the page does not
// scroll horizontally. Screenshots land in docs/screenshots/org-*.png.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_org_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const { chromium } = await import(playwrightPath);

const outDir = path.resolve(repoRoot, "docs", "screenshots");
if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

const setupScript = path.join(__dirname, "setup_org_browser.py");
const serverProc = spawn("python3", [setupScript], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});

let serverInfo = null;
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

try { serverInfo = await infoPromise; } catch (err) {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
}
const { url } = serverInfo;
console.log(`Test environment ready at ${url}`);

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const consoleErrors = [];
const watchConsole = page => {
  page.on("pageerror", err => consoleErrors.push("pageerror: " + err.message));
  page.on("console", msg => { if (msg.type() === "error") consoleErrors.push("console: " + msg.text()); });
};

async function newPage(width) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 } });
  const page = await ctx.newPage();
  watchConsole(page);
  await page.goto(url, { waitUntil: "networkidle" });
  return { ctx, page };
}

// ---- desktop ----
{
  const { ctx, page } = await newPage(1440);

  // the nav opens the tab (the old Org chart section is now Agents > Team > Org chart)
  const navBtn = page.locator('.side [data-group="agents"]');
  if (!(await navBtn.count())) problems.push("no Agents group in the sidebar");
  await page.goto(url + "#/bk/agents/roles/chart");
  await page.waitForSelector(".og-cols");
  if (await page.locator(".og-veil").isVisible()) problems.push("veil visible on first open");

  // the owner on top, four lead columns
  const cols = await page.locator(".og-cols .og-col").count();
  if (cols !== 4) problems.push(`expected 4 lead columns, got ${cols}`);
  const leads = await page.locator(".og-cols .og-col > .og-node.lead .og-nm").allTextContents();
  for (const name of ["Supervisor", "Product manager", "Release manager", "Plumbing"]) {
    if (!leads.some(l => l.includes(name))) problems.push(`lead column missing: ${name}`);
  }
  const owner = await page.locator(".og-owner .og-nm").allTextContents();
  if (!owner.some(o => o.toLowerCase().includes("owner"))) problems.push("no owner card on top");
  const kpis = await page.locator(".og-kpi").count();
  if (kpis < 4) problems.push(`expected the summary KPIs, got ${kpis}`);

  // the Explain toggle: jobs on cards, remembered in localStorage
  const jobVisible = () => page.locator(".og-node .og-job").first().isVisible();
  if (await jobVisible()) problems.push("job text visible before Explain");
  await page.click("#ogExplain");
  if (!(await jobVisible())) problems.push("Explain does not show the job on cards");
  const stored = await page.evaluate(() => localStorage.getItem("org-explain"));
  if (stored !== "1") problems.push("Explain not stored in localStorage org-explain");
  await page.click("#ogExplain");
  if (await jobVisible()) problems.push("Explain toggle does not turn off");
  await page.click("#ogExplain"); // leave it on: the screenshot shows it

  // a card of a role with outputs opens its role drawer, where the card text is "About this role"
  await page.locator('.og-node[data-og-id="supervisor"]').first().click();
  await page.waitForSelector("#flowSide[open] .role-about");
  await page.click("#flowSide .role-about summary");
  const drawerText = (await page.locator("#flowSide .role-about").innerText()).toLowerCase();
  for (const needle of ["what it does", "how it fits", "command", "factory supervise"]) {
    if (!drawerText.includes(needle)) problems.push(`drawer missing: ${needle}`);
  }
  await page.click("[data-flow-side-close]");
  await page.waitForFunction(() => !document.querySelector("#flowSide").open);

  // the owner's answer shows as an answered action
  await page.locator('.og-node[data-og-id="owner"]').first().click();
  await page.waitForSelector(".og-drawer.on");
  const ownerDrawer = await page.locator(".og-drawer").innerText();
  if (!ownerDrawer.includes("Answered a17")) problems.push("owner drawer does not show the answered item");
  await page.click("#ogClose");

  // the five session roles render as cards under Dispatcher
  for (const roleId of ["prototyper", "builder", "reviewer", "simplifier", "triage-session"]) {
    const count = await page.locator(`.og-node[data-og-id="${roleId}"]`).count();
    if (count !== 1) problems.push(`expected 1 card for session role ${roleId}, got ${count}`);
  }
  if ((await page.locator('.og-node[data-og-id="builders"]').count()) !== 0) {
    problems.push("old lumped builders card still rendered");
  }

  // session role drawer shows skills, sessions (live / 24 h), and failure rate (plus none-finished case)
  await page.locator('.og-node[data-og-id="builder"]').first().click();
  await page.waitForSelector(".og-drawer.on");
  const builderDrawer = (await page.locator(".og-drawer").innerText()).toLowerCase();
  for (const needle of ["reports to", "when", "skills", "factory-policies", "sessions", "1 live / 3 in 24 h", "failure rate", "50%", "last actions (24 h)"]) {
    if (!builderDrawer.includes(needle)) problems.push(`builder drawer missing: ${needle}`);
  }
  await page.click("#ogClose");

  await page.locator('.og-node[data-og-id="prototyper"]').first().click();
  await page.waitForSelector(".og-drawer.on");
  const protoDrawer = (await page.locator(".og-drawer").innerText()).toLowerCase();
  for (const needle of ["prototype", "1 live / 1 in 24 h", "no finished in 24 h"]) {
    if (!protoDrawer.includes(needle)) problems.push(`prototyper drawer missing: ${needle}`);
  }
  await page.click("#ogClose");

  // the timeline: one lane per agent, filters change the dots
  await page.goto(url + "#/bk/agents/roles/timeline");
  await page.waitForSelector(".og-tl");
  const lanes = await page.locator(".og-lane").count();
  if (lanes < 15) problems.push(`expected one lane per agent (>=15), got ${lanes}`);
  const dotsAll = await page.locator(".og-tl .og-dot").count();
  await page.click('[data-ogtk="ask"]');
  const dotsAsk = await page.locator(".og-tl .og-dot").count();
  await page.click('[data-ogtk="finding"]');
  const dotsFinding = await page.locator(".og-tl .og-dot").count();
  await page.click('[data-ogtk="fail"]');
  const dotsFail = await page.locator(".og-tl .og-dot").count();
  if (!(dotsAll > dotsAsk && dotsAll > dotsFinding)) problems.push(`timeline filters did not shrink the dots (all=${dotsAll} ask=${dotsAsk} finding=${dotsFinding} fail=${dotsFail})`);
  await page.click('[data-ogtk="all"]');
  if ((await page.locator(".og-tl .og-dot").count()) !== dotsAll) problems.push("All filter does not restore the dots");

  // a dot opens the drawer of its agent
  if (dotsAll > 0) {
    const name = await page.locator(".og-tl .og-dot").first().evaluate(d => ogById()[OG().actions[+d.dataset.ogi].agent].name);
    await page.locator(".og-tl .og-dot").first().hover();
    await page.locator(".og-tl .og-dot").first().click();
    await page.waitForTimeout(300);
    const shown = await page.locator(".og-drawer.on, #flowSide[open]").first().innerText().catch(() => "");
    if (!shown.toLowerCase().includes(name.toLowerCase())) problems.push(`a timeline dot of ${name} opened: "${shown.slice(0, 60)}"`);
    await page.click((await page.locator("#flowSide[open]").count()) ? "[data-flow-side-close]" : "#ogClose");
  }

  // the KPI filters dim cards (back on the org view: the timeline has no cards)
  await page.goto(url + "#/bk/agents/roles/chart");
  await page.waitForSelector(".og-cols");
  const cards = await page.locator(".og-cols .og-node").count();
  await page.click('[data-ogf="fail"]');
  const dimmed = await page.locator(".og-cols .og-node.dim").count();
  if (!(dimmed > 0 && dimmed < cards)) problems.push(`the failing KPI did not dim the working cards (${dimmed}/${cards})`);
  await page.click('[data-ogf="fail"]');

  // the Explain state survives a reload
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector(".og-cols");
  if (!(await jobVisible())) problems.push("Explain state lost across a reload");

  await page.screenshot({ path: path.join(outDir, "org-1440.png"), fullPage: false });
  await ctx.close();
}

// ---- phone width ----
{
  const { ctx, page } = await newPage(390);
  // the sidebar is hidden here: the bottom bar opens the group, the hash opens the old Org chart section
  await page.locator('#bottombar [data-group="agents"]').click();
  await page.waitForSelector("[data-gtab='team']");
  await page.goto(url + "#/bk/agents/roles/chart");
  await page.waitForSelector(".og-cols");
  const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  if (scrollWidth > 390) problems.push(`390 px: page scrolls horizontally (scrollWidth ${scrollWidth})`);
  if (!(await page.locator(".og-owner .og-node").count())) problems.push("390 px: no owner card");
  // opening a session role drawer at 390 px does not overflow
  await page.locator('.og-node[data-og-id="builder"]').first().click();
  await page.waitForSelector(".og-drawer.on");
  await page.waitForFunction(() => {
    const r = document.querySelector("#ogDrawer").getBoundingClientRect();
    return Math.abs(r.left) < 1 && r.right <= 390.5;
  });
  const drawerScroll = await page.evaluate(() => {
    const d = document.querySelector("#ogDrawer");
    const r = d.getBoundingClientRect();
    return { doc: document.documentElement.scrollWidth, drawerOver: d.scrollWidth - d.clientWidth, left: r.left, right: r.right };
  });
  if (drawerScroll.doc > 390 || drawerScroll.drawerOver > 0 || drawerScroll.left < 0 || drawerScroll.right > 390.5) {
    problems.push(`390 px: drawer overflows (${JSON.stringify(drawerScroll)})`);
  }
  await page.click("#ogClose");
  await page.waitForFunction(() => !document.querySelector("#ogDrawer").classList.contains("on") && document.querySelector("#ogDrawer").getBoundingClientRect().left >= 389);
  await page.goto(url + "#/bk/agents/roles/timeline");
  await page.waitForSelector(".og-tl");
  const tlScroll = await page.evaluate(() => document.documentElement.scrollWidth);
  if (tlScroll > 390) problems.push(`390 px: timeline scrolls horizontally (scrollWidth ${tlScroll})`);
  await page.screenshot({ path: path.join(outDir, "org-390.png"), fullPage: false });
  await ctx.close();
}

await browser.close();
cleanup();

if (consoleErrors.length) problems.push("console errors:\n  " + consoleErrors.join("\n  "));
if (problems.length) {
  console.error("PROBLEMS:\n- " + problems.join("\n- "));
  process.exit(1);
}
console.log("Org chart view OK — screenshots: docs/screenshots/org-1440.png docs/screenshots/org-390.png");
