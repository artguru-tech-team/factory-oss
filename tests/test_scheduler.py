"""Moving a job to trigger.dev and back (against a fake scheduler API and a fake crontab), and the
task's client (scheduler/src/dispatch.ts) against the real dispatch route."""
import json
import os
import shutil
import subprocess
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from factory import config, cron, dispatch, jobs, store
from factory.store import FactoryError

from tests.test_dispatch import KEY, ROOT, Base
from tests.test_jobs import cli_run

CLIENT = ROOT / "scheduler" / "src" / "dispatch.ts"
API_KEY = "tr_test_placeholder"


def serve(test, handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}"


class FakeApi(BaseHTTPRequestHandler):
    """The three schedule calls of the scheduler's management API."""

    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=()):
        raw = json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def serve_one(self):
        api = self.api
        api.calls.append((self.command, self.path))
        if self.headers.get("Authorization") != f"Bearer {API_KEY}":
            return self.reply(401, {})
        if api.status.get(self.command):
            return self.reply(api.status[self.command], {}, [("Location", "/elsewhere")])
        if self.command == "POST":
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            key = body["deduplicationKey"]
            api.schedules[key] = {"id": f"sched_{key}", **body}
            return self.reply(200, {**api.schedules[key], **api.extra})
        if self.command == "GET":
            rows = list(api.schedules.values())
            page = int(self.path.split("page=")[1].split("&")[0])
            return self.reply(200, {"data": rows[page - 1:page], "pagination": {"totalPages": len(rows)}})
        found = [k for k, v in api.schedules.items() if self.path.endswith("/" + v["id"])]
        for k in found:
            del api.schedules[k]
        return self.reply(200 if found else 404, {})

    do_GET = do_POST = do_DELETE = serve_one


class FakeCrontab:
    def __init__(self, text):
        self.text, self.broken = text, False

    def run(self, args, input=None, **kw):
        if args == ["crontab", "-l"]:
            return subprocess.CompletedProcess(args, 0, self.text, "")
        if self.broken:
            return subprocess.CompletedProcess(args, 1, "", "no space left")
        self.text = input
        return subprocess.CompletedProcess(args, 0, "", "")


