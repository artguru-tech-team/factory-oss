// Runs the freshly built installer silently (per user, no admin), then starts MonkeyGTM.
const fs = require('fs'), path = require('path'), { spawnSync, spawn } = require('child_process')
const dir = path.join(__dirname, 'release')
const exe = fs.readdirSync(dir).filter((f) => /^MonkeyGTM Setup .*\.exe$/.test(f))
  .map((f) => path.join(dir, f)).sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs)[0]
if (!exe) { console.error('no installer in release/; run npm run dist first'); process.exit(1) }
console.log('installing', path.basename(exe))
const r = spawnSync(exe, ['/S'], { stdio: 'inherit' }) // the installer closes a running MonkeyGTM first
if (r.status !== 0) { console.error('installer failed', r.status); process.exit(1) }
const app = path.join(process.env.LOCALAPPDATA, 'Programs', 'gtmonkey-desktop', 'MonkeyGTM.exe')
spawn('cmd', ['/c', 'start', '', app], { detached: true, stdio: 'ignore', windowsHide: true }).unref()
console.log('installed and started:', app)
