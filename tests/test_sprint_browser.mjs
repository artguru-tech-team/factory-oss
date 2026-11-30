// Playwright browser test for unit 3 "Projects > Sprint":
// - Column placement rules: Proto (waiting proto / 0-unit no-proto), Build (validated proto / no-proto with merged units),
//   Review (open PR + CI badge), Ship (all units merged, open), Done (closed in last 7 days with all units merged)
// - Excludes closed > 7d, dropped closed projects, and loop projects
// - Card details: name (opens project drawer), project id, product chip on "all", agent, PR + CI badge,
//   progress bar d/t units, due date (late/soon/due), unit-2 forecast pill (late / no forecast), waiting-on-you Inbox link
// - Done-this-week and "Everything shipped" state (beta)
// - Header counts, "How to read this page" banner, column header tooltips
// - Product filter vs "all", routes #/acme/projects/sprint/board and #/acme/projects/sprint
// - Priority sub-tab still renders PM priority table; fit & effort remain marked prototype placeholders
// - Sprint tab & board sub-tab have no prototype mark in nav or Coverage
// - No horizontal page scroll at 390 px (5 columns scroll inside .sboard-w)
// - Escape closes the project drawer opened from a card
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_sprint_browser.mjs

import { spawn } from "node:child_process";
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

const setupScript = path.join(__dirname, "setup_sprint_browser.py");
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
console.log(`Sprint test environment ready at ${url}`);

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

