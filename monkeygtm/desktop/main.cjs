// MonkeyGTM desktop: keeps the dashboard server (and its agent schedule) running in the background.
// - starts `python -m gtm serve` from the repo, restarts it if it dies, reuses one already running
// - closing the window hides it to the tray; Quit is in the tray menu
// - starts with Windows (hidden), notifies when something new lands in the inbox
const { app, BrowserWindow, Tray, Menu, Notification, nativeImage, shell } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')

const PORT = 3050
const URL = `http://127.0.0.1:${PORT}/`
const ICON = path.join(__dirname, 'build', 'icon.png')
const DOT = path.join(__dirname, 'build', 'dot.png')
const ROOT = process.env.GTM_ROOT
  || (app.isPackaged ? fs.readFileSync(path.join(process.resourcesPath, 'root.txt'), 'utf8').trim() : path.resolve(__dirname, '..'))
const LOG_DIR = path.join(ROOT, 'state', 'logs')
const startHidden = process.argv.includes('--hidden')

app.setAppUserModelId('dev.gtmonkey.app') // Windows notifications

let win = null, tray = null, child = null, quitting = false, loaded = false
let backoff = 2000, startedAt = 0, lastInbox = null

// ---------------------------------------------------------------- server

function request(method, p, body) {
  return new Promise((resolve) => {
    const data = body ? JSON.stringify(body) : null
    const req = http.request({ host: '127.0.0.1', port: PORT, path: p, method, timeout: 4000,
      headers: data ? { 'Content-Type': 'application/json', 'X-GTM': '1', 'Content-Length': Buffer.byteLength(data) } : {} },
    (res) => {
      let buf = ''
      res.setEncoding('utf8')
      res.on('data', (c) => (buf += c))
      res.on('end', () => { try { resolve({ status: res.statusCode, json: JSON.parse(buf) }) } catch { resolve(null) } })
    })
    req.on('error', () => resolve(null))
    req.on('timeout', () => { req.destroy(); resolve(null) })
    if (data) req.write(data)
    req.end()
  })
}
const ping = async () => { const r = await request('GET', '/api/bootstrap'); return r && r.status === 200 ? r.json : null }

function log(line) {
  try { fs.mkdirSync(LOG_DIR, { recursive: true }); fs.appendFileSync(path.join(LOG_DIR, 'desktop.log'), `${new Date().toISOString()} ${line}\n`) } catch {}
}

function spawnServer(cmd, pre) {
  fs.mkdirSync(LOG_DIR, { recursive: true })
  const out = fs.openSync(path.join(LOG_DIR, 'server.log'), 'a')
  const p = spawn(cmd, [...pre, '-m', 'gtm', 'serve'], {
    cwd: ROOT, windowsHide: true, stdio: ['ignore', out, out],
    env: { ...process.env, PYTHONPATH: ROOT, PYTHONUTF8: '1', PYTHONUNBUFFERED: '1' },
  })
  p.once('spawn', () => fs.closeSync(out))
  return p
}

async function ensureServer() {
  if (quitting || child) return
  if (await ping()) return // another server (a terminal `gtm serve`) is already up: use it
  let p = spawnServer('python', [])
  p.once('error', (e) => {
    p.failed = true
    if (child === p) child = null
    if (e.code !== 'ENOENT') return log(`server spawn failed: ${e.message}`)
    log('python not on PATH; trying the py launcher')
    child = spawnServer('py', ['-3'])
    child.once('error', (e2) => { child = null; log(`no Python found: ${e2.message}`) })
    watch(child)
  })
  child = p
  watch(p)
}

function watch(p) {
  startedAt = Date.now()
  log(`server started (pid ${p.pid})`)
  p.once('exit', (code) => {
    if (child === p) child = null
    if (quitting || p.failed) return
    backoff = Date.now() - startedAt > 60000 ? 2000 : Math.min(backoff * 2, 60000)
    log(`server exited (code ${code}); restarting in ${backoff / 1000}s`)
    setTimeout(ensureServer, backoff)
  })
}

