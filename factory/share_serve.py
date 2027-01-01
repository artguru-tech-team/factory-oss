"""The server outsiders reach through a shared prototype link (`factory share serve`, port 3049).

Separate from factory/serve.py, like public_serve.py: it has no route into the dashboard or its APIs. Routes, all
under one share token (shares.py):
  GET  /s/<token>        the gate (switched off, expired, email, code) or the prototype page
  GET  /s/<token>/p      the prototype file, sandboxed, with no network and no form target
  POST /s/<token>/email  mail a code to an invited address
  POST /s/<token>/code   check the code; the right one sets a session cookie for this link only
  GET  /s/<token>/notes  the notes this browser made on the link (feature f11), when the link takes notes
  POST /s/<token>/notes  add, edit or delete one of them (JSON); the first one sets a visitor cookie for this link
Every request finds the link again, so switching it off or its end time takes effect on the next one.
Gate pages carry no script. The prototype page carries one (share_notes.js, under a nonce) only when the link takes
notes: it reaches /notes of its own link and nothing else. Nothing is logged: the path holds the token.
"""
import hashlib
import json
import secrets
import html
import os
import re
import sys
from contextlib import ExitStack
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import notes, notify, shares, store

PATH = re.compile(rf"/s/({shares.TOKEN.pattern})(/p|/email|/code|/notes)?")
COOKIE = "fs"
VISITOR = "fv"  # who made a note, for this link only: notes are shown back only to the browser that made them
MAX_FORM = 2048
MAX_NOTE_BODY = 4096
PAGE_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'")


def notes_csp(nonce):
    return PAGE_CSP + f"; script-src 'nonce-{nonce}'; connect-src 'self'"


def _script():
    with open(os.path.join(os.path.dirname(__file__), "share_notes.js"), encoding="utf-8") as f:
        return f.read()
# the prototype runs in an opaque origin with no storage, no network and no form target: nothing it does can be saved
FRAME_CSP = ("sandbox allow-scripts allow-forms allow-modals; default-src 'none'; script-src 'unsafe-inline'; "
             "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
             "form-action 'none'; base-uri 'none'; frame-ancestors 'self'")

