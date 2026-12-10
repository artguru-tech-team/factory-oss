// Playwright check for Projects > Flow (1280 and 390 px): one row per item, a bug shows a dash in its first three
// stages, an over-limit age is a red pill, "unknown" where no time was recorded, the type, waiting and product
// filters, Ask opens the panel with the row as context, the table scrolls inside its box and the page never does.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_flow_browser.mjs   (SHOTS=<dir> saves screenshots)

import { spawn } from "node:child_process";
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
