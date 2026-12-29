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


# Mimics `codex exec --json` (events seen with codex-cli 0.180.0): prompt on stdin, JSONL on stdout.
FAKE_CODEX = f"""#!{sys.executable}
import json
import os
import sys
import time

argv = sys.argv[1:]
with open(os.environ["FAKE_CODEX_ARGV_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\\n")
prompt = sys.stdin.read()
tid = "th-1"

def ev(obj):
    print(json.dumps(obj), flush=True)

if "resume" not in argv:
    ev({{"type": "thread.started", "thread_id": tid}})
ev({{"type": "turn.started"}})
if "HANG" in prompt:
    time.sleep(30)
    sys.exit(0)
if "LIMIT" in prompt:
    ev({{"type": "error", "message": "You've hit your usage limit. Try again later."}})
    ev({{"type": "turn.failed", "error": {{"message": "You've hit your usage limit."}}}})
    sys.exit(1)
if "QUOTE" in prompt:
    ev({{"type": "item.completed", "item": {{"type": "command_execution", "aggregated_output": "429 quota"}}}})
    sys.exit(1)
if "NO_END" in prompt:
    ev({{"type": "item.completed", "item": {{"type": "agent_message", "text": "half"}}}})
    sys.exit(0)
ev({{"type": "item.completed", "item": {{"type": "agent_message", "text": "working", "phase": "commentary"}}}})
ev({{"type": "item.completed", "item": {{"type": "agent_message", "text": "Done: " + prompt.strip(), "phase": "final_answer"}}}})
ev({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 2}}}})
"""

FAKE_CLAUDE = f"""#!{sys.executable}
import json
import sys

prompt = sys.stdin.read()
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "sess-claude"}}), flush=True)
reply = "Claude done: " + prompt.strip()
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": reply}}], "stop_reason": "end_turn"}}}}), flush=True)
print(json.dumps({{"type": "result", "is_error": False, "result": reply}}), flush=True)
"""


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "factory-home")
        self.workdir = os.path.join(self.tmp.name, "workdir")
        os.makedirs(self.home)
        os.makedirs(self.workdir)
        self.argv_log = os.path.join(self.tmp.name, "argv.jsonl")
        self.fake_codex = self._script("fake-codex", FAKE_CODEX)
        self.fake_claude = self._script("fake-claude", FAKE_CLAUDE)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.home, "FAKE_CODEX_ARGV_LOG": self.argv_log})
        env.start()
        self.addCleanup(env.stop)
        config.set_value("runner.codex.bin", self.fake_codex)
        config.set_value("runner.claude.bin", self.fake_claude)

    def _script(self, name, body):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def settle(self, run_id, timeout=6.0):
        r = runner.get()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = r.status(run_id)
            if st != "running":
                return st
            time.sleep(0.05)
        self.fail(f"run {run_id} still running after {timeout}s")

    def meta(self, run_id):
        with open(os.path.join(self.home, "runs", run_id, "meta.json"), encoding="utf-8") as f:
            return json.load(f)

    def calls(self):
        if not os.path.exists(self.argv_log):
            return []
        with open(self.argv_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]


