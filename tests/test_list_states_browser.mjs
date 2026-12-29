// Playwright browser test for Today and People list error + Retry states without a page reload (case c10), on a
// home with two instances (see setup_instances_browser.py):
// - GET api/team fails once -> People view shows "The team did not load." and [data-tm-retry]; after letting the
//   request succeed and clicking Retry, the people list renders with no page reload (on both instance #1 and the added
//   instance after switching via the picker).
// - GET api/inbox/open fails once on an added instance -> Today shows .focus-err and [data-focus-retry] with Focus
//   disabled; after letting the request succeed and clicking Retry, the banner clears and Focus enables with no reload.
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_list_states_browser.mjs

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
let playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
if (!playwrightPath.endsWith(".mjs") && !playwrightPath.endsWith(".js")) {
  playwrightPath = path.join(playwrightPath, "index.mjs");
}
const { chromium } = await import(playwrightPath);

const serverProc = spawn("python3", [path.join(__dirname, "setup_instances_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

const info = await new Promise((resolve, reject) => {
  let buf = "";
  serverProc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) {
      try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); }
    }
  });
  serverProc.on("error", reject);
  serverProc.on("exit", code => reject(new Error(`setup exited ${code} before printing its info line`)));  // no-op once resolved
}).catch(err => {
  console.error("Failed to start test environment:", err);
  cleanup();
  process.exit(1);
});

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (name, ok, extra = "") => {
  checks++;
  if (!ok) {
    problems.push(extra ? `${name}: ${extra}` : name);
    console.log(`  FAIL ${name}${extra ? `: ${extra}` : ""}`);
  } else {
    console.log(`  ok  ${name}`);
  }
};

const login = async (who, width = 1280, height = 900) => {
  const ctx = await browser.newContext({
    viewport: { width, height },
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
  });
  const page = await ctx.newPage();
  const state = { ctx, page, errors: [], pageErrors: [], bad: [], loads: 0 };
  page.on("load", () => { state.loads++; });
  page.on("console", m => { if (m.type() === "error") state.errors.push(m.text()); });
  page.on("pageerror", e => state.pageErrors.push(e.message));
  page.on("dialog", d => { state.errors.push(`unexpected dialog: ${d.message()}`); d.dismiss(); });
  page.on("response", r => {
    if (r.status() >= 400) state.bad.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
  });
  state.expect = () => { state.errors.length = 0; state.bad.length = 0; };
  return state;
};