// ---------------------------------------------------------------- window

const loadingPage = (msg) => 'data:text/html;charset=utf-8,' + encodeURIComponent(
  `<body style="margin:0;height:100vh;display:grid;place-items:center;background:#111113;color:#a1a1a6;font:14px system-ui">
   <div style="text-align:center"><div style="font:600 18px system-ui;color:#ededed;margin-bottom:6px">MonkeyGTM</div>${msg}</div></body>`)

function createWindow() {
  win = new BrowserWindow({
    width: 1440, height: 900, minWidth: 980, minHeight: 620, title: 'MonkeyGTM', show: false,
    backgroundColor: '#111113', autoHideMenuBar: true, icon: ICON,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  win.setMenuBarVisibility(false)
  win.loadURL(loadingPage('Starting the dashboard…'))
  win.once('ready-to-show', () => { if (!startHidden) win.show() })
  win.webContents.on('before-input-event', (e, input) => { // no app menu, so wire reload by hand
    if (input.type === 'keyDown' && (input.key === 'F5' || (input.control && input.key.toLowerCase() === 'r'))) {
      e.preventDefault(); win.webContents.reloadIgnoringCache()
    }
  })
  win.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' } })
  win.webContents.on('will-navigate', (e, url) => {
    if (!url.startsWith(URL) && !url.startsWith('data:')) { e.preventDefault(); shell.openExternal(url) }
  })
  win.on('close', (e) => {
    if (quitting) return
    e.preventDefault()
    win.hide()
    if (!settings().hiddenTipShown) {
      saveSettings({ hiddenTipShown: true })
      notify('MonkeyGTM is still running', 'Agents keep working in the background. Find it in the tray (bottom right).')
    }
  })
}

function show(hash) {
  if (!win) return
  if (win.isMinimized()) win.restore()
  win.show(); win.focus()
  if (hash && loaded) win.webContents.executeJavaScript(`location.hash = ${JSON.stringify(hash)}`).catch(() => {})
}

async function loadWhenReady() {
  for (let i = 0; !quitting; i++) {
    if (await ping()) { loaded = true; return win.loadURL(URL) }
    if (i === 20) win.loadURL(loadingPage(`The dashboard server isn't answering.<br>Log: ${path.join(LOG_DIR, 'server.log')}`))
    await new Promise((r) => setTimeout(r, 1000))
  }
}

// ---------------------------------------------------------------- tray, inbox, settings

const SETTINGS = () => path.join(app.getPath('userData'), 'settings.json')
function settings() { try { return JSON.parse(fs.readFileSync(SETTINGS(), 'utf8')) } catch { return {} } }
function saveSettings(patch) { try { fs.writeFileSync(SETTINGS(), JSON.stringify({ ...settings(), ...patch }, null, 2)) } catch {} }

function notify(title, body, onClick) {
  if (!Notification.isSupported()) return
  const n = new Notification({ title, body, icon: ICON })
  if (onClick) n.on('click', onClick)
  n.show()
}

const atLogin = () => app.getLoginItemSettings({ args: ['--hidden'] }).openAtLogin
const AUTOSTART_OFF = path.join(ROOT, 'state', 'autostart-off') // the owner unticked "Start with Windows"
function setAtLogin(on) {
  app.setLoginItemSettings({ openAtLogin: on, args: ['--hidden'] })
  try { on ? fs.rmSync(AUTOSTART_OFF, { force: true }) : fs.writeFileSync(AUTOSTART_OFF, 'off') } catch {}
}
// A renamed or moved exe loses its Windows startup entry: put it back unless the owner turned it off.
function keepAutostart() { if (app.isPackaged && !atLogin() && !fs.existsSync(AUTOSTART_OFF)) setAtLogin(true) }

async function runAgents() {
  const r = await request('POST', '/api/runs/trigger', { job: 'work' })
  if (r && r.status === 200) notify('Agents started', 'They pick up the queue and report back in your inbox.')
  else notify("Agents didn't start", (r && r.json && r.json.error) || 'The dashboard server is not answering.')
}

function buildMenu(inbox) {
  tray.setToolTip(inbox ? `MonkeyGTM: ${inbox} waiting for you` : 'MonkeyGTM: all clear')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: inbox ? `Open inbox (${inbox} waiting)` : 'Open MonkeyGTM', click: () => show(inbox ? '#/inbox' : null) },
    { label: 'Chat with the team', click: () => show('#/chat') },
    { label: 'See the team', click: () => show('#/team') },
    { label: 'Run agents now', click: runAgents },
    { type: 'separator' },
    { label: 'Start with Windows', type: 'checkbox', checked: atLogin(), enabled: app.isPackaged, click: (i) => setAtLogin(i.checked) },
    { label: 'Open logs folder', click: () => shell.openPath(LOG_DIR) },
    { type: 'separator' },
    { label: 'Quit MonkeyGTM (stops agents)', click: () => { quitting = true; app.quit() } },
  ]))
}

