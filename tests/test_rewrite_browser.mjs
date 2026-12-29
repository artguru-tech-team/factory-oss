// Playwright browser test for f6, inbox items rewritten for quick reading: prototype cases c1, c3 to c7 on the real
// page. Rewrite (loading, then the done note), Try again after a failure, the guard's refusal, See original, Undo,
// a fresh pending item, a stale one, and a 390 px screen.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_rewrite_browser.mjs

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

const proc = spawn("python3", [path.join(__dirname, "setup_rewrite_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
process.on("exit", () => { try { proc.kill("SIGTERM"); } catch (_) {} });
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const i = buf.indexOf("\n");
    if (i !== -1) try { resolve(JSON.parse(buf.slice(0, i))); } catch (e) { reject(e); }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const { ids } = info;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); };
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
page.on("pageerror", e => problems.push(`page error: ${e.message}`));
const shot = async name => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + ".png"), fullPage: true }); };

const row = id => page.locator(`#main .ib[data-id="${id}"]`);
const title = async id => (await row(id).locator(".ib-row .t").first().textContent()).trim();
const open = async id => { await row(id).locator("[data-lever]").first().click(); await row(id).locator(".rw-bar").waitFor(); };
const bar = async id => (await row(id).locator(".rw-bar").textContent()).trim();
const body = async id => (await row(id).locator(".ib-body").textContent()).replace(/\s+/g, " ");

await page.goto(info.url + "#/all/inbox/waiting", { waitUntil: "load" });
await page.waitForSelector("#main .ib");

// c1: an item that landed rewritten shows only the rewritten text; a fresh pending one waits behind a placeholder
check("c1 rewritten title", (await title(ids.done)).startsWith("Decide: "), await title(ids.done));
await open(ids.done);
check("c1 no original context", (await row(ids.done).locator(".ib-body > p.ctx").allTextContents()).join("|").trim() === "Open project",
  JSON.stringify(await row(ids.done).locator(".ib-body > p.ctx").allTextContents()));
check("c1 context as short lines", await row(ids.done).locator(".rw-lines li").count() === 1);
check("c1 badge", (await bar(ids.done)).includes("Rewritten for quick reading"), await bar(ids.done));
check("c1 options kept", (await row(ids.done).locator(".opt").allTextContents()).join("|").includes("Refund the buyer"));
check("fresh pending placeholder", (await row(ids.fresh).textContent()).includes("rewriting before it lands"), await row(ids.fresh).textContent());
await shot("1-landed");

// c7: See original shows the agent's text; Undo rewrite brings it back with the Rewrite button
await row(ids.done).locator("[data-rw-orig]").click();
check("c7 see original", (await row(ids.done).locator(".rw-orig").textContent()).includes("Question about the refund"));
await shot("2-see-original");
await row(ids.done).locator("[data-rw-undo]").click();
await row(ids.done).locator("[data-rw]").waitFor();
check("c7 undo shows the original title", (await title(ids.done)).startsWith("Question about the refund"), await title(ids.done));
check("c7 Rewrite button returns", (await row(ids.done).locator("[data-rw]").textContent()).trim() === "Rewrite");

// an urgent item stays answerable while its rewrite runs
check("urgent pending stays answerable", (await title(ids.gate)).startsWith("Fresh gate about EUR 12.40"), await title(ids.gate));
await open(ids.gate);
check("urgent pending note", (await bar(ids.gate)).includes("Rewriting"), await bar(ids.gate));
check("urgent pending options", await row(ids.gate).locator(".opt").count() === 2);

// a held "Do it" is never rewritten: no Rewrite button
await open(ids.held);
check("held Do it has no Rewrite button", await row(ids.held).locator("[data-rw]").count() === 0, await bar(ids.held));