try {
  // ---- 1. People list: GET api/team fails once on instance #1, Retry loads list with no page reload ----
  const olive = await login("olive");
  let failMainTeam = true;
  await olive.page.route("**/api/team*", route => {
    if (failMainTeam && route.request().method() === "GET") {
      failMainTeam = false;
      return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "team down" }) });
    }
    return route.continue();
  });

  await olive.page.goto(`${info.url}/#/all/settings/team/people`, { waitUntil: "domcontentloaded" });
  await olive.page.locator("[data-tm-retry]").waitFor({ state: "visible" });
  await olive.page.waitForSelector(".side .inst-pick");

  const mainErrText = await olive.page.innerText("#main");
  check("People (main): error banner shows", mainErrText.includes("The team did not load.") && mainErrText.includes("team down"), mainErrText);
  check("People (main): Retry button shows", (await olive.page.locator("[data-tm-retry]").innerText()).trim() === "Retry");
  check("People (main): people table is not rendered while errored", (await olive.page.locator("#main .panel .tbl").count()) === 0);
  check("People (main): expected single 500 recorded", olive.bad.length === 1 && olive.bad[0] === "500 GET /api/team", olive.bad.join(" | "));
  check("People (main): no page errors on forced 500", olive.pageErrors.length === 0, olive.pageErrors.join(" | "));
  olive.expect();

  await olive.page.evaluate(() => { window.__marker = 1; });
  const loadsBeforeMainTeam = olive.loads;
  await olive.page.locator("[data-tm-retry]").click();
  await olive.page.locator("#main .panel .tbl").waitFor({ state: "visible" });
  await olive.page.locator("[data-tm-retry]").waitFor({ state: "detached" });

  const mainListText = await olive.page.innerText("#main");
  const mainMarker = await olive.page.evaluate(() => window.__marker);
  check("People (main): list renders after Retry", mainListText.includes("People and projects") && mainListText.includes("Olive Reyes") && mainListText.includes("Dan Webb"), mainListText.slice(0, 200));
  check("People (main): error banner clears after Retry", !mainListText.includes("The team did not load."));
  check("People (main): no page reload happened on Retry", mainMarker === 1 && olive.loads === loadsBeforeMainTeam, `marker=${mainMarker}, loads=${olive.loads} vs ${loadsBeforeMainTeam}`);
  check("People (main): console and network clean after Retry", olive.errors.length === 0 && olive.bad.length === 0 && olive.pageErrors.length === 0, [...olive.errors, ...olive.bad, ...olive.pageErrors].join(" | "));
  await olive.page.unroute("**/api/team*");

  // ---- 2. Switch via picker to added instance (acme-studio) and repeat People retry without reload ----
  let failAcmeTeam = true;
  await olive.page.route("**/i/acme-studio/api/team*", route => {
    if (failAcmeTeam && route.request().method() === "GET") {
      failAcmeTeam = false;
      return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "acme team down" }) });
    }
    return route.continue();
  });

  await olive.page.selectOption(".side .inst-pick", "acme-studio");
  await olive.page.waitForURL(/\/i\/acme-studio\/#\/all\/settings\/(team|people)\/people$/);
  await olive.page.locator("[data-tm-retry]").waitFor({ state: "visible" });

  const acmeErrText = await olive.page.innerText("#main");
  check("People (acme-studio): error banner shows after switch", acmeErrText.includes("The team did not load.") && acmeErrText.includes("acme team down"), acmeErrText);
  check("People (acme-studio): expected single 500 recorded", olive.bad.length === 1 && olive.bad[0] === "500 GET /i/acme-studio/api/team", olive.bad.join(" | "));
  olive.expect();

  await olive.page.evaluate(() => { window.__marker = 1; });
  const loadsBeforeAcmeTeam = olive.loads;
  await olive.page.locator("[data-tm-retry]").click();
  await olive.page.locator("#main .panel .tbl").waitFor({ state: "visible" });
  await olive.page.locator("[data-tm-retry]").waitFor({ state: "detached" });

  const acmeListText = await olive.page.innerText("#main");
  const acmeMarker = await olive.page.evaluate(() => window.__marker);
  check("People (acme-studio): instance people render after Retry", acmeListText.includes("Ann Cole") && acmeListText.includes("Olive Reyes") && !acmeListText.includes("Dan Webb"), acmeListText.slice(0, 200));
  check("People (acme-studio): no page reload happened on Retry", acmeMarker === 1 && olive.loads === loadsBeforeAcmeTeam, `marker=${acmeMarker}, loads=${olive.loads} vs ${loadsBeforeAcmeTeam}`);
  check("People (acme-studio): console and network clean after Retry", olive.errors.length === 0 && olive.bad.length === 0 && olive.pageErrors.length === 0, [...olive.errors, ...olive.bad, ...olive.pageErrors].join(" | "));
  await olive.ctx.close();

  // ---- 3. Today list on instance #1 and on an added instance: GET api/inbox/open fails once, Retry reloads it ----
  // The items are built into the page and the poll only filters them, so the Retry's answer drops this instance's
  // item from "open": the item leaves the list only if the page applied that answer.
  const todayRetry = async (user, prefix, label, own, other) => {
    const s = await login(user);
    const path = `${prefix}/api/inbox/open`;
    // Every GET fails until the test arms the route right before Retry.
    let armed = false;
    await s.page.route(u => u.pathname === path, async route => {
      if (route.request().method() !== "GET") return route.continue();
      if (!armed) return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "inbox down" }) });
      const res = await route.fetch();
      const body = await res.json();
      return route.fulfill({ response: res, json: { ...body, open: [] } });
    });
    await s.page.goto(`${info.url}${prefix}/#/all/inbox/waiting`, { waitUntil: "domcontentloaded" });
    await s.page.locator(".focus-err [data-focus-retry]").waitFor({ state: "visible" });
    await s.page.waitForFunction(() => typeof TM !== "undefined" && TM.data && TM.data.configured);

    const errBanner = await s.page.locator(".focus-err").innerText();
    const before = await s.page.innerText("#main");
    check(`Today (${label}): error banner and Retry show`, errBanner.includes("Could not load the inbox") && (await s.page.locator("[data-focus-retry]").innerText()).trim() === "Retry", errBanner);
    check(`Today (${label}): Focus button disabled while errored`, await s.page.locator("#main [data-focus-open]").isDisabled());
    check(`Today (${label}): its item shows, the other instance's does not`, before.includes(own) && !before.includes(other), before.slice(0, 200));
    check(`Today (${label}): expected single 500 recorded`, s.bad.length === 1 && s.bad[0] === `500 GET ${path}`, s.bad.join(" | "));
    check(`Today (${label}): no page errors on forced 500`, s.pageErrors.length === 0, s.pageErrors.join(" | "));
    // The window's first focus (a click) polls the inbox too: take it now, while the route still fails.
    await s.page.locator(".focus-err").click({ position: { x: 4, y: 4 } });
    await s.page.waitForTimeout(500);
    check(`Today (${label}): still in error after the focus poll`, (await s.page.locator(".focus-err").count()) === 1);
    s.expect();

    // The page also polls on a 30 s timer, so a matching response alone does not prove Retry sent it: count the
    // inbox GETs started while the Retry click is being handled.
    await s.page.evaluate(() => {
      window.__marker = 1;
      window.__retryGets = 0;
      let inRetry = false;
      document.addEventListener("click", e => { if (e.target.closest("[data-focus-retry]")) { inRetry = true; setTimeout(() => { inRetry = false; }, 0); } }, true);
      const f = window.fetch;
      window.fetch = (u, o) => { if (inRetry && String(u).includes("api/inbox/open")) window.__retryGets++; return f(u, o); };
    });
    armed = true;
    const loadsBefore = s.loads;
    const answered = s.page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === "GET");
    await s.page.locator("[data-focus-retry]").click();
    const res = await answered;
    check(`Today (${label}): the Retry request succeeds`, res.ok(), `status ${res.status()}`);
    await s.page.waitForFunction(own => !document.querySelector("#main").innerText.includes(own), own, { timeout: 10000 });
    const retryGets = await s.page.evaluate(() => window.__retryGets);
    check(`Today (${label}): Retry itself sent the request`, retryGets === 1, `${retryGets} inbox GETs from the Retry click`);

    const marker = await s.page.evaluate(() => window.__marker);
    check(`Today (${label}): the list follows the Retry's answer`, !(await s.page.innerText("#main")).includes(own));
    check(`Today (${label}): the error stays gone`, (await s.page.locator(".focus-err").count()) === 0);
    check(`Today (${label}): no page reload happened on Retry`, marker === 1 && s.loads === loadsBefore, `marker=${marker}, loads=${s.loads} vs ${loadsBefore}`);
    check(`Today (${label}): console and network clean after Retry`, s.errors.length === 0 && s.bad.length === 0 && s.pageErrors.length === 0, [...s.errors, ...s.bad, ...s.pageErrors].join(" | "));
    await s.ctx.close();
  };
  await todayRetry("olive", "", "main", info.content.main.item, info.content["acme-studio"].item);
  await todayRetry("ann", "/i/acme-studio", "acme-studio", info.content["acme-studio"].item, info.content.main.item);
} catch (err) {
  problems.push(`test crashed: ${err.stack || err}`);
  console.log(err.stack || err);
} finally {
  await browser.close();
  cleanup();
}

console.log(`${checks} checks`);
if (problems.length) {
  console.error(`\n${problems.length} problem(s):\n- ` + problems.join("\n- "));
  process.exit(1);
}
console.log("OK");
