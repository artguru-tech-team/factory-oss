import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock
from urllib.parse import parse_qs

from factory import autopilot, build, cli, relay, serve, store, supervisor

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def ok(self, *argv):
        code, obj, err = run(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def events(self, *argv):
        return self.ok("events", *argv)["events"]

    def setup_project(self):
        self.ok("product", "set", "acme", "--name", "Acme", "--repo", "o/r")
        self.ok("project", "add", "ds", "--product", "acme", "--kind", "build", "--name", "DS")


class CliEvents(Base):
    def test_update_writes_a_cli_event_with_the_next_seq(self):
        self.setup_project()
        before = self.ok("events", "--since", "0")["events"]
        self.ok("update", "ds", "--health", "on-track", "--agent", "ab", "secret free text")
        after = self.ok("events", "--since", "0")["events"]
        self.assertEqual(len(after), len(before) + 1)
        e = after[-1]
        self.assertEqual((e["type"], e["cmd"], e["project"], e["ok"]), ("cli", "update", "ds", True))
        self.assertEqual(e["seq"], len(after))
        self.assertNotIn("secret free text", json.dumps(e))

    def test_read_commands_and_dry_runs_write_no_event(self):
        self.setup_project()
        n = len(self.events("--since", "0"))
        self.ok("project", "list")
        self.ok("events")
        self.ok("product", "list")
        self.assertEqual(len(self.events("--since", "0")), n)

    def test_log_write_skips_dry_runs_failures_and_free_text_projects(self):
        from argparse import Namespace
        cli.log_write(Namespace(cmdname="sweep run", dry_run=True))
        cli.log_write(Namespace(cmdname="release check", exit_code=2))
        self.assertEqual(self.events("--since", "0"), [])
        cli.log_write(Namespace(cmdname="update", project="not an id, free text"))
        (e,) = self.events("--since", "0")
        self.assertIsNone(e["project"])

    def test_frequent_cron_jobs_log_no_cli_event(self):
        for argv in (["supervise"], ["relay", "retry"], ["autopilot", "run"], ["fixlane", "collect"], ["chatscan"]):
            self.assertFalse(getattr(cli.parser().parse_args(argv), "write", False), argv)
        self.assertTrue(cli.parser().parse_args(["update", "x", "--health", "on-track", "--agent", "ab", "t"]).write)

    def test_group_commands_are_named_group_and_sub(self):
        self.setup_project()
        cmds = [e["cmd"] for e in self.events("--since", "0")]
        self.assertEqual(cmds, ["product set", "project add"])

    def test_filters_and_limit(self):
        self.setup_project()
        self.ok("update", "ds", "--health", "on-track", "--agent", "ab", "t")
        self.assertEqual([e["cmd"] for e in self.events("--type", "cli", "--project", "ds")], ["project add", "update"])
        self.assertEqual(len(self.events("--since", "0", "--limit", "1")), 1)
        self.assertEqual(self.events("--type", "nudge"), [])

    def test_emit_failure_does_not_fail_the_command(self):
        self.setup_project()
        log = os.path.join(self.tmp.name, "events.jsonl")
        os.remove(log)
        os.mkdir(log)  # cannot be appended to
        code, _, err = run("update", "ds", "--health", "on-track", "--agent", "ab", "t")
        self.assertEqual(code, 0, err)
        self.assertIn("events", err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "updates", "ds.jsonl")))


