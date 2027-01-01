// Playwright browser test for the phone app (template/phone.html) and Settings > Phones on the desktop:
// pairing by code with the number match, no secret in any URL (c20), approve (c25), offline with queued answers (c27),
// removal from the desktop (c29).
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_phone_browser.mjs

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

const proc = spawn("python3", [path.join(__dirname, "setup_phone_browser.py")], {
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
const { base, key, ids } = info;
// the desktop under a host name: the server draws no QR for a loopback address (a phone cannot open it).
// The phone stays on 127.0.0.1, a secure origin, so the service worker and push work over http
const deskBase = base.replace("127.0.0.1", "factory.test");

const browser = await chromium.launch({ args: ["--no-sandbox", "--host-resolver-rules=MAP factory.test 127.0.0.1"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); };
const shot = async (page, name) => { if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + ".png") }); };

// the desktop, signed in with the machine key: the key leaves the address bar
const desk = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
desk.on("pageerror", e => problems.push(`desktop page error: ${e.message}`));
desk.on("dialog", d => d.accept());
await desk.goto(`${deskBase}/?k=${key}`);
check("desktop: key in no cookie", !(await desk.context().cookies()).some(c => c.value.includes(key)));
await desk.evaluate(() => { location.hash = navHref("all", "settings", "people", "phones"); });
await desk.waitForSelector('[data-ph="add"]');
await shot(desk, "desk-phones-empty");

// the phone
const phoneCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
  userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1" });
const urls = [];
phoneCtx.on("request", r => urls.push(r.url()));
const ph = await phoneCtx.newPage();
ph.on("pageerror", e => problems.push(`phone page error: ${e.message}`));
await ph.goto(`${base}/m/`);
await ph.waitForSelector("text=Sign in this phone");
await shot(ph, "phone-1-pair");

// c20, c23: pair by the typed code and the number match
await desk.click('[data-ph="add"]');
await desk.waitForSelector('img[alt="Pairing QR code"]');
const code = (await desk.textContent("text=/^[0-9]{3} [0-9]{3}$/")).replace(" ", "");
await shot(desk, "desk-phones-qr");
await ph.fill("#code", code);
await ph.click('[data-act="code"]');
await ph.waitForSelector(".num");
const number = (await ph.textContent(".num")).trim();
await shot(ph, "phone-2-number");
await desk.waitForSelector(`[data-ph="confirm"][data-ph-n="${number}"]`, { timeout: 8000 });
await shot(desk, "desk-phones-which-number");
await desk.click(`[data-ph="confirm"][data-ph-n="${number}"]`);
await ph.waitForSelector("text=One notice a day", { timeout: 8000 });
await shot(ph, "phone-3-push");
await ph.click('[data-act="push-skip"]');
await ph.waitForSelector(`[data-answer="${ids.merge}"]`);
await shot(ph, "phone-4-inbox");
const cookies = await phoneCtx.cookies();
const session = cookies.find(c => c.name === "factory_phone");
check("session cookie is HttpOnly", session && session.httpOnly, JSON.stringify(session));
for (const u of urls) for (const s of [key, code, session && session.value]) check("no secret in a URL", !s || !u.includes(s), u);
const stored = await ph.evaluate(() => Object.keys(localStorage).sort().join(","));
check("localStorage keeps no secret", !/token|session|key|code/i.test(stored), stored);
check("no secret in localStorage values", !(await ph.evaluate(s => JSON.stringify(localStorage).includes(s), session.value)));
await desk.waitForSelector("text=Paired phones");
await desk.waitForFunction(() => document.querySelectorAll('[data-ph="remove"]').length === 1, null, { timeout: 8000 });

// c25: Approve on the phone, the answer reaches the server after the Undo window
await ph.click(`[data-answer="${ids.merge}"][data-choice="a"]`);
await ph.waitForSelector(".toast");
check("approved item leaves the phone inbox", await ph.locator(`[data-answer="${ids.merge}"]`).count() === 0);
const answered = async id => desk.evaluate(async id => (await (await fetch("api/answers" + Q)).json())[id], id);
await ph.waitForTimeout(6000);
check("the answer shows on the desktop", (await answered(ids.merge))?.choice === "a", JSON.stringify(await answered(ids.merge)));

// c24 in the UI: snooze, Undo
await ph.click(`[data-snooze="${ids.deploy}"]`);
await ph.click('[data-when]:has-text("Tomorrow")');
check("snoozed item in Snoozed", await ph.locator(`[data-back="${ids.deploy}"]`).count() === 1);
await shot(ph, "phone-5-snoozed");
await ph.click('[data-act="undo"]');
check("undo brings it back", await ph.locator(`[data-snooze="${ids.deploy}"]`).count() === 1);

// c27: offline, the saved inbox, a queued answer sent once back online
await ph.reload();  // the service worker now controls the page
await ph.waitForSelector(`[data-answer="${ids.deploy}"]`);
await ph.evaluate(() => navigator.serviceWorker.ready);
await phoneCtx.setOffline(true);
await ph.reload();
await ph.waitForSelector("text=Offline. Showing the inbox saved", { timeout: 8000 });
check("saved inbox shows offline", await ph.waitForSelector(`[data-answer="${ids.deploy}"]`, { timeout: 5000 }).then(() => true, () => false));
await ph.click(`[data-answer="${ids.deploy}"][data-choice="b"]`);
await shot(ph, "phone-6-offline");
await ph.waitForTimeout(6000);
check("offline answer is queued", await ph.evaluate(() => JSON.parse(localStorage.getItem(APP + "queue") || "[]").length) === 1);
check("not on the server while offline", !(await answered(ids.deploy)));
await phoneCtx.setOffline(false);
await ph.waitForFunction(() => JSON.parse(localStorage.getItem(APP + "queue") || "[]").length === 0, null, { timeout: 8000 }).catch(() => {});
check("queued answer sent once online", (await answered(ids.deploy))?.choice === "b", JSON.stringify(await answered(ids.deploy)));

// c29: removed on the desktop
await desk.click('[data-ph="remove"]');
await desk.waitForSelector("text=No phone paired yet.");
await ph.reload();
await ph.waitForSelector("text=This phone was removed", { timeout: 8000 });
check("saved inbox wiped", await ph.evaluate(() => localStorage.length) === 0);
await shot(ph, "phone-7-removed");

// the QR link in a browser (no session): the number page
await desk.click('[data-ph="add"]');
await desk.waitForSelector('img[alt="Pairing QR code"]');
const qrUrl = await desk.evaluate(() => PH.mine.url);
check("QR link holds only the request id", /\/pair\?r=[A-Za-z0-9_-]{22}$/.test(qrUrl), qrUrl);
const scan = await (await browser.newContext({ viewport: { width: 390, height: 844 } })).newPage();
await scan.goto(qrUrl);
await scan.waitForSelector(".num");
await shot(scan, "phone-8-scanned");
await desk.waitForSelector('[data-ph="deny"]:has-text("Not me")', { timeout: 8000 });
await desk.click('[data-ph="deny"]:has-text("Not me")');
await scan.waitForSelector("text=This phone was not signed in", { timeout: 8000 });
await shot(scan, "phone-9-refused");

await browser.close();
if (problems.length) {
  console.error("FAIL\n" + problems.join("\n"));
  process.exit(1);
}
console.log("ok: phone browser test");
proc.kill();
process.exit(0);
