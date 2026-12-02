"""The Review routing page's data (build.review_routing_data) and its endpoint (/api/review-routing)."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import build, config, review, serve, sources, store
from factory.store import FactoryError
from tests.test_review_routing import _linked, _pr

PRODUCTS = {"acme": {"name": "Acme", "repos": ["acme/app"]}}


def fake_gh(prs=None, down=False):
    """gh_json stand-in: `pr list` answers prs (number -> PR fixture), every other call a quiet PR."""
    prs = prs if prs is not None else {7: _pr(7, "Seven", labels=["risk:low"], files=["docs/a.md"]),
                                       9: _pr(9, "Nine", files=["payouts/a.py"])}

    def call(*args):
        if down:
            raise FactoryError("gh pr list failed: GitHub unreachable")
        if args[:2] == ("pr", "list"):
            return [{"number": n, "title": p["title"], "headRefOid": p["headRefOid"], "isDraft": False,
                     "updatedAt": p.get("updatedAt", "t0"),
                     "url": f"https://github.com/acme/app/pull/{n}"} for n, p in prs.items()]
        if args[:2] == ("pr", "view"):
            return dict(prs[int(args[2])])
        if args[0] == "api" and "graphql" in args:
            return _linked()
        if args[0] == "api":  # REST file list, one page
            n = int(args[1].split("/pulls/")[1].split("/")[0])
            return [{"filename": f["path"]} for f in prs[n]["files"]] if args[1].endswith("page=1") else []
        raise AssertionError(args)

    return call


class RoutingBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(lambda: (self.tmp.cleanup(), os.environ.pop("FACTORY_HOME", None)))


class BuildDataTest(RoutingBase):
    def data(self, gh):
        warnings = []
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            return build.review_routing_data(PRODUCTS, warnings), warnings

    def test_rows_carry_the_plan_and_the_table(self):
        d, warnings = self.data(fake_gh())
        self.assertIsNone(d["error"])
        self.assertEqual(d["tiers"], list(review.TIERS))
        self.assertEqual(d["table"]["money"]["rounds"], 3)
        rows = {p["number"]: p for p in d["prs"]}
        self.assertEqual((rows[7]["risk"], rows[7]["tier"], rows[7]["locked"]), ("low", "low", False))
        self.assertEqual((rows[9]["tier"], rows[9]["locked"]), ("money", True))
        self.assertEqual(rows[9]["repo"], "acme/app")
        self.assertEqual([l["lens"] for l in rows[9]["lenses"]], list(review.PLAN_LENSES))
        self.assertFalse(rows[7]["secForced"])
        self.assertEqual(warnings, [])

    def test_an_auth_path_forces_the_security_lens_and_says_so(self):
        gh = fake_gh({3: _pr(3, "Auth", labels=["risk:low"], files=["src/auth/x.ts"])})
        d, _ = self.data(gh)
        self.assertTrue(d["prs"][0]["secForced"])

    def test_gh_down_is_an_error_on_the_page_not_a_failed_build(self):
        d, warnings = self.data(fake_gh(down=True))
        self.assertIn("GitHub unreachable", d["error"])
        self.assertEqual(d["prs"], [])
        self.assertIsNotNone(d["table"])
        self.assertTrue(any("review routing: acme/app" in w for w in warnings))

    def test_one_repo_down_keeps_the_others(self):
        products = {"a": {"repos": ["acme/app"]}, "b": {"repos": ["acme/web"]}}
        ok = fake_gh()

        def gh(*args):
            if "acme/web" in args:
                raise FactoryError("gh pr list failed: not found")
            return ok(*args)

        with mock.patch.object(sources, "gh_json", side_effect=gh):
            d = build.review_routing_data(products, [])
        self.assertIsNone(d["error"])
        self.assertEqual(list(d["repoErrors"]), ["acme/web"])
        self.assertEqual(len(d["prs"]), 2)

    def test_at_most_thirty_prs_are_planned(self):
        prs = {n: _pr(n, f"PR {n}", labels=["risk:low"], files=["docs/a.md"]) for n in range(1, 36)}
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh(prs)), \
                mock.patch.object(review, "plan", wraps=review.plan) as plan:
            d = build.review_routing_data(PRODUCTS, [])
        self.assertEqual(len(d["prs"]), 30)
        self.assertEqual(d["more"], 5)
        self.assertEqual(plan.call_count, 30)

    def test_a_damaged_table_is_an_error_and_not_a_crash(self):
        config.set_value("review.routing", '"nope"', as_json=True)
        d, warnings = self.data(fake_gh())
        self.assertIn("review.routing", d["error"])
        self.assertIsNone(d["table"])

    def test_public_view_leaves_it_out(self):
        data = {"products": {}, "reviewRouting": {"prs": [{"title": "secret"}]}, "warnings": []}
        self.assertNotIn("reviewRouting", build.public_view(data))


class Counting:
    """fake_gh that counts the calls it answers."""

    def __init__(self, gh):
        self.gh, self.calls = gh, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.gh(*args)

    def reset(self):
        n, self.calls = len(self.calls), []
        return n


class CacheTest(RoutingBase):
    def build(self, gh, prs=PRODUCTS):
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            return build.review_routing_data(prs, [])

    def prs_gh(self, count=3):
        prs = {n: _pr(n, f"PR {n}", labels=["risk:low"], files=["docs/a.md"]) for n in range(1, count + 1)}
        return Counting(fake_gh(prs))

    def test_a_warm_build_is_one_gh_call_per_repo(self):
        gh = self.prs_gh()
        cold = self.build(gh)
        n_cold = gh.reset()
        warm = self.build(gh)
        n_warm = gh.reset()
        self.assertEqual(n_warm, 1)  # the one `gh pr list`
        self.assertGreaterEqual(n_cold, 1 + 3 * 3)  # list + view, files, linked issues per PR
        self.assertEqual(cold["prs"], warm["prs"])
        self.assertTrue(os.path.exists(store.path(build.ROUTING_CACHE)))

    def test_a_new_updated_at_refetches_only_that_pr(self):
        prs = {n: _pr(n, f"PR {n}", labels=["risk:low"], files=["docs/a.md"]) for n in (1, 2, 3)}
        gh = Counting(fake_gh(prs))
        self.build(gh)
        cold = gh.reset()
        prs[2]["updatedAt"] = "t1"
        self.build(gh)
        one_pr = gh.reset()
        self.assertEqual(one_pr, 1 + (cold - 1) // 3)  # the list, then PR 2's reads only

    def test_a_table_or_override_edit_needs_no_gh(self):
        gh = self.prs_gh()
        self.build(gh)
        gh.reset()
        review.routing_set("low", rounds=2)
        review.override("acme/app#1", tier="high", why="cookies")
        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("gh must not run")):
            plans = build.cached_plans()
            one = build.plan_for("acme/app", 1)
            upper = build.plan_for("Acme/App", 1)  # another casing replays the cached calls, not a gh miss
        self.assertEqual(plans["acme/app#2"]["rounds"], 2)
        self.assertEqual((upper["tier"], upper.get("ghError")), ("high", None))
        self.assertEqual((plans["acme/app#1"]["tier"], plans["acme/app#1"]["overridden"]), ("high", True))
        self.assertEqual(one["tier"], "high")

    def test_a_gh_failure_on_one_pr_keeps_its_last_good_plan_marked_stale(self):
        gh = self.prs_gh(2)
        first = self.build(gh)
        listed = gh.gh

        def flaky(*args):
            if args[:2] == ("pr", "list"):
                return [dict(r, updatedAt="changed") for r in listed(*args)]
            raise FactoryError("gh: HTTP 502")

        d = self.build(flaky)
        self.assertEqual([p["tier"] for p in d["prs"]], [p["tier"] for p in first["prs"]])
        self.assertTrue(all(p["stale"] and not p["locked"] and p["ghError"] is None for p in d["prs"]))
        again = self.build(lambda *a: [dict(r, updatedAt="changed") for r in listed(*a)] if a[:2] == ("pr", "list") else listed(*a))
        # gh is back: refetched and no longer stale
        self.assertFalse(any(p["stale"] for p in again["prs"]))

    def test_a_gh_failure_with_no_cache_still_locks_the_pr(self):
        listed = fake_gh()

        def flaky(*args):
            if args[:2] == ("pr", "list"):
                return listed(*args)
            raise FactoryError("gh: HTTP 502")

        d = self.build(flaky)
        self.assertTrue(all(p["locked"] and p["ghError"] for p in d["prs"]))
        self.assertFalse(os.path.exists(store.path(build.ROUTING_CACHE)))  # nothing good to keep

    def test_closed_prs_leave_the_cache(self):
        self.build(self.prs_gh(3))
        self.build(self.prs_gh(1))
        self.assertEqual(list(store.read(build.ROUTING_CACHE, {})), ["acme/app#1"])

    def test_the_file_list_is_cached_without_patches(self):
        self.build(self.prs_gh(1))
        calls = store.read(build.ROUTING_CACHE, {})["acme/app#1"]["calls"]
        files = next(v for k, v in calls.items() if "/files" in k)
        self.assertTrue(all(set(f) <= {"filename", "previous_filename"} for f in files))

    def _make_entry(self, repo, pr_fixture, at, stale=False):
        gh = fake_gh({pr_fixture["number"]: pr_fixture})
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            _, calls = build._fetch_plan(repo, pr_fixture["number"])
        return {"key": [pr_fixture["headRefOid"], "t0"], "at": at, "calls": calls, "stale": stale}

    def test_plan_for_two_cached_spellings_picks_newest_non_stale_and_stricter_on_tie(self):
        now = time.time()
        low = _pr(1, "Low", labels=["risk:low"], files=["docs/a.md"])
        high = _pr(1, "High", labels=["risk:high"], files=["src/a.py"])
        money = _pr(1, "Money", files=["payouts/pay.py"])
        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("gh must not run")):
            # newer non-stale beats older non-stale
            store.write(build.ROUTING_CACHE, {
                "Acme/App#1": self._make_entry("Acme/App", low, now - 200),
                "acme/app#1": self._make_entry("acme/app", money, now - 60),
            })
            self.assertEqual(build.plan_for("acme/app", 1)["tier"], "money")
            # non-stale beats newer stale
            store.write(build.ROUTING_CACHE, {
                "Acme/App#1": self._make_entry("Acme/App", low, now - 10, stale=True),
                "acme/app#1": self._make_entry("acme/app", high, now - 60, stale=False),
            })
            self.assertEqual(build.plan_for("Acme/App", 1)["tier"], "high")
            # tie on freshness -> stricter tier wins even against exact casing
            store.write(build.ROUTING_CACHE, {
                "acme/app#1": self._make_entry("acme/app", low, now - 60),
                "Acme/App#1": self._make_entry("Acme/App", money, now - 60),
            })
            got = build.plan_for("acme/app", 1)
            self.assertEqual((got["tier"], got["locked"], got["stale"]), ("money", True, False))

    def test_plan_for_refreshes_stale_and_expired_and_fails_towards_money(self):
        now = time.time()
        low = _pr(1, "Low", labels=["risk:low"], files=["docs/a.md"], sha="1" * 40)
        money = _pr(1, "Money", files=["payouts/pay.py"], sha="1" * 40)
        # stale entry refreshes from live gh
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - 60, stale=True)})
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh({1: money})):
            got = build.plan_for("acme/app", 1)
        self.assertEqual((got["tier"], got["locked"], got["stale"]), ("money", True, False))
        # expired entry refreshes from live gh
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - build.ROUTING_TTL - 10)})
        with mock.patch.object(sources, "gh_json", side_effect=fake_gh({1: money})):
            got = build.plan_for("acme/app", 1)
        self.assertEqual((got["tier"], got["locked"], got["stale"]), ("money", True, False))

        def fail_files_with_sha(sha):
            def call(*args):
                if args[:2] == ("pr", "view"):
                    return dict(_pr(1, "PR", sha=sha), changedFiles=1)
                raise FactoryError("gh: HTTP 502")
            return call

        # live read fails: reuse cached plan when within TTL and current head SHA matches
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - 60, stale=True)})
        with mock.patch.object(sources, "gh_json", side_effect=fail_files_with_sha("1" * 40)):
            got = build.plan_for("acme/app", 1)
        self.assertEqual((got["tier"], got["locked"], got["stale"], got["ghError"]), ("low", False, True, None))

        # live read fails and head SHA changed -> strictest plan
        with mock.patch.object(sources, "gh_json", side_effect=fail_files_with_sha("2" * 40)):
            got = build.plan_for("acme/app", 1)
        self.assertTrue(got["tier"] == "money" and got["locked"] and got["ghError"])

        # live read fails and pr view itself unreachable (head SHA unknown) -> strictest plan
        with mock.patch.object(sources, "gh_json", side_effect=FactoryError("gh: HTTP 502")):
            got = build.plan_for("acme/app", 1)
        self.assertTrue(got["tier"] == "money" and got["locked"] and got["ghError"])

        # live read fails and cached entry is older than TTL even with matching SHA -> strictest plan
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - build.ROUTING_TTL - 10)})
        with mock.patch.object(sources, "gh_json", side_effect=fail_files_with_sha("1" * 40)):
            got = build.plan_for("acme/app", 1)
        self.assertTrue(got["tier"] == "money" and got["locked"] and got["ghError"])

    def test_routing_plan_refreshes_stale_and_locks_expired_or_new_sha_on_gh_failure(self):
        gh = self.prs_gh(1)
        self.build(gh)
        now = time.time()
        cache = store.read(build.ROUTING_CACHE, {})
        cache["acme/app#1"]["stale"] = True
        store.write(build.ROUTING_CACHE, cache)
        # stale entry refreshes on next build even when key matches
        refreshed = self.build(fake_gh({1: _pr(1, "PR 1", files=["payouts/pay.py"], sha=cache["acme/app#1"]["key"][0])}))
        self.assertEqual((refreshed["prs"][0]["tier"], refreshed["prs"][0]["stale"]), ("money", False))

        def fail_pr_view(sha):
            def call(*args):
                if args[:2] == ("pr", "list"):
                    return [{"number": 1, "title": "PR 1", "headRefOid": sha, "isDraft": False,
                             "updatedAt": "t_changed", "url": "https://github.com/acme/app/pull/1"}]
                raise FactoryError("gh: HTTP 502")
            return call

        # expired cache + gh failure -> strictest plan, dropped from cache
        low = _pr(1, "PR 1", labels=["risk:low"], files=["docs/a.md"], sha="1" * 40)
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - build.ROUTING_TTL - 10)})
        d_exp = self.build(fail_pr_view("1" * 40))
        self.assertTrue(d_exp["prs"][0]["tier"] == "money" and d_exp["prs"][0]["locked"] and d_exp["prs"][0]["ghError"])

        # new head SHA + gh failure -> strictest plan, dropped from cache
        store.write(build.ROUTING_CACHE, {"acme/app#1": self._make_entry("acme/app", low, now - 60)})
        d_sha = self.build(fail_pr_view("2" * 40))
        self.assertTrue(d_sha["prs"][0]["tier"] == "money" and d_sha["prs"][0]["locked"] and d_sha["prs"][0]["ghError"])

    def test_corrupt_or_non_object_cache_behaves_like_empty_in_every_reader(self):
        for payload in ("{not json", '["not", "a", "dict"]', '{"acme/app#1": "bad", "acme/app#2": {"calls": "bad"}}'):
            store.write_text(build.ROUTING_CACHE, payload)
            self.assertEqual(build.cached_plans(), {})
            with mock.patch.object(sources, "gh_json", side_effect=fake_gh()):
                p = build.plan_for("acme/app", 7)
                d = build.review_routing_data(PRODUCTS, [])
            self.assertEqual(p["tier"], "low")
            self.assertIsNone(d["error"])
            self.assertEqual(len(d["prs"]), 2)


class EndpointTest(RoutingBase):
    def setUp(self):
        super().setUp()
        store.write("products.json", PRODUCTS)
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def req(self, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json", **(headers or {})} if data is not None else {}
        r = urllib.request.Request(f"{self.base}/api/review-routing?k={self.key}", data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_get_gives_the_table_and_the_overrides(self):
        status, b = self.req()
        self.assertEqual(status, 200)
        self.assertEqual(set(b["table"]), set(review.TIERS))
        self.assertEqual(b["overrides"], {})

    def test_set_edits_one_tier(self):
        status, b = self.req({"action": "set", "tier": "low", "lenses": ["simplify", "spec"], "rounds": 2,
                              "models": {"spec": "haiku"}})
        self.assertEqual(status, 200)
        low = b["table"]["low"]
        self.assertEqual((low["rounds"], low["lenses"]["spec"]["model"]), (2, "haiku"))
        self.assertEqual([l for l, c in low["lenses"].items() if c["on"]], ["simplify", "spec"])
        self.assertEqual(review.routing_table()["low"]["rounds"], 2)  # saved in config
        self.assertEqual(review.routing_table()["medium"]["rounds"], 3)

    def test_set_returns_recomputed_plans_from_the_cache_with_no_gh(self):
        gh = Counting(fake_gh())
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            build.review_routing_data(PRODUCTS, [])
            gh.reset()
            status, b = self.req({"action": "set", "tier": "low", "rounds": 2, "models": {"spec": "haiku"}})
            self.assertEqual(status, 200)
            self.assertEqual(gh.calls, [])
            self.assertEqual(b["plans"]["acme/app#7"]["rounds"], 2)
            self.assertIn({"lens": "spec", "model": "haiku"}, b["plans"]["acme/app#7"]["lenses"])
            self.assertEqual(self.req()[1]["plans"], b["plans"])
            self.assertEqual(gh.calls, [])

    def test_the_money_lock_is_refused_by_the_server(self):
        for body in ({"rounds": 1}, {"lenses": ["simplify"]}, {"rounds": 1, "lenses": list(review.PLAN_LENSES)}):
            status, b = self.req({"action": "set", "tier": "money", **body})
            self.assertEqual(status, 400, body)
            self.assertIn("locked", b["error"])
        self.assertEqual(review.routing_table()["money"]["rounds"], 3)
        status, _ = self.req({"action": "set", "tier": "money", "rounds": 4, "models": {"money": "sonnet"}})
        self.assertEqual(status, 200)  # a model and more rounds stay editable

    def test_bad_input_is_a_400(self):
        for body in ({"action": "set", "tier": "low", "lenses": ["nope"]}, {"action": "set", "tier": "low", "lenses": "spec"},
                     {"action": "set", "tier": "low", "lenses": []}, {"action": "set", "tier": "low", "models": {"spec": "banana"}},
                     {"action": "set", "tier": "low", "models": {"spec": 3}}, {"action": "set", "tier": "low", "rounds": 9},
                     {"action": "set", "tier": "nope", "rounds": 2}, {"action": "set", "tier": "low"},
                     {"action": "override", "tier": "low", "why": "x"}, {"action": "override", "target": "acme/app#1", "tier": "high"},
                     {"action": "override", "target": "no-repo", "tier": "high", "why": "x"}, {"action": "nope"}, {}):
            status, b = self.req(body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", b)
        self.assertEqual(self.req([1])[0], 400)
        long_repo = "a/" + "b" * 139
        for body in ({"action": "set", "tier": "low", "models": {"spec": "evil=haiku"}},
                     {"action": "set", "tier": "low", "models": {"spec": "haiku evil"}},
                     {"action": "set", "tier": "low", "models": {"nope": "haiku"}},
                     {"action": "set", "tier": "low", "rounds": True}, {"action": "set", "tier": "low", "rounds": 1.5},
                     {"action": "set", "tier": "low", "lenses": [1]}, {"action": "set", "tier": "low", "models": []},
                     {"action": "override", "target": "evil/other#1", "tier": "high", "why": "x"},
                     {"action": "reset", "target": "evil/other#1"},
                     {"action": "override", "target": f"{long_repo}#1", "tier": "high", "why": "x"}):
            status, b = self.req(body)
            self.assertEqual(status, 400, body)
        self.assertEqual(review.routing_table()["low"]["lenses"]["spec"]["model"], "opus")
        self.assertEqual(config.get("review.overrides"), None)
        self.assertEqual(review.routing_table()["low"]["rounds"], 3)

    def test_override_and_reset_a_pr(self):
        gh = fake_gh({7: _pr(7, "Seven", labels=["risk:low"], files=["docs/a.md"])})
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            status, b = self.req({"action": "override", "target": "acme/app#7", "tier": "high", "why": "touches cookies"})
            self.assertEqual(status, 200)
            self.assertEqual((b["repo"], b["number"], b["tier"], b["overridden"]), ("acme/app", 7, "high", True))
            self.assertEqual(b["override"]["why"], "touches cookies")
            self.assertEqual(self.req()[1]["overrides"]["acme/app#7"]["tier"], "high")
            status, b = self.req({"action": "reset", "target": "acme/app#7"})
            self.assertEqual((status, b["tier"], b["overridden"], b["override"]), (200, "low", False, None))
            self.assertEqual(self.req()[1]["overrides"], {})

    def test_an_override_cannot_lower_a_lock(self):
        gh = fake_gh({9: _pr(9, "Nine", files=["payouts/a.py"])})
        with mock.patch.object(sources, "gh_json", side_effect=gh):
            status, b = self.req({"action": "override", "target": "acme/app#9", "tier": "low", "why": "try"})
        self.assertEqual((status, b["tier"], b["blocked"], b["locked"]), (200, "money", True, True))

    def test_writes_need_a_same_origin_json_post(self):
        r = urllib.request.Request(f"{self.base}/api/review-routing?k={self.key}", data=b"{}",
                                   headers={"Content-Type": "text/plain"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r, timeout=5)
        self.assertEqual(e.exception.code, 415)
        self.assertEqual(self.req({"action": "set", "tier": "low", "rounds": 2}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(review.routing_table()["low"]["rounds"], 3)


if __name__ == "__main__":
    unittest.main()
