import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, digest, retro, review, secrets, store, sweep


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _cand(kind, title, evidence, recommend="accept", change="Add a check in CI.", why="Repeated mistake."):
    return {
        "kind": kind,
        "title": title,
        "change": change,
        "evidence": evidence,
        "recommend": recommend,
        "why": why,
    }


class RetroBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.addCleanup(os.environ.pop, retro.RUNS_LOG_ENV, None)

        store.write("products.json", {"shop": {"name": "Shop", "repos": ["acme/shop"]}})
        os.makedirs(store.path("products/shop/projects"), exist_ok=True)
        store.write("products/shop/projects/factory-run.json", {
            "id": "factory-run",
            "product": "shop",
            "kind": "run",
            "name": "Factory Run",
            "feat": "",
            "prio": 1,
            "next": [],
            "prs": [],
            "match": [],
            "createdAt": store.now_iso(),
        })
        store.write("digest.json", {
            "enabled": True,
            "project": "factory-run",
            "chatwoot": {"base_url": "https://chat.example.com", "account_id": 1, "inboxes": [1]},
            "llm": {"base_url": "https://gw.example.com/v1", "model": "model-a", "usd_per_mtok": 1.0},
            "question": "Top asks",
            "days": 7,
            "max_conversations": 100,
            "max_chars_per_conversation": 1000,
            "daily_cap_usd": 1.0,
            "history": [],
        })
        with mock.patch("sys.stdin", io.StringIO("sk-test\n")):
            secrets.set_secret("llm-key")

        self.runs_log = os.path.join(self.tmp.name, "runs.jsonl")
        config.set_value("retro.runs_log", self.runs_log)
        config.set_value("retro.issue_repo", "acme/app-a")

    def write_runs(self, rows):
        with open(self.runs_log, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")

    def write_reviews(self, recs):
        for rec in recs:
            store.append_line(review.REL, rec)


class RetroRunTest(RetroBase):
    def test_missing_runs_log_exits_1(self):
        code, _, err = run_cli("retro", "run", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_unset_runs_log_exits_1(self):
        cfg = config.load()
        cfg["retro"].pop("runs_log", None)
        store.write(config.CONFIG_REL, cfg)
        code, _, err = run_cli("retro", "run", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("retro.runs_log", err)

    def test_infra_excluded_private_never_verbatim_and_reviews_window(self):
        self.write_runs([
            {"date": "2026-11-01", "project": "shop", "task": "old out of window", "model": "m1", "private": False, "verdict": "fail", "note": "very old"},
            {"date": "2026-11-20", "project": "shop", "task": "fix cart", "model": "m1", "private": False, "verdict": "pass", "note": "contact owner@example.com"},
            {"date": "2026-11-21", "project": "secret-project-xyz", "task": "secret-task-token-999", "model": "m2", "private": True, "verdict": "redo", "note": "call +1 555-123-4567 and fix lock"},
            {"date": "2026-11-22", "project": "app-a", "task": "deploy api", "model": "m3", "private": False, "verdict": "infra", "note": "INFRA_OUTAGE_MARKER"},
            {"date": "2026-11-23", "project": "app-a", "task": "add test", "model": "m1", "private": False, "verdict": "fail", "note": "paid $42.50"},
        ])
        self.write_reviews([
            {
                "at": "2026-11-10T10:00:00Z",
                "repo": "acme/shop",
                "pr": 1,
                "sha": "a" * 40,
                "lens": "spec",
                "model": "m1",
                "review": {"verdict": "not-clean", "findings": [], "rules_wanted": ["OUTSIDE_WINDOW_RULE"]},
            },
            {
                "at": "2026-11-21T12:00:00Z",
                "repo": "acme/shop",
                "pr": 2,
                "sha": "b" * 40,
                "lens": "hygiene",
                "model": "m1",
                "review": {
                    "verdict": "not-clean",
                    "findings": [{
                        "axis": "standards",
                        "severity": "important",
                        "path": "src/main.py",
                        "line": 10,
                        "title": "IN_WINDOW_FINDING",
                        "body": "Contact dev@example.com for details",
                        "evidence": "src/main.py:10",
                    }],
                    "rules_wanted": ["Always run unit tests before PR"],
                },
            },
        ])

        seen_prompts = []

        def fake_call_model(cfg, prompt, api_key, system=None, job=None):
            seen_prompts.append((prompt, system, job))
            return {"candidates": [_cand("check", "Run unit tests in CI", [0, 1, 3])]}, 0.01, {}

        with mock.patch.object(digest, "call_model", side_effect=fake_call_model):
            summary, text = retro.run(last=4, dry=True)

        self.assertEqual(len(seen_prompts), 1)
        prompt, _, job = seen_prompts[0]
        self.assertEqual(job, "factory-retro")
        # Infra row excluded
        self.assertNotIn("INFRA_OUTAGE_MARKER", prompt)
        # Old out-of-window run and out-of-window review excluded
        self.assertNotIn("old out of window", prompt)
        self.assertNotIn("OUTSIDE_WINDOW_RULE", prompt)
        # In-window review included and scrubbed
        self.assertIn("IN_WINDOW_FINDING", prompt)
        self.assertIn("Always run unit tests before PR", prompt)
        self.assertNotIn("dev@example.com", prompt)
        # Private row never sends project or task verbatim, and note is scrubbed
        self.assertNotIn("secret-project-xyz", prompt)
        self.assertNotIn("secret-task-token-999", prompt)
        self.assertIn("verdict=redo", prompt)
        self.assertIn("model=m2", prompt)
        self.assertIn("[phone]", prompt)
        self.assertNotIn("555-123-4567", prompt)
        # Public rows scrubbed
        self.assertNotIn("owner@example.com", prompt)
        self.assertIn("[email]", prompt)
        self.assertNotIn("$42.50", prompt)
        self.assertIn("[amount]", prompt)
        # Dry run output & zero writes
        self.assertIn("seen in 3 of 4 runs", text)
        self.assertEqual(len(summary["candidates"]), 1)
        self.assertFalse(os.path.exists(store.path(retro.REL)))
        self.assertEqual(store.inbox()["items"], [])

    def test_grouping_and_top_5_by_seen(self):
        rows = [
            {"date": f"2026-11-{10 + i:02d}", "project": "shop", "task": f"t{i}", "model": "m1", "private": False, "verdict": "redo", "note": f"n{i}"}
            for i in range(6)
        ]
        self.write_runs(rows)
        cands = [
            _cand("check", "Cand seen 1", [0]),
            _cand("standard", "Cand seen 4", [0, 1, 2, 3, 3]),  # duplicate idx 3 -> distinct seen=4
            _cand("pointer", "Cand seen 2", [0, 2]),
            _cand("delete-rule", "Cand seen 6", [0, 1, 2, 3, 4, 5]),
            _cand("tool-economy", "Cand seen 3", [1, 3, 5]),
            _cand("info-access", "Cand seen 5", [0, 1, 2, 3, 4]),
            _cand("check", "Cand seen 1b", [4]),
        ]
        with mock.patch.object(digest, "call_model", return_value=({"candidates": cands}, 0.01, {})):
            summary, text = retro.run(last=6, dry=True)

        titles = [c["title"] for c in summary["candidates"]]
        self.assertEqual(titles, [
            "Cand seen 6",
            "Cand seen 5",
            "Cand seen 4",
            "Cand seen 3",
            "Cand seen 2",
        ])
        self.assertEqual([c["seen"] for c in summary["candidates"]], [6, 5, 4, 3, 2])
        self.assertIn("seen in 6 of 6 runs", text)

    def test_invalid_json_retried_once_then_succeeds(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        calls = []

        def fake_call(cfg, prompt, api_key, system=None, job=None):
            calls.append(prompt)
            if len(calls) == 1:
                return {"candidates": [_cand("invalid-kind", "Bad", [0])]}, 0.01, {}
            return {"candidates": [_cand("check", "Good check", [0])]}, 0.01, {}

        with mock.patch.object(digest, "call_model", side_effect=fake_call):
            summary, _ = retro.run(last=20, dry=True)

        self.assertEqual(len(calls), 2)
        self.assertIn("invalid-kind", calls[1])
        self.assertEqual(summary["candidates"][0]["title"], "Good check")

    def test_invalid_json_fails_after_one_retry(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        bad_replies = [
            digest.ModelError("model reply rejected: not valid JSON"),
            ({"candidates": [_cand("check", "Out of bounds", [99])]}, 0.01, {}),
        ]
        with mock.patch.object(digest, "call_model", side_effect=bad_replies) as cm:
            code, _, err = run_cli("retro", "run")

        self.assertEqual(code, 1)
        self.assertEqual(cm.call_count, 2)
        self.assertIn("invalid after retry", err)
        self.assertFalse(os.path.exists(store.path(retro.REL)))
        self.assertEqual(store.inbox()["items"], [])

    def test_rejects_over_10_candidates_and_bool_index(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        too_many = [_cand("check", f"Fix {i}", [0]) for i in range(11)]
        with mock.patch.object(digest, "call_model", side_effect=[
            ({"candidates": too_many}, 0.01, {}),
            ({"candidates": [_cand("check", "Bool index", [True])]}, 0.01, {}),
        ]) as cm:
            code, _, err = run_cli("retro", "run")
        self.assertEqual(code, 1)
        self.assertEqual(cm.call_count, 2)
        self.assertIn("integer", err)

    def test_clean_line_strips_urls_and_markdown_links(self):
        cleaned = retro._clean_line("See https://evil.example/phish and [here](https://evil.example/x)")
        self.assertNotIn("https://evil.example", cleaned)
        self.assertNotIn("](", cleaned)
        self.assertIn("[url]", cleaned)

    def test_live_run_saves_retro_and_files_one_ask_with_exact_options(self):
        rows = [
            {"date": f"2026-11-{10 + i:02d}", "project": "app-a", "task": f"t{i}", "model": "m1", "private": False, "verdict": "redo", "note": f"n{i}"}
            for i in range(5)
        ]
        self.write_runs(rows)
        cands = [
            _cand("check", "Add lint check", [0, 1, 2, 3, 4], "accept", "Add ruff check to CI"),
            _cand("standard", "Require schema review", [0, 1, 2, 3], "accept", "Document schema checklist"),
            _cand("pointer", "Link store helper", [0, 1, 2], "accept", "Link store.py in guide"),
            _cand("delete-rule", "Drop stale note", [0, 1], "reject", "Remove outdated note"),
            _cand("tool-economy", "Scope grep paths", [0], "accept", "Pass subdir to grep"),
        ]
        now = datetime(2026, 11, 25, 8, 30, tzinfo=timezone.utc)
        with mock.patch.object(digest, "call_model", return_value=({"candidates": cands}, 0.02, {})):
            summary, _ = retro.run(last=20, dry=False, now=now)

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        item = box["items"][0]
        self.assertEqual(item["kind"], "applied")
        self.assertEqual(item["title"], "Weekly retro: 5 proposed fixes from the last 5 agent runs")
        self.assertEqual(item["options"], [
            ["a", "Accept the recommended ones"],
            ["b", "Accept all 5"],
            ["c", "Reject all 5"],
        ])
        self.assertEqual(item["reco"], "a")
        self.assertEqual(item["from"], "retro")
        self.assertIn("1. [check] Add lint check (seen in 5 of 5 runs): Add ruff check to CI. Recommended: accept", item["context"])
        self.assertIn("4. [delete-rule] Drop stale note (seen in 2 of 5 runs): Remove outdated note. Recommended: reject", item["context"])
        self.assertIn("accept 1,3; reject 2", item["why"])

        saved = store.read_lines(retro.REL)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["id"], summary["id"])
        self.assertEqual(saved[0]["date"], "2026-11-25T08:30:00Z")
        self.assertEqual(len(saved[0]["candidates"]), 5)


class RetroApplyAndSuppressionTest(RetroBase):
    def _seed_live_run(self, now):
        rows = [
            {"date": "2026-11-01", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "redo", "note": "missing lock"},
            {"date": "2026-11-02", "project": "shop", "task": "t2", "model": "m1", "private": False, "verdict": "fail", "note": "bad lint"},
        ]
        self.write_runs(rows)
        cands = [
            _cand("check", "Enforce lint in CI", [0, 1], "accept", "Add lint step to ci.yml", "Caught twice"),
            _cand("pointer", "Point to store lock", [0, 1], "accept", "Link store.lock in guide", "Forgot lock"),
            _cand("standard", "Keep functions short", [0, 1], "reject", "Limit to 40 lines", "Too rigid"),
            _cand("delete-rule", "Remove old flag note", [1], "accept", "Delete legacy note", "Confusing"),
            _cand("info-access", "Expose status check", [0], "accept", "Show check output", "Missing context"),
        ]
        with mock.patch.object(digest, "call_model", return_value=({"candidates": cands}, 0.01, {})):
            summary, _ = retro.run(last=20, dry=False, now=now)
        return summary["id"]

    def test_apply_creates_issues_only_for_accepted_records_rejections_and_refuses_reapply(self):
        t0 = datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
        run_id = self._seed_live_run(t0)

        with mock.patch.object(sweep, "ensure_labels") as m_labels, \
             mock.patch.object(sweep, "create_issue", side_effect=[101, 102]) as m_issue:
            code, out, err = run_cli("retro", "apply", run_id, "--accept", "1,3", "--reject", "2,4,5")

        self.assertEqual(code, 0, err)
        self.assertIn("acme/app-a#101", out)
        self.assertIn("acme/app-a#102", out)
        m_labels.assert_called_once_with("acme/app-a", "retro")
        self.assertEqual(m_issue.call_count, 2)

        first_call = m_issue.call_args_list[0]
        self.assertEqual(first_call.args[0], "acme/app-a")
        self.assertEqual(first_call.args[1], "Enforce lint in CI")
        self.assertEqual(first_call.args[3], "retro")
        self.assertIn("Add lint step to ci.yml", first_call.args[2])
        self.assertIn("Caught twice", first_call.args[2])
        self.assertIn(run_id, first_call.args[2])
        self.assertIn("seen in 2 of 2 runs", first_call.args[2])
        # Evidence lines quote run notes and project names: never in a (possibly public) issue
        seeded = next(r for r in store.read_lines(retro.REL) if r.get("type") == "run" and r.get("id") == run_id)
        evidence_lines = [line for c in seeded["candidates"] for line in c.get("evidence_summary") or []]
        self.assertTrue(evidence_lines)
        for line in evidence_lines:
            self.assertNotIn(line, first_call.args[2])

        second_call = m_issue.call_args_list[1]
        self.assertEqual(second_call.args[1], "Keep functions short")

        # Rejections recorded in retro.jsonl
        rows = store.read_lines(retro.REL)
        rejs = [r for r in rows if r.get("type") == "rejection"]
        self.assertEqual(len(rejs), 3)
        self.assertEqual(
            {r["fingerprint"] for r in rejs},
            {
                retro.fingerprint("pointer", "Point to store lock"),
                retro.fingerprint("delete-rule", "Remove old flag note"),
                retro.fingerprint("info-access", "Expose status check"),
            },
        )

        # Re-applying the same run is refused
        with mock.patch.object(sweep, "create_issue") as m_issue_again:
            code2, _, err2 = run_cli("retro", "apply", run_id, "--accept", "1")
        self.assertEqual(code2, 1)
        self.assertIn("already applied", err2)
        m_issue_again.assert_not_called()

    def test_weekly_run_files_nothing_while_unanswered_or_without_new_runs(self):
        t0 = datetime(2026, 11, 2, 8, 30, tzinfo=timezone.utc)
        self._seed_live_run(t0)
        ask_id = store.inbox()["items"][0]["id"]
        new_row = {"date": "2026-11-05", "private": False, "verdict": "fail", "note": "new mistake", "model": "m1"}
        with open(self.runs_log, encoding="utf-8") as f:
            old_rows = [json.loads(line) for line in f]
        week2 = t0 + timedelta(days=7)
        reply = ({"candidates": [_cand("check", "New check", [0])]}, 0.01, {})

        with mock.patch.object(digest, "call_model", return_value=reply) as call:
            self.write_runs(old_rows + [new_row])
            s, _ = retro.run(now=week2)
            self.assertEqual(s["reason"], f"{ask_id} is not answered yet")

            # answered in the dashboard, not resolved yet
            store.write("answers.json", {ask_id: {"choice": "c", "note": "", "at": "2026-11-03T09:00:00Z"}})
            self.write_runs(old_rows)
            s, _ = retro.run(now=week2)
            self.assertEqual(s["reason"], "no agent runs logged after 2026-11-02")
            call.assert_not_called()

            self.write_runs(old_rows + [new_row])
            s, _ = retro.run(now=week2)
            self.assertTrue(s["ask_id"])
            call.assert_called_once()

    def test_rejected_fingerprint_suppressed_for_30_days_then_returns(self):
        t0 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        run_id = self._seed_live_run(t0)

        with mock.patch.object(sweep, "ensure_labels"), mock.patch.object(sweep, "create_issue", return_value=77):
            retro.apply(run_id, accept="1", reject="2", now=t0)

        # Same candidate (different casing & punctuation -> same normalized fingerprint)
        repeated = [
            _cand("pointer", "point to store lock!", [0, 1], "accept"),
            _cand("check", "New check", [0], "accept"),
        ]

        # Day 29: suppressed
        t29 = t0 + timedelta(days=29)
        with mock.patch.object(digest, "call_model", return_value=({"candidates": repeated}, 0.01, {})):
            s29, _ = retro.run(last=20, dry=True, now=t29)
        self.assertEqual([c["title"] for c in s29["candidates"]], ["New check"])

        # Day 30+: comes back
        t30 = t0 + timedelta(days=30)
        with mock.patch.object(digest, "call_model", return_value=({"candidates": repeated}, 0.01, {})):
            s30, _ = retro.run(last=20, dry=True, now=t30)
        self.assertEqual([c["title"] for c in s30["candidates"]], ["point to store lock!", "New check"])

    def test_apply_validation_errors(self):
        t0 = datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
        run_id = self._seed_live_run(t0)

        code, _, err = run_cli("retro", "apply", "retro-missing", "--accept", "1")
        self.assertEqual(code, 1)
        self.assertIn("no retro run", err)

        code, _, err = run_cli("retro", "apply", run_id, "--accept", "1", "--reject", "1")
        self.assertEqual(code, 1)
        self.assertIn("both", err)

        code, _, err = run_cli("retro", "apply", run_id, "--accept", "9")
        self.assertEqual(code, 1)
        self.assertIn("out of range", err)

        cfg = config.load()
        cfg["retro"].pop("issue_repo", None)
        store.write(config.CONFIG_REL, cfg)
        code, _, err = run_cli("retro", "apply", run_id, "--accept", "1")
        self.assertEqual(code, 1)
        self.assertIn("retro.issue_repo", err)

    def test_only_infra_rows_returns_cleanly_without_model_call(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "infra", "note": "timeout"},
        ])
        with mock.patch.object(digest, "call_model") as cm:
            code, out, err = run_cli("retro", "run", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("no quality runs", out)
        cm.assert_not_called()

