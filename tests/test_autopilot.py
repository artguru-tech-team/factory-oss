import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import autopilot, build, cli, serve, sources, store, t3

NOW = datetime(2026, 10, 27, 14, 0, tzinfo=timezone.utc)
WS = "/w/acme-monorepo"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        # never read the machine's real T3 database; tests that need one patch FACTORY_T3_DB themselves
        env = mock.patch.dict(os.environ, {"FACTORY_T3_DB": os.path.join(self.tmp.name, "no-t3.sqlite")})
        env.start()
        self.addCleanup(env.stop)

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
        return err

    def seed(self, pid, thread, goal="build the thing", every_hours=3, enabled=True, max_per_day=4,
             last_nudge_at=None, history=None, **cfg_kw):
        cfg = store.autopilot()
        for k, v in cfg_kw.items():
            cfg[k] = v
        cfg["projects"][pid] = {"thread": thread, "goal": goal, "every_hours": every_hours,
                                "enabled": enabled, "max_per_day": max_per_day,
                                "last_nudge_at": last_nudge_at, "history": history or []}
        store.save_autopilot(cfg)


class AutopilotRunTest(Base):
    def agents(self, **states):
        return {tid: {"state": s, "since": "2026-10-27T12:00:00Z"} for tid, s in states.items()}

    def test_nudges_a_due_idle_project_once(self):
        self.seed("ds", "idle1")
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async") as tr:
            summary, text = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "nudged"})
        me.assert_called_once_with("idle1", autopilot.nudge_text("build the thing", "ds"), kind="autopilot", label=None)
        tr.assert_not_called()  # run enqueues only; the CLI delivers synchronously
        # not due again before every_hours
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async") as tr:
            summary, text = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {})
        me.assert_not_called()
        tr.assert_not_called()

    def test_skips_working_waiting_done_gone(self):
        self.seed("w", "t-working")
        self.seed("q", "t-waiting")
        self.seed("s", "t-stalled")
        self.seed("f", "t-failed")
        self.seed("g", "t-gone")
        self.seed("d", "thread:delegated-task:x")  # saved before delegates were refused
        agents = self.agents(**{"t-working": "running", "t-waiting": "waiting", "t-stalled": "stalled",
                                "t-failed": "failed", "thread:delegated-task:x": "done"})
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {
            "d": autopilot.NOT_DRIVABLE_SKIP,
            "f": "skipped failed: check the session", "g": "skipped thread gone",
            "q": "skipped waiting on you", "s": "skipped working", "w": "skipped working"})
        me.assert_not_called()

    def test_skips_waiting_for_goal_and_no_goal(self):
        self.seed("ask", "t-ask")
        self.seed("nog", "t-nog")
        cfg = store.autopilot()
        cfg["projects"]["ask"]["goal_status"] = "asked"
        cfg["projects"]["ask"]["goal"] = ""
        cfg["projects"]["nog"]["goal_status"] = "set"
        cfg["projects"]["nog"]["goal"] = ""
        store.save_autopilot(cfg)
        agents = self.agents(**{"t-ask": "done", "t-nog": "done"})
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"]["ask"], "skipped waiting for goal")
        self.assertEqual(summary["results"]["nog"], "skipped no goal set")
        me.assert_not_called()

    def test_skips_waiting_on_unresolved_inbox_item(self):
        self.seed("ds", "idle1")
        box = store.inbox()
        box["items"].append({"id": "a1", "project": "ds", "kind": "action", "title": "T",
                             "thread": "idle1", "options": [["done", "Done"], ["blocked", "Blocked"]]})
        store.write("inbox.json", box)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped waiting on you: answer a1"})
        me.assert_not_called()
        # once answered it waits on the agent, not on you: the session is nudged
        store.write("answers.json", {"a1": {"choice": "blocked", "note": "", "at": "2026-10-27T13:00:00Z"}})
        self.assertEqual(autopilot.open_inbox_threads(), {})
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "nudged"})
        me.assert_called_once()

    def test_an_open_item_does_not_stop_a_project_with_other_work(self):
        self.seed("ds", "idle1")
        box = store.inbox()
        box["items"].append({"id": "a1", "project": "ds", "kind": "action", "title": "T",
                             "thread": "idle1", "options": [["done", "Done"], ["blocked", "Blocked"]]})
        store.write("inbox.json", box)

        def run(phases, state="done"):
            ds = {"id": "ds", "product": "acme", "kind": "build", "phases": phases}
            cfg = store.autopilot()
            cfg["projects"]["ds"].pop("last_nudge_at", None)
            store.save_autopilot(cfg)
            with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1=state)), \
                 mock.patch.object(store, "projects", return_value=[ds]), \
                 mock.patch("factory.relay.enqueue_message") as me, \
                 mock.patch("factory.relay.trigger_delivery_async"):
                summary, _ = autopilot.run(now=NOW)
                return summary["results"]["ds"], me.call_args and me.call_args[0][1], autopilot.deliverable("idle1")

        stuck = {"name": "One", "merged": 1, "inPR": 1, "blocked": 1, "total": 3}
        later = {"name": "Two", "merged": 0, "total": 1}
        waits = ("skipped waiting on you: answer a1", None, False)
        self.assertEqual(run([stuck]), waits)
        for phases in ([{**stuck, "blocked": 0}], [stuck, later]):  # free in the current phase, or in a later one
            result, text, deliver = run(phases)
            self.assertEqual((result, deliver), ("nudged", True))  # the relay's own check agrees
            self.assertIn("Still waiting on the owner: a1. Do not file them again", text)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch.object(store, "projects", return_value=[{"id": "ds", "product": "acme", "kind": "build", "phases": [later]}]), \
             mock.patch("factory.relay.enqueue_message") as me, mock.patch("factory.relay.trigger_delivery_async"):
            self.assertTrue(autopilot.nudge_project("ds", now=NOW)["delivered"])
        self.assertIn("Still waiting on the owner: a1.", me.call_args[0][1])
        box["items"][-1]["from"] = "scan"  # chatscan would close it unanswered after any new message in the session
        store.write("inbox.json", box)
        self.assertEqual(run([later]), waits)
        box["items"][-1].pop("from")
        store.write("inbox.json", box)
        self.assertEqual(run([stuck, later], "waiting"), ("skipped waiting on you: answer a1", None, False))  # T3's own question
        store.write("protos.json", [{"id": "acme-panel", "product": "acme", "feature": "Panel", "project": "ds",
                                     "versions": [{"v": 1, "status": "waiting", "url": "https://proto.acme.test/p"}]}])
        self.assertEqual(run([later]), waits)  # nothing may be built before the prototype is validated

    def test_skips_waiting_on_delegated_child_thread_inbox_item(self):
        from tests import test_t3
        db = os.path.join(self.tmp.name, "statev2.sqlite")
        test_t3.fixture(db)
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
            self.seed("ds", "orch")
            box = store.inbox()
            box["items"].append({"id": "a1", "project": "ds", "kind": "action", "title": "T",
                                 "thread": "thread:delegated-task:a", "options": [["done", "Done"], ["blocked", "Blocked"]]})
            store.write("inbox.json", box)
            with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(orch="done")), \
                 mock.patch("factory.relay.enqueue_message") as me, \
                 mock.patch("factory.relay.trigger_delivery_async"):
                summary, _ = autopilot.run(now=NOW)
            self.assertEqual(summary["results"], {"ds": "skipped waiting on you: answer a1"})
            me.assert_not_called()

    def test_a_nudge_says_the_project_may_not_build_before_its_prototype_is_validated(self):
        self.seed("ds", "idle1")
        ds = {"id": "ds", "product": "acme", "phases": [{"name": "One", "merged": 0, "total": 2}]}
        texts = []
        for k, status in enumerate(("sent-back", "validated")):
            store.write("protos.json", [{"id": "acme-panel", "product": "acme", "feature": "Panel", "project": "ds",
                                         "versions": [{"v": 1, "status": status}]}])
            with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
                 mock.patch("factory.store.find_project", return_value=ds), \
                 mock.patch("factory.effort.project_workers", return_value=3), \
                 mock.patch("factory.relay.enqueue_message") as me, mock.patch("factory.relay.trigger_delivery_async"):
                autopilot.run(now=NOW + timedelta(hours=4 * k))
            texts.append(me.call_args[0][1])
        plain = autopilot.nudge_text("build the thing", "ds")
        self.assertEqual(texts[1], autopilot.nudge_text("build the thing", "ds", workers=3))
        self.assertTrue(texts[0].startswith("Project ds may not build yet. Its prototype acme-panel v1 was sent back"), texts[0])
        self.assertTrue(texts[0].endswith(plain))

    def test_running_workers_block_a_re_nudge(self):
        self.seed("ds", "idle1")
        agents = self.agents(idle1="done")
        agents["idle1"]["workers_running"] = 2
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped workers running"})
        me.assert_not_called()

    def test_working_session_with_workers_reports_working(self):
        self.seed("ds", "busy")
        agents = self.agents(busy="running")
        agents["busy"]["workers_running"] = 1
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"), mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped working"})

    def test_workers_shape_the_nudge(self):
        one = autopilot.nudge_text("ship it", "ds", "the CLI")
        self.assertEqual(autopilot.nudge_text("ship it", "ds", "the CLI", 1), one)
        self.assertNotIn("workers", one)
        three = autopilot.nudge_text("ship it", "ds", "the CLI", 3)
        self.assertIn("up to 3 workers", three)
        self.assertTrue(three.endswith("run `factory autopilot done ds`."))
        self.seed("ds", "idle1")
        cfg = store.autopilot()
        cfg["projects"]["ds"]["workers"] = 3
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            autopilot.run(now=NOW)
        self.assertIn("up to 3 workers", me.call_args[0][1])

    def test_reviewer_in_nudge_text(self):
        from factory import effort
        # Default 'you' is omitted from nudge text
        t_default = autopilot.nudge_text("ship it", "ds", "the CLI", reviewer="You")
        self.assertNotIn("Assigned reviewer", t_default)

        # Non-default reviewer is included
        t_alex = autopilot.nudge_text("ship it", "ds", "the CLI", reviewer="Alex")
        self.assertIn("Assigned reviewer for this project is Alex.", t_alex)

        # Event nudge text with reviewer
        ev_text = autopilot.event_nudge_text([{"text": "CI passed."}], "goal", reviewer="Alex")
        self.assertIn("Assigned reviewer for this project is Alex.", ev_text)

        # _queue picks up assigned reviewer
        self.seed("ds", "idle1")
        effort.set_reviewer_assignment("ds", "alex", check_project=False)
        nudges = []
        cfg = store.autopilot()
        autopilot._queue("nudge", cfg["projects"]["ds"], "ds", nudges)
        self.assertEqual(len(nudges), 1)
        self.assertIn("Assigned reviewer for this project is Alex.", nudges[0][1])

        # the team's reviewer comes first
        store.write("config.json", {**store.read("config.json", {}), "team": {"people": {
            "sam": {"email": "sam@example.com", "name": "Sam", "role": "owner", "projects": {"ds": "reviewer"}}}}})
        nudges = []
        autopilot._queue("nudge", cfg["projects"]["ds"], "ds", nudges)
        self.assertIn("Assigned reviewer for this project is Sam.", nudges[0][1])

    def test_nudge_skips_paused_project_in_effort_dial(self):
        from factory import effort
        self.seed("ds_paused", "idle_p")
        effort.set_level("ds_paused", 0, check_project=False)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle_p="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds_paused": "skipped paused in effort dial"})
        me.assert_not_called()

    def test_deliverable_skips_paused_project(self):
        from factory import effort
        self.seed("ds_paused", "idle_p")
        effort.set_level("ds_paused", 0, check_project=False)
        self.assertFalse(autopilot.deliverable("idle_p"))
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle_p="done")):
            self.assertTrue(autopilot.deliverable("idle_p", forced=True))

    def test_store_rejects_bad_workers(self):
        for bad in (9, 0, True, "2"):
            self.seed("ds", "idle1")
            cfg = store.autopilot()
            cfg["projects"]["ds"]["workers"] = bad
            store.save_autopilot(cfg)
            with self.assertRaises(store.FactoryError):
                store.autopilot()
            os.remove(store.path(store.AUTOPILOT_REL))

    def test_per_project_cap(self):
        self.seed("ds", "idle1", max_per_day=1)
        cfg = store.autopilot()
        cfg["projects"]["ds"]["nudged_on"] = {NOW.date().isoformat(): 1}
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped project cap (1/1 today)"})
        me.assert_not_called()

    def test_caps_do_not_depend_on_history_length(self):
        # a long history full of today's "nudged" rows must not cap: caps read nudged_on only
        self.seed("ds", "idle1", max_per_day=4,
                  history=[{"at": store.iso(NOW), "result": "nudged"} for _ in range(100)])
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "nudged"})
        me.assert_called_once()

    def test_global_cap(self):
        self.seed("a", "idle-a")
        self.seed("b", "idle-b", daily_cap=1)
        with mock.patch.object(autopilot, "agent_rows",
                               return_value=self.agents(**{"idle-a": "done", "idle-b": "done"})), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"a": "nudged", "b": "skipped daily cap (1/1 across projects)"})
        me.assert_called_once()

    def test_the_project_cap_is_named_before_the_daily_cap(self):
        # both limits reached: the project's own cap is the one reported
        self.seed("ds", "idle1", max_per_day=4, daily_cap=4)
        cfg = store.autopilot()
        cfg["projects"]["ds"]["nudged_on"] = {NOW.date().isoformat(): 4}
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped project cap (4/4 today)"})
        me.assert_not_called()

    def test_the_two_cap_results_stay_separate_in_history(self):
        entry = {"history": []}
        autopilot._record(entry, "skipped project cap (4/4 today)", NOW, "ds")
        autopilot._record(entry, "skipped daily cap (12/12 across projects)", NOW, "ds")
        autopilot._record(entry, "skipped daily cap (12/12 across projects)", NOW, "ds")
        self.assertEqual([h["result"] for h in entry["history"]],
                         ["skipped project cap (4/4 today)", "skipped daily cap (12/12 across projects)"])

    def test_paused_run_does_nothing(self):
        self.seed("ds", "idle1")
        cfg = store.autopilot()
        cfg["paused"] = True
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, text = autopilot.run(now=NOW)
        self.assertTrue(summary["paused"])
        self.assertEqual(summary["results"], {})
        self.assertIn("paused", text)
        me.assert_not_called()

    def test_sensitive_goal_is_nudged_with_the_gate_line_and_no_inbox_item(self):
        self.seed("ds", "idle1", goal="Merge develop into main and deploy")
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"]["ds"], "nudged")
        self.assertIn(autopilot.GATE, me.call_args.args[1])
        self.assertEqual([it for it in store.inbox()["items"] if it.get("from") == "autopilot"], [])

    def test_ordinary_goal_nudge_has_no_gate_line(self):
        self.assertNotIn(autopilot.GATE, autopilot.nudge_text("build the thing", "ds"))

    def test_word_list_whole_words_and_normalisation(self):
        for goal in ("merge to main", "PROD", "ｐｒｏｄ", "wallet", "payouts", "deploy"):
            self.assertTrue(autopilot.touches_sensitive(goal), goal)
        for goal in ("product", "reproduce", "productivity", "build the thing", ""):
            self.assertFalse(autopilot.touches_sensitive(goal), goal)

    def test_history_dedupes_repeated_skip(self):
        self.seed("ds", "t-working")
        agents = self.agents(**{"t-working": "running"})
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"), \
             mock.patch("factory.relay.trigger_delivery_async"):
            autopilot.run(now=NOW)
            autopilot.run(now=NOW)
        self.assertEqual([h["result"] for h in store.autopilot()["projects"]["ds"]["history"]],
                         ["skipped working"])

    def test_history_keeps_every_nudge(self):
        self.seed("ds", "idle1", max_per_day=10)
        later = NOW + timedelta(hours=3)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message"), \
             mock.patch("factory.relay.trigger_delivery_async"):
            autopilot.run(now=NOW)
            autopilot.run(now=later)
        self.assertEqual([h["result"] for h in store.autopilot()["projects"]["ds"]["history"]],
                         ["nudged", "nudged"])

    def test_skips_when_earlier_nudge_undelivered(self):
        self.seed("ds", "idle1")
        store.write("relay.json", [{"id": "m-1", "thread": "idle1", "kind": "autopilot",
                                    "state": "sent", "at": store.iso(NOW)}])
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "skipped earlier nudge not delivered yet"})
        me.assert_not_called()

    def test_automatic_run_goal_survives_a_page_save_and_its_nudge_omits_done(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "run", "--name", "DS"])
        self.seed("ds", "idle1")
        cfg = store.autopilot()
        cfg["projects"]["ds"]["goal_source"] = "auto"
        store.save_autopilot(cfg)
        same = cfg["projects"]["ds"]["goal"]
        code, _ = serve.save_autopilot({"action": "save", "project": "ds", "goal": same, "every_hours": 6})
        self.assertEqual((code, store.autopilot()["projects"]["ds"]["goal_source"]), (200, "auto"))
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            autopilot.run(now=NOW)
        self.assertNotIn("autopilot done", me.call_args[0][1])
        serve.save_autopilot({"action": "save", "project": "ds", "goal": "one thing"})
        self.assertEqual(store.autopilot()["projects"]["ds"]["goal_source"], "page")

    def test_nudge_text_uses_goal_source_and_no_owner_name(self):
        self.seed("ds", "idle1")
        cfg = store.autopilot()
        cfg["projects"]["ds"]["goal_source"] = "cli"
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=self.agents(idle1="done")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            autopilot.run(now=NOW)
        args, kwargs = me.call_args
        self.assertEqual(kwargs.get("kind"), "autopilot")
        self.assertIn("goal set from the CLI", args[1])
        self.assertNotIn("the owner", args[1])
        # default source is the dashboard
        self.assertIn("goal set from the dashboard", autopilot.nudge_text("g", "ds"))

    def test_t3_failure_skips_all_and_does_not_crash(self):
        self.seed("ds", "idle1")
        with mock.patch.object(autopilot, "agent_rows", side_effect=store.FactoryError("T3 database not found")), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {"ds": "T3 unreadable"})
        me.assert_not_called()

    def test_autopilot_shape_check_requires_fields(self):
        for field, bad in (("every_hours", "3"), ("max_per_day", "4"), ("enabled", 1),
                           ("history", "not-a-list"), ("history", ["not-a-dict"]),
                           ("nudged_on", "not-a-dict")):
            # the previous iteration left a corrupt file: start from a fresh valid config
            store.write("autopilot.json", {"paused": False, "pausedAt": None, "daily_cap": 12,
                                           "projects": {}})
            self.seed("ds", "t1")
            cfg = store.autopilot()
            cfg["projects"]["ds"][field] = bad
            store.save_autopilot(cfg)
            with self.assertRaises(store.FactoryError):
                store.autopilot()


