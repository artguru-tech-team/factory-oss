// Playwright browser test for Today and the composed Pipeline: every action that moved off the lifecycle, sprint
// board and PR views (docs/design/p6-moved-actions.md), clicked at its new place, then every new surface at 320 px.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_pipeline_browser.mjs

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

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "pipeline-shots-"));
if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

const setupScript = path.join(__dirname, "setup_pipeline_browser.py");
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

const shot = (page, name) => page.screenshot({ path: path.join(outDir, name + ".png"), animations: "disabled" });
const open = async (page, hash) => {
  await page.goto(url + hash, { waitUntil: "networkidle" });
  await waitStable(page);
};
const text = (page, sel) => page.evaluate(s => document.querySelector(s)?.textContent.replace(/\s+/g, " ").trim() || "", sel);
const hash = page => page.evaluate(() => location.hash);
// a click that must show something; a missing control is a failed check, not a crashed run
async function act(page, sel, label, then) {
  try {
    await page.locator(sel).first().click({ timeout: 4000 });
    if (then) await page.waitForFunction(then[0], then[1], { timeout: 5000 });
    check(true, label);
  } catch (e) {
    check(false, `${label}: ${sel}: ${e.message.split("\n")[0]}`);
  }
}
// waits are functions with an argument: the page's CSP forbids evaluating a string
const has = sel => [s => !!document.querySelector(s), sel];
const gone = sel => [s => !document.querySelector(s), sel];
const at = part => [p => location.hash.includes(p), part];
const says = (sel, part) => [([s, p]) => !!document.querySelector(s)?.textContent.includes(p), [sel, part]];
const panelOpen = has("body.open");
const closePanel = async page => {
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.body.classList.contains("open"), null, { timeout: 5000 });
};

// ---- Today: broke since yesterday, shipped this week ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await open(page, "#/all/today/waiting");
  const broke = await text(page, ".today-broke");
  check(/Broke since yesterday · 2/.test(broke), `Today counts what broke (${broke.slice(0, 60)})`);
  check(broke.includes("Job nightly-export failed"), "a failed job is listed");
  check(/release rolled back/i.test(broke), `a rollback is listed (${broke})`);
  check(!broke.includes("Disk almost full") && /1 older problem is still open/.test(broke), "an old finding is counted, not listed");
  const shipped = await text(page, ".today-shipped > summary");
  check(shipped === "Shipped this week · 1 release", `shipped count (${shipped})`);
  await act(page, ".today-shipped > summary", "Shipped this week unfolds", has(".today-shipped[open]"));
  check((await text(page, ".today-shipped")).includes("Acme · PR #1490 and 1 more"), "a shipped release names its product and change");
  await shot(page, "today-1280");
  await act(page, ".today-broke .askb", "Ask on a broken thing opens the Ask panel", has("#askPanel[open]"));
  await page.keyboard.press("Escape");
  await act(page, '.today-broke a[href*="/health/jobs"]', "Open on a failed job goes to Jobs", at("/factory/health/jobs"));
  await open(page, "#/acme/today/waiting");
  check(!/rolled back/i.test(await text(page, ".today-broke")), "the product filter leaves out another product's rollback");
  // a finding without a signature is listed, not a crash of the whole page
  await open(page, "#/all/today/waiting");
  await page.evaluate(() => {
    DATA.supervisor.findings.push({ severity: "warn", title: "Unsigned finding", evidence: "x", status: "open", first_seen: new Date().toISOString() });
    render();
  });
  check((await text(page, ".today-broke")).includes("Unsigned finding"), "a finding without a signature is listed");
  // a source that cannot be read is not an all-clear
  await page.evaluate(() => {
    DATA.supervisor = { status: "dead", findings: [], error: "supervisor.json: not JSON" };
    DATA.uptime = { configured: true, error: "timed out", groups: [], alerts: [] };
    clData.releases = [];
    render();
  });
  const blind = await text(page, ".today-broke");
  check(!blind.includes("Nothing new broke") && blind.includes("No current reading from the supervisor and Uptime Kuma"), `unreadable sources are named (${blind})`);
  await shot(page, "today-blind-1280");
  check(errors.length === 0, `today: ${errors.join("; ")}`);
  await page.close();
}

