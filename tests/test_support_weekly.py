import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import cli, digest, intake, sources, store, support, support_weekly, sweep
from factory.store import FactoryError

NOW = datetime(2026, 11, 18, 9, 0, 0, tzinfo=timezone.utc)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class _FixedClock(datetime):
    """The CLI reads the real clock; the fixtures are dated from NOW."""
    @classmethod
    def now(cls, tz=None):
        return NOW


def run_text(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(support_weekly, "datetime", _FixedClock):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class SupportWeeklyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write(store.project_rel("acme", "p1"), {"id": "p1", "product": "acme", "kind": "build", "name": "P1"})
        self.set_digest()
        self.set_support()

    def set_digest(self, project="p1"):
        store.write("digest.json", {
            "enabled": False,
            "project": project,
            "chatwoot": {"base_url": "https://chat.example.com", "account_id": 1, "inboxes": [1]},
            "llm": {"base_url": "https://gw.example.com/v1", "model": "test-model", "usd_per_mtok": 1.0},
            "question": "top asks",
            "days": 7,
            "max_conversations": 300,
            "max_chars_per_conversation": 1200,
            "daily_cap_usd": 1.0,
            "history": [],
        })

    def set_support(self, **overrides):
        cfg = {
            "enabled": True,
            "repos": {"shop": "acme/app"},
            "min_chats": 2,
            "max_per_repo": 5,
            "outputs": {},
            "weekly": {"enabled": True, "history": []},
            "filed": [],
            "history": [],
        }
        cfg.update(overrides)
        store.write("support.json", cfg)
        return cfg

    def test_numbers_on_fixed_fake_issues(self):
        """Test opened, closed, open now, oldest open, boundaries, closed-not-this-week, and PRs dropped."""
        t_this = NOW - timedelta(days=2)
        t_this_older = NOW - timedelta(days=5)
        t_7d_boundary = NOW - timedelta(days=7)  # exact 7d boundary belongs to this week
        t_last = NOW - timedelta(days=10)
        t_last_older = NOW - timedelta(days=12)
        t_14d_boundary = NOW - timedelta(days=14)  # exact 14d boundary belongs to last week
        t_old = NOW - timedelta(days=30)
        t_closed_not_this_week = NOW - timedelta(days=20)

        fake_issues = [
            # Issue 1: opened this week (2d ago), open
            {"number": 1, "title": "Login fails with 500 error", "state": "open",
             "created_at": store.iso(t_this), "labels": [{"name": "intake"}, {"name": "source:support"}]},
            # Issue 2: opened this week (3d ago), open, recurring normalized title
            {"number": 2, "title": "Login fails with 500 error!", "state": "open",
             "created_at": store.iso(NOW - timedelta(days=3)), "labels": [{"name": "intake"}, {"name": "source:team-chat"}]},
            # Issue 3: opened this week (5d ago), closed this week (2d ago), manual source
            # Created 5d ago, closed 2d ago -> delta = 3.0 days
            {"number": 3, "title": "Checkout timeout", "state": "closed",
             "created_at": store.iso(t_this_older), "closed_at": store.iso(t_this),
             "labels": [{"name": "intake"}]},
            # Issue 4: boundary at exactly 7 days -> belongs to this week
            {"number": 4, "title": "Cart empty after refresh", "state": "open",
             "created_at": store.iso(t_7d_boundary), "labels": [{"name": "intake"}, {"name": "source:support"}]},
            # Issue 5: opened last week (10d ago), open, recurring normalized title
            {"number": 5, "title": "Login fails with 500 error", "state": "open",
             "created_at": store.iso(t_last), "labels": [{"name": "intake"}, {"name": "source:support"}]},
            # Issue 6: opened last week (12d ago), closed last week (8d ago) -> delta = 4.0 days
            {"number": 6, "title": "Search yields empty", "state": "closed",
             "created_at": store.iso(t_last_older), "closed_at": store.iso(NOW - timedelta(days=8)),
             "labels": [{"name": "intake"}]},
            # Issue 7: boundary at exactly 14 days -> belongs to last week, closed 9d ago -> delta = 5.0 days
            {"number": 7, "title": "Footer link broken", "state": "closed",
             "created_at": store.iso(t_14d_boundary), "closed_at": store.iso(NOW - timedelta(days=9)),
             "labels": [{"name": "intake"}]},
            # Issue 8: closed-not-this-week (created 25d ago, closed 20d ago)
            {"number": 8, "title": "Ancient resolved bug", "state": "closed",
             "created_at": store.iso(NOW - timedelta(days=25)), "closed_at": store.iso(t_closed_not_this_week),
             "labels": [{"name": "intake"}]},
            # Issue 9: pull request, must be ignored / dropped
            {"number": 9, "title": "Fix navbar", "state": "open", "created_at": store.iso(t_this),
             "pull_request": {"url": "https://api.github.com/repos/acme/app/pulls/9"}},
            # Issue 10: opened 30 days ago, oldest open
            {"number": 10, "title": "Oldest backlog item", "state": "open",
             "created_at": store.iso(t_old), "labels": [{"name": "intake"}]},
        ]

        with mock.patch("factory.sweep.list_source_issues", return_value=[it for it in fake_issues if "pull_request" not in it]):
            summary, text = support_weekly.run(now=NOW)

        # Numbers check
        self.assertEqual(summary["opened"], 4)  # issues 1, 2, 3, 4
        self.assertEqual(summary["closed"], 1)  # issue 3
        self.assertEqual(summary["last_week"]["opened"], 3)  # issues 5, 6, 7
        self.assertEqual(summary["last_week"]["closed"], 2)  # issues 6, 7
        self.assertEqual(summary["open_now"], 5)  # issues 1, 2, 4, 5, 10
        self.assertEqual(summary["oldest_open"]["number"], 10)
        self.assertEqual(summary["oldest_open"]["days"], 30)

        # Median check: odd (1 closed this week) -> 3.0; even (2 closed last week: 4.0 and 5.0) -> 4.5
        self.assertEqual(summary["median_days_to_close"], 3.0)
        self.assertEqual(summary["last_week"]["median_days_to_close"], 4.5)

        # Opened by repo
        self.assertEqual(summary["opened_by_repo"], {"acme/app": 4})
        self.assertEqual(summary["last_week"]["opened_by_repo"], {"acme/app": 3})

        # Opened by source check
        self.assertEqual(summary["opened_by_source"]["support"], 2)  # issues 1, 4
        self.assertEqual(summary["opened_by_source"]["team-chat"], 1)  # issue 2
        self.assertEqual(summary["opened_by_source"]["manual"], 1)  # issue 3

        # Recurring titles check
        self.assertTrue(len(summary["top_recurring"]) >= 1)
        rec = summary["top_recurring"][0]
        self.assertEqual(intake.normalize(rec["title"]), "login fails with 500 error")
        self.assertEqual(rec["count"], 2)
        self.assertEqual(rec["last_week"], 1)
        self.assertEqual(rec["trend"], "up")

        # Inbox item was posted
        self.assertTrue(summary["posted"])
        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        item = box["items"][0]
        self.assertEqual(item["kind"], "applied")
        self.assertEqual(item["from"], "support-weekly")
        self.assertEqual(item["options"], [["seen", "Seen"]])
        self.assertEqual(item["reco"], "seen")
        self.assertEqual(item["project"], "p1")
        self.assertTrue(item["title"].startswith("Read the weekly bug summary:"))
        self.assertLess(len(item["title"]), 80)
        self.assertLessEqual(len(item["context"].splitlines()), 3)

    def test_median_calculation_even_and_odd(self):
        """Test median days calculation with even and odd counts."""
        # Odd count: 1.0, 2.0, 5.0 -> median 2.0
        issues_odd = [
            {"created_at": "2026-11-10T00:00:00Z", "closed_at": "2026-11-11T00:00:00Z"},  # 1d
            {"created_at": "2026-11-10T00:00:00Z", "closed_at": "2026-11-12T00:00:00Z"},  # 2d
            {"created_at": "2026-11-10T00:00:00Z", "closed_at": "2026-11-15T00:00:00Z"},  # 5d
        ]
        self.assertEqual(support_weekly._calc_median_days(issues_odd), 2.0)

        # Even count: 2.0, 4.0 -> median 3.0
        issues_even = [
            {"created_at": "2026-11-10T00:00:00Z", "closed_at": "2026-11-12T00:00:00Z"},  # 2d
            {"created_at": "2026-11-10T00:00:00Z", "closed_at": "2026-11-14T00:00:00Z"},  # 4d
        ]
        self.assertEqual(support_weekly._calc_median_days(issues_even), 3.0)

    def test_source_label_parsing(self):
        """Test source label extraction for support, team-chat, and manual."""
        self.assertEqual(support_weekly._issue_source({"labels": [{"name": "source:support"}]}), "support")
        self.assertEqual(support_weekly._issue_source({"labels": [{"name": "source:team-chat"}]}), "team-chat")
        self.assertEqual(support_weekly._issue_source({"labels": ["source:custom"]}), "custom")
        self.assertEqual(support_weekly._issue_source({"labels": [{"name": "bug"}, {"name": "priority"}]}), "manual")
        self.assertEqual(support_weekly._issue_source({}), "manual")

    def test_quiet_week_posts_nothing(self):
        """Quiet week (nothing opened and nothing closed in either week) posts nothing."""
        with mock.patch("factory.sweep.list_source_issues", return_value=[]):
            summary, text = support_weekly.run(now=NOW)
        self.assertTrue(summary["quiet"])
        self.assertFalse(summary["posted"])
        self.assertIn("quiet week", text)
        box = store.inbox()
        self.assertEqual(len(box["items"]), 0)

        # History was recorded with posted=False
        cfg = support.support()
        self.assertEqual(len(cfg["weekly"]["history"]), 1)
        self.assertFalse(cfg["weekly"]["history"][0]["posted"])
        self.assertEqual(cfg["weekly"]["history"][0]["opened"], 0)
        self.assertEqual(cfg["weekly"]["history"][0]["closed"], 0)

    def test_one_item_per_iso_week(self):
        """Second run in the same ISO week posts nothing."""
        fake_issues = [
            {"number": 1, "title": "Bug A", "state": "open", "created_at": store.iso(NOW - timedelta(days=1)),
             "labels": [{"name": "intake"}]},
            {"number": 2, "title": "Bug A", "state": "open", "created_at": store.iso(NOW - timedelta(days=2)),
             "labels": [{"name": "intake"}]},
        ]
        with mock.patch("factory.sweep.list_source_issues", return_value=fake_issues):
            summary1, text1 = support_weekly.run(now=NOW)
            self.assertTrue(summary1["posted"])
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Second run at same time / same week
            summary2, text2 = support_weekly.run(now=NOW + timedelta(hours=1))
            self.assertFalse(summary2["posted"])
            self.assertEqual(len(store.inbox()["items"]), 1)
            self.assertIn("already posted", text2)

    def test_dry_run_posts_and_records_nothing(self):
        """Dry-run computes everything but posts nothing and writes no history."""
        fake_issues = [
            {"number": 1, "title": "Bug X", "state": "open", "created_at": store.iso(NOW - timedelta(days=1)),
             "labels": [{"name": "intake"}]},
        ]
        with mock.patch("factory.sweep.list_source_issues", return_value=fake_issues):
            summary, text = support_weekly.run(dry=True, now=NOW)
        self.assertTrue(summary["dry"])
        self.assertFalse(summary["posted"])
        self.assertEqual(len(store.inbox()["items"]), 0)

        cfg = support.support()
        self.assertEqual(len(cfg["weekly"]["history"]), 0)

    def test_one_repo_failing_keeps_the_others(self):
        """When one repo fails to read, the remaining repos still count and post."""
        self.set_support(repos={"shop": "acme/app", "store": "acme/store"})
        app_issues = [
            {"number": 1, "title": "Checkout error", "state": "open",
             "created_at": store.iso(NOW - timedelta(days=1)), "labels": [{"name": "intake"}]},
            {"number": 2, "title": "Checkout error", "state": "open",
             "created_at": store.iso(NOW - timedelta(days=2)), "labels": [{"name": "intake"}]},
        ]

        def fake_list(repo, **kw):
            if repo == "acme/store":
                raise FactoryError("GitHub API rate limit exceeded")
            return app_issues

        with mock.patch("factory.sweep.list_source_issues", side_effect=fake_list):
            summary, text = support_weekly.run(now=NOW)

        self.assertEqual(summary["opened"], 2)
        self.assertIn("acme/store", summary["failed_repos"])
        self.assertTrue(summary["posted"])
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_all_repos_failing_exits_1_and_posts_nothing(self):
        """When all repos fail to read, command exits 1 and posts nothing."""
        with mock.patch("factory.sweep.list_source_issues", side_effect=FactoryError("network down")):
            code, stdout, _ = run_text("support", "weekly")
        self.assertEqual(code, 1)
        self.assertIn("all repos failed", stdout)
        self.assertEqual(len(store.inbox()["items"]), 0)

    def test_disabled(self):
        """When weekly is disabled, returns early and exits 0."""
        self.set_support(weekly={"enabled": False, "history": []})
        with mock.patch("factory.sweep.list_source_issues") as mock_list:
            code, stdout, _ = run_text("support", "weekly")
        self.assertEqual(code, 0)
        self.assertIn("support weekly disabled", stdout)
        mock_list.assert_not_called()
        self.assertEqual(len(store.inbox()["items"]), 0)

    def test_inbox_item_title_length_and_at_defusing(self):
        """Title is under 80 chars and @ mentions in issue titles are defused with zero-width space."""
        fake_issues = [
            {"number": 1, "title": "Crash pinging @admin on checkout", "state": "open",
             "created_at": store.iso(NOW - timedelta(days=1)), "labels": [{"name": "intake"}]},
            {"number": 2, "title": "Crash pinging @admin on checkout", "state": "open",
             "created_at": store.iso(NOW - timedelta(days=2)), "labels": [{"name": "intake"}]},
        ]
        with mock.patch("factory.sweep.list_source_issues", return_value=fake_issues):
            support_weekly.run(now=NOW)

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        item = box["items"][0]
        self.assertLess(len(item["title"]), 80)
        # Check defusing in context
        self.assertNotIn("@admin", item["context"])
        self.assertIn("@\u200badmin", item["context"])

    def test_untrusted_title_does_not_break_item(self):
        """Untrusted titles with control chars, newlines, emails, URLs don't break inbox item."""
        malicious_title = "Bug with test@example.com\nand `code` and <script>alert(1)</script> and https://example.net?p=1"
        cleaned = support_weekly._clean_title(malicious_title)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("test@example.com", cleaned)
        self.assertIn("[email]", cleaned)
        self.assertLessEqual(len(cleaned), 60)
        plain_url_title = "Check https://evil.example/phish and [link](https://evil.example/x)"
        cleaned_url = support_weekly._clean_title(plain_url_title)
        self.assertNotIn("https://evil.example", cleaned_url)
        self.assertIn("[url]", cleaned_url)

    def issue(self, number, days_ago, title="A bug", state="open", closed_days_ago=None, labels=("intake",)):
        it = {"number": number, "title": title, "state": state,
              "created_at": store.iso(NOW - timedelta(days=days_ago)), "labels": [{"name": n} for n in labels]}
        if closed_days_ago is not None:
            it["closed_at"] = store.iso(NOW - timedelta(days=closed_days_ago))
        return it

    def posted_items(self):
        return [i for i in store.inbox()["items"] if i["from"] == "support-weekly"]

    def test_control_and_bidi_characters_are_dropped_from_titles_and_sources(self):
        self.assertEqual(support_weekly._clean_title("Pay \u202efails\x00\x07 x\u200b y"), "Pay fails x y")
        issues = [self.issue(1, 1, "Odd", labels=("intake", "source:@bob\u202e\nx"))]
        with mock.patch("factory.sweep.list_source_issues", return_value=issues):
            summary, _ = support_weekly.run(now=NOW)
        (src,) = summary["opened_by_source"]
        self.assertNotIn("\u202e", src)
        self.assertNotIn("\n", src)
        self.assertNotIn("@bob", src)

    def test_summary_titles_are_cleaned_too(self):
        issues = [self.issue(1, 1, "Login \u202efails a@b.co"), self.issue(2, 2, "Login \u202efails a@b.co")]
        with mock.patch("factory.sweep.list_source_issues", return_value=issues):
            summary, _ = support_weekly.run(dry=True, now=NOW)
        self.assertEqual(summary["top_recurring"][0]["title"], "Login fails [email]")

    def test_two_overlapping_runs_post_once(self):
        issues = [self.issue(1, 1)]
        with mock.patch("factory.sweep.list_source_issues", return_value=issues):
            with store.lock("support-weekly.lock"):  # another run holds the job lock
                summary, text = support_weekly.run(now=NOW)
        self.assertFalse(summary["posted"])
        self.assertEqual(self.posted_items(), [])
        self.assertIn("in progress", text)

    def test_a_run_that_died_after_posting_does_not_post_twice(self):
        issues = [self.issue(1, 1)]
        with mock.patch("factory.sweep.list_source_issues", return_value=issues), \
             mock.patch.object(support_weekly, "_record_history", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                support_weekly.run(now=NOW)
        self.assertEqual(len(self.posted_items()), 1)
        with mock.patch("factory.sweep.list_source_issues", return_value=issues):
            summary, _ = support_weekly.run(now=NOW + timedelta(hours=1))
        self.assertFalse(summary["posted"])
        self.assertEqual(len(self.posted_items()), 1)

    def test_an_unset_or_unknown_project_refuses_before_reading_github(self):
        for project in ("", "gone"):
            self.set_digest(project=project)
            with mock.patch("factory.sweep.list_source_issues") as ls:
                with self.assertRaises(FactoryError) as cm:
                    support_weekly.run(now=NOW)
            self.assertIn("factory digest config set project", str(cm.exception))
            ls.assert_not_called()

    def test_a_repo_that_could_not_be_read_is_said_in_the_item_and_exits_1(self):
        self.set_support(repos={"shop": "acme/app", "web": "acme/web"})

        def lister(repo, *a, **k):
            if repo == "acme/web":
                raise FactoryError("HTTP 502")
            return [self.issue(1, 1)]
        with mock.patch("factory.sweep.list_source_issues", side_effect=lister):
            code, stdout, _ = run_text("support", "weekly")
        self.assertEqual(code, 1)
        self.assertIn("acme/web", stdout)
        (item,) = self.posted_items()
        self.assertIn("Not read: acme/web", item["context"])

    def test_a_quiet_week_with_a_failed_repo_still_says_so(self):
        self.set_support(repos={"shop": "acme/app", "web": "acme/web"})

        def lister(repo, *a, **k):
            if repo == "acme/web":
                raise FactoryError("HTTP 502")
            return []
        with mock.patch("factory.sweep.list_source_issues", side_effect=lister):
            summary, text = support_weekly.run(now=NOW)
        self.assertTrue(summary["quiet"])
        self.assertEqual(list(summary["failed_repos"]), ["acme/web"])
        self.assertIn("acme/web", text)

    def test_open_issues_and_recent_ones_are_read_separately(self):
        """Open now and oldest open come from the open read, the weekly numbers from the recent one."""
        open_all = [self.issue(i, 300 - i) for i in range(1, 6)]            # old open issues, #1 is the oldest
        recent = [self.issue(50, 1), self.issue(51, 3, state="closed", closed_days_ago=1)]
        calls = []

        def lister(repo, source=None, state="all", label=None, since=None):
            calls.append((state, label, since))
            return open_all if state == "open" else recent
        with mock.patch("factory.sweep.list_source_issues", side_effect=lister):
            summary, _ = support_weekly.run(now=NOW)
        self.assertEqual(calls[0], ("open", "intake", None))
        self.assertEqual(calls[1][:2], ("all", "intake"))
        self.assertEqual(calls[1][2], store.iso(NOW - timedelta(days=14)))
        self.assertEqual(summary["open_now"], 6)  # 5 old + issue 50
        self.assertEqual(summary["oldest_open"]["number"], 1)
        self.assertEqual((summary["opened"], summary["closed"]), (2, 1))

    def test_the_same_repo_in_two_cases_is_read_once(self):
        store.write("intake.json", {"repos": {"shop": "Acme/App"}, "jam_read": None})
        with mock.patch("factory.sweep.list_source_issues", return_value=[]) as ls:
            support_weekly.run(now=NOW)
        self.assertEqual({c.args[0] for c in ls.call_args_list}, {"acme/app"})

    def test_the_oldest_open_issue_names_its_repo(self):
        with mock.patch("factory.sweep.list_source_issues", return_value=[self.issue(7, 40), self.issue(8, 1)]):
            support_weekly.run(now=NOW)
        (item,) = self.posted_items()
        self.assertIn("Oldest open: acme/app#7 (40d)", item["context"])

    def test_a_null_weekly_key_reads_as_the_default(self):
        cfg = self.set_support()
        cfg["weekly"] = None
        store.write("support.json", cfg)
        self.assertEqual(support.support()["weekly"], {"enabled": False, "history": []})

    def test_list_source_issues_builds_the_label_and_since_query(self):
        urls = []
        with mock.patch.object(sources, "gh_json", side_effect=lambda *a: urls.append(a[1]) or []):
            sweep.list_source_issues("acme/app", state="all", label="intake", since="2026-11-04T09:00:00Z")
            sweep.list_source_issues("acme/app", "support")
        self.assertEqual(urls[0], "repos/acme/app/issues?state=all&per_page=100&page=1&labels=intake"
                                  "&since=2026-11-04T09%3A00%3A00Z")
        self.assertEqual(urls[1], "repos/acme/app/issues?state=all&per_page=100&page=1&labels=source%3Asupport")

    def test_config_set_validation(self):
        """Test factory support config set weekly.enabled true/false/invalid."""
        code, out, _ = run("support", "config", "set", "weekly.enabled", "true")
        self.assertEqual(code, 0)
        self.assertTrue(support.support()["weekly"]["enabled"])

        code, out, _ = run("support", "config", "set", "weekly.enabled", "false")
        self.assertEqual(code, 0)
        self.assertFalse(support.support()["weekly"]["enabled"])

        code, _, err = run("support", "config", "set", "weekly.enabled", "maybe")
        self.assertEqual(code, 1)
        self.assertIn("bad weekly.enabled", err)

    def test_cron_line_exists(self):
        """deploy/crontab.txt must contain the Monday 08:00 line for support weekly."""
        crontab_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "deploy", "crontab.txt")
        with open(crontab_path, encoding="utf-8") as f:
            content = f.read()
        expected = ("0 8 * * 1 /usr/bin/python3 $HOME/factory-live/bin/factory job run support-weekly "
                    "--every 10080 --grace 720 -- /usr/bin/python3 $HOME/factory-live/bin/factory support weekly "
                    ">> $HOME/.factory/support-weekly.log 2>&1 # factory-support-weekly")
        self.assertIn(expected, content)
