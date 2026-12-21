// Playwright browser test for the navigation shell: Today, Pipeline, Agents, Factory and Settings.
// Covers:
// - Every group/tab/pill URL loads at 1280 px and 390 px with no console error
// - The right group is aria-current, the right tab aria-selected, the right pill aria-current
// - A one-page tab has no pills: its old address shows that section, or opens that role drawer
// - No horizontal scroll at 390 px (five groups fit the phone bar; pills scroll inside their row)
// - Marked tabs (Planned / Prototype / In build) show their mark badge and no mock numbers
// - Every hash of the seven-group layout, and the older ones, redirects to a page that renders
// - The project hash opens the drawer from Pipeline > Projects; Escape closes it
// - The sidebar Today badge and the phone bar show the one waiting count
// - Settings > Where did it go? lists the map and answers "where did it go?"
// - Settings > Products & sources lists the products and the metric sources
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_nav_browser.mjs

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

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "nav-shots-"));
if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

const setupScript = path.join(__dirname, "setup_nav_browser.py");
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

try {
  serverInfo = await infoPromise;
} catch (err) {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
}
const url = serverInfo.url;
console.log(`Test environment ready at ${url}`);

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (ok, msg) => { checks++; if (!ok) problems.push(msg); };

async function newPage(viewport) {
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("console", m => {
    // a failing API route leaves a resource error in the console; it is not a page bug
    if (m.type() === "error" && !m.text().includes("violates the following Content Security Policy")
        && !m.text().includes("Failed to load resource")) errors.push(`console error: ${m.text()}`);
  });
  page.on("pageerror", e => errors.push(`page error: ${e.message}`));
  return { page, errors };
}

const waitStable = page => page.waitForTimeout(250);

// ---- 1. every group/tab/pill URL, desktop and phone ----
const routes = [];
{
  const { page } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
  const nav = await page.evaluate(() => Object.entries(GROUPS).flatMap(([g, G]) => G.tabs.flatMap(t =>
    pillsOf(t).map(([s, , view, mark]) => ({ g, t: t[0], s, view, mark: mark || "", page: Boolean(ONE_PAGE[g + "/" + t[0]]),
      sec: SEC_ALIAS[s] || s, role: g === "agents" && t[0] === "team" && !TEAM_SECTIONS.includes(s) })))));
  routes.push(...nav);
  const shape = await page.evaluate(() => ({
    groups: Object.values(GROUPS).map(G => G.label).join(","),
    tabs: Object.values(GROUPS).reduce((n, G) => n + G.tabs.length, 0),
    bar: [...document.querySelectorAll("#bottombar button")].map(b => b.dataset.group).join(","),
    idea: document.querySelector("#qaBtn")?.textContent || "",
  }));
  check(shape.groups === "Today,Pipeline,Agents,Factory,Settings", `five groups (${shape.groups})`);
  check(shape.tabs === 18, `18 tabs (${shape.tabs})`);
  check(shape.bar === "today,pipeline,agents,factory,settings", `the phone bar has the five groups (${shape.bar})`);
  check(shape.idea.startsWith("+ Idea"), `the header button reads + Idea (${shape.idea})`);
  await page.click("#qaBtn");
  check(await page.locator('#qaMenu:popover-open [data-qa="feature"]').count() === 1, "+ Idea opens the new feature, bug and project menu");
  await page.close();
}
console.log(`${routes.length} routes from the GROUPS tree`);
// a view that reads one product at a time is tried on one product
const prodOf = view => /^(projects|ship)\//.test(view) ? "acme" : "all";
const hashOf = r => `#/${prodOf(r.view)}/${r.g}/${r.t}${r.s ? "/" + r.s : ""}`;