// ---- Projects: the proposed order under the roadmap lanes, parked under the cards ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await open(page, "#/acme/pipeline/projects/roadmap");
  await page.waitForSelector(".pm-prio", { timeout: 8000 }).catch(() => {});
  check((await text(page, "#main")).includes("Proposed Now order"), "the roadmap has the proposed order");
  await shot(page, "roadmap-1280");
  await act(page, '[data-pm-prio="reject"]', "Reject a proposed move", has("[data-pm-unreject]"));
  await act(page, "[data-pm-unreject]", "Undo the reject", gone("[data-pm-unreject]"));
  await act(page, "[data-pm-prioall]", "Approve whole order", has("[data-pm-undo2]"));
  await act(page, "[data-pm-undo2]", "Undo the approved order", gone("[data-pm-undo2]"));
  await act(page, "#main [data-pm-run]", "Run now re-reads the proposal", has(".pm-prio"));
  await open(page, "#/acme/pipeline/projects/cards");
  await act(page, "[data-parked] > summary", "Parked list unfolds", has("[data-parked][open]"));
  await act(page, '[data-parked-row="mobile"] a', "a parked project opens its drawer", has("#drawer[open]"));
  check((await text(page, "#drawer .pp-title")) === "Mobile app", "the drawer is the parked project");
  const banner = await text(page, "#drawer .banner.warn");
  check(banner.includes("Parked") && banner.includes("waits for the design"), `the drawer says it is parked and why: ${banner}`);
  check(errors.length === 0, `projects: ${errors.join("; ")}`);
  await page.close();
}

// ---- Launch & grow: releases and loops; the PR pipeline on the release plans ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await open(page, "#/all/pipeline/launch/day");
  await page.waitForSelector("#main .pm-prio", { timeout: 8000 }).catch(() => {});
  const body = await text(page, "#main");
  check(body.includes("Growth loops and experiments") && body.includes("Signup activation"), "Releases lists the growth loops");
  check(body.includes("27.5% → 40.0%") && body.includes("shorter signup form · running"), "a loop shows now, target and last experiment");
  await shot(page, "releases-1280");
  await open(page, "#/all/pipeline/launch/releases");
  await page.waitForSelector(".dq .pipe", { timeout: 8000 }).catch(() => {});
  await shot(page, "release-plans-1280");
  await act(page, '[data-st="open"][data-pr="acme"]', "the open-PRs stage opens a panel", panelOpen);
  check((await text(page, "#panel")).includes("2 open PRs"), "the panel lists the product's open PRs");
  await act(page, '#panel [data-k="acme/app#1600"]', "a PR in that panel opens the PR", says("#panel", "Open on GitHub"));
  await closePanel(page);
  await act(page, '.dq .chip[data-p="acme"]', "a product chip filters the pipeline", has('.dq .chip[data-p="acme"][aria-pressed="true"]'));
  check(errors.length === 0, `launch: ${errors.join("; ")}`);
  await page.close();
}

