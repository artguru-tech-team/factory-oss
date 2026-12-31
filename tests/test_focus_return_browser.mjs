// Closing a drawer or dialog puts the keyboard back on what opened it, also when the page was redrawn behind it.
// Run: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_focus_return_browser.mjs
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.PLAYWRIGHT || "playwright");
const root = fileURLToPath(new URL("../", import.meta.url));
const proc = spawn("python3", ["tests/setup_help_browser.py"], { cwd: root, stdio: ["ignore", "pipe", "inherit"] });
let browser, failed = 0;

try {
  const { url } = JSON.parse(await new Promise((resolve, reject) => {
    createInterface({ input: proc.stdout }).once("line", resolve);
    proc.once("exit", code => reject(new Error(`setup exited early (${code})`)));
  }));
  browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(5000);
  const check = async (name, path, run) => {
    try {
      await page.goto("about:blank");
      await page.goto(url + "#/" + path, { waitUntil: "networkidle" });
      await run();
      console.log("ok  ", name);
    } catch (error) {
      failed++;
      console.log("FAIL", name, "\n    ", error.message.split("\n").slice(0, 3).join(" "));
    }
  };
  const where = () => page.evaluate(() => {
    const el = document.activeElement;
    return el === document.body ? "nothing" : el.outerHTML.slice(0, 120);
  });
  const focused = async locator => {
    await page.waitForTimeout(50); // "close" is sent a moment after the dialog is gone
    assert.ok(await locator.evaluate(el => el === document.activeElement), `the opener has focus, not ${await where()}`);
  };
  const redraw = () => page.evaluate(() => render());
  const escape = async dialog => {
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
  };
  // A card is one control itself, or holds a link with its name.
  const card = id => page.locator(`.card[data-open="${id}"][tabindex], .card[data-open="${id}"] a.nm`);
  const cards = "acme/pipeline/projects/cards";

  for (const [name, path, opener, dialog] of [
    ["a project card", cards, card("acme-build"), "#drawer"],
    ["a pull request's cost", "all/factory/spend/by-pr", page.locator("tr[data-pc-id]").first(), "#costDrawer"],
    ["a list beside Flow", "all/pipeline/flow/items", page.locator('#main .flow-bar [data-flow-side="sweep"]'), "#flowSide"],
    ["an autopilot row's Edit", "acme/agents/autopilot", page.locator('[data-ap-edit="acme-build"]'), "#apDrawer"],
  ]) {
    await check(`${name}: Escape goes back to it`, path, async () => {
      await opener.focus();
      await page.keyboard.press("Enter");
      await page.locator(dialog + "[open]").waitFor();
      await redraw();
      await escape(page.locator(dialog));
      await focused(opener);
      assert.equal(await page.locator("#tip").isVisible(), false, "no tooltip pops up");
    });
  }
  await check("a card opened with the mouse, twice: Escape goes back to it each time", "acme/pipeline/flow/intake", async () => {
    const issue = page.locator('[data-bcard="acme/web#32"]');
    const opener = page.locator('[data-bcard="acme/web#32"][tabindex], [data-bcard="acme/web#32"] [data-btitle]');
    for (let i = 0; i < 2; i++) {
      await issue.click({ position: { x: 4, y: 4 } });
      await page.locator("#boardDrawer[open]").waitFor();
      if (i) await redraw();
      await escape(page.locator("#boardDrawer"));
      await focused(opener);
    }
  });
  await check("a clicked button that the browser does not focus, as in Safari: goes back to it, not to its row", "acme/agents/autopilot", async () => {
    const edit = page.locator('[data-ap-edit="acme-build"]');
    await edit.evaluate(el => el.addEventListener("mousedown", e => { e.preventDefault(); el.closest("[tabindex]")?.focus(); }));
    await edit.click();
    await page.locator("#apDrawer[open]").waitFor();
    await redraw();
    await escape(page.locator("#apDrawer"));
    await focused(edit);
  });
  await check("a project opened from a card, then Next: Close goes back to that card", cards, async () => {
    await card("acme-build").focus();
    await page.keyboard.press("Enter");
    await page.locator("#drawer[open]").waitFor();
    const first = await page.locator("#dwTitle").textContent();
    await page.locator("#dwNext").click();
    await page.waitForFunction(t => document.querySelector("#dwTitle").textContent !== t, first);
    await page.locator("#dwClose").click();
    await page.locator("#drawer").waitFor({ state: "hidden" });
    await focused(card("acme-build"));
  });
  await check("a form from the New menu goes back to the New button", cards, async () => {
    await page.locator("#qaBtn").focus();
    await page.keyboard.press("Enter");
    await page.locator("#qaMenu .qa-it").first().waitFor();
    await page.keyboard.press("Enter");
    await page.locator("#qaDlg[open]").waitFor();
    await escape(page.locator("#qaDlg"));
    await focused(page.locator("#qaBtn"));
  });
  await check("the page does not scroll when a drawer closes", cards, async () => {
    await page.setViewportSize({ width: 1440, height: 400 });
    await card("acme-build").focus();
    await page.keyboard.press("Enter");
    await page.locator("#drawer[open]").waitFor();
    await page.evaluate(() => scrollTo(0, 0));
    await escape(page.locator("#drawer"));
    await focused(card("acme-build"));
    assert.equal(await page.evaluate(() => scrollY), 0);
    await page.setViewportSize({ width: 1440, height: 900 });
  });
  await check("after a click elsewhere on the page, an older control does not get the focus", cards, async () => {
    await page.locator("#qaBtn").focus();
    await page.locator("#title").click();
    await page.evaluate(() => { location.hash = "#/p/acme-build"; });
    await page.locator("#drawer[open]").waitFor();
    await escape(page.locator("#drawer"));
    await page.waitForTimeout(50);
    assert.equal(await where(), "nothing");
  });
  await check("focus that already moved somewhere else stays there", "acme/agents/autopilot", async () => {
    await page.locator('[data-ap-edit="acme-build"]').focus();
    await page.keyboard.press("Enter");
    await page.locator("#apDrawer[open]").waitFor();
    await page.evaluate(() => { closeApDrawer(); document.querySelector("#qaBtn").focus(); });
    await focused(page.locator("#qaBtn"));
  });
  await check("the same button in several rows: goes back to its own row", "all/pipeline/flow/items", async () => {
    await page.evaluate(() => {
      const rows = flowState().data.rows, row = { ...rows[0], type: "feature", stage: 0 };
      rows.unshift({ ...row, id: "idea-1" }, { ...row, id: "idea-2" });
      render();
    });
    const fit = page.locator('tr[data-flow-id="idea-2"] [data-flow-side="fit"]');
    await fit.focus();
    await page.keyboard.press("Enter");
    await page.locator("#flowSide[open]").waitFor();
    await page.evaluate(() => { flowState().data.rows.shift(); render(); });
    await escape(page.locator("#flowSide"));
    await focused(fit);
  });
  await check("a form opened with the N key does not go back to an older control", "acme/agents/autopilot", async () => {
    await page.locator('[data-ap-edit="acme-build"]').focus();
    await page.keyboard.press("Shift"); // the last control used
    await redraw();
    assert.equal(await where(), "nothing");
    await page.keyboard.press("n");
    await page.locator("#qaMenu .qa-it").first().waitFor();
    await page.keyboard.press("Enter");
    await page.locator("#qaDlg[open]").waitFor();
    await escape(page.locator("#qaDlg"));
    await page.waitForTimeout(50);
    assert.ok(!await page.locator('[data-ap-edit="acme-build"]').evaluate(el => el === document.activeElement));
  });
  await check("Ask opened inside a drawer goes back into the drawer, then the drawer to its card", cards, async () => {
    await card("acme-build").focus();
    await page.keyboard.press("Enter");
    await page.locator("#drawer[open]").waitFor();
    const ask = page.locator("#drawer [data-ask-kind]").first();
    await ask.focus();
    await page.keyboard.press("Enter");
    await page.locator("#askPanel[open]").waitFor();
    await redraw();
    await escape(page.locator("#askPanel"));
    await focused(ask);
    await escape(page.locator("#drawer"));
    await focused(card("acme-build"));
  });
  for (const [name, before, after] of [["the used one of two identical buttons is gone", 2, 1], ["a second identical button appeared", 1, 2]]) {
    await check(`${name}: no guess`, cards, async () => {
      await page.evaluate(n => {
        const box = document.createElement("div");
        box.innerHTML = "<button data-twin>Open</button>".repeat(n);
        box.onclick = () => { location.hash = "#/p/acme-build"; };
        document.body.prepend(box);
      }, before);
      await page.locator("body > div:first-child > button").first().click();
      await page.locator("#drawer[open]").waitFor();
      await page.evaluate(n => { document.querySelector("body > div").innerHTML = "<button data-twin>Open</button>".repeat(n); }, after);
      await escape(page.locator("#drawer"));
      await page.waitForTimeout(50);
      assert.equal(await where(), "nothing");
    });
  }
  await check("a drawer that holds the same link as its opener: goes back to the opener", cards, async () => {
    await page.evaluate(() => {
      const link = Object.assign(document.createElement("a"), { href: "#/p/acme-build", textContent: "Open" });
      document.body.prepend(link);
      link.onclick = () => setTimeout(() => document.querySelector("#drawer").append(link.cloneNode(true)), 100);
    });
    const link = page.locator("body > a[href='#/p/acme-build']");
    await link.focus();
    await page.keyboard.press("Enter");
    await page.locator("#drawer[open] a[href='#/p/acme-build']").last().waitFor({ state: "attached" });
    await page.waitForTimeout(150);
    await link.evaluate(el => el.replaceWith(el.cloneNode(true))); // a redraw
    await escape(page.locator("#drawer"));
    await focused(link);
    // again, with a copy left in the closed drawer
    await page.evaluate(() => document.querySelector("#drawer").append(document.querySelector("body > a").cloneNode(true)));
    await link.focus();
    await page.keyboard.press("Enter");
    await page.locator("#drawer[open]").waitFor();
    await link.evaluate(el => el.replaceWith(el.cloneNode(true)));
    await escape(page.locator("#drawer"));
    await focused(link);
  });
  await check("two different buttons in one row: goes back to the used one", cards, async () => {
    const fill = () => page.evaluate(() => {
      document.querySelector("#twoButtons")?.remove();
      document.body.insertAdjacentHTML("afterbegin", '<div id="twoButtons"><button class="nm">Name</button><button class="linkbtn">Older</button></div>');
      document.querySelector("#twoButtons .nm").onclick = () => { location.hash = "#/p/acme-build"; };
    });
    await fill();
    await page.locator("#twoButtons .nm").click();
    await page.locator("#drawer[open]").waitFor();
    await fill();
    await escape(page.locator("#drawer"));
    await focused(page.locator("#twoButtons .nm"));
  });
  await check("Send to…, then Cancel, goes back to Send to…", "all/today/waiting", async () => {
    const send = page.locator("[data-dl-send]").first();
    await page.locator('#main [data-lever="a2"]').click();
    await send.focus();
    await page.keyboard.press("Enter");
    await page.locator("#sendDlg[open]").waitFor();
    await page.locator("#sendDlg [data-sd-cancel]").click();
    await page.locator("#sendDlg").waitFor({ state: "hidden" });
    await focused(send);
  });
} finally {
  if (browser) await browser.close();
  proc.kill();
}
console.log(`${failed} failed`);
process.exitCode = Number(failed > 0);
