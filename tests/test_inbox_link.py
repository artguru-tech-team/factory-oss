"""Inbox search and item links (prototype f9): the search rules of template/ui/inbox-find.js (run in node: it has no
page globals) and the server side of /i/<id> and GET /api/inbox/item, which only the owner may read."""
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, config, serve, store, team

FIND_JS = os.path.join(os.path.dirname(__file__), "..", "template", "ui", "inbox-find.js")


def node(expr, arg):
    src = open(FIND_JS, encoding="utf-8").read()
    out = subprocess.run(["node", "-e", f"{src}\nconst arg={json.dumps(arg)};console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


ITEMS = [
    {"id": "d3790", "title": "Old footer", "project": "Site", "proto": "", "st": "done"},
    {"id": "a3702", "title": "Validate the search", "project": "Factory run", "proto": "Inbox search", "st": "wait"},
    {"id": "a3704", "title": "Retry policy for failed nightly syncs", "project": "Onboarding", "proto": "", "st": "snz"},
    {"id": "d3705", "title": "Retry limit for the sync job", "project": "Sync", "proto": "Welcome screen", "st": "sent"},
    {"id": "a1370", "title": "Copy change", "project": "Sync", "proto": "", "st": "wait"},
]


def found(q):
    return [[h["item"]["id"], h["kind"]] for h in node("findItems(arg.items,arg.q)", {"items": ITEMS, "q": q})]


class Find(unittest.TestCase):
    def test_c11_every_form_of_an_id_and_a_pasted_link_finds_the_item_first(self):
        for q in ("a3702", "A3702", "#3702", "3702", " 3702 ", "https://factory.example.com/i/a3702", "https://x/i/A3702?k=1"):
            with self.subTest(q):
                self.assertEqual(found(q)[0], ["a3702", "id"])
        self.assertEqual(found("a3702"), [["a3702", "id"]])  # the letter narrows it

    def test_c12_digits_list_every_id_that_holds_them_waiting_first_then_snoozed_sent_answered(self):
        self.assertEqual([i for i, _ in found("37")], ["a3702", "a1370", "a3704", "d3705", "d3790"])
        self.assertEqual(found("3"), [])  # one bare digit is too wide: nothing, not every item

    def test_c13_prototype_and_project_names_match(self):
        self.assertEqual(found("welcome"), [["d3705", "prototype"]])
        self.assertEqual(found("ONBOARDING"), [["a3704", "project"]])

    def test_c14_titles_in_any_case_and_an_item_once_under_its_strongest_match(self):
        self.assertEqual(found("retry"), [["a3704", "title"], ["d3705", "title"]])
        self.assertEqual(found("sync"), [["a1370", "project"], ["d3705", "project"], ["a3704", "title"]])

    def test_c15_no_match_and_an_empty_query_list_nothing(self):
        self.assertEqual(found("zebra"), [])
        self.assertEqual(found("  "), [])

    def test_the_match_is_highlighted_and_the_rest_escaped(self):
        esc = "s=>s.replace(/</g,'&lt;')"
        self.assertEqual(node(f"findMark('<b> Retry x',arg,{esc})", "retry"), "&lt;b> <mark>Retry</mark> x")
        self.assertEqual(node(f"findMark('a3702',arg,{esc})", "37"), "a<mark>37</mark>02")


class Link(unittest.TestCase):
    """/i/<id> and /api/inbox/item: the owner gets the item, a teammate or a viewer gets nothing of it (c18)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.dict(os.environ, {"FACTORY_HOME": tmp.name}), mock.patch.object(store, "REQUIRE_BOUND", False)):
            p.start()
            self.addCleanup(p.stop)
        store.forget_instances()
        self.addCleanup(store.forget_instances)
        config.set_value("team.people", json.dumps({
            "olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"},
            "sam": {"name": "Sam", "email": "sam@example.com", "role": "member"},
            "vic": {"name": "Vic", "email": "vic@example.com", "role": "viewer"}}), as_json=True)
        store.write("inbox.json", {"seq": 3, "items": [
            {"id": "a2", "project": "p", "kind": "action", "title": "SECRET-TITLE", "short": "SECRET-SHORT", "context": "SECRET-CONTEXT",
             "options": [["a", "Yes"], ["b", "No"]], "reco": "a", "at": "2026-12-01T00:00:00Z"}],
            "resolved": [
                {"id": "d1", "project": "p", "kind": "urgent", "title": "Answered one", "short": "", "options": [["a", "Yes"], ["b", "No"]],
                 "reco": "a", "resolvedAt": "2026-12-02T00:00:00Z", "answer": {"choice": "b", "note": "Not now.", "at": "2026-12-01T10:00:00Z"}},
                {"id": "d3", "project": "p", "kind": "urgent", "title": "Default one", "options": [["a", "Yes"]], "reco": "a",
                 "resolvedAt": "2026-12-03T00:00:00Z", "answer": None},
                {"id": "a4", "project": "p", "kind": "action", "title": "Replaced", "options": [], "reco": None, "superseded": True,
                 "resolvedAt": "2026-12-03T00:00:00Z"},
                {"id": "a5", "project": "p", "kind": "action", "title": "Bundled", "options": [["a", "Yes"]], "reco": "a",
                 "resolvedAt": "2026-12-04T00:00:00Z", "answer": {"note": "bundled into a1", "at": "2026-12-04T00:00:00Z"}}]})
        store.write_text("site/factory.html", "<p>page</p>")
        self.key = store.key()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def req(self, path, email=None):
        """GET as a signed-in person (Access), or from this machine (?k= in path)."""
        h = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"} if email else {}
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {"redirect_request": lambda *a: None}))
        with mock.patch.object(access_jwt, "allowed", return_value=True), mock.patch.object(access_jwt, "is_person", return_value=bool(email)), \
                mock.patch.object(access_jwt, "person_email", return_value=email):
            try:
                with opener.open(urllib.request.Request(self.base + path, headers=h), timeout=5) as r:
                    return r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.headers, e.read()

    def test_c16_the_owner_is_sent_to_the_page_with_the_item_to_open(self):
        code, h, body = self.req("/i/A2", "olive@example.com")
        self.assertEqual((code, h["Location"], body), (302, "/?open=a2#/all/today/waiting", b""))
        code, h, _ = self.req(f"/i/a2?k={self.key}")  # from this machine the key goes along, so the page can call the API
        self.assertEqual((code, h["Location"]), (302, f"/?k={self.key}&open=a2#/all/today/waiting"))

    def test_c18_a_member_or_viewer_gets_a_page_without_the_item(self):
        for email, role in (("sam@example.com", "member"), ("vic@example.com", "viewer")):
            code, h, body = self.req("/i/a2", email)
            self.assertEqual(code, 403, email)
            self.assertIn(b"This link is for the owner", body)
            self.assertIn(f"{email}</b> ({role})".encode(), body)
            self.assertIn("default-src 'none'", h["Content-Security-Policy"])
            for secret in (b"SECRET", b"a2"):
                self.assertNotIn(secret, body)
            code, _, body = self.req("/api/inbox/item?id=a2", email)
            self.assertEqual((code, json.loads(body)["refused"]), (403, "role"))
            self.assertNotIn(b"SECRET", body)
        self.assertEqual(self.req("/i/a2")[0], 401)  # no login and no key: the missing-key page, as every page

    def test_c17_the_item_api_gives_the_owner_the_answer_or_a_404(self):
        code, _, body = self.req("/api/inbox/item?id=d1", "olive@example.com")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["answer"], {"choice": "No", "note": "Not now.", "at": "2026-12-01T10:00:00Z", "by": "you"})
        got = json.loads(self.req(f"/api/inbox/item?id=d3&k={self.key}")[2])
        self.assertEqual((got["state"], got["answer"]["choice"], got["answer"]["by"]), ("answered", "Yes", "default"))
        # closed by the factory (a comms bundle): as the decision log shows it, never as the owner's answer
        got = json.loads(self.req(f"/api/inbox/item?id=a5&k={self.key}")[2])
        self.assertEqual((got["answer"]["choice"], got["answer"]["by"]), ("bundled into a1", "closed"))
        got = json.loads(self.req(f"/api/inbox/item?id=a2&k={self.key}")[2])
        self.assertEqual((got["state"], got["title"]), ("open", "SECRET-TITLE"))
        self.assertNotIn("context", got)  # the page has the open item's context already
        for missing in ("a9", "a4"):  # a superseded item was never decided: it is not a link target
            code, _, body = self.req(f"/api/inbox/item?id={missing}&k={self.key}")
            self.assertEqual((code, json.loads(body)["error"]), (404, f"No inbox item {missing}"))

    def test_a_link_to_an_instance_id_still_names_that_instance(self):
        """With instances, /i/<x> is the instance x when it exists, else a link to item x of instance #1."""
        with mock.patch.object(store, "instances", return_value={"main": {"primary": True}, "a7": {}}), \
                mock.patch.object(store, "primary_id", return_value="main"), \
                mock.patch.object(store, "instance_dir", side_effect=lambda iid, reg=None: store.root()):
            code, h, _ = self.req("/i/a2", "olive@example.com")
            self.assertEqual((code, h["Location"]), (302, "/?open=a2#/all/today/waiting"))
            code, h, _ = self.req("/i/a7", "olive@example.com")
            self.assertEqual((code, h["Location"]), (302, "/i/a7/"))
            # someone with no key and no seat on instance #1 gets the same answer for an id that is an instance and one
            # that is not, so item-shaped paths do not tell which instance ids exist
            for email in (None, "stranger@example.com"):
                for iid in ("a7", "a8"):
                    code, h, _ = self.req(f"/i/{iid}", email)
                    self.assertEqual((code, h["Location"]), (302, f"/i/{iid}/"), (email, iid))


if __name__ == "__main__":
    unittest.main()