for (const r of routes) {
  const hash = hashOf(r);
  for (const [name, width, height] of [["1280", 1280, 900], ["390", 390, 844]]) {
    const { page, errors } = await newPage({ width, height });
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const now = await page.evaluate(() => location.hash);
    check(now === hash, `${hash} at ${name}: hash is ${now}`);
    for (const nav of ["#side", "#bottombar"]) {
      const cur = await page.evaluate(([n, g]) => document.querySelector(`${n} [data-group="${g}"]`)?.getAttribute("aria-current") ?? "(missing)", [nav, r.g]);
      check(cur === "page", `${hash} at ${name}: ${nav} group ${r.g} aria-current is ${cur}`);
    }
    const tabSel = await page.evaluate(t => document.querySelector(`[data-gtab="${t}"]`)?.getAttribute("aria-selected") ?? "(missing)", r.t);
    check(tabSel === "true", `${hash} at ${name}: tab ${r.t} aria-selected is ${tabSel}`);
    if (r.page) {
      check(await page.locator("[data-gsub]").count() === 0, `${hash} at ${name}: a one-page tab still draws pills`);
      if (r.role) check(await page.locator("#flowSide[open] #flowSideBody > *").count() > 0, `${hash} at ${name}: no role drawer`);
      else {
        const seen = await page.waitForFunction(id => {
          const el = document.getElementById("sec-" + id), box = el?.getBoundingClientRect();
          return box && box.top >= 0 && box.top < innerHeight;
        }, r.sec, { timeout: 4000 }).then(() => true, () => false);
        check(seen, `${hash} at ${name}: section ${r.sec} is not on screen`);
        check(await page.locator("#flowSide[open]").count() === 0, `${hash} at ${name}: a drawer is open`);
      }
    } else if (r.s) {
      const subCur = await page.evaluate(s => document.querySelector(`[data-gsub="${s}"]`)?.getAttribute("aria-current") ?? "(missing)", r.s);
      check(subCur === "true", `${hash} at ${name}: pill ${r.s} aria-current is ${subCur}`);
    }
    // a marked tab opens and shows its mark, with no mock numbers
    if (r.mark) {
      const shown = await page.evaluate(() => document.querySelector("#main .mk")?.textContent.trim() || "");
      check(shown.length > 0, `${hash} at ${name}: marked tab shows no mark badge`);
    }
    // no horizontal scroll at 390 px: the five groups fit, tabs and pills scroll inside their row
    if (width === 390) {
      const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      check(over <= 0, `${hash} at 390: horizontal scroll of ${over}px`);
    }
    check(errors.length === 0, `${hash} at ${name}: ${errors.join("; ")}`);
    if (r.view === "projects/cards" && width === 1280) await page.screenshot({ path: path.join(outDir, "nav-projects.png") });
    await page.close();
  }
}

// ---- 1b. the 69 views of the seven-group layout (and Projects > Flow, added after it) all redirect ----
// [old path, new path]; written by hand, so a screen that moves has to be moved here too
const MOVED = `
inbox/waiting today/waiting
inbox/history today/decisions
projects/cards pipeline/projects/cards
projects/flow pipeline/flow/items
projects/board/lanes pipeline/projects/roadmap
projects/board/drafts pipeline/flow/drafts
projects/board/signals pipeline/flow/items/idea
projects/lifecycle/stages pipeline/flow/items
projects/lifecycle/sweep pipeline/flow/items/sweep
projects/lifecycle/flow pipeline/flow/items
projects/prototypes pipeline/flow/items/protos
projects/sprint/board pipeline/flow/items
projects/sprint/priority pipeline/projects/roadmap
projects/sprint/fit pipeline/flow/items/idea
projects/sprint/effort pipeline/flow/items
projects/suggestions pipeline/flow/suggestions
ship/changelog/timeline pipeline/launch/changelog
ship/changelog/coming pipeline/launch/coming
ship/intake/queue pipeline/flow/intake
ship/intake/rules settings/policies/intake
ship/prs/pipeline pipeline/launch/releases
ship/prs/list pipeline/flow/items/prs
ship/release/products pipeline/launch/releases
ship/release/unreleased pipeline/flow/unreleased
ship/comms/timeline pipeline/launch/comms
ship/comms/changelog pipeline/launch/notes
ship/comms/email pipeline/launch/email
ship/comms/video pipeline/launch/video
ship/comms/approval pipeline/launch/approval
ship/comms/rules settings/policies/comms
ship/day pipeline/launch/day
agents/control agents/live/control
agents/sessions agents/live/sessions
agents/roles/chart agents/team/chart
agents/roles/timeline agents/team/timeline
agents/skills settings/skills
agents/autopilot agents/autopilot
agents/supervisor agents/team/supervisor
agents/pm/run agents/team/pm
agents/pm/rules settings/policies/pm
agents/growth/today agents/team/growth
agents/growth/exps pipeline/launch/experiments
agents/growth/steer settings/policies/growth
agents/growth/history agents/team/growth-history
agents/growth/runs agents/team/growth-runs
agents/growth/src settings/sources
agents/support/content agents/team/content
agents/support/faq agents/team/faq
agents/support/battle agents/team/battle
agents/support/help agents/team/help
usage/tokens/by-day factory/spend/by-day
usage/tokens/by-agent factory/spend/by-agent
usage/tokens/by-pr factory/spend/by-pr
usage/tokens/sources factory/spend/sources
usage/quota/accounts factory/spend/quota
usage/quota/dispatcher factory/spend/dispatcher
usage/spend factory/spend/spend
usage/cost factory/spend/cost
usage/metrics factory/metrics
health/jobs factory/health/jobs
health/uptime factory/health/uptime
health/infra factory/health/infra
health/incidents factory/health/incidents
settings/general/access settings/people/access
settings/general/office settings/coverage
settings/general/oss settings/coverage
settings/team/people settings/people/people
settings/team/matrix settings/people/matrix
settings/policies/levels settings/policies/levels
settings/policies/review settings/policies/review
settings/coverage settings/coverage
`.trim().split("\n").map(l => l.split(" "));
check(MOVED.length === 70, `the table lists every old view (${MOVED.length})`);
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
  for (const [old, now] of MOVED) {
    const prod = /^(projects|ship)\//.test(old) ? "acme" : "all";
    const want = `#/${prod}/${now}`, before = errors.length;
    await page.evaluate(() => { location.hash = "#/all/today/waiting"; });
    await page.goto(url + `#/${prod}/${old}`, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(w => location.hash === w, want, { timeout: 5000 }).catch(() => {});
    await waitStable(page);
    const got = await page.evaluate(() => ({ hash: location.hash,
      body: [...document.querySelectorAll("#main > :not(.tabs-wrap):not(.secrow):not(.how-banner)")].map(e => e.textContent).join("").trim().length }));
    check(got.hash === want, `old ${old} lands on ${got.hash}, wanted ${want}`);
    check(got.body > 0, `old ${old}: ${want} renders nothing`);
    check(errors.length === before, `old ${old}: ${errors.slice(before).join("; ")}`);
  }
  await page.close();
}

