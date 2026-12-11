// Playwright browser test for unit 2 "Graphs":
// - Card sparkline on build cards (scope + merged + predicted dot when !noFc, aria-label, no axes)
// - Product burn-up above cards on Projects > Cards for a single product
// - Calendar-date alignment, latest predicted finish (not pooled velocity), no-forecast count line
// - Weekly velocity bars (8 calendar weeks) under the product burn-up
// - "Everything shipped: all N units merged." state instead of a chart when all projects are finished
// - Small multiples on Projects > Cards for "all" products linking via hrefOf
// - No horizontal scroll at 390 px wide
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_graphs_browser.mjs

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

const setupScript = path.join(__dirname, "setup_graphs_browser.py");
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
console.log(`Graphs test environment ready at ${url}`);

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

// ---- 1. Single product with active + no-forecast + finished projects ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/acme/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const res = await page.evaluate(() => {
    const graphBox = document.querySelector("#main .prod-graph");
    const cardsBox = document.querySelector("#main .cards");
    const chart = graphBox?.querySelector("svg.chart:not(.vel-chart)");
    const velBars = graphBox?.querySelectorAll(".vel-wrap svg.vel-chart rect");
    const fcText = graphBox?.querySelector(".prod-fc")?.textContent.trim() || "";
    const ps = productStats("acme");
    const fast = stats(proj("acme-fast"));
    const slow = stats(proj("acme-slow"));

    const buildIds = ["acme-fast", "acme-slow", "acme-quiet", "acme-quiet-2", "acme-done"];
    const sparks = {};
    for (const id of buildIds) {
      const card = document.querySelector(`.card[data-open="${id}"]`);
      const svg = card?.querySelector("svg.spark");
      sparks[id] = {
        present: Boolean(svg),
        w: svg ? Number(svg.getAttribute("width")) : 0,
        h: svg ? Number(svg.getAttribute("height")) : 0,
        axesText: svg ? svg.querySelectorAll("text").length : -1,
        aria: svg ? svg.getAttribute("aria-label") || "" : "",
        fcDots: svg ? svg.querySelectorAll("circle.fc-dot").length : -1,
        strokes: svg ? [...svg.querySelectorAll("polyline")].map(el => el.getAttribute("stroke")) : [],
      };
    }
    const loopSpark = document.querySelectorAll('.card[data-open="acme-loop"] svg.spark').length;

    return {
      hasGraph: Boolean(graphBox),
      aboveCards: Boolean(graphBox && cardsBox && graphBox.getBoundingClientRect().top < cardsBox.getBoundingClientRect().top),
      hasChart: Boolean(chart),
      velBarCount: velBars ? velBars.length : 0,
      fcText,
      fcColor: graphBox?.querySelector(".prod-fc")?.style.color,
      psPred: ps?.predicted ? ps.predicted.getTime() : null,
      slowPred: slow.predicted ? slow.predicted.getTime() : null,
      fastPred: fast.predicted ? fast.predicted.getTime() : null,
      psNoFcCount: ps?.noFcCount,
      psStartSeries: ps?.series?.[0],
      psEndSeries: ps?.series?.at(-1),
      psSeriesLen: ps?.series?.length,
      fastSeriesLen: fast.series.length,
      total8w: ps?.weeks?.reduce((a, w) => a + w.merged, 0),
      weeks: ps?.weeks?.map(w => w.merged),
      sparks,
      loopSpark,
      slowMd: md(slow.predicted),
    };
  });

  check(res.hasGraph && res.aboveCards, "acme: product burn-up appears above project cards");
  check(res.hasChart, "acme: product burn-up SVG rendered");
  check(res.velBarCount === 8, `acme: weekly velocity has ${res.velBarCount} bars (expected 8)`);
  check(JSON.stringify(res.weeks) === "[0,0,0,0,0,3,9,9]", `acme: merges per week ${JSON.stringify(res.weeks)}, expected [0,0,0,0,0,3,9,9] (a first-day merge counts too)`);
  check(res.total8w === 21, `acme: 8w velocity bars total ${res.total8w} merged units (expected 21)`);
  check(res.psSeriesLen === res.fastSeriesLen, `acme: aligned series length ${res.psSeriesLen} matches earliest project ${res.fastSeriesLen}`);
  check(res.psStartSeries?.[0] === 10 && res.psStartSeries?.[1] === 0, `acme: day 0 aligned sum is [10,0], got ${JSON.stringify(res.psStartSeries)}`);
  check(res.psEndSeries?.[0] === 40 && res.psEndSeries?.[1] === 21, `acme: today aligned sum is [40,21] (3 of them from the project that has not started), got ${JSON.stringify(res.psEndSeries)}`);
  check(res.psPred === res.slowPred && res.psPred > res.fastPred,
    `acme: product finish (${res.psPred}) equals latest project finish (${res.slowPred}), after fast (${res.fastPred})`);
  check(res.fcText.includes(res.slowMd), `acme: forecast text "${res.fcText}" includes latest finish ${res.slowMd}`);
  check(res.fcText === `Latest project forecast ${res.slowMd}. 1 project is forecast past its due date, 2 projects have no forecast (nothing merged in 7 days), 1 not started yet.`,
    `acme: the line names the late project, the ones with no forecast and the one not started, never "on or before the due date": "${res.fcText}"`);
  check(res.fcColor === "var(--orange)", `acme: forecast line is orange when a project is late (${res.fcColor})`);
  check(res.fcText.includes("2 projects have no forecast (nothing merged in 7 days)"),
    `acme: no-forecast line "${res.fcText}" states 2 projects have no forecast`);

  for (const id of ["acme-fast", "acme-slow", "acme-quiet", "acme-quiet-2", "acme-done"]) {
    const sp = res.sparks[id];
    check(sp.present && sp.w === 120 && sp.h === 28, `${id}: sparkline 120x28 present`);
    check(sp.axesText === 0, `${id}: sparkline has no axes text (${sp.axesText})`);
    check(sp.strokes.includes("var(--fog)") && sp.strokes.includes("var(--iris)"), `${id}: sparkline uses --fog and --iris`);
    check(sp.aria.includes("Scope") && sp.aria.includes("merged") && (sp.aria.includes("forecast") || sp.aria.includes("all merged")),
      `${id}: sparkline aria-label "${sp.aria}" describes scope, merged, forecast`);
  }
  check(res.sparks["acme-fast"].fcDots === 1 && res.sparks["acme-slow"].fcDots === 1,
    "forecasted build cards show predicted finish dot");
  check(res.sparks["acme-quiet"].fcDots === 0 && res.sparks["acme-quiet-2"].fcDots === 0 && res.sparks["acme-done"].fcDots === 0,
    "no-forecast and finished build cards omit predicted finish dot");
  check(res.loopSpark === 0, "loop cards do not render a build sparkline");
  const metaOf = id => page.evaluate(i => document.querySelector(`.card[data-open="${i}"] .card-meta`)?.textContent || "", id);
  check((await metaOf("acme-quiet")).includes("no forecast"), "a card with no merge in 7 days says no forecast in words");
  check(!(await metaOf("acme-later")).includes("no forecast"), "a card that has not started does not say no forecast");

  // Drawer projectGraph remains intact
  await page.click('.card[data-open="acme-slow"]');
  await page.waitForSelector("#drawer[open] svg.chart", { timeout: 5000 });
  const drawerText = await page.locator("#drawer").textContent();
  check(drawerText.includes("Forecast at") && drawerText.includes("units/day"),
    "project drawer keeps projectGraph unchanged");

  check(errors.length === 0, `acme desktop: ${errors.join("; ")}`);
  await page.close();
}