// c4: a stale pending rewrite shows the original text with a note and a Rewrite button; nothing is lost
check("c4 stale shows original title", (await title(ids.stale)).startsWith("Stale ask about EUR 12.40"), await title(ids.stale));
await open(ids.stale);
check("c4 note", (await bar(ids.stale)).includes("The original text is kept"), await bar(ids.stale));
check("c4 Rewrite button", (await row(ids.stale).locator("[data-rw]").textContent()).trim() === "Rewrite");
check("c4 options there", await row(ids.stale).locator(".opt").count() === 2);

// c5: Rewrite on an older item: loading, then the rewritten text with a done note, and no Rewrite button
await open(ids.orig);
check("c5 original before", (await title(ids.orig)).startsWith("Credits pack order"));
await row(ids.orig).locator("[data-rw]").click();
check("c5 loading", (await bar(ids.orig)).includes("Rewriting"), await bar(ids.orig));
await shot("3-loading");
await row(ids.orig).locator("[data-rw-undo]").waitFor({ timeout: 20000 });
check("c5 rewritten title", (await title(ids.orig)).startsWith("Decide: "), await title(ids.orig));
check("c5 done note", /Rewritten\. \d+ words (down )?to \d+\./.test(await bar(ids.orig)), await bar(ids.orig));
check("c5 steps", await row(ids.orig).locator(".rw-steps li").count() === 2);
check("c5 no Rewrite button", await row(ids.orig).locator("[data-rw]").count() === 0);
await shot("4-done");

// c3: a rewrite that drops a kept value is refused; the card names it and keeps the original
await open(ids.drop);
await row(ids.drop).locator("[data-rw]").click();
await row(ids.drop).locator(".rw-bar .err").waitFor({ timeout: 20000 });
check("c3 names the value", (await bar(ids.drop)).includes('"EUR 12.40"'), await bar(ids.drop));
check("c3 original kept", (await title(ids.drop)).startsWith("DROP Charge EUR 12.40 to the budget"), await title(ids.drop));
await shot("5-guard");

// c6: a failed rewrite, then Try again succeeds
await open(ids.failonce);
await row(ids.failonce).locator("[data-rw]").click();
await row(ids.failonce).locator(".rw-bar .err").waitFor({ timeout: 20000 });
check("c6 Try again", (await row(ids.failonce).locator("[data-rw]").textContent()).trim() === "Try again");
await row(ids.failonce).locator("[data-rw]").click();
await row(ids.failonce).locator("[data-rw-undo]").waitFor({ timeout: 20000 });
check("c6 rewritten after retry", (await title(ids.failonce)).startsWith("Decide: "), await title(ids.failonce));

// Focus shows the rewritten text too
await row(ids.orig).locator("[data-focus-row]").click();
await page.waitForSelector(".fc-card h2");
check("focus rewritten title", (await page.textContent(".fc-card h2")).startsWith("Decide: "), await page.textContent(".fc-card h2"));
check("focus steps", await page.locator(".fc-card .rw-steps li").count() === 2);
await shot("7-focus");
await page.keyboard.press("Escape");
await page.waitForSelector(".fc-card", { state: "detached" });

// a reload keeps what the server stored (the built page is older: the inbox poll brings the rewrites)
await page.reload({ waitUntil: "load" });
await page.waitForSelector("#main .ib");
await page.waitForFunction(id => document.querySelector(`#main .ib[data-id="${id}"] .ib-row .t`)?.textContent.startsWith("Decide: "),
  ids.orig, { timeout: 5000 }).catch(() => {});
check("reload keeps the rewrite", (await title(ids.orig)).startsWith("Decide: "), await title(ids.orig));
check("reload keeps the undo", (await title(ids.done)).startsWith("Question about the refund"), await title(ids.done));

// a phone screen
await page.setViewportSize({ width: 390, height: 844 });
await open(ids.orig);
check("no sideways scroll", await page.evaluate(() => document.documentElement.scrollWidth <= 390));
await shot("6-phone");

await browser.close();
if (problems.length) {
  console.error("FAIL\n" + problems.join("\n"));
  process.exit(1);
}
console.log("ok: rewrite browser test");
process.exit(0);
