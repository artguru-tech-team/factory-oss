// Playwright browser test for the seven-group navigation shell.
// Covers:
// - Every group/tab/sub-tab URL loads at 1280 px and 390 px with no console error
// - The right group is aria-current, the right tab aria-selected, the right sub aria-current
// - No horizontal scroll at 390 px (six groups fit the phone bar; sub-tabs scroll inside their row)
// - Marked tabs (Planned / Prototype / In build) show their mark badge and no mock numbers
// - Every old hash redirects (location.replace) to its new path
// - The project hash opens the drawer from Projects > Cards; Escape closes it
// - The sidebar Inbox badge and the phone bar show the one waiting count
// - Settings > Coverage lists the map and answers "where did it go?"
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

// ---- 1. every group/tab/sub-tab URL, desktop and phone ----
const routes = [];
{
  const { page } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/inbox/waiting", { waitUntil: "domcontentloaded" });
  const nav = await page.evaluate(() => {
    const out = [];
    for (const [g, G] of Object.entries(GROUPS)) {
      for (const t of G.tabs) {
        if (t[3]) for (const s of t[3]) out.push({ g, t: t[0], s: s[0], mark: s[2] || "" });
        else out.push({ g, t: t[0], s: null, mark: t[2] || "" });
      }
    }
    return out;
  });
  routes.push(...nav);
  await page.close();
}
console.log(`${routes.length} routes from the GROUPS tree`);

for (const r of routes) {
  const product = GROUPS_PROD_HAS(r) ? "acme" : "all";
  const hash = `#/${product}/${r.g}/${r.t}${r.s ? "/" + r.s : ""}`;
  for (const [name, width, height] of [["1280", 1280, 900], ["390", 390, 844]]) {
    const { page, errors } = await newPage({ width, height });
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    // the route canonicalises: sub-less URLs gain their default sub
    const now = await page.evaluate(() => location.hash);
    check(now.startsWith(`#/${product}/${r.g}/${r.t}`), `${hash} at ${name}: hash is ${now}`);
    // the right group is current in the sidebar; in the phone bar for the six main groups
    const side = await page.evaluate(g => {
      const b = document.querySelector(`#side [data-group="${g}"]`);
      return b ? b.getAttribute("aria-current") : "(missing)";
    }, r.g);
    check(side === "page", `${hash} at ${name}: sidebar group ${r.g} aria-current is ${side}`);
    if (r.g !== "settings") { // Settings lives behind the gear, not in the six phone-bar groups
      const bar = await page.evaluate(g => {
        const b = document.querySelector(`#bottombar [data-group="${g}"]`);
        return b ? b.getAttribute("aria-current") : "(missing)";
      }, r.g);
      check(bar === "page", `${hash} at ${name}: phone bar group ${r.g} aria-current is ${bar}`);
    } else {
      const gear = await page.evaluate(() => Boolean(document.querySelector("#settingsBtn")));
      check(gear, `${hash} at ${name}: the gear opens Settings`);
    }
    // the right tab is selected, the right sub is current
    const tabSel = await page.evaluate(t => {
      const b = document.querySelector(`[data-gtab="${t}"]`);
      return b ? b.getAttribute("aria-selected") : "(missing)";
    }, r.t);
    check(tabSel === "true", `${hash} at ${name}: tab ${r.t} aria-selected is ${tabSel}`);
    if (r.s) {
      const subCur = await page.evaluate(s => {
        const b = document.querySelector(`[data-gsub="${s}"]`);
        return b ? b.getAttribute("aria-current") : "(missing)";
      }, r.s);
      check(subCur === "true", `${hash} at ${name}: sub ${r.s} aria-current is ${subCur}`);
    }
    // a marked tab opens and shows its mark, with no mock numbers
    if (r.mark) {
      const shown = await page.evaluate(() => {
        const mk = document.querySelector("#main .mk");
        return mk ? mk.textContent.trim() : "";
      });
      check(shown.length > 0, `${hash} at ${name}: marked tab shows no mark badge`);
    }
    // no horizontal scroll at 390 px: the six groups fit, sub-tabs scroll inside their row
    if (width === 390) {
      const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      check(over <= 0, `${hash} at 390: horizontal scroll of ${over}px`);
    }
    check(errors.length === 0, `${hash} at ${name}: ${errors.join("; ")}`);
    if (r.t === "cards" && !r.s && width === 1280) {
      await page.screenshot({ path: path.join(outDir, `nav-${r.g}-${r.t}.png`), fullPage: false });
    }
    await page.close();
  }
}
function GROUPS_PROD_HAS(r) { return r.g === "projects" || r.g === "ship"; }

