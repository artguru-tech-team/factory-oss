// Playwright browser test for the Product manager view.
// Covers: Today (tiles, morning memo with a failing launch first), Lifecycle (stage dots, stuck rows first, Unstick then
// Undo; a failed merged-not-in-prod read shows its banner), Roadmap priority (Approve then Undo), Signals (an
// ignored signal is gone after a reload), After launch (chips, a recorded day-1 check, a verdict then Undo, the launch kit line, Draft the missing then Undo, the asked line, its reply panel, Mark as told then Undo), the support-error banner, the quiet day, and on Projects: sidebar badge, tiles, filter by a tile, Close then
// Undo (server and lists follow), Roadmaps (a proposed draft and an empty product, Approve one row, Drop then Undo another), Open prototype, Merged not in prod, the closed toggle on the Projects list, empty and
// error states, phase 6b (Today's sections in v7's order, Undo, the rule switches, the talk box to the PM agent: a chip posts, offline shows Restart), Send agent (button per tab, preview, Cancel, Send, an error in the panel, dispatcher offline, 390 px), no horizontal scroll at 390 px, no console errors.
// Screenshots go to SHOTS_DIR (default: a new temp dir).
//   PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/pm-sweep-shots node tests/test_pm_browser.mjs

import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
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

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "pm-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const serverProc = spawn("python3", [path.join(__dirname, "setup_pm_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const info = await new Promise((resolve, reject) => {
  let buf = "";
  serverProc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const i = buf.indexOf("\n");
    if (i !== -1) { try { resolve(JSON.parse(buf.slice(0, i))); } catch (e) { reject(e); } }
  });
  serverProc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});
const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });

const base = new URL(info.url);
const pmUrl = `${base.origin}/${base.search}#/acme/agents/pm/run`;
const homeUrl = `${base.origin}/${base.search}#/acme/projects/cards`;
const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const expect = (ok, msg) => { if (!ok) problems.push(msg); };

async function open(viewport) {
  const page = await browser.newPage({ viewport });
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]).catch(() => {});
  page.on("console", m => {
    if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("status of 500") && !m.text().includes("status of 400") && !m.text().includes("status of 409")) {  // a faked 400 shows in the agent panel
      problems.push(`console error: ${m.text()}`);
    }
  });
  page.on("pageerror", e => problems.push(`page error: ${e.message}`));
  return page;
}
const tile = (page, g) => page.locator(`[data-pm-filter="${g}"] .n`).innerText();
const shot = (page, name) => page.screenshot({ path: path.join(outDir, name), fullPage: true });
const apiPm = page => page.evaluate(async url => (await fetch(url)).json(), `${base.origin}/api/pm${base.search}`);
const FROW = ".pm-row:has(.pm-acts)";  // a sweep finding (Merged, not in prod rows carry no buttons)
const PM_NAV = {
  brief: { hash: "#/acme/agents/pm/run", wait: '[data-gsub="run"][aria-current="true"]' },
  rules: { hash: "#/acme/agents/pm/rules", wait: '[data-gsub="rules"][aria-current="true"]' },
  life: { hash: "#/acme/projects/lifecycle/stages", wait: '[data-gsub="stages"][aria-current="true"]' },
  sweep: { hash: "#/acme/projects/lifecycle/sweep", wait: '[data-gsub="sweep"][aria-current="true"]' },
  sig: { hash: "#/acme/projects/board/signals", wait: '[data-gsub="signals"][aria-current="true"]' },
  rm: { hash: "#/acme/projects/board/drafts", wait: '[data-gsub="drafts"][aria-current="true"]' },
  after: { hash: "#/acme/ship/day", wait: '[data-gtab="day"][aria-selected="true"]' },
};
const tab = async (page, k) => {
  if (k === "prio") {
    await page.evaluate(h => { if (location.hash !== h) location.hash = h; }, PM_NAV.brief.hash);
    await page.waitForFunction(([h, s]) => location.hash === h && Boolean(document.querySelector(s)), [PM_NAV.brief.hash, PM_NAV.brief.wait]);
    await page.waitForSelector('[data-pm-tab="prio"]');
    await page.click('[data-pm-tab="prio"]');
    await page.waitForSelector(".pm-prio");
    return;
  }
  const nav = PM_NAV[k];
  await page.evaluate(h => { if (location.hash !== h) location.hash = h; }, nav.hash);
  await page.waitForFunction(([h, s]) => location.hash === h && Boolean(document.querySelector(s)), [nav.hash, nav.wait]);
};
// fake one GET /api/pm answer from the real one
const patchPm = (page, change) => page.route("**/api/pm*", async r => {
  if (r.request().method() !== "GET") return r.continue();
  const res = await r.fetch();
  r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(change(await res.json())) });
});

