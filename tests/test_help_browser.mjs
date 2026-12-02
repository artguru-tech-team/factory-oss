// Playwright browser test for Unit 4:
// - One floating #tip element on hover & keyboard focus, hides on Escape/blur/mouseleave, clamped at 390 px
// - Escape still closes open drawers after/while hiding #tip
// - "How to read this page" banner on all non-placeholder routes, absent on marked stubs,
//   Got it / header restore link, reload persistence, localStorage-throwing fallback
// - "Measured" labels with source tooltips on burn-up, weekly velocity bars, and token chart
// - Full-route visible-number audit across every route (acme and all)
//
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_help_browser.mjs

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const playwrightPath = process.env.PLAYWRIGHT;
if (!playwrightPath) {
  console.error("Set PLAYWRIGHT to the path of playwright/index.mjs");
  process.exit(2);
}
let resolvedPlaywright = playwrightPath;
if (!resolvedPlaywright.endsWith(".mjs") && !resolvedPlaywright.endsWith(".js")) {
  resolvedPlaywright = path.join(resolvedPlaywright, "index.mjs");
}
const { chromium } = await import(resolvedPlaywright);

const serverProc = spawn("python3", [path.join(__dirname, "setup_help_browser.py")], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONPATH: repoRoot },
  stdio: ["ignore", "pipe", "inherit"],
});

const serverInfo = await new Promise((resolve, reject) => {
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
});

