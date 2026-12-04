import contextlib
import io
import json
import os
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import autopilot, board, build, cli, config, feature, fixlane, levels, pm, release, serve, skills, sources, store, supervisor, t3, tokens
from tests import datasource_env

NOW = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    data = json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None
    return code, data, err.getvalue()


def _setup_workspace():
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(["product", "set", "acme-web", "--name", "Acme Web", "--repo", "acme/web"]) == 0
        assert cli.main(["product", "set", "acme-api", "--name", "Acme API", "--repo", "acme/api"]) == 0
        assert cli.main(["project", "add", "p1", "--product", "acme-web", "--kind", "build", "--name", "Proj One"]) == 0
        assert cli.main(["project", "add", "p2", "--product", "acme-api", "--kind", "build", "--name", "Proj Two"]) == 0


class LevelsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        _setup_workspace()


class CatalogueAndPolicyTest(LevelsBase):
    EXPECTED_IDS = (
        "read-repo", "read-t3",
        "open-pr", "design-default", "fix-source", "prototype-ask",
        "draft-roadmap", "send-agent", "relaunch-agent", "nudge-agent",
        "close-project", "mark-keep", "mark-built", "redate-phase", "rollback-release",
        "merge-pr", "change-now", "deploy-prod", "email-customer", "spend-money",
    )

    def test_catalogue_matches_20_rows_and_validates(self):
        self.assertEqual(len(levels.ACTIONS), 20)
        self.assertEqual(levels.ACTION_IDS, self.EXPECTED_IDS)
        self.assertEqual(
            levels.LOCKED_ACTIONS,
            frozenset({"merge-pr", "change-now", "deploy-prod", "email-customer", "spend-money"}),
        )
        with self.assertRaises(store.FactoryError):
            levels.validate_action("not-an-action")
        with self.assertRaises(store.FactoryError):
            levels.validate_level("always")

    def test_resolution_order_project_over_product_over_global_over_default(self):
        self.assertEqual(levels.level("open-pr"), "allowed")
        self.assertEqual(levels.level("rollback-release"), "ask")

        levels.set_level("open-pr", "ask", by="owner")
        self.assertEqual(levels.level("open-pr"), "ask")
        self.assertEqual(levels.level("open-pr", product="acme-web"), "ask")
        self.assertEqual(levels.level("open-pr", project="p1"), "ask")

        levels.set_level("open-pr", "off", product="acme-web", by="owner")
        self.assertEqual(levels.level("open-pr"), "ask")
        self.assertEqual(levels.level("open-pr", product="acme-web"), "off")
        self.assertEqual(levels.level("open-pr", project="p1"), "off")  # inferred product
        self.assertEqual(levels.level("open-pr", project="p2"), "ask")  # different product

        levels.set_level("open-pr", "allowed", project="p1", by="owner")
        res = levels.resolve("open-pr", project="p1")
        self.assertEqual((res["level"], res["source"], res["override"]), ("allowed", "project", True))

        levels.reset_level("open-pr", project="p1", by="owner")
        self.assertEqual(levels.resolve("open-pr", project="p1")["level"], "off")
        self.assertEqual(levels.resolve("open-pr", project="p1")["source"], "product")

        levels.reset_level("open-pr", product="acme-web", by="owner")
        self.assertEqual(levels.resolve("open-pr", project="p1")["level"], "ask")
        self.assertEqual(levels.resolve("open-pr", project="p1")["source"], "global")

        levels.reset_level("open-pr", by="owner")
        self.assertEqual(levels.resolve("open-pr")["level"], "allowed")

    def test_locks_enforced_on_write_and_read(self):
        for locked_id in ("merge-pr", "change-now", "deploy-prod", "email-customer", "spend-money"):
            for bad in ("allowed", "off"):
                with self.assertRaises(store.FactoryError):
                    levels.set_level(locked_id, bad, by="owner")
                with self.assertRaises(store.FactoryError):
                    levels.set_level(locked_id, bad, product="acme-web", by="owner")
                with self.assertRaises(store.FactoryError):
                    levels.set_level(locked_id, bad, project="p1", by="owner")
            for change in (lambda: levels.set_level(locked_id, "ask", by="owner"), lambda: levels.reset_level(locked_id)):
                with self.assertRaises(store.FactoryError):  # no silent no-op: a lock refuses every change
                    change()
            res = levels.resolve(locked_id)
            self.assertEqual((res["level"], res["source"], res["locked"]), ("ask", "locked", True))

        # Hand-edited config.json cannot bypass locks
        store.write("config.json", {
            "levels": {
                "global": {"merge-pr": "allowed", "deploy-prod": "off"},
                "products": {"acme-web": {"email-customer": "allowed"}},
                "projects": {"p1": {"spend-money": "off", "change-now": "allowed"}},
                "migrated": True,
            }
        })
        for locked_id in levels.LOCKED_ACTIONS:
            res = levels.resolve(locked_id, project="p1")
            self.assertEqual((res["level"], res["source"], res["locked"]), ("ask", "locked", True))

    def test_scope_validation(self):
        with self.assertRaises(store.FactoryError):
            levels.set_level("open-pr", "ask", product="acme-web", project="p1", by="owner")
        with self.assertRaises(store.FactoryError):
            levels.set_level("open-pr", "ask", product="no-such-prod", by="owner")
        with self.assertRaises(store.FactoryError):
            levels.set_level("open-pr", "ask", project="no-such-proj", by="owner")
        with self.assertRaises(store.FactoryError):
            levels.view(product="acme-web", project="p1")

    def test_migration_reads_pm_json_once_and_unstick_never_touches_send_agent(self):
        store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "auto": {"off": ["fix", "unstick"], "cap": 7, "busy": 2}})
        # before anything is stored, the old rules still hold; day one is what main did: unstick off stops only unstick
        self.assertEqual(levels.level("fix-source"), "off")
        self.assertEqual(levels.level("unstick-feature"), "off")
        self.assertEqual(levels.level("send-agent"), "allowed")
        self.assertEqual(levels.level("close-project"), "allowed")
        self.assertEqual(pm.auto_policy()["off"], ["fix", "unstick"])

        levels.set_level("mark-keep", "ask", by="owner")  # the first write stores the migration
        self.assertIs(store.read("config.json", {})["levels"]["migrated"], True)
        self.assertNotIn("send-agent", store.read("config.json", {})["levels"]["global"])
        # after it, pm.json's `off` is not read any more
        store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "auto": {"off": [], "cap": 7, "busy": 2}})
        self.assertEqual(pm.auto_policy(), {"off": ["keep", "fix", "unstick"], "cap": 7, "busy": 2})

        # `pm auto` uses the same code: off tightens, on loosens (the owner's page only)
        pm.set_auto(off=["close"], cap=4, by="owner")
        self.assertEqual(levels.level("close-project"), "off")
        with self.assertRaisesRegex(store.FactoryError, "loosens"):
            pm.set_auto(on=["fix"])
        pm.set_auto(on=["fix"], by="owner")
        self.assertEqual(levels.level("fix-source"), "allowed")

    def test_tightening_send_agent_also_tightens_a_looser_unstick_override(self):
        levels.set_level("send-agent", "ask", product="acme-web", by="owner")
        levels.set_level("unstick-feature", "allowed", product="acme-web", by="owner")
        res = levels.set_level("send-agent", "off", product="acme-web")
        self.assertIn("product acme-web (unstick-feature)", res["tightened"])
        self.assertEqual(levels.resolve("unstick-feature", product="acme-web")["level"], "off")
        levels.set_level("unstick-feature", "allowed", project="p2", by="owner")
        res = levels.set_level("send-agent", "off", project="p2")
        self.assertEqual(res["tightened"], ["project p2 (unstick-feature)"])

    def test_the_unstick_gate_is_never_looser_than_send_agent(self):
        levels.set_level("send-agent", "ask", product="acme-web", by="owner")
        res = levels.resolve("unstick-feature", project="p1")
        self.assertEqual((res["level"], res["source"]), ("ask", "product"))
        self.assertEqual(levels.resolve("unstick-feature", project="p2")["level"], "allowed")
        row = next(r for r in levels.view()["actions"] if r["id"] == "send-agent")
        self.assertEqual([c["id"] for c in row["sub"]], ["unstick-feature"])

    def test_every_action_has_an_enforcing_call_site_or_says_it_is_not_enforced_yet(self):
        src = ""
        for name in os.listdir(os.path.dirname(levels.__file__)):
            if name.endswith(".py") and name != "levels.py":
                src += open(os.path.join(os.path.dirname(levels.__file__), name), encoding="utf-8").read()
        used = set(re.findall(r"levels\.(?:gate|peek|check_in)\(\s*\"([a-z-]+)\"", src))
        used |= {m for m in re.findall(r"levels\.(?:gate|peek)\(\s*action", src) and levels.PM_RULE_TO_ACTION.values()}
        used |= set(levels.PM_AGENT_KIND_TO_ACTION.values())
        for act in levels.ACTIONS:
            self.assertEqual(act["enforced"], act["id"] in used, f"{act['id']}: enforced={act['enforced']}, call site={act['id'] in used}")
        self.assertEqual({a["id"] for a in levels.ACTIONS if not a["enforced"]},
                         {"read-repo", "read-t3", "open-pr", "design-default", "rollback-release", "merge-pr", "change-now",
                          "deploy-prod", "email-customer", "spend-money"})
        expected_notes = {
            "read-repo": "not enforced yet",
            "read-t3": "not enforced yet",
            "open-pr": "not enforced yet",
            "design-default": "not enforced yet",
            "spend-money": "not enforced yet",
            "rollback-release": "governed by the release plan",
            "merge-pr": "governed by the release plan",
            "deploy-prod": "governed by the release plan",
            "email-customer": "governed by the comms rules",
            "change-now": "governed by pm approve (owner)",
        }
        for source_name, items in (("view", levels.view()["actions"]), ("data", levels.data()["actions"])):
            rows = {r["id"]: r for r in items}
            for act in levels.ACTIONS:
                note = rows[act["id"]]["note"]
                if act["enforced"]:
                    self.assertIsNone(note, f"{source_name} {act['id']}: enforced action should have note=None")
                else:
                    self.assertTrue(note == levels.NOT_ENFORCED or (note and note.startswith("governed by ")),
                                    f"{source_name} {act['id']}: bad status note {note!r}")
                    self.assertEqual(note, expected_notes[act["id"]], f"{source_name} {act['id']}")

    def test_an_unrecognised_policy_reads_as_ask_never_allowed(self):
        def level_after(raw):
            store.write("config.json", {"levels": raw})
            return levels.level("open-pr"), levels.level("send-agent", project="p1")
        self.assertEqual(level_after({"global": {"open-pr": "Off"}, "migrated": True}), ("ask", "allowed"))
        self.assertEqual(level_after({"global": "off", "migrated": True}), ("ask", "ask"))
        self.assertEqual(level_after("off"), ("ask", "ask"))
        self.assertEqual(level_after({"global": {"open_pr": "off"}, "migrated": True}), ("ask", "ask"))  # a misspelt action
        self.assertEqual(level_after({"projects": {"p1": "off"}, "migrated": True}), ("allowed", "ask"))
        self.assertEqual(level_after({"products": [], "migrated": True}), ("ask", "ask"))
        self.assertEqual(level_after({"global": {"send-agent": "off"}, "migrated": "false"}), ("allowed", "off"))  # not migrated until True
        self.assertEqual(levels.data()["error"], None)

    def test_an_unreadable_pm_json_refuses_the_migration_and_marks_nothing(self):
        with open(store.path("pm.json"), "w") as f:
            f.write("{not json")
        with self.assertRaises(store.FactoryError):
            levels.level("open-pr")
        with self.assertRaises(store.FactoryError):
            levels.set_level("open-pr", "ask", by="owner")
        self.assertNotIn("levels", store.read("config.json", {}))
        data = levels.data()  # the page never shows an unreadable policy as allowed
        self.assertTrue(data["error"])
        self.assertEqual(set(data["global"].values()), {"ask"})
        for bad in ({"auto": "x"}, {"auto": {"off": "fix"}}, {"auto": {"off": ["Fix"]}}):  # readable, wrong shape
            store.write("pm.json", {"snoozed": {}, "lastSweep": {}, **bad})
            self.assertEqual(levels.level("close-project"), "ask", bad)

    def test_the_cli_only_tightens_a_level(self):
        self.assertEqual(run_cli("levels", "set", "open-pr", "ask")[0], 0)
        self.assertEqual(run_cli("levels", "set", "open-pr", "off", "--product", "acme-web")[0], 0)
        for argv in (("levels", "set", "open-pr", "allowed"), ("levels", "set", "open-pr", "ask", "--product", "acme-web"),
                     ("levels", "reset", "open-pr", "--product", "acme-web"), ("levels", "reset", "open-pr"),
                     ("config", "set", "levels.global.open-pr", "allowed"), ("config", "set", "levels", "{}", "--as-json"), ("config", "set", "levels.global", '{"open-pr": "allowed"}', "--as-json")):
            code, _, err = run_cli(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("loosens", err, argv)
            self.assertIn("loosen it on the dashboard (Settings > Policies > Action levels)", err, argv)
        self.assertEqual((levels.level("open-pr"), levels.level("open-pr", product="acme-web")), ("ask", "off"))
        self.assertEqual(run_cli("config", "set", "levels.global.open-pr", "off")[0], 0)  # tightening through config is fine
        code, _, err = run_cli("config", "undo", "levels.global.open-pr")  # an undo that would loosen is refused too
        self.assertNotEqual(code, 0)
        self.assertIn("loosens", err)
        # the owner's click loosens
        levels.set_level("open-pr", "allowed", by="owner")
        levels.reset_level("open-pr", product="acme-web", by="owner")
        self.assertEqual((levels.level("open-pr"), levels.level("open-pr", product="acme-web")), ("allowed", "allowed"))

    def test_the_cli_sends_as_the_pm_and_has_no_owner_flag(self):
        code, _, err = run_cli("pm", "send-agent", "prototype", "p1", "--by", "owner")
        self.assertNotEqual(code, 0)
        self.assertIn("invalid choice", err)

    def test_planted_overrides_are_refused_and_tightening_tightens_looser_children(self):
        # No-op overrides at product or project scope are refused ("nothing to tighten")
        for argv in (("levels", "set", "send-agent", "allowed", "--product", "acme-web"),
                     ("levels", "set", "send-agent", "allowed", "--project", "p1"),
                     ("config", "set", "levels.products.acme-web.send-agent", "allowed"),
                     ("config", "set", "levels.projects.p1.send-agent", "allowed")):
            code, _, err = run_cli(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("nothing to tighten", err, argv)
        self.assertEqual(levels.data()["overrides"], {"products": {}, "projects": {}})

        # Valid tightenings create overrides, then a same-level child override is still refused
        self.assertEqual(run_cli("levels", "set", "send-agent", "ask", "--product", "acme-web")[0], 0)
        code, _, err = run_cli("levels", "set", "send-agent", "ask", "--project", "p1")
        self.assertNotEqual(code, 0)
        self.assertIn("nothing to tighten", err)

        # Plant a project override on p2 (under acme-api) at ask, then tighten global to off:
        # both acme-web (ask) and p2 (ask) must be tightened to off and named in the output.
        self.assertEqual(run_cli("levels", "set", "send-agent", "ask", "--project", "p2")[0], 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["levels", "set", "send-agent", "off"]), 0)
        self.assertIn("product acme-web", out.getvalue())
        self.assertIn("project p2", out.getvalue())
        self.assertEqual(levels.level("send-agent"), "off")
        self.assertEqual(levels.level("send-agent", product="acme-web"), "off")
        self.assertEqual(levels.level("send-agent", project="p1"), "off")
        self.assertEqual(levels.level("send-agent", project="p2"), "off")

        # Tightening a product tightens looser project overrides under that product only
        levels.set_level("open-pr", "ask", product="acme-web", by="owner")
        levels.set_level("open-pr", "allowed", project="p1", by="owner")
        levels.set_level("open-pr", "ask", project="p2", by="owner")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["levels", "set", "open-pr", "off", "--product", "acme-web"]), 0)
        self.assertIn("project p1", out.getvalue())
        self.assertNotIn("project p2", out.getvalue())
        self.assertEqual(levels.level("open-pr", project="p1"), "off")
        self.assertEqual(levels.level("open-pr", project="p2"), "ask")


