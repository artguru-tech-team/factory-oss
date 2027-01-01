// Playwright browser test for snoozing inbox items: menu, Snoozed section, back-from-snooze order, undo,
// pick a date, failed save with retry, the memo's live line, the "s" key, a kept draft and a 390 px screen.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_snooze_browser.mjs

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

const proc = spawn("python3", [path.join(__dirname, "setup_snooze_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
process.on("exit", () => { try { proc.kill("SIGTERM"); } catch (_) {} });
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const i = buf.indexOf("\n");
    if (i !== -1) try { resolve(JSON.parse(buf.slice(0, i))); } catch (e) { reject(e); }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const { ids } = info;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); };
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
page.on("pageerror", e => problems.push(`page error: ${e.message}`));
const shot = async name => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + ".png"), fullPage: true }); };

const row = id => page.locator(`#main .ib[data-id="${id}"]`);
const order = () => page.$$eval("#main .ib", els => els.map(e => e.dataset.id));
const waiting = () => page.$$eval("#main .inbox .panel > .ib", els => els.map(e => e.dataset.id));
const asleep = () => page.$$eval("#main .snz-list .ib", els => els.map(e => e.dataset.id));
const count = async () => Number(await page.textContent("#main .inbox h2 .ct"));
const settled = () => page.waitForFunction(() => !document.querySelector("#main .snz-btn:not(button)"));

await page.goto(info.url + "#/all/inbox/waiting", { waitUntil: "load" });
await page.waitForSelector("#main .ib");
check("back from snooze is first", (await waiting())[0] === ids.back, JSON.stringify(await waiting()));
check("back badge", (await row(ids.back).textContent()).includes("Back from snooze"));
check("snoozed section, soonest first", JSON.stringify(await asleep()) === JSON.stringify([ids.soon, ids.later]), JSON.stringify(await asleep()));
const start = await count();
check("count leaves snoozed and applied out", start === 4, String(start));
check("memo cannot be snoozed", await row(ids.memo).locator(".snz-btn").isDisabled());
const never = await page.evaluate(() => ["growth", "merges", "toString"].map(from => snzWhyNot({ from })));
check("growth memo and merge batch cannot be snoozed", never[0].includes("growth memo") && never[1].includes("merge batch") && never[2] === "", JSON.stringify(never));
await shot("1-inbox");

// the memo's line is drawn from what is snoozed now, not from what the morning run saw
await row(ids.memo).locator("[data-lever]").click();
const memoText = await row(ids.memo).textContent();
check("memo names the snoozed items", memoText.includes("Pick the retro theme") && memoText.includes("Renew the domain"), memoText);
check("memo drops the filed line", !memoText.includes("Stale line"));
await shot("2-memo");
await row(ids.memo).locator("[data-lever]").click();

// preset by key, then undo
await row(ids.action).locator(".snz-btn").click();
check("three presets", await page.locator(".snz-mi").count() === 3);
await shot("3-menu");
await page.keyboard.press("1");
await page.waitForSelector(`#main .snz-list .ib[data-id="${ids.action}"]`);
check("count drops", await count() === start - 1, String(await count()));
const toast = await page.textContent("#toast");
check("toast says the day", toast.includes("Snoozed until"), toast);
await page.click("#toast [data-snz-undo]");
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.action}"]`);
check("undo restores the count", await count() === start);

// pick a date; the page keeps it after a reload with no rebuild
await row(ids.action).locator(".snz-btn").click();
await page.click(".snz-pick button");
check("empty date refused", (await page.textContent(".snz-menu .err")).includes("Pick a date first"));
const day = new Date(Date.now() + 90 * 864e5).toISOString().slice(0, 10);
await page.fill(".snz-pick input", day);
await page.click(".snz-pick button");
await page.waitForSelector(`#main .snz-list .ib[data-id="${ids.action}"]`);
await page.reload({ waitUntil: "load" });
await page.waitForSelector(`#main .snz-list .ib[data-id="${ids.action}"]`, { timeout: 5000 }).catch(() => problems.push("snooze lost on reload"));

// un-snooze puts it on top
await row(ids.action).locator(".snz-acts [data-snz-off]").click();
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.action}"]`);
check("un-snoozed is on top", (await waiting())[0] === ids.action, JSON.stringify(await waiting()));

// a browser clock behind the server's does not keep an un-snoozed item asleep
await page.evaluate(() => { window.realNow = Date.now.bind(Date); Date.now = () => window.realNow() - 60000; });
await row(ids.later).locator(".snz-acts [data-snz-off]").click();
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.later}"]`, { timeout: 5000 }).catch(() => problems.push("clock behind: still under Snoozed"));
await page.evaluate(() => { Date.now = window.realNow; });

