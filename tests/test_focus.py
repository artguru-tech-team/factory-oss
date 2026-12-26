"""Inbox Focus mode: what waits on an item (build.focus_data) and the order of the queue (template/ui/focus-order.js,
run in node: it has no page globals)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import build, store

ORDER_JS = os.path.join(os.path.dirname(__file__), "..", "template", "ui", "focus-order.js")
NOW = datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc)


def node(expr, arg, tz="UTC"):
    """Evaluate `expr` (a JS expression over `arg`) with focus-order.js loaded, in time zone `tz`; the JSON it returns."""
    src = open(ORDER_JS, encoding="utf-8").read()
    out = subprocess.run(["node", "-e", f"{src}\nconst arg={json.dumps(arg)};console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, check=True, env={**os.environ, "TZ": tz})
    return json.loads(out.stdout)


class FocusData(unittest.TestCase):
    PROJECT = {"id": "shop", "closedAt": None, "parked": False, "prs": ["acme/app#7", "acme/app#8"],
               "phases": [["Build", 3, 5, "2026-11-01", "2026-11-20", 1, 2], ["Polish", 0, 4, "2026-11-21", "2026-12-05", 0, 0]]}
    PRS = {"acme/app#7": ["Retry policy", "pass", "Open"], "acme/app#8": ["Old copy", "pass", "Merged"]}

    def setUp(self):  # instance #1's home: no added instance, so every agent and PR counts
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.dict(os.environ, {"FACTORY_HOME": tmp.name}), mock.patch.object(store, "REQUIRE_BOUND", False)):
            patch.start()
            self.addCleanup(patch.stop)
        store.forget_instances()
        self.addCleanup(store.forget_instances)

    def lever(self, **kw):
        return {"id": "a1", "project": "shop", "thread": "t-1", "title": "Retry the sync?", "short": "", "context": "", **kw}

    def test_counts_what_waits_on_the_item(self):
        agents = [{"thread": "t-1", "state": "waiting"}, {"thread": "t-1", "state": "running"}, {"thread": "t-2", "state": "waiting"}]
        got = build.focus_data(self.lever(context="PR #7 is open: https://github.com/acme/app/pull/7"), agents, [self.PROJECT], self.PRS)
        self.assertEqual(got["unblocks"], {"agents": 1, "projects": 1, "prs": 1})  # #7 twice is one PR

    def test_the_session_that_started_the_asking_one_waits_too(self):
        agents = [{"thread": "t-1", "hc": "AAA", "state": "waiting", "parent": "BBB"}, {"thread": "t-0", "hc": "BBB", "state": "waiting"},
                  {"thread": "t-9", "hc": "CCC", "state": "waiting"}, {"thread": "t-8", "hc": "DDD", "state": "running", "parent": "BBB"}]
        self.assertEqual(build.focus_data(self.lever(), agents, [self.PROJECT], {})["unblocks"]["agents"], 2)

    def test_a_merged_pr_or_one_the_page_does_not_know_waits_on_nothing(self):
        got = build.focus_data(self.lever(context="PR #8 merged. See https://github.com/other/repo/pull/3 and #99"), [], [self.PROJECT], self.PRS)
        self.assertEqual(got["unblocks"]["prs"], 0)

    def test_a_bare_number_in_two_repos_of_the_project_counts_none(self):
        two = {**self.PROJECT, "prs": ["acme/app#7", "acme/web#7"]}
        prs = {"acme/app#7": ["Retry policy", "pass", "Open"], "acme/web#7": ["Footer", "pass", "Open"]}
        self.assertEqual(build.focus_data(self.lever(context="see #7"), [], [two], prs)["unblocks"]["prs"], 0)
        self.assertEqual(build.focus_data(self.lever(context="https://github.com/acme/web/pull/7"), [], [two], prs)["unblocks"]["prs"], 1)

    def test_a_running_session_waits_on_nobody(self):
        got = build.focus_data(self.lever(), [{"thread": "t-1", "hc": "AAA", "state": "running"}], [self.PROJECT], {})
        self.assertEqual(got["unblocks"]["agents"], 0)

    def test_a_project_counts_only_when_live_with_blocked_units(self):
        done = {**self.PROJECT, "phases": [["Build", 5, 5, "2026-11-01", "2026-11-20", 0, 0]]}
        for name, p in (("no phase is blocked", {**self.PROJECT, "phases": [["Build", 1, 5, "2026-11-01", "2026-11-20", 0, 0]]}),
                        ("every phase is merged", done), ("it is closed", {**self.PROJECT, "closedAt": "2026-11-01"}),
                        ("it is parked", {**self.PROJECT, "parked": True})):
            with self.subTest(name):
                self.assertEqual(build.focus_data(self.lever(), [], [p], {})["unblocks"]["projects"], 0)

    def test_due_is_the_soonest_unfinished_phase_or_none(self):
        self.assertEqual(build.focus_data(self.lever(), [], [self.PROJECT], {})["due"], "2026-11-20")
        merged_first = {**self.PROJECT, "phases": [["Build", 5, 5, "2026-11-01", "2026-11-05", 0, 0], *self.PROJECT["phases"][1:]]}
        self.assertEqual(build.focus_data(self.lever(), [], [merged_first], {})["due"], "2026-12-05")
        self.assertIsNone(build.focus_data(self.lever(project="nope"), [], [self.PROJECT], {})["due"])
        self.assertIsNone(build.focus_data(self.lever(), [], [{**self.PROJECT, "phases": []}], {})["due"])

    def test_unblocks_names_list_the_handles_project_and_prs(self):
        project = {**self.PROJECT, "name": "Shop", "prs": ["Acme/App#7", "acme/app#8"]}
        prs = {"acme/app#7": ["Retry policy", "pass", "Open"], "acme/app#8": ["Footer", "pass", "Open"]}
        agents = [{"thread": "t-1", "hc": "A1B", "state": "waiting", "parent": "C2D"},
                  {"thread": "t-0", "hc": "C2D", "state": "waiting"},
                  {"thread": "t-2", "hc": "EEE", "state": "running"}]
        got = build.focus_data(self.lever(context="Changes: https://github.com/acme/app/pull/8 and #7."), agents, [project], prs)
        self.assertEqual(got["unblocks"], {"agents": 2, "projects": 1, "prs": 2})
        self.assertEqual(got["unblocksNames"], {"agents": ["A1B", "C2D"], "projects": ["Shop"], "prs": ["Acme/App#7", "acme/app#8"]})

    def test_unblocks_names_fall_back_to_the_thread_and_project_id(self):
        got = build.focus_data(self.lever(thread="t-x"), [{"thread": "t-x", "state": "waiting"}], [self.PROJECT], {})
        self.assertEqual(got["unblocks"], {"agents": 1, "projects": 1, "prs": 0})
        self.assertEqual(got["unblocksNames"], {"agents": ["t-x"], "projects": ["shop"], "prs": []})


@unittest.skipUnless(shutil.which("node"), "node is needed to run the page's queue order")
class QueueOrder(unittest.TestCase):
    def item(self, iid, agents=0, projects=0, prs=0, due=None, at="2026-11-10T08:00:00Z"):
        return {"id": iid, "at": at, "due": due, "unblocks": {"agents": agents, "projects": projects, "prs": prs}}

    def order(self, items, skipped=()):
        return node("focusOrder(arg.items,arg.skipped).map(l=>l.id)", {"items": items, "skipped": list(skipped)})

    def test_c1_the_item_with_the_most_waiting_on_it_is_first(self):  # c1
        items = [self.item(f"i{n}", agents=n % 3, prs=n % 2) for n in range(1, 11)]
        items.append(self.item("big", agents=2, projects=1, prs=3))
        first = self.order(items)[0]
        self.assertEqual(first, "big")
        score = {"big": 6, **{i["id"]: sum(i["unblocks"].values()) for i in items}}
        got = self.order(items)
        self.assertEqual([score[x] for x in got], sorted(score[x] for x in got)[::-1])

    def test_c2_a_tie_goes_to_the_sooner_deadline_and_no_deadline_is_last(self):  # c2
        items = [self.item("none", agents=2), self.item("late", agents=2, due="2026-12-20"), self.item("soon", agents=2, due="2026-11-14"),
                 self.item("more", agents=3)]
        self.assertEqual(self.order(items), ["more", "soon", "late", "none"])

    def test_a_full_tie_keeps_the_order_the_items_were_asked(self):
        items = [self.item("b", at="2026-11-10T09:00:00Z"), self.item("a", at="2026-11-10T08:00:00Z")]
        self.assertEqual(self.order(items), ["a", "b"])

    def test_skipped_items_go_to_the_end_in_skip_order(self):
        items = [self.item("x", agents=3), self.item("y", agents=2), self.item("z", agents=1)]
        self.assertEqual(self.order(items, ["x"]), ["y", "z", "x"])
        self.assertEqual(self.order(items, ["x", "y"]), ["z", "x", "y"])
        self.assertEqual(self.order(items, ["gone", "z"]), ["x", "y", "z"])  # a skipped item that left the inbox is dropped

    def why(self, items, skipped=()):
        return node("focusWhy(focusOrder(arg.items,arg.skipped)[0],focusOrder(arg.items,arg.skipped).slice(1),arg.skipped,new Date('2026-11-12T08:00:00Z'))",
                    {"items": items, "skipped": list(skipped)})

    def test_c2_each_first_item_says_why(self):  # c2: the "why this is first" line
        self.assertRegex(self.why([self.item("a", agents=3), self.item("b", agents=1)]), r"^Most blocked first\..*3 agents.*unblocks 1")
        self.assertRegex(self.why([self.item("a", agents=2, due="2026-11-14"), self.item("b", agents=2, due="2026-12-01")]),
                         r"^Tie on 2, due sooner\. Due in 2 d, the next: due in 19 d")
        self.assertRegex(self.why([self.item("a", agents=2, due="2026-11-14"), self.item("b", agents=2)]), r"^Tie on 2, this one has a deadline.*the next has none")
        self.assertRegex(self.why([self.item("a", agents=2), self.item("b", agents=2)]), r"^Tie on 2, and no deadline")
        self.assertRegex(self.why([self.item("a", agents=2, due="2026-11-14"), self.item("b", agents=2, due="2026-11-14")]), r"^Tie on 2, same deadline; it has waited longer")
        self.assertRegex(self.why([self.item("a")]), r"^Last one")
        self.assertRegex(self.why([self.item("a", agents=1)], ["a"]), r"^Skipped earlier")
        self.assertRegex(self.why([self.item("a", agents=1), self.item("b", agents=2)], ["a"]), r"^Most blocked first\..*the rest were skipped")  # the skipped one ranks below
        # a skipped item ranked above it: it is not the most blocked, it is what is left
        for items in ([self.item("a", agents=3), self.item("b", agents=1), self.item("c", agents=1)],
                      [self.item("a", agents=1), self.item("b", agents=1, at="2026-11-10T09:00:00Z")]):
            self.assertRegex(self.why(items, ["a"]), r"^Next after the ones you skipped\. It unblocks 1 agent")
        self.assertNotRegex(self.why([self.item("a", agents=3), self.item("b", agents=1), self.item("c", agents=1)], ["a"]), "Most blocked")
        self.assertRegex(self.why([self.item("a", agents=3), self.item("b", agents=2), self.item("c", agents=1)], ["c"]), r"^Most blocked first\..*unblocks 2")  # only a lower one skipped

    def test_the_words_for_what_waits_and_when_it_is_due(self):
        self.assertEqual(node("[focusUnbText({agents:1,projects:2,prs:1}),focusUnbText({}),focusUnbText({agents:3})]", None),
                         ["1 agent, 2 projects, 1 PR", "nothing yet", "3 agents"])
        self.assertEqual(node("['2026-11-12','2026-11-15','2026-11-10',null].map(d=>focusDueText({due:d},new Date('2026-11-12T20:00:00Z')))", None),
                         ["Due today", "Due in 3 d", "Overdue by 2 d", "No deadline"])

    def test_focus_pin_puts_that_item_first_and_keeps_the_rest_ranked(self):
        items = [self.item("a", agents=3), self.item("b", agents=2), self.item("c", agents=1)]
        got = lambda i: node("focusPin(arg.q,arg.id).map(l=>l.id)", {"q": items, "id": i})
        self.assertEqual(got("b"), ["b", "a", "c"])
        self.assertEqual(got("a"), ["a", "b", "c"])
        self.assertEqual(got("c"), ["c", "a", "b"])
        self.assertEqual(got("missing"), ["a", "b", "c"])
        self.assertEqual(got(None), ["a", "b", "c"])
        self.assertEqual(got(""), ["a", "b", "c"])
        self.assertEqual(node("focusPin([],arg)", "a"), [])

    def test_the_unblocks_tooltip_names_the_handles_project_and_prs(self):
        lever = {"unblocks": {"agents": 2, "projects": 1, "prs": 2},
                 "unblocksNames": {"agents": ["A1B", "C2D"], "projects": ["Shop"], "prs": ["acme/app#11", "acme/app#12"]}}
        self.assertEqual(node("focusUnbTip(arg)", lever),
                         "Waiting on this answer: 2 agents (A1B, C2D); 1 project (Shop); 2 PRs (acme/app#11, acme/app#12).")
        self.assertEqual(node("focusUnbTip(arg)", {"unblocks": {"agents": 0, "projects": 0, "prs": 0}, "unblocksNames": {}}),
                         "Nothing waits on this answer yet.")
        self.assertEqual(node("focusUnbTip(arg)", {"unblocks": {"agents": 1}, "unblocksNames": {}}),
                         "Waiting on this answer: 1 agent.")
        self.assertEqual(node("focusUnbTip(null)", None), "Nothing waits on this answer yet.")

    def test_snooze_times_follow_the_local_clock(self):
        got = lambda t, tz: node("focusSnoozeTimes(new Date(arg))", t, tz)
        # Paris in winter is UTC+1: tonight 20:00 is 19:00Z, tomorrow and next week 09:00 are 08:00Z
        self.assertEqual(got("2026-11-12T08:30:00Z", "Europe/Paris"),
                         {"hour": "2026-11-12T09:30:00Z", "tonight": "2026-11-12T19:00:00Z", "tomorrow": "2026-11-13T08:00:00Z", "nextWeek": "2026-11-19T08:00:00Z"})
        # New York is UTC-5: 20:00 is 01:00Z the next day
        self.assertEqual(got("2026-11-12T15:00:00Z", "America/New_York"),
                         {"hour": "2026-11-12T16:00:00Z", "tonight": "2026-11-13T01:00:00Z", "tomorrow": "2026-11-13T14:00:00Z", "nextWeek": "2026-11-19T14:00:00Z"})
        # within an hour of 20:00, or past it: three hours from now, on the hour
        self.assertEqual(got("2026-11-12T18:30:00Z", "Europe/Paris")["tonight"], "2026-11-12T22:00:00Z")  # 19:30 local: 22:30 rounds up to 23:00
        self.assertEqual(got("2026-11-12T19:56:00Z", "Europe/Paris")["tonight"], "2026-11-12T22:00:00Z")  # 20:56 local: 23:00 at the latest, never tomorrow

    def test_tonight_is_not_offered_from_21_00_local(self):
        got = lambda t, tz="Europe/Paris": node("focusSnoozeTimes(new Date(arg))", t, tz)
        self.assertIsNone(got("2026-11-12T20:00:00Z")["tonight"])  # 21:00 local
        self.assertIsNone(got("2026-11-12T22:30:00Z")["tonight"])  # 23:30 local: no rolling past midnight
        late = got("2026-11-12T22:30:00Z")
        self.assertEqual((late["hour"], late["tomorrow"]), ("2026-11-12T23:30:00Z", "2026-11-13T08:00:00Z"))  # the rest is offered
        self.assertIsNotNone(got("2026-11-12T19:59:00Z")["tonight"])  # 20:59 local
        self.assertEqual(node("focusSnoozeTimes(new Date(arg)).tonight", "2026-11-13T01:30:00Z", "America/New_York"), "2026-11-13T04:00:00Z")  # 20:30 in New York: before 21:00, so 23:00

    def test_a_snooze_is_shown_in_local_time(self):
        self.assertEqual(node("focusLocalAt(arg)", "2026-11-13T08:00:00Z", "Europe/Paris"), "Fri 13 Nov, 09:00")
        self.assertEqual(node("focusLocalAt(arg)", "2026-11-13T01:00:00Z", "America/New_York"), "Thu 12 Nov, 20:00")


if __name__ == "__main__":
    unittest.main()
