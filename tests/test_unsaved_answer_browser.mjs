// Playwright browser test for the unsaved Inbox answer: every control that closes the question or leaves the page asks
// before it drops the picked option, the note and the attached file. "Cancel" keeps all three, "OK" drops them.
// It runs the real server and page from setup_inbox_find_browser.py.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_unsaved_answer_browser.mjs

import { spawn } from "node:child_process";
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

const proc = spawn("python3", [path.join(__dirname, "setup_inbox_find_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);

const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) {
      try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); }
    }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const ids = info.ids;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) { problems.push(`${name}: ${extra}`); console.log(`  FAIL ${name} ${extra}`); }
  else console.log(`  ok  ${name}`);
};
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const NOTE = "Two tries, then page me.";
const INBOX = "#/all/today/waiting", PROJECT = "#/acme/pipeline/projects/cards/p-sync";

// Opens the page and waits for what it loads at the start: arriving later, the saved answers would replace a test's
// answer, and any of it would redraw a form that a test marks as unchanged. `idle` false: a test holds one of the loads.
// The mark is set as the page reads them; what the page does with them runs before a wait can see the mark.
const open = async (page, at, idle = true) => {
  await page.addInitScript(() => {
    const json = Response.prototype.json;
    Response.prototype.json = function () {
      const body = json.call(this);
      if (this.url.includes("/api/answers")) body.then(() => { window.savedAnswersRead = true; }, () => {});
      return body;
    };
  });
  await page.goto(info.url + at, { waitUntil: idle ? "networkidle" : "domcontentloaded" });
  await page.waitForFunction(() => window.savedAnswersRead && typeof TM !== "undefined" && TM.data && TM.data.configured);
};

