"""Server-side tests for the GitHub access card: cases c11-c20."""
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, build, config, flow, secrets, serve, sources, store
from tests import datasource_env
from tests.test_instances import write_registry
from tests.test_serve import KEY, NoRedirect, token, tunnel


class GithubAccessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.acme = os.path.join(self.root, "instances", "acme-studio")
        self.north = os.path.join(self.root, "instances", "north-shop")
        write_registry(self.root, {"north-shop": {"name": "North Shop", "dir": "instances/north-shop"}})

        self.log = os.path.join(self.root, "gh-calls.txt")
        self.unhide_flag = os.path.join(self.root, "unhide-flag")
        bin_dir = os.path.join(self.root, "bin")
        os.makedirs(bin_dir)
        shim = os.path.join(bin_dir, "gh")
        with open(shim, "w", encoding="utf-8") as f:
            f.write(f"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
tok = os.environ.get("GH_TOKEN", "")
with open({self.log!r}, "a", encoding="utf-8") as lf:
    lf.write(f"tok={{tok}} github={{os.environ.get('GITHUB_TOKEN','')}} cfg={{os.environ.get('GH_CONFIG_DIR','')}} home={{os.environ.get('HOME','')}} args={{' '.join(args)}}\\n")
if tok in ("tok-bad", "tok-echo-err"):
    msg = "gh: Bad credentials (HTTP 401)" if tok == "tok-bad" else f"gh: Bad credentials for {{tok}} (HTTP 401)"
    print(msg, file=sys.stderr)
    sys.exit(1)
if args == ["api", "user"]:
    login = "north-bot" if tok == "tok-other" else "acme-bot"
    print(json.dumps({{"login": login}}))
    sys.exit(0)
if len(args) == 2 and args[0] == "api" and args[1].startswith("repos/"):
    repo = args[1][len("repos/"):]
    if repo == "acme/hidden" and tok == "tok-good" and not os.path.exists({self.unhide_flag!r}):
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
    if repo == "acme/secret":
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({{"full_name": repo}}))
    sys.exit(0)
