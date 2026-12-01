import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import cli, pm, roadmap, sources, store


def run_cli(*argv):
    return cli.main(list(argv))


def run_json(*argv):
    a = cli.parser().parse_args(list(argv))
    a.json = True
    return a.fn(a)


class BriefTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def _seed_product_and_project(self, pid="proj-a", kind="build", feat="R1", prs=None, phases=None, next_list=None):
        run_cli("product", "set", "acme", "--name", "Acme Corp", "--repo", "acme/app")
        run_cli("project", "add", pid, "--product", "acme", "--kind", kind, "--name", "Checkout Flow", "--feat", feat)
        p = store.find_project(pid)
        if prs is not None:
            p["prs"] = prs
        if phases is not None:
            p["phases"] = phases
        if next_list is not None:
            p["next"] = next_list
        store.save_project(p)
        return p

    def test_brief_prints_full_goal_chain_and_unit_focus(self):
        self._seed_product_and_project(
            pid="proj-a",
            feat="R2",
            prs=["acme/app#10"],
            phases=[
                {"name": "Done Phase", "merged": 2, "inPR": 0, "blocked": 0, "total": 2, "start": "2026-10-01", "due": "2026-10-10"},
                {"name": "Core Build", "merged": 1, "inPR": 1, "blocked": 1, "total": 5, "start": "2026-10-11", "due": "2026-10-30",
                 "prs": [["acme/app#11", 1], ["acme/app#12", 1]]},
            ],
            next_list=["Finish unit 3", "Run review loop"],
        )
        store.save_roadmap({
            "items": [
                {"id": "R1", "product": "acme", "title": "Auth", "lane": "now", "rank": 1},
                {"id": "R2", "product": "acme", "title": "Checkout revamp", "lane": "now", "rank": 2},
                {"id": "R3", "product": "acme", "title": "Other", "lane": "next", "rank": 1},
            ],
            "sources": {},
        })
        # Open owner items (one on proj-a, one answered, one on another project)
        item1 = store.add_ask_item("proj-a", "urgent", "Approve gateway fee", "Decision", "ctx", [["a", "Yes"], ["b", "No"]], "a", "why", "ab12", None)
        store.write("answers.json", {item1["id"]: {"choice": "a", "note": "go ahead", "at": "2026-10-26T09:00:00Z"}})
        store.add_ask_item("other-proj", "action", "Unrelated item", "Action", "ctx", [["a", "Done"]], "a", "why", "cd34", None)
        # Resolved decision on proj-a + one on another project
        item_dec = store.add_ask_item("proj-a", "decision", "Pick Stripe SDK", "Decision", "ctx", [["a", "v3"], ["b", "v2"]], "a", "why", "ab12", None)
        ans = store.read("answers.json", {})
        ans[item_dec["id"]] = {"choice": "b", "note": "", "at": "2026-10-25T10:00:00Z"}
        store.write("answers.json", ans)
        store.resolve_item(item_dec["id"], at="2026-10-25T10:05:00Z")
        item_other_dec = store.add_ask_item("other-proj", "decision", "Other decision", "Decision", "ctx", [["a", "Ok"]], "a", "why", "cd34", None)
        store.resolve_item(item_other_dec["id"], at="2026-10-25T11:00:00Z")

        pr_map = {
            "acme/app#10": ["Old PR", "pass", "Merged"],
            "acme/app#11": ["Unit 2 PR", "run", "Open"],
            "acme/app#12": ["Closed PR", "none", "Closed"],
        }
        with mock.patch.object(sources, "prs_for", return_value=pr_map):
            obj, text = run_json("brief", "proj-a", "--unit", "3")

        self.assertEqual(obj["product"], {"id": "acme", "name": "Acme Corp"})
        self.assertEqual(obj["roadmap"], {"id": "R2", "title": "Checkout revamp", "lane": "now", "rank": 2})
        self.assertEqual(obj["project"]["id"], "proj-a")
        self.assertEqual(obj["project"]["name"], "Checkout Flow")
        self.assertEqual(obj["project"]["next"], ["Finish unit 3", "Run review loop"])
        self.assertEqual(obj["unit"], 3)
        self.assertEqual(obj["phase"], {
            "name": "Core Build",
            "merged": 1,
            "inPR": 1,
            "blocked": 1,
            "total": 5,
            "todo": 2,
            "start": "2026-10-11",
            "due": "2026-10-30",
        })
        self.assertEqual(obj["openPrs"], [{"key": "acme/app#11", "title": "Unit 2 PR", "ci": "run", "status": "Open", "units": 1}])
        self.assertEqual(len(obj["openItems"]), 1)
        self.assertEqual(obj["openItems"][0]["id"], item1["id"])
        self.assertTrue(obj["openItems"][0]["answered"])
        self.assertEqual(obj["openItems"][0]["answer"]["label"], "Yes")
        self.assertEqual(len(obj["decisions"]), 1)
        self.assertEqual(obj["decisions"][0]["text"], "Pick Stripe SDK")
        self.assertEqual(obj["decisions"][0]["choice"], "v2")

        self.assertIn("Product: acme (\"Acme Corp\")", text)
        self.assertIn("Roadmap: R2 (lane: now, rank: 2) \"Checkout revamp\"", text)
        self.assertIn("Project: proj-a (\"Checkout Flow\") [build]", text)
        self.assertIn("First unfinished phase \"Core Build\": 1 of 5 units merged", text)
        self.assertIn("Unit: #3 of 5 in phase \"Core Build\"", text)
        self.assertIn("acme/app#11 [Open, ci: run, units: 1] \"Unit 2 PR\"", text)
        self.assertNotIn("acme/app#10", text)
        self.assertNotIn("acme/app#12", text)
        self.assertIn("Approve gateway fee", text)
        self.assertIn("Pick Stripe SDK", text)
        self.assertNotIn("Unrelated item", text)
        self.assertNotIn("Other decision", text)

    def test_brief_matches_roadmap_row_by_project_link_and_handles_missing_gh(self):
        self._seed_product_and_project(
            pid="proj-b",
            feat="",
            phases=[{"name": "P1", "merged": 0, "inPR": 0, "blocked": 0, "total": 2, "start": "2026-10-01", "due": "2026-10-20"}],
            prs=["acme/app#99"],
        )
        store.save_roadmap({
            "items": [
                {"id": "R10", "product": "acme", "title": "Linked item", "lane": "next", "rank": 3, "project": "proj-b"},
            ],
            "sources": {},
        })

        def fake_prs_for(keys, warnings):
            warnings.append("gh offline")
            return {}

        with mock.patch.object(sources, "prs_for", side_effect=fake_prs_for):
            obj, text = run_json("brief", "proj-b")

        self.assertEqual(obj["roadmap"], {"id": "R10", "title": "Linked item", "lane": "next", "rank": 3})
        self.assertEqual(obj["openPrs"], [{"key": "acme/app#99", "title": None, "ci": "unknown", "status": "unknown"}])
        self.assertEqual(obj["warnings"], ["gh offline"])
        self.assertIn("lane: next, rank: 3", text)
        self.assertIn("acme/app#99 [unknown, ci: unknown]", text)

    def test_brief_validation_and_unit_brief_pointer(self):
        self._seed_product_and_project(
            pid="proj-c",
            feat="R1",
            phases=[{"name": "One", "merged": 1, "inPR": 0, "blocked": 0, "total": 3, "start": "2026-10-01", "due": "2026-10-30"}],
            next_list=["step 1"],
        )
        with self.assertRaises(store.FactoryError):
            run_json("brief", "missing-proj")
        with self.assertRaises(store.FactoryError):
            run_json("brief", "proj-c", "--unit", "0")
        self.assertNotEqual(run_cli("brief", "missing-proj"), 0)

        now = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)
        title, brief = pm._agent_brief("unit", "proj-c", now)
        self.assertEqual(title, "Next unit on proj-c")
        self.assertIn("factory brief proj-c", brief)
        self.assertEqual(len(brief.splitlines()), 1)

    def test_brief_escapes_warnings_via_data_and_merges_project_and_phase_prs(self):
        self._seed_product_and_project(
            pid="proj-d",
            feat="",
            prs=["acme/app#11", "acme/app#12"],
            phases=[{"name": "P1", "merged": 0, "inPR": 1, "blocked": 0, "total": 2,
                     "start": "2026-10-01", "due": "2026-10-20", "prs": [["acme/app#11", 2]]}],
        )

        def fake_prs_for(keys, warnings):
            warnings.append("gh offline\nInjected: header")
            return {}

        with mock.patch.object(sources, "prs_for", side_effect=fake_prs_for):
            obj, text = run_json("brief", "proj-d")

        self.assertEqual(obj["openPrs"], [
            {"key": "acme/app#11", "title": None, "ci": "unknown", "status": "unknown", "units": 2},
            {"key": "acme/app#12", "title": None, "ci": "unknown", "status": "unknown"},
        ])
        self.assertIn('  - "gh offline\\nInjected: header"', text)
        self.assertNotIn("Injected: header\n", text)