def answer(item_id, choice, at):
    answers = store.read("answers.json", {})
    answers[item_id] = {"choice": choice, "note": "", "at": store.iso(at)}
    store.write("answers.json", answers)


def ran(**kw):
    """Run the gate with an empty body; returns who it ran as, or the ActionBlocked."""
    try:
        with levels.gate("send-agent", "t", project="p1", title="Approve", context="ctx", **kw) as who:
            return who
    except levels.ActionBlocked as e:
        return e


class GateTest(LevelsBase):
    def setUp(self):
        super().setUp()
        levels.set_level("send-agent", "ask", by="owner")

    def test_ask_files_one_item_and_dedups_even_after_it_is_resolved(self):
        first = ran(now=NOW)
        self.assertEqual((first.level, len(store.inbox()["items"])), ("ask", 1))
        self.assertEqual(ran(now=NOW).ask_id, first.ask_id)
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(store.inbox()["items"][0]["level_key"], "send-agent:t")

    def test_approve_runs_it_once_as_the_owner_and_the_next_try_asks_again(self):
        ask_id = ran(now=NOW).ask_id
        answer(ask_id, "approve", NOW + timedelta(minutes=1))
        self.assertEqual(ran(now=NOW + timedelta(minutes=2)), "owner")  # used
        self.assertEqual(store.inbox()["items"], [])  # the item is in the decision log, marked used
        self.assertTrue(store.inbox()["resolved"][0]["level_used"])
        again = ran(now=NOW + timedelta(minutes=3))
        self.assertEqual(again.level, "ask")
        self.assertNotEqual(again.ask_id, ask_id)

    def test_a_body_that_fails_hands_the_approval_back(self):
        ask_id = ran(now=NOW).ask_id
        answer(ask_id, "approve", NOW)
        with self.assertRaises(RuntimeError):
            with levels.gate("send-agent", "t", project="p1", now=NOW):
                raise RuntimeError("dispatcher offline")
        self.assertEqual(ran(now=NOW + timedelta(minutes=5)), "owner")

    def test_not_now_holds_14_days_then_asks_again(self):
        ask_id = ran(now=NOW).ask_id
        answer(ask_id, "notnow", NOW)
        for days in (0, 1, 13):
            held = ran(now=NOW + timedelta(days=days))
            self.assertEqual((held.level, held.ask_id), ("held", ask_id))
        self.assertEqual(len(store.inbox()["items"]), 0)  # closed: the owner has answered
        fresh = ran(now=NOW + timedelta(days=15))
        self.assertEqual(fresh.level, "ask")
        self.assertNotEqual(fresh.ask_id, ask_id)

    def test_an_ask_closed_without_an_answer_is_a_no_for_14_days(self):
        ask_id = ran(now=NOW).ask_id
        store.resolve_item(ask_id, store.iso(NOW))
        self.assertEqual(ran(now=NOW + timedelta(days=1)).level, "held")
        self.assertEqual(ran(now=NOW + timedelta(days=15)).level, "ask")

    def test_only_an_approve_approves_and_an_old_approval_goes_stale(self):
        ask_id = ran(now=NOW).ask_id
        answer(ask_id, "a", NOW)  # any other choice
        self.assertEqual(ran(now=NOW).level, "held")
        ask_id = ran(now=NOW + timedelta(days=20)).ask_id
        answer(ask_id, "approve", NOW + timedelta(days=20))
        later = ran(now=NOW + timedelta(days=20 + levels.APPROVAL_DAYS + 1))
        self.assertEqual(later.level, "ask")  # a stale approval does not run; a new ask replaces the old item
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_off_logs_one_skip_a_day_and_never_files(self):
        levels.set_level("send-agent", "off", by="owner")
        for minutes in (0, 5, 600):
            self.assertEqual(ran(now=NOW + timedelta(minutes=minutes)).level, "off")
        self.assertEqual(ran(now=NOW + timedelta(days=1)).level, "off")
        skips = [e for e in store.read_lines("events.jsonl") if e.get("type") == "levels.skipped"]
        self.assertEqual((len(skips), skips[0]["action"], skips[0]["project"]), (2, "send-agent", "p1"))
        self.assertEqual(store.inbox()["items"], [])

    def test_loosening_the_level_closes_the_waiting_ask_and_the_owner_is_never_blocked(self):
        self.assertEqual(ran(now=NOW).level, "ask")
        self.assertEqual(ran(by="owner", now=NOW), "owner")
        levels.set_level("send-agent", "allowed", by="owner")
        self.assertEqual(ran(now=NOW), "pm")
        self.assertEqual(store.inbox()["items"], [])