// ---- Flow: Other PRs, the row drawer ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector("tr[data-flow-id]", { timeout: 8000 });
  await page.waitForSelector(".flow-tag", { timeout: 8000 }).catch(() => {});
  await shot(page, "flow-1280");
  // #1510 is on the disputes row, but it is a feature PR on a train day that needs the owner's OK, so it stays listed
  check((await text(page, ".flow-prs > summary")) === "Other PRs · 2", `a PR on a row is not "other", unless it waits on you (${await text(page, ".flow-prs > summary")})`);
  await act(page, ".flow-prs > summary", "Other PRs unfolds", has(".flow-prs[open]"));
  await act(page, '.flow-prs .chip[data-p="acme"]', "a chip filters Other PRs and keeps it open", has('.flow-prs[open] .chip[data-p="acme"][aria-pressed="true"]'));
  await page.evaluate(() => document.activeElement.blur());
  await page.keyboard.press("j");
  check(await page.locator(".flow-prs .row.sel").count() === 1, "J selects a PR");
  const selN = ((await page.locator(".flow-prs .row.sel").getAttribute("data-k")) || "").split("#")[1];
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => document.body.classList.contains("open"), null, { timeout: 5000 }).catch(() => {});
  check(!!selN && (await text(page, "#panel")).includes(selN), `Enter opens the selected PR (#${selN})`);
  for (const a of ["Hold", "Send agent", "Close", "Open on GitHub"]) check((await text(page, "#panel")).includes(a), `the PR panel offers ${a}`);
  await shot(page, "flow-pr-panel-1280");
  await closePanel(page);

  await act(page, 'tr[data-flow-id="disputes"] .flow-t', "a row opens its drawer", has("#flowDrawer[open] .dw-title"));
  await page.waitForSelector('#flowDrawer [data-k="acme/app#1510"]', { timeout: 5000 }).catch(() => {});
  await shot(page, "flow-row-1280");
  await act(page, '#flowDrawer [data-k="acme/app#1510"]', "a PR on the row opens the PR panel", panelOpen);
  check(!(await page.evaluate(() => document.querySelector("#flowDrawer").open)), "the row drawer closes so the panel shows");
  await closePanel(page);

  // a PR that waits on the owner stays in the list, though a row carries it: the feature PR as shipped, then one under "Waiting on you"
  const waits = async (how) => {
    check((await text(page, ".flow-prs > summary")) === "Other PRs · 2", `${how}: the waiting PR is counted (${await text(page, ".flow-prs > summary")})`);
    check((await text(page, ".flow-prs .lede")).includes("1 PR wait on you"), `${how}: the lede counts it`);
    check(await page.locator('.flow-prs .row[data-k="acme/app#1510"]').count() === 1, `${how}: it is listed`);
    check(await page.locator('tr[data-flow-id="disputes"] .flow-pr-you').count() === 1, `${how}: its row says so`);
  };
  await waits("a feature PR that needs your OK");
  await act(page, "[data-flow-wait]", "Waiting on me", has("[data-flow-wait][aria-current=\"true\"]"));
  check(await page.locator('tr[data-flow-id="disputes"]').count() === 1, "Waiting on me keeps a row whose PR waits on you");
  await act(page, "[data-flow-wait]", "Waiting on me off", has("[data-flow-wait][aria-current=\"false\"]"));
  await page.evaluate(() => { DATA.queue.products.acme.prs.find(p => p.number === 1510).classification = { group: "you", status: "you", why: "needs your OK", does: "waits for your OK" }; render(); });
  await waits("a PR under Waiting on you");
  await shot(page, "flow-pr-waits-1280");
  await page.evaluate(() => { DATA.queue.products.acme.prs.find(p => p.number === 1510).classification = { group: "ready", status: "hold", why: "held", does: "nothing" }; render(); });
  check(await page.locator('.flow-prs [data-g="held"]').count() === 1, "a held PR on a row is listed under Held or closed by you");
  check(await page.locator('tr[data-flow-id="disputes"] .flow-pr-you').count() === 0, "a held PR does not mark its row");

  await act(page, 'tr[data-flow-id="usdc"] .flow-t', "a stuck row opens", has("#flowDrawer[open] [data-flow-act]"));
  await act(page, "#flowDrawer [data-pm-agent]", "Send agent previews on the row", has("#flowDrawer [data-pm-agent-panel]"));
  await act(page, "#flowDrawer [data-pm-agent-cancel]", "Cancel the preview", gone("#flowDrawer [data-pm-agent-panel]"));
  await act(page, "#flowDrawer [data-flow-act]", "Unstick", has("#flowDrawer [data-flow-undo]"));
  await act(page, "#flowDrawer [data-flow-undo]", "Undo the unstick", gone("#flowDrawer [data-flow-undo]"));
  await page.keyboard.press("Escape");
  check(errors.length === 0, `flow rows: ${errors.join("; ")}`);
  await page.close();
}