let seenRuns = null, lastMsgId = null
const agentName = (d, id) => ((d.team || []).find((a) => a.id === id) || {}).name || 'An agent'

function teamNews(d) {
  // a run that was running last time and has now finished
  const running = new Set((d.runs || []).filter((r) => r.status === 'running').map((r) => r.id))
  if (seenRuns) {
    for (const r of d.runs || []) {
      if (seenRuns.has(r.id) && !running.has(r.id)) {
        const who = r.agent ? agentName(d, r.agent) : 'The team'
        notify(r.status === 'failed' ? `${who}'s run failed` : `${who} finished`, (r.summary || '').slice(0, 180) || 'See what changed on the Team page.', () => show('#/team'))
      }
    }
  }
  seenRuns = running
  // new replies in Chat
  const msgs = (d.messages || []).filter((m) => m.author !== 'owner')
  const top = msgs.length ? msgs[msgs.length - 1].id : 0
  if (lastMsgId !== null && top > lastMsgId) {
    const m = msgs[msgs.length - 1]
    notify(`${agentName(d, m.author)} replied in Chat`, m.body.replace(/[#*_`>]/g, '').slice(0, 180), () => show('#/chat'))
  }
  lastMsgId = top
}

async function pollInbox() {
  const d = await ping()
  if (!d) { if (!child) ensureServer(); return }
  teamNews(d)
  const n = (d.counts && d.counts.inbox) || 0
  if (lastInbox !== null && n > lastInbox) {
    const k = n - lastInbox
    notify(`${k} new in your inbox`, 'An agent needs a decision, a review or your move.', () => show('#/inbox'))
  }
  if (n !== lastInbox) {
    buildMenu(n)
    if (win) win.setOverlayIcon(n ? nativeImage.createFromPath(DOT) : null, n ? `${n} waiting` : '')
  }
  lastInbox = n
}

// ---------------------------------------------------------------- app

if (!app.requestSingleInstanceLock()) app.quit()
else {
  app.on('second-instance', () => show())
  app.whenReady().then(async () => {
    Menu.setApplicationMenu(null)
    if (app.isPackaged && !settings().loginSet) { setAtLogin(true); saveSettings({ loginSet: true }) }
    keepAutostart()
    tray = new Tray(nativeImage.createFromPath(ICON).resize({ width: 16, height: 16 }))
    tray.on('click', () => show())
    buildMenu(0)
    createWindow()
    await ensureServer()
    await loadWhenReady()
    pollInbox()
    setInterval(pollInbox, 15 * 1000)
  })
  app.on('window-all-closed', (e) => e.preventDefault()) // keep running in the tray
  app.on('before-quit', () => {
    quitting = true
    if (child) { log('stopping server'); child.kill() }
  })
}
