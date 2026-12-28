import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import build, cli, config, levels, office_public, serve, sources, store, t3
from tests.test_supervisor import make_fake_t3_db

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)


def add_products():
    for key in ("shop", "b"):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", key, "--name", key.title()])


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class ProtoCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        config.set_value("proto.gate", "false", as_json=True)
        add_products()

    def tearDown(self):
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, _, err = run(*argv)
        self.assertEqual(code, 1)
        return err

    def _html(self, name="p.html"):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w") as f:
            f.write("<!doctype html><p>proto</p>")
        return p

    def test_add_twice_v2_supersedes_v1(self):
        f = self._html()
        v1 = self.ok("proto", "add", "--product", "shop", "--feature", "Pay link", "--file", f)
        self.assertEqual((v1["v"], v1["status"]), (1, "waiting"))
        v2 = self.ok("proto", "add", "--product", "shop", "--feature", "Pay link", "--file", f)
        self.assertEqual(v2["v"], 2)
        protos = store.protos()
        self.assertEqual(len(protos), 1)
        p = protos[0]
        self.assertEqual(p["id"], "shop-pay-link")
        self.assertEqual([v["v"] for v in p["versions"]], [2, 1])
        self.assertEqual(p["versions"][0]["status"], "waiting")
        self.assertEqual(p["versions"][1]["status"], "superseded")
        self.assertTrue(os.path.exists(store.path("protos", "shop-pay-link", "v1.html")))
        self.assertTrue(os.path.exists(store.path("protos", "shop-pay-link", "v2.html")))

    def test_bad_file_refused(self):
        self.assertIn("no such file", self.fails("proto", "add", "--product", "b", "--feature", "f",
                                                  "--file", os.path.join(self.tmp.name, "nope.html")))
        txt = os.path.join(self.tmp.name, "not-html.txt")
        with open(txt, "w") as f:
            f.write("hi")
        self.assertIn("not a .html", self.fails("proto", "add", "--product", "b", "--feature", "f", "--file", txt))

    def test_unknown_product_and_id_collision_refused(self):
        f = self._html()
        self.assertIn("no product 'nope'", self.fails("proto", "add", "--product", "nope", "--feature", "f", "--file", f))
        self.assertIn("latin letter", self.fails("proto", "add", "--product", "b", "--feature", "支付", "--file", f))
        added = self.ok("proto", "add", "--product", "shop", "--feature", "Pay link", "--file", f)
        self.assertEqual(added["id"], "shop-pay-link")
        # same slug, different feature: refused, the first prototype keeps its waiting version
        self.assertIn("already shop", self.fails("proto", "add", "--product", "shop", "--feature", "pay-link", "--file", f))
        self.assertEqual([v["status"] for v in store.protos()[0]["versions"]], ["waiting"])

    def test_non_utf8_file_refused(self):
        p = os.path.join(self.tmp.name, "bin.html")
        with open(p, "wb") as f:
            f.write(b"\xff\xfe<p>")
        self.assertIn("not UTF-8", self.fails("proto", "add", "--product", "b", "--feature", "f", "--file", p))

    def test_built_marks_validated_version(self):
        f = self._html()
        self.ok("proto", "add", "--product", "b", "--feature", "f", "--file", f)
        self.assertIn("not validated", self.fails("proto", "built", "b-f", "--pr", "1"))
        code, body = serve.save_proto({"id": "b-f", "v": 1, "action": "validate"})
        self.assertEqual(code, 200)
        self.assertFalse(body["delivered"])  # no thread
        v = self.ok("proto", "built", "b-f", "--pr", "12")
        self.assertEqual((v["status"], v["pr"]), ("built", 12))

    def test_built_marks_newest_validated_version_under_waiting_v2(self):
        f = self._html()
        self.ok("proto", "add", "--product", "b", "--feature", "f", "--file", f)
        code, body = serve.save_proto({"id": "b-f", "v": 1, "action": "validate"})
        self.assertEqual(code, 200)
        self.ok("proto", "add", "--product", "b", "--feature", "f", "--file", f)
        protos = store.protos()
        self.assertEqual([v["status"] for v in protos[0]["versions"]], ["waiting", "validated"])
        v = self.ok("proto", "built", "b-f", "--pr", "42")
        self.assertEqual((v["v"], v["status"], v["pr"]), (1, "built", 42))
        protos = store.protos()
        self.assertEqual([v["status"] for v in protos[0]["versions"]], ["waiting", "built"])
        # v2 validated and built: a retry must fail, not reach back to the old validated v1
        self.ok("proto", "add", "--product", "b", "--feature", "f", "--file", f)
        self.assertEqual(serve.save_proto({"id": "b-f", "v": 3, "action": "validate"})[0], 200)
        self.ok("proto", "built", "b-f", "--pr", "43")
        self.assertIn("v3 is built, not validated", self.fails("proto", "built", "b-f", "--pr", "43"))


class ProtoServeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        db = os.path.join(self.tmp.name, "statev2.sqlite")  # never the host's T3: an empty, readable one
        make_fake_t3_db(db)
        env = mock.patch.dict(os.environ, {"FACTORY_T3_DB": db})
        env.start()
        self.addCleanup(env.stop)
        config.set_value("proto.gate", "false", as_json=True)
        add_products()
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
        h = {"Sec-Fetch-Site": "same-origin"}
        if data is not None:
            h["Content-Type"] = "application/json"
        if headers:
            h.update(headers)
        r = urllib.request.Request(self.base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def _add(self, thread=None, feature="Pay link"):
        p = os.path.join(self.tmp.name, "p.html")
        with open(p, "w") as f:
            f.write("<!doctype html><p>proto</p>")
        argv = ["proto", "add", "--product", "shop", "--feature", feature, "--file", p]
        if thread:
            argv += ["--thread", thread]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", *argv])
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_serve_csp_and_path_guard(self):
        self._add()
        # a real file outside protos/: a loosened path pattern would serve it
        store.write_text("other/v1.html", "<p>secret</p>")
        k = "?k=" + self.key
        code, body, headers = self.req("/protos/shop-pay-link/v1.html" + k)
        self.assertEqual(code, 200)
        self.assertIn("sandbox allow-scripts", headers["Content-Security-Policy"])
        for bad in ("/protos/../other/v1.html", "/protos/%2e%2e/other/v1.html", "/protos/shop-pay-link/../../other/v1.html",
                    "/protos/shop-pay-link/vx.html", "/protos/FOO/v1.html", "/protos/a.b/v1.html",
                    "/protos/shop-pay-link/v1.html/extra", "/protos/shop-pay-link/v2.html"):
            code, body, _ = self.req(bad + k)
            self.assertIn(code, (400, 404), bad)
            self.assertNotIn(b"secret", body, bad)

    def test_file_token_opens_only_its_file_never_the_api(self):
        self._add()
        self._add(feature="Other")
        t = store.proto_token("protos/shop-pay-link/v1.html")
        self.assertEqual(self.req("/protos/shop-pay-link/v1.html?t=" + t)[0], 200)
        self.assertEqual(self.req("/protos/shop-other/v1.html?t=" + t)[0], 401)
        self.assertEqual(self.req("/api/answers?t=" + t)[0], 403)
        self.assertEqual(self.req("/?t=" + t)[0], 401)

    def test_page_links_carry_the_file_token_not_the_key(self):
        self._add()
        with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(t3, "thread_handles", return_value={}):
            data = build.collect(NOW)
        v = data["protos"][0]["versions"][0]
        self.assertEqual(v["token"], store.proto_token("protos/shop-pay-link/v1.html"))
        self.assertNotIn(self.key, json.dumps(data["protos"]))

    def test_sendback_requires_reason(self):
        self._add()
        k = "?k=" + self.key
        code, body, _ = self.req("/api/protos" + k, {"id": "shop-pay-link", "v": 1, "action": "sendback", "reason": "  "})
        self.assertEqual(code, 400)
        self.assertIn("reason", json.loads(body)["error"])

    def test_validate_non_waiting_is_409(self):
        self._add()
        k = "?k=" + self.key
        self.assertEqual(self.req("/api/protos" + k, {"id": "shop-pay-link", "v": 1, "action": "validate"})[0], 200)
        code, body, _ = self.req("/api/protos" + k, {"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual(code, 409)
        # the stale page gets the current version back to redraw itself
        self.assertEqual(json.loads(body)["version"]["status"], "validated")

    def test_sendback_saves_reason_and_relays_it(self):
        self._add(thread="thread-1")
        with mock.patch("factory.relay.enqueue_message") as me, mock.patch("factory.relay.trigger_delivery_async"), \
             mock.patch("factory.relay.is_thread_live", return_value=True):
            code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "sendback", "reason": " too dense "})
        self.assertEqual(code, 200)
        v = store.protos()[0]["versions"][0]
        self.assertEqual((v["status"], v["sent_back_reason"]), ("sent-back", "too dense"))
        me.assert_called_once_with("thread-1", "Prototype Pay link v1: sent back: too dense")
        self.assertEqual(serve.save_proto({"id": "nope", "v": 1, "action": "validate"})[0], 404)
        self.assertEqual(serve.save_proto(["x"])[0], 400)
        self.assertEqual(serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "sendback", "reason": "x" * 2001})[0], 400)

    def test_decides_only_the_version_on_screen(self):
        self._add()
        self._add()  # an agent adds v2 while the page still shows v1
        code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual(code, 409)
        self.assertEqual(body["version"]["v"], 2)
        self.assertEqual([v["status"] for v in store.protos()[0]["versions"]], ["waiting", "superseded"])
        self.assertEqual(serve.save_proto({"id": "shop-pay-link", "action": "validate"})[0], 400)
        self.assertEqual(serve.save_proto({"id": "shop-pay-link", "v": True, "action": "validate"})[0], 400)

    def test_dead_or_subagent_thread_is_not_delivered(self):
        self._add(thread="ended-thread")
        with mock.patch("factory.relay.enqueue_message") as me:
            code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual((code, body["delivered"]), (200, False))
        self.assertIn("not in T3", body["why"])
        me.assert_not_called()
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "validated")

    def _send_back(self, thread, live, project=None):
        """Send back a fresh prototype with `live` the threads open in T3; returns (body, [(thread, text)])."""
        store.write("protos.json", [{"id": "shop-pay-link", "product": "shop", "feature": "Pay link", "project": project,
                                     "versions": [{"v": 1, "status": "waiting", "thread": thread}]}])
        sent = []
        with mock.patch("factory.relay.enqueue_message", side_effect=lambda t, x: sent.append((t, x))), \
             mock.patch("factory.relay.trigger_delivery_async"), \
             mock.patch("factory.relay.is_thread_live", side_effect=lambda t: t in live):
            code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "sendback", "reason": "too dense"})
        self.assertEqual(code, 200)
        return body, sent

    def _routes(self):
        store.save_project({"id": "pay", "product": "shop", "kind": "build", "name": "Pay", "feat": "", "prio": None,
                            "next": [], "prs": [], "match": [], "createdAt": NOW.isoformat(), "phases": [], "scopes": [],
                            "added": 0, "history": {}})
        store.write("config.json", {"pm": {"thread": "t-pm"}, "assign": {"dispatcher": "t-disp"}})

    def test_idle_original_thread_still_gets_the_note(self):
        body, sent = self._send_back("t-idle", ("t-idle",))
        self.assertEqual((body["to"], [t for t, _ in sent]), ("the agent", ["t-idle"]))

    def test_a_note_for_a_gone_agent_falls_back_in_order(self):
        self._routes()
        store.write("thread-projects.json", {"t-old": "pay", "t-new": "pay", "t-gone": "pay"})
        store.write("autopilot.json", {"paused": False, "projects": {"pay": {
            "thread": "t-auto", "goal": "g", "every_hours": 3, "max_per_day": 1, "enabled": True}}})
        live = ["t-auto", "t-old", "t-new", "t-pm", "t-disp"]
        for to, who in (("t-auto", "the project's thread"), ("t-new", "the project's thread"),
                        ("t-old", "the project's thread"), ("t-pm", "the PM agent"), ("t-disp", "the dispatcher")):
            body, sent = self._send_back("t-gone", live, project="pay")
            self.assertEqual((body["delivered"], body["to"], body["thread"], [t for t, _ in sent]), (True, who, to, [to]))
            for part in ("sent back: too dense", "prototype shop-pay-link (project pay)", "original agent (t-gone) is gone"):
                self.assertIn(part, sent[0][1])
            live.remove(to)
        body, sent = self._send_back("t-gone", live, project="pay")
        self.assertEqual((body["delivered"], sent), (False, []))
        self.assertIn("dispatcher can take it", body["why"])
        self.assertEqual(store.protos()[0]["versions"][0]["sent_back_reason"], "too dense")

    def test_no_thread_and_subagent_thread_fall_back(self):
        self._routes()
        for thread, said in ((None, "No original agent thread is recorded"), ("thread:provider:x", "(thread:provider:x) is gone")):
            body, sent = self._send_back(thread, ("t-pm", "thread:provider:x"))
            self.assertEqual((body["to"], [t for t, _ in sent]), ("the PM agent", ["t-pm"]), thread)
            self.assertIn(said, sent[0][1])
        self.assertIn("(project none)", sent[0][1])

    def _feature(self, at=2, cur="wait", **kw):
        store.write("features/f1.json", {"id": "f1", "idea": "Pay link", "product": "shop", "project": "pay",
                                         "proto_id": "shop-pay-link", "at": at, "cur": cur, **kw})

    def test_a_feature_takes_its_own_prototype_from_here(self):
        self._routes()
        self._feature()
        for thread in (None, "t-feat"):  # a live version thread gets nothing either: the feature sends to its own run
            body, sent = self._send_back(thread, ("t-pm", "t-feat"))
            self.assertEqual((body["delivered"], body["feature"], body["why"], body["waits"], sent),
                             (False, "f1", "feature f1 takes it from here", False, []), thread)

    def test_a_held_feature_says_what_has_to_end(self):
        self._routes()
        self._feature()
        store.write("autopilot.json", {"paused": True, "projects": {}})
        body, _ = self._send_back(None, ())
        self.assertEqual((body["waits"], body["why"]),
                         (True, "feature f1 takes it from here when autopilot is no longer paused"))
        store.write("autopilot.json", {"paused": False, "projects": {}})
        levels.set_level("send-agent", "off", by="owner")
        body, _ = self._send_back(None, ())
        self.assertEqual(body["why"], "feature f1 takes it from here when the send-agent level is no longer off")

    def test_a_failed_feature_owns_nothing_and_is_named(self):
        self._routes()
        self._feature(cur="fail")
        for thread, live, to in ((None, ("t-pm",), "t-pm"), ("t-own", ("t-own",), "t-own")):
            body, sent = self._send_back(thread, live)
            self.assertEqual((body["delivered"], [t for t, _ in sent]), (True, [to]))
            self.assertIn("Its feature f1 failed: Retry on its page.", sent[0][1])
        body, _ = self._send_back(None, ())
        self.assertIn("feature f1 failed: Retry on its page", body["why"])

    def test_a_malformed_feature_record_loses_no_note(self):
        self._routes()
        self._feature(at=5, idea=7, proto_id="other")
        body, sent = self._send_back("t-gone", ("t-pm",))
        self.assertEqual((body["delivered"], [t for t, _ in sent]), (True, ["t-pm"]))

    def test_a_stopped_or_relaunched_thread_never_gets_the_note(self):
        self._routes()
        for act in ("stopped", "relaunched"):
            store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "threads": {"t-old": {"act": act, "at": NOW.isoformat()}}})
            body, sent = self._send_back("t-old", ("t-old", "t-pm"))
            self.assertEqual((body["to"], [t for t, _ in sent]), ("the PM agent", ["t-pm"]), act)

    def test_who_got_the_decision_is_recorded_on_the_version(self):
        self._routes()
        body, _ = self._send_back("t-gone", ("t-pm",))
        handed = store.protos()[0]["versions"][0]["handed"]
        self.assertEqual((handed["thread"], body["version"]["handed"]), ("t-pm", handed))
        self._send_back("t-gone", ())
        self.assertNotIn("handed", store.protos()[0]["versions"][0])
        store.save_protos([{**store.protos()[0], "versions": [{**store.protos()[0]["versions"][0], "handed": handed}]}])
        feed = office_public.build_public_feed(build.public_view({"protos": store.protos(), "products": {}, "builtAt": NOW.isoformat()}), "salt")
        self.assertNotIn("t-pm", json.dumps(feed))

    def test_unreadable_t3_is_said_with_or_without_a_thread(self):
        self._routes()
        for thread in ("thread-1", None):
            store.write("protos.json", [{"id": "shop-pay-link", "product": "shop", "feature": "Pay link", "project": None,
                                         "versions": [{"v": 1, "status": "waiting", "thread": thread}]}])
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": os.path.join(self.tmp.name, "gone.sqlite")}):
                code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "validate"})
            self.assertEqual((code, body["delivered"], body["why"]), (200, False, "message not queued (FactoryError)"), thread)
            v = store.protos()[0]["versions"][0]
            self.assertEqual((v["status"], "handed" in v), ("validated", False))

    def test_a_feature_past_the_prototype_stage_does_not_swallow_the_note(self):
        self._add()
        store.write("features/f1.json", {"id": "f1", "idea": "x", "product": "shop", "project": "p", "at": 3, "cur": "run",
                                         "proto_id": "shop-pay-link"})
        with mock.patch.object(serve, "proto_route", return_value=("t-x", "the agent", [])), \
             mock.patch("factory.relay.enqueue_message") as q, mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "sendback", "reason": "too dense"})
        self.assertTrue(body["delivered"])
        self.assertIn("too dense", q.call_args[0][1])

    def test_relay_failure_keeps_decision_and_says_so(self):
        self._add(thread="thread-1")
        with mock.patch("factory.relay.enqueue_message", side_effect=store.FactoryError("outbox corrupt")), \
             mock.patch("factory.relay.is_thread_live", return_value=True):
            code, body = serve.save_proto({"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual(code, 200)
        self.assertFalse(body["delivered"])
        self.assertIn("not queued", body["why"])
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "validated")

    def test_validate_no_thread_delivered_false(self):
        self._add()
        k = "?k=" + self.key
        code, body, _ = self.req("/api/protos" + k, {"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual(code, 200)
        b = json.loads(body)
        self.assertEqual(b["delivered"], False)
        self.assertTrue(b["why"].startswith("not in T3"), b["why"])
        v = store.protos()[0]["versions"][0]
        self.assertEqual(v["status"], "validated")
        self.assertEqual(len(v["decisions"]), 1)
        self.assertTrue(v["decisions"][0].startswith("Validated on "))

    def test_validate_with_thread_queues_relay(self):
        self._add(thread="thread-1")
        k = "?k=" + self.key
        with mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async") as tr, \
             mock.patch("factory.relay.is_thread_live", side_effect=lambda t: t in ("-", "thread-1")):
            code, body, _ = self.req("/api/protos" + k, {"id": "shop-pay-link", "v": 1, "action": "validate"})
        self.assertEqual(code, 200)
        b = json.loads(body)
        self.assertTrue(b["delivered"])
        me.assert_called_once_with("thread-1", "Prototype Pay link v1: validated")
        tr.assert_called_once()


class ProtoBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        config.set_value("proto.gate", "false", as_json=True)

    def test_corrupt_protos_json_warns_and_still_builds(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
        store.write_text("protos.json", "{corrupt")
        with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(t3, "thread_handles", return_value={}):
            data = build.collect(NOW)
        self.assertTrue(any("protos.json" in w for w in data["warnings"]))
        self.assertEqual(data["protos"], [])
        self.assertIsNotNone(data["protoError"])
        out = build.render(data)
        self.assertTrue(data["written"])
        self.assertTrue(os.path.exists(out))
        with open(out, encoding="utf-8") as f:
            self.assertNotIn('"protoError": null', f.read())

    def test_wrong_shaped_protos_json_is_an_error_not_a_blank_page(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
        for bad in ("{}", "[null]", '[{"id": "x", "versions": "no"}]', '[{"id": "x", "versions": []}]',
                    '[{"id": "x", "versions": [{"status": "waiting"}]}]'):
            store.write_text("protos.json", bad)
            with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
                 mock.patch.object(build, "skills_data", return_value=[]), \
                 mock.patch.object(sources, "prs_for", return_value={}), \
                 mock.patch.object(t3, "thread_handles", return_value={}):
                data = build.collect(NOW)
            self.assertEqual(data["protos"], [], bad)
            self.assertIn("not a list of prototypes", data["protoError"], bad)

    def test_clean_protos_reach_the_page(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
        p = os.path.join(self.tmp.name, "p.html")
        with open(p, "w") as f:
            f.write("<!doctype html><p>x</p>")
        with mock.patch("sys.stdout"):
            cli.main(["proto", "add", "--product", "shop", "--feature", "Pay link", "--file", p])
        with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(t3, "thread_handles", return_value={}):
            data = build.collect(NOW)
        self.assertEqual(data["protoError"], None)
        self.assertEqual([x["id"] for x in data["protos"]], ["shop-pay-link"])

    def test_proto_drawer_and_rows_markup(self):
        with open("template/factory.html", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('sandbox="allow-scripts"', html)
        self.assertNotIn("allow-same-origin", html)
        self.assertIn('<span class="k">Path</span>', html)
        self.assertIn("data-pver", html)


if __name__ == "__main__":
    unittest.main()
