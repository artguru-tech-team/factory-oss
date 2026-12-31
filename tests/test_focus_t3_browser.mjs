// Playwright browser test for Open in T3 in the Inbox Focus mode (prototype f8, cases c1 to c7): the footer button opens
// the item's session in a new tab at the Inbox row's address, T does the same, an item with no session or a closed one
// shows it greyed with a note, Next moves it to the next item's session, and without T3 there is no button and no hint.
// It reuses setup_focus_browser.py with FOCUS_T3=1 (T3's environment id, session t-late closed). c8 (phone width) is
// manual; this test also checks that the footer buttons do not overlap at 390 px and saves screenshots with SHOTS_DIR.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_focus_t3_browser.mjs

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
  env: { ...process.env, PYTHONPATH: repoRoot, FOCUS_T3: "1" },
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

const login = async (width, height) => {
  const ctx = await browser.newContext({
    viewport: { width, height },
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive },
  });
  // the T3 thread page is not part of this test: answer the new tab locally, and count what opened
  const opened = [];
  await ctx.route("**/threads/env-test/**", r => r.fulfill({ status: 200, contentType: "text/html", body: "<title>T3</title>" }));
  ctx.on("page", p => opened.push(p));
  const page = await ctx.newPage();
  const errors = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#main [data-focus-open]");
  await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
  await page.locator("#main [data-focus-open]:not([disabled])").waitFor();
  return { ctx, page, opened, errors };
};
// the href of the Inbox row's own Open in T3 button for an item
const rowHref = (page, id) => page.locator("#main .ib", { has: page.locator(`[data-focus-row="${id}"]`) }).locator("a.t3b").getAttribute("href");
const cardId = page => page.locator("#focus .fc-card").getAttribute("data-id");
const openOn = async (page, id) => {
  if (await page.locator("#focus .fc-head").count()) await page.keyboard.press("Escape");
  await page.evaluate(id => focusOpen(id), id);
  await page.waitForFunction(id => document.querySelector("#focus .fc-card")?.dataset.id === id, id);
};
// the next tab that opens, or null after a short wait
const nextTab = async (o, act) => {
  const n = o.opened.length;
  await act();
  for (let i = 0; i < 20 && o.opened.length === n; i++) await o.page.waitForTimeout(100);
  if (o.opened.length === n) return null;
  const t = o.opened[o.opened.length - 1];
  await t.waitForLoadState("domcontentloaded");
  const url = t.url();
  await t.close();
  return url;
};

