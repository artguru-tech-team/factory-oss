// Playwright browser test for the GitHub access card (cases c11, c12, c13, c14, c15, c16, c17, c18, c19).
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_github_access_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
const { chromium } = await import(
  playwrightPath.endsWith(".mjs") || playwrightPath.endsWith(".js")
    ? playwrightPath
    : path.join(playwrightPath, "index.mjs")
);

const binDir = fs.mkdtempSync(path.join(os.tmpdir(), "gh-shim-"));
const unhideFlag = path.join(binDir, "unhide");
const unlimitFlag = path.join(binDir, "unlimit");
const shimPath = path.join(binDir, "gh");
fs.writeFileSync(shimPath, `#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
tok = os.environ.get("GH_TOKEN", "")
if tok == "tok-bad":
    print("gh: Bad credentials (HTTP 401)", file=sys.stderr)
    sys.exit(1)
if args == ["api", "user"]:
    print(json.dumps({"login": "acme-bot"}))
    sys.exit(0)
if len(args) == 2 and args[0] == "api" and args[1].startswith("repos/"):
    repo = args[1][len("repos/"):]
    if repo == "example/gallery" and tok == "tok-hidden" and not os.path.exists(${JSON.stringify(unhideFlag)}):
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
    if repo == "example/gallery" and tok == "tok-limit" and not os.path.exists(${JSON.stringify(unlimitFlag)}):
        print("gh: API rate limit exceeded (HTTP 403)", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"full_name": repo}))
    sys.exit(0)
if args and args[0] in ("pr", "issue") and "list" in args:
    print("[]")
    sys.exit(0)
if args and args[0] == "api" and "graphql" in args:
    print(json.dumps({"data": {"search": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}))
    sys.exit(0)
print("{}")
`, { mode: 0o755 });

const serverProc = spawn("python3", [path.join(__dirname, "setup_instances_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot, PATH: binDir + path.delimiter + process.env.PATH },
  stdio: ["ignore", "pipe", "inherit"],
});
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
  serverProc.on("exit", code => { if (code !== 0 && code !== null) reject(new Error(`setup exited ${code}`)); });
}).catch(err => {
  console.error("Failed to start test environment:", err);
  serverProc.kill("SIGTERM");
  fs.rmSync(binDir, { recursive: true, force: true });
  process.exit(1);
});

const cleanup = () => {
  try { serverProc.kill("SIGTERM"); } catch (_) {}
  try { fs.rmSync(binDir, { recursive: true, force: true }); } catch (_) {}
};
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const check = (msg, ok, extra = "") => { checks++; if (!ok) problems.push(extra ? `${msg}: ${extra}` : msg); };

const shots = {
  c11: "/tmp/github-access-c11.png",
  c12: "/tmp/github-access-c12.png",
  c14: "/tmp/github-access-c14.png",
  unchecked: "/tmp/github-access-unchecked.png",
  c17: "/tmp/github-access-c17.png",
  oob: "/tmp/github-access-oob.png",
  rejected: "/tmp/github-access-rejected.png",
};

const login = async (who, width = 1280, height = 900) => {
  const ctx = await browser.newContext({
    viewport: { width, height },
    extraHTTPHeaders: { "Cf-Ray": "x", "Cf-Access-Jwt-Assertion": info.tokens[who] },
  });
  const page = await ctx.newPage();
  const errors = [];
  const bodies = [];
  let allow400 = false;
  page.on("console", m => {
    if (m.type() === "error" && !(allow400 && m.text().includes("400")) && !m.text().includes("status of 403")) errors.push(m.text());
  });
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", async r => {
    const p = new URL(r.url()).pathname;
    if (p.includes("/api/")) {
      if (r.status() >= 400 && !(allow400 && r.status() === 400) && !(r.status() === 403 && p.endsWith("/api/quota"))) {
        errors.push(`${r.status()} ${p}`);
      }
      try { bodies.push(await r.text()); } catch (_) {}
    }
  });
  return { ctx, page, errors, bodies, setAllow400: v => { allow400 = v; } };
};

