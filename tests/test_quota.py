"""Tests for per-account quota read from the host app's cache files (read-only)."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, quota, serve

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
FINGERPRINT = "fp_never_printed_9f2c1a"


def iso(dt):
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def window(label, used, resets=None):
    w = {"label": label, "usedPercent": used}
    if resets is not None:
        w["resetsAt"] = resets
    return w


class QuotaBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "caches")
        os.makedirs(self.dir)
        p = mock.patch.dict(os.environ, {"FACTORY_T3_CACHE_DIR": self.dir, "FACTORY_HOME": os.path.join(self.tmp.name, "home")})
        p.start()
        self.addCleanup(p.stop)

    def write(self, stem, windows=None, checked=None, enabled=True, name=None, driver="antigravity", **extra):
        """One cache file. `checked` is an ISO string; the default is this minute."""
        d = {"instanceId": stem,
             "displayName": name or stem,
             "driver": driver,
             "enabled": enabled,
             "credentialFingerprint": FINGERPRINT,
             "auth": {"token": FINGERPRINT},
             "models": [{"slug": "gemini-3.8-flash-high", "isDefault": True}, {"slug": "claude-sonnet"}, {"slug": "claude-fable"}],
             "usageLimits": {"checkedAt": checked or iso(datetime.now(timezone.utc)),
                             "credentialFingerprint": FINGERPRINT,  # where the host really keeps it
                             "windows": windows or []}}
        d.update(extra)
        with open(os.path.join(self.dir, f"{stem}.json"), "w", encoding="utf-8") as f:
            json.dump(d, f)

    def rows(self, now=NOW):
        return quota.accounts(now)

    def families(self, now=NOW):
        return {r["id"]: r["families"] for r in self.rows(now)}


class FamilyTest(QuotaBase):
    def test_split_by_label(self):
        self.write("acct_1", checked=iso(NOW), windows=[
            window("Gemini · 5-hour", 0.0),
            window("Claude & GPT (shared) · Weekly", 100.0, iso(NOW + timedelta(days=2))),
            window("Gemini · Weekly", 8.2, iso(NOW + timedelta(days=4)))])
        fams = self.families()["acct_1"]
        self.assertEqual(set(fams), {"gemini", "claude-gpt"})
        self.assertEqual(fams["gemini"], {"left": 91.8, "window": "Gemini · Weekly",
                                          "resetsAt": iso(NOW + timedelta(days=4)), "out": False, "source": "t3"})
        self.assertEqual(fams["claude-gpt"]["left"], 0.0)
        self.assertEqual(fams["claude-gpt"]["window"], "Claude & GPT (shared) · Weekly")
        self.assertTrue(fams["claude-gpt"]["out"])

    def test_a_family_is_decided_by_its_highest_window(self):
        self.write("acct_1", checked=iso(NOW), windows=[
            window("Gemini · 5-hour", 40.0, iso(NOW + timedelta(hours=3))),
            window("Gemini · Weekly", 75.0, iso(NOW + timedelta(days=4)))])
        gem = self.families()["acct_1"]["gemini"]
        self.assertEqual((gem["left"], gem["window"]), (25.0, "Gemini · Weekly"))
        self.assertEqual(gem["resetsAt"], iso(NOW + timedelta(days=4)))

    def test_a_label_with_neither_family_is_all(self):
        self.write("acct_1", checked=iso(NOW), windows=[window("Weekly", 55.0, iso(NOW + timedelta(days=2)))])
        self.assertEqual(set(self.families()["acct_1"]), {"all"})
        self.assertEqual(self.families()["acct_1"]["all"]["left"], 45.0)

    def test_model_family(self):
        for slug, fam in [("gemini-3.8-flash-high", "gemini"), ("claude-opus-5", "claude-gpt"),
                          ("claude-sonnet-5", "claude-gpt"), ("claude-haiku-4-5", "claude-gpt"),
                          ("openai/gpt-5", "claude-gpt"), ("opencode/beam-free", "all"), ("", "all")]:
            self.assertEqual(quota.family_of(slug), fam, slug)


class OutTest(QuotaBase):
    def test_one_family_out_is_not_the_account_out(self):
        # the bug this command exists for: claude-gpt at 100% said the whole account was out
        self.write("acct_1", checked=iso(NOW), windows=[
            window("Gemini · Weekly", 1.0, iso(NOW + timedelta(days=4))),
            window("Claude & GPT (shared) · Weekly", 100.0, iso(NOW + timedelta(days=2)))])
        row = self.rows()[0]
        self.assertFalse(row["stale"])
        self.assertFalse(row["families"]["gemini"]["out"])
        self.assertTrue(row["families"]["claude-gpt"]["out"])
        self.assertEqual(quota.free("gemini", NOW), ["acct_1"])
        self.assertEqual(quota.free("claude-gpt", NOW), [])

    def test_out_is_from_99_used(self):
        self.write("acct_1", checked=iso(NOW), windows=[window("Gemini · Weekly", 98.9, iso(NOW + timedelta(days=1)))])
        self.write("acct_2", checked=iso(NOW), windows=[window("Gemini · Weekly", 99.0, iso(NOW + timedelta(days=1)))])
        fams = self.families()
        self.assertFalse(fams["acct_1"]["gemini"]["out"])
        self.assertTrue(fams["acct_2"]["gemini"]["out"])
        self.assertEqual(quota.free("gemini", NOW), ["acct_1"])

    def test_a_window_reset_in_the_past_counts_as_free(self):
        # spent, but its reset time passed: the reading is old news, the window is full again
        self.write("acct_1", checked=iso(NOW), windows=[
            window("Gemini · 5-hour", 100.0, iso(NOW - timedelta(hours=1))),
            window("Gemini · Weekly", 20.0, iso(NOW + timedelta(days=4)))])
        gem = self.families()["acct_1"]["gemini"]
        self.assertEqual((gem["left"], gem["window"]), (80.0, "Gemini · Weekly"))
        self.assertFalse(gem["out"])

    def test_a_family_whose_only_window_reset_counts_as_free(self):
        self.write("acct_1", checked=iso(NOW), windows=[
            window("Claude & GPT (shared) · Weekly", 100.0, iso(NOW - timedelta(minutes=5)))])
        cg = self.families()["acct_1"]["claude-gpt"]
        self.assertEqual((cg["left"], cg["out"]), (100.0, False))
        self.assertEqual(quota.free("claude-gpt", NOW), ["acct_1"])


class StaleTest(QuotaBase):
    def test_a_stale_reading_is_never_out(self):
        self.write("acct_1", checked=iso(NOW - timedelta(hours=7)),
                   windows=[window("Gemini · Weekly", 100.0, iso(NOW + timedelta(days=2)))])
        row = self.rows()[0]
        self.assertTrue(row["stale"])
        self.assertEqual(row["checkedAt"], iso(NOW - timedelta(hours=7)))
        self.assertFalse(row["families"]["gemini"]["out"])
        self.assertEqual(quota.free("gemini", NOW), [])  # shown and flagged, but never offered as free
        self.assertIn("(stale: %s)" % iso(NOW - timedelta(hours=7)), quota.table([row]))

    def test_six_hours_is_the_line(self):
        self.write("acct_1", checked=iso(NOW - timedelta(hours=6)),
                   windows=[window("Gemini · Weekly", 10.0, iso(NOW + timedelta(days=2)))])
        self.write("acct_2", checked=iso(NOW - timedelta(hours=6, minutes=1)),
                   windows=[window("Gemini · Weekly", 10.0, iso(NOW + timedelta(days=2)))])
        stale = {r["id"]: r["stale"] for r in self.rows()}
        self.assertEqual(stale, {"acct_1": False, "acct_2": True})

    def test_no_checked_at_is_stale(self):
        self.write("acct_1", windows=[window("Gemini · Weekly", 100.0, iso(NOW + timedelta(days=2)))],
                   usageLimits={"windows": [window("Gemini · Weekly", 100.0, iso(NOW + timedelta(days=2)))]})
        row = self.rows()[0]
        self.assertTrue(row["stale"])
        self.assertIsNone(row["checkedAt"])
        self.assertFalse(row["families"]["gemini"]["out"])


class ClaudeAccountTest(QuotaBase):
    def test_a_model_scoped_window_is_its_own_family(self):
        resets = iso(NOW + timedelta(days=2))
        self.write("claudeAgent", driver="claudeAgent", checked=iso(NOW),
                   windows=[window("Weekly", 56.0, resets), window("Weekly · Fable", 100.0, resets)])
        fams = self.families()["claudeAgent"]
        self.assertEqual((fams["claude"]["left"], fams["claude"]["out"]), (44.0, False))
        self.assertTrue(fams["fable"]["out"])  # the sub-limit is out, the account is not
        self.assertEqual(quota.free("claude", NOW), ["claudeAgent"])

    def test_a_sub_limit_is_never_freer_than_the_account(self):
        resets = iso(NOW + timedelta(days=2))
        self.write("claudeAgent", driver="claudeAgent", checked=iso(NOW),
                   windows=[window("Weekly", 100.0, resets), window("Weekly · Fable", 3.0, resets)])
        self.assertTrue(self.families()["claudeAgent"]["fable"]["out"])
        self.assertEqual(quota.free("fable", NOW), [])

    def test_a_claude_account_window_is_never_an_antigravity_family(self):
        resets = iso(NOW + timedelta(days=2))
        self.write("claudeAgent", driver="claudeAgent", checked=iso(NOW),
                   windows=[window("Weekly", 10.0, resets), window("Weekly · Opus", 5.0, resets)])
        self.assertEqual(set(self.families()["claudeAgent"]), {"claude"})
        self.assertEqual(quota.free("claude-gpt", NOW), [])

    def test_an_unknown_sub_window_never_makes_the_account_out(self):
        resets = iso(NOW + timedelta(days=2))
        self.write("claudeAgent", driver="claudeAgent", checked=iso(NOW),
                   windows=[window("Weekly", 50.0, resets), window("Weekly · Sonnet", 100.0, resets)])
        fam = self.families()["claudeAgent"]["claude"]
        self.assertEqual((fam["left"], fam["out"]), (50.0, False))

    def test_a_plain_window_elsewhere_is_all(self):
        self.write("oc", driver="opencode", checked=iso(NOW), windows=[window("Go · Monthly", 10.0)])
        self.assertEqual(set(self.families()["oc"]), {"all"})


class SkipTest(QuotaBase):
    def test_a_malformed_file_costs_only_its_own_row(self):
        self.write("good", checked=iso(NOW), windows=[window("Gemini · Weekly", 50.0, iso(NOW + timedelta(days=2)))])
        self.write("intid", checked=iso(NOW), windows=[{"id": 5, "usedPercent": 1}])
        self.write("intwin", checked=iso(NOW), usageLimits={"checkedAt": iso(NOW), "windows": 7})
        with open(os.path.join(self.dir, "deep.json"), "w", encoding="utf-8") as f:
            f.write("[" * 100000 + "]" * 100000)
        os.mkdir(os.path.join(self.dir, "folder.json"))
        self.assertIn("good", [r["id"] for r in self.rows()])

    def test_disabled_empty_and_unreadable_files_are_skipped(self):
        self.write("good", checked=iso(NOW), windows=[window("Gemini · Weekly", 50.0, iso(NOW + timedelta(days=2)))])
        self.write("off", windows=[window("Gemini · Weekly", 100.0, iso(NOW + timedelta(days=2)))], enabled=False)
        self.write("empty", windows=[])
        self.write("nolimits", usageLimits=None)
        self.write("noreading", windows=[{"label": "Gemini · Weekly"}])
        with open(os.path.join(self.dir, "broken.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual([r["id"] for r in self.rows()], ["good"])

    def test_a_missing_cache_directory_is_no_accounts(self):
        with mock.patch.dict(os.environ, {"FACTORY_T3_CACHE_DIR": os.path.join(self.tmp.name, "gone")}):
            self.assertEqual(quota.accounts(NOW), [])


class OrderTest(QuotaBase):
    def test_names_sort_numerically(self):
        for n in (10, 2, 1):
            self.write(f"w{n}", name=f"Worker-{n}", checked=iso(NOW),
                       windows=[window("Gemini · Weekly", 50.0, iso(NOW + timedelta(days=2)))])
        self.assertEqual([r["name"] for r in self.rows()], ["Worker-1", "Worker-2", "Worker-10"])

    def test_free_lists_most_left_first(self):
        resets = iso(NOW + timedelta(days=2))
        self.write("acct_a", checked=iso(NOW), windows=[window("Gemini · Weekly", 60.0, resets),
                                                        window("Claude & GPT (shared) · Weekly", 20.0, resets)])
        self.write("acct_b", checked=iso(NOW), windows=[window("Gemini · Weekly", 10.0, resets),
                                                        window("Claude & GPT (shared) · Weekly", 100.0, resets)])
        self.write("acct_c", checked=iso(NOW), windows=[window("Gemini · Weekly", 10.0, resets),
                                                        window("Claude & GPT (shared) · Weekly", 100.0, resets)])
        self.assertEqual(quota.free("gemini", NOW), ["acct_b", "acct_c", "acct_a"])  # a tie breaks on id
        self.assertEqual(quota.free("claude-gpt", NOW), ["acct_a"])  # b and c are out there


class CliTest(QuotaBase):
    def setUp(self):
        super().setUp()
        now = datetime.now(timezone.utc)   # the CLI reads the clock: these fixtures are fresh, and pinned
        self.checked, self.gpt_reset = iso(now), iso(now + timedelta(days=2))
        self.write("acct_1", name="acct-2", checked=self.checked,
                   windows=[window("Gemini · Weekly", 30.0, iso(now + timedelta(days=4))),
                            window("Claude & GPT (shared) · Weekly", 100.0, self.gpt_reset)])
        self.write("acct_2", name="acct-10", checked=self.checked, windows=[window("Gemini · Weekly", 0.0)])

    def test_table(self):
        code, out, err = run("quota")
        self.assertEqual((code, err), (0, ""))
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], f"acct-2  gemini 70% left, claude-gpt 0% left (out until {self.gpt_reset})")
        self.assertEqual(lines[1], "acct-10  gemini 100% left")
        self.assertEqual(lines[2], "free: gemini on 2 accounts, claude-gpt on 0 accounts, claude on 0 accounts, fable on 0 accounts, all on 0 accounts")

    def test_json_shape(self):
        code, out, _ = run("--json", "quota")
        self.assertEqual(code, 0)
        body = json.loads(out)
        self.assertEqual(set(body), {"accounts", "free"})
        self.assertEqual(set(body["free"]), set(quota.FAMILIES))
        self.assertEqual(body["free"]["gemini"], ["acct_2", "acct_1"])
        self.assertEqual(body["free"]["claude-gpt"], [])
        row = body["accounts"][0]
        self.assertEqual(set(row), {"id", "name", "driver", "checkedAt", "stale", "families"})
        self.assertEqual((row["id"], row["name"], row["driver"], row["checkedAt"], row["stale"]),
                         ("acct_1", "acct-2", "antigravity", self.checked, False))
        self.assertEqual(set(row["families"]["gemini"]), {"left", "window", "resetsAt", "out", "source"})

    def test_free_prints_ids(self):
        code, out, err = run("quota", "--free", "gemini")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "acct_2\nacct_1\n")

    def test_free_exits_1_when_none(self):
        code, out, err = run("quota", "--free", "claude-gpt")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("no account has claude-gpt quota free", err)

    def test_free_rejects_an_unknown_family(self):
        code, out, err = run("quota", "--free", "gpt")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("invalid choice", err)

    def test_model_takes_the_family_of_the_slug(self):
        self.assertEqual(run("quota", "--model", "gemini-3.8-flash-high")[:2], (0, "acct_2\nacct_1\n"))
        code, out, err = run("quota", "--model", "claude-opus-5")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no account has claude-gpt quota free", err)

    def test_model_places_antigravity_models_only(self):
        self.write("claudeAgent", driver="claudeAgent", windows=[window("Weekly", 10.0)])
        self.write("acct_3", driver="other", windows=[window("Claude & GPT (shared) · Weekly", 0.0)])
        code, out, err = run("quota", "--model", "opencode/deepseek-v4.1-flash-free")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Antigravity models only", err)
        code, out, err = run("quota", "--model", "claude-opus-5")
        self.assertEqual((code, out), (1, ""))  # neither the Claude account nor a non-Antigravity row
        self.assertIn("no account has claude-gpt quota free", err)

    def test_never_prints_the_fingerprint(self):
        for argv in (("quota",), ("--json", "quota"), ("quota", "--free", "gemini")):
            _, out, err = run(*argv)
            for text in (out, err, json.dumps(quota.report(quota.accounts()))):
                self.assertNotIn(FINGERPRINT, text)
                self.assertNotIn("credentialFingerprint", text)

    def test_empty_cache(self):
        for stem in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, stem))
        code, out, err = run("quota")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("no account with a quota reading", out)
        code, out, _ = run("--json", "quota")
        self.assertEqual((code, json.loads(out)), (0, {"accounts": [], "free": {f: [] for f in quota.FAMILIES}}))


class MarkTest(QuotaBase):
    """A run error or a hand entry sets one family; a newer host reading or the reset time ends it."""

    def setUp(self):
        super().setUp()
        self.write("acct_1", [window("Gemini · Weekly", 40), window("Claude & GPT (shared) · Weekly", 20)], name="acct-1")
        self.write("acct_2", [window("Gemini · Weekly", 10)], name="acct-2")

    def fam(self, aid, fam):
        return next(r for r in quota.accounts() if r["id"] == aid)["families"][fam]

    def test_a_run_error_marks_one_family_out_and_nothing_else(self):
        quota.set_mark("acct_1", "claude-gpt", out=True, source="run", error="Usage Limit Reached", who="agent a")
        c = self.fam("acct_1", "claude-gpt")
        self.assertEqual((c["out"], c["left"], c["source"]), (True, 0.0, "run"))
        self.assertFalse(self.fam("acct_1", "gemini")["out"])
        self.assertEqual(quota.free("gemini"), ["acct_2", "acct_1"])
        self.assertEqual(quota.free("claude-gpt"), [])

    def test_a_hand_entry_sets_the_percent_left(self):
        quota.set_mark("acct_2", "gemini", left=70)
        c = self.fam("acct_2", "gemini")
        self.assertEqual((c["left"], c["out"], c["source"]), (70.0, False, "hand"))

    def test_a_mark_ends_at_its_until(self):
        quota.set_mark("acct_1", "gemini", out=True, until=iso(NOW - timedelta(hours=1)), now=NOW - timedelta(hours=3))
        quota.set_mark("acct_2", "gemini", out=True, until=iso(datetime.now(timezone.utc) + timedelta(hours=1)))
        self.assertEqual(self.fam("acct_1", "gemini")["source"], "t3")
        self.assertTrue(self.fam("acct_2", "gemini")["out"])

    def test_a_reading_taken_after_the_mark_wins(self):
        quota.set_mark("acct_1", "gemini", out=True)
        self.write("acct_1", [window("Gemini · Weekly", 40)], name="acct-1",
                   checked=iso(datetime.now(timezone.utc) + timedelta(minutes=5)))
        self.assertEqual(self.fam("acct_1", "gemini")["source"], "t3")

    def test_a_bad_call_is_refused_and_writes_nothing(self):
        for kw in ({"account": "nope", "family": "gemini", "out": True}, {"account": "acct_1", "family": "x", "out": True},
                   {"account": "acct_1", "family": "gemini"}, {"account": "acct_1", "family": "gemini", "left": 120},
                   {"account": "acct_1", "family": "gemini", "out": True, "until": "soon"}):
            with self.assertRaises(quota.FactoryError):
                quota.set_mark(**kw)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "home", quota.MARKS_REL)))

    def test_a_damaged_marks_file_is_no_marks(self):
        os.makedirs(os.path.join(self.tmp.name, "home"))
        with open(os.path.join(self.tmp.name, "home", quota.MARKS_REL), "w") as f:
            f.write("{nope")
        self.assertEqual(self.fam("acct_1", "gemini")["source"], "t3")

    def test_clear_drops_one_family_or_the_account(self):
        quota.set_mark("acct_1", "gemini", out=True)
        quota.set_mark("acct_1", "claude-gpt", out=True)
        self.assertEqual(quota.clear_mark("acct_1", "gemini"), 1)
        self.assertEqual(quota.clear_mark("acct_1"), 1)
        self.assertEqual(quota.clear_mark("acct_1"), 0)

    def test_the_error_feed_keeps_the_last_50(self):
        for i in range(55):
            quota.set_mark("acct_1", "gemini", out=True, source="run", error=f"e{i}")
        errs = quota.board()["errors"]
        self.assertEqual((len(errs), errs[0]["error"]), (50, "e54"))


class OfferedTest(QuotaBase):
    """A family counts only when the provider offers a model of it; `--until never` switches one off for good."""

    def setUp(self):
        super().setUp()
        self.both = [window("Gemini · Weekly", 40), window("Claude & GPT (shared) · Weekly", 20)]

    def test_a_family_without_models_is_not_listed(self):
        self.write("a1", self.both, models=[{"slug": "gemini-3.8-flash-high"}])
        self.assertEqual(list(self.families(datetime.now(timezone.utc))["a1"]), ["gemini"])
        self.assertEqual(quota.free("claude-gpt"), [])
        self.assertNotIn("Claude & GPT", json.dumps(quota.board()["route"]))

    def test_a_model_list_that_cannot_be_read_hides_nothing(self):
        for i, models in enumerate(([], None, [{"slug": "default"}])):
            self.write(f"a{i}", self.both, models=models)
        self.assertEqual(len(quota.free("claude-gpt")), 3)

    def test_an_account_switched_off_stays_off_over_new_readings_and_run_errors(self):
        self.write("a1", self.both)
        quota.set_mark("a1", "gemini", out=True, until=quota.NEVER)
        later = datetime.now(timezone.utc) + timedelta(days=90)
        quota.set_mark("a1", "gemini", out=True, source="run", until=iso(datetime.now(timezone.utc) + timedelta(hours=1)))
        self.write("a1", self.both, checked=iso(later))
        cell = self.families(later)["a1"]["gemini"]
        self.assertEqual((cell["out"], cell["resetsAt"]), (True, None))
        self.assertEqual(quota.free("gemini", later), [])
        quota.clear_mark("a1")
        self.assertEqual(quota.free("gemini", later), ["a1"])

    def test_launch_check_counts_only_accounts_a_worker_could_run_on(self):
        soon = iso(datetime.now(timezone.utc) + timedelta(days=2))
        self.write("a1", [window("Gemini · Weekly", 100, soon)], checked=iso(datetime.now(timezone.utc)))
        self.write("a2", [window("Gemini · Weekly", 10, soon)], checked=iso(datetime.now(timezone.utc) - timedelta(hours=500)))
        self.assertIn("no worker route is open", quota.launch_check()[0])  # the route choice never picks the old reading
        os.remove(os.path.join(os.environ["FACTORY_T3_CACHE_DIR"], "a1.json"))
        self.assertEqual(quota.launch_check()[0], None)  # nothing is known: fail open
        self.assertIn("unreadable", quota.launch_check()[1])

    def test_out_saved_again_without_a_date_keeps_an_account_switched_off(self):
        self.write("a1", self.both)
        quota.set_mark("a1", "gemini", out=True, until=quota.NEVER)
        quota.set_mark("a1", "gemini", out=True)
        self.assertEqual(quota._read_marks()["marks"]["a1|gemini"]["until"], quota.NEVER)
        quota.set_mark("a1", "gemini", left=80)
        self.assertNotEqual(quota._read_marks()["marks"]["a1|gemini"]["until"], quota.NEVER)

    def test_never_goes_with_out_only(self):
        self.write("a1", self.both)
        with self.assertRaises(quota.FactoryError):
            quota.set_mark("a1", "gemini", left=50, until="never")


class RouteTest(QuotaBase):
    def setUp(self):
        super().setUp()
        self.write("a1", [window("Gemini · Weekly", 30), window("Claude & GPT (shared) · Weekly", 100)], name="Ag-1")
        self.write("a2", [window("Gemini · Weekly", 10), window("Claude & GPT (shared) · Weekly", 92)], name="Ag-2")
        self.write("oc", [window("Go · Monthly", 40)], name="OpenCode", driver="opencode")
        self.write("cl", [window("Weekly", 50)], name="Claude", driver="claudeAgent")

    def route(self, **kw):
        b = quota.board()
        return quota.route(b["accounts"], **kw)

    def test_gemini_first_most_left_first(self):
        r = self.route()
        self.assertEqual([x["label"] for x in [r["pick"]] + r["later"]],
                         ["Ag-2 / Gemini", "Ag-1 / Gemini", "OpenCode free", "OpenCode", "Claude"])  # every open route, best first

    def test_a_task_that_needs_claude_skips_gemini_and_low_routes(self):
        r = self.route(needs_claude=True)
        self.assertEqual([x["label"] for x in [r["pick"]] + r["later"]], ["OpenCode", "Claude"])
        self.assertIn({"label": "Ag-2 / Claude & GPT", "why": "under 15% left, kept for small tasks"}, r["skipped"])
        self.assertIn({"label": "Ag-1 / Gemini", "why": "the task needs a Claude model"}, r["skipped"])

    def test_private_code_never_goes_to_a_free_model(self):
        r = self.route(private=True)
        self.assertNotIn("OpenCode free", [x["label"] for x in [r["pick"]] + r["later"]])
        self.assertIn("OpenCode free", [s["label"] for s in r["skipped"]])

    def test_a_stale_account_is_unknown_not_open(self):
        self.write("a1", [window("Gemini · Weekly", 30)], name="Ag-1", checked=iso(datetime.now(timezone.utc) - timedelta(hours=7)))
        r = self.route()
        self.assertIn({"label": "Ag-1 / Gemini", "why": "quota unknown, not assumed open"}, r["skipped"])

    def test_the_free_model_closes_on_a_run_error(self):
        quota.set_mark(quota.FREE_ID, "all", out=True, source="run", error="Rate limit",
                       until=iso(datetime.now(timezone.utc) + timedelta(minutes=20)))
        r = self.route()
        self.assertEqual(next(s for s in r["skipped"] if s["label"] == "OpenCode free")["why"][:9], "out until")

    def test_nothing_open_has_no_pick(self):
        for aid in ("a1", "a2"):
            quota.set_mark(aid, "gemini", out=True)
        for aid, fam in (("oc", "all"), ("cl", "claude"), (quota.FREE_ID, "all")):
            quota.set_mark(aid, fam, out=True)
        r = self.route()
        self.assertEqual((r["pick"], r["later"], r["open"]), (None, [], 0))


class BoardCliTest(QuotaBase):
    def setUp(self):
        super().setUp()
        self.write("a1", [window("Gemini · Weekly", 30), window("Claude & GPT (shared) · Weekly", 20)], name="Ag-1")

    def test_mark_set_clear_and_route(self):
        code, out, err = run("quota", "mark", "a1", "claude-gpt", "--error", "Usage Limit Reached", "--who", "agent a")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("a1 claude-gpt: out", out)
        code, out, _ = run("quota", "route", "--needs-claude")
        self.assertEqual((code, out), (1, ""))   # nothing claude-capable left
        code, out, _ = run("quota", "set", "a1", "claude-gpt", "--left", "60")
        self.assertEqual(code, 0)
        code, out, _ = run("quota", "route", "--needs-claude")
        self.assertEqual((code, out.strip()), (0, "a1\tclaude-gpt\tAg-1 / Claude & GPT"))  # id, family, label: what `mark` takes
        code, out, _ = run("quota", "clear", "a1")
        self.assertIn("cleared 1 mark", out)

    def test_mark_needs_the_error_and_set_needs_out_or_left(self):
        self.assertEqual(run("quota", "mark", "a1", "gemini")[0], 1)
        self.assertEqual(run("quota", "set", "a1", "gemini")[0], 1)
        self.assertEqual(run("quota", "set", "a1")[0], 1)
        self.assertEqual(run("quota", "mark")[0], 1)

    def test_board_shape(self):
        run("quota", "mark", "a1", "gemini", "--error", "Usage Limit Reached")
        b = quota.board()
        self.assertEqual([r["id"] for r in b["accounts"]], ["a1", quota.FREE_ID])
        self.assertEqual(b["accounts"][0]["families"]["gemini"]["status"], "out")
        self.assertEqual(b["errors"][0]["error"], "Usage Limit Reached")


class ApiTest(QuotaBase):
    def setUp(self):
        super().setUp()
        self.write("a1", [window("Gemini · Weekly", 30)], name="Ag-1")

    def test_get_takes_the_task_flags(self):
        self.assertEqual(serve.quota_data({})["route"]["pick"]["label"], "Ag-1 / Gemini")
        r = serve.quota_data({"needs_claude": ["1"]})["route"]
        self.assertIsNone(r["pick"])
        self.assertEqual(serve.quota_data({"private": ["1"]})["route"]["later"], [])

    def test_post_sets_and_clears(self):
        self.assertEqual(serve.save_quota({"action": "set", "account": "a1", "family": "gemini", "out": True})[0], 200)
        self.assertEqual(serve.quota_data({})["accounts"][0]["families"]["gemini"]["status"], "out")
        self.assertEqual(serve.save_quota({"action": "clear", "account": "a1", "family": "gemini"}), (200, {"cleared": 1}))
        self.assertEqual(serve.quota_data({})["accounts"][0]["families"]["gemini"]["status"], "ok")

    def test_post_refuses_bad_input(self):
        bad = ({"action": "set", "account": "a1", "family": "gemini"}, {"action": "set", "account": "a1", "family": "gemini", "left": True},
               {"action": "set", "account": "nope", "family": "gemini", "out": True},
               {"action": "set", "account": "a1", "family": "gemini", "out": True, "until": 5}, {"action": "go", "account": "a1"}, {"action": "set"}, [])
        for patch in bad:
            self.assertEqual(serve.save_quota(patch)[0], 400, patch)


class ReviewFixesTest(QuotaBase):
    def setUp(self):
        super().setUp()
        self.write("a1", [window("Gemini · Weekly", 30)], name="Ag-1")      # no Claude & GPT window at all
        self.write("a2", [window("Gemini · Weekly", 10)], name="Ag-2")

    def fam(self, aid, fam):
        return next(r for r in quota.accounts() if r["id"] == aid)["families"][fam]

    def test_a_family_the_account_does_not_have_is_refused(self):
        with self.assertRaisesRegex(quota.FactoryError, "has no claude-gpt family; it has: gemini"):
            quota.set_mark("a1", "claude-gpt", out=True)
        with self.assertRaisesRegex(quota.FactoryError, "has no gemini family; it has: all"):
            quota.set_mark(quota.FREE_ID, "gemini", out=True)
        self.assertEqual(run("quota", "mark", "a1", "claude-gpt", "--error", "x")[0], 1)

    def test_a_back_on_time_beyond_the_longest_window_is_refused(self):
        with self.assertRaisesRegex(quota.FactoryError, "more than 35 days"):
            quota.set_mark("a1", "gemini", out=True, until="2099-01-01T00:00:00Z")
        self.assertEqual(run("quota", "mark", "a1", "gemini", "--error", "x", "--left", "0")[0], 1)  # 0 is a stray flag, not "unset"

    def test_a_back_on_time_in_the_past_is_refused(self):
        with self.assertRaisesRegex(quota.FactoryError, "in the past"):
            quota.set_mark("a1", "gemini", out=True, until=iso(datetime.now(timezone.utc) - timedelta(minutes=1)))

    def test_a_run_mark_with_a_reset_outlives_a_newer_reading_but_a_hand_mark_does_not(self):
        later = iso(datetime.now(timezone.utc) + timedelta(minutes=5))
        quota.set_mark("a1", "gemini", out=True, source="run", error="limit",
                       until=iso(datetime.now(timezone.utc) + timedelta(hours=5)))
        quota.set_mark("a2", "gemini", out=True)
        for stem in ("a1", "a2"):
            self.write(stem, [window("Gemini · Weekly", 10)], name=stem, checked=later)
        self.assertTrue(self.fam("a1", "gemini")["out"])
        self.assertEqual(self.fam("a2", "gemini")["source"], "t3")

    def test_free_and_route_agree_on_a_stale_account_with_a_mark(self):
        old = iso(datetime.now(timezone.utc) - timedelta(hours=7))
        self.write("a1", [window("Gemini · Weekly", 30)], name="Ag-1", checked=old)
        self.assertNotIn("a1", quota.free("gemini"))
        quota.set_mark("a1", "gemini", left=50)
        self.assertIn("a1", quota.free("gemini"))
        self.assertIn("Ag-1 / Gemini", [x["label"] for x in [quota.route(quota.accounts())["pick"]] + quota.route(quota.accounts())["later"]])

    def test_open_counts_the_routes_the_task_can_use(self):
        rows = quota.board()["accounts"]
        self.assertEqual(quota.route(rows)["open"], 3)             # two Gemini routes and the free model
        r = quota.route(rows, private=True)
        self.assertEqual((r["open"], r["total"]), (2, 3))

    def test_the_feed_keeps_only_the_last_24_hours(self):
        now = datetime.now(timezone.utc)
        quota.set_mark("a1", "gemini", out=True, source="run", error="old", now=now - timedelta(hours=25),
                       until=iso(now + timedelta(hours=1)))
        quota.set_mark("a2", "gemini", out=True, source="run", error="new")
        self.assertEqual([e["error"] for e in quota.board()["errors"]], ["new"])

    def test_the_cli_refuses_flags_the_action_does_not_take(self):
        for argv in (("quota", "mark", "a1", "gemini", "--error", "x", "--left", "5"), ("quota", "route", "--until", "2099-01-01T00:00:00Z"),
                     ("quota", "clear", "a1", "--out"), ("quota", "clear", "a1", "nope"), ("quota", "route", "--free", "gemini")):
            code, out, err = run(*argv)
            self.assertEqual((code, out), (1, ""), argv)

    def test_the_route_prints_id_family_label_and_every_open_route(self):
        code, out, _ = run("quota", "route")
        self.assertEqual(code, 0)
        self.assertEqual([line.split("\t")[:2] for line in out.splitlines()], [["a2", "gemini"], ["a1", "gemini"], ["opencode-free", "all"]])

