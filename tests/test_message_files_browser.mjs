/* Browser test for attached media in the nine boxes that send an agent a message: session message, steer, the
   message about an inbox item, Ask panel, PM talk, feature and PR card send-backs, autopilot ask-again and a changed
   default. Files upload to the real server; each send is caught on its way out (tests/test_message_files.py covers
   what the server does with it). Desktop 1440x900 and mobile 390x844.
   Run: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_message_files_browser.mjs */
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
let pw = process.env.PLAYWRIGHT;
if (!pw) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
if (!pw.endsWith(".mjs") && !pw.endsWith(".js")) pw = path.join(pw, "index.mjs");
const { chromium } = await import(pw);
const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "message-files-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const problems = [];
let checks = 0;
const browser = await chromium.launch({ args: ["--no-sandbox"] });
const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const png = name => ({ name, mimeType: "image/png", buffer: Buffer.from(PNG, "base64") });

async function server() {
  const proc = spawn("python3", [path.join(__dirname, "setup_attach_browser.py")], {
    cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "ignore"],
  });
  const info = await new Promise((resolve, reject) => {
    let buf = "";
    proc.stdout.on("data", c => { buf += c; const i = buf.indexOf("\n"); if (i !== -1) resolve(JSON.parse(buf.slice(0, i))); });
    proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
  });
  process.on("exit", () => proc.kill("SIGTERM"));
  return { info, proc };
}

