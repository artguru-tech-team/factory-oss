import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import quote

from factory import access_jwt, ask, assign, build, config, feature, flow, growth, levels, pm, relay, runner, serve, sources, store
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


def launched(title):
    """The run id a T3 feature launch really returns."""
    with mock.patch.object(assign, "dispatcher", return_value="t-factory"), \
            mock.patch.object(assign, "quota_hint", return_value="any"), mock.patch.object(relay, "enqueue_message"):
        return runner.T3Runner().launch("brief", title)


def questions(*items, **kw):
    store.write("inbox.json", {"seq": 9, "resolved": [], "items": [
        {"project": "widgets", "kind": "urgent", "title": qid, "id": qid, **extra} for qid, extra in items]})


def feature_record(n, at, cur="run", project="widgets", **kw):
    store.write(f"features/f{n}.json", {"id": f"f{n}", "project": project, "product": "acme", "idea": "idea",
                                        "at": at, "cur": cur, "since": ago(hours=5), **kw})


class FlowBase(Base):
    def setUp(self):
        super().setUp()
        store.write("inbox.json", {"seq": 0, "items": [], "resolved": []})
        for c in (pm._launch_cache, pm._retry_at, pm._refreshing):  # the T3 sessions read is cached across calls
            c.clear()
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
        store.write(flow.REL, {"acme/shop#1": {"stage": 1, "at": None}})  # a bug never goes below Build
        self.assertEqual(self.rows()["acme/shop#1"]["stage"], 3)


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

    def test_the_limit_itself_is_not_over(self):
        board(card(1, "building"))
        flow.record(NOW - timedelta(days=9))
        board(card(1, "review"))
        flow.record(NOW - timedelta(days=pm.STUCK_DAYS["Review"]))
        self.assertFalse(self.rows()["acme/shop#1"]["over"])

    def test_an_old_snapshot_ages_to_now(self):
        snapshot(life("acme:a", "Build", 1), life("acme:b", "Build", 1, unread=True), at=ago(days=10))
        got = self.rows()
        self.assertEqual((got["acme:a"]["age"], got["acme:a"]["over"], got["acme:a"]["next"]), ("11d", True, "No update"))
        self.assertFalse(got["acme:b"]["over"])  # the PM could not read its stage: no verdict

    def test_a_stuck_bug_is_marked_not_over(self):
        board(card(1, "building", stuck=True))
        row = self.rows()["acme/shop#1"]
        self.assertEqual((row["stuck"], row["over"], row["age"]), (True, False, None))
        self.assertEqual(row["next"], "Check why it is stuck")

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
        feature_record(1, 3, run_id=launched("widgets builder"))
        row = self.rows()["widgets"]
        self.assertEqual((row["owner"], row["thread"]), ({"kind": "agent", "name": "Builder"}, "t-item"))
        self.assertEqual(ask.route("project", "widgets")["rule"], "t-item")  # the same thread Ask picks
        feature_record(1, 3, run_id=launched("not started yet"))
        self.assertIsNone(self.rows()["widgets"]["thread"])

    def test_failed_subagent_and_disabled_sessions_do_not_own(self):
        store.write("products.json", {"acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": [], "run_labels": []}})
        store.save_project({**store.find_project("widgets"), "match": ["wdg"]})
        snapshot(life("widgets", "Build", 1))
        self.thread("t-fail", "wdg failed", run="failed")
        self.thread("t-odd", "wdg unknown", run="no-such-status")
        self.thread("t-sub", "wdg subagent", run="running", lineage={"relationshipToParent": "subagent"})
        self.thread("t-off", "paused autopilot")
        feature_record(1, 3, run_id=launched("wdg subagent"))
        store.save_autopilot({"paused": False, "projects": {"widgets": {
            "thread": "t-off", "goal": "g", "every_hours": 3, "max_per_day": 3, "enabled": False}}})
        self.assertIsNone(self.rows()["widgets"]["thread"])
        self.thread("t-run", "wdg builder", run="running")
        self.assertIsNone(self.rows()["widgets"]["thread"])  # the sessions read is cached (pm._cached)
        pm._launch_cache.clear()
        self.assertEqual(self.rows()["widgets"]["thread"], "t-run")

    def test_a_run_started_after_the_cached_read_owns_at_once(self):
        snapshot(life("widgets", "Build", 1))
        self.assertIsNone(self.rows()["widgets"]["thread"])  # cached with no session
        self.thread("t-new", "widgets builder", run="running")
        feature_record(1, 3, run_id="t-new")
        self.assertEqual(self.rows()["widgets"]["thread"], "t-new")

    def test_rows_naming_other_runs_do_not_force_a_read_each_time(self):
        snapshot(life("widgets", "Build", 1))
        reads, real = [], flow.t3.connect
        with mock.patch.object(flow.t3, "connect", side_effect=lambda *a, **k: reads.append(1) or real(*a, **k)):
            for _ in range(3):  # a drawer names one row's run, the table another's
                flow._live_threads([{"id": "a", "project": "widgets", "run": "y"}], [], {})
                flow._live_threads([{"id": "b", "project": "widgets", "run": "x"}], [], {})
        self.assertEqual(len(reads), 2)  # the first read, then one more for the run it had not seen

    def test_a_new_run_while_t3_fails_keeps_the_last_good_read(self):
        snapshot(life("widgets", "Build", 1))
        self.thread("t-run", "widgets builder", run="running")
        feature_record(1, 3, run_id="t-run")
        self.assertEqual(self.rows()["widgets"]["thread"], "t-run")
        with mock.patch.object(flow.t3, "connect", side_effect=OSError("gone")), \
                mock.patch.object(pm.time, "time", return_value=time.time() + 61):
            self.rows()  # serves the good read; its background refresh fails
            for _ in range(100):
                if pm._retry_at:
                    break
                threading.Event().wait(0.05)
            self.assertTrue(pm._retry_at, "the refresh thread did not finish")
            feature_record(2, 3, run_id="t-later")  # a run the kept read has not seen
            got = flow.data(NOW)
        self.assertNotIn("sessions could not be read, so owners may be wrong (gone)", got["warnings"])
        self.assertIn("sessions could not be read again, so owners may be out of date", got["warnings"])

    def test_unreadable_sessions_warn_and_a_stale_read_says_so(self):
        snapshot(life("widgets", "Build", 1))
        with mock.patch.object(flow.t3, "connect", side_effect=OSError("gone")):
            got = flow.data(NOW)
        self.assertIn("sessions could not be read, so owners may be wrong (gone)", got["warnings"])
        self.assertEqual(got["rows"][0]["owner"], {"kind": "person", "name": "You"})
        for c in (pm._launch_cache, pm._retry_at):
            c.clear()
        self.thread("t-run", "widgets builder", run="running")
        feature_record(1, 3, run_id=launched("widgets builder"))
        self.assertEqual(self.rows()["widgets"]["thread"], "t-run")  # a good read, kept
        later = time.time() + 61
        with mock.patch.object(flow.t3, "connect", side_effect=OSError("gone")), \
                mock.patch.object(pm.time, "time", return_value=later):
            self.assertEqual(self.rows()["widgets"]["thread"], "t-run")  # served at once; the refresh runs behind it
            for _ in range(100):  # the refresh thread records its failure
                if pm._retry_at:
                    break
                threading.Event().wait(0.05)
            self.assertTrue(pm._retry_at, "the refresh thread did not finish")
            got = flow.data(NOW)
        self.assertEqual(got["rows"][0]["thread"], "t-run")  # the last good read stays
        self.assertIn("sessions could not be read again, so owners may be out of date", got["warnings"])

    def test_resolved_questions_stop_waiting_at_once(self):
        snapshot(life("widgets", "Build", 1, asked="d7"))
        self.assertEqual((self.rows()["widgets"]["waitsOnYou"], self.rows()["widgets"]["next"]), (False, "latest update"))

    def test_the_record_waiting_on_you_is_the_row(self):
        questions(("d1", {}), ("d5", {}))
        feature_record(1, 2, ask_id="d5")
        feature_record(2, 3)
        row = self.rows()["widgets"]
        self.assertEqual((row["stage"], row["waitsOnYou"], row["next"]), (1, True, "d5"))

    def test_a_snoozed_question_does_not_wait_on_you(self):
        snapshot(life("widgets", "Build", 1))
        questions(("d1", {"snooze": {"until": "2999-01-01T08:00:00Z"}}))
        self.assertEqual((self.rows()["widgets"]["waitsOnYou"], self.rows()["widgets"]["next"]), (False, "latest update"))
        questions(("d1", {"snooze": {"until": "2000-01-01T08:00:00Z"}}))
        self.assertTrue(self.rows()["widgets"]["waitsOnYou"])

    def test_an_unstick_question_belongs_to_its_feature(self):
        snapshot(life("widgets", "Build", 1), life("acme:x", "Roadmap", 20))
        questions(("d3", {"from": pm.UNSTICK_SENDER, "feature": "acme:x"}))
        got = self.rows()
        self.assertEqual((got["acme:x"]["waitsOnYou"], got["widgets"]["waitsOnYou"]), (True, False))

    def test_a_release_after_the_snapshot_shows(self):
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 7, cur="done", since=ago(hours=1), doneAt=ago(hours=1))
        self.assertEqual(self.rows()["widgets"]["stage"], 5)

    def test_a_stale_record_does_not_hide_a_later_snapshot_stage(self):
        snapshot(life("widgets", "Day 7", 7))
        feature_record(1, 3, cur="fail", since=ago(days=90))
        row = self.rows()["widgets"]
        self.assertEqual((row["stage"], row["age"], row["next"]), (6, "7d", "latest update"))
        feature_record(1, 3, cur="fail", since=ago(hours=5), msg="boom")  # failed after Day 7 began: it is news
        self.assertEqual((self.rows()["widgets"]["stage"], self.rows()["widgets"]["next"]), (3, "Failed: boom"))
        snapshot(life("widgets", "Build", 1))  # not past the record: even an old failure stands
        feature_record(1, 3, cur="fail", since=ago(days=90), msg="boom")
        self.assertEqual(self.rows()["widgets"]["next"], "Failed: boom")

    def row(self):
        row = self.rows()["widgets"]
        return row["stage"], row["next"]

    def test_a_failure_is_dated_by_its_history_not_its_stage_start(self):
        snapshot(life("widgets", "Review", 3))
        for failed_at, want in ((ago(days=5), (4, "latest update")), (ago(), (3, "Failed: boom now"))):
            feature_record(1, 3, since=ago(days=9))
            feature._fail("f1", "built", "boom now", failed_at)
            self.assertEqual(self.row(), want, failed_at)

    def test_a_stale_record_never_hides_a_fresh_one(self):
        feature_record(1, 3)
        feature_record(2, 4, cur="fail", since=ago(days=90))
        self.assertEqual(self.row(), (3, "Build in progress"))  # no snapshot: the one that moved last
        snapshot(life("widgets", "Day 7", 7))
        self.assertEqual(self.row(), (3, "latest update"))

    def test_an_undated_stage_loses_only_to_a_record_newer_than_the_snapshot(self):
        snapshot(life("widgets", "Day 7"))
        for since, stage in ((ago(days=90), 6), (ago(hours=5), 6), (ago(hours=1), 3)):
            feature_record(1, 3, since=since)
            self.assertEqual(self.row()[0], stage, since)

    def test_an_open_question_keeps_an_old_record(self):
        snapshot(life("widgets", "Day 7", 7))
        questions(("d1", {}))
        feature_record(1, 2, ask_id="d1", since=ago(days=90))
        self.assertEqual(self.row(), (1, "d1"))

    def test_a_snoozed_question_still_keeps_an_old_record_without_waiting_on_you(self):
        snapshot(life("widgets", "Day 7", 7))
        questions(("d1", {"snooze": {"until": "2999-01-01T08:00:00Z"}}))
        feature_record(1, 2, ask_id="d1", since=ago(days=90))
        row = self.rows()["widgets"]
        self.assertEqual((row["stage"], row["waitsOnYou"]), (1, False))

    def test_words_about_another_stage_or_an_earlier_move_are_dropped(self):
        snapshot(life("widgets", "Roadmap", 30, stuck=True))
        feature_record(1, 3)
        self.assertEqual(self.row(), (3, "Build in progress"))
        snapshot(life("widgets", "Build", 30, stuck=True))
        feature_record(1, 3, since=ago(hours=1))  # moved after the snapshot: "No update" is old
        self.assertEqual(self.row(), (3, "Build in progress"))
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 7, cur="done", since=ago(hours=1), doneAt=ago(hours=1))
        self.assertEqual(self.row(), (5, "Released"))

    def test_one_read_of_t3_and_of_config_per_request(self):
        snapshot(life("widgets", "Build", 1), life("gadgets", "Build", 1), life("acme:x", "Build", 1))
        store.save_project({**store.find_project("widgets"), "id": "gadgets"})
        feature_record(1, 3, run_id=launched("widgets builder"))
        feature_record(2, 3, project="gadgets", run_id=launched("gadgets builder"))
        pm.set_thread("t-acme", "acme")
        with mock.patch.object(flow.t3, "connect", wraps=flow.t3.connect) as connect, \
                mock.patch.object(flow.t3, "load_projections", wraps=flow.t3.load_projections) as projections, \
                mock.patch.object(flow.t3, "load_threads", wraps=flow.t3.load_threads) as threads, \
                mock.patch.object(config, "load", wraps=config.load) as cfg:
            self.assertEqual(len(flow.data(NOW)["rows"]), 3)
        self.assertEqual((connect.call_count, projections.call_count, threads.call_count, cfg.call_count), (1, 1, 1, 1))

    def test_a_record_keeps_the_snapshots_words(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        feature_record(1, 3)
        self.assertEqual(self.rows()["widgets"]["next"], "No update")
        snapshot(life("widgets", "Build", 1))
        self.assertEqual(self.rows()["widgets"]["next"], "latest update")

    def test_rows_waiting_then_over_then_by_stage_and_title(self):
        snapshot(life("acme:b", "Build", 1), life("acme:a", "Build", 1), life("acme:idea", "Roadmap", 1),
                 life("acme:late", "Review", 9, stuck=True), life("acme:ask", "Day 7", 1))
        questions(("d3", {"from": pm.UNSTICK_SENDER, "feature": "acme:ask"}))
        self.assertEqual([r["id"] for r in flow.data(NOW)["rows"]],
                         ["acme:ask", "acme:late", "acme:idea", "acme:a", "acme:b"])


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


class RecordTest(FlowBase):
    PR = {"number": 7, "repo": "acme/shop"}

    def release(self, *shipped):
        return mock.patch.object(flow.release, "release", return_value={
            "products": {"shop": {"repo": "acme/shop"}}, "shipped_prs": {"shop": list(shipped)}, "journal": []})

    def log(self):
        return [(e["item"], e["from"], e["stage"]) for e in store.events(typ="item.stage")["events"]]

    def test_a_merged_bug_stays_until_its_pr_ships(self):
        with self.release():
            board(card(1, "merged", pr=self.PR))
            flow.record(NOW - timedelta(days=6))
            board()  # the board forgets a merge after a day
            flow.record(NOW - timedelta(days=5))
            row = self.rows()["acme/shop#1"]
            self.assertEqual((row["stage"], row["title"], row["limitDays"], row["next"]),
                             (4, "Bug 1", pm.STUCK_DAYS["Develop"], "Merged, not in prod yet"))
        with self.release(7):
            self.assertEqual(self.rows()["acme/shop#1"]["stage"], 5)
            flow.record(NOW)
            flow.record(NOW + timedelta(hours=1))
            self.assertIn("acme/shop#1", store.read(flow.REL, {}))
            flow.record(NOW + timedelta(days=2))
            self.assertEqual(store.read(flow.REL, {}), {})
        self.assertEqual(self.log(), [("acme/shop#1", None, "Review"), ("acme/shop#1", "Review", "Released")])

    def test_an_unshipped_merge_is_forgotten_after_30_days(self):
        with self.release():
            board(card(1, "review"))
            flow.record(NOW - timedelta(days=9))
            board(card(1, "merged", pr=self.PR))
            flow.record(NOW)
            flow.record(NOW + timedelta(hours=23))  # still on the board: the merge keeps its first date
            self.assertEqual(store.read(flow.REL, {})["acme/shop#1"]["card"]["mergedAt"], store.iso(NOW))
            row = self.rows()["acme/shop#1"]
            self.assertEqual((row["since"], row["over"]), (store.iso(NOW), False))  # the review days do not count
            board()
            flow.record(NOW + timedelta(days=29))
            self.assertIn("acme/shop#1", store.read(flow.REL, {}))
            flow.record(NOW + timedelta(days=31))
        self.assertEqual(store.read(flow.REL, {}), {})

    def test_a_snapshot_that_failed_to_read_stages_records_none(self):
        for error, recorded in (("lifecycle gadgets: boom", True), ("unreleased shop: boom", True), ("boom", False)):
            store.write(flow.REL, {})
            store.write(pm.SNAP_REL, {"at": ago(hours=2), "lifecycle": [life("widgets", "Build", 1)],
                                      "errors": {"life": [error]}})
            flow.record(NOW)
            self.assertEqual("widgets" in store.read(flow.REL, {}), recorded, error)

    def test_a_failed_source_logs_no_false_change(self):
        snapshot(life("widgets", "Roadmap", 1))
        feature_record(1, 4)
        board(card(1, "merged", pr=self.PR), card(2, "merged", pr={**self.PR, "number": 8}))
        with self.release(7):
            flow.record(NOW)
        first, before = self.log(), store.read(flow.REL, {})
        with mock.patch.object(flow.release, "release", side_effect=store.FactoryError("bad")):
            store.write_text("features/f1.json", "{not json")
            flow.record(NOW)
        self.assertEqual((self.log(), store.read(flow.REL, {})), (first, before))
        feature_record(1, 4)
        for broken in (pm.SNAP_REL, "features/f1.json"):
            store.write_text(broken, "{not json")
            with self.release(7):
                flow.record(NOW)
            self.assertEqual(self.log(), first, broken)
            snapshot(life("widgets", "Roadmap", 1))
            feature_record(1, 4)

    def test_a_permanent_warning_does_not_stop_pruning(self):
        board(card(1, "building"), {**card(2, "building"), "id": "acme/web#2", "repo": "acme/web"})
        flow.record(NOW)
        board(repoErrors={"acme/web": "gone"})
        flow.record(NOW)
        self.assertEqual(list(store.read(flow.REL, {})), ["acme/web#2"])

    def test_a_damaged_flow_file_is_empty_then_rewritten(self):
        board(card(1, "building"))
        for text in ("{not json", "[1]", '{"acme/shop#1": 5}', '{"acme/shop#1": {"stage": "x"}}',
                     '{"acme/shop#1": {"stage": 99}}', '{"gone#1": {"stage": 4, "card": 3}}',
                     '{"gone#1": {"stage": 4, "card": {"product": []}}}'):
            store.write_text(flow.REL, text)
            self.assertEqual(list(self.rows()), ["acme/shop#1"], text)
            self.assertEqual(ask.route("item", "acme/shop#1")["ctx"]["label"], "Bug 1", text)
            flow.record(NOW)
            self.assertEqual(store.read(flow.REL, {}), {"acme/shop#1": {"stage": 3, "at": None}}, text)

    def test_wrong_shaped_error_lists_are_warnings(self):
        store.write(pm.SNAP_REL, {"at": ago(hours=1), "lifecycle": [], "errors": ["x"]})
        board(card(1, "building"), repoErrors=["x"])
        got = flow.data(NOW)
        self.assertEqual([r["id"] for r in got["rows"]], ["acme/shop#1"])
        self.assertEqual(len(got["warnings"]), 2, got["warnings"])

    def test_the_build_records_each_change_once(self):
        # a build refreshes the board cache from GitHub: here it reads back what the test wrote
        with mock.patch.object(build.board, "collect", side_effect=lambda *a: store.read("board-cache.json", {})):
            for column in ("building", "review"):
                board(card(1, column))
                build.build()
                build.build()
        self.assertEqual(self.log(), [("acme/shop#1", None, "Build"), ("acme/shop#1", "Build", "Review")])

    def test_a_failed_emit_loses_no_change(self):
        board(card(1, "building"))
        with mock.patch.object(store, "emit", side_effect=OSError("disk full")), self.assertRaises(OSError):
            flow.record()
        flow.record()  # nothing was stored, so the next build emits the change it could not
        self.assertEqual(self.log(), [("acme/shop#1", None, "Build")])

    def test_overlapping_builds_wait_for_each_other(self):
        board(card(1, "building"))
        with store.lock("flow.lock"):
            other = threading.Thread(target=flow.record, daemon=True)
            other.start()
            other.join(0.3)
            self.assertTrue(other.is_alive())
            board(card(1, "review"))  # what it reads once the lock is free, not what was there when it started
        other.join(10)
        self.assertEqual(self.log(), [("acme/shop#1", None, "Review")])

    def test_merge_it_on_a_bug_row_says_why_not(self):
        board(card(1, "review"))
        with self.assertRaisesRegex(store.FactoryError, "This row has no project"):
            ask.send("merge it", "item", "acme/shop#1", mode="do")


class ApiTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.key = store.key()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}/api/flow?k={self.key}"

    def get(self, headers=None, item=None):
        url = self.url if item is None else self.url.replace("/api/flow?", f"/api/flow/item?id={quote(item)}&")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as resp:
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
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="pat@example.com"):
            status, got = self.get({"Cf-Ray": "x"}, item="acme/shop#1")
        self.assertEqual((status, got.get("refused"), "row" in got), (403, "role", False))

    def test_one_item_by_its_id(self):
        board(card(1, "building"))
        status, got = self.get(item="acme/shop#1")
        self.assertEqual((status, got["row"]["id"], got["asks"]), (200, "acme/shop#1", []))
        status, got = self.get(item="acme/shop#2")
        self.assertEqual((status, got["error"]), (404, "no item 'acme/shop#2' in the flow"))


