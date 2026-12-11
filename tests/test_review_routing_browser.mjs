// Playwright check for Settings > Policies > Review routing: table edits, the money lock, PR overrides, the
// error / empty / no-triage states, tooltips on every number, and no sideways scroll at 390 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_review_routing_browser.mjs

import { spawn, execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_review_routing_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; if (buf.includes("\n")) resolve(JSON.parse(buf.split("\n")[0])); });
  proc.on("exit", code => reject(new Error(`setup exited ${code}`)));
});
const rebuild = extra => execFileSync(info.bin, ["build"], { env: { ...info.env, ...extra }, stdio: "ignore" });

const browser = await chromium.launch({ args: ["--no-sandbox"], executablePath: process.env.CHROMIUM || undefined });
const problems = [];
const check = (ok, msg) => { if (!ok) problems.push(msg); };
const ROUTE = "#/bk/settings/policies/review";
const isPost = r => r.url().includes("/api/review-routing") && r.request().method() === "POST";

async function open(page) {
  await page.goto("about:blank"); // the same URL again would only change the hash, not reload the rebuilt page
  await page.goto(info.url + ROUTE, { waitUntil: "networkidle" });
  await page.waitForSelector(".rr-row");
}
const post = (page, body) => page.evaluate(async b => {
  const r = await fetch("api/review-routing" + Q, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) });
  return { status: r.status, body: await r.json() };
}, body);
const chips = (page, n) => page.locator(`[data-rr-pr$="#${n}"] .rr-chip`).allInnerTexts().then(a => a.map(t => t.replace(/\s+/g, " ").trim()));
const pressed = (page, sel) => page.locator(sel).getAttribute("aria-pressed");
// every text node holding a digit sits under an element with a tooltip, as the help audit demands
const untipped = page => page.evaluate(() => {
  const out = [], w = document.createTreeWalker(document.querySelector("#sec-review"), NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) {
    const t = (n.nodeValue || "").trim(), el = n.parentElement;
    if (!t || !/\d/.test(t) || el.closest("script,style,[hidden],#tip,#refresh")) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    let cur = el, tip = false;
    for (let k = 0; k < 5 && cur; k++, cur = cur.parentElement) if (cur.hasAttribute("data-tip")) { tip = true; break; }
    if (!tip) out.push(t.slice(0, 60));
  }
  return out;
});

