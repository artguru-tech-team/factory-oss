"""Migration drill: a single-instance home keeps every bit of its data when it becomes instance #1."""
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, config, levels, serve, store, team
from tests import test_instances, test_team

GET_ENDPOINTS = (
    "/api/inbox/open",
    "/api/answers",
    "/api/team",
    "/api/levels",
    "/api/effort",
    "/api/board",
    "/api/roadmap",
    "/api/queue",
    "/api/release",
    "/api/supervisor",
    "/api/support-outputs",
    "/api/review-routing",
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class MigrationDrillTest(test_instances.Base):
    run_cli = test_instances.InitTest.run_cli

    def setUp(self):
        super().setUp()
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = test_team.KEY.public_key()
        for p in (
            mock.patch.dict(os.environ, {"FACTORY_T3_DB": os.path.join(self.root, "no-t3.sqlite")}),
            mock.patch.object(access_jwt, "_get_jwks", return_value=signing),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _must_cli(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 0, f"{argv}: {err}")
        return out

    def _start_server(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def _get(self, base, path, email=None):
        headers = dict(test_team.tunnel(test_team.token(email, aud="aud-1")) if email else {})
        req = urllib.request.Request(base + path, headers=headers)
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _build_single_instance_home(self):
        config.set_value("team", test_instances.TEAM)
        config.set_value("access.team", "https://team.cloudflareaccess.com")
        config.set_value("access.aud", "aud-1")

        self._must_cli("product", "set", "web", "--name", "Sample Web", "--repo", "acme-org/web")
        self._must_cli("project", "add", "proj-a", "--product", "web", "--kind", "build", "--name", "Project Alpha")
        self._must_cli("project", "add", "proj-b", "--product", "web", "--kind", "build", "--name", "Project Beta")
        self._must_cli("plan", "phase", "proj-a", "Core", "--total", "4", "--start", "2026-10-01", "--due", "2026-10-31")
        self._must_cli("plan", "phase", "proj-b", "Polish", "--total", "2", "--start", "2026-11-01", "--due", "2026-11-30")
        self._must_cli("update", "proj-a", "--health", "on-track", "--agent", "ab12", "Phase Core started.")
        self._must_cli("update", "proj-b", "--health", "at-risk", "--agent", "cd34", "Waiting on schema.")

        open_id = self._must_cli(
            "ask", "--project", "proj-a", "--kind", "urgent",
            "--title", "Approve API schema", "--option", "a=Approve", "--option", "b=Hold", "--from", "ab12",
        ).splitlines()[0].strip()
        resolved_id = self._must_cli(
            "ask", "--project", "proj-b", "--kind", "action",
            "--title", "Check staging logs", "--from", "cd34",
        ).splitlines()[0].strip()
        self._must_cli("resolve", resolved_id)

        self._must_cli("levels", "set", "open-pr", "ask")
        self._must_cli("levels", "set", "send-agent", "off", "--product", "web")
        return open_id, resolved_id

    def test_single_instance_home_keeps_every_bit_of_data_as_instance_1(self):
        open_id, resolved_id = self._build_single_instance_home()
        key = store.key()  # create .key before taking the disk snapshot
        base = self._start_server()

        # Capture "before" in single-instance mode (no instances.json).
        self.assertIsNone(store.instances())
        before_projects_json = self._must_cli("--json", "project", "list")
        before_inbox = store.inbox()
        before_team = team.view(team.OWNER)
        before_events_bytes = open(store.path("events.jsonl"), "rb").read()
        before_http = {}
        for path in GET_ENDPOINTS + ("/api/events",):
            code, body = self._get(base, f"{path}?k={key}")
            self.assertEqual(code, 200, path)
            before_http[path] = body
        before_tree = test_instances.tree(self.root)

        # 1) Turn the existing single-instance home into instance #1 (`main`).
        self._must_cli("instances", "init", "--name", "Demo instance")
        after_init_tree = test_instances.tree(self.root)
        self.assertEqual({k: v for k, v in after_init_tree.items() if k in before_tree}, before_tree)
        self.assertEqual(set(after_init_tree) - set(before_tree) - {".lock"}, {"instances.json"})
        self.assertEqual(store.primary_id(), "main")

        # Verify /api/events too right after init (before `instances add` appends its CLI audit event).
        code, events_after_init = self._get(base, f"/api/events?k={key}")
        self.assertEqual((code, events_after_init), (200, before_http["/api/events"]))

        # 2) Add a second instance (`acme-studio`) under `<home>/instances/acme-studio`.
        with mock.patch.object(store, "REQUIRE_BOUND", False):
            self._must_cli(
                "instances", "add", "acme-studio",
                "--name", "Acme Studio",
                "--owner-email", "nora@example.com",
                "--owner-name", "Nora",
                "--product", "shop",
                "--product-name", "Sample Store",
            )
            # CLI reads for instance #1 (both bare and `--instance main`) match "before" byte-for-byte.
            self.assertEqual(self._must_cli("--json", "project", "list"), before_projects_json)
            self.assertEqual(self._must_cli("--instance", "main", "--json", "project", "list"), before_projects_json)
            acme_projects_json = self._must_cli("--instance", "acme-studio", "--json", "project", "list")

        # No file of the old home was rewritten (only instances.json, instances/, .lock, and the CLI audit log append).
        after_add_tree = test_instances.tree(self.root)
        ignored = {"instances.json", ".lock", "events.jsonl", "events.1.jsonl", "events.lock"}
        kept_before = {k: v for k, v in before_tree.items() if k not in ignored}
        kept_after = {k: v for k, v in after_add_tree.items()
                      if k not in ignored and not k.startswith("instances" + os.sep)}
        self.assertEqual(kept_after, kept_before)
        after_events_bytes = open(os.path.join(self.root, "events.jsonl"), "rb").read()
        self.assertTrue(after_events_bytes.startswith(before_events_bytes))
        extra_events = [json.loads(line) for line in after_events_bytes[len(before_events_bytes):].decode("utf-8").splitlines() if line]
        self.assertEqual([e.get("cmd") for e in extra_events], ["instances add"])

        # In-process reads for instance #1 match "before" identically.
        with store.bind(self.root, "main"):
            self.assertEqual(store.inbox(), before_inbox)
            self.assertEqual(team.view(team.OWNER), before_team)

        # Every main GET endpoint for instance #1 (both root and /i/main/) is byte-for-byte equal to "before".
        for prefix in ("", "/i/main"):
            for path in GET_ENDPOINTS:
                code, body = self._get(base, f"{prefix}{path}?k={key}")
                self.assertEqual(code, 200, (prefix, path))
                self.assertEqual(body, before_http[path], f"{prefix}{path} changed after migration")

        # The new instance sees none of instance #1's projects, inbox items, policy overrides or people.
        acme_projects = json.loads(acme_projects_json)
        self.assertTrue(set(p["id"] for p in acme_projects).isdisjoint({"proj-a", "proj-b"}))

        acme_dir = store.instance_dir("acme-studio")
        with store.bind(acme_dir, "acme-studio"):
            self.assertEqual(sorted(store.products()), ["shop"])
            acme_team = team.view(team.OWNER)
            self.assertEqual([p["email"] for p in acme_team["people"]], ["nora@example.com"])
            acme_box = store.inbox()
            all_acme_items = acme_box["items"] + acme_box["resolved"]
            self.assertTrue({x["title"] for x in all_acme_items}.isdisjoint({"Approve API schema", "Check staging logs"}))
            self.assertTrue({x["project"] for x in all_acme_items}.isdisjoint({"proj-a", "proj-b"}))
            self.assertEqual(acme_box["resolved"], [])
            self.assertEqual(levels.level("open-pr"), "allowed")
            self.assertEqual(levels.level("send-agent", product="shop"), "allowed")
            self.assertFalse(os.path.exists(store.path("updates", "proj-a.jsonl")))
            self.assertFalse(os.path.exists(store.path("updates", "proj-b.jsonl")))

        code, acme_inbox_body = self._get(base, f"/i/acme-studio/api/inbox/open?k={key}")
        self.assertEqual(code, 200)
        acme_inbox = json.loads(acme_inbox_body)
        self.assertEqual(acme_inbox["closed"], {})
        self.assertEqual(
            [x["id"] for x in before_inbox["items"] if x["id"] == open_id],
            [open_id],
        )
        self.assertEqual(
            [x["id"] for x in before_inbox["resolved"] if x["id"] == resolved_id],
            [resolved_id],
        )

    def test_access_owner_reads_migrated_instance_1_and_is_isolated_from_new_instance(self):
        self._build_single_instance_home()
        base = self._start_server()

        before_team = self._get(base, "/api/team", email="olive@example.com")
        before_inbox = self._get(base, "/api/inbox/open", email="olive@example.com")
        before_levels = self._get(base, "/api/levels", email="olive@example.com")
        self.assertEqual((before_team[0], before_inbox[0], before_levels[0]), (200, 200, 200))

        self._must_cli("instances", "init", "--name", "Demo instance")
        self._must_cli(
            "instances", "add", "acme-studio",
            "--name", "Acme Studio",
            "--owner-email", "nora@example.com",
            "--owner-name", "Nora",
            "--product", "shop",
            "--product-name", "Sample Store",
            "--no-sample",
        )

        # Olive (instance #1 owner) gets identical bytes on both `/` and `/i/main/`, and is refused on `acme-studio`.
        for prefix in ("", "/i/main"):
            self.assertEqual(self._get(base, f"{prefix}/api/team", email="olive@example.com"), before_team)
            self.assertEqual(self._get(base, f"{prefix}/api/inbox/open", email="olive@example.com"), before_inbox)
            self.assertEqual(self._get(base, f"{prefix}/api/levels", email="olive@example.com"), before_levels)
        code, refused = self._get(base, "/i/acme-studio/api/team", email="olive@example.com")
        self.assertEqual(code, 403)
        self.assertNotIn(b"nora@example.com", refused)

        # Nora (instance #2 owner) sees only her instance and none of Olive's projects, inbox items or people.
        self.assertEqual(self._get(base, "/i/main/api/team", email="nora@example.com")[0], 403)
        code, nora_team = self._get(base, "/i/acme-studio/api/team", email="nora@example.com")
        self.assertEqual(code, 200)
        self.assertEqual([p["email"] for p in json.loads(nora_team)["people"]], ["nora@example.com"])
        code, nora_inbox = self._get(base, "/i/acme-studio/api/inbox/open", email="nora@example.com")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(nora_inbox), {"open": [], "closed": {}, "snooze": {}})
        with mock.patch.object(store, "REQUIRE_BOUND", False):
            self.assertEqual(json.loads(self._must_cli("--instance", "acme-studio", "--json", "project", "list")), [])
