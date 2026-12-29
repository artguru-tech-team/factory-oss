// Playwright browser test for Settings > Packs and Settings > Integrations at 390 px and 1440 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_gtm_settings_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_gtm_browser.py")], {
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

async function open(vp, hash) {
  const page = await browser.newPage({ viewport: vp });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("console", m => { if (m.type() === "error" && !/Content Security Policy/.test(m.text())) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(info.url + hash, { waitUntil: "networkidle" });
  await page.waitForSelector("#main .gtm-card");
  return { page, errors };
}

try {
  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    // Settings > Packs
    {
      const { page, errors } = await open(vp, "#/all/settings/packs");
      const text = await page.locator("#main").innerText();
      check(await page.locator("#main .gtm-card").count() === 8, `${vp.width}px Packs: 8 pack cards render`);
      check(text.includes("Built in") && text.includes("always on for every product"), `${vp.width}px Packs: features not yet lifted into packs are labelled Built in and not switchable`);
      check(await page.locator('[data-gtm-pack="build"]').count() === 0, `${vp.width}px Packs: non-core pack has no switches`);
      check(text.includes("Works without"), `${vp.width}px Packs: Works without fallback shown`);
      check(!/Demo state|View as a new user|Mock numbers/.test(text), `${vp.width}px Packs: no demo-only chrome`);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(over <= 0, `${vp.width}px Packs: no horizontal scroll (${over}px)`);
      if (vp.width === 1440) {
        const swG = page.locator('[data-gtm-pack="growth"][data-gtm-prod="acme-shop"]');
        check((await swG.getAttribute("aria-checked")) === "true", "growth for acme-shop starts on by default");
        const sw = page.locator('[data-gtm-pack="gtm"][data-gtm-prod="acme-shop"]');
        check((await sw.getAttribute("aria-checked")) === "false", "gtm for acme-shop starts off");
        await sw.click();
        await page.waitForFunction(() => document.querySelector('[data-gtm-pack="gtm"][data-gtm-prod="acme-shop"]')?.getAttribute("aria-checked") === "true");
        passed++;
        await page.reload({ waitUntil: "networkidle" });
        await page.waitForSelector("#main .gtm-card");
        check((await page.locator('[data-gtm-pack="gtm"][data-gtm-prod="acme-shop"]').getAttribute("aria-checked")) === "true", "pack switch persists across reload");
      }
      check(errors.length === 0, `${vp.width}px Packs console errors: ${errors.join("; ")}`);
      await page.close();
    }

    // Settings > Integrations
    {
      const { page, errors } = await open(vp, "#/all/settings/integrations");
      const text = await page.locator("#main").innerText();
      check(await page.locator("#main .gtm-card").count() === 10, `${vp.width}px Integrations: 10 integration cards render`);
      check(await page.locator('[data-gtm-int="postiz"] .gtm-banner.stop').count() === 1, `${vp.width}px Integrations: Postiz unreachable banner shows`);
      check((await page.locator('[data-gtm-int="postiz"]').innerText()).includes("does not answer"), `${vp.width}px Integrations: Postiz unreachable text`);
      const gscText = await page.locator('[data-gtm-int="gsc"]').innerText();
      check(gscText.includes("Awaiting owner") && gscText.includes("Needs your click on the vendor page"), `${vp.width}px Integrations: gsc shows awaiting owner`);
      check(!/connected/i.test(gscText), `${vp.width}px Integrations: awaiting-owner gsc never says connected`);
      check(!text.includes("SECRET-POSTIZ-VALUE") && !text.includes("SECRET-OPENSEO-VALUE"), `${vp.width}px Integrations: secret values never shown`);
      check(!/Demo state|View as a new user|Mock numbers/.test(text), `${vp.width}px Integrations: no demo-only chrome`);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(over <= 0, `${vp.width}px Integrations: no horizontal scroll (${over}px)`);
      check(errors.length === 0, `${vp.width}px Integrations console errors: ${errors.join("; ")}`);
      await page.close();
    }
  }

  // GTM off for every product: /api/gtm answers 404, Settings > Packs still switches it on (core /api/packs)
  {
    const { page, errors } = await open({ width: 390, height: 844 }, "#/all/settings/packs");
    for (const prod of ["acme-tips", "acme-shop"]) {
      const sel = `[data-gtm-pack="gtm"][data-gtm-prod="${prod}"]`;
      if ((await page.locator(sel).getAttribute("aria-checked")) === "true") {
        await page.locator(sel).click();
        await page.waitForFunction(s => document.querySelector(s)?.getAttribute("aria-checked") === "false" && !document.querySelector(s).disabled, sel);
      }
    }
    await page.waitForFunction(() => document.querySelector("#main")?.innerText.includes("GTM is off for every product"));
    const text = await page.locator("#main").innerText();
    check(text.includes("GTM is off for every product"), "off everywhere: Packs shows the off banner, not a load error");
    check(!text.includes("Could not load packs"), "off everywhere: no load error");
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(over <= 0, `off everywhere 390px: no horizontal scroll (${over}px)`);
    if (process.env.GTM_SHOT) await page.screenshot({ path: process.env.GTM_SHOT });
    await page.locator('[data-gtm-pack="gtm"][data-gtm-prod="acme-tips"]').click();
    await page.waitForFunction(() => document.querySelectorAll("#main .gtm-card").length === 8);
    check(true, "off everywhere: switching gtm on from Packs brings the full screen back");
    await page.goto(info.url + "#/all/settings/integrations", { waitUntil: "networkidle" });
    await page.waitForSelector("#main .gtm-card");
    const real = errors.filter(e => !/status of 404/.test(e));  // the expected packOff 404 of /api/gtm
    check(real.length === 0, `off everywhere console errors: ${real.join("; ")}`);
    await page.close();
  }
} finally {
  await browser.close();
  cleanup();
}

console.log(`gtm settings browser test: ${passed} passed, ${problems.length} failed`);
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