// Opens `at`, answers question `id` in `root` without saving, uses the control, says no, then uses it again and says yes.
const leaves = async (name, { at = INBOX, root = "#main", id = ids.retry, width = 1440, use, gone, still }) => {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    const form = `${root} form[data-form="${id}"]`;
    let asked = [], yes = false;
    page.on("dialog", d => { asked.push(d.message()); return yes ? d.accept() : d.dismiss(); });
    await open(page, at);
    const row = page.locator(`${root} [data-lever="${id}"]`).first();
    await row.click();
    await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
    await page.fill(`${form} textarea`, NOTE);
    await page.setInputFiles(`${form} .vb input[type=file]`, [{ name: "shot.png", mimeType: "image/png", buffer: PNG }]);
    await page.waitForFunction(f => document.querySelectorAll(`${f} .vb-fl li`).length === 1, form);
    const before = await page.evaluate(() => location.hash);
    await use(page, form);
    await page.waitForTimeout(200);  // a page change would show by now
    const kept = await page.evaluate(f => {
      const x = document.querySelector(f);
      return x && [x.querySelector("input[name=c]:checked")?.value, x.note.value, x.querySelectorAll(".vb-fl li").length].join("|");
    }, form);
    check(`${name}: asks once`, asked.length === 1 && asked[0] === "Discard your unsaved answer?", JSON.stringify(asked));
    check(`${name}: Cancel keeps the option, the note and the file`, kept === `b|${NOTE}|1` && (await page.evaluate(() => location.hash)) === before, String(kept));
    if (still) check(`${name}: Cancel leaves the panel as it was`, await page.evaluate(still));
    if (!kept) return;
    asked = []; yes = true;
    await use(page, form);
    const left = await (gone ? page.waitForFunction(gone, null, { timeout: 5000 }) : page.waitForSelector(form, { state: "detached", timeout: 5000 }))
      .then(() => page.waitForFunction(() => !dirty, null, { timeout: 5000 })).then(() => true, () => false);
    check(`${name}: OK leaves, asked once`, asked.length === 1 && left, JSON.stringify(asked));
    asked = [];
    if (at === INBOX && (await page.evaluate(() => location.hash)) === before) {
      await row.click();
      check(`${name}: nothing comes back after OK`, !(await page.inputValue(`${form} textarea`)) && !(await page.locator(`${form} .vb-fl li`).count()));
      await row.click();
      check(`${name}: an untouched question closes without asking`, !asked.length && !(await page.locator(form).count()), JSON.stringify(asked));
    }
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

// The same in Focus, where the answer is a picked option and a note.
const focusLeaves = async (name, use, gone, id = ids.retry) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let asked = [], yes = false;
    page.on("dialog", d => { asked.push(d.message()); return yes ? d.accept() : d.dismiss(); });
    await open(page, INBOX);
    await page.evaluate(id => focusOpen(id), id);
    await page.locator("#focus .fc-opt").nth(1).click();
    await page.fill("#fcNote", NOTE);
    // the snooze stays in this page: the other checks need the question
    await page.route("**/api/inbox/snooze*", r => r.fulfill({ json: { snooze: { until: new Date(Date.now() + 36e5).toISOString() } } }));
    await page.evaluate(() => document.activeElement.blur());
    await use(page);
    const kept = await page.evaluate(() => focusOn() && [focusCur()?.id, FOCUS.sel, document.querySelector("#fcNote")?.value].join("|"));
    check(`${name}: asks once`, asked.length === 1 && asked[0] === "Discard your unsaved answer?", JSON.stringify(asked));
    check(`${name}: Cancel keeps the option and the note`, kept === `${id}|1|${NOTE}`, String(kept));
    if (kept !== `${id}|1|${NOTE}`) return;
    asked = []; yes = true;
    await use(page);
    const left = await page.waitForFunction(gone, id, { timeout: 5000 }).then(() => true, () => false);
    check(`${name}: OK leaves, asked once`, asked.length === 1 && left, JSON.stringify(asked));
    if (!(await page.evaluate(() => focusOn()))) {
      if (name.includes(" link in ")) return;
      await page.evaluate(id => focusOpen(id), id);
    }
    asked = [];
    await page.keyboard.press("Escape");
    check(`${name}: an untouched question closes without asking`, !asked.length && !(await page.evaluate(() => focusOn())), JSON.stringify(asked));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

// Saves one question, opens another and types in it before the server replies: the reply must leave the second one alone.
const lateSave = async (name, status) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let release;
    const held = new Promise(r => { release = r; });
    page.on("dialog", d => d.accept());
    await page.route("**/api/answers*", async r => {
      if (r.request().method() !== "POST") return r.continue();
      await held;
      const at = new Date().toISOString();
      return r.fulfill(status === 409 ? { status, json: { error: "closed", resolvedAt: at } } : { json: { [ids.retry]: { choice: "b", note: "", at } } });
    });
    await open(page, INBOX);
    const first = `#main form[data-form="${ids.retry}"]`, second = `#main form[data-form="${ids.onb}"]`;
    await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
    await page.locator(`${first} input[name=c]`).nth(1).check({ force: true });
    await page.locator(`${first} button[type=submit]`).click();
    await page.locator(`#main [data-lever="${ids.onb}"]`).first().click();
    await page.locator(`${second} input[name=c]`).nth(1).check({ force: true });
    await page.fill(`${second} textarea`, NOTE);
    const reply = page.waitForResponse(r => r.url().includes("/api/answers") && r.request().method() === "POST");
    release();
    await reply;
    await page.waitForTimeout(status === 409 ? 3500 : 500);  // a refused question leaves the page after 3 seconds
    const kept = await page.evaluate(f => {
      const x = document.querySelector(f);
      return x && [x.querySelectorAll("input[name=c]")[1].checked, x.note.value, dirty].join("|");
    }, second);
    check(`${name}: the other question keeps its option and note, still unsaved`, kept === `true|${NOTE}|true`, String(kept));
    check(`${name}: the first question is handled`, await page.evaluate(([id, s]) => s === 409 ? !DATA.levers.some(l => l.id === id) : answers[id]?.choice === "b", [ids.retry, status]));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

// Snooze moves the question to another list; a save in flight takes no more changes. Neither may lose what was typed.
const stays = async (name, act) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    page.setDefaultTimeout(15000);
    await open(page, INBOX);
    const form = `#main form[data-form="${ids.retry}"]`;
    await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
    await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
    await page.fill(`${form} textarea`, NOTE);
    await act(page, form);
    const kept = await page.evaluate(f => { const x = document.querySelector(f); return x && [x.querySelector("input[name=c]:checked")?.value, x.note.value, dirty].join("|"); }, form);
    check(`${name}: the option and the note stay`, kept === `b|${NOTE}|true`, String(kept));
    check(`${name}: the answer is still in view`, await page.locator(form).isVisible());
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};
const snoozeRow = async page => {
  await page.route("**/api/inbox/snooze*", r => r.fulfill({ json: { snooze: { until: new Date(Date.now() + 864e5).toISOString(), at: new Date().toISOString() } } }));
  await page.evaluate(id => { SNZ.open = false; snzSet(id, snzPresets()[0][1]); }, ids.retry); // the Snoozed list is folded
  await page.locator("#toast", { hasText: "Snoozed until" }).waitFor();
};
const foldSnoozed = async page => {
  await snoozeRow(page);
  let asked = 0;
  page.on("dialog", d => { asked++; d.dismiss(); });
  await page.locator("[data-snz-toggle]").first().click();
  check("folding Snoozed asks before it drops an unsaved answer", asked === 1, String(asked));
};
// the answer that was already picked, saved as it is: nothing typed, so not "unsaved", but still in flight
const redrawWhileSaving = async (page, form) => {
  let release, posts = 0;
  const held = new Promise(r => { release = r; });
  await page.route("**/api/answers*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    posts++;
    await held;
    return r.fulfill({ status: 500, json: { error: "disk full" } });
  });
  await page.evaluate(() => { dirty = false; });
  await page.locator(`${form} button[type=submit]`).click();
  await page.evaluate(() => snzRender());
  await page.locator(`${form} textarea`).press("Control+Enter");
  await page.waitForTimeout(200);
  release();
  await page.locator(`${form} .msg`, { hasText: "disk full" }).waitFor();
  check("an unchanged answer is sent once, also after a redraw", posts === 1, String(posts));
  await page.evaluate(() => { dirty = true; }); // as the shared check below expects
};
// Hides the page's help, then leaves the page and comes back: the first keeps the locked form, the second makes a new one.
const helpAndBackWhileSaving = async (page, form) => {
  let release, posts = 0;
  const held = new Promise(r => { release = r; });
  await page.route("**/api/answers*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    posts++;
    await held;
    return r.fulfill({ status: 500, json: { error: "disk full" } });
  });
  await page.locator(`${form} button[type=submit]`).click();
  await page.locator("#main [data-how-off]").click();
  check("hiding the help keeps the answer locked while it is saved", !await page.locator(`${form} textarea`).isEditable());
  await page.locator(`${form} textarea`).press("Control+Enter");
  await page.locator(`${form} .msg`, { hasText: "Still saving your answer." }).waitFor();
  await page.evaluate(() => { dirty = false; location.hash = "#/all/projects/board"; });
  await page.locator(form).waitFor({ state: "detached" });
  await page.evaluate(to => { location.hash = to; }, INBOX);
  if (!await page.locator(form).count()) await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
  await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
  await page.fill(`${form} textarea`, NOTE);
  await page.locator(`${form} textarea`).press("Control+Enter");
  await page.locator(`${form} .msg`, { hasText: "Still saving your answer." }).waitFor();
  await page.evaluate(() => ffToast("Snoozed " + ffUndoBtn, true));
  release();
  await page.locator(`${form} .msg`, { hasText: "Not saved:" }).waitFor();
  check("a failed save leaves an Undo on the page", await page.locator("#toast [data-ff-undo]").isVisible());
  await page.locator("#toast", { hasText: "Your answer was not saved: disk full" }).waitFor({ timeout: 9000 });
  check("the answer is sent once, also from a new form", posts === 1, String(posts));
  check("the new form says it was not saved", (await page.locator(`${form} .msg`).textContent()).includes("Not saved: disk full"));
};
// The question was closed by someone else: a form opened again while the answer was being saved says so.
const closedAfterReopening = async (page, form) => {
  let release;
  const held = new Promise(r => { release = r; });
  await page.route("**/api/answers*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    await held;
    return r.fulfill({ status: 409, json: { error: "closed", resolvedAt: new Date().toISOString() } });
  });
  await page.locator(`${form} button[type=submit]`).click();
  await page.evaluate(() => { dirty = false; openLever = null; render(); });
  await page.locator(form).waitFor({ state: "detached" });
  await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
  await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
  await page.fill(`${form} textarea`, NOTE);
  await page.locator(`${form} textarea`).press("Control+Enter");
  await page.locator(`${form} .msg`, { hasText: "Still saving your answer." }).waitFor();
  release();
  await page.locator(`${form} .msg .ok`).waitFor();
  await page.evaluate(() => { dirty = true; }); // as the shared check below expects
};
// On a phone the project covers the Inbox: a save that fails says so there, and an Undo on offer there stays.
const failsUnderProject = reply => async (page, form) => {
  let release;
  const held = new Promise(r => { release = r; });
  await page.route("**/api/answers*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    await held;
    return reply(r);
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(`${form} button[type=submit]`).click();
  await page.evaluate(to => { dirty = false; openLever = null; location.hash = to; }, PROJECT);
  const inside = `#drawer form[data-form="${ids.retry}"]`;
  await page.locator("#drawer[open]").waitFor();
  if (!await page.locator(inside).count()) await page.locator(`#drawer [data-lever="${ids.retry}"]`).first().click();
  await page.locator(`${inside} input[name=c]`).nth(1).check({ force: true });
  await page.fill(`${inside} textarea`, NOTE);
  await page.locator(`${inside} textarea`).press("Control+Enter");
  await page.locator(`${inside} .msg`, { hasText: "Still saving your answer." }).waitFor();
  release();
  await page.locator(`${inside} .msg`, { hasText: "Not saved:" }).waitFor();
  await page.locator("#drawer .toast", { hasText: "Your answer was not saved" }).waitFor();
  await page.evaluate(() => ffToast("Sent back " + ffUndoBtn, true));
  await page.locator(`${inside} textarea`).press("Control+Enter");
  await page.locator(`${inside} .msg`, { hasText: "Not saved:" }).waitFor();
  check("a failed save leaves an Undo in the project", await page.locator("#drawer [data-ff-undo]").isVisible());
  await page.evaluate(to => { dirty = false; openLever = null; location.hash = to; }, INBOX);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator("#drawer[open]").waitFor({ state: "detached" });
  if (!await page.locator(form).count()) await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
  await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
  await page.fill(`${form} textarea`, NOTE);
  await page.evaluate(() => { dirty = true; }); // as the shared check below expects
};
// A save fails while an Undo is on offer and the next try works before the Undo is gone: no old failure shows after it.
const savedOnRetry = async () => {
  const name = "a second try that works", ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage(), form = `#main form[data-form="${ids.retry}"]`;
    page.setDefaultTimeout(15000);
    let release, posts = 0;
    const held = new Promise(r => { release = r; });
    await page.route("**/api/answers*", async r => {
      if (r.request().method() !== "POST") return r.continue();
      if (++posts > 1) return r.fulfill({ json: {} });  // nothing is written: the other checks use this question too
      await held;
      return r.fulfill({ status: 500, json: { error: "disk full" } });
    });
    await open(page, INBOX);
    const answer = async () => {
      await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
      await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
      await page.fill(`${form} textarea`, NOTE);
    };
    await answer();
    await page.locator(`${form} button[type=submit]`).click();
    await page.evaluate(() => { dirty = false; openLever = null; render(); });
    await page.locator(form).waitFor({ state: "detached" });
    await answer();
    await page.evaluate(() => { window.told = []; new MutationObserver(() => told.push(document.querySelector("#toast").textContent)).observe(document.querySelector("#toast"), { childList: true, characterData: true, subtree: true }); ffToast("Snoozed " + ffUndoBtn, true); });
    release();
    await page.locator(`${form} .msg`, { hasText: "Not saved:" }).waitFor();
    await page.locator(`${form} button[type=submit]`).click();
    await page.waitForFunction(() => !ibSaving.size);
    await page.waitForTimeout(7000);  // longer than an Undo
    const told = await page.evaluate(() => window.told);
    check(`${name}: sent twice, no old failure`, posts === 2 && !told.some(t => t.includes("was not saved")), JSON.stringify([posts, told]));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};
const typeWhileSaving = async (page, form) => {
  let release, posts = 0;
  const held = new Promise(r => { release = r; });
  await page.route("**/api/answers*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    posts++;
    await held;
    return r.fulfill({ status: 500, json: { error: "disk full" } });
  });
  await page.locator(`${form} button[type=submit]`).click();
  await page.evaluate(() => snzRender()); // what opening Snooze does
  await page.locator(`${form} textarea`).press("x");
  await page.locator(`${form} textarea`).press("Control+Enter");
  await page.locator(`${form} input[name=c]`).nth(0).evaluate(el => el.click());
  release();
  await page.locator(`${form} .msg`, { hasText: "disk full" }).waitFor();
  check("the answer is sent once", posts === 1, String(posts));
  check("a failed save unlocks the answer", await page.locator(`${form} textarea`).isEditable() && await page.locator(`${form} input[name=c]`).nth(0).isEnabled());
};

