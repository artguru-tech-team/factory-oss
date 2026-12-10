// Playwright browser test for videos and images on an inbox answer, a roadmap note and a prototype send-back,
// at 1440 and 390 px. Usage: PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_attach_browser.mjs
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
const outDir = process.env.SHOTS_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "attach-shots-"));
fs.mkdirSync(outDir, { recursive: true });

const problems = [];
let checks = 0;
const browser = await chromium.launch({ args: ["--no-sandbox"] });

async function server() {
  const proc = spawn("python3", [path.join(__dirname, "setup_attach_browser.py")], {
    cwd: repoRoot, env: { ...process.env, PYTHONPATH: repoRoot }, stdio: ["ignore", "pipe", "inherit"],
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
  const read = rel => JSON.parse(fs.readFileSync(path.join(info.factoryHome, rel), "utf8"));
  const p = await browser.newPage({ viewport: { width: w, height: h }, hasTouch: w < 720, isMobile: w < 720 });
  const ok = (c, m) => { checks++; if (!c) problems.push(`${w}: ${m}`); };
  p.on("pageerror", e => problems.push(`${w}: page error: ${e.message}`));
  p.on("console", m => { if (m.type() === "error" && m.text().includes("Content Security Policy")) problems.push(`${w}: ${m.text()}`); });
  p.on("dialog", d => d.accept());
  const shot = n => p.screenshot({ path: path.join(outDir, `${n}-${w}.png`) });
  const noScroll = async n => ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${n}: horizontal scroll`);

  await p.goto(at("#/all/inbox"));
  // a real image and a real one-second video, made by the browser itself
  const media = await p.evaluate(async () => {
    const c = document.createElement("canvas"); c.width = 320; c.height = 180;
    const g = c.getContext("2d");
    const paint = t => { g.fillStyle = "#23252a"; g.fillRect(0, 0, 320, 180); g.fillStyle = "#e4f222"; g.fillRect(20 + t * 8, 70, 60, 40); };
    paint(0);
    const png = c.toDataURL("image/png").split(",")[1];
    const rec = new MediaRecorder(c.captureStream(30), { mimeType: "video/webm" });
    const parts = []; rec.ondataavailable = e => parts.push(e.data);
    const done = new Promise(r => rec.onstop = r);
    rec.start();
    for (let t = 0; t < 30; t++) { paint(t); await new Promise(r => setTimeout(r, 33)); }
    rec.stop(); await done;
    const bytes = new Uint8Array(await new Blob(parts).arrayBuffer());
    return { png, webm: btoa(String.fromCharCode(...bytes)) };
  });
  const png = name => ({ name, mimeType: "image/png", buffer: Buffer.from(media.png, "base64") });
  const webm = name => ({ name, mimeType: "video/webm", buffer: Buffer.from(media.webm, "base64") });
  const pdf = { name: "merge-notes.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  const ready = (box, n) => p.waitForFunction(([s, n]) => [...document.querySelectorAll(s)].filter(x => x.textContent.includes("· ready")).length === n,
    [`${box} .vb-fl li`, n], { timeout: 8000 });
  const fire = (selector, kind, files) => p.evaluate(([selector, kind, files]) => {
    const data = new DataTransfer();
    for (const one of files) data.items.add(new File([Uint8Array.from(atob(one.b64), c => c.charCodeAt(0))], one.name, { type: one.type }));
    const target = document.querySelector(selector);
    if (kind === "paste") target.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
    else for (const type of ["dragover", "drop"]) target.dispatchEvent(new DragEvent(type, { dataTransfer: data, bubbles: true, cancelable: true }));
  }, [selector, kind, files]);

  // ---------- a held request ----------
  const doIt = read("inbox.json").items.find(x => x.title === "Do it: tidy the table").id;
  await p.click(`#main [data-lever="${doIt}"]`);
  ok(await p.locator(`#main form[data-form="${doIt}"] textarea`).count() === 1 && await p.locator(`#main form[data-form="${doIt}"] .vb`).count() === 1, "a held request offers a note and the attach box");

  // ---------- an ask only code reads ----------
  const gate = read("inbox.json").items.find(x => x.from === "levels" && x.title === "Allow the next step?").id;
  const gateForm = `#main form[data-form="${gate}"]`;
  await p.click(`#main [data-lever="${gate}"]`);
  await p.setInputFiles(`${gateForm} .vb input[type=file]`, [png("gate.png")]);
  await ready(gateForm, 1);
  const says = await p.locator(`${gateForm} .vb-gets`).innerText();
  ok(says.startsWith("No agent reads this ask") && !says.includes("agent gets"), `an ask no agent reads says so: ${says}`);
  // a session linked after load gets the files, so the line must follow the thread
  const linked = await p.evaluate(id => {
    const lever = DATA.levers.find(x => x.id === id), say = () => { vbDraw("ib:" + id); return document.querySelector(`#main [data-vb="ib:${id}"] .vb-gets`).textContent; };
    lever.thread = "t-agent";
    const after = say();
    lever.thread = null;
    say();
    return after;
  }, gate);
  ok(linked.startsWith("What the agent gets"), `a linked ask names what the agent gets: ${linked}`);
  await p.locator(`${gateForm} .vb`).screenshot({ path: path.join(outDir, `inbox-code-only-${w}.png`) });
  // leaving the page discards the unsaved answer, files included
  await p.evaluate(() => { location.hash = "#/all/agents"; });
  await p.waitForSelector(gateForm, { state: "detached" });
  await p.evaluate(() => { location.hash = "#/all/inbox"; });
  await p.click(`#main [data-lever="${gate}"]`);
  ok(await p.locator(`${gateForm} .vb-fl li`).count() === 0, "a discarded answer keeps no file");

  // ---------- inbox answer ----------
  const lever = read("inbox.json").items.find(x => x.thread === "t-agent").id;
  const form = `#main form[data-form="${lever}"]`;
  await p.click(`#main [data-lever="${lever}"]`);
  ok((await p.locator(`${form} .vb`).innerText()).includes("Attach videos or images"), "the empty box has its button");
  await p.check(`${form} input[value=a]`);
  await shot("inbox-empty");
  await p.setInputFiles(`${form} .vb input[type=file]`, [webm("walkthrough.webm"), pdf, png("before.png")]);
  await ready(form, 2);
  ok((await p.locator(`${form} .vb-err`).innerText()).includes("merge-notes.pdf is not a video or an image"), "the PDF is refused by name");
  await fire(`${form} textarea`, "paste", [{ name: "image.png", type: "image/png", b64: media.png }]);
  await ready(form, 3);
  await fire(`${form} textarea`, "drop", [{ name: "after.png", type: "image/png", b64: media.png }]);
  await ready(form, 4);
  const names = await p.locator(`${form} .vb-fl b`).allInnerTexts();
  ok(names.some(n => n.startsWith("Pasted image")), `a paste is named: ${names}`);
  // the Ask panel stays open beside the page, so a paste on the page must still reach its box
  await p.click("#askBtn");
  ok(await p.evaluate(() => Boolean(vbOnly())), "with Ask open, the page's one box still takes a paste");
  const listed = await p.locator(`${form} .vb-fl li`).count();
  await fire("#askPanel", "paste", [{ name: "image.png", type: "image/png", b64: media.png }]);
  ok(await p.locator(`${form} .vb-fl li`).count() === listed, "a paste inside Ask adds nothing to the page's box");
  await p.evaluate(() => document.querySelector("#askPanel").close());
  await p.click(`${form} [aria-label="Remove after.png"]`);
  ok((await p.locator(`${form} .vb-gone`).innerText()).includes("Removed after.png"), "removal offers Undo");
  await p.click(`${form} [data-vundo]`);
  await ready(form, 4);
  await p.click(`${form} [aria-label="Remove after.png"]`);
  await p.click(`${form} [aria-label="Play walkthrough.webm"] >> nth=0`);
  ok(await p.locator(`${form} .vb-player video`).count() === 1, "Play opens a player");
  const gets = await p.locator(`${form} .vb-gets`).innerText();
  ok(gets.includes("3 files (1 video and 2 images") && gets.includes("no transcript"), `what the agent gets: ${gets}`);
  await noScroll("inbox with files");
  await p.locator(`${form} .vb`).scrollIntoViewIfNeeded();
  await shot("inbox-attached");

  // snoozing moves the open row to another section; its unsaved files go with it
  const inRow = `#main .ib[data-id="${lever}"]`;
  await p.click(`${form} [data-snz-menu]`);
  await p.click(`${inRow} .snz-menu [data-snz] >> nth=0`);
  await p.waitForSelector(`#main .snz-list .ib[data-id="${lever}"] form`);
  ok(await p.locator(`${form} .vb-fl li`).count() === 3, "a snoozed row keeps its unsaved files");
  await p.click(`${form} [data-snz-off]`);
  await p.waitForSelector(`${form} [data-snz-menu]`);
  ok(await p.locator(`${form} .vb-fl li`).count() === 3, "and still has them once woken");

  // a failed file and an unfinished one block Save
  await p.route("**/api/uploads?*", r => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":"the connection dropped"}' }));
  await p.setInputFiles(`${form} .vb input[type=file]`, [png("lost.png")]);
  await p.waitForSelector(`${form} [data-vretry]`);
  await p.click(`${form} button[type=submit]`);
  ok((await p.locator(`${form} .vb-err`).allInnerTexts()).some(t => t.includes("did not upload")), "a failed file blocks Save");
  ok(!fs.existsSync(path.join(info.factoryHome, "answers.json")) || !read("answers.json")[lever], "nothing was saved");
  await shot("inbox-failed");
  await p.unroute("**/api/uploads?*");
  let release;
  const held = new Promise(r => release = r);
  await p.route("**/api/uploads?*", async r => { await held; await r.continue(); });
  await p.click(`${form} [data-vretry]`);
  await p.click(`${form} button[type=submit]`);
  ok((await p.locator(`${form} .vb-err`).allInnerTexts()).some(t => t.includes("still uploading")), "an unfinished file blocks Save");
  release();
  await ready(form, 4);
  ok(!(await p.locator(`${form} .vb-err`).allInnerTexts()).some(t => t.includes("uploading")), "the message goes when the upload ends");
  await p.unroute("**/api/uploads?*");

  await p.fill(`${form} textarea`, "Ship it. The video shows the button.");
  await p.click(`${form} button[type=submit]`);
  await p.waitForFunction(id => document.querySelector(`#main [data-lever="${id}"]`)?.textContent.includes("with 1 video and 3 images"), lever);
  const saved = read("answers.json")[lever];
  ok(saved.files.length === 4, `4 files saved: ${JSON.stringify(saved.files)}`);
  ok(read("relay.json").some(e => e.text.includes(saved.files[0].id)), "the agent's message names the file");
  await p.click(`#main [data-lever="${lever}"]`);
  ok((await p.locator(`${form} .vb-sent`).innerText()).includes("4 files sent to the agent"), "the saved view counts the files");
  await p.waitForFunction(s => {
    const img = document.querySelector(`${s} .vb-files img`), v = document.querySelector(`${s} .vb-files video`);
    return img?.complete && img.naturalWidth > 0 && v?.readyState >= 1;
  }, form, { timeout: 8000 }).catch(() => ok(false, "the saved image and video load from the server"));
  await noScroll("inbox saved");
  await p.locator(`${form} .vb`).scrollIntoViewIfNeeded();
  await shot("inbox-saved");
  await p.click(`${form} [data-vedit]`);
  ok(await p.locator(`${form} .vb-fl li`).count() === 4, "Change files lists the saved ones");

  // ---------- roadmap note ----------
  const row = read("roadmap.json").items[0].id;
  await p.goto(at("#/acme/roadmap"));
  await p.click(`.rc[data-id="${row}"]`);
  await p.setInputFiles(".rm-drawer .vb input[type=file]", [webm("done-means.webm"), png("screen.png")]);
  await ready(".rm-drawer", 2);
  await p.fill("#f-n", "Done means: the agent opens the files.");
  await p.locator(".rm-drawer .vb").scrollIntoViewIfNeeded();
  await shot("roadmap-attached");
  await noScroll("roadmap");
  await p.click("#f-save");
  await p.waitForSelector('[data-act="undo"]');
  ok((await p.locator('[data-act="undo"]').locator("..").innerText()).includes("with 1 video and 1 image"), "the toast counts the files");
  ok(read("roadmap.json").items[0].files?.length === 2, "the row keeps both files");
  await p.click(`.rc[data-id="${row}"]`);
  ok(await p.locator(".rm-drawer .vb-fl li").count() === 2, "the reopened note lists its files");
  await p.click(".rm-drawer [data-close] >> nth=1");

  // ---------- prototype review ----------
  await p.goto(at("#/all/prototypes"));
  await p.click('[data-popen="acme-f1-export-audit-log-as-csv"]');
  await p.click("#protoDrawer [data-psbtoggle] >> nth=0");
  await p.fill("#protoSbReason", "The Retry button is too small. See the video.");
  await p.setInputFiles("#protoDrawer .vb input[type=file]", [webm("retry.webm"), png("states.png")]);
  await ready("#protoDrawer", 2);
  await p.locator("#protoDrawer .vb").scrollIntoViewIfNeeded();
  await shot("proto-attached");
  await p.click("#protoDrawer [data-psendback]");
  await p.waitForSelector("#protoDrawer .vb-cmt .vb-files video", { timeout: 8000 });
  ok(await p.locator("#protoDrawer .vb-cmt .vb-files figure").count() === 2, "both files sit next to the comment");
  ok(read("protos.json").find(x => x.id === "acme-f1-export-audit-log-as-csv").versions[0].sent_back_files?.length === 2, "the version keeps them");
  await p.locator("#protoDrawer .vb-cmt").scrollIntoViewIfNeeded();
  await noScroll("prototype sent back");
  await shot("proto-sent");

  await p.close();
  proc.kill("SIGTERM");
}

await browser.close();
console.log(`${checks} checks, ${problems.length} problems. Screenshots: ${outDir}`);
for (const x of problems) console.log("  " + x);
process.exit(problems.length ? 1 : 0);
