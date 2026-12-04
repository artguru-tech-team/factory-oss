// Playwright browser test for the + New menu: the six actions from the topbar and the N key, at 1440 and 390 px.
// Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_quick_actions_browser.mjs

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

const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "quick-actions-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const serverProc = spawn("python3", [path.join(__dirname, "setup_quick_actions_browser.py")], {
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
const at = hash => `${base.origin}/${base.search}${hash}`;
const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
let checks = 0;
const expect = (ok, msg) => { checks++; if (!ok) problems.push(msg); };
const readJson = rel => JSON.parse(fs.readFileSync(path.join(info.factoryHome, rel), "utf8"));
const exists = rel => fs.existsSync(path.join(info.factoryHome, rel));

for (const [w, h] of [[1440, 900], [390, 844]]) {
  const p = await browser.newPage({ viewport: { width: w, height: h }, hasTouch: w < 720, isMobile: w < 720 });
  const ok = (c, m) => expect(c, `${w}: ${m}`);
  p.on("pageerror", e => problems.push(`${w}: page error: ${e.message}`));
  const shot = n => p.screenshot({ path: path.join(outDir, `${n}-${w}.png`) });
  const err = () => p.locator("#qaDlg > .ff-err").innerText();
  const toast = t => p.waitForFunction(t => { const e = document.getElementById("toast"); return e.style.display !== "none" && e.textContent.includes(t); }, t);
  const act = async k => { await p.keyboard.press("n"); await p.locator("#qaMenu [data-qa]").first().waitFor(); await p.keyboard.press(k); };
  const closed = () => p.waitForFunction(() => !document.getElementById("qaDlg").open);
  const tag = w < 720 ? "phone" : "desk";
  const answerAll = async () => {
    for (let i = 1; i <= 3; i++) {
      await p.waitForFunction(i => document.querySelector("#qaDlg .qa-prog")?.textContent.includes(`Question ${i} of`), i);
      await p.locator("[data-q-opt]").first().click();
    }
    await p.locator("#qaDlg .qa-sum").waitFor();
  };
  await p.goto(at("#/all/projects/cards"));
  // a live session for Message an agent: the test database has none
  const seedAgent = () => p.evaluate(() => DATA.agents.push({ hc: "7C1E2", who: "x", task: "Balance email", thread: "t-live", project: "healthy", product: "acme", state: "running", canReceive: true, provider: "claude", model: "", since: new Date().toISOString(), updated: new Date().toISOString() }));
  await seedAgent();

  // menu
  await p.click("#qaBtn");
  ok(await p.locator("#qaMenu [data-qa]").count() === 6, "the menu has 6 actions");
  await shot("menu");
  await p.click("#qaBtn", { force: true });
  if (w > 720) ok(!(await p.locator("#qaMenu").isVisible()), "a second press closes the menu");
  await p.keyboard.press("Escape");
  ok(!(await p.locator("#qaMenu").isVisible()), "Escape closes the menu");

  // bug: two repos, a duplicate, a server error, then filed
  await act("b");
  await p.click("[data-qa-go]");
  ok((await err()).includes("product"), "a bug needs a product");
  await p.selectOption("#qaProd", "orbit");
  ok((await p.inputValue("#qaRepo")) === "orbit/web", "the repo set for bug reports is picked");
  await p.selectOption("#qaRepo", "");
  await p.fill("#qaText", "Export button does nothing");
  await p.click("[data-qa-go]");
  ok((await err()).includes("repo"), "two repos: the form asks which");
  await p.selectOption("#qaRepo", "orbit/app");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg a[href='https://github.com/orbit/app/issues/7']").waitFor();
  ok((await p.locator("[data-qa-go]").innerText()) === "Report anyway", "a duplicate offers Report anyway");
  await shot("bug-duplicate");
  await p.selectOption("#qaRepo", "orbit/web");
  ok((await p.locator("[data-qa-go]").innerText()) === "Report bug", "another repo is checked again");
  await p.selectOption("#qaRepo", "orbit/app");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg a[href='https://github.com/orbit/app/issues/7']").waitFor();
  await p.locator("#qaText").press("End");
  await p.keyboard.type(" Server is down");
  ok((await p.locator("[data-qa-go]").innerText()) === "Report bug", "another title is checked again");
  ok((await p.inputValue("#qaText")) === "Export button does nothing Server is down", "typing goes on after the redraw");
  await p.fill("#qaMore", "1. open it");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg > .ff-err:not([hidden])").waitFor();
  ok((await err()).includes("no network") && (await p.inputValue("#qaMore")) === "1. open it", "a failure says why and keeps the text");
  await p.keyboard.press("Escape");
  ok((await p.evaluate(() => hasMsgDraft())), "a closed form with text pauses the page reload");
  await act("b");
  ok((await p.inputValue("#qaMore")) === "1. open it", "the draft is back");
  await p.fill("#qaText", "Export button is slow");
  await p.click("[data-qa-go]");
  await toast("#431");
  await closed();
  ok(!(await p.evaluate(() => hasMsgDraft())), "no draft left after saving");

  // roadmap
  await act("r");
  await p.selectOption("#qaProd", "acme");
  await p.fill("#qaText", `Wallet refunds ${tag}`);
  await p.click('[data-v="later"]');
  ok((await p.inputValue("#qaText")) === `Wallet refunds ${tag}`, "the title survives picking a lane");
  await shot("roadmap");
  await p.evaluate(() => { document.querySelector("[data-qa-go]").click(); attAdd(attOpen(), [new File(["x"], "late.txt")]); });
  ok((await p.locator("#qaDlg [data-f-err]").innerText()).includes("being sent"), "a file added while the form is sent is refused");
  await toast("Added to Acme, Later");
  ok(readJson("roadmap.json").items.some(x => x.title === `Wallet refunds ${tag}` && x.lane === "later"), "saved on the roadmap");
  await p.locator("#toast a").click();
  await p.locator(".lane", { hasText: `Wallet refunds ${tag}` }).first().waitFor();
  ok(true, "Open roadmap shows the new idea");

  // an expired sign-in, with the text kept
  await p.route("**/api/roadmap*", r => r.fulfill({ status: 403, json: { error: "Cloudflare Access login required" } }));
  await act("r");
  await p.selectOption("#qaProd", "acme");
  await p.fill("#qaText", "Signed out idea");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg > .ff-err:not([hidden])").waitFor();
  ok((await err()).includes("sign-in expired") && (await p.inputValue("#qaText")) === "Signed out idea", "an expired sign-in says so and keeps the text");
  await p.unroute("**/api/roadmap*");
  await p.evaluate(() => { signedOut = false; });
  await p.click("[data-qa-x]");

  // a half-typed answer in the inbox survives adding an idea
  const lever = await p.evaluate(() => { location.hash = "#/all/inbox/waiting"; const l = DATA.levers[0]; return l && l.id; });
  if (lever) {
    await p.locator(`#main [data-lever="${lever}"]`).first().click();
    await p.locator(`#main form[data-form="${lever}"] textarea`).fill("my long note");
    await p.click("#qaBtn");
    await p.keyboard.press("r");
    await p.selectOption("#qaProd", "acme");
    await p.fill("#qaText", `While answering ${tag}`);
    await p.click("[data-qa-go]");
    await toast("Added to Acme");
    ok((await p.inputValue(`#main form[data-form="${lever}"] textarea`)) === "my long note", "a half-typed answer survives");
    await p.evaluate(() => { dirty = false; openLever = null; render(); });
  } else ok(false, "the test factory has an inbox item");

  // new project: build, then loop
  await p.evaluate(() => { location.hash = "#/acme/projects/cards"; });
  await p.waitForSelector(".card[data-open=healthy]");
  await act("p");
  await p.selectOption("#qaProd", "acme");
  await p.fill("#qaText", `Subscriptions ${tag}`);
  await p.keyboard.press("Enter");
  await answerAll();
  await p.click("[data-qa-go]");
  await toast("created");
  ok(readJson(`products/acme/projects/subscriptions-${tag}.json`).answers[0].a === "Shop owners", "the project keeps the answers");
  ok(exists(`products/acme/projects/subscriptions-${tag}.json`), "project saved");
  ok(await p.locator(`.card[data-open="subscriptions-${tag}"]`).count() > 0, "the new project has its card");
  await act("p");
  await p.selectOption("#qaProd", "acme");
  await p.fill("#qaText", `Sign-ups ${tag}`);
  await p.click('[data-v="loop"]');
  await p.fill("#qaMetric", "sign-ups per week");
  await p.fill("#qaBase", "1,000");
  await p.fill("#qaGoal", "20");
  await p.click("[data-qa-go]");
  ok((await err()).includes("digits"), "1,000 is refused, not read as 1");
  await p.fill("#qaBase", "1.000");
  await p.click("[data-qa-go]");
  ok((await err()).includes("digits"), "1.000 is refused, not read as 1");
  await p.fill("#qaBase", "12");
  await shot("project-loop");
  await p.click("[data-qa-go]");
  await answerAll();
  await p.click("[data-qa-go]");
  await p.locator(`.card[data-open="sign-ups-${tag}"]`).waitFor();
  ok(readJson(`products/acme/projects/sign-ups-${tag}.json`).exps[0][1] === 12, "the loop starts at the number today");

  await p.evaluate(() => { location.hash = "#/all/projects/cards"; });
  await p.waitForFunction(() => route.product === "all");
  // feature: search a project, write the idea, answer questions made for it
  await act("f");
  await p.fill("[data-qapq]", "orbit invit");
  ok(await p.locator("[data-qa-proj]").count() === 1, "project search reads product and name");
  await shot("feature-pick");
  await p.keyboard.press("Enter");
  ok(await p.locator("#qaRepo option").count() === 3, "a product with two repos asks where the code is");
  await p.click("[data-qa-chg]");
  await p.fill("[data-qapq]", "gift cards for");
  await p.keyboard.press("Enter");
  const idea = `Gift notes ${tag}`;
  await p.fill("#qaText", idea);
  let release, seen = 0;
  await p.route("**/api/questions**", async r => { seen++; await new Promise(ok => { release = ok; }); await r.continue(); });
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg [role=status]").waitFor();
  await shot("question-loading");
  await p.click("[data-q-back]");
  ok((await p.inputValue("#qaText")) === idea, "Back during the wait keeps the idea");
  await p.click("[data-qa-go]");
  ok(seen === 1, "the same idea is asked once");
  release();
  await p.locator("[data-q-opt]").first().waitFor();
  await p.unroute("**/api/questions**");
  ok((await p.locator("#qaDlg").innerText()).includes(`Who uses ${idea}?`), "the question is about this idea");
  ok(await p.locator("[data-q-auto]").count() === 0, "the required question has no Decide for me");
  ok((await p.locator("[data-q-opt]").nth(1).innerText()) === "Buyers <b>", "the model's text is shown as text");
  await shot("question-1");
  await p.click("[data-q-next]");
  ok((await err()).includes("needs an answer"), "the required question cannot be skipped");
  await p.fill("#qaOwn", "Only people who pay");
  await p.keyboard.press("Enter");
  await p.locator("[data-q-auto]").waitFor();
  await p.locator("#qaDlg [data-f-link]").fill("example.com/email");
  await p.click("[data-q-auto]");
  await p.waitForFunction(() => document.querySelector(".qa-prog").textContent.includes("3 of 3"));
  ok(await p.locator("#qaDlg .qa-fl li").count() === 0, "a link belongs to the question it was added on");
  await p.keyboard.press("Escape");
  await act("f");
  ok((await p.locator(".qa-prog").innerText()).includes("3 of 3"), "a closed form comes back at its question");
  await p.click("[data-q-back]");
  ok((await p.getAttribute("[data-q-auto]", "aria-pressed")) === "true" && await p.locator("#qaDlg .qa-fl li").count() === 1, "Back shows the answer and its link");
  await p.click("[data-q-next]");
  await p.locator("[data-q-opt]").last().click();
  await p.locator(".qa-sum").waitFor();
  const sum = await p.locator("#qaDlg").innerText();
  ok([idea, "Only people who pay", "The agent decides and tells you", "With example.com/email", "Home"].every(x => sum.includes(x)), "the summary shows every answer");
  await shot("question-summary");
  await p.locator("[data-q-edit]").nth(1).click();
  ok((await p.inputValue("#qaOwn")) === "Only people who pay", "Edit opens that answer");
  await p.fill("#qaOwn", "");
  await p.click("[data-q-next]");
  ok((await err()).includes("needs an answer"), "a cleared answer is no answer");
  await p.locator("[data-q-opt]").first().click();
  await p.locator(".qa-sum").waitFor();
  ok(await p.evaluate(() => { const d = document.getElementById("qaDlg"); return d.scrollWidth <= d.clientWidth; }), "the summary does not widen the form");
  await p.click("[data-qa-go]");
  await toast("the prototyper started");
  const f = fs.readdirSync(path.join(info.factoryHome, "features")).filter(n => /^f\d+\.json$/.test(n)).map(n => readJson("features/" + n)).find(x => x.idea === idea);
  ok(f && f.answers.map(x => x.a).join() === "Shop owners,,Home" && f.files[0].about === 2, `saved with the feature: ${JSON.stringify(f)}`);

  // the writer is down: no template, the owner says what matters
  await act("f");
  await p.fill("[data-qapq]", "gift cards for");
  await p.keyboard.press("Enter");
  await p.fill("#qaText", `Writer down ${tag}`);
  await p.click("[data-qa-go]");
  await p.locator("[data-q-again]").waitFor();
  ok((await p.locator("#qaDlg").innerText()).includes("no network"), "it says why");
  await shot("question-down");
  await p.click("[data-q-next]");
  ok((await err()).includes("few words"), "the idea alone is still not enough");
  const note = "It must work on a phone\nand offline";
  await p.fill("#qaOwn", note);
  await p.click("[data-q-next]");
  await p.locator("[data-qa-go]").waitFor();
  ok((await p.locator(".qa-sum").innerText()).includes("It must work on a phone"), "the owner's note is the answer");
  await p.click("[data-q-back]");
  ok((await p.inputValue("#qaOwn")) === note, "Back keeps the lines of the note");
  await p.click("[data-q-next]");
  await p.locator("[data-q-edit=form]").click();
  await p.click("[data-qa-go]");
  ok((await p.inputValue("#qaOwn")) === note, "so does Edit on the idea, then Next");
  let again = 0;
  await p.route("**/api/questions**", r => { again++; return r.continue(); });
  await p.click("[data-q-again]");
  await p.locator("[data-q-again]").waitFor();
  ok(again === 1 && (await p.inputValue("#qaOwn")) === note, "Try again asks the writer again, and the note stays");
  await p.unroute("**/api/questions**");
  await p.click("[data-qa-x]");
  ok(!(await p.evaluate(() => hasMsgDraft())), "Cancel drops the questions");

  // a slow reply for another idea does not replace the questions on screen
  await p.evaluate(() => qaFeature("healthy"));
  await p.fill("#qaText", `Alpha ${tag}`);
  await p.click("[data-qa-go]");
  await p.locator("[data-q-opt]").first().waitFor();
  let late;
  await p.route("**/api/questions**", async r => { await new Promise(ok => { late = ok; }); await r.continue(); });
  await p.click("[data-q-back]");
  await p.fill("#qaText", `Beta ${tag}`);
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg [role=status]").waitFor();
  await p.click("[data-q-back]");
  await p.fill("#qaText", `Alpha ${tag}`);
  await p.click("[data-qa-go]");
  const beta = p.waitForResponse(r => r.url().includes("api/questions"));
  late();
  await (await beta).finished();
  await p.evaluate(() => new Promise(ok => setTimeout(ok, 50)));
  await p.unroute("**/api/questions**");
  await p.locator("[data-q-opt]").first().dblclick();
  ok((await p.locator(".qa-prog").innerText()).includes("2 of 3"), "a double click answers one question");
  await p.click("[data-q-back]");
  ok((await p.locator("#qaT").innerText()) === `Who uses Alpha ${tag}?`, "a late reply for another idea changes nothing");
  await p.click("[data-q-next]");

  // + New feature in another project keeps that draft
  await p.keyboard.press("Escape");
  await p.evaluate(() => qaFeature("orbit-inv"));
  ok((await err()).includes("unfinished feature for Gift cards") && (await p.locator(".qa-prog").innerText()).includes("2 of 3"), "an unfinished feature of another project comes back and says so");
  await p.click("[data-qa-x]");

  // a draft with no project takes this one, without the repo of the last one; a double click on Next does not add the feature
  await p.evaluate(() => qaFeature("orbit-inv"));
  await p.selectOption("#qaRepo", "orbit/app");
  await p.fill("#qaText", `Writer down again ${tag}`);
  await p.click("[data-qa-chg]");
  await p.keyboard.press("Escape");
  await p.evaluate(() => qaFeature("healthy"));
  const sends = [];
  await p.route("**/api/features**", r => { sends.push(r.request().postDataJSON()); return r.fulfill({ status: 400, json: { error: "stopped by the test" } }); });
  await p.click("[data-qa-go]");
  await p.locator("[data-q-again]").waitFor();
  await p.fill("#qaOwn", "It must work on a phone");
  await p.locator("[data-q-next]").dblclick();
  await p.locator(".qa-sum").waitFor();
  await p.evaluate(() => new Promise(ok => setTimeout(ok, 100)));
  ok(sends.length === 0, "a double click on Next stops at the summary");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg > .ff-err:not([hidden])").waitFor();
  ok(sends.length === 1 && sends[0].project === "healthy" && !sends[0].repo, `no repo of another project: ${JSON.stringify(sends[0])}`);
  await p.unroute("**/api/features**");
  await p.click("[data-qa-x]");

  // a project name that is taken is refused before the questions
  await act("p");
  await p.selectOption("#qaProd", "orbit");
  await p.fill("#qaText", "Team invitations");
  await p.click("[data-qa-go]");
  await p.locator("#qaDlg > .ff-err:not([hidden])").waitFor();
  ok((await err()).includes("already exists") && await p.locator("#qaText").isVisible(), "a taken project name is refused on the form");
  await p.click("[data-qa-x]");

  // the button in a project opens the same form
  await p.evaluate(() => qaFeature("healthy"));
  ok((await p.locator(".qa-picked").innerText()).includes("Gift cards") && await p.locator("#qaText").isVisible(), "+ New feature in a project starts there");
  await p.click("[data-qa-x]");
  await act("a");
  await p.fill("[data-qapq]", "zzz");
  ok((await p.locator("#qaDlg").innerText()).includes("No project matches"), "no match says so");
  await p.fill("[data-qapq]", "gift");
  await p.keyboard.press("Enter");
  await p.click("[data-qa-go]");
  await p.waitForSelector("#assignDrawer[open]");
  await p.click("#asClose");

  // message, from an open project
  await p.evaluate(() => { location.hash = "#/acme/projects/cards/healthy"; });
  await p.waitForSelector("#drawer[open]");
  await p.keyboard.press("n");
  await p.waitForSelector("#qaMenu:popover-open");
  ok((await p.locator(".qa-ctx").innerText()).includes("Gift cards"), "the open project is the context");
  ok(!(await p.evaluate(() => document.getElementById("drawer").open)), "the project panel closes behind the menu");
  await p.keyboard.press("m");
  await p.fill("#qaMore", "nobody gets this");
  await p.click("[data-qa-go]");
  ok((await err()).includes("relay is not configured"), "no relay: the form does not say Sent");
  await p.click("[data-qa-x]");
  await p.evaluate(() => { DATA.relayConfigured = true; DATA.agents.push({ ...DATA.agents.find(a => a.thread === "t-live"), hc: "0THER", thread: "t-other", project: "orbit-inv", product: "orbit" }); });
  await p.evaluate(() => { location.hash = "#/acme/projects/cards/healthy"; });
  await p.waitForSelector("#drawer[open]");
  await act("m");
  await p.click("[data-qa-go]");
  ok((await err()).includes("session"), "a message needs a session");
  await p.fill("[data-qaq]", "0THER");
  await p.click('[data-qa-sess="t-other"]');
  await p.click("[data-ss-clear]");
  ok(await p.locator('[data-qa-sess="t-other"]').count() === 0, "clearing the search goes back to this project");
  await p.fill("#qaMore", "stop now");
  await p.click("[data-qa-go]");
  ok((await err()).includes("session"), "a session the cleared search hides is not messaged");
  await p.click('[data-qa-sess="t-live"]');
  await p.fill("#qaMore", `Show me ${tag}`);
  await p.fill("[data-qaq]", "zzz");
  await p.click("[data-qa-go]");
  ok((await err()).includes("session") && (await p.inputValue("#qaMore")) === `Show me ${tag}`, "a hidden session is not messaged");
  await p.fill("[data-qaq]", "7C1");
  await p.click('[data-qa-sess="t-live"]');
  await shot("message");
  await p.click("[data-qa-go]");
  await toast("Sent to 7C1E2");
  ok(readJson("relay.json").some(x => x.thread === "t-live" && JSON.stringify(x).includes(`Show me ${tag}`)), "the message is queued");

  // files and links: picker, paste, drop, a slice that fails, and what reaches the agent
  const drop = (sel, o, ev = "drop") => p.evaluate(([sel, o, ev]) => {
    const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
    const d = new DataTransfer();
    for (const [n, t, body] of o.files || []) d.items.add(new File([t === "image/png" ? Uint8Array.from(atob(PNG), c => c.charCodeAt(0)) : body], n, { type: t }));
    for (const k in o.data || {}) d.setData(k, o.data[k]);
    const e = ev === "paste" ? new ClipboardEvent("paste", { clipboardData: d, bubbles: true, cancelable: true })
      : new DragEvent(ev, { dataTransfer: d, bubbles: true, cancelable: true });
    document.querySelector(sel).dispatchEvent(e);
    return e.defaultPrevented;
  }, [sel, o, ev]);
  const names = f => p.locator(`dialog[open] [data-att=${f}] .qa-fl b`).allInnerTexts();
  const unpick = d => p.evaluate(d => document.querySelector(`${d} input[type=file]`).dispatchEvent(new Event("cancel", { bubbles: true })), d); // what a browser sends
  const done = f => p.waitForFunction(f => attList[f]().every(x => x.state === "ok"), f);
  const fErr = () => p.locator("dialog[open] [data-f-err]").innerText();
  const big = Buffer.alloc(20 * 1024 * 1024, 7);
  let fail = 2;
  await p.route("**/api/uploads**", async r => (r.request().url().includes("offset=") && fail-- > 0 ? r.abort() : r.continue()));
  await act("m");
  await p.setInputFiles("#qaDlg input[type=file]", { name: "demo.mp4", mimeType: "video/mp4", buffer: big });
  await p.fill("#qaMore", `With files ${tag}`);
  await p.fill("[data-qaq]", "7C1");
  await p.click('[data-qa-sess="t-live"]');
  ok((await names("qa")).join() === "demo.mp4", "the file stays in the list when the form redraws");
  await done("qa");
  ok(fail < 0, "two failed slices were sent again");
  ok(await drop("body", { files: [["image.png", "image/png", "x"]] }, "paste"), "a photo pasted with nothing focused");
  await drop("body", { files: [["notes.pdf", "application/pdf", "y"]] }, "dragover");
  ok(await p.locator("#qaDlg.qa-drag").count() === 1, "a dragged file lights the form");
  ok(await drop("body", { files: [["notes.pdf", "application/pdf", "y"]] }), "a file dropped beside the form does not open");
  await drop("#qaDlg [data-f-link]", { data: { "text/plain": "https://example.com/a https://example.com/b" } }, "paste");
  ok((await names("qa")).slice(1).join().replace(/\d+/, "N") === "Pasted image N.png,notes.pdf,example.com/a,example.com/b", `all are in the list: ${await names("qa")}`);
  ok(!(await drop("#qaMore", { files: [["image.png", "image/png", "x"]], data: { "text/plain": "a b", "text/html": "<b>a</b>" } }, "paste")), "text from Word stays text");
  await drop("body", { data: { "text/plain": "just words" } }, "paste");
  ok((await fErr()).includes("That is text"), "pasted words outside a field are explained");
  await p.locator("#qaDlg [data-f-link]").fill("not a link");
  await p.click("[data-qa-go]");
  ok((await fErr()).includes("not a link"), "a wrong link stops the send");
  await p.locator("#qaDlg [data-f-link]").fill("example.com/typed");
  await p.locator('[aria-label="Remove notes.pdf"]').click();
  await done("qa");
  ok(await p.evaluate(() => [...document.querySelectorAll("#qaDlg img.qa-th")].every(i => i.complete && i.naturalWidth)), "the photo shows its thumbnail");
  await p.locator("#qaDlg .qa-att").scrollIntoViewIfNeeded();
  await shot("message-files");
  ok(await p.evaluate(() => { const d = document.getElementById("qaDlg"); return d.scrollWidth <= d.clientWidth; }), "the file list does not widen the form");
  await p.click("[data-qa-go]");
  await toast("Sent to 7C1E2");
  const sent = readJson("relay.json").map(x => x.raw).find(x => x && x.includes(`With files ${tag}`)) || "";
  const file = (sent.match(/- (\/.*\.mp4) \(demo\.mp4\)/) || [])[1];
  ok(file && big.equals(fs.readFileSync(file)), "the agent's file is the same, byte for byte");
  ok(["example.com/a", "example.com/b", "https://example.com/typed"].every(x => sent.includes(x)) && !sent.includes("notes.pdf"), "links sent, the removed file not");

  // closing the file picker is not closing the form, and a file that changed on disk says so
  await act("r");
  await unpick("#qaDlg");
  await p.evaluate(() => { const f = new File(["x"], "moved.txt"); f.slice = () => ({ arrayBuffer: () => Promise.reject(new Error("NotReadableError")) }); attAdd(attOpen(), [f]); });
  await p.locator("#qaDlg [data-f-retry]").waitFor();
  ok((await p.locator("#qaDlg .qa-fl small").innerText()).includes("changed or moved"), "a file that changed on disk says so");
  await p.click("[data-qa-x]");
  ok(!(await p.evaluate(() => hasMsgDraft())), "no draft is left after closing the picker, then Cancel");

  // an upload that cannot finish says so, stops the send, and Retry goes on
  await act("b");
  await p.selectOption("#qaProd", "acme");
  await p.fill("#qaText", `Files fail ${tag}`);
  await p.unroute("**/api/uploads**");
  await p.route("**/api/uploads**", r => r.fulfill({ status: 507, json: { error: "the server disk is almost full: add a link instead" } }));
  await p.setInputFiles("#qaDlg input[type=file]", { name: "shot.txt", mimeType: "text/plain", buffer: Buffer.from("hi") });
  await p.locator("#qaDlg [data-f-retry]").waitFor();
  ok((await names("qa")).length === 1 && (await p.locator("#qaDlg .qa-fl small").innerText()).includes("disk is almost full"), "the reason is on the file");
  await p.click("[data-qa-go]");
  ok((await fErr()).includes("did not upload"), "a failed file stops the send");
  await shot("upload-failed");
  await p.unroute("**/api/uploads**");
  await p.keyboard.press("Escape");
  ok(await p.evaluate(() => hasMsgDraft()), "files alone make a draft");
  await act("b");
  await p.click("#qaDlg [data-f-retry]");
  await done("qa");
  await p.click("[data-qa-go]");
  await toast("#431");
  await closed();

  // Start an agent has its own form and takes files too
  await p.evaluate(() => { DATA.assign.dispatcher = "online"; DATA.relayConfigured = true; openAssign("healthy"); });
  await p.setInputFiles("#assignDrawer input[type=file]", { name: "plan.txt", mimeType: "text/plain", buffer: Buffer.from("plan") });
  await done("as");
  await unpick("#assignDrawer");
  ok((await names("as")).join() === "plan.txt", "closing the file picker keeps Start an agent open");
  await p.locator("[data-as-prov]").last().click();
  ok((await names("as")).join() === "plan.txt", "Start an agent keeps its files when it redraws");
  await p.locator("#assignDrawer .qa-att").scrollIntoViewIfNeeded();
  await shot("agent-files");
  await p.click("#asClose");
  ok(await p.evaluate(() => AS.files.length === 0), "closing Start an agent drops its files");
  ok(await drop("body", { files: [["a.png", "image/png", "x"]] }), "with no form open, a dropped file does not replace the page");

  // the N key stays out of text fields, and nothing scrolls sideways
  await act("r");
  await p.locator("#qaText").focus();
  await p.keyboard.type("n");
  ok((await p.inputValue("#qaText")) === "n" && !(await p.locator("#qaMenu").isVisible()), "n types in a field");
  await p.click("[data-qa-x]");
  ok(!(await p.evaluate(() => hasMsgDraft())), "Cancel drops the draft");
  ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "no sideways scroll");
  await shot("end");
  await p.close();
}
await browser.close();
cleanup();
console.log(`quick actions browser test: ${checks - problems.length}/${checks} checks passed\n${outDir}`);
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
