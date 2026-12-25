// Playwright browser test for the Inbox Focus mode (cases c1 to c9): the queue (most blocked first, then the sooner
// deadline), the keys (1-4 then Enter, S, N, Esc), the end summary, the disabled states with Retry, the 390 px bar that
// stays at the bottom of a long card, and the viewer who can only read. Real signed Access logins reach the real server
// (see setup_focus_browser.py). It fails on any console error and any 4xx/5xx response nobody expected.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_focus_browser.mjs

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

const proc = spawn("python3", [path.join(__dirname, "setup_focus_browser.py")], {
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
const shot = async (page, name) => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name), fullPage: false }); };
const read = f => JSON.parse(fs.readFileSync(path.join(info.factoryHome, f), "utf8"));
const item = id => read("inbox.json").items.find(i => i.id === id);
const answers = () => { try { return read("answers.json"); } catch (_) { return {}; } };

// every login records its console errors and its 4xx/5xx responses; a test that forces one says so with expect()
const login = async (who, width = 1280, height = 900, opts = {}) => {
  const ctx = await browser.newContext({
    viewport: { width, height }, ...opts,
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
  });
  const page = await ctx.newPage();
  const errors = [], bad = [], posts = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", d => { errors.push(`unexpected dialog: ${d.message()}`); d.dismiss(); });
  page.on("response", r => { if (r.status() >= 400) bad.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`); });
  page.on("request", r => { if (r.method() === "POST") posts.push(new URL(r.url()).pathname); });
  // expect(): the next 4xx/5xx and console error are the ones this test caused
  const expect = () => { errors.length = 0; bad.length = 0; };
  return { ctx, page, errors, bad, posts, expect };
};
const go = async (page, delayTeam = 0) => {
  if (delayTeam) await page.route("**/api/team*", async r => { await new Promise(res => setTimeout(res, delayTeam)); r.continue(); });
  await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#main [data-focus-open]");
};
const teamReady = page => page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
const left = page => page.locator(".fc-left").innerText();
const cardId = page => page.locator(".fc-card").getAttribute("data-id");
// (no waitForFunction with an argument: the page's CSP refuses the string Playwright evaluates for it)
const nextCard = (page, id) => page.waitForSelector(`.fc-card[data-id="${id}"]`);
const cardGone = (page, id) => page.waitForSelector(`.fc-card:not([data-id="${id}"]), .fc-clear`);
const overflow = page => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const queue = page => page.evaluate(() => focusQueue().map(l => l.id));
const openFocus = async page => { await page.click("#main [data-focus-open]"); await page.waitForSelector("#focus .fc-head"); };
const clean = (name, l) => check(`${name}: console stays clean, no 4xx/5xx`, l.errors.length === 0 && l.bad.length === 0, [...l.errors, ...l.bad].join(" | "));

try {
  // ---------------- c9: 390 px, a long card ----------------
  const m = await login("olive", 390, 844, { hasTouch: true });
  await go(m.page);
  await teamReady(m.page);
  await m.page.tap("#main [data-focus-open]");
  await m.page.waitForSelector("#focus .fc-card");
  check("c9 390 px: the first card is the most blocked one", (await cardId(m.page)) === ids.top);
  const bar = async () => m.page.evaluate(() => [...document.querySelectorAll(".fc-acts .btn")].map(b => { const r = b.getBoundingClientRect(); return [b.dataset.fa, Math.round(r.top), Math.round(r.bottom), Math.round(r.left), Math.round(r.right)]; }));
  const before = await bar();
  const scrolls = await m.page.evaluate(() => { const b = document.querySelector(".fc-body"); return [b.scrollHeight, b.clientHeight]; });
  check("c9 the card is longer than the screen, so it scrolls", scrolls[0] > scrolls[1] + 100, scrolls.join("/"));
  check("c9 Snooze, Next and Answer are at the bottom of the screen", before.map(x => x[0]).join() === "snooze,next,answer" && before.every(x => x[2] <= 844 && x[2] >= 844 - 20 && x[3] >= 0 && x[4] <= 390), JSON.stringify(before));
  await shot(m.page, "03-card-390-top.png");
  await m.page.evaluate(() => { const b = document.querySelector(".fc-body"); b.scrollTop = b.scrollHeight; });
  const after = await bar();
  check("c9 they stay in place when the card is scrolled to its end", JSON.stringify(after) === JSON.stringify(before), JSON.stringify(after));
  check("c9 the last option and the note are reachable above the bar", await m.page.evaluate(() => document.querySelector("#fcNote").getBoundingClientRect().bottom <= document.querySelector(".fc-foot").getBoundingClientRect().top + 1));
  check("c9 nothing scrolls sideways", (await overflow(m.page)) <= 0 && (await m.page.evaluate(() => { const b = document.querySelector(".fc-body"); return b.scrollWidth - b.clientWidth; })) <= 0);
  await shot(m.page, "04-card-390-scrolled.png");
  await m.page.keyboard.press("2");
  check("c9 the keys still work at 390 px", (await m.page.locator(".fc-opt[aria-checked=true]").count()) === 1 && (await m.page.locator(".fc-opt").nth(1).getAttribute("aria-checked")) === "true");
  await m.page.tap(".fc-opt >> nth=2");
  check("c9 touch picks an option", (await m.page.locator(".fc-opt").nth(2).getAttribute("aria-checked")) === "true");
  await m.page.tap("[data-fa=snooze]");
  await m.page.waitForSelector("#focusSnz .fc-sheet");
  const sheet = await m.page.locator(".fc-sheet").boundingBox();
  check("c9 touch opens the snooze sheet, inside the screen", sheet.x >= 0 && sheet.x + sheet.width <= 390 && sheet.y + sheet.height <= 844, JSON.stringify(sheet));
  await shot(m.page, "05-snooze-sheet-390.png");
  await m.page.tap("[data-fa=snzx]");
  check("c9 Cancel closes the sheet and nothing is snoozed", (await m.page.locator("#focusSnz .fc-sheet").count()) === 0 && !item(ids.top).snooze);
  await m.page.tap("[data-fa=exit]");
  check("c9 Exit returns to the inbox, still without sideways scroll", (await m.page.locator("#focus .fc-head").count()) === 0 && (await overflow(m.page)) <= 0);
  clean("c9 390 px", m);
  await m.ctx.close();

  // ---------------- the viewer: read only ----------------
  const v = await login("vic");
  await go(v.page);
  await teamReady(v.page);
  await v.page.waitForFunction(() => !document.querySelector("#main [data-focus-open]")?.disabled);
  await openFocus(v.page);
  check("viewer: Focus shows the one item sent to read", (await left(v.page)) === "1 of 1 left" && (await cardId(v.page)) === ids.toVic);
  check("viewer: the card says it is read only", /viewer/i.test(await v.page.locator(".fc-ro").innerText()));
  check("viewer: no options, no note, no Snooze and no Answer", (await v.page.locator(".fc-opt, #fcNote, [data-fa=snooze], [data-fa=answer]").count()) === 0);
  check("viewer: Next is the only action", (await v.page.locator(".fc-acts .btn").count()) === 1);
  for (const key of ["1", "2", "Enter", "s", "S"]) await v.page.keyboard.press(key);
  check("viewer: keys 1, 2, Enter and S do nothing", (await v.page.locator("#focusSnz .fc-sheet").count()) === 0 && v.posts.length === 0 && !answers()[ids.toVic] && !item(ids.toVic).snooze, v.posts.join());
  check("viewer: the Inbox row's own rule is the same (no answer form)", await v.page.evaluate(() => dlViewer() && Boolean(tmWhyNot(DATA.levers.find(l => l.id === focusCur().id)))));
  await shot(v.page, "06-viewer-read-only.png");
  await v.page.keyboard.press("Escape");
  clean("viewer", v);
  await v.ctx.close();

  // ---------------- the owner: c1 to c7 ----------------
  const o = await login("olive");
  await go(o.page);
  await teamReady(o.page);
  await o.page.reload({ waitUntil: "load" });  // the first render runs before the page's ui/*.js files: it must not trip on them
  await o.page.waitForSelector("#main [data-focus-open]");
  await teamReady(o.page);
  check("c1 the Focus button is on the inbox and enabled", !(await o.page.locator("#main [data-focus-open]").isDisabled()));
  await shot(o.page, "00-inbox-focus-button-1280.png");
  await openFocus(o.page);
  check("c1 Focus opens one item with '10 of 10 left'", (await left(o.page)) === "10 of 10 left", await left(o.page));
  const box = await o.page.locator(".fc-card").boundingBox();
  check("c1 the card is full width (the overlay covers the page)", box.width >= 900 && (await o.page.locator("#focus").boundingBox()).width === 1280, JSON.stringify(box));
  check("c1 the first item is the one with the most agents, projects and PRs waiting", (await cardId(o.page)) === ids.top);
  check("c1 its chip names them", /Unblocks: 1 agent, 1 project, 2 PRs/.test(await o.page.locator(".fc-chips").innerText()), await o.page.locator(".fc-chips").innerText());
  const order = await queue(o.page);
  check("c1 the whole queue is ordered by what waits on each item", order.slice(0, 4).join() === [ids.top, ids.tieSoon, ids.tieLate, ids.tieNone].join(), order.join());
  check("c2 the first card has a 'why this is first' line", /Why this is first\. Most blocked first\. It unblocks 1 agent, 1 project, 2 PRs, the next item unblocks 2\./.test(await o.page.locator("#fcFirst").innerText()), await o.page.locator("#fcFirst").innerText());
  check("c2 the card shows the question, the context and the agent's note", (await o.page.locator(".fc-q").count()) === 1 && /Line 15/.test(await o.page.locator(".fc-ctx").innerText()) && /safe default/.test(await o.page.locator(".fc-agent").innerText()));
  const hints = (await o.page.locator(".fc-hints").innerText()).replace(/\s+/g, " ");
  check("the hint bar shows the keys", /1 - 4 pick/.test(hints) && /Enter answer/.test(hints) && /S snooze/.test(hints) && /N next/.test(hints) && /Esc exit/.test(hints), hints);
  await shot(o.page, "01-focus-card-1280.png");

  // c3: 2 then Enter records option 2 with the note
  await o.page.keyboard.press("2");
  check("c3 pressing 2 picks option 2", (await o.page.locator(".fc-opt").nth(1).getAttribute("aria-checked")) === "true");
  await o.page.fill("#fcNote", "Go with this one.");
  await o.page.keyboard.press("Escape");  // leaves the note; the card stays
  check("c3 Esc in the note leaves the note, not Focus", (await o.page.locator("#focus .fc-card").count()) === 1);
  await o.page.keyboard.press("Enter");
  await nextCard(o.page, ids.tieSoon);
  check("c3 the answer is recorded with the option and the note", answers()[ids.top]?.choice === "b" && answers()[ids.top]?.note === "Go with this one.", JSON.stringify(answers()[ids.top]));
  check("c3 the count drops by one and the next item shows", (await left(o.page)) === "9 of 10 left");
  check("c2 a tie goes to the sooner deadline, and says so", /Tie on 2, due sooner\. Due in 4 d, the next: due in 20 d/.test(await o.page.locator("#fcFirst").innerText()), await o.page.locator("#fcFirst").innerText());

  // c4: Enter with nothing picked
  await o.page.keyboard.press("Enter");
  check("c4 Enter with no option shows 'pick an option'", /pick an option/i.test(await o.page.locator("#fcMsg").innerText()), await o.page.locator("#fcMsg").innerText());
  check("c4 nothing was answered and the count is unchanged", !answers()[ids.tieSoon] && (await left(o.page)) === "9 of 10 left" && (await cardId(o.page)) === ids.tieSoon);

  // c5: snooze with 1 h, tonight, tomorrow and next week
  await o.page.keyboard.press("s");
  await o.page.waitForSelector("#focusSnz .fc-sheet");
  const sheetOpts = await o.page.locator(".fc-sheet .fc-opt .lbl").allInnerTexts();
  check("c5 S opens 1 h, Tonight, Tomorrow and Next week", sheetOpts.join() === "1 h,Tonight,Tomorrow,Next week", sheetOpts.join());
  check("c5 each shows when it comes back", (await o.page.locator(".fc-sheet .when").allInnerTexts()).every(t => /\d{1,2} \w{3}/.test(t)), (await o.page.locator(".fc-sheet .when").allInnerTexts()).join());
  await shot(o.page, "02-snooze-sheet-1280.png");
  const t0 = Date.now();
  await o.page.keyboard.press("1");
  await nextCard(o.page, ids.tieLate);
  const hour = Date.parse(item(ids.tieSoon).snooze.until) - t0;
  check("c5 1 h snoozes for an hour, through the Inbox's snooze", hour > 55 * 60e3 && hour < 65 * 60e3, String(hour));
  check("c5 the item left the queue (8 of 10 left)", (await left(o.page)) === "8 of 10 left");
  await o.page.keyboard.press("s");
  await o.page.waitForSelector("#focusSnz .fc-sheet");
  await o.page.click("#focusSnz [data-fa=snz][data-k='1']");  // Tonight, by click
  await nextCard(o.page, ids.tieNone);
  const tonight = Date.parse(item(ids.tieLate).snooze.until);
  check("c5 Tonight is this evening on the hour", tonight > t0 && tonight - t0 <= 24 * 36e5 && new Date(tonight).getUTCMinutes() === 0, item(ids.tieLate).snooze.until);
  const presets = await o.page.evaluate(() => snzPresets().map(p => p[1]));
  await o.page.keyboard.press("s");
  await o.page.waitForSelector("#focusSnz .fc-sheet");
  await o.page.keyboard.press("3");
  await nextCard(o.page, ids.f1);
  check("c5 Tomorrow comes back at 08:00 UTC tomorrow", item(ids.tieNone).snooze.until === `${presets[0]}T08:00:00Z`, item(ids.tieNone).snooze.until);
  await o.page.keyboard.press("s");
  await o.page.waitForSelector("#focusSnz .fc-sheet");
  await o.page.keyboard.press("Escape");
  check("c5 Esc closes the sheet first, Focus stays open", (await o.page.locator("#focusSnz .fc-sheet").count()) === 0 && (await o.page.locator("#focus .fc-card").count()) === 1);
  await o.page.keyboard.press("s");
  await o.page.waitForSelector("#focusSnz .fc-sheet");
  await o.page.keyboard.press("4");
  await nextCard(o.page, ids.f2);
  check("c5 Next week comes back at 08:00 UTC on Monday", item(ids.f1).snooze.until === `${presets[1]}T08:00:00Z` && new Date(presets[1]).getUTCDay() === 1, item(ids.f1).snooze.until);
  check("c5 the count shows what is left (5 of 10 left)", (await left(o.page)) === "5 of 10 left");

  // c6: N sends the item to the end; the count stays
  await o.page.keyboard.press("n");
  await nextCard(o.page, ids.f3);
  check("c6 N moves the item to the end of the queue", (await queue(o.page)).join() === [ids.f3, ids.f4, ids.f5, ids.f6, ids.f2].join(), (await queue(o.page)).join());
  check("c6 the count is unchanged", (await left(o.page)) === "5 of 10 left");
  await o.page.keyboard.press("n");
  await nextCard(o.page, ids.f4);
  check("c6 a second skip, still 5 left", (await left(o.page)) === "5 of 10 left");
  for (const id of [ids.f4, ids.f5, ids.f6]) {
    await o.page.keyboard.press("1");
    await o.page.keyboard.press("Enter");
    await cardGone(o.page, id);
  }
  check("c6 the skipped items come back last, saying so", (await cardId(o.page)) === ids.f3 || (await cardId(o.page)) === ids.f2);
  check("c6 the skipped card explains itself", /Skipped earlier/.test(await o.page.locator("#fcFirst").innerText()), await o.page.locator("#fcFirst").innerText());
  for (let i = 0; i < 2; i++) {
    const id = await cardId(o.page);
    await o.page.keyboard.press("1");
    await o.page.keyboard.press("Enter");
    await cardGone(o.page, id);
  }

  // c7: Inbox clear
  await o.page.waitForSelector(".fc-clear");
  const tallies = await o.page.locator(".fc-tallies b").allInnerTexts();
  check("c7 'Inbox clear' shows answered 6, snoozed 4, skipped 2", /Inbox clear/.test(await o.page.locator(".fc-clear h2").innerText()) && tallies.join() === "6,4,2", tallies.join());
  const back = await o.page.locator("#fcNextBack").innerText();
  const hh = new Date(item(ids.tieSoon).snooze.until).toISOString().slice(11, 16);
  check("c7 it says when the next snoozed item returns, with the time", back.includes(`${hh} UTC`) && back.includes("(Which region hosts the read replica?)"), back);
  check("c7 the answers reached the server", Object.keys(answers()).length === 6, Object.keys(answers()).join());
  await shot(o.page, "07-inbox-clear-1280.png");
  await o.page.keyboard.press("Escape");
  check("c7 Esc exits to the inbox", (await o.page.locator("#focus .fc-head").count()) === 0 && (await o.page.locator("#main .inbox").count()) === 1 && await o.page.locator("#focus").isHidden());
  const snz = await o.page.locator("#main .snz-h").innerText();
  check("c5 the Snoozed list shows the return time", /4/.test(snz) && snz.includes(`${hh} UTC`), snz);
  const listed = await o.page.locator("#main .snz-list").innerText().catch(() => "");
  check("c5 each snoozed row shows its own return time", listed.includes(`${hh} UTC`) && (listed.match(/back /g) || []).length === 4, JSON.stringify(listed));
  await o.page.locator("#main .snz-list").scrollIntoViewIfNeeded();
  await shot(o.page, "08-snoozed-list-1280.png");
  check("c8 with nothing waiting, Focus is disabled", await o.page.locator("#main [data-focus-open]").isDisabled());
  clean("owner", o);
  await o.ctx.close();

  // ---------------- c8: empty, loading, error and one item ----------------
  const e = await login("lina");
  await go(e.page);
  await teamReady(e.page);
  await e.page.waitForFunction(() => document.querySelector("#main [data-focus-open]")?.dataset.tip?.includes("Nothing waits"));
  check("c8 empty inbox: Focus is disabled and says why", await e.page.locator("#main [data-focus-open]").isDisabled() && /Nothing waits on you/.test(await e.page.locator("#main [data-focus-open]").getAttribute("data-tip")));
  await e.page.keyboard.press("f");
  check("c8 and no key opens it", (await e.page.locator("#focus .fc-head").count()) === 0);
  clean("empty member", e);
  await e.ctx.close();

  const s = await login("sam");
  await go(s.page, 1200);  // the roles arrive late: loading
  check("c8 loading: Focus is disabled while the roles load", await s.page.locator("#main [data-focus-open]").isDisabled() && /still loading/.test(await s.page.locator("#main [data-focus-open]").getAttribute("data-tip")));
  await shot(s.page, "09-loading-disabled-1280.png");
  await s.page.locator("#main [data-focus-open]:not([disabled])").waitFor();
  check("c8 it enables when they are in", !(await s.page.locator("#main [data-focus-open]").isDisabled()));
  await s.page.unroute("**/api/team*");

  s.expect();
  await s.page.route("**/api/inbox/open*", r => r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "boom" }) }));
  await s.page.evaluate(() => pollInbox());
  await s.page.waitForSelector(".focus-err");
  check("c8 error: Focus is disabled and Retry is offered", await s.page.locator("#main [data-focus-open]").isDisabled() && (await s.page.locator("[data-focus-retry]").count()) === 1 && /Could not load the inbox/.test(await s.page.locator(".focus-err").innerText()));
  await shot(s.page, "10-error-retry-1280.png");
  await s.page.unroute("**/api/inbox/open*");
  await s.page.click("[data-focus-retry]");
  await s.page.locator(".focus-err").waitFor({ state: "detached" });
  await s.page.locator("#main [data-focus-open]:not([disabled])").waitFor();
  check("c8 Retry loads the inbox again and Focus is back", true);
  s.errors.length = 0; s.bad.length = 0;  // the 500 above was forced

  await openFocus(s.page);
  check("c8 one item only: '1 of 1 left'", (await left(s.page)) === "1 of 1 left", await left(s.page));
  check("member: the queue is only what the Inbox lets this member answer", (await queue(s.page)).join() === ids.forSam, (await queue(s.page)).join());
  check("member: Snooze is off, with the Inbox's reason (only the owner snoozes)", await s.page.locator("[data-fa=snooze]").isDisabled() && /Only the owner can snooze/.test(await s.page.locator("[data-fa=snooze]").getAttribute("data-tip")));
  await s.page.keyboard.press("s");
  check("member: S opens nothing", (await s.page.locator("#focusSnz .fc-sheet").count()) === 0 && /owner/.test(await s.page.locator("#fcMsg").innerText()));
  await s.page.keyboard.press("n");
  check("c8 a single item skipped stays, still 1 of 1", (await left(s.page)) === "1 of 1 left" && (await cardId(s.page)) === ids.forSam);
  await s.page.keyboard.press("3");
  await s.page.keyboard.press("Enter");
  await s.page.waitForSelector(".fc-clear");
  check("member: the PM's answer is saved by the PM", answers()[ids.forSam]?.choice === "c" && answers()[ids.forSam]?.by?.name === "Sam Rivera", JSON.stringify(answers()[ids.forSam]));
  check("member: the end summary counts 1 answered, 0 snoozed, 1 skipped, nothing snoozed to come back", (await s.page.locator(".fc-tallies b").allInnerTexts()).join() === "1,0,1" && /Nothing is snoozed/.test(await s.page.locator("#fcNextBack").innerText()));
  await s.page.click("[data-fa=exit]");
  clean("member", s);
  await s.ctx.close();
} catch (err) {
  problems.push(`test crashed: ${err.stack || err}`);
  console.log(err.stack || err);
} finally {
  await browser.close();
  cleanup();
}

if (problems.length) {
  console.error(`\n${problems.length} problem(s):\n- ` + problems.join("\n- "));
  process.exit(1);
}
console.log("\nall focus browser checks passed");