class PmLevelsIntegrationTest(LevelsBase):
    def setUp(self):
        super().setUp()
        self.sent = []
        p_disp = mock.patch("factory.assign.dispatcher", return_value="disp-1")
        p_enq = mock.patch("factory.relay.enqueue_message", side_effect=self._enqueue)
        p_trig = mock.patch("factory.relay.trigger_delivery_async")
        p_unr = mock.patch("factory.pm.unreleased", return_value=[])
        p_lch = mock.patch("factory.pm.launches", return_value=[])
        p_sig = mock.patch("factory.pm.signals", return_value={"signals": [], "errors": []})
        p_rm = mock.patch("factory.pm.roadmaps", return_value=[])
        for p in (p_disp, p_enq, p_trig, p_unr, p_lch, p_sig, p_rm):
            p.start()
            self.addCleanup(p.stop)

    def _enqueue(self, thread, text, **kw):
        self.sent.append((thread, text))
        return {"id": f"m-{len(self.sent)}"}

    def _finish_project(self, pid, prod="acme-web"):
        rel = store.project_rel(prod, pid)
        p = store.find_project(pid)
        p["phases"] = [{"name": "A", "total": 2, "start": "2026-10-01", "due": "2026-10-10", "merged": 2, "inPR": 0, "blocked": 0}]
        store.write(rel, p)

    def test_pm_act_ask_files_dedup_ask_and_off_skips_with_project_scope(self):
        self._finish_project("p1", "acme-web")
        self._finish_project("p2", "acme-api")
        levels.set_level("close-project", "ask", project="p1", by="owner")
        levels.set_level("close-project", "off", project="p2", by="owner")

        r = pm.overview(NOW)
        pm.record(r, acting=True)
        res = pm.act(r, NOW)
        self.assertEqual(res["did"], [])
        self.assertFalse(store.find_project("p1").get("closedAt"))
        self.assertFalse(store.find_project("p2").get("closedAt"))
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(store.inbox()["items"][0]["level_action"], "close-project")

        # Second act deduplicates the ask
        pm.act(r, NOW + timedelta(minutes=5))
        self.assertEqual(len(store.inbox()["items"]), 1)

        ev_lines = store.read_lines("events.jsonl")
        skips = [e for e in ev_lines if e.get("type") == "levels.skipped" and e.get("action") == "close-project"]
        self.assertTrue(any(e["target"] == "close:p2" for e in skips))

    def test_pm_unstick_product_row_target_resolves_product_scope(self):
        levels.set_level("send-agent", "ask", product="acme-web", by="owner")
        self.pm_scope = mock.patch("factory.pm._scope_sources", return_value=None)
        self.pm_scope.start()
        self.addCleanup(self.pm_scope.stop)
        with self.assertRaises(levels.ActionBlocked) as ctx:
            pm.send_agent("unstick", "acme-web:FEAT-1", now=NOW)
        self.assertEqual(ctx.exception.level, "ask")
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(store.inbox()["items"][0]["level_action"], "unstick-feature")

    def test_send_agent_by_pm_gated_while_owner_never_blocked(self):
        # Unplanned build project eligible for prototype send_agent
        levels.set_level("prototype-ask", "ask", project="p1", by="owner")
        with self.assertRaises(levels.ActionBlocked) as ctx:
            pm.send_agent("prototype", "p1", now=NOW)
        self.assertEqual(ctx.exception.level, "ask")
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(self.sent, [])

        # Off blocks by="pm" and logs skip
        levels.set_level("prototype-ask", "off", project="p2", by="owner")
        with self.assertRaises(levels.ActionBlocked) as ctx2:
            pm.send_agent("prototype", "p2", now=NOW)
        self.assertEqual(ctx2.exception.level, "off")
        self.assertEqual(self.sent, [])

        # Owner is NEVER blocked even when level is off or ask
        r1 = pm.send_agent("prototype", "p1", by="owner", now=NOW)
        r2 = pm.send_agent("prototype", "p2", by="owner", now=NOW)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(r1["sent"]["by"], "owner")
        self.assertEqual(r2["sent"]["by"], "owner")

    def test_pm_fill_gates_send_agent_and_respects_project_override(self):
        for pid, prod in (("p1", "acme-web"), ("p2", "acme-api")):
            p = store.find_project(pid)
            p["phases"] = [{"name": "A", "total": 2, "start": "2026-10-01", "due": "2026-12-01", "merged": 0, "inPR": 0, "blocked": 0}]
            store.write(store.project_rel(prod, pid), p)
        pm.set_auto(busy=2, cap=10, by="owner")
        levels.set_level("send-agent", "ask", project="p1", by="owner")
        levels.set_level("send-agent", "off", project="p2", by="owner")

        with mock.patch("factory.autopilot.agent_rows", return_value={}):
            r = pm.fill(NOW)
            self.assertEqual(r["sent"], [])
            self.assertEqual(len(store.inbox()["items"]), 1)
            self.assertTrue(any("ask\tunit p1" in ln for ln in r["lines"]))
            self.assertTrue(any("skipped\tunit p2" in ln for ln in r["lines"]))

            # Dedup on second fill, and allowing p2 lets p2 run while p1 still asks
            levels.set_level("send-agent", "allowed", project="p2", by="owner")
            r2 = pm.fill(NOW + timedelta(minutes=10))
            self.assertEqual(r2["sent"], ["p2"])
            self.assertEqual(len(store.inbox()["items"]), 1)

    def test_pm_liveness_gates_relaunch_agent(self):
        db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        with sqlite3.connect(db_path) as con:
            for tbl, cols in t3.COLUMNS.items():
                con.execute(f"create table {tbl} ({', '.join(cols)})")
            created = (NOW - timedelta(minutes=25)).isoformat().replace("+00:00", "Z")
            done = (NOW - timedelta(minutes=24)).isoformat().replace("+00:00", "Z")
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        ("t1", "p1", "Next unit on p1", created, created, None, None, "{}"))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        ("t1", "r1", "failed", created, done, "{}", "antigravity"))
            con.execute("insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                        ("t1", "r1", 1, "error", "failed", json.dumps({"failure": {"class": "usage_limit", "message": "weekly limit"}})))

        st = store.read("pm.json", {"snoozed": {}, "lastSweep": {}})
        st["sent"] = {"unit:p1": {"at": store.iso(NOW - timedelta(minutes=30)), "msgId": "m-0", "by": "pm", "title": "Next unit on p1"}}
        store.write("pm.json", st)

        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_path}):
            levels.set_level("relaunch-agent", "ask", project="p1", by="owner")
            r_ask = pm.liveness(NOW)
            self.assertEqual(r_ask["relaunched"], [])
            self.assertEqual(len(store.inbox()["items"]), 1)
            self.assertEqual(self.sent, [])

            # Deduplicated on retry
            pm.liveness(NOW + timedelta(minutes=2))
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Off skips and logs
            levels.set_level("relaunch-agent", "off", project="p1", by="owner")
            r_off = pm.liveness(NOW + timedelta(minutes=4))
            self.assertEqual(r_off["relaunched"], [])
            self.assertIn("skipped\tunit p1\trelaunch-agent is off", r_off["lines"])


