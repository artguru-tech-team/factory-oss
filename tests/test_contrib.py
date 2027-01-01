import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import cli, contrib, sources
from factory.store import FactoryError

REPO = "owner/repo"
NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


def at(day, hour=0):
    return f"2026-11-{day:02d}T{hour:02d}:00:00Z"


class FakeGH:
    """`gh api <path>` answered from a dict keyed by path without paging; anything else is an empty list."""

    def __init__(self, data):
        self.data = data

    def __call__(self, cmd, url):
        assert cmd == "api", cmd
        path = url.split("per_page=")[0].rstrip("?&")
        answer = self.data.get(path, [])
        return answer() if callable(answer) else answer


def item(number, assoc="NONE", login="outsider", pr=False, created=at(1), title="t"):
    row = {"number": number, "author_association": assoc, "user": {"login": login},
           "created_at": created, "title": title}
    return {**row, "pull_request": {}} if pr else row


def note(login, assoc, when, key="created_at"):
    return {"user": {"login": login}, "author_association": assoc, key: when}


def pr_data(sha, fork="someone/repo", state="open"):
    return {"state": state, "head": {"sha": sha, "repo": {"full_name": fork}}}


class ContribList(unittest.TestCase):
    def test_filters_answered_mirrored_and_sensitive(self):
        gh = FakeGH({
            f"repos/{REPO}/issues?state=open": [
                item(1, "OWNER"), item(2, "MEMBER"), item(3, "COLLABORATOR"), item(4, login="dep[bot]"),
                item(5, title="a\x1b[31m\nb"), item(6, "CONTRIBUTOR", pr=True), item(7, pr=True)],
            # 5: a collaborator replied, then the author wrote again
            f"repos/{REPO}/issues/5/comments": [note("boss", "OWNER", at(1, 5)), note("outsider", "NONE", at(2))],
            # 6: answered by a review; 7: a pending review and a stranger's comment are no answer
            f"repos/{REPO}/pulls/6/reviews": [note("boss", "MEMBER", at(2), "submitted_at")],
            f"repos/{REPO}/pulls/7/reviews": [note("boss", "OWNER", None, "submitted_at")],
            f"repos/{REPO}/issues/7/comments": [note("passerby", "NONE", at(2))],
            f"repos/{REPO}/pulls/6": pr_data("a" * 40),
            f"repos/{REPO}/pulls/7": pr_data("b" * 40),
            f"repos/{REPO}/commits/{'a' * 40}": {"commit": {"committer": {"date": at(1)}}},
            f"repos/{REPO}/commits/{'b' * 40}": {"commit": {"committer": {"date": at(1)}}},
            f"repos/{REPO}/git/matching-refs/heads/contrib/pr-": [
                {"ref": "refs/heads/contrib/pr-6", "object": {"sha": "a" * 40}},
                {"ref": "refs/heads/contrib/pr-7", "object": {"sha": "c" * 40}}],
            f"repos/{REPO}/pulls/6/files": [{"filename": "factory/board.py"}],
            f"repos/{REPO}/pulls/7/files": [
                {"filename": "docs/x.md", "previous_filename": "hooks/gate.py"},
                {"filename": "factory/review_trust.py"}, {"filename": ".github/workflows/x.yml"}],
        })
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            rows = {r["number"]: r for r in contrib.list_items([REPO], now=NOW)}
            out = io.StringIO()
            with contextlib.redirect_stdout(out), tempfile.TemporaryDirectory() as home, \
                    mock.patch.dict(os.environ, {"FACTORY_HOME": home}):
                self.assertEqual(cli.main(["contrib", "list", "--repo", REPO]), 0)
        self.assertEqual(sorted(rows), [5, 6, 7])
        self.assertEqual({n: r["answered"] for n, r in rows.items()}, {5: False, 6: True, 7: False})
        self.assertEqual((rows[5]["kind"], rows[5]["ageHours"]), ("issue", 60))
        self.assertEqual((rows[6]["mirrored"], rows[6]["needsOwner"]), (True, False))
        self.assertEqual((rows[7]["mirrored"], rows[7]["needsOwner"]), (False, True))
        self.assertEqual(rows[7]["sensitive"], [".github/workflows/x.yml", "factory/review_trust.py", "hooks/gate.py"])
        self.assertNotIn("\x1b", out.getvalue())
        self.assertEqual(len(out.getvalue().strip().splitlines()), 3)


