// Playwright browser test for inbox context rendering (labelled links, bare links,
// GitHub pull/issue short form, trailing punctuation, unsafe URL schemes, HTML escaping,
// and long-URL wrapping at 1280 px and 390 px with no horizontal overflow).
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs [SHOTS_DIR=/path/to/shots] node tests/test_inbox_links_browser.mjs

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
if (!playwrightPath.endsWith(".mjs") && !playwrightPath.endsWith(".js")) {
  playwrightPath = path.join(playwrightPath, "index.mjs");
}
const { chromium } = await import(playwrightPath);

const shotsDir = process.env.SHOTS_DIR || "";
if (shotsDir) fs.mkdirSync(shotsDir, { recursive: true });

const proc = spawn("python3", [path.join(__dirname, "setup_inbox_links_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);

const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", chunk => {
    buf += chunk.toString();
    const idx = buf.indexOf("\n");
    if (idx !== -1) {
      try { resolve(JSON.parse(buf.slice(0, idx))); } catch (err) { reject(err); }
    }
  });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
});

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => {
  if (!ok) problems.push(`${name}: ${extra}`);
  else console.log(`  ok  ${name}`);
};

try {
  for (const [label, width, height, shotSuffix] of [
    ["desktop-1280", 1280, 900, "1280"],
    ["mobile-390", 390, 844, "390"],
  ]) {
    const page = await browser.newPage({ viewport: { width, height } });
    const errors = [];
    page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
    page.on("pageerror", e => errors.push(e.message));
    page.on("dialog", d => { errors.push(`unexpected dialog: ${d.message()}`); d.dismiss(); });

    await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "networkidle" });
    await page.waitForSelector(`[data-lever="${info.digestId}"]`);

    // 1. Support digest item
    await page.click(`[data-lever="${info.digestId}"]`);
    await page.waitForSelector(`[data-form="${info.digestId}"] .ctx`);
    const digestState = await page.evaluate(id => {
      const ctx = document.querySelector(`[data-form="${id}"] .ctx`);
      return {
        text: ctx.innerText,
        links: [...ctx.querySelectorAll("a")].map(a => ({
          text: a.textContent, href: a.getAttribute("href"),
          target: a.getAttribute("target"), rel: a.getAttribute("rel"),
        })),
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    }, info.digestId);

    const exLinks = digestState.links.filter(l => l.href && l.href.startsWith("https://chat.example.com/"));
    check(`${label} digest has 3 labelled example links`, exLinks.length === 3, JSON.stringify(exLinks));
    check(`${label} digest links show comma example label + host in parens`,
      ["Export billing CSV, example 1", "Export billing CSV, example 2", "Order tracking broken, example 1"]
        .every(lbl => exLinks.some(l => l.text === `${lbl} (chat.example.com)`)), JSON.stringify(exLinks));
    check(`${label} digest links open safely in new tab`,
      exLinks.every(l => l.target === "_blank" && l.rel === "noopener noreferrer"), JSON.stringify(exLinks));
    check(`${label} digest text uses plain punctuation and true Next lines`,
      digestState.text.includes("1. Export billing CSV: 14 of 84 conversations") && !digestState.text.includes("—")
      && digestState.text.includes("Next: 3 or more tickets, so the PM may start a prototype on its next run.")
      && digestState.text.includes('Next: Covered by roadmap row "Order tracking status".')
      && digestState.text.includes("Next: No roadmap row matches it yet."), digestState.text);
    check(`${label} digest scrubs name and neutralizes model markdown link`,
      !digestState.text.includes("Pat Roe") && !digestState.links.some(l => (l.href || "").includes("evil.example")),
      JSON.stringify(digestState));
    check(`${label} digest has no overflow`, digestState.overflow <= 0, `overflow=${digestState.overflow}`);
    if (shotsDir) await page.screenshot({ path: path.join(shotsDir, `support-digest-${shotSuffix}.png`) });

    // 2. Bare and labelled links item
    await page.click(`[data-lever="${info.linksId}"]`);
    await page.waitForSelector(`[data-form="${info.linksId}"] .ctx`);
    const linksState = await page.evaluate(id => {
      const ctx = document.querySelector(`[data-form="${id}"] .ctx`);
      return {
        text: ctx.innerText,
        anchors: [...ctx.querySelectorAll('a:not([href^="#/"])')].map(a => {
          const s = a.querySelector(".lnk-host");
          return {
            text: a.textContent, href: a.getAttribute("href"), title: a.getAttribute("title"),
            linkColor: getComputedStyle(a).color, hostColor: s ? getComputedStyle(s).color : null,
          };
        }),
        boldTags: ctx.querySelectorAll("b").length,
        imgTags: ctx.querySelectorAll("img").length,
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    }, info.linksId);

    const byHref = href => linksState.anchors.find(a => a.href === href);
    const labelled = byHref("https://docs.example.com/releases/checklist");
    check(`${label} labelled link shows label (host) in quieter colour, not double-linked, with title`,
      Boolean(labelled) && labelled.text === "Release checklist (docs.example.com)"
      && labelled.title === "https://docs.example.com/releases/checklist"
      && Boolean(labelled.hostColor) && labelled.hostColor !== labelled.linkColor
      && linksState.anchors.filter(a => a.href === "https://docs.example.com/releases/checklist").length === 1,
      JSON.stringify(linksState.anchors));
    check(`${label} every link in context has a non-empty title matching href`,
      linksState.anchors.length > 0 && linksState.anchors.every(a => a.title && a.title === a.href),
      JSON.stringify(linksState.anchors));

    check(`${label} labelled URL/domain/punctuated/bidi labels append real host`,
      [
        ["https://evil.example/phish", "https://good.example/ok (evil.example)"],
        ["https://phish.example/steal", "trusted.example (phish.example)"],
        ["https://evil.example/p1", "**paypal.com** (evil.example)"],
        ["https://evil.example/p2", "//paypal.com (evil.example)"],
        ["https://evil.example/p3", "support@paypal.com (evil.example)"],
        ["https://evil.example/p4", "PR:other/repo#99 (evil.example)"],
        ["https://github.com/evil/repo/pull/99", "good/repo#12 (evil/repo#99)"],
        ["https://safe.example/path", "Safe label (safe.example)"],
      ].every(([u, expected]) => byHref(u)?.text === expected),
      JSON.stringify(linksState.anchors));

    const sameHostA = byHref("https://docs.example.com/page");
    const realGhA = byHref("https://github.com/acme/app/pull/77");
    check(`${label} label equal to short target shown once`,
      sameHostA?.text === "docs.example.com" && !sameHostA?.hostColor
      && realGhA?.text === "acme/app#77" && !realGhA?.hostColor,
      JSON.stringify({ sameHostA, realGhA }));

    const bidiA = byHref("https://safe.example/path");
    check(`${label} bidi/format chars stripped from label`,
      Boolean(bidiA) && !bidiA.text.includes("\u202e") && !bidiA.text.includes("\u200b"), JSON.stringify(bidiA));

    check(`${label} credentials URLs and missing-host URLs never become links`,
      !linksState.anchors.some(a => /user|@evil|missing-host/.test(a.href || ""))
      && linksState.text.includes("[Creds](https://user:pass@evil.example/x)")
      && linksState.text.includes("https:///missing-host"), JSON.stringify(linksState.anchors));

    const hasVisitedRule = await page.evaluate(() => [...document.styleSheets].some(sh => {
      try { return [...sh.cssRules].some(r => r.selectorText?.includes(".ctx a:visited")); } catch (_) { return false; }
    }));
    check(`${label} .ctx a:visited rule defined`, hasVisitedRule, "missing .ctx a:visited CSS rule");

    const ghPr = byHref("https://github.com/acme/app/pull/42");
    const ghIssue = byHref("https://github.com/acme/app/issues/99");
    check(`${label} bare GitHub PR and issue short forms with trailing punct outside`,
      ghPr?.text === "acme/app#42" && ghPr?.title === "https://github.com/acme/app/pull/42"
      && linksState.text.includes("Link: acme/app#42.")
      && ghIssue?.text === "acme/app#99" && ghIssue?.title === "https://github.com/acme/app/issues/99"
      && linksState.text.includes("Issue: (acme/app#99)!"), JSON.stringify({ ghPr, ghIssue }));

    const longHref = "https://portal.example.com/reports/weekly/2026-12/summary/export-status-with-a-very-long-path?tab=details&filter=open";
    const longA = byHref(longHref);
    const parenA = byHref("https://example.org/docs/guide_(v2)");
    check(`${label} long bare URL shortened and balanced parens kept`,
      Boolean(longA) && longA.text.endsWith("…") && longA.text.length <= 48 && longA.title === longHref
      && linksState.text.includes(`${longA.text},`) && Boolean(parenA) && linksState.text.includes(`(${parenA.text}).`),
      JSON.stringify({ longA, parenA }));

    check(`${label} javascript: and data: URLs never become <a> and HTML is escaped`,
      !linksState.anchors.some(a => /^(javascript|data):/i.test(a.href || ""))
      && ["[Bad one](javascript:alert(1))", "[Bad two](javascript:void)", "[Bad three](data:text/html,hi)", "<img src=x onerror=alert(1)>"]
        .every(s => linksState.text.includes(s))
      && byHref("https://example.com/html")?.text === "<b>Bold label</b> (example.com)"
      && linksState.boldTags === 0 && linksState.imgTags === 0, JSON.stringify(linksState));

    check(`${label} long URL has no overflow`, linksState.overflow <= 0, `overflow=${linksState.overflow}`);
    check(`${label} no console/page/dialog errors`, errors.length === 0, errors.join(" | "));
    if (shotsDir) await page.screenshot({ path: path.join(shotsDir, `inbox-links-${shotSuffix}.png`) });

    // 3. Hostile strings cleaned by every public cleaner produce zero external <a> elements in renderContext
    await page.click(`[data-lever="${info.hostileId}"]`);
    await page.waitForSelector(`[data-form="${info.hostileId}"] .ctx`);
    const hostileState = await page.evaluate(id => {
      const ctx = document.querySelector(`[data-form="${id}"] .ctx`);
      return { text: ctx.innerText, anchorCount: ctx.querySelectorAll('a:not([href^="#/"])').length };
    }, info.hostileId);
    check(`${label} every public cleaner on hostile strings produces 0 external <a> elements`,
      hostileState.anchorCount === 0 && hostileState.text.includes("click here [url]"),
      JSON.stringify(hostileState));

    await page.close();
  }
} finally {
  await browser.close();
  cleanup();
}

if (problems.length) {
  console.error("FAILED:\n" + problems.join("\n"));
  process.exit(1);
}
console.log("inbox links browser test: ALL CHECKS PASSED");
