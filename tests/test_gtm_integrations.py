import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, cli, config, gtm, gtm_registry, packs, serve, store, team
from factory.store import FactoryError


def run(*argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    in_stream = io.StringIO(stdin_text) if stdin_text is not None else sys.stdin
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", in_stream):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), out.getvalue(), err.getvalue()


class GtmIntegrationsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write("products.json", {k: store.new_product(k) for k in ("acme-host", "acme-market", "acme-shop", "acme-tips", "acme-tools")})  # the pack contract switches known products only

    def _seed_secret(self, name, value):
        code, _, _, err = run("secret", "set", name, stdin_text=value + "\n")
        self.assertEqual(code, 0, err)

    def test_pack_toggles_core_packs_and_marks_others_later(self):
        products = ("acme-shop", "acme-tips", "acme-market", "acme-tools")
        store.write("products.json", {prod: {"id": prod, "name": prod} for prod in products})  # exactly these four
        # Defaults from core registry: growth is on, gtm is off
        for prod in products:
            self.assertTrue(packs.enabled("growth", prod))
            self.assertFalse(packs.enabled("gtm", prod))

        for pk in gtm_registry.PACKS:
            for prod in products:
                if pk["id"] in ("growth", "gtm"):
                    res = gtm.pack_set(pk["id"], prod, True)
                    self.assertTrue(res["enforced"])
                    self.assertIsNone(res["note"])
                    self.assertTrue(packs.enabled(pk["id"], prod))
                else:
                    with self.assertRaisesRegex(FactoryError, "later"):
                        gtm.pack_set(pk["id"], prod, True)

        ov = gtm.overview()
        self.assertEqual(len(ov["packs"]), 8)
        for pinfo in ov["packs"]:
            if pinfo["id"] in ("growth", "gtm"):
                self.assertFalse(pinfo["later"])
                self.assertEqual(pinfo["products"], sorted(products))
            else:
                self.assertTrue(pinfo["later"])
                self.assertEqual(pinfo["products"], [])
        for prod in products:
            self.assertTrue(ov["products"][prod]["on"])
        gtm.pack_set("gtm", "acme-shop", False)
        self.assertFalse(gtm.status("acme-shop")["on"])
        self.assertFalse(packs.enabled("gtm", "acme-shop"))
        with self.assertRaisesRegex(FactoryError, "unknown pack"):
            gtm.pack_set("nope", "acme-shop", True)

    def test_connect_requires_secret_and_only_passing_check_sets_connected(self):
        with self.assertRaisesRegex(FactoryError, "is not set"):
            gtm.integration_connect("postiz", "missing-key")
        self.assertEqual(next(i for i in gtm.integration_list() if i["id"] == "postiz")["state"], "not-connected")

        secret_val = "SECRET-TOKEN-998877-XYZ"
        self._seed_secret("postiz-key", secret_val)
        # Failing check -> unreachable, keyName retained, never connected
        config.set_value("gtm.check.postiz", f"{sys.executable} -c 'import sys; sys.exit(1)'")
        res = gtm.integration_connect("postiz", "postiz-key")
        self.assertEqual((res["state"], res["keyName"]), ("unreachable", "postiz-key"))
        self.assertTrue(res["error"])

        # Passing check -> connected
        config.set_value("gtm.check.postiz", f"{sys.executable} -c 'pass'")
        res2 = gtm.integration_check("postiz")
        self.assertEqual((res2["state"], res2["keyName"], res2["error"]), ("connected", "postiz-key", None))

        # Secret value never appears in CLI output, API JSON, or gtm.json
        _, ov_body = gtm.gtm_data()
        _, cli_data, cli_out, cli_err = run("gtm", "integration", "list")
        raw_gtm = open(store.path(gtm.GTM_REL), encoding="utf-8").read()
        for blob in (json.dumps(ov_body), cli_out, cli_err, json.dumps(cli_data), raw_gtm):
            self.assertNotIn(secret_val, blob)

        # Disconnect clears keyName and state
        res3 = gtm.integration_disconnect("postiz")
        self.assertEqual((res3["state"], res3["keyName"]), ("not-connected", None))

    def test_buffer_and_postiz_are_either_or(self):
        """Owner rule (a3390): never both schedulers."""
        self._seed_secret("postiz-key", "x")
        self._seed_secret("buffer-key", "y")
        config.set_value("gtm.check.postiz", f"{sys.executable} -c 'pass'")
        config.set_value("gtm.check.buffer", f"{sys.executable} -c 'pass'")
        gtm.integration_connect("postiz", "postiz-key")
        with self.assertRaisesRegex(FactoryError, "either-or"):
            gtm.integration_connect("buffer", "buffer-key")
        gtm.integration_disconnect("postiz")
        self.assertEqual(gtm.integration_connect("buffer", "buffer-key")["state"], "connected")
        with self.assertRaisesRegex(FactoryError, "either-or"):
            gtm.integration_connect("postiz", "postiz-key")

    def test_consent_path_c10_refuses_connect_and_files_one_ask(self):
        self._seed_secret("gsc-key", "GSC-VAL-12345")
        with self.assertRaisesRegex(FactoryError, "owner consent"):
            gtm.integration_connect("gsc", "gsc-key")
        with self.assertRaisesRegex(FactoryError, "not available yet"):
            gtm.integration_connect("sellbird", "gsc-key")

        r1 = gtm.integration_request_consent("gsc", "acme-tips")
        self.assertEqual(r1["state"], "awaiting-owner")
        self.assertTrue(r1["askItem"])
        # Idempotent: calling again does not file a duplicate inbox item
        r2 = gtm.integration_request_consent("gsc", "acme-tips")
        self.assertEqual(r2["askItem"], r1["askItem"])
        items = store.inbox()["items"]
        self.assertEqual(len([i for i in items if i["id"] == r1["askItem"]]), 1)
        self.assertIn("search.google.com/search-console", items[0]["context"])

        # Failing check keeps awaiting-owner (never flips to connected)
        config.set_value("gtm.check.gsc", f"{sys.executable} -c 'import sys; sys.exit(1)'")
        r3 = gtm.integration_check("gsc")
        self.assertEqual(r3["state"], "awaiting-owner")

        # Passing check transitions to connected
        config.set_value("gtm.check.gsc", f"{sys.executable} -c 'pass'")
        r4 = gtm.integration_check("gsc")
        self.assertEqual(r4["state"], "connected")

    def test_fallback_and_sources_keep_last_read_on_error(self):
        packs.on("gtm", "acme-tips")  # sources are product work: refused while the pack is off
        fb = gtm.integration_fallback("postiz", "acme-shop", True)
        self.assertTrue(fb["fallbacks"]["postiz"])
        self.assertTrue(gtm.status("acme-shop")["fallbacks"]["postiz"])

        good_cmd = f"{sys.executable} -c 'import json; print(json.dumps({{\"name\": \"Active\", \"value\": 42, \"detail\": \"ok\"}}))'"
        gtm.source_set("analytics", "acme-tips", good_cmd)
        read1 = gtm.source_pull("analytics", "acme-tips")
        self.assertEqual((read1["name"], read1["value"]), ("Active", "42"))

        # Bad JSON keeps last read
        gtm.source_set("analytics", "acme-tips", f"{sys.executable} -c 'print(\"{{bad\")'")
        with self.assertRaisesRegex(FactoryError, "bad JSON"):
            gtm.source_pull("analytics", "acme-tips")
        self.assertEqual(gtm.status("acme-tips")["sources"]["analytics"]["value"], "42")

        # Timeout keeps last read
        with mock.patch.object(gtm_registry, "run_cmd", side_effect=FactoryError("timed out after 60 s")):
            with self.assertRaisesRegex(FactoryError, "timed out"):
                gtm.source_pull("analytics", "acme-tips")
        self.assertEqual(gtm.status("acme-tips")["sources"]["analytics"]["value"], "42")

    def test_cli_packs_and_integration_commands(self):
        self._seed_secret("op-key", "SECRET-OP-777")
        config.set_value("gtm.check.openseo", f"{sys.executable} -c 'pass'")
        for argv in (("gtm", "packs", "list"),
                     ("gtm", "packs", "set", "growth", "off", "--product", "acme-shop"),
                     ("gtm", "packs", "set", "gtm", "on", "--product", "acme-shop"),
                     ("gtm", "integration", "connect", "openseo", "--key-name", "op-key"),
                     ("gtm", "integration", "list"),
                     ("gtm", "integration", "fallback", "postiz", "--product", "acme-shop")):
            code, _, out, err = run(*argv)
            self.assertEqual(code, 0, f"{argv}: {err}")
            self.assertNotIn("SECRET-OP-777", out)
        self.assertFalse(packs.enabled("growth", "acme-shop"))
        self.assertTrue(packs.enabled("gtm", "acme-shop"))
        self.assertNotEqual(run("gtm", "packs", "set", "build", "on", "--product", "acme-shop")[0], 0)

    def test_registry_has_no_mail_or_http_imports(self):
        src = open(gtm_registry.__file__, encoding="utf-8").read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(smtplib|urllib|http|socket|email)\b", src, re.M))


class GtmApiAuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write("products.json", {k: store.new_product(k) for k in ("acme-host", "acme-market", "acme-shop", "acme-tips", "acme-tools")})  # the pack contract switches known products only
        config.set_value("team", json.dumps({"people": {
            "owner1": {"email": "owner@example.com", "name": "Owner", "role": "owner"},
            "mem1": {"email": "mem@example.com", "name": "Member", "role": "member"},
        }}), as_json=True)
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.server_close)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def _post(self, body, headers=None, key=None):
        q = f"?k={key}" if key else ""
        r = urllib.request.Request(self.base + "/api/gtm" + q, data=json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_post_api_gtm_owner_only_refuses_worker_service_member_and_allows_owner(self):
        self.assertEqual(team.RULES["/api/gtm"], team.OWNER_ONLY)
        self.assertTrue(serve.instance_allowed("POST", "/api/gtm"))

        # Handler directly refuses worker and service
        for caller in (team.Who(worker=True, id="w1", name="Worker"), team.SERVICE,
                       team.Who(owner=False, id="mem1", name="Member", role="member")):
            code, body = gtm.save_gtm(caller, {"action": "pack", "pack": "gtm", "product": "acme-shop", "on": True})
            self.assertEqual(code, 403)
            self.assertEqual(body.get("refused"), "role")

        # Enable gtm on another product so /api/gtm is active on the instance while acme-shop starts off
        packs.on("gtm", "acme-host")

        # HTTP service token refused
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            code, _ = self._post({"action": "pack", "pack": "gtm", "product": "acme-shop", "on": True}, tunnel)
            self.assertEqual(code, 403)

        # HTTP member refused
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="mem@example.com"):
            code, _ = self._post({"action": "pack", "pack": "gtm", "product": "acme-shop", "on": True}, tunnel)
            self.assertEqual(code, 403)

        # Owner key works
        code, body = self._post({"action": "pack", "pack": "gtm", "product": "acme-shop", "on": True}, key=self.key)
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["enforced"])
        self.assertTrue(gtm.status("acme-shop")["on"])


if __name__ == "__main__":
    unittest.main()
