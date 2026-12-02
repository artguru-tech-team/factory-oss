import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import cli, merges, release, sources, store


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None), err.getvalue()


def pr_node(number, title="fix: something", head=None, review="SUCCESS", rollup="SUCCESS",
            labels=None, is_draft=False, state="OPEN", base="develop", head_ref=None,
            review_creator=..., review_target_url=..., review_description=...):
    head = head if head is not None else f"head00{number}"
    head_ref = head_ref if head_ref is not None else f"branch{number}"
    contexts = []
    if review:
        ctx = {"__typename": "StatusContext", "context": "factory/review", "state": review}
        if review_creator is not ...:
            ctx["creator"] = {"login": review_creator} if review_creator is not None else None
        if review_target_url is not ...:
            ctx["targetUrl"] = review_target_url
        if review_description is not ...:
            ctx["description"] = review_description
        contexts.append(ctx)
    contexts.append({"__typename": "CheckRun", "name": "ci", "conclusion": "SUCCESS"})
    return {
        "number": number,
        "title": title,
        "state": state,
        "isDraft": is_draft,
        "baseRefName": base,
        "headRefName": head_ref,
        "headRefOid": head,
        "labels": {"nodes": [{"name": lbl} for lbl in (labels or [])]},
        "commits": {"nodes": [{"commit": {
            "oid": head,
            "statusCheckRollup": {"state": rollup, "contexts": {"nodes": contexts}},
        }}]},
    }


