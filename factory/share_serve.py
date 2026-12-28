"""The server outsiders reach through a shared prototype link (`factory share serve`, port 3049).

Separate from factory/serve.py, like public_serve.py: it has no route into the dashboard or its APIs. Routes, all
under one share token (shares.py):
  GET  /s/<token>        the gate (switched off, expired, email, code) or the prototype page
  GET  /s/<token>/p      the prototype file, sandboxed, with no network and no form target
  POST /s/<token>/email  mail a code to an invited address
  POST /s/<token>/code   check the code; the right one sets a session cookie for this link only
Every request finds the link again, so switching it off or its end time takes effect on the next one.
Pages carry no script. Nothing is logged: the path holds the token.
"""
import html
import re
import sys
from contextlib import ExitStack
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import notify, shares, store

PATH = re.compile(rf"/s/({shares.TOKEN.pattern})(/p|/email|/code)?")
COOKIE = "fs"
MAX_FORM = 2048
PAGE_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'")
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
        if sub not in ("", "/p"):
            return self._text(405, b"method not allowed\n", [("Allow", "POST")])
        if not self._let_in(link):
            if sub == "/p":
                return self._text(403, b"not let in\n")
            return self._html(200, "Shared prototype", email_form(base))
        if sub == "/p":
            try:
                body = shares.proto_file(link)
            except (OSError, store.FactoryError):
                return self._text(404, b"the prototype file is missing\n")
            return self._send(200, body, csp=FRAME_CSP)
        if self.command == "GET":
            shares.count_open(link["id"])
        name = shares.proto_name(link)
        self._html(200, name, (
            f'<div class="note" role="note"><span><b>Try anything. Nothing you do here is saved.</b> '
            f'When you reload or close the page, it goes back to the start.</span>'
            f'<a class="btn" href="{base}/p" target="proto">Start over</a></div>'
            f'<div class="name">{esc(name)} · <b>version {int(link["v"])}</b></div>'
            f'<iframe name="proto" src="{base}/p" sandbox="allow-scripts allow-forms allow-modals" '
            f'title="Shared prototype"></iframe>'))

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