class AutopilotCliTest(Base):
    def setUp(self):
        super().setUp()
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])

    def test_add_refuses_unknown_project_and_bad_interval(self):
        self.assertIn("no project 'nope'", self.fails("autopilot", "add", "nope", "--thread", "t", "--goal", "g"))
        self.assertIn("every_hours must be one of", self.fails("autopilot", "add", "ds", "--thread", "t", "--goal", "g", "--every", "5"))
        self.assertIn("--goal", self.fails("autopilot", "add", "ds", "--thread", "t", "--goal", "  "))

    def test_add_refuses_dead_or_subagent_thread(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            self.assertIn("not a live T3 thread", self.fails("autopilot", "add", "ds", "--thread", "dead", "--goal", "g"))
            self.assertIn(autopilot.NOT_DRIVABLE, self.fails("autopilot", "add", "ds", "--thread", "thread:provider:x", "--goal", "g"))
            self.assertIn(autopilot.NOT_DRIVABLE, self.fails("autopilot", "add", "ds", "--thread", "thread:delegated-task:x", "--goal", "g"))
            # --force adds it anyway
            e = self.ok("autopilot", "add", "ds", "--thread", "dead", "--goal", "g", "--force", "--off")
            self.assertEqual((e["thread"], e["enabled"]), ("dead", False))
            # set --thread is checked the same way
            self.assertIn(autopilot.NOT_DRIVABLE, self.fails("autopilot", "set", "ds", "--thread", "thread:delegated-task:x"))

    def test_one_session_cannot_drive_two_projects(self):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ds2", "--product", "bk", "--kind", "build", "--name", "DS2"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}, "t2": {}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
            self.assertIn("already runs autopilot for 'ds'",
                          self.fails("autopilot", "add", "ds2", "--thread", "t1", "--goal", "g2"))
            self.ok("autopilot", "add", "ds2", "--thread", "t2", "--goal", "g2")
            self.assertIn("already runs autopilot for 'ds'", self.fails("autopilot", "set", "ds2", "--thread", "t1"))
            self.ok("autopilot", "set", "ds", "--thread", "t1")   # re-setting its own session is fine

    def test_add_set_done_remove_lifecycle(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}):
            e = self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
            self.assertEqual((e["thread"], e["goal"], e["every_hours"], e["enabled"]), ("t1", "g1", 3, True))
            self.assertIn("already on autopilot", self.fails("autopilot", "add", "ds", "--thread", "t1", "--goal", "x"))
            e = self.ok("autopilot", "set", "ds", "--goal", "g2", "--every", "6", "--off")
            self.assertEqual((e["goal"], e["every_hours"], e["enabled"]), ("g2", 6, False))
            e = self.ok("autopilot", "set", "ds", "--on")
            self.assertTrue(e["enabled"])
        lst = self.ok("autopilot", "list")
        self.assertIn("ds", lst["projects"])
        p = store.find_project("ds")
        p["phases"] = [{"name": "A", "total": 1, "merged": 1}]
        store.save_project(p)
        self.ok("autopilot", "done", "ds")
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])
        self.assertEqual(store.autopilot()["projects"]["ds"]["history"][-1]["result"], "done")
        self.ok("autopilot", "remove", "ds")
        self.assertNotIn("ds", store.autopilot()["projects"])
        self.assertIn("not on autopilot", self.fails("autopilot", "set", "ds", "--goal", "x"))

    def test_done_refuses_unfinished_or_ongoing_and_allows_done_or_closed(self):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ops", "--product", "bk", "--kind", "run", "--name", "Ops"])
            cli.main(["project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Loop"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}, "t2": {}, "t3": {}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
            self.ok("autopilot", "add", "ops", "--thread", "t2", "--goal", "g2")
            self.ok("autopilot", "add", "lp", "--thread", "t3", "--goal", "g3")

        # open build project with plan units left refuses
        p = store.find_project("ds")
        p["phases"] = [{"name": "A", "total": 2, "merged": 1}]
        store.save_project(p)
        err = self.fails("autopilot", "done", "ds")
        self.assertIn("still has plan units open: finish them, or close the project with factory project close", err)
        self.assertTrue(store.autopilot()["projects"]["ds"]["enabled"])

        # the automatic goal of a run or loop project is never met: refused, and its nudge omits done
        cfg = store.autopilot()
        for pid in ("ops", "lp"):
            cfg["projects"][pid]["goal_source"] = "auto"
        store.save_autopilot(cfg)
        for pid, kind in (("ops", "run"), ("lp", "loop")):
            self.assertIn(f"automatic goal of a {kind} project", self.fails("autopilot", "done", pid))
            self.assertTrue(store.autopilot()["projects"][pid]["enabled"])
            self.assertTrue(autopilot.rolling(cfg["projects"][pid], pid))
        self.assertNotIn("autopilot done", autopilot.nudge_text("g", "ops", can_done=False))

        # a goal written by hand has an end, whatever the kind of project
        for pid in ("ops", "lp"):
            self.ok("autopilot", "set", pid, "--goal", "one thing")
            self.assertFalse(autopilot.rolling(store.autopilot()["projects"][pid], pid))
            self.ok("autopilot", "done", pid)
            self.assertFalse(store.autopilot()["projects"][pid]["enabled"])

        # build project with pm.done == True succeeds
        p["phases"] = [{"name": "A", "total": 2, "merged": 2}]
        store.save_project(p)
        self.ok("autopilot", "done", "ds")
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])

        # closed project succeeds (even for run kind)
        ops = store.find_project("ops")
        ops["closedAt"] = "2026-10-27T12:00:00Z"
        store.save_project(ops)
        self.ok("autopilot", "done", "ops")
        self.assertFalse(store.autopilot()["projects"]["ops"]["enabled"])

    def test_done_refuses_open_project_with_next_items(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
        p = store.find_project("ds")
        p["phases"] = [{"name": "A", "total": 2, "merged": 1}]
        p["next"] = ["launch in prod", "announce release"]
        store.save_project(p)

        self.assertIn("still has plan units open", self.fails("autopilot", "done", "ds"))

        p["phases"] = [{"name": "A", "total": 2, "merged": 2}]
        store.save_project(p)
        err = self.fails("autopilot", "done", "ds")
        self.assertIn("ds still lists 2 next item(s): plan them as a phase and build them, "
                      "drop them from next, or close the project with factory project close", err)
        self.assertTrue(store.autopilot()["projects"]["ds"]["enabled"])

        p["next"] = []
        store.save_project(p)
        self.ok("autopilot", "done", "ds")
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])
        self.assertEqual(store.autopilot()["projects"]["ds"]["history"][-1]["result"], "done")

        # closed project with next items still succeeds
        self.ok("autopilot", "set", "ds", "--on")
        p["next"] = ["launch in prod"]
        p["closedAt"] = "2026-10-27T12:00:00Z"
        store.save_project(p)
        self.ok("autopilot", "done", "ds")
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])

    def test_done_allows_hand_goal_on_run_project_with_next_items(self):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ops", "--product", "bk", "--kind", "run", "--name", "Ops"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t2": {}}):
            self.ok("autopilot", "add", "ops", "--thread", "t2", "--goal", "fix the login bug")
        p = store.find_project("ops")
        p["next"] = ["bug lane item"]
        store.save_project(p)
        self.ok("autopilot", "done", "ops")
        self.assertFalse(store.autopilot()["projects"]["ops"]["enabled"])

    def test_set_on_off_records_history(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
        p = store.find_project("ds")
        p["phases"] = [{"name": "A", "total": 1, "merged": 1}]
        store.save_project(p)
        self.ok("autopilot", "done", "ds")
        self.ok("autopilot", "set", "ds", "--on")
        self.ok("autopilot", "set", "ds", "--on")  # no change: no second line
        self.ok("autopilot", "set", "ds", "--off")
        self.assertEqual([h["result"] for h in store.autopilot()["projects"]["ds"]["history"]],
                         ["done", "turned on", "turned off"])
        autopilot.set_enabled("ds", True)
        self.assertEqual(store.autopilot()["projects"]["ds"]["history"][-1]["result"], "turned on")

    def test_cap(self):
        self.ok("autopilot", "cap", "30")
        self.assertEqual(store.autopilot()["daily_cap"], 30)
        self.assertIn("bad cap", self.fails("autopilot", "cap", "0"))
        self.assertEqual(store.autopilot()["daily_cap"], 30)

    def test_workers_flag(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1", "--workers", "3")
        self.assertEqual(store.autopilot()["projects"]["ds"]["workers"], 3)
        self.assertIn("bad --workers", self.fails("autopilot", "set", "ds", "--workers", "5"))
        self.assertIn("bad --workers", self.fails("autopilot", "set", "ds", "--workers", "0"))
        self.ok("autopilot", "set", "ds", "--workers", "1")
        self.assertEqual(store.autopilot()["projects"]["ds"]["workers"], 1)

    def test_pause_and_resume(self):
        self.ok("autopilot", "pause")
        self.assertTrue(store.autopilot()["paused"])
        self.assertIsNotNone(store.autopilot()["pausedAt"])
        self.ok("autopilot", "resume")
        self.assertFalse(store.autopilot()["paused"])

    def test_run_delivers_synchronously(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}):
            self.ok("autopilot", "add", "ds", "--thread", "t1", "--goal", "g1")
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message"), \
             mock.patch("factory.relay.send_queued") as sq:
            self.ok("autopilot", "run")
        sq.assert_called_once()
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message"), \
             mock.patch("factory.relay.send_queued") as sq:
            self.ok("autopilot", "run", "--dry-run")
        sq.assert_not_called()

    def test_add_with_ask_and_propose_lifecycle(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}), \
             mock.patch("factory.relay.enqueue_message") as me:
            e = self.ok("autopilot", "add", "ds", "--thread", "t1", "--ask")
            self.assertEqual((e["thread"], e["goal"], e["enabled"], e["goal_status"]), ("t1", "", False, "asked"))
            self.assertIsNotNone(e.get("asked_at"))
            me.assert_called_once()
            args, kwargs = me.call_args
            self.assertEqual(args[0], "t1")
            self.assertIn("factory autopilot propose ds", args[1])

        # session reports busy error
        e = self.ok("autopilot", "propose", "ds", "--error", "busy")
        self.assertEqual(e["goal_status"], "busy")
        self.assertIsNone(e.get("proposal"))
        self.assertEqual(store.autopilot()["projects"]["ds"]["history"][-1]["result"], "proposal error: busy")

        # invalid error
        self.assertIn("invalid choice", self.fails("autopilot", "propose", "ds", "--error", "invalid"))

        # session proposes a goal
        e = self.ok("autopilot", "propose", "ds", "Finish fee-model and PR", "--why", "90% done")
        self.assertEqual(e["goal_status"], "proposed")
        self.assertEqual(e["proposal"]["goal"], "Finish fee-model and PR")
        self.assertEqual(e["proposal"]["why"], "90% done")
        self.assertEqual(store.autopilot()["projects"]["ds"]["history"][-1]["result"], "proposed goal: Finish fee-model and PR")

        # propose with no goal and no error fails
        self.assertIn("goal text is required", self.fails("autopilot", "propose", "ds"))

        # setting a goal by hand clears the proposal and marks it set
        e = self.ok("autopilot", "set", "ds", "--goal", "Final goal", "--on")
        self.assertEqual((e["goal"], e["goal_status"], e["enabled"]), ("Final goal", "set", True))
        self.assertIsNone(e.get("proposal"))


