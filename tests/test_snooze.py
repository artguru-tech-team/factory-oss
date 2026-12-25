"""Snooze an inbox item: it waits under Snoozed and comes back at 08:00 UTC on its day."""
from datetime import timedelta
import unittest

from factory import pm, serve, store, team

from tests.test_pm import NOW, Base, iso, phase, run

DAY = (NOW + timedelta(days=4)).date().isoformat()  # NOW is Thu 12 Nov 2026 08:00 UTC, so Mon 16 Nov


def item(iid, **kw):
    return {"id": iid, "project": "late", "kind": "action", "title": f"Title {iid}", "options": [["a", "A"]],
            "at": iso(3), "from": "agent", **kw}


class Snooze(Base):
    def setUp(self):
        super().setUp()
        self.box(item("a1"), item("a2"), item("a3", **{"from": pm.MEMO_SENDER}))

    def box(self, *items):
        store.write("inbox.json", {"seq": 9, "items": list(items), "resolved": []})

    def got(self, iid):
        return next(x for x in store.inbox()["items"] if x["id"] == iid)

    def test_comes_back_at_08_utc_on_its_day(self):
        s = pm.snooze_item("a1", DAY, now=NOW)
        self.assertEqual(s, {"until": f"{DAY}T08:00:00Z", "at": store.iso(NOW)})
        due = NOW + timedelta(days=4)
        self.assertTrue(store.snoozed(self.got("a1"), due - timedelta(seconds=1)))
        self.assertFalse(store.snoozed(self.got("a1"), due))
        self.assertFalse(store.snoozed(self.got("a2"), NOW))

    def test_a_timestamp_snooze_comes_back_at_that_time_not_at_08(self):  # Focus: "1 h" and "tonight"
        at = NOW + timedelta(hours=1)
        s = pm.snooze_item("a1", store.iso(at), now=NOW)
        self.assertEqual(s, {"until": store.iso(at), "at": store.iso(NOW)})
        self.assertTrue(store.snoozed(self.got("a1"), at - timedelta(seconds=1)))
        self.assertFalse(store.snoozed(self.got("a1"), at))

    def test_a_timestamp_snooze_must_be_ahead_and_within_two_weeks(self):
        for bad, why in ((store.iso(NOW), "in the future"), (store.iso(NOW - timedelta(hours=1)), "in the future"),
                         (store.iso(NOW + timedelta(days=15)), "within 14 days"), ("2026-11-12T25:00:00Z", "bad time")):
            with self.subTest(bad=bad), self.assertRaisesRegex(store.FactoryError, why):
                pm.snooze_item("a1", bad, now=NOW)
        self.assertNotIn("snooze", self.got("a1"))
        self.assertEqual(pm.snooze_item("a1", store.iso(NOW + timedelta(days=14)), now=NOW)["until"], store.iso(NOW + timedelta(days=14)))

    def test_unsnooze_is_back_at_once_and_undo_takes_one_step_back(self):
        first = pm.snooze_item("a1", DAY, now=NOW)
        back = pm.snooze_item("a1", None, now=NOW)
        self.assertEqual(back, {"until": store.iso(NOW), "at": first["at"], "off": True})  # `until` is when it came back
        self.assertFalse(store.snoozed(self.got("a1"), NOW))
        self.assertEqual(pm.snooze_item("a1", undo=back), first)
        new = pm.snooze_item("a2", DAY, now=NOW)
        self.assertIsNone(pm.snooze_item("a2", undo=new))
        self.assertNotIn("snooze", self.got("a2"))

    def test_undo_of_a_change_that_is_no_longer_the_last_one_is_refused(self):
        first = pm.snooze_item("a1", DAY, now=NOW)
        later = pm.snooze_item("a1", (NOW + timedelta(days=30)).date().isoformat(), now=NOW)  # another tab, or the CLI
        for iid, stale in (("a1", first), ("a2", first)):  # a2 was never snoozed
            with self.subTest(iid=iid), self.assertRaisesRegex(store.FactoryError, "nothing to undo"):
                pm.snooze_item(iid, undo=stale)
        self.assertEqual(self.got("a1")["snooze"], later)
        self.assertEqual(pm.snooze_item("a1", undo=later), first)
        with self.assertRaisesRegex(store.FactoryError, "nothing to undo"):  # one step back only
            pm.snooze_item("a1", undo=first)

    def test_refusals(self):
        store.write("answers.json", {"a2": {"choice": "a"}})
        for iid, day, why in (("a3", DAY, "memo cannot be snoozed"), ("a2", DAY, "answered"), ("nope", DAY, "no open inbox item"),
                              ("a1", NOW.date().isoformat(), "after today"), ("a1", "2026-02-31", "YYYY-MM-DD"),
                              ("a1", "20261120", "YYYY-MM-DD"), ("a1", "\u0662\u0660\u0663\u0660-01-01", "YYYY-MM-DD"), ("a1", 5, "YYYY-MM-DD"), ("a1", None, "not snoozed")):
            with self.subTest(iid=iid, day=day), self.assertRaisesRegex(store.FactoryError, why):
                pm.snooze_item(iid, day, now=NOW)
        self.assertNotIn("snooze", self.got("a1"))

    def test_what_blocks_the_next_filing_is_never_snoozed(self):
        self.box(item("a4", **{"from": "growth"}), item("a5", **{"from": "merges"}), item("a6", **{"from": "retro"}))
        for iid, why in (("a4", "growth memo cannot be snoozed"), ("a5", "merge batch cannot be snoozed"),
                         ("a6", "retro cannot be snoozed")):
            with self.subTest(iid=iid), self.assertRaisesRegex(store.FactoryError, why):
                pm.snooze_item(iid, DAY, now=NOW)

    def test_the_day_form_is_capped_at_a_year(self):
        edge = (NOW + timedelta(days=365)).date().isoformat()
        self.assertEqual(pm.snooze_item("a1", edge, now=NOW)["until"], f"{edge}T08:00:00Z")
        with self.assertRaisesRegex(store.FactoryError, "within 365 days"):
            pm.snooze_item("a1", (NOW + timedelta(days=366)).date().isoformat(), now=NOW)

    def test_api(self):
        far = (NOW + timedelta(days=300)).date().isoformat()
        status, body = serve.save_snooze({"id": "a1", "until": far})
        self.assertEqual((status, body["id"], body["snooze"]["until"]), (200, "a1", f"{far}T08:00:00Z"))
        self.assertEqual(serve.open_inbox()["snooze"], {"a1": body["snooze"]})
        self.assertEqual(serve.save_snooze({"id": "a1", "undo": body["snooze"]}), (200, {"id": "a1", "snooze": None}))
        self.assertEqual(serve.open_inbox()["snooze"], {})
        for bad in (None, [], {}, {"id": 1}, {"id": "a1"}, {"id": "a1", "undo": True}, {"id": "a1", "until": far, "undo": {}}, {"id": "a3", "until": far}, {"id": "zz", "until": far}):
            with self.subTest(bad=bad):
                self.assertEqual(serve.save_snooze(bad)[0], 400)
        pm_login = team.Who(id="p", name="P", pm=frozenset({"late"}))
        self.assertIsNotNone(team.refusal(pm_login, "/api/inbox/snooze"))
        self.assertIsNone(team.refusal(team.OWNER, "/api/inbox/snooze"))

    def test_a_snoozed_item_waits_on_nobody(self):
        far = (NOW + timedelta(days=300)).date().isoformat()
        pm.snooze_item("a1", far)
        people = [{"id": "o", "role": "owner", "projects": {}}]
        self.assertEqual([x["id"] for x in team.waiting_on(people, store.inbox()["items"], {})["o"]], ["a2", "a3"])
        self.assertEqual([s["id"] for s in pm.signals(NOW)["signals"] if s["src"] == "Inbox"], ["inbox:a2"])

    def test_cli(self):
        far = (NOW + timedelta(days=300)).date().isoformat()
        code, out, err = run("snooze", "a1", far)
        self.assertEqual((code, out["snooze"]["until"]), (0, f"{far}T08:00:00Z"), err)
        self.assertEqual(run("snooze", "a1", "--off")[0], 0)
        self.assertFalse(store.snoozed(self.got("a1")))
        self.assertEqual(run("snooze", "a1")[0], 1)


