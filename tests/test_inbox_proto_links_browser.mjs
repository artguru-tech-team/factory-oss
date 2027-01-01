// Playwright browser test: an Inbox item that mentions a prototype shows a Prototype chip on its line and a Prototype box
// inside it. A chip click opens the prototype page on that version without opening the row, and the page leads back to
// the item. With protos.json unreadable, the chip says the link is unavailable and the box offers Retry.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_proto_links_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
let playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
if (!playwrightPath.endsWith(".mjs") && !playwrightPath.endsWith(".js")) playwrightPath = path.join(playwrightPath, "index.mjs");
const { chromium } = await import(playwrightPath);
const shotsDir = process.env.SHOTS_DIR || "";
if (shotsDir) fs.mkdirSync(shotsDir, { recursive: true });

const procs = [];
process.on("exit", () => { for (const p of procs) try { p.kill("SIGTERM"); } catch (_) {} });
function setup(...args) {
  const proc = spawn("python3", [path.join(__dirname, "setup_inbox_proto_links_browser.py"), ...args], {
    cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "ignore"],
  });
  procs.push(proc);
  return new Promise((resolve, reject) => {
    let buf = "";
    proc.stdout.on("data", chunk => {
      buf += chunk.toString();
      const idx = buf.indexOf("\n");
      if (idx !== -1) { try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); } }
    });
    proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
  });
}

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) { problems.push(`${name}: ${extra}`); console.log(`  FAIL ${name}: ${extra}`); } else console.log(`  ok  ${name}`);
};
const shot = async (page, name) => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + ".png"), fullPage: true }); };