class Log(Base):
    def line_bytes(self):
        """Bytes of one small event line (all lines in these tests have the same width)."""
        store.emit("t", i=0)
        p = os.path.join(self.tmp.name, "events.jsonl")
        n = os.path.getsize(p)
        os.remove(p)
        return n

    def test_parallel_emits_get_distinct_consecutive_seqs(self):
        code = "from factory import store; store.emit('t', n=1)"
        procs = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stderr=subprocess.PIPE) for _ in range(20)]
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err)
        seqs = [e["seq"] for e in self.events("--since", "0")]
        self.assertEqual(sorted(seqs), list(range(1, 21)))

    def test_a_torn_last_line_never_repeats_a_seq(self):
        store.emit("a")
        store.emit("b")
        with open(os.path.join(self.tmp.name, "events.jsonl"), "a") as f:
            f.write('{"seq": 3, "at": "2026')  # crash mid-write
        store.emit("c")
        store.emit("d")
        self.assertEqual([(e["seq"], e["type"]) for e in self.events("--since", "0")], [(1, "a"), (2, "b"), (3, "c"), (4, "d")])

    def test_a_long_torn_tail_or_a_bool_seq_never_sends_seq_back(self):
        for t in "abc":
            store.emit(t)
        with open(os.path.join(self.tmp.name, "events.jsonl"), "a") as f:
            f.write("x" * 9000 + "\n" + '{"seq": true}')  # garbage past the first 4 KB window, then a bool seq
        self.assertEqual(store.emit("d"), 4)
        self.assertEqual([e["seq"] for e in self.events("--since", "0")], [1, 2, 3, 4])

    def test_seq_takes_the_higher_of_the_two_files(self):
        for t in "abcd":
            store.emit(t)
        os.replace(os.path.join(self.tmp.name, "events.jsonl"), os.path.join(self.tmp.name, "events.1.jsonl"))
        with open(os.path.join(self.tmp.name, "events.jsonl"), "w") as f:
            f.write('{"seq": 1, "type": "stray"}\n')
        self.assertEqual(store.emit("e"), 5)

    def test_a_crash_right_after_rotation_keeps_logging(self):
        for t in "abc":
            store.emit(t)
        os.replace(os.path.join(self.tmp.name, "events.jsonl"), os.path.join(self.tmp.name, "events.1.jsonl"))
        self.assertEqual(store.emit("d"), 4)
        self.assertEqual(store.emit("e"), 5)
        self.assertEqual([e["seq"] for e in self.events("--since", "0")], [1, 2, 3, 4, 5])

    def test_retention_rotates_and_seq_keeps_counting(self):
        with mock.patch.object(store, "EVENTS_MAX_BYTES", self.line_bytes() * 3 - 1):
            for i in range(8):
                store.emit("t", i=i)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "events.1.jsonl")))
        out = self.ok("events", "--since", "5")
        self.assertEqual([e["seq"] for e in out["events"]], [6, 7, 8])
        self.assertFalse(out["missed"])

    def test_since_below_the_oldest_kept_seq_is_missed(self):
        with mock.patch.object(store, "EVENTS_MAX_BYTES", self.line_bytes() * 2 - 1):
            for i in range(7):  # seq 1..4 are replaced by the second rotation
                store.emit("t", i=i)
        out = self.ok("events", "--since", "1")
        self.assertTrue(out["missed"])
        oldest = out["oldest"]
        self.assertGreater(oldest, 2)
        self.assertEqual([e["seq"] for e in out["events"]][0], oldest)
        self.assertFalse(self.ok("events", "--since", str(oldest - 1))["missed"])
        code, _, _ = run("events", "--since", "1")
        self.assertEqual(code, 0)

    def test_text_output_says_to_re_read_state(self):
        with mock.patch.object(store, "EVENTS_MAX_BYTES", self.line_bytes() * 2 - 1):
            for i in range(7):
                store.emit("t", i=i)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["events", "--since", "1"]), 0)
        self.assertIn("re-read", out.getvalue())

    def test_missed_edges(self):
        with mock.patch.object(store, "EVENTS_MAX_BYTES", self.line_bytes() * 2 - 1):
            for i in range(7):
                store.emit("t", i=i)
        oldest = self.ok("events", "--since", "0")["oldest"]
        self.assertTrue(self.ok("events", "--since", str(oldest - 2))["missed"])
        self.assertFalse(self.ok("events", "--since", str(oldest - 1))["missed"])
        self.assertFalse(self.ok("events", "--since", "7")["missed"])  # up to date
        self.assertTrue(self.ok("events", "--since", "99")["missed"])  # the log was reset below the reader's seq

    def test_negative_since_is_refused(self):
        code, _, err = run("events", "--since", "-1")
        self.assertEqual(code, 1)
        self.assertIn("since", err)
        self.assertEqual(serve.events_data(parse_qs("since=-1"))[0], 400)

    def test_api_limit_is_capped(self):
        for i in range(3):
            store.emit("t", i=i)
        with mock.patch.object(serve, "EVENTS_LIMIT_MAX", 2):
            self.assertEqual(len(serve.events_data(parse_qs("since=0&limit=1000000"))[1]["events"]), 2)

    def test_api_answers_the_same_shape(self):
        for i in range(3):
            store.emit("t", i=i)
        status, body = serve.events_data(parse_qs("since=1"))
        self.assertEqual(status, 200)
        self.assertEqual([e["seq"] for e in body["events"]], [2, 3])
        self.assertFalse(body["missed"])
        self.assertEqual(serve.events_data(parse_qs("since=x"))[0], 400)


