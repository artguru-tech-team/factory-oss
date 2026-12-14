"""The doctor checks the dashboard shows (factory/doctor.py): cached, run on request, never per page load."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, build, config, doctor, serve, store
from tests.test_ask import Base

CHECKS = [("state", True, "/x/.key"), ("products", False, "no products: factory product set acme"),
          ("gh", False, "gh failed"), ("relay", True, "not configured (0 queued)"), ("office", True, "not installed")]


class CacheTest(Base):
    def test_nothing_has_run_until_asked(self):
        with mock.patch.object(doctor, "checks", return_value=CHECKS) as run:
            self.assertEqual(doctor.data(), {"at": None, "checks": [], "running": False})
            run.assert_not_called()

    def test_a_run_is_saved_and_read_back_without_running_again(self):
        with mock.patch.object(doctor, "checks", return_value=CHECKS) as run:
            first = doctor.run()
            for _ in range(3):  # page loads
                self.assertEqual(doctor.data(), first)
            run.assert_called_once()
            self.assertIsNotNone(first["at"])
            doctor.run()  # Refresh
            self.assertEqual(run.call_count, 2)
        # a restart reads the same file
        self.assertEqual(store.read(doctor.REL, None)["checks"], first["checks"])

    def test_each_check_is_ok_off_or_failing_with_how_to_fix_it(self):
        with mock.patch.object(doctor, "checks", return_value=CHECKS):
            rows = {r["check"]: r for r in doctor.run()["checks"]}
        self.assertEqual({k: r["state"] for k, r in rows.items()},
                         {"state": "ok", "products": "fail", "gh": "fail", "relay": "off", "office": "off"})
        self.assertIn("gh auth login", rows["gh"]["fix"])
        self.assertIn("relay set", rows["relay"]["fix"])  # optional and not set up: how to set it up
        self.assertEqual((rows["state"]["fix"], rows["office"]["fix"]), ("", ""))  # passes, or nothing to say
        self.assertEqual(rows["products"]["fix"], "")  # its own message already has the command

    def test_a_check_that_raises_is_reported_not_lost(self):
        with mock.patch.object(doctor, "checks", side_effect=RuntimeError("disk")):
            got = doctor.run()
        self.assertEqual([(c["check"], c["state"], c["detail"]) for c in got["checks"]],
                         [("doctor", "fail", "RuntimeError: disk")])

    def test_one_check_that_raises_fails_alone(self):
        from factory import sources
        with mock.patch.object(store, "key", side_effect=OSError("disk")):
            got = dict((n, (ok, d)) for n, ok, d in sources.doctor_checks())
        self.assertEqual(got["state"], (False, "OSError: disk"))
        self.assertIn("relay", got)
        self.assertIn("products", got)

    def test_a_broken_saved_run_reads_as_never_run(self):
        for bad in ([1, 2], {"at": "x"}, {"at": "x", "checks": "no"}, "text"):
            store.write(doctor.REL, bad)
            self.assertEqual(doctor.data(), {"at": None, "checks": [], "running": False}, bad)
        store.write(doctor.REL, {"at": "2026-12-14T00:00:00Z", "checks": [{"check": "gh"}, 3], "extra": 1})
        self.assertEqual(doctor.data(), {"at": "2026-12-14T00:00:00Z", "checks": [{"check": "gh"}], "running": False})

    def test_a_run_under_way_is_not_started_twice(self):
        started, release, results = threading.Event(), threading.Event(), []

        def slow():
            started.set()
            release.wait(5)
            return CHECKS
        with mock.patch.object(doctor, "checks", side_effect=slow) as run:
            first = threading.Thread(target=lambda: results.append(doctor.run()))
            first.start()
            self.assertTrue(started.wait(5))
            during = doctor.run()  # a second click while the first runs
            self.assertEqual((during["running"], during["checks"]), (True, []))
            release.set()
            first.join(5)
            run.assert_called_once()
        self.assertEqual((results[0]["running"], len(results[0]["checks"])), (False, len(CHECKS)))

    def test_the_cli_runs_the_same_checks(self):
        from types import SimpleNamespace
        from factory import cli
        ok = [c for c in CHECKS if c[1]]
        with mock.patch.object(doctor, "checks", return_value=ok):
            res, text = cli.doctor(SimpleNamespace(json=False))
        self.assertEqual([r["check"] for r in res], [c[0] for c in ok])
        with mock.patch.object(doctor, "checks", return_value=CHECKS), self.assertRaises(store.FactoryError) as e:
            cli.doctor(SimpleNamespace(json=False))
        self.assertIn("FAIL products", str(e.exception))


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.key = store.key()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def req(self, method, headers=None):
        r = urllib.request.Request(f"{self.base}/api/doctor?k={self.key}", method=method,
                                   data=b"{}" if method == "POST" else None,
                                   headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_get_reads_the_cache_and_post_runs_the_checks(self):
        with mock.patch.object(doctor, "checks", return_value=CHECKS) as run:
            for _ in range(3):
                status, got = self.req("GET")
                self.assertEqual((status, got["at"], got["checks"]), (200, None, []))
            run.assert_not_called()  # page loads never run them
            status, ran = self.req("POST")
            self.assertEqual((status, len(ran["checks"])), (200, len(CHECKS)))
            self.assertEqual(self.req("GET")[1], ran)
            run.assert_called_once()

    def test_only_the_owner_reads_or_runs_it(self):
        config.set_value("team.people", json.dumps({
            "olive": {"email": "olive@example.com", "role": "owner"},
            "pat": {"email": "pat@example.com", "projects": {"widgets": "pm"}}}), as_json=True)
        with mock.patch.object(doctor, "checks", return_value=CHECKS) as run, \
                mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="pat@example.com"):
            for method in ("GET", "POST"):
                status, got = self.req(method, {"Cf-Ray": "x"})
                self.assertEqual((status, got.get("refused")), (403, "role"), method)
            run.assert_not_called()


class NewInstanceTest(Base):
    def test_a_home_with_no_product_still_builds_its_page(self):
        store.write("products.json", {})
        data = build.collect()
        self.assertEqual((data["products"], data["projects"]), ({}, []))


if __name__ == "__main__":
    unittest.main()
