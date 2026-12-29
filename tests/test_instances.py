"""The instance registry and the per-request binding of store.home()."""
import ast
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from factory import cli, config, cron, doctor, instances, store, team

TEAM = {"people": {"olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"}}}


def write_registry(root, extra=None):
    reg = {"version": 1, "instances": {
        "main": {"name": "Demo instance", "dir": ".", "primary": True},
        "acme-studio": {"name": "Acme Studio", "dir": "instances/acme-studio"}, **(extra or {})}}
    with open(os.path.join(root, "instances.json"), "w", encoding="utf-8") as f:
        json.dump(reg, f)
    store.forget_instances()


def tree(root):
    """{relative path: sha256} of every file under root."""
    out = {}
    for d, _, files in os.walk(root):
        for name in files:
            p = os.path.join(d, name)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = hashlib.sha256(f.read()).hexdigest()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.root})
        env.start()
        self.addCleanup(env.stop)
        flag = mock.patch.object(store, "REQUIRE_BOUND", False)
        flag.start()
        self.addCleanup(flag.stop)
        store.forget_instances()
        self.addCleanup(store.forget_instances)


class BindTest(Base):
    def test_two_threads_never_share_a_binding(self):
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        both = threading.Barrier(2, timeout=5)

        def see(d):
            with store.bind(d):
                both.wait()  # each thread now holds its own binding at the same time
                return store.home(), store.path("x")

        with concurrent.futures.ThreadPoolExecutor(2) as ex:
            got = list(ex.map(see, (a, b)))
        self.assertEqual(got, [(a, os.path.join(a, "x")), (b, os.path.join(b, "x"))])
        self.assertEqual(store.home(), self.root)  # the binding ended with the block

    def test_no_binding_is_an_error_once_the_server_requires_one(self):
        store.REQUIRE_BOUND = True
        with self.assertRaises(store.FactoryError):
            store.home()
        with self.assertRaises(store.FactoryError):
            store.path("config.json")
        with store.bind(self.root):
            self.assertEqual(store.home(), self.root)

    def test_a_helper_thread_keeps_the_binding_only_through_carry(self):
        store.REQUIRE_BOUND = True
        d = os.path.join(self.root, "a")
        with store.bind(d), concurrent.futures.ThreadPoolExecutor(2) as ex:
            lost = ex.submit(store.home)
            kept = ex.submit(store.carry(store.home))
            mapped = list(store.pmap(ex, lambda i: (i, store.home()), [1, 2, 3]))
            with self.assertRaises(store.FactoryError):
                lost.result()
            self.assertEqual(kept.result(), d)
            self.assertEqual(mapped, [(1, d), (2, d), (3, d)])


class RegistryTest(Base):
    def test_no_file_is_single_instance_mode(self):
        self.assertIsNone(store.instances())
        with self.assertRaises(store.FactoryError):
            store.instance_dir("main")

    def test_ids_resolve_to_homes_inside_the_home(self):
        write_registry(self.root)
        self.assertEqual(store.primary_id(), "main")
        self.assertEqual(store.instance_dir("main"), self.root)
        self.assertEqual(store.instance_dir("acme-studio"), os.path.join(self.root, "instances", "acme-studio"))
        with self.assertRaises(store.FactoryError):
            store.instance_dir("nope")

    def test_a_dir_outside_the_home_is_refused(self):
        for bad in ("../elsewhere", "/etc", "instances/other", "instances/../.."):
            write_registry(self.root, {"evil": {"name": "x", "dir": bad}})
            with self.assertRaises(store.FactoryError, msg=bad):
                store.instances()
        write_registry(self.root, {"second": {"name": "x", "dir": ".", "primary": True}})  # two primaries
        with self.assertRaises(store.FactoryError):
            store.instances()
        write_registry(self.root, {"Bad_Id": {"name": "x", "dir": "instances/Bad_Id"}})
        with self.assertRaises(store.FactoryError):
            store.instances()

    def test_a_broken_registry_fails_loudly(self):
        for text in ("{", "[]", '{"instances": {}}'):
            with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:
                f.write(text)
            with self.assertRaises(store.FactoryError, msg=text):
                store.instances()

    def test_a_home_with_instances_and_no_team_grants_nothing(self):
        self.assertTrue(team.person("who@example.com").owner)  # one instance, no team: as before
        write_registry(self.root)
        self.assertEqual(team.person("who@example.com"), team.Who(email="who@example.com"))
        config.set_value("team", TEAM)
        self.assertTrue(team.person("olive@example.com").owner)


