"""Inbox Focus mode: what waits on an item (build.focus_data) and the order of the queue (template/ui/focus-order.js,
run in node: it has no page globals)."""
import json
import os
import shutil
import subprocess
import unittest
from datetime import datetime, timezone

from factory import build

ORDER_JS = os.path.join(os.path.dirname(__file__), "..", "template", "ui", "focus-order.js")
NOW = datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc)


def node(expr, arg):
    """Evaluate `expr` (a JS expression over `arg`) with focus-order.js loaded; the JSON it returns."""
    src = open(ORDER_JS, encoding="utf-8").read()
    out = subprocess.run(["node", "-e", f"{src}\nconst arg={json.dumps(arg)};console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class FocusData(unittest.TestCase):
    PROJECT = {"id": "shop", "closedAt": None, "parked": False, "prs": ["acme/app#7", "acme/app#8"],
               "phases": [["Build", 3, 5, "2026-11-01", "2026-11-20", 1, 2], ["Polish", 0, 4, "2026-11-21", "2026-12-05", 0, 0]]}
    PRS = {"acme/app#7": ["Retry policy", "pass", "Open"], "acme/app#8": ["Old copy", "pass", "Merged"]}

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
        self.assertRegex(self.why([self.item("a")]), r"^Last one")
        self.assertRegex(self.why([self.item("a", agents=1)], ["a"]), r"^Skipped earlier")
        self.assertRegex(self.why([self.item("a", agents=1), self.item("b", agents=1)], ["a"]), r"^Most blocked first\..*the rest were skipped")

    def test_the_words_for_what_waits_and_when_it_is_due(self):
        self.assertEqual(node("[focusUnbText({agents:1,projects:2,prs:1}),focusUnbText({}),focusUnbText({agents:3})]", None),
                         ["1 agent, 2 projects, 1 PR", "nothing yet", "3 agents"])
        self.assertEqual(node("['2026-11-12','2026-11-15','2026-11-10',null].map(d=>focusDueText({due:d},new Date('2026-11-12T20:00:00Z')))", None),
                         ["Due today", "Due in 3 d", "Overdue by 2 d", "No deadline"])

    def test_snooze_times_for_one_hour_and_tonight(self):
        got = lambda t: node("focusSnoozeTimes(new Date(arg))", t)
        self.assertEqual(got("2026-11-12T08:30:00Z"), {"hour": "2026-11-12T09:30:00Z", "tonight": "2026-11-12T18:00:00Z"})
        self.assertEqual(got("2026-11-12T17:30:00Z"), {"hour": "2026-11-12T18:30:00Z", "tonight": "2026-11-12T21:00:00Z"})  # under an hour to 18:00: +3 h
        self.assertEqual(got("2026-11-12T22:10:00Z"), {"hour": "2026-11-12T23:10:00Z", "tonight": "2026-11-13T02:00:00Z"})


if __name__ == "__main__":
    unittest.main()
