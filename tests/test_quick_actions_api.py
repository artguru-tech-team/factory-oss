"""POST /api/projects and POST /api/bugs: what the + New menu sends."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import serve, sources, store

TITLE = "Checkout button does nothing"


class QuickActionsApiTest(unittest.TestCase):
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
        self.rows, self.gh = [], []
        for name, side in (("gh_json", lambda *a, **k: self.rows), ("run", self._gh)):
            p = mock.patch.object(sources, name, side_effect=side)
            p.start()
            self.addCleanup(p.stop)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def _gh(self, *argv):
        self.gh.append(argv)
        return "https://github.com/acme/app/issues/42" if argv[:3] == ("gh", "issue", "create") else ""

    def post(self, path, body, key=None, **headers):
        url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/{path}?k={key or store.key()}"
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def created(self):
        argv = next(a for a in self.gh if a[:3] == ("gh", "issue", "create"))
        return {"repo": argv[argv.index("--repo") + 1], "title": argv[argv.index("--title") + 1],
                "body": argv[argv.index("--body") + 1],
                "labels": [argv[i + 1] for i, a in enumerate(argv) if a == "--label"]}

    def test_gates(self):
        for path, body in (("projects", {"product": "acme", "name": "Gift cards", "kind": "build"}),
                           ("bugs", {"product": "acme", "title": TITLE})):
            self.assertEqual(self.post(path, body, key="wrong")[0], 403)
            self.assertEqual(self.post(path, body, **{"Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(self.post(path, body, **{"Content-Type": "text/plain"})[0], 415)
        self.assertEqual((store.projects(), self.gh), ([], []))

    def test_build_project(self):
        code, p = self.post("projects", {"product": "acme", "name": "  Gift   cards ", "kind": "build"})
        self.assertEqual((code, p["id"], p["name"], p["phases"], p["series"]), (200, "gift-cards", "Gift cards", [], [[0, 0]]))
        self.assertEqual(store.find_project("gift-cards")["product"], "acme")
        # the id is unique across products, and fits 40 characters
        self.assertEqual(self.post("projects", {"product": "multi", "name": "Gift cards", "kind": "build"})[1]["id"], "gift-cards-2")
        # the page may not show a new project yet: creating it again must not store a second one
        code, res = self.post("projects", {"product": "acme", "name": "gift CARDS", "kind": "build"})
        self.assertEqual(code, 400)
        self.assertIn("already exists", res["error"])
        store.save_project({**store.find_project("gift-cards"), "closedAt": store.now_iso()})
        self.assertEqual(self.post("projects", {"product": "acme", "name": "Gift cards", "kind": "build"})[1]["id"], "gift-cards-3")
        for product in ("acme", "multi"):
            code, p = self.post("projects", {"product": product, "name": "long name " * 14, "kind": "build"})
            self.assertEqual(code, 200)
            store.check_id(p["id"])

    def test_loop_project_is_drawn(self):
        body = {"product": "acme", "name": "More sign-ups", "kind": "loop", "metric": "sign-ups", "baseline": 12, "target": 20}
        code, p = self.post("projects", body)
        self.assertEqual((code, p["exps"], p["target"]), (200, [["Baseline", 12, 1]], 20))
        self.assertIsNone(store.why_hidden(store.find_project(p["id"])))
        for bad in ({"metric": " "}, {"baseline": None}, {"baseline": "12"}, {"target": True}, {"target": 12}):
            self.assertEqual(self.post("projects", {**body, **bad})[0], 400, bad)
        self.assertEqual(len(store.projects()), 1)

    def test_project_refusals(self):
        ok = {"product": "acme", "name": "Gift cards", "kind": "build"}
        for bad in ([], {**ok, "product": "nope"}, {**ok, "product": ["acme"]}, {**ok, "name": "abc"},
                    {**ok, "name": 5}, {**ok, "name": "x" * 141}, {**ok, "kind": "run"}):
            self.assertEqual(self.post("projects", bad)[0], 400, bad)
        self.assertEqual(store.projects(), [])

    def test_bug_needs_only_a_title(self):
        code, res = self.post("bugs", {"product": "acme", "title": TITLE})
        self.assertEqual((code, res["number"], res["repo"]), (200, 42, "acme/app"))
        issue = self.created()
        self.assertIn("needs-recording", issue["labels"])  # nothing to work from: the fix lane waits
        self.assertIn("not given", issue["body"])
        self.assertIn("Reported in: the dashboard", issue["body"])

    def test_bug_with_only_comment_markers_as_steps_waits(self):
        self.assertEqual(self.post("bugs", {"product": "acme", "title": TITLE, "steps": "<!-- -->\n"})[0], 200)
        self.assertIn("needs-recording", self.created()["labels"])
        self.assertIn("not given", self.created()["body"])

    def test_bug_with_steps_goes_to_triage(self):
        code, _ = self.post("bugs", {"product": "acme", "title": "Refund @someone twice", "steps": "just open the cart"})
        self.assertEqual(code, 200)
        issue = self.created()
        self.assertNotIn("needs-recording", issue["labels"])
        self.assertIn("needs-human:money", issue["labels"])
        self.assertIn("just open the cart", issue["body"])
        self.assertNotIn("@someone", issue["title"])

    def test_bug_repo(self):
        self.assertEqual(self.post("bugs", {"product": "multi", "title": TITLE}), (400, {"error": "pick the repo"}))
        self.assertEqual(self.post("bugs", {"product": "bare", "title": TITLE})[0], 400)
        for repo in ("acme/app", "", ["acme/one"]):
            self.assertEqual(self.post("bugs", {"product": "multi", "title": TITLE, "repo": repo})[0], 400, repo)
        self.assertEqual(self.gh, [])
        self.assertEqual(self.post("bugs", {"product": "multi", "title": TITLE, "repo": "acme/two"})[0], 200)
        self.assertEqual(self.created()["repo"], "acme/two")

    def test_bug_repo_from_intake_json(self):
        store.write("intake.json", {"repos": {"multi": "acme/one"}, "jam_read": None})
        self.assertEqual(self.post("bugs", {"product": "multi", "title": TITLE})[0], 200)
        self.assertEqual(self.created()["repo"], "acme/one")

    def test_bug_already_reported(self):
        self.rows = [{"number": 7, "title": TITLE, "body": "", "state": "open", "state_reason": None, "closed_at": None}]
        code, res = self.post("bugs", {"product": "acme", "title": TITLE.upper()})
        self.assertEqual((code, res["repo"], res["duplicates"]), (409, "acme/app", [{"number": 7, "title": TITLE}]))
        self.assertFalse([a for a in self.gh if a[:3] == ("gh", "issue", "create")])
        self.assertEqual(self.post("bugs", {"product": "acme", "title": TITLE, "new": True})[0], 200)

    def test_bug_refusals(self):
        for bad in ({"title": "short"}, {"title": TITLE, "steps": 5}, {"title": TITLE, "steps": "x" * 2001}):
            self.assertEqual(self.post("bugs", {"product": "acme", **bad})[0], 400, bad)
        with mock.patch.object(sources, "run", side_effect=store.FactoryError("gh issue create failed: no network")):
            code, res = self.post("bugs", {"product": "acme", "title": TITLE})
        self.assertEqual(code, 400)
        self.assertIn("no network", res["error"])


if __name__ == "__main__":
    unittest.main()
