import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import access_jwt, build, cli, config, ds_kit, skills, sources, store, t3, tokens
from tests import datasource_env

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)


def run_cli(*argv):
    return cli.main(list(argv))


def run_json(*argv):
    a = cli.parser().parse_args(list(argv))
    a.json = True
    obj, text = a.fn(a)
    return obj, text


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_config_get_set_list_round_trip(self):
        # Starts with empty config
        obj, text = run_json("config", "list")
        self.assertEqual(obj, {})
        self.assertEqual(text, "no config")

        # Set string value
        code = run_cli("config", "set", "access.team", "https://example.cloudflareaccess.com")
        self.assertEqual(code, 0)
        self.assertEqual(config.get("access.team"), "https://example.cloudflareaccess.com")

        # Get via CLI
        val, text = run_json("config", "get", "access.team")
        self.assertEqual(val, "https://example.cloudflareaccess.com")
        self.assertEqual(text, "https://example.cloudflareaccess.com")

        # Set JSON array value
        code = run_cli("config", "set", "kit.bases", "--as-json", '["feat/migration", "develop"]')
        self.assertEqual(code, 0)
        self.assertEqual(config.get("kit.bases"), ["feat/migration", "develop"])

        val, text = run_json("config", "get", "kit.bases")
        self.assertEqual(val, ["feat/migration", "develop"])
        self.assertEqual(json.loads(text), ["feat/migration", "develop"])

        # Set number and boolean
        run_cli("config", "set", "settings.timeout", "--as-json", "30")
        self.assertEqual(config.get("settings.timeout"), 30)

        run_cli("config", "set", "settings.enabled", "--as-json", "true")
        self.assertEqual(config.get("settings.enabled"), True)

        # List all config
        cfg, text = run_json("config", "list")
        self.assertEqual(cfg["access"]["team"], "https://example.cloudflareaccess.com")
        self.assertEqual(cfg["kit"]["bases"], ["feat/migration", "develop"])
        self.assertEqual(cfg["settings"]["timeout"], 30)
        self.assertEqual(cfg["settings"]["enabled"], True)
        self.assertIn("access.team=https://example.cloudflareaccess.com", text)
        self.assertIn('kit.bases=["feat/migration", "develop"]', text)

        # Missing key raises error
        with self.assertRaises(store.FactoryError):
            run_json("config", "get", "nonexistent.key")

        # Without --as-json a value stays a string, even when it looks like JSON
        run_cli("config", "set", "kit.ref", "2026.10")
        self.assertEqual(config.get("kit.ref"), "2026.10")

    def test_config_set_refuses_clobber_and_bad_shapes(self):
        config.set_value("access.team", "https://t.cloudflareaccess.com")
        with self.assertRaises(store.FactoryError):
            config.set_value("access", "oops")  # would wipe team
        with self.assertRaises(store.FactoryError):
            config.set_value("access.team.x", "y")  # team is a value, not a group
        self.assertEqual(config.get("access.team"), "https://t.cloudflareaccess.com")
        with self.assertRaises(store.FactoryError):
            config.set_value("kit.bases", "not json", as_json=True)
        config.set_value("kit.bases", "develop")  # a string, not a list
        with self.assertRaises(store.FactoryError):
            ds_kit.kit_bases()
        with open(store.path("config.json"), "w") as f:
            json.dump(["not", "an", "object"], f)
        with self.assertRaises(store.FactoryError):
            config.load()

    def test_doctor_reports_access_and_kit(self):
        run_cli("product", "set", "testprod", "--name", "Test Product")
        run_cli("project", "add", "ds", "--product", "testprod", "--kind", "build", "--name", "DS")
        p = store.find_project("ds")
        p["source"] = "ds-kit"
        store.save_project(p)
        with mock.patch.object(sources, "run", return_value="abc123"):
            checks = {name: (ok, detail) for name, ok, detail in sources.doctor_checks()}
            self.assertEqual(checks["access"], (True, "not configured: tunnelled requests are refused"))
            self.assertFalse(checks["ds kit"][0])
            config.set_value("access.team", "http://t.cloudflareaccess.com")
            config.set_value("kit.repo", self.tmp.name)
            checks = {name: (ok, detail) for name, ok, detail in sources.doctor_checks()}
            self.assertFalse(checks["access"][0])
            self.assertTrue(checks["ds kit"][0])
            config.set_value("access.team", "https://t.cloudflareaccess.com")
            config.set_value("access.aud", "aud-1")
            for bad in ("", " aud-m", "aud-1"):  # empty, padded, or the dashboard app's own tag
                config.set_value("access.machine_aud", bad)
                self.assertFalse(dict((n, ok) for n, ok, _ in sources.doctor_checks())["access"], bad)
            config.set_value("access.machine_aud", "aud-m")
            self.assertEqual(dict((n, d) for n, _, d in sources.doctor_checks())["access"], "https://t.cloudflareaccess.com (+ machines app)")

    def test_access_refuses_on_corrupt_config(self):
        with open(store.path("config.json"), "w") as f:
            f.write("{bad")
        self.assertFalse(access_jwt.allowed({"Cf-Ray": "r", "Cf-Access-Jwt-Assertion": "x"}))
        self.assertTrue(access_jwt.allowed({}))

    def test_access_jwt_accepts_valid_token(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        team = "https://team.cloudflareaccess.com"
        token = jwt.encode({"iss": team, "aud": "aud-1"}, key, algorithm="RS256")
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = key.public_key()
        headers = {"Cf-Ray": "r", "Cf-Access-Jwt-Assertion": token}
        with mock.patch.object(access_jwt, "_get_jwks", return_value=signing):
            config.set_value("access.aud", "aud-1")
            for value in (team, team + "/"):  # a trailing slash must not lock everyone out
                config.set_value("access.team", value)
                self.assertTrue(access_jwt.allowed(headers), value)
            config.set_value("access.team", "team.cloudflareaccess.com")  # no scheme: refused
            self.assertFalse(access_jwt.allowed(headers))
            config.set_value("access.team", team)
            config.set_value("access.aud", "other")
            self.assertFalse(access_jwt.allowed(headers))

    def test_machine_app_token_is_accepted_but_never_a_person(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        team = "https://team.cloudflareaccess.com"
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = key.public_key()

        def headers(claims):
            return {"Cf-Ray": "r", "Cf-Access-Jwt-Assertion": jwt.encode({"iss": team, **claims}, key, algorithm="RS256")}

        machine = headers({"aud": ["aud-m"], "common_name": "x.access"})
        machine_with_email = headers({"aud": ["aud-m"], "email": "someone@example.com"})
        person = headers({"aud": ["aud-1"], "email": "owner@example.com"})
        with mock.patch.object(access_jwt, "_get_jwks", return_value=signing):
            config.set_value("access.team", team)
            config.set_value("access.aud", "aud-1")
            self.assertFalse(access_jwt.allowed(machine))  # no machines app configured: refused
            config.set_value("access.machine_aud", "aud-m")
            self.assertTrue(access_jwt.allowed(machine))
            self.assertFalse(access_jwt.is_person(machine))
            self.assertFalse(access_jwt.is_person(machine_with_email))  # the machines app never makes a person
            self.assertTrue(access_jwt.is_person(person))

    def test_access_jwt_unconfigured_and_local(self):
        # In unconfigured state (no access.team or access.aud in config)
        self.assertIsNone(config.get("access.team"))
        self.assertIsNone(config.get("access.aud"))

        # Local requests (no Cf-Ray or Cf-Connecting-Ip headers) are allowed
        self.assertTrue(access_jwt.allowed({}))
        self.assertTrue(access_jwt.allowed({"User-Agent": "curl/8.0"}))
        self.assertTrue(access_jwt.allowed({"Host": "127.0.0.1:3045"}))

        # Tunnelled requests (carrying CF headers) are refused fail-closed when unconfigured
        self.assertFalse(access_jwt.allowed({"Cf-Ray": "ray-12345"}))
        self.assertFalse(access_jwt.allowed({"Cf-Connecting-Ip": "198.51.100.1"}))
        self.assertFalse(access_jwt.allowed({
            "Cf-Ray": "ray-12345",
            "Cf-Connecting-Ip": "198.51.100.1",
            "Cf-Access-Jwt-Assertion": "some-token",
        }))

        # When configured, still fails closed on invalid tokens
        config.set_value("access.team", "https://test.cloudflareaccess.com")
        config.set_value("access.aud", "test-audience-tag")
        self.assertTrue(access_jwt.allowed({}))
        self.assertFalse(access_jwt.allowed({"Cf-Ray": "ray-12345"}))
        self.assertFalse(access_jwt.allowed({
            "Cf-Ray": "ray-12345",
            "Cf-Access-Jwt-Assertion": "invalid.jwt.token",
        }))

    def test_kit_source_disabled_and_factory_build_succeeds(self):
        # With empty config, kit source is disabled
        self.assertFalse(ds_kit.kit_repo())
        self.assertEqual(ds_kit.show("UNITS.md"), "")
        self.assertEqual(ds_kit.kit_prs(), [])
        self.assertEqual(ds_kit.scope_history(), [])
        self.assertEqual(ds_kit.ds_kit(), {})
        with self.assertRaises(store.FactoryError):
            sources.ds_notes_items("any_project")

        # Set up a product and a project with source="ds-kit" in temp FACTORY_HOME
        run_cli("product", "set", "testprod", "--name", "Test Product", "--repo", "org/repo")
        run_cli("project", "add", "ds", "--product", "testprod", "--kind", "build", "--name", "DS Project")
        p = store.find_project("ds")
        p["source"] = "ds-kit"
        store.save_project(p)

        # Mock external datasources (T3, tokens, gh)
        nowhere = os.path.join(self.tmp.name, "nowhere")
        usage = os.path.join(self.tmp.name, "usage-scan-cache.json")
        with open(usage, "w") as f:
            json.dump({"version": 9, "sessions": [], "models": [], "files": {}}, f)

        with mock.patch.dict(os.environ, datasource_env(nowhere, FACTORY_USAGE_CACHE=usage)), \
             mock.patch.object(t3, "connect", return_value=mock.MagicMock()), \
             mock.patch.object(t3, "agents", return_value=([], {})), \
             mock.patch.object(t3, "thread_attribution_map", return_value=({}, {})), \
             mock.patch.object(t3, "unknown_statuses", return_value={}), \
             mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, NOW)), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(skills, "collect", return_value=([], [], 0.001)), \
             mock.patch.object(sources, "run_lane", return_value=([], [])):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                code = run_cli("build")
            self.assertEqual(code, 0)
            self.assertIn("kit.repo is unset", out.getvalue())
            self.assertTrue(os.path.exists(store.path("site", "factory.html")))

    def test_owner_name_and_kit_search_defaults_and_overrides(self):
        from factory import relay
        self.assertEqual(config.owner(), "the owner")
        self.assertEqual(relay._owner_title(), "The owner")
        self.assertEqual(ds_kit.kit_search_base(), "develop")
        self.assertEqual(ds_kit.kit_search(), "ds- in:head")

        config.set_value("owner.name", "alice")
        self.assertEqual(config.get("owner.name"), "alice")
        self.assertEqual(relay._owner_title(), "Alice")

        config.set_value("owner.name", "5", as_json=True)
        self.assertEqual(config.owner(), "the owner")
        with open(store.path("config.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(config.owner(), "the owner")
        self.assertEqual(relay._owner_title(), "The owner")
        with open(store.path("config.json"), "w") as f:
            f.write("{}")

        config.set_value("kit.search_base", "main")
        self.assertEqual(ds_kit.kit_search_base(), "main")

        config.set_value("kit.search", "feature- in:head")
        self.assertEqual(ds_kit.kit_search(), "feature- in:head")

    def test_review_creators(self):
        self.assertIsNone(config.review_creators("acme/shop"))

        config.set_value(
            "review.ci_creators",
            '{"acme/shop": ["github-actions[bot]"], "acme/empty": []}',
            as_json=True,
        )
        self.assertEqual(config.review_creators("acme/shop"), {"github-actions[bot]"})
        self.assertEqual(config.review_creators("Acme/Shop"), {"github-actions[bot]"})
        self.assertIsNone(config.review_creators("acme/other"))
        self.assertEqual(config.review_creators("acme/empty"), set())

        config.set_value("review.ci_creators", '{"acme/shop": "github-actions[bot]"}', as_json=True)
        with self.assertRaises(store.FactoryError):
            config.review_creators("acme/shop")
        store.write(config.CONFIG_REL, {"review": {"ci_creators": "not-a-dict"}})
        with self.assertRaises(store.FactoryError):
            config.review_creators("acme/shop")

    def test_t3_url_validation_and_trailing_slash(self):
        self.assertEqual(config.t3_url(), config.T3_HOSTED_URL)  # unset or blank: T3's hosted link page

        run_cli("config", "set", "t3.url", "https://t3.example.com/")
        self.assertEqual(config.t3_url(), "https://t3.example.com")

        config.set_value("t3.url", "  http://127.0.0.1:3773///  ")
        self.assertEqual(config.t3_url(), "http://127.0.0.1:3773")

        config.set_value("t3.url", "   ")
        self.assertEqual(config.t3_url(), config.T3_HOSTED_URL)  # unset or blank: T3's hosted link page

        for bad in ("t3.example.com", "ftp://t3.example.com", "javascript:alert(1)", "https://t3.example.com/a b",
                    "https://t3.example.com/base", "https://t3.example.com/?x=1"):
            config.set_value("t3.url", bad)
            with self.assertRaises(store.FactoryError):
                config.t3_url()

        config.set_value("t3.url", "123", as_json=True)
        with self.assertRaises(store.FactoryError):
            config.t3_url()

    def test_config_history_and_undo_round_trip(self):
        rows, text = run_json("config", "history")
        self.assertEqual(rows, [])
        self.assertEqual(text, "no config history")

        with self.assertRaises(store.FactoryError):
            run_json("config", "undo")

        run_cli("config", "set", "owner.name", "alice")
        run_cli("config", "set", "owner.name", "bob")
        run_cli("config", "set", "settings.timeout", "--as-json", "30")

        hist, hist_text = run_json("config", "history")
        self.assertEqual(len(hist), 3)
        for entry in hist:
            self.assertEqual(set(entry.keys()), {"key", "old", "new", "at", "by"})
        self.assertEqual(hist[0]["key"], "owner.name")
        self.assertIsNone(hist[0]["old"])
        self.assertEqual(hist[0]["new"], "alice")
        self.assertEqual(hist[1]["old"], "alice")
        self.assertEqual(hist[1]["new"], "bob")
        self.assertEqual(hist[2]["key"], "settings.timeout")
        self.assertEqual(hist[2]["new"], 30)
        self.assertIn("owner.name\talice -> bob", hist_text)

        # Filter history by key
        owner_hist, _ = run_json("config", "history", "owner.name")
        self.assertEqual([e["new"] for e in owner_hist], ["alice", "bob"])

        # Undo last change (settings.timeout -> unset)
        undone, undo_text = run_json("config", "undo")
        self.assertEqual(undone["key"], "settings.timeout")
        self.assertEqual(undone["old"], 30)
        self.assertIsNone(undone["new"])
        self.assertEqual(undone["by"], "undo")
        self.assertEqual(undo_text, "ok: settings.timeout unset")
        with self.assertRaises(store.FactoryError):
            run_json("config", "get", "settings.timeout")
        # Empty parent dict was cleaned up
        self.assertNotIn("settings", config.load())

        # Undo of an undo restores settings.timeout=30
        re_undone, re_text = run_json("config", "undo")
        self.assertEqual(re_undone["key"], "settings.timeout")
        self.assertIsNone(re_undone["old"])
        self.assertEqual(re_undone["new"], 30)
        self.assertEqual(re_undone["by"], "undo")
        self.assertEqual(re_text, "ok: settings.timeout=30")
        self.assertEqual(config.get("settings.timeout"), 30)

        # Undo a specific key (owner.name -> alice), leaving settings.timeout untouched
        owner_undone, owner_text = run_json("config", "undo", "owner.name")
        self.assertEqual(owner_undone["old"], "bob")
        self.assertEqual(owner_undone["new"], "alice")
        self.assertEqual(owner_text, "ok: owner.name=alice")
        self.assertEqual(config.get("owner.name"), "alice")
        self.assertEqual(config.get("settings.timeout"), 30)

        # Undo of an undo for that specific key
        owner_re, _ = run_json("config", "undo", "owner.name")
        self.assertEqual(owner_re["new"], "bob")
        self.assertEqual(config.get("owner.name"), "bob")

    def test_config_undo_key_never_changed_and_failed_writes_skip_history(self):
        config.set_value("access.team", "https://t.cloudflareaccess.com")
        with self.assertRaises(store.FactoryError):
            run_json("config", "undo", "never.changed")
        code = run_cli("config", "undo", "never.changed")
        self.assertNotEqual(code, 0)

        # Failed set_value must not append to history
        before = len(config.history())
        with self.assertRaises(store.FactoryError):
            config.set_value("access", "oops")
        with self.assertRaises(store.FactoryError):
            config.set_value("kit.bases", "{bad", as_json=True)
        self.assertEqual(len(config.history()), before)

        # Corrupt config-history.json raises FactoryError
        store.write(config.CONFIG_HISTORY_REL, {"not": "a-list"})
        with self.assertRaises(store.FactoryError):
            config.history()

    def test_config_history_bounded_to_200_and_single_lock(self):
        from contextlib import contextmanager
        depth = [0]
        calls = [0]
        orig_lock = store.lock

        @contextmanager
        def non_reentrant_lock(name=".lock", wait=True):
            if depth[0] > 0:
                raise AssertionError("store.lock entered reentrantly")
            depth[0] += 1
            calls[0] += 1
            try:
                with orig_lock(name=name, wait=wait) as acquired:
                    yield acquired
            finally:
                depth[0] -= 1

        with mock.patch.object(store, "lock", side_effect=non_reentrant_lock):
            config.set_value("k.a", "v1")
            self.assertEqual(calls[0], 1)
            config.undo("k.a")
            self.assertEqual(calls[0], 2)

        for i in range(205):
            config.set_value("counter.val", str(i))
        hist = config.history()
        self.assertEqual(len(hist), 200)
        self.assertEqual(hist[0]["new"], "5")
        self.assertEqual(hist[-1]["new"], "204")
