// Playwright check for Projects > Flow (1280 and 390 px): one row per item, a bug shows a dash in its first three
// stages, an over-limit age is a red pill, "unknown" where no time was recorded, the type, waiting and product
// filters, Ask opens the panel with the row as context, the table scrolls inside its box and the page never does.
// The row drawer: Enter and click open it, Escape closes it, it shows the past exchange and the history, its button
// posts to the existing endpoint, and the 5-minute reload waits only while it is open.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_flow_browser.mjs   (SHOTS=<dir> saves screenshots)

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_flow_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"] });
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; const i = buf.indexOf("\n"); if (i !== -1) resolve(JSON.parse(buf.slice(0, i))); });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
}).catch(e => { console.error(e); cleanup(); process.exit(1); });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); else console.log(`  ok  ${name}`); };

async function runView(name, viewport) {
  console.log(`[${name}] ${viewport.width}x${viewport.height}`);
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("Failed to load resource")) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  const rows = page.locator("tr[data-flow-id]"), row = id => page.locator(`tr[data-flow-id="${id}"]`);
  const shot = async what => { if (process.env.SHOTS) await page.screenshot({ path: path.join(process.env.SHOTS, `${name}-${what}.png`) }); };
  const noScroll = async what => check(`no page-level horizontal scroll: ${what}`, await page.evaluate(() =>
    document.scrollingElement.scrollWidth <= document.scrollingElement.clientWidth + 1));

  await page.goto(`${info.url}#/all/projects/flow`, { waitUntil: "networkidle" });
  await rows.first().waitFor();
  check("one row per item", await rows.count() === 7, String(await rows.count()));
  check("seven stage columns", await page.locator(".flow thead th.flow-st").count() === 7);
  const tops = await row("ds").locator("td").evaluateAll(tds => new Set(tds.map(t => Math.round(t.getBoundingClientRect().top))).size);
  check("a row's cells sit on one line", tops === 1, String(tops));
  const bug = row("acme/shop#2008");
  check("a bug has a dash in its first three stages", (await bug.locator("td.flow-skip").allInnerTexts()).join("") === "---");
  check("a project has no dash", await row("ds").locator("td.flow-skip").count() === 0);
  check("no recorded time reads unknown", await bug.locator(".flow-age").innerText() === "unknown");
  const late = row("apgone").locator(".flow-age");
  const colour = await late.evaluate(e => getComputedStyle(e).borderTopColor);
  check("over the limit is a red pill", await late.innerText() === "20d" && (await late.getAttribute("class")).includes("flow-over") && colour === "rgb(235, 87, 87)", colour);
  const stuck = row("acme/shop#1793").locator(".flow-age");
  check("a stuck bug says stuck, not red", await stuck.innerText() === "stuck" && (await stuck.getAttribute("class")).includes("flow-stuck") && !(await stuck.getAttribute("class")).includes("flow-over"));
  check("a stuck bug is not counted over limit", (await page.locator(".flow-bar .meta-line").innerText()).includes("2 over limit"), await page.locator(".flow-bar .meta-line").innerText());
  check("a seen stage change dates a bug", await row("acme/shop#1763").locator(".flow-age.flow-over").innerText() === "4d");
  check("within the limit is not red", await row("ds").locator(".flow-age.flow-over").count() === 0);
  check("waits on you: the question is the next action", (await row("rel").innerText()).includes("waits on you") && (await row("rel").innerText()).includes("Validate the release prototype"));
  check("says when it was read", (await page.locator(".flow-bar .meta-line").innerText()).match(/projects as of .*\d\d:\d\d · bugs as of .*\d\d:\d\d/) !== null);
  check("no source warning", await page.locator(".banner.warn[role=status]").count() === 0);
  const box = await page.locator(".flow-box").evaluate(e => [e.scrollWidth, e.clientWidth]);
  check("the table scrolls inside its box when narrow", name === "mobile" ? box[0] > box[1] : box[0] <= box[1] + 1, box.join("/"));
  await noScroll("flow");
  await shot("1-flow");
  if (name === "mobile") {
    await page.locator(".flow-box").evaluate(e => { e.scrollLeft = e.scrollWidth; });
    await shot("2-flow-scrolled");
    await page.locator(".flow-box").evaluate(e => { e.scrollLeft = 0; });
  }

  await page.click('[data-flow-kind="bug"]');
  check("filter: bugs", await rows.count() === 3, String(await rows.count()));
  await page.click('[data-flow-kind="feature"]');
  check("filter: features", await rows.count() === 4, String(await rows.count()));
  await page.click('[data-flow-kind="all"]');
  await page.click("[data-flow-wait]");
  check("filter: waiting on me", await rows.count() === 2 && await row("rel").count() === 1 && await row("acme/shop#1793").count() === 1, String(await rows.count()));
  await shot("3-waiting");
  await page.reload({ waitUntil: "networkidle" });
  await rows.first().waitFor();
  check("the filter survives a reload", await rows.count() === 2);
  await page.click("[data-flow-wait]");
  await page.click('#ptabs a:has-text("Pulse App")');
  await page.waitForFunction(() => document.querySelectorAll("tr[data-flow-id]").length === 1);
  check("filter: product", await row("acme/shop#1763").count() === 1);
  await page.click('#ptabs a:has-text("All")');
  await page.waitForFunction(() => document.querySelectorAll("tr[data-flow-id]").length === 7);

  const chip = page.locator("#askCtx");
  await row("ds").locator("[data-ask-kind]").click();
  await page.waitForSelector("#askAgent");
  check("Ask on a project row: that project", (await chip.innerText()).includes("ds"), await chip.innerText());
  await noScroll("panel on a project row");
  await page.click("[data-ask-close]");
  await row("acme/shop#2008").locator("[data-ask-kind]").click();
  await page.waitForFunction(() => document.querySelector("#askCtx").innerText.includes("Premium post"));
  check("Ask on a bug row: that bug", (await chip.innerText()).startsWith("Item"), await chip.innerText());
  await page.waitForSelector("#askAgent");
  await noScroll("panel on a bug row");
  await shot("4-ask-bug");
  await page.click("[data-ask-close]");

  const dw = page.locator("#flowDrawer"), body = page.locator("#flowDwBody"), isOpen = () => dw.evaluate(d => d.open);
  const openRow = async id => { await row(id).locator(".flow-id").click(); await body.locator(".flow-facts").waitFor(); };
  const noDrawerScroll = async what => {
    await noScroll(what);
    check(`no sideways scroll in the drawer: ${what}`, await dw.locator(".dw-body").evaluate(e => e.scrollWidth <= e.clientWidth + 1));
  };
  check("Ask on a row does not open the drawer", !(await isOpen()));
  await row("rel").locator("[data-ask-kind]").press("Enter");
  check("Enter on the row's Ask button: the panel only", !(await isOpen()) && await page.locator("#askPanel").evaluate(d => d.open));
  await page.click("[data-ask-close]");

  await row("rel").focus();
  await page.keyboard.press("Enter");
  await body.locator(".flow-facts").waitFor();
  check("Enter on a row opens its drawer", await isOpen());
  check("stage, owner and time against the limit", /Prototype[\s\S]*Owner[\s\S]*1d · limit 7d/i.test(await body.locator(".flow-facts").innerText()), await body.locator(".flow-facts").innerText());
  check("the time bar", await body.locator(".flow-meter i").getAttribute("style") === "width:14%", await body.locator(".flow-meter i").getAttribute("style"));
  const talk = await body.locator(".flow-conv").innerText();
  check("a P1 exchange shows", talk.includes("Why is it still waiting?") && talk.includes("Version 2 needs your OK"), talk);
  check("history says since when", /Stage changes are recorded since \d{4}-\d\d-\d\d\./.test(await body.innerText()));
  check("the first sight is not dressed up as a move", (await body.locator(".flow-tl li").allInnerTexts()).join("|").startsWith("First seen in Prototype"));
  check("an open drawer holds the 5-minute reload", await page.evaluate(() => !quiet()));
  await noDrawerScroll("drawer on a waiting project");
  await shot("5-drawer-waiting");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#flowDrawer").open);
  check("Escape closes it", !(await isOpen()));
  check("the focus goes back to the row", await page.evaluate(() => document.activeElement.dataset.flowId) === "rel");
  check("then the reload counts down again", await page.evaluate(() => quiet()));
  await page.keyboard.press(" ");
  await body.locator(".flow-facts").waitFor();
  check("Space opens a row too", await isOpen());
  await page.click("#flowDrawer [data-flow-close]");

  await openRow("rel");
  await page.keyboard.press("/");
  await page.waitForSelector("#askAgent");
  check("/ in the drawer asks about the item", (await chip.innerText()).includes("rel"), await chip.innerText());
  await page.fill("#askIn", `What changes in v2, ${name}?`);
  await page.press("#askIn", "Enter");
  await page.waitForFunction(n => document.querySelector("#askTh").innerText.includes(`What changes in v2, ${n}?`), name);
  await page.keyboard.press("Escape");
  await page.waitForFunction(n => document.querySelector("#flowDwBody .flow-conv").innerText.includes(`What changes in v2, ${n}?`), name);
  check("Escape closes the panel first, and the drawer shows the new question", await isOpen());
  check("the drawer has no dead buttons on an exchange", await body.locator(".flow-conv button").count() === 0);
  // opened by the button, which the reload on close replaces: the focus must not fall to the page
  await body.locator(".flow-next [data-ask-kind]").click();
  await page.waitForSelector("#askAgent");
  const reloaded = page.waitForResponse(r => r.url().includes("/api/flow/item"));
  await page.keyboard.press("Escape");
  await reloaded;
  await page.waitForTimeout(200);  // the redraw that follows the answer
  check("the focus returns to the drawer when Ask closes over it", await page.evaluate(() => !!document.activeElement.closest("#flowDrawer")), await page.evaluate(() => document.activeElement.tagName));
  const next = await body.locator(".flow-next").innerText();
  check("a preview above Validate names what it approves", /Validate approves the prototype "Release notes" \(rel-proto\), version 2\. There is no undo\.[\s\S]*Validate v2/.test(next), next);
  check("the drawer's project link is a real link", await body.locator('a:has-text("Open the project")').getAttribute("href").then(h => h.endsWith("projects/cards/rel")));
  await shot("5b-drawer-validate-preview");

  // a newer version lands while the drawer is open: the real server refuses, and the drawer says why
  const protos = path.join(info.factoryHome, "protos.json"), before = fs.readFileSync(protos, "utf8");
  const newer = JSON.parse(before);
  newer[0].versions.unshift({ v: 3, status: "waiting" });
  fs.writeFileSync(protos, JSON.stringify(newer));
  await body.locator("[data-flow-act]").click();
  await page.waitForSelector("#flowDrawer .ff-toast.toast-err");
  const refused = await dw.locator(".ff-toast").innerText();
  check("a 409 on Validate shows the server's message", refused === "Not done: v3 replaced v2", refused);
  await shot("5c-drawer-409");
  await page.waitForFunction(() => document.querySelector("#flowDwBody [data-flow-act]")?.innerText === "Validate v3");
  check("then the drawer offers the new version", JSON.parse(fs.readFileSync(protos, "utf8"))[0].versions[0].status === "waiting");
  fs.writeFileSync(protos, before);
  await page.click("#flowDrawer [data-flow-close]");

  // markup in stored text stays text
  const evil = '<img src=x onerror="window.pwned=1">';
  await page.route(/\/api\/flow\/item/, async route => {
    const d = await (await route.fetch()).json();
    Object.assign(d.row, { title: evil, next: evil, owner: { kind: "agent", name: evil } });
    d.action = { kind: "validate", proto: evil, v: evil, name: evil, url: null };
    d.history = { note: evil, items: [{ at: "2030-01-01T00:00:00Z", text: evil }] };
    d.warnings = [evil];
    await route.fulfill({ json: d });
  });
  await openRow("rel");
  check("markup in a title is escaped", await body.locator(".dw-title").innerText() === evil && await dw.locator("img").count() === 0
    && await page.evaluate(() => !window.pwned), String(await dw.locator("img").count()));
  await page.unroute(/\/api\/flow\/item/);
  await page.click("#flowDrawer [data-flow-close]");

  // the panel is already open on the page: asking from the drawer moves it to the row
  await page.click("#askBtn");
  await page.waitForFunction(() => document.querySelector("#askCtx").innerText.startsWith("Page"));
  await row("rel").focus();
  await page.keyboard.press("Enter");
  await body.locator(".flow-facts").waitFor();
  await page.keyboard.press("Control+k");
  await page.waitForFunction(() => document.querySelector("#askCtx").innerText.includes("rel"));
  check("Ctrl-K from the drawer: the row is the context of an open panel", !(await chip.innerText()).startsWith("Page"), await chip.innerText());
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#askPanel").open);
  await page.click("#flowDrawer [data-flow-close]");
  await openRow("rel");

  const posts = [];
  await page.route(/\/api\/(pm|protos)(\?|$)/, async route => {
    const req = route.request();
    if (req.method() !== "POST") return route.continue();
    posts.push([new URL(req.url()).pathname, req.postDataJSON()]);
    const json = req.url().includes("/api/pm") ? { ok: true, thread: "t" } : { delivered: true, to: "the agent", version: { v: 2, status: "waiting" } };
    await route.fulfill({ json });
  });
  if (name === "desktop") {
    await body.locator("[data-flow-act]").click();
    await page.waitForSelector("#flowDrawer .ff-toast");
    check("Validate posts to /api/protos", JSON.stringify(posts) === JSON.stringify([["/api/protos", { id: "rel-proto", v: 2, action: "validate" }]]), JSON.stringify(posts));
  }
  await page.click("#flowDrawer [data-flow-close]");

  await openRow("apgone");
  check("over the limit: red full bar", await body.locator(".flow-meter.flow-over i").getAttribute("style") === "width:100%");
  check("no conversation yet says so", (await body.locator(".flow-conv").innerText()).includes("No question about this item yet."));
  await shot("6-drawer-stuck");
  posts.length = 0;
  check("the stuck row offers Unstick", await body.locator("[data-flow-act]").innerText() === "Unstick");
  const table = /\/api\/flow(\?|$)/;
  await page.route(table, route => route.fulfill({ status: 500, json: { error: "disk full" } }));
  await body.locator("[data-flow-act]").click();
  await page.waitForSelector("#flowDrawer .ff-toast");
  await page.waitForFunction(() => document.querySelector("#flowDrawer .ff-toast")?.innerText === "Agent asked: the dispatcher launches it. The table was not refreshed: disk full");
  check("a failed refresh after an action keeps the table", await rows.count() === 7 && await page.locator("[data-flow-retry]").count() === 0, String(await rows.count()));
  await shot("6b-refresh-failed");
  await page.unroute(table);
  check("Unstick posts to /api/pm", JSON.stringify(posts) === JSON.stringify([["/api/pm", { action: "unstick", feature: "apgone" }]]), JSON.stringify(posts));
  await page.unroute(/\/api\/(pm|protos)(\?|$)/);
  await page.mouse.click(5, 5);
  if (await isOpen()) await page.keyboard.press("Escape");

  await openRow("ds");
  const log = (await body.locator(".flow-tl li").allInnerTexts()).join("|");
  check("the feature's log is in the history, newest first", /First seen in Build.*\|f1: prototype validated.*\|f1: launched prototyper/.test(log), log);
  await page.click("#flowDrawer [data-flow-close]");

  await openRow("acme/shop#1763");
  check("a bug's stage timeline", /Moved from Build to Review.*\|First seen in Build/.test((await body.locator(".flow-tl li").allInnerTexts()).join("|")));
  check("a bug has no action button, and links its issue", await body.locator("[data-flow-act]").count() === 0 && await body.locator('a[href="https://example.test/acme/shop/1763"]').count() === 1);
  await noDrawerScroll("drawer on a bug");
  await shot("7-drawer-bug");
  await page.click("#flowDrawer [data-flow-close]");

  if (name === "mobile") {  // last, since it changes the stored prototype: the real round trip
    await openRow("rel");
    await body.locator("[data-flow-act]").click();
    await page.waitForFunction(() => !document.querySelector("#flowDwBody [data-flow-act]"));
    check("a real validate removes the button", (await body.innerText()).includes("Answer in Today"));
    await shot("8-drawer-validated");
    await body.locator(".flow-next [data-ask-today]").click();
    await page.waitForSelector("#main [data-form]");
    check("Answer in Today opens that question and closes the drawer", !(await isOpen()) && (await page.locator("#main [data-form]").count()) === 1 && page.url().includes("today/waiting"));
  } else {
    await openRow("ds");
    await body.locator('a:has-text("Open the project")').click();
    await page.waitForFunction(() => location.hash.includes("projects/cards/ds"));
    check("the project link closes the row drawer", !(await isOpen()));
    await page.goto(`${info.url}#/all/projects/flow`, { waitUntil: "networkidle" });
    await rows.first().waitFor();
    await page.click("#askBtn");
    await openRow("rel");
    await body.locator(".flow-next [data-ask-today]").click();
    await page.waitForSelector("#main [data-form]");
    const panel = await page.locator("#askPanel").evaluate(d => [d.open, d.matches(":modal")]);
    check("an Ask panel left open stays beside the next page, not modal over it", panel[0] && !panel[1], String(panel));
    await page.click("[data-ask-close]");
  }

  // a source error is often one long URL: it must wrap, not widen the page
  await page.goto(`${info.url}#/all/projects/flow`, { waitUntil: "networkidle" });
  await rows.first().waitFor();
  await page.evaluate(() => { flowUI.data.warnings = [`bug board: gh api search/issues?q=${"repo%3Aacme%2Fshop+".repeat(30)}`]; render(); });
  await noScroll("a long source warning");

  check("no console errors", errors.length === 0, errors.join(" | "));
  await page.close();
}

try {
  await runView("desktop", { width: 1280, height: 900 });
  await runView("mobile", { width: 390, height: 844 });
} catch (e) {
  problems.push(e.stack || String(e));
}
await browser.close();
cleanup();
if (problems.length) { console.error("\nFAIL\n" + problems.join("\n")); process.exit(1); }
console.log("\nAll Flow browser checks passed");