print("{{}}")
""")
        os.chmod(shim, os.stat(shim).st_mode | stat.S_IXUSR)

        nowhere = os.path.join(self.root, "nowhere")
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = KEY.public_key()
        env = {
            "FACTORY_HOME": self.root,
            "PATH": bin_dir + os.pathsep + os.environ["PATH"],
            "GH_TOKEN": "MACHINE-TOKEN",
            "GITHUB_TOKEN": "MACHINE-TOKEN",
            **datasource_env(nowhere, FACTORY_T3_DB=os.path.join(nowhere, "none.sqlite")),
        }
        for p in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(store, "REQUIRE_BOUND", False),
            mock.patch.object(access_jwt, "_get_jwks", return_value=signing),
        ):
            p.start()
            self.addCleanup(p.stop)

        people = {
            "main": {"olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"}},
            "acme-studio": {
                "ann": {"name": "Ann", "email": "ann@example.com", "role": "owner"},
                "dan": {"name": "Dan", "email": "dan@example.com", "role": "member"},
                "val": {"name": "Val", "email": "val@example.com", "role": "viewer"},
            },
            "north-shop": {
                "nora": {"name": "Nora", "email": "nora@example.com", "role": "owner"},
            },
        }
        for iid, home in (("main", self.root), ("acme-studio", self.acme), ("north-shop", self.north)):
            with store.bind(home, iid):
                store.mkdir(home)
                cfg = {"team": {"people": people[iid]}}
                if iid == "main":
                    cfg["access"] = {"team": "https://team.cloudflareaccess.com", "aud": "aud-1"}
                    store.write("products.json", {"main-prod": {"name": "Main", "repos": ["acme/app"]}})
                elif iid == "acme-studio":
                    store.write("products.json", {"acme-prod": {"name": "Acme", "repos": ["acme/app"]}})
                else:
                    store.write("products.json", {"north-prod": {"name": "North", "repos": ["north/app"]}})
                store.write("config.json", cfg)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.raw_bodies = []

    def req(self, path, body=None, email="ann@example.com"):
        headers = dict(tunnel(token(email, aud="aud-1")))
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with urllib.request.build_opener(NoRedirect).open(r, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                self.raw_bodies.append(raw)
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            self.raw_bodies.append(raw)
            return e.code, json.loads(raw)

    def calls(self):
        try:
            with open(self.log, encoding="utf-8") as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def test_c11_c12_c13_c19_token_lifecycle_and_no_leak(self):
        # c11: no token yet -> Not connected, canEdit True, repo has no token status
        code, body = self.req("/i/acme-studio/api/github-access")
        self.assertEqual(code, 200, body)
        self.assertFalse(body["connected"])
        self.assertIsNone(body["login"])
        self.assertIsNone(body["savedAt"])
        self.assertTrue(body["canEdit"])
        self.assertEqual(body["repos"][0]["repo"], "acme/app")
        self.assertIsNone(body["repos"][0]["visible"])

        # c13: rejected token (401) -> nothing stored, plain explanation
        for bad_tok in ("tok-bad", "tok-echo-err"):
            code, err_body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": bad_tok})
            self.assertEqual(code, 400, err_body)
            self.assertIn("rejected", err_body["error"].lower())
            self.assertIn("expired, revoked or mistyped", err_body["error"].lower())
            self.assertNotIn(bad_tok, json.dumps(err_body))
        self.assertFalse(os.path.exists(os.path.join(self.acme, "secrets", sources.GITHUB_TOKEN)))
        with store.bind(self.acme, "acme-studio"):
            self.assertIsNone(config.get("github"))

        # c12: valid token -> validated with candidate env (never machine token), stored mode 0600, login+savedAt in config
        code, saved = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        self.assertEqual(code, 200, saved)
        self.assertTrue(saved["connected"])
        self.assertEqual(saved["login"], "acme-bot")
        self.assertTrue(saved["savedAt"])
        self.assertTrue(saved["repos"][0]["visible"])
        sec_path = os.path.join(self.acme, "secrets", sources.GITHUB_TOKEN)
        self.assertEqual(os.stat(sec_path).st_mode & 0o777, 0o600)

        # Reload GET still shows status and never returns the token
        code, reloaded = self.req("/i/acme-studio/api/github-access")
        self.assertEqual((code, reloaded["connected"], reloaded["login"]), (200, True, "acme-bot"))

        # c19: replacing a working token with a rejected one keeps the old token in place
        code, rep_err = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-bad"})
        self.assertEqual(code, 400, rep_err)
        self.assertIn("not saved", rep_err["error"].lower())
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-all")
            self.assertEqual(config.get("github")["login"], "acme-bot")
            self.assertEqual(sources.gh_json("api", "user")["login"], "acme-bot")

        # Rule 4: verify no response body, config, or event log contains any test token or machine token
        for call in self.calls():
            self.assertNotIn("MACHINE-TOKEN", call)
            self.assertTrue(f"cfg={os.path.join(self.acme, sources.GH_CONFIG)}" in call)
        with store.bind(self.acme, "acme-studio"):
            files_text = json.dumps(config.load()) + json.dumps(config.history())
        for needle in ("tok-all", "tok-bad", "tok-echo-err", "MACHINE-TOKEN"):
            for raw in self.raw_bodies:
                self.assertNotIn(needle, raw)
            self.assertNotIn(needle, files_text)

    def test_c14_hidden_repo_and_check_again(self):
        with store.bind(self.acme, "acme-studio"):
            store.write("products.json", {"acme-prod": {"name": "Acme", "repos": ["acme/app", "acme/hidden"]}})
        code, body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-good"})
        self.assertEqual(code, 200, body)
        by_repo = {r["repo"]: r for r in body["repos"]}
        self.assertTrue(by_repo["acme/app"]["visible"])
        self.assertFalse(by_repo["acme/hidden"]["visible"])
        self.assertEqual(by_repo["acme/hidden"]["error"], "Token cannot see it")

        # After granting access on GitHub, Check again updates visibility
        with open(self.unhide_flag, "w", encoding="utf-8") as f:
            f.write("1")
        code, checked = self.req("/i/acme-studio/api/github-access", {"action": "check"})
        self.assertEqual(code, 200, checked)
        by_repo2 = {r["repo"]: r for r in checked["repos"]}
        self.assertTrue(by_repo2["acme/hidden"]["visible"])
        self.assertIsNone(by_repo2["acme/hidden"]["error"])

    def test_c15_add_repo_validation_and_visibility(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})

        # Visible repo joins product repos
        code, added = self.req("/i/acme-studio/api/github-access", {
            "action": "add-repo", "product": "acme-prod", "repo": "acme/other"})
        self.assertEqual(code, 200, added)
        self.assertIn("acme/other", [r["repo"] for r in added["repos"]])
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(store.products()["acme-prod"]["repos"], ["acme/app", "acme/other"])

        # Hidden repo is refused with its name and fix
        code, hidden = self.req("/i/acme-studio/api/github-access", {
            "action": "add-repo", "product": "acme-prod", "repo": "acme/secret"})
        self.assertEqual(code, 400, hidden)
        self.assertIn("acme/secret", hidden["error"])
        self.assertIn("Repository access", hidden["error"])

        # Malformed repo names are refused
        for bad in ("noslash", "a/b/c", "../etc", "-bad/app", "bad-/app", "acme/..", "acme/", "/app", "https://github.com/acme/app"):
            code, err = self.req("/i/acme-studio/api/github-access", {
                "action": "add-repo", "product": "acme-prod", "repo": bad})
            self.assertEqual(code, 400, (bad, err))

        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(store.products()["acme-prod"]["repos"], ["acme/app", "acme/other"])

    def test_c16_no_token_and_after_remove_never_show_stale_numbers(self):
        # Without a token, even if stale cache files exist on disk, board_data / flow / build return no GitHub data
        with store.bind(self.acme, "acme-studio"):
            store.write("board-cache.json", {"cards": [{"id": "stale-1", "title": "Stale bug"}], "fetchedAt": "2026-12-01T00:00:00Z"})
            store.write("pr-history.json", {"acme/app prs": {"fetchedAt": "2026-12-01T00:00:00Z", "capped": False, "items": [{"number": 99}]}})
            self.assertFalse(sources.github_allowed())
            bd = serve.board_data()
            self.assertEqual(bd["cards"], [])
            self.assertFalse(bd["githubAllowed"])
            fl = flow.data()
            self.assertEqual([r for r in fl["rows"] if r["type"] == "bug"], [])
            self.assertFalse(any("no GitHub token" in w for w in fl["warnings"]))
            collected = build.collect()
            self.assertFalse(collected["githubAllowed"])
            self.assertEqual(collected["board"]["cards"], [])
            self.assertEqual(collected["prCosts"]["rows"], [])

        # Save a token, write cache, then remove the token -> caches cleared & no stale numbers
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with store.bind(self.acme, "acme-studio"):
            store.write("board-cache.json", {"cards": [{"id": "live-1", "title": "Live bug"}], "fetchedAt": "2026-12-27T00:00:00Z"})
            self.assertTrue(sources.github_allowed())
            self.assertEqual(len(serve.board_data()["cards"]), 1)

        code, removed = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
        self.assertEqual((code, removed["connected"]), (200, False))
        with store.bind(self.acme, "acme-studio"):
            self.assertFalse(sources.github_allowed())
            self.assertFalse(os.path.exists(store.path("secrets", sources.GITHUB_TOKEN)))
            self.assertFalse(os.path.exists(store.path("board-cache.json")))
            self.assertEqual(serve.board_data()["cards"], [])
            self.assertFalse(build.collect()["githubAllowed"])

        # The served page is a snapshot: Remove rebuilds it, so a reload by anyone shows no GitHub data.
        r = urllib.request.Request(self.base + "/i/acme-studio/", headers=dict(tunnel(token("dan@example.com", aud="aud-1"))))
        with urllib.request.build_opener(NoRedirect).open(r, timeout=30) as resp:
            page = resp.read().decode("utf-8")
        self.assertIn('"githubAllowed": false', page.replace('"githubAllowed":false', '"githubAllowed": false'))

    def test_a_bad_product_repo_does_not_block_a_save(self):
        with store.bind(self.acme, "acme-studio"):
            store.write("products.json", {"acme-prod": {"name": "Acme", "repos": ["acme/app", "Acme_Inc/app"]}})
        code, body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        self.assertEqual((code, body["connected"]), (200, True))
        rows = {r["repo"]: r for r in body["repos"]}
        self.assertTrue(rows["acme/app"]["visible"])
        self.assertIsNone(rows["Acme_Inc/app"]["visible"])  # not checked, never "token cannot see it"
        self.assertIn("Malformed", rows["Acme_Inc/app"]["error"])

    def test_reading_the_status_never_calls_github(self):
        with store.bind(self.acme, "acme-studio"):
            store.write_text(os.path.join("secrets", sources.GITHUB_TOKEN), "tok-bad\n")  # set with `secret set`, now revoked
            before = len(config.history("github"))
        for email in ("val@example.com", "dan@example.com", "ann@example.com"):
            code, body = self.req("/i/acme-studio/api/github-access", email=email)
            self.assertEqual((code, body["connected"], body["login"]), (200, True, None))
        self.assertEqual(self.calls(), [])
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(len(config.history("github")), before)

    def test_only_a_401_is_reported_as_rejected(self):
        code, body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-bad"})
        self.assertEqual((code, body.get("rejected")), (400, True))
        with mock.patch.object(sources, "run_gh_with_token", side_effect=sources.FactoryError("GitHub did not answer in time. Try again.")):
            code, body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        self.assertEqual(code, 400)
        self.assertNotIn("rejected", body)

    def test_a_401_is_read_from_the_http_status_not_any_substring(self):
        def gh_fails(stderr):
            err = subprocess.CalledProcessError(1, ["gh"], stderr=stderr)
            with store.bind(self.acme, "acme-studio"), mock.patch.object(sources.subprocess, "run", side_effect=err):
                sources.run_gh_with_token("tok", "api", "repos/acme/app401")
        with self.assertRaises(sources.TokenRejected):
            gh_fails("gh: Bad credentials (HTTP 401)")
        with self.assertRaises(sources.FactoryError) as e:
            gh_fails("gh: Not Found (HTTP 404) for repos/acme/app401, unauthorized-tools")
        self.assertNotIsInstance(e.exception, sources.TokenRejected)
        self.assertEqual(str(e.exception), "token cannot see it")
        with self.assertRaises(sources.FactoryError) as e:
            gh_fails("error connecting to api.github.com (request 4040-403f)")
        self.assertNotEqual(str(e.exception), "token cannot see it")

    def test_an_unreadable_old_token_is_replaced_on_save(self):
        from factory import secrets
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with mock.patch.object(secrets, "get_secret", side_effect=PermissionError("owned by another user")):
            code, body = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-other"})
        self.assertEqual(code, 200, body)
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-other")

    def test_a_non_string_action_is_a_400(self):
        code, body = self.req("/i/acme-studio/api/github-access", {"action": []})
        self.assertEqual(code, 400, body)

    def test_a_remove_that_fails_part_way_keeps_no_github_data_without_a_token(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        cache = os.path.join(self.acme, "board-cache.json")
        with open(cache, "w") as f:
            f.write("{}")
        with mock.patch.object(config, "update", side_effect=OSError("disk full")):
            code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
        self.assertNotEqual(code, 200)
        self.assertFalse(os.path.exists(cache))
        with store.bind(self.acme, "acme-studio"):
            self.assertFalse(sources.github_allowed())

    def test_remove_token_deletes_secret_first_and_keeps_config_on_secret_delete_failure(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        cache = os.path.join(self.acme, "board-cache.json")
        with open(cache, "w") as f:
            f.write("{}")
        with mock.patch.object(secrets, "delete_secret", side_effect=PermissionError("read-only")):
            code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
        self.assertNotEqual(code, 200)
        self.assertTrue(os.path.exists(cache))
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-all")
            self.assertEqual(config.get("github")["login"], "acme-bot")
        code, st = self.req("/i/acme-studio/api/github-access")
        self.assertEqual((code, st["connected"], st["login"]), (200, True, "acme-bot"))

    def test_background_board_and_pr_history_refreshes_respect_remove_lock(self):
        from datetime import datetime, timezone
        from factory import board, github_access, tokens
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        board_cache = os.path.join(self.acme, "board-cache.json")
        pr_cache = os.path.join(self.acme, "pr-history.json")
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)

        # Hold instance_lock during gh calls? No: gh calls must not block on the lock, and once
        # remove runs while gh is in flight, the cache write must not recreate the cache files.
        def search_while_remove_runs(products):
            code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
            self.assertEqual(code, 200)
            return [], {}, {"acme/app"}

        with store.bind(self.acme, "acme-studio"), \
             mock.patch.object(board, "search_issues", side_effect=search_while_remove_runs), \
             mock.patch.object(board, "_collect_pr_index", return_value=({}, {})):
            board.collect(store.products(), now)
        self.assertFalse(os.path.exists(board_cache))

        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})

        def nodes_while_remove_runs(*args, **kwargs):
            if not os.path.exists(pr_cache):
                code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
                self.assertEqual(code, 200)
            return [{"number": 1, "title": "PR", "mergedAt": "2026-12-27T00:00:00Z",
                     "headRefName": "feat", "body": "", "closingIssuesReferences": {"nodes": []}}], False

        with store.bind(self.acme, "acme-studio"), \
             mock.patch.object(tokens, "_search_nodes", side_effect=nodes_while_remove_runs):
            tokens.fetch_pr_issue_history(["acme/app"], now, [])
        self.assertFalse(os.path.exists(pr_cache))

        # The file lock is only around the write, not the gh calls: gh runs while another holder has it
        # (a Remove, or a cron build in another process), and only the write waits for release.
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        gh_entered = threading.Event()

        def run_collect():
            def fake_search(_products):
                gh_entered.set()
                return [], {}, {"acme/app"}
            with store.bind(self.acme, "acme-studio"), \
                 mock.patch.object(board, "search_issues", side_effect=fake_search), \
                 mock.patch.object(board, "_collect_pr_index", return_value=({}, {})):
                board.collect(store.products(), now)

        with store.bind(self.acme, "acme-studio"), store.lock():
            t = threading.Thread(target=run_collect)
            t.start()
            self.assertTrue(gh_entered.wait(timeout=2), "gh network call should not wait on the lock")
            t.join(timeout=0.5)
            self.assertTrue(t.is_alive(), "the cache write should wait for the lock")
            self.assertFalse(os.path.exists(board_cache))
        t.join(timeout=2)
        self.assertFalse(t.is_alive())
        self.assertTrue(os.path.exists(board_cache))

    def test_remove_drops_pr_history_only_after_a_writer_holding_its_lock_is_done(self):
        # a cron build is another process: it shares only the file lock, so Remove must wait on it
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        pr_cache = os.path.join(self.acme, "pr-history.json")
        with store.bind(self.acme, "acme-studio"):
            store.write("pr-history.json", {})
        done = {}

        def remove():
            done["code"] = self.req("/i/acme-studio/api/github-access", {"action": "remove"})[0]

        with store.bind(self.acme, "acme-studio"), store.lock("pr-history.lock"):
            t = threading.Thread(target=remove)
            t.start()
            t.join(timeout=0.5)
            self.assertTrue(os.path.exists(pr_cache), "the cache drop should wait for the writer's lock")
        t.join(timeout=5)
        self.assertEqual(done.get("code"), 200)
        self.assertFalse(os.path.exists(pr_cache))

    def test_check_saved_reports_rejected_on_401_and_view_reports_it(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with store.bind(self.acme, "acme-studio"):
            secrets.set_secret_value(sources.GITHUB_TOKEN, "tok-bad")
        code, body = self.req("/i/acme-studio/api/github-access", {"action": "check"})
        self.assertEqual(code, 400, body)
        self.assertIs(body.get("rejected"), True, body)
        code, st = self.req("/i/acme-studio/api/github-access")
        self.assertEqual(code, 200, st)
        self.assertIs(st.get("rejected"), True, st)
        self.assertTrue(st.get("error"), st)

    def test_tokenless_added_instance_has_no_flow_bug_board_warning(self):
        with store.bind(self.acme, "acme-studio"):
            fl = flow.data()
            self.assertFalse(any("no GitHub token" in w for w in fl["warnings"]), fl["warnings"])
            # Real failures (such as an unreadable token file) still produce a warning.
            sec = store.path("secrets", sources.GITHUB_TOKEN)
            store.write_text(os.path.join("secrets", sources.GITHUB_TOKEN), "tok-all\n", mode=0o644)
            fl_bad = flow.data()
            self.assertTrue(any("cannot be read" in w for w in fl_bad["warnings"]), fl_bad["warnings"])
            os.remove(sec)
            # And a real board-cache error still warns when a token exists.
            secrets.set_secret_value(sources.GITHUB_TOKEN, "tok-all")
            store.write("board-cache.json", {"cards": [], "fetchedAt": "2026-12-27T00:00:00Z", "error": "rate limit"})
            fl_err = flow.data()
            self.assertTrue(any("bug board: rate limit" in w for w in fl_err["warnings"]), fl_err["warnings"])

    def test_remove_repo_drops_board_cache_and_pr_history_entries(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        self.req("/i/acme-studio/api/github-access", {
            "action": "add-repo", "product": "acme-prod", "repo": "acme/other"})
        with store.bind(self.acme, "acme-studio"):
            store.write("board-cache.json", {
                "cards": [
                    {"id": "acme/app#1", "repo": "acme/app", "title": "Drop me"},
                    {"id": "acme/other#2", "repo": "acme/other", "title": "Keep me"},
                ],
                "fetchedAt": "2026-12-27T00:00:00Z",
                "error": None,
                "repoErrors": {"acme/app": "HTTP 404", "acme/other": "HTTP 500"},
            })
            store.write("pr-history.json", {
                "acme/app prs": {"fetchedAt": "2026-12-27T00:00:00Z", "capped": False, "items": [{"number": 1}]},
                "acme/app issues": {"fetchedAt": "2026-12-27T00:00:00Z", "capped": False, "items": [{"number": 2}]},
                "acme/other prs": {"fetchedAt": "2026-12-27T00:00:00Z", "capped": False, "items": [{"number": 3}]},
                "acme/other issues": {"fetchedAt": "2026-12-27T00:00:00Z", "capped": False, "items": [{"number": 4}]},
            })
        code, body = self.req("/i/acme-studio/api/github-access", {
            "action": "remove-repo", "product": "acme-prod", "repo": "acme/app"})
        self.assertEqual(code, 200, body)
        with store.bind(self.acme, "acme-studio"):
            bc = store.read("board-cache.json", {})
            self.assertEqual([c["repo"] for c in bc["cards"]], ["acme/other"])
            self.assertEqual(list(bc["repoErrors"].keys()), ["acme/other"])
            ph = store.read("pr-history.json", {})
            self.assertEqual(sorted(ph.keys()), ["acme/other issues", "acme/other prs"])

    def test_a_refresh_that_fetched_before_a_repo_removal_does_not_write_it_back(self):
        from factory import board
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        self.req("/i/acme-studio/api/github-access", {
            "action": "add-repo", "product": "acme-prod", "repo": "acme/other"})
        fetched = {"cards": [{"id": "acme/app#1", "repo": "acme/app"}, {"id": "acme/other#2", "repo": "acme/other"}],
                   "fetchedAt": "2026-12-29T00:00:00Z", "error": None,
                   "repoErrors": {"acme/app": "HTTP 500"}}  # fetched while acme/app was still listed
        code, body = self.req("/i/acme-studio/api/github-access", {
            "action": "remove-repo", "product": "acme-prod", "repo": "acme/app"})
        self.assertEqual(code, 200, body)
        with store.bind(self.acme, "acme-studio"):
            board._write_cache(fetched)
            bc = store.read("board-cache.json", {})
        self.assertEqual([c["repo"] for c in bc["cards"]], ["acme/other"])
        self.assertEqual(bc["repoErrors"], {})

    def test_view_hides_stale_login_when_token_replaced_out_of_band(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with store.bind(self.acme, "acme-studio"):
            gh_cfg = config.get("github")
            self.assertEqual(len(gh_cfg.get("tokenFp", "")), 12)
            self.assertNotIn("tok-all", json.dumps(gh_cfg))
            secrets.set_secret_value(sources.GITHUB_TOKEN, "tok-other")
        code, st = self.req("/i/acme-studio/api/github-access")
        self.assertEqual(code, 200, st)
        self.assertTrue(st["connected"])
        self.assertIsNone(st["login"])
        self.assertIsNone(st["savedAt"])
        self.assertIsNone(st["repos"][0]["visible"])
        code, checked = self.req("/i/acme-studio/api/github-access", {"action": "check"})
        self.assertEqual((code, checked["connected"], checked["login"]), (200, True, "north-bot"))

    def test_a_token_saved_before_fingerprints_keeps_its_login(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with store.bind(self.acme, "acme-studio"):
            config.update("github", lambda cur: {k: v for k, v in cur.items() if k != "tokenFp"}, by="test")
        code, st = self.req("/i/acme-studio/api/github-access")
        self.assertEqual((code, st["connected"], st["login"]), (200, True, "acme-bot"), st)

    def test_a_refresh_during_remove_leaves_no_cache_behind(self):
        from factory import secrets
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        cache = os.path.join(self.acme, "board-cache.json")
        real_delete = secrets.delete_secret

        def refresh_then_delete(name):  # a board refresh with the old token writes its cache mid-remove
            with open(cache, "w") as f:
                f.write("{}")
            return real_delete(name)
        with mock.patch.object(secrets, "delete_secret", side_effect=refresh_then_delete):
            code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
        self.assertEqual(code, 200)
        self.assertFalse(os.path.exists(cache))

    def test_a_failed_status_write_puts_the_old_token_back(self):
        from factory import github_access, secrets
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with mock.patch.object(github_access, "_record", side_effect=OSError("disk full")):
            code, _ = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-other"})
        self.assertNotEqual(code, 200)
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-all")

    def test_a_slow_check_stops_at_its_deadline_and_leaves_repos_unchecked(self):
        with mock.patch.object(sources, "CHECK_SECONDS", 0), \
                mock.patch.object(sources, "run_gh_with_token", return_value='{"login": "acme-bot"}') as gh:
            login, seen = sources.check_token_and_repos("tok", ["acme/app", "acme/web"])
        self.assertEqual(gh.call_count, 1)  # the user check only
        self.assertEqual((login, {r["visible"] for r in seen.values()}), ("acme-bot", {None}))
        self.assertIn("Check again", seen["acme/app"]["error"])

    def test_a_failing_rebuild_still_answers_that_the_token_is_removed(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        with mock.patch.object(build, "collect", side_effect=RuntimeError("corrupt file")):
            code, body = self.req("/i/acme-studio/api/github-access", {"action": "remove"})
        self.assertEqual((code, body["connected"]), (200, False))

    def test_an_action_on_one_instance_does_not_wait_for_another(self):
        from factory import github_access
        with store.bind(self.acme, "acme-studio"):
            held = github_access._locks.setdefault(store.home(), threading.Lock())
        with held:  # acme-studio is busy
            code, body = self.req("/i/north-shop/api/github-access", {"action": "save", "token": "tok-other"}, email="nora@example.com")
        self.assertEqual((code, body["login"]), (200, "north-bot"))

    def test_a_pasted_github_url_is_a_repo_name(self):
        self.assertEqual(sources.validate_repo_name(" https://github.com/acme/app.git "), "acme/app")
        self.assertEqual(sources.validate_repo_name("git@github.com:acme/app.git"), "acme/app")
        self.assertEqual(sources.validate_repo_name("acme/app.git"), "acme/app")  # GitHub never names a repo *.git

    def test_c17_member_and_viewer_read_status_only_and_writes_403(self):
        self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"})
        for email in ("dan@example.com", "val@example.com"):
            code, st = self.req("/i/acme-studio/api/github-access", email=email)
            self.assertEqual(code, 200, (email, st))
            self.assertTrue(st["connected"])
            self.assertEqual(st["login"], "acme-bot")
            self.assertFalse(st["canEdit"])
            for payload in (
                {"action": "save", "token": "tok-other"},
                {"action": "remove"},
                {"action": "check"},
                {"action": "add-repo", "product": "acme-prod", "repo": "acme/other"},
                {"action": "remove-repo", "product": "acme-prod", "repo": "acme/app"},
            ):
                code, err = self.req("/i/acme-studio/api/github-access", payload, email=email)
                self.assertEqual((code, err.get("refused")), (403, "role"), (email, payload, err))
        with store.bind(self.acme, "acme-studio"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-all")
            self.assertEqual(store.products()["acme-prod"]["repos"], ["acme/app"])

    def test_c18_instance_1_refuses_token_routes(self):
        for prefix in ("", "/i/main"):
            code, err = self.req(f"{prefix}/api/github-access", email="olive@example.com")
            self.assertEqual((code, err.get("refused")), (403, "instance"), (prefix, err))
            for payload in (
                {"action": "save", "token": "tok-all"},
                {"action": "remove"},
                {"action": "check"},
                {"action": "add-repo", "product": "main-prod", "repo": "acme/other"},
            ):
                code, err = self.req(f"{prefix}/api/github-access", payload, email="olive@example.com")
                self.assertEqual((code, err.get("refused")), (403, "instance"), (prefix, payload, err))
        self.assertFalse(os.path.exists(os.path.join(self.root, "secrets", sources.GITHUB_TOKEN)))

    def test_c20_two_added_instances_are_isolated(self):
        code, a = self.req("/i/acme-studio/api/github-access", {"action": "save", "token": "tok-all"}, email="ann@example.com")
        code2, n = self.req("/i/north-shop/api/github-access", {"action": "save", "token": "tok-other"}, email="nora@example.com")
        self.assertEqual((code, a["login"]), (200, "acme-bot"))
        self.assertEqual((code2, n["login"]), (200, "north-bot"))

        # Remove on acme-studio -> north-shop keeps its token, login, repos and GitHub data
        with store.bind(self.north, "north-shop"):
            store.write("board-cache.json", {"cards": [{"id": "n-1", "title": "North bug"}], "fetchedAt": "2026-12-27T00:00:00Z"})
            before = {rel: store.read(rel, None) for rel in ("products.json", "board-cache.json", "config.json")}
        code, _ = self.req("/i/acme-studio/api/github-access", {"action": "remove"}, email="ann@example.com")
        self.assertEqual(code, 200)
        code, n_after = self.req("/i/north-shop/api/github-access", email="nora@example.com")
        self.assertEqual((code, n_after["connected"], n_after["login"]), (200, True, "north-bot"))
        with store.bind(self.north, "north-shop"):
            self.assertEqual(secrets.get_secret(sources.GITHUB_TOKEN), "tok-other")
            self.assertEqual({rel: store.read(rel, None) for rel in before}, before)
        with store.bind(self.acme, "acme-studio"):
            self.assertFalse(sources.github_allowed())


if __name__ == "__main__":
    unittest.main()
