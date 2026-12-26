// Playwright browser test for the instance switcher (case c1): a person who belongs to two instances switches with
// the picker at the top left, and Products, Projects, Today, Decisions and Policies show only that instance's data,
// not just a new header.
// Covers:
// - Olive (owner of Bakery HQ, member of Gallery Studio) sees the picker with both instances, the open one selected;
//   Ann (one instance) and Dan (one instance) see none
// - Each screen shows that instance's rows and none of the other's: DATA.products, Today > Waiting on me, Today >
//   Decisions, Pipeline > Burn-up and its product pills, Settings > Policies (the override chips)
// - Choosing the other instance opens /i/<id>/, and every API call after it stays on that prefix
// - At 390 px the picker sits in the top bar and switches too
// - No console error and no failed API call, except the machine-wide routes an added instance refuses by design
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_instances_browser.mjs

import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const { chromium } = await import(playwrightPath.endsWith(".mjs") || playwrightPath.endsWith(".js") ? playwrightPath : path.join(playwrightPath, "index.mjs"));
const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "instances-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const serverProc = spawn("python3", [path.join(__dirname, "setup_instances_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const info = await new Promise((resolve, reject) => {
  let buf = "";
  serverProc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) { try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); } }
  });
  serverProc.on("error", reject);
  serverProc.on("exit", code => { if (code !== 0 && code !== null) reject(new Error(`setup exited ${code}`)); });
}).catch(err => { console.error("Failed to start test environment:", err); serverProc.kill("SIGTERM"); process.exit(1); });
const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });
console.log(`Test environment ready at ${info.url}`);

const C = info.content;  // each instance's own words
const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (msg, ok, extra = "") => { checks++; if (!ok) problems.push(extra ? `${msg}: ${extra}` : msg); };

const login = async (who, width = 1280, height = 900) => {
  const ctx = await browser.newContext({
    viewport: { width, height },
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
  });
  const page = await ctx.newPage();
  const errors = [], calls = [];
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message + " " + String(e.stack).split("\n").slice(1, 4).join(" ")));
  page.on("request", r => { const p = new URL(r.url()).pathname; if (p.includes("/api/")) calls.push(p); });
  page.on("response", r => {
    const p = new URL(r.url()).pathname;
    if (p.includes("/api/") && r.status() >= 400) errors.push(`${r.status()} ${p}`);  // no refused call at all, on any instance
  });
  return { ctx, page, errors, calls };
};
const go = async (page, hash) => {
  await page.evaluate(h => { location.hash = h; }, hash);
  await page.waitForTimeout(250);
};
const text = page => page.innerText("#main");
const picker = page => page.$$eval(".inst-pick", els => els.filter(e => e.offsetParent).map(e => ({ value: e.value, options: [...e.options].map(o => o.textContent) })));
const overflow = page => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const wide = page => page.evaluate(() => [...document.querySelectorAll("body *")].filter(e => e.offsetParent && e.getBoundingClientRect().right > window.innerWidth + 0.5)
  .slice(0, 4).map(e => `${e.tagName}#${e.id}.${String(e.className).slice(0, 30)} ${Math.round(e.getBoundingClientRect().right)}`).join(" | "));