// The same in Focus: leaves it while the answer is being saved, and opens it on another question.
const lateFocus = async (name, status, snooze = false, next = ids.onb) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let release;
    const held = new Promise(r => { release = r; }), asked = [], url = snooze ? "/api/inbox/snooze" : "/api/answers";
    page.on("dialog", d => { asked.push(d.message()); return d.accept(); });
    await page.route(`**${url}*`, async r => {
      if (r.request().method() !== "POST") return r.continue();
      await held;
      const at = new Date().toISOString();
      if (status !== 200) return r.fulfill({ status, json: { error: status === 409 ? "closed" : "disk full", resolvedAt: at } });
      return r.fulfill({ json: snooze ? { snooze: { until: new Date(Date.now() + 36e5).toISOString() } } : { [ids.retry]: { choice: "b", note: "", at } } });
    });
    await open(page, INBOX);
    await page.evaluate(id => focusOpen(id), ids.retry);
    if (snooze) { await page.click("#focus [data-fa=snooze]"); await page.locator("#focusSnz [data-fa=snz]").first().click(); }
    else { await page.locator("#focus .fc-opt").nth(1).click(); await page.click("#focus [data-fa=answer]"); }
    const was = await page.evaluate(() => FOCUS.sel);
    await page.locator("#fcNote").press("x");
    await page.locator("#focus .fc-opt").nth(0).click();
    const now = await page.evaluate(() => [FOCUS.sel, document.querySelector("#fcNote").value]);
    check(`${name}: the card takes no change until the reply`, now[0] === was && now[1] === "", JSON.stringify(now));
    await page.click("#focus [data-fa=exit]");
    check(`${name}: Exit says what happens`, snooze ? !asked.length : asked.join() === "Your answer is still being saved. Leave anyway?", JSON.stringify(asked));
    await page.evaluate(id => focusOpen(id), next);
    await page.locator("#focus .fc-opt").nth(1).click();
    await page.fill("#fcNote", NOTE);
    const reply = page.waitForResponse(r => r.url().includes(url) && r.request().method() === "POST");
    release();
    await reply;
    await page.waitForTimeout(500);
    const kept = await page.evaluate(() => [focusCur()?.id, FOCUS.sel, document.querySelector("#fcNote")?.value, document.querySelector("#fcMsg")?.textContent].join("|"));
    check(`${name}: the question on screen keeps its option and note`, kept === `${next}|1|${NOTE}|`, kept);
    if (status === 500) check(`${name}: a message says it was not saved`, (await page.locator("#toast").textContent()).includes("disk full"));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