class AutopilotServeTest(Base):
    def test_validation_400s(self):
        for patch in ([], None, "x", {"action": "bogus"}, {"action": "toggle", "project": 1},
                      {"action": "toggle", "project": "ds", "enabled": "yes"},
                      {"action": "save"}, {"action": "save", "project": "ds", "every_hours": 7},
                      {"action": "add", "project": "ds"}, {"action": "add", "project": "ds", "thread": "t",
                       "goal": "g", "every_hours": 9, "enabled": False},
                      {"action": "send"}):
            code, body = serve.save_autopilot(patch)
            self.assertEqual(code, 400, patch)
            self.assertIn("error", body)

    def test_add_validates_goal_and_thread(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])
        code, body = serve.save_autopilot({"action": "add", "project": "nope", "thread": "t", "goal": "g", "enabled": True})
        self.assertEqual(code, 400)
        self.assertIn("no project", body["error"])
        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            code, body = serve.save_autopilot({"action": "add", "project": "ds", "thread": "t", "goal": "g", "enabled": True})
            self.assertEqual(code, 400)
            self.assertIn("not a live T3 thread", body["error"])
        # a session already driven by another project is refused (two goals = two nudges a run)
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ds2", "--product", "bk", "--kind", "build", "--name", "DS2"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}):
            self.assertEqual(serve.save_autopilot({"action": "add", "project": "ds", "thread": "t1", "goal": "g"})[0], 200)
            code, body = serve.save_autopilot({"action": "add", "project": "ds2", "thread": "t1", "goal": "g"})
            self.assertEqual(code, 409)
            self.assertIn("already runs autopilot for 'ds'", body["error"])
        # a live delegate worker is still refused: autopilot drives the session that started it
        dlg = "thread:delegated-task:x"
        with mock.patch.object(autopilot, "agent_rows", return_value={dlg: {"state": "failed"}}):
            code, body = serve.save_autopilot({"action": "add", "project": "ds", "thread": dlg, "goal": "g", "enabled": True})
            self.assertEqual(code, 400)
            self.assertIn("delegate", body["error"])

    def test_only_top_level_sessions_are_drivable(self):
        self.assertTrue(autopilot.drivable("6f1c2d3e-top-level"))
        for t in ("thread:delegated-task:x", "thread:provider:claudeAgent:sub", "thread:project:p1:run1", None, ""):
            self.assertFalse(autopilot.drivable(t), t)

    def test_add_toggle_save_pause_resume(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}):
            code, body = serve.save_autopilot({"action": "add", "project": "ds", "thread": "t1",
                                               "goal": "g1", "every_hours": 6, "enabled": False})
        self.assertEqual(code, 200)
        self.assertEqual((body["goal"], body["every_hours"], body["enabled"]), ("g1", 6, False))
        code, body = serve.save_autopilot({"action": "toggle", "project": "ds", "enabled": True})
        self.assertEqual((code, body["enabled"]), (200, True))
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "goal": "g2", "every_hours": 12})
        self.assertEqual((code, body["goal"], body["every_hours"]), (200, "g2", 12))
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "workers": 2})
        self.assertEqual((code, body["workers"]), (200, 2))
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "workers": 7})
        self.assertEqual(code, 400)
        self.assertIn("bad --workers", body["error"])
        self.assertEqual(store.autopilot()["projects"]["ds"]["workers"], 2)
        code, body = serve.save_autopilot({"action": "pause"})
        self.assertEqual((code, body["paused"]), (200, True))
        code, body = serve.save_autopilot({"action": "resume"})
        self.assertEqual((code, body["paused"]), (200, False))

    def test_save_autopilot_ask_and_proposal_lifecycle(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])

        # Add with ask: true
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "add", "project": "ds", "thread": "t1", "ask": True})
            self.assertEqual(code, 200)
            self.assertEqual((body["goal"], body["goal_status"], body["enabled"]), ("", "asked", False))
            me.assert_called_once()

        # Cannot toggle on when goal is not set
        code, body = serve.save_autopilot({"action": "toggle", "project": "ds", "enabled": True})
        self.assertEqual(code, 400)
        self.assertIn("cannot enable autopilot without a set goal", body["error"])

        # Propose via API
        code, body = serve.save_autopilot({"action": "propose", "project": "ds", "goal": "Ship feature", "why": "Ready"})
        self.assertEqual(code, 200)
        self.assertEqual(body["goal_status"], "proposed")
        self.assertEqual(body["proposal"]["goal"], "Ship feature")

        # Use proposal via save with use_proposal: true
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "use_proposal": True})
        self.assertEqual(code, 200)
        self.assertEqual((body["goal"], body["goal_status"]), ("Ship feature", "set"))
        self.assertIsNone(body.get("proposal"))

        # Now toggling on succeeds
        code, body = serve.save_autopilot({"action": "toggle", "project": "ds", "enabled": True})
        self.assertEqual((code, body["enabled"]), (200, True))

        # Ask again via action: ask with note
        with mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "ask", "project": "ds", "note": "split into two"})
            self.assertEqual(code, 200)
            self.assertEqual(body["goal_status"], "asked")
            me.assert_called_once()
            self.assertIn("split into two", me.call_args[0][1])

    def test_send_on_waiting_thread_skips(self):
        self.seed("ds", "wait1")
        with mock.patch.object(autopilot, "agent_rows", return_value={"wait1": {"state": "waiting"}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual(code, 200)
        self.assertEqual((body["result"], body["delivered"]), ("skipped waiting on you", False))
        me.assert_not_called()
        # an open inbox item on the session: the answer names it, so the page can ask "Send anyway?"
        box = store.inbox()
        box["items"].append({"id": "d45", "project": "ds", "kind": "urgent", "title": "T", "thread": "wait1",
                             "options": [["a", "A"]]})
        store.write("inbox.json", box)
        with mock.patch.object(autopilot, "agent_rows", return_value={"wait1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual((body["result"], body["delivered"], body["waitingOn"]),
                         ("skipped waiting on you: answer d45", False, ["d45"]))
        me.assert_not_called()

    def test_confirmed_send_on_waiting_thread_nudges(self):
        self.seed("ds", "wait1")
        with mock.patch.object(autopilot, "agent_rows", return_value={"wait1": {"state": "waiting"}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "send", "project": "ds", "confirmed": True})
        self.assertEqual((code, body["result"], body["delivered"]), (200, "nudged", True))
        me.assert_called_once()
        self.assertEqual(me.call_args.kwargs["label"], "forced")  # the relay lets it through to a waiting session

    def test_send_idle_nudges(self):
        self.seed("ds", "idle1")
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async") as tr:
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual(code, 200)
        self.assertEqual((body["result"], body["delivered"]), ("nudged", True))
        me.assert_called_once_with("idle1", autopilot.nudge_text("build the thing", "ds"), kind="autopilot", label=None)
        tr.assert_called_once()

    def test_send_respects_pause_and_disabled(self):
        self.seed("ds", "idle1")
        cfg = store.autopilot()
        cfg["paused"] = True
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message") as me:
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual((code, body["result"], body["delivered"]), (200, "paused", False))
        me.assert_not_called()
        cfg = store.autopilot()
        cfg["paused"] = False
        cfg["projects"]["ds"]["enabled"] = False
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message") as me:
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual((code, body["result"], body["delivered"]),
                         (200, "skipped: autopilot off for this project", False))
        me.assert_not_called()

    def test_send_skips_undelivered_nudge(self):
        self.seed("ds", "idle1")
        store.write("relay.json", [{"id": "m-1", "thread": "idle1", "kind": "autopilot",
                                    "state": "queued", "at": store.iso(NOW)}])
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done"}}), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_autopilot({"action": "send", "project": "ds"})
        self.assertEqual((code, body["result"], body["delivered"]),
                         (200, "skipped earlier nudge not delivered yet", False))
        me.assert_not_called()


class AutopilotBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_corrupt_autopilot_json_warns_and_still_builds(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
        store.write_text("autopilot.json", "{corrupt")
        with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(t3, "thread_handles", return_value={}):
            data = build.collect(NOW)
        self.assertTrue(any("autopilot.json" in w for w in data["warnings"]))
        self.assertEqual(data["autopilot"]["projects"], [])
        self.assertIsNotNone(data["autopilot"]["error"])
        out = build.render(data)
        self.assertTrue(data["written"])
        self.assertTrue(os.path.exists(out))

    def test_clean_autopilot_reaches_the_page(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "t1", "goal": "build it", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": "2026-10-27T10:00:00Z", "history": []}
        store.save_autopilot(cfg)
        with mock.patch.object(build, "agents_data", return_value=([], None, {}, [], [], [], None)), \
             mock.patch.object(build, "skills_data", return_value=[]), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(t3, "thread_handles", return_value={}), \
             mock.patch.object(autopilot, "agent_rows", return_value={}):
            data = build.collect(NOW)
        self.assertIsNone(data["autopilot"]["error"])
        self.assertEqual(data["autopilot"]["projects"][0]["project"], "ds")
        self.assertEqual(data["autopilot"]["projects"][0]["state"], "gone")
        self.assertEqual(data["autopilot"]["projects"][0]["next_due"], "2026-10-27T16:00:00Z")

    def _ap_data(self, agent_rows=None, t3_error=None):
        warnings = []
        if t3_error is not None:
            with mock.patch.object(autopilot, "agent_rows", side_effect=t3_error):
                return build.autopilot_data({}, [], NOW, warnings)
        with mock.patch.object(autopilot, "agent_rows", return_value=agent_rows or {}):
            return build.autopilot_data({}, [], NOW, warnings)

    def test_build_open_inbox_thread_shows_waiting(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "t1", "goal": "build it", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None, "history": []}
        store.save_autopilot(cfg)
        box = store.inbox()
        box["items"].append({"id": "a1", "project": "ds", "kind": "action", "title": "T",
                             "thread": "t1", "options": [["done", "Done"], ["blocked", "Blocked"]]})
        store.write("inbox.json", box)
        data = self._ap_data(agent_rows={"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "tokens": 5}})
        self.assertEqual(data["projects"][0]["state"], "waiting")
        self.assertEqual(data["projects"][0]["stateLabel"], "Waiting on you: a1")
        self.assertEqual(data["projects"][0]["waitingOn"], ["a1"])
        self.assertEqual(autopilot.name_ids(["a", "b", "c", "d", "e"]), "a, b, c +2 more")

    def test_build_open_inbox_child_thread_shows_waiting(self):
        from tests import test_t3
        db = os.path.join(self.tmp.name, "statev2.sqlite")
        test_t3.fixture(db)
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
            cfg = store.autopilot()
            cfg["projects"]["ds"] = {"thread": "orch", "goal": "build it", "every_hours": 6, "enabled": True,
                                     "max_per_day": 4, "last_nudge_at": None, "history": []}
            store.save_autopilot(cfg)
            box = store.inbox()
            box["items"].append({"id": "a2", "project": "ds", "kind": "action", "title": "T",
                                 "thread": "thread:delegated-task:a", "options": [["done", "Done"], ["blocked", "Blocked"]]})
            store.write("inbox.json", box)
            data = self._ap_data(agent_rows={"orch": {"state": "done", "since": "2026-10-27T12:00:00Z", "tokens": 5}})
            self.assertEqual(data["projects"][0]["state"], "waiting")
            self.assertEqual(data["projects"][0]["stateLabel"], "Waiting on you: a2")
            self.assertEqual(data["projects"][0]["waitingOn"], ["a2"])

    def test_build_t3_error_sets_t3error_and_unknown(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "t1", "goal": "build it", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None, "history": []}
        store.save_autopilot(cfg)
        data = self._ap_data(t3_error=store.FactoryError("T3 database not found"))
        self.assertEqual(data["t3Error"], "T3 database not found")
        self.assertEqual(data["projects"][0]["state"], "unknown")
        self.assertEqual(data["projects"][0]["stateLabel"], "Unknown")

    def test_build_state_labels_match_run(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "done", "goal": "build it", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None, "history": []}
        store.save_autopilot(cfg)
        data = self._ap_data(agent_rows={"done": {"state": "done", "since": "2026-10-27T11:00:00Z", "tokens": None}})
        self.assertEqual(data["projects"][0]["stateLabel"], "Idle 3h")
        self.assertEqual(data["projects"][0]["nudge"], "warm")

    def test_build_state_gate_for_sensitive_goal_unless_thread_gone(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "done", "goal": "merge to main", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None, "history": []}
        cfg["projects"]["dg"] = {"thread": "lost", "goal": "merge to main", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None, "history": []}
        store.save_autopilot(cfg)
        data = self._ap_data(agent_rows={"done": {"state": "done", "since": "2026-10-27T11:00:00Z", "tokens": None}})
        nudge = {p["project"]: p["nudge"] for p in data["projects"]}
        self.assertEqual(nudge, {"ds": "gate", "dg": "gone"})

    def test_build_footer_summary(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {"thread": "t1", "goal": "build it", "every_hours": 6, "enabled": True,
                                 "max_per_day": 4, "last_nudge_at": None,
                                 "history": [{"at": "2026-10-27T12:00:00Z", "result": "nudged"}]}
        store.save_autopilot(cfg)
        data = self._ap_data(agent_rows={"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "tokens": None}})
        self.assertEqual(data["last_nudged"], 1)
        self.assertEqual(data["last_skipped"], 0)
        self.assertIsNotNone(data["next_run"])

    def test_build_data_with_proposal_and_timeout(self):
        cfg = store.autopilot()
        cfg["projects"]["ds"] = {
            "thread": "t1", "goal": "", "every_hours": 3, "enabled": False,
            "max_per_day": 4, "last_nudge_at": None, "history": [],
            "goal_status": "asked", "asked_at": (NOW - timedelta(hours=25)).isoformat()
        }
        store.save_autopilot(cfg)
        data = self._ap_data(agent_rows={"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "tokens": 5}})
        proj = data["projects"][0]
        self.assertEqual(proj["goal_status"], "timeout")
        self.assertEqual(proj["nudge"], "off")

        # Now with proposed goal
        cfg["projects"]["ds"]["goal_status"] = "proposed"
        cfg["projects"]["ds"]["proposal"] = {"goal": "deploy to prod", "why": "Ready", "at": NOW.isoformat()}
        store.save_autopilot(cfg)
        data = self._ap_data(agent_rows={"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "tokens": 5}})
        proj = data["projects"][0]
        self.assertEqual(proj["goal_status"], "proposed")
        self.assertTrue(proj["proposal_sensitive"])


class AutopilotRound2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("FACTORY_HOME", None)

    def test_word_stems_catch_inflections_not_product(self):
        for g in ("get PR #12 merged", "finish the deployment", "deploying the API", "migrate the users table",
                  "releasing 1.2", "pay the creators", "merge to main", "PROD", "ｐｒｏｄ",
                  "rotate PROD_API_KEY", "fix the prodDeploy job", "update payment_webhook handler",
                  "wallet_service refactor", "productionize the API", "creators get paid out", "payroll export",
                  "run the prisma migration", "db migrate on staging", "write migrations"):
            self.assertTrue(autopilot.touches_sensitive(g), g)
        for g in ("Finish the product page", "Reproduce the flaky test", "productivity charts", "display name",
                  "Migrate Button and Tag to DS tokens", "Pay attention to edge cases", "ProductCard grid"):
            self.assertFalse(autopilot.touches_sensitive(g), g)

    def test_idle_over_a_day_thread_has_since_and_build_does_not_crash(self):
        from tests import test_t3
        db = os.path.join(self.tmp.name, "statev2.sqlite")
        test_t3.fixture(db)
        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
            rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
            self.assertEqual(rows["old"]["state"], "done")
            self.assertTrue(rows["old"]["since"].startswith("2026-10-20"))
            store.save_autopilot({"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
                "ds": {"thread": "old", "goal": "build it", "every_hours": 3, "enabled": True,
                       "max_per_day": 4, "history": []}}})
            warnings = []
            data = build.autopilot_data(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW, warnings)
        self.assertIn("Idle", json.dumps(data))

    def _cfg(self, paused=False, enabled=True):
        store.save_autopilot({"paused": paused, "pausedAt": None, "daily_cap": 12, "projects": {
            "ds": {"thread": "t1", "goal": "build it", "every_hours": 3, "enabled": enabled,
                   "max_per_day": 4, "history": []}}})

    def test_delivery_rechecks_pause_project_and_state(self):
        rows = {"t1": {"state": "done"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=rows):
            self._cfg()
            self.assertTrue(autopilot.deliverable("t1"))
            self.assertFalse(autopilot.deliverable("other"))           # not an autopilot thread
            self._cfg(paused=True)
            self.assertFalse(autopilot.deliverable("t1"))
            self._cfg(enabled=False)                                   # turned off or marked done
            self.assertFalse(autopilot.deliverable("t1"))
            self._cfg()
            rows["t1"] = {"state": "waiting"}
            self.assertFalse(autopilot.deliverable("t1"))
            self.assertTrue(autopilot.deliverable("t1", forced=True))  # confirmed Send anyway
            rows["t1"] = {"state": "running"}
            self.assertFalse(autopilot.deliverable("t1", forced=True))
            rows["t1"] = {"state": "done", "workers_running": 1}       # delegates started while it queued
            self.assertFalse(autopilot.deliverable("t1"))
            rows["t1"] = {"state": "waiting", "workers_running": 1}
            self.assertFalse(autopilot.deliverable("t1", forced=True))  # Send anyway still waits for its workers
            rows["t1"] = {"state": "done", "workers_running": 0}
            self.assertTrue(autopilot.deliverable("t1"))
        with mock.patch.object(autopilot, "agent_rows", side_effect=store.FactoryError("no T3")):
            self.assertIsNone(autopilot.deliverable("t1"))             # keep it queued
        # a nudge queued to a delegate before delegates were refused is dropped, not sent
        dlg = "thread:delegated-task:x"
        store.save_autopilot({"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
            "ds": {"thread": dlg, "goal": "g", "every_hours": 3, "enabled": True, "max_per_day": 4, "history": []}}})
        with mock.patch.object(autopilot, "agent_rows", return_value={dlg: {"state": "done"}}):
            self.assertFalse(autopilot.deliverable(dlg))

    def test_repeated_skip_keeps_first_and_last_time(self):
        e = {"history": []}
        t0 = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
        autopilot._record(e, "skipped working", t0)
        autopilot._record(e, "skipped working", t0 + timedelta(hours=10))
        self.assertEqual(len(e["history"]), 1)
        self.assertEqual((e["history"][0]["since"], e["history"][0]["at"]), ("2026-11-01T08:00:00Z", "2026-11-01T18:00:00Z"))

    def test_shape_rejects_zero_interval_bool_and_bad_daily_cap(self):
        base = {"thread": "t", "goal": "g", "every_hours": 3, "enabled": True, "max_per_day": 4, "history": []}
        for bad in ({**base, "every_hours": -1}, {**base, "every_hours": True}):
            store.write("autopilot.json", {"paused": False, "projects": {"p": bad}})
            with self.assertRaises(store.FactoryError):
                store.autopilot()
        store.write("autopilot.json", {"paused": False, "daily_cap": "12", "projects": {"p": base}})
        with self.assertRaises(store.FactoryError):
            store.autopilot()


class AutopilotEventsTest(Base):
    """PR event wakeups: found by `autopilot run`, held while the session is busy, one nudge lists them."""

    def setUp(self):
        super().setUp()
        store.write("products.json", {"bk": {"name": "Acme", "repos": ["acme/app"], "workspaces": [WS]}})
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])
        self.link(95)

    def link(self, *nums):
        p = store.find_project("ds")
        p["prs"] = [f"acme/app#{n}" for n in nums]
        store.save_project(p)

    def wake(self, every_hours=0, goal="build the thing", **events):
        self.seed("ds", "idle1", goal=goal, every_hours=every_hours)
        cfg = store.autopilot()
        cfg["projects"]["ds"]["events"] = {"ci": True, "merged": True, "review": True, **events}
        store.save_autopilot(cfg)

    @staticmethod
    def pr(state="OPEN", checks=(), reviews=(), sha="abc1234", merged_at=None):
        return {"state": state, "mergedAt": merged_at, "headRefOid": sha,
                "statusCheckRollup": [{"name": n, "status": st, "conclusion": c} for n, st, c in checks],
                "reviews": [{"id": i, "state": "CHANGES_REQUESTED", "submittedAt": at} for i, at in reviews]}

    def go(self, prs, state="done", now=NOW, comments=3, workers_running=0):
        def gh(*args):
            if args[:2] == ("pr", "view"):
                got = prs[int(args[2])]
                if isinstance(got, Exception):
                    raise got
                return got
            if isinstance(comments, Exception):
                raise comments
            return {"data": {"node": {"comments": {"totalCount": comments}}}}
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": state, "since": "2026-10-27T12:00:00Z",
                                                                         "workers_running": workers_running}}), \
             mock.patch.object(sources, "gh_json", side_effect=gh), \
             mock.patch("factory.relay.enqueue_message") as enq:
            summary, _ = autopilot.run(now=now)
        return summary["results"], enq

    def entry(self):
        return store.autopilot()["projects"]["ds"]

    RUN = (("test", "COMPLETED", "SUCCESS"),)
    RED = (("test", "COMPLETED", "FAILURE"), ("lint", "COMPLETED", "FAILURE"), ("build", "COMPLETED", "SUCCESS"))
    WORKING = (("test", "IN_PROGRESS", None),)

    def test_first_observation_emits_nothing(self):
        self.wake()
        res, enq = self.go({95: self.pr(checks=self.RED, reviews=[("r1", "2026-10-27T10:00:00Z")])})
        self.assertEqual(res, {})
        enq.assert_not_called()
        e = self.entry()
        self.assertEqual((e.get("held"), e["seen"]["pr"], e["seen"]["reviewId"]), (None, "acme/app#95", "r1"))
        # the same state again is still nothing
        res, enq = self.go({95: self.pr(checks=self.RED, reviews=[("r1", "2026-10-27T10:00:00Z")])})
        self.assertEqual(res, {})
        enq.assert_not_called()

    def test_ci_red_names_failing_checks_and_never_wakes_twice(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(res, {"ds": "nudged"})
        enq.assert_called_once_with("idle1", "CI finished on #95: 2 checks failed (test, lint). Fix them and continue.",
                                    kind="autopilot", label=None)
        self.assertEqual(autopilot.pending(self.entry()), [])
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(res, {})
        enq.assert_not_called()
        # a new push finishing green is a new result
        self.go({95: self.pr(checks=self.WORKING, sha="def5678")})
        res, enq = self.go({95: self.pr(checks=self.RUN, sha="def5678")})
        self.assertEqual(enq.call_args[0][1], "CI finished on #95: all checks passed. Continue with the next step.")

    def test_merged_fires_once_and_review_names_the_comment_count(self):
        self.wake()
        self.go({95: self.pr(checks=self.RUN)})
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-27T13:00:00Z")})
        self.assertEqual(enq.call_args[0][1], "#95 merged. Continue with the next step of the plan.")
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-27T13:00:00Z")})
        enq.assert_not_called()
        # review: a new change request, not the old one
        self.link(96)
        res, enq = self.go({96: self.pr(checks=self.RUN, reviews=[("r1", "2026-10-27T09:00:00Z")]),
                            95: self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-27T13:00:00Z")})
        # a newly linked PR is compared with a blank state: its CI result and change request are news
        self.assertEqual(enq.call_args[0][1], "CI finished on #96: all checks passed. Continue with the next step. "
                                              "Review on #96 asked for changes: 3 comments. Address them.")
        res, enq = self.go({96: self.pr(checks=self.RUN, reviews=[("r1", "2026-10-27T09:00:00Z"), ("r2", "2026-10-27T13:30:00Z")])})
        self.assertEqual(enq.call_args[0][1], "Review on #96 asked for changes: 3 comments. Address them.")
        # no count available: no number
        self.go({96: self.pr(checks=self.RUN, reviews=[("r2", "2026-10-27T13:30:00Z")])})
        res, enq = self.go({96: self.pr(checks=self.RUN, reviews=[("r2", "2026-10-27T13:30:00Z"), ("r3", "2026-10-27T13:40:00Z")])},
                           comments=sources.FactoryError("gh failed"))
        self.assertEqual(enq.call_args[0][1], "Review on #96 asked for changes. Address them.")

    def test_an_event_turned_off_is_never_held(self):
        self.wake(merged=False, review=False)
        self.go({95: self.pr(checks=self.RUN)})
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-27T13:00:00Z",
                                        reviews=[("r1", "2026-10-27T13:10:00Z")])})
        self.assertEqual(res, {})
        enq.assert_not_called()
        self.assertEqual(autopilot.pending(self.entry()), [])

    def test_red_again_on_a_new_push_wakes_again_without_a_pending_run_between(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        self.go({95: self.pr(checks=self.RED)})
        res, enq = self.go({95: self.pr(checks=self.RED, sha="fed9876")})
        self.assertEqual(res, {"ds": "nudged"})
        self.assertTrue(enq.call_args[0][1].startswith("CI finished on #95: 2 checks failed"))

    def test_a_dismissed_newer_review_does_not_revive_the_older_one(self):
        self.wake(ci=False)
        self.go({95: self.pr(reviews=[("r1", "2026-10-27T09:00:00Z")])})
        self.go({95: self.pr(reviews=[("r1", "2026-10-27T09:00:00Z"), ("r2", "2026-10-27T13:00:00Z")])})
        # r2 dismissed: GitHub no longer lists it as CHANGES_REQUESTED, r1 is the newest left
        res, enq = self.go({95: self.pr(reviews=[("r1", "2026-10-27T09:00:00Z")])})
        self.assertEqual(res, {})
        enq.assert_not_called()

    def test_one_unreadable_pr_pauses_only_its_own_project(self):
        self.wake()
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "ux", "--product", "bk", "--kind", "build", "--name", "UX"])
        p = store.find_project("ux")
        p["prs"] = ["acme/app#7"]
        store.save_project(p)
        cfg = store.autopilot()
        cfg["projects"]["ux"] = {**cfg["projects"]["ds"], "thread": "idle1", "history": []}
        store.save_autopilot(cfg)
        self.go({95: self.pr(checks=self.WORKING), 7: sources.FactoryError("not found")})
        self.go({95: self.pr(checks=self.RUN), 7: sources.FactoryError("not found")})
        cfg = store.autopilot()["projects"]
        self.assertTrue(cfg["ux"]["gh_down"])
        self.assertNotIn("gh_down", cfg["ds"])
        self.assertEqual(cfg["ds"]["seen"]["ci"], "pass:abc1234")

    def test_an_odd_gh_reply_pauses_the_project_and_never_crashes_the_run(self):
        self.wake(every_hours=3)
        res, enq = self.go({95: {"state": "OPEN", "statusCheckRollup": [1, 2]}})
        self.assertEqual(res, {"ds": "nudged"})  # the timer still runs
        self.assertTrue(self.entry()["gh_down"])
        res, enq = self.go({95: {"state": "OPEN", "headRefOid": 123}}, now=NOW + timedelta(hours=4))  # TypeError
        self.assertEqual(res, {"ds": "nudged"})

    def test_the_newest_pr_merging_wakes_even_with_an_older_one_open(self):
        self.wake()
        self.link(90, 95)
        self.go({95: self.pr(checks=self.RUN), 90: self.pr(checks=self.RUN, sha="old0000")})
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-27T13:00:00Z"),
                            90: self.pr(checks=self.RUN, sha="old0000")})
        self.assertEqual(enq.call_args[0][1], "#95 merged. Continue with the next step of the plan.")  # no stale CI on #90
        self.assertEqual(self.entry()["seen"]["pr"], "acme/app#90")

    def test_an_old_pr_that_cannot_be_read_never_blocks_the_new_one(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        self.link(96)
        self.go({96: self.pr(checks=self.WORKING), 95: sources.FactoryError("repo gone")})
        res, enq = self.go({96: self.pr(checks=self.RUN), 95: sources.FactoryError("repo gone")})
        self.assertNotIn("gh_down", self.entry())
        self.assertEqual(enq.call_args[0][1], "CI finished on #96: all checks passed. Continue with the next step.")

    def test_a_nudge_the_relay_gave_up_on_puts_its_events_back_on_hold(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        self.go({95: self.pr(checks=self.RED)})
        text = self.entry()["held"][0]["nudge"]
        for state, held in (("sending", 1), ("sent", 1), ("stale", 1)):
            store.write("relay.json", [{"id": "m1", "thread": "idle1", "kind": "autopilot", "raw": text, "state": state}])
            res, enq = self.go({95: self.pr(checks=self.RED)}, state="running")  # busy: nothing is sent this run
            self.assertEqual(len(self.entry()["held"]), held)
        self.assertEqual(len(autopilot.pending(self.entry())), 1)  # stale: back on hold
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(enq.call_args[0][1], text)
        store.write("relay.json", [{"id": "m2", "thread": "idle1", "kind": "autopilot", "raw": text, "state": "delivered"}])
        self.go({95: self.pr(checks=self.RED)}, state="running")
        self.assertNotIn("held", self.entry())

    def test_the_first_pr_of_a_project_with_none_wakes(self):
        self.wake()
        self.link()
        self.go({})
        self.link(95)
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(res, {"ds": "nudged"})
        self.assertTrue(enq.call_args[0][1].startswith("CI finished on #95: 2 checks failed"))

    def test_falling_back_to_an_older_pr_wakes_nobody(self):
        self.wake()
        self.link(95, 96)
        merged = self.pr(state="MERGED", checks=self.RUN, merged_at="2026-10-26T13:00:00Z")
        self.go({96: self.pr(checks=self.WORKING), 95: merged})
        # #96 abandoned: closed unmerged, the link falls back to the merged #95
        res, enq = self.go({96: self.pr(state="CLOSED", checks=self.WORKING), 95: merged})
        self.assertEqual(res, {})
        enq.assert_not_called()
        self.assertEqual(self.entry()["seen"]["pr"], "acme/app#95")

    def test_send_now_the_outbox_refused_says_so_and_keeps_the_slot(self):
        self.wake(every_hours=3)
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done", "since": "2026-10-27T12:00:00Z"}}), \
             mock.patch("factory.relay.enqueue_message", side_effect=OSError("disk full")):
            out = autopilot.nudge_project("ds", now=NOW)
        self.assertEqual(out, {"result": "the outbox refused it (disk full)", "delivered": False})
        self.assertEqual(autopilot._nudged_today(self.entry(), NOW), 0)

    def test_a_nudge_the_outbox_refused_puts_its_events_back_on_hold(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done", "since": "2026-10-27T12:00:00Z"}}), \
             mock.patch.object(sources, "gh_json", return_value=self.pr(checks=self.RED)), \
             mock.patch("factory.relay.enqueue_message", side_effect=OSError("disk full")):
            autopilot.run(now=NOW)
        e = self.entry()
        self.assertEqual([h["type"] for h in e["held"]], ["ci"])
        self.assertIn("not queued: disk full", [h["result"] for h in e["history"]])

    def test_a_dry_run_writes_nothing_to_the_event_log(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done", "since": "2026-10-27T12:00:00Z"}}), \
             mock.patch.object(sources, "gh_json", return_value=self.pr(checks=self.RED)), \
             mock.patch.object(store, "emit") as emit, \
             mock.patch("factory.relay.enqueue_message") as enq:
            autopilot.run(dry=True, now=NOW)
        emit.assert_not_called()
        enq.assert_not_called()

    def test_a_second_run_while_one_is_in_progress_does_nothing(self):
        self.wake()
        with store.lock(".autopilot-run.lock"):
            summary, out = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {})
        self.assertIn("another autopilot run is in progress", out)

    def test_linked_pr_is_the_newest_open_else_the_latest_merged(self):
        self.wake()
        self.link(90, 95, 99)
        prs = {99: self.pr(state="MERGED", merged_at="2026-10-26T10:00:00Z"), 95: self.pr(), 90: self.pr()}
        self.go(prs)
        self.assertEqual(self.entry()["seen"]["pr"], "acme/app#95")
        prs[95] = self.pr(state="MERGED", merged_at="2026-10-27T10:00:00Z")
        self.go(prs)
        self.assertEqual(self.entry()["seen"]["pr"], "acme/app#90")  # open again wins over merged
        prs[90] = self.pr(state="MERGED", merged_at="2026-10-20T10:00:00Z")
        self.go(prs)
        self.assertEqual(self.entry()["seen"]["pr"], "acme/app#95")  # most recently merged

    def test_busy_session_holds_then_one_nudge_lists_all_oldest_first(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED, reviews=[("r1", "2026-10-27T14:00:00Z")])}, state="running")
        self.assertEqual(res, {"ds": "skipped working"})
        enq.assert_not_called()
        self.assertEqual([h["type"] for h in self.entry()["held"]], ["ci", "review"])
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RED, reviews=[("r1", "2026-10-27T14:00:00Z")],
                                        merged_at="2026-10-27T14:20:00Z")}, state="waiting")
        self.assertEqual(res, {"ds": "skipped waiting on you"})
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RED, reviews=[("r1", "2026-10-27T14:00:00Z")],
                                        merged_at="2026-10-27T14:20:00Z")})
        self.assertEqual(res, {"ds": "nudged"})
        enq.assert_called_once()  # ONE nudge for all three
        self.assertEqual(enq.call_args[0][1],
                         "CI finished on #95: 2 checks failed (test, lint). Fix them and continue. "
                         "Review on #95 asked for changes: 3 comments. Address them. "
                         "#95 merged. Continue with the next step of the plan.")
        self.assertEqual(autopilot.pending(self.entry()), [])

    def test_running_workers_keep_events_held(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED)}, workers_running=2)
        self.assertEqual(res, {"ds": "skipped workers running"})
        enq.assert_not_called()
        self.assertEqual(len(self.entry()["held"]), 1)

    def test_event_nudge_carries_the_workers_line(self):
        self.wake()
        cfg = store.autopilot()
        cfg["projects"]["ds"]["workers"] = 3
        store.save_autopilot(cfg)
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(res, {"ds": "nudged"})
        self.assertIn("up to 3 workers", enq.call_args[0][1])

    def test_failed_session_keeps_events_held(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        res, _ = self.go({95: self.pr(checks=self.RED)}, state="failed")
        self.assertEqual(res, {"ds": "skipped failed: check the session"})
        self.assertEqual(len(self.entry()["held"]), 1)

    def test_events_share_the_timer_caps_and_stay_held_past_the_cap(self):
        self.wake()
        cfg = store.autopilot()
        cfg["projects"]["ds"]["max_per_day"] = 1
        store.save_autopilot(cfg)
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual((res, self.entry()["nudged_on"]), ({"ds": "nudged"}, {NOW.date().isoformat(): 1}))
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RED, merged_at="2026-10-27T14:20:00Z")})
        self.assertEqual(res, {"ds": "skipped project cap (1/1 today)"})
        enq.assert_not_called()
        self.assertEqual(len(self.entry()["held"]), 1)
        res, enq = self.go({95: self.pr(state="MERGED", checks=self.RED, merged_at="2026-10-27T14:20:00Z")},
                           now=NOW + timedelta(days=1))
        self.assertEqual(res, {"ds": "nudged"})
        self.assertEqual(enq.call_args[0][1], "#95 merged. Continue with the next step of the plan.")

    def test_global_cap_applies_to_events(self):
        self.wake()
        cfg = store.autopilot()
        cfg["daily_cap"] = 1
        cfg["projects"]["other"] = {**cfg["projects"]["ds"], "thread": "idle2", "nudged_on": {NOW.date().isoformat(): 1}}
        store.save_autopilot(cfg)
        self.go({95: self.pr(checks=self.WORKING)})
        res, enq = self.go({95: self.pr(checks=self.RED)})
        self.assertEqual(res["ds"], "skipped daily cap (1/1 across projects)")
        enq.assert_not_called()

    def test_github_down_skips_events_and_the_timer_still_nudges(self):
        self.wake(every_hours=3)
        res, enq = self.go({95: sources.FactoryError("gh pr view failed: offline")})
        self.assertEqual(res, {"ds": "nudged"})
        self.assertEqual(enq.call_args[0][1], autopilot.nudge_text("build the thing", "ds"))
        e = self.entry()
        self.assertTrue(e["gh_down"])
        self.assertNotIn("seen", e)
        self.assertIn(autopilot.GH_DOWN, [h["result"] for h in e["history"]])
        self.go({95: sources.FactoryError("gh pr view failed: offline")}, now=NOW + timedelta(minutes=30))
        self.assertEqual([h["result"] for h in self.entry()["history"]].count(autopilot.GH_DOWN), 1)  # once per outage
        self.go({95: self.pr(checks=self.RUN)}, now=NOW + timedelta(hours=1))
        self.assertNotIn("gh_down", self.entry())

    def test_timer_off_and_no_event_is_refused_by_cli_and_page(self):
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {"state": "done"}}):
            code, _, err = run("autopilot", "add", "ds", "--thread", "t1", "--goal", "g", "--timer-off")
            self.assertEqual(code, 2)
            self.assertIn(autopilot.NO_WAKE, err)
            code, obj, _ = run("autopilot", "add", "ds", "--thread", "t1", "--goal", "g", "--timer-off", "--wake-ci")
            self.assertEqual((code, obj["every_hours"], obj["events"]), (0, 0, {"ci": True, "merged": False, "review": False}))
        code, _, err = run("autopilot", "set", "ds", "--no-wake-ci")
        self.assertEqual((code, autopilot.NO_WAKE in err), (2, True))
        self.assertEqual(self.entry()["events"]["ci"], True)  # nothing saved
        code, obj, _ = run("autopilot", "set", "ds", "--every", "6", "--no-wake-ci", "--wake-review")
        self.assertEqual((code, obj["every_hours"], obj["events"]), (0, 6, {"ci": False, "merged": False, "review": True}))
        # page
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "every_hours": 0, "events": {"review": False}})
        self.assertEqual((code, body), (400, {"error": autopilot.NO_WAKE}))
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "every_hours": 0})
        self.assertEqual((code, body["every_hours"]), (200, 0))
        code, body = serve.save_autopilot({"action": "save", "project": "ds", "events": {"review": False}})
        self.assertEqual((code, body), (400, {"error": autopilot.NO_WAKE}))
        for bad in ({"ci": "yes"}, {"deploy": True}, ["ci"]):
            code, body = serve.save_autopilot({"action": "save", "project": "ds", "events": bad})
            self.assertEqual((code, body["error"]), (400, "events must be {ci, merged, review} booleans"))
        with mock.patch.object(autopilot, "agent_rows", return_value={"t2": {}}):
            code, body = serve.save_autopilot({"action": "add", "project": "ds", "thread": "t2", "goal": "g", "every_hours": 0})
        self.assertEqual((code, body), (400, {"error": autopilot.NO_WAKE}))

    def test_sensitive_goal_event_nudge_gets_the_same_gate_as_the_timer(self):
        self.wake(goal="ship to prod")
        self.go({95: self.pr(checks=self.WORKING)})
        _, enq = self.go({95: self.pr(checks=self.RUN)})
        text = enq.call_args[0][1]
        self.assertTrue(text.startswith("CI finished on #95: all checks passed. Continue with the next step. "))
        self.assertTrue(text.endswith(autopilot.GATE.strip()))
        self.seed("ds", "idle1", goal="build the thing", every_hours=0)  # an ordinary goal: no gate
        cfg = store.autopilot()
        cfg["projects"]["ds"]["events"] = {"ci": True}
        store.save_autopilot(cfg)
        self.go({95: self.pr(checks=self.WORKING, sha="n1")})
        _, enq = self.go({95: self.pr(checks=self.RUN, sha="n1")})
        self.assertNotIn("production", enq.call_args[0][1])

    def test_old_config_without_events_behaves_as_before(self):
        self.seed("ds", "idle1")
        self.assertNotIn("events", self.entry())
        res, enq = self.go({})  # any gh call would raise KeyError
        self.assertEqual(res, {"ds": "nudged"})
        enq.assert_called_once_with("idle1", autopilot.nudge_text("build the thing", "ds"), kind="autopilot", label=None)
        self.assertEqual(self.entry().get("seen"), None)

    def test_dry_run_changes_nothing(self):
        self.wake()
        self.go({95: self.pr(checks=self.WORKING)})
        before = store.read("autopilot.json", None)
        with mock.patch.object(autopilot, "agent_rows", return_value={"idle1": {"state": "done"}}), \
             mock.patch.object(sources, "gh_json", return_value=self.pr(checks=self.RED)), \
             mock.patch("factory.relay.enqueue_message") as enq:
            summary, _ = autopilot.run(dry=True, now=NOW)
        self.assertEqual(summary["results"], {"ds": "nudged"})
        enq.assert_not_called()
        self.assertEqual(store.read("autopilot.json", None), before)


