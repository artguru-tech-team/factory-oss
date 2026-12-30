// Playwright browser test for Settings > Agent setup (c1-c4, c7, c9, c10) at 390, 480 and 1440 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_gtm_agent_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_gtm_agent_browser.py")], {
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
  // 1. Layout & responsiveness at 390, 480 and 1440 px across proposed, running, failed, idle, applied
  for (const vp of [{ width: 390, height: 844 }, { width: 480, height: 844 }, { width: 1440, height: 900 }]) {
    const { page, errors } = await openPage(vp);

    // Proposed state (acme-tips) + c1 + c10 + aria-live + no demo chrome
    await page.goto(info.url + "#/acme-tips/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector("#main [data-gtm-ag-row]");
    const tipsText = await page.locator("#main").innerText();
    check(!/Demo state|View as a new user|Mock numbers/.test(tipsText), `${vp.width}px: no demo-only chrome`);
    check((await page.locator('#main [aria-live="polite"]').count()) >= 1, `${vp.width}px: run card has aria-live=polite`);
    for (const grp of ["sg", "pk", "in", "cx", "ci", "ch", "rl"]) {
      check((await page.locator(`[data-gtm-ag-grpcard="${grp}"] [data-gtm-ag-row]`).count()) >= 1, `${vp.width}px c1: group ${grp} has rows`);
    }
    const gscRow = await page.locator('[data-gtm-ag-row="in:gsc"]').innerText();
    check(gscRow.includes("Needs your click on a vendor page"), `${vp.width}px c10: Search Console row says Needs your click on a vendor page`);
    const overTips = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overTips <= 0, `${vp.width}px Agent setup proposed: no horizontal scroll (${overTips}px)`);

    // c9: running state has no horizontal scroll under 480 px
    await page.goto(info.url + "#/acme-running/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-phase="running"]');
    const runText = await page.locator("#main").innerText();
    check(runText.includes("Running, step 3 of 6") && runText.includes("Read README"), `${vp.width}px c9: running state renders steps`);
    const overRun = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overRun <= 0, `${vp.width}px c9 running: no horizontal scroll (${overRun}px)`);

    // c9: failed state has no horizontal scroll under 480 px
    await page.goto(info.url + "#/acme-failed/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-phase="failed"]');
    const failText = await page.locator("#main").innerText();
    check(failText.includes("Analytics answered 401. 2 steps are done") && failText.includes("Retry"), `${vp.width}px c9: failed state renders error and Retry`);
    const overFail = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overFail <= 0, `${vp.width}px c9 failed: no horizontal scroll (${overFail}px)`);

    // Applied state (acme-shop) + XSS escape check
    await page.goto(info.url + "#/acme-shop/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-phase="applied"]');
    check((await page.evaluate(() => window.__gtmXss)) === undefined, `${vp.width}px security: XSS payload did not execute`);
    check((await page.locator("#main").innerText()).includes("<img src=x"), `${vp.width}px security: escaped agent text rendered as literal text`);
    const overApp = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overApp <= 0, `${vp.width}px applied: no horizontal scroll (${overApp}px)`);

    // Idle state (acme-idle)
    await page.goto(info.url + "#/acme-idle/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-phase="idle"]');
    const overIdle = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overIdle <= 0, `${vp.width}px idle: no horizontal scroll (${overIdle}px)`);

    check(errors.length === 0, `${vp.width}px console errors: ${errors.join("; ")}`);
    await page.close();
  }

  // 2. Interactive cases at 1440 px
  {
    const { page, errors } = await openPage({ width: 1440, height: 900 });

    // Entry-point "Let the agent set this up" buttons: Packs, Integrations, Overview (off), Dialog
    await page.goto(info.url + "#/acme-idle/settings/packs", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-go="run"]');
    await page.click('[data-gtm-ag-go="run"]');
    await page.waitForSelector('[data-gtm-ag-phase="idle"]');
    passed++;

    await page.goto(info.url + "#/acme-idle/settings/integrations", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-go="run"]');
    await page.click('[data-gtm-ag-go="run"]');
    await page.waitForSelector('[data-gtm-ag-phase="idle"]');
    passed++;

    await page.goto(info.url + "#/acme-idle/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-go="run"]');
    await page.click('[data-gtm-open-setup="acme-idle"]');
    await page.waitForSelector('[data-gtm-agent-from-dlg="acme-idle"]');
    await page.click('[data-gtm-agent-from-dlg="acme-idle"]');
    await page.waitForSelector('[data-gtm-ag-phase="idle"]');
    passed++;

    // c7: compare acme-tips and acme-market in Agent analysis tab
    await page.goto(info.url + "#/acme-tips/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-tab="analysis"]');
    await page.click('[data-gtm-ag-tab="analysis"]');
    await page.waitForSelector("#gtm-ag-mv");
    const tipsAn = await page.locator("#main").innerText();
    check(tipsAn.includes("Activate existing creators"), "c7: acme-tips analysis activates existing creators first");
    check((await page.locator("#main .gtm-rk").count()) >= 3 && (await page.locator("#main .gtm-rk").count()) <= 5, "c7: acme-tips lists 3 to 5 ranked moves");
    check(tipsAn.includes("Link share rate") && tipsAn.includes("31%") && tipsAn.includes("40%"), "c7: acme-tips move shows metric from/to");
    check(tipsAn.includes("launch announcement") && tipsAn.includes("Risks it watches"), "c7: acme-tips lists would-not-do launch announcement and risks");

    // Switch product via picker to acme-market
    await page.click('[data-gtm-ag-prod="acme-market"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-prod="acme-market"]')?.getAttribute("aria-current") === "page");
    await page.click('[data-gtm-ag-tab="analysis"]');
    await page.waitForSelector("#gtm-ag-mv");
    const mktAn = await page.locator("#main").innerText();
    check(mktAn.includes("brand (thin) side first"), "c7: acme-market grows brand (thin) side first");
    check(mktAn.includes("Would not recruit more creators"), "c7: acme-market would not recruit creators");
    check((await page.locator("#main .gtm-rk").count()) >= 3 && (await page.locator("#main .gtm-rk").count()) <= 5, "c7: acme-market lists 3 to 5 ranked moves");
    check(mktAn.includes("launch announcement"), "c7: acme-market would-not list has launch announcement");
    await page.click('[data-gtm-ag-plan="acme-market"]');
    await page.waitForFunction(() => document.querySelector("#main")?.innerText.includes("Plan accepted"));
    passed++;

    // c1, c3, c4, c2, c10 on acme-tips
    await page.goto(info.url + "#/acme-tips/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-row="stage"]');

    // c1: every row has a reason and a factory gtm command; keyboard reading order check
    const rowCount = await page.locator('[data-gtm-ag-row]').count();
    const cmds = await page.locator('[data-gtm-ag-row] .gtm-cmd code').allInnerTexts();
    const whyCount = await page.locator('[data-gtm-ag-row] .gtm-ar-why').count();
    check(rowCount === 15 && whyCount === 15 && cmds.length === 15 && cmds.every(c => c.startsWith("factory gtm ")), `c1: all ${rowCount} rows have reason and factory gtm command`);
    const badTabIndex = await page.evaluate(() => [...document.querySelectorAll("#main button, #main a, #main select, #main input")].some(el => el.tabIndex > 0));
    check(!badTabIndex, "accessibility: no positive tabindex disrupting keyboard reading order");

    // c3: acme-tips stage proposal 'Live with users' with evidence, switchable to New launch or Established
    const stgText = await page.locator("#main").innerText();
    check(stgText.includes("Live with users") && stgText.includes("3,900") && stgText.includes("14,200") && stgText.includes("2.4 years"), "c3: stage strip shows Live with users and evidence");
    await page.click('[data-gtm-ag-row="stage"] [data-gtm-ag-edit="stage"]');
    await page.selectOption('#gtm-ag-sel-stage', 'new');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="stage"] .gtm-cmd code')?.innerText.includes("factory gtm stage set acme-tips new"));
    check((await page.locator("#main").innerText()).includes("The analysis tab was written for Live with users"), "c3: switching stage flags analysis stale");
    await page.selectOption('#gtm-ag-sel-stage', 'est');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="stage"] .gtm-cmd code')?.innerText.includes("factory gtm stage set acme-tips est"));
    await page.click('[data-gtm-ag-row="stage"] [data-gtm-ag-undo="acme-tips|stage"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="stage"] .gtm-cmd code')?.innerText.includes("factory gtm stage set acme-tips live"));
    passed++;

    // c10: Search Console row offers no Connect option
    await page.click('[data-gtm-ag-row="in:gsc"] [data-gtm-ag-edit="in:gsc"]');
    const gscOpts = await page.locator('#gtm-ag-sel-in-gsc option').allInnerTexts();
    check(!gscOpts.some(t => /connect/i.test(t)), `c10: Search Console offers no Connect option (${gscOpts.join(", ")})`);
    await page.click('[data-gtm-ag-row="in:gsc"] [data-gtm-ag-edit="in:gsc"]');

    // c4: Baseline tab keep / edit numbers / 'No baseline: track from today'
    await page.click('[data-gtm-ag-tab="baseline"]');
    await page.waitForSelector('[data-gtm-bl-mode="acme-tips|keep"]');
    await page.click('[data-gtm-bl-mode="acme-tips|none"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-bl-mode="acme-tips|none"]')?.getAttribute("aria-checked") === "true");
    check((await page.locator("#main").innerText()).includes("What you lose with no baseline"), "c4: No baseline highlights lost list");
    await page.click('[data-gtm-bl-mode="acme-tips|edit"]');
    await page.waitForSelector('#gtm-bl-active');
    await page.fill('#gtm-bl-active', '3850');
    await page.click('[data-gtm-bl-save="acme-tips"]');
    await page.waitForFunction(() => document.querySelector("#gtm-bl-active")?.value === "3850");
    await page.click('[data-gtm-ag-tab="proposals"]');
    await page.waitForSelector('[data-gtm-ag-row="baseline"]');
    check((await page.locator('[data-gtm-ag-row="baseline"] .gtm-cmd code').innerText()).includes("--value active=3850"), "c4: edited baseline number updates shown command");

    // c2: no typed field in Proposals tab, edit via alternative updates command, reject & undecided stay unchanged after Accept all + Apply
    check((await page.locator('[data-gtm-ag-grpcard] input[type="text"], [data-gtm-ag-grpcard] textarea').count()) === 0, "c2: zero typed fields in Proposals tab");
    await page.click('[data-gtm-ag-row="goal"] [data-gtm-ag-edit="goal"]');
    await page.selectOption('#gtm-ag-sel-goal', '50');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="goal"] .gtm-cmd code')?.innerText.includes("--count 50"));
    passed++;

    await page.click('[data-gtm-ag-row="pk:growth"] [data-gtm-ag-rej="acme-tips|pk:growth"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="pk:growth"]')?.getAttribute("data-gtm-ag-st") === "rejected");
    await page.click('[data-gtm-ag-acceptall="acme-tips"]');
    await page.waitForFunction(() => document.querySelector('.gtm-sbar')?.innerText.includes("0 left to decide"));
    // Leave cx:voice undecided via Undo
    await page.click('[data-gtm-ag-row="cx:voice"] [data-gtm-ag-undo="acme-tips|cx:voice"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ag-row="cx:voice"]')?.getAttribute("data-gtm-ag-st") === "pending");

    await page.click('[data-gtm-ag-apply="acme-tips"]');
    await page.waitForSelector('[data-gtm-ag-phase="applied"]');
    const appliedText = await page.locator('[data-gtm-ag-phase="applied"]').innerText();
    check(appliedText.includes("awaiting your click on a vendor page"), "c10: applied summary states vendor consent pending");
    check(!/connected.*search console|search console.*connected/i.test(appliedText), "c10: applied summary never says Search Console connected");
    check(appliedText.includes("Nothing was sent to anyone"), "c2: applied summary states nothing was sent");

    // Verify c2 state persisted on Overview and Packs (including undecided cx:voice staying empty)
    const gtmJson = await page.evaluate(() => fetch("api/gtm" + location.search).then(r => r.json()));
    check(gtmJson.products?.["acme-tips"]?.context?.voice === "", "c2: undecided cx:voice stayed unchanged");
    await page.goto(info.url + "#/acme-tips/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-big");
    const ovText = await page.locator("#main").innerText();
    check(ovText.includes("/ 50") && ovText.includes("3,850"), "c2/c4: edited goal 50 and edited baseline 3,850 applied on Overview");

    await page.goto(info.url + "#/acme-tips/settings/packs", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-pack="growth"][data-gtm-prod="acme-tips"]');
    check((await page.locator('[data-gtm-pack="growth"][data-gtm-prod="acme-tips"]').getAttribute("aria-checked")) === "false", "c2: rejected pk:growth stayed off");
    check((await page.locator('[data-gtm-pack="gtm"][data-gtm-prod="acme-tips"]').getAttribute("aria-checked")) === "true", "c2: accepted pk:gtm turned on");

    // c9: Retry on failed state completes run via fake dispatcher
    await page.goto(info.url + "#/acme-failed/settings/agent", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-ag-phase="failed"]');
    await page.click('[data-gtm-ag-phase="failed"] [data-gtm-ag-run="acme-failed"]');
    await page.waitForSelector('[data-gtm-ag-phase="proposed"]', { timeout: 10000 });
    check((await page.locator('[data-gtm-ag-row]').count()) === 15, "c9: Retry on failed state completes run to proposed");

    check(errors.length === 0, `1440px interactive console errors: ${errors.join("; ")}`);
    await page.close();
  }
} finally {
  await browser.close();
  cleanup();
}

console.log(`gtm agent browser test: ${passed} passed, ${problems.length} failed`);
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