class MoveTest(Base):
    def setUp(self):
        super().setUp()
        config.set_value("dispatch.moved", "[]", as_json=True)
        self.crontab_now = FakeCrontab("0 1 * * * backup.sh\n" + "".join(
            l for l in self.crontab.read_text().splitlines(True) if not l.startswith("#")))
        self.before = self.crontab_now.text
        self.api = types.SimpleNamespace(schedules={}, calls=[], status={}, extra={})
        self.route = serve(self, dispatch.Handler)
        for patch in (mock.patch.object(dispatch, "TRIGGER_API", serve(self, type("Api", (FakeApi,), {"api": self.api}))),
                      mock.patch.object(cron, "subprocess", types.SimpleNamespace(run=self.crontab_now.run))):
            patch.start()
            self.addCleanup(patch.stop)
        store.write_text("secrets/trigger-secret-key", API_KEY + "\n")
        config.set_value("dispatch.url", self.route)
        config.set_value("dispatch.timezone", "Europe/Paris")

    def installed(self, job):
        return f"# factory-{job}\n" in self.crontab_now.text

    def assert_untouched(self):
        self.assertEqual((jobs.moved(), self.crontab_now.text, self.api.schedules), (set(), self.before, {}))

    def test_move_switches_schedules_and_removes_the_cron_line(self):
        result = dispatch.move("relay")
        self.assertEqual(jobs.moved(), {"relay"})
        self.assertFalse(self.installed("relay"))
        self.assertTrue(self.installed("sweep") and "backup.sh" in self.crontab_now.text)
        self.assertIn(("remove", "factory-relay"), result["crontab"])
        sent = self.api.schedules["factory-job-relay"]
        self.assertEqual({k: sent[k] for k in sent if k != "id"},
                         {"task": "factory-job", "cron": "*/5 * * * *", "timezone": "Europe/Paris", "window": "0m",
                          "externalId": "relay", "deduplicationKey": "factory-job-relay"})
        self.assertIsNone(result["warning"])
        dispatch.move("relay")  # again: the same one schedule
        self.assertEqual((len(self.api.schedules), jobs.moved()), (1, {"relay"}))
        self.assertEqual([j["at"] for j in dispatch.status()["jobs"] if j["job"] == "relay"], ["trigger.dev"])
        self.assertEqual(self.ran(), 0)  # a move runs nothing

    def test_a_delay_the_plan_imposes_is_reported(self):
        self.api.extra = {"appliedSchedulePolicy": {"minimumWindowSeconds": 3600, "reason": "free_schedule"}}
        self.assertIn("60 minutes", dispatch.move("relay")["warning"])

    def test_a_cron_sync_reads_the_switch_only_once_it_holds_the_lock(self):
        jobs.switch("relay", True)
        done = threading.Event()
        with store.lock("cron.lock"):
            threading.Thread(target=lambda: (cron.sync(), done.set()), daemon=True).start()
            self.assertFalse(done.wait(0.3))
            jobs.switch("relay", False)  # a rollback while this sync waits: it must see it
        self.assertTrue(done.wait(10))
        self.assertTrue(self.installed("relay"))

    def test_cron_sync_rewrites_the_schedule_of_a_moved_job_whose_timing_changed(self):
        dispatch.move("relay")
        calls = len(self.api.calls)
        self.assertEqual(cli_run("cron", "sync")[0], 0)
        self.assertEqual((dispatch.refresh(), len(self.api.calls)), ([], calls))  # unchanged: no request
        self.crontab.write_text(self.crontab.read_text().replace("*/5", "*/7"))
        self.assertEqual(cli_run("cron", "sync", "--dry-run")[0], 0)
        self.assertEqual(len(self.api.calls), calls)
        self.api.status["POST"] = 503
        self.assertIn("still has its old timing", cli_run("cron", "sync")[1][-1]["tag"])
        del self.api.status["POST"]
        self.assertEqual(cli_run("cron", "sync")[0], 0)
        self.assertEqual(self.api.schedules["factory-job-relay"]["cron"], "*/7 * * * *")

    def test_a_later_cron_sync_keeps_a_moved_job_out(self):
        dispatch.move("relay")
        cron.sync()
        self.assertFalse(self.installed("relay"))

    def test_back_restores_the_cron_line_and_deletes_only_its_schedule(self):
        dispatch.move("sweep")
        dispatch.move("relay")
        result = dispatch.back("relay")
        self.assertEqual((jobs.moved(), result["schedulesDeleted"], result["warning"]), ({"sweep"}, 1, None))
        self.assertTrue(self.installed("relay"))
        self.assertFalse(self.installed("sweep"))
        self.assertEqual(list(self.api.schedules), ["factory-job-sweep"])

    def test_a_garbled_answer_is_a_plain_refusal(self):
        def garbled(handler):
            handler.wfile.write(b"garbage\r\n\r\n")

        with mock.patch.object(dispatch, "TRIGGER_API", serve(self, type("Bad", (FakeApi,), {"do_POST": garbled}))):
            with self.assertRaisesRegex(FactoryError, "no answer from"):
                dispatch.move("relay")
        self.assertEqual(jobs.moved(), set())

    def test_a_job_switched_back_on_by_hand_gets_its_schedule_again(self):
        dispatch.move("relay")
        dispatch.back("relay")
        jobs.switch("relay", True)  # as `config undo` would
        cli_run("cron", "sync")
        self.assertIn("factory-job-relay", self.api.schedules)

    def test_back_works_while_the_scheduler_is_down(self):
        dispatch.move("relay")
        self.api.status["GET"] = 503
        result = dispatch.back("relay")
        self.assertTrue(self.installed("relay"))
        self.assertEqual((jobs.moved(), result["schedulesDeleted"]), (set(), None))
        self.assertIn("503", result["warning"])

    def test_a_refused_schedule_changes_nothing(self):
        self.api.status["POST"] = 422
        with self.assertRaisesRegex(FactoryError, "422"):
            dispatch.move("relay")
        self.assert_untouched()

    def test_a_failed_crontab_write_changes_nothing(self):
        self.crontab_now.broken = True
        with self.assertRaisesRegex(FactoryError, "no space left"):
            dispatch.move("relay")
        self.assert_untouched()

    def test_move_refuses_a_job_paused_by_hand(self):
        paused = "".join("#" + l if l.endswith("# factory-relay\n") else l
                         for l in self.crontab_now.text.splitlines(True))
        self.crontab_now.text = self.before = paused
        with self.assertRaisesRegex(FactoryError, "paused by hand"):
            dispatch.move("relay")
        self.assert_untouched()

    def test_refresh_waits_for_a_move_or_a_back(self):
        with store.lock("dispatch.lock"):
            other = threading.Thread(target=dispatch.refresh, daemon=True)
            other.start()
            other.join(0.3)
            self.assertTrue(other.is_alive())
        other.join(5)
        self.assertFalse(other.is_alive())

    def test_back_reports_a_schedule_list_it_cannot_read(self):
        dispatch.move("relay")
        with mock.patch.object(dispatch, "_api", return_value={"data": [], "pagination": None}):
            result = dispatch.back("relay")
        self.assertIn("shape", result["warning"])
        self.assertTrue(self.installed("relay"))

    def test_move_refuses_until_everything_is_in_place(self):
        for job in ("watchdog", "support", "nope"):  # stays on cron, switched off in the file, unknown
            with self.assertRaisesRegex(FactoryError, "no live line"):
                dispatch.move(job)
        os.unlink(store.path("secrets", "trigger-secret-key"))
        with self.assertRaisesRegex(FactoryError, "trigger-secret-key"):
            dispatch.move("relay")
        store.write_text("secrets/trigger-secret-key", API_KEY + "\n")
        config.set_value("dispatch.url", "http://example.com")
        with self.assertRaisesRegex(FactoryError, "dispatch.url"):
            dispatch.move("relay")
        config.set_value("dispatch.url", dispatch.TRIGGER_API)  # something that is not the route
        with self.assertRaisesRegex(FactoryError, "not 410"):
            dispatch.move("relay")
        config.set_value("dispatch.url", self.route)
        os.unlink(store.path("secrets", dispatch.SECRET))
        with self.assertRaisesRegex(FactoryError, "route is off"):
            dispatch.move("relay")
        self.assert_untouched()

    def test_a_failed_rollback_leaves_the_job_moved(self):
        dispatch.move("relay")
        self.crontab_now.broken = True
        with self.assertRaisesRegex(FactoryError, "no space left"):
            dispatch.back("relay")
        self.assertEqual((jobs.moved(), list(self.api.schedules)), ({"relay"}, ["factory-job-relay"]))

    def test_a_redirect_is_never_followed_with_the_key(self):
        self.api.status["POST"] = 307
        with self.assertRaisesRegex(FactoryError, "307"):
            dispatch.move("relay")
        self.assertNotIn("/elsewhere", [path for _, path in self.api.calls])

    def test_cli(self):
        code, out, _ = cli_run("dispatch", "move", "relay")
        self.assertEqual((code, out["at"]), (0, "trigger.dev"))
        code, out, _ = cli_run("dispatch", "back", "relay")
        self.assertEqual((code, out["at"]), (0, "cron"))
        code, _, err = cli_run("dispatch", "move", "watchdog")
        self.assertEqual(code, 1)
        self.assertIn("no live line", err)


