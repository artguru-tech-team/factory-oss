import contextlib
import fcntl
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import autopilot, cli, config, feature, runner, serve, store
from factory.store import FactoryError


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class FakeRunnerState:
    def __init__(self, acquire_lock=False):
        self.seq = 0
        self.launched = []
        self.sent = []
        self.statuses = {}
        self.acquire_lock = acquire_lock

    def next_id(self):
        self.seq += 1
        return f"fake-run-{self.seq}"


def make_fake_runner(state, accept_cwd=True):
    if accept_cwd:
        class FakeRunner:
            name = "fake"

            def launch(self, brief, title, cwd=None):
                if state.acquire_lock:
                    with store.lock():
                        pass
                rid = state.next_id()
                state.launched.append({"id": rid, "brief": brief, "title": title, "cwd": cwd})
                state.statuses[rid] = "running"
                return rid

            def status(self, run_id):
                if state.acquire_lock:
                    with store.lock():
                        pass
                return state.statuses.get(run_id, "running")

            def send(self, run_id, text, kind="message", label=None):
                if state.acquire_lock:
                    with store.lock():
                        pass
                state.sent.append({"run_id": run_id, "text": text, "kind": kind, "label": label})
                state.statuses[run_id] = "running"
                return {"id": f"{run_id}-msg", "state": "sent"}
    else:
        class FakeRunner:
            name = "fake"

            def launch(self, brief, title):
                if state.acquire_lock:
                    with store.lock():
                        pass
                rid = state.next_id()
                state.launched.append({"id": rid, "brief": brief, "title": title})
                state.statuses[rid] = "running"
                return rid

            def status(self, run_id):
                if state.acquire_lock:
                    with store.lock():
                        pass
                return state.statuses.get(run_id, "running")

            def send(self, run_id, text, kind="message", label=None):
                if state.acquire_lock:
                    with store.lock():
                        pass
                state.sent.append({"run_id": run_id, "text": text, "kind": kind, "label": label})
                state.statuses[run_id] = "running"
                return {"id": f"{run_id}-msg", "state": "sent"}

    return FakeRunner


class FeatureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {
                "FACTORY_HOME": self.tmp.name,
                "FACTORY_T3_DB": os.path.join(self.tmp.name, "no-t3.sqlite"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)

        self.runner_state = FakeRunnerState()
        self.backends = mock.patch.dict(runner.BACKENDS, {"fake": make_fake_runner(self.runner_state)})
        self.backends.start()
        self.addCleanup(self.backends.stop)
        config.set_value("runner.backend", "fake")

        self.ok("product", "set", "app", "--name", "App", "--repo", "acme/app")
        self.ok("project", "add", "p1", "--product", "app", "--kind", "build", "--name", "Feature Work")
        self.ok("plan", "phase", "p1", "Build", "--total", "2", "--start", "2026-10-01", "--due", "2026-10-15")

    def ok(self, *argv):
        code, obj, err = run_cli(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, _, err = run_cli(*argv)
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        return err

    def _add_proto(self, feature_arg, status="waiting", reason=None):
        html = os.path.join(self.tmp.name, "proto.html")
        with open(html, "w", encoding="utf-8") as f:
            f.write("<!doctype html><html><body>proto</body></html>")
        res = self.ok(
            "proto", "add", "--product", "app", "--feature", feature_arg,
            "--file", html, "--look-at", "layout", "--project", "p1",
        )
        if status != "waiting" or reason:
            with store.lock():
                protos = store.protos()
                p = store.find_proto(protos, res["id"])
                p["versions"][0]["status"] = status
                if reason:
                    p["versions"][0]["sent_back_reason"] = reason
                store.save_protos(protos)
        return res["id"]

    def test_create_validation_and_cwd_signature(self):
        # Hidden project refused (a loop with no baseline or target)
        self.ok("project", "add", "hidden-p", "--product", "app", "--kind", "loop", "--name", "Hidden")
        err = self.fails("feature", "Add search", "--repo", "acme/app", "--project", "hidden-p")
        self.assertIn("hidden", err)

        # Unknown project refused
        self.assertIn("no project", self.fails("feature", "Add search", "--repo", "acme/app", "--project", "missing"))

        # Bad repo refused
        for bad in ("noslash", "a/b/c", "../app", "acme/"):
            self.assertIn("bad --repo", self.fails("feature", "Add search", "--repo", bad, "--project", "p1"))

        # Valid create prints id in text mode and passes cwd when accepted
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["feature", "Add dark mode", "--repo", "acme/app", "--project", "p1"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(out.getvalue().strip(), "f1")

        rec = self.ok("feature", "show", "f1")
        self.assertEqual(rec["id"], "f1")
        self.assertEqual(rec["product"], "app")
        self.assertEqual(rec["at"], 1)
        self.assertEqual(rec["cur"], "run")
        self.assertEqual(rec["rev"], 0)
        self.assertTrue(os.path.isdir(store.path("work", "f1")))
        self.assertEqual(self.runner_state.launched[0]["cwd"], store.path("work", "f1"))
        self.assertIn("factory-prototyper", self.runner_state.launched[0]["brief"])
        self.assertIn("factory-policies", self.runner_state.launched[0]["brief"])
        self.assertIn("https://github.com/acme/app", self.runner_state.launched[0]["brief"])
        self.assertIn('--feature "f1 Add dark mode"', self.runner_state.launched[0]["brief"])

        # Backend whose launch() does not accept cwd must not receive cwd
        with mock.patch.dict(runner.BACKENDS, {"fake": make_fake_runner(self.runner_state, accept_cwd=False)}):
            rec2 = self.ok("feature", "Add export", "--repo", "acme/app", "--project", "p1")
        self.assertEqual(rec2["id"], "f2")
        self.assertNotIn("cwd", self.runner_state.launched[1])

        # List with and without --project
        listed = self.ok("feature", "list", "--project", "p1")
        self.assertEqual([r["id"] for r in listed], ["f1", "f2"])
        self.assertEqual(self.ok("feature", "list", "--project", "other"), [])

    def test_happy_path_idea_to_released(self):
        rec = self.ok("feature", "Add dark mode toggle", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]

        # Running with no proto: advance does nothing
        res = self.ok("feature", "advance", fid)
        self.assertEqual(res["action"], "none")
        self.assertEqual(self.ok("feature", "show", fid)["at"], 1)

        # Prototype added in waiting -> advances to stage 2 (validated) and files validate ask
        proto_id = self._add_proto(f"{fid} Add dark mode toggle")
        res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 2)
        self.assertEqual(res["cur"], "wait")

        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["proto_id"], proto_id)
        self.assertIn("proto", rec["took"])
        validate_ask_id = rec["ask_id"]
        self.assertTrue(validate_ask_id)
        inbox_item = next(x for x in store.inbox()["items"] if x["id"] == validate_ask_id)
        self.assertEqual(inbox_item["from"], "feature")
        self.assertEqual(inbox_item["kind"], "action")
        self.assertEqual(inbox_item["title"], 'Validate the prototype of "Add dark mode toggle"')
        self.assertEqual(inbox_item["options"], [["a", "Validated in Prototypes"], ["b", "Sent back"]])
        self.assertIn(proto_id, inbox_item["context"])
        self.assertIn("factory serve", inbox_item["context"])

        # While proto is still waiting, advance does nothing
        self.assertEqual(self.ok("feature", "advance", fid)["action"], "none")

