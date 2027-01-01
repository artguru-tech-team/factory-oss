// Playwright check for notes on prototypes (feature f11): the drawer at 1280 px, the shared link as an outsider.
// Run: PLAYWRIGHT=<playwright/index.mjs> node tests/test_proto_notes_browser.mjs   (SHOTS=/tmp saves /tmp/f11-*.png)
// Each check names its acceptance case (c1..c10 of factory-f11-annotation-mode-in-prototypes).

import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const pwPath = process.env.PLAYWRIGHT;
if (!pwPath) { console.error("Set PLAYWRIGHT to the path of playwright/index.mjs"); process.exit(2); }
const { chromium } = await import(pwPath);

const proc = spawn("python3", [path.join(__dirname, "setup_proto_notes_browser.py")], {
  cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["pipe", "pipe", "inherit"],
});
const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} };
process.on("exit", cleanup);
let out = "", waiters = [];
proc.stdout.on("data", c => { out += c; let i; while ((i = out.indexOf("\n")) !== -1) { const l = out.slice(0, i); out = out.slice(i + 1); waiters.shift()?.(l); } });
const line = () => new Promise(r => waiters.push(r));
const info = JSON.parse(await line());
const fy = (...a) => execFileSync(info.bin, a, { env: { ...process.env, FACTORY_HOME: info.home }, encoding: "utf8" });
const rebuild = async () => { proc.stdin.write("build\n"); await line(); };
const [A, B, C, D] = info.protos;

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const problems = [];
const check = (name, ok, extra = "") => { if (!ok) problems.push(`${name}${extra ? ": " + extra : ""}`); else console.log(`  ok  ${name}`); };
const shots = process.env.SHOTS || "";
const shot = async (page, name) => { if (shots) await page.screenshot({ path: path.join(shots, `f11-${name}.png`) }); };
// every note the owner sees (the CLI list shows the agent only the sent ones)
const notesOf = pid => (JSON.parse(fs.readFileSync(path.join(info.home, "proto-notes.json"), "utf8"))[pid] || []).filter(n => n.st !== "deleted");

async function owner() {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (m.type() === "error" && !/Content Security Policy|Failed to load resource/.test(m.text())) errors.push(m.text()); });
  page.on("dialog", d => d.accept());
  await page.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  return { page, errors, ctx };
}
async function open(page, pid) {
  if (await page.locator("#protoDrawer[open]").count()) { await page.keyboard.press("Escape"); }
  await page.locator(`.proto-lrow[data-popen="${pid}"] .nm`).first().click();
  await page.locator("#pnFrame").waitFor();
  await page.locator("#pnBox .pn-hd, #pnBox .banner, #pnBox h2").first().waitFor();
  await page.waitForTimeout(400);
}
const frame = page => page.frameLocator("#pnFrame");
async function pinNote(page, target, text) {
  if (!(await page.locator("[data-pn-annot][aria-pressed=true]").count())) await page.locator("[data-pn-annot]").click();
  await frame(page).locator(target).click();
  await page.locator("#pnText").waitFor();
  if (text != null) { await page.locator("#pnText").fill(text); await page.locator("#pnPop [data-pn-save]:not(.btn.sm.sh)").last().click(); await page.locator("#pnPop").waitFor({ state: "detached" }); }
}