class ItemTest(FlowBase):
    def proto(self, pid="widgets-proto", v=2, status="waiting", **kw):
        store.save_protos([*store.protos(), {"id": pid, "product": "acme", "project": "widgets", "feature": "Widgets",
                                            "versions": [{"v": v, "status": status}], **kw}])

    def test_history_is_the_seen_stage_changes_and_the_feature_log_newest_first(self):
        board(card(1, "building"))
        with mock.patch.object(store, "now_iso", return_value=ago(days=3)):
            flow.record(NOW - timedelta(days=3))
        board(card(1, "review"), card(2, "building"))
        with mock.patch.object(store, "now_iso", return_value=ago(days=1)):
            flow.record(NOW - timedelta(days=1))
        got = flow.item("acme/shop#1", NOW)["history"]
        self.assertEqual([(h["at"], h["text"]) for h in got["items"]],
                         [(ago(days=1), "Moved from Build to Review"), (ago(days=3), "First seen in Build")])
        self.assertEqual(got["note"], f"Stage changes are recorded since {ago(days=3)[:10]}.")
        # a project row: its features' own log is merged in by time, another project's is not
        feature_record(1, 3, history=[{"at": ago(days=9), "event": "launched prototyper (title:x)", "stage": "proto"},
                                      {"at": ago(hours=1), "event": "validated", "stage": "validated"},
                                      "garbled", {"event": "undated"}])
        feature_record(2, 3, project="other", history=[{"at": ago(hours=1), "event": "not mine"}])
        with mock.patch.object(store, "now_iso", return_value=ago(hours=2)):
            flow.record(NOW)
        self.assertEqual([h["text"] for h in flow.item("widgets", NOW)["history"]["items"]],
                         ["f1: validated", "First seen in Build", "f1: launched prototyper (title:x)"])

    def test_history_keeps_the_newest_entries(self):
        feature_record(1, 3, history=[{"at": ago(hours=n), "event": f"step {n}"} for n in range(flow.HISTORY_SHOWN + 5)])
        got = flow.item("widgets", NOW)["history"]["items"]
        self.assertEqual((len(got), got[0]["text"]), (flow.HISTORY_SHOWN, "f1: step 0"))

    def test_an_empty_history_says_since_when_and_invents_nothing(self):
        board(card(1, "building"))
        got = flow.item("acme/shop#1", NOW)
        self.assertEqual(got["history"], {
            "items": [], "note": "No stage change is recorded yet: recording starts with the next build."})
        with mock.patch.object(store, "now_iso", return_value=ago(days=2)):
            flow.record(NOW - timedelta(days=2))
        board(card(1, "building"), card(2, "building"))
        self.assertEqual(flow.item("acme/shop#2", NOW)["history"], {
            "items": [], "note": f"Nothing is recorded for this item yet. Stage changes are recorded since {ago(days=2)[:10]}."})
        self.assertEqual((got["asks"], got["action"], got["row"]["age"]), ([], None, None))

    def test_only_a_held_do_it_may_name_another_item(self):
        self.assertEqual(flow._about({"from": "ask", "about": "acme/shop#1", "project": "p"}), "acme/shop#1")
        self.assertEqual(flow._about({"from": "agent", "about": "acme/shop#1", "project": "p"}), "p")
        self.assertEqual(flow._about({"from": "ask", "project": "p"}), "p")

    def test_the_conversations_about_the_item(self):
        board(card(1, "building"), card(2, "building"))
        feature_record(1, 3)
        ask.send("about the bug", "item", "acme/shop#1")
        ask.send("about the other bug", "item", "acme/shop#2")
        ask.send("about the project", "project", "widgets")
        store.write("inbox.json", {"seq": 3, "resolved": [{"id": "d1", "project": "widgets", "title": "old"}],
                                   "items": [{"id": "d3", "project": "other", "title": "not mine", "kind": "urgent"}]})
        ask.send("about its answered question", "inbox", "d1")
        ask.send("about another question", "inbox", "d3")
        ask.send("about nothing")
        texts = lambda ref: [m["text"] for m in flow.item(ref, NOW)["asks"]]
        self.assertEqual(texts("acme/shop#1"), ["about the bug"])
        self.assertEqual(texts("widgets"), ["about the project", "about its answered question"])
        ask.reply(flow.item("acme/shop#1", NOW)["asks"][0]["id"], "It is a race.")
        self.assertEqual(flow.item("acme/shop#1", NOW)["asks"][0]["reply"], "It is a race.")

    def test_validate_the_waiting_prototype_of_a_prototype_row(self):
        snapshot(life("widgets", "Prototype", 1))
        self.proto()
        action = flow.item("widgets", NOW)["action"]
        self.assertEqual((action["kind"], action["proto"], action["v"]), ("validate", "widgets-proto", 2))
        rel = "protos/widgets-proto/v2.html"
        self.assertEqual(action["url"], f"{rel}?t={store.proto_token(rel)}")
        # the button's own post takes it
        self.assertEqual(serve.save_proto({"id": action["proto"], "v": action["v"], "action": "validate"})[0], 200)
        self.assertIsNone(flow.item("widgets", NOW)["action"])

    def test_only_a_file_under_protos_becomes_a_link(self):
        snapshot(life("widgets", "Prototype", 1))
        store.save_protos([{"id": "p", "product": "acme", "project": "widgets",
                            "versions": [{"v": 1, "status": "waiting", "file": "javascript:alert(1)"}]}])
        self.assertIsNone(flow.item("widgets", NOW)["action"]["url"])

    def test_no_validate_past_the_prototype_stage(self):
        snapshot(life("widgets", "Build", 1))
        self.proto()
        self.assertIsNone(flow.item("widgets", NOW)["action"])

    def test_the_feature_records_prototype_wins(self):
        feature_record(1, 2, ask_id="d9", proto_id="named-by-the-feature")
        self.proto()
        self.proto("named-by-the-feature", v=1, project=None, no_project=True)
        self.assertEqual(flow.item("widgets", NOW)["action"]["proto"], "named-by-the-feature")

    def test_validate_is_the_record_the_row_is_about_not_the_newest_one(self):
        # f1 waits on you; f2 is newer: rank and recency disagree
        questions(("d1", {"title": 'Validate the prototype of "checkout"', "from": "feature"}))
        feature_record(1, 2, ask_id="d1", proto_id="checkout-proto", since=ago(hours=9))
        feature_record(2, 2, proto_id="search-proto", since=ago(hours=1))
        self.proto("checkout-proto", v=3)
        self.proto("search-proto", v=1)
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["record"], got["row"]["next"]), ("f1", 'Validate the prototype of "checkout"'))
        action = got["action"]
        self.assertEqual((action["proto"], action["v"]), ("checkout-proto", 3))
        self.assertEqual(serve.save_proto({"id": action["proto"], "v": action["v"], "action": "validate"})[0], 200)
        self.assertEqual(store.find_proto(store.protos(), "search-proto")["versions"][0]["status"], "waiting")
        self.assertIsNone(flow.item("widgets", NOW)["action"])  # never the other record's, once this one is decided

    def test_a_prototype_still_being_built_offers_no_other_one(self):
        feature_record(1, 1)
        self.proto("an-older-one")
        self.assertIsNone(flow.item("widgets", NOW)["action"])
        self.proto(feature.expected_proto_id(store.read("features/f1.json", None)), v=1)
        self.assertEqual(flow.item("widgets", NOW)["action"]["v"], 1)

    def test_an_unstick_note_keeps_its_undo_next_to_validate(self):
        snapshot(life("widgets", "Prototype", 9, stuck=True))
        self.proto()
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "nudged": {"widgets": {"at": ago(days=1)}}})
        action = flow.item("widgets", NOW)["action"]
        self.assertEqual((action["kind"], action["undo"]), ("validate", True))

    def test_without_a_record_the_open_validation_question_names_the_prototype(self):
        snapshot(life("widgets", "Prototype", 9, stuck=True))
        self.proto("newer")  # first in the file: the project's own pick would take it
        self.proto("asked-about")
        questions(("d4", {"from": pm.UNSTICK_SENDER, "feature": "widgets", "proto": ["asked-about", 2]}))
        self.assertEqual(flow.item("widgets", NOW)["action"]["proto"], "asked-about")

    def test_a_question_filed_under_an_anchor_project_belongs_to_its_own_item(self):
        snapshot(life("widgets", "Build", 1), life("acme:other", "Build", 1))
        questions(("d5", {"from": pm.UNSTICK_SENDER, "feature": "acme:other", "kind": "action"}),
                  ("a6", {"from": pm.MEMO_SENDER, "kind": "action"}),
                  ("a7", {"from": growth.MEMO_SENDER, "kind": "action"}),
                  ("a8", {"from": levels.SENDER, "kind": "action"}))  # a product-wide approval
        for qid in ("d5", "a6", "a7", "a8"):
            ask.send(f"about {qid}", "inbox", qid)
        got = flow.item("widgets", NOW)
        self.assertEqual((got["asks"], got["row"]["waitsOnYou"]), ([], False))
        other = flow.item("acme:other", NOW)
        self.assertEqual(([m["text"] for m in other["asks"]], other["row"]["question"]), (["about d5"], "d5"))

    def test_a_held_do_it_belongs_to_the_item_it_was_asked_on(self):
        board(card(1, "building"))
        feature_record(1, 3)
        with mock.patch.object(pm, "thread_scope", return_value=("acme", "widgets")):  # filed under the agent's project
            held = ask.send("merge it", "item", "acme/shop#1", mode="do")
        ask.send("why held?", "inbox", held["item"])
        rows = self.rows()
        self.assertEqual((rows["acme/shop#1"].get("question"), rows["widgets"]["waitsOnYou"]), (held["item"], False))
        self.assertEqual([m["text"] for m in flow.item("acme/shop#1", NOW)["asks"]], ["merge it", "why held?"])
        self.assertEqual(flow.item("widgets", NOW)["asks"], [])

    def test_unstick_only_what_the_pm_has_over_its_limit(self):
        stuck = life("widgets", "Build", 30, stuck=True)
        snapshot(stuck, life("acme:fresh", "Build", 1), life("acme:proto", "Prototype", 30, stuck=True))
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "unstick"})
        self.assertIsNone(flow.item("acme:fresh", NOW)["action"])
        # no project: no Validate either, the Prototypes drawer has it (docs/design/p6-moved-actions.md)
        proto = flow.item("acme:proto", NOW)
        self.assertEqual((proto["row"]["project"], proto["action"]), (None, None))
        board(card(1, "building"))
        flow.record(NOW - timedelta(days=40))
        board(card(1, "review"))
        flow.record(NOW - timedelta(days=30))
        self.assertIsNone(flow.item("acme/shop#1", NOW)["action"])  # over, but the PM does not follow bugs
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "nudged": {"widgets": {"at": ago(days=1)}}})
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "nudged", "at": ago(days=1), "undo": True})
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {},
                                "nudged": {"widgets": {"at": ago(days=pm.NUDGE_DAYS + 1)}}})
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "unstick"})
        # the PM sent the agent itself: it records `sent`, not `nudged`, and the server refuses another for days
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "sent": {"unstick:widgets": {"at": ago(days=1)}}})
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "nudged", "at": ago(days=1)})

    def test_an_ordinary_question_does_not_hide_unstick_or_its_undo(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        questions(("d7", {}))
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["question"], got["action"]), ("d7", {"kind": "unstick"}))
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "nudged": {"widgets": {"at": ago(days=1)}}})
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "nudged", "at": ago(days=1), "undo": True})

    def test_an_unanswered_unstick_question_leaves_nothing_to_press(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        questions(("d7", {"from": pm.UNSTICK_SENDER, "feature": "widgets", "stage": "Build"}))
        self.assertIsNone(flow.item("widgets", NOW)["action"])

    def test_an_unstick_question_sent_to_someone_else_says_so(self):
        # nothing to press and no link to follow: the drawer has to say who has the question (#163)
        snapshot(life("widgets", "Build", 30, stuck=True))
        for to in ({"type": "person", "id": "pat"}, {"type": "worker", "id": "w1"}):
            questions(("d7", {"from": pm.UNSTICK_SENDER, "feature": "widgets", "stage": "Build",
                              "delegation": {"to": to, "status": "waiting"}}))
            got = flow.item("widgets", NOW)
            self.assertEqual((got["action"], got["row"]["waitsOnYou"]), ({"kind": "sent", "item": "d7"}, False), to)
        # taken back or answered: it waits on you again, and the drawer links to it as before
        questions(("d7", {"from": pm.UNSTICK_SENDER, "feature": "widgets", "stage": "Build",
                          "delegation": {"to": {"type": "person", "id": "pat"}, "status": "returned"}}))
        self.assertIsNone(flow.item("widgets", NOW)["action"])

    def test_undo_stays_when_the_record_left_the_stage_that_was_unstuck(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        feature_record(1, 4)
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "nudged": {"widgets": {"at": ago(days=1)}}})
        self.assertTrue(flow.item("widgets", NOW)["action"]["undo"])

    def test_an_unstick_note_keeps_its_undo_on_a_row_no_longer_over(self):
        # the note is there to remove whatever the row's state now: Undo stays until it expires
        snapshot(life("widgets", "Build", 1))
        store.write(pm.PM_REL, {"snoozed": {}, "lastSweep": {}, "nudged": {"widgets": {"at": ago(days=1)}}})
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["over"], got["action"]), (False, {"kind": "nudged", "at": ago(days=1), "undo": True}))

    def test_a_snoozed_unstick_question_is_not_called_answered(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        questions(("d7", {"from": pm.UNSTICK_SENDER, "feature": "widgets", "stage": "Build",
                          "snooze": {"until": "2999-01-01T08:00:00Z"}}))
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "snoozed", "item": "d7"})
        store.write("answers.json", {"d7": {"choice": "a", "at": ago(hours=1)}})
        self.assertEqual(flow.item("widgets", NOW)["action"], {"kind": "asked", "item": "d7"})

    def test_a_record_that_moved_on_beats_the_stuck_snapshot(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        feature_record(1, 4)
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["stage"], got["action"]), (4, None))

    def test_no_unstick_when_the_record_is_in_another_stage_than_the_snapshot(self):
        snapshot(life("widgets", "Build", 30, stuck=True))
        feature_record(1, 4, since=ago(days=20))
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["stage"], got["row"]["over"], got["action"]), (4, True, None))

    def test_over_by_its_record_alone_is_not_unstick_able(self):
        snapshot(life("widgets", "Build", 1))
        feature_record(1, 3, since=ago(days=30))
        got = flow.item("widgets", NOW)
        self.assertEqual((got["row"]["over"], got["action"]), (True, None))  # unstick would refuse: not stuck

    def test_a_part_that_cannot_be_read_leaves_the_rest(self):
        board(card(1, "building"))
        with open(store.path(ask.ASKS_REL), "w") as f:
            f.write("not json\n")
        got = flow.item("acme/shop#1", NOW)
        self.assertEqual((got["asks"], got["row"]["id"]), (None, "acme/shop#1"))
        self.assertTrue(any(w.startswith("conversations: ") for w in got["warnings"]))

    def test_an_unknown_id_is_none(self):
        board(card(1, "building"))
        self.assertIsNone(flow.item("acme/shop#2", NOW))
        self.assertIsNone(flow.item("", NOW))


if __name__ == "__main__":
    unittest.main()