class InitTest(Base):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_init_needs_a_team(self):
        code, _, err = self.run_cli("instances", "init", "--name", "Demo instance")
        self.assertEqual(code, 1)
        self.assertIn("no team", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "instances.json")))

    def test_init_needs_an_owner_in_the_team(self):
        store.write("config.json", {"team": {"people": {"pat": {"name": "Pat", "email": "pat@example.com"}}}})  # hand-edited
        code, _, err = self.run_cli("instances", "init", "--name", "Demo instance")
        self.assertEqual(code, 1)
        self.assertIn("owner", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "instances.json")))

    def test_init_writes_only_the_registry(self):
        config.set_value("team", TEAM)
        store.write("inbox.json", {"seq": 1, "resolved": [], "items": []})
        before = tree(self.root)
        code, _, _ = self.run_cli("instances", "init", "--name", "Demo instance")
        self.assertEqual(code, 0)
        after = tree(self.root)
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)  # nothing rewritten
        self.assertEqual(set(after) - set(before) - {".lock"}, {"instances.json"})
        self.assertEqual(store.primary_id(), "main")
        self.assertEqual(store.instances()["main"]["name"], "Demo instance")
        code, _, err = self.run_cli("instances", "init", "--name", "Again")
        self.assertEqual(code, 1)
        self.assertIn("already", err)
        self.assertEqual(tree(self.root).get("instances.json"), after["instances.json"])

    def test_the_guide_lists_every_instance_command(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "docs", "INSTANCES.md"), encoding="utf-8") as f:
            guide = f.read()
        para = guide[guide.index("The commands that run on an"):guide.index("`INSTANCE_COMMANDS` in")]
        self.assertEqual(set(re.findall(r"`([a-z]+)`", para)), set(cli.INSTANCE_COMMANDS))

    def test_machine_commands_refuse_an_instance(self):
        write_registry(self.root)
        for argv in (["instances", "list"], ["serve"], ["office", "serve-public"], ["office", "serve-suggest"],
                     ["share", "serve"], ["relay", "list"], ["quota"], ["dispatch", "list"], ["build"], ["cron", "sync"], ["inbox", "sweep"]):
            for env in ({}, {"FACTORY_INSTANCE": "acme-studio"}):
                with mock.patch.dict(os.environ, env), mock.patch.object(cli, "serve") as srv:
                    code, _, err = self.run_cli(*([] if env else ["--instance", "acme-studio"]), *argv)
                self.assertEqual(code, 1, (argv, env))
                self.assertIn("uses the machine", err)
                self.assertFalse(srv.called)

    def test_an_instance_command_runs_on_the_instance(self):
        write_registry(self.root)
        acme = store.instance_dir("acme-studio")
        with store.bind(acme):
            config.set_value("owner.name", "Acme owner")
        code, out, _ = self.run_cli("--instance", "acme-studio", "product", "list")
        self.assertEqual(code, 0)
        self.assertEqual(self.run_cli("--instance", "acme-studio", "config", "get", "owner.name")[1].strip(), "Acme owner")

    def test_a_secondary_instance_with_no_team_grants_nothing_under_the_flag(self):
        """--instance moves FACTORY_HOME to the instance, so the registry must stay readable from the machine home
        in the command and in its children; otherwise a home with no team would look like a single-owner install."""
        write_registry(self.root)
        acme = store.instance_dir("acme-studio")
        store.mkdir(acme)  # no team in it
        seen = {}
        probe = ("from factory import store, team; "
                 "print(store.instances() is not None, team.person('x@example.com').owner, store.root())")
        repo = os.path.dirname(os.path.dirname(os.path.abspath(cli.__file__)))

        def whoami_probe(a):
            seen["parent"] = (store.instances() is not None, team.person("x@example.com").owner, store.root(), store.home())
            seen["child"] = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                                           env={**os.environ, "PYTHONPATH": repo}, cwd=repo).stdout.split()
            return {}, "ok"
        with mock.patch.object(cli, "config_get", whoami_probe):
            code, _, err = self.run_cli("--instance", "acme-studio", "config", "get", "x")
        self.assertEqual(code, 0, err)
        self.assertEqual(seen["parent"], (True, False, self.root, acme))  # registry seen, nobody is owner
        self.assertEqual(seen["child"], ["True", "False", self.root])
        self.assertNotIn("FACTORY_MACHINE_HOME", os.environ)  # restored afterwards
        self.assertEqual(os.environ["FACTORY_HOME"], self.root)
        self.assertTrue(team.person("x@example.com").owner is False)  # still multi-instance from instance #1's home

    def test_a_bad_instance_id_is_named_before_the_command_is_refused(self):
        write_registry(self.root)
        for cmd in (("loop", "record", "p", "c", "--value", "1", "--kept"), ("serve",)):
            code, _, err = self.run_cli("--instance", "nope", *cmd)
            self.assertEqual(code, 1)
            self.assertIn("no instance", err)
            self.assertNotIn("uses the machine", err)
        code, _, err = self.run_cli("--instance", "acme-studio", "serve")  # a real id, a machine command
        self.assertIn("uses the machine", err)

    def test_loop_and_update_children_still_see_the_machine_home(self):
        write_registry(self.root)
        acme = store.instance_dir("acme-studio")
        store.mkdir(acme)
        probe = "import os; print(os.environ.get('FACTORY_MACHINE_HOME'), os.environ.get('FACTORY_HOME'))"
        repo = os.path.dirname(os.path.dirname(os.path.abspath(cli.__file__)))
        seen = {}

        def child(name):
            def fn(a):
                seen[name] = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                                            env={**os.environ, "PYTHONPATH": repo}, cwd=repo).stdout.split()
                return {}, "ok"
            return fn
        with mock.patch.object(cli, "loop_record", child("loop")), mock.patch.object(cli, "update", child("update")):
            for name, argv in (("loop", ("loop", "record", "p", "c", "--value", "1", "--kept")),
                               ("update", ("update", "p", "--health", "on-track", "--agent", "a", "text"))):
                code, _, err = self.run_cli("--instance", "acme-studio", *argv)
                self.assertEqual(code, 0, err)
                self.assertEqual(seen[name], [self.root, acme], name)

    def test_answers_and_resolve_under_an_instance_never_reach_a_thread(self):
        """An item of a second instance may name any thread id. `answers` reads, `resolve` closes the item and
        stales its queued entries; neither relays, and neither touches T3."""
        from factory import relay, t3
        write_registry(self.root)
        acme = store.instance_dir("acme-studio")
        store.mkdir(acme)
        with store.bind(acme):
            store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
                {"id": "d1", "project": "ds", "kind": "urgent", "title": "t", "thread": "t-of-instance-1",
                 "options": [["a", "A"]]}]})
            store.write("answers.json", {"d1": {"choice": "a", "note": "n", "at": "2026-01-01T00:00:00Z"}})
        calls = mock.Mock()
        with mock.patch.object(relay, "enqueue", calls.enqueue), mock.patch.object(relay, "enqueue_message", calls.message), \
                mock.patch.object(relay, "send_queued", calls.send), mock.patch.object(relay, "is_thread_live", calls.live), \
                mock.patch.object(t3, "connect", calls.t3):
            code, out, err = self.run_cli("--instance", "acme-studio", "answers", "--id", "d1")
            self.assertEqual(code, 0, err)
            self.assertIn("d1\ta", out)
            code, _, err = self.run_cli("--instance", "acme-studio", "resolve", "d1")
            self.assertEqual(code, 0, err)
        self.assertEqual(calls.mock_calls, [])
        with store.bind(acme):
            self.assertEqual([x["id"] for x in store.inbox()["resolved"]], ["d1"])

    def test_list_and_show(self):
        code, out, _ = self.run_cli("--json", "instances", "list")
        self.assertEqual((code, json.loads(out)), (0, {"instances": []}))
        write_registry(self.root)
        code, out, _ = self.run_cli("--json", "instances", "list")
        self.assertEqual([r["id"] for r in json.loads(out)["instances"]], ["main", "acme-studio"])
        code, out, _ = self.run_cli("--json", "instances", "show", "acme-studio")
        self.assertEqual(json.loads(out)["path"], os.path.join(self.root, "instances", "acme-studio"))
        self.assertEqual(self.run_cli("instances", "show", "nope")[0], 1)

    def test_the_instance_flag_and_variable_pick_the_home(self):
        write_registry(self.root)
        acme = store.instance_dir("acme-studio")
        with store.bind(acme):
            config.set_value("owner.name", "Acme owner")
        config.set_value("owner.name", "Main owner")
        for argv, env in ((["--instance", "acme-studio"], {}), ([], {"FACTORY_INSTANCE": "acme-studio"})):
            with mock.patch.dict(os.environ, env):
                code, out, _ = self.run_cli(*argv, "config", "get", "owner.name")
                self.assertEqual((code, out.strip()), (0, "Acme owner"))
                self.assertEqual(os.environ["FACTORY_HOME"], self.root)  # restored after the command
                self.assertEqual(os.environ.get("FACTORY_INSTANCE"), env.get("FACTORY_INSTANCE"))
        code, out, _ = self.run_cli("config", "get", "owner.name")  # no flag: instance #1, as every cron line does
        self.assertEqual((code, out.strip()), (0, "Main owner"))
        code, out, _ = self.run_cli("--instance", "main", "config", "get", "owner.name")
        self.assertEqual((code, out.strip()), (0, "Main owner"))
        self.assertEqual(self.run_cli("--instance", "nope", "config", "get", "owner.name")[0], 1)


