// Playwright browser check for Agents > Control:
// - Live strip, why-empty reasons, agent rows, factory controls, fill queue
// - States: busy day, empty office with reasons, stalled agent, account out of quota, dispatcher offline, error
// - Actions: Stop (with confirm), Relaunch picker (refuses out-of-quota/unverified/free-private; works past cap),
//   Message (inline steer), Pause/Resume autopilot, Pause all (with confirm) then Resume all,
//   Busy target & Daily cap steppers, queue move (up/down), queue skip/restore, Send & Fill now
// - Sequence guard drops stale GET responses after POST
// - 1280px and 390px viewports with no horizontal scroll and 0 console/page errors
//
// Usage: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_control_browser.mjs

import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_control_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => {
    buf += c.toString();
    if (buf.includes("\n")) resolve(JSON.parse(buf.split("\n")[0]));
  });
  proc.on("exit", code => reject(new Error(`setup exited ${code}`)));
});

const browser = await chromium.launch({ args: ["--no-sandbox"], executablePath: process.env.CHROMIUM || undefined });
const problems = [];
let checks = 0;
const check = (ok, msg) => { checks++; if (!ok) problems.push(msg); };
const shotsDir = process.env.SHOTS_DIR || "";
if (shotsDir && !fs.existsSync(shotsDir)) fs.mkdirSync(shotsDir, { recursive: true });

