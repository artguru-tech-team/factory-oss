// Issue cards on the intake board open from the keyboard.
// Run: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_board_keyboard_browser.mjs
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.PLAYWRIGHT || "playwright");
const root = fileURLToPath(new URL("../", import.meta.url));
const proc = spawn("python3", ["tests/setup_board_browser.py"], { cwd: root, stdio: ["ignore", "pipe", "inherit"] });
let browser, failed = 0;

try {
  const { url } = JSON.parse(await new Promise((resolve, reject) => {
    createInterface({ input: proc.stdout }).once("line", resolve);
    proc.once("exit", code => reject(new Error(`setup exited early (${code})`)));
  }));
  browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(5000);
  const card = page.locator('[data-bcard="o/r#142"]');
  const title = card.getByRole("button", { name: "Stripe checkout 500 on missing postal code in FR address", exact: true });
  const last = page.locator("[data-btitle]").last(); // in the last column that has a card
  const drawer = page.locator("#boardDrawer[open]");
  // The page draws itself again when these answer. A test can hold both and release one, or change the board's.
  const check = async (name, run, { hold = false, change = () => {} } = {}) => {
    const release = {}, held = Object.fromEntries(["/api/board", "/api/answers"].map(path =>
      [path, new Promise(resolve => { release[path] = resolve; })]));
    try {
      await page.goto("about:blank");
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route(u => u.pathname in held, async route => {
        if (route.request().method() !== "GET") return route.continue();
        const path = new URL(route.request().url()).pathname, response = await route.fetch(), body = await response.json();
        if (path === "/api/board") change(body);
        if (hold) await held[path];
        await route.fulfill({ response, json: body });
      });
      await page.goto(url + "#/bk/ship/intake/queue", { waitUntil: "domcontentloaded" });
      await card.waitFor();
      if (!hold) await page.waitForLoadState("networkidle");
      await run(release);
      console.log("ok  ", name);
    } catch (error) {
      failed++;
      console.log("FAIL", name, "\n    ", error.message.split("\n")[0]);
    }
  };
  // Walks there with Tab, so a control that Tab skips fails here.
  const tabTo = async locator => {
    await locator.waitFor();
    for (let i = 0; i < 300; i++) {
      if (await locator.evaluate(el => el === document.activeElement)) return;
      await page.keyboard.press("Tab");
    }
    throw new Error("Tab never reaches the control");
  };

  await check("the title is the card's button, the card around it is not one", async () => {
    await title.waitFor();
    assert.equal(await card.getAttribute("role"), null);
    assert.equal(await card.getAttribute("tabindex"), null);
  });
  for (const key of ["Enter", "Space"]) {
    await check(`${key} on the title opens the issue and moves focus into it`, async () => {
      await tabTo(title);
      await page.keyboard.press(key);
      await drawer.getByRole("heading", { name: "Stripe checkout 500 on missing postal code in FR address" }).waitFor();
      assert.equal(await drawer.locator(".dw-body").evaluate(el => el === document.activeElement), true);
    });
  }
  // Lets one answer in and waits until the page has drawn itself again.
  const redraw = async (locator, answer) => {
    const before = await locator.elementHandle();
    answer();
    await page.waitForFunction(el => !el.isConnected, before);
  };
  const scrolled = () => page.locator(".board-wrap").evaluate(el => el.scrollLeft);
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["/api/board", "/api/answers"]) {
    await check(`a title you reached stays focused and in view when ${path} answers`, async release => {
      await tabTo(last);
      await redraw(last, release[path]);
      assert.equal(await last.evaluate(el => el === document.activeElement), true);
      const box = await last.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= 390, `the title is off screen at ${box.x}`);
      await page.keyboard.press("Enter");
      await drawer.waitFor();
    }, { hold: true });
  }
  await check("a redraw does not pull you back to a title you scrolled away from", async release => {
    await tabTo(last);
    assert.ok(await scrolled() > 0);
    await page.locator(".board-wrap").evaluate(el => { el.scrollLeft = 40; });
    await redraw(last, release["/api/answers"]);
    assert.equal(await scrolled(), 40);
    assert.equal(await last.evaluate(el => el === document.activeElement), true);
  }, { hold: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  await check("Promote stays focused when the page draws itself again", async release => {
    const promote = card.getByRole("button", { name: "Promote to factory" });
    await tabTo(promote);
    await redraw(promote, release["/api/answers"]);
    assert.equal(await promote.evaluate(el => el === document.activeElement), true);
  }, { hold: true });
  await check("holding Enter opens an issue without a GitHub link once, and does not close it again", async () => {
    await page.evaluate(() => {
      window.closes = 0;
      document.querySelector("#boardDrawer").addEventListener("close", () => { window.closes++; });
    });
    await tabTo(title);
    for (let i = 0; i < 4; i++) await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await drawer.waitFor();
    assert.equal(await drawer.locator("#boardIssueLink").isVisible(), false);
    assert.equal(await page.evaluate(() => window.closes), 0);
  }, { change: board => board.cards.forEach(c => { c.url = ""; }) });
  await check("a click on the title or on the empty part of the card opens the issue, Escape goes back to the title", async () => {
    for (const click of [() => title.click(), () => card.click({ position: { x: 4, y: 4 } })]) {
      await click();
      await drawer.waitFor();
      await page.keyboard.press("Escape");
      await drawer.waitFor({ state: "hidden" });
      assert.equal(await title.evaluate(el => el === document.activeElement), true);
      await title.evaluate(el => el.blur());
    }
  });
  await check("Enter on Promote promotes the issue and does not open it", async () => {
    await page.evaluate(() => {
      window.opens = 0;
      document.querySelector("#boardDrawer").addEventListener("beforetoggle", e => { if (e.newState === "open") window.opens++; });
    });
    await tabTo(card.getByRole("button", { name: "Promote to factory" }));
    await page.keyboard.press("Enter");
    await page.locator("#toast", { hasText: "Promoted to triage" }).waitFor();
    assert.equal(await page.evaluate(() => window.opens), 0);
  });
} finally {
  if (browser) await browser.close();
  proc.kill();
}
console.log(`${failed} failed`);
process.exitCode = Number(failed > 0);