class SupervisorLevelsIntegrationTest(LevelsBase):
    def test_supervisor_perform_gates_relaunch_and_agent_but_never_escalate(self):
        sent = []
        with mock.patch("factory.assign.dispatcher", return_value="disp-1"), \
             mock.patch("factory.relay.enqueue_message", side_effect=lambda t, txt, **kw: sent.append((t, txt)) or {"id": "m-1"}):
            store.write("thread-projects.json", {"t-dead": "p1"})
            f_relaunch = {"title": "Dead thread", "reason": "timeout"}
            act_relaunch = {"kind": "relaunch", "thread": "t-dead", "title": "Worker"}

            levels.set_level("relaunch-agent", "ask", project="p1", by="owner")
            res, counted = supervisor.perform(f_relaunch, act_relaunch, now=NOW)
            self.assertTrue(res.startswith("ask "))
            self.assertFalse(counted)
            self.assertEqual(sent, [])
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Deduplicated
            res2, counted2 = supervisor.perform(f_relaunch, act_relaunch, now=NOW)
            self.assertEqual((res2, counted2), (res, False))
            self.assertEqual(len(store.inbox()["items"]), 1)

            levels.set_level("relaunch-agent", "off", project="p1", by="owner")
            res3, counted3 = supervisor.perform(f_relaunch, act_relaunch, now=NOW)  # never relaunched: the owner hears of it once
            self.assertTrue(res3.startswith("inbox "))
            self.assertTrue(counted3)
            self.assertEqual(sent, [])

            f_drift = {"title": "p1 off-track", "evidence": "no update in 10d"}
            act_agent = {"kind": "agent", "agent": "drift", "project": "p1"}

            levels.set_level("send-agent", "ask", project="p1", by="owner")
            res4, counted4 = supervisor.perform(f_drift, act_agent, now=NOW)
            self.assertTrue(res4.startswith("ask "))
            self.assertFalse(counted4)
            self.assertEqual(len(store.inbox()["items"]), 3)  # the relaunch ask, the owner's note of it never relaunched, this ask

            levels.set_level("send-agent", "off", project="p1", by="owner")
            res5, counted5 = supervisor.perform(f_drift, act_agent, now=NOW)
            self.assertTrue(res5.startswith("skipped: send-agent is off"))
            self.assertFalse(counted5)

            # Escalate is never blocked even when both are off
            res6, counted6 = supervisor.perform(
                f_drift, {"kind": "escalate", "project": "p1", "title": "Esc", "context": "Need owner"}, now=NOW,
            )
            self.assertTrue(res6.startswith("inbox "))
            self.assertTrue(counted6)


class AutopilotLevelsIntegrationTest(LevelsBase):
    def test_autopilot_run_gates_nudges_while_owner_nudge_never_blocked(self):
        cfg = {
            "paused": False,
            "daily_cap": 12,
            "removed": [],
            "projects": {
                "p1": autopilot.make_entry("t1", goal="Ship unit 1", every_hours=1, enabled=True, goal_source="cli"),
            },
        }
        store.save_autopilot(cfg)
        agents = {"t1": {"state": "done", "since": store.iso(NOW - timedelta(hours=2)), "workers_running": False}}
        sent = []

        with mock.patch("factory.autopilot.agent_rows", return_value=agents), \
             mock.patch("factory.autopilot.open_inbox_threads", return_value={}), \
             mock.patch("factory.autopilot.drivable", return_value=True), \
             mock.patch("factory.autopilot._undelivered", return_value=False), \
             mock.patch("factory.autopilot.observe", return_value={}), \
             mock.patch("factory.feature.advance_all", return_value=({"results": []}, "")), \
             mock.patch("factory.relay.enqueue_message", side_effect=lambda t, txt, **kw: sent.append((t, txt)) or {"id": f"m-{len(sent)}"}), \
             mock.patch("factory.relay.send_queued"), \
             mock.patch("factory.relay.trigger_delivery_async"):
            levels.set_level("send-agent", "ask", project="p1", by="owner")
            res_ask, _ = autopilot.run(now=NOW)
            self.assertTrue(res_ask["results"]["p1"].startswith("skipped waiting on approval "))
            self.assertEqual(sent, [])
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Second run deduplicates ask
            autopilot.run(now=NOW + timedelta(hours=2))
            self.assertEqual(len(store.inbox()["items"]), 1)

            levels.set_level("send-agent", "off", project="p1", by="owner")
            res_off, _ = autopilot.run(now=NOW + timedelta(hours=4))
            self.assertEqual(res_off["results"]["p1"], "skipped send-agent is off")
            self.assertEqual(sent, [])

            # Owner click via nudge_project is never blocked
            res_blocked = autopilot.nudge_project("p1", now=NOW + timedelta(hours=5))  # the CLI and `pm nudge` send as the PM
            self.assertFalse(res_blocked["delivered"])
            self.assertEqual(sent, [])
            res_owner = autopilot.nudge_project("p1", now=NOW + timedelta(hours=5), by="owner")
            self.assertTrue(res_owner["delivered"])
            self.assertEqual(len(sent), 1)

            # an approved ask lets the next scheduled nudge go, once
            levels.set_level("send-agent", "ask", project="p1", by="owner")
            res, _ = autopilot.run(now=NOW + timedelta(hours=9))
            ask_id = re.search(r"\((\w+)\)", res["results"]["p1"]).group(1)
            answer(ask_id, "approve", NOW + timedelta(hours=9))
            res, _ = autopilot.run(now=NOW + timedelta(hours=13))
            self.assertEqual(res["results"]["p1"], "nudged")
            self.assertEqual(len(sent), 2)
            res, _ = autopilot.run(now=NOW + timedelta(hours=17))
            self.assertTrue(res["results"]["p1"].startswith("skipped waiting on approval"))
            self.assertEqual(len(sent), 2)


class FeatureLevelsIntegrationTest(LevelsBase):
    def test_feature_create_and_pipeline_launches_gated_but_owner_create_allowed(self):
        p = store.find_project("p1")
        p["phases"] = [{"name": "A", "total": 2, "start": "2026-10-01", "due": "2026-12-01", "merged": 0, "inPR": 0, "blocked": 0}]
        store.write(store.project_rel("acme-web", "p1"), p)

        fake_runner = mock.MagicMock()
        fake_runner.launch.return_value = "run-1"
        fake_runner.status.return_value = "done"

        with mock.patch("factory.feature.runner.get", return_value=fake_runner):
            levels.set_level("send-agent", "ask", project="p1", by="owner")
            with self.assertRaises(levels.ActionBlocked):
                feature.create("Add export", "acme/web", "p1", now=NOW, by="pm")
            self.assertEqual(len(store.inbox()["items"]), 1)

            # Owner create is NEVER blocked
            rec, fid = feature.create("Add export", "acme/web", "p1", now=NOW, by="owner")
            self.assertEqual(rec["at"], 1)
            fake_runner.launch.assert_called_once()

            # Stage 2 -> 3 (validated -> build) gated by send-agent
            proto_id = store.slug(f"acme-web {fid} Add export")
            store.write("protos.json", [{
                "id": proto_id,
                "product": "acme-web",
                "feature": f"{fid} Add export",
                "project": "p1",
                "versions": [{"v": 1, "status": "validated", "date": store.iso(NOW)}],
            }])
            rec["at"] = 2
            rec["cur"] = "wait"
            rec["proto_id"] = proto_id
            store.write(f"features/{fid}.json", rec)

            fake_runner.launch.reset_mock()
            res_ask, _ = feature.advance(fid, now=NOW + timedelta(minutes=5))
            self.assertEqual(res_ask["action"], "ask")
            fake_runner.launch.assert_not_called()

            # Off skips and logs
            levels.set_level("send-agent", "off", project="p1", by="owner")
            res_off, _ = feature.advance(fid, now=NOW + timedelta(minutes=6))
            self.assertEqual(res_off["action"], "skipped")
            fake_runner.launch.assert_not_called()

            # Allowed launches builder
            levels.set_level("send-agent", "allowed", project="p1", by="owner")
            res_ok, _ = feature.advance(fid, now=NOW + timedelta(minutes=7))
            self.assertEqual(res_ok["action"], "advanced")
            fake_runner.launch.assert_called_once()


