import contextlib
import http.server
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import board, cli, secrets, sources, store, sweep
from factory.store import FactoryError

NOW = datetime(2026, 10, 27, 14, 0, tzinfo=timezone.utc)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


def cand(source="sentry", repo="o/r", key="ABC-1", count=10, title="[Sentry] Boom", body="the body", last_seen="2026-10-27T12:00:00Z"):
    return {"source": source, "repo": repo, "key": key, "marker": f"factory-sweep: {source}:{key}",
            "count": count, "title": title, "body": body, "lastSeen": last_seen}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, _, err = run(*argv)
        self.assertEqual(code, 1)
        return err

    def set_secret(self, name, value):
        with mock.patch("sys.stdin", io.StringIO(value + "\n")):
            secrets.set_secret(name)

    def set_products(self):
        store.write("products.json", {"bk": {"name": "Acme", "repos": ["o/r", "o/r2"]}})


class SecretTest(Base):
    def test_secret_file_and_dir_modes(self):
        with mock.patch("sys.stdin", io.StringIO("sntrys_SECRET_VALUE_42\n")):
            code, obj, err = run("secret", "set", "sentry-token")
        self.assertEqual(code, 0, err)
        self.assertNotIn("SECRET_VALUE_42", err)
        self.assertNotIn("SECRET_VALUE_42", json.dumps(obj))
        p = store.path("secrets", "sentry-token")
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(store.path("secrets")).st_mode & 0o777, 0o700)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "sntrys_SECRET_VALUE_42")

    def test_no_command_prints_a_secret(self):
        self.set_secret("sentry-token", "sntrys_TOP_SECRET_99")
        self.set_secret("signoz-key", "SIGNOZ_HIDDEN_77")
        code, obj, err = run("secret", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["secrets"], ["sentry-token", "signoz-key"])
        blob = err + json.dumps(obj)
        self.assertNotIn("TOP_SECRET", blob)
        self.assertNotIn("HIDDEN", blob)
        self.assertNotIn("sntrys_", blob)

    def test_missing_secret_names_the_fix(self):
        with self.assertRaises(FactoryError) as cm:
            secrets.get_secret("sentry-token")
        self.assertIn("factory secret set sentry-token", str(cm.exception))

    def test_bad_secret_name_refused(self):
        with self.assertRaises(FactoryError):
            secrets.get_secret("a/b")

    def test_secret_with_newline_or_whitespace_refused(self):
        with mock.patch("sys.stdin", io.StringIO("sntrys_SECRET\nSECOND_LINE\n")):
            with self.assertRaises(FactoryError) as cm:
                secrets.set_secret("sentry-token")
            self.assertIn("paste the key on one line", str(cm.exception))

        with mock.patch("sys.stdin", io.StringIO("sntrys_SECRET WITH SPACES\n")):
            with self.assertRaises(FactoryError) as cm:
                secrets.set_secret("sentry-token")
            self.assertIn("paste the key on one line", str(cm.exception))

    def test_secret_bad_mode_refused(self):
        self.set_secret("sentry-token", "sntrys_VAL")
        p = store.path("secrets", "sentry-token")
        os.chmod(p, 0o644)
        with self.assertRaises(FactoryError) as cm:
            secrets.get_secret("sentry-token")
        self.assertIn("want 0o600", str(cm.exception))

    def test_secret_list_ignores_tmp(self):
        self.set_secret("sentry-token", "sntrys_VAL")
        store.write_text("secrets/test.tmp", "in-flight")
        names = secrets.list_secrets()
        self.assertIn("sentry-token", names)
        self.assertNotIn("test.tmp", names)


class ConfigTest(Base):
    def test_map_refuses_unknown_repo(self):
        self.set_products()
        err = self.fails("sweep", "map", "sentry", "web", "other/x")
        self.assertIn("not a product repo", err)
        self.ok("sweep", "map", "sentry", "web", "o/r")
        self.ok("sweep", "map", "signoz", "api", "o/r2")
        cfg = sweep.sweep()
        self.assertEqual(cfg["sentry"]["projects"], {"web": "o/r"})
        self.assertEqual(cfg["signoz"]["services"], {"api": "o/r2"})

    def test_config_set_parses_values(self):
        self.ok("sweep", "config", "set", "min_events", "3")
        self.assertEqual(sweep.sweep()["min_events"], 3)
        self.ok("sweep", "config", "set", "max_per_repo", "7")
        self.assertEqual(sweep.sweep()["max_per_repo"], 7)
        self.ok("sweep", "config", "set", "signoz.default_repo", "null")
        self.assertIsNone(sweep.sweep()["signoz"]["default_repo"])
        self.ok("sweep", "config", "set", "include_performance", "true")
        self.assertIs(sweep.sweep()["include_performance"], True)
        err = self.fails("sweep", "config", "set", "bogus", "x")
        self.assertIn("unknown sweep config key", err)
        err = self.fails("sweep", "config", "set", "min_events", "0")
        self.assertIn(">= 1", err)

    def test_base_url_requires_http(self):
        err = self.fails("sweep", "config", "set", "sentry.base_url", "example.com")
        self.assertIn("must start with http:// or https://", err)
        err = self.fails("sweep", "config", "set", "signoz.base_url", "example.com")
        self.assertIn("must start with http:// or https://", err)
        self.ok("sweep", "config", "set", "sentry.base_url", "https://sentry.example.com")
        self.assertEqual(sweep.sweep()["sentry"]["base_url"], "https://sentry.example.com")

        # Source check also refuses bad base_url
        bad_cfg = {"sentry": {"base_url": "ftp://bad", "org": "acme"}, "signoz": {"base_url": "ftp://bad"}}
        with self.assertRaises(FactoryError) as cm:
            sweep._sentry_conf(bad_cfg)
        self.assertIn("must start with http:// or https://", str(cm.exception))
        with self.assertRaises(FactoryError) as cm:
            sweep._signoz_conf(bad_cfg)
        self.assertIn("must start with http:// or https://", str(cm.exception))

    def test_shape_check_refuses_corrupt_config(self):
        store.write("sweep.json", {"min_events": "five"})
        with self.assertRaises(FactoryError):
            sweep.sweep()
        store.write("sweep.json", {"sentry": {"projects": [1, 2]}})
        with self.assertRaises(FactoryError):
            sweep.sweep()


class HttpSecurityTest(unittest.TestCase):
    def test_redirect_refused_and_credentials_not_sent(self):
        received_requests = []

        class TargetHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received_requests.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *a): pass

        target_server = http.server.HTTPServer(("127.0.0.1", 0), TargetHandler)
        target_server.timeout = 0.5
        target_port = target_server.server_port
        target_thread = threading.Thread(target=target_server.handle_request, daemon=True)
        target_thread.start()

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_port}/leak")
                self.end_headers()
            def log_message(self, *a): pass

        redirect_server = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
        redirect_server.timeout = 1.0
        redirect_port = redirect_server.server_port
        redirect_thread = threading.Thread(target=redirect_server.handle_request, daemon=True)
        redirect_thread.start()

        try:
            with self.assertRaises(FactoryError) as cm:
                sweep._request("GET", f"http://127.0.0.1:{redirect_port}/start",
                               headers={"Authorization": "Bearer secret_tok"})
            self.assertIn("refusing to send credentials", str(cm.exception))
            self.assertIn(f"127.0.0.1:{target_port}", str(cm.exception))
            # Wait briefly for target thread to complete or time out
            target_thread.join(timeout=1.0)
            self.assertEqual(received_requests, [])
        finally:
            redirect_server.server_close()
            target_server.server_close()

    def test_non_json_200_raises_clear_error(self):
        class HtmlHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body>Login to continue</body></html>")
            def log_message(self, *a): pass

        server = http.server.HTTPServer(("127.0.0.1", 0), HtmlHandler)
        server.timeout = 1.0
        port = server.server_port
        t = threading.Thread(target=server.handle_request, daemon=True)
        t.start()
        try:
            with self.assertRaises(FactoryError) as cm:
                sweep._json("GET", f"http://127.0.0.1:{port}/api", source="sentry")
            self.assertIn("sentry returned non-JSON (login page?)", str(cm.exception))
            t.join(timeout=1.0)
        finally:
            server.server_close()

    def test_link_next_host_check(self):
        base = "https://de.sentry.io"
        h_same = {"Link": '<https://de.sentry.io/next?cursor=2>; rel="next"; results="true"'}
        self.assertEqual(sweep._link_next(h_same, base_url=base), "https://de.sentry.io/next?cursor=2")

        h_diff = {"Link": '<https://attacker.example.com/next>; rel="next"; results="true"'}
        self.assertIsNone(sweep._link_next(h_diff, base_url=base))

        h_diff_scheme = {"Link": '<http://de.sentry.io/next>; rel="next"; results="true"'}
        self.assertIsNone(sweep._link_next(h_diff_scheme, base_url=base))