class ContribSensitive(unittest.TestCase):
    def test_agent_instructions_tests_setup_and_the_lane_are_sensitive(self):
        names = ["skills/factory/SKILL.md", "agents/x.md", ".claude/settings.json", "CLAUDE.md", "AGENTS.md",
                 "tests/conftest.py", "tests/sub/conftest.py", "bin/public-scan", "factory/contrib.py",
                 "docs/x.md", "factory/board.py", "tests/test_board.py"]
        with mock.patch.object(sources, "gh_json", return_value=[{"filename": n} for n in names]):
            hit = contrib._sensitive_of(REPO, 1)
        self.assertEqual(hit, sorted(names[:9]))


class ContribMirror(unittest.TestCase):
    """Real git against a local bare origin; only gh and the origin's github.com name are faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
               "FACTORY_HOME": os.path.join(tmp.name, "home")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.origin = os.path.join(tmp.name, "origin.git")
        work = os.path.join(tmp.name, "work")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, work], check=True, capture_output=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work)
        self.main = self.commit(".github/workflows/tests.yml", "on: push\n")
        self.git("push", "-q", "origin", "HEAD:main")
        self.head = self.commit("hooks/gate.py", "x\n")
        self.git("push", "-q", "origin", "HEAD:refs/pull/1/head")
        patch = mock.patch.object(contrib, "origin_repo", return_value=REPO)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path, text):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        self.git("add", path)
        self.git("commit", "-qm", path)
        return self.git("rev-parse", "HEAD")

    def refs(self):
        return dict(line.split()[::-1] for line in self.git("ls-remote", "origin").splitlines())

    def gh(self, *heads, **kw):
        """Each read of the PR returns the next head; the last one repeats."""
        seq = list(heads or [self.head])
        self.reviewed = seq[0]
        return mock.patch.object(sources, "gh_json", side_effect=FakeGH({
            f"repos/{REPO}/pulls/1": lambda: pr_data(seq.pop(0) if len(seq) > 1 else seq[0], **kw),
            f"repos/{REPO}/pulls/1/files": [{"filename": "hooks/gate.py"}]}))

    def assert_refused(self, why):
        with self.assertRaisesRegex(FactoryError, why):
            contrib.mirror(1, self.reviewed)
        self.assertNotIn("refs/heads/contrib/pr-1", self.refs())

    def test_pushes_the_exact_sha_to_its_own_branch_only(self):
        with self.gh(), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["--json", "contrib", "mirror", "1", self.head]), 0)
        r = json.loads(out.getvalue())
        self.assertEqual((r["sha"], r["needsOwner"], r["sensitive"]), (self.head, True, ["hooks/gate.py"]))
        self.assertEqual(self.refs()["refs/heads/contrib/pr-1"], self.head)
        self.assertEqual(self.refs()["refs/heads/main"], self.main)

    def test_force_updates_the_mirror_after_a_rewritten_head(self):
        with self.gh():
            contrib.mirror(1, self.reviewed)
        self.git("reset", "-q", "--hard", self.main)
        new = self.commit("a.txt", "rewritten\n")
        self.git("push", "-qf", "origin", "HEAD:refs/pull/1/head")
        with self.gh(new):
            contrib.mirror(1, self.reviewed)
        self.assertEqual(self.refs()["refs/heads/contrib/pr-1"], new)

    def test_dry_run_pushes_nothing(self):
        with self.gh():
            self.assertFalse(contrib.mirror(1, self.reviewed, dry=True)["pushed"])
        self.assertNotIn("refs/heads/contrib/pr-1", self.refs())

    def test_refuses_a_same_repo_branch(self):
        with self.gh(fork=REPO):
            self.assert_refused("not from a fork")

    def test_refuses_a_closed_pr(self):
        with self.gh(state="closed"):
            self.assert_refused("not open")

    def test_refuses_to_push_any_sha_but_the_pr_head(self):
        """The contributor's own commit or nothing: never another commit, never a re-committed copy."""
        self.git("reset", "-q", "--hard", self.main)
        self.git("cherry-pick", "--no-commit", self.head)
        self.git("commit", "-qm", "same change, re-committed")
        copy = self.git("rev-parse", "HEAD")
        for other in (copy, self.main, "d" * 40):
            with self.subTest(head=other), self.gh(other):
                self.assert_refused("changed while it was fetched")
        with self.subTest("moves before the push"), self.gh(self.head, copy):
            self.assert_refused("changed before the push")

    def test_refuses_changed_added_or_removed_workflows(self):
        for path in (".github/workflows/tests.yml", ".github/workflows/steal.yml", None):
            self.git("reset", "-q", "--hard", self.main)
            if path:
                head = self.commit(path, "on: push  # mine\n")
            else:
                self.git("rm", "-qr", ".github")
                self.git("commit", "-qm", "rm")
                head = self.git("rev-parse", "HEAD")
            self.git("push", "-qf", "origin", "HEAD:refs/pull/1/head")
            with self.subTest(path=path), self.gh(head):
                self.assert_refused("differs from the default branch")

    def test_refuses_changed_workflows_from_a_subdirectory(self):
        head = self.commit(".github/workflows/steal.yml", "on: push\n")
        self.git("push", "-qf", "origin", "HEAD:refs/pull/1/head")
        os.chdir("hooks")
        with self.gh(head):
            self.assert_refused("differs from the default branch")

    def test_refuses_a_head_other_than_the_reviewed_one(self):
        """The author pushed after the review: the new head is refused until its diff is read."""
        with self.gh(), self.assertRaisesRegex(FactoryError, "not the .* you reviewed"):
            contrib.mirror(1, self.main)
        self.assertNotIn("refs/heads/contrib/pr-1", self.refs())
        for short in ("abc", self.head[:7], self.head[:39]):  # a prefix can be ground onto a new commit
            with self.subTest(short=short), self.gh(), self.assertRaisesRegex(FactoryError, "full 40-character"):
                contrib.mirror(1, short)

    def test_refuses_another_repo_than_origin(self):
        with self.gh(), self.assertRaisesRegex(FactoryError, "checkout of owner/other"):
            contrib.mirror(1, self.reviewed, repo="owner/other")


