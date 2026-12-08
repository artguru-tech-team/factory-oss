"""POST /api/projects and POST /api/bugs: what the + New menu sends."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import assign, feature, intake, pm, relay, roadmap, serve, sources, store, sweep, uploads

TITLE = "Checkout button does nothing"
ANSWERS = [{"q": "Which shops?", "a": "All {of} them", "need": True}, {"q": "Which colour?", "a": None, "need": False}]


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
        if path in ("projects", "features") and isinstance(body, dict):
            body = {"answers": ANSWERS, **body}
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

    def files(self):
        """One uploaded file and one link, as the page sends them, and the file's id."""
        disk = mock.patch.object(uploads, "KEEP_FREE", 0)
        disk.start()
        self.addCleanup(disk.stop)
        uid = uploads.start("secret plan.png", 1)["id"]
        uploads.append(uid, 0, b"x")
        return [{"id": uid}, {"url": "https://example.com/video"}], uid

    def used(self, uid):
        u = uploads.meta(uid)["used"]
        return u["kind"], u["id"]

    def test_bug_files_show_links_and_ids_only(self):
        files, uid = self.files()
        code, res = self.post("bugs", {"product": "acme", "title": TITLE, "files": files})
        self.assertEqual(code, 200)
        issue = self.created()
        self.assertIn("https://example.com/video", issue["body"])
        self.assertIn(f"factory upload path {uid}", issue["body"])
        self.assertNotIn("secret plan", issue["body"])
        self.assertNotIn(self.tmp.name, issue["body"])
        self.assertNotIn("needs-recording", issue["labels"])
        self.assertEqual(issue["body"].splitlines()[-1], sweep.marker(intake.SOURCE, intake._slug(TITLE)))  # still last
        self.assertEqual(self.used(uid), ("bug", "acme/app#42"))

    def test_bug_jam_link_is_the_recording(self):
        store.write("intake.json", {"repos": {}, "jam_read": ["jam-read"]})
        with mock.patch.object(intake.subprocess, "run") as read:  # its console errors and URLs stay out: the form shows no preview
            self.post("bugs", {"product": "acme", "title": TITLE, "files": [{"url": "https://jam.dev/c/abc-1"}]})
        read.assert_not_called()
        issue = self.created()
        self.assertIn("Recording: https://jam.dev/c/abc-1", issue["body"])
        self.assertNotIn("Files and links", issue["body"])

    def test_bad_files_stop_every_action(self):
        store.add_project("acme", "build", "Gift cards")
        bad = [{"url": "javascript:alert(1)"}]
        with mock.patch.object(serve, "live_agent_threads", return_value={"t-1"}):
            for path, body in (("bugs", {"product": "acme", "title": TITLE}),
                               ("projects", {"product": "acme", "name": "Other", "kind": "build"}),
                               ("roadmap", {"action": "add", "product": "acme", "lane": "next", "title": "Idea"}),
                               ("messages", {"thread": "t-1", "text": "hello"}),
                               ("features", {"action": "create", "project": "gift-cards", "idea": "an idea"}),
                               ("assign", {"project": "gift-cards", "mode": "new", "provider": "claude", "brief": "go"})):
                code, res = self.post(path, {**body, "files": bad})
                self.assertEqual((code, "link" in res["error"]), (400, True), path)
        self.assertEqual((len(store.projects()), self.gh, roadmap.load()["items"], relay.load_outbox()), (1, [], [], []))

    def test_project_files_reach_its_agents(self):
        files, uid = self.files()
        _, p = self.post("projects", {"product": "acme", "name": "Gift cards", "kind": "build", "files": files})
        self.assertEqual(self.used(uid), ("project", "gift-cards"))
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), mock.patch.object(relay, "trigger_delivery_async"):
            code, entry = self.post("assign", {"project": p["id"], "mode": "new", "provider": "claude", "brief": "go",
                                               "files": [{"url": "https://example.com/more"}]})
        self.assertEqual(code, 200)
        for part in ("All {of} them", uploads.file_path(uid), "https://example.com/video", "https://example.com/more"):
            self.assertIn(part, entry["raw"])
        # an agent started any other way gets them too
        now = datetime.now(timezone.utc)
        obj, text = pm.project_brief(p["id"])
        self.assertEqual(obj["files"], [f"- {uploads.file_path(uid)} (secret plan.png)", "- https://example.com/video"])
        rec = {"id": "f1", "idea": "an idea", "repo": "acme/app", "project": p["id"], "product": "acme", "files": [{"url": "https://example.com/own"}]}
        first = pm._agent_brief("prototype", p["id"], now)[1]
        store.write("protos.json", [{"id": "acme-cards", "product": "acme", "feature": "Cards", "project": p["id"], "versions": [
            {"v": 1, "status": "sent-back", "sent_back_reason": "too slow", "date": store.iso(now)}]}])
        again = pm._agent_brief("prototype", p["id"], now)[1]
        self.assertIn("do not start from zero", again)
        for brief in (text, first, again, feature._proto_brief(rec), feature._build_brief(rec)):
            self.assertIn(uploads.file_path(uid), brief)
            self.assertIn("https://example.com/video", brief)
            self.assertIn("All {of} them", brief)
        # the project's answers and files come after the feature's own: both number their questions from 1
        own, _, about = feature._build_brief(rec).partition("About the whole project:")
        self.assertIn("https://example.com/own", own)
        self.assertNotIn("https://example.com/video", own)
        self.assertIn("1. Which shops?", about)

    def test_project_needs_answers_and_keeps_them(self):
        body = {"product": "acme", "name": "Gift cards", "kind": "build"}
        self.assertEqual(self.post("projects", {**body, "answers": None})[0], 400)
        self.assertEqual(store.projects(), [])
        _, p = self.post("projects", body)
        self.assertEqual(p["answers"], ANSWERS)
        self.assertIn("Which shops?", pm.project_brief("gift-cards")[1])

    def test_message_and_roadmap_files(self):
        files, uid = self.files()
        with mock.patch.object(serve, "live_agent_threads", return_value={"t-1"}), mock.patch.object(relay, "trigger_delivery_async"):
            code, entry = self.post("messages", {"thread": "t-1", "text": "look", "files": files})
        self.assertEqual(code, 200)
        self.assertTrue(entry["raw"].startswith("look\n\nFiles and links"))
        self.assertIn(uploads.file_path(uid), entry["raw"])
        code, res = self.post("roadmap", {"action": "add", "product": "acme", "lane": "next", "title": "Idea", "files": files})
        self.assertEqual((code, res["item"]["note"]),
                         (200, f"Files and links:\nfactory upload path {uid}\nhttps://example.com/video"))
        self.assertEqual(self.used(uid), ("roadmap", res["item"]["id"]))

    def test_feature_files_are_in_both_briefs(self):
        store.add_project("acme", "build", "Gift cards", pid="gift")
        store.save_project({**store.find_project("gift"), "phases": [
            {"name": "Build", "merged": 0, "total": 1, "start": "2026-01-01", "due": "2026-02-01", "inPR": 0, "blocked": 0}]})
        files, uid = self.files()
        with mock.patch.object(feature, "_launch", return_value="run-1") as launch, mock.patch.object(relay, "trigger_delivery_async"):
            code, rec = self.post("features", {"action": "create", "project": "gift", "idea": "use {braces}", "files": files})
        self.assertEqual(code, 200, rec)
        for brief in (launch.call_args[0][0], feature._build_brief(rec)):
            self.assertIn("use {braces}\n\nThe owner's answers about it:\n1. Which shops?\n   All {of} them\n2. Which colour?\n   You decide, and say what you chose.\n\nFiles and links", brief)
            self.assertIn(uploads.file_path(uid), brief)
        self.assertEqual(self.used(uid), ("feature", rec["id"]))
        rec.pop("files"), rec.pop("answers")  # a feature from before these fields
        self.assertIn("use {braces}\n\nImplement", feature._build_brief(rec))


if __name__ == "__main__":
    unittest.main()
