// Playwright browser test for f10: inbox lines get a stronger lime accent the longer they wait on your answer.
// Each check names the acceptance case it proves (c11 to c19 of the f10 prototype).
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_age_browser.mjs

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
const serveInbox = (env = {}) => {
  const proc = spawn("python3", [path.join(__dirname, "setup_inbox_age_browser.py")], {
    cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot, ...env }, stdio: ["ignore", "pipe", "inherit"],
  });
  procs.push(proc);
  return new Promise((resolve, reject) => {
    let buf = "";
    proc.stdout.on("data", chunk => {
      buf += chunk.toString();
      const i = buf.indexOf("\n");
      if (i !== -1) try { resolve(JSON.parse(buf.slice(0, i))); } catch (e) { reject(e); }
    });
    proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
  });
};
const [info, empty] = await Promise.all([serveInbox(), serveInbox({ EMPTY: "1" })]);
const { ids } = info;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); };
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
page.on("pageerror", e => problems.push(`page error: ${e.message}`));
const shot = async name => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + ".png"), fullPage: true }); };

const row = id => page.locator(`#main .ib[data-id="${id}"]`);
const heat = async id => Number(await row(id).getAttribute("data-heat"));
const chip = id => row(id).locator(".ib-row .when").first().evaluate(c => { const x = c.cloneNode(true); x.querySelectorAll(".sr-only").forEach(e => e.remove()); return x.textContent.replace(/\s+/g, " ").trim(); });
// what a row shows for its age: step, chip text, chip colours, bar width and colour, line tint
const look = id => row(id).evaluate(el => {
  const c = el.querySelector(".ib-row .when"), cs = getComputedStyle(c), b = getComputedStyle(el, "::before");
  return { heat: el.dataset.heat, chip: (x => (x.querySelectorAll(".sr-only").forEach(e => e.remove()), x.textContent.replace(/\s+/g, " ").trim()))(c.cloneNode(true)), chipBg: cs.backgroundColor, chipFg: cs.color, weight: cs.fontWeight,
    bar: b.content === "none" || b.backgroundColor === "rgba(0, 0, 0, 0)" ? "none" : b.backgroundColor, barW: b.width, tint: getComputedStyle(el).backgroundColor };
});
// WCAG contrast of a text colour on a background, both composited over the panel colour
const contrast = (id, sel) => row(id).evaluate((el, sel) => {
  const rgb = s => { const m = s.match(/[\d.]+/g).map(Number); return { r: m[0], g: m[1], b: m[2], a: m[3] ?? 1 }; };
  const over = (f, b) => ({ r: f.r * f.a + b.r * (1 - f.a), g: f.g * f.a + b.g * (1 - f.a), b: f.b * f.a + b.b * (1 - f.a), a: 1 });
  const L = c => { const f = v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }; return .2126 * f(c.r) + .7152 * f(c.g) + .0722 * f(c.b); };
  const cr = (a, b) => { const x = L(a), y = L(b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
  const panel = rgb(getComputedStyle(el.closest(".panel")).backgroundColor);
  const line = over(rgb(getComputedStyle(el).backgroundColor), panel);
  const c = el.querySelector(sel);
  const bg = sel === ".t" ? line : over(rgb(getComputedStyle(c).backgroundColor), line);
  return cr(over(rgb(getComputedStyle(c).color), bg), bg);
}, sel);

await page.goto(info.url + "#/all/inbox/waiting", { waitUntil: "load" });
await page.waitForSelector("#main .ib", { timeout: 8000 }).catch(e => { console.error(problems.join("\n")); throw e; });
await shot("1-desktop");

// c11: under 1 hour, no accent, grey "waiting <N>m"
const fresh = await look(ids.fresh);
check("c11 fresh line has no accent", fresh.heat === "0" && fresh.bar === "none" && fresh.tint === "rgba(0, 0, 0, 0)", JSON.stringify(fresh));
check("c11 fresh chip reads waiting 20m", /^waiting 2\dm$/.test(fresh.chip), fresh.chip);

// c12: 1h, 4h, 1d, 3d move to steps 1 to 4, each stronger, the age always in words
const steps = [];
for (const id of [ids.h1, ids.h2, ids.h3, ids.h4]) steps.push(await look(id));
check("c12 steps 1 to 4 in order", steps.map(s => s.heat).join() === "1,2,3,4", JSON.stringify(steps.map(s => s.heat)));
const alpha = s => { const m = s.match(/[\d.]+/g); return m.length > 3 ? Number(m[3]) : 1; };
const barA = steps.map(s => alpha(s.bar)), chipA = steps.map(s => alpha(s.chipBg));
check("c12 each bar stronger than the one before", barA.every((a, i) => !i || a > barA[i - 1]), JSON.stringify(barA));
check("c12 each chip stronger than the one before", chipA.every((a, i) => !i || a > chipA[i - 1]), JSON.stringify(chipA));
check("c12 step 4 bar is widest", parseFloat(steps[3].barW) > parseFloat(steps[2].barW), steps.map(s => s.barW).join());
check("c12 line tint on steps 3 and 4 only, 4 stronger", alpha(steps[0].tint) === 0 && alpha(steps[1].tint) === 0
  && alpha(steps[2].tint) > 0 && alpha(steps[3].tint) > alpha(steps[2].tint), steps.map(s => s.tint).join(" | "));
check("c12 chips write the age in words", steps.map(s => s.chip).join() === "waiting 1h,waiting 6h,waiting 1d 2h,waiting 4d", steps.map(s => s.chip).join());

// an item routed to a PM or sent to a teammate waits on someone else: no accent (it is not counted either)
check("c14 item not yours has no accent", await page.evaluate(id => { const l = DATA.levers.find(x => x.id === id), was = window.tmMine;
  window.tmMine = () => false; try { return ageHeat(l); } finally { window.tmMine = was; } }, ids.h4) === 0);
check("c11 59.7 minutes still reads 59m", await page.evaluate(() => ageWords(59.7)) === "59m");

// c13: urgent is step 4 from the first minute and keeps the red Needs you icon
const urgent = await look(ids.urgent);
check("c13 urgent at step 4 at 25 minutes", urgent.heat === "4" && /^needs you 2\dm$/.test(urgent.chip), JSON.stringify(urgent));
check("c13 urgent keeps the red icon", await row(ids.urgent).locator('.prio[aria-label="Needs you"] rect[fill="var(--red)"]').count() === 1);

// c14: applied-by-default and snoozed items stay grey however old
const applied = await look(ids.applied);
check("c14 applied 2 days stays grey", applied.heat === "0" && applied.bar === "none" && applied.chip === "applied 2d", JSON.stringify(applied));
if (!(await page.locator(".snz-list").count())) await page.click("[data-snz-toggle]");
check("c14 snoozed 5 days stays grey", await heat(ids.asleep) === 0, String(await heat(ids.asleep)));
const asleep = await look(ids.asleep);
check("c14 snoozed chip is grey and says snoozed", asleep.chip.startsWith("snoozed · back ") && asleep.chipFg === fresh.chipFg && asleep.chipBg === fresh.chipBg, JSON.stringify(asleep));

// c15: snoozing an old line greys it at once; a snooze that ends brings back the step of the full wait
check("c15 back from snooze at the full-wait step", await heat(ids.back) === 4 && (await chip(ids.back)) === "waiting 6d", `${await heat(ids.back)} ${await chip(ids.back)}`);
check("c15 old line starts at step 4", await heat(ids.old) === 4);
await row(ids.old).locator(".snz-btn").click();
await page.keyboard.press("1");
await page.waitForSelector(`#main .snz-list .ib[data-id="${ids.old}"]`);
check("c15 snoozed line goes grey at once", await heat(ids.old) === 0, String(await heat(ids.old)));
await page.click(`[data-snz-off="${ids.old}"]`);
await page.waitForSelector(`#main .inbox .panel > .ib[data-id="${ids.old}"]`);
await page.waitForFunction(() => !document.querySelector("#main .snz-btn:not(button)"));  // the save has settled
check("c15 un-snoozed line is back at step 4", await heat(ids.old) === 4 && (await chip(ids.old)) === "waiting 5d", `${await heat(ids.old)} ${await chip(ids.old)}`);

// c17 (dark theme, the only theme): chip text 4.5:1 on its chip, titles 4.5:1 on the tinted line
for (const id of [ids.fresh, ids.h1, ids.h2, ids.h3, ids.h4, ids.urgent]) {
  // a re-render can detach the row between reads: read again once the list is stable
  const read = async sel => { for (let i = 0; ; i++) try { return await contrast(id, sel); } catch (e) { if (i === 2) throw e; await page.waitForTimeout(300); } };
  const c = await read(".ib-row .when"), t = await read(".t");
  check(`c17 contrast step ${await heat(id)}`, c >= 4.5 && t >= 4.5, `chip ${c.toFixed(2)} title ${t.toFixed(2)}`);
}

// c18: a legend next to the Inbox title, after the keyboard hints, names the steps in the same colours; how-to explains it
const key = await page.locator("#main .inbox .panel-h .age-key").innerText();
check("c18 legend names the steps", ["<1h", "1h", "4h", "1d", "3d+ / urgent"].every(t => key.includes(t)), key);
check("c18 keyboard hints stay before the legend", await page.locator("#main .inbox .panel-h .hint + .age-key").count() === 1);
const keyColours = await page.$$eval("#main .age-key .age", els => els.map(e => getComputedStyle(e).backgroundColor));
check("c18 legend uses the line colours", keyColours.join("|") === [fresh, ...steps].map(s => s.chipBg).join("|"), keyColours.join("|"));
const how = await page.locator(".how-banner").innerText();
check("c18 how-to keeps its text and adds the age sentence", how.includes("Red icons are urgent") && how.includes("Older means stronger"), how);

// c16: a 390 px phone shows the same steps and the same chips, with no sideways scroll
const desk = {};
for (const id of Object.values(ids)) if (await row(id).count()) desk[id] = `${await heat(id)} ${await chip(id)}`;
await page.setViewportSize({ width: 390, height: 844 });
await page.waitForTimeout(200);
await shot("2-phone");
for (const [id, want] of Object.entries(desk)) check(`c16 phone matches desktop ${id}`, `${await heat(id)} ${await chip(id)}` === want, want);
check("c16 no sideways scroll", await page.evaluate(() => document.documentElement.scrollWidth <= 390));
check("c16 legend fits the phone", await page.$eval("#main .age-key", e => e.getBoundingClientRect().right <= 390));

// the 300px project-drawer panel shows the same chip, under the subtitle so titles keep their width
await page.setViewportSize({ width: 1440, height: 1000 });
await page.goto(info.url + "#/p/ops", { waitUntil: "load" });
await page.waitForSelector(".pp-grid aside .ib");
await shot("4-project");
const drawer = await page.$$eval(".pp-grid aside .ib", els => els.map(e => { const t = e.querySelector(".t").getBoundingClientRect(), c = e.querySelector(".ib-row .when").getBoundingClientRect();
  return { id: e.dataset.id, heat: e.dataset.heat, titleW: Math.round(t.width), chipBelow: c.top >= t.bottom }; }));
check("drawer rows keep the step", drawer.find(r => r.id === ids.h4)?.heat === "4", JSON.stringify(drawer));
check("drawer chips stay inside their row", await page.$$eval(".pp-grid aside .ib-row", els => els.every(r => r.querySelector(".when").getBoundingClientRect().right <= r.getBoundingClientRect().right + 1)));
check("drawer chips sit under the title", drawer.length > 0 && drawer.every(r => r.chipBelow && r.titleW >= 110), JSON.stringify(drawer));

// c19: nothing waiting shows "Nothing waits on you." with no accent anywhere
await page.setViewportSize({ width: 1440, height: 1000 });
await page.goto(empty.url + "#/all/inbox/waiting", { waitUntil: "load" });
await page.waitForSelector("#main .inbox");
await shot("3-empty");
check("c19 empty inbox says so", (await page.locator("#main .inbox .empty").innerText()).includes("Nothing waits on you."));
check("c19 empty inbox has no accent", await page.locator('#main .ib[data-heat]:not([data-heat="0"])').count() === 0);

await browser.close();
if (problems.length) {
  console.error("FAIL\n" + problems.join("\n"));
  process.exit(1);
}
console.log("ok: inbox age browser test");
process.exit(0);
