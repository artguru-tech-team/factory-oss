// Playwright browser test for Features (U6 + U7).
// Covers:
// - Home summary banner and project card feature strips
// - Project page 7-stage track across proto, validate gate, build, failed, merge gate, released
// - Validate then Undo (verifies delayed POST does not fire on Undo, then commits after toast closes)
// - Merge then Undo (verifies delayed POST does not fire on Undo, then commits after toast closes)
// - Retry failed stage (POST /api/features action=retry)
// - New feature empty state + modal form (POST /api/features action=create with defaulted single repo)
// - PM Features tab (Projects > Lifecycle > 7 gated stages) and Today's "Needs you" feature gates
// - 390 px mobile viewport with zero horizontal scroll, zero console errors
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_features_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
let resolvedPlaywright = process.env.PLAYWRIGHT;
if (!resolvedPlaywright) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
if (!resolvedPlaywright.endsWith(".mjs") && !resolvedPlaywright.endsWith(".js")) {
  resolvedPlaywright = path.join(resolvedPlaywright, "index.mjs");
}
const { chromium } = await import(resolvedPlaywright);

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "features-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const serverProc = spawn("python3", [path.join(__dirname, "setup_features_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const info = await new Promise((resolve, reject) => {
  let buf = "";
  serverProc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const i = buf.indexOf("\n");
    if (i !== -1) {
      try { resolve(JSON.parse(buf.slice(0, i))); } catch (e) { reject(e); }
    }
  });
  serverProc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

const base = new URL(info.url);
const homeUrl = `${base.origin}/${base.search}#/acme/projects/cards`;
const pmTodayUrl = `${base.origin}/${base.search}#/acme/agents/pm/run`;
const pmFeatUrl = `${base.origin}/${base.search}#/all/projects/lifecycle/flow`;
const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const expect = (ok, msg) => { checks++; if (!ok) problems.push(msg); };
const shots = [];
const shot = async (page, name) => {
  const p = path.join(outDir, name);
  await page.screenshot({ path: p, fullPage: true });
  shots.push(p);
};

let expectHttpError = false;
async function open(viewport) {
  const page = await browser.newPage({ viewport });
  page.on("console", m => {
    if (m.type() === "error" && !m.text().includes("Content Security Policy")
        && !(expectHttpError && m.text().includes("Failed to load resource"))) {
      problems.push(`console error: ${m.text()}`);
    }
  });
  page.on("pageerror", e => problems.push(`page error: ${e.message}`));
  return page;
}

const readJson = rel => JSON.parse(fs.readFileSync(path.join(info.factoryHome, rel), "utf8"));
const getAnswers = page => page.evaluate(async url => (await fetch(url)).json(), `${base.origin}/api/answers${base.search}`);

