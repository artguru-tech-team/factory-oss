"""An added instance never uses a machine credential: no gh login, no T3, no model login, no relay.
It reaches GitHub only with a token of its own, saved in its secrets/."""
import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from factory import autopilot, build, cli, config, ds_kit, feature, implement, levels, pm, questions, runner, sources, store, tokens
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
                self.assertEqual(summary, {"paused": False, "skipped": "added instance", "results": {}})
                self.assertIn("skipped", line)
            code, out = self.run_cli("autopilot", "run")
            shown = json.loads(self.run_cli("autopilot", "run", "--json")[1])
            self.assertEqual(shown, {"paused": False, "skipped": "added instance", "results": {}})  # a superset of the old shape
        self.assertEqual(code, 0)
        self.assertIn("autopilot skipped", out)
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
        """load_events fills the cache with every session on the machine; instance #1 saves it. An added instance saves
        only its own sessions, and nothing at all when it has no session set to cut the cache down by."""
        def fill(since, warnings, now, cache_data=None):
            cache_data["claude"] = {"mtime": 1, "since_sec": 0, "events": [{"session_id": "MARK-machine-session", "time": 1.0},
                                                                      {"session_id": "acme-session", "time": 2.0}], "warnings": ["MARK-machine-path"]}
            cache_data["antigravity"] = {"/MARK/machine/db": {"key": [1, 2, 3], "events": [{"session_id": "MARK-machine-session", "time": 1.0}]}}
            return [], None
        acme_cache = os.path.join(self.acme, "tokens-cache.json")
        with mock.patch.object(tokens, "load_events", side_effect=fill):
            with self.on_acme():
                tokens.token_history_and_agents([], {}, now=None)  # no session set
            self.assertFalse(os.path.exists(acme_cache))
            with self.on_acme():
                tokens.token_history_and_agents([], {}, now=None, only_sessions={"acme-session"})
            with open(acme_cache) as f:
                saved = f.read()
            self.assertIn("acme-session", saved)
            self.assertNotIn("MARK", saved)  # not the other session, the antigravity path or the machine's warning
            tokens.token_history_and_agents([], {}, now=None)  # instance #1
        with open(os.path.join(self.root, "tokens-cache.json")) as f:
            self.assertIn("MARK-machine-session", f.read())

    def test_a_second_build_of_an_added_instance_uses_its_saved_cache(self):
        usage = os.path.join(self.root, "usage.json")
        with open(usage, "w") as f:
            json.dump({"files": {}, "sessions": [], "models": []}, f)
        now = tokens.datetime.now(tokens.timezone.utc)
        os.utime(usage, (now.timestamp(), now.timestamp()))
        calls = []
        real = tokens.load

        def spy(path=None, warnings=None):
            calls.append(path)
            return real(path, warnings)

        with mock.patch.object(tokens, "cache_path", return_value=usage), mock.patch.object(tokens, "load", side_effect=spy), self.on_acme():
            for _ in range(2):
                tokens.token_history_and_agents([], {}, now=now, only_sessions={"acme-session"})
            self.assertEqual(len(calls), 1)  # the second build found the saved events
            tokens.token_history_and_agents([], {}, now=now, only_sessions={"acme-session", "another"})
            self.assertEqual(len(calls), 2)  # a different set of sessions starts the cache over

    def test_the_design_kit_checkout_is_the_machines_and_never_read_there(self):
        """kit.repo and kit.notes name paths on the machine: an added instance that sets them reads nothing from them."""
        kit = os.path.join(self.root, "machine-kit")
        os.makedirs(os.path.join(kit, "docs", "ds-migration"))
        with open(os.path.join(kit, "docs", "ds-migration", "UNITS.md"), "w") as f:
            f.write("| ID | Phase | Week | Status |\n|---|---|---|---|\n| MARK-kit-unit | 1 | 2026-W44 | planned |\n")
        notes = os.path.join(self.root, "machine-notes.json")
        with open(notes, "w") as f:
            json.dump({"status": {"MARK-kit-unit": "merged"}, "MARK": "MARK-kit-notes"}, f)
        for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "MARK-kit-commit"]):
            subprocess.run(["git", "-C", kit, *args], check=True)
        git_calls = []
        real_run = sources.run
        spy = lambda *cmd: (git_calls.append(cmd), real_run(*cmd))[1] if cmd[0] == "git" else real_run(*cmd)
        with store.bind(self.acme):
            config.set_value("kit.repo", kit)
            config.set_value("kit.notes", notes)
            config.set_value("kit.gh", REPO)
            self.run_cli("project", "add", "acme-ds", "--product", "acme-prod", "--kind", "build", "--name", "Acme kit", "--source", "ds-kit")
        with self.on_acme(), mock.patch.object(sources, "run", side_effect=spy):
            self.assertEqual((ds_kit.kit_repo(), ds_kit.kit_notes(), ds_kit.kit_gh()), (None, None, None))
            self.assertEqual(ds_kit.ds_kit(), {})
            data = build.collect()
            self.run_cli("build")
        self.assertEqual(git_calls, [])
        with open(os.path.join(self.acme, "site", "factory.html")) as f:
            page = f.read()
        for needle in ("MARK-kit", "machine-kit", "machine-notes"):
            self.assertNotIn(needle, page + json.dumps(data), needle)
        with mock.patch.object(sources, "run", side_effect=spy):  # the control: instance #1 with the same settings reads the repo
            with store.bind(self.root):
                config.set_value("kit.repo", kit)
                self.assertEqual(ds_kit.kit_repo(), kit)
                self.assertIn("MARK-kit-unit", sources.run("git", "-C", kit, "show", "main:docs/ds-migration/UNITS.md"))

    def test_usage_cache_warnings_name_no_machine_path_there(self):
        cache = os.environ["FACTORY_USAGE_CACHE"]
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        for body in ({"sessions": 1}, {"sessions": [], "models": [], "files": {"a": 1}}, {"sessions": [], "models": [], "files": {}, "version": 999}):
            with open(cache, "w") as f:
                json.dump(body, f)
            for iid, hidden in (("acme-studio", True), ("main", False)):
                warnings = []
                with mock.patch.dict(os.environ, store.instance_env(iid)):
                    try:
                        tokens.load(cache, warnings)
                    except store.FactoryError as e:
                        warnings.append(str(e))
                self.assertTrue(warnings, body)
                self.assertEqual(any(self.root in w for w in warnings), not hidden, (iid, warnings))