try {
  // ---- 1. 1280px & 390px layout, states, and responsive check ----
  for (const viewport of [{ width: 1280, height: 900 }, { width: 390, height: 844 }]) {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("console", m => {
      if (m.type() === "error" && !m.text().includes("Content Security Policy")) errors.push(m.text());
    });
    page.on("pageerror", e => errors.push(e.message));

    await page.goto(info.url + "#/all/agents/control", { waitUntil: "networkidle" });
    await page.waitForSelector("[data-ctrl-agent]");
    const w = viewport.width;
    const text = () => page.locator("#main").innerText();

    // Live strip & busy/stalled/quota/waiting/idle counts
    let t = await text();
    check(t.includes("Live office status") && t.includes("1\nof 6") || /1\s*of 6/.test(t), `${w}: live strip working of target`);
    check(t.includes("Waiting on you") && t.includes("Stalled (2h+)") && t.includes("Idle"), `${w}: live strip tiles present`);
    check(t.includes("Why 5 free slots are empty"), `${w}: why-empty header shown`);
    check(t.includes("p-wait") && t.includes("d45") && t.includes("oss has used its monthly budget"), `${w}: why-empty reasons shown`);

    // Quota warning banner & stalled/quota agent rows
    check(t.includes("Account quota constraints active") && t.includes("Worker-2"), `${w}: quota warning banner`);
    const stalledRow = page.locator('[data-ctrl-agent="t-stalled"]');
    check(await stalledRow.evaluate(el => el.classList.contains("row-stalled")), `${w}: stalled row class`);
    const stalledTxt = await stalledRow.innerText();
    check(stalledTxt.includes("Stalled") && stalledTxt.includes("2h+ silent") && stalledTxt.includes("Relaunch on Worker-1"), `${w}: stalled row details & recommendation`);

    const quotaRow = page.locator('[data-ctrl-agent="t-quota"]');
    check(await quotaRow.evaluate(el => el.classList.contains("row-quota")), `${w}: quota row class`);
    const quotaTxt = await quotaRow.innerText();
    check(quotaTxt.includes("Quota blocked") && quotaTxt.includes("Relaunch on Worker-1"), `${w}: quota row details & recommendation`);

    // Budget block: banner, queue row and agent row, where the level block shows
    const budgetMsg = "oss has used its monthly budget";
    await page.waitForSelector("[data-ctrl-budget-banner]");
    check((await page.locator("[data-ctrl-budget-banner]").innerText()).includes(budgetMsg), `${w}: budget banner`);
    check((await page.locator('[data-ctrl-lvl-block="queue"]').allInnerTexts()).some(x => x.includes(budgetMsg)), `${w}: queue row budget block`);
    check(await page.locator('[data-ctrl-agent="t-idle"] [data-ctrl-lvl-block]').count() === 1, `${w}: agent row shows the budget block once`);

    // PR links & Open in T3
    check(await page.locator('[data-ctrl-agent="t-run"] a.badge.ctrl-pr').getAttribute("href") === "https://github.com/acme/app/pull/142", `${w}: PR link`);
    check(await page.locator('[data-ctrl-agent="t-run"] a.t3b').count() === 1, `${w}: Open in T3 link`);

    // Filter pills
    await page.locator('[data-ctrl-filter="stalled"]').click();
    check(await page.locator("[data-ctrl-agent]").count() === 1, `${w}: stalled filter shows 1 row`);
    await page.locator('[data-ctrl-filter="all"]').click();
    check(await page.locator("[data-ctrl-agent]").count() === 5, `${w}: all filter shows 5 rows`);

    // Clear focus/hover tooltip before taking clean screenshot
    await page.keyboard.press("Escape");
    await page.mouse.move(0, 0);
    await page.evaluate(() => document.activeElement?.blur?.());
    await page.locator("[data-ctrl-budget-banner]").evaluate(el => el.scrollIntoView({ block: "center" }));
    await page.waitForTimeout(80);
    if (shotsDir) {
      await page.screenshot({ path: path.join(shotsDir, `control-build-${w}.png`), fullPage: false });
    }

    // Horizontal scroll check
    const noOverflow = await page.evaluate(() => document.scrollingElement.scrollWidth <= document.scrollingElement.clientWidth + 1);
    check(noOverflow, `${w}: no horizontal page scroll`);

    // Simulated states: busy day (0 free slots), empty office, dispatcher offline, error, loading skeleton
    await page.evaluate(() => {
      window._ctrlOrig = JSON.parse(JSON.stringify(DATA.control));
      // Busy day (full 2 of 2)
      DATA.control.busyTarget = 2;
      DATA.control.counts = { working: 2, busyTarget: 2, waiting: 1, stalled: 0, idle: 1, quota: 0, freeSlots: 0 };
      DATA.control.emptyReasons = [];
      DATA.control.agents = DATA.control.agents.slice(0, 2).map(a => ({ ...a, state: "running" }));
      render();
    });
    t = await text();
    check(!(await page.locator(".ctrl-slot-reasons").count()) && /2\s*of 2/.test(t), `${w}: busy day hides why-empty when full`);

    // Empty office with reasons
    await page.evaluate(() => {
      DATA.control = JSON.parse(JSON.stringify(window._ctrlOrig));
      DATA.control.counts = { working: 0, busyTarget: 6, waiting: 1, stalled: 1, idle: 1, quota: 1, freeSlots: 6 };
      DATA.control.agents = DATA.control.agents.filter(a => a.state !== "running");
      DATA.control.emptyReasons = [
        { project: "p-wait", kind: "waiting_owner", why: "waiting on owner item d45" },
        { project: "no planned work", kind: "no_planned_work", why: "no planned work: 1 project with no plan" },
      ];
      render();
    });
    t = await text();
    check(/0\s*of 6/.test(t) && t.includes("Why 6 free slots are empty") && t.includes("waiting on owner item d45"), `${w}: empty office with reasons`);

    // Dispatcher offline: banner with fix + actions disabled
    await page.evaluate(() => {
      DATA.control = JSON.parse(JSON.stringify(window._ctrlOrig));
      DATA.control.dispatcherOnline = false;
      render();
    });
    t = await text();
    check(t.includes("Dispatcher offline") && t.includes("factory config set assign.dispatcher"), `${w}: dispatcher offline banner with fix`);
    check(await page.locator('[data-ctrl-act="stop"]').first().isDisabled(), `${w}: Stop disabled when dispatcher offline`);
    check(await page.locator('[data-ctrl-act="fill-now"]').isDisabled(), `${w}: Fill now disabled when dispatcher offline`);
    check(await page.locator('[data-ctrl-act="open-relaunch"]').first().isDisabled(), `${w}: Relaunch disabled when dispatcher offline`);
    check(await page.locator('[data-ctrl-act="toggle-steer"]').first().isDisabled(), `${w}: Message disabled when dispatcher offline`);

    // Error state: banner + Retry + actions disabled
    await page.evaluate(() => {
      DATA.control = JSON.parse(JSON.stringify(window._ctrlOrig));
      DATA.control.error = "SQLITE_BUSY: database is locked";
      render();
    });
    t = await text();
    check(t.includes("Could not read T3 sessions") && t.includes("SQLITE_BUSY"), `${w}: error state banner`);
    check(await page.locator('[data-ctrl-act="retry"]').isVisible(), `${w}: Retry button on error state`);
    check(await page.locator('[data-ctrl-act="toggle-pause-all"]').isDisabled(), `${w}: controls disabled on error state`);

    // Level-blocked state: shows short why-blocked text in banner, empty reasons, agent row, and queue row
    await page.evaluate(() => {
      DATA.control = JSON.parse(JSON.stringify(window._ctrlOrig));
      DATA.control.levels = { "send-agent": "ask", "relaunch-agent": "off", "prototype-ask": "allowed" };
      DATA.control.emptyReasons = [
        { project: "p-q1", kind: "level_blocked", action: "send-agent", level: "ask", why: "send-agent is Ask first" },
      ];
      if (DATA.control.agents.length) {
        DATA.control.agents[0].relaunchBlocked = "relaunch-agent is Off";
        DATA.control.agents[0].messageBlocked = "send-agent is Ask first";
      }
      if (DATA.control.queue.length) {
        DATA.control.queue[0].next = false;
        DATA.control.queue[0].levelBlocked = "send-agent is Ask first";
      }
      render();
    });
    t = await text();
    check(await page.locator("[data-ctrl-levels-banner]").isVisible(), `${w}: levels banner shown when blocked`);
    check(t.includes("Send an agent: Ask first") && t.includes("Relaunch a stalled agent: Off"), `${w}: levels banner names blocked levels`);
    check(t.includes("send-agent is Ask first") && t.includes("relaunch-agent is Off"), `${w}: row/queue/reason level-block text shown`);
    const noOverflowLvl = await page.evaluate(() => document.scrollingElement.scrollWidth <= document.scrollingElement.clientWidth + 1);
    check(noOverflowLvl, `${w}: no horizontal scroll with level-block notices`);

    if (shotsDir && w === 1280) {
      await page.evaluate(() => { DATA.control = JSON.parse(JSON.stringify(window._ctrlOrig)); render(); });
      await page.screenshot({ path: path.join(shotsDir, "control-build-full.png"), fullPage: true });
    }

    check(errors.length === 0, `${w}: console/page errors: ${errors.join("; ")}`);
    await page.close();
  }

  // ---- 2. Interactive actions end-to-end against serve.Handler (1280px) ----
  {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const errors = [];
    page.on("console", m => {
      if (m.type() === "error" && !m.text().includes("Content Security Policy")) errors.push(m.text());
    });
    page.on("pageerror", e => errors.push(e.message));

    const postBodies = [];
    page.on("request", req => {
      if (req.url().includes("/api/control") && req.method() === "POST") {
        try { postBodies.push(JSON.parse(req.postData() || "{}")); } catch (_) {}
      }
    });

    await page.goto(info.url + "#/all/agents/control", { waitUntil: "networkidle" });
    await page.waitForSelector("[data-ctrl-agent]");

    // 2a. Stop with confirm: dismiss does nothing; accept sends POST with by="owner" and pauses autopilot
    let stopPosted = false;
    page.once("dialog", d => d.dismiss());
    await page.locator('[data-ctrl-agent="t-run"] [data-ctrl-act="stop"]').click();
    await page.waitForTimeout(100);
    check(postBodies.length === 0, "dismissing Stop confirm sends no POST");

    page.once("dialog", d => d.accept());
    const stopResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-agent="t-run"] [data-ctrl-act="stop"]').click();
    const sr = await stopResp;
    stopPosted = sr.status() === 200;
    check(stopPosted, `Stop POST returned 200 (got ${sr.status()})`);
    check(postBodies.at(-1)?.action === "stop" && postBodies.at(-1)?.by === "owner", "Stop POST includes by='owner'");
    await page.waitForTimeout(200);
    const runTextAfterStop = await page.locator('[data-ctrl-agent="t-run"]').innerText();
    check(runTextAfterStop.includes("Autopilot paused"), "Stop pauses autopilot on project");

    // Resume autopilot (owner-only action) & verify persistence across reload
    const resumeApResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-agent="t-run"] [data-ctrl-act="toggle-proj-ap"]').click();
    check((await resumeApResp).status() === 200 && postBodies.at(-1)?.action === "resume-autopilot" && postBodies.at(-1)?.by === "owner",
      "Resume autopilot sends resume-autopilot with by='owner'");
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector('[data-ctrl-agent="t-run"]');
    check(!(await page.locator('[data-ctrl-agent="t-run"]').innerText()).includes("Autopilot paused"), "Resume autopilot persists across reload");

    // Pause autopilot is disabled for a project that is not on autopilot (the server would 404)
    const apWait = page.locator('[data-ctrl-agent="t-wait"] [data-ctrl-act="toggle-proj-ap"]');
    check(await apWait.isDisabled() && (await apWait.getAttribute("data-tip") || "").includes("not on autopilot"),
      "Pause autopilot disabled with a reason for a project not on autopilot");

    // 2b. Relaunch picker: refuses out-of-quota (worker-2), unverified (worker-3), and free-for-private (opencode-free);
    // allows eligible (claude-1) even when daily cap is exhausted (owner relaunch past cap!)
    await page.evaluate(() => { DATA.control.usedToday = DATA.control.dailyCap; render(); });
    await page.locator('[data-ctrl-agent="t-stalled"] [data-ctrl-act="open-relaunch"]').click();
    await page.waitForSelector("#ctrlRelaunchDlg[open]");
    const w2Btn = page.locator('#ctrlRelaunchDlg [data-acct="worker-2"]');
    const w3Btn = page.locator('#ctrlRelaunchDlg [data-acct="worker-3"]');
    const freeBtn = page.locator('#ctrlRelaunchDlg [data-acct="opencode-free"]');
    check(await w2Btn.isDisabled() && (await w2Btn.innerText()).includes("Out of quota"), "Relaunch picker disables out-of-quota account with reason");
    check(await w3Btn.isDisabled() && (await w3Btn.innerText()).includes("not checked for over 6 hours"), "Relaunch picker disables unverified account with reason");
    check(await freeBtn.isDisabled() && (await freeBtn.innerText()).includes("Private repository"), "Relaunch picker disables free tier for private repo");
    check((await page.locator("#ctrlRelaunchDlg").innerText()).includes("bypasses the daily cap"), "Relaunch modal notes owner bypasses daily cap");

    await page.locator('#ctrlRelaunchDlg [data-acct="claude-1"]').click();
    // a failed relaunch shows its error inside the modal: a toast would sit under the dialog's top layer
    await page.route("**/api/control*", r => r.request().method() === "POST"
      ? r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "injected relaunch failure" }) })
      : r.continue());
    const errsBefore = errors.length;
    await page.locator('#ctrlRelaunchDlg [data-ctrl-act="confirm-relaunch"]').click();
    await page.waitForSelector("#ctrlRelaunchDlg [data-ctrl-relaunch-err]");
    errors.splice(errsBefore);  // the injected 500's own console line
    check((await page.locator("#ctrlRelaunchDlg [data-ctrl-relaunch-err]").innerText()).includes("injected relaunch failure"),
      "failed relaunch shows its error inside the open modal");
    await page.locator('#ctrlRelaunchDlg [data-acct="worker-1"]').click();
    check(await page.locator("#ctrlRelaunchDlg [data-ctrl-relaunch-err]").count() === 0,
      "picking another account clears the relaunch error");
    await page.locator('#ctrlRelaunchDlg [data-acct="claude-1"]').click();
    await page.unroute("**/api/control*");
    const relaunchResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('#ctrlRelaunchDlg [data-ctrl-act="confirm-relaunch"]').click();
    check((await relaunchResp).status() === 200, "Relaunch POST returned 200");
    check(postBodies.at(-1)?.action === "relaunch" && postBodies.at(-1)?.account === "claude-1" && postBodies.at(-1)?.by === "owner",
      "Relaunch POST sends account='claude-1' and by='owner'");
    await page.waitForFunction(() => !document.getElementById("ctrlRelaunchDlg")?.open);

    // 2c. Message (inline steer)
    await page.locator('[data-ctrl-agent="t-wait"] [data-ctrl-act="toggle-steer"]').click();
    await page.waitForSelector("#ctrlSteerInput-t-wait");
    await page.locator('[data-ctrl-steer-row="t-wait"] [data-ctrl-act="fill-steer"]').first().click();
    const msgResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-steer-row="t-wait"] [data-ctrl-act="send-steer"]').click();
    check((await msgResp).status() === 200, "Message POST returned 200");
    check(postBodies.at(-1)?.action === "message" && postBodies.at(-1)?.thread === "t-wait" && postBodies.at(-1)?.by === "owner",
      "Message POST sends thread, text, by='owner'");
    await page.waitForFunction(() => !document.getElementById("ctrlSteerInput-t-wait"));

    // 2d. Pause all (with confirm) then Resume all, persisting across reload
    const beforePauseCount = postBodies.length;
    page.once("dialog", d => d.dismiss());
    await page.locator('[data-ctrl-act="toggle-pause-all"]').click();
    await page.waitForTimeout(100);
    check(postBodies.length === beforePauseCount, "dismissing Pause all confirm sends no POST");

    page.once("dialog", d => d.accept());
    const pauseAllResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-act="toggle-pause-all"]').click();
    check((await pauseAllResp).status() === 200 && postBodies.at(-1)?.action === "pause-all", "Pause all POST returned 200");
    await page.waitForFunction(() => document.querySelector("#main")?.innerText.includes("All factory agents paused"));
    check(await page.locator('[data-ctrl-act="fill-now"]').isDisabled(), "Fill now disabled while paused all");

    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("[data-ctrl-agent]");
    check((await page.locator("#main").innerText()).includes("All factory agents paused"), "Pause all persists across reload");

    const resumeAllResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('.ctrl-wrap .banner [data-ctrl-act="toggle-pause-all"]').click();
    check((await resumeAllResp).status() === 200 && postBodies.at(-1)?.action === "resume-all" && postBodies.at(-1)?.by === "owner",
      "Resume all POST returned 200 with by='owner'");
    await page.waitForFunction(() => !document.querySelector("#main")?.innerText.includes("All factory agents paused"));

    // 2e. Busy target stepper
    const busyResp = page.waitForResponse(r => r.url().includes("/api/pm") && r.request().method() === "POST");
    await page.locator('[data-ctrl-act="busy-inc"]').click();
    check((await busyResp).status() === 200, "Busy target stepper POST /api/pm returned 200");
    await page.waitForFunction(() => document.getElementById("ctrlBusyTargetVal")?.textContent === "7");

    // 2f. Queue move (down/up) and Skip/Restore, persisting across reload
    const firstQBefore = await page.locator("[data-ctrl-q]").first().getAttribute("data-ctrl-q");
    const qMoveResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator("[data-ctrl-q]").first().locator('[data-ctrl-act="q-down"]').click();
    check((await qMoveResp).status() === 200 && postBodies.at(-1)?.action === "queue-move" && postBodies.at(-1)?.to === 2,
      "Queue move down POST returned 200");
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("[data-ctrl-q]");
    const firstQAfter = await page.locator("[data-ctrl-q]").first().getAttribute("data-ctrl-q");
    check(firstQAfter !== firstQBefore, `Queue order persisted across reload (${firstQBefore} -> ${firstQAfter})`);

    // Skip then Restore
    const targetQ = page.locator(`[data-ctrl-q="${firstQBefore}"]`);
    const qSkipResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await targetQ.locator('[data-ctrl-act="q-skip"]').click();
    check((await qSkipResp).status() === 200 && postBodies.at(-1)?.action === "queue-skip" && postBodies.at(-1)?.skipped === true,
      "Queue skip POST returned 200");
    await page.waitForFunction(k => document.querySelector(`[data-ctrl-q="${k}"]`)?.classList.contains("skipped"), firstQBefore);

    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(`[data-ctrl-q="${firstQBefore}"]`);
    check(await page.locator(`[data-ctrl-q="${firstQBefore}"]`).evaluate(el => el.classList.contains("skipped")), "Queue skip persisted across reload");
    check((await page.locator(`[data-ctrl-q="${firstQBefore}"] [data-ctrl-act="q-skip"]`).innerText()).trim() === "Restore", "Skipped row shows Restore");

    const qRestoreResp = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator(`[data-ctrl-q="${firstQBefore}"] [data-ctrl-act="q-skip"]`).click();
    check((await qRestoreResp).status() === 200 && postBodies.at(-1)?.skipped === false && postBodies.at(-1)?.by === "owner",
      "Queue restore POST returned 200 with skipped=false and by='owner'");
    await page.waitForFunction(k => !document.querySelector(`[data-ctrl-q="${k}"]`)?.classList.contains("skipped"), firstQBefore);

    // 2g. Sequence guard: slow in-flight GET must not overwrite newer POST state
    let releaseStaleGet;
    const staleGate = new Promise(r => { releaseStaleGet = r; });
    let gatedOnce = false;
    await page.route("**/api/control*", async route => {
      if (route.request().method() === "GET" && !gatedOnce) {
        gatedOnce = true;
        await staleGate;
        const resp = await route.fetch();
        const body = await resp.json();
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...body, pausedAll: false }) });
        return;
      }
      await route.continue();
    });
    await page.evaluate(() => { loadControlFromServer(); });
    page.once("dialog", d => d.accept());
    const postRace = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-act="toggle-pause-all"]').click();
    check((await postRace).status() === 200, "POST succeeds while GET is in flight");
    const staleDone = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "GET");
    releaseStaleGet();
    await (await staleDone).finished();  // the stale GET re-reads the server: no fixed sleep covers that
    await page.waitForTimeout(150);
    check((await page.locator("#main").innerText()).includes("All factory agents paused"), "stale in-flight GET did not overwrite Pause all");
    await page.unroute("**/api/control*");

    // Resume all back so Fill now can run
    const resumeRace = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('.ctrl-wrap .banner [data-ctrl-act="toggle-pause-all"]').click();
    await resumeRace;

    // 2h. Queue Send (single item) + Fill now
    const sendWait = page.waitForResponse(r => r.url().includes("/api/pm") && r.request().method() === "POST");
    await page.locator("[data-ctrl-q]").first().locator('[data-ctrl-act="q-send-one"]').click();
    check((await sendWait).status() === 200, "Queue single Send POST returned 200");
    await page.waitForTimeout(250);

    const fillWait = page.waitForResponse(r => r.url().includes("/api/control") && r.request().method() === "POST");
    await page.locator('[data-ctrl-act="fill-now"]').click();
    const fillRes = await fillWait;
    check(fillRes.status() === 200 && postBodies.at(-1)?.action === "fill-now", "Fill now POST returned 200");
    const warning = (await fillRes.json()).warning;
    if (warning) {
      await page.waitForSelector("#toast.toast-warn");
      check((await page.locator("#toast").innerText()).includes("monthly budget"), "Fill now toast shows the budget warning");
    }
    // an owner message over the cap goes through and says so
    await page.locator('[data-ctrl-agent="t-idle"] [data-ctrl-act="toggle-steer"]').first().click();
    await page.locator('[data-ctrl-steer-input="t-idle"]').fill("Wrap up and open a draft PR");
    await page.locator('[data-ctrl-act="send-steer"]').click();
    await page.waitForSelector("#toast.toast-warn");
    check((await page.locator("#toast").innerText()).includes("oss has used its monthly budget"), "owner message toast shows the budget warning");

    check(errors.length === 0, `interactive flow console/page errors: ${errors.join("; ")}`);
    await page.close();
  }
  // ---- 3. Round 3 review: hidden draft, over-budget account, Stop wording, stopped and relaunched rows, nits ----
  {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    // T3 shows t-run interrupted, as after the dispatcher obeyed the Stop above
    execFileSync("python3", ["-c",
      "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute(\"update orchestration_v2_projection_runs set status='interrupted' where thread_id='t-run'\"); c.commit()",
      path.join(info.factoryHome, "statev2.sqlite")]);
    await page.goto(info.url + "#/all/agents/control", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-ctrl-agent="t-run"]');
    const row = id => page.locator(`[data-ctrl-agent="${id}"]`);

    const stopped = await row("t-run").innerText();
    check(stopped.includes("Stopped by you"), "a stopped thread says Stopped by you");
    check(await row("t-run").locator('[data-ctrl-act="open-relaunch"]').isEnabled() && await row("t-run").locator('[data-ctrl-act="quick-relaunch"]').count() === 1,
      "a stopped thread offers Relaunch");
    check((await row("t-stalled").innerText()).includes("Relaunch asked") && await row("t-stalled").locator('[data-ctrl-act="open-relaunch"]').isDisabled(),
      "a relaunched thread says so and takes no second relaunch");

    let asked = "";
    page.once("dialog", d => { asked = d.message(); d.dismiss(); });
    await row("t-wait").locator('[data-ctrl-act="stop"]').click();
    check(asked.includes("Stop p-wait (") && asked.includes('task "Next unit on p-wait"') && asked.includes("Open PRs stay open.") && !asked.includes("Autopilot"),
      `Stop confirmation names the agent and promises no autopilot pause: ${asked}`);
    await page.evaluate(() => { DATA.control.agents.find(a => a.id === "t-wait").stopPauses = ["p-wait"]; render(); });
    page.once("dialog", d => { asked = d.message(); d.dismiss(); });
    await row("t-wait").locator('[data-ctrl-act="stop"]').click();
    check(asked.includes("Autopilot for p-wait is paused too.") && asked.endsWith("p-wait gets no new agent for 24 hours, unless you press Relaunch."), `Stop confirmation says when autopilot is paused: ${asked}`);

    // an over-budget account: said, never recommended, still pickable; Enter keeps focus on it
    await page.evaluate(() => {
      for (const a of DATA.control.accounts) if (a.id === "claude-1") { a.budgetWhy = "Over its monthly budget"; a.left = 99; }
      DATA.control.agents.find(a => a.id === "t-quota").recommendedAccountId = "claude-1";
      render();
    });
    await row("t-quota").locator('[data-ctrl-act="open-relaunch"]').click();
    const over = page.locator('#ctrlRelaunchDlg [data-acct="claude-1"]');
    const overText = await over.innerText();
    check(overText.includes("Over its monthly budget. You can still pick it.") && !overText.includes("Recommended") && await over.isEnabled(),
      `over-budget account says so, is not recommended, stays pickable: ${overText}`);
    await over.focus();
    await page.keyboard.press("Enter");
    check(await page.evaluate(() => document.activeElement?.dataset?.acct) === "claude-1", "focus stays on the picked account");
    await page.locator('#ctrlRelaunchDlg [data-ctrl-act="close-modal"]').first().click();

    // a half-written message holds the reload even when a filter or another tab hides it
    await row("t-wait").locator('[data-ctrl-act="toggle-steer"]').first().click();
    await page.locator('[data-ctrl-steer-input="t-wait"]').fill("half written");
    check(await page.evaluate(() => hasMsgDraft()), "open draft holds the reload");
    await page.locator('[data-ctrl-filter="done"]').click();
    check(await page.locator('[data-ctrl-steer-input="t-wait"]').count() === 0 && await page.evaluate(() => hasMsgDraft()), "a draft the filter hid still holds the reload");
    await page.evaluate(() => { location.hash = "#/all/agents/sessions"; });
    await page.waitForTimeout(150);
    check(await page.evaluate(() => hasMsgDraft()), "a draft left on another tab still holds the reload");
    check(await page.evaluate(() => { const was = ctrlOpenSteerId; ctrlOpenSteerId = "another-row"; const held = hasMsgDraft(); ctrlOpenSteerId = was; return held; }),
      "a draft still holds the reload when the box of another row is open");
    await page.evaluate(() => { location.hash = "#/all/agents/control"; ctrlFilter = "all"; ctrlOpenSteerId = null; ctrlSteerDrafts = {}; });
    await page.waitForSelector("[data-ctrl-agent]");

    const cut = await page.locator(".ctrl-stat-sub").evaluateAll(els => els.filter(e => e.scrollWidth > e.clientWidth).map(e => e.textContent));
    check(cut.length === 0, `390: tile subtitles are whole: ${cut.join("; ")}`);
    await page.evaluate(() => { DATA.control.emptyReasons = []; DATA.control.counts.freeSlots = 2; DATA.control.pausedAll = true; render(); });
    check((await page.locator("#main").innerText()).includes("Fill now is off: Resume all automation first."), "empty-slot fallback does not ask for a disabled button");
    check((await page.evaluate(() => ctrlErrText({ name: "TimeoutError", message: "signal timed out" }, "x"))).startsWith("No answer after 15 s."), "a timeout says what to do");
    check(errors.length === 0, `round 3 page errors: ${errors.join("; ")}`);
    await page.close();
  }
} finally {
  await browser.close().catch(() => {});
  cleanup();
}

console.log(`control browser test: ${checks - problems.length}/${checks} checks passed`);
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log("Control browser checks PASSED.");
