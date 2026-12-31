// Playwright browser test for the Inbox search box and inbox item links (prototype f9, cases c11 to c18 and c20; c19,
// the Cloudflare Access sign-in, is manual). It runs the real server and page from setup_inbox_find_browser.py with
// real signed Access logins: the owner searches and opens links, the viewer and the member are refused /i/<id>.
// It also checks the 390 px layout and saves screenshots with SHOTS_DIR.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_find_browser.mjs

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
const host = new URL(info.url).origin;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) { problems.push(`${name}: ${extra}`); console.log(`  FAIL ${name} ${extra}`); }
  else console.log(`  ok  ${name}`);
};
const shot = async (page, name) => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name), fullPage: false }); };

const context = (who, width = 1440, height = 900) => browser.newContext({
  viewport: { width, height },
  extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
});
const watch = page => {
  const errors = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  return errors;
};
const inbox = async (who, width, height) => {
  const ctx = await context(who, width, height);
  await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: host });
  const page = await ctx.newPage();
  const errors = watch(page);
  await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
  await page.waitForSelector("#ibFind");
  return { ctx, page, errors };
};
const search = async (page, q) => {
  await page.fill("#ibFind", q);
  await page.waitForFunction(q => document.querySelector("#ibFind")?.value === q && (document.querySelector(".find-h,.find-none") || !q), q);
};
const results = page => page.$$eval("#main [data-find-open]", bs => bs.map(b => ({
  id: b.dataset.findOpen, why: b.querySelector(".find-why")?.innerText || "", marks: [...b.closest(".ib").querySelectorAll("mark")].map(m => m.innerText),
})));
const cardId = page => page.locator("#focus .fc-card").getAttribute("data-id");
const exitFocus = async page => { await page.keyboard.press("Escape"); await page.waitForSelector("#focus", { state: "hidden" }); };

