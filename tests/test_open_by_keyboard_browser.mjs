// Project cards, prototype rows, older versions and storyboard frames open from the keyboard.
// Run: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_open_by_keyboard_browser.mjs
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.PLAYWRIGHT || "playwright");
const root = fileURLToPath(new URL("../", import.meta.url));
const proc = spawn("python3", ["tests/setup_help_browser.py"], { cwd: root, stdio: ["ignore", "pipe", "inherit"] });
let browser, failed = 0;

try {
  const { url } = JSON.parse(await new Promise((resolve, reject) => {
    createInterface({ input: proc.stdout }).once("line", resolve);
    proc.once("exit", code => reject(new Error(`setup exited early (${code})`)));
  }));
  browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(5000);
  const check = async (name, path, run) => {
    try {
      await page.goto("about:blank");
      await page.goto(url + "#/" + path, { waitUntil: "domcontentloaded" });
      await run();
      console.log("ok  ", name);
    } catch (error) {
      failed++;
      console.log("FAIL", name, "\n    ", error.message.split("\n")[0]);
    }
  };
  const focused = async locator => assert.equal(await locator.evaluate(el => el === document.activeElement), true, "focus is on the control");
  // Walks there with Tab, so a control that Tab skips fails here.
  const tabAndPress = async (locator, key) => {
    await locator.waitFor();
    for (let i = 0; i < 300; i++) {
      if (await locator.evaluate(el => el === document.activeElement)) return page.keyboard.press(key);
      await page.keyboard.press("Tab");
    }
    throw new Error("Tab never reaches the control");
  };
  const proto = page.locator("#protoDrawer[open]");
  const cards = "acme/pipeline/projects/cards", rows = "all/pipeline/flow/items/protos";
  const row = page.locator('#flowSide .proto-lrow[data-popen="acme-proto-flow"]');

  await check("a project card has one link with the project's name, and Enter opens it", cards, async () => {
    const card = page.locator('.card[data-open="acme-build"]');
    await card.waitFor();
    assert.equal(await card.getAttribute("tabindex"), null);
    await tabAndPress(card.getByRole("link", { name: "Webhook delivery queue", exact: true }), "Enter");
    await page.locator("#drawer[open]").waitFor();
  });
  await check("a click on the empty part of a project card still opens it", cards, async () => {
    await page.locator('.card[data-open="acme-build"]').click({ position: { x: 4, y: 4 } });
    await page.locator("#drawer[open]").waitFor();
  });
  await check("a click on the empty part of a prototype's row opens it, and Escape goes back to its name", rows, async () => {
    await row.first().click({ position: { x: 4, y: 4 } });
    await proto.waitFor();
    await page.keyboard.press("Escape");
    await page.locator("#protoDrawer").waitFor({ state: "hidden" });
    await focused(row.first().locator(".nm"));
  });
  await check("the version history says which version is shared", rows, async () => {
    await row.first().locator(".nm").click();
    await page.evaluate(() => {
      Object.assign(SH, { state: "ready", links: [{ proto: "acme-proto-flow", v: 1, status: "on", access: "anyone" }] });
      syncProtoDrawer();
    });
    await proto.getByRole("button", { name: /^v1, Initial mockup, shared, / }).waitFor();
  });
  for (const key of ["Enter", "Space"]) {
    await check(`${key} on a prototype's name opens it, on "older version" it does not`, rows, async () => {
      await row.first().waitFor();
      assert.equal(await row.first().getAttribute("tabindex"), null);
      await tabAndPress(row.first().locator("[data-vtoggle]"), key);
      await row.nth(1).waitFor();
      assert.equal(await proto.count(), 0);
      await tabAndPress(row.nth(1).getByRole("button", { name: "Usage metering flow v1" }), key);
      await proto.waitFor();
      assert.equal(await proto.getAttribute("data-ver"), "1");
      await page.keyboard.press("Escape");
      await proto.waitFor({ state: "hidden" });
      await tabAndPress(row.first().getByRole("button", { name: "Usage metering flow", exact: true }), key);
      await proto.waitFor();
      assert.equal(await proto.getAttribute("data-ver"), "2");
    });
    await check(`holding ${key} on a prototype's name opens it and does not close it again`, rows, async () => {
      await row.first().locator("button.nm").focus();
      for (let i = 0; i < 4; i++) await page.keyboard.down(key);
      await page.keyboard.up(key);
      await focused(proto.locator(".dw-body"));
    });
    await check(`${key} in the version history switches version and keeps focus in the drawer`, rows, async () => {
      await row.first().locator(".nm").click();
      await tabAndPress(proto.getByRole("button", { name: /^v1, Initial mockup, \d+[mhd]$/ }), key);
      assert.equal(await proto.getAttribute("data-ver"), "1");
      await focused(proto.locator(".dw-body"));
    });
    await check(`holding ${key} in the version history switches once and does not close the drawer`, rows, async () => {
      await row.first().locator(".nm").click();
      await proto.getByRole("button", { name: /^v1/ }).focus();
      for (let i = 0; i < 4; i++) await page.keyboard.down(key);
      await page.keyboard.up(key);
      assert.equal(await proto.getAttribute("data-ver"), "1");
    });
    await check(`${key} picks a storyboard frame and keeps focus on it`, "all/pipeline/launch/video", async () => {
      await page.waitForFunction(() => !commsLoading);
      await page.evaluate(() => {
        rcFrameIndex = 0;
        DATA.comms = { products: { acme: { jobs: [{ id: "keys", status: "ready", draft: { video: {
          frames: [{ text: { en: "First" } }, { text: { en: "Second" } }], caption: { text: { en: "Caption" } },
        } } }] } } };
        render();
      });
      const frame = page.getByRole("button", { name: /^Frame 2.*Second/ });
      assert.equal(await frame.getAttribute("aria-pressed"), "false");
      await tabAndPress(frame, key);
      assert.equal(await frame.getAttribute("aria-pressed"), "true");
      await focused(frame);
      await frame.evaluate(el => { el.dataset.same = "1"; });
      await page.keyboard.press(key);
      assert.equal(await frame.getAttribute("data-same"), "1", "picking it again does not redraw the page");
    });
  }
} finally {
  if (browser) await browser.close();
  proc.kill();
}
console.log(`${failed} failed`);
process.exitCode = Number(failed > 0);