class CodexRunnerTest(_Base):
    def setUp(self):
        super().setUp()
        config.set_value("runner.backend", "codex")

    def test_get_returns_codex_runner(self):
        r = runner.get()
        self.assertIsInstance(r, runner.CodexRunner)
        self.assertFalse(r.answerable)

    def test_launch_runs_codex_exec_json_with_prompt_on_stdin_then_done(self):
        config.set_value("runner.codex.model", "gpt-6.2-sol")
        config.set_value("runner.codex.effort", "medium")
        r = runner.get()
        run_id = r.launch("hello world", "My Codex Task!", cwd=self.workdir)
        self.assertRegex(run_id, r"^x-\d{14}-[a-z0-9-]+$")
        self.assertEqual(self.settle(run_id), "done")
        argv = self.calls()[0]
        self.assertEqual(argv[:4], ["exec", "--json", "--skip-git-repo-check", "--sandbox"])
        self.assertIn("sandbox_workspace_write.network_access=true", argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")
        self.assertEqual(argv[argv.index("--effort") + 1], "medium")
        self.assertEqual(argv[-1], "-")
        meta = self.meta(run_id)
        self.assertEqual((meta["model"], meta["effort"], meta["turns"]), ("gpt-6.2-sol", "medium", 1))
        self.assertEqual(runner.read_codex_transcript(
            os.path.join(self.home, "runs", run_id, "out.jsonl"))["assistant_text"], "Done: hello world")

    def test_failed_without_turn_completed_or_on_nonzero_exit(self):
        r = runner.get()
        self.assertEqual(self.settle(r.launch("NO_END", "No end", cwd=self.workdir)), "failed")
        self.assertEqual(self.settle(r.launch("QUOTE", "Quote", cwd=self.workdir)), "failed")

    def test_tool_output_quoting_quota_is_not_a_limit(self):
        r = runner.get()
        run_id = r.launch("QUOTE", "Quote", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "failed")
        self.assertNotIn("limit", self.meta(run_id))

    def test_usage_limit_is_recorded(self):
        r = runner.get()
        run_id = r.launch("LIMIT", "Limit", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "failed")
        self.assertIn("usage limit", self.meta(run_id)["limit"])

    def test_idle_watchdog_kills_silent_run(self):
        config.set_value("runner.idle_seconds", 1)
        r = runner.get()
        run_id = r.launch("HANG", "Hang", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "failed")
        self.assertEqual(self.meta(run_id)["killed"], "idle")

    def test_send_resumes_the_thread_with_the_sandbox_as_config(self):
        r = runner.get()
        run_id = r.launch("first", "Resume", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "done")
        entry = r.send(run_id, "second")
        self.assertEqual(entry["id"], f"{run_id}-t2")
        self.assertEqual(self.settle(run_id), "done")
        argv = self.calls()[1]
        self.assertEqual(argv[:3], ["exec", "resume", "--json"])
        self.assertNotIn("--sandbox", argv)
        self.assertIn('sandbox_mode="workspace-write"', argv)
        self.assertEqual(argv[-2:], ["th-1", "-"])
        self.assertEqual(self.meta(run_id)["turns"], 2)

    def test_bad_config_is_refused(self):
        config.set_value("runner.codex.bin", os.path.join(self.tmp.name, "missing"))
        with self.assertRaises(FactoryError):
            runner.get().launch("x", "x", cwd=self.workdir)
        config.set_value("runner.codex.bin", self.fake_codex)
        config.set_value("runner.codex.args", "--sandbox")
        with self.assertRaises(FactoryError):
            runner.get().launch("x", "x", cwd=self.workdir)


class ChainRunnerTest(_Base):
    def setUp(self):
        super().setUp()
        config.set_value("runner.backend", "chain")
        config.set_value("runner.chain", ["codex", "claude"])

    def test_first_backend_runs_when_it_works(self):
        run_id = runner.get().launch("task", "Chain ok", cwd=self.workdir)
        self.assertRegex(run_id, r"^k-")
        self.assertEqual(self.settle(run_id), "done")
        self.assertEqual(self.meta(run_id)["backend"], "codex")

    def test_quota_limit_hands_the_same_brief_to_the_next_backend_at_once(self):
        run_id = runner.get().launch("LIMIT then go", "Chain limit", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "done")
        meta = self.meta(run_id)
        self.assertEqual(meta["backend"], "claude")
        self.assertEqual(meta["handoffs"][0]["from"], "codex")
        self.assertIn("usage limit", meta["handoffs"][0]["limit"])
        inner = self.meta(meta["inner"])
        self.assertEqual(inner["cwd"], os.path.abspath(self.workdir))
        # the next engine is told to carry on from the partial work, then gets the whole original brief
        with open(os.path.join(self.home, "runs", meta["inner"], "brief.txt"), encoding="utf-8") as f:
            relaunched = f.read()
        self.assertTrue(relaunched.startswith(runner.HANDOFF_NOTE))
        self.assertEqual(relaunched[len(runner.HANDOFF_NOTE):], "LIMIT then go")
        for words in ("git status", "carry on", "Do not start over"):
            self.assertIn(words, relaunched)
        # the chain's own brief stays the original one (a second handoff does not stack the note twice)
        with open(os.path.join(self.home, "runs", run_id, "brief.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "LIMIT then go")
        # codex is set aside: the next feature starts on claude without trying codex again
        before = len(self.calls())
        run2 = runner.get().launch("task", "Chain next", cwd=self.workdir)
        self.assertEqual(self.settle(run2), "done")
        self.assertEqual(self.meta(run2)["backend"], "claude")
        self.assertEqual(len(self.calls()), before)

    def test_failure_that_is_not_a_quota_stays_a_failure(self):
        run_id = runner.get().launch("NO_END", "Chain fail", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "failed")
        self.assertEqual(self.meta(run_id)["backend"], "codex")

    def test_missing_binary_falls_through_to_the_next_backend(self):
        config.set_value("runner.codex.bin", os.path.join(self.tmp.name, "missing"))
        run_id = runner.get().launch("task", "Chain missing", cwd=self.workdir)
        self.assertEqual(self.meta(run_id)["backend"], "claude")
        self.assertEqual(self.settle(run_id), "done")

    def test_every_backend_out_is_an_error(self):
        config.set_value("runner.chain", ["codex"])
        run_id = runner.get().launch("LIMIT", "Only codex", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "failed")
        with self.assertRaises(FactoryError):
            runner.get().launch("task", "Still out", cwd=self.workdir)

    def test_send_goes_to_the_live_backend(self):
        r = runner.get()
        run_id = r.launch("first", "Chain send", cwd=self.workdir)
        self.assertEqual(self.settle(run_id), "done")
        entry = r.send(run_id, "second")
        self.assertEqual(entry["thread"], run_id)
        self.assertEqual(self.settle(run_id), "done")

    def test_runs_started_before_the_switch_to_chain_keep_their_backend(self):
        config.set_value("runner.backend", "claude")
        claude_run = runner.get().launch("before", "Before switch", cwd=self.workdir)
        config.set_value("runner.backend", "chain")
        self.assertEqual(self.settle(claude_run), "done")
        entry = runner.get().send(claude_run, "follow-up")
        self.assertEqual(entry["thread"], claude_run)
        self.assertEqual(self.settle(claude_run), "done")

    def test_bad_chain_is_refused(self):
        config.set_value("runner.chain", ["codex", "nope"])
        with self.assertRaises(FactoryError):
            runner.get().launch("x", "x", cwd=self.workdir)


if __name__ == "__main__":
    unittest.main()
