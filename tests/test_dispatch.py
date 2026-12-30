import contextlib
import http.client
import io
import json
import os
import re
import shlex
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from factory import config, cron, dispatch, jobs, store, supervisor

ROOT = Path(__file__).resolve().parent.parent
KEY = b"k" * 40
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def line(tmp, job, code, off=False):
    """A crontab line shaped like deploy/crontab.txt's: the real CLI wraps a throwaway Python command."""
    cmd = shlex.join([sys.executable, str(ROOT / "bin" / "factory"), "job", "run", job, "--every", "5", "--",
                      sys.executable, "-c", code])
    return f"{'#off ' if off else ''}*/5 * * * * {cmd} >> {shlex.quote(tmp)}/{job}.log 2>&1 # factory-{job}\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        self.marker = os.path.join(self.tmp, "ran")
        self.gate = os.path.join(self.tmp, "gate")
        mark = f"open({self.marker!r}, 'a').write('x')"
        script = Path(self.tmp, "wait.py")  # a crontab line is one line, so the loop lives in a file
        script.write_text(f"import os, time\n{mark}\nwhile not os.path.exists({self.gate!r}):\n    time.sleep(0.02)\n")
        wait = f"exec(open({str(script)!r}).read())"
        self.crontab = Path(self.tmp, "crontab.txt")
        self.crontab.write_text(line(self.tmp, "relay", mark) + line(self.tmp, "build", wait)
                                + line(self.tmp, "sweep", "raise SystemExit(3)")
                                + line(self.tmp, "support", mark, off=True)
                                + line(self.tmp, "watchdog", mark))
        for patch in (mock.patch.object(cron, "FILE", self.crontab), mock.patch.object(dispatch, "HOLD", 20),
                      mock.patch.dict(dispatch._runs, clear=True),
                      mock.patch.object(sys, "stderr", io.StringIO())):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.release)
        self.set_key(KEY)
        config.set_value("dispatch.moved", '["relay", "build", "sweep", "support"]', as_json=True)
        self.seq = 0

    def release(self):
        """Let a waiting job end before the temp home goes away."""
        Path(self.gate).touch()
        for proc in list(dispatch._runs.values()):
            proc.wait(timeout=30)

    def set_key(self, key):
        store.write_text("secrets/dispatch-signing-key", key.decode() + "\n")

    def request(self, body, key=KEY, at=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        stamp = str(int(time.time() if at is None else at))
        return {"X-Factory-Timestamp": stamp, "X-Factory-Signature": dispatch.sign(key, stamp, raw)}, raw

    def call(self, job, run="r1", poll=False, **kw):
        self.seq += 1  # a nonce, so two requests in the same second never look like a replay
        return dispatch.handle(*self.request({"job": job, "run": run, "poll": poll, "nonce": self.seq}, **kw))

    def ran(self):
        return os.path.getsize(self.marker) if os.path.exists(self.marker) else 0

    def until(self, check):
        end = time.time() + 30
        while not check():
            self.assertLess(time.time(), end, "timed out")
            time.sleep(0.02)


class RouteTest(Base):
    def test_off_without_a_secret_or_with_a_short_one(self):
        headers, body = self.request({"job": "relay", "run": "r1"})
        os.unlink(store.path("secrets", "dispatch-signing-key"))
        self.assertEqual(dispatch.handle(headers, body), (503, {"error": "dispatch is off"}))
        self.set_key(b"short")
        self.assertEqual(self.call("relay", key=b"short")[0], 503)
        self.assertEqual(self.ran(), 0)

    def test_a_signed_request_runs_the_job_through_job_run(self):
        self.assertEqual(self.call("relay"), (200, {"job": "relay", "done": True, "exit": 0}))
        rec = jobs.load()["relay"]
        self.assertEqual((rec["runs"], rec["exit"], rec["every"], self.ran()), (1, 0, 5, 1))

    def test_a_failed_job_reports_its_exit_code(self):
        self.assertEqual(self.call("sweep")[1]["exit"], 3)
        self.assertEqual(jobs.load()["sweep"]["fails"], 1)

    def test_bad_signature(self):
        headers, body = self.request({"job": "relay", "run": "r1"})
        good = headers["X-Factory-Signature"]
        for bad_headers, bad_body in (
                self.request({"job": "relay", "run": "r1"}, key=b"x" * 40),
                (headers, body.replace(b"relay", b"sweep")),
                ({**headers, "X-Factory-Signature": good.upper()}, body),
                ({**headers, "X-Factory-Signature": "v1=é"}, body),
                ({**headers, "X-Factory-Timestamp": str(int(headers["X-Factory-Timestamp"]) + 1)}, body),
                ({"X-Factory-Signature": good}, body),
                ({"X-Factory-Timestamp": headers["X-Factory-Timestamp"]}, body),
                ({}, body)):
            self.assertEqual(dispatch.handle(bad_headers, bad_body), (401, {"error": "unauthorized"}))
        self.assertEqual((jobs.load(), self.ran()), ({}, 0))
        self.assertEqual(store.read(dispatch.SEEN_REL, {}), {})  # an unsigned request writes nothing

    def test_old_and_future_timestamps(self):
        for at in (time.time() - dispatch.SKEW - 5, time.time() + dispatch.SKEW + 5, 10 ** 15):
            self.assertEqual(self.call("relay", at=at)[0], 401)
        headers, body = self.request({"job": "relay", "run": "r1"})
        for stamp in ("-1", " 1", "1.5", "nan", "١٢"):
            self.assertEqual(dispatch.handle({**headers, "X-Factory-Timestamp": stamp}, body)[0], 401)
        self.assertEqual(self.ran(), 0)

    def test_replay_is_refused_even_after_a_restart(self):
        headers, body = self.request({"job": "relay", "run": "r1"})
        self.assertEqual(dispatch.handle(headers, body)[0], 200)
        self.assertEqual(dispatch.handle(headers, body)[0], 409)
        dispatch._runs.clear()  # what a restart forgets: the signature is on disk
        self.assertEqual(dispatch.handle(headers, body)[0], 409)
        self.assertEqual(self.ran(), 1)

    def test_old_signatures_are_dropped(self):
        store.write(dispatch.SEEN_REL, {"old": time.time() - 1})
        self.call("relay")
        self.assertNotIn("old", store.read(dispatch.SEEN_REL, {}))

    def test_only_allowlisted_live_jobs(self):
        for job in ("nope", "watchdog", "support", "relay; id", "../relay", ""):
            self.assertEqual(self.call(job)[0], 404, job)
        self.assertEqual(self.ran(), 0)

    def test_a_command_in_the_request_is_ignored(self):
        other = os.path.join(self.tmp, "owned")
        body = {"job": "relay", "run": "r1", "command": f"touch {other}", "cmd": ["touch", other]}
        self.assertEqual(dispatch.handle(*self.request(body))[0], 200)
        self.assertEqual((os.path.exists(other), self.ran()), (False, 1))

    def test_bad_body(self):
        for body in (b"nope", b"[]", b"1", b'"relay"', b"{}", b"\xff", {"job": "relay"}, {"job": 1, "run": "r1"},
                     {"job": "relay", "run": "a b"}, {"job": "relay", "run": "r" * 65},
                     {"job": "relay", "run": "r1", "poll": "yes"}):
            self.assertEqual(dispatch.handle(*self.request(body))[0], 400, body)
        self.assertEqual(self.ran(), 0)

    def test_a_job_still_on_cron_is_not_started(self):
        jobs.switch("relay", False)
        self.assertEqual(self.call("relay"), (403, {"error": dispatch.ON_CRON}))
        config.set_value("dispatch.moved", "relay")  # not a list: refuse loudly, never guess
        with self.assertRaises(store.FactoryError):
            self.call("relay", run="r2")
        self.assertEqual(self.ran(), 0)

    def test_a_run_started_before_a_rollback_can_still_be_read(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            self.assertEqual(self.call("build")[0], 202)
        jobs.switch("build", False)
        self.assertEqual(self.call("build", poll=True)[0], 202)
        self.assertEqual(self.call("build", run="r2")[0], 403)

    def test_a_running_job_is_never_started_twice(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            self.assertEqual(self.call("build", run="one"), (202, {"job": "build", "done": False}))
            self.until(lambda: self.ran() == 1)
            self.assertEqual(self.call("build", run="one")[0], 202)  # a retried request attaches
            self.assertEqual(self.call("build", run="one", poll=True)[0], 202)
        self.assertEqual(self.call("build", run="two"), (423, {"error": "already running"}))
        self.assertEqual(jobs.run("build", [sys.executable, "-c", "pass"], every=5), jobs.BUSY)  # the cron side
        Path(self.gate).touch()
        dispatch._runs[("build", "one")].wait(timeout=30)
        self.assertEqual(self.call("build", run="one", poll=True)[1], {"job": "build", "done": True, "exit": 0})
        self.assertEqual((self.ran(), jobs.load()["build"]["runs"]), (1, 1))
        self.assertEqual(self.call("build", run="two")[0], 200)  # the refused run id may try again
        self.assertEqual(self.ran(), 2)

    def test_cron_holding_the_lock_refuses_a_dispatch(self):
        with store.lock("job-relay.lock", wait=False):
            self.assertEqual(self.call("relay")[0], 423)
        self.assertEqual((self.ran(), jobs.load()), (0, {}))
        self.assertEqual(self.call("relay")[0], 200)  # nothing ran, so the same run id may start

    def test_a_hung_dispatched_job_still_counts_as_failing(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            self.assertEqual(self.call("build", run="one")[0], 202)
        self.until(lambda: self.ran() == 1)
        recs = jobs.load()
        recs["build"]["started"] = "2020-01-01T00:00:00Z"
        store.write(jobs.REL, recs)
        for run in ("two", "three", "four"):
            self.assertEqual(self.call("build", run=run)[0], 423)
        self.assertEqual(jobs.load()["build"]["fails"], jobs.FAILS_MAX)

    def test_poll_for_an_unknown_run_starts_nothing(self):
        self.assertEqual(self.call("relay", poll=True), (410, {"error": "unknown run"}))
        self.assertEqual(self.ran(), 0)

    def test_a_run_id_never_starts_twice_even_after_a_restart(self):
        self.assertEqual(self.call("relay")[0], 200)
        dispatch._runs.clear()  # what a restart forgets: the started run ids are on disk
        self.assertEqual(self.call("relay"), (410, {"error": "unknown run"}))
        self.assertEqual(self.ran(), 1)
        self.assertEqual(self.call("relay", run="r2")[0], 200)

    def test_one_process_per_job_without_spawning_a_second(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            self.assertEqual(self.call("build", run="one")[0], 202)
        with mock.patch.object(dispatch, "_spawn", side_effect=AssertionError("spawned")):
            for run in ("two", "three"):
                self.assertEqual(self.call("build", run=run), (423, {"error": "already running"}))
        self.assertEqual(len(dispatch._runs), 1)

    def test_a_job_that_exits_75_itself_is_a_failure_not_a_skip(self):
        self.crontab.write_text(line(self.tmp, "sweep", "raise SystemExit(75)"))
        self.assertEqual(self.call("sweep"), (200, {"job": "sweep", "done": True, "exit": 1}))
        self.assertEqual(jobs.load()["sweep"]["fails"], 1)

    def test_old_run_ids_are_forgotten_but_running_ones_are_kept(self):
        with mock.patch.object(dispatch, "KEEP_RUNS", 1):
            with mock.patch.object(dispatch, "HOLD", 0.1):
                self.call("build", run="slow")
            for run in ("a", "b", "c"):
                self.call("relay", run=run)
        self.assertIn(("build", "slow"), dispatch._runs)
        self.assertNotIn(("relay", "a"), dispatch._runs)


class HttpTest(Base):
    def setUp(self):
        super().setUp()
        self.server = server = dispatch.Server(("127.0.0.1", 0), dispatch.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def http(self, method, path, body=b"", headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        with contextlib.closing(con):
            con.request(method, path, body=body, headers=headers or {})
            res = con.getresponse()
            return res.status, res.read()

    def test_one_route_over_http(self):
        headers, body = self.request({"job": "relay", "run": "r1"})
        self.assertEqual(self.http("POST", "/dispatch", body, headers)[0], 200)
        self.assertEqual(self.http("POST", "/dispatch", body, headers)[0], 409)
        self.assertEqual(self.http("POST", "/api/answers", body, headers)[0], 404)
        self.assertEqual(self.http("POST", "/dispatch?x=1", body, headers)[0], 404)
        self.assertEqual(self.http("POST", "/dispatch", b"x" * (dispatch.MAX_BODY + 1), headers)[0], 413)
        self.assertEqual(self.http("POST", "/dispatch", b"", headers)[0], 413)
        self.assertEqual(self.http("GET", "/dispatch")[0], 501)
        self.assertEqual(self.ran(), 1)

    def test_a_trickling_connection_is_cut_at_the_deadline(self):
        with mock.patch.object(dispatch, "DEADLINE", 0.5), socket.create_connection(("127.0.0.1", self.port), 5) as s:
            s.sendall(b"POST /dispatch HTTP/1.1\r\nContent-Length: 1000\r\n\r\n")
            started = time.time()
            with contextlib.suppress(OSError):
                for _ in range(40):
                    s.sendall(b"x")
                    time.sleep(0.2)
            self.assertLess(time.time() - started, 5)

    def test_connections_past_the_cap_are_closed_unread(self):
        taken = 0
        while self.server.slots.acquire(blocking=False):
            taken += 1
        self.assertEqual(taken, dispatch.MAX_CONNECTIONS)
        headers, body = self.request({"job": "relay", "run": "r1"})
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.http("POST", "/dispatch", body, headers)
        self.server.slots.release()
        self.assertEqual(self.http("POST", "/dispatch", body, headers)[0], 200)
        for _ in range(taken - 1):
            self.server.slots.release()

    def test_an_unexpected_error_says_only_internal_error(self):
        store.write_text(dispatch.SEEN_REL, "not json")
        headers, body = self.request({"job": "relay", "run": "r1"})
        self.assertEqual(self.http("POST", "/dispatch", body, headers), (500, b'{"error": "internal error"}'))
        self.assertEqual(self.ran(), 0)  # an unreadable replay record refuses, never runs


class LockTest(Base):
    def test_a_hung_run_past_its_window_counts_as_failures(self):
        jobs.record("relay", every=5, now=NOW)
        with store.lock("job-relay.lock", wait=False):
            self.assertEqual(jobs.run("relay", ["true"], every=5, now=NOW + timedelta(minutes=9)), jobs.BUSY)
            self.assertEqual(jobs.load()["relay"]["fails"], 0)  # inside the window: an ordinary overlap
            for minutes in (15, 20, 25):
                jobs.run("relay", ["true"], every=5, now=NOW + timedelta(minutes=minutes))
        found = supervisor.check_job_runs({"now": NOW + timedelta(minutes=25), "job_runs": jobs.load()})
        self.assertIn("jobrun:relay:failing", [f["signature"] for f in found])
        jobs.run("relay", ["true"], every=5)
        self.assertEqual(jobs.load()["relay"]["fails"], 0)

    def test_watchdogs_take_no_lock(self):
        with store.lock("job-watchdog.lock", wait=False):
            self.assertEqual(jobs.run("watchdog", ["true"], every=5), 0)

    def test_a_background_child_does_not_keep_the_lock(self):
        spawn = ["/bin/sh", "-c", "sleep 5 >/dev/null 2>&1 &"]
        self.assertEqual(jobs.run("relay", spawn, every=5), 0)
        self.assertEqual(jobs.run("relay", ["true"], every=5), 0)


class RealCrontabTest(unittest.TestCase):
    TEXT = (ROOT / "deploy" / "crontab.txt").read_text()

    def test_every_job_in_the_file_is_movable_or_stays_on_cron(self):
        named = set(re.findall(r" job run ([a-z0-9-]+) ", self.TEXT))
        stays = {j for j in named if j.endswith(("watchdog", "-boot")) or j == "self-update"}
        self.assertEqual(named - stays, set(jobs.MOVABLE))

    def test_each_dispatchable_command_is_the_wrapped_cron_command(self):
        rows = [r for r in cron.job_lines(self.TEXT) if r[0] in jobs.MOVABLE]
        self.assertEqual(len(rows), 31)
        for job, _, command in rows:
            self.assertTrue(command.startswith(f"/usr/bin/python3 $HOME/factory-live/bin/factory job run {job} "))
            self.assertNotIn("%", command)  # cron reads % as a line break; sh would not


if __name__ == "__main__":
    unittest.main()
