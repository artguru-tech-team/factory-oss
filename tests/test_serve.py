import ast
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import inspect
import io
import json
import os
import shutil
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
import urllib.error
import urllib.request
from unittest import mock
from http.server import ThreadingHTTPServer

from factory import access_jwt, build, cli, comms, config, delegate, levels, notify, relay, release, serve, store, supervisor, t3, team
from tests.test_team import KEY, token, tunnel
from tests.test_instances import tree, write_registry


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
            {"id": "d1", "project": "ds", "kind": "urgent", "title": "T", "options": [["a", "A"], ["b", "B"]]}]})
        store.write_text("site/factory.html", "<p>page</p>")
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    def req(self, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:  # as the page sends it
            headers = {"Content-Type": "application/json", **(headers or {})}
        r = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_gate(self):
        k = "?k=" + self.key
        self.assertEqual(self.req("/" + k), (200, b"<p>page</p>"))
        self.assertEqual(self.req("/")[0], 401)
        self.assertEqual(self.req("/?k=wrong")[0], 401)
        self.assertEqual(self.req("/?k=%C3%A9")[0], 401)
        self.assertEqual(self.req("/api/answers")[0], 403)
        self.assertEqual(self.req("/api/answers?k=")[0], 403)
        self.assertEqual(self.req("/api/answers" + k, {"d1": {"choice": "a"}}, {"Cf-Ray": "x"})[0], 403)
        self.assertEqual(self.req("/nope" + k)[0], 404)

    def test_key_rotate(self):
        old_key = self.key
        self.assertEqual(self.req("/?k=" + old_key)[0], 200)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["key", "rotate"]), 0)
        out_text = out.getvalue().strip()
        self.assertEqual(out_text, "ok: key rotated")

        # old key 401
        self.assertEqual(self.req("/?k=" + old_key)[0], 401)

        # new key 200
        new_key = store.key()
        self.assertNotEqual(new_key, old_key)
        self.assertNotIn(new_key, out_text)
        self.assertEqual(self.req("/?k=" + new_key)[0], 200)

        # file mode 600
        st = os.stat(store.path(".key"))
        self.assertEqual(st.st_mode & 0o777, 0o600)

        # --json returns {"rotated": true}
        out_json = io.StringIO()
        with contextlib.redirect_stdout(out_json):
            self.assertEqual(cli.main(["--json", "key", "rotate"]), 0)
        self.assertEqual(json.loads(out_json.getvalue()), {"rotated": True})

    def test_access_login_replaces_the_key(self):
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True):
            self.assertEqual(self.req("/", headers=tunnel), (200, b"<p>page</p>"))  # no ?k= needed
            self.assertEqual(self.req("/api/answers", {"d1": {"choice": "a"}}, tunnel)[0], 200)
            self.assertEqual(self.req("/")[0], 401)  # from this machine the key is still required
            # a page on another origin cannot save an answer with the owner's Access cookie
            forged = b'{"d1": {"choice": "b"}}'
            self.assertEqual(self.req("/api/answers", headers={**tunnel, "Content-Type": "text/plain"}, raw=forged)[0], 415)
            self.assertEqual(self.req("/api/answers", headers={**tunnel, "Content-Type": "application/json",
                                                                "Sec-Fetch-Site": "same-site"}, raw=forged)[0], 403)
            self.assertEqual(json.loads(self.req("/api/answers", headers=tunnel)[1])["d1"]["choice"], "a")  # not "b"
        with mock.patch.object(access_jwt, "allowed", return_value=False):  # a bad or missing JWT
            self.assertEqual(self.req("/?k=" + self.key, headers=tunnel)[0], 403)

    def test_service_token_may_only_push_machine_agents(self):
        """An Access service token (no email) through the tunnel reaches only the machine push route."""
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt", "Content-Type": "application/json"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            self.assertEqual(self.req("/", headers=tunnel)[0], 403)
            self.assertEqual(self.req("/api/office", headers=tunnel)[0], 403)
            self.assertEqual(self.req("/api/inbox/open", headers=tunnel)[0], 403)
            self.assertEqual(self.req("/api/answers", {"d1": {"choice": "a"}}, tunnel)[0], 403)
            self.assertEqual(self.req("/api/messages", {"thread": "t", "text": "x"}, tunnel)[0], 403)
            # the push route goes on to its own token check (unknown machine: 403 from the handler)
            code, out = self.req("/api/machines/laptop/agents", {"agents": []}, tunnel)
            self.assertEqual((code, json.loads(out)["error"]), (403, "unknown machine or bad token"))

    def test_alerts_with_key_and_service_token(self):
        config.set_value("uptime.project", "ds")
        store.save_project({"id": "ds", "product": "acme", "name": "DS", "kind": "build",
                            "phases": [{"name": "Run", "total": 1, "merged": 0}]})
        payload = {
            "heartbeat": {"status": 0, "msg": "502 Bad Gateway", "time": "2026-11-30 12:00:00", "ping": None},
            "monitor": {"id": 5, "name": "Acme Web", "url": "https://acme.example.com"},
            "msg": "[Acme Web] 502 Bad Gateway",
        }
        # Local request requires ?k=
        self.assertEqual(self.req("/api/alerts", payload)[0], 403)
        code, out = self.req("/api/alerts?k=" + self.key, payload)
        self.assertEqual(code, 200)
        res = json.loads(out)
        self.assertTrue(res["ok"])
        item_id = res["item"]
        self.assertTrue(any(it["id"] == item_id and it.get("uptime") == 5 for it in store.inbox()["items"]))

        # Service token through tunnel is allowed on POST /api/alerts, refused on other POST routes
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt", "Content-Type": "application/json"}
        up_payload = {
            "heartbeat": {"status": 1, "msg": "200 OK", "time": "2026-11-30 12:05:00", "ping": 40},
            "monitor": {"id": 5, "name": "Acme Web", "url": "https://acme.example.com"},
            "msg": "[Acme Web] 200 OK",
        }
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            self.assertEqual(self.req("/api/answers", {"d1": {"choice": "a"}}, tunnel)[0], 403)
            code2, out2 = self.req("/api/alerts", up_payload, tunnel)
            self.assertEqual(code2, 200)
            self.assertEqual(json.loads(out2)["item"], item_id)
        self.assertFalse(any(it["id"] == item_id for it in store.inbox()["items"]))

    def test_is_person_needs_an_email_claim(self):
        config.set_value("access.aud", "aud-1")
        with mock.patch.object(access_jwt, "claims", return_value={"email": "owner@example.com", "aud": ["aud-1"]}):
            self.assertTrue(access_jwt.is_person({}))
        with mock.patch.object(access_jwt, "claims", return_value={"common_name": "abc.access"}):
            self.assertFalse(access_jwt.is_person({}))
        with mock.patch.object(access_jwt, "claims", return_value=None):
            self.assertFalse(access_jwt.is_person({}))

    def test_csp_allows_only_the_page_script(self):
        store.write_text("site/factory.html", "<script>run()</script><p>page</p>")
        with urllib.request.urlopen(self.base + "/?k=" + self.key, timeout=5) as r:
            policy = r.headers["Content-Security-Policy"]
        want = base64.b64encode(hashlib.sha256(b"run()").digest()).decode()
        self.assertIn(f"script-src 'sha256-{want}';", policy)
        self.assertIn("connect-src 'self'", policy)
        with self.assertRaises(urllib.error.HTTPError) as cm:  # the missing-key page is HTML too
            urllib.request.urlopen(self.base + "/", timeout=5)
        cm.exception.close()
        self.assertIn("script-src 'none';", cm.exception.headers["Content-Security-Policy"])
        # the real template has exactly one inline script, the one the hash covers
        with open(os.path.join(os.path.dirname(__file__), "..", "template", "factory.html"), "rb") as f:
            self.assertEqual(serve.csp(f.read()).count("'sha256-"), 1)

    def test_answers(self):
        k = "?k=" + self.key
        for body, code in (({"d1": {"choice": ["a"]}}, 400), ({"d1": {"choice": "z"}}, 400), ([1], 400),
                           ({"zz": {"choice": "a"}}, 404), ({"d1": {"choice": "a", "note": 5}}, 400)):
            self.assertEqual(self.req("/api/answers" + k, body)[0], code, body)
        self.assertEqual(self.req("/api/answers" + k, raw=b"[" * 50000)[0], 400)
        code, out = self.req("/api/answers" + k, {"d1": {"choice": "b", "note": "go"}})
        self.assertEqual((code, json.loads(out)["d1"]["choice"]), (200, "b"))
        self.assertEqual(json.loads(self.req("/api/answers" + k)[1])["d1"]["note"], "go")

    def test_scan_option_c_requires_note(self):
        from factory import chatscan, relay
        k = "?k=" + self.key
        store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
            {"id": "a1", "project": "ds", "kind": "action", "title": "Q", "from": "scan",
             "thread": "t-scan", "options": chatscan.OPTIONS}]})
        for blank in ("", "   \n  "):
            code, out = self.req("/api/answers" + k, {"a1": {"choice": "c", "note": blank}})
            self.assertEqual(code, 400)
            self.assertEqual(json.loads(out)["error"], "Write your answer in the note first, or pick another option")
        self.assertEqual(store.read("answers.json", {}), {})

        with mock.patch("factory.relay.trigger_delivery_async"):
            code, out = self.req("/api/answers" + k, {"a1": {"choice": "c", "note": "Deploy staging first"}})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(out)["a1"]["choice"], "c")
        self.assertIn("Deploy staging first", relay.load_outbox()[-1]["text"])

    def test_corrupt_state_answers_500(self):
        with open(store.path("answers.json"), "w") as f:
            f.write("{")
        code, out = self.req("/api/answers?k=" + self.key)
        self.assertEqual(code, 500)
        self.assertIn("not valid JSON", json.loads(out)["error"])

    def test_corrupt_relay_json_still_saves_answers_200(self):
        k = "?k=" + self.key
        store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
            {"id": "d1", "project": "ds", "kind": "urgent", "title": "T", "options": [["a", "A"], ["b", "B"]], "thread": "t-123"}]})
        store.write_text("relay.json", "{corrupt-relay-json")
        code, out = self.req("/api/answers" + k, {"d1": {"choice": "a", "note": "ok"}})
        self.assertEqual(code, 200)
        ans = store.read("answers.json", {})
        self.assertEqual(ans.get("d1", {}).get("choice"), "a")

    def test_inbox_open_content_and_gating(self):
        k = "?k=" + self.key
        # gating: local requires key
        self.assertEqual(self.req("/api/inbox/open")[0], 403)
        self.assertEqual(self.req("/api/inbox/open?k=")[0], 403)
        self.assertEqual(self.req("/api/inbox/open?k=wrong")[0], 403)
        # gating: tunnelled without JWT returns 403
        self.assertEqual(self.req("/api/inbox/open", headers={"Cf-Ray": "x"})[0], 403)
        self.assertEqual(self.req("/api/inbox/open" + k, headers={"Cf-Ray": "x"})[0], 403)
        # gating: tunnelled with valid JWT returns 200 without key
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True):
            code, out = self.req("/api/inbox/open", headers=tunnel)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(out), {"open": ["d1"], "closed": {}, "snooze": {}})
        # local with key returns 200 and open list
        code, out = self.req("/api/inbox/open" + k)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(out), {"open": ["d1"], "closed": {}, "snooze": {}})

        # update items in inbox.json
        store.write("inbox.json", {"seq": 2, "resolved": [], "items": [
            {"id": "d1", "project": "ds", "kind": "urgent", "title": "T1", "options": [["a", "A"]]},
            {"id": "d2", "project": "ds", "kind": "action", "title": "T2", "options": [["done", "Done"]]},
        ]})
        code, out = self.req("/api/inbox/open" + k)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(out), {"open": ["d1", "d2"], "closed": {}, "snooze": {}})

        # resolve all items
        store.write("inbox.json", {"seq": 2, "resolved": [{"id": "d1"}, {"id": "d2"}], "items": []})
        code, out = self.req("/api/inbox/open" + k)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(out), {"open": [], "closed": {}, "snooze": {}})

    def test_answers_409_on_resolved_item_and_message_wording(self):
        k = "?k=" + self.key
        # Case 1: item resolved after being answered by the owner
        store.write("inbox.json", {
            "seq": 1,
            "items": [],
            "resolved": [{
                "id": "d1",
                "project": "ds",
                "kind": "urgent",
                "title": "T",
                "options": [["a", "A"], ["b", "B"]],
                "resolvedAt": "2026-10-29T14:35:00Z",
                "answer": {"choice": "a", "note": "fine", "at": "2026-10-29T14:30:00Z"},
            }],
        })
        store.write("answers.json", {"d1": {"choice": "a", "note": "fine", "at": "2026-10-29T14:30:00Z"}})

        code, out = self.req("/api/answers" + k, {"d1": {"choice": "b", "note": "re-answering"}})
        self.assertEqual(code, 409)
        b1 = json.loads(out)
        self.assertEqual(b1, {
            "error": "already handled",
            "id": "d1",
            "answeredAt": "2026-10-29T14:30:00Z",
            "resolvedAt": "2026-10-29T14:35:00Z",
        })

        # Case 2: item resolved without any answer from the owner
        store.write("inbox.json", {
            "seq": 2,
            "items": [],
            "resolved": [{
                "id": "d2",
                "project": "ds",
                "kind": "action",
                "title": "T2",
                "options": [["done", "Done"], ["blocked", "Blocked"]],
                "resolvedAt": "2026-10-29T15:20:00Z",
            }],
        })
        store.write("answers.json", {})

        code, out = self.req("/api/answers" + k, {"d2": {"choice": "done"}})
        self.assertEqual(code, 409)
        b2 = json.loads(out)
        self.assertEqual(b2, {
            "error": "already handled",
            "id": "d2",
            "answeredAt": None,
            "resolvedAt": "2026-10-29T15:20:00Z",
        })

    def test_inbox_open_closed_items_in_last_24h(self):
        k = "?k=" + self.key
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(hours=2)).isoformat(timespec="seconds").replace("+00:00", "Z")
        old = (now - timedelta(hours=26)).isoformat(timespec="seconds").replace("+00:00", "Z")
        store.write("answers.json", {"d_recent": {"choice": "a", "note": "ok", "at": recent}})
        store.write("inbox.json", {
            "seq": 3,
            "items": [{"id": "d_open", "options": [["a", "A"]]}],
            "resolved": [
                {"id": "d_recent", "title": "Secret Title", "resolvedAt": recent},
                {"id": "d_old", "title": "Old Title", "resolvedAt": old},
                {"title": "No ID"},  # must not 500
            ],
        })
        code, out = self.req("/api/inbox/open" + k)
        self.assertEqual(code, 200)
        body = json.loads(out)
        self.assertEqual(body["open"], ["d_open"])
        self.assertIn("d_recent", body["closed"])
        self.assertNotIn("d_old", body["closed"])
        self.assertEqual(body["closed"]["d_recent"], {
            "resolvedAt": recent,
            "answeredAt": recent,
        })

    def test_save_with_one_open_and_one_resolved_returns_409_atomically(self):
        k = "?k=" + self.key
        initial_answers = {"existing": {"choice": "x", "note": "prev", "at": "2026-10-29T10:00:00Z"}}
        store.write("answers.json", initial_answers)
        store.write("inbox.json", {
            "seq": 1,
            "items": [{
                "id": "open1",
                "project": "p1",
                "kind": "urgent",
                "title": "Open Item",
                "options": [["a", "A"], ["b", "B"]],
                "thread": {"threadId": "th-123"},
            }],
            "resolved": [{
                "id": "res1",
                "project": "p1",
                "kind": "action",
                "title": "Resolved Item",
                "options": [["a", "A"]],
                "resolvedAt": "2026-10-29T14:35:00Z",
            }],
        })
        with mock.patch("factory.relay.enqueue") as mock_enqueue, \
             mock.patch("factory.relay.trigger_delivery_async") as mock_trigger:
            code, out = self.req("/api/answers" + k, {
                "open1": {"choice": "a", "note": "my note"},
                "res1": {"choice": "a"},
            })
            self.assertEqual(code, 409)
            body = json.loads(out)
            self.assertEqual(body.get("error"), "already handled")
            self.assertEqual(body.get("id"), "res1")
            self.assertEqual(store.read("answers.json", {}), initial_answers)
            mock_enqueue.assert_not_called()
            mock_trigger.assert_not_called()

    def test_save_answers_skips_resolved_entry_without_id(self):
        k = "?k=" + self.key
        store.write("inbox.json", {
            "seq": 1,
            "items": [{"id": "open1", "options": [["a", "A"]], "kind": "action", "title": "T", "project": "p"}],
            "resolved": [{"resolvedAt": "2026-10-29T14:35:00Z"}, {"id": None}],
        })
        code, out = self.req("/api/answers" + k, {"open1": {"choice": "a"}})
        self.assertEqual(code, 200)

    def test_queue_endpoints(self):
        k = "?k=" + self.key
        # Unauthenticated GET
        self.assertEqual(self.req("/api/queue")[0], 403)
        # Unauthenticated POST
        self.assertEqual(self.req("/api/queue", {"repo_pr": "o/r#1", "action": "ok"})[0], 403)

        # Initialize release.json with a product
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["release", "product", "add", "c2e", "--repo", "o/r", "--flow", "pr", "--project", "c2e"])
        rel_data = release.release()
        rel_data["queue"] = {
            "at": "2026-11-10T08:00:00Z",
            "products": {
                "c2e": {"prs": [], "train": {}, "pipe": {"open": 0, "dev": [], "rel": [], "prod": None, "health": None}, "error": None}
            }
        }
        release.save_release(rel_data)

        # Authenticated GET /api/queue
        code, out = self.req("/api/queue" + k)
        self.assertEqual(code, 200)
        body = json.loads(out)
        self.assertEqual(body["at"], "2026-11-10T08:00:00Z")
        self.assertIn("c2e", body["products"])
        # products config names, flows and modes
        self.assertIn("c2e", body["product_configs"])
        self.assertEqual(body["product_configs"]["c2e"]["flow"], "pr")
        self.assertEqual(body["product_configs"]["c2e"]["mode"], "shadow")
        self.assertEqual(body["product_configs"]["c2e"]["repo"], "o/r")
        # no display fields set: name falls back to the title-cased id, short to the id
        self.assertEqual((body["product_configs"]["c2e"]["name"], body["product_configs"]["c2e"]["short"]), ("C2E", "c2e"))

        # POST /api/queue: invalid body
        code, out = self.req("/api/queue" + k, "not a dict")
        self.assertEqual(code, 400)
        code, out = self.req("/api/queue" + k, {"repo_pr": "o/r#1"})
        self.assertEqual(code, 400)

        # POST /api/queue: FactoryError on invalid repo_pr format -> 400
        code, out = self.req("/api/queue" + k, {"repo_pr": "bad", "action": "ok"})
        self.assertEqual(code, 400)
        self.assertIn("invalid repo#n format", json.loads(out)["error"])

        # POST /api/queue: FactoryError on unknown repo -> 400
        code, out = self.req("/api/queue" + k, {"repo_pr": "unknown/repo#1", "action": "ok"})
        self.assertEqual(code, 400)
        self.assertIn("does not belong to any configured product", json.loads(out)["error"])

        # POST /api/queue: FactoryError on unknown action -> 400
        code, out = self.req("/api/queue" + k, {"repo_pr": "o/r#1", "action": "fly_to_moon"})
        self.assertEqual(code, 400)
        self.assertIn("unknown action", json.loads(out)["error"])

        # POST /api/queue: valid action -> 200 and calls record_queue_action
        code, out = self.req("/api/queue" + k, {"repo_pr": "o/r#1", "action": "hold"})
        self.assertEqual(code, 200)
        res = json.loads(out)
        self.assertEqual(res["repo_pr"], "o/r#1")
        self.assertEqual(res["action"], "hold")
        self.assertIn("hold", res["flags"])

    def test_release_api(self):
        k = "?k=" + self.key
        self.assertEqual(self.req("/api/release")[0], 403)
        self.assertEqual(self.req("/api/release", {"action": "pause", "product": "*"})[0], 403)

        # no products: an empty, valid answer
        code, out = self.req("/api/release" + k)
        self.assertEqual((code, json.loads(out)), (200, {"paused": False, "products": {}, "journal": []}))

        with contextlib.redirect_stdout(io.StringIO()):
            for name in ("web", "app"):
                cli.main(["release", "product", "add", name, "--repo", "o/" + name, "--flow", "pr", "--project", name])
        now = datetime.now(timezone.utc)
        iso = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        today = now.astimezone(release.TUNIS).strftime("%Y-%m-%d")
        rel = release.release()
        rel["verdicts"][today] = {
            "web": {"verdict": "ship-all", "ship": [7], "held": [], "reasons": ["1 PR, all green"], "at": iso(now)},
            "app": {"verdict": "wait", "ship": [], "held": [], "reasons": ["could not read: GitHub API 502"], "at": iso(now)},
        }
        rel["holds"]["web"] = {"since": iso(now - timedelta(hours=6)), "issue": "bad deploy"}
        release.save_release(rel)

        body = json.loads(self.req("/api/release" + k)[1])
        web, app = body["products"]["web"], body["products"]["app"]
        self.assertEqual((web["verdict"]["verdict"], web["verdict"]["ship"], web["mode"], web["paused"]), ("ship-all", [7], "shadow", False))
        self.assertTrue(17.5 < web["hold"]["remaining_hours"] <= 18)
        self.assertIsNone(web["error"])
        self.assertEqual(app["error"], "could not read: GitHub API 502")
        self.assertIsNone(app["hold"])

        # input validation: 400
        for bad in ("not a dict", {"product": "web"}, {"action": "fly", "product": "web"}, {"action": "pause"},
                    {"action": "pause", "product": 3}, {"action": "pause", "product": "nope"}, {"action": "unhold", "product": "*"}):
            self.assertEqual(self.req("/api/release" + k, bad)[0], 400, bad)

        # pause / resume one product, then all; the answer is the fresh state
        code, out = self.req("/api/release" + k, {"action": "pause", "product": "web"})
        self.assertEqual((code, json.loads(out)["products"]["web"]["paused"]), (200, True))
        self.assertEqual(release.release()["paused"], {"web": True})
        code, out = self.req("/api/release" + k, {"action": "pause", "product": "*"})
        self.assertTrue(json.loads(out)["paused"])
        code, out = self.req("/api/release" + k, {"action": "resume", "product": "*"})
        self.assertFalse(json.loads(out)["paused"])
        self.assertTrue(json.loads(out)["products"]["web"]["paused"], "Resume all keeps a product's own pause")
        self.req("/api/release" + k, {"action": "resume", "product": "web"})
        self.assertEqual(release.release()["paused"], {})

        # unhold: refused under 24h with the CLI's reason, accepted after
        code, out = self.req("/api/release" + k, {"action": "unhold", "product": "web"})
        self.assertEqual(code, 400)
        self.assertIn("under 24h old", json.loads(out)["error"])
        rel = release.release()
        rel["holds"]["web"]["since"] = iso(now - timedelta(hours=25))
        release.save_release(rel)
        code, out = self.req("/api/release" + k, {"action": "unhold", "product": "web"})
        self.assertEqual((code, json.loads(out)["products"]["web"]["hold"]), (200, None))
        self.assertEqual(release.release()["holds"], {})

        # a hold with a non-string since, and an almost-expired hold (round up, never enable Unhold early)
        rel = release.release()
        rel["holds"]["web"] = {"since": iso(now - timedelta(hours=23, minutes=58)), "issue": "x"}
        release.save_release(rel)
        code, out = self.req("/api/release" + k)
        self.assertEqual(code, 200)
        self.assertGreater(json.loads(out)["products"]["web"]["hold"]["remaining_hours"], 0)
        rel["holds"]["web"]["since"] = 12345
        release.save_release(rel)
        self.assertEqual(self.req("/api/release" + k)[0], 200)
        self.assertIn("journal", json.loads(self.req("/api/release" + k)[1]))

        # in flight and last event come from release events only: queue noise never hides "shipped" or "rollback-failed"
        rel = release.release()
        rel["holds"] = {}
        ev = lambda e, h: {"at": iso(now - timedelta(hours=h)), "product": "web", "event": e}
        rel["journal"] = [ev("started", 9), ev("shipped", 8)] + [ev("queue-merged", 7 - i * 0.1) for i in range(6)]
        release.save_release(rel)
        web = json.loads(self.req("/api/release" + k)[1])["products"]["web"]
        self.assertIsNone(web["inFlightSince"])
        self.assertEqual([e["event"] for e in web["journal"]], ["started", "shipped"])
        rel["journal"] += [ev("started", 3), ev("rollback-failed", 2)] + [ev("queue-closed", 1)] * 3
        release.save_release(rel)
        out = json.loads(self.req("/api/release" + k)[1])
        self.assertEqual(out["products"]["web"]["lastEvent"], "rollback-failed")
        self.assertFalse(any(e["event"].startswith("queue-") for e in out["journal"]))
        rel["journal"] += [ev("started", 0.5), ev("held", 0.4)]
        release.save_release(rel)
        self.assertIsNotNone(json.loads(self.req("/api/release" + k)[1])["products"]["web"]["inFlightSince"], "held after started is still in flight")

    def test_supervisor_api(self):
        k = "?k=" + self.key
        # Auth & CSRF / Content-Type gates
        self.assertEqual(self.req("/api/supervisor")[0], 403)
        self.assertEqual(self.req("/api/supervisor", {"live": True})[0], 403)
        self.assertEqual(self.req("/api/supervisor" + k, {"live": True}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("/api/supervisor" + k, raw=b'{"live":true}', headers={"Content-Type": "text/plain"})[0], 415)

        # GET returns valid supervisor data (dead when never run, configuredLive False)
        code, out = self.req("/api/supervisor" + k)
        body = json.loads(out)
        self.assertEqual((code, body["status"], body["configuredLive"], body["findings"]), (200, "dead", False, []))

        # Input validation: 400
        for bad in ("not a dict", {}, {"live": "true"}, {"live": 1}, {"live": None}):
            self.assertEqual(self.req("/api/supervisor" + k, bad)[0], 400, bad)

        # Seed a supervisor run in dry-run mode, then toggle live on and off via POST /api/supervisor
        now = datetime.now(timezone.utc)
        iso = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        store.write(supervisor.REL, {"last_run": iso(now - timedelta(minutes=5)), "live": False, "findings": {}})

        code, out = self.req("/api/supervisor" + k, {"live": True})
        body = json.loads(out)
        self.assertEqual((code, body["configuredLive"], supervisor.is_live()), (200, True, True))
        self.assertEqual(config.get("supervisor.live"), True)
        self.assertEqual(json.loads(self.req("/api/supervisor" + k)[1])["configuredLive"], True)

        code, out = self.req("/api/supervisor" + k, {"live": False})
        body = json.loads(out)
        self.assertEqual((code, body["configuredLive"], supervisor.is_live()), (200, False, False))
        self.assertEqual(config.get("supervisor.live"), False)

    def test_levels_api(self):
        k = "?k=" + self.key
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["product", "set", "web", "--name", "Web", "--repo", "acme/web"]), 0)
        body = {"action": "set", "id": "open-pr", "level": "ask"}
        self.assertEqual(self.req("/api/levels", body)[0], 403)
        self.assertEqual(self.req("/api/levels" + k, body, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("/api/levels" + k, raw=b"{}", headers={"Content-Type": "text/plain"})[0], 415)
        for bad in ("not a dict", {}, {"action": "fly"}, {"action": "set", "id": "nope", "level": "ask"},
                    {"action": "set", "id": "open-pr"}, {"action": "set", "id": "open-pr", "level": "always"},
                    {**body, "product": "nope"}, {**body, "project": 3}, {**body, "product": 0},
                    {"action": "reset-all"}, {"action": "caps"}, {"action": "caps", "cap": "5"}, {"action": "caps", "busy": 31}):
            self.assertEqual(self.req("/api/levels" + k, bad)[0], 400, bad)
        self.assertNotIn("levels", config.load(), "a refused request writes nothing")

        # a locked action is refused whatever the verb or scope
        for bad in ({"action": "set", "id": "merge-pr", "level": "allowed"}, {"action": "set", "id": "deploy-prod", "level": "ask"},
                    {"action": "set", "id": "spend-money", "level": "off", "product": "web"}, {"action": "reset", "id": "merge-pr"}):
            code, out = self.req("/api/levels" + k, bad)
            self.assertEqual(code, 400, bad)
            self.assertIn("Locked", json.loads(out)["error"])
        self.assertEqual(levels.level("merge-pr"), "ask")

        # GET is the same block, fresh, behind the same key
        self.assertEqual(self.req("/api/levels")[0], 403)
        code, out = self.req("/api/levels" + k)
        self.assertEqual((code, len(json.loads(out)["actions"])), (200, 20))

        # global set, product override, reset; the answer is the fresh levels block
        code, out = self.req("/api/levels" + k, body)
        self.assertEqual((code, json.loads(out)["levels"]["global"]["open-pr"]), (200, "ask"))
        code, out = self.req("/api/levels" + k, {"action": "set", "id": "open-pr", "level": "off", "product": "web"})
        self.assertEqual((code, json.loads(out)["levels"]["resolved"]["products"]["web"]["open-pr"]["source"]), (200, "product"))
        self.assertEqual((levels.level("open-pr"), levels.level("open-pr", product="web")), ("ask", "off"))
        code, out = self.req("/api/levels" + k, {"action": "reset", "id": "open-pr", "product": "web"})
        self.assertEqual((code, json.loads(out)["levels"]["overrides"]["products"]), (200, {}))
        self.assertEqual(levels.level("open-pr", product="web"), "ask")
        self.req("/api/levels" + k, {"action": "set", "id": "open-pr", "level": "off", "product": "web"})
        self.req("/api/levels" + k, {"action": "set", "id": "mark-keep", "level": "off", "product": "web"})
        code, out = self.req("/api/levels" + k, {"action": "reset-all", "product": "web"})
        self.assertEqual((code, json.loads(out)["levels"]["overrides"]["products"]), (200, {}))

        # the PM caps, one or both
        code, out = self.req("/api/levels" + k, {"action": "caps", "cap": 5})
        self.assertEqual((code, json.loads(out)["levels"]["pm"]["cap"]), (200, 5))
        code, out = self.req("/api/levels" + k, {"action": "caps", "busy": 2})
        self.assertEqual((json.loads(out)["levels"]["pm"]["cap"], json.loads(out)["levels"]["pm"]["busy"]), (5, 2))

    def test_the_page_loosens_a_level_at_every_scope_and_the_cli_cannot(self):
        k = "?k=" + self.key
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["product", "set", "web", "--name", "Web", "--repo", "acme/web"]), 0)
            self.assertEqual(cli.main(["project", "add", "p1", "--product", "web", "--kind", "build", "--name", "One"]), 0)
        err = io.StringIO()

        def cli_set(*argv):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                return cli.main(["levels", "set", "send-agent", *argv])

        def page(body):
            code, out = self.req("/api/levels" + k, {"action": "set", "id": "send-agent", **body})
            return code, json.loads(out)

        for scope in ({}, {"product": "web"}, {"project": "p1"}):
            flag = [f"--{n}={v}" for n, v in scope.items()]
            self.assertEqual(cli_set("off", *flag), 0, scope)  # tightening is the CLI's
            self.assertEqual(page({"level": "allowed", **scope})[0], 200, scope)  # loosening is the page's
            self.assertEqual(levels.level("send-agent", **scope), "allowed", scope)
            err.truncate(0), err.seek(0)
            self.assertEqual(cli_set("off", *flag), 0, scope)
            self.assertEqual(cli_set("allowed", *flag), 1, "the CLI cannot loosen it back")
            self.assertIn("loosens", err.getvalue())
            self.assertEqual(levels.level("send-agent", **scope), "off", scope)
            self.assertEqual(page({"level": "allowed", **scope})[0], 200, scope)
        # resetting an override and raising the PM cap are loosening too: the page does it, the CLI does not
        self.assertEqual(page({"level": "off", "product": "web"})[0], 200)
        code, out = self.req("/api/levels" + k, {"action": "reset", "id": "send-agent", "product": "web"})
        self.assertEqual((code, levels.resolve("send-agent", product="web")["source"]), (200, "global"))
        self.assertEqual(self.req("/api/levels" + k, {"action": "caps", "cap": 30})[0], 200)
        self.assertEqual(self.req("/api/levels" + k, {"action": "caps", "cap": 12, "busy": 4})[0], 200)
        # a locked action stays refused at every scope
        for scope in ({}, {"product": "web"}, {"project": "p1"}):
            code, out = self.req("/api/levels" + k, {"action": "set", "id": "merge-pr", "level": "allowed", **scope})
            self.assertEqual(code, 400, scope)
            self.assertEqual(levels.level("merge-pr", **scope), "ask")
        for locked_act in ("dismiss-upgrade", "ack-downgrade"):
            code, out = self.req("/api/levels" + k, {"action": locked_act, "id": "merge-pr"})
            self.assertEqual(code, 400)
            self.assertIn("Locked", json.loads(out)["error"])

        # dismiss-upgrade and ack-downgrade work for unlocked actions and return fresh earned data
        code, out = self.req("/api/levels" + k, {"action": "dismiss-upgrade", "id": "rollback-release"})
        self.assertEqual(code, 200)
        self.assertIn("earned", json.loads(out)["levels"])
        code, out = self.req("/api/levels" + k, {"action": "ack-downgrade", "id": "rollback-release"})
        self.assertEqual(code, 200)
        self.assertIn("earned", json.loads(out)["levels"])

    def test_comms_api(self):
        k = "?k=" + self.key
        with store.lock():
            r = release.release()
            r["products"]["app"] = {
                "repo": "acme/app", "flow": "pr", "base": "develop", "head": "main",
                "thread": "t-app", "red_paths": [], "project": "app", "mode": "live", "checks": [],
            }
            r["products"]["web"] = {
                "repo": "acme/web", "flow": "release-branch", "base": "develop", "head": "main",
                "thread": "t-web", "red_paths": [], "project": "web", "mode": "live", "checks": [],
            }
            r["products"]["app"].update(display_name="App", color="#17C964", short="ap", flow_label="develop → main",
                                        comms={"langs": ["en", "fr"], "audiences": ["creators"], "internal_scopes": []})
            r["products"]["web"].update(display_name="Web", color="#4670CF",
                                        comms={"langs": ["fr", "en"], "audiences": ["creators"], "internal_scopes": []})
            release.save_release(r)

            c_data = comms.comms()
            c_data["changelogs"]["app@2026-11-10T08:00:00Z"] = {
                "product": "app",
                "at": "2026-11-10T08:00:00Z",
                "label": "2026-11-10",
                "items": [{"n": 1, "title": "feat: test", "group": "new"}],
            }
            c_data["jobs"]["f-app-1"] = {
                "id": "f-app-1",
                "product": "app",
                "kind": "feature",
                "status": "ready",
                "updated": "2026-11-10T08:30:00Z",
            }
            comms.save_comms(c_data)

        # GET /api/comms: returns shape with products
        code, out = self.req("/api/comms" + k)
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(list(data.keys()), ["products"])
        self.assertNotIn("app", data)
        products = data["products"]
        self.assertIn("app", products)
        self.assertIn("web", products)
        # store is not configured in release.json products yet, so excluded
        self.assertNotIn("store", products)

        app_prod = products["app"]
        self.assertEqual((app_prod["name"], app_prod["color"]), ("App", "#17C964"))
        self.assertEqual(list(products), ["app", "web"])
        self.assertEqual(len(app_prod["changelogs"]), 1)
        self.assertEqual(app_prod["changelogs"][0]["label"], "2026-11-10")
        self.assertEqual(len(app_prod["jobs"]), 1)
        self.assertEqual(app_prod["jobs"][0]["status"], "ready")
        self.assertIn("rules", app_prod)
        rules = app_prod["rules"]
        self.assertIn("internal_list", rules)
        self.assertIn("big_definition", rules)
        self.assertEqual(rules["friday_timing"], "Friday 10:00 Tunis")
        self.assertEqual(rules["language_order"], ["en", "fr"])

        # Per-product error resilience: error in due() for one product does not break others
        orig_due = comms.due
        def mock_due(prod, now=None, **kwargs):
            if prod == "web":
                raise store.FactoryError("simulated due failure for web")
            return orig_due(prod, now=now, **kwargs)

        with mock.patch.object(comms, "due", side_effect=mock_due):
            code, out = self.req("/api/comms" + k)
            self.assertEqual(code, 200)
            data2 = json.loads(out)
            self.assertIn("error", data2["products"]["web"])
            self.assertIn("simulated due failure", data2["products"]["web"]["error"])
            self.assertNotIn("error", data2["products"]["app"])

        # Read-only: POST is refused (404)
        code, _ = self.req("/api/comms" + k, {"anything": True})
        self.assertEqual(code, 404)

    def test_effort_api(self):
        k = "?k=" + self.key
        # GET default
        code, out = self.req("/api/effort" + k)
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["pool"], 12)
        self.assertIsNone(data["warning"])

        # POST valid
        code, out = self.req("/api/effort" + k, {"pool": 16})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["pool"], 16)
        self.assertIsNone(data["warning"])

        # POST valid with warning
        code, out = self.req("/api/effort" + k, {"pool": 22})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["pool"], 22)
        self.assertIn("Above 18 agents", data["warning"])

        # POST invalid
        code, out = self.req("/api/effort" + k, {"pool": 40})
        self.assertEqual(code, 400)
        self.assertIn("cannot exceed 30 agents", json.loads(out)["error"])

        code, out = self.req("/api/effort" + k, {"other": 12})
        self.assertEqual(code, 400)
        self.assertIn("pool field is required", json.loads(out)["error"])

        # POST level for single project
        code, out = self.req("/api/effort" + k, {"project": "my-proj", "level": 3})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["levels"]["my-proj"], 3)

        # POST batch levels
        code, out = self.req("/api/effort" + k, {"levels": {"my-proj": 2, "other-proj": 0}})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["levels"]["my-proj"], 2)
        self.assertEqual(data["levels"]["other-proj"], 0)

        # POST invalid level
        code, out = self.req("/api/effort" + k, {"project": "my-proj", "level": 10})
        self.assertEqual(code, 400)
        self.assertIn("level must be an integer between 0 and 5", json.loads(out)["error"])

        # POST reviewer assignment
        code, out = self.req("/api/effort" + k, {"project": "my-proj", "reviewer": "alex"})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["reviewer_assignments"]["my-proj"], "alex")

        # POST add reviewer action
        code, out = self.req("/api/effort" + k, {"action": "add_reviewer", "name": "Sam", "rate": 5})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertTrue(any(r["name"] == "Sam" for r in data["reviewers"]))

        # GET /api/effort?dates=1
        code, out = self.req("/api/effort" + k + "&dates=1")
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertIn("dates", data)

        # POST recalculate_dates
        code, out = self.req("/api/effort" + k, {"action": "recalculate_dates"})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertIn("dates", data)

        # GET /api/effort?split=1
        code, out = self.req("/api/effort" + k + "&split=1")
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertIn("projects", data)
        self.assertIn("pool", data)

        # POST action split
        code, out = self.req("/api/effort" + k, {"action": "split"})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertIn("projects", data)

        # POST action reviewer_workload
        code, out = self.req("/api/effort" + k, {"action": "reviewer_workload"})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertIn("workloads", data)
        self.assertIn("note", data)

        # POST pool returns applied message
        code, out = self.req("/api/effort" + k, {"pool": 14})
        self.assertEqual(code, 200)
        data = json.loads(out)
        self.assertEqual(data["pool"], 14)
        self.assertIn("Applied. Dispatch and reviewer assignments use the new split from the next nudge.", data.get("message", ""))

    def test_save_assign_paused_project(self):
        from factory import effort, serve
        # Create a test project
        p_dir = os.path.join(self.tmp.name, "products", "myprod", "projects")
        os.makedirs(p_dir, exist_ok=True)
        store.write(store.project_rel("myprod", "proj-assign"), {
            "id": "proj-assign",
            "name": "Assign Test Project",
            "product": "myprod",
            "kind": "build",
            "total": 10,
            "merged": 2,
            "phases": [{"name": "Ph 1", "total": 10, "merged": 2, "due": "2028-09-01"}],
        })

        # Paused project
        effort.set_level("proj-assign", 0, check_project=False)

        # Assign new agent without force fails with 409
        status, body = serve.save_assign({
            "project": "proj-assign",
            "mode": "new",
            "provider": "antigravity",
            "brief": "Do the work",
        })
        self.assertEqual(status, 409)
        self.assertTrue(body.get("paused"))
        self.assertIn("paused in the effort dial", body.get("error", ""))


class ControlServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.cache = os.path.join(self.tmp.name, "caches")
        os.makedirs(self.cache, exist_ok=True)
        now = datetime.now(timezone.utc)
        with open(os.path.join(self.cache, "w1.json"), "w", encoding="utf-8") as f:
            json.dump({
                "instanceId": "w1", "displayName": "Worker-1", "driver": "antigravity", "enabled": True,
                "usageLimits": {"checkedAt": store.iso(now - timedelta(minutes=5)),
                                "windows": [{"label": "Gemini 3.8 Flash", "usedPercent": 10}]},
            }, f)
        with open(os.path.join(self.cache, "w-out.json"), "w", encoding="utf-8") as f:
            json.dump({
                "instanceId": "w-out", "displayName": "Worker-Out", "driver": "antigravity", "enabled": True,
                "usageLimits": {"checkedAt": store.iso(now - timedelta(minutes=5)),
                                "windows": [{"label": "Gemini 3.8 Flash", "usedPercent": 100}]},
            }, f)
        self.env = mock.patch.dict(os.environ, {"FACTORY_T3_CACHE_DIR": self.cache})
        self.env.start()
        store.write("products.json", {"acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/app"]}})
        store.save_project({"id": "p1", "product": "acme", "kind": "build", "name": "P1",
                            "phases": [{"name": "One", "total": 2, "merged": 0, "inPR": 0, "blocked": 0,
                                        "start": "2026-11-01", "due": "2026-12-01"}],
                            "prs": [], "history": {}})
        store.save_project({"id": "p2", "product": "acme", "kind": "build", "name": "P2",
                            "phases": [{"name": "One", "total": 2, "merged": 0, "inPR": 0, "blocked": 0,
                                        "start": "2026-11-01", "due": "2026-12-01"}],
                            "prs": [], "history": {}})
        store.save_autopilot({"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
            "p1": {"thread": "t-1", "goal": "Ship p1", "every_hours": 3, "enabled": True, "max_per_day": 4,
                   "events": {"ci": False, "merged": False, "review": False}, "goal_status": "set", "history": []},
        }})

    def tearDown(self):
        self.env.stop()
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    def req(self, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers = {"Content-Type": "application/json", **(headers or {})}
        r = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_control_auth_and_same_origin(self):
        k = "?k=" + self.key
        # Missing/bad key rejected
        self.assertEqual(self.req("/api/control")[0], 403)
        self.assertEqual(self.req("/api/control", {"action": "pause-all"})[0], 403)
        # Non-JSON and cross-origin rejected
        self.assertEqual(self.req("/api/control" + k, headers={"Content-Type": "text/plain"}, raw=b'{"action":"pause-all"}')[0], 415)
        self.assertEqual(self.req("/api/control" + k, headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-site"},
                                  raw=b'{"action":"pause-all"}')[0], 403)
        # Service token through tunnel rejected
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt", "Content-Type": "application/json"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            self.assertEqual(self.req("/api/control", {"action": "pause-all"}, tunnel)[0], 403)
        # Person JWT through tunnel accepted
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch("factory.autopilot.agent_rows", return_value={}):
            code, body = self.req("/api/control", headers=tunnel)
            self.assertEqual(code, 200)
            self.assertIn("counts", json.loads(body))

    def test_control_post_actions_and_errors(self):
        k = "?k=" + self.key
        sent = []
        rows = {"t-1": {"thread": "t-1", "state": "running", "project": "p1", "task": "Next unit on p1"}}
        with mock.patch("factory.autopilot.agent_rows", return_value=rows), \
                mock.patch("factory.t3.connect"), \
                mock.patch("factory.t3.load_threads", return_value=({}, {"t-1": {"gone": False}})), \
                mock.patch("factory.t3.control_meta", return_value={}), \
                mock.patch("factory.assign.dispatcher", return_value="disp"), \
                mock.patch("factory.relay.enqueue_message", side_effect=lambda t, txt, **kw: sent.append((t, txt)) or {"id": f"m-{len(sent)}", "thread": t}), \
                mock.patch("factory.relay.trigger_delivery_async"):
            # Invalid payloads -> 400
            self.assertEqual(self.req("/api/control" + k, {"action": "nope"})[0], 400)
            self.assertEqual(self.req("/api/control" + k, {"action": "stop"})[0], 400)
            # Pause / resume autopilot
            self.assertEqual(self.req("/api/control" + k, {"action": "pause-autopilot", "project": "missing"})[0], 404)
            code, out = self.req("/api/control" + k, {"action": "pause-autopilot", "project": "p1"})
            self.assertEqual((code, json.loads(out)["enabled"]), (200, False))
            code, out = self.req("/api/control" + k, {"action": "resume-autopilot", "project": "p1"})
            self.assertEqual((code, json.loads(out)["enabled"]), (200, True))
            # Stop thread -> relays to dispatcher and pauses autopilot
            code, out = self.req("/api/control" + k, {"action": "stop", "thread": "t-1"})
            self.assertEqual((code, json.loads(out)["autopilotPaused"]), (200, ["p1"]))
            # Message thread
            code, out = self.req("/api/control" + k, {"action": "message", "thread": "t-1", "text": "Keep going"})
            self.assertEqual((code, json.loads(out)["ok"]), (200, True))
            # Relaunch quota refusal (400) vs success (200)
            code, out = self.req("/api/control" + k, {"action": "relaunch", "thread": "t-1", "account": "w-out"})
            self.assertEqual(code, 400)
            self.assertIn("out of quota", json.loads(out)["error"])
            code, out = self.req("/api/control" + k, {"action": "relaunch", "thread": "t-1", "account": "w1"})
            self.assertEqual((code, json.loads(out)["account"]), (200, "w1"))
            # Queue skip / restore / move + fill-now + pause-all/resume-all (the PM's auto policy is /api/pm's)
            self.assertEqual(self.req("/api/control" + k, {"action": "auto", "busy": 2, "cap": 5})[0], 400)
            self.assertEqual(self.req("/api/pm" + k, {"action": "auto", "busy": 2, "cap": 5})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "queue-skip", "target": "p2"})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "queue-restore", "target": "p2"})[0], 400)
            self.assertEqual(self.req("/api/control" + k, {"action": "queue-skip", "target": "p2", "skipped": False})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "queue-move", "target": "p2", "to": 1})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "pause-all"})[0], 200)
            code, out = self.req("/api/control" + k, {"action": "fill-now"})
            self.assertEqual((code, json.loads(out)["paused"]), (200, True))
            self.assertEqual(self.req("/api/control" + k, {"action": "resume-all"})[0], 200)

        # Dispatcher offline -> 409 with fix
        with mock.patch("factory.autopilot.agent_rows", return_value=rows), \
                mock.patch("factory.t3.connect"), \
                mock.patch("factory.t3.load_threads", return_value=({}, {"t-1": {"gone": False}})), \
                mock.patch("factory.t3.control_meta", return_value={}), \
                mock.patch("factory.assign.dispatcher", return_value=None):
            code, out = self.req("/api/control" + k, {"action": "stop", "thread": "t-1"})
            self.assertEqual(code, 409)
            self.assertIn("fix", json.loads(out))

    def test_control_owner_endpoint_bypasses_action_levels(self):
        from factory import levels
        k = "?k=" + self.key
        levels.set_level("send-agent", "off", by="owner")
        levels.set_level("relaunch-agent", "ask", by="owner")
        sent = []
        rows = {"t-1": {"thread": "t-1", "state": "running", "project": "p1", "task": "Next unit on p1"}}
        with mock.patch("factory.autopilot.agent_rows", return_value=rows), \
                mock.patch("factory.t3.connect"), \
                mock.patch("factory.t3.load_threads", return_value=({}, {"t-1": {"gone": False}})), \
                mock.patch("factory.t3.control_meta", return_value={}), \
                mock.patch("factory.assign.dispatcher", return_value="disp"), \
                mock.patch("factory.relay.enqueue_message", side_effect=lambda t, txt, **kw: sent.append((t, txt)) or {"id": f"m-{len(sent)}", "thread": t}), \
                mock.patch("factory.relay.trigger_delivery_async"):
            self.assertEqual(self.req("/api/control" + k, {"action": "message", "thread": "t-1", "text": "Owner steer"})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "relaunch", "thread": "t-1", "account": "w1"})[0], 200)
            self.assertEqual(self.req("/api/control" + k, {"action": "fill-now"})[0], 200)
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(len(sent), 2)