// ---- Flow: the Idea drawer (signals, fit check) ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const side = "#flowSide[open]";
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector("tr[data-flow-id]", { timeout: 8000 });
  await act(page, 'th [data-flow-side="idea"]', "the Idea header opens signals and the fit check", has(`${side} .pm-sig`));
  check((await hash(page)) === "#/all/pipeline/flow/items/idea", "the drawer has its own address");
  await shot(page, "flow-idea-1280");
  await act(page, `${side} [data-pm-sig="ok"]`, "OK a signal", has(`${side} [data-pm-undo2]`));
  await act(page, `${side} [data-pm-undo2]`, "Undo the OK", gone("#flowSide [data-pm-undo2]"));
  await act(page, `${side} [data-pm-agent="prototype"]`, "Queue prototype previews", has(`${side} [data-pm-agent-panel]`));
  await act(page, `${side} [data-pm-agent-cancel]`, "Cancel the preview", gone("#flowSide [data-pm-agent-panel]"));
  const queueButtons = () => page.locator(`${side} [data-pm-agent="prototype"]`).count();
  const before = await queueButtons();
  await act(page, `${side} .pm-sig:has([data-pm-agent="prototype"]) [data-pm-sig="ignore"]`, "Ignore a signal", has(`${side} [data-pm-undo2]`));
  await act(page, `${side} [data-pm-run]`, "Run now", has("#flowSide [data-flow-restore]"));
  await act(page, `${side} [data-flow-restore]`, "Restore the ignored signal", gone("#flowSide [data-flow-restore]"));
  await page.waitForFunction(n => document.querySelectorAll('#flowSide [data-pm-agent="prototype"]').length === n, before, { timeout: 5000 }).catch(() => {});
  check(await queueButtons() === before, `Restore brings "Queue prototype" back without a reload (${await queueButtons()} of ${before})`);
  await act(page, `${side} [data-fit-dismiss]`, "Not a conflict", has(`${side} [data-fit-restore]`));
  await act(page, `${side} [data-fit-restore]`, "Restore dismissed", has(`${side} [data-fit-ask]`));
  await act(page, `${side} [data-fit-ask]`, "Ask agent to reconcile", has(`${side} [data-fit-asked]`));
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#flowSide").open, null, { timeout: 5000 });
  check((await hash(page)) === "#/all/pipeline/flow/items", "Escape closes the drawer and its address");
  await act(page, ".flow-fit", "Fit check on an Idea row opens the fit check", has(`${side} [data-fit-pair]`));
  check((await text(page, "#flowSideBody h2")) === "Fit check", "the check is at the top, not under the signals");
  await shot(page, "flow-fit-1280");
  await act(page, `${side} [data-fit-asked]`, "the filed decision opens in Today", at("/today/"));
  check(!(await page.evaluate(() => document.querySelector("#flowSide").open)), "leaving Flow closes the drawer");
  check(errors.length === 0, `idea drawer: ${errors.join("; ")}`);
  await page.close();
}

