"""Tests for `factory inbox tidy`."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from factory import cli, delegate, jobs, merges, relay, store
from tests.test_team import Base, item

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def _iso(dt):
    return store.iso(dt)


def _run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class InboxTidyTest(Base):
    def setUp(self):
        super().setUp()
        self.t3db = os.path.join(self.tmp.name, "statev2.sqlite")
        env = mock.patch.dict(os.environ, {"FACTORY_T3_DB": self.t3db})
        env.start()
        self.addCleanup(env.stop)
        live = mock.patch.object(relay, "is_thread_live", return_value=True)
        live.start()
        self.addCleanup(live.stop)

    def _seed(self, items, answers, outbox=None, batches=None):
        store.write("inbox.json", {"seq": len(items) + 10, "items": items, "resolved": []})
        store.write("answers.json", answers)
        if outbox is not None:
            store.write("relay.json", outbox)
        if batches is not None:
            store.write(merges.MERGES_REL, batches)

    def test_seen_item_resolves_at_once(self):
        seen_item = item("d1", kind="applied", title="Daily digest", sender="support-digest",
                         thread=None, options=[["seen", "Seen"]], reco="seen")
        noted_seen = item("d2", kind="applied", title="Daily digest 2", sender="support-digest",
                          thread=None, options=[["seen", "Seen"]], reco="seen")
        self._seed(
            [seen_item, noted_seen],
            {
                "d1": {"choice": "seen", "note": "", "at": _iso(NOW - timedelta(minutes=10))},
                "d2": {"choice": "seen", "note": "Follow up on issue #5", "at": _iso(NOW - timedelta(minutes=10))},
            },
            outbox=[{"id": "d1-old", "itemId": "d1", "thread": None, "state": "undelivered", "at": _iso(NOW)}],
        )

        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], ["d1"])
        self.assertIn("resolved: d1", text)
        box = store.inbox()
        self.assertEqual([x["id"] for x in box["items"]], ["d2"])
        self.assertEqual([x["id"] for x in box["resolved"]], ["d1"])
        self.assertEqual(box["resolved"][0]["answer"]["choice"], "seen")
        self.assertEqual(relay.load_outbox()[0]["state"], "stale")

    def test_seen_item_waits_while_its_answer_is_still_being_relayed(self):
        seen_item = item("d1", kind="applied", title="Daily digest", sender="support-digest",
                         thread="t-1", options=[["seen", "Seen"]], reco="seen")
        self._seed([seen_item], {"d1": {"choice": "seen", "note": "", "at": _iso(NOW - timedelta(minutes=10))}},
                   outbox=[{"id": "d1-q", "itemId": "d1", "thread": "t-1", "state": "queued", "at": _iso(NOW)}])

        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], [])
        self.assertEqual([x["id"] for x in store.inbox()["items"]], ["d1"])
        self.assertEqual(relay.load_outbox()[0]["state"], "queued")

        outbox = relay.load_outbox()
        outbox[0]["state"] = "sent"
        store.write("relay.json", outbox)
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], ["d1"])

    def test_seen_item_closes_once_its_relay_has_been_stuck_past_the_tidy_window(self):
        seen_item = item("d1", kind="applied", title="Daily digest", sender="support-digest",
                         thread="t-1", options=[["seen", "Seen"]], reco="seen")
        old = _iso(NOW - timedelta(days=delegate.TIDY_DAYS + 1))
        self._seed([seen_item], {"d1": {"choice": "seen", "note": "", "at": old}},
                   outbox=[{"id": "d1-q", "itemId": "d1", "thread": "t-1", "state": "queued", "at": old}])
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], ["d1"])
        self.assertEqual(relay.load_outbox()[0]["state"], "stale")

    def test_real_answer_four_days_old_reminded_once_not_twice(self):
        asked = item("a1", kind="action", title="Pick cache TTL", sender="agent1", thread="t-ask-1")
        recent = item("a2", kind="action", title="Recent question", sender="agent1", thread="t-ask-2")
        ans_at = _iso(NOW - timedelta(days=4))
        prior_entry = {
            "id": "a1-prior",
            "itemId": "a1",
            "thread": "t-ask-1",
            "text": "old",
            "kind": "answer",
            "choice": "a",
            "note": "Use 5m",
            "state": "delivered",
            "at": ans_at,
            "deliveredAt": ans_at,
        }
        self._seed(
            [asked, recent],
            {
                "a1": {"choice": "a", "note": "Use 5m", "at": ans_at},
                "a2": {"choice": "b", "note": "", "at": _iso(NOW - timedelta(hours=12))},
            },
            outbox=[prior_entry],
        )
        relay.set_webhook("https://example.com/hook")

        delivered = []

        def fake_deliver(entry, url):
            delivered.append((entry["id"], entry["thread"], entry["text"], url))
            return True, None

        with mock.patch.object(relay, "deliver_item", side_effect=fake_deliver):
            summary1, text1 = delegate.tidy(now=NOW)

        self.assertEqual(summary1["reminded"], ["a1"])
        self.assertIn("reminded: a1", text1)
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0][1], "t-ask-1")
        self.assertIn("factory resolve a1", delivered[0][2])
        self.assertTrue(delivered[0][0].endswith("-remind"))

        open_a1 = next(x for x in store.inbox()["items"] if x["id"] == "a1")
        self.assertEqual(open_a1["reminded_at"], _iso(NOW))
        outbox = relay.load_outbox()
        self.assertEqual(len(outbox), 2)
        self.assertEqual(outbox[1]["state"], "sent")
        self.assertEqual(outbox[1]["at"], ans_at)

        # Running again on day 5 (1 day after reminder) must NOT remind again and is not stale yet.
        with mock.patch.object(relay, "deliver_item", side_effect=fake_deliver):
            summary2, _ = delegate.tidy(now=NOW + timedelta(days=1))
        self.assertEqual(summary2["reminded"], [])
        self.assertEqual(summary2["stale"], [])
        self.assertEqual(len(delivered), 1)

        # Running 4 days after reminder leaves a1 open, does not remind it again, and lists it in output.
        with mock.patch.object(relay, "deliver_item", side_effect=fake_deliver):
            summary3, text3 = delegate.tidy(now=NOW + timedelta(days=4))
        self.assertNotIn("a1", summary3["reminded"])
        self.assertEqual(summary3["stale"], ["a1"])
        self.assertIn("stale (unresolved 3+ days after reminder):", text3)
        self.assertIn("a1", text3)
        self.assertIn("Pick cache TTL", text3)
        self.assertEqual(len([d for d in delivered if d[1] == "t-ask-1"]), 1)

    def test_merge_and_urgent_items_are_never_touched(self):
        urgent_seen = item("u1", kind="urgent", title="Supervisor gap", sender="super",
                           thread=None, options=[["seen", "Seen, I will handle it"], ["mute", "Mute"]])
        urgent_real = item("u2", kind="urgent", title="Prod deploy approval", sender="agent1", thread="t-u2")
        merge_batch = item("a3", kind="action", title="Merge 2 review-clean PRs", sender="merges", thread="t-m1")
        merge_pr = item("a4", kind="action", title="Merge PR #42: add widget", sender="implement", thread="t-m2")
        old_at = _iso(NOW - timedelta(days=5))
        self._seed(
            [urgent_seen, urgent_real, merge_batch, merge_pr],
            {
                "u1": {"choice": "seen", "note": "", "at": old_at},
                "u2": {"choice": "a", "note": "", "at": old_at},
                "a3": {"choice": "a", "note": "", "at": old_at},
                "a4": {"choice": "merge", "note": "", "at": old_at},
            },
            batches={"a3": {"at": old_at, "prs": []}},
        )

        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], [])
        self.assertEqual(summary["reminded"], [])
        self.assertEqual(summary["stale"], [])
        self.assertEqual(set(summary["skipped"]), {"u1", "u2", "a3", "a4"})
        box = store.inbox()
        self.assertEqual([x["id"] for x in box["items"]], ["u1", "u2", "a3", "a4"])
        self.assertEqual(box["resolved"], [])
        for it in box["items"]:
            self.assertNotIn("reminded_at", it)
        self.assertEqual(relay.load_outbox(), [])

    def test_dry_run_prints_actions_and_changes_nothing(self):
        seen_item = item("d1", kind="applied", title="Digest", sender="support-digest",
                         thread=None, options=[["seen", "Seen"]], reco="seen")
        remind_item = item("a1", kind="action", title="Old question", sender="agent1", thread="t-1")
        stale_item = item("a2", kind="action", title="Stale question", sender="agent1", thread="t-2")
        stale_item["reminded_at"] = _iso(NOW - timedelta(days=4))
        merge_item = item("a3", kind="action", title="Merge 1 review-clean PRs", sender="merges", thread=None)
        old_at = _iso(NOW - timedelta(days=5))
        self._seed(
            [seen_item, remind_item, stale_item, merge_item],
            {
                "d1": {"choice": "seen", "note": "", "at": old_at},
                "a1": {"choice": "a", "note": "", "at": old_at},
                "a2": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=10))},
                "a3": {"choice": "a", "note": "", "at": old_at},
            },
        )
        before_inbox = Path(store.path("inbox.json")).read_text()
        before_answers = Path(store.path("answers.json")).read_text()

        with mock.patch.object(delegate, "_now", return_value=NOW):
            code, out, err = _run("inbox", "tidy", "--dry")

        self.assertEqual(code, 0, err)
        self.assertIn("dry run: would resolve 1, remind 1, stale 1, skipped 1", out)
        self.assertIn("would resolve: d1", out)
        self.assertIn("would remind: a1", out)
        self.assertIn("a2", out)
        self.assertIn("Stale question", out)
        self.assertEqual(Path(store.path("inbox.json")).read_text(), before_inbox)
        self.assertEqual(Path(store.path("answers.json")).read_text(), before_answers)
        self.assertEqual(relay.load_outbox(), [])
        self.assertEqual(store.events()["events"], [])

    def test_cli_json_and_crontab_registration(self):
        seen_item = item("d1", kind="applied", title="Digest", sender="suggest-digest",
                         thread=None, options=[["seen", "Seen"]], reco="seen")
        self._seed([seen_item], {"d1": {"choice": "seen", "note": "", "at": _iso(NOW)}})

        with mock.patch.object(delegate, "_now", return_value=NOW):
            code, out, err = _run("--json", "inbox", "tidy")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["resolved"], ["d1"])
        self.assertFalse(data["dry_run"])

        root = Path(__file__).resolve().parent.parent
        crontab = (root / "deploy" / "crontab.txt").read_text().splitlines()
        line = next(x for x in crontab if x.endswith("# factory-inbox-tidy"))
        self.assertIn("job run inbox-tidy --every 1440 ", line)
        self.assertIn("factory inbox tidy", line)
        self.assertIn("inbox-tidy", jobs.MOVABLE)
        self.assertIn("`inbox-tidy`", (root / "docs" / "CRONS.md").read_text())

    def test_old_answer_over_max_age_is_not_reminded_and_listed_stale(self):
        ancient = item("a-old", kind="action", title="Old release approval", sender="agent1", thread="t-old")
        recent = item("a-recent", kind="action", title="Recent question", sender="agent1", thread="t-recent")
        self._seed(
            [ancient, recent],
            {
                "a-old": {"choice": "a", "note": "Ship it", "at": _iso(NOW - timedelta(days=30))},
                "a-recent": {"choice": "a", "note": "Use 5m", "at": _iso(NOW - timedelta(days=5))},
            },
        )

        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(delegate.TIDY_REMIND_MAX_AGE_DAYS, 14)
        self.assertEqual(summary["reminded"], ["a-recent"])
        self.assertEqual(summary["stale"], ["a-old"])
        self.assertIn("Old release approval", text)
        self.assertIn("stale (not reminded):", text)
        open_old = next(x for x in store.inbox()["items"] if x["id"] == "a-old")
        self.assertNotIn("reminded_at", open_old)
        self.assertEqual([x["itemId"] for x in relay.load_outbox()], ["a-recent"])

    def test_dead_or_unreadable_thread_is_not_reminded_and_listed_stale(self):
        live_it = item("a-live", kind="action", title="Live thread ask", sender="agent1", thread="t-live")
        dead_it = item("a-dead", kind="action", title="Dead thread ask", sender="agent1", thread="t-dead")
        unreadable_it = item("a-unk", kind="action", title="Unknown thread ask", sender="agent1", thread="t-unk")
        ans_at = _iso(NOW - timedelta(days=4))
        self._seed(
            [live_it, dead_it, unreadable_it],
            {
                "a-live": {"choice": "a", "note": "", "at": ans_at},
                "a-dead": {"choice": "a", "note": "", "at": ans_at},
                "a-unk": {"choice": "a", "note": "", "at": ans_at},
            },
        )

        states = {"t-live": True, "t-dead": False, "t-unk": None}
        with mock.patch.object(relay, "is_thread_live", side_effect=lambda tid: states[tid]):
            summary, text = delegate.tidy(now=NOW)

        self.assertEqual(summary["reminded"], ["a-live"])
        self.assertEqual(summary["stale"], ["a-dead", "a-unk"])
        self.assertIn("no live thread", text)
        self.assertEqual([x["itemId"] for x in relay.load_outbox()], ["a-live"])

    def test_seen_key_with_action_label_is_not_treated_as_ack(self):
        commitment = item("s1", kind="action", title="Supervisor commitment", sender="super",
                          thread="t-sup", options=[["seen", "Seen, I will handle it"], ["mute", "Mute"]])
        ack_trimmed = item("s2", kind="applied", title="Digest", sender="support-digest",
                           thread=None, options=[["ack", "  seen  "]], reco="ack")
        self._seed(
            [commitment, ack_trimmed],
            {
                "s1": {"choice": "seen", "note": "", "at": _iso(NOW - timedelta(days=4))},
                "s2": {"choice": "ack", "note": "", "at": _iso(NOW - timedelta(minutes=5))},
            },
        )

        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], ["s2"])
        self.assertEqual(summary["reminded"], ["s1"])
        self.assertEqual([x["id"] for x in store.inbox()["items"]], ["s1"])


    def test_seven_due_answers_remind_five_per_run_and_the_rest_next_run(self):
        ans_at = _iso(NOW - timedelta(days=4))
        items = [item(f"c{i}", kind="action", title=f"Ask {i}", sender="agent1", thread=f"t-c{i}") for i in range(7)]
        self._seed(items, {f"c{i}": {"choice": "a", "note": "", "at": ans_at} for i in range(7)})
        relay.set_webhook("https://example.com/hook")
        with mock.patch.object(relay, "deliver_item", return_value=(True, None)):
            first, _ = delegate.tidy(now=NOW)
            second, _ = delegate.tidy(now=NOW + timedelta(hours=1))
        self.assertEqual(len(first["reminded"]), delegate.TIDY_REMIND_MAX)
        self.assertEqual(sorted(first["reminded"] + second["reminded"]), [f"c{i}" for i in range(7)])

    def test_an_added_instance_does_not_mark_a_reminder_it_cannot_send(self):
        """relay.enqueue sends nothing off instance #1: marking reminded_at would silence the item for good."""
        from tests.test_instances import write_registry
        write_registry(self.tmp.name)
        acme = store.instance_dir("acme-studio")
        it = item("r6", kind="action", title="Old question", sender="agent1", thread="t-r6")
        ans_at = _iso(NOW - timedelta(days=4))
        with store.bind(acme):
            store.mkdir(acme)
            self._seed([it], {"r6": {"choice": "a", "note": "", "at": ans_at}})
            relay.set_webhook("https://example.com/hook")
            with mock.patch.object(relay, "deliver_item", return_value=(True, None)) as deliver:
                summary, text = delegate.tidy(now=NOW)
                dry, dry_text = delegate.tidy(dry=True, now=NOW)
            self.assertEqual(summary["reminded"], [])
            self.assertTrue(summary["reminders_off"])
            self.assertIn("reminders: off on this instance", text)  # the log says why nothing was reminded
            self.assertEqual((dry["reminded"], dry["reminders_off"]), ([], True))
            self.assertIn("reminders: off on this instance", dry_text)
            self.assertNotIn("reminded_at", store.inbox()["items"][0])
            self.assertEqual(relay.load_outbox(), [])
            deliver.assert_not_called()

    def test_unparseable_reminded_at_is_reminded_again_not_skipped_forever(self):
        it = item("r1", kind="action", title="Corrupt stamp", sender="agent1", thread="t-r1")
        it["reminded_at"] = "not a date"
        self._seed([it], {"r1": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=4))}})
        relay.set_webhook("https://example.com/hook")
        with mock.patch.object(relay, "deliver_item", return_value=(False, "down")):
            summary, _ = delegate.tidy(now=NOW)
            again, _ = delegate.tidy(now=NOW + timedelta(hours=1))
        self.assertEqual(summary["reminded"], ["r1"])
        self.assertEqual(again["reminded"], [])  # the stamp was rewritten, even though delivery failed

    def test_reminder_that_never_reached_the_agent_is_sent_again(self):
        it = item("r2", kind="action", title="Lost reminder", sender="agent1", thread="t-r2")
        it["reminded_at"] = _iso(NOW - timedelta(days=4))
        self._seed([it], {"r2": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=5))}},
                   outbox=[{"id": "r2-remind", "itemId": "r2", "thread": "t-r2", "state": "stale",
                            "at": _iso(NOW - timedelta(days=4))}])
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], ["r2"])
        self.assertEqual(summary["stale"], [])

    def test_undelivered_reminder_waiting_for_reroute_is_not_sent_twice(self):
        it = item("r4", kind="action", title="Reroute pending", sender="agent1", thread="t-r4")
        it["reminded_at"] = _iso(NOW - timedelta(hours=2))
        self._seed([it], {"r4": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=5))}},
                   outbox=[{"id": "r4-remind", "itemId": "r4", "thread": "t-r4", "kind": "answer",
                            "state": "undelivered", "at": _iso(NOW - timedelta(hours=2))}])
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], [])

    def test_reminder_stuck_in_the_queue_is_reported_not_waited_on_forever(self):
        it = item("r3", kind="action", title="Queued reminder", sender="agent1", thread="t-r3")
        it["reminded_at"] = _iso(NOW - timedelta(days=4))
        self._seed([it], {"r3": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=5))}},
                   outbox=[{"id": "r3-remind", "itemId": "r3", "thread": "t-r3", "state": "queued",
                            "at": _iso(NOW - timedelta(days=4))}])
        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], [])
        self.assertEqual(summary["stale"], ["r3"])
        self.assertIn("reminder not delivered", text)

    def test_item_id_containing_remind_is_still_an_answer_in_flight(self):
        it = item("x-reminder-1", kind="action", title="Queued answer", sender="agent1", thread="t-x")
        ans_at = _iso(NOW - timedelta(days=4))
        self._seed([it], {"x-reminder-1": {"choice": "a", "note": "", "at": ans_at}},
                   outbox=[{"id": f"x-reminder-1-{ans_at}-abcd1234", "itemId": "x-reminder-1", "thread": "t-x",
                            "kind": "answer", "state": "queued", "at": ans_at}])
        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], [])
        self.assertIn("answer not delivered yet", text)

    def test_a_lost_reminder_on_an_old_answer_is_not_pruned_as_if_delivered(self):
        it = item("r5", kind="action", title="Old answer", sender="agent1", thread="t-r5")
        ans_at = _iso(NOW - timedelta(days=10))
        self._seed([it], {"r5": {"choice": "a", "note": "", "at": ans_at}}, outbox=[])
        with store.lock():
            entry = relay.enqueue(it, "a", "", ans_at, remind=True, now=NOW)
        self.assertTrue(entry["remind"])
        self.assertEqual(entry["at"], ans_at)  # still matches the current answer
        entry["state"] = "failed"
        kept = relay.prune_outbox([entry], now=NOW + timedelta(days=1))
        self.assertEqual(kept, [entry])
        self.assertEqual(delegate._reminder_states(), {"r5": "queued"})

    def test_answer_still_queued_is_reported_not_replaced_by_a_reminder(self):
        it = item("q1", kind="action", title="Queued answer", sender="agent1", thread="t-q1")
        self._seed([it], {"q1": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=4))}},
                   outbox=[{"id": "q1-a", "itemId": "q1", "thread": "t-q1", "kind": "answer", "state": "queued",
                            "at": _iso(NOW - timedelta(days=4))}])
        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], [])
        self.assertEqual(summary["stale"], ["q1"])
        self.assertIn("answer not delivered yet", text)
        self.assertEqual([e["id"] for e in relay.load_outbox()], ["q1-a"])  # the original entry is untouched

    def test_seen_item_waits_while_its_answer_awaits_a_reroute(self):
        seen_item = item("d5", kind="applied", title="Digest", sender="support-digest",
                         thread="t-5", options=[["seen", "Seen"]], reco="seen")
        self._seed([seen_item], {"d5": {"choice": "seen", "note": "", "at": _iso(NOW - timedelta(hours=1))}},
                   outbox=[{"id": "d5-a", "itemId": "d5", "thread": "t-5", "kind": "answer", "state": "undelivered",
                            "at": _iso(NOW - timedelta(hours=1))}])
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["resolved"], [])

    def test_threadless_due_answer_is_listed_as_no_thread_even_with_its_undelivered_entry(self):
        it = item("n2", kind="action", title="Threadless", sender="agent1", thread=None)
        self._seed([it], {"n2": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=4))}},
                   outbox=[{"id": "n2-a", "itemId": "n2", "thread": None, "kind": "answer", "state": "undelivered",
                            "at": _iso(NOW - timedelta(days=4))}])
        summary, _ = delegate.tidy(now=NOW)
        self.assertEqual(summary["no_thread"], ["n2"])
        self.assertEqual(summary["stale"], [])

    def test_failed_reminder_delivery_makes_the_run_fail(self):
        it = item("e1", kind="action", title="Due", sender="agent1", thread="t-e1")
        self._seed([it], {"e1": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=4))}})
        with mock.patch.object(relay, "send_queued", side_effect=RuntimeError("webhook down")), \
             mock.patch.object(delegate, "_now", return_value=NOW):
            code, out, _ = _run("inbox", "tidy")
        self.assertEqual(code, 1)
        self.assertIn("delivery failed", out)
        self.assertIsNotNone(store.inbox()["items"][0].get("reminded_at"))

    def test_due_answer_without_thread_is_listed_not_reminded(self):
        it = item("n1", kind="action", title="Threadless ask", sender="agent1", thread=None)
        self._seed([it], {"n1": {"choice": "a", "note": "", "at": _iso(NOW - timedelta(days=4))}})
        summary, text = delegate.tidy(now=NOW)
        self.assertEqual(summary["reminded"], [])
        self.assertEqual(summary["no_thread"], ["n1"])
        self.assertIn("skipped (no thread): n1", text)


class TidyReminderTextAndCapTest(unittest.TestCase):
    def test_reminder_says_it_is_a_reminder_and_runs_are_capped(self):
        from factory import relay
        item = {"id": "a1", "title": "Pick one", "options": [["a", "A"]], "thread": "t1", "from": "x"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FACTORY_HOME": tmp}):
            with store.lock():
                entry = relay.enqueue(item, "a", "", "2026-12-01T10:00:00Z", remind=True)
        self.assertTrue(entry["text"].startswith("Reminder: this answer was first sent on 2026-12-01"))
        self.assertIn("only run `factory resolve a1`", entry["text"])
        self.assertEqual(delegate.TIDY_REMIND_MAX, 5)


if __name__ == "__main__":
    unittest.main()
