"""Shared prototype links (feature f5): the owner's API in factory serve, and the outsider server share_serve."""
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import config, serve, share_serve, shares, store, team


def tree(root):
    out = {}
    for d, _, files in os.walk(root):
        for name in files:
            p = os.path.join(d, name)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = hashlib.sha256(f.read()).hexdigest()
    return out


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def add_proto(pid="pay", versions=(1,), feature="Pay link"):
    protos = [p for p in store.read(store.PROTOS_REL, []) if p["id"] != pid]
    protos.append({"id": pid, "feature": feature, "product": "app", "project": "p1",
                   "versions": [{"v": n, "status": "validated", "file": f"protos/{pid}/v{n}.html"} for n in sorted(versions, reverse=True)]})
    store.write(store.PROTOS_REL, protos)
    for n in versions:
        store.write_text(f"protos/{pid}/v{n}.html", f"<!doctype html><p>PROTO-{pid}-v{n}</p>")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        add_proto()
        config.set_value("share.notes", "off")  # f5 pins the page without notes; f11's notes: tests/test_proto_notes.py
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), share_serve.ShareHandler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.mails = []  # the test double of notify.send: (to, subject, text)
        p = mock.patch.object(share_serve.notify, "send", side_effect=lambda to, s, t: self.mails.append((to, s, t)) or True)
        p.start()
        self.addCleanup(p.stop)

    def req(self, path, form=None, cookie=None, method=None, headers=None):
        h = dict(headers or {})
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            h["Cookie"] = cookie
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.build_opener(NoRedirect).open(r, timeout=5) as resp:
                return resp.status, resp.read().decode(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def path(self, link):
        return "/s/" + shares.token(link["id"])

    def code_from_mail(self):
        return re.search(r"\b(\d{6})\b", self.mails[-1][2]).group(1)


class Owner(Base):
    def test_c62_an_anyone_link_opens_only_that_prototype(self):
        add_proto("other", (1,), "Other one")
        code, body = shares.api({"action": "create", "proto": "pay", "v": 1, "access": "anyone"})
        self.assertEqual(code, 200, body)
        link = body["link"]
        self.assertEqual(link["status"], "on")
        self.assertTrue(link["url"].startswith(shares.DEFAULT_URL + "/s/"))
        self.assertEqual([x["id"] for x in shares.listing()["links"] if x["status"] == "on"], [link["id"]])
        status, page, _ = self.req(self.path(link))
        self.assertEqual(status, 200)
        self.assertIn('src="' + self.path(link) + '/p"', page)
        self.assertNotIn("api/", page)
        status, frame, _ = self.req(self.path(link) + "/p")
        self.assertEqual((status, frame), (200, "<!doctype html><p>PROTO-pay-v1</p>"))
        for other in ("/s/" + shares.token(link["id"]) + "/../other", "/protos/other/v1.html", "/api/shares", "/"):
            self.assertIn(self.req(other)[0], (404,), other)

    def test_token_is_never_stored_and_is_unguessable(self):
        _, body = shares.api({"action": "create", "proto": "pay", "v": 1, "access": "anyone"})
        tok = shares.token(body["link"]["id"])
        self.assertEqual(len(tok), 43)
        raw = read(store.path(shares.FILE))
        self.assertNotIn(tok, raw)
        self.assertIn(hashlib.sha256(tok.encode()).hexdigest(), raw)
        self.assertNotIn("hash", body["link"])
        self.assertEqual(oct(os.stat(store.path(shares.KEY_FILE)).st_mode & 0o777), "0o600")
        self.assertEqual(self.req("/s/" + tok[:-1] + ("A" if tok[-1] != "A" else "B"))[0], 404)

    def test_c63_emails_link_needs_valid_addresses(self):
        for emails, why in (([], "at least one"), (["nope"], "not an email"), (["a@b"], "not an email")):
            code, body = shares.api({"action": "create", "proto": "pay", "v": 1, "access": "emails", "emails": emails})
            self.assertEqual(code, 400)
            self.assertIn(why, body["error"])
        self.assertFalse(os.path.exists(store.path(shares.FILE)))

    def test_bad_requests_change_nothing(self):
        for patch in ({"action": "create", "proto": "nope", "v": 1, "access": "anyone"},
                      {"action": "create", "proto": "pay", "v": 9, "access": "anyone"},
                      {"action": "create", "proto": "pay", "v": 1, "access": "all"},
                      {"action": "create", "proto": "pay", "v": 1, "access": "anyone", "days": 0},
                      {"action": "create", "proto": "pay", "v": 1, "access": "anyone", "until": "2000-01-01"},
                      {"action": "off", "id": "nope"}, {"action": "drop", "id": "x"}, []):
            self.assertEqual(shares.api(patch)[0], 400, patch)
        self.assertFalse(os.path.exists(store.path(shares.FILE)))

    def test_invited_people_are_mailed_the_link(self):
        code, body = shares.api({"action": "create", "proto": "pay", "v": 1, "access": "emails", "emails": ["Ana@Example.com"]})
        self.assertEqual(code, 200)
        self.assertEqual(body["link"]["emails"], ["ana@example.com"])
        self.assertTrue(body["local"])  # share.url unset: the owner is told the link opens on this machine only
        sent = []  # share.url unset: a mailed 127.0.0.1 link would open nothing, so nobody is mailed
        self.assertIsNone(shares.invite(body["link"], lambda to, s, t: sent.append(to) or True))
        self.assertEqual(sent, [])
        config.set_value("share.url", "https://share.example.com")
        body["link"]["url"] = shares.url(body["link"]["id"])
        self.assertFalse(shares.api({"action": "create", "proto": "pay", "v": 1, "access": "anyone"})[1]["local"])
        with mock.patch("factory.notify.send", return_value=False):
            self.assertIsNone(shares.invite(body["link"]))
        self.assertEqual(shares.invite(body["link"], lambda to, s, t: sent.append((to, t)) or True), 1)
        self.assertIn(body["link"]["url"], sent[0][1])


class Outsider(Base):
    def emails_link(self):
        return shares.create("pay", 1, "emails", ["ana@example.com"])

    def test_c64_an_address_not_invited_is_told_and_kept_out(self):
        link = self.emails_link()
        status, page, _ = self.req(self.path(link))
        self.assertEqual(status, 200)
        self.assertIn("Send me a code", page)
        self.assertNotIn("PROTO-", page)
        status, page, _ = self.req(self.path(link) + "/email", {"email": "eve@example.com"})
        self.assertEqual(status, 403)
        self.assertIn("You are not on the invite list", page)
        self.assertEqual(self.mails, [])
        self.assertEqual(self.req(self.path(link) + "/p")[0], 403)

    def test_c65_the_right_code_opens_it_and_a_wrong_one_does_not(self):
        link = self.emails_link()
        status, page, _ = self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        self.assertEqual(status, 200)
        self.assertIn("Check your inbox", page)
        self.assertEqual(self.mails[-1][0], "ana@example.com")
        good = self.code_from_mail()
        raw = read(store.path(shares.FILE))
        self.assertNotIn(good, raw.replace(link["id"], ""))  # stored as an HMAC only
        wrong = "000000" if good != "000000" else "111111"
        status, page, headers = self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": wrong})
        self.assertEqual(status, 403)
        self.assertIn("Wrong code. Try again.", page)
        self.assertIsNone(headers.get("Set-Cookie"))
        self.assertEqual(self.req(self.path(link) + "/p")[0], 403)
        status, _, headers = self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": good})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=" + self.path(link), cookie)
        jar = cookie.split(";")[0]
        status, page, _ = self.req(self.path(link), cookie=jar)
        self.assertEqual(status, 200)
        self.assertIn("Nothing you do here is saved", page)
        self.assertEqual(self.req(self.path(link) + "/p", cookie=jar)[:2], (200, "<!doctype html><p>PROTO-pay-v1</p>"))
        # the code is single use, and a cookie made for another link does not open this one
        self.assertEqual(self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": good})[0], 403)
        other = self.emails_link()
        self.assertEqual(self.req(self.path(other) + "/p", cookie=jar)[0], 403)

    def test_codes_have_a_try_limit_an_expiry_and_a_send_limit(self):
        link = self.emails_link()
        self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        good = self.code_from_mail()
        wrong = "000000" if good != "000000" else "111111"
        for _ in range(shares.CODE_TRIES):
            self.assertEqual(self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": wrong})[0], 403)
        self.assertEqual(self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": good})[0], 403)  # burned
        self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        good = self.code_from_mail()
        later = shares._now() + shares.CODE_TTL + timedelta(seconds=1)
        with mock.patch.object(shares, "_now", return_value=later):
            self.assertEqual(self.req(self.path(link) + "/code", {"email": "ana@example.com", "code": good})[0], 403)
        self.req(self.path(link) + "/email", {"email": "ana@example.com"})  # the third mail in the window
        status, page, _ = self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        self.assertEqual(status, 429)
        self.assertEqual(len(self.mails), shares.CODE_SENDS)

    def test_daily_caps_stop_endless_guessing_and_mail(self):
        link = self.emails_link()
        t0 = shares._now()
        steps = [t0 + shares.CODE_WINDOW * i for i in range(8)]
        fails = 0
        for now in steps:  # send, then wrong codes, every window: the day cap ends it
            with mock.patch.object(shares, "_now", return_value=now):
                shares.send_code(link, "ana@example.com", lambda *a: self.mails.append(a) or True)
                for _ in range(shares.CODE_TRIES):
                    fails += not shares.check_code(link, "ana@example.com", "999999" if self.code_from_mail() != "999999" else "888888")
        with mock.patch.object(shares, "_now", return_value=steps[-1]):
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: True), "limit")
        self.assertLessEqual(len(self.mails), shares.CODE_FAILS_DAY // shares.CODE_TRIES)
        with mock.patch.object(shares, "_now", return_value=t0 + timedelta(days=1, hours=3)):
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: self.mails.append(a) or True), "sent")

    def test_the_invite_list_cannot_be_guessed_without_end(self):
        link = self.emails_link()
        for i in range(shares.ASKS_DAY):
            self.assertEqual(shares.send_code(link, f"x{i}@example.com", lambda *a: True), "not-invited")
        # past the cap every address gets the same page, invited or not, and guesses are no longer counted
        zed = self.req(self.path(link) + "/email", {"email": "zed@example.com"})
        ana = self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        self.assertEqual((zed[0], ana[0]), (200, 200))
        self.assertEqual(zed[1].replace("zed@", "X@"), ana[1].replace("ana@", "X@"))
        self.assertNotIn("not on the invite list", zed[1])
        for _ in range(50):  # the invitee still gets in: the mail goes out in the background
            if self.mails:
                break
            threading.Event().wait(0.05)
        self.assertEqual([m[0] for m in self.mails], ["ana@example.com"])
        slow = threading.Event()  # and the answer does not wait for the mail provider
        with mock.patch.object(shares, "_now", return_value=shares._now() + shares.CODE_WINDOW):
            t0 = time.monotonic()
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: slow.wait(2) or True), "maybe")
            self.assertLess(time.monotonic() - t0, 1)
        slow.set()
        for _ in range(shares.CODE_SENDS):  # past her own limit the answer is the same page too
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: True), "maybe")
        self.assertEqual(len(shares._links()[0]["asks"]), shares.ASKS_DAY)

    def test_an_invitee_with_a_code_today_is_not_locked_out_by_strangers(self):
        link = self.emails_link()
        self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: True), "sent")
        for i in range(shares.ASKS_DAY + 5):
            shares.send_code(link, f"x{i}@example.com", lambda *a: True)
        later = shares._now() + shares.CODE_WINDOW
        got = threading.Event()
        with mock.patch.object(shares, "_now", return_value=later):
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: got.set() or True), "maybe")
        self.assertTrue(got.wait(5))

    def test_wrong_codes_on_one_link_have_a_day_cap(self):
        people = [f"p{i}@example.com" for i in range(3)]
        link = shares.create("pay", 1, "emails", people)
        t0, wrong = shares._now(), 0
        for i, who in enumerate(people):
            for w in range(shares.CODE_FAILS_DAY // shares.CODE_TRIES):
                with mock.patch.object(shares, "_now", return_value=t0 + shares.CODE_WINDOW * (4 * i + w)):
                    if shares.send_code(link, who, lambda *a: self.mails.append(a) or True) != "sent":
                        continue
                    bad = "999999" if self.code_from_mail() != "999999" else "888888"
                    for _ in range(shares.CODE_TRIES):
                        wrong += not shares.check_code(link, who, bad)
        self.assertGreaterEqual(wrong, shares.LINK_FAILS_DAY)
        with mock.patch.object(shares, "_now", return_value=t0 + timedelta(hours=4)):
            self.assertEqual(shares.send_code(link, "p2@example.com", lambda *a: True), "limit")
        self.assertEqual(len(shares._links()[0]["fails"]), shares.LINK_FAILS_DAY)
        before = os.path.getsize(store.path(shares.FILE))
        for _ in range(20):  # past the cap a wrong code writes nothing
            self.assertFalse(shares.check_code(link, "p0@example.com", "123456"))
        self.assertEqual(os.path.getsize(store.path(shares.FILE)), before)

    def test_the_session_cookie_is_secure_off_this_machine(self):
        self.assertFalse(shares.cookie_secure())
        for u, secure in (("https://share.example.com", True), ("http://192.168.1.5:3049", False)):
            with mock.patch.object(shares, "base_url", return_value=u):
                self.assertEqual(shares.cookie_secure(), secure)  # a Secure cookie over http is dropped

    def test_a_cross_site_form_is_refused(self):
        link = self.emails_link()
        status, _, _ = self.req(self.path(link) + "/email", {"email": "ana@example.com"}, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 400)
        self.assertEqual(self.mails, [])

    def test_no_mail_route_says_so(self):
        link = self.emails_link()
        with mock.patch.object(share_serve.notify, "send", return_value=False):
            status, page, _ = self.req(self.path(link) + "/email", {"email": "ana@example.com"})
        self.assertEqual(status, 503)
        self.assertIn("could not be sent", page)

    def test_c66_a_link_past_its_time_has_expired(self):
        a = shares.create("pay", 1, "anyone", days=1)
        b = shares.create("pay", 1, "emails", ["ana@example.com"], until=(shares._now() + timedelta(days=2)).strftime("%Y-%m-%d"))
        self.assertEqual(self.req(self.path(a))[0], 200)
        later = shares._now() + timedelta(days=3)
        with mock.patch.object(shares, "_now", return_value=later):
            for link in (a, b):
                for sub in ("", "/p"):
                    status, page, _ = self.req(self.path(link) + sub)
                    self.assertEqual(status, 410)
                    self.assertIn("This link has expired", page)
            self.assertEqual({x["status"] for x in shares.listing()["links"]}, {"expired"})
            with self.assertRaises(store.FactoryError):
                shares.switch(a["id"], True)
            shares.extend(a["id"], 7)
            self.assertEqual(self.req(self.path(a))[0], 200)

    def test_c67_switched_off_stops_the_next_open_and_on_brings_it_back(self):
        link = shares.create("pay", 1, "anyone")
        self.assertEqual(self.req(self.path(link) + "/p")[0], 200)
        code, body = shares.api({"action": "off", "id": link["id"]})
        self.assertEqual((code, body["link"]["status"]), (200, "off"))
        for sub in ("", "/p"):
            status, page, _ = self.req(self.path(link) + sub)
            self.assertEqual(status, 410)
            self.assertIn("This link was switched off", page)
        self.assertEqual(shares.api({"action": "on", "id": link["id"]})[1]["link"]["status"], "on")
        self.assertEqual(self.req(self.path(link) + "/p")[0], 200)

    def test_c68_nothing_the_outsider_does_is_saved(self):
        link = shares.create("pay", 1, "anyone")
        status, page, headers = self.req(self.path(link))
        self.assertIn("Nothing you do here is saved", page)
        self.assertRegex(page, r'<a class="btn" href="/s/[^"]+/p" target="proto">Start over</a>')
        self.assertIn('<iframe name="proto"', page)
        self.assertNotIn("<script", page)
        self.assertNotIn("allow-same-origin", page)
        _, _, fh = self.req(self.path(link) + "/p")
        csp = fh["Content-Security-Policy"]
        self.assertTrue(csp.startswith("sandbox allow-scripts allow-forms allow-modals;"))
        self.assertNotIn("allow-same-origin", csp)
        for d in ("connect-src 'none'", "form-action 'none'", "default-src 'none'"):
            self.assertIn(d, csp)
        before = tree(self.tmp.name)
        for path, method in (("", "POST"), ("/p", "POST"), ("/p", "PUT"), ("", "DELETE")):
            self.assertIn(self.req(self.path(link) + path, method=method, form={"x": "1"} if method == "POST" else None)[0], (405,))
        self.assertEqual(self.req(self.path(link) + "/p")[0], 200)  # the prototype, reloaded: the same first state
        self.assertEqual(tree(self.tmp.name), before)

    def test_c69_a_link_keeps_its_version_until_moved(self):
        link = shares.create("pay", 1, "anyone")
        add_proto("pay", (1, 2))
        self.assertEqual(self.req(self.path(link) + "/p")[1], "<!doctype html><p>PROTO-pay-v1</p>")
        self.req(self.path(link))
        row = shares.listing()["links"][0]
        self.assertEqual((row["v"], row["latest"], row["opens"]), (1, 2, 1))
        code, body = shares.api({"action": "move", "id": link["id"]})
        self.assertEqual((code, body["link"]["v"]), (200, 2))
        self.assertEqual(self.req(self.path(link) + "/p")[1], "<!doctype html><p>PROTO-pay-v2</p>")
        self.assertEqual(shares.url(link["id"]), link["url"])  # the same link


class Review(Base):
    def test_a_prototype_id_longer_than_40_characters_can_be_shared(self):
        pid = "app-" + "a-long-feature-name-" * 4 + "1303"  # proto add makes ids of any length
        add_proto(pid)
        link = shares.create(pid, 1, "anyone")
        code, body = self.req(self.path(link) + "/p")[:2]
        self.assertEqual(code, 200)
        self.assertIn(f"PROTO-{pid}-v1", body)
        for bad in ("../pay", "pay/../x", "Pay", ""):
            with self.assertRaises(shares.FactoryError):
                shares.proto_file({**link, "proto": bad})

    def test_opens_are_counted_without_the_instance_json_lock(self):
        link = shares.create("pay", 1, "anyone")
        with store.lock():  # a dashboard write holds the instance lock: outsiders' opens do not wait on it
            t = threading.Thread(target=shares.count_open, args=(link["id"],), daemon=True)
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive())
        self.assertEqual(shares.listing()["links"][0]["opens"], 1)
        for bad in ('{"%s": "x"}' % link["id"], "not json"):  # a bad counter file never fails the list or an open
            store.write_text(shares.OPENS_FILE, bad)
            self.assertEqual(shares.listing()["links"][0]["opens"], 0)
            self.assertEqual(self.req(self.path(link))[0], 200)
        with mock.patch.object(shares.store, "write", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.req(self.path(link))[0], 200)  # a counter that cannot be written loses a count only

    def test_past_the_ask_cap_invited_and_not_invited_do_the_same_work_before_answering(self):
        link = shares.create("pay", 1, "emails", ["ana@example.com"])
        for i in range(shares.ASKS_DAY):
            shares.send_code(link, f"x{i}@example.com", lambda *a: True)
        before = open(store.path(shares.FILE), "rb").read()
        with mock.patch.object(shares.threading, "Thread") as thread, mock.patch.object(shares, "LATER", 2), \
                mock.patch.object(shares, "_later", {}):  # the background part is not run here
            for who in ("ana@example.com", "zed@example.com"):
                self.assertEqual(shares.send_code(link, who, lambda *a: True), "maybe")
            self.assertEqual(thread.call_count, 2)  # one thread each, invited or not
            self.assertEqual(shares.send_code(link, "ana@example.com", lambda *a: True), "maybe")
            self.assertEqual(thread.call_count, 2)  # all background slots busy: dropped, same answer, no new thread
        self.assertEqual(open(store.path(shares.FILE), "rb").read(), before)  # and no write before any answer
        with mock.patch.object(shares.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            for _ in range(shares.LATER + 1):  # a thread that never starts gives its slot back
                with self.assertRaises(RuntimeError):
                    shares.send_code(link, "ana@example.com", lambda *a: True)

    def test_deleting_the_key_kills_every_link(self):
        link = shares.create("pay", 1, "anyone")
        path = self.path(link)
        self.assertEqual(self.req(path)[0], 200)
        mailed = shares.create("pay", 1, "emails", ["ana@example.com"])
        os.remove(store.path(shares.KEY_FILE))
        self.assertEqual(self.req(path)[0], 404)
        self.assertIsNone(shares.find(path[3:]))
        shown = shares.listing()["links"]
        self.assertEqual({x["status"] for x in shown}, {"dead"})
        self.assertEqual({x["url"] for x in shown}, {None})
        with self.assertRaises(shares.FactoryError):
            shares.switch(link["id"], True)
        with self.assertRaises(shares.FactoryError):
            shares.move(link["id"])
        os.remove(store.path(shares.KEY_FILE))
        done = []  # a code request while the key is gone must not wait on store.lock forever
        t = threading.Thread(target=lambda: done.append(shares.send_code(mailed, "ana@example.com", lambda *a: True)),
                             daemon=True)
        t.start()
        t.join(5)
        self.assertEqual(done, ["sent"])

    def test_a_key_that_cannot_be_made_says_why(self):
        with mock.patch.object(shares.os, "link", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaises(shares.FactoryError):
                shares.token("s1")
        self.assertEqual([f for f in os.listdir(self.tmp.name) if f.startswith(".share-key")], [])

    def test_odd_rows_in_shares_json_are_refused_not_crashed_on(self):
        link = shares.create("pay", 1, "anyone")
        rows = store.read(shares.FILE, [])
        rows[0]["codes"] = []
        store.write(shares.FILE, rows)
        with self.assertRaises(shares.FactoryError):
            shares.listing()
        self.assertIsNone(shares.find(shares.token(link["id"])))

    def test_a_switched_off_link_past_its_end_asks_for_days(self):
        link = shares.create("pay", 1, "anyone", days=1)
        shares.switch(link["id"], False)
        with mock.patch.object(shares, "_now", return_value=shares._now() + timedelta(days=2)):
            self.assertEqual(shares.listing()["links"][0]["status"], "expired")
            self.assertEqual(shares.extend(link["id"], 3)["status"], "on")
            self.assertEqual(shares.api({"action": "extend", "id": link["id"]})[0], 400)  # no days: no endless link

    def test_a_broken_instance_does_not_stop_the_others(self):
        root = self.tmp.name
        with open(os.path.join(root, "instances.json"), "w", encoding="utf-8") as f:
            json.dump({"instances": {"main": {"name": "Main", "dir": ".", "primary": True},
                                     "acme": {"name": "Acme", "dir": "instances/acme"}}}, f)
        store.forget_instances()
        with store.bind(root, "main"):
            link = shares.create("pay", 1, "anyone")
            path = self.path(link)
        with store.bind(os.path.join(root, "instances", "acme"), "acme"):
            store.write(shares.FILE, {})
        self.assertEqual(self.req(path)[0], 200)


class Instances(Base):
    def test_a_link_opens_its_own_instance_file_only(self):
        root = self.tmp.name
        with open(os.path.join(root, "instances.json"), "w", encoding="utf-8") as f:
            json.dump({"instances": {"main": {"name": "Main", "dir": ".", "primary": True},
                                     "acme": {"name": "Acme", "dir": "instances/acme"}}}, f)
        store.forget_instances()
        acme = os.path.join(root, "instances", "acme")
        with store.bind(acme, "acme"):
            add_proto("pay", (1,), "Acme pay")
            store.write_text("protos/pay/v1.html", "<p>ACME</p>")
            link = shares.create("pay", 1, "anyone")
            path = self.path(link)
        self.assertTrue(self.req(path + "/p")[1].startswith("<p>ACME</p>"))  # acme's own share.notes: unset, so on
        with store.bind(root, "main"):
            self.assertEqual(shares.listing()["links"], [])
            self.assertEqual(self.req(self.path(link) + "/p")[0], 404)  # each instance has its own key


    def test_a_background_code_mail_uses_its_own_instance(self):
        root = self.tmp.name
        with open(os.path.join(root, "instances.json"), "w", encoding="utf-8") as f:
            json.dump({"instances": {"main": {"name": "Main", "dir": ".", "primary": True},
                                     "acme": {"name": "Acme", "dir": "instances/acme"}}}, f)
        store.forget_instances()
        acme = os.path.join(root, "instances", "acme")
        homes, done = [], threading.Event()
        with store.bind(acme, "acme"):
            add_proto("pay", (1,), "Acme pay")
            link = shares.create("pay", 1, "emails", ["ana@example.com"])
            for i in range(shares.ASKS_DAY):
                shares.send_code(link, f"x{i}@example.com", lambda *a: True)
            got = shares.send_code(link, "ana@example.com", lambda *a: homes.append(store.home()) or done.set() or True)
        self.assertEqual(got, "maybe")
        self.assertTrue(done.wait(5))
        self.assertEqual(homes, [acme])


class OwnerRoute(unittest.TestCase):
    def test_the_routes_are_owner_only(self):
        self.assertEqual(team.RULES["/api/shares"], team.OWNER_ONLY)
        self.assertIn("/api/shares", serve.POST_ROUTES)
        self.assertIsNotNone(team.refusal(team.Who(id="dan", name="Dan", email="dan@example.com", role="member"), "/api/shares"))
        self.assertIsNotNone(team.refusal(team.NOBODY, "/api/shares"))


if __name__ == "__main__":
    unittest.main()
