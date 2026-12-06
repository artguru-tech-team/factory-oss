import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, effort, feature, fixlane, merges, quota, relay, release, review, sources, store, t3, tokens
from tests import datasource_env
from tests.test_fixlane import NOW, FixLaneTestBase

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
        "baseRefName": "main",
        "isCrossRepository": False,
        "labels": [{"name": l} for l in (labels or [])],
        "files": [{"path": f} for f in (files or [])],
        "comments": [{"body": c} for c in (comments or [])],
    }


def _brief(text, author="MEMBER"):
    return {"body": f"### BRIEF.md\n{text}", "authorAssociation": author}


def _linked(*numbers):
    nodes = [{"number": n, "repository": {"nameWithOwner": "acme/app"}} for n in numbers]
    refs = {"totalCount": len(nodes), "nodes": nodes}
    return {"data": {"repository": {"pullRequest": {"closingIssuesReferences": refs}}}}


def _gh(pr, *issues, linked=()):
    """A gh_json stand-in: the PR view, its REST file list in pages of 100, its linked issues, then
    the issue views in call order."""
    queue = list(issues)

    def call(*args):
        if args[:2] == ("api", "graphql"):
            return _linked(*linked)
        if args[0] == "api":
            page = int(args[1].rsplit("=", 1)[1])
            return [{"filename": f["path"]} for f in pr["files"]][(page - 1) * 100:page * 100]
        return dict(pr) if args[0] == "pr" else queue.pop(0)

    return call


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
        with mock.patch.object(sources, "gh_json", side_effect=_gh(pr_with_mig, issue)):
            p = review.plan("acme/auth#209")
        self.assertEqual(p["triage_risk"], "high")
        self.assertEqual(p["effective_tier"], "high")
        self.assertFalse(p["money_locked"])
        self.assertTrue(any("migration: migrations/0041_key_ring.sql" in w for w in p["why"]))
        self.assertTrue(any("auth: tokens/jwks.ts" in w for w in p["why"]))
        self.assertTrue(any("triage Area: auth" in w for w in p["why"]))

        # a team member's docs brief maps to low
        docs_pr = _pr(12, files=["docs/README.md"])
        docs_pr["comments"] = [_brief("Kind: docs\nArea: none\nLevel: L2\n")]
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
        self.assertEqual(p["rounds"], 3)
        for step in p["lenses"]:
            self.assertEqual(step["account"], "acct-2")

    def test_review_brief_embeds_the_plan(self):
        review.routing_set("low", lenses="simplify,spec", rounds=1)
        pr_low = _pr(77, labels=["risk:low"], files=["docs/guide.md"])
        rec = {"id": "f1", "idea": "Add routing", "repo": "acme/docs", "project": "p1", "product": "prod", "pr": 77}
        gh = _gh(pr_low)
        with mock.patch.object(feature, "_gh", side_effect=lambda *a: json.dumps(gh(*a))):
            brief = feature._review_brief(rec)
        self.assertIn("Review plan (low, max 1 rounds", brief)
        self.assertIn("spec (opus)", brief)

        # A broken routing table still yields a brief, and it asks for the full loop
        config.set_value("review.routing.low", '{"rounds": 9}', as_json=True)
        with mock.patch.object(feature, "_gh", return_value=json.dumps(pr_low)):
            brief = feature._review_brief(rec)
        self.assertIn("run the full loop", brief)
        for lens in review.PLAN_LENSES:
            self.assertIn(lens, brief)

    def assert_full_loop(self, p):
        self.assertTrue(p["money_locked"], p["why"])
        self.assertEqual(p["effective_tier"], "money")
        self.assertEqual([s["lens"] for s in p["lenses"]], list(review.PLAN_LENSES))
        self.assertGreaterEqual(p["rounds"], 2)

    def test_closing_issue_money_signal_beats_low_label_and_fixlane_record(self):
        # a fix lane record for the same PR holds no labels or body, and must not hide the issue
        store.write("fixlane.json", {"tasks": {"t": {"github": "acme/app", "pr": 5, "number": 9}}})
        pr = _pr(5, body="Closes #9", labels=["risk:low"], files=["src/a.py"])
        for issue in (
            {"labels": [{"name": "needs-human:money"}], "body": "", "comments": []},
            {"labels": [], "body": "Area: money", "comments": []},
            {"labels": [], "body": "", "comments": [{"body": "Area: auth/money.\nArea: none"}]},
        ):
            with mock.patch.object(sources, "gh_json", return_value=issue):
                self.assert_full_loop(review.plan("acme/app#5", pr_data=pr))

        # every closing reference is read, in each form GitHub accepts
        body = "Fixes #1, closes: other/repo#2 and resolves https://github.com/acme/app/issues/3"
        clean = {"labels": [], "body": "", "comments": []}
        money = {"labels": [{"name": "needs-human:money"}], "body": "", "comments": []}
        with mock.patch.object(sources, "gh_json", side_effect=[clean, clean, money]) as gh:
            self.assert_full_loop(review.plan("acme/app#5", pr_data=_pr(5, body=body)))
        self.assertEqual([(c.args[2], c.args[4]) for c in gh.call_args_list],
                         [("1", "acme/app"), ("2", "other/repo"), ("3", "acme/app")])

        # a file list gh cut short cannot be checked for money paths
        cut = dict(_pr(6, labels=["risk:low"], files=["a.py"]), changedFiles=101)
        self.assert_full_loop(review.plan("acme/app#6", pr_data=cut))

    def test_unreadable_fixlane_rules_lock_the_pr(self):
        pr = _pr(8, labels=["risk:low"], files=["treasury/move.py"])
        self.assertFalse(review.plan("acme/app#8", pr_data=pr)["money_locked"])  # unset: no custom globs

        rules = os.path.join(self.tmp.name, "rules.json")
        config.set_value("fixlane.rules", rules)
        for content in (None, "{broken", '{"repos": []}',
                        '{"repos": {"app": {"human": {"money": "treasury/*"}}}}'):
            if content is not None:
                with open(rules, "w", encoding="utf-8") as f:
                    f.write(content)
            p = review.plan("acme/app#8", pr_data=pr)
            self.assert_full_loop(p)
            self.assertIn("fixlane.rules unreadable: full loop", p["why"])

        with open(rules, "w", encoding="utf-8") as f:
            json.dump({"repos": {"app": {"github": "acme/app", "human": {"money": ["Treasury/*"]}}}}, f)
        p = review.plan("acme/app#8", pr_data=pr)
        self.assert_full_loop(p)
        self.assertIn("money path: treasury/move.py", p["why"])

    def test_gh_unreachable_prints_and_briefs_the_money_plan(self):
        review.override("acme/app#4", tier="low", why="tiny")
        down = store.FactoryError("gh pr view failed: no network")
        with mock.patch.object(sources, "gh_json", side_effect=down):
            code, out, err = cli_run("review", "plan", "acme/app#4")
            self.assert_full_loop(review.plan("acme/app#4"))
        self.assertEqual(code, 0, err)
        self.assertIn("gh unreachable: gh pr view failed: no network", out)
        self.assertIn("effective: money", out)

        rec = {"id": "f1", "idea": "x", "repo": "acme/app", "project": "p1", "product": "prod", "pr": 4}
        with mock.patch.object(feature, "_gh", side_effect=RuntimeError("gh down")):
            brief = feature._review_brief(rec)
        self.assertIn("MONEY LOCKED", brief)
        self.assertIn("gh unreachable: gh down", brief)
        self.assertIn("factory review plan acme/app#4` once gh answers", brief)

        # the PR reads but its closing issue does not: same lock
        pr = _pr(4, body="Closes #2", labels=["risk:low"], files=["a.py"])
        with mock.patch.object(sources, "gh_json", side_effect=[pr, [{"filename": "a.py"}], _linked(), down]):
            p = review.plan("acme/app#4")
        self.assert_full_loop(p)
        self.assertEqual(p["sha"], VALID_SHA)

    def test_reuses_release_globs_and_private_quota_routes(self):
        with mock.patch.object(release, "MONEY_GLOBS", ("**/treasury*",)):
            self.assert_full_loop(review.plan("acme/app#1", pr_data=_pr(1, files=["Treasury.py"])))
        for model in tokens.MODEL_PRICES:
            review.routing_set("low", models=[f"spec={model}"])

        def route(family, rid):
            return {"id": rid, "family": family, "label": rid, "left": 50.0, "status": "ok"}

        picks = [route("gemini", "g"), route("claude-gpt", "c"), route("claude", "plan")]
        seen = []

        def board_(now=None, needs_claude=False, private=False):
            seen.append(private)
            rows = picks[1:] if needs_claude else picks
            return {"route": {"pick": rows[0], "later": rows[1:]}}

        review.routing_set("high", lenses="simplify,spec,coupling",
                           models=["simplify=gemini-4-argon", "spec=gpt-5", "coupling=opus"])
        with mock.patch.object(quota, "board", side_effect=board_):
            p = review.plan("acme/app#2", pr_data=_pr(2, labels=["risk:high"]))
        self.assertEqual({s["lens"]: s["account"] for s in p["lenses"]},
                         {"simplify": "g", "spec": "c", "coupling": "c"})
        self.assertEqual(set(seen), {True})
        # with no meter data only the free route is open: private code never takes it
        p = review.plan("acme/app#2", pr_data=_pr(2, labels=["risk:high"]))
        self.assertEqual([s["account"] for s in p["lenses"]], [None, None, None])

    def test_overrides_live_in_config(self):
        review.override("Acme/App.js#3", tier="low", why="copy")
        self.assertEqual(config.get("review.overrides")["acme/app.js#3"]["tier"], "low")
        self.assertFalse(os.path.exists(store.path("review-overrides.json")))
        self.assertTrue(review.plan("acme/app.js#3", pr_data=_pr(3))["overridden"])
        self.assertTrue(review.override("acme/app.js#3", off=True)["removed"])
        self.assertEqual(config.get("review.overrides"), {})

    def test_routing_set_is_one_locked_write_with_bounded_rounds_and_known_models(self):
        real, depth, entries = store.lock, [0], []

        @contextlib.contextmanager
        def lock():
            self.assertEqual(depth[0], 0, "store.lock is not reentrant")
            entries.append(1)
            depth[0] += 1
            try:
                with real():
                    yield
            finally:
                depth[0] -= 1

        with mock.patch.object(store, "lock", lock):
            review.routing_set("low", rounds=4)
        self.assertEqual(len(entries), 1)
        for rounds in (0, 5):
            with self.assertRaisesRegex(store.FactoryError, "from 1 to 4"):
                review.routing_set("low", rounds=rounds)
        for model in ("sonet", "opencode/glm-5.3"):
            with self.assertRaisesRegex(store.FactoryError, "unknown model"):
                review.routing_set("low", models=[f"spec={model}"])
        with self.assertRaisesRegex(store.FactoryError, "unknown model"):
            review.routing_set("low", models=["coupling=opencode-go/deepseek-v4-pro"])
        with self.assertRaisesRegex(store.FactoryError, "unknown lens"):
            review.routing_update("low", picked={"nope": "banana"})
        with self.assertRaisesRegex(store.FactoryError, "lenses: choose at least one"):
            review.routing_update("low", enabled=set(), picked={"spec": "banana"})
        self.assertEqual(config.get("review.routing.low")["rounds"], 4)

    def test_migration_or_auth_path_needs_at_least_high(self):
        for path in ("db/migrations/1.sql", "src/auth/login.py"):
            for labels in ([], ["risk:low"], ["risk:medium"]):
                p = review.plan("acme/app#7", pr_data=_pr(7, labels=labels, files=[path]))
                self.assertEqual(p["effective_tier"], "high", (path, labels))
        review.override("acme/app#7", tier="low", why="small")
        p = review.plan("acme/app#7", pr_data=_pr(7, files=["src/auth/login.py"]))
        self.assertEqual(p["effective_tier"], "high")
        self.assertTrue(p["override_blocked"])
        # a Risk: line is not a brief field
        p = review.plan("acme/app#9", pr_data=_pr(9, body="Risk: low"))
        self.assertEqual(p["triage_risk"], "unknown")

    def test_migration_or_auth_path_keeps_the_security_lens(self):
        for path in ("db/migrations/1.sql", "src/auth/login.py"):
            p = review.plan("acme/app#7", pr_data=_pr(7, labels=["risk:low"], files=[path]))
            self.assertIn("security", [s["lens"] for s in p["lenses"]], path)
        p = review.plan("acme/app#7", pr_data=_pr(7, labels=["risk:low"], files=["docs/a.md"]))
        self.assertNotIn("security", [s["lens"] for s in p["lenses"]])

    def test_closing_issue_reads_are_capped(self):
        body = " ".join(f"fixes #{n}" for n in range(1, 5001))
        calls = []

        def gh(*args):
            calls.append(args)
            if args[:2] == ("api", "graphql"):
                return _linked()
            if args[0] == "api":
                return []
            if args[0] == "pr":
                return dict(_pr(3, body=body))
            return {"labels": [], "body": "", "comments": []}

        with mock.patch.object(sources, "gh_json", side_effect=gh):
            p = review.plan("acme/app#3")
        self.assertEqual(sum(1 for c in calls if c[0] == "issue"), 20)
        self.assertIn("5000 closing issues, first 20 read: full loop", p["why"])
        self.assert_full_loop(p)

    def test_field_regex_is_linear_and_long_text_raises(self):
        start = time.monotonic()
        signals = review._brief_signals("Kind: a" + " " * 65000 + "b")
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(signals[0][0], "high")  # over the cap: the rest is unread
        self.assertEqual(review._brief_signals("Area: docs  \r\nKind: docs"),
                         [("low", "triage Area: docs"), ("low", "triage Kind: docs")])

    def test_free_text_only_raises_the_risk(self):
        def tier(pr, *issues):
            with mock.patch.object(sources, "gh_json", side_effect=_gh(pr, *issues)):
                return review.plan("acme/app#3")["effective_tier"]

        docs = "Kind: docs\nArea: docs"
        self.assertEqual(tier(_pr(3, body=docs, comments=[docs])), "high")
        outsider = dict(_pr(3), comments=[_brief(docs, author="NONE")])
        self.assertEqual(tier(outsider), "high")
        self.assertEqual(tier(_pr(3, labels=["risk:low"], comments=["Area: money"])), "money")
        self.assertEqual(tier(_pr(3, labels=["risk:low"], comments=["Area: auth"])), "high")
        self.assertEqual(tier(_pr(3, labels=["risk:low"], comments=[docs])), "low")

        # a linked issue lowers only from this repo, on a PR that is not from a fork
        low = {"labels": [{"name": "risk:low"}], "body": "", "comments": [_brief(docs)]}
        self.assertEqual(tier(_pr(3, body="Closes #1"), low), "low")
        self.assertEqual(tier(_pr(3, body="Closes other/repo#1"), low), "high")
        self.assertEqual(tier(dict(_pr(3, body="Closes #1"), isCrossRepository=True), low), "high")
        # an issue body is anyone's text
        self.assertEqual(tier(_pr(3, body="Closes #1"), {"labels": [], "body": docs, "comments": []}), "high")

    def test_sidebar_linked_issue_is_read_and_only_raises(self):
        for label, tier in (("needs-human:money", "money"), ("risk:low", "high")):
            issue = {"labels": [{"name": label}], "body": "", "comments": []}
            with mock.patch.object(sources, "gh_json", side_effect=_gh(_pr(3), issue, linked=[7])):
                self.assertEqual(review.plan("acme/app#3")["effective_tier"], tier)

    def test_renamed_file_is_checked_by_its_old_path(self):
        pr = dict(_pr(3, labels=["risk:low"]), changedFiles=1,
                  files=[{"filename": "lib/util.py", "previous_filename": "payouts/send.py"}])
        view = {k: v for k, v in pr.items() if k != "files"}
        with mock.patch.object(sources, "gh_json", side_effect=[view, pr["files"], _linked()]):
            p = review.plan("acme/app#3")
        self.assert_full_loop(p)
        self.assertIn("money path: payouts/send.py", p["why"])
        self.assertFalse(any("incomplete" in w for w in p["why"]))

    def test_file_list_is_read_past_100(self):
        paths = [f"docs/{i}.md" for i in range(150)] + ["payouts/send.py"]
        pr = dict(_pr(3, labels=["risk:low"], files=paths), changedFiles=151)
        with mock.patch.object(sources, "gh_json", side_effect=_gh(pr)):
            p = review.plan("acme/app#3")
        self.assertIn("money path: payouts/send.py", p["why"])
        self.assertFalse(any("incomplete" in w for w in p["why"]))

    def test_non_mainline_base_needs_at_least_high(self):
        pr = dict(_pr(3, labels=["risk:low"]), baseRefName="feat/stack")
        p = review.plan("acme/app#3", pr_data=pr)
        self.assertEqual(p["effective_tier"], "high")
        self.assertIn("base branch feat/stack: raised to high", p["why"])

    def test_retargeted_pr_refuses_merge_until_re_reviewed(self):
        # 1. merge-gate hook refuses a PR whose factory/review status recorded a different base
        hook_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "merge_gate.py")
        spec = importlib.util.spec_from_file_location("merge_gate_followup", hook_path)
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)

        pr_view = mock.Mock(
            returncode=0,
            stdout=json.dumps({
                "headRefOid": VALID_SHA,
                "url": "https://github.com/acme/app/pull/12",
                "baseRefName": "main",
            }),
            stderr="",
        )
        stale_status = mock.Mock(
            returncode=0,
            stdout=json.dumps([{
                "context": "factory/review",
                "state": "success",
                "creator": {"login": "alice"},
                "description": "base:feat/stack; review loop clean after 1 round",
            }]),
            stderr="",
        )
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(hook.subprocess, "run", side_effect=[pr_view, stale_status]):
            stdin = io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}}))
            stdout = io.StringIO()
            with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout), self.assertRaises(SystemExit):
                hook.main()
        decision = json.loads(stdout.getvalue())["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("re-run the review", decision["permissionDecisionReason"].lower())

        fresh_status = mock.Mock(
            returncode=0,
            stdout=json.dumps([{
                "context": "factory/review",
                "state": "success",
                "creator": {"login": "alice"},
                "description": "base:main; review loop clean after 1 round",
            }]),
            stderr="",
        )
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(hook.subprocess, "run", side_effect=[pr_view, fresh_status]):
            stdin = io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}}))
            stdout = io.StringIO()
            with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout), self.assertRaises(SystemExit):
                hook.main()
        self.assertEqual(stdout.getvalue(), "")

        # 2. merges gate refuses too until re-reviewed against the current base
        def _status_node(desc):
            return {
                "number": 12,
                "title": "fix: stacked PR",
                "state": "OPEN",
                "isDraft": False,
                "baseRefName": "main",
                "headRefName": "feat/leaf",
                "headRefOid": VALID_SHA,
                "labels": {"nodes": []},
                "commits": {"nodes": [{"commit": {
                    "oid": VALID_SHA,
                    "statusCheckRollup": {
                        "state": "SUCCESS",
                        "contexts": {"nodes": [{
                            "__typename": "StatusContext",
                            "context": "factory/review",
                            "state": "SUCCESS",
                            "description": desc,
                            "creator": {"login": "alice"},
                        }]},
                    },
                }}]},
            }

        ok, why = merges._check(merges._parse_pr(_status_node("base:feat/stack; clean: 0 nits")), False, "main", "acme/app")
        self.assertFalse(ok)
        self.assertIn("re-run the review", why.lower())
        ok, why = merges._check(merges._parse_pr(_status_node("base:main; clean: 0 nits")), False, "main", "acme/app")
        self.assertTrue(ok, why)

        # 3. CI review workflow passes BASE_REF and records base:<ref> in the status description
        wf_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "review.yml")
        with open(wf_path, encoding="utf-8") as f:
            wf_text = f.read()
        self.assertIn("BASE_REF: ${{ github.event.pull_request.base.ref }}", wf_text)
        self.assertIn("base:{base_ref}", wf_text)

    def test_stacked_pr_reads_whole_stack_diff(self):
        pr = dict(_pr(10, labels=["risk:low"], files=["docs/readme.md"]), baseRefName="feat/stack", changedFiles=1)
        calls = []

        def gh(*args):
            calls.append(args)
            if args[:2] == ("api", "graphql"):
                return {
                    "data": {
                        "repository": {
                            "defaultBranchRef": {"name": "main"},
                            "pullRequest": {
                                "closingIssuesReferences": {"totalCount": 0, "nodes": []},
                                "commits": {"totalCount": 0, "nodes": []},
                            },
                        }
                    }
                }
            if args[0] == "api" and "/compare/" in args[1]:
                self.assertEqual(args[1], f"repos/acme/app/compare/main...{VALID_SHA}")
                return {"files": [{"filename": "docs/readme.md"}, {"filename": "payouts/send.py"}]}
            if args[0] == "api":
                return [{"filename": "docs/readme.md"}]
            return dict(pr)

        with mock.patch.object(sources, "gh_json", side_effect=gh):
            p = review.plan("acme/app#10")
        self.assert_full_loop(p)
        self.assertIn("money path: payouts/send.py", p["why"])
        self.assertEqual(sum(1 for c in calls if c[0] == "api" and "/compare/" in c[1]), 1)

        # Truncated compare (300 files) locks safely to money
        def gh_truncated(*args):
            if args[0] == "api" and "/compare/" in args[1]:
                return {"files": [{"filename": f"src/{i}.py"} for i in range(300)]}
            return gh(*args)

        with mock.patch.object(sources, "gh_json", side_effect=gh_truncated):
            p_trunc = review.plan("acme/app#10")
        self.assert_full_loop(p_trunc)
        self.assertIn("stack file list truncated at 300: full loop", p_trunc["why"])

        # Targeting the repo's custom default branch does not run compare or raise to high
        trunk_pr = dict(_pr(10, labels=["risk:low"], files=["docs/readme.md"]), baseRefName="trunk", changedFiles=1)
        trunk_calls = []

        def gh_trunk(*args):
            trunk_calls.append(args)
            if args[:2] == ("api", "graphql"):
                return {
                    "data": {
                        "repository": {
                            "defaultBranchRef": {"name": "trunk"},
                            "pullRequest": {
                                "closingIssuesReferences": {"totalCount": 0, "nodes": []},
                                "commits": {"totalCount": 0, "nodes": []},
                            },
                        }
                    }
                }
            if args[0] == "api":
                return [{"filename": "docs/readme.md"}]
            return dict(trunk_pr)

        with mock.patch.object(sources, "gh_json", side_effect=gh_trunk):
            p_trunk = review.plan("acme/app#10")
        self.assertEqual(p_trunk["effective_tier"], "low")
        self.assertFalse(any(c[0] == "api" and "/compare/" in c[1] for c in trunk_calls))

    def test_closing_issue_in_commit_message_is_read(self):
        pr = _pr(11, body="", labels=["risk:low"], files=["src/a.py"])
        money_issue = {"labels": [{"name": "needs-human:money"}], "body": "", "comments": []}
        low_issue = {"labels": [{"name": "risk:low"}], "body": "", "comments": [_brief("Kind: docs\nArea: docs")]}

        def gh_commit(commit_msg, issue):
            def call(*args):
                if args[:2] == ("api", "graphql"):
                    return {
                        "data": {
                            "repository": {
                                "defaultBranchRef": {"name": "main"},
                                "pullRequest": {
                                    "closingIssuesReferences": {"totalCount": 0, "nodes": []},
                                    "commits": {"totalCount": 1, "nodes": [{"commit": {"message": commit_msg}}]},
                                },
                            }
                        }
                    }
                if args[0] == "api":
                    return [{"filename": "src/a.py"}]
                return dict(pr) if args[0] == "pr" else dict(issue)
            return call

        # "Closes #9" only in commit message locks PR to money
        with mock.patch.object(sources, "gh_json", side_effect=gh_commit("feat: add retry\n\nCloses #9", money_issue)):
            self.assert_full_loop(review.plan("acme/app#11"))

        # Same keyword & trust rules as the body: same-repo untriaged PR lowers via commit Closes #9,
        # while a fork PR's commit message cannot lower risk
        untriaged = _pr(11, body="", files=["src/a.py"])
        with mock.patch.object(sources, "gh_json", return_value=low_issue):
            p_same = review.plan("acme/app#11", pr_data=dict(untriaged, commits=[
                {"messageHeadline": "docs: clarify retry rule\n", "messageBody": ""},
                {"messageHeadline": "fix: wrap long commit headline that splits right at…",
                 "messageBody": "… Closes #9"},
            ]))
        self.assertEqual(p_same["effective_tier"], "low")

        with mock.patch.object(sources, "gh_json", return_value=low_issue):
            p_fork = review.plan("acme/app#11", pr_data=dict(
                untriaged, isCrossRepository=True, commits=[{"message": "Fixes #9"}]
            ))
        self.assertEqual(p_fork["effective_tier"], "high")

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
        with mock.patch.object(sources, "gh_json", side_effect=_gh(untriaged)):
            code, out, err = cli_run("review", "plan", "example/admin#51")
        self.assertEqual(code, 0, err)
        self.assertIn("unknown risk: high plan", out)
        self.assertIn("rounds: 3", out)

        # override CLI & --off
        code, out, err = cli_run("review", "override", "example/admin#51", "--tier", "low", "--why", "copy only")
        self.assertEqual(code, 0, err)
        self.assertIn("-> low (copy only)", out)

        with mock.patch.object(sources, "gh_json", side_effect=_gh(untriaged)):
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


