import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import assign, autopilot, board, budget, build, cli, config, digest, feature, fixlane, levels, pm, quota, relay, roadmap, runner, serve, store, supervisor, t3, tokens, uptime
from tests import datasource_env

# Mid-month of the real current month: code paths the tests call without now= (the CLI, serve)
# read the real clock, so fixed dates here stop matching them once the month changes.
_TODAY = datetime.now(timezone.utc)
NOW = datetime(_TODAY.year, _TODAY.month, 15, 12, 0, tzinfo=timezone.utc)
MONTH = f"{NOW:%Y-%m}"
NEXT_MONTH = (NOW.replace(day=28) + timedelta(days=4)).replace(day=10)
DUE = (NOW + timedelta(days=30)).date().isoformat()


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    data = json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None
    return code, data, err.getvalue()


def run_cli_text(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def seed_t3_db(db_path):
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p-acme", "/w/acme", None))
    con.execute("insert into projection_projects values (?,?,?)", ("p-beta", "/w/beta", None))
    for tid, pid, title in (("t-acme", "p-acme", "Build acme-one"), ("t-beta", "p-beta", "Build beta-one")):
        updated = store.iso(NOW - timedelta(hours=1))
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    (tid, pid, title, updated, updated, None, None, json.dumps({"model": "claude-opus-4-6"})))
        con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                    (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": tid}})))
        con.execute("insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
                    (tid, "claude-opus-4-6", "claudeAgent", updated))
    con.commit()
    con.close()


def write_usage_cache(cache_path, entries):
    """entries: list of (session_id, dt, inp_tokens, out_tokens) using claude-opus-4-6 ($5/1M in, $25/1M out)."""
    sessions = []
    rows = []
    for i, (sid, dt, inp, out) in enumerate(entries):
        if sid not in sessions:
            sessions.append(sid)
        sidx = sessions.index(sid)
        # v17: [ms, model, session, in, cache read, cache write, out, reasoning, key, cost, speed, rate model, turn id, 1h cache write]
        rows.append([int(dt.timestamp() * 1000), 0, sidx, inp, 0, 0, out, 0, f"m{i}", None, 0, None, None, 0])
    entry = {"s": 100, "m": 1.5, "p": "claude", "r": rows, "t": [], "mr": 0, "o": 100, "gl": 64, "gh": 1, "cs": None}
    data = {
        "version": 17,
        "scannedAt": store.iso(NOW),
        "sources": {},
        "coveredSince": {},
        "sessions": sessions,
        "models": ["claude-opus-4-6"],
        "files": {"/x/a.jsonl": entry},
    }
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    # a fresh cache (no stale-cache warning) whose mtime differs on every rewrite (the saved events key on it)
    write_usage_cache.n = getattr(write_usage_cache, "n", 0) + 1
    t = NOW.timestamp() + write_usage_cache.n
    os.utime(cache_path, (t, t))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        self.env_patch = datasource_env(self.tmp.name, FACTORY_T3_DB=self.db_path)
        self.saved_env = {k: os.environ.get(k) for k in ("FACTORY_HOME", *self.env_patch)}
        os.environ["FACTORY_HOME"] = self.tmp.name
        os.environ.update(self.env_patch)
        self.addCleanup(self._restore_env)
        pm._pr_state_cache.clear()
        self.addCleanup(pm._pr_state_cache.clear)

        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/web"], "run_labels": []},
            "beta": {"name": "Beta", "workspaces": ["/w/beta"], "repos": ["beta/app"], "run_labels": []},
        })
        store.save_project({
            "id": "acme-one", "product": "acme", "kind": "build", "name": "Acme One",
            "feat": "R1", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "P1", "merged": 1, "inPR": 0, "blocked": 0, "total": 4, "start": f"{MONTH}-01", "due": DUE}],
            "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "beta-one", "product": "beta", "kind": "build", "name": "Beta One",
            "feat": "R2", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "P1", "merged": 1, "inPR": 0, "blocked": 0, "total": 4, "start": f"{MONTH}-01", "due": DUE}],
            "scopes": [], "added": 0, "history": {},
        })
        seed_t3_db(self.db_path)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [])

    def _restore_env(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_cli_budget_set_and_list(self):
        code, data, err = run_cli("budget", "set", "acme", "--monthly", "200")
        self.assertEqual(code, 0, err)
        self.assertEqual(data, {"product": "acme", "monthlyUsd": 200.0})
        self.assertEqual(config.get("budget.acme.monthly"), 200.0)

        code, text, err = run_cli_text("budget", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("acme", text)
        self.assertIn("$200.00", text)
        self.assertIn("no limit", text)  # beta has no budget

        code, rows, err = run_cli("budget", "list")
        self.assertEqual(code, 0, err)
        by_prod = {r["product"]: r for r in rows}
        self.assertEqual(by_prod["acme"]["monthlyUsd"], 200.0)
        self.assertEqual(by_prod["acme"]["status"], "ok")
        self.assertIsNone(by_prod["beta"]["monthlyUsd"])
        self.assertEqual(by_prod["beta"]["status"], "unbounded")

        # The CLI lowers a cap but cannot raise or clear it
        code, lowered, err = run_cli("budget", "set", "acme", "--monthly", "150")
        self.assertEqual(code, 0, err)
        self.assertEqual(lowered["monthlyUsd"], 150.0)
        for monthly in ("151", "0"):
            code, _, err = run_cli("budget", "set", "acme", "--monthly", monthly)
            self.assertNotEqual(code, 0)
            self.assertIn("only the owner can raise or remove a product budget", err)
            self.assertIn("Change control on Factory > Spend & quota > Spend", err)
        self.assertEqual(budget.get_monthly("acme"), 150.0)

        # Validation errors
        for bad in (["budget", "set", "nope", "--monthly", "100"],
                    ["budget", "set", "acme", "--monthly", "-10"]):
            code, _, err = run_cli(*bad)
            self.assertNotEqual(code, 0)
            self.assertIn("error:", err)

    def _refused(self, *argv, why="only the owner can raise or remove a product budget"):
        before = config.load()
        code, _, err = run_cli(*argv)
        self.assertNotEqual(code, 0, argv)
        self.assertIn(why, err, argv)
        self.assertEqual(config.load(), before, argv)

    def test_config_cannot_loosen_a_product_cap(self):
        code, _, err = run_cli("config", "set", "budget.acme.monthly", "100", "--as-json")  # first cap
        self.assertEqual(code, 0, err)
        code, _, err = run_cli("config", "set", "budget.acme.monthly", "90", "--as-json")  # lower
        self.assertEqual(code, 0, err)
        for val in ("91", "0", "-5", "null", '"abc"', "true", "NaN", "{}"):
            self._refused("config", "set", "budget.acme.monthly", val, "--as-json")
        self._refused("config", "set", "budget.acme.monthly", "50")  # without --as-json it is text, so no cap
        for key in ("budget", "budget.acme"):  # a group is never replaced by one value
            self._refused("config", "set", key, "null", "--as-json", why="is a group of keys")
        for key, val in (("budget.acme", "{}"), ("budget.acme", '{"monthly": 500}'),
                         ("budget", "{}"), ("budget", '{"acme": {"monthly": 500}}'),
                         ("budget", '{"ACME": {"monthly": 90}}')):
            self._refused("config", "set", key, val, "--as-json")
        self._refused("config", "undo")  # back to the higher 100
        self.assertEqual(budget.get_monthly("acme"), 90.0)

    def test_config_removal_of_a_product_cap_is_refused(self):
        self.assertEqual(run_cli("budget", "set", "acme", "--monthly", "90")[0], 0)
        self._refused("config", "undo")  # undoing the first cap removes it
        for key, val in (("budget.acme.monthly", None), ("budget.acme", {}), ("budget", {})):
            with self.assertRaisesRegex(store.FactoryError, "only the owner"):
                config.update(key, lambda _: val)
        self.assertEqual(budget.get_monthly("acme"), 90.0)

    def test_another_case_never_touches_the_cap(self):
        budget.set_monthly("acme", 90.0)
        code, _, err = run_cli("budget", "set", "ACME", "--monthly", "500")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown product", err)
        self.assertEqual(run_cli("config", "set", "budget.ACME.monthly", "500", "--as-json")[0], 0)  # a separate key
        self.assertEqual(budget.get_monthly("acme"), 90.0)

    def test_removed_product_keeps_its_cap(self):
        budget.set_monthly("acme", 90.0)
        store.write("products.json", {"beta": {"name": "Beta"}})
        self._refused("budget", "set", "acme", "--monthly", "500")
        self._refused("budget", "set", "acme", "--monthly", "0")
        self._refused("config", "set", "budget.acme.monthly", "500", "--as-json")
        self.assertIsNone(budget.set_monthly("acme", 0, by="owner"))

    def test_a_number_too_large_for_a_float_is_no_cap_and_breaks_nothing(self):
        huge = "1" + "0" * 400
        budget.set_monthly("acme", 90.0)
        run_cli("config", "set", "budget.accounts.acct_1", "10", "--as-json")
        self._refused("config", "set", "budget.acme.monthly", huge, "--as-json")
        self._refused("config", "set", "budget.accounts.acct_1", huge, "--as-json", why="remove an account budget")
        for key in ("budget.accounts.zzz", "budget.beta.monthly"):  # a new key: it reads as no cap
            run_cli("config", "set", key, huge, "--as-json")
        self.assertEqual(budget.configured_account_budgets(), {"acct_1": 10.0})
        self.assertEqual(budget.configured_budgets(), {"acme": 90.0})
        for argv in (("acme",), ("beta",), ("--account", "acct_1")):
            code, _, err = run_cli("budget", "set", *argv, "--monthly", "5")
            self.assertEqual(code, 0, err)
        with self.assertRaisesRegex(store.FactoryError, "finite USD"):
            budget.set_monthly("acme", int(huge), by="owner")

    def test_a_malformed_account_list_stops_only_its_own_writes(self):
        store.write("config.json", {"budget": {"accounts": "x", "acme": {"monthly": 90}}})
        self.assertEqual(run_cli("budget", "set", "acme", "--monthly", "50")[0], 0)
        self._refused("budget", "set", "acme", "--monthly", "500")
        self._refused("config", "set", "budget.accounts", "3", "--as-json", why="must be a JSON object")

    def test_mtd_spend_only_counts_current_month(self):
        # Prior month event ($500) must be ignored; current month event ($164) must count
        # claude-opus-4-6: $5/1M input + $25/1M output => 20M in ($100) + 2.56M out ($64) = $164
        prev_month = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", prev_month, 100_000_000, 0),  # $500 in Nov
            ("t-acme", NOW - timedelta(days=1), 20_000_000, 2_560_000),  # $164 in Dec
        ])
        spent = budget.mtd_spend_by_product(now=NOW)
        self.assertEqual(spent["byProduct"]["acme"], 164.0)
        self.assertEqual(spent["byProduct"]["beta"], 0.0)
        self.assertEqual(spent["unattributedUsd"], 0.0)
        self.assertEqual(spent["warnings"], [])

    def test_supervisor_80_pct_finding_once_per_month(self):
        budget.set_monthly("acme", 200.0)
        # $164 of $200 = 82%
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_560_000),
        ])
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)), \
             mock.patch.object(supervisor, "_mem_pct", return_value=20.0), \
             mock.patch.object(supervisor, "CHECKS", (("budgets", supervisor.check_budgets),)):
            r1 = supervisor.run(live=True, now=NOW)
            self.assertEqual(len(r1["findings"]), 1)
            self.assertTrue(r1["findings"][0]["did"].startswith("inbox "))

            items = store.inbox()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "acme at 82% of its 200 USD budget")
            self.assertEqual(items[0]["project"], "acme-one")

            # Second run in the same month must NOT add a second inbox item
            r2 = supervisor.run(live=True, now=NOW + timedelta(hours=6))
            self.assertEqual(r2["findings"][0]["did"], "quiet")
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Next month with spend >= 80% in that new month gets its own monthly finding
            jan = NEXT_MONTH
            write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
                ("t-acme", jan - timedelta(hours=1), 20_000_000, 2_560_000),
            ])
            r3 = supervisor.run(live=True, now=jan)
            self.assertIn(f"budget:acme:{MONTH}", r3["resolved"])
            self.assertTrue(any(f["did"].startswith("inbox ") for f in r3["findings"]))
            self.assertEqual(len(store.inbox()["items"]), 2)

    def test_100_pct_blocks_send_agent_and_fill_with_owner_bypass(self):
        budget.set_monthly("acme", 200.0)
        # $210 of $200 = 105%
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),
        ])
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": f"msg-{len(sent_msgs)}"})[1]), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):

            # 1. Automated send_agent (by="pm") and send_as_pm refuse with exact FactoryError
            with self.assertRaises(store.FactoryError) as ctx:
                pm.send_agent("unit", "acme-one", now=NOW, by="pm")
            self.assertEqual(str(ctx.exception), "acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.")
            with self.assertRaises(store.FactoryError) as ctx_rm:
                pm.send_agent("roadmap", "acme", now=NOW, by="pm")
            self.assertEqual(str(ctx_rm.exception), "acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.")
            with self.assertRaises(pm.BudgetReached):
                pm.send_as_pm("unit", "acme-one", now=NOW)
            self.assertEqual(sent_msgs, [])

            # 2. pm.fill refuses acme-one (dry and live) while still dispatching unbudgeted beta-one
            pm.set_auto(busy=2, cap=10, by="owner")
            dry_res = pm.fill(now=NOW, dry=True)
            self.assertEqual(dry_res["sent"], ["beta-one"])
            self.assertTrue(any("held\tunit acme-one\tacme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month." in ln for ln in dry_res["lines"]))

            live_res = pm.fill(now=NOW, dry=False)
            self.assertEqual(live_res["sent"], ["beta-one"])
            self.assertTrue(any("held\tunit acme-one\tacme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month." in ln for ln in live_res["lines"]))
            self.assertEqual(len(sent_msgs), 1)
            self.assertIn("Next unit on beta-one", sent_msgs[0][1])

            # 3. Owner's own send (by="owner") is allowed AND warned (dry and live)
            dry_owner = pm.send_agent("unit", "acme-one", dry=True, now=NOW, by="owner")
            self.assertIn("acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", dry_owner.get("warning", ""))
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                owner_res = pm.send_agent("unit", "acme-one", now=NOW, by="owner")
            self.assertEqual(owner_res["title"], "Next unit on acme-one")
            self.assertIn("acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", owner_res.get("warning", ""))
            self.assertIn("acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", err_buf.getvalue())
            self.assertEqual(len(sent_msgs), 2)

    def test_build_collect_includes_product_budgets(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_560_000),
        ])
        with mock.patch.object(build.sources, "prs_for", return_value={}), \
             mock.patch.object(build.sources, "stale_phases", return_value=[]), \
             mock.patch.object(build.sources, "run_lane", return_value=([], [])), \
             mock.patch.object(build, "board_data", return_value={"cards": []}), \
             mock.patch.object(build, "autopilot_data", return_value={}), \
             mock.patch.object(build, "digest_data", return_value={}), \
             mock.patch.object(build, "uptime_data", return_value={}), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(build, "features_data", return_value=[]), \
             mock.patch.object(build, "roadmap_data", return_value={"items": [], "sources": {}}), \
             mock.patch.object(build, "supervisor_data", return_value={}), \
             mock.patch.object(build.pm, "sweep", return_value={"total": 0}):
            d = build.collect(now=NOW)
        by_prod = {b["product"]: b for b in d["productBudgets"]}
        self.assertEqual(by_prod["acme"]["mtdUsd"], 164.0)
        self.assertEqual(by_prod["acme"]["monthlyUsd"], 200.0)
        self.assertEqual(by_prod["acme"]["pct"], 82.0)
        self.assertEqual(by_prod["acme"]["status"], "warn")
        self.assertEqual(by_prod["beta"]["status"], "unbounded")

    def test_thresholds_and_unbudgeted_dispatch_allowed(self):
        # Under 80%: ok, not over, automated send allowed
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_000_000),  # $150 = 75%
        ])
        st_ok = budget.check_product("acme", now=NOW)
        self.assertEqual((st_ok["status"], st_ok["warn"], st_ok["over"]), ("ok", False, False))

        # Exact 80% ($160): warn, not over
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_400_000),  # $160 = 80%
        ])
        st_warn = budget.check_product("acme", now=NOW)
        self.assertEqual((st_warn["status"], st_warn["warn"], st_warn["over"]), ("warn", True, False))

        # Exact 100% ($200): cap, over
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_000_000),  # $200 = 100%
        ])
        st_cap = budget.check_product("acme", now=NOW)
        self.assertEqual((st_cap["status"], st_cap["warn"], st_cap["over"]), ("cap", True, True))

        # Beta has no budget: unbounded, automated send allowed
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": "m1"})[1]):
            res = pm.send_agent("unit", "beta-one", now=NOW, by="pm")
        self.assertEqual(res["title"], "Next unit on beta-one")
        self.assertNotIn("warning", res)
        self.assertEqual(len(sent_msgs), 1)

    def test_relaunches_respect_100_pct_cap(self):
        budget.set_monthly("acme", 200.0)
        # $210 of $200 = 105%
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),
        ])
        sent_at = NOW - timedelta(minutes=10)
        with sqlite3.connect(self.db_path) as con:
            con.execute(
                "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                ("t-dead", "p-acme", "Next unit on acme-one", store.iso(sent_at), store.iso(sent_at), None, None, "{}"),
            )
            con.execute(
                "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                ("t-dead", "r-dead", "failed", store.iso(sent_at), store.iso(sent_at + timedelta(minutes=1)), "{}", "claudeAgent"),
            )
            con.execute(
                "insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                ("t-dead", "r-dead", 1, "error", "failed", json.dumps({"failure": {"class": "usage_limit", "message": "quota exceeded"}})),
            )
            con.commit()
        store.write("pm.json", {
            "snoozed": {}, "lastSweep": {}, "runs": [], "signals": {}, "rejected": {}, "launches": {},
            "stages": {}, "nudged": {}, "roadmaps": {}, "skipped": {},
            "sent": {"unit:acme-one": {"at": store.iso(sent_at), "msgId": "m-0", "by": "pm", "title": "Next unit on acme-one"}},
        })
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": f"m-{len(sent_msgs)}"})[1]):
            # 1. pm.liveness dry & live hold over-budget relaunch and claim nothing
            dry_live = pm.liveness(now=NOW, dry=True)
            self.assertTrue(any("held\tunit acme-one\tacme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month." in ln for ln in dry_live["lines"]))
            res_live = pm.liveness(now=NOW, dry=False)
            self.assertEqual(res_live["relaunched"], [])
            self.assertTrue(any("held\tunit acme-one\tacme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month." in ln for ln in res_live["lines"]))
            self.assertEqual(pm.state()["threads"], {})

            # 2. supervisor.perform kind "relaunch" defers over-budget thread (both via sent record target and thread link)
            f = {"title": 'agent thread "Next unit on acme-one" died', "reason": "capacity"}
            res_sup1, counted1 = supervisor.perform(f, {"kind": "relaunch", "thread": "t-other", "title": "Next unit on acme-one"}, now=NOW)
            self.assertEqual((res_sup1, counted1), ("deferred: acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", False))

            store.write("thread-projects.json", {"t-linked": "acme-one"})
            res_sup2, counted2 = supervisor.perform(f, {"kind": "relaunch", "thread": "t-linked", "title": "Custom thread title"}, now=NOW)
            self.assertEqual((res_sup2, counted2), ("deferred: acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", False))
            self.assertEqual(sent_msgs, [])

    def test_target_product_resolution_and_unproducted_fill(self):
        # Roadmap row for unstick (<product>:<row_id>), fix targets, digest-off support signal, and fill project-id prototype
        store.write("roadmap.json", {"items": [
            {"id": "rm-1", "product": "acme", "lane": "now", "title": "Acme roadmap row"},
        ], "sources": {}})
        digest_cfg = copy_digest = {
            "enabled": False,
            "project": "acme-one",
            "chatwoot": {"base_url": "https://cw.example", "account_id": 1, "inboxes": [1]},
            "llm": {"base_url": "https://llm.example", "model": "gpt-4o-mini"},
            "question": "Top asks",
            "days": 7,
            "max_conversations": 100,
            "max_chars_per_conversation": 500,
            "daily_cap_usd": 1.0,
            "history": [],
        }
        digest.save_digest(copy_digest)
        store.save_project({
            "id": "acme-unplanned", "product": "acme", "kind": "build", "name": "Acme Unplanned",
            "feat": "R3", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [], "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "orphan-proj", "product": "unknown-prod", "kind": "build", "name": "Orphan",
            "feat": "R4", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "P1", "merged": 0, "inPR": 0, "blocked": 0, "total": 2, "start": f"{MONTH}-01", "due": DUE}],
            "scopes": [], "added": 0, "history": {},
        })

        self.assertEqual(pm._target_product("unstick", "acme:rm-1"), "acme")
        self.assertEqual(pm._target_product("fix", "unreleased acme"), "acme")
        self.assertEqual(pm._target_product("fix", "lifecycle acme-one"), "acme")
        self.assertEqual(pm._target_product("fix", "lifecycle acme:rm-1"), "acme")
        self.assertEqual(pm._target_product("prototype", f"support:{MONTH}-10T00:00:00Z"), "acme")
        self.assertEqual(pm._target_product("prototype", "acme-unplanned"), "acme")
        self.assertIsNone(pm._target_product("unit", "orphan-proj"))

        # Enforce 100% cap on acme and verify unproducted target is allowed + noted in fill lines
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),
        ])
        with self.assertRaises(pm.BudgetReached):
            pm._check_budget("unstick", "acme:rm-1", NOW, by="pm")
        with self.assertRaises(pm.BudgetReached):
            pm._check_budget("fix", "unreleased acme", NOW, by="pm")
        with self.assertRaises(pm.BudgetReached):
            pm._check_budget("fix", "lifecycle acme-one", NOW, by="pm")
        with self.assertRaises(pm.BudgetReached):
            pm._check_budget("prototype", f"support:{MONTH}-10T00:00:00Z", NOW, by="pm")
        with self.assertRaises(pm.BudgetReached):
            pm._check_budget("prototype", "acme-unplanned", NOW, by="pm")

        # fill holds acme-unplanned prototype while allowing orphan-proj (no product) with an explicit note line
        pm.set_auto(busy=5, cap=10, by="owner")
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", return_value={"id": "m1"}), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):
            dry_res = pm.fill(now=NOW, dry=True)
        self.assertIn("beta-one", dry_res["sent"])
        self.assertIn("orphan-proj", dry_res["sent"])
        self.assertNotIn("acme-unplanned", dry_res["sent"])
        self.assertTrue(any("held\tprototype acme-unplanned\tacme has used its monthly budget" in ln for ln in dry_res["lines"]))
        self.assertTrue(any("note\tunit orphan-proj\tno product resolved; no budget applies" in ln for ln in dry_res["lines"]))

    def test_read_errors_and_unattributed_spend_surface_and_never_block(self):
        budget.set_monthly("acme", 200.0)
        # $164 attributed to acme (82%) + $50 unattributed to any product
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_560_000),  # $164
            ("t-unknown", NOW - timedelta(hours=1), 10_000_000, 0),       # $50 unattributed
        ])
        spend = budget.mtd_spend_by_product(now=NOW)
        self.assertEqual(spend["byProduct"]["acme"], 164.0)
        self.assertEqual(spend["unattributedUsd"], 50.0)

        # Corrupt usage cache -> read error warning, unattributed/spend still safe, dispatch allowed
        with open(os.environ["FACTORY_USAGE_CACHE"], "w", encoding="utf-8") as f:
            f.write("{broken json")
        spend_err = budget.mtd_spend_by_product(now=NOW)
        self.assertTrue(any("Claude usage cache unreadable" in w for w in spend_err["warnings"]))

        code, out_txt, err_txt = run_cli_text("budget", "list")
        self.assertEqual(code, 0)
        self.assertIn("Claude usage cache unreadable", out_txt)
        self.assertIn("Claude usage cache unreadable", err_txt)

        # Restore valid cache with $164 acme + $50 unattributed -> CLI & supervisor evidence show unattributed spend
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_560_000),
            ("t-unknown", NOW - timedelta(hours=1), 10_000_000, 0),
        ])
        code, out_txt, _ = run_cli_text("budget", "list")
        self.assertEqual(code, 0)
        self.assertIn("50.00 USD this month not attributed to a product", out_txt)

        ctx = {
            "now": NOW,
            "budgets": budget.status_all(now=NOW, meta=(bmeta := {})),
            "budget_projects": {"acme": "acme-one"},
            "budget_meta": bmeta,
        }
        findings = supervisor.check_budgets(ctx)
        self.assertEqual(len(findings), 1)
        self.assertIn("50.00 USD this month not attributed to a product", findings[0]["evidence"])

        # Corrupt cache during send_agent & fill: read error warns AND allows dispatch; unexpected exception never blocks
        with open(os.environ["FACTORY_USAGE_CACHE"], "w", encoding="utf-8") as f:
            f.write("{broken")
        pm.set_auto(busy=2, cap=10, by="owner")
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": "m1"})[1]), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                res = pm.send_agent("unit", "acme-one", now=NOW, by="pm")
            self.assertIn("Claude usage cache unreadable", res.get("warning", ""))
            self.assertIn("Claude usage cache unreadable", err_buf.getvalue())

            fill_res = pm.fill(now=NOW, dry=True)
            self.assertTrue(any("warning\tbudget\tClaude usage cache unreadable" in ln for ln in fill_res["lines"]))

            # Unexpected exception inside budget.check_product never blocks dispatch
            with mock.patch.object(budget, "check_product", side_effect=RuntimeError("boom")):
                fill_exc = pm.fill(now=NOW, dry=True)
                self.assertTrue(any("warning\tunit beta-one\tbudget check failed" in ln for ln in fill_exc["lines"]))
                res_exc = pm.send_agent("unit", "beta-one", now=NOW, by="pm")
                self.assertIn("boom", res_exc.get("warning", ""))

    def test_the_action_level_gates_before_the_budget_and_an_approved_ask_passes_the_cap(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000)])  # 105%
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append(m), {"id": "m1"})[1]), \
             mock.patch.object(budget, "check_product", wraps=budget.check_product) as chk:
            levels.set_level("send-agent", "off", product="acme", by="owner")
            with self.assertRaises(levels.ActionBlocked) as c:
                pm.send_agent("unit", "acme-one", now=NOW)
            self.assertEqual(c.exception.level, "off")
            chk.assert_not_called()  # a blocked level never reaches the budget
            levels.set_level("send-agent", "ask", product="acme", by="owner")
            with self.assertRaises(levels.ActionBlocked) as c:
                pm.send_agent("unit", "acme-one", now=NOW)
            self.assertEqual(c.exception.level, "ask")
            chk.assert_not_called()
            answers = store.read("answers.json", {})
            answers[c.exception.ask_id] = {"choice": "approve", "note": "", "at": store.iso(NOW + timedelta(minutes=1))}
            store.write("answers.json", answers)
            with contextlib.redirect_stderr(io.StringIO()):
                res = pm.send_agent("unit", "acme-one", now=NOW + timedelta(minutes=2))
            self.assertEqual(res["sent"]["by"], "owner")  # approved: it runs as the owner and passes the cap
            self.assertIn("acme has used its monthly budget", res.get("warning", ""))
            levels.set_level("send-agent", "allowed", product="acme", by="owner")
            st = pm.state()
            st["sent"].pop("unit:acme-one", None)
            store.write("pm.json", st)
            with self.assertRaises(pm.BudgetReached):  # allowed: the PM's own send defers at the cap, as before
                pm.send_agent("unit", "acme-one", now=NOW + timedelta(minutes=3))
        self.assertEqual(len(sent_msgs), 1)

    def test_owner_do_forwards_budget_warning_and_ui_handlers_present(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),  # $210 = 105%
        ])
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", return_value={"id": "m1"}), \
             mock.patch.object(pm, "roadmaps", return_value=[{"product": "acme", "name": "Acme", "status": "none", "sourceProblem": None}]):
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                sent = pm.send_agent("roadmap", "acme", now=NOW, by="owner")  # the owner's send passes the cap, with the warning
            self.assertIn("acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month.", sent.get("warning", ""))
            self.assertEqual(sent["sent"]["by"], "owner")

            # Clear the sent record so the page's send-agent action exercises the HTTP endpoint cleanly
            st_pm = pm.state()
            st_pm["sent"].pop("roadmap:acme", None)
            store.write("pm.json", st_pm)
            text = pm.send_agent("roadmap", "acme", dry=True, now=NOW, by="owner")
            self.assertIn("acme has used its monthly budget", text.get("warning", ""))  # the page's preview shows it too
            status, body = serve.save_pm({"action": "send-agent", "kind": "roadmap", "target": "acme", "text": text["text"]})
            self.assertEqual(status, 200, body)
            self.assertIn("acme has used its monthly budget", body.get("warning", ""))

        tpl_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "template", "factory.html")
        with open(tpl_path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("data-pm-agent-warning", html)
        self.assertIn("pmAg.warning=r.warning||null", html)
        self.assertIn("data-budget-unattributed", html)
        self.assertIn("USD this month not attributed to a product", html)

    def test_public_view_drops_product_budgets(self):
        config.set_value("office.publicProducts", json.dumps(["acme"]), as_json=True)
        sample = {
            "t3": {"url": "http://localhost:3777"},
            "products": {"acme": {"name": "Acme"}, "beta": {"name": "Beta"}},
            "productBudgets": [{"product": "acme", "mtdUsd": 10.0}],
            "productBudgetUnattributedUsd": 5.0,
        }
        pub = build.public_view(sample)
        self.assertNotIn("t3", pub)
        self.assertNotIn("productBudgets", pub)
        self.assertNotIn("productBudgetUnattributedUsd", pub)
        self.assertEqual(list(pub["products"].keys()), ["acme"])

    def test_month_bounds_utc_and_skips_timeless_events(self):
        # 2026-12-01 00:30 +02:00 == 2026-11-30 22:30 UTC -> month_key must be 2026-11
        local_dt = datetime(2026, 12, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))
        key, start_ts, next_ts = budget.month_bounds(local_dt)
        self.assertEqual(key, "2026-11")
        self.assertEqual(start_ts, datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp())
        self.assertEqual(next_ts, datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())

        events = [
            {"session_id": "t-acme", "time": None, "cost": 99.0},
            {"session_id": "t-acme", "cost": 88.0},
            {"session_id": "t-acme", "time": NOW.timestamp(), "cost": 12.5},
        ]
        res = budget.mtd_spend_by_product(now=NOW, events=events)
        self.assertEqual(res["byProduct"]["acme"], 12.5)
        self.assertEqual(res["unattributedUsd"], 0.0)

    def test_single_event_load_in_build_and_fill(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 2_560_000),
        ])
        with mock.patch.object(tokens, "load_events", wraps=tokens.load_events) as spy_load, \
             mock.patch.object(build.sources, "prs_for", return_value={}), \
             mock.patch.object(build.sources, "stale_phases", return_value=[]), \
             mock.patch.object(build.sources, "run_lane", return_value=([], [])), \
             mock.patch.object(build, "board_data", return_value={"cards": []}), \
             mock.patch.object(build, "autopilot_data", return_value={}), \
             mock.patch.object(build, "digest_data", return_value={}), \
             mock.patch.object(build, "uptime_data", return_value={}), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(build, "features_data", return_value=[]), \
             mock.patch.object(build, "roadmap_data", return_value={"items": [], "sources": {}}), \
             mock.patch.object(build, "supervisor_data", return_value={}), \
             mock.patch.object(build.pm, "sweep", return_value={"total": 0}):
            d = build.collect(now=NOW)
        self.assertEqual(spy_load.call_count, 1)
        self.assertEqual(d["productBudgets"][0]["month"], MONTH)

        pm.set_auto(busy=2, cap=10, by="owner")
        with mock.patch.object(budget, "mtd_spend_by_product", wraps=budget.mtd_spend_by_product) as spy_mtd, \
             mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", return_value={"id": "m1"}), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):
            pm.fill(now=NOW, dry=True)
        self.assertEqual(spy_mtd.call_count, 1)

    def _feature_runner(self):
        launched, sent, statuses = [], [], {}

        class FakeRunner:
            name = "fake"

            def launch(self, brief, title, cwd=None):
                rid = f"run-{len(launched) + 1}"
                launched.append({"id": rid, "title": title, "brief": brief, "cwd": cwd})
                statuses[rid] = "running"
                return rid

            def status(self, run_id):
                return statuses.get(run_id, "running")

            def send(self, run_id, text, kind="message", label=None):
                sent.append({"run_id": run_id, "text": text})
                return {"id": f"msg-{len(sent)}"}

        return FakeRunner, launched, sent, statuses

    def _seed_feature(self, fid, at, cur, **extra):
        iso = store.iso(NOW - timedelta(hours=1))
        rec = {
            "id": fid, "idea": f"Feature {fid}", "repo": "acme/web",
            "project": "acme-one", "product": "acme", "at": at, "cur": cur,
            "run_id": f"r-{fid}", "proto_id": f"acme-{fid}", "pr": None,
            "merged": False, "release": None, "ask_id": None, "rev": 0,
            "msg": None, "snooze_until": None, "born": iso, "since": iso,
            "history": [], "own": {}, "took": {}, **extra,
        }
        store.write(f"features/{fid}.json", rec)
        return rec

    def _seed_proto(self, proto_id, status="validated"):
        protos = store.protos()
        protos.append({
            "id": proto_id, "product": "acme", "feature": proto_id,
            "versions": [{"v": 1, "status": status, "date": store.iso(NOW)}],
        })
        store.save_protos(protos)

    def test_feature_pipeline_waits_at_100_pct_cap(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),  # $210 = 105%
        ])
        cap_msg = "acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month."
        fake_cls, launched, sent, statuses = self._feature_runner()

        val_ask = store.add_ask_item(
            "acme-one", "action", "Validate proto", "Validate", "ctx",
            [["a", "Validated"], ["b", "Sent back"]], "a", "why", sender="feature", thread=None,
        )
        self._seed_proto("acme-f1", status="validated")
        self._seed_feature("f1", at=2, cur="wait", ask_id=val_ask["id"])

        self._seed_feature("f2", at=3, cur="run", run_id="r-build")
        statuses["r-build"] = "done"

        merge_ask = store.add_ask_item(
            "acme-one", "action", "Merge PR #43", "Merge", "ctx",
            [["merge", "Merge"], ["notnow", "Not now"]], "merge", "why", sender="feature", thread=None,
        )
        store.write("answers.json", {merge_ask["id"]: {"choice": "merge", "at": store.iso(NOW)}})
        self._seed_feature("f3", at=6, cur="wait", pr=43, review_sha="old-sha", ask_id=merge_ask["id"])

        def fake_gh(*args):
            if args[:2] == ("pr", "list"):
                return [{"number": 42, "headRefOid": "sha-42", "headRepositoryOwner": {"login": "acme"}}]
            if args[:2] == ("pr", "view"):
                return {"state": "OPEN", "headRefOid": "new-sha"}
            raise AssertionError(f"unexpected gh call: {args}")

        with mock.patch.dict(runner.BACKENDS, {"fake": fake_cls}), \
             mock.patch.object(feature, "_gh_json", side_effect=fake_gh):
            config.set_value("runner.backend", "fake")
            # 1. advance_all blocks all 3 automated transitions with no launches/sends
            res_all, _ = feature.advance_all(now=NOW)
            by_id = {r["id"]: r for r in res_all["results"]}
            for fid in ("f1", "f2", "f3"):
                self.assertEqual(by_id[fid]["action"], "none")
                self.assertEqual(by_id[fid]["detail"], cap_msg)
            self.assertEqual(launched, [])
            self.assertEqual(sent, [])
            self.assertEqual(store.read("features/f1.json", {})["at"], 2)
            self.assertEqual(store.read("features/f2.json", {})["at"], 3)
            self.assertEqual(store.read("features/f3.json", {})["at"], 6)

            # 2. _advance_validated sent-back path also waits without sending/launching
            protos = store.protos()
            protos[0]["versions"][0]["status"] = "sent-back"
            store.save_protos(protos)
            res_sb, _ = feature.advance("f1", now=NOW)
            self.assertEqual(res_sb["action"], "none")
            self.assertEqual(res_sb["detail"], cap_msg)
            self.assertEqual(launched, [])
            self.assertEqual(sent, [])
            self.assertEqual(store.read("features/f1.json", {})["at"], 2)

    def test_feature_pipeline_read_error_warns_and_allows_launch(self):
        budget.set_monthly("acme", 200.0)
        with open(os.environ["FACTORY_USAGE_CACHE"], "w", encoding="utf-8") as f:
            f.write("{broken json")
        fake_cls, launched, _, _ = self._feature_runner()
        self._seed_proto("acme-f1", status="validated")
        self._seed_feature("f1", at=2, cur="wait")
        self._seed_proto("acme-f2", status="validated")
        self._seed_feature("f2", at=2, cur="wait")

        with mock.patch.dict(runner.BACKENDS, {"fake": fake_cls}):
            config.set_value("runner.backend", "fake")
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                res1, _ = feature.advance("f1", now=NOW)
            self.assertEqual(res1["action"], "advanced")
            self.assertEqual(res1["at"], 3)
            self.assertIn("Claude usage cache unreadable", err_buf.getvalue())
            self.assertEqual(len(launched), 1)

            err_exc = io.StringIO()
            with mock.patch.object(budget, "check_product", side_effect=RuntimeError("boom")), \
                 contextlib.redirect_stderr(err_exc):
                res2, _ = feature.advance("f2", now=NOW)
            self.assertEqual(res2["action"], "advanced")
            self.assertEqual(res2["at"], 3)
            self.assertIn("budget check failed (acme): boom", err_exc.getvalue())
            self.assertEqual(len(launched), 2)

    def test_owner_feature_create_and_retry_launch_with_warning_at_100_pct(self):
        budget.set_monthly("acme", 200.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-acme", NOW - timedelta(hours=2), 20_000_000, 4_400_000),  # $210 = 105%
        ])
        cap_msg = "acme has used its monthly budget. Raise it with the Change control on Factory > Spend & quota > Spend or wait for next month."
        fake_cls, launched, _, _ = self._feature_runner()

        with mock.patch.dict(runner.BACKENDS, {"fake": fake_cls}):
            config.set_value("runner.backend", "fake")
            err_create = io.StringIO()
            with contextlib.redirect_stderr(err_create):
                created, fid = feature.create("Add dark mode", "acme/web", "acme-one", now=NOW)
            self.assertEqual(len(launched), 1)
            self.assertIn(cap_msg, created.get("warning", ""))
            self.assertIn(cap_msg, err_create.getvalue())
            self.assertNotIn("warning", store.read(f"features/{fid}.json", {}))

            # Retry at build stage with no open PR -> launches builder with warning
            self._seed_feature(fid, at=3, cur="fail", msg="tests failed")
            err_retry = io.StringIO()
            with mock.patch.object(feature, "_open_feature_pr", return_value=None), \
                 contextlib.redirect_stderr(err_retry):
                retried, _ = feature.retry(fid, now=NOW)
            self.assertEqual(retried["cur"], "run")
            self.assertEqual(retried["at"], 3)
            self.assertEqual(len(launched), 2)
            self.assertIn(cap_msg, retried.get("warning", ""))
            self.assertIn(cap_msg, err_retry.getvalue())
            self.assertNotIn("warning", store.read(f"features/{fid}.json", {}))

            # Retry at build stage with an open PR -> launches reviewer with warning
            self._seed_feature(fid, at=3, cur="fail", msg="builder died after PR")
            err_retry_pr = io.StringIO()
            with mock.patch.object(feature, "_open_feature_pr", return_value=42), \
                 contextlib.redirect_stderr(err_retry_pr):
                retried_pr, _ = feature.retry(fid, now=NOW)
            self.assertEqual(retried_pr["cur"], "run")
            self.assertEqual(retried_pr["at"], 4)
            self.assertEqual(len(launched), 3)
            self.assertIn(cap_msg, retried_pr.get("warning", ""))
            self.assertIn(cap_msg, err_retry_pr.getvalue())
            self.assertNotIn("warning", store.read(f"features/{fid}.json", {}))


class AccountBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        self.env_patch = datasource_env(self.tmp.name, FACTORY_T3_DB=self.db_path)
        self.saved_env = {k: os.environ.get(k) for k in ("FACTORY_HOME", *self.env_patch)}
        os.environ["FACTORY_HOME"] = self.tmp.name
        os.environ.update(self.env_patch)
        self.addCleanup(self._restore_env)
        os.makedirs(os.environ["FACTORY_T3_CACHE_DIR"], exist_ok=True)
        pm._pr_state_cache.clear()
        self.addCleanup(pm._pr_state_cache.clear)

        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/web"], "run_labels": []},
            "beta": {"name": "Beta", "workspaces": ["/w/beta"], "repos": ["beta/app"], "run_labels": []},
        })
        store.save_project({
            "id": "acme-one", "product": "acme", "kind": "build", "name": "Acme One",
            "feat": "R1", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "P1", "merged": 1, "inPR": 0, "blocked": 0, "total": 4, "start": f"{MONTH}-01", "due": DUE}],
            "scopes": [], "added": 0, "history": {},
        })
        store.save_project({
            "id": "beta-one", "product": "beta", "kind": "build", "name": "Beta One",
            "feat": "R2", "prio": 1, "next": [], "prs": [], "match": [],
            "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "P1", "merged": 1, "inPR": 0, "blocked": 0, "total": 4, "start": f"{MONTH}-01", "due": DUE}],
            "scopes": [], "added": 0, "history": {},
        })
        self._seed_t3_with_accounts()
        self._write_quota_account("acct_1", "Ag-1", gemini_used=10.0)
        self._write_quota_account("acct_2", "Ag-2", gemini_used=30.0)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [])

    def _restore_env(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _seed_t3_with_accounts(self):
        con = sqlite3.connect(self.db_path)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.execute("insert into projection_projects values (?,?,?)", ("p-acme", "/w/acme", None))
        con.execute("insert into projection_projects values (?,?,?)", ("p-beta", "/w/beta", None))
        for tid, pid, title, inst in (
            ("t-a1", "p-acme", "Build acme-one", "acct_1"),
            ("t-a2", "p-beta", "Build beta-one", "acct_2"),
            ("t-noacct", "p-acme", "No account thread", None),
        ):
            updated = store.iso(NOW - timedelta(hours=1))
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        (tid, pid, title, updated, updated, None, None, json.dumps({"model": "claude-opus-4-6"})))
            con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                        (tid, "antigravity", json.dumps({"nativeThreadRef": {"nativeId": tid}})))
            con.execute("insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
                        (tid, "claude-opus-4-6", "antigravity", updated))
            if inst:
                con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                            (tid, f"run-{tid}", "completed", store.iso(NOW - timedelta(days=2)), store.iso(NOW),
                             json.dumps({"modelSelection": {"model": "claude-opus-4-6"}}), inst))
        con.commit()
        con.close()

    def _write_quota_account(self, aid, name, gemini_used=10.0, driver="antigravity", checked=None):
        checked_at = checked or store.iso(NOW)
        data = {
            "instanceId": aid,
            "displayName": name,
            "driver": driver,
            "enabled": True,
            "usageLimits": {
                "checkedAt": checked_at,
                "windows": [{"label": "Gemini · Weekly", "usedPercent": gemini_used,
                             "resetsAt": store.iso(NOW + timedelta(days=3))}],
            },
        }
        with open(os.path.join(os.environ["FACTORY_T3_CACHE_DIR"], f"{aid}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_cli_account_budget_set_show_list_and_tighten_only(self):
        # Unknown account refused
        code, _, err = run_cli("budget", "set", "--account", "unknown-acct", "--monthly", "50")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown account", err)

        # Both or neither target refused
        for bad in (["budget", "set", "--monthly", "50"],
                    ["budget", "set", "acme", "--account", "acct_1", "--monthly", "50"],
                    ["budget", "set", "--account", "acct_1", "--monthly", "-5"]):
            code, _, err = run_cli(*bad)
            self.assertNotEqual(code, 0)
            self.assertIn("error:", err)

        # Setting a first cap from CLI is allowed
        code, data, err = run_cli("budget", "set", "--account", "acct_1", "--monthly", "100")
        self.assertEqual(code, 0, err)
        self.assertEqual(data, {"account": "acct_1", "monthlyUsd": 100.0})
        self.assertEqual(budget.get_account_monthly("acct_1"), 100.0)

        # Lowering an existing cap from CLI is allowed
        code, data2, err = run_cli("budget", "set", "--account", "acct_1", "--monthly", "60")
        self.assertEqual(code, 0, err)
        self.assertEqual(data2, {"account": "acct_1", "monthlyUsd": 60.0})
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Raising an existing cap from CLI is refused (agents only tighten)
        code, _, err = run_cli("budget", "set", "--account", "acct_1", "--monthly", "80")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Removing an existing cap (--monthly 0) from CLI is refused
        code, _, err = run_cli("budget", "set", "--account", "acct_1", "--monthly", "0")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Owner in Python CAN raise and CAN clear
        self.assertEqual(budget.set_account_monthly("acct_1", 150.0, by="owner"), 150.0)
        self.assertEqual(budget.get_account_monthly("acct_1"), 150.0)

        # show and list work for accounts (text and JSON)
        code, show_row, err = run_cli("budget", "show", "--account", "acct_1")
        self.assertEqual(code, 0, err)
        self.assertEqual(show_row["account"], "acct_1")
        self.assertEqual(show_row["monthlyUsd"], 150.0)

        code, show_txt, err = run_cli_text("budget", "show", "--account", "acct_1")
        self.assertEqual(code, 0, err)
        self.assertIn("acct_1", show_txt)
        self.assertIn("$150.00", show_txt)

        code, list_txt, err = run_cli_text("budget", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("acct_1", list_txt)
        self.assertIn("acct_2", list_txt)

        code, acct_rows, err = run_cli("budget", "list", "--accounts")
        self.assertEqual(code, 0, err)
        self.assertEqual({r["account"] for r in acct_rows}, {"acct_1", "acct_2"})

        # Owner clears acct_1
        self.assertIsNone(budget.set_account_monthly("acct_1", 0, by="owner"))
        self.assertIsNone(budget.get_account_monthly("acct_1"))

    def test_account_mtd_spend_counting_and_unattributed(self):
        prev_month = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", prev_month, 100_000_000, 0),                    # $500 Nov -> ignored
            ("t-a1", NOW - timedelta(days=1), 20_000_000, 2_560_000), # $164 -> acct_1
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),         # $20 -> acct_2
            ("t-noacct", NOW - timedelta(hours=1), 10_000_000, 0),    # $50 -> no account
            ("t-outside-t3", NOW - timedelta(hours=1), 2_000_000, 0), # $10 -> no account
        ])
        spent = budget.mtd_spend_by_account(now=NOW)
        self.assertEqual(spent["byAccount"]["acct_1"], 164.0)
        self.assertEqual(spent["byAccount"]["acct_2"], 20.0)
        self.assertEqual(spent["unattributedUsd"], 60.0)

        code, out_txt, _ = run_cli_text("budget", "list", "--accounts")
        self.assertEqual(code, 0)
        self.assertIn("60.00 USD this month not attributed to an account", out_txt)

        code, show_txt, _ = run_cli_text("budget", "show", "--account", "acct_1")
        self.assertEqual(code, 0)
        self.assertIn("60.00 USD this month not attributed to an account", show_txt)

    def test_account_80_pct_supervisor_finding_once_per_month(self):
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        # $164 of $200 = 82%, plus $50 unattributed
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 2_560_000),
            ("t-noacct", NOW - timedelta(hours=1), 10_000_000, 0),
        ])
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)), \
             mock.patch.object(supervisor, "_mem_pct", return_value=20.0), \
             mock.patch.object(supervisor, "CHECKS", (("budgets", supervisor.check_budgets),)):
            r1 = supervisor.run(live=True, now=NOW)
            self.assertEqual(len(r1["findings"]), 1)
            self.assertTrue(r1["findings"][0]["did"].startswith("inbox "))
            items = store.inbox()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "acct_1 at 82% of its 200 USD budget")
            self.assertIn("50.00 USD this month not attributed to an account", items[0]["context"])

            # Second run in same month is quiet
            r2 = supervisor.run(live=True, now=NOW + timedelta(hours=6))
            self.assertEqual(r2["findings"][0]["did"], "quiet")
            self.assertEqual(len(store.inbox()["items"]), 1)

    def test_account_100_pct_quota_route_skips_not_error(self):
        # acct_1 has more quota (90% left) than acct_2 (70% left), but acct_1 is over 100% spend ($210 / $200)
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        budget.set_account_monthly("acct_2", 200.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 4_400_000), # $210 -> 105%
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),          # $20 -> 10%
        ])
        b = quota.board(now=NOW, private=True)
        r = b["route"]
        self.assertIsNotNone(r["pick"])
        self.assertEqual(r["pick"]["id"], "acct_2")
        self.assertEqual(r["later"], [])
        self.assertTrue(any(s["label"] == "Ag-1 / Gemini" and "monthly budget reached" in s["why"] for s in r["skipped"]))
        self.assertEqual(quota.free("gemini", now=NOW), ["acct_2"])

        # Dispatch still succeeds because acct_2 is under budget
        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": "m1"})[1]):
            res = pm.send_agent("unit", "acme-one", now=NOW, by="pm")
        self.assertEqual(res["title"], "Next unit on acme-one")
        self.assertEqual(len(sent_msgs), 1)

    def test_all_accounts_over_holds_dispatch_and_owner_passes_with_warning(self):
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        budget.set_account_monthly("acct_2", 20.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 4_400_000), # $210 / $200 = 105%
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),          # $20 / $20 = 100%
        ])
        # Quota route returns no pick (all accounts skipped for budget)
        r = quota.board(now=NOW, private=True)["route"]
        self.assertIsNone(r["pick"])
        self.assertEqual(r["open"], 0)
        orig_board = quota.board
        with mock.patch.object(quota, "board", side_effect=lambda **kw: orig_board(now=NOW, **kw)):
            code, _, err = run_cli("quota", "route", "--private")
            self.assertNotEqual(code, 0)
            self.assertIn("over budget", err)

        # While opencode-free is usable, check_accounts(private=False) counts it open (allOver False);
        # private=True excludes opencode-free (allOver True).
        self.assertFalse(budget.check_accounts(now=NOW)["allOver"])
        self.assertTrue(budget.check_accounts(now=NOW, private=True)["allOver"])

        # Mark opencode-free out so every route is closed
        quota.set_mark(quota.FREE_ID, "all", out=True, now=NOW)
        self.assertTrue(budget.check_accounts(now=NOW)["allOver"])

        sent_msgs = []
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", side_effect=lambda t, m, **kw: (sent_msgs.append((t, m)), {"id": f"m-{len(sent_msgs)}"})[1]), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):
            # Automated sends held with clear reason
            with self.assertRaises(pm.BudgetReached) as ctx:
                pm.send_agent("unit", "acme-one", now=NOW, by="pm")
            self.assertIn("every worker account reached its monthly budget", str(ctx.exception))
            with self.assertRaises(pm.BudgetReached):
                pm.send_as_pm("unit", "acme-one", now=NOW)
            self.assertEqual(sent_msgs, [])

            # pm.fill holds dry & live
            pm.set_auto(busy=2, cap=10, by="owner")
            dry_res = pm.fill(now=NOW, dry=True)
            self.assertEqual(dry_res["sent"], [])
            self.assertTrue(any("held\tunit acme-one\tevery worker account reached its monthly budget" in ln for ln in dry_res["lines"]))
            live_res = pm.fill(now=NOW, dry=False)
            self.assertEqual(live_res["sent"], [])
            self.assertEqual(sent_msgs, [])

            # supervisor relaunch defers
            f = {"title": 'agent thread "Next unit on acme-one" died', "reason": "capacity"}
            sup_res, counted = supervisor.perform(f, {"kind": "relaunch", "thread": "t-a1", "title": "Next unit on acme-one"}, now=NOW)
            self.assertFalse(counted)
            self.assertIn("every worker account reached its monthly budget", sup_res)

            # Owner send passes the cap with a warning
            dry_owner = pm.send_agent("unit", "acme-one", dry=True, now=NOW, by="owner")
            self.assertIn("every worker account reached its monthly budget", dry_owner.get("warning", ""))
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                owner_res = pm.send_agent("unit", "acme-one", now=NOW, by="owner")
            self.assertEqual(owner_res["title"], "Next unit on acme-one")
            self.assertIn("every worker account reached its monthly budget", owner_res.get("warning", ""))
            self.assertIn("every worker account reached its monthly budget", err_buf.getvalue())
            self.assertEqual(len(sent_msgs), 1)

    def test_config_set_and_undo_cannot_loosen_account_budgets(self):
        # First cap via config set is allowed (tightening from unbounded)
        code, data, err = run_cli("config", "set", "budget.accounts.acct_1", "100", "--as-json")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["value"], 100)
        self.assertEqual(budget.get_account_monthly("acct_1"), 100.0)

        # Lowering via config set is allowed
        code, data, err = run_cli("config", "set", "budget.accounts.acct_1", "60", "--as-json")
        self.assertEqual(code, 0, err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Raising via config set is refused
        code, _, err = run_cli("config", "set", "budget.accounts.acct_1", "999", "--as-json")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Clearing whole budget.accounts dict via config set is refused
        code, _, err = run_cli("config", "set", "budget.accounts", "{}", "--as-json")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Clearing single key (null / 0) via config set is refused
        for raw in ("null", "0"):
            code, _, err = run_cli("config", "set", "budget.accounts.acct_1", raw, "--as-json")
            self.assertNotEqual(code, 0)
            self.assertIn("only the owner can raise or remove", err)
            self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Undo that restores a higher value (100 from 60) is refused
        code, _, err = run_cli("config", "undo", "budget.accounts.acct_1")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

        # Undo of a first cap (which would remove the cap) is refused too
        code, _, err = run_cli("config", "set", "budget.accounts.acct_2", "50", "--as-json")
        self.assertEqual(code, 0, err)
        code, _, err = run_cli("config", "undo", "budget.accounts.acct_2")
        self.assertNotEqual(code, 0)
        self.assertIn("only the owner can raise or remove", err)
        self.assertEqual(budget.get_account_monthly("acct_2"), 50.0)

        # Undo of an owner raise (200 -> 60) lowers the cap and is allowed
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        code, _, err = run_cli("config", "undo")
        self.assertEqual(code, 0, err)
        self.assertEqual(budget.get_account_monthly("acct_1"), 60.0)

    def test_post_api_budget_raises_and_clears_for_owner_while_cli_cannot(self):
        budget.set_account_monthly("acct_1", 50.0, by="owner")
        budget.set_monthly("acme", 100.0, by="owner")
        key = store.key()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def post_budget(payload):
            req = urllib.request.Request(
                f"{base}/api/budget?k={key}",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode())

        # CLI still cannot raise or clear acct_1
        code, _, _ = run_cli("budget", "set", "--account", "acct_1", "--monthly", "200")
        self.assertNotEqual(code, 0)
        code, _, _ = run_cli("config", "set", "budget.accounts.acct_1", "200", "--as-json")
        self.assertNotEqual(code, 0)

        # Owner POST /api/budget raises acct_1
        st, body = post_budget({"action": "set", "account": "acct_1", "monthly": 250})
        self.assertEqual(st, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["monthlyUsd"], 250.0)
        self.assertEqual(budget.get_account_monthly("acct_1"), 250.0)
        self.assertEqual({r["account"]: r["monthlyUsd"] for r in body["accountBudgets"]}["acct_1"], 250.0)

        # Owner POST /api/budget clears acct_1
        st, body = post_budget({"action": "clear", "account": "acct_1"})
        self.assertEqual(st, 200, body)
        self.assertIsNone(body["monthlyUsd"])
        self.assertIsNone(budget.get_account_monthly("acct_1"))

        # Owner POST /api/budget raises and clears the product budget the CLI cannot
        for monthly in ("200", "0"):
            self.assertNotEqual(run_cli("budget", "set", "acme", "--monthly", monthly)[0], 0)
        self.assertEqual(budget.get_monthly("acme"), 100.0)
        st, body = post_budget({"action": "set", "product": "acme", "monthly": 300})
        self.assertEqual(st, 200, body)
        self.assertEqual(budget.get_monthly("acme"), 300.0)
        st, body = post_budget({"action": "clear", "product": "acme"})
        self.assertEqual(st, 200, body)
        self.assertIsNone(budget.get_monthly("acme"))

        # Validation error returns 400 with error message
        st, body = post_budget({"action": "set", "account": "acct_1", "monthly": -10})
        self.assertEqual(st, 400)
        self.assertIn("error", body)

    def test_quota_free_and_model_cli_exclude_over_budget_accounts(self):
        # acct_1 has 90% left (more than acct_2's 70% left), but acct_1 is over budget
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        budget.set_account_monthly("acct_2", 200.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 4_400_000), # $210 > $200
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),          # $20 < $200
        ])
        # Refresh quota cache timestamps so CLI (which uses datetime.now(utc)) sees fresh readings
        now_live = datetime.now(timezone.utc)
        self._write_quota_account("acct_1", "Ag-1", gemini_used=10.0, checked=store.iso(now_live))
        self._write_quota_account("acct_2", "Ag-2", gemini_used=30.0, checked=store.iso(now_live))

        with mock.patch.object(budget, "_now_utc", return_value=NOW):
            code, txt, err = run_cli_text("quota", "--free", "gemini")
            self.assertEqual(code, 0, err)
            self.assertEqual(txt.strip().splitlines(), ["acct_2"])

            code, txt, err = run_cli_text("quota", "--model", "gemini-3.8-flash-high")
            self.assertEqual(code, 0, err)
            self.assertEqual(txt.strip().splitlines(), ["acct_2"])

            # Put acct_2 over budget too -> both --free and --model exit non-zero
            budget.set_account_monthly("acct_2", 20.0, by="owner")
            code, txt, _ = run_cli_text("quota", "--free", "gemini")
            self.assertNotEqual(code, 0)
            self.assertEqual(txt.strip(), "")
            code, txt, _ = run_cli_text("quota", "--model", "gemini-3.8-flash-high")
            self.assertNotEqual(code, 0)
            self.assertEqual(txt.strip(), "")

    def test_fixlane_triage_and_uptime_escalate_hold_when_all_accounts_over(self):
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        budget.set_account_monthly("acct_2", 20.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 4_400_000), # $210 >= $200
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),          # $20 >= $20
        ])
        quota.set_mark(quota.FREE_ID, "all", out=True, now=NOW)

        # 1. fixlane.triage holds dispatch when all worker routes are over budget
        rules_path = os.path.join(self.tmp.name, "rules.json")
        with open(rules_path, "w", encoding="utf-8") as f:
            json.dump({"repos": {"acme/web": {"product": "acme", "level": 2}}}, f)
        config.set_value("fixlane.rules", rules_path)
        config.set_value("fixlane.enabled", "true")
        board.set_auto_promote(True)
        intake_issues = [{
            "number": 12, "state": "open", "created_at": store.iso(NOW - timedelta(hours=1)),
            "title": "Crash on save", "repository_url": "https://api.github.com/repos/acme/web",
            "labels": [{"name": "intake"}],
        }]
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(board, "search_issues", return_value=(intake_issues, {}, set())):
            res, msg = fixlane.triage(now=NOW)
        self.assertFalse(res["sent"])
        self.assertIn("every worker account reached its monthly budget", msg)
        self.assertEqual(relay.load_outbox(), [])

        # 2. uptime.escalate holds diagnostic dispatch while leaving the outage inbox item filed
        config.set_value("uptime.project", "acme-one")
        with mock.patch.object(store, "now_iso", return_value=store.iso(NOW - timedelta(minutes=20))):
            code, alert_body = uptime.handle_alert({
                "heartbeat": {"status": 0, "time": f"{NOW - timedelta(minutes=20):%Y-%m-%d %H:%M:%S}", "msg": "502"},
                "monitor": {"id": 7, "name": "Acme Web"},
                "msg": "Acme Web down",
            })
        self.assertEqual(code, 200)
        item_id = alert_body["item"]
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"):
            esc_rows = uptime.escalate(now=NOW)
        self.assertEqual(len(esc_rows), 1)
        self.assertFalse(esc_rows[0]["sent"])
        self.assertIn("every worker account reached its monthly budget", esc_rows[0]["error"])
        self.assertEqual([e for e in relay.load_outbox() if e.get("label") == "uptime"], [])
        inbox_items = store.inbox()["items"]
        self.assertTrue(any(it["id"] == item_id and not it.get("dispatchedAt") for it in inbox_items))

        # Raising one account unblocks both uptime.escalate and fixlane.triage
        budget.set_account_monthly("acct_2", 100.0, by="owner")
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"):
            esc_rows2 = uptime.escalate(now=NOW + timedelta(minutes=5))
        self.assertTrue(esc_rows2[0]["sent"])
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(board, "search_issues", return_value=(intake_issues, {}, set())):
            res2, _ = fixlane.triage(now=NOW + timedelta(minutes=5))
        self.assertTrue(res2["sent"])

    def test_check_accounts_absent_configured_cap_never_makes_all_over(self):
        # Configure a cap for an account no longer present in quota.accounts() and spend over it
        budget.set_account_monthly("acct_1", 10.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 0), # $100 > $10
        ])
        # Remove all quota cache files and mark opencode-free out -> no live accounts known now
        for fname in os.listdir(os.environ["FACTORY_T3_CACHE_DIR"]):
            os.remove(os.path.join(os.environ["FACTORY_T3_CACHE_DIR"], fname))
        quota.set_mark(quota.FREE_ID, "all", out=True, now=NOW)
        res = budget.check_accounts(now=NOW)
        self.assertFalse(res["allOver"])
        self.assertIn("acct_1", res["overAccounts"])

    def test_t3_fallback_attributes_by_run_window_and_unattributed_outside(self):
        # Single thread with two runs on different accounts, plus events outside any run window
        con = sqlite3.connect(self.db_path)
        con.execute("delete from orchestration_v2_projection_runs")
        con.execute("delete from orchestration_v2_projection_threads")
        con.execute("delete from orchestration_v2_projection_provider_threads")
        con.execute("delete from orchestration_v2_projection_provider_sessions")
        updated = store.iso(NOW)
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    ("t-multi", "p-acme", "Build acme-one", updated, updated, None, None, json.dumps({"model": "claude-opus-4-6"})))
        con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                    ("t-multi", "antigravity", json.dumps({"nativeThreadRef": {"nativeId": "t-multi"}})))
        con.execute("insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
                    ("t-multi", "claude-opus-4-6", "antigravity", updated))
        # Run 1: [NOW-4h, NOW-3h] -> acct_1
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("t-multi", "r1", "completed", store.iso(NOW - timedelta(hours=4)), store.iso(NOW - timedelta(hours=3)), "{}", "acct_1"))
        # Run 2: [NOW-2h, NOW-1h] -> acct_2
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("t-multi", "r2", "completed", store.iso(NOW - timedelta(hours=2)), store.iso(NOW - timedelta(hours=1)), "{}", "acct_2"))
        con.commit()
        con.close()

        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-multi", NOW - timedelta(hours=3, minutes=30), 2_000_000, 0), # $10 -> run 1 -> acct_1
            ("t-multi", NOW - timedelta(hours=1, minutes=30), 4_000_000, 0), # $20 -> run 2 -> acct_2
            ("t-multi", NOW - timedelta(hours=2, minutes=30), 6_000_000, 0), # $30 -> gap -> unattributed
            ("t-multi", NOW - timedelta(minutes=15), 1_000_000, 0),          # $5 -> after run 2 -> unattributed
        ])
        spent = budget.mtd_spend_by_account(now=NOW)
        self.assertEqual(spent["byAccount"]["acct_1"], 10.0)
        self.assertEqual(spent["byAccount"]["acct_2"], 20.0)
        self.assertEqual(spent["unattributedUsd"], 35.0)

    def test_build_collect_includes_account_budgets_and_public_view_drops(self):
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 2_560_000), # $164 = 82%
            ("t-noacct", NOW - timedelta(hours=1), 4_000_000, 0),      # $20 unattributed
        ])
        with mock.patch.object(tokens, "load_events", wraps=tokens.load_events) as spy_load, \
             mock.patch.object(build.sources, "prs_for", return_value={}), \
             mock.patch.object(build.sources, "stale_phases", return_value=[]), \
             mock.patch.object(build.sources, "run_lane", return_value=([], [])), \
             mock.patch.object(build, "board_data", return_value={"cards": []}), \
             mock.patch.object(build, "autopilot_data", return_value={}), \
             mock.patch.object(build, "digest_data", return_value={}), \
             mock.patch.object(build, "uptime_data", return_value={}), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(build, "features_data", return_value=[]), \
             mock.patch.object(build, "roadmap_data", return_value={"items": [], "sources": {}}), \
             mock.patch.object(build, "supervisor_data", return_value={}), \
             mock.patch.object(build.pm, "sweep", return_value={"total": 0}):
            d = build.collect(now=NOW)
        self.assertEqual(spy_load.call_count, 1)
        by_acct = {b["account"]: b for b in d["accountBudgets"]}
        self.assertEqual(by_acct["acct_1"]["mtdUsd"], 164.0)
        self.assertEqual(by_acct["acct_1"]["monthlyUsd"], 200.0)
        self.assertEqual(by_acct["acct_1"]["pct"], 82.0)
        self.assertEqual(by_acct["acct_1"]["status"], "warn")
        self.assertEqual(by_acct["acct_2"]["status"], "unbounded")
        self.assertEqual(d["accountBudgetUnattributedUsd"], 20.0)

        config.set_value("office.publicProducts", json.dumps(["acme"]), as_json=True)
        pub = build.public_view(d)
        self.assertNotIn("accountBudgets", pub)
        self.assertNotIn("accountBudgetUnattributedUsd", pub)

    def test_levels_gate_before_account_budget_and_owner_approval_passes(self):
        budget.set_account_monthly("acct_1", 200.0, by="owner")
        budget.set_account_monthly("acct_2", 20.0, by="owner")
        write_usage_cache(os.environ["FACTORY_USAGE_CACHE"], [
            ("t-a1", NOW - timedelta(hours=2), 20_000_000, 4_400_000),  # $210 >= $200
            ("t-a2", NOW - timedelta(hours=2), 4_000_000, 0),           # $20 >= $20
        ])
        quota.set_mark(quota.FREE_ID, "all", out=True, now=NOW)

        # Set send-agent and relaunch-agent to "ask"
        levels.set_level("send-agent", "ask", by="owner")
        levels.set_level("relaunch-agent", "ask", by="owner")

        # 1. fixlane.triage: ask blocks before budget check; owner approval runs as owner past budget cap
        rules_path = os.path.join(self.tmp.name, "rules-gate.json")
        with open(rules_path, "w", encoding="utf-8") as f:
            json.dump({"repos": {"acme/web": {"product": "acme", "level": 2}}}, f)
        config.set_value("fixlane.rules", rules_path)
        config.set_value("fixlane.enabled", "true")
        board.set_auto_promote(True)
        intake_issues = [{
            "number": 99, "state": "open", "created_at": store.iso(NOW - timedelta(hours=1)),
            "title": "Crash on load", "repository_url": "https://api.github.com/repos/acme/web",
            "labels": [{"name": "intake"}],
        }]
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(board, "search_issues", return_value=(intake_issues, {}, set())), \
             mock.patch.object(budget, "accounts_block_reason", wraps=budget.accounts_block_reason) as spy_acct:
            res_ask, msg_ask = fixlane.triage(now=NOW)
            self.assertFalse(res_ask["sent"])
            self.assertIn("requires approval", msg_ask)
            spy_acct.assert_not_called()

        ask_id = next(it["id"] for it in store.inbox()["items"] if it.get("level_key") == "send-agent:fixlane-triage:acme")
        answers = store.read("answers.json", {})
        answers[ask_id] = {"choice": "approve", "note": "", "at": store.iso(NOW + timedelta(minutes=1))}
        store.write("answers.json", answers)
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(board, "search_issues", return_value=(intake_issues, {}, set())), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            res_ok, _ = fixlane.triage(now=NOW + timedelta(minutes=2))
            self.assertTrue(res_ok["sent"])
        self.assertIn("allowed: the owner approved it", err.getvalue())

        # an approved product is sent, an allowed one is held by the cap: the answer names what was not sent
        with open(rules_path, "w", encoding="utf-8") as f:
            json.dump({"repos": {"acme/web": {"product": "acme", "level": 2}, "acme/shop": {"product": "shop", "level": 2}}}, f)
        two = intake_issues + [dict(intake_issues[0], number=100, repository_url="https://api.github.com/repos/acme/shop")]

        @contextlib.contextmanager
        def gate(action, target, product=None, **kw):
            yield "owner" if product == "acme" else "pm"
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(board, "search_issues", return_value=(two, {}, set())), \
             mock.patch.object(levels, "gate", gate), contextlib.redirect_stderr(io.StringIO()):
            res_mix, msg_mix = fixlane.triage(now=NOW + timedelta(minutes=3))
        self.assertEqual((res_mix["sent"], res_mix["count"], res_mix.get("held")), (True, 1, True))
        self.assertIn(budget.accounts_cap_message(), msg_mix)

        # 2. uptime.escalate: ask blocks before budget check; owner approval passes account budget cap
        config.set_value("uptime.project", "acme-one")
        with mock.patch.object(store, "now_iso", return_value=store.iso(NOW - timedelta(minutes=20))):
            code, alert_body = uptime.handle_alert({
                "heartbeat": {"status": 0, "time": f"{NOW - timedelta(minutes=20):%Y-%m-%d %H:%M:%S}", "msg": "502"},
                "monitor": {"id": 8, "name": "Acme API"},
                "msg": "Acme API down",
            })
        self.assertEqual(code, 200)
        up_item = alert_body["item"]
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(budget, "accounts_block_reason", wraps=budget.accounts_block_reason) as spy_up:
            dry_rows = uptime.escalate(now=NOW, dry=True)
            self.assertEqual(dry_rows[0]["error"], "send-agent is ask")
            live_rows = uptime.escalate(now=NOW, dry=False)
            self.assertFalse(live_rows[0]["sent"])
            self.assertIn("requires approval", live_rows[0]["error"])
            spy_up.assert_not_called()

        up_ask_id = next(it["id"] for it in store.inbox()["items"] if it.get("level_key") == f"send-agent:uptime:dispatch:{up_item}")
        answers = store.read("answers.json", {})
        answers[up_ask_id] = {"choice": "approve", "note": "", "at": store.iso(NOW + timedelta(minutes=1))}
        store.write("answers.json", answers)
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"):
            dry_app = uptime.escalate(now=NOW + timedelta(minutes=2), dry=True)
            self.assertTrue(dry_app[0].get("would"))
            with contextlib.redirect_stderr(io.StringIO()) as err:
                live_app = uptime.escalate(now=NOW + timedelta(minutes=2), dry=False)
            self.assertTrue(live_app[0]["sent"])
            self.assertIn("allowed: the owner approved it", err.getvalue())

        # 3. supervisor.perform(relaunch): ask blocks before budget check; owner approval passes account budget cap
        f_sup = {"title": 'agent thread "Next unit on acme-one" died', "reason": "capacity"}
        act_sup = {"kind": "relaunch", "thread": "t-a1", "title": "Next unit on acme-one"}
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(budget, "check_accounts", wraps=budget.check_accounts) as spy_sup:
            sup_ask, counted = supervisor.perform(f_sup, act_sup, now=NOW)
            self.assertFalse(counted)
            self.assertTrue(sup_ask.startswith("ask "))
            spy_sup.assert_not_called()

        sup_ask_id = sup_ask.split(" ", 1)[1]
        answers = store.read("answers.json", {})
        answers[sup_ask_id] = {"choice": "approve", "note": "", "at": store.iso(NOW + timedelta(minutes=1))}
        store.write("answers.json", answers)
        with mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
             mock.patch.object(relay, "enqueue_message", return_value={"id": "m-sup"}), \
             contextlib.redirect_stderr(io.StringIO()):
            sup_ok, counted_ok = supervisor.perform(f_sup, act_sup, now=NOW + timedelta(minutes=2))
            self.assertTrue(counted_ok)
            self.assertTrue(sup_ok.startswith("relaunched to "))


if __name__ == "__main__":
    unittest.main()