class SentryFilterTest(unittest.TestCase):
    def test_filter_rules(self):
        cfg = sweep.DEFAULT_SWEEP.copy()  # min_events 5, include_performance False
        base = {"stats": {"24h": [[0, 0]]}, "firstSeen": "2026-10-20T00:00:00Z", "substatus": "ongoing"}
        # performance skipped unless include_performance
        self.assertFalse(sweep.keep_sentry({**base, "issueCategory": "performance"}, cfg, NOW))
        self.assertFalse(sweep.keep_sentry({**base, "issueCategory": "cron"}, cfg, NOW))
        # min_events: busy keeps
        self.assertTrue(sweep.keep_sentry({**base, "issueCategory": "error", "stats": {"24h": [[0, 5]]}}, cfg, NOW))
        self.assertFalse(sweep.keep_sentry({**base, "issueCategory": "error", "stats": {"24h": [[0, 4]]}}, cfg, NOW))
        # new (firstSeen within 24h) keeps
        fresh = {**base, "issueCategory": "error", "firstSeen": (NOW - timedelta(hours=1)).isoformat()}
        self.assertTrue(sweep.keep_sentry(fresh, cfg, NOW))
        # regressed keeps
        self.assertTrue(sweep.keep_sentry({**base, "issueCategory": "error", "substatus": "regressed"}, cfg, NOW))
        # performance kept with include_performance
        perf = {**base, "issueCategory": "performance", "stats": {"24h": [[0, 9]]}}
        self.assertTrue(sweep.keep_sentry(perf, {**cfg, "include_performance": True}, NOW))

    def test_frames_last_exception_value_with_in_app(self):
        # Chained exceptions: second exception has in-app frames, third has none
        event = {"entries": [{"type": "exception", "data": {"values": [
            {"stacktrace": {"frames": [
                {"filename": "first.py", "function": "f1", "lineNo": 10, "inApp": True},
            ]}},
            {"stacktrace": {"frames": [
                {"filename": "second.py", "function": "f2", "lineNo": 20, "inApp": True},
                {"filename": "second.py", "function": "f3", "lineNo": 21, "inApp": True},
            ]}},
            {"stacktrace": {"frames": [
                {"filename": "lib.py", "function": "lib", "lineNo": 30, "inApp": False},
            ]}},
        ]}}]}
        self.assertEqual(sweep.sentry_frames(event), [
            {"filename": "second.py", "function": "f2", "lineNo": 20},
            {"filename": "second.py", "function": "f3", "lineNo": 21},
        ])


class PaginationTest(unittest.TestCase):
    def test_link_next(self):
        h = {"Link": '<https://x/next?cursor=2>; rel="next"; results="true"; cursor="2"'}
        self.assertEqual(sweep._link_next(h), "https://x/next?cursor=2")
        h = {"Link": '<https://x/next>; rel="next"; results="false"'}
        self.assertIsNone(sweep._link_next(h))
        self.assertIsNone(sweep._link_next({}))

    def test_stops_at_results_false(self):
        responses = iter([
            (200, {"Link": '<https://x/n2>; rel="next"; results="true"'}, [{"id": "a"}]),
            (200, {"Link": '<https://x/n3>; rel="next"; results="false"'}, [{"id": "b"}]),
        ])
        with mock.patch.object(sweep, "_json", side_effect=lambda *a, **k: next(responses)):
            issues = sweep._sentry_issues("https://x", "org", "proj", "tok")
        self.assertEqual([i["id"] for i in issues], ["a", "b"])

    def test_caps_at_five_pages(self):
        responses = iter([(200, {"Link": '<https://x/n>; rel="next"; results="true"'}, [{"id": i}])
                          for i in range(10)])
        with mock.patch.object(sweep, "_json", side_effect=lambda *a, **k: next(responses)):
            issues = sweep._sentry_issues("https://x", "org", "proj", "tok")
        self.assertEqual(len(issues), 5)


class SignozTest(unittest.TestCase):
    def _collect(self, groups, services=None, default_repo=None):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FACTORY_HOME"] = tmp
            self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
            store.write_text("secrets/signoz-key", "KEY")
            cfg = sweep.sweep()
            cfg["signoz"]["base_url"] = "https://signoz.example.com"
            cfg["signoz"]["services"] = services or {}
            cfg["signoz"]["default_repo"] = default_repo
            sweep.save_sweep(cfg)
            with mock.patch.object(sweep, "signoz_list", return_value=groups):
                return sweep.collect_signoz(sweep.sweep(), NOW)

    def test_mapping_and_default_repo(self):
        groups = [
            {"groupID": "g1", "serviceName": "api", "exceptionType": "ValueError",
             "exceptionMessage": "boom", "exceptionCount": 10},
            {"groupID": "g2", "serviceName": "worker", "exceptionType": "TypeError",
             "exceptionMessage": "x", "exceptionCount": 10},
        ]
        cands, unmapped = self._collect(groups, services={"api": "o/api"}, default_repo="o/default")
        self.assertEqual({c["repo"] for c in cands}, {"o/api", "o/default"})
        self.assertEqual(unmapped, [])
        worker = next(c for c in cands if c["key"] == "g2")
        self.assertEqual(worker["repo"], "o/default")

    def test_unmapped_service_reported(self):
        groups = [
            {"groupID": "g1", "serviceName": "api", "exceptionType": "ValueError",
             "exceptionMessage": "boom", "exceptionCount": 10},
            {"groupID": "g3", "serviceName": "ghost", "exceptionType": "X",
             "exceptionMessage": "", "exceptionCount": 10},
        ]
        cands, unmapped = self._collect(groups, services={"api": "o/api"}, default_repo=None)
        self.assertEqual({c["repo"] for c in cands}, {"o/api"})
        self.assertEqual(unmapped, ["ghost"])

    def test_signoz_frames(self):
        self.assertEqual(sweep.signoz_frames("a\n\nb\nc\nd\ne\nf\ng\nh\ni\nj"), ["a", "b", "c", "d", "e", "f", "g", "h"])

    def test_signoz_detail_and_body_timestamp(self):
        last_seen = "1765922494401205760"
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"exceptionStacktrace": "trace"})) as mj:
            res = sweep.signoz_detail("https://signoz.example.com", "KEY", "g123", last_seen)
        mj.assert_called_once_with(
            "GET",
            "https://signoz.example.com/api/v1/errorFromGroupID?groupID=g123&timestamp=1765922494401205760",
            headers={"SIGNOZ-API-KEY": "KEY"}, source="signoz")
        self.assertEqual(res, {"exceptionStacktrace": "trace"})

        # Issue link has &timestamp=<lastSeen ns>
        group = {"groupID": "g123", "serviceName": "api", "lastSeen": last_seen, "exceptionCount": 5}
        body = sweep.signoz_body(group, ["frame1"], "https://signoz.example.com")
        self.assertIn("Link: https://signoz.example.com/error-detail?groupId=g123&timestamp=1765922494401205760", body)
        self.assertTrue(body.endswith("factory-sweep: signoz:g123"))


def _trace_payload(span_id="sp-1", name="client.error", tags=None):
    tags = {} if tags is None else tags
    return [{
        "columns": ["SpanId", "Name", "TagsKeys", "TagsValues"],
        "events": [[span_id, name, list(tags.keys()), list(tags.values())]],
    }]


def _sentry_event(*names, url="https://example.test/en/products"):
    event = {"entries": [{"type": "exception", "data": {"values": [{"stacktrace": {"frames": [
        {"filename": n, "function": "x", "lineNo": 1, "inApp": True} for n in names]}}]}}]}
    if url:
        event["entries"].append({"type": "request", "data": {"url": url}})
    return event


class SentryForeignReasonTest(unittest.TestCase):
    def r(self, *names, url="https://example.test/en/products"):
        return sweep.sentry_foreign_reason(_sentry_event(*names, url=url))

    def test_page_document_anonymous_and_injected_frames_are_foreign(self):
        self.assertIsNotNone(self.r("app:///en/products"))
        self.assertIsNotNone(self.r("app:///en/products/?x=1"))
        self.assertIsNotNone(self.r("app:///", url="https://example.test/"))
        self.assertIsNotNone(self.r("<anonymous>", url=None))
        self.assertIsNotNone(self.r("app:///executors/a.js", "chrome-extension://x/b.js", url=None))

    def test_page_url_from_the_url_tag(self):
        for tags in ([{"key": "url", "value": "https://example.test/en/products?q=1"}],
                     [["level", "error"], ["url", "https://example.test/en/products"]]):
            event = _sentry_event("app:///en/products", url=None)
            event["tags"] = tags
            self.assertIsNotNone(sweep.sentry_foreign_reason(event), tags)

    def test_case_is_ignored_on_both_sides(self):
        self.assertIsNotNone(self.r("APP:///En/Explore", url="https://example.test/en/EXPLORE/"))

    def test_only_in_app_frames_are_judged(self):
        event = _sentry_event("<anonymous>")
        event["entries"][0]["data"]["values"][0]["stacktrace"]["frames"].append(
            {"filename": "node_modules/lib/index.js", "inApp": False})
        self.assertIsNotNone(sweep.sentry_foreign_reason(event))

    def test_our_frame_in_a_chained_cause_keeps_the_issue(self):
        event = _sentry_event("<anonymous>")
        values = event["entries"][0]["data"]["values"]
        values.insert(0, {"stacktrace": {"frames": [
            {"filename": "app:///_next/static/chunks/app.js", "inApp": True}]}})
        self.assertIsNone(sweep.sentry_foreign_reason(event))

    def test_malformed_event_is_kept(self):
        for event in ([], {"entries": [{"type": "request", "data": ["x"]}]},
                      dict(_sentry_event("app:///en/products", url=None), tags=[["url"]]),
                      _sentry_event("<anonymous>", url="http://[bad/x"),
                      {"entries": [{"type": "exception", "data": {"values": [
                          {"stacktrace": {"frames": [{"filename": 5, "inApp": True}]}}]}}]}):
            self.assertIsNone(sweep.sentry_foreign_reason(event), event)

    def test_one_script_of_ours_keeps_the_issue(self):
        self.assertIsNone(self.r("<anonymous>", "app:///_next/static/chunks/1.js?v=2"))
        self.assertIsNone(self.r("/var/task/server.py"))
        self.assertIsNone(self.r(*(["app:///en/products"] * 9 + ["app:///_next/a.js"])))

    def test_oldest_event_url(self):
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"id": "e"})) as get:
            self.assertEqual(sweep._sentry_event("https://sentry.example.com", "acme", "7", "t", "oldest"), {"id": "e"})
        self.assertTrue(get.call_args.args[1].endswith("/issues/7/events/oldest/"), get.call_args.args[1])

    def test_route_like_frames_other_than_the_page_are_kept(self):
        # extensionless bundles, the bare root and other routes are not the page document
        for name in ("app:///", "app:///_next/static/chunks/main", "app:///webpack-runtime", "app:///en/orders"):
            self.assertIsNone(self.r(name), name)
        # a short file name on the root page is not the page document
        self.assertIsNone(self.r("app.js", url="https://example.test/"))
        # without a page URL no route frame can be judged foreign
        self.assertIsNone(self.r("app:///en/products", url=None))

    def test_anything_not_positively_foreign_is_kept(self):
        for name in ("./src/components/Card.vue", "app/models/user.rb", "/app/main.go", "com/acme/Foo.java",
                     "app:///index.android.bundle", "package:myapp/main.dart", "", None,
                     "app:///_next/static/chunks/1.js#x", "webpack://_N_E/./src/app/page.tsx"):
            self.assertIsNone(self.r("<anonymous>", name), name)

    def test_control_characters_in_filenames_are_neutralised(self):
        reason = self.r("<anonymous>", "chrome-extension://x\nsentry o/r W-9: filed #1\x1b[2J")
        self.assertNotIn("\n", reason)
        self.assertNotIn("\x1b", reason)

    def test_no_frames_proves_nothing(self):
        self.assertIsNone(self.r())
        self.assertIsNone(sweep.sentry_foreign_reason({}))
        self.assertIsNone(sweep.sentry_foreign_reason(None))