STYLE = """*{box-sizing:border-box}html{background:#08090a;color:#d0d6e0;font:400 14px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
body{margin:0;min-height:100vh;display:flex;flex-direction:column}h1{color:#fff;font-size:18px;font-weight:550;margin:0 0 6px}
.top{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 16px;border-bottom:1px solid rgba(255,255,255,.08);flex-wrap:wrap}
.brand{display:flex;gap:8px;align-items:center;color:#fff;font-weight:550}.dot{width:10px;height:10px;border-radius:3px;background:#e4f222}
.fog{color:#8a8f98}.muted{font-size:12px;color:#8a8f98;overflow-wrap:anywhere;min-width:0}.gate{max-width:420px;width:100%;margin:60px auto;padding:0 16px;text-align:center}
.card{background:#0f1011;border:1px solid rgba(255,255,255,.08);border-radius:10px;padding:16px;text-align:left;margin-top:14px}
label{display:block;font-size:12px;color:#8a8f98;margin-bottom:6px}
input{width:100%;font:inherit;color:#d0d6e0;background:#161718;border:1px solid #383b3f;border-radius:7px;padding:7px 10px}
.btn{display:inline-block;font:inherit;background:#161718;border:1px solid #383b3f;border-radius:7px;padding:6px 12px;cursor:pointer;color:#d0d6e0;text-decoration:none;white-space:nowrap;min-height:32px}
.btn.pri{background:#fff;color:#111;border-color:#fff;font-weight:550;width:100%;margin-top:10px}
.err{color:#eb5757;font-size:13px;margin-top:8px}
.note{display:flex;justify-content:space-between;gap:10px;align-items:center;flex-wrap:wrap;margin:12px 16px 8px;background:rgba(228,242,34,.07);border:1px solid rgba(228,242,34,.3);color:#eef59a;border-radius:8px;padding:10px 12px;font-size:13px}
.name{margin:0 16px 8px;font-size:12px;color:#8a8f98}.name b{color:#fff;font-weight:500}
iframe{flex:1;width:100%;min-height:70vh;border:0;background:#fff}
.warn{margin:0 16px 10px;background:rgba(242,153,74,.08);border:1px solid rgba(242,153,74,.35);color:#f5c089;border-radius:8px;padding:10px 12px;font-size:13px}
.tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0 16px 10px}
.seg{display:inline-flex;border:1px solid #383b3f;border-radius:7px;overflow:hidden}.seg button{font:inherit;font-size:12px;background:none;border:0;color:#8a8f98;padding:5px 10px;cursor:pointer;min-height:30px}
.seg button[aria-pressed=true]{background:#23252a;color:#fff}.btn.on{background:#e4f222;color:#08090a;border-color:#e4f222}
.obody{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:12px;padding:0 16px 16px;flex:1}
@media (max-width:860px){.obody{grid-template-columns:minmax(0,1fr)}}
.stage{min-width:0;position:relative}.fwrap{position:relative;overflow:hidden;border-radius:8px;background:#161718}
.fwrap iframe{position:absolute;left:0;top:0;transform-origin:0 0;min-height:0;flex:none}
.stage.annot .fwrap{box-shadow:0 0 0 2px #e4f222}.hint{font-size:12px;color:#e4f222;margin:0 0 6px}
.side{background:#0f1011;border:1px solid rgba(255,255,255,.08);border-radius:10px;padding:12px;align-self:start}
.side h2{font-size:13px;color:#d0d6e0;margin:0 0 8px;font-weight:550}.empty{font-size:13px;color:#8a8f98}.empty b{display:block;color:#fff;font-weight:500;margin-bottom:4px}
.nt{display:grid;grid-template-columns:24px minmax(0,1fr);gap:8px;padding:8px 0;border-top:1px solid rgba(255,255,255,.06)}
.nn{width:22px;height:22px;border-radius:11px;background:#6366f1;color:#fff;font-size:11px;display:flex;align-items:center;justify-content:center}
.nt .t{color:#fff;font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere}.nt .m{font-size:11.5px;color:#8a8f98}
.acts{display:flex;gap:6px;margin-top:4px}.btn.sm{min-height:26px;padding:2px 8px;font-size:12px}
.dlg{position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:10;padding:16px}
.dlg .card{max-width:420px;width:100%;margin:0}.dlg h3{color:#fff;margin:0 0 6px;font-size:15px;font-weight:550}
textarea{width:100%;font:inherit;color:#d0d6e0;background:#161718;border:1px solid #383b3f;border-radius:7px;padding:7px 10px;min-height:90px;resize:vertical}
.row{display:flex;gap:8px;align-items:center;justify-content:flex-end;margin-top:10px;flex-wrap:wrap}.row .sp{flex:1}
.alert{background:rgba(235,87,87,.08);border:1px solid rgba(235,87,87,.35);color:#f3a5a5;border-radius:8px;padding:8px 10px;font-size:13px;margin-top:8px}
.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#23252a;color:#fff;border-radius:8px;padding:8px 14px;font-size:13px;z-index:20}
:focus-visible{outline:2px solid #d0d6e0;outline-offset:2px;border-radius:4px}"""


def esc(s):
    return html.escape(str(s), quote=True)


def page(title, body, head_url=""):
    top = (f'<div class="top"><div class="brand"><span class="dot"></span>Shared prototype</div>'
           f'<span class="muted">{esc(head_url)}</span></div>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
            f'<title>{esc(title)}</title><style>{STYLE}</style></head><body>{top}{body}</body></html>').encode()


def gate(title, text, extra=""):
    return f'<main class="gate"><h1>{esc(title)}</h1><p class="fog">{text}</p>{extra}</main>'