// ---- 2. All-finished product shows "Everything shipped: all N units merged." instead of a chart ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/beta/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const beta = await page.evaluate(() => {
    const box = document.querySelector("#main .prod-graph");
    return {
      text: box ? box.textContent.replace(/\s+/g, " ").trim() : "",
      charts: box ? box.querySelectorAll("svg.chart").length : -1,
    };
  });
  check(beta.text.includes("Everything shipped: all 15 units merged."),
    `beta: expected "Everything shipped: all 15 units merged.", got "${beta.text}"`);
  check(beta.text.includes("15/15 merged, includes 2 closed"), `beta: header says the sum includes closed projects ("${beta.text}")`);
  check(beta.charts === 0, `beta: finished product shows state instead of a chart (charts=${beta.charts})`);
  check(errors.length === 0, `beta desktop: ${errors.join("; ")}`);
  await page.close();
}

// ---- 3. "all" products shows small multiples linking to each product's cards route ----
{
  const { page, errors } = await newPage({ width: 1280, height: 900 });
  await page.goto(url + "#/all/projects/cards", { waitUntil: "domcontentloaded" });
  await waitStable(page);

  const all = await page.evaluate(() => {
    const minis = [...document.querySelectorAll("#main .prod-grid a.prod-mini")];
    return minis.map(el => ({
      href: el.getAttribute("href"),
      title: el.querySelector("h2")?.textContent.trim() || "",
      fcColor: el.querySelector(".prod-fc")?.style.color,
      text: el.textContent.replace(/\s+/g, " ").trim(),
      charts: el.querySelectorAll("svg.chart").length,
      velBars: el.querySelectorAll("svg.vel-chart rect").length,
    }));
  });
  check(all.length === 5, `all: expected one small multiple per product (5), found ${all.length}`);
  const omegaMini = all.find(m => m.title === "Omega");
  check(omegaMini && omegaMini.text.includes("No open build work: 1 project closed before finishing, 1 unit merged.") && !omegaMini.text.includes("Everything shipped") && !omegaMini.text.includes("1/1"),
    `all: a product whose only project was dropped never says Everything shipped (${omegaMini?.text})`);
  const deltaMini = all.find(m => m.title === "Delta");
  check(deltaMini && deltaMini.text.includes("every project on or before its due date.") && deltaMini.fcColor === "var(--green)",
    `all: an on-track product gets the green line (${deltaMini?.text})`);
  const gammaMini = all.find(m => m.title === "Gamma");
  check(gammaMini && gammaMini.text.includes("No build projects.") && gammaMini.charts === 0,
    `all: a product with no build project still gets a tile that says so`);
  const acmeMini = all.find(m => m.title === "Acme");
  const betaMini = all.find(m => m.title === "Beta");
  check(acmeMini && acmeMini.href === "#/acme/pipeline/projects/cards", `all: Acme mini links to #/acme/pipeline/projects/cards (${acmeMini?.href})`);
  check(acmeMini && acmeMini.charts === 2 && acmeMini.velBars === 8, `all: Acme mini has burn-up + 8 velocity bars`);
  check(acmeMini && acmeMini.text.includes("2 projects have no forecast (nothing merged in 7 days)"),
    `all: Acme mini shows no-forecast count line`);
  check(betaMini && betaMini.href === "#/beta/pipeline/projects/cards", `all: Beta mini links to #/beta/pipeline/projects/cards (${betaMini?.href})`);
  check(betaMini && betaMini.text.includes("Everything shipped: all 15 units merged.") && betaMini.charts === 0,
    `all: Beta mini shows "Everything shipped: all 15 units merged." instead of a chart`);

  // Clicking a small multiple navigates to that product's cards route
  await page.click('#main .prod-grid a.prod-mini[href="#/beta/pipeline/projects/cards"]');
  await page.waitForFunction(() => location.hash === "#/beta/pipeline/projects/cards", null, { timeout: 5000 });
  check((await page.evaluate(() => location.hash)) === "#/beta/pipeline/projects/cards",
    "clicking Beta small multiple navigates to #/beta/pipeline/projects/cards");

  check(errors.length === 0, `all desktop: ${errors.join("; ")}`);
  await page.close();
}

// ---- 4. 390 px phone viewport: no horizontal scroll across all, acme, beta ----
{
  const { page, errors } = await newPage({ width: 390, height: 844 });
  for (const h of ["#/acme/projects/cards", "#/beta/projects/cards", "#/all/projects/cards"]) {
    await page.goto(url + h, { waitUntil: "domcontentloaded" });
    await waitStable(page);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    check(over <= 0, `${h} at 390px: horizontal overflow ${over}px`);
  }
  check(errors.length === 0, `390px: ${errors.join("; ")}`);
  await page.close();
}

await browser.close();
cleanup();
console.log(`graphs browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("graphs browser test: no problems");