class ForeignReasonTest(unittest.TestCase):
    def test_missing_or_blank_client_source_returns_reason(self):
        trace = _trace_payload(tags={"client.app": "web", "client.kind": "error"})
        self.assertEqual(sweep.foreign_reason(trace, "sp-1"),
                         "browser error with no script source (host app or extension)")
        trace_blank = _trace_payload(tags={"client.kind": "error", "client.source": "   "})
        self.assertEqual(sweep.foreign_reason(trace_blank, "sp-1"),
                         "browser error with no script source (host app or extension)")

    def test_console_report_without_source_is_ours(self):
        # A captured console.error never carries client.source: it is our own code logging
        trace = _trace_payload(tags={"client.app": "web", "client.kind": "console"})
        self.assertIsNone(sweep.foreign_reason(trace, "sp-1"))
        self.assertIsNone(sweep.foreign_reason(_trace_payload(tags={"client.app": "web"}), "sp-1"))

    def test_extension_url_returns_reason(self):
        for url in (
            "chrome-extension://abcdefghijklmnop/content.js",
            "moz-extension://1234-5678/script.js",
            "safari-extension://1234/helper.js",
            "safari-web-extension://1234/page.js",
            "webkit-masked-url://hidden/",
        ):
            with self.subTest(url=url):
                reason = sweep.foreign_reason(_trace_payload(tags={"client.source": url}), "sp-1")
                self.assertIsNotNone(reason)
                self.assertTrue(reason.startswith("extension script "), reason)

    def test_known_extension_script_basename_returns_reason(self):
        for url in (
            "inpage.iife.js?x=1:3:9",
            "https://cdn.example.com/scripts/INPAGE.JS:12:4#frag",
            "https://app.example.com/contentscript.js",
            "https://app.example.com/content-script.js:1:2",
            "https://app.example.com/Popup.js?v=2",
        ):
            with self.subTest(url=url):
                reason = sweep.foreign_reason(_trace_payload(tags={"client.source": url}), "sp-1")
                self.assertIsNotNone(reason)
                self.assertTrue(reason.startswith("extension script "), reason)

    def test_first_party_script_returns_none(self):
        trace = _trace_payload(tags={"client.source": "https://app.example.com/_next/static/chunks/main.js"})
        self.assertIsNone(sweep.foreign_reason(trace, "sp-1"))

    def test_span_not_found_returns_none(self):
        trace = _trace_payload(span_id="other-span", tags={})
        self.assertIsNone(sweep.foreign_reason(trace, "sp-1"))

    def test_non_client_error_span_returns_none(self):
        trace = _trace_payload(name="HTTP GET", tags={})
        self.assertIsNone(sweep.foreign_reason(trace, "sp-1"))


class ForeignFilterRunTest(Base):
    def setUp(self):
        super().setUp()
        self.set_products()
        self.set_secret("signoz-key", "SZ_TEST_KEY")
        cfg = sweep.sweep()
        cfg["signoz"]["base_url"] = "https://signoz.example.com"
        cfg["signoz"]["services"] = {"web": "o/r"}
        sweep.save_sweep(cfg)

    def _run(self, trace_handler):
        calls = []

        def fake_json(method, url, headers=None, body=None, source="source", timeout=30):
            calls.append((method, url))
            if url.endswith("/api/v1/listErrors"):
                return 200, {}, [{
                    "groupID": "g-1", "serviceName": "web", "exceptionType": "TypeError",
                    "exceptionMessage": "Cannot read properties of undefined",
                    "exceptionCount": 12, "lastSeen": "2026-10-27T12:00:00Z",
                }]
            if "/api/v1/errorFromGroupID" in url:
                return 200, {}, {
                    "errorId": "e-1", "groupID": "g-1", "serviceName": "web",
                    "spanID": "sp-1", "traceID": "tr-1", "exceptionStacktrace": "",
                }
            if "/api/v1/traces/tr-1" in url:
                return trace_handler()
            raise AssertionError(f"unexpected URL {url}")

        with mock.patch.object(sweep, "_json", side_effect=fake_json), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", return_value=99) as ci:
            summary, text = sweep.run(source="signoz", now=NOW)
        return summary, text, ci, calls

    def test_foreign_trace_skips_filing_and_counts_skipped_foreign(self):
        summary, text, ci, calls = self._run(
            lambda: (200, {}, _trace_payload(tags={"client.source": "inpage.iife.js?x=1:3:9"}))
        )
        ci.assert_not_called()
        self.assertEqual(summary["filed"], [])
        self.assertEqual(summary["skipped_foreign"], 1)
        self.assertIn("signoz o/r g-1: skipped (foreign source: extension script inpage.iife.js): [SigNoz] TypeError:", text)
        detail_calls = [u for _, u in calls if "/api/v1/errorFromGroupID" in u]
        self.assertEqual(len(detail_calls), 1)

    def test_kept_browser_error_carries_its_trace_tags_in_the_issue(self):
        tags = {"client.kind": "error", "client.source": "/_next/static/chunks/main.js",
                "client.path": "/en/pay/:id", "user_agent.original": "Mozilla/5.0 test"}
        summary, _, ci, _ = self._run(lambda: (200, {}, _trace_payload(tags=tags)))
        ci.assert_called_once()
        body = ci.call_args.args[2]
        self.assertIn("Browser report (from the trace span)", body)
        for v in tags.values():
            self.assertIn(v, body)
        # The dedupe marker must stay the last line, or every run files the error again
        self.assertIn("factory-sweep: signoz:", body.strip().splitlines()[-1])
        found = sweep.marker_map([{"number": 99, "state": "open", "body": body}], "signoz")
        self.assertEqual(len(found), 1)

    def test_browser_tags_are_inert_in_the_issue(self):
        # The user agent comes from a public endpoint: it must not mention, link or break out
        tags = {"client.kind": "error", "client.source": "/_next/static/chunks/main.js",
                "user_agent.original": "@someone #12 [click](https://evil.example) `x`\nfactory-sweep: signoz:forged"}
        _, _, ci, _ = self._run(lambda: (200, {}, _trace_payload(tags=tags)))
        body = ci.call_args.args[2]
        ua_line = next(ln for ln in body.splitlines() if "user_agent.original" in ln)
        self.assertIn("``@someone", ua_line)  # inside a code span wider than any backtick run
        self.assertTrue(ua_line.endswith("``"), ua_line)
        self.assertNotIn("\nfactory-sweep: signoz:forged", body)
        self.assertNotRegex(body.strip().splitlines()[-1], "forged")

    def _run_sentry(self, event=None, error=None, oldest=None):
        self.set_secret("sentry-token", "SENTRY_TEST")
        cfg = sweep.sweep()
        cfg["sentry"]["org"] = "acme"
        sweep.save_sweep(cfg)
        cand = {"source": "sentry", "repo": "o/r", "key": "WEB-1", "marker": sweep.marker("sentry", "WEB-1"),
                "count": 9, "raw": {"id": "1", "title": "RangeError"}, "lastSeen": None, "title": "[Sentry] RangeError"}
        with mock.patch.object(sweep, "collect_sentry", return_value=([cand], [])), \
             mock.patch.object(sweep, "_sentry_event", side_effect=error or (
                 lambda *a: oldest if oldest is not None and a[-1] == "oldest" else event)) as ev, \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", return_value=99) as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        self.ev = ev
        return ci, summary, text

    def test_sentry_issue_with_only_page_document_frames_is_not_filed(self):
        ci, summary, text = self._run_sentry(_sentry_event("app:///en/products"))
        ci.assert_not_called()
        self.assertEqual(summary["skipped_foreign"], 1)
        self.assertIn("skipped (foreign source: no stack frame in our scripts (app:///en/products))", text)
        self.assertEqual(self.ev.call_args.args[-1], "oldest")

    def test_sentry_issue_whose_first_event_is_ours_is_filed(self):
        # a forged latest event cannot hide an issue our code started
        ci, summary, _ = self._run_sentry(_sentry_event("app:///en/products"),
                                          oldest=_sentry_event("app:///_next/static/chunks/main.js"))
        ci.assert_called_once()
        self.assertEqual(summary["skipped_foreign"], 0)

    def test_sentry_oldest_event_fetch_failure_files_issue(self):
        def fetch(*args):
            if args[-1] == "oldest":
                raise FactoryError("GET oldest event -> HTTP 500")
            return _sentry_event("app:///en/products")
        ci, summary, _ = self._run_sentry(error=fetch)
        ci.assert_called_once()
        self.assertEqual(summary["skipped_foreign"], 0)

    def test_sentry_foreign_filter_false_files_foreign_looking_issue(self):
        self.ok("sweep", "config", "set", "foreign_filter", "false")
        ci, summary, _ = self._run_sentry(_sentry_event("app:///en/products"))
        ci.assert_called_once()
        self.assertEqual(summary["skipped_foreign"], 0)

    def test_sentry_event_fetch_failure_files_issue(self):
        ci, summary, _ = self._run_sentry(error=FactoryError("GET latest event -> HTTP 500"))
        ci.assert_called_once()
        self.assertEqual(summary["skipped_foreign"], 0)

    def test_foreign_filter_false_files_issue(self):
        self.ok("sweep", "config", "set", "foreign_filter", "false")
        self.assertIs(sweep.sweep()["foreign_filter"], False)
        summary, _, ci, calls = self._run(
            lambda: (_ for _ in ()).throw(AssertionError("trace should not be fetched"))
        )
        ci.assert_called_once()
        self.assertEqual(len(summary["filed"]), 1)
        self.assertEqual(summary["skipped_foreign"], 0)
        self.assertFalse(any("/api/v1/traces/" in u for _, u in calls))

    def test_trace_fetch_failure_does_not_block_filing(self):
        def boom():
            raise FactoryError("GET traces -> HTTP 500")

        summary, _, ci, _ = self._run(boom)
        ci.assert_called_once()
        self.assertEqual(len(summary["filed"]), 1)
        self.assertEqual(summary["skipped_foreign"], 0)