class PageDataTest(LevelsBase):
    def test_pm_caps_and_what_the_pm_did_alone_with_scope(self):
        now = datetime.now(timezone.utc)
        did = lambda kind, target, at, **kw: {"kind": kind, "target": target, "title": f"{kind} {target}", "why": "w", "at": store.iso(at), **kw}
        store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "auto": {"cap": 6, "busy": 2},
                                "sent": {"unit:p1": {"by": "pm", "at": store.iso(now)}, "relaunch:unit:p2": {"by": "pm", "at": store.iso(now)}},
                                "runs": [{"at": store.iso(now - timedelta(days=9)), "did": [did("close", "p2", now - timedelta(days=9))]},
                                         {"at": store.iso(now), "did": [did("unit", "p1", now, thread="T1"), did("relaunch", "p2", now),
                                                                        did("roadmap", "acme-api", now), "junk"]}]})
        d = levels.data()
        self.assertEqual(d["pm"], {"cap": 6, "busy": 2, "usedToday": 2})
        self.assertEqual([(e["kind"], e["product"], e["project"]) for e in d["did"]],
                         [("roadmap", "acme-api", None), ("relaunch", "acme-api", "p2"), ("unit", "acme-web", "p1")],
                         "newest first, past the undo window dropped")
        self.assertIsNone(d["pmError"])

    def test_unreadable_pm_state_says_so_and_keeps_the_levels(self):
        self.assertEqual(run_cli("levels", "set", "open-pr", "ask")[0], 0)  # the policy is migrated and stored
        store.write_text("pm.json", "{not json")
        d = levels.data()
        self.assertEqual((d["pm"], d["did"], d["error"]), (None, [], None))
        self.assertIn("pm.json", d["pmError"])
        self.assertEqual(d["global"]["open-pr"], "ask")

    def test_unreadable_pm_state_before_the_migration_is_an_error_not_defaults(self):
        store.write_text("pm.json", "{not json")
        d = levels.data()
        self.assertIn("pm.json", d["error"])
        self.assertEqual(set(d["global"].values()), {"ask"}, "an unreadable policy never shows as allowed")


class CliAndBuildLevelsTest(LevelsBase):
    def test_cli_levels_and_pm_auto(self):
        code, data, err = run_cli("levels", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(data["actions"]), 20)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["levels", "list"]), 0)
        text = out.getvalue()
        self.assertIn("merge-pr\task\tlocked\tMerge a PR (governed by the release plan)", text)
        self.assertIn("deploy-prod\task\tlocked\tDeploy to production (governed by the release plan)", text)
        self.assertIn("rollback-release\task\tdefault\tRoll back a release (governed by the release plan)", text)
        self.assertIn("email-customer\task\tlocked\tEmail a customer (governed by the comms rules)", text)
        self.assertIn("change-now\task\tlocked\tChange the Now priority (governed by pm approve (owner))", text)
        self.assertIn("spend-money\task\tlocked\tSpend money (credits, plans) (not enforced yet)", text)

        code, data, err = run_cli("levels", "set", "open-pr", "ask", "--product", "acme-web")
        self.assertEqual(code, 0, err)
        self.assertEqual((data["level"], data["source"]), ("ask", "product"))

        code, data, err = run_cli("levels", "list", "--project", "p1")
        self.assertEqual(code, 0, err)
        open_pr = next(a for a in data["actions"] if a["id"] == "open-pr")
        self.assertEqual((open_pr["level"], open_pr["source"]), ("ask", "product"))

        code, _, err = run_cli("levels", "set", "merge-pr", "allowed")
        self.assertNotEqual(code, 0)
        self.assertIn("locked", err)

        code, _, err = run_cli("levels", "reset", "open-pr", "--product", "acme-web")  # loosens: the owner's, on the page
        self.assertNotEqual(code, 0)
        self.assertEqual(levels.reset_level("open-pr", product="acme-web", by="owner")["level"], "allowed")

        code, data, err = run_cli("pm", "auto", "--off", "fix", "--cap", "2")
        self.assertEqual(code, 0, err)
        self.assertFalse(data["rules"]["fix"])
        self.assertEqual(levels.level("fix-source"), "off")

    def test_build_collect_includes_levels_and_public_view_excludes_it(self):
        levels.set_level("open-pr", "ask", product="acme-web", by="owner")
        nowhere = os.path.join(self.tmp.name, "nowhere")
        with mock.patch.dict(os.environ, datasource_env(nowhere)), \
             mock.patch.object(t3, "connect", return_value=mock.MagicMock()), \
             mock.patch.object(t3, "agents", return_value=([], {})), \
             mock.patch.object(t3, "unknown_statuses", return_value={}), \
             mock.patch.object(t3, "success_rates", return_value=[]), \
             mock.patch.object(t3, "closed_threads", return_value=[]), \
             mock.patch.object(t3, "environment_id", return_value=None), \
             mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, NOW)), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
             mock.patch.object(sources, "run_lane", return_value=([], [])), \
             mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None, "repoErrors": {}}), \
             mock.patch("factory.build.roadmap_data", return_value={"items": [], "sources": {}, "cap": 7}), \
             mock.patch("factory.build.pm.sweep", return_value={"total": 0}):
            data = build.collect(NOW)

        self.assertIn("levels", data)
        self.assertEqual(len(data["levels"]["actions"]), 20)
        notes = {a["id"]: a["note"] for a in data["levels"]["actions"]}
        self.assertEqual(notes["merge-pr"], "governed by the release plan")
        self.assertEqual(notes["deploy-prod"], "governed by the release plan")
        self.assertEqual(notes["rollback-release"], "governed by the release plan")
        self.assertEqual(notes["email-customer"], "governed by the comms rules")
        self.assertEqual(notes["change-now"], "governed by pm approve (owner)")
        self.assertEqual(notes["spend-money"], "not enforced yet")
        self.assertIsNone(notes["send-agent"])
        self.assertEqual(data["levels"]["resolved"]["products"]["acme-web"]["open-pr"]["level"], "ask")
        self.assertEqual(data["levels"]["resolved"]["projects"]["p1"]["open-pr"]["level"], "ask")
        self.assertEqual(data["levels"]["resolved"]["projects"]["p2"]["open-pr"]["level"], "allowed")

        pub = build.public_view(data)
        self.assertNotIn("levels", pub)