try {
  const { url, ids } = await setup();
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const errors = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  const inbox = new URL(url); inbox.hash = "#/all/inbox/waiting";
  await page.goto(inbox.toString());
  const row = id => page.locator(`.ib[data-id="${id}"]`);
  await row(ids.named).waitFor();
  await shot(page, "inbox");

  // c1: the line's chip names the version and links to that version's page
  const chip = row(ids.named).locator(".ib-top a.pchip");
  check("c1 chip text", (await chip.innerText()).replace(/\s+/g, " ").trim() === "Prototype v2", await chip.innerText());
  check("c1 chip link", await chip.getAttribute("href") === "#/shop/projects/prototypes/shop-gift-cards-checkout/v2", await chip.getAttribute("href"));
  // a case ask names its prototype only in its case field
  check("case field chip", await row(ids.case).locator("a.pchip").getAttribute("href") === "#/shop/projects/prototypes/shop-wish-list/v1");
  // c8: no prototype in the item, no chip
  check("c8 no chip", await row(ids.plain).locator(".pchip").count() === 0);
  // c4, c6, c7 on the line
  check("c4 old chip", (await row(ids.old).locator(".pchip.old").innerText()).includes("old"));
  check("c6 list chip", await row(ids.several).locator("a.pchip").getAttribute("href") === "#/shop/projects/prototypes?project=shop-misc");
  check("c7 deleted chip", (await row(ids.gone).locator(".pchip.gone").innerText()) === "Prototype deleted" && await row(ids.gone).locator("a.pchip").count() === 0);

  // c2: the opened item's box: feature, version, status, and a button with the chip's link
  await row(ids.named).locator("[data-lever]").first().click();
  const box = row(ids.named).locator(".pbox");
  await box.waitFor();
  const boxText = await box.innerText();
  check("c2 box", ["Gift cards at checkout", "v2", "Waiting for you", "Open prototype v2"].every(t => boxText.includes(t)), boxText);
  check("c2 same link", await box.locator("a", { hasText: "Open prototype v2" }).getAttribute("href") === await chip.getAttribute("href"));
  await shot(page, "open-named");

  // c4: the old item says what replaced it and offers the other version
  await row(ids.old).locator("[data-lever]").first().click();
  const oldBox = row(ids.old).locator(".pbox.old");
  await oldBox.waitFor();
  check("c4 replaced", (await oldBox.innerText()).includes("This item asked about v1. v2 has replaced it."));
  check("c4 other version", await oldBox.locator("a", { hasText: "Open v2 instead" }).getAttribute("href") === "#/shop/projects/prototypes/shop-gift-cards-checkout/v2");

  // c3: a chip click on a closed line opens the prototype page on that version, and the row stays closed
  await page.goto(inbox.toString());
  await row(ids.old).waitFor();
  await row(ids.old).locator(".ib-top a.pchip").click();
  await page.waitForFunction(() => document.querySelector("#protoDrawer")?.open);
  const drawer = page.locator("#protoDrawer");
  check("c3 drawer on v1", await drawer.getAttribute("data-ver") === "1" && await drawer.getAttribute("data-id") === "shop-gift-cards-checkout",
    `${await drawer.getAttribute("data-id")} v${await drawer.getAttribute("data-ver")}`);
  check("c3 on the prototypes page", /\/protos$/.test(await page.evaluate(() => location.hash)), await page.evaluate(() => location.hash));
  check("c3 row not opened", await page.evaluate(() => openLever) === null);
  await shot(page, "proto-drawer");

  // c10: the page names the item and leads back to it, open
  const back = drawer.locator(".pl-back");
  check("c10 banner", (await back.innerText()).includes(ids.old), await back.innerText());
  await back.locator("[data-pl-back]").click();
  await page.waitForFunction(id => document.querySelector(`.ib.open[data-id="${id}"]`), ids.old);
  check("c10 back reopens the item", await page.evaluate(() => openLever) === ids.old && !(await drawer.evaluate(d => d.open)));

  // c6: the list link searches the prototypes list for the project
  await row(ids.several).locator(".ib-top a.pchip").click();
  await page.waitForFunction(() => document.querySelector("#flowSide")?.open);
  const rows = await page.locator("#flowSideBody .list").innerText();
  check("c6 filtered list", rows.includes("Loyalty points") && rows.includes("Wish list") && !rows.includes("Gift cards"), rows);
  check("c6 project bar", (await page.locator("#flowSideBody .pl-back", { hasText: "Prototypes of project" }).innerText()).includes("shop-misc"));
  await page.locator("#flowSideBody [data-pl-allp]").click();
  check("c6 show all", (await page.locator("#flowSideBody .list").innerText()).includes("Gift cards"));

  // c2 in Focus: a click on a waiting line opens the Focus card, which shows the same box; its link leaves Focus
  await page.goto(inbox.toString());
  await row(ids.named).locator("[data-focus-row]").click();
  const fbox = page.locator("#focus .pbox");
  await fbox.waitFor();
  check("c2 focus box", (await fbox.innerText()).includes("Open prototype v2"), await fbox.innerText());
  await shot(page, "focus-box");
  await fbox.locator("a", { hasText: "Open prototype v2" }).click();
  await page.waitForFunction(() => document.querySelector("#protoDrawer")?.open);
  check("c2 focus link leaves Focus", await page.locator("#focus").isHidden() && await page.locator("#protoDrawer").getAttribute("data-ver") === "2");
  // the same link from the keyboard, with an option picked: Enter opens the prototype and does not answer the item
  await page.goto(inbox.toString());
  await row(ids.named).locator("[data-focus-row]").click();
  await page.locator("#focus .pbox").waitFor();
  await page.keyboard.press("1");
  await page.locator("#focus .pbox a", { hasText: "Open prototype v2" }).focus();
  const asked = [];
  page.once("dialog", d => { asked.push(d.message()); return d.accept(); });  // the picked option is not saved: the link asks first
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => document.querySelector("#protoDrawer")?.open, null, { timeout: 5000 }).catch(() => {});
  check("c2 focus Enter opens the prototype", await page.locator("#focus").isHidden() && await page.locator("#protoDrawer").getAttribute("data-ver") === "2");
  check("c2 focus Enter asks about the picked option", asked.join() === "Discard your unsaved answer?", asked.join());
  check("c2 focus Enter does not answer", await page.evaluate(id => !answers[id], ids.named));
  check("no page errors", errors.length === 0, errors.join(" | "));
  await page.close();

  // c9: protos.json cannot be read
  const broken = await setup("--broken");
  const bp = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const bu = new URL(broken.url); bu.hash = "#/all/inbox/waiting";
  await bp.goto(bu.toString());
  const brow = bp.locator(`.ib[data-id="${broken.ids.named}"]`);
  await brow.waitFor();
  check("c9 chip", (await brow.locator(".pchip.err").innerText()) === "Prototype link unavailable");
  await brow.locator("[data-lever]").first().click();
  check("c9 retry", await brow.locator(".pbox.err [data-pl-retry]").count() === 1);
  await brow.locator('input[name="c"][value="a"]').check();
  await brow.locator('button[type="submit"]').click();
  await bp.waitForFunction(id => answers[id], broken.ids.named, { timeout: 10000 }).catch(() => {});
  check("c9 save still works", await bp.evaluate(id => answers[id]?.choice, broken.ids.named) === "a",
    await bp.evaluate(id => document.querySelector(`form[data-form="${id}"] .msg`)?.textContent, broken.ids.named));
  await shot(bp, "broken");
} finally {
  await browser.close();
}
if (problems.length) { console.log(`\n${problems.length} problem(s)`); process.exit(1); }
console.log("\nall checks passed");
process.exit(0);