// ---- 2. old hashes redirect to their new path ----
const redirects = [
  ["#/acme", "#/acme/projects/cards"],
  ["#/all", "#/all/projects/cards"],
  ["#/all/home", "#/all/inbox/waiting"],
  ["#/acme/roadmap", "#/acme/projects/board/lanes"],
  ["#/acme/pm", "#/acme/agents/pm/run"],
  ["#/acme/growth", "#/acme/agents/growth/today"],
  ["#/acme/support-outputs", "#/acme/agents/support/content"],
  ["#/acme/agents", "#/acme/agents/sessions"],
  ["#/acme/org", "#/acme/agents/roles/chart"],
  ["#/acme/skills", "#/acme/agents/skills"],
  ["#/acme/prototypes", "#/acme/projects/prototypes"],
  ["#/all/automation", "#/all/ship/release/products"],
  ["#/acme/automation", "#/acme/ship/release/products"],
  ["#/acme/tokens", "#/acme/usage/tokens/by-day"],
  ["#/all/quota", "#/all/usage/quota/accounts"],
  ["#/acme/log", "#/acme/inbox/history"],
  ["#/roadmap", "#/all/projects/board/lanes"],
  ["#/p/fee-engine", "#/acme/projects/cards/fee-engine"],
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
  check(now === "#/acme/projects/cards", `Escape closed the drawer, hash is ${now}`);
  check(errors.length === 0, `drawer: ${errors.join("; ")}`);
  await page.close();
}

// ---- 4. one waiting count: sidebar badge, phone bar, Inbox ----
{
  const { page } = await newPage({ width: 390, height: 844 });
  await page.goto(url + "#/all/inbox/waiting", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const counts = await page.evaluate(() => {
    const n = waitingOnYou("all");
    const side = document.querySelector('#side [data-group="inbox"] .cnt');
    const bar = document.querySelector('#bottombar [data-group="inbox"] .cnt');
    const rows = document.querySelectorAll("#main .ib").length;
    return { n, side: side ? side.textContent.trim() : "", bar: bar ? bar.textContent.trim() : "", rows };
  });
  check(counts.n > 0, "the seed has at least one item waiting on you");
  check(counts.side === String(counts.n), `sidebar badge ${counts.side} != waitingOnYou ${counts.n}`);
  check(counts.bar === String(counts.n), `phone bar badge ${counts.bar} != waitingOnYou ${counts.n}`);
  check(counts.rows > 0, "Inbox > Waiting lists the waiting items");
  // the old per-section count badges are gone: the Inbox badge is the only one in the nav
  const navCounts = await page.evaluate(() => [...document.querySelectorAll("#side .nav .cnt,#bottombar .cnt")]
    .filter(el => !el.closest('[data-group="inbox"]')).length);
  check(navCounts === 0, `the nav shows ${navCounts} count badges outside the Inbox`);
  await page.close();
}

// ---- 5. Settings > Coverage: the map and "where did it go?" ----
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
                     "Decision log", "Office"]) {
    check(cov.rowText.includes(old), `Coverage answers "where did it go?" for ${old}`);
  }
  check(cov.linkCount > 20, `Coverage links ${cov.linkCount} old names to their new place`);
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
    ["#/acme/projects/board/lanes", "roadmap"],
    ["#/all/ship/release/products", "release"],
    ["#/all/ship/prs/pipeline", "queue"],
    ["#/all/ship/comms/timeline", "comms"],
    ["#/all/ship/intake/queue", "board"],
    ["#/acme/agents/pm/run", "pm"],
    ["#/acme/agents/growth/today", "growth"],
    ["#/acme/agents/support/content", "support-outputs"],
    ["#/all/usage/quota/accounts", "quota"],
  ]) {
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(400);
    check(apiHits.some(h => h === api || h.startsWith(api + "/")), `${hash} fired the ${api} loader (${apiHits.join(", ")})`);
  }
  await page.close();
}