// ---- Flow: phase PRs, a failed read, no PM run ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector("tr[data-flow-id]", { timeout: 8000 });
  await page.evaluate(() => { proj("usdc").phasePrs = ["acme/app#1600"]; render(); });
  check((await text(page, ".flow-prs > summary")) === "Other PRs · 1", "a PR linked to a phase is on its row, not under Other PRs (the one left waits on you)");

  const flowApi = /\/api\/flow(\?|$)/;
  await page.route(flowApi, r => r.fulfill({ status: 500, json: { error: "boom" } }));
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector("#main .banner.stop", { timeout: 8000 }).catch(() => {});
  check(await page.evaluate(() => {
    const banner = document.querySelector("#main .banner.stop");
    return !!banner && ["[data-flow-side=idea]", "[data-flow-side=protos]", "[data-flow-side=sweep]", ".flow-prs"].every(s => {
      const el = document.querySelector("#main " + s);
      return el && el.compareDocumentPosition(banner) & Node.DOCUMENT_POSITION_FOLLOWING;
    });
  }), "a failed flow read keeps the entry points above the error");
  await shot(page, "flow-error-1280");
  await act(page, '#main [data-flow-side="protos"]', "the registry still opens", has("#flowSide[open] [data-popen]"));
  await act(page, "[data-flow-side-close]", "and closes", gone("#flowSide[open]"));

  await page.unroute(flowApi);
  await page.route(flowApi, async r => {
    const d = await (await r.fetch()).json();
    await r.fulfill({ json: { ...d, rows: [], asOf: { ...d.asOf, pm: null }, warnings: ["No product manager run yet"] } });
  });
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector(".flow-bare", { timeout: 8000 }).catch(() => {});
  const bare = await text(page, ".flow-bare");
  check(bare.includes("Projects with no stage yet") && (await text(page, ".flow-warn")).includes("No product manager run"), `with no PM run the projects are listed (${bare.slice(0, 80)})`);
  await shot(page, "flow-no-run-1280");
  await page.setViewportSize({ width: 320, height: 700 });
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "320: the project list fits");
  await page.locator(".flow-bare").scrollIntoViewIfNeeded();
  await shot(page, "flow-no-run-320");
  await act(page, ".flow-bare a", "a listed project opens its drawer", has("#drawer[open]"));
  check(errors.length === 0, `flow states: ${errors.join("; ")}`);
  await page.close();
}

// ---- Flow: the Prototypes drawer ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const side = "#flowSide[open]";
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector("tr[data-flow-id]", { timeout: 8000 });
  await act(page, 'th [data-flow-side="protos"]', "the Prototype header opens the registry", has(`${side} [data-popen]`));
  await shot(page, "flow-protos-1280");
  await act(page, `${side} [data-pstat="built"]`, "filter by status", has(`${side} #protoClearFilters`));
  await act(page, `${side} #protoClearFilters`, "Clear filters", has(`${side} [data-popen="acme-search"]`));
  await page.fill(`${side} #protoSearch`, "faster");
  check(await page.locator(`${side} [data-popen]`).count() === 1, "search narrows the list");
  await act(page, `${side} [data-vtoggle="acme-search"]`, "older versions unfold", has(`${side} .older-row`));
  await act(page, `${side} [data-popen="acme-search"]`, "a prototype opens its detail", has("#protoDrawer[open] [data-pvalidate]"));
  await act(page, "#protoDrawer [data-psbtoggle]", "Send back opens its note", [s => !!document.querySelector(s)?.offsetParent, "#protoSbReason"]);
  await act(page, "#protoDrawer [data-pvalidate]", "Validate a prototype", gone("#protoDrawer [data-pvalidate]"));
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  const st = await page.evaluate(() => ({ proto: document.querySelector("#protoDrawer").open, side: document.querySelector("#flowSide").open }));
  check(!st.proto && st.side, `Escape closes the detail only (${JSON.stringify(st)})`);
  await act(page, "[data-flow-side-close]", "the close button", gone("#flowSide[open]"));
  check(errors.length === 0, `prototype drawer: ${errors.join("; ")}`);
  await page.close();
}