if __name__ == "__main__":
    unittest.main()


def _bk_products():
    return {"bk": {"name": "B", "workspaces": ["/w/bk-repo"]}}


class AgentRowsTest(unittest.TestCase):
    """States come from the real T3 tables, including threads agents() leaves out."""

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)

    def test_idle_long_and_other_product_threads_get_their_real_state(self):
        from tests import test_t3
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
        state = {tid: r["state"] for tid, r in rows.items()}
        self.assertEqual(state["old"], "done")            # idle for a week: agents() drops it, still nudgeable
        self.assertEqual(state["elsewhere"], "running")   # outside every product: never defaulted to idle
        self.assertEqual(state["orch"], "done")           # finished its turn
        self.assertEqual(state["thread:delegated-task:a"], "running")
        self.assertNotIn("arch", state)                   # archived: thread gone

    def test_idle_sessions_are_offered_with_handle_title_and_project(self):
        """The Add drawer must offer a session idle for days: that is the one autopilot nudges."""
        from tests import test_t3
        from factory import build
        projects = [{"id": "ds", "product": "bk", "match": ["last week"]}]
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                rows = autopilot.agent_rows(test_t3.PRODUCTS, projects, test_t3.NOW)
        old = rows["old"]
        self.assertEqual((old["task"], old["product"], old["project"]), ("Done last week", "bk", "ds"))
        self.assertTrue(old["hc"].startswith("1"))
        offered = {r["thread"] for r in build.autopilot_sessions(rows)}
        self.assertIn("old", offered)
        self.assertTrue(all(autopilot.drivable(t) for t in offered))   # no delegates or subagents
        rows["old"]["state"] = "failed"
        self.assertNotIn("old", {r["thread"] for r in build.autopilot_sessions(rows)})
        rows["old"]["state"] = "unknown"
        self.assertNotIn("old", {r["thread"] for r in build.autopilot_sessions(rows)})
        # a session outside every product folder is still offered (own group in the drawer)
        self.assertIn("elsewhere", offered)
        self.assertIsNone(next(r for r in build.autopilot_sessions(rows) if r["thread"] == "elsewhere")["product"])

    def test_product_from_title_when_started_outside_every_product_folder(self):
        """Sessions named <product>/<type>/<feature> but started in the parent folder of all repos."""
        info = {"pid": "p-parent", "title": "bk/feat/support-bot", "payload": {}}
        roots = {"p-parent": "/w"}
        self.assertEqual(t3.thread_product(info, {}, roots, _bk_products()), "bk")
        self.assertIsNone(t3.thread_product({**info, "title": "chatwoot/support/x"}, {}, roots, _bk_products()))
        self.assertIsNone(t3.thread_product({**info, "title": "bk"}, {}, roots, _bk_products()))  # no "/": not a name
        # a delegate inherits its root session's product
        threads = {"root": {"title": "bk/fix/thing"}}
        child = {"pid": "p-parent", "title": "Fix one test", "payload": {"lineage": {"rootThreadId": "root"}}}
        self.assertEqual(t3.thread_product(child, threads, roots, _bk_products()), "bk")
        projects = [{"id": "bot", "product": "bk", "match": ["support-bot"]}]
        self.assertEqual(t3.thread_project("p", info, {}, roots, _bk_products(), projects, {}), "bot")

    def test_running_delegates_counted_on_their_root(self):
        from tests import test_t3
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
        # a running and a queued delegate plus a native subagent count; stalled and failed ones do not
        self.assertEqual(rows["orch"]["workers_running"], 3)

    def test_hung_delegate_silent_for_a_day_does_not_block_its_session(self):
        from tests import test_t3
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            con = sqlite3.connect(db)
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        ("thread:delegated-task:hung", "p1", "Hung", "2026-10-26T07:00:00Z",
                         "2026-10-26T07:00:00Z", None, None, json.dumps({"lineage": {"rootThreadId": "orch"}})))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        ("thread:delegated-task:hung", "run-1", "running", "2026-10-26T07:00:00Z", None,
                         '{"modelSelection":{"model":"x"}}', "claudeAgent"))
            con.commit()
            con.close()
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
        self.assertIn("thread:delegated-task:hung", rows)       # still listed (fallback row) ...
        self.assertEqual(rows["thread:delegated-task:hung"]["state"], "stalled")  # silent a day: not running (pm fill)
        self.assertEqual(rows["orch"]["workers_running"], 3)     # ... but not counted as a worker

    def test_recent_delegate_outside_every_product_still_counts(self):
        """agents() drops a delegate whose product does not resolve; a recent active run still counts."""
        from tests import test_t3
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            con = sqlite3.connect(db)
            for tid, pid, title, root in (("sess", "p1", "fix the login bug", "sess"),
                                          ("thread:delegated-task:out", "p2", "Unit", "sess")):
                con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                            (tid, pid, title, "2026-10-27T13:55:00Z", "2026-10-27T13:55:00Z", None, None,
                             json.dumps({"lineage": {"rootThreadId": root}})))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        ("sess", "run-2", "completed", "2026-10-27T13:00:00Z", "2026-10-27T13:50:00Z",
                         '{"modelSelection":{"model":"x"}}', "claudeAgent"))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        ("thread:delegated-task:out", "run-3", "running", "2026-10-27T13:00:00Z", None,
                         '{"modelSelection":{"model":"x"}}', "claudeAgent"))
            con.commit()
            con.close()
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
        self.assertEqual(rows["sess"]["state"], "done")
        self.assertEqual(rows["sess"]["workers_running"], 1)
        self.assertEqual(rows["old"]["workers_running"], 0)

    def test_fallback_unknown_status_is_unknown_not_done(self):
        from tests import test_t3
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "statev2.sqlite")
            test_t3.fixture(db)
            with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db}):
                import sqlite3
                con = sqlite3.connect(db)
                con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                            ("thread:elsewhere-unknown", "p2", "Mystery", "2026-10-27T13:00:00Z",
                             "2026-10-27T13:00:00Z", None, None, "{}"))
                con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                            ("thread:elsewhere-unknown", "run-teleported", "teleported", "2026-10-27T13:00:00Z", None,
                             '{"modelSelection":{"model":"x"}}', "claudeAgent"))
                con.commit()
                con.close()
                rows = autopilot.agent_rows(test_t3.PRODUCTS, test_t3.PROJECTS, test_t3.NOW)
        self.assertEqual(rows["thread:elsewhere-unknown"]["state"], "unknown")

    def test_agent_rows_closes_connection(self):
        con = mock.Mock()
        con.execute.return_value = []

        def agents(*a, proj_out=None, **kw):
            proj_out.update({"roots": {}, "threads": {}, "runs_by_tid": {}, "subagents": {}, "waiting": set()})
            return [], {}
        with mock.patch.object(t3, "connect", return_value=con), mock.patch.object(t3, "agents", side_effect=agents):
            autopilot.agent_rows({}, {}, NOW)
        con.close.assert_called_once()


