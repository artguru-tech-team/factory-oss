import os
import tempfile
import unittest

from factory import config, effort, store
from factory.store import FactoryError


class EffortTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    # --- Unit 1: Pool Tests ---

    def test_default_pool(self):
        self.assertEqual(effort.get_pool(), 12)
        d = effort.data()
        self.assertEqual(d["pool"], 12)
        self.assertIsNone(d["warning"])
        self.assertIn("levels", d)
        self.assertIn("reviewers", d)
        self.assertIn("reviewer_assignments", d)

    def test_set_pool_valid(self):
        self.assertEqual(effort.set_pool(2), 2)
        self.assertEqual(effort.get_pool(), 2)

        self.assertEqual(effort.set_pool(16), 16)
        self.assertEqual(effort.get_pool(), 16)

        self.assertEqual(effort.set_pool(30), 30)
        self.assertEqual(effort.get_pool(), 30)

    def test_set_pool_string_and_float_integer(self):
        self.assertEqual(effort.set_pool("15"), 15)
        self.assertEqual(effort.get_pool(), 15)

        self.assertEqual(effort.set_pool(18.0), 18)
        self.assertEqual(effort.get_pool(), 18)

    def test_set_pool_min_bound(self):
        with self.assertRaises(FactoryError) as ctx:
            effort.set_pool(1)
        self.assertIn("at least 2 agents", str(ctx.exception))

    def test_set_pool_max_bound(self):
        with self.assertRaises(FactoryError) as ctx:
            effort.set_pool(31)
        self.assertIn("cannot exceed 30 agents", str(ctx.exception))

    def test_set_pool_invalid_types(self):
        for val in ["abc", True, False, None, 14.5, [], {}]:
            with self.subTest(val=val):
                with self.assertRaises(FactoryError) as ctx:
                    effort.set_pool(val)
                self.assertIn("must be an integer between 2 and 30", str(ctx.exception))

    def test_pool_warning(self):
        self.assertIsNone(effort.pool_warning(12))
        self.assertIsNone(effort.pool_warning(18))
        self.assertIsNotNone(effort.pool_warning(19))
        self.assertIn("Above 18 agents", effort.pool_warning(19))
        self.assertIn("Above 18 agents", effort.pool_warning(30))

    def test_data(self):
        effort.set_pool(22)
        d = effort.data()
        self.assertEqual(d["pool"], 22)
        self.assertIn("Above 18 agents", d["warning"])

    def test_config_fallback(self):
        config.set_value("effort.pool", "14")
        self.assertEqual(effort.get_pool(), 14)

        effort.set_pool(8)
        self.assertEqual(effort.get_pool(), 8)

    # --- Unit 2: Levels Tests ---

    def test_validate_level(self):
        self.assertEqual(effort.validate_level(0), 0)
        self.assertEqual(effort.validate_level(1), 1)
        self.assertEqual(effort.validate_level(5), 5)
        self.assertEqual(effort.validate_level("3"), 3)
        self.assertEqual(effort.validate_level(2.0), 2)

        for invalid in [-1, 6, 10, "foo", None, True, False, 2.5]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(FactoryError):
                    effort.validate_level(invalid)

    def test_get_and_set_level(self):
        # Default level for non-existent or unconfigured project
        self.assertEqual(effort.get_level("proj-a"), 1)

        # Set level 0 (paused)
        self.assertEqual(effort.set_level("proj-a", 0, check_project=False), 0)
        self.assertEqual(effort.get_level("proj-a"), 0)

        # Set level 3
        self.assertEqual(effort.set_level("proj-a", 3, check_project=False), 3)
        self.assertEqual(effort.get_level("proj-a"), 3)

        # Set level with string
        self.assertEqual(effort.set_level("proj-b", "2", check_project=False), 2)
        self.assertEqual(effort.get_level("proj-b"), 2)

        levels = effort.get_levels()
        self.assertEqual(levels["proj-a"], 3)
        self.assertEqual(levels["proj-b"], 2)

    def test_set_levels_batch(self):
        effort.set_levels({"p1": 1, "p2": 4, "p3": 0})
        self.assertEqual(effort.get_level("p1"), 1)
        self.assertEqual(effort.get_level("p2"), 4)
        self.assertEqual(effort.get_level("p3"), 0)

        with self.assertRaises(FactoryError):
            effort.set_levels({"p4": 7})

    # --- Unit 2: Reviewers Tests ---

    def test_default_reviewers(self):
        revs = effort.get_reviewers()
        self.assertEqual(len(revs), 2)
        self.assertEqual(revs[0], {"id": "you", "name": "You", "rate": 6})
        self.assertEqual(revs[1], {"id": "alex", "name": "Alex", "rate": 4})

    def test_validate_reviewer_rate(self):
        self.assertEqual(effort.validate_reviewer_rate(1), 1)
        self.assertEqual(effort.validate_reviewer_rate(20), 20)
        self.assertEqual(effort.validate_reviewer_rate("10"), 10)

        for invalid in [0, 21, -5, "abc", None, True, 4.2]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(FactoryError):
                    effort.validate_reviewer_rate(invalid)

    def test_add_reviewer(self):
        r = effort.add_reviewer("Sam", rate=5)
        self.assertEqual(r["id"], "sam")
        self.assertEqual(r["name"], "Sam")
        self.assertEqual(r["rate"], 5)

        revs = effort.get_reviewers()
        self.assertEqual(len(revs), 3)

        # Adding another with same name produces distinct id
        r2 = effort.add_reviewer("Sam", rate=3)
        self.assertEqual(r2["id"], "sam_1")
        self.assertEqual(len(effort.get_reviewers()), 4)

    def test_remove_reviewer(self):
        effort.add_reviewer("Jordan", rate=4, reviewer_id="jordan")
        effort.set_reviewer_assignment("proj-x", "jordan", check_project=False)
        self.assertEqual(effort.get_reviewer_assignment("proj-x"), "jordan")

        # Removing 'you' is forbidden
        with self.assertRaises(FactoryError) as ctx:
            effort.remove_reviewer("you")
        self.assertIn("cannot remove default reviewer 'you'", str(ctx.exception))

        # Remove jordan
        self.assertTrue(effort.remove_reviewer("jordan"))
        self.assertIsNone(effort.get_reviewer("jordan"))

        # Reverts assigned project to 'you'
        self.assertEqual(effort.get_reviewer_assignment("proj-x"), "you")

    def test_set_reviewer_rate(self):
        updated = effort.set_reviewer_rate("you", 10)
        self.assertEqual(updated["rate"], 10)
        self.assertEqual(effort.get_reviewer("you")["rate"], 10)

        with self.assertRaises(FactoryError):
            effort.set_reviewer_rate("nonexistent", 5)

    def test_reviewer_assignments(self):
        self.assertEqual(effort.get_reviewer_assignment("p1"), "you")
        effort.set_reviewer_assignment("p1", "alex", check_project=False)
        self.assertEqual(effort.get_reviewer_assignment("p1"), "alex")

        # Invalid reviewer raises
        with self.assertRaises(FactoryError):
            effort.set_reviewer_assignment("p1", "unknown_person", check_project=False)

        # Batch assignment
        effort.set_reviewer_assignments({"p1": "you", "p2": "alex"})
        self.assertEqual(effort.get_reviewer_assignment("p1"), "you")
        self.assertEqual(effort.get_reviewer_assignment("p2"), "alex")

    # --- Unit 2: Allocation Tests ---

    def test_calculate_allocation_logic(self):
        projects = [
            {"id": "p-active", "total": 10, "merged": 2, "waiting": 0, "due": "2026-12-10"},
            {"id": "p-large", "total": 20, "merged": 0, "waiting": 1, "due": "2026-12-20"},
            {"id": "p-paused", "total": 8, "merged": 2, "waiting": 0, "due": "2026-12-05"},
            {"id": "p-done", "total": 5, "merged": 5, "waiting": 0, "due": "2026-11-20"},
            {"id": "p-noplan", "total": 0, "merged": 0, "waiting": 0, "due": ""},
        ]
        levels = {
            "p-active": 1,
            "p-large": 2,
            "p-paused": 0,
            "p-done": 1,
            "p-noplan": 0,
        }
        reviewers = [
            {"id": "you", "name": "You", "rate": 6},
            {"id": "alex", "name": "Alex", "rate": 4},
        ]
        assignments = {
            "p-active": "you",
            "p-large": "alex",
            "p-paused": "you",
            "p-done": "you",
            "p-noplan": "you",
        }
        pool = 12
        today = "2026-11-26"

        alloc = effort.calculate_allocation(
            projects=projects,
            pool=pool,
            levels=levels,
            reviewers=reviewers,
            reviewer_assignments=assignments,
            today=today
        )

        self.assertEqual(alloc["p-paused"]["kind"], "paused")
        self.assertEqual(alloc["p-done"]["kind"], "done")
        self.assertEqual(alloc["p-noplan"]["kind"], "noplan")

        act1 = alloc["p-active"]
        self.assertEqual(act1["kind"], "eta")
        self.assertEqual(act1["who"], "you")
        # Total active weight W = 1 (p-active) + 2 (p-large) = 3
        # p-active share = 12 * 1 / 3 = 4.0
        self.assertEqual(act1["share"], 4.0)
        # rem = 8, cap = min(6, max(1, ceil(8/2))) = 4
        self.assertEqual(act1["cap"], 4)
        self.assertEqual(act1["eff"], 4.0)
        # agentRate = 4.0 * 0.5 = 2.0
        self.assertEqual(act1["agentRate"], 2.0)
        # you review capacity = 6, total review weight for 'you' = 1 -> revRate = 6.0
        self.assertEqual(act1["revRate"], 6.0)
        # pace = min(2.0, 6.0) = 2.0
        self.assertEqual(act1["rate"], 2.0)
        # revRate >= agentRate and share <= cap -> bottleneck is 'agents'
        self.assertEqual(act1["bn"], "agents")
        # days = ceil(8 / 2.0) + 0 = 4 days
        self.assertEqual(act1["days"], 4)
        self.assertEqual(act1["eta"], "2026-11-30")

        act2 = alloc["p-large"]
        self.assertEqual(act2["kind"], "eta")
        self.assertEqual(act2["who"], "alex")
        # p-large share = 12 * 2 / 3 = 8.0
        self.assertEqual(act2["share"], 8.0)
        # rem = 20, cap = min(6, max(1, ceil(20/2))) = 6
        self.assertEqual(act2["cap"], 6)
        # eff = min(8.0, 6) = 6.0
        self.assertEqual(act2["eff"], 6.0)
        # agentRate = 6.0 * 0.5 = 3.0
        self.assertEqual(act2["agentRate"], 3.0)
        # alex capacity = 4, review weight for alex = 2 -> revRate = 4.0 * 2 / 2 = 4.0
        self.assertEqual(act2["revRate"], 4.0)
        # pace = min(3.0, 4.0) = 3.0
        self.assertEqual(act2["rate"], 3.0)
        # share (8.0) > cap (6) -> bottleneck is 'cap'
        self.assertEqual(act2["bn"], "cap")
        # days = ceil(20 / 3.0) + 1 (waiting) = 7 + 1 = 8 days
        self.assertEqual(act2["days"], 8)
        self.assertEqual(act2["eta"], "2026-12-04")

        # Total used agents = 4.0 + 6.0 = 10.0, pool = 12 -> idle = 2.0
        self.assertEqual(alloc["_idle"], 2.0)

    # --- Unit 3: History Pace & Delivery Date Recalculation Tests ---

    def test_project_history_pace_no_history(self):
        p = {"id": "p-new", "total": 10, "merged": 0, "history": {}}
        pace = effort.project_history_pace(p, days=7, today="2028-05-15")
        self.assertEqual(pace["velocity"], 0.0)
        self.assertTrue(pace["no_forecast"])
        self.assertIsNone(pace["history_eta"])
        self.assertIsNone(pace["history_days"])

    def test_project_history_pace_with_snapshots(self):
        # 14 days ago: 0 merged. 7 days ago: 1 merged. Today: 3 merged.
        p = {
            "id": "p-hist",
            "total": 10,
            "merged": 3,
            "history": {
                "2028-05-01": [10, 0],
                "2028-05-08": [10, 1],
                "2028-05-15": [10, 3],
            },
            "phases": [
                {"name": "P1", "merged": 3, "total": 10, "start": "2028-05-01", "due": "2028-06-15"}
            ]
        }
        pace = effort.project_history_pace(p, days=7, today="2028-05-15")
        # In last 7 days (05-08 to 05-15): merged 3 - 1 = 2 units. Window: 7 days.
        # velocity = 2 / 7 = 0.286 units/day.
        self.assertEqual(pace["merged_in_window"], 2)
        self.assertAlmostEqual(pace["velocity"], 2 / 7, places=2)
        self.assertFalse(pace["no_forecast"])
        # Remaining units: 10 - 3 = 7. Days = ceil(7 / (2/7)) = ceil(24.5) = 25 days.
        self.assertEqual(pace["history_days"], 25)
        # 2028-05-15 + 25 days = 2028-06-09
        self.assertEqual(pace["history_eta"], "2028-06-09")

    def test_recalculate_project_dates(self):
        p = {
            "id": "p-test",
            "name": "Test Feature",
            "product": "testprod",
            "total": 10,
            "merged": 2,
            "waiting": 0,
            "due": "2028-06-15",
            "history": {
                "2028-05-08": [10, 1],
                "2028-05-15": [10, 2],
            },
            "phases": [
                {"name": "Phase 1", "total": 5, "merged": 2, "start": "2028-05-01", "due": "2028-05-12"},
                {"name": "Phase 2", "total": 5, "merged": 0, "start": "2028-05-12", "due": "2028-06-15"},
            ]
        }
        effort_info = {
            "kind": "eta",
            "rate": 2.0,  # 2 units per day
            "days": 4,    # 8 rem / 2 = 4 days
            "eta": "2028-05-19",
            "bn": "agents"
        }
        recalc = effort.recalculate_project_dates(p, effort_info=effort_info, today="2028-05-15", window_days=7)
        self.assertEqual(recalc["project"], "p-test")
        self.assertEqual(recalc["remaining"], 8)
        self.assertEqual(recalc["effort_eta"], "2028-05-19")
        # Due was 2028-06-15, effort ETA is 2028-05-19 -> slip is -27 days (27 days early!)
        self.assertEqual(recalc["slip_days"], -27)

        # History pace: 1 unit in 7 days -> history days = ceil(8 / (1/7)) = 56 days.
        # Effort days: 4 days -> days saved = 56 - 4 = 52 days!
        self.assertEqual(recalc["days_saved"], 52)

        # Phase breakdown:
        # Phase 1: 3 units remaining / 2 pace = 2 days -> 2028-05-15 + 2 = 2028-05-17
        # Phase 2: 5 units remaining / 2 pace = 3 days -> 2028-05-17 + 3 days = 2028-05-20
        self.assertEqual(len(recalc["phases"]), 2)
        self.assertEqual(recalc["phases"][0]["recalculated_due"], "2028-05-17")
        self.assertEqual(recalc["phases"][1]["recalculated_due"], "2028-05-20")

    def test_apply_recalculated_dates(self):
        product_dir = os.path.join(self.tmp.name, "products", "myprod", "projects")
        os.makedirs(product_dir, exist_ok=True)
        proj_file = os.path.join(product_dir, "proj-1.json")
        proj_data = {
            "id": "proj-1",
            "name": "My Project",
            "product": "myprod",
            "kind": "build",
            "total": 10,
            "merged": 2,
            "phases": [
                {"name": "Phase A", "total": 5, "merged": 2, "start": "2028-05-01", "due": "2028-05-12"},
                {"name": "Phase B", "total": 5, "merged": 0, "start": "2028-05-12", "due": "2028-06-25"},
            ],
            "history": {
                "2028-05-08": [10, 1],
                "2028-05-15": [10, 2],
            }
        }
        store.write(store.project_rel("myprod", "proj-1"), proj_data)

        recalc = effort.apply_recalculated_dates("proj-1", today="2028-05-15")
        self.assertIsNotNone(recalc)
        self.assertEqual(recalc["project"], "proj-1")

        # Verify updated project in store has updated phase due dates
        saved = store.find_project("proj-1")
        self.assertNotEqual(saved["phases"][1]["due"], "2028-06-25")

        # Calling apply on a paused project raises FactoryError
        effort.set_level("proj-1", 0, check_project=False)
        with self.assertRaises(FactoryError):
            effort.apply_recalculated_dates("proj-1", today="2028-05-15")

    # --- Phase 3 Unit 1: Dispatch Split Tests ---

    def test_is_paused(self):
        # Explicit level 0 is paused
        effort.set_level("proj-paused", 0, check_project=False)
        self.assertTrue(effort.is_paused("proj-paused"))

        # Explicit level 1..5 is not paused
        effort.set_level("proj-active", 3, check_project=False)
        self.assertFalse(effort.is_paused("proj-active"))

        # Non-existent project not in levels defaults to not paused
        self.assertFalse(effort.is_paused("non-existent"))

    def test_project_workers(self):
        product_dir = os.path.join(self.tmp.name, "products", "prod-a", "projects")
        os.makedirs(product_dir, exist_ok=True)
        store.write(store.project_rel("prod-a", "proj-active"), {
            "id": "proj-active",
            "name": "Active Project",
            "product": "prod-a",
            "kind": "build",
            "total": 10,
            "merged": 2,
            "phases": [{"name": "Ph 1", "total": 10, "merged": 2, "due": "2028-09-01"}],
        })
        store.write(store.project_rel("prod-a", "proj-done"), {
            "id": "proj-done",
            "name": "Done Project",
            "product": "prod-a",
            "kind": "build",
            "total": 5,
            "merged": 5,
            "phases": [{"name": "Ph 1", "total": 5, "merged": 5, "due": "2028-09-01"}],
        })

        effort.set_pool(12)
        effort.set_level("proj-active", 2, check_project=False)
        effort.set_level("proj-done", 2, check_project=False)

        # Done project gets 0 workers
        self.assertEqual(effort.project_workers("proj-done"), 0)

        # Active project gets >= 1 workers bounded by MAX_WORKERS
        workers = effort.project_workers("proj-active")
        self.assertGreaterEqual(workers, 1)
        self.assertLessEqual(workers, store.MAX_WORKERS)

        # Paused project gets 0 workers
        effort.set_level("proj-active", 0, check_project=False)
        self.assertEqual(effort.project_workers("proj-active"), 0)

    def test_project_split(self):
        product_dir = os.path.join(self.tmp.name, "products", "prod-b", "projects")
        os.makedirs(product_dir, exist_ok=True)
        store.write(store.project_rel("prod-b", "proj-split-1"), {
            "id": "proj-split-1",
            "name": "Split Project 1",
            "product": "prod-b",
            "kind": "build",
            "total": 12,
            "merged": 2,
            "phases": [{"name": "Ph 1", "total": 12, "merged": 2, "due": "2028-10-01"}],
        })
        effort.set_pool(16)
        effort.set_level("proj-split-1", 4, check_project=False)

        # Single project split
        sp = effort.project_split("proj-split-1", today="2028-05-15")
        self.assertEqual(sp["project"], "proj-split-1")
        self.assertEqual(sp["level"], 4)
        self.assertFalse(sp["paused"])
        self.assertEqual(sp["pool"], 16)
        self.assertGreater(sp["eff"], 0)
        self.assertGreater(sp["workers"], 0)
        self.assertEqual(sp["reviewer"], "you")
        self.assertEqual(sp["status"], "eta")

        # Whole-factory split
        full = effort.project_split(today="2028-05-15")
        self.assertEqual(full["pool"], 16)
        self.assertIn("used", full)
        self.assertIn("idle", full)
        self.assertTrue(any(p["project"] == "proj-split-1" for p in full["projects"]))

        # Data includes split when requested
        d = effort.data(include_split=True)
        self.assertIn("split", d)
        self.assertEqual(d["split"]["pool"], 16)
        self.assertIn("reviewer_workloads", d)
        self.assertIn("reviewer_note", d)

    def test_project_reviewer(self):
        # Default reviewer
        rev = effort.project_reviewer("proj-unknown")
        self.assertEqual(rev["id"], "you")
        self.assertEqual(rev["name"], "You")
        self.assertEqual(rev["rate"], 6)

        # Assigned reviewer
        effort.set_reviewer_assignment("proj-assigned", "alex", check_project=False)
        rev = effort.project_reviewer("proj-assigned")
        self.assertEqual(rev["id"], "alex")
        self.assertEqual(rev["name"], "Alex")
        self.assertEqual(rev["rate"], 4)

    def test_reviewer_workloads_and_bottleneck_note(self):
        product_dir = os.path.join(self.tmp.name, "products", "prod-c", "projects")
        os.makedirs(product_dir, exist_ok=True)
        store.write(store.project_rel("prod-c", "p-rev-1"), {
            "id": "p-rev-1",
            "name": "Project 1",
            "product": "prod-c",
            "kind": "build",
            "total": 20,
            "merged": 2,
            "phases": [{"name": "Ph 1", "total": 20, "merged": 2, "due": "2028-10-01"}],
        })
        store.write(store.project_rel("prod-c", "p-rev-2"), {
            "id": "p-rev-2",
            "name": "Project 2",
            "product": "prod-c",
            "kind": "build",
            "total": 10,
            "merged": 2,
            "phases": [{"name": "Ph 1", "total": 10, "merged": 2, "due": "2028-10-01"}],
        })

        effort.set_pool(12)
        effort.set_level("p-rev-1", 3, check_project=False)
        effort.set_level("p-rev-2", 2, check_project=False)
        effort.set_reviewer_assignment("p-rev-1", "you", check_project=False)
        effort.set_reviewer_assignment("p-rev-2", "alex", check_project=False)

        workloads = effort.reviewer_workloads()
        self.assertEqual(len(workloads), 2)
        w_you = next(w for w in workloads if w["id"] == "you")
        w_alex = next(w for w in workloads if w["id"] == "alex")

        self.assertIn("p-rev-1", w_you["active_projects"])
        self.assertEqual(w_you["active_count"], 1)
        self.assertEqual(w_you["total_weight"], 3)

        self.assertIn("p-rev-2", w_alex["active_projects"])
        self.assertEqual(w_alex["active_count"], 1)
        self.assertEqual(w_alex["total_weight"], 2)

        note = effort.reviewer_bottleneck_note(workloads)
        self.assertIsInstance(note, str)
        self.assertTrue(
            "the limit on" in note or "Agents are the limit everywhere" in note
        )

        # Force reviewer bottleneck by lowering capacity to 1 and setting pool high
        effort.set_reviewer_rate("alex", 1)
        effort.set_pool(30)
        alloc = effort.calculate_allocation()
        workloads = effort.reviewer_workloads(allocation=alloc)
        note = effort.reviewer_bottleneck_note(workloads)
        if any(w["bottleneck_count"] > 0 for w in workloads):
            self.assertIn("the limit on", note)
            self.assertIn("More agents will not move those.", note)


if __name__ == "__main__":
    unittest.main()
