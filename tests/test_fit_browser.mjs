// Playwright browser test for the fit check (Pipeline > Flow, Idea drawer):
// - Never-run state before `factory pm fit` runs (does NOT say "No conflicts found")
// - After `factory pm fit` + `factory build`: rows render with `<A> ✕ <B>`, why line, lede count,
//   last checked UTC, Measured label, and HOW_TO_READ banner
// - Both buttons ("Ask agent to reconcile" and "Not a conflict") work end-to-end against test server
// - Ask files one Inbox Decision and replaces the button with a pill naming the filed inbox id
// - Not a conflict dismisses the pair; empty state shows "No conflicts found. Open features here fit together."
//   plus "Restore dismissed" button; Restore brings the pair back
// - Product scoping (acme vs beta vs all)
// - 390 px no horizontal overflow
// - Escape closes project drawer and hides tooltips unchanged
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_fit_browser.mjs

import { execFileSync, spawn } from "node:child_process";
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

const setupScript = path.join(__dirname, "setup_fit_browser.py");
const serverProc = spawn("python3", [setupScript], {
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

let serverInfo;
try {
  serverInfo = await infoPromise;
} catch (err) {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
}
const url = serverInfo.url;
console.log(`Fit test environment ready at ${url}`);

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (ok, msg) => { checks++; if (!ok) problems.push(msg); };

async function newPage(viewport) {
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("console", m => {
    if (m.type() === "error" && !m.text().includes("violates the following Content Security Policy")
        && !m.text().includes("Failed to load resource")) errors.push(`console error: ${m.text()}`);
  });
  page.on("pageerror", e => errors.push(`page error: ${e.message}`));
  return { page, errors };
}

const waitStable = page => page.waitForTimeout(250);

// ---- 1. Never-run state ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/acme/projects/sprint/fit", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  check((await page.evaluate(() => location.hash)) === "#/acme/pipeline/flow/items/idea", "the old fit check address opens the Idea drawer");
  const neverRun = await page.evaluate(() => ({
    text: document.querySelector("#flowSideBody")?.textContent.replace(/\s+/g, " ").trim() || "",
    hasBanner: Boolean(document.querySelector("#main .how-banner")),
    hasStub: Boolean(document.querySelector("#main .stub-card")),
  }));
  check(neverRun.hasBanner && !neverRun.hasStub, "the page under the drawer keeps its How-to-read banner");
  check(neverRun.text.includes("The weekly fit check has not run yet"), `never-run empty state shown: "${neverRun.text}"`);
  check(!neverRun.text.includes("No conflicts found"), "never-run state must not say No conflicts found");
  check(errors.length === 0, `never-run runtime errors: ${errors.join("; ")}`);
  await page.close();
}

// Run `factory pm fit` and `factory build` against the temp FACTORY_HOME
execFileSync(serverInfo.bin, ["pm", "fit"], { env: serverInfo.env, stdio: "pipe" });
execFileSync(serverInfo.bin, ["build"], { env: serverInfo.env, stdio: "pipe" });

// ---- 2. Populated rows, Ask agent to reconcile, Not a conflict, Empty state, Restore, Product scoping, Escape ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/acme/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const initial = await page.evaluate(() => ({
    lede: document.querySelector("#flowSideBody .sprint-lede")?.textContent.replace(/\s+/g, " ").trim() || "",
    measured: document.querySelector("#flowSideBody .measured-lbl")?.getAttribute("data-tip") || "",
    rows: [...document.querySelectorAll("[data-fit-pair]")].map(r => ({
      id: r.dataset.fitPair,
      text: r.textContent.replace(/\s+/g, " ").trim(),
      hasAsk: Boolean(r.querySelector("[data-fit-ask]")),
      hasDismiss: Boolean(r.querySelector("[data-fit-dismiss]")),
    })),
  }));
  check(initial.lede.includes("1 to look at") && initial.lede.includes("last checked") && initial.lede.includes("UTC"),
    `lede shows count and last checked UTC: "${initial.lede}"`);
  check(initial.measured.includes("Measured from real data:"), `Measured label has source tooltip (${initial.measured})`);
  check(initial.rows.length === 1 && initial.rows[0].id === "acme-checkout:acme-coupons",
    `one acme pair rendered: ${JSON.stringify(initial.rows)}`);
  check(initial.rows[0].text.includes("Checkout flow") && initial.rows[0].text.includes("✕") && initial.rows[0].text.includes("Coupon rules"),
    `row shows A ✕ B: "${initial.rows[0]?.text}"`);
  check(initial.rows[0].text.includes("Both change src/billing.py, src/events.py, src/router.py and 1 more"),
    `row shows why line: "${initial.rows[0]?.text}"`);
  check(initial.rows[0].hasAsk && initial.rows[0].hasDismiss, "row shows both Ask agent to reconcile and Not a conflict buttons");

  // Beta product scope -> empty state with no Restore button (0 dismissed so far)
  await page.goto(url + "#/beta/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const betaEmpty = await page.evaluate(() => ({
    text: document.querySelector("#flowSideBody")?.textContent.replace(/\s+/g, " ").trim() || "",
    hasRestore: Boolean(document.querySelector("[data-fit-restore]")),
  }));
  check(betaEmpty.text.includes("No conflicts found. Open features here fit together."),
    `beta empty state matches copy: "${betaEmpty.text}"`);
  check(!betaEmpty.hasRestore, "Restore dismissed hidden when nothing dismissed");

  // All products scope -> shows Acme badge on pair
  await page.goto(url + "#/all/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const allProdBadge = await page.evaluate(() =>
    [...document.querySelectorAll('[data-fit-pair="acme-checkout:acme-coupons"] .badge')].some(b => b.textContent.trim() === "Acme")
  );
  check(allProdBadge, "all products view shows product badge on pair");

  // Click "Ask agent to reconcile" end-to-end
  await page.goto(url + "#/acme/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const askResp = page.waitForResponse(r => r.url().includes("/api/pm") && r.request().method() === "POST");
  await page.click('[data-fit-ask="acme-checkout:acme-coupons"]');
  await askResp;
  await waitStable(page);

  const afterAsk = await page.evaluate(() => ({
    lede: document.querySelector("#flowSideBody .sprint-lede")?.textContent.replace(/\s+/g, " ").trim() || "",
    pill: document.querySelector("[data-fit-asked]")?.textContent.trim() || "",
    askId: document.querySelector("[data-fit-asked]")?.dataset.fitAsked || "",
    askBtnCount: document.querySelectorAll("[data-fit-ask]").length,
  }));
  check(afterAsk.askId.startsWith("a") && afterAsk.pill.includes(afterAsk.askId) && afterAsk.askBtnCount === 0,
    `Ask filed inbox item and rendered pill: ${JSON.stringify(afterAsk)}`);
  check(afterAsk.lede.includes("0 to look at"), `lede count drops to 0 after asking: "${afterAsk.lede}"`);

  // Verify Inbox item actually exists in Inbox
  await page.click("[data-fit-asked]");
  await page.waitForFunction(() => location.hash === "#/acme/today/waiting", null, { timeout: 5000 });
  await waitStable(page);
  const inboxText = await page.locator("#main").textContent();
  check(inboxText.includes("Reconcile Checkout flow and Coupon rules: both change src/billing.py"),
    `Inbox contains filed reconciliation decision: "${inboxText.slice(0, 200)}"`);

  // Go back and click "Not a conflict" -> empty state + Restore dismissed
  await page.goto(url + "#/acme/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const dismissResp = page.waitForResponse(r => r.url().includes("/api/pm") && r.request().method() === "POST");
  await page.click('[data-fit-dismiss="acme-checkout:acme-coupons"]');
  await dismissResp;
  await waitStable(page);

  const afterDismiss = await page.evaluate(() => ({
    text: document.querySelector("#flowSideBody")?.textContent.replace(/\s+/g, " ").trim() || "",
    pairCount: document.querySelectorAll("[data-fit-pair]").length,
    hasRestore: Boolean(document.querySelector("[data-fit-restore]")),
  }));
  check(afterDismiss.pairCount === 0 && afterDismiss.text.includes("No conflicts found. Open features here fit together.") && afterDismiss.hasRestore,
    `dismiss shows empty state with Restore dismissed button: ${JSON.stringify(afterDismiss)}`);

  // Click "Restore dismissed" -> pair comes back with its asked pill preserved
  const restoreResp = page.waitForResponse(r => r.url().includes("/api/pm") && r.request().method() === "POST");
  await page.click("[data-fit-restore]");
  await restoreResp;
  await waitStable(page);

  const afterRestore = await page.evaluate(() => ({
    pairCount: document.querySelectorAll("[data-fit-pair]").length,
    asked: document.querySelector("[data-fit-asked]")?.dataset.fitAsked || "",
  }));
  check(afterRestore.pairCount === 1 && afterRestore.asked === afterAsk.askId,
    `restore brings pair back with asked pill (${JSON.stringify(afterRestore)})`);

  // Escape closes project drawer opened from a feature link on Fit check
  await page.click('[data-fit-pair="acme-checkout:acme-coupons"] .t a');
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#drawer").open, null, { timeout: 5000 });
  check(!(await page.evaluate(() => document.querySelector("#drawer").open)), "Escape closes drawer opened from fit check");

  // Gamma product scope -> plan-reading pair preserved across fit run, shows reason and "from plan reading"
  await page.goto(url + "#/gamma/pipeline/flow/items/idea", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const gammaPair = await page.evaluate(() => {
    const r = document.querySelector('[data-fit-pair="gamma-auth:gamma-roles"]');
    return r ? r.textContent.replace(/\s+/g, " ").trim() : "";
  });
  check(gammaPair.includes("Session auth") && gammaPair.includes("Role switcher"),
    `gamma plan pair renders feature names: "${gammaPair}"`);
  check(gammaPair.includes("from plan reading") && gammaPair.includes("Both rewrite session cookies on login"),
    `gamma plan pair renders fog label and reason: "${gammaPair}"`);

  check(errors.length === 0, `fit interactions runtime errors: ${errors.join("; ")}`);
  await page.close();
}

// ---- 3. 390 px mobile: no horizontal overflow ----
{
  const { page, errors } = await newPage({ width: 390, height: 844 });
  for (const h of ["acme", "all", "beta", "gamma"].map(p => `#/${p}/pipeline/flow/items/idea`)) {
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    check(overflow <= 0, `${h} at 390px: page overflow ${overflow}px`);
  }
  check(errors.length === 0, `390px fit: ${errors.join("; ")}`);
  await page.close();
}

await browser.close();
cleanup();
console.log(`fit browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("fit browser test: no problems");