class AutopilotMaxPerDayTest(Base):
    def entry(self, pid="ds"):
        return store.autopilot()["projects"][pid]

    def follow(self, pid="ds", thread="idle1", **cfg_kw):
        self.seed(pid, thread, max_per_day=None, **cfg_kw)

    def test_helper_falls_back_to_the_config_default(self):
        self.assertEqual(autopilot.max_per_day({}, {}), 4)
        self.assertEqual(autopilot.max_per_day({"default_max_per_day": 6}, {}), 6)
        self.assertEqual(autopilot.max_per_day({"default_max_per_day": 6}, {"max_per_day": None}), 6)
        self.assertEqual(autopilot.max_per_day({"default_max_per_day": 6}, {"max_per_day": 2}), 2)

    def test_cap_check_uses_the_default(self):
        self.follow(default_max_per_day=1)
        cfg = store.autopilot()
        cfg["projects"]["ds"]["nudged_on"] = {NOW.date().isoformat(): 1}
        store.save_autopilot(cfg)
        agents = {"idle1": {"state": "done", "since": "2026-10-27T12:00:00Z"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(now=NOW)
            self.assertEqual(summary["results"], {"ds": "skipped project cap (1/1 today)"})
            me.assert_not_called()
            autopilot.set_limit("default_max_per_day", 2)
            self.assertEqual(autopilot.decide(store.autopilot(), "ds", NOW, agents, {}, True, False)[0], "nudged")

    def test_store_refuses_a_bad_default(self):
        for bad in (0, "4", True, 1001, None):
            store.write("autopilot.json", {"paused": False, "default_max_per_day": bad, "projects": {}})
            with self.assertRaises(store.FactoryError):
                store.autopilot()

    def test_page_data_tells_default_from_own(self):
        self.follow("a", default_max_per_day=7)
        self.seed("b", "idle-b", max_per_day=2)
        with mock.patch.object(autopilot, "agent_rows", return_value={}):
            data = build.autopilot_data({}, [], NOW, [])
        self.assertEqual(data["default_max_per_day"], 7)
        self.assertEqual([(r["project"], r["max_per_day"], r["own_max"]) for r in data["projects"]],
                         [("a", 7, False), ("b", 2, True)])

    def test_save_sets_clears_and_refuses_max_per_day(self):
        self.seed("ds", "idle1", max_per_day=4)

        def save(**kw):
            return serve.save_autopilot({"action": "save", "project": "ds", **kw})[0]

        self.assertEqual(save(max_per_day=9), 200)
        self.assertEqual(self.entry()["max_per_day"], 9)
        for bad in (0, -1, 2.5, "3", True, 1001):
            self.assertEqual(save(max_per_day=bad), 400, bad)
        self.assertEqual(self.entry()["max_per_day"], 9)
        self.assertEqual(save(workers=2), 200)  # no key: untouched
        self.assertEqual(self.entry()["max_per_day"], 9)
        self.assertEqual(save(max_per_day=None), 200)
        self.assertNotIn("max_per_day", self.entry())

    def test_cap_and_default_actions(self):
        for action, key in (("cap", "daily_cap"), ("default", "default_max_per_day")):
            self.assertEqual(serve.save_autopilot({"action": action, "value": 6}), (200, {key: 6}))
            for bad in (0, 2.5, "7", True, None):
                self.assertEqual(serve.save_autopilot({"action": action, "value": bad})[0], 400, (action, bad))
            self.assertEqual(store.autopilot()[key], 6)
        self.assertEqual(serve.save_autopilot({"action": "default", "value": 1001})[0], 400)

    def test_page_add_follows_the_default_unless_given_one(self):
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "shop", "--name", "Shop"])
            cli.main(["project", "add", "a", "--product", "shop", "--kind", "build", "--name", "A"])
            cli.main(["project", "add", "b", "--product", "shop", "--kind", "build", "--name", "B"])
        with mock.patch.object(autopilot, "agent_rows", return_value={"t1": {}, "t2": {}}):
            for pid, thread, extra in (("a", "t1", {}), ("b", "t2", {"max_per_day": 2})):
                code, body = serve.save_autopilot(
                    {"action": "add", "project": pid, "thread": thread, "goal": "g", **extra})
                self.assertEqual(code, 200, body)
        self.assertNotIn("max_per_day", self.entry("a"))
        self.assertEqual(self.entry("b")["max_per_day"], 2)

    def test_cli_default_and_set_max_per_day(self):
        self.seed("ds", "idle1", max_per_day=4)
        self.ok("autopilot", "default", "6")
        self.assertEqual(store.autopilot()["default_max_per_day"], 6)
        self.assertIn("bad default", self.fails("autopilot", "default", "0"))
        self.ok("autopilot", "set", "ds", "--max-per-day", "default")
        self.assertNotIn("max_per_day", self.entry())
        self.ok("autopilot", "set", "ds", "--max-per-day", "3")
        self.assertEqual(self.entry()["max_per_day"], 3)
        self.assertIn("bad --max-per-day", self.fails("autopilot", "set", "ds", "--max-per-day", "0"))
        self.assertIn("bad count", self.fails("autopilot", "set", "ds", "--max-per-day", "lots"))
        self.assertEqual(self.entry()["max_per_day"], 3)

    def test_cli_follow_default(self):
        def own():
            return {pid: e.get("max_per_day") for pid, e in store.autopilot()["projects"].items()}

        def follow_default(*extra):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["autopilot", "follow-default", *extra]), 0)
            return out.getvalue()

        self.seed("a", "t-a", max_per_day=4)
        self.seed("b", "t-b", max_per_day=2)
        self.seed("c", "t-c", max_per_day=4)
        self.follow("d", "t-d")
        self.assertIn("bad --only-max", self.fails("autopilot", "follow-default", "--only-max", "0"))
        self.assertIn("2 projects now follow the default (4 per day); 1 keep their own max",
                      follow_default("--only-max", "4"))
        self.assertEqual(own(), {"a": None, "b": 2, "c": None, "d": None})
        self.assertIn("1 projects now follow", follow_default())
        self.assertEqual(own(), dict.fromkeys("abcd"))
        self.assertIn("0 projects now follow the default (4 per day); 0 keep", follow_default())