try {
  const page = await open({ width: 1440, height: 900 });

  // 1. Home summary banner and project card strips
  await page.goto(homeUrl);
  await page.waitForSelector(".ff-sum");
  const sumText = await page.locator(".ff-sum").innerText();
  expect(sumText.includes("9 followed") && sumText.includes("3 wait on you") && sumText.includes("3 moving") && sumText.includes("2 failed"),
    `Home banner summary mismatch: ${sumText}`);
  expect((await page.locator(".ff-sum .ff-chip").count()) === 5, `Home banner chips != 5`);
  const cardStrips = await page.locator(".card .ff-card .ff-strip").count();
  expect(cardStrips === 9, `Home card feature strips ${cardStrips} != 9`);
  await shot(page, "home-features.png");

  // 2. U7: PM Today "Needs you" shows feature gates, and PM Features tab shows "Features 9" + all 4 sections
  await page.goto(pmTodayUrl);
  await page.waitForSelector(".pm-memo .pm-gate[data-ff]");
  const needsCount = await page.locator('.pm-h2:has-text("Needs you") .n').innerText();
  expect(Number(needsCount) >= 3, `PM Needs you count ${needsCount} < 3`);
  const gateIds = await page.locator(".pm-memo .pm-gate[data-ff]").evaluateAll(els => els.map(e => e.dataset.ff));
  expect(gateIds.includes("f1") && gateIds.includes("f3") && gateIds.includes("f9"), `PM Needs you missing feature gates: ${gateIds}`);
  await shot(page, "pm-needs-you.png");

  await page.goto(pmFeatUrl);
  await page.waitForSelector('[data-gsub="features"][aria-current="true"]');
  await page.waitForSelector(".ff-f[data-ff]");
  const flowTabText = (await page.locator('[data-gsub="features"]').innerText()).replace(/\s+/g, " ").trim();
  expect(flowTabText.includes("Features") && flowTabText.includes("9") && !flowTabText.includes("7 gated stages"),
    `Features tab label/count mismatch: ${flowTabText}`);
  const pmTiles = await page.locator("#main .pm-stat .n").allInnerTexts();
  expect(pmTiles.join(",") === "3,3,2,1", `PM Features tiles ${pmTiles} != 3,3,2,1`);
  const pmSecs = await page.locator("#main .pm-h2 h2").allInnerTexts();
  expect(pmSecs.join(",") === "Waiting on you,Failed,Moving,Released", `PM Features sections: ${pmSecs}`);
  await shot(page, "pm-features-tab.png");

  // 3. Project page: proto + build + released (kyc-lock), and no "1 min" / fake "shipped in" on missing stage times
  await page.goto(`${base.origin}/${base.search}#/acme/projects/cards/kyc-lock`);
  await page.waitForSelector('#drawer[open] .ff-box .ff-f[data-ff="f5"]');
  const kycText = await page.locator("#drawer .ff-box").innerText();
  expect(kycText.includes("Prototype") && kycText.includes("Running · prototyper"), "kyc-lock missing proto running");
  expect(kycText.includes("Running · builder"), "kyc-lock missing build running");
  expect(kycText.includes("Released"), "kyc-lock missing released feature");
  const f7PrTime = await page.locator('#drawer .ff-f[data-ff="f7"] .ff-st').nth(5).locator(".ff-se").innerText();
  expect(f7PrTime.trim() === "", `f7 PR cell without recorded time should be empty, got: ${f7PrTime}`);
  const f7RelTime = await page.locator('#drawer .ff-f[data-ff="f7"] .ff-st').nth(6).locator(".ff-se").innerText();
  expect(!f7RelTime.includes("shipped in") && f7RelTime.includes("you answered after"),
    `f7 Release cell without took.released unexpected: ${f7RelTime}`);
  expect(!kycText.includes("1 min"), `kyc-lock showed unexpected 1 min: ${kycText}`);
  await shot(page, "project-proto-build-released.png");

  // 4. Project page: Validate gate (disputes) + Validate then Undo + delayed POST commit + 409 version + Send back
  await page.goto(`${base.origin}/${base.search}#/acme/projects/cards/disputes`);
  await page.waitForSelector('#drawer[open] .ff-f[data-ff="f1"] .ff-gate');
  await shot(page, "project-validate-gate.png");

  let protoPosts = 0;
  page.on("request", r => { if (r.url().includes("/api/protos") && r.method() === "POST") protoPosts++; });

  await page.locator('#drawer [data-ff-act="validate"][data-id="f1"]').click();
  await page.locator("#drawer .ff-toast [data-ff-undo]").waitFor();
  expect(await page.locator('#drawer .ff-f[data-ff="f1"] .ff-gate').count() === 0, "Validate did not optimistically close gate");
  expect(protoPosts === 0, "Validate sent POST before Undo window closed");
  expect(readJson("protos.json")[0].versions[0].status === "waiting", "protos.json mutated before Undo window closed");

  await page.locator("#drawer .ff-toast [data-ff-undo]").click();
  await page.locator('#drawer .ff-f[data-ff="f1"] .ff-gate').waitFor();
  expect(protoPosts === 0, "Undo triggered a POST to /api/protos");
  expect(readJson("protos.json")[0].versions[0].status === "waiting", "Undo mutated protos.json");

  // Now Validate f1 for real and wait for the 6s Undo window to commit
  await page.locator('#drawer [data-ff-act="validate"][data-id="f1"]').click();
  await page.waitForResponse(r => r.url().includes("/api/protos") && r.request().method() === "POST" && r.status() === 200, { timeout: 10000 });
  expect(readJson("protos.json")[0].versions[0].status === "validated", "protos.json not updated to validated after toast closed");

  // 4b. 409 carrying version on ffDecideProto applies that version's status instead of rolling back to waiting
  expectHttpError = true;
  await page.route(/\/api\/protos/, r => r.fulfill({
    status: 409,
    contentType: "application/json",
    body: JSON.stringify({
      error: "v1 is already validated",
      version: { v: 1, status: "validated", date: new Date().toISOString() },
    }),
  }));
  await page.locator('#drawer [data-ff-act="validate"][data-id="f9"]').click();
  await page.waitForResponse(r => r.url().includes("/api/protos") && r.request().method() === "POST" && r.status() === 409, { timeout: 10000 });
  await page.waitForTimeout(100);
  expectHttpError = false;
  expect(await page.locator('#drawer .ff-f[data-ff="f9"] .ff-gate').count() === 0, "409 with validated version rolled back to waiting gate");
  await page.unroute(/\/api\/protos/);

  // 4c. Reload disputes (server still has f9 waiting) and Send back f9 with a note -> proto sent-back after undo window
  await page.reload();
  await page.waitForSelector('#drawer[open] .ff-f[data-ff="f9"] .ff-gate');
  await page.locator('#drawer [data-ff-act="sbtoggle"][data-id="f9"]').first().click();
  await page.locator('#drawer [data-ff-note][data-id="f9"]').fill("Make columns draggable");
  await page.locator('#drawer [data-ff-act="sendback"][data-id="f9"]').click();
  await page.locator("#drawer .ff-toast [data-ff-undo]").waitFor();
  await page.waitForResponse(r => r.url().includes("/api/protos") && r.request().method() === "POST" && r.status() === 200, { timeout: 10000 });
  const protosAfterSb = readJson("protos.json");
  const p9 = protosAfterSb.find(p => p.id === "acme-f9-bulk-audit-export");
  expect(p9.versions[0].status === "sent-back" && p9.versions[0].sent_back_reason === "Make columns draggable",
    `Send back did not persist on protos.json: ${JSON.stringify(p9.versions[0])}`);

  // 5. Project page: Merge gate + Not now + Failed build + Failed release (healthy)
  await page.goto(`${base.origin}/${base.search}#/acme/projects/cards/healthy`);
  await page.waitForSelector('#drawer[open] .ff-f[data-ff="f3"] .ff-gate');
  await page.waitForSelector('#drawer[open] .ff-f[data-ff="f4"] .ff-bad');
  expect((await page.locator('#drawer .ff-f[data-ff="f4"] .ff-bad').innerText()).includes("checks the agent again"), "Retry after errors should say it re-checks the agent, not quote agent time");
  await page.waitForSelector('#drawer[open] .ff-f[data-ff="f8"] .ff-bad');
  await shot(page, "project-merge-and-failed.png");

  // 5a. f3 PR stage (done with no recorded took.pr) has no "1 min"
  const f3PrTime = await page.locator('#drawer .ff-f[data-ff="f3"] .ff-st').nth(5).locator(".ff-se").innerText();
  expect(f3PrTime.trim() === "", `f3 PR cell without recorded time should be empty, got: ${f3PrTime}`);

  // 5b. f8 failed release shows Failed + Retry, not Running, and skips merge override in ffState
  const f8Text = await page.locator('#drawer .ff-f[data-ff="f8"]').innerText();
  expect(f8Text.includes("Failed at Release") && f8Text.includes("Release failed.") && !f8Text.includes("Running · release manager"),
    `f8 failed release card mismatch: ${f8Text}`);
  expect(await page.locator('#drawer .ff-f[data-ff="f8"] .ff-gate').count() === 0, "Failed release f8 showed merge gate");
  expect(await page.locator('#drawer [data-ff-act="retry"][data-id="f8"]').count() === 1, "Failed release f8 missing Retry button");
  const failOverrideSkipped = await page.evaluate(() => {
    const raw = ffRawList().find(x => x.id === "f8");
    answers.__test_fail_ask = { choice: "merge", note: "", at: new Date().toISOString() };
    const st = ffState({ ...raw, ask_id: "__test_fail_ask" });
    delete answers.__test_fail_ask;
    return st.cur === "fail" && !st.merged;
  });
  expect(failOverrideSkipped, "ffState overrode cur=fail when merge was answered");

  // 5c. Merge button disabled with title "No open merge ask" when ask_id is missing
  const noAskAttrs = await page.evaluate(() => {
    const raw = ffRawList().find(x => x.id === "f3");
    const saved = raw.ask_id;
    raw.ask_id = null;
    render();
    const btn = document.querySelector('#drawer [data-ff-act="merge"][data-id="f3"]');
    const res = btn ? { disabled: btn.disabled, title: btn.getAttribute("data-tip") } : null;
    raw.ask_id = saved;
    render();
    return res;
  });
  expect(noAskAttrs && noAskAttrs.disabled && noAskAttrs.title === "No open merge ask",
    `Merge button without ask_id unexpected: ${JSON.stringify(noAskAttrs)}`);

  // 5d. Not now keeps gate open, Merge enabled, and shows "Not now: it shows again tomorrow."
  let ansPosts = 0;
  page.on("request", r => { if (r.url().includes("/api/answers") && r.method() === "POST") ansPosts++; });

  await page.locator('#drawer [data-ff-act="notnow"][data-id="f3"]').click();
  await page.locator("#drawer .ff-toast [data-ff-undo]").waitFor();
  expect(await page.locator('#drawer .ff-f[data-ff="f3"] .ff-gate').count() === 1, "Not now closed the gate");
  expect(!(await page.locator('#drawer [data-ff-act="merge"][data-id="f3"]').isDisabled()), "Merge button disabled after Not now");
  expect(await page.locator('#drawer [data-ff-act="notnow"][data-id="f3"]').isDisabled(), "Not now button stayed enabled after Not now");
  expect((await page.locator('#drawer .ff-f[data-ff="f3"] .ff-gate').innerText()).includes("Not now: it shows again tomorrow."),
    "Not now tomorrow note missing");
  await page.waitForResponse(r => r.url().includes("/api/answers") && r.request().method() === "POST" && r.status() === 200, { timeout: 10000 });
  expect(Object.values(await getAnswers(page)).some(a => a.choice === "notnow"), "notnow answer not saved");
  expect(await page.locator('#drawer .ff-f[data-ff="f3"] .ff-gate').count() === 1, "Gate disappeared after Not now POST");
  expect(!(await page.locator('#drawer [data-ff-act="merge"][data-id="f3"]').isDisabled()), "Merge button disabled after Not now POST");

  // 5e. Merge then Undo + commit on that same open ask
  const ansBeforeMerge = ansPosts;
  await page.locator('#drawer [data-ff-act="merge"][data-id="f3"]').click();
  await page.locator("#drawer .ff-toast [data-ff-undo]").waitFor();
  expect(await page.locator('#drawer .ff-f[data-ff="f3"] .ff-gate').count() === 0, "Merge did not optimistically close gate");
  expect(ansPosts === ansBeforeMerge, "Merge sent POST before Undo window closed");

  await page.locator("#drawer .ff-toast [data-ff-undo]").click();
  await page.locator('#drawer .ff-f[data-ff="f3"] .ff-gate').waitFor();
  expect(ansPosts === ansBeforeMerge, "Undo triggered a POST to /api/answers");
  expect(Object.values(await getAnswers(page)).some(a => a.choice === "notnow"), "Undo altered server answer");

  await page.locator('#drawer [data-ff-act="merge"][data-id="f3"]').click();
  await page.waitForResponse(r => r.url().includes("/api/answers") && r.request().method() === "POST" && r.status() === 200, { timeout: 10000 });
  const savedAns = await getAnswers(page);
  expect(Object.values(savedAns).some(a => a.choice === "merge"), `merge answer not saved: ${JSON.stringify(savedAns)}`);

  // 5f. Retry busy (409) -> error toast and card intact, then real Retry on f4
  expectHttpError = true;
  await page.route(/\/api\/features/, r => r.fulfill({
    status: 409,
    contentType: "application/json",
    body: JSON.stringify({ error: "the feature is being advanced right now; try again in a minute" }),
  }));
  const busyResp = page.waitForResponse(r => r.url().includes("/api/features") && r.request().method() === "POST" && r.status() === 409);
  let busyPosts = 0;
  const countBusy = r => { if (r.url().includes("/api/features") && r.method() === "POST") busyPosts++; };
  page.on("request", countBusy);
  // Chrome can log the failed load after the response resolves, so wait for the line itself
  const busyLogged = page.waitForEvent("console", m => m.text().includes("409"));
  await page.locator('#drawer [data-ff-act="retry"][data-id="f4"]').click();
  await busyResp;
  await busyLogged;
  expectHttpError = false;
  const errToastText = await page.locator("#drawer .ff-toast.toast-err").innerText();
  expect(errToastText.includes("being advanced right now"), `Busy retry error toast missing: ${errToastText}`);
  expect(await page.locator('#drawer .ff-f[data-ff="f4"] .ff-bad').count() === 1, "Busy retry removed failed banner");
  expect(!(await page.locator('#drawer [data-ff-act="retry"][data-id="f4"]').isDisabled()), "Busy retry left Retry button disabled");
  expect(busyPosts === 1, `Busy retry sent ${busyPosts} POSTs`);
  page.off("request", countBusy);
  await page.unroute(/\/api\/features/);

  const retryResp = page.waitForResponse(r => r.url().includes("/api/features") && r.request().method() === "POST");
  await page.locator('#drawer [data-ff-act="retry"][data-id="f4"]').click();
  expect((await retryResp).status() === 200, "Retry POST failed");
  await page.locator('#drawer .ff-f[data-ff="f4"] .ff-bad').waitFor({ state: "detached" });
  expect(readJson("features/f4.json").cur === "run", "Retry did not set features/f4.json cur=run");

  // 6. New feature (empty state + form)
  await page.goto(`${base.origin}/${base.search}#/acme/projects/cards/empty-proj`);
  await page.waitForSelector('#drawer[open] .ff-empty');
  // a new project with no plan yet: shown, with Assign and + New feature
  expect((await page.locator("#drawer").innerText()).includes("no plan yet"), "No-plan text missing on a project with no phases");
  await shot(page, "project-no-plan.png");
  const drawerText = await page.locator("#drawer").innerText();
  expect(!drawerText.includes("no forecast"), "No-plan drawer still says no forecast");
  expect(!/NaN%|:NaN|="NaN/.test(await page.evaluate(() => document.body.innerHTML.replace(/<script[\s\S]*?<\/script>/g, ""))), "NaN in the page with a no-plan project");
  await page.goto(`${base.origin}/${base.search}#/acme/projects/sprint`);
  await page.waitForTimeout(400);
  expect((await page.locator("body").innerText()).includes("Empty project for new feature"), "No-plan project missing from the Sprint board");
  await page.goto(`${base.origin}/${base.search}#/acme/projects/cards/empty-proj`);
  await page.waitForSelector('#drawer[open] .ff-empty');
  expect((await page.locator("#drawer .ff-empty").innerText()).includes("No features in this project yet"), "Empty state text missing");
  await page.locator('#drawer .ff-empty [data-ff-new="empty-proj"]').click();
  await page.waitForSelector("#qaDlg[open] #qaText");
  await page.locator("#qaText").fill("ab");
  await page.locator("#qaDlg [data-qa-go]").click();
  await page.locator("#qaDlg > .ff-err:not([hidden])").waitFor();
  await page.locator("#qaText").fill("Export team activity log");
  // the questions have their own test: here the reply is fixed
  await page.route(/\/api\/questions/, r => r.fulfill({ status: 200, json: { found: [], questions: [
    { q: "Which log?", why: "It sets the screen.", options: ["The audit log", "The login log"], need: true },
    { q: "Which file type?", why: "It sets the button.", options: ["CSV", "PDF"], need: false }] } }));
  await page.locator("#qaDlg [data-qa-go]").click();
  await page.locator("#qaDlg [data-q-opt]").first().click();
  await page.locator("#qaDlg [data-q-auto]").click();
  const createResp = page.waitForResponse(r => r.url().includes("/api/features") && r.request().method() === "POST");
  await page.locator("#qaDlg [data-qa-go]").click();
  const cRes = await createResp;
  expect(cRes.status() === 200, `Create feature POST returned ${cRes.status()}`);
  await page.waitForSelector('#drawer .ff-f[data-ff="f10"]');
  const f10 = readJson("features/f10.json");
  expect(f10.repo === "acme/app" && f10.project === "empty-proj" && f10.at === 1 && f10.cur === "run" && f10.answers[0].a === "The audit log" && f10.answers[1].a === null,
    `Created f10 unexpected: ${JSON.stringify(f10)}`);

  // 7. 390 px mobile viewport with no horizontal scroll
  const phone = await open({ width: 390, height: 844 });
  for (const [name, url, sel] of [
    ["mobile-390-home.png", homeUrl, ".ff-sum"],
    ["mobile-390-project.png", `${base.origin}/${base.search}#/acme/projects/cards/kyc-lock`, "#drawer[open] .ff-track"],
    ["mobile-390-pm-feat.png", pmFeatUrl, "#main .ff-track"],
    ["mobile-390-pm-today.png", pmTodayUrl, ".pm-h2"],
  ]) {
    await phone.goto(url);
    await phone.waitForSelector(sel);
    await phone.waitForTimeout(200);
    const overflow = await phone.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow <= 0, `horizontal scroll at 390 px on ${name}: ${overflow}px`);
    if (name !== "mobile-390-pm-today.png") await shot(phone, name);
  }
  await phone.close();
  await page.close();
} finally {
  await browser.close();
  cleanup();
}

console.log(`features browser test: ${checks - problems.length}/${checks} checks passed`);
console.log("SCREENSHOTS:");
for (const s of shots) console.log(s);
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log("features browser test: no problems");
