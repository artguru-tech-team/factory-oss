// Playwright browser test for GTM > Today's batch at 390 px and 1440 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_gtm_batch_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_gtm_batch_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; if (buf.includes("\n")) resolve(JSON.parse(buf.split("\n")[0])); });
  proc.on("exit", code => reject(new Error(`setup exited ${code}`)));
});

const browser = await chromium.launch({ args: ["--no-sandbox"], executablePath: process.env.CHROMIUM || undefined });
const problems = [];
let passed = 0;
const check = (ok, msg) => { if (ok) passed++; else { problems.push(msg); console.error("  FAIL: " + msg); } };

async function openPage(vp) {
  const page = await browser.newPage({ viewport: vp });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("console", m => { if (m.type() === "error" && !/Content Security Policy/.test(m.text())) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  return { page, errors };
}

try {
  // 1. Real loading state while /api/gtm is in flight
  {
    const { page, errors } = await openPage({ width: 1440, height: 900 });
    let release;
    const held = new Promise(r => { release = r; });
    await page.route("**/api/gtm*", async route => {
      if (route.request().method() === "GET") await held;
      await route.continue();
    });
    await page.goto(info.url + "#/acme-tips/gtm/batch", { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#main .gtm-skel");
    check((await page.locator("#main .gtm-skel").count()) === 3, "loading state renders skeleton cards");
    release();
    await page.waitForSelector("#main .gtm-item");
    check(errors.length === 0, `loading state console errors: ${errors.join("; ")}`);
    await page.close();
  }

  // 2. Viewports 1440 px and 390 px: layout, empty, GTM-off, scheduler-down, check chips & Approve gate
  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    const { page, errors } = await openPage(vp);
    await page.goto(info.url + "#/acme-tips/gtm/batch", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-item");
    const text = await page.locator("#main").innerText();
    check(text.includes("Today's batch"), `${vp.width}px: heading renders`);
    check(text.includes("Postiz is unreachable"), `${vp.width}px: scheduler-down banner renders`);
    check(!/Demo state|View as a new user|Mock numbers/.test(text), `${vp.width}px: no demo-only chrome`);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(over <= 0, `${vp.width}px Today's batch: no horizontal scroll (${over}px)`);

    // Unverified pitch stays disabled even after Re-check address
    await page.click('[data-gtm-batch-open="p1"]');
    await page.waitForSelector("#gtm-ap-p1");
    check(await page.locator("#gtm-ap-p1").isDisabled(), `${vp.width}px: unverified pitch Approve is disabled`);
    if (vp.width === 1440) {
      await page.click('[data-gtm-batch-recheck="acme-tips|p1"]');
      await page.waitForFunction(() => document.querySelector('[data-gtm-item="p1"]')?.innerText.includes("Verification asked"));
      check(await page.locator("#gtm-ap-p1").isDisabled(), "1440px: unverified pitch Approve stays disabled after Re-check");

      // Failing post s1: disabled while failing chip shows, enabled after draft is fixed, then approves to manual task
      await page.click('[data-gtm-batch-open="s1"]');
      await page.waitForSelector("#gtm-ap-s1");
      check(await page.locator("#gtm-ap-s1").isDisabled(), "1440px: failing post Approve is disabled");
      check((await page.locator("#gtm-c-s1").innerText()).includes("Nothing invented"), "1440px: failing chip names Nothing invented");
      await page.click('[data-gtm-batch-edit="acme-tips|s1"]');
      await page.fill("#gtm-ta-s1", "Prompts get lost in chat history. Skills stay in a file.");
      await page.waitForFunction(() => !document.querySelector("#gtm-ap-s1")?.disabled);
      passed++;
      await page.click("#gtm-ap-s1");
      await page.waitForFunction(() => document.querySelector('[data-gtm-item="s1"]')?.innerText.includes("Manual task: post at Today 09:30"));
      passed++;

      // Passing reddit r1 (auto-opened after s1) approves with "Added to your list. You send it."
      if ((await page.locator("#gtm-ap-r1").count()) === 0) await page.click('[data-gtm-batch-open="r1"]');
      await page.click("#gtm-ap-r1");
      await page.waitForFunction(() => document.querySelector('[data-gtm-item="r1"]')?.innerText.includes("Added to your list. You send it."));
      passed++;

      // Reload persists approved items and updates sidebar count badge (6 -> 4)
      await page.reload({ waitUntil: "networkidle" });
      await page.waitForSelector("#main .gtm-item");
      check((await page.locator('#side [data-group="gtm"] .cnt').innerText()).trim() === "4", "1440px: sidebar count badge updated to 4");
      check((await page.locator('[data-gtm-item="s1"]').innerText()).includes("Approved"), "1440px: approval persists across reload");
    }

    // Empty batch state (acme-market has GTM on, 0 items)
    await page.goto(info.url + "#/acme-market/gtm/batch", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-empty");
    check((await page.locator("#main").innerText()).includes("No drafts yet"), `${vp.width}px: empty batch state renders`);
    const overEmpty = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overEmpty <= 0, `${vp.width}px empty batch: no horizontal scroll (${overEmpty}px)`);

    // GTM-off state (acme-shop has GTM off)
    await page.goto(info.url + "#/acme-shop/gtm/batch", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-empty");
    check((await page.locator("#main").innerText()).includes("GTM is off for Acme Shop"), `${vp.width}px: GTM-off state renders`);
    check(errors.length === 0, `${vp.width}px console errors: ${errors.join("; ")}`);
    await page.close();
  }
} finally {
  await browser.close();
  cleanup();
}

console.log(`gtm batch browser test: ${passed} passed, ${problems.length} failed`);
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