try {
  const t0 = Date.now();
  const page = await open({ width: 1440, height: 900 });
  await page.goto(pmUrl);

  // Today is the default tab: tiles, then the morning memo's decisions in order
  await page.waitForSelector(".pm-memo");
  const openMs = Date.now() - t0;
  console.log(`PAGE_OPEN_MS: ${openMs}`);
  const stats = await page.locator(".pm-stat .n").allInnerTexts();
  expect(stats.join(",") === "7,4,2,4,1", `Today tiles ${stats} != 7,4,2,4,1 (followed, stuck, launched, signals, inbox)`);
  const decs = await page.locator(".pm-memo li .t").allInnerTexts();
  expect(decs.length === 7, `memo has ${decs.length} decisions, not 7`);
  expect(/^shop: errors up since the \d+ \w{3} release$/.test(decs[0]), `decision 1 (the failing launch): ${decs[0]}`);
  expect(decs[1] === "Reorder Now for Acme: move Bulk export for large... to #1", `decision 2: ${decs[1]}`);
  expect(decs[2] === "2 merged PRs are not in production", `decision 3: ${decs[2]}`);
  const launchDec = page.locator(".pm-memo li").first();
  expect((await launchDec.innerText()).includes("sentry: 41 > 11 (baseline 3)"), "launch decision does not name the failing check");
  expect((await launchDec.locator("button").allInnerTexts()).join(",") === "Keep,Iterate,Roll back,Not now,See launch", "launch decision buttons");
  expect(await launchDec.locator("button.primary").count() === 0, "no yellow Keep on a launch whose errors went up");
  await shot(page, "pm-today.png");
  await shot(page, "today-with-launch-decision.png");
  expect(((await page.locator(".pm-stat .n").nth(1).getAttribute("style")) || "").includes("var(--red)"), "stuck tile is not red");
  await shot(page, "today-stuck-tile.png");

  // Lifecycle: one row per feature, stuck rows first, a dot per stage; Unstick files one inbox item, Undo removes the note
  await tab(page, "life");
  const lrows = page.locator(".pm-life tr:has(td)");
  expect((await lrows.count()) === 12, `lifecycle rows ${await lrows.count()} != 12`);
  expect((await page.locator(".pm-err").innerText()).includes("unreleased shop: gh: HTTP 502"), "Lifecycle does not show the failed merged read");
  expect((await page.locator(".pm-life th").allInnerTexts()).slice(1, 12).join(",") === "Signal,Roadmap,Prototype,Validated,Build,Review,Develop,Prod,Announced,Day 7,Day 30",
    `stage columns ${await page.locator(".pm-life th").allInnerTexts()}`);
  const lfirst = await lrows.first().innerText();
  expect(lfirst.includes("ACME-1") && lfirst.includes("stuck 20d") && lfirst.includes("Roadmap for 20 days (limit 14)"), `first lifecycle row: ${lfirst}`);
  expect((await page.locator(".pm-life [data-pm-unstick]").count()) === 4, `Unstick buttons ${await page.locator(".pm-life [data-pm-unstick]").count()} != 4`);
  expect((await page.locator(".pm-life .pm-st.stuck").count()) === 4, "stuck dots != 4");
  const feeLife = page.locator(".pm-life tr", { hasText: "Usage-based billing engine" });
  expect((await feeLife.locator(".pm-st.ok").count()) === 3 && (await feeLife.locator(".pm-st").nth(8).getAttribute("class")).includes("now"), "fee engine is not at Announced (Build, Develop, Prod done)");
  expect((await page.locator(".pm-life tr", { hasText: "Audit log" }).locator(".pm-st").nth(5).getAttribute("class")).includes("now"), "disputes not at Review");
  await shot(page, "lifecycle.png");
  const kyc = page.locator(".pm-life tr", { hasText: "Lock SSO" });
  const inboxBefore = (await apiPm(page)).stats.inbox;
  await kyc.locator("button", { hasText: "Unstick" }).click();
  await kyc.locator("text=nudged").waitFor();
  expect(!(await kyc.locator("[data-pm-unstick]").count()), "a nudged row still shows Unstick");
  let lapi = await apiPm(page);
  expect(lapi.lifecycle.find(r => r.id === "kyc-lock").nudged, "nudge not stored on the server");
  expect(lapi.stats.inbox === inboxBefore + 1, `inbox items ${lapi.stats.inbox} != ${inboxBefore + 1} after Unstick`);
  await shot(page, "lifecycle-nudged.png");
  await kyc.locator("button", { hasText: "Undo" }).click();
  await kyc.locator("button", { hasText: "Unstick" }).waitFor();
  lapi = await apiPm(page);
  expect(!lapi.lifecycle.find(r => r.id === "kyc-lock").nudged, "Undo did not remove the nudge on the server");
  expect(lapi.stats.inbox === inboxBefore + 1, "Undo removed the inbox item (it stays)");
  await tab(page, "brief");

  // After launch: newest first, live chips, shop's recorded day-1 check, a verdict then Undo
  await launchDec.locator("button", { hasText: "See launch" }).click();
  await page.waitForSelector('[data-gtab="day"][aria-selected="true"]');
  await page.waitForSelector(".pm-launch");
  const cards = page.locator(".pm-launch");
  expect((await cards.count()) === 2, `launch cards ${await cards.count()} != 2`);
  const acmeCard = cards.nth(0), shopCard = cards.nth(1);
  const acmeText = await acmeCard.innerText();
  expect(acmeText.includes("#1490 Bulk export as CSV") && acmeText.includes("day 2") && /next: Day-7 check \d+ \w{3}/.test(acmeText), `acme card: ${acmeText}`);
  expect((await acmeCard.locator(".pm-chips:not(.pm-kit):not(.pm-asked) .pm-chk").allInnerTexts()).map(t => t[0]).join("") === "✓✓!", `acme chips ${await acmeCard.locator(".pm-chips:not(.pm-kit):not(.pm-asked) .pm-chk").allInnerTexts()}`);
  expect(acmeText.includes("9 tickets mention it"), "acme tickets chip does not count the mapped support tickets");
  await shot(page, "after-launch.png");
  const shopText = await shopCard.innerText();
  const failing = shopCard.locator(".pm-chips:not(.pm-kit):not(.pm-asked) .pm-chk", { has: page.locator(".pm-n") });
  expect((await failing.count()) === 1 && /Errors since launch\s*· sentry: 41 > 11 \(baseline 3\)/.test(await failing.innerText()), `shop errors chip: ${shopText}`);
  expect(shopText.includes("Day 1 check,") && shopText.includes("no comms configured"), `shop recorded check or comms chip: ${shopText}`);
  await shopCard.scrollIntoViewIfNeeded();
  await shot(page, "after-launch-failing.png");
  await acmeCard.locator("button", { hasText: "Roll back" }).click();
  await acmeCard.locator("text=✓ Roll back").waitFor();
  expect((await acmeCard.innerText()).includes("roll back with the release manager"), "roll back verdict shows no hint");
  let launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(launch.verdict && launch.verdict.by === "rollback", "verdict not stored on the server");
  await shot(page, "after-launch-verdict.png");
  await acmeCard.locator("button", { hasText: "Undo" }).click();
  await acmeCard.locator("button", { hasText: "Keep" }).waitFor();
  launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(!launch.verdict, "Undo did not remove the verdict on the server");

  // Launch kit: only the changelog can be missing; #1491 has no email yet, so email, video and caption show ! with why;
  // shop has no comms. Draft the missing then Undo.
  const acmeKit = acmeCard.locator(".pm-kit"), shopKit = shopCard.locator(".pm-kit");
  const kitText = (await acmeKit.innerText()).replace(/\s+/g, " ");
  // before the changelog: "waits for the changelog", or "shipped before comms started" early in the week (comms start on Monday)
  expect(/^Launch kit: ✕ ?Changelog ! ?Email · (waits for the changelog|shipped before comms started) ! ?Brag video · \1 ! ?Caption · \1 Draft the missing 1$/.test(kitText), `acme kit line: ${kitText}`);
  expect((await shopKit.innerText()).includes("no comms configured") && !(await shopKit.locator("button").count()), "shop kit: no comms, no button");
  await acmeCard.scrollIntoViewIfNeeded();
  await shot(page, "kit.png");
  await acmeKit.locator("button", { hasText: "Draft the missing 1" }).click();
  await acmeKit.locator("text=changelog stored").waitFor();
  launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(launch.kit.queued && launch.kit.queued.items.join(",") === "Changelog", `kit not queued on the server: ${JSON.stringify(launch.kit)}`);
  expect(launch.kit.items[0].state === "y", "Draft the missing did not store the changelog");
  expect(!(await acmeKit.locator("button", { hasText: "Draft the missing" }).count()), "Draft the missing still shown once queued");
  await shot(page, "kit-queued.png");
  await acmeKit.locator("button", { hasText: "Undo" }).click();
  await acmeKit.locator("text=Undo").waitFor({ state: "detached" });
  launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(!launch.kit.queued, "Undo did not remove the queued kit on the server");
  expect(!(await acmeKit.locator("button").count()), "a button once the changelog is stored (it stays after Undo)");

  // Tell them it is live (phase 4c): 3 distinct conversations over 2 runs (41 twice), the largest ask has 3: N = 3. shop has none.
  const asked = acmeCard.locator(".pm-chips:has([data-pm-ask])");
  expect(/^3 people asked for this in support\.\s*Tell them it is live$/.test((await asked.innerText()).replace(/\s+/g, " ")), `asked line: ${await asked.innerText()}`);
  expect(!(await shopCard.locator("[data-pm-ask]").count()), "shop has no asks but shows the line");
  await shot(page, "asked.png");
  await asked.locator("button").click();
  const panel = acmeCard.locator(".pm-ask");
  await panel.waitFor();
  const draft = await panel.locator("textarea").inputValue();
  expect(/^Hi, you asked us about "Bulk export for large workspaces"\. Good news: it is live in Acme since \d{4}-\d{2}-\d{2}\.$/.test(draft), `draft: ${draft}`);
  const hrefs = await panel.locator("a").evaluateAll(as => as.map(a => [a.href, a.target, a.rel]));
  expect(hrefs.length === 3 && hrefs[0][0] === "https://support.example.com/app/accounts/1/conversations/41" && hrefs.every(h => h[1] === "_blank" && h[2] === "noopener"), `links ${JSON.stringify(hrefs)}`);
  await panel.locator("textarea").fill(draft + " Thanks!");
  // an open reply panel holds the auto-reload; once it is off screen (another tab), the reload runs again
  expect(await page.evaluate(() => hasMsgDraft()), "an open reply panel does not pause the auto-reload");
  await tab(page, "sweep");
  expect(!(await page.evaluate(() => hasMsgDraft())), "the auto-reload stays paused with the reply panel off screen");
  await tab(page, "after");
  await panel.waitFor();
  await panel.scrollIntoViewIfNeeded();
  await shot(page, "asked-panel.png");
  // fix 1: .pm-ask Copy button works (not shadowed by chat copy)
  await panel.locator("[data-pm-copy]").click();
  await page.waitForFunction(() => {
    const t = document.getElementById("toast");
    return t && t.style.display !== "none" && t.textContent.includes("Copied");
  });
  await panel.locator("button", { hasText: "Mark as told" }).click();
  await acmeCard.locator("text=✓ told").waitFor();
  expect(/told \w{3} \d+ \w{3}: 3 conversations/.test(await acmeCard.innerText()) && !(await acmeCard.locator("[data-pm-ask]").count()), `card after Mark as told: ${await acmeCard.innerText()}`);
  launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(launch.told && launch.told.conversations.join(",") === "41,43,42", `told on the server: ${JSON.stringify(launch.told)}`);
  await shot(page, "asked-told.png");
  await acmeCard.locator("[data-pm-told-undo]").click();
  await acmeCard.locator("[data-pm-ask]").waitFor();
  launch = (await apiPm(page)).launches.find(c => c.product === "acme");
  expect(!launch.told, "Undo did not remove the told record");

  // Roadmaps: one card per product; store has a proposed draft, tools none, acme is in the Roadmap view.
  // Approve one row (a Next row: Now rows feed the other tabs), then Drop and Undo another.
  await tab(page, "rm");
  const rmCards = page.locator(".pm-rm");
  expect((await rmCards.count()) === 3, `roadmap cards ${await rmCards.count()} != 3`);
  const storeRm = rmCards.filter({ hasText: "Store" }), toolsRm = rmCards.filter({ hasText: "Tools" }), acmeRm = rmCards.filter({ hasText: "Acme" });
  expect((await storeRm.locator(".pm-tag").first().innerText()) === "draft ready" && (await storeRm.innerText()).includes("Sources: 12 open issues, 30 days of orders"), `store card: ${await storeRm.innerText()}`);
  expect((await storeRm.locator("th").allInnerTexts()).slice(0, 4).join(",") === "Lane,Row,Goal,Evidence", "store table columns");
  expect((await storeRm.locator("tr:has(td)").count()) === 4 && (await storeRm.locator("button", { hasText: "Approve all" }).count()) === 1, "store rows or Approve all");
  const toolsText = await toolsRm.innerText();
  expect(toolsText.includes("no roadmap") && toolsText.includes("factory pm propose-roadmap tools --file rows.json") && (await toolsRm.locator("button").allInnerTexts()).join() === "Draft a roadmap", `tools card: ${toolsText}`);
  expect((await acmeRm.locator(".pm-tag").first().innerText()) === "in Roadmap view", "acme card is not in Roadmap view");
  await shot(page, "roadmaps.png");
  const wish = storeRm.locator("tr", { hasText: "Wishlist sharing links" });
  await wish.locator("button", { hasText: "Approve" }).click();
  await wish.locator("text=added as store-wishlist-sharing").waitFor();
  expect(!(await wish.locator("button").count()), "an approved row still has a button (no Undo)");
  const item = await page.evaluate(async url => (await (await fetch(url)).json()).items.find(i => i.title === "Wishlist sharing links"),
    `${base.origin}/api/roadmap${base.search}&product=store`);
  expect(item && item.lane === "next" && item.note === "Goal: 1 in 10 wishlists shared · Evidence: #30: share button requested", `roadmap item: ${JSON.stringify(item)}`);
  const hist = storeRm.locator("tr", { hasText: "Order history filters" });
  await hist.locator("button", { hasText: "Drop" }).click();
  await hist.locator("text=✓ Dropped").waitFor();
  let rmApi = (await apiPm(page)).roadmaps.find(c => c.product === "store");
  expect(rmApi.rows.find(r => r.id === "store-r3").status === "dropped", "drop not stored on the server");
  await shot(page, "roadmaps-approved.png");
  await hist.locator("button", { hasText: "Undo" }).click();
  await hist.locator("button", { hasText: "Drop" }).waitFor();
  rmApi = (await apiPm(page)).roadmaps.find(c => c.product === "store");
  expect(rmApi.rows.find(r => r.id === "store-r3").status === "proposed" && rmApi.status === "draft", "Undo did not put the row back to proposed");

  // Roadmap priority: proposed order, Support tickets column shown only where connected, Approve then Undo moves the row on the server and back
  await tab(page, "prio");
  const prioGroups = page.locator(".pm-grp");
  expect((await prioGroups.count()) === 2, `priority groups ${await prioGroups.count()} != 2`);
  const acmeGrp = prioGroups.nth(0), storeGrp = prioGroups.nth(1);
  const acmeHeads = await acmeGrp.locator(".pm-prio th").allInnerTexts();
  expect(acmeHeads.includes("Support tickets") && !acmeHeads.includes("Customer asks"), `acme priority headers: ${acmeHeads}`);
  const stHeadTip = await acmeGrp.locator(".pm-prio th", { hasText: "Support tickets" }).getAttribute("data-tip");
  expect(stHeadTip === "Support tickets this week mapped to this row. Zero means no ticket, not that nobody worked on it.", `Support tickets tip: ${stHeadTip}`);
  expect(!(await acmeGrp.innerText()).includes("Support tickets column hidden"), "acme group unexpectedly shows hidden note");
  const storeHeads = await storeGrp.locator(".pm-prio th").allInnerTexts();
  expect(!storeHeads.includes("Support tickets") && !storeHeads.includes("Customer asks"), `store priority headers: ${storeHeads}`);
  expect((await storeGrp.locator(".pm-prio tr").nth(1).locator("td").count()) === storeHeads.length, "store row cell count does not match headers");
  expect((await storeGrp.innerText()).includes("Support tickets column hidden: Store has no ticket source connected."), `store hidden note missing: ${await storeGrp.innerText()}`);
  expect(!(await storeGrp.locator(".pm-prio tr").nth(1).innerText()).includes("tickets"), `store row why still mentions tickets: ${await storeGrp.locator(".pm-prio tr").nth(1).innerText()}`);
  const first = await acmeGrp.locator(".pm-prio tr").nth(1).innerText();
  expect(first.includes("ACME-3") && first.includes("+2") && first.includes("9 tickets this week, your P3"), `first priority row: ${first}`);
  // a snapshot written before the tickets flag existed keeps the column (no false "not connected" note)
  const oldSnap = await page.evaluate(() => viewPmPrio({priority: [{product: "acme", name: "Acme", moves: 0, rows: []}]}));
  expect(oldSnap.includes("Support tickets") && !oldSnap.includes("column hidden"), `old snapshot without tickets key: ${oldSnap}`);
  await shot(page, "pm-priority.png");
  const bulk = page.locator(".pm-prio tr", { hasText: "Bulk export for large" });
  await bulk.locator("button", { hasText: "Approve" }).click();
  await bulk.locator("text=✓ Approved").waitFor();
  let rows = (await apiPm(page)).priority[0].rows;
  expect(rows.find(r => r.id === "ACME-3").was === 1, "approve did not move ACME-3 to P1 on the server");
  await shot(page, "pm-priority-approved.png");
  await bulk.locator("button", { hasText: "Undo" }).click();
  await bulk.locator("button", { hasText: "Approve" }).waitFor();
  rows = (await apiPm(page)).priority[0].rows;
  expect(rows.find(r => r.id === "ACME-3").was === 3, "undo did not put ACME-3 back at P3");

  // Signals: mapped and unmapped; an ignored signal is gone after a reload
  await tab(page, "sig");
  expect((await page.locator(".pm-sig").count()) === 4, `signals ${await page.locator(".pm-sig").count()} != 4`);
  expect((await page.locator(".pm-sig", { hasText: "Bulk export times out" }).innerText()).includes("Maps to: ACME-3"), "support signal not mapped to ACME-3");
  const dark = page.locator(".pm-sig", { hasText: "Dark mode" });
  expect((await dark.innerText()).includes("No roadmap row covers this"), "unmapped signal text");
  await shot(page, "pm-signals.png");
  await dark.locator("button", { hasText: "Ignore" }).click();
  await dark.locator("text=Ignored for 14 days").waitFor();
  await page.reload();
  await tab(page, "sig");
  expect((await page.locator(".pm-sig").count()) === 3, "ignored signal still listed after a reload");
  expect(!(await page.locator(".pm-sig", { hasText: "Dark mode" }).count()), "ignored signal visible after a reload");

  // Projects: Merged, not in prod, with the failed product's error in its row
  await tab(page, "sweep");
  await page.waitForSelector(FROW);
  const merged = page.locator(".pm-grp", { hasText: "Merged, not in prod" });
  expect((await merged.locator("h2").innerText()).includes("2"), "merged group count != 2");
  expect((await merged.innerText()).includes("#1498 Search: highlight matches"), "merged PR title missing");
  expect((await merged.locator(".pm-row", { hasText: "shop" }).innerText()).includes("Could not read: gh: HTTP 502"), "failed product error missing");
  await shot(page, "pm-projects-merged.png");

  // default: 3 finished (fee-engine, landing, release-panel), 1 prototype, 2 quiet, 1 late
  const counts = await Promise.all(["finished", "proto", "quiet", "late"].map(g => tile(page, g)));
  expect(counts.join(",") === "3,1,2,1", `tiles ${counts} != 3,1,2,1`);
  expect((await page.locator(FROW).count()) === 7, "default rows != 7");
  expect(await page.locator('[data-pm-act][data-tip*="autopilot"]').first().isDisabled(), "nudge on a project off autopilot should be disabled");
  await shot(page, "pm-default.png");

  // a tile filters, a second click clears it
  await page.click('[data-pm-filter="quiet"]');
  expect((await page.locator(FROW).count()) === 2, "quiet filter rows != 2");
  expect(!(await page.locator(".pm-grp h2", { hasText: "Finished" }).count()), "finished group still visible under the quiet filter");
  expect(!(await page.locator(".pm-grp h2", { hasText: "Merged" }).count()), "merged group still visible under the quiet filter");
  await shot(page, "pm-filtered.png");
  await page.click('[data-pm-filter="quiet"]');
  expect((await page.locator(FROW).count()) === 7, "clearing the filter did not restore 7 rows");

  // Open prototype shows the prototype drawer
  await page.click("[data-pm-proto]");
  await page.waitForSelector("#protoDrawer[open]");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#protoDrawer[open]"));

  // Close then Undo; the server and the Projects list follow
  const row = page.locator(".pm-row", { hasText: "Switch the homepage" }).first();
  await row.locator("button", { hasText: "Close" }).click();
  await page.waitForSelector(".pm-row.gone");
  expect((await row.innerText()).includes("Closed"), "row shows no Closed note");
  expect((await tile(page, "finished")) === "2", "finished tile did not drop to 2");
  let api = await apiPm(page);
  expect(!api.findings.some(f => f.id === "finished:landing"), "server still reports landing as finished");
  await shot(page, "pm-after-close.png");
  await row.locator("button", { hasText: "Undo" }).click();
  await page.waitForFunction(() => !document.querySelector(".pm-row.gone"));
  expect((await tile(page, "finished")) === "3", "undo did not restore the finished tile");
  api = await apiPm(page);
  expect(api.findings.some(f => f.id === "finished:landing"), "undo did not reopen landing on the server");
  await shot(page, "pm-after-undo.png");

  // Keep open snoozes (and Undo ends the snooze)
  const fee = page.locator(".pm-row", { hasText: "Usage-based billing engine" }).first();
  await fee.locator("button", { hasText: "Keep open" }).click();
  await fee.locator("text=Kept open 7 days").waitFor();
  expect(!(await apiPm(page)).findings.some(f => f.project === "fee-engine"), "snoozed project still in the sweep");
  await fee.locator("button", { hasText: "Undo" }).click();
  await page.waitForFunction(() => !document.querySelector(".pm-row.gone"));
  expect((await apiPm(page)).findings.some(f => f.project === "fee-engine"), "undo did not end the snooze");

  // Projects list: the closed project is hidden, with a toggle
  await page.goto(homeUrl);
  await page.reload();
  await page.waitForSelector(".card");
  expect((await page.locator(".card", { hasText: "Account settings redesign" }).count()) === 0, "closed project visible by default");
  const toggle = page.locator("[data-show-closed]");
  expect((await toggle.innerText()) === "Show closed (1)", `toggle text ${await toggle.innerText()}`);
  await toggle.click();
  expect((await page.locator(".card.closed", { hasText: "Account settings redesign" }).count()) === 1, "Show closed did not list it");
  await shot(page, "projects-show-closed.png");

  // the support digest's last run failed: a banner, and every tab still renders (the API answer is faked)
  await patchPm(page, b => ({ ...b, supportError: { error: "support.example.com timed out", from: b.signals.find(s => s.src === "Support").at } }));
  await page.goto(pmUrl);
  await page.reload();
  await page.waitForSelector(".pm-memo");
  const banner = await page.locator(".pm-err").first().innerText();  // then Lifecycle's "could not read unreleased shop"
  expect(banner.startsWith("Support did not answer (support.example.com timed out). Support signals are from "), `banner: ${banner}`);
  await shot(page, "pm-support-error.png");
  await tab(page, "sig");
  expect((await page.locator(".pm-err").count()) === 1 && (await page.locator(".pm-sig").count()) === 3, "signals tab lost the banner or its rows");
  await page.unroute("**/api/pm*");

  // quiet day: no decision, the empty state names the next run
  await patchPm(page, b => ({ ...b, decisions: [] }));
  await page.goto(pmUrl);
  await page.reload();
  await page.waitForSelector(".pm-empty");
  const quiet = await page.locator(".pm-empty").innerText();
  expect(quiet.startsWith("Nothing needs you today.") && /Next run \w{3} \d+ \w{3} \d\d:00 UTC/.test(quiet), `quiet day: ${quiet}`);
  await shot(page, "pm-quiet-day.png");
  await page.unroute("**/api/pm*");

  // a source that could not be read: its tab shows the error, the rest still renders
  await patchPm(page, b => ({ ...b, errors: { ...b.errors, sig: ["answers.json: 'list' object has no attribute 'items'"] } }));
  await page.reload();
  await tab(page, "sig");
  expect((await page.locator(".pm-err").innerText()).startsWith("Could not read answers.json"), "unreadable source banner missing");
  expect((await page.locator(".pm-sig").count()) === 3, "signals tab lost its rows next to the source error");
  await tab(page, "prio");
  expect(!(await page.locator(".pm-err").count()), "a signals source error leaked into the priority tab");
  await page.unroute("**/api/pm*");

  // empty and error states (the API answers are faked)
  await patchPm(page, b => ({ ...b, findings: [], counts: {}, total: 0, unreleased: [] }));
  await page.reload();
  await tab(page, "sweep");
  await page.waitForSelector(".pm-empty");
  expect((await page.locator(".pm-empty").innerText()).includes("Nothing slipped"), "empty state text");
  await shot(page, "pm-empty.png");
  await page.unroute("**/api/pm*");
  await page.route("**/api/pm*", r => r.request().method() === "GET"
    ? r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "/state/pm.json is not a product manager state file: fix or restore it" }) })
    : r.continue());
  await page.reload();
  await page.waitForSelector(".pm-err");
  await shot(page, "pm-error.png");
  await page.unroute("**/api/pm*");
  await page.click("[data-pm-run]");
  await page.waitForSelector(".pm-row");  // Retry runs the sweep again
  await page.close();

  // phase 5: Send agent. One button per eligible item; the first click previews the message, Send asks the dispatcher.
  const agentShots = path.join(outDir, "phase5");
  fs.mkdirSync(agentShots, { recursive: true });
  const aShot = (pg, name) => pg.screenshot({ path: path.join(agentShots, name), fullPage: true });
  const queued = () => { try { return JSON.parse(fs.readFileSync(path.join(info.factoryHome, "relay.json"), "utf8")).filter(m => m.thread === "t-dispatcher"); } catch (_) { return []; } };
  const offFile = path.join(info.factoryHome, "dispatcher-off");
  const ag = await open({ width: 1440, height: 900 });
  await ag.goto(pmUrl);
  await ag.waitForSelector(".pm-memo");
  const btn = (kind, t) => ag.locator(`[data-pm-agent="${kind}"]` + (t ? `[data-t="${t}"]` : ""));

  // Roadmaps: only the card with no roadmap has the button; Cancel closes the preview and sends nothing
  await tab(ag, "rm");
  expect((await btn("roadmap").count()) === 1 && (await btn("roadmap", "tools").count()) === 1, "Draft a roadmap should show on the card with no roadmap only");
  expect((await btn("roadmap", "tools").innerText()) === "Draft a roadmap", "roadmap button label");
  await btn("roadmap", "tools").click();
  await ag.waitForSelector("[data-pm-agent-panel] pre");
  const rmText = await ag.locator("[data-pm-agent-panel] pre").innerText();
  expect(rmText.includes("product tools (Tools)") && rmText.includes("factory pm propose-roadmap tools --file rows.json"), "roadmap preview text");
  expect((await ag.locator("[data-pm-agent-panel]").innerText()).includes("This starts an agent and spends its tokens."), "tokens line missing");
  expect((await ag.locator("[data-pm-agent-send]").isEnabled()) && (await ag.locator("[data-pm-agent-cancel]").isEnabled()), "Send and Cancel missing");
  expect(queued().length === 0, "a preview must send nothing");
  await ag.click("[data-pm-agent-cancel]");
  expect((await ag.locator("[data-pm-agent-panel]").count()) === 0, "Cancel should close the panel");
  expect(queued().length === 0, "Cancel must send nothing");

  // Signals: Support signals only
  await tab(ag, "sig");
  const nSupport = await ag.locator(".pm-sig:has(.pm-tag:text-is('Support'))").count();
  expect(nSupport > 0 && (await btn("prototype").count()) === nSupport, "Queue prototype should show on each Support signal and no other");
  expect((await btn("prototype").first().innerText()) === "Queue prototype", "prototype button label");

  // Projects: the validated prototype of a finished project
  await tab(ag, "sweep");
  expect((await btn("build").count()) === 1 && (await btn("build").innerText()) === "Send build agent", "Send build agent should show on the proto finding");

  // Lifecycle: stuck rows; preview, a 400 shows in the panel, then Send
  await tab(ag, "life");
  const stuck = await btn("unstick").count();
  expect(stuck >= 1, "Send agent should show on a stuck row");
  const target = await btn("unstick").first().getAttribute("data-t");
  await btn("unstick").first().click();
  await ag.waitForSelector("[data-pm-agent-panel] pre");
  expect((await ag.locator("[data-pm-agent-panel] pre").innerText()).includes("is in stage Roadmap for"), "unstick preview text");
  await aShot(ag, "agent-preview.png");
  expect(await ag.evaluate(() => hasMsgDraft()), "an open preview should pause the auto-reload");
  await ag.route("**/api/pm*", r => r.request().method() === "POST" && r.request().postData().includes('"send-agent"') && !r.request().postData().includes('"dry"')
    ? r.fulfill({ status: 400, contentType: "application/json", body: JSON.stringify({ error: "already sent 2026-11-14: wait 3 days" }) }) : r.continue());
  await ag.click("[data-pm-agent-send]");
  await ag.waitForSelector("[data-pm-agent-panel] .pm-rm-err");
  expect((await ag.locator("[data-pm-agent-panel] .pm-rm-err").innerText()).includes("already sent"), "the server's error should show in the panel");
  expect((await ag.locator("[data-pm-agent-panel] pre").count()) === 1, "the preview should stay next to the error");
  await ag.unroute("**/api/pm*");
  await ag.click("[data-pm-agent-send]");
  await ag.waitForFunction(sel => document.querySelectorAll(sel).length === 0, "[data-pm-agent-panel]");
  await ag.waitForSelector(".pm-life .pm-agent-asked");
  expect((await btn("unstick").count()) === stuck - 1, "the sent row should lose its button");
  expect((await ag.locator("#toast").allInnerTexts()).join(" ").includes("Agent asked: the dispatcher launches it"), "toast after Send");
  const q = queued();
  expect(q.length === 1 && q[0].raw.startsWith("Launch a T3 worktree thread") && q[0].raw.includes(target.split(":").pop()), "exactly one message to the dispatcher");
  const sent = (await apiPm(ag)).lifecycle.find(r => r.id === target);
  expect(sent.agent.sent && sent.agent.sent.msgId === q[0].id, "the page data should carry the sent record");
  const fog = await ag.evaluate(() => { const d = document.createElement("i"); d.style.color = "var(--fog)"; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; });
  expect((await ag.locator(".pm-agent-asked").first().evaluate(e => getComputedStyle(e).color)) === fog, "agent asked should be muted, not green");
  await aShot(ag, "agent-sent.png");

  // dispatcher offline: the buttons are disabled and say why
  fs.writeFileSync(offFile, "");
  await ag.reload();
  await tab(ag, "rm");
  const off = btn("roadmap", "tools");
  expect(await off.isDisabled(), "the button should be disabled with the dispatcher offline");
  expect(((await off.getAttribute("data-tip")) || "").startsWith("dispatcher offline: factory config set assign.dispatcher"), "offline data-tip should name the fix");
  await aShot(ag, "agent-offline.png");
  fs.unlinkSync(offFile);
  await ag.close();

  // 390 px with a preview open: no sideways scroll
  const ap = await open({ width: 390, height: 800 });
  await ap.goto(pmUrl);
  await ap.waitForSelector(".pm-memo");
  await tab(ap, "rm");
  await ap.locator('[data-pm-agent="roadmap"]').click();
  await ap.waitForSelector("[data-pm-agent-panel] pre");
  expect((await ap.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px with the agent preview open");
  await ap.locator("[data-pm-agent-panel]").scrollIntoViewIfNeeded();
  await ap.screenshot({ path: path.join(agentShots, "agent-390.png") });  // the viewport: a full-page shot hides the panel behind the fixed bottom bar
  await tab(ap, "life");
  expect((await ap.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px on the Lifecycle tab");
  // the Lifecycle panel sits in a wide table: the message being approved must fit the card, not hide off to the right
  await ap.locator('[data-pm-agent="unstick"]').first().click();
  await ap.waitForSelector(".pm-agent-row [data-pm-agent-panel] pre");
  const w = await ap.evaluate(() => ({ pre: document.querySelector(".pm-agent-row pre").getBoundingClientRect().width, lc: document.querySelector(".pm-lc").clientWidth }));
  expect(w.pre <= w.lc, `Lifecycle preview wider than its card at 390 px: ${w.pre} > ${w.lc}`);
  expect((await ap.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px with the Lifecycle preview open");
  await ap.locator(".pm-agent-row [data-pm-agent-panel]").scrollIntoViewIfNeeded();
  await ap.screenshot({ path: path.join(agentShots, "agent-390-lifecycle.png") });
  await ap.close();

  // phase 6b: Today follows prototype v7 (sections, Undo, rules) and the talk box messages the PM agent thread
  const home = info.factoryHome;
  const cli = (...a) => execFileSync(path.join(repoRoot, "bin", "factory"), a, { env: { ...process.env, FACTORY_HOME: home }, encoding: "utf8" });
  const outbox = () => JSON.parse(fs.readFileSync(path.join(home, "relay.json"), "utf8"));
  const talkApi = pg => pg.evaluate(async url => (await fetch(url)).json(), `${base.origin}/api/pm/talk${base.search}`);
  const t6 = await open({ width: 1280, height: 900 });
  await t6.goto(pmUrl);
  await t6.waitForSelector(".pm-memo");
  const nothread = await t6.locator("[data-pm-talk]").innerText();
  expect(nothread.includes("No PM agent yet: run factory pm thread <id>"), `no thread: ${nothread}`);
  expect((await t6.locator("[data-pm-talk] input").count()) === 0, "the talk input shows with no PM thread");
  await shot(t6, "today-1280-nothread.png");
  const heads = await t6.locator(".pm-h2 h2").allInnerTexts();
  expect(heads.join("|") === "Needs you|What I did this morning|Held back|Can wait|Product stages|The numbers|Sources the PM reads|What the PM may do alone", `Today sections: ${heads}`);
  const LABELS = ["Why it matters", "I recommend", "What happened"], dts = await t6.locator(".pm-gate dt").allInnerTexts();  // each gate card carries all three, in the order of v7
  expect(dts.length === 18 && dts.every((t, i) => t === LABELS[[2, 0, 1][i % 3]]), `gate card labels: ${dts}`);
  const kinds = await t6.locator(".pm-gate .pm-kind").allInnerTexts();
  expect(kinds.join("|").toLowerCase() === "production · launch|priority|shipping|roadmaps|dates|projects", `gate kind labels: ${kinds}`);
  expect((await t6.locator('[data-pm-did] button', { hasText: "Undo" }).count()) === 2, "each thing the PM did has an Undo");
  expect((await t6.locator("[data-pm-did]").first().innerText()).includes("Sent an agent to unstick Lock SSO: Roadmap for 20 days"), "what I did names the action in the past tense");
  expect((await t6.locator(".pm-h2 .cap").innerText()) === "agents today: 0 / 3", "agents today counter");
  expect((await t6.locator(".pm-li.held button", { hasText: "Start it now" }).count()) === 1, "held back has Start it now");
  expect((await t6.locator(".pm-li.held").innerText()).includes("the limit of 3 agents per day is reached"), "held back names the reason");
  const posts = [];  // every POST /api/pm the page makes
  t6.on("request", r => { if (r.method() === "POST" && r.url().includes("/api/pm")) posts.push(JSON.parse(r.postData())); });
  // items 9, 12: Needs you holds production, money, priority and customer emails; the sweep gate waits under Can wait. Every gate can be put off.
  const gateBtns = async i => (await t6.locator(".pm-gate").nth(i).locator("button").allInnerTexts()).join(",");
  expect((await t6.locator(".pm-h2", { hasText: "Needs you" }).locator(".n").innerText()) === "2" && (await t6.locator(".pm-h2", { hasText: "Can wait" }).locator(".n").innerText()) === "4", "Needs you has 2 gates and Can wait 4");
  expect((await t6.locator(".pm-gate").nth(5).innerText()).includes("Nudge or snooze 2 quiet projects") && (await gateBtns(5)) === "Not now,See projects", `sweep gate buttons: ${await gateBtns(5)}`);
  expect((await gateBtns(1)) === "Approve the new order,Keep the order,Not now,See priority", `reorder gate buttons: ${await gateBtns(1)}`);
  // v7 bolds the action phrase of the recommendation: the text before the first " (", ", " or " — "
  expect((await t6.locator(".pm-gate .pm-reco b").first().innerText()) === "Find which release started it", "only the action phrase of the recommendation is bold");
  expect((await t6.locator(".pm-gate .pm-reco b").nth(1).innerText()) === "Approve the new order on the Priority tab", "the reorder recommendation's action phrase");
  // item 13: each tile explains itself and the inbox tile links to the inbox
  const xs = await t6.locator(".pm-stat .x").allInnerTexts();
  expect(xs.length === 5 && xs[0] === "From the first customer ask to 30 days after launch." && xs[2] === "Checked at day 1, 7 and 30 after shipping.", `tile lines: ${xs}`);
  expect((await t6.locator("a.pm-stat").getAttribute("href")).endsWith("#/acme/inbox/waiting"), "the inbox tile links to the inbox");
  expect((await t6.locator(".pm-src").first().innerText()).includes("unreleased shop"), "sources list the failing read");
  expect((await t6.locator(".pm-sw:not(:disabled)").count()) === 5 && (await t6.locator(".pm-lock").count()) === 4, "5 rules on or off, 4 that always ask");

  // product x stage grid: 6 stage columns, first 2 are opt, clicking a cell opens drawer
  const grid = t6.locator(".pm-grid");
  await grid.waitFor();
  const ths = await grid.locator("th").allInnerTexts();
  expect(ths.join(",") === "Product,Roadmap draft,Building,In review,Merged, not live,Live, watching,Late", `stage grid headers: ${ths}`);
  const optThs = await grid.locator("th.opt").allInnerTexts();
  expect(optThs.join(",") === "Roadmap draft,Building", `opt columns: ${optThs}`);
  const drawer = t6.locator(".pm-grid-drawer");
  expect((await drawer.innerText()).includes("Pick a number to see what is behind it."), "drawer default text");
  const firstActiveBtn = grid.locator("button:not(:disabled)").first();
  if (await firstActiveBtn.count()) {
    await firstActiveBtn.click();
    expect((await firstActiveBtn.getAttribute("aria-pressed")) === "true", "active cell pressed");
    expect(!(await drawer.innerText()).includes("Pick a number to see what is behind it."), "drawer opened on click");
    // clicking again unselects
    await firstActiveBtn.click();
    expect((await firstActiveBtn.getAttribute("aria-pressed")) === "false", "cell unpressed on second click");
    expect((await drawer.innerText()).includes("Pick a number to see what is behind it."), "drawer reset to default");
  }

  // item 1: a pm sweep run recorded after the memo never empties What I did, and the lead line still reads the memo's run
  cli("pm", "sweep");
  await t6.reload();
  await t6.waitForSelector("[data-pm-did]");
  expect((await t6.locator("[data-pm-did]").count()) === 2, "a pm sweep run emptied What I did");
  const leadText = await t6.locator('.pm-lead[style*="margin-top:14px"]').innerText();
  expect(leadText.includes("run · read 9 projects, 1 prototype, 3 signals."), `lead line: ${leadText}`);
  expect((await t6.locator(".pm-stat .x").nth(3).innerText()).includes("1 is hidden"), "1 is hidden, not 1 are hidden");
  // a run that read no project does not claim "read 0 projects, 0 prototypes" (the API answer is faked)
  await patchPm(t6, b => ({ ...b, today: { ...b.today, run: { ...b.today.run, checked: { projects: 0, prototypes: 0 } } } }));
  await t6.reload();
  await t6.waitForSelector("[data-pm-did]");
  const leadZero = await t6.locator('.pm-lead[style*="margin-top:14px"]').innerText();
  expect(/UTC run\.$/.test(leadZero) && !leadZero.includes("read 0"), `lead with nothing read: ${leadZero}`);
  await t6.unroute("**/api/pm*");
  await t6.reload();
  await t6.waitForSelector("[data-pm-did]");

  // Undo calls the undo action and the entry shows as undone
  const undoReq = t6.waitForRequest(r => r.method() === "POST" && r.url().includes("/api/pm"));
  await t6.locator('[data-pm-did="unstick"] button', { hasText: "Undo" }).click();
  expect(JSON.parse((await undoReq).postData()).action === "undo", "Undo does not post the undo action");
  await t6.waitForSelector('.pm-li.undone[data-pm-did="unstick"]');
  const done = (await apiPm(t6)).today.did.find(e => e.kind === "unstick");
  expect(!!done.undone, "the server did not record the undo");
  expect((await t6.locator('.pm-li.undone button', { hasText: "Undo" }).count()) === 0, "an undone entry still has Undo");

  // item 10: Start it now sends at once, with no preview panel, as the owner; the held row moves to What I did with Undo
  await t6.locator(".pm-li.held button", { hasText: "Start it now" }).click();
  await t6.waitForFunction(() => !document.querySelector(".pm-li.held"));
  const startPosts = posts.filter(x => x.action === "send-agent");
  expect(startPosts.length === 2 && startPosts[0].dry === true && typeof startPosts[1].text === "string" && startPosts[1].kind === "fix", `Start it now posts: ${JSON.stringify(startPosts)}`);
  expect((await t6.locator("[data-pm-agent-panel]").count()) === 0, "Start it now opened a preview panel");
  await t6.waitForSelector('[data-pm-did="fix"] button:has-text("Undo")');
  expect((await t6.locator("#toast").innerText()) === "Started: the limit of 3 agents per day is reached, by your click", "the toast names the real reason");
  const afterStart = (await apiPm(t6)).today;
  expect(afterStart.held.length === 0 && afterStart.did.some(e => e.kind === "fix" && e.thread === "Fix the unreleased shop source"), "the held entry did not move to did");
  expect(!(await t6.locator(".pm-h2", { hasText: "Held back" }).count()), "Held back still shows with nothing held");

  // a rule toggle and the daily cap post the auto action
  await t6.locator('[data-pm-rule="keep"]').uncheck();
  await t6.waitForFunction(() => !document.querySelector('[data-pm-rule="keep"]:disabled'));
  expect((await apiPm(t6)).auto.rules.keep === false, "turning keep off did not reach the server");
  await t6.locator('[data-pm-rule="keep"]').check();
  await t6.waitForFunction(() => !document.querySelector('[data-pm-rule="keep"]:disabled'));
  expect((await apiPm(t6)).auto.rules.keep === true, "turning keep back on did not reach the server");
  await t6.locator("[data-pm-cap]").selectOption("5");
  await t6.waitForFunction(() => !document.querySelector("[data-pm-cap]:disabled"));
  expect((await apiPm(t6)).auto.cap === 5, "the cap did not reach the server");
  await t6.locator("[data-pm-cap]").selectOption("3");
  await t6.waitForFunction(() => !document.querySelector("[data-pm-cap]:disabled"));

  // item 9: "Not now" answers a gate for the local day (v7's answered state); Change my answer removes it
  // Unit 3: an action patches local state in place with 0 GET /api/pm refetches
  let getPms = 0;
  const onGetPm = r => { if (r.method() === "GET" && r.url().includes("/api/pm") && !r.url().includes("/api/pm/talk")) getPms++; };
  t6.on("request", onGetPm);
  await t6.locator(".pm-gate").nth(1).locator("button", { hasText: "Keep the order" }).click();
  await t6.waitForSelector(".pm-gate.answered");
  t6.off("request", onGetPm);
  expect(getPms === 0, `Keep the order caused ${getPms} GET /api/pm calls (expected 0: local state patching)`);
  expect((await t6.locator(".pm-gate.answered").innerText()).includes("You answered: Keep the order. Noted for today."), "answered state text with no PM thread");
  expect((await t6.locator("#toast").innerText()) === "Noted for today", "toast with no PM thread");
  expect((await apiPm(t6)).answers["reorder:acme"].choice === "Keep the order", "the answer did not reach the server");
  expect((await t6.locator(".pm-h2", { hasText: "Needs you" }).locator(".n").innerText()) === "1", "an answered gate still counts as open");
  await t6.locator(".pm-gate.answered button", { hasText: "Change my answer" }).click();
  await t6.waitForFunction(() => !document.querySelector(".pm-gate.answered"));
  expect(Object.keys((await apiPm(t6)).answers).length === 0, "Change my answer did not remove the answer");
  await t6.locator(".pm-gate").nth(0).locator("button", { hasText: "Not now" }).click();
  await t6.waitForSelector(".pm-gate.answered");
  expect(posts.some(x => x.action === "answer" && x.key.startsWith("launch:") && x.choice === "Not now"), "Not now posts the answer");
  expect((await t6.locator("#toast").innerText()) === "Hidden until tomorrow", "Not now toast");
  await t6.locator(".pm-gate.answered button", { hasText: "Change my answer" }).click();
  await t6.waitForFunction(() => !document.querySelector(".pm-gate.answered"));
  // the money and customer-email gates (the API answer is faked): their own buttons, and Open the email goes to Release comms
  const extra = [{ kind: "source", key: "source:support", tab: "sig", title: "Top up Acme credit", what: "w", why: "y", reco: "Top up it. Then reload.", text: "t" },
                 { kind: "comms", key: "comms:f-1", tab: "after", title: "Approve the release email", what: "w", why: "y", reco: "Open Release.", text: "t" }];
  const wallet = { kind: "source", key: "source:wallet", tab: "sig", title: "Top up Wallet credit", what: "w", why: "y", reco: "Top up it. Then reload.", text: "t" };
  // an answer whose gate title changed shows open again; one whose title matches shows answered, with the copy for "no PM thread" or "told"
  const answers = { "reorder:acme": { choice: "Keep the order", on: "2026-11-17", title: "An older proposal", told: true },
                    "source:wallet": { choice: "Done, I topped up", on: "2026-11-17", title: "Top up Wallet credit", told: true } };
  await patchPm(t6, b => ({ ...b, decisions: [...extra, ...b.decisions, wallet], answers }));
  await t6.reload();
  await t6.waitForSelector(".pm-gate");
  expect((await t6.locator(".pm-gate.answered").count()) === 1 && (await t6.locator(".pm-gate.answered").innerText()).includes("You answered: Done, I topped up. The PM takes it from here."), "answer shown only while the gate title is unchanged");
  expect((await t6.locator(".pm-gate", { hasText: "Reorder Now" }).locator("button", { hasText: "Keep the order" }).count()) === 1, "a changed proposal under the same key is open again");
  expect((await t6.locator(".pm-gate").nth(0).locator("b").count()) === 0 && (await t6.locator(".pm-gate").nth(1).locator("b").count()) === 0, "a recommendation with no break has nothing bold");
  expect((await gateBtns(0)) === "Done, I topped up,Not now,See signals" && (await gateBtns(1)) === "Open the email,Not now,See launch", `money and email gate buttons: ${await gateBtns(0)} | ${await gateBtns(1)}`);
  await t6.locator(".pm-gate").nth(1).locator("button", { hasText: "Open the email" }).click();
  await t6.waitForSelector('[data-gtab="comms"][aria-selected="true"]');
  await t6.unroute("**/api/pm*");
  await t6.goto(pmUrl);
  await t6.waitForSelector(".pm-memo");
  // item 11: propose-only mode lists what the PM would do, with Do it and Skip on each row
  const pmFile = path.join(home, "pm.json");
  const edit = fn => { const j = JSON.parse(fs.readFileSync(pmFile, "utf8")); fn(j); fs.writeFileSync(pmFile, JSON.stringify(j)); };
  // a real prototype candidate: the Support ask no roadmap row covers (the Signals tab test ignored it earlier: show it again)
  const ask = (await apiPm(t6)).signals.find(x => x.src === "Support" && x.tickets >= 3 && !x.maps.length);
  cli("pm", "signal", "unhide", ask.id);
  const cand = (await apiPm(t6)).signals.find(x => x.id === ask.id && x.agent && !x.agent.sent);
  expect(!!cand, "the seed has no Support signal the PM would prototype");
  edit(j => { j.auto = { off: ["keep", "fix", "unstick", "prototype", "roadmap"], cap: 3 };
    j.runs[j.runs.length - 1].ready = [{ rule: "roadmap", kind: "roadmap", target: "tools", title: "Draft a roadmap for Tools", why: "Tools has no roadmap rows." },
                                      { rule: "prototype", kind: "prototype", target: cand.id, title: "Prototype for: a Support ask", why: "3 tickets ask for it." }]; });  // on the newest run, the pm sweep one: Today merges the runs of the day
  await t6.reload();
  await t6.waitForSelector('[data-pm-do="roadmap"]');
  expect((await t6.locator(".pm-h2 h2").nth(1).innerText()) === "Ready to do" && (await t6.locator("[data-pm-do]").count()) === 2 && (await t6.locator("[data-pm-skip]").count()) === 2, "Ready to do has Do it and Skip on each row");
  await shot(t6, "today-1280-propose.png");
  await t6.locator('[data-pm-skip="prototype"]').click();
  await t6.waitForFunction(() => !document.querySelector('[data-pm-skip="prototype"]'));
  expect(posts.some(x => x.action === "skip" && x.kind === "prototype" && x.target === cand.id), "Skip posts the skip action");
  expect(!!JSON.parse(fs.readFileSync(pmFile, "utf8")).skipped[`prototype:${cand.id}`], "Skip is not stored for 14 days");
  await t6.locator('[data-pm-do="roadmap"]').click();
  await t6.waitForFunction(() => !document.querySelector("[data-pm-do]"));
  const doneRun = (await apiPm(t6)).today;
  expect(posts.some(x => x.action === "do" && x.kind === "roadmap" && x.target === "tools") && doneRun.did.some(e => e.kind === "roadmap" && e.target === "tools") && doneRun.ready.length === 0, "Do it did not move the row to did");
  edit(j => { j.auto = { off: [], cap: 3 }; });  // back to acting alone
  await t6.reload();
  await t6.waitForSelector(".pm-memo");

  // the talk box: a PM thread is set, a chip posts at once (no confirmation), the box says it is waiting for the PM
  cli("pm", "thread", "t-pm-1");
  await t6.reload();
  await t6.waitForSelector("[data-pm-talk] .pm-chip");
  expect((await t6.locator("[data-pm-talk] .pm-chip").count()) === 3, "three example questions");
  const hdH = await t6.locator("[data-pm-talk] .hd").evaluate(e => e.getBoundingClientRect().height);
  expect(hdH >= 14, `the talk box header collapsed to ${hdH}px (a global .hd rule squeezed it)`);
  await shot(t6, "today-1280-talk.png");
  await t6.locator("[data-pm-talk] .pm-chip").nth(1).click();
  await t6.waitForSelector(".pm-msg.me");
  const mine = await t6.locator(".pm-msg.me").first().innerText();
  expect(mine.startsWith("What is stuck and why?") && mine.includes("sent · waiting for the PM"), `sent message: ${mine}`);
  expect((await t6.locator("[data-pm-typing] .pm-typing span").count()) === 3, "waiting dots while PM is answering");
  const talked = (await talkApi(t6)).items;
  expect(talked.length === 1 && talked[0].kind === "pm-talk" && talked[0].text === "What is stuck and why?", `talk history: ${JSON.stringify(talked)}`);
  expect(outbox().some(x => x.kind === "pm-talk" && x.thread === "t-pm-1" && x.label === "PM"), "the message is not queued for the PM thread");
  await t6.fill("#pm-askq", "unstick ACME-1");
  await t6.press("#pm-askq", "Enter");
  await t6.waitForFunction(() => document.querySelectorAll(".pm-msg.me").length === 2);
  expect((await t6.locator("#pm-askq").inputValue()) === "", "the box keeps the text after Send");
  // the PM answers with `factory pm reply`: the box refetches (every 20 s while it waits) and shows a PM bubble after the messages
  cli("pm", "reply", "Two things are stuck.\nSee Lifecycle.");
  await t6.waitForSelector(".pm-msg.pm:has-text('Two things are stuck.')", { timeout: 35000 });
  const order = await t6.locator(".pm-msg").evaluateAll(els => els.map(e => e.className.replace("pm-msg ", "")));
  expect(order.join(",") === "me,me,pm", `bubble order after a reply: ${order}`);
  const replyMeta = await t6.locator(".pm-msg.pm").last().locator(".meta").innerText();
  expect(replyMeta.startsWith("PM · ") && !replyMeta.includes("waiting"), `reply meta: ${replyMeta}`);
  expect(!((await t6.locator("[data-pm-talk]").innerText()).includes("waiting for the PM")), "the box still waits for the PM after the reply");
  expect((await talkApi(t6)).items.map(x => x.kind).join(",") === "pm-talk,pm-talk,pm-reply", "GET /api/pm/talk does not merge the reply");
  await shot(t6, "today-1280.png");

  // item 7: a chip sends its own question and leaves what the owner is typing alone
  await t6.fill("#pm-askq", "keep me");
  await t6.locator("[data-pm-talk] .pm-chip").first().click();
  await t6.waitForFunction(() => document.querySelectorAll(".pm-msg.me").length === 3);
  expect((await t6.locator("#pm-askq").inputValue()) === "keep me", "a chip wiped the draft");
  await t6.fill("#pm-askq", "");

  // item 5: the message list follows the newest message, and keeps its place when the owner scrolled up
  for (let i = 0; i < 5; i++) cli("pm", "reply", `Answer ${i}\nline two\nline three\nline four`);
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Answer 4')");
  const atEnd = () => t6.evaluate(() => { const m = document.querySelector(".pm-msgs"); return m.scrollHeight > m.clientHeight && Math.abs(m.scrollHeight - m.clientHeight - m.scrollTop) < 4; });
  expect(await atEnd(), "the message list is not scrolled to the newest message");
  await t6.evaluate(() => { document.querySelector(".pm-msgs").scrollTop = 0; });
  cli("pm", "reply", "Answer 5\nline two\nline three\nline four");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Answer 5')");
  expect((await t6.evaluate(() => document.querySelector(".pm-msgs").scrollTop)) === 0, "a refetch yanked the list away from where the owner scrolled");
  await t6.evaluate(() => render());
  expect((await t6.evaluate(() => document.querySelector(".pm-msgs").scrollTop)) === 0, "a full redraw lost the owner's place in the list");

  // item 6: a refetch redraws the talk box only: the draft, the focus and the rest of the page stay
  await t6.evaluate(() => { document.querySelector(".pm-gate").dataset.keep = "1"; });
  await t6.fill("#pm-askq", "half a thought");
  await t6.focus("#pm-askq");
  cli("pm", "reply", "Another one");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Another one')");
  expect(await t6.evaluate(() => document.activeElement.id === "pm-askq" && document.activeElement.value === "half a thought"), "a refetch took the focus or the draft");
  expect((await t6.evaluate(() => document.querySelector(".pm-gate").dataset.keep)) === "1", "a refetch rebuilt the whole page");
  await t6.fill("#pm-askq", "");

  // item 8: an older answer arriving last never overwrites a newer one; after 10 minutes the label stops waiting
  let nGet = 0;
  await t6.route("**/api/pm/talk*", async r => {
    if (r.request().method() !== "GET") return r.continue();
    const me = ++nGet, body = await (await r.fetch()).json();
    if (me === 1) { await new Promise(x => setTimeout(x, 1500)); body.items = [{ id: "old", kind: "pm-reply", text: "STALE answer", state: null, at: "2026-01-01T00:00:00Z", error: null }]; }
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
  await t6.evaluate(() => { pmTalkLoad(); setTimeout(pmTalkLoad, 200); });
  await t6.waitForTimeout(2600);
  expect(!(await t6.locator("[data-pm-talk]").innerText()).includes("STALE answer"), "an older answer overwrote a newer one");
  await t6.unroute("**/api/pm/talk*");
  const old = new Date(Date.now() - 11 * 60e3).toISOString().replace(/\.\d+Z/, "Z");
  await t6.route("**/api/pm/talk*", async r => r.request().method() !== "GET" ? r.continue()
    : r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ set: true, live: true, items: [{ id: "m", kind: "pm-talk", text: "anyone there?", state: "sent", at: old, error: null }] }) }));
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.me");
  const late = await t6.locator(".pm-msg.me .meta").innerText();
  expect(late.includes("no answer yet: the PM may be busy") && !late.includes("waiting for the PM"), `label after 10 minutes: ${late}`);
  await t6.unroute("**/api/pm/talk*");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Another one')");

  // point 4a & fix 5: 520 px height + fullscreen role=dialog aria-modal=true, focus management, Tab trap, Escape exit, and reset on leaving brief tab
  const chatH = await t6.locator("[data-pm-talk]").evaluate(e => Math.round(e.getBoundingClientRect().height));
  expect(Math.abs(chatH - 520) <= 1, `talk box height: ${chatH}px (expected 520)`);
  await t6.locator("[data-pm-big]").click();
  await t6.waitForSelector("[data-pm-talk].big");
  expect(await t6.locator("#pmTalkVeil.on").isVisible(), "fullscreen veil visible");
  expect(await t6.locator("[data-pm-talk].big").getAttribute("role") === "dialog" && await t6.locator("[data-pm-talk].big").getAttribute("aria-modal") === "true", "fullscreen dialog role/aria-modal");
  expect((await t6.evaluate(() => document.activeElement && document.activeElement.id)) === "pm-askq", "focus moves to composer on fullscreen open");
  expect(await t6.evaluate(() => document.getElementById("side")?.hasAttribute("inert") && document.querySelector(".topbar")?.hasAttribute("inert")), "background is inert in fullscreen");
  // Tab stays trapped inside the fullscreen dialog
  for (let i = 0; i < 10; i++) await t6.keyboard.press("Tab");
  expect(await t6.evaluate(() => !!document.activeElement?.closest("[data-pm-talk].big")), "Tab escaped fullscreen dialog");
  const bigH = await t6.locator("[data-pm-talk].big").evaluate(e => e.getBoundingClientRect().height);
  expect(bigH > 600, `fullscreen height: ${bigH}`);
  if (await t6.evaluate(() => !document.getElementById("tip").hidden)) await t6.keyboard.press("Escape");
  await t6.keyboard.press("Escape");
  await t6.waitForFunction(() => !document.querySelector("[data-pm-talk].big"));
  expect(await t6.evaluate(() => document.activeElement?.hasAttribute("data-pm-big") && !document.getElementById("side")?.hasAttribute("inert")), "focus returns to expand button and inert clears on close");
  // leaving PM brief tab resets pmTalkBig
  await t6.locator("[data-pm-big]").click();
  await t6.waitForSelector("[data-pm-talk].big");
  await tab(t6, "life");
  expect(await t6.evaluate(() => !pmTalkBig && !document.getElementById("side")?.hasAttribute("inert")), "leaving brief tab resets pmTalkBig and clears inert");
  await tab(t6, "brief");
  await t6.waitForSelector("[data-pm-talk]");

  // point 1 & 2 & fix 6 & 7: thin morning ping row, safe formatting (bold, lists, code spans, fenced code, XSS escaped), cardHref escaped, data-pm-talk-copy, and clickable links
  const nowIso = new Date().toISOString().replace(/\.\d+Z/, "Z");
  const pingId = "ping-test-1";
  const relayFile = path.join(home, "relay.json");
  const curRelay = JSON.parse(fs.readFileSync(relayFile, "utf8"));
  curRelay.push({
    id: pingId, thread: "t-pm-1", kind: "pm-ping", state: "sent", tries: 1, at: nowIso,
    raw: "Morning run done: 2 gates, 2 actions, 0 ready, 0 held. Report what you did.",
    text: "Morning run done: 2 gates, 2 actions, 0 ready, 0 held. Report what you did."
  });
  fs.writeFileSync(relayFile, JSON.stringify(curRelay));
  cli("pm", "reply", "**Shipped:** #1490 and #1725 on kyc-lock.\n1. **Inbox:** check a1633 and d1.\n- **Untrusted:** <img src=x onerror=alert(1)> <script>bad()</script>\nInline `#1490 kyc-lock <b id=x>`\n```\n#1490 kyc-lock <img src=x>\n```");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-ev:has-text('Morning run')");
  const evH = await t6.locator(".pm-ev").first().evaluate(e => e.getBoundingClientRect().height);
  expect(evH <= 48, `morning ping row should be thin, got ${evH}px`);
  expect((await t6.locator(".pm-ev").first().innerText()).includes("2 gates · 2 actions") && (await t6.locator(".pm-ev [data-pm-see-today]").count()) === 1, "morning ping thin row text and see Today link");
  const richBubble = t6.locator(".pm-msg.pm").last();
  expect((await richBubble.locator("strong").count()) === 3, "bold formatting rendered");
  expect((await richBubble.locator("ol li").count()) === 1 && (await richBubble.locator("ul li").count()) === 1, "ordered and unordered lists rendered");
  expect((await richBubble.locator("img, script, b#x").count()) === 0, "untrusted HTML must be escaped, not parsed");
  expect((await richBubble.innerText()).includes("<img src=x onerror=alert(1)>"), "escaped raw text preserved");
  // fix 6: code span and fenced code escaped with no linkification
  expect((await richBubble.locator("code").count()) === 2 && (await richBubble.locator("pre code").count()) === 1, "inline and fenced code elements rendered");
  expect((await richBubble.locator("code a.pm-ref").count()) === 0, "no linkification inside code spans or fenced code");
  expect((await richBubble.locator("code").first().innerText()).includes("<b id=x>"), "inline code escaped");
  expect((await richBubble.locator("pre code").innerText()).includes("<img src=x>"), "fenced code escaped");
  // fix 6 & 7: esc escapes single quotes and cardHref wrapped in esc
  expect(await t6.evaluate(() => typeof pmTalkEsc === "undefined" && esc("a'b") === "a&#39;b"), "pmTalkEsc removed and esc escapes apostrophes");
  expect(await t6.evaluate(() => pmTalkFmt("see q'id", { openLevers: new Map(), logItems: new Set(), projMap: new Map([["q'id", { id: 'q"id', product: "acme" }]]), prProd: new Map() })).then(h => !h.includes('href="#/acme/projects/cards/q"id"')), "cardHref output escaped in HTML");
  // fix 1: chat copy uses data-pm-talk-copy
  const chatCopyBtn = richBubble.locator("[data-pm-talk-copy]");
  await chatCopyBtn.click();
  await t6.waitForFunction(() => [...document.querySelectorAll("[data-pm-talk-copy]")].some(b => b.textContent === "copied"));
  expect((await richBubble.locator('a.pm-ref[data-sprint-inbox="a1633"]').getAttribute("href")).endsWith("#/all/inbox/waiting"), "inbox a1633 link route");
  expect((await richBubble.locator('a.pm-ref[data-sprint-inbox="d1"]').getAttribute("href")).endsWith("#/all/inbox/waiting"), "inbox d1 link route");
  expect((await richBubble.locator('a.pm-ref.proj:has-text("kyc-lock")').getAttribute("href")).endsWith("#/acme/projects/cards/kyc-lock"), "project link route");
  expect((await richBubble.locator('a.pm-ref.pr:has-text("#1490")').getAttribute("href")).endsWith("#/acme/ship/prs/list"), "known PR link route");
  expect((await richBubble.locator('a.pm-ref.pr:has-text("#1725")').getAttribute("href")).endsWith("#/all/ship/prs/list"), "unknown PR link route");
  // clicking project link opens the project drawer, and back returns to PM
  await richBubble.locator('a.pm-ref.proj:has-text("kyc-lock")').click();
  await t6.waitForSelector("#drawer[open]");
  expect((await t6.locator("#drawer").innerText()).includes("Lock SSO"), "project link opens project drawer");
  await t6.goto(pmUrl);
  await t6.waitForSelector("[data-pm-talk] .pm-ev");

  // point 3 & fix 2 & fix 4: reply action buttons only for exact named targets (no fallback, regex-escaped, negated suppressed), confirm before POST, per-target batch retry, open inbox max 3
  const twoStuck = (await apiPm(t6)).lifecycle.filter(x => x.stuck && (!x.agent || x.agent.sent == null)).slice(0, 2).map(x => x.id);
  expect(twoStuck.length === 2, `expected at least 2 unsent stuck rows, got ${JSON.stringify(twoStuck)}`);
  // fallback removed: generic "stuck" / "Undo" without named targets produces no buttons
  cli("pm", "reply", "Something is stuck and over limit. Undo is in What I did. d9999 is still open.");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Something is stuck')");
  expect((await t6.locator(".pm-msg.pm").last().locator(".pm-act").count()) === 0, "no fallback reply buttons when no known target is named");
  // negated mention produces no button
  cli("pm", "reply", `Do not unstick ${twoStuck[0]}. Do not undo shop:5e1f00d.`);
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.pm:has-text('Do not unstick')");
  expect((await t6.locator(".pm-msg.pm").last().locator(".pm-act").count()) === 0, "negated mention produced a button");
  // fix 4: regex metacharacters in ids are escaped (foo.bar must not match fooxbar)
  expect(await t6.evaluate(() => {
    const acts = pmTalkActs({ kind: "pm-reply", text: "fooxbar is stuck and a_b roadmap draft is ready" }, {
      lifecycle: [{ id: "foo.bar", stuck: true }],
      roadmaps: [{ product: "a+b" }],
      today: { did: [] },
    });
    return acts.length === 0;
  }), "regex metacharacters in ids were not escaped");
  // open inbox max 3 buttons
  expect(await t6.evaluate(() => {
    const saved = DATA.levers;
    DATA.levers = ["d1", "d2", "d3", "d4"].map(id => ({ id }));
    const acts = pmTalkActs({ kind: "pm-reply", text: "d1, d2, d3 and d4 are still open." }, { lifecycle: [], today: { did: [] } });
    DATA.levers = saved;
    return acts.filter(a => a.type === "open-inbox").map(a => a.id).join(",") === "d1,d2,d3";
  }), "open-inbox buttons did not cap at 3 known open ids");

  // unstick-batch: named label, confirm pattern (Cancel aborts, Send posts), partial failure retry does not resend done target
  const outboxBefore = outbox().length;
  cli("pm", "reply", `Reviews over limit: ${twoStuck.join(", ")} are stuck.`);
  await t6.evaluate(() => pmTalkLoad());
  const expectedUnstickLbl = `Unstick ${twoStuck[0]} and ${twoStuck[1]}`;
  const unstickBtn = t6.locator(".pm-talk .pm-act", { hasText: expectedUnstickLbl });
  await unstickBtn.waitFor();
  await unstickBtn.click();
  await t6.waitForSelector("[data-pm-talk-confirm-panel]");
  expect(!outbox().slice(outboxBefore).some(x => x.raw && x.raw.includes(`Unstick ${twoStuck[0]}`)), "Unstick posted before confirm");
  await t6.locator("[data-pm-talk-cancel]").click();
  await t6.waitForSelector("[data-pm-talk-confirm-panel]", { state: "detached" });
  await unstickBtn.click();
  await t6.waitForSelector("[data-pm-talk-confirm]");
  // Fail the 2nd non-dry send-agent POST once to test per-target batch completion tracking
  let failSecond = true;
  await t6.route("**/api/pm*", async r => {
    if (r.request().method() !== "POST") return r.continue();
    const b = r.request().postDataJSON();
    if (b && b.action === "send-agent" && !b.dry && b.target === twoStuck[1] && failSecond) {
      failSecond = false;
      return r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "transient send failure" }) });
    }
    return r.continue();
  });
  await t6.locator("[data-pm-talk-confirm]").click();
  await t6.waitForSelector("[data-pm-talk-confirm-panel] .pm-rm-err");
  await t6.unroute("**/api/pm*");
  const sentBeforeRetry = outbox().slice(outboxBefore).filter(x => x.raw && x.raw.includes(`Unstick ${twoStuck[0]}`)).length;
  expect(sentBeforeRetry === 1, `first target should be sent once before retry, got ${sentBeforeRetry}`);
  await t6.locator("[data-pm-talk-confirm]").click();
  await t6.waitForSelector(`.pm-talk .pm-act.done:has-text('${expectedUnstickLbl}')`);
  const sentAfterRetry0 = outbox().slice(outboxBefore).filter(x => x.raw && x.raw.includes(`Unstick ${twoStuck[0]}`)).length;
  const sentAfterRetry1 = outbox().slice(outboxBefore).filter(x => x.raw && x.raw.includes(`Unstick ${twoStuck[1]}`)).length;
  expect(sentAfterRetry0 === 1 && sentAfterRetry1 === 1, `retry resent done target: ${sentAfterRetry0}, ${sentAfterRetry1}`);

  // Undo and Unstick can both appear; Undo names target and requires confirm before POST
  const thirdStuck = (await apiPm(t6)).lifecycle.find(x => x.stuck && (!x.agent || x.agent.sent == null));
  expect(!!thirdStuck, "expected an unsent stuck row for combined Undo + Unstick check");
  cli("pm", "reply", `**Done:** kept shop:5e1f00d. Undo is in What I did. ${thirdStuck.id} is stuck.\n**store roadmap draft is ready:** approve it in the Roadmaps tab. d1 is still open.`);
  await t6.evaluate(() => pmTalkLoad());
  const undoReplyBtn = t6.locator(".pm-talk .pm-act", { hasText: "Undo keep shop:5e1f00d" });
  await undoReplyBtn.waitFor();
  expect((await t6.locator(".pm-talk .pm-act", { hasText: `Unstick ${thirdStuck.id}` }).count()) === 1, "Undo and Unstick did not both appear");
  await undoReplyBtn.click();
  await t6.waitForSelector("[data-pm-talk-confirm-panel]");
  expect(!(await apiPm(t6)).today.did.find(e => e.target === "shop:5e1f00d").undone, "Undo posted before confirm");
  await t6.locator("[data-pm-talk-confirm]").click();
  await t6.waitForSelector(".pm-talk .pm-act.done:has-text('Undo keep shop:5e1f00d')");
  expect((await apiPm(t6)).today.did.find(e => e.target === "shop:5e1f00d").undone, "Undo reply action posted undo to /api/pm");
  const openRmBtn = t6.locator(".pm-talk .pm-act", { hasText: "Open store roadmap" });
  expect((await openRmBtn.count()) === 1 && (await t6.locator(".pm-talk .pm-act", { hasText: "Open d1" }).count()) === 1, "Open roadmap and Open inbox buttons rendered");
  await openRmBtn.click();
  await t6.waitForSelector('[data-gsub="drafts"][aria-current="true"]');
  await t6.goto(pmUrl);
  await t6.waitForSelector("[data-pm-talk]");

  // point 4b & fix 3: failed send shows Retry; pmTalkPending stays across failed reload until fresh items; relayRetry updates local state before reload
  let failGet = true;
  await t6.route("**/api/pm/talk*", r => r.request().method() === "GET" && failGet
    ? r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "poll failed" }) })
    : r.continue());
  await t6.fill("#pm-askq", "keep pending across failed reload");
  await t6.press("#pm-askq", "Enter");
  await t6.waitForSelector(".pm-msg.me:has-text('keep pending across failed reload')");
  await t6.waitForTimeout(300);
  expect((await t6.locator(".pm-msg.me:has-text('keep pending across failed reload')").count()) === 1, "pmTalkPending vanished on failed pmTalkLoad");
  failGet = false;
  await t6.unroute("**/api/pm/talk*");
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForFunction(() => !pmTalkPending);

  await t6.route("**/api/pm/talk*", r => r.request().method() === "POST"
    ? r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "dispatcher offline" }) })
    : r.continue());
  await t6.fill("#pm-askq", "retry this question");
  await t6.press("#pm-askq", "Enter");
  await t6.waitForSelector(".pm-msg.me .fail button[data-pm-retry]");
  expect((await t6.locator(".pm-typing").count()) === 0, "no waiting dots on failed send");
  await t6.unroute("**/api/pm/talk*");
  await t6.locator(".pm-msg.me .fail button[data-pm-retry]").click();
  await t6.waitForSelector(".pm-msg.me:has-text('retry this question') [data-pm-retry]", { state: "detached" });
  expect(outbox().some(x => x.kind === "pm-talk" && x.raw === "retry this question"), "Retry resent the failed message");

  // relay-failed item also renders Retry, calls POST /api/messages via relayRetry, and clears Retry locally even if pmTalkLoad fails
  const r2 = JSON.parse(fs.readFileSync(relayFile, "utf8"));
  const lastTalk = [...r2].reverse().find(x => x.kind === "pm-talk");
  lastTalk.state = "failed";
  lastTalk.lastError = "relay timeout";
  fs.writeFileSync(relayFile, JSON.stringify(r2));
  await t6.evaluate(() => pmTalkLoad());
  await t6.waitForSelector(".pm-msg.me .fail button[data-pm-retry]");
  await t6.route("**/api/pm/talk*", r => r.request().method() === "GET"
    ? r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "reload down" }) })
    : r.continue());
  await t6.locator(".pm-msg.me .fail button[data-pm-retry]").click();
  await t6.waitForSelector(".pm-msg.me:has-text('retry this question') [data-pm-retry]", { state: "detached" });
  await t6.unroute("**/api/pm/talk*");
  expect((await talkApi(t6)).items.slice(-1)[0].state === "queued", "relay Retry reset message to queued");

  // item 2: with a PM thread, an answer is sent to it and the card then says the PM takes it from here
  await t6.locator(".pm-gate").nth(1).locator("button", { hasText: "Keep the order" }).click();
  await t6.waitForSelector(".pm-gate.answered");
  expect((await t6.locator(".pm-gate.answered").innerText()).includes("You answered: Keep the order. The PM takes it from here."), "answered card with a PM thread");
  expect((await t6.locator("#toast").innerText()) === "Sent to the PM", "toast with a PM thread");
  expect(outbox().some(x => x.kind === "pm-talk" && x.thread === "t-pm-1" && x.raw.startsWith("The owner answered 'Reorder Now for Acme") && x.raw.endsWith("': Keep the order. Act on it.")), "the answer was not sent to the PM thread");
  await t6.locator(".pm-gate.answered button", { hasText: "Change my answer" }).click();
  await t6.waitForFunction(() => !document.querySelector(".pm-gate.answered"));

  // the PM agent is offline: the box says so and offers Restart, which asks the dispatcher to relaunch it
  fs.writeFileSync(path.join(home, "pm-agent-off"), "");
  await t6.reload();
  await t6.waitForSelector("[data-pm-restart]");
  const offText = await t6.locator("[data-pm-talk]").innerText();
  expect(offText.includes("offline: its thread stopped") && (await t6.locator("#pm-askq").count()) === 0 && (await t6.locator(".pm-chip").count()) === 0, `offline state: ${offText}`);
  await shot(t6, "today-1280-offline.png");
  await t6.locator("[data-pm-restart]").click();
  await t6.waitForSelector("text=Restart asked");
  expect(await t6.locator("[data-pm-restart]").isDisabled(), "Restart can be clicked again after it was asked");
  const relaunch = outbox().find(x => x.thread === "t-dispatcher" && x.raw.startsWith("Relaunch the PM agent thread"));
  expect(relaunch && relaunch.raw === "Relaunch the PM agent thread with the brief in docs/pm-agent.md, then run `factory pm thread <new id>`. The old thread was t-pm-1.", `restart message: ${relaunch && relaunch.raw}`);
  fs.writeFileSync(path.join(home, "dispatcher-off"), "");
  await t6.reload();
  await t6.locator("[data-pm-restart]").click();
  await t6.waitForSelector(".toast-err");
  expect((await t6.locator(".toast-err").innerText()).includes("dispatcher session is offline"), "Restart with the dispatcher offline gives no error");
  fs.unlinkSync(path.join(home, "dispatcher-off"));
  await t6.close();
  const t6p = await open({ width: 390, height: 800 });
  await t6p.goto(pmUrl);
  await t6p.waitForSelector("[data-pm-restart]");
  expect((await t6p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px with the PM agent offline");
  await shot(t6p, "today-390-offline.png");
  fs.unlinkSync(path.join(home, "pm-agent-off"));
  await t6p.reload();
  await t6p.waitForSelector("[data-pm-talk] .pm-chip");
  const mobH = await t6p.locator("[data-pm-talk]").evaluate(e => Math.round(e.getBoundingClientRect().height));
  expect(Math.abs(mobH - 560) <= 1, `mobile talk box height: ${mobH}px (expected 560)`);
  expect((await t6p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px with the talk box");
  await shot(t6p, "today-390.png");
  await t6p.close();

  // 390 px: no horizontal scroll on any tab (the priority table scrolls inside its card)
  const phone = await open({ width: 390, height: 800 });
  await phone.goto(pmUrl);
  await phone.waitForSelector(".pm-memo");
  for (const k of ["brief", "life", "prio", "sig", "after", "rm", "sweep"]) {
    await tab(phone, k);
    const overflow = await phone.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow <= 0, `horizontal scroll at 390 px on ${k}: ${overflow}px`);
    if (k === "after") { await shot(phone, "kit-390.png"); await phone.locator("[data-pm-ask]").first().click(); await phone.locator(".pm-ask").waitFor();
      expect((await phone.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)) <= 0, "horizontal scroll at 390 px with the reply panel open");
      await shot(phone, "asked-390.png"); }
    if (k === "rm") await shot(phone, "roadmaps-390.png");
  }
  await tab(phone, "brief");
  expect(await phone.evaluate(() => {
    const el = document.querySelector(".pm-grid th.opt");
    return el ? window.getComputedStyle(el).display === "none" : true;
  }), "opt columns hidden on mobile");
  await shot(phone, "pm-390.png");
  await tab(phone, "life");
  await shot(phone, "lifecycle-390.png");
  await phone.close();
} catch (e) {
  problems.push(`test crashed: ${e.stack || e}`);
} finally {
  await browser.close();
  cleanup();
}

if (problems.length) {
  console.error("FAIL\n" + problems.map(p => " - " + p).join("\n"));
  process.exit(1);
}
console.log(`PASS. screenshots in ${outDir}`);