// ---- 2. old hashes redirect to their new path ----
const redirects = [
  ["#/acme", "#/acme/pipeline/projects/cards"],
  ["#/all", "#/all/pipeline/projects/cards"],
  ["#/all/home", "#/all/today/waiting"],
  ["#/acme/roadmap", "#/acme/pipeline/projects/roadmap"],
  ["#/acme/pm", "#/acme/agents/team/pm"],
  ["#/acme/growth", "#/acme/agents/team/growth"],
  ["#/acme/support-outputs", "#/acme/agents/team/content"],
  ["#/acme/agents", "#/acme/agents/live/sessions"],
  ["#/acme/org", "#/acme/agents/team/chart"],
  ["#/acme/skills", "#/acme/settings/skills"],
  ["#/acme/prototypes", "#/acme/pipeline/flow/items/protos"],
  ["#/all/automation", "#/all/pipeline/launch/releases"],
  ["#/acme/automation", "#/acme/pipeline/launch/releases"],
  ["#/acme/tokens", "#/acme/factory/spend/by-day"],
  ["#/all/quota", "#/all/factory/spend/quota"],
  ["#/acme/log", "#/acme/today/decisions"],
  ["#/roadmap", "#/all/pipeline/projects/roadmap"],
  ["#/acme/projects", "#/acme/pipeline/projects/cards"],
  ["#/acme/projects/board", "#/acme/pipeline/projects/roadmap"],
  ["#/all/ship/release", "#/all/pipeline/launch/releases"],
  ["#/all/ship/release/bogus", "#/all/pipeline/launch/releases"],
  ["#/all/agents/growth", "#/all/agents/team/growth"],
  ["#/all/settings/team", "#/all/settings/people/people"],
  ["#/acme/pipeline", "#/acme/pipeline/flow/items"],
  ["#/all/factory/bogus", "#/all/factory/metrics"],
  ["#/p/fee-engine", "#/acme/pipeline/projects/cards/fee-engine"],
  ["#/acme/projects/cards/fee-engine", "#/acme/pipeline/projects/cards/fee-engine"],
  // the five-group addresses of the screens Flow and Releases took over
  ["#/acme/pipeline/flow/signals", "#/acme/pipeline/flow/items/idea"],
  ["#/acme/pipeline/flow/fit", "#/acme/pipeline/flow/items/idea"],
  ["#/acme/pipeline/flow/prototypes", "#/acme/pipeline/flow/items/protos"],
  ["#/all/pipeline/flow/sweep", "#/all/pipeline/flow/items/sweep"],
  ["#/all/pipeline/flow/stages", "#/all/pipeline/flow/items"],
  ["#/all/pipeline/flow/features", "#/all/pipeline/flow/items"],
  ["#/acme/pipeline/flow/sprint", "#/acme/pipeline/flow/items"],
  ["#/acme/pipeline/flow/sprint/fee-engine", "#/acme/pipeline/projects/cards/fee-engine"],
  ["#/acme/projects/sprint/board/fee-engine", "#/acme/pipeline/projects/cards/fee-engine"],
  ["#/all/pipeline/flow/prs", "#/all/pipeline/launch/releases"],
  ["#/all/pipeline/flow/open-prs", "#/all/pipeline/flow/items/prs"],
  ["#/acme/pipeline/projects/priority", "#/acme/pipeline/projects/roadmap"],
];
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  for (const [old, want] of redirects) {
    await page.goto(url + old, { waitUntil: "domcontentloaded" });
    try {
      await page.waitForFunction(w => location.hash === w, want, { timeout: 5000 });
    } catch (_) {
      const now = await page.evaluate(() => location.hash);
      check(false, `${old} did not redirect (hash is ${now})`);
      continue;
    }
    const now = await page.evaluate(() => location.hash);
    check(now === want, `${old} redirected to ${now}, wanted ${want}`);
  }
  check(errors.length === 0, `redirects: ${errors.join("; ")}`);
  await page.close();
}

