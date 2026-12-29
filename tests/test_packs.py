"""Tests for the pack registry, manifest validation, per-product state, routes, and `factory pack` CLI."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

from factory import access_jwt, cli, config, growth, packs, serve, store

TEAM_URL = "https://team.cloudflareaccess.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None), err.getvalue()


class PacksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_registry_loads_growth(self):
        items = packs.list()
        names = [p["name"] for p in items]
        self.assertIn("growth", names)
        g = packs.get("growth")
        self.assertEqual(g["module"], "factory.growth")
        self.assertEqual(g["commands"], ["growth"])
        self.assertEqual(g["routes"], {"GET": ["/api/growth"], "POST": ["/api/growth"]})
        self.assertTrue(g["default"])
        self.assertTrue(packs.enabled("growth"))
        self.assertTrue(packs.enabled("growth", "acme"))

    def test_registry_loads_gtm_off_by_default(self):
        items = packs.list()
        names = [p["name"] for p in items]
        self.assertIn("gtm", names)
        g = packs.get("gtm")
        self.assertEqual(g["module"], "factory.gtm")
        self.assertEqual(g["commands"], ["gtm"])
        self.assertEqual(g["routes"], {"GET": ["/api/gtm"], "POST": ["/api/gtm"]})
        self.assertEqual(g["schedules"], ["gtm-batch"])
        self.assertFalse(g["default"])
        cli.main(["product", "set", "acme", "--name", "Acme"])
        self.assertFalse(packs.enabled("gtm"))
        self.assertFalse(packs.enabled("gtm", "acme"))
        packs.on("gtm", "acme")
        self.assertTrue(packs.enabled("gtm", "acme"))
        self.assertTrue(packs.enabled("gtm"))

    def test_bad_pack_json_refused(self):
        with tempfile.TemporaryDirectory() as pdir:
            bad = os.path.join(pdir, "broken")
            os.makedirs(bad)
            with mock.patch.object(packs, "PACKS_DIR", pdir):
                # missing pack.json
                with self.assertRaises(store.FactoryError):
                    packs.list()
                # invalid JSON
                with open(os.path.join(bad, "pack.json"), "w", encoding="utf-8") as f:
                    f.write("{not json")
                with self.assertRaises(store.FactoryError):
                    packs.list()
                # missing required key
                with open(os.path.join(bad, "pack.json"), "w", encoding="utf-8") as f:
                    json.dump({"name": "broken", "what": "bad"}, f)
                with self.assertRaises(store.FactoryError):
                    packs.list()
                # wrong name vs dir
                with open(os.path.join(bad, "pack.json"), "w", encoding="utf-8") as f:
                    json.dump({
                        "name": "other", "what": "one line", "module": "factory.growth",
                        "commands": ["growth"], "routes": {"GET": [], "POST": []},
                        "pages": [], "schedules": [], "default": True,
                    }, f)
                with self.assertRaises(store.FactoryError):
                    packs.list()

    def test_off_for_product_keeps_data_and_on_again(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        growth.propose("acme", [{"title": "Keep my data", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}])
        self.assertTrue(packs.enabled("growth", "acme"))

        packs.off("growth", "acme")
        self.assertFalse(packs.enabled("growth", "acme"))
        self.assertFalse(packs.enabled("growth"))
        self.assertEqual(len(growth.state()["ideas"]), 1)

        packs.on("growth", "acme")
        self.assertTrue(packs.enabled("growth", "acme"))
        self.assertTrue(packs.enabled("growth"))
        self.assertEqual(growth.state()["ideas"][0]["title"], "Keep my data")

    def test_off_for_one_product_is_honoured_while_another_is_on(self):
        """Per-product off: the agent leaves that product out of its run, the page and every write path."""
        for p in ("acme", "beta"):
            cli.main(["product", "set", p, "--name", p.title()])
            growth.propose(p, [{"title": f"Idea for {p}", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}])
        beta_idea = next(i["id"] for i in growth.state()["ideas"] if i["product"] == "beta")
        beta_rule = growth.rule_add("hold", "x", "beta")["id"]
        growth.start(beta_idea)
        growth.result(beta_idea, "+3%", 200)  # waits on a verdict: once beta is off the memo still asks, with the command to finish it
        self.assertIn("beta", [d["idea"]["product"] for d in growth.decisions()])
        packs.off("growth", "beta")
        self.assertIn("growth is off for beta", [growth._step(d) for d in growth.decisions() if d["idea"]["product"] == "beta"][0].lower())
        ov = growth.overview()  # the page draws a card for every decision it gets, so each must be a product it shows
        self.assertTrue(all(d["idea"]["product"] in ov["products"] for d in ov["decisions"]))
        self.assertNotIn("beta", [t["product"] for t in growth.overview()["history"]])
        self.assertNotIn("beta", [r["product"] for r in growth.overview()["rules"]] + [x["product"] for x in growth.overview()["log"]])
        self.assertTrue(packs.enabled("growth"))
        self.assertEqual(sorted(growth.overview()["products"]), ["acme"])
        self.assertFalse([t for t in growth.run()["trace"] if t.startswith("beta")])
        self.assertTrue([t for t in growth.run()["trace"] if t.startswith("acme")])
        for call in (lambda: growth.propose("beta", [{"title": "More", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}]),
                     lambda: growth.focus("beta", True), lambda: growth.pin(beta_idea), lambda: growth.brief("beta"),
                     lambda: growth.rule_add("hold", "x", "beta"), lambda: growth.rule_set(beta_rule, False),
                     lambda: growth.rule_remove(beta_rule)):
            with self.assertRaisesRegex(store.FactoryError, "growth pack is off for beta"):
                call()
        code, body = growth.save_growth({"action": "focus", "product": "beta", "on": True})
        self.assertEqual(code, 400)
        self.assertIn("off for beta", body["error"])
        self.assertEqual(growth.save_growth({"action": "focus", "product": "acme", "on": True})[0], 200)
        self.assertEqual(run("growth", "pin", beta_idea)[0], 1)
        self.assertEqual(len([i for i in growth.state()["ideas"] if i["product"] == "beta"]), 1)  # data kept

    def test_routes_stay_up_while_growth_acts_on_a_product_outside_products_json(self):
        """The page answers whenever the agent still acts on a product, so a memo's link never lands on 'off'."""
        cli.main(["product", "set", "acme", "--name", "Acme"])
        packs.off("growth", "acme")
        self.assertFalse(packs.active("growth"))
        growth.propose("side", [{"title": "Outside products.json", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}])
        self.assertTrue(packs.active("growth"))
        self.assertEqual(sorted(growth.overview()["products"]), ["side"])
        # a product growth knows can be switched off like any other, so the page can go off
        packs.off("growth", "side")
        self.assertFalse(packs.active("growth"))
        self.assertEqual(growth.overview()["products"], {})
        with self.assertRaisesRegex(store.FactoryError, "no product 'nobody'"):
            packs.off("growth", "nobody")
        from factory import doctor
        row = next(r for r in doctor.checks() if r[0] == "pack growth")
        self.assertTrue(row[1])
        listed = cli.pack_list(None)[0]["packs"][0]["products"]
        self.assertEqual(listed, {"acme": False, "side": False})  # every product the pack knows, as doctor

    def test_an_off_products_runs_and_dissent_leave_the_page(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        idea = lambda t: [{"title": t, "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}]
        from factory import config
        config.set_value("growth.money_tags", "ads")
        idea = lambda t: [{"title": t, "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False, "reversible": True}]
        growth.propose("beta", idea("One"))
        growth.propose("beta", idea("Two"))
        growth.propose("beta", idea("Three"))
        growth.autonomy("beta", "act")
        growth.run()
        self.assertTrue(growth.overview()["runs"][-1]["did"])  # beta's test started on its own
        second = [i["id"] for i in growth.state()["ideas"] if i["product"] == "beta"][2]
        growth.pin(second)
        self.assertTrue(growth.overview()["dissent"])
        self.assertTrue([t for r in growth.overview()["runs"] for t in r["trace"] if t.startswith("beta:")])
        packs.off("growth", "beta")
        ov = growth.overview()
        self.assertEqual(ov["dissent"], {})
        self.assertEqual([t for r in ov["runs"] for t in r["trace"] if t.startswith("beta:")], [])
        self.assertEqual([d for r in ov["runs"] for d in r["did"]], [])
        self.assertTrue(growth.state()["runs"][-1]["trace"])  # stored data kept
        # a test that runs for an off product can still be stopped: switching the pack off never strands it
        running = next(i for i in growth.state()["ideas"] if i["product"] == "beta" and i["status"] == "running")
        listed = growth._cli_list(type("A", (), {"product": "beta"})())[0]
        self.assertEqual([i["id"] for i in listed], [running["id"]])  # still findable while the pack is off
        growth.stop(running["id"])
        self.assertNotEqual(next(i for i in growth.state()["ideas"] if i["id"] == running["id"])["status"], "running")
        with self.assertRaisesRegex(store.FactoryError, "growth pack is off for beta"):
            growth._cli_list(type("A", (), {"product": "beta"})())

    def test_a_test_in_flight_for_an_off_product_is_still_asked_about_and_can_be_finished(self):
        cli.main(["product", "set", "beta", "--name", "Beta"])
        from factory import config
        config.set_value("growth.money_tags", "ads")
        growth.propose("beta", [{"title": "One", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False, "reversible": True}])
        growth.autonomy("beta", "act")
        growth.run()
        iid = next(i["id"] for i in growth.state()["ideas"] if i["status"] == "running")
        packs.off("growth", "beta")
        dec = growth.decisions()
        self.assertEqual([(d["kind"], d["idea"]["id"]) for d in dec], [("finish", iid)])
        self.assertIn("1 decision(s) need attention", growth._cli_status(None)[1])  # status counts it, the page does not
        self.assertEqual(growth._cli_status(None)[0]["finish"], [iid])  # and --json says which
        with mock.patch.object(growth, "_anchor", return_value="p1"), mock.patch.object(growth, "_open_memo", return_value=False), \
                mock.patch.object(growth.store, "add_ask_item", return_value={"id": "x"}) as ask:
            growth.memo()
        steps = ask.call_args[0][4]
        self.assertTrue(steps.startswith("1. Growth is off for beta"), steps)  # no 'open the page' step: it shows nothing here
        ov = growth.overview()
        self.assertEqual(ov["decisions"], [])  # the page never gets a card for a product it does not draw
        self.assertTrue(all(d["idea"]["product"] in ov["products"] for d in ov["decisions"]))
        self.assertIn(f"factory growth stop {iid}", growth._step(dec[0]))
        growth.result(iid, -0.1, 50, breach=True)  # a guardrail breach after the pack was switched off
        dec = growth.decisions()
        self.assertEqual([(d["kind"], d["idea"]["id"]) for d in dec], [("finish", iid)])
        self.assertIn(f"factory growth verdict {iid} keep|iterate|rollback", growth._step(dec[0]))
        self.assertEqual([i["id"] for i in growth._cli_list(type("A", (), {"product": "beta"})())[0]], [iid])
        growth.verdict(iid, "rollback")
        self.assertEqual(growth.decisions(), [])  # finished: nothing left to ask, and it leaves the list
        with self.assertRaisesRegex(store.FactoryError, "growth pack is off for beta"):
            growth.verdict(iid, None, undo=True)  # undo would put the test back in flight
        with self.assertRaisesRegex(store.FactoryError, "growth pack is off for beta"):
            growth._cli_list(type("A", (), {"product": "beta"})())

    def test_a_memo_keeps_the_page_step_while_any_decision_is_not_a_finish(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        idea = lambda t: [{"title": t, "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}]
        for n in range(4):
            growth.propose("beta", idea(f"B{n}"))
        with growth._txn() as st:
            for i in st["ideas"]:
                i["status"] = "verdict"
        growth.propose("acme", idea("A"))
        packs.off("growth", "beta")
        self.assertEqual([d["kind"] for d in growth.decisions()], ["finish"] * 4 + ["pick"])
        with mock.patch.object(growth, "_anchor", return_value="p1"), mock.patch.object(growth, "_open_memo", return_value=False), \
                mock.patch.object(growth.store, "add_ask_item", return_value={"id": "x"}) as ask:
            growth.memo()
        self.assertTrue(ask.call_args[0][4].startswith("1. Open"), ask.call_args[0][4])  # acme's pick is only on the page

    def test_a_run_recorded_before_didby_hides_its_lines_while_a_product_is_off(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        with growth._txn() as st:
            st["runs"].append({"at": "2026-12-01T00:00:00Z", "did": ["Started on my own: Old one"], "trace": [], "filed": None})
        self.assertEqual(growth.overview()["runs"][-1]["did"], ["Started on my own: Old one"])
        packs.off("growth", "beta")
        self.assertEqual(growth.overview()["runs"][-1]["did"], [])  # cannot tell whose line it is: hidden

    def test_a_broken_growth_manifest_falls_back_to_the_overrides(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        packs.off("growth", "beta")
        with mock.patch.object(packs, "get", side_effect=store.FactoryError("unknown pack 'growth'")):
            self.assertTrue(growth._on("acme"))
            self.assertFalse(growth._on("beta"))
            growth.overview(), growth.decisions()  # listing and the memo still work

    def test_the_growth_manifest_default_applies_to_products_without_an_override(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        packs.on("growth", "beta")
        with mock.patch.object(packs, "get", return_value={**packs.get("growth"), "default": False}):
            self.assertFalse(growth._on("acme"))
            self.assertTrue(growth._on("beta"))
            with self.assertRaisesRegex(store.FactoryError, "growth pack is off for acme"):
                growth._check_on("acme")

    def test_a_malformed_packs_config_falls_back_to_on(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        config.update("packs", lambda _: ["not", "an", "object"], by="test")
        self.assertTrue(growth._on("acme"))
        growth.overview(), growth.decisions()  # listing and the memo still work

    def test_the_pack_state_is_read_once_per_call_not_once_per_item(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        growth.propose("acme", [{"title": "One", "impact": 5, "confidence": 5, "effort": 1, "tags": [], "money": False}])

        def reads(n):
            with growth._txn() as st:
                st["log"] = [{"product": "acme", "at": "2026-12-01T00:00:00Z", "msg": "x"}] * n
                st["runs"] = [{"at": "2026-12-01T00:00:00Z", "did": [], "didBy": [], "trace": ["acme: x"] * n, "filed": None}]
            # count the config reads themselves: a per-item packs.enabled() would go around _pack_state
            with mock.patch.object(config, "get", wraps=config.get) as cg:
                growth.overview(), growth.decisions(), growth._cli_list(type("A", (), {"product": None})())
            return cg.call_count

        self.assertEqual(reads(1), reads(50))  # more log and trace lines never mean more config reads

    def test_one_bad_packs_value_keeps_every_valid_override(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        cli.main(["product", "set", "beta", "--name", "Beta"])
        packs.off("growth", "acme")
        config.update("packs.growth.beta", lambda _: "false", by="test")  # `config set` without --as-json stores text
        self.assertFalse(growth._on("acme"))  # still off: the typo on beta never switches it back on
        self.assertFalse(growth._on("beta"))  # and beta's own bad value reads as off, never as the permissive default
        with self.assertRaisesRegex(store.FactoryError, "growth pack is off for acme"):
            growth._check_on("acme")

    def test_a_stale_override_for_a_removed_product_does_not_hide_a_legacy_run(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        with growth._txn() as st:
            st["runs"].append({"at": "2026-12-01T00:00:00Z", "did": ["Started on my own: Old one"], "trace": [], "filed": None})
        config.update("packs.growth.ghost", lambda _: False, by="test")  # a product deleted after it was switched off
        self.assertEqual(growth.overview()["runs"][-1]["did"], ["Started on my own: Old one"])

    def test_a_pack_whose_module_does_not_import_is_an_error_not_a_traceback(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        with mock.patch.object(packs, "load_module", side_effect=ImportError("boom")):
            with self.assertRaisesRegex(store.FactoryError, "cannot import"):
                packs.enabled("growth")
            self.assertTrue(packs.active("growth"))  # the route reports the error instead of a 404

    def test_unknown_or_removed_product_never_turns_a_pack_on(self):
        cli.main(["product", "set", "acme", "--name", "Acme"])
        with self.assertRaisesRegex(store.FactoryError, "no product 'nosuch'"):
            packs.on("growth", "nosuch")
        packs.off("growth", "acme")
        config.update("packs.growth.gone", lambda _: True, by="test")  # a product removed after it was switched on
        self.assertFalse(packs.enabled("growth"))

    def test_a_broken_sibling_pack_does_not_break_growth_or_serve(self):
        with tempfile.TemporaryDirectory() as pdir:
            os.makedirs(os.path.join(pdir, "growth"))
            with open(os.path.join(packs.PACKS_DIR, "growth", "pack.json"), encoding="utf-8") as src, \
                    open(os.path.join(pdir, "growth", "pack.json"), "w", encoding="utf-8") as dst:
                dst.write(src.read())
            os.makedirs(os.path.join(pdir, "broken"))
            with open(os.path.join(pdir, "broken", "pack.json"), "w", encoding="utf-8") as f:
                f.write("{not json")
            os.makedirs(os.path.join(pdir, "noroutes"))
            with open(os.path.join(pdir, "noroutes", "pack.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "noroutes", "what": "declares a route its module lacks", "module": "factory.growth",
                           "commands": [], "routes": {"GET": ["/api/nothing"], "POST": []}, "pages": [],
                           "schedules": [], "default": True}, f)
            with mock.patch.object(packs, "PACKS_DIR", pdir):
                get_routes, post_routes = packs.routes()
                self.assertEqual(sorted(get_routes), ["/api/growth"])
                self.assertEqual(sorted(post_routes), ["/api/growth"])
                self.assertTrue(packs.enabled("growth"))
                rows = {r["name"]: r for r in packs.doctor()}
                self.assertEqual((rows["broken"]["ok"], rows["noroutes"]["ok"], rows["growth"]["ok"]), (False, False, True))
                self.assertIn("/api/nothing", rows["noroutes"]["error"])

    def test_cli_list_shape_on_off_and_doctor(self):
        self.assertEqual(run("product", "set", "acme", "--name", "Acme")[0], 0)
        self.assertEqual(run("product", "set", "widget", "--name", "Widget")[0], 0)

        code, data, err = run("pack", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("packs", data)
        g = next(p for p in data["packs"] if p["name"] == "growth")
        self.assertEqual(set(g), {"name", "what", "module", "commands", "routes", "pages", "schedules", "default", "enabled", "products"})
        self.assertEqual(g["products"], {"acme": True, "widget": True})

        self.assertEqual(run("pack", "off", "growth", "--product", "acme")[0], 0)
        code, data, _ = run("pack", "list")
        g = next(p for p in data["packs"] if p["name"] == "growth")
        self.assertTrue(g["enabled"])
        self.assertEqual(g["products"], {"acme": False, "widget": True})

        code, doc, _ = run("pack", "doctor")
        self.assertEqual(code, 0)
        row = next(r for r in doc["packs"] if r["name"] == "growth")
        self.assertTrue(row["ok"])
        self.assertEqual(row["on_products"], ["widget"])
        self.assertEqual(row["off_products"], ["acme"])

        with tempfile.TemporaryDirectory() as pdir:
            os.makedirs(os.path.join(pdir, "badpack"))
            with open(os.path.join(pdir, "badpack", "pack.json"), "w", encoding="utf-8") as f:
                f.write("{broken")
            with mock.patch.object(packs, "PACKS_DIR", pdir):
                code, doc, _ = run("pack", "doctor")
                self.assertEqual(code, 1)
                self.assertEqual(len(doc["packs"]), 1)
                self.assertFalse(doc["packs"][0]["ok"])
                self.assertIn("not valid JSON", doc["packs"][0]["error"])


class RouteAndAccessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        signing = mock.MagicMock()
        signing.get_signing_key_from_jwt.return_value.key = KEY.public_key()
        for p in (
            mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name}),
            mock.patch.object(access_jwt, "_get_jwks", return_value=signing),
        ):
            p.start()
            self.addCleanup(p.stop)
        config.set_value("access.team", TEAM_URL)
        config.set_value("access.aud", "aud-1")
        config.set_value("team.people", json.dumps({
            "olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"},
            "pat": {"name": "Pat", "email": "pat@example.com", "projects": {"p1": "pm"}},
        }), as_json=True)
        cli.main(["product", "set", "acme", "--name", "Acme"])
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def _req(self, method, path, body=None, email=None):
        headers = {}
        url = self.base + path
        if email:
            tok = jwt.encode({"iss": TEAM_URL, "aud": "aud-1", "email": email}, KEY, algorithm="RS256")
            headers.update({"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": tok})
        else:
            url += f"?k={self.key}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_core_packs_route_switches_gtm_on_while_its_own_route_is_off(self):
        self.assertEqual(self._req("GET", "/api/gtm")[0], 404)  # gtm is off for every product
        status, body = self._req("GET", "/api/packs")
        self.assertEqual(status, 200)
        self.assertEqual({r["name"]: r["off_products"] for r in body["packs"]}["gtm"], ["acme"])
        self.assertEqual(self._req("POST", "/api/packs", {"pack": "gtm", "product": "acme", "on": True},
                                   email="pat@example.com")[0], 403)  # owner only
        status, body = self._req("POST", "/api/packs", {"pack": "gtm", "product": "acme", "on": True}, email="olive@example.com")
        self.assertEqual(status, 200, body)
        self.assertEqual({r["name"]: r["on_products"] for r in body["packs"]}["gtm"], ["acme"])
        self.assertEqual(self._req("GET", "/api/gtm")[0], 200)
        status, body = self._req("POST", "/api/packs", {"pack": "gtm", "product": "ghost", "on": True}, email="olive@example.com")
        self.assertEqual(status, 400)
        self.assertIn("no product", body["error"])

    def test_off_pack_route_returns_404_and_access_is_owner_only(self):
        # On by default: GET 200, POST owner-only (403 for PM, 200 for owner)
        self.assertEqual(self._req("GET", "/api/growth", email="pat@example.com")[0], 200)
        code, body = self._req("POST", "/api/growth", {"action": "focus", "product": "acme", "on": True}, email="pat@example.com")
        self.assertEqual((code, body.get("refused")), (403, "role"))
        code, _ = self._req("POST", "/api/growth", {"action": "focus", "product": "acme", "on": True}, email="olive@example.com")
        self.assertEqual(code, 200)

        # Off for the only product: GET and POST return 404
        packs.off("growth", "acme")
        self.assertEqual(self._req("GET", "/api/growth"), (404, {"error": "the growth pack is off for every product", "packOff": "growth"}))
        self.assertEqual(self._req("POST", "/api/growth", {"action": "focus", "product": "acme", "on": False})[0], 404)

        # Back on: routes work again
        packs.on("growth", "acme")
        self.assertEqual(self._req("GET", "/api/growth")[0], 200)
        self.assertEqual(self._req("POST", "/api/growth", {"action": "focus", "product": "acme", "on": False})[0], 200)

    def test_gtm_off_by_default_returns_404_and_works_when_on(self):
        # Off by default for every product: GET and POST return 404
        self.assertFalse(packs.enabled("gtm"))
        self.assertEqual(self._req("GET", "/api/gtm")[0], 404)
        self.assertEqual(self._req("GET", "/api/gtm", email="olive@example.com")[0], 404)
        self.assertEqual(self._req("POST", "/api/gtm", {"action": "customer.log", "product": "acme"})[0], 404)
        self.assertEqual(self._req("POST", "/api/gtm", {"action": "customer.log", "product": "acme"}, email="olive@example.com")[0], 404)

        # On for acme: GET 200, POST owner-only (403 for PM, 200 for owner)
        packs.on("gtm", "acme")
        self.assertEqual(self._req("GET", "/api/gtm", email="pat@example.com")[0], 200)
        code, body = self._req("POST", "/api/gtm", {"action": "customer.log", "product": "acme"}, email="pat@example.com")
        self.assertEqual((code, body.get("refused")), (403, "role"))
        code, _ = self._req("POST", "/api/gtm", {"action": "customer.log", "product": "acme"}, email="olive@example.com")
        self.assertEqual(code, 200)

        # Off again: back to 404
        packs.off("gtm", "acme")
        self.assertEqual(self._req("GET", "/api/gtm")[0], 404)
        self.assertEqual(self._req("POST", "/api/gtm", {"action": "customer.log", "product": "acme"})[0], 404)


if __name__ == "__main__":
    unittest.main()