// ---- 1. #/acme/projects/sprint redirects/canonicalises to #/acme/projects/sprint/board & renders all 5 columns ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/acme/projects/sprint", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const hash = await page.evaluate(() => location.hash);
  check(hash === "#/acme/projects/sprint/board", `#/acme/projects/sprint canonicalised to ${hash}`);

  const board = await page.evaluate(() => {
    const colCards = col => [...document.querySelectorAll(`[data-sprint-col="${col}"] [data-sprint-card]`)].map(el => el.dataset.sprintCard);
    const colTips = {};
    for (const col of ["Proto", "Build", "Review", "Ship", "Done"]) {
      colTips[col] = document.querySelector(`[data-sprint-col="${col}"] h3 .rule`)?.getAttribute("data-tip") || "";
    }
    const cardInfo = id => {
      const el = document.querySelector(`[data-sprint-card="${id}"]`);
      return el ? {
        text: el.textContent.replace(/\s+/g, " ").trim(),
        hasBar: Boolean(el.querySelector(".bd-bar i")),
        hasAgent: Boolean(el.querySelector(".agent")),
        hasWait: Boolean(el.querySelector("[data-sprint-inbox]")),
        waitHref: el.querySelector("[data-sprint-inbox]")?.getAttribute("href") || "",
        badges: [...el.querySelectorAll(".badge")].map(b => b.textContent.trim()),
      } : null;
    };
    const sprintTabMark = document.querySelector('[data-gtab="sprint"] .mk')?.textContent || "";
    const boardSubMark = document.querySelector('[data-gsub="board"] .mk')?.textContent || "";
    const fitSubMark = document.querySelector('[data-gsub="fit"] .mk')?.textContent.trim() || "";
    const effortSubMark = document.querySelector('[data-gsub="effort"] .mk')?.textContent.trim() || "";
    return {
      cols: {
        Proto: colCards("Proto"),
        Build: colCards("Build"),
        Review: colCards("Review"),
        Ship: colCards("Ship"),
        Done: colCards("Done"),
      },
      colTips,
      lede: document.querySelector("#main .sprint-lede")?.textContent.replace(/\s+/g, " ").trim() || "",
      how: document.querySelector("#main .sprint-how")?.textContent.replace(/\s+/g, " ").trim() || "",
      shipped: document.querySelector("#main .sprint-shipped")?.textContent || "",
      sprintTabMark,
      boardSubMark,
      fitSubMark,
      effortSubMark,
      cards: {
        protoWait: cardInfo("acme-proto-wait"),
        protoNone: cardInfo("acme-proto-none"),
        buildVal: cardInfo("acme-build-val"),
        buildNoProto: cardInfo("acme-build-noproto"),
        review: cardInfo("acme-review"),
        ship: cardInfo("acme-ship"),
        doneWeek: cardInfo("acme-done-week"),
        doneOld: cardInfo("acme-done-old"),
        dropped: cardInfo("acme-dropped"),
        parked: cardInfo("acme-parked"),
        loop: cardInfo("acme-loop"),
        betaDone: cardInfo("beta-done"),
      },
      parkedPanel: (() => {
        const d = document.querySelector("#main details[data-sprint-parked]");
        if (!d) return null;
        const s = d.querySelector("summary");
        return {
          open: d.open,
          summary: s?.textContent.trim() || "",
          tip: s?.getAttribute("data-tip") || "",
        };
      })(),
    };
  });

  check(board.sprintTabMark === "" && board.boardSubMark === "",
    `sprint tab (${board.sprintTabMark}) and board sub-tab (${board.boardSubMark}) have no prototype mark`);
  check(board.fitSubMark === "" && board.effortSubMark === "Prototype",
    `fit (${board.fitSubMark}) has no mark and effort (${board.effortSubMark}) keeps Prototype mark`);

  check(board.cols.Proto.includes("acme-proto-wait") && board.cols.Proto.includes("acme-proto-none"),
    `Proto column has waiting-proto and 0-unit-no-proto projects: ${JSON.stringify(board.cols.Proto)}`);
  check(board.cols.Build.includes("acme-build-val") && board.cols.Build.includes("acme-build-noproto"),
    `Build column has validated-proto and merged-units-no-proto projects: ${JSON.stringify(board.cols.Build)}`);
  check(JSON.stringify(board.cols.Review) === '["acme-review"]',
    `Review column has open-PR project: ${JSON.stringify(board.cols.Review)}`);
  check(JSON.stringify(board.cols.Ship) === '["acme-ship"]',
    `Ship column has all-merged open project: ${JSON.stringify(board.cols.Ship)}`);
  check(JSON.stringify(board.cols.Done) === '["acme-done-week"]',
    `Done column has closed-this-week project: ${JSON.stringify(board.cols.Done)}`);

  check(!board.cards.doneOld && !board.cards.dropped && !board.cards.parked && !board.cards.loop && !board.cards.betaDone,
    "acme board excludes closed>7d, dropped, parked, loop, and beta projects");

  check(board.parkedPanel && !board.parkedPanel.open && board.parkedPanel.summary === "Parked (1)",
    `acme board shows collapsed Parked (1) panel: ${JSON.stringify(board.parkedPanel)}`);
  check(board.parkedPanel?.tip.includes("Features set aside on purpose") && board.parkedPanel?.tip.includes("--unpark"),
    `Parked summary carries tooltip explaining parked projects: ${JSON.stringify(board.parkedPanel)}`);

  // Opening Parked (1) shows the parked project, its reason, date, and opens its drawer on click
  await page.click("#main details[data-sprint-parked] > summary");
  await waitStable(page);
  const parkedRowText = await page.locator("#main details[data-sprint-parked]").textContent();
  check(parkedRowText.includes("Budget translations") && parkedRowText.includes("Waiting on Q1 translation budget.") && parkedRowText.includes("parked "),
    `opening Parked (1) shows project name, reason and parked date: "${parkedRowText}"`);
  await page.click('#main [data-sprint-parked-row="acme-parked"] a.nm');
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  check((await page.evaluate(() => location.hash)) === "#/acme/projects/sprint/board/acme-parked",
    "parked project name link opens its drawer");
  const pd = await page.evaluate(() => ({pos: document.querySelector("#dwPos").textContent,
    strip: document.querySelectorAll('#dwStrip [aria-current="true"]').length,
    banner: document.querySelector("#dwSlide .banner.warn")?.textContent || ""}));
  check(pd.pos === "1 / 1" && pd.strip === 1, `parked drawer walks the parked list, not the board: ${JSON.stringify(pd)}`);
  check(pd.banner.includes("Parked") && pd.banner.includes("Waiting on Q1 translation budget."), `parked drawer says it is parked and why: ${pd.banner}`);
  await page.keyboard.press("ArrowRight");
  check((await page.evaluate(() => location.hash)) === "#/acme/projects/sprint/board/acme-parked", "ArrowRight in a parked drawer stays put");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#drawer").open, null, { timeout: 5000 });
  await waitStable(page);

  for (const col of ["Proto", "Build", "Review", "Ship", "Done"]) {
    check(board.colTips[col].length > 10, `column ${col} header carries rule tooltip`);
  }

  check(board.lede.includes("7 features") && board.lede.includes("6 in flight") && board.lede.includes("1 past the due date") && board.lede.includes("1 shipped this week"),
    `header counts match acme: "${board.lede}"`);
  check(board.how.includes("How to read this page"), "How to read this page banner rendered");
  check(board.shipped === "", "Everything shipped banner is hidden when work is in flight");

  // Dismiss and restore "How to read this page" banner
  await page.click('[data-sprint-how="off"]');
  await waitStable(page);
  check((await page.locator("#main .sprint-how").count()) === 0, "Got it hides How to read this page banner");
  await page.click('[data-sprint-how="on"]');
  await waitStable(page);
  check((await page.locator("#main .sprint-how").count()) === 1, "How to read this page link restores banner");

  // Card field checks
  check(board.cards.buildVal.badges.some(b => /\d+d late/.test(b)),
    `late forecast card shows Nd late pill: ${JSON.stringify(board.cards.buildVal.badges)}`);
  check(board.cards.buildNoProto.text.includes("late:") && board.cards.buildNoProto.badges.includes("no forecast"),
    `no-forecast + past-due card shows late date and no forecast pill: "${board.cards.buildNoProto.text}"`);
  check(board.cards.review.hasAgent && board.cards.review.badges.includes("#101 CI green"),
    `review card shows agent and #101 CI green badge: ${JSON.stringify(board.cards.review)}`);
  check(board.cards.review.hasBar && board.cards.review.text.includes("4/6 units"),
    `review card shows progress bar and 4/6 units`);
  check(board.cards.review.hasWait && board.cards.review.waitHref === "#/acme/inbox/waiting",
    `review card shows waiting on you Inbox link (${board.cards.review.waitHref})`);
  check(!board.cards.buildVal.badges.includes("Acme"),
    "single-product view omits product chip on cards");

  // Opening project drawer from card name: the drawer has its own URL, survives a reload, Escape closes it
  await page.click('[data-sprint-card="acme-review"] a.nm');
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  check((await page.evaluate(() => location.hash)) === "#/acme/projects/sprint/board/acme-review",
    "card opens its drawer at #/acme/projects/sprint/board/acme-review");
  const stripOrder = await page.evaluate(() => [...document.querySelectorAll("#dwStrip a")].map(a => a.getAttribute("href").split("/").pop()));
  const boardOrder = await page.evaluate(() => [...document.querySelectorAll("[data-sprint-card]")].map(e => e.dataset.sprintCard));
  check(JSON.stringify(stripOrder) === JSON.stringify(boardOrder), `drawer strip follows the board's column order: ${JSON.stringify(stripOrder)} vs ${JSON.stringify(boardOrder)}`);
  const dwTitle = await page.locator("#drawer .pp-title").textContent();
  check(dwTitle.trim() === "Catalog search", `card name opens project drawer (${dwTitle})`);
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(() => location.hash.endsWith("/board/acme-ship"), null, { timeout: 5000 }).catch(() => {});
  check((await page.evaluate(() => location.hash)) === "#/acme/projects/sprint/board/acme-ship", "ArrowRight walks to the next card in board order");
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
  check((await page.locator("#drawer .pp-title").textContent()).trim() === "Public office", "the drawer survives a reload");
  await page.evaluate(() => { dirty = true; });
  page.once("dialog", d => d.accept());
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#drawer").open, null, { timeout: 5000 });
  check((await page.evaluate(() => location.hash)) === "#/acme/projects/sprint/board",
    "Escape closes drawer and keeps #/acme/projects/sprint/board");
  check((await page.evaluate(() => dirty)) === false, "closing the drawer clears an unsaved answer");

  // Clicking "waiting on you: open in Inbox" navigates to Inbox with item open
  await page.click('[data-sprint-card="acme-review"] [data-sprint-inbox]');
  await page.waitForFunction(() => location.hash === "#/acme/inbox/waiting", null, { timeout: 5000 });
  await waitStable(page);
  const openInInbox = await page.evaluate(() => document.querySelectorAll("#main .ib.open").length);
  check(openInInbox === 1, `waiting on you link opens Inbox with item expanded (open=${openInInbox})`);

  check(errors.length === 0, `acme sprint board: ${errors.join("; ")}`);
  await page.close();
}