class ApprovalsRunTheAction(LevelsBase):
    """B1: an approved ask is the owner's go for that one action; a not-now holds it."""

    def setUp(self):
        super().setUp()
        self.sent = []
        for target, fn in (("factory.assign.dispatcher", lambda: "disp-1"), ("factory.relay.trigger_delivery_async", lambda: None)):
            p = mock.patch(target, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("factory.relay.enqueue_message", side_effect=lambda t, txt, **kw: self.sent.append(t) or {"id": f"m-{len(self.sent)}"})
        p.start()
        self.addCleanup(p.stop)
        for pid, prod in (("p1", "acme-web"), ("p2", "acme-api")):
            proj = store.find_project(pid)
            proj["phases"] = [{"name": "A", "total": 2, "start": "2026-10-01", "due": "2026-12-01", "merged": 0, "inPR": 0, "blocked": 0}]
            store.write(store.project_rel(prod, pid), proj)
        levels.set_level("send-agent", "ask")

    def fill(self, minutes=0):
        with mock.patch("factory.autopilot.agent_rows", return_value={}):
            return pm.fill(NOW + timedelta(minutes=minutes))

    def test_fill_asks_once_per_free_slot_and_runs_the_approved_send_as_the_owner(self):
        pm.set_auto(busy=1, cap=10, by="owner")
        r = self.fill()
        self.assertEqual((r["sent"], len(store.inbox()["items"])), ([], 1))  # one slot, one ask (not one per project)
        self.fill(30), self.fill(60)
        self.assertEqual(len(store.inbox()["items"]), 1)  # a waiting ask holds the slot: no second one
        ask = store.inbox()["items"][0]
        answer(ask["id"], "approve", NOW + timedelta(minutes=61))
        r = self.fill(90)
        self.assertEqual(len(r["sent"]), 1)
        sent = store.read("pm.json", {})["sent"]
        self.assertEqual({v["by"] for v in sent.values()}, {"owner"})  # the owner's approval: it does not count against the cap
        self.assertEqual(self.sent, ["disp-1"])
        self.assertEqual(pm.auto_view(store.read("pm.json", {}), NOW)["usedToday"], 0)
        self.fill(120)  # the approval is used up: the next project waits on an ask of its own, once
        self.assertEqual(len(self.sent), 1)

    def test_not_now_holds_a_fill_send_and_the_project_is_not_asked_again_for_14_days(self):
        pm.set_auto(busy=1, cap=10, by="owner")
        self.fill()
        ask = store.inbox()["items"][0]
        target = ask["level_key"].split(":")[-1]
        answer(ask["id"], "notnow", NOW)
        r = self.fill(60)
        self.assertEqual(self.sent, [])
        self.assertTrue(any(f"skipped\tunit {target}" in ln for ln in r["lines"]), r["lines"])
        asked = {i["level_key"] for i in store.inbox()["items"] + store.inbox()["resolved"]}
        self.assertEqual(len(asked), 2)  # the other project got its own ask in the freed slot, the held one none

    def test_a_scope_resolved_by_the_caller_is_what_the_send_checks(self):
        levels.set_level("send-agent", "allowed", by="owner")
        levels.set_level("unstick-feature", "off", project="p1")
        with self.assertRaises(levels.ActionBlocked):
            pm.send_agent("unstick", "feat-x", now=NOW, scope=("acme-web", "p1"))
        self.assertEqual(pm._agent_scope("unstick", "x", {"lifecycle": [{"id": "x", "product": "acme-web", "project": "p1"}]}),
                         ("acme-web", "p1"))

    def test_a_blocked_fix_source_does_not_use_the_one_fix_slot(self):
        levels.set_level("send-agent", "allowed", by="owner")
        levels.set_level("fix-source", "off", product="acme-web")
        r = {"errors": {"sweep": [], "sig": [], "prio": [], "life": ["unreleased acme-web: Not Found", "unreleased acme-api: Not Found"],
                        "after": [], "rm": [], "brief": []},
             "findings": [], "launches": [], "lifecycle": [], "signals": [], "roadmaps": []}
        st = {"skipped": {}, "runs": [{"at": store.iso(NOW - timedelta(days=2)), "unread": ["unreleased acme-web", "unreleased acme-api"]},
                                      {"at": store.iso(NOW), "unread": ["unreleased acme-web", "unreleased acme-api"]}],
              "launches": {}, "sent": {}}
        blocked = []
        out = pm.plan(r, NOW, st, blocked=blocked)
        self.assertEqual(([c["target"] for c in out], [c["target"] for c in blocked]), (["unreleased acme-api"], ["unreleased acme-web"]))


class UnattendedSendsAreGated(LevelsBase):
    """B6: the cron paths that send an agent check send-agent or relaunch-agent."""

    def test_the_supervisors_fixlane_retry_and_the_pm_relaunch_share_one_gate(self):
        levels.set_level("relaunch-agent", "ask")
        fixlane.save_state({"tasks": {"t1": {"id": "t1", "repo": "acme/web", "github": "acme/web", "number": 7, "state": "failed"}}})
        with mock.patch.object(fixlane, "retry") as retry:
            res, counted = supervisor.perform({"evidence": "stuck"}, {"kind": "fixlane-retry", "task": "t1", "project": "p1"}, now=NOW)
            self.assertTrue(res.startswith("ask "))
            self.assertFalse(counted)
            retry.assert_not_called()
            ask_id = res.split()[1]
            answer(ask_id, "approve", NOW)
            res, counted = supervisor.perform({"evidence": "stuck"}, {"kind": "fixlane-retry", "task": "t1", "project": "p1"}, now=NOW)
            self.assertTrue(res.startswith("retried"))
            retry.assert_called_once()

    def test_one_relaunch_key_per_thread_for_the_pm_and_the_supervisor(self):
        levels.set_level("relaunch-agent", "ask")
        store.write("thread-projects.json", {"t1": "p1"})
        with mock.patch("factory.assign.dispatcher", return_value="disp-1"), \
             mock.patch("factory.relay.enqueue_message", return_value={"id": "m-1"}):
            res, _ = supervisor.perform({"title": "x", "reason": "limit"}, {"kind": "relaunch", "thread": "t1", "title": "Worker"}, now=NOW)
        self.assertEqual(store.inbox()["items"][0]["level_key"], "relaunch-agent:t1")
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_cli_close_keep_and_mark_built_are_gated_while_owner_page_is_unblocked(self):
        levels.set_level("close-project", "ask", project="p1")
        levels.set_level("mark-keep", "ask", product="acme-web")
        levels.set_level("mark-built", "ask", project="p1")

        # 1. factory project close is gated as PM; page handler passes by="owner"
        code, _, err = run_cli("project", "close", "p1")
        self.assertNotEqual(code, 0)
        self.assertIn("close-project requires approval", err)
        self.assertIsNone(store.find_project("p1").get("closedAt"))
        close_ask = next(i for i in store.inbox()["items"] if i.get("level_key") == "close-project:close:p1")

        self.assertEqual(serve.save_pm({"action": "close", "project": "p1"})[0], 200)
        self.assertTrue(store.find_project("p1").get("closedAt"))
        pm.reopen("p1")
        answer(close_ask["id"], "approve", datetime.now(timezone.utc))
        code, data, err = run_cli("project", "close", "p1")
        self.assertEqual(code, 0, err)
        self.assertTrue(data["closedAt"])

        # 2. factory pm verdict <id> keep is gated as PM; page handler passes by="owner"
        recent = store.iso(datetime.now(timezone.utc) - timedelta(days=1))
        rel = {"products": {"acme-web": {"repo": "acme/web"}},
               "journal": [{"event": "shipped", "product": "acme-web", "sha": "r1", "prs": [1], "at": recent}]}
        with mock.patch.object(release, "release", return_value=rel):
            code, _, err = run_cli("pm", "verdict", "acme-web:r1", "keep")
            self.assertNotEqual(code, 0)
            self.assertIn("mark-keep requires approval", err)
            self.assertNotIn("acme-web:r1", pm.state()["launches"])
            keep_ask = next(i for i in store.inbox()["items"] if i.get("level_key") == "mark-keep:keep:acme-web:r1")

            status, body = serve.save_pm({"action": "verdict", "launch": "acme-web:r1", "verdict": "keep"})
            self.assertEqual((status, body["verdict"]["by"]), (200, "keep"))
            pm.verdict("acme-web:r1", None)  # Undo is not mark-keep
            answer(keep_ask["id"], "approve", datetime.now(timezone.utc))
            code, data, err = run_cli("pm", "verdict", "acme-web:r1", "keep")
            self.assertEqual(code, 0, err)
            self.assertEqual(data["verdict"]["by"], "keep")

        # 3. pm.mark_built is gated as PM; page handler passes by="owner"
        store.write("protos.json", [{
            "id": "acme-proto", "product": "acme-web", "feature": "Feat", "project": "p1",
            "versions": [{"v": 1, "status": "validated", "date": store.iso(NOW)}],
        }])
        with self.assertRaises(levels.ActionBlocked) as ctx:
            pm.mark_built("p1", "acme-proto")
        self.assertEqual(ctx.exception.action, "mark-built")
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "validated")
        self.assertEqual(serve.save_pm({"action": "proto-built", "project": "p1", "proto": "acme-proto"}), (200, {"ok": True}))
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "built")
        # 4. factory proto built checks status before gating: a draft files no ask; a validated one still goes through the gate
        store.write("protos.json", [{
            "id": "acme-draft", "product": "acme-web", "feature": "Feat", "project": "p1",
            "versions": [{"v": 1, "status": "draft", "date": store.iso(NOW)}],
        }, {
            "id": "acme-proto2", "product": "acme-web", "feature": "Feat", "project": "p1",
            "versions": [{"v": 1, "status": "validated", "date": store.iso(NOW)}],
        }])
        inbox_before = len(store.inbox()["items"])
        code, _, err = run_cli("proto", "built", "acme-draft", "--pr", "42")
        self.assertNotEqual(code, 0)
        self.assertIn("is draft, not validated", err)
        self.assertEqual(len(store.inbox()["items"]), inbox_before)
        code, _, err = run_cli("proto", "built", "acme-proto2", "--pr", "42")
        self.assertNotEqual(code, 0)
        self.assertIn("mark-built requires approval", err)
        self.assertEqual(len(store.inbox()["items"]), inbox_before + 1)
        self.assertEqual(store.protos()[1]["versions"][0]["status"], "validated")

    def test_fixlane_no_base_does_not_consume_owner_approval(self):
        levels.set_level("send-agent", "ask", product="acme-web")
        ask_id = levels.check_in("send-agent", "fixlane:acme/web#139", product="acme-web", now=NOW)[1]
        answer(ask_id, "approve", NOW)
        self.assertEqual(levels.peek("send-agent", "fixlane:acme/web#139", product="acme-web", now=NOW), "approved")

        config.set_value("fixlane.enabled", "true")
        cand = {
            "repo": "acme/web", "gate_repo": "web", "number": 139, "title": "Fix bug", "body": "",
            "labels": ["factory"], "created_at": "2026-11-01T00:00:00Z",
            "url": "https://github.com/acme/web/issues/139",
            "rcfg": {"product": "acme-web", "path": self.tmp.name}, "base": None,
        }
        rules = {"repos": {"web": {"product": "acme-web", "github": "acme/web", "path": self.tmp.name}}}
        with mock.patch.object(fixlane, "load_rules", return_value=rules), \
             mock.patch.object(fixlane, "get_ready_issues", return_value=[cand]), \
             mock.patch.object(fixlane, "resolve_base", return_value=None):
            res, _ = fixlane.run(dry=False, now=NOW)
        self.assertEqual(res["picked"], [])
        self.assertEqual(levels.peek("send-agent", "fixlane:acme/web#139", product="acme-web", now=NOW), "approved")
        self.assertEqual([i["id"] for i in store.inbox()["items"]], [ask_id])


