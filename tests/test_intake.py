import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import cli, intake, sources, store
from factory.store import FactoryError

TITLE = "Checkout button does nothing"
STEPS = "1. open the cart\n2. tap checkout"
JAM = "https://jam.dev/c/abc123"
MARKER = "factory-sweep: team-chat:" + intake._slug(TITLE)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


def issue(number, title, body="", state="open"):
    return {"number": number, "title": title, "body": body, "state": state,
            "state_reason": None, "closed_at": None}


def file_args(**kw):
    """`intake file` argv with the rules met, overridable field by field ("" drops a flag)."""
    fields = {"--product": "acme", "--title": TITLE, "--steps": STEPS, "--jam": JAM,
              "--affected": "", "--source-group": "", **kw}
    args = ["intake", "file"]
    for flag, value in fields.items():
        if value:
            args += [flag, value]
    return args


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.issue_rows, self.calls = [], []
        for name, value in (("gh_json", mock.Mock(side_effect=lambda *a, **k: self.issue_rows)),
                            ("run", mock.Mock(side_effect=self._gh))):
            patcher = mock.patch.object(sources, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ok("intake", "config", "set", "repos.acme", "acme/app")

    def _gh(self, *argv):
        self.calls.append(argv)
        if argv[:3] == ("gh", "issue", "create"):
            return "https://github.com/acme/app/issues/42"
        return ""

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, _, err = run(*argv)
        self.assertEqual(code, 1, err)
        return err

    def created(self):
        return [c for c in self.calls if c[:3] == ("gh", "issue", "create")]

    def labels(self):
        """Every label name this run created or attached, wherever it appears in a gh argv."""
        out = []
        for c in self.calls:
            if c[:3] == ("gh", "label", "create"):
                out.append(c[3])
            out += [c[i + 1] for i, arg in enumerate(c) if arg == "--label"]
        return out


class FileTest(Base):
    def test_files_with_the_expected_argv_and_body(self):
        obj = self.ok(*file_args(**{"--affected": "the cart page", "--source-group": "whatsapp"}))
        self.assertTrue(obj["filed"])
        self.assertEqual((obj["repo"], obj["number"]), ("acme/app", 42))
        self.assertEqual(len(self.created()), 1)
        argv = self.created()[0]
        self.assertEqual(argv[:8], ("gh", "issue", "create", "--repo", "acme/app", "--title", TITLE, "--body"))
        body = argv[8]
        self.assertEqual(argv[9:], ("--label", "intake", "--label", "source:team-chat"))
        self.assertIn("Product: `acme`", body)
        self.assertIn("Affected: `the cart page`", body)
        self.assertIn("Reported in: whatsapp", body)
        self.assertIn("Recording: https://jam.dev/c/abc123", body)
        self.assertIn("Steps:", body)
        self.assertIn("1. open the cart\n2. tap checkout", body)
        self.assertEqual(body.splitlines()[-1], MARKER)
        self.assertEqual(obj["labels"], ["intake", "source:team-chat"])
        self.assertEqual(set(self.labels()), {"intake", "source:team-chat"})

    def test_title_needs_eight_characters(self):
        err = self.fails(*file_args(**{"--title": "Broken"}))
        self.assertIn("at least 8 characters", err)
        self.assertEqual(self.created(), [])

    def test_product_must_be_a_configured_key(self):
        err = self.fails(*file_args(**{"--product": "other"}))
        self.assertIn("product 'other' is not configured", err)
        self.assertIn("factory intake config set repos.other owner/repo", err)
        self.assertEqual(self.created(), [])

    def test_steps_need_two_numbered_lines(self):
        err = self.fails(*file_args(**{"--steps": "open the cart then tap checkout"}))
        self.assertIn("2 or more numbered lines", err)
        err = self.fails(*file_args(**{"--steps": "1. open the cart"}))
        self.assertIn("2 or more numbered lines", err)
        self.assertEqual(self.created(), [])
        # 1) ... 2) ... is accepted too
        self.assertTrue(self.ok(*file_args(**{"--steps": "1) open the cart\n2) tap checkout"}))["filed"])

    def test_missing_flags_name_the_question(self):
        self.assertIn("missing --title", self.fails(*file_args(**{"--title": ""})))
        self.assertIn("missing --steps", self.fails(*file_args(**{"--steps": ""})))
        self.assertIn("missing --product", self.fails(*file_args(**{"--product": ""})))
        self.assertIn("missing --jam", self.fails(*file_args(**{"--jam": ""})))

    def test_steps_typed_on_one_line_are_split_into_steps(self):
        obj = self.ok(*file_args(**{"--steps": "1. open the cart 2. tap checkout"}))
        self.assertTrue(obj["filed"])
        self.assertIn("1. open the cart\n2. tap checkout", self.created()[0][8])

    def test_a_copied_jam_link_may_carry_a_query_or_fragment(self):
        for url in (JAM + "?utm_source=chat", JAM + "#t=12"):
            with self.subTest(url=url):
                self.calls.clear()
                self.ok(*file_args(**{"--jam": url}))
                self.assertIn("Recording: " + JAM + "\n", self.created()[0][8])

    def test_one_line_steps_split_only_on_the_next_number(self):
        self.assertEqual(intake._numbered_lines("1. open the app on iOS 17. 2. tap pay"),
                         "1. open the app on iOS 17.\n2. tap pay")
        self.assertEqual(intake._numbered_lines("1. open it 2. tap pay 3. see the error"),
                         "1. open it\n2. tap pay\n3. see the error")
        self.assertEqual(intake._numbered_lines("1. a\n2. b"), "1. a\n2. b")  # already lines: untouched
        self.assertEqual(intake._numbered_lines("it broke after version 2. shipped"),
                         "it broke after version 2. shipped")  # no step 1: not steps

    def test_a_newline_after_the_jam_link_does_not_survive(self):
        self.ok(*file_args(**{"--jam": JAM + "\n#x"}))
        self.assertIn("Recording: " + JAM + "\n\nSteps:", self.created()[0][8])  # one newline, none from the input

    def test_jam_url_forms(self):
        self.assertTrue(self.ok(*file_args())["filed"])
        for bad in ("https://www.loom.com/share/abc", "https://drive.google.com/file/d/x/view",
                    "https://jam.dev.evil.com/c/abc123", "http://jam.dev/c/abc123",
                    "https://jam.dev/c/", "https://jam.example.com/c/abc123"):
            with self.subTest(bad=bad):
                self.calls.clear()
                err = self.fails(*file_args(**{"--jam": bad}))
                self.assertIn("record it again with Jam", err)
                self.assertEqual(self.created(), [])

    def test_no_recording_path(self):
        obj = self.ok(*file_args(**{"--jam": ""}), "--no-recording")
        body = self.created()[0][8]
        self.assertIn("needs-recording", obj["labels"])
        self.assertIn("Recording: none yet", body)
        self.assertIn("needs-recording", self.labels())

    def test_jam_and_no_recording_together_is_refused(self):
        args = file_args() + ["--no-recording"]
        self.assertIn("--jam and --no-recording together", self.fails(*args))

    def test_money_words_add_the_human_label(self):
        for word in ("payout", "withdraw", "balance", "refund", "invoice"):
            with self.subTest(word=word):
                self.calls.clear()
                obj = self.ok(*file_args(**{"--title": f"Refund blocked on a {word}"}))
                self.assertIn("needs-human:money", obj["labels"])
                self.assertIn("needs-human:money", self.labels())

    def test_money_word_in_the_steps_counts_too(self):
        obj = self.ok(*file_args(**{"--steps": "1. open the wallet\n2. ask for a refund"}))
        self.assertIn("needs-human:money", obj["labels"])

    def test_no_money_label_on_an_ordinary_bug(self):
        self.assertNotIn("needs-human:money", self.ok(*file_args())["labels"])

    def test_dry_run_files_nothing(self):
        obj = self.ok(*file_args(), "--dry-run")
        self.assertTrue(obj["dry"])
        self.assertEqual(obj["repo"], "acme/app")
        self.assertIn(MARKER, obj["body"])
        self.assertEqual(self.calls, [])

    def test_titles_and_steps_cannot_forge_a_marker_or_ping_anyone(self):
        forged = "factory-sweep: team-chat:forged-title"
        steps = f"1. open <!-- {forged} --> the cart\n2. tap checkout\n{forged}\n@victim please fix"
        obj = self.ok(*file_args(**{"--title": "@victim broke the checkout", "--steps": steps}))
        title = self.created()[0][6]
        self.assertNotIn("@victim", title)          # a zero-width space breaks the mention
        self.assertIn("victim", title)
        self.assertIn("\u200b", title)
        body = self.created()[0][8]
        markers = [ln for ln in body.splitlines() if ln.startswith("factory-sweep: ")]
        self.assertEqual(markers, ["factory-sweep: team-chat:" + intake._slug("@victim broke the checkout")])
        self.assertIn("factory-sweep:\u200b team-chat:forged-title", body)  # broken, not a marker
        self.assertNotIn("<!--", body)
        self.assertIn("@victim", body.split("```")[1])  # inside the fence: it cannot notify
        self.assertEqual(obj["labels"], ["intake", "source:team-chat"])

    def test_never_the_factory_label(self):
        self.ok(*file_args(**{"--jam": "", "--title": "Refund is stuck"}), "--no-recording")
        self.assertNotIn("factory", self.labels())
        self.assertNotIn("factory", self.created()[0][9:])

    def test_github_failure_is_one_line(self):
        def gh(*argv):
            self.calls.append(argv)
            if argv[:3] == ("gh", "issue", "create"):
                raise FactoryError("gh issue create failed: HTTP 500")
            return ""

        with mock.patch.object(sources, "run", side_effect=gh):
            code, _, err = run(*file_args())
        self.assertEqual(code, 1)
        self.assertEqual(err, "factory: error: gh issue create failed: HTTP 500\n")

    def test_listing_failure_files_nothing(self):
        with mock.patch.object(sources, "gh_json", side_effect=FactoryError("gh: HTTP 502")):
            err = self.fails(*file_args())
        self.assertIn("HTTP 502", err)
        self.assertEqual(self.created(), [])


class DuplicateTest(Base):
    def test_duplicate_by_marker(self):
        self.issue_rows = [issue(9, "Cart is slow", "some body\n\n" + MARKER)]
        obj = self.ok(*file_args())
        self.assertFalse(obj["filed"])
        self.assertEqual(obj["duplicates"], [{"number": 9, "title": "Cart is slow"}])
        self.assertEqual(self.created(), [])

    def test_a_marker_quoted_in_the_middle_does_not_match(self):
        self.issue_rows = [issue(9, "Cart is slow", MARKER + "\n\nnot the marker line")]
        self.assertTrue(self.ok(*file_args())["filed"])

    def test_duplicate_by_title_ignores_punctuation(self):
        self.issue_rows = [issue(12, "Checkout button does nothing!", "1. a\n2. b")]
        self.assertFalse(self.ok(*file_args())["filed"])

    def test_duplicate_by_title_ignores_case_and_spacing(self):
        self.issue_rows = [issue(12, "  checkout   BUTTON does nothing ", "1. a\n2. b")]
        obj = self.ok(*file_args())
        self.assertFalse(obj["filed"])
        self.assertEqual([d["number"] for d in obj["duplicates"]], [12])

    def test_new_files_anyway_and_reports_the_duplicates(self):
        self.issue_rows = [issue(9, "Cart is slow",
                                 MARKER)]
        obj = self.ok(*file_args(), "--new")
        self.assertTrue(obj["filed"])
        self.assertEqual(obj["number"], 42)
        self.assertEqual([d["number"] for d in obj["duplicates"]], [9])
        self.assertEqual(len(self.created()), 1)

    def test_join_comments_the_recording_and_steps(self):
        self.issue_rows = [issue(12, TITLE, "1. a\n2. b")]
        obj = self.ok(*file_args(), "--join", "12")
        self.assertFalse(obj["filed"])
        self.assertEqual(obj["joined"], 12)
        self.assertEqual(self.created(), [])
        comment = [c for c in self.calls if c[:3] == ("gh", "issue", "comment")]
        self.assertEqual(len(comment), 1)
        argv = comment[0]
        self.assertEqual(argv[:5], ("gh", "issue", "comment", "12", "--repo"))
        self.assertEqual(argv[5], "acme/app")
        body = argv[7]
        self.assertIn("Recording: https://jam.dev/c/abc123", body)
        self.assertIn("1. open the cart\n2. tap checkout", body)

    def test_join_must_name_an_open_duplicate(self):
        self.issue_rows = [issue(12, TITLE, "1. a\n2. b"), issue(13, "Cart total is wrong")]
        self.assertIn("--join 13 is not an open duplicate", self.fails(*file_args(), "--join", "13"))
        self.assertIn("--join 999 is not an open duplicate", self.fails(*file_args(), "--join", "999"))
        self.assertEqual([c for c in self.calls if c[:3] == ("gh", "issue", "comment")], [])

    def test_join_edits_labels_before_it_comments_and_clears_needs_recording(self):
        title = "Payout amount is wrong"
        self.issue_rows = [issue(12, title, "1. a\n2. b")]
        self.ok(*file_args(**{"--title": title}), "--join", "12")
        kinds = [c[:3] for c in self.calls if c[:3] in (("gh", "issue", "edit"), ("gh", "issue", "comment"))]
        self.assertEqual(kinds, [("gh", "issue", "edit"), ("gh", "issue", "comment"), ("gh", "issue", "edit")])
        last = [c for c in self.calls if c[:3] == ("gh", "issue", "edit")][-1]
        self.assertEqual(last[3:], ("12", "--repo", "acme/app", "--remove-label", "needs-recording"))

    def test_join_works_when_the_issue_never_had_needs_recording(self):
        self.issue_rows = [issue(12, TITLE, "1. a\n2. b")]
        real = self._gh

        def gh(*argv):
            if "--remove-label" in argv:
                raise FactoryError("label not found")
            return real(*argv)
        sources.run.side_effect = gh
        self.assertEqual(self.ok(*file_args(), "--join", "12")["joined"], 12)

    def test_join_needs_a_recording(self):
        self.issue_rows = [issue(12, TITLE, "1. a\n2. b")]
        err = self.fails(*file_args(**{"--jam": ""}), "--no-recording", "--join", "12")
        self.assertIn("--join adds a recording", err)

    def test_join_keeps_the_money_label_on_the_target(self):
        title = "Payout amount is wrong"
        self.issue_rows = [issue(12, title, "1. a\n2. b")]
        self.ok(*file_args(**{"--title": title}), "--join", "12")
        edits = [c for c in self.calls if c[:3] == ("gh", "issue", "edit")]
        self.assertEqual(edits[0][3:], ("12", "--repo", "acme/app", "--add-label", "needs-human:money"))
        self.assertEqual(len(edits), 2)  # the second one clears needs-recording

    def test_join_and_new_together_is_refused(self):
        self.assertIn("--new and --join together", self.fails(*file_args(), "--new", "--join", "12"))

    def test_closed_issues_are_not_duplicates(self):
        self.issue_rows = []  # the listing asks for state=open only
        self.assertTrue(self.ok(*file_args())["filed"])


class CheckTest(Base):
    def check(self, *argv):
        return self.ok("intake", "check", *argv)

    def test_ok_when_everything_is_there(self):
        obj = self.check("--product", "acme", "--title", TITLE, "--steps", STEPS, "--jam", JAM)
        self.assertEqual(obj, {"ok": True, "missing": [], "problems": [], "duplicates": []})
        self.assertEqual(self.calls, [])

    def test_missing_fields_in_order(self):
        obj = self.check()
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["missing"], ["product", "title", "steps", "recording"])
        self.assertEqual(obj["problems"], [])

    def test_problems_are_one_line_reasons(self):
        obj = self.check("--product", "other", "--title", "Broken", "--steps", "tap it",
                         "--jam", "https://www.loom.com/share/x")
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["missing"], [])
        self.assertEqual(len(obj["problems"]), 4)
        self.assertIn("product 'other' is not configured", obj["problems"][0])
        self.assertIn("at least 8 characters", obj["problems"][1])
        self.assertIn("2 or more numbered lines", obj["problems"][2])
        self.assertIn("record it again with Jam", obj["problems"][3])

    def test_duplicates_are_reported(self):
        self.issue_rows = [issue(12, TITLE, "1. a\n2. b")]
        obj = self.check("--product", "acme", "--title", TITLE, "--steps", STEPS, "--jam", JAM)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["duplicates"], [{"number": 12, "title": TITLE}])

    def test_no_recording_satisfies_the_recording_rule(self):
        obj = self.check("--product", "acme", "--title", TITLE, "--steps", STEPS, "--no-recording")
        self.assertTrue(obj["ok"], obj)

    def test_check_files_nothing_even_with_duplicates(self):
        self.issue_rows = [issue(12, TITLE, "")]
        self.check("--product", "acme", "--title", TITLE, "--steps", STEPS, "--jam", JAM)
        self.assertEqual(self.calls, [])


