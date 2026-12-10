import os
import subprocess
import tempfile
import unittest
from unittest import mock

from factory import cron
from factory.store import FactoryError

MINE = "0 1 * * * backup.sh\n"
OLD = MINE + "*/10 * * * * old build # factory-build\n5 * * * * gone # factory-gone\n"
WANT = "# a comment\n*/10 * * * * new build # factory-build\n*/30 * * * * fill # factory-pm-fill\n"


class Plan(unittest.TestCase):
    def test_keeps_other_lines_and_reports_each_change(self):
        text, changes = cron.plan(OLD, WANT)
        self.assertEqual(text, MINE + "*/10 * * * * new build # factory-build\n*/30 * * * * fill # factory-pm-fill\n")
        self.assertEqual(changes, [("add", "factory-pm-fill"), ("change", "factory-build"), ("remove", "factory-gone")])

    def test_same_lines_is_no_change(self):
        self.assertEqual(cron.plan(MINE + WANT.split("\n", 1)[1], WANT)[1], [])

    def test_untagged_or_twice_tagged_file_is_refused(self):
        with self.assertRaises(FactoryError):
            cron.plan("", "* * * * * x\n")
        with self.assertRaises(FactoryError):
            cron.plan("", "* * * * * x # factory-a\n* * * * * y # factory-a\n")

    def test_a_line_paused_by_hand_stays_paused(self):
        cur = MINE + "#*/10 * * * * old build # factory-build\n"
        text, changes = cron.plan(cur, WANT)
        self.assertIn("#*/10 * * * * old build # factory-build", text)
        self.assertNotIn("new build", text)
        self.assertEqual(changes, [("add", "factory-pm-fill"), ("paused", "factory-build")])

    def test_a_line_installed_twice_is_written_once(self):
        cur = MINE + WANT.split("\n", 1)[1] * 2
        text, changes = cron.plan(cur, WANT)
        self.assertEqual(text.count("# factory-build"), 1)
        self.assertEqual(changes, [("dedupe", "factory-build"), ("dedupe", "factory-pm-fill")])

    def test_repo_file_parses(self):
        _, changes = cron.plan("", cron.FILE.read_text())
        self.assertIn(("add", "factory-pm-fill"), changes)
        self.assertIn(("add", "factory-pm"), changes)
        self.assertNotIn(("add", "factory-support"), changes)
        self.assertNotIn(("add", "factory-implement"), changes)  # #off until the owner says go


class Sync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()  # sync reads the moved jobs from the config
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_sync(self, dry, current=OLD, rc=0, stderr=""):
        calls = []

        def fake(args, **kw):
            calls.append((args, kw.get("input")))
            if args == ["crontab", "-l"]:
                return subprocess.CompletedProcess(args, rc, current, stderr)
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(cron.subprocess, "run", fake), mock.patch.object(cron, "FILE") as f:
            f.read_text.return_value = WANT
            return cron.sync(dry=dry, path=f), calls

    def test_dry_run_installs_nothing(self):
        changes, calls = self.run_sync(True)
        self.assertEqual(len(changes), 3)
        self.assertEqual([c[0] for c in calls], [["crontab", "-l"]])

    def test_sync_installs_the_new_text(self):
        _, calls = self.run_sync(False)
        self.assertEqual(calls[1][0], ["crontab", "-"])
        self.assertIn("# factory-pm-fill", calls[1][1])
        self.assertIn("backup.sh", calls[1][1])

    def test_no_crontab_yet_reads_as_empty(self):
        changes, _ = self.run_sync(True, current="", rc=1, stderr="no crontab for user")
        self.assertEqual([k for k, _ in changes], ["add", "add"])

    def test_unreadable_crontab_raises(self):
        with self.assertRaises(FactoryError):
            self.run_sync(True, rc=1, stderr="permission denied")


if __name__ == "__main__":
    unittest.main()