class EarnedAutonomyTest(LevelsBase):
    """U3: 30-day ask/undo/incident counting, owner-only upgrade suggestions, and auto-downgrade."""

    def _approve_many(self, action, count, *, product=None, project=None, start=NOW, target_prefix="t", consume=False):
        ids = []
        for i in range(count):
            at = start + timedelta(minutes=i * 2)
            verdict, ask_id = levels.check_in(action, f"{target_prefix}-{i}", product=product, project=project, now=at)
            self.assertEqual(verdict, "ask")
            answer(ask_id, "approve", at + timedelta(minutes=1))
            if consume:
                v2, _ = levels.check_in(action, f"{target_prefix}-{i}", product=product, project=project,
                                         now=at + timedelta(minutes=1, seconds=30))
                self.assertEqual(v2, "approved")
            ids.append(ask_id)
        return ids

    def test_counting_approved_declined_undone_and_30_day_window(self):
        levels.set_level("relaunch-agent", "ask", by="owner")
        # 2 approved on p1 (1 consumed, 1 open-answered), 1 approved on product acme-web (no project),
        # 1 declined ("notnow") on p2, 1 closed without answer on p2, 1 unanswered open ask on p1
        self._approve_many("relaunch-agent", 1, project="p1", start=NOW - timedelta(days=2), target_prefix="c", consume=True)
        self._approve_many("relaunch-agent", 1, project="p1", start=NOW - timedelta(days=1), target_prefix="o", consume=False)
        self._approve_many("relaunch-agent", 1, product="acme-web", start=NOW - timedelta(days=1), target_prefix="w", consume=True)

        _, dec_id = levels.check_in("relaunch-agent", "dec-1", project="p2", now=NOW - timedelta(days=1))
        answer(dec_id, "notnow", NOW - timedelta(days=1))
        _, closed_id = levels.check_in("relaunch-agent", "closed-1", project="p2", now=NOW - timedelta(days=1))
        store.resolve_item(closed_id, store.iso(NOW - timedelta(days=1)))
        levels.check_in("relaunch-agent", "wait-1", project="p1", now=NOW)  # unanswered: must not count

        # Old ask outside the 30-day window must not count
        self._approve_many("relaunch-agent", 1, project="p1",
                           start=NOW - timedelta(days=levels.EARNED_AUTONOMY["window_days"] + 2),
                           target_prefix="old", consume=True)

        # Record 1 undo on p1 (and verify pm.json undone is deduplicated, plus 1 legacy pm.json undo on p2)
        levels.record_undo("relaunch-agent", "Owner undid relaunch", project="p1", target="u1", now=NOW - timedelta(hours=3))
        store.write("pm.json", {
            "snoozed": {}, "lastSweep": {}, "auto": {"cap": 3, "busy": 0}, "launches": {}, "sent": {},
            "runs": [{"at": store.iso(NOW - timedelta(hours=3)), "did": [
                {"kind": "relaunch", "target": "u1", "title": "Relaunch u1", "undone": store.iso(NOW - timedelta(hours=3))},
                {"kind": "unit", "target": "p2", "title": "Unit p2", "undone": store.iso(NOW - timedelta(hours=2))},
            ]}],
        })

        earned = levels.earned_autonomy(now=NOW)["scopes"]
        self.assertEqual(earned["global"]["stats"]["relaunch-agent"],
                         {"approved": 3, "declined": 1, "undone": 1, "incidents": 0,
                          "bar": levels.EARNED_AUTONOMY["min_approved"]})
        self.assertEqual(earned["products"]["acme-web"]["stats"]["relaunch-agent"],
                         {"approved": 3, "declined": 0, "undone": 1, "incidents": 0,
                          "bar": levels.EARNED_AUTONOMY["min_approved"]})
        # product-level ask ("w-0") counts in acme-web, not in p1
        self.assertEqual(earned["projects"]["p1"]["stats"]["relaunch-agent"],
                         {"approved": 2, "declined": 0, "undone": 1, "incidents": 0,
                          "bar": levels.EARNED_AUTONOMY["min_approved"]})
        self.assertEqual(earned["projects"]["p2"]["stats"]["relaunch-agent"],
                         {"approved": 0, "declined": 1, "undone": 0, "incidents": 0,
                          "bar": levels.EARNED_AUTONOMY["min_approved"]})
        self.assertEqual(earned["projects"]["p2"]["stats"]["send-agent"]["undone"], 1)

    def test_moot_ask_closed_on_loosen_does_not_count_as_declined(self):
        levels.set_level("relaunch-agent", "ask", by="owner")
        bar = levels.EARNED_AUTONOMY["min_approved"]
        self._approve_many("relaunch-agent", bar, project="p1", start=NOW - timedelta(days=5), consume=True)
        verdict, moot_id = levels.check_in("relaunch-agent", "moot-1", project="p1", now=NOW - timedelta(hours=2))
        self.assertEqual(verdict, "ask")

        # Loosening to allowed makes check_in close the unanswered ask as moot; it must not count as declined
        levels.set_level("relaunch-agent", "allowed", by="owner")
        v_allowed, _ = levels.check_in("relaunch-agent", "moot-1", project="p1", now=NOW - timedelta(hours=1))
        self.assertEqual(v_allowed, "allowed")
        self.assertIn(moot_id, [it["id"] for it in store.inbox()["resolved"]])

        levels.set_level("relaunch-agent", "ask", by="owner")
        gl = levels.earned_autonomy(now=NOW)["scopes"]["global"]
        self.assertEqual(gl["stats"]["relaunch-agent"]["declined"], 0)
        self.assertEqual([u["action"] for u in gl["upgrades"]], ["relaunch-agent"])

    def test_approved_counts_distinct_targets_and_ignores_expired_unused(self):
        levels.set_level("relaunch-agent", "ask", by="owner")
        # 3 repeat approvals for the same target "dup-1" count once
        for d in (6, 4, 2):
            at = NOW - timedelta(days=d)
            v, aid = levels.check_in("relaunch-agent", "dup-1", project="p1", now=at)
            self.assertEqual(v, "ask")
            answer(aid, "approve", at + timedelta(minutes=1))
            v2, _ = levels.check_in("relaunch-agent", "dup-1", project="p1", now=at + timedelta(minutes=2))
            self.assertEqual(v2, "approved")

        # Approval older than APPROVAL_DAYS (7d) and never consumed expired unused: must not count
        exp_at = NOW - timedelta(days=levels.APPROVAL_DAYS + 2)
        _, exp_id = levels.check_in("relaunch-agent", "exp-1", project="p1", now=exp_at)
        answer(exp_id, "approve", exp_at + timedelta(minutes=1))

        # Fresh unused approval (< APPROVAL_DAYS) still counts
        self._approve_many("relaunch-agent", 1, project="p1", start=NOW - timedelta(days=2), target_prefix="fresh", consume=False)

        earned = levels.earned_autonomy(now=NOW)["scopes"]
        self.assertEqual(earned["global"]["stats"]["relaunch-agent"]["approved"], 2)
        self.assertEqual(earned["products"]["acme-web"]["stats"]["relaunch-agent"]["approved"], 2)
        self.assertEqual(earned["projects"]["p1"]["stats"]["relaunch-agent"]["approved"], 2)

    def test_legacy_pm_undo_scan_uses_stored_scope_and_isolates_bad_entries(self):
        store.write("pm.json", {
            "snoozed": {}, "lastSweep": {}, "auto": {"cap": 3, "busy": 0}, "launches": {},
            "sent": {"unstick:feat-x": {"by": "pm", "at": store.iso(NOW - timedelta(hours=5)), "scope": ["acme-web", "p1"]}},
            "runs": [{"at": store.iso(NOW - timedelta(hours=4)), "did": [
                {"kind": "unstick", "target": "feat-x", "title": "Unstick feat-x", "undone": store.iso(NOW - timedelta(hours=4))},
                {"kind": "built", "target": "bad-proto", "title": "Bad", "undone": store.iso(NOW - timedelta(hours=3))},
                {"kind": "close", "target": "p2", "title": "Close p2", "scope": ["acme-api", "p2"], "undone": store.iso(NOW - timedelta(hours=2))},
            ]}],
        })
        with mock.patch.object(pm, "_agent_scope", side_effect=RuntimeError("boom")):
            earned = levels.earned_autonomy(now=NOW)["scopes"]
        self.assertEqual(earned["projects"]["p1"]["stats"]["unstick-feature"]["undone"], 1)
        self.assertEqual(earned["projects"]["p2"]["stats"]["close-project"]["undone"], 1)

    def test_threshold_upgrade_suggestion_dismissal_and_locked_never_suggest(self):
        levels.set_level("relaunch-agent", "ask", by="owner")
        bar = levels.EARNED_AUTONOMY["min_approved"]
        self._approve_many("relaunch-agent", bar - 1, project="p1", start=NOW - timedelta(days=5), consume=True)
        self.assertEqual(levels.earned_autonomy(now=NOW)["scopes"]["global"]["upgrades"], [])

        # One more clean approval reaches the threshold
        self._approve_many("relaunch-agent", 1, project="p1", start=NOW - timedelta(days=1), target_prefix="final", consume=True)
        ups = levels.earned_autonomy(now=NOW)["scopes"]["global"]["upgrades"]
        self.assertEqual([u["action"] for u in ups], ["relaunch-agent"])
        self.assertEqual((ups[0]["from"], ups[0]["to"], ups[0]["approved"], ups[0]["declined"], ups[0]["undone"]),
                         ("ask", "allowed", bar, 0, 0))
        # p1 also has all 14 approvals, but p1 is inheriting 'ask' so p1 sees the suggestion too
        self.assertEqual([u["action"] for u in levels.earned_autonomy(now=NOW)["scopes"]["projects"]["p1"]["upgrades"]],
                         ["relaunch-agent"])

        # Locked actions never get upgrade suggestions, even past the threshold
        self._approve_many("merge-pr", bar + 2, project="p1", start=NOW - timedelta(days=3), target_prefix="m", consume=True)
        self.assertNotIn("merge-pr", {u["action"] for u in levels.earned_autonomy(now=NOW)["scopes"]["global"]["upgrades"]})
        with self.assertRaises(store.FactoryError):
            levels.dismiss_upgrade("merge-pr")

        # Dismiss hides the suggestion for dismiss_days, then resurfaces when dismissal expires
        levels.dismiss_upgrade("relaunch-agent", now=NOW)
        self.assertEqual(levels.earned_autonomy(now=NOW + timedelta(days=1))["scopes"]["global"]["upgrades"], [])

        # A single declined ask blocks the suggestion even when approved >= threshold
        _, dec_id = levels.check_in("relaunch-agent", "declined-one", project="p1", now=NOW)
        answer(dec_id, "notnow", NOW)
        later = NOW + timedelta(days=levels.EARNED_AUTONOMY["dismiss_days"] + 1)
        self.assertEqual(levels.earned_autonomy(now=later)["scopes"]["global"]["upgrades"], [])

    def test_suggestion_never_applies_itself_and_requires_owner(self):
        levels.set_level("relaunch-agent", "ask", by="owner")
        bar = levels.EARNED_AUTONOMY["min_approved"]
        self._approve_many("relaunch-agent", bar + 3, project="p1", start=NOW - timedelta(days=4), consume=True)

        # Suggestion is surfaced in data() and view(), yet the action remains 'ask'
        self.assertEqual([u["action"] for u in levels.data(now=NOW)["earned"]["scopes"]["global"]["upgrades"]], ["relaunch-agent"])
        self.assertEqual([u["action"] for u in levels.view(now=NOW)["earned"]["upgrades"]], ["relaunch-agent"])
        self.assertEqual(levels.level("relaunch-agent"), "ask")
        with self.assertRaises(levels.ActionBlocked) as ctx:
            with levels.gate("relaunch-agent", "next-t", project="p1", now=NOW):
                self.fail("must not run without owner approval")
        self.assertEqual(ctx.exception.level, "ask")

        # Agents / CLI cannot loosen it
        code, _, err = run_cli("levels", "set", "relaunch-agent", "allowed")
        self.assertNotEqual(code, 0)
        self.assertIn("loosens", err)
        self.assertEqual(levels.level("relaunch-agent"), "ask")

        # Only owner accept (POST /api/levels -> by="owner") applies it
        status, body = serve.save_levels({"action": "set", "id": "relaunch-agent", "level": "allowed"})
        self.assertEqual(status, 200)
        self.assertEqual(levels.level("relaunch-agent"), "allowed")
        self.assertEqual(body["levels"]["earned"]["scopes"]["global"]["upgrades"], [])

    def _seed_dead_relaunch_db(self, name="sup_statev2.sqlite"):
        db_path = os.path.join(self.tmp.name, name)
        with sqlite3.connect(db_path) as con:
            for tbl, cols in t3.COLUMNS.items():
                con.execute(f"create table {tbl} ({', '.join(cols)})")
            t_iso = NOW.isoformat().replace("+00:00", "Z")
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        ("t-disp", "p1", "Dispatcher", t_iso, t_iso, None, None, "{}"))
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        ("t-dead", "p1", "Worker (relaunch)", t_iso, t_iso, None, None,
                         json.dumps({"lineage": {"rootThreadId": "t-disp", "parentThreadId": "t-disp"}})))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        ("t-dead", "r1", "failed", t_iso, t_iso, "{}", "antigravity"))
            con.execute("insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                        ("t-dead", "r1", 1, "error", "failed", json.dumps({"failure": {"code": "UNAVAILABLE", "message": "timeout"}})))
        config.set_value("assign.dispatcher", "t-disp")
        config.set_value("supervisor.project", "p1")
        return db_path

    def test_auto_downgrade_on_pm_undo_and_failure_and_owner_recovery(self):
        # 1. PM undo of an Allowed action auto-downgrades it to Ask first
        with mock.patch("factory.assign.dispatcher", return_value="disp-1"), \
             mock.patch("factory.relay.enqueue_message", return_value={"id": "m-1"}):
            store.write("pm.json", {
                "snoozed": {}, "lastSweep": {}, "auto": {"cap": 3, "busy": 0}, "launches": {},
                "sent": {"unit:p1": {"by": "pm", "at": store.iso(NOW - timedelta(hours=2)), "title": "Next unit on p1"}},
                "runs": [{"at": store.iso(NOW - timedelta(hours=2)), "did": [
                    {"rule": "unit", "kind": "unit", "target": "p1", "title": "Next unit on p1",
                     "why": "Unit ready", "at": store.iso(NOW - timedelta(hours=2)), "thread": "Next unit on p1"},
                ]}],
            })
            self.assertEqual(levels.level("send-agent", project="p1"), "allowed")
            pm.undo("unit", "p1", NOW)

        self.assertEqual(levels.level("send-agent"), "ask")
        self.assertEqual(levels.level("send-agent", project="p1"), "ask")
        earned = levels.earned_autonomy(now=NOW)["scopes"]["global"]
        self.assertEqual(earned["stats"]["send-agent"]["undone"], 1)
        self.assertEqual([d["action"] for d in earned["downgrades"]], ["send-agent"])
        self.assertIn("Next unit on p1", earned["downgrades"][0]["reason"])
        evs = store.events(typ="levels.downgraded")["events"]
        self.assertEqual(evs[-1]["action"], "send-agent")

        # Owner can recover via Re-enable Allowed (by="owner"), which clears the downgrade alert
        status, body = serve.save_levels({"action": "set", "id": "send-agent", "level": "allowed"})
        self.assertEqual(status, 200)
        self.assertEqual(levels.level("send-agent"), "allowed")
        self.assertEqual(body["levels"]["earned"]["scopes"]["global"]["downgrades"], [])

        # 2. Failed pm.undo (dispatcher offline) does NOT record an undo or downgrade
        with mock.patch("factory.assign.dispatcher", return_value=None):
            store.write("pm.json", {
                "snoozed": {}, "lastSweep": {}, "auto": {"cap": 3, "busy": 0}, "launches": {},
                "sent": {"unit:p2": {"by": "pm", "at": store.iso(NOW), "title": "Next unit on p2"}},
                "runs": [{"at": store.iso(NOW), "did": [
                    {"rule": "unit", "kind": "unit", "target": "p2", "title": "Next unit on p2",
                     "why": "Unit ready", "at": store.iso(NOW), "thread": "Next unit on p2"},
                ]}],
            })
            with self.assertRaises(pm.DispatcherOffline):
                pm.undo("unit", "p2", NOW)
        self.assertEqual(levels.level("send-agent"), "allowed")
        self.assertEqual(levels.earned_autonomy(now=NOW)["scopes"]["global"]["downgrades"], [])

        # 3. Scoped override downgrade only tightens that scope; ack keeps it at Ask first
        levels.set_level("open-pr", "ask", by="owner")
        levels.set_level("open-pr", "allowed", product="acme-web", by="owner")
        res = levels.record_incident("open-pr", "PR build broke prod", product="acme-web", target="pr-9", now=NOW)
        self.assertEqual((res["downgraded"], res["scope"]), (True, {"type": "product", "id": "acme-web"}))
        self.assertEqual(levels.level("open-pr", product="acme-web"), "ask")
        web_earned = levels.earned_autonomy(now=NOW)["scopes"]["products"]["acme-web"]
        self.assertEqual(web_earned["stats"]["open-pr"]["incidents"], 1)
        self.assertEqual([d["action"] for d in web_earned["downgrades"]], ["open-pr"])

        # Keep at Ask first acknowledges the alert without loosening the level
        status, body = serve.save_levels({"action": "ack-downgrade", "id": "open-pr", "product": "acme-web"})
        self.assertEqual(status, 200)
        self.assertEqual(levels.level("open-pr", product="acme-web"), "ask")
        self.assertEqual(body["levels"]["earned"]["scopes"]["products"]["acme-web"]["downgrades"], [])

        # 4. Supervisor relaunch died twice (driven through supervisor.run) triggers incident auto-downgrade once per thread
        self.assertEqual(levels.level("relaunch-agent"), "allowed")
        db_path = self._seed_dead_relaunch_db()
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_path}):
            rep = supervisor.run(live=True, now=NOW)
            self.assertEqual(levels.level("relaunch-agent"), "ask")
            gl = levels.earned_autonomy(now=NOW)["scopes"]["global"]
            self.assertEqual([d["action"] for d in gl["downgrades"]], ["relaunch-agent"])
            self.assertEqual(gl["stats"]["relaunch-agent"]["incidents"], 1)
            self.assertTrue(any(f["signature"] == "agent:t-dead:dead" and f["did"].startswith("inbox ") for f in rep["findings"]))
            # A follow-up supervisor run does not record a second incident for the same thread
            supervisor.run(live=True, now=NOW + timedelta(minutes=30))
            self.assertEqual(levels.earned_autonomy(now=NOW + timedelta(minutes=30))["scopes"]["global"]["stats"]["relaunch-agent"]["incidents"], 1)

    def test_failed_incident_write_still_files_exactly_one_inbox_item(self):
        db_path = self._seed_dead_relaunch_db("s.sqlite")
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_path}), \
             mock.patch("factory.levels.record_incident", side_effect=RuntimeError("boom")):
            supervisor.run(live=True, now=NOW)
            supervisor.run(live=True, now=NOW + timedelta(minutes=30))
            supervisor.run(live=True, now=NOW + timedelta(hours=30))
        self.assertEqual(len(store.inbox()["items"]), 1)