def email_form(base, error=""):
    err = f'<div class="err" role="alert">{esc(error)}</div>' if error else ""
    return gate("This prototype was shared with invited people",
                "Type your email. We send a 6-digit code to it if you were invited.",
                f'<form class="card" method="post" action="{base}/email"><label for="email">Your email</label>'
                f'<input id="email" name="email" type="email" required autocomplete="email" placeholder="name@company.com">'
                f'{err}<button class="btn pri">Send me a code</button></form>')


def code_form(base, email, wrong=False, maybe=False):
    err = '<div class="err" role="alert">Wrong code. Try again.</div>' if wrong else ""
    lead = f"If {esc(email)} is invited, we sent it a code." if maybe else f"We sent a code to {esc(email)}."
    return gate("Check your inbox", lead,
                f'<form class="card" method="post" action="{base}/code"><input type="hidden" name="email" value="{esc(email)}">'
                f'<label for="code">6-digit code</label><input id="code" name="code" inputmode="numeric" '
                f'autocomplete="one-time-code" maxlength="6" required placeholder="000000">{err}'
                f'<button class="btn pri">Open the prototype</button></form>'
                f'<p class="muted"><a class="fog" href="{base}">Use another email</a></p>')


class ShareHandler(BaseHTTPRequestHandler):
    timeout = 10

    def version_string(self):
        return "factory"

    def log_message(self, fmt, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self._text(code, f"{code}\n".encode())

    def _send(self, code, body, ctype="text/html; charset=utf-8", csp=PAGE_CSP, headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, code, body, headers=()):
        self._send(code, body, "text/plain; charset=utf-8", headers=headers)

    def _html(self, code, title, body):
        self._send(code, page(title, body, self.head_url))

    def do_GET(self):
        self._safe(self._get)

    do_HEAD = do_GET

    def do_POST(self):
        self._safe(self._post)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self._text(405, b"method not allowed\n", [("Allow", "GET, HEAD, POST")])
        raise AttributeError(name)

    def _safe(self, fn):
        try:
            with ExitStack() as self._scope:  # _link binds the request to its link's instance in here
                fn()
        except Exception as e:  # the type only: a message could carry request text
            sys.stderr.write(f"share serve: {type(e).__name__}\n")
            self._text(500, b"server error\n")

    def _link(self):
        """(token, sub-route, link) with the request bound to the link's instance, or None after answering.
        A link that is off or past its end is answered here for every route."""
        m = PATH.fullmatch(urlparse(self.path).path)
        self.head_url = ""
        if not m:
            self._text(404, b"not found\n")
            return None
        tok, sub = m.group(1), m.group(2) or ""
        found = shares.find(tok)
        if found is None:
            self._html(404, "Link not found", gate("This link does not exist",
                       "Check that you copied the whole link, or ask the person who sent it."))
            return None
        home, iid, link = found
        self._scope.enter_context(store.bind(home, iid))
        self.head_url = shares.url(link["id"])
        st = shares.status(link)
        if st == "off":
            self._html(410, "Link switched off", gate("This link was switched off",
                       "The person who shared it stopped sharing. Ask them for a new link if you still need it."))
            return None
        if st == "expired":
            self._html(410, "Link expired", gate("This link has expired",
                       f"It worked until {esc(shares.day(link['ends']))}. Ask the person who shared it for a new link."))
            return None
        return tok, sub, link

    def _let_in(self, link):
        if link.get("access") == "anyone":
            return True
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        return COOKIE in jar and shares.session_ok(link, jar[COOKIE].value)

    def _get(self):
        got = self._link()
        if got is None:
            return
        tok, sub, link = got
        base = f"/s/{tok}"
        if sub not in ("", "/p", "/notes"):
            return self._text(405, b"method not allowed\n", [("Allow", "POST")])
        if not self._let_in(link):
            if sub in ("/p", "/notes"):
                return self._text(403, b"not let in\n")
            return self._html(200, "Shared prototype", email_form(base))
        takes = shares.notes_on(link)
        if sub == "/notes":
            if not takes:
                return self._json(404, {"error": "notes are off for this link"})
            key = self._visitor()
            return self._json(200, {"notes": notes.of_visitor(link, key) if key else []})
        if sub == "/p":
            try:
                body = shares.proto_file(link)
            except (OSError, store.FactoryError):
                return self._text(404, b"the prototype file is missing\n")
            return self._send(200, body + (notes.annotator_tag() if takes else b""), csp=FRAME_CSP)
        if self.command == "GET":
            shares.count_open(link["id"])
        name = shares.proto_name(link)
        if takes:
            return self._notes_page(base, link, name)
        self._html(200, name, (
            f'<div class="note" role="note"><span><b>Try anything. Nothing you do here is saved.</b> '
            f'When you reload or close the page, it goes back to the start.</span>'
            f'<a class="btn" href="{base}/p" target="proto">Start over</a></div>'
            f'<div class="name">{esc(name)} · <b>version {int(link["v"])}</b></div>'
            f'<iframe name="proto" src="{base}/p" sandbox="allow-scripts allow-forms allow-modals" '
            f'title="Shared prototype"></iframe>'))

    def _json(self, code, obj, headers=()):
        self._send(code, json.dumps(obj).encode(), "application/json", headers=headers)

    def _visitor(self):
        """The SHA-256 of this browser's visitor cookie on this link, or None."""
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        raw = jar[VISITOR].value if VISITOR in jar else ""
        return notes.key_hash(raw) if shares.TOKEN.fullmatch(raw) else None

    def _notes_page(self, base, link, name):
        """The prototype with the notes panel: its script draws everything from cfg and writes text as text only."""
        nonce = secrets.token_urlsafe(16)
        v = int(link["v"])
        try:
            proto = store.find_proto(store.protos(), link["proto"]) or {}
        except store.FactoryError:
            proto = {}
        shown = next((x for x in proto.get("versions", []) if x.get("v") == v), {})
        cfg = json.dumps({"base": base}).replace("<", "\\u003c")
        banner = (f'<div class="warn" role="status">The team sent version {v} back for changes. You can still add '
                  'notes: they reach the team and are kept for the next version.</div>' if shown.get("status") == "sent-back" else "")
        body = (f'<div class="note" role="note"><span><b>Try anything. Nothing you click here is saved.</b> When you reload '
                f'or press Start over, it goes back to the start. <b>Notes you add are saved</b> and go to the team that '
                f'made it.</span><button class="btn" type="button" id="startOver">Start over</button></div>'
                f'<div class="name">{esc(name)} · <b>version {v}</b></div>{banner}'
                f'<div class="tools" id="tools"></div><div class="obody"><div class="stage" id="stage">'
                f'<p class="hint" id="hint" hidden>Click anything to pin a note, or Tab to it and press Enter · Esc to stop</p>'
                f'<div class="fwrap" id="fwrap"><iframe name="proto" id="proto" src="{base}/p" '
                f'sandbox="allow-scripts allow-forms allow-modals" title="Shared prototype"></iframe></div></div>'
                f'<aside class="side" id="side" aria-label="Your notes"></aside></div>'
                f'<script type="application/json" id="cfg">{cfg}</script>'
                f'<script nonce="{nonce}">{_script()}</script>')
        self._send(200, page(name, body, self.head_url), csp=notes_csp(nonce))

    def _notes_post(self, link):
        """add {text, pin, vp, name}, edit {note, text}, delete {note}: JSON in, JSON out."""
        if not shares.notes_on(link):
            return self._json(404, {"error": "notes are off for this link"})
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self._json(403, {"error": "not from this page"})
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"error": "send JSON"})
        raw = self.headers.get("Content-Length") or ""
        if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) <= MAX_NOTE_BODY:
            return self._json(413, {"error": "a note is at most 1000 characters"})
        try:
            body = json.loads(self.rfile.read(int(raw)).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._json(400, {"error": "send JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "send a JSON object"})
        key, headers = self._visitor(), []
        a = body.get("action")
        try:
            if a == "add":
                if key is None:  # the first note of this browser on this link
                    cookie = notes.new_key()
                    key = notes.key_hash(cookie)
                    c = (f"{VISITOR}={cookie}; Path=/s/{self.token}; Max-Age={366 * 86400}; HttpOnly; SameSite=Strict")
                    headers.append(("Set-Cookie", c + ("; Secure" if shares.cookie_secure() else "")))
                note = notes.add(link["proto"], body.get("text"), body.get("pin"), body.get("vp"),
                                 by=notes.name_of(body.get("name")), src="link", key=key, link=link, ip=self._client())
            elif a in ("edit", "delete") and key is not None:
                note = (notes.edit(link["proto"], body.get("note"), body.get("text"), key=key) if a == "edit"
                        else notes.delete(link["proto"], body.get("note"), key=key))
            elif a in ("edit", "delete"):
                return self._json(404, {"error": "no such note (it was deleted or sent)"})
            else:
                return self._json(400, {"error": "action is add, edit or delete"})
        except notes.LimitError as e:
            return self._json(429, {"error": str(e)})
        except store.FactoryError as e:
            return self._json(400, {"error": str(e)})
        return self._json(200, {"note": notes.visitor_view(note)}, headers)

    def _client(self):
        """A hash of the visitor's address, for the daily note limit. Behind the local tunnel the peer is loopback
        and the tunnel's CF-Connecting-IP names the visitor; a direct peer is taken as it is."""
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1"):
            peer = (self.headers.get("CF-Connecting-IP") or peer).strip()[:64]
        return hashlib.sha256(peer.encode()).hexdigest()[:16]

    def _form(self):
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return None
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            return None
        raw = self.headers.get("Content-Length") or ""
        if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) <= MAX_FORM:
            return None
        q = parse_qs(self.rfile.read(int(raw)).decode("utf-8", "replace"))
        return {k: v[0] for k, v in q.items()}

    def _post(self):
        got = self._link()
        if got is None:
            return
        tok, sub, link = got
        base = f"/s/{tok}"
        if sub == "/notes":
            if not self._let_in(link):
                return self._json(403, {"error": "not let in"})
            self.token = tok
            return self._notes_post(link)
        if sub not in ("/email", "/code") or link.get("access") != "emails":
            return self._text(405, b"method not allowed\n", [("Allow", "GET, HEAD")])
        form = self._form()
        if form is None:
            return self._text(400, b"bad form\n")
        email = str(form.get("email", ""))[:254].strip().lower()
        if sub == "/email":
            res = shares.send_code(link, email, notify.send)
            if res in ("sent", "maybe"):  # maybe: past the link's ask cap every address gets this same page
                return self._html(200, "Check your inbox", code_form(base, email, maybe=res == "maybe"))
            if res == "not-invited":
                return self._html(403, "Not invited", gate("You are not on the invite list",
                    f"{esc(email)} was not invited to this prototype. Ask the person who shared it to add this address.",
                    f'<a class="btn" href="{base}">Use another email</a>'))
            why = ("Too many tries on this link for now. Try again later, or ask the person who shared it." if res == "limit"
                   else "The code could not be sent. Try again later, or ask the person who shared it.")
            return self._html(429 if res == "limit" else 503, "Shared prototype", email_form(base, why))
        if not shares.check_code(link, email, form.get("code", "")):
            return self._html(403, "Check your inbox", code_form(base, email, wrong=True))
        c = f"{COOKIE}={shares.session(link, email)}; Path={base}; Max-Age={int(shares.SESSION_TTL.total_seconds())}; HttpOnly; SameSite=Strict"
        if shares.cookie_secure():
            c += "; Secure"
        self._send(303, b"", headers=[("Location", base), ("Set-Cookie", c)])


def serve(host="127.0.0.1", port=3049):
    srv = ThreadingHTTPServer((host, port), ShareHandler)
    print(f"factory: serving shared prototypes http://{host}:{port}/s/<token>", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