class JamReadTest(Base):
    def set_jam_read(self, value='["jam-read"]'):
        self.ok("intake", "config", "set", "jam_read", value)

    def test_console_errors_and_failed_requests_kept_to_five(self):
        self.set_jam_read()
        out = json.dumps({"console_errors": [f"TypeError {i}" for i in range(8)],
                          "failed_requests": ["GET /api/pay -> 500"]})
        with mock.patch.object(intake.subprocess, "run",
                               return_value=mock.Mock(stdout=out)) as sp:
            self.assertTrue(self.ok(*file_args())["filed"])
        self.assertEqual(sp.call_args.args[0], ["jam-read", JAM])
        self.assertEqual(sp.call_args.kwargs["timeout"], 10)
        body = self.created()[0][8]
        self.assertIn("Console errors:", body)
        for i in range(5):
            self.assertIn(f"TypeError {i}", body)
        self.assertNotIn("TypeError 5", body)
        self.assertIn("Failed requests:", body)
        self.assertIn("GET /api/pay -> 500", body)
        self.assertEqual(body.splitlines()[-1], MARKER)

    def test_off_when_not_configured(self):
        with mock.patch.object(intake.subprocess, "run") as sp:
            self.ok(*file_args())
        sp.assert_not_called()

    def test_a_failure_is_ignored_and_never_blocks_filing(self):
        self.set_jam_read()
        for broken in (FileNotFoundError("no jam-read"), mock.Mock(stdout="not json")):
            with self.subTest(broken=broken):
                self.calls.clear()
                patch = (mock.patch.object(intake.subprocess, "run", side_effect=broken)
                         if isinstance(broken, Exception) else
                         mock.patch.object(intake.subprocess, "run", return_value=broken))
                with patch:
                    self.assertTrue(self.ok(*file_args())["filed"])
                self.assertNotIn("Console errors:", self.created()[0][8])

    def test_a_timeout_is_ignored(self):
        self.set_jam_read()
        with mock.patch.object(intake.subprocess, "run", side_effect=TimeoutError("slow")):
            self.assertTrue(self.ok(*file_args())["filed"])