class Memo(Base):
    def setUp(self):
        super().setUp()
        self.project("late", [phase("A", 1, 4, due="2026-10-01")])
        pm.set_auto(off=["nudge", "redate"], by="owner")  # the late project waits for the owner: one decision

    def test_the_memo_lists_all_that_sleep_under_its_steps(self):
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [
            item("a1", title="Rotate the key\nsee https://x.example/y"), item("a2"), item("a4"), item("a5")]})
        pm.snooze_item("a2", "2026-11-20", now=NOW)
        pm.snooze_item("a1", DAY, now=NOW)
        pm.snooze_item("a4", DAY, now=NOW - timedelta(days=5))
        store.write("answers.json", {"a4": {"choice": "a"}})  # answered while snoozed: nothing waits
        lines = pm.memo(NOW)["context"].splitlines()
        self.assertEqual(lines[-1], "Snoozed, nothing to do: a1 Rotate the key see [url] (back Mon 16 Nov); "
                                    "a2 Title a2 (back Fri 20 Nov).")
        self.assertTrue(all(s.startswith(f"{i}. ") for i, s in enumerate(lines[:-1], 1)), lines)

    def test_snoozed_items_alone_never_file_a_memo(self):
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [item("a1", project="fine")]})
        pm.snooze_item("a1", DAY, now=NOW)
        late = store.find_project("late")
        late["phases"] = [phase("A", 1, 4)]
        store.save_project(late)
        self.assertIsNone(pm.memo(NOW))
        self.assertEqual([x["id"] for x in store.inbox()["items"]], ["a1"])


if __name__ == "__main__":
    unittest.main()
