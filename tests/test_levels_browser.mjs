// Playwright check for Settings > Policies > Action levels: set, override and reset by scope, locked rows,
// PM caps, undo from "What agents did alone", Change under "Applied by default", error state, 390 px.
// Run: PLAYWRIGHT=<path to playwright/index.mjs> node tests/test_levels_browser.mjs   (SHOTS=<dir> saves screenshots)

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_levels_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; if (buf.includes("\n")) resolve(JSON.parse(buf.split("\n")[0])); });
  proc.on("exit", code => reject(new Error(`setup exited ${code}`)));
});
const base = new URL(info.url);
const HASH = "#/all/settings/policies/levels";
const LOCKED = ["merge-pr", "change-now", "deploy-prod", "email-customer", "spend-money"];

const browser = await chromium.launch({ args: ["--no-sandbox"], executablePath: process.env.CHROMIUM || undefined });
const problems = [];
let passed = 0;
const check = (ok, msg) => { if (ok) passed++; else { problems.push(msg); console.error("  FAIL: " + msg); } };

async function open(viewport) {
  const page = await browser.newPage({ viewport });
  page.setDefaultTimeout(6000);
  const errors = [], posts = [];
  page.on("console", m => { if (m.type() === "error" && !/Content Security Policy|status of (400|500)/.test(m.text())) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => { if (r.method() === "POST") posts.push({ url: new URL(r.url()).pathname, body: r.postData() }); });
  await page.goto(info.url + HASH, { waitUntil: "networkidle" });
  return { page, errors, posts };
}
const server = page => page.evaluate(async u => (await fetch(u)).json(), `${base.origin}/api/levels${base.search}`);
const row = (page, id) => page.locator(`[data-lv-row="${id}"]`);
const lvlBtn = (page, id, lvl) => row(page, id).locator(`[data-lvl="${lvl}"]`);
const checked = (page, id) => row(page, id).locator('[role="radio"][aria-checked="true"]').getAttribute("data-lvl");
const idle = page => page.waitForFunction(() => !lvBusy && !lvLoading);
const act = async (page, loc) => { await loc.click(); await idle(page); };
const scope = (page, k) => page.locator(`[data-lv-scope="${k}"]`).click();
const noScroll = page => page.evaluate(() => document.scrollingElement.scrollWidth <= document.scrollingElement.clientWidth + 1);
const shotPrefix = process.env.SHOT_PREFIX || "levels-build";
const shot = async (page, name) => {
  if (!process.env.SHOTS) return;
  await page.evaluate(() => { scrollTo(0, 0); hideTip(); document.querySelector("#toast").style.display = "none"; });  // sticky bars and tips stay out of the full page
  const vp = page.viewportSize();  // as tall as the page: a full-page capture leaves unpainted bands under the phone bar
  await page.setViewportSize({ width: vp.width, height: await page.evaluate(() => document.scrollingElement.scrollHeight) });
  await page.screenshot({ path: path.join(process.env.SHOTS, `${shotPrefix}-${name}.png`) });
  await page.setViewportSize(vp);
};

try {
  const { page, errors, posts } = await open({ width: 1280, height: 900 });
  await page.waitForSelector("[data-lv-row]");
  await idle(page);
  const text = () => page.locator("#main").innerText();

  check(await page.locator("[data-lv-group]").count() === 4, "4 groups");
  check(await page.locator("[data-lv-row]").count() === 19, "18 actions and the internal unstick one");
  check(await page.locator('[data-lv-row="send-agent"] + [data-lv-row="unstick-feature"]').count() === 1, "unstick sits under Send an agent");
  const noteOf = id => row(page, id).locator("[data-lv-note]").innerText().catch(() => "");
  check(await noteOf("merge-pr") === "governed by the release plan", "merge note: " + await noteOf("merge-pr"));
  check(await noteOf("change-now") === "governed by pm approve (owner)", "Now priority note");
  check(await noteOf("email-customer") === "governed by the comms rules", "email note");
  check(await noteOf("read-repo") === "not enforced yet", "not enforced note");
  check(await noteOf("send-agent") === "", "an enforced action has no note");
  check(await page.locator("#main .stub-card").count() === 0, "the Planned stub is gone");
  check(await page.locator('[data-gtab="policies"] .mk').count() === 0 && await page.locator('[data-gsub="levels"] .mk').count() === 0, "Policies and Action levels carry no mark");
  check(await page.locator('[data-gsub="review"] .mk').count() === 0, "Review routing carries no mark");

  // Earned autonomy at 1280px: summary card, 30d track record, upgrade banner, alerts filter, accept click
  const earnCard = page.locator("[data-lv-earn-summary]");
  check((await earnCard.innerText()).includes("1 upgrade ready") && (await earnCard.innerText()).includes("Upgrade"), "earned autonomy card shows 1 upgrade ready");
  const upBanner = page.locator('[data-lv-up-banner="relaunch-agent"]');
  check(await upBanner.count() === 1 && (await upBanner.innerText()).includes("14 approved, 0 declined, 0 undone"), "upgrade banner shows clean 30d record");
  check((await row(page, "relaunch-agent").locator('[data-lv-track="relaunch-agent"]').innerText()).includes("14 approved"), "row shows 30d track record");
  check(await row(page, "relaunch-agent").locator('[data-lv-up-call="relaunch-agent"]').count() === 1, "row shows inline upgrade callout");
  for (const id of LOCKED) {
    check(await row(page, id).locator("[data-lv-up-call], [data-lv-down-call]").count() === 0, `${id}: locked row has no suggestions`);
  }
  await page.locator('[data-lv-filter="alerts"]').click();
  check(await page.locator("[data-lv-row]").count() === 1 && await row(page, "relaunch-agent").count() === 1, "Upgrades & alerts filter narrows to relaunch-agent");
  await page.locator('[data-lv-filter="all"]').click();
  await shot(page, "1280");
  await act(page, upBanner.locator('[data-lv-apply-up="relaunch-agent"]'));
  check(posts.length === 1 && posts[0].url === "/api/levels" && JSON.parse(posts[0].body).level === "allowed", "Apply upgrade posts level=allowed to /api/levels");
  check(await checked(page, "relaunch-agent") === "allowed" && (await server(page)).global["relaunch-agent"] === "allowed", "relaunch-agent upgraded to Allowed");
  check(await upBanner.count() === 0 && (await earnCard.innerText()).includes("Steady (30d)"), "upgrade banner clears and summary becomes Steady");
  posts.length = 0;

  // locked rows: shown with their reason, every button disabled, refused by the server too
  for (const id of LOCKED) {
    const r = row(page, id);
    check((await r.innerText()).includes("Locked:"), `${id}: shows the reason`);
    check(await r.locator('[role="radio"]:disabled').count() === 3 && await checked(page, id) === "ask", `${id}: all three disabled, Ask first checked`);
  }
  await lvlBtn(page, "merge-pr", "allowed").click({ force: true });
  await page.waitForTimeout(100);
  check(posts.length === 0, `a locked row posts nothing: ${JSON.stringify(posts)}`);
  const refused = await page.evaluate(async u => (await fetch(u, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "set", id: "merge-pr", level: "allowed" }) })).status, `${base.origin}/api/levels${base.search}`);
  check(refused === 400 && (await server(page)).global["merge-pr"] === "ask", `the server refuses a locked action (${refused})`);
  posts.length = 0;

  // global: set a level; it survives a reload although the built page is older
  check(await checked(page, "open-pr") === "allowed", "open-pr starts Allowed");
  await act(page, lvlBtn(page, "open-pr", "ask"));
  check(await checked(page, "open-pr") === "ask" && (await server(page)).global["open-pr"] === "ask", "global set reaches the server");
  check(posts.length === 1 && posts[0].url === "/api/levels" && JSON.parse(posts[0].body).action === "set", `one POST: ${JSON.stringify(posts)}`);
  check(await page.evaluate(() => document.activeElement?.getAttribute("data-lvl") === "ask"), "focus stays on the chosen level");
  await page.reload({ waitUntil: "networkidle" }); await idle(page);
  check(await checked(page, "open-pr") === "ask", "the level is still there after a reload");

  // product scope: override, badge, jump chip, reset
  await scope(page, "product");
  await page.selectOption("#lvScopeId", "web");
  check((await row(page, "open-pr").innerText()).includes("Inherited (Global default)") && await checked(page, "open-pr") === "ask", "product scope inherits global");
  await act(page, lvlBtn(page, "open-pr", "off"));
  let s = await server(page);
  check(s.overrides.products.web?.["open-pr"] === "off" && s.global["open-pr"] === "ask", "product override written, global untouched");
  check((await row(page, "open-pr").innerText()).includes("Override") && await row(page, "open-pr").locator("[data-lv-reset]").count() === 1, "Override badge and Reset");
  check((await page.locator("[data-lv-jump]").innerText()).includes("Web (1)"), "jump chip names the override");
  await shot(page, "override-1280");

  // a project under that product inherits from it
  await scope(page, "project");
  await page.selectOption("#lvScopeId", "shop");
  check((await row(page, "open-pr").innerText()).includes("Inherited (Web)") && await checked(page, "open-pr") === "off", "project inherits the product override");
  await act(page, lvlBtn(page, "open-pr", "allowed"));
  check((await server(page)).overrides.projects.shop?.["open-pr"] === "allowed", "project override written");
  await page.reload({ waitUntil: "networkidle" }); await idle(page);
  check(await page.locator("#lvScopeId").inputValue() === "shop", "the scope survives a reload");
  await act(page, lvlBtn(page, "open-pr", "off"));  // back to the parent's level: no override left
  check(!(await server(page)).overrides.projects.shop, "picking the inherited level removes the override");

  await scope(page, "product");
  await page.selectOption("#lvScopeId", "web");
  await act(page, row(page, "open-pr").locator("[data-lv-reset]"));
  s = await server(page);
  check(!s.overrides.products.web && await checked(page, "open-pr") === "ask", "Reset returns to the inherited level");
  check((await row(page, "open-pr").innerText()).includes("Inherited"), "badge back to Inherited");
  await act(page, lvlBtn(page, "mark-keep", "off"));
  await act(page, lvlBtn(page, "send-agent", "ask"));
  check((await text()).includes("2 overrides"), "override count");
  await act(page, page.locator("[data-lv-reset-all]"));
  check(!(await server(page)).overrides.products.web && (await text()).includes("All inherited"), "Reset all clears the scope");

  // filters and search
  await scope(page, "global");
  await page.locator('[data-lv-filter="ask"]').click();
  check(await page.locator("[data-lv-row]").count() === 7, `Ask first filter: ${await page.locator("[data-lv-row]").count()}`);
  await page.locator('[data-lv-filter="all"]').click();
  await page.locator("#lvSearch").pressSequentially("roadmap");
  check(await row(page, "draft-roadmap").count() === 1 && await row(page, "merge-pr").count() === 0, "search narrows the rows");
  check(await page.evaluate(() => document.activeElement?.id === "lvSearch"), "search keeps focus while typing");
  await page.locator("#lvSearch").fill("");

  // PM caps
  const slide = async (id, v) => { await page.locator(id).evaluate((e, v) => { e.value = v; e.dispatchEvent(new Event("input", { bubbles: true })); e.dispatchEvent(new Event("change", { bubbles: true })); }, v); await idle(page); };
  await slide("#lvCap", "6");
  await slide("#lvBusy", "8");
  s = await server(page);
  check(s.pm.cap === 6 && s.pm.busy === 8, `caps reach the server: ${JSON.stringify(s.pm)}`);
  check((await text()).includes("Busy target (8) is higher than Agents per day (6)"), "warns when busy is above the cap");
  await slide("#lvBusy", "0");

  // what agents did alone: undo through the PM's own endpoint
  check(await page.locator("[data-lv-did]").count() === 2, "two things done alone");
  const keep = page.locator('[data-lv-did="keep"]');
  posts.length = 0;
  await keep.locator("[data-pm-did-undo]").click();
  await page.waitForSelector('.lvl-log-li.undone[data-lv-did="keep"]');
  await idle(page);
  check(posts[0]?.url === "/api/pm" && JSON.parse(posts[0].body).action === "undo", `Undo posts to the PM endpoint: ${JSON.stringify(posts)}`);
  check(Boolean((await server(page)).did.find(e => e.kind === "keep").undone) && await keep.locator("[data-pm-did-undo]").count() === 0, "undone on the server and no second Undo");
  check(await checked(page, "mark-keep") === "ask" && (await server(page)).global["mark-keep"] === "ask", "Undo auto-downgraded mark-keep to Ask first");
  check(await keep.locator("[data-lv-did-down]").count() === 1 && (await keep.locator("[data-lv-did-down]").innerText()) === "Triggered downgrade", "undone keep shows Triggered downgrade tag");
  const downBanner = page.locator('[data-lv-down-banner="mark-keep"]');
  check(await downBanner.count() === 1 && (await earnCard.innerText()).includes("1 auto-downgraded"), "downgrade banner and summary shown after Undo");
  await act(page, downBanner.locator('[data-lv-reenable="mark-keep"]'));
  check(await checked(page, "mark-keep") === "allowed" && await downBanner.count() === 0, "Re-enable Allowed recovers from downgrade");
  // Apply upgrade on a child scope sends reset when parent scope already resolves to allowed
  await scope(page, "project");
  await page.selectOption("#lvScopeId", "rel");
  await act(page, lvlBtn(page, "design-default", "ask"));
  const relUp = page.locator('[data-lv-up-banner="design-default"]');
  check(await relUp.count() === 1, "project rel shows design-default upgrade suggestion");
  posts.length = 0;
  await act(page, relUp.locator('[data-lv-apply-up="design-default"]'));
  check(posts.length === 1 && JSON.parse(posts[0].body).action === "reset", "Apply upgrade on child scope posts reset when parent is allowed");
  check(!(await server(page)).overrides.projects.rel && await checked(page, "design-default") === "allowed", "no redundant override left on rel");
  await scope(page, "product");
  await page.selectOption("#lvScopeId", "web");
  check(await page.locator("[data-lv-did]").count() === 1 && await page.locator('[data-lv-did="unit"]').count() === 1, "the log follows the scope");
  check(await page.locator("[data-lv-default]").count() === 0 && (await text()).includes("No default choices recorded"), "empty defaults in this scope");
  await scope(page, "global");

  // applied by default: Change answers the inbox item
  const def = page.locator("[data-lv-default]");
  check(await def.count() === 1 && (await def.innerText()).includes("Cursor pages, 25 per page"), "the default choice is listed");
  await def.locator("button", { hasText: "Change" }).click();
  await def.locator('textarea[name="note"]').fill("kept for later");
  const levelsAt = await page.evaluate(() => { const h = location.hash; location.hash = cardHref("all", "ds"); return h; });
  const inDrawer = page.locator("#drawer .ib-row[data-lever]").first();
  await inDrawer.waitFor();
  if (await inDrawer.getAttribute("aria-expanded") !== "true") await inDrawer.click();
  await inDrawer.click();
  await page.evaluate(h => { location.hash = h; }, levelsAt);
  await def.locator("button", { hasText: "Change" }).click();
  check(await def.locator('textarea[name="note"]').inputValue() === "kept for later", "closing the untouched question in its project keeps the note typed here");
  await def.locator('input[value="offset"]').check();
  await def.locator('textarea[name="note"]').fill("cap at 20");
  await shot(page, "change-1280");
  await def.locator('button[type="submit"]').click();
  await page.waitForFunction(() => document.querySelector("[data-lv-default]")?.innerText.includes("Changed by owner"));
  check((await def.innerText()).includes("Offset pages, 50 per page"), "shows the new choice");

  // a failed load is read-only, and Retry recovers
  await page.route("**/api/levels*", r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"disk gone"}' }));
  await page.reload({ waitUntil: "networkidle" }); await idle(page);
  check((await text()).includes("disk gone") && await lvlBtn(page, "open-pr", "off").isDisabled() && await page.locator("#lvCap").isDisabled(), "load failure: says why, read-only");
  await shot(page, "error-1280");
  await page.unroute("**/api/levels*");
  await page.locator("[data-lv-retry]").click(); await idle(page);
  check(!(await lvlBtn(page, "open-pr", "off").isDisabled()) && !(await text()).includes("disk gone"), "Retry recovers");

  // a refused write says why and changes nothing
  await page.route("**/api/levels*", r => r.request().method() === "POST" ? r.fulfill({ status: 400, contentType: "application/json", body: '{"error":"nope today"}' }) : r.continue());
  await act(page, lvlBtn(page, "open-pr", "off"));
  check((await page.locator("#toast").innerText()).includes("nope today") && await checked(page, "open-pr") === "ask", "refused write: toast, level unchanged");
  await page.unroute("**/api/levels*");

  // the old Agents > PM > Rules address lands on Policies, at Action levels
  await page.goto(info.url + "#/all/agents/pm/rules", { waitUntil: "networkidle" });
  await page.waitForSelector("#sec-levels [data-lv-row]");
  check(await page.locator("[data-pm-rule]").count() === 0, "PM > Rules holds no second set of switches");
  check(page.url().endsWith("/settings/policies/pm"), `the old address stays (${page.url()})`);
  check(errors.length === 0, `1280 errors: ${errors.join("; ")}`);
  await page.close();

  // 390 px
  const m = await open({ width: 390, height: 844 });
  await m.page.waitForSelector("[data-lv-row]"); await idle(m.page);
  check(await noScroll(m.page), "390: no horizontal scroll (global)");
  await scope(m.page, "product");
  await m.page.selectOption("#lvScopeId", "bk");
  const mUp = m.page.locator('[data-lv-up-banner="rollback-release"]');
  check(await mUp.count() === 1 && (await m.page.locator("[data-lv-earn-summary]").innerText()).includes("1 upgrade ready"), "390: product scope shows Earned autonomy upgrade suggestion");
  check(await noScroll(m.page), "390: no horizontal scroll (earned autonomy)");
  await shot(m.page, "390");
  await act(m.page, mUp.locator('[data-lv-apply-up="rollback-release"]'));
  check((await server(m.page)).resolved.products.bk["rollback-release"].level === "allowed" && await mUp.count() === 0, "390: Apply upgrade updates product level to Allowed");
  check(await noScroll(m.page), "390: no horizontal scroll after Apply upgrade");
  await scope(m.page, "project");
  await m.page.selectOption("#lvScopeId", "longp");
  check(await noScroll(m.page), "390: no horizontal scroll with long project label in scope bar");
  await m.page.selectOption("#lvScopeId", "shop");
  await act(m.page, lvlBtn(m.page, "send-agent", "ask"));
  check(await noScroll(m.page), "390: no horizontal scroll (project override)");
  await shot(m.page, "override-390");
  await act(m.page, row(m.page, "send-agent").locator("[data-lv-reset]"));
  await scope(m.page, "global");
  await m.page.locator("[data-lv-default] button", { hasText: "Change" }).click();
  check(await noScroll(m.page), "390: no horizontal scroll (change form open)");
  check(m.errors.length === 0, `390 errors: ${m.errors.join("; ")}`);
} catch (e) {
  problems.push(e.message);
  console.error(e);
} finally {
  await browser.close();
  cleanup();
}
console.log(`${passed} passed, ${problems.length} failed`);
process.exit(problems.length ? 1 : 0);
