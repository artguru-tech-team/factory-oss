import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import config, store, uptime


def _kuma_payload(status=0, monitor_id=42, name="Acme Web", msg="502 Bad Gateway",
                  time_str="2026-11-30 12:00:00", ping=None, url="https://acme.example.com",
                  top_msg=None):
    return {
        "heartbeat": {"status": status, "msg": msg, "time": time_str, "ping": ping},
        "monitor": {"id": monitor_id, "name": name, "url": url},
        "msg": top_msg if top_msg is not None else f"[{name}] {msg}",
    }


class UptimeAlertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        config.set_value("uptime.project", "acme-run")
        store.save_project({"id": "acme-run", "product": "acme", "name": "Acme run", "kind": "build",
                            "phases": [{"name": "Run", "total": 1, "merged": 0}]})

    def test_notice_without_heartbeat_is_logged_not_filed(self):
        # Kuma's Test button and certificate warnings send heartbeat null
        code, body = uptime.handle_alert({"heartbeat": None, "monitor": None, "msg": "Testing"})
        self.assertEqual((code, body.get("ignored")), (200, True))
        self.assertEqual(store.inbox()["items"], [])
        [row] = uptime.recent_alerts()
        self.assertEqual((row["status"], row["msg"], row["item"]), (None, "Testing", None))

    def test_unused_fields_of_any_type_still_file_the_down(self):
        code, body = uptime.handle_alert({
            "heartbeat": {"status": 0, "msg": 123, "ping": "fast", "time": None},
            "monitor": {"id": 1, "name": "X", "url": 99}, "msg": ["odd"]})
        self.assertEqual(code, 200)
        self.assertEqual(store.inbox()["items"][0]["uptime"], 1)

    def test_long_message_is_capped(self):
        uptime.handle_alert(_kuma_payload(status=0, monitor_id=1, msg="X" * 60000))
        it = store.inbox()["items"][0]
        self.assertLess(len(it["context"]), 2100)
        self.assertLess(len(uptime.recent_alerts()[0]["msg"]), 2100)

    def test_unknown_project_returns_503_and_files_nothing(self):
        config.set_value("uptime.project", "no-such")
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=1))
        self.assertEqual(code, 503)
        self.assertIn("no-such", body["error"])
        self.assertEqual(store.inbox()["items"], [])

    def test_project_hidden_from_the_page_returns_503(self):
        store.save_project({"id": "acme-new", "product": "acme", "name": "New", "kind": "build", "phases": []})
        config.set_value("uptime.project", "acme-new")
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=1))
        self.assertEqual(code, 503)
        self.assertIn("not on the page", body["error"])

    def test_torn_line_skipped_not_fatal(self):
        uptime.handle_alert(_kuma_payload(status=0, monitor_id=1))
        with open(store.path("uptime.jsonl"), "a") as f:
            f.write('{"at": "2026-11-30T12:0')
        self.assertEqual([r["monitor"] for r in uptime.recent_alerts()], [1])

    def test_tail_read_drops_the_cut_first_line(self):
        row = json.dumps({"monitor": 9, "msg": "y" * 300})
        with open(store.path("uptime.jsonl"), "w") as f:
            f.write((row + "\n") * 1000)  # about 320 KB, more than the tail read
        rows = uptime.recent_alerts(n=5000)
        self.assertTrue(all(r.get("monitor") == 9 for r in rows))
        self.assertLess(len(rows), 1000)

    def test_malformed_project_file_is_503_not_500(self):
        store.write("products/old/projects/bad.json", {"product": "old", "name": "Bad", "phases": []})
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=1))
        self.assertEqual(code, 200)  # the configured project still files
        config.set_value("uptime.project", "acme-run")
        store.write("products/acme/projects/acme-run.json", {"id": "acme-run", "product": "acme"})
        self.assertEqual(uptime.handle_alert(_kuma_payload(status=0, monitor_id=2))[0], 503)

    def test_line_separator_in_msg_keeps_the_row(self):
        uptime.handle_alert({"heartbeat": None, "monitor": None, "msg": "a\u2028b"})
        self.assertEqual(uptime.recent_alerts()[0]["msg"], "a\u2028b")

    def test_status_page_over_the_cap_says_so(self):
        config.set_value("uptime.url", "https://status.example.com")
        config.set_value("uptime.status_page", "acme")
        big = io.BytesIO(b" " * (uptime.MAX_READ + 1))
        st = uptime.status(fetch=lambda url, timeout: big)
        self.assertIn("larger than", st["error"])

    def test_extra_never_replaces_a_core_key(self):
        it = store.add_ask_item("acme-run", "urgent", "t", "s", "c", [], "a", "w", "me", None,
                                extra={"id": "x9", "uptime": 5})
        self.assertNotEqual(it["id"], "x9")
        self.assertEqual(it["uptime"], 5)

    def test_down_creates_one_urgent_item_with_uptime_id(self):
        config.set_value("uptime.thread", "t-ops")
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=7, name="Acme API",
                                                       msg="line1\nline2\nline3\nline4",
                                                       time_str="2026-11-30T12:00:00Z"))
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        item_id = body["item"]

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        it = box["items"][0]
        self.assertEqual(it["id"], item_id)
        self.assertEqual(it["kind"], "urgent")
        self.assertEqual(it["project"], "acme-run")
        self.assertEqual(it["from"], "uptime")
        self.assertEqual(it["thread"], "t-ops")
        self.assertEqual(it["uptime"], 7)
        self.assertEqual(it["title"], "Down: Acme API")
        self.assertLessEqual(len(it["context"].splitlines()), 3)
        self.assertIn("2026-11-30T12:00:00Z", it["context"])
        self.assertEqual(it["reco"], "a")
        self.assertEqual(it["why"], "fastest way back up")
        self.assertEqual([k for k, _ in it["options"]], ["a", "b", "c"])

    def test_title_truncated_to_80_chars(self):
        long_name = "A" * 100
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=9, name=long_name))
        self.assertEqual(code, 200)
        it = store.inbox()["items"][0]
        self.assertEqual(len(it["title"]), 80)
        self.assertTrue(it["title"].startswith("Down: A"))

    def test_second_down_dedupes(self):
        code1, body1 = uptime.handle_alert(_kuma_payload(status=0, monitor_id=7, name="Acme API"))
        code2, body2 = uptime.handle_alert(_kuma_payload(status=0, monitor_id=7, name="Acme API", msg="still down"))
        self.assertEqual(code1, 200)
        self.assertEqual(code2, 200)
        self.assertEqual(body2["item"], body1["item"])
        self.assertTrue(body2.get("deduped"))
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_up_closes_open_item_and_lands_in_resolved(self):
        _, down_body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=12, name="Acme Worker"))
        item_id = down_body["item"]

        code, up_body = uptime.handle_alert(_kuma_payload(status=1, monitor_id=12, name="Acme Worker", msg="200 OK", ping=45))
        self.assertEqual(code, 200)
        self.assertEqual(up_body["item"], item_id)

        box = store.inbox()
        self.assertEqual(box["items"], [])
        self.assertEqual(len(box["resolved"]), 1)
        self.assertEqual(box["resolved"][0]["id"], item_id)
        self.assertEqual(box["resolved"][0]["uptime"], 12)

        # Second up with no open item is a clean 200
        code2, up_body2 = uptime.handle_alert(_kuma_payload(status=1, monitor_id=12, name="Acme Worker", msg="200 OK"))
        self.assertEqual(code2, 200)
        self.assertIsNone(up_body2["item"])

    def test_pending_and_maintenance_ignored(self):
        for st in (2, 3):
            code, body = uptime.handle_alert(_kuma_payload(status=st, monitor_id=3, name="Acme Web"))
            self.assertEqual(code, 200)
            self.assertTrue(body.get("ignored"))
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(uptime.recent_alerts(), [])

    def test_bad_body_returns_400(self):
        bad_payloads = [
            "not-a-dict",
            [],
            {},
            {"heartbeat": "bad", "monitor": {"id": 1, "name": "X"}},
            {"heartbeat": {"status": 0}, "monitor": "bad"},
            {"heartbeat": {"status": True}, "monitor": {"id": 1, "name": "X"}},
            {"heartbeat": {"status": "0"}, "monitor": {"id": 1, "name": "X"}},
            {"heartbeat": {"status": 9}, "monitor": {"id": 1, "name": "X"}},
            {"heartbeat": {"status": 0}, "monitor": {"id": "1", "name": "X"}},
            {"heartbeat": {"status": 0}, "monitor": {"id": True, "name": "X"}},
            {"heartbeat": {"status": 0}, "monitor": {"id": 1, "name": ""}},
        ]
        for bad in bad_payloads:
            code, body = uptime.handle_alert(bad)
            self.assertEqual(code, 400, f"expected 400 for {bad!r}, got {code} {body}")

    def test_missing_uptime_project_returns_503(self):
        store.write("config.json", {})
        code, body = uptime.handle_alert(_kuma_payload(status=0, monitor_id=1, name="Acme Web"))
        self.assertEqual(code, 503)
        self.assertIn("error", body)
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(uptime.recent_alerts(), [])

    def test_recent_alerts_order(self):
        for ts, fn in (
            ("2026-11-30T10:00:00Z", lambda: uptime.handle_alert(_kuma_payload(status=0, monitor_id=1, name="One", msg="down 1"))),
            ("2026-11-30T10:05:00Z", lambda: uptime.handle_alert(_kuma_payload(status=1, monitor_id=1, name="One", msg="ok 1"))),
            ("2026-11-30T10:10:00Z", lambda: uptime.handle_alert(_kuma_payload(status=0, monitor_id=2, name="Two", msg="down 2"))),
        ):
            with mock.patch.object(store, "now_iso", return_value=ts):
                fn()

        alerts = uptime.recent_alerts(2)
        self.assertEqual(len(alerts), 2)
        self.assertEqual([a["name"] for a in alerts], ["Two", "One"])
        self.assertEqual([a["status"] for a in alerts], [0, 1])
        self.assertEqual(alerts[0]["at"], "2026-11-30T10:10:00Z")
        self.assertEqual(uptime.recent_alerts(0), [])


class UptimeStatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_non_string_config_is_an_error_not_unconfigured(self):
        config.set_value("uptime.url", "https://status.example.com")
        config.set_value("uptime.status_page", 5)
        st = uptime.status(fetch=lambda *a, **k: self.fail("no fetch"))
        self.assertEqual((st["configured"], st["error"]), (True, "uptime.status_page must be a string"))

    def test_unknown_heartbeat_status_becomes_none(self):
        config.set_value("uptime.url", "https://status.example.com")
        config.set_value("uptime.status_page", "acme")
        docs = {"/api/status-page/acme": {"publicGroupList": [{"name": "G", "monitorList": [{"id": 1, "name": "M"}]}]},
                "/api/status-page/heartbeat/acme": {"heartbeatList": {"1": [{"status": "up"}]}, "uptimeList": {}}}
        st = uptime.status(fetch=lambda url, timeout: docs[url.split("example.com")[1]])
        self.assertIsNone(st["groups"][0]["monitors"][0]["status"])

    def test_unconfigured_returns_configured_false(self):
        st = uptime.status()
        self.assertEqual(st, {"configured": False, "error": None, "groups": []})

    def test_status_maps_groups_heartbeats_and_uptime(self):
        config.set_value("uptime.url", "https://status.example.com/")
        config.set_value("uptime.status_page", "acme-prod")
        calls = []

        def fake_fetch(url, timeout=5):
            calls.append((url, timeout))
            if url == "https://status.example.com/api/status-page/acme-prod":
                return json.dumps({
                    "publicGroupList": [
                        {"name": "Acme", "monitorList": [{"id": 1, "name": "Web"}, {"id": 2, "name": "API"}]},
                        {"name": "Beta", "monitorList": [{"id": 3, "name": "Worker"}]},
                    ]
                }).encode("utf-8")
            if url == "https://status.example.com/api/status-page/heartbeat/acme-prod":
                return json.dumps({
                    "heartbeatList": {
                        "1": [
                            {"status": 0, "time": "2026-11-30 11:55:00", "msg": "502", "ping": None},
                            {"status": 1, "time": "2026-11-30 12:00:00", "msg": "200 OK", "ping": 84},
                        ],
                        "2": [
                            {"status": 0, "time": "2026-11-30 12:00:00", "msg": "Timeout", "ping": None},
                        ],
                    },
                    "uptimeList": {"1_24": 0.995, "2_24": 0.85, "3_24": 1.0},
                }).encode("utf-8")
            raise AssertionError(f"unexpected url {url}")

        st = uptime.status(fetch=fake_fetch)
        self.assertEqual(len(calls), 2)
        self.assertTrue(st["configured"])
        self.assertIsNone(st["error"])
        self.assertEqual(len(st["groups"]), 2)
        acme_mons = st["groups"][0]["monitors"]
        self.assertEqual(acme_mons[0], {
            "id": 1, "name": "Web", "status": 1, "ping": 84, "uptime24": 0.995,
            "msg": "200 OK", "time": "2026-11-30 12:00:00",
        })
        self.assertEqual(acme_mons[1], {
            "id": 2, "name": "API", "status": 0, "ping": None, "uptime24": 0.85,
            "msg": "Timeout", "time": "2026-11-30 12:00:00",
        })
        worker = st["groups"][1]["monitors"][0]
        self.assertIsNone(worker["status"])
        self.assertEqual(worker["uptime24"], 1.0)

    def test_status_turns_exception_into_error(self):
        config.set_value("uptime.url", "https://status.example.com")
        config.set_value("uptime.status_page", "acme")

        def boom(url, timeout=5):
            raise OSError("connection refused")

        st = uptime.status(fetch=boom)
        self.assertTrue(st["configured"])
        self.assertIn("connection refused", st["error"])
        self.assertEqual(st["groups"], [])

    def test_status_turns_bad_json_into_error(self):
        config.set_value("uptime.url", "https://status.example.com")
        config.set_value("uptime.status_page", "acme")

        st = uptime.status(fetch=lambda url, timeout=5: b"{not json")
        self.assertTrue(st["configured"])
        self.assertIsNotNone(st["error"])
        self.assertEqual(st["groups"], [])
