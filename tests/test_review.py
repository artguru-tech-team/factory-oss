import contextlib
import io
import json
import os
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