// ---- Flow: the Slipped drawer (the sweep) ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  const side = "#flowSide[open]";
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector(".flow-tag", { timeout: 8000 });
  await act(page, ".flow-tag", "a row tag opens Slipped", has(`${side} .pm-stat`));
  check((await text(page, "#flowSideTitle")) === "Slipped", "the drawer is Slipped");
  check((await text(page, "#flowSideBody")).includes("Merged, not in prod"), "merged and unreleased PRs are listed");
  await shot(page, "flow-slipped-1280");
  await act(page, `${side} [data-pm-filter="quiet"]`, "a filter tile", has(`${side} [data-pm-filter="quiet"][aria-pressed="true"]`));
  await act(page, `${side} [data-pm-act]:not([disabled])`, "act on a finding", has(`${side} [data-pm-undo]`));
  await act(page, `${side} [data-pm-undo]`, "Undo it", gone("#flowSide [data-pm-undo]"));
  await act(page, `${side} [data-pm-filter="quiet"]`, "clear the filter", has(`${side} [data-pm-filter="quiet"][aria-pressed="false"]`));
  await act(page, `${side} [data-pm-agent]`, "Send agent previews", has(`${side} [data-pm-agent-panel]`));
  await act(page, `${side} [data-pm-agent-cancel]`, "Cancel the preview", gone("#flowSide [data-pm-agent-panel]"));
  await act(page, `${side} [data-pm-proto]`, "Open prototype from a finding", has("#protoDrawer[open]"));
  await page.keyboard.press("Escape");
  await act(page, `${side} [data-pm-run]`, "Run now", has(`${side} .pm-stat`));
  await act(page, `${side} [data-pm-closeall]`, "Close all finished", has(`${side} [data-pm-undo]`));
  await act(page, "[data-flow-side-close]", "the close button", gone("#flowSide[open]"));
  await act(page, '.flow-bar [data-flow-side="sweep"]', "the Slipped button opens it too", has(`${side} .pm-stat`));
  check(errors.length === 0, `slipped drawer: ${errors.join("; ")}`);
  await page.close();
}

// ---- 320 px: every new surface fits and its controls work ----
{
  const { page, errors } = await newPage({ width: 320, height: 700 });
  const fits = async name => {
    const over = await page.evaluate(() => {
      const dlg = [...document.querySelectorAll("dialog[open]")].pop();
      const body = dlg?.querySelector(".dw-body");
      return { page: document.documentElement.scrollWidth - innerWidth, drawer: body ? body.scrollWidth - body.clientWidth : 0 };
    });
    check(over.page <= 0, `320 ${name}: the page scrolls sideways by ${over.page}px`);
    check(over.drawer <= 0, `320 ${name}: the drawer scrolls sideways by ${over.drawer}px`);
    await shot(page, name + "-320");
  };
  await open(page, "#/all/today/waiting");
  await page.locator(".today-shipped > summary").click();
  await page.locator(".today-broke").scrollIntoViewIfNeeded();
  await fits("today");
  await open(page, "#/acme/pipeline/projects/roadmap");
  await page.locator(".pm-prio").first().scrollIntoViewIfNeeded().catch(() => {});
  await fits("roadmap");
  await open(page, "#/all/pipeline/launch/day");
  await page.getByText("Growth loops and experiments").scrollIntoViewIfNeeded().catch(() => {});
  await fits("releases");
  await open(page, "#/all/pipeline/launch/releases");
  await fits("release-plans");
  await open(page, "#/all/pipeline/flow/items");
  await page.waitForSelector("tr[data-flow-id]", { timeout: 8000 });
  await fits("flow");
  await act(page, ".flow-prs > summary", "320: Other PRs unfolds", has(".flow-prs[open]"));
  await page.locator(".flow-prs").scrollIntoViewIfNeeded();
  await fits("flow-other-prs");
  await act(page, 'tr[data-flow-id="disputes"] .flow-t', "320: a row opens", has("#flowDrawer[open] .dw-title"));
  await fits("flow-row");
  await page.keyboard.press("Escape");
  for (const [sel, name] of [['th [data-flow-side="idea"]', "flow-idea"], ['th [data-flow-side="protos"]', "flow-protos"], ['.flow-bar [data-flow-side="sweep"]', "flow-slipped"]]) {
    await act(page, sel, `320: ${name} opens`, has("#flowSide[open]"));
    await page.waitForTimeout(500);
    await fits(name);
    await act(page, "[data-flow-side-close]", `320: ${name} closes`, gone("#flowSide[open]"));
  }
  check(errors.length === 0, `320: ${errors.join("; ")}`);
  await page.close();
}

await browser.close();
cleanup();
console.log(`pipeline browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("pipeline browser test: no problems");
