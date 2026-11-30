import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, jobs, store, supervisor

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


class HeartbeatTest(Base):
    def setUp(self):
        super().setUp()
        self.calls = []

        def fetch(url, timeout=5):
            self.calls.append(url)

        self.fetch = fetch

    def set_kuma(self):
        config.set_value("uptime.url", "https://status.example.com")
        store.write_text("secrets/uptime-push-build", "abc-token\n")

    def test_up_on_exit_zero_and_exit_code_in_msg_on_failure(self):
        config.set_value("uptime.url", " https://status.example.com/ ")
        store.write_text("secrets/uptime-push-build", "abc-token\n")
        jobs.heartbeat("build", 0, 42, fetch=self.fetch)
        jobs.heartbeat("build", 3, 105, fetch=self.fetch)
        self.assertEqual(self.calls, [
            "https://status.example.com/api/push/abc-token?status=up&msg=ok&ping=42",
            "https://status.example.com/api/push/abc-token?status=up&msg=exit+3&ping=105"])

    def test_no_config_sends_nothing(self):
        store.write_text("secrets/uptime-push-build", "abc-token\n")
        jobs.heartbeat("build", 0, 42, fetch=self.fetch)
        self.assertEqual(self.calls, [])

    def test_no_secret_sends_nothing(self):
        config.set_value("uptime.url", "https://status.example.com")
        jobs.heartbeat("build", 0, 42, fetch=self.fetch)
        self.assertEqual(self.calls, [])

    def test_unreadable_secret_never_raises(self):
        self.set_kuma()
        with mock.patch.object(jobs, "get_secret", side_effect=PermissionError("denied")):
            jobs.heartbeat("build", 0, 42, fetch=self.fetch)
        self.assertEqual(self.calls, [])

    def test_run_pings_and_passes_exit_code_through(self):
        self.set_kuma()
        captured = []

        def fetch(url, timeout=5):
            captured.append(url)

        with mock.patch.object(jobs, "_http_get", fetch):
            code, out, _ = self.run_job("build", "--every", "10", "--", sys.executable,
                                        "-c", "import sys; sys.exit(3)")
        self.assertEqual(code, 3)
        self.assertEqual(out["exit"], 3)
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].startswith(
            "https://status.example.com/api/push/abc-token?status=up&msg=exit+3&ping="))

    def test_fetch_that_raises_leaves_run_code_unchanged(self):
        self.set_kuma()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(jobs, "_http_get",
                                                                side_effect=OSError("down")):
            code = jobs.run("build", [sys.executable, "-c", "import sys; sys.exit(3)"])
        self.assertEqual(code, 3)
        self.assertEqual(err.getvalue().count("\n"), 1)
        self.assertNotIn("abc-token", err.getvalue())

    def test_broken_stderr_still_keeps_the_exit_code(self):
        self.set_kuma()

        class Gone(io.StringIO):
            def write(self, _):
                raise BrokenPipeError()

        with contextlib.redirect_stderr(Gone()), mock.patch.object(jobs, "_http_get", side_effect=OSError("down")):
            code = jobs.run("build", [sys.executable, "-c", "import sys; sys.exit(3)"])
        self.assertEqual(code, 3)

    def test_snapshot_shows_heartbeat_true_and_false(self):
        self.set_kuma()
        jobs.record("build", every=10, now=dt(-2))
        jobs.finish("build", 0, now=dt(-2))
        jobs.record("digest", every=60, now=dt(-2))
        jobs.finish("digest", 0, now=dt(-2))
        rows = {r["name"]: r for r in jobs.snapshot(NOW)}
        self.assertTrue(rows["build"]["heartbeat"])
        self.assertFalse(rows["digest"]["heartbeat"])
        for broken in ("", 5):  # no url, or a hand-edited non-string: nothing is pinged, so "off"
            config.set_value("uptime.url", json.dumps(broken), as_json=True)
            self.assertFalse({r["name"]: r for r in jobs.snapshot(NOW)}["build"]["heartbeat"])
            jobs.heartbeat("build", 0, 42, fetch=self.fetch)
        self.assertEqual(self.calls, [])

    def test_snapshot_survives_a_corrupt_config_and_an_empty_secret(self):
        self.set_kuma()
        jobs.record("build", every=10, now=dt(-2))
        store.write_text("secrets/uptime-push-build", "\n")  # empty: get_secret refuses it
        self.assertFalse(jobs.snapshot(NOW)[0]["heartbeat"])
        store.write_bytes("secrets/uptime-push-build", b"\xff\xfe")  # not UTF-8: off, never a crash
        self.assertFalse(jobs.snapshot(NOW)[0]["heartbeat"])
        with open(store.path("config.json"), "w") as f:
            f.write("{")
        self.assertFalse(jobs.snapshot(NOW)[0]["heartbeat"])
        os.remove(store.path("config.json"))
        os.mkdir(store.path("config.json"))  # unreadable config (OSError), portable even as root
        self.assertFalse(jobs.snapshot(NOW)[0]["heartbeat"])

    def test_error_text_holding_the_url_never_reaches_stderr(self):
        self.set_kuma()
        err = io.StringIO()

        def fetch(url, timeout=5):
            raise ValueError(f"unknown url type: {url!r}")  # what urllib says for a malformed url

        with contextlib.redirect_stderr(err):
            jobs.heartbeat("build", 0, 42, fetch=fetch)
        self.assertIn("ValueError", err.getvalue())
        self.assertNotIn("abc-token", err.getvalue())

    def test_bad_mode_secret_says_why_on_the_ping_path(self):
        self.set_kuma()
        store.write_text("secrets/uptime-push-build", "abc-token\n", mode=0o644)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(jobs.run("build", [sys.executable, "-c", "import sys; sys.exit(3)"]), 3)
        self.assertIn("uptime-push-build", err.getvalue())
        self.assertNotIn("abc-token", err.getvalue())
        self.assertEqual(self.calls, [])

    def test_closed_stderr_or_ctrl_c_during_the_ping_keep_the_exit_code(self):
        self.set_kuma()
        closed = io.StringIO()
        closed.close()
        with contextlib.redirect_stderr(closed), mock.patch.object(jobs, "_http_get", side_effect=OSError("down")):
            self.assertEqual(jobs.run("build", [sys.executable, "-c", "import sys; sys.exit(3)"]), 3)
        with mock.patch.object(jobs, "_http_get", side_effect=KeyboardInterrupt()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(jobs.run("build", [sys.executable, "-c", "import sys; sys.exit(3)"]), 3)


if __name__ == "__main__":
    unittest.main()
