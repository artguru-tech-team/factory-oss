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

// Opens `at`, answers question `id` in `root` without saving, uses the control, says no, then uses it again and says yes.
const leaves = async (name, { at = INBOX, root = "#main", id = ids.retry, width = 1440, use, gone, still }) => {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens.olive } });
  try {
    const page = await ctx.newPage();
    const form = `${root} form[data-form="${id}"]`;
    let asked = [], yes = false;
    page.on("dialog", d => { asked.push(d.message()); return yes ? d.accept() : d.dismiss(); });
    await page.goto(info.url + at, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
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
    await page.goto(info.url + INBOX, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
    await page.evaluate(id => focusOpen(id), id);
    await page.locator("#focus .fc-opt").nth(1).click();
    await page.fill("#fcNote", NOTE);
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
      if (name === "the prototype link in Focus") return;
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
    await page.goto(info.url + INBOX, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);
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

const drawer = { at: PROJECT, root: "#drawer", still: () => { const d = document.querySelector("#drawer"); return d.open && !d.style.transform; } };
const closed = () => !document.querySelector("#drawer").open;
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
    leaves("the prototype link in the question", { id: ids.welcome, use: (p, form) => p.locator(`${form} a[href*="/prototypes/"]`).first().click(), gone: () => location.hash.includes("/prototypes/") }),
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
    focusLeaves("the prototype link in Focus", p => p.locator("#focus a[data-pl-from]").first().click(), () => !focusOn() && location.hash.includes("/prototypes/"), ids.welcome),
  ]);
  await Promise.all([
    lateSave("a save that ends late", 200),
    lateSave("a save refused late because the question was closed", 409),
  ]);
} finally {
  await browser.close();
  cleanup();
}
if (problems.length) { console.error(`\n${problems.length} failed:\n${problems.join("\n")}`); process.exit(1); }
console.log("\nall unsaved-answer checks passed");
process.exit(0);
