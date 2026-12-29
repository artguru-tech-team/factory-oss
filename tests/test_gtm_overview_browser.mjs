// Playwright browser test for GTM > Overview, Focus mode, Turn on GTM by hand dialog, and c5/c6 at 390 px and 1440 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_gtm_overview_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_gtm_overview_browser.py")], {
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
  // 1. Read-only checks at both 390 px and 1440 px (before mutating actions)
  for (const vp of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
    const { page, errors } = await openPage(vp);

    // c6: live product with kept baseline + new-launch product from zero + circle 3 lock + verdict gate
    await page.goto(info.url + "#/acme-tips/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector("#main [data-gtm-ch]");
    const tipsText = await page.locator("#main").innerText();
    check(tipsText.includes("beyond the baseline"), `${vp.width}px c6: goal title says beyond the baseline`);
    check(tipsText.includes("before today, not counted"), `${vp.width}px c6: channels show before today, not counted`);
    check(tipsText.includes("new actions beyond baseline"), `${vp.width}px c6: channels count new actions beyond baseline`);
    check(tipsText.includes("cold-email tool"), `${vp.width}px: circle 3 shows cold-email lock`);
    const circleTitles = await page.locator("#main .gtm-card h3").allInnerTexts();
    check(["Friends and family", "Community", "Strangers (cold)"].every(t => circleTitles.includes(t)), `${vp.width}px: circles are titled by name, not number (${circleTitles.join(" | ")})`);
    check(!/Demo state|View as a new user|Mock numbers/.test(tipsText), `${vp.width}px Overview: no demo-only chrome`);
    check(await page.locator('[data-gtm-verdict^="acme-tips|reddit|"]').first().isDisabled(), `${vp.width}px: reddit verdict disabled before day 100`);
    check(!(await page.locator('[data-gtm-verdict="acme-tips|community|scale"]').isDisabled()), `${vp.width}px: community verdict enabled at day 100`);
    const overTips = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overTips <= 0, `${vp.width}px Overview (kept baseline): no horizontal scroll (${overTips}px)`);

    // c6: new-launch product counts from zero
    await page.goto(info.url + "#/acme-shop/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector("#main [data-gtm-ch='post']");
    const shopText = await page.locator("#main").innerText();
    check(shopText.includes("counted from zero") || shopText.includes("counts from zero"), `${vp.width}px c6: new launch counts from zero`);
    check(!shopText.includes("before today, not counted"), `${vp.width}px c6: new launch has no before-today count`);
    const overShop = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overShop <= 0, `${vp.width}px Overview (new launch): no horizontal scroll (${overShop}px)`);

    // c5: No baseline -> what is lost, recommendation, counted from today, Measure a baseline now
    await page.goto(info.url + "#/acme-market/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-banner.warn");
    const mktText = await page.locator("#main").innerText();
    check(mktText.includes("counted from today"), `${vp.width}px c5: goal switches to counted from today`);
    check(mktText.includes("actions done since today"), `${vp.width}px c5: channel switches to actions done since today`);
    check(mktText.includes("Measure a baseline now"), `${vp.width}px c5: shows Measure a baseline now button`);
    for (const phrase of ["No before and after", "Rule of 100 counts from today", "day-100 verdict", "No seasonality check", "recommends keeping the measured baseline"]) {
      check(mktText.includes(phrase), `${vp.width}px c5: lists ${phrase}`);
    }
    const overMkt = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overMkt <= 0, `${vp.width}px Overview (no baseline): no horizontal scroll (${overMkt}px)`);

    // Focus mode layout at both viewports
    await page.goto(info.url + "#/acme-tips/gtm/focus", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-focus");
    const overFocus = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(overFocus <= 0, `${vp.width}px Focus mode: no horizontal scroll (${overFocus}px)`);

    // GTM-off empty state at both viewports
    await page.goto(info.url + "#/acme-off/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector("#main [data-gtm-open-setup]");
    check((await page.locator("#main").innerText()).includes("GTM is off for Acme Off"), `${vp.width}px: GTM-off empty state renders`);

    check(errors.length === 0, `${vp.width}px console errors: ${errors.join("; ")}`);
    await page.close();
  }

  // 2. Interactive checks at 1440 px: Turn on GTM by hand dialog, customer.log, verdicts, and Focus mode keys
  {
    const { page, errors } = await openPage({ width: 1440, height: 900 });

    await page.goto(info.url + "#/acme-off/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-open-setup="acme-off"]');
    await page.click('[data-gtm-open-setup="acme-off"]');
    await page.waitForSelector("#gtmSetSubmit");
    check(await page.locator("#gtmSetSubmit").isDisabled(), "Turn on GTM disabled initially");
    await page.fill("#gtmSetPos", "Offline-first widgets for small teams");
    check(await page.locator("#gtmSetSubmit").isDisabled(), "Turn on GTM stays disabled with only positioning");
    await page.fill("#gtmSetCust", "Small product studios");
    check(!(await page.locator("#gtmSetSubmit").isDisabled()), "Turn on GTM enabled once positioning & customer filled");
    await page.click("#gtmSetSubmit");
    await page.waitForSelector("#main [data-gtm-ch]");
    check((await page.locator("#main [data-gtm-ch]").count()) >= 1, "Turn on GTM by hand renders overview");

    // Customer log + Day-100 verdict Scale and Change
    await page.goto(info.url + "#/acme-tips/gtm/overview", { waitUntil: "networkidle" });
    await page.waitForSelector('[data-gtm-log-cust="acme-tips"]');
    await page.click('[data-gtm-log-cust="acme-tips"]');
    await page.waitForFunction(() => document.querySelector("#main .gtm-big")?.innerText.includes("1"));
    passed++;
    await page.click('[data-gtm-verdict="acme-tips|community|scale"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-verdict="acme-tips|community|scale"]')?.getAttribute("aria-pressed") === "true");
    passed++;
    await page.click('[data-gtm-verdict="acme-tips|community|change"]');
    await page.waitForFunction(() => document.querySelector('[data-gtm-ch="community"]')?.innerText.includes("Round 2"));
    check((await page.locator('[data-gtm-ch="community"]').innerText()).includes("0/100"), "Change restarts channel count at 0/100");
    check(await page.locator('[data-gtm-verdict="acme-tips|community|scale"]').isDisabled(), "Change locks verdict until day 100");

    // Focus mode: failing draft cannot be approved with A; keys ignored in textarea; N/S/A work outside inputs
    await page.goto(info.url + "#/acme-tips/gtm/focus", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-focus");
    check(await page.locator("#gtm-ap-p1").isDisabled(), "Focus: failing pitch Approve is disabled");
    await page.keyboard.press("a");
    check(await page.locator('[data-gtm-item="p1"]').count() === 1, "Focus: pressing A on failing draft does not approve");

    // Typing A/S/N while focus is in an input/textarea must do nothing to the queue
    await page.evaluate(() => {
      const ta = document.createElement("textarea");
      ta.id = "test-focus-ta";
      document.body.appendChild(ta);
      ta.focus();
    });
    await page.keyboard.type("asn");
    check((await page.locator("#test-focus-ta").inputValue()) === "asn", "Focus: A/S/N type normally into textarea");
    check(await page.locator('[data-gtm-item="p1"]').count() === 1, "Focus: A/S/N in textarea do not skip/next/approve");
    await page.evaluate(() => document.getElementById("test-focus-ta")?.remove());

    // N moves to next card (r1), does not open + Idea menu
    await page.keyboard.press("n");
    await page.waitForSelector('[data-gtm-item="r1"]');
    check(!(await page.locator("#qaMenu").evaluate(el => el.matches(":popover-open"))), "Focus: N does not open + Idea menu");

    // A approves passing card (r1), leaving s1
    await page.keyboard.press("a");
    await page.waitForFunction(() => document.querySelector('[data-gtm-item="s1"]') !== null);
    passed++;

    // S skips s1, leaving only failing p1; reload confirms persistence
    await page.keyboard.press("s");
    await page.waitForSelector('[data-gtm-item="p1"]');
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-focus");
    check((await page.locator(".fc-left").innerText()).includes("1 left"), "Focus: approve and skip persist across reload");

    check(errors.length === 0, `1440px interactive console errors: ${errors.join("; ")}`);
    await page.close();
  }
} finally {
  await browser.close();
  cleanup();
}

console.log(`gtm overview browser test: ${passed} passed, ${problems.length} failed`);
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
