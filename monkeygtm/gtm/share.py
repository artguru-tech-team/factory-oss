"""Temporary public links for single media files (adopted from Social Planner's share.js).

Instagram, Facebook and Buffer download images from a public URL; they have no upload from this PC.
A tiny server on 127.0.0.1:4311 serves ONLY files we explicitly share (random token per file, 1 hour),
and a free Cloudflare quick tunnel (no account) exposes just that server. The dashboard is never exposed.

A new tunnel's address can take its time to appear in public DNS: seconds on most days, far longer on 16, 18 and 23 Dec.
So one tunnel is kept for as long as it answers, across app restarts too; `warm()` opens it hours before a post needs it;
and a tunnel that only waits for its address is never thrown away, because a new one starts the wait again.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets as _secrets
import shutil
import signal
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import db
from .db import GtmError

PORT = 4311
LINK_TTL = 3600        # a shared file stays reachable for 1 hour
BIN = db.STATE / "bin" / "cloudflared.exe"
NOTE = db.STATE / "tunnel.json"  # the tunnel that is running: the next server takes it over instead of waiting for a new one
LOG = db.STATE / "logs" / "tunnel.log"
DOWNLOAD = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TUNNEL_START = 150     # seconds; quick tunnels took ~90 s to answer on 16 Dec (was 45: HOO-35)
FRESH_WAIT = 150       # a call that had to open the tunnel itself waits this long for its address, then says "later"
SLOW = 3 * 3600        # an address that hasn't appeared after this long never will: open another tunnel
MISSES = 3             # a tunnel that worked is given up after this many failed checks in a row, a minute apart
# DNS-over-HTTPS by IP address: this PC's own DNS drops out at times (getaddrinfo failed), and the checks must
# not depend on it (HOO-35). Cloudflare runs trycloudflare.com, so 1.1.1.1 sees a new hostname first.
DOH_JSON = ("https://1.1.1.1/dns-query?name=%s&type=A", "https://8.8.8.8/resolve?name=%s&type=A",
            "https://cloudflare-dns.com/dns-query?name=%s&type=A", "https://dns.google/resolve?name=%s&type=A")
DOH_CURL = "https://1.1.1.1/dns-query"

_shares: dict[str, tuple[Path, float]] = {}
_lock = threading.Lock()
_server = None
# born: when it was opened. live: its links have worked. checked: when one last did. misses: failed checks in a row.
_tunnel = {"proc": None, "url": None, "born": 0.0, "live": False, "checked": 0.0, "misses": 0}
CHECK_EVERY = 90       # re-check a tunnel that answered within this many seconds only after this long
WARM_EVERY = 5 * 60    # and this often while it only stands ready for the next post
NO_LINK = "no working public link"  # how every failure below starts: the platform never got the file (see posts._no_link)
OUTAGE_PAUSE = 10 * 60  # 3 dead tunnels in a row = Cloudflare trouble: say so at once for this long, not 15 min per post
_down = {"until": 0.0}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _serve(self, body: bool):
        if self.path == "/ok":  # what warm() asks for: says the tunnel works, shows nothing
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        parts = self.path.split("/")
        token = parts[2] if len(parts) > 2 and parts[1] == "m" else ""
        item = _shares.get(token)
        if not item or item[1] < time.time() or not item[0].is_file():
            self.send_response(404)
            self.end_headers()
            return
        data = item[0].read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(item[0].name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def do_GET(self):
        self._serve(True)

    def do_HEAD(self):
        self._serve(False)


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # a carousel is fetched several files at once; Python's 5 would refuse some


def _start_server():
    global _server
    if _server:
        return
    _server = _Server(("127.0.0.1", PORT), _Handler)
    threading.Thread(target=_server.serve_forever, name="gtm-share", daemon=True).start()


def _binary() -> Path:
    if BIN.is_file():
        return BIN
    BIN.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(DOWNLOAD, timeout=120) as r:
        BIN.write_bytes(r.read())
    return BIN


def _exe_of(pid: int) -> str:
    """The program a running process belongs to, '' when it's gone (its number may be another program's by now)."""
    if os.name != "nt":
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return ""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    h = wintypes.HANDLE(h)
    try:
        code, buf, n = wintypes.DWORD(), ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return ""
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(h)


class _Left:
    """Our tunnel, left running by the server before this one. Only ever our own cloudflared: T3 runs one too."""

    def __init__(self, pid: int):
        self.pid = pid

    def poll(self):
        return None if os.path.normcase(_exe_of(self.pid)) == os.path.normcase(str(BIN.resolve())) else 1

    def kill(self):
        if self.poll() is None:
            os.kill(self.pid, signal.SIGTERM)  # on Windows this ends the process


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


def _adopt() -> bool:
    """Take over the tunnel the last server left running (the app was restarted): its address already works."""
    try:
        t = json.loads(NOTE.read_text("utf-8"))
        p, url, born = _Left(int(t["pid"])), str(t["url"]), float(t["born"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if p.poll() is not None or not _host(url):
        return False
    _tunnel.update(proc=p, url=url, born=born, live=bool(t.get("live")), checked=0.0, misses=0)
    return True


def _note() -> None:
    NOTE.write_text(json.dumps({"pid": _tunnel["proc"].pid, **{k: _tunnel[k] for k in ("url", "born", "live")}}), "utf-8")


def _start_tunnel() -> str:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "wb") as f:  # a file, not a pipe: the tunnel outlives this server when the app restarts
        proc = subprocess.Popen([str(_binary()), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"],
                                stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, creationflags=_NO_WINDOW)
    log, born = "", time.time()
    while time.time() < born + TUNNEL_START and proc.poll() is None:
        time.sleep(0.5)
        log = LOG.read_text("utf-8", "replace")
        m = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", log)
        if m and "Registered tunnel connection" in log:
            _tunnel.update(proc=proc, url=m[0], born=born, live=False, checked=0.0, misses=0)
            _note()
            return m[0]
    if proc.poll() is None:
        proc.kill()
    raise GtmError(f"Cloudflare tunnel didn't start: {log[-300:]}", 502)


def _open() -> bool:
    """Have a tunnel: the one running, the one the last server left, else a new one. True: it was opened just now."""
    if _tunnel["proc"] and _tunnel["proc"].poll() is not None:
        stop()
    if _tunnel["url"] or _adopt():
        return False
    _start_tunnel()
    return True


def _in_dns(host: str) -> bool | None:
    """Does public DNS know this address? None: nobody answered (we're offline), so it proves nothing."""
    no = 0
    for url in DOH_JSON:
        try:
            req = urllib.request.Request(url % host, headers={"accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=6) as r:
                if json.loads(r.read()).get("Answer"):
                    return True
                no += 1
        except (OSError, ValueError):
            continue
        if no == 2:
            break
    return False if no else None


def stop() -> None:
    p = _tunnel.get("proc")
    if p:
        try:
            p.kill()
        except OSError:
            pass
        NOTE.unlink(missing_ok=True)
    _tunnel.update(proc=None, url=None, born=0.0, live=False, checked=0.0, misses=0)


def _answers(url: str) -> str:
    """'' when the link answers 200 from the internet, else why not. Quick tunnels can die while
    cloudflared stays alive, so a running process proves nothing: fetch the real link. curl resolves
    through DNS-over-HTTPS, so this PC's DNS cache (or a local getaddrinfo failure) can't fool the check."""
    curl = shutil.which("curl")
    if curl:
        try:
            r = subprocess.run([curl, "-sS", "-o", os.devnull,
                                "-w", "%{http_code}", "--max-time", "20", "--doh-url",
                                DOH_CURL, url],
                               capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW)
            code = (r.stdout or "").strip()[-3:]
            return "" if code == "200" else f"HTTP {code or '000'} {(r.stderr or '').strip()[:160]}"
        except (OSError, subprocess.SubprocessError) as e:
            return f"curl: {e}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
            return "" if r.status == 200 else f"HTTP {r.status}"
    except Exception as e:  # noqa: BLE001 - any failure means the link is not usable
        return str(e)[:160]


def _verified(url: str) -> str:
    """Check a shared link a few times (a fresh hostname can take a moment). '' when it works."""
    why = ""
    for i in range(4):
        why = _answers(url)
        if not why:
            return ""
        time.sleep(5 + 5 * i)
    return why


def _trouble(url: str, live: bool, born: float, wait: float = 0, ask=None) -> str:
    """'' when this link works from outside. "late": its address isn't in public DNS yet, also not within `wait` seconds.
    "offline": this PC can't tell. Anything else says why the tunnel is dead."""
    until = time.time() + wait
    while not (there := _in_dns(_host(url))) and time.time() < until:
        time.sleep(5)
    if there is None:
        return "offline"
    if not there:
        return "late" if not live and time.time() - born < SLOW else "its address isn't in public DNS"
    why = (ask or _answers)(url)
    return "offline" if why.startswith(("HTTP 000", "curl:")) else why


def _works(base: str) -> None:
    with _lock:
        if _tunnel["url"] == base:
            first = not _tunnel["live"]
            _tunnel.update(live=True, checked=time.time(), misses=0)
            if first:
                _note()
    _down["until"] = 0.0


def warm() -> bool:
    """Asked every minute while a post needs a link in the next hours: opens the tunnel early and watches for its address,
    so a slow day at Cloudflare costs the wait beforehand, not the post's time. True once links work. Never waits."""
    if not _tunnel["url"] and time.time() < _down["until"]:
        return False
    with _lock:
        _start_server()
        try:
            _open()
        except GtmError:
            stop()
            _down["until"] = time.time() + OUTAGE_PAUSE
            return False
        base, born, live = _tunnel["url"], _tunnel["born"], _tunnel["live"]
        if live and not _tunnel["misses"] and time.time() - _tunnel["checked"] < WARM_EVERY:
            return True
    why = _trouble(f"{base}/ok", live, born)
    if not why:
        _works(base)
    elif why not in ("late", "offline"):
        with _lock:
            if _tunnel["url"] == base:
                _tunnel["misses"] += 1
                if _tunnel["misses"] >= MISSES:
                    stop()  # it's dead: the next minute opens another
    return not why


def public_url(file: Path) -> str:
    """An https URL for one local file, valid for about an hour, checked to answer from outside.
    A dead tunnel is replaced by a new one, up to 3 tunnels; one that only waits for its address is kept."""
    file = Path(file).resolve()
    if not file.is_file():
        raise GtmError(f"no such file: {file}", 404)
    if not _tunnel["url"] and time.time() < _down["until"]:
        raise GtmError(f"{NO_LINK}: new Cloudflare addresses don't work right now (next try after "
                       f"{time.strftime('%H:%M', time.localtime(_down['until']))})", 502)
    errors = []
    for attempt in range(3):
        with _lock:
            _start_server()
            try:
                fresh = _open()
            except GtmError as e:  # e.g. getaddrinfo failed while cloudflared registers: try again
                errors.append(str(e)[:200])
                stop()
                time.sleep(10)
                continue
            token = _secrets.token_urlsafe(18)
            _shares[token] = (file, time.time() + LINK_TTL)
            base, born, live = _tunnel["url"], _tunnel["born"], _tunnel["live"]
            url = f"{base}/m/{token}/{urllib.parse.quote(file.name)}"
            if live and time.time() - _tunnel["checked"] < CHECK_EVERY:
                return url
        why = _trouble(url, live, born, FRESH_WAIT if fresh else 0, _verified)
        if not why:
            _works(base)
            return url
        if why == "late":
            raise GtmError(f"{NO_LINK}: Cloudflare hasn't published our new address yet "
                           f"(waiting since {time.strftime('%H:%M', time.localtime(born))})", 502)
        if why == "offline":
            raise GtmError(f"{NO_LINK}: this PC couldn't reach it (offline?)", 502)
        errors.append(f"{base}: {why}")
        with _lock:
            if _tunnel["url"] == base:
                stop()  # a dead quick tunnel: the next try starts a new hostname
    _down["until"] = time.time() + OUTAGE_PAUSE
    raise GtmError(f"{NO_LINK} after 3 tunnels: " + " | ".join(errors)[-600:], 502)
