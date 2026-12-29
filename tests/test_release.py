import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from factory import build, cli, queue, release, secrets, serve, sources, store, sweep
from factory.store import FactoryError


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def test_product_add_defaults_to_shadow(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        state = release.release()
        prod = state["products"]["app"]
        self.assertEqual(prod["mode"], "shadow")
        self.assertEqual(prod["base"], "develop")
        self.assertEqual(prod["head"], "main")
        self.assertEqual(prod["repo"], "acme/app")
        self.assertEqual(prod["flow"], "release-branch")
        self.assertEqual(prod["project"], "c2e")
        self.assertIsNone(prod["thread"])
        self.assertEqual(prod["red_paths"], [])
        self.assertEqual(prod["checks"], [])

    def test_bad_flow_rejected(self):
        code, _, err = run(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "invalid-flow",
            "--project", "c2e",
        )
        self.assertNotEqual(code, 0)
        for allowed in ("release-branch", "gitflow", "pr", "factory"):
            self.assertIn(allowed, err)

    def test_bad_shape_refused(self):
        store.write(release.RELEASE_REL, {"products": []})
        with self.assertRaises(FactoryError):
            release.release()

    def test_product_add_existing_refused(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        code, _, err = run(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("app", err)

    def test_product_set_unknown_refused(self):
        code, _, err = run(
            "release", "product", "set", "nonexistent",
            "--mode", "live",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("nonexistent", err)

    def test_product_set_updates_mode_thread_red_path(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        self.ok(
            "release", "product", "set", "app",
            "--mode", "live",
            "--thread", "t3-123",
            "--red-path", "apps/payments/**", "infra/**",
        )
        state = release.release()
        prod = state["products"]["app"]
        self.assertEqual(prod["mode"], "live")
        self.assertEqual(prod["thread"], "t3-123")
        self.assertEqual(prod["red_paths"], ["apps/payments/**", "infra/**"])

    def test_product_set_repo(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        self.ok("release", "product", "set", "app", "--repo", "acme/new-app")
        state = release.release()
        self.assertEqual(state["products"]["app"]["repo"], "acme/new-app")

    def test_product_set_bad_repo_refused(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        code, _, err = run("release", "product", "set", "app", "--repo", "no-slash")
        self.assertNotEqual(code, 0)
        self.assertIn("repo", err)
        code, _, err = run("release", "product", "set", "app", "--repo", "acme/app!")
        self.assertNotEqual(code, 0)
        self.assertIn("repo", err)

    def test_product_set_repo_move_clears_old_pr_numbers(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        with store.lock():
            st = release.release()
            st["shipped_prs"]["app"] = [12, 13]
            st["queue_asked"]["app"] = ["acme/app#12"]
            st["queue"] = {"at": "x", "products": {"app": {"prs": []}}}
            release.save_release(st)
        self.ok("release", "product", "set", "app", "--repo", "ACME/App")  # same repo, other case
        self.assertEqual(release.release()["shipped_prs"]["app"], [12, 13])
        self.ok("release", "product", "set", "app", "--repo", "acme/new-app")
        st = release.release()
        self.assertNotIn("app", st["shipped_prs"])
        self.assertNotIn("app", st["queue_asked"])
        self.assertNotIn("app", st["queue"]["products"])

    def test_repo_used_by_another_product_refused(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        self.ok("release", "product", "add", "web", "--repo", "acme/web", "--flow", "release-branch", "--project", "p")
        code, _, err = run("release", "product", "set", "web", "--repo", "Acme/App")
        self.assertNotEqual(code, 0)
        self.assertIn("already used", err)
        code, _, err = run("release", "product", "add", "other", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        self.assertNotEqual(code, 0)

    def test_repo_with_newline_or_dot_segment_refused(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        for bad in ("acme/app\n", "../..", "acme/..", "acme/app/x"):
            code, _, _ = run("release", "product", "set", "app", "--repo", bad)
            self.assertNotEqual(code, 0, bad)
        self.assertEqual(release.release()["products"]["app"]["repo"], "acme/app")

    def test_product_set_yellow_path(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        self.ok(
            "release", "product", "set", "app",
            "--yellow-path", ".github/workflows/**", "infra/**",
        )
        state = release.release()
        self.assertEqual(state["products"]["app"]["yellow_paths"], [".github/workflows/**", "infra/**"])

    def test_yellow_path_validation_rejects_bad_value(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        with store.lock():
            good = release.release()
        for bad in ("not-a-list", ["ok", 1], 7):
            with store.lock():
                st = release.release()
                st["products"]["app"]["yellow_paths"] = bad
                release.save_release(st)
            with self.assertRaises(FactoryError):
                release.release()
            with store.lock():
                release.save_release(good)
        self.assertNotIn("yellow_paths", release.release()["products"]["app"])

    @mock.patch.object(sources, "gh_json")
    def test_unreleased_reads_past_250_commits(self, mock_gh):
        shas = [f"c{i}" for i in range(260)]

        def fake_gh(cmd, path):
            if path == "repos/acme/app/commits/develop":
                return {"sha": "tip"}
            if path == "repos/acme/app/compare/main...tip":
                return {"commits": [{"sha": s, "parents": [1]} for s in shas[:250]], "total_commits": 260}
            if path.startswith("repos/acme/app/compare/main...tip?per_page=100&page="):
                page = int(path.rsplit("=", 1)[1])
                return {"commits": [{"sha": s, "parents": [1]} for s in shas[(page - 1) * 100:page * 100]],
                        "total_commits": 260}
            if path.endswith("/pulls"):
                return []
            raise AssertionError(path)

        mock_gh.side_effect = fake_gh
        prs, base_sha, unmapped = release.unreleased_prs({"repo": "acme/app", "base": "develop", "head": "main"})
        self.assertEqual(base_sha, "tip")
        self.assertEqual(len(unmapped), 260)

    @mock.patch.object(sources, "gh_json")
    def test_unreleased_from_compare(self, mock_gh):
        product = {
            "repo": "acme/app",
            "flow": "release-branch",
            "base": "develop",
            "head": "main",
        }

        def fake_gh(cmd, path):
            self.assertEqual(cmd, "api")
            if path == "repos/acme/app/commits/develop":
                return {"sha": "c3"}
            if path == "repos/acme/app/compare/main...c3":
                return {
                    "commits": [
                        {"sha": "c1"},
                        {"sha": "c2"},
                        {"sha": "c3"},
                    ]
                }
            if path == "repos/acme/app/commits/c1/pulls":
                return [{
                    "number": 11,
                    "merged_at": "2026-11-01T10:00:00Z",
                    "base": {"ref": "develop"},
                }]
            if path == "repos/acme/app/commits/c2/pulls":
                return [{
                    "number": 11,
                    "merged_at": "2026-11-01T10:00:00Z",
                    "base": {"ref": "develop"},
                }]
            if path == "repos/acme/app/commits/c3/pulls":
                return [{
                    "number": 12,
                    "merged_at": "2026-11-02T10:00:00Z",
                    "base": {"ref": "develop"},
                }]
            if path == "repos/acme/app/pulls/11":
                return {
                    "title": "PR eleven",
                    "merged_at": "2026-11-01T10:00:00Z",
                    "labels": [{"name": "backend"}, {"name": "ui"}],
                    "additions": 100,
                    "deletions": 20,
                    "changed_files": 1,
                }
            if path == "repos/acme/app/pulls/11/files?per_page=100&page=1":
                return [{"filename": "src/app.py", "patch": "@@ -1 +1 @@\n+test"}]
            if path == "repos/acme/app/pulls/12":
                return {
                    "title": "PR twelve",
                    "merged_at": "2026-11-02T10:00:00Z",
                    "labels": [],
                    "additions": 5,
                    "deletions": 3,
                    "changed_files": 2,
                }
            if path == "repos/acme/app/pulls/12/files?per_page=100&page=1":
                return [
                    {"filename": "docs/readme.md", "patch": "@@ -1 +1 @@\n+doc"},
                    {"filename": "binary.png", "patch": None},
                ]
            raise AssertionError(f"unexpected gh_json call: {cmd} {path}")

        mock_gh.side_effect = fake_gh
        prs, base_sha, unmapped = release.unreleased_prs(product)
        self.assertEqual(base_sha, "c3")
        self.assertEqual(unmapped, [])
        self.assertEqual([p["number"] for p in prs], [11, 12])
        self.assertEqual(prs[0], {
            "number": 11,
            "title": "PR eleven",
            "mergedAt": "2026-11-01T10:00:00Z",
            "labels": ["backend", "ui"],
            "files": ["src/app.py"],
            "changed": 120,
            "filesComplete": True,
            "patch": "@@ -1 +1 @@\n+test",
        })
        self.assertEqual(prs[1], {
            "number": 12,
            "title": "PR twelve",
            "mergedAt": "2026-11-02T10:00:00Z",
            "labels": [],
            "files": ["docs/readme.md", "binary.png"],
            "changed": 8,
            "filesComplete": True,
            "patch": "@@ -1 +1 @@\n+doc",
        })

    @mock.patch.object(sources, "run")
    @mock.patch.object(sources, "gh_json")
    def test_factory_compares_live_head(self, mock_gh, mock_run):
        product = {
            "repo": "owner/factory",
            "flow": "factory",
            "base": "develop",
            "head": "main",
        }
        mock_run.return_value = "live-head-sha\n"
        def fake_gh(cmd, path):
            if path == "repos/owner/factory/commits/develop":
                return {"sha": "develop-tip-sha"}
            if path == "repos/owner/factory/compare/live-head-sha...develop-tip-sha":
                return {"commits": []}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh

        prs, base_sha, unmapped = release.unreleased_prs(product)
        self.assertEqual(prs, [])
        self.assertEqual(base_sha, "develop-tip-sha")
        self.assertEqual(unmapped, [])
        mock_run.assert_called_once_with(
            "git", "-C", os.path.expanduser("~/factory-live"), "rev-parse", "HEAD"
        )

    @mock.patch.object(sources, "gh_json")
    def test_pr_different_base_excluded(self, mock_gh):
        product = {
            "repo": "acme/app",
            "flow": "release-branch",
            "base": "develop",
            "head": "main",
        }

        def fake_gh(cmd, path):
            if path == "repos/acme/app/commits/develop":
                return {"sha": "c3"}
            if path == "repos/acme/app/compare/main...c3":
                return {
                    "commits": [
                        {"sha": "c1"},
                        {"sha": "c2"},
                        {"sha": "c3"},
                    ]
                }
            if path == "repos/acme/app/commits/c1/pulls":
                # merged into different base branch
                return [{
                    "number": 21,
                    "merged_at": "2026-11-01T10:00:00Z",
                    "base": {"ref": "main"},
                }]
            if path == "repos/acme/app/commits/c2/pulls":
                # not merged
                return [{
                    "number": 22,
                    "merged_at": None,
                    "base": {"ref": "develop"},
                }]
            if path == "repos/acme/app/commits/c3/pulls":
                # valid PR
                return [{
                    "number": 23,
                    "merged_at": "2026-11-01T12:00:00Z",
                    "base": {"ref": "develop"},
                }]
            if path == "repos/acme/app/pulls/23":
                return {
                    "title": "PR twenty-three",
                    "merged_at": "2026-11-01T12:00:00Z",
                    "labels": [],
                    "additions": 1,
                    "deletions": 1,
                    "changed_files": 1,
                }
            if path == "repos/acme/app/pulls/23/files?per_page=100&page=1":
                return [{"filename": "x.py", "patch": "@@ -1 +1 @@"}]
            raise AssertionError(f"unexpected call: {path}")

        mock_gh.side_effect = fake_gh
        prs, base_sha, unmapped = release.unreleased_prs(product)
        self.assertEqual(base_sha, "c3")
        self.assertEqual([p["number"] for p in prs], [23])

    @mock.patch.object(sources, "gh_json")
    def test_compare_truncated_raises(self, mock_gh):
        product = {
            "repo": "acme/app",
            "flow": "release-branch",
            "base": "develop",
            "head": "main",
        }
        # the paged re-read comes back short (GitHub changed under us): still refuse a partial list
        mock_gh.side_effect = lambda cmd, path: (
            {"sha": "c_tip"} if "commits/develop" in path else
            {"total_commits": 300, "commits": []} if "per_page=" in path else {
                "total_commits": 300,
                "commits": [{"sha": f"c{i}"} for i in range(250)],
            }
        )
        with self.assertRaises(FactoryError) as ctx:
            release.unreleased_prs(product)
        self.assertIn("compare truncated: 0 of 300 commits", str(ctx.exception))

    @mock.patch.object(sources, "gh_json")
    def test_details_false_reads_only_the_commit_lookups(self, mock_gh):
        product = {"repo": "acme/app", "flow": "release-branch", "base": "develop", "head": "main"}
        pull = lambda n, at: [{"number": n, "title": f"PR {n}", "merged_at": at, "base": {"ref": "develop"}}]
        answers = {
            "repos/acme/app/commits/develop": {"sha": "c2"},
            "repos/acme/app/compare/main...c2": {"commits": [{"sha": "c1"}, {"sha": "c2"}]},
            "repos/acme/app/commits/c1/pulls": pull(11, "2026-11-01T10:00:00Z"),
            "repos/acme/app/commits/c2/pulls": pull(12, "2026-11-02T10:00:00Z"),
        }
        calls = []

        def fake_gh(cmd, path):
            calls.append(path)
            return answers[path]  # a pulls/<n> or files call raises KeyError
        mock_gh.side_effect = fake_gh
        prs, base_sha, unmapped = release.unreleased_prs(product, details=False)
        self.assertEqual(prs, [{"number": 11, "title": "PR 11", "mergedAt": "2026-11-01T10:00:00Z"},
                               {"number": 12, "title": "PR 12", "mergedAt": "2026-11-02T10:00:00Z"}])
        self.assertEqual((base_sha, unmapped), ("c2", []))
        self.assertFalse([c for c in calls if "/pulls/" in c or "/files" in c])

    @mock.patch.object(sources, "gh_json")
    def test_commit_lookups_run_one_at_a_time_with_details_and_in_parallel_without(self, mock_gh):
        product = {"repo": "acme/app", "flow": "release-branch", "base": "develop", "head": "main"}
        shas = [f"c{i}" for i in range(6)]
        lock, state = threading.Lock(), {}

        def fake_gh(cmd, path):
            if path == "repos/acme/app/commits/develop":
                return {"sha": "c5"}
            if "/compare/" in path:
                return {"commits": [{"sha": s} for s in shas]}
            if path.endswith("/pulls") and "/commits/" in path:
                with lock:
                    state["now"] += 1
                    state["peak"] = max(state["peak"], state["now"])
                time.sleep(0.05)
                with lock:
                    state["now"] -= 1
                return []
            raise AssertionError(path)
        mock_gh.side_effect = fake_gh
        for details, expect in ((True, "one"), (False, "many")):
            state.update(now=0, peak=0)
            release.unreleased_prs(product, details=details)
            if expect == "one":
                self.assertEqual(state["peak"], 1)  # the release manager keeps its sequential reads
            else:
                self.assertGreater(state["peak"], 1)

    @mock.patch.object(sources, "gh_json")
    def test_unreleased_prs_reads_develop_tip_and_returns_plain_tuple(self, mock_gh):
        product = {
            "repo": "org/repo",
            "flow": "release-branch",
            "base": "develop",
            "head": "main",
        }
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits/develop":
                return {"sha": "tip_sha_1234567"}
            if path == "repos/org/repo/compare/main...tip_sha_1234567":
                return {"commits": []}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        result = release.unreleased_prs(product)
        self.assertIs(type(result), tuple)
        prs, base_sha, unmapped = result
        self.assertEqual(prs, [])
        self.assertEqual(base_sha, "tip_sha_1234567")
        self.assertEqual(unmapped, [])

    @mock.patch.object(sources, "gh_json")
    def test_unreleased_prs_with_base_sha_skips_tip_lookup(self, mock_gh):
        product = {
            "repo": "org/repo",
            "flow": "release-branch",
            "base": "develop",
            "head": "main",
        }
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits/develop":
                raise AssertionError("should not read base branch tip when base_sha is given")
            if path == "repos/org/repo/compare/main...green_sha_123":
                return {
                    "commits": [{"sha": "green_sha_123", "parents": [{}]}],
                }
            if path == "repos/org/repo/commits/green_sha_123/pulls":
                return [{"number": 42, "merged_at": "2026-11-01T10:00:00Z", "base": {"ref": "develop"}}]
            if path == "repos/org/repo/pulls/42":
                return {"number": 42, "title": "Green PR", "merged_at": "2026-11-01T10:00:00Z", "changed_files": 0}
            if path.startswith("repos/org/repo/pulls/42/files"):
                return []
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        prs, base_sha, unmapped = release.unreleased_prs(product, base_sha="green_sha_123")
        self.assertEqual(base_sha, "green_sha_123")
        self.assertEqual([p["number"] for p in prs], [42])
        self.assertEqual(unmapped, [])

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_skips_non_green_tip(self, mock_gh):
        product = {"repo": "org/repo", "base": "develop"}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [
                    {"sha": "tip_red", "parents": [{"sha": "mid_green"}]},
                    {"sha": "mid_green", "parents": [{"sha": "older_green"}]},
                    {"sha": "older_green", "parents": []},
                ]
            if path == "repos/org/repo/commits/tip_red/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/tip_red/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "failure"}]}
            if path == "repos/org/repo/commits/mid_green/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/mid_green/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "success"}]}
            if path == "repos/org/repo/commits/older_green/status":  # the parent is read: not failed
                return {"total_count": 0}
            if path == "repos/org/repo/commits/older_green/check-runs?per_page=100":
                return {"check_runs": [{"conclusion": "success"}]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        self.assertEqual(release.newest_green_sha(product), ("mid_green", "tip_red"))

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_skips_a_green_commit_over_a_failed_parent(self, mock_gh):
        # path-filtered CI skips every test job on a docs-only commit over red code: green, but proves nothing
        product = {"repo": "org/repo", "base": "develop"}
        conclusions = {"docs": {"filter": "success", "test": "skipped", "e2e": "skipped"},
                       "red": {"filter": "success", "test": "failure"},
                       "green": {"filter": "success", "test": "success"}, "base": {"test": "success"}}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [{"sha": "docs", "parents": [{"sha": "red"}]},
                        {"sha": "red", "parents": [{"sha": "green"}]},
                        {"sha": "green", "parents": [{"sha": "base"}]},
                        {"sha": "base", "parents": []}]
            sha = path.split("/")[4]
            if path.endswith("/status"):
                return {"total_count": 0}
            if "/check-runs" in path:
                return {"check_runs": [{"name": k, "conclusion": c} for k, c in conclusions[sha].items()]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        self.assertEqual(release.newest_green_sha(product), ("green", "docs"))
        # a fix whose own run of the failed check passed is cuttable at once
        conclusions["docs"] = {"filter": "success", "test": "success"}
        self.assertEqual(release.newest_green_sha(product), ("docs", "docs"))

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_skips_a_commit_where_no_ci_ran(self, mock_gh):
        # a docs-only commit under paths-ignore sits on top of red code: it must not count as green
        product = {"repo": "org/repo", "base": "develop"}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [{"sha": "docs", "parents": [{"sha": "red"}]},
                        {"sha": "red", "parents": [{"sha": "green"}]},
                        {"sha": "green", "parents": []}]
            if path.endswith("/status"):
                return {"total_count": 0}
            if "/check-runs" in path:
                runs = {"docs": [], "red": [{"conclusion": "failure"}], "green": [{"conclusion": "success"}]}
                return {"check_runs": runs[path.split("/")[4]]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        self.assertEqual(release.newest_green_sha(product), ("green", "docs"))

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_returns_none_when_none_green(self, mock_gh):
        product = {"repo": "org/repo", "base": "develop"}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [
                    {"sha": "c1", "parents": [{"sha": "c2"}]},
                    {"sha": "c2", "parents": []},
                ]
            if path.endswith("/status"):
                return {"total_count": 0}
            if "/check-runs" in path:
                return {"check_runs": [{"conclusion": "failure"}]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        self.assertEqual(release.newest_green_sha(product), (None, "c1"))

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_follows_first_parent_only(self, mock_gh):
        product = {"repo": "org/repo", "base": "develop"}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [
                    {"sha": "tip_merge", "parents": [{"sha": "dev_red"}, {"sha": "branch_green"}]},
                    {"sha": "branch_green", "parents": [{"sha": "dev_green"}]},
                    {"sha": "dev_red", "parents": [{"sha": "dev_green"}]},
                    {"sha": "dev_green", "parents": []},
                ]
            if path.startswith("repos/org/repo/commits/branch_green/"):
                raise AssertionError("must not check CI on merged PR branch commit")
            if path == "repos/org/repo/commits/tip_merge/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/tip_merge/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "failure"}]}
            if path == "repos/org/repo/commits/dev_red/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/dev_red/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "failure"}]}
            if path == "repos/org/repo/commits/dev_green/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/dev_green/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "success"}]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        self.assertEqual(release.newest_green_sha(product), ("dev_green", "tip_merge"))

    @mock.patch.object(sources, "gh_json")
    def test_newest_green_sha_stops_when_ci_green_raises(self, mock_gh):
        product = {"repo": "org/repo", "base": "develop"}
        def fake_gh(cmd, path):
            if path == "repos/org/repo/commits?sha=develop&per_page=100":
                return [
                    {"sha": "tip_err", "parents": [{"sha": "mid_green"}]},
                    {"sha": "mid_green", "parents": []},
                ]
            if path == "repos/org/repo/commits/tip_err/status":
                raise RuntimeError("gh transient error")
            if path == "repos/org/repo/commits/mid_green/status":
                return {"total_count": 0}
            if path == "repos/org/repo/commits/mid_green/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "success"}]}
            raise AssertionError(f"unexpected path: {path}")
        mock_gh.side_effect = fake_gh
        # An unreadable commit is not "not green": stop and let the caller use the tip.
        self.assertEqual(release.newest_green_sha(product), (None, "tip_err"))

    def test_rollback_sets_hold(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        t0 = datetime(2026, 11, 5, 6, 30, tzinfo=timezone.utc)
        entry = release.record(
            "app", "rolled-back", prs=[10, 11], sha="sha123", note="bad migration", now=t0
        )
        self.assertEqual(entry["event"], "rolled-back")
        self.assertEqual(entry["prs"], [10, 11])
        self.assertEqual(entry["sha"], "sha123")
        self.assertEqual(entry["note"], "bad migration")
        self.assertEqual(entry["at"], "2026-11-05T06:30:00Z")

        state = release.release()
        self.assertIn("app", state["holds"])
        self.assertEqual(state["holds"]["app"], {
            "since": "2026-11-05T06:30:00Z",
            "issue": "bad migration",
        })
        self.assertEqual(len(state["journal"]), 1)
        self.assertEqual(state["journal"][0], entry)

        with self.assertRaises(FactoryError):
            release.record("unknown", "rolled-back", note="x")

        with self.assertRaises(FactoryError):
            release.record("app", "invalid-event", note="x")

        # CLI record
        rec_obj = self.ok(
            "release", "record", "app", "started",
            "--pr", "10", "11",
            "--sha", "c123",
            "--note", "cutting branch",
        )
        self.assertEqual(rec_obj["event"], "started")
        self.assertEqual(rec_obj["prs"], [10, 11])
        self.assertEqual(rec_obj["sha"], "c123")
        self.assertEqual(rec_obj["note"], "cutting branch")

        code, _, err = run("release", "record", "app", "held", "--note", "manual hold")
        self.assertEqual(code, 0, err)

        # Journal trims to 500 entries
        state = release.release()
        state["journal"] = [{"at": "2026-11-05T00:00:00Z", "product": "app", "event": "held", "prs": [], "sha": None, "note": str(i)} for i in range(505)]
        release.save_release(state)
        release.record("app", "held", note="one more")
        state = release.release()
        self.assertEqual(len(state["journal"]), 500)
        self.assertEqual(state["journal"][-1]["note"], "one more")

    def test_factory_started_refused_while_self_update_pending(self):
        self.ok("release", "product", "add", "factory", "--repo", "acme/factory", "--flow", "factory", "--project", "p")
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        store.write("self-update.json", {"pending": {"previous": "a", "target": "b"}})
        with self.assertRaises(FactoryError) as err:
            release.record("factory", "started", sha="b")
        self.assertIn("self-update is in progress or interrupted", str(err.exception))
        self.assertIn("factory self-update status", str(err.exception))
        self.assertEqual(release.release()["journal"], [])
        release.record("app", "started", prs=[1])
        release.record("factory", "held", note="waiting")
        self.assertEqual([(e["product"], e["event"]) for e in release.release()["journal"]],
                         [("app", "started"), ("factory", "held")])
        store.write("self-update.json", {"pending": None})
        entry = release.record("factory", "started", sha="b")
        self.assertEqual((entry["product"], entry["event"]), ("factory", "started"))

    def test_release_accepts_older_file_without_shipped_prs(self):
        old_data = {
            "products": {},
            "paused": {},
            "holds": {},
            "journal": [],
            "verdicts": {},
            "stale_asked": {},
        }
        store.write(release.RELEASE_REL, old_data)
        data = release.release()
        self.assertIn("shipped_prs", data)
        self.assertEqual(data["shipped_prs"], {})

    def test_record_shipped_and_rolled_back_adds_to_shipped_prs(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        release.record("c2e", "shipped", prs=[1, 2, 2, 3])
        st = release.release()
        self.assertEqual(st["shipped_prs"]["c2e"], [1, 2, 3])

        release.record("c2e", "rolled-back", prs=[3, 4, 5])
        st = release.release()
        self.assertEqual(st["shipped_prs"]["c2e"], [1, 2, 3, 4, 5])

        # Test capping at 2000
        st["shipped_prs"]["c2e"] = list(range(1999))
        release.save_release(st)
        release.record("c2e", "shipped", prs=[1999, 2000, 2001])
        st = release.release()
        self.assertEqual(len(st["shipped_prs"]["c2e"]), 2000)
        self.assertEqual(st["shipped_prs"]["c2e"][-3:], [1999, 2000, 2001])

    def test_record_shipped_drops_held_prs_after_last_started(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        # Prior release: held PR 9 before last started
        release.record("c2e", "held", prs=[9], note="prior hold")

        # Current release started
        release.record("c2e", "started", prs=[9, 10, 11, 12], sha="s0")

        # PR 11 has a cherry-pick conflict, so it is held after started
        release.record("c2e", "held", prs=[11], note="cherry-pick conflict")

        # Shipped is called with the full list
        entry = release.record("c2e", "shipped", prs=[9, 10, 11, 12], sha="s1")

        # PR 11 must be dropped from entry["prs"] and from shipped_prs; PR 9 must NOT be dropped
        self.assertEqual(entry["prs"], [9, 10, 12])
        st = release.release()
        self.assertEqual(st["shipped_prs"]["c2e"], [9, 10, 12])
        self.assertNotIn(11, st["shipped_prs"]["c2e"])

    def test_record_rolled_back_drops_held_prs_after_last_started(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        release.record("c2e", "started", prs=[10, 11], sha="s0")
        release.record("c2e", "held", prs=[11], note="cherry-pick conflict")
        entry = release.record("c2e", "rolled-back", prs=[10, 11], note="issue")
        self.assertEqual(entry["prs"], [10])
        self.assertEqual(release.release()["shipped_prs"]["c2e"], [10])

    def test_rollback_failed_pauses(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        t0 = datetime(2026, 11, 5, 7, 0, tzinfo=timezone.utc)
        entry = release.record(
            "app", "rollback-failed", prs=[12], sha="sha456", note="revert conflict", now=t0
        )
        self.assertEqual(entry["event"], "rollback-failed")
        state = release.release()
        self.assertTrue(state["paused"].get("app"))
        self.assertNotIn("app", state["holds"])
        self.assertEqual(len(state["journal"]), 1)
        self.assertEqual(state["journal"][0]["event"], "rollback-failed")

    def test_reland_puts_a_rolled_back_pr_back_in_the_plan(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app",
                "--flow", "release-branch", "--project", "c2e")
        unreleased = mock.patch.object(release, "unreleased_prs", lambda cfg: ([{"number": 12}], "sha", []))
        unreleased.start()
        self.addCleanup(unreleased.stop)
        t0 = datetime(2026, 11, 5, 6, 0, tzinfo=timezone.utc)
        release.record("app", "shipped", prs=[11], sha="s1", now=t0)
        release.record("app", "rolled-back", prs=[12], note="false alarm", now=t0)
        self.assertEqual(release.release()["shipped_prs"]["app"], [11, 12])
        with self.assertRaises(FactoryError):
            release.reland("app", [11], now=t0)  # shipped, not rolled back
        with self.assertRaises(FactoryError):
            release.reland("app", [13], now=t0)  # never released
        entry = release.reland("app", [12], note="issue 1", now=t0)
        self.assertEqual((entry["event"], entry["prs"]), ("relanded", [12]))
        state = release.release()
        self.assertEqual(state["shipped_prs"]["app"], [11])
        self.assertEqual(state["journal"][-1]["event"], "relanded")
        with self.assertRaises(FactoryError):
            release.reland("app", [12], now=t0)  # already relanded
        release.record("app", "shipped", prs=[12], sha="s2", now=t0)
        self.assertEqual(release.release()["shipped_prs"]["app"], [11, 12])

    def test_reland_refused_when_the_revert_reached_the_base_branch(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app",
                "--flow", "release-branch", "--project", "c2e")
        t0 = datetime(2026, 11, 5, 6, 0, tzinfo=timezone.utc)
        release.record("app", "rolled-back", prs=[12], now=t0)
        with mock.patch.object(release, "unreleased_prs", lambda cfg: ([], "sha", [])):
            with self.assertRaises(FactoryError) as ctx:
                release.reland("app", [12, 12], now=t0)  # ship-all rollback: develop has the revert
        self.assertIn("reverts the revert", str(ctx.exception))
        self.assertIn(12, release.release()["shipped_prs"]["app"])
        self.ok("release", "product", "add", "fac", "--repo", "acme/fac", "--flow", "factory", "--project", "f")
        release.record("fac", "rolled-back", prs=[3], now=t0)
        with self.assertRaises(FactoryError):
            release.reland("fac", [3], now=t0)

    def test_unhold_refused_before_24h(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        t0 = datetime(2026, 11, 5, 6, 0, tzinfo=timezone.utc)
        release.record("app", "rolled-back", note="broken watch", now=t0)

        t_under = t0 + timedelta(hours=10)
        with self.assertRaises(FactoryError) as ctx:
            release.unhold("app", now=t_under)
        self.assertIn("hours remain", str(ctx.exception))
        self.assertIn("14", str(ctx.exception))

        with self.assertRaises(FactoryError) as ctx_nohold:
            release.unhold("other-product", now=t_under)
        self.assertIn("no hold on other-product", str(ctx_nohold.exception))

        t_after = t0 + timedelta(hours=24, minutes=1)
        res = release.unhold("app", now=t_after)
        self.assertEqual(res["since"], "2026-11-05T06:00:00Z")
        state = release.release()
        self.assertNotIn("app", state["holds"])

        with self.assertRaises(FactoryError) as ctx_again:
            release.unhold("app", now=t_after)
        self.assertIn("no hold on app", str(ctx_again.exception))

        # CLI unhold under 24h fails with fixed clock
        fixed_now = datetime(2026, 11, 5, 12, 0, 0, tzinfo=timezone.utc)
        release.record("app", "rolled-back", note="broken watch", now=fixed_now)
        with mock.patch("factory.release._now_utc", return_value=fixed_now + timedelta(hours=10)):
            code, _, err = run("release", "unhold", "app")
        self.assertNotEqual(code, 0)
        self.assertIn("hours remain", err)

        # CLI unhold with old hold succeeds with fixed clock
        with store.lock():
            st = release.release()
            st["holds"]["app"] = {
                "since": (fixed_now - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "issue": "old hold",
            }
            release.save_release(st)
        with mock.patch("factory.release._now_utc", return_value=fixed_now):
            unheld = self.ok("release", "unhold", "app")
        self.assertEqual(unheld["issue"], "old hold")

    def test_pause_all_and_resume(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        res = self.ok("release", "pause")
        self.assertEqual(res, {"*": True})
        state = release.release()
        self.assertTrue(state["paused"].get("*"))

        res = self.ok("release", "resume")
        self.assertEqual(res, {})
        state = release.release()
        self.assertNotIn("*", state["paused"])

        res = self.ok("release", "resume")
        self.assertEqual(res, {})

        res = self.ok("release", "pause", "app")
        self.assertEqual(res.get("app"), True)
        state = release.release()
        self.assertTrue(state["paused"].get("app"))

        res = self.ok("release", "resume", "app")
        self.assertNotIn("app", res)
        state = release.release()
        self.assertNotIn("app", state["paused"])

        res = self.ok("release", "resume", "app")
        self.assertNotIn("app", res)

    def test_status_json_for_product(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        res = self.ok("release", "status", "app")
        self.assertEqual(res, {
            "paused": False,
            "hold": None,
            "verdict": None,
            "mode": "shadow",
            "project": "c2e",
            "lastStarted": None,
            "journal": [],
            "override": None,
        })
        self.assertEqual(set(res.keys()), {"paused", "hold", "verdict", "mode", "project", "lastStarted", "journal", "override"})

        t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
        release.record("app", "rolled-back", note="broken deploy", now=t0)
        res = self.ok("release", "status", "app")
        self.assertFalse(res["paused"])
        self.assertIsNotNone(res["hold"])
        self.assertEqual(res["hold"]["issue"], "broken deploy")
        self.assertIsNone(res["verdict"])
        self.assertEqual(len(res["journal"]), 1)
        self.assertEqual(res["journal"][0]["event"], "rolled-back")

        self.ok("release", "pause")
        res = self.ok("release", "status", "app")
        self.assertTrue(res["paused"])

        tz_tunis = ZoneInfo("Africa/Tunis")
        today_fixed = datetime(2026, 11, 5, 12, 0, 0, tzinfo=timezone.utc)
        today_tunis = today_fixed.astimezone(tz_tunis).strftime("%Y-%m-%d")
        with store.lock():
            data = release.release()
            data["verdicts"][today_tunis] = {
                "app": {
                    "verdict": "ship-all",
                    "ship": [101, 102],
                    "held": [],
                    "reasons": ["2 PRs, all green"],
                    "score": "green",
                }
            }
            release.save_release(data)

        with mock.patch("factory.release._now_utc", return_value=today_fixed):
            res = self.ok("release", "status", "app")
        self.assertTrue(res["paused"])
        self.assertEqual(res["verdict"]["verdict"], "ship-all")
        self.assertEqual(res["verdict"]["ship"], [101, 102])

        code, _, err = run("release", "status", "app")
        self.assertEqual(code, 0, err)

        code, _, err = run("release", "status")
        self.assertEqual(code, 0, err)

    def test_status_unknown_product_raises(self):
        with self.assertRaises(FactoryError) as ctx:
            release.status("unknown_prod")
        self.assertIn("unknown product 'unknown_prod'", str(ctx.exception))
        code, _, err = run("release", "status", "unknown_prod")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown product 'unknown_prod'", err)

    def test_status_json_project_and_last_started(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        res = self.ok("release", "status", "c2e")
        self.assertEqual(res["project"], "c2e-proj")
        self.assertIsNone(res["lastStarted"])

        release.record("c2e", "started", prs=[101], sha="s1", note="prev=s0", now=datetime(2026, 11, 2, 7, 0, tzinfo=timezone.utc))
        release.record("c2e", "shipped", prs=[101], sha="s1", now=datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc))
        release.record("c2e", "started", prs=[102], sha="s2", note="prev=s1", now=datetime(2026, 11, 3, 7, 0, tzinfo=timezone.utc))

        res2 = self.ok("release", "status", "c2e")
        self.assertEqual(res2["project"], "c2e-proj")
        self.assertIsNotNone(res2["lastStarted"])
        self.assertEqual(res2["lastStarted"]["event"], "started")
        self.assertEqual(res2["lastStarted"]["sha"], "s2")
        self.assertEqual(res2["lastStarted"]["note"], "prev=s1")

    def test_pause_resume_unregistered_raises(self):
        with self.assertRaises(FactoryError):
            release.pause("nonexistent")
        with self.assertRaises(FactoryError):
            release.resume("nonexistent")
        code, _, err = run("release", "pause", "nonexistent")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown product 'nonexistent'", err)
        code, _, err = run("release", "resume", "nonexistent")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown product 'nonexistent'", err)

    def test_unhold_corrupt_since_raises(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        with store.lock():
            st = release.release()
            st["holds"]["c2e"] = {"since": None, "issue": "missing since"}
            release.save_release(st)
        with self.assertRaises(FactoryError) as ctx:
            release.unhold("c2e")
        self.assertIn("corrupt hold on c2e: missing since", str(ctx.exception))

        with store.lock():
            st = release.release()
            st["holds"]["c2e"] = {"since": "not-a-valid-iso-date", "issue": "bad date"}
            release.save_release(st)
        with self.assertRaises(FactoryError) as ctx:
            release.unhold("c2e")
        self.assertIn("corrupt hold on c2e: unparsable since", str(ctx.exception))


class ReleaseScoreTest(unittest.TestCase):
    def test_default_red_defined(self):
        self.assertEqual(
            release.DEFAULT_RED,
            [
                "**/migrations/**",
                "prisma/**",
                "supabase/migrations/**",
                "**/auth/**",
                "**/middleware.*",
                ".github/workflows/**",
                "helm/**",
                "charts/**",
                "**/payout*",
                "**/wallet*",
                "**/payment*",
                "**/checkout*",
                "**/fee[s_./-]*",
            ],
        )

    def test_migration_is_red(self):
        pr = {
            "number": 1,
            "title": "Migration PR",
            "files": ["libs/prisma-schema/prisma/migrations/20261101_x/migration.sql", "tests/foo_test.py"],
            "changed": 20,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "red")
        self.assertIn("migration", reasons)

    def test_product_red_path(self):
        pr = {
            "number": 2,
            "title": "Payment UI",
            "files": ["apps/payments/a.ts", "tests/foo_test.py"],
            "changed": 20,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr, red_paths=["apps/payments/**"])
        self.assertEqual(color, "red")
        self.assertIn("red path apps/payments/**", reasons)

    def test_workflow_only_is_yellow_with_yellow_paths(self):
        pr = {
            "number": 14,
            "title": "CI only",
            "files": [".github/workflows/ci.yml"],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "red")
        self.assertIn("infra", reasons)

        color, reasons = release.score_pr(pr, yellow_paths=[".github/workflows/**"])
        self.assertEqual(color, "yellow")
        self.assertIn("infra (yellow path .github/workflows/**)", reasons)
        self.assertNotIn("infra", reasons)

    def test_yellow_path_does_not_override_red_path(self):
        pr = {
            "number": 15,
            "title": "CI only",
            "files": [".github/workflows/ci.yml"],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(
            pr, red_paths=[".github/workflows/**"], yellow_paths=[".github/workflows/**"]
        )
        self.assertEqual(color, "red")
        self.assertIn("red path .github/workflows/**", reasons)

    def test_migration_still_red_with_workflow_yellow_paths(self):
        pr = {
            "number": 16,
            "title": "Migration and CI",
            "files": [
                "libs/prisma-schema/prisma/migrations/20261101_x/migration.sql",
                ".github/workflows/ci.yml",
            ],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr, yellow_paths=[".github/workflows/**"])
        self.assertEqual(color, "red")
        self.assertIn("migration", reasons)

    def test_yellow_path_never_relaxes_migration_or_money(self):
        pr = make_pr(5, files=["libs/db/prisma/migrations/0001_x/migration.sql", "src/payment.py", "tests/t.py"])
        color, reasons = release.score_pr(pr, yellow_paths=["*"])
        self.assertEqual(color, "red")
        self.assertIn("migration", reasons)
        self.assertIn("money path", reasons)

    def test_big_diff_is_yellow(self):
        pr_401 = {
            "number": 3,
            "title": "Big diff",
            "files": ["src/app.py", "tests/app_test.py"],
            "changed": 401,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color_401, reasons_401 = release.score_pr(pr_401)
        self.assertEqual(color_401, "yellow")
        self.assertIn("over 400 changed lines", reasons_401)

        pr_400 = {
            "number": 4,
            "title": "Border diff",
            "files": ["src/app.py", "tests/app_test.py"],
            "changed": 400,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color_400, reasons_400 = release.score_pr(pr_400)
        self.assertEqual(color_400, "green")
        self.assertEqual(reasons_400, [])

    def test_no_test_file_is_yellow(self):
        pr = {
            "number": 5,
            "title": "No test",
            "files": ["src/app.py"],
            "changed": 50,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "yellow")
        self.assertIn("no test file changed", reasons)

    def test_new_env_var_is_yellow(self):
        pr = {
            "number": 6,
            "title": "New env var",
            "files": ["src/config.ts", "tests/config_test.ts"],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": (
                "@@ -1 +1,4 @@\n"
                "+  const k = getEnv(\"NEW_KEY\");\n"
                "+  const proc = process.env.PROC_KEY;\n"
                "+  const secret = getEnv(MY_SECRET);\n"
            ),
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "yellow")
        self.assertIn("new env var NEW_KEY", reasons)
        self.assertIn("new env var PROC_KEY", reasons)
        self.assertIn("new env var MY_SECRET", reasons)

    def test_lockfile_is_yellow(self):
        lockfiles = (
            "package-lock.json",
            "bun.lock",
            "bun.lockb",
            "yarn.lock",
            "pnpm-lock.yaml",
            "requirements.txt",
            "poetry.lock",
            "go.sum",
        )
        for lockfile in lockfiles:
            pr = {
                "number": 7,
                "title": f"Bump {lockfile}",
                "files": [f"subdir/{lockfile}", "tests/foo_test.py"],
                "changed": 10,
                "filesComplete": True,
                "labels": [],
                "patch": "",
            }
            color, reasons = release.score_pr(pr)
            self.assertEqual(color, "yellow")
            self.assertIn("dependency bump", reasons)

    def test_truncated_files_is_red(self):
        pr = {
            "number": 8,
            "title": "Truncated PR",
            "files": ["src/app.py", "tests/app_test.py"],
            "changed": 100,
            "filesComplete": False,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "red")
        self.assertIn("file list incomplete", reasons)

    def test_risk_critical_label_is_red(self):
        pr = {
            "number": 9,
            "title": "Critical PR",
            "files": ["src/app.py", "tests/app_test.py"],
            "changed": 10,
            "filesComplete": True,
            "labels": ["risk:critical", "bug"],
            "patch": "",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "red")
        self.assertIn("risk-review critical", reasons)

    def test_four_yellows_make_red(self):
        four_yellows = [("yellow", ["a"]), ("yellow", ["b"]), ("yellow", ["c"]), ("yellow", ["d"])]
        self.assertEqual(release.release_score(four_yellows), "red")

        three_yellows = [("yellow", ["a"]), ("yellow", ["b"]), ("yellow", ["c"])]
        self.assertEqual(release.release_score(three_yellows), "yellow")

        empty = []
        self.assertEqual(release.release_score(empty), "green")

        all_green = [("green", []), ("green", [])]
        self.assertEqual(release.release_score(all_green), "green")

        one_red = [("green", []), ("red", ["migration"])]
        self.assertEqual(release.release_score(one_red), "red")

    def test_money_path_is_red(self):
        for f in ("services/payout.py", "wallet/balance.ts", "checkout/cart.js", "fee_calc.py"):
            pr = {
                "number": 10,
                "title": "Money",
                "files": [f, "tests/test_money.py"],
                "changed": 10,
                "filesComplete": True,
                "labels": [],
                "patch": "",
            }
            color, reasons = release.score_pr(pr)
            self.assertEqual(color, "red")
            self.assertIn("money path", reasons)

    def test_feedback_is_not_money(self):
        feed_files = [
            "feedback.tsx",
            "src/components/feedback/Form.tsx",
            "apps/web/feed/list.ts",
            "src/utils/feeds.ts",
            "tests/test_feed.py",
        ]
        pr_green = {
            "number": 101,
            "title": "Feedback and feeds",
            "files": feed_files,
            "changed": 20,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr_green)
        self.assertEqual(color, "green")
        self.assertEqual(reasons, [])

        for fee_path in ("apps/payments/fees.ts", "src/fee.ts"):
            pr_red = {
                "number": 102,
                "title": "Fee update",
                "files": [fee_path, "tests/test_money.py"],
                "changed": 10,
                "filesComplete": True,
                "labels": [],
                "patch": "",
            }
            color_red, reasons_red = release.score_pr(pr_red)
            self.assertEqual(color_red, "red")
            self.assertIn("money path", reasons_red)

    def test_auth_and_infra_red(self):
        pr_auth = {
            "number": 11,
            "title": "Auth",
            "files": ["src/auth/token.ts", "middleware.ts", "tests/test_auth.ts"],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr_auth)
        self.assertEqual(color, "red")
        self.assertIn("auth", reasons)

        pr_infra = {
            "number": 12,
            "title": "Infra",
            "files": [".github/workflows/deploy.yml", "helm/values.yaml", "charts/app/Chart.yaml", "tests/test_ci.py"],
            "changed": 10,
            "filesComplete": True,
            "labels": [],
            "patch": "",
        }
        color, reasons = release.score_pr(pr_infra)
        self.assertEqual(color, "red")
        self.assertIn("infra", reasons)

    def test_mixed_red_and_yellow_reasons_and_dedup(self):
        pr = {
            "number": 13,
            "title": "Mixed",
            "files": [
                "migrations/001.sql",
                "prisma/migrations/002.sql",
                "package-lock.json",
            ],
            "changed": 500,
            "filesComplete": False,
            "labels": ["risk:critical"],
            "patch": "@@ -1 +1,2 @@\n+ process.env.FOO\n",
        }
        color, reasons = release.score_pr(pr)
        self.assertEqual(color, "red")
        # All red reasons present
        self.assertIn("file list incomplete", reasons)
        self.assertIn("risk-review critical", reasons)
        self.assertIn("migration", reasons)
        # Migration only once
        self.assertEqual(reasons.count("migration"), 1)
        # All yellow reasons present
        self.assertIn("over 400 changed lines", reasons)
        self.assertIn("no test file changed", reasons)
        self.assertIn("new env var FOO", reasons)
        self.assertIn("dependency bump", reasons)
        # No duplicates
        self.assertEqual(len(reasons), len(set(reasons)))


def make_pr(
    number: int,
    merged_at: str = "2026-11-01T10:00:00Z",
    color: str = "green",
    labels: list[str] | None = None,
    score_reasons: list[str] | None = None,
    title: str = "",
    files: list[str] | None = None,
) -> dict:
    return {
        "number": number,
        "title": title or f"PR #{number}",
        "mergedAt": merged_at,
        "labels": list(labels) if labels else [],
        "files": list(files) if files is not None else ["src/app.py", "tests/test_app.py"],
        "changed": 10,
        "filesComplete": True,
        "patch": "",
        "color": color,
        "scoreReasons": list(score_reasons) if score_reasons else [],
    }


class ReleaseDecideTest(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Africa/Tunis")
        self.mon = datetime(2026, 11, 2, 7, 30, tzinfo=self.tz)
        self.fri = datetime(2026, 11, 6, 7, 30, tzinfo=self.tz)
        self.sat = datetime(2026, 11, 7, 7, 30, tzinfo=self.tz)
        self.empty_state = {"paused": {}, "holds": {}, "journal": []}

    def test_no_release_label_is_held(self):
        pr1 = make_pr(1, "2026-11-01T10:00:00Z", color="green", labels=["no-release"])
        pr2 = make_pr(2, "2026-11-01T11:00:00Z", color="green")
        res = release.decide([pr1, pr2], self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], [2])
        self.assertEqual(res["held"], [{"number": 1, "reason": "no-release label"}])
        self.assertEqual(res["score"], "green")

        # When only no-release PRs exist, verdict is wait with "nothing to release"
        res_none = release.decide([pr1], self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res_none["verdict"], "wait")
        self.assertEqual(res_none["ship"], [])
        self.assertEqual(res_none["held"], [{"number": 1, "reason": "no-release label"}])
        self.assertEqual(res_none["reasons"], ["nothing to release"])
        self.assertEqual(res_none["score"], "green")

    def test_no_release_held_turns_ship_all_into_cherry_pick(self):
        pr1 = make_pr(1, "2026-11-01T10:00:00Z", color="green", labels=["no-release"])
        pr2 = make_pr(2, "2026-11-01T11:00:00Z", color="green")
        res = release.decide([pr1, pr2], self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], [2])
        self.assertEqual(res["held"], [{"number": 1, "reason": "no-release label"}])
        self.assertEqual(res["score"], "green")

    def test_cap_overflow_is_cherry_pick(self):
        prs = [
            make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="green")
            for i in range(1, 13)
        ]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], list(range(1, 11)))
        self.assertEqual(res["held"], [
            {"number": 11, "reason": "over the 10-PR cap"},
            {"number": 12, "reason": "over the 10-PR cap"},
        ])
        self.assertEqual(res["score"], "green")

    def test_friday_partial_is_cherry_pick(self):
        pr1 = make_pr(1, "2026-11-05T01:00:00Z", color="red", labels=["fix"], score_reasons=["migration"])
        pr2 = make_pr(2, "2026-11-05T02:00:00Z", color="green", labels=["fix"])
        pr3 = make_pr(3, "2026-11-05T03:00:00Z", color="yellow", labels=["feature"])
        res = release.decide([pr1, pr2, pr3], self.empty_state, "c2e", True, self.fri)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], [2])
        self.assertEqual(res["held"], [
            {"number": 1, "reason": "Friday: only green bug/fix PRs"},
            {"number": 3, "reason": "Friday: only green bug/fix PRs"},
        ])
        self.assertEqual(res["score"], "green")

    def test_decide_unparsable_journal_at_skipped(self):
        pr = make_pr(1, color="green")
        state = {
            "paused": {},
            "holds": {},
            "journal": [
                {"at": "invalid-timestamp", "product": "c2e", "event": "rolled-back"},
                {"at": "garbage-date", "product": "c2e", "event": "shipped"},
            ],
        }
        res = release.decide([pr], state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "ship-all")
        self.assertEqual(res["ship"], [1])

    def test_unmapped_commits_forces_cherry_pick(self):
        pr = make_pr(1, color="green")
        state = {"paused": {}, "holds": {}, "journal": []}
        res = release.decide([pr], state, "c2e", True, self.mon, unmapped=2)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], [1])
        self.assertIn("2 commit(s) on develop without a PR: not shipped", res["reasons"])

    def test_unmapped_commits_names_up_to_3_short_shas(self):
        pr = make_pr(1, color="green")
        state = {"paused": {}, "holds": {}, "journal": []}
        # 1 commit
        res1 = release.decide([pr], state, "c2e", True, self.mon, unmapped=["1111111aaa"])
        self.assertEqual(res1["verdict"], "cherry-pick")
        self.assertIn("1 commit(s) on develop without a PR (1111111): not shipped", res1["reasons"])

        # 2 commits
        res2 = release.decide([pr], state, "c2e", True, self.mon, unmapped=["1111111aaa", "2222222bbb"])
        self.assertIn("2 commit(s) on develop without a PR (1111111, 2222222): not shipped", res2["reasons"])

        # 3 commits
        res3 = release.decide([pr], state, "c2e", True, self.mon, unmapped=["1111111aaa", "2222222bbb", "3333333ccc"])
        self.assertIn("3 commit(s) on develop without a PR (1111111, 2222222, 3333333): not shipped", res3["reasons"])

        # 4 commits (truncated after 3 with ...)
        res4 = release.decide([pr], state, "c2e", True, self.mon, unmapped=["1111111aaa", "2222222bbb", "3333333ccc", "4444444ddd"])
        self.assertIn("4 commit(s) on develop without a PR (1111111, 2222222, 3333333, ...): not shipped", res4["reasons"])

    def _factory_state(self):
        return {
            "products": {"factory": {"repo": "acme/factory", "flow": "factory",
                                     "base": "main", "head": "main", "mode": "live"}},
            "paused": {}, "holds": {}, "journal": [],
        }

    def test_factory_single_red_ships_solo(self):
        res = release.decide([make_pr(1, color="red")], self._factory_state(), "factory", True, self.mon)
        self.assertEqual(res["verdict"], "solo-red")
        self.assertEqual(res["ship"], [1])
        self.assertNotIn("stall", res)

    def test_factory_red_with_others_waits_and_flags_stall(self):
        prs = [make_pr(1, "2026-11-01T10:00:00Z", color="green"), make_pr(2, "2026-11-01T11:00:00Z", color="red")]
        res = release.decide(prs, self._factory_state(), "factory", True, self.mon)
        self.assertEqual(res["verdict"], "wait")
        self.assertEqual(res["ship"], [])
        self.assertEqual(res["stall"], 2)
        self.assertIn("red #2 cannot ship alone", res["reasons"][0])

    def test_factory_four_yellows_ship_all_of_main(self):
        prs = [make_pr(i, f"2026-11-01T1{i}:00:00Z", color="yellow") for i in range(1, 5)]
        res = release.decide(prs, self._factory_state(), "factory", True, self.mon)
        self.assertEqual(res["verdict"], "ship-all")
        self.assertEqual(res["ship"], [1, 2, 3, 4])
        self.assertEqual(res["held"], [])
        self.assertIn("4 or more yellows make this release red", res["reasons"])

    def test_factory_over_cap_ships_all_of_main(self):
        prs = [make_pr(i, f"2026-11-01T10:{i:02d}:00Z", color="green") for i in range(1, 13)]
        res = release.decide(prs, self._factory_state(), "factory", True, self.mon)
        self.assertEqual(res["verdict"], "ship-all")
        self.assertEqual(len(res["ship"]), 12)
        self.assertIn("over the 10-PR cap", res["reasons"])

    def test_factory_friday_non_fix_past_cap_waits(self):
        fri = self.mon + timedelta(days=4)
        prs = [make_pr(i, f"2026-11-01T10:{i:02d}:00Z", color="green", labels=["fix"]) for i in range(1, 11)]
        prs.append(make_pr(99, "2026-11-01T11:00:00Z", color="green"))
        res = release.decide(prs, self._factory_state(), "factory", True, fri)
        self.assertEqual(res["verdict"], "wait")
        self.assertIn("#99 is not a green bug/fix PR", res["reasons"][0])

    def test_factory_no_release_or_unmapped_waits_without_stall(self):
        held = make_pr(2, "2026-11-01T11:00:00Z", color="green")
        held["labels"] = ["no-release"]
        prs = [make_pr(1, "2026-11-01T10:00:00Z", color="green"), held]
        res = release.decide(prs, self._factory_state(), "factory", True, self.mon)
        self.assertEqual(res["verdict"], "wait")
        self.assertIn("#2 has the no-release label", res["reasons"][0])
        self.assertNotIn("stall", res)
        res2 = release.decide([make_pr(1, color="green")], self._factory_state(), "factory", True, self.mon, unmapped=1)
        self.assertEqual(res2["verdict"], "wait")
        self.assertNotIn("stall", res2)

    def test_paused_waits(self):
        pr = make_pr(1, color="green")
        # paused for product
        state = {"paused": {"c2e": True}, "holds": {}, "journal": []}
        res = release.decide([pr], state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "wait")
        self.assertEqual(res["ship"], [])
        self.assertEqual(res["reasons"], ["paused"])

        # paused wildcard
        state_star = {"paused": {"*": True}, "holds": {}, "journal": []}
        res_star = release.decide([pr], state_star, "c2e", True, self.mon)
        self.assertEqual(res_star["verdict"], "wait")
        self.assertEqual(res_star["ship"], [])
        self.assertEqual(res_star["reasons"], ["paused"])

    def test_hold_waits(self):
        pr = make_pr(1, color="green")
        state = {
            "paused": {},
            "holds": {"c2e": {"since": "2026-11-01T06:00:00Z", "issue": "payments degraded"}},
            "journal": [],
        }
        res = release.decide([pr], state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "wait")
        self.assertEqual(res["ship"], [])
        self.assertEqual(res["reasons"], ["on hold: payments degraded"])

    def test_rollback_24h_waits(self):
        pr = make_pr(1, color="green")
        # self.mon is 2026-11-02 07:30:00+01:00 = 2026-11-02 06:30:00 UTC
        # 23h59 ago = 2026-11-01 06:31:00 UTC -> under 24h -> waits
        state_23h59 = {
            "paused": {},
            "holds": {},
            "journal": [{"at": "2026-11-01T06:31:00Z", "product": "c2e", "event": "rolled-back", "prs": [99], "sha": None, "note": "bad"}],
        }
        res_wait = release.decide([pr], state_23h59, "c2e", True, self.mon)
        self.assertEqual(res_wait["verdict"], "wait")
        self.assertEqual(res_wait["ship"], [])
        self.assertEqual(res_wait["reasons"], ["rolled back under 24h ago"])

        # 24h01 ago = 2026-11-01 06:29:00 UTC -> not under 24h -> does not wait
        state_24h01 = {
            "paused": {},
            "holds": {},
            "journal": [{"at": "2026-11-01T06:29:00Z", "product": "c2e", "event": "rolled-back", "prs": [99], "sha": None, "note": "bad"}],
        }
        res_pass = release.decide([pr], state_24h01, "c2e", True, self.mon)
        self.assertEqual(res_pass["verdict"], "ship-all")
        self.assertEqual(res_pass["ship"], [1])

    def test_already_shipped_today_waits(self):
        pr = make_pr(1, color="green")
        # shipped today in Africa/Tunis (e.g. 05:00 UTC on 2026-11-02 = 06:00 Africa/Tunis)
        state_shipped = {
            "paused": {},
            "holds": {},
            "journal": [{"at": "2026-11-02T05:00:00Z", "product": "c2e", "event": "shipped", "prs": [99], "sha": "abc", "note": "ok"}],
        }
        res_shipped = release.decide([pr], state_shipped, "c2e", True, self.mon)
        self.assertEqual(res_shipped["verdict"], "wait")
        self.assertEqual(res_shipped["ship"], [])
        self.assertEqual(res_shipped["reasons"], ["already released today"])

        # started today in Africa/Tunis
        state_started = {
            "paused": {},
            "holds": {},
            "journal": [{"at": "2026-11-02T06:00:00Z", "product": "c2e", "event": "started", "prs": [99], "sha": "abc", "note": "running"}],
        }
        res_started = release.decide([pr], state_started, "c2e", True, self.mon)
        self.assertEqual(res_started["verdict"], "wait")
        self.assertEqual(res_started["ship"], [])
        self.assertEqual(res_started["reasons"], ["already released today"])

        # shipped yesterday does not wait
        state_yesterday = {
            "paused": {},
            "holds": {},
            "journal": [{"at": "2026-11-01T08:00:00Z", "product": "c2e", "event": "shipped", "prs": [99], "sha": "abc", "note": "ok"}],
        }
        res_yesterday = release.decide([pr], state_yesterday, "c2e", True, self.mon)
        self.assertEqual(res_yesterday["verdict"], "ship-all")
        self.assertEqual(res_yesterday["ship"], [1])

    def test_weekend_waits(self):
        pr = make_pr(1, color="green")
        res_sat = release.decide([pr], self.empty_state, "c2e", True, self.sat)
        self.assertEqual(res_sat["verdict"], "wait")
        self.assertEqual(res_sat["ship"], [])
        self.assertEqual(res_sat["reasons"], ["weekend"])

        sun = datetime(2026, 11, 8, 7, 30, tzinfo=self.tz)
        res_sun = release.decide([pr], self.empty_state, "c2e", True, sun)
        self.assertEqual(res_sun["verdict"], "wait")
        self.assertEqual(res_sun["ship"], [])
        self.assertEqual(res_sun["reasons"], ["weekend"])

    def test_ci_red_waits(self):
        pr = make_pr(1, color="green")
        res = release.decide([pr], self.empty_state, "c2e", ci_green=False, now=self.mon)
        self.assertEqual(res["verdict"], "wait")
        self.assertEqual(res["ship"], [])
        self.assertEqual(res["reasons"], ["CI is not green"])

    def test_cap_10_oldest_first(self):
        prs = [
            make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="green")
            for i in range(1, 13)
        ]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], list(range(1, 11)))
        self.assertEqual(res["held"], [
            {"number": 11, "reason": "over the 10-PR cap"},
            {"number": 12, "reason": "over the 10-PR cap"},
        ])

    def _cuts_state(self, events, cuts=2, cap=None):
        cfg = {"repo": "acme/app", "cuts_per_day": cuts}
        if cap:
            cfg["pr_cap"] = cap
        journal = [{"at": at, "product": "c2e", "event": ev, "prs": [99], "sha": None, "note": ""} for at, ev in events]
        return {"paused": {}, "holds": {}, "journal": journal, "products": {"c2e": cfg}}

    def test_pr_cap_20_keeps_20(self):
        prs = [make_pr(i, f"2026-11-01T00:{i:02d}:00Z", color="green") for i in range(1, 23)]
        res = release.decide(prs, self._cuts_state([], cuts=1, cap=20), "c2e", True, self.mon)
        self.assertEqual(res["ship"], list(range(1, 21)))
        self.assertEqual(res["held"], [{"number": 21, "reason": "over the 20-PR cap"},
                                       {"number": 22, "reason": "over the 20-PR cap"}])

    def test_one_cut_a_day_still_waits_after_a_shipped_cut(self):
        state = self._cuts_state([("2026-11-02T05:00:00Z", "started"), ("2026-11-02T06:00:00Z", "shipped")], cuts=1)
        res = release.decide([make_pr(1, "2026-11-01T00:00:00Z")], state, "c2e", True, self.mon)
        self.assertEqual(res["reasons"], ["already released today"])

    def test_second_cut_after_the_first_shipped(self):
        later = datetime(2026, 11, 2, 13, 30, tzinfo=self.tz)
        state = self._cuts_state([("2026-11-02T06:40:00Z", "started"), ("2026-11-02T08:00:00Z", "shipped")])
        prs = [make_pr(1, "2026-11-01T01:00:00Z", color="red", score_reasons=["migration"]),
               make_pr(2, "2026-11-01T02:00:00Z", color="green"),
               make_pr(3, "2026-11-01T03:00:00Z", color="green")]
        res = release.decide(prs, state, "c2e", True, later)
        self.assertEqual(res["verdict"], "ship-all")
        self.assertEqual(res["ship"], [1, 2, 3])
        self.assertEqual(res["held"], [])
        self.assertEqual(res["reasons"], ["3 PRs, 1 red"])

    def test_a_cut_recorded_only_as_shipped_counts(self):
        later = datetime(2026, 11, 2, 13, 30, tzinfo=self.tz)
        state = self._cuts_state([("2026-11-02T08:00:00Z", "shipped"), ("2026-11-02T09:00:00Z", "shipped")])
        res = release.decide([make_pr(1, "2026-11-01T01:00:00Z")], state, "c2e", True, later)
        self.assertEqual(res["reasons"], ["already released today"])
        self.assertTrue(res["routine"])  # ends by itself: no waiting notice
        red_ci = release.decide([make_pr(1, "2026-11-01T01:00:00Z")], self.empty_state, "c2e", False, self.mon)
        self.assertEqual((red_ci["reasons"], red_ci.get("routine")), (["CI is not green"], None))

    def test_second_cut_waits_while_the_first_is_open(self):
        later = datetime(2026, 11, 2, 13, 30, tzinfo=self.tz)
        for last in ("started", "held"):
            with self.subTest(last=last):
                events = [("2026-11-02T06:40:00Z", "started")] + ([("2026-11-02T07:00:00Z", "held")] if last == "held" else [])
                res = release.decide([make_pr(2, "2026-11-01T02:00:00Z")], self._cuts_state(events), "c2e", True, later)
                self.assertEqual(res["reasons"], ["today's earlier release is still open"])

    def test_no_third_cut(self):
        later = datetime(2026, 11, 2, 16, 0, tzinfo=self.tz)
        events = [("2026-11-02T06:40:00Z", "started"), ("2026-11-02T08:00:00Z", "shipped"),
                  ("2026-11-02T12:40:00Z", "started"), ("2026-11-02T14:00:00Z", "shipped")]
        res = release.decide([make_pr(2, "2026-11-01T02:00:00Z")], self._cuts_state(events), "c2e", True, later)
        self.assertEqual(res["reasons"], ["already released today"])

    def test_product_set_pr_cap_and_cuts(self):
        from types import SimpleNamespace
        cur = {}
        release._apply_meta(cur, SimpleNamespace(pr_cap=20, cuts_per_day=2))
        self.assertEqual((cur["pr_cap"], cur["cuts_per_day"]), (20, 2))
        for bad in ({"pr_cap": 0}, {"cuts_per_day": -1}):
            with self.subTest(bad=bad), self.assertRaises(release.FactoryError):
                release._apply_meta({}, SimpleNamespace(**bad))

    def test_keep_stored_verdict(self):
        day = datetime(2026, 11, 2).date()
        shipped = {"relayed": True, "ship": [1], "at": "2026-11-02T06:30:00Z"}
        one = self._cuts_state([("2026-11-02T06:40:00Z", "started"), ("2026-11-02T08:00:00Z", "shipped")], cuts=1)
        self.assertTrue(release._keep_stored(one, "c2e", shipped, day))
        two = self._cuts_state([("2026-11-02T06:40:00Z", "started"), ("2026-11-02T08:00:00Z", "shipped")])
        self.assertFalse(release._keep_stored(two, "c2e", shipped, day))
        self.assertFalse(release._keep_stored(self._cuts_state([]), "c2e", {"relayed": True, "ship": []}, day))
        self.assertTrue(release._keep_stored(self._cuts_state([]), "c2e", shipped, day))  # relayed, not cut yet
        still_open = self._cuts_state([("2026-11-02T06:40:00Z", "started")])
        self.assertTrue(release._keep_stored(still_open, "c2e", shipped, day))
        before = self._cuts_state([("2026-11-02T05:00:00Z", "started"), ("2026-11-02T06:00:00Z", "shipped")])
        self.assertTrue(release._keep_stored(before, "c2e", shipped, day))  # that cut predates the verdict

    def test_front_override_beats_cap_among_reds(self):
        prs = [make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="red", score_reasons=["migration"]) for i in range(1, 13)]
        state = {"products": {"c2e": {"repo": "acme/App"}},
                 "queue_actions": {"acme/app#12": {"front": "2026-11-02T00:00:00Z"}}}
        res = release.decide(prs, state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], list(range(1, 10)) + [12])

    def test_front_override_ships_in_merge_order(self):
        prs = [make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="green") for i in range(1, 13)]
        state = {"products": {"c2e": {"repo": "acme/app"}}, "queue_actions": {"acme/app#12": {"front": "x"}}}
        res = release.decide(prs, state, "c2e", True, self.mon)
        self.assertEqual(res["ship"], list(range(1, 10)) + [12])

    def test_friday_only_green_fixes(self):
        pr1 = make_pr(1, "2026-11-05T01:00:00Z", color="green", labels=["bug"])
        pr2 = make_pr(2, "2026-11-05T02:00:00Z", color="green", labels=["fix"])
        pr3 = make_pr(3, "2026-11-05T03:00:00Z", color="green", labels=["feature"])
        pr4 = make_pr(4, "2026-11-05T04:00:00Z", color="yellow", labels=["bug"])
        pr5 = make_pr(5, "2026-11-05T05:00:00Z", color="red", labels=["fix"], score_reasons=["migration"])
        res = release.decide([pr1, pr2, pr3, pr4, pr5], self.empty_state, "c2e", True, self.fri)
        self.assertEqual(res["verdict"], "cherry-pick")
        self.assertEqual(res["ship"], [1, 2])
        self.assertEqual(res["held"], [
            {"number": 3, "reason": "Friday: only green bug/fix PRs"},
            {"number": 4, "reason": "Friday: only green bug/fix PRs"},
            {"number": 5, "reason": "Friday: only green bug/fix PRs"},
        ])

    def test_friday_all_red_waits(self):
        pr1 = make_pr(1, "2026-11-05T01:00:00Z", color="red", labels=["bug"], score_reasons=["migration"])
        pr2 = make_pr(2, "2026-11-05T02:00:00Z", color="red", labels=["fix"], score_reasons=["infra"])
        pr3 = make_pr(3, "2026-11-05T03:00:00Z", color="green", labels=["feature"])
        res = release.decide([pr1, pr2, pr3], self.empty_state, "c2e", True, self.fri)
        self.assertEqual(res["verdict"], "wait")
        self.assertEqual(res["ship"], [])
        self.assertEqual(res["reasons"], ["Friday: no green bug/fix PR"])
        self.assertEqual(res["held"], [])
        self.assertEqual(res["score"], "red")

    def test_all_green_ships_all(self):
        prs = [
            make_pr(1, "2026-11-01T01:00:00Z", color="green"),
            make_pr(2, "2026-11-01T02:00:00Z", color="green"),
            make_pr(3, "2026-11-01T03:00:00Z", color="green"),
        ]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual(res["verdict"], "ship-all")
        self.assertEqual(res["ship"], [1, 2, 3])
        self.assertEqual(res["held"], [])
        self.assertEqual(res["score"], "green")
        self.assertEqual(res["reasons"], ["3 PRs, all green"])

    def test_reds_and_yellows_ship_together(self):
        prs = [make_pr(1, "2026-11-01T01:00:00Z", color="green"),
               make_pr(2, "2026-11-01T02:00:00Z", color="red", score_reasons=["migration"]),
               make_pr(3, "2026-11-01T03:00:00Z", color="red", score_reasons=["money path"]),
               make_pr(4, "2026-11-01T04:00:00Z", color="yellow", score_reasons=["over 400 changed lines"])]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual((res["verdict"], res["ship"], res["held"]), ("ship-all", [1, 2, 3, 4], []))
        self.assertEqual((res["score"], res["reasons"]), ("red", ["4 PRs, 2 red"]))

    def test_four_yellows_all_ship(self):
        prs = [make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="yellow", score_reasons=["dependency bump"])
               for i in range(1, 5)]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual((res["verdict"], res["ship"], res["held"]), ("ship-all", [1, 2, 3, 4], []))
        self.assertEqual(res["reasons"], ["4 PRs, green/yellow"])

    def test_cap_holds_the_newest_whatever_the_colour(self):
        prs = [make_pr(i, f"2026-11-01T{i:02d}:00:00Z", color="red") for i in range(1, 13)]
        res = release.decide(prs, self.empty_state, "c2e", True, self.mon)
        self.assertEqual((res["verdict"], res["ship"]), ("cherry-pick", list(range(1, 11))))
        self.assertEqual([h["reason"] for h in res["held"]], ["over the 10-PR cap"] * 2)


class ReleaseDayOverrideTest(unittest.TestCase):
    """`factory release allow`: an owner-answered ask lifts the weekend and Friday rules for today only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        tz = ZoneInfo("Africa/Tunis")
        self.fri = datetime(2026, 11, 6, 7, 30, tzinfo=tz)
        self.sat = datetime(2026, 11, 7, 7, 30, tzinfo=tz)
        self.sun = datetime(2026, 11, 8, 7, 30, tzinfo=tz)
        code, _, err = run("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch",
                           "--project", "p")
        self.assertEqual(code, 0, err)
        self.ask = release.override_ask(["app"], "ship the fix", now=self.fri)["id"]
        self.answer(self.fri)
        self.ci = True

    def answer(self, when, choice="a", ask=None, by=None):
        """Answer `ask` (default: today's override ask) at `when`; by=... makes it an agent's answer."""
        at = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ans = store.read("answers.json", {})
        ans[ask or self.ask] = {"choice": choice, "note": "", "at": at, **({"by": by} if by else {})}
        store.write("answers.json", ans)

    def grant(self, when, ask=None):
        return release.allow("app", ask or self.ask, now=when)

    def saturday_ask(self):
        self.ask = release.override_ask(["app"], "ship the fix", now=self.sat)["id"]
        self.answer(self.sat)

    def plan(self, now, prs=None):
        prs = [make_pr(1, color="green", labels=["feature"])] if prs is None else prs
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", side_effect=lambda *a, **k: self.ci), \
             mock.patch("factory.relay.enqueue_message"):
            return release.plan(now=now, dry=True)["app"]

    def test_saturday_waits_then_ships_then_expires(self):
        self.assertEqual(self.plan(self.sat)["reasons"], ["weekend"])
        self.saturday_ask(); self.grant(self.sat)
        v = self.plan(self.sat)
        self.assertEqual((v["verdict"], v["ship"]), ("ship-all", [1]))
        self.assertEqual(self.plan(self.sun)["reasons"], ["weekend"])  # the next day it is gone

    def test_friday_non_fix_waits_then_ships(self):
        self.assertEqual(self.plan(self.fri)["reasons"], ["Friday: no green bug/fix PR"])
        self.grant(self.fri)
        v = self.plan(self.fri)
        self.assertEqual((v["verdict"], v["ship"]), ("ship-all", [1]))

    def test_friday_override_expires_next_day(self):
        self.grant(self.fri)
        self.assertEqual(self.plan(self.sat)["reasons"], ["weekend"])

    def test_agent_unanswered_missing_and_plain_asks_refused(self):
        self.answer(self.fri, by={"id": "pm", "name": "PM"})
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri)
        self.assertIn("no owner answer", str(cm.exception))
        store.write("answers.json", {})
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri)
        self.assertIn("no owner answer", str(cm.exception))
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri, ask="never-asked")
        self.assertIn("not a release override ask", str(cm.exception))
        plain = store.add_ask_item("p", "action", "Release app today?", "", "", [["a", "yes"], ["b", "no"]], "a", "",
                                   "pm", "")["id"]  # same words, but not an override ask
        self.answer(self.fri, ask=plain)
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri, ask=plain)
        self.assertIn("not a release override ask", str(cm.exception))
        self.assertEqual(release.release()["day_overrides"], {})
        self.assertEqual(self.plan(self.fri)["verdict"], "wait")

    def test_unknown_product_refused(self):
        with self.assertRaises(FactoryError) as cm:
            release.allow("nope", self.ask, now=self.fri)
        self.assertIn("unknown product", str(cm.exception))

    def test_red_ci_and_pause_still_block(self):
        self.saturday_ask(); self.grant(self.sat)
        self.ci = False
        self.assertEqual(self.plan(self.sat)["reasons"], ["CI is not green"])
        self.ci = True
        release.pause("app")
        self.assertEqual(self.plan(self.sat)["reasons"], ["paused"])

    def test_factory_flow_friday_override(self):
        state = {"products": {"app": {"flow": "factory", "pr_cap": 1}}}
        prs = [make_pr(1, color="green", labels=["feature"]), make_pr(2, "2026-11-01T11:00:00Z", labels=["feature"])]
        self.assertEqual(release.decide(prs, state, "app", True, self.fri)["verdict"], "wait")
        state["day_overrides"] = {"app": {"date": "2026-11-06", "ask": "owner-ask"}}
        v = release.decide(prs, state, "app", True, self.fri)  # over the cap: the factory ships all of main
        self.assertEqual((v["verdict"], v["ship"]), ("ship-all", [1, 2]))

    def test_status_shows_override_and_journal(self):
        code, item, err = run("release", "override-ask", "app", "--why", "ship the fix")
        self.assertEqual(code, 0, err)
        self.answer(datetime.now(timezone.utc), ask=item["id"])
        code, obj, err = run("release", "allow", "app", "--ask", item["id"])
        self.assertEqual(code, 0, err)
        code, st, err = run("release", "status", "app")
        self.assertEqual(code, 0, err)
        self.assertEqual(st["override"]["ask"], item["id"])
        self.assertEqual(st["override"]["date"], obj["date"])
        self.assertEqual(st["journal"][-1]["event"], "day-override")
        self.assertIn(item["id"], st["journal"][-1]["note"])
        obj, _ = release.status("app", now=datetime.fromisoformat(obj["date"] + "T00:00:00+01:00") + timedelta(days=1, hours=1))
        self.assertIsNone(obj["override"])

    def test_no_answer_other_product_and_stale_ask_refused(self):
        self.answer(self.fri, choice="b")  # the owner said no
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri)
        self.assertIn("not 'a'", str(cm.exception))
        run("release", "product", "add", "web", "--repo", "acme/web", "--flow", "release-branch", "--project", "p")
        self.answer(self.fri)
        with self.assertRaises(FactoryError) as cm:
            release.allow("web", self.ask, now=self.fri)  # the ask names app only
        self.assertIn("not 'web'", str(cm.exception))
        self.answer(self.sat)  # Friday's ask, answered and used on Saturday
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.sat)
        self.assertIn("not 'app' on 2026-11-07", str(cm.exception))
        self.ask = release.override_ask(["app"], "x", now=self.sat)["id"]
        self.answer(self.fri)  # today's ask carrying yesterday's answer time
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.sat)
        self.assertIn("not today", str(cm.exception))
        self.assertEqual(release.release()["day_overrides"], {})

    def test_resolved_ask_grants_and_bad_answer_time_refused(self):
        ans = store.read("answers.json", {})
        ans[self.ask]["at"] = "not a time"
        store.write("answers.json", ans)
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri)
        self.assertIn("answered on None", str(cm.exception))
        with store.lock():
            store.close_item(self.ask)  # resolved, with the owner's answer kept only on the item
            box = store.inbox()
            box["resolved"][-1]["answer"] = {"choice": "a", "note": "", "at": "2026-11-06T06:00:00Z"}
            store.write("inbox.json", box)
        store.write("answers.json", {})
        self.assertEqual(self.grant(self.fri)["ask"], self.ask)

    def test_override_ask_refuses_unknown_products(self):
        with self.assertRaises(FactoryError):
            release.override_ask(["app", "nope"], "x", now=self.fri)

    def test_one_answer_grants_a_product_once(self):
        self.grant(self.fri)
        with self.assertRaises(FactoryError) as cm:
            self.grant(self.fri)
        self.assertIn("already granted", str(cm.exception))

class ReleasePlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.tz = ZoneInfo("Africa/Tunis")
        self.mon = datetime(2026, 11, 2, 7, 30, tzinfo=self.tz)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def test_plan_scores_with_product_yellow_paths(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        self.ok("release", "product", "set", "app", "--mode", "live", "--yellow-path", ".github/workflows/**")
        pr = make_pr(7, files=[".github/workflows/ci.yml", "tests/test_x.py"])
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message"):
            verdicts = release.plan(now=self.mon)
        self.assertEqual(verdicts["app"]["verdict"], "ship-all")
        self.assertEqual(pr["color"], "yellow")

    def test_plan_relays_live_ship_verdict(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "ship-all")
            self.assertEqual(verdicts["c2e"]["ship"], [101])
            mock_enqueue.assert_called_once()
            args, kwargs = mock_enqueue.call_args
            thread = args[0] if args else kwargs.get("thread")
            text = args[1] if len(args) > 1 else kwargs.get("text")
            kind = kwargs.get("kind")
            self.assertEqual(thread, "t-c2e-thread")
            self.assertEqual(kind, "release")
            self.assertTrue(text.startswith("Release manager (factory release plan"))
            self.assertIn("c2e", text)
            self.assertIn("#101", text)
            self.assertIn("Feature A", text)
            self.assertIn("Follow the release-manager skill for c2e.", text)

        state = release.release()
        today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")
        self.assertTrue(state["verdicts"][today_str]["c2e"]["relayed"])

    def _add_live(self, name, cuts=None):
        self.ok("release", "product", "add", name, "--repo", f"org/{name}", "--flow", "release-branch",
                "--project", "p", "--thread", f"t-{name}")
        extra = ["--cuts-per-day", str(cuts)] if cuts else []
        self.ok("release", "product", "set", name, "--mode", "live", *extra)

    def _journal(self, *events):
        state = release.release()
        state.setdefault("journal", []).extend(
            {"at": at, "product": prod, "event": ev, "prs": [], "sha": None, "note": ""} for at, prod, ev in events)
        release.save_release(state)

    def _plan(self, at, prs, later_cut=False, ci=True):
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=ci), \
             mock.patch("factory.release.production_failing", return_value=[]), \
             mock.patch("factory.relay.enqueue_message") as enqueue:
            verdicts = release.plan(now=at, later_cut=later_cut)
        relays = [c for c in enqueue.call_args_list if (c.kwargs.get("kind") or "") == "release"]
        return verdicts, relays

    def test_plan_second_cut_relays_once(self):
        self._add_live("app", cuts=2)
        noon = datetime(2026, 11, 2, 12, 0, tzinfo=self.tz)
        _, relays = self._plan(self.mon, [make_pr(1, "2026-11-01T01:00:00Z")])
        self.assertEqual(len(relays), 1)
        self._journal(("2026-11-02T06:40:00Z", "app", "started"), ("2026-11-02T08:00:00Z", "app", "shipped"))
        verdicts, relays = self._plan(noon, [make_pr(2, "2026-11-01T02:00:00Z")], later_cut=True)
        self.assertEqual(verdicts["app"]["ship"], [2])
        self.assertEqual(len(relays), 1)
        _, relays = self._plan(noon.replace(minute=1), [make_pr(2, "2026-11-01T02:00:00Z")], later_cut=True)
        self.assertEqual(relays, [])  # relayed, not cut yet: the noon verdict stands

    def test_plan_later_cut_waits_while_first_cut_is_open(self):
        self._add_live("app", cuts=2)
        self._plan(self.mon, [make_pr(1, "2026-11-01T01:00:00Z")])
        self._journal(("2026-11-02T06:40:00Z", "app", "started"))
        noon = datetime(2026, 11, 2, 12, 0, tzinfo=self.tz)
        verdicts, relays = self._plan(noon, [make_pr(2, "2026-11-01T02:00:00Z")], later_cut=True)
        self.assertEqual(relays, [])
        self.assertEqual(verdicts["app"]["ship"], [1])  # the morning verdict stands

    def test_plan_later_cut_skips_default_products(self):
        # A product left at one cut a day keeps its morning wait, even if CI turned green by noon.
        self._add_live("app")
        self._plan(self.mon, [make_pr(1, "2026-11-01T01:00:00Z")], ci=False)
        noon = datetime(2026, 11, 2, 12, 0, tzinfo=self.tz)
        verdicts, relays = self._plan(noon, [make_pr(1, "2026-11-01T01:00:00Z")], later_cut=True)
        self.assertNotIn("app", verdicts)
        self.assertEqual(relays, [])

    def test_plan_later_cut_waits_for_the_factory_release(self):
        self._add_live("app", cuts=2)
        self._journal(("2026-11-02T06:40:00Z", "app", "started"), ("2026-11-02T08:00:00Z", "app", "shipped"),
                      ("2026-11-02T10:00:00Z", "factory", "started"))
        noon = datetime(2026, 11, 2, 12, 0, tzinfo=self.tz)
        verdicts, relays = self._plan(noon, [make_pr(2, "2026-11-01T02:00:00Z")], later_cut=True)
        self.assertEqual(verdicts["app"]["reasons"], ["the factory's own release is still open"])
        self.assertEqual(relays, [])

    def test_plan_later_cut_waits_for_a_relayed_factory_release(self):
        # The factory's 11:00 plan was relayed but its release has not started yet.
        self._add_live("app", cuts=2)
        self._journal(("2026-11-02T06:40:00Z", "app", "started"), ("2026-11-02T08:00:00Z", "app", "shipped"))
        state = release.release()
        state.setdefault("verdicts", {}).setdefault("2026-11-02", {})["factory"] = {
            "verdict": "ship-all", "ship": [5], "relayed": True, "at": "2026-11-02T10:00:00Z"}
        release.save_release(state)
        noon = datetime(2026, 11, 2, 12, 0, tzinfo=self.tz)
        with mock.patch("factory.queue.queue") as queue:
            verdicts, relays = self._plan(noon, [make_pr(2, "2026-11-01T02:00:00Z")], later_cut=True)
        self.assertEqual(verdicts["app"]["reasons"], ["the factory's own release is still open"])
        self.assertEqual(relays, [])
        self.assertIsNone(queue.call_args.kwargs["dev_by_product"])  # a wait that read nothing keeps the queue

    def test_in_flight_sees_a_relayed_second_cut(self):
        day = datetime(2026, 11, 2).date()
        journal = [{"at": "2026-11-02T06:40:00Z", "product": "app", "event": "started"},
                   {"at": "2026-11-02T08:00:00Z", "product": "app", "event": "shipped"}]
        verdicts = {"2026-11-02": {"app": {"relayed": True, "ship": [2], "at": "2026-11-02T11:00:00Z"}}}
        self.assertTrue(release._has_release_in_flight(journal, day, verdicts=verdicts, product="app"))
        self.assertTrue(release._has_release_in_flight(journal, day, verdicts=verdicts))
        morning = {"2026-11-02": {"app": {"relayed": True, "ship": [1], "at": "2026-11-02T06:30:00Z"}}}
        self.assertFalse(release._has_release_in_flight(journal, day, verdicts=morning, product="app"))

    def test_plan_shadow_does_not_relay(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "ship-all")
            mock_enqueue.assert_not_called()

        state = release.release()
        today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")
        self.assertFalse(state["verdicts"][today_str]["c2e"]["relayed"])

    def test_plan_one_repo_fails_others_continue(self):
        self.ok(
            "release", "product", "add", "prod1",
            "--repo", "org/prod1",
            "--flow", "release-branch",
            "--project", "p1",
        )
        self.ok(
            "release", "product", "add", "prod2",
            "--repo", "org/prod2",
            "--flow", "release-branch",
            "--project", "p2",
        )
        def mock_unreleased(prod, **kw):
            if prod["repo"] == "org/prod1":
                raise FactoryError("GitHub rate limit exceeded")
            return ([make_pr(201, "2026-11-01T10:00:00Z", color="green")], "basesha", [])

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", side_effect=mock_unreleased), \
             mock.patch("factory.release.ci_green", return_value=True):
            verdicts = release.plan(now=self.mon)

        self.assertEqual(verdicts["prod1"]["verdict"], "wait")
        self.assertEqual(verdicts["prod1"]["ship"], [])
        self.assertEqual(verdicts["prod1"]["held"], [])
        self.assertEqual(verdicts["prod1"]["score"], "green")
        self.assertEqual(verdicts["prod1"]["reasons"], ["could not read: GitHub rate limit exceeded"])

        self.assertEqual(verdicts["prod2"]["verdict"], "ship-all")
        self.assertEqual(verdicts["prod2"]["ship"], [201])

    def test_plan_is_idempotent_per_day(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])) as mock_unreleased, \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts1 = release.plan(now=self.mon)
            self.assertEqual(mock_enqueue.call_count, 1)
            self.assertEqual(mock_unreleased.call_count, 1)

            # Second call on the same day must not recompute or resend
            verdicts2 = release.plan(now=self.mon + timedelta(hours=3))
            self.assertEqual(mock_enqueue.call_count, 1)
            self.assertEqual(mock_unreleased.call_count, 1)
            self.assertEqual(verdicts1["c2e"]["verdict"], verdicts2["c2e"]["verdict"])
            self.assertEqual(verdicts1["c2e"]["at"], verdicts2["c2e"]["at"])

        state = release.release()
        today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")
        self.assertEqual(state["verdicts"][today_str]["c2e"]["at"], verdicts1["c2e"]["at"])

    def test_queue_frozen_after_queue_relay(self):
        # When queue_relayed is set, the verdict is frozen for the day
        self.ok("release", "product", "add", "c2e", "--repo", "org/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green")
        today = {"merge": [], "agents": [{"repo_pr": "org/c2e#5", "number": 5, "title": "x", "job": "fix"}],
                 "pending_actions": [], "asks": [], "blocked": False, "mode": "live", "snapshot_at": None}
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.queue.today", return_value=today), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            first = release.plan(now=self.mon)
            self.assertEqual(first["c2e"]["verdict"], "wait")
            self.assertEqual(mock_enqueue.call_count, 1)  # the queue message
            self.assertTrue(first["c2e"].get("queue_relayed"))

        # Second call with new PRs: verdict is frozen because queue_relayed is set
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.queue.today", return_value=today), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue2:
            second = release.plan(now=self.mon + timedelta(hours=3))
            self.assertEqual(second["c2e"]["verdict"], "wait")
            self.assertEqual(second["c2e"]["at"], first["c2e"]["at"])
            mock_enqueue2.assert_not_called()

    def test_plan_passes_dev_by_product_to_queue(self):
        self.ok("release", "product", "add", "c2e", "--repo", "org/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")) as mock_queue, \
             mock.patch("factory.relay.enqueue_message"):
            release.plan(now=self.mon)
            _, kw = mock_queue.call_args
            self.assertEqual([p["number"] for p in kw["dev_by_product"]["c2e"]], [101])

    def test_factory_no_relay(self):
        self.ok("release", "product", "add", "fac", "--repo", "org/fac", "--flow", "factory",
                "--project", "fac-proj", "--thread", "t-fac")
        self.ok("release", "product", "set", "fac", "--mode", "live")
        res = release._queue_today_if_any("fac", now=self.mon)
        self.assertIsNone(res)

    def test_friday_no_relay(self):
        self.ok("release", "product", "add", "c2e", "--repo", "org/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        fri = self.mon + timedelta(days=4)  # Friday
        res = release._queue_today_if_any("c2e", now=fri)
        self.assertIsNone(res)

    def test_asks_only_day_relays(self):
        self.ok("release", "product", "add", "c2e", "--repo", "org/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        today = {"merge": [], "agents": [], "pending_actions": [],
                 "asks": [{"number": 50, "title": "stale PR", "classification": {"group": "you", "why": "broken"}}],
                 "asks_new": [{"number": 50, "title": "stale PR", "classification": {"group": "you", "why": "broken"}}],
                 "blocked": False, "mode": "live", "snapshot_at": None}
        with mock.patch("factory.config.get", side_effect=lambda k, default=None: "https://factory.example.com" if k == "site.url" else default), \
             mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.queue.today", return_value=today), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "wait")
            mock_enqueue.assert_called_once()
            args, kwargs = mock_enqueue.call_args
            text = args[1] if len(args) > 1 else kwargs.get("text")
            self.assertIn("Waiting on you:", text)
            self.assertIn("#50 stale PR", text)
            self.assertIn("(decide in Pipeline > Flow > Items > Other PRs: "
                          "https://factory.example.com/#/all/pipeline/flow/items/prs)", text)

        state = release.release()
        self.assertIn("org/c2e#50", state.get("queue_asked", {}).get("c2e", []))

    def test_asks_dedupe_across_days(self):
        self.ok("release", "product", "add", "c2e", "--repo", "org/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        data = release.release()
        data["queue_asked"] = {"c2e": ["org/c2e#50"]}
        data["queue"] = {
            "at": "2026-11-03T07:00:00Z",
            "products": {
                "c2e": {
                    "prs": [
                        {"number": 50, "title": "stale PR", "classification": {"group": "you"}}
                    ],
                    "train": {"days": [[], [], [], []]},
                }
            }
        }
        release.save_release(data)
        tue = self.mon + timedelta(days=1)
        res = queue.today("c2e", now=tue)
        self.assertEqual(len(res.get("asks", [])), 1)
        self.assertEqual(res.get("asks_new"), [])

        q_today = release._queue_today_if_any("c2e", now=tue)
        self.assertIsNone(q_today)

    def test_plan_relays_one_queue_message_on_non_ship_day(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        data = release.release()
        data["queue"] = {
            "at": "2026-11-02T07:00:00Z",
            "products": {
                "c2e": {
                    "prs": [
                        {
                            "number": 11,
                            "title": "broken build",
                            "classification": {"group": "fix", "does": "fix agent"},
                            "agent_today": True,
                        },
                        {
                            "number": 13,
                            "title": "stale pr",
                            "classification": {"group": "you", "why": "broken 60 days"},
                        },
                    ],
                    "train": {
                        "days": [
                            [{"number": 10, "title": "fix monday", "kind": "fix"}],
                            [], [], [],
                        ],
                        "blocked": False,
                    },
                }
            },
        }
        data["queue_actions"] = {
            "org/c2e#12": {"retarget": "2026-11-01T10:00:00Z"},
        }
        release.save_release(data)

        # Non-ship verdict (e.g. no unreleased PRs -> wait)
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "wait")
            mock_enqueue.assert_called_once()
            args, kwargs = mock_enqueue.call_args
            thread = args[0] if args else kwargs.get("thread")
            text = args[1] if len(args) > 1 else kwargs.get("text")
            self.assertEqual(thread, "t-c2e-thread")
            self.assertTrue(text.startswith("Release manager (factory release queue"))
            self.assertIn("Merges today:", text)
            self.assertIn("org/c2e#10 fix monday [fix]", text)
            self.assertIn("factory release queue-recheck", text)
            self.assertIn("queue-done", text)
            self.assertIn("Agent jobs:", text)
            self.assertIn("org/c2e#11 (fix): broken build", text)
            self.assertIn("Pending actions:", text)
            self.assertIn("org/c2e#12: retarget", text)
            self.assertIn("Waiting on you:", text)
            self.assertIn("#13 stale pr (broken 60 days)", text)

    def test_plan_appends_queue_section_on_ship_day(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        data = release.release()
        data["queue"] = {
            "at": "2026-11-02T07:00:00Z",
            "products": {
                "c2e": {
                    "prs": [],
                    "train": {
                        "days": [
                            [{"number": 20, "title": "queued fix", "kind": "fix"}],
                            [], [], [],
                        ],
                        "blocked": False,
                    },
                }
            },
        }
        release.save_release(data)

        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "ship-all")
            mock_enqueue.assert_called_once()
            args, kwargs = mock_enqueue.call_args
            text = args[1] if len(args) > 1 else kwargs.get("text")
            self.assertTrue(text.startswith("Release manager (factory release plan"))
            self.assertIn("Merge these only after the watch window ends.", text)
            self.assertIn("Merges today:", text)
            self.assertIn("org/c2e#20 queued fix [fix]", text)
            self.assertIn("factory release queue-recheck", text)
            self.assertIn("queue-done", text)

    def test_plan_shadow_relays_no_queue_message(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        # c2e defaults to shadow mode
        data = release.release()
        data["queue"] = {
            "products": {
                "c2e": {
                    "prs": [],
                    "train": {
                        "days": [[{"number": 20, "title": "fix", "kind": "fix"}]],
                    },
                }
            }
        }
        release.save_release(data)

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "wait")
            mock_enqueue.assert_not_called()

    def test_plan_message_asks_for_a_60_minute_watch_on_a_red_batch(self):
        verdict = {"verdict": "ship-all", "ship": [1, 2], "held": [], "reasons": []}
        green, red = make_pr(1, color="green"), make_pr(2, color="red")
        self.assertIn("\nWatch: 60 minutes\n", release.plan_message("c2e", verdict, [green, red]))
        self.assertNotIn("Watch:", release.plan_message("c2e", verdict, [green, make_pr(2, color="yellow")]))
        held = {**verdict, "ship": [1]}  # a held red does not count
        self.assertNotIn("Watch:", release.plan_message("c2e", held, [green, red]))
        yellows = [make_pr(n, color="yellow") for n in (1, 2, 3, 4)]  # 4 yellows score the release red
        four = {"verdict": "ship-all", "ship": [1, 2, 3, 4], "held": [], "reasons": [], "score": "red"}
        self.assertIn("\nWatch: 60 minutes\n", release.plan_message("acme", four, yellows))

    def test_plan_queue_error_does_not_change_verdict(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.queue.queue", side_effect=Exception("GitHub API down")), \
             mock.patch("factory.relay.enqueue_message"):
            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["verdict"], "ship-all")
            self.assertEqual(verdicts["c2e"]["ship"], [101])
            self.assertEqual(verdicts["c2e"]["queue_error"], "GitHub API down")

    def test_plan_queue_message_dedupe(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        data = release.release()
        data["queue"] = {
            "at": "2026-11-02T07:00:00Z",
            "products": {
                "c2e": {
                    "prs": [],
                    "train": {
                        "days": [[{"number": 10, "title": "fix mon", "kind": "fix"}]],
                    },
                }
            }
        }
        release.save_release(data)

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.queue.queue", return_value=({}, "")), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            verdicts1 = release.plan(now=self.mon)
            self.assertEqual(mock_enqueue.call_count, 1)

            # Second plan call on same day must not re-relay queue message
            verdicts2 = release.plan(now=self.mon + timedelta(hours=2))
            self.assertEqual(mock_enqueue.call_count, 1)

    def test_factory_waits_while_others_in_flight(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        self.ok(
            "release", "product", "add", "factory",
            "--repo", "org/factory",
            "--flow", "factory",
            "--project", "factory-proj",
        )
        # Without only, factory is skipped
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True):
            all_verdicts = release.plan(now=self.mon)
            self.assertIn("c2e", all_verdicts)
            self.assertNotIn("factory", all_verdicts)

        # Record started for c2e today
        release.record("c2e", "started", prs=[101], now=self.mon)

        # Plan for factory while c2e is in flight
        factory_verdict = release.plan(now=self.mon, only="factory")
        self.assertEqual(factory_verdict["factory"]["verdict"], "wait")
        self.assertEqual(factory_verdict["factory"]["reasons"], ["other releases still in flight"])

        # Now c2e finishes with shipped
        release.record("c2e", "shipped", prs=[101], sha="abc", now=self.mon + timedelta(minutes=20))
        pr_factory = make_pr(501, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.unreleased_prs", return_value=([pr_factory], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True):
            factory_verdict2 = release.plan(now=self.mon + timedelta(minutes=30), only="factory")
            self.assertEqual(factory_verdict2["factory"]["verdict"], "ship-all")
            self.assertEqual(factory_verdict2["factory"]["ship"], [501])

    def _waiting_setup(self):
        self.ok("release", "product", "add", "acme", "--repo", "org/acme", "--flow", "release-branch",
                "--project", "acme-proj", "--thread", "t-acme")
        self.ok("release", "product", "set", "acme", "--mode", "live")
        self.ok("release", "product", "add", "store", "--repo", "org/store", "--flow", "release-branch",
                "--project", "store-proj", "--thread", "t-store")

    def _plan_red_ci(self, prs, now=None):
        """Plan with a red CI; the waiting notices sent to the acme release thread."""
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=False), \
             mock.patch("factory.relay.enqueue_message") as enqueue:
            release.plan(now=now or self.mon, only="acme")
        return [c.args[1] for c in enqueue.call_args_list
                if c.args[0] == "t-acme" and "release waiting" in c.args[1]]

    def test_waiting_prs_notify_the_release_thread_once_a_day(self):
        self._waiting_setup()
        prs = [make_pr(42, "2026-10-27T10:00:00Z"), make_pr(43, "2026-10-26T10:00:00Z"),
               make_pr(44, "2026-10-26T10:00:00Z", labels=["no-release"])]
        [msg] = self._plan_red_ci(prs)
        self.assertTrue(msg.startswith("Release manager (factory release waiting, 2026-11-02):"), msg)
        self.assertIn("2 waiting PRs, the oldest since 2026-10-26 (5 working days). Why: CI is not green", msg)
        self.assertEqual(self._plan_red_ci(prs, self.mon + timedelta(hours=5)), [])
        self.assertEqual(len(self._plan_red_ci(prs, self.mon + timedelta(days=1))), 1)
        self.assertEqual(store.inbox()["items"], [])  # never the owner's inbox

    def test_no_notice_for_a_young_queue_or_a_paused_held_or_shadow_product(self):
        self._waiting_setup()
        old = [make_pr(42, "2026-10-27T10:00:00Z")]
        self.assertEqual(self._plan_red_ci([make_pr(1, "2026-10-28T10:00:00Z")]), [])  # 3 working days
        release.pause("acme")
        self.assertEqual(self._plan_red_ci(old), [])
        release.resume("acme")
        release.record("acme", "rolled-back", prs=[1], note="bad", now=self.mon)
        self.assertEqual(self._plan_red_ci(old), [])
        state = release.release()
        state["holds"] = {}
        state["products"]["acme"]["mode"] = "shadow"
        release.save_release(state)
        self.assertEqual(self._plan_red_ci(old, self.mon + timedelta(days=2)), [])

    def test_no_notice_for_a_wait_that_ends_by_itself(self):
        self._waiting_setup()
        old = [make_pr(42, "2026-10-27T10:00:00Z")]
        self.assertEqual(self._plan_red_ci(old, self.mon + timedelta(days=5)), [])  # Saturday: "weekend"
        self.assertEqual(len(self._plan_red_ci(old, self.mon + timedelta(days=7))), 1)  # Monday, CI red

    def test_a_failed_notice_does_not_stop_the_plan(self):
        self._waiting_setup()
        prs = [make_pr(42, "2026-10-27T10:00:00Z")]
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=False), \
             mock.patch("factory.relay.enqueue_message", side_effect=Exception("relay down")), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(release.plan(now=self.mon, only="acme")["acme"]["verdict"], "wait")
        self.assertIn("waiting notice for acme failed: relay down", err.getvalue())
        self.assertEqual(len(self._plan_red_ci(prs, self.mon + timedelta(hours=5))), 1)  # retried the same day

    def test_plan_closes_unanswered_ship_or_hold_items(self):
        self._waiting_setup()
        ids = [store.add_ask_item("acme-proj", "applied", title, "s", "c", [["wait", "w"]], "wait", "y",
                                  "release", "t-acme")["id"]
               for title in ("Ship or hold 2 waiting PRs on acme", "Ship or hold PR #3 on acme: waiting 4 days",
                             "Ship or hold 1 waiting PR on store", "Check acme production")]
        store.write("answers.json", {ids[2]: {"choice": "wait", "note": ""}})  # answered: left for its relay
        self._plan_red_ci([])
        self.assertEqual({i["id"] for i in store.inbox()["items"]}, {ids[2], ids[3]})

    def test_factory_stall_asks_urgent_once(self):
        self.ok(
            "release", "product", "add", "factory",
            "--repo", "acme/factory",
            "--flow", "factory",
            "--project", "fac-release-mgr",
            "--thread", "t-fac",
        )
        self.ok("release", "product", "set", "factory", "--mode", "live")
        prs = [make_pr(1, "2026-11-02T06:00:00Z", files=["a.py", "tests/test_a.py"]),
                make_pr(2, "2026-11-02T06:30:00Z", files=[".github/workflows/ci.yml"])]
        with mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue, \
             mock.patch("factory.store.add_ask_item") as mock_ask:
            out = release.plan(now=self.mon, only="factory")
            self.assertEqual(out["factory"]["verdict"], "wait")
            mock_ask.assert_called_once()
            _, kwargs = mock_ask.call_args
            self.assertEqual(kwargs.get("kind"), "urgent")
            self.assertEqual(kwargs.get("title"), "Release factory by hand: red PR #2 cannot ship alone")
            mock_enqueue.assert_not_called()
            release.plan(now=self.mon, only="factory")
            self.assertEqual(mock_ask.call_count, 1)

    def test_gate_hold_asks_urgent_once_and_does_not_relay(self):
        self.ok("release", "product", "add", "c2e", "--repo", "o/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        prs = [make_pr(1, "2026-11-08T06:00:00Z", files=["a.py", "tests/test_a.py"])]
        bad = {"ok": False, "checks": [{"name": "home", "ok": False, "detail": "status 502"}]}
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.release.check", return_value=bad), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue, \
             mock.patch("factory.store.add_ask_item") as mock_ask:
            out = release.plan(now=self.mon, only="c2e")
            self.assertEqual(out["c2e"]["verdict"], "wait")
            self.assertEqual(out["c2e"]["gate"], ["home"])
            mock_ask.assert_called_once()
            _, kwargs = mock_ask.call_args
            self.assertEqual(kwargs.get("kind"), "urgent")
            self.assertEqual(kwargs.get("title"), "Check c2e production: home failing, release held")
            mock_enqueue.assert_not_called()
            release.plan(now=self.mon, only="c2e")
            self.assertEqual(mock_ask.call_count, 1)

    def test_gate_hold_context_has_no_link_from_the_checked_server(self):
        self.ok("release", "product", "add", "c2e", "--repo", "o/c2e", "--flow", "pr",
                "--project", "c2e-proj", "--thread", "t-c2e")
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        prs = [make_pr(1, "2026-11-08T06:00:00Z", files=["a.py", "tests/test_a.py"])]
        bad = {"ok": False, "checks": [{"name": "home", "ok": False, "detail": "redirect 302 to https://evil.example/x"}]}
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=(prs, "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.release.check", return_value=bad), \
             mock.patch("factory.relay.enqueue_message"), \
             mock.patch("factory.store.add_ask_item") as mock_ask:
            release.plan(now=self.mon, only="c2e")
        context = str(mock_ask.call_args)
        self.assertIn("redirect 302 to [url]", context)
        self.assertNotIn("evil.example", context)

    def test_stale_pr_concurrent_run_does_not_double_ask(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        release.pause("c2e")
        pr_stale = make_pr(42, "2026-10-27T10:00:00Z", color="green", title="Old PR")

        orig_lock = store.lock

        @contextlib.contextmanager
        def mock_lock_preempt():
            with orig_lock():
                st = release.release()
                st.setdefault("stale_asked", {})["c2e#42"] = "2026-11-02"
                release.save_release(st)
                yield

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr_stale], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.store.lock", side_effect=mock_lock_preempt), \
             mock.patch("factory.store.add_ask_item") as mock_ask:
            release.plan(now=self.mon)
            mock_ask.assert_not_called()

    def test_enqueue_failure_does_not_double_send(self):
        self.ok(
            "release", "product", "add", "prodA",
            "--repo", "org/prodA",
            "--flow", "release-branch",
            "--project", "pA",
            "--thread", "t-a",
        )
        self.ok("release", "product", "set", "prodA", "--mode", "live")
        self.ok(
            "release", "product", "add", "prodB",
            "--repo", "org/prodB",
            "--flow", "release-branch",
            "--project", "pB",
            "--thread", "t-b",
        )
        self.ok("release", "product", "set", "prodB", "--mode", "live")

        prA = make_pr(101, "2026-11-01T10:00:00Z", color="green")
        prB = make_pr(201, "2026-11-01T10:00:00Z", color="green")

        def mock_unreleased(prod, **kw):
            if prod["repo"] == "org/prodA":
                return ([prA], "basesha", [])
            return ([prB], "basesha", [])

        enqueued_threads = []
        b_calls = 0

        def mock_enqueue(thread, msg, kind="message"):
            nonlocal b_calls
            if thread == "t-b":
                b_calls += 1
                if b_calls == 1:
                    raise RuntimeError("Slack API timeout")
            enqueued_threads.append(thread)

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", side_effect=mock_unreleased), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message", side_effect=mock_enqueue):
            # First run: A succeeds, B raises
            v1 = release.plan(now=self.mon)
            self.assertEqual(enqueued_threads, ["t-a"])
            self.assertTrue(v1["prodA"]["relayed"])
            self.assertFalse(v1["prodB"]["relayed"])
            self.assertEqual(v1["prodB"].get("relayError"), "Slack API timeout")

            state1 = release.release()
            today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")
            self.assertTrue(state1["verdicts"][today_str]["prodA"]["relayed"])
            self.assertFalse(state1["verdicts"][today_str]["prodB"]["relayed"])
            self.assertEqual(state1["verdicts"][today_str]["prodB"]["relayError"], "Slack API timeout")

            # Second run: A is already relayed so skipped, B retries and succeeds
            v2 = release.plan(now=self.mon)
            self.assertEqual(enqueued_threads, ["t-a", "t-b"])
            self.assertTrue(v2["prodA"]["relayed"])
            self.assertTrue(v2["prodB"]["relayed"])

            state2 = release.release()
            self.assertTrue(state2["verdicts"][today_str]["prodA"]["relayed"])
            self.assertTrue(state2["verdicts"][today_str]["prodB"]["relayed"])

            # Assert A was enqueued exactly once and B exactly once after the retry
            self.assertEqual(enqueued_threads.count("t-a"), 1)
            self.assertEqual(enqueued_threads.count("t-b"), 1)

    def test_plan_value_error_one_repo_others_continue(self):
        self.ok(
            "release", "product", "add", "prod1",
            "--repo", "org/prod1",
            "--flow", "release-branch",
            "--project", "p1",
        )
        self.ok(
            "release", "product", "add", "prod2",
            "--repo", "org/prod2",
            "--flow", "release-branch",
            "--project", "p2",
        )
        pr2 = make_pr(201, "2026-11-01T10:00:00Z", color="green")

        def mock_gh_json(cmd, endpoint, *args, **kwargs):
            if "org/prod1" in endpoint:
                raise ValueError("JSON decode error: line 1 column 1")
            return []

        def mock_unreleased(prod, **kw):
            if prod["repo"] == "org/prod1":
                return sources.gh_json("api", f"repos/{prod['repo']}/pulls")
            return ([pr2], "basesha", [])

        with mock.patch("factory.sources.gh_json", side_effect=mock_gh_json), \
             mock.patch("factory.release.unreleased_prs", side_effect=mock_unreleased), \
             mock.patch("factory.release.ci_green", return_value=True):
            verdicts = release.plan(now=self.mon)

        self.assertEqual(verdicts["prod1"]["verdict"], "wait")
        self.assertEqual(verdicts["prod1"]["ship"], [])
        self.assertEqual(verdicts["prod1"]["reasons"], ["could not read: JSON decode error: line 1 column 1"])
        self.assertEqual(verdicts["prod2"]["verdict"], "ship-all")
        self.assertEqual(verdicts["prod2"]["ship"], [201])

    def test_ci_green_reads_100_check_runs(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"conclusion": "success"}]},
            ]
            res = release.ci_green(prod)
            self.assertTrue(res)
            self.assertEqual(mock_gh.call_count, 2)
            check_runs_url = mock_gh.call_args_list[1][0][1]
            self.assertEqual(check_runs_url, "repos/org/repo/commits/main/check-runs?per_page=100&page=1")

    def test_ci_green_status_success_check_run_failure(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "success", "total_count": 1},
                {"check_runs": [{"conclusion": "failure"}]},
            ]
            res = release.ci_green(prod)
            self.assertFalse(res)

    def test_ci_green_ignores_dependabot_update_job(self):
        prod = {"repo": "org/repo", "base": "main"}
        dependabot_run = {"check_suite_id": 7, "event": "dynamic",
                          "path": "dynamic/dependabot/dependabot-updates"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # GitHub's own Dependabot job failing: skipped.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Unit tests", "conclusion": "success"},
                                {"name": "Dependabot", "conclusion": "failure", "check_suite": {"id": 7}}]},
                {"workflow_runs": [dependabot_run]},
            ]
            self.assertTrue(release.ci_green(prod))
            # Judged by branch name: the runs lookup uses the check run's commit sha.
            mock_gh.reset_mock()
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure",
                                 "check_suite": {"id": 7}, "head_sha": "abc123"}]},
                {"workflow_runs": [dependabot_run]},
            ]
            self.assertTrue(release.ci_green(prod))
            self.assertIn("head_sha=abc123", mock_gh.call_args_list[-1].args[1])
            # A user workflow job that only borrows the name: still blocks.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure", "check_suite": {"id": 8}}]},
                {"workflow_runs": [dependabot_run,
                                   {"check_suite_id": 8, "event": "push", "path": ".github/workflows/ci.yml"}]},
            ]
            self.assertFalse(release.ci_green(prod))
            # No suite id on either side: never treated as a match.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure"}]},
                {"workflow_runs": [{"event": "dynamic", "path": "dynamic/dependabot/dependabot-updates"}]},
            ]
            self.assertFalse(release.ci_green(prod))
            # A Dependabot job still running or cancelled: blocks, no extra call.
            for conclusion in (None, "cancelled", "timed_out"):
                mock_gh.side_effect = [
                    {"state": "pending", "total_count": 0},
                    {"check_runs": [{"name": "Dependabot", "conclusion": conclusion, "check_suite": {"id": 7}}]},
                ]
                self.assertFalse(release.ci_green(prod))
            # The runs lookup fails: the check stays red.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure", "check_suite": {"id": 7}}]},
                None,
            ]
            self.assertFalse(release.ci_green(prod))
            # The Dependabot run is on the second page of runs: found.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure", "check_suite": {"id": 7}}]},
                {"workflow_runs": [{"check_suite_id": 100 + i, "event": "push", "path": "ci.yml"} for i in range(100)]},
                {"workflow_runs": [dependabot_run]},
            ]
            self.assertTrue(release.ci_green(prod))
            # A Dependabot failure next to another failing check: blocks, no extra call.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Dependabot", "conclusion": "failure", "check_suite": {"id": 7}},
                                {"name": "Unit tests", "conclusion": "failure"}]},
            ]
            self.assertFalse(release.ci_green(prod))
            # Real CI red next to a green Dependabot job: blocks, no extra call.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Unit tests", "conclusion": "failure"},
                                {"name": "Dependabot", "conclusion": "success"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_superseded_cancelled_then_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # (a) A cancelled run then a later success of the same name: green.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "Unit tests", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
                    {"name": "Unit tests", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertTrue(release.ci_green(prod))

    def test_ci_green_newest_failure_after_older_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # (b) The newest run failed after an older success: red.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "Unit tests", "conclusion": "success", "id": 1, "check_suite": {"id": 10}},
                    {"name": "Unit tests", "conclusion": "failure", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_newest_cancelled_after_older_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A cancelled newest run is green only because an earlier attempt
            # of the same name succeeded.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "Unit tests", "conclusion": "success", "id": 1, "check_suite": {"id": 10}},
                    {"name": "Unit tests", "conclusion": "cancelled", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertTrue(release.ci_green(prod))

    def test_ci_green_same_job_name_in_two_workflows(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A green job in one workflow must not hide a red job of the same name in another.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "test", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "test", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/a.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/b.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_failed_attempt_then_cancelled_after_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # The newest attempt that ran to the end failed; a later cancel and an older success do not hide it.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "success", "id": 1, "check_suite": {"id": 10}}, {"name": "e2e", "conclusion": "failure", "id": 2, "check_suite": {"id": 11}}, {"name": "e2e", "conclusion": "cancelled", "id": 3, "check_suite": {"id": 12}}]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 12, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_attempts_listed_out_of_order(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # The API order is not the attempt order: the highest id decides.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "failure", "id": 2, "check_suite": {"id": 11}}, {"name": "e2e", "conclusion": "success", "id": 1, "check_suite": {"id": 10}}]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_all_attempts_cancelled(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Every attempt was cancelled: nothing verified the commit.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}}, {"name": "e2e", "conclusion": "cancelled", "id": 2, "check_suite": {"id": 11}}]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_newest_attempt_in_progress(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A newer attempt is still running: not green yet.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "success", "id": 1, "check_suite": {"id": 10}}, {"name": "e2e", "conclusion": None, "id": 2, "check_suite": {"id": 11}}]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}, {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_dispatch_success_does_not_replace_push_failure(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A manual dispatch may do other work than the push run (inputs): it never replaces it.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "deploy", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "deploy", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "workflow_dispatch"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_cancelled_trigger_alone_stays_red(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A cancelled scheduled run counts as passed only through a pass of the same job elsewhere.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 2, "check_suite": {"id": 11}},
                    {"name": "other", "conclusion": "success", "id": 3, "check_suite": {"id": 12}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/e2e.yml", "event": "schedule"},
                                   {"check_suite_id": 11, "path": ".github/workflows/e2e.yml", "event": "schedule"},
                                   {"check_suite_id": 12, "path": ".github/workflows/e2e.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_cancelled_trigger_does_not_lean_on_a_failed_one(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # All scheduled attempts were cancelled and the push run failed: nothing passed.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 2, "check_suite": {"id": 11}},
                    {"name": "e2e", "conclusion": "failure", "id": 3, "check_suite": {"id": 12}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/e2e.yml", "event": "schedule"},
                                   {"check_suite_id": 11, "path": ".github/workflows/e2e.yml", "event": "schedule"},
                                   {"check_suite_id": 12, "path": ".github/workflows/e2e.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def _ci_green_two_groups(self, lender_conclusion, lender_path, lender_event):
        # A push run of e2e was cancelled; one more run of a job named e2e may vouch for it.
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": lender_conclusion, "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/e2e.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": lender_path, "event": lender_event}]},
            ]
            return release.ci_green(prod)

    def test_ci_green_cancelled_push_cleared_by_scheduled_success(self):
        self.assertTrue(self._ci_green_two_groups("success", ".github/workflows/e2e.yml", "schedule"))

    def test_ci_green_skipped_or_neutral_never_vouches(self):
        # A job skipped by its if: under another trigger ran nothing on the commit.
        for conclusion in ("skipped", "neutral"):
            with self.subTest(conclusion=conclusion):
                self.assertFalse(self._ci_green_two_groups(conclusion, ".github/workflows/e2e.yml", "schedule"))

    def test_ci_green_only_automatic_triggers_vouch(self):
        # A dispatch may run with other inputs (another migration), a pull_request run tests a merge ref.
        for event in ("workflow_dispatch", "repository_dispatch", "pull_request", "pull_request_target", None):
            with self.subTest(event=event):
                self.assertFalse(self._ci_green_two_groups("success", ".github/workflows/e2e.yml", event))
        for event in ("schedule", "workflow_run"):
            with self.subTest(event=event):
                self.assertTrue(self._ci_green_two_groups("success", ".github/workflows/e2e.yml", event))

    def test_ci_green_other_workflow_file_never_vouches(self):
        self.assertFalse(self._ci_green_two_groups("success", ".github/workflows/other.yml", "schedule"))

    def test_ci_green_failed_trigger_never_vouches(self):
        self.assertFalse(self._ci_green_two_groups("failure", ".github/workflows/e2e.yml", "schedule"))

    def test_ci_green_half_failed_trigger_never_vouches(self):
        # The scheduled run has two e2e jobs, one failed: it holds a success but did not pass.
        runs = [
            {"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
            {"name": "e2e", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
            {"name": "e2e", "conclusion": "failure", "id": 3, "check_suite": {"id": 11}},
        ]
        suite_key = {10: (".github/workflows/e2e.yml", "push"), 11: (".github/workflows/e2e.yml", "schedule")}
        self.assertEqual(sorted(r["id"] for r in release._red_check_runs(runs, suite_key)), [1, 3])

    def test_ci_green_cancelled_run_of_unknown_workflow_stays_red(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Suite 10 has no known workflow run, so nothing can vouch for its cancelled job.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "cancelled", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 3},
                    {"name": "e2e", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 11, "path": ".github/workflows/e2e.yml", "event": "schedule"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_attempt_with_failure_and_cancel_still_decides(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # The newer run failed one job of the name and cancelled the other: it ran, so it decides.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "x", "conclusion": "success", "id": 1, "check_suite": {"id": 10}},
                    {"name": "x", "conclusion": "failure", "id": 2, "check_suite": {"id": 11}},
                    {"name": "x", "conclusion": "cancelled", "id": 3, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_lone_skipped_job_stays_green(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Grouping runs for one job; another job skipped by its if: in a single attempt is fine.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "x", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "x", "conclusion": "success", "id": 2, "check_suite": {"id": 11}},
                    {"name": "deploy", "conclusion": "skipped", "id": 3, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertTrue(release.ci_green(prod))

    def test_ci_green_attempts_ordered_by_first_check_run(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # The newer run started later; a late job of the older run does not make the older run newer.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "x", "conclusion": "success", "id": 1, "check_suite": {"id": 10}},
                    {"name": "x", "conclusion": "success", "id": 5, "check_suite": {"id": 10}},
                    {"name": "x", "conclusion": "failure", "id": 3, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_newer_skipped_attempt_does_not_replace_failure(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A later run that skipped the job (dispatch inputs, an if:) proves nothing ran.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": "skipped", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "workflow_dispatch"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_skipped_then_cancelled_stays_red(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Only a skipped attempt finished: nothing verified the job.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "skipped", "id": 1, "check_suite": {"id": 10}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 2, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_cancelled_chained_and_scheduled_runs_then_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A chained run and a scheduled run of the same file were cancelled; a later chained
            # run passed. The newest finished attempt decides, whatever started it.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "e2e", "conclusion": "success", "id": 30, "check_suite": {"id": 12}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 20, "check_suite": {"id": 11}},
                    {"name": "e2e", "conclusion": "cancelled", "id": 10, "check_suite": {"id": 10}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/e2e.yml", "event": "workflow_run"},
                                   {"check_suite_id": 11, "path": ".github/workflows/e2e.yml", "event": "schedule"},
                                   {"check_suite_id": 12, "path": ".github/workflows/e2e.yml", "event": "workflow_run"}]},
            ]
            self.assertTrue(release.ci_green(prod))

    def test_ci_green_other_job_in_same_run_is_not_an_attempt(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # lint failed in both runs; a newer run where only test ran never stands in for it.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "lint", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "lint", "conclusion": "failure", "id": 2, "check_suite": {"id": 11}},
                    {"name": "test", "conclusion": "success", "id": 3, "check_suite": {"id": 12}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 12, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_unknown_workflow_keeps_suites_apart(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # With no workflow run to map the suites, each suite is its own job.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}}, {"name": "e2e", "conclusion": "success", "id": 2, "check_suite": {"id": 11}}]},
                {"workflow_runs": []},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_check_runs_without_suite_stay_apart(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Check runs with no suite are never grouped together.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "e2e", "conclusion": "failure", "id": 1}, {"name": "e2e", "conclusion": "success", "id": 2}]},
                {"workflow_runs": []},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_two_jobs_same_name_in_one_run(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # Two jobs of one workflow run share a name: they are not attempts of each other.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "test", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "test", "conclusion": "success", "id": 2, "check_suite": {"id": 10}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_newer_run_supersedes_both_same_name_jobs(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # A newer run of the workflow where both same-name jobs pass replaces the older run.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [
                    {"name": "test", "conclusion": "failure", "id": 1, "check_suite": {"id": 10}},
                    {"name": "test", "conclusion": "success", "id": 2, "check_suite": {"id": 10}},
                    {"name": "test", "conclusion": "success", "id": 3, "check_suite": {"id": 11}},
                    {"name": "test", "conclusion": "success", "id": 4, "check_suite": {"id": 11}},
                ]},
                {"workflow_runs": [{"check_suite_id": 10, "path": ".github/workflows/ci.yml", "event": "push"},
                                   {"check_suite_id": 11, "path": ".github/workflows/ci.yml", "event": "push"}]},
            ]
            self.assertTrue(release.ci_green(prod))

    def test_ci_green_cancelled_without_success(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # (c) Only a cancelled run and no success: red.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Unit tests", "conclusion": "cancelled", "id": 1}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_in_progress_newest(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            # (d) The newest run is still in progress (null conclusion): red.
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": [{"name": "Unit tests", "conclusion": None, "id": 1}]},
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_no_statuses_no_check_runs(self):
        prod = {"repo": "org/repo", "base": "main"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "pending", "total_count": 0},
                {"check_runs": []},
            ]
            res = release.ci_green(prod)
            self.assertTrue(res)

    def test_ci_green_judges_base_sha_paginates_and_accepts_neutral(self):
        prod = {"repo": "org/repo", "base": "develop"}
        calls = []
        def fake_gh(cmd, path):
            calls.append(path)
            if path == "repos/org/repo/commits/mysha123/status":
                return {"state": "success"}
            if path == "repos/org/repo/commits/mysha123/check-runs?per_page=100&page=1":
                return {"check_runs": [{"conclusion": "success"}] * 50 + [{"conclusion": "neutral"}] * 50}
            if path == "repos/org/repo/commits/mysha123/check-runs?per_page=100&page=2":
                return {"check_runs": [{"conclusion": "skipped"}] * 20}
            raise AssertionError(f"unexpected path: {path}")
        with mock.patch("factory.sources.gh_json", side_effect=fake_gh):
            self.assertTrue(release.ci_green(prod, "mysha123"))
        self.assertEqual(calls, [
            "repos/org/repo/commits/mysha123/status",
            "repos/org/repo/commits/mysha123/check-runs?per_page=100&page=1",
            "repos/org/repo/commits/mysha123/check-runs?per_page=100&page=2",
        ])

    def test_ci_green_with_ci_workflow_success_even_if_other_workflows_fail(self):
        prod = {"repo": "org/repo", "base": "main", "ci_workflow": "CI"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "success", "total_count": 1},
                {
                    "workflow_runs": [
                        {"name": "deploy-sync", "status": "completed", "conclusion": "failure", "id": 20},
                        {"name": "CI", "status": "completed", "conclusion": "success", "id": 10},
                    ]
                },
            ]
            self.assertTrue(release.ci_green(prod))
            self.assertEqual(mock_gh.call_args_list[1][0][1], "repos/org/repo/actions/runs?head_sha=main")

    def test_ci_green_with_ci_workflow_failure(self):
        prod = {"repo": "org/repo", "base": "develop", "ci_workflow": "CI"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "success", "total_count": 0},
                {
                    "workflow_runs": [
                        {"name": "CI", "status": "completed", "conclusion": "failure", "id": 10},
                    ]
                },
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_with_ci_workflow_in_progress(self):
        prod = {"repo": "org/repo", "base": "develop", "ci_workflow": "CI"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "success", "total_count": 0},
                {
                    "workflow_runs": [
                        {"name": "CI", "status": "in_progress", "conclusion": None, "id": 10},
                    ]
                },
            ]
            self.assertFalse(release.ci_green(prod))

    def test_ci_green_with_ci_workflow_missing(self):
        prod = {"repo": "org/repo", "base": "develop", "ci_workflow": "CI"}
        with mock.patch("factory.sources.gh_json") as mock_gh:
            mock_gh.side_effect = [
                {"state": "success", "total_count": 0},
                {
                    "workflow_runs": [
                        {"name": "other-workflow", "status": "completed", "conclusion": "success", "id": 10},
                    ]
                },
            ]
            self.assertFalse(release.ci_green(prod))

    def test_product_add_and_set_ci_workflow(self):
        self.ok(
            "release", "product", "add", "customprod",
            "--repo", "org/customprod",
            "--flow", "pr",
            "--project", "customproj",
            "--ci-workflow", "CI",
        )
        state = release.release()
        prod = state["products"]["customprod"]
        self.assertEqual(prod.get("ci_workflow"), "CI")

        self.ok(
            "release", "product", "set", "customprod",
            "--ci-workflow", "Build check",
        )
        state = release.release()
        prod = state["products"]["customprod"]
        self.assertEqual(prod.get("ci_workflow"), "Build check")

        self.ok(
            "release", "product", "set", "customprod",
            "--ci-workflow", "",
        )
        state = release.release()
        prod = state["products"]["customprod"]
        self.assertNotIn("ci_workflow", prod)

    def test_cli_release_plan_dry_run_and_json(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        pr = make_pr(101, "2026-11-01T10:00:00Z", color="green")
        tuesday = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)  # the verdict depends on the weekday
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.release._now_utc", return_value=tuesday), \
             mock.patch("factory.relay.enqueue_message") as mock_enqueue:
            # dry run JSON
            code, out, err = run("release", "plan", "--dry-run")
            self.assertEqual(code, 0, err)
            self.assertIn("c2e", out)
            self.assertEqual(out["c2e"]["verdict"], "ship-all")
            mock_enqueue.assert_not_called()

            # dry run text
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cli.main(["release", "plan", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertIn("c2e: ship-all (1 PR, all green)", stdout.getvalue())

        # release.json should not have verdicts recorded from dry-run
        state = release.release()
        self.assertEqual(state.get("verdicts"), {})

    def test_shipped_prs_are_not_listed_again(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        # Previous shipped event for c2e including PR 101
        prev_date = self.mon - timedelta(days=5)
        release.record("c2e", "shipped", prs=[101], sha="s1", now=prev_date)

        pr101 = make_pr(101, "2026-10-25T10:00:00Z", color="green", title="Feature Old")
        pr102 = make_pr(102, "2026-11-01T10:00:00Z", color="green", title="Feature New")

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr101, pr102], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True):
            verdicts = release.plan(now=self.mon)

        c2e_verdict = verdicts["c2e"]
        self.assertEqual(c2e_verdict["verdict"], "ship-all")
        self.assertEqual(c2e_verdict["ship"], [102])
        self.assertNotIn(101, c2e_verdict["ship"])
        self.assertEqual(c2e_verdict["held"], [])

    def test_shipped_prs_excluded_after_600_journal_events(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        prev_date = self.mon - timedelta(days=5)
        release.record("c2e", "shipped", prs=[101], sha="s1", now=prev_date)

        # Record 600 journal events to exceed journal size (500)
        for i in range(600):
            release.record("c2e", "held", note=f"held {i}")

        pr101 = make_pr(101, "2026-10-25T10:00:00Z", color="green", title="Feature Old")
        pr102 = make_pr(102, "2026-11-01T10:00:00Z", color="green", title="Feature New")

        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr101, pr102], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True):
            verdicts = release.plan(now=self.mon)

        c2e_verdict = verdicts["c2e"]
        self.assertEqual(c2e_verdict["verdict"], "ship-all")
        self.assertEqual(c2e_verdict["ship"], [102])
        self.assertNotIn(101, c2e_verdict["ship"])
        self.assertEqual(c2e_verdict["held"], [])

    def test_base_sha_exposed_and_stored_in_verdict(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        with mock.patch("factory.sources.gh_json") as mock_gh:
            def fake_gh(cmd, path):
                if path == "repos/org/c2e/commits/develop":
                    return {"sha": "c2_head_sha"}
                if path == "repos/org/c2e/compare/main...c2_head_sha":
                    return {
                        "commits": [
                            {"sha": "c1", "parents": [{}, {}]},
                            {"sha": "c2_head_sha", "parents": [{}]},
                        ]
                    }
                if "commits/c1/pulls" in path:
                    return []
                if "commits/c2_head_sha/pulls" in path:
                    return [{"number": 101, "merged_at": "2026-11-01T10:00:00Z", "base": {"ref": "develop"}}]
                if path == "repos/org/c2e/pulls/101":
                    return {"number": 101, "title": "Feat", "merged_at": "2026-11-01T10:00:00Z", "changed_files": 0}
                if "pulls/101/files" in path:
                    return []
                if "status" in path:
                    return {"total_count": 0}
                if "check-runs" in path:
                    return {"check_runs": []}
                return {}
            mock_gh.side_effect = fake_gh

            prs, base_sha, unmapped = release.unreleased_prs({"repo": "org/c2e", "base": "develop", "head": "main"})
            self.assertEqual(base_sha, "c2_head_sha")

            verdicts = release.plan(now=self.mon)
            self.assertEqual(verdicts["c2e"]["baseSha"], "c2_head_sha")

            msg = release.plan_message("c2e", verdicts["c2e"], prs)
            self.assertIn("Cut from: c2_head_sha", msg)

    def test_plan_passes_newest_green_sha_through(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.newest_green_sha", return_value=("green_sha_777", "green_sha_777")) as mock_newest, \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "green_sha_777", [])) as mock_unreleased, \
             mock.patch("factory.release.ci_green", return_value=True) as mock_ci:
            verdicts = release.plan(now=self.mon)
        mock_newest.assert_called_once()
        mock_unreleased.assert_called_once_with(mock.ANY, base_sha="green_sha_777")
        mock_ci.assert_not_called()
        self.assertEqual(verdicts["app"]["verdict"], "ship-all")
        self.assertNotIn("CI is not green", verdicts["app"]["reasons"])
        self.assertEqual(verdicts["app"]["baseSha"], "green_sha_777")

    def test_plan_cut_at_green_behind_red_tip(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.newest_green_sha", return_value=("green1234567", "redtip9876543")), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "green1234567", [])) as mock_unreleased, \
             mock.patch("factory.release.ci_green") as mock_ci, \
             mock.patch("factory.queue.queue", return_value=({}, "")) as mock_queue:
            verdicts = release.plan(now=self.mon)
        mock_unreleased.assert_called_once_with(mock.ANY, base_sha="green1234567")
        mock_ci.assert_not_called()
        mock_queue.assert_called_once_with(product="app", now=self.mon, dev_by_product=None)
        v = verdicts["app"]
        self.assertNotIn("CI is not green", v["reasons"])
        self.assertEqual(v["verdict"], "ship-all")
        self.assertEqual(v["baseSha"], "green1234567")
        self.assertTrue(any("not green; cut from" in r for r in v["reasons"]))
        self.assertIn("develop tip redtip9 not green; cut from green12", v["reasons"])

    def test_plan_cut_at_green_with_no_prs_falls_back_to_tip(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        def fake_unreleased(cfg, **kw):
            if kw.get("base_sha") == "green1234567":
                return ([], "green1234567", [])
            return ([pr], "redtip9876543", [])
        with mock.patch("factory.release.newest_green_sha", return_value=("green1234567", "redtip9876543")), \
             mock.patch("factory.release.unreleased_prs", side_effect=fake_unreleased) as mock_unreleased, \
             mock.patch("factory.release.ci_green", return_value=False) as mock_ci:
            verdicts = release.plan(now=self.mon)
        self.assertEqual(mock_unreleased.call_count, 2)
        mock_ci.assert_not_called()  # the walk already judged the tip: not green
        v = verdicts["app"]
        self.assertEqual(v["verdict"], "wait")
        self.assertIn("CI is not green", v["reasons"])
        self.assertEqual(v["baseSha"], "redtip9876543")

    def test_plan_cut_with_only_shipped_prs_falls_back_to_tip(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        data = release.release()
        data.setdefault("shipped_prs", {})["app"] = [5]
        release.save_release(data)
        shipped = make_pr(5, "2026-11-01T09:00:00Z", color="green")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        def fake_unreleased(cfg, **kw):
            if kw.get("base_sha") == "green1234567":
                return ([shipped], "green1234567", [])
            return ([shipped, pr], "redtip9876543", [])
        with mock.patch("factory.release.newest_green_sha", return_value=("green1234567", "redtip9876543")), \
             mock.patch("factory.release.unreleased_prs", side_effect=fake_unreleased), \
             mock.patch("factory.release.ci_green", return_value=False):
            v = release.plan(now=self.mon)["app"]
        self.assertEqual(v["verdict"], "wait")
        self.assertIn("CI is not green", v["reasons"])
        self.assertEqual(v["baseSha"], "redtip9876543")

    def test_plan_cut_with_only_no_release_prs_falls_back_to_tip(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        parked = make_pr(5, "2026-11-01T09:00:00Z", color="green", labels=["no-release"])
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        def fake_unreleased(cfg, **kw):
            if kw.get("base_sha") == "green1234567":
                return ([parked], "green1234567", [])
            return ([parked, pr], "redtip9876543", [])
        with mock.patch("factory.release.newest_green_sha", return_value=("green1234567", "redtip9876543")), \
             mock.patch("factory.release.unreleased_prs", side_effect=fake_unreleased), \
             mock.patch("factory.release.ci_green", return_value=False):
            v = release.plan(now=self.mon)["app"]
        self.assertIn("CI is not green", v["reasons"])
        self.assertEqual(v["baseSha"], "redtip9876543")

    def test_plan_waits_when_no_ci_ran_on_the_tip(self):
        # no green commit found and the tip is a docs-only commit with no CI: it must not count as green
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        def fake_gh(cmd, path):
            if path.endswith("/status"):
                return {"total_count": 0}
            if "/check-runs" in path:
                return {"check_runs": []}
            raise AssertionError(f"unexpected path: {path}")
        with mock.patch("factory.release.newest_green_sha", return_value=(None, "docstip1234567")), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "docstip1234567", [])), \
             mock.patch.object(sources, "gh_json", side_effect=fake_gh):
            v = release.plan(now=self.mon)["app"]
        self.assertEqual(v["verdict"], "wait")
        self.assertIn("CI is not green", v["reasons"])

    def test_plan_fallback_does_not_rejudge_a_tip_the_walk_rejected(self):
        # B shipped yesterday; C (red) and D (docs-only, path filter passes) since: the walk returns B,
        # everything at B is shipped, and the tip D must not pass on its own
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p")
        data = release.release()
        data.setdefault("shipped_prs", {})["app"] = [5]
        release.save_release(data)
        shipped, red = make_pr(5, "2026-11-01T09:00:00Z"), make_pr(7, "2026-11-01T10:00:00Z")
        def fake_unreleased(cfg, **kw):
            return ([shipped], "B", []) if kw.get("base_sha") == "B" else ([shipped, red], "D", [])
        with mock.patch("factory.release.newest_green_sha", return_value=("B", "D")), \
             mock.patch("factory.release.unreleased_prs", side_effect=fake_unreleased), \
             mock.patch("factory.release.ci_green", return_value=True):
            v = release.plan(now=self.mon)["app"]
        self.assertEqual(v["verdict"], "wait")
        self.assertIn("CI is not green", v["reasons"])

    def test_plan_factory_flow_never_calls_newest_green_sha(self):
        self.ok("release", "product", "add", "myfactory", "--repo", "acme/factory", "--flow", "factory", "--project", "p")
        pr = make_pr(7, "2026-11-01T10:00:00Z", color="green")
        with mock.patch("factory.release.newest_green_sha", side_effect=AssertionError("must not call newest_green_sha")), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr], "main_sha", [])), \
             mock.patch("factory.release.ci_green", return_value=True) as mock_ci:
            verdicts = release.plan(now=self.mon)
        self.assertEqual(verdicts["myfactory"]["verdict"], "ship-all")
        self.assertEqual(verdicts["myfactory"]["baseSha"], "main_sha")
        mock_ci.assert_called_once_with(mock.ANY, "main_sha", require_checks=False)  # the factory keeps its old rule

    def test_plan_relay_claims_stored_verdict(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
            "--thread", "t-c2e-thread",
        )
        self.ok("release", "product", "set", "c2e", "--mode", "live")
        pr101 = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")
        pr102 = make_pr(102, "2026-11-01T10:00:00Z", color="red", title="Feature B")

        today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")
        enqueued_msgs = []

        orig_lock = store.lock
        b_overwrote = False

        @contextlib.contextmanager
        def mock_lock_overwrite():
            nonlocal b_overwrote
            with orig_lock():
                st = release.release()
                if not b_overwrote and st.get("verdicts", {}).get(today_str, {}).get("c2e"):
                    # B overwrites A's verdict before A claims relay
                    st["verdicts"][today_str]["c2e"] = {
                        "verdict": "solo-red",
                        "ship": [102],
                        "held": [{"number": 101, "reason": "solo-red day"}],
                        "reasons": ["solo red: #102"],
                        "score": "red",
                        "at": "2026-11-02T07:30:00Z",
                        "relayed": False,
                    }
                    release.save_release(st)
                    b_overwrote = True
                yield

        def mock_enqueue(thread, msg, kind="release"):
            enqueued_msgs.append(msg)

        # A computed a green verdict for pr101
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr101], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.store.lock", side_effect=mock_lock_overwrite), \
             mock.patch("factory.relay.enqueue_message", side_effect=mock_enqueue):
            release.plan(now=self.mon)

        self.assertEqual(len(enqueued_msgs), 1)
        self.assertIn("Verdict: solo-red", enqueued_msgs[0])
        self.assertIn("#102", enqueued_msgs[0])

    def test_plan_handles_bad_protos_json_and_plan_message_error(self):
        self.ok(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "app-proj",
            "--thread", "t-app-thread",
        )
        self.ok("release", "product", "set", "app", "--mode", "live")
        pr101 = make_pr(101, "2026-11-01T10:00:00Z", color="green", title="Feature A")

        # Corrupt protos.json (valid JSON, wrong shape -> store.protos() raises FactoryError)
        store.write(store.PROTOS_REL, {"bad": "shape"})

        verdict = {"verdict": "ship-all", "ship": [101], "held": [], "at": "2026-11-02T07:00:00Z"}
        msg = release.plan_message("app", verdict, [pr101])
        self.assertIn("Manual checks:\n  - could not read prototypes:", msg)
        self.assertEqual(msg.count("Manual checks:"), 1)

        enqueued_msgs = []
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr101], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.relay.enqueue_message", side_effect=lambda t, m, kind="release": enqueued_msgs.append(m)):
            verdicts = release.plan(now=self.mon)

        self.assertEqual(len(enqueued_msgs), 1)
        self.assertIn("Manual checks:\n  - could not read prototypes:", enqueued_msgs[0])
        self.assertTrue(verdicts["app"]["relayed"])

        # If plan_message raises unexpectedly on a new day, relayed is rolled back to False
        next_day = self.mon + timedelta(days=1)
        with mock.patch("factory.release.newest_green_sha", return_value=(None, None)), \
             mock.patch("factory.release.unreleased_prs", return_value=([pr101], "basesha", [])), \
             mock.patch("factory.release.ci_green", return_value=True), \
             mock.patch("factory.release.plan_message", side_effect=RuntimeError("boom")):
            verdicts2 = release.plan(now=next_day)

        self.assertFalse(verdicts2["app"]["relayed"])
        self.assertEqual(verdicts2["app"]["relayError"], "boom")

    def test_has_release_in_flight_relayed_verdict(self):
        self.ok(
            "release", "product", "add", "c2e",
            "--repo", "org/c2e",
            "--flow", "release-branch",
            "--project", "c2e-proj",
        )
        self.ok(
            "release", "product", "add", "factory",
            "--repo", "acme/factory",
            "--flow", "factory",
            "--project", "fac-release-mgr",
        )
        today_date = self.mon.astimezone(self.tz).date()
        today_str = self.mon.astimezone(self.tz).strftime("%Y-%m-%d")

        verdicts = {
            today_str: {
                "c2e": {
                    "verdict": "ship-all",
                    "ship": [101],
                    "held": [],
                    "relayed": True,
                }
            }
        }
        # In-flight with relayed verdict and no terminal event
        self.assertTrue(release._has_release_in_flight([], today_date, verdicts=verdicts))

        # When c2e has a terminal shipped event today, it is no longer in flight
        shipped_entry = {
            "at": self.mon.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "product": "c2e",
            "event": "shipped",
            "prs": [101],
        }
        self.assertFalse(release._has_release_in_flight([shipped_entry], today_date, verdicts=verdicts))


class CheckHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health-ok":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"OK")
        elif self.path == "/health-500":
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Internal Server Error")
        elif self.path == "/health-302":
            self.send_response(302)
            self.send_header("Location", "https://auth.example.com/login")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

        self.server = http.server.HTTPServer(("127.0.0.1", 0), CheckHandler)
        self.server_port = self.server.server_port
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server_thread.join)
        self.addCleanup(self.server.shutdown)

        code, _, err = run(
            "release", "product", "add", "c2e",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "c2e",
        )
        self.assertEqual(code, 0, err)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def test_http_200_ok(self):
        url = f"http://127.0.0.1:{self.server_port}/health-ok"
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", url,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["checks"]), 1)
        c = res["checks"][0]
        self.assertEqual(c["name"], "ping")
        self.assertEqual(c["kind"], "http")
        self.assertTrue(c["ok"])
        self.assertEqual(c["value"], 200)
        self.assertIsNone(c["baseline"])
        self.assertEqual(c["detail"], "")

        code, obj, err = run("release", "check", "c2e")
        self.assertEqual(code, 0, err)
        self.assertTrue(obj["ok"])

    def test_http_500_fails_exit_3(self):
        url = f"http://127.0.0.1:{self.server_port}/health-500"
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", url,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["checks"]), 1)
        c = res["checks"][0]
        self.assertEqual(c["name"], "ping")
        self.assertEqual(c["kind"], "http")
        self.assertFalse(c["ok"])
        self.assertEqual(c["value"], 500)
        self.assertIsNone(c["baseline"])
        self.assertIn("500", c["detail"])

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            cli_code = cli.main(["release", "check", "c2e"])
        self.assertEqual(cli_code, 3)
        self.assertIn("FAIL ping (http): value=500 baseline=None", stdout.getvalue())

    def test_errors_over_2x_fails(self):
        cmd = f'{sys.executable} -c "print(30)"'
        base_cmd = f'{sys.executable} -c "print(10)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "errs",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertEqual(c["value"], 30)
        self.assertEqual(c["baseline"], 10)
        self.assertIn("30 > 29.5 (baseline 10)", c["detail"])
        self.assertTrue(release._judge_errors(29, 10)[0])  # 2x + 3 sqrt(10) = 29.5

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_business_drop_ignored_under_10_baseline(self):
        cmd = f'{sys.executable} -c "print(3)"'
        base_cmd = f'{sys.executable} -c "print(8)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "orders",
            "--kind", "business",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertTrue(res["ok"])
        c = res["checks"][0]
        self.assertTrue(c["ok"])
        self.assertEqual(c["value"], 3)
        self.assertEqual(c["baseline"], 8)
        self.assertEqual(c["detail"], "")

        code, obj, err = run("release", "check", "c2e")
        self.assertEqual(code, 0, err)
        self.assertTrue(obj["ok"])

    def test_business_drop_fails(self):
        cmd = f'{sys.executable} -c "print(9)"'
        base_cmd = f'{sys.executable} -c "print(20)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "orders",
            "--kind", "business",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertEqual(c["value"], 9)
        self.assertEqual(c["baseline"], 20)
        self.assertIn("0.5 * baseline", c["detail"])

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_check_add_and_bad_cmd_fails_loud(self):
        # Duplicate check name rejected
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "dup",
            "--kind", "http",
            "--url", "http://example.com",
        )
        self.assertEqual(code, 0, err)
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "dup",
            "--kind", "http",
            "--url", "http://example.com/2",
        )
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

        # http check rejects --cmd
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "bad-http",
            "--kind", "http",
            "--url", "http://example.com",
            "--cmd", "echo 1",
        )
        self.assertEqual(code, 1)

        # errors check requires both --cmd and --baseline-cmd
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "incomplete-errors",
            "--kind", "errors",
            "--cmd", "echo 1",
        )
        self.assertEqual(code, 1)

        # unknown product rejected
        code, _, err = run(
            "release", "check-add", "nonexistent",
            "--name", "chk",
            "--kind", "http",
            "--url", "http://example.com",
        )
        self.assertEqual(code, 1)
        self.assertIn("unknown product", err)

        # http check rejects invalid url schemes
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "bad-scheme",
            "--kind", "http",
            "--url", "ftp://example.com",
        )
        self.assertEqual(code, 1)
        self.assertIn("http:// or https://", err)

        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "no-scheme",
            "--kind", "http",
            "--url", "example.com",
        )
        self.assertEqual(code, 1)
        self.assertIn("http:// or https://", err)

        # unbalanced quote in --cmd rejected
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "bad-quote",
            "--kind", "errors",
            "--cmd", 'echo "unclosed',
            "--baseline-cmd", "echo 10",
        )
        self.assertEqual(code, 1)
        self.assertIn("bad --cmd:", err)

        # Command that prints "abc" fails loudly
        bad_cmd = f'{sys.executable} -c "print(\x27abc\x27)"'
        base_cmd = f'{sys.executable} -c "print(10)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "broken-signal",
            "--kind", "errors",
            "--cmd", bad_cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        broken_check = [c for c in res["checks"] if c["name"] == "broken-signal"][0]
        self.assertFalse(broken_check["ok"])
        self.assertIn("output not an integer", broken_check["detail"])
        self.assertIn("abc", broken_check["detail"])

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_no_checks_configured(self):
        res = release.check("c2e")
        self.assertEqual(res, {"ok": True, "checks": []})

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = cli.main(["release", "check", "c2e"])
        self.assertEqual(code, 0)
        self.assertIn("no checks configured", stdout.getvalue())

    def test_errors_baseline_zero(self):
        # baseline 0, now 5 -> passes
        cmd = f'{sys.executable} -c "print(5)"'
        base_cmd = f'{sys.executable} -c "print(0)"'
        self.ok(
            "release", "check-add", "c2e",
            "--name", "err0-pass",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        res = release.check("c2e")
        self.assertTrue(res["ok"])

        # baseline 0, now 6 -> fails
        cmd6 = f'{sys.executable} -c "print(6)"'
        self.ok(
            "release", "check-add", "c2e",
            "--name", "err0-fail",
            "--kind", "errors",
            "--cmd", cmd6,
            "--baseline-cmd", base_cmd,
        )
        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c_fail = [c for c in res["checks"] if c["name"] == "err0-fail"][0]
        self.assertFalse(c_fail["ok"])
        self.assertIn("6 > 5 (baseline 0)", c_fail["detail"])

    def test_cmd_nonzero_exit(self):
        cmd = f'{sys.executable} -c "import sys; print(\x27boom\x27, file=sys.stderr); sys.exit(2)"'
        base_cmd = f'{sys.executable} -c "print(10)"'
        self.ok(
            "release", "check-add", "c2e",
            "--name", "exit-fail",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertIn("command exited 2: boom", c["detail"])

    def test_http_connection_refused(self):
        # Port 1 is not running an HTTP server -> URLError
        self.ok(
            "release", "check-add", "c2e",
            "--name", "bad-port",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/nope",
        )
        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertIsNone(c["value"])
        self.assertTrue(c["detail"])

    def test_http_redirect_fails(self):
        url = f"http://127.0.0.1:{self.server_port}/health-302"
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", url,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["checks"]), 1)
        c = res["checks"][0]
        self.assertEqual(c["name"], "ping")
        self.assertEqual(c["kind"], "http")
        self.assertFalse(c["ok"])
        self.assertEqual(c["value"], 302)
        self.assertIsNone(c["baseline"])
        self.assertEqual(c["detail"], "redirect 302 to https://auth.example.com/login")

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_cmd_failure_skips_baseline_cmd(self):
        marker = os.path.join(self.tmp.name, "baseline_ran.txt")
        cmd = f'{sys.executable} -c "import sys; sys.exit(1)"'
        base_cmd = f'{sys.executable} -c "import pathlib; pathlib.Path({marker!r}).touch()"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "skip-base",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        self.assertFalse(os.path.exists(marker))
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertIsNone(c["value"])
        self.assertIsNone(c["baseline"])
        self.assertIn("cmd error", c["detail"])

    def test_malformed_check_in_product_config_names_product_and_check(self):
        with store.lock():
            data = release.release()
            data["products"]["c2e"]["checks"] = [{"name": "bad-check", "kind": "unsupported"}]
            release.save_release(data)

        with self.assertRaises(FactoryError) as cm:
            release.release()
        self.assertIn("bad-check", str(cm.exception))
        self.assertIn("c2e", str(cm.exception))

    def test_baseline_cmd_failing_makes_check_fail(self):
        cmd = f'{sys.executable} -c "print(10)"'
        bad_base = f'{sys.executable} -c "import sys; sys.exit(1)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "base-fails",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", bad_base,
        )
        self.assertEqual(code, 0, err)

        res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertEqual(c["value"], 10)
        self.assertIsNone(c["baseline"])
        self.assertIn("baseline_cmd error", c["detail"])

        code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_command_timeout_fails(self):
        cmd = f'{sys.executable} -c "import time; time.sleep(1)"'
        base_cmd = f'{sys.executable} -c "print(10)"'
        code, _, err = run(
            "release", "check-add", "c2e",
            "--name", "slow-cmd",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )
        self.assertEqual(code, 0, err)

        with mock.patch("factory.release.SIGNAL_TIMEOUT", 0.05):
            res = release.check("c2e")
        self.assertFalse(res["ok"])
        c = res["checks"][0]
        self.assertFalse(c["ok"])
        self.assertIsNone(c["value"])
        self.assertIsNone(c["baseline"])
        self.assertIn("timed out", c["detail"])

        with mock.patch("factory.release.SIGNAL_TIMEOUT", 0.05):
            code, _, _ = run("release", "check", "c2e")
        self.assertEqual(code, 3)

    def test_watch_passes_after_window(self):
        cmd = f'{sys.executable} -c "print(10)"'
        self.ok(
            "release", "check-add", "c2e",
            "--name", "orders",
            "--kind", "business",
            "--cmd", cmd,
            "--baseline-cmd", cmd,
        )

        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "30", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj, {"result": "pass", "samples": 6})

        log_path = store.path("release-watch-c2e.log")
        self.assertTrue(os.path.exists(log_path))
        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 6)
        self.assertEqual(lines[-1]["sample"], 6)
        self.assertTrue(lines[-1]["ok"])

    def test_watch_runs_60_minutes_for_todays_red_release(self):
        cmd = f'{sys.executable} -c "print(10)"'
        self.ok("release", "check-add", "c2e", "--name", "orders", "--kind", "business",
                "--cmd", cmd, "--baseline-cmd", cmd)
        state = release.release()
        today = release._now_utc().astimezone(release.TUNIS).strftime("%Y-%m-%d")
        state.setdefault("verdicts", {})[today] = {"c2e": {"verdict": "ship-all", "ship": [1, 2], "score": "red"}}
        release.save_release(state)
        sim_time = 0.0
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs
        with mock.patch("factory.release._monotonic", side_effect=lambda: sim_time), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "30", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj, {"result": "pass", "samples": 12})  # 60 minutes, not the 30 asked

    def test_watch_exports_its_start_to_check_commands(self):
        self.addCleanup(os.environ.pop, "FACTORY_WATCH_SINCE", None)
        os.environ.pop("FACTORY_WATCH_SINCE", None)
        cmd = f'{sys.executable} -c "import os; print(10 if os.environ.get(\'FACTORY_WATCH_SINCE\') else 0)"'
        self.ok("release", "check-add", "c2e", "--name", "since", "--kind", "business",
                "--cmd", cmd, "--baseline-cmd", f'{sys.executable} -c "print(10)"')
        sim_time = 0.0
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs
        with mock.patch("factory.release._monotonic", side_effect=lambda: sim_time), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "10", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["result"], "pass")
        self.assertNotIn("FACTORY_WATCH_SINCE", os.environ)  # restored after the watch

    def test_watch_three_http_failures_rolls_back(self):
        self.ok(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/down",
        )

        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        out, err = io.StringIO(), io.StringIO()
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", "release", "watch", "c2e", "--minutes", "30", "--every", "300"])
        self.assertEqual(code, 3)
        obj = json.loads(out.getvalue())
        self.assertEqual(obj["result"], "rollback")
        self.assertEqual(obj["kind"], "http")
        self.assertEqual(obj["samples"], 3)
        self.assertIn("last", obj)
        self.assertFalse(obj["last"]["ok"])

        log_path = store.path("release-watch-c2e.log")
        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 3)

    def test_watch_two_signal_failures_rolls_back(self):
        cmd = f'{sys.executable} -c "print(10)"'
        base_cmd = f'{sys.executable} -c "print(1)"'
        self.ok(
            "release", "check-add", "c2e",
            "--name", "err-spike",
            "--kind", "errors",
            "--cmd", cmd,
            "--baseline-cmd", base_cmd,
        )

        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        out, err = io.StringIO(), io.StringIO()
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", "release", "watch", "c2e", "--minutes", "30", "--every", "300"])
        self.assertEqual(code, 3)
        obj = json.loads(out.getvalue())
        self.assertEqual(obj["result"], "rollback")
        self.assertEqual(obj["kind"], "signal")
        self.assertEqual(obj["samples"], 2)
        self.assertIn("last", obj)

        log_path = store.path("release-watch-c2e.log")
        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 2)

    def test_watch_http_streak_resets_on_success(self):
        self.ok(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/fake",
        )

        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        check_stream = [
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 1"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 2"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 3"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 4"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
        ]
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=check_stream):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "30", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj, {"result": "pass", "samples": 6})

    def test_watch_deadline_with_open_streak_keeps_sampling(self):
        self.ok(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/fake",
        )

        # Variant 1: last in-window sample has 1 http failure, next sample passes
        # -> pass with samples = window samples + 1 (6 + 1 = 7)
        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        check_stream_recover = [
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 1"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
        ]
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=check_stream_recover):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "30", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj, {"result": "pass", "samples": 7})

        log_path = store.path("release-watch-c2e.log")
        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 7)
        self.assertEqual(lines[-1]["sample"], 7)
        self.assertTrue(lines[-1]["ok"])
        self.assertEqual(lines[-1]["http_streak"], 0)

        # Clean up log for variant 2
        if os.path.exists(log_path):
            os.remove(log_path)

        # Variant 2: next two fail -> rollback kind http
        sim_time = 0.0
        check_stream_fail = [
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 1"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 2"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 3"},
        ]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=check_stream_fail), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", "release", "watch", "c2e", "--minutes", "30", "--every", "300"])
        self.assertEqual(code, 3)
        obj = json.loads(out.getvalue())
        self.assertEqual(obj["result"], "rollback")
        self.assertEqual(obj["kind"], "http")
        self.assertEqual(obj["samples"], 8)
        self.assertIn("last", obj)

        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 8)
        self.assertEqual(lines[-1]["sample"], 8)
        self.assertFalse(lines[-1]["ok"])
        self.assertEqual(lines[-1]["http_streak"], 3)

    def test_watch_alternating_failures_end_after_grace(self):
        self.ok(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/fake",
        )
        self.ok(
            "release", "check-add", "c2e",
            "--name", "err",
            "--kind", "errors",
            "--cmd", f'{sys.executable} -c "print(0)"',
            "--baseline-cmd", f'{sys.executable} -c "print(0)"',
        )

        sim_time = 0.0
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sim_time += secs

        # Variant 1: alternating failures ending with open http streak
        # 6 in-window samples + exactly 2 grace samples -> 8 samples
        http_stream_1 = [
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 1"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 2"},
        ]
        signal_stream_1 = [
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": False, "value": 10, "baseline": 1, "detail": "spike 1"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
        ]

        out, err = io.StringIO(), io.StringIO()
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=http_stream_1), \
             mock.patch("factory.release._run_signal_check", side_effect=signal_stream_1), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", "release", "watch", "c2e", "--minutes", "30", "--every", "300"])

        self.assertEqual(code, 3)
        obj = json.loads(out.getvalue())
        self.assertEqual(obj["result"], "rollback")
        self.assertEqual(obj["kind"], "http")
        self.assertEqual(obj["reason"], "still failing after the watch window")
        self.assertEqual(obj["samples"], 8)
        self.assertIn("last", obj)

        log_path = store.path("release-watch-c2e.log")
        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 8)
        self.assertEqual(lines[-1]["sample"], 8)
        self.assertEqual(lines[-1]["http_streak"], 1)
        self.assertEqual(lines[-1]["signal_streak"], 0)

        # Clean up log for variant 2
        if os.path.exists(log_path):
            os.remove(log_path)

        # Variant 2: alternating failures ending with open signal streak
        sim_time = 0.0
        http_stream_2 = [
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
            {"name": "ping", "kind": "http", "ok": False, "value": None, "baseline": None, "detail": "fail 1"},
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
        ]
        signal_stream_2 = [
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": False, "value": 10, "baseline": 1, "detail": "spike 1"},
            {"name": "err", "kind": "errors", "ok": True, "value": 0, "baseline": 0, "detail": "ok"},
            {"name": "err", "kind": "errors", "ok": False, "value": 10, "baseline": 1, "detail": "spike 2"},
        ]

        out, err = io.StringIO(), io.StringIO()
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=http_stream_2), \
             mock.patch("factory.release._run_signal_check", side_effect=signal_stream_2), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--json", "release", "watch", "c2e", "--minutes", "30", "--every", "300"])

        self.assertEqual(code, 3)
        obj = json.loads(out.getvalue())
        self.assertEqual(obj["result"], "rollback")
        self.assertEqual(obj["kind"], "signal")
        self.assertEqual(obj["reason"], "still failing after the watch window")
        self.assertEqual(obj["samples"], 8)
        self.assertIn("last", obj)

        with open(log_path) as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 8)
        self.assertEqual(lines[-1]["sample"], 8)
        self.assertEqual(lines[-1]["http_streak"], 0)
        self.assertEqual(lines[-1]["signal_streak"], 1)

    def test_watch_sleep_clamped_inside_window(self):
        self.ok(
            "release", "check-add", "c2e",
            "--name", "ping",
            "--kind", "http",
            "--url", "http://127.0.0.1:1/fake",
        )

        sim_time = 0.0
        sleep_durations = []
        def fake_monotonic():
            return sim_time
        def fake_sleep(secs):
            nonlocal sim_time
            sleep_durations.append(secs)
            sim_time += secs

        check_stream = [
            {"name": "ping", "kind": "http", "ok": True, "value": 200, "baseline": None, "detail": "ok"},
        ]
        with mock.patch("factory.release._monotonic", side_effect=fake_monotonic), \
             mock.patch("factory.release._sleep", side_effect=fake_sleep), \
             mock.patch("factory.release._run_http_check", side_effect=check_stream):
            code, obj, err = run("release", "watch", "c2e", "--minutes", "1", "--every", "300")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj, {"result": "pass", "samples": 1})
        self.assertEqual(sleep_durations, [60.0])
        self.assertEqual(sim_time, 60.0)

    def test_watch_no_checks_refused(self):
        code, _, err = run("release", "watch", "c2e", "--minutes", "30")
        self.assertEqual(code, 1)
        self.assertIn("no checks configured for c2e", err)
        self.assertFalse(os.path.exists(store.path("release-watch-c2e.log")))


if __name__ == "__main__":
    unittest.main()


class WatchBaselineTest(unittest.TestCase):
    """The errors baseline is at least the hour before the merge (FACTORY_WATCH_MERGED)."""
    NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
    MERGED = datetime(2026, 11, 6, 11, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        for name in ("_signoz_conf", "secrets"):
            patcher = mock.patch.object(sweep, name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _totals(self, day, hour):
        """A fake error source: `day` errors in any 24 h window, `hour` in the hour before the merge."""
        def total(base, key, service, end, hours, cfg):
            if hours == 24:
                return day
            self.assertEqual((end, hours), (self.MERGED, 1))
            if isinstance(hour, Exception):
                raise hour
            return hour
        return mock.patch.object(sweep, "_signoz_total", side_effect=total)

    def _baseline(self, **kw):
        return sweep.count("signoz", "feed", baseline=True, now=self.NOW, **kw)

    def test_baseline_is_the_larger_of_the_day_mean_and_the_hour_before_the_merge(self):
        with self._totals(24 * 40, 92):
            self.assertEqual(self._baseline(before=self.MERGED), 92)
            self.assertEqual(self._baseline(), 40)
        with self._totals(24 * 40, 3):
            self.assertEqual(self._baseline(before=self.MERGED), 40)

    def test_hour_before_the_merge_is_scaled_to_a_young_watch_window(self):
        with self._totals(24 * 6, 120):
            self.assertEqual(self._baseline(before=self.MERGED, since=self.NOW - timedelta(minutes=5)), 10)

    def test_a_failed_count_before_the_merge_keeps_the_day_mean(self):
        with self._totals(24 * 40, FactoryError("HTTP 500")):
            self.assertEqual(self._baseline(before=self.MERGED), 40)

    def test_a_merge_time_inside_the_judged_window_is_ignored(self):
        # a skewed or local-time FACTORY_WATCH_MERGED must not let the release's own errors raise the baseline
        total = lambda base, key, service, end, hours, cfg: 24 * 40 if hours == 24 else 92
        with mock.patch.object(sweep, "_signoz_total", side_effect=total):
            self.assertEqual(self._baseline(before=self.NOW - timedelta(minutes=30)), 40)
            self.assertEqual(self._baseline(before=self.MERGED), 92)

    def test_sweep_count_reads_the_merge_time_from_the_env(self):
        for env, want in (("2026-11-06T11:00:00Z", self.MERGED), ("not a time", None), ("", None)):
            with self.subTest(env=env), mock.patch.dict(os.environ, {"FACTORY_WATCH_MERGED": env}), \
                 mock.patch.object(sweep, "count", return_value=1) as count:
                code, _, err = run("sweep", "count", "signoz", "feed", "--baseline")
                self.assertEqual(code, 0, err)
                self.assertEqual(count.call_args.kwargs["before"], want)


class SendQueueRelayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        code, _, err = run("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "proj")
        self.assertEqual(code, 0, err)
        st = release.release()
        st["products"]["app"].update(mode="live", thread="t-app")
        st["verdicts"] = {"2026-11-10": {"app": {"verdict": "wait"}}}
        release.save_release(st)
        self.q = {"agents": [{"job": "develop-fix"}], "merge": [], "pending_actions": [], "asks": []}

    def test_sends_once_then_reports_claimed(self):
        with mock.patch.object(release.relay, "enqueue_message") as send:
            self.assertTrue(release.send_queue_relay("app", self.q, "2026-11-10"))
            self.assertFalse(release.send_queue_relay("app", self.q, "2026-11-10"))
        self.assertEqual(send.call_count, 1)
        self.assertEqual(release.release()["verdicts"]["2026-11-10"]["app"]["queue_relayed"], "2026-11-10")

    def test_failed_send_releases_the_claim(self):
        with mock.patch.object(release.relay, "enqueue_message", side_effect=RuntimeError("down")):
            with self.assertRaises(release.QueueRelayError):
                release.send_queue_relay("app", self.q, "2026-11-10")
        v = release.release()["verdicts"]["2026-11-10"]["app"]
        self.assertFalse(v["queue_relayed"])
        self.assertEqual(v["queueRelayError"], "down")
        with mock.patch.object(release.relay, "enqueue_message"):  # the retry succeeds and clears the error
            self.assertTrue(release.send_queue_relay("app", self.q, "2026-11-10"))
        self.assertNotIn("queueRelayError", release.release()["verdicts"]["2026-11-10"]["app"])

    def test_bookkeeping_error_after_a_send_keeps_the_claim(self):
        with mock.patch.object(release.relay, "enqueue_message"), \
                mock.patch.object(release, "_book_queue_relay", side_effect=RuntimeError("disk")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(release.send_queue_relay("app", self.q, "2026-11-10"))
        self.assertEqual(release.release()["verdicts"]["2026-11-10"]["app"]["queue_relayed"], "2026-11-10")


class ReleaseVersionTest(unittest.TestCase):
    WEBHOOK_URL = "https://discord.com/api/webhooks/000000/super-secret-token"
    REAL_TAG_EXISTS = staticmethod(release._tag_exists)  # setUp patches it out

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        code, _, err = run(
            "release", "product", "add", "app",
            "--repo", "acme/app",
            "--flow", "release-branch",
            "--project", "proj",
            "--display-name", "Acme App",
        )
        self.assertEqual(code, 0, err)
        tag_check = mock.patch.object(release, "_tag_exists", return_value=False)
        tag_check.start()
        self.addCleanup(tag_check.stop)

    def _run_plain(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def _enable_semver(self, with_discord=False):
        args = ["release", "product", "set", "app", "--semver"]
        if with_discord:
            secrets.set_secret_value("discord-app", self.WEBHOOK_URL)
            args += ["--discord-secret", "discord-app"]
        code, _, err = run(*args)
        self.assertEqual(code, 0, err)

    def _commit(self, sha, message):
        return {"sha": sha, "commit": {"message": message}}

    def test_product_set_semver_and_discord_secret(self):
        code, _, err = run("release", "product", "set", "app", "--semver", "--discord-secret", "discord-app")
        self.assertEqual(code, 0, err)
        prod = release.release()["products"]["app"]
        self.assertTrue(prod["semver"])
        self.assertEqual(prod["discord_secret"], "discord-app")

        code, _, err = run("release", "product", "set", "app", "--no-semver", "--discord-secret", "")
        self.assertEqual(code, 0, err)
        prod = release.release()["products"]["app"]
        self.assertFalse(prod["semver"])
        self.assertNotIn("discord_secret", prod)

        code, _, err = run("release", "product", "set", "app", "--discord-secret", "../bad")
        self.assertNotEqual(code, 0)

    def test_versioning_off_is_noop(self):
        with mock.patch.object(sources, "gh_json") as mock_gh, \
             mock.patch.object(sources, "run") as mock_run:
            code, out, err = self._run_plain("release", "version", "app", "--sha", "abc1234")
        self.assertEqual(code, 0, err)
        self.assertIn("versioning off for app", out)
        mock_gh.assert_not_called()
        mock_run.assert_not_called()
        self.assertEqual(release.release()["journal"], [])

    def test_first_release_is_0_1_0(self):
        self._enable_semver()
        sha = "a1b2c3d4e5f60000000000000000000000000000"
        with mock.patch.object(sources, "gh_json", return_value=[]) as mock_gh, \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.1.0\n") as mock_run:
            code, obj, err = run("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["version"], "0.1.0")
        self.assertEqual(obj["release_url"], "https://github.com/acme/app/releases/tag/0.1.0")
        mock_gh.assert_called_once_with(
            "release", "list", "-R", "acme/app", "--exclude-drafts", "--limit", "200", "--json", "tagName,isPrerelease")
        mock_run.assert_called_once_with(
            "gh", "release", "create", "0.1.0", "-R", "acme/app", "--target", sha, "--title", "0.1.0", "--generate-notes"
        )
        data = release.release()
        self.assertEqual(data["journal"], [])  # not a release step: kept out of the journal
        self.assertEqual(data["versioned"]["app"], [{"sha": sha, "tag": "0.1.0", "posted": True}])

    def test_bump_feat_to_minor_and_keeps_leading_v(self):
        self._enable_semver()
        sha = "b2c3d4e5f6000000000000000000000000000001"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "v0.1.2"}]
            if args == ("api", f"repos/acme/app/compare/v0.1.2...{sha}"):
                return {
                    "status": "ahead",
                    "base_commit": {"sha": "oldsha00"},
                    "commits": [
                        self._commit("c1", "fix: small tweak (#10)"),
                        self._commit("c2", "Feat(ui): new dashboard (#11)"),
                    ],
                }
            raise AssertionError(args)

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.2.0\n") as mock_run:
            code, obj, err = run("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["version"], "v0.2.0")
        self.assertEqual(obj["bump"], "minor")
        mock_run.assert_called_once_with(
            "gh", "release", "create", "v0.2.0", "-R", "acme/app", "--target", sha, "--title", "v0.2.0", "--generate-notes"
        )

    def test_bump_fix_only_to_patch(self):
        self._enable_semver()
        sha = "c3d4e5f600000000000000000000000000000002"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "1.2.3"}]
            return {
                "status": "ahead",
                "base_commit": {"sha": "oldsha00"},
                "commits": [
                    self._commit("c1", "fix(api): handle empty body"),
                    self._commit("c2", "chore: tidy deps"),
                ],
            }

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/1.2.4\n"):
            code, obj, err = run("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["version"], "1.2.4")
        self.assertEqual(obj["bump"], "patch")

    def test_bump_breaking_bang_and_body_to_major(self):
        self._enable_semver()
        for i, msg in enumerate(("refactor(core)!: drop legacy endpoint", "feat: new api\n\nBREAKING CHANGE: drops v1")):
            sha = f"d4e5f6000000000000000000000000000000000{i}"
            def fake_gh(*args, _msg=msg):
                if args[:2] == ("release", "list"):
                    return [{"tagName": "1.2.3"}]
                return {
                    "status": "ahead",
                    "base_commit": {"sha": "oldsha00"},
                    "commits": [
                        self._commit("c1", "feat: minor thing"),
                        self._commit("c2", _msg),
                    ],
                }
            with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
                 mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/2.0.0\n"):
                code, obj, err = run("release", "version", "app", "--sha", sha)
            self.assertEqual(code, 0, err)
            self.assertEqual(obj["version"], "2.0.0")
            self.assertEqual(obj["bump"], "major")

    def test_no_new_commits_is_noop(self):
        self._enable_semver(with_discord=True)
        sha = "e5f6000000000000000000000000000000000004"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {"status": "behind", "base_commit": {"sha": "newer000"}, "commits": [], "total_commits": 0}

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("no new commits", out)
        mock_run.assert_not_called()
        mock_url.assert_not_called()
        self.assertEqual(release.release()["journal"], [])

    def test_already_released_sha_skips(self):
        self._enable_semver(with_discord=True)
        sha = "f600000000000000000000000000000000000005"
        release.record("app", "versioned", sha=sha, note="0.2.0")
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {"status": "identical", "base_commit": {"sha": sha}, "commits": [], "total_commits": 0}

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, obj, err = run("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertTrue(obj["skipped"])
        self.assertIn("already released", obj["reason"])
        mock_run.assert_not_called()
        mock_url.assert_not_called()
        self.assertEqual(len(release.release()["versioned"]["app"]), 1)

    def test_discord_post_formatting_truncation_and_secret_safety(self):
        self._enable_semver(with_discord=True)
        sha = "1111111111111111111111111111111111111111"
        commits = [self._commit(f"c{i}", f"feat(mod): item {i} (#{100 + i})\n\ndetails") for i in range(13)]
        commits[0] = self._commit("c0", "feat(mod): merged pr zero (#99)")

        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {"status": "ahead", "base_commit": {"sha": "prevsha1"}, "commits": commits, "total_commits": 13}

        captured = {}
        class FakeResp:
            status = 204
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=15):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.3.0\n"), \
             mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)

        self.assertEqual(code, 0, err)
        self.assertNotIn(self.WEBHOOK_URL, out)
        self.assertNotIn(self.WEBHOOK_URL, err)
        self.assertEqual(captured["url"], self.WEBHOOK_URL)
        self.assertEqual(captured["headers"]["user-agent"], "factory-release/1")
        self.assertEqual(captured["headers"]["content-type"], "application/json")
        content = captured["body"]["content"]
        self.assertLessEqual(len(content), 2000)
        lines = content.splitlines()
        self.assertEqual(lines[0], "**Acme App 0.3.0** is out")
        self.assertEqual(lines[1], "- feat(mod): merged pr zero (#99)")
        self.assertEqual(sum(1 for ln in lines if ln.startswith("- ")), 10)
        self.assertIn("…and 3 more", lines)
        self.assertEqual(lines[-1], "https://github.com/acme/app/releases/tag/0.3.0")

        # Long titles still clamp content <= 2000 chars
        long_titles = [f"feat: {'x' * 250} #{i}" for i in range(12)]
        clamped = release._format_discord_content("Acme App", "0.3.0", long_titles, "https://github.com/acme/app/releases/tag/0.3.0")
        self.assertLessEqual(len(clamped), 2000)
        self.assertIn("…and ", clamped)

    def test_discord_failure_exits_0_and_never_prints_webhook_url(self):
        self._enable_semver(with_discord=True)
        sha = "2222222222222222222222222222222222222222"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {
                "status": "ahead",
                "base_commit": {"sha": "prevsha1"},
                "commits": [self._commit("c1", "fix: bug")],
            }

        boom = urllib.error.URLError(f"failed posting to {self.WEBHOOK_URL}")
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.2.1\n"), \
             mock.patch("urllib.request.urlopen", side_effect=boom):
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)

        self.assertEqual(code, 0, err)
        self.assertIn("discord: failed (", out)
        self.assertNotIn(self.WEBHOOK_URL, out)
        self.assertNotIn(self.WEBHOOK_URL, err)
        self.assertIn("not recorded", out)
        self.assertEqual(release.release()["journal"], [])

        # The rerun sees 0.2.1 at this SHA, unrecorded: it posts and records, with no second release.
        def rerun_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.1"}]
            return {"status": "identical", "base_commit": {"sha": sha}, "commits": [], "total_commits": 0}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", side_effect=rerun_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("discord: sent", out)
        mock_run.assert_not_called()
        self.assertEqual(mock_url.call_count, 1)
        self.assertEqual([(v["tag"], v["posted"]) for v in release.release()["versioned"]["app"]], [("0.2.1", True)])

        # A third run has nothing left to do.
        with mock.patch.object(sources, "gh_json", side_effect=rerun_gh), \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertIn("already released", out)
        mock_url.assert_not_called()

    def test_dry_run_prints_version_reason_and_discord_without_writing(self):
        self._enable_semver(with_discord=True)
        sha = "3333333333333333333333333333333333333333"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {
                "status": "ahead",
                "base_commit": {"sha": "prevsha1"},
                "commits": [self._commit("c1", "feat: dry run feature")],
            }

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha, "--dry-run")

        self.assertEqual(code, 0, err)
        self.assertIn("0.3.0", out)
        self.assertIn("minor", out)
        self.assertIn("**Acme App 0.3.0** is out", out)
        self.assertIn("- feat: dry run feature", out)
        self.assertNotIn(self.WEBHOOK_URL, out)
        mock_run.assert_not_called()
        mock_url.assert_not_called()
        self.assertEqual(release.release()["journal"], [])

    def test_versioned_event_does_not_block_later_cut(self):
        self._enable_semver()
        code, _, err = run("release", "product", "set", "app", "--cuts-per-day", "2", "--mode", "live")
        self.assertEqual(code, 0, err)
        t0 = datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc)
        release.record("app", "started", prs=[1], sha="s1", now=t0)
        release.record("app", "shipped", prs=[1], sha="s1", now=t0 + timedelta(minutes=30))
        release.record("app", "versioned", sha="1" * 40, note="0.1.0", now=t0 + timedelta(minutes=31))
        v = release.decide([{"number": 2, "title": "fix: second", "mergedAt": "2026-11-02T10:00:00Z", "color": "green"}],
                           release.release(), "app", ci_green=True, now=t0 + timedelta(hours=4))
        self.assertEqual(v["verdict"], "ship-all")

    def test_compare_paginates_past_250_commits(self):
        self._enable_semver()
        sha = "4444444444444444444444444444444444444444"
        commits = [self._commit(f"s{i}", f"fix: bug {i}") for i in range(260)]
        commits[255] = self._commit("s255", "feat: late feature")

        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.1.0"}]
            path = args[1]
            if path == f"repos/acme/app/compare/0.1.0...{sha}":
                return {"status": "ahead", "base_commit": {"sha": "prev"}, "commits": commits[:250], "total_commits": 260}
            if path.startswith(f"repos/acme/app/compare/0.1.0...{sha}?per_page=100&page="):
                page = int(path.rsplit("=", 1)[1])
                return {"commits": commits[(page - 1) * 100:page * 100], "total_commits": 260}
            raise AssertionError(path)

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.2.0\n"):
            code, obj, err = run("release", "version", "app", "--sha", sha)

        self.assertEqual(code, 0, err)
        self.assertEqual(obj["version"], "0.2.0")
        self.assertEqual(obj["bump"], "minor")

    def test_missing_discord_secret_exits_0_with_failed_note(self):
        code, _, err = run("release", "product", "set", "app", "--semver", "--discord-secret", "missing-hook")
        self.assertEqual(code, 0, err)
        sha = "5555555555555555555555555555555555555555"
        with mock.patch.object(sources, "gh_json", return_value=[]), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.1.0\n"):
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("discord: failed (", out)

    def _bump(self, last, *messages):
        m = release._SEMVER_RE.fullmatch(last)
        commits = [self._commit(f"c{i}", msg) for i, msg in enumerate(messages)]
        return release._bump_from_commits(commits, *(int(x) for x in m.groups()))

    def test_bump_reads_merge_commit_pr_titles_and_footers(self):
        merge = "Merge pull request #7 from o/b\n\nfeat(x): new thing"
        self.assertEqual(self._bump("1.2.3", merge, "add thing")[:2], ("1.3.0", "minor"))
        self.assertEqual(self._bump("1.2.3", "fix: x (#9)\n\n* note: not a BREAKING CHANGE")[:2], ("1.2.4", "patch"))
        self.assertEqual(self._bump("1.2.3", "fix: x\n\nBREAKING CHANGE: drops v1")[:2], ("2.0.0", "major"))
        self.assertEqual(self._bump("0.3.1", "refactor!: drop api")[:2], ("0.4.0", "minor"))

    def test_titles_use_pr_titles_when_range_has_merges(self):
        commits = [
            self._commit("a", "feat(office): idle agents"),
            self._commit("b", "fix(office): review round 1"),
            self._commit("c", "Merge pull request #115 from o/feat\n\nfeat(office): idle agents"),
        ]
        self.assertEqual(release._commit_titles(commits), ["feat(office): idle agents"])
        squash = [self._commit("a", "feat: one (#1)"), self._commit("b", "fix: two (#2)")]
        self.assertEqual(release._commit_titles(squash), ["feat: one (#1)", "fix: two (#2)"])
        mixed = commits + [self._commit("d", "feat(suggestions): store (#116)")]
        self.assertEqual(release._commit_titles(mixed), ["feat(office): idle agents", "feat(suggestions): store (#116)"])
        direct = [self._commit("a", "fix typo"), self._commit("b", "chore: bump")]
        self.assertEqual(release._commit_titles(direct), ["fix typo", "chore: bump"])

    def test_dry_run_on_unrecorded_release_says_it_would_finish(self):
        self._enable_semver(with_discord=True)
        sha = "4444444444444444444444444444444444444444"
        release._mark_created("app", sha, "0.2.1")
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.1"}]
            return {"status": "identical", "base_commit": {"sha": sha}, "commits": [], "total_commits": 0}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("would finish an earlier run", out)
        mock_url.assert_not_called()
        self.assertEqual(release.release()["journal"], [])

    def test_discord_payload_disables_mentions(self):
        self._enable_semver(with_discord=True)
        sha = "3333333333333333333333333333333333333333"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.2.0"}]
            return {"status": "ahead", "base_commit": {"sha": "prev"}, "commits": [self._commit("c1", "fix: ping @everyone")]}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="https://github.com/acme/app/releases/tag/0.2.1\n"), \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, _, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        payload = json.loads(mock_url.call_args[0][0].data)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertIn("@everyone", payload["content"])

    def test_baseline_is_highest_semver_not_newest_release(self):
        self._enable_semver()
        sha = "4444444444444444444444444444444444444444"
        seen = []
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                # Newest first: a 1.2.4 backport cut after 2.0.0, a pre-release and a non-semver tag.
                return [{"tagName": "1.2.4"}, {"tagName": "3.0.0-rc1", "isPrerelease": True},
                        {"tagName": "nightly"}, {"tagName": "2.0.0"}]
            seen.append(args)
            return {"status": "ahead", "base_commit": {"sha": "prev"}, "commits": [self._commit("c1", "fix: x")]}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="url\n"):
            code, obj, err = run("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["version"], "2.0.1")
        self.assertEqual(seen[0], ("api", f"repos/acme/app/compare/2.0.0...{sha}"))

    def test_existing_tag_or_no_semver_release_fails_before_create(self):
        self._enable_semver()
        sha = "5555555555555555555555555555555555555555"
        for tags, msg in (([{"tagName": "1.0.0"}, {"tagName": "1.0.1", "isPrerelease": True}], "already exists"),
                          ([{"tagName": "2026-12-01"}], "no published X.Y.Z")):
            def fake_gh(*args, _tags=tags):
                if args[:2] == ("release", "list"):
                    return _tags
                return {"status": "ahead", "base_commit": {"sha": "prev"}, "commits": [self._commit("c1", "fix: x")]}
            with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
                 mock.patch.object(sources, "run") as mock_run:
                code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
            self.assertNotEqual(code, 0)
            self.assertIn(msg, out + err)
            mock_run.assert_not_called()

    def test_newer_sha_finishes_an_unrecorded_earlier_release_first(self):
        self._enable_semver(with_discord=True)
        release.record("app", "versioned", sha="0" * 40, note="0.1.0")
        old_sha, sha = "6666666666666666666666666666666666666666", "7777777777777777777777777777777777777777"
        release._mark_created("app", old_sha, "0.1.1")
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.1.1"}, {"tagName": "0.1.0"}]
            return {"status": "ahead", "base_commit": {"sha": old_sha}, "commits": [self._commit("c1", "fix: y")]}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp

        # Discord still down: nothing new is cut, nothing recorded.
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("waits until 0.1.1 is recorded", out)
        mock_run.assert_not_called()

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="url\n") as mock_run, \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(mock_url.call_count, 2)
        mock_run.assert_called_once()
        done = [(v["sha"], v["tag"]) for v in release.release()["versioned"]["app"] if v["posted"]]
        self.assertEqual(done, [("0" * 40, "0.1.0"), (old_sha, "0.1.1"), (sha, "0.1.2")])

    def test_plain_http_webhook_is_refused(self):
        secrets.set_secret_value("discord-app", "http://discord.example/api/webhooks/1/tok")
        with mock.patch("urllib.request.urlopen") as mock_url:
            ok, detail = release._post_discord("discord-app", "hi")
        self.assertFalse(ok)
        self.assertEqual(detail, "invalid webhook URL")
        mock_url.assert_not_called()

    def test_sha_must_be_hex_and_ahead_of_the_last_tag(self):
        self._enable_semver()
        with mock.patch.object(sources, "gh_json") as mock_gh:
            for bad in ("main", "abc1234?per_page=1", "-x1234567", "x/../y"):
                code, out, err = self._run_plain("release", "version", "app", f"--sha={bad}")
                self.assertNotEqual(code, 0, bad)
                self.assertIn("bad --sha", out + err)
        mock_gh.assert_not_called()

        sha = "8888888888888888888888888888888888888888"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "1.0.0"}]
            return {"status": "diverged", "base_commit": {"sha": "prev"}, "commits": [self._commit("c1", "fix: z")]}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertNotEqual(code, 0)
        self.assertIn("not ahead of 1.0.0", out + err)
        mock_run.assert_not_called()

    def test_versioned_record_survives_journal_trim(self):
        self._enable_semver(with_discord=True)
        sha = "9999999999999999999999999999999999999999"
        release.record("app", "versioned", sha=sha, note="0.3.0")
        for i in range(510):
            release.record("app", "started", prs=[i], sha=f"{i:07x}")
        self.assertFalse(any(e["event"] == "versioned" for e in release.release()["journal"]))
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.3.0"}]
            return {"status": "identical", "base_commit": {"sha": sha}, "commits": []}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch("urllib.request.urlopen") as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("already released", out)
        mock_url.assert_not_called()

    def test_discord_http_error_reports_status_code(self):
        secrets.set_secret_value("discord-app", self.WEBHOOK_URL)
        err = urllib.error.HTTPError(self.WEBHOOK_URL, 429, "Too Many Requests", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            ok, detail = release._post_discord("discord-app", "hi")
        self.assertFalse(ok)
        self.assertEqual(detail, "HTTP 429")

    def test_release_made_outside_this_command_is_never_announced(self):
        self._enable_semver(with_discord=True)
        release.record("app", "versioned", sha="0" * 40, note="0.1.0")
        sha = "abcdef0000000000000000000000000000000000"
        for status, base in (("identical", sha), ("ahead", "handmade")):
            def fake_gh(*args, _s=status, _b=base):
                if args[:2] == ("release", "list"):
                    return [{"tagName": "0.1.1"}, {"tagName": "0.1.0"}]  # 0.1.1 tagged by hand
                return {"status": _s, "base_commit": {"sha": _b}, "commits": [self._commit("c1", "fix: q")]}
            resp = mock.MagicMock()
            resp.__enter__.return_value = resp
            with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
                 mock.patch.object(sources, "run", return_value="url\n"), \
                 mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
                code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
            self.assertEqual(code, 0, err)
            if status == "identical":
                self.assertIn("made outside", out)
                mock_url.assert_not_called()
            else:
                self.assertNotIn("0.1.1 (finished", out)
                self.assertEqual(mock_url.call_count, 1)
                self.assertIn("0.1.2", out)

    def test_plain_git_tag_blocks_create(self):
        # matching-refs is a prefix match: 1.2.30 must not count as 1.2.3.
        with mock.patch.object(sources, "gh_json", return_value=[{"ref": "refs/tags/1.2.30"}]):
            self.assertFalse(self.REAL_TAG_EXISTS("acme/app", "1.2.3"))
        with mock.patch.object(sources, "gh_json", return_value=[{"ref": "refs/tags/1.2.3"}]) as mock_gh:
            self.assertTrue(self.REAL_TAG_EXISTS("acme/app", "1.2.3"))
        mock_gh.assert_called_once_with("api", "repos/acme/app/git/matching-refs/tags/1.2.3")

    def test_discord_text_keeps_link_when_header_too_long(self):
        url = "https://github.com/acme/app/releases/tag/1.0.0"
        text = release._format_discord_content("x" * 3000, "1.0.0", [], url)
        self.assertLessEqual(len(text), 2000)
        self.assertTrue(text.endswith(url))

    def test_webhook_host_must_be_discord(self):
        secrets.set_secret_value("discord-app", "https://evil.example/api/webhooks/1/tok")
        with mock.patch("urllib.request.urlopen") as mock_url:
            ok, detail = release._post_discord("discord-app", "hi")
        self.assertFalse(ok)
        self.assertEqual(detail, "invalid webhook URL")
        mock_url.assert_not_called()

    def test_failed_create_leaves_nothing_a_later_sha_announces(self):
        self._enable_semver(with_discord=True)
        release.record("app", "versioned", sha="0" * 40, note="0.1.0")
        sha1, sha2 = "1111111111111111111111111111111111111110", "2222222222222222222222222222222222222220"
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.1.0"}]
            return {"status": "ahead", "base_commit": {"sha": "s0"}, "commits": [self._commit("c1", "feat: big")]}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", side_effect=FactoryError("gh: HTTP 500")):
            code, _, _ = self._run_plain("release", "version", "app", "--sha", sha1)
        self.assertNotEqual(code, 0)
        self.assertEqual(release.release()["versioned"]["app"], [{"sha": "0" * 40, "tag": "0.1.0", "posted": True}])
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="url\n"), \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha2)
        self.assertEqual(code, 0, err)
        self.assertEqual(mock_url.call_count, 1)  # only the new release, no post for the 0.2.0 that never existed
        self.assertNotIn("finished an earlier run", out)

    def test_concurrent_run_is_refused(self):
        self._enable_semver()
        with store.lock(".version-app.lock"), mock.patch.object(sources, "gh_json") as mock_gh:
            code, out, err = self._run_plain("release", "version", "app", "--sha", "a" * 40)
        self.assertNotEqual(code, 0)
        self.assertIn("is running", out + err)
        mock_gh.assert_not_called()

    def test_short_sha_is_resolved_before_create(self):
        self._enable_semver()
        full = "abcdef1" + "0" * 33
        def fake_gh(*args):
            if args == ("api", "repos/acme/app/commits/abcdef1"):
                return {"sha": full}
            return []
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run", return_value="url\n") as mock_run:
            code, obj, err = run("release", "version", "app", "--sha", "abcdef1")
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["sha"], full)
        self.assertIn(full, mock_run.call_args[0])

    def test_hand_versioned_record_needs_full_sha_and_tag(self):
        for argv in (["--note", "0.1.0"], ["--sha", "abc1234", "--note", "0.1.0"], ["--sha", "a" * 40]):
            code, _, _ = self._run_plain("release", "record", "app", "versioned", *argv)
            self.assertNotEqual(code, 0, argv)
        self.assertEqual(release.release()["versioned"], {})

    def test_unposted_release_finished_even_when_a_higher_tag_exists(self):
        self._enable_semver(with_discord=True)
        sha = "cafe000000000000000000000000000000000000"
        release._mark_created("app", sha, "0.2.1")
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "1.0.0"}, {"tagName": "0.2.1"}]  # 1.0.0 made by hand since
            return {"status": "behind", "base_commit": {"sha": "f" * 40}, "commits": []}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("0.2.1 (finished an earlier run)", out)
        self.assertEqual(mock_url.call_count, 1)
        mock_run.assert_not_called()
        self.assertTrue(release.release()["versioned"]["app"][-1]["posted"])

    def test_create_that_fails_after_github_made_the_release_is_finished_on_rerun(self):
        self._enable_semver(with_discord=True)
        sha = "aaaa000000000000000000000000000000000001"
        def first_gh(*args):
            if args[:2] == ("release", "list"):
                return []
            raise AssertionError(args)
        with mock.patch.object(sources, "gh_json", side_effect=first_gh), \
             mock.patch.object(release, "_tag_exists", side_effect=[False, True]), \
             mock.patch.object(sources, "run", side_effect=FactoryError("gh release create timed out")):
            code, _, _ = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertNotEqual(code, 0)
        self.assertEqual(release.release()["versioned"]["app"], [{"sha": sha, "tag": "0.1.0", "posted": False}])

        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", return_value=[{"tagName": "0.1.0"}]), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", sha)
        self.assertEqual(code, 0, err)
        self.assertIn("0.1.0 (finished an earlier run)", out)
        self.assertEqual(mock_url.call_count, 1)
        mock_run.assert_not_called()

    def test_unposted_earlier_release_finished_on_a_rollback_deploy(self):
        self._enable_semver(with_discord=True)
        old_sha, rollback = "bbbb000000000000000000000000000000000001", "bbbb000000000000000000000000000000000000"
        release._mark_created("app", old_sha, "0.3.0")
        def fake_gh(*args):
            if args[:2] == ("release", "list"):
                return [{"tagName": "0.3.0"}]
            return {"status": "behind", "base_commit": {"sha": old_sha}, "commits": []}
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh), \
             mock.patch.object(sources, "run") as mock_run, \
             mock.patch("urllib.request.urlopen", return_value=resp) as mock_url:
            code, out, err = self._run_plain("release", "version", "app", "--sha", rollback)
        self.assertEqual(code, 0, err)
        self.assertIn("0.3.0 (finished an earlier run)", out)
        self.assertIn("no new commits", out)
        self.assertEqual(mock_url.call_count, 1)
        mock_run.assert_not_called()
        self.assertTrue(release.release()["versioned"]["app"][-1]["posted"])

    def test_malformed_versioned_is_refused_not_reset(self):
        data = release.release()
        data["versioned"] = ["oops"]
        release.save_release(data)
        with self.assertRaises(FactoryError):
            release.release()
