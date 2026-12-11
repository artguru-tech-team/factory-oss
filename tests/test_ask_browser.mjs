// Playwright check for the Ask panel (1280 and 390 px). Opens by / and Ctrl/Cmd-K, a / typed in a textarea stays a
// character, the chip shows the row id and can be removed, a question is sent, `factory reply` answers it and the
// answer appears. Also: one draft per item, Escape and N around the open panel, an override whose thread closed, a
// failed and a forgotten question. "Do it": "merge it" needs your yes and adds one Today row, which is approved
// (desktop) or rejected (mobile); a plain request is sent. Ask buttons on session, release, job and project rows.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_ask_browser.mjs   (SHOTS=<dir> saves screenshots)

import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
if (!process.env.PLAYWRIGHT) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(process.env.PLAYWRIGHT);

const proc = spawn("python3", [path.join(__dirname, "setup_ask_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"] });
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
const info = await new Promise((resolve, reject) => {
  let buf = "";
  proc.stdout.on("data", c => { buf += c; const i = buf.indexOf("\n"); if (i !== -1) resolve(JSON.parse(buf.slice(0, i))); });
  proc.on("exit", code => { if (code) reject(new Error(`setup exited ${code}`)); });
}).catch(e => { console.error(e); cleanup(); process.exit(1); });

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name} ${extra}`); else console.log(`  ok  ${name}`); };
const file = f => path.join(info.factoryHome, f);
const asks = () => { try { return fs.readFileSync(file("asks.jsonl"), "utf8").trim().split("\n").map(JSON.parse); } catch (_) { return []; } };
const factory = (...args) => execFileSync(path.join(repoRoot, "bin", "factory"), args,
  { env: { ...process.env, FACTORY_HOME: info.factoryHome }, stdio: "pipe" });
// skips the store lock: safe because nothing else writes these files while the case runs
const rewrite = (f, fn) => { fs.writeFileSync(file(f + ".t"), fn(fs.readFileSync(file(f), "utf8"))); fs.renameSync(file(f + ".t"), file(f)); };
const archive = (thread, at) => execFileSync("python3", ["-c",
  "import sqlite3,sys\nwith sqlite3.connect(sys.argv[1]) as c: c.execute('update orchestration_v2_projection_threads set archived_at=? where thread_id=?',(sys.argv[3] or None,sys.argv[2]))",
  file("statev2.sqlite"), thread, at]);

async function runView(name, viewport, { asked, other }) {
  console.log(`[${name}] ${viewport.width}x${viewport.height} (${asked}, ${other})`);
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("console", m => { if (m.type() === "error" && !m.text().includes("Content Security Policy") && !m.text().includes("Failed to load resource")) errors.push(m.text()); });
  page.on("pageerror", e => errors.push(e.message));
  const chip = page.locator("#askCtx"), box = page.locator("#askIn"), thread = page.locator("#askTh");
  const isOpen = () => page.evaluate(() => document.querySelector("#askPanel").open);
  const loaded = () => page.waitForSelector("#askAgent");
  const picked = () => page.locator("#askAgent option:checked").innerText();
  const close = () => page.click("[data-ask-close]");
  const askRow = async id => { await page.click(`[data-ask-kind=inbox][data-ask-id=${id}]`); await loaded(); };
  const noScroll = async what => check(`no horizontal scroll: ${what}`, await page.evaluate(() =>
    document.scrollingElement.scrollWidth <= document.scrollingElement.clientWidth + 1
    && [...document.querySelectorAll("#askPanel[open] *")].every(e => e.closest("pre,.ask-chip") || e.getBoundingClientRect().right <= innerWidth + 1)));

  const shot = async what => { if (process.env.SHOTS) await page.screenshot({ path: path.join(process.env.SHOTS, `${name}-${what}.png`) }); };
  const outbox = () => { try { return JSON.parse(fs.readFileSync(file("relay.json"), "utf8")); } catch (_) { return []; } };
  const count = async () => +(await page.locator(".inbox .panel-h .ct").innerText());

  await page.goto(`${info.url}#/all/inbox/waiting`, { waitUntil: "networkidle" });
  await page.waitForSelector(".ib");
  await noScroll("inbox");

  // Do it: a gated word is held in Today, a plain request is sent
  const before = await count(), merge = `merge it (${name})`, rerun = `re-run the checks (${name})`;
  const level = page.locator("#askLv");
  await askRow(asked);
  await box.fill(merge);
  check("preview: needs your yes", (await level.innerText()).includes("Needs your yes"), await level.innerText());
  await shot("1-preview");
  await page.click("#askDo");
  await thread.locator("text=Filed in Today").waitFor();
  const held = asks().find(a => a.text === merge);
  check("held: filed, not sent", !!held?.item && !held.msg && !outbox().some(e => e.raw === merge), JSON.stringify(held));
  check("Today count goes up by 1", await count() === before + 1, `${before} -> ${await count()}`);
  await noScroll("panel with a held request");
  await shot("2-held");
  await box.fill(rerun);
  check("preview: sends", (await level.innerText()).startsWith("Do it sends this"), await level.innerText());
  await page.click("#askDo");
  await thread.locator(`text=${rerun}`).waitFor();
  await page.waitForFunction(() => !document.querySelector("#askIn").value);
  const plain = asks().find(a => a.text === rerun);
  check("a plain Do it is sent once", !!plain?.msg && !plain.item && outbox().filter(e => e.raw === rerun).length === 1, JSON.stringify(plain));
  await shot("3-sent");
  await thread.locator("[data-ask-today]").click();
  const row = page.locator(`.ib[data-id=${held.item}]`);
  await row.locator("form").waitFor();
  const shown = await row.innerText();
  check("the Today row shows request, agent and item", [merge, "Agent: ", `inbox ${asked}`].every(t => shown.includes(t)), shown);
  check("it offers no message-a-session box", await row.locator(".ib-msg").count() === 0);
  await noScroll("held row open");
  await row.scrollIntoViewIfNeeded();
  await shot("4-today");
  const choice = name === "desktop" ? "approve" : "reject";
  check("it says the agent still asks before the four gates", shown.includes("still run `factory ask`"), shown);
  await row.locator(`input[value=${choice}]`).check();
  await row.locator("button[type=submit]").click();
  await row.waitFor({ state: "detached" });
  const told = await page.locator("#toast").innerText();
  check("the toast says what happened", told.startsWith(choice === "approve" ? "Queued for " : "Rejected. Nothing was sent."), told);
  await shot("5-answered");
  check("the answered request leaves Today", await count() === before);
  await page.waitForTimeout(500);
  check(`${choice}: sent ${choice === "approve" ? "once" : "never"}`, outbox().filter(e => e.raw === merge).length === (choice === "approve" ? 1 : 0));
  await askRow(asked);
  check("the panel shows the outcome", (await thread.innerText()).includes(choice === "approve" ? "Do it" : "Rejected. Nothing was sent."), await thread.innerText());
  await close();

  // a "Do it" that was not delivered offers no second agent: the first one may still act on it
  rewrite("relay.json", t => JSON.stringify(JSON.parse(t).map(e => e.id === plain.msg ? { ...e, state: "stale", lastError: "thread no longer live" } : e)));
  await askRow(asked);
  await thread.locator(".ask-m.err").first().waitFor();
  check("a Do it offers no factory PM", await thread.locator(`[data-ask-pm="${plain.id}"]`).count() === 0 && plain.thread !== "free2");
  await close();

  for (const [kind, hash, chipText] of [
    ["session", "#/all/agents/sessions", "Session ·"], ["session", "#/all/agents/control", "Session ·"],
    ["release", "#/all/ship/release/products", "Release · Acme web"], ["job", "#/all/health/jobs", "Job · nightly-backup"],
    ["project", "#/all/projects/cards", "ds"]]) {
    await page.goto(`${info.url}${hash}`);
    const button = page.locator(`#main [data-ask-kind=${kind}]${kind === "project" ? "[data-ask-id=ds]" : ""}`).first();
    await button.waitFor({ timeout: 15000 });
    await noScroll(hash);
    await button.evaluate(e => e.scrollIntoView({ block: "center" }));
    await shot(`row-${hash.split("/").slice(2).join("-")}`);
    await button.click();
    await loaded();
    check(`${kind} row on ${hash}: Ask opens with its chip`, (await chip.innerText()).includes(chipText), await chip.innerText());
    await close();
  }
  await page.goto(`${info.url}#/all/inbox/waiting`);
  await page.waitForSelector(".ib");

  // a record as stored before the menu moved: the id is the view, so the same screen still shows it
  const before5 = `asked before the menu moved (${name})`;
  fs.appendFileSync(file("asks.jsonl"), JSON.stringify({ id: `qold${name}`, mode: "ask", to: "Factory PM", thread: "free2",
    ctx: { kind: "page", id: "all/inbox/waiting", label: "inbox > waiting", product: null },
    text: before5, at: new Date().toISOString(), msg: null, reply: "answered then", repliedAt: new Date().toISOString(), fellBack: null }) + "\n");

  await page.keyboard.press("/");
  await loaded();
  await thread.locator(`text=${before5}`).waitFor({ timeout: 5000 }).catch(() => {});
  check("a conversation stored under the old page id still shows", (await thread.innerText()).includes(before5), await thread.innerText());
  check("/ opens with the page chip", (await chip.innerText()).includes("Today > Waiting on me"), await chip.innerText());
  await page.keyboard.type("a/b");
  check("/ in the panel's textarea stays a character", await box.inputValue() === "a/b");
  await box.fill("");
  await page.keyboard.press("Escape");
  check("Escape closes", !(await isOpen()));
  for (const key of ["Control+k", "Meta+k"]) {
    await page.keyboard.press(key);
    check(`${key} opens`, await isOpen());
    await close();
  }
  await page.click(`[data-lever=${asked}]`);
  const note = page.locator("#main textarea[name=note]");
  await note.click();
  await page.keyboard.type("n/a");
  check("/ in an answer note stays a character", await note.inputValue() === "n/a" && !(await isOpen()));
  await note.fill("");

  await askRow(asked);
  check("chip shows the row id", (await chip.innerText()).includes(asked));
  check("the item's thread is picked", (await picked()).includes("ship the release"), await picked());
  await box.fill("typed for this row");
  await close();
  await askRow(other);
  check("a draft stays with its item", await box.inputValue() === "");
  await close();
  await askRow(asked);
  check("the item's draft is back", await box.inputValue() === "typed for this row");
  await page.click("[data-ask-rm]");
  await loaded();
  check("chip removed", (await chip.innerText()).includes("No context"));
  check("removing the chip keeps the text", await box.inputValue() === "typed for this row");

  const question = `What needs me? (${name})`;
  await box.fill(question);
  await box.press("Enter");
  await page.waitForSelector("#askTh .ask-m.sys");
  const sent = asks().filter(a => a.text === question);
  check("sent once, with no context, to the factory PM", sent.length === 1 && sent[0].ctx === null && sent[0].thread === "free2", JSON.stringify(sent));
  check("the box is empty after sending", await box.inputValue() === "");
  factory("reply", sent[0].id, "Nothing urgent.\n---details---\n```\npytest -q tests/test_a_very_long_file_name_that_has_to_scroll_inside_its_box.py::test_totals\n```");
  await page.waitForSelector("#askTh >> text=Nothing urgent.", { timeout: 15000 });
  check("the answer appears", true);
  await page.locator("#askTh summary").last().click();
  await noScroll("panel with an answer");

  check("an open panel in use holds the reload", await page.evaluate(() => { dirty = false; return !quiet(); }));  // the note typed above set dirty
  await page.evaluate(() => document.activeElement.blur());
  await page.keyboard.press("n");
  check("N opens + New beside the panel", await page.evaluate(() => !!document.querySelector(":popover-open")));
  await page.keyboard.press("Escape");
  check("Escape on that menu leaves the panel open", await isOpen());
  await close();

  // the owner overrides to a second item thread, which then closes: the panel must send where it says
  await askRow(asked);
  await page.selectOption("#askAgent", "free1");
  archive("free1", new Date().toISOString());
  await box.fill(`first (${name})`);
  await box.press("Enter");
  await page.waitForFunction(() => document.querySelector("#askAgent") && !document.querySelector("#askAgent option[value=free1]"));
  check("the closed override is dropped", (await picked()).includes("ship the release"), await picked());
  await box.fill(`second (${name})`);
  await box.press("Enter");
  await page.waitForFunction(t => document.querySelector("#askTh").innerText.includes(t), `second (${name})`);
  const second = asks().find(a => a.text === `second (${name})`);
  check("the next question goes to the shown agent", second?.thread === "busy" && !second.fellBack, JSON.stringify(second));
  await close();
  archive("free1", "");

  // delivery failed: the factory PM is offered
  const first = asks().find(a => a.text === `first (${name})`);
  await page.waitForTimeout(500);  // let the relay finish with the new entries
  rewrite("relay.json", t => JSON.stringify(JSON.parse(t).map(e => e.id === second.msg ? { ...e, state: "stale", lastError: "thread no longer live" } : e)));
  await askRow(asked);
  const toPm = thread.locator(`[data-ask-pm="${second.id}"]`);
  check("a failed question offers the factory PM", await toPm.count() === 1);
  await noScroll("failed question");
  await toPm.click();
  await page.waitForFunction(() => document.querySelectorAll("#askTh .ask-m.me").length >= 3);
  check("it is sent to the factory PM", asks().some(a => a.text === second.text && a.thread === "free2"));
  await close();

  // the relay forgot a day-old question: closed, not "waiting"
  rewrite("relay.json", t => JSON.stringify(JSON.parse(t).filter(e => e.id !== first.msg)));
  rewrite("asks.jsonl", t => t.trim().split("\n").map(JSON.parse)
    .map(a => JSON.stringify(a.id === first.id ? { ...a, at: "2020-01-01T00:00:00Z" } : a)).join("\n") + "\n");
  await askRow(asked);
  check("a forgotten question is closed", (await thread.innerText()).includes("no answer recorded"));

  check("no console errors", errors.length === 0, errors.join(" | "));
  await page.close();
}

try {
  await runView("desktop", { width: 1280, height: 800 }, info.items.desktop);
  await runView("mobile", { width: 390, height: 844 }, info.items.mobile);
  if (problems.length) { console.error(`\nFAILED (${problems.length}):\n` + problems.join("\n")); process.exitCode = 1; }
  else console.log("\nAsk panel browser checks PASSED.");
} finally {
  await browser.close();
  cleanup();
}
