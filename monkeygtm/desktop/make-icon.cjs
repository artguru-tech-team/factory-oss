// Generates build/icon.png (512x512, graphite square with a white "G") and build/dot.png
// (the taskbar overlay shown when the inbox has something). No dependencies.
const fs = require('fs'), zlib = require('zlib'), path = require('path')

function png(S, paint) {
  const px = Buffer.alloc(S * S * 4)
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const [r, g, b, a] = paint(x, y)
    px.set([r, g, b, Math.round(a * 255)], (y * S + x) * 4)
  }
  const raw = Buffer.alloc((S * 4 + 1) * S)
  for (let y = 0; y < S; y++) px.copy(raw, y * (S * 4 + 1) + 1, y * S * 4, (y + 1) * S * 4)
  const crcT = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0 })
  const crc = (buf) => { let c = 0xffffffff; for (const v of buf) c = crcT[(c ^ v) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0 }
  const chunk = (t, d) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const td = Buffer.concat([Buffer.from(t), d]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([l, td, c]) }
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(S, 0); ihdr.writeUInt32BE(S, 4); ihdr[8] = 8; ihdr[9] = 6
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))])
}

const S = 512, R = 104
const box = (x, y, x0, y0, x1, y1) => x >= x0 && x < x1 && y >= y0 && y < y1
const inG = (x, y) =>
  box(x, y, 148, 140, 364, 192) || // top
  box(x, y, 148, 140, 200, 372) || // left
  box(x, y, 148, 320, 364, 372) || // bottom
  box(x, y, 312, 248, 364, 372) || // right, lower half
  box(x, y, 260, 248, 364, 296)    // inner bar
const icon = png(S, (x, y) => {
  const dx = Math.max(R - x, 0, x - (S - 1 - R)), dy = Math.max(R - y, 0, y - (S - 1 - R))
  const a = Math.max(0, Math.min(1, 0.5 - (Math.sqrt(dx * dx + dy * dy) - R)))
  return inG(x, y) ? [255, 255, 255, a] : [17, 17, 19, a]
})
const D = 32
const dot = png(D, (x, y) => {
  const d = Math.hypot(x - 15.5, y - 15.5)
  const a = Math.max(0, Math.min(1, 14.5 - d))
  return d < 11.5 ? [245, 166, 35, a] : [255, 255, 255, a] // amber dot with a white ring
})
fs.mkdirSync(path.join(__dirname, 'build'), { recursive: true })
fs.writeFileSync(path.join(__dirname, 'build', 'icon.png'), icon)
fs.writeFileSync(path.join(__dirname, 'build', 'dot.png'), dot)
console.log('icons written')