try {
  const { page, errors } = await owner();

  // c1: Annotate, click an element, a numbered pin and a note box; Add note puts it in the list with the same number
  await open(page, A);
  await page.locator("[data-pn-annot]").click();
  await frame(page).locator("#disk").click();
  await page.locator("#pnText").waitFor();
  check("c1 a draft pin shows on the clicked element", (await frame(page).locator("#__fa .p.draft").count()) === 1);
  await shot(page, "c1-box");
  await page.locator("#pnText").fill("Show the total next to the percent.");
  await page.locator("#pnPop [data-pn-save]").last().click();
  await page.locator("#pnPop").waitFor({ state: "detached" });
  await page.waitForTimeout(300);
  const pin1 = frame(page).locator("#__fa .p:not(.draft)");
  check("c1 the saved note has pin number 1 on the element", (await pin1.count()) === 1 && (await pin1.innerText()) === "1");
  const row1 = page.locator("#pnBox .pn-note").first();
  check("c1 the Notes list shows it with the same number", (await row1.locator(".pn-nn").innerText()) === "1" && (await row1.innerText()).includes("Show the total"));
  await shot(page, "c1-saved");
  await page.locator("[data-pn-full]").click();
  check("c1 Review full screen shows the preview with the notes beside it", await page.locator(".pn-prev.pn-full .pn-side .pn-note").first().isVisible());
  await shot(page, "c1-full");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  check("c1 Esc steps back: annotating off, full screen off, the drawer still open",
    (await page.locator(".pn-full").count()) === 0 && (await page.locator("#protoDrawer[open]").count()) === 1);
  await page.locator("[data-pn-annot]").click();

  // c2: Add note with empty text: the message shows and nothing is saved
  await frame(page).locator("#tbl tr:nth-of-type(2)").click();
  await page.locator("#pnText").waitFor();
  await page.locator("#pnPop [data-pn-save]").last().click();
  check("c2 'Write what should change first.' shows", await page.locator("#pnErr").isVisible() && (await page.locator("#pnErr").innerText()) === "Write what should change first.");
  check("c2 nothing was saved", notesOf(A).length === 1);
  await page.locator("#pnPop [data-pn-cancel]").click();

  // c10: a save that fails keeps the text and Try again saves it
  await frame(page).locator("#tbl tr:nth-of-type(2)").click();
  await page.locator("#pnText").fill("I'd like to open the server from this row.");
  await page.route("**/api/proto-notes**", r => r.request().method() === "POST" ? r.abort() : r.continue());
  await page.locator("#pnPop [data-pn-save]").last().click();
  await page.locator("#pnPop [role=alert]:has-text('Your note was not saved')").waitFor();
  check("c10 an error says the note was not saved and the text is still there",
    (await page.locator("#pnText").inputValue()) === "I'd like to open the server from this row.");
  await shot(page, "c10-error");
  await page.unroute("**/api/proto-notes**");
  await page.locator("#pnPop [role=alert] [data-pn-save]").click();
  await page.locator("#pnPop").waitFor({ state: "detached" });
  check("c10 Try again saves it", notesOf(A).length === 2);

  // a page note, then send back all 3 (c4)
  await page.locator("[data-pn-page]").click();
  await page.locator("#pnText").fill("The page needs a way to ask the agent about one server.");
  await page.locator("#pnPop [data-pn-save]").last().click();
  await page.locator("#pnPop").waitFor({ state: "detached" });
  const sb = page.locator("#protoActions [data-pn-sendback]");
  check("c4 the button reads 'Send back with 3 notes'", (await sb.innerText()).trim() === "Send back with 3 notes");
  await sb.click();
  await page.locator(".pn-card").waitFor();
  await shot(page, "c4-dialog");
  await page.locator(".pn-card [data-psendback]").click();
  await page.locator("#pnBox .banner:has-text('Sent back v1 with 3 notes')").waitFor();
  const sent = notesOf(A);
  check("c4 every note was sent with its pin", sent.length === 3 && sent.every(n => n.st === "sent" && n.sent_v === 1) && sent.filter(n => n.sel).length === 2);
  const vA = JSON.parse(fy("--json", "proto", "show", A)).versions[0];
  check("c4 the version shows Sent back and the reason carries every note", vA.status === "sent-back" && sent.every(n => vA.sent_back_reason.includes(n.text)) && vA.sent_back_reason.includes("pin 1 on the element"));
  check("c4 the notes are read-only", (await page.locator("#pnBox [data-pn-edit], #pnBox [data-pn-del]").count()) === 0 && (await page.locator("[data-pn-annot]").count()) === 0);
  await shot(page, "c4-sent");

  // c5: untick one note: the dialog says it stays a draft, and it is listed under Kept for v2
  await open(page, B);
  await pinNote(page, "#disk", "Show the target next to the median.");
  await pinNote(page, "#ask", "Rename the button.");
  await page.locator("#protoActions [data-pn-sendback]").click();
  await page.locator(".pn-card").waitFor();
  const second = notesOf(B).find(n => n.text === "Rename the button.");
  await page.locator(`.pn-card [data-pn-sel="${second.id}"]`).click();
  check("c5 the dialog says the unticked note stays a draft for v2", (await page.locator(".pn-card").innerText()).includes("1 unticked note will stay as draft for v2"));
  await page.locator(".pn-card [data-psendback]").click();
  await page.locator("#pnBox .banner:has-text('Sent back v1 with 1 note')").waitFor();
  const kept = await page.locator("#pnBox").innerText();
  check("c5 the unticked note is listed under 'Kept for v2'", kept.includes("Kept for v2") && kept.split("Kept for v2")[1].includes("Rename the button."));
  await shot(page, "c5-kept");

  // c9: Validate with unsent notes warns, Validate anyway: list row Validated, drawer read-only with archived notes
  await open(page, C);
  await pinNote(page, "#title", "Bigger title.");
  await page.locator("[data-pn-annot]").click();  // stop annotating
  await page.locator("#protoActions [data-pvalidate]").click();
  const warn = page.locator("#protoActions [role=alertdialog]");
  await warn.waitFor();
  check("c9 a warning names how many notes are unsent", (await warn.innerText()).includes("1 note is not sent."));
  await shot(page, "c9-warn");
  await page.locator("[data-pn-validate-anyway]").click();
  await page.locator("#pnBox .banner:has-text('Validated v1')").waitFor();
  const arch = await page.locator("#pnBox").innerText();
  check("c9 the drawer lists the archived notes and has no Annotate", arch.includes("Archived notes, not sent") && arch.includes("Bigger title.") && (await page.locator("[data-pn-annot]").count()) === 0);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  check("c9 the list row reads Validated, with no unsent notes left", (await page.locator(`.proto-lrow[data-popen="${C}"] .pn-st`).innerText()) === "Validated" && (await page.locator(`.proto-lrow[data-popen="${C}"] .pn-b`).count()) === 0
    && JSON.parse(fy("--json", "proto", "show", C)).versions[0].status === "validated");
  await shot(page, "c9-validated");

  // c6: an outsider adds a note on the shared link; a second visitor with the same name sees none of it
  const out = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const op = await out.newPage();
  const outErrors = [];
  op.on("pageerror", e => outErrors.push(e.message));
  await op.goto(info.linkUrl, { waitUntil: "networkidle" });
  check("c7 a sent-back link says v1 was sent back", (await op.locator(".warn").innerText()).includes("The team sent version 1 back for changes"));
  await op.locator("#addNotes").click();
  await op.locator("#outName").fill("Sam");
  await op.locator("#saveName").click();
  await op.frameLocator("#proto").locator("#tbl tr:nth-of-type(3)").click();
  await op.locator("#noteTxt").fill("<b>db-1</b> should say when the backup ran");
  await op.locator("#saveNote").click();
  await op.locator("#side .nt").first().waitFor();
  check("c6 the outsider's note is saved and shown as text", (await op.locator("#side .nt .t").innerText()) === "<b>db-1</b> should say when the backup ran"
    && (await op.frameLocator("#proto").locator("#__fa .p.ext").count()) === 1);
  await shot(op, "c6-outsider");
  const other = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const op2 = await other.newPage();
  await op2.goto(info.linkUrl, { waitUntil: "networkidle" });
  await op2.locator("#side").waitFor();
  await op2.waitForTimeout(500);
  check("c6 another visitor with the same name sees none of it", (await op2.locator("#side .nt").count()) === 0 && (await op2.locator("#side").innerText()).includes("No notes yet"));
  check("c6 on a phone the shared page opens in the phone view", (await op2.locator('#tools [aria-pressed=true]').first().innerText()) === "Phone");
  await shot(op2, "c6-other-390");

  // c6 + c7: the owner sees it tagged with the name and the link, made on v1 after send-back
  await open(page, A);
  const kept7 = await page.locator("#pnBox").innerText();
  check("c6 the owner's list shows 'Sam · shared link'", kept7.includes("Sam · shared link"));
  check("c7 the owner sees it tagged 'made on v1 after send-back'", kept7.includes("made on v1 after send-back"));

  // c3: v2 arrives for the sent-back v1: answers with Show on v2, Fixed and Not fixed; Not fixed copies the note
  const page1 = notesOf(A).filter(n => n.st === "sent");
  const html = path.join(info.home, "servers.html");
  fy("proto", "add", "--product", "app", "--project", "p1", "--feature", "Infra lane", "--file", html);
  for (const n of page1) fy("proto", "notes", "answer", A, n.id, `Changed: ${n.text.slice(0, 20).trim()}`);
  await rebuild();
  await page.reload({ waitUntil: "networkidle" });  // a goto to the same page with a new hash would not load the new build
  await open(page, A);
  await shot(page, "c3-open");
  check("c3 v2 is the current version", (await page.locator("#protoDwSlide .props").innerText()).includes("v2"));
  const ans = page.locator("#pnAnswers");
  await ans.waitFor();
  const ansText = await ans.innerText();
  check("c3 each v1 note shows its answer with Show on v2, Fixed and Not fixed",
    page1.every(n => ansText.includes(`v2: Changed: ${n.text.slice(0, 20).trim()}`)) && (await ans.locator("[data-pn-show]").first().innerText()) === "Show on v2"
    && (await ans.locator("[data-pn-check$=':ok']").count()) === 3 && (await ans.locator("[data-pn-check$=':no']").count()) === 3);
  await ans.locator("[data-pn-show]").first().click();
  await page.waitForTimeout(300);
  check("c3 Show on v2 puts a green pin on v2", (await frame(page).locator("#__fa .p.ans").count()) === 1);
  await shot(page, "c3-answers");
  const first = page1.find(n => n.sel);
  await ans.locator(`[data-pn-check="${first.id}:no"]`).click();
  await page.locator("#pnAnswers :text('Not fixed: added to your v2 notes')").waitFor();
  const copy = notesOf(A).find(n => n.from === first.id);
  check("c3 Not fixed copies the note into the v2 notes", copy && copy.v === 2 && copy.st === "draft"
    && (await page.locator("#pnBox").innerText()).includes("Still not fixed: " + first.text));

  // c8: Settings all off, the project on: a new link takes notes; the link's own switch overrides both
  await page.keyboard.press("Escape");
  await page.goto(`${info.url}#/all/settings/share`, { waitUntil: "networkidle" });
  await page.locator("[data-pn-setall=off]").click();
  await page.waitForTimeout(400);
  await page.locator('[data-pn-setproj="p1"]').selectOption("on");
  await page.waitForTimeout(400);
  await shot(page, "c8-settings");
  const made = JSON.parse(fy("--json", "share", "list")).find(l => l.proto === D) ?? null;
  check("c8 no link of D yet", made === null);
  const link = JSON.parse(execFileSync("python3", ["-c", `import json,os;from factory import shares;print(json.dumps(shares.create(${JSON.stringify(D)},1,"anyone")))`],
    { cwd: repoRoot, env: { ...process.env, FACTORY_HOME: info.home, PYTHONPATH: repoRoot }, encoding: "utf8" }));
  check("c8 a new link in the project takes notes (all off, project on)", link.notesOn === true);
  await page.goto(`${info.url}#/all/projects/prototypes`, { waitUntil: "networkidle" });
  await open(page, D);
  const sw = page.locator(`#shareBox [data-sh-notes="${link.id}"][data-to]`).first();
  await sw.waitFor();
  check("c8 the link says its notes come from Settings", (await page.locator("#shareBox").innerText()).includes("Notes on comes from Settings"));
  await sw.click();
  await page.locator("#shareBox :text('This link overrides Settings')").waitFor();
  check("c8 the link's own switch overrides both", JSON.parse(fy("--json", "share", "list")).find(l => l.id === link.id).notesOn === false);

  check("no page errors on the dashboard", errors.length === 0, errors.join(" | "));
  check("no page errors on the shared page", outErrors.length === 0, outErrors.join(" | "));
} catch (e) {
  problems.push("crashed: " + (e.stack || e.message));
} finally {
  await browser.close();
  cleanup();
}
if (problems.length) { console.error("FAIL\n  " + problems.join("\n  ")); process.exit(1); }
console.log("all checks passed");
process.exit(0);