class FixlaneDispatchTest(FixLaneTestBase):
    def test_review_request_carries_the_plan(self):
        store.write("fixlane.json", {"tasks": {"t1": {
            "id": "t1", "repo": "r", "github": "o/r", "number": 139, "state": "running", "labelled": True,
            "commented": True, "startedAt": "2026-11-04T10:00:00Z"}}})
        with open(os.path.join(self.spool_dir, "out", "push", "t1.json.result.json"), "w", encoding="utf-8") as f:
            json.dump({"pushed": True, "pr": 99, "head_sha": "sha_head_123"}, f)
        with mock.patch.object(sources, "gh_json", side_effect=_gh(_pr(99, files=["payouts/a.py"]))):
            fixlane.collect(now=NOW)
        text = relay.load_outbox()[0]["text"]
        self.assertIn("Review plan (money [MONEY LOCKED]", text)
        self.assertIn("factory review plan o/r#99", text)


class ReviewEstimateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_map = {"FACTORY_HOME": self.tmp.name, **datasource_env(self.tmp.name)}
        self.env = mock.patch.dict(os.environ, self.env_map)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _seed_sessions(self, sessions_spec, base_time=None):
        """Create a T3 sqlite DB and Claude usage scan cache from (tid, title, model, mins, out_tokens, status) rows."""
        est_cache = store.path(review.ESTIMATES_REL)
        if os.path.exists(est_cache):
            os.unlink(est_cache)
        db_path = self.env_map["FACTORY_T3_DB"]
        if os.path.exists(db_path):
            os.unlink(db_path)
        con = sqlite3.connect(db_path)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.execute("insert into projection_projects values (?,?,?)", ("p1", "/w/app", None))

        models, sess_list, rows_r = [], [], []
        model_idx, sess_idx = {}, {}
        t0 = base_time or (datetime.now(timezone.utc) - timedelta(days=5)).replace(microsecond=0)
        for i, (tid, title, model, mins, out_tokens, status) in enumerate(sessions_spec):
            start = t0 + timedelta(minutes=i * 30)
            end = start + timedelta(minutes=mins)
            sid = f"native-{tid}"
            con.execute(
                "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                (tid, "p1", title, store.iso(start), store.iso(end), None, None, "{}"),
            )
            con.execute(
                "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                (
                    tid,
                    f"run-{i}",
                    status,
                    store.iso(start),
                    store.iso(end) if status == "completed" else None,
                    json.dumps({"modelSelection": {"model": model}}),
                    "claudeAgent",
                ),
            )
            con.execute(
                "insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": sid}})),
            )
            if model not in model_idx:
                model_idx[model] = len(models)
                models.append(model)
            if sid not in sess_idx:
                sess_idx[sid] = len(sess_list)
                sess_list.append(sid)
            rows_r.append([
                int(end.timestamp() * 1000),
                model_idx[model],
                sess_idx[sid],
                0,
                0,
                0,
                out_tokens,
                0,
                f"k-{i}",
            ])
        con.commit()
        con.close()

        usage_path = self.env_map["FACTORY_USAGE_CACHE"]
        doc = {
            "version": 17,
            "models": models,
            "sessions": sess_list,
            "files": {"/x/review.jsonl": {"p": "claude", "r": rows_r}},
            "sources": {},
            "coveredSince": {},
        }
        with open(usage_path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def test_estimate_fallback_with_fewer_than_five_sessions(self):
        # 0 sessions -> documented defaults, basis="default"
        review.routing_set("low", lenses="simplify,spec", rounds=1, models=["simplify=haiku", "spec=sonnet"])
        low_plan = review.plan("acme/app#10", pr_data=_pr(10, labels=["risk:low"], files=["README.md"]), include_estimate=True)
        est = low_plan["estimate"]
        self.assertEqual(est, {"usd": 0.27, "minutes": 2.7, "basis": "default"})

        # 4 opus reviewer sessions + 6 sonnet builder sessions (builders ignored!) -> still < 5, falls back
        specs = [
            (f"rev-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", 5.0, 40_000, "completed")
            for i in range(4)
        ] + [
            (f"bld-{i}", f"Fix PR review comments {i}", "claude-sonnet-4-6", 9.0, 200_000, "completed")
            for i in range(6)
        ]
        self._seed_sessions(specs)
        med_plan = review.plan("acme/app#11", pr_data=_pr(11, labels=["risk:medium"]), include_estimate=True)
        self.assertEqual(med_plan["estimate"]["basis"], "default")
        self.assertEqual(med_plan["estimate"]["usd"], 5.44)
        self.assertEqual(med_plan["estimate"]["minutes"], 11.1)

    def test_estimate_with_enough_sessions_uses_medians_and_never_calls_network(self):
        # 5 simplifier sessions on sonnet (costs: $0.15, $0.30, $0.30, $0.60, $3.00 -> median $0.30;
        # durations: 1, 2, 2, 3, 10 -> median 2.0m)
        # claude-sonnet-4-6 output price is $15/M -> 20_000 output tokens = $0.30
        sonnet_outs = [10_000, 20_000, 20_000, 40_000, 200_000]
        sonnet_mins = [1.0, 2.0, 2.0, 3.0, 10.0]

        # 5 reviewer sessions on opus (costs: $0.50, $1.00, $1.00, $1.50, $5.00 -> median $1.00;
        # durations: 2, 4, 4, 6, 20 -> median 4.0m)
        # claude-opus-4-6 output price is $25/M -> 40_000 output tokens = $1.00
        opus_outs = [20_000, 40_000, 40_000, 60_000, 200_000]
        opus_mins = [2.0, 4.0, 4.0, 6.0, 20.0]

        specs = [
            (f"sm-{i}", f"Simplify pass PR {i}", "claude-sonnet-4-6", sonnet_mins[i], sonnet_outs[i], "completed")
            for i in range(5)
        ] + [
            (f"rv-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", opus_mins[i], opus_outs[i], "completed")
            for i in range(5)
        ] + [
            # Failed and builder sessions must be excluded from medians
            ("fail-rv", "Security audit PR 99", "claude-opus-4-6", 99.0, 9_000_000, "failed"),
            ("bld-1", "Fix PR review comments", "claude-opus-4-6", 88.0, 9_000_000, "completed"),
            ("unpriced", "Spec compliance check PR 88", "gemini-3.8-flash-high", 5.0, 50_000, "completed"),
        ]
        self._seed_sessions(specs)

        # Default uniform-like plan: simplify(sonnet) + 3 reviewer lenses(opus), 3 rounds
        # usd = 0.30 + 3 * (3 * 1.00) = 9.30; minutes = 2.0 + 3 * 4.0 = 14.0
        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("network must not be called")):
            est = review.estimate({
                "rounds": 3,
                "lenses": [
                    {"lens": "simplify", "model": "sonnet"},
                    {"lens": "adversarial", "model": "opus"},
                    {"lens": "coupling", "model": "opus"},
                    {"lens": "spec", "model": "opus"},
                ],
            })
        self.assertEqual(est, {"usd": 9.3, "minutes": 14.0, "basis": "measured"})

        # Mixed plan: sonnet (>=5) + haiku (<5) -> falls back to default for haiku and sets basis="default"
        review.routing_set("low", lenses="simplify,spec", rounds=1, models=["simplify=sonnet", "spec=haiku"])
        p_mixed = review.plan("acme/app#20", pr_data=_pr(20, labels=["risk:low"], files=["README.md"]), include_estimate=True)
        # simplify(sonnet measured 0.30 / 2.0m) + spec(haiku default 0.05 / 0.9m)
        self.assertEqual(p_mixed["estimate"], {"usd": 0.35, "minutes": 2.9, "basis": "default"})

    def test_money_plan_costs_more_than_low_and_cli_prints_baseline(self):
        # Out of the box, money locks all 8 lenses while low runs 4 lenses -> money costs more
        low_default = review.plan("acme/app#30", pr_data=_pr(30, labels=["risk:low"], files=["docs/a.md"]), include_estimate=True)
        money_default = review.plan("acme/app#31", pr_data=_pr(31, labels=["risk:low"], files=["billing/pay.py"]), include_estimate=True)
        self.assertGreater(money_default["estimate"]["usd"], low_default["estimate"]["usd"])

        # Customized low tier vs money tier
        review.routing_set("low", lenses="simplify,spec", rounds=1, models=["simplify=haiku", "spec=sonnet"])
        low_custom = review.plan("acme/app#32", pr_data=_pr(32, labels=["risk:low"], files=["docs/a.md"]), include_estimate=True)
        self.assertGreater(money_default["estimate"]["usd"], low_custom["estimate"]["usd"])

        # Uniform baseline structure
        base = review.uniform_baseline()
        self.assertEqual(base["rounds"], 3)
        self.assertEqual([s["lens"] for s in base["lenses"]], ["simplify", "adversarial", "coupling", "spec"])
        self.assertEqual(base["estimate"], {"usd": 5.44, "minutes": 11.1, "basis": "default"})

        # CLI: `factory review plan` prints the estimate
        with mock.patch.object(sources, "gh_json", side_effect=_gh(_pr(32, labels=["risk:low"], files=["docs/a.md"]))):
            code, out, err = cli_run("review", "plan", "acme/app#32")
        self.assertEqual(code, 0, err)
        self.assertIn("estimate: $0.27 (~2.7m, basis: default)", out)

        # CLI: `factory review routing` prints per-tier estimates and uniform baseline
        code, out, err = cli_run("review", "routing")
        self.assertEqual(code, 0, err)
        self.assertIn("$0.27 (~2.7m, default)", out)
        self.assertIn("$12.40 (~11.1m, default)", out)
        self.assertIn("uniform\trounds=3 (baseline)\test=$5.44 (~11.1m, default)", out)

        code, out, err = cli_run("review", "routing", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["low"]["estimate"], {"usd": 0.27, "minutes": 2.7, "basis": "default"})
        self.assertEqual(payload["uniform_baseline"]["estimate"], {"usd": 5.44, "minutes": 11.1, "basis": "default"})
        self.assertGreater(payload["money"]["estimate"]["usd"], payload["low"]["estimate"]["usd"])

    def test_plan_default_skips_estimate_and_brief_never_computes_it(self):
        pr = _pr(1, labels=["risk:low"], files=["README.md"])
        with mock.patch.object(review, "estimate", side_effect=AssertionError("must not estimate")), \
             mock.patch.object(tokens, "load_events", side_effect=AssertionError("must not load events")), \
             mock.patch.object(t3, "connect", side_effect=AssertionError("must not open t3")):
            p = review.plan("acme/app#1", pr_data=pr)
            self.assertNotIn("estimate", p)
            summary = review.plan_summary_for_brief("acme/app#1", gh_json=_gh(pr))
            self.assertIn("Review plan (low", summary)

    def test_estimate_bounds_30d_lookback_and_never_writes_tokens_cache(self):
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        old_t = now - timedelta(days=45)
        recent_t = now - timedelta(days=3)
        # Seed 5 recent sessions ($1.00 / 4m) and 6 old sessions ($99 / 99m)
        self._seed_sessions(
            [(f"old-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", 99.0, 3_960_000, "completed") for i in range(6)],
            base_time=old_t,
        )
        # Add 5 recent sessions directly into same DB and usage cache
        con = sqlite3.connect(self.env_map["FACTORY_T3_DB"])
        with open(self.env_map["FACTORY_USAGE_CACHE"], encoding="utf-8") as f:
            doc = json.load(f)
        m_idx = doc["models"].index("claude-opus-4-6")
        for i in range(5):
            tid = f"recent-{i}"
            sid = f"native-{tid}"
            start = recent_t + timedelta(minutes=i * 30)
            end = start + timedelta(minutes=4.0)
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        (tid, "p1", f"Adversarial review recent {i}", store.iso(start), store.iso(end), None, None, "{}"))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        (tid, f"run-rec-{i}", "completed", store.iso(start), store.iso(end),
                         json.dumps({"modelSelection": {"model": "claude-opus-4-6"}}), "claudeAgent"))
            con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                        (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": sid}})))
            doc["sessions"].append(sid)
            doc["files"]["/x/review.jsonl"]["r"].append([
                int(end.timestamp() * 1000), m_idx, len(doc["sessions"]) - 1, 0, 0, 0, 40_000, 0, f"k-rec-{i}"
            ])
        con.commit()
        con.close()
        with open(self.env_map["FACTORY_USAGE_CACHE"], "w", encoding="utf-8") as f:
            json.dump(doc, f)

        # Pre-populate tokens-cache.json with a sentinel and verify it is never modified
        sentinel = {"version": tokens.CACHE_VERSION, "antigravity": {}, "claude": {"since_sec": 999, "mtime": -1, "events": []}}
        store.write("tokens-cache.json", sentinel)
        before_bytes = open(store.path("tokens-cache.json"), "rb").read()

        with mock.patch.object(tokens, "load_events", wraps=tokens.load_events) as spy:
            est = review.estimate({"rounds": 1, "lenses": [{"lens": "adversarial", "model": "opus"}]}, now=now)
        self.assertGreaterEqual(spy.call_args[0][0], (now - timedelta(days=31)).timestamp())
        self.assertEqual(est, {"usd": 1.0, "minutes": 4.0, "basis": "measured"})
        self.assertEqual(open(store.path("tokens-cache.json"), "rb").read(), before_bytes)

    def test_estimate_caches_medians_by_mtime_and_throttles_to_hourly(self):
        t_base = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0)
        self._seed_sessions(
            [(f"rv-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", 4.0, 40_000, "completed") for i in range(5)],
            base_time=t_base,
        )
        # Cold run populates review-estimates.json
        data1, _ = review.routing_summary(now=t_base + timedelta(hours=10))
        self.assertTrue(os.path.exists(store.path(review.ESTIMATES_REL)))
        self.assertEqual(data1["medium"]["estimate"]["basis"], "default")  # simplify(sonnet) still default
        self.assertEqual(data1["uniform_baseline"]["estimate"]["usd"], 9.22)  # 0.22 + 3*3*1.00

        # Warm hit (mtimes unchanged, even 3 hours later): never opens T3 or tokens
        with mock.patch.object(t3, "connect", side_effect=AssertionError("warm cache should not hit T3")), \
             mock.patch.object(tokens, "load_events", side_effect=AssertionError("warm cache should not load events")):
            data2, _ = review.routing_summary(now=t_base + timedelta(hours=13))
        self.assertEqual(data2["uniform_baseline"]["estimate"], data1["uniform_baseline"]["estimate"])

        # Bump DB mtime within 1 hour of computed_at -> still throttled, no recompute
        db_p = self.env_map["FACTORY_T3_DB"]
        os.utime(db_p, (time.time() + 5, time.time() + 5))
        with mock.patch.object(t3, "connect", side_effect=AssertionError("hourly throttle should skip T3")):
            data3, _ = review.routing_summary(now=t_base + timedelta(hours=10, minutes=30))
        self.assertEqual(data3["uniform_baseline"]["estimate"], data1["uniform_baseline"]["estimate"])

        # After 1 hour with changed mtime -> recomputes
        with mock.patch.object(t3, "connect", wraps=t3.connect) as spy:
            review.routing_summary(now=t_base + timedelta(hours=11, minutes=5))
        self.assertEqual(spy.call_count, 1)

    def test_single_lens_attribution_excludes_multi_run_parents_failed_and_outside_window(self):
        t_base = (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0)
        specs = [
            (f"rv-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", 4.0, 40_000, "completed")
            for i in range(5)
        ] + [
            # Multi-run coordinator (gets 2nd completed run below) -> must be excluded
            ("coord", "Review gate PR 99", "claude-opus-4-6", 20.0, 500_000, "completed"),
            # Parent thread with a child thread -> parent must be excluded
            ("parent-rv", "Coupling review PR 77", "claude-opus-4-6", 50.0, 800_000, "completed"),
            # Thread with 1 completed + 1 interrupted run -> must be excluded
            ("half-fail", "Spec compliance PR 66", "claude-opus-4-6", 60.0, 900_000, "completed"),
        ]
        self._seed_sessions(specs, base_time=t_base)

        con = sqlite3.connect(self.env_map["FACTORY_T3_DB"])
        # Give 'coord' a second completed run
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("coord", "run-coord-2", "completed", store.iso(t_base + timedelta(hours=5)),
                     store.iso(t_base + timedelta(hours=5, minutes=30)),
                     json.dumps({"modelSelection": {"model": "claude-opus-4-6"}}), "claudeAgent"))
        # Give 'parent-rv' a child thread
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    ("child-of-parent", "p1", "Helper task", store.iso(t_base), store.iso(t_base + timedelta(minutes=1)),
                     None, None, json.dumps({"lineage": {"parentThreadId": "parent-rv", "rootThreadId": "parent-rv"}})))
        # Give 'half-fail' an interrupted run
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("half-fail", "run-hf-2", "interrupted", store.iso(t_base + timedelta(hours=6)),
                     store.iso(t_base + timedelta(hours=6, minutes=10)),
                     json.dumps({"modelSelection": {"model": "claude-opus-4-6"}}), "claudeAgent"))
        con.commit()
        con.close()

        # Add out-of-window events to rv-0..rv-4 (10 minutes after completed_at) -> must NOT be summed
        with open(self.env_map["FACTORY_USAGE_CACHE"], encoding="utf-8") as f:
            doc = json.load(f)
        m_idx = doc["models"].index("claude-opus-4-6")
        for i in range(5):
            sid_idx = doc["sessions"].index(f"native-rv-{i}")
            out_ts = t_base + timedelta(minutes=i * 30 + 14)
            doc["files"]["/x/review.jsonl"]["r"].append([
                int(out_ts.timestamp() * 1000), m_idx, sid_idx, 0, 0, 0, 400_000, 0, f"outside-{i}"
            ])
        with open(self.env_map["FACTORY_USAGE_CACHE"], "w", encoding="utf-8") as f:
            json.dump(doc, f)

        est = review.estimate({"rounds": 1, "lenses": [{"lens": "adversarial", "model": "opus"}]})
        self.assertEqual(est, {"usd": 1.0, "minutes": 4.0, "basis": "measured"})

    def test_zero_cost_events_excluded_from_paid_and_grouped_as_free(self):
        # 6 zero-cost sessions on paid claude-opus-4-6 must NOT give opus a $0 median
        specs = [
            (f"zero-paid-{i}", f"Adversarial review PR {i}", "claude-opus-4-6", 3.0, 0, "completed")
            for i in range(6)
        ]
        self._seed_sessions(specs)
        paid_est = review.estimate({"rounds": 1, "lenses": [{"lens": "adversarial", "model": "opus"}]})
        self.assertEqual(paid_est["basis"], "default")
        self.assertEqual(paid_est["usd"], 0.58)

        # 5 zero-cost OpenCode sessions on a zero-priced model -> separate "free" bucket, basis="free"
        t0 = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0)
        con = sqlite3.connect(self.env_map["FACTORY_T3_DB"])
        oc_con = sqlite3.connect(self.env_map["FACTORY_OPENCODE_DB"])
        oc_con.execute("create table session_v2 (id text)")
        oc_con.execute("create table session_message (session_id text, time_created integer, data text)")
        for i in range(5):
            tid = f"oc-free-{i}"
            sid = f"oc-sess-{i}"
            start = t0 + timedelta(minutes=i * 20)
            end = start + timedelta(minutes=2.0 + i * 0.5)  # 2.0, 2.5, 3.0, 3.5, 4.0 -> median 3.0m
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        (tid, "p1", f"Spec compliance free {i}", store.iso(start), store.iso(end), None, None, "{}"))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        (tid, f"run-oc-{i}", "completed", store.iso(start), store.iso(end),
                         json.dumps({"modelSelection": {"model": "opencode/big-pickle"}}), "opencode"))
            con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                        (tid, "opencode", json.dumps({"nativeThreadRef": {"nativeId": sid}})))
            oc_con.execute("insert into session_v2 values (?)", (sid,))
            oc_con.execute("insert into session_message values (?,?,?)", (
                sid, int(end.timestamp() * 1000),
                json.dumps({"modelID": "big-pickle", "cost": 0, "tokens": {"input": 1000, "output": 500}}),
            ))
        con.commit()
        con.close()
        oc_con.commit()
        oc_con.close()
        if os.path.exists(store.path(review.ESTIMATES_REL)):
            os.unlink(store.path(review.ESTIMATES_REL))

        free_est = review.estimate({"rounds": 1, "lenses": [{"lens": "spec", "model": "opencode/big-pickle"}]})
        self.assertEqual(free_est, {"usd": 0.0, "minutes": 3.0, "basis": "free"})
        suffix_free = review.estimate({"rounds": 1, "lenses": [{"lens": "spec", "model": "deepseek-v4.1-flash-free"}]})
        self.assertEqual(suffix_free["usd"], 0.0)
        self.assertEqual(suffix_free["basis"], "free")

    def test_alias_fallback_matches_family_for_versioned_model(self):
        # 3 claude-sonnet-4-6 + 3 claude-sonnet-5 simplifier sessions (< 5 each, 6 total in sonnet family)
        specs = [
            (f"s46-{i}", f"Simplify pass {i}", "claude-sonnet-4-6", 2.0, 20_000, "completed")
            for i in range(3)
        ] + [
            (f"s5-{i}", f"Simplify pass old {i}", "claude-sonnet-5", 4.0, 40_000, "completed")
            for i in range(3)
        ]
        self._seed_sessions(specs)
        # claude-sonnet-4-6 output = $15/M -> 20k = $0.30; claude-sonnet-5 output = $10/M -> 40k = $0.40
        # median of [0.30, 0.30, 0.30, 0.40, 0.40, 0.40] = $0.35; median minutes = 3.0
        est = review.estimate({"rounds": 1, "lenses": [{"lens": "simplify", "model": "claude-sonnet-4-6"}]})
        self.assertEqual(est, {"usd": 0.35, "minutes": 3.0, "basis": "measured"})

    def test_corrupt_payload_json_does_not_abort_plan(self):
        self._seed_sessions([(f"rv-{i}", f"Adversarial review {i}", "claude-opus-4-6", 4.0, 40_000, "completed") for i in range(5)])
        con = sqlite3.connect(self.env_map["FACTORY_T3_DB"])
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    ("bad-t", "p1", "Adversarial review corrupt", "2026-11-28T10:00:00Z", "2026-11-28T10:05:00Z", None, None, "{bad"))
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("bad-t", "bad-r", "completed", "2026-11-28T10:00:00Z", "2026-11-28T10:05:00Z", "{bad", "claudeAgent"))
        con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                    ("bad-t", "claudeAgent", "{bad"))
        con.commit()
        con.close()
        p = review.plan("acme/app#40", pr_data=_pr(40, labels=["risk:low"]), include_estimate=True)
        self.assertEqual(p["effective_tier"], "low")
        self.assertIn("estimate", p)

    def test_separate_simplifier_and_reviewer_buckets(self):
        # 5 simplifier sessions on sonnet, 0 reviewer sessions on sonnet
        specs = [
            (f"sm-{i}", f"Simplify pass {i}", "claude-sonnet-4-6", 2.0, 20_000, "completed")
            for i in range(5)
        ]
        self._seed_sessions(specs)
        simp_est = review.estimate({"rounds": 1, "lenses": [{"lens": "simplify", "model": "sonnet"}]})
        rev_est = review.estimate({"rounds": 1, "lenses": [{"lens": "spec", "model": "sonnet"}]})
        self.assertEqual(simp_est, {"usd": 0.3, "minutes": 2.0, "basis": "measured"})
        self.assertEqual(rev_est, {"usd": 0.22, "minutes": 1.8, "basis": "default"})


if __name__ == "__main__":
    unittest.main()


class OpenCodeGoLensTest(unittest.TestCase):
    """A lens may run on OpenCode Go (flat rate): accepted, routed without quota, estimated at $0."""

    def test_opencode_go_is_a_known_flat_rate_lens_model(self):
        self.assertEqual(review._validate_model("opencode-go/glm-5.3"), "opencode-go/glm-5.3")
        for bad in ("opencode/glm-5.3", "opencode-go/deepseek-v4-pro", "opencode-go/"):
            with self.assertRaisesRegex(store.FactoryError, "unknown model"):
                review._validate_model(bad)
        self.assertEqual(review._route_for_model("opencode-go/glm-5.3")["id"], "opencode-go")
        usd, _mins, basis = review._model_estimate("opencode-go/glm-5.3", review._empty_stats())
        self.assertEqual((usd, basis), (0.0, "free"))