// what the page shows for one instance: its data on each screen, and nothing of the other's
async function checkInstance(page, mine, other, label) {
  const products = await page.evaluate(() => Object.keys(DATA.products));
  check(`${label}: DATA.products is its own`, products.join() === mine.product, products.join());
  const projects = await page.evaluate(() => DATA.projects.map(p => p.id));
  check(`${label}: DATA.projects is its own`, projects.join() === mine.project, projects.join());
  await go(page, "#/all/inbox/waiting");
  let t = await text(page);
  check(`${label}: Today shows its item`, t.includes(mine.item), t.slice(0, 200));
  check(`${label}: Today shows nothing of the other instance`, !t.includes(other.item) && !t.includes(other.pname), t.slice(0, 200));
  await page.click('[data-gtab="decisions"]');
  await page.waitForTimeout(250);
  t = await text(page);
  check(`${label}: Decisions shows its decision`, t.includes(mine.decision), t.slice(0, 200));
  check(`${label}: Decisions shows nothing of the other instance`, !t.includes(other.decision), t.slice(0, 200));
  await go(page, "#/all/projects/cards");
  t = await text(page);
  const pills = await page.$$eval("#ptabs .ptab", els => els.map(e => e.textContent.trim()));
  check(`${label}: Projects shows its project`, t.includes(mine.pname), t.slice(0, 200));
  check(`${label}: Projects shows nothing of the other instance`, !t.includes(other.pname) && !pills.includes(other.name), `${pills} ${t.slice(0, 200)}`);
  check(`${label}: the product pills are its own`, pills.slice().sort().join() === `All,${mine.name}`, pills.join());
  await go(page, "#/all/settings/policies/levels");
  await page.waitForSelector(".lvl-jump-chip", { timeout: 5000 }).catch(() => {});
  t = await text(page);
  const chips = await page.$$eval(".lvl-jump-chip", els => els.map(e => e.textContent));
  check(`${label}: Policies lists its own override`, chips.some(c => c.includes(mine.name)), `${chips}`);
  check(`${label}: Policies lists none of the other's`, !chips.some(c => c.includes(other.name)) && !t.includes(other.name), `${chips}`);
  // the screens that read the machine's routes (release plans, comms, review routing) are on instance #1's page only
  const views = await page.evaluate(() => Object.values(GROUPS).flatMap(G => G.tabs).flatMap(t => Array.isArray(t[2]) ? t[2] : []).map(p => p[2]));
  const machine = views.filter(v => /^(ship\/comms\/|ship\/release\/|settings\/policies\/review$)/.test(v));
  const flag = await page.evaluate(() => DATA.machineRoutes);
  check(`${label}: machineRoutes is ${mine.machine}`, flag === mine.machine, String(flag));
  check(`${label}: the machine screens are ${mine.machine ? "offered" : "absent from the menu"}`, mine.machine ? machine.length >= 5 : machine.length === 0, machine.join());
  const secs = await page.$$eval("[id^='sec-']", els => els.map(e => e.id));
  check(`${label}: Policies ${mine.machine ? "has" : "has no"} Review routing and Comms rules sections`,
    mine.machine ? secs.includes("sec-review") && secs.includes("sec-comms") : !secs.includes("sec-review") && !secs.includes("sec-comms"), secs.join());
  await go(page, "#/all/settings/policies/levels");
  const how = await page.evaluate(() => (document.querySelector(".how-banner")?.innerText || "") + " " + (HOW_TO_READ["settings/policies"] || ""));
  check(`${label}: the Policies how-to-read ${mine.machine ? "names" : "does not name"} review routing and comms rules`,
    mine.machine ? /Review routing/.test(how) && /comms rules/.test(how) : !/review routing|comms rules/i.test(how), how.slice(0, 160));
  await go(page, "#/all/settings/coverage");  // Where did it go? links to the screens the menu offers
  const gone = await page.$$eval("a.cov-page", els => els.map(e => e.getAttribute("href")));
  const goneMachine = gone.filter(h => /\/(pipeline\/launch\/(releases|comms|notes|email|video|approval)|pipeline\/flow\/unreleased|settings\/policies\/(review|comms))(\/|$)/.test(h));
  check(`${label}: Where did it go? ${mine.machine ? "lists the release and comms screens" : "lists none of them"}`,
    mine.machine ? goneMachine.length >= 5 : goneMachine.length === 0, goneMachine.join());
  await go(page, "#/all/ship/release/products");  // a typed address of a hidden screen opens nothing of it
  const rel = await text(page);
  check(`${label}: the Release plans address ${mine.machine ? "opens the plans" : "shows no plans and calls no route"}`,
    mine.machine ? /plan/i.test(rel) : !/Release plans/.test(rel), rel.slice(0, 120));
  await go(page, "#/all/settings/policies/levels");
}