class DedupeTest(unittest.TestCase):
    def test_list_sweep_issues_builds_marker_map(self):
        items = [
            {"number": 1, "state": "open", "state_reason": None, "closed_at": None,
             "body": "First issue\n\nfactory-sweep: sentry:ABC-1"},
            {"number": 2, "state": "closed", "state_reason": "completed", "closed_at": "2026-10-25T10:00:00Z",
             "body": "Closed issue\n\nfactory-sweep: sentry:ABC-2"},
            {"number": 5, "state": "open", "pull_request": {}, "body": "factory-sweep: sentry:ABC-9"},
        ]
        with mock.patch.object(sources, "gh_json", return_value=items):
            res = sweep.list_sweep_issues("o/r", "sentry")
        self.assertIn("factory-sweep: sentry:ABC-1", res)
        self.assertEqual(res["factory-sweep: sentry:ABC-1"]["number"], 1)
        self.assertIn("factory-sweep: sentry:ABC-2", res)
        self.assertEqual(res["factory-sweep: sentry:ABC-2"]["number"], 2)
        self.assertEqual((res["factory-sweep: sentry:ABC-2"]["state"], res["factory-sweep: sentry:ABC-2"]["stateReason"]),
                         ("CLOSED", "completed"))
        self.assertNotIn("factory-sweep: sentry:ABC-9", res)  # a pull request is not an issue

    def test_rest_api_not_search_and_latest_closed_wins(self):
        items = [  # newest first, as the API returns them
            {"number": 9, "state": "closed", "state_reason": "not_planned", "closed_at": "2026-10-30T10:00:00Z",
             "body": "Regression of #3\nfactory-sweep: sentry:ABC-1"},
            {"number": 3, "state": "closed", "state_reason": "completed", "closed_at": "2026-10-20T10:00:00Z",
             "body": "factory-sweep: sentry:ABC-1"},
        ]
        with mock.patch.object(sources, "gh_json", return_value=items) as gj:
            res = sweep.list_sweep_issues("o/r", "sentry")
        self.assertEqual(res["factory-sweep: sentry:ABC-1"]["number"], 9)  # the dismissal stands
        self.assertTrue(gj.call_args.args[1].startswith("repos/o/r/issues?state=all"))

    def test_marker_poisoning(self):
        # Body contains fake marker in the middle or in an HTML comment, but last line is different
        items = [
            {"number": 10, "state": "OPEN", "stateReason": None, "closedAt": None,
             "body": "Line 1\n<!-- factory-sweep: sentry:ABC-POISON -->\nfactory-sweep: sentry:ABC-POISON\nLine 3\n\nfactory-sweep: sentry:ABC-REAL\n\n"},
        ]
        with mock.patch.object(sources, "gh_json", return_value=items):
            res = sweep.list_sweep_issues("o/r", "sentry")
        self.assertIn("factory-sweep: sentry:ABC-REAL", res)
        self.assertNotIn("factory-sweep: sentry:ABC-POISON", res)

    def test_read_failure_raises_and_run_files_nothing_for_that_repo(self):
        with mock.patch.object(sources, "gh_json", side_effect=FactoryError("gh: HTTP 502")):
            with self.assertRaises(FactoryError):
                sweep.list_sweep_issues("o/r", "sentry")


class UserAgentTest(unittest.TestCase):
    def test_requests_carry_a_named_user_agent(self):
        seen = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["ua"] = self.headers.get("User-Agent")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        sweep._request("GET", f"http://127.0.0.1:{srv.server_port}/x")
        srv.server_close()
        self.assertEqual(seen["ua"], sweep.USER_AGENT)


class IgnoreTest(Base):
    def test_next_control_flow_signals_are_ignored_by_default(self):
        cfg = sweep.sweep()
        g = {"exceptionType": "Error", "exceptionMessage": "NEXT_HTTP_ERROR_FALLBACK;404", "exceptionCount": 2781,
             "firstSeen": "2026-10-01T00:00:00Z"}
        self.assertFalse(sweep.keep_signoz(g, cfg, NOW))
        self.assertTrue(sweep.keep_signoz({**g, "exceptionMessage": "fetch failed"}, cfg, NOW))
        issue = {"issueCategory": "error", "title": "Error: NEXT_REDIRECT", "stats": {"24h": [[0, 99]]}}
        self.assertFalse(sweep.keep_sentry(issue, cfg, NOW))
        self.ok("sweep", "config", "set", "ignore", "")   # cleared: nothing ignored
        self.assertTrue(sweep.keep_signoz(g, sweep.sweep(), NOW))


class SafetyTest(Base):
    def test_exact_nanoseconds(self):
        self.assertEqual(sweep._to_ns_str("2026-11-01T10:00:00.123456789Z"), "1793527200123456789")
        self.assertEqual(sweep._to_ns_str("2026-11-01T10:00:00Z"), "1793527200000000000")
        self.assertEqual(sweep._to_ns_str("2026-11-01T11:00:00.5+01:00"), "1793527200500000000")

    def test_error_text_never_quotes_a_non_factory_exception(self):
        e = ValueError("Invalid header value b'Bearer SECRET\\nOLD'")
        self.assertEqual(sweep._err_text(e), "ValueError")
        self.assertEqual(sweep._err_text(FactoryError("sentry: HTTP 401")), "sentry: HTTP 401")

    def test_secret_file_with_a_line_break_is_refused(self):
        os.makedirs(store.path("secrets"), mode=0o700, exist_ok=True)
        with open(store.path("secrets/sentry-token"), "w") as f:
            f.write("abc\ndef")
        os.chmod(store.path("secrets/sentry-token"), 0o600)
        with self.assertRaises(FactoryError) as cm:
            sweep.secrets.get_secret("sentry-token")
        self.assertNotIn("abc", str(cm.exception))

    def test_inline_newline_and_nested_comment(self):
        self.assertNotIn("\n", sweep._safe_inline("foo\n\n@victim # heading"))
        self.assertNotIn("<!--", sweep._clean_source_text("<<!--!-- x --->>"))

    def test_link_origin_ignores_case_and_default_port(self):
        self.assertEqual(sweep._origin("https://DE.sentry.io/x"), sweep._origin("https://de.sentry.io:443/y"))


class InjectionTest(unittest.TestCase):
    def test_title_stripped_and_capped(self):
        raw = "Error occurred\nwith newlines\rand carriage returns " + ("x" * 250)
        formatted = sweep._format_title("sentry", f"[Sentry] {raw}")
        self.assertNotIn("\n", formatted)
        self.assertNotIn("\r", formatted)
        self.assertLessEqual(len(formatted), 200)

    def test_fence_escaping_with_backticks(self):
        frames = [
            "File `foo.py`, line 10",
            "Trace with ``` triple backticks",
            "<!-- fake-html-comment -->",
        ]
        fenced = sweep._safe_fence(frames)
        # Longest run was 3 backticks, so fence must be at least 4 backticks
        self.assertTrue(fenced[0].startswith("````"))
        self.assertEqual(fenced[0], fenced[-1])
        # HTML comment tags stripped
        joined = "\n".join(fenced)
        self.assertNotIn("<!--", joined)
        self.assertNotIn("-->", joined)


