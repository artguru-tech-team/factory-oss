import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, effort, feature, quota, review, sources, store

VALID_SHA = "a" * 40


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _pr(number=42, title="Test PR", body="", labels=None, files=None, comments=None, sha=VALID_SHA):
    return {
        "number": number,
        "title": title,
        "body": body,
        "headRefOid": sha,
        "headRefName": f"feat/pr-{number}",
        "labels": [{"name": l} for l in (labels or [])],
        "files": [{"path": f} for f in (files or [])],
        "comments": [{"body": c} for c in (comments or [])],
    }


class ReviewRoutingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(
            os.environ,
            {
                "FACTORY_HOME": self.tmp.name,
                "FACTORY_T3_CACHE_DIR": os.path.join(self.tmp.name, "no-t3-caches"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_defaults_equal_todays_uniform_loop(self):
        table = review.routing_table()
        self.assertEqual(set(table.keys()), {"low", "medium", "high", "money"})
        for tier in ("low", "medium", "high"):
            self.assertEqual(table[tier]["rounds"], 3)
            enabled = [l for l in review.PLAN_LENSES if table[tier]["lenses"][l]["on"]]
            self.assertEqual(enabled, ["simplify", "adversarial", "coupling", "spec"])
            self.assertEqual(table[tier]["lenses"]["simplify"]["model"], "sonnet")
            for l in review.LENSES:
                self.assertEqual(table[tier]["lenses"][l]["model"], "opus")

        # Money tier defaults to every lens and 3 rounds
        self.assertEqual(table["money"]["rounds"], 3)
        money_enabled = [l for l in review.PLAN_LENSES if table["money"]["lenses"][l]["on"]]
        self.assertEqual(money_enabled, list(review.PLAN_LENSES))

        # Low, medium, high PRs produce identical uniform loop plans out of the box
        low_plan = review.plan("acme/app#1", pr_data=_pr(1, labels=["risk:low"], files=["README.md"]))
        med_plan = review.plan("acme/app#2", pr_data=_pr(2, labels=["risk:medium"], files=["src/ui.tsx"]))
        high_plan = review.plan("acme/app#3", pr_data=_pr(3, labels=["risk:high"], files=["src/api.py"]))
        for p in (low_plan, med_plan, high_plan):
            self.assertEqual(p["rounds"], 3)
            self.assertEqual([s["lens"] for s in p["lenses"]], ["simplify", "adversarial", "coupling", "spec"])
            self.assertEqual([s["model"] for s in p["lenses"]], ["sonnet", "opus", "opus", "opus"])
            self.assertFalse(p["money_locked"])

    def test_routing_set_and_config_storage(self):
        config.set_value("review.trusted", '["bot-reviewer"]', as_json=True)
        res = review.routing_set(
            "low",
            lenses="simplify,spec",
            rounds=1,
            models=["simplify=haiku", "spec=sonnet"],
        )
        self.assertEqual(res["rounds"], 1)
        self.assertEqual(config.get("review.trusted"), ["bot-reviewer"])
        stored = config.get("review.routing.low")
        self.assertEqual(stored["rounds"], 1)
        self.assertTrue(stored["lenses"]["simplify"]["on"])
        self.assertFalse(stored["lenses"]["adversarial"]["on"])
        self.assertEqual(stored["lenses"]["spec"]["model"], "sonnet")

        low_plan = review.plan("acme/docs#88", pr_data=_pr(88, labels=["risk:low"], files=["docs/api.md"]))
        self.assertEqual(low_plan["effective_tier"], "low")
        self.assertEqual(low_plan["rounds"], 1)
        self.assertEqual([(s["lens"], s["model"]) for s in low_plan["lenses"]], [("simplify", "haiku"), ("spec", "sonnet")])

    def test_money_lock_cannot_be_lowered_in_table_or_by_override(self):
        # Routing table refuses disabling lenses or rounds < 2 on money
        with self.assertRaises(store.FactoryError):
            review.routing_set("money", lenses="simplify,adversarial,spec")
        with self.assertRaises(store.FactoryError):
            review.routing_set("money", rounds=1)

        # Model changes and rounds >= 2 are allowed on money
        updated = review.routing_set("money", rounds=2, models=["security=sonnet"])
        self.assertEqual(updated["rounds"], 2)
        self.assertEqual(updated["lenses"]["security"]["model"], "sonnet")

        # Even if config.json is hand-edited to weaken money, routing_table clamps it back
        config.set_value(
            "review.routing.money",
            json.dumps({"rounds": 1, "lenses": {"security": {"on": False, "model": "opus"}}}),
            as_json=True,
        )
        t = review.routing_table()
        self.assertEqual(t["money"]["rounds"], 2)
        self.assertTrue(all(t["money"]["lenses"][l]["on"] for l in review.PLAN_LENSES))

        # A PR labelled risk:low that touches a money path is still money-locked
        money_pr = _pr(142, labels=["risk:low"], files=["payouts/retry.py", "stripe_events.py"])
        p = review.plan("acme/billing#142", pr_data=money_pr)
        self.assertTrue(p["money_locked"])
        self.assertEqual(p["effective_tier"], "money")
        self.assertEqual(p["rounds"], 2)
        self.assertEqual([s["lens"] for s in p["lenses"]], list(review.PLAN_LENSES))
        self.assertTrue(any("money path: payouts/retry.py" in w for w in p["why"]))

        # Per-PR override to low cannot lower the money lock
        review.override("acme/billing#142", tier="low", why="just a comment")
        p_after = review.plan("acme/billing#142", pr_data=money_pr)
        self.assertTrue(p_after["money_locked"])
        self.assertEqual(p_after["effective_tier"], "money")
        self.assertFalse(p_after["overridden"])
        self.assertTrue(p_after["override_blocked"])
        self.assertEqual([s["lens"] for s in p_after["lenses"]], list(review.PLAN_LENSES))
        self.assertGreaterEqual(p_after["rounds"], 2)
        self.assertTrue(any("blocked by money lock" in w for w in p_after["why"]))

        # Money label without money file paths also triggers money lock
        lbl_pr = _pr(143, labels=["needs-human:money"], files=["README.md"])
        p_lbl = review.plan("acme/billing#143", pr_data=lbl_pr)
        self.assertTrue(p_lbl["money_locked"])
        self.assertEqual(p_lbl["effective_tier"], "money")

    def test_unknown_risk_uses_high_plan(self):
        review.routing_set(
            "high",
            lenses="simplify,adversarial,security,spec",
            rounds=4,
            models=["adversarial=opus", "security=gpt-5"],
        )
        untriaged = _pr(51, body="Add CSV export filter for archived tenants", files=["exports/tenants.ts"])
        p = review.plan("example/admin#51", pr_data=untriaged)
        self.assertEqual(p["triage_risk"], "unknown")
        self.assertTrue(p["unknown_fallback"])
        self.assertEqual(p["effective_tier"], "high")
        self.assertEqual(p["rounds"], 4)
        self.assertEqual([s["lens"] for s in p["lenses"]], ["simplify", "adversarial", "spec", "security"])
        self.assertIn("unknown risk: high plan", p["why"])
        self.assertIn("unknown risk: high plan", review.format_plan(p))

    def test_triage_brief_closing_issue_and_why_signals(self):
        pr_with_mig = _pr(
            209,
            body="Closes #19\nRotate signing keys",
            files=["tokens/jwks.ts", "migrations/0041_key_ring.sql"],
        )
        issue = {
            "body": "### BRIEF.md\nKind: fix\nArea: auth\nLevel: L1\n",
            "labels": [],
            "comments": [],
        }
        with mock.patch.object(sources, "gh_json", side_effect=[pr_with_mig, issue]):
            p = review.plan("acme/auth#209")
        self.assertEqual(p["triage_risk"], "high")
        self.assertEqual(p["effective_tier"], "high")
        self.assertFalse(p["money_locked"])
        self.assertTrue(any("migration: migrations/0041_key_ring.sql" in w for w in p["why"]))
        self.assertTrue(any("auth: tokens/jwks.ts" in w for w in p["why"]))
        self.assertTrue(any("triage Area: auth" in w for w in p["why"]))

        # Docs brief maps to low
        docs_pr = _pr(12, body="Kind: docs\nArea: none\nLevel: L2\n", files=["docs/README.md"])
        p_docs = review.plan("example/docs#12", pr_data=docs_pr)
        self.assertEqual(p_docs["triage_risk"], "low")

    def test_override_and_off(self):
        review.routing_set("low", lenses="simplify,spec", rounds=1)
        review.routing_set("high", lenses="simplify,adversarial,coupling,spec,security", rounds=3)
        pr = _pr(314, labels=["risk:high"], files=["ui/shipping.tsx"])

        p0 = review.plan("acme/web#314", pr_data=pr)
        self.assertEqual(p0["effective_tier"], "high")
        self.assertEqual(p0["rounds"], 3)

        review.override("acme/web#314", tier="low", why="UI label tweak only")
        p1 = review.plan("acme/web#314", pr_data=pr)
        self.assertTrue(p1["overridden"])
        self.assertEqual(p1["effective_tier"], "low")
        self.assertEqual(p1["rounds"], 1)
        self.assertEqual([s["lens"] for s in p1["lenses"]], ["simplify", "spec"])
        self.assertTrue(any("override: low (UI label tweak only)" in w for w in p1["why"]))

        # Escalating a non-money PR to money locks all lenses
        review.override("acme/web#314", tier="money", why="touches checkout totals indirectly")
        p2 = review.plan("acme/web#314", pr_data=pr)
        self.assertTrue(p2["overridden"])
        self.assertEqual(p2["effective_tier"], "money")

        # --off clears the override
        cleared = review.override("acme/web#314", off=True)
        self.assertTrue(cleared["removed"])
        p3 = review.plan("acme/web#314", pr_data=pr)
        self.assertFalse(p3["overridden"])
        self.assertEqual(p3["effective_tier"], "high")
        self.assertEqual(p3["rounds"], 3)

    def test_quota_fallback_and_effort_independence(self):
        cache_dir = os.path.join(self.tmp.name, "t3caches")
        os.makedirs(cache_dir, exist_ok=True)
        now_iso = store.iso(datetime.now(timezone.utc))
        reset_iso = store.iso(datetime.now(timezone.utc) + timedelta(hours=2))
        acct1 = {
            "instanceId": "acct-1",
            "displayName": "Account 1",
            "driver": "antigravity",
            "usageLimits": {
                "checkedAt": now_iso,
                "windows": [{"label": "Claude / GPT", "usedPercent": 100, "resetsAt": reset_iso}],
            },
        }
        acct2 = {
            "instanceId": "acct-2",
            "displayName": "Account 2",
            "driver": "antigravity",
            "usageLimits": {
                "checkedAt": now_iso,
                "windows": [{"label": "Claude / GPT", "usedPercent": 20, "resetsAt": reset_iso}],
            },
        }
        with open(os.path.join(cache_dir, "acct-1.json"), "w", encoding="utf-8") as f:
            json.dump(acct1, f)
        with open(os.path.join(cache_dir, "acct-2.json"), "w", encoding="utf-8") as f:
            json.dump(acct2, f)

        # Effort dial set to level 1 must not override risk routing
        effort.set_level("acme-app", 1)

        with mock.patch.dict(os.environ, {"FACTORY_T3_CACHE_DIR": cache_dir}):
            p = review.plan("acme/app#9", pr_data=_pr(9, labels=["risk:high"], files=["src/api.py"]))
        self.assertTrue(p["effort_ignored"])
        self.assertEqual(p["rounds"], 3)
        for step in p["lenses"]:
            self.assertEqual(step["account"], "acct-2")

    def test_review_loop_reads_plan_and_reviews_jsonl(self):
        review.routing_set("low", lenses="simplify,spec", rounds=1)
        pr_low = _pr(77, labels=["risk:low"], files=["docs/guide.md"])

        st0 = review.plan_status("acme/docs#77", VALID_SHA, pr_data=pr_low)
        self.assertEqual(st0["required_lenses"], ["spec"])
        self.assertEqual(st0["missing_lenses"], ["spec"])
        self.assertFalse(st0["clean"])

        # Record clean spec review (the only reviewer lens required by low plan)
        rfile = os.path.join(self.tmp.name, "clean.json")
        with open(rfile, "w", encoding="utf-8") as f:
            json.dump({"verdict": "clean", "findings": [], "rules_wanted": []}, f)
        review.record("acme/docs#77", VALID_SHA, "spec", "opus", rfile)

        st1 = review.plan_status("acme/docs#77", VALID_SHA, pr_data=pr_low)
        self.assertEqual(st1["missing_lenses"], [])
        self.assertEqual(st1["dirty_lenses"], [])
        self.assertTrue(st1["clean"])

        # feature._review_brief embeds the resolved plan when PR data is readable
        rec = {"id": "f1", "idea": "Add routing", "repo": "acme/docs", "project": "p1", "product": "prod", "pr": 77}
        with mock.patch.object(feature, "_gh", return_value=json.dumps(pr_low)):
            brief = feature._review_brief(rec)
        self.assertIn("Review plan (low, max 1 rounds", brief)
        self.assertIn("spec (opus)", brief)

        # Graceful fallback if gh fails when building feature brief
        with mock.patch.object(feature, "_gh", side_effect=RuntimeError("gh down")):
            fallback_brief = feature._review_brief(rec)
        self.assertIn("factory review plan acme/docs#77", fallback_brief)

    def test_cli_routing_plan_and_override(self):
        # routing list
        code, out, err = cli_run("review", "routing", "--json")
        self.assertEqual(code, 0, err)
        table = json.loads(out)
        self.assertEqual(table["low"]["rounds"], 3)

        code, out, err = cli_run("review", "routing")
        self.assertEqual(code, 0, err)
        self.assertIn("money", out)
        self.assertIn("locked, min 2", out)

        # routing set
        code, out, err = cli_run(
            "review", "routing", "set", "low",
            "--lenses", "simplify,spec", "--rounds", "1", "--model", "spec=haiku",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("ok: review routing low updated", out)

        # routing set money refuses lowering rounds or lenses
        code, out, err = cli_run("review", "routing", "set", "money", "--rounds", "1")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("money tier is locked", err)

        code, out, err = cli_run("review", "routing", "set", "money", "--lenses", "simplify,spec")
        self.assertNotEqual(code, 0)
        self.assertIn("money tier is locked", err)

        # plan CLI (unknown risk -> high plan)
        untriaged = _pr(51, files=["exports/tenants.ts"])
        with mock.patch.object(sources, "gh_json", return_value=untriaged):
            code, out, err = cli_run("review", "plan", "example/admin#51")
        self.assertEqual(code, 0, err)
        self.assertIn("unknown risk: high plan", out)
        self.assertIn("rounds: 3", out)

        # override CLI & --off
        code, out, err = cli_run("review", "override", "example/admin#51", "--tier", "low", "--why", "copy only")
        self.assertEqual(code, 0, err)
        self.assertIn("-> low (copy only)", out)

        with mock.patch.object(sources, "gh_json", return_value=untriaged):
            code, out, err = cli_run("review", "plan", "example/admin#51", "--json")
        self.assertEqual(code, 0, err)
        p_json = json.loads(out)
        self.assertEqual(p_json["effective_tier"], "low")
        self.assertEqual(p_json["rounds"], 1)

        code, out, err = cli_run("review", "override", "example/admin#51", "--off")
        self.assertEqual(code, 0, err)
        self.assertIn("cleared", out)

        # invalid override calls fail on one line
        for bad in (
            ("review", "override", "example/admin#51"),
            ("review", "override", "example/admin#51", "--tier", "low"),
            ("review", "override", "example/admin#51", "--tier", "low", "--why", "   "),
            ("review", "override", "example/admin#51", "--off", "--tier", "low"),
        ):
            code, out, err = cli_run(*bad)
            self.assertNotEqual(code, 0)
            self.assertEqual(out, "")
            self.assertEqual(len(err.strip().splitlines()), 1, err)


if __name__ == "__main__":
    unittest.main()
