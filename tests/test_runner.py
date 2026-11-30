import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import config, relay, runner, t3
from factory.store import FactoryError

NOW = datetime(2026, 10, 27, 14, 0, tzinfo=timezone.utc)


def _make_db(path):
    con = sqlite3.connect(path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p1", "/w/sample-repo", None))
    con.commit()
    return con


def _add_thread(con, tid, title, created="2026-10-27T13:00:00Z", updated=None, archived=None):
    updated = updated or created
    con.execute(
        "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
        (tid, "p1", title, created, updated, archived, None, json.dumps({"lineage": {"rootThreadId": tid}})),
    )


def _add_run(con, tid, status, req, done=None):
    rid = f"run-{tid}-{req}"
    con.execute(
        "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
        (tid, rid, status, req, done, json.dumps({"modelSelection": {"model": "sample-model"}}), "claudeAgent"),
    )


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "statev2.sqlite")
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name, "FACTORY_T3_DB": self.db})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_default_and_unknown_backend(self):
        r = runner.get()
        self.assertIsInstance(r, runner.T3Runner)
        self.assertEqual(r.name, "t3")

        config.set_value("runner.backend", "unknown-backend")
        with self.assertRaises(FactoryError) as ctx:
            runner.get()
        self.assertIn("t3", str(ctx.exception))
        self.assertIn("unknown-backend", str(ctx.exception))

    def test_send_plain_thread_id_does_not_open_db(self):
        with mock.patch("factory.t3.connect") as m_connect, \
             mock.patch("factory.relay.enqueue_message", return_value={"id": "m-1"}) as m_enq:
            res = runner.get().send("t-123", "hello", kind="autopilot", label="forced")
        self.assertEqual(res, {"id": "m-1"})
        m_connect.assert_not_called()
        m_enq.assert_called_once_with("t-123", "hello", kind="autopilot", label="forced")

    def test_launch_no_dispatcher_raises(self):
        with mock.patch("factory.assign.dispatcher", return_value=None):
            with self.assertRaises(FactoryError) as ctx:
                runner.get().launch("do the work", "Sample Task")
        self.assertIn("factory config set assign.dispatcher <thread>", str(ctx.exception))

    def test_launch_enqueues_titled_message_and_returns_title_id(self):
        with mock.patch("factory.assign.dispatcher", return_value="disp-1"), \
             mock.patch("factory.assign.quota_hint", return_value="pick an account with quota"), \
             mock.patch("factory.relay.enqueue_message", return_value={"id": "m-2"}) as m_enq:
            run_id = runner.get().launch("implement feature X", "Feature X")
        self.assertEqual(run_id, "title:Feature X")
        m_enq.assert_called_once()
        disp_arg, text_arg = m_enq.call_args[0]
        self.assertEqual(disp_arg, "disp-1")
        self.assertIn('titled "Feature X"', text_arg)
        self.assertIn("implement feature X", text_arg)

    def test_launch_title_the_relay_reads_back(self):
        from factory import relay
        self.assertEqual(relay.requested_launches('titled "factory/feat/x it\'s"'), ["factory/feat/x it's"])
        for bad in ('a "b" c', "a\\b", ""):
            with mock.patch("factory.assign.dispatcher", return_value="disp-1"), \
                 mock.patch("factory.relay.enqueue_message") as m_enq, self.assertRaises(FactoryError) as ctx:
                runner.get().launch("brief", bad)
            self.assertIn("bad launch title", str(ctx.exception))
            m_enq.assert_not_called()

    def test_status_unknown_title_is_running(self):
        _make_db(self.db).close()
        self.assertEqual(runner.get().status("title:Does Not Exist"), "running")

    def test_send_unresolved_title_raises(self):
        _make_db(self.db).close()
        with self.assertRaises(FactoryError) as ctx:
            runner.get().send("title:Missing Thread", "ping")
        self.assertIn("no thread yet for Missing Thread", str(ctx.exception))

    def test_title_resolves_newest_live_thread_for_status_and_send(self):
        con = _make_db(self.db)
        _add_thread(con, "t-old", "Task A", created="2026-10-27T10:00:00Z")
        _add_run(con, "t-old", "failed", "2026-10-27T10:00:00Z", "2026-10-27T10:05:00Z")
        _add_thread(con, "t-new", "Task A", created="2026-10-27T12:00:00Z")
        _add_run(con, "t-new", "completed", "2026-10-27T12:00:00Z", "2026-10-27T12:10:00Z")
        _add_thread(con, "t-arch", "Task A", created="2026-10-27T13:00:00Z", archived="2026-10-27T13:30:00Z")
        _add_run(con, "t-arch", "failed", "2026-10-27T13:00:00Z", "2026-10-27T13:10:00Z")
        con.commit()
        con.close()

        self.assertEqual(runner.get().status("title:Task A"), "done")
        with mock.patch("factory.relay.enqueue_message", return_value={"id": "m-3"}) as m_enq:
            res = runner.get().send("title:Task A", "follow up", kind="message", label="L")
        self.assertEqual(res, {"id": "m-3"})
        m_enq.assert_called_once_with("t-new", "follow up", kind="message", label="L")

    def test_thread_status_mappings(self):
        con = _make_db(self.db)
        _add_thread(con, "t-norun", "No run", updated="2026-10-27T13:50:00Z")
        _add_thread(con, "t-run", "Running", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-run", "running", "2026-10-27T13:40:00Z")
        _add_thread(con, "t-stalled", "Stalled", updated="2026-10-27T09:00:00Z")
        _add_run(con, "t-stalled", "running", "2026-10-27T08:00:00Z")
        _add_thread(con, "t-unknown", "Unknown", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-unknown", "teleported", "2026-10-27T13:50:00Z")
        _add_thread(con, "t-wait-req", "Wait req", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-wait-req", "completed", "2026-10-27T13:00:00Z", "2026-10-27T13:10:00Z")
        con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", ("t-wait-req", "pending"))
        _add_thread(con, "t-wait-run", "Wait run", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-wait-run", "waiting", "2026-10-27T13:00:00Z")
        _add_thread(con, "t-done", "Done", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-done", "completed", "2026-10-27T13:00:00Z", "2026-10-27T13:50:00Z")
        con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", ("t-done", "resolved"))
        _add_thread(con, "t-fail", "Failed", updated="2026-10-27T13:50:00Z")
        _add_run(con, "t-fail", "completed", "2026-10-27T11:00:00Z", "2026-10-27T11:30:00Z")
        _add_run(con, "t-fail", "failed", "2026-10-27T12:00:00Z", "2026-10-27T12:30:00Z")
        con.commit()
        con.close()

        ro = t3.connect(self.db)
        try:
            self.assertEqual(t3.thread_status(ro, "t-norun", now=NOW), "running")
            self.assertEqual(t3.thread_status(ro, "t-run", now=NOW), "running")
            self.assertEqual(t3.thread_status(ro, "t-stalled", now=NOW), "running")
            self.assertEqual(t3.thread_status(ro, "t-unknown", now=NOW), "running")
            self.assertEqual(t3.thread_status(ro, "t-wait-req", now=NOW), "waiting")
            self.assertEqual(t3.thread_status(ro, "t-wait-run", now=NOW), "waiting")
            self.assertEqual(t3.thread_status(ro, "t-done", now=NOW), "done")
            self.assertEqual(t3.thread_status(ro, "t-fail", now=NOW), "failed")
        finally:
            ro.close()


FAKE_CLAUDE = f"""#!{sys.executable}
import json
import os
import sys
import time

argv_log = os.environ.get("FAKE_CLAUDE_ARGV_LOG")
if argv_log:
    with open(argv_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")

prompt = sys.stdin.read()
if "SLEEP:" in prompt:
    delay = float(prompt.split("SLEEP:", 1)[1].split()[0])
    time.sleep(delay)

sid = os.environ.get("FAKE_CLAUDE_SID", "sess-abc-123")
print(json.dumps({{"type": "system", "subtype": "init", "session_id": sid}}), flush=True)

if "EXIT:" in prompt:
    code = int(prompt.split("EXIT:", 1)[1].split()[0])
    sys.exit(code)

if "IS_ERROR" in prompt:
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "Something broke"}}], "stop_reason": "end_turn"}}}}), flush=True)
    print(json.dumps({{"type": "result", "is_error": True, "result": "Something broke"}}), flush=True)
    sys.exit(0)

if "DENIED" in prompt:
    print(json.dumps({{"type": "result", "is_error": False, "result": "Blocked", "permission_denials": [{{"tool_name": "Bash"}}]}}), flush=True)
    sys.exit(0)

if "NO_RESULT" in prompt:
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "partial"}}], "stop_reason": None}}}}), flush=True)
    sys.exit(0)

if "WAIT_MD" in prompt:
    text = "**Should I proceed?**\\n"
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": text}}], "stop_reason": "end_turn"}}}}), flush=True)
    print(json.dumps({{"type": "result", "is_error": False, "result": text}}), flush=True)
    sys.exit(0)

if "WAIT_FALLBACK" in prompt:
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "Need input_?_` "}}], "stop_reason": "end_turn"}}}}), flush=True)
    print(json.dumps({{"type": "result", "is_error": False}}), flush=True)
    sys.exit(0)

reply = f"Done: {{prompt.strip()}}"
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": reply}}], "stop_reason": "end_turn"}}}}), flush=True)
print(json.dumps({{"type": "result", "is_error": False, "result": reply}}), flush=True)
"""


class ClaudeRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "factory-home")
        self.workdir = os.path.join(self.tmp.name, "workdir")
        os.makedirs(self.home, exist_ok=True)
        os.makedirs(self.workdir, exist_ok=True)
        self.fake_bin = os.path.join(self.tmp.name, "fake-claude")
        with open(self.fake_bin, "w", encoding="utf-8") as f:
            f.write(FAKE_CLAUDE)
        os.chmod(self.fake_bin, os.stat(self.fake_bin).st_mode | stat.S_IXUSR)
        self.argv_log = os.path.join(self.tmp.name, "argv.jsonl")
        env = mock.patch.dict(os.environ, {
            "FACTORY_HOME": self.home,
            "FAKE_CLAUDE_ARGV_LOG": self.argv_log,
        })
        env.start()
        self.addCleanup(env.stop)
        config.set_value("runner.backend", "claude")
        config.set_value("runner.claude.bin", self.fake_bin)

    def tearDown(self):
        self.tmp.cleanup()

    def _poll_until_settled(self, run_id, timeout=5.0):
        r = runner.get()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = r.status(run_id)
            if st != "running":
                return st
            time.sleep(0.02)
        self.fail(f"run {run_id} still running after {timeout}s")

    def test_get_returns_claude_runner(self):
        r = runner.get()
        self.assertIsInstance(r, runner.ClaudeRunner)
        self.assertEqual(r.name, "claude")
        self.assertIn("claude", runner.BACKENDS)

    def test_launch_writes_run_dir_sleeps_running_then_done(self):
        r = runner.get()
        run_id = r.launch("SLEEP:0.25 hello", "My Feature! (v2) " + "x" * 60, cwd=self.workdir)
        self.assertRegex(run_id, r"^c-\d{14}-[a-z0-9-]+$")
        slug_part = run_id.split("-", 2)[2]
        self.assertLessEqual(len(slug_part), 40)

        run_dir = os.path.join(self.home, "runs", run_id)
        self.assertTrue(os.path.isdir(run_dir))
        with open(os.path.join(run_dir, "brief.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "SLEEP:0.25 hello")
        with open(os.path.join(run_dir, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["cwd"], os.path.abspath(self.workdir))
        self.assertEqual(meta["turns"], 1)
        self.assertIsInstance(meta["pid"], int)

        self.assertEqual(r.status(run_id), "running")
        with self.assertRaises(FactoryError):
            r.send(run_id, "too early")

        self.assertEqual(self._poll_until_settled(run_id), "done")

    def test_duplicate_run_id_gets_numeric_suffix(self):
        r = runner.get()
        fixed_now = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        with mock.patch("factory.runner.datetime") as m_dt:
            m_dt.now.return_value = fixed_now
            r1 = r.launch("first", "Same Title", cwd=self.workdir)
            r2 = r.launch("second", "Same Title", cwd=self.workdir)
        self.assertEqual(r1, "c-20261101120000-same-title")
        self.assertEqual(r2, "c-20261101120000-same-title-2")
        self.assertEqual(self._poll_until_settled(r1), "done")
        self.assertEqual(self._poll_until_settled(r2), "done")

    def test_waiting_when_final_text_ends_with_question_mark(self):
        r = runner.get()
        r1 = r.launch("WAIT_MD", "Wait Markdown", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(r1), "waiting")

        r2 = r.launch("WAIT_FALLBACK", "Wait Fallback", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(r2), "waiting")

    def test_failed_on_nonzero_exit_and_on_is_error(self):
        r = runner.get()
        r1 = r.launch("EXIT:3", "Nonzero Exit", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(r1), "failed")

        r2 = r.launch("IS_ERROR", "Is Error", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(r2), "failed")

    def test_refused_tool_calls_alone_do_not_fail_but_no_result_does(self):
        r = runner.get()
        # the caller (a feature stage) judges the outcome; a turn that ended cleanly is done
        self.assertEqual(self._poll_until_settled(r.launch("DENIED", "Denied", cwd=self.workdir)), "done")
        self.assertEqual(self._poll_until_settled(r.launch("NO_RESULT", "No Result", cwd=self.workdir)), "failed")

    def test_runs_may_read_only_the_protos_dir(self):
        r = runner.get()
        self._poll_until_settled(r.launch("hello", "Add dir", cwd=self.workdir))
        with open(self.argv_log, encoding="utf-8") as f:
            argv = json.loads(f.readline())
        i = argv.index("--add-dir")
        self.assertEqual(argv[i + 1], os.path.join(self.home, "protos"))

    def test_a_run_ending_between_the_exit_and_pid_checks_reads_its_result(self):
        r = runner.get()
        run_id = r.launch("hello", "Toctou", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id), "done")
        run_dir = os.path.join(self.home, "runs", run_id)
        os.rename(os.path.join(run_dir, "exit"), os.path.join(run_dir, "exit.later"))

        def ends_now(_pid):  # the run writes its exit file right after the first check
            os.rename(os.path.join(run_dir, "exit.later"), os.path.join(run_dir, "exit"))
            return False
        with mock.patch.object(runner, "_pid_alive", side_effect=ends_now):
            self.assertEqual(r.status(run_id), "done")

    def test_two_sends_at_once_one_is_refused(self):
        import threading
        r = runner.get()
        run_id = r.launch("WAIT_MD", "Race", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id), "waiting")
        results = []

        def go(text):
            try:
                results.append(r.send(run_id, text)["text"])
            except FactoryError as e:
                results.append(str(e))
        ts = [threading.Thread(target=go, args=(t,)) for t in ("SLEEP:1 A", "SLEEP:1 B")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sum("still running" in x for x in results), 1, results)
        self.assertEqual(self._poll_until_settled(run_id), "done")

    def test_failed_when_pid_dead_and_no_exit_file(self):
        r = runner.get()
        run_id = "c-20261101120000-dead-pid"
        run_dir = os.path.join(self.home, "runs", run_id)
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"title": "Dead", "cwd": self.workdir, "started": "2026-11-01T12:00:00Z", "pid": 999999, "turns": 1}, f)

        with mock.patch("factory.runner.os.kill", side_effect=ProcessLookupError):
            self.assertEqual(r.status(run_id), "failed")
        with mock.patch("factory.runner.os.kill", side_effect=PermissionError):
            self.assertEqual(r.status(run_id), "running")
        with self.assertRaises(FactoryError):
            r.status("c-does-not-exist")

    def test_transcript_reader_pending_tool_use_and_non_json_lines(self):
        p = os.path.join(self.tmp.name, "out.jsonl")
        lines = [
            "not json at all",
            json.dumps([1, 2, 3]),
            json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}),
            json.dumps({
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "text", "text": "Running tool"},
                        {"type": "tool_use", "id": "tu-1", "name": "bash", "input": {}},
                    ],
                    "stop_reason": "tool_use",
                },
            }),
        ]
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        info = runner.read_transcript(p)
        self.assertEqual(info["session_id"], "s-1")
        self.assertEqual(info["pending_tools"], {"tu-1"})
        self.assertFalse(info["ended"])

        # Even if stop_reason were end_turn, a pending tool_use keeps ended False
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "Wait"}], "stop_reason": "end_turn"},
            }) + "\n")
        self.assertFalse(runner.read_transcript(p)["ended"])

        # Resolving tool_use via tool_result makes it ended when stop_reason is end_turn
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user",
                "message": {"content": [{"type": "tool_result", "tool_use_id": "tu-1", "content": "ok"}]},
            }) + "\n")
        info = runner.read_transcript(p)
        self.assertEqual(info["pending_tools"], set())
        self.assertTrue(info["ended"])

    def test_send_resumes_with_session_id_and_updates_meta(self):
        r = runner.get()
        run_id = r.launch("WAIT_MD", "Resume Task", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id), "waiting")

        entry = r.send(run_id, "proceed now", kind="autopilot", label="forced")
        self.assertEqual(entry, {
            "id": f"{run_id}-t2",
            "thread": run_id,
            "text": "proceed now",
            "kind": "autopilot",
            "state": "sent",
            "label": "forced",
        })
        self.assertEqual(self._poll_until_settled(run_id), "done")

        entry3 = r.send(run_id, "one more")
        self.assertNotIn("label", entry3)
        self.assertEqual(entry3["id"], f"{run_id}-t3")
        self.assertEqual(self._poll_until_settled(run_id), "done")

        with open(os.path.join(self.home, "runs", run_id, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["turns"], 3)

        with open(self.argv_log, encoding="utf-8") as f:
            invocations = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(invocations), 3)
        self.assertNotIn("--resume", invocations[0])
        self.assertIn("--permission-mode", invocations[0])
        self.assertEqual(invocations[1][-2:], ["--resume", "sess-abc-123"])
        self.assertEqual(invocations[2][-2:], ["--resume", "sess-abc-123"])

    def test_send_without_session_id_raises(self):
        r = runner.get()
        run_id = "c-20261101120000-no-sid"
        run_dir = os.path.join(self.home, "runs", run_id)
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"title": "No Sid", "cwd": self.workdir, "started": "2026-11-01T12:00:00Z", "pid": 999999, "turns": 1}, f)
        with open(os.path.join(run_dir, "exit"), "w", encoding="utf-8") as f:
            f.write("0\n")
        with self.assertRaises(FactoryError):
            r.send(run_id, "hello")

    def test_bad_args_and_missing_bin_raise(self):
        r = runner.get()
        config.set_value("runner.claude.args", "not-a-list")
        with self.assertRaises(FactoryError):
            r.launch("hi", "Bad Args Str", cwd=self.workdir)

        config.set_value("runner.claude.args", '["--ok", 42]', as_json=True)
        with self.assertRaises(FactoryError):
            r.launch("hi", "Bad Args Elem", cwd=self.workdir)

        config.set_value("runner.claude.args", "[]", as_json=True)
        config.set_value("runner.claude.bin", "definitely-missing-claude-binary-xyz")
        with self.assertRaises(FactoryError):
            r.launch("hi", "Missing Bin", cwd=self.workdir)


if __name__ == "__main__":
    unittest.main()