class DoctorTest(Base):
    def test_doctor_ok_when_unconfigured(self):
        # sweep.json missing
        checks = sweep.doctor_checks()
        self.assertEqual(checks, [
            ("sweep sentry", True, "not configured"),
            ("sweep signoz", True, "not configured"),
        ])

        # sweep.json exists but sources empty
        sweep.save_sweep(sweep.DEFAULT_SWEEP)
        checks = sweep.doctor_checks()
        self.assertEqual(checks, [
            ("sweep sentry", True, "not configured"),
            ("sweep signoz", True, "not configured"),
        ])

    def test_doctor_fails_when_configured_and_auth_fails(self):
        cfg = sweep.sweep()
        cfg["sentry"]["base_url"] = "https://sentry.example.com"
        cfg["sentry"]["org"] = "acme"
        sweep.save_sweep(cfg)
        self.set_secret("sentry-token", "tok")

        with mock.patch.object(sweep, "_json", side_effect=FactoryError("GET organizations -> HTTP 401")):
            checks = sweep.doctor_checks()
        sentry_check = next(c for c in checks if c[0] == "sweep sentry")
        self.assertFalse(sentry_check[1])
        self.assertIn("HTTP 401", sentry_check[2])


class CandidateBodyTest(Base):
    def test_detail_failure_still_gives_a_body_and_signoz_uses_last_seen(self):
        cfg = {"sentry": {"base_url": "https://sentry.example.com", "org": "acme", "projects": {}},
               "signoz": {"base_url": "https://signoz.example.com", "services": {}, "default_repo": None}}
        c = {"source": "sentry", "key": "ABC-1", "raw": {"id": "1", "shortId": "ABC-1", "title": "Boom", "permalink": "https://x"}}
        with mock.patch.object(sweep.secrets, "get_secret", return_value="T"), \
             mock.patch.object(sweep, "_sentry_event", side_effect=TimeoutError("slow")):
            body = sweep.candidate_body(c, cfg)
        self.assertIn("factory-sweep: sentry:ABC-1", body)
        g = {"source": "signoz", "key": "g1", "lastSeen": "2026-10-27T12:00:00Z",
             "raw": {"groupID": "g1", "exceptionType": "E", "exceptionMessage": "m", "serviceName": "svc",
                     "lastSeen": "2026-10-27T12:00:00Z"}}
        with mock.patch.object(sweep.secrets, "get_secret", return_value="K"), \
             mock.patch.object(sweep, "signoz_detail", return_value={"exceptionStacktrace": "a\nb"}) as det:
            body = sweep.candidate_body(g, cfg)
        self.assertEqual(det.call_args.args[2:], ("g1", "2026-10-27T12:00:00Z"))
        self.assertIn("factory-sweep: signoz:g1", body)