        # Validate the prototype -> resolves ask, records own["validated"], launches builder, at=3
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, proto_id)["versions"][0]["status"] = "validated"
            store.save_protos(protos)

        res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 3)
        self.assertEqual(res["cur"], "run")
        rec = self.ok("feature", "show", fid)
        self.assertIsNone(rec["ask_id"])
        self.assertIn("validated", rec["own"])
        self.assertFalse(any(x["id"] == validate_ask_id for x in store.inbox()["items"]))
        self.assertTrue(any(x["id"] == validate_ask_id for x in store.inbox()["resolved"]))
        builder_run = rec["run_id"]
        self.assertIn("factory-builder", self.runner_state.launched[-1]["brief"])
        self.assertIn(f"factory proto show {proto_id}", self.runner_state.launched[-1]["brief"])
        self.assertIn(f"factory/feat/{fid}", self.runner_state.launched[-1]["brief"])

        # Builder done -> gh pr list finds PR #42 -> launches reviewer, at=4
        self.runner_state.statuses[builder_run] = "done"
        gh_calls = []

        def fake_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "list"):
                return json.dumps([{
                    "number": 42,
                    "headRefOid": "sha-head-1",
                    "headRepositoryOwner": {"login": "acme"},
                }])
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-head-1"})
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN",
                    "isDraft": False,
                    "headRefOid": "sha-head-1",
                    "baseRefName": "main",
                    "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                    "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and args[1] == "repos/acme/app/commits/sha-head-1/statuses":
                return json.dumps([
                    {
                        "context": "factory/review", "state": "success",
                        "creator": {"login": "bot-reviewer"}, "created_at": "2026-11-29T10:05:00Z",
                    },
                    {
                        "context": "factory/review", "state": "failure",
                        "creator": {"login": "bot-reviewer"}, "created_at": "2026-11-29T10:00:00Z",
                    },
                ])
            if args[:2] == ("api", "user"):
                return "bot-reviewer\n"
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({
                    "mergeCommit": {"oid": "merge-sha-999"},
                    "title": "feat: dark mode toggle",
                    "body": "Adds the dark mode toggle from proto.",
                })
            if args[:2] == ("release", "view"):
                raise FactoryError("gh release failed: release not found")
            if args[:2] == ("release", "create"):
                return "https://github.com/acme/app/releases/tag/feature-f1\n"
            raise AssertionError(f"unexpected gh args: {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 4)
        self.assertEqual(res["cur"], "run")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["pr"], 42)
        self.assertIn("built", rec["took"])
        reviewer_run = rec["run_id"]
        self.assertIn("factory-reviewer", self.runner_state.launched[-1]["brief"])
        self.assertIn("PR #42", self.runner_state.launched[-1]["brief"])

        # Reviewer done -> status clean -> transitions 5 (pr) -> 6 (released, wait) + files merge ask
        self.runner_state.statuses[reviewer_run] = "done"
        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 6)
        self.assertEqual(res["cur"], "wait")
        rec = self.ok("feature", "show", fid)
        self.assertIn("reviewed", rec["took"])
        self.assertIn("pr", [h["stage"] for h in rec["history"]])
        self.assertEqual(rec["history"][-1]["stage"], "released")
        merge_ask_id = rec["ask_id"]
        merge_item = next(x for x in store.inbox()["items"] if x["id"] == merge_ask_id)
        self.assertEqual(merge_item["title"], "Merge PR #42: Add dark mode toggle")
        self.assertEqual(merge_item["options"], [["merge", "Merge"], ["notnow", "Not now"]])
        self.assertEqual(merge_item["from"], "feature")

        # Owner answers "merge" -> re-check status, merge, create release, resolve ask, at=7, cur=done
        with store.lock():
            store.write("answers.json", {merge_ask_id: {"choice": "merge", "at": store.now_iso()}})

        gh_calls.clear()
        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 7)
        self.assertEqual(res["cur"], "done")
        rec = self.ok("feature", "show", fid)
        self.assertTrue(rec["merged"])
        self.assertEqual(rec["release"], "https://github.com/acme/app/releases/tag/feature-f1")
        self.assertIsNone(rec["ask_id"])
        self.assertIn("released", rec["own"])
        self.assertTrue(any(x["id"] == merge_ask_id for x in store.inbox()["resolved"]))

        self.assertIn(
            ("pr", "merge", "42", "-R", "acme/app", "--squash", "--delete-branch", "--match-head-commit", "sha-head-1"),
            gh_calls,
        )
        self.assertIn(
            (
                "release", "create", "feature-f1", "-R", "acme/app",
                "--target", "merge-sha-999",
                "--title", "Add dark mode toggle",
                "--notes", "feat: dark mode toggle\n\nAdds the dark mode toggle from proto.",
            ),
            gh_calls,
        )

    def test_a_decision_made_before_the_next_advance_is_not_lost(self):
        fid = self.ok("feature", "Add filters", "--repo", "acme/app", "--project", "p1")["id"]
        pid = self._add_proto(f"{fid} Add filters", status="sent-back", reason="too dense")
        self.runner_state.statuses[self.ok("feature", "show", fid)["run_id"]] = "done"
        self.assertEqual(self.ok("feature", "advance", fid)["at"], 2)
        rec = self.ok("feature", "show", fid)
        self.assertEqual((rec["proto_id"], rec["ask_id"], store.inbox()["items"]), (pid, None, []))
        self.assertEqual(self.ok("feature", "advance", fid)["action"], "sent-back")
        self.assertIn("too dense", self.runner_state.sent[-1]["text"])
        # v1 stays sent-back until the prototyper adds v2: that send-back is acted on once
        self.runner_state.statuses[self.ok("feature", "show", fid)["run_id"]] = "running"
        self.assertEqual(self.ok("feature", "advance", fid)["action"], "none")
        self._add_proto(f"{fid} Add filters", status="validated")
        self.assertEqual(self.ok("feature", "advance", fid)["at"], 2)
        self.assertEqual(self.ok("feature", "advance", fid)["at"], 3)

    def test_retry_with_the_version_there_launches_no_second_prototyper(self):
        fid = self.ok("feature", "Add filters", "--repo", "acme/app", "--project", "p1")["id"]
        self._add_proto(f"{fid} Add filters", status="sent-back", reason="too dense")
        rec = store.read(f"features/{fid}.json", None)
        store.write(f"features/{fid}.json", {**rec, "cur": "fail", "fail_kind": "outcome", "msg": "prototyper run failed"})
        before = len(self.runner_state.launched)
        self.ok("feature", "retry", fid)
        self.assertEqual(len(self.runner_state.launched), before)
        self.assertEqual(self.ok("feature", "advance", fid)["at"], 2)

    def test_sent_back_loops_to_proto_with_rev_1(self):
        rec = self.ok("feature", "Add filters", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        run_id = rec["run_id"]
        proto_id = self._add_proto(f"{fid} Add filters")
        self.ok("feature", "advance", fid)

        with store.lock():
            protos = store.protos()
            store.find_proto(protos, proto_id)["versions"][0]["status"] = "sent-back"
            store.find_proto(protos, proto_id)["versions"][0]["sent_back_reason"] = "Make filter chips clearer"
            store.save_protos(protos)

        # Prototyper run is done -> uses runner.send()
        self.runner_state.statuses[run_id] = "done"
        res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 1)
        self.assertEqual(res["cur"], "run")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["rev"], 1)
        self.assertIsNone(rec["ask_id"])
        self.assertEqual(len(self.runner_state.sent), 1)
        self.assertEqual(self.runner_state.sent[0]["run_id"], run_id)
        self.assertIn("Make filter chips clearer", self.runner_state.sent[0]["text"])

        # If sent back again while prototyper is running -> launches a new run
        self._add_proto(f"{fid} Add filters")
        self.ok("feature", "advance", fid)
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, proto_id)["versions"][0]["status"] = "sent-back"
            store.find_proto(protos, proto_id)["versions"][0]["sent_back_reason"] = "Still too small"
            store.save_protos(protos)
        self.runner_state.statuses[run_id] = "running"
        launches_before = len(self.runner_state.launched)
        self.ok("feature", "advance", fid)
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["rev"], 2)
        self.assertEqual(len(self.runner_state.launched), launches_before + 1)
        self.assertIn("Still too small", self.runner_state.launched[-1]["brief"])

    def _at_build(self, idea):
        rec = self.ok("feature", idea, "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        proto_id = self._add_proto(f"{fid} {idea}")
        self.ok("feature", "advance", fid)
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, proto_id)["versions"][0]["status"] = "validated"
            store.save_protos(protos)
        self.ok("feature", "advance", fid)
        return fid, self.ok("feature", "show", fid)["run_id"]

    def test_builder_stopped_or_failed_with_pr_goes_to_review_with_a_note(self):
        for st in ("waiting", "failed"):
            fid, run = self._at_build(f"Builder {st}")
            self.runner_state.statuses[run] = st
            with mock.patch.object(feature, "_open_feature_pr", return_value=7):
                res = self.ok("feature", "advance", fid)
            self.assertEqual((res["at"], res["cur"]), (4, "run"), st)
            self.assertIn(f"builder run ended {st}", self.runner_state.launched[-1]["brief"])

    def test_retry_at_build_with_pr_open_launches_the_reviewer(self):
        fid, run = self._at_build("Retry with PR")
        self.runner_state.statuses[run] = "done"
        with mock.patch.object(feature, "_gh", return_value="[]"):
            self.ok("feature", "advance", fid)  # no PR yet: outcome fail
        self.assertEqual(self.ok("feature", "show", fid)["cur"], "fail")
        before = len(self.runner_state.launched)
        with mock.patch.object(feature, "_open_feature_pr", return_value=9):
            rec = self.ok("feature", "retry", fid)
        self.assertEqual((rec["at"], rec["cur"], rec["pr"]), (4, "run", 9))
        self.assertEqual(len(self.runner_state.launched), before + 1)
        self.assertIn("review", self.runner_state.launched[-1]["title"])

    def test_reviewer_that_stops_with_a_question_and_no_status_fails(self):
        fid, run = self._at_build("Reviewer asks")
        self.runner_state.statuses[run] = "done"
        with mock.patch.object(feature, "_open_feature_pr", return_value=5):
            self.ok("feature", "advance", fid)
        rec = self.ok("feature", "show", fid)
        self.runner_state.statuses[rec["run_id"]] = "waiting"
        with mock.patch.object(feature, "_head_sha", return_value="sha-5"), \
             mock.patch.object(feature, "_review_clean", return_value=False):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["cur"], "fail")
        self.assertIn("question", self.ok("feature", "show", fid)["msg"])

    def test_waiting_on_an_answerable_backend_is_no_change(self):
        # under T3 a waiting agent is alive (an approval is open); no stage fails it or starts a second one
        with mock.patch.object(runner.BACKENDS["fake"], "answerable", True, create=True):
            rec = self.ok("feature", "Paused proto", "--repo", "acme/app", "--project", "p1")
            self.runner_state.statuses[rec["run_id"]] = "waiting"
            self.assertEqual(self.ok("feature", "advance", rec["id"])["cur"], "run")
            fid, run = self._at_build("Paused build")
            self.runner_state.statuses[run] = "waiting"
            before = len(self.runner_state.launched)
            with mock.patch.object(feature, "_open_feature_pr", side_effect=AssertionError("no PR lookup while paused")):
                res = self.ok("feature", "advance", fid)
            self.assertEqual((res["at"], res["cur"]), (3, "run"))
            self.assertEqual(len(self.runner_state.launched), before)

    def test_retry_at_build_refuses_when_the_pr_lookup_fails(self):
        fid, run = self._at_build("Gh down")
        self.runner_state.statuses[run] = "done"
        with mock.patch.object(feature, "_gh", return_value="[]"):
            self.ok("feature", "advance", fid)
        before = len(self.runner_state.launched)
        with mock.patch.object(feature, "_open_feature_pr", side_effect=FactoryError("gh pr list timed out")):
            with self.assertRaises(FactoryError):
                feature.retry(fid)
        self.assertEqual(len(self.runner_state.launched), before)  # no second builder
        self.assertEqual(self.ok("feature", "show", fid)["cur"], "fail")

    def test_prototyper_that_stops_with_a_question_fails(self):
        rec = self.ok("feature", "Asks back", "--repo", "acme/app", "--project", "p1")
        self.runner_state.statuses[rec["run_id"]] = "waiting"
        res = self.ok("feature", "advance", rec["id"])
        self.assertEqual(res["cur"], "fail")
        self.assertIn("question", self.ok("feature", "show", rec["id"])["msg"])

    def test_builder_done_without_pr_fails_and_retry_relaunches(self):
        rec = self.ok("feature", "Build export", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        proto_id = self._add_proto(f"{fid} Build export")
        self.ok("feature", "advance", fid)
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, proto_id)["versions"][0]["status"] = "validated"
            store.save_protos(protos)
        self.ok("feature", "advance", fid)
        rec = self.ok("feature", "show", fid)
        builder_run = rec["run_id"]
        self.runner_state.statuses[builder_run] = "done"

        with mock.patch.object(feature, "_gh", return_value="[]"):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["cur"], "fail")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["cur"], "fail")
        self.assertIn("no open PR", rec["msg"])

        # Advance while failed does nothing
        self.assertEqual(self.ok("feature", "advance", fid)["action"], "none")

        # Retry relaunches builder with failure note
        launches_before = len(self.runner_state.launched)
        with mock.patch.object(feature, "_gh", return_value="[]"):  # still no PR: retry builds again
            rec = self.ok("feature", "retry", fid)
        self.assertEqual(rec["cur"], "run")
        self.assertIsNone(rec["msg"])
        self.assertEqual(len(self.runner_state.launched), launches_before + 1)
        self.assertIn("a previous run failed:", self.runner_state.launched[-1]["brief"])
        self.assertIn("no open PR", self.runner_state.launched[-1]["brief"])

    def test_notnow_snoozes_24h_and_reasks_after_expiry(self):
        rec = self.ok("feature", "Add CSV export", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        ask_item = store.add_ask_item("p1", "action", "Merge PR #9: Add CSV export", "Merge", "ctx",
                                      [["merge", "Merge"], ["notnow", "Not now"]], "merge", "why", "feature", None)
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=6, cur="wait", pr=9, ask_id=ask_item["id"])
            store.write(f"features/{fid}.json", r)
            store.write("answers.json", {ask_item["id"]: {"choice": "notnow", "at": store.now_iso()}})

        t0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        res, _ = feature.advance(fid, now=t0)
        self.assertEqual(res["action"], "snoozed")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["snooze_until"], "2026-11-02T10:00:00Z")
        self.assertEqual(rec["ask_id"], ask_item["id"])
        self.assertTrue(any(x["id"] == ask_item["id"] for x in store.inbox()["items"]))
        self.assertFalse(any(x["id"] == ask_item["id"] for x in store.inbox()["resolved"]))

        # Still snoozed 12h later -> nothing
        res, _ = feature.advance(fid, now=t0 + timedelta(hours=12))
        self.assertEqual(res["action"], "none")

        # Past 24h while still notnow -> resolves old ask, clears snooze, files a new merge ask
        res, _ = feature.advance(fid, now=t0 + timedelta(hours=25))
        self.assertEqual(res["action"], "unsnoozed")
        rec = self.ok("feature", "show", fid)
        self.assertIsNone(rec["snooze_until"])
        self.assertIsNotNone(rec["ask_id"])
        self.assertNotEqual(rec["ask_id"], ask_item["id"])
        self.assertTrue(any(x["id"] == ask_item["id"] for x in store.inbox()["resolved"]))
        self.assertFalse(any(x["id"] == ask_item["id"] for x in store.inbox()["items"]))
        self.assertTrue(any(x["id"] == rec["ask_id"] for x in store.inbox()["items"]))
        self.assertTrue(any(h["event"] == "snooze ended; merge ask filed again" for h in rec["history"]))

    def test_merge_answer_during_snooze_merges_with_checks(self):
        config.set_value("review.trusted", '["bot"]', as_json=True)
        fid, ask_id = self._seed_at_stage6(idea="Merge while snoozed", pr=19, review_sha="sha-19", choice="notnow")

        t0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        res, _ = feature.advance(fid, now=t0)
        self.assertEqual(res["action"], "snoozed")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["ask_id"], ask_id)
        self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["items"]))

        # Dashboard re-answers the open ask to "merge" during the snooze
        status, _ = serve.save_answers({ask_id: {"choice": "merge", "note": ""}})
        self.assertEqual(status, 200)

        gh_calls = []

        def fake_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-19",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                    "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-19"}, "title": "Merge snoozed", "body": ""})
            if args[:2] == ("release", "view"):
                raise FactoryError("release not found")
            if args[:2] == ("release", "create"):
                return f"https://github.com/acme/app/releases/tag/feature-{fid}\n"
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res, _ = feature.advance(fid, now=t0 + timedelta(hours=4))
        self.assertEqual(res["action"], "released")
        self.assertEqual(res["at"], 7)
        self.assertEqual(res["cur"], "done")
        final = self.ok("feature", "show", fid)
        self.assertTrue(final["merged"])
        self.assertIsNone(final["snooze_until"])
        self.assertIsNone(final["ask_id"])
        self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["resolved"]))
        self.assertIn(
            ("pr", "merge", "19", "-R", "acme/app", "--squash", "--delete-branch", "--match-head-commit", "sha-19"),
            gh_calls,
        )

    def test_fail_at_stage6_resolves_ask_and_retry_files_fresh_ask(self):
        config.set_value("review.trusted", '["bot"]', as_json=True)
        fid, ask_id = self._seed_at_stage6(idea="Fail at 6", pr=25, review_sha="sha-25", choice="merge")

        def gh_merge_err(*args):
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-25",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                raise FactoryError("gh pr merge failed: 502")
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=gh_merge_err):
            first = self.ok("feature", "advance", fid)
            # one refused merge keeps the owner's answer and the open ask; the next run tries again
            self.assertEqual((first["action"], first["cur"]), ("error", "wait"))
            self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["items"]))
            for _ in range(feature.MAX_ERRORS - 1):
                res = self.ok("feature", "advance", fid)
        self.assertEqual(res["cur"], "fail")
        rec = self.ok("feature", "show", fid)
        self.assertIsNone(rec["ask_id"])
        self.assertFalse(any(x["id"] == ask_id for x in store.inbox()["items"]))
        self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["resolved"]))

        # Also any unexpected exception at stage 6 resolves the ask via _fail
        fid_exc, ask_exc = self._seed_at_stage6(idea="Exc at 6", pr=26, review_sha="sha-26", choice="merge")
        with mock.patch.object(feature, "_gh", side_effect=RuntimeError("gh down")):
            for _ in range(feature.MAX_ERRORS):
                res_exc = self.ok("feature", "advance", fid_exc)
        self.assertEqual(res_exc["cur"], "fail")
        self.assertIsNone(self.ok("feature", "show", fid_exc)["ask_id"])
        self.assertTrue(any(x["id"] == ask_exc for x in store.inbox()["resolved"]))

        # Retry at stage 6 when PR is OPEN and review clean files a fresh merge ask
        def gh_open_clean(*args):
            if args[:2] == ("pr", "view") and args[-1] == "state":
                return json.dumps({"state": "OPEN"})
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-25"})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=gh_open_clean):
            retried = self.ok("feature", "retry", fid)
        self.assertEqual(retried["at"], 6)
        self.assertEqual(retried["cur"], "wait")
        self.assertIsNone(retried["msg"])
        self.assertIsNotNone(retried["ask_id"])
        self.assertNotEqual(retried["ask_id"], ask_id)
        self.assertTrue(any(x["id"] == retried["ask_id"] for x in store.inbox()["items"]))

        # Retry at stage 6 when head moved or review not clean falls back to stage 4 reviewer
        def gh_head_moved(*args):
            if args[:2] == ("pr", "view") and args[-1] == "state":
                return json.dumps({"state": "OPEN"})
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-new"})
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=gh_head_moved):
            retried_exc = self.ok("feature", "retry", fid_exc)
        self.assertEqual(retried_exc["at"], 4)
        self.assertEqual(retried_exc["cur"], "run")
        self.assertIsNone(retried_exc["ask_id"])
        self.assertIsNone(retried_exc["review_sha"])

    def test_merge_recheck_missing_review_status_refuses(self):
        rec = self.ok("feature", "Guard merge", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        ask_item = store.add_ask_item("p1", "action", "Merge PR #11: Guard merge", "Merge", "ctx",
                                      [["merge", "Merge"], ["notnow", "Not now"]], "merge", "why", "feature", None)
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=6, cur="wait", pr=11, ask_id=ask_item["id"], review_sha="new-unreviewed-sha")
            store.write(f"features/{fid}.json", r)
            store.write("answers.json", {ask_item["id"]: {"choice": "merge", "at": store.now_iso()}})

        gh_calls = []

        def fake_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "view"):
                return json.dumps({
                    "state": "OPEN",
                    "isDraft": False,
                    "headRefOid": "new-unreviewed-sha",
                    "baseRefName": "main",
                    "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [],
                    "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "failure", "creator": {"login": "bot"}}])
            raise AssertionError(f"must not call {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["cur"], "fail")
        self.assertFalse(any(c[:2] == ("pr", "merge") for c in gh_calls))

    def test_no_lock_held_while_calling_runner_or_gh(self):
        lock_state = FakeRunnerState(acquire_lock=True)

        def fake_gh_with_lock(*args):
            with store.lock():
                pass
            if args[:2] == ("pr", "list"):
                return json.dumps([{"number": 7, "headRefOid": "sha-7", "headRepositoryOwner": {"login": "acme"}}])
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-7"})
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-7",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[:2] == ("api", "user"):
                return "bot\n"
            if args[0] == "api":
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-7"}, "title": "T", "body": "B"})
            if args[:2] == ("release", "view"):
                raise FactoryError("gh release failed: release not found")
            if args[:2] == ("release", "create"):
                return "https://github.com/acme/app/releases/tag/feature-f1\n"
            raise AssertionError(f"unexpected gh {args}")

        errors = []

        def run_flow():
            try:
                with mock.patch.dict(runner.BACKENDS, {"fake": make_fake_runner(lock_state)}), \
                     mock.patch.object(feature, "_gh", side_effect=fake_gh_with_lock):
                    rec, fid = feature.create("Lock safety", "acme/app", "p1")
                    pid = self._add_proto(f"{fid} Lock safety")
                    feature.advance(fid)
                    with store.lock():
                        protos = store.protos()
                        store.find_proto(protos, pid)["versions"][0]["status"] = "sent-back"
                        store.find_proto(protos, pid)["versions"][0]["sent_back_reason"] = "tweak"
                        store.save_protos(protos)
                    lock_state.statuses[rec["run_id"]] = "done"
                    feature.advance(fid)
                    self._add_proto(f"{fid} Lock safety")
                    feature.advance(fid)
                    with store.lock():
                        protos = store.protos()
                        store.find_proto(protos, pid)["versions"][0]["status"] = "validated"
                        store.save_protos(protos)
                    feature.advance(fid)
                    r3 = feature.show(fid)[0]["run_id"]
                    lock_state.statuses[r3] = "done"
                    feature.advance(fid)
                    r4 = feature.show(fid)[0]["run_id"]
                    lock_state.statuses[r4] = "done"
                    feature.advance(fid)
                    ask_id = feature.show(fid)[0]["ask_id"]
                    with store.lock():
                        store.write("answers.json", {ask_id: {"choice": "merge", "at": store.now_iso()}})
                    feature.advance(fid)
            except BaseException as e:
                errors.append(e)

        t = threading.Thread(target=run_flow, daemon=True)
        t.start()
        t.join(timeout=5.0)
        self.assertFalse(t.is_alive(), "deadlock: store.lock() held across runner or gh call")
        self.assertEqual(errors, [])
        self.assertEqual(feature.show("f1")[0]["at"], 7)

    def test_advance_all_skips_released_and_continues_on_error(self):
        r1 = self.ok("feature", "Released one", "--repo", "acme/app", "--project", "p1")
        r2 = self.ok("feature", "Error one", "--repo", "acme/app", "--project", "p1")
        r3 = self.ok("feature", "Good one", "--repo", "acme/app", "--project", "p1")

        with store.lock():
            f1 = store.read(f"features/{r1['id']}.json", {})
            f1.update(at=7, cur="done")
            store.write(f"features/{r1['id']}.json", f1)

        self._add_proto(f"{r3['id']} Good one")

        def boom_on_r2(rid):
            if rid == r2["run_id"]:
                raise FactoryError("runner unreachable")
            return "running"

        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=boom_on_r2):
            res = self.ok("feature", "advance", "--all")
            self.assertEqual(self.ok("feature", "show", r2["id"])["cur"], "run")  # one error: tries again
            for _ in range(feature.MAX_ERRORS - 1):
                self.ok("feature", "advance", "--all")

        ids = [x["id"] for x in res["results"]]
        self.assertNotIn(r1["id"], ids)
        self.assertIn(r2["id"], ids)
        self.assertIn(r3["id"], ids)
        self.assertEqual(self.ok("feature", "show", r3["id"])["at"], 2)
        f2_rec = self.ok("feature", "show", r2["id"])
        self.assertEqual(f2_rec["cur"], "fail")
        self.assertIn("runner unreachable", f2_rec["msg"])
        self.assertTrue(any("runner unreachable" in h["event"] for h in f2_rec["history"]))

    def _seed_reviewed_clean(self, idea, pr, sha, run_id):
        rec = self.ok("feature", idea, "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=4, cur="run", pr=pr, run_id=run_id)
            store.write(f"features/{fid}.json", r)
        self.runner_state.statuses[run_id] = "done"
        return fid

    def _merge_gh(self, *args):
        if args[:2] == ("pr", "view") and any("state,isDraft" in str(a) for a in args):
            return json.dumps({
                "state": "OPEN", "isDraft": False, "headRefOid": "sha-reviewed",
                "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                "statusCheckRollup": [], "mergeCommit": None,
            })
        if args[:2] == ("pr", "view") and any("mergeCommit,title,body" in str(a) for a in args):
            return json.dumps({"mergeCommit": {"oid": "merge-sha"}, "title": "Ship feature", "body": ""})
        if args[:2] == ("repo", "view"):
            return json.dumps({"defaultBranchRef": {"name": "main"}})
        if args[:2] == ("pr", "merge"):
            return ""
        if args[:2] == ("release", "view"):
            raise FactoryError("release not found")
        if args[:2] == ("release", "create"):
            return "https://github.com/acme/app/releases/tag/feature\n"
        raise AssertionError(f"unexpected gh {args}")

    def _pre_answered_merge_ask(self):
        orig = feature._file_merge_ask

        def answered(rec):
            item = orig(rec)
            with store.lock():
                answers = store.read("answers.json", {})
                answers[item["id"]] = {"choice": "merge", "at": store.now_iso()}
                store.write("answers.json", answers)
            return item

        return mock.patch.object(feature, "_file_merge_ask", side_effect=answered)

    def test_settle_default_one_makes_one_transition(self):
        fid = self._seed_reviewed_clean("One step", 21, "sha-reviewed", "rev-one")
        with mock.patch.object(feature, "_head_sha", return_value="sha-reviewed"), \
             mock.patch.object(feature, "_review_clean", return_value=True), \
             self._pre_answered_merge_ask(), \
             mock.patch.object(feature, "_gh", side_effect=self._merge_gh):
            res = self.ok("feature", "advance", "--all")
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["action"], "advanced")
        rec = self.ok("feature", "show", fid)
        self.assertEqual((rec["at"], rec["cur"]), (6, "wait"))

    def test_settle_four_chains_pure_transitions_in_one_call(self):
        fid = self._seed_reviewed_clean("Chain steps", 22, "sha-reviewed", "rev-chain")
        launched = len(self.runner_state.launched)
        with mock.patch.object(feature, "_head_sha", return_value="sha-reviewed"), \
             mock.patch.object(feature, "_review_clean", return_value=True), \
             self._pre_answered_merge_ask(), \
             mock.patch.object(feature, "_gh", side_effect=self._merge_gh):
            res = self.ok("feature", "advance", "--all", "--settle", "4")
        self.assertEqual([x["action"] for x in res["results"]], ["advanced", "released"])
        rec = self.ok("feature", "show", fid)
        self.assertEqual((rec["at"], rec["cur"]), (7, "done"))
        self.assertEqual(len(self.runner_state.launched), launched)

    def test_settle_with_single_feature_id(self):
        fid = self._seed_reviewed_clean("Single settle", 23, "sha-reviewed", "rev-single")
        with mock.patch.object(feature, "_head_sha", return_value="sha-reviewed"), \
             mock.patch.object(feature, "_review_clean", return_value=True), \
             self._pre_answered_merge_ask(), \
             mock.patch.object(feature, "_gh", side_effect=self._merge_gh):
            res = self.ok("feature", "advance", fid, "--settle", "4")
        self.assertEqual(res["action"], "released")
        self.assertEqual(self.ok("feature", "show", fid)["at"], 7)

    def test_settle_stops_after_launching_an_agent(self):
        rec = self.ok("feature", "Launch stop", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        self._add_proto(f"{fid} Launch stop")
        self.assertEqual(self.ok("feature", "advance", fid)["at"], 2)
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, self.ok("feature", "show", fid)["proto_id"])["versions"][0]["status"] = "validated"
            store.save_protos(protos)
        launched = len(self.runner_state.launched)
        res, _ = feature.advance_all(settle=4)
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["action"], "advanced")
        self.assertEqual(len(self.runner_state.launched), launched + 1)
        self.assertEqual(self.ok("feature", "show", fid)["run_id"], self.runner_state.launched[-1]["id"])

    def test_settle_stops_on_busy(self):
        rec = self.ok("feature", "Busy settle", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        lock_path = store.path("features", f"{fid}.lock")
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                res, _ = feature.advance_all(settle=4)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["action"], "busy")

    def test_settle_stops_on_error_and_counts_it_once(self):
        rec = self.ok("feature", "Error settle", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=RuntimeError("boom")):
            res, _ = feature.advance_all(settle=4)
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["action"], "error")
        rec = self.ok("feature", "show", fid)
        self.assertEqual((rec["cur"], rec["errors"]), ("run", 1))

    def test_autopilot_run_advances_unless_dry_run(self):
        rec = self.ok("feature", "Autopilot feature", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        self._add_proto(f"{fid} Autopilot feature")

        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            autopilot.run(dry=True)
        self.assertEqual(self.ok("feature", "show", fid)["at"], 1)

        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            autopilot.run(dry=False)
        self.assertEqual(self.ok("feature", "show", fid)["at"], 2)

    def test_feature_lock_returns_busy_and_does_not_call_runner_or_gh(self):
        rec = self.ok("feature", "Locked feature", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        self._add_proto(f"{fid} Locked feature")

        other = self.ok("feature", "Unlocked feature", "--repo", "acme/app", "--project", "p1")
        other_id = other["id"]
        self._add_proto(f"{other_id} Unlocked feature")

        lock_path = store.path("features", f"{fid}.lock")
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fake_runner = runner.BACKENDS["fake"]
                with mock.patch.object(fake_runner, "launch", wraps=fake_runner.launch) as mock_launch, \
                     mock.patch.object(fake_runner, "status", wraps=fake_runner.status) as mock_status, \
                     mock.patch.object(fake_runner, "send", wraps=fake_runner.send) as mock_send, \
                     mock.patch.object(feature, "_gh", side_effect=AssertionError("gh must not be called")):
                    res, _ = feature.advance(fid)
                    self.assertEqual(res["id"], fid)
                    self.assertEqual(res["at"], 1)
                    self.assertEqual(res["stage"], "proto")
                    self.assertEqual(res["cur"], "run")
                    self.assertEqual(res["action"], "busy")
                    mock_launch.assert_not_called()
                    mock_status.assert_not_called()
                    mock_send.assert_not_called()

                    retry_res, _ = feature.retry(fid)
                    self.assertEqual(retry_res["action"], "busy")
                    mock_launch.assert_not_called()

                    all_res, _ = feature.advance_all()
                    by_id = {x["id"]: x for x in all_res["results"]}
                    self.assertEqual(by_id[fid]["action"], "busy")
                    self.assertEqual(by_id[other_id]["action"], "advanced")
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

        res, _ = feature.advance(fid)
        self.assertEqual(res["action"], "advanced")
        self.assertEqual(res["at"], 2)

    def test_cli_help_and_advance_arg_errors(self):
        for argv in (["feature", "--help"], ["feature", "advance", "--help"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
                cli.main(argv)
            self.assertEqual(ctx.exception.code, 0)
            self.assertTrue(out.getvalue().strip())

        self.assertIn("pass a feature id or --all", self.fails("feature", "advance"))
        self.assertIn("not both", self.fails("feature", "advance", "f1", "--all"))
        self.assertIn("--settle must be between 1 and 7", self.fails("feature", "advance", "--all", "--settle", "0"))
        self.assertIn("--settle must be between 1 and 7", self.fails("feature", "advance", "--all", "--settle", "8"))

    def _seed_at_stage6(self, idea="Ship feature", pr=21, review_sha="sha-reviewed", choice="merge", ans_at=None):
        rec = self.ok("feature", idea, "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        ask_item = store.add_ask_item(
            "p1", "action", f"Merge PR #{pr}: {idea}", "Merge", "ctx",
            [["merge", "Merge"], ["notnow", "Not now"]], "merge", "why", "feature", None,
        )
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=6, cur="wait", pr=pr, ask_id=ask_item["id"], review_sha=review_sha)
            store.write(f"features/{fid}.json", r)
            if choice is not None:
                store.write("answers.json", {ask_item["id"]: {"choice": choice, "at": ans_at or store.now_iso()}})
        return fid, ask_item["id"]

    # Fix 1: Pin the merge
    def test_merge_head_moved_sends_back_to_review_and_pins_match_head_commit(self):
        rec = self.ok("feature", "Pin merge", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=4, cur="run", pr=31, run_id="rev-run-1")
            store.write(f"features/{fid}.json", r)
        self.runner_state.statuses["rev-run-1"] = "done"

        def fake_review_gh(*args):
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-r1"})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("api", "user"):
                return "bot\n"
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_review_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 6)
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["review_sha"], "sha-r1")
        ask_id = rec["ask_id"]
        with store.lock():
            store.write("answers.json", {ask_id: {"choice": "merge", "at": store.now_iso()}})

        gh_calls = []

        def fake_moved_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "view"):
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-moved-2",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            raise AssertionError(f"must not call {args}")

        launches_before = len(self.runner_state.launched)
        with mock.patch.object(feature, "_gh", side_effect=fake_moved_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 4)
        self.assertEqual(res["cur"], "run")
        self.assertFalse(any(c[:2] == ("pr", "merge") for c in gh_calls))
        rec = self.ok("feature", "show", fid)
        self.assertIsNone(rec["ask_id"])
        self.assertIsNone(rec["review_sha"])
        self.assertEqual(len(self.runner_state.launched), launches_before + 1)
        self.assertTrue(any("head moved since review" in h["event"] for h in rec["history"]))
        self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["resolved"]))

        # Re-review on new head sha-moved-2 pins review_sha and passes --match-head-commit on merge
        self.runner_state.statuses[rec["run_id"]] = "done"

        def fake_rereview_and_merge_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-moved-2"})
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-moved-2",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("api", "user"):
                return "bot\n"
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-31"}, "title": "Pin", "body": ""})
            if args[:2] == ("release", "view"):
                raise FactoryError("release not found")
            if args[:2] == ("release", "create"):
                return f"https://github.com/acme/app/releases/tag/feature-{fid}\n"
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_rereview_and_merge_gh):
            res = self.ok("feature", "advance", fid)
            self.assertEqual(res["at"], 6)
            rec2 = self.ok("feature", "show", fid)
            self.assertEqual(rec2["review_sha"], "sha-moved-2")
            with store.lock():
                store.write("answers.json", {rec2["ask_id"]: {"choice": "merge", "at": store.now_iso()}})
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 7)
        self.assertIn(
            ("pr", "merge", "31", "-R", "acme/app", "--squash", "--delete-branch", "--match-head-commit", "sha-moved-2"),
            gh_calls,
        )

    # Fix 2: Trusted reviewer
    def test_trusted_reviewer_config_and_fail_closed(self):
        def gh_status(login, user_out="gh-owner", user_err=None):
            def fn(*args):
                if args[0] == "api" and "statuses" in args[1]:
                    creator = {"login": login} if login is not None else None
                    return json.dumps([{"context": "factory/review", "state": "success", "creator": creator}])
                if args[:2] == ("api", "user"):
                    if user_err:
                        raise FactoryError(user_err)
                    return user_out
                raise AssertionError(f"unexpected gh {args}")
            return fn

        # Unset config -> uses gh api user; untrusted creator rejected; missing creator rejected
        with mock.patch.object(feature, "_gh", side_effect=gh_status("mallory", user_out="gh-owner\n")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1"))
        with mock.patch.object(feature, "_gh", side_effect=gh_status(None, user_out="gh-owner\n")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1"))
        with mock.patch.object(feature, "_gh", side_effect=gh_status("gh-owner", user_out="gh-owner\n")):
            self.assertTrue(feature._review_clean("acme/app", "sha-1"))
        # gh api user unreadable -> raises (never merges), so advance counts it as an error
        with mock.patch.object(feature, "_gh", side_effect=gh_status("gh-owner", user_err="auth failed")):
            with self.assertRaises(FactoryError):
                feature._review_clean("acme/app", "sha-1")

        # review.trusted as JSON list
        config.set_value("review.trusted", '["alice", "bob"]', as_json=True)
        with mock.patch.object(feature, "_gh", side_effect=gh_status("alice")):
            self.assertTrue(feature._review_clean("acme/app", "sha-1"))
        with mock.patch.object(feature, "_gh", side_effect=gh_status("gh-owner")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1"))

        # review.trusted as comma-separated string
        config.set_value("review.trusted", "carol, dave")
        with mock.patch.object(feature, "_gh", side_effect=gh_status("dave")):
            self.assertTrue(feature._review_clean("acme/app", "sha-1"))

        # review.trusted set but naming no login -> fail closed (must not fall back to gh api user)
        for empty in ("", " , "):
            config.set_value("review.trusted", empty)
            with mock.patch.object(feature, "_gh", side_effect=gh_status("gh-owner", user_out="gh-owner\n")):
                self.assertFalse(feature._review_clean("acme/app", "sha-1"))
        config.set_value("review.trusted", "[]", as_json=True)
        with mock.patch.object(feature, "_gh", side_effect=gh_status("gh-owner", user_out="gh-owner\n")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1"))

    def test_review_clean_uses_ci_run_check_when_configured(self):
        config.set_value("review.trusted", '["alice"]', as_json=True)
        config.set_value("review.ci_creators", '{"acme/app": ["github-actions[bot]"]}', as_json=True)

        run_url = "https://github.com/acme/app/actions/runs/777"

        def make_gh(creator="github-actions[bot]", target_url=run_url, run_payload=None, run_err=None):
            def fn(*args):
                if args == ("api", "repos/acme/app/commits/sha-1/statuses"):
                    return json.dumps([{
                        "context": "factory/review",
                        "state": "success",
                        "creator": {"login": creator} if creator is not None else None,
                        "target_url": target_url,
                    }])
                if args == ("api", "repos/acme/other/commits/sha-1/statuses"):
                    return json.dumps([{
                        "context": "factory/review",
                        "state": "success",
                        "creator": {"login": "alice"},
                    }])
                if args == ("api", "repos/acme/app/actions/runs/777"):
                    if run_err is not None:
                        raise run_err
                    return json.dumps(run_payload if run_payload is not None else {
                        "status": "completed", "conclusion": "success", "event": "pull_request_target",
                        "path": ".github/workflows/review.yml@refs/heads/main",
                        "pull_requests": [{"number": 7, "head": {"sha": "sha-1"}}],
                    })
                raise AssertionError(f"unexpected gh {args}")
            return fn

        # Opted-in repo uses CI run check instead of review.trusted
        with mock.patch.object(feature, "_gh", side_effect=make_gh()):
            self.assertTrue(feature._review_clean("acme/app", "sha-1", pr_num=7))

        # review.trusted login (alice) is refused on opted-in repo even with valid run URL
        with mock.patch.object(feature, "_gh", side_effect=make_gh(creator="alice")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))

        # Wrong event / path / PR / SHA / target_url / API error all fail closed
        with mock.patch.object(feature, "_gh", side_effect=make_gh(
            run_payload={"event": "pull_request", "path": ".github/workflows/review.yml",
                         "pull_requests": [{"number": 7, "head": {"sha": "sha-1"}}]}
        )):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(
            run_payload={"status": "completed", "conclusion": "success", "event": "pull_request_target", "path": ".github/workflows/other.yml",
                         "pull_requests": [{"number": 7, "head": {"sha": "sha-1"}}]}
        )):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(
            run_payload={"status": "completed", "conclusion": "success", "event": "pull_request_target", "path": ".github/workflows/review.yml",
                         "pull_requests": [{"number": 8, "head": {"sha": "sha-1"}}]}
        )):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(
            run_payload={"status": "completed", "conclusion": "success", "event": "pull_request_target", "path": ".github/workflows/review.yml",
                         "pull_requests": [{"number": 7, "head": {"sha": "other-sha"}}]}
        )):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(
            target_url="https://github.com/acme/other/actions/runs/777"
        )):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(target_url="bad-url")):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))
        with mock.patch.object(feature, "_gh", side_effect=make_gh(run_err=FactoryError("api down"))):
            self.assertFalse(feature._review_clean("acme/app", "sha-1", pr_num=7))

        # Unconfigured repo keeps review.trusted behavior
        with mock.patch.object(feature, "_gh", side_effect=make_gh()):
            self.assertTrue(feature._review_clean("acme/other", "sha-1", pr_num=7))

    # Fix 3: Pre-merge checks and built fork filter
    def test_premerge_requirements_and_built_fork_filter(self):
        # _advance_built filters out fork PRs
        rec = self.ok("feature", "Fork check", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        with store.lock():
            r = store.read(f"features/{fid}.json", {})
            r.update(at=3, cur="run", run_id="b-run")
            store.write(f"features/{fid}.json", r)
        self.runner_state.statuses["b-run"] = "done"

        with mock.patch.object(
            feature, "_gh",
            return_value=json.dumps([{"number": 99, "headRefOid": "s", "headRepositoryOwner": {"login": "forkuser"}}]),
        ):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["cur"], "fail")
        self.assertIn("no open PR", res["detail"])

        # Pre-merge failures in _advance_released resolve merge ask and fail
        bad_cases = [
            ({"state": "CLOSED"}, "CLOSED"),
            ({"isDraft": True}, "draft"),
            ({"baseRefName": "other"}, "default branch"),
            ({"headRepositoryOwner": {"login": "forkuser"}}, "headRepositoryOwner"),
            ({"statusCheckRollup": [{"name": "unit", "status": "COMPLETED", "conclusion": "FAILURE"}]}, "CI failed"),
        ]
        config.set_value("review.trusted", '["bot"]', as_json=True)
        for patch_pr, expected_msg in bad_cases:
            f_bad, ask_id = self._seed_at_stage6(idea=f"Bad {expected_msg}", pr=50, review_sha="sha-ok")
            pr_payload = {
                "state": "OPEN", "isDraft": False, "headRefOid": "sha-ok",
                "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                "statusCheckRollup": [{"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                "mergeCommit": None,
                **patch_pr,
            }

            def fake_bad_gh(*args):
                if args[:2] == ("pr", "view"):
                    return json.dumps(pr_payload)
                if args[:2] == ("repo", "view"):
                    return json.dumps({"defaultBranchRef": {"name": "main"}})
                if args[0] == "api" and "statuses" in args[1]:
                    return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
                raise AssertionError(f"must not call {args}")

            with mock.patch.object(feature, "_gh", side_effect=fake_bad_gh):
                res = self.ok("feature", "advance", f_bad)
            self.assertEqual(res["cur"], "fail", expected_msg)
            self.assertIn(expected_msg, res["detail"])
            r_after = self.ok("feature", "show", f_bad)
            self.assertIsNone(r_after["ask_id"])
            self.assertFalse(any(x["id"] == ask_id for x in store.inbox()["items"]))

        # Pending CI stays waiting and logs history line once
        f_pend, _ = self._seed_at_stage6(idea="Pending CI", pr=51, review_sha="sha-pend")

        def fake_pending_gh(*args):
            if args[:2] == ("pr", "view"):
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-pend",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [{"name": "build", "status": "IN_PROGRESS", "conclusion": None}],
                    "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            raise AssertionError(f"must not call {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_pending_gh):
            res1 = self.ok("feature", "advance", f_pend)
            res2 = self.ok("feature", "advance", f_pend)
        self.assertEqual(res1["cur"], "wait")
        self.assertEqual(res2["cur"], "wait")
        hist = self.ok("feature", "show", f_pend)["history"]
        pending_entries = [h for h in hist if "CI pending" in h["event"]]
        self.assertEqual(len(pending_entries), 1)

    # Fix 4: Release idempotent
    def test_release_idempotent_uses_existing_release(self):
        config.set_value("review.trusted", '["bot"]', as_json=True)
        fid, _ = self._seed_at_stage6(idea="Idempotent release", pr=61, review_sha="sha-rel")
        gh_calls = []

        def fake_gh(*args):
            gh_calls.append(args)
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-rel",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-61"}, "title": "T", "body": ""})
            if args[:2] == ("release", "view"):
                return json.dumps({"url": f"https://github.com/acme/app/releases/tag/feature-{fid}"})
            if args[:2] == ("release", "create"):
                raise AssertionError("release create must not be called when release already exists")
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            res = self.ok("feature", "advance", fid)
        self.assertEqual(res["at"], 7)
        self.assertEqual(res["cur"], "done")
        rec = self.ok("feature", "show", fid)
        self.assertEqual(rec["release"], f"https://github.com/acme/app/releases/tag/feature-{fid}")
        self.assertFalse(any(c[:2] == ("release", "create") for c in gh_calls))

    # Fix 5: Recurring errors become fail + retry at stage 6 checks MERGED PR state
    def test_transient_error_retries_next_run_and_retry_never_relaunches_a_finished_agent(self):
        rec = self.ok("feature", "Blip", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("HTTP 502")):
            blip = self.ok("feature", "advance", fid)
        self.assertEqual((blip["action"], blip["cur"]), ("error", "run"))
        self.assertEqual(self.ok("feature", "show", fid)["errors"], 1)
        self._add_proto(f"{fid} Blip")
        moved = self.ok("feature", "advance", fid)  # the next run works: the error count ends
        self.assertEqual(moved["at"], 2)
        self.assertNotIn("errors", self.ok("feature", "show", fid))

        # failed by errors while the agent finished: retry checks again and launches nothing
        rec2 = self.ok("feature", "Errs", "--repo", "acme/app", "--project", "p1")
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("HTTP 502")):
            for _ in range(feature.MAX_ERRORS):
                self.ok("feature", "advance", rec2["id"])
        self.assertEqual(self.ok("feature", "show", rec2["id"])["fail_kind"], "error")
        before = len(self.runner_state.launched)
        with mock.patch.object(runner.BACKENDS["fake"], "status", return_value="done"):
            again = self.ok("feature", "retry", rec2["id"])
        self.assertEqual(again["cur"], "run")
        self.assertEqual(len(self.runner_state.launched), before)

    def test_errors_must_be_in_a_row_and_a_trust_lookup_blip_keeps_the_merge_answer(self):
        rec = self.ok("feature", "Scattered", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        calls = iter([FactoryError("blip"), "running"] * feature.MAX_ERRORS)

        def flaky(_rid):
            x = next(calls)
            if isinstance(x, Exception):
                raise x
            return x
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=flaky):
            for _ in range(2 * feature.MAX_ERRORS):
                self.ok("feature", "advance", fid)
        after = self.ok("feature", "show", fid)
        self.assertEqual(after["cur"], "run")  # errors between clean polls never add up to a failure
        self.assertNotIn("errors", after)

        fid6, ask_id = self._seed_at_stage6(idea="Trust blip", pr=88, review_sha="sha-88", choice="merge")

        def gh_user_blip(*args):
            if args[:2] == ("api", "user"):
                raise FactoryError("HTTP 502")
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({"state": "OPEN", "isDraft": False, "headRefOid": "sha-88", "baseRefName": "main",
                                   "headRepositoryOwner": {"login": "acme"}, "statusCheckRollup": [], "mergeCommit": None})
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "gh-owner"}}])
            raise AssertionError(f"unexpected gh {args}")
        with mock.patch.object(feature, "_gh", side_effect=gh_user_blip):
            res = self.ok("feature", "advance", fid6)
        self.assertEqual((res["action"], res["cur"]), ("error", "wait"))
        self.assertTrue(any(x["id"] == ask_id for x in store.inbox()["items"]))  # the Merge answer stays

    def test_retry_relaunches_on_unknown_run_or_the_second_retry_in_a_row(self):
        def fail_by_errors(fid, err):
            with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError(err)):
                for _ in range(feature.MAX_ERRORS):
                    self.ok("feature", "advance", fid)
            self.assertEqual(self.ok("feature", "show", fid)["fail_kind"], "error")

        # a run the runner no longer knows (backend switched, run dir deleted): relaunch at once
        a = self.ok("feature", "Gone run", "--repo", "acme/app", "--project", "p1")
        fail_by_errors(a["id"], "unknown run 'x'")
        before = len(self.runner_state.launched)
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("unknown run 'x'")):
            self.ok("feature", "retry", a["id"])
        self.assertEqual(len(self.runner_state.launched), before + 1)

        # any other status error: the first retry re-checks, the second in a row relaunches
        b = self.ok("feature", "Flaky status", "--repo", "acme/app", "--project", "p1")
        fail_by_errors(b["id"], "t3 db locked")
        before = len(self.runner_state.launched)
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("t3 db locked")):
            self.ok("feature", "retry", b["id"])
        self.assertEqual(len(self.runner_state.launched), before)
        fail_by_errors(b["id"], "t3 db locked")
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("t3 db locked")):
            self.ok("feature", "retry", b["id"])
        self.assertEqual(len(self.runner_state.launched), before + 1)

        # a re-check followed by a healthy agent for a while: the next failure starts over at "re-check"
        c = self.ok("feature", "Healthy then flaky", "--repo", "acme/app", "--project", "p1")
        fail_by_errors(c["id"], "t3 db locked")
        before = len(self.runner_state.launched)
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("t3 db locked")):
            self.ok("feature", "retry", c["id"])
        with mock.patch.object(runner.BACKENDS["fake"], "status", return_value="running"):
            self.ok("feature", "advance", c["id"])  # a clean poll
        self.assertNotIn("rechecks", self.ok("feature", "show", c["id"]))
        fail_by_errors(c["id"], "t3 db locked")
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=FactoryError("t3 db locked")):
            self.ok("feature", "retry", c["id"])
        self.assertEqual(len(self.runner_state.launched), before)  # re-checked again, no second agent

    def test_stage_error_and_merge_failure_become_fail_and_retry_checks_merged_pr(self):
        # Single advance() stage error -> cur="fail", retryable
        rec1 = self.ok("feature", "Single err", "--repo", "acme/app", "--project", "p1")
        fid1 = rec1["id"]
        with mock.patch.object(runner.BACKENDS["fake"], "status", side_effect=RuntimeError("boom")):
            for _ in range(feature.MAX_ERRORS):
                res = self.ok("feature", "advance", fid1)
        self.assertEqual(res["cur"], "fail")
        self.assertIn("boom", self.ok("feature", "show", fid1)["msg"])
        retried1 = self.ok("feature", "retry", fid1)
        self.assertEqual(retried1["cur"], "run")

        # gh pr merge timeout -> cur="fail", merged=False; retry sees MERGED -> merged=True, continues to release
        config.set_value("review.trusted", '["bot"]', as_json=True)
        fid2, _ = self._seed_at_stage6(idea="Merge timeout", pr=71, review_sha="sha-to")

        def gh_timeout(*args):
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-to",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                raise FactoryError("gh pr timed out")
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=gh_timeout):
            for _ in range(feature.MAX_ERRORS):
                res = self.ok("feature", "advance", fid2)
        self.assertEqual(res["cur"], "fail")
        self.assertIn("timed out", res["detail"])
        self.assertFalse(self.ok("feature", "show", fid2)["merged"])

        def gh_already_merged(*args):
            if args[:2] == ("pr", "view") and args[-1] == "state":
                return json.dumps({"state": "MERGED"})
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-71"}, "title": "Merged", "body": ""})
            if args[:2] == ("release", "view"):
                raise FactoryError("release not found")
            if args[:2] == ("release", "create"):
                return f"https://github.com/acme/app/releases/tag/feature-{fid2}\n"
            raise AssertionError(f"must not call {args}")

        launches_before = len(self.runner_state.launched)
        with mock.patch.object(feature, "_gh", side_effect=gh_already_merged):
            retried2 = self.ok("feature", "retry", fid2)
            self.assertEqual(retried2["at"], 6)
            self.assertEqual(retried2["cur"], "wait")
            self.assertTrue(retried2["merged"])
            self.assertEqual(len(self.runner_state.launched), launches_before)
            res = self.ok("feature", "advance", fid2)
        self.assertEqual(res["at"], 7)
        self.assertEqual(res["cur"], "done")
        self.assertEqual(self.ok("feature", "show", fid2)["release"], f"https://github.com/acme/app/releases/tag/feature-{fid2}")

    # Fix 6: Corrupt files skipped with stderr warning, autopilot survives advance_all error
    def test_corrupt_feature_file_skipped_and_autopilot_survives_advance_error(self):
        r1 = self.ok("feature", "First ok", "--repo", "acme/app", "--project", "p1")
        r2 = self.ok("feature", "Corrupt two", "--repo", "acme/app", "--project", "p1")
        r3 = self.ok("feature", "Third ok", "--repo", "acme/app", "--project", "p1")
        with open(store.path("features", f"{r2['id']}.json"), "w", encoding="utf-8") as f:
            f.write("{corrupt json")

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rows, _ = feature.list_features()
        self.assertEqual([r["id"] for r in rows], [r1["id"], r3["id"]])
        self.assertIn(f"{r2['id']}.json", err_buf.getvalue())

        self._add_proto(f"{r3['id']} Third ok")
        err_buf2 = io.StringIO()
        with contextlib.redirect_stderr(err_buf2):
            res, _ = feature.advance_all()
        self.assertEqual(self.ok("feature", "show", r3["id"])["at"], 2)
        self.assertIn(r2["id"], err_buf2.getvalue())

        # Autopilot survives an unexpected error from feature.advance_all()
        with mock.patch.object(autopilot, "agent_rows", return_value={}), \
             mock.patch.object(feature, "advance_all", side_effect=RuntimeError("features exploded")):
            ap_err = io.StringIO()
            with contextlib.redirect_stderr(ap_err):
                summary, _ = autopilot.run(dry=False)
        self.assertFalse(summary["paused"])
        self.assertIn("features exploded", ap_err.getvalue())

    # Fix 7: Dismissed validate or merge ask re-filed
    def test_dismissed_validate_or_merge_ask_refiled_on_advance(self):
        rec = self.ok("feature", "Re-file ask", "--repo", "acme/app", "--project", "p1")
        fid = rec["id"]
        self._add_proto(f"{fid} Re-file ask")
        self.ok("feature", "advance", fid)
        ask1 = self.ok("feature", "show", fid)["ask_id"]
        with store.lock():
            box = store.inbox()
            box["items"] = [it for it in box["items"] if it["id"] != ask1]
            store.write("inbox.json", box)

        res = self.ok("feature", "advance", fid)
        self.assertEqual(res["action"], "asked")
        rec = self.ok("feature", "show", fid)
        self.assertNotEqual(rec["ask_id"], ask1)
        self.assertTrue(any(h["event"] == "ask dismissed; filed again" for h in rec["history"]))

        # Same at stage 6 (merge ask)
        fid6, ask6 = self._seed_at_stage6(idea="Re-file merge", pr=81, review_sha="sha-81", choice=None)
        with store.lock():
            box = store.inbox()
            box["items"] = [it for it in box["items"] if it["id"] != ask6]
            store.write("inbox.json", box)

        res = self.ok("feature", "advance", fid6)
        self.assertEqual(res["action"], "asked")
        rec6 = self.ok("feature", "show", fid6)
        self.assertNotEqual(rec6["ask_id"], ask6)
        self.assertTrue(any(h["event"] == "ask dismissed; filed again" for h in rec6["history"]))

    # Fix 8: autopilot run --project P passes only so only P's features advance
    def test_autopilot_run_project_filter_only_advances_matching_features(self):
        self.ok("project", "add", "p2", "--product", "app", "--kind", "build", "--name", "Other")
        self.ok("plan", "phase", "p2", "Build", "--total", "1", "--start", "2026-10-01", "--due", "2026-10-15")
        r1 = self.ok("feature", "Proj one", "--repo", "acme/app", "--project", "p1")
        r2 = self.ok("feature", "Proj two", "--repo", "acme/app", "--project", "p2")
        self._add_proto(f"{r1['id']} Proj one")
        self._add_proto(f"{r2['id']} Proj two")

        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            self.ok("autopilot", "run", "--project", "p1")
        self.assertEqual(self.ok("feature", "show", r1["id"])["at"], 2)
        self.assertEqual(self.ok("feature", "show", r2["id"])["at"], 1)

    # Fix 9: CLI subcommand name with --repo refused without creating
    def test_cli_subcommand_name_with_repo_refused_without_creating(self):
        for argv in (
            ["feature", "list", "--repo", "acme/app", "--project", "p1"],
            ["feature", "show", "f1", "--repo", "acme/app", "--project", "p1"],
            ["feature", "advance", "f1", "--repo", "acme/app", "--project", "p1"],
            ["feature", "retry", "f1", "--repo", "acme/app", "--project", "p1"],
        ):
            err = self.fails(*argv)
            self.assertIn("unrecognized arguments", err)
        self.assertEqual(self.ok("feature", "list"), [])

    # Fix 10: _idea_short drops shell chars before cutting to 60 chars
    def test_idea_short_strips_shell_chars_before_truncating(self):
        raw = 'Add "quotes" $var `cmd` \\slash ' + ("a" * 60)
        short = feature._idea_short(raw)
        for ch in ('"', "$", "`", "\\"):
            self.assertNotIn(ch, short)
        self.assertEqual(len(short), 60)
        self.assertTrue(short.startswith("Add quotes var cmd slash "))

        rec = self.ok("feature", 'Test "$`\\ safe', "--repo", "acme/app", "--project", "p1")
        brief = self.runner_state.launched[-1]["brief"]
        self.assertIn(f'--feature "{rec["id"]} Test safe"', brief)

    # Fix 11: took hours for every stage including idea and released; own["validated"] on send-back
    def test_took_and_own_recorded_for_all_stages_including_send_back(self):
        config.set_value("review.trusted", '["bot"]', as_json=True)
        t0 = datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc)
        rec, fid = feature.create("Full timing", "acme/app", "p1", now=t0)
        self.assertEqual(rec["took"]["idea"], 0)

        pid = self._add_proto(f"{fid} Full timing")
        feature.advance(fid, now=t0 + timedelta(hours=1))  # proto took 1h -> validated

        # Send-back at t0 + 3h -> own["validated"] and took["validated"] = 2h
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, pid)["versions"][0]["status"] = "sent-back"
            store.find_proto(protos, pid)["versions"][0]["sent_back_reason"] = "fix"
            store.save_protos(protos)
        self.runner_state.statuses[rec["run_id"]] = "done"
        feature.advance(fid, now=t0 + timedelta(hours=3))
        rec_sb = self.ok("feature", "show", fid)
        self.assertEqual(rec_sb["own"]["validated"], 2.0)
        self.assertEqual(rec_sb["took"]["validated"], 2.0)

        # Second proto round -> validated at t0 + 5h
        self._add_proto(f"{fid} Full timing")
        feature.advance(fid, now=t0 + timedelta(hours=4))  # proto +1h = 2h
        with store.lock():
            protos = store.protos()
            store.find_proto(protos, pid)["versions"][0]["status"] = "validated"
            store.save_protos(protos)
        feature.advance(fid, now=t0 + timedelta(hours=5))  # validated +1h = 3h

        # Builder done at t0 + 8h (built = 3h)
        r_build = self.ok("feature", "show", fid)["run_id"]
        self.runner_state.statuses[r_build] = "done"

        def fake_gh(*args):
            if args[:2] == ("pr", "list"):
                return json.dumps([{"number": 91, "headRefOid": "sha-91", "headRepositoryOwner": {"login": "acme"}}])
            if args[:2] == ("pr", "view") and args[-1] == "headRefOid":
                return json.dumps({"headRefOid": "sha-91"})
            if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
                return json.dumps({
                    "state": "OPEN", "isDraft": False, "headRefOid": "sha-91",
                    "baseRefName": "main", "headRepositoryOwner": {"login": "acme"},
                    "statusCheckRollup": [], "mergeCommit": None,
                })
            if args[:2] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": "main"}})
            if args[0] == "api" and "statuses" in args[1]:
                return json.dumps([{"context": "factory/review", "state": "success", "creator": {"login": "bot"}}])
            if args[:2] == ("pr", "merge"):
                return ""
            if args[:2] == ("pr", "view") and "mergeCommit,title,body" in args[-1]:
                return json.dumps({"mergeCommit": {"oid": "m-91"}, "title": "Timing", "body": ""})
            if args[:2] == ("release", "view"):
                raise FactoryError("release not found")
            if args[:2] == ("release", "create"):
                return f"https://github.com/acme/app/releases/tag/feature-{fid}\n"
            raise AssertionError(f"unexpected gh {args}")

        with mock.patch.object(feature, "_gh", side_effect=fake_gh):
            feature.advance(fid, now=t0 + timedelta(hours=8))
            r_rev = self.ok("feature", "show", fid)["run_id"]
            self.runner_state.statuses[r_rev] = "done"
            feature.advance(fid, now=t0 + timedelta(hours=10))  # reviewed = 2h, pr = 0h
            ask_id = self.ok("feature", "show", fid)["ask_id"]
            with store.lock():
                store.write("answers.json", {ask_id: {"choice": "merge", "at": store.iso(t0 + timedelta(hours=13))}})
            feature.advance(fid, now=t0 + timedelta(hours=14))  # own["released"] = 4h, took["released"] = 1h

        final = self.ok("feature", "show", fid)
        self.assertEqual(final["took"], {
            "idea": 0,
            "proto": 2.0,
            "validated": 3.0,
            "built": 3.0,
            "reviewed": 2.0,
            "pr": 0.0,
            "released": 1.0,
        })
        self.assertEqual(final["own"]["validated"], 3.0)
        self.assertEqual(final["own"]["released"], 4.0)


if __name__ == "__main__":
    unittest.main()
