import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest import mock

from factory import cli, config, serve, ds_kit, sources, store


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        config.set_value("proto.gate", "false", as_json=True)
        self.whoami_patcher = mock.patch("factory.t3.whoami", side_effect=lambda prods, projs, tid=None, **kw: {"thread": tid or "cli-test-thread", "handle": "1A3F", "title": "Test Thread", "project": "bk"})
        self.whoami_patcher.start()
        self.addCleanup(self.whoami_patcher.stop)
        self.assertEqual(run("product", "set", "bk", "--name", "Acme", "--repo", "o/r")[0], 0)

    def tearDown(self):
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, _, err = run(*argv)
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        return err

    def test_whoami_cli(self):
        self.whoami_patcher.stop()
        db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        from tests.test_t3 import fixture
        fixture(db_path)
        self.ok("product", "set", "bk", "--workspace", "/w/acme-monorepo")
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        self.ok("project", "set", "ds", "--match", "acme-ds/")
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_path}):
            # JSON mode (via run)
            obj = self.ok("whoami", "--thread", "orch")
            self.assertEqual(obj["thread"], "orch")
            self.assertEqual(obj["title"], "acme-ds/migration-orchestrator")
            self.assertEqual(obj["project"], "ds")
            self.assertTrue(obj["handle"].startswith("1"))

            # Text mode
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["whoami", "--thread", "orch"])
            self.assertEqual(code, 0)
            self.assertTrue(out.getvalue().startswith("1"))
            self.assertIn("\torch\tacme-ds/migration-orchestrator\tds", out.getvalue())

    def test_a_prototype_names_its_project(self):
        html = os.path.join(self.tmp.name, "p.html")
        with open(html, "w", encoding="utf-8") as f:
            f.write("<p>x</p>")
        add = ["proto", "add", "--product", "bk", "--feature", "Checkout", "--file", html]
        self.ok("project", "add", "core", "--product", "bk", "--kind", "build", "--name", "Core")
        self.assertIn("one of: core (--no-project", self.fails(*add))
        self.ok(*add, "--no-project")
        self.ok("product", "set", "other", "--name", "Other")
        self.ok("project", "add", "store", "--product", "other", "--kind", "build", "--name", "Store")
        self.assertIn("belongs to other", self.fails("proto", "link", "bk-checkout", "--project", "store"))
        self.ok("proto", "link", "bk-checkout", "--project", "core")
        self.assertEqual(self.ok("proto", "show", "bk-checkout")["project"], "core")
        self.ok(*add)  # a new version keeps the project
        self.assertIn("no project 'nope'", self.fails(*add, "--project", "nope"))
        self.assertIn("not a project of bk", self.fails(*add, "--project", "store"))
        self.ok("project", "add", "pay", "--product", "bk", "--kind", "build", "--name", "Pay")
        self.assertIn("factory proto link bk-checkout --project pay", self.fails(*add, "--project", "pay"))

    def test_no_project_is_remembered_and_can_be_set_later(self):
        html = os.path.join(self.tmp.name, "p.html")
        with open(html, "w", encoding="utf-8") as f:
            f.write("<p>x</p>")
        add = ["proto", "add", "--product", "bk", "--feature", "Checkout", "--file", html]
        self.ok("project", "add", "core", "--product", "bk", "--kind", "build", "--name", "Core")
        self.ok(*add, "--no-project")
        self.ok(*add)
        self.ok("proto", "link", "bk-checkout", "--project", "core")
        self.assertIn("factory proto link bk-checkout --no-project", self.fails(*add, "--no-project"))
        self.ok("proto", "link", "bk-checkout", "--no-project")
        shown = self.ok("proto", "show", "bk-checkout")
        self.assertEqual((shown["project"], shown["no_project"]), (None, True))

    def test_build_plan(self):
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS", "--feat", "FEAT-1")
        self.ok("plan", "phase", "ds", "A", "--total", "4", "--start", "2026-10-01", "--due", "2026-10-10")
        self.ok("plan", "phase", "ds", "B", "--total", "6", "--start", "2026-10-11", "--due", "2026-10-20")
        ph = self.ok("plan", "units", "ds", "A", "--merged", "3", "--in-pr", "1")
        self.assertEqual((ph["merged"], ph["inPR"], ph["blocked"]), (3, 1, 0))
        self.ok("plan", "scope", "ds", "Before the flip", "A")
        self.ok("plan", "added", "ds", "2")
        p = store.find_project("ds")
        self.assertEqual(p["scopes"], [["Before the flip", ["A"]]])
        self.assertEqual(p["added"], 2)
        self.assertEqual(p["history"][datetime.now(timezone.utc).date().isoformat()], [10, 3])
        self.assertIn("more than the phase total", self.fails("plan", "units", "ds", "A", "--merged", "5"))
        self.assertIn("no phase", self.fails("plan", "scope", "ds", "X", "Z"))
        self.assertIn("bad date", self.fails("plan", "phase", "ds", "C", "--total", "1", "--start", "nope", "--due", "x"))
        self.assertIn("less than the units", self.fails("plan", "phase", "ds", "A", "--total", "2", "--start", "2026-10-01", "--due", "2026-10-10"))
        self.assertIn("bad count", self.fails("plan", "units", "ds", "A", "--merged", "\u00b2"))
        self.assertIn("at least one phase", self.fails("plan", "scope", "ds", "S", ","))
        self.ok("plan", "phase", "ds", "Z", "--total", "0", "--start", "2026-10-21", "--due", "2026-10-25")
        self.assertIn("holds 0 units", self.fails("plan", "scope", "ds", "Later", "Z"))
        self.ok("plan", "phase", "ds", "P0", "--total", "1", "--start", "2026-09-20", "--due", "2026-09-30")
        self.assertEqual([x["name"] for x in store.find_project("ds")["phases"]], ["P0", "A", "B", "Z"])

    def test_plan_rename(self):
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        self.ok("plan", "phase", "ds", "A", "--total", "4", "--start", "2026-10-01", "--due", "2026-10-10")
        self.ok("plan", "phase", "ds", "B", "--total", "6", "--start", "2026-10-11", "--due", "2026-10-20")
        self.ok("plan", "scope", "ds", "Scope1", "A")
        self.ok("plan", "scope", "ds", "Scope2", "A, B")

        # failure cases
        self.assertIn("no project 'nope'", self.fails("plan", "rename", "nope", "A", "Alpha"))
        self.ok("project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Loop")
        self.assertIn("not build", self.fails("plan", "rename", "lp", "A", "Alpha"))
        self.assertIn("no phase 'X'", self.fails("plan", "rename", "ds", "X", "Alpha"))
        self.assertIn("empty", self.fails("plan", "rename", "ds", "A", "   "))
        self.assertIn("same as old", self.fails("plan", "rename", "ds", "A", " A "))
        self.assertIn("no phase 'X'", self.fails("plan", "rename", "ds", "X", "X"))
        self.assertIn("comma", self.fails("plan", "rename", "ds", "A", "A,C"))
        self.assertIn("comma", self.fails("plan", "phase", "ds", "A,C", "--total", "1", "--start", "2026-10-01", "--due", "2026-10-02"))
        self.assertIn("already exists", self.fails("plan", "rename", "ds", "A", "B"))

        # success with --json
        ph = self.ok("plan", "rename", "ds", "A", " Alpha ")  # stripped, as `plan scope` strips
        self.assertEqual(ph["name"], "Alpha")
        self.assertEqual(ph["total"], 4)
        p = store.find_project("ds")
        self.assertEqual([x["name"] for x in p["phases"]], ["Alpha", "B"])
        self.assertEqual(p["scopes"], [["Scope1", ["Alpha"]], ["Scope2", ["Alpha", "B"]]])

        # success without --json (text output)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["plan", "rename", "ds", "B", "Beta"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "ok: ds renamed phase B to Beta")
        self.assertEqual([x["name"] for x in store.find_project("ds")["phases"]], ["Alpha", "Beta"])

    def test_plan_remove(self):
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        self.ok("plan", "phase", "ds", "A", "--total", "4", "--start", "2026-10-01", "--due", "2026-10-10")
        self.ok("plan", "phase", "ds", "B", "--total", "6", "--start", "2026-10-11", "--due", "2026-10-20")
        self.ok("plan", "phase", "ds", "C", "--total", "2", "--start", "2026-10-21", "--due", "2026-10-25")
        self.ok("plan", "phase", "ds", "Z", "--total", "0", "--start", "2026-10-26", "--due", "2026-10-30")
        self.ok("plan", "units", "ds", "A", "--merged", "3")
        self.ok("plan", "scope", "ds", "ScopeA", "A")
        self.ok("plan", "scope", "ds", "ScopeAB", "A, B")
        self.ok("plan", "scope", "ds", "ScopeBZ", "B, Z")
        self.ok("plan", "phase", "ds", "W", "--total", "1", "--start", "2026-10-26", "--due", "2026-10-30")
        self.ok("plan", "scope", "ds", "ScopeW", "W")
        self.ok("plan", "phase", "ds", "W", "--total", "0", "--start", "2026-10-26", "--due", "2026-10-30")
        today = datetime.now(timezone.utc).date().isoformat()

        self.assertIn("no project 'nope'", self.fails("plan", "remove", "nope", "A"))
        self.ok("project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Loop")
        self.assertIn("not build", self.fails("plan", "remove", "lp", "A"))
        self.assertIn("no phase 'X'", self.fails("plan", "remove", "ds", "X"))
        before = store.find_project("ds")
        self.assertIn("3 merged units", self.fails("plan", "remove", "ds", "A"))
        self.assertIn("named in scopes: 'ScopeAB', 'ScopeBZ' (use --force)", self.fails("plan", "remove", "ds", "B"))
        self.assertEqual(store.find_project("ds"), before)  # a refused remove changes nothing

        self.assertEqual(self.ok("plan", "remove", "ds", "C")["name"], "C")
        p = store.find_project("ds")
        self.assertEqual([x["name"] for x in p["phases"]], ["A", "B", "Z", "W"])
        self.assertEqual(p["history"][today], [10, 3])

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["plan", "remove", "ds", "B", "--force"]), 0)
        self.assertEqual(out.getvalue().strip(), "ok: ds removed phase B")
        p = store.find_project("ds")
        self.assertEqual([x["name"] for x in p["phases"]], ["A", "Z", "W"])
        # ScopeBZ is left with Z alone, 0 units, so it goes; ScopeW (0 units, never named B) is not touched
        self.assertEqual(p["scopes"], [["ScopeA", ["A"]], ["ScopeAB", ["A"]], ["ScopeW", ["W"]]])
        self.assertEqual(p["history"][today], [4, 3])

        # issue #2's case: a duplicate phase that holds merged units goes with --force, and its units with it
        self.ok("plan", "remove", "ds", "A", "--force")
        p = store.find_project("ds")
        self.assertEqual(p["scopes"], [["ScopeW", ["W"]]])
        self.assertEqual(p["history"][today], [0, 0])

    def test_project_rules(self):
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        self.assertIn("already exists", self.fails("project", "add", "ds", "--product", "bk", "--kind", "loop", "--name", "x"))
        self.assertIn("no product", self.fails("project", "add", "x", "--product", "nope", "--kind", "run", "--name", "x"))
        self.assertIn("bad project id", self.fails("project", "add", "Bad/Id", "--product", "bk", "--kind", "run", "--name", "x"))
        self.assertIn("not loop", self.fails("loop", "start", "ds", "x"))
        p = self.ok("project", "set", "ds", "--next", "one", "--next", "two", "--pr", "12", "--pr", "a/b#3", "--match", "acme-ds/")
        self.assertEqual((p["next"], p["prs"], p["match"]), (["one", "two"], ["o/r#12", "a/b#3"], ["acme-ds/"]))
        self.assertEqual(self.ok("project", "set", "ds", "--pr", "o/r#0012")["prs"], ["o/r#12"])
        for bad in ("abc", "a#b#c", "#5", "../x#1"):
            self.assertIn("bad PR reference", self.fails("project", "set", "ds", "--pr", bad))
        self.assertEqual([x["id"] for x in self.ok("project", "list")], ["ds"])

    def test_project_park_and_unpark(self):
        from factory import build
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        self.ok("plan", "phase", "ds", "Build", "--total", "2", "--start", "2026-10-01", "--due", "2026-10-10")
        self.assertIn("--park needs a reason", self.fails("project", "set", "ds", "--park", ""))
        self.assertIn("--park needs a reason", self.fails("project", "set", "ds", "--park", "   "))
        p = self.ok("project", "set", "ds", "--park", "Waiting on translation budget")
        self.assertEqual(p["parked"]["reason"], "Waiting on translation budget")
        self.assertTrue(p["parked"]["at"])
        self.assertIn("cannot pass both", self.fails("project", "set", "ds", "--park", "x", "--unpark"))
        d = build.project_data(store.find_project("ds"), store.products()["bk"], date(2026, 10, 5), [])
        self.assertEqual(d["parked"], p["parked"])
        first_at = p["parked"]["at"]
        p = self.ok("project", "set", "ds", "--park", "New reason")  # editing the reason keeps the park date
        self.assertEqual((p["parked"]["reason"], p["parked"]["at"]), ("New reason", first_at))
        p = self.ok("project", "set", "ds", "--unpark")
        self.assertNotIn("parked", p)
        self.ok("project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "LP")
        self.assertIn("only build projects can be parked", self.fails("project", "set", "lp", "--park", "x"))
        self.ok("project", "set", "ds", "--park", "x")
        self.ok("project", "close", "ds")
        self.assertNotIn("parked", store.find_project("ds"))  # close clears the mark
        self.assertIn("reopen it before parking", self.fails("project", "set", "ds", "--park", "x"))
        self.assertIsNone(build.project_data(store.find_project("ds"), store.products()["bk"], date(2026, 10, 5), [])["parked"])

    def test_loop(self):
        self.ok("project", "add", "rev", "--product", "bk", "--kind", "loop", "--name", "Revenue")
        self.assertIn("baseline first", self.fails("loop", "record", "rev", "x", "--value", "1", "--kept"))
        for bad in ("nan", "inf", "1e999", "x"):
            self.assertIn("bad number", self.fails("loop", "meta", "rev", "--baseline", bad))
        self.assertIn("must be above", self.fails("loop", "meta", "rev", "--baseline", "3", "--target", "3"))
        self.assertIn("must be above", self.fails("loop", "meta", "rev", "--baseline", "200", "--target", "100"))
        self.ok("loop", "meta", "rev", "--metric", "Revenue per 1k", "--unit", "€", "--baseline", "2.71", "--target", "3.5")
        self.ok("loop", "start", "rev", "Bigger CTA")
        self.ok("loop", "record", "rev", "Bigger CTA", "--value", "2.69", "--discarded")
        p = store.find_project("rev")
        self.assertEqual(p["exps"][0], ["Baseline", 2.71, 1])
        self.assertEqual(p["exps"][1][:3], ["Bigger CTA", 2.69, 0])
        self.assertIsNone(p["running"])

    def test_update(self):
        self.ok("project", "add", "rev", "--product", "bk", "--kind", "loop", "--name", "Revenue")
        row = self.ok("update", "rev", "--health", "at-risk", "--agent", "3K15", "Slipped two days")
        self.assertEqual(row["health"], "atRisk")
        self.assertEqual(store.read_lines("updates/rev.jsonl")[0]["text"], "Slipped two days")
        self.assertEqual(store.find_project("rev")["lastActive"], row["at"])

    def test_inbox_round_trip(self):
        self.ok("project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Loop")
        self.assertIn("not on the page yet", self.fails("ask", "--project", "lp", "--kind", "action", "--title", "x"))
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")  # no plan yet: shown
        item = self.ok("ask", "--project", "ds", "--kind", "urgent", "--title", "Which price?", "--option", "a=Higher",
                       "--option", "b=Store", "--reco", "b", "--why", "Money", "--from", "2O11")
        self.assertEqual(item["id"], "d1")
        action = self.ok("ask", "--project", "ds", "--kind", "action", "--title", "Rotate key")
        self.assertEqual(action["options"], [["done", "Done"], ["blocked", "Blocked"]])
        self.assertIn("not an option", self.fails("ask", "--project", "ds", "--kind", "urgent", "--title", "x",
                                                  "--option", "a=1", "--option", "b=2", "--reco", "c"))
        self.assertEqual(self.ok("answers"), [])
        self.assertEqual(serve.save_answers({"d1": {"choice": "z"}})[0], 400)
        self.assertEqual(serve.save_answers({"nope": {"choice": "a"}})[0], 404)
        self.assertEqual(serve.save_answers({"d1": {"choice": "a", "note": "x" * 5000}})[0], 400)
        code, body = serve.save_answers({"d1": {"choice": "a", "note": "go"}})
        self.assertEqual((code, body["d1"]["choice"]), (200, "a"))
        got = self.ok("answers")
        self.assertEqual([(x["id"], x["choiceLabel"], x["note"]) for x in got], [("d1", "Higher", "go")])
        self.assertEqual(self.ok("answers", "--since", got[0]["at"]), [])
        self.assertEqual(len(self.ok("answers", "--since", "2000-01-01T00:00:00+02:00")), 1)
        self.assertIn("bad time", self.fails("answers", "--since", "yesterday"))
        self.assertIn("--wait", self.fails("answers", "--wait", "nan"))
        self.ok("resolve", "d1")
        self.assertEqual(self.ok("answers"), [])
        box = store.read("inbox.json", {})
        self.assertEqual(box["resolved"][0]["answer"]["choice"], "a")
        self.assertIn("no open inbox item", self.fails("resolve", "d1"))

    def test_answers_filters(self):
        self.ok("project", "add", "bk-b", "--product", "bk", "--kind", "build", "--name", "Build")
        self.ok("plan", "phase", "bk-b", "A", "--total", "1", "--start", "2026-10-01", "--due", "2026-10-10")
        item1 = self.ok("ask", "--project", "bk-b", "--kind", "urgent", "--title", "First question?",
                        "--option", "a=Option A", "--option", "b=Option B", "--from", "ag1")
        self.assertEqual(item1["id"], "d1")
        item2 = self.ok("ask", "--project", "bk-b", "--kind", "urgent", "--title", "Second question?",
                        "--option", "a=Yes", "--option", "b=No", "--from", "ag2")
        self.assertEqual(item2["id"], "d2")

        # Answer d1 only; d2 remains unanswered
        code, _ = serve.save_answers({"d1": {"choice": "a", "note": "ok"}})
        self.assertEqual(code, 200)

        # (a) --id d2 with d1 answered and d2 unanswered: wait with a tiny timeout returns nothing
        self.assertEqual(self.ok("answers", "--id", "d2", "--wait", "0.05"), [])
        self.assertEqual(self.ok("answers", "--id", "d2"), [])

        # (b) d2 answered: returns d2 only
        code, _ = serve.save_answers({"d2": {"choice": "b", "note": "sure"}})
        self.assertEqual(code, 200)
        got_d2 = self.ok("answers", "--id", "d2")
        self.assertEqual([x["id"] for x in got_d2], ["d2"])
        self.assertEqual(got_d2[0]["choice"], "b")

        # Repeatable --id filter: both d1 and d2
        got_both = self.ok("answers", "--id", "d1", "--id", "d2")
        self.assertEqual([x["id"] for x in got_both], ["d1", "d2"])

        # (c) --from x filters by agent
        self.assertEqual([x["id"] for x in self.ok("answers", "--from", "ag1")], ["d1"])
        self.assertEqual([x["id"] for x in self.ok("answers", "--from", "ag2")], ["d2"])
        # Also test with handle "x" directly in inbox
        store.add_ask_item("bk-b", "urgent", "Third question?", "Short", "ctx", [["a", "A"], ["b", "B"]],
                           "a", "why", "x", "thread-1")
        code, _ = serve.save_answers({"d3": {"choice": "a", "note": "from-x"}})
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in self.ok("answers", "--from", "x")], ["d3"])

        # (d) no filter keeps the old behaviour
        all_answers = self.ok("answers")
        self.assertEqual([x["id"] for x in all_answers], ["d1", "d2", "d3"])

        # Both --id and --from filters together
        self.assertEqual([x["id"] for x in self.ok("answers", "--id", "d1", "--from", "ag1")], ["d1"])
        self.assertEqual(self.ok("answers", "--id", "d1", "--from", "ag2"), [])

        # unknown or resolved ids fail at once instead of waiting out the timeout
        self.assertIn("no open inbox item", self.fails("answers", "--id", "d99", "--wait", "60"))
        self.ok("resolve", "d1")
        self.assertIn("already resolved", self.fails("answers", "--id", "d1", "--wait", "60"))

    def test_resolve_with_corrupt_relay_json_warns_and_succeeds(self):
        self.ok("project", "add", "bk-b", "--product", "bk", "--kind", "build", "--name", "Build")
        self.ok("plan", "phase", "bk-b", "A", "--total", "1", "--start", "2026-10-01", "--due", "2026-10-10")
        self.ok("ask", "--project", "bk-b", "--kind", "urgent", "--title", "Corrupt relay test",
                "--option", "a=Yes", "--option", "b=No")
        # Corrupt relay.json
        store.write_text("relay.json", "{corrupt-json")

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["resolve", "d1"])

        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("ok: resolved d1", out.getvalue())
        self.assertIn("warning: cannot update relay outbox:", err.getvalue())

        box = store.read("inbox.json", {})
        self.assertEqual(len(box["items"]), 0)
        self.assertEqual(box["resolved"][0]["id"], "d1")

    def test_agent_set(self):
        self.ok("project", "add", "bk-run", "--product", "bk", "--kind", "run", "--name", "Run")
        a = self.ok("agent", "set", "4H01", "--who", "Triage bot", "--provider", "LiteLLM", "--project", "bk-run", "--state", "running")
        self.assertEqual((a["product"], a["state"]), ("bk", "running"))
        self.assertEqual(self.ok("agent", "set", "4H01", "--state", "done")["who"], "Triage bot")
        self.assertIn("needs --project", self.fails("agent", "set", "5X01", "--who", "x"))
        self.assertIn("bad agent handle", self.fails("agent", "set", "no way", "--product", "bk"))

    def test_agent_assign(self):
        self.ok("project", "add", "bk-run", "--product", "bk", "--kind", "run", "--name", "Run")
        self.assertEqual(self.ok("agent", "assign", "bk-run", "--thread", "t1")["project"], "bk-run")
        self.assertEqual(store.thread_links(), {"t1": "bk-run"})
        self.assertIn("no project 'nope'", self.fails("agent", "assign", "nope", "--thread", "t1"))
        self.assertEqual(self.ok("agent", "assign", "bk-run", "--thread", "t1", "--clear")["project"], None)
        self.assertEqual(store.thread_links(), {})
        self.assertIn("not linked to 'bk-run'", self.fails("agent", "assign", "bk-run", "--thread", "t1", "--clear"))
        # --clear needs the link, not the project: a link to a removed project can still be cleared
        with store.lock():
            store.set_thread_link("t2", "removed")
        self.assertEqual(self.ok("agent", "assign", "removed", "--thread", "t2", "--clear")["project"], None)

    def test_key_file(self):
        k = store.key()
        self.assertEqual(os.stat(store.path(".key")).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(store.home()).st_mode & 0o777, 0o700)
        self.assertEqual(store.key(), k)
        with open(store.path(".key"), "w") as f:
            f.write("  \n")
        self.assertTrue(len(store.key()) > 20)  # an empty key file is replaced, never accepted

    def test_file_mode_0600(self):
        self.assertEqual(os.stat(store.path("products.json")).st_mode & 0o777, 0o600)

    def test_build_skipped(self):
        fake = ("/tmp/factory.html", {"written": False, "builtAt": "2026-10-27T12:00:00Z",
                                      "projects": [], "agents": [], "warnings": []})
        with mock.patch("factory.build.build", return_value=fake):
            code, obj, _ = run("build")
            self.assertFalse(obj["written"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["build"])
            self.assertTrue(out.getvalue().startswith("skipped:"))

    def test_corrupt_state_is_one_line(self):
        with open(store.path("inbox.json"), "w") as f:
            f.write("{broken")
        self.assertIn("not valid JSON", self.fails("answers"))

    def test_ds_notes_import(self):
        self.ok("project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS")
        notes, done = os.path.join(self.tmp.name, "n.json"), os.path.join(self.tmp.name, "d.json")
        with open(notes, "w") as f:
            json.dump({"decisions": [{"id": "d26", "title": "T", "context": "C", "options": [["a", "A"], ["b", "B"]],
                                      "reco": "a", "why": "Appliqué par défaut."},
                                     {"id": "d27", "title": "T2", "options": [["a", "A"], ["b", "B"]], "reco": "b", "why": ""}],
                       "actions": [{"id": "a09", "title": "Act"}, {"id": "a10", "title": "Act2"}]}, f)
        with open(done, "w") as f:
            json.dump({"a10": {"choice": "done"}}, f)
        got = self.ok("import", "ds-notes", "--notes", notes, "--answered", done)
        self.assertEqual(got["added"], ["ds-d26", "ds-d27", "ds-a09"])
        kinds = {x["id"]: x["kind"] for x in store.read("inbox.json", {})["items"]}
        self.assertEqual(kinds, {"ds-d26": "applied", "ds-d27": "urgent", "ds-a09": "action"})
        self.assertEqual(self.ok("import", "ds-notes", "--notes", notes, "--answered", done)["added"], [])
        # without flags, the paths come from kit.notes / kit.answered
        notes2 = os.path.join(self.tmp.name, "n2.json")
        with open(notes2, "w") as f:
            json.dump({"decisions": [], "actions": [{"id": "a11", "title": "New"}, {"id": "a12", "title": "Done"}]}, f)
        with open(done, "w") as f:
            json.dump({"a12": {"choice": "done"}}, f)
        self.ok("config", "set", "kit.notes", notes2)
        self.ok("config", "set", "kit.answered", done)
        self.assertEqual(self.ok("import", "ds-notes")["added"], ["ds-a11"])


class RunLaneTest(unittest.TestCase):
    def test_intake_vs_closed(self):
        issues = [
            {"number": 1, "title": "old open", "createdAt": "2026-09-01T00:00:00Z", "closedAt": None, "state": "OPEN"},
            {"number": 2, "title": "old, closed in window", "createdAt": "2026-09-02T00:00:00Z", "closedAt": "2026-10-20T00:00:00Z", "state": "CLOSED"},
            {"number": 3, "title": "old, closed before", "createdAt": "2026-09-03T00:00:00Z", "closedAt": "2026-10-01T00:00:00Z", "state": "CLOSED"},
            {"number": 4, "title": "new open", "createdAt": "2026-10-25T00:00:00Z", "closedAt": None, "state": "OPEN"},
        ]
        with mock.patch.object(sources, "gh_json", return_value=issues):
            daily, items = sources.run_lane({"repos": ["o/r"], "run_labels": ["bug"]}, date(2026, 10, 27))
        self.assertEqual(len(daily), 14)
        self.assertEqual(daily[0], [2, 0])      # 2026-10-14: issues 1 and 2 open
        self.assertEqual(daily[6], [2, 1])      # 2026-10-20: issue 2 closed
        self.assertEqual(daily[-1], [3, 1])     # issue 4 came in
        self.assertEqual([i[0] for i in items], ["#1", "#4"])

    def test_unit_status(self):
        u = lambda k: {"kitStatus": k}  # noqa: E731
        self.assertEqual(ds_kit.unit_status(u("merged (pr #1081, `e8570d68`)"), []), "merged")
        self.assertEqual(ds_kit.unit_status(u("done (answered 2026-10-11)"), []), "merged")
        self.assertEqual(ds_kit.unit_status(u("in review"), []), "in-pr")
        self.assertEqual(ds_kit.unit_status(u("todo"), [{"state": "OPEN"}]), "in-pr")

    def test_kit_history_dates_a_unit_by_the_commit_that_marked_it_merged(self):
        row = lambda st: f"| BASELINE | x | t | 0 | W4 | a | b | c | d | e | {st} |"  # noqa: E731
        cells = {"a1": row("todo"), "b2": row("done (re-capture scheduled 2026-11-09)"), "c3": row("done (again)")}
        text = lambda sha: "## Catalogue\n" + cells[sha] + "\n"  # noqa: E731
        log = "a1 2026-11-01T10:00:00+01:00\nb2 2026-11-08T18:35:00+01:00\nc3 2026-11-10T09:00:00+01:00"
        with mock.patch.object(ds_kit, "kit_repo", return_value="/r"), mock.patch.object(ds_kit, "kit_ref", return_value="ref"), \
                mock.patch.object(sources, "run", return_value=log), \
                mock.patch.object(ds_kit, "show", side_effect=lambda path, sha: text(sha)):
            hist, done_on = ds_kit.kit_history()
        self.assertEqual(hist, [("2026-11-01", 1), ("2026-11-08", 1), ("2026-11-10", 1)])
        # the commit day, not the planned date inside the cell
        self.assertEqual(done_on, {"BASELINE": "2026-11-08"})

    def test_kit_history_forgets_a_reverted_merged_mark(self):
        row = lambda st: f"| X9 | x | t | 0 | W1 | a | b | c | d | e | {st} |"  # noqa: E731
        cells = {"a1": row("done"), "b2": row("in progress"), "c3": row("done")}
        log = "a1 2026-11-08T18:35:00+01:00\nb2 2026-11-08T18:42:00+01:00\nc3 2026-11-12T09:00:00+01:00"
        with mock.patch.object(ds_kit, "kit_repo", return_value="/r"), mock.patch.object(ds_kit, "kit_ref", return_value="ref"), \
                mock.patch.object(sources, "run", return_value=log), \
                mock.patch.object(ds_kit, "show", side_effect=lambda path, sha: "## Catalogue\n" + cells[sha] + "\n"):
            self.assertEqual(ds_kit.kit_history()[1], {"X9": "2026-11-12"})

    def test_ci_state(self):
        self.assertEqual(sources.ci_of([]), "none")
        self.assertEqual(sources.ci_of([{"status": "COMPLETED", "conclusion": "SUCCESS"}]), "pass")
        self.assertEqual(sources.ci_of([{"status": "IN_PROGRESS", "conclusion": ""}]), "run")
        self.assertEqual(sources.ci_of([{"status": "COMPLETED", "conclusion": "FAILURE"}, {"state": "PENDING"}]), "fail")

    def test_week_dates(self):
        self.assertEqual(ds_kit.week_dates("W1"), (date(2026, 10, 12), date(2026, 10, 23)))  # FAST-TRACK Phase 0
        self.assertEqual(ds_kit.week_dates("W5"), (date(2026, 10, 26), date(2026, 10, 30)))
        self.assertEqual(ds_kit.week_dates("end W18")[0], date(2027, 1, 25))
        self.assertEqual(ds_kit.week_dates("W6 (moved by M1)")[0], date(2026, 11, 2))
        self.assertIsNone(ds_kit.week_dates("conditional"))


class DevCheckoutGuardTest(unittest.TestCase):
    def test_guard_fires_in_dev_checkout_without_factory_home(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ.pop("FACTORY_HOME", None)
            with mock.patch("factory.store.LIVE_PATH", "/nonexistent/live/path"):
                with self.assertRaises(store.FactoryError) as cm:
                    store.home()
                want = (
                    "this is a development checkout: set FACTORY_HOME "
                    "(e.g. export FACTORY_HOME=$(mktemp -d)); "
                    "set FACTORY_HOME=~/.factory explicitly to use the live state"
                )
                self.assertEqual(str(cm.exception), want)

                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["product", "list"])
                self.assertEqual(code, 1)
                self.assertEqual(err.getvalue().strip(), f"factory: error: {want}")

    def test_guard_passes_with_explicit_factory_home(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                with mock.patch("factory.store.LIVE_PATH", "/nonexistent/live/path"):
                    self.assertEqual(store.home(), d)

        with mock.patch.dict(os.environ, {"FACTORY_HOME": "~/.factory"}):
            with mock.patch("factory.store.LIVE_PATH", "/nonexistent/live/path"):
                self.assertEqual(store.home(), os.path.expanduser("~/.factory"))

    def test_guard_passes_when_under_live_path(self):
        pkg_dir = os.path.dirname(os.path.dirname(os.path.realpath(store.__file__)))
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ.pop("FACTORY_HOME", None)
            with mock.patch("factory.store.LIVE_PATH", pkg_dir):
                self.assertEqual(store.home(), os.path.expanduser("~/.factory"))

    def test_guard_refuses_worktree_inside_live_path(self):
        pkg_dir = os.path.dirname(os.path.dirname(os.path.realpath(store.__file__)))
        parent_dir = os.path.dirname(pkg_dir)
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ.pop("FACTORY_HOME", None)
            with mock.patch("factory.store.LIVE_PATH", parent_dir):
                with self.assertRaises(store.FactoryError):
                    store.home()


class TokensCostCliTest(unittest.TestCase):
    def test_tokens_cost_table_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            mock_projects = [
                {
                    "id": "proj-auth",
                    "name": "Auth Service",
                    "kind": "build",
                    "prs": ["repo#101"],
                    "phases": [{"name": "P1", "merged": 1, "total": 2, "prs": [["repo#101", 1]]}],
                }
            ]
            mock_cost_data = {
                "summary": {
                    "totalTokens": 1000000,
                    "totalTokensFormatted": "1.0M",
                    "totalCostUsd": 10.0,
                    "totalCostEur": 9.2,
                    "totalMergedPrs": 1,
                    "totalCompletedUnits": 1,
                    "totalCompletedGoals": 1,
                    "costPerMergedPr": 10.0,
                    "costPerUnit": 10.0,
                    "costPerGoal": 10.0,
                    "eurUsdRate": 0.92,
                },
                "projects": [
                    {
                        "id": "proj-auth",
                        "name": "Auth Service",
                        "units": "1 / 2",
                        "completedUnits": 1,
                        "totalUnits": 2,
                        "prs": 1,
                        "mergedPrs": 1,
                        "tokens": 1000000,
                        "tokensFormatted": "1.0M",
                        "costUsd": 10.0,
                        "costEur": 9.2,
                        "costPr": 10.0,
                        "costUnit": 10.0,
                        "costGoal": 10.0,
                        "costPerMergedPr": 10.0,
                        "costPerUnit": 10.0,
                        "costPerGoal": 10.0,
                        "completedGoals": 1,
                    }
                ],
            }
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}), \
                 mock.patch("factory.store.projects", return_value=mock_projects), \
                 mock.patch("factory.tokens.compute_project_costs", return_value=mock_cost_data):
                # Table output
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["tokens", "cost"])
                self.assertEqual(code, 0)
                out = buf.getvalue()
                self.assertIn("proj-auth", out)
                self.assertIn("1 / 2", out)
                self.assertIn("$10.00", out)

                # JSON output
                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    code = cli.main(["tokens", "cost", "--json"])
                self.assertEqual(code, 0)
                parsed = json.loads(buf_json.getvalue())
                self.assertIn("summary", parsed)
                self.assertEqual(parsed["summary"]["totalCostUsd"], 10.0)

                # Metrics alias
                buf_metrics = io.StringIO()
                with contextlib.redirect_stdout(buf_metrics):
                    code = cli.main(["metrics", "cost", "--json"])
                self.assertEqual(code, 0)
                parsed_metrics = json.loads(buf_metrics.getvalue())
                self.assertEqual(parsed_metrics["summary"]["totalTokens"], 1000000)

    def test_tokens_cost_filter_project_not_found(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}), \
                 mock.patch("factory.store.projects", return_value=[]):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["tokens", "cost", "--project", "nonexistent"])
                self.assertEqual(code, 1)
                self.assertIn("project 'nonexistent' not found", err.getvalue())

    def test_cost_prs_table_and_json_and_filters(self):
        with tempfile.TemporaryDirectory() as d:
            mock_projects = [
                {"id": "acme-web", "product": "acme", "name": "Acme Web", "kind": "build", "prs": [], "phases": []},
            ]
            mock_pr_data = {
                "summary": {
                    "window": "7d",
                    "totalUsd": 12.5,
                    "totalEur": 11.5,
                    "prUsd": 12.5,
                    "builderUsd": 9.0,
                    "reviewerUsd": 3.5,
                    "triageUsd": 0.0,
                    "count": 3,
                    "prCount": 2,
                    "costedPrCount": 1,
                    "partialPrCount": 0,
                    "unknownPrCount": 1,
                    "linkedSessionsUsd": 14.0,
                    "outsideListUsd": 1.5,
                    "allUsd": 20.0,
                    "linkedUsd": 12.5,
                    "unattributedUsd": 7.5,
                    "issueCount": 1,
                    "rolledUpIssueCount": 1,
                    "avgUsd": 12.5,
                    "tokens": {"in": 1000, "out": 500, "cache": 0, "cache_write": 0, "total": 1500},
                    "eurUsdRate": 0.92,
                    "truncated": False,
                },
                "projects": [
                    {
                        "id": "acme-web", "name": "Acme Web", "product": "acme",
                        "totalUsd": 12.5, "totalEur": 11.5, "prUsd": 12.5, "projectSpendUsd": 20.0, "partialPrCount": 0,
                        "builderUsd": 9.0, "reviewerUsd": 3.5, "triageUsd": 0.0,
                        "count": 3, "prCount": 2, "costedPrCount": 1, "unknownPrCount": 1,
                        "issueCount": 1, "rolledUpIssueCount": 1, "avgUsd": 12.5,
                    }
                ],
                "rows": [
                    {
                        "id": "pr-acme/acme-web-142", "repo": "acme/acme-web", "number": 142,
                        "kind": "pr", "title": "feat: PKCE rotation", "project": "acme-web",
                        "product": "acme", "closedAt": "2026-12-01T10:00:00Z", "mergedAt": "2026-12-01T10:00:00Z",
                        "sessions": [], "roleUsd": {"builder": 9.0, "reviewer": 3.5, "triage": 0.0},
                        "modelUsd": {"claude-sonnet-4-6": 12.5}, "totalUsd": 12.5, "totalEur": 11.5,
                        "tokens": {"in": 1000, "out": 500, "cache": 0, "cache_write": 0, "total": 1500},
                        "linkedBy": "t3", "unknown": False, "inclPr": None, "rolledUp": False,
                        "partial": True, "unpricedSessions": 2, "shared": True,
                        "reason": "no telemetry",
                    },
                    {
                        "id": "issue-acme/acme-web-88", "repo": "acme/acme-web", "number": 88,
                        "kind": "issue", "title": "Session logout bug", "project": "acme-web",
                        "product": "acme", "closedAt": "2026-12-01T10:00:00Z", "mergedAt": None,
                        "sessions": [], "roleUsd": {"builder": 9.0, "reviewer": 3.5, "triage": 0.0},
                        "modelUsd": {"claude-sonnet-4-6": 12.5}, "totalUsd": 12.5, "totalEur": 11.5,
                        "tokens": {"in": 1000, "out": 500, "cache": 0, "cache_write": 0, "total": 1500},
                        "linkedBy": "t3", "unknown": False, "inclPr": "acme/acme-web#142", "rolledUp": True,
                        "partial": False, "unpricedSessions": 0, "shared": False, "reason": None,
                    },
                    {
                        "id": "pr-acme/acme-web-143", "repo": "acme/acme-web", "number": 143,
                        "kind": "pr", "title": "docs: typo", "project": "acme-web",
                        "product": "acme", "closedAt": "2026-11-30T10:00:00Z", "mergedAt": "2026-11-30T10:00:00Z",
                        "sessions": [], "roleUsd": {"builder": 0.0, "reviewer": 0.0, "triage": 0.0},
                        "modelUsd": {}, "totalUsd": None, "totalEur": None,
                        "tokens": {"in": 0, "out": 0, "cache": 0, "cache_write": 0, "total": 0},
                        "linkedBy": None, "unknown": True, "inclPr": None, "rolledUp": False,
                        "reason": "no linked session",
                    },
                ],
            }
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}), \
                 mock.patch("factory.store.projects", return_value=mock_projects), \
                 mock.patch("factory.store.products", return_value={"acme": {"name": "Acme", "repos": ["acme/acme-web"]}}), \
                 mock.patch("factory.tokens.compute_pr_costs", return_value=mock_pr_data) as cp:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["cost", "prs", "--window", "7d", "--project", "acme-web"])
                self.assertEqual(code, 0)
                out = buf.getvalue()
                self.assertIn("Cost per PR & issue (7d)", out)
                self.assertIn("incl. acme/acme-web#142", out)
                self.assertIn("partial (no telemetry) shared", out)
                self.assertIn("unattributed $7.50", out)
                self.assertIn("cost unknown (no linked session)", out)
                self.assertIn("outside the list $1.50", out)
                self.assertIn("Spend in window, all projects", out)
                self.assertEqual(cp.call_args.kwargs["window"], "7d")
                self.assertEqual(cp.call_args.kwargs["project"], "acme-web")

                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    code = cli.main(["cost", "prs", "--window", "7d", "--json"])
                self.assertEqual(code, 0)
                parsed = json.loads(buf_json.getvalue())
                self.assertEqual(parsed["summary"]["costedPrCount"], 1)
                self.assertEqual(len(parsed["rows"]), 3)

                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["cost", "prs", "--project", "nonexistent"])
                self.assertEqual(code, 1)
                self.assertIn("project 'nonexistent' not found", err.getvalue())