// An answer this login may no longer give is not one it can lose.
const takenBack = async () => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    const asked = [];
    page.on("dialog", d => { asked.push(d.message()); return d.accept(); });
    await open(page, INBOX);
    await page.evaluate(id => focusOpen(id), ids.retry);
    await page.locator("#focus .fc-opt").nth(1).click();
    await page.evaluate(() => { window.tmWhyNot = () => "The owner took it back."; focusDraw(); });
    await page.click("#focus [data-fa=exit]");
    check("a question that became read only in Focus closes without asking", !asked.length && !(await page.evaluate(() => focusOn())), JSON.stringify(asked));
  } catch (e) {
    check("read only in Focus", false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

// What's new loads by itself: an answer typed before it arrives stays.
const lateNews = async (name, fails) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let release;
    const held = new Promise(r => { release = r; });
    await page.route("**/api/changelog*", async r => { await held; return fails ? r.fulfill({ status: 500, json: { error: "disk full" } }) : r.continue(); });
    await open(page, INBOX, false);
    const form = `#main form[data-form="${ids.retry}"]`;
    await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
    await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
    await page.fill(`${form} textarea`, NOTE);
    release();
    await page.waitForFunction(() => clLoaded);
    const kept = await page.evaluate(f => { const x = document.querySelector(f); return x && [x.querySelector("input[name=c]:checked")?.value, x.note.value, dirty].join("|"); }, form);
    check(`${name}: the answer being typed stays`, kept === `b|${NOTE}|true`, String(kept));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};
// The board asks for the roadmap: when its reply comes after the owner went back to the Inbox, the answer being typed stays.
// `discarded`: an option picked and discarded in the project drawer before that does not come back.
const lateRoadmap = async (name, discarded) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let release;
    const held = new Promise(r => { release = r; });
    await open(page, discarded ? PROJECT : INBOX);
    if (discarded) {
      const old = `#drawer form[data-form="${ids.retry}"]`;
      if (!await page.locator(old).count()) await page.locator(`#drawer [data-lever="${ids.retry}"]`).first().click();
      await page.locator(`${old} input[name=c]`).nth(1).check({ force: true });
      page.once("dialog", d => d.accept());
      await page.locator("#dwClose").click();
      await page.waitForFunction(() => !document.querySelector("#drawer").open);
    }
    await page.route("**/api/roadmap*", async r => { await held; return r.fulfill({ json: { items: [], cap: 99 } }); });
    const asked = page.waitForRequest("**/api/roadmap*");
    await page.evaluate(() => { location.hash = "#/all/projects/board"; });
    await asked;
    await page.evaluate(to => { location.hash = to; }, INBOX);
    const form = `#main form[data-form="${ids.retry}"]`;
    await page.locator(`#main [data-lever="${ids.retry}"]`).first().click();
    if (!discarded) await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
    await page.fill(`${form} textarea`, NOTE);
    release();
    await page.waitForFunction(() => DATA.roadmap?.cap === 99);
    const kept = await page.evaluate(f => { const x = document.querySelector(f); return x && [x.querySelector("input[name=c]:checked")?.value, x.note.value, dirty].join("|"); }, form);
    check(`${name}: the answer being typed stays`, kept === `${discarded ? "" : "b"}|${NOTE}|true`, String(kept));
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};
// The project is closed while its answer is being saved: a failure shows on the page, not in the closed project.
const failsAfterClosing = async () => {
  const name = "a save that fails after its project was closed";
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    let release;
    const held = new Promise(r => { release = r; });
    await page.route("**/api/answers*", async r => {
      if (r.request().method() !== "POST") return r.continue();
      await held;
      return r.fulfill({ status: 500, json: { error: "disk full" } });
    });
    await open(page, PROJECT);
    const form = `#drawer form[data-form="${ids.retry}"]`;
    if (!await page.locator(form).count()) await page.locator(`#drawer [data-lever="${ids.retry}"]`).first().click();
    await page.locator(`${form} input[name=c]`).nth(1).check({ force: true });
    await page.locator(`${form} button[type=submit]`).click();
    page.once("dialog", d => d.accept());
    await page.locator("#dwClose").click();
    await page.waitForFunction(() => !document.querySelector("#drawer").open);
    release();
    const shown = await page.locator("#toast", { hasText: "Your answer was not saved: disk full" }).waitFor({ timeout: 9000 }).then(() => true, () => false);
    check(`${name}: the page says so`, shown);
  } catch (e) {
    check(name, false, e.message.split("\n")[0]);
  } finally { await ctx.close(); }
};