try {
  for (const viewport of [{ width: 1280, height: 900 }, { width: 390, height: 844 }]) {
    const w = viewport.width;
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("status of 400")) errors.push(m.text()); });
    page.on("pageerror", e => errors.push(e.message));
    await open(page);
    const text = () => page.locator("#main").innerText();
    let posted = false;
    const onReq = r => { if (isPost(r)) posted = true; };
    const noPost = async (action) => { posted = false; page.on("response", onReq); await action(); await page.waitForTimeout(250); page.off("response", onReq); return !posted; };

    // ---- the page replaces the stub ----
    let t = await text();
    check(!t.includes("Will live at") && !t.includes("No numbers on this page until they are real"), `${w}: the Planned stub is gone`);
    check(await page.locator(".rr-row").count() === 4, `${w}: four tier rows`);
    check(await page.locator("[data-rr-pr]").count() === 5, `${w}: five open PRs`);
    const order = await page.locator("[data-rr-pr]").evaluateAll(a => a.map(e => e.dataset.rrPr));
    check(order.join() === "o/r#51,o/r#88,o/r#142,o/r#209,o/r#314", `${w}: PRs by number: ${order}`);
    check(await pressed(page, '[data-rr-tog="money:security"]') === "true", `${w}: money row has every lens on`);
    check(!/\$\d/.test(t), `${w}: no cost or time estimate until one exists`);
    const p51 = await page.locator('[data-rr-pr$="#51"]').innerText();
    check(/no triage yet/i.test(p51) && p51.includes("Unknown risk: High plan"), `${w}: untriaged PR says so and uses High`);
    check((await page.locator('[data-rr-pr$="#142"]').innerText()).includes("Locked"), `${w}: money PR is locked`);
    check((await chips(page, 209)).some(c => c.startsWith("Security")), `${w}: auth path keeps the security lens`);

    // ---- edit a tier: lens off, model, rounds; each one saves at once and reaches the PR plan ----
    check((await chips(page, 88)).some(c => c.startsWith("Adversarial")), `${w}: #88 starts with the Adversarial lens`);
    let resp = page.waitForResponse(isPost);
    await page.locator('[data-rr-tog="low:adversarial"]').click();
    check((await resp).status() === 200, `${w}: lens toggle saves`);
    await page.waitForFunction(() => document.querySelector('[data-rr-tog="low:adversarial"]')?.getAttribute("aria-pressed") === "false");
    check(!(await chips(page, 88)).some(c => c.startsWith("Adversarial")), `${w}: the low-tier PR loses that lens at once`);
    check((await chips(page, 314)).some(c => c.startsWith("Adversarial")), `${w}: a medium PR keeps it`);
    resp = page.waitForResponse(isPost);
    await page.selectOption('[data-rr-model="low:simplify"]', "haiku");
    check((await resp).status() === 200, `${w}: model change saves`);
    await page.waitForFunction(() => document.querySelector('[data-rr-pr$="#88"]')?.innerText.includes("haiku"));
    resp = page.waitForResponse(isPost);
    await page.selectOption('[data-rr-rounds="low"]', "2");
    check((await resp).status() === 200, `${w}: rounds change saves`);
    await page.waitForFunction(() => document.querySelector('[data-rr-pr$="#88"]')?.innerText.includes("max 2 rounds"));
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(".rr-row");
    await page.waitForFunction(() => document.querySelector('[data-rr-tog="low:adversarial"]')?.getAttribute("aria-pressed") === "false");
    check(await page.locator('[data-rr-rounds="low"]').inputValue() === "2" && await page.locator('[data-rr-model="low:simplify"]').inputValue() === "haiku", `${w}: the edit survives a reload before the next build`);
    // the last lens of a tier cannot go off: turn the others off first
    for (const l of ["coupling", "spec"]) {
      const r = page.waitForResponse(isPost);
      await page.locator(`[data-rr-tog="low:${l}"]`).click();
      await r;
      await page.waitForFunction(x => document.querySelector(`[data-rr-tog="low:${x}"]`)?.getAttribute("aria-pressed") === "false", l);
    }
    check(await noPost(() => page.locator('[data-rr-tog="low:simplify"]').click()) && await pressed(page, '[data-rr-tog="low:simplify"]') === "true", `${w}: the last lens of a tier cannot be turned off`);
    check((await page.locator("#toast").innerText()).includes("at least one lens"), `${w}: and the toast says why`);
    // put the low tier back
    for (const l of ["adversarial", "coupling", "spec"]) {
      const r = page.waitForResponse(isPost);
      await page.locator(`[data-rr-tog="low:${l}"]`).click();
      await r;
      await page.waitForFunction(x => document.querySelector(`[data-rr-tog="low:${x}"]`)?.getAttribute("aria-pressed") === "true", l);
    }
    resp = page.waitForResponse(isPost); await page.selectOption('[data-rr-model="low:simplify"]', "sonnet"); await resp;
    await page.waitForFunction(() => document.querySelector('[data-rr-model="low:simplify"]')?.value === "sonnet");
    resp = page.waitForResponse(isPost); await page.selectOption('[data-rr-rounds="low"]', "3"); await resp;
    await page.waitForFunction(() => document.querySelector('[data-rr-rounds="low"]')?.value === "3");

    // ---- the money row stays locked ----
    check(await noPost(() => page.locator('[data-rr-tog="money:spec"]').click({ force: true })) && await pressed(page, '[data-rr-tog="money:spec"]') === "true", `${w}: a money lens does not toggle`);
    check((await page.locator("#toast").innerText()).includes("money tier is locked"), `${w}: money toggle says it is locked`);
    check(await page.locator('[data-rr-rounds="money"] option[value="1"]').evaluate(o => o.disabled), `${w}: money rounds cannot go to 1`);
    const lowRounds = await post(page, { action: "set", tier: "money", rounds: 1 });
    check(lowRounds.status === 400 && /locked/.test(lowRounds.body.error), `${w}: the server refuses money rounds below the floor: ${JSON.stringify(lowRounds)}`);
    const fewer = await post(page, { action: "set", tier: "money", lenses: ["simplify", "money"] });
    check(fewer.status === 400 && /locked/.test(fewer.body.error), `${w}: the server refuses money without every lens: ${JSON.stringify(fewer)}`);
    resp = page.waitForResponse(isPost);
    await page.selectOption('[data-rr-model="money:adversarial"]', "sonnet");
    check((await resp).status() === 200, `${w}: a money model can still change`);
    await page.waitForFunction(() => document.querySelector('[data-rr-model="money:adversarial"]')?.value === "sonnet");
    resp = page.waitForResponse(isPost); await page.selectOption('[data-rr-model="money:adversarial"]', "opus"); await resp;
    await page.waitForFunction(() => document.querySelector('[data-rr-model="money:adversarial"]')?.value === "opus");

    // ---- override a PR, then reset it ----
    const pr88 = '[data-rr-pr$="#88"]';
    await page.locator(`${pr88} [data-rr-open]`).click();
    await page.waitForSelector(`${pr88} .rr-drawer`);
    check(await noPost(() => page.locator(`${pr88} [data-rr-apply]`).click()) && (await page.locator("#toast").innerText()).includes("Say why"), `${w}: an override without a reason is not sent`);
    await page.selectOption(`${pr88} [data-rr-tier]`, "high");
    await page.fill(`${pr88} [data-rr-why]`, "touches the session cookie");
    resp = page.waitForResponse(isPost);
    await page.locator(`${pr88} [data-rr-apply]`).click();
    const ov = await resp;
    check(ov.status() === 200 && (await ov.json()).overridden === true, `${w}: override saved and planned`);
    await page.waitForSelector(`${pr88} .rr-tag.ovr`);
    const row88 = await page.locator(pr88).innerText();
    check(row88.includes("Overridden → High") && row88.includes("from override"), `${w}: the row says Overridden → High`);
    check(await page.locator(`${pr88} .rr-drawer`).count() === 1 && await page.locator(`${pr88} [data-rr-why]`).inputValue() === "touches the session cookie", `${w}: the drawer keeps the saved reason`);
    check((await page.locator('[data-rr-filter="overridden"]').innerText()).includes("1"), `${w}: the Overridden filter counts it`);
    await page.locator('[data-rr-filter="overridden"]').click();
    check(await page.locator("[data-rr-pr]").count() === 1, `${w}: filter shows only the overridden PR`);
    await page.locator('[data-rr-filter="all"]').first().click();
    resp = page.waitForResponse(isPost);
    await page.locator(`${pr88} .rr-drawer [data-rr-reset]`).click();
    check((await resp).status() === 200, `${w}: reset saved`);
    await page.waitForFunction(() => !document.querySelector('[data-rr-pr$="#88"] .rr-tag.ovr'));
    check(await page.locator(`${pr88} [data-rr-reset]`).count() === 0, `${w}: no Reset left once the PR follows its triage`);
    // a money-locked PR offers no override form
    await page.locator('[data-rr-pr$="#142"] [data-rr-open]').click();
    await page.waitForSelector('[data-rr-pr$="#142"] .rr-drawer');
    check(await page.locator('[data-rr-pr$="#142"] [data-rr-apply]').count() === 0 && (await page.locator('[data-rr-pr$="#142"] .rr-drawer').innerText()).includes("cannot lower that"), `${w}: the money PR has no override form`);
    // the server stores a lowered override on a lock but plans the lock anyway
    const low = await post(page, { action: "override", target: "o/r#142", tier: "low", why: "try" });
    check(low.status === 200 && low.body.blocked === true && low.body.tier === "money", `${w}: an override cannot lower the money lock: ${JSON.stringify(low.body).slice(0, 200)}`);
    await post(page, { action: "reset", target: "o/r#142" });
    // the no-triage filter
    await page.locator('[data-rr-filter="unknown"]').click();
    const unk = await page.locator("[data-rr-pr]").evaluateAll(a => a.map(e => e.dataset.rrPr));
    check(unk.join() === "o/r#51,o/r#142", `${w}: No triage yet filter shows the PRs with no triage signal: ${unk}`);
    await page.locator('[data-rr-filter="all"]').click();

    // ---- every number has a tooltip; nothing scrolls sideways ----
    await page.locator('[data-rr-pr$="#209"] [data-rr-open]').click();
    await page.waitForSelector('[data-rr-pr$="#209"] .rr-drawer');
    const bare = await untipped(page);
    check(bare.length === 0, `${w}: numbers without a tooltip: ${bare}`);
    const wide = await page.evaluate(() => ({ doc: document.documentElement.scrollWidth, win: innerWidth, main: document.querySelector("#main").scrollWidth }));
    check(wide.doc <= wide.win && wide.main <= wide.win, `${w}: no horizontal scroll ${JSON.stringify(wide)}`);

    // ---- a PR url that is not http(s) never becomes a link target ----
    await page.evaluate(() => { DATA.reviewRouting.prs[0].url = "javascript:alert(1)"; render(); });
    const hrefs = await page.locator("[data-rr-pr] a[target=_blank]").evaluateAll(a => a.map(e => e.getAttribute("href")));
    check(hrefs.length === 5 && !hrefs.some(h => /^javascript:/i.test(h)), `${w}: a non-http url is not rendered as a link: ${hrefs}`);

    // ---- the error state, from the page data ----
    await page.evaluate(() => { DATA.reviewRouting.error = "o/r: gh pr list failed: GitHub unreachable"; DATA.reviewRouting.prs = []; render(); });
    t = await text();
    check(t.includes("Open PR queue unavailable") && t.includes("GitHub unreachable") && t.includes("factory build"), `${w}: error state names the cause and the fix`);
    check(await page.locator(".rr-row").count() === 4, `${w}: the table still shows in the error state`);
    const dot = await page.locator(".rr-empty .dot").boundingBox();
    check(dot && dot.width >= 6 && dot.height >= 6, `${w}: the error dot has a size: ${JSON.stringify(dot)}`);
    check((await untipped(page)).length === 0, `${w}: error state numbers have tooltips`);
    check(errors.length === 0, `${w}: console errors ${errors}`);
    console.log(`[${problems.length ? "FAIL" : "PASS"}] ${w}px`);
    await page.close();
  }

  // ---- a real build with GitHub down, then with no open PRs: the build still passes and the page says so ----
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  rebuild({ FACTORY_ROUTING_FAIL: "1" });
  await open(page);
  let t = await page.locator("#main").innerText();
  check(t.includes("Open PR queue unavailable") && t.includes("GitHub unreachable") && await page.locator(".rr-row").count() === 4, "build with gh down: error state, table intact");
  rebuild({ FACTORY_ROUTING_EMPTY: "1" });
  await open(page);
  t = await page.locator("#main").innerText();
  check(t.includes("No open PRs to route") && !t.includes("Open PR queue unavailable"), "build with no open PRs: empty state");
  await page.close();
} finally { await browser.close(); cleanup(); }
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
console.log("Review routing browser checks PASSED.");
