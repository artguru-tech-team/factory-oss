// Playwright check for sharing a prototype outside the factory (feature f5), at 1280 and 390 px.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_shares_browser.mjs   (SHOTS=/tmp saves /tmp/f5-*.png)

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const pwPath = process.env.PLAYWRIGHT;
if (!pwPath) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(pwPath);

const proc = spawn("python3", [path.join(__dirname, "setup_shares_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; const i = buf.indexOf("\n"); if (i !== -1) resolve(JSON.parse(buf.slice(0, i))); });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
}).catch(e => { console.error(e); cleanup(); process.exit(1); });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name}${extra ? ": " + extra : ""}`); else console.log(`  ok  ${name}`); };
const shots = process.env.SHOTS || "";
const shot = async (page, name) => { if (shots) await page.screenshot({ path: path.join(shots, `f5-${name}.png`), fullPage: false }); };

try {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (m.type() === "error" && !/Content Security Policy|Failed to load resource/.test(m.text())) errors.push(m.text()); });
  page.on("dialog", d => d.accept(d.type() === "prompt" ? "7" : undefined));

  await page.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  const row = page.locator(`.proto-lrow[data-popen="${info.proto}"]`).first();
  await row.locator(".share-pill").waitFor();
  check("c62 list row shows Shared with the working link count", (await row.locator(".share-pill").innerText()) === "Shared · 1");

  // c62: open the panel, Share outside, Anyone with the link, Create link -> Copy
  await row.locator(".nm").click();
  const dw = page.locator("#protoDrawer");
  await dw.locator("#shareBox").waitFor();
  await shot(page, "1280-panel");
  const box = dw.locator("#shareBox");
  const boxText = await box.innerText();
  check("c69 the old link row shows Shows v1, v2 is newer, not shared, and its views",
    boxText.includes("Shows v1") && boxText.includes("v2 is newer, not shared") && /\d+ views?/.test(boxText), boxText);
  check("c66 the expired link is under Stopped links as Time is up", boxText.includes("Stopped links") && boxText.includes("Time is up"));
  await box.locator("[data-sh-share]").click();
  const dlg = page.locator("#shareDlg");
  await dlg.waitFor({ state: "visible" });
  await shot(page, "1280-dialog");

  // c63: invite by email with no address -> Create link disabled; a bad address -> message
  await dlg.locator('input[name="shAcc"][value="emails"]').check();
  check("c63 Create link is disabled with no email", await dlg.locator("[data-sh-create]").isDisabled());
  await dlg.locator("#shEmailIn").fill("not-an-email");
  await dlg.locator("[data-sh-add]").click();
  check("c63 an invalid address is refused with a message",
    (await dlg.locator(".sh-err[role=alert]").innerText()).includes("not an email") && await dlg.locator(".sh-chip").count() === 0);
  await dlg.locator('input[name="shAcc"][value="anyone"]').check();

  // c70: the first create fails -> nothing shared, Try again creates the link
  let failed = false;
  await page.route(/\/api\/shares(\?|$)/, route => {
    if (route.request().method() === "POST" && !failed) { failed = true; return route.fulfill({ status: 500, contentType: "application/json", body: '{"error":"server error"}' }); }
    return route.continue();
  });
  await dlg.locator("[data-sh-create]").click();
  await dlg.locator(".sh-alert[role=alert]").waitFor();
  const errText = await dlg.locator(".sh-alert").innerText();
  check("c70 an error says nothing was shared", errText.includes("Nothing was shared") && errText.includes("not created"), errText);
  check("c70 the button reads Try again", (await dlg.locator("[data-sh-create]").innerText()) === "Try again");
  await shot(page, "1280-create-failed");
  await dlg.locator("[data-sh-create]").click();
  await dlg.locator("#shDoneH").waitFor();
  await page.unroute(/\/api\/shares(\?|$)/);
  const newUrl = await dlg.locator('input[aria-label="Shared link"]').inputValue();
  check("c62/c70 Try again creates the link and shows it with Copy", newUrl.includes("/s/") && await dlg.locator("[data-sh-copy]").isVisible());
  await dlg.locator("[data-sh-copy]").click();
  check("c62 Copy puts the link on the clipboard", (await page.evaluate(() => navigator.clipboard.readText())) === newUrl);
  await shot(page, "1280-link-ready");
  await dlg.locator("[data-sh-close]").last().click();
  await page.locator("#protoDwClose").click();
  check("c62 the row count goes up to 2", (await row.locator(".share-pill").innerText()) === "Shared · 2");

  // c62: the link opens only that prototype
  const out = await ctx.newPage();
  await out.goto(newUrl);
  const frameSrc = await out.locator("iframe").getAttribute("src");
  check("c62 the outsider page frames only this link's prototype", frameSrc.endsWith("/p") && frameSrc.startsWith(new URL(newUrl).pathname));
  check("c62 the outsider page has no dashboard link", await out.locator('a[href*="api/"], a[href*="#/"]').count() === 0);

  // c68: change things, see the note, Start over and reload give the first state; nothing posted to the factory
  const posts = [];
  out.on("request", r => { if (r.method() !== "GET") posts.push(r.url()); });
  check("c68 the note says nothing is saved", (await out.locator("[role=note]").innerText()).includes("Nothing you do here is saved"));
  const fr = out.frameLocator("iframe");
  await fr.locator("#n").fill("Try a step");
  await fr.locator("button").click();
  check("c68 the outsider can change the prototype", await fr.locator("li").count() === 2);
  await shot(out, "1280-outsider");
  await out.locator("a:has-text('Start over')").click();
  await fr.locator("li").first().waitFor();
  await out.waitForTimeout(300);
  check("c68 Start over returns it to its first state", await fr.locator("li").count() === 1);
  await fr.locator("#n").fill("Again");
  await fr.locator("button").click();
  await out.reload();
  check("c68 reloading returns it to its first state", await fr.locator("li").count() === 1);
  check("c68 nothing was sent to the factory", posts.length === 0, posts.join(" "));

  // c69: the old link still shows v1; Show v2 instead moves the same link
  await page.locator(".proto-lrow .nm").first().click();
  await dw.locator(`[data-sh-move="${info.old}"]`).click();
  await page.waitForFunction(id => !document.querySelector(`[data-sh-move="${id}"]`), info.old);
  check("c69 Show v2 instead moves the link to v2", (await dw.locator(`[data-sh-row="${info.old}"]`).innerText()).includes("Shows v2"));

  // c67: switch it off -> the next open says so; on again -> it works
  await dw.locator(`[data-sh-toggle="${info.old}"]`).click();
  await page.waitForFunction(id => document.querySelector(`[data-sh-toggle="${id}"]`)?.getAttribute("aria-pressed") === "false", info.old);
  await out.goto(info.oldUrl);
  check("c67 the next open says This link was switched off", (await out.locator("h1").innerText()) === "This link was switched off");
  await dw.locator(`[data-sh-toggle="${info.old}"]`).click();
  await page.waitForFunction(id => document.querySelector(`[data-sh-toggle="${id}"]`)?.getAttribute("aria-pressed") === "true", info.old);
  await out.goto(info.oldUrl);
  check("c67 switched back on, it works again", await out.locator("iframe").count() === 1);
  await dw.locator(`[data-sh-toggle="${info.gone}"]`).click();  // Time is up: the prompt answers 7 more days
  await page.waitForFunction(id => document.querySelector(`[data-sh-toggle="${id}"]`)?.getAttribute("aria-pressed") === "true", info.gone);
  check("c66 an expired link switched on with more days works again", (await dw.locator(`[data-sh-row="${info.gone}"]`).innerText()).includes("Working"));
  const dead = await page.evaluate(() => shLinkRow({id: "sdead", proto: "x", v: 1, access: "anyone", emails: [], ends: null,
    on: true, offAt: null, opens: 0, status: "dead", url: null, latest: 1}));
  check("a link whose key was deleted says so, with no switch or URL",
    dead.includes("Key deleted, make a new link") && !dead.includes("data-sh-toggle") && !dead.includes("sh-url") && !dead.includes("null"));
  check("no console errors (desktop)", errors.length === 0, errors.join(" | "));

  // c71 (manual, checked by the owner): a look at 390 px for the screenshot
  const m = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await m.goto(info.oldUrl);
  const over = await m.evaluate(() => document.scrollingElement.scrollWidth > document.scrollingElement.clientWidth + 1);
  check("390 px: the outsider page has no sideways scroll", !over);
  await shot(m, "390-outsider");
  await m.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  await m.locator(".proto-lrow .nm").first().click();
  await m.locator("#shareBox [data-sh-share]").click();
  await m.locator("#shareDlg").waitFor({ state: "visible" });
  const dlgOver = await m.locator("#shareDlg .dw-body").evaluate(el => el.scrollWidth > el.clientWidth + 1);
  check("390 px: the share dialog has no sideways scroll", !dlgOver);
  await shot(m, "390-dialog");
} catch (e) {
  problems.push(e.stack || String(e));
}

await browser.close();
cleanup();
if (problems.length) { console.error("\nFAIL\n" + problems.join("\n")); process.exit(1); }
console.log("\nAll shared-link browser checks passed");
