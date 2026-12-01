// Browser verification for Cost per PR and issue (Usage tab, U2).
// Exercises loaded data, KPIs, project strip filtering, kind/search/dedupe/window
// controls, desktop & mobile sorting, peek drawer navigation, empty/loading/error
// states, tooltip coverage, and 1280px + 390px screenshots without overflow.
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const pwPath = process.env.PLAYWRIGHT || "playwright";
const { chromium } = require(pwPath);

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const SHOTS_DIR = process.env.COST_PR_SHOTS_DIR || "";

function assert(cond, msg) {
  if (!cond) throw new Error(`Assertion failed: ${msg}`);
}

function startFixture() {
  return new Promise((resolve, reject) => {
    const proc = spawn("python3", [path.join(ROOT, "tests/setup_cost_prs_browser.py")], {
      cwd: ROOT,
      stdio: ["ignore", "pipe", "pipe"],
    });
    let buf = "";
    const timer = setTimeout(() => {
      proc.kill("SIGKILL");
      reject(new Error(`Fixture setup timed out; stderr:\n${buf}`));
    }, 30000);
    proc.stdout.setEncoding("utf8");
    proc.stdout.on("data", (chunk) => {
      for (const line of chunk.split("\n")) {
        if (!line.trim().startsWith("{")) continue;
        try {
          const info = JSON.parse(line);
          if (info.url) {
            clearTimeout(timer);
            resolve({ proc, ...info });
          }
        } catch {}
      }
    });
    proc.stderr.setEncoding("utf8");
    proc.stderr.on("data", (d) => { buf += d; });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Fixture exited (${code}):\n${buf}`));
    });
  });
}

async function run() {
  let checks = 0;
  const ok = (cond, msg) => { assert(cond, msg); checks++; };

  const fixture = await startFixture();
  const browser = await chromium.launch();
  const errors = [];
  let page = null;

  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    page = await context.newPage();
    page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") errors.push(`console.error: ${m.text()}`); });

    // 1. Both Usage routes render the built view at 1280px
    for (const hash of ["#/all/usage/tokens/by-pr", "#/all/usage/cost"]) {
      await page.goto(fixture.url + hash, { waitUntil: "networkidle" });
      await page.waitForSelector(".pc-tbl");
      const kpiCount = await page.locator(".tok-kpis .tok-kpi").count();
      ok(kpiCount === 4, `${hash}: renders 4 KPI cards (got ${kpiCount})`);
      const est = await page.locator(".tok-kpis .measured-lbl", { hasText: "Estimated" }).count();
      ok(est >= 1, `${hash}: displays Estimated pill`);
      const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
      ok(noOverflow, `${hash}: no horizontal overflow at 1280px`);
    }

    // Stay on #/all/usage/tokens/by-pr (default 7d window)
    await page.goto(fixture.url + "#/all/usage/tokens/by-pr", { waitUntil: "networkidle" });
    await page.waitForSelector(".pc-tbl");

    // 2. Loaded state (7d default: PR #142, PR #138, PR #131, PR #125, Issue #88, Issue #91 = 6 rows)
    const rows7d = await page.locator("tr[data-pc-id]").count();
    ok(rows7d === 6, `7d default shows 6 rows (got ${rows7d})`);
    const bodyText7d = await page.locator("#main").innerText();
    ok(bodyText7d.includes("Merged PRs") && bodyText7d.includes("4"), "7d counts 4 merged PRs");
    ok(bodyText7d.includes("Closed issues") && bodyText7d.includes("2"), "7d counts 2 closed issues");
    ok(/\bpartial\b/i.test(bodyText7d), "partial badge shown for PR #131");
    ok(/\bcost unknown\b/i.test(bodyText7d), "cost unknown badge shown for PR #125");
    ok(bodyText7d.includes("rolled up"), "rolled-up indicator shown for Issue #88");

    // Screenshot 1280px loaded state (if configured)
    if (SHOTS_DIR) {
      fs.mkdirSync(SHOTS_DIR, { recursive: true });
      await page.screenshot({ path: path.join(SHOTS_DIR, "cost-usage-1280.png"), fullPage: true });
    }

    // 3. Window pills: 24h vs 30d
    await page.click('[data-pc-period="24h"]');
    const rows24h = await page.locator("tr[data-pc-id]").count();
    ok(rows24h === 2, `24h window shows 2 rows (#142 and #88, got ${rows24h})`);

    await page.click('[data-pc-period="30d"]');
    const rows30d = await page.locator("tr[data-pc-id]").count();
    ok(rows30d === 8, `30d window shows 8 rows (includes #118 and #119, got ${rows30d})`);
    const sharedText = await page.locator("#main").innerText();
    ok(/\bshared\b/i.test(sharedText), "30d window shows shared badge on split-session PRs");

    // Back to 7d
    await page.click('[data-pc-period="7d"]');
    ok((await page.locator("tr[data-pc-id]").count()) === 6, "Returned cleanly to 7d window");

    // 4. Kind filter, search input + clear, project card toggle, dedupe toggle
    await page.click('[data-pc-kind="pr"]');
    ok((await page.locator("tr[data-pc-id]").count()) === 4, "Merged PRs filter leaves 4 PR rows");
    await page.click('[data-pc-kind="issue"]');
    ok((await page.locator("tr[data-pc-id]").count()) === 2, "Closed issues filter leaves 2 issue rows");
    await page.click('[data-pc-kind="all"]');

    // Search
    await page.fill("#prCostSearch", "rate-limit");
    ok((await page.locator("tr[data-pc-id]").count()) === 1, "Search 'rate-limit' filters to 1 row");
    await page.click("#prCostSearchClr");
    ok((await page.locator("tr[data-pc-id]").count()) === 6, "Clear search restores 6 rows");

    // Project filter card
    await page.click('[data-pc-proj="beta-cli"]');
    ok((await page.locator("tr[data-pc-id]").count()) === 1, "Project card click filters to Beta CLI (1 row)");
    await page.click('[data-pc-proj="beta-cli"]');
    ok((await page.locator("tr[data-pc-id]").count()) === 6, "Clicking active project card toggles back to All");

    // Dedupe checkbox off vs on changes rolled-up badge and totals
    const totalOn = await page.locator(".tok-kpis .tok-kpi").first().locator(".val").innerText();
    await page.click("#prCostDedupe");
    const bodyOff = await page.locator("#main").innerText();
    ok(!bodyOff.includes("rolled up"), "Unchecked dedupe removes rolled-up marker from issue row");
    const totalOff = await page.locator(".tok-kpis .tok-kpi").first().locator(".val").innerText();
    ok(totalOff !== totalOn, `Unchecked dedupe adds rolled-up issue cost (${totalOn} -> ${totalOff})`);
    await page.click("#prCostDedupe");

    // 5. Desktop column sorting (sort by cost asc/desc)
    await page.click('.sort-btn[data-pc-sort="cost"]');
    const firstAsc = await page.locator("tr[data-pc-id]").first().getAttribute("data-pc-id");
    await page.click('.sort-btn[data-pc-sort="cost"]');
    const firstDesc = await page.locator("tr[data-pc-id]").first().getAttribute("data-pc-id");
    ok(firstAsc !== firstDesc, `Sorting toggles first row (${firstAsc} vs ${firstDesc})`);

    // 6. Peek drawer open, prev/next, keyboard Escape
    await page.click('tr[data-pc-id="pr-acme/acme-web-142"] td.c-cost');
    await page.waitForSelector("#costDrawer[open]");
    const dwText = await page.locator("#costDrawer").innerText();
    ok(dwText.includes("acme/acme-web#142"), "Drawer shows PR #142 ref");
    ok(dwText.includes("Split by role") && dwText.includes("Split by model"), "Drawer shows role & model splits");
    ok(dwText.includes("Open in T3"), "Drawer renders Open in T3 action");

    const title1 = await page.locator("#costDwTitle").innerText();
    await page.click("#costDwNext");
    const title2 = await page.locator("#costDwTitle").innerText();
    ok(title1 !== title2, `Next button steps drawer (${title1} -> ${title2})`);
    await page.click("#costDwPrev");
    const titleBack = await page.locator("#costDwTitle").innerText();
    ok(titleBack === title1, "Prev button steps back to original item");
    await page.keyboard.press("Escape");
    ok(!(await page.locator("#costDrawer").evaluate((d) => d.open)), "Escape closes peek drawer");

    // 7. Tooltip check on numbers at 1280px
    const kpiVal = page.locator(".tok-kpis .tok-kpi .val[data-tip]").first();
    await kpiVal.focus();
    await kpiVal.hover();
    await page.waitForFunction(() => {
      const tip = document.getElementById("tip");
      return tip && !tip.hidden;
    });
    const tipText = await page.locator("#tip").innerText();
    ok(tipText.length > 5, "Hovering KPI number displays non-empty #tip tooltip");

    // 8. Empty, Loading, and Error states
    await page.fill("#prCostSearch", "nonexistent-needle-xyz");
    ok((await page.locator("#prCostResetFilters").count()) === 1, "Empty search renders Reset filters message");
    await page.click("#prCostResetFilters");
    ok((await page.locator("tr[data-pc-id]").count()) === 6, "Reset filters button restores 6 rows");

    // Empty window / project state renders .empty-box with action buttons
    await page.click('[data-pc-proj="beta-cli"]');
    await page.click('[data-pc-period="24h"]');
    ok((await page.locator(".empty-box").count()) === 1, "Empty 24h project window renders .empty-box");
    await page.click("#prCostExpand30d");
    ok((await page.locator("tr[data-pc-id]").count()) === 1, "Switch to 30 d window restores Beta CLI PR");
    await page.click("[data-pc-proj-clear]");
    await page.click('[data-pc-period="7d"]');

    await page.evaluate(() => { prCostState.loading = true; render(); });
    ok((await page.locator('[role="status"] .skel-box').count()) >= 1, "Loading state renders skeleton boxes");
    await page.evaluate(() => { prCostState.loading = false; render(); });

    await page.evaluate(() => { prCostState.error = "GraphQL rate limit reached"; render(); });
    const errText = await page.locator(".err-box").innerText();
    ok(errText.includes("GraphQL rate limit reached"), "Error state renders .err-box with error message");
    await page.evaluate(() => { prCostState.error = null; render(); });

    // Cached snapshot fallback when telemetry has warnings & sources not loaded
    await page.evaluate(() => {
      DATA.tokenSourcesLoaded = false;
      DATA.tokenWarnings = ["usage cache stale"];
      prCostState.ignoreTelemetryErr = false;
      render();
    });
    ok((await page.locator("#prCostViewCached").count()) === 1, "Unloaded telemetry with rows shows cached-snapshot fallback button");
    await page.click("#prCostViewCached");
    ok((await page.locator(".pc-tbl").count()) === 1, "Clicking View last cached snapshot renders the table");
    await page.evaluate(() => {
      DATA.tokenSourcesLoaded = true;
      DATA.tokenWarnings = [];
      prCostState.ignoreTelemetryErr = false;
      render();
    });

    // 9. Mobile 390x844 stacked layout, mobile sort dropdown, zero horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(100);
    const mobileNoOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
    ok(mobileNoOverflow, "No horizontal overflow at 390px");
    const sortVisible = await page.locator("#prMobileSort").isVisible();
    ok(sortVisible, "Mobile sort <select> is visible at 390px");
    await page.selectOption("#prMobileSort", "date");
    const firstByDate = await page.locator("tr[data-pc-id]").first().getAttribute("data-pc-id");
    ok(firstByDate === "pr-acme/acme-web-142", `Mobile sort by date puts newest item first (got ${firstByDate})`);

    if (SHOTS_DIR) {
      await page.selectOption("#prMobileSort", "cost");
      const fullH = await page.evaluate(() => document.documentElement.scrollHeight);
      await page.setViewportSize({ width: 390, height: fullH });
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(100);
      await page.screenshot({ path: path.join(SHOTS_DIR, "cost-usage-390.png"), fullPage: false });
      await page.setViewportSize({ width: 390, height: 844 });
    }

    // Mobile drawer width + overflow check
    await page.click('tr[data-pc-id="pr-acme/acme-web-142"] td.c-cost');
    await page.waitForSelector("#costDrawer[open]");
    const mobileDrawerOk = await page.evaluate(() => {
      const d = document.getElementById("costDrawer");
      return d && d.getBoundingClientRect().width <= 390;
    });
    ok(mobileDrawerOk, "Peek drawer fits within 390px viewport");
    await page.keyboard.press("Escape");

    ok(errors.length === 0, `Zero console/page errors (got: ${errors.join(" | ")})`);
    console.log(`cost_prs_browser: ${checks} checks passed`);
  } catch (err) {
    if (page) {
      const url = page.url();
      const html = await page.evaluate(() => document.getElementById("main")?.innerHTML?.slice(0, 600) || "no #main").catch(() => "");
      console.error(`DEBUG url=${url} errors=${JSON.stringify(errors)}\nmain=${html}`);
    }
    throw err;
  } finally {
    await browser.close();
    fixture.proc.kill("SIGTERM");
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