class AddTest(Base):
    ARGS = ("instances", "add", "north-shop", "--name", "North Shop", "--owner-email", "Nora@Example.com",
            "--owner-name", "Nora", "--product", "shop", "--product-name", "Sample Store")

    run_cli = InitTest.run_cli

    def setUp(self):
        super().setUp()
        config.set_value("team", TEAM)
        write_registry(self.root)

    def test_needs_instances_enabled(self):
        os.remove(os.path.join(self.root, "instances.json"))
        store.forget_instances()
        code, _, err = self.run_cli(*self.ARGS)
        self.assertEqual(code, 1)
        self.assertIn("instances init", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "instances", "north-shop")))

    def test_creates_a_home_with_its_owner_and_first_product(self):
        code, out, err = self.run_cli(*self.ARGS)
        self.assertEqual(code, 0, err)
        entry = store.instances()["north-shop"]
        self.assertEqual((entry["name"], entry["dir"]), ("North Shop", "instances/north-shop"))
        self.assertNotIn("primary", entry)
        d = store.instance_dir("north-shop")
        with store.bind(d, "north-shop"):
            self.assertFalse(store.is_primary())
            who = team.person("nora@example.com")
            self.assertTrue(who.owner)
            self.assertEqual(who.name, "Nora")
            self.assertFalse(team.person("olive@example.com").owner)  # instance #1's owner is not on it
            self.assertEqual(store.products()["shop"]["name"], "Sample Store")
            self.assertEqual(store.products()["shop"]["repos"], [])  # no machine repo: its own token comes later
        code, out, _ = self.run_cli("--instance", "north-shop", "product", "list")
        self.assertEqual(code, 0)
        self.assertIn("shop", out)
        with store.bind(self.root, "main"):  # instance #1 is untouched
            self.assertTrue(team.person("olive@example.com").owner)
            self.assertNotIn("shop", store.products())

    def test_refusals_change_nothing(self):
        before = tree(self.root)
        for argv, says in (
                (("instances", "add", "acme-studio", "--name", "New", "--owner-email", "n@example.com",
                  "--owner-name", "N", "--product", "p"), "already exists"),
                (("instances", "add", "new-one", "--name", " acme STUDIO ", "--owner-email", "n@example.com",
                  "--owner-name", "N", "--product", "p"), "named"),
                (("instances", "add", "new-one", "--name", "New", "--owner-email", "not-an-email",
                  "--owner-name", "N", "--product", "p"), "email"),
                (("instances", "add", "Bad_Id", "--name", "New", "--owner-email", "n@example.com",
                  "--owner-name", "N", "--product", "p"), "instance id"),
                (("instances", "add", "new-one", "--name", "New", "--owner-email", "n@example.com",
                  "--owner-name", "  ", "--product", "p"), "owner name"),
                (("instances", "add", "new-one", "--name", "x" * 81, "--owner-email", "n@example.com",
                  "--owner-name", "N", "--product", "p"), "at most"),
                (("instances", "add", "new-one", "--name", "New", "--owner-email", "n@example.com",
                  "--owner-name", "N\nM", "--product", "p"), "one line")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(says, err)
        self.assertEqual({k: v for k, v in tree(self.root).items() if k != ".lock"},
                         {k: v for k, v in before.items() if k != ".lock"})

    def test_a_folder_already_there_is_never_adopted(self):
        stray = os.path.join(self.root, "instances", "north-shop")
        store.mkdir(stray)
        with open(os.path.join(stray, "config.json"), "w") as f:
            f.write("{}")
        code, _, err = self.run_cli(*self.ARGS)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertNotIn("north-shop", store.instances())
        with open(os.path.join(stray, "config.json")) as f:
            self.assertEqual(f.read(), "{}")

    def test_a_failed_write_leaves_no_half_made_instance(self):
        real = store.write
        for broken in ("products.json", "instances.json"):  # the home, then the registry entry written last
            def fail(rel, data):
                if rel == broken:
                    raise OSError("disk full")
                return real(rel, data)
            with mock.patch.object(store, "write", fail):
                code, _, err = self.run_cli(*self.ARGS)
            self.assertEqual(code, 1, broken)
            self.assertNotIn("north-shop", store.instances(), broken)
            self.assertFalse(os.path.exists(os.path.join(self.root, "instances", "north-shop")), broken)
        self.assertEqual(self.run_cli(*self.ARGS)[0], 0)  # nothing left behind blocks the retry

    def test_a_blank_product_name_falls_back_to_the_key(self):
        code, _, err = self.run_cli(*self.ARGS[:-1], "   ")
        self.assertEqual(code, 0, err)
        with store.bind(store.instance_dir("north-shop")):
            self.assertEqual(store.products()["shop"]["name"], "shop")


class SampleTest(Base):
    ARGS = AddTest.ARGS
    run_cli = InitTest.run_cli

    def setUp(self):
        super().setUp()
        config.set_value("team", TEAM)
        write_registry(self.root)
        self.main_before = self.main_data()

    def main_data(self):
        return {k: v for k, v in tree(self.root).items()
                if not k.startswith("instances" + os.sep)
                and k not in ("instances.json", ".lock", "events.jsonl", "events.1.jsonl", "events.lock")}

    def add(self, *extra):
        code, _, err = self.run_cli(*self.ARGS, *extra)
        self.assertEqual(code, 0, err)
        return store.instance_dir("north-shop")

    def assert_main_untouched(self):
        self.assertEqual(self.main_data(), self.main_before)

    def test_create_with_sample(self):
        d = self.add()
        with store.bind(d, "north-shop"):
            box = store.inbox()
            self.assertEqual(len(box["items"]), 3)
            self.assertEqual([x["title"] for x in box["items"]], [
                "Review the starter launch plan for Sample Store",
                "Approve the first Sample Store release checklist",
                "Connect a data source for Sample Store"])
            for item in box["items"]:
                self.assertEqual((item["kind"], item["from"]), ("applied", "starter"))
                self.assertEqual(item["reco"], "a")
                self.assertEqual(item["options"][0], ["a", "Approve"])
            projects = store.projects()
            self.assertEqual(len(projects), 2)
            self.assertEqual({p["name"] for p in projects},
                             {"Sample Store launch", "Sample Store import fix"})
            self.assertTrue(all(p["kind"] == "build" and p["product"] == "shop" for p in projects))
            launch = next(p for p in projects if p["name"] == "Sample Store launch")
            extra = store.read("agents-extra.json", {})
            agent = extra["planner1"]
            self.assertEqual((agent["state"], agent["task"], agent["product"], agent["project"]),
                             ("waiting", "Sample Store starter plan", "shop", launch["id"]))
            self.assertTrue(agent["since"] and agent["updatedAt"])
            starter = config.get("starter")
            self.assertTrue(starter["sample"])
            self.assertEqual(starter["items"], [x["id"] for x in box["items"]])
            self.assertEqual(sorted(starter["projects"]), sorted([["shop", p["id"]] for p in projects]))
            self.assertEqual(starter["agents"], ["planner1"])
            self.assertEqual(store.products()["shop"]["name"], "Sample Store")
        self.assert_main_untouched()

    def test_create_without_sample(self):
        d = self.add("--no-sample")
        with store.bind(d, "north-shop"):
            self.assertEqual(store.inbox()["items"], [])
            self.assertEqual(store.projects(), [])
            self.assertNotIn("planner1", store.read("agents-extra.json", {}))
            self.assertIsNone(config.get("starter"))
            self.assertEqual(store.products()["shop"]["name"], "Sample Store")
            self.assertTrue(team.person("nora@example.com").owner)
        self.assert_main_untouched()

    def test_sample_remove_deletes_only_the_sample_content(self):
        d = self.add()
        with store.bind(d, "north-shop"):
            sample_ids = [x["id"] for x in store.inbox()["items"]]
            store.resolve_item(sample_ids[0])  # a resolved sample item is history: removal leaves it alone
            launch = next(p for p in store.projects() if p["name"] == "Sample Store launch")
            unrelated = store.add_ask_item(launch["id"], "applied", "Keep me", "Keep me", "Not sample", [["a", "Yes"]],
                                           "a", "not sample", "owner", None)  # real work filed on a sample project
        code, _, err = self.run_cli("--instance", "north-shop", "sample", "remove")
        self.assertEqual(code, 0, err)
        with store.bind(d, "north-shop"):
            box = store.inbox()
            self.assertEqual([x["id"] for x in box["items"]], [unrelated["id"]])
            self.assertEqual([x["id"] for x in box["resolved"]], [sample_ids[0]])
            projects = {p["name"]: p for p in store.projects()}  # closed, not deleted
            self.assertEqual(len(projects), 2)
            self.assertIsNone(projects["Sample Store launch"].get("closedAt"))  # it has real work: it stays open
            self.assertEqual(projects["Sample Store import fix"].get("closeNote"), "Sample content removed.")
            self.assertTrue(projects["Sample Store import fix"].get("closedAt"))
            again = store.add_project("shop", "build", "Sample Store import fix 2")
            self.assertNotIn(again["id"], {p["id"] for p in projects.values()})  # a closed sample id is never given again
            self.assertIn("planner1", store.read("agents-extra.json", {}))  # its project, the launch, stays open
            self.assertEqual(config.get("starter"), {"sample": False})
            self.assertEqual(store.products()["shop"]["name"], "Sample Store")
            self.assertTrue(team.person("nora@example.com").owner)
        code, _, err = self.run_cli("--instance", "north-shop", "sample", "remove")
        self.assertEqual(code, 1)
        self.assertIn("no sample content", err)
        self.assert_main_untouched()

    def test_a_broken_marker_is_refused_before_anything_is_removed(self):
        d = self.add()
        for key, bad in (("projects", [["shop"]]), ("items", [["d1"]]), ("agents", "planner1"), ("agents", 5)):  # hand edits
            with store.bind(d, "north-shop"):
                good = config.get("starter")
                config.update("starter", lambda m: {**m, key: bad})
                before = len(store.inbox()["items"])
            code, _, err = self.run_cli("--instance", "north-shop", "sample", "remove")
            self.assertEqual(code, 1, (key, bad))
            self.assertIn(f"starter.{key}", err)
            with store.bind(d, "north-shop"):
                self.assertEqual(len(store.inbox()["items"]), before)
                self.assertIn("planner1", store.read("agents-extra.json", {}))
                self.assertFalse(any(p.get("closedAt") for p in store.projects()))
                config.update("starter", lambda m: good)

    def test_remove_keeps_a_used_project_and_a_later_agent_under_the_sample_handle(self):
        d = self.add()
        with store.bind(d, "north-shop"):
            fix = next(p for p in store.projects() if p["name"] == "Sample Store import fix")
            store.save_project({**fix, "next": ["ship the importer"]})  # the owner planned real work on it
            extra = store.read("agents-extra.json", {})
            store.write("agents-extra.json", {**extra, "planner1": {**extra["planner1"], "project": "other"}})
            done = instances.remove_sample()
            self.assertEqual((done["kept"], done["agents"]), ([fix["id"]], []))
            self.assertIsNone(store.find_project(fix["id"]).get("closedAt"))
            self.assertIn("planner1", store.read("agents-extra.json", {}))  # not the sample row any more

    def test_remove_keeps_a_project_with_updates_and_its_agent(self):
        d = self.add()
        with store.bind(d, "north-shop"):
            launch = next(p for p in store.projects() if p["name"] == "Sample Store launch")
            store.append_line(f"updates/{launch['id']}.jsonl", {"text": "started the real launch"})
            done = instances.remove_sample()
            self.assertEqual((done["kept"], done["agents"]), ([launch["id"]], []))  # planner1 works on the kept project
            self.assertIn("planner1", store.read("agents-extra.json", {}))

    def test_remove_and_keep_refuse_an_instance_without_sample_content(self):
        self.add("--no-sample")
        for what in ("remove", "keep"):
            code, _, err = self.run_cli("--instance", "north-shop", "sample", what)
            self.assertEqual(code, 1, what)
            self.assertIn("no sample content", err)

    def test_a_remove_that_fails_halfway_is_finished_by_the_next_one(self):
        d = self.add()
        real, calls = store.write, []
        def failing(rel, data):  # the second sample project cannot be saved
            if "/projects/" in rel:
                calls.append(rel)
                if len(calls) == 2:
                    raise OSError("disk full")
            return real(rel, data)
        with store.bind(d, "north-shop"), mock.patch.object(store, "write", failing):
            with self.assertRaises(OSError):
                instances.remove_sample()
        with store.bind(d, "north-shop"):
            self.assertTrue(config.get("starter")["sample"])  # the marker is cleared last: Remove can run again
            done = instances.remove_sample()
            self.assertEqual(len(done["projects"]), 2)
            self.assertTrue(all(p.get("closedAt") for p in store.projects()))
            self.assertNotIn("planner1", store.read("agents-extra.json", {}))
            self.assertFalse(config.get("starter")["sample"])

    def test_sample_keep_keeps_everything(self):
        d = self.add()
        with store.bind(d, "north-shop"):
            ids = [x["id"] for x in store.inbox()["items"]]
            pids = sorted(p["id"] for p in store.projects())
        code, _, err = self.run_cli("--instance", "north-shop", "sample", "keep")
        self.assertEqual(code, 0, err)
        with store.bind(d, "north-shop"):
            self.assertEqual([x["id"] for x in store.inbox()["items"]], ids)
            self.assertEqual(sorted(p["id"] for p in store.projects()), pids)
            self.assertIn("planner1", store.read("agents-extra.json", {}))
            self.assertEqual(config.get("starter"), {"sample": False})
            self.assertEqual(store.products()["shop"]["name"], "Sample Store")
            self.assertTrue(team.person("nora@example.com").owner)
        code, _, err = self.run_cli("--instance", "north-shop", "sample", "keep")
        self.assertEqual(code, 1)
        self.assertIn("no sample content", err)
        self.assert_main_untouched()


class EachTest(Base):
    """`instances each -- <cmd>`: what cron wraps around the jobs that work on one instance's data."""

    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.root, "ran.txt")
        # the command notes the home, the machine home, then exits with 3 when $EXIT_ON
        # matches "1" (it ran on an added instance) or "-" (it ran on instance #1)
        self.cmd = [sys.executable, "-c",
                    "import os,sys\n"
                    "h=os.environ['FACTORY_HOME']; m=os.environ.get('FACTORY_MACHINE_HOME','-')\n"
                    "added='1' if m not in ('-', h) else '-'\n"
                    "open(sys.argv[1],'a').write(h+'|'+m+'\\n')\n"
                    "sys.exit(3 if os.environ.get('EXIT_ON')==added else 0)", self.out]

    def each(self, *cmd, env=None):
        err = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
            code = cli.main(["instances", "each", "--", *(cmd or self.cmd)])
        return code, out.getvalue(), err.getvalue()

    def ran(self):
        with open(self.out) as f:
            return [line.split("|") for line in f.read().splitlines()]

    def test_the_command_runs_once_per_instance_with_its_home(self):
        write_registry(self.root)
        code, out, _ = self.each()
        self.assertEqual(code, 0)
        self.assertEqual(self.ran(), [[self.root, self.root], [os.path.join(self.root, "instances", "acme-studio"), self.root]])
        self.assertIn("main: exit 0", out)
        self.assertEqual(os.environ["FACTORY_HOME"], self.root)  # the parent is unchanged

    def test_a_failed_run_fails_the_command_and_the_other_instances_still_run(self):
        write_registry(self.root)
        code, out, _ = self.each(env={"EXIT_ON": "-"})  # fails on instance #1 only
        self.assertEqual(code, 1)
        self.assertEqual(len(self.ran()), 2)
        self.assertIn("main: exit 3", out)
        self.assertIn("acme-studio: exit 0", out)

    def test_a_command_that_cannot_start_is_a_failed_run_too(self):
        write_registry(self.root)
        code, out, _ = self.each(os.path.join(self.root, "no-such-program"))
        self.assertEqual(code, 1)
        self.assertIn("main: exit 127", out)
        self.assertIn("acme-studio: exit 127", out)

    def test_instance_1_runs_first_even_when_an_added_instance_is_listed_before_it(self):
        reg = {"version": 1, "instances": {
            "acme-studio": {"name": "Acme Studio", "dir": "instances/acme-studio"},
            "main": {"name": "Demo instance", "dir": ".", "primary": True}}}
        with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:
            json.dump(reg, f)
        self.each()
        self.assertEqual([h for h, _ in self.ran()], [self.root, os.path.join(self.root, "instances", "acme-studio")])

    def run_each(self, *flags, cmd=None):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
            code = cli.main(["instances", "each", *flags, "--", *(cmd or self.cmd)])
        return code, out.getvalue(), err.getvalue()

    HANG = ("import os,sys,time\n"
            "open(sys.argv[1],'a').write(os.environ['FACTORY_HOME']+'\\n')\n"
            "time.sleep(60 if os.environ['FACTORY_HOME'].endswith('aaa-stuck') else 0)")

    def test_a_run_that_hangs_is_killed_and_the_instances_after_it_wait_for_no_one(self):
        with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:  # the stuck one is listed first
            json.dump({"version": 1, "instances": {
                "aaa-stuck": {"name": "Stuck", "dir": "instances/aaa-stuck"},
                "main": {"name": "Demo instance", "dir": ".", "primary": True},
                "acme-studio": {"name": "Acme Studio", "dir": "instances/acme-studio"}}}, f)
        with mock.patch.object(cli.time, "time", return_value=0):  # minute 0: the added ones in registry order
            code, out, err = self.run_each("--timeout", "5", cmd=[sys.executable, "-c", self.HANG, self.out])
        self.assertEqual(code, 1)  # the job shows as failed
        with open(self.out) as f:
            self.assertEqual(f.read().split(), [self.root, os.path.join(self.root, "instances", "aaa-stuck")])  # main first
        self.assertIn("main: exit 0", out)
        self.assertIn("aaa-stuck: timed out", out)
        self.assertIn("aaa-stuck: timed out", err)
        self.assertIn("acme-studio: skipped, out of time", err)  # the budget is the job's, and the stuck run used it

    def test_the_timeout_is_the_whole_jobs_budget_not_each_instances(self):
        write_registry(self.root)
        hang = [sys.executable, "-c", "import os,sys,time\nopen(sys.argv[1],'a').write(os.environ['FACTORY_HOME']+'\\n')\ntime.sleep(60)", self.out]
        started = time.monotonic()
        code, out, err = self.run_each("--timeout", "5", cmd=hang)
        self.assertLess(time.monotonic() - started, 5 + 10)  # not 2 x 5 s, and the kill is quick
        self.assertEqual(code, 1)
        self.assertEqual(self.ran(), [[self.root]])  # instance #1 only
        self.assertIn("acme-studio: skipped, out of time", err)

    def test_a_timeout_kills_the_whole_group_even_when_something_ignores_sigterm(self):
        """A child that ignores SIGTERM, and a grandchild that outlives a leader that left: both are dead after the kill."""
        pids = os.path.join(self.root, "pids.txt")
        ignore = "import signal,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)"
        for name, leader_ignores in (("leader ignores", True), ("leader leaves first", False)):
            with self.subTest(name):
                open(pids, "w").close()
                child = ("import os,signal,subprocess,sys,time\n"
                         + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if leader_ignores else "")
                         + f"g=subprocess.Popen([sys.executable,'-c',{ignore!r}])\n"
                         "open(sys.argv[1],'a').write('%d %d\\n' % (os.getpid(), g.pid))\n"
                         "time.sleep(60)")
                with mock.patch.object(cli, "KILL_GRACE", 1):
                    code, _, _ = self.run_each("--timeout", "5", cmd=[sys.executable, "-c", child, pids])
                self.assertEqual(code, 1)
                with open(pids) as f:
                    leader, grandchild = map(int, f.read().split())
                for pid in (leader, grandchild):
                    for _ in range(40):  # init reaps the orphan a moment after the kill
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        time.sleep(0.1)
                    else:
                        os.kill(pid, 9)
                        self.fail(f"process {pid} survived the timeout ({name})")

    def test_a_command_that_exits_124_or_125_is_not_called_timed_out_or_skipped(self):
        write_registry(self.root)
        for code in (124, 125):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                exit_code = cli.main(["--json", "instances", "each", "--", sys.executable, "-c", f"raise SystemExit({code})"])
            shown = json.loads(out.getvalue())["runs"]
            self.assertEqual(exit_code, 1)
            self.assertEqual([(r["status"], r["exit"]) for r in shown], [("failed", code)] * 2)
            self.assertNotIn("timed out", err.getvalue())
            self.assertNotIn("skipped", err.getvalue())
            text = self.run_each(cmd=[sys.executable, "-c", f"raise SystemExit({code})"])[1]
            self.assertIn(f"main: exit {code}", text)

    def test_sigterm_to_each_kills_the_run_and_its_grandchild_and_exits_143(self):
        write_registry(self.root)
        pids = os.path.join(self.root, "pids.txt")
        child = ("import os,subprocess,sys,time\n"
                 "g=subprocess.Popen([sys.executable,'-c','import time\\ntime.sleep(60)'])\n"
                 "open(sys.argv[1],'w').write('%d %d' % (os.getpid(), g.pid))\n"
                 "time.sleep(60)")
        repo = os.path.dirname(os.path.dirname(os.path.abspath(cli.__file__)))
        env = {**os.environ, "FACTORY_HOME": self.root}
        env.pop("FACTORY_MACHINE_HOME", None)
        each = subprocess.Popen([sys.executable, os.path.join(repo, "bin", "factory"), "instances", "each", "--timeout", "120", "--",
                                 sys.executable, "-c", child, pids], env=env, stderr=subprocess.PIPE, text=True)
        self.addCleanup(each.kill)
        for _ in range(100):  # the child wrote both pids
            if os.path.exists(pids) and len(open(pids).read().split()) == 2:
                break
            time.sleep(0.1)
        leader, grandchild = map(int, open(pids).read().split())
        each.send_signal(signal.SIGTERM)
        _, err = each.communicate(timeout=20)
        self.assertEqual(each.returncode, 143)
        self.assertIn("signal 15", err)
        for pid in (leader, grandchild):
            for _ in range(40):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, 9)
                self.fail(f"process {pid} outlived `each`")

    SLEEPER = [sys.executable, "-c", "import time\ntime.sleep(60)"]

    def test_a_signal_right_after_popen_still_kills_the_run(self):
        """The window the old handler had: the child exists, `each` has not registered it yet. The signal is held until it has."""
        write_registry(self.root)
        made = []

        class Popen(subprocess.Popen):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                made.append(self)
                os.kill(os.getpid(), signal.SIGTERM)  # held: Popen runs with the stop signals blocked

        before = {s: signal.getsignal(s) for s in cli.EACH_SIGNALS}
        started = time.monotonic()
        with mock.patch.object(cli.subprocess, "Popen", Popen), mock.patch.object(cli, "KILL_GRACE", 2):
            code, out, err = self.run_each("--timeout", "60", cmd=self.SLEEPER)
        self.assertEqual(code, 143)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(len(made), 1)  # instance #1 only: nothing else started
        self.assertFalse(cli._group_alive(made[0].pid))
        self.assertIn("main: interrupted", out)
        self.assertIn("acme-studio: not started", out)
        self.assertNotIn("Traceback", err)
        self.assertEqual({s: signal.getsignal(s) for s in before}, before)

    def test_a_signal_that_another_thread_of_the_process_receives_is_not_lost(self):
        """pthread_sigmask holds the signals in this thread only: with other threads alive (a test runner's, a library's)
        the kernel may hand the signal to one of them while Popen runs. `each` still kills the run once it is registered."""
        write_registry(self.root)
        gate = threading.Event()
        helper = threading.Thread(target=gate.wait, daemon=True)  # a thread that does not block SIGTERM
        helper.start()
        self.addCleanup(gate.set)
        made = []

        class Popen(subprocess.Popen):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                made.append(self)
                signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGTERM])  # as if the other thread took it: not held here
                os.kill(os.getpid(), signal.SIGTERM)
                signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])
                time.sleep(0.2)  # let the handler run before Popen returns, the run not registered yet

        started = time.monotonic()
        with mock.patch.object(cli.subprocess, "Popen", Popen), mock.patch.object(cli, "KILL_GRACE", 2):
            code, out, err = self.run_each("--timeout", "60", cmd=self.SLEEPER)
        self.assertEqual(code, 143)
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(cli._group_alive(made[0].pid))
        self.assertIn("main: interrupted", out)

    def test_one_kill_sequence_even_when_a_signal_lands_in_it(self):
        """The timeout's kill and the handler's share one flag: whoever starts first is the only one."""
        real = cli._kill_group
        for how in ("a timeout kill", "the handler's kill"):
            with self.subTest(how):
                write_registry(self.root)
                calls = []

                def kill(proc):
                    calls.append(proc.pid)
                    signal.raise_signal(signal.SIGTERM)  # a signal lands while the kill is running
                    return real(proc)

                class Popen(subprocess.Popen):
                    def __init__(self, *a, **kw):
                        super().__init__(*a, **kw)
                        if how != "a timeout kill":
                            signal.raise_signal(signal.SIGTERM)  # held until registered: then the handler starts the kill

                with mock.patch.object(cli, "_kill_group", kill), mock.patch.object(cli.subprocess, "Popen", Popen), mock.patch.object(cli, "KILL_GRACE", 1):
                    code, out, err = self.run_each("--timeout", "1", cmd=self.SLEEPER)
                self.assertEqual(len(calls), 1, calls)
                self.assertEqual(code, 143)
                self.assertFalse(cli._group_alive(calls[0]))
                self.assertIn("main: timed out" if how == "a timeout kill" else "main: interrupted", out)
                self.assertNotIn("Traceback", err)

    def test_a_signal_just_after_a_run_finished_leaves_its_real_status(self):
        write_registry(self.root)

        class Popen(subprocess.Popen):
            def wait(self, *a, **kw):
                code = super().wait(*a, **kw)
                os.kill(os.getpid(), signal.SIGTERM)  # the run is over and reaped: nothing is left to kill
                return code

        with mock.patch.object(cli.subprocess, "Popen", Popen):
            code, out, err = self.run_each("--timeout", "60", cmd=[sys.executable, "-c", "raise SystemExit(0)"])
        self.assertEqual(code, 143)  # stop all the same
        self.assertIn("main: exit 0", out)  # not "interrupted": the handler killed nothing
        self.assertIn("acme-studio: not started", out)
        self.assertNotIn("Traceback", err)

    def test_the_child_does_not_inherit_the_held_signals(self):
        mask = os.path.join(self.root, "mask.txt")
        child = ("import signal,sys\nopen(sys.argv[1],'w').write(','.join(sorted(s.name for s in signal.pthread_sigmask(signal.SIG_BLOCK, []))))")
        self.run_each(cmd=[sys.executable, "-c", child, mask])
        with open(mask) as f:
            self.assertEqual(f.read(), "")

    def test_a_run_over_budget_is_killed_by_the_timeout_and_not_called_interrupted(self):
        write_registry(self.root)
        with mock.patch.object(cli, "KILL_GRACE", 1):
            code, out, _ = self.run_each("--timeout", "1", cmd=self.SLEEPER)
        self.assertEqual(code, 1)
        self.assertIn("main: timed out", out)

    def registry_of_three(self):
        with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "instances": {
                "main": {"name": "Demo", "dir": ".", "primary": True},
                "a1": {"name": "A1", "dir": "instances/a1"}, "a2": {"name": "A2", "dir": "instances/a2"},
                "a3": {"name": "A3", "dir": "instances/a3"}}}, f)
        store.forget_instances()

    def test_the_added_instances_take_turns_by_the_minute(self):
        """Instance #1 always runs first; with room for one more, a different added instance is reached each minute."""
        self.registry_of_three()
        record = ("import os,sys,time\nh=os.environ['FACTORY_HOME']\nopen(sys.argv[1],'a').write(os.path.basename(h)+'\\n')\n"
                  "time.sleep(0 if os.environ['FACTORY_HOME']==os.environ['FACTORY_MACHINE_HOME'] else 60)")
        reached = []
        for minute in (0, 1, 2, 3):
            open(self.out, "w").close()
            with mock.patch.object(cli.time, "time", return_value=minute * 60 + 5), mock.patch.object(cli, "KILL_GRACE", 1):
                self.run_each("--timeout", "5", cmd=[sys.executable, "-c", record, self.out])
            with open(self.out) as f:
                reached.append(f.read().split())
        self.assertEqual([r[0] for r in reached], [os.path.basename(self.root)] * 4)  # instance #1 every time, first
        self.assertEqual([r[1] for r in reached], ["a1", "a2", "a3", "a1"])
        self.assertTrue(all(len(r) == 2 for r in reached))
        self.assertEqual(sorted(os.listdir(self.root)), ["instances.json", "ran.txt"])  # no state file, nothing to race on

    def test_the_order_is_instance_1_then_the_added_ones_rotated(self):
        self.registry_of_three()
        reg = store.instances()
        for minute, want in ((0, ["main", "a1", "a2", "a3"]), (1, ["main", "a2", "a3", "a1"]), (5, ["main", "a3", "a1", "a2"])):
            with mock.patch.object(cli.time, "time", return_value=minute * 60):
                self.assertEqual(cli._each_order(reg), want, minute)
        only_main = {"main": {"dir": ".", "primary": True}}
        self.assertEqual(cli._each_order(only_main), ["main"])  # nothing to rotate, and no division by zero

    def test_a_group_of_someone_elses_is_not_alive_and_not_ours_to_kill(self):
        with mock.patch.object(os, "killpg", side_effect=PermissionError):
            self.assertFalse(cli._group_alive(4242))
        sent = []
        reaped = mock.Mock(returncode=0, pid=4242)  # already reaped before the call: its group id may be anyone's now
        with mock.patch.object(os, "killpg", side_effect=lambda *a: sent.append(a)):
            cli._kill_group(reaped)
        self.assertEqual(sent, [])
        proc = mock.Mock(returncode=None, pid=4242, poll=mock.Mock(return_value=None))
        sent.clear()

        def refuse(pgid, sig):
            sent.append(sig)
            raise PermissionError

        with mock.patch.object(cli, "KILL_GRACE", 0), mock.patch.object(os, "killpg", side_effect=refuse):
            cli._kill_group(proc)  # SIGTERM refused: the group is not ours, so it is never sent SIGKILL
        self.assertEqual(sent, [signal.SIGTERM, 0])  # the TERM, then the aliveness probe: nothing else

    def test_a_timeout_of_zero_or_less_is_refused_and_nothing_runs(self):
        write_registry(self.root)
        for flag in ("0", "-5"):
            code, _, err = self.run_each(f"--timeout={flag}")
            self.assertNotEqual(code, 0)
            self.assertIn("--timeout", err)
        self.assertFalse(os.path.exists(self.out))

    def test_a_broken_registry_runs_once_on_instance_1_and_fails_the_job(self):
        write_registry(self.root)
        with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        code, out, err = self.each(env={"FACTORY_BOUND_INSTANCE": "acme-studio"})
        self.assertEqual(code, 1)
        self.assertEqual(self.ran(), [[self.root, self.root]])  # instance #1 only, never an added home
        self.assertIn("not valid JSON", err)
        self.assertIn("main: exit 0", out)

    def test_with_no_registry_it_runs_once_on_the_home_itself(self):
        code, out, _ = self.each()
        self.assertEqual((code, self.ran()), (0, [[self.root, "-"]]))
        self.assertIn("main: exit 0", out)

    def test_cron_runs_the_instance_jobs_through_each(self):
        """deploy/crontab.txt wraps exactly these jobs; the machine's own jobs (quota, release, uptime, offices) stay single."""
        lines = {job: command for job, _, command in cron.job_lines(cron.FILE.read_text())}
        wrapped = {job for job, command in lines.items() if " instances each --timeout " in command}
        self.assertEqual(wrapped, {"build", "autopilot", "sweep", "relay", "inbox-tidy", "gtm-batch", "phone-digest"})
        self.assertNotIn("instances each", lines["inbox-sweep"])  # it loops over the instances itself: wrapped, it would sweep N x N times

    def test_a_wrapped_job_never_loops_over_the_instances_itself(self):
        """`each` runs the command once per instance, so a command that also walks the registry would do N x N runs."""
        import inspect
        from factory import gtm_batch
        wrapped = (cli.build, cli.autopilot_run, cli.sweep_run, cli.relay_retry, cli.inbox_tidy, gtm_batch.memo, cli.phone_digest)
        for fn in wrapped:
            self.assertNotIn("store.instances()", inspect.getsource(fn), fn.__name__)
        self.assertIn("store.instances()", inspect.getsource(cli.inbox_sweep))  # the one that does: its cron line is not wrapped