class FakeGH:
    """Answers the batch's GraphQL queries the way tests/test_queue.py fakes gh:
    one listing per repo, one PR per (repo, number), one default branch per repo."""

    def __init__(self, listings=None, prs=None, default_branches=None, runs=None):
        self.listings = listings or {}                     # repo -> [node, ...]
        self.prs = prs or {}                              # (repo, number) -> node
        self.default_branches = default_branches or {}    # repo -> default branch name
        self.runs = runs or {}                            # (repo, run_id) -> dict or Exception

    def __call__(self, *args):
        if len(args) >= 2 and args[0] == "api" and args[1].startswith("repos/"):
            parts = args[1].split("/")
            if len(parts) == 6 and parts[3:5] == ["actions", "runs"]:
                repo = f"{parts[1]}/{parts[2]}"
                val = self.runs.get((repo, parts[5]))
                if isinstance(val, Exception):
                    raise val
                return val
        owner = name = number = None
        for i in range(len(args) - 1):
            if not isinstance(args[i], str) or not args[i].startswith("-"):
                continue
            val = args[i + 1] if isinstance(args[i + 1], str) else ""
            if val.startswith("owner="):
                owner = val[len("owner="):]
            elif val.startswith("name="):
                name = val[len("name="):]
            elif val.startswith("number="):
                number = val[len("number="):]
        repo = f"{owner}/{name}"
        default = {"name": self.default_branches.get(repo, "main")}
        if number is not None:
            node = self.prs.get((repo, int(number)))
            if node is None:
                return {"data": {"repository": None}}
            return {"data": {"repository": {"defaultBranchRef": default, "pullRequest": node}}}
        nodes = self.listings.get(repo)
        if nodes is None:
            return {"data": {"repository": None}}
        return {"data": {"repository": {"defaultBranchRef": default, "pullRequests": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}


THREE_CLEAN = {
    "acme/app": [
        pr_node(1, "fix: one", "aaaaaa1"),
        pr_node(2, "fix: two", "bbbbbb2"),
        pr_node(3, "fix: three", "cccccc3"),
    ],
}


class MergesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def add_product(self, name="app", repo="acme/app", mode=None, flow="pr", base=None):
        argv = ["release", "product", "add", name, "--repo", repo, "--flow", flow, "--project", name]
        if base:
            argv.extend(["--base", base])
        self.ok(*argv)
        if mode:
            self.ok("release", "product", "set", name, "--mode", mode)

    def add_batch_project(self, pid="factory-run"):
        self.ok("product", "set", "p1", "--name", "P1")
        self.ok("project", "add", pid, "--product", "p1", "--kind", "run", "--name", "Runs")

    def ask(self, fake):
        with mock.patch.object(sources, "gh_json", side_effect=fake):
            return run("merges", "ask")

    def answer(self, item_id, choice="a", note=""):
        store.write("answers.json", {item_id: {"choice": choice, "note": note, "at": "2026-11-19T08:10:00Z"}})

    def apply(self, fake, run_side_effect=None, dry=False):
        argv = ["merges", "apply"] + (["--dry-run"] if dry else [])
        with mock.patch.object(sources, "gh_json", side_effect=fake), \
             mock.patch.object(sources, "run", side_effect=run_side_effect) as mock_run:
            code, obj, err = run(*argv)
        return code, obj, err, mock_run

    def batch_results(self, item_id):
        return {r["number"]: r["result"] for r in store.read("merges.json", {})[item_id]["results"]}

    def last_update(self):
        return store.read_lines("updates/factory-run.jsonl")[-1]

    def _setup(self, products=None):
        """Register the products and the batch project once per test."""
        if getattr(self, "_set_up", False):
            return
        for name, repo, kwargs in (products or [("app", "acme/app", {})]):
            self.add_product(name, repo, **kwargs)
        self.add_batch_project()
        self._set_up = True

    def _file_batch(self, listings=None, products=None):
        """File one batch with the given listings; returns (item id, heads by number)."""
        self._setup(products)
        code, obj, err = self.ask(FakeGH(listings=listings or THREE_CLEAN))
        self.assertEqual(code, 0, err)
        self.assertTrue(obj["filed"], err)
        return obj["filed"], {p["number"]: p["head"] for p in obj["prs"]}

    @staticmethod
    def _check_all_ok(heads):
        return FakeGH(prs={("acme/app", n): pr_node(n, head=h) for n, h in heads.items()})

    # 1. 3 clean PRs and 1 without review give one item listing exactly the 3
    def test_ask_one_item_for_the_clean_prs_only(self):
        self.add_product()
        self.add_batch_project()
        long_title = "feat: " + "x" * 90
        fake = FakeGH(listings={"acme/app": [
            pr_node(1, "fix: one", "aaaaaa1"),
            pr_node(2, "fix: two", "bbbbbb2"),
            pr_node(3, long_title, "cccccc3"),
            pr_node(4, "fix: no review yet", "dddddd4", review=None),
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["filed"], "a1")
        self.assertEqual([p["number"] for p in obj["prs"]], [1, 2, 3])

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        item = box["items"][0]
        self.assertEqual(item["kind"], "action")
        self.assertEqual(item["from"], "merges")
        self.assertEqual(item["project"], "factory-run")
        self.assertEqual(item["title"], "Merge 3 review-clean PRs")
        self.assertEqual(item["reco"], "a")
        self.assertEqual(item["options"], [
            ["a", "Merge all listed (write 'skip #N' in the note to leave one out)"],
            ["b", "Not today"],
        ])
        self.assertEqual(item["context"].splitlines(), [
            "[acme/app#1](https://github.com/acme/app/pull/1) fix: one (head aaaaaa1)",
            "[acme/app#2](https://github.com/acme/app/pull/2) fix: two (head bbbbbb2)",
            f"[acme/app#3](https://github.com/acme/app/pull/3) {long_title[:70]} (head cccccc3)",
        ])

        batches = store.read("merges.json", {})
        self.assertEqual(list(batches), ["a1"])
        self.assertEqual(batches["a1"]["prs"], obj["prs"])
        self.assertEqual([p["head"] for p in batches["a1"]["prs"]], ["aaaaaa1", "bbbbbb2", "cccccc3"])

    # 2. a second ask while the batch is open files nothing
    def test_second_ask_while_batch_open_files_nothing(self):
        self._file_batch()
        code, obj, err = self.ask(FakeGH(listings=THREE_CLEAN))
        self.assertEqual(code, 0, err)
        self.assertIsNone(obj["filed"])
        self.assertEqual(obj["reason"], "a merge batch item is already open")
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(list(store.read("merges.json", {})), ["a1"])

    # 3. answer a merges all 3, each with --match-head-commit set to its stored head
    def test_answer_a_merges_all_on_stored_heads(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 0, err)
        self.assertEqual(mock_run.call_count, 3)
        self.assertEqual({tuple(c.args) for c in mock_run.call_args_list}, {
            ("gh", "pr", "merge", "1", "--repo", "acme/app", "--merge", "--match-head-commit", "aaaaaa1"),
            ("gh", "pr", "merge", "2", "--repo", "acme/app", "--merge", "--match-head-commit", "bbbbbb2"),
            ("gh", "pr", "merge", "3", "--repo", "acme/app", "--merge", "--match-head-commit", "cccccc3"),
        })

        batches = store.read("merges.json", {})
        self.assertEqual([r["result"] for r in batches[item_id]["results"]], ["merged", "merged", "merged"])
        self.assertEqual(batches[item_id]["answer"], "a")
        self.assertIn("appliedAt", batches[item_id])

        box = store.inbox()
        self.assertEqual(box["items"], [])
        self.assertEqual(box["resolved"][0]["id"], item_id)
        self.assertEqual(box["resolved"][0]["answer"]["choice"], "a")

        updates = store.read_lines("updates/factory-run.jsonl")
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["agent"], "merges")
        self.assertEqual(updates[0]["health"], "onTrack")
        self.assertIn("acme/app#1 merged", updates[0]["text"])
        self.assertIn("acme/app#3 merged", updates[0]["text"])

    # 4. a note "skip #2" leaves #2 alone
    def test_note_skip_leaves_that_pr_alone(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a", note="skip #2")

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 0, err)
        merged_numbers = {c.args[3] for c in mock_run.call_args_list}
        self.assertEqual(merged_numbers, {"1", "3"})
        self.assertEqual([r["result"] for r in store.read("merges.json", {})[item_id]["results"]],
                         ["merged", "skipped by owner", "merged"])

    # extra: every accepted skip form, on a batch of #12, #13 and #14
    def test_note_forms(self):
        listings = {"acme/app": [
            pr_node(12, "fix: twelve", "aaaaaa12"),
            pr_node(13, "fix: thirteen", "bbbbbb13"),
            pr_node(14, "fix: fourteen", "cccccc14"),
        ]}
        cases = [
            ("skip #12", {12}),
            ("skip: #12", {12}),
            ("skip PR #12", {12}),
            ("skip #12, #13", {12, 13}),
            ("skip #12 #13", {12, 13}),
            ("skip #12; skip #13", {12, 13}),
            ("skip #12 and #13", {12, 13}),
            ("skip #12\nskip #13", {12, 13}),
            ("Skip #12, and skip #13", {12, 13}),
        ]
        for note, skipped in cases:
            with self.subTest(note=note):
                item_id, heads = self._file_batch(listings)
                self.answer(item_id, "a", note=note)
                code, obj, err, mock_run = self.apply(FakeGH(
                    prs={("acme/app", n): pr_node(n, head=h) for n, h in heads.items()}))
                self.assertEqual(code, 0, err)
                self.assertEqual({c.args[3] for c in mock_run.call_args_list},
                                 {str(n) for n in heads if n not in skipped})
                results = self.batch_results(item_id)
                for n in heads:
                    self.assertEqual(results[n], "skipped by owner" if n in skipped else "merged")

    # extra: "skip owner/repo#N" skips only that repo's PR
    def test_note_skip_repo_qualified(self):
        item_id, _heads = self._file_batch(
            listings={"acme/app": [pr_node(5, "fix: five", "aaaaaa5"),
                                   pr_node(6, "fix: six", "bbbbbb6")],
                      "acme/other": [pr_node(5, "fix: other five", "cccccc5")]},
            products=[("app", "acme/app", {}), ("other", "acme/other", {})])
        self.answer(item_id, "a", note="skip acme/app#5")

        fake = FakeGH(prs={("acme/app", 5): pr_node(5, head="aaaaaa5"),
                           ("acme/app", 6): pr_node(6, head="bbbbbb6"),
                           ("acme/other", 5): pr_node(5, head="cccccc5")})
        code, obj, err, mock_run = self.apply(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual({(c.args[5], c.args[3]) for c in mock_run.call_args_list},
                         {("acme/app", "6"), ("acme/other", "5")})
        results = {(r["repo"], r["number"]): r["result"]
                   for r in store.read("merges.json", {})[item_id]["results"]}
        self.assertEqual(results[("acme/app", 5)], "skipped by owner")
        self.assertEqual(results[("acme/app", 6)], "merged")
        self.assertEqual(results[("acme/other", 5)], "merged")

    # 5. a moved head is not merged and records the reason
    def test_moved_head_not_merged_with_reason(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")
        heads[2] = "moved99"  # PR #2's head moved after the batch was filed

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 1, err)  # a PR came back not merged: cron logs show it
        merged_numbers = {c.args[3] for c in mock_run.call_args_list}
        self.assertEqual(merged_numbers, {"1", "3"})
        results = self.batch_results(item_id)
        self.assertEqual(results[2], "not merged: head moved since the batch was filed")
        self.assertEqual(results[1], "merged")
        self.assertEqual(results[3], "merged")
        self.assertEqual(self.last_update()["health"], "atRisk")

    # 6. answer b merges nothing
    def test_answer_b_merges_nothing(self):
        item_id, _heads = self._file_batch()
        self.answer(item_id, "b")

        code, obj, err, mock_run = self.apply(FakeGH(prs={}))
        self.assertEqual(code, 0, err)
        mock_run.assert_not_called()
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(store.read("merges.json", {}), {})

    # 7. one gh failure still lets the others merge
    def test_one_gh_failure_merges_the_others(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")

        def failing_run(*args):
            if args[:3] == ("gh", "pr", "merge") and args[3] == "2":
                raise Exception("gh failed:boom")
            return ""

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads), run_side_effect=failing_run)
        self.assertEqual(code, 1, err)
        self.assertEqual(mock_run.call_count, 3)
        results = self.batch_results(item_id)
        self.assertEqual(results[1], "merged")
        self.assertEqual(results[3], "merged")
        self.assertIn("gh failed:boom", results[2])
        self.assertTrue(results[2].startswith("not merged: "))
        self.assertEqual(self.last_update()["health"], "atRisk")

    # 8. a PR with its own open merge ask is not listed
    def test_pr_with_own_merge_ask_not_listed(self):
        self.add_product()
        self.add_batch_project()
        store.add_ask_item("factory-run", "urgent", "Merge acme/app#4 to develop first?",
                           "Merge ask", "", [["a", "Yes"], ["b", "No"]], "a", "one gate", "dev", None)
        fake = FakeGH(listings={"acme/app": [
            pr_node(1, "fix: one", "aaaaaa1"),
            pr_node(4, "fix: four", "dddddd4"),
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [1])

    # extra: an ask for #123 does not hide #1 (the number must match exactly)
    def test_own_merge_ask_number_matches_exactly(self):
        self.add_product()
        self.add_batch_project()
        store.add_ask_item("factory-run", "urgent", "Merge acme/app#123 to develop first?",
                           "Merge ask", "", [["a", "Yes"], ["b", "No"]], "a", "one gate", "dev", None)
        fake = FakeGH(listings={"acme/app": [
            pr_node(1, "fix: one", "aaaaaa1"),
            pr_node(123, "fix: long", "eeeeee1"),
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [1])  # #1 is not hidden by #123

    # 9. the batch covers only what nothing else merges
    def test_scope_only_what_nothing_else_merges(self):
        self.add_product("app", "acme/app")                          # shadow, pr flow: covered, base develop
        self.add_product("livepr", "acme/livepr", mode="live")       # live, pr flow: the queue merges it
        self.add_product("livefac", "acme/livefac", mode="live", flow="factory", base="main")
        self.add_product("shadowfac", "acme/shadowfac", flow="factory", base="main")
        self.add_batch_project()
        fake = FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/livepr": [pr_node(9, "fix: nine", "iiiiii9")],
            "acme/livefac": [pr_node(5, "fix: five", "eeeeee5", base="main")],
            "acme/shadowfac": [pr_node(7, "fix: seven", "gggggg7", base="main")],
        })
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["repo"], p["number"]) for p in obj["prs"]],
                         [("acme/app", 1), ("acme/livefac", 5), ("acme/shadowfac", 7)])

    # 10. a product that moved into the queue's scope since the batch was filed is left to it
    def test_product_moved_to_live_pr_flow_left_to_the_queue(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")
        self.ok("release", "product", "set", "app", "--mode", "live")

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 1, err)
        mock_run.assert_not_called()
        self.assertEqual(set(self.batch_results(item_id).values()),
                         {"not merged: the develop queue merges this product now"})
        self.assertEqual(self.last_update()["health"], "atRisk")

    # 11. a paused product is not listed
    def test_paused_product_not_listed(self):
        self._setup(products=[("app", "acme/app", {}), ("other", "acme/other", {})])
        self.ok("release", "pause", "app")
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/other": [pr_node(2, "fix: two", "bbbbbb2")],
        }))
        self.assertEqual(code, 0, err)
        self.assertEqual([p["repo"] for p in obj["prs"]], ["acme/other"])

    # extra: a globally paused (*) product leaves nothing listed either
    def test_globally_paused_nothing_listed(self):
        self._setup(products=[("app", "acme/app", {}), ("other", "acme/other", {})])
        self.ok("release", "pause")  # the global *
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/other": [pr_node(2, "fix: two", "bbbbbb2")],
        }))
        self.assertEqual(code, 0, err)
        self.assertEqual(obj["prs"], [])

    # 12. a held product is not listed
    def test_held_product_not_listed(self):
        self._setup(products=[("app", "acme/app", {}), ("other", "acme/other", {})])
        self.ok("release", "record", "app", "rolled-back", "--note", "db leak")
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/other": [pr_node(2, "fix: two", "bbbbbb2")],
        }))
        self.assertEqual(code, 0, err)
        self.assertEqual([p["repo"] for p in obj["prs"]], ["acme/other"])

    # 13. a paused product is refused at apply
    def test_paused_product_refused_at_apply(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")
        self.ok("release", "pause", "app")

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 1, err)
        mock_run.assert_not_called()
        self.assertEqual(set(self.batch_results(item_id).values()),
                         {"not merged: product app is paused"})
        self.assertEqual(self.last_update()["health"], "atRisk")

    # extra: a held product is refused at apply
    def test_held_product_refused_at_apply(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")
        self.ok("release", "record", "app", "rolled-back", "--note", "db leak")

        code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
        self.assertEqual(code, 1, err)
        mock_run.assert_not_called()
        self.assertEqual(set(self.batch_results(item_id).values()),
                         {"not merged: product app is on hold (db leak)"})
        self.assertEqual(self.last_update()["health"], "atRisk")

    # 14. a release PR is not listed
    def test_release_pr_not_listed(self):
        self._setup()
        fake = FakeGH(listings={"acme/app": [
            pr_node(1, "release: cut 1.8.0", "aaaaaa1"),
            pr_node(2, "fix: two", "bbbbbb2", head_ref="release/1.8.0"),
            pr_node(3, "fix: hotfix", "cccccc3", head_ref="hotfix/db-leak"),
            pr_node(4, "fix: four", "dddddd4"),
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [4])

    # 15. a PR on the wrong base is not listed
    def test_wrong_base_not_listed(self):
        self._setup()
        fake = FakeGH(listings={"acme/app": [
            pr_node(1, "fix: one", "aaaaaa1", base="main"),
            pr_node(2, "fix: two", "bbbbbb2"),
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [2])

    def test_a_skip_of_a_number_not_in_the_batch_merges_nothing(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a", note="skip #21")  # a typo for one of the listed PRs
        fake = FakeGH(prs={("acme/app", n): pr_node(n, head=heads[n]) for n in heads})
        code, obj, err, mock_run = self.apply(fake)
        self.assertEqual(mock_run.call_count, 0)
        self.assertTrue(all("note not understood" in r and "#21" in r for r in self.batch_results(item_id).values()))

    def test_a_shadow_product_on_another_base_is_batched_on_that_base(self):
        # registered with --base main: its PRs into main keep a merge path (agents no longer ask per PR)
        self._setup([("app", "acme/app", {"base": "main"})])
        fake = FakeGH(listings={"acme/app": [
            pr_node(9, "fix: nine", "ccccccc9", base="main"),
            pr_node(10, "fix: ten", "ddddddd0"),  # into develop: not this product's base
        ]})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [9])

    # 16. a release PR and a wrong base are refused at apply
    def test_apply_refuses_release_pr_and_wrong_base(self):
        item_id, heads = self._file_batch()
        self.answer(item_id, "a")
        fake = FakeGH(prs={
            ("acme/app", 1): pr_node(1, head=heads[1]),
            ("acme/app", 2): pr_node(2, head=heads[2], head_ref="release/1.8.0"),
            ("acme/app", 3): pr_node(3, head=heads[3], base="main"),
        })
        code, obj, err, mock_run = self.apply(fake)
        self.assertEqual(code, 1, err)
        self.assertEqual({c.args[3] for c in mock_run.call_args_list}, {"1"})
        results = self.batch_results(item_id)
        self.assertEqual(results[1], "merged")
        self.assertEqual(results[2], "not merged: release PR in flight (the release manager ships it)")
        self.assertEqual(results[3], "not merged: base is main, not develop")
        self.assertEqual(self.last_update()["health"], "atRisk")

    # 17. a note nothing understands merges nothing and records why
    def test_note_not_understood_merges_nothing(self):
        for note in ["only #3", "don't merge #4", "no", "Skip all"]:
            with self.subTest(note=note):
                item_id, heads = self._file_batch()
                self.answer(item_id, "a", note=note)
                code, obj, err, mock_run = self.apply(self._check_all_ok(heads))
                self.assertEqual(code, 1, err)
                mock_run.assert_not_called()
                why = f"not merged: note not understood: {note}"
                self.assertEqual(set(self.batch_results(item_id).values()), {why})
                self.assertEqual(self.last_update()["health"], "atRisk")
                self.assertIn("note not understood", self.last_update()["text"])

    # 18. ask exits 1 when a repo could not be read, and still files for the readable ones
    def test_ask_exit_1_when_a_repo_cannot_be_read(self):
        self._setup(products=[("app", "acme/app", {}), ("down", "acme/down", {})])
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            # acme/down has no listing: gh cannot read it
        }))
        self.assertEqual(code, 1, err)
        self.assertEqual(obj["filed"], "a1")
        self.assertEqual([p["repo"] for p in obj["prs"]], ["acme/app"])
        self.assertEqual(len(obj["errors"]), 1)
        self.assertIn("acme/down", obj["errors"][0])

    # 19. dry runs write nothing and merge nothing
    def test_dry_runs_write_nothing_and_merge_nothing(self):
        self._setup()

        with mock.patch.object(sources, "gh_json", side_effect=FakeGH(listings=THREE_CLEAN)):
            code, obj, err = run("merges", "ask", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertTrue(obj["dry_run"])
        self.assertEqual([p["number"] for p in obj["prs"]], [1, 2, 3])
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(store.read("merges.json", {}), {})

        with mock.patch.object(sources, "gh_json", side_effect=FakeGH(listings=THREE_CLEAN)):
            self.ok("merges", "ask")
        self.answer("a1", "a")
        heads = {1: "aaaaaa1", 2: "bbbbbb2", 3: "cccccc3"}
        code, obj, err, mock_run = self.apply(self._check_all_ok(heads), dry=True)
        self.assertEqual(code, 0, err)
        mock_run.assert_not_called()
        self.assertEqual(len(store.inbox()["items"]), 1)  # the item is still open
        self.assertNotIn("results", store.read("merges.json", {})["a1"])
        self.assertFalse(os.path.exists(store.path("updates/factory-run.jsonl")))

    # extra: config merges.repos joins the batch on its default branch, and
    # merges.project sets the item's project; the config repo merges on apply
    def test_merges_repos_default_branch_and_project_config(self):
        self._setup()
        self.ok("config", "set", "merges.repos", "--as-json", '["acme/other"]')
        self.ok("config", "set", "merges.project", "custom-run")
        self.ok("project", "add", "custom-run", "--product", "p1", "--kind", "run", "--name", "Runs 2")
        fake = FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/other": [pr_node(7, "fix: seven", "gggggg7", base="main"),
                           pr_node(8, "fix: eight", "hhhhhh8", base="trunk")],
        }, default_branches={"acme/other": "trunk"})
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["repo"], p["number"]) for p in obj["prs"]], [("acme/app", 1), ("acme/other", 8)])
        item = store.inbox()["items"][0]
        self.assertEqual(item["project"], "custom-run")
        self.assertEqual(item["context"].splitlines()[1], "[acme/other#8](https://github.com/acme/other/pull/8) fix: eight (head hhhhhh8)")

        self.answer("a1", "a")
        check = FakeGH(prs={("acme/app", 1): pr_node(1, head="aaaaaa1"),
                            ("acme/other", 8): pr_node(8, head="hhhhhh8", base="trunk")},
                       default_branches={"acme/other": "trunk"})
        code, obj, err, mock_run = self.apply(check)
        self.assertEqual(code, 0, err)
        self.assertEqual({(c.args[5], c.args[3]) for c in mock_run.call_args_list},
                         {("acme/app", "1"), ("acme/other", "8")})
        results = {(r["repo"], r["number"]): r["result"]
                   for r in store.read("merges.json", {})["a1"]["results"]}
        self.assertEqual(results[("acme/app", 1)], "merged")
        self.assertEqual(results[("acme/other", 8)], "merged")

    # extra: a merges.repos entry that is a product's repo follows the product's rule
    def test_config_repo_of_a_product_not_double_covered(self):
        self._setup(products=[("app", "acme/app", {"mode": "live"})])  # live, pr flow: the queue merges it
        self.ok("config", "set", "merges.repos", "--as-json", '["acme/app", "ACME/APP", "acme/other"]')
        fake = FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1")],
            "acme/other": [pr_node(7, "fix: seven", "gggggg7", base="main")],
        })
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["repo"], p["number"]) for p in obj["prs"]], [("acme/other", 7)])

    def test_ci_creators_config_enforced_in_ask_and_apply(self):
        self._setup(products=[("app", "acme/app", {}), ("other", "acme/other", {})])

        # Unconfigured repo keeps today's behavior even when posted by a non-bot login
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [pr_node(1, "fix: one", "aaaaaa1", review_creator="alice")],
            "acme/other": [pr_node(2, "fix: two", "bbbbbb2", review_creator="alice")],
        }))
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["repo"], p["number"]) for p in obj["prs"]], [("acme/app", 1), ("acme/other", 2)])

        # Reset open batch and configure review.ci_creators for acme/app only
        store.resolve_item(obj["filed"])
        self.ok("config", "set", "review.ci_creators", "--as-json", '{"acme/app": ["github-actions[bot]"]}')

        good_url = "https://github.com/acme/app/actions/runs/100"
        bad_event_url = "https://github.com/acme/app/actions/runs/101"
        bad_path_url = "https://github.com/acme/app/actions/runs/102"
        bad_pr_url = "https://github.com/acme/app/actions/runs/103"
        bad_sha_url = "https://github.com/acme/app/actions/runs/104"
        err_url = "https://github.com/acme/app/actions/runs/105"

        runs = {
            ("acme/app", "100"): {
                "status": "completed", "conclusion": "success", "event": "pull_request_target",
                "path": ".github/workflows/review.yml",
                "pull_requests": [{"number": 2, "head": {"sha": "bbbbbb2"}}],
            },
            ("acme/app", "101"): {
                "event": "pull_request",
                "path": ".github/workflows/review.yml",
                "pull_requests": [{"number": 11, "head": {"sha": "eeeeee1"}}],
            },
            ("acme/app", "102"): {
                "status": "completed", "conclusion": "success", "event": "pull_request_target",
                "path": ".github/workflows/other.yml",
                "pull_requests": [{"number": 12, "head": {"sha": "eeeeee2"}}],
            },
            ("acme/app", "103"): {
                "status": "completed", "conclusion": "success", "event": "pull_request_target",
                "path": ".github/workflows/review.yml",
                "pull_requests": [{"number": 999, "head": {"sha": "eeeeee3"}}],
            },
            ("acme/app", "104"): {
                "status": "completed", "conclusion": "success", "event": "pull_request_target",
                "path": ".github/workflows/review.yml",
                "pull_requests": [{"number": 14, "head": {"sha": "wrong-sha"}}],
            },
            ("acme/app", "105"): store.FactoryError("gh api failed"),
        }

        code, obj, err = self.ask(FakeGH(
            listings={
                "acme/app": [
                    pr_node(1, "fix: from agent", "aaaaaa1", review_creator="alice", review_target_url=good_url),
                    pr_node(2, "fix: from ci", "bbbbbb2", review_creator="github-actions[bot]", review_target_url=good_url),
                    pr_node(11, "fix: wrong event", "eeeeee1", review_creator="github-actions[bot]", review_target_url=bad_event_url),
                    pr_node(12, "fix: wrong path", "eeeeee2", review_creator="github-actions[bot]", review_target_url=bad_path_url),
                    pr_node(13, "fix: wrong pr", "eeeeee3", review_creator="github-actions[bot]", review_target_url=bad_pr_url),
                    pr_node(14, "fix: wrong sha", "eeeeee4", review_creator="github-actions[bot]", review_target_url=bad_sha_url),
                    pr_node(15, "fix: api err", "eeeeee5", review_creator="github-actions[bot]", review_target_url=err_url),
                    pr_node(16, "fix: other repo url", "eeeeee6", review_creator="github-actions[bot]",
                            review_target_url="https://github.com/acme/other/actions/runs/100"),
                    pr_node(17, "fix: bad url", "eeeeee7", review_creator="github-actions[bot]",
                            review_target_url="https://github.com/acme/app/actions/runs/100?x=1"),
                ],
                "acme/other": [
                    pr_node(3, "fix: unconfigured", "cccccc3", review_creator="alice"),
                ],
            },
            runs=runs,
        ))
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["repo"], p["number"]) for p in obj["prs"]], [("acme/app", 2), ("acme/other", 3)])

        # If a PR had CI review when filed, but at apply time has an untrusted status, apply refuses it
        self.answer(obj["filed"], "a")
        check = FakeGH(
            prs={
                ("acme/app", 2): pr_node(2, head="bbbbbb2", review_creator="alice", review_target_url=good_url),
                ("acme/other", 3): pr_node(3, head="cccccc3", review_creator="alice"),
            },
            runs=runs,
        )
        code, _, err, mock_run = self.apply(check)
        self.assertEqual(code, 1, err)
        self.assertEqual(mock_run.call_count, 1)
        self.assertEqual(mock_run.call_args_list[0].args[5], "acme/other")
        results = {(r["repo"], r["number"]): r["result"]
                   for r in store.read("merges.json", {})[obj["filed"]]["results"]}
        self.assertEqual(
            results[("acme/app", 2)],
            "not merged: factory/review is not from the CI review run for this head",
        )
        self.assertEqual(results[("acme/other", 3)], "merged")

    def test_retargeted_pr_refused_in_ask_and_apply(self):
        self._setup(products=[("app", "acme/app", {})])
        code, obj, err = self.ask(FakeGH(listings={
            "acme/app": [
                pr_node(1, "fix: retargeted", "aaaaaa1", base="develop",
                        review_description="base:feat/stack; clean: 0 nits"),
                pr_node(2, "fix: same base", "bbbbbb2", base="develop",
                        review_description="base:develop; clean: 0 nits"),
            ],
        }))
        self.assertEqual(code, 0, err)
        self.assertEqual([p["number"] for p in obj["prs"]], [2])
        self.answer(obj["filed"], "a")
        code, _, err, mock_run = self.apply(FakeGH(prs={
            ("acme/app", 2): pr_node(2, head="bbbbbb2", base="develop",
                                     review_description="base:feat/stack; clean: 0 nits"),
        }))
        self.assertEqual(code, 1, err)
        mock_run.assert_not_called()
        res = store.read("merges.json", {})[obj["filed"]]["results"][0]["result"]
        self.assertIn("re-run the review", res.lower())

    def test_hostile_pr_title_links_are_stripped(self):
        self._setup()
        fake = FakeGH(listings={
            "acme/app": [pr_node(9, "fix: [evil](https://evil.example/x) foohttps://evil.example/y", "aaaaaa9")],
        })
        code, obj, err = self.ask(fake)
        self.assertEqual(code, 0, err)
        item = store.inbox()["items"][0]
        self.assertIn("[acme/app#9](https://github.com/acme/app/pull/9)", item["context"])
        self.assertNotIn("evil.example", item["context"])
        self.assertIn("[url]", item["context"])

    def test_wanted_base_across_all_flows_replaces_batch_base(self):
        from factory import queue
        self.assertFalse(hasattr(merges, "_batch_base"))
        for flow, base, expected in [
            ("factory", None, "main"),
            ("factory", "", "main"),
            ("factory", "trunk", "trunk"),
            ("pr", None, "develop"),
            ("pr", "", "develop"),
            ("pr", "main", "main"),
            ("release-branch", None, "develop"),
            ("release-branch", "main", "main"),
        ]:
            prod = {"flow": flow} if base is None else {"flow": flow, "base": base}
            self.assertEqual(queue.wanted_base(prod), expected, prod)


if __name__ == "__main__":
    unittest.main()
