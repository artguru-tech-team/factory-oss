// The roadmap's panels and Autopilot's "Ask again" keep the keyboard's place.
// Run: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_panel_focus_browser.mjs
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.PLAYWRIGHT || "playwright");
const root = fileURLToPath(new URL("../", import.meta.url));
let failed = 0;

async function withServer(setup, hash, run) {
  const proc = spawn("python3", [`tests/${setup}`], { cwd: root, stdio: ["ignore", "pipe", "inherit"] });
  let browser;
  try {
    const { url } = JSON.parse(await new Promise((resolve, reject) => {
      createInterface({ input: proc.stdout }).once("line", resolve);
      proc.once("exit", code => reject(new Error(`setup exited early (${code})`)));
    }));
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(5000);
    await run(page, async (name, steps) => {
      try {
        await page.goto("about:blank");
        await page.goto(url + hash, { waitUntil: "networkidle", timeout: 30000 });
        await steps();
        console.log("ok  ", name);
      } catch (error) {
        failed++;
        console.log("FAIL", name, "\n    ", error.message.split("\n")[0]);
      }
    });
  } finally {
    if (browser) await browser.close();
    proc.kill();
  }
}
// Polls: a redraw may still be on its way.
const focused = async (locator, what) => {
  for (let i = 0; i < 40; i++) {
    if (await locator.count() === 1 && await locator.evaluate(el => el === document.activeElement)) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  const now = await locator.page().evaluate(() => document.activeElement.outerHTML.slice(0, 80));
  throw new Error(`${what} should have the focus, not ${now}`);
};

const roadmap = withServer("setup_roadmap_browser.py", "#/bk/projects/board/lanes", async (page, check) => {
  const card = id => page.locator(`.rc[data-id="${id}"]`);
  const more = id => page.locator(`[data-menu="${id}"]`);
  const drawer = page.locator(".rm-drawer"), menu = page.locator("#layer .menu"), full = page.locator("#layer .modal");
  const key = name => page.keyboard.press(name);
  // Redraws the page and waits for the new card.
  const redraw = async id => {
    const before = await card(id).elementHandle();
    await page.evaluate(() => render());
    assert.equal(await before.evaluate(el => el.isConnected), false);
  };
  const closes = {
    Escape: () => key("Escape"),
    Close: () => drawer.getByRole("button", { name: "Close" }).click(),
    Cancel: () => drawer.getByRole("button", { name: "Cancel" }).click(),
  };
  for (const [name, close] of Object.entries(closes)) {
    await check(`the drawer takes the focus, ${name} gives it back to the card`, async () => {
      await card("FEAT-8").focus();
      await key("Enter");
      await focused(drawer, "the drawer");
      await redraw("FEAT-8");
      await close();
      await drawer.waitFor({ state: "detached" });
      await focused(card("FEAT-8"), "the card");
    });
  }
  await check("a card opened with the mouse gets the focus back", async () => {
    await card("FEAT-9").click();
    await focused(drawer, "the drawer");
    await key("Escape");
    await focused(card("FEAT-9"), "the card");
  });
  await check("holding Enter on a card opens the drawer and presses nothing in it", async () => {
    await card("FEAT-8").focus();
    for (let i = 0; i < 4; i++) await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await focused(drawer, "the drawer");
  });
  await check("holding Enter on the menu button opens the menu and picks nothing in it", async () => {
    let posts = 0;
    const count = r => { if (r.method() === "POST") posts++; };
    page.on("request", count);
    await more("FEAT-9").focus();
    for (let i = 0; i < 4; i++) await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await focused(menu, "the menu");
    assert.equal(await drawer.count(), 0);
    assert.equal(posts, 0);
    page.off("request", count);
    await key("Escape");
    await focused(more("FEAT-9"), "the menu button");
  });
  await check("Open details from the menu: closing the drawer goes back to the menu button", async () => {
    await more("FEAT-8").focus();
    await key("Enter");
    await menu.getByRole("button", { name: "Open details" }).focus();
    await key("Enter");
    await focused(drawer, "the drawer");
    await key("Escape");
    await focused(more("FEAT-8"), "the menu button");
  });
  await check("a menu button that the browser does not focus on a click, as in Safari: Escape goes to it", async () => {
    await more("FEAT-8").evaluate(el => el.addEventListener("mousedown", e => { e.preventDefault(); document.activeElement.blur(); }));
    await more("FEAT-8").click();
    await focused(menu, "the menu");
    await key("Escape");
    await focused(more("FEAT-8"), "the menu button");
  });
  await check("a move with the mouse opens no tip on the menu button, nor does a later redraw", async () => {
    await page.route(u => u.pathname === "/api/roadmap", route =>
      route.request().method() === "POST" ? route.fulfill({ json: { ok: true, item: {} } }) : route.continue());
    await more("FEAT-8").click();
    await menu.getByRole("button", { name: "Move to Later" }).click();
    await page.locator('[data-lane="later"] .rc[data-id="FEAT-8"]').waitFor();
    await focused(more("FEAT-8"), "the menu button");
    await page.mouse.move(2, 2);
    assert.equal(await page.locator("#tip").isVisible(), false);
    await redraw("FEAT-8");
    await focused(more("FEAT-8"), "the menu button");
    assert.equal(await page.locator("#tip").isVisible(), false);
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });
  await check("a redraw keeps the tip that the focus opened", async () => {
    await page.evaluate(() => document.activeElement.blur());
    await more("FEAT-8").focus();
    assert.equal(await page.locator("#tip").isVisible(), true);
    await redraw("FEAT-8");
    await focused(more("FEAT-8"), "the menu button");
    assert.equal(await page.locator("#tip").isVisible(), true);
  });
  await check("Enter on a label inside a card opens the card", async () => {
    await card("FEAT-1").locator(".rank").focus();
    await key("Enter");
    await focused(drawer, "the drawer");
    await key("Escape");
    await focused(card("FEAT-1"), "the card");
  });
  await check("the menu button is gone after a redraw: Escape goes to the card", async () => {
    await more("FEAT-8").focus();
    await key("Enter");
    await focused(menu, "the menu");
    await more("FEAT-8").evaluate(el => el.remove());
    await key("Escape");
    await focused(card("FEAT-8"), "the card");
  });
  await check("a question that comes late does not take the focus from a text you are writing", async () => {
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    await page.route(u => u.pathname === "/api/roadmap", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ status: 409, json: { error: "now_full", now: [] } });
    });
    await more("FEAT-8").click();
    await menu.getByRole("button", { name: "Move to Later" }).click();
    const idea = page.locator("#main input:visible, #main textarea:visible").first();
    await idea.focus();
    answer();
    await full.waitFor();
    await focused(idea, "the text field");
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });
  for (const from of ["the menu", "the details"]) await check(`a full Now reported after you left the Roadmap shows a message instead, from ${from}`, async () => {
    let answer;
    const wait = new Promise(resolve => { answer = resolve; }), here = await page.evaluate(() => location.hash);
    // room in Now as far as this page knows; the server says it is full
    const was = await page.evaluate(() => { const r = DATA.roadmap, i = r.items.find(x => x.id === "FEAT-8"), was = [r.cap, i.title]; r.cap = 99; i.title = "<b>Plan</b>"; return was; });
    await page.route(u => u.pathname === "/api/roadmap", async route => {
      if (route.request().method() !== "POST") return route.continue();
      if (route.request().postDataJSON().action === "set") return route.fulfill({ json: { ok: true, item: {} } });
      await wait;
      await route.fulfill({ status: 409, json: { error: "now_full", now: [] } });
    });
    const sent = page.waitForRequest(r => r.method() === "POST" && r.postDataJSON()?.action === "move");
    if (from === "the menu") {
      await more("FEAT-8").click();
      await menu.getByRole("button", { name: "Move to Now" }).click();
    } else {
      await card("FEAT-8").click();
      await drawer.locator("#f-l").evaluate(el => { el.value = "now"; });
      await drawer.locator("#f-save").click();
    }
    await sent;
    await page.evaluate(() => { location.hash = "#/all/today/waiting"; });
    await more("FEAT-8").waitFor({ state: "detached" });
    await page.evaluate(() => ffToast("Snoozed " + ffUndoBtn, true));
    const told = page.waitForResponse(r => r.status() === 409);
    answer();
    await told;
    await page.waitForTimeout(200);
    assert.equal(await page.locator("#toast [data-ff-undo]").isVisible(), true);  // the message waits for it
    await page.locator("#toast", { hasText: "Now is full: <b>Plan</b> was not moved" }).waitFor({ timeout: 9000 });
    assert.equal(await full.count(), 0);
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.evaluate(([to, [cap, title]]) => { DATA.roadmap.cap = cap; DATA.roadmap.items.find(x => x.id === "FEAT-8").title = title; location.hash = to; document.querySelector("#toast").textContent = ""; }, [here, was]);
    await more("FEAT-8").waitFor();
  });
  await check("a move to a full Now: Cancel goes back to the menu button", async () => {
    await more("FEAT-8").click();
    await menu.getByRole("button", { name: "Move to Now" }).click();
    await focused(full, "the question");
    await full.getByRole("button", { name: "Cancel" }).click();
    await focused(more("FEAT-8"), "the menu button");
  });
  await check("Save with a new lane: the focus follows the card", async () => {
    await card("FEAT-9").focus();
    await key("Enter");
    await drawer.locator("#f-l").selectOption("later");
    await drawer.getByRole("button", { name: "Save" }).focus();
    await key("Enter");
    await page.locator('[data-lane="later"] .rc[data-id="FEAT-9"]').waitFor();
    await focused(card("FEAT-9"), "the card");
  });
  await check("Escape with no panel open leaves the focus alone", async () => {
    await card("FEAT-8").focus();
    await key("Enter");
    await key("Escape");
    await focused(card("FEAT-8"), "the card");
    await page.evaluate(() => document.activeElement.blur());
    await key("Escape");
    await focused(page.locator("body"), "the page");
  });
});

