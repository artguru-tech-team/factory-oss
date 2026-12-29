import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import cli, review, store


VALID_SHA = "a" * 40
VALID_SHA_2 = "0123456789abcdef" * 2 + "01234567"


def valid_review(**overrides):
    data = {
        "verdict": "not-clean",
        "findings": [
            {
                "axis": "spec",
                "severity": "blocker",
                "path": "factory/cli.py",
                "line": 42,
                "title": "Missing lock around append",
                "body": "Concurrent writers can interleave partial lines without holding the store lock.",
                "evidence": "factory/cli.py:42 calls append_line outside store.lock()",
            },
            {
                "axis": "standards",
                "severity": "nit",
                "path": "README.md",
                "line": None,
                "title": "Align command summary phrasing",
                "body": "Match the neighbouring table phrasing for state files.",
                "evidence": "README.md Commands section",
            },
        ],
        "rules_wanted": ["Always wrap JSONL appends in store.lock()"],
    }
    data.update(overrides)
    return data


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ReviewValidationTest(unittest.TestCase):
    def test_valid_not_clean_and_clean_with_nit(self):
        rev = valid_review()
        self.assertEqual(review.validate_review(rev), rev)

        clean_empty = {"verdict": "clean", "findings": [], "rules_wanted": []}
        self.assertEqual(review.validate_review(clean_empty), clean_empty)

        clean_nit = valid_review(
            verdict="clean",
            findings=[
                {
                    "axis": "standards",
                    "severity": "nit",
                    "path": "factory/review.py",
                    "line": 1,
                    "title": "x" * 120,
                    "body": "Minor wording suggestion.",
                    "evidence": "line 1",
                }
            ],
        )
        self.assertEqual(review.validate_review(clean_nit), clean_nit)

    def test_rejects_bad_shapes_and_fields(self):
        cases = [
            ([], "review"),
            ({"verdict": "clean", "findings": []}, "rules_wanted"),
            ({**valid_review(), "extra": 1}, "extra"),
            (valid_review(verdict="maybe"), "verdict"),
            (valid_review(findings="none"), "findings"),
            (valid_review(findings=[{**valid_review()["findings"][0], "extra": 1}]), "findings[0].extra"),
            (valid_review(findings=[{k: v for k, v in valid_review()["findings"][0].items() if k != "evidence"}]), "findings[0].evidence"),
            (valid_review(findings=[{**valid_review()["findings"][0], "axis": "style"}]), "findings[0].axis"),
            (valid_review(findings=[{**valid_review()["findings"][0], "severity": "warn"}]), "findings[0].severity"),
            (valid_review(findings=[{**valid_review()["findings"][0], "path": "   "}]), "findings[0].path"),
            (valid_review(findings=[{**valid_review()["findings"][0], "line": 0}]), "findings[0].line"),
            (valid_review(findings=[{**valid_review()["findings"][0], "line": True}]), "findings[0].line"),
            (valid_review(findings=[{**valid_review()["findings"][0], "title": ""}]), "findings[0].title"),
            (valid_review(findings=[{**valid_review()["findings"][0], "title": "x" * 121}]), "findings[0].title"),
            (valid_review(findings=[{**valid_review()["findings"][0], "body": ""}]), "findings[0].body"),
            (valid_review(findings=[{**valid_review()["findings"][0], "evidence": ""}]), "findings[0].evidence"),
            (valid_review(rules_wanted="rule"), "rules_wanted"),
            (valid_review(rules_wanted=[""]), "rules_wanted[0]"),
            (valid_review(verdict="clean"), "verdict"),
            (
                valid_review(
                    verdict="clean",
                    findings=[{**valid_review()["findings"][0], "severity": "important"}],
                ),
                "verdict",
            ),
        ]
        for payload, expected_field in cases:
            with self.subTest(expected_field=expected_field):
                with self.assertRaises(store.FactoryError) as ctx:
                    review.validate_review(payload)
                self.assertIn(expected_field, str(ctx.exception))


class ReviewPathNullTest(unittest.TestCase):
    def test_finding_without_a_file_has_null_path(self):
        data = valid_review()
        data["findings"][0]["path"] = None
        data["findings"][0]["line"] = None
        self.assertIsNone(review.validate_review(data)["findings"][0]["path"])


class ReviewCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def write_review_file(self, data, name="review.json"):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as f:
            if isinstance(data, str):
                f.write(data)
            else:
                json.dump(data, f)
        return p

    def test_record_and_list_text_and_json(self):
        p1 = self.write_review_file(valid_review(), "r1.json")
        code, out, err = cli_run(
            "review", "record", "acme/app#12", VALID_SHA,
            "--lens", "adversarial", "--model", "claude-opus", "--file", p1,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "ok: review recorded (adversarial, not-clean, 2 findings)")

        log_path = store.path("reviews.jsonl")
        self.assertTrue(os.path.exists(log_path))
        self.assertEqual(os.stat(log_path).st_mode & 0o777, 0o600)

        p2 = self.write_review_file({"verdict": "clean", "findings": [], "rules_wanted": []}, "r2.json")
        code, out, err = cli_run(
            "--json", "review", "record", "acme/web#7", VALID_SHA_2,
            "--lens", "security", "--model", "gpt-5", "--file", p2,
        )
        self.assertEqual(code, 0, err)
        rec = json.loads(out)
        self.assertEqual(rec["repo"], "acme/web")
        self.assertEqual(rec["pr"], 7)
        self.assertEqual(rec["sha"], VALID_SHA_2)
        self.assertEqual(rec["lens"], "security")
        self.assertEqual(rec["model"], "gpt-5")
        self.assertTrue(rec["at"].endswith("Z"))
        self.assertEqual(rec["review"]["verdict"], "clean")

        # List all newest last
        code, out, err = cli_run("review", "list", "--json")
        self.assertEqual(code, 0, err)
        items = json.loads(out)
        self.assertEqual(len(items), 2)
        self.assertEqual([x["pr"] for x in items], [12, 7])

        code, out, err = cli_run("review", "list")
        self.assertEqual(code, 0, err)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("acme/app#12", lines[0])
        self.assertIn("acme/web#7", lines[1])

    def test_list_filters_and_empty(self):
        code, out, err = cli_run("review", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "no reviews")

        p1 = self.write_review_file(valid_review(), "r1.json")
        p2 = self.write_review_file({"verdict": "clean", "findings": [], "rules_wanted": []}, "r2.json")
        p3 = self.write_review_file({"verdict": "clean", "findings": [], "rules_wanted": []}, "r3.json")
        self.assertEqual(cli_run("review", "record", "acme/app#10", VALID_SHA, "--lens", "spec", "--model", "m1", "--file", p1)[0], 0)
        self.assertEqual(cli_run("review", "record", "acme/app#11", VALID_SHA, "--lens", "money", "--model", "m2", "--file", p2)[0], 0)
        self.assertEqual(cli_run("review", "record", "acme/api#10", VALID_SHA_2, "--lens", "privacy", "--model", "m3", "--file", p3)[0], 0)

        code, out, _ = cli_run("review", "list", "--repo", "acme/app", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([x["pr"] for x in json.loads(out)], [10, 11])

        code, out, _ = cli_run("review", "list", "--pr", "10", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([x["repo"] for x in json.loads(out)], ["acme/app", "acme/api"])

        code, out, _ = cli_run("review", "list", "--repo", "acme/api", "--pr", "10", "--json")
        self.assertEqual(code, 0)
        filtered = json.loads(out)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["lens"], "privacy")

        code, _, err = cli_run("review", "list", "--pr", "0")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("pr", err.lower())

    def test_invalid_inputs_fail_one_line_name_field_and_write_nothing(self):
        base = valid_review()
        finding = base["findings"][0]
        three_findings = [
            {**finding, "severity": "nit"},
            {**finding, "severity": "important"},
            {**finding, "severity": "bogus"},
        ]

        bad_cases = [
            ("bad_sha_short", "acme/app#1", "abc123", "adversarial", "m1", base, "sha"),
            ("bad_sha_upper", "acme/app#1", "A" * 40, "adversarial", "m1", base, "sha"),
            ("bad_pr_zero", "acme/app#0", VALID_SHA, "adversarial", "m1", base, "pr"),
            ("bad_target", "acmeapp1", VALID_SHA, "adversarial", "m1", base, "target"),
            ("unknown_lens", "acme/app#1", VALID_SHA, "vibes", "m1", base, "lens"),
            ("unknown_top_key", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "bogus": 1}, "bogus"),
            ("unknown_finding_key", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": [{**finding, "extra_k": 1}]}, "findings[0].extra_k"),
            ("bad_severity", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": three_findings}, "findings[2].severity"),
            ("clean_with_blocker", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "verdict": "clean"}, "verdict"),
            ("empty_title", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": [{**finding, "title": ""}]}, "findings[0].title"),
            ("line_zero", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": [{**finding, "line": 0}]}, "findings[0].line"),
            ("duplicate_key", "acme/app#1", VALID_SHA, "spec", "m1",
             '{"verdict": "not-clean", "verdict": "clean", "findings": [], "rules_wanted": []}', "verdict"),
            ("lone_surrogate", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": [{**finding, "title": "\ud800"}]}, "findings[0].title"),
            ("huge_body", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": [{**finding, "body": "x" * (review.MAX_TEXT_LEN + 1)}]}, "findings[0].body"),
            ("not_clean_no_findings", "acme/app#1", VALID_SHA, "spec", "m1", {**base, "findings": []}, "findings"),
        ]

        for idx, (name, target, sha, lens, model, payload, field) in enumerate(bad_cases):
            with self.subTest(name=name):
                fpath = self.write_review_file(payload, f"bad_{idx}.json")
                code, out, err = cli_run(
                    "review", "record", target, sha,
                    "--lens", lens, "--model", model, "--file", fpath,
                )
                self.assertNotEqual(code, 0)
                self.assertEqual(out, "")
                lines = err.strip().splitlines()
                self.assertEqual(len(lines), 1, err)
                self.assertIn(field, lines[0])
                self.assertFalse(os.path.exists(store.path("reviews.jsonl")))
                self.assertFalse(os.path.exists(store.path("events.jsonl")))


PATCH_OUT = "diff --git a/app.py b/app.py\nindex 1..2 100644\n@@ -1,2 +1,2 @@\n-old\n+new\n"


def _result_event(ts, text):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]}}


def _assistant_event(ts, tool_uses):
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", **tu} for tu in tool_uses],
        },
    }


