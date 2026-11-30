import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from factory import cli, jobs, store, supervisor

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None), err.getvalue()


def at(minutes):
    return store.iso(NOW + timedelta(minutes=minutes))


def dt(minutes):
    return NOW + timedelta(minutes=minutes)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def run_job(self, *argv):
        return cli_run("job", "run", *argv)


class WrapperTest(Base):
    def test_records_start_end_exit_and_passes_code_through(self):
        code, out, _ = self.run_job("build", "--every", "10", "--", sys.executable, "-c", "print('hi')")
        self.assertEqual(code, 0)
        self.assertEqual(out["name"], "build")
        rec = jobs.load()["build"]
        self.assertEqual((rec["every"], rec["grace"], rec["exit"], rec["fails"], rec["runs"]), (10, 10, 0, 0, 1))
        self.assertTrue(rec["started"] and rec["ended"])

    def test_failure_streak_and_code_pass_through(self):
        for _ in range(3):
            code, out, _ = self.run_job("sweep", "--every", "1440", "--grace", "60", "--",
                                        sys.executable, "-c", "import sys; sys.exit(7)")
        self.assertEqual(code, 7)
        self.assertEqual((out["exit"], out["fails"]), (7, 3))
        rec = jobs.load()["sweep"]
        self.assertEqual((rec["every"], rec["grace"], rec["fails"], rec["runs"]), (1440, 60, 3, 3))

    def test_success_resets_the_streak(self):
        self.run_job("sweep", "--", sys.executable, "-c", "import sys; sys.exit(1)")
        self.run_job("sweep", "--", sys.executable, "-c", "import sys; sys.exit(1)")
        code, out, _ = self.run_job("sweep", "--", sys.executable, "-c", "pass")
        self.assertEqual((code, out["fails"]), (0, 0))

    def test_a_command_that_cannot_start_is_a_failed_run(self):
        code, _, err = self.run_job("relay", "--every", "5", "--", "/no/such/command")
        self.assertEqual(code, 127)
        self.assertIn("job relay", err)
        rec = jobs.load()["relay"]
        self.assertEqual((rec["exit"], rec["fails"]), (127, 1))

    def test_boot_job_without_a_window_records_only(self):
        code, out, _ = self.run_job("watchdog-boot", "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 0)
        rec = jobs.load()["watchdog-boot"]
        self.assertIsNone(rec["every"])
        self.assertEqual(supervisor.check_job_runs({"now": NOW, "job_runs": jobs.load()}), [])

    def test_bad_name_every_and_missing_command_are_rejected(self):
        self.assertEqual(self.run_job("Bad Name", "--", "true")[0], 1)
        self.assertEqual(self.run_job("x", "--every", "0", "--", "true")[0], 1)
        self.assertEqual(self.run_job("x", "--grace", "-1", "--", "true")[0], 1)
        self.assertEqual(cli_run("job", "run", "x")[0], 1)
        self.assertEqual(jobs.load(), {})

    def test_grace_without_every_is_rejected(self):
        self.assertEqual(self.run_job("x", "--grace", "60", "--", "/bin/true")[0], 1)
        self.assertEqual(jobs.load(), {})

    def test_a_killed_job_records_the_shell_convention_code(self):
        code, out, _ = self.run_job("killme", "--every", "10", "--", sys.executable, "-c",
                                    "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
        self.assertEqual(code, 137)
        self.assertEqual(jobs.load()["killme"]["exit"], 137)

    def test_unreadable_file_is_reset_not_fatal(self):
        with open(store.path(jobs.REL), "w") as f:
            f.write("{not json")
        code, _, err = self.run_job("build", "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 0)
        self.assertIn("could not be read", err)
        self.assertEqual(jobs.load()["build"]["runs"], 1)

    def test_junk_values_in_a_record_do_not_break_the_wrapper(self):
        with open(store.path(jobs.REL), "w") as f:
            json.dump({"build": {"every": 10, "grace": 10, "fails": "many", "runs": "lots"}}, f)
        code, _, _ = self.run_job("build", "--every", "10", "--", sys.executable, "-c", "import sys; sys.exit(2)")
        self.assertEqual(code, 2)
        rec = jobs.load()["build"]
        self.assertEqual((rec["fails"], rec["runs"]), (1, 1))

    def test_job_list(self):
        self.run_job("build", "--every", "10", "--", sys.executable, "-c", "pass")
        self.run_job("digest", "--every", "1440", "--grace", "60", "--", sys.executable, "-c", "pass")
        code, out, _ = cli_run("job", "list")
        self.assertEqual(code, 0)
        self.assertEqual([r["name"] for r in out["runs"]], ["build", "digest"])
        self.assertEqual((out["runs"][0]["window"], out["runs"][0]["exit"]), (20, 0))


class RecordsTest(Base):
    def check(self, recs, now=NOW):
        return {f["signature"]: f for f in supervisor.check_job_runs({"now": now, "job_runs": recs})}

    def test_fresh_and_healthy_is_quiet(self):
        self.assertEqual(self.check({"build": {"every": 10, "grace": 10, "ended": at(-5), "exit": 0, "fails": 0}}), {})

    def test_missed_window(self):
        rec = {"every": 10, "grace": 10, "ended": at(-25), "exit": 0, "fails": 0}
        (f,) = self.check({"build": rec}).values()
        self.assertEqual((f["signature"], f["severity"], f["action"]), ("jobrun:build:missed", "warn", {"kind": "rerun", "lane": "build"}))
        self.assertIn("20 min", f["evidence"])

    def test_never_ended_is_missed(self):
        (f,) = self.check({"build": {"every": 30, "started": at(-90)}}).values()
        self.assertEqual(f["signature"], "jobrun:build:missed")
        self.assertIn("never", f["evidence"])

    def test_no_window_no_missed_finding(self):
        self.assertEqual(self.check({"watchdog-boot": {"ended": at(-9999), "exit": 0, "fails": 0}}), {})

    def test_grace_defaults_to_every(self):
        rec = {"every": 10, "ended": at(-15), "exit": 0, "fails": 0}  # no grace: window 20, on time
        self.assertEqual(self.check({"build": rec}), {})
        rec["ended"] = at(-21)
        self.assertEqual(set(self.check({"build": rec})), {"jobrun:build:missed"})

    def test_failure_streak_raises_crit(self):
        rec = {"every": 10, "ended": at(-1), "exit": 2, "fails": 3}
        (f,) = self.check({"fixlane-collect": rec}).values()
        self.assertEqual((f["signature"], f["severity"]), ("jobrun:fixlane-collect:failing", "crit"))
        self.assertEqual(f["action"], {"kind": "escalate"})  # three verified failures reach the owner
        self.assertIn("exit 2", f["evidence"])

    def test_short_streaks_stay_quiet(self):
        self.assertEqual(self.check({"build": {"every": 10, "ended": at(-1), "exit": 2, "fails": 2}}), {})

    def test_missed_and_failing_can_coexist(self):
        rec = {"every": 10, "grace": 10, "ended": at(-40), "exit": 1, "fails": 4}
        self.assertEqual(set(self.check({"build": rec})), {"jobrun:build:missed", "jobrun:build:failing"})

    def test_hand_edited_rubbish_is_ignored(self):
        self.assertEqual(self.check({"build": "junk", "x": {"every": "soon", "fails": "many"},
                                     "y": {"every": 10, "fails": True, "ended": at(-5)}}), {})


class SnapshotTest(Base):
    def rows(self):
        return {r["name"]: r for r in jobs.snapshot(NOW)}

    def test_window_late_and_failing_flags(self):
        jobs.record("build", every=10, grace=5, now=dt(-2))
        jobs.finish("build", 0, now=dt(-2))
        jobs.record("digest", every=1440, grace=60, now=dt(-2000))
        jobs.finish("digest", 3, now=dt(-2000))
        jobs.record("watchdog-boot", now=dt(-1))
        jobs.finish("watchdog-boot", 0, now=dt(-1))
        rows = self.rows()
        self.assertEqual((rows["build"]["window"], rows["build"]["late"], rows["build"]["failing"]), (15, False, False))
        self.assertEqual((rows["digest"]["window"], rows["digest"]["late"], rows["digest"]["failing"]), (1500, True, False))
        self.assertEqual((rows["watchdog-boot"]["window"], rows["watchdog-boot"]["late"]), (None, False))
        self.assertEqual(rows["digest"]["fails"], 1)

    def test_never_ended_is_late(self):
        jobs.record("build", every=10, now=dt(-40))
        self.assertTrue(self.rows()["build"]["late"])


if __name__ == "__main__":
    unittest.main()