class JobEvents(Base):
    def run_checks(self, found, live=True):
        fn = lambda ctx: found
        with mock.patch.object(supervisor, "CHECKS", [("t", fn)]):
            return supervisor.run(live=live, now=NOW, ctx={"now": NOW})

    def test_supervisor_opens_then_resolves(self):
        f = supervisor.finding("app:gap", "warn", "a gap", "evidence", {"kind": "record"})
        self.run_checks([f])
        self.run_checks([f])  # still open: no second event
        self.run_checks([])
        ev = self.events("--since", "0")
        self.assertEqual([e["type"] for e in ev], ["finding.opened", "finding.resolved"])
        self.assertEqual((ev[0]["signature"], ev[0]["severity"]), ("app:gap", "warn"))
        self.assertEqual(ev[1]["signature"], "app:gap")

    def test_supervisor_logs_a_finding_that_comes_back(self):
        f = supervisor.finding("app:gap", "warn", "a gap", "evidence", {"kind": "record"})
        self.run_checks([f])
        self.run_checks([])
        self.run_checks([f])
        self.assertEqual([e["type"] for e in self.events("--since", "0")],
                         ["finding.opened", "finding.resolved", "finding.opened"])

    def test_supervisor_escalation_is_an_event(self):
        f = supervisor.finding("app:big", "crit", "big", "evidence", {"kind": "escalate", "project": "ds"})
        with mock.patch.object(supervisor.store, "add_ask_item", return_value={"id": "d1"}):
            self.run_checks([f])
        self.run_checks([])
        ev = self.events("--since", "0")
        self.assertEqual([e["type"] for e in ev], ["finding.opened", "finding.escalated", "finding.resolved"])
        self.assertEqual({e["project"] for e in ev}, {"ds"})
        self.assertEqual([e["type"] for e in self.events("--project", "ds")], [e["type"] for e in ev])

    def test_a_finding_without_a_project_logs_null(self):
        self.run_checks([supervisor.finding("vps:disk", "warn", "disk", "evidence", {"kind": "infra"})])
        (e,) = self.events("--since", "0")
        self.assertIsNone(e["project"])

    def test_supervisor_non_live_run_still_logs_findings(self):
        self.run_checks([supervisor.finding("app:gap", "warn", "a gap", "evidence", {"kind": "record"})], live=False)
        self.assertEqual([e["type"] for e in self.events("--since", "0")], ["finding.opened"])

    def test_autopilot_record_emits_a_nudge_event(self):
        entry = {"thread": "t-1"}
        autopilot._record(entry, "nudged", NOW, "ds")
        autopilot._record(entry, "skipped working", NOW, "ds")
        autopilot._record(entry, "skipped working", NOW, "ds")  # repeated: not recorded again
        ev = self.events("--type", "nudge")
        self.assertEqual([(e["project"], e["thread"], e["result"]) for e in ev],
                         [("ds", "t-1", "nudged"), ("ds", "t-1", "skipped working")])

    def test_autopilot_dry_run_logs_nothing(self):
        cfg = {"projects": {"ds": {"thread": None}}}
        self.assertEqual(autopilot.decide(cfg, "ds", NOW, {}, {}, True, False)[0], "skipped thread gone")
        self.assertEqual(self.events("--since", "0"), [])
        autopilot.decide(cfg, "ds", NOW, {}, {}, False, False)
        (e,) = self.events("--type", "nudge")
        self.assertEqual((e["project"], e["result"]), ("ds", "skipped thread gone"))

    def test_relay_delivery_is_an_event(self):
        item = relay.enqueue_message("t-9", "hi")
        with store.lock():
            items = relay.load_outbox()
            items[0].update(state="sent", sentAt="2026-01-01T00:00:00Z")
            store.write(relay.RELAY_REL, items)
        with mock.patch.object(relay.t3, "thread_user_messages", return_value=[f"[factory relay {item['id']}] hi"]):
            relay.confirm_sent(now=NOW, con=mock.MagicMock())
        (e,) = self.events("--type", "relay.delivered")
        self.assertEqual((e["item"], e["thread"]), (item["id"], "t-9"))

    def test_relay_retry_is_not_an_event(self):
        relay.enqueue_message("t-9", "hi")
        with mock.patch.object(relay, "get_webhook", return_value="https://example.com/hook"), \
                mock.patch.object(relay, "is_thread_live", return_value=True), \
                mock.patch.object(relay, "deliver_item", return_value=(False, "URLError")):
            relay.send_queued()
        self.assertEqual(self.events("--type", "relay.failed"), [])

    def test_relay_final_failure_is_an_event(self):
        item = relay.enqueue_message("t-9", "hi")
        with store.lock():
            items = relay.load_outbox()
            items[0].update(state="sent", sentAt="2026-01-01T00:00:00Z", confirmTries=2)
            store.write(relay.RELAY_REL, items)
        with mock.patch.object(relay.t3, "thread_user_messages", return_value=[]):
            relay.confirm_sent(now=NOW, con=mock.MagicMock())
        (e,) = self.events("--type", "relay.failed")
        self.assertEqual((e["item"], e["thread"], e["error"]), (item["id"], "t-9", "not confirmed in the session"))

    def test_relay_stale_message_is_an_event(self):
        item = relay.enqueue_message("t-9", "hi")
        with store.lock():
            items = relay.load_outbox()
            items[0]["at"] = "2026-01-01T00:00:00Z"  # older than 24 h: dropped unsent
            store.write(relay.RELAY_REL, items)
        with mock.patch.object(relay, "get_webhook", return_value="https://example.com/hook"):
            relay.send_queued()
        (e,) = self.events("--type", "relay.stale")
        self.assertEqual((e["item"], e["thread"], e["error"]), (item["id"], "t-9", "message expired (> 24h old)"))
        with mock.patch.object(relay, "get_webhook", return_value="https://example.com/hook"):
            relay.send_queued()  # already stale: not logged again
        relay.enqueue_message("t-8", "again")  # prunes the outbox, stale item included
        self.assertEqual(len(self.events("--type", "relay.stale")), 1)

    def test_relay_message_to_a_gone_thread_is_a_stale_event(self):
        item = relay.enqueue_message("t-9", "hi")
        with mock.patch.object(relay, "get_webhook", return_value="https://example.com/hook"), \
                mock.patch.object(relay, "is_thread_live", return_value=False), \
                mock.patch.object(relay, "deliver_item") as send:
            relay.send_queued()
        send.assert_not_called()
        (e,) = self.events("--type", "relay.stale")
        self.assertEqual((e["item"], e["error"]), (item["id"], "thread no longer live"))

    def test_an_older_build_that_finishes_last_logs_nothing(self):
        rows = [{"hc": "1A", "thread": "t-1", "project": "ds", "state": "working"}]
        build.agent_events(rows, "2026-11-10T12:00:00Z")
        newer = [{**rows[0], "state": "done"}]
        build.agent_events(newer, "2026-11-10T12:10:00Z")  # logs working -> done
        build.agent_events(rows, "2026-11-10T12:05:00Z")  # collected before it: must not log done -> working
        build.agent_events(newer, "2026-11-10T12:20:00Z")  # nor make the next build log working -> done again
        ev = self.events("--type", "agent.status")
        self.assertEqual([(e["old"], e["new"]) for e in ev], [("working", "done")])

    def test_a_flat_baseline_from_an_older_release_still_counts(self):
        with open(os.path.join(self.tmp.name, "events-agents.json"), "w") as f:
            f.write('{"t-1": "working"}')
        build.agent_events([{"hc": "1A", "thread": "t-1", "project": "ds", "state": "done"}], "2026-11-10T12:00:00Z")
        self.assertEqual(len(self.events("--type", "agent.status")), 1)

    def test_build_emits_agent_status_changes_only(self):
        rows = [{"hc": "1A", "thread": "t-1", "project": "ds", "state": "working"}]
        build.agent_events(rows, "2026-11-10T12:00:00Z")  # first sight: nothing to compare with
        build.agent_events(rows, "2026-11-10T12:10:00Z")
        rows[0]["state"] = "done"
        build.agent_events(rows, "2026-11-10T12:20:00Z")
        (e,) = self.events("--type", "agent.status")
        self.assertEqual((e["thread"], e["project"], e["old"], e["new"]), ("t-1", "ds", "working", "done"))

    def test_a_damaged_agent_baseline_is_replaced(self):
        with open(os.path.join(self.tmp.name, "events-agents.json"), "w") as f:
            f.write("{not json")
        rows = [{"hc": "1A", "thread": "t-1", "project": "ds", "state": "working"}]
        build.agent_events(rows, "2026-11-10T12:00:00Z")  # new baseline, no event
        rows[0]["state"] = "done"
        build.agent_events(rows, "2026-11-10T12:20:00Z")
        self.assertEqual(len(self.events("--type", "agent.status")), 1)

    def test_a_baseline_that_is_not_an_object_is_replaced(self):
        with open(os.path.join(self.tmp.name, "events-agents.json"), "w") as f:
            f.write('"t-1 was here"')  # valid JSON, not an object: `key in prev` is true, prev[key] would fail
        rows = [{"hc": "1A", "thread": "t-1", "project": "ds", "state": "working"}]
        build.agent_events(rows, "2026-11-10T12:00:00Z")
        rows[0]["state"] = "done"
        build.agent_events(rows, "2026-11-10T12:10:00Z")
        self.assertEqual(len(self.events("--type", "agent.status")), 1)

    def test_build_logs_agents_only_when_it_wrote_the_page(self):
        rows = [{"hc": "1A", "thread": "t-1", "project": "ds", "state": "working"}]
        with mock.patch.object(build.roadmap, "sync"), mock.patch.object(build, "render", return_value="p"), \
                mock.patch.object(build, "agent_events") as ev:
            with mock.patch.object(build, "collect", return_value={"written": False, "agents": rows, "builtAt": "b"}):
                build.build()
            ev.assert_not_called()
            with mock.patch.object(build, "collect", return_value={"written": True, "agents": rows, "builtAt": "b"}):
                build.build()
            ev.assert_called_once_with(rows, "b")


if __name__ == "__main__":
    unittest.main()