try {
  // ---- c11, c13, c12, c19, c14, c15, c16 as Ann (owner of added instance acme-studio) ----
  const ann = await login("ann");
  await ann.page.goto(`${info.url}/i/acme-studio/#/all/settings/sources`, { waitUntil: "networkidle" });
  await ann.page.waitForSelector('[data-testid="gh-card"] #ghToken');

  const c11Text = await ann.page.innerText('[data-testid="gh-card"]');
  check("c11: says Not connected", c11Text.includes("Not connected"), c11Text);
  check("c11: says what is missing", c11Text.includes("Nothing is connected"), c11Text);
  check("c11: lists repo needs", c11Text.includes("Read access to pull requests, issues and contents") && c11Text.includes("Issue write"), c11Text);
  check("c11: shows password input and Save token",
    (await ann.page.getAttribute("#ghToken", "type")) === "password" &&
    (await ann.page.innerText('#ghForm button[type="submit"]')).trim() === "Save token");
  const cardEl11 = await ann.page.$('[data-testid="gh-card"]');
  await cardEl11.screenshot({ path: shots.c11 });

  // c13: rejected token
  ann.setAllow400(true);
  await ann.page.fill("#ghToken", "tok-bad");
  await ann.page.click('#ghForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="gh-rejected"]');
  ann.setAllow400(false);
  const c13Text = await ann.page.innerText('[data-testid="gh-card"]');
  check("c13: shows GitHub rejected this token and why",
    c13Text.includes("GitHub rejected this token") && c13Text.includes("expired, revoked or mistyped"), c13Text);
  check("c13: rejected token never appears in DOM", !(await ann.page.content()).includes("tok-bad"));

  // c12: save valid token
  await ann.page.fill("#ghToken", "tok-all");
  await ann.page.click('#ghForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="gh-connected"]');
  let c12Text = await ann.page.innerText('[data-testid="gh-card"]');
  check("c12: shows Connected as acme-bot and saved time",
    c12Text.includes("Connected as acme-bot") && /saved\s+(just now|\d+\s+minute)/.test(c12Text), c12Text);
  check("c12: offers Replace token and Remove",
    c12Text.includes("Replace token") && c12Text.includes("Remove"), c12Text);
  check("c12: password input hidden after save", (await ann.page.$("#ghToken")) === null);
  await (await ann.page.$('[data-testid="gh-card"]')).screenshot({ path: shots.c12 });

  // Reload and verify token is never sent back to page
  await ann.page.reload({ waitUntil: "networkidle" });
  await ann.page.waitForSelector('[data-testid="gh-connected"]');
  c12Text = await ann.page.innerText('[data-testid="gh-card"]');
  check("c12: reload keeps Connected as acme-bot", c12Text.includes("Connected as acme-bot"), c12Text);
  check("c12: saved token never appears in DOM or API responses",
    !(await ann.page.content()).includes("tok-all") && !ann.bodies.some(b => b.includes("tok-all")));

  // c19: replace with rejected token keeps old token
  await ann.page.click('[data-act="gh-replace"]');
  await ann.page.waitForSelector("#ghToken");
  ann.setAllow400(true);
  await ann.page.fill("#ghToken", "tok-bad");
  await ann.page.click('#ghForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="gh-rejected"]');
  ann.setAllow400(false);
  const c19Text = await ann.page.innerText('[data-testid="gh-card"]');
  check("c19: says new token was not saved and existing stays in use",
    c19Text.includes("not saved") && c19Text.includes("stays in use"), c19Text);
  await ann.page.click('[data-act="gh-cancel"]');
  await ann.page.waitForSelector('[data-testid="gh-connected"]');
  check("c19: old token still connected after cancel",
    (await ann.page.innerText('[data-testid="gh-card"]')).includes("Connected as acme-bot"));

  // c14: token cannot see example/gallery
  await ann.page.click('[data-act="gh-replace"]');
  await ann.page.waitForSelector("#ghToken");
  await ann.page.fill("#ghToken", "tok-hidden");
  await ann.page.click('#ghForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="gh-hidden"]');
  const c14Card = await ann.page.innerText('[data-testid="gh-card"]');
  const c14Table = await ann.page.innerText("#sec-products");
  check("c14: card names hidden repo, fix, and Check again",
    c14Card.includes("The token cannot see example/gallery") && c14Card.includes("Repository access") && c14Card.includes("Check again"), c14Card);
  check("c14: repo row shows Token cannot see it", c14Table.includes("Token cannot see it"), c14Table);
  await ann.page.locator("#main").screenshot({ path: shots.c14 });

  // Unhide and click Check again
  fs.writeFileSync(unhideFlag, "1");
  await ann.page.click('[data-act="gh-recheck"]');
  await ann.page.waitForFunction(() => !document.querySelector('[data-testid="gh-hidden"]'));
  check("c14: Check again clears hidden banner and marks row Visible",
    (await ann.page.innerText("#sec-products")).includes("Visible"));

  // A repo that could not be checked (rate limit) says why and offers Check again
  await ann.page.click('[data-act="gh-replace"]');
  await ann.page.waitForSelector("#ghToken");
  await ann.page.fill("#ghToken", "tok-limit");
  await ann.page.click('#ghForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="gh-unchecked"]');
  const uncheckedText = await ann.page.innerText('[data-testid="gh-unchecked"]');
  check("unchecked: banner names the repo, the reason and Check again",
    uncheckedText.includes("example/gallery") && uncheckedText.includes("rate limit") && uncheckedText.includes("Check again"), uncheckedText);
  await ann.page.locator("#main").screenshot({ path: shots.unchecked });
  fs.writeFileSync(unlimitFlag, "1");
  await ann.page.click('[data-act="gh-recheck"]');
  await ann.page.waitForFunction(() => !document.querySelector('[data-testid="gh-unchecked"]'));
  check("unchecked: Check again clears the banner", true);

  // A token replaced outside the page (`factory secret set`): no stale login, Check again offered
  const tokenFile = path.join(info.factoryHome, "instances", "acme-studio", "secrets", "github-token");
  fs.writeFileSync(tokenFile, "tok-other");
  await ann.page.reload({ waitUntil: "networkidle" });
  await ann.page.waitForSelector('[data-testid="gh-login-unchecked"]');
  const oobText = await ann.page.innerText('[data-testid="gh-card"]');
  check("out of band: no stale login, says Check again", !oobText.includes("acme-bot") && oobText.includes("Check again"), oobText);
  await ann.page.locator("#main").screenshot({ path: shots.oob });

  // The saved token now gets a 401: the card says GitHub rejected it
  fs.writeFileSync(tokenFile, "tok-bad");
  ann.setAllow400(true);
  await ann.page.click('[data-testid="gh-login-unchecked"] [data-act="gh-recheck"]');
  await ann.page.waitForSelector('[data-testid="gh-rejected"]');
  const rejText = await ann.page.innerText('[data-testid="gh-card"]');
  check("saved token rejected: card says GitHub rejected it", rejText.includes("GitHub rejected the saved token") && rejText.includes("Rejected"), rejText);
  check("saved token rejected: token never in DOM", !(await ann.page.content()).includes("tok-bad"));
  await ann.page.locator("#main").screenshot({ path: shots.rejected });
  ann.setAllow400(false);

  // Back to a working token for the next cases
  fs.writeFileSync(tokenFile, "tok-ok");
  await ann.page.reload({ waitUntil: "networkidle" });
  await ann.page.click('[data-testid="gh-login-unchecked"] [data-act="gh-recheck"]');
  await ann.page.waitForFunction(() => document.querySelector('[data-testid="gh-card"]')?.innerText.includes("acme-bot"));
  check("after Check again: Connected as acme-bot", true);

  // c15: malformed repo refused, valid repo added
  ann.setAllow400(true);
  await ann.page.fill("#repoName", "not-a-repo");
  await ann.page.click('#repoForm button[type="submit"]');
  await ann.page.waitForSelector('[data-testid="repo-err"]');
  check("c15: malformed repo refused in UI", (await ann.page.innerText('[data-testid="repo-err"]')).includes("owner/name"));
  ann.setAllow400(false);
  await ann.page.fill("#repoName", "acme/extra");
  await ann.page.click('#repoForm button[type="submit"]');
  await ann.page.waitForFunction(() => document.querySelector("#sec-products")?.innerText.includes("acme/extra"));
  check("c15: visible repo joins table", (await ann.page.innerText("#sec-products")).includes("acme/extra"));

  check("ann: no unexpected console or API errors", ann.errors.length === 0, ann.errors.join(" | "));
  await ann.ctx.close();

  // ---- c17: Olive (member of acme-studio) sees status only, no write controls ----
  const member = await login("olive");
  await member.page.goto(`${info.url}/i/acme-studio/#/all/settings/sources`, { waitUntil: "networkidle" });
  await member.page.waitForSelector('[data-testid="gh-connected"]');
  const c17Card = await member.page.innerText('[data-testid="gh-card"]');
  const c17Main = await member.page.innerText("#main");
  check("c17: member sees Connected as acme-bot", c17Card.includes("Connected as acme-bot"), c17Card);
  check("c17: member sees no token field, Replace, Remove, or Add repo",
    (await member.page.$("#ghToken")) === null &&
    (await member.page.$('[data-act="gh-replace"]')) === null &&
    (await member.page.$('[data-act="gh-remove"]')) === null &&
    (await member.page.$("#repoForm")) === null &&
    !c17Main.includes("Add and check"));
  await (await member.page.$('[data-testid="gh-card"]')).screenshot({ path: shots.c17 });
  check("member: no console or API errors", member.errors.length === 0, member.errors.join(" | "));
  await member.ctx.close();

  // ---- c18: Olive (owner of main / instance #1) sees machine login only ----
  const inst1 = await login("olive");
  await inst1.page.goto(`${info.url}/#/all/settings/sources`, { waitUntil: "networkidle" });
  await inst1.page.waitForSelector('[data-testid="gh-card"]');
  const c18Card = await inst1.page.innerText('[data-testid="gh-card"]');
  check("c18: instance #1 shows machine's GitHub login line",
    c18Card.includes("Machine login") && c18Card.includes("machine’s GitHub login"), c18Card);
  check("c18: instance #1 has no token form and no per-repo token errors",
    (await inst1.page.$("#ghToken")) === null &&
    (await inst1.page.$("#repoForm")) === null &&
    !c18Card.includes("Token cannot see it"));
  check("c18: no console or API errors", inst1.errors.length === 0, inst1.errors.join(" | "));
  await inst1.ctx.close();

  // ---- c16: Ann removes token -> Pipeline & Factory show no data with reason ----
  const ann2 = await login("ann");
  await ann2.page.goto(`${info.url}/i/acme-studio/#/all/settings/sources`, { waitUntil: "networkidle" });
  await ann2.page.waitForSelector('[data-act="gh-remove"]');
  await ann2.page.click('[data-act="gh-remove"]');
  await ann2.page.waitForSelector('[data-testid="gh-removed"]');
  await ann2.page.evaluate(() => { location.hash = "#/all/ship/intake/queue"; });
  await ann2.page.waitForSelector('[data-testid="gh-nodata"]');
  check("c16: Intake queue shows no-GitHub-access reason",
    (await ann2.page.innerText('[data-testid="gh-nodata"]')).includes("has no GitHub access"));
  await ann2.page.evaluate(() => { location.hash = "#/all/factory/spend/by-pr"; });
  await ann2.page.waitForSelector('[data-testid="gh-nodata"]');
  check("c16: By PR & issue shows no-GitHub-access reason",
    (await ann2.page.innerText('[data-testid="gh-nodata"]')).includes("has no GitHub access"));
  check("ann2: no console or API errors", ann2.errors.length === 0, ann2.errors.join(" | "));
  await ann2.ctx.close();

  // 390px mobile layout check
  const mobile = await login("ann", 390, 800);
  await mobile.page.goto(`${info.url}/i/acme-studio/#/all/settings/sources`, { waitUntil: "networkidle" });
  await mobile.page.waitForSelector('[data-testid="gh-card"] #ghToken');
  const overflow = await mobile.page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check("390 px: no horizontal overflow on Products & sources", overflow <= 0, String(overflow));
  check("390 px: no console or API errors", mobile.errors.length === 0, mobile.errors.join(" | "));
  await mobile.ctx.close();
} catch (err) {
  problems.push(`test crashed: ${err.stack || err}`);
}

await browser.close();
cleanup();
console.log(`${checks} checks`);
console.log(`Screenshots: ${Object.values(shots).join(", ")}`);
if (problems.length) {
  console.error(`${problems.length} problem(s):\n- ${problems.join("\n- ")}`);
  process.exit(1);
}
console.log("OK");