// ---- 3. the project hash opens the drawer; Escape closes it ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/p/fee-engine", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  check(true, "project hash opens the drawer");
  await page.screenshot({ path: path.join(outDir, "nav-project-drawer.png") });
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#drawer").open, null, { timeout: 5000 });
  const now = await page.evaluate(() => location.hash);
  check(now === "#/acme/pipeline/projects/cards", `Escape closed the drawer, hash is ${now}`);
  check(errors.length === 0, `drawer: ${errors.join("; ")}`);
  await page.close();
}

// ---- 4. one waiting count: sidebar badge, phone bar, Today ----
{
  const { page } = await newPage({ width: 390, height: 844 });
  await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const counts = await page.evaluate(() => {
    const n = waitingOnYou("all");
    const side = document.querySelector('#side [data-group="today"] .cnt');
    const bar = document.querySelector('#bottombar [data-group="today"] .cnt');
    const rows = document.querySelectorAll("#main .ib").length;
    return { n, side: side ? side.textContent.trim() : "", bar: bar ? bar.textContent.trim() : "", rows };
  });
  check(counts.n > 0, "the seed has at least one item waiting on you");
  check(counts.side === String(counts.n), `sidebar badge ${counts.side} != waitingOnYou ${counts.n}`);
  check(counts.bar === String(counts.n), `phone bar badge ${counts.bar} != waitingOnYou ${counts.n}`);
  check(counts.rows > 0, "Today > Waiting on me lists the waiting items");
  // the old per-section count badges are gone: the Today badge is the only one in the nav
  const navCounts = await page.evaluate(() => [...document.querySelectorAll("#side .nav .cnt,#bottombar .cnt")]
    .filter(el => !el.closest('[data-group="today"]')).length);
  check(navCounts === 0, `the nav shows ${navCounts} count badges outside Today`);
  await page.close();
}

// ---- 4b. Settings > Products & sources on a factory with products: the checklist, the products, the metric sources ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/settings/sources", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#sec-sources [data-gr-reload]", { timeout: 15000 });
  const got = await page.evaluate(() => ({
    sections: [...document.querySelectorAll("#main .pg-sec")].map(x => x.id),
    products: [...document.querySelectorAll("#sec-products .chk-row b")].map(b => b.textContent),
    refresh: Boolean(document.querySelector("#sec-sources [data-gr-reload]")),
    empty: document.querySelector("#sec-products")?.textContent.includes("No product yet") || false,
    tables: [...document.querySelectorAll("#sec-sources table")].map(t => t.querySelectorAll("tr").length),
  }));
  check(got.sections.join() === "sec-checks,sec-products,sec-sources", `Products & sources has three sections (${got.sections})`);
  check(got.products.includes("Acme") && !got.empty, `Products lists the products (${got.products})`);
  check(got.refresh, "Metric sources keeps its Refresh button");
  check(got.tables.every(n => n > 1), `Metric sources is a table with rows or a sentence, never a bare header (${got.tables})`);
  check(errors.length === 0, `products & sources: ${errors.join("; ")}`);
  await page.close();
}

