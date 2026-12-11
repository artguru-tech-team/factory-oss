// Playwright check for the Supervisor (Automation) tab: cards, expand, tables, VPS, dead banner.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_supervisor_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_supervisor_browser.py")], {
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
const check = (ok, msg) => { if (!ok) problems.push(msg); };
try {
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy")) errors.push(m.text()); });
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(info.url + "#/bk/agents/supervisor", { waitUntil: "networkidle" });
    await page.waitForSelector("[data-sv-card]");
    const w = viewport.width;
    const text = () => page.locator("body").innerText();

    check(await page.locator("[data-sv-card]").count() === 6, `${w}: want 6 cards (the 30 h old resolved one is dropped)`);
    const first = await page.locator("[data-sv-card]").nth(1).innerText();
    check(first.includes("acme: escalated one") && first.includes("escalated · inbox a42") && !first.includes("quiet"), `${w}: escalated crit second (older than the disk one), naming its inbox item: ${first}`);
    const disk = await page.locator("[data-sv-card]").first().innerText();
    check(disk.includes("VPS disk is filling up") && disk.includes("would infra") && !/of \d in 24 h/.test(disk), `${w}: newest crit first, infra card, no budget line: ${disk}`);
    const closed = await page.locator("[data-sv-card]", { hasText: "acme: closed one" }).innerText();
    check(closed.includes("resolved") && !closed.includes("would infra"), `${w}: closed card shows its status, not an old action: ${closed}`);
    const quoted = await page.locator("[data-sv-card]", { hasText: "quoted" }).innerText();
    check(quoted.includes("<i>quoted</i>") && quoted.includes("1 of 2 in 24 h"), `${w}: title escaped, dispatch budget shown: ${quoted}`);
    let t = await text();
    check(/ALIVE/.test(t) && /last run \d\d:\d\d UTC \(5 min ago\)/.test(t) && /next \d\d:\d\d UTC/.test(t), `${w}: header line`);
    await page.evaluate(() => { DATA.supervisor._lr = DATA.supervisor.lastRun; DATA.supervisor.lastRun = new Date(Date.now() - 32 * 6e4).toISOString(); render(); });
    check(/next due now/.test(await text()), `${w}: alive past the 30-min mark says due now, not a past time`);
    await page.evaluate(() => { DATA.supervisor.lastRun = DATA.supervisor._lr; render(); });
    check(t.includes("Dry run: nothing is sent") && !(await page.locator("[data-sv-live]").isChecked()), `${w}: dry-run toggle and badge`);
    check(t.includes("4 open") && t.includes("6 total"), `${w}: counts`);
    check(!t.includes("factory supervise mute"), `${w}: cards start collapsed`);

    const diskCard = () => page.locator("[data-sv-card]").first();
    await diskCard().click();
    t = await text();
    check(t.includes("factory supervise mute vps:disk --hours 24") && t.includes("factory supervise false-alarm vps:disk") && /Status open/.test(t), `${w}: expanded CLI lines and status`);
    check(!t.includes("Would send"), `${w}: a finding with no message shows no message block`);
    check(await diskCard().getAttribute("aria-expanded") === "true", `${w}: aria-expanded`);
    await page.locator(".sv-detail pre").click();
    check((await text()).includes("factory supervise mute"), `${w}: clicking the commands (to copy them) keeps the card open`);
    await diskCard().click({ position: { x: 5, y: 5 } });
    check(!(await text()).includes("factory supervise mute"), `${w}: second click collapses`);
    await diskCard().focus();
    await page.keyboard.press("Enter");
    check((await text()).includes("factory supervise mute"), `${w}: Enter on a focused card expands it`);
    check(await page.evaluate(() => document.activeElement?.hasAttribute("data-sv-card")), `${w}: focus stays on the card after re-render`);
    await page.keyboard.press(" ");
    check(!(await text()).includes("factory supervise mute"), `${w}: Space collapses it`);
    await page.locator("[data-sv-card]", { hasText: "quoted" }).click();
    check((await text()).includes(`factory supervise mute 'acme:"q"<x>' --hours 24`), `${w}: a signature with quotes expands, escaped and shell-quoted`);
    t = await text();
    check(t.includes("Not sent (the action failed)") && t.includes("Product: acme\n<b>develop-fix</b>"), `${w}: a failed action's message, escaped, lines kept, labelled by its outcome`);
    const setState = st => page.evaluate(st => { DATA.supervisor.findings.find(f => f.message).messageState = st; render(); }, st);
    await setState("sent");
    check((await text()).includes("Sent\n") && !(await text()).includes("Would send"), `${w}: a sent message says Sent`);
    await setState("would");
    await page.evaluate(() => { DATA.supervisor.live = true; DATA.supervisor.configuredLive = true; render(); });
    check((await text()).includes("Would send (dry run)"), `${w}: a dry-run message keeps its label after live is turned on`);
    await page.evaluate(() => { DATA.supervisor.live = false; DATA.supervisor.configuredLive = false; render(); });
    await page.locator("[data-sv-card]", { hasText: "quoted" }).click({ position: { x: 5, y: 5 } });
    await page.evaluate(() => { const r = document.createRange(); r.selectNodeContents(document.querySelector("h2")); getSelection().removeAllRanges(); getSelection().addRange(r); });
    await diskCard().focus();
    await page.keyboard.press("Enter");
    check((await text()).includes("factory supervise mute vps:disk"), `${w}: Enter toggles even while text is selected`);
    await page.keyboard.press("Enter");
    await page.evaluate(() => getSelection().removeAllRanges());
    await diskCard().evaluate(e => e.scrollIntoView({ block: "center" }));
    const ev = await diskCard().locator("div.fog").first().boundingBox();  // drag across the evidence text to select it
    await page.mouse.move(ev.x + 2, ev.y + ev.height / 2); await page.mouse.down();
    await page.mouse.move(ev.x + ev.width - 2, ev.y + ev.height / 2, { steps: 5 }); await page.mouse.up();
    const sel = await page.evaluate(() => String(getSelection()));
    check(sel.length > 0, `${w}: the drag selected text`);
    check(!(await text()).includes("factory supervise mute vps:disk"), `${w}: drag-selecting card text does not toggle it`);
    await page.evaluate(() => getSelection().removeAllRanges());

    t = await text();
    check(/chatscan/.test(t) && /digest/.test(t) && /\blate\b/.test(t), `${w}: job table`);
    check(t.includes("Job runs") && t.includes("factory job run"), `${w}: job runs table with its note`);
    const jrow = await page.locator("tr", { hasText: "fixlane-collect" }).innerText();
    check(jrow.includes("failing") && jrow.includes("3"), `${w}: a 3-fail streak row reads failing: ${jrow}`);
    const srow = await page.locator("tr", { hasText: "suggest-digest" }).innerText();
    check(srow.includes("silenced") && srow.includes("moving to trigger.dev, not yet armed") && !srow.includes("failing") && !srow.includes("late"), `${w}: silenced job row shows status and reason: ${srow}`);
    const sTip = await page.locator("tr", { hasText: "suggest-digest" }).locator("td", { hasText: "silenced" }).getAttribute("data-tip");
    check(sTip && /^silenced since .+ UTC: moving to trigger\.dev, not yet armed$/.test(sTip), `${w}: silenced row tooltip shows date and reason: ${sTip}`);
    const silBadges = await page.locator("#flowSideBody .badge", { hasText: "1 silenced" }).evaluateAll(els => els.map(e => ({ text: e.textContent, tip: e.getAttribute("data-tip") })));
    check(silBadges.length === 2 && silBadges.every(b => b.tip && b.tip.includes("silenced")), `${w}: 1 silenced badge in Supervisor header and Job runs header: ${JSON.stringify(silBadges)}`);
    await page.evaluate(() => {
      DATA.supervisor.snapshot.jobs[1].silenced = true;
      DATA.supervisor.snapshot.jobs[1].silenced_why = "paused";
      DATA.supervisor.snapshot.jobs.push({ name: "suggest-digest.log", max_min: 60, last: null, stale: true, silenced: true, silenced_why: "moving" });
      render();
    });
    const headSil = await page.locator("#flowSideBody .box .badge", { hasText: /silenced/ }).first().innerText();
    check(headSil === "2 silenced", `${w}: header deduplicates suggest-digest.log + suggest-digest and counts 2 silenced: ${headSil}`);
    await page.evaluate(() => {
      DATA.supervisor.snapshot.jobs[1].silenced = false;
      delete DATA.supervisor.snapshot.jobs[1].silenced_why;
      DATA.supervisor.snapshot.jobs.pop();
      render();
    });
    const orow = await page.locator("tr", { hasText: "release" }).innerText();
    check(orow.includes("late") && orow.includes("4440 min"), `${w}: a missed-window row reads late with its window: ${orow}`);
    check(t.includes("never ended") && t.includes("public-boot"), `${w}: a boot job that never ended shows it`);
    check(await page.locator("tr", { hasText: "build" }).innerText().then(x => /\bok\b/.test(x) && x.includes("20 min")), `${w}: a healthy run row reads ok with its window`);
    check(t.includes("Project health") && t.includes("disagree") && t.includes("at risk"), `${w}: health table with disagree`);
    check(await page.locator("tr", { hasText: "web" }).innerText().then(x => !x.includes("disagree")), `${w}: agreeing row not flagged`);
    check(t.includes("92.1%") && t.includes("55%") && t.includes("arrive with the infra agent"), `${w}: VPS block`);
    const wide = await page.evaluate(() => [...document.querySelectorAll("#flowSideBody *")].filter(e => e.getBoundingClientRect().right > document.documentElement.clientWidth + 1).slice(0, 3).map(e => e.tagName + "." + e.className + " " + Math.round(e.getBoundingClientRect().right) + " " + e.textContent.slice(0, 40)));
    check(!(await page.evaluate(() => document.scrollingElement.scrollWidth > document.scrollingElement.clientWidth + 1 || (b => b.scrollWidth > b.clientWidth + 1)(document.querySelector("#flowSide .dw-body")))), `${w}: horizontal scroll ${JSON.stringify(wide)}`);

    // Dry-run / Live toggle: confirm before switching to live, persist across reload, toggle back cleanly
    page.once("dialog", d => d.dismiss());
    await page.locator("[data-sv-live]").click();
    await page.waitForTimeout(100);
    check(!(await page.locator("[data-sv-live]").isChecked()) && (await text()).includes("Dry run: nothing is sent"), `${w}: cancelling confirm keeps dry run`);

    page.once("dialog", d => d.accept());
    const postLive = page.waitForResponse(r => r.url().includes("/api/supervisor") && r.request().method() === "POST");
    await page.locator("[data-sv-live]").click();
    check((await postLive).status() === 200, `${w}: POST /api/supervisor live=true returns 200`);
    await page.waitForFunction(() => document.querySelector("[data-sv-live]")?.checked === true);
    check((await text()).includes("Live: actions are sent"), `${w}: live badge after toggle`);
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("[data-sv-live]");
    check((await page.locator("[data-sv-live]").isChecked()) && (await text()).includes("Live: actions are sent"), `${w}: live mode persists across reload`);

    let sawDialog = false;
    const onDlg = d => { sawDialog = true; d.dismiss(); };
    page.on("dialog", onDlg);
    const postDry = page.waitForResponse(r => r.url().includes("/api/supervisor") && r.request().method() === "POST");
    await page.locator("[data-sv-live]").click();
    check((await postDry).status() === 200 && !sawDialog, `${w}: switching back to dry run sends POST without confirm`);
    page.off("dialog", onDlg);
    await page.waitForFunction(() => document.querySelector("[data-sv-live]")?.checked === false);
    check((await text()).includes("Dry run: nothing is sent"), `${w}: dry-run badge restored`);
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("[data-sv-live]");
    check(!(await page.locator("[data-sv-live]").isChecked()), `${w}: dry-run mode persists across reload`);

    // Loading state during first GET when DATA.supervisor is absent, and in-flight GET must not overwrite POST
    let releaseGet;
    const getGate = new Promise(r => { releaseGet = r; });
    await page.route("**/api/supervisor*", async route => {
      if (route.request().method() === "GET") {
        await getGate;
        const resp = await route.fetch();
        const body = await resp.json();
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...body, configuredLive: false }) });
        return;
      }
      await route.continue();
    });
    await page.evaluate(() => { DATA.supervisor = null; loadSupervisorFromServer(); });
    await page.waitForSelector("#flowSideBody [role=status][aria-label='Loading supervisor']");
    check(await page.locator("#flowSideBody [role=status][aria-label='Loading supervisor']").isVisible(), `${w}: loading skeleton shown while first GET is in flight`);
    releaseGet();
    await page.waitForSelector("[data-sv-live]");

    let releaseStaleGet;
    const staleGate = new Promise(r => { releaseStaleGet = r; });
    await page.unroute("**/api/supervisor*");
    await page.route("**/api/supervisor*", async route => {
      if (route.request().method() === "GET") {
        await staleGate;
        const resp = await route.fetch();
        const body = await resp.json();
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...body, configuredLive: false }) });
        return;
      }
      await route.continue();
    });
    await page.evaluate(() => { loadSupervisorFromServer(); });
    page.once("dialog", d => d.accept());
    const postRace = page.waitForResponse(r => r.url().includes("/api/supervisor") && r.request().method() === "POST");
    await page.locator("[data-sv-live]").click();
    check((await postRace).status() === 200, `${w}: POST succeeds while GET is in flight`);
    releaseStaleGet();
    await page.waitForTimeout(100);
    check(await page.locator("[data-sv-live]").isChecked(), `${w}: stale in-flight GET does not overwrite POST live=true`);
    await page.unroute("**/api/supervisor*");
    const postReset = page.waitForResponse(r => r.url().includes("/api/supervisor") && r.request().method() === "POST");
    await page.locator("[data-sv-live]").click();
    await postReset;
    await page.waitForFunction(() => document.querySelector("[data-sv-live]")?.checked === false);

    await page.evaluate(() => { DATA.supervisor.status = "dead"; DATA.supervisor.minutes = 400; render(); });
    check((await text()).includes("Supervisor is dead") && (await text()).includes("400 min") && (await text()).includes("overdue"), `${w}: dead banner, next shown as overdue`);
    await page.evaluate(() => { DATA.supervisor.minutes = null; render(); });
    check((await text()).includes("over an hour") && !(await text()).includes("null"), `${w}: dead with no minutes`);
    await page.evaluate(() => { DATA.supervisor.findings = []; DATA.supervisor.lastRun = null; render(); });
    check((await text()).includes("The supervisor has not run yet") && (await text()).includes("Install the cron line from deploy/crontab.txt."), `${w}: never-ran state`);
    await page.evaluate(() => { DATA.supervisor.error = "<b>bad</b>"; render(); });
    check((await text()).includes("<b>bad</b>"), `${w}: error shown escaped`);
    check(errors.length === 0, `${w}: console errors ${errors}`);
    console.log(`[${problems.length ? "FAIL" : "PASS"}] ${w}px`);
    await page.close();
  }
} finally { await browser.close(); cleanup(); }
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
console.log("Supervisor browser checks PASSED.");
