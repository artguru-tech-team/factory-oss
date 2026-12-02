#!/usr/bin/env node
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const pwPath = process.env.PLAYWRIGHT || "playwright";
const { chromium } = await import(pwPath);

function startSetup(args = []) {
  return new Promise((resolve, reject) => {
    const proc = spawn("python3", [path.join(here, "setup_changelog_browser.py"), ...args], {
      cwd: root,
      stdio: ["ignore", "pipe", "inherit"],
    });
    const rl = createInterface({ input: proc.stdout });
    rl.once("line", (line) => resolve({ proc, info: JSON.parse(line) }));
    proc.once("exit", (code) => reject(new Error(`setup exited early (${code})`)));
  });
}

function stopSetup(s) {
  if (!s) return;
  try { s.proc.kill("SIGTERM"); } catch {}
  try { fs.rmSync(s.info.factoryHome, { recursive: true, force: true }); } catch {}
}

let checks = 0;
function ok(cond, msg) {
  assert.ok(cond, msg);
  checks++;
}

async function runMain() {
  const srv = await startSetup();
  const emptySrv = await startSetup(["empty"]);
  const browser = await chromium.launch({ headless: true });

  try {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await ctx.newPage();
    const errs = [];
    page.on("pageerror", (e) => errs.push(e.message));
    page.on("console", (m) => { if (m.type() === "error" && !m.text().includes("500")) errs.push(m.text()); });

    // 1. First visit on Home strip ("What's new"): nothing is new on first visit
    await page.goto(srv.info.url, { waitUntil: "networkidle" });
    await page.waitForSelector(".wn-strip .wn-pick", { timeout: 10000 });
    const homeText = await page.locator(".wn-strip").innerText();
    ok(homeText.includes("What's new"), "Home strip title visible");
    ok(homeText.includes("All caught up"), "First visit shows All caught up (0 unread)");
    ok(homeText.includes("LIVE & ROLLING OUT") || homeText.includes("Live & rolling out"), "Home strip two-column live header");
    ok(homeText.includes("LATEST SHIPPED CHANGES") || homeText.includes("Latest shipped changes"), "Home strip two-column latest header");
    ok(homeText.includes("Rolling out"), "Home strip shows rolling out status");
    ok(homeText.includes("Rolled back") && homeText.includes("back in the next release"), "Home strip shows rolled back + back in next release");
    ok(homeText.includes("2 wait"), "Home strip shows coming-next wait count");
    ok(homeText.includes("Added instant CSV export."), "Home strip shows reviewed copy");
    ok((await page.locator("#sideUnreadCnt").count()) === 0, "Side Ship unread badge hidden when 0 unread");

    // Drawer from Home pick + keyboard navigation
    await page.locator(".wn-pick").first().click();
    await page.waitForSelector("#costDrawer[open]");
    const dw1 = await page.locator("#costDrawer").innerText();
    ok(dw1.includes("1 /"), "Drawer opened with counter");
    await page.keyboard.press("ArrowRight");
    const dw2 = await page.locator("#costDrawer").innerText();
    ok(dw2.includes("2 /"), "ArrowRight advances drawer");
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("Escape");
    await page.waitForSelector("#costDrawer:not([open])");
    ok(true, "Drawer Escape closes");

    // 2. Simulate returning visit (older last_seen) -> unread badge on Home & Side Ship menu, then Mark seen
    await page.evaluate(() => localStorage.setItem("fac_changelog_last_seen_v1", "2020-01-01T00:00:00Z"));
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(".wn-strip [data-cl-seen]", { timeout: 10000 });
    ok((await page.locator("#sideUnreadCnt").innerText()).trim() !== "0", "Side Ship menu shows unread count");
    ok((await page.locator(".wn-strip").innerText()).includes("new since last visit"), "Home strip shows N new since last visit");
    await page.locator(".wn-strip [data-cl-seen]").click();
    ok((await page.locator(".wn-strip").innerText()).includes("All caught up"), "Mark seen updates Home strip");
    ok((await page.locator("#sideUnreadCnt").count()) === 0, "Mark seen clears Side Ship unread count");

    // 3. Navigate to Ship > Changelog > Timeline with older last_seen
    await page.goto(`${srv.info.url}#/all/ship/changelog/timeline`, { waitUntil: "networkidle" });
    await page.evaluate(() => localStorage.setItem("fac_changelog_last_seen_v1", "2020-01-01T00:00:00Z"));
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(".cl .cl-card", { timeout: 10000 });

    const clText = await page.locator("#main").innerText();
    ok(clText.includes("What is live and what is going out"), "Prototype status panel present");
    ok(!clText.includes("in dev"), "No 'in dev' jargon");
    ok(!clText.includes("pending sync"), "No 'pending sync' jargon");
    ok(clText.includes("Details for 2 changes are still being read."), "Pending sync release shows plain reading message");
    ok(clText.includes("since your last visit"), "Unread banner visible with old last_seen");
    ok(clText.includes("Unread") && clText.includes("New since last visit"), "Unread filter chip and card pill shown");
    ok(clText.includes("Going out now") && (await page.locator(".cl-card.is-live .cl-pulse").count()) >= 1, "Rolling-out state card rendered with pulse");
    ok(clText.includes("Rolled back · on hold") && clText.includes("back in the next release"), "Rolled-back on hold and back in next release rendered");
    ok(clText.includes("See rollback issue"), "Rolled-back card shows clickable rollback issue link");
    ok(clText.includes("1 older change: details not available") && !clText.includes("secret legacy thing") && !clText.includes("PR #9"), "Mismatched repo collapsed into one line");
    ok(clText.includes("Cache key collision") || clText.includes("cache key collision"), "Non-comms product shows fixed item");
    ok(clText.includes("not reviewed"), "Unreviewed draft tag shown");
    ok(clText.includes("Added instant CSV export.") && !clText.includes("instant csv export"), "Reviewed copy overrides raw title");
    ok(clText.includes("1 internal change"), "Internal change collapsed by default");
    await page.locator(".cl-card", { hasText: "Added instant CSV export." }).locator("[data-cl-int]").click();
    ok((await page.locator("#main").innerText()).includes("Update linter rules"), "Internal toggle reveals internal PR");

    // Drawer from Timeline row with FR language copy + commit code only in drawer
    await page.locator(".cl-item", { hasText: "Added instant CSV export." }).click();
    await page.waitForSelector("#costDrawer[open]");
    const dwExp = await page.locator("#costDrawer").innerText();
    ok(dwExp.includes("FR:") && dwExp.includes("Export CSV instantane ajoute."), "Drawer shows secondary language copy");
    ok(dwExp.includes("444555c"), "Drawer shows commit SHA");
    await page.keyboard.press("Escape");

    // Product filter, search, empty search, clear filters
    await page.locator('.cl-toolbar [data-cl-prod="core"]').click();
    ok(!(await page.locator("#main").innerText()).includes("Added instant CSV export."), "Product filter hides other products");
    await page.locator("#clSearch").fill("zzzz-no-match-zzzz");
    ok((await page.locator("#main").innerText()).includes("No matching releases"), "Empty search shows empty state");
    await page.locator("[data-cl-clear]").click();
    ok((await page.locator("#main").innerText()).includes("Added instant CSV export."), "Clear filters restores timeline");

    // Range copy box + Telegram/Email toggle
    await page.locator("[data-cl-range-toggle]").click();
    await page.waitForSelector(".range-pre");
    ok((await page.locator(".range-pre").innerText()).includes("• New: Added instant CSV export."), "Telegram range format");
    await page.locator('[data-cl-fmt="email"]').click();
    ok((await page.locator(".range-pre").innerText()).includes("- NEW: Added instant CSV export."), "Email range format");

    // 4. Coming next sub-tab (classified prefixes, trimmed titles, internal folded, hold URL as link)
    await page.locator('[data-gsub="coming"]').click();
    await page.waitForSelector(".cn-stack .cl-card");
    const cnText = await page.locator("#main").innerText();
    ok(cnText.includes("Bulk row actions") && !cnText.includes("FEAT-10 P1"), "Coming next shows cleaned title without trailing FEAT tag");
    ok(cnText.includes("Guard null check") && !cnText.includes("(#200)"), "Coming next classifies [agent] fix and trims trailing PR tag");
    ok(cnText.includes("1 internal change"), "Coming next folds internal chore PR");
    ok(cnText.includes("See rollback issue") && !cnText.includes("https://github.com/acme/app/issues/77"), "Coming next shows clickable rollback link without raw URL");

    // Desktop overflow check
    const deskOv = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    ok(!deskOv, "No horizontal overflow at 1280px");

    // 5. Mobile viewport (390px) overflow check
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${srv.info.url}#/all/ship/changelog/timeline`, { waitUntil: "networkidle" });
    await page.waitForSelector(".cl .cl-card");
    const mobOv = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    ok(!mobOv, "No horizontal overflow at 390px");

    // 6. localStorage throwing test: falls back gracefully, 0 unread on first visit
    const throwCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await throwCtx.addInitScript(() => {
      Object.defineProperty(Storage.prototype, "getItem", { value() { throw new Error("blocked"); } });
      Object.defineProperty(Storage.prototype, "setItem", { value() { throw new Error("blocked"); } });
    });
    const tPage = await throwCtx.newPage();
    tPage.on("pageerror", (e) => errs.push("ls-throw: " + e.message));
    await tPage.goto(`${srv.info.url}#/all/ship/changelog/timeline`, { waitUntil: "networkidle" });
    await tPage.waitForSelector(".cl .unread-bar");
    ok((await tPage.locator(".cl .unread-bar").innerText()).includes("All caught up"), "localStorage throwing falls back gracefully with 0 unread");
    await throwCtx.close();

    // 7. Loading & unreadable state + Retry recovery
    let mode = "error";
    await page.route("**/api/changelog*", async (route) => {
      if (mode === "loading") {
        await new Promise((r) => setTimeout(r, 250));
        await route.continue();
      } else if (mode === "error") {
        await route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "Store boom" }) });
      } else {
        await route.continue();
      }
    });
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("[data-cl-retry]");
    ok((await page.locator("#main").innerText()).includes("Store boom"), "Unreadable error state renders Retry");
    mode = "loading";
    await page.locator("[data-cl-retry]").click();
    await page.waitForSelector(".skel-box");
    ok((await page.locator(".skel-box").count()) >= 1, "Loading state shows skeleton");
    await page.waitForSelector(".cl .cl-card");
    ok(true, "Retry recovers to timeline");
    await page.unroute("**/api/changelog*");

    // 8. Empty state (no releases yet)
    await page.goto(`${emptySrv.info.url}#/all/ship/changelog/timeline`, { waitUntil: "networkidle" });
    await page.waitForSelector(".empty-box");
    ok((await page.locator("#main").innerText()).includes("No releases yet"), "No releases yet state shown");

    assert.equal(errs.length, 0, `Unexpected errors: ${errs.join("; ")}`);
    console.log(`changelog browser test: ${checks} checks passed`);
  } finally {
    await browser.close();
    stopSetup(srv);
    stopSetup(emptySrv);
  }
}

runMain().catch((e) => {
  console.error(e);
  process.exit(1);
});