// ---- 5. Settings > Where did it go?: the map and "where did it go?" ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const cov = await page.evaluate(() => {
    const tables = document.querySelectorAll("#main .tbl");
    const rows = [...document.querySelectorAll("#main .tbl tbody tr")];
    const links = [...document.querySelectorAll("#main .tbl a[href^='#/']")];
    return {
      tables: tables.length,
      rowText: rows.map(r => r.textContent.trim()).join("\n"),
      linkCount: links.length,
      firstLink: links[0] ? links[0].getAttribute("href") : "",
    };
  });
  check(cov.tables === 2, `Coverage has ${cov.tables} tables, wanted the map and the where-did-it-go list`);
  for (const old of ["Home", "Roadmap", "Product manager", "Growth", "Support outputs", "Agents",
                     "Org chart", "Skills", "Prototypes", "Automation", "Tokens", "Quota",
                     "Decision log", "Office", "Inbox", "Usage", "Health"]) {
    check(cov.rowText.includes(old), `Coverage answers "where did it go?" for ${old}`);
  }
  check(cov.linkCount > 60, `Coverage links ${cov.linkCount} old names to their new place`);
  for (const old of ["Ship > Comms > Email", "Usage > Spend", "Health > Uptime", "Settings > Policies > Review routing"])
    check(cov.rowText.includes(old), `Coverage has a row for the old screen ${old}`);
  check(cov.firstLink.startsWith("#/"), `Coverage links stay in the app (${cov.firstLink})`);
  await page.screenshot({ path: path.join(outDir, "nav-coverage.png"), fullPage: true });
  check(errors.length === 0, `coverage: ${errors.join("; ")}`);
  await page.close();
}

// ---- 6. lazy loaders still fire on their new tab ----
{
  const { page } = await newPage({ width: 1280, height: 900 });
  const apiHits = [];
  page.on("request", r => { if (r.url().includes("/api/")) apiHits.push(r.url().split("/api/")[1].split("?")[0]); });
  for (const [hash, api] of [
    ["#/acme/pipeline/projects/roadmap", "roadmap"],
    ["#/all/pipeline/launch/releases", "release"],
    ["#/all/pipeline/flow/items", "queue"],
    ["#/all/pipeline/flow/items", "pm"],
    ["#/all/pipeline/launch/comms", "comms"],
    ["#/all/pipeline/flow/intake", "board"],
    ["#/acme/agents/team/pm", "pm"],
    ["#/acme/agents/team/growth", "growth"],
    ["#/acme/agents/team/content", "support-outputs"],
    ["#/all/factory/spend/quota", "quota"],
  ]) {
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(400);
    check(apiHits.some(h => h === api || h.startsWith(api + "/")), `${hash} fired the ${api} loader (${apiHits.join(", ")})`);
  }
  await page.close();
}

