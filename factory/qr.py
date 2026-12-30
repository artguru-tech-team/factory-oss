"""A QR code for one short text (the phone pairing link), drawn as SVG. Byte mode, error correction M,
versions 1 to 10 (up to 213 bytes), after Project Nayuki's QR Code generator (MIT).
ponytail: one fixed mask (0) instead of scoring all eight; every mask decodes, the scored one only reads a little
easier on a bad camera. Score them if scans fail in practice."""
from .store import FactoryError

# error correction M, versions 1..10: EC codewords per block, number of blocks
_EC_PER_BLOCK = (10, 16, 26, 18, 24, 16, 18, 22, 22, 26)
_BLOCKS = (1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
_MASK = 0


def _raw_modules(ver):
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        k = ver // 7 + 2
        n -= (25 * k - 10) * k - 55
        if ver >= 7:
            n -= 36
    return n


def _mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    out = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            out[j] = _mul(out[j], root)
            if j + 1 < degree:
                out[j] ^= out[j + 1]
        root = _mul(root, 2)
    return out


def _rs_remainder(data, divisor):
    out = [0] * len(divisor)
    for b in data:
        f = b ^ out.pop(0)
        out.append(0)
        for i, c in enumerate(divisor):
            out[i] ^= _mul(c, f)
    return out


def _codewords(data, ver):
    """The data, padded, split in blocks, with their error correction, interleaved."""
    blocks, ec = _BLOCKS[ver - 1], _EC_PER_BLOCK[ver - 1]
    raw = _raw_modules(ver) // 8
    cap = (raw - ec * blocks) * 8
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in reversed(range(8 if ver < 10 else 16))]
    for b in data:
        bits += [(b >> i) & 1 for i in reversed(range(8))]
    bits += [0] * min(4, cap - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < cap // 8:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    short = blocks - raw % blocks
    short_len = raw // blocks
    div = _rs_divisor(ec)
    out_blocks, k = [], 0
    for i in range(blocks):
        dat = words[k:k + short_len - ec + (0 if i < short else 1)]
        k += len(dat)
        e = _rs_remainder(dat, div)
        if i < short:
            dat = dat + [0]  # a placeholder, skipped below, so every block has the same length
        out_blocks.append(dat + e)
    out = []
    for i in range(len(out_blocks[0])):
        for j, blk in enumerate(out_blocks):
            if i != short_len - ec or j >= short:
                out.append(blk[i])
    return out


def matrix(text):
    """The QR code of text as rows of booleans (True = dark)."""
    data = text.encode("utf-8")
    ver = next((v for v in range(1, 11)
                if 4 + (8 if v < 10 else 16) + 8 * len(data) <= (_raw_modules(v) // 8 - _EC_PER_BLOCK[v - 1] * _BLOCKS[v - 1]) * 8),
               None)
    if ver is None:
        raise FactoryError("text too long for a QR code")
    size = ver * 4 + 17
    mod = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        mod[y][x] = dark
        fn[y][x] = True

    for i in range(size):  # timing
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # finders and their separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    if ver > 1:
        n = ver // 7 + 2
        step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
        pos = list(reversed([size - 7 - i * step for i in range(n - 1)] + [6]))
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, n - 1), (n - 1, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    fmt = _MASK  # error correction M is format bits 00
    rem = fmt
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    fbits = ((fmt << 10) | rem) ^ 0x5412
    bit = lambda v, i: (v >> i) & 1 == 1  # noqa: E731
    for i in range(6):
        put(8, i, bit(fbits, i))
    put(8, 7, bit(fbits, 6))
    put(8, 8, bit(fbits, 7))
    put(7, 8, bit(fbits, 8))
    for i in range(9, 15):
        put(14 - i, 8, bit(fbits, i))
    for i in range(8):
        put(size - 1 - i, 8, bit(fbits, i))
    for i in range(8, 15):
        put(8, size - 15 + i, bit(fbits, i))
    put(8, size - 8, True)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vbits = (ver << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, bit(vbits, i))
            put(b, a, bit(vbits, i))
    words = _codewords(data, ver)
    i, right = 0, size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(words) * 8:
                    mod[y][x] = bit(words[i >> 3], 7 - (i & 7))
                    i += 1
        right -= 2
    for y in range(size):  # mask 0 on the data modules
        for x in range(size):
            if not fn[y][x] and (x + y) % 2 == 0:
                mod[y][x] = not mod[y][x]
    return mod


def svg(text, border=4):
    """The QR code of text as an SVG document: one path, dark on white."""
    m = matrix(text)
    n = len(m) + 2 * border
    d = "".join(f"M{x + border},{y + border}h1v1h-1z" for y, row in enumerate(m) for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{d}" fill="#000"/></svg>')
