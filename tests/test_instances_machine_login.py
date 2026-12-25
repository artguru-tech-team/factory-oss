"""An added instance never uses a machine credential: no gh login, no T3, no model login, no relay.
Which GitHub access a second instance gets is not decided, so for now it gets none."""
import contextlib
import io
import json
import os
import re
import stat
import tempfile
import unittest
from unittest import mock

from factory import autopilot, build, cli, config, feature, levels, questions, runner, sources, store, tokens
from tests import datasource_env
from tests.test_instances import TEAM, write_registry

REPO = "victim-org/private-main-repo"


class AddedInstanceNoGithubTest(unittest.TestCase):
    """gh is a shim that logs every call; a job on an added instance must make none."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.acme = os.path.join(self.root, "instances", "acme-studio")
        write_registry(self.root)
        self.log = os.path.join(self.root, "gh-calls.txt")
        bin_dir = os.path.join(self.root, "bin")
        os.makedirs(bin_dir)
        shim = os.path.join(bin_dir, "gh")
        with open(shim, "w") as f:
            f.write(f"#!/bin/sh\necho \"$@\" >> {self.log}\necho '{{}}'\n")
        os.chmod(shim, os.stat(shim).st_mode | stat.S_IXUSR)
        nowhere = os.path.join(self.root, "nowhere")
        env = {"FACTORY_HOME": self.root, "PATH": bin_dir + os.pathsep + os.environ["PATH"],
               **datasource_env(nowhere, FACTORY_T3_DB=os.path.join(nowhere, "none.sqlite"))}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        with store.bind(self.acme):
            store.mkdir(self.acme)
            config.set_value("team", TEAM)
            self.run_cli("product", "set", "acme-prod", "--name", "Acme", "--repo", REPO)
            self.run_cli("project", "add", "acme-proj", "--product", "acme-prod", "--kind", "build", "--name", "Acme project")
            store.write(store.project_rel("acme-prod", "acme-proj"), {**store.find_project("acme-proj"), "prs": [f"{REPO}#7"], "phases": [
                {"name": "A", "total": 4, "start": "2026-10-20", "due": "2026-10-31", "merged": 2, "inPR": 1, "blocked": 0}]})

    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def on_acme(self):
        return mock.patch.dict(os.environ, store.instance_env("acme-studio"))

    def test_the_shim_is_seen_on_instance_1(self):
        """The control: the same build on instance #1 reaches gh, so a silent shim would not pass the tests below."""
        with store.bind(self.root):
            self.run_cli("product", "set", "main-prod", "--name", "Main", "--repo", REPO)
        self.run_cli("build")
        self.assertTrue(self.calls())

    def test_a_build_on_an_added_instance_makes_no_gh_call(self):
        with self.on_acme():
            code, _ = self.run_cli("build")
            data = build.collect()
        self.assertEqual((code, self.calls()), (0, []))
        self.assertEqual([w for w in data["warnings"] if re.search(r"gh\b|github|PRs? ", w, re.I)], [])  # no banner either

    def test_sources_run_refuses_gh_there_but_not_other_commands(self):
        with self.on_acme():
            with self.assertRaises(sources.GithubRefused):
                sources.run("gh", "api", "user")
            self.assertEqual(sources.run("echo", "ok").strip(), "ok")
        self.assertEqual(self.calls(), [])

    def test_the_jobs_cron_wraps_make_no_gh_call_on_an_added_instance(self):
        with self.on_acme():
            for argv in (["build"], ["autopilot", "run"], ["sweep", "run"], ["relay", "retry"], ["inbox", "sweep"], ["inbox", "tidy"]):
                self.run_cli(*argv)
        self.assertEqual(self.calls(), [])

    def test_the_other_ways_to_reach_gh_are_closed_too(self):
        """feature._gh and the questions tree run gh without sources.run: both check the same rule."""
        with self.on_acme():
            with self.assertRaises(sources.GithubRefused):
                feature._gh("api", "user")
            questions._trees.clear()
            self.assertEqual(questions._tree(REPO), [])
        self.assertEqual(self.calls(), [])

    def test_a_page_built_there_names_no_machine_path_and_writes_no_office_feed(self):
        with self.on_acme():
            data = build.collect()
            self.run_cli("build")
        self.assertTrue(any("T3" in w for w in data["warnings"]))  # the T3 database is missing in this fixture: it is said...
        self.assertEqual([w for w in data["warnings"] if self.root in w or "nowhere" in w], [])  # ...without the machine's path
        self.assertFalse(os.path.exists(os.path.join(self.acme, "site", "office.json")))  # it names the machine's host
        self.assertIs(data["machineRoutes"], False)
        self.run_cli("build")  # the control: instance #1 writes it and says it has the routes
        self.assertTrue(os.path.exists(os.path.join(self.root, "site", "office.json")))
        self.assertIs(build.collect()["machineRoutes"], True)

    def test_autopilot_does_nothing_there(self):
        """No enrolment, no nudge, no ask, no feature stage: autopilot's agents, relay and model login are the machine's."""
        with self.on_acme(), \
                mock.patch.object(feature, "advance_all", side_effect=AssertionError("advanced a feature")), \
                mock.patch.object(autopilot, "_apply", side_effect=AssertionError("sent a nudge")), \
                mock.patch.object(levels, "check_in", side_effect=AssertionError("filed an ask")), \
                mock.patch.object(levels, "gate", side_effect=AssertionError("filed an ask")):
            for dry in (True, False):
                summary, line = autopilot.run(dry=dry)
                self.assertEqual(summary, {"paused": False, "results": {}})
                self.assertIn("does not run", line)
            code, out = self.run_cli("autopilot", "run")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.acme, "inbox.json")) and store.read("inbox.json", {}).get("items"))

    def test_no_claude_run_starts_there(self):
        with self.on_acme(), mock.patch("subprocess.Popen", side_effect=AssertionError("started claude")), \
                mock.patch("shutil.which", return_value="/usr/bin/claude"):
            for call in (lambda: runner.ClaudeRunner().launch("brief", "title"), lambda: runner._claude_command_config()):
                with self.assertRaisesRegex(store.FactoryError, "no model login"):
                    call()
            self.assertFalse(os.path.exists(store.path("runs")))
        with mock.patch("shutil.which", return_value="/usr/bin/claude"):  # the control: instance #1 gets its command
            self.assertEqual(runner._claude_command_config()[0], runner.DEFAULT_CLAUDE_BIN)

    def test_its_token_cache_does_not_keep_the_machines_sessions(self):
        """load_events fills the cache with every session on the machine; instance #1 saves it, an added instance does not."""
        def fill(since, warnings, now, cache_data=None):
            cache_data["claude"] = {"events": [{"session_id": "MARK-machine-session", "time": 1.0}]}
            return [], None
        with mock.patch.object(tokens, "load_events", side_effect=fill):
            with self.on_acme():
                tokens.token_history_and_agents([], {}, now=None)
            self.assertFalse(os.path.exists(os.path.join(self.acme, "tokens-cache.json")))
            tokens.token_history_and_agents([], {}, now=None)  # instance #1
        with open(os.path.join(self.root, "tokens-cache.json")) as f:
            self.assertIn("MARK-machine-session", f.read())


if __name__ == "__main__":
    unittest.main()