for (const [w, h] of [[1440, 900], [390, 844]]) {
  const { info, proc } = await server();
  const base = new URL(info.url);
  const at = hash => `${base.origin}/${base.search}${hash}`;
  const p = await browser.newPage({ viewport: { width: w, height: h }, hasTouch: w < 720, isMobile: w < 720 });
  p.setDefaultTimeout(Number(process.env.STEP_TIMEOUT) || 8000);
  const ok = (c, m) => { checks++; if (!c) problems.push(`${w}: ${m}`); };
  p.on("pageerror", e => problems.push(`${w}: page error: ${e.message}`));
  p.on("console", m => { if (m.type() === "error" && m.text().includes("Content Security Policy")) problems.push(`${w}: ${m.text()}`); });
  p.on("dialog", d => d.accept());

  const sent = [];
  let gate = null; // holds the next POST to one url until released, and fails it when asked
  const hold = (url, fail) => { let release; gate = { url, fail, wait: new Promise(r => { release = r; }) }; return release; };
  await p.route(/\/api\/(messages|control|ask|pm\/talk|board|autopilot|protos)(\?|$)/, async route => {
    const r = route.request(), url = new URL(r.url()).pathname;
    if (r.method() !== "POST") {
      if (url === "/api/pm/talk") return route.fulfill({ json: { set: true, live: true, thread: "t-agent", items: [] } });
      if (url === "/api/control") {
        const real = await (await route.fetch()).json();
        return route.fulfill({ json: { ...real, agents: [{ id: "c1", thread: "t-agent", hc: "AG1", project: "healthy", accountLabel: "claude", state: "running", title: "export button" }] } });
      }
      return route.continue();
    }
    const body = r.postDataJSON();
    sent.push({ url, body });
    if (gate?.url === url) {
      const g = gate; gate = null; await g.wait;
      if (g.fail) return route.fulfill({ status: 500, json: { error: "not saved" } });
    }
    const entry = { id: "m-" + sent.length, thread: body.thread || "t-agent", state: "queued", at: new Date().toISOString(),
      raw: body.text || "1 file, no text.", text: body.text || "", files: (body.files || []).map(f => ({ id: f.id, name: "shot.png", size: 70 })) };
    return route.fulfill({ json: url === "/api/protos" ? { to: "the agent" } : url === "/api/control" ? { ok: true, entry } : { ...entry, msg: entry.id } });
  });

  const box = k => `[data-vb="${k}"]`;
  // pick a file the way the box offers it, and wait until it is on the server
  const attach = async (k, chat) => {
    await p.setInputFiles(chat ? `[data-vclip="${k}"]` : `${box(k)} input[type=file]`, [png("shot.png")]);
    await p.waitForFunction(s => [...document.querySelectorAll(s)].some(x => x.textContent.includes("· ready")), `${box(k)} .vb-fl li`);
  };
  const posted = async url => {
    for (let i = 0; i < 150; i++) {
      const x = sent.find(s => s.url === url);
      if (x) return x.body;
      await p.waitForTimeout(100);
    }
    return null;
  };
  const check = async (n, url) => {
    const body = await posted(url);
    ok(body && body.files?.length === 1 && typeof body.files[0].id === "string", `${n}: the file goes with the send: ${JSON.stringify(body)}`);
    sent.length = 0;
    return body || {};
  };
  const look = async n => {
    await p.evaluate(() => [...document.querySelectorAll(".vb-fl li")].filter(x => x.getClientRects().length).at(-1)?.scrollIntoView({ block: "center" }));
    // a file row the chat layout squeezes shows no name
    ok(await p.evaluate(() => [...document.querySelectorAll(".vb-fl li")].filter(x => x.getClientRects().length).every(x => x.getBoundingClientRect().width >= 240)), `${n}: the file row is squeezed`);
    ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${n}: horizontal scroll`);
    await p.screenshot({ path: path.join(outDir, `${n}-${w}.png`) });
  };
  const emptied = async (n, k) => ok(await p.waitForFunction(s => !document.querySelector(s), `${box(k)} .vb-fl li`).then(() => true, () => false), `${n}: the box empties after the send`);
  const open = async hash => {
    await p.goto("about:blank"); // a hash change alone keeps the last step's panel and data
    await p.goto(at(hash), { waitUntil: "networkidle" });
    // what the fixture does not have: a live session and a configured relay
    await p.evaluate(() => {
      DATA.relayConfigured = true;
      if (!DATA.agents.some(a => a.hc === "AG1")) DATA.agents.push({ hc: "AG1", thread: "t-agent", canReceive: true, state: "running", project: "healthy", task: "export button", who: "claude", since: new Date().toISOString() });
      render();
    });
  };

  // ---------- message about an inbox item, and its answer beside it ----------
  await open("#/all/inbox");
  const lever = await p.evaluate(() => DATA.levers.find(l => l.thread === "t-agent").id);
  await p.click(`#main [data-lever="${lever}"]`);
  const lm = `lm:${lever}`;
  await p.waitForSelector(`[data-vclip="${lm}"]`, { state: "attached" });
  ok(!(await p.locator(box(lm)).isVisible()), "inbox item message: an empty chat box shows only the paperclip");
  ok(await p.locator(`[data-lm-send="${lever}"]`).isDisabled(), "inbox item message: nothing to send yet");
  await attach(lm, true);
  ok(await p.locator(`[data-lm-send="${lever}"]`).isEnabled(), "inbox item message: a file alone can be sent");
  // a paste outside any field still goes to the answer, not to the chat box beside it
  await p.evaluate(b64 => {
    const data = new DataTransfer();
    data.items.add(new File([Uint8Array.from(atob(b64), c => c.charCodeAt(0))], "image.png", { type: "image/png" }));
    document.body.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
  }, PNG);
  ok(await p.locator(`#main ${box("ib:" + lever)} .vb-fl li`).count() === 1, "a paste beside the fields goes to the answer");
  await look("inbox-item-message");
  await p.fill(`[data-lm-text="${lever}"]`, "a");
  await p.fill(`[data-lm-text="${lever}"]`, "");
  ok(await p.locator(`[data-lm-send="${lever}"]`).isEnabled(), "inbox item message: clearing the words keeps the file sendable");
  await p.press(`[data-lm-text="${lever}"]`, "Control+Enter");
  let body = await check("inbox item message", "/api/messages");
  ok(body.item === lever && body.text === "", "inbox item message: it quotes the item and needs no words");
  await emptied("inbox item message", lm);
  ok(await p.locator(".msg-thread-list .vb-files img").count() >= 1, "inbox item message: the sent file shows with the message");
  await look("inbox-item-sent");
  await p.locator(".msg-thread-list").screenshot({ path: path.join(outDir, `inbox-item-sent-list-${w}.png`) });

  // ---------- session message ----------
  await open("#/all/agents");
  await p.evaluate(() => { location.hash = "#/all/agents/sessions"; });
  await p.locator('[data-agent-msg="AG1"]').first().click();
  await p.waitForSelector('[data-vclip="ms:AG1"]', { state: "attached" });
  await attach("ms:AG1", true);
  await look("session-message");
  await p.click('[data-agent-form="AG1"] button[type=submit]');
  await check("session message", "/api/messages");
  await emptied("session message", "ms:AG1");
  ok(await p.locator(".msg-thread .vb-files img").count() >= 1, "session message: the sent file shows with the message");

  // ---------- steer ----------
  await open("#/all/agents/control");
  await p.waitForFunction(() => DATA.control?.agents?.some(a => a.id === "c1"));
  await p.evaluate(() => { ctrlFilter = "all"; ctrlOpenSteerId = "c1"; render(); });
  await attach("st:c1", true);
  await look("steer");
  await p.click('[data-ctrl-act="send-steer"][data-id="c1"]');
  body = await check("steer", "/api/control");
  ok(body.action === "message" && body.text === "", "steer: a file alone is a message");

  // ---------- Ask panel ----------
  await open("#/all/inbox");
  await p.keyboard.press("/");
  await p.waitForSelector("#askClip [data-vclip]", { state: "attached" });
  const ak = await p.getAttribute("#askZone", "data-vzone");
  await attach(ak, true);
  await p.fill("#askIn", "why is this row waiting?");
  await look("ask-panel");
  await p.click('#askForm button[type=submit]');
  await check("Ask panel", "/api/ask");
  await emptied("Ask panel", ak);
  // the owner removes the context chip while the question is on its way: its file must not stay behind
  await p.evaluate(id => askContext({ kind: "inbox", id }, false), lever);
  await attach(await p.getAttribute("#askZone", "data-vzone"), true);
  await p.fill("#askIn", "and this one?");
  let release = hold("/api/ask");
  await p.click('#askForm button[type=submit]');
  await check("Ask panel, second question", "/api/ask");
  await p.evaluate(() => askContext(null, true));
  release();
  ok(await p.waitForFunction(() => !vbLists[askVk(null)]?.length).then(() => true, () => false), "Ask panel: a sent file stays behind after the chip is removed");

  // ---------- PM talk ----------
  await open("#/all/agents/pm");
  await p.evaluate(() => askOpen({ kind: "pm", id: "factory" }));  // the talk box is the Ask panel with the factory PM context
  await p.waitForSelector('#askPm [data-vclip="pm:talk"]', { state: "attached" });
  ok(await p.evaluate(() => !hasMsgDraft()), "PM talk: nothing unsent before a file is added");
  await attach("pm:talk", true);
  // files and no words, panel closed: the 5-minute reload must still wait for them
  await p.evaluate(() => askClose());
  ok(await p.evaluate(() => hasMsgDraft()), "PM talk: a file with no words holds the reload after the panel closes");
  await p.evaluate(() => askOpen({ kind: "pm", id: "factory" }));
  await p.waitForSelector('#askPm [data-vclip="pm:talk"]', { state: "attached" });
  await look("pm-talk");
  await p.click("[data-pm-askf] .pm-send");
  await check("PM talk", "/api/pm/talk");
  await emptied("PM talk", "pm:talk");
  // a file taken out after a failed send is not sent by Retry
  await p.setInputFiles('[data-vclip="pm:talk"]', [png("one.png"), png("two.png")]);
  await p.waitForFunction(() => vbLists["pm:talk"]?.length === 2 && vbLists["pm:talk"].every(f => f.state === "ok"));
  release = hold("/api/pm/talk", true);
  await p.click("[data-pm-askf] .pm-send");
  release();
  await p.waitForSelector("[data-pm-retry]");
  sent.length = 0;
  await p.locator(`${box("pm:talk")} [data-vdel]`).nth(1).click();
  await p.click("[data-pm-retry]");
  await check("PM talk retry", "/api/pm/talk");
  await emptied("PM talk retry", "pm:talk");
  // removed and put back while its send is out: still the same file, so it leaves the box with the send
  await attach("pm:talk", true);
  release = hold("/api/pm/talk");
  await p.click("[data-pm-askf] .pm-send");
  await check("PM talk, undo during the send", "/api/pm/talk");
  await p.locator(`${box("pm:talk")} [data-vdel]`).click();
  await p.locator(`${box("pm:talk")} [data-vundo]`).click();
  release();
  await emptied("PM talk, undo during the send", "pm:talk");
  // an unsent file holds the reload only while its box can still be reached
  const held = key => p.evaluate(k => { vbLists[k] = Object.assign([{ file: {}, state: "ok" }], { key: k }); const h = hasMsgDraft(); delete vbLists[k]; return h; }, key);
  ok(await held("ms:AG1") && !await held("ms:GONE"), "a session box holds the reload while its session is listed, and lets go once it is gone");

  // ---------- feature card send-back ----------
  await open("#/acme/projects/cards/disputes");
  await p.locator('#drawer [data-ff-act="sbtoggle"][data-id="f9"]').first().click();
  const vk = await p.getAttribute("#drawer .ff-sb:not([hidden]) [data-vzone]", "data-vzone");
  await attach(vk, false);
  await p.locator('#drawer [data-ff-note][data-id="f9"]').fill("the button is hidden");
  await look("feature-send-back");
  await p.locator('#drawer [data-ff-act="sendback"][data-id="f9"]').click();
  body = await check("feature send-back", "/api/protos"); // the page waits out its Undo time first
  ok(body.action === "sendback", "feature send-back: it is a send-back");

  // ---------- PR card send-back ----------
  await open("#/all/inbox");
  await p.evaluate(() => {
    const card = (id, num) => ({ id, repo: "acme/app", num, col: "review", title: "Export button", pr: { number: num + 4 }, labels: [] });
    DATA.board = { ...(DATA.board || {}), cards: [card("b1", 3), card("b2", 4)] };
    openBoardDrawer("b1");
  });
  await p.click("#boardDrawer [data-bsbtoggle]");
  await attach("bd:b1", false);
  await p.click("#boardDrawer [data-bsendback]");
  ok(await p.locator("#boardSbErr").isVisible() && !sent.length, "PR card: a send-back still needs words");
  await p.fill("#boardSbReason", "the accents break");
  await look("pr-card-send-back");
  release = hold("/api/board");
  await p.click("#boardDrawer [data-bsendback]");
  await check("PR card", "/api/board");
  // the answer for one card lands while the owner is writing on another
  await p.keyboard.press("Escape");
  await p.evaluate(() => openBoardDrawer("b2"));
  await p.click("#boardDrawer [data-bsbtoggle]");
  await attach("bd:b2", false);
  release();
  await p.waitForTimeout(500);
  ok(await p.evaluate(() => document.getElementById("boardDrawer").open && vbLists["bd:b2"]?.length === 1), "PR card: another card's drawer and file survive a late answer");

  // ---------- autopilot ask again ----------
  await open("#/all/inbox");
  await p.evaluate(() => {
    DATA.autopilot.projects = [{ project: "healthy", thread: "t-agent", goal: "", goal_status: "proposed", proposal: { goal: "finish the export", why: "next", at: new Date().toISOString() }, events: {}, every_hours: 4, history: [], enabled: false }];
    openApEdit("healthy");
  });
  await p.click("[data-ap-toggle-reask]");
  await attach("ap:healthy", false);
  await look("autopilot-ask-again");
  release = hold("/api/autopilot");
  await p.click('[data-ap-send-reask="healthy"]');
  body = await check("autopilot ask again", "/api/autopilot");
  ok(body.action === "ask", "autopilot: it asks again");
  await p.keyboard.press("Escape");
  release();
  await p.waitForTimeout(500);
  ok(await p.evaluate(() => !document.getElementById("apDrawer").open), "autopilot: a late answer does not reopen a closed drawer");

  // ---------- changing a default choice ----------
  await open("#/all/settings/policies/levels");
  await p.waitForFunction(() => DATA.levels?.actions);  // the page draws the levels once they are loaded
  // a redraw from the levels poll can drop the row between two steps, so draw it and press Change in one
  await p.waitForFunction(() => {
    pending409.add("a90");  // the inbox poll keeps a lever it is told about; the fixture server does not know this one
    if (!DATA.levers.some(l => l.id === "a90")) DATA.levers.push({ id: "a90", project: "healthy", kind: "applied", applied: true, title: "Where should the button sit?", options: [["a", "In the toolbar"], ["b", "In the row menu"]], reco: "a", why: "", from: "claude", thread: "t-agent", at: new Date().toISOString() });
    render();
    const b = document.querySelector('[data-lv-default="a90"] [data-lever="a90"]');
    if (b) b.click();
    return Boolean(b);
  });
  await attach("ib:a90", false);
  await look("default-change");
  let answered = null;
  await p.route(/\/api\/answers(\?|$)/, r => {
    if (r.request().method() !== "POST") return r.continue();
    answered = r.request().postDataJSON();
    return r.fulfill({ json: {} });
  });
  await p.click('form[data-form="a90"] button[type=submit]');
  await p.waitForTimeout(500);
  ok(answered?.a90?.files?.length === 1, `default change: the file goes with the answer: ${JSON.stringify(answered)}`);

  await p.close();
  proc.kill("SIGTERM");
}
await browser.close();
console.log(`${checks} checks, ${problems.length} problems. Screenshots: ${outDir}`);
for (const x of problems) console.log("  " + x);
process.exit(problems.length ? 1 : 0);