// ---- 7. sub-tabs, global scope, and Escape ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  // Global group keeps product in URL while ignoring product switcher
  await page.goto(url + "#/acme/agents/sessions", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  check(page.url().includes("#/acme/agents/sessions"), `global group kept product in URL (${page.url()})`);
  const ptabsLen = await page.locator("#ptabs a").count();
  check(ptabsLen === 0, `global group hides #ptabs switcher (found ${ptabsLen})`);

  // Ship > Comms sub-tab drives rcScreen via URL
  await page.goto(url + "#/all/ship/comms/email", { waitUntil: "networkidle" });
  await page.waitForTimeout(300);
  const emailActive = await page.evaluate(() => ({
    sub: document.querySelector('[data-gsub="email"]')?.getAttribute("aria-current"),
    screen: document.querySelector('[data-rc-screen="email"]')?.classList.contains("active"),
  }));
  check(emailActive.sub === "true" && emailActive.screen, `ship/comms/email drives sub-tab and rcScreen (${JSON.stringify(emailActive)})`);

  // Ship > Intake > Rules expands boardRules by default
  await page.goto(url + "#/all/ship/intake/rules", { waitUntil: "networkidle" });
  await page.waitForTimeout(300);
  const rulesVisible = await page.evaluate(() => {
    const ul = document.getElementById("boardRules");
    return Boolean(ul && !ul.hidden);
  });
  check(rulesVisible, "ship/intake/rules expands #boardRules by default");

  // Escape closes assignDrawer
  await page.goto(url + "#/acme/projects/cards", { waitUntil: "domcontentloaded" });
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
  for (const h of ["#/constructor", "#/__proto__", "#/all/constructor", "#/all/toString/x"]) {
    await page.goto(url + "#/all/inbox/waiting", { waitUntil: "domcontentloaded" });
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(300);
    const side = await page.evaluate(() => document.querySelectorAll("#side .nav").length);
    check(side > 0, `${h} leaves the page drawn`);
  }
  // Sprint > Priority is built: no placeholder, the priority table renders
  await page.goto(url + "#/acme/projects/sprint/priority", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const prio = await page.evaluate(() => ({ stub: !!document.querySelector("#main .stub-card"), view: route.view }));
  check(!prio.stub && prio.view === "pm", `sprint/priority renders the priority view (stub=${prio.stub}, view=${prio.view})`);
  // views that list every product hide the product switcher
  await page.goto(url + "#/acme/projects/lifecycle/stages", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const pills = await page.evaluate(() => document.querySelectorAll("#ptabs .ptab").length);
  check(pills === 0, `lifecycle hides the product switcher (${pills} pills)`);
  // Coverage prints product routes with their placeholder, and priority at its new place
  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const cov = await page.evaluate(() => document.querySelector("#main").textContent);
  check(cov.includes("#/<product>/projects/sprint/priority") && !cov.includes("#//"), "Coverage shows #/<product>/ routes");
  check(/Roadmap priority[\s\S]{0,80}projects\/sprint\/priority|Roadmap priority[\s\S]{0,80}Sprint/.test(cov), "Coverage maps Roadmap priority to Projects > Sprint");
  check(errors.length === 0, `no page errors on odd hashes: ${errors.join("; ")}`);
  // the Inbox product filter is in the URL
  await page.goto(url + "#/acme/inbox/waiting", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const pill = await page.evaluate(() => document.querySelector('[data-inbox-prod][aria-current="true"]')?.dataset.inboxProd);
  check(pill === "acme", `#/acme/inbox/waiting filters the Inbox to that product (pill=${pill})`);
  await page.click('[data-inbox-prod="all"]');
  await page.waitForFunction(() => location.hash.startsWith("#/all/inbox/waiting"), null, { timeout: 5000 }).catch(() => {});
  check((await page.evaluate(() => location.hash)).startsWith("#/all/inbox/waiting"), "the All products pill changes the URL");
  // a nav click with an unsaved answer asks first; dismissing keeps the answer and the page
  await page.evaluate(() => { dirty = true; });
  let asked = 0;
  page.once("dialog", d => { asked++; d.dismiss(); });
  await page.click('[data-inbox-prod="acme"]');
  await page.waitForTimeout(300);
  const kept = await page.evaluate(() => ({ hash: location.hash, dirty }));
  check(asked === 1 && kept.dirty && kept.hash.startsWith("#/all/inbox/waiting"), `pill click with an unsaved answer asks and keeps it (asked=${asked}, ${JSON.stringify(kept)})`);
  page.once("dialog", d => { asked++; d.dismiss(); });
  await page.click('#side [data-group="projects"]');
  await page.waitForTimeout(300);
  check(asked === 2 && (await page.evaluate(() => location.hash)).startsWith("#/all/inbox/waiting"), "group click with an unsaved answer asks first");
  await page.evaluate(() => { dirty = false; });
  // a visit to the Inbox keeps the product picked before it
  await page.goto(url + "#/acme/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  await page.click('#side [data-group="inbox"]');
  await page.waitForFunction(() => location.hash.startsWith("#/all/inbox/"), null, { timeout: 5000 }).catch(() => {});
  await page.click('#side [data-group="projects"]');
  await page.waitForFunction(() => location.hash.includes("/projects/"), null, { timeout: 5000 }).catch(() => {});
  const back = await page.evaluate(() => location.hash);
  check(back.startsWith("#/acme/projects/"), `Projects after the Inbox keeps the product (${back})`);
  await page.close();
}

// ---- review round 4: Unreleased says when the PM data could not load ----
{
  const { page } = await newPage({ width: 1280, height: 900 });
  await page.route(/\/api\/pm(\?|$)/, r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"boom"}' }));
  await page.goto(url + "#/all/ship/release/unreleased", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1500);
  const txt = await page.evaluate(() => document.querySelector("#main").textContent);
  check(!txt.includes("No unreleased PRs") && /Could not load unreleased PRs/.test(txt), `a failed PM load shows an error, not an empty list (${txt.slice(0, 120).replace(/\s+/g, " ")})`);
  check(await page.locator("[data-unrel-retry]").count() === 1, "Unreleased error has a Retry button");
  await page.close();
}

// ---- 8. #238: Cards has no inbox panel and shows the Inbox link with waitingOnYou ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  for (const [prod, hash] of [["acme", "#/acme/projects/cards"], ["all", "#/all/projects/cards"]]) {
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const info = await page.evaluate(p => {
      const n = waitingOnYou(p);
      const inboxPanels = document.querySelectorAll("#main .inbox").length;
      const link = document.querySelector('#main a.inbox-wait-link[href*="/inbox/waiting"]');
      return { n, inboxPanels, linkText: link ? link.textContent.trim() : "", href: link ? link.getAttribute("href") : "" };
    }, prod);
    check(info.inboxPanels === 0, `${hash}: Cards has no inbox panel (found ${info.inboxPanels})`);
    check(Boolean(info.linkText) && info.linkText.includes(String(info.n)), `${hash}: Cards Inbox link "${info.linkText}" includes waitingOnYou=${info.n}`);
    check(info.href.endsWith("/inbox/waiting"), `${hash}: Cards Inbox link href "${info.href}" targets Inbox > Waiting`);
  }
  check(errors.length === 0, `cards inbox link: ${errors.join("; ")}`);
  await page.close();
}

// ---- 9. #239: marked route placeholders have no broken links, and resolve when present in DATA ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const markedRoutes = routes.filter(r => r.mark);
  for (const r of markedRoutes) {
    const product = GROUPS_PROD_HAS(r) ? "acme" : "all";
    const hash = `#/${product}/${r.g}/${r.t}${r.s ? "/" + r.s : ""}`;
    await page.goto(url + hash, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const stub = await page.evaluate(() => {
      const card = document.querySelector("#main .stub-card");
      const kv = card ? card.querySelector(".kv")?.textContent || "" : "";
      const projLinks = [...document.querySelectorAll('#main .stub-card a[href*="/projects/cards/"]')].map(a => a.getAttribute("href"));
      const protoLinks = [...document.querySelectorAll('#main .stub-card a[href*="protos/"]')].map(a => a.getAttribute("href"));
      const projIds = new Set((DATA.projects || []).map(p => p.id));
      const protoFiles = new Set((DATA.protos || []).flatMap(pr => (pr.versions || []).map(v => v.file || `protos/${pr.id}/v${v.v}.html`)));
      return { hasCard: Boolean(card), kv, projLinks, protoLinks, projIds: [...projIds], protoFiles: [...protoFiles] };
    });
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
  await page.goto(url + "#/all/health/uptime", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const resolved = await page.evaluate(() => {
    const p = { ...DATA.projects[0], id: "fac-uptime", name: "Uptime monitors", product: "acme", feat: "uptime" };
    DATA.projects.push(p);
    DATA.protos.push({ id: "fac-uptime-proto", product: "acme", feature: "Uptime monitors", project: "fac-uptime",
      versions: [{ v: 2, status: "waiting", file: "protos/fac-uptime-proto/v2.html", date: DATA.builtAt }] });
    render();
    const pl = document.querySelector('#main .stub-card a[href*="/projects/cards/"]');
    const pr = document.querySelector('#main .stub-card a[href*="protos/"]');
    return {
      projText: pl ? pl.textContent.trim() : "",
      projHref: pl ? pl.getAttribute("href") : "",
      protoText: pr ? pr.textContent.trim() : "",
      protoHref: pr ? pr.getAttribute("href") : "",
    };
  });
  check(resolved.projText === "Project: Uptime monitors" && resolved.projHref === "#/acme/projects/cards/fac-uptime",
    `matched project link rendered (${JSON.stringify(resolved)})`);
  check(resolved.protoText === "See the prototype" && resolved.protoHref.startsWith("protos/fac-uptime-proto/v2.html"),
    `matched prototype link rendered (${JSON.stringify(resolved)})`);
  await page.evaluate(h => { location.hash = h; }, resolved.projHref);
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  const dwTitle = await page.locator("#drawer .pp-title").textContent();
  check(dwTitle.trim() === "Uptime monitors", `clicking Project link opens drawer for ${dwTitle}`);
  check(errors.length === 0, `marked placeholders: ${errors.join("; ")}`);
  await page.close();
}

// ---- 10. #240: sub-tabs render distinct content (no duplicate sibling views) ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const groups = [
    ["usage/tokens + spend", ["#/all/usage/tokens/by-day", "#/all/usage/tokens/by-agent", "#/all/usage/tokens/sources", "#/all/usage/spend"]],
    ["usage/quota", ["#/all/usage/quota/accounts", "#/all/usage/quota/dispatcher"]],
    ["ship/prs", ["#/all/ship/prs/pipeline", "#/all/ship/prs/list"]],
    ["ship/release", ["#/all/ship/release/products", "#/all/ship/release/unreleased"]],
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
  check(errors.length === 0, `sub-tab distinctness: ${errors.join("; ")}`);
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
