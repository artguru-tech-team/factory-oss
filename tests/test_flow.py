import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, ask, config, flow, pm, serve, sources, store
from tests.test_ask import Base

NOW = datetime(2030, 3, 10, 12, 0, tzinfo=timezone.utc)
ago = lambda **kw: store.iso(NOW - timedelta(**kw))


def life(rid, stage_name, days=None, **kw):
    return {"id": rid, "project": None if ":" in rid else rid, "title": rid.title(), "product": "acme",
            "stageName": stage_name, "days": days, "limit": pm.STUCK_DAYS.get(stage_name), "stuck": False,
            "note": "latest update", "asked": None, **kw}


def snapshot(*rows, at=None):
    store.write(pm.SNAP_REL, {"at": at or ago(hours=2), "lifecycle": list(rows), "errors": {"life": []}})


def card(n, col, **kw):
    return {"id": f"acme/shop#{n}", "num": n, "col": col, "repo": "acme/shop", "product": "acme", "title": f"Bug {n}",
            "stuck": False, "pr": None, "url": f"https://example.test/{n}", **kw}


def board(*cards, **kw):
    store.write("board-cache.json", {"cards": list(cards), "fetchedAt": ago(minutes=5), "error": None,
                                     "repoErrors": {}, **kw})


def feature_record(n, at, cur="run", project="widgets", **kw):
    store.write(f"features/f{n}.json", {"id": f"f{n}", "project": project, "product": "acme", "idea": "idea",
                                        "at": at, "cur": cur, "since": ago(hours=5), **kw})


class FlowBase(Base):
    def setUp(self):
        super().setUp()
        store.write("inbox.json", {"seq": 0, "items": [], "resolved": []})
        no_github = mock.patch.object(sources, "gh_json", side_effect=AssertionError("Flow must not call GitHub"))
        no_github.start()
        self.addCleanup(no_github.stop)

    def rows(self):
        return {r["id"]: r for r in flow.data(NOW)["rows"]}


class StageTest(FlowBase):
    def test_every_pm_stage_maps_to_a_flow_stage(self):
        want = {"Signal": 0, "Roadmap": 0, "Prototype": 1, "Validated": 2, "Build": 3, "Review": 4, "Develop": 4,
                "Prod": 5, "Announced": 5, "Day 7": 6, "Day 30": 6}
        self.assertEqual(sorted(want), sorted(pm.STAGES))
        snapshot(*[life(f"acme:{i}", name) for i, name in enumerate(want)], life("acme:none", None))
        got = self.rows()
        self.assertEqual({name: got[f"acme:{i}"]["stage"] for i, name in enumerate(want)}, want)
        self.assertEqual(got["acme:none"]["stage"], 0)

    def test_a_feature_record_by_its_step(self):
        for at, extra, want in ((1, {}, 1), (2, {"ask_id": "d9"}, 1), (2, {}, 2), (3, {}, 3), (4, {}, 4), (6, {}, 4),
                                (7, {"cur": "done"}, 5)):
            feature_record(1, at, **extra)
            self.assertEqual(self.rows()["widgets"]["stage"], want, (at, extra))

    def test_bugs_enter_at_build(self):
        store.write("release.json", {"products": {"shop": {"repo": "acme/shop"}}, "shipped_prs": {"shop": [8]},
                                     "journal": []})
        pr = lambda n: {"number": n, "repo": "acme/shop"}
        board(card(1, "intake"), card(2, "triage"), card(3, "building"), card(4, "review"), card(5, "waiting"),
              card(6, "merged", pr=pr(7)), card(7, "merged", pr=pr(8)))
        with mock.patch.object(flow.release, "release", return_value=store.read("release.json", {})):
            got = self.rows()
        self.assertEqual([got[f"acme/shop#{n}"]["stage"] for n in range(1, 8)], [3, 3, 3, 4, 3, 4, 5])
        self.assertTrue(got["acme/shop#5"]["waitsOnYou"])
        self.assertFalse(got["acme/shop#4"]["waitsOnYou"])
        self.assertEqual({r["type"] for r in got.values() if "#" in r["id"]}, {"bug"})

    def test_a_waiting_bug_keeps_the_stage_it_was_last_seen_in(self):
        board(card(1, "review"))
        flow.record(NOW)
        board(card(1, "waiting"))
        row = self.rows()["acme/shop#1"]
        self.assertEqual((row["stage"], row["waitsOnYou"]), (4, True))


class AgeTest(FlowBase):
    def test_unknown_until_a_stage_change_is_seen(self):
        board(card(1, "building"))
        flow.record(NOW - timedelta(days=9))  # first sight: it may have been building for a month
        self.assertEqual((self.rows()["acme/shop#1"]["age"], self.rows()["acme/shop#1"]["since"]), (None, None))
        board(card(1, "review"))
        flow.record(NOW - timedelta(days=4))
        row = self.rows()["acme/shop#1"]
        self.assertEqual((row["age"], row["limitDays"], row["over"]), ("4d", pm.STUCK_DAYS["Review"], True))
        flow.record(NOW)  # the same stage keeps its time
        self.assertEqual(self.rows()["acme/shop#1"]["age"], "4d")
        events = store.events(typ="item.stage")["events"]
        self.assertEqual([(e["item"], e["from"], e["stage"]) for e in events],
                         [("acme/shop#1", None, "Build"), ("acme/shop#1", "Build", "Review")])

    def test_days_from_the_snapshot_hours_from_a_timestamp(self):
        snapshot(life("acme:old", "Roadmap", 20, stuck=True), life("acme:new", "Roadmap"))
        feature_record(1, 3)
        got = self.rows()
        self.assertEqual((got["acme:old"]["age"], got["acme:old"]["over"], got["acme:old"]["next"]),
                         ("20d", True, "No prototype yet"))
        self.assertEqual((got["acme:new"]["age"], got["acme:new"]["over"]), (None, False))
        self.assertEqual((got["widgets"]["age"], got["widgets"]["limitDays"]), ("5h", pm.STUCK_DAYS["Build"]))