class RenderTest(unittest.TestCase):
    def test_script_breakout_is_escaped(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["FACTORY_HOME"] = d
            try:
                out = build.render({"builtAt": "2026-10-27T12:00:00Z", "title": "<!--<script></script>", "x": " "})
                with open(out, encoding="utf-8") as f:
                    html = f.read()
            finally:
                del os.environ["FACTORY_HOME"]
        blob = html.split("const DATA=", 1)[1].split(";\n", 1)[0]
        self.assertNotIn("<", blob)
        self.assertEqual(json.loads(blob)["title"], "<!--<script></script>")


class RenderConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    def page(self):
        with open(store.path("site", "factory.html"), encoding="utf-8") as f:
            return json.loads(f.read().split("const DATA=", 1)[1].split(";\n", 1)[0])

    def test_older_build_never_replaces_a_newer_page(self):
        build.render({"builtAt": "2026-10-27T12:10:00Z", "n": 2})
        older = {"builtAt": "2026-10-27T12:00:00Z", "n": 1}
        build.render(older)
        self.assertEqual(self.page()["n"], 2)
        self.assertIn("skipped", older["warnings"][0])
        self.assertFalse(older["written"])

    def test_future_stamp_is_ignored(self):
        store.write_text("site/built-at", "2099-01-01T00:00:00Z\n")
        data = {"builtAt": "2026-10-27T12:00:00Z", "n": 3}
        build.render(data)
        self.assertTrue(data["written"])
        self.assertEqual(self.page()["n"], 3)
        self.assertIn("in the future", data["warnings"][0])

    def test_concurrent_builds_leave_one_whole_page(self):
        stamps = [f"2026-10-27T12:{m:02d}:00Z" for m in range(20)]
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda t: build.render({"builtAt": t, "pad": "x" * 200000}), stamps))
        self.assertEqual(self.page()["builtAt"], stamps[-1])  # parses: no mixed write; the newest wins
        self.assertEqual([f for f in os.listdir(store.path("site")) if f.endswith(".tmp")], [])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class MultiInstance(unittest.TestCase):
    """Two instances on one machine. `main` is the existing home (instance #1), `acme-studio` lives under it.
    Case c2: a person who belongs only to one instance is refused by the server on the other one."""
    GET_PATHS = (
        "/", "/factory.html", "/office", "/office/", "/api/answers", "/api/doctor", "/api/ask", "/api/ask/route",
        "/api/flow", "/api/flow/item?id=x", "/api/inbox/open", "/api/inbox/item?id=d1", "/i/d1", "/api/messages?thread=t", "/api/events",
        "/api/board/timeline", "/api/roadmap", "/api/effort", "/api/board", "/api/quota", "/api/queue", "/api/levels",
        "/api/instances",
        "/api/pm", "/api/pm/talk", "/api/control", "/api/growth", "/api/gtm", "/api/packs", "/api/support-outputs", "/api/release",
        "/api/supervisor", "/api/review-routing", "/api/comms", "/api/changelog", "/api/team", "/api/shares", "/api/github-access", "/api/office",
        "/api/threads/t1/messages", "/nope")
    UPLOAD = "0123456789abcdef01234567"
    PROTO = "protos/feat-x/v1.html"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = KEY.public_key()
        for patch in (mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name,
                                                   "FACTORY_T3_DB": os.path.join(self.tmp.name, "no-t3.sqlite")}),
                      mock.patch.object(store, "REQUIRE_BOUND", False),
                      mock.patch.object(access_jwt, "_get_jwks", return_value=signing)):
            patch.start()
            self.addCleanup(patch.stop)
        root = self.tmp.name
        write_registry(root)
        self.homes = {"main": root, "acme-studio": os.path.join(root, "instances", "acme-studio")}
        self.marks = {iid: [f"MARK-{iid}-{what}" for what in ("page", "inbox", "proto", "upload", "event", "team")]
                      for iid in self.homes}
        people = {"main": {"olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"},
                           "dan": {"name": "MARK-main-team", "email": "dan@example.com"}},
                  "acme-studio": {"ann": {"name": "Ann", "email": "ann@example.com", "role": "owner"},
                                  "pat": {"name": "MARK-acme-studio-team", "email": "pat@example.com"}}}
        for iid, home in self.homes.items():
            with store.bind(home):
                page, inbox, proto, upload, event, _ = self.marks[iid]
                store.mkdir(home)
                cfg = {"team": {"people": people[iid]}}
                if iid == "main":  # the Access settings are the machine's: they live in instance #1's config
                    cfg["access"] = {"team": "https://team.cloudflareaccess.com", "aud": "aud-1"}
                store.write("config.json", cfg)
                store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
                    {"id": "d1", "project": "ds", "kind": "urgent", "title": inbox, "options": [["a", "A"], ["b", "B"]]}]})
                store.write_text("site/factory.html", f"<p>{page}</p>")
                store.write_text(self.PROTO, f"<p>{proto}</p>")
                store.write_text(f"uploads/{self.UPLOAD}/file.png", upload)
                store.write(f"uploads/{self.UPLOAD}/meta.json", {
                    "id": self.UPLOAD, "name": "n.png", "ext": ".png", "size": len(upload), "at": "2026-01-01T00:00:00Z", "used": True})
                store.emit("cli", cmd=event, project=None, ok=True)
                self.key = store.key() if iid == "main" else self.key
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def req(self, path, body=None, email=None, raw=None, headers=None):
        """One request as a signed-in person (email), or from this machine with no login."""
        h = dict(tunnel(token(email, aud="aud-1")) if email else {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base + path, data=data, headers={**h, **(headers or {})})
        try:
            with urllib.request.build_opener(NoRedirect).open(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    REFUSAL = {"error": "not a member of this instance", "refused": "instance"}

    NOT_HERE = {"error": "not available on this instance", "refused": "instance"}  # a member asks for a machine route

    def assert_refused(self, code_body, hidden, what, expect=None):
        code, body = code_body
        self.assertEqual((code, json.loads(body)), (403, expect or self.REFUSAL), what)
        for mark in hidden:
            self.assertNotIn(mark.encode(), body, what)

    def test_c2_a_person_of_one_instance_is_refused_on_the_other(self):
        """pat belongs only to Acme Studio: every read and write on Demo (main) is 403 with none of its data,
        and nothing on disk changes. dan is the mirror case, a member of main only."""
        posts = [r if r != team.MACHINE_ROUTE else "/api/machines/m1/agents" for r in serve.POST_ROUTES]
        for email, other, prefix in (("pat@example.com", "main", "/i/main"), ("dan@example.com", "acme-studio", "/i/acme-studio")):
            before = tree(self.tmp.name)
            for path in self.GET_PATHS + (f"/{self.PROTO}", f"/api/uploads/{self.UPLOAD}"):
                self.assert_refused(self.req(prefix + path, email=email), self.marks[other], f"GET {prefix}{path} as {email}")
            for route in posts:
                body = {"d1": {"choice": "a"}} if route == "/api/answers" else {"action": "add", "email": "x@example.com"}
                self.assert_refused(self.req(prefix + route, body, email=email), self.marks[other], f"POST {prefix}{route}")
            self.assert_refused(self.req(prefix + "/api/uploads?name=a.png&size=3&type=image/png", raw=b"abc", email=email,
                                         headers={"Content-Type": "application/octet-stream"}), self.marks[other], "upload")
            self.assertEqual(tree(self.tmp.name), before, f"{email} changed a file on {other}")
        # no prefix means instance #1: pat is refused there too, and the bare page only points them to their own
        for path in ("/api/team", "/api/events", f"/{self.PROTO}", f"/api/uploads/{self.UPLOAD}"):
            self.assert_refused(self.req(path, email="pat@example.com"), self.marks["main"], f"GET {path}")
        self.assert_refused(self.req("/api/answers", {"d1": {"choice": "a"}}, email="pat@example.com"), self.marks["main"], "POST")
        self.assertEqual(self.req("/", email="pat@example.com"), (302, b""))

    def test_the_same_person_is_served_on_their_own_instance(self):
        code, body = self.req("/i/acme-studio/", email="pat@example.com")
        self.assertEqual((code, body), (200, b"<p>MARK-acme-studio-page</p>"))
        code, body = self.req("/i/acme-studio/api/events", email="pat@example.com")
        self.assertEqual(code, 200)
        self.assertIn(b"MARK-acme-studio-event", body)
        self.assertNotIn(b"MARK-main", body)
        code, body = self.req("/i/acme-studio/api/team", email="pat@example.com")  # the team of that instance only
        self.assertEqual(code, 200)
        self.assertIn(b"MARK-acme-studio-team", body)
        self.assertNotIn(b"MARK-main", body)
        self.assertEqual(self.req(f"/i/acme-studio/api/uploads/{self.UPLOAD}", email="pat@example.com"), (200, b"MARK-acme-studio-upload"))
        self.assertEqual(self.req(f"/i/acme-studio/{self.PROTO}", email="pat@example.com")[0], 200)
        code, body = self.req("/", email="dan@example.com")  # no prefix is instance #1
        self.assertEqual((code, body), (200, b"<p>MARK-main-page</p>"))
        self.assertEqual(self.req("/i/main/", email="dan@example.com"), (200, b"<p>MARK-main-page</p>"))
        self.assertEqual(self.req("/i/main/nope", email="dan@example.com")[0], 404)  # a real route lookup, after the gate
        code, body = self.req("/i/acme-studio/api/answers", {"d1": {"choice": "a"}}, email="ann@example.com")
        self.assertEqual(code, 200)
        with store.bind(self.homes["acme-studio"]):
            self.assertEqual(store.read("answers.json", {})["d1"]["choice"], "a")
        with store.bind(self.homes["main"]):
            self.assertEqual(store.read("answers.json", {}), {})  # the answer went to Acme Studio only

    def test_an_unknown_instance_gets_the_same_403_and_a_stranger_is_in_none(self):
        self.assert_refused(self.req("/i/nope/api/team", email="pat@example.com"), [], "unknown id")
        self.assert_refused(self.req("/i/nope/api/team", email="olive@example.com"), [], "unknown id, an owner elsewhere")
        self.assert_refused(self.req("/i/acme-studio/api/team", email="olive@example.com"), self.marks["acme-studio"], "owner of main only")
        self.assert_refused(self.req("/", email="stranger@example.com"), self.marks["main"], "in no instance")
        self.assert_refused(self.req("/i/acme-studio/", email="stranger@example.com"), self.marks["acme-studio"], "in no instance")

    def instances_of(self, path, **kw):
        code, body = self.req(path, **kw)
        return code, json.loads(body)

    def test_api_instances_lists_only_the_instances_of_the_caller(self):
        with store.bind(self.homes["acme-studio"]):  # olive is in both instances: owner of main, member of Acme Studio
            cfg = store.read("config.json", {})
            cfg["team"]["people"]["oli"] = {"name": "Olive", "email": "olive@example.com"}
            store.write("config.json", cfg)
        main, acme = {"id": "main", "name": "Demo instance", "role": "owner"}, {"id": "acme-studio", "name": "Acme Studio", "role": "member"}
        self.assertEqual(self.instances_of("/i/main/api/instances", email="olive@example.com"),
                         (200, {"instances": [main, acme], "current": "main"}))
        self.assertEqual(self.instances_of("/api/instances", email="olive@example.com")[1]["current"], "main")  # no prefix: instance #1
        self.assertEqual(self.instances_of("/i/acme-studio/api/instances", email="olive@example.com"),
                         (200, {"instances": [main, acme], "current": "acme-studio"}))
        self.assertEqual(self.instances_of("/i/acme-studio/api/instances", email="pat@example.com"),  # pat is in one: no other id or name
                         (200, {"instances": [acme], "current": "acme-studio"}))
        self.assertEqual(self.instances_of("/i/main/api/instances", email="dan@example.com")[1]["instances"], [{**main, "role": "member"}])
        self.assert_refused(self.req("/i/main/api/instances", email="pat@example.com"), ["Demo instance"], "pat is not in main")
        self.assertEqual(self.instances_of(f"/i/acme-studio/api/instances?k={self.key}"),  # the machine key is the owner of each
                         (200, {"instances": [main, {**acme, "role": "owner"}], "current": "acme-studio"}))

    def test_api_instances_is_empty_with_one_instance(self):
        os.remove(os.path.join(self.tmp.name, "instances.json"))
        self.assertEqual(self.instances_of("/api/instances?k=" + self.key), (200, {"instances": [], "current": None}))

    def test_a_person_outside_instance_1_is_sent_to_theirs(self):
        host, port = self.base[len("http://"):].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=5)
        conn.request("GET", "/?x=1", headers=tunnel(token("pat@example.com", aud="aud-1")))
        resp = conn.getresponse()
        resp.read()
        self.assertEqual((resp.status, resp.getheader("Location")), (302, "/i/acme-studio/"))
        conn.request("GET", "/api/team", headers=tunnel(token("pat@example.com", aud="aud-1")))  # only the page redirects
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 403)

    def test_an_instance_with_no_team_grants_no_login_anything(self):
        with store.bind(self.homes["acme-studio"]):
            cfg = store.read("config.json", {})
            del cfg["team"]
            store.write("config.json", cfg)
        self.assert_refused(self.req("/i/acme-studio/", email="pat@example.com"), self.marks["acme-studio"], "no team")
        self.assertEqual(self.req("/i/acme-studio/?k=" + self.key)[0], 200)  # the machine operator still gets in

    def test_the_machine_key_reads_both_instances_and_a_prototype_token_only_its_own(self):
        for iid in self.homes:
            code, body = self.req(f"/i/{iid}/api/events?k={self.key}")
            self.assertEqual(code, 200)
            self.assertIn(f"MARK-{iid}-event".encode(), body)
        self.assertEqual(self.req("/?k=" + self.key), (200, b"<p>MARK-main-page</p>"))
        self.assertEqual(self.req("/i/nope/?k=" + self.key)[0], 403)  # still no instance with that id
        with store.bind(self.homes["acme-studio"]):
            tok = store.proto_token(self.PROTO)
        self.assertEqual(self.req(f"/i/acme-studio/{self.PROTO}?t={tok}"), (200, b"<p>MARK-acme-studio-proto</p>"))
        self.assertEqual(self.req(f"/i/main/{self.PROTO}?t={tok}")[0], 401)  # the other instance has its own key
        self.assertEqual(self.req(f"/i/acme-studio/api/team?t={tok}")[0], 403)  # the token opens one file, nothing else

    def test_a_request_with_no_instance_bound_fails_instead_of_reading_instance_1(self):
        raised = []

        def open_inbox():
            def helper():  # a thread started inside the request: it starts with no binding
                try:
                    store.path("inbox.json")
                except store.FactoryError as e:
                    raised.append(str(e))
            t = threading.Thread(target=helper)
            t.start()
            t.join()
            return {"ok": True}

        with mock.patch.object(serve, "open_inbox", open_inbox):
            self.assertEqual(self.req("/i/acme-studio/api/inbox/open", email="pat@example.com"), (200, b'{"ok": true}'))
        self.assertEqual(len(raised), 1)  # the helper raised instead of reading instance #1
        self.assertIn("no instance is bound", raised[0])
        with mock.patch.object(serve, "open_inbox", lambda: (_ for _ in ()).throw(store.FactoryError("boom"))):
            self.assertEqual(self.req("/i/acme-studio/api/inbox/open", email="pat@example.com")[0], 500)

    def t3_db(self):
        """A machine T3 database with one thread of instance #1 in it."""
        db = os.path.join(self.tmp.name, "t3.sqlite")
        con = sqlite3.connect(db)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    ("main-thread", "p", "t", "2026-01-01", "2026-01-01", None, None, "{}"))
        con.execute("insert into orchestration_v2_projection_messages values (?,?,?,?)",
                    ("main-thread", "assistant", "2026-01-01", json.dumps({"text": "SECRET-OF-INSTANCE-1"})))
        con.commit()
        con.close()
        return db

    def test_machine_wide_routes_answer_instance_1_and_the_machine_key_only(self):
        """The T3 database, the quota board and the agents are the machine's: an owner of Acme Studio gets 403
        on each of those routes, with none of instance #1's data."""
        thread = "/api/threads/main-thread/messages"
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": self.t3_db()}):
            gets = [p.split("?")[0] for p in self.GET_PATHS if not serve.instance_allowed("GET", p.split("?")[0])] + [thread]
            self.assertGreaterEqual(len(gets), 14)
            for path in gets:
                self.assert_refused(self.req("/i/acme-studio" + path, email="ann@example.com"),
                                    [*self.marks["main"], "SECRET-OF-INSTANCE-1"], f"GET {path}", expect=self.NOT_HERE)
            for route in sorted(self.MACHINE_POST) + ["/api/machines/m1/agents"]:
                self.assert_refused(self.req("/i/acme-studio" + route, {"thread": "main-thread", "text": "hi", "action": "x"},
                                             email="ann@example.com"), [*self.marks["main"], "SECRET-OF-INSTANCE-1"], f"POST {route}", expect=self.NOT_HERE)
            self.assert_refused(self.req(f"/i/acme-studio{thread}?k={self.key}"), ["SECRET-OF-INSTANCE-1"], "key on acme", expect=self.NOT_HERE)
            self.assertEqual(self.req(f"{thread}?k={self.key}")[0], 200)  # the machine operator, at the root
            self.assertEqual(self.req(f"/i/main{thread}?k={self.key}")[0], 200)
            code, body = self.req("/i/main" + thread, email="olive@example.com")  # instance #1's own owner
            self.assertEqual(code, 200)
            self.assertIn(b"SECRET-OF-INSTANCE-1", body)
            code, body = self.req(thread, email="olive@example.com")
            self.assertEqual(code, 200)
            self.assertEqual(self.req("/i/acme-studio/api/messages", {"thread": "main-thread", "text": "hi"}, email="ann@example.com")[0], 403)
        self.assertEqual(self.req("/i/main/api/quota", email="olive@example.com")[0], 200)

    # The routes a person on an instance other than #1 may use, and the machine's, written out so that a route
    # added to serve without a decision, or moved between the lists, fails here.
    LOCAL_GET = {"/", "/factory.html", "/api/answers", "/api/board", "/api/board/timeline", "/api/changelog",
                 "/api/effort", "/api/events", "/api/github-access", "/api/growth", "/api/gtm", "/api/inbox/item", "/api/packs", "/api/inbox/open", "/api/instances",
                 "/api/levels", "/api/phones", "/api/proto-notes", "/api/queue", "/api/roadmap", "/api/shares", "/api/supervisor", "/api/support-outputs", "/api/team"}
    MACHINE_GET = {"/api/quota", "/api/messages", "/api/control", "/api/ask", "/api/ask/route", "/api/flow",
                   "/api/flow/item", "/api/pm", "/api/pm/talk", "/api/doctor", "/api/office", "/office", "/office/",
                   "/api/review-routing", "/api/comms", "/api/release"}
    LOCAL_POST = {"/api/answers", "/api/effort", "/api/github-access", "/api/growth", "/api/gtm", "/api/packs", "/api/inbox/answer",
                  "/api/inbox/handback", "/api/inbox/nudge", "/api/inbox/send", "/api/inbox/snooze", "/api/inbox/takeback",
                  "/api/inbox/timeout", "/api/levels", "/api/phones/confirm", "/api/phones/deny", "/api/phones/pair",
                  "/api/phones/remove", "/api/projects", "/api/proto-notes", "/api/protos", "/api/queue", "/api/roadmap", "/api/shares",
                  "/api/starter", "/api/supervisor", "/api/support-outputs", "/api/team", "/api/team/notify", "/api/uploads"}
    MACHINE_POST = {"/api/alerts", "/api/assign", "/api/autopilot", "/api/ask", "/api/board", "/api/bugs",
                    "/api/budget", "/api/control", "/api/release",
                    "/api/doctor", "/api/features", "/api/messages",
                    "/api/instances", "/api/pm", "/api/pm/talk", "/api/questions", "/api/quota", "/api/review-routing"}

    NEW = {"name": "North Shop", "ownerEmail": "nora@example.com", "ownerName": "Nora", "productName": "Sample Store"}

    def test_an_owner_of_instance_1_creates_an_instance_and_nobody_else_can(self):
        before = tree(self.tmp.name)
        self.assertEqual(self.req("/i/acme-studio/api/instances", self.NEW, email="ann@example.com")[0], 403)  # owner elsewhere
        self.assertEqual(self.req("/api/instances", self.NEW, email="dan@example.com")[0], 403)  # member of instance #1
        self.assertEqual(self.req("/api/instances", self.NEW, email="stranger@example.com")[0], 403)
        for bad in ({**self.NEW, "productName": " "}, {**self.NEW, "ownerEmail": "nope"}, {**self.NEW, "name": "acme studio"},
                    {**self.NEW, "name": 3}, {**self.NEW, "sample": "yes"}, ["x"]):
            code, body = self.instances_of("/api/instances", body=bad, email="olive@example.com")
            self.assertEqual(code, 400, bad)
            self.assertIn("error", body)
        self.assertEqual(tree(self.tmp.name), before)
        code, body = self.instances_of("/api/instances", body=self.NEW, email="olive@example.com")
        self.assertEqual(code, 200, body)
        self.assertEqual((body["created"]["id"], body["created"]["product"]), ("north-shop", "sample-store"))
        self.assertNotIn("north-shop", [i["id"] for i in body["instances"]])  # olive did not make herself its owner
        self.assertEqual(self.req("/i/north-shop/api/team", email="olive@example.com")[0], 403)
        code, team_view = self.instances_of("/i/north-shop/api/team", email="nora@example.com")
        self.assertEqual(code, 200)
        self.assertEqual([p["name"] for p in team_view["people"]], ["Nora"])
        with store.bind(os.path.join(self.tmp.name, "instances", "north-shop")):
            self.assertIs(config.get("starter")["sample"], True)  # sample content by default
        self.assertEqual(self.instances_of("/api/instances", body=self.NEW, email="olive@example.com")[0], 400)  # once only
        code, body = self.instances_of("/api/instances", body={**self.NEW, "name": "North-Shop!"}, email="olive@example.com")
        self.assertEqual(code, 400)  # another name, the same derived id: the error says where the id came from
        self.assertEqual(body["error"], "The name gives the id 'north-shop', which is taken: change the name.")
        code, body = self.instances_of("/api/instances", body={**self.NEW, "name": "Магазин"}, email="olive@example.com")
        self.assertEqual(code, 200, body)  # no letter a-z: the id is "x"
        code, body = self.instances_of("/api/instances", body={**self.NEW, "name": "Ресторан"}, email="olive@example.com")
        self.assertEqual(body["error"], "The name gives the id 'x', which is taken: use some letters a-z in the name.")
        code, body = self.instances_of("/api/instances", body={**self.NEW, "name": "North-Shop!", "ownerEmail": "nope"}, email="olive@example.com")
        self.assertIn("email", body["error"])  # another problem with the request is named first, not hidden by the id
        code, body = self.instances_of("/api/instances", body={**self.NEW, "name": "Other", "id": "north-shop"}, email="olive@example.com")
        self.assertEqual(body["error"], "instance 'north-shop' already exists")  # an id given by the caller: the plain answer
        code, body = self.instances_of(f"/api/instances?k={self.key}", body={**self.NEW, "name": "South Shop", "id": "south", "sample": False})
        self.assertEqual(code, 200)
        self.assertIn("south", [i["id"] for i in body["instances"]])  # the machine key is in every instance
        with store.bind(os.path.join(self.tmp.name, "instances", "south")):
            self.assertIsNone(config.get("starter"))
            self.assertEqual(store.inbox()["items"], [])

    def test_the_owner_of_a_new_instance_removes_or_keeps_the_sample_content(self):
        code, body = self.instances_of("/api/instances?k=" + self.key, body=self.NEW)
        self.assertEqual(code, 200, body)
        home = os.path.join(self.tmp.name, "instances", "north-shop")
        with store.bind(home):
            self.assertEqual(len(store.inbox()["items"]), 3)
            self.assertEqual(config.get("starter")["sample"], True)
        code, body = self.instances_of("/i/north-shop/api/team", body={
            "action": "add", "name": "Mina", "email": "mina@example.com", "role": "member"}, email="nora@example.com")
        self.assertEqual(code, 200, body)
        # a non-owner member, another instance's owner and a stranger are all refused; nothing changes
        for email, why in (("mina@example.com", "member"), ("ann@example.com", "owner elsewhere"), ("stranger@example.com", "stranger")):
            code, body = self.instances_of("/i/north-shop/api/starter", body={"action": "remove"}, email=email)
            self.assertEqual(code, 403, f"{why}: {body}")
        for bad in ({"action": "nope"}, ["remove"], "remove"):
            code, body = self.instances_of("/i/north-shop/api/starter", body=bad, email="nora@example.com")
            self.assertEqual(code, 400, f"{bad}: {body}")
            self.assertIn("error", body)
        with store.bind(home):
            self.assertEqual(len(store.inbox()["items"]), 3)
            self.assertEqual(config.get("starter")["sample"], True)
        code, body = self.instances_of("/i/north-shop/api/starter", body={"action": "remove"}, email="nora@example.com")
        self.assertEqual((code, body["starter"]), (200, False))
        self.assertEqual((len(body["removed"]["items"]), len(body["removed"]["projects"]), body["removed"]["agents"]), (3, 2, ["planner1"]))
        with store.bind(home):
            self.assertEqual(store.inbox()["items"], [])
            self.assertEqual(config.get("starter"), {"sample": False})
        code, body = self.instances_of("/i/north-shop/api/starter", body={"action": "remove"}, email="nora@example.com")
        self.assertEqual(code, 400, body)
        self.assertIn("error", body)
        # keep: the sample items, projects and agent stay, and the banner marker is cleared once
        code, body = self.instances_of("/api/instances?k=" + self.key, body={
            **self.NEW, "name": "South Shop", "id": "south-shop", "ownerEmail": "sam@example.com", "ownerName": "Sam"})
        self.assertEqual(code, 200, body)
        code, body = self.instances_of("/i/south-shop/api/starter", body={"action": "keep"}, email="sam@example.com")
        self.assertEqual((code, body), (200, {"starter": False, "removed": {}}))
        with store.bind(os.path.join(self.tmp.name, "instances", "south-shop")):
            self.assertEqual(len(store.inbox()["items"]), 3)
            self.assertEqual(config.get("starter"), {"sample": False})
        code, body = self.instances_of("/i/south-shop/api/starter", body={"action": "keep"}, email="sam@example.com")
        self.assertEqual(code, 400, body)

    def test_every_post_route_is_named_machine_wide_or_instance_local(self):
        self.assertEqual(set(serve.POST_ROUTES) - {team.MACHINE_ROUTE}, self.LOCAL_POST | self.MACHINE_POST)
        self.assertFalse(self.LOCAL_POST & self.MACHINE_POST)
        self.assertEqual(set(serve.INSTANCE_LOCAL_POST), self.LOCAL_POST)

    def test_every_get_route_is_named_machine_wide_or_instance_local(self):
        """The routes are read from the source of Handler._get, so a new or dropped GET route fails."""
        regexes = {"THREAD_MSGS_PATH", "UPLOAD_PATH", "PROTO_PATH", "ITEM_LINK_PATH"}  # the thread transcript is the machine's, the others are not
        fn = next(n for n in ast.walk(ast.parse(inspect.getsource(serve)))
                  if isinstance(n, ast.FunctionDef) and n.name == "_get")
        found, found_re = set(), set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "p":
                found |= {c.value for c in ast.walk(n.comparators[0]) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "fullmatch"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id.endswith("_PATH")):
                found_re.add(n.func.value.id)
        found |= set(serve.PACK_GET_ROUTES)  # pack routes come from the registry, not from Handler._get
        self.assertEqual(found, self.LOCAL_GET | self.MACHINE_GET)
        self.assertEqual(found_re, regexes)
        self.assertEqual(set(serve.INSTANCE_LOCAL_GET), self.LOCAL_GET)
        self.assertEqual({r for r in found if serve.instance_allowed("GET", r)}, self.LOCAL_GET)
        self.assertFalse(serve.instance_allowed("GET", "/api/threads/t1/messages"))
        self.assertTrue(serve.instance_allowed("GET", "/protos/feat-x/v1.html"))

    def test_the_routes_a_service_token_may_post_to_are_named(self):
        """A service token skips the membership and the instance-local checks and is limited by team.refusal only,
        so the routes team.RULES opens to it must be named here and be machine routes, closed to people on a
        secondary instance."""
        may = {r for r in serve.POST_ROUTES if team.refusal(team.SERVICE, r) is None}
        self.assertEqual(may, {"/api/alerts", team.MACHINE_ROUTE})
        self.assertEqual(may - serve.INSTANCE_LOCAL_POST, may)  # none of them is open to a person on a secondary instance

    def test_routes_that_use_the_machines_github_login_are_instance_1s_only(self):
        """release, bugs, the board actions and the comms sweep run `gh` as the machine: closed on a second
        instance until the owner decides who may use GitHub there."""
        for method, route in (("GET", "/api/release"), ("POST", "/api/release"), ("POST", "/api/bugs"),
                              ("POST", "/api/board"), ("GET", "/api/comms")):
            self.assertFalse(serve.instance_allowed(method, route), route)
            out = self.req("/i/acme-studio" + route, {"title": "x"} if method == "POST" else None, email="ann@example.com")
            self.assert_refused(out, self.marks["main"], f"{method} {route}", expect=self.NOT_HERE)
        self.assertNotEqual(self.req("/i/main/api/release", email="olive@example.com")[0], 403)  # instance #1 keeps them

    def test_every_allow_list_entry_names_its_credential(self):
        lines = inspect.getsource(serve).splitlines()
        entries = 0
        for name in ("INSTANCE_LOCAL_GET", "INSTANCE_LOCAL_POST"):
            start = next(i for i, l in enumerate(lines) if l.startswith(f"{name} = frozenset"))
            for line in lines[start + 1:]:
                if line.startswith("})"):
                    break
                entries += 1
                self.assertIn("  # ", line, f"{name}: say which credential this route uses (none means none)")
        self.assertEqual(entries, len(serve.INSTANCE_LOCAL_GET) + len(serve.INSTANCE_LOCAL_POST))

    def test_the_machine_key_and_the_service_token_get_machine_routes_at_the_root_only(self):
        for route in ("/api/quota", "/api/pm", "/api/threads/t1/messages"):
            self.assert_refused(self.req(f"/i/acme-studio{route}?k={self.key}"), self.marks["main"], f"key {route}", expect=self.NOT_HERE)
            self.assertNotEqual(self.req(f"{route}?k={self.key}")[1][:40], json.dumps(serve.INSTANCE_REFUSAL).encode()[:40])
        self.assert_refused(self.req(f"/i/acme-studio/api/assign?k={self.key}", {"x": 1}), self.marks["main"], "key POST", expect=self.NOT_HERE)
        self.assertEqual(self.req(f"/i/acme-studio/api/team?k={self.key}")[0], 200)  # instance-local routes still work
        for route in ("/api/alerts", "/api/machines/m1/agents"):  # the token, on an instance that exists or not
            self.assertEqual(self.service(f"/i/acme-studio{route}", {"agents": []}), self.service(f"/i/nope{route}", {"agents": []}))

    def test_serve_requires_a_binding_from_its_start_when_instances_exist(self):
        """Not only once a request has read the registry: a thread that lost its binding fails from the first moment."""
        def start():
            seen = {}
            fake = mock.Mock()
            fake.serve_forever.side_effect = lambda: seen.update(
                lost=_try(store.home))  # a bare thread, no request, no binding
            with mock.patch.object(serve, "ThreadingHTTPServer", return_value=fake), \
                    mock.patch.object(serve, "warm_pm"), mock.patch.object(store, "REQUIRE_BOUND", False):
                serve.run(0)
                seen["flag"] = store.REQUIRE_BOUND
            return seen

        def _try(fn):
            out = []
            t = threading.Thread(target=lambda: out.append(_catch(fn)))
            t.start()
            t.join()
            return out[0]

        def _catch(fn):
            try:
                return fn()
            except store.FactoryError as e:
                return e
        got = start()  # instances.json is in place (setUp)
        self.assertTrue(got["flag"])
        self.assertIsInstance(got["lost"], store.FactoryError)
        os.remove(os.path.join(self.homes["main"], "instances.json"))
        got = start()  # single-instance mode: nothing changes
        self.assertFalse(got["flag"])
        self.assertEqual(got["lost"], self.homes["main"])

    def test_a_route_nobody_decided_on_is_closed_to_a_secondary_instance(self):
        for method, route in (("GET", "/api/brand-new"), ("POST", "/api/brand-new")):
            self.assertFalse(serve.instance_allowed(method, route))
        self.assert_refused(self.req("/i/acme-studio/api/brand-new", email="ann@example.com"), self.marks["main"], "unknown route", expect=self.NOT_HERE)
        self.assertEqual(self.req("/i/main/api/brand-new", email="olive@example.com")[0], 404)  # instance #1: a normal 404

    def test_the_questions_route_is_instance_1s_only(self):
        """POST /api/questions calls the machine's model account and GitHub login."""
        with mock.patch.object(serve, "ask_questions", side_effect=AssertionError("must not run")):
            self.assert_refused(self.req("/i/acme-studio/api/questions", {"idea": "x"}, email="ann@example.com"),
                                self.marks["main"], "questions", expect=self.NOT_HERE)
        with mock.patch.object(serve, "ask_questions", return_value=(200, {"ok": True})) as ask:
            self.assertEqual(self.req("/i/main/api/questions", {"idea": "x"}, email="olive@example.com")[0], 200)
            self.assertEqual(self.req(f"/api/questions?k={self.key}", {"idea": "x"})[0], 200)  # the operator, at the root
        self.assertEqual(ask.call_count, 2)

    def test_the_queue_agent_action_is_instance_1s_only(self):
        """save_queue relays an agent job to the machine's agents: another instance's owner may not ask for it,
        while the rest of /api/queue stays in that instance's own files."""
        body = {"repo_pr": "acme/app#1", "action": "agent"}
        self.assertEqual(self.req("/i/acme-studio/api/queue", body, email="ann@example.com"), (403, json.dumps(serve.INSTANCE_REFUSAL).encode()))
        code, out = self.req("/i/acme-studio/api/queue", {"repo_pr": "acme/app#1", "action": "skip"}, email="ann@example.com")
        self.assertNotEqual((code, json.loads(out).get("refused")), (403, "instance"))
        code, out = self.req("/i/main/api/queue", body, email="olive@example.com")  # instance #1 goes on to its own checks
        self.assertNotEqual(json.loads(out).get("refused"), "instance")
        code, out = self.req("/api/queue?k=" + self.key, body)  # the machine operator, at the root
        self.assertNotEqual(json.loads(out).get("refused"), "instance")
        self.assertEqual(self.req("/i/acme-studio/api/queue?k=" + self.key, body)[0], 403)  # not through another instance's home
        with mock.patch.object(release, "release", side_effect=AssertionError("must not run")):
            self.assertEqual(serve.save_queue(body, machine=False), (403, serve.INSTANCE_REFUSAL))

    def test_a_second_instance_records_an_answer_and_never_relays_it(self):
        """An inbox item of a second instance may name any thread id (it is a file in that instance's home). The
        answer is saved and shown as recorded; relay, T3 and the delivery thread are never touched. Instance #1 relays."""
        for iid, thread in (("acme-studio", "t-of-instance-1"), ("main", "t-of-instance-1")):
            with store.bind(self.homes[iid]):
                box = store.inbox()
                box["items"][0]["thread"] = thread
                box["items"].append({"id": "d2", "project": "ds", "kind": "urgent", "title": "no thread", "from": "agent-x",
                                     "options": [["a", "A"]]})
                store.write("inbox.json", box)
        body = {"d1": {"choice": "a", "note": "go"}}
        note = {"d2": {"choice": "a", "note": "a note on an item with no thread"}}
        calls = mock.Mock()
        with mock.patch.object(serve.relay, "trigger_delivery_async", calls.trigger), \
                mock.patch.object(serve.relay, "is_thread_live", calls.live), \
                mock.patch.object(serve.relay, "send_queued", calls.send), \
                mock.patch.object(serve.relay, "urlopen", calls.urlopen), \
                mock.patch.object(serve.assign, "dispatcher", calls.dispatcher), \
                mock.patch.object(t3, "connect", calls.t3):
            for route in ("/api/answers", "/api/inbox/answer"):
                for what in (body, note):
                    code, out = self.req(f"/i/acme-studio{route}", what, email="ann@example.com")
                    self.assertEqual(code, 200, out)
            self.assertEqual(calls.mock_calls, [])  # nothing reached a thread, T3 or the dispatcher
        with store.bind(self.homes["acme-studio"]):
            saved = store.read("answers.json", {})
            self.assertEqual((saved["d1"]["choice"], saved["d1"]["note"]), ("a", "go"))
            self.assertEqual(saved["d2"]["choice"], "a")  # the answer is on record, which is what the item shows
            self.assertEqual(store.read("relay.json", []), [])
        with mock.patch.object(serve.relay, "trigger_delivery_async") as trigger:
            self.assertEqual(self.req("/i/main/api/answers", body, email="olive@example.com")[0], 200)
        with store.bind(self.homes["main"]):
            self.assertEqual([e["thread"] for e in store.read("relay.json", [])], ["t-of-instance-1"])  # instance #1 still relays
        trigger.assert_called_once()

    def test_relay_does_nothing_off_instance_1(self):
        with store.bind(self.homes["acme-studio"]):
            item = {"id": "d1", "thread": "t-of-instance-1"}
            self.assertEqual(serve.relay.enqueue(item, "a", "", store.now_iso())["state"], "recorded")
            with self.assertRaises(store.FactoryError):
                serve.relay.enqueue_message("t-of-instance-1", "hi")
            with mock.patch.object(serve.relay, "confirm_sent", side_effect=AssertionError("must not run")):
                self.assertEqual(serve.relay.send_queued()["sent"], 0)
            self.assertEqual(serve.relay.threadless_route({"id": "d1", "from": "agent-x"})[0], "skip")
            self.assertEqual(store.read("relay.json", []), [])
        with store.bind(self.homes["main"]):
            self.assertEqual(serve.relay.enqueue({"id": "d1", "thread": "t1"}, "a", "", store.now_iso())["state"], "queued")

    def test_instance_1_is_primary_however_its_home_is_spelled(self):
        main = self.homes["main"]
        parent, name = os.path.split(main)
        for spelled in (main + "/", main + "//", os.path.join(main, "..", name)):
            with store.bind(spelled):
                self.assertTrue(store.is_primary(), spelled)  # relay must keep working on instance #1
        with store.bind(self.homes["acme-studio"] + "/"):
            self.assertFalse(store.is_primary())

    def test_a_post_to_an_instance_without_a_slash_is_refused_plainly(self):
        host, port = self.base[len("http://"):].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=5)
        conn.request("POST", "/i/acme-studio", body=b"{}", headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read()
        self.assertEqual(resp.status, 404)
        self.assertIn(b"/i/<id>/api/", body)

    def test_one_request_reads_the_registry_once(self):
        real = store.instances
        with mock.patch.object(store, "instances", side_effect=real) as read:
            self.assertEqual(self.req("/i/acme-studio/api/team", email="ann@example.com")[0], 200)
            self.assertEqual(self.req("/", email="pat@example.com")[0], 302)  # walks every instance for the first one
        self.assertEqual(read.call_count, 2)  # one read per request, the page walk included

    def test_the_redirects_keep_only_what_the_request_sent(self):
        host, port = self.base[len("http://"):].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=5)
        for path, want in (("/i/acme-studio", "/i/acme-studio/"), ("/i/acme-studio?x=1", "/i/acme-studio/?x=1"),
                           ("/i/acme-studio?k=abc", "/i/acme-studio/?k=abc")):
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            self.assertEqual((resp.status, resp.getheader("Location")), (302, want), path)  # relative, never another host
        conn.request("GET", f"/?k={self.key}")  # the root with the key serves the page, as before: no redirect
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 200)

    def test_an_instance_without_a_slash_redirects_to_the_page_url(self):
        for who in ({"email": "pat@example.com"}, {"email": "stranger@example.com"}, {}):  # nothing to hide: same for all
            self.assertEqual(self.req("/i/acme-studio", **who), (302, b""))
        host, port = self.base[len("http://"):].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=5)
        conn.request("GET", "/i/acme-studio?k=abc&x=1")
        resp = conn.getresponse()
        resp.read()
        self.assertEqual((resp.status, resp.getheader("Location")), (302, "/i/acme-studio/?k=abc&x=1"))
        conn.request("GET", "/i/nope")
        resp = conn.getresponse()
        resp.read()
        self.assertEqual((resp.status, resp.getheader("Location")), (302, "/i/nope/"))  # the same for an id that does not exist

    def service(self, path, body=None):
        """A request with an Access service token: a login with no email."""
        h = tunnel(token(None, aud="aud-1"))
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            h["Content-Type"] = "application/json"
        try:
            with urllib.request.build_opener(NoRedirect).open(urllib.request.Request(self.base + path, data=data, headers=h), timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_service_token_posts_to_machine_routes_only_and_cannot_enumerate_instances(self):
        role = (403, {"error": team.SERVICE_REFUSAL, "refused": "role"})
        for iid in ("acme-studio", "main", "nope"):  # a route it may not post to: the same answer on every id
            self.assertEqual(self.service(f"/i/{iid}/api/answers", {"d1": {"choice": "a"}}), role, iid)
            self.assertEqual(self.service(f"/i/{iid}/api/team", {"action": "add"}), role, iid)
            self.assertEqual(self.service(f"/i/{iid}/api/team"), (403, {"error": team.SERVICE_REFUSAL}), iid)  # reads too
        # the routes it may post to are the machine's: they run at instance #1, and on any other id the answer is
        # the same, whether the instance exists or not
        code, out = self.service("/i/main/api/machines/m1/agents", {"agents": []})
        self.assertEqual((code, out["error"]), (403, "unknown machine or bad token"))
        self.assertNotEqual(self.service("/api/alerts", {"heartbeat": None})[1].get("refused"), "instance")
        for iid in ("acme-studio", "nope"):
            for route in ("/api/machines/m1/agents", "/api/alerts"):
                self.assertEqual(self.service(f"/i/{iid}{route}", {"agents": []}), (403, serve.INSTANCE_REFUSAL), (iid, route))
            self.assertEqual(self.service(f"/i/{iid}/api/assign", {"x": 1}), role, iid)  # a route it may never use: the role answer
        with store.bind(self.homes["main"]):
            self.assertEqual(store.read("answers.json", {}), {})

    def test_a_caller_with_no_email_gets_no_instances_and_no_crash(self):
        """A service token is a login with no email, and a prototype-token holder has none either: the picker lists
        nothing for them, and nothing in the answer shows an instance."""
        for who in (team.SERVICE, team.NOBODY):
            self.assertEqual(serve.instances_data(who, "main"), {"instances": [], "current": "main"})
        for iid in ("main", "acme-studio", "nope"):  # over HTTP the service token is refused before the route: reads too
            self.assertEqual(self.service(f"/i/{iid}/api/instances"), (403, {"error": team.SERVICE_REFUSAL}), iid)
        self.assertEqual(self.service("/api/instances"), (403, {"error": team.SERVICE_REFUSAL}))

    def test_a_member_and_the_key_holder_are_told_a_route_is_not_here_and_a_service_token_is_not(self):
        """_gate: a machine route on an added instance answers ROUTE_REFUSAL to someone who knows the instance, and
        INSTANCE_REFUSAL (the answer for an id that does not exist) to a service token, which must not learn it."""
        body = {"x": 1}
        self.assertEqual(self.req("/i/acme-studio/api/assign", body, email="ann@example.com"), (403, json.dumps(serve.ROUTE_REFUSAL).encode()))
        self.assertEqual(self.req(f"/i/acme-studio/api/assign?k={self.key}", body), (403, json.dumps(serve.ROUTE_REFUSAL).encode()))
        self.assertEqual(self.service("/i/acme-studio/api/alerts", {"heartbeat": None}), (403, serve.INSTANCE_REFUSAL))
        self.assertEqual(self.service("/i/nope/api/alerts", {"heartbeat": None}), (403, serve.INSTANCE_REFUSAL))
        self.assertNotEqual(serve.ROUTE_REFUSAL, serve.INSTANCE_REFUSAL)

    def test_a_member_runs_every_route_of_their_own_instance(self):
        """Routes run in multi-instance mode too: none fails with a 500 or shows instance #1's data."""
        for path in self.GET_PATHS:
            code, body = self.req("/i/acme-studio" + path, email="ann@example.com")
            self.assertNotEqual(code, 500, f"{path}: {body[:200]}")
            for mark in self.marks["main"]:
                self.assertNotIn(mark.encode(), body, path)
            if not serve.instance_allowed("GET", path.split("?")[0]):
                self.assertEqual(code, 403, path)

    def member_ids(self, email):
        """The instances a login belongs to, computed as the gate does. GET /api/instances answers with this list.
        TODO: once P2 lands, ask GET /api/instances instead of copying the gate."""
        out = []
        for iid in store.instances():
            with store.bind(store.instance_dir(iid), iid):
                if (w := team.person(email)).id or w.owner:
                    out.append(iid)
        return out

    def test_c5_an_invite_is_for_that_instance_only(self):
        """ann invites a new address to Acme Studio as a member: it shows there as invited, it is not on Demo's team,
        and the address is refused on Demo."""
        code, body = self.req("/i/acme-studio/api/team", {"action": "invite", "email": "new@example.com", "name": "Newbie", "role": "member"}, email="ann@example.com")
        self.assertEqual(code, 200, body)
        invite = json.loads(body)["invite"]
        self.assertEqual(invite, {"mailed": False})  # no mailer in this home: the screen shows the link
        people = json.loads(self.req("/i/acme-studio/api/team", email="ann@example.com")[1])["people"]
        new = next(p for p in people if p["email"] == "new@example.com")
        self.assertEqual((new["status"], new["role"]), ("invited", "member"))
        demo = json.loads(self.req("/i/main/api/team", email="olive@example.com")[1])["people"]
        self.assertNotIn("new@example.com", [p["email"] for p in demo])
        self.assert_refused(self.req("/i/main/api/team", email="new@example.com"), self.marks["main"], "the invitee on Demo")
        self.assert_refused(self.req("/i/main/", email="new@example.com"), self.marks["main"], "the invitee on Demo")
        self.assertEqual(self.member_ids("new@example.com"), ["acme-studio"])
        self.assertEqual(self.req("/i/acme-studio/", email="new@example.com")[0], 200)  # the first request: in, and active
        with store.bind(self.homes["acme-studio"]):
            self.assertEqual(config.get(f"team.people.{new['id']}.status"), "active")

    def test_a_member_sends_on_an_added_instance_and_nothing_reaches_instance_1_or_a_thread(self):
        """pat (member, PM of ds) sends d1 to ann's instance-mate; the item changes in acme's inbox only. A worker send
        by the owner is refused there, and reads no T3 data."""
        with store.bind(self.homes["acme-studio"]):
            cfg = config.load()
            cfg["team"]["people"]["pat"]["projects"] = {"ds": "pm"}
            cfg["team"]["people"]["vic"] = {"name": "MARK-acme-studio-vic", "email": "vic@example.com", "role": "viewer"}
            store.write("config.json", cfg)
            box = store.inbox()
            box["items"][0].update(kind="action", for_pm=True)
            store.write("inbox.json", box)
        with store.bind(self.homes["main"]):
            main_inbox = store.read("inbox.json", None)
        with mock.patch.object(t3, "connect") as t3_read, \
                mock.patch.object(relay, "trigger_delivery_async") as wake:
            code, body = self.req("/i/acme-studio/api/inbox/send", {"item": "d1", "to": {"type": "person", "id": "vic"}}, email="pat@example.com")
            self.assertEqual(code, 200, body)
            self.assertIs(json.loads(body)["state"]["delegation"]["readOnly"], True)
            code, body = self.req("/i/acme-studio/api/inbox/takeback", {"item": "d1"}, email="ann@example.com")
            self.assertEqual(code, 200, body)
            code, body = self.req("/i/acme-studio/api/inbox/send", {"item": "d1", "to": {"type": "worker", "id": "fix-lane"}}, email="ann@example.com")
            self.assertEqual((code, json.loads(body)["error"]), (400, "workers are not available on this instance yet"))
        wake.assert_not_called()
        t3_read.assert_not_called()  # an added instance reads no T3 data
        with store.bind(self.homes["acme-studio"]):
            self.assertNotIn("delegation", store.inbox()["items"][0])  # taken back, and the worker send changed nothing
            self.assertEqual(store.read("relay.json", None), None)  # nothing was queued for a thread
        with store.bind(self.homes["main"]):
            self.assertEqual(store.read("inbox.json", None), main_inbox)
        # a member of acme has no say on Demo's inbox
        self.assert_refused(self.req("/i/main/api/inbox/send", {"item": "d1", "to": {"type": "person", "id": "dan"}}, email="pat@example.com"),
                            self.marks["main"], "send on Demo")

    SENT = {"to": {"type": "person", "id": "pat"}, "by": "ann", "note": "", "sentAt": "2026-01-01T08:00:00Z",
            "timeoutH": 24, "status": "waiting"}

    def expire(self, home):
        with store.bind(home):
            box = store.inbox()
            box["items"][0].update(kind="action", delegation=dict(self.SENT))
            store.write("inbox.json", box)

    def sweep(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {"FACTORY_HOME": self.homes["main"]}):
            code = cli.main(["--json", "inbox", "sweep"])
        return code, (json.loads(out.getvalue())["returned"] if out.getvalue().strip() else None), err.getvalue()

    def test_the_sweep_returns_an_expired_send_on_every_instance_and_only_its_own_inbox(self):
        self.expire(self.homes["main"])
        self.expire(self.homes["acme-studio"])
        code, returned, _ = self.sweep()
        self.assertEqual((code, sorted(returned)), (0, ["acme-studio/d1", "d1"]))
        for home in self.homes.values():
            with store.bind(home):
                it = store.inbox()["items"][0]
            self.assertNotIn("delegation", it)
            self.assertEqual((it["returned"]["why"], it["returned"]["who"]), ("noanswer", {"type": "person", "id": "pat"}))

    def test_the_sweep_leaves_instance_1_alone_when_only_an_added_instance_has_an_expired_send(self):
        self.expire(self.homes["acme-studio"])
        before = {k: v for k, v in tree(self.homes["main"]).items() if not k.startswith("instances")}
        code, returned, _ = self.sweep()
        self.assertEqual((code, returned), (0, ["acme-studio/d1"]))
        after = {k: v for k, v in tree(self.homes["main"]).items() if not k.startswith("instances")}
        self.assertEqual(after.keys(), before.keys())
        self.assertEqual([k for k in after if after[k] != before[k]], ["events.jsonl"])  # only the CLI's own log line

    def test_one_broken_instance_does_not_stop_the_sweep_of_the_others(self):
        root = self.tmp.name
        for iid in ("a-bad", "b-good"):
            home = os.path.join(root, "instances", iid)
            with store.bind(home):
                store.mkdir(home)
                store.write("config.json", {"team": {"people": {"ann": {"name": "Ann", "email": "ann@example.com", "role": "owner"}}}})
                store.write("inbox.json", {"seq": 1, "resolved": [], "items": [{"id": "d1", "project": "ds", "kind": "action", "title": "t", "options": [["a", "A"]]}]})
        reg = {"version": 1, "instances": {  # the broken one is listed before main
            "a-bad": {"name": "A", "dir": "instances/a-bad"}, "main": {"name": "Demo", "dir": ".", "primary": True},
            "b-good": {"name": "B", "dir": "instances/b-good"}}}
        with open(os.path.join(root, "instances.json"), "w") as f:
            json.dump(reg, f)
        with open(os.path.join(root, "instances", "a-bad", "inbox.json"), "w") as f:
            f.write("{not json")
        self.expire(self.homes["main"])
        self.expire(os.path.join(root, "instances", "b-good"))
        code, returned, err = self.sweep()
        self.assertEqual((code, sorted(returned)), (1, ["b-good/d1", "d1"]))
        self.assertTrue(err.startswith("a-bad: "), err)

    def test_a_sweep_that_raises_a_keyerror_on_one_instance_does_not_stop_the_others(self):
        self.expire(self.homes["main"])
        self.expire(self.homes["acme-studio"])
        real = delegate.sweep

        def sweep():
            if store.home() == self.homes["main"]:
                raise KeyError("to")  # a hand-edited file the sweep did not expect
            return real()

        with mock.patch.object(delegate, "sweep", side_effect=sweep):
            code, returned, err = self.sweep()
        self.assertEqual((code, returned), (1, ["acme-studio/d1"]))
        self.assertTrue(err.startswith("main: "), err)

    def test_a_failed_sweep_prints_where_it_failed(self):
        self.expire(self.homes["acme-studio"])

        def boom():
            raise TypeError("unsupported operand")

        with mock.patch.object(delegate, "sweep", side_effect=boom):
            code, _, err = self.sweep()
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("main: unsupported operand\nTraceback (most recent call last):"), err)
        self.assertIn("TypeError: unsupported operand", err)
        self.assertIn("in boom", err)
        self.assertIn("acme-studio: unsupported operand\nTraceback", err)  # one block per instance

    def test_the_sweep_does_not_recreate_the_folder_of_a_deleted_instance(self):
        shutil.rmtree(self.homes["acme-studio"])
        code, returned, err = self.sweep()
        self.assertEqual((code, returned, err), (0, [], ""))
        self.assertFalse(os.path.exists(self.homes["acme-studio"]))

    def test_an_invite_mail_links_to_the_instances_own_page(self):
        for iid, who, link in (("main", "olive@example.com", "https://dash.example.com/ "), ("acme-studio", "ann@example.com", "https://dash.example.com/i/acme-studio/ ")):
            with store.bind(self.homes[iid]):
                cfg = config.load()
                cfg["notify"] = {"url": "https://dash.example.com", "from": "factory@example.com"}
                store.write("config.json", cfg)
            with mock.patch.object(notify, "_settings", return_value=("sendgrid", "factory@example.com", "k")), \
                    mock.patch.object(notify, "_post") as post:
                code, body = self.req(f"/i/{iid}/api/team", {"action": "invite", "email": f"new-{iid}@example.com", "name": "New"}, email=who)
            self.assertEqual((code, json.loads(body)["invite"]), (200, {"mailed": True}), iid)
            self.assertIn(link, post.call_args.args[2]["content"][0]["value"] + " ", iid)
        for iid in self.homes:  # each instance keeps its own record, and only of its own invites
            with store.bind(self.homes[iid]):
                self.assertEqual(list(store.read("invite-mail.json", {})), [f"new-{iid}@example.com"])

    def test_c6_a_removed_person_loses_the_instance_and_what_was_sent_to_them(self):
        """ann removes pat from Acme Studio: pat is refused there, the instance leaves pat's list, the item that was with
        pat is back with the owner. Demo is untouched."""
        sent = {"to": {"type": "person", "id": "pat"}, "by": "ann", "note": "", "sentAt": "2026-12-25T08:00:00Z",
                "timeoutH": 24, "status": "waiting"}
        with store.bind(self.homes["acme-studio"]):
            box = store.inbox()
            box["items"][0]["delegation"] = sent
            store.write("inbox.json", box)
        self.assertEqual(self.member_ids("pat@example.com"), ["acme-studio"])
        self.assertEqual(self.req("/i/acme-studio/", email="pat@example.com")[0], 200)
        code, body = self.req("/i/acme-studio/api/team", {"action": "remove", "person": "pat", "was": {}, "takeover": {}}, email="ann@example.com")
        self.assertEqual(code, 200, body)
        self.assertEqual(self.member_ids("pat@example.com"), [])
        for path in ("/", "/api/team", "/api/inbox/open", "/api/events"):
            self.assert_refused(self.req("/i/acme-studio" + path, email="pat@example.com"), self.marks["acme-studio"], path)
        self.assert_refused(self.req("/", email="pat@example.com"), self.marks["acme-studio"], "the bare page has nowhere to send them")
        with store.bind(self.homes["acme-studio"]):
            item = store.inbox()["items"][0]
        self.assertNotIn("delegation", item)
        self.assertIn("person removed", item["history"][-1]["text"])
        self.assertEqual(self.member_ids("dan@example.com"), ["main"])

    def test_a_missing_key_does_not_say_which_instances_exist(self):
        known, unknown = self.req("/i/acme-studio/api/team"), self.req("/i/nope/api/team")
        self.assertEqual(known, unknown)
        self.assertEqual(self.req("/i/acme-studio/")[0], self.req("/i/nope/")[0])
        self.assertEqual(self.req("/i/nope/api/team?k=" + self.key)[0], 403)  # with the key, the real answer

    def test_a_broken_registry_does_not_list_ids(self):
        write_registry(self.tmp.name, {"evil": {"name": "x", "dir": "../x"}})
        code, body = self.req("/i/acme-studio/", email="ann@example.com")
        self.assertEqual(code, 500)
        self.assertNotIn(b"evil", body)
        self.assertNotIn(b"acme", body)

    def test_deleting_the_registry_needs_a_restart(self):
        self.assertEqual(self.req("/i/acme-studio/", email="ann@example.com")[0], 200)
        self.assertTrue(store.REQUIRE_BOUND)
        os.remove(os.path.join(self.tmp.name, "instances.json"))
        code, body = self.req("/?k=" + self.key)
        self.assertEqual(code, 500)  # never a silent fall back to instance #1
        self.assertIn(b"restart", body)
        self.assertTrue(store.REQUIRE_BOUND)  # one-way within the process

    def test_run_starts_with_a_registry(self):
        """serve.run() reads the key path from the machine home, not from an unbound request."""
        with mock.patch.object(serve, "ThreadingHTTPServer") as srv, mock.patch.object(serve, "warm_pm"), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            serve.run(0)
        srv.return_value.serve_forever.assert_called_once()
        self.assertTrue(store.REQUIRE_BOUND)
        self.assertIn(os.path.join(self.tmp.name, ".key"), err.getvalue())

    def test_one_instance_mode_ignores_the_prefix(self):
        os.remove(os.path.join(self.tmp.name, "instances.json"))
        self.assertEqual(self.req("/?k=" + self.key), (200, b"<p>MARK-main-page</p>"))
        self.assertEqual(self.req("/i/acme-studio/?k=" + self.key)[0], 404)


if __name__ == "__main__":
    unittest.main()