class DoctorTest(Base):
    def test_instances_check(self):
        self.assertEqual(doctor.instances_checks(), [])  # one instance: no row
        write_registry(self.root)
        acme = os.path.join(self.root, "instances", "acme-studio")
        config.set_value("team", TEAM)
        name, ok, detail = doctor.instances_checks()[0]
        self.assertFalse(ok)
        self.assertIn("acme-studio", detail)  # no home yet
        with store.bind(acme):
            store.mkdir(acme)
            config.set_value("team", TEAM)
        os.chmod(self.root, 0o700)
        self.assertEqual(doctor.instances_checks(), [("instances", True, "2 instance(s)")])
        os.chmod(acme, 0o755)
        self.assertIn("0o755", doctor.instances_checks()[0][2])
        with store.bind(acme):  # another instance's owner sees none of the other ids and paths
            self.assertEqual(doctor.instances_checks(), [])

    def test_instance_1_with_its_home_spelled_differently_still_gets_the_row(self):
        write_registry(self.root)
        for home in (self.root + "/", os.path.join(self.root, "instances", "..")):  # trailing slash, a ".." detour
            with mock.patch.dict(os.environ, {"FACTORY_HOME": home, "FACTORY_MACHINE_HOME": self.root}):
                self.assertEqual([c[0] for c in doctor.instances_checks()], ["instances"], home)