class ConfigTest(Base):
    def test_repo_mapping_is_per_product(self):
        self.ok("intake", "config", "set", "repos.other", "acme/other")
        self.assertEqual(intake.intake()["repos"], {"acme": "acme/app", "other": "acme/other"})

    def test_bad_repo_refused(self):
        self.assertIn("use owner/repo", self.fails("intake", "config", "set", "repos.other", "acme"))

    def test_unknown_key_refused(self):
        self.assertIn("unknown intake config key", self.fails("intake", "config", "set", "bogus", "x"))

    def test_jam_read_set_and_cleared(self):
        self.ok("intake", "config", "set", "jam_read", '["jam-read", "--json"]')
        self.assertEqual(intake.intake()["jam_read"], ["jam-read", "--json"])
        self.ok("intake", "config", "set", "jam_read", "null")
        self.assertIsNone(intake.intake()["jam_read"])
        self.assertIn("JSON list", self.fails("intake", "config", "set", "jam_read", "jam-read"))

    def test_shape_check_refuses_corrupt_config(self):
        store.write("intake.json", {"repos": []})
        with self.assertRaises(FactoryError):
            intake.intake()
        store.write("intake.json", {"repos": {}, "jam_read": "jam-read"})
        with self.assertRaises(FactoryError):
            intake.intake()

    def test_config_round_trips(self):
        self.assertEqual(intake.intake(), {"repos": {"acme": "acme/app"}, "jam_read": None})