class ReviewEvidenceTest(unittest.TestCase):
    def setUp(self):
        files = mock.patch.object(review, "_pr_files", side_effect=store.FactoryError("offline"))  # no GitHub in tests
        files.start()
        self.addCleanup(files.stop)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def _write_json(self, data, name):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return p

    def _write_transcript(self, events, name="transcript.jsonl"):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as f:
            for ev in events:
                if isinstance(ev, str):
                    f.write(ev + "\n")
                else:
                    f.write(json.dumps(ev) + "\n")
        return p

    def test_clean_with_diff_and_tests_has_no_flags(self):
        rev = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        tr = self._write_transcript([
            {"type": "user", "timestamp": "2026-12-01T10:00:00.000Z", "message": {"role": "user", "content": "Review PR"}},
            _assistant_event("2026-12-01T10:00:10.000Z", [
                {"name": "Bash", "input": {"command": "git diff origin/main..HEAD"}},
            ]),
            _result_event("2026-12-01T10:00:11.000Z", PATCH_OUT),
            _assistant_event("2026-12-01T10:00:45.500Z", [
                {"name": "Bash", "input": {"command": "python3 -m pytest -q tests/test_app.py"}},
            ]),
        ])
        code, out, err = cli_run(
            "review", "record", "acme/app#42", VALID_SHA,
            "--lens", "adversarial", "--model", "opus", "--file", rev, "--transcript", tr,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "ok: review recorded (adversarial, clean, 0 findings)")

        rows = review.list_reviews()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["evidence"], {
            "diff_read": True,
            "commands": 2,
            "tests_run": True,
            "duration_s": 45.5,
        })
        self.assertEqual(rows[0]["flags"], [])

        code, list_out, err = cli_run("review", "list")
        self.assertEqual(code, 0, err)
        self.assertNotIn("flags", list_out)

    def test_diff_counts_as_read_only_when_a_tool_output_showed_a_patch(self):
        numbered = "".join(f"{n:>6}\t{line}\n" for n, line in enumerate(PATCH_OUT.splitlines(), 1))
        for label, tool, output, exp in [
            ("git diff", {"name": "Bash", "input": {"command": "git diff origin/main...HEAD"}}, PATCH_OUT, True),
            ("hunk only", {"name": "Bash", "input": {"command": "git show HEAD"}}, "@@ -10 +10,3 @@ def f():\n", True),
            ("stat then patch", {"name": "Bash", "input": {"command": "git diff --stat -p"}},
             " app.py | 2 +-\n" + PATCH_OUT, True),
            ("Read of a patch", {"name": "Read", "input": {"file_path": "/tmp/pr-42.diff"}}, numbered, True),
            ("colored", {"name": "Bash", "input": {"command": "git diff --color=always"}},
             "\x1b[1mdiff --git a/x b/x\x1b[m\n\x1b[36m@@ -1 +1 @@\x1b[m\n", True),
            ("merge", {"name": "Bash", "input": {"command": "git show MERGE"}},
             "diff --cc app.py\n@@@ -1,2 -1,2 +1,3 @@@\n", True),
            ("to /dev/null", {"name": "Bash", "input": {"command": "git diff > /dev/null"}}, "", False),
            ("counted", {"name": "Bash", "input": {"command": "git diff | wc -l"}}, "12\n", False),
            ("to a file", {"name": "Bash", "input": {"command": "git diff --output=/tmp/x"}}, "", False),
            ("stat only", {"name": "Bash", "input": {"command": "git diff --stat"}}, " app.py | 2 +-\n", False),
            ("quoted in prose", {"name": "Read", "input": {"file_path": "/repo/README.md"}},
             "     1\tRun git diff and look for diff --git headers.\n", False),
        ]:
            with self.subTest(label=label):
                tr = self._write_transcript([
                    _assistant_event("2026-12-01T10:00:00.000Z", [tool]),
                    _result_event("2026-12-01T10:00:01.000Z", output),
                ], "out.jsonl")
                self.assertEqual(review._read_transcript_evidence(tr)["diff_read"], exp)
        list_result = {"type": "user", "timestamp": "2026-12-01T10:00:01.000Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": [{"type": "text", "text": PATCH_OUT}]}]}}
        tr = self._write_transcript([_assistant_event("2026-12-01T10:00:00.000Z", [
            {"name": "Bash", "input": {"command": "gh pr diff 7"}}]), list_result], "list.jsonl")
        self.assertTrue(review._read_transcript_evidence(tr)["diff_read"])

    def test_a_patch_counts_only_when_it_names_a_file_of_this_pr(self):
        rev = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        tr = self._write_transcript([
            _assistant_event("2026-12-01T10:00:00.000Z", [{"name": "Bash", "input": {"command": "cat old.patch"}}]),
            _result_event("2026-12-01T10:00:01.000Z", PATCH_OUT),  # a patch of app.py
        ])
        for files, exp in [([{"filename": "app.py"}], True),
                           ([{"filename": "src/new.py", "previous_filename": "app.py"}], True),
                           ([{"filename": "other.py"}], False)]:
            with self.subTest(files=files), mock.patch.object(review, "_pr_files", return_value=files):
                entry = review.record("acme/app#42", VALID_SHA, "adversarial", "opus", rev, transcript_path=tr)
                self.assertEqual(entry["evidence"]["diff_read"], exp)
                self.assertNotIn("_patch_paths", entry["evidence"])
                self.assertEqual("no_diff_read" in entry["flags"], not exp)

    def test_patch_names_with_spaces_quotes_or_other_prefixes_match_the_pr_files(self):
        rev = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        outs = {
            "space": "diff --git a/my app.py b/my app.py\n--- a/my app.py\n+++ b/my app.py\n@@ -1 +1 @@\n-a\n+b\n",
            "quoted": 'diff --git "a/my\\303\\251 app.py" "b/my\\303\\251 app.py"\n--- "a/my\\303\\251 app.py"\n'
                      '+++ "b/my\\303\\251 app.py"\n@@ -1 +1 @@\n-a\n+b\n',
            "mnemonic": "diff --git i/my app.py w/my app.py\n--- i/my app.py\n+++ w/my app.py\n@@ -1 +1 @@\n-a\n+b\n",
            "hunk-only": "@@ -1 +1 @@\n-a\n+b\n",
        }
        names = {"space": "my app.py", "quoted": "my\u00e9 app.py", "mnemonic": "my app.py", "hunk-only": "my app.py"}
        for key, out in outs.items():
            tr = self._write_transcript([
                _assistant_event("2026-12-01T10:00:00.000Z", [{"name": "Bash", "input": {"command": "gh pr diff 42"}}]),
                _result_event("2026-12-01T10:00:01.000Z", out),
            ], f"{key}.jsonl")
            with self.subTest(key), mock.patch.object(review, "_pr_files", return_value=[{"filename": names[key]}]):
                entry = review.record("acme/app#42", VALID_SHA, "adversarial", "opus", rev, transcript_path=tr)
                self.assertTrue(entry["evidence"]["diff_read"])

    def test_clean_without_tests_is_flagged_unless_exempt_lens(self):
        rev = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        tr_diff_read = self._write_transcript([
            _assistant_event("2026-12-01T10:00:00.000Z", [
                {"name": "Read", "input": {"file_path": "/tmp/pr-42.diff"}},
            ]),
            _result_event("2026-12-01T10:00:01.000Z", PATCH_OUT),
            _assistant_event("2026-12-01T10:00:12.000Z", [
                {"name": "Read", "input": {"file_path": "/repo/app.py"}},
            ]),
        ], "diff_only.jsonl")

        # Non-exempt lens with diff read via Read tool but 0 Bash commands -> no_tests flag
        code, out, err = cli_run(
            "review", "record", "acme/app#1", VALID_SHA,
            "--lens", "adversarial", "--model", "opus", "--file", rev, "--transcript", tr_diff_read,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("[flags: no_tests]", out)

        for lens in ("security", "privacy", "hygiene"):
            with self.subTest(lens=lens):
                code, out, err = cli_run(
                    "--json", "review", "record", "acme/app#2", VALID_SHA,
                    "--lens", lens, "--model", "opus", "--file", rev, "--transcript", tr_diff_read,
                )
                self.assertEqual(code, 0, err)
                rec = json.loads(out)
                self.assertEqual(rec["evidence"]["commands"], 0)
                self.assertTrue(rec["evidence"]["diff_read"])
                self.assertEqual(rec["flags"], [])

        # Non-exempt lens with neither diff nor commands -> both flags shown in record and list
        tr_empty = self._write_transcript([
            _assistant_event("2026-12-01T10:00:00.000Z", [
                {"name": "Read", "input": {"file_path": "/repo/src/main.py"}},
            ]),
        ], "no_diff_no_cmd.jsonl")
        code, out, err = cli_run(
            "review", "record", "acme/app#3", VALID_SHA,
            "--lens", "adversarial", "--model", "opus", "--file", rev, "--transcript", tr_empty,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("[flags: no_diff_read, no_tests]", out)

        code, list_out, err = cli_run("review", "list")
        self.assertEqual(code, 0, err)
        lines = list_out.strip().splitlines()
        self.assertIn("flags: no_tests", lines[0])
        self.assertIn("flags: no_diff_read,no_tests", lines[-1])

    def test_coupling_and_spec_require_diff_and_tests(self):
        for lens in ("coupling", "spec"):
            for diff_read, tests_run, expected in (
                (False, False, ["no_diff_read", "no_tests"]),
                (True, False, ["no_tests"]),
                (False, True, ["no_diff_read"]),
                (True, True, []),
            ):
                with self.subTest(lens=lens, diff_read=diff_read, tests_run=tests_run):
                    evidence = {"diff_read": diff_read, "tests_run": tests_run}
                    self.assertEqual(review._review_flags("clean", lens, evidence), expected)

    def test_missing_transcript_stores_null_evidence_and_flags_clean(self):
        rev_clean = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        code, out, err = cli_run(
            "--json", "review", "record", "acme/app#9", VALID_SHA,
            "--lens", "coupling", "--model", "opus", "--file", rev_clean,
        )
        self.assertEqual(code, 0, err)
        rec = json.loads(out)
        self.assertIsNone(rec["evidence"])
        self.assertEqual(rec["flags"], ["no_evidence"])

        # Exempt lens with missing transcript is flagged the same way
        code, out, err = cli_run(
            "--json", "review", "record", "acme/app#10", VALID_SHA,
            "--lens", "security", "--model", "opus", "--file", rev_clean,
        )
        self.assertEqual(code, 0, err)
        rec = json.loads(out)
        self.assertIsNone(rec["evidence"])
        self.assertEqual(rec["flags"], ["no_evidence"])

        # not-clean with missing transcript stores evidence: null and no flags
        rev_bad = self._write_json(valid_review(), "bad.json")
        code, out, err = cli_run(
            "--json", "review", "record", "acme/app#11", VALID_SHA,
            "--lens", "adversarial", "--model", "opus", "--file", rev_bad,
        )
        self.assertEqual(code, 0, err)
        rec = json.loads(out)
        self.assertIsNone(rec["evidence"])
        self.assertEqual(rec["flags"], [])

    def test_command_detection_and_malformed_lines(self):
        for cmd, exp_test in [
            ("git -C /tmp/repo show abc123", False),
            ("gh -R acme/app pr diff 7", False),
            ("python3 -m unittest discover", True),
            ("npx vitest run", True),
            ("jest --runInBand", True),
            ("npm test", True),
            ("npm run test -- --watch=false", True),
            ("node --test tests/unit.mjs", True),
            ("go test ./...", True),
            ("cargo test", True),
            ("grep -rn pytest factory/", False),
            ("cd repo && timeout 600 python3 -m pytest -q", True),
            ("echo git diff", False),
        ]:
            with self.subTest(cmd=cmd):
                tr = self._write_transcript([
                    "not-json",
                    _assistant_event("2026-12-01T10:00:00.000Z", [{"name": "Bash", "input": {"command": cmd}}]),
                ], "cmd.jsonl")
                ev = review._read_transcript_evidence(tr)
                self.assertFalse(ev["diff_read"])  # a command alone, with no patch in any output
                self.assertEqual(ev["tests_run"], exp_test)
                self.assertEqual(ev["commands"], 1)
                self.assertEqual(ev["duration_s"], 0.0)

        empty_tr = self._write_transcript(["", "   "], "empty.jsonl")
        self.assertIsNone(review._read_transcript_evidence(empty_tr))

    def test_unrecognised_or_empty_transcript_records_no_evidence(self):
        rev_clean = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        empty_tr = self._write_transcript(["", "   "], "empty_clean.jsonl")
        codex_tr = self._write_transcript([
            {"timestamp": "2026-12-01T10:00:00.000Z", "type": "response_item", "payload": {"type": "message"}},
            {"timestamp": "2026-12-01T10:00:05.000Z", "type": "response_item", "payload": {"type": "function_call", "name": "shell"}},
        ], "codex_rollout.jsonl")

        for idx, (label, tr) in enumerate([("empty", empty_tr), ("codex", codex_tr)]):
            with self.subTest(label=label):
                code, out, err = cli_run(
                    "--json", "review", "record", f"acme/app#{20 + idx}", VALID_SHA,
                    "--lens", "adversarial", "--model", "opus", "--file", rev_clean, "--transcript", tr,
                )
                self.assertEqual(code, 0, err)
                rec = json.loads(out)
                self.assertIsNone(rec["evidence"])
                self.assertEqual(rec["flags"], ["no_evidence"])

    def test_unreadable_transcript_fails_one_line_and_writes_nothing(self):
        rev = self._write_json({"verdict": "clean", "findings": [], "rules_wanted": []}, "clean.json")
        missing = os.path.join(self.tmp.name, "does-not-exist.jsonl")
        code, out, err = cli_run(
            "review", "record", "acme/app#1", VALID_SHA,
            "--lens", "adversarial", "--model", "opus", "--file", rev, "--transcript", missing,
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("transcript", err)
        self.assertFalse(os.path.exists(store.path("reviews.jsonl")))


if __name__ == "__main__":
    unittest.main()
