import fcntl
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import cli, feature, runner, serve, store


class _FakeRunner:
    def __init__(self):
        self.launches = []

    def launch(self, brief, title, cwd=None):
        self.launches.append({"brief": brief, "title": title, "cwd": cwd})
        return f"run-{len(self.launches)}"


class FeaturesApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []},
            "multi": {"name": "Multi", "workspaces": [], "repos": ["acme/one", "acme/two"], "run_labels": []},
            "bare": {"name": "Bare", "workspaces": [], "repos": [], "run_labels": []},
        })
        store.save_project({
            "id": "proj-one", "product": "acme", "kind": "build", "name": "One Repo Proj",
            "feat": "", "prio": None, "next": [], "prs": [], "match": [],
            "phases": [{"name": "A", "total": 2, "merged": 0, "inPR": 0, "blocked": 0,
                        "start": "2026-10-01", "due": "2026-12-01"}],
            "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "proj-multi", "product": "multi", "kind": "build", "name": "Multi Repo Proj",
            "feat": "", "prio": None, "next": [], "prs": [], "match": [],
            "phases": [{"name": "A", "total": 2, "merged": 0, "inPR": 0, "blocked": 0,
                        "start": "2026-10-01", "due": "2026-12-01"}],
            "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "proj-bare", "product": "bare", "kind": "build", "name": "No Repo Proj",
            "feat": "", "prio": None, "next": [], "prs": [], "match": [],
            "phases": [{"name": "A", "total": 2, "merged": 0, "inPR": 0, "blocked": 0,
                        "start": "2026-10-01", "due": "2026-12-01"}],
            "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "proj-hidden", "product": "acme", "kind": "loop", "name": "Hidden Proj",
            "feat": "", "prio": None, "next": [], "prs": [], "match": [], "exps": [],
        })

        self.fake_runner = _FakeRunner()
        p1 = mock.patch.object(runner, "get", return_value=self.fake_runner)
        p2 = mock.patch.object(serve.relay, "trigger_delivery_async")
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def req(self, path, body=None, headers=None):
        if isinstance(body, dict) and body.get("action") == "create":
            body = {"answers": [{"q": "Which export?", "a": "CSV", "need": True}], **body}
        data = json.dumps(body).encode() if body is not None else None
        hdrs = {"Content-Type": "application/json", **(headers or {})} if data is not None else (headers or {})
        r = urllib.request.Request(self.base + path, data=data, headers=hdrs)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_auth_and_headers(self):
        k = "?k=" + self.key
        code, body = self.req("/api/features", {"action": "create", "project": "proj-one", "idea": "Add export"})
        self.assertEqual(code, 403)
        self.assertIn("key", body["error"])

        code, _ = self.req("/api/features?k=wrong", {"action": "create", "project": "proj-one", "idea": "Add export"})
        self.assertEqual(code, 403)

        code, _ = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "Add export"},
                           headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(code, 403)

    def test_create_defaults_repo_when_single_and_validates(self):
        k = "?k=" + self.key
        # Single-repo product omits repo -> defaults to acme/app
        code, rec = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "Export CSV"})
        self.assertEqual(code, 200)
        self.assertEqual(rec["id"], "f1")
        self.assertEqual(rec["repo"], "acme/app")
        self.assertEqual(rec["at"], 1)
        self.assertEqual(rec["cur"], "run")
        self.assertEqual(len(self.fake_runner.launches), 1)

        # Multi-repo product requires explicit repo
        code, err = self.req("/api/features" + k, {"action": "create", "project": "proj-multi", "idea": "Export CSV"})
        self.assertEqual(code, 400)
        self.assertIn("repo", err["error"])

        code, rec2 = self.req("/api/features" + k, {
            "action": "create", "project": "proj-multi", "idea": "Export JSON", "repo": "acme/two",
        })
        self.assertEqual(code, 200)
        self.assertEqual(rec2["repo"], "acme/two")

        # Zero-repo product requires explicit repo
        code, err = self.req("/api/features" + k, {"action": "create", "project": "proj-bare", "idea": "Export PDF"})
        self.assertEqual(code, 400)
        self.assertIn("repo", err["error"])

        # Idea length cap: 500 chars ok, 501 chars -> 400
        code, rec_500 = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "x" * 500})
        self.assertEqual(code, 200)
        self.assertEqual(len(rec_500["idea"]), 500)
        code, err_501 = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "x" * 501})
        self.assertEqual(code, 400)
        self.assertIn("500", err_501["error"])

    def test_an_idea_alone_is_refused(self):
        k = "?k=" + self.key
        for answers in (None, [], "x", [{"q": "Which?", "a": None, "need": True}], [{"q": "Which?", "a": "  ", "need": True}],
                        [{"q": "Which?", "a": "CSV", "need": False}], [{"q": "", "a": "CSV", "need": True}],
                        [{"q": "Which?", "a": "x" * 1001, "need": True}], [{"q": "Which?", "a": "CSV", "need": True}] * 5):
            code, err = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "Export", "answers": answers})
            self.assertEqual(code, 400, answers)
            self.assertIn("answer", err["error"])
        self.assertEqual(self.fake_runner.launches, [])

    def test_bad_inputs_return_400(self):
        k = "?k=" + self.key
        for bad in (
            "not-a-dict",
            {},
            {"action": "unknown"},
            {"action": "create"},
            {"action": "create", "project": "proj-one", "idea": "   "},
            {"action": "create", "project": "missing-proj", "idea": "Valid idea"},
            {"action": "create", "project": "proj-hidden", "idea": "Valid idea"},
            {"action": "create", "project": "proj-one", "idea": "Valid idea", "repo": "not-valid-repo"},
            {"action": "retry"},
            {"action": "retry", "id": ""},
            {"action": "retry", "id": "bad-id"},
            {"action": "retry", "id": "f999"},
        ):
            code, body = self.req("/api/features" + k, bad)
            self.assertEqual(code, 400, (bad, code, body))
            self.assertTrue(body.get("error"), bad)

    def test_retry_relaunches_failed_feature_and_rejects_non_failed(self):
        k = "?k=" + self.key
        _, rec = self.req("/api/features" + k, {"action": "create", "project": "proj-one", "idea": "SSO login"})
        fid = rec["id"]

        # Retry on running feature -> 400
        code, err = self.req("/api/features" + k, {"action": "retry", "id": fid})
        self.assertEqual(code, 400)
        self.assertIn("not fail", err["error"])

        # Mark failed at build stage (at=3)
        saved = store.read(f"features/{fid}.json", None)
        saved["at"] = 3
        saved["cur"] = "fail"
        saved["msg"] = "2 tests failed"
        store.write(f"features/{fid}.json", saved)

        # Busy lock on feature during retry -> 409 with message
        lock_path = store.path("features", f"{fid}.lock")
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                code, busy_body = self.req("/api/features" + k, {"action": "retry", "id": fid})
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        self.assertEqual(code, 409)
        self.assertEqual(busy_body, {"error": "the feature is being advanced right now; try again in a minute"})

        with mock.patch.object(feature, "_open_feature_pr", return_value=None):  # no PR yet: build again
            code, retried = self.req("/api/features" + k, {"action": "retry", "id": fid})
        self.assertEqual(code, 200)
        self.assertEqual(retried["cur"], "run")
        self.assertEqual(retried["at"], 3)
        self.assertIsNone(retried["msg"])
        self.assertEqual(len(self.fake_runner.launches), 2)

        # Even if feature.retry returns a summary dict, serve returns the full feature record
        saved2 = store.read(f"features/{fid}.json", None)
        saved2["at"] = 3
        saved2["cur"] = "fail"
        store.write(f"features/{fid}.json", saved2)
        with mock.patch.object(feature, "retry", return_value=({"id": fid, "action": "retried", "cur": "run"}, "ok")):
            code, full_rec = self.req("/api/features" + k, {"action": "retry", "id": fid})
        self.assertEqual(code, 200)
        self.assertEqual(full_rec["idea"], "SSO login")
        self.assertNotIn("action", full_rec)

    def test_proto_validate_and_merge_ask_endpoints_for_feature(self):
        k = "?k=" + self.key
        store.write_text("protos/acme-f1-csv/v1.html", "<p>proto</p>")
        store.save_protos([{
            "id": "acme-f1-csv", "product": "acme", "feature": "f1 CSV", "project": "proj-one",
            "versions": [{"v": 1, "status": "waiting", "date": "2026-10-20T10:00:00Z",
                          "file": "protos/acme-f1-csv/v1.html", "note": "", "look_at": [],
                          "decisions": None, "sent_back_reason": None, "pr": None, "agent": None, "thread": None}],
        }])
        ask = store.add_ask_item(
            "proj-one", "action", "Merge PR #12: CSV", "Merge and release", "ctx",
            [["merge", "Merge"], ["notnow", "Not now"]], "merge", "why", sender="feature", thread=None,
        )

        # Validate prototype via /api/protos
        code, resp = self.req("/api/protos" + k, {"id": "acme-f1-csv", "v": 1, "action": "validate", "reason": ""})
        self.assertEqual(code, 200)
        self.assertEqual(resp["version"]["status"], "validated")

        # Answer merge ask via /api/answers
        code, ans = self.req("/api/answers" + k, {ask["id"]: {"choice": "merge", "note": ""}})
        self.assertEqual(code, 200)
        self.assertEqual(ans[ask["id"]]["choice"], "merge")


if __name__ == "__main__":
    unittest.main()