class AddedInstanceTest(Base):
    """store.added_instance() and is_primary() agree on what is instance #1, however the home is spelled."""

    def check(self, home, machine, added):
        env = {"FACTORY_HOME": home}
        with mock.patch.dict(os.environ, env):
            if machine is None:
                os.environ.pop("FACTORY_MACHINE_HOME", None)
            else:
                os.environ["FACTORY_MACHINE_HOME"] = machine
            self.assertEqual((store.added_instance(), store.is_primary()), (added, not added), (home, machine))

    def test_spellings_of_instance_1_are_not_an_added_instance(self):
        write_registry(self.root)
        acme = os.path.join(self.root, "instances", "acme-studio")
        os.makedirs(acme)
        for home in (self.root, self.root + "/", self.root + "//", os.path.join(self.root, "instances", ".."),
                     os.path.join(self.root, "instances", "acme-studio", "..", "..")):  # a trailing slash and ".." change nothing
            self.check(home, self.root, False)
            self.check(home, None, False)
        link = self.root + "-link"
        os.symlink(self.root, link)
        self.addCleanup(os.unlink, link)
        self.check(link, self.root, False)  # a symlink to the machine home is the machine home

    def test_spellings_of_an_added_instance_are_one(self):
        write_registry(self.root)
        acme = os.path.join(self.root, "instances", "acme-studio")
        os.makedirs(acme)
        for home in (acme, acme + "/", os.path.join(acme, "..", "acme-studio"), os.path.join(self.root, "instances", "..", "instances", "acme-studio")):
            self.check(home, self.root, True)
            self.check(home, None, True)  # a hand-set FACTORY_HOME, no FACTORY_MACHINE_HOME: instances.json is two levels up
            self.check(home, home, True)  # the home named as its own machine home

    def test_a_symlinked_instance_dir_is_still_that_instance(self):
        """FACTORY_HOME=<root>/instances/acme-studio, a link to a folder elsewhere: its real path says nothing, its spelling does."""
        write_registry(self.root)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(elsewhere, ignore_errors=True))
        os.makedirs(os.path.join(self.root, "instances"))
        link = os.path.join(self.root, "instances", "acme-studio")
        os.symlink(elsewhere, link)
        for home in (link, link + "/"):
            self.check(home, None, True)
            self.check(home, self.root, True)

    def test_the_id_the_binder_gave_decides(self):
        write_registry(self.root)
        acme = os.path.join(self.root, "instances", "acme-studio")
        os.makedirs(acme)
        for iid, home, added in (("main", self.root, False), ("acme-studio", acme, True),
                                 ("acme-studio", self.root, True),   # an added id on the machine home is still added
                                 ("main", acme, True),               # a primary id on another home contradicts itself
                                 ("nobody", self.root, True)):       # an id the registry does not know
            with self.subTest(iid=iid, home=home), mock.patch.dict(os.environ, {"FACTORY_HOME": home, "FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: iid}):
                self.assertEqual((store.added_instance(), store.is_primary()), (added, not added))
            with self.subTest(bind=iid, home=home):
                with store.bind(home, iid):
                    self.assertEqual(store.added_instance(), added)

    def test_a_primary_home_under_an_instances_folder_is_still_primary_with_its_id(self):
        """The folder pattern only ever says "added" when nobody named the instance."""
        machine = os.path.join(self.root, "instances", "main")
        os.makedirs(machine)
        write_registry(machine)  # <root>/instances/main holds the registry, so <root>/instances/main is the machine home
        write_registry(self.root)  # and <root> holds one too: the path alone reads as added
        with mock.patch.dict(os.environ, {"FACTORY_HOME": machine, "FACTORY_MACHINE_HOME": machine}):
            self.assertTrue(store.added_instance())  # no id: fail closed
            with mock.patch.dict(os.environ, {store.INSTANCE_ENV: "main"}):
                self.assertFalse(store.added_instance())

    def test_an_unreadable_registry_with_an_id_fails_closed(self):
        write_registry(self.root)
        with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:
            f.write("{")
        store.forget_instances()
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "main"}):
            self.assertTrue(store.added_instance())

    def test_the_answer_is_read_once_per_home(self):
        write_registry(self.root)
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "main"}), \
                mock.patch.object(store, "instances", wraps=store.instances) as read:
            for _ in range(5):
                store.added_instance()
        self.assertEqual(read.call_count, 1)

    def test_one_failed_read_of_the_registry_is_not_remembered(self):
        """A long-running server must not call instance #1 an added instance for ever because one read failed."""
        write_registry(self.root)
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "main"}):
            real = store.instances
            with mock.patch.object(store, "instances", side_effect=store.FactoryError("instances.json is not valid JSON")):
                self.assertTrue(store.added_instance())  # failed closed, for that one call
            with mock.patch.object(store, "instances", wraps=real) as read:
                self.assertFalse(store.added_instance())  # the next read is good: instance #1 again
                self.assertFalse(store.added_instance())
            self.assertEqual(read.call_count, 1)  # and that answer is kept

    def test_editing_the_registry_changes_the_answer_without_a_restart(self):
        write_registry(self.root)
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "acme-studio"}):
            self.assertTrue(store.added_instance())
            with open(os.path.join(self.root, "instances.json"), "w", encoding="utf-8") as f:  # no instance acme-studio any more, no other change
                json.dump({"version": 1, "instances": {"acme-studio": {"name": "A", "dir": ".", "primary": True}}}, f)
            self.assertFalse(store.added_instance())  # it is the primary now: the file changed, the cache did not answer
            os.remove(os.path.join(self.root, "instances.json"))
            self.assertTrue(store.added_instance())  # an id with no registry: added

    def test_the_cache_is_emptied_when_the_registry_changes_and_does_not_grow(self):
        write_registry(self.root)
        homes = [os.path.join(self.root, "instances", f"i{n}") for n in range(30)]
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "main"}):
            for h in homes:
                with store.bind(h, "main"):
                    store.added_instance()
            self.assertEqual(len(store._ADDED), 30)
            write_registry(self.root, {"third": {"name": "Third", "dir": "instances/third"}})
            store.added_instance()
            self.assertEqual(len(store._ADDED), 1)  # one answer, for the new version of the file

    def test_an_edit_in_place_that_keeps_size_and_mtime_is_still_seen(self):
        """ctime moves with every write, and a program cannot set it back: a registry edited and `touch -r`-ed is a new one."""
        reg = os.path.join(self.root, "instances.json")
        write_registry(self.root)
        with open(reg, encoding="utf-8") as f:
            text = f.read()
        before = os.stat(reg)
        other = text.replace('"main"', '"mxin"', 1)
        self.assertEqual(len(other), len(text))
        with mock.patch.dict(os.environ, {"FACTORY_MACHINE_HOME": self.root, store.INSTANCE_ENV: "main"}):
            self.assertFalse(store.added_instance())
            time.sleep(0.05)  # past the filesystem's timestamp step
            with open(reg, "r+", encoding="utf-8") as f:  # in place: same inode, same size
                f.write(other)
            os.utime(reg, ns=(before.st_atime_ns, before.st_mtime_ns))  # and the mtime put back
            after = os.stat(reg)
            self.assertEqual((after.st_size, after.st_mtime_ns, after.st_ino), (before.st_size, before.st_mtime_ns, before.st_ino))
            self.assertNotEqual(after.st_ctime_ns, before.st_ctime_ns)
            self.assertTrue(store.added_instance())  # "main" is no longer in the registry

    def test_with_no_home_configured_it_answers_added_and_does_not_raise_or_remember(self):
        env = {k: v for k, v in os.environ.items() if k not in ("FACTORY_HOME", "FACTORY_MACHINE_HOME", store.INSTANCE_ENV)}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(store, "_env_home", side_effect=store.FactoryError("no home")):
            store.forget_instances()
            self.assertTrue(store.added_instance())
            self.assertFalse(store.is_primary())
            self.assertEqual(store._ADDED, {})
            self.assertEqual(store.machine_path("/x"), "/x")  # a message is still written

    def test_each_hands_the_child_its_id(self):
        write_registry(self.root)
        child = [sys.executable, "-c", "import os,sys\nopen(sys.argv[1],'a').write(os.environ.get('FACTORY_BOUND_INSTANCE','-')+'\\n')", os.path.join(self.root, "ids.txt")]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["instances", "each", "--", *child])
        with open(os.path.join(self.root, "ids.txt")) as f:
            self.assertEqual(f.read().split(), ["main", "acme-studio"])

    def test_an_instances_folder_without_a_registry_is_not_an_added_instance(self):
        stray = os.path.join(self.root, "x", "instances", "y")
        os.makedirs(stray)
        self.check(stray, None, False)  # no instances.json in x: an ordinary home that happens to sit there