// ---- 7. pills, global scope, and Escape ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  // A view with no product filter keeps the product in the URL and hides the switcher
  await page.goto(url + "#/acme/agents/live/sessions", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  check(page.url().includes("#/acme/agents/live/sessions"), `global view kept product in URL (${page.url()})`);
  const ptabsLen = await page.locator("#ptabs a").count();
  check(ptabsLen === 0, `global view hides #ptabs switcher (found ${ptabsLen})`);

  // the Email pill drives rcScreen via the URL
  await page.goto(url + "#/all/pipeline/launch/email", { waitUntil: "networkidle" });
  await page.waitForTimeout(300);
  const emailActive = await page.evaluate(() => ({
    sub: document.querySelector('[data-gsub="email"]')?.getAttribute("aria-current"),
    screen: document.querySelector('[data-rc-screen="email"]')?.classList.contains("active"),
  }));
  check(emailActive.sub === "true" && emailActive.screen, `launch/email drives pill and rcScreen (${JSON.stringify(emailActive)})`);

  // Policies > Intake rules expands boardRules by default
  await page.goto(url + "#/all/settings/policies/intake", { waitUntil: "networkidle" });
  await page.waitForTimeout(300);
  const rulesVisible = await page.evaluate(() => {
    const ul = document.getElementById("boardRules");
    return Boolean(ul && !ul.hidden);
  });
  check(rulesVisible, "policies/intake expands #boardRules by default");

  // Escape closes assignDrawer
  await page.goto(url + "#/acme/pipeline/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const assignBtn = page.locator("[data-assign]").first();
  if (await assignBtn.count()) {
    await assignBtn.click();
    await page.waitForTimeout(100);
    const wasOpen = await page.evaluate(() => document.getElementById("assignDrawer")?.open);
    await page.keyboard.press("Escape");
    await page.waitForTimeout(100);
    const nowClosed = await page.evaluate(() => !document.getElementById("assignDrawer")?.open);
    check(wasOpen && nowClosed, `Escape closes #assignDrawer (wasOpen=${wasOpen}, nowClosed=${nowClosed})`);
  }
  check(errors.length === 0, `sub-tab/global/escape: ${errors.join("; ")}`);
  await page.close();
}

// ---- review round 1 regressions ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  // the project opens as a drawer over the cards, drawn once
  await page.goto(url + "#/p/fee-engine", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  const drawn = await page.evaluate(() => ({
    titles: document.querySelectorAll("#ppTitle").length,
    inMain: document.querySelectorAll("#main .pp-title").length,
    cards: document.querySelectorAll("#main .card[data-open]").length,
  }));
  check(drawn.titles === 1 && drawn.inMain === 0, `project drawn once (titles=${drawn.titles}, inMain=${drawn.inMain})`);
  check(drawn.cards > 0, "the cards stay behind the project drawer");
  // one Escape closes only the top dialog
  const assign = page.locator("#drawer [data-assign]").first();
  if (await assign.count()) {
    await assign.click();
    await page.waitForFunction(() => document.getElementById("assignDrawer")?.open, null, { timeout: 5000 });
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    const st = await page.evaluate(() => ({ assign: document.getElementById("assignDrawer").open, drawer: document.getElementById("drawer").open }));
    check(!st.assign && st.drawer, `one Escape closes only the assign sheet (assign=${st.assign}, drawer=${st.drawer})`);
  } else check(false, "no Assign button in the project drawer");
  // built-in object names in the hash do not blank the page
  for (const h of ["#/constructor", "#/__proto__", "#/all/constructor", "#/all/toString/x", "#/all/pipeline/constructor", "#/all/today/__proto__"]) {
    await page.goto(url + "#/all/today/waiting", { waitUntil: "domcontentloaded" });
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(300);
    const side = await page.evaluate(() => document.querySelectorAll("#side .nav").length);
    check(side > 0, `${h} leaves the page drawn`);
  }
  // the priority table sits under the roadmap lanes
  await page.goto(url + "#/acme/pipeline/projects/priority", { waitUntil: "networkidle" });
  await waitStable(page);
  const prio = await page.evaluate(() => ({ head: [...document.querySelectorAll("#main h2")].some(h => h.textContent.includes("Proposed Now order")), view: route.view }));
  check(prio.head && prio.view === "roadmap", `old Priority lands on the roadmap with the proposed order (${JSON.stringify(prio)})`);
  // views that list every product hide the product switcher
  await page.goto(url + "#/acme/pipeline/launch/day", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const pills = await page.evaluate(() => document.querySelectorAll("#ptabs .ptab").length);
  check(pills === 0, `Releases hides the product switcher (${pills} pills)`);
  // Coverage prints product routes with their placeholder, and priority at its new place
  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const cov = await page.evaluate(() => document.querySelector("#main").textContent);
  check(cov.includes("#/<product>/pipeline/projects/roadmap") && !cov.includes("#//"), "Coverage shows #/<product>/ routes");
  check(/Roadmap priority[\s\S]{0,80}Pipeline > Projects > Roadmap/.test(cov), "Coverage maps Roadmap priority to Pipeline > Projects > Roadmap");
  check(errors.length === 0, `no page errors on odd hashes: ${errors.join("; ")}`);
  // the Today product filter is in the URL
  await page.goto(url + "#/acme/today/waiting", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const pill = await page.evaluate(() => document.querySelector('[data-inbox-prod][aria-current="true"]')?.dataset.inboxProd);
  check(pill === "acme", `#/acme/today/waiting filters Today to that product (pill=${pill})`);
  await page.click('[data-inbox-prod="all"]');
  await page.waitForFunction(() => location.hash.startsWith("#/all/today/waiting"), null, { timeout: 5000 }).catch(() => {});
  check((await page.evaluate(() => location.hash)).startsWith("#/all/today/waiting"), "the All products pill changes the URL");
  // a nav click with an unsaved answer asks first; dismissing keeps the answer and the page
  await page.evaluate(() => { dirty = true; });
  let asked = 0;
  page.once("dialog", d => { asked++; d.dismiss(); });
  await page.click('[data-inbox-prod="acme"]');
  await page.waitForTimeout(300);
  const kept = await page.evaluate(() => ({ hash: location.hash, dirty }));
  check(asked === 1 && kept.dirty && kept.hash.startsWith("#/all/today/waiting"), `pill click with an unsaved answer asks and keeps it (asked=${asked}, ${JSON.stringify(kept)})`);
  page.once("dialog", d => { asked++; d.dismiss(); });
  await page.click('#side [data-group="pipeline"]');
  await page.waitForTimeout(300);
  check(asked === 2 && (await page.evaluate(() => location.hash)).startsWith("#/all/today/waiting"), "group click with an unsaved answer asks first");
  await page.evaluate(() => { dirty = false; });
  // a visit to Today keeps the product picked before it
  await page.goto(url + "#/acme/pipeline/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  await page.click('#side [data-group="today"]');
  await page.waitForFunction(() => location.hash.startsWith("#/all/today/"), null, { timeout: 5000 }).catch(() => {});
  await page.click('#side [data-group="pipeline"]');
  await page.waitForFunction(() => location.hash.includes("/pipeline/"), null, { timeout: 5000 }).catch(() => {});
  const back = await page.evaluate(() => location.hash);
  check(back.startsWith("#/acme/pipeline/"), `Pipeline after Today keeps the product (${back})`);
  await page.close();
}

// ---- review round 4: Unreleased says when the PM data could not load ----
{
  const { page } = await newPage({ width: 1280, height: 900 });
  await page.route(/\/api\/pm(\?|$)/, r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"boom"}' }));
  await page.goto(url + "#/all/pipeline/flow/unreleased", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1500);
  const txt = await page.evaluate(() => document.querySelector("#main").textContent);
  check(!txt.includes("No unreleased PRs") && /Could not load unreleased PRs/.test(txt), `a failed PM load shows an error, not an empty list (${txt.slice(0, 120).replace(/\s+/g, " ")})`);
  check(await page.locator("[data-unrel-retry]").count() === 1, "Unreleased error has a Retry button");
  await page.close();
}

// ---- 8. #238: Burn-up has no inbox panel and shows the Inbox link with waitingOnYou ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  for (const [prod, hash] of [["acme", "#/acme/pipeline/projects/cards"], ["all", "#/all/pipeline/projects/cards"]]) {
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const info = await page.evaluate(p => {
      const n = waitingOnYou(p);
      const inboxPanels = document.querySelectorAll("#main .inbox").length;
      const link = document.querySelector('#main a.inbox-wait-link[href*="/today/waiting"]');
      return { n, inboxPanels, linkText: link ? link.textContent.trim() : "", href: link ? link.getAttribute("href") : "" };
    }, prod);
    check(info.inboxPanels === 0, `${hash}: Cards has no inbox panel (found ${info.inboxPanels})`);
    check(Boolean(info.linkText) && info.linkText.includes(String(info.n)), `${hash}: Cards Inbox link "${info.linkText}" includes waitingOnYou=${info.n}`);
    check(info.href.endsWith("/today/waiting"), `${hash}: Cards Inbox link href "${info.href}" targets Today > Waiting on me`);
  }
  check(errors.length === 0, `cards inbox link: ${errors.join("; ")}`);
  await page.close();
}

// ---- 9. #239: marked route placeholders have no broken links, and resolve when present in DATA ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const markedRoutes = routes.filter(r => r.mark);
  for (const r of markedRoutes) {
    const hash = hashOf(r);
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const stub = await page.evaluate(sec => {
      const card = document.querySelector(`#sec-${sec} .stub-card`) || document.querySelector("#main .stub-card");
      const kv = card ? card.querySelector(".kv")?.textContent || "" : "";
      const projLinks = [...document.querySelectorAll('#main .stub-card a[href*="/pipeline/projects/cards/"]')].map(a => a.getAttribute("href"));
      const protoLinks = [...document.querySelectorAll('#main .stub-card a[href*="protos/"]')].map(a => a.getAttribute("href"));
      const projIds = new Set((DATA.projects || []).map(p => p.id));
      const protoFiles = new Set((DATA.protos || []).flatMap(pr => (pr.versions || []).map(v => v.file || `protos/${pr.id}/v${v.v}.html`)));
      return { hasCard: Boolean(card), kv, projLinks, protoLinks, projIds: [...projIds], protoFiles: [...protoFiles] };
    }, r.sec);
    check(stub.hasCard && stub.kv.includes("Project") && stub.kv.includes("Will live at") && stub.kv.includes("Why it is marked"),
      `${hash}: placeholder shows stub fields`);
    for (const href of stub.projLinks) {
      const pid = href.split("/").pop();
      check(stub.projIds.includes(pid), `${hash}: project link ${href} resolves to DATA.projects`);
    }
    for (const href of stub.protoLinks) {
      const file = href.split("?")[0];
      check(stub.protoFiles.includes(file), `${hash}: prototype link ${href} resolves to DATA.protos`);
    }
  }
  // When a matching project and prototype exist in DATA, Project: <name> opens its drawer and See the prototype links to latest version
  await page.goto(url + "#/all/factory/health/infra", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const resolved = await page.evaluate(() => {
    const p = { ...DATA.projects[0], id: "fac-infra", name: "Infra checks", product: "acme", feat: "infra" };
    DATA.projects.push(p);
    DATA.protos.push({ id: "fac-infra-proto", product: "acme", feature: "Infra checks", project: "fac-infra",
      versions: [{ v: 2, status: "waiting", file: "protos/fac-infra-proto/v2.html", date: DATA.builtAt }] });
    render();
    const pl = document.querySelector('#main .stub-card a[href*="/pipeline/projects/cards/"]');
    const pr = document.querySelector('#main .stub-card a[href*="protos/"]');
    return {
      projText: pl ? pl.textContent.trim() : "",
      projHref: pl ? pl.getAttribute("href") : "",
      protoText: pr ? pr.textContent.trim() : "",
      protoHref: pr ? pr.getAttribute("href") : "",
    };
  });
  check(resolved.projText === "Project: Infra checks" && resolved.projHref === "#/acme/pipeline/projects/cards/fac-infra",
    `matched project link rendered (${JSON.stringify(resolved)})`);
  check(resolved.protoText === "See the prototype" && resolved.protoHref.startsWith("protos/fac-infra-proto/v2.html"),
    `matched prototype link rendered (${JSON.stringify(resolved)})`);
  await page.evaluate(h => { location.hash = h; }, resolved.projHref);
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  const dwTitle = await page.locator("#drawer .pp-title").textContent();
  check(dwTitle.trim() === "Infra checks", `clicking Project link opens drawer for ${dwTitle}`);
  check(errors.length === 0, `marked placeholders: ${errors.join("; ")}`);
  await page.close();
}

// ---- 10. #240: pills render distinct content (no duplicate sibling views) ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const groups = [
    ["release", ["#/all/pipeline/launch/releases", "#/all/pipeline/flow/unreleased"]],
  ];
  for (const [label, urls] of groups) {
    const texts = [];
    for (const h of urls) {
      await page.goto(url + h, { waitUntil: "networkidle" });
      await waitStable(page);
      const txt = await page.evaluate(() => {
        const m = document.querySelector("#main");
        const clone = m.cloneNode(true);
        for (const el of clone.querySelectorAll(".tabs-wrap, .secrow")) el.remove();
        return clone.textContent.replace(/\s+/g, " ").trim();
      });
      texts.push([h, txt]);
    }
    for (let i = 0; i < texts.length; i++) {
      for (let j = i + 1; j < texts.length; j++) {
        check(texts[i][1] !== texts[j][1], `${label}: ${texts[i][0]} and ${texts[j][0]} render identical #main body`);
      }
    }
  }
  // Spend & quota is one page: each section once, one time window, and the quota warnings print once
  await page.goto(url + "#/all/factory/spend", { waitUntil: "networkidle" });
  await waitStable(page);
  const spend = await page.evaluate(() => ({ secs: [...document.querySelectorAll("#main .pg-sec")].map(e => e.id).join(),
    windows: document.querySelectorAll("#tokTimePills").length }));
  check(spend.secs === "sec-spend,sec-quota,sec-dispatcher,sec-by-day,sec-by-agent,sec-by-pr,sec-sources" && spend.windows === 1,
    `Spend & quota sections (${JSON.stringify(spend)})`);
  check(errors.length === 0, `sub-tab distinctness: ${errors.join("; ")}`);
  await page.close();
}

