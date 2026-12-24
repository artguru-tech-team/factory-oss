import json
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

from factory import config, runner
from factory.store import FactoryError


FAKE_OPENCODE = f"""#!{sys.executable}
import json
import os
import sys
import time

argv = sys.argv[1:]
log = os.environ.get("FAKE_OPENCODE_ARGV_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\\n")

prompt = ""
if "-f" in argv:
    path = argv[argv.index("-f") + 1]
    try:
        with open(path, encoding="utf-8") as f:
            prompt = f.read()
    except OSError:
        pass

sid = os.environ.get("FAKE_OPENCODE_SID", "ses-open-1")

if "HANG" in prompt:
    time.sleep(30)
    sys.exit(0)

if "LIMIT_ERR" in prompt:
    sys.stderr.write("Error: usage limit reached for provider/model\\n")
    sys.stderr.flush()
    sys.exit(1)

if "LONG_LIMIT" in prompt:
    sys.stderr.write("quota " + "x" * 400 + "\\n")
    sys.stderr.flush()
    sys.exit(1)

if "LIMIT_OUT" in prompt:
    print(json.dumps({{"type": "error", "sessionID": sid, "message": "no capacity available"}}), flush=True)
    sys.exit(1)

if "EXIT:" in prompt:
    code = int(prompt.split("EXIT:", 1)[1].split()[0])
    sys.exit(code)

if "QUOTE_FAIL" in prompt:
    print(json.dumps({{"type": "tool_use", "sessionID": sid, "part": {{"text": "def route(): # quota 429"}}}}), flush=True)
    sys.exit(1)

if "NO_TEXT" in prompt:
    sys.exit(0)

reply = f"Done: {{prompt.strip()}}"
print(json.dumps({{"type": "step_start", "sessionID": sid}}), flush=True)
print(json.dumps({{"type": "text", "sessionID": sid, "part": {{"type": "text", "text": reply}}}}), flush=True)
print(json.dumps({{"type": "step_finish", "sessionID": sid}}), flush=True)
"""

FAKE_CLAUDE = f"""#!{sys.executable}
import json
import sys
import time

prompt = sys.stdin.read()
if "HANG" in prompt:
    time.sleep(30)
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "sess-claude-wd"}}), flush=True)
reply = f"Done: {{prompt.strip()}}"
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": reply}}], "stop_reason": "end_turn"}}}}), flush=True)
print(json.dumps({{"type": "result", "is_error": False, "result": reply}}), flush=True)
"""


class OpenCodeRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "factory-home")
        self.workdir = os.path.join(self.tmp.name, "workdir")
        os.makedirs(self.home, exist_ok=True)
        os.makedirs(self.workdir, exist_ok=True)
        self.argv_log = os.path.join(self.tmp.name, "argv.jsonl")
        self.fake_bin = self._write_script("fake-opencode", FAKE_OPENCODE)
        self.fake_claude = self._write_script("fake-claude", FAKE_CLAUDE)
        env = mock.patch.dict(os.environ, {
            "FACTORY_HOME": self.home,
            "FAKE_OPENCODE_ARGV_LOG": self.argv_log,
        })
        env.start()
        self.addCleanup(env.stop)
        config.set_value("runner.backend", "opencode")
        config.set_value("runner.opencode.bin", self.fake_bin)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_script(self, name, body):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def _poll_until_settled(self, run_id, timeout=6.0):
        r = runner.get()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = r.status(run_id)
            if st != "running":
                return st
            time.sleep(0.05)
        self.fail(f"run {run_id} still running after {timeout}s")

    def _meta(self, run_id):
        with open(os.path.join(self.home, "runs", run_id, "meta.json"), encoding="utf-8") as f:
            return json.load(f)

    def _args_calls(self):
        if not os.path.exists(self.argv_log):
            return []
        with open(self.argv_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_get_returns_opencode_runner(self):
        r = runner.get()
        self.assertIsInstance(r, runner.OpenCodeRunner)
        self.assertEqual(r.name, "opencode")
        self.assertFalse(r.answerable)
        self.assertIs(runner.BACKENDS["opencode"], runner.OpenCodeRunner)

    def test_launch_writes_run_dir_meta_and_argv_then_done(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.opencode.variant", "high")
        r = runner.get()
        run_id = r.launch("hello world", "My OpenCode Task!", cwd=self.workdir)
        self.assertRegex(run_id, r"^o-\d{14}-[a-z0-9-]+$")

        run_dir = os.path.join(self.home, "runs", run_id)
        self.assertTrue(os.path.isdir(run_dir))
        for name in ("brief.txt", "in.txt"):
            with open(os.path.join(run_dir, name), encoding="utf-8") as f:
                self.assertEqual(f.read(), "hello world")
        meta = self._meta(run_id)
        self.assertEqual(meta["model"], "opencode-go/glm-5.3")
        self.assertEqual(meta["variant"], "high")
        self.assertEqual(meta["cwd"], os.path.abspath(self.workdir))
        self.assertEqual(meta["turns"], 1)
        self.assertIsInstance(meta["pid"], int)

        self.assertEqual(self._poll_until_settled(run_id), "done")
        argv = self._args_calls()[0]
        self.assertEqual(argv[:5], ["run", "--format", "json", "-m", "opencode-go/glm-5.3"])
        self.assertEqual(argv[5:7], ["--variant", "high"])
        i = argv.index("--dir")
        self.assertEqual(argv[i + 1], os.path.abspath(self.workdir))
        j = argv.index("-f")
        self.assertEqual(argv[j + 1], os.path.join(run_dir, "in.txt"))
        self.assertEqual(argv[-1], "Do the task in the attached file.")

    def test_done_on_exit_zero_with_text_and_failed_on_nonzero_or_no_text(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        r = runner.get()
        self.assertEqual(self._poll_until_settled(r.launch("ok", "OK", cwd=self.workdir)), "done")
        self.assertEqual(self._poll_until_settled(r.launch("EXIT:3", "Exit", cwd=self.workdir)), "failed")
        self.assertEqual(self._poll_until_settled(r.launch("NO_TEXT", "No text", cwd=self.workdir)), "failed")

    def test_idle_watchdog_kills_silent_run(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.idle_seconds", 1)
        r = runner.get()
        run_id = r.launch("HANG", "Idle Hang", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id, timeout=6.0), "failed")
        run_dir = os.path.join(self.home, "runs", run_id)
        with open(os.path.join(run_dir, "exit"), encoding="utf-8") as f:
            self.assertEqual(int(f.read().strip()), 124)
        meta = self._meta(run_id)
        self.assertEqual(meta["killed"], "idle")
        self.assertEqual(meta["exit_code"], 124)

    def test_default_idle_follows_bg_wait_ceiling(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "2700000"}):
            self.assertEqual(runner._default_idle_seconds(), 3300)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "3600000"}):
            self.assertEqual(runner._default_idle_seconds(), 4200)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "junk"}):
            self.assertEqual(runner._default_idle_seconds(), 3300)
        env = dict(os.environ)
        env.pop("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(runner._default_idle_seconds(), 3300)

    def test_timeout_watchdog_kills_long_run(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.idle_seconds", 999)
        config.set_value("runner.max_minutes", 0.02)
        r = runner.get()
        run_id = r.launch("HANG", "Timeout Hang", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id, timeout=6.0), "failed")
        run_dir = os.path.join(self.home, "runs", run_id)
        with open(os.path.join(run_dir, "exit"), encoding="utf-8") as f:
            self.assertEqual(int(f.read().strip()), 124)
        self.assertEqual(self._meta(run_id)["killed"], "timeout")

    def test_limit_detection_records_meta_cuts_200_and_marks_quota(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.opencode.account", "acct-1")
        config.set_value("runner.opencode.family", "gemini")
        r = runner.get()
        with mock.patch("factory.quota.set_mark") as m_mark:
            run_id = r.launch("LIMIT_ERR", "Limit", cwd=self.workdir)
            self.assertEqual(self._poll_until_settled(run_id), "failed")
            meta = self._meta(run_id)
            self.assertEqual(meta["limit"], "Error: usage limit reached for provider/model")
            self.assertTrue(meta.get("limit_marked"))
            m_mark.assert_called_once_with(
                "acct-1", "gemini", out=True, source="run",
                error="Error: usage limit reached for provider/model",
            )
            # A second poll of a failed run does not mark again.
            self.assertEqual(r.status(run_id), "failed")
            m_mark.assert_called_once()

        with mock.patch("factory.quota.set_mark") as m_mark:
            run_id2 = r.launch("LONG_LIMIT", "Long Limit", cwd=self.workdir)
            self.assertEqual(self._poll_until_settled(run_id2), "failed")
            meta2 = self._meta(run_id2)
            self.assertTrue(meta2["limit"].startswith("quota "))
            self.assertEqual(len(meta2["limit"]), 200)
            m_mark.assert_called_once()

    def test_limit_in_out_jsonl_and_scan_without_mark_config(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        r = runner.get()
        with mock.patch("factory.quota.set_mark") as m_mark:
            run_id = r.launch("LIMIT_OUT", "Limit Out", cwd=self.workdir)
            self.assertEqual(self._poll_until_settled(run_id), "failed")
            self.assertIn("no capacity available", self._meta(run_id)["limit"])
            m_mark.assert_not_called()

    def test_limit_words_in_tool_output_are_ignored(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.opencode.account", "acct-1")
        config.set_value("runner.opencode.family", "gemini")
        r = runner.get()
        with mock.patch("factory.quota.set_mark") as m_mark:
            run_id = r.launch("QUOTE_FAIL", "Quote Fail", cwd=self.workdir)
            self.assertEqual(self._poll_until_settled(run_id), "failed")
            self.assertNotIn("limit", self._meta(run_id))
            m_mark.assert_not_called()

    def test_quota_mark_error_never_crashes_status(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.set_value("runner.opencode.account", "acct-1")
        config.set_value("runner.opencode.family", "gemini")
        r = runner.get()
        with mock.patch("factory.quota.set_mark", side_effect=FactoryError("account gone")):
            run_id = r.launch("LIMIT_ERR", "Mark Error", cwd=self.workdir)
            self.assertEqual(self._poll_until_settled(run_id), "failed")
            self.assertIn("usage limit", self._meta(run_id)["limit"])

    def test_missing_model_config_raises(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        config.update("runner.opencode.model", lambda _cur: None)
        r = runner.get()
        with self.assertRaises(FactoryError) as ctx:
            r.launch("hi", "No Model", cwd=self.workdir)
        self.assertIn("runner.opencode.model", str(ctx.exception))

    def test_send_resumes_session_and_requires_session_id(self):
        config.set_value("runner.opencode.model", "opencode-go/glm-5.3")
        r = runner.get()
        run_id = r.launch("first", "Resume", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id), "done")
        entry = r.send(run_id, "second", kind="autopilot", label="L")
        self.assertEqual(entry["id"], f"{run_id}-t2")
        self.assertEqual(entry["text"], "second")
        self.assertEqual(entry["label"], "L")
        self.assertEqual(self._poll_until_settled(run_id), "done")
        calls = self._args_calls()
        self.assertEqual(len(calls), 2)
        self.assertNotIn("--session", calls[0])
        i = calls[1].index("--session")
        self.assertEqual(calls[1][i + 1], "ses-open-1")
        meta = self._meta(run_id)
        self.assertEqual(meta["turns"], 2)
        self.assertEqual(meta["model"], "opencode-go/glm-5.3")

        no_sid = "o-20261101120000-no-sid"
        run_dir = os.path.join(self.home, "runs", no_sid)
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"title": "No Sid", "cwd": self.workdir, "pid": 999999, "turns": 1,
                       "model": "opencode-go/glm-5.3"}, f)
        with open(os.path.join(run_dir, "out.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "text", "part": {"type": "text", "text": "last turn"}}) + "\n")
        with open(os.path.join(run_dir, "exit"), "w", encoding="utf-8") as f:
            f.write("0\n")
        with self.assertRaises(FactoryError) as ctx:
            r.send(no_sid, "hello")
        self.assertIn("session_id", str(ctx.exception))

    def test_claude_watchdog_kills_silent_run(self):
        config.set_value("runner.backend", "claude")
        config.set_value("runner.claude.bin", self.fake_claude)
        config.set_value("runner.idle_seconds", 1)
        r = runner.get()
        self.assertIsInstance(r, runner.ClaudeRunner)
        run_id = r.launch("HANG", "Claude Hang", cwd=self.workdir)
        self.assertEqual(self._poll_until_settled(run_id, timeout=6.0), "failed")
        run_dir = os.path.join(self.home, "runs", run_id)
        with open(os.path.join(run_dir, "exit"), encoding="utf-8") as f:
            self.assertEqual(int(f.read().strip()), 124)
        meta = self._meta(run_id)
        self.assertEqual(meta["killed"], "idle")
        self.assertEqual(meta["exit_code"], 124)


if __name__ == "__main__":
    unittest.main()