class MergeTest(FlowBase):
    def test_one_row_for_a_project_seen_twice(self):
        snapshot(life("widgets", "Roadmap", 3))
        feature_record(1, 3)
        feature_record(2, 4)
        rows = flow.data(NOW)["rows"]
        self.assertEqual([(r["id"], r["stage"], r["title"]) for r in rows], [("widgets", 4, "Widgets")])

    def test_an_open_record_beats_a_released_one(self):
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 4)
        feature_record(2, 7, cur="done", doneAt=ago(hours=1))
        self.assertEqual(self.rows()["widgets"]["stage"], 4)

    def test_an_old_release_does_not_override_a_newer_snapshot(self):
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 7, cur="done", doneAt=ago(days=5))
        self.assertEqual(self.rows()["widgets"]["stage"], 3)

    def test_closed_and_parked_projects_leave(self):
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 3)
        p = store.find_project("widgets")
        store.save_project({**p, "closedAt": ago(hours=1)})
        self.assertEqual(self.rows(), {})

    def test_an_open_question_wins_the_next_action(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        store.write("inbox.json", {"seq": 3, "resolved": [], "items": [
            {"id": "d1", "project": "widgets", "kind": "applied", "title": "FYI"},
            {"id": "d2", "project": "widgets", "kind": "urgent", "title": "For the PM", "for_pm": True},
            {"id": "d3", "project": "widgets", "kind": "urgent", "title": "Pick the retry window"}]})
        row = self.rows()["widgets"]
        self.assertEqual((row["waitsOnYou"], row["next"]), (True, "Pick the retry window"))
        store.write("answers.json", {"d3": {"choice": "a"}})
        self.assertFalse(self.rows()["widgets"]["waitsOnYou"])

    def test_owner_is_the_live_thread_then_the_product_pm_then_you(self):
        snapshot(life("widgets", "Build", 1))
        self.assertEqual(self.rows()["widgets"]["owner"], {"kind": "person", "name": "You"})
        pm.set_thread("t-acme", "acme")
        self.assertEqual(self.rows()["widgets"]["owner"], {"kind": "agent", "name": "Acme PM"})
        feature_record(1, 3, run_id="t-item")  # titled "widgets builder"
        row = self.rows()["widgets"]
        self.assertEqual((row["owner"], row["thread"]), ({"kind": "agent", "name": "Builder"}, "t-item"))


class SourceTest(FlowBase):
    def test_one_unreadable_source_still_lists_the_rest(self):
        snapshot(life("widgets", "Build", 1))
        board(card(1, "building"))
        for broken, left in (("board-cache.json", "widgets"), (pm.SNAP_REL, "acme/shop#1")):
            good = store.read(broken, None)
            store.write_text(broken, "{not json")
            got = flow.data(NOW)
            self.assertEqual([r["id"] for r in got["rows"]], [left], broken)
            self.assertTrue(got["warnings"], broken)
            store.write(broken, good)
        self.assertEqual(flow.data(NOW)["warnings"], [])

    def test_a_failing_source_forgets_nothing(self):
        board(card(1, "building"))
        snapshot()
        flow.record(NOW)
        store.write_text("board-cache.json", "{not json")
        flow.record(NOW)
        self.assertIn("acme/shop#1", store.read(flow.REL, {}))
        board()
        flow.record(NOW)
        self.assertEqual(store.read(flow.REL, {}), {})

    def test_no_pm_run_yet_says_so(self):
        self.assertEqual(flow.data(NOW)["warnings"], [flow.NO_SNAPSHOT])

    def test_a_row_without_a_project_is_an_ask_context(self):
        board(card(1, "building"))
        self.assertEqual(ask.route("item", "acme/shop#1")["ctx"],
                         {"kind": "item", "id": "acme/shop#1", "label": "Bug 1", "product": "acme"})
        with self.assertRaises(ask.Unknown):
            ask.route("item", "acme/shop#2")


class ApiTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.key = store.key()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}/api/flow?k={self.key}"

    def get(self, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url, headers=headers or {}), timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_only_the_owner_reads_it(self):
        board(card(1, "building"))
        status, got = self.get()
        self.assertEqual((status, len(got["rows"]), len(got["stages"])), (200, 1, 7))
        config.set_value("team.people", json.dumps({
            "olive": {"email": "olive@example.com", "role": "owner"},
            "pat": {"email": "pat@example.com", "projects": {"widgets": "pm"}}}), as_json=True)
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="pat@example.com"):
            status, got = self.get({"Cf-Ray": "x"})
        self.assertEqual((status, got.get("refused"), "rows" in got), (403, "role", False))


if __name__ == "__main__":
    unittest.main()