try {
  const o = await login(1280, 900);
  const topHref = await rowHref(o.page, ids.top);
  const soonHref = await rowHref(o.page, ids.tieSoon);
  check("setup: the Inbox rows link their sessions", /\/threads\/env-test\/t-top$/.test(topHref || "") && /\/threads\/env-test\/t-soon$/.test(soonHref || ""), `${topHref} ${soonHref}`);

  // c1: the button opens the item's session in a new tab, at the Inbox row's address
  await o.page.click("#main [data-focus-open]");
  await o.page.waitForSelector("#focus .fc-card");
  check("c1 Focus shows the item with an open session first", (await cardId(o.page)) === ids.top, await cardId(o.page));
  const btn = o.page.locator("#fcT3");
  check("c1 Open in T3 is a link to a new tab at the Inbox row's address",
    (await btn.evaluate(b => b.tagName)) === "A" && (await btn.getAttribute("href")) === topHref
      && (await btn.getAttribute("target")) === "_blank" && /noopener/.test(await btn.getAttribute("rel")) && /Open in T3/.test(await btn.innerText()));
  await shot(o.page, "t3-01-open-1280.png");
  const u1 = await nextTab(o, () => btn.click());
  check("c1 pressing it opens that session in a new tab", u1 === topHref, String(u1));
  check("c1 Focus stays on the same item", (await cardId(o.page)) === ids.top);

  // c2: the T key opens the same session
  await o.page.locator("#focus .fc-card").focus();
  const u2 = await nextTab(o, () => o.page.keyboard.press("t"));
  check("c2 T opens the same session in a new tab", u2 === topHref, String(u2));
  // Enter on the focused link opens it and does not answer the item, even with an option picked
  await o.page.keyboard.press("1");
  await o.page.locator("#fcT3").focus();
  const uE = await nextTab(o, () => o.page.keyboard.press("Enter"));
  check("c2 Enter on the focused Open in T3 opens the session", uE === topHref, String(uE));
  check("c2 Enter on the focused Open in T3 does not answer the item", (await cardId(o.page)) === ids.top, await cardId(o.page));
  await o.page.locator("#focus .fc-card").focus();
  check("c2 the hints list T", /T\s*open in T3/.test(await o.page.locator("#focus .fc-hints").innerText()));

  // c5: Next moves the button to the next item's session
  o.page.removeAllListeners("dialog");
  o.page.once("dialog", d => d.accept());  // the picked option is not saved: Next asks first
  await o.page.keyboard.press("n");
  await o.page.waitForFunction(id => document.querySelector("#focus .fc-card")?.dataset.id !== id, ids.top);
  check("c5 Next shows the next item (its own session)", (await cardId(o.page)) === ids.tieSoon, await cardId(o.page));
  const h5 = await o.page.locator("#fcT3").getAttribute("href");
  check("c5 Open in T3 now points to the new item's session, not the previous one", h5 === soonHref && h5 !== topHref, h5);
  const u5 = await nextTab(o, () => o.page.keyboard.press("t"));
  check("c5 and T opens the new session", u5 === soonHref, String(u5));

  // c3: no session yet: greyed, not clickable, with the note
  await openOn(o.page, ids.f3);
  const dis = o.page.locator("#fcT3");
  check("c3 Open in T3 is greyed out and not a link",
    (await dis.evaluate(b => b.tagName)) !== "A" && (await dis.getAttribute("aria-disabled")) === "true" && (await dis.getAttribute("href")) === null
      && Number(await dis.evaluate(b => getComputedStyle(b).opacity)) < 0.6);
  check("c3 it shows the note 'No T3 session yet'", (await o.page.locator("#fcT3note").innerText()) === "No T3 session yet");
  await shot(o.page, "t3-02-no-session-1280.png");
  const u3 = await nextTab(o, () => dis.click({ force: true }));  // force: Playwright already refuses an aria-disabled target
  check("c3 clicking it opens nothing", u3 === null, String(u3));

  // c6: T with no session: nothing opens, the card says why
  await o.page.locator("#focus .fc-card").focus();
  const u6 = await nextTab(o, () => o.page.keyboard.press("t"));
  check("c6 T opens nothing", u6 === null, String(u6));
  check("c6 the card says there is nothing to open in T3", /nothing to open in T3 for this item/.test(await o.page.locator("#fcMsg").innerText()), await o.page.locator("#fcMsg").innerText());

  // c4: the session is closed in T3
  await openOn(o.page, ids.tieLate);
  check("c4 Open in T3 is greyed out with the note 'Session closed in T3'",
    (await o.page.locator("#fcT3").getAttribute("aria-disabled")) === "true" && (await o.page.locator("#fcT3note").innerText()) === "Session closed in T3");
  const u4 = await nextTab(o, () => o.page.keyboard.press("t"));
  check("c4 and T opens nothing", u4 === null && /Session closed in T3: there is nothing to open/.test(await o.page.locator("#fcMsg").innerText()), String(u4));
  await shot(o.page, "t3-03-closed-1280.png");

  // c7: T3 not installed or its address unreadable: the build sends DATA.t3 = null
  await o.page.keyboard.press("Escape");
  await o.page.evaluate(() => { DATA.t3 = null; renderPreservingDraft(); });
  check("c7 setup: the Inbox rows have no Open in T3 either", (await o.page.locator("#main .t3b").count()) === 0);
  await openOn(o.page, ids.top);
  check("c7 no Open in T3 button in Focus", (await o.page.locator("#focus #fcT3, #focus .fc-t3").count()) === 0);
  check("c7 no T hint", !/open in T3/i.test(await o.page.locator("#focus .fc-hints").innerText()));
  const u7 = await nextTab(o, () => o.page.keyboard.press("t"));
  check("c7 T does nothing", u7 === null && (await o.page.locator("#fcMsg").innerText()) === "", String(u7));
  check("console stays clean", o.errors.length === 0, o.errors.join(" | "));
  await o.ctx.close();

  // c8 is manual; at 390 px the footer buttons and the note must not overlap
  const m = await login(390, 844);
  for (const [id, name] of [[ids.top, "open"], [ids.f3, "no-session"]]) {
    await openOn(m.page, id);
    const boxes = await m.page.evaluate(() => [...document.querySelectorAll("#focus .fc-acts > .btn, #fcT3, #fcT3note")].map(b => { const r = b.getBoundingClientRect(); return { n: b.id || b.dataset.fa, l: r.left, r: r.right, t: r.top, b: r.bottom }; }));
    const hit = (a, b) => a.l < b.r - 0.5 && b.l < a.r - 0.5 && a.t < b.b - 0.5 && b.t < a.b - 0.5;
    const overlaps = boxes.flatMap((a, i) => boxes.slice(i + 1).filter(b => hit(a, b)).map(b => `${a.n}/${b.n}`));
    const inView = boxes.every(b => b.l >= 0 && b.r <= 390 && b.b <= 844);
    check(`390 px (${name}): the footer buttons and the note do not overlap and fit the screen`, !overlaps.length && inView, overlaps.join() || JSON.stringify(boxes));
    const t3h = boxes.find(b => b.n === "fcT3"), nh = boxes.find(b => b.n === "next");
    check(`390 px (${name}): Open in T3 is as tall as Next`, Math.abs((t3h.b - t3h.t) - (nh.b - nh.t)) < 1, JSON.stringify([t3h, nh]));
    await shot(m.page, `t3-04-${name}-390.png`);
  }
  check("390 px: console stays clean", m.errors.length === 0, m.errors.join(" | "));
  await m.ctx.close();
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
console.log("\nall focus T3 browser checks passed");
