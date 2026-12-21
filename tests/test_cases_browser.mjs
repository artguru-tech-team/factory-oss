// Playwright check for Acceptance Cases in the Prototype drawer, Flow drawer, and Feature gate (1280 and 390 px).
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_cases_browser.mjs   (SHOTS=/tmp saves /tmp/df8-ui-*.png)

import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const pwPath = process.env.PLAYWRIGHT;
if (!pwPath) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(pwPath);

const proc = spawn("python3", [path.join(__dirname, "setup_cases_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => {
    buf += c;
    const i = buf.indexOf("\n");
    if (i !== -1) resolve(JSON.parse(buf.slice(0, i)));
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
}).catch(e => { console.error(e); cleanup(); process.exit(1); });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name}${extra ? ": " + extra : ""}`); else console.log(`  ok  ${name}`); };

async function checkNoScrollAndTargets(page, dw, label) {
  const pageOver = await page.evaluate(() => document.scrollingElement.scrollWidth > document.scrollingElement.clientWidth + 1);
  check(`no page horizontal scroll (${label})`, !pageOver);
  const dwOver = await dw.locator(".dw-body").evaluate(el => el.scrollWidth > el.clientWidth + 1);
  check(`no drawer horizontal scroll (${label})`, !dwOver);
  const smallTargets = await dw.locator("#protoCasesBox button, #protoCasesBox label.ac-chk, #protoActions button").evaluateAll(els =>
    els.filter(el => el.offsetParent !== null).map(el => {
      const r = el.getBoundingClientRect();
      return { text: el.innerText.trim() || el.getAttribute("aria-label") || el.tagName, h: Math.round(r.height) };
    }).filter(x => x.h < 24)
  );
  check(`all targets >= 24px high (${label})`, smallTargets.length === 0, JSON.stringify(smallTargets));
  const hasEmDash = await dw.locator("#protoDwSlide").innerText().then(t => t.includes("\u2014"));
  check(`no em dash in UI (${label})`, !hasEmDash);
}

const shotDir = process.env.SHOTS || "";
async function shot(page, name) {
  if (!shotDir) return;
  const box = page.locator("#protoCasesBox");
  if (await box.count()) await box.first().scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(shotDir, `df8-ui-${name}.png`) });
}

try {
  // ---- Desktop (1280x900) ----
  console.log("[desktop] 1280x900");
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const errors = [];
  page.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("Failed to load resource")) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));

  const dw = page.locator("#protoDrawer");
  const openProto = async id => {
    await page.locator(`[data-popen="${id}"] .nm`).first().click();
    await dw.waitFor({ state: "visible" });
    await dw.locator("#protoCasesBox").waitFor();
  };
  const closeProto = async () => {
    await page.click("#protoDwClose");
    await page.waitForFunction(() => !document.querySelector("#protoDrawer").open);
  };

  // 1. Flow & Feature gate must open prototype drawer instead of sending refused POST api/protos
  await page.goto(`${info.url}#/all/projects/flow`, { waitUntil: "networkidle" });
  await page.locator(`tr[data-flow-id="rel"]`).waitFor();
  const refusedPosts = [];
  await page.route(/\/api\/protos(\?|$)/, async route => {
    if (route.request().method() === "POST") refusedPosts.push(route.request().postDataJSON());
    await route.continue();
  });
  await page.click(`tr[data-flow-id="rel"] .flow-id`);
  await page.locator("#flowDrawer [data-flow-act]").waitFor();
  await page.click("#flowDrawer [data-flow-act]");
  await dw.waitFor({ state: "visible" });
  check("flow.js Validate with cases opens prototype drawer without POST", refusedPosts.length === 0 && await dw.locator("#protoCasesBox").isVisible());
  await closeProto();

  // Feature gate caller (ffDecideProto)
  await page.goto(`${info.url}#/all/projects/cards/p1`, { waitUntil: "networkidle" });
  await page.locator(`[data-ff-act="validate"][data-id="f1"]`).waitFor();
  await page.click(`[data-ff-act="validate"][data-id="f1"]`);
  await dw.waitFor({ state: "visible" });
  check("ffDecideProto with cases opens prototype drawer without POST", refusedPosts.length === 0 && await dw.locator("#protoCasesBox").isVisible());
  await closeProto();
  await page.unroute(/\/api\/protos(\?|$)/);

  // 2. Prototypes page: waiting version edit, validation error, re-render preservation, delete, add, warning, validate payload
  await page.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  await openProto(info.protos.wait);
  await checkNoScrollAndTargets(page, dw, "desktop-waiting");
  await shot(page, "1280-waiting");

  // Inline Edit + validation error with role="alert"
  await dw.locator("[data-pc-edit]").first().click();
  await dw.locator("#protoCaseEditIn").fill("Invalid text missing keywords");
  await dw.locator("[data-pc-save-edit]").click();
  const editErr = dw.locator("#protoCaseEditErr[role='alert']");
  check("invalid case shows role=alert error under field", await editErr.isVisible() && (await editErr.innerText()).includes("Given"));

  // Re-render during open editor keeps typed text, open editor, and focus
  await dw.locator("#protoCaseEditIn").fill("Given edited live, when poll runs, then text survives.");
  await dw.locator("#protoCaseEditIn").focus();
  await page.evaluate(() => render());
  const survivedVal = await dw.locator("#protoCaseEditIn").inputValue();
  const focusedId = await page.evaluate(() => document.activeElement?.id || "");
  check("re-render keeps open editor, typed text, and focus", survivedVal === "Given edited live, when poll runs, then text survives." && focusedId === "protoCaseEditIn", `${survivedVal} / ${focusedId}`);
  await shot(page, "1280-editing");

  // Save valid edit & check focus moves back to Edit button
  await dw.locator("[data-pc-save-edit]").click();
  check("valid edit updates row", (await dw.locator(".ac-row").first().innerText()).includes("Given edited live, when poll runs, then text survives."));
  check("focus returns to Edit button after save", await page.evaluate(() => Boolean(document.activeElement?.dataset?.pcEdit)));

  // Delete one case -> count drops to 4 -> shows < 5 warning and does not block Validate
  const secondDel = dw.locator("[data-pc-del]").nth(1);
  await secondDel.click();
  check("delete removes row (4 left)", await dw.locator(".ac-row").count() === 4);
  check("focus stays inside case list after delete", await page.evaluate(() => Boolean(document.activeElement?.dataset?.pcEdit)));
  check("< 5 cases shows warning and does not block", (await dw.locator("#protoCasesBox").innerText()).includes("Target is 5 to 10 cases") && !(await dw.locator("[data-pvalidate]").isDisabled()));

  // Toggle manual checkbox
  await dw.locator("[data-pc-manual]").first().click();
  check("manual checkbox toggles manual badge", (await dw.locator(".ac-row").first().innerText()).includes("Manual check"));

  // Add case with invalid then valid text
  await dw.locator("[data-pc-open-add]").click();
  await dw.locator("#protoCaseAddIn").fill("No keywords here");
  await dw.locator("[data-pc-save-add]").click();
  check("add invalid shows role=alert error", await dw.locator("#protoCaseAddErr[role='alert']").isVisible());
  await dw.locator("#protoCaseAddIn").fill("Given owner adds a case, when validated, then id is null.");
  await dw.locator("[data-pc-save-add]").click();
  check("add appends row (5 total)", await dw.locator(".ac-row").count() === 5);
  check("focus moves to + Add case after add", await page.evaluate(() => document.activeElement?.hasAttribute("data-pc-open-add")));

  // Validate with an open editor keeps the typed text and sends nothing
  await dw.locator("[data-pc-edit]").first().click();
  await dw.locator("#protoCaseEditIn").fill("Given typed text, when Validate is clicked, then it stays.");
  await dw.locator("[data-pvalidate]").click();
  check("Validate with an open editor asks to save it first", (await dw.locator("#protoCaseEditErr").innerText()).includes("Save or cancel") && (await dw.locator("#protoCaseEditIn").inputValue()).startsWith("Given typed text"));
  await dw.locator("[data-pc-cancel-edit]").click();

  // Intercept Validate POST payload to assert exact structure (existing ids + id:null for new)
  let validatePayload = null;
  await page.route(/\/api\/protos(\?|$)/, async route => {
    if (route.request().method() === "POST") {
      validatePayload = route.request().postDataJSON();
    }
    await route.continue();
  });
  await dw.locator("[data-pvalidate]").click();
  await dw.locator("#protoCasesBox .ac-badge:has-text('No test yet')").first().waitFor();
  await page.unroute(/\/api\/protos(\?|$)/);
  check("validate payload sends cases with existing ids and null for new", Boolean(
    validatePayload &&
    validatePayload.action === "validate" &&
    Array.isArray(validatePayload.cases) &&
    validatePayload.cases.length === 5 &&
    validatePayload.cases[0].id === "c1" &&
    validatePayload.cases[0].manual === true &&
    validatePayload.cases[4].id === null &&
    validatePayload.cases[4].text === "Given owner adds a case, when validated, then id is null."
  ), JSON.stringify(validatePayload));
  check("approved view becomes read-only", await dw.locator("[data-pc-edit]").count() === 0 && await dw.locator("[data-pvalidate]").count() === 0);
  await closeProto();

  // 3. Version change (approved copy vs unapproved copy)
  await openProto(info.protos.vchg);
  const vchgText = await dw.locator(".dw-slide").innerText();
  check("approved copy shows Approved on v1, confirm for v2 and one warning banner",
    vchgText.includes("Approved on v1, confirm for v2") &&
    await dw.locator(".ac-banner.warn").count() === 1);
  await shot(page, "1280-version-change");
  await closeProto();

  await openProto(info.protos.uncopy);
  const uncopyText = await dw.locator(".dw-slide").innerText();
  check("unapproved copy shows Proposed on v1 and NO copied warning banner",
    uncopyText.includes("Proposed on v1") && !uncopyText.includes("Approved on v1, confirm for v2") &&
    await dw.locator(".ac-banner.warn:has-text('Copied from')").count() === 0);
  // Delete the only case on uncopy -> asks confirmation -> sends cases: [], no_cases: true
  await dw.locator("[data-pc-del]").first().click();
  check("deleting every case shows empty state", await dw.locator("[data-pc-open-add]").innerText() === "Add first case");
  let delAllPayload = null;
  await page.route(/\/api\/protos(\?|$)/, async route => {
    if (route.request().method() === "POST") delAllPayload = route.request().postDataJSON();
    await route.continue();
  });
  await dw.locator("[data-pvalidate]").click();
  await dw.locator("[data-pvalidate-zero]").waitFor();
  await dw.locator("[data-pvalidate-zero]").click();
  await page.waitForFunction(() => !document.querySelector("[data-pvalidate]"));
  await page.unroute(/\/api\/protos(\?|$)/);
  check("deleting every case asks confirmation then sends cases:[] and no_cases:true",
    Boolean(delAllPayload && Array.isArray(delAllPayload.cases) && delAllPayload.cases.length === 0 && delAllPayload.no_cases === true),
    JSON.stringify(delAllPayload));
  await closeProto();

  // 4. Reviewed read-only view + open wrong -> Accept new wording
  await openProto(info.protos.reviewed);
  const revText = await dw.locator("#protoCasesBox").innerText();
  check("reviewed shows test refs, No test yet, Manual check, sha, passed/failed/not-tested, Blocks the review, Goes to the release checklist",
    revText.includes("tests/test_pay.py:18") &&
    revText.includes("No test yet") &&
    revText.includes("Manual check") &&
    revText.includes("b7c9d1e") &&
    revText.includes("Blocks the review") &&
    revText.includes("Goes to the release checklist") &&
    revText.includes("expired token returned 200")
  );
  check("open wrong shows current, proposed, reason, Accept new wording, Keep the case",
    revText.includes("Current wording") &&
    revText.includes("Proposed wording") &&
    revText.includes("Button disables immediately on first tap") &&
    await dw.locator("[data-pc-wrong-ans='a']").innerText() === "Accept new wording" &&
    await dw.locator("[data-pc-wrong-ans='b']").innerText() === "Keep the case"
  );
  await shot(page, "1280-reviewed-wrong");

  await dw.locator("[data-pc-wrong-ans='a']").click();
  await page.waitForFunction(() => !document.querySelector("[data-pc-wrong-ans]"));
  const afterAccept = await dw.locator("#protoCasesBox").innerText();
  check("Accept new wording updates case text and clears wrong card",
    afterAccept.includes("the button locks on first tap and one order saves") &&
    !afterAccept.includes("Question from builder")
  );
  // Verify inbox item stayed open AND `factory proto cases settle` closes it and succeeds
  const inboxBefore = JSON.parse(fs.readFileSync(path.join(info.factoryHome, "inbox.json"), "utf8"));
  check("the old review result leaves the reworded case", (await dw.locator('[data-pc-row="c4"]').innerText()).includes("Not in latest review"));
  check("inbox item stays open after Accept new wording", inboxBefore.items.some(it => it.id === info.wrongAsk));
  const settleOut = execFileSync(path.join(repoRoot, "bin", "factory"), ["--json", "proto", "cases", "settle", info.protos.reviewed, "c4"], {
    env: { ...process.env, FACTORY_HOME: info.factoryHome }, encoding: "utf8",
  });
  check("factory proto cases settle succeeds afterwards", JSON.parse(settleOut).choice === "a", settleOut);
  await closeProto();

  // 5. Unreviewed approved prototype: never invents a review state
  await openProto(info.protos.unreviewed);
  check("no review yet shows Not reviewed yet", (await dw.locator("#protoCasesBox").innerText()).includes("Not reviewed yet"));
  await closeProto();

  // 6. Empty cases: empty state + Add first case + zero confirmation -> sends cases: [], no_cases: true
  await openProto(info.protos.empty);
  check("empty state shows Add first case", await dw.locator("[data-pc-open-add]").innerText() === "Add first case");
  await shot(page, "1280-empty");
  let zeroPayload = null;
  await page.route(/\/api\/protos(\?|$)/, async route => {
    if (route.request().method() === "POST") zeroPayload = route.request().postDataJSON();
    await route.continue();
  });
  await dw.locator("[data-pvalidate]").click();
  await dw.locator("[data-pvalidate-zero]").waitFor();
  await dw.locator("[data-pvalidate-zero]").click();
  await page.waitForFunction(() => !document.querySelector("[data-pvalidate]"));
  await page.unroute(/\/api\/protos(\?|$)/);
  check("empty cases confirmation sends cases:[] and no_cases:true",
    Boolean(zeroPayload && Array.isArray(zeroPayload.cases) && zeroPayload.cases.length === 0 && zeroPayload.no_cases === true),
    JSON.stringify(zeroPayload));
  await closeProto();

  // 7. Legacy prototype without cases key -> validates directly without cases or confirmation
  await openProto(info.protos.legacy);
  let legacyPayload = null;
  await page.route(/\/api\/protos(\?|$)/, async route => {
    if (route.request().method() === "POST") legacyPayload = route.request().postDataJSON();
    await route.continue();
  });
  await dw.locator("[data-pvalidate]").click();
  await page.waitForFunction(() => !document.querySelector("[data-pvalidate]"));
  await page.unroute(/\/api\/protos(\?|$)/);
  check("legacy version without cases key validates without cases key",
    Boolean(legacyPayload && legacyPayload.action === "validate" && !("cases" in legacyPayload)),
    JSON.stringify(legacyPayload));
  await closeProto();

  check("no console errors (desktop)", errors.length === 0, errors.join(" | "));
  await page.close();

  // ---- Mobile (390x844) ----
  console.log("[mobile] 390x844");
  const mpage = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const mErrors = [];
  mpage.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("Failed to load resource")) mErrors.push(m.text()); });
  mpage.on("pageerror", e => mErrors.push(e.message));
  const mdw = mpage.locator("#protoDrawer");

  await mpage.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  await mpage.locator(`[data-popen="${info.protos.vchg}"] .nm`).first().click();
  await mdw.waitFor({ state: "visible" });
  await mdw.locator("#protoCasesBox").waitFor();
  await checkNoScrollAndTargets(mpage, mdw, "mobile-version-change");
  await shot(mpage, "390-version-change");
  await mdw.locator("[data-pc-edit]").first().click();
  await checkNoScrollAndTargets(mpage, mdw, "mobile-editing");
  await shot(mpage, "390-editing");
  await mpage.click("#protoDwClose");
  await mpage.waitForFunction(() => !document.querySelector("#protoDrawer").open);

  await mpage.locator(`[data-popen="${info.protos.reviewed}"] .nm`).first().click();
  await mdw.waitFor({ state: "visible" });
  await mdw.locator("#protoCasesBox").waitFor();
  await checkNoScrollAndTargets(mpage, mdw, "mobile-reviewed");
  await shot(mpage, "390-reviewed");

  check("no console errors (mobile)", mErrors.length === 0, mErrors.join(" | "));
  await mpage.close();
} catch (e) {
  problems.push(e.stack || String(e));
}

await browser.close();
cleanup();
if (problems.length) { console.error("\nFAIL\n" + problems.join("\n")); process.exit(1); }
console.log("\nAll acceptance-cases browser checks passed");