try {
  const o = await inbox("olive");
  const { page } = o;

  // c11: an id in any form, or a pasted link, lists that item first, 'Matched item id' with its tab; Enter opens Focus
  for (const q of ["a3701", "A3701", "#3701", "3701", `${host}/i/a3701`]) {
    await search(page, q);
    const r = await results(page);
    check(`c11 '${q}' lists a3701 first, matched by id in Waiting on me`, r[0]?.id === ids.retry && /Matched item id · in Waiting on me/.test(r[0].why), JSON.stringify(r[0]));
  }
  await shot(page, "f9-01-search-id-1440.png");
  await page.focus("#ibFind");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#focus .fc-card");
  check("c11 Enter opens the first match in Focus", (await cardId(page)) === ids.retry, await cardId(page));
  check("c11 Focus says it was opened from search", /Opened from search/.test(await page.locator("#fcFirst").innerText()));
  await exitFocus(page);
  check("c11 Exit puts the caret back in the search box", await page.evaluate(() => document.activeElement?.id === "ibFind"));

  // c12: digits shared by several ids list every one, waiting before snoozed, delegated and answered, whatever the pill
  await page.evaluate(() => { location.hash = hrefOf("beta", "inbox", "waiting"); });
  await page.waitForSelector("#ibFind");
  await search(page, "37");
  const all = await results(page);
  const order = all.map(r => r.id);
  const pos = id => order.indexOf(id);
  check("c12 '37' lists every item, also from the other product's pill", Object.values(ids).every(id => order.includes(id)), order.join());
  check("c12 waiting before snoozed before delegated before answered",
    pos(ids.retry) < pos(ids.snz) && pos(ids.snz) < pos(ids.sent) && pos(ids.sent) < pos(ids.done) && pos(ids.sent) < pos(ids.closed), order.join());
  const whyOf = id => all.find(r => r.id === id)?.why || "";
  check("c12 each result names its tab", /Waiting on me/.test(whyOf(ids.snz)) && /Delegated/.test(whyOf(ids.sent)) && /Decisions/.test(whyOf(ids.closed)),
    [whyOf(ids.snz), whyOf(ids.sent), whyOf(ids.closed)].join(" | "));
  check("c12 the digits are highlighted in each id", all.every(r => r.marks.includes("37")), JSON.stringify(all.map(r => r.marks)));
  const chipGap = await page.evaluate(() => {  // the id chip reads 'a3701', not 'a 37 01': no flex gap around the mark
    const m = document.querySelector(".idc mark"), before = m?.previousSibling;
    if (!m || !before) return "no mark with text before it";
    const r = document.createRange(); r.selectNodeContents(before);
    return m.getBoundingClientRect().left - r.getBoundingClientRect().right;
  });
  check("c12 the highlighted id reads as one word", typeof chipGap === "number" && Math.abs(chipGap) < 1, String(chipGap));
  await shot(page, "f9-02-search-digits-1440.png");

  // c13: prototype and project names, highlighted
  await search(page, "welcome");
  let r = await results(page);
  check("c13 'welcome' finds the item about the 'Welcome screen' prototype", r.length === 1 && r[0].id === ids.welcome && /Matched prototype name/.test(r[0].why) && r[0].marks.join() === "Welcome", JSON.stringify(r));
  await search(page, "onboarding");
  r = await results(page);
  check("c13 'onboarding' finds the item in project 'Onboarding'", r.length === 1 && r[0].id === ids.onb && /Matched project name/.test(r[0].why) && r[0].marks.join() === "Onboarding", JSON.stringify(r));
  // the prototype name comes from the prototype the row's chip links, also when the ask names it the way the factory
  // writes one ("Prototype <id> v<N>, case <c>"), and the search label does not restyle that chip
  const fp = await page.evaluate(() => {
    const p = DATA.protos[0];
    return findProto({ title: "A case failed", context: `Prototype ${p.id} v2, case c12: it did not match.` })?.name === (p.feature || p.id);
  });
  check("c13 a 'Prototype <id> v<N>, case <c>' ask is found by its prototype name", fp);
  await search(page, "");
  await page.evaluate(() => { location.hash = hrefOf("all", "inbox", "waiting"); });
  await page.waitForSelector("#main a.pchip");
  const chip = await page.$eval("#main a.pchip", a => { const s = getComputedStyle(a); return `${s.fontSize} ${s.marginLeft}`; });
  check("c13 the row's prototype chip keeps its own style", chip === "11.5px 0px", chip);

  // Back to the item from a prototype opened in Focus lands on the open item, not on the search results
  await search(page, "welcome");
  await page.press("#ibFind", "Enter");
  await page.waitForSelector("#focus a[data-pl-from]");
  await page.click("#focus a[data-pl-from]");
  await page.waitForSelector("[data-pl-back]");
  await page.click("[data-pl-back]");
  await page.waitForSelector(`#main .ib[data-id="${ids.welcome}"]`);
  const back = await page.evaluate(id => ({ q: document.querySelector("#ibFind")?.value, open: !!document.querySelector(`#main .ib.open[data-id="${id}"]`) }), ids.welcome);
  check("Back to the item clears the search and opens the item", back.q === "" && back.open, JSON.stringify(back));

  // c14: titles, any case, in every tab; a stronger match is listed once, before title-only matches
  await search(page, "RETRY");
  r = await results(page);
  check("c14 'RETRY' finds both titles, the answered one too", r.map(x => x.id).join() === [ids.retry, ids.done].join() && r.every(x => /Matched title/.test(x.why) && x.marks.join() === "Retry"), JSON.stringify(r));
  await search(page, "sync");
  r = await results(page);
  const syncIds = r.map(x => x.id);
  check("c14 an item matched by project and title is listed once, under the project", new Set(syncIds).size === syncIds.length && r.filter(x => x.id === ids.retry).length === 1 && /Matched project name/.test(r.find(x => x.id === ids.retry).why), JSON.stringify(r));
  check("c14 stronger matches come before title-only matches", r.findIndex(x => /Matched title/.test(x.why)) === -1 || r.findIndex(x => /Matched title/.test(x.why)) > r.findLastIndex(x => !/Matched title/.test(x.why)), JSON.stringify(r));

  // c15: no match says what search looks at and offers Clear; Esc clears and the normal list comes back
  await search(page, "zebra");
  const none = await page.locator(".find-none").innerText();
  check("c15 no match says so and explains what search looks at", /No item matches “zebra”/.test(none) && /ids/.test(none) && /titles/.test(none) && /prototype names/.test(none) && /project names/.test(none), none);
  await shot(page, "f9-03-no-match-1440.png");
  await page.click(".find-none [data-find-clear]");
  await page.waitForSelector(".find-none", { state: "detached" });
  check("c15 Clear empties the box and the list comes back", (await page.inputValue("#ibFind")) === "" && (await page.locator("#main [data-focus-row]").count()) > 0);
  await search(page, "zebra");
  await page.focus("#ibFind");
  await page.keyboard.press("Escape");
  await page.waitForSelector(".find-none", { state: "detached" });
  check("c15 Esc in the box clears it too", (await page.inputValue("#ibFind")) === "" && (await page.locator("#main [data-focus-row]").count()) > 0);

  // c20: the id chip copies the link and a toast shows it; Copy link and L in Focus do the same
  await page.evaluate(() => { location.hash = hrefOf("all", "inbox", "waiting"); });
  await page.waitForSelector(`#main [data-copy-link="${ids.retry}"]`);
  await page.click(`#main [data-copy-link="${ids.retry}"]`);
  const want = `${host}/i/${ids.retry}`;
  await page.waitForFunction(w => document.querySelector(".toast")?.innerText.includes(w), want);
  check("c20 the id chip copies the link", (await page.evaluate(() => navigator.clipboard.readText())) === want);
  check("c20 the id chip did not open Focus", await page.locator("#focus").isHidden());
  await page.evaluate(() => navigator.clipboard.writeText(""));
  await page.click(`#main [data-focus-row="${ids.retry}"]`);
  await page.waitForSelector("#focus .fc-card");
  await page.click("#focus [data-copy-link]");
  await page.waitForFunction(() => document.querySelector(".toast")?.innerText.includes("Link copied"));
  check("c20 Copy link in Focus copies the item on screen", (await page.evaluate(() => navigator.clipboard.readText())) === `${host}/i/${await cardId(page)}`);
  await page.evaluate(() => navigator.clipboard.writeText(""));
  await page.locator("#focus .fc-card").focus();
  await page.keyboard.press("l");
  await page.waitForFunction(() => navigator.clipboard.readText().then(t => t.includes("/i/")));
  check("c20 L in Focus copies it", (await page.evaluate(() => navigator.clipboard.readText())) === `${host}/i/${await cardId(page)}`);
  await exitFocus(page);
  check("owner page: console stays clean", o.errors.length === 0, o.errors.join(" | "));
  await o.ctx.close();

  // c16: /i/<id> of a waiting, snoozed or delegated item opens Focus on it first, with a note; the queue follows
  const link = async (who, id, width = 1440, height = 900) => {
    const ctx = await context(who, width, height);
    const page = await ctx.newPage();
    const errors = watch(page);
    const res = await page.goto(`${info.url}i/${id}`, { waitUntil: "domcontentloaded" });
    return { ctx, page, errors, res };
  };
  for (const [name, id, note] of [["waiting", ids.retry, /Opened from a link\. The rest of the queue follows/],
    ["snoozed", ids.snz, /Opened from a link\. It was snoozed until .+; answering it now ends the snooze/],
    ["delegated", ids.sent, /Opened from a link\. You sent it to Sam Rivera \(back .+\)\. Answering it yourself takes it back/]]) {
    const l = await link("olive", id);
    await l.page.waitForSelector("#focus .fc-card");
    check(`c16 ${name}: Focus opens on the item`, (await cardId(l.page)) === id, await cardId(l.page));
    const first = await l.page.locator("#fcFirst").innerText();
    check(`c16 ${name}: it says it was opened from a link`, note.test(first), first);
    check(`c16 ${name}: the address no longer asks to open it`, !new URL(l.page.url()).searchParams.has("open"), l.page.url());
    await l.page.keyboard.press("n");
    await l.page.waitForFunction(id => document.querySelector("#focus .fc-card")?.dataset.id !== id, id);
    check(`c16 ${name}: the rest of the queue follows`, [ids.retry, ids.welcome, ids.onb].includes(await cardId(l.page)), await cardId(l.page));
    if (name === "snoozed") await shot(l.page, "f9-04-link-snoozed-1440.png");
    check(`c16 ${name}: console stays clean`, l.errors.length === 0, l.errors.join(" | "));
    await l.ctx.close();
  }

  // c17: an answered item shows a read-only card; an unknown id opens nothing
  for (const [name, id] of [["answered, still on the page", ids.done], ["answered and closed", ids.closed]]) {
    const l = await link("olive", id);
    await l.page.waitForSelector("#focus .fc-done");
    const text = await l.page.locator("#focus").innerText();
    const note = name.includes("closed") ? "Nobody clicks it." : "Five tries is plenty.";
    const choice = name.includes("closed") ? "Retry twice, then alert" : "Retry until it works";
    check(`c17 ${name}: a read-only card with the choice, the note and when`, text.includes(choice) && text.includes(note) && /You answered \w{3} \d+ \w{3}, \d\d:\d\d/.test(text), text);
    check(`c17 ${name}: nothing on it can answer`, (await l.page.locator("#focus .fc-opt, #focus [data-fa=answer], #fcNote").count()) === 0);
    check(`c17 ${name}: Open in Decisions and Focus on what waits`, /Open in Decisions/.test(text) && /Focus on what waits \(3\)/.test(text), text);
    if (name.includes("closed")) {
      await shot(l.page, "f9-05-link-answered-1440.png");
      await l.page.click("#focus [data-fa=rest]");
      await l.page.waitForSelector("#focus .fc-opt");
      check("c17 Focus on what waits starts the queue", [ids.retry, ids.welcome, ids.onb].includes(await cardId(l.page)));
      await l.page.click("#focus [data-fa=exit]");
    } else {
      await l.page.click("#focus [data-fa=decisions]");
      await l.page.waitForFunction(() => /today\/decisions/.test(location.hash) && document.querySelector("#focus").hidden);
      check("c17 Open in Decisions goes to Today > Decisions", true);
    }
    check(`c17 ${name}: console stays clean`, l.errors.length === 0, l.errors.join(" | "));
    await l.ctx.close();
  }
  // a page answer with no choice (only a note) given by a worker reads like the decision log, never "undefined"
  {
    const l = await link("olive", ids.done);
    await l.page.waitForSelector("#focus .fc-done");
    await l.page.evaluate(id => { delete answers[id].choice; answers[id].by = { name: "Wes", worker: true }; focusLink(id, "link"); }, ids.done);
    const text = await l.page.locator("#focus .fc-done").innerText();
    check("c17 a worker's page answer with only a note names the worker and shows the note as the decision", /Wes answered .*\d: Five tries is plenty\./.test(text) && !/undefined/.test(text), text);
    await l.ctx.close();
  }
  const miss = await link("olive", "a9999");
  await miss.page.waitForSelector("#focus .fc-clear h2");
  const mt = await miss.page.locator("#focus").innerText();
  check("c17 an unknown id says 'No inbox item a9999' and opens nothing", /No inbox item a9999/.test(mt) && (await miss.page.locator("#focus .fc-card").count()) === 0, mt);
  await shot(miss.page, "f9-06-link-missing-1440.png");
  await miss.page.click("#focus [data-fa=find]");
  await miss.page.waitForFunction(() => document.querySelector("#ibFind")?.value === "9999");
  check("c17 Search the inbox for 9999 fills the search box", true);
  await miss.ctx.close();

  // c18: a viewer or a member gets a page that names nothing of the item; the API gives them nothing either
  for (const who of ["vic", "sam"]) {
    const l = await link(who, ids.sent);
    const body = await l.res.text();
    check(`c18 ${who}: /i/<id> answers 403`, l.res.status() === 403, String(l.res.status()));
    check(`c18 ${who}: the page says the link is for the owner`, /This link is for the owner/.test(body) && body.includes(`${who}@example.com`), body);
    check(`c18 ${who}: no title or content of the item`, !/Which region|replica|Plain context|Pick one/.test(body), body);
    const api = await l.ctx.request.get(`${info.url}api/inbox/item?id=${ids.sent}`);
    const apiText = await api.text();
    check(`c18 ${who}: the item API refuses with no item data`, api.status() === 403 && !/Which region|replica|Plain context/.test(apiText), `${api.status()} ${apiText}`);
    if (who === "vic") await shot(l.page, "f9-07-viewer-refused-1440.png");
    await l.ctx.close();
  }

  // a pinned item leaves Focus when it is snoozed (S) or, when it was already snoozed, skipped (N); it never comes back
  {
    const l = await link("olive", ids.onb);
    await l.page.waitForSelector("#focus .fc-card");
    await l.page.keyboard.press("s");
    await l.page.waitForSelector("#focusSnz .fc-opt");
    await l.page.keyboard.press("1");
    await l.page.waitForFunction(id => document.querySelector("#focus .fc-card")?.dataset.id !== id, ids.onb);
    check("snoozing the item opened from a link moves Focus on", (await cardId(l.page)) !== ids.onb, await cardId(l.page));
    await l.ctx.close();
    const z = await link("olive", ids.snz);
    await z.page.waitForSelector("#focus .fc-card");
    const before = await z.page.locator(".fc-left").innerText();
    await z.page.keyboard.press("n");
    await z.page.waitForFunction(id => document.querySelector("#focus .fc-card")?.dataset.id !== id, ids.snz);
    const toastText = await z.page.locator(".toast").innerText();
    check("Next on a snoozed item from a link says it leaves Focus", /not in your queue, so it leaves Focus/.test(toastText), toastText);
    const after = await z.page.locator(".fc-left").innerText();
    const total = t => Number(/of (\d+)/.exec(t)?.[1]);
    check("and the queue total drops by one", total(after) === total(before) - 1, `${before} -> ${after}`);
    for (let i = 0; i < 4; i++) {
      if (!(await z.page.locator("#focus .fc-card").count())) break;
      check("the skipped snoozed item does not come back", (await cardId(z.page)) !== ids.snz, await cardId(z.page));
      await z.page.keyboard.press("n");
      await z.page.waitForTimeout(150);
    }
    await z.ctx.close();
  }

  // phone: the search box, a result row and the link card fit 390 px
  const m = await inbox("olive", 390, 844);
  await search(m.page, "37");
  const wide = await m.page.evaluate(() => document.documentElement.scrollWidth);
  check("390 px: search results do not scroll sideways", wide <= 390, String(wide));
  const box = await m.page.locator("#ibFind").boundingBox();
  check("390 px: the search box is at least 44 px tall", box.height >= 44, JSON.stringify(box));
  await shot(m.page, "f9-08-search-390.png");
  await m.ctx.close();
  const ml = await link("olive", ids.snz, 390, 844);
  await ml.page.waitForSelector("#focus .fc-card");
  const fw = await ml.page.evaluate(() => document.querySelector("#focus").scrollWidth);
  check("390 px: Focus from a link does not scroll sideways", fw <= 390, String(fw));
  await shot(ml.page, "f9-09-link-390.png");
  await ml.ctx.close();
  const vl = await link("vic", ids.sent, 390, 844);
  await shot(vl.page, "f9-10-viewer-refused-390.png");
  await vl.ctx.close();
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
console.log("\nall inbox search and item link browser checks passed");
