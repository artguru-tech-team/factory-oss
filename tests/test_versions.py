import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import cli, review, versions
from factory.store import FactoryError

SHA = "a" * 40
CLEAN = {"verdict": "clean", "findings": [], "rules_wanted": []}


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class VersionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = os.path.join(self.tmp.name, "home")
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": os.path.join(self.tmp.name, "fh"), "HOME": home})
        env.start()
        self.addCleanup(env.stop)
        self.skill = os.path.join(home, ".claude", "skills", "factory-policies")
        os.makedirs(os.path.join(self.skill, "references"))
        agent_dir = os.path.join(home, ".claude", "agents")
        os.makedirs(agent_dir)
        self.write(os.path.join(self.skill, "SKILL.md"), "review rules v1")
        self.write(os.path.join(agent_dir, "factory-reviewer.md"), "reviewer v1")
        self.review_file = os.path.join(self.tmp.name, "r.json")
        self.write(self.review_file, json.dumps(CLEAN))

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def record(self, *extra):
        code, out, err = cli_run("--json", "review", "record", "acme/app#1", SHA, "--lens", "adversarial",
                                 "--model", "opus", "--file", self.review_file, *extra)
        self.assertEqual(code, 0, err)
        return json.loads(out)["versions"]

    def test_a_skill_edit_changes_the_fingerprint_of_the_next_review(self):
        before = self.record()
        self.assertEqual(before["agent"].split("@")[0], "factory-reviewer")
        self.assertEqual(before["skill"].split("@")[0], "factory-policies")
        self.assertEqual(self.record(), before)  # nothing changed: same version
        self.write(os.path.join(self.skill, "references", "lenses.md"), "a new reference file")
        after = self.record()
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        self.assertNotEqual(after["skill"], before["skill"])
        self.assertEqual(after["agent"], before["agent"])

        code, out, _ = cli_run("--json", "review", "versions")
        groups = json.loads(out)
        self.assertEqual([(g["fingerprint"], g["reviews"], g["clean"]) for g in groups],
                         [(before["fingerprint"], 2, 2), (after["fingerprint"], 1, 1)])
        self.assertEqual(cli_run("--json", "review", "versions", "--lens", "spec")[1].strip(), "[]")
        self.assertEqual(cli_run("review", "versions", "--lens", "spec")[1], "no reviews\n")
        lines = cli_run("review", "versions")[1].splitlines()
        self.assertEqual(lines[0].split("\t")[:5], [before["fingerprint"], f"{groups[0]['first'][:10]}.."
                         f"{groups[0]['last'][:10]}", "2 reviews", "2 clean", f"{groups[0]['flagged']} clean flagged"])
        self.assertTrue(lines[1].endswith(f"{after['skill']} {after['agent']} opus"))

    def test_paths_models_and_missing_files(self):
        by_path = self.record("--skill", os.path.join(self.skill, "SKILL.md"), "--agent-file", "factory-reviewer")
        self.assertEqual(by_path, self.record())  # SKILL.md by path is the same skill folder
        self.assertEqual(self.record("--agent-file", "nobody")["agent"], "nobody@missing")
        a, b = versions.fingerprint("factory-policies", "factory-reviewer", "opus"), \
            versions.fingerprint("factory-policies", "factory-reviewer", "sonnet")
        self.assertNotEqual(a["fingerprint"], b["fingerprint"])
        self.assertEqual(self.record("--agent-file", "factory:factory-reviewer.md"), self.record())
        os.symlink(os.path.join(self.tmp.name, "gone"), os.path.join(self.skill, "dangling"))
        self.assertNotEqual(self.record()["skill"], by_path["skill"])  # recorded, and counted as changed
        for bad in ("", "x y", "a:..", "a:"):
            with self.assertRaises(FactoryError):
                versions.fingerprint(bad, "factory-reviewer", "opus")

    def test_paths_are_bounded_to_skill_folders_and_agent_files(self):
        agent = os.path.join(os.path.expanduser("~"), ".claude", "agents", "factory-reviewer.md")
        self.assertEqual(self.record("--agent-file", agent), self.record())  # an agent file by path
        self.assertEqual(self.record("--skill", self.skill), self.record())  # a skill folder by path
        outside = os.path.join(self.tmp.name, "outside.txt")
        self.write(outside, "secret v1")
        os.symlink(outside, os.path.join(self.skill, "link"))
        linked = self.record()
        self.write(outside, "secret v2")
        self.assertNotEqual(self.record(), linked)  # a file link is read where it points: the edit shows
        linked = self.record()
        shared_agent = os.path.join(self.tmp.name, "plugin", "factory-reviewer.md")  # an install linked elsewhere
        os.makedirs(os.path.dirname(shared_agent))
        self.write(shared_agent, "reviewer v1")
        link = os.path.join(self.tmp.name, "agent-link.md")
        os.symlink(shared_agent, link)
        before = self.record("--agent-file", link)["agent"]
        self.write(shared_agent, "reviewer v2")
        self.assertNotEqual(self.record("--agent-file", link)["agent"], before)
        shared = [os.path.join(self.tmp.name, n) for n in ("shared1", "shared2")]
        for d in shared:
            os.makedirs(d)
        os.symlink(shared[0], os.path.join(self.skill, "shared"))
        folder_linked = self.record()
        self.assertNotEqual(folder_linked, linked)  # a folder link is listed, not skipped
        os.remove(os.path.join(self.skill, "shared"))
        os.symlink(shared[1], os.path.join(self.skill, "shared"))
        self.assertNotEqual(self.record(), folder_linked)  # re-pointed: a new version
        os.mkfifo(os.path.join(self.skill, "pipe"))  # opening it would block forever
        self.assertNotEqual(self.record(), linked)  # listed, never opened
        big = os.path.join(self.tmp.name, "big")
        os.makedirs(big)
        self.write(os.path.join(big, "SKILL.md"), "x")
        for i in range(versions.MAX_FILES):
            self.write(os.path.join(big, f"f{i}"), "x")
        bad = (self.tmp.name,  # a folder with no SKILL.md, such as a home folder
               big)  # too many files
        for value in bad:
            with self.assertRaises(FactoryError):
                versions.fingerprint(value, "factory-reviewer", "opus")
        with mock.patch.object(versions, "MAX_BYTES", 4):
            with self.assertRaises(FactoryError):
                versions.fingerprint(self.skill, "factory-reviewer", "opus")  # a path given by hand
            self.assertEqual(versions.instructions("factory-policies", "factory-reviewer")["skill"],
                             "factory-policies@toolarge")  # by name: recorded, never blocks a launch
        for root in (os.path.join(self.tmp.name, "c1"), os.path.join(self.tmp.name, "c2")):  # two checkouts
            os.makedirs(os.path.join(root, "sub"))
            self.write(os.path.join(root, "SKILL.md"), "same")
            os.symlink(os.path.join(root, "sub"), os.path.join(root, "inner"))
        self.assertEqual(*(versions.instructions(os.path.join(self.tmp.name, c), "factory-reviewer")["skill"]
                           .split("@")[1] for c in ("c1", "c2")))
        for value in (outside, self.skill):  # not an agent .md file
            with self.assertRaises(FactoryError):
                versions.fingerprint("factory-policies", value, "opus")

    def test_rows_without_versions_group_as_none(self):
        rows = [{"at": "2026-12-01T00:00:00Z", "model": "opus", "review": CLEAN, "flags": ["no_tests"]}]
        self.assertEqual(versions.compare(rows)[0]["fingerprint"], "none")
        self.assertEqual(versions.compare(rows)[0]["flagged"], 1)
        rows.append({"at": "2026-12-02T00:00:00Z", "model": "sonnet", "review": CLEAN})
        self.assertEqual(versions.compare(rows)[0]["model"], "mixed")


if __name__ == "__main__":
    unittest.main()