const drawer = { at: PROJECT, root: "#drawer", still: () => { const d = document.querySelector("#drawer"); return d.open && !d.style.transform; } };
const closed = () => !document.querySelector("#drawer").open;
const onProtos = () => /\/proto(type)?s\b/.test(location.hash);  // the page shortens the address by itself
const onSite = () => document.querySelector("#drawer").open && location.hash.endsWith("/cards/p-site");
// The Factory PM panel with one reply in it: "Open acme roadmap" is its button, a link in the text goes to Policies.
const pm = {
  still: () => document.querySelector("#askPanel").open,
  open: async page => {
    if (await page.evaluate(() => askDlg.open)) return;
    await page.route("**/api/pm/talk*", r => r.fulfill({ json: { set: true, live: true, items: [{ id: "r1", kind: "pm-reply", at: new Date().toISOString(), text: "The acme roadmap draft is ready." },
      { id: "m1", kind: "pm-ping", at: new Date().toISOString(), text: "Morning run done: 1 ready." }] } }));
    await page.evaluate(() => askOpen({ kind: "pm" }));
    await page.waitForSelector("#askPm [data-pm-talk-act]");
  },
};
const swipe = async page => {
  const b = await page.locator("#dwBar .handle").boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2;
  await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.move(x, y + 200, { steps: 4 }); await page.mouse.up();
};
try {
  await Promise.all([
    leaves("the question's own row", { use: p => p.locator(`#main [data-lever="${ids.retry}"]`).first().click() }),
    leaves("another question", { use: p => p.locator(`#main [data-lever="${ids.onb}"]`).first().click() }),
    leaves("Open project in the question", { use: (p, form) => p.locator(form).getByText("Open project").click(), gone: () => location.hash.includes("p-sync") }),
  ]);
  await Promise.all([
    leaves("the prototype link in the question", { id: ids.welcome, use: (p, form) => p.locator(`${form} a[href*="/prototypes/"]`).first().click(), gone: onProtos }),
    leaves("the project drawer's Close", { ...drawer, use: p => p.click("#dwClose"), gone: closed }),
    leaves("a click outside the drawer", { ...drawer, use: p => p.mouse.click(5, 450), gone: closed }),
  ]);
  await Promise.all([
    leaves("Escape in the drawer", { ...drawer, use: p => p.keyboard.press("Escape"), gone: closed }),
    leaves("Next project in the drawer", { ...drawer, use: p => p.locator("#dwPrev:enabled, #dwNext:enabled").first().click(), gone: onSite }),
    leaves("another project in the drawer's strip", { ...drawer, use: p => p.locator('#dwStrip a[aria-current="false"]').first().click(), gone: onSite }),
  ]);
  await Promise.all([
    leaves("a swipe down on a phone", { ...drawer, width: 390, use: swipe, gone: closed }),
    leaves("Open roadmap in the PM panel", { still: pm.still, use: async p => { await pm.open(p); await p.locator("#askPm [data-pm-talk-act]", { hasText: "Open acme roadmap" }).click(); }, gone: () => !askDlg.open && location.hash.includes("/drafts") }),
    leaves("see Today in the PM panel", { still: pm.still, use: async p => { await pm.open(p); await p.locator("#askPm [data-pm-see-today]").click(); }, gone: () => !askDlg.open && location.hash.includes("/pm") }),
    leaves("a link in the PM panel", { still: pm.still, use: async p => { await pm.open(p); await p.evaluate(() => { document.querySelector("#testLink")?.remove(); document.querySelector("#askPm").insertAdjacentHTML("afterbegin", '<a id="testLink" href="#/all/settings/policies">Policies</a>'); document.querySelector("#testLink").click(); }); }, gone: () => !askDlg.open && location.hash.includes("/policies") }),
  ]);
  await Promise.all([
    focusLeaves("Exit in Focus", p => p.click("#focus [data-fa=exit]"), () => !focusOn()),
    focusLeaves("Escape in Focus", p => p.keyboard.press("Escape"), () => !focusOn()),
    focusLeaves("Next in Focus", p => p.click("#focus [data-fa=next]"), id => focusCur()?.id !== id),
    focusLeaves("the prototype link in Focus", p => p.locator("#focus a[data-pl-from]").first().click(), () => !focusOn() && /\/proto(type)?s\b/.test(location.hash), ids.welcome),
  ]);
  await Promise.all([
    focusLeaves("a link in a message over Focus", async p => { await p.evaluate(() => toast('Added. <a href="#/all/settings/policies">Policies</a>', true)); await p.locator("#toast a").click(); }, () => !focusOn() && location.hash.includes("/policies")),
    focusLeaves("Snooze in Focus", async p => { if (!(await p.evaluate(() => FOCUS.snz))) await p.click("#focus [data-fa=snooze]"); await p.locator("#focusSnz [data-fa=snz]").first().click(); }, id => focusCur()?.id !== id),
    takenBack(),
  ]);
  await Promise.all([
    stays("Snooze with an unsaved answer", snoozeRow),
    stays("fold Snoozed with an unsaved answer", foldSnoozed),
    stays("a redraw while an unchanged answer is being saved", redrawWhileSaving),
    stays("typing while the answer is being saved", typeWhileSaving),
    stays("the help and another page while the answer is being saved", helpAndBackWhileSaving),
    stays("a question closed while its answer was being saved, open again", closedAfterReopening),
    savedOnRetry(),
    stays("a save that fails under an open project", failsUnderProject(r => r.fulfill({ status: 500, json: { error: "disk full" } }))),
    stays("a save without an answer under an open project", failsUnderProject(r => r.abort())),
    lateSave("a save that ends late", 200),
    lateSave("a save refused late because the question was closed", 409),
    lateNews("What's new arrives late", false),
    lateNews("What's new fails late", true),
  ]);
  await Promise.all([
    failsAfterClosing(),
    lateRoadmap("the roadmap arrives late", false),
    lateRoadmap("the roadmap arrives late, after an option was discarded", true),
  ]);
  await Promise.all([
    lateFocus("a Focus save that ends late", 200),
    lateFocus("a Focus save refused late because the question was closed", 409),
    lateFocus("a Focus save that fails late", 500),
    lateFocus("a Focus snooze that ends late", 200, true),
    lateFocus("a Focus snooze that ends late, the same question open again", 200, true, ids.retry),
  ]);
} finally {
  await browser.close();
  cleanup();
}
if (problems.length) { console.error(`\n${problems.length} failed:\n${problems.join("\n")}`); process.exit(1); }
console.log("\nall unsaved-answer checks passed");
process.exit(0);