// ---- 2. Beta: Everything shipped + Done this week; All products: product chips ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/beta/projects/sprint/board", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const beta = await page.evaluate(() => ({
    shipped: document.querySelector("#main .sprint-shipped")?.textContent.replace(/\s+/g, " ").trim() || "",
    doneCards: [...document.querySelectorAll('[data-sprint-col="Done"] [data-sprint-card]')].map(e => e.dataset.sprintCard),
    inFlight: document.querySelectorAll('[data-sprint-col]:not([data-sprint-col="Done"]) [data-sprint-card]').length,
    lede: document.querySelector("#main .sprint-lede")?.textContent.replace(/\s+/g, " ") || "",
  }));
  check(beta.lede.includes("1 feature.") && !beta.lede.includes("1 features"), `one project reads "1 feature": "${beta.lede}"`);
  check(beta.shipped.includes("Everything shipped"), `beta shows Everything shipped state: "${beta.shipped}"`);
  check(JSON.stringify(beta.doneCards) === '["beta-done"]' && beta.inFlight === 0,
    `beta shows beta-done in Done (this week) and 0 in flight: ${JSON.stringify(beta)}`);
  check((await page.locator("#main details[data-sprint-parked]").count()) === 0,
    "beta with 0 parked projects hides the Parked panel");

  // A board link to a project that is not on this board drops back to the board
  for (const h of ["#/beta/projects/sprint/board/acme-review", "#/acme/projects/sprint/board/acme-loop"]) {
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const st = await page.evaluate(() => ({ hash: location.hash, open: document.querySelector("#drawer").open }));
    check(!st.open && st.hash === h.replace(/\/[^/]+$/, ""), `${h} opens no drawer and settles on the board: ${JSON.stringify(st)}`);
  }

  // Delta: stage edge cases
  await page.goto(url + "#/delta/projects/sprint/board", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const delta = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll("[data-sprint-card]")].map(e => [e.dataset.sprintCard, e.closest("[data-sprint-col]").dataset.sprintCol])));
  check(delta["delta-sentback"] === "Ship", `every unit merged with a sent-back prototype is in Ship: ${JSON.stringify(delta)}`);

  // Gamma: empty state
  await page.goto(url + "#/gamma/projects/sprint/board", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const gammaText = await page.locator("#main").textContent();
  check(gammaText.includes("No features in flight"), "gamma with no projects shows empty state");

  // All products: includes both Acme and Beta cards and shows product chips
  await page.goto(url + "#/all/projects/sprint/board", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const allInfo = await page.evaluate(() => ({
    acmeChip: [...document.querySelectorAll('[data-sprint-card="acme-review"] .badge')].some(b => b.textContent.trim() === "Acme"),
    betaChip: [...document.querySelectorAll('[data-sprint-card="beta-done"] .badge')].some(b => b.textContent.trim() === "Beta"),
    totalCards: document.querySelectorAll("[data-sprint-card]").length,
  }));
  check(allInfo.acmeChip && allInfo.betaChip && allInfo.totalCards === 9,
    `all products shows product chips and 9 cards across acme, beta and delta (${JSON.stringify(allInfo)})`);
  await page.click("#main details[data-sprint-parked] > summary");
  await waitStable(page);
  const allParkedBadges = await page.locator('#main [data-sprint-parked-row="acme-parked"] .badge').allTextContents();
  check(allParkedBadges.map(s => s.trim()).includes("Acme"),
    `all products Parked panel shows product badge on parked row (${JSON.stringify(allParkedBadges)})`);

  check(errors.length === 0, `beta/gamma/all sprint: ${errors.join("; ")}`);
  await page.close();
}

// ---- 3. Priority sub-tab, Fit/Effort placeholders, Coverage ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/acme/projects/sprint/priority", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#main table.pm-prio", { timeout: 5000 });
  const prioText = await page.locator("#main").textContent();
  check(prioText.includes("Catalog search") && !prioText.includes("No numbers on this page"),
    "sprint/priority still renders the PM priority table");

  for (const [sub, title] of [["effort", "Effort dial"]]) {
    await page.goto(url + `#/acme/projects/sprint/${sub}`, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const stub = await page.evaluate(() => ({
      hasStub: Boolean(document.querySelector("#main .stub-card")),
      mk: document.querySelector("#main .stub-card .mk")?.textContent.trim() || "",
      h2: document.querySelector("#main .stub-card h2")?.textContent.trim() || "",
    }));
    check(stub.hasStub && stub.mk === "Prototype" && stub.h2.includes(title),
      `sprint/${sub} stays Prototype placeholder (${JSON.stringify(stub)})`);
  }

  await page.goto(url + "#/all/settings/coverage", { waitUntil: "domcontentloaded" });
  await waitStable(page);
  const covRows = await page.evaluate(() => {
    const trs = [...document.querySelectorAll("#main .tbl tbody tr")];
    return trs.map(tr => tr.textContent.replace(/\s+/g, " ").trim());
  });
  const boardRow = covRows.find(r => r.includes("#/<product>/projects/sprint/board"));
  const fitRow = covRows.find(r => r.includes("#/<product>/projects/sprint/fit"));
  const effortRow = covRows.find(r => r.includes("#/<product>/projects/sprint/effort"));
  check(boardRow && boardRow.includes("built") && !boardRow.includes("Prototype"),
    `Coverage marks projects/sprint/board as built (${boardRow})`);
  check(fitRow && fitRow.includes("built") && !fitRow.includes("Prototype"),
    `Coverage marks projects/sprint/fit as built (${fitRow})`);
  check(effortRow && effortRow.includes("Prototype"),
    `Coverage marks projects/sprint/effort as Prototype (${effortRow})`);

  check(errors.length === 0, `priority/fit/effort/coverage: ${errors.join("; ")}`);
  await page.close();
}

// ---- 4. 390 px mobile: no horizontal page overflow; 5 columns scroll inside .sboard-w ----
{
  const { page, errors } = await newPage({ width: 390, height: 844 });
  for (const h of ["#/acme/projects/sprint/board", "#/all/projects/sprint/board", "#/beta/projects/sprint/board"]) {
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const box = await page.evaluate(() => {
      const w = document.querySelector("#main .sboard-w");
      return {
        pageOverflow: document.documentElement.scrollWidth - innerWidth,
        wrapScroll: w ? w.scrollWidth : 0,
        wrapClient: w ? w.clientWidth : 0,
      };
    });
    check(box.pageOverflow <= 0, `${h} at 390px: page overflow ${box.pageOverflow}px`);
    check(box.wrapScroll > box.wrapClient, `${h} at 390px: board scrolls inside .sboard-w (${box.wrapScroll} > ${box.wrapClient})`);
  }
  check(errors.length === 0, `390px sprint: ${errors.join("; ")}`);
  await page.close();
}

await browser.close();
cleanup();
console.log(`sprint browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("sprint browser test: no problems");