class RelayLockTest(Base):
    def test_each_instance_has_its_own_delivery_lock(self):
        from factory import relay
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        with store.bind(a):
            lock_a = relay._worker_lock()
            self.assertIs(lock_a, relay._worker_lock())
        with store.bind(b):
            self.assertIsNot(lock_a, relay._worker_lock())
            lock_a.acquire()  # a's worker is running
            try:
                with mock.patch.object(relay, "send_queued", return_value={"sent": 0, "queued": 0}) as send:
                    relay._worker()  # b's delivery still runs
                self.assertTrue(send.called)
            finally:
                lock_a.release()


class CarryRuleTest(unittest.TestCase):
    """A helper thread starts with no instance bound, so every thread or pool in factory/ must carry the caller's
    context (store.carry, store.pmap), or be named here with the reason it never runs inside a request."""
    ALLOWED = {
        ("suggest_look.py", "_post"): "the separate public suggestions server: machine-level, no instance bound or needed",
        ("serve.py", "run"): "starts warm_pm at process start, which binds the machine home itself",
    }

    def sites(self):
        root = os.path.dirname(os.path.abspath(cli.__file__))
        for name in sorted(os.listdir(root)):
            if not name.endswith(".py"):
                continue
            src = open(os.path.join(root, name), encoding="utf-8").read()
            tree = ast.parse(src)
            for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
                body = ast.get_source_segment(src, fn)
                for call in (c for c in ast.walk(fn) if isinstance(c, ast.Call)):
                    f = call.func
                    called = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
                    if called in ("Thread", "ThreadPoolExecutor", "submit"):
                        yield name, fn.name, call.lineno, body

    def test_every_thread_or_pool_carries_the_context(self):
        found = list(self.sites())
        self.assertGreaterEqual(len(found), 6)
        bad = [f"{n}:{line} in {fn}()" for n, fn, line, body in found
               if (n, fn) not in self.ALLOWED and "store.carry(" not in body and "store.pmap(" not in body]
        self.assertEqual(bad, [], "start the thread through store.carry / store.pmap, or name it in ALLOWED with the reason")
        used = {(n, fn) for n, fn, _, _ in found}
        self.assertEqual({k for k in self.ALLOWED if k not in used}, set(), "an ALLOWED site no longer exists: remove it")