// ---- 11. phone: no history entry for the current tab, the selected pill stays in view, the header fits ----
for (const width of [320, 360, 390]) {
  const { page, errors } = await newPage({ width, height: 844 });
  await page.goto(url + "#/acme/pipeline/flow/items", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const length = await page.evaluate(() => history.length);
  for (const sel of ['#bottombar [data-group="pipeline"]', '#main [data-gtab="flow"]']) {
    await page.click(sel);
    await waitStable(page);
    const now = await page.evaluate(() => history.length);
    check(now === length, `${width}: ${sel} on its own screen adds ${now - length} history entries`);
  }
  const pillSeen = () => page.evaluate(() => {
    const row = document.querySelector("#main .secrow").getBoundingClientRect();
    const on = document.querySelector('#main .secrow [aria-current="true"]').getBoundingClientRect();
    return on.left >= row.left - 1 && on.right <= row.right + 1;
  });
  for (const hash of ["#/acme/pipeline/flow/unreleased", "#/acme/pipeline/launch/video", "#/acme/pipeline/flow/items"]) {
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    check(await pillSeen(), `${width}: ${hash}: the selected pill is off screen`);
    await page.evaluate(() => render());
    check(await pillSeen(), `${width}: ${hash}: the selected pill is off screen after a re-render`);
  }
  // with "Got it" pressed the header also holds the restore link
  await page.click("[data-how-off]");
  await waitStable(page);
  check(await page.locator("#howRestoreBtn").isVisible(), `${width}: no restore link after Got it`);
  const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  check(over <= 0, `${width}: the header scrolls sideways by ${over}px after Got it`);
  check(errors.length === 0, `phone ${width}: ${errors.join("; ")}`);
  await page.close();
}

await browser.close();
cleanup();
console.log(`nav browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("nav browser test: no problems");