const autopilot = withServer("setup_autopilot_browser.py", "#/bk/agents/autopilot", async (page, check) => {
  const drawer = page.locator("#apDrawer[open]"), note = page.locator("#apReaskNote"), zone = page.locator("#apEditGoalZone");
  const button = name => drawer.getByRole("button", { name, exact: true });
  // Opens the drawer of a project whose session has proposed a goal. The answer to a new question is ours.
  const open = async () => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    await page.route(u => u.pathname === "/api/autopilot", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ json: { ok: true, asked_at: "2026-10-20T10:00:00Z" } });
    });
    await page.evaluate(() => {
      Object.assign(DATA.autopilot.projects.find(p => p.project === "ds"), { goal_status: "proposed", proposal: { goal: "Ship it", why: "Because" } });
      render();
    });
    await page.locator('[data-ap-edit="ds"]').click();
    await button("Ask again").focus();
    return answer;
  };
  await check("Ask again goes to the note, Cancel goes back to Ask again", async () => {
    await open();
    await page.keyboard.press("Enter");
    await focused(note, "the note");
    await zone.getByRole("button", { name: "Cancel" }).focus();
    await page.keyboard.press("Enter");
    assert.equal(await note.isVisible(), false);
    await focused(button("Ask again"), "Ask again");
  });
  await check("Send to session: the focus goes to the answer, and what was typed elsewhere stays", async () => {
    const answer = await open();
    await page.evaluate(() => {
      window.closes = 0;
      document.querySelector("#apDrawer").addEventListener("close", () => { window.closes++; });
    });
    await drawer.locator("#apEditWorkers").selectOption("3");
    await button("Ask again").click();
    await note.fill("too broad");
    await button("Send to session").focus();
    await page.keyboard.press("Enter");
    answer();
    await zone.getByText("Asked the session for a goal").waitFor();
    await focused(zone, "the answer");
    assert.equal(await drawer.locator("#apEditWorkers").inputValue(), "3");
    assert.equal(await button("Save changes").isVisible(), true);
    assert.equal(await page.evaluate(() => window.closes), 0);
  });
  await check("Ask the session keeps the focus on its button", async () => {
    const answer = await open();
    await button("Ask the session").focus();
    await page.keyboard.press("Enter");
    answer();
    await zone.getByText("Asked the session for a goal").waitFor();
    await focused(button("Ask the session"), "Ask the session");
  });
  await check("Ask the session takes the old error away, and saving the goal ends the wait", async () => {
    const answer = await open(), error = drawer.locator("#apEditGoalErr"), goal = drawer.locator("#apEditGoal");
    await goal.fill("");
    await drawer.locator("#apEditSaveBtn").evaluate(el => el.click()); // hidden while a goal is proposed
    assert.equal(await error.isVisible(), true);
    await button("Ask the session").click();
    answer();
    await zone.getByText("Asked the session for a goal").waitFor();
    assert.equal(await error.isVisible(), false);
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route(u => u.pathname === "/api/autopilot", route => route.request().method() === "POST"
      ? route.fulfill({ json: { ok: true, goal: "My own goal", every_hours: 1 } }) : route.continue());
    await goal.fill("My own goal");
    await button("Save changes").click();
    await drawer.waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => DATA.autopilot.projects.find(p => p.project === "ds").goal_status), "set");
  });
  for (const [name, project] of [["the same project", "ds"], ["another project", "rel"]]) {
    await check(`an answer that comes after you opened ${name} again leaves what you write there alone`, async () => {
      const answer = await open();
      await button("Ask the session").click();
      await page.keyboard.press("Escape");
      await page.locator(`[data-ap-edit="${project}"]`).click();
      const draft = drawer.locator("#apEditGoal"), before = await zone.innerHTML();
      await draft.fill("a new draft");
      answer();
      await page.locator("#toast", { hasText: "Asked session for a goal" }).waitFor();
      await focused(draft, "the draft");
      assert.equal(await draft.inputValue(), "a new draft");
      // Otherwise the old proposal's buttons would stay and do nothing.
      if (project === "rel") assert.equal(await zone.innerHTML(), before);
      else await zone.getByText("Asked the session for a goal").waitFor();
    });
  }
  for (const project of ["ds", "rel"]) await check(`a save answered after you opened ${project === "ds" ? "the same project again closes it" : "another project leaves that one alone"}`, async () => {
    await open();
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    await page.route(u => u.pathname === "/api/autopilot", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ json: { ok: true, goal: "Goal of ds", every_hours: 1 } });
    });
    const rel = () => page.evaluate(() => JSON.stringify(DATA.autopilot.projects.find(p => p.project === "rel")));
    const before = await rel();
    await drawer.locator("#apEditGoal").fill("Goal of ds");
    await drawer.locator("#apEditSaveBtn").evaluate(el => el.click());
    await page.keyboard.press("Escape");
    await page.locator(`[data-ap-edit="${project}"]`).click();
    await drawer.locator("#apEditGoal").fill("a new draft");
    answer();
    await page.locator("#toast", { hasText: "Saved" }).waitFor();
    // The old values would still be in the same project's drawer, and the next save would bring them back.
    if (project === "ds") await drawer.waitFor({ state: "detached" });
    else assert.equal(await drawer.locator("#apEditGoal").inputValue(), "a new draft");
    assert.equal(await rel(), before);
    assert.equal(await page.evaluate(() => DATA.autopilot.projects.find(p => p.project === "ds").goal), "Goal of ds");
  });
  await check("a full Now reported over an open project on a phone shows its message on top", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    try {
      await page.evaluate(() => { location.hash = cardHref("bk", "ds"); });
      await page.locator("#drawer[open]").waitFor();
      await page.evaluate(() => roadNowFull({ id: "F-1", product: "bk", title: "Plan" }, null, []));
      const note = page.locator("#drawer .toast", { hasText: "Now is full: Plan was not moved" });
      await note.waitFor();
      await page.waitForFunction(() => {
        const r = document.querySelector("#drawer .toast").getBoundingClientRect();
        return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest(".toast");
      });
    } finally { await page.setViewportSize({ width: 1440, height: 900 }); }
  });
  await check("Use this goal answered after you opened another project leaves that one alone", async () => {
    await open();
    await page.keyboard.press("Escape");
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    await page.route(u => u.pathname === "/api/autopilot", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ json: { ok: true, goal: "Goal of ds" } });
    });
    await page.locator('[data-ap-edit="ds"]').click();
    await button("Use this goal").click();
    await page.keyboard.press("Escape");
    await page.locator('[data-ap-edit="rel"]').click();
    await drawer.locator("#apEditGoal").fill("a new draft");
    answer();
    await page.locator("#toast", { hasText: "Goal set" }).waitFor();
    assert.equal(await drawer.locator("#apEditGoal").inputValue(), "a new draft");
  });
  for (const act of ["Use this goal", "Save changes"]) await check(`${act} answered after you opened the project's history leaves that open`, async () => {
    await open();
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    await page.route(u => u.pathname === "/api/autopilot", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ json: { ok: true, goal: "Goal of ds", every_hours: 1 } });
    });
    if (act === "Use this goal") await button(act).click();
    else {
      await drawer.locator("#apEditGoal").fill("Goal of ds");
      await drawer.locator("#apEditSaveBtn").evaluate(el => el.click());
    }
    await page.keyboard.press("Escape");
    await page.evaluate(() => openApHist("ds"));
    answer();
    await drawer.locator(".toast", { hasText: act === "Use this goal" ? "Goal set" : "Saved" }).waitFor();  // over the history, not behind it
    assert.equal(await drawer.isVisible(), true);
    assert.match(await page.locator("#apDwTitle").textContent(), /history/);
  });
  await check("Save changes answered while an Undo is on offer in an open project leaves the Undo", async () => {
    await open();
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let answer;
    const wait = new Promise(resolve => { answer = resolve; }), here = await page.evaluate(() => location.hash);
    await page.route(u => u.pathname === "/api/autopilot", async route => {
      if (route.request().method() !== "POST") return route.continue();
      await wait;
      await route.fulfill({ json: { ok: true, goal: "Goal of ds", every_hours: 1 } });
    });
    await drawer.locator("#apEditGoal").fill("Goal of ds");
    await drawer.locator("#apEditSaveBtn").evaluate(el => el.click());
    await page.keyboard.press("Escape");
    await page.evaluate(() => { location.hash = cardHref("bk", "ds"); });
    await page.locator("#drawer[open]").waitFor();
    await page.evaluate(() => ffToast("Sent back " + ffUndoBtn, true));
    const told = page.waitForResponse(r => r.url().includes("/api/autopilot") && r.request().method() === "POST");
    answer();
    await told;
    await page.waitForTimeout(200);
    assert.equal(await page.locator("#drawer [data-ff-undo]").isVisible(), true);
    await page.locator("#drawer .toast", { hasText: "Saved" }).waitFor({ timeout: 9000 });
    await page.evaluate(to => { document.querySelectorAll(".ff-toast").forEach(t => t.remove()); location.hash = to; }, here);
    await page.waitForFunction(() => !document.querySelector("#drawer").open);
  });
  await check("of two late messages that wait for an Undo, the newest shows last", async () => {
    // the second comes just after the Undo is gone, before the first has looked again
    await page.evaluate(() => { ffToast("Sent back " + ffUndoBtn, true); lateToast("Not saved: disk full"); toast("Undone"); ffClearDlgToast(); lateToast("Saved"); });
    await page.waitForTimeout(500);
    assert.equal(await page.locator("#toast").textContent(), "Saved");
  });
  await check("an answer that comes after you closed the drawer does not open it again", async () => {
    const answer = await open();
    await button("Ask the session").click();
    await page.keyboard.press("Escape");
    answer();
    await page.locator("#toast", { hasText: "Asked session for a goal" }).waitFor();
    assert.equal(await drawer.count(), 0);
  });
});

await Promise.all([roadmap, autopilot]);
console.log(`${failed} failed`);
process.exitCode = Number(failed > 0);
