import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import pm, build, cli, fit, relay, serve, sources, store
from factory.store import FactoryError
from tests import datasource_env

NOW = datetime(2026, 11, 30, 8, 15, tzinfo=timezone.utc)


def _build_proj(pid, product="acme", name=None, prs=None, phases=None, closed_at=None, merged=0, total=4, kind="build"):
    if phases is None and kind == "build":
        phases = [{"name": "Build", "merged": merged, "inPR": 1, "blocked": 0, "total": total,
                   "start": "2026-11-20", "due": "2026-12-05"}]
    return {
        "id": pid,
        "product": product,
        "kind": kind,
        "name": name or pid.title(),
        "feat": "",
        "prio": None,
        "next": [],
        "prs": prs or [],
        "match": [],
        "createdAt": "2026-11-20T00:00:00Z",
        "phases": phases or [],
        "scopes": [],
        "added": 0,
        "history": {"2026-11-20": [total, 0], "2026-11-30": [total, merged]},
        **({"closedAt": closed_at} if closed_at else {}),
    }


class FitPairsPureTest(unittest.TestCase):
    def test_no_overlap(self):
        projs = [
            _build_proj("a", prs=["acme/app#1"]),
            _build_proj("b", prs=["acme/app#2"]),
        ]
        files = {"acme/app#1": ["src/a.py"], "acme/app#2": ["src/b.py"]}
        self.assertEqual(fit.fit_pairs(projs, files, ()), [])

    def test_one_overlap_and_many_files_why_line(self):
        projs = [
            _build_proj("b-feat", prs=["acme/app#2"]),
            _build_proj("a-feat", prs=["acme/app#1"]),
        ]
        files_one = {"acme/app#1": ["src/shared.py", "src/a.py"], "acme/app#2": ["src/shared.py"]}
        res = fit.fit_pairs(projs, files_one, ())
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["id"], "a-feat:b-feat")
        self.assertEqual(res[0]["a"], "a-feat")
        self.assertEqual(res[0]["b"], "b-feat")
        self.assertEqual(res[0]["files"], ["src/shared.py"])
        self.assertEqual(res[0]["why"], "Both change src/shared.py")

        files_five = {
            "acme/app#1": ["a.py", "b.py", "c.py", "d.py", "e.py"],
            "acme/app#2": ["e.py", "d.py", "c.py", "b.py", "a.py"],
        }
        res5 = fit.fit_pairs(projs, files_five, ())
        self.assertEqual(res5[0]["files"], ["a.py", "b.py", "c.py", "d.py", "e.py"])
        self.assertEqual(res5[0]["why"], "Both change a.py, b.py, c.py and 2 more")

    def test_three_project_overlaps_and_stable_ids(self):
        p1 = _build_proj("proj-c", prs=["acme/app#3"])
        p2 = _build_proj("proj-a", prs=["acme/app#1"])
        p3 = _build_proj("proj-b", prs=["acme/app#2"])
        files = {
            "acme/app#1": ["src/core.py"],
            "acme/app#2": ["src/core.py"],
            "acme/app#3": ["src/core.py"],
        }
        res_fwd = fit.fit_pairs([p1, p2, p3], files, ())
        res_rev = fit.fit_pairs([p3, p2, p1], files, ())
        self.assertEqual(res_fwd, res_rev)
        self.assertEqual([r["id"] for r in res_fwd], [
            "proj-a:proj-b",
            "proj-a:proj-c",
            "proj-b:proj-c",
        ])

    def test_ignores_closed_done_non_build_and_cross_product(self):
        projs = [
            _build_proj("acme-open", product="acme", prs=["acme/app#1"]),
            _build_proj("acme-closed", product="acme", prs=["acme/app#2"], closed_at="2026-11-29T00:00:00Z"),
            _build_proj("acme-done", product="acme", prs=["acme/app#3"], merged=4, total=4),
            _build_proj("acme-loop", product="acme", prs=["acme/app#4"], kind="loop"),
            _build_proj("beta-open", product="beta", prs=["acme/app#5"]),
        ]
        files = {f"acme/app#{n}": ["shared.py"] for n in range(1, 6)}
        self.assertEqual(fit.fit_pairs(projs, files, ()), [])

    def test_dismissed_excluded_and_phase_prs_included(self):
        projs = [
            _build_proj("a", prs=[], phases=[{"name": "P1", "merged": 0, "inPR": 1, "blocked": 0, "total": 2,
                                              "start": "2026-11-20", "due": "2026-12-01", "prs": [["acme/app#10", 2]]}]),
            _build_proj("b", prs=["acme/app#11"]),
            _build_proj("c", prs=["acme/app#12"]),
        ]
        files = {
            "acme/app#10": ["x.py"],
            "acme/app#11": ["x.py"],
            "acme/app#12": ["x.py"],
        }
        res = fit.fit_pairs(projs, files, {"a:b"})
        self.assertEqual([r["id"] for r in res], ["a:c", "b:c"])


class FitStatefulTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_patch = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name, **datasource_env(self.tmp.name)})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []},
            "beta": {"name": "Beta", "workspaces": [], "repos": ["beta/app"], "run_labels": []},
        })
        store.save_project(_build_proj("acme-a", product="acme", name="Checkout flow", prs=["acme/app#101"]))
        store.save_project(_build_proj("acme-b", product="acme", name="Coupon rules", prs=["acme/app#102"]))
        store.save_project(_build_proj("acme-closed", product="acme", name="Old fix", prs=["acme/app#103"], closed_at="2026-11-28T00:00:00Z"))
        store.save_project(_build_proj("beta-a", product="beta", name="Beta search", prs=["beta/app#201"]))
        pm.set_thread("t-pm-agent")  # an ask's answer goes to the PM agent's thread

    def _mock_gh(self, *args):
        if args[:2] == ("pr", "list"):
            repo = args[args.index("--repo") + 1]
            if repo == "acme/app":
                return [
                    {"number": 101, "title": "Checkout PR", "state": "OPEN", "isDraft": False,
                     "reviewDecision": "APPROVED", "statusCheckRollup": []},
                    {"number": 102, "title": "Coupon PR", "state": "OPEN", "isDraft": True,
                     "reviewDecision": "", "statusCheckRollup": []},
                    {"number": 104, "title": "Merged PR", "state": "MERGED", "isDraft": False,
                     "reviewDecision": "APPROVED", "statusCheckRollup": []},
                ]
            return [
                {"number": 201, "title": "Beta PR", "state": "OPEN", "isDraft": False,
                 "reviewDecision": "", "statusCheckRollup": []},
            ]
        if args[:2] == ("pr", "view") and "--json" in args:
            repo = args[args.index("--repo") + 1]
            num = args[2]
            fields = args[args.index("--json") + 1]
            if fields == "files":
                if repo == "acme/app" and num == "101":
                    return {"files": [{"path": "src/checkout.py"}, {"path": "src/pricing.py"}]}
                if repo == "acme/app" and num == "102":
                    return {"files": [{"path": "src/pricing.py"}]}
                if repo == "beta/app" and num == "201":
                    return {"files": [{"path": "src/pricing.py"}]}
            return {
                "number": int(num), "title": f"PR #{num}", "state": "MERGED",
                "isDraft": False, "reviewDecision": "APPROVED", "statusCheckRollup": [],
            }
        raise AssertionError(f"unexpected gh call: {args}")

    def test_run_dry_and_write_fetch_each_open_pr_once(self):
        calls = []

        def fake_gh(*args):
            calls.append(args)
            return self._mock_gh(*args)

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh):
            dry_res = fit.run(dry=True, now=NOW)
        self.assertTrue(dry_res["dry"])
        self.assertEqual(len(dry_res["pairs"]), 1)
        self.assertEqual(dry_res["pairs"][0]["id"], "acme-a:acme-b")
        self.assertFalse(os.path.exists(store.path(fit.FIT_REL)))

        calls.clear()
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh):
            res = fit.run(dry=False, now=NOW)
        self.assertFalse(res["dry"])
        self.assertEqual(res["lastRun"], "2026-11-30T08:15:00Z")
        self.assertEqual(len(res["pairs"]), 1)
        file_views = [c for c in calls if c[:2] == ("pr", "view") and "files" in c]
        self.assertEqual(len(file_views), 3)  # acme#101, acme#102, beta#201 — each fetched once

        saved = store.read(fit.FIT_REL, {})
        self.assertEqual(saved["lastRun"], "2026-11-30T08:15:00Z")
        self.assertEqual(len(saved["pairs"]), 1)

    def test_ask_is_idempotent_and_files_one_inbox_item(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        r1 = fit.ask("acme-a:acme-b", now=NOW)
        r2 = fit.ask("acme-a:acme-b", now=NOW)
        self.assertEqual(r1["id"], r2["id"])
        self.assertFalse(r1["alreadyAsked"])
        self.assertTrue(r2["alreadyAsked"])

        items = store.inbox()["items"]
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["id"], r1["id"])
        self.assertEqual(it["kind"], "action")
        self.assertEqual(it["project"], "acme-a")
        self.assertEqual(it["title"], "Reconcile Checkout flow and Coupon rules: both change src/pricing.py")
        self.assertEqual(it["options"], [
            ["a", "Change Checkout flow's plan"],
            ["b", "Change Coupon rules's plan"],
            ["c", "Merge both into one plan"],
            ["d", "Not a conflict"],
        ])
        self.assertEqual(it["reco"], "a")
        self.assertEqual(it["why"], "Both change src/pricing.py")
        self.assertEqual(it["thread"], "t-pm-agent")

        st = fit.state()
        self.assertEqual(st["pairs"][0]["asked"], r1["id"])
        self.assertEqual(st["asked"]["acme-a:acme-b"], r1["id"])

        # Subsequent run keeps asked id
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        self.assertEqual(fit.state()["pairs"][0]["asked"], r1["id"])

    def test_dismiss_and_restore_and_preserved_across_runs(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        fit.dismiss("acme-a:acme-b")
        self.assertEqual(fit.state()["pairs"], [])
        self.assertEqual(fit.state()["dismissed"], ["acme-a:acme-b"])

        # Re-running keeps it dismissed
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            r = fit.run(now=NOW)
        self.assertEqual(r["pairs"], [])
        self.assertEqual(r["dismissed"], ["acme-a:acme-b"])

        # Restore brings it back
        restored = fit.restore()
        self.assertEqual(restored["restored"], 1)
        self.assertEqual(len(fit.state()["pairs"]), 1)
        self.assertEqual(fit.state()["dismissed"], [])

    def test_cli_and_serve_and_build_collect(self):
        # Never run: build.collect includes fit with lastRun None
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            data_before = build.collect(now=NOW)
        self.assertEqual(data_before["fit"], {"lastRun": None, "pairs": [], "dismissed": [], "asked": {},
                                              "hubs": {}, "skipped": []})

        # CLI run --json
        buf = io.StringIO()
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh), contextlib.redirect_stdout(buf):
            code = cli.main(["pm", "fit", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(len(parsed["pairs"]), 1)

        # Serve POST /api/pm fit-ask, fit-dismiss, fit-restore
        status, body = serve.save_pm({"action": "fit-ask", "pair": "acme-a:acme-b"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["fit"]["pairs"][0]["asked"], body["id"])

        status, body = serve.save_pm({"action": "fit-dismiss", "pair": "acme-a:acme-b"})
        self.assertEqual(status, 200)
        self.assertEqual(body["fit"]["pairs"], [])
        self.assertEqual(body["fit"]["dismissed"], ["acme-a:acme-b"])

        status, body = serve.save_pm({"action": "fit-restore"})
        self.assertEqual(status, 200)
        self.assertEqual(body["restored"], 1)
        self.assertEqual(len(body["fit"]["pairs"]), 1)

        status, body = serve.save_pm({"action": "fit-ask", "pair": ""})
        self.assertEqual(status, 400)

        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            data_after = build.collect(now=NOW)
        self.assertIsNotNone(data_after["fit"]["lastRun"])
        self.assertEqual(len(data_after["fit"]["pairs"]), 1)

    def test_corrupt_fit_json_warns_without_breaking_build(self):
        store.write_text(fit.FIT_REL, "{not valid json")
        with self.assertRaises(FactoryError):
            fit.state()
        warnings = []
        d = fit.data(warnings)
        self.assertIn("error", d)
        self.assertTrue(any("fit.json" in w for w in warnings))

    def test_cron_line_exists(self):
        crontab_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "deploy", "crontab.txt")
        with open(crontab_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("# factory-pm-fit", content)
        self.assertIn("factory pm fit", content)
        self.assertIn("--every 10080", content)


    def test_a_github_failure_keeps_the_last_good_pairs_and_fails(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        good = fit.state()

        def down(*args):
            raise FactoryError("gh failed: API rate limit exceeded")
        later = NOW + timedelta(days=7)
        with mock.patch.object(sources, "gh_json", side_effect=down), self.assertRaises(FactoryError):
            fit.run(now=later)
        st = fit.state()
        self.assertEqual((st["pairs"], st["lastRun"]), (good["pairs"], good["lastRun"]))
        d = fit.data()
        self.assertTrue(d["warnings"])
        self.assertEqual(d["failedAt"], store.iso(later))
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=later)  # a clean run clears the warning
        self.assertNotIn("warnings", fit.data())

    def test_one_unreadable_pr_does_not_drop_its_pairs(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)

        def one_down(*args):
            if args[:2] == ("pr", "view") and args[2] == "102":
                raise FactoryError("rate limit")
            return self._mock_gh(*args)
        with mock.patch.object(sources, "gh_json", side_effect=one_down), self.assertRaises(FactoryError):
            fit.run(now=NOW + timedelta(days=7))
        self.assertEqual([p["id"] for p in fit.state()["pairs"]], ["acme-a:acme-b"])

    def test_answering_not_a_conflict_dismisses_and_other_answers_show(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        iid = fit.ask("acme-a:acme-b", now=NOW)["id"]
        store.write("answers.json", {iid: {"choice": "a", "note": "", "at": store.iso(NOW)}})
        self.assertEqual(fit.data()["pairs"][0]["answered"], "a")
        store.write("answers.json", {iid: {"choice": "d", "note": "", "at": store.iso(NOW)}})
        # hidden for good, but not a page dismissal: Restore neither counts nor brings it back
        self.assertEqual((fit.data()["pairs"], fit.data()["dismissed"]), ([], []))
        self.assertEqual(fit.restore()["restored"], 0)
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            r = fit.run(now=NOW + timedelta(days=7))
        self.assertEqual((r["pairs"], fit.data()["pairs"]), ([], []))

    def test_a_pr_github_does_not_know_is_skipped_not_fatal(self):
        store.save_project(_build_proj("acme-typo", product="acme", name="Typo", prs=["acme/app#9999"]))

        def typo(*args):
            if args[:2] == ("pr", "view") and args[2] == "9999":
                raise FactoryError("Could not resolve to a PullRequest")
            return self._mock_gh(*args)
        with mock.patch.object(sources, "gh_json", side_effect=typo):
            r = fit.run(now=NOW)
        self.assertEqual([p["id"] for p in r["pairs"]], ["acme-a:acme-b"])
        d = fit.data()
        self.assertEqual((d["lastRun"], "warnings" in d), (store.iso(NOW), False))
        self.assertTrue(any("9999" in w for w in d["skipped"]))

    def test_hub_files_are_recorded_for_the_page(self):
        for i in (3, 4):
            store.save_project(_build_proj(f"acme-h{i}", product="acme", name=f"H{i}", prs=[f"acme/app#10{i + 2}"]))

        def hub(*args):
            if args[:2] == ("pr", "list"):
                rows = self._mock_gh(*args)
                return rows + [{"number": n, "title": "x", "state": "OPEN", "isDraft": False, "reviewDecision": "",
                                "statusCheckRollup": []} for n in (105, 106)] if args[args.index("--repo") + 1] == "acme/app" else rows
            if args[:2] == ("pr", "view") and args[2] in ("105", "106"):
                return {"files": [{"path": "src/pricing.py"}]}
            return self._mock_gh(*args)
        with mock.patch.object(sources, "gh_json", side_effect=hub):
            r = fit.run(now=NOW)
        self.assertEqual((r["pairs"], fit.data()["hubs"]), ([], {"acme": ["src/pricing.py"]}))

    def test_ask_needs_the_pm_agent_thread(self):
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        store.write("config.json", {})
        with self.assertRaises(FactoryError):
            fit.ask("acme-a:acme-b", now=NOW)
        self.assertEqual(store.inbox()["items"], [])

    def test_add_plan_pair_validations(self):
        store.save_project(_build_proj("acme-done", product="acme", name="Done", merged=4, total=4))
        store.save_project(_build_proj("acme-loop", product="acme", name="Loop", kind="loop"))

        cases = [
            ("missing", "acme-a", "unknown"),
            ("acme-a", "missing", "unknown"),
            ("acme-a", "acme-closed", "closed"),
            ("acme-a", "acme-done", "done"),
            ("acme-a", "acme-loop", "build"),
            ("acme-a", "beta-a", "different products"),
            ("acme-a", "acme-a", "itself"),
            ("acme-a", "acme-b", "   "),
            ("acme-a", "acme-b", "x" * 301),
        ]
        for a, b, reason in cases:
            args = (a, b, "valid reason") if reason in ("unknown", "closed", "done", "build", "different products", "itself") else (a, b, reason)
            with self.subTest(a=a, b=b, reason=len(reason)), self.assertRaises(FactoryError):
                fit.add_plan_pair(*args, now=NOW)

        # Dismissed pair refused until restored
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        fit.dismiss("acme-a:acme-b")
        with self.assertRaises(FactoryError) as ctx:
            fit.add_plan_pair("acme-a", "acme-b", "Both mutate cart discounts", now=NOW)
        self.assertIn("dismissed: restore it first", str(ctx.exception))

        # Answered "Not a conflict" refused
        fit.restore()
        iid = fit.ask("acme-a:acme-b", now=NOW)["id"]
        store.write("answers.json", {iid: {"choice": "d", "note": "", "at": store.iso(NOW)}})
        with self.assertRaises(FactoryError) as ctx2:
            fit.add_plan_pair("acme-a", "acme-b", "Both mutate cart discounts", now=NOW)
        self.assertIn("answered not a conflict", str(ctx2.exception))

    def test_state_rejects_bad_plan_pairs(self):
        store.write(fit.FIT_REL, {"lastRun": None, "pairs": [], "dismissed": [], "asked": {}, "planPairs": []})
        with self.assertRaises(FactoryError):
            fit.state()
        store.write(fit.FIT_REL, {"lastRun": None, "pairs": [], "dismissed": [], "asked": {}, "planPairs": {"a:b": "bad"}})
        with self.assertRaises(FactoryError):
            fit.state()

    def test_plan_pair_immediate_survives_run_updates_closes_and_dismisses(self):
        store.save_project(_build_proj("acme-c", product="acme", name="Cart tax", prs=[]))

        # Added in reverse id order, stripped reason, visible in data() at once
        added = fit.add_plan_pair("acme-c", "acme-a", "  Both rewrite checkout tax calculation  ", now=NOW)
        self.assertEqual(added["id"], "acme-a:acme-c")
        self.assertEqual(added["a"], "acme-a")
        self.assertEqual(added["b"], "acme-c")
        self.assertEqual(added["source"], "plan")
        self.assertEqual(added["why"], "Both rewrite checkout tax calculation")
        self.assertEqual(added["files"], [])
        self.assertEqual(added["at"], "2026-11-30T08:15:00Z")

        d = fit.data()
        self.assertEqual([p["id"] for p in d["pairs"]], ["acme-a:acme-c"])
        self.assertEqual(d["pairs"][0]["source"], "plan")

        # Re-adding updates the reason without duplicating
        fit.add_plan_pair("acme-a", "acme-c", "Updated tax conflict reason", now=NOW + timedelta(hours=1))
        self.assertEqual(len(fit.data()["pairs"]), 1)
        self.assertEqual(fit.data()["pairs"][0]["why"], "Updated tax conflict reason")

        # Survives run() alongside file pair acme-a:acme-b
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            r = fit.run(now=NOW)
        self.assertEqual([p["id"] for p in r["pairs"]], ["acme-a:acme-b", "acme-a:acme-c"])
        self.assertEqual(r["pairs"][1]["source"], "plan")
        self.assertEqual(r["pairs"][1]["why"], "Updated tax conflict reason")
        self.assertIn("acme-a:acme-c", fit.state()["planPairs"])

        # Closing a project drops the pair from computed pairs
        proj_c = store.find_project("acme-c")
        proj_c["closedAt"] = "2026-11-30T09:00:00Z"
        store.save_project(proj_c)
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            r2 = fit.run(now=NOW + timedelta(days=7))
        self.assertEqual([p["id"] for p in r2["pairs"]], ["acme-a:acme-b"])

        # Reopen and dismiss -> out of pairs and of every run; Restore brings it back for good
        proj_c.pop("closedAt")
        store.save_project(proj_c)
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW + timedelta(days=7))
        fit.dismiss("acme-a:acme-c")
        self.assertNotIn("acme-a:acme-c", [p["id"] for p in fit.data()["pairs"]])
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW + timedelta(days=8))
        self.assertNotIn("acme-a:acme-c", [p["id"] for p in fit.data()["pairs"]])
        fit.restore()
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW + timedelta(days=14))
        self.assertIn("acme-a:acme-c", [p["id"] for p in fit.data()["pairs"]])

        # Asking about a plan-only pair names the clash, not shared files
        fit.ask("acme-a:acme-c", now=NOW)
        it = next(i for i in store.inbox()["items"] if "acme-a:acme-c" in i["context"])
        self.assertIn("their plans clash", it["title"])
        self.assertNotIn("none listed", it["context"])

    def test_plan_pair_merges_with_file_pair_as_both(self):
        # 1. File pair exists first -> add_plan_pair upgrades it to source="both" immediately
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(now=NOW)
        fit.add_plan_pair("acme-a", "acme-b", "Coupons double-apply during checkout retry", now=NOW)
        pairs_now = fit.data()["pairs"]
        self.assertEqual(len(pairs_now), 1)
        self.assertEqual(pairs_now[0]["source"], "both")
        self.assertEqual(pairs_now[0]["files"], ["src/pricing.py"])
        self.assertEqual(pairs_now[0]["why"], "Both change src/pricing.py")
        self.assertEqual(pairs_now[0]["reason"], "Coupons double-apply during checkout retry")

        # 2. Subsequent run() preserves source="both" and reason
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            r = fit.run(now=NOW + timedelta(days=7))
        self.assertEqual(len(r["pairs"]), 1)
        self.assertEqual(r["pairs"][0]["source"], "both")
        self.assertEqual(r["pairs"][0]["reason"], "Coupons double-apply during checkout retry")

    def test_plans_output_and_no_gh_calls(self):
        p_a = store.find_project("acme-a")
        p_a["next"] = ["Finish stripe webhook", "Add refund guard"]
        store.save_project(p_a)
        fit.add_plan_pair("acme-a", "acme-b", "Both alter cart totals", now=NOW)

        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("plans() must not call gh")):
            out = fit.plans()

        self.assertIn("acme-a: Checkout flow", out)
        self.assertIn("Build 0/4", out)
        self.assertIn("Finish stripe webhook; Add refund guard", out)
        self.assertIn("acme/app#101", out)
        self.assertIn("acme-a:acme-b: Both alter cart totals", out)
        self.assertNotIn("acme-closed", out)

    def test_run_notifies_pm_agent_when_thread_set_and_handles_relay_error(self):
        # Dry run sends nothing
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(dry=True, now=NOW)
        self.assertEqual(relay.load_outbox(), [])

        # Real run with pm.thread set queues one pm-ping message
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            res = fit.run(dry=False, now=NOW)
        outbox = relay.load_outbox()
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["thread"], "t-pm-agent")
        self.assertEqual(outbox[0]["kind"], pm.PING_KIND)
        self.assertIn("Weekly fit check ran: 1 pairs from shared files.", outbox[0]["text"])
        self.assertIn("factory pm fit --plans", outbox[0]["text"])
        self.assertIn("factory pm fit-add A B --reason", outbox[0]["text"])
        self.assertEqual(res["warnings"], [])

        # Relay error does not fail the run; appends to warnings
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh), \
             mock.patch.object(relay, "enqueue_message", side_effect=RuntimeError("disk full")):
            res_err = fit.run(dry=False, now=NOW + timedelta(days=7))
        self.assertEqual(len(res_err["pairs"]), 1)
        self.assertTrue(any("PM agent" in w and "disk full" in w for w in res_err["warnings"]))

        # Unset pm.thread sends nothing
        store.write("config.json", {})
        with mock.patch.object(sources, "gh_json", side_effect=self._mock_gh):
            fit.run(dry=False, now=NOW + timedelta(days=14))
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_cli_fit_add_and_fit_plans(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["pm", "fit-add", "acme-a", "acme-b", "--reason", "Shared session key"])
        self.assertEqual(code, 0)
        self.assertEqual(buf.getvalue().strip(), "ok: pair acme-a:acme-b added")
        self.assertIn("acme-a:acme-b", fit.state()["planPairs"])

        buf_plans = io.StringIO()
        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("fit --plans must not call gh")), \
             contextlib.redirect_stdout(buf_plans):
            code_plans = cli.main(["pm", "fit", "--plans"])
        self.assertEqual(code_plans, 0)
        self.assertIn("acme-a: Checkout flow", buf_plans.getvalue())
        self.assertIn("acme-a:acme-b: Shared session key", buf_plans.getvalue())
        self.assertIsNone(fit.state()["lastRun"])


class HubFileTest(unittest.TestCase):
    def test_a_file_most_features_change_is_not_a_clash(self):
        projs = [_build_proj(f"p{i}", product="acme", name=f"P{i}", prs=[f"acme/app#{i}"]) for i in range(4)]
        files = {f"acme/app#{i}": ["cli.py"] for i in range(4)}
        files["acme/app#0"] = ["cli.py", "billing.py"]
        files["acme/app#1"] = ["cli.py", "billing.py"]
        self.assertEqual([(p["id"], p["files"]) for p in fit.fit_pairs(projs, files)], [("p0:p1", ["billing.py"])])


if __name__ == "__main__":
    unittest.main()