class SlugTest(unittest.TestCase):
    def test_lowercase_kebab_capped_at_40(self):
        slug = intake._slug("Payments " * 20)
        self.assertLessEqual(len(slug), 40)
        self.assertRegex(slug, r"^[a-z0-9-]+$")
        self.assertFalse(slug.startswith("-"))
        self.assertFalse(slug.endswith("-"))

    def test_a_title_without_latin_letters_gets_a_hash(self):
        one, two = intake._slug("الدفع لا يعمل"), intake._slug("الدفع لا يعمل أبدا")
        self.assertRegex(one, r"^t-[0-9a-f]{8}$")
        self.assertNotEqual(one, two)
        self.assertEqual(intake._slug("الدفع لا يعمل"), one)  # stable: the same title dedupes

    def test_long_titles_with_a_shared_prefix_get_different_slugs(self):
        prefix = "Checkout page crashes when the user taps pay on "
        self.assertNotEqual(intake._slug(prefix + "iOS"), intake._slug(prefix + "Android"))
        self.assertLessEqual(len(intake._slug(prefix + "iOS")), 40)

    def test_non_latin_titles_that_share_latin_words_get_different_slugs(self):
        self.assertNotEqual(intake._slug("الدفع لا يعمل على iOS"), intake._slug("الصورة لا تظهر على iOS"))

    def test_punctuation_does_not_make_a_new_marker(self):
        self.assertEqual(intake._slug("Pay button broken"), intake._slug("Pay button broken."))
        self.assertEqual(intake._slug("Pay button broken!!"), intake._slug("pay-button  BROKEN"))

    def test_the_same_title_gives_the_same_marker(self):
        self.assertEqual(intake._slug("Pay  link\nis broken"), intake._slug("pay link is broken"))


if __name__ == "__main__":
    unittest.main()
