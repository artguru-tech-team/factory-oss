// Playwright check for the Autopilot (Automation) view.
// At 390 and 1440 px: no console/page errors, no horizontal scroll, the projects table renders,
// the toggle POSTs, the Add-project drawer refuses an empty goal, the daily caps are editable,
// and Pause all shows the banner.
// Screenshots land in docs/screenshots/autopilot-*.png.

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const { chromium } = await import(playwrightPath);

const outDir = path.resolve(repoRoot, "docs", "screenshots");
if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

const setupScript = path.join(__dirname, "setup_autopilot_browser.py");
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

try { serverInfo = await infoPromise; } catch (err) {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
}
const { url, factoryHome } = serverInfo;
console.log(`Test environment ready at ${url} (FACTORY_HOME=${factoryHome})`);

const browser = await chromium.launch();
const problems = [];
const viewResults = [];

async function runView(name, viewport, interact) {
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("console", m => {
    if (m.type() === "error" && !m.text().includes("violates the following Content Security Policy")) {
      errors.push(`console error: ${m.text()}`);
    }
  });
  page.on("pageerror", e => errors.push(`page error: ${e.message}`));

  await page.goto(url + "#/bk/agents/autopilot", { waitUntil: "networkidle" });
  await page.waitForSelector("[data-ap-add]", { timeout: 10000 });

  const hscroll = await page.evaluate(() => {
    const el = document.scrollingElement;
    return el.scrollWidth > el.clientWidth + 1;
  });
  if (hscroll) errors.push("horizontal scroll detected");

  const rows = await page.locator("tbody tr").count();
  if (rows < 2) errors.push(`expected >=2 autopilot rows, saw ${rows}`);

  // Wakeups: the first project has CI + changes-requested on and two held events; the second has no PR.
  const wk = await page.evaluate(() => {
    const first = document.querySelector("[data-ap-row]");
    return {
      onChips: [...first.querySelectorAll(".wchip.on")].map(c => c.textContent.trim()),
      held: first.querySelector(".heldb")?.textContent.trim(),
      strip: document.querySelector(".held-strip")?.textContent || "",
      noPr: document.querySelectorAll(".wchip.dis[data-tip='No PR linked yet']").length,
    };
  });
  if (!wk.onChips.some(c => c.startsWith("CI finished")) || !wk.onChips.includes("Changes requested")) errors.push(`event chips wrong: ${JSON.stringify(wk.onChips)}`);
  if (wk.held !== "2 held" || !/2 events held/.test(wk.strip)) errors.push(`held count/strip wrong: ${wk.held} / ${wk.strip}`);
  if (wk.noPr !== 3) errors.push(`expected 3 greyed chips on the project without a PR, saw ${wk.noPr}`);

  const shot = `${outDir}/autopilot-${name}.png`;
  await page.screenshot({ path: shot, fullPage: true });

  if (interact) {
    // Toggle the first project off then on; each click must POST without error.
    const tg = page.locator("[data-ap-toggle]").first();
    const before = await tg.isChecked();
    await tg.click();
    await page.waitForTimeout(400);
    const afterOff = await page.locator("[data-ap-toggle]").first().isChecked();
    if (afterOff !== !before) errors.push(`toggle did not flip (before=${before}, after=${afterOff})`);
    await page.locator("[data-ap-toggle]").first().click();
    await page.waitForTimeout(400);

    // Edit drawer: timer Off with no event is refused inline and never POSTs; an event makes it valid.
    let posts = 0;
    page.on("request", r => { if (r.method() === "POST" && r.url().includes("api/autopilot")) posts++; });
    await page.click('[data-ap-edit="ds"]');
    await page.waitForSelector("#apDrawer[open] [data-ap-ev]", { timeout: 5000 });
    await page.selectOption("#apEditEvery", "0");
    await page.uncheck('[data-ap-ev="ci"]');
    await page.uncheck('[data-ap-ev="review"]');
    await page.click("[data-ap-edit-save]");
    await page.waitForTimeout(300);
    const refused = await page.evaluate(() => {
      const e = document.getElementById("apEvErr");
      return e.style.display !== "none" && e.textContent === "Turn on the timer or at least one event.";
    });
    if (!refused || posts) errors.push(`timer off + no event was not refused inline (posts=${posts})`);
    await page.check('[data-ap-ev="merged"]');
    const preview = await page.textContent("#apPvBody");
    if (!preview.includes("#95 merged. Continue with the next step of the plan.")) errors.push(`preview wrong: ${preview}`);
    await page.screenshot({ path: `${outDir}/autopilot-${name}-edit-validation.png` });
    await page.selectOption("#apEditWorkers", "3");
    if (!(await page.textContent("#apPvBody")).includes("up to 3 workers")) errors.push("preview lacks the workers line");
    const saveReq = page.waitForRequest(r => r.method() === "POST" && r.url().includes("api/autopilot"));
    await page.click("[data-ap-edit-save]");
    const body = JSON.parse((await saveReq).postData() || "{}");
    if (body.workers !== 3) errors.push(`save did not send workers=3: ${JSON.stringify(body)}`);
    await page.waitForTimeout(500);
    const saved = await page.evaluate(() => [...document.querySelector("[data-ap-row]").querySelectorAll(".wchip")].map(c => c.textContent.trim()));
    if (saved[0] !== "Timer off" || posts !== 1) errors.push(`saved edit not shown: ${JSON.stringify(saved)} posts=${posts}`);

    // A row opens its history drawer.
    await page.click('[data-ap-row="ds"] .goal');
    await page.waitForSelector("#apDrawer[open] .hlist", { timeout: 5000 });
    const histText = await page.textContent("#apDwSlide");
    if (!histText.includes("held") || !histText.includes("CI finished on #95")) errors.push("history drawer lacks the held events");
    await page.screenshot({ path: `${outDir}/autopilot-${name}-history.png` });
    await page.click("#apDwClose");

    // Add drawer: an empty goal must be refused with the inline error.
    await page.click("[data-ap-add]");
    await page.waitForSelector("#apDrawer[open]", { timeout: 5000 });
    await page.selectOption("#apAddThread", "run1");  // without a session the drawer stops before the goal check
    await page.click("[data-ap-add-save]");
    await page.waitForTimeout(200);
    const errShown = await page.evaluate(() => {
      const e = document.getElementById("apAddGoalErr");
      return e && e.style.display !== "none" && e.textContent.includes("required");
    });
    if (!errShown) errors.push("add drawer did not refuse an empty goal");
    await page.screenshot({ path: `${outDir}/autopilot-${name}-add-validation.png` });

    // A goal draft survives a re-render; the draft pauses refresh only while the drawer is open.
    await page.fill("#apAddGoal", "draft goal text");
    await page.evaluate(() => render());
    const draftSurvived = await page.evaluate(() => {
      const dw = document.getElementById("apDrawer");
      const g = document.getElementById("apAddGoal");
      return Boolean(dw && dw.open && g && g.value === "draft goal text" && hasMsgDraft());
    });
    if (!draftSurvived) errors.push("add drawer draft did not survive a re-render");

    await page.click("[data-ap-drawer-close]");
    const refreshResumed = await page.evaluate(() => !hasMsgDraft());
    if (!refreshResumed) errors.push("auto-refresh did not resume after closing the drawer");

    // Daily caps: both banner lines, their inline editors, and the drawer's default / own max radios.
    const line = k => page.textContent(`[data-ap-capline="${k}"]`).then(t => t.replace(/\s+/g, " ").trim());
    const today = pid => page.textContent(`[data-ap-row="${pid}"] td.today`).then(t => t.replace(/\s+/g, " ").trim());
    const postBody = async act => {
      const req = page.waitForRequest(r => r.method() === "POST" && r.url().includes("api/autopilot"));
      await act();
      return JSON.parse((await req).postData() || "{}");
    };
    const stored = () => JSON.parse(fs.readFileSync(path.join(factoryHome, "autopilot.json"), "utf8"));
    const expect = (ok, msg) => { if (!ok) errors.push(msg); };

    expect((await line("cap")).includes("Max 12 nudges per day across projects (today 0/12)"), `cap line: ${await line("cap")}`);
    expect((await line("def")).includes("Default max per project: 4 nudges per day (1 of 2 projects use it"), `default line: ${await line("def")}`);
    expect((await today("ds")).includes("0/4") && (await today("ds")).includes("own max"), `ds chip: ${await today("ds")}`);
    expect((await today("rel")).includes("0/4") && (await today("rel")).includes("default"), `rel chip: ${await today("rel")}`);

    posts = 0;
    await page.click('[data-ap-cap="def"]');
    expect((await line("def")).includes("Changes 1 project that uses the default; 1 with its own max keeps it."), `hint: ${await line("def")}`);
    await page.fill("#apCapIn", "1001");
    expect((await page.textContent("#apCapNote")) === "", "1001 still shows a hint");
    for (const bad of ["0", "1001"]) {
      await page.fill("#apCapIn", bad);
      await page.click("[data-ap-cap-save]");
      expect((await line("def")).includes("Whole number from 1 to 1000.") && posts === 0, `${bad} was not refused: ${await line("def")} posts=${posts}`);
    }

    // The draft and the focus survive a background redraw, and the editor holds the auto reload.
    await page.fill("#apCapIn", "6");
    const kept = await page.evaluate(() => {
      renderPreservingDraft();
      return document.activeElement?.id === "apCapIn" && document.activeElement.value === "6" && !quiet();
    });
    expect(kept, "cap editor lost its draft or focus on a redraw");

    // A server error stays inline with Retry.
    const before500 = errors.length;
    await page.route("**/api/autopilot*", r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"disk full"}' }));
    await page.press("#apCapIn", "Enter");
    await page.waitForSelector(".caperr");
    expect((await line("def")).includes("Not saved: disk full Retry"), `server error line: ${await line("def")}`);
    await page.screenshot({ path: `${outDir}/autopilot-${name}-default-error.png` });
    await page.unroute("**/api/autopilot*");
    errors.splice(before500, errors.length - before500, ...errors.slice(before500).filter(e => !e.includes("500")));

    const defBody = await postBody(() => page.click(".caperr [data-ap-cap-save]"));
    expect(defBody.action === "default" && defBody.value === 6, `default POST: ${JSON.stringify(defBody)}`);
    await page.waitForSelector(".capok");
    expect(stored().default_max_per_day === 6, "default not written");
    expect((await today("rel")).includes("0/6") && (await today("ds")).includes("0/4"), `chips after default: ${await today("rel")} / ${await today("ds")}`);
    await page.waitForSelector(".capok", { state: "detached", timeout: 4000 });

    await page.click('[data-ap-cap="cap"]');
    await page.fill("#apCapIn", "20");
    const capBody = await postBody(() => page.click("[data-ap-cap-save]"));
    expect(capBody.action === "cap" && capBody.value === 20, `cap POST: ${JSON.stringify(capBody)}`);
    await page.waitForSelector(".capok");
    expect((await line("cap")).includes("(today 0/20)") && stored().daily_cap === 20, `cap not saved: ${await line("cap")}`);

    await page.click('[data-ap-edit="rel"]');
    await page.waitForSelector("#apDrawer[open] #apMaxDef");
    expect(await page.isChecked("#apMaxDef") && await page.isDisabled("#apMaxN"), "default radio should start checked with the input disabled");
    expect((await page.textContent("#apDwSlide")).includes("Use the default (6 per day)"), "default radio label wrong");
    expect((await page.textContent("#apDwSlide")).includes("factory autopilot set rel --max-per-day N"), "drawer hint lacks the CLI command");
    await page.check("#apMaxOwn");
    expect(await page.isEnabled("#apMaxN"), "own max input stayed disabled");
    await page.fill("#apMaxN", "2.5");
    posts = 0;
    await page.click("[data-ap-edit-save]");
    expect(await page.isVisible("#apMaxErr") && posts === 0, `2.5 was not refused (posts=${posts})`);
    await page.fill("#apMaxN", "3");
    const ownBody = await postBody(() => page.click("[data-ap-edit-save]"));
    expect(ownBody.max_per_day === 3, `own max POST: ${JSON.stringify(ownBody)}`);
    await page.waitForSelector("#apDrawer", { state: "hidden" });
    expect((await today("rel")).includes("0/3") && (await today("rel")).includes("own max"), `rel own max: ${await today("rel")}`);
    expect(stored().projects.rel.max_per_day === 3, "own max not written");

    await page.click('[data-ap-edit="rel"]');
    await page.waitForSelector("#apDrawer[open] #apMaxDef");
    await page.check("#apMaxDef");
    expect(await page.isDisabled("#apMaxN"), "input should disable again");
    const clearBody = await postBody(() => page.click("[data-ap-edit-save]"));
    expect(clearBody.max_per_day === null, `clear POST: ${JSON.stringify(clearBody)}`);
    await page.waitForSelector("#apDrawer", { state: "hidden" });
    expect((await today("rel")).includes("0/6") && (await today("rel")).includes("default"), `rel back to default: ${await today("rel")}`);
    expect(!("max_per_day" in stored().projects.rel), "own max not cleared");

    // A capped project with no held events still says why, for its own max and for the global cap.
    for (const [why, used, cap, text] of [
      ["own", 6, 20, "This project used all 6 of its wakes today. Raise its max with Edit or raise the default on the page, or wait until tomorrow."],
      ["global", 1, 1, "All projects together used the global cap of 1. Raise it from the explainer on the page, or wait until tomorrow."],
    ]) {
      await page.evaluate(([used, cap]) => {
        DATA.autopilot.projects.find(p => p.project === "rel").nudged_today = used;
        DATA.autopilot.daily_cap = cap;
        render();
      }, [used, cap]);
      await page.click('[data-ap-row="rel"] .goal');
      await page.waitForSelector("#apDrawer[open] .hcallout", { timeout: 5000 });
      const callout = (await page.textContent("#apDwSlide .hcallout")).replace(/\s+/g, " ").trim();
      expect(callout === `Daily cap reached ${text}`, `${why} callout: ${callout}`);
      const warn = await page.locator("#apDwSlide .hstat.warn .l").allTextContents();
      expect(JSON.stringify(warn) === JSON.stringify([why === "own" ? "wakes today" : "all projects"]), `${why} warn stats: ${warn}`);
      await page.screenshot({ path: `${outDir}/autopilot-${name}-capped-${why}.png` });
      await page.click("#apDwClose");
    }

    // Pause all: the banner with a single Resume must appear, "All automations paused at HH:MM".
    await page.click("[data-ap-pause]");
    await page.waitForTimeout(400);
    const paused = await page.evaluate(() => {
      const b = document.querySelector(".banner.stop");
      const oneResume = document.querySelectorAll("[data-ap-resume]").length === 1;
      return Boolean(b) && /All automations paused at \d\d:\d\d/.test(b.textContent) && oneResume;
    });
    if (!paused) errors.push("pause banner wording/Resume did not match");
    await page.screenshot({ path: `${outDir}/autopilot-${name}-paused.png` });
  }

  viewResults.push({ view: name, viewport: `${viewport.width}x${viewport.height}`, errors, screenshot: shot });
  if (errors.length) problems.push(...errors.map(e => `[${name}] ${e}`));
  else console.log(`[PASS] ${name} (${viewport.width}x${viewport.height})`);
  await page.close();
}

try {
  await runView("1440", { width: 1440, height: 900 }, true);
  await runView("390", { width: 390, height: 844 }, false);

  console.log("\n===== Autopilot browser summary =====");
  for (const r of viewResults) {
    console.log(`- ${r.view} (${r.viewport}): ${r.errors.length ? "FAIL" : "PASS"} · ${r.screenshot}`);
  }
  if (problems.length) {
    console.error(`\nFailed with ${problems.length} problem(s):\n` + problems.join("\n"));
    process.exit(1);
  }
  console.log("\nAutopilot browser checks PASSED.");
} finally {
  await browser.close();
  cleanup();
}