class ContribClean(unittest.TestCase):
    def test_deletes_only_the_mirrors_of_merged_and_closed_prs(self):
        gh = FakeGH({
            f"repos/{REPO}/git/matching-refs/heads/contrib/pr-": [
                {"ref": f"refs/heads/contrib/pr-{n}", "object": {"sha": "a" * 40}} for n in (1, 2, 3, "2-notes")],
            f"repos/{REPO}/pulls/1": {"state": "open"},
            f"repos/{REPO}/pulls/2": {"state": "closed"},
        })
        real = gh

        def gh(*args):  # contrib/pr-3 is a branch whose number is no PR: skipped, not fatal
            if args[-1] == f"repos/{REPO}/pulls/3":
                raise FactoryError("HTTP 404")
            return real(*args)
        with mock.patch.object(sources, "gh_json", side_effect=gh), mock.patch.object(sources, "run") as run:
            self.assertEqual([r["number"] for r in contrib.clean([REPO], dry=True)], [2])
            run.assert_not_called()
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"FACTORY_HOME": home}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["contrib", "clean", "--repo", REPO]), 0)
        run.assert_called_once_with("gh", "api", "-X", "DELETE", f"repos/{REPO}/git/refs/heads/contrib/pr-2")


class ContribRepos(unittest.TestCase):
    def test_factory_product_repos_then_origin(self):
        with mock.patch.object(contrib, "origin_repo", return_value=REPO):
            with mock.patch.object(contrib.store, "products", return_value={}):
                self.assertEqual(contrib.repos(), [REPO])
            with mock.patch.object(contrib.store, "products", return_value={"factory": {"repos": ["owner/a"]}}):
                self.assertEqual(contrib.repos(), ["owner/a"])
                self.assertEqual(contrib.repos("owner/b"), ["owner/b"])


if __name__ == "__main__":
    unittest.main()
