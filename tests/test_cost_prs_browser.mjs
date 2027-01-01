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
      const kpiCount = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").count();
      ok(kpiCount === 4, `${hash}: renders 4 KPI cards (got ${kpiCount})`);
      const est = await page.locator("#sec-by-pr .tok-kpis .measured-lbl", { hasText: "Estimated" }).count();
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
    const bodyText7d = await page.locator("#sec-by-pr").innerText();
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
    await page.click('#tokTimePills [data-period="24h"]');
    const rows24h = await page.locator("tr[data-pc-id]").count();
    ok(rows24h === 2, `24h window shows 2 rows (#142 and #88, got ${rows24h})`);

    await page.click('#tokTimePills [data-period="30d"]');
    const rows30d = await page.locator("tr[data-pc-id]").count();
    ok(rows30d === 8, `30d window shows 8 rows (includes #118 and #119, got ${rows30d})`);
    const sharedText = await page.locator("#sec-by-pr").innerText();
    ok(/\bshared\b/i.test(sharedText), "30d window shows shared badge on split-session PRs");

    // Back to 7d
    await page.click('#tokTimePills [data-period="7d"]');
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
    const totalOn = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
    await page.click("#prCostDedupe");
    const bodyOff = await page.locator("#sec-by-pr").innerText();
    ok(!bodyOff.includes("rolled up"), "Unchecked dedupe removes rolled-up marker from issue row");
    const totalOff = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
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
    const kpiVal = page.locator("#sec-by-pr .tok-kpis .tok-kpi .val[data-tip]").first();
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
    await page.click('#tokTimePills [data-period="24h"]');
    ok((await page.locator("#sec-by-pr .empty-box").count()) === 1, "Empty 24h project window renders .empty-box");
    await page.click("#prCostExpand30d");
    ok((await page.locator("tr[data-pc-id]").count()) === 1, "Switch to 30 d window restores Beta CLI PR");
    await page.click("[data-pc-proj-clear]");
    await page.click('#tokTimePills [data-period="7d"]');

    await page.evaluate(() => { prCostState.loading = true; render(); });
    ok((await page.locator('[role="status"] .skel-box').count()) >= 1, "Loading state renders skeleton boxes");
    await page.evaluate(() => { prCostState.loading = false; render(); });

    await page.evaluate(() => { prCostState.error = "GraphQL rate limit reached"; render(); });
    const errText = await page.locator("#sec-by-pr .err-box").innerText();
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

    // Token warnings reach the pages that are opened first, not only Usage
    const home = await page.evaluate(() => location.hash);
    for (const view of ["inbox/waiting", "projects/cards"]) {
      await page.evaluate((v) => { location.hash = hrefOf("all", v); }, view);
      const line = page.locator(".banner.warn", { hasText: "Token and cost numbers may be wrong" });
      await page.evaluate(() => { DATA.tokenWarnings = ["usage cache stale"]; render(); });
      ok((await line.count()) === 1, `${view} says once that token numbers may be wrong`);
      await page.evaluate(() => { DATA.tokenWarnings = []; render(); });
      ok((await line.count()) === 0, `${view} says nothing when the token sources are fine`);
    }
    await page.evaluate(() => { DATA.tokenWarnings = ["usage cache stale"]; render(); });
    await page.locator(".banner.warn a", { hasText: "See why" }).click();
    const why = page.locator(".unmetered-banner", { hasText: "usage cache stale" });
    await why.waitFor();
    await page.waitForTimeout(500);  // the page may still scroll to its section
    ok(await why.evaluate((el) => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }), "See why lands on the written-out warning");
    await page.evaluate((h) => { DATA.tokenWarnings = []; location.hash = h; }, home);
    await page.waitForSelector("#sec-by-pr");
    await page.evaluate(() => render());

    // 8b. Finding 2: v17 usage cache fixture loads cleanly without warnings
    const v17Clean = await page.evaluate(() => Boolean(DATA.tokenSourcesLoaded) && !(DATA.tokenWarnings || []).length);
    ok(v17Clean, "v17 usage cache fixture loads cleanly without warnings");

    // 8c. Finding 3: visiblePrKeys comes from filtered list, so closed issue is not rolled up when its PR is hidden
    await page.click('[data-pc-kind="issue"]');
    const iss88Cost = await page.locator('tr[data-pc-id="issue-acme/acme-web-88"] .cost-main').innerText();
    const iss88Text = await page.locator('tr[data-pc-id="issue-acme/acme-web-88"]').innerText();
    ok(!iss88Text.includes("rolled up"), "Closed issues filter does not mark Issue #88 as rolled up when PR #142 is hidden");
    const kpiIssueOnly = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
    const footIssueOnly = await page.locator("table.pc-tbl tfoot td").last().innerText();
    ok(kpiIssueOnly !== "$0.00" && kpiIssueOnly === footIssueOnly, `Closed issues filter counts issue cost in KPI & footer (${kpiIssueOnly})`);
    await page.click('[data-pc-kind="all"]');

    await page.fill("#prCostSearch", "88");
    ok((await page.locator("tr[data-pc-id]").count()) === 1, "Search '88' filters to Issue #88 only");
    const search88RowText = await page.locator('tr[data-pc-id="issue-acme/acme-web-88"]').innerText();
    ok(!search88RowText.includes("rolled up"), "Search '88' does not mark Issue #88 as rolled up when PR #142 is hidden");
    const kpiSearch88 = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
    const footSearch88 = await page.locator("table.pc-tbl tfoot td").last().innerText();
    ok(kpiSearch88 === iss88Cost && footSearch88 === iss88Cost, `Search '88' KPI/footer match Issue #88 row cost (${iss88Cost})`);
    await page.click("#prCostSearchClr");

    // 8d. Finding 4: footer counts unlinked unknown closed issues as unknown too
    await page.evaluate(() => {
      window.__origPrCosts = structuredClone(DATA.prCosts);
      const refIso = DATA.builtAt || new Date().toISOString();
      DATA.prCosts.rows.push({
        id: "issue-acme/acme-web-999",
        repo: "acme/acme-web",
        number: 999,
        kind: "issue",
        title: "Unlinked closed issue with no telemetry",
        url: "https://github.com/acme/acme-web/issues/999",
        branch: "",
        state: "Closed",
        project: "acme-web",
        product: "acme",
        closedAt: refIso,
        mergedAt: null,
        closesIssues: [],
        closedByPr: null,
        inclPr: null,
        rolledUp: false,
        sessions: [],
        roleUsd: { builder: 0, reviewer: 0, triage: 0 },
        modelUsd: {},
        totalUsd: null,
        totalEur: null,
        tokens: { in: 0, out: 0, cache_write: 0, cache: 0, total: 0 },
        linkedBy: null,
        unknown: true,
        shared: false,
        unpricedSessions: 0,
        partial: false,
        reason: "no linked session"
      });
      render();
    });
    await page.click('[data-pc-kind="issue"]');
    const footWithUnknownIssue = await page.locator("table.pc-tbl tfoot").innerText();
    ok(footWithUnknownIssue.includes("1 cost unknown excluded") && !footWithUnknownIssue.includes("All items linked"),
      `Footer counts unknown closed issue (${footWithUnknownIssue.trim()})`);
    await page.click('[data-pc-kind="all"]');
    await page.evaluate(() => {
      DATA.prCosts = window.__origPrCosts;
      delete window.__origPrCosts;
      render();
    });

    // 8e. Finding 1: shared backend totals condition on truncated 30d data + filter note + outside-slice project
    await page.evaluate(() => {
      window.__origPrCosts = structuredClone(DATA.prCosts);
      DATA.prCosts.summary = {
        ...DATA.prCosts.summary,
        truncated: true,
        totalUsd: 999.99,
        builderUsd: 700.0,
        reviewerUsd: 250.0,
        triageUsd: 49.99,
        prCount: 250,
        costedPrCount: 240,
        partialPrCount: 5,
        unknownPrCount: 5,
        unknownIssueCount: 2,
        issueCount: 30,
        rolledUpIssueCount: 10,
        avgUsd: 4.0,
        tokens: { in: 1000000, out: 500000, cache_write: 200000, cache: 800000, total: 1700000 }
      };
      DATA.prCosts.projects = DATA.prCosts.projects.map(p => {
        if (p.id === "acme-web") return { ...p, totalUsd: 600.0, builderUsd: 450.0, reviewerUsd: 150.0, triageUsd: 0, prCount: 150, issueCount: 20, costedPrCount: 145, partialPrCount: 5, unknownPrCount: 0, unknownIssueCount: 1, avgUsd: 4.14 };
        if (p.id === "acme-api") return { ...p, totalUsd: 357.49, builderUsd: 220.0, reviewerUsd: 100.0, triageUsd: 37.49, prCount: 95, issueCount: 9, costedPrCount: 90, partialPrCount: 0, unknownPrCount: 5, unknownIssueCount: 1, avgUsd: 3.97 };
        return { ...p, totalUsd: 42.5, builderUsd: 30.0, reviewerUsd: 0, triageUsd: 12.5, prCount: 5, issueCount: 1, costedPrCount: 5, partialPrCount: 0, unknownPrCount: 0, unknownIssueCount: 0, avgUsd: 8.5 };
      });
      DATA.prCosts.rows = DATA.prCosts.rows.filter(r => r.project !== "beta-cli");
      render();
    });
    await page.click('#tokTimePills [data-period="30d"]');
    const kpiTruncUnfiltered = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
    const footTruncUnfiltered = await page.locator("table.pc-tbl tfoot td").last().innerText();
    const footTruncUnknown = await page.locator("table.pc-tbl tfoot").innerText();
    ok(kpiTruncUnfiltered === "$999.99" && footTruncUnfiltered === "$999.99",
      `Unfiltered truncated 30d uses backend totals in KPI & footer (${kpiTruncUnfiltered} / ${footTruncUnfiltered})`);
    ok(footTruncUnknown.includes("7 cost unknown excluded"),
      `Unfiltered truncated 30d footer includes unknown issues outside the slice (${footTruncUnknown.trim()})`);
    await page.click("#prCostDedupe");
    const footTruncDedupeOff = await page.locator("table.pc-tbl tfoot").innerText();
    ok(footTruncDedupeOff.includes("1 cost unknown excluded"),
      `Truncated 30d with double-count avoidance off falls back to slice unknown count (${footTruncDedupeOff.trim()})`);
    await page.click("#prCostDedupe");
    ok((await page.locator("#prCostTruncNote").count()) === 0, "No filter-slice warning shown when unfiltered 30d uses backend totals");

    await page.click('[data-pc-proj="acme-web"]');
    ok((await page.locator("#prCostTruncNote").isVisible()), "Filtered truncated 30d shows #prCostTruncNote");
    const truncNoteText = await page.locator("#prCostTruncNote").innerText();
    ok(truncNoteText.includes("newest 200 shown, totals cover those only"), `Trunc note text accurate (${truncNoteText})`);
    const kpiTruncFiltered = await page.locator("#sec-by-pr .tok-kpis .tok-kpi").first().locator(".val").innerText();
    const cardTruncFiltered = await page.locator('[data-pc-proj="acme-web"] .proj-cost').innerText();
    const footTruncFiltered = await page.locator("table.pc-tbl tfoot td").last().innerText();
    ok(kpiTruncFiltered !== "$600.00" && kpiTruncFiltered === cardTruncFiltered && kpiTruncFiltered === footTruncFiltered,
      `Filtered truncated 30d matches KPI, card, and footer from rows (${kpiTruncFiltered} / ${cardTruncFiltered} / ${footTruncFiltered})`);

    await page.click('[data-pc-proj="beta-cli"]');
    ok((await page.locator("#sec-by-pr .empty-box").count()) === 0, "Project with backend items outside newest 200 rows does not show empty-window box");
    const outsideSliceBody = await page.locator("#sec-by-pr").innerText();
    ok(outsideSliceBody.includes("newest 200 shown, totals cover those only") && !outsideSliceBody.includes("No merged PRs or closed issues in 30d"),
      "Outside-slice project shows truncation note instead of empty state");
    await page.click('[data-pc-proj-clear]');
    await page.evaluate(() => {
      DATA.prCosts = window.__origPrCosts;
      delete window.__origPrCosts;
      render();
    });
    await page.click('#tokTimePills [data-period="7d"]');

    // 8f. Finding 5: drawer safe URL check, .dw-title overflow-wrap:anywhere, and Split by model token column
    await page.evaluate(() => {
      window.__origPrCosts = structuredClone(DATA.prCosts);
      const pr = DATA.prCosts.rows.find(r => r.id === "pr-acme/acme-web-142");
      if (pr) {
        pr.url = "javascript:alert(1)";
        pr.title = "LongUnbreakableWord_" + "x".repeat(120);
      }
      render();
    });
    await page.click('tr[data-pc-id="pr-acme/acme-web-142"] td.c-cost');
    await page.waitForSelector("#costDrawer[open]");
    ok((await page.locator('#costDrawer a[href^="javascript:"]').count()) === 0, "Drawer blocks unsafe javascript: URL via isSafeHttpUrl");
    const dwWrapInfo = await page.locator("#costDrawer .dw-title").evaluate((el) => {
      const cs = getComputedStyle(el);
      return { overflowWrap: cs.overflowWrap, fits: el.scrollWidth <= el.clientWidth + 1 };
    });
    ok(dwWrapInfo.overflowWrap === "anywhere" && dwWrapInfo.fits, `.dw-title wraps anywhere (${JSON.stringify(dwWrapInfo)})`);
    const dwPrimaryText = await page.locator("#costDrawer").innerText();
    ok(dwPrimaryText.includes("Primary-model tokens"), "Drawer labels model token column as Primary-model tokens without per-model breakdown");
    await page.evaluate(() => {
      const pr = DATA.prCosts.rows.find(r => r.id === "pr-acme/acme-web-142");
      if (pr && pr.sessions && pr.sessions[0]) {
        pr.sessions = [{ ...pr.sessions[0], modelTokens: { "claude-opus-4-6": 4321, "claude-sonnet-4-6": 987 } }];
      }
      syncCostDrawer();
    });
    const dwPerModelText = await page.locator("#costDrawer").innerText();
    ok(!dwPerModelText.includes("Primary-model tokens") && dwPerModelText.includes("4k") && dwPerModelText.includes("987"),
      "Drawer uses per-model token data when session.modelTokens is present");
    await page.keyboard.press("Escape");
    await page.evaluate(() => {
      DATA.prCosts = window.__origPrCosts;
      delete window.__origPrCosts;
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