class RunTest(Base):
    def setUp(self):
        super().setUp()
        self.set_products()
        # run() logic is tested here; the body builder has its own tests (SentryFilterTest, SignozTest)
        p = mock.patch.object(sweep, "candidate_body", side_effect=lambda c, cfg: c["body"])
        p.start()
        self.addCleanup(p.stop)

    def test_exact_gh_create_argv(self):
        c = cand()
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "run", return_value="https://github.com/o/r/issues/42") as sr:
            summary, text = sweep.run(source="sentry", now=NOW)
        sr.assert_called_once_with(
            "gh", "issue", "create", "--repo", "o/r", "--title", "[Sentry] Boom",
            "--body", "the body", "--label", "intake", "--label", "source:sentry")
        self.assertEqual(summary["filed"], [{"repo": "o/r", "number": 42, "source": "sentry"}])
        self.assertIn("sentry o/r ABC-1: filed #42", text)

    def test_open_match_skipped(self):
        c = cand()
        priors = {"factory-sweep: sentry:ABC-1": {"number": 9, "state": "OPEN"}}
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value=priors), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue") as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        ci.assert_not_called()
        self.assertEqual(summary["filed"], [])
        self.assertIn("already filed #9", text)

    def test_closed_match_is_regression(self):
        c = cand(last_seen="2026-10-26T12:00:00Z")
        priors = {"factory-sweep: sentry:ABC-1": {
            "number": 4, "state": "CLOSED", "stateReason": "completed", "closedAt": "2026-10-25T12:00:00Z"
        }}
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value=priors), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "run", return_value="https://github.com/o/r/issues/7") as sr:
            sweep.run(source="sentry", now=NOW)
        body = sr.call_args[0][8]
        self.assertTrue(body.startswith("Regression of #4\n\n"))

    def test_closed_not_planned_skipped(self):
        c = cand()
        priors = {"factory-sweep: sentry:ABC-1": {
            "number": 4, "state": "CLOSED", "stateReason": "not_planned", "closedAt": "2026-10-25T12:00:00Z"
        }}
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value=priors), \
             mock.patch.object(sweep, "create_issue") as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        ci.assert_not_called()
        self.assertEqual(summary["skipped"]["dismissed"], ["sentry o/r ABC-1"])
        self.assertIn("dismissed #4", text)

    def test_closed_completed_seen_before_close_skipped(self):
        c = cand(last_seen="2026-10-24T12:00:00Z")  # seen before closedAt
        priors = {"factory-sweep: sentry:ABC-1": {
            "number": 4, "state": "CLOSED", "stateReason": "completed", "closedAt": "2026-10-25T12:00:00Z"
        }}
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value=priors), \
             mock.patch.object(sweep, "create_issue") as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        ci.assert_not_called()
        self.assertEqual(summary["skipped"]["already filed"], ["sentry o/r ABC-1"])
        self.assertIn("already filed #4", text)

    def test_same_marker_twice_in_run_files_once(self):
        c1 = cand(key="A", count=10)
        c2 = cand(key="A", count=5)
        with mock.patch.object(sweep, "collect", return_value=([c1, c2], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", return_value=1) as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        self.assertEqual(ci.call_count, 1)
        self.assertEqual(len(summary["filed"]), 1)
        self.assertEqual(summary["skipped"]["already filed"], ["sentry o/r A"])

    def test_per_repo_cap_and_ordering(self):
        cfg = sweep.sweep()
        cfg["max_per_repo"] = 2
        sweep.save_sweep(cfg)
        cs = [cand(key="A", count=5, title="[Sentry] A"), cand(key="B", count=4, title="[Sentry] B"),
              cand(key="C", count=3, title="[Sentry] C")]
        with mock.patch.object(sweep, "collect", return_value=(cs, [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[1, 2]) as ci:
            summary, text = sweep.run(source="sentry", now=NOW)
        # biggest two count first, third is capped
        self.assertEqual(ci.call_count, 2)
        self.assertEqual([c[0][1] for c in ci.call_args_list], ["[Sentry] A", "[Sentry] B"])
        self.assertEqual(summary["skipped"]["cap"], ["sentry o/r C"])
        self.assertIn("sentry o/r C: skipped (cap)", text)

    def test_dry_run_applies_cap(self):
        cfg = sweep.sweep()
        cfg["max_per_repo"] = 2
        sweep.save_sweep(cfg)
        cs = [cand(key="A", count=5), cand(key="B", count=4), cand(key="C", count=3)]
        with mock.patch.object(sweep, "collect", return_value=(cs, [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}):
            summary, text = sweep.run(source="sentry", dry=True, now=NOW)
        self.assertEqual(summary["skipped"]["cap"], ["sentry o/r C"])
        self.assertIn("sentry o/r A: would file", text)
        self.assertIn("sentry o/r B: would file", text)
        self.assertIn("sentry o/r C: skipped (cap)", text)

    def _reserve_run(self, cs, priors=None, dry=False, foreign=(), create=None):
        """foreign: signoz keys the foreign filter rejects; create: create_issue side effect."""
        for c in cs:
            if c["source"] == "signoz":
                c["detail"] = {"traceID": c["key"], "spanID": "sp"}
        with mock.patch.object(sweep, "collect", return_value=(cs, [])), \
             mock.patch.object(sweep, "list_sweep_issues", side_effect=lambda repo, src: (priors or {})) as ls, \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "_signoz_conf", return_value="https://signoz.example.com"), \
             mock.patch.object(sweep.secrets, "get_secret", return_value="k"), \
             mock.patch.object(sweep, "signoz_trace", side_effect=lambda base, key, trace_id: trace_id), \
             mock.patch.object(sweep, "foreign_reason",
                               side_effect=lambda trace, span: "extension script x.js" if trace in foreign else None), \
             mock.patch.object(sweep, "client_span_tags", return_value={}), \
             mock.patch.object(sweep, "create_issue", side_effect=create or range(1, 100)) as ci:
            summary, text = sweep.run(source="sentry", dry=dry, now=NOW)
        return summary, text, [c[0][1] for c in ci.call_args_list], ls.call_count

    def test_each_source_keeps_one_slot_per_repo(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        slow = [cand(source="planetscale", key=f"Q{i}", count=1000 + i, title=f"Q{i}") for i in range(3)]
        summary, text, titles, lookups = self._reserve_run(errors + slow)
        self.assertEqual(titles, ["E7", "Q2", "E6", "E5", "E4"])  # pass 1 files each source's first
        self.assertEqual(lookups, 2)  # one read per repo and source, as before
        self.assertIn("planetscale o/r Q2: filed #2 (reserved slot)", text)
        self.assertIn("sentry o/r E7: filed #1\n", text)
        self.assertIn("sentry o/r E3: skipped (cap)", text)
        self.assertIn("planetscale o/r Q1: skipped (cap)", text)
        _, text, _, _ = self._reserve_run(errors + slow, dry=True)
        self.assertIn("planetscale o/r Q2: would file (reserved slot)", text)
        self.assertIn("sentry o/r E7: would file: ", text)

    def test_one_source_alone_takes_the_whole_cap(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        summary, text, titles, _ = self._reserve_run(errors)
        self.assertEqual(len(titles), 5)
        self.assertEqual(len(summary["skipped"]["cap"]), 3)
        self.assertNotIn("reserved slot", text)

    def test_an_already_filed_slow_query_reserves_nothing(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        slow = [cand(source="planetscale", key="Q", count=1000, title="Q")]
        priors = {"factory-sweep: planetscale:Q": {"number": 9, "state": "OPEN"}}
        summary, text, titles, _ = self._reserve_run(errors + slow, priors)
        self.assertEqual(titles, [f"E{i}" for i in (7, 6, 5, 4, 3)])
        self.assertIn("planetscale o/r Q: skipped (already filed #9)", text)

    def test_the_reservation_is_per_repo(self):
        cs = [cand(repo=r, key=f"{r}E{i}", count=10 + i, title=f"{r}E{i}") for r in ("o/r", "o/r2") for i in range(8)]
        cs.append(cand(source="planetscale", repo="o/r", key="Q", count=1000, title="Q"))
        summary, text, titles, _ = self._reserve_run(cs)
        self.assertEqual(sorted(f["repo"] for f in summary["filed"]), ["o/r"] * 5 + ["o/r2"] * 5)
        self.assertIn("Q", titles)
        self.assertEqual(sum(t.startswith("o/r2E") for t in titles), 5)
        self.assertEqual(sum(t.startswith("o/rE") for t in titles), 4)

    def _keys_once(self, cs, text):
        for c in cs:
            self.assertEqual(sum(ln.startswith(f"{c['source']} o/r {c['key']}:") for ln in text.splitlines()), 1, c["key"])

    def test_a_foreign_reserved_source_gives_its_slot_back(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        cs = errors + [cand(source="signoz", key="S", count=1, title="S")]
        summary, text, titles, _ = self._reserve_run(cs, foreign={"S"})
        self.assertEqual(sorted(titles), ["E3", "E4", "E5", "E6", "E7"])
        self.assertIn("signoz o/r S: skipped (foreign source: extension script x.js)", text)
        self.assertEqual(summary["skipped"]["cap"], ["sentry o/r E2", "sentry o/r E1", "sentry o/r E0"])
        self._keys_once(cs, text)

    def test_a_foreign_candidate_passes_the_slot_to_the_next_of_its_source(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        cs = errors + [cand(source="signoz", key="S1", count=2, title="S1"),
                       cand(source="signoz", key="S2", count=1, title="S2"),
                       cand(source="planetscale", key="Q", count=1000, title="Q")]
        summary, text, titles, lookups = self._reserve_run([dict(c) for c in cs], foreign={"S1"})
        self.assertEqual(titles, ["E7", "S2", "Q", "E6", "E5"])
        self.assertEqual(lookups, 3)
        self.assertIn("signoz o/r S2: filed #2 (reserved slot)", text)
        self.assertIn("planetscale o/r Q: filed #3 (reserved slot)", text)
        self.assertIn("sentry o/r E4: skipped (cap)", text)
        self._keys_once(cs, text)
        # same input, same lines in the same order: the sorted candidate order
        _, again, _, _ = self._reserve_run([dict(c) for c in cs], foreign={"S1"})
        self.assertEqual(again, text)
        keys = [ln.split(":")[0].split()[-1] for ln in text.splitlines()]
        self.assertEqual(keys, [f"E{i}" for i in range(7, -1, -1)] + ["S1", "S2", "Q"])

    def test_a_failed_reserved_create_leaves_the_cap_to_the_others(self):
        errors = [cand(key=f"E{i}", count=10 + i, title=f"E{i}") for i in range(8)]
        cs = errors + [cand(source="planetscale", key="Q", count=1000, title="Q")]

        def create(repo, title, body, src):
            if title == "Q":
                raise FactoryError("gh issue create -> HTTP 502")
            return len(title)

        summary, text, titles, _ = self._reserve_run(cs, create=create)
        self.assertEqual(len(summary["filed"]), 5)
        self.assertEqual([t for t in titles if t != "Q"], ["E7", "E6", "E5", "E4", "E3"])
        self.assertIn("planetscale o/r Q: error: gh issue create -> HTTP 502", text)
        self._keys_once(cs, text)

    def test_one_source_failure_does_not_stop_other_and_history_written(self):
        csignoz = cand(source="signoz", key="g1", title="[SigNoz] X")
        with mock.patch.object(sweep, "collect", side_effect=[ValueError("sentry exploded\nsecond line"), ([csignoz], [])]), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", return_value=5):
            summary, text = sweep.run(source="all", now=NOW)
        # ValueError message takes exception class + first line
        self.assertEqual(summary["error"], {"sentry": "ValueError"})
        self.assertEqual(len(summary["filed"]), 1)
        self.assertIn("sentry: error: ValueError", text)
        self.assertIn("signoz o/r g1: filed #5", text)
        # History is written
        hist = sweep.sweep()["history"]
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["error"], {"sentry": "ValueError"})

    def test_filing_failure_on_one_candidate_continues(self):
        c1 = cand(key="A", count=10)
        c2 = cand(key="B", count=5)
        with mock.patch.object(sweep, "collect", return_value=([c1, c2], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[FactoryError("GitHub down"), 42]):
            summary, text = sweep.run(source="sentry", now=NOW)
        self.assertEqual(len(summary["filed"]), 1)
        self.assertEqual(summary["filed"][0]["number"], 42)
        self.assertEqual(summary["skipped"]["factory-sweep: sentry:A"], "error: GitHub down")
        self.assertIn("sentry o/r B: filed #42", text)

    def test_dry_run_files_nothing_and_records_nothing(self):
        c = cand()
        with mock.patch.object(sweep, "collect", return_value=([c], [])), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sweep, "ensure_labels") as el, \
             mock.patch.object(sweep, "create_issue") as ci:
            summary, text = sweep.run(source="sentry", dry=True, now=NOW)
        ci.assert_not_called()
        el.assert_not_called()
        self.assertEqual(sweep.sweep()["history"], [])
        self.assertIn("would file", text)
        self.assertTrue(summary["dry"])

    def test_history_kept_to_30(self):
        cfg = sweep.sweep()
        for _ in range(35):
            sweep._record_history(cfg, NOW, {"source": "all", "swept": 0, "filed": [], "skipped": {}, "error": {}})
        self.assertEqual(len(cfg["history"]), 30)

    def test_history_records_concurrent_config(self):
        # A concurrent command updates sweep.json (e.g. sweep map) while run() finishes
        cfg = sweep.sweep()
        # Simulate concurrent write:
        with store.lock():
            concurrent_cfg = sweep.sweep()
            concurrent_cfg["sentry"]["projects"]["new_proj"] = "o/r"
            sweep.save_sweep(concurrent_cfg)

        sweep._record_history(cfg, NOW, {"source": "all", "swept": 1, "filed": [], "skipped": {}, "error": {}})
        final_cfg = sweep.sweep()
        self.assertEqual(final_cfg["sentry"]["projects"], {"new_proj": "o/r"})
        self.assertEqual(len(final_cfg["history"]), 1)



def slow(sql="select orders.id from orders where orders.id = ?", p99=7200.0, runs=132, fp="a" * 64,
         last="2026-10-27T12:00:00Z", avg=340.0):
    return {"fingerprint": fp, "keyspace": "shop", "normalized_sql": sql, "statement_type": "SELECT",
            "tables": ["orders"], "query_count": runs, "p99_latency": p99, "time_per_query": avg,
            "rows_read_per_returned": 250.0, "sum_total_duration_percent": 4.5, "last_run_at": last}


class PlanetScaleTest(Base):
    def setUp(self):
        super().setUp()
        self.set_products()
        self.set_secret("planetscale-token", "tid:PS_HIDDEN")
        self.ok("sweep", "config", "set", "planetscale.org", "acme")
        self.ok("sweep", "map", "planetscale", "shop/main", "o/r")

    def _run(self, pages, source="planetscale", dry=False, priors=None):
        """pages: {"<db>": rows, or a (rows, next_page) tuple, or an exception}."""
        self.calls = []

        def fake_json(method, url, headers=None, body=None, source="source", timeout=30):
            self.calls.append((method, url, headers))
            page = pages[url.split("/databases/")[1].split("/")[0]]
            if isinstance(page, Exception):
                raise page
            rows, nxt = page if isinstance(page, tuple) else (page, None)
            return 200, {}, {"data": rows, "next_page": nxt}

        with mock.patch.object(sweep, "_json", side_effect=fake_json), \
             mock.patch.object(sweep, "list_sweep_issues", return_value=priors or {}), \
             mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "run", return_value="https://github.com/o/r/issues/42") as self.gh:
            return sweep.run(source=source, dry=dry, now=NOW)

    def _key(self, row, target="shop/main"):
        return next(iter(sweep.group_slow_queries(target, [row])))

    def test_request_url_and_token_header(self):
        self._run({"shop": []})
        self.assertEqual(self.calls, [(
            "GET", "https://api.planetscale.com/v1/organizations/acme/databases/shop/branches/main/insights"
                   "?period=1d&per_page=100&sort=p99Latency&dir=desc", {"Authorization": "tid:PS_HIDDEN"})])

    def test_config_set_and_map_are_validated(self):
        self.ok("sweep", "config", "set", "planetscale.base_url", "https://ps.example.com/")
        self.ok("sweep", "config", "set", "planetscale.p99_ms", "2500")
        self.ok("sweep", "config", "set", "planetscale.min_count", "7")
        self.assertEqual(sweep.sweep()["planetscale"], {
            "base_url": "https://ps.example.com", "org": "acme", "databases": {"shop/main": "o/r"},
            "p99_ms": 2500, "min_count": 7})
        self.assertIn("must start with http", self.fails("sweep", "config", "set", "planetscale.base_url", "x.com"))
        self.assertIn(">= 1", self.fails("sweep", "config", "set", "planetscale.p99_ms", "0"))
        self.assertIn(">= 1", self.fails("sweep", "config", "set", "planetscale.min_count", "0"))
        self.assertIn("<db>/<branch>", self.fails("sweep", "map", "planetscale", "shop", "o/r"))
        self.assertIn("not a product repo", self.fails("sweep", "map", "planetscale", "shop/dev", "other/x"))

    def test_old_config_loads_and_malformed_block_is_refused(self):
        old = {k: v for k, v in sweep.DEFAULT_SWEEP.items() if k != "planetscale"}
        store.write("sweep.json", old)
        self.assertEqual(sweep.sweep()["planetscale"], sweep.DEFAULT_SWEEP["planetscale"])
        self.ok("sweep", "config", "set", "planetscale.org", "acme")
        self.assertEqual(sweep.sweep()["planetscale"]["org"], "acme")
        good = sweep.DEFAULT_SWEEP["planetscale"]
        for bad in (None, [], {"org": "acme"}, {**good, "p99_ms": 0}, {**good, "min_count": "5"},
                    {**good, "databases": {"shop/main": 1}}):
            store.write("sweep.json", {**old, "planetscale": bad})
            with self.assertRaises(FactoryError):
                sweep.sweep()

    def test_only_severe_is_filed_and_a_grown_mild_one_is_filed_later(self):
        edge = slow(sql="select 1 from edge", p99=1000.0, runs=100)
        fast = slow(sql="select 1 from fast", p99=999.9, runs=5000)
        rare = slow(sql="select 1 from rare", p99=9000.0, runs=99)
        summary, _ = self._run({"shop": [rare, edge, fast]})
        self.assertEqual(summary["swept"], 1)
        self.assertIn(self._key(edge), self.gh.call_args.args[8])
        self.assertEqual(self.gh.call_count, 1)
        summary, _ = self._run({"shop": [{**rare, "query_count": 100}]})
        self.assertEqual(len(summary["filed"]), 1)

    def test_two_fingerprints_of_one_query_merge_before_rating(self):
        a = slow(sql="select `shop`.`orders`.`id`\n from `shop`.`orders`", p99=1200.0, runs=60,
                 last="2026-10-26T01:00:00Z", avg=100.0)
        b = slow(sql="SELECT orders.id FROM orders", p99=800.0, runs=40, fp="b" * 64,
                 last="2026-10-27T11:00:00.500Z", avg=600.0)
        groups = sweep.group_slow_queries("shop/main", [a, b])
        self.assertEqual(len(groups), 1)
        g = next(iter(groups.values()))
        self.assertEqual((g["count"], g["p99"], g["last_run"], g["time"], g["tables"]),
                         (100, 1200.0, "2026-10-27T11:00:00.500Z", 300.0, ["orders"]))
        summary, _ = self._run({"shop": [a, b]})  # neither row alone is severe
        self.assertEqual(len(summary["filed"]), 1)
        self.assertNotEqual(self._key(a), self._key(a, "shop/dev"))
        self.assertNotEqual(self._key(slow(sql="select 1 from webshop.orders")),
                            self._key(slow(sql="select 1 from weborders")))
        # a table named like its schema
        self.assertEqual(self._key(slow(sql="select `shop`.`shop`.`id` from `shop`.`shop`")),
                         self._key(slow(sql="select shop.id from shop")))

    def test_cli_dry_run_lists_every_slow_group_and_files_nothing(self):
        rows = [slow(sql="select 1 from big", p99=7200.0, runs=132), slow(sql="select 1 from rare", p99=2000.0, runs=3),
                slow(sql="select 1 from fast", p99=10.0, runs=9000)]
        cfg = sweep.sweep()
        cfg["max_per_repo"] = 1
        sweep.save_sweep(cfg)
        out = io.StringIO()
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"data": rows, "next_page": None})), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}), \
             mock.patch.object(sources, "run") as gh, contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["sweep", "run", "--dry-run", "--source", "planetscale"]), 0)
        text = out.getvalue()
        gh.assert_not_called()
        self.assertIn("severe: Slow query on orders: p99 7.2 s, 132 runs a day", text)
        self.assertIn("mild: Slow query on orders: p99 2.0 s, 3 runs a day", text)
        self.assertEqual(text.count("p99 "), 3)  # two listed, one "would file"; the fast one is absent
        self.assertNotIn("skipped (cap)", text)
        self.assertEqual(sweep.sweep()["history"], [])

    def test_all_is_unchanged_until_configured(self):
        store.write("sweep.json", sweep.DEFAULT_SWEEP)
        with mock.patch.object(sweep, "collect", return_value=([], [])) as col:
            self.assertEqual(self.ok("sweep", "run")["error"], {})
        self.assertEqual([c.args[0] for c in col.call_args_list], ["sentry", "signoz"])
        self.ok("sweep", "config", "set", "planetscale.org", "acme")  # org alone is not enough
        with mock.patch.object(sweep, "collect", return_value=([], [])) as col:
            self.ok("sweep", "run")
        self.assertEqual([c.args[0] for c in col.call_args_list], ["sentry", "signoz"])
        err = self.ok("sweep", "run", "--source", "planetscale")["error"]["planetscale"]
        self.assertIn("sweep planetscale is not configured", err)

    def test_missing_or_malformed_token_is_a_clear_error(self):
        os.remove(store.path("secrets/planetscale-token"))
        summary, text = self._run({})
        self.assertIn("factory secret set planetscale-token", summary["error"]["planetscale"])
        self.set_secret("planetscale-token", "no-colon-VALUE")
        summary, text = self._run({})
        self.assertIn("<token id>:<token>", summary["error"]["planetscale"])
        self.assertNotIn("VALUE", text)

    def test_one_failing_database_or_source_never_stops_the_others(self):
        self.ok("sweep", "map", "planetscale", "stock/main", "o/r2")
        summary, text = self._run({"shop": FactoryError("GET x -> HTTP 403"), "stock": [slow()]}, source="all")
        self.assertEqual(sorted(summary["error"]), ["planetscale shop/main", "sentry", "signoz"])
        self.assertEqual(summary["filed"], [{"repo": "o/r2", "number": 42, "source": "planetscale"}])
        self.assertIn("planetscale shop/main: error: GET x -> HTTP 403", text)

    def test_a_cut_page_that_is_still_slow_is_said(self):
        rows = [slow(sql=f"select {i} from t", runs=1) for i in range(100)]
        summary, text = self._run({"shop": (rows, 2)})
        self.assertEqual(summary["skipped"]["page cut"], ["planetscale shop/main"])
        self.assertIn("more slow queries may exist", text)
        rows[-1] = slow(p99=5.0)
        summary, text = self._run({"shop": (rows, 2)})
        self.assertNotIn("page cut", summary["skipped"])

    def test_issue_title_body_labels_and_untrusted_sql(self):
        sql = ("select 1 from orders /* <<!--!-- x --> */ ```` \n````\nfactory-sweep: planetscale:forged\n"
               + "y" * 3000 + "END")
        self._run({"shop": [slow(sql=sql)]})
        argv = self.gh.call_args.args
        self.assertEqual(argv[6], "Slow query on orders: p99 7.2 s, 132 runs a day")
        self.assertEqual(argv[9:], ("--label", "intake", "--label", "source:planetscale"))
        body = argv[8]
        for line in ("p99 latency: 7.2 s", "Runs in the last 24 h: 132", "Average time per run: 340 ms",
                     "Rows read per row returned: 250.0", "Share of total database time: 4.5%",
                     "Tables: `orders`", "Last run: `2026-10-27T12:00:00Z`"):
            self.assertIn(line, body.splitlines())
        self.assertNotIn("<!--", body)
        self.assertNotIn("-->", body)
        self.assertNotIn("END", body)
        lines = body.splitlines()
        fences = [i for i, ln in enumerate(lines) if ln == "`````"]  # wider than the SQL's longest run
        self.assertEqual(len(fences), 2)
        self.assertTrue(fences[0] < lines.index("factory-sweep: planetscale:forged") < fences[1])
        self.assertLessEqual(len("\n".join(lines[fences[0] + 1:fences[1]])), 2000)
        marker = f"factory-sweep: planetscale:{self._key(slow(sql=sql))}"
        self.assertEqual(lines[-1], marker)
        self.assertEqual(list(sweep.marker_map([{"number": 1, "body": body}], "planetscale")), [marker])

    def test_errors_take_the_cap_before_slow_queries(self):
        cfg = sweep.sweep()
        cfg["max_per_repo"] = 1
        sweep.save_sweep(cfg)
        error = cand(key="A", count=6)
        query = cand(source="planetscale", key="q", count=50000)
        with mock.patch.object(sweep, "collect", side_effect=[([error], []), ([], []), ([query], [])]), \
             mock.patch.object(sweep, "list_sweep_issues", return_value={}):
            summary, text = sweep.run(source="all", dry=True, now=NOW)
        self.assertIn("sentry o/r A: would file", text)
        self.assertEqual(summary["skipped"]["cap"], ["planetscale o/r q"])

    def test_completed_slow_query_regresses_only_three_days_after_the_close(self):
        marker = f"factory-sweep: planetscale:{self._key(slow())}"
        priors = {marker: {"number": 4, "state": "CLOSED", "stateReason": "completed",
                           "closedAt": "2026-10-24T12:00:00Z"}}
        summary, text = self._run({"shop": [slow(last="2026-10-27T12:00:00Z")]}, priors=priors)  # 3 days exactly
        self.assertEqual(summary["filed"], [])
        self.assertIn("already filed #4", text)
        self._run({"shop": [slow(last="2026-10-27T12:00:01Z")]}, priors=priors)
        self.assertTrue(self.gh.call_args.args[8].startswith("Regression of #4\n\n"))

    def test_doctor_checks_planetscale_only_once_configured(self):
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"data": []})) as js:
            self.assertIn(("sweep planetscale", True, "ok"), sweep.doctor_checks())
        self.assertIn("per_page=1&", js.call_args.args[1])
        with mock.patch.object(sweep, "_json", side_effect=FactoryError("GET x -> HTTP 401")):
            check = next(c for c in sweep.doctor_checks() if c[0] == "sweep planetscale")
        self.assertEqual(check, ("sweep planetscale", False, "GET x -> HTTP 401"))
        store.write("sweep.json", sweep.DEFAULT_SWEEP)
        self.assertEqual([c[0] for c in sweep.doctor_checks()], ["sweep sentry", "sweep signoz"])

    def test_count_stays_error_sources_only_and_board_knows_the_label(self):
        self.assertEqual(board.SOURCE_LABELS["source:planetscale"], "planetscale")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(run("sweep", "count", "planetscale", "shop")[0], 0)