class AddedInstanceOwnTokenTest(unittest.TestCase):
    """With its own token in its secrets/, an added instance reaches gh, and gh sees only that token and an empty
    config dir of the instance's: never the machine's GH_TOKEN, GITHUB_TOKEN or gh login."""

    run_cli, calls, on_acme = AddedInstanceNoGithubTest.run_cli, AddedInstanceNoGithubTest.calls, AddedInstanceNoGithubTest.on_acme

    def setUp(self):
        AddedInstanceNoGithubTest.setUp(self)
        shim = os.path.join(self.root, "bin", "gh")
        with open(shim, "w") as f:  # log the credentials gh would use with each call
            f.write(f"#!/bin/sh\necho \"token=$GH_TOKEN github=$GITHUB_TOKEN host=$GH_HOST ent=$GH_ENTERPRISE_TOKEN "
                    f"config=$GH_CONFIG_DIR $@\" >> {self.log}\necho '{{}}'\n")
        machine = mock.patch.dict(os.environ, {"GH_TOKEN": "MACHINE-TOKEN", "GITHUB_TOKEN": "MACHINE-TOKEN",
                                               "GH_HOST": "MACHINE-HOST", "GH_ENTERPRISE_TOKEN": "MACHINE-TOKEN"})
        machine.start()
        self.addCleanup(machine.stop)
        with store.bind(self.acme), mock.patch("sys.stdin", io.StringIO("acme-own-token\n")):
            self.run_cli("secret", "set", sources.GITHUB_TOKEN)

    def assert_only_the_instance_token(self, n):
        calls = self.calls()
        self.assertEqual(len(calls), n, calls)
        cfg = os.path.join(self.acme, sources.GH_CONFIG)
        for line in calls:
            self.assertTrue(line.startswith(f"token=acme-own-token github= host= ent= config={cfg} "), line)
            self.assertNotIn("MACHINE", line)
        self.assertFalse(os.path.exists(os.path.join(cfg, "hosts.yml")))  # nothing of the machine's gh login copied in

    def test_every_gh_path_uses_the_instance_token(self):
        with self.on_acme():
            self.assertTrue(sources.github_allowed())
            sources.run("gh", "api", "user")
            feature._gh("api", "user")
            questions._trees.clear()
            questions._tree(REPO)
        self.assert_only_the_instance_token(3)

    def test_the_tree_cache_is_per_instance(self):
        questions._trees.clear()
        with self.on_acme():
            questions._tree(REPO)
        questions._tree(REPO)  # instance #1 reads it again with its own login, never acme's cached tree
        calls = self.calls()
        self.assertEqual(len(calls), 2, calls)
        self.assertTrue(calls[1].startswith("token=MACHINE-TOKEN"), calls)

    def test_the_pm_pr_state_cache_is_per_instance(self):
        caches = []
        src = {"rel": {}, "repos": {}, "sigs": [], "protos": [], "merged": {}, "shipped": {}}
        project = {"id": "acme-proj", "prs": [f"{REPO}#7"], "phases": [], "createdAt": "2026-10-20T00:00:00Z"}
        with mock.patch.object(pm.sources, "pr_state", side_effect=lambda *a, cache, **k: caches.append(cache) or (None, None)):
            with self.on_acme():
                pm._reached("A", "acme-prod", project, None, src, pm.datetime.now(pm.timezone.utc), [])
            pm._reached("A", "acme-prod", project, None, src, pm.datetime.now(pm.timezone.utc), [])
        self.assertEqual(len(caches), 2)
        self.assertIsNot(caches[0], caches[1])  # a PR state read with acme's token never answers instance #1

    def test_git_of_the_merge_signs_in_with_the_instance_token(self):
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "MACHINE-AGENT"}), self.on_acme(), \
                mock.patch.object(implement.subprocess, "run") as run:
            implement._git(self.root, "fetch", "origin")
        env = run.call_args.kwargs["env"]
        self.assertEqual((env["GH_TOKEN"], env["GIT_CONFIG_GLOBAL"]), ("acme-own-token", os.devnull))
        self.assertEqual(env["HOME"], os.path.join(self.acme, sources.GH_HOME))  # never the machine's ~/.netrc
        self.assertEqual(os.listdir(env["HOME"]), [])
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertNotIn("MACHINE-TOKEN", env.values())

    def test_an_added_instance_runs_only_local_git(self):
        repo = os.path.join(self.root, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True)
        with self.on_acme():
            for argv in (("git", "-C", repo, "fetch", "origin"), ("/usr/bin/git", "-c", "x.y=1", "push"),
                         ("git", "archive", "--remote=origin", "HEAD"), ("git", "remote", "update"),
                         ("git", "-C", repo, "diff")):
                with self.assertRaises(sources.GithubRefused, msg=argv):
                    sources.run(*argv)
            self.assertEqual(sources.run("git", "-C", repo, "rev-parse", "--is-inside-work-tree").strip(), "true")

    def test_the_git_env_of_an_added_instance_has_no_machine_credential(self):
        repo = os.path.join(self.root, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "config", "credential.helper", "store"], check=True)  # the repo's own helper
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "MACHINE-AGENT"}):
            env = sources.no_credentials_env()
        helpers = subprocess.run(["git", "-C", repo, "config", "--get-all", "credential.helper"], env=env,
                                 capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(helpers[-2:], ["store", ""])  # the command-level empty helper comes last and resets the list
        self.assertEqual((env["GIT_CONFIG_GLOBAL"], env["GIT_NO_LAZY_FETCH"]), (os.devnull, "1"))
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"} & set(env))

    def test_git_of_the_merge_on_instance_1_keeps_the_machine_login(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/machine/config"}), \
                mock.patch.object(implement.subprocess, "run") as run:
            implement._git(self.root, "fetch", "origin")
        env = run.call_args.kwargs["env"]
        self.assertEqual((env["GH_TOKEN"], env["XDG_CONFIG_HOME"]), ("MACHINE-TOKEN", "/machine/config"))

    def test_git_of_the_merge_needs_the_instance_token(self):
        os.remove(os.path.join(self.acme, "secrets", sources.GITHUB_TOKEN))
        with self.on_acme(), self.assertRaises(sources.GithubRefused):
            implement._git(self.root, "status")

    def test_an_unreadable_token_says_so(self):
        os.chmod(os.path.join(self.acme, "secrets", sources.GITHUB_TOKEN), 0o644)
        with self.on_acme():
            self.assertFalse(sources.github_allowed())
            with self.assertRaisesRegex(sources.GithubRefused, "cannot be read") as caught:
                sources.run("gh", "api", "user")
        self.assertNotIn(self.root, str(caught.exception))  # the machine's paths never reach the instance's page
        self.assertEqual(self.calls(), [])

    def test_a_token_on_two_lines_says_it_cannot_be_read(self):
        path = os.path.join(self.acme, "secrets", sources.GITHUB_TOKEN)
        with open(path, "w") as f:
            f.write("one\ntwo\n")
        with self.on_acme():
            self.assertFalse(sources.github_allowed())
            with self.assertRaisesRegex(sources.GithubRefused, "cannot be read"):
                sources.run("gh", "api", "user")

    def test_instance_1_keeps_the_machine_login(self):
        sources.run("gh", "api", "user")
        self.assertTrue(self.calls()[0].startswith("token=MACHINE-TOKEN"), self.calls())

    def test_another_added_instance_does_not_get_this_token(self):
        write_registry(self.root, {"other": {"name": "Other", "dir": "instances/other"}})
        other = os.path.join(self.root, "instances", "other")
        store.mkdir(other)
        with mock.patch.dict(os.environ, store.instance_env("other")):
            self.assertFalse(sources.github_allowed())
            with self.assertRaisesRegex(sources.GithubRefused, "factory --instance other secret set github-token"):
                sources.run("gh", "api", "user")
        self.assertEqual(self.calls(), [])

if __name__ == "__main__":
    unittest.main()