def node_reads_typescript():
    node = shutil.which("node")
    return bool(node) and subprocess.run([node, "-p", "process.features.typescript"],
                                         capture_output=True, text=True).stdout.strip() in ("strip", "transform")


@unittest.skipUnless(node_reads_typescript(), "needs a node that runs TypeScript (22.18 or newer)")
class ClientTest(Base):
    def setUp(self):
        super().setUp()
        self.route = serve(self, dispatch.Handler)

    def client(self, job, run="run_1", url=None, key=KEY, polls=200):
        script = f"""
import {{ writeFileSync }} from "node:fs";
import {{ runJob, Permanent }} from {json.dumps(CLIENT.as_uri())};
const waits = [];
const wait = async (s) => {{ waits.push(s); writeFileSync({json.dumps(self.gate)}, ""); await new Promise((r) => setTimeout(r, 200)); }};
try {{
  const out = await runJob({{ url: {json.dumps(url or self.route + "/")}, key: {json.dumps(key.decode())},
    job: {json.dumps(job)}, run: {json.dumps(run)}, wait, maxPolls: {polls} }});
  console.log(JSON.stringify({{ ...out, waits }}));
}} catch (e) {{
  console.log(JSON.stringify({{ error: e.message, permanent: e instanceof Permanent, waits }}));
}}
"""
        res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_the_client_signature_is_accepted_and_the_job_runs(self):
        self.assertEqual(self.client("relay"), {"status": "done", "waits": []})
        self.assertEqual(self.ran(), 1)

    def test_a_long_job_is_polled_to_its_end(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            out = self.client("build")
        self.assertEqual((out["status"], out["waits"][:1], self.ran()), ("done", [10], 1))

    def test_a_job_that_failed_is_not_retried(self):
        out = self.client("sweep")
        self.assertEqual((out["permanent"], "exited 3" in out["error"]), (True, True))

    def test_busy_and_unmoved_jobs_are_skipped(self):
        with store.lock("job-relay.lock", wait=False):
            self.assertEqual(self.client("relay")["why"], "already running")
        jobs.switch("relay", False)
        self.assertEqual(self.client("relay", run="run_2")["why"], dispatch.ON_CRON)
        self.assertEqual(self.ran(), 0)

    def test_refusals_are_permanent_and_a_silent_host_is_retried(self):
        self.assertTrue(self.client("relay", key=b"x" * 40)["permanent"])
        self.assertTrue(self.client("nope")["permanent"])
        os.unlink(store.path("secrets", dispatch.SECRET))
        self.assertFalse(self.client("relay")["permanent"])  # 503: the route is off, try again
        self.assertFalse(self.client("relay", url="http://127.0.0.1:9")["permanent"])
        self.assertEqual(self.ran(), 0)

    def test_a_job_that_never_ends_stops_being_polled(self):
        with mock.patch.object(dispatch, "HOLD", 0.1):
            out = self.client("build", polls=0)
        self.assertEqual((out["permanent"], "still running" in out["error"]), (True, True))


class TaskFilesTest(unittest.TestCase):
    def test_the_task_and_the_host_agree(self):
        task = (ROOT / "scheduler" / "src" / "trigger" / "factory-job.ts").read_text()
        self.assertIn(f'id: "{dispatch.TASK}"', task)
        self.assertIn(f'const ON_CRON = "{dispatch.ON_CRON}"', CLIENT.read_text())


if __name__ == "__main__":
    unittest.main()