try {
  const olive = await login("olive");
  const [main, acme] = [C.main, C["acme-studio"]];
  await olive.page.goto(`${info.url}/#/all/inbox/waiting`, { waitUntil: "networkidle" });
  await olive.page.waitForSelector(".side .inst-pick");
  let pk = await picker(olive.page);
  check("the picker lists both instances", pk.length === 1 && pk[0].options.join() === "Bakery HQ,Gallery Studio", JSON.stringify(pk));
  check("the open instance (no prefix is instance #1) is selected", pk[0]?.value === "main", pk[0]?.value);
  const side = await olive.page.$eval(".side .inst-pick", e => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y }; });
  check("the picker is at the top left", side.x < 240 && side.y < 120, JSON.stringify(side));
  await olive.page.screenshot({ path: path.join(outDir, "01-main-today.png") });
  await checkInstance(olive.page, main, acme, "Bakery HQ");

  // the fetch guards: instance #1 reads the machine's routes for those screens (the control), an added one never does
  const MACHINE_CALL = /\/api\/(comms|release|review-routing)\b/;
  for (const name of ["comms", "release", "review-routing"])
    check(`Bakery HQ calls api/${name} (the control for the guard below)`, olive.calls.some(p => p.endsWith(`/api/${name}`)), olive.calls.join());

  // switch: the same login, the other instance
  olive.calls.length = 0;
  await olive.page.selectOption(".side .inst-pick", "acme-studio");
  await olive.page.waitForURL(/\/i\/acme-studio\/(#.*)?$/);
  await olive.page.waitForSelector(".side .inst-pick");
  check("the switch keeps the screen (the hash)", olive.page.url().endsWith("#/all/settings/policies/levels"), olive.page.url());
  pk = await picker(olive.page);
  check("after the switch the picker shows the new instance", pk[0]?.value === "acme-studio", pk[0]?.value);
  // the new document's own fetches, from the browser's resource timing (the old page's in-flight calls are not in it);
  // wait for the first one rather than a timer
  await olive.page.waitForFunction(() => performance.getEntriesByType("resource").some(e => e.name.includes("/api/")));
  const fresh = await olive.page.evaluate(() => performance.getEntriesByType("resource").filter(e => e.name.includes("/api/")).map(e => new URL(e.name).pathname));
  check("every API call after the switch stays on /i/acme-studio/", fresh.length > 0 && fresh.every(p => p.startsWith("/i/acme-studio/api/")), fresh.join());
  await go(olive.page, "#/all/inbox/waiting");
  await olive.page.screenshot({ path: path.join(outDir, "02-acme-today.png") });
  await checkInstance(olive.page, acme, main, "Gallery Studio");
  await olive.page.screenshot({ path: path.join(outDir, "03-acme-policies.png") });
  const acmeMachine = olive.calls.filter(p => p.startsWith("/i/acme-studio/") && MACHINE_CALL.test(p));
  check("the added instance's page made no request to api/comms, api/release or api/review-routing", acmeMachine.length === 0, acmeMachine.join());

  await olive.page.selectOption(".side .inst-pick", "main");  // and back
  await olive.page.waitForURL(/\/i\/main\/(#.*)?$/);
  await olive.page.waitForSelector(".side .inst-pick");
  await checkInstance(olive.page, main, acme, "Bakery HQ again");
  check("no console error or failed API call (olive)", olive.errors.length === 0, olive.errors.slice(0, 5).join(" | "));
  await olive.ctx.close();

  // a person in one instance gets no picker
  for (const [who, mine] of [["ann", acme], ["dan", main]]) {
    const p = await login(who);
    await p.page.goto(`${info.url}/${who === "ann" ? "i/acme-studio/" : ""}#/all/inbox/waiting`, { waitUntil: "networkidle" });
    await p.page.waitForSelector("#side .brand");
    await p.page.waitForTimeout(300);
    check(`${who} is in one instance: no picker`, (await p.page.$$(".inst-pick")).length === 0);
    check(`${who} sees only their instance's item`, (await text(p.page)).includes(mine.item));
    await p.ctx.close();
  }

  // the phone: the picker is in the top bar
  const phone = await login("olive", 390, 800);
  await phone.page.goto(`${info.url}/#/all/inbox/waiting`, { waitUntil: "networkidle" });
  await phone.page.waitForSelector("#instTop .inst-pick");
  pk = await picker(phone.page);
  check("390 px: one visible picker, in the top bar", pk.length === 1 && (await phone.page.$("#instTop .inst-pick")) !== null, JSON.stringify(pk));
  check("390 px: no horizontal scroll", (await overflow(phone.page)) <= 0, `${await overflow(phone.page)} ${await wide(phone.page)}`);
  const fit = async () => phone.page.$eval("#instTop .inst-pick", el => {  // the picker is wide enough for the name it shows
    const cs = getComputedStyle(el), c = document.createElement("canvas").getContext("2d");
    c.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    return { name: el.selectedOptions[0].textContent, need: c.measureText(el.selectedOptions[0].textContent).width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight), have: el.getBoundingClientRect().width };
  });
  let fits = await fit();
  check("390 px: the picker shows the whole name (Bakery HQ)", fits.have >= fits.need, JSON.stringify(fits));
  await phone.page.screenshot({ path: path.join(outDir, "04-phone-main.png") });
  await phone.page.selectOption("#instTop .inst-pick", "acme-studio");
  await phone.page.waitForURL(/\/i\/acme-studio\/(#.*)?$/);
  await phone.page.waitForSelector("#instTop .inst-pick");
  await go(phone.page, "#/all/inbox/waiting");
  check("390 px: the switch shows the other instance's item", (await text(phone.page)).includes(acme.item) && !(await text(phone.page)).includes(main.item));
  fits = await fit();
  check("390 px: the picker shows the whole name (Gallery Studio)", fits.name === "Gallery Studio" && fits.have >= fits.need, JSON.stringify(fits));
  check("390 px: no horizontal scroll on the added instance", (await overflow(phone.page)) <= 0, String(await overflow(phone.page)));
  await phone.page.screenshot({ path: path.join(outDir, "05-phone-acme.png") });
  check("no console error or failed API call (phone)", phone.errors.length === 0, phone.errors.slice(0, 5).join(" | "));
  await phone.ctx.close();

  // create an instance (multi-tenant phase 4): an owner of instance #1 has the form; the owner of an added one has none
  for (const [width, iid] of [[1280, "north-shop"], [390, "south-shop"]]) {
    const own = await login("olive", width, 900);
    await own.page.goto(`${info.url}/#/all/settings/team/people`, { waitUntil: "networkidle" });
    await own.page.waitForSelector("[data-ic-form]", { timeout: 5000 }).catch(() => {});
    check(`${width} px: an owner of instance #1 sees Create a new instance`, (await own.page.$("[data-ic-form]")) !== null);
    const name = iid === "north-shop" ? "North Shop" : "South Shop";
    await own.page.fill("#ic-name", name);
    await own.page.fill("#ic-productName", "Sample Store");
    await own.page.fill("#ic-ownerName", "Nora");
    await own.page.fill("#ic-ownerEmail", `${iid}@example.com`);
    if (iid === "south-shop") await own.page.uncheck("[data-ic-sample]");
    const withForm = await overflow(own.page);  // the form adds no width (the picker's top bar has its own 390 px check)
    const without = await own.page.evaluate(() => { const box = document.querySelector("[data-ic-form]").closest(".box");
      box.style.display = "none"; const w = document.documentElement.scrollWidth - window.innerWidth; box.style.display = ""; return w; });
    check(`${width} px: the form adds no horizontal scroll`, withForm <= Math.max(0, without), `${withForm} vs ${without}: ${await wide(own.page)}`);
    await own.page.click("[data-ic-form] button[type=submit]");
    await own.page.waitForSelector("[data-ic-form] ~ p.ok, p.ok[role=status]", { timeout: 5000 }).catch(() => {});
    const t = await text(own.page);
    check(`${width} px: the page says where its owner signs in`, t.includes(`Created ${name}`) && t.includes(`/i/${iid}/`), t.slice(-400));
    check(`${width} px: the form is empty again`, (await own.page.inputValue("#ic-name")) === "");
    await own.page.screenshot({ path: path.join(outDir, `06-create-${width}.png`), fullPage: true });
    check(`${width} px: no console error or failed API call (create)`, own.errors.length === 0, own.errors.slice(0, 5).join(" | "));
    await own.ctx.close();
  }
  // the pages of the instances the form made (the server never builds on its own; cron does)
  const testEnv = base => ({
    FACTORY_T3_DB: path.join(base, "statev2.sqlite"), FACTORY_USAGE_CACHE: path.join(base, "usage-scan-cache.json"),
    FACTORY_OPENCODE_DB: path.join(base, "opencode.db"), FACTORY_ANTIGRAVITY_DIR: path.join(base, "antigravity"),
    FACTORY_CLAUDE_PROJECTS: path.join(base, "projects"), FACTORY_CLAUDE_SKILLS: path.join(base, "skills"),
    FACTORY_AGENTS_SKILLS: path.join(base, "agents-skills"), FACTORY_PLUGINS_FILE: path.join(base, "plugins.json"),
    FACTORY_T3_CACHE_DIR: path.join(base, "t3-caches"),
  });
  execFileSync(path.join(repoRoot, "bin", "factory"), ["instances", "each", "--", path.join(repoRoot, "bin", "factory"), "build"], {
    env: { ...process.env, FACTORY_HOME: info.factoryHome, ...testEnv(info.factoryHome) }, stdio: "pipe",
  });
  const added = await login("ann");
  await added.page.goto(`${info.url}/i/acme-studio/#/all/settings/team/people`, { waitUntil: "networkidle" });
  await added.page.waitForSelector("[data-tm-add]", { timeout: 5000 }).catch(() => {});
  check("the owner of an added instance has no Create a new instance", (await added.page.$("[data-ic-form]")) === null
    && (await text(added.page)).includes("Add a person"));
  await added.ctx.close();

  // starter content banner (multi-tenant phase 4): north-shop's owner removes the sample from its Today
  const nora = await login("north-shop");
  await nora.page.goto(`${info.url}/i/north-shop/#/all/inbox/waiting`, { waitUntil: "networkidle" });
  await nora.page.waitForSelector("[data-starter-banner]", { timeout: 5000 }).catch(() => {});
  const banner = await nora.page.$eval("[data-starter-banner]", el => el.innerText).catch(() => "");
  check("north-shop Today shows the Starter content banner", banner.includes("Starter content. This instance has sample items, projects and an agent for its first product. Remove them, or keep them as your own."), banner);
  const starterBtns = await nora.page.$$eval("[data-starter]", els => els.map(e => e.textContent.trim()));
  check("the banner offers Remove sample content and Keep it", starterBtns.join() === "Remove sample content,Keep it", starterBtns.join());
  check("north-shop Today shows its sample item", (await text(nora.page)).includes("Review the starter launch plan for Sample Store"));
  await nora.page.screenshot({ path: path.join(outDir, "07-starter-before.png") });
  const sampleNames = () => nora.page.evaluate(() => [...DATA.projects.filter(p => !p.closedAt).map(p => p.name), ...DATA.agents.map(a => a.hc)]);
  const beforeNames = await sampleNames();
  check("north-shop's page lists its sample project and agent", beforeNames.includes("Sample Store launch") && beforeNames.includes("planner1"), beforeNames.join());
  await nora.page.click('[data-starter="remove"]');
  await nora.page.waitForFunction(() => !document.querySelector("[data-starter-banner]") && !document.querySelector("#main").innerText.includes("Review the starter launch plan for Sample Store"), { timeout: 5000 }).catch(() => {});
  const afterStarter = await text(nora.page);
  check("after Remove sample content the banner is gone", (await nora.page.$("[data-starter-banner]")) === null);
  check("after Remove sample content the sample item is gone", !afterStarter.includes("Review the starter launch plan for Sample Store"), afterStarter.slice(0, 200));
  check("after Remove sample content the toast says the policies and product stay", (await nora.page.innerText("#toast").catch(() => "")).includes("Sample content removed. The policies and the product stay."));
  const afterNames = await sampleNames();
  check("after Remove the page closes the sample projects and drops the agent without a rebuild", !afterNames.some(n => n.startsWith("Sample Store") || n === "planner1"), afterNames.join());
  const closedNames = await nora.page.evaluate(() => DATA.projects.filter(p => p.closedAt).map(p => p.name));
  check("the sample projects stay listed as closed", closedNames.includes("Sample Store launch") && closedNames.includes("Sample Store import fix"), closedNames.join());
  await nora.page.reload({ waitUntil: "networkidle" });  // the built page is from before the remove until the next build
  await nora.page.waitForSelector("[data-starter-banner]", { timeout: 5000 }).catch(() => {});
  check("the page built before the remove still shows the banner (no build ran)", (await nora.page.$("[data-starter-banner]")) !== null);
  const errorsBefore = nora.errors.length;
  await nora.page.click('[data-starter="remove"]').catch(() => {});
  await nora.page.waitForFunction(() => !document.querySelector("[data-starter-banner]"), { timeout: 5000 }).catch(() => {});
  check("a page built before the remove drops the banner on a second click", (await nora.page.$("[data-starter-banner]")) === null);
  check("the toast says the sample content was already removed or kept", (await nora.page.innerText("#toast").catch(() => "")).includes("already removed or kept"));
  const late = nora.errors.splice(errorsBefore);  // that click's 400 is the expected answer: the refused call and Chrome's line for it, nothing else
  check("the second click makes one refused starter call and nothing else", late.length === 2 && late.filter(e => e === "400 /i/north-shop/api/starter").length === 1 && late.filter(e => e.includes("status of 400")).length === 1, late.join(" | "));
  await nora.page.screenshot({ path: path.join(outDir, "08-starter-after.png") });
  check("north-shop: no console error or failed API call (starter banner)", nora.errors.length === 0, nora.errors.slice(0, 5).join(" | "));
  await nora.ctx.close();
} catch (err) {
  problems.push(`test crashed: ${err.stack || err}`);
}
await browser.close();
cleanup();
console.log(`${checks} checks, shots in ${outDir}`);
if (problems.length) {
  console.error(`${problems.length} problem(s):\n- ${problems.join("\n- ")}`);
  process.exit(1);
}
console.log("OK");