// un-snoozed somewhere else while a note is typed: the form follows, the note and the focus stay
await row(ids.soon).locator("[data-lever]").click();
const note = `form[data-form="${ids.soon}"] textarea`;
await page.fill(note, "typed meanwhile");
await shot("6-open-snoozed");
await page.evaluate(id => fetch("api/inbox/snooze" + Q, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, until: null }) }).then(() => pollInbox()), ids.soon);
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.soon}"]`);
check("form drops the snoozed badge", await row(ids.soon).locator(".badge.snz").count() === 0);
check("form offers Snooze again", await row(ids.soon).locator(".form-foot [data-snz-menu]").count() === 1);
check("typed note kept over a poll", await page.inputValue(note) === "typed meanwhile");
check("focus kept over a poll", await page.evaluate(() => document.activeElement.tagName === "TEXTAREA"));
const kept = await page.evaluate(id => {
  const form = () => document.querySelector(`#main form[data-form="${id}"]`);
  const btn = form().querySelector(".primary");
  btn.textContent = "Saving\u2026";
  form().querySelector(".msg").textContent = "a save is running";
  snzRedraw();
  const held = btn === form().querySelector(".primary") && form().querySelector(".msg").textContent === "a save is running";
  btn.textContent = "Save answer";
  signedOut = true;
  snzRedraw();
  const told = form().querySelector(".msg").textContent.includes("Signed out");
  signedOut = false;
  snzRedraw();
  return [held, told];
}, ids.soon);
check("a save in flight keeps its button and message", kept[0]);
check("signed out is said in the redrawn form", kept[1]);
page.once("dialog", d => d.accept());  // the typed note is not saved: closing asks first
await row(ids.soon).locator("[data-lever]").click();

// its time comes while the page is open: it moves back by itself
await page.evaluate(id => { DATA.levers.find(l => l.id === id).snooze = { until: new Date(Date.now() + 1500).toISOString(), at: new Date().toISOString() }; snzRender(); }, ids.soon);
check("asleep for a moment", (await asleep()).includes(ids.soon));
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.soon}"]`, { timeout: 6000 }).catch(() => problems.push("never woke on the open page"));

// a failed save says so, changes nothing, and Retry saves
await page.route("**/api/inbox/snooze*", r => r.fulfill({ status: 502, body: "bad gateway" }));
await row(ids.urgent).locator(".snz-btn").click();
await page.locator(".snz-mi").nth(1).click();
await page.waitForSelector(".snz-err");
check("error says what failed", (await page.textContent(".snz-err")).includes("Could not snooze: the server answered 502"), await page.textContent(".snz-err"));
check("nothing moved", (await waiting()).includes(ids.urgent));
await shot("4-error");
await page.unroute("**/api/inbox/snooze*");
await page.click("[data-snz-retry]");
await page.waitForSelector(`#main .snz-list .ib[data-id="${ids.urgent}"]`);
await settled();

// "s" on the open item opens the menu, Escape closes it, and a typed note survives both
await row(ids.action).locator("[data-lever]").click();
await page.fill(`form[data-form="${ids.action}"] textarea`, "half a note");
await page.locator("#main h2").first().click();
await page.keyboard.press("s");
check("s opens the menu", await page.locator(".snz-menu").count() === 1);
check("note kept with the menu open", await page.inputValue(`form[data-form="${ids.action}"] textarea`) === "half a note");
await page.keyboard.press("Escape");
check("escape closes", await page.locator(".snz-menu").count() === 0);
check("note kept after closing", await page.inputValue(`form[data-form="${ids.action}"] textarea`) === "half a note");

// collapse the section, then a phone screen
await page.click("[data-snz-toggle]");
check("section collapses", await page.locator(".snz-list").count() === 0);
await page.click("[data-snz-toggle]");
await page.setViewportSize({ width: 390, height: 844 });
await row(ids.applied).locator(".snz-btn").click();
const box = await page.locator(".snz-menu").boundingBox();
check("menu fits the phone", box.x >= 0 && box.x + box.width <= 390, JSON.stringify(box));
check("no sideways scroll", await page.evaluate(() => document.documentElement.scrollWidth <= 390));
await shot("5-phone");

await browser.close();
if (problems.length) {
  console.error("FAIL\n" + problems.join("\n"));
  process.exit(1);
}
console.log("ok: snooze browser test");
process.exit(0);