class AutopilotAutoEnrolTest(Base):
    def setUp(self):
        super().setUp()
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])

    def _add_project(self, pid, name="DS", closed_at=None):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", pid, "--product", "bk", "--kind", "build", "--name", name])
        if closed_at:
            p = store.find_project(pid)
            p["closedAt"] = closed_at
            store.save_project(p)

    def test_open_project_with_linked_thread_gets_enrolled_on_run(self):
        self._add_project("ds", name="DS")
        self._add_project("other", name="Other")
        self.seed("other", "t-taken", goal="keep going")
        agents = {
            "t-taken": {"state": "running", "since": "2026-10-27T13:50:00Z", "project": "ds"},
            "thread:delegated-task:d1": {"state": "done", "since": "2026-10-27T13:40:00Z", "project": "ds"},
            "thread:provider:s1": {"state": "done", "since": "2026-10-27T13:30:00Z", "project": "ds"},
            "t-old": {"state": "done", "since": "2026-10-27T10:00:00Z", "project": "ds"},
            "t-new": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, text = autopilot.run(now=NOW)
        self.assertIn("enrolled ds t-new", text.splitlines())
        entry = store.autopilot()["projects"]["ds"]
        self.assertEqual(entry["thread"], "t-new")
        self.assertTrue(entry["enabled"])
        self.assertEqual(entry["every_hours"], 3)
        self.assertEqual(entry["events"], {"ci": True, "merged": True, "review": True})
        self.assertNotIn("max_per_day", entry)  # a new enrol follows the default
        self.assertEqual(entry["workers"], 1)
        self.assertEqual(entry["goal"], "DS: every plan unit merged through the review loop")
        self.assertEqual(entry["goal_source"], "auto")
        self.assertEqual(entry["goal_status"], "set")
        self.assertNotIn("ds", summary["results"])  # enrolled this run: its first nudge waits for the next run
        me.assert_not_called()
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"]["ds"], "nudged")
        self.assertEqual(me.call_args.args[0], "t-new")

    def test_existing_off_entry_stays_off(self):
        self._add_project("ds", name="DS")
        self._add_project("ds2", name="DS2")
        self.seed("ds", "t-old", goal="custom goal", every_hours=6, enabled=False)
        agents = {
            "t-new": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"},
            "t2": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds2"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            _, text = autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ds"]
        self.assertFalse(entry["enabled"])
        self.assertEqual((entry["thread"], entry["goal"], entry["every_hours"]), ("t-old", "custom goal", 6))
        self.assertIn("enrolled ds2 t2", text.splitlines())
        me.assert_not_called()

    def test_closed_project_is_not_enrolled(self):
        self._add_project("ds-closed", name="Closed", closed_at="2026-10-26T10:00:00Z")
        self._add_project("ds-open", name="Open")
        agents = {
            "t-closed": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds-closed"},
            "t-open": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds-open"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"):
            _, text = autopilot.run(now=NOW)
        projs = store.autopilot()["projects"]
        self.assertNotIn("ds-closed", projs)
        self.assertIn("ds-open", projs)
        self.assertIn("enrolled ds-open t-open", text.splitlines())
        self.assertNotIn("ds-closed", text)

    def test_no_thread_skips_and_writes_nothing(self):
        self._add_project("ds", name="DS")
        agents = {
            "thread:delegated-task:d1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"},
            "thread:provider:s1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch.object(store, "emit") as emit:
            _, text = autopilot.run(now=NOW)
        self.assertIn("skipped ds no agent thread", text.splitlines())
        self.assertIsNone(store.read("autopilot.json", None))
        me.assert_not_called()
        emit.assert_not_called()

    def test_dry_run_enrol_writes_nothing(self):
        self._add_project("ds", name="DS")
        agents = {"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch.object(store, "emit") as emit:
            _, text = autopilot.run(dry=True, now=NOW)
        self.assertIn("would enrol ds t1", text.splitlines())
        self.assertIsNone(store.read("autopilot.json", None))
        me.assert_not_called()
        emit.assert_not_called()

    def test_removed_project_is_not_enrolled_again_until_added(self):
        self._add_project("ds", name="DS")
        agents = {"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
            with mock.patch("sys.stdout"):
                cli.main(["autopilot", "remove", "ds"])
            _, text = autopilot.run(now=NOW)
        self.assertNotIn("ds", store.autopilot()["projects"])
        self.assertNotIn("enrolled ds", text)
        with mock.patch("sys.stdout"):
            cli.main(["autopilot", "add", "ds", "--thread", "t1", "--goal", "back on", "--force"])
        cfg = store.autopilot()
        self.assertEqual(cfg["projects"]["ds"]["goal"], "back on")
        self.assertNotIn("ds", cfg.get("removed") or [])  # add clears the opt-out

    def test_failed_and_old_threads_are_not_picked(self):
        self._add_project("ds", name="DS")
        agents = {
            "t-failed": {"state": "failed", "since": "2026-10-27T13:00:00Z", "project": "ds"},
            "t-stalled": {"state": "stalled", "since": "2026-10-27T13:00:00Z", "project": "ds"},
            "t-ancient": {"state": "done", "since": "2026-09-01T12:00:00Z", "project": "ds"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"):
            _, text = autopilot.run(now=NOW)
        self.assertIn("skipped ds no agent thread", text.splitlines())
        self.assertIsNone(store.read("autopilot.json", None))

    def test_loop_project_gets_a_goal_it_can_meet(self):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Loop"])
        agents = {"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "lp"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
        self.assertNotIn("plan unit", store.autopilot()["projects"]["lp"]["goal"])

    def test_hand_set_entries_get_the_shared_cap_before_auto_ones(self):
        self.seed("a-auto", "t-auto", daily_cap=1)
        self.seed("z-hand", "t-hand")
        cfg = store.autopilot()
        cfg["projects"]["a-auto"]["goal_source"] = "auto"  # sorts first by name, must still go last
        store.save_autopilot(cfg)
        agents = {"t-auto": {"state": "done", "since": "2026-10-27T12:00:00Z"},
                  "t-hand": {"state": "done", "since": "2026-10-27T12:00:00Z"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"]["z-hand"], "nudged")
        self.assertEqual(me.call_args_list[0].args[0], "t-hand")
        self.assertNotEqual(summary["results"]["a-auto"], "nudged")

    def test_a_removed_list_of_the_wrong_shape_is_refused(self):
        store.write("autopilot.json", {"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {}, "removed": "ds"})
        with self.assertRaises(store.FactoryError):
            store.autopilot()

    def test_parked_project_is_skipped_and_not_enrolled(self):
        self._add_project("ds-parked", name="Parked")
        self.seed("ds-parked", "t-parked")
        p = store.find_project("ds-parked")
        p["parked"] = {"reason": "Waiting on budget", "at": "2026-10-27T10:00:00Z"}
        store.save_project(p)
        self._add_project("ds-new-parked", name="New Parked")
        p2 = store.find_project("ds-new-parked")
        p2["parked"] = {"reason": "Hold", "at": "2026-10-27T10:00:00Z"}
        store.save_project(p2)
        self._add_project("ds-open", name="Open")
        agents = {
            "t-parked": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds-parked"},
            "t-new-parked": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds-new-parked"},
            "t-open": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds-open"},
        }
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch("factory.relay.trigger_delivery_async"):
            summary, text = autopilot.run(now=NOW)
        self.assertEqual(summary["results"]["ds-parked"], "skipped parked")
        projs = store.autopilot()["projects"]
        self.assertNotIn("ds-new-parked", projs)
        self.assertIn("ds-open", projs)
        self.assertNotIn("ds-new-parked", text)
        # only ds-open (newly enrolled) should be nudged, never t-parked or t-new-parked
        nudged_threads = [c.args[0] for c in me.call_args_list]
        self.assertNotIn("t-parked", nudged_threads)
        self.assertNotIn("t-new-parked", nudged_threads)

    def test_reopens_done_entry_when_next_has_work(self):
        self._add_project("ds", name="DS")
        p = store.find_project("ds")
        p["phases"] = [{"name": "A", "total": 1, "merged": 1}]
        p["next"] = ["launch in prod"]
        store.save_project(p)
        self.seed("ds", "t1", goal="old goal", enabled=False,
                  history=[{"at": "2026-10-27T10:00:00Z", "result": "done"}])
        agents = {"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}

        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(only="other", now=NOW)
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])
        self.assertEqual(summary["results"], {})
        me.assert_not_called()

        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ds"]
        self.assertTrue(entry["enabled"])
        self.assertEqual(entry["goal"], "Next still lists work after the plan: plan each next item as a phase and "
                                        "build it, drop it, or close the project")
        self.assertFalse(autopilot.touches_sensitive(entry["goal"]))
        self.assertEqual(entry["goal_source"], "auto")
        self.assertEqual([h["result"] for h in entry["history"][-2:]], ["reopened: next has work", "nudged"])
        self.assertEqual(summary["results"]["ds"], "nudged")
        me.assert_called_once()

    def test_does_not_reopen_parked_closed_empty_next_manual_off_removed_or_dry(self):
        for pid, next_items, extra, history in (
            ("p-parked", ["ship"], {"parked": {"reason": "Hold", "at": "2026-10-27T09:00:00Z"}},
             [{"at": "2026-10-27T10:00:00Z", "result": "done"}]),
            ("p-closed", ["ship"], {"closedAt": "2026-10-27T09:00:00Z"},
             [{"at": "2026-10-27T10:00:00Z", "result": "done"}]),
            ("p-empty", [], {}, [{"at": "2026-10-27T10:00:00Z", "result": "done"}]),
            ("p-manual", ["ship"], {}, [{"at": "2026-10-27T10:00:00Z", "result": "nudged"}]),
            ("p-removed", ["ship"], {}, [{"at": "2026-10-27T10:00:00Z", "result": "done"}]),
        ):
            self._add_project(pid, name=pid)
            p = store.find_project(pid)
            p["next"] = next_items
            p.update(extra)
            store.save_project(p)
            self.seed(pid, f"t-{pid}", goal="old", enabled=False, history=history)
        cfg = store.autopilot()
        cfg["removed"] = ["p-removed"]
        store.save_autopilot(cfg)

        self._add_project("p-dry", name="Dry")
        pd = store.find_project("p-dry")
        pd["next"] = ["ship"]
        store.save_project(pd)
        self.seed("p-dry", "t-dry", goal="old", enabled=False,
                  history=[{"at": "2026-10-27T10:00:00Z", "result": "done"}])

        agents = {
            "t-p-parked": {"state": "done", "since": "2026-10-27T12:00:00Z"},
            "t-p-closed": {"state": "done", "since": "2026-10-27T12:00:00Z"},
            "t-p-empty": {"state": "done", "since": "2026-10-27T12:00:00Z"},
            "t-p-manual": {"state": "done", "since": "2026-10-27T12:00:00Z"},
            "t-p-removed": {"state": "done", "since": "2026-10-27T12:00:00Z"},
            "t-dry": {"state": "done", "since": "2026-10-27T12:00:00Z"},
        }
        before = store.autopilot()
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me, \
             mock.patch.object(store, "emit") as emit:
            summary, _ = autopilot.run(dry=True, now=NOW)
        self.assertEqual(store.autopilot(), before)
        self.assertEqual(summary["results"], {"p-dry": "nudged"})
        me.assert_not_called()
        emit.assert_not_called()

        # drop p-dry and confirm a live run leaves all five negative cases disabled and unnudged
        cfg = store.autopilot()
        del cfg["projects"]["p-dry"]
        cfg["removed"].append("p-dry")
        store.save_autopilot(cfg)
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            summary, _ = autopilot.run(now=NOW)
        self.assertEqual(summary["results"], {})
        me.assert_not_called()
        for pid in ("p-parked", "p-closed", "p-empty", "p-manual", "p-removed"):
            self.assertFalse(store.autopilot()["projects"][pid]["enabled"], pid)

    def _done_with_next(self, pid, thread, kind="build"):
        with mock.patch("sys.stdout"):
            cli.main(["project", "add", pid, "--product", "bk", "--kind", kind, "--name", pid])
        p = store.find_project(pid)
        p["next"] = ["ship"]
        store.save_project(p)
        self.seed(pid, thread, goal="fix the login bug", enabled=False,
                  history=[{"at": "2026-10-27T10:00:00Z", "result": "done"}])

    def test_does_not_reopen_run_project(self):
        self._done_with_next("ops", "t-ops", kind="run")
        agents = {"t-ops": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ops"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ops"]
        self.assertFalse(entry["enabled"])
        self.assertEqual(entry["goal"], "fix the login bug")
        me.assert_not_called()

    def test_owner_off_after_done_stays_off(self):
        self._done_with_next("ds", "t1")
        autopilot.set_enabled("ds", True)
        autopilot.set_enabled("ds", False)  # the dashboard toggle: no note
        agents = {"t1": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch("factory.relay.enqueue_message") as me:
            autopilot.run(now=NOW)
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])
        me.assert_not_called()

    def test_no_reopen_while_t3_unreadable(self):
        self._done_with_next("ds", "t1")
        with mock.patch.object(autopilot, "agent_rows", side_effect=RuntimeError("t3 down")), \
             mock.patch("factory.relay.enqueue_message") as me:
            autopilot.run(now=NOW)
        self.assertFalse(store.autopilot()["projects"]["ds"]["enabled"])
        me.assert_not_called()

    def test_reopen_moves_to_newest_thread_when_old_one_is_gone(self):
        self._done_with_next("ds", "t-old")
        agents = {"t-new": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch.object(autopilot, "drivable", return_value=True), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ds"]
        self.assertTrue(entry["enabled"])
        self.assertEqual(entry["thread"], "t-new")

    def test_reopen_waits_for_a_live_thread(self):
        self._done_with_next("ds", "t-old")
        with mock.patch.object(autopilot, "agent_rows", return_value={}), \
             mock.patch("factory.relay.enqueue_message") as me:
            autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ds"]
        self.assertFalse(entry["enabled"])
        self.assertEqual(entry["history"][-1]["result"], "done")  # still reopenable next run
        me.assert_not_called()
        agents = {"t-new": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch.object(autopilot, "drivable", return_value=True), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
        entry = store.autopilot()["projects"]["ds"]
        self.assertTrue(entry["enabled"])
        self.assertEqual(entry["thread"], "t-new")

    def test_reopen_leaves_a_thread_another_entry_now_drives(self):
        self._done_with_next("ds", "t-shared")
        self.seed("other", "t-shared", goal="other goal")
        agents = {"t-shared": {"state": "done", "since": "2026-10-27T12:00:00Z"},
                  "t-ds": {"state": "done", "since": "2026-10-27T11:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch.object(autopilot, "drivable", return_value=True), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
        cfg = store.autopilot()["projects"]
        self.assertEqual(cfg["ds"]["thread"], "t-ds")
        self.assertEqual(cfg["other"]["thread"], "t-shared")

    def test_reopen_leaves_a_thread_now_driving_another_project(self):
        self._done_with_next("ds", "t-shared")
        agents = {"t-shared": {"state": "done", "since": "2026-10-27T12:00:00Z", "project": "other"},
                  "t-ds": {"state": "done", "since": "2026-10-27T11:00:00Z", "project": "ds"}}
        with mock.patch.object(autopilot, "agent_rows", return_value=agents), \
             mock.patch.object(autopilot, "drivable", return_value=True), \
             mock.patch("factory.relay.enqueue_message"):
            autopilot.run(now=NOW)
        self.assertEqual(store.autopilot()["projects"]["ds"]["thread"], "t-ds")
