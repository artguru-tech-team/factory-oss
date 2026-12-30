"""The phone app (factory/phone.py and its routes in serve.py): pairing, the session, the inbox, the digest notice.
Each test named test_cNN covers acceptance case cNN of prototype factory-f4-pwa-for-the-factory."""
import contextlib
import http.client
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import phone, serve, store
from tests.test_instances import write_registry

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def other_code(code):
    """A well-formed code that is not `code`."""
    return code[:-1] + ("1" if code[-1] != "1" else "2")


class Client:
    """One browser: its own cookie jar (name -> value), sent on every request, like a phone's."""

    def __init__(self, port, headers=None):
        self.port, self.jar, self.headers = port, {}, headers or {}

    def req(self, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {**self.headers, **(headers or {})}
        if self.jar:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.jar.items())
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        c.request("POST" if data is not None else "GET", path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        for v in r.msg.get_all("Set-Cookie") or []:
            name, _, rest = v.partition("=")
            value = rest.split(";", 1)[0]
            if "Max-Age=0" in v:
                self.jar.pop(name, None)
            else:
                self.jar[name] = value
        self.last = r
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw


class PhoneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name})
        flag = mock.patch.object(store, "REQUIRE_BOUND", False)  # the instance test turns it on, for good
        env.start()
        flag.start()
        self.addCleanup(env.stop)
        self.addCleanup(flag.stop)
        self.addCleanup(self.tmp.cleanup)
        store.forget_instances()
        store.write("inbox.json", {"seq": 3, "resolved": [], "items": [
            {"id": "a1", "project": "billing", "kind": "action", "title": "Merge PR #212", "context": "Review clean.",
             "options": [["a", "Approve"], ["b", "Decline"]], "reco": "a", "at": "2026-12-26T08:00:00Z", "from": "claude"},
            {"id": "d2", "project": "ops", "kind": "urgent", "title": "Fix lane stuck", "context": "Quota.",
             "options": [["a", "Re-route now"], ["b", "Wait"]], "reco": "a", "at": "2026-12-26T07:00:00Z", "from": "claude"}]})
        store.write_text("site/factory.html", "<p>page</p>")
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]
        self.desk = Client(self.port, {"X-Factory-Key": self.key, "Host": "factory.example.org"})

    def phone_client(self):
        return Client(self.port, {"User-Agent": UA})

    def add_phone(self, prefix=""):
        """Desktop: a pairing request. Returns its body."""
        st, b = self.desk.req(prefix + "/api/phones/pair", {})
        self.assertEqual(st, 200, b)
        return b

    def pair(self, prefix="", by_code=False):
        """The whole flow: desktop request, phone scan (or code), desktop confirm, phone session. Returns the phone."""
        req = self.add_phone(prefix)
        ph = self.phone_client()
        r = req["url"].split("?r=")[1]
        st, b = ph.req(prefix + "/m/api/pair/start", {"code": req["code"]} if by_code else {"r": r})
        self.assertEqual(st, 200, b)
        self.assertEqual(self.desk.req(prefix + "/api/phones/confirm", {"id": req["id"], "number": b["number"]})[0], 200)
        st, b = ph.req(prefix + "/m/api/pair/status")
        self.assertEqual((st, b), (200, {"state": "paired"}))
        return ph

    def age_requests(self, minutes):
        st = store.read(phone.STATE, {})
        for q in st["requests"].values():
            q["at"] = store.iso(datetime.now(timezone.utc) - timedelta(minutes=minutes))
        store.write(phone.STATE, st)

    # ---------- c20: signed out, no secret in any URL ----------

    def test_c20_signed_out_app_asks_for_pairing_and_no_url_holds_a_secret(self):
        ph = self.phone_client()
        st, page = ph.req("/m/")
        self.assertEqual(st, 200)
        self.assertIn(b"Sign in this phone", page)
        self.assertIn(b"pairing code", page.lower())
        self.assertNotIn(self.key.encode(), page)
        self.assertEqual(ph.req("/m/api/me"), (401, {"error": "This phone is not signed in.", "signedOut": True}))
        self.assertEqual(ph.req("/m/api/inbox")[0], 401)
        # the whole pairing: no URL the phone opens holds the key, the code or the session, and the log holds none
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            req = self.add_phone()
            ph = self.phone_client()
            urls = [req["url"]]
            r = req["url"].split("?r=")[1]
            urls.append(f"/pair?r={r}")
            self.assertEqual(ph.req(urls[-1])[0], 200)
            n = ph.req("/m/api/pair/start", {"r": r})[1]["number"]
            self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})
            ph.req("/m/api/pair/status")
            self.assertEqual(ph.req("/m/api/me")[0], 200)
        session = ph.jar[serve.PHONE_COOKIE]
        for u in urls:
            for secret in (self.key, req["code"], session):
                self.assertNotIn(secret, u)
        for secret in (self.key, req["code"], session, r):
            self.assertNotIn(secret, err.getvalue())
        # only hashes are stored
        stored = store.read(phone.STATE, {})
        self.assertNotIn(session, json.dumps(stored))
        self.assertNotIn(req["code"], json.dumps(stored))
        self.assertNotIn(r, json.dumps(stored))
        # the page keeps no secret in localStorage: only the inbox, the digest and the queue of answers
        with open(serve.PHONE_PAGE, encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(set(re.findall(r'ls\.(?:get|set)\("(\w+)"', src)), {"inbox", "queue", "digest", "askPush"})
        self.assertNotIn("?code", src)
        self.assertNotIn("&code", src)

    def test_session_cookie_flags(self):
        req = self.add_phone()
        ph = self.phone_client()
        n = ph.req("/m/api/pair/start", {"r": req["url"].split("?r=")[1]})[1]["number"]
        self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})
        ph.req("/m/api/pair/status", headers={"Cf-Ray": "x"})
        cookie = next(v for v in ph.last.msg.get_all("Set-Cookie") if v.startswith(serve.PHONE_COOKIE + "="))
        for flag in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/m/", f"Max-Age={30 * 86400}"):
            self.assertIn(flag, cookie)

    # ---------- c21: the QR link ----------

    def test_c21_qr_opens_pair_link_with_request_id_only_and_signs_in_after_number_match(self):
        req = self.add_phone()
        m = re.fullmatch(r"http://factory\.example\.org/pair\?r=([A-Za-z0-9_-]{22})", req["url"])
        self.assertIsNotNone(m, req["url"])
        self.assertNotIn(req["code"], req["url"])
        self.assertNotIn(self.key, req["url"])
        self.assertTrue(req["qr"].startswith("<svg"))
        ph = self.phone_client()
        st, page = ph.req("/pair?r=" + m.group(1))  # any QR scanner opens it in the browser: no login in front
        self.assertEqual(st, 200)
        self.assertIn(b'href="/m/manifest.webmanifest"', page)
        st, b = ph.req("/m/api/pair/start", {"r": m.group(1)})
        self.assertEqual(st, 200)
        number = b["number"]
        self.assertTrue(10 <= number <= 99)
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "waiting", "number": number}))
        self.assertEqual(ph.req("/m/api/me")[0], 401)  # scanned, not signed in
        listed = self.desk.req("/api/phones")[1]["requests"][0]
        self.assertEqual(listed["state"], "scanned")
        self.assertIn(number, listed["choices"])
        self.assertEqual(len(set(listed["choices"])), 3)
        self.assertEqual(listed["device"], "iPhone · Safari")
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": number}), (200, {"state": "approved"}))
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        st, me = ph.req("/m/api/me")
        self.assertEqual(st, 200)
        self.assertEqual(self.desk.req("/api/phones")[1]["phones"][0]["id"], me["phone"]["id"])
        # replaying the claim, or the link, gets nothing more
        self.assertEqual(ph.req("/m/api/pair/status")[0], 410)
        self.assertEqual(self.phone_client().req("/m/api/pair/start", {"r": m.group(1)})[0], 410)

    def test_pair_link_uses_the_configured_address(self):
        store.write("config.json", {"notify": {"url": "https://factory.acme.example"}})
        self.assertTrue(self.add_phone()["url"].startswith("https://factory.acme.example/pair?r="))

    def test_no_qr_for_a_loopback_address(self):
        # a phone cannot open 127.0.0.1: without notify.url the desktop gets the code and why there is no QR
        for host in ("127.0.0.1:3045", "localhost:3045", "0.0.0.0:3045"):
            st, req = self.desk.req("/api/phones/pair", {}, {"Host": host})
            self.assertEqual((st, req["url"], req["qr"]), (200, None, None))
            self.assertIn("factory config set notify.url", req["noQr"])
            self.assertRegex(req["code"], r"^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")
        store.write("config.json", {"notify": {"url": "https://factory.acme.example"}})
        st, req = self.desk.req("/api/phones/pair", {}, {"Host": "127.0.0.1:3045"})
        self.assertTrue(req["url"].startswith("https://factory.acme.example/pair?r="))

    # ---------- c22 and c23: refused, cancelled, signed out ----------

    def refused(self, by_code):
        """(request, phone, number) after a scan or a typed code."""
        req = self.add_phone()
        ph = self.phone_client()
        st, b = ph.req("/m/api/pair/start", {"code": req["code"][:3] + " " + req["code"][3:]} if by_code else {"r": req["url"].split("?r=")[1]})
        self.assertEqual(st, 200, b)
        return req, ph, b["number"]

    def assert_signed_out(self, ph, req, status=403):
        st, b = ph.req("/m/api/pair/status")
        self.assertEqual(st, status)
        self.assertTrue(b["error"])
        self.assertNotIn(serve.PHONE_COOKIE, ph.jar)
        self.assertEqual(ph.req("/m/api/me")[0], 401)
        self.assertNotIn(req["id"], [q["id"] for q in self.desk.req("/api/phones")[1]["requests"] if q["state"] in ("new", "scanned")])
        self.assertEqual(self.desk.req("/api/phones")[1]["phones"], [])

    def check_refusals(self, by_code):
        # a wrong number
        req, ph, n = self.refused(by_code)
        wrong = next(x for x in self.desk.req("/api/phones")[1]["requests"][0]["choices"] if x != n)
        st, b = self.desk.req("/api/phones/confirm", {"id": req["id"], "number": wrong})
        self.assertEqual((st, b["state"]), (409, "refused"))
        self.assert_signed_out(ph, req)
        # the right number after a wrong one changes nothing
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 409)
        self.assertEqual(ph.req("/m/api/me")[0], 401)
        # Deny
        req, ph, n = self.refused(by_code)
        self.assertEqual(self.desk.req("/api/phones/deny", {"id": req["id"]}), (200, {"state": "refused"}))
        self.assert_signed_out(ph, req)
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 409)
        # over 5 minutes old: the scan, and a confirm after it
        req = self.add_phone()
        self.age_requests(6)
        ph = self.phone_client()
        again = {"code": req["code"]} if by_code else {"r": req["url"].split("?r=")[1]}
        gone = (400, {"error": phone.WRONG_CODE}) if by_code else (410, {"error": phone.EXPIRED})  # a typed code tells nothing
        self.assertEqual(ph.req("/m/api/pair/start", again), gone)
        self.assertEqual(ph.req("/m/api/pair/start", again), gone)  # once closed, the same
        self.assertEqual(ph.req("/m/api/me")[0], 401)
        req, ph, n = self.refused(by_code)
        self.age_requests(6)
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 410)
        self.assert_signed_out(ph, req, 410)
        req, ph, n = self.refused(by_code)
        again = {"code": req["code"]} if by_code else {"r": req["url"].split("?r=")[1]}
        self.assertEqual(self.phone_client().req("/m/api/pair/start", again),
                         (400, {"error": phone.WRONG_CODE}) if by_code else (410, {"error": phone.USED}))
        if by_code:  # a typed code is guessable: a stranger's second try is refused and cancels nothing
            self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 200)
            self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        else:  # already used: a second scan of the (unguessable) link cancels the request for both phones
            self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 409)
            self.assert_signed_out(ph, req)
        # and a paired request cannot be used again: its code or link is refused as used
        req, ph, n = self.refused(by_code)
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 200)
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        again = {"code": req["code"]} if by_code else {"r": req["url"].split("?r=")[1]}
        self.assertEqual(self.phone_client().req("/m/api/pair/start", again),
                         (400, {"error": phone.WRONG_CODE}) if by_code else (410, {"error": phone.USED}))
        self.assertEqual(len(self.desk.req("/api/phones")[1]["phones"]), 2 if by_code else 1)  # by code: the reuse case paired one

    def test_c22_scanned_qr_refused_on_wrong_number_deny_expiry_or_reuse(self):
        self.check_refusals(by_code=False)

    def test_c23_typed_code_refused_on_wrong_number_deny_expiry_or_reuse(self):
        self.check_refusals(by_code=True)
        ph = self.phone_client()
        self.assertEqual(ph.req("/m/api/pair/start", {"code": "0000-0000"}), (400, {"error": phone.WRONG_CODE}))

    def test_every_typed_code_is_limited_whatever_it_turns_out_to_be(self):
        req = self.add_phone()
        ph = self.phone_client()
        wrong = other_code(req["code"])
        for i in range(phone.MAX_CODE_TRIES - 2):  # wrong codes on an id that does not exist count the same
            self.assertEqual(ph.req("/i/nope/m/api/pair/start" if i % 2 else "/m/api/pair/start", {"code": wrong})[0], 400)
        # a right code counts, and so does the right digits of a request that is already used: a guess that lands
        # on a closed request is a guess too
        self.assertEqual(ph.req("/m/api/pair/start", {"code": req["code"]})[0], 200)
        self.assertEqual(ph.req("/m/api/pair/start", {"code": req["code"]})[0], 400)
        self.assertEqual(ph.req("/m/api/pair/start", {"code": req["code"]}), (429, {"error": phone.TOO_MANY}))
        # per client: a stranger guessing codes never locks the owner's own phone out
        mine = self.phone_client()
        mine.headers["Cf-Connecting-Ip"] = "198.51.100.7"
        mine.headers["Cf-Ray"] = "x"
        self.assertEqual(mine.req("/m/api/pair/start", {"code": wrong})[0], 400)

    def test_the_code_limit_survives_a_restart(self):
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        for _ in range(phone.MAX_CODE_TRIES):
            phone.code_limit("203.0.113.9", now=now)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, phone.ATTEMPTS)))  # a file, not process memory
        with self.assertRaises(phone.Refused) as r:  # a new process reads the same file
            phone.code_limit("203.0.113.9", now=now + timedelta(minutes=1))
        self.assertEqual(r.exception.status, 429)
        phone.code_limit("203.0.113.9", now=now + phone.PAIR_TTL + timedelta(seconds=1))  # the window ends
        store.write_text(phone.ATTEMPTS, "{not json")  # a damaged file starts the count again, it never crashes
        phone.code_limit("203.0.113.9", now=now)

    def test_the_tunnel_header_counts_only_from_the_tunnel(self):
        from types import SimpleNamespace
        visitor = lambda peer, **h: serve.Handler._visitor(SimpleNamespace(client_address=(peer, 1), headers=h))  # noqa: E731
        tunnel = {"Cf-Connecting-Ip": "198.51.100.7", "Cf-Ray": "x"}
        self.assertEqual(visitor("127.0.0.1", **tunnel), "198.51.100.7")  # the tunnel's daemon, on this machine
        self.assertEqual(visitor("127.0.0.1", **{"Cf-Connecting-Ip": "198.51.100.7"}), "127.0.0.1")  # no Cf-Ray: not the tunnel
        self.assertEqual(visitor("203.0.113.9", **tunnel), "203.0.113.9")  # not from this machine: the header is a forgery
        self.assertEqual(visitor("127.0.0.1", **{"Cf-Connecting-Ip": "not an ip", "Cf-Ray": "x"}), "127.0.0.1")
        self.assertEqual(visitor("127.0.0.1", **{"Cf-Connecting-Ip": "2001:db8::1", "Cf-Ray": "x"}), "2001:db8::/64")

    def test_ipv6_clients_count_by_their_64(self):
        req = self.add_phone()
        wrong = other_code(req["code"])
        ph = self.phone_client()
        for i in range(phone.MAX_CODE_TRIES):  # a new address of one /64 on every try
            self.assertEqual(ph.req("/m/api/pair/start", {"code": wrong}, {"Cf-Connecting-Ip": "2001:db8::%x" % i, "Cf-Ray": "x"})[0], 400)
        self.assertEqual(ph.req("/m/api/pair/start", {"code": wrong}, {"Cf-Connecting-Ip": "2001:db8::ffff", "Cf-Ray": "x"})[0], 429)

    def test_an_old_closed_request_never_shadows_a_live_code(self):
        with mock.patch.object(phone.pysecrets, "choice", return_value="7"):  # the same code twice: 7777-7777
            old = self.add_phone()
            self.assertEqual(self.desk.req("/api/phones/deny", {"id": old["id"]})[0], 200)
            new = self.add_phone()
        self.assertEqual(new["code"], old["code"])
        self.assertEqual(self.phone_client().req("/m/api/pair/start", {"code": new["code"]})[0], 200)

    def test_the_desktop_routes_are_the_owners(self):
        anon = Client(self.port)
        self.assertEqual(anon.req("/api/phones")[0], 403)
        self.assertEqual(anon.req("/api/phones/pair", {})[0], 403)
        # a cross-site form or script cannot drive confirm: JSON only, same-origin only
        req, ph, n = self.refused(False)
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(ph.req("/m/api/pair/status")[1]["state"], "waiting")
        # the phone's posts too
        ph = self.pair()
        self.assertEqual(ph.req("/m/api/answers", {"a1": {"choice": "a"}}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(ph.req("/m/api/answers", {"a1": {"choice": "a"}}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(store.read("answers.json", {}), {})

    # ---------- c24: snooze ----------

    def test_c24_snooze_until_tomorrow_0900_comes_back_and_undo_restores(self):
        ph = self.pair()
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        until = store.iso(tomorrow)
        st, b = ph.req("/m/api/snooze", {"id": "a1", "until": until})
        self.assertEqual(st, 200, b)
        box = ph.req("/m/api/inbox")[1]
        self.assertNotIn("a1", [i["id"] for i in box["items"]])
        self.assertEqual([(s["id"], s["until"]) for s in box["snoozed"]], [("a1", until)])
        back = phone.inbox_view(now=tomorrow + timedelta(seconds=1))  # at that time it is back in the inbox
        self.assertIn("a1", [i["id"] for i in back["items"]])
        self.assertEqual(back["snoozed"], [])
        # Undo: at once
        self.assertEqual(ph.req("/m/api/snooze", {"id": "a1", "undo": b["snooze"]})[0], 200)
        self.assertIn("a1", [i["id"] for i in ph.req("/m/api/inbox")[1]["items"]])
        # Bring back: at once
        ph.req("/m/api/snooze", {"id": "a1", "until": until})
        self.assertEqual(ph.req("/m/api/snooze", {"id": "a1", "until": None})[0], 200)
        box = ph.req("/m/api/inbox")[1]
        self.assertIn("a1", [i["id"] for i in box["items"]])
        self.assertEqual(box["snoozed"], [])

    # ---------- c25: approve on the phone ----------

    def test_c25_approve_on_phone_shows_on_desktop_and_leaves_both_inboxes(self):
        ph = self.pair()
        st, b = ph.req("/m/api/answers", {"a1": {"choice": "a", "note": ""}})
        self.assertEqual(st, 200, b)
        desk = self.desk.req("/api/answers")[1]
        self.assertEqual(desk["a1"]["choice"], "a")
        self.assertNotIn("by", desk["a1"])  # the owner answered: the same answer the desktop would record
        self.assertNotIn("a1", [i["id"] for i in ph.req("/m/api/inbox")[1]["items"]])
        st, b = ph.req("/m/api/answers", {"d2": {"choice": "b", "note": ""}})  # Decline
        self.assertEqual(self.desk.req("/api/answers")[1]["d2"]["choice"], "b")
        self.assertEqual(ph.req("/m/api/inbox")[1]["items"], [])
        # the desktop page draws answered items as answered, not waiting: they are in /api/answers until resolved
        self.assertEqual(set(self.desk.req("/api/answers")[1]), {"a1", "d2"})
        # a person removed from the owners loses the phone they paired
        store.write("config.json", {"team": {"people": {"olive": {"name": "Olive", "email": "olive@example.com", "role": "member"},
                                                        "sam": {"name": "Sam", "email": "sam@example.com", "role": "owner"}}}})
        st_ = store.read(phone.STATE, {})
        for p in st_["phones"].values():
            p["by"] = {"email": "olive@example.com"}
        store.write(phone.STATE, st_)
        self.assertEqual(ph.req("/m/api/inbox"), (401, {"error": "This phone was removed from the dashboard.", "removed": True}))

    # ---------- c26: the daily digest notice ----------

    def test_c26_one_digest_notice_a_day_at_its_time_and_nothing_else_notifies(self):
        ph = self.pair()
        ep = "https://fcm.googleapis.com/fcm/send/abc"
        st, me = ph.req("/m/api/settings", {"push": {"endpoint": ep, "keys": {"p256dh": "x", "auth": "y"}}, "time": "08:00", "tz": "Europe/Paris"})
        self.assertEqual((st, me["phone"]["push"]), (200, True))
        other = self.pair()  # a phone that did not allow notices gets none
        self.assertEqual(other.req("/m/api/me")[1]["phone"]["push"], False)
        sent = []
        digest = {"day": "2026-12-25", "ci": {"pass": 41, "fail": 3}, "failed": [{"name": "e2e", "repo": "acme/web", "runs": 2}],
                  "merged": [{"repo": "acme/app", "number": 209, "title": "versions"}], "repos": 2}
        send = lambda e: sent.append(e) or 201  # noqa: E731
        with mock.patch.object(phone, "digest_data", return_value=digest):
            at = lambda h, m=0: datetime(2026, 12, 26, h, m, tzinfo=timezone.utc)  # noqa: E731 (Paris is UTC+1)
            phone.run_digest(now=at(6, 55), send=send)
            self.assertEqual(sent, [])
            phone.run_digest(now=at(7, 0), send=send)
            self.assertEqual(sent, [ep])
            for h in (7, 9, 12, 22):
                phone.run_digest(now=at(h, 30), send=send)
            self.assertEqual(sent, [ep])  # exactly one a day
            phone.run_digest(now=at(7, 0) + timedelta(days=1), send=send)
            self.assertEqual(sent, [ep, ep])
        # an empty day sends nothing; a gone subscription is dropped
        empty = {**digest, "ci": {"pass": 0, "fail": 0}, "failed": [], "merged": []}
        with mock.patch.object(phone, "digest_data", return_value=empty):
            phone.run_digest(now=datetime(2026, 12, 28, 8, tzinfo=timezone.utc), send=send)
        self.assertEqual(len(sent), 2)
        with mock.patch.object(phone, "digest_data", return_value=digest):
            phone.run_digest(now=datetime(2026, 12, 29, 8, tzinfo=timezone.utc), send=lambda e: 410)
        self.assertFalse(ph.req("/m/api/me")[1]["phone"]["push"])
        # a time between two cron runs is due at the next one, never before it: 08:05 is sent by the 08:15 run, not at 08:00
        late = self.pair()
        late.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "08:05", "tz": "UTC"})
        late_sent = []
        with mock.patch.object(phone, "digest_data", return_value=digest):
            for at in (datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc), datetime(2026, 12, 30, 8, 10, tzinfo=timezone.utc)):
                phone.run_digest(now=at, send=lambda e: late_sent.append(e) or 201)
            self.assertEqual(late_sent, [])
            phone.run_digest(now=datetime(2026, 12, 30, 8, 15, tzinfo=timezone.utc), send=lambda e: late_sent.append(e) or 201)
        self.assertEqual(late_sent, [ep])
        # the notice's text, and a tap opens the Digest screen
        with mock.patch.object(phone, "digest_data", return_value=digest):
            d = ph.req("/m/api/digest")[1]
        self.assertEqual(d["notice"]["title"], "Daily digest: 41 CI runs passed, 3 failed, 1 PRs merged")
        self.assertIn('openWindow("./#digest")', phone.SW)
        self.assertIn('w.navigate("./#digest")', phone.SW)
        # nothing else sends a notice: run_digest is the only caller of send_push, and the worker shows only the digest
        callers = []
        for d_, _, files in os.walk(os.path.join(REPO, "factory")):
            for f in files:
                if f.endswith(".py"):
                    src = open(os.path.join(d_, f), encoding="utf-8").read()
                    callers += [f] * len(re.findall(r"\bsend_push\b", src))
        self.assertEqual(callers, ["phone.py", "phone.py"])  # its definition and run_digest's default
        self.assertEqual(phone.SW.count("showNotification("), 1)

    def test_push_endpoints_are_push_services_only(self):
        ok = ("https://fcm.googleapis.com/fcm/send/x", "https://web.push.apple.com/abc", "https://updates.push.services.mozilla.com/wpush/v2/x")
        bad = ("https://[x.push.apple.com/", "http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://evil.example/fcm.googleapis.com",
               "https://fcm.googleapis.com.evil.example/x", "https://u:p@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x",
               "https://fcm.googleapis.com:99999/x", "https://fcm.googleapis.com:x/x", None, 3)
        self.assertTrue(all(phone.push_endpoint_ok(e) for e in ok))
        self.assertFalse(any(phone.push_endpoint_ok(e) for e in bad))
        ph = self.pair()
        self.assertEqual(ph.req("/m/api/settings", {"push": {"endpoint": "https://127.0.0.1:3045/api/answers"}})[0], 400)
        self.assertEqual(ph.req("/m/api/settings", {"tz": "../../etc/passwd"})[0], 400)
        self.assertEqual(ph.req("/m/api/settings", {"time": "25:00"})[0], 400)
        # a field left out keeps its saved value: turning push on does not reset the time or the zone
        self.assertEqual(ph.req("/m/api/settings", {"time": "07:30", "tz": "Europe/Paris"})[0], 200)
        me = ph.req("/m/api/settings", {"push": None})[1]
        self.assertEqual((me["phone"]["time"], me["phone"]["tz"]), ("07:30", "Europe/Paris"))

    def test_vapid_push_is_signed_and_empty(self):
        import jwt
        seen = {}

        class R:
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(self, req, timeout=None):
            seen["req"] = req
            return R()
        with mock.patch("urllib.request.OpenerDirector.open", fake_open):
            self.assertEqual(phone.send_push("https://fcm.googleapis.com/fcm/send/abc"), 201)
        req = seen["req"]
        self.assertEqual(req.data, b"")
        tok, k = re.fullmatch(r"vapid t=([^,]+), k=(\S+)", req.get_header("Authorization")).groups()
        self.assertEqual(k, phone.public_key())
        self.assertEqual(jwt.decode(tok, options={"verify_signature": False})["aud"], "https://fcm.googleapis.com")
        self.assertEqual(os.stat(store.path(phone.VAPID_REL)).st_mode & 0o777, 0o600)

    # ---------- c27: offline (the browser part is tests/test_phone_browser.mjs) ----------

    def test_c27_offline_shell_is_cached_and_answers_queue(self):
        st, sw = self.phone_client().req("/m/sw.js")
        self.assertEqual(st, 200)
        self.assertIn(b'c.add("./")', sw)  # the app shell is cached on install
        self.assertIn(b'c.match(e.request.mode === "navigate" ? "./"', sw)  # and served when the network is gone
        with open(serve.PHONE_PAGE, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('addEventListener("online"', src)
        self.assertIn("Offline. Showing the inbox saved", src)

    # ---------- c29: removed from the desktop ----------

    def test_c29_removed_phone_is_refused_and_told(self):
        ph = self.pair()
        pid = ph.req("/m/api/me")[1]["phone"]["id"]
        self.assertEqual(self.desk.req("/api/phones/remove", {"id": pid}), (200, {"removed": pid}))
        self.assertEqual(ph.req("/m/api/inbox"), (401, {"error": "This phone was removed from the dashboard.", "removed": True}))
        self.assertEqual(ph.req("/m/api/answers", {"a1": {"choice": "a"}})[0], 401)
        self.assertEqual(store.read("answers.json", {}), {})
        self.assertEqual(self.desk.req("/api/phones")[1]["phones"], [])
        with open(serve.PHONE_PAGE, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if (k.startsWith(APP)) localStorage.removeItem(k)", src)  # signedOut(b) wipes this app's saved inbox before it shows "removed"
        # signing out on the phone ends the session too
        ph = self.pair()
        self.assertEqual(ph.req("/m/api/signout", {})[0], 200)
        self.assertEqual(ph.req("/m/api/me")[0], 401)

    def test_session_ends_after_30_days_unused(self):
        ph = self.pair()
        st = store.read(phone.STATE, {})
        for p in st["phones"].values():
            p["last"] = store.iso(datetime.now(timezone.utc) - timedelta(days=30, minutes=1))
        store.write(phone.STATE, st)
        self.assertEqual(ph.req("/m/api/me")[1]["signedOut"], True)

    # ---------- one install per instance ----------

    def test_each_instance_pairs_its_own_phones(self):
        write_registry(self.tmp.name)
        os.makedirs(os.path.join(self.tmp.name, "instances", "acme-studio"))
        with store.bind(os.path.join(self.tmp.name, "instances", "acme-studio"), "acme-studio"):
            store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
                {"id": "a9", "project": "web", "kind": "action", "title": "Acme item", "options": [["a", "Ok"]], "reco": "a"}]})
        ph = self.pair("/i/acme-studio")
        self.assertTrue(self.desk.req("/i/acme-studio/api/phones/pair", {})[1]["url"].startswith("http://factory.example.org/i/acme-studio/pair?r="))
        self.assertEqual([i["id"] for i in ph.req("/i/acme-studio/m/api/inbox")[1]["items"]], ["a9"])
        self.assertEqual(ph.req("/i/acme-studio/m/api/me")[1]["instance"]["name"], "Acme Studio")
        self.assertEqual(ph.req("/m/api/inbox")[0], 401)  # its session opens nothing on instance #1
        self.assertEqual(self.desk.req("/api/phones")[1]["phones"], [])
        # an id that does not exist answers like one where nothing is paired
        self.assertEqual(ph.req("/i/nope/m/api/me"), Client(self.port).req("/i/acme-studio/m/api/me"))
        self.assertEqual(Client(self.port).req("/i/nope/m/api/pair/start", {"r": "x" * 22}), Client(self.port).req("/i/acme-studio/m/api/pair/start", {"r": "x" * 22}))
        man = Client(self.port).req("/i/acme-studio/m/manifest.webmanifest")[1]
        self.assertEqual((man["short_name"], man["start_url"], man["scope"]), ("acme-studio", "./", "./"))
        self.assertEqual(Client(self.port).req("/m/manifest.webmanifest")[1]["short_name"], "Factory")

    # ---------- the machine key ----------

    def test_machine_key_never_goes_in_a_cookie(self):
        # a cookie on 127.0.0.1 reaches every port of the machine: the key stays in ?k= or a header
        c = Client(self.port)
        for headers in ({}, {"Sec-Fetch-Mode": "navigate"}):
            self.assertEqual(c.req(f"/?k={self.key}", headers=headers), (200, b"<p>page</p>"))
            self.assertIsNone(c.last.getheader("Set-Cookie"))
        self.assertEqual(c.req("/api/answers", headers={"Cookie": f"factory_key={self.key}"})[0], 403)
        self.assertEqual(Client(self.port).req("/api/answers", headers={"X-Factory-Key": self.key})[0], 200)
        self.assertEqual(Client(self.port).req("/api/answers", headers={"X-Factory-Key": "wrong"})[0], 403)
        # through the tunnel the key in any form is not a login
        self.assertEqual(c.req(f"/api/answers?k={self.key}", headers={"Cf-Ray": "x"})[0], 403)

    def test_a_queued_phone_answer_never_replaces_a_newer_one(self):
        ph = self.pair()
        self.assertEqual(self.desk.req("/api/answers", {"a1": {"choice": "b", "note": ""}})[0], 200)
        st, b = ph.req("/m/api/answers", {"a1": {"choice": "a", "note": ""}})  # sent late, from the offline queue
        self.assertEqual((st, b["id"]), (409, "a1"))
        self.assertEqual(self.desk.req("/api/answers")[1]["a1"]["choice"], "b")

    def test_a_desktop_answer_during_a_phone_answer_is_never_replaced(self):
        # the phone's "already answered" check runs under the lock: a desktop answer that lands while the phone's
        # request is still routing (before the lock) wins, and the phone gets 409
        ph = self.pair()
        entered, go, calls, out = threading.Event(), threading.Event(), [], []
        real = serve.relay.threadless_route

        def slow(it):
            calls.append(it["id"])
            if len(calls) == 1:
                entered.set()
                go.wait(5)
            return real(it)
        with mock.patch.object(serve.relay, "threadless_route", side_effect=slow):
            t = threading.Thread(target=lambda: out.append(ph.req("/m/api/answers", {"a1": {"choice": "a", "note": ""}})))
            t.start()
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.desk.req("/api/answers", {"a1": {"choice": "b", "note": ""}})[0], 200)
            go.set()
            t.join(10)
        self.assertEqual(out[0][0], 409)
        self.assertEqual(self.desk.req("/api/answers")[1]["a1"]["choice"], "b")

    def test_the_phone_inbox_is_what_waits_on_its_owner(self):
        # the desktop's rule (team.waiting_on): an applied item is information, a delegated one waits on its holder
        box = store.read("inbox.json", {})
        box["items"] += [
            {"id": "i3", "project": "ops", "kind": "applied", "title": "Took the reco", "options": [["a", "OK"]], "at": "2026-12-26T06:00:00Z"},
            {"id": "w4", "project": "ops", "kind": "action", "title": "Sent to a worker", "options": [["a", "Go"]], "at": "2026-12-26T05:00:00Z",
             "delegation": {"to": {"type": "worker", "id": "w"}, "status": "queued"}}]
        store.write("inbox.json", box)
        ph = self.pair()
        self.assertEqual([it["id"] for it in ph.req("/m/api/inbox")[1]["items"]], ["a1", "d2"])
        with mock.patch.object(phone, "digest_data", return_value={"day": "2026-12-25", "ci": {"pass": 1, "fail": 0}, "failed": [], "merged": []}):
            self.assertEqual(ph.req("/m/api/digest")[1]["waiting"], 2)  # the notice counts the same items

    def test_an_added_instance_reads_the_digest_with_the_machine_login(self):
        # owner decision d3509: the digest's gh reads pass the added-instance door; any other gh call is still refused
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}, "time": "08:00", "tz": "UTC"})
        store.write("products.json", {"p": {"repos": ["acme/web"]}})  # the machine's own products are what it may read
        runs, prs = mock.Mock(stdout='[{"conclusion": "success", "workflowName": "ci"}]'), mock.Mock(stdout="[]")
        sent = []
        with mock.patch.object(phone.sources, "github_allowed", return_value=False), \
             mock.patch.object(phone.sources.subprocess, "run", side_effect=[runs, prs]) as gh:
            done = phone.run_digest(now=datetime(2026, 12, 26, 9, tzinfo=timezone.utc), send=lambda e: sent.append(e) or 201)
            added = os.path.join(self.tmp.name, "instances", "x")
            os.makedirs(added)
            with store.bind(added, "x"), self.assertRaises(phone.sources.GithubRefused):  # an added instance, no token of its own
                phone.sources.gh_json("pr", "list")
        self.assertEqual(gh.call_count, 2)
        self.assertEqual(sent, ["https://fcm.googleapis.com/fcm/send/abc"])
        self.assertTrue(done[0]["sent"])
        me = ph.req("/m/api/me")[1]
        self.assertNotIn("digest", me["instance"])  # the app always offers the notice

    def test_an_added_instance_reads_only_repos_the_machine_config_lists(self):
        store.write("products.json", {"p": {"repos": ["Acme/Web"]}})
        other = os.path.join(self.tmp.name, "instances", "x")  # an added instance whose admin lists a private repo
        os.makedirs(other)
        with open(os.path.join(other, "products.json"), "w", encoding="utf-8") as f:
            json.dump({"q": {"repos": ["secret-org/private"]}}, f)
        ok = mock.Mock(stdout="[]")
        with store.bind(other, "x"), mock.patch.object(phone.sources.subprocess, "run", return_value=ok) as gh:
            self.assertEqual(phone._repos(), ["secret-org/private"])  # what the instance lists is not what the machine allows
            with self.assertRaises(phone.sources.GithubRefused):  # and an added instance never reads instance #1's products
                phone.sources.run("gh", "pr", "list", "--repo", "acme/web", machine=True)
            for cmd in (("gh", "run", "list", "--repo", "secret-org/private"),
                        ("gh", "pr", "list", "--repo", "secret-org/private"),
                        ("gh", "pr", "list", "--repo", "acme/web.evil"),
                        ("gh", "pr", "list"),  # no repo named
                        ("gh", "api", "repos/acme/web/contents/x", "--repo", "acme/web"),  # not a list of runs or PRs
                        ("gh", "run", "view", "1", "--repo", "acme/web")):
                with self.assertRaises(phone.sources.GithubRefused, msg=cmd):
                    phone.sources.run(*cmd, machine=True)
            gh.assert_not_called()
            d = phone.digest_data(day="2026-12-25", now=datetime(2026, 12, 26, 9, tzinfo=timezone.utc))
            gh.assert_not_called()  # the digest did not even ask for it
            # named as not read, and no outage: the job stays green and the phone gets its notice for what it may read
            self.assertEqual((d["repos"], d["errors"], d["unread"]), (0, 0, ["secret-org/private"]))
            store.write("config.json", {"machine_repos": {"x": ["secret-org/private"]}})  # the instance's own config allows nothing
            with self.assertRaises(phone.sources.GithubRefused):
                phone.sources.run("gh", "run", "list", "--repo", "secret-org/private", machine=True)
            # the machine's operator lists it in the machine's config.json: now it is read
            with store.bind(self.tmp.name):
                store.write("config.json", {"machine_repos": {"x": ["Secret-Org/Private"]}})
            phone.sources.run("gh", "run", "list", "--repo", "secret-org/private", machine=True)
            self.assertEqual(gh.call_count, 1)
            self.assertIsNone(gh.call_args.kwargs["env"])  # the machine's own login
        with mock.patch.object(phone.sources.subprocess, "run", return_value=ok) as gh:  # instance #1 keeps its own products
            phone.sources.run("gh", "pr", "list", "--repo", "acme/web", machine=True)
            self.assertEqual(gh.call_count, 1)

    def test_the_machine_login_reads_the_repo_gh_reads_not_the_first_one_named(self):
        store.write("products.json", {"p": {"repos": ["acme/web"]}})
        ok = mock.Mock(stdout="[]")
        with mock.patch.object(phone.sources.subprocess, "run", return_value=ok) as gh:
            for tail in (("--repo", "acme/web", "--repo", "other/private"), ("--repo", "acme/web", "-R", "other/private"),
                         ("-R", "other/private", "--repo", "acme/web"), ("--repo", "acme/web", "--repo=other/private"),
                         ("--repo", "acme/web", "-Rother/private"), ("--repo=acme/web",), ("-R", "acme/web")):
                with self.assertRaises(phone.sources.GithubRefused, msg=tail):  # gh takes the last value, -R is an alias
                    phone.sources.run("gh", "pr", "list", *tail, machine=True)
            gh.assert_not_called()
            phone.sources.run("gh", "pr", "list", "--repo", "acme/web", "--json", "number", machine=True)  # the one plain spelling
            self.assertEqual(gh.call_count, 1)

    def test_one_instances_allowed_repo_is_not_another_instances(self):
        a, b = (os.path.join(self.tmp.name, "instances", i) for i in ("a", "b"))
        os.makedirs(a), os.makedirs(b)
        store.write("config.json", {"machine_repos": {"a": ["org/a-private"]}})
        ok = mock.Mock(stdout="[]")
        with mock.patch.object(phone.sources.subprocess, "run", return_value=ok) as gh:
            with store.bind(a, "a"):
                phone.sources.run("gh", "pr", "list", "--repo", "org/a-private", machine=True)
            self.assertEqual(gh.call_count, 1)
            with store.bind(b, "b"), self.assertRaises(phone.sources.GithubRefused):  # B names the same repo in its own product
                phone.sources.run("gh", "pr", "list", "--repo", "org/a-private", machine=True)
            self.assertEqual(gh.call_count, 1)

    def test_an_old_list_shaped_machine_repos_grants_nothing_and_the_doctor_says_so(self):
        from factory import doctor
        other = os.path.join(self.tmp.name, "instances", "x")
        os.makedirs(other)
        store.write("config.json", {"machine_repos": ["org/private"]})  # the old shape
        with store.bind(other, "x"), mock.patch.object(phone.sources.subprocess, "run") as gh:
            self.assertEqual(phone.sources.machine_repos(), set())
            with self.assertRaises(phone.sources.GithubRefused):
                phone.sources.run("gh", "pr", "list", "--repo", "org/private", machine=True)
        gh.assert_not_called()
        rows = doctor.machine_repos_checks()
        self.assertEqual([(n, ok) for n, ok, _ in rows], [("machine_repos", False)])
        self.assertIn('{"<instance id>"', rows[0][2])
        store.write("config.json", {"machine_repos": {"x": ["org/private"]}})
        self.assertEqual(doctor.machine_repos_checks(), [])

    def test_a_digest_read_with_an_unanswered_repo_is_kept_ten_minutes_not_a_day(self):
        store.write("products.json", {"p": {"repos": ["acme/web", "acme/app"]}})
        fine = mock.Mock(stdout="[]")
        bad = phone.sources.FactoryError("gh failed")
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        with mock.patch.object(phone.sources.subprocess, "run", side_effect=[fine, fine, bad]) as gh:
            d = phone.digest_data(now=now)
            self.assertEqual((d["repos"], d["errors"]), (1, 1))  # one repo answered, one did not
            self.assertEqual(gh.call_count, 3)
            phone.digest_data(now=now + timedelta(minutes=9))
            self.assertEqual(gh.call_count, 3)  # still the saved read: GitHub is not asked again at once
        with mock.patch.object(phone.sources.subprocess, "run", return_value=fine) as gh:
            d = phone.digest_data(now=now + timedelta(minutes=11))
            self.assertEqual((d["repos"], d["errors"], gh.call_count), (2, 0, 4))  # asked again, now whole
            phone.digest_data(now=now + timedelta(hours=5))
            self.assertEqual(gh.call_count, 4)  # a whole read stays for the day

    def test_a_bad_zone_or_a_lost_owner_role_stops_nothing_but_that_phone(self):
        ep = "https://fcm.googleapis.com/fcm/send/abc"
        phones = [self.pair() for _ in range(3)]
        for ph in phones:
            ph.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "08:00", "tz": "UTC"})
        st = store.read(phone.STATE, {})
        ids = list(st["phones"])
        st["phones"][ids[0]]["tz"] = "Mars/Olympus"  # not a zone this machine knows
        st["phones"][ids[1]]["by"] = {"email": "olive@example.com"}  # no longer an owner
        store.write(phone.STATE, st)
        store.write("config.json", {"team": {"people": {"olive": {"name": "Olive", "email": "olive@example.com", "role": "member"},
                                                        "sam": {"name": "Sam", "email": "sam@example.com", "role": "owner"}}}})
        digest = {"day": "2026-12-25", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}
        sent = []
        with mock.patch.object(phone, "digest_data", return_value=digest):
            done = phone.run_digest(now=datetime(2026, 12, 26, 9, tzinfo=timezone.utc), send=lambda e: sent.append(e) or 201)
        self.assertEqual(sorted(d["phone"] for d in done), sorted([ids[0], ids[2]]))  # the bad zone counts as UTC; the lost owner gets none
        self.assertEqual(len(sent), 2)

    def test_two_first_callers_of_the_vapid_key_end_with_one_key(self):
        keys, start = [], threading.Barrier(6)

        def first():
            start.wait()
            keys.append(phone.public_key())
        ts = [threading.Thread(target=first) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((len(keys), len(set(keys))), (6, 1))
        self.assertEqual(phone.public_key(), keys[0])

    def test_a_machine_read_naming_no_repo_is_refused_even_with_an_empty_entry_allowed(self):
        store.write("config.json", {"machine_repos": {"x": ["", "  "]}})
        store.write("products.json", {"p": {"repos": [""]}})
        self.assertEqual(phone.sources.machine_repos(), set())
        with mock.patch.object(phone.sources.subprocess, "run") as gh, self.assertRaises(phone.sources.GithubRefused):
            phone.sources.run("gh", "pr", "list", machine=True)
        gh.assert_not_called()

    def test_phones_opening_the_digest_together_make_one_set_of_gh_calls(self):
        store.write("products.json", {"p": {"repos": ["acme/web"]}})
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        slow = mock.Mock(stdout="[]")
        calls, start = [], threading.Barrier(5)

        def gh(*a, **k):
            calls.append(a)
            time.sleep(0.2)
            return slow
        out = []

        def open_digest():
            start.wait()
            out.append(phone.digest_data(now=now))
        with mock.patch.object(phone.sources.subprocess, "run", side_effect=gh):
            ts = [threading.Thread(target=open_digest) for _ in range(5)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(len(calls), 2)  # the runs and the PRs of one repo, once
        self.assertEqual(len(out), 5)

    def test_a_push_answer_never_touches_a_phone_removed_or_subscribed_again_meanwhile(self):
        ep, new_ep = "https://fcm.googleapis.com/fcm/send/abc", "https://fcm.googleapis.com/fcm/send/new"
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "08:00", "tz": "UTC"})
        other = self.pair()
        other.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "08:00", "tz": "UTC"})
        digest = {"day": "2026-12-25", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}

        done = []

        def send(endpoint):  # while the first push is out: one phone subscribes again, the other is removed
            if not done:
                done.append(1)
                ph.req("/m/api/settings", {"push": {"endpoint": new_ep}})
                phone.remove(next(k for k, v in store.read(phone.STATE, {})["phones"].items() if (v.get("push") or {}).get("endpoint") == ep))
            return 410  # the old endpoint is gone
        with mock.patch.object(phone, "digest_data", return_value=digest):
            phone.run_digest(now=datetime(2026, 12, 26, 9, tzinfo=timezone.utc), send=send)
        phones = store.read(phone.STATE, {})["phones"]
        self.assertEqual(sorted(v["push"]["endpoint"] for v in phones.values() if v.get("push")), [new_ep])  # the new one stays
        self.assertTrue(all("sent" not in v for v in phones.values() if v.get("removed")))  # a removed phone is not marked sent

    def test_a_pairing_answer_lost_on_the_way_is_sent_again_once(self):
        req = self.add_phone()
        ph = self.phone_client()
        n = ph.req("/m/api/pair/start", {"code": req["code"]})[1]["number"]
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 200)
        before = dict(ph.jar)  # what the phone holds when the answer is lost
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        first = ph.jar[serve.PHONE_COOKIE]
        ph.jar = dict(before)  # the response never arrived: the phone polls again with the same claim
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        self.assertNotEqual(ph.jar[serve.PHONE_COOKIE], first)
        self.assertEqual(ph.req("/m/api/me")[0], 200)  # the new session works
        stale = self.phone_client()
        stale.jar[serve.PHONE_COOKIE] = first
        self.assertEqual(stale.req("/m/api/me")[0], 401)  # the one that was lost does not
        # once the phone has used its session, or the grace has passed, the claim opens nothing
        late = self.phone_client()
        late.jar = dict(before)
        self.assertEqual(late.req("/m/api/pair/status")[0], 410)
        st = store.read(phone.STATE, {})
        for q in st["requests"].values():
            q["closed"] = store.iso(datetime.now(timezone.utc) - phone.CLAIM_GRACE - timedelta(seconds=5))
        store.write(phone.STATE, st)
        other = self.pair()
        st = store.read(phone.STATE, {})
        self.assertEqual(len(st["phones"]), 2)
        later = self.phone_client()
        later.jar = dict(before)
        self.assertEqual(later.req("/m/api/pair/status")[0], 410)

    def test_a_guessed_code_never_cancels_a_pairing_in_progress(self):
        req = self.add_phone()
        mine = self.phone_client()
        n = mine.req("/m/api/pair/start", {"code": req["code"]})[1]["number"]  # the owner's phone scanned it
        for i in range(phone.MAX_CODE_TRIES - 1):  # a stranger who has the right digits, from many addresses
            r = self.phone_client().req("/m/api/pair/start", {"code": req["code"]}, {"Cf-Connecting-Ip": "198.51.100.%d" % i, "Cf-Ray": "x"})
            self.assertEqual(r, (400, {"error": phone.WRONG_CODE}))
        listed = self.desk.req("/api/phones")[1]["requests"][0]
        self.assertEqual(listed["state"], "scanned")  # still waiting on the owner's pick
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 200)
        self.assertEqual(mine.req("/m/api/pair/status"), (200, {"state": "paired"}))

    def test_rotating_the_machine_key_ends_the_phones_it_paired(self):
        by_key, by_mail = self.pair(), self.pair()
        st = store.read(phone.STATE, {})
        mail = next(k for k, v in st["phones"].items() if v["by"].get("kid") and k != next(iter(st["phones"])))  # the second
        st["phones"][mail]["by"] = {"email": "sam@example.com"}
        store.write(phone.STATE, st)
        store.write("config.json", {"team": {"people": {"sam": {"name": "Sam", "email": "sam@example.com", "role": "owner"}}}})
        self.assertEqual((by_key.req("/m/api/inbox")[0], by_mail.req("/m/api/inbox")[0]), (200, 200))
        st = store.read(phone.STATE, {})
        for p in st["phones"].values():
            p["push"] = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}
        store.write(phone.STATE, st)
        store.rotate_key()
        self.assertEqual(by_key.req("/m/api/inbox")[0], 401)  # the key's phone is out
        self.assertEqual(by_mail.req("/m/api/inbox")[0], 200)  # a person's phone does not depend on the key
        digest = {"day": "2026-12-25", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}
        sent = []
        with mock.patch.object(phone, "digest_data", return_value=digest):
            phone.run_digest(now=datetime(2026, 12, 26, 9, tzinfo=timezone.utc), send=lambda e: sent.append(e) or 201)
        self.assertEqual(len(sent), 1)  # no notice to the revoked phone
        # a phone paired with the new key works
        self.desk.headers["X-Factory-Key"] = store.key()
        self.assertEqual(self.pair().req("/m/api/inbox")[0], 200)

    def test_an_empty_day_with_an_unread_repo_is_not_marked_sent(self):
        store.write("products.json", {"p": {"repos": ["acme/web", "acme/app"]}})
        ep = "https://fcm.googleapis.com/fcm/send/abc"
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "08:00", "tz": "UTC"})
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        fine = mock.Mock(stdout="[]")
        sent = []
        with mock.patch.object(phone.sources.subprocess, "run", side_effect=[fine, fine, store.FactoryError("502")]):
            done = phone.run_digest(now=now, send=lambda e: sent.append(e) or 201)
        self.assertEqual([(d["sent"], d["status"]) for d in done], [(False, "github partly unreadable")])
        self.assertNotIn("sent", next(iter(store.read(phone.STATE, {})["phones"].values())))  # tried again next run
        with mock.patch.object(phone.sources.subprocess, "run", return_value=fine):
            done = phone.run_digest(now=now + timedelta(minutes=15), send=lambda e: sent.append(e) or 201)
        self.assertEqual([(d["sent"], d["status"]) for d in done], [(False, "nothing to report")])
        self.assertEqual(next(iter(store.read(phone.STATE, {})["phones"].values()))["sent"], "2026-12-26")  # now it is done

    def test_a_key_pairing_on_an_added_instance_ends_with_the_machine_key_and_makes_no_key_there(self):
        write_registry(self.tmp.name)
        home = os.path.join(self.tmp.name, "instances", "acme-studio")
        os.makedirs(home)
        ph = self.pair("/i/acme-studio")
        self.assertEqual(ph.req("/i/acme-studio/m/api/inbox")[0], 200)
        self.assertFalse(os.path.exists(os.path.join(home, ".key")))  # no stray key of the instance's own
        with store.bind(self.tmp.name):
            store.rotate_key()  # the machine's
        self.assertEqual(ph.req("/i/acme-studio/m/api/inbox")[0], 401)

    def test_wrong_codes_never_touch_anyones_request(self):
        req = self.add_phone()
        ph = self.phone_client()
        n = ph.req("/m/api/pair/start", {"code": req["code"]})[1]["number"]  # the owner's phone scanned it
        waiting = self.add_phone()  # and another request still waits
        for _ in range(1100):  # far past any budget a request could have had
            with self.assertRaises(phone.Refused) as r:
                phone.start(code=other_code(waiting["code"]))
            self.assertEqual(r.exception.body, {"error": phone.WRONG_CODE})
        states = {q["id"]: q["state"] for q in self.desk.req("/api/phones")[1]["requests"]}
        self.assertEqual((states[req["id"]], states[waiting["id"]]), ("scanned", "new"))
        self.assertEqual(self.desk.req("/api/phones/confirm", {"id": req["id"], "number": n})[0], 200)
        self.assertEqual(ph.req("/m/api/pair/status"), (200, {"state": "paired"}))
        self.assertEqual(self.phone_client().req("/m/api/pair/start", {"code": waiting["code"]})[0], 200)

    def test_the_code_is_8_crockford_characters_and_typed_any_way(self):
        seen = set()
        for _ in range(40):
            seen.add(phone.new_request({"key": True})["code"])
        self.assertEqual(len(seen), 40)
        for c in seen:
            self.assertRegex(c, r"^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")  # no I, L, O, U
        for how in (lambda c: c, lambda c: c.lower(), lambda c: c.replace("-", ""), lambda c: " " + c[:2] + " " + c[2:] + " ",
                    lambda c: c.lower().replace("-", " ")):
            req = self.add_phone()
            self.assertEqual(self.phone_client().req("/m/api/pair/start", {"code": how(req["code"])})[0], 200, how(req["code"]))
        for bad in ("123456", "ABCD-EFGI", "ABCD-EFG", "ABCD-EFGHJ", "ILOU-ILOU"):  # six digits and letters outside the alphabet
            self.assertEqual(self.phone_client().req("/m/api/pair/start", {"code": bad}), (400, {"error": phone.WRONG_CODE}), bad)

    def test_the_scanned_link_is_not_counted_against_the_client(self):
        ph = self.phone_client()
        for i in range(phone.MAX_CODE_TRIES + 5):  # a stranger on the same network cannot lock out the owner's scan
            self.assertEqual(ph.req("/m/api/pair/start", {"r": "x" * 22})[0], 410)
        self.assertEqual(store.read(phone.ATTEMPTS, {}), {})
        req = self.add_phone()
        self.assertEqual(ph.req("/m/api/pair/start", {"r": req["url"].split("?r=")[1]})[0], 200)
        for i in range(phone.MAX_CODE_TRIES):  # typed codes keep the limit
            self.assertEqual(ph.req("/m/api/pair/start", {"code": "ABCD-EFGH"})[0], 400)
        self.assertEqual(ph.req("/m/api/pair/start", {"code": "ABCD-EFGH"}), (429, {"error": phone.TOO_MANY}))

    def test_a_full_attempts_table_drops_expired_then_oldest_and_never_refuses_a_new_client(self):
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        phone.code_limit("203.0.113.9", now=now - phone.PAIR_TTL - timedelta(seconds=5))  # a window that has ended
        for i in range(phone.MAX_CLIENTS + 40):
            phone.code_limit("2001:db8:%x::/64" % i, now=now + timedelta(seconds=i // 5))
        seen = store.read(phone.ATTEMPTS, {})
        self.assertEqual(len(seen), phone.MAX_CLIENTS)
        self.assertNotIn("203.0.113.9", seen)  # the expired one went first
        self.assertNotIn("2001:db8:0::/64", seen)  # then the oldest
        phone.code_limit("198.51.100.77", now=now + timedelta(seconds=120))  # a new client past the cap is not refused
        self.assertEqual(len(store.read(phone.ATTEMPTS, {})), phone.MAX_CLIENTS)

    def test_a_typed_code_of_a_closed_request_looks_like_an_unknown_one(self):
        req = self.add_phone()
        self.assertEqual(self.desk.req("/api/phones/deny", {"id": req["id"]})[0], 200)
        ph = self.phone_client()
        self.assertEqual(ph.req("/m/api/pair/start", {"code": req["code"]}), ph.req("/m/api/pair/start", {"code": "0000-0000"}))

    def test_the_notice_slot_rounds_up_so_it_never_comes_early(self):
        self.assertEqual([phone._slot(t) for t in ("08:00", "08:01", "08:15", "08:16", "23:45", "00:00")],
                         ["08:00", "08:15", "08:15", "08:30", "23:45", "00:00"])
        self.assertEqual(phone._slot("23:59"), "23:45")  # the last mark of the day: later times are saved as it

    def test_a_time_after_the_last_cron_mark_is_saved_as_it_and_a_missed_run_is_caught_up(self):
        ph = self.pair()
        ep = "https://fcm.googleapis.com/fcm/send/abc"
        st, me = ph.req("/m/api/settings", {"push": {"endpoint": ep}, "time": "23:50", "tz": "UTC"})
        self.assertEqual(me["phone"]["time"], "23:45")  # what the app then shows
        digest = {"day": "2026-12-29", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}
        sent = []
        with mock.patch.object(phone, "digest_data", return_value=digest):
            phone.run_digest(now=datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc), send=lambda e: sent.append(e) or 201)
            self.assertEqual(sent, [])  # not before its time
            # the 23:45 and 00:00 runs did not happen: the 23:55 run still sends it, that day
            phone.run_digest(now=datetime(2026, 12, 30, 23, 55, tzinfo=timezone.utc), send=lambda e: sent.append(e) or 201)
        self.assertEqual(sent, [ep])

    def test_the_dependencies_are_in_the_manifests(self):
        for rel in ("README.md", os.path.join(".github", "workflows", "tests.yml")):
            with open(os.path.join(REPO, rel), encoding="utf-8") as f:
                text = f.read().lower()
            self.assertIn("pyjwt", text, rel)
            self.assertIn("cryptography", text, rel)

    def test_every_phone_api_route_refuses_without_a_session(self):
        anon = self.phone_client()
        for path in ("/m/api/me", "/m/api/inbox", "/m/api/digest", "/m/api/push/key"):
            self.assertEqual(anon.req(path)[0], 401, path)
        for path in ("/m/api/answers", "/m/api/snooze", "/m/api/settings", "/m/api/signout"):
            self.assertEqual(anon.req(path, {})[0], 401, path)
        # the source lists no other /m/api/ route: a new one must be added here, with its refusal
        with open(os.path.join(REPO, "factory", "serve.py"), encoding="utf-8") as f:
            routes = set(re.findall(r'"(/m/api/[a-z/]+)"', f.read()))
        self.assertEqual(routes, {"/m/api/me", "/m/api/inbox", "/m/api/digest", "/m/api/push/key", "/m/api/answers", "/m/api/snooze",
                                  "/m/api/settings", "/m/api/signout", "/m/api/pair/status", "/m/api/pair/start"})

    def test_an_unreachable_push_service_is_tried_again(self):
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}, "time": "08:00", "tz": "UTC"})
        digest = {"day": "2026-12-25", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        with mock.patch.object(phone, "digest_data", return_value=digest):
            self.assertEqual(phone.run_digest(now=now, send=lambda e: None)[0]["status"], "push service unreachable")
            sent = phone.run_digest(now=now + timedelta(minutes=15), send=lambda e: 201)
        self.assertTrue(sent[0]["sent"])
        # 410 and 404: the subscription is gone, so it is dropped. Any other refusal keeps it and the day unsent
        with mock.patch.object(phone, "digest_data", return_value=digest):
            for refusal in (403, 400, 307, 429, 503):
                again = now + timedelta(days=1)
                self.assertEqual(phone.run_digest(now=again, send=lambda e: refusal)[0]["status"], refusal)
                self.assertTrue(ph.req("/m/api/me")[1]["phone"]["push"], refusal)  # still subscribed
                later = phone.run_digest(now=again + timedelta(minutes=15), send=lambda e: refusal)
                # a 4xx that will not change on retry (not 429) is not tried again the same day; the rest are
                self.assertEqual([d["status"] for d in later], [] if refusal in (403, 400) else [refusal], refusal)
                now = now + timedelta(days=1)
            self.assertEqual(phone.run_digest(now=now + timedelta(days=1), send=lambda e: 410)[0]["status"], 410)
        self.assertFalse(ph.req("/m/api/me")[1]["phone"]["push"])  # 410: dropped

    def test_a_refusal_that_will_not_change_is_tried_once_a_day(self):
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}, "time": "08:00", "tz": "UTC"})
        digest = {"day": "2026-12-25", "ci": {"pass": 3, "fail": 0}, "failed": [], "merged": [], "repos": 1}
        calls = []
        day = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)

        def refuse(e):
            calls.append(e)
            return 403
        with mock.patch.object(phone, "digest_data", return_value=digest):
            for i in range(60):  # a cron every 15 minutes from 09:00 to 23:45
                phone.run_digest(now=day + timedelta(minutes=15 * i), send=refuse)
            self.assertEqual(len(calls), 1)  # the first run reported it, the rest skipped the phone
            phone.run_digest(now=day + timedelta(days=1), send=refuse)  # the next day tries again
            self.assertEqual(len(calls), 2)
            phone.run_digest(now=day + timedelta(days=1, minutes=15), send=refuse)
            self.assertEqual(len(calls), 2)
            ph.req("/m/api/settings", {"push": {"endpoint": "https://fcm.googleapis.com/fcm/send/new"}})  # re-subscribed
            phone.run_digest(now=day + timedelta(days=1, minutes=30), send=refuse)
            self.assertEqual(len(calls), 3)  # sooner than the next day

    def test_phone_digest_exits_1_when_a_notice_failed(self):
        from factory import cli
        err = io.StringIO()
        for done, code in (([], 0), ([{"phone": "p", "sent": False, "status": "nothing to report"}], 0),
                           ([{"phone": "p", "sent": False, "status": 410, "host": "fcm.googleapis.com"}], 0),  # dropped: gone
                           ([{"phone": "p", "sent": False, "status": 404, "host": "fcm.googleapis.com"}], 0),
                           ([{"phone": "p", "sent": False, "status": 403, "host": "fcm.googleapis.com"}], 1),  # kept: look at it
                           ([{"phone": "p", "sent": False, "status": 400, "host": "fcm.googleapis.com"}], 1),
                           ([{"phone": "p", "sent": False, "status": 503}], 1),
                           ([{"phone": "p", "sent": False, "status": 429}], 1),
                           ([{"phone": "p", "sent": False, "status": "push service unreachable"}], 1),
                           ([{"phone": "p", "sent": False, "status": "github unreachable"}], 1)):
            with mock.patch.object(phone, "run_digest", return_value=done), contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["phone", "digest"]) or 0, code, done)

    def test_the_digest_failure_names_the_status_and_the_push_service(self):
        from factory import cli
        done = [{"phone": "p", "sent": False, "status": 403, "host": "web.push.apple.com"}]
        with mock.patch.object(phone, "run_digest", return_value=done), contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["phone", "digest"]), 1)
        self.assertIn("403 from web.push.apple.com", err.getvalue())
        self.assertIn("notify.url", err.getvalue())  # a 403 with the placeholder VAPID contact says what to set

    def test_settings_name_the_instance_on_an_added_instance(self):
        write_registry(self.tmp.name)
        os.makedirs(os.path.join(self.tmp.name, "instances", "acme-studio"))
        ph = self.pair("/i/acme-studio")
        st, me = ph.req("/i/acme-studio/m/api/settings", {"time": "09:30", "tz": "UTC"})
        self.assertEqual((st, me["instance"]["name"]), (200, "Acme Studio"))
        self.assertEqual(ph.req("/i/acme-studio/m/api/me")[1]["instance"]["name"], "Acme Studio")

    def test_the_phone_app_makes_its_subscription_again_when_the_vapid_key_differs(self):
        import subprocess
        with open(serve.PHONE_PAGE, encoding="utf-8") as f:
            src = f.read()
        fns = "\n".join(re.search(rf"(?:async )?function {n}\(.*?\n}}\n", src, re.S).group(0) for n in ("b64u", "healPush"))
        js = fns + """
const b64 = u => Buffer.from(u).toString("base64url");
const mk = (haveKey) => { const log = [];
  const sub = haveKey === undefined ? null : {options: {applicationServerKey: haveKey && new Uint8Array(haveKey).buffer}, unsubscribe: async () => log.push("unsub")};
  return {log, reg: {pushManager: {getSubscription: async () => sub, subscribe: async o => { log.push(["sub", b64(o.applicationServerKey)]); return {endpoint: "https://x/new"}; }}}}; };
const key = b64([1, 2, 3, 4]);
(async () => {
  let m = mk([1, 2, 3, 4]); const same = await healPush(m.reg, key);                 // same key: nothing happens
  m = mk([9, 9, 9, 9]); const diff = await healPush(m.reg, key), dl = m.log;          // another key: made again with the current one
  m = mk(null); const unknown = await healPush(m.reg, key);                            // the browser cannot say: left alone
  m = mk(undefined); const none = await healPush(m.reg, key);                          // the server says on, the browser has none: subscribe
  console.log(JSON.stringify({same, diff, dl, unknown, none: [none, m.log]}));
})();
"""
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out, {"same": None, "diff": {"endpoint": "https://x/new"}, "dl": ["unsub", ["sub", "AQIDBA"]], "unknown": None,
                               "none": [{"endpoint": "https://x/new"}, [["sub", "AQIDBA"]]]})
        self.assertIn("healPushOnOpen();", src)  # and the app does it every time it opens

    def test_a_github_failure_is_retried_not_cached_for_the_day(self):
        ph = self.pair()
        ph.req("/m/api/settings", {"push": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}, "time": "08:00", "tz": "UTC"})
        now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
        runs = [{"conclusion": "success", "workflowName": "ci"}]
        store.write("products.json", {"p": {"repos": ["acme/app", "acme/old"]}})  # what the machine's login may read
        with mock.patch.object(phone, "_repos", return_value=["acme/app"]), \
             mock.patch.object(phone.sources, "github_allowed", return_value=True):
            with mock.patch.object(phone, "_gh", side_effect=store.FactoryError("502")):
                self.assertEqual(phone.run_digest(now=now, send=lambda e: 201), [{"phone": mock.ANY, "sent": False, "status": "github unreachable"}])
            self.assertEqual(store.read(phone.DIGEST_REL, {})["errors"], 1)  # kept for 10 minutes only (see the test of that)
            with mock.patch.object(phone, "_gh", side_effect=[runs, []]) as gh:
                self.assertTrue(phone.run_digest(now=now + timedelta(minutes=15), send=lambda e: 201)[0]["sent"])
            # the digest is yesterday's (UTC): CI runs created and PRs merged on 2026-12-25
            self.assertIn("2026-12-25", gh.call_args_list[0].args)
            self.assertIn("merged:2026-12-25", gh.call_args_list[1].args)
            # one repo gh cannot read does not block the others: they are sent, the bad one is named
            with mock.patch.object(phone, "_repos", return_value=["acme/app", "acme/old"]), \
                 mock.patch.object(phone, "_gh", side_effect=[runs, [], store.FactoryError("404")]):
                done = phone.run_digest(now=now + timedelta(days=1), send=lambda e: 201)
            self.assertTrue(done[0]["sent"], done)
            self.assertEqual(store.read(phone.DIGEST_REL, {})["unread"], ["acme/old"])
            self.assertIn("Not read: acme/old.", phone.notice_text(store.read(phone.DIGEST_REL, {}), 0)[1])


class QrTest(unittest.TestCase):
    def test_sizes_and_limit(self):
        from factory import qr
        self.assertEqual(len(qr.matrix("hi")), 21)
        self.assertEqual(len(qr.matrix("https://factory.example.org/i/acme-studio/pair?r=" + "x" * 22)), 37)
        with self.assertRaises(store.FactoryError):
            qr.matrix("x" * 300)


if __name__ == "__main__":
    unittest.main()
