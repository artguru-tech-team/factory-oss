import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, digest, jobs, retro, review, secrets, sources, store, sweep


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

        def fake_call_model(cfg, prompt, api_key, system=None, job=None, max_tokens=None):
            seen_prompts.append((prompt, system, job, max_tokens))
            return {"candidates": [_cand("check", "Run unit tests in CI", [0, 1, 3])]}, 0.01, {}

        with mock.patch.object(digest, "call_model", side_effect=fake_call_model):
            summary, text = retro.run(last=4, dry=True)

        self.assertEqual(len(seen_prompts), 1)
        prompt, _, job, max_tokens = seen_prompts[0]
        self.assertEqual(job, "factory-retro")
        self.assertEqual(max_tokens, retro.MAX_TOKENS)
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

        def fake_call(cfg, prompt, api_key, system=None, job=None, max_tokens=None):
            calls.append(prompt)
            if len(calls) == 1:
                return {"candidates": [_cand("invalid-kind", "Bad", [0])]}, 0.01, {}
            return {"candidates": [_cand("check", "Good check", [0])]}, 0.01, {}

        with mock.patch.object(digest, "call_model", side_effect=fake_call):
            summary, _ = retro.run(last=20, dry=True)

        self.assertEqual(len(calls), 2)
        self.assertIn("invalid-kind", calls[1])
        self.assertEqual(summary["candidates"][0]["title"], "Good check")

    def test_bad_line_in_runs_log_is_skipped_with_one_warning(self):
        good = {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"}
        with open(self.runs_log, "w", encoding="utf-8") as f:
            f.write(json.dumps(good) + "\n")
            f.write(json.dumps(good) + " --max-lines 8\n")  # a stray flag after the object
            f.write("[1, 2]\n")  # valid JSON, not an object
            f.write(json.dumps(good) + "\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            collected = retro.collect(20)
        self.assertEqual(collected["run_count"], 2)
        self.assertEqual(err.getvalue().count("warning:"), 1)
        self.assertIn(f"{self.runs_log}", err.getvalue())
        self.assertIn("line 2, 3", err.getvalue())

    def test_runs_log_with_no_readable_line_is_an_error(self):
        with open(self.runs_log, "w", encoding="utf-8") as f:
            f.write("not json\n")
        code, _, err = run_cli("retro", "run", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("no readable line", err)

    def test_reviews_with_utc_offsets_are_ordered_by_instant(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t0", "model": "m1", "private": False, "verdict": "fail", "note": "n0"},
            {"date": "2026-11-21", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        self.write_reviews([  # 23:00 at -05:00 is 04:00Z the next day, so it is the newest
            {"repo": "acme/shop", "pr": 1, "lens": "adversarial", "model": "m", "at": "2026-11-20T23:00:00-05:00", "review": {"verdict": "clean", "findings": []}},
            {"repo": "acme/shop", "pr": 2, "lens": "adversarial", "model": "m", "at": "2026-11-21T01:00:00Z", "review": {"verdict": "clean", "findings": []}},
        ])
        with mock.patch.object(retro, "MAX_REVIEWS", 1):
            collected = retro.collect(20)
        self.assertEqual([r["pr"] for r in collected["reviews"]], [1])

    def test_prompt_keeps_only_the_newest_reviews_and_few_findings(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        findings = [{"axis": "a", "severity": "nit", "title": f"F{i}", "body": "b"} for i in range(5)]
        self.write_reviews([
            {"repo": "acme/shop", "pr": n, "lens": "adversarial", "model": "m", "at": "2026-11-20T10:00:00Z",
             "review": {"verdict": "not-clean", "findings": findings}}
            for n in range(1, retro.MAX_REVIEWS + 11)
        ])
        collected = retro.collect(20)
        self.assertEqual(len(collected["reviews"]), retro.MAX_REVIEWS)
        self.assertEqual(collected["reviews"][0]["pr"], 11)
        self.assertEqual(collected["reviews"][-1]["pr"], retro.MAX_REVIEWS + 10)
        prompt = retro.build_prompt(collected)
        self.assertIn(f"newest of {retro.MAX_REVIEWS + 10}", prompt)
        self.assertIn("F2", prompt)
        self.assertNotIn("F3", prompt)

    def test_newest_reviews_are_picked_by_stamp_and_most_severe_findings_by_severity(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        sev = ["nit", "nit", "nit", "important", "blocker"]
        findings = [{"axis": "a", "severity": v, "title": f"T-{v}-{i}", "body": "b"} for i, v in enumerate(sev)]
        rules = [f"RULE{i}" for i in range(5)]
        recs = [
            {"repo": "acme/shop", "pr": n, "lens": "adversarial", "model": "m", "at": f"2026-11-20T{10 + n // 60:02d}:{n % 60:02d}:00Z",
             "review": {"verdict": "not-clean", "findings": findings, "rules_wanted": rules}}
            for n in range(1, retro.MAX_REVIEWS + 2)
        ]
        recs.reverse()  # written newest first: file order is not chronological
        self.write_reviews(recs)
        collected = retro.collect(20)
        self.assertEqual(collected["reviews"][0]["pr"], 2)  # pr 1 is the oldest, so it is the one cut
        prompt = retro.build_prompt(collected)
        self.assertIn("T-blocker-4", prompt)
        self.assertIn("T-important-3", prompt)
        self.assertNotIn("T-nit-1", prompt)
        self.assertIn("RULE2", prompt)
        self.assertNotIn("RULE3", prompt)

    def test_cutoff_first_reply_retries_with_doubled_limit_and_succeeds(self):
        self.write_runs([
            {"date": "2026-11-20", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "fail", "note": "n1"},
        ])
        seen_limits = []

        def fake_call(cfg, prompt, api_key, system=None, job=None, max_tokens=None):
            seen_limits.append(max_tokens)
            if len(seen_limits) == 1:
                raise digest.ModelError("model reply cut off at max_tokens")
            return {"candidates": [_cand("check", "After retry", [0])]}, 0.01, {}

        with mock.patch.object(digest, "call_model", side_effect=fake_call):
            summary, _ = retro.run(last=20, dry=True)

        self.assertEqual(seen_limits, [retro.MAX_TOKENS, min(retro.MAX_TOKENS * 2, retro.MAX_TOKENS_CAP)])
        self.assertEqual(summary["candidates"][0]["title"], "After retry")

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


class RetroApplyAnsweredTest(RetroBase):
    def _seed_live_run(self, now=None):
        now = now or datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
        rows = [
            {"date": "2026-11-01", "project": "shop", "task": "t1", "model": "m1", "private": False, "verdict": "redo", "note": "missing lock"},
            {"date": "2026-11-02", "project": "shop", "task": "t2", "model": "m1", "private": False, "verdict": "fail", "note": "bad lint"},
        ]
        self.write_runs(rows)
        # Sorted by seen desc:
        # 1: Enforce lint in CI (recommend=accept)
        # 2: Keep functions short (recommend=reject)
        # 3: Point to store lock (recommend=accept)
        # 4: Remove old flag note (recommend=reject)
        # 5: Expose status check (recommend=accept)
        cands = [
            _cand("check", "Enforce lint in CI", [0, 1], "accept", "Add lint step to ci.yml", "Caught twice"),
            _cand("standard", "Keep functions short", [0, 1], "reject", "Limit to 40 lines", "Too rigid"),
            _cand("pointer", "Point to store lock", [0, 1], "accept", "Link store.lock in guide", "Forgot lock"),
            _cand("delete-rule", "Remove old flag note", [1], "reject", "Delete legacy note", "Confusing"),
            _cand("info-access", "Expose status check", [0], "accept", "Show check output", "Missing context"),
        ]
        with mock.patch.object(digest, "call_model", return_value=({"candidates": cands}, 0.01, {})):
            summary, _ = retro.run(last=20, dry=False, now=now)
        return summary["id"], summary["ask_id"]

    def _answer(self, ask_id, choice, note=""):
        store.write("answers.json", {ask_id: {"choice": choice, "note": note, "at": "2026-11-06T08:00:00Z"}})

    def test_answer_a_accepts_recommended_and_resolves(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a")

        with mock.patch.object(sweep, "ensure_labels") as m_labels, \
             mock.patch.object(sweep, "create_issue", side_effect=[201, 202, 203]) as m_issue:
            code, out, err = run_cli("retro", "apply-answered")

        self.assertEqual(code, 0, err)
        self.assertIn(run_id, out)
        self.assertIn(ask_id, out)
        m_labels.assert_called_once_with("acme/app-a", "retro")
        self.assertEqual(
            [c.args[1] for c in m_issue.call_args_list],
            ["Enforce lint in CI", "Point to store lock", "Expose status check"],
        )
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(store.inbox()["resolved"][0]["id"], ask_id)
        rejs = [r for r in store.read_lines(retro.REL) if r.get("type") == "rejection"]
        self.assertEqual({r["title"] for r in rejs}, {"Keep functions short", "Remove old flag note"})

    def test_answer_b_accepts_all_and_resolves(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "b")

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[1, 2, 3, 4, 5]) as m_issue:
            code, _, err = run_cli("retro", "apply-answered")

        self.assertEqual(code, 0, err)
        self.assertEqual(m_issue.call_count, 5)
        self.assertEqual(store.inbox()["items"], [])
        rejs = [r for r in store.read_lines(retro.REL) if r.get("type") == "rejection"]
        self.assertEqual(rejs, [])

    def test_answer_c_rejects_all_and_resolves(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "c")

        with mock.patch.object(sweep, "ensure_labels") as m_labels, \
             mock.patch.object(sweep, "create_issue") as m_issue:
            code, _, err = run_cli("retro", "apply-answered")

        self.assertEqual(code, 0, err)
        m_labels.assert_not_called()
        m_issue.assert_not_called()
        self.assertEqual(store.inbox()["items"], [])
        rejs = [r for r in store.read_lines(retro.REL) if r.get("type") == "rejection"]
        self.assertEqual(len(rejs), 5)

    def test_note_override_applies_exact_accept_and_reject(self):
        cases = [
            ("a", "accept 1,3; reject 2", [1, 3, 5], [2, 4]),
            ("a", "reject 1; accept 2, 4", [2, 3, 4, 5], [1]),
            ("b", "reject 2, 4", [1, 3, 5], [2, 4]),
            ("c", "accept 1,3", [1, 3], [2, 4, 5]),
        ]
        for idx, (choice, note, want_accept, want_reject) in enumerate(cases):
            with self.subTest(choice=choice, note=note):
                # Reset state per subtest cleanly
                self.setUp()
                run_id, ask_id = self._seed_live_run(datetime(2026, 11, 5 + idx, 9, 0, tzinfo=timezone.utc))
                self._answer(ask_id, choice, note=note)
                with mock.patch.object(sweep, "ensure_labels"), \
                     mock.patch.object(sweep, "create_issue", side_effect=list(range(10, 20))) as m_issue:
                    code, _, err = run_cli("retro", "apply-answered")
                self.assertEqual(code, 0, err)
                self.assertEqual(m_issue.call_count, len(want_accept))
                apply_rec = next(r for r in store.read_lines(retro.REL) if r.get("type") == "apply")
                self.assertEqual(apply_rec["accept"], want_accept)
                self.assertEqual(apply_rec["reject"], want_reject)
                self.assertEqual(store.inbox()["items"], [])

    def test_unparseable_note_applies_nothing_files_one_owner_item_and_does_not_resolve(self):
        for bad_note in ["only 1", "accept 99", "accept 1; reject 1", "skip #2", "accept all"]:
            with self.subTest(note=bad_note):
                self.setUp()
                run_id, ask_id = self._seed_live_run()
                self._answer(ask_id, "a", note=bad_note)

                with mock.patch.object(sweep, "ensure_labels") as m_labels, \
                     mock.patch.object(sweep, "create_issue") as m_issue:
                    code, out, err = run_cli("retro", "apply-answered")
                    code2, out2, err2 = run_cli("retro", "apply-answered")

                self.assertEqual(code, 0, err)
                self.assertEqual(code2, 0, err2)
                self.assertIn("note not understood", out)
                self.assertIn("no answered retro runs", out2)
                m_labels.assert_not_called()
                m_issue.assert_not_called()

                rows = store.read_lines(retro.REL)
                self.assertFalse(any(r.get("type") == "apply" for r in rows))
                self.assertEqual(sum(1 for r in rows if r.get("type") == "note_error"), 1)

                items = store.inbox()["items"]
                self.assertEqual(len(items), 2)
                self.assertEqual(items[0]["id"], ask_id)
                self.assertIn("Retro note not understood", items[1]["title"])
                self.assertIn("note not understood", items[1]["why"])

        # Editing the note to a valid one applies it and resolves both the ask and the error item
        self._answer(ask_id, "a", note="reject 1")
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[301, 302]):
            code3, _, err3 = run_cli("retro", "apply-answered")
        self.assertEqual(code3, 0, err3)
        self.assertEqual(store.inbox()["items"], [])

    def test_double_run_does_nothing_the_second_time(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a")

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[401, 402, 403]) as m_issue:
            code1, _, err1 = run_cli("retro", "apply-answered")
            code2, out2, err2 = run_cli("retro", "apply-answered")

        self.assertEqual(code1, 0, err1)
        self.assertEqual(code2, 0, err2)
        self.assertEqual(m_issue.call_count, 3)
        self.assertIn("no answered retro runs", out2)
        self.assertEqual(sum(1 for r in store.read_lines(retro.REL) if r.get("type") == "apply"), 1)

    def test_dry_run_and_lock_contention_do_nothing(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "b")

        with mock.patch.object(sweep, "create_issue") as m_issue:
            code, out, err = run_cli("retro", "apply-answered", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("dry run", out)
        m_issue.assert_not_called()
        self.assertEqual(len(store.inbox()["items"]), 1)

        with store.lock(".retro-apply.lock", wait=False):
            res, msg = retro.apply_answered()
        self.assertEqual(res["applied"], [])
        self.assertIn("in progress", msg)

    def test_partial_create_issue_failure_never_repeats_issues_on_retry(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "b")

        created_titles = []

        def flaky_create_issue(repo, title, body, source, labels=()):
            created_titles.append(title)
            if len(created_titles) == 3:
                raise store.FactoryError("gh rate limit exceeded")
            return 500 + len(created_titles)

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", return_value=[]), \
             mock.patch.object(sweep, "create_issue", side_effect=flaky_create_issue):
            code1, out1, _ = run_cli("retro", "apply-answered")
            code2, out2, err2 = run_cli("retro", "apply-answered")

        self.assertEqual(code1, 1)
        self.assertIn(run_id, out1)
        self.assertIn("gh rate limit exceeded", out1)
        self.assertEqual(code2, 0, err2)
        self.assertIn(f"applied {run_id}", out2)

        expected_titles = [
            "Enforce lint in CI",
            "Keep functions short",
            "Point to store lock",
            "Remove old flag note",
            "Expose status check",
        ]
        # Candidate 3 was attempted on run 1 (failed) and run 2 (succeeded); all others created once
        self.assertEqual(
            {t: created_titles.count(t) for t in expected_titles},
            {
                "Enforce lint in CI": 1,
                "Keep functions short": 1,
                "Point to store lock": 2,
                "Remove old flag note": 1,
                "Expose status check": 1,
            },
        )
        apply_rows = [r for r in store.read_lines(retro.REL) if r.get("type") == "apply"]
        self.assertEqual(len(apply_rows), 1)
        self.assertEqual([iss["number"] for iss in apply_rows[0]["issues"]], [501, 502, 504, 505, 506])
        self.assertEqual(store.inbox()["items"], [])

    def test_changed_answer_after_partial_failure_keeps_opened_issue_accepted(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "b")

        def fail_on_third(repo, title, body, source, labels=()):
            if title == "Point to store lock":
                raise store.FactoryError("gh rate limit exceeded")
            return {"Enforce lint in CI": 801, "Keep functions short": 802}[title]

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=fail_on_third):
            code1, _, _ = run_cli("retro", "apply-answered")
        self.assertEqual(code1, 1)

        # The owner changes the answer: candidate 2 already has issue #802.
        self._answer(ask_id, "c")
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", return_value=[]), \
             mock.patch.object(sweep, "create_issue") as m_issue:
            code2, out2, err2 = run_cli("retro", "apply-answered")
        self.assertEqual(code2, 0, err2)
        m_issue.assert_not_called()

        rows = store.read_lines(retro.REL)
        apply_rec = next(r for r in rows if r.get("type") == "apply")
        self.assertEqual(apply_rec["accept"], [1, 2])
        self.assertEqual(apply_rec["reject"], [3, 4, 5])
        self.assertEqual([iss["number"] for iss in apply_rec["issues"]], [801, 802])
        rejected = {r["title"] for r in rows if r.get("type") == "rejection"}
        self.assertNotIn("Enforce lint in CI", rejected)
        self.assertNotIn("Keep functions short", rejected)

    def test_huge_index_on_the_command_line_is_a_one_line_error(self):
        run_id, _ = self._seed_live_run()
        code, _, err = run_cli("retro", "apply", run_id, "--accept", "9" * 5000)
        self.assertEqual(code, 1)
        self.assertIn("bad --accept index", err)

    def test_huge_index_in_note_is_not_understood_and_does_not_crash(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a", "accept " + "9" * 5000)
        with mock.patch.object(sweep, "create_issue") as m_issue:
            code, out, err = run_cli("retro", "apply-answered")
        self.assertEqual(code, 0, err)
        self.assertIn("not understood", out)
        m_issue.assert_not_called()
        titles = [it["title"] for it in store.inbox()["items"]]
        self.assertIn(f"Retro note not understood ({run_id})", titles)

    def test_manual_apply_waits_while_the_apply_answered_cron_holds_its_lock(self):
        import threading
        run_id, _ = self._seed_live_run()
        result = {}
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[701]) as m_issue:
            with store.lock(".retro-apply.lock"):
                t = threading.Thread(target=lambda: result.update(
                    out=run_cli("retro", "apply", run_id, "--accept", "1", "--reject", "2,3,4,5")))
                t.start()
                t.join(0.5)
                self.assertTrue(t.is_alive())  # blocked on the cron's lock
                m_issue.assert_not_called()
            t.join(10)
        self.assertEqual(result["out"][0], 0, result["out"][2])
        self.assertEqual(m_issue.call_count, 1)

    def test_manual_apply_resolves_open_ask_and_note_error_items(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a", note="only 1")

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue") as m_issue:
            code1, _, err1 = run_cli("retro", "apply-answered")
        self.assertEqual(code1, 0, err1)
        m_issue.assert_not_called()
        self.assertEqual(len(store.inbox()["items"]), 2)

        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[601, 602]):
            code_manual, _, err_manual = run_cli("retro", "apply", run_id, "--accept", "1,3", "--reject", "2,4,5")
        self.assertEqual(code_manual, 0, err_manual)
        self.assertEqual(len(store.inbox()["items"]), 2)

        with mock.patch.object(sweep, "ensure_labels") as m_labels2, \
             mock.patch.object(sweep, "create_issue") as m_issue2:
            code2, out2, err2 = run_cli("retro", "apply-answered")
            code3, out3, err3 = run_cli("retro", "apply-answered")

        self.assertEqual(code2, 0, err2)
        self.assertEqual(code3, 0, err3)
        self.assertIn("already applied", out2)
        self.assertIn("no answered retro runs", out3)
        m_labels2.assert_not_called()
        m_issue2.assert_not_called()
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(len(store.inbox()["resolved"]), 2)

    def test_two_bad_notes_then_good_note_resolves_all_error_items(self):
        run_id, ask_id = self._seed_live_run()

        self._answer(ask_id, "a", note="only 1")
        code1, _, err1 = run_cli("retro", "apply-answered")
        self.assertEqual(code1, 0, err1)

        self._answer(ask_id, "a", note="skip #2")
        code2, _, err2 = run_cli("retro", "apply-answered")
        self.assertEqual(code2, 0, err2)

        self.assertEqual(len(store.inbox()["items"]), 3)

        self._answer(ask_id, "a", note="reject 1")
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[701, 702]):
            code3, _, err3 = run_cli("retro", "apply-answered")
        self.assertEqual(code3, 0, err3)
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(len(store.inbox()["resolved"]), 3)

    def test_note_override_strips_trailing_punctuation_and_spaces(self):
        cases = [
            ("a", "Accept 1, 3 and reject 2.", [1, 3, 5], [2, 4]),
            ("c", "accept 1,3;", [1, 3], [2, 4, 5]),
            ("c", "accept 1, 2, . ", [1, 2], [3, 4, 5]),
        ]
        for idx, (choice, note, want_accept, want_reject) in enumerate(cases):
            with self.subTest(choice=choice, note=note):
                self.setUp()
                _, ask_id = self._seed_live_run(datetime(2026, 11, 5 + idx, 9, 0, tzinfo=timezone.utc))
                self._answer(ask_id, choice, note=note)
                with mock.patch.object(sweep, "ensure_labels"), \
                     mock.patch.object(sweep, "create_issue", side_effect=list(range(10, 20))):
                    code, _, err = run_cli("retro", "apply-answered")
                self.assertEqual(code, 0, err)
                apply_rec = next(r for r in store.read_lines(retro.REL) if r.get("type") == "apply")
                self.assertEqual(apply_rec["accept"], want_accept)
                self.assertEqual(apply_rec["reject"], want_reject)
                self.assertEqual(store.inbox()["items"], [])

        understood, _, _, _ = retro._parse_override_note(".", 5)
        self.assertFalse(understood)

    def test_apply_error_continues_other_runs_and_exits_nonzero_without_filing_item(self):
        run1, ask1 = self._seed_live_run(datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc))
        store.write("answers.json", {ask1: {"choice": "a", "note": "", "at": "2026-11-06T08:00:00Z"}})

        self.write_runs([
            {"date": "2026-11-06", "project": "shop", "task": "t3", "model": "m1", "private": False, "verdict": "fail", "note": "missing check"},
        ])
        cands2 = [_cand("check", "Add second check", [0], "reject", "Add check", "Once")]
        with mock.patch.object(digest, "call_model", return_value=({"candidates": cands2}, 0.01, {})):
            s2, _ = retro.run(last=20, dry=False, now=datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc))
        run2, ask2 = s2["id"], s2["ask_id"]

        store.write("answers.json", {
            ask1: {"choice": "a", "note": "", "at": "2026-11-06T08:00:00Z"},
            ask2: {"choice": "c", "note": "", "at": "2026-11-13T08:00:00Z"},
        })

        cfg = config.load()
        cfg["retro"].pop("issue_repo", None)
        store.write(config.CONFIG_REL, cfg)

        code, out, _ = run_cli("retro", "apply-answered")
        self.assertEqual(code, 1)
        self.assertIn(run1, out)
        self.assertIn("retro.issue_repo", out)
        self.assertIn(f"applied {run2}", out)

        open_ids = [it["id"] for it in store.inbox()["items"]]
        self.assertEqual(open_ids, [ask1])
        self.assertEqual([it["id"] for it in store.inbox()["resolved"]], [ask2])

    def test_retry_after_a_crash_finds_the_orphan_issue_instead_of_opening_another(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a")
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sweep, "create_issue", side_effect=[11, KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):  # the process dies right after GitHub opened issue 2
                retro.apply(run_id, accept="1,2", reject="3,4,5")
        rows = store.read_lines(retro.REL)
        self.assertEqual(sum(1 for r in rows if r.get("type") == "issue_pending"), 2)
        self.assertEqual(sum(1 for r in rows if r.get("type") == "issue"), 1)

        listed = [{"number": 9, "body": f"<sub>retro-{run_id}-item-20</sub>"},  # another item: not it
                  {"number": 10, "body": "x", "pull_request": {}},
                  {"number": 12, "body": f"...\n\n<sub>retro-{run_id}-item-2</sub>"}]
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", return_value=listed) as m_list, \
             mock.patch.object(sweep, "create_issue") as m_issue:
            res, _ = retro.apply(run_id, accept="1,2", reject="3,4,5")
        m_issue.assert_not_called()
        m_list.assert_called_once()
        self.assertIn("issues?state=all", m_list.call_args.args[1])
        self.assertIn("since=", m_list.call_args.args[1])
        self.assertEqual(sorted(c["number"] for c in res["issues"]), [11, 12])

    def test_retry_with_no_orphan_on_github_opens_the_issue_once(self):
        run_id, _ = self._seed_live_run()
        with store.lock():
            store.append_line(retro.REL, {"type": "issue_pending", "run_id": run_id, "idx": 1, "date": "2026-11-05"})
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", return_value=[]), \
             mock.patch.object(sweep, "create_issue", return_value=21) as m_issue:
            retro.apply(run_id, accept="1", reject="2,3,4,5")
        self.assertEqual(m_issue.call_count, 1)
        self.assertIn(f"<sub>retro-{run_id}-item-1</sub>", m_issue.call_args.args[2])

    def test_orphan_issue_stays_accepted_when_the_answer_changed_to_reject(self):
        run_id, _ = self._seed_live_run()
        with store.lock():
            store.append_line(retro.REL, {"type": "issue_pending", "run_id": run_id, "idx": 1, "date": "2026-11-05T09:00:00Z"})
        listed = [{"number": 31, "body": f"<sub>retro-{run_id}-item-1</sub>"}]
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", return_value=listed) as m_list, \
             mock.patch.object(sweep, "create_issue", return_value=40) as m_issue:
            res, out = retro.apply(run_id, accept="2", reject="1,3,4,5")
        m_issue.assert_called_once()  # only candidate 2; candidate 1 is the orphan #31
        self.assertIn("since=2026-11-05T08:50:00Z", m_list.call_args.args[1])  # 10 minutes early
        self.assertEqual(sorted(c["number"] for c in res["issues"] if c["index"] == 1), [31])
        self.assertEqual(sorted(r["index"] for r in res["rejected"]), [3, 4, 5])
        self.assertIn("kept 1", out)

    def test_a_failed_issue_list_opens_no_duplicate(self):
        run_id, _ = self._seed_live_run()
        with store.lock():
            store.append_line(retro.REL, {"type": "issue_pending", "run_id": run_id, "idx": 1, "date": "2026-11-05T09:00:00Z"})
        with mock.patch.object(sweep, "ensure_labels"), \
             mock.patch.object(sources, "gh_json", side_effect=store.FactoryError("gh: rate limited")), \
             mock.patch.object(sweep, "create_issue") as m_issue:
            with self.assertRaises(store.FactoryError):
                retro.apply(run_id, accept="1", reject="2,3,4,5")
        m_issue.assert_not_called()

    def test_unexpected_error_in_one_run_is_recorded_and_others_still_apply(self):
        run_id, ask_id = self._seed_live_run()
        self._answer(ask_id, "a")
        with mock.patch.object(retro, "apply", side_effect=OSError("disk full")):
            code, out, _ = run_cli("retro", "apply-answered")
        self.assertEqual(code, 1)
        self.assertIn("OSError: disk full", out)

    def test_cron_and_jobs_registration(self):
        self.assertIn("retro-apply", jobs.MOVABLE)
        crontab_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "deploy", "crontab.txt")
        with open(crontab_path, encoding="utf-8") as f:
            crontab = f.read()
        self.assertIn("# factory-retro-apply", crontab)
        self.assertIn("factory job run retro-apply --every 15 --", crontab)
        self.assertIn("factory retro apply-answered", crontab)