class EffortCliTest(unittest.TestCase):
    def test_effort_pool_get_default(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "pool"])
                self.assertEqual(code, 0)
                self.assertIn("12 agents", buf.getvalue())

                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    code = cli.main(["effort", "pool", "--json"])
                self.assertEqual(code, 0)
                data = json.loads(buf_json.getvalue())
                self.assertEqual(data["pool"], 12)
                self.assertIsNone(data["warning"])

    def test_effort_pool_set(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "pool", "16"])
                self.assertEqual(code, 0)
                self.assertIn("ok: agent pool set to 16", buf.getvalue())

                buf_read = io.StringIO()
                with contextlib.redirect_stdout(buf_read):
                    code = cli.main(["effort", "pool"])
                self.assertEqual(code, 0)
                self.assertIn("16 agents", buf_read.getvalue())

    def test_effort_pool_set_with_warning(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "pool", "20"])
                self.assertEqual(code, 0)
                out = buf.getvalue()
                self.assertIn("ok: agent pool set to 20", out)
                self.assertIn("Above 18 agents", out)

                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    code = cli.main(["effort", "pool", "--json"])
                self.assertEqual(code, 0)
                data = json.loads(buf_json.getvalue())
                self.assertEqual(data["pool"], 20)
                self.assertIn("Above 18 agents", data["warning"])

    def test_effort_pool_set_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["effort", "pool", "1"])
                self.assertEqual(code, 1)
                self.assertIn("at least 2 agents", err.getvalue())

                err2 = io.StringIO()
                with contextlib.redirect_stderr(err2):
                    code = cli.main(["effort", "pool", "35"])
                self.assertEqual(code, 1)
                self.assertIn("cannot exceed 30 agents", err2.getvalue())

    def test_effort_level_and_levels(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                # Get default level
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "level", "my-project"])
                self.assertEqual(code, 0)
                self.assertIn("my-project: level 1", buf.getvalue())

                # Set level 3
                buf_set = io.StringIO()
                with contextlib.redirect_stdout(buf_set):
                    code = cli.main(["effort", "level", "my-project", "3"])
                self.assertEqual(code, 0)
                self.assertIn("ok: my-project effort level set to 3", buf_set.getvalue())

                # Verify get returns 3
                buf_get = io.StringIO()
                with contextlib.redirect_stdout(buf_get):
                    code = cli.main(["effort", "level", "my-project"])
                self.assertEqual(code, 0)
                self.assertIn("my-project: level 3", buf_get.getvalue())

                # Set level 0 (paused)
                buf_pause = io.StringIO()
                with contextlib.redirect_stdout(buf_pause):
                    code = cli.main(["effort", "level", "my-project", "0"])
                self.assertEqual(code, 0)
                self.assertIn("ok: my-project paused (level 0)", buf_pause.getvalue())

                # List levels
                buf_list = io.StringIO()
                with contextlib.redirect_stdout(buf_list):
                    code = cli.main(["effort", "levels"])
                self.assertEqual(code, 0)
                self.assertIn("my-project", buf_list.getvalue())

                # Invalid level
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["effort", "level", "my-project", "8"])
                self.assertEqual(code, 1)
                self.assertIn("level must be an integer between 0 and 5", err.getvalue())

    def test_effort_reviewer_and_assign(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                # List reviewers
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "reviewer", "list"])
                self.assertEqual(code, 0)
                self.assertIn("You", buf.getvalue())
                self.assertIn("Alex", buf.getvalue())

                # Add reviewer
                buf_add = io.StringIO()
                with contextlib.redirect_stdout(buf_add):
                    code = cli.main(["effort", "reviewer", "add", "Sam", "--rate", "5"])
                self.assertEqual(code, 0)
                self.assertIn("ok: added reviewer Sam", buf_add.getvalue())

                # Rate update
                buf_rate = io.StringIO()
                with contextlib.redirect_stdout(buf_rate):
                    code = cli.main(["effort", "reviewer", "rate", "sam", "--rate", "7"])
                self.assertEqual(code, 0)
                self.assertIn("ok: reviewer sam capacity set to 7", buf_rate.getvalue())

                # Show current reviewer assignment
                buf_show = io.StringIO()
                with contextlib.redirect_stdout(buf_show):
                    code = cli.main(["effort", "assign", "my-project"])
                self.assertEqual(code, 0)
                self.assertIn("my-project: reviewer you (You)", buf_show.getvalue())

                # Assign reviewer to project
                buf_assign = io.StringIO()
                with contextlib.redirect_stdout(buf_assign):
                    code = cli.main(["effort", "assign", "my-project", "sam"])
                self.assertEqual(code, 0)
                self.assertIn("ok: my-project assigned to reviewer sam", buf_assign.getvalue())

                # Reviewer workload
                buf_workload = io.StringIO()
                with contextlib.redirect_stdout(buf_workload):
                    code = cli.main(["effort", "reviewer", "workload"])
                self.assertEqual(code, 0)
                self.assertIn("REVIEWS/DAY" if "REVIEWS/DAY" in buf_workload.getvalue() else "RATE", buf_workload.getvalue())

                # Remove reviewer
                buf_rm = io.StringIO()
                with contextlib.redirect_stdout(buf_rm):
                    code = cli.main(["effort", "reviewer", "remove", "sam"])
                self.assertEqual(code, 0)
                self.assertIn("ok: removed reviewer sam", buf_rm.getvalue())

                # Removing default reviewer 'you' fails
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["effort", "reviewer", "remove", "you"])
                self.assertEqual(code, 1)
                self.assertIn("cannot remove default reviewer 'you'", err.getvalue())

    def test_effort_allocation_cli(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "allocation"])
                self.assertEqual(code, 0)
                self.assertIn("Pool: 12 agents", buf.getvalue())

    def test_effort_dates_cli(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                # Setup a test project with phases and history
                product_dir = os.path.join(d, "products", "myprod", "projects")
                os.makedirs(product_dir, exist_ok=True)
                proj_data = {
                    "id": "proj-cli",
                    "name": "CLI Project",
                    "product": "myprod",
                    "kind": "build",
                    "total": 10,
                    "merged": 2,
                    "phases": [
                        {"name": "P1", "total": 5, "merged": 2, "start": "2028-05-01", "due": "2028-05-15"},
                        {"name": "P2", "total": 5, "merged": 0, "start": "2028-05-15", "due": "2028-06-01"},
                    ],
                    "history": {
                        "2028-05-01": [10, 1],
                        "2028-05-08": [10, 2],
                    }
                }
                with open(os.path.join(product_dir, "proj-cli.json"), "w") as f:
                    json.dump(proj_data, f)

                # Show all dates table
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "dates"])
                self.assertEqual(code, 0)
                self.assertIn("proj-cli", buf.getvalue())

                # Show single project dates
                buf_single = io.StringIO()
                with contextlib.redirect_stdout(buf_single):
                    code = cli.main(["effort", "dates", "proj-cli"])
                self.assertEqual(code, 0)
                out = buf_single.getvalue()
                self.assertIn("Project: proj-cli", out)
                self.assertIn("Recalculated delivery:", out)
                self.assertIn("PHASE", out)

                # Apply dates without project errors
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli.main(["effort", "dates", "--apply"])
                self.assertEqual(code, 1)
                self.assertIn("project is required with --apply", err.getvalue())

                # Apply dates with project succeeds
                buf_apply = io.StringIO()
                with contextlib.redirect_stdout(buf_apply):
                    code = cli.main(["effort", "dates", "proj-cli", "--apply"])
                self.assertEqual(code, 0)
                self.assertIn("applied recalculated delivery dates to proj-cli", buf_apply.getvalue())

    def test_effort_split_and_allocation_single_project_cli(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                product_dir = os.path.join(d, "products", "myprod", "projects")
                os.makedirs(product_dir, exist_ok=True)
                proj_data = {
                    "id": "proj-split-cli",
                    "name": "Split CLI Project",
                    "product": "myprod",
                    "kind": "build",
                    "total": 10,
                    "merged": 2,
                    "phases": [
                        {"name": "P1", "total": 10, "merged": 2, "due": "2028-09-01"},
                    ],
                }
                with open(os.path.join(product_dir, "proj-split-cli.json"), "w") as f:
                    json.dump(proj_data, f)

                # Show all split table
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["effort", "split"])
                self.assertEqual(code, 0)
                self.assertIn("proj-split-cli", buf.getvalue())
                self.assertIn("Pool:", buf.getvalue())

                # Show single project split
                buf_single = io.StringIO()
                with contextlib.redirect_stdout(buf_single):
                    code = cli.main(["effort", "split", "proj-split-cli"])
                self.assertEqual(code, 0)
                out = buf_single.getvalue()
                self.assertIn("Project:    proj-split-cli", out)
                self.assertIn("Workers:    ", out)

                # Show single project split --json
                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    code = cli.main(["effort", "split", "proj-split-cli", "--json"])
                self.assertEqual(code, 0)
                data = json.loads(buf_json.getvalue())
                self.assertEqual(data["project"], "proj-split-cli")
                self.assertIn("workers", data)
                self.assertIn("eff", data)

                # Single project allocation
                buf_alloc = io.StringIO()
                with contextlib.redirect_stdout(buf_alloc):
                    code = cli.main(["effort", "allocation", "proj-split-cli"])
                self.assertEqual(code, 0)
                self.assertIn("Project:    proj-split-cli", buf_alloc.getvalue())

    def test_uptime_escalate_cli(self):
        from datetime import timedelta
        from factory import assign, config, relay, uptime

        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"FACTORY_HOME": d}):
                config.set_value("uptime.project", "acme-run")
                store.save_project({"id": "acme-run", "product": "acme", "name": "Acme run", "kind": "build",
                                    "phases": [{"name": "Run", "total": 1, "merged": 0}]})
                now = datetime.now(timezone.utc)
                with mock.patch.object(store, "now_iso", return_value=store.iso(now - timedelta(minutes=15))):
                    code, body = uptime.handle_alert({
                        "heartbeat": {"status": 0, "msg": "502", "time": "2026-11-30 12:00:00"},
                        "monitor": {"id": 42, "name": "Acme Web"},
                    })
                self.assertEqual(code, 200)
                with mock.patch.object(store, "now_iso", return_value=store.iso(now - timedelta(minutes=3))):
                    code2, body2 = uptime.handle_alert({
                        "heartbeat": {"status": 0, "msg": "503", "time": "2026-11-30 12:12:00"},
                        "monitor": {"id": 43, "name": "Acme API"},
                    })
                self.assertEqual(code2, 200)

                # --dry-run --json
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                        mock.patch.object(relay, "enqueue_message") as m_enq:
                    exit_code = cli.main(["uptime", "escalate", "--dry-run", "--json"])
                self.assertEqual(exit_code, 0, err.getvalue())
                m_enq.assert_not_called()
                rows = json.loads(out.getvalue())
                self.assertEqual([r["item"] for r in rows], [body["item"], body2["item"]])
                self.assertEqual([r["sent"] for r in rows], [False, False])
                self.assertGreaterEqual(rows[0]["minutes"], 14)
                self.assertLess(rows[1]["minutes"], 10)
                self.assertNotIn("dispatchedAt", store.inbox()["items"][0])

                # --dry-run text output shows "would queue" and "waiting"
                out2, err2 = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2), \
                        mock.patch.object(assign, "dispatcher", return_value="t-disp"):
                    exit_code2 = cli.main(["uptime", "escalate", "--dry-run"])
                self.assertEqual(exit_code2, 0, err2.getvalue())
                lines = out2.getvalue().strip().splitlines()
                self.assertEqual(len(lines), 2)
                self.assertIn("would queue", lines[0])
                self.assertIn("waiting", lines[1])

                # dispatcher offline still exits 0
                out3, err3 = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out3), contextlib.redirect_stderr(err3), \
                        mock.patch.object(assign, "dispatcher", return_value=None):
                    exit_code3 = cli.main(["uptime", "escalate"])
                self.assertEqual(exit_code3, 1, err3.getvalue())
                self.assertIn("dispatcher offline", out3.getvalue())

                # a real send: queued, delivered by send_queued, a warning when no relay webhook is set
                out4, err4 = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out4), contextlib.redirect_stderr(err4), \
                        mock.patch.object(assign, "dispatcher", return_value="t-disp"), \
                        mock.patch.object(relay, "send_queued", return_value={"sent": 0, "webhook": False}) as m_send:
                    exit_code4 = cli.main(["uptime", "escalate"])
                self.assertEqual(exit_code4, 0, err4.getvalue())
                m_send.assert_called_once()
                self.assertIn("queued", out4.getvalue().splitlines()[0])
                self.assertIn("no relay webhook", err4.getvalue())
                self.assertEqual(len([e for e in relay.load_outbox() if e.get("label") == "uptime"]), 1)



if __name__ == "__main__":
    unittest.main()