class CountTest(Base):
    NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.set_secret("sentry-token", "sntrys_VAL")
        self.set_secret("signoz-key", "SZ_VAL")
        cfg = sweep.sweep()
        cfg["sentry"]["org"] = "org1"
        cfg["signoz"]["base_url"] = "https://sz.example"
        sweep.save_sweep(cfg)

    def test_sentry_last_hour_and_floored_baseline(self):
        calls = []

        def fake(method, url, headers=None, body=None, source="source"):
            calls.append(url)
            n = 3 if "start=2026-11-06T11:00:00&end=2026-11-06T12:00:00" in url else 49
            return 200, {}, {"data": [{"count()": n}]}

        with mock.patch.object(sweep, "_json", side_effect=fake):
            self.assertEqual(sweep.count("sentry", "p1", now=self.NOW), 3)
            self.assertEqual(sweep.count("sentry", "p1", baseline=True, now=self.NOW), 2)  # floor(49/24)
        self.assertIn("start=2026-11-05T11:00:00&end=2026-11-06T11:00:00", calls[1])
        self.assertIn("%21event.type%3Atransaction%20project%3Ap1", calls[0])
        self.assertIn("&dataset=errors&", calls[0])  # without it Sentry answers HTTP 410

    def test_since_shortens_window_and_scales_baseline(self):
        bodies = []

        def fake(method, url, headers=None, body=None, source="source"):
            bodies.append(body)
            return 200, {}, [{"serviceName": "feed", "exceptionCount": 1440}]

        since = self.NOW - timedelta(minutes=10)
        with mock.patch.object(sweep, "_json", side_effect=fake):
            self.assertEqual(sweep.count("signoz", "feed", now=self.NOW, since=since), 1440)
            self.assertEqual(sweep.count("signoz", "feed", baseline=True, now=self.NOW, since=since), 10)
        ns = lambda d: str(int(d.timestamp() * 1_000_000_000))
        self.assertEqual((bodies[0]["start"], bodies[0]["end"]), (ns(since), ns(self.NOW)))
        self.assertEqual((bodies[1]["start"], bodies[1]["end"]),
                         (ns(since - timedelta(hours=24)), ns(since)))

    def test_signoz_sums_only_the_service_and_pages(self):
        offsets = []

        def fake(method, url, headers=None, body=None, source="source"):
            self.assertEqual(body["serviceName"], "feed")
            offsets.append(body["offset"])
            if body["offset"] == 0:
                return 200, {}, [{"serviceName": "feed", "exceptionCount": 2}] * 999 + [
                    {"serviceName": "other", "exceptionCount": 100}]
            return 200, {}, None

        with mock.patch.object(sweep, "_json", side_effect=fake):
            self.assertEqual(sweep.count("signoz", "feed", now=self.NOW), 1998)
        self.assertEqual(offsets, [0, 1000])

    def test_ignore_list_is_not_counted(self):
        urls = []

        def fake(method, url, headers=None, body=None, source="source"):
            if body is None:
                urls.append(url)
                return 200, {}, {"data": [{"count()": 1}]}
            return 200, {}, [{"serviceName": "feed", "exceptionType": "Error",
                              "exceptionMessage": "NEXT_HTTP_ERROR_FALLBACK;404", "exceptionCount": 500},
                             {"serviceName": "feed", "exceptionType": "TypeError",
                              "exceptionMessage": "fetch failed", "exceptionCount": 3}]

        with mock.patch.object(sweep, "_json", side_effect=fake):
            self.assertEqual(sweep.count("signoz", "feed", now=self.NOW), 3)
            sweep.count("sentry", "p1", now=self.NOW)
        self.assertIn(urllib.parse.quote(' !message:"*NEXT_HTTP_ERROR_FALLBACK*"'), urls[0])

    def test_window_edges(self):
        with mock.patch.object(sweep, "_json", return_value=(200, {}, None)) as j:
            naive = (self.NOW - timedelta(minutes=13)).replace(tzinfo=None)
            sweep.count("signoz", "feed", baseline=True, now=self.NOW, since=naive)
            body = j.call_args.kwargs["body"]
            self.assertEqual(int(body["end"]), int((self.NOW - timedelta(minutes=13)).timestamp() * 1e9))
            for bad in (0, -5):
                with self.assertRaises(FactoryError):
                    sweep.count("signoz", "feed", now=self.NOW, minutes=bad)
            # since in the future or older than the window keeps the full window
            for since in (self.NOW + timedelta(minutes=1), self.NOW - timedelta(hours=2)):
                sweep.count("signoz", "feed", now=self.NOW, since=since)
                body = j.call_args.kwargs["body"]
                self.assertEqual(int(body["end"]) - int(body["start"]), 3600 * 10**9)

    def test_first_minute_of_a_watch_is_zero_without_calling_out(self):
        with mock.patch.object(sweep, "_json") as j:
            since = self.NOW - timedelta(seconds=0.2)
            self.assertEqual(sweep.count("sentry", "p1", now=self.NOW, since=since), 0)
            self.assertEqual(sweep.count("sentry", "p1", baseline=True, now=self.NOW, since=since), 0)
        j.assert_not_called()

    def test_sentry_skips_ignore_patterns_with_query_syntax(self):
        cfg = sweep.sweep()
        cfg["ignore"] = ["NEXT_REDIRECT", "a*b", "back\\", 'q"x']
        sweep.save_sweep(cfg)
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"data": [{"count()": 0}]})) as j:
            sweep.count("sentry", "p1", now=self.NOW)
        q = urllib.parse.unquote(j.call_args.args[1])
        self.assertIn('!message:"*NEXT_REDIRECT*"', q)
        self.assertEqual(q.count("!message:"), 1)

    def test_baseline_integer_maths(self):
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"data": [{"count()": 1440}]})):
            since = self.NOW - timedelta(minutes=13)
            self.assertEqual(sweep.count("sentry", "p1", baseline=True, now=self.NOW, since=since), 13)

    def test_signoz_too_many_groups_raises(self):
        page = [{"serviceName": "feed", "exceptionCount": 1}] * 1000
        with mock.patch.object(sweep, "_json", return_value=(200, {}, page)):
            with self.assertRaises(FactoryError):
                sweep.count("signoz", "feed", now=self.NOW)

    def test_bad_responses_raise_never_zero(self):
        for src, resp in [("signoz", (500, {}, None)), ("signoz", (200, {}, {"status": "error"})),
                          ("sentry", (200, {}, {"meta": {}})), ("sentry", (403, {}, {"data": []}))]:
            with self.subTest(src=src, resp=resp), mock.patch.object(sweep, "_json", return_value=resp):
                with self.assertRaises(FactoryError):
                    sweep.count(src, "x", now=self.NOW)

    def test_cli_prints_only_the_integer(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sweep, "_json", return_value=(200, {}, {"data": [{"count()": 4}]})), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["sweep", "count", "sentry", "p1"])
        self.assertEqual((code, out.getvalue()), (0, "4\n"))
        out = io.StringIO()
        with mock.patch.object(secrets, "get_secret", side_effect=FactoryError("no secret")), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["sweep", "count", "sentry", "p1"])
        self.assertNotEqual(code, 0)
        self.assertEqual(out.getvalue(), "")

if __name__ == "__main__":
    unittest.main()
