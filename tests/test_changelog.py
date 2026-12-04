"""Tests for Ship > Changelog: GET /api/changelog, repo tracking (#70), sync cap, and comms.due() invariance."""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
import threading
import urllib.error
import urllib.request
from unittest import mock

from factory import access_jwt, cli, comms, release, serve, sources, store

TUNIS = release.TUNIS


class ChangelogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        with store.lock():
            r = release.release()
            r["products"]["app"] = {
                "repo": "acme/app", "flow": "pr", "base": "develop", "head": "main",
                "thread": "t-app", "red_paths": [], "project": "p-app", "mode": "live", "checks": [],
                "display_name": "App", "color": "#4670cf",
                "comms": {"langs": ["en", "fr"], "audiences": ["users"], "internal_scopes": ["cli"]},
            }
            r["products"]["web"] = {
                "repo": "acme/web", "flow": "release-branch", "base": "develop", "head": "main",
                "thread": "t-web", "red_paths": [], "project": "p-web", "mode": "shadow", "checks": [],
                "display_name": "Web", "color": "#02b8cc",
                "comms": {"langs": ["en"], "audiences": ["users"], "internal_scopes": []},
            }
            r["products"]["tools"] = {
                "repo": "acme/tools", "flow": "factory", "base": "main", "head": "main",
                "thread": None, "red_paths": [], "project": "p-tools", "mode": "live", "checks": [],
                "display_name": "Tools", "color": "#e4f222",
            }
            release.save_release(r)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.key = store.key()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        os.environ.pop("FACTORY_HOME", None)

    def req(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        hdrs = dict(headers or {})
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=hdrs)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def _mock_gh_repos(self, by_repo):
        def fake_gh(*args):
            # Extract owner/name from -f owner=X -f name=Y
            owner = name = ""
            for i, a in enumerate(args):
                if a == "-f" and i + 1 < len(args):
                    if args[i + 1].startswith("owner="):
                        owner = args[i + 1].split("=", 1)[1]
                    elif args[i + 1].startswith("name="):
                        name = args[i + 1].split("=", 1)[1]
            repo = f"{owner}/{name}"
            prs = by_repo.get(repo, {})
            if prs is None:
                raise RuntimeError(f"502 from GitHub for {repo}")
            return {"data": {"repository": {f"pr_{n}": v for n, v in prs.items()}}}
        return fake_gh

    def test_shipped_and_changelog_store_repo_and_survive_repo_change(self):
        fake = self._mock_gh_repos({
            "acme/app": {
                10: {"number": 10, "title": "feat: old repo feature", "body": "old secret body",
                     "url": "https://github.com/acme/app/pull/10", "mergedAt": "2026-11-10T07:00:00Z",
                     "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}},
            },
            "acme/app-v2": {
                10: {"number": 10, "title": "fix: new repo bugfix", "body": "new secret body",
                     "url": "https://github.com/acme/app-v2/pull/10", "mergedAt": "2026-11-20T07:00:00Z",
                     "author": {"login": "bob", "__typename": "User"}, "labels": {"nodes": []}},
            },
        })
        t1 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
        with mock.patch("factory.sources.gh_json", side_effect=fake):
            ev1 = release.record("app", "shipped", prs=[10], sha="sha1", now=t1)
            self.assertEqual(ev1["repo"], "acme/app")
            cl1, _ = comms.changelog("app", at=ev1["at"])
            self.assertEqual(cl1["repo"], "acme/app")

            cli.main(["release", "product", "set", "app", "--repo", "acme/app-v2"])
            ev2 = release.record("app", "shipped", prs=[10], sha="sha2", now=t2)
            self.assertEqual(ev2["repo"], "acme/app-v2")
            cl2, _ = comms.changelog("app", at=ev2["at"])
            self.assertEqual(cl2["repo"], "acme/app-v2")

        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        data = json.loads(out)
        app_rels = [r for r in data["releases"] if r["product"] == "app"]
        self.assertEqual(len(app_rels), 2)
        new_rel, old_rel = app_rels[0], app_rels[1]
        self.assertEqual(new_rel["items"][0]["repo"], "acme/app-v2")
        self.assertEqual(new_rel["items"][0]["url"], "https://github.com/acme/app-v2/pull/10")
        self.assertEqual(new_rel["items"][0]["title"], "fix: new repo bugfix")
        self.assertEqual(old_rel["items"][0]["repo"], "acme/app")
        self.assertEqual(old_rel["items"][0]["url"], "https://github.com/acme/app/pull/10")
        self.assertEqual(old_rel["items"][0]["title"], "feat: old repo feature")

    def test_old_entry_without_repo_hides_link_and_wrong_title_on_mismatch(self):
        # Product currently points to acme/tools-new, while an old stored entry (no repo field) points to acme/tools-old
        with store.lock():
            r = release.release()
            r["products"]["tools"]["repo"] = "acme/tools-new"
            r["journal"].append({"at": "2026-11-15T10:00:00Z", "product": "tools", "event": "shipped", "prs": [12], "sha": "abc"})
            release.save_release(r)
            c = comms.comms()
            c["changelogs"]["tools@2026-11-15T10:00:00Z"] = {
                "product": "tools", "at": "2026-11-15T10:00:00Z", "label": "2026-11-15",
                "items": [{
                    "n": 12,
                    "title": "feat: unrelated PR from old repo",
                    "url": "https://github.com/acme/tools-old/pull/12",
                    "group": "internal", "big": False, "reason": "internal product", "body": "should not leak",
                }],
            }
            comms.save_comms(c)

        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        self.assertNotIn("unrelated PR from old repo", out)
        self.assertNotIn("tools-old", out)
        self.assertNotIn("should not leak", out)
        data = json.loads(out)
        item = data["releases"][0]["items"][0]
        self.assertEqual(item["n"], 12)
        self.assertEqual(item["url"], "")
        self.assertEqual(item["repo"], "")
        self.assertEqual(item["title"], "")
        self.assertTrue(item["repoMismatch"])
        self.assertEqual(item["sentence"], "PR #12")

    def test_sync_changelogs_stores_non_comms_with_cap_newest_first(self):
        t0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        for i in range(1, 5):
            prs = [] if i == 3 else [100 + i]
            release.record("tools", "shipped", prs=prs, sha=f"s{i}", now=t0 + timedelta(days=i))

        fake = self._mock_gh_repos({
            "acme/tools": {
                101: {"number": 101, "title": "feat: add audit command", "body": "Roadmap: FEAT-1",
                      "url": "https://github.com/acme/tools/pull/101",
                      "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": [{"name": "big"}]}},
                102: {"number": 102, "title": "[agent] fix: handle empty stdin", "body": "",
                      "url": "https://github.com/acme/tools/pull/102",
                      "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}},
                104: {"number": 104, "title": "docs: update readme", "body": "",
                      "url": "https://github.com/acme/tools/pull/104",
                      "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}},
            }
        })
        with mock.patch("factory.sources.gh_json", side_effect=fake):
            res1 = comms.sync_changelogs(now=t0 + timedelta(days=10), max_calls=2)
            self.assertEqual(res1["calls"], 2)
            # Newest first: day 4 (#104), day 3 (0 prs, 0 gh calls), day 2 (#102)
            self.assertEqual(len(res1["stored"]), 3)
            c_data = comms.comms()
            self.assertIn(f"tools@{store.iso(t0 + timedelta(days=4))}", c_data["changelogs"])
            self.assertIn(f"tools@{store.iso(t0 + timedelta(days=3))}", c_data["changelogs"])
            self.assertIn(f"tools@{store.iso(t0 + timedelta(days=2))}", c_data["changelogs"])
            self.assertNotIn(f"tools@{store.iso(t0 + timedelta(days=1))}", c_data["changelogs"])

            # Second run picks up day 1
            res2 = comms.sync_changelogs(now=t0 + timedelta(days=10), max_calls=2)
            self.assertEqual(res2["calls"], 1)
            self.assertEqual(len(res2["stored"]), 1)

        # Stored entries for non-comms product remain internal and never sendable
        c_data = comms.comms()
        self.assertNotIn("tools", c_data["since"])
        self.assertEqual(c_data["jobs"], {})
        self.assertEqual(comms.due("tools"), [])
        cl_day2 = c_data["changelogs"][f"tools@{store.iso(t0 + timedelta(days=2))}"]
        self.assertEqual(cl_day2["items"][0]["group"], "internal")
        self.assertEqual(cl_day2["items"][0]["reason"], "internal product")
        with self.assertRaises(comms.CommsValidationError):
            comms.set_copy(f"tools@{store.iso(t0 + timedelta(days=2))}", {"102": {"en": "Nope"}})

        # Display groups come from PR title prefix, separate from stored group
        self.assertEqual(comms.display_group("tools", {"title": "feat: add audit command"}), "new")
        self.assertEqual(comms.display_group("tools", {"title": "[agent] fix: handle empty stdin"}), "fixed")
        self.assertEqual(comms.display_group("tools", {"title": "docs: update readme"}), "internal")
        self.assertEqual(comms.display_group("tools", {"title": "perf: speed up scan"}), "improved")

    def test_comms_due_identical_before_and_after_for_mixed_set(self):
        now = datetime(2026, 11, 13, 11, 0, tzinfo=TUNIS)  # Friday 11:00 Tunis
        t_ship = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        release.record("app", "shipped", prs=[10, 11], sha="a1", now=t_ship)
        release.record("web", "shipped", prs=[20], sha="w1", now=t_ship)
        release.record("tools", "shipped", prs=[30], sha="t1", now=t_ship)

        fake = self._mock_gh_repos({
            "acme/app": {
                10: {"number": 10, "title": "feat: big app feature", "body": "Roadmap: FEAT-10",
                     "url": "https://github.com/acme/app/pull/10",
                     "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": [{"name": "big"}]}},
                11: {"number": 11, "title": "fix: small app fix", "body": "",
                     "url": "https://github.com/acme/app/pull/11",
                     "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}},
            },
            "acme/web": {
                20: {"number": 20, "title": "feat: big web feature", "body": "",
                     "url": "https://github.com/acme/web/pull/20",
                     "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": [{"name": "big"}]}},
            },
            "acme/tools": {
                30: {"number": 30, "title": "feat: big tools feature", "body": "Roadmap: FEAT-30",
                     "url": "https://github.com/acme/tools/pull/30",
                     "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": [{"name": "big"}]}},
            },
        })
        with mock.patch("factory.sources.gh_json", side_effect=fake):
            before = {p: copy.deepcopy(comms.due(p, now=now, write=True)) for p in ("app", "web", "tools")}
            since_before = copy.deepcopy(comms.comms()["since"])
            jobs_before = copy.deepcopy(comms.comms()["jobs"])

            # Sync missing changelogs (including non-comms "tools" and shadow "web")
            comms.sync_changelogs(now=now)
            after = {p: comms.due(p, now=now, write=True) for p in ("app", "web", "tools")}

        self.assertEqual(before, after)
        self.assertEqual(comms.comms()["since"], since_before)
        self.assertEqual(comms.comms()["jobs"], jobs_before)
        self.assertEqual(after["tools"], [])
        self.assertIn("tools@" + store.iso(t_ship), comms.comms()["changelogs"])

    def test_endpoint_access_rules_no_gh_no_write_no_body(self):
        self.assertEqual(self.req("/api/changelog")[0], 403)
        self.assertEqual(self.req("/api/changelog?k=wrong")[0], 403)
        self.assertEqual(self.req("/api/changelog", headers={"Cf-Ray": "x"})[0], 403)
        self.assertEqual(self.req(f"/api/changelog?k={self.key}", {"x": 1})[0], 404)

        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
             mock.patch.object(access_jwt, "is_person", return_value=True):
            self.assertEqual(self.req("/api/changelog", headers=tunnel)[0], 200)

        t1 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        release.record("app", "shipped", prs=[10], sha="s10", now=t1)
        with store.lock():
            c = comms.comms()
            c["changelogs"][f"app@{store.iso(t1)}"] = {
                "product": "app", "at": store.iso(t1), "repo": "acme/app", "label": "2026-11-10",
                "items": [{"n": 10, "title": "feat: ok", "url": "https://github.com/acme/app/pull/10",
                           "group": "new", "big": False, "body": "TOP_SECRET_PR_BODY_TEXT"}],
            }
            comms.save_comms(c)

        with mock.patch("factory.sources.gh_json", side_effect=AssertionError("must not call gh")), \
             mock.patch("factory.release.unreleased_prs", side_effect=AssertionError("must not call gh")), \
             mock.patch("factory.store.write", side_effect=AssertionError("must not write")):
            code, out = self.req(f"/api/changelog?k={self.key}")
            self.assertEqual(code, 200)
            self.assertNotIn("TOP_SECRET_PR_BODY_TEXT", out)
            data = json.loads(out)
            self.assertNotIn("body", data["releases"][0]["items"][0])

    def test_endpoint_states_rolled_back_relanded_rolling_out_unreadable_and_coming_next(self):
        t1 = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        t3 = datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc)
        t4 = datetime(2026, 11, 11, 9, 0, tzinfo=timezone.utc)
        t5 = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)

        release.record("app", "started", prs=[10], now=t1)
        release.record("app", "shipped", prs=[10], sha="s10", now=t2)
        release.record("app", "rolled-back", prs=[10], sha="s10", note="https://github.com/acme/app/issues/99", now=t3)
        release.reland.__wrapped__ if hasattr(release.reland, "__wrapped__") else None
        # Add relanded event directly to avoid gh call in release.reland
        with store.lock():
            r = release.release()
            r["journal"].append({"at": store.iso(t4), "product": "app", "event": "relanded", "prs": [10], "sha": None, "note": "false alarm"})
            r["products"]["web"]["mode"] = "live"
            r["queue"] = {
                "at": store.iso(t4),
                "products": {
                    "app": {"pipe": {"open": 1, "dev": [{"number": 15, "title": "fix: queue fix", "mergedAt": store.iso(t4)}], "rel": []}, "error": None},
                    "web": {"pipe": {"open": 0, "dev": [], "rel": [], "error": "gh 502 error"}, "error": "gh 502 error"},
                },
            }
            release.save_release(r)
            c = comms.comms()
            c["changelogs"][f"app@{store.iso(t2)}"] = {
                "product": "app", "at": store.iso(t2), "repo": "acme/app", "label": "2026-11-10",
                "items": [{"n": 10, "title": "feat: search", "url": "https://github.com/acme/app/pull/10",
                           "group": "new", "big": True, "copy": {"en": "Search is faster.", "fr": "La recherche est plus rapide."}}],
            }
            comms.save_comms(c)

        release.record("web", "started", prs=[20], now=datetime.now(timezone.utc) - timedelta(hours=1))
        release.record("tools", "shipped", prs=[30], sha="t30", now=t5)

        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        data = json.loads(out)

        # Rolling out for web
        web_rels = [x for x in data["releases"] if x["product"] == "web"]
        self.assertEqual(web_rels[0]["status"], "rolling-out")
        self.assertEqual(data["comingNext"]["web"]["error"], "gh 502 error")

        # Rolled-back + relanded + comingNext for app
        app_rb = [x for x in data["releases"] if x["product"] == "app" and x["status"] == "rolled-back"][0]
        self.assertEqual(app_rb["issueUrl"], "https://github.com/acme/app/issues/99")
        self.assertEqual(app_rb["relandedAt"], store.iso(t4))
        self.assertEqual(app_rb["relandNote"], "false alarm")
        app_ship = [x for x in data["releases"] if x["product"] == "app" and x["status"] == "shipped"][0]
        self.assertEqual(app_ship["items"][0]["sentence"], "Search is faster.")
        self.assertFalse(app_ship["items"][0]["draft"])
        self.assertEqual(app_ship["items"][0]["copies"], {"fr": "La recherche est plus rapide."})
        self.assertTrue(data["comingNext"]["app"]["hold"])
        self.assertEqual(data["comingNext"]["app"]["items"][0]["n"], 15)

        # Relanded while hold stays, plus pendingSync release and comingNext classification for comms product
        self.assertEqual(data["comingNext"]["app"]["hold"], True)
        self.assertEqual(data["comingNext"]["app"]["holdIssueUrl"], "https://github.com/acme/app/issues/99")
        self.assertNotIn("https://", data["comingNext"]["app"]["waitReason"])
        app_prod = [p for p in data["products"] if p["id"] == "app"][0]
        self.assertTrue(app_prod["hold"])
        self.assertEqual(data["comingNext"]["app"]["items"][0]["group"], "fixed")

    def test_wrong_facts_backend_classification_reland_pending_sync_and_title_trim(self):
        t1 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 11, 9, 0, tzinfo=timezone.utc)
        t3 = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)
        t4 = datetime(2026, 11, 13, 9, 0, tzinfo=timezone.utc)

        # 1. Shipped -> rolled-back -> relanded while hold stays
        release.record("app", "shipped", prs=[10], sha="s10", now=t1)
        release.record("app", "rolled-back", prs=[10], sha="s10", note="https://github.com/acme/app/issues/88", now=t2)
        with store.lock():
            r = release.release()
            r["journal"].append({"at": store.iso(t3), "product": "app", "event": "relanded", "prs": [10], "sha": None, "note": "back in plan"})
            # 3. Unsynced shipped release (no comms.changelogs entry yet)
            r["journal"].append({"at": store.iso(t4), "product": "web", "event": "shipped", "prs": [41, 42], "sha": "w42", "repo": "acme/web", "note": ""})
            # 2. Coming next items on a comms product (app) with no stored group
            r["queue"] = {
                "at": store.iso(t4),
                "products": {
                    "app": {"pipe": {"dev": [
                        {"number": 21, "title": "feat(pay): add checkout (FEAT-182 P7u3)", "mergedAt": store.iso(t4)},
                        {"number": 22, "title": "[agent] fix: handle 404 (#1234)", "mergedAt": store.iso(t4)},
                        {"number": 23, "title": "docs: update guide (Unit 3)", "mergedAt": store.iso(t4)},
                        {"number": 24, "title": "perf: speed up query (GET /fast)", "mergedAt": store.iso(t4)},
                    ], "rel": []}, "error": None},
                },
            }
            release.save_release(r)

        # 2. display_group classifies unsynced/coming items on comms product from title prefix
        self.assertEqual(comms.display_group("app", {"title": "feat(pay): add checkout"}), "new")
        self.assertEqual(comms.display_group("app", {"title": "[agent] fix: handle 404"}), "fixed")
        self.assertEqual(comms.display_group("app", {"title": "docs: update guide"}), "internal")
        self.assertEqual(comms.display_group("app", {"title": "perf: speed up query"}), "improved")
        # Stored comms group is preserved when present
        self.assertEqual(comms.display_group("app", {"title": "feat: internal feature", "group": "internal"}), "internal")

        # 9. clean_pr_title cuts trailing (#1234), (Unit 3), (FEAT-182 P7u3)
        self.assertEqual(comms.clean_pr_title("feat(pay): add checkout (FEAT-182 P7u3)"), "Add checkout")
        self.assertEqual(comms.clean_pr_title("[agent] fix: handle 404 (#1234)"), "Handle 404")
        self.assertEqual(comms.clean_pr_title("docs: update guide (Unit 3)"), "Update guide")
        self.assertEqual(comms.clean_pr_title("feat(dash): onboarding card (phase 4, unit 2)"), "Onboarding card")
        self.assertEqual(comms.clean_pr_title("feat(auth): sign token (GET /fast)"), "Sign token (GET /fast)")

        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        data = json.loads(out)

        app_prod = next(p for p in data["products"] if p["id"] == "app")
        self.assertTrue(app_prod["hold"])
        app_ship = [x for x in data["releases"] if x["product"] == "app" and x["status"] == "shipped"]
        self.assertEqual(len(app_ship), 1)
        self.assertEqual(app_ship[0]["at"], store.iso(t1))

        cn_app = data["comingNext"]["app"]
        self.assertTrue(cn_app["hold"])
        self.assertEqual(cn_app["holdIssueUrl"], "https://github.com/acme/app/issues/88")
        self.assertNotIn("https://", cn_app["waitReason"])
        by_n = {it["n"]: it for it in cn_app["items"]}
        self.assertEqual(by_n[21]["group"], "new")
        self.assertEqual(by_n[21]["sentence"], "Add checkout")
        self.assertEqual(by_n[22]["group"], "fixed")
        self.assertEqual(by_n[22]["sentence"], "Handle 404")
        self.assertEqual(by_n[23]["group"], "internal")
        self.assertEqual(by_n[23]["sentence"], "Update guide")
        self.assertEqual(by_n[24]["group"], "improved")
        self.assertEqual(by_n[24]["sentence"], "Speed up query (GET /fast)")

        web_rel = next(x for x in data["releases"] if x["product"] == "web")
        self.assertTrue(web_rel["pendingSync"])
        self.assertEqual(len(web_rel["items"]), 2)

        # Corrupt comms.json -> app shipped becomes unreadable, tools/web/comingNext still returned
        with open(store.path("comms.json"), "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        data2 = json.loads(out)
        self.assertTrue(data2["commsError"])
        app_ship2 = [x for x in data2["releases"] if x["product"] == "app" and x["status"] == "shipped" or (x["product"] == "app" and x["status"] == "unreadable")][0]
        self.assertEqual(app_ship2["status"], "unreadable")
        self.assertEqual(len(data2["products"]), 3)

    # ---- review round 1 ----
    def _journal(self, *events):
        with store.lock():
            r = release.release()
            r["journal"].extend(events)
            release.save_release(r)

    def _api(self):
        code, out = self.req(f"/api/changelog?k={self.key}")
        self.assertEqual(code, 200)
        return json.loads(out)

    def test_rolled_back_change_is_not_live(self):
        t = lambda d, h: store.iso(datetime(2026, 11, d, h, 0, tzinfo=timezone.utc))
        self._journal(
            {"at": t(10, 9), "product": "tools", "event": "shipped", "prs": [1, 2], "sha": "a", "repo": "acme/tools"},
            {"at": t(11, 9), "product": "tools", "event": "rolled-back", "prs": [1], "sha": "a", "repo": "acme/tools", "note": ""},
            {"at": t(12, 9), "product": "tools", "event": "shipped", "prs": [3], "sha": "b", "repo": "acme/tools"},
        )
        rels = {r["at"]: r for r in self._api()["releases"] if r["product"] == "tools"}
        live = {it["n"]: it["live"] for r in rels.values() if r["status"] == "shipped" for it in r["items"]}
        self.assertEqual(live, {1: False, 2: True, 3: True})

    def test_rollback_failed_keeps_its_own_status(self):
        self._journal(
            {"at": "2026-11-10T09:00:00Z", "product": "tools", "event": "shipped", "prs": [1], "sha": "a", "repo": "acme/tools"},
            {"at": "2026-11-11T09:00:00Z", "product": "tools", "event": "rollback-failed", "prs": [1], "sha": "a", "repo": "acme/tools", "note": ""},
        )
        rels = [r for r in self._api()["releases"] if r["product"] == "tools"]
        self.assertEqual(rels[0]["status"], "rollback-failed")
        self.assertEqual(rels[1]["items"][0]["live"], True)

    def test_started_without_end_is_going_out_only_for_six_hours(self):
        now = datetime.now(timezone.utc)
        self._journal({"at": store.iso(now - timedelta(hours=2)), "product": "tools", "event": "started", "prs": [], "repo": "acme/tools"})
        self.assertEqual([r["status"] for r in self._api()["releases"] if r["product"] == "tools"], ["rolling-out"])
        with store.lock():
            r = release.release()
            r["journal"][-1]["at"] = store.iso(now - timedelta(hours=7))
            release.save_release(r)
        self.assertEqual([r["status"] for r in self._api()["releases"] if r["product"] == "tools"], ["stale-rollout"])

    def test_a_rollback_after_a_repo_move_marks_the_change_not_live(self):
        t0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        release.record("tools", "shipped", prs=[5], sha="a", now=t0)
        data = release.release()
        data["journal"][-1]["repo"] = "acme/old-tools"
        release.save_release(data)
        release.record("tools", "shipped", prs=[5], sha="b", now=t0 + timedelta(days=1))
        release.record("tools", "rolled-back", prs=[5], now=t0 + timedelta(days=2))
        self.assertEqual(release.release()["journal"][-1]["repo"], release.release()["products"]["tools"]["repo"])
        for strip in (False, True):  # today's entry, and one written before entries had a repo
            if strip:
                data = release.release()
                data["journal"][-1].pop("repo")
                release.save_release(data)
            live = {r["sha"]: r["items"][0]["live"] for r in serve.changelog_data()["releases"] if r["status"] == "shipped" and r["product"] == "tools"}
            self.assertEqual(live, {"a": True, "b": False}, strip)

    def test_a_rollback_recorded_after_the_move_belongs_to_the_release_it_undoes(self):
        t0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        release.record("tools", "shipped", prs=[5], sha="a", now=t0)
        data = release.release()
        old = data["products"]["tools"]["repo"]
        data["products"]["tools"]["repo"] = "acme/new-tools"
        release.save_release(data)
        release.record("tools", "rolled-back", prs=[5], now=t0 + timedelta(days=1))
        self.assertEqual(release.release()["journal"][-1]["repo"], old)
        live = lambda: {r["sha"]: r["items"][0]["live"] for r in serve.changelog_data()["releases"] if r["status"] == "shipped" and r["product"] == "tools"}
        self.assertEqual(live(), {"a": False})
        release.record("tools", "shipped", prs=[5], sha="b", now=t0 + timedelta(days=2))  # another #5, in the new repo
        self.assertEqual(live(), {"a": False, "b": True})

    def test_sync_failure_is_remembered_backs_off_and_does_not_block_older(self):
        t0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
        release.record("tools", "shipped", prs=[101], sha="old", now=t0)
        release.record("tools", "shipped", prs=[102], sha="new", now=t0 + timedelta(days=1))
        now = t0 + timedelta(days=5)
        ok = {"number": 101, "title": "feat: ok", "body": "", "url": "https://github.com/acme/tools/pull/101",
              "author": {"login": "a", "__typename": "User"}, "labels": {"nodes": []}}
        bad_key = f"tools@{store.iso(t0 + timedelta(days=1))}"
        gh = mock.Mock(side_effect=self._mock_gh_repos({"acme/tools": {101: ok}}))
        real = comms.changelog

        def flaky(prod, at=None, **kw):
            if at == store.iso(t0 + timedelta(days=1)):
                raise RuntimeError("boom /secret/path")
            return real(prod, at=at, **kw)
        with mock.patch("factory.sources.gh_json", gh), mock.patch("factory.comms.changelog", side_effect=flaky) as ch:
            res = comms.sync_changelogs(now=now, max_calls=1)
            self.assertEqual((res["stored"], res["calls"]), ([], 1))  # the cap is a cap, failures included
            f = comms.comms()["changelog_failures"][bad_key]
            self.assertEqual(f["count"], 1)
            self.assertEqual(f["next_try"], store.iso(now + timedelta(hours=1)))
            res = comms.sync_changelogs(now=now + timedelta(minutes=10), max_calls=1)
            self.assertEqual(len(res["stored"]), 1)  # the failing one waits, so the older one gets its turn
            n = ch.call_count
            comms.sync_changelogs(now=now + timedelta(minutes=30), max_calls=5)
            self.assertEqual(ch.call_count, n)  # still backing off
            comms.sync_changelogs(now=now + timedelta(hours=1, minutes=1), max_calls=5)
            f = comms.comms()["changelog_failures"][bad_key]
            self.assertEqual((f["count"], f["next_try"]), (2, store.iso(now + timedelta(hours=1, minutes=1) + timedelta(hours=2))))
            for i in range(12):
                comms.sync_changelogs(now=now + timedelta(days=2 + i), max_calls=5)
            f = comms.comms()["changelog_failures"][bad_key]
            self.assertEqual(datetime.fromisoformat(f["next_try"].replace("Z", "+00:00")) - (now + timedelta(days=13)), timedelta(hours=24))

    def test_malformed_journal_entries_never_stop_sync_or_relay(self):
        self._journal("junk", {"at": 123, "product": "tools", "event": "shipped", "prs": "x"},
                      {"at": "nope", "product": "tools", "event": "shipped", "prs": [1]},
                      {"at": "2026-11-10T09:00:00Z", "product": "tools", "event": "shipped", "prs": [], "repo": 7})
        before = copy.deepcopy(comms.comms())
        res = comms.sync_changelogs(now=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(res["errors"], {})
        after = comms.comms()
        for k in ("since", "jobs"):
            self.assertEqual(before[k], after[k])
        comms.relay(now=datetime(2026, 12, 1, tzinfo=timezone.utc))  # must not raise

    def test_repo_move_lookups_keyed_by_repo_and_number(self):
        with store.lock():
            r = release.release()
            r["products"]["tools"]["repo"] = "acme/tools-new"
            r["queue"] = {"at": store.iso(datetime.now(timezone.utc)), "products": {"tools": {"pipe": {"dev": [
                {"number": 10, "title": "feat: NEW repo title", "mergedAt": "2026-11-20T07:00:00Z", "repo": "acme/tools-new"}], "rel": []}}}}
            release.save_release(r)
        old_key = "tools@2026-11-10T09:00:00Z"
        with store.lock():
            c = comms.comms()
            c["changelogs"][old_key] = {"product": "tools", "at": "2026-11-10T09:00:00Z", "repo": "acme/tools", "sha": "a",
                                        "items": [{"n": 10, "title": "feat: OLD repo title", "repo": "acme/tools", "group": "internal"}]}
            comms.save_comms(c)
        self._journal(
            {"at": "2026-11-10T09:00:00Z", "product": "tools", "event": "shipped", "prs": [10], "sha": "a", "repo": "acme/tools"},
            {"at": "2026-11-11T09:00:00Z", "product": "tools", "event": "shipped", "prs": [10], "sha": "b"},  # no repo, no stored entry
            {"at": "2026-11-21T09:00:00Z", "product": "tools", "event": "rolled-back", "prs": [10], "sha": "c", "repo": "acme/tools-new"},
        )
        rels = {r["at"]: r for r in self._api()["releases"] if r["product"] == "tools"}
        orphan = rels["2026-11-11T09:00:00Z"]["items"][0]
        self.assertEqual((orphan["url"], orphan["title"]), ("", ""))
        rb = rels["2026-11-21T09:00:00Z"]["items"][0]
        self.assertEqual(rb["repo"], "acme/tools-new")
        self.assertNotIn("OLD", rb["title"])
        self.assertEqual(rels["2026-11-10T09:00:00Z"]["items"][0]["title"], "feat: OLD repo title")

    def test_bad_data_in_one_entry_hides_nothing(self):
        self._journal(
            {"at": 123, "product": "tools", "event": "shipped", "prs": [1]},
            {"at": "2026-11-10T09:00:00Z", "product": "tools", "event": "shipped", "prs": "x", "note": 5, "sha": 7, "repo": ["a"]},
            {"at": "2026-11-12T09:00:00Z", "product": "tools", "event": "shipped", "prs": [4], "sha": "ok", "repo": "acme/tools"},
        )
        with store.lock():
            c = comms.comms()
            c["changelogs"]["tools@2026-11-10T09:00:00Z"] = {"product": "tools", "at": "2026-11-10T09:00:00Z", "items": "bad"}
            comms.save_comms(c)
        data = self._api()
        self.assertEqual(len(data["products"]), 3)
        ats = [r["at"] for r in data["releases"] if r["product"] == "tools" and r["status"] == "shipped"]
        self.assertIn("2026-11-12T09:00:00Z", ats)

    def test_errors_sent_to_the_page_are_fixed_sentences(self):
        with open(store.path("comms.json"), "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        data = self._api()
        self.assertEqual(data["commsError"], "The changelog notes could not be read.")
        with open(store.path("release.json"), "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        data = self._api()
        self.assertEqual(data["error"], "The release journal could not be read.")
        self.assertNotIn(self.tmp.name, json.dumps(data))

    def test_product_color_must_be_hex_else_palette(self):
        with store.lock():
            r = release.release()
            r["products"]["app"]["color"] = "red;background:url(x)"
            r["products"]["web"]["color"] = "#AbCdEf"
            release.save_release(r)
        cols = {p["id"]: p["color"] for p in self._api()["products"]}
        self.assertIn(cols["app"], serve._CL_PALETTE)
        self.assertEqual(cols["web"], "#AbCdEf")



class PlainSentenceTest(unittest.TestCase):
    setUp, tearDown, req, _journal, _api = (ChangelogTest.setUp, ChangelogTest.tearDown, ChangelogTest.req,
                                            ChangelogTest._journal, ChangelogTest._api)

    TEXT = "You can now export your list as a spreadsheet."

    def _seed(self):
        at, old = "2026-11-12T09:00:00Z", "2026-11-10T09:00:00Z"
        self._journal({"at": old, "product": "tools", "event": "shipped", "prs": [1], "sha": "a", "repo": "acme/tools"},
                      {"at": at, "product": "app", "event": "shipped", "prs": [2, 3], "sha": "b", "repo": "acme/app"})
        with store.lock():
            r = release.release()
            r["queue"] = {"at": at, "products": {"tools": {"at": at, "pipe": {"dev": [
                {"number": 4, "title": "feat: next thing", "mergedAt": at}]}}}}
            release.save_release(r)
            c = comms.comms()
            c["changelogs"][f"app@{at}"] = {"product": "app", "at": at, "repo": "acme/app", "items": [
                {"n": 2, "title": "feat: export", "repo": "acme/app", "group": "new", "body": "x" * 900,
                 "copy": {"en": "Added export."}},
                {"n": 3, "title": "PR #3", "repo": "acme/app", "unreadable": True}]}
            comms.save_comms(c)

    def _run(self, thread, *argv):
        who = mock.patch("factory.cli.t3.whoami", return_value={"thread": thread}) if thread else \
            mock.patch("factory.cli.t3.whoami", side_effect=store.FactoryError("unknown"))
        out, err = io.StringIO(), io.StringIO()
        with who, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["comms", "plain", *argv])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def _file(self, data):
        path = os.path.join(self.tmp.name, "in.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def _todo(self, *argv):
        code, out, err = self._run("t-a", "todo", "--json", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def _item(self, n):
        data = self._api()
        items = [i for r in data["releases"] for i in r["items"]] + [i for c in data["comingNext"].values() for i in c["items"]]
        return next(i for i in items if i["n"] == n)

    def test_todo_lists_newest_first_then_coming_next_from_stored_data(self):
        self._seed()
        with mock.patch("factory.sources.gh_json", side_effect=AssertionError("no GitHub")):
            rows = self._todo()
        self.assertEqual([r["number"] for r in rows], [2, 4])  # unreadable #3 and #1, whose changelog is not stored yet, are left out
        self.assertEqual((rows[0]["product"], rows[0]["repo"], rows[0]["group"], len(rows[0]["body"])), ("app", "acme/app", "new", 600))
        self.assertEqual([r["number"] for r in self._todo("--product", "tools", "--limit", "1")], [4])

    def test_set_check_and_page(self):
        self._seed()
        self.assertEqual((self._item(2)["sentence"], self._item(2)["draft"]), ("Added export.", False))
        code, _, err = self._run("t-a", "set", "--file", self._file({"Acme/App#2": self.TEXT, "acme/tools#4": self.TEXT}))
        self.assertEqual(code, 0, err)
        # unchecked, it replaces a cleaned title but never the product's own user copy
        self.assertEqual((self._item(2)["sentence"], self._item(2)["draft"]), ("Added export.", False))
        self.assertEqual((self._item(4)["sentence"], self._item(4)["draft"]), (self.TEXT, True))
        self.assertEqual(self._item(2)["title"], "feat: export")
        self.assertEqual(self._todo(), [])
        self.assertEqual([r["sentence"] for r in self._todo("--check")], [self.TEXT, self.TEXT])

        approved = {"acme/app#2": self.TEXT, "acme/tools#4": "The next thing is easier to use now."}
        for caller in ("t-a", None):  # the writer, an unknown caller
            self.assertEqual(self._run(caller, "check", "--file", self._file(approved))[0], 2)
            self.assertTrue(self._item(4)["draft"])
        # the writer changes a sentence after the checker read it: what the checker read and approved is stored
        self.assertEqual(self._run("t-a", "set", "--file", self._file({"acme/app#2": "Something nobody has read yet."}))[0], 0)
        self.assertEqual(self._run("t-b", "check", "--file", self._file(approved))[0], 0)
        self.assertEqual((self._item(2)["sentence"], self._item(2)["draft"]), (self.TEXT, False))
        self.assertIn("Added export.", self._item(2)["copies"].values())  # the user copy stays in the drawer
        self.assertEqual((self._item(4)["sentence"], self._item(4)["draft"]), ("The next thing is easier to use now.", False))
        self.assertEqual(self._todo("--check"), [])

        self.assertEqual(self._run("t-a", "set", "--file", self._file({"acme/tools#4": self.TEXT}))[0], 0)
        self.assertTrue(self._item(4)["draft"])  # setting again clears the check
        with store.lock():
            c = comms.comms()
            c["plain"].update({"acme/app#2": "junk", "acme/tools#4": {"x": 1}})
            comms.save_comms(c)
        self.assertEqual(sorted(r["number"] for r in self._todo()), [2, 4])  # a damaged entry counts as none
        self.assertEqual(self._todo("--check"), [])
        self.assertEqual(self._run("t-b", "check", "--file", self._file({"acme/tools#4": self.TEXT}))[0], 2)

    def test_set_refuses_bad_entries_and_writes_nothing(self):
        self._seed()
        bad = {"short": "Too short.", "long": "a" * 181, "line": "One line here\nand a second one",
               "URL": "Read it at https://example.com today", "number": "This closes the problem in #12 now",
               "issue": "This closes the problem in issue 12", "code": "The `export` button works again",
               "prefix": "fix: the export button works again", "dash": "The export button \u2014 works again",
               "two": "The export works. The import works too.", "control": "The export \x1b[31m works again now"}
        for why, text in bad.items():
            code, _, err = self._run("t-a", "set", "--file", self._file({"acme/tools#1": self.TEXT, "acme/app#2": text}))
            self.assertEqual(code, 2, why)
            self.assertIn("acme/app#2:", err, why)
            self.assertEqual(comms.comms()["plain"], {}, why)
        for key in ("acme/app#3", "acme/app#99"):  # unreadable, unknown
            self.assertEqual(self._run("t-a", "set", "--file", self._file({key: self.TEXT}))[0], 2)
        self.assertEqual(self._run(None, "set", "--file", self._file({"acme/app#2": self.TEXT}))[0], 2)
        self.assertEqual(comms.comms()["plain"], {})
        self.assertEqual(self._run("t-a", "set", "--file", self._file({"acme/app#2": "See [the export page](/export) for your list"}))[0], 0)
        self.assertEqual(comms.comms()["plain"]["acme/app#2"]["text"], "See the export page for your list")

    def test_due_and_markdown_ignore_plain_sentences(self):
        self._seed()
        with store.lock():
            c = comms.comms()
            c["since"]["app"] = "2026-11-09T00:00:00Z"
            c["changelogs"]["app@2026-11-12T09:00:00Z"]["items"][0]["big"] = True
            comms.save_comms(c)
        now = datetime(2026, 11, 13, 11, tzinfo=TUNIS)
        def snap():
            due = comms.due("app", now=now, write=False)
            return due, comms.changelog("app", at="2026-11-12T09:00:00Z")[1]
        before = snap()
        self.assertTrue(before[0])
        self.assertEqual(self._run("t-a", "set", "--file", self._file({"acme/app#2": self.TEXT}))[0], 0)
        self.assertEqual(snap(), before)


if __name__ == "__main__":
    unittest.main()