const cleanup = () => { try { serverProc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
process.on("SIGINT", () => { cleanup(); process.exit(1); });
process.on("SIGTERM", () => { cleanup(); process.exit(1); });

const url = serverInfo.url;
console.log(`Help test environment ready at ${url}`);

let passed = 0, failed = 0;
const failures = [];
function check(ok, msg) {
  if (ok) passed++;
  else { failed++; failures.push(msg); console.error(`  FAIL: ${msg}`); }
}

const browser = await chromium.launch({ headless: true });

async function newPage(vp = { width: 1280, height: 900 }, initScript = null) {
  const ctx = await browser.newContext({ viewport: vp });
  if (initScript) await ctx.addInitScript(initScript);
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(`pageerror: ${e.message}`));
  page.on("console", m => { if (m.type() === "error") errors.push(`console.error: ${m.text()}`); });
  return { ctx, page, errors };
}

async function waitStable(page) {
  await page.waitForSelector("#main", { timeout: 5000 });
  await page.waitForTimeout(250);
}

try {
  // ---- 1. Tooltip behavior on hover, focus, blur, mouseleave, Escape (including drawer) & 390px clamping ----
  {
    const { ctx, page, errors } = await newPage({ width: 1280, height: 900 });
    await page.goto(url + "#/acme/projects/sprint/board", { waitUntil: "networkidle" });
    await waitStable(page);

    // Focus shows #tip with exact data-tip text
    const rule = page.locator('[data-sprint-col="Proto"] h3 .rule');
    const ruleTip = await rule.getAttribute("data-tip");
    await rule.focus();
    await page.waitForTimeout(50);
    const onFocus = await page.evaluate(() => {
      const t = document.getElementById("tip");
      return { hidden: t.hidden, text: t.textContent };
    });
    check(!onFocus.hidden && onFocus.text === ruleTip && ruleTip.includes("Proto:"), "focus shows #tip with right text");

    // Blur hides #tip
    await rule.evaluate(el => el.blur());
    await page.waitForTimeout(50);
    check(await page.evaluate(() => document.getElementById("tip").hidden), "blur hides #tip");

    // Hover shows #tip, Escape hides #tip
    await rule.hover();
    await page.waitForTimeout(50);
    check(await page.evaluate(() => !document.getElementById("tip").hidden), "hover shows #tip");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(50);
    check(await page.evaluate(() => document.getElementById("tip").hidden), "Escape hides #tip");

    // Escape closes #drawer even when a tooltip inside #drawer is active
    await page.goto(url + "#/p/acme-build", { waitUntil: "networkidle" });
    await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
    const innerTipEl = page.locator("#drawer [data-tip]").first();
    await innerTipEl.hover();
    await page.waitForTimeout(50);
    check(await page.evaluate(() => !document.getElementById("tip").hidden), "hover inside open dialog renders visible #tip");
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector("#drawer").open, null, { timeout: 5000 });
    check(await page.evaluate(() => document.getElementById("tip").hidden && !document.querySelector("#drawer").open),
      "Escape closes open drawer and hides active #tip in one press");

    // 390 px clamping: hover / focus an edge element and ensure #tip stays within [0, 390]
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(url + "#/acme/projects/cards", { waitUntil: "networkidle" });
    await waitStable(page);
    const tipHandles = await page.locator("#main [data-tip], #bottombar [data-tip]").evaluateAll(els =>
      els.slice(0, 12).map((el, idx) => { el.dataset.tmpTipIdx = String(idx); return idx; })
    );
    let allInside = true;
    for (const idx of tipHandles) {
      const loc = page.locator(`[data-tmp-tip-idx="${idx}"]`);
      if (!(await loc.isVisible().catch(() => false))) continue;
      await loc.scrollIntoViewIfNeeded().catch(() => {});
      await loc.hover().catch(() => {});
      await page.waitForTimeout(30);
      const box = await page.evaluate(() => {
        const t = document.getElementById("tip");
        if (t.hidden) return null;
        const r = t.getBoundingClientRect();
        return { left: r.left, right: r.right, iw: window.innerWidth };
      });
      if (box && (box.left < 0 || box.right > box.iw)) allInside = false;
    }
    check(allInside, "floating #tip stays inside 390px viewport");
    check(errors.length === 0, `tooltip test runtime errors: ${errors.join("; ")}`);
    await ctx.close();
  }

  // ---- 2. "How to read this page" banner across every route, dismiss/restore, reload & storage-throwing ----
  {
    const { ctx, page, errors } = await newPage({ width: 1280, height: 900 });
    await page.goto(url, { waitUntil: "networkidle" });
    await waitStable(page);

    const routes = await page.evaluate(() => {
      const list = [];
      for (const [g, G] of Object.entries(GROUPS)) {
        const p = G.prod ? "acme" : "all";
        for (const t of G.tabs) {
          const secs = t[3];
          if (secs && secs.length) {
            for (const s of secs) list.push({ p, g, t: t[0], s: s[0], marked: Boolean(t[2] || s[2]), hash: hrefOf(p, g, t[0], s[0]) });
          } else {
            list.push({ p, g, t: t[0], s: null, marked: Boolean(t[2]), hash: hrefOf(p, g, t[0], null) });
          }
        }
      }
      return list;
    });

    for (const r of routes) {
      await page.goto(url + r.hash, { waitUntil: "networkidle" });
      await waitStable(page);
      const st = await page.evaluate(() => ({
        hasBanner: Boolean(document.querySelector("#main .how-banner")),
        bannerText: document.querySelector("#main .how-banner")?.textContent?.trim() || "",
        hasStub: Boolean(document.querySelector("#main .stub-card")),
      }));
      if (r.marked) {
        check(!st.hasBanner && st.hasStub, `marked route ${r.hash} shows stub and no How-to-read banner`);
      } else {
        check(st.hasBanner && st.bannerText.includes("How to read this page."), `non-marked route ${r.hash} shows How-to-read banner`);
      }
    }

    // Got it -> #howRestoreBtn -> reload -> restore
    await page.goto(url + "#/acme/projects/cards", { waitUntil: "networkidle" });
    await waitStable(page);
    await page.click('[data-how-off="projects/cards"]');
    await page.waitForTimeout(50);
    const afterOff = await page.evaluate(() => ({
      banner: Boolean(document.querySelector("#main .how-banner")),
      restoreHidden: document.getElementById("howRestoreBtn").hidden,
    }));
    check(!afterOff.banner && !afterOff.restoreHidden, "Got it hides banner and reveals header restore link");

    await page.reload({ waitUntil: "networkidle" });
    await waitStable(page);
    const afterReload = await page.evaluate(() => ({
      banner: Boolean(document.querySelector("#main .how-banner")),
      restoreHidden: document.getElementById("howRestoreBtn").hidden,
    }));
    check(!afterReload.banner && !afterReload.restoreHidden, "dismissed How-to-read banner persists across reload");

    await page.click("#howRestoreBtn");
    await page.waitForTimeout(50);
    const afterRestore = await page.evaluate(() => ({
      banner: Boolean(document.querySelector("#main .how-banner")),
      restoreHidden: document.getElementById("howRestoreBtn").hidden,
    }));
    check(afterRestore.banner && afterRestore.restoreHidden, "header restore link brings back banner and hides link");
    check(errors.length === 0, `banner route test errors: ${errors.join("; ")}`);
    await ctx.close();
  }

  // Throwing localStorage still works in memory
  {
    const throwStorageInit = () => {
      Object.defineProperty(window, "localStorage", {
        get() {
          return {
            getItem() { throw new Error("storage blocked"); },
            setItem() { throw new Error("storage blocked"); },
            removeItem() { throw new Error("storage blocked"); },
          };
        },
      });
    };
    const { ctx, page, errors } = await newPage({ width: 1280, height: 900 }, throwStorageInit);
    await page.goto(url + "#/acme/projects/sprint/board", { waitUntil: "networkidle" });
    await waitStable(page);
    check(await page.locator("#main .how-banner").count() === 1, "banner renders even when localStorage throws");
    await page.click('[data-how-off="projects/sprint/board"]');
    await page.waitForTimeout(50);
    check((await page.locator("#main .how-banner").count()) === 0 && !(await page.locator("#howRestoreBtn").isHidden()),
      "Got it + restore link still work in memory when localStorage throws");
    await page.click("#howRestoreBtn");
    await page.waitForTimeout(50);
    check((await page.locator("#main .how-banner").count()) === 1, "restore link works when localStorage throws");
    check(errors.length === 0, `throwing storage errors: ${errors.join("; ")}`);
    await ctx.close();
  }

  // ---- 3. "Measured" labels with source tooltips on burn-up, velocity bars, and token chart ----
  {
    const { ctx, page, errors } = await newPage({ width: 1280, height: 900 });
    await page.goto(url + "#/acme/projects/cards", { waitUntil: "networkidle" });
    await waitStable(page);
    const cardsMeasured = await page.evaluate(() => ({
      burn: document.querySelector(".prod-graph .measured-lbl")?.getAttribute("data-tip") || "",
      vel: document.querySelector(".vel-h .measured-lbl")?.getAttribute("data-tip") || "",
    }));
    check(cardsMeasured.burn.includes("Measured from real data:"), `burn-up shows Measured with source tooltip (${cardsMeasured.burn})`);
    check(cardsMeasured.vel.includes("Measured from real data:"), `weekly velocity shows Measured with source tooltip (${cardsMeasured.vel})`);

    await page.goto(url + "#/all/usage/tokens/by-day", { waitUntil: "networkidle" });
    await waitStable(page);
    const tokMeasured = await page.evaluate(() =>
      document.querySelector(".chart-panel .measured-lbl")?.getAttribute("data-tip") || ""
    );
    check(tokMeasured.includes("Measured from real data:"), `token chart shows Measured with source tooltip (${tokMeasured})`);
    check(cardsMeasured.burn.includes("forecast"), `burn-up label says the dashed line is a forecast (${cardsMeasured.burn})`);

    // estimated cost is never labelled Measured
    await page.goto(url + "#/all/usage/spend", { waitUntil: "networkidle" });
    await waitStable(page);
    const spendLbls = await page.evaluate(() => [...document.querySelectorAll("#main .measured-lbl")].map(e => e.textContent));
    check(spendLbls.length > 0 && spendLbls.every(t => t === "Estimated"), `spend labels are all Estimated (${spendLbls.join(",")})`);
    const spendBudgets = await page.evaluate(() => {
      const text = document.querySelector("#main")?.textContent || "";
      const mapRow = (r, key) => ({
        id: r.dataset[key],
        status: r.dataset.budgetStatus,
        barBg: getComputedStyle(r.querySelector(".budget-bar i")).backgroundColor,
        barTip: r.querySelector(".budget-bar")?.getAttribute("data-tip") || "",
        numTips: [...r.querySelectorAll(".budget-nums [data-tip]")].map(el => el.getAttribute("data-tip") || ""),
        numsCount: [...r.querySelectorAll(".budget-nums span")].filter(el => /\d/.test(el.textContent || "")).length,
      });
      const rows = [...document.querySelectorAll("#main [data-budget-product]")].map(r => mapRow(r, "budgetProduct"));
      const accountRows = [...document.querySelectorAll("#main [data-budget-account]")].map(r => mapRow(r, "budgetAccount"));
      const cs = getComputedStyle(document.documentElement);
      return { text, rows, accountRows, green: cs.getPropertyValue("--green").trim(), orange: cs.getPropertyValue("--orange").trim(), red: cs.getPropertyValue("--red").trim() };
    });
    check(!spendBudgets.text.includes("are planned"), "spend tab removed planned budgets note");
    const byProd = Object.fromEntries(spendBudgets.rows.map(r => [r.id, r]));
    check(byProd.acme?.status === "ok" && byProd.beta?.status === "warn" && byProd.delta?.status === "cap",
      `spend budget statuses ok/warn/cap (${JSON.stringify(spendBudgets.rows)})`);
    check(byProd.beta?.barBg !== byProd.acme?.barBg && byProd.delta?.barBg !== byProd.beta?.barBg && byProd.delta?.barTip.length > 0,
      `spend budget bars use distinct status colours and tooltips (${JSON.stringify(spendBudgets.rows)})`);
    const byAcct = Object.fromEntries(spendBudgets.accountRows.map(r => [r.id, r]));
    check(byAcct["acct-ok"]?.status === "ok" && byAcct["acct-warn"]?.status === "warn" && byAcct["acct-cap"]?.status === "cap",
      `account budget statuses ok/warn/cap (${JSON.stringify(spendBudgets.accountRows)})`);
    check(byAcct["acct-warn"]?.barBg !== byAcct["acct-ok"]?.barBg && byAcct["acct-cap"]?.barBg !== byAcct["acct-warn"]?.barBg && byAcct["acct-cap"]?.barTip.length > 0,
      `account budget bars use distinct status colours and tooltips (${JSON.stringify(spendBudgets.accountRows)})`);
    check(spendBudgets.accountRows.every(r => r.numTips.length === r.numsCount && r.numTips.every(t => t.length > 0)),
      `account budget numbers all have tooltips (${JSON.stringify(spendBudgets.accountRows)})`);
    if (process.env.ACCOUNT_BUDGET_SHOT) {
      fs.mkdirSync(path.dirname(process.env.ACCOUNT_BUDGET_SHOT), { recursive: true });
      await page.locator("#main [data-budget-section]").scrollIntoViewIfNeeded();
      await page.screenshot({ path: process.env.ACCOUNT_BUDGET_SHOT, fullPage: true });
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await waitStable(page);
    const spend390 = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      acctCount: document.querySelectorAll("#main [data-budget-account]").length,
    }));
    check(spend390.acctCount === 3 && spend390.overflow <= 0, `account budgets at 390px render cleanly without horizontal overflow (${JSON.stringify(spend390)})`);
    await page.setViewportSize({ width: 1280, height: 900 });

    // Change control on budget row: open, error on invalid input, Save raises cap, Clear removes cap
    if (await page.locator('[data-budget-account="acct-cap"] [data-budget-edit]').count() > 0) {
      await page.click('[data-budget-account="acct-cap"] [data-budget-edit]');
      await waitStable(page);
      const beforeNegErr = errors.length;
      await page.fill("#bgt-amt", "-5");
      await page.click('[data-budget-account="acct-cap"] [type="submit"]');
      await waitStable(page);
      while (errors.length > beforeNegErr && /status of 400/.test(errors[errors.length - 1])) errors.pop();
      const bgtErr = await page.locator('[data-budget-account="acct-cap"] .budget-err').textContent();
      check(Boolean(bgtErr && bgtErr.includes(">= 0")), `budget Change shows error on failure (${bgtErr})`);
      await page.fill("#bgt-amt", "250");
      await page.click('[data-budget-account="acct-cap"] [type="submit"]');
      await waitStable(page);
      const raisedStatus = await page.locator('[data-budget-account="acct-cap"]').getAttribute("data-budget-status");
      check(raisedStatus === "ok", `budget Change Save raises account cap from cap -> ok (${raisedStatus})`);
      await page.click('[data-budget-account="acct-cap"] [data-budget-edit]');
      await waitStable(page);
      await page.click('[data-budget-account="acct-cap"] [data-budget-clear]');
      await waitStable(page);
      const clearedStatus = await page.locator('[data-budget-account="acct-cap"]').getAttribute("data-budget-status");
      check(clearedStatus === "unbounded", `budget Change Clear removes account cap -> unbounded (${clearedStatus})`);
    }

    // lifecycle stage dots: named, not one tab stop each
    await page.goto(url + "#/all/projects/lifecycle/stages", { waitUntil: "networkidle" });
    await waitStable(page);
    const dots = await page.evaluate(() => {
      const d = [...document.querySelectorAll("#main .pm-st")];
      return { n: d.length, tabbable: d.filter(e => e.hasAttribute("tabindex")).length, named: d.filter(e => e.getAttribute("aria-label")).length };
    });
    check(dots.n > 0 && dots.tabbable === 0 && dots.named === dots.n, `lifecycle dots named and not tab stops (${JSON.stringify(dots)})`);

    // mkBadge on placeholder card and Coverage carries its own tooltip
    await page.goto(url + "#/acme/projects/suggestions", { waitUntil: "networkidle" });
    await waitStable(page);
    const stubMk = await page.evaluate(() => document.querySelector("#main .stub-card .mk")?.getAttribute("data-tip") || "");
    check(stubMk.includes("In build:"), `placeholder card mkBadge has its own tooltip (${stubMk})`);

    await page.goto(url + "#/all/settings/coverage", { waitUntil: "networkidle" });
    await waitStable(page);
    const covMk = await page.evaluate(() => {
      const badges = [...document.querySelectorAll("#main .panel .mk")];
      return { n: badges.length, tipped: badges.filter(b => b.hasAttribute("data-tip")).length };
    });
    check(covMk.n > 0 && covMk.tipped === covMk.n, `Coverage mkBadge pills all have tooltips (${JSON.stringify(covMk)})`);

    // Features flow view is populated with followed features
    await page.goto(url + "#/acme/projects/lifecycle/flow", { waitUntil: "networkidle" });
    await waitStable(page);
    const flowCount = await page.locator("#main .ff-f").count();
    check(flowCount >= 5, `Features flow view renders seeded features (${flowCount})`);
    check(errors.length === 0, `measured labels errors: ${errors.join("; ")}`);
    await ctx.close();
  }

  // ---- 3b. Keyboard focus that scrolls the page keeps the tooltip ----
  {
    const { ctx, page, errors } = await newPage({ width: 1280, height: 500 });
    await page.goto(url + "#/all/projects/lifecycle/stages", { waitUntil: "networkidle" });
    await waitStable(page);
    const res = await page.evaluate(async () => {
      const els = [...document.querySelectorAll("#main [data-tip][tabindex='0']")];
      const el = els.reverse().find(e => e.getBoundingClientRect().top > innerHeight);
      if (!el) return { found: false };
      el.focus(); // focusing scrolls it into view
      await new Promise(r => setTimeout(r, 150));
      return { found: true, scrolled: scrollY > 0 || document.querySelector("#main").scrollTop > 0, visible: !document.getElementById("tip").hidden };
    });
    check(res.found && res.visible, `tooltip stays after focus scrolls the page (${JSON.stringify(res)})`);
    // scrolling the focused target off screen hides the tip instead of pinning it to the edge
    await page.mouse.wheel(0, -5000);
    await page.waitForTimeout(200);
    const off = await page.evaluate(() => {
      const r = document.activeElement.getBoundingClientRect();
      return { offScreen: r.top >= innerHeight || r.bottom <= 0, tipHidden: document.getElementById("tip").hidden };
    });
    check(!off.offScreen || off.tipHidden, `tip hidden once the focused target leaves the screen (${JSON.stringify(off)})`);
    check(errors.length === 0, `focus scroll errors: ${errors.join("; ")}`);
    await ctx.close();
  }

  // ---- 4. Visible-number audit across EVERY route and drawer (1280px & 390px) ----
  {
    // Explicit short allowlist with reasons for non-metric text containing digits:
    const AUDIT_ALLOWLIST = [
      { id: "how-banner", reason: "How-to-read banner prose explains thresholds/windows in plain words", match: h => h.inBanner },
      { id: "static-docs", reason: "Static stub cards, rule lists, formula notes, empty-state explanations, and Coverage reference table", match: h => h.inStaticDoc },
      { id: "axis-ticks", reason: "SVG chart axis scale/date tick marks (series bars/points carry tooltips)", match: h => h.inSvgText && (/^\d+[kKmMbB]?$/.test(h.txt) || /^\d{1,2}\s+[A-Z][a-z]{2}$/.test(h.txt) || h.txt === "14 days ago" || h.txt === "0") },
      { id: "step-prefix", reason: "Ordinal step prefix 1.-6. on Release Comms workflow tabs", match: h => h.inStep && /^[1-6]\.$/.test(h.txt) },
      { id: "kbd-hint", reason: "Keyboard shortcut keycap glyph (e.g. j/k/1-4)", match: h => h.inKbd },
      { id: "model-or-id", reason: "Model versions (e.g. claude-sonnet-4-6), PR/Issue/Roadmap IDs (#12, ACME-1), and release/card prose titles", match: h => h.inIdOrTitle || /^#\d+$/.test(h.txt) || /^PR #\d+$/.test(h.txt) || /^\d{4}-\d{2}-\d{2}$/.test(h.txt) },
    ];

    async function collectHits(page, label, rootSelectors) {
      return page.evaluate(({ lbl, sels }) => {
        const res = [];
        const roots = sels.map(s => document.querySelector(s)).filter(Boolean);
        for (const root of roots) {
          const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
          let node;
          while ((node = w.nextNode())) {
            const txt = (node.nodeValue || "").trim();
            if (!txt || !/\d/.test(txt)) continue;
            const el = node.parentElement;
            if (!el || el.closest("script, style, textarea, [hidden], #tip, #refresh")) continue;
            const cs = getComputedStyle(el);
            if (cs.display === "none" || cs.visibility === "hidden") continue;
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;

            // Walk close non-container ancestors up to 4 levels
            let cur = el, tip = null;
            for (let k = 0; k < 5 && cur && cur !== root; k++) {
              if (cur.hasAttribute("data-tip")) { tip = cur.getAttribute("data-tip"); break; }
              if (cur.matches("section, article.card, table, main, nav, body")) break;
              cur = cur.parentElement;
            }
            if (tip) continue;

            const cls = [el.tagName, el.className || "", el.parentElement?.className || ""].join("|");
            const inBanner = Boolean(el.closest(".how-banner"));
            const inStaticDoc = Boolean(el.closest(".stub-what, .stub-card dd, .cov-desc, .unmetered-banner, #boardRules, .pm-why, .pm-grp > .why, .as-note, .cov-note, .rc-rules-list, .pm-lead, .pm-rule .w, .gr-card.n > .fog, .og-center, .asknote, .ev-note")) || (el.closest(".banner") && !el.closest(".banner.warn, .banner.stop")) || /^(No quota errors in the last 24 hours\.|Per-product monthly budgets,|From jobs\.json:|record every start)/.test(txt);
            const inSvgText = Boolean(el.closest("svg text"));
            const inStep = Boolean(el.closest(".rc-screen-btn > span:first-child"));
            const inKbd = Boolean(el.closest(".kbd"));
            const inIdOrTitle = Boolean(el.closest(".pm-tag, .mdl, .via, .cov-page, .rc-changelog-item, .rc-email-body, .rc-storyboard-card, .ib-body .opt > span, .upd .txt, .update p, .card-h .nm, .bcard .t, .row .t, .rc .nm, .ib-row .t, .ib-row .s, .ib-msg .row > .fog, .ib-msg [data-lm-send], .ctx, .ib-body .why, .og-job, .og-it .tx, .skill-desc, .gr-trace, .gr-tbl .gr-log, .as-sess .agent, #boardDwTitle, label[for=\"apAddThread\"], .so-pre")) || (el.matches(".mono.fog") && /claude|gpt|opus|sonnet|gemini/i.test(txt));
            res.push({ hash: lbl, txt: txt.slice(0, 80), cls: cls.slice(0, 70), inBanner, inStaticDoc, inSvgText, inStep, inKbd, inIdOrTitle });
          }
        }
        return res;
      }, { lbl: label, sels: rootSelectors });
    }

    async function runAuditPass(vp) {
      const tag = `${vp.width}px`;
      const { ctx, page, errors } = await newPage(vp);
      await page.goto(url, { waitUntil: "networkidle" });
      await waitStable(page);

      const routePaths = await page.evaluate(() => {
        const out = [];
        for (const [g, G] of Object.entries(GROUPS)) {
          const prods = G.prod ? ["acme", "all"] : ["all"];
          for (const p of prods) {
            for (const t of G.tabs) {
              const secs = t[3];
              if (secs && secs.length) {
                for (const s of secs) out.push(hrefOf(p, g, t[0], s[0]));
              } else {
                out.push(hrefOf(p, g, t[0], null));
              }
            }
          }
        }
        return out;
      });

      const unexpected = [];
      const record = hits => {
        for (const h of hits) {
          if (!AUDIT_ALLOWLIST.some(r => r.match(h))) unexpected.push(h);
        }
      };

      for (const hash of routePaths) {
        await page.goto(url + hash, { waitUntil: "networkidle" });
        await waitStable(page);
        record(await collectHits(page, `${tag} ${hash}`, ["#main", "#side", "#bottombar"]));
      }

      // Expanded inline inbox item & growth "Why?"
      await page.goto(url + "#/all/inbox/waiting", { waitUntil: "networkidle" });
      await waitStable(page);
      await page.locator("#main .ib-row").first().click();
      await page.waitForTimeout(80);
      record(await collectHits(page, `${tag} #/all/inbox/waiting[expanded]`, ["#main"]));

      await page.goto(url + "#/all/agents/growth/exps", { waitUntil: "networkidle" });
      await waitStable(page);
      await page.locator('#main [data-gr="why"]').first().click();
      await page.waitForTimeout(80);
      record(await collectHits(page, `${tag} #/all/agents/growth/exps[why]`, ["#main"]));

      // Project drawers (build, loop, run, done, proto, rev, sprint) + nested Assign & New Feature dialogs
      for (const routeHash of [
        "#/acme/projects/cards/acme-build",
        "#/acme/projects/cards/acme-loop",
        "#/acme/projects/cards/acme-run",
        "#/acme/projects/cards/acme-done",
        "#/acme/projects/cards/acme-proto",
        "#/acme/projects/cards/acme-rev",
        "#/acme/projects/sprint/board/acme-build",
      ]) {
        await page.goto(url + routeHash, { waitUntil: "networkidle" });
        await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
        await page.waitForTimeout(100);
        record(await collectHits(page, `${tag} ${routeHash}[#drawer]`, ["#drawer"]));
      }

      async function auditDrawer(trigger, waitSel, label, rootSel, closeSel) {
        await page.locator(trigger).first().click();
        await page.waitForSelector(waitSel, { timeout: 5000 });
        await page.waitForTimeout(100);
        record(await collectHits(page, `${tag} ${label}`, [rootSel]));
        await page.locator(closeSel).first().click();
      }

      await page.goto(url + "#/acme/projects/cards/acme-build", { waitUntil: "networkidle" });
      await page.waitForSelector("#drawer[open] .pp-title", { timeout: 5000 });
      await auditDrawer('#drawer [data-assign="acme-build"]', "#assignDrawer[open]", "#assignDrawer", "#assignDrawer", "#asClose");
      await auditDrawer('#drawer [data-ff-new="acme-build"]', "#ffDlg[open]", "#ffDlg", "#ffDlg", "#ffDlg [data-ff-cancel]");

      // Roadmap card drawer
      await page.goto(url + "#/acme/projects/board/lanes", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer("#main .rc", "#layer .rm-drawer", ".rm-drawer", "#layer .rm-drawer", "#layer .rm-drawer [data-close]");

      // Prototype drawer
      await page.goto(url + "#/acme/projects/prototypes", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer("#main [data-popen] .nm", "#protoDrawer[open]", "#protoDrawer", "#protoDrawer", "#protoDwClose");

      // Intake board card drawer
      await page.goto(url + "#/acme/ship/intake/queue", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer("#main [data-bcard]", "#boardDrawer[open]", "#boardDrawer", "#boardDrawer", "#boardDwClose");

      // Ship PRs pipeline & list drawers (#panel)
      await page.goto(url + "#/acme/ship/prs/pipeline", { waitUntil: "networkidle" });
      await waitStable(page);
      for (const st of ["dev", "rel", "prod"]) {
        await auditDrawer(`#main .st[data-st="${st}"]`, "body.open #panel", `#panel[pipeline:${st}]`, "#panel", "#panel #x");
      }

      await page.goto(url + "#/acme/ship/prs/list", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer('#main [data-k]:not([data-k="bots"])', "body.open #panel", "#panel[pr]", "#panel", "#panel #x");

      // Agents > Roles org drawer (#ogDrawer)
      await page.goto(url + "#/all/agents/roles/chart", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer('#main [data-og-id="builder"]', "#ogDrawer.on", "#ogDrawer", "#ogDrawer", "#ogClose");

      // Autopilot drawers (edit, history, add)
      await page.goto(url + "#/all/agents/autopilot", { waitUntil: "networkidle" });
      await waitStable(page);
      await auditDrawer("#main [data-ap-edit]", "#apDrawer[open]", "#apDrawer[edit]", "#apDrawer", "#apDwClose");
      await auditDrawer("#main [data-ap-row] td", "#apDrawer[open]", "#apDrawer[hist]", "#apDrawer", "#apDwClose");
      await auditDrawer("#main [data-ap-add]", "#apDrawer[open]", "#apDrawer[add]", "#apDrawer", "#apDwClose");

      if (unexpected.length) {
        const byGroup = new Map();
        for (const u of unexpected) {
          const key = `${u.hash} | ${u.cls}`;
          if (!byGroup.has(key)) byGroup.set(key, { count: 0, sample: u.txt });
          byGroup.get(key).count++;
        }
        console.error(`[${tag}] Unexpected untipped numeric elements (${unexpected.length} total, ${byGroup.size} unique route+element):`);
        for (const [k, v] of byGroup) console.error(`  ${k} (${v.count}x) -> ${JSON.stringify(v.sample)}`);
      }
      check(unexpected.length === 0, `${tag} visible-number audit found ${unexpected.length} untipped number(s)`);
      check(errors.length === 0, `${tag} audit runtime errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    await runAuditPass({ width: 1280, height: 900 });
    await runAuditPass({ width: 390, height: 844 });
  }
} finally {
  await browser.close().catch(() => {});
  cleanup();
}

console.log(`\nhelp browser test: ${passed}/${passed + failed} checks passed`);
if (failed) {
  console.error("help browser test failures:\n - " + failures.join("\n - "));
  process.exit(1);
}
console.log("help browser test: no problems");
