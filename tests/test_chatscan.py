import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone

from factory import chatscan, cli, config, store, t3

NOW = datetime(2026, 10, 27, 14, 0, tzinfo=timezone.utc)


class _Clock(datetime):
    """The fixtures are dated: pin the scan's clock so they never age past MAX_AGE."""
    @classmethod
    def now(cls, tz=None):
        return NOW
WS = "/w/acme-monorepo"


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run_cli("--json", *argv)
    obj = json.loads(out) if code == 0 and out.strip() else None
    return code, obj, err


class ChatscanBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        clock = mock.patch.object(chatscan, "datetime", _Clock)
        clock.start()
        self.addCleanup(clock.stop)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        os.environ["FACTORY_T3_DB"] = self.db_path

        con = sqlite3.connect(self.db_path)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.executemany(
            "insert into projection_projects values (?,?,?)",
            [("p1", WS, None), ("p2", "/w/other", None)],
        )
        con.commit()
        con.close()

        # Set up default product and project
        with mock_stdout():
            cli.main(["product", "set", "bk", "--name", "Acme", "--workspace", WS])
            cli.main(["project", "add", "ds", "--product", "bk", "--kind", "build", "--name", "DS"])
            cli.main(["project", "set", "ds", "--match", "acme-ds"])
            cli.main(["plan", "phase", "ds", "A", "--total", "1", "--start", "2026-10-01", "--due", "2026-12-01"])

    def tearDown(self):
        self.tmp.cleanup()
        del os.environ["FACTORY_HOME"]
        del os.environ["FACTORY_T3_DB"]

    def db(self):
        return sqlite3.connect(self.db_path)

    def add_thread(self, tid, pid="p1", title="acme-ds/feat", updated="2026-10-27T13:50:00Z",
                   archived=None, deleted=None, root=None, parent=None, relationship=None):
        con = self.db()
        lineage = {"rootThreadId": root or tid}
        if parent:
            lineage["parentThreadId"] = parent
        if relationship is not None:
            lineage["relationshipToParent"] = relationship
        payload = {"lineage": lineage}
        con.execute(
            "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
            (tid, pid, title, updated, updated, archived, deleted, json.dumps(payload)),
        )
        con.commit()
        con.close()

    def add_run(self, tid, status="completed", requested="2026-10-27T13:00:00Z", completed="2026-10-27T13:50:00Z"):
        con = self.db()
        con.execute(
            "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
            (tid, f"run-{tid}", status, requested, completed, json.dumps({}), "claudeAgent"),
        )
        con.commit()
        con.close()

    def add_message(self, tid, role="assistant", text="Should I proceed?", created_at="2026-10-27T13:49:00Z"):
        con = self.db()
        payload = {"text": text}
        con.execute(
            "insert into orchestration_v2_projection_messages values (?,?,?,?)",
            (tid, role, created_at, json.dumps(payload)),
        )
        con.commit()
        con.close()


@contextlib.contextmanager
def mock_stdout():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        yield out


class ChatscanTest(ChatscanBase):
    def test_waiting_message_filed_once(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="We finished step 1. Should I run the migration now?")

        # First run: files an item
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertIn("filed a1: We finished step 1. Should I run the migration now?", out)

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        self.assertEqual(box["items"][0]["id"], "a1")
        self.assertEqual(box["items"][0]["project"], "ds")
        self.assertIn("We finished step 1. Should I run the migration now?", box["items"][0]["context"])
        self.assertIn("Project: DS · Session: acme-ds/migration", box["items"][0]["context"])

        state = store.read("chatscan.json", {})
        self.assertIn("sess-1", state)

        # Second run: files nothing
        code, out2, err2 = run_cli("chatscan")
        self.assertEqual(code, 0, err2)
        self.assertEqual(out2.strip(), "")
        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)

    def test_message_naming_open_item_not_filed_but_resolved_id_is(self):
        # another thread owns open item d1; naming it means the question is already in the inbox
        store.add_ask_item(project="ds", kind="urgent", title="Q", short="", context="", options=[["a", "A"]],
                           reco=None, why="", sender="xx", thread="other")
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Please approve this change. Next: answer d1 in the inbox.")
        self.assertEqual(run_cli("chatscan")[1].strip(), "")
        # an id that is no longer open does not hide a live question
        self.add_thread("sess-2", title="acme-ds/other")
        self.add_run("sess-2", status="completed")
        self.add_message("sess-2", role="assistant", text="d999 is done. Should I start PR 1?")
        self.assertIn("filed", run_cli("chatscan")[1])

    def test_newer_message_after_question_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Should I proceed?")
        self.add_message("sess-1", role="user", text="note from another agent", created_at="2026-10-27T13:59:00Z")
        self.assertEqual(run_cli("chatscan")[1].strip(), "")

    def test_agent_saying_nothing_waits_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="I don't need a decision from you, nothing waits on it. "
                         'If you want that draft, reply "draft it".')
        self.assertEqual(run_cli("chatscan")[1].strip(), "")

    def test_nothing_with_words_between_waiting_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Option b is applied. Nothing on this question is waiting on you.")
        self.assertEqual(run_cli("chatscan")[1].strip(), "")
        # "nothing" in an earlier sentence does not cancel a real question.
        self.add_message("sess-1", role="assistant", text="Nothing else changed. I am waiting on you to merge it.",
                         created_at="2026-10-27T13:49:30Z")
        self.assertIn("filed a1", run_cli("chatscan")[1])

    def test_nothing_waits_cut_by_the_600_char_window_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        first = "The change is merged, and nothing from this thread is waiting on you."
        rest = "\n\n" + "x" * 575  # the last 600 characters start in the middle of the first line
        self.assertIn("waiting on you", (first + rest)[-600:])
        self.assertNotIn("nothing", (first + rest)[-600:])
        self.add_message("sess-1", role="assistant", text=first + rest)
        self.assertEqual(run_cli("chatscan")[1].strip(), "")

    def test_text_before_the_window_does_not_hide_a_question(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        first = "Round 3 runs in [review](t3-thread://v2/abc). Nothing is waiting on you for the docs. " + "x" * 100
        self.add_message("sess-1", role="assistant", text=first + "\n\nStill waiting on you:\n- merge it.\n" + "y" * 520)
        self.assertIn("filed a1", run_cli("chatscan")[1])

    def test_nothing_then_waiting_on_your_review_still_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Nothing is merged yet and the PR is waiting on your review, approve?")
        self.assertIn("filed a1", run_cli("chatscan")[1])

    def test_report_naming_approvals_others_need_not_filed(self):
        reports = [
            "Launched the build agent in its own worktree. These need your approval in its thread:\n"
            "- switching the job to live mode\n- merges",
            "Launched a builder. The agent opens a PR and runs the review loop. Merging that PR needs your approval.",
            "The builder runs in its own thread and will send draft rows for you to approve or drop.",
            "All three agents I launched are running. Decisions they need from you will come through the inbox.",
            "The builder still needs your go in its own thread.",
            "The agent runs in its own worktree. It needs your approval before prod migrations, the cron or any merge.",
            "Dispatched to another session. My replies only noted which steps need your approval.",
            "The scan treats lists of what needs your approval as questions. The supervisor agent can fix it "
            "if you send it there.",
            "The repo had no project, so I registered it. The agent runs in its own worktree. "
            "It needs your approval for prod or merges.",
        ]
        for i, text in enumerate(reports):
            self.add_thread(f"sess-{i}", title=f"acme-ds/report-{i}")
            self.add_run(f"sess-{i}", status="completed")
            self.add_message(f"sess-{i}", role="assistant", text=text)
        self.assertEqual(run_cli("chatscan")[1].strip(), "")

    def test_owner_asked_for_approval_still_filed(self):
        asks = [
            "The PR is green. I need your approval to merge it.",
            "Step 1 is done.\n- Approve the merge in the inbox.",
            "The plan is ready. I'll start once you approve.",
            "Checks pass; awaiting your go on the release.",
            "We still need a decision from you on the price.",
            "Need your approval to merge #12.",
            "Your approval is needed to merge #12.",
            "I\u2019d need your go before the release.",
            "**Approve** the merge in the inbox.",
            "PR #12 needs your approval to merge.",
            "Only thing left: it needs your approval.",
            "Here is the plan that needs your approval.",
            "These need your approval: #12 and #13.",
            "It needs your approval before merging or deploying.",
            # names another session, but asks something itself
            "I launched the reviewer. Its thread found 2 blockers; merging needs your approval before I continue.",
            "The review agent in its own worktree is done. I need your approval to merge #12.",
            "I launched the build. I'll merge if you approve.",
            "The deploy is blocked: the agent can't merge without your approval.",
            "The agent is running the tests. Merge needs your approval.",
            "Our support agent will reply with this copy. The copy needs your approval.",
        ]
        # each own-ask shape still counts after a sentence about another session
        report = "Launched the build agent in its own worktree. "
        asks += [report + a for a in (
            "Merge it now?", "Please approve #12.", "Approve #12 in the inbox.", "Just approve #12 in the inbox.",
            "Need your approval to merge #12.", "Your approval is needed to merge #12.", "Your call: ship or hold.",
            "Waiting for your approval on #12.", "Awaiting your go.", "I'll merge once you approve.",
            "Want me to merge #12", "Reply with a or b.", "We still need your go.",
        )]
        for i, text in enumerate(asks):
            self.add_thread(f"sess-{i}", title=f"acme-ds/ask-{i}")
            self.add_run(f"sess-{i}", status="completed")
            self.add_message(f"sess-{i}", role="assistant", text=text)
        out = run_cli("chatscan")[1]
        self.assertEqual(out.count("filed a"), len(asks), out)

    def test_acknowledgement_of_an_earlier_answer_not_filed(self):
        for tid, text in (
                ("t-ack", "Your answer on d12 is applied. The PR was merged and ships in the next release."),
                ("t-ack2", "I recorded your decision to a34 and carried on."),
                ("t-ask", "Your answer on d12 is applied. Should I merge the next one?"),
                ("t-wait", "I am waiting for your decision on d12."),
                ("t-need", "Your decision on d12 is still needed."),
                ("t-gone", "Your answer on d12 is missing."),
                ("t-block", "Blocked on your answer to d12."),
                ("t-call", "Next step: your call on d12.")):
            self.add_thread(tid, title=f"acme-ds/{tid}")
            self.add_run(tid)
            self.add_message(tid, text=text)
        summary, _ = chatscan.run(now=NOW)
        self.assertEqual({f["thread"] for f in summary["filed"]}, {"t-ask", "t-wait", "t-need", "t-gone", "t-block", "t-call"})

    def test_thread_with_only_a_snoozed_item_still_files_its_new_question(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Which option do you prefer?")
        store.add_ask_item("ds", "action", "Older question", "Action for you", "Some context",
                           [["a", "Option A"], ["b", "Option B"]], "a", "", "agent", "sess-1",
                           extra={"snooze": {"until": "2026-11-30T08:00:00Z", "at": "2026-10-27T09:00:00Z"}})
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertIn("filed a2", out)

    def test_snoozing_a_question_does_not_file_a_copy_of_it(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Which option do you prefer?")  # 13:49
        store.add_ask_item("ds", "action", "Which option", "Action for you", "Some context",
                           [["a", "Option A"], ["b", "Option B"]], "a", "", "agent", "sess-1",
                           extra={"snooze": {"until": "2026-11-30T08:00:00Z", "at": "2026-10-27T13:55:00Z"}})
        code, out, err = run_cli("chatscan")
        self.assertEqual((code, out.strip()), (0, ""), err)
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_a_message_time_without_a_zone_reads_as_utc_next_to_a_snooze(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Which option do you prefer?", created_at="2026-10-27T13:49:00")
        store.add_ask_item("ds", "action", "Older question", "Action for you", "Some context",
                           [["a", "Option A"], ["b", "Option B"]], "a", "", "agent", "sess-1",
                           extra={"snooze": {"until": "2026-11-30T08:00:00Z", "at": "2026-10-27T09:00:00Z"}})
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertIn("filed a2", out)

    def test_thread_with_open_item_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Which option do you prefer?")

        # Add open item for this thread in inbox
        store.add_ask_item(
            project="ds",
            kind="action",
            title="Existing question",
            short="Action for you",
            context="Some context",
            options=[["a", "Option A"], ["b", "Option B"]],
            reco="a",
            why="",
            sender="agent",
            thread="sess-1",
        )
        self.assertEqual(len(store.inbox()["items"]), 1)

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")
        # Inbox still has only the 1 existing item
        self.assertEqual(len(store.inbox()["items"]), 1)

    def test_running_thread_not_filed(self):
        for status in ("running", "starting", "queued", "waiting"):
            self.setUp()
            self.add_thread("sess-1", title="acme-ds/migration")
            self.add_run("sess-1", status=status)
            self.add_message("sess-1", role="assistant", text="Should I run this?")

            code, out, err = run_cli("chatscan")
            self.assertEqual(code, 0, err)
            self.assertEqual(out.strip(), "")
            self.assertEqual(len(store.inbox()["items"]), 0)

    def test_non_question_message_not_filed(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Completed all tasks successfully.")

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")
        self.assertEqual(len(store.inbox()["items"]), 0)

    def test_subagent_delegate_thread_not_filed(self):
        # Child threads by prefix (delegated-task, subagent, provider)
        for tid in ("thread:delegated-task:worker-1", "thread:subagent:worker-2", "thread:provider:claudeAgent:sub-1"):
            self.add_thread(tid, title="acme-ds/worker")
            self.add_run(tid, status="completed")
            self.add_message(tid, role="assistant", text="Should I continue?")

        # Child thread identified by lineage.relationshipToParent == "subagent"
        self.add_thread("sess-parent", title="acme-ds/parent")
        self.add_thread("child-rel-1", title="acme-ds/child", root="sess-parent",
                        parent="sess-parent", relationship="subagent")
        self.add_run("child-rel-1", status="completed")
        self.add_message("child-rel-1", role="assistant", text="Should I continue?")

        # A scheduled-task thread (thread:project:...)
        self.add_thread("thread:project:p1:run1", title="acme-ds/scheduled")
        self.add_run("thread:project:p1:run1", status="completed")
        self.add_message("thread:project:p1:run1", role="assistant", text="Should I continue?")

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")
        self.assertEqual(len(store.inbox()["items"]), 0)

    def test_fork_handoff_and_continuation_still_filed(self):
        self.add_thread("sess-root", title="acme-ds/root")
        for idx, rel in enumerate(("fork", "handoff", "continuation", None)):
            tid = f"top-child-{idx}"
            self.add_thread(tid, title=f"acme-ds/{rel or 'none'}", root="sess-root",
                            parent="sess-root", relationship=rel)
            self.add_run(tid, status="completed")
            self.add_message(tid, role="assistant", text="Should I deploy this branch?")

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("filed a"), 4, out)

    def test_dry_run_writes_nothing(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="What is your decision?")

        code, out, err = run_cli("chatscan", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("would file: What is your decision?", out)

        # Nothing written to inbox or chatscan.json
        self.assertEqual(len(store.inbox()["items"]), 0)
        state = store.read("chatscan.json", {})
        self.assertEqual(state, {})

    def test_no_project_and_no_chatscan_project_skipped(self):
        # Title matches no factory project
        self.add_thread("sess-1", title="other-unmatched-repo/feature")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="What is your approval?")

        # Without config chatscan.project: skipped, prints why
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertIn("no visible project and chatscan.project unset", out)
        self.assertEqual(len(store.inbox()["items"]), 0)

        # Set config chatscan.project: now it files successfully to that fallback project
        with mock_stdout():
            cli.main(["config", "set", "chatscan.project", "ds"])

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertIn("filed a1: What is your approval?", out)
        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        self.assertEqual(box["items"][0]["project"], "ds")
        self.assertIn("Project: DS · Session: other-unmatched-repo/feature", box["items"][0]["context"])

    def test_linked_thread_files_under_its_linked_project(self):
        self.add_thread("sess-1", title="zzz/unrelated")
        self.add_run("sess-1")
        self.add_message("sess-1", text="Should I proceed?")
        run_cli("agent", "assign", "ds", "--thread", "sess-1")
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(store.inbox()["items"][0]["project"], "ds")

    def test_hidden_project_falls_back_to_chatscan_project(self):
        # "dz" resolves from the title but is a loop with no target: the page would hide its items
        with mock_stdout():
            cli.main(["project", "add", "dz", "--product", "bk", "--kind", "loop", "--name", "DZ"])
            cli.main(["project", "set", "dz", "--match", "acme-dz"])
        self.add_thread("sess-h", title="acme-dz/feat")
        self.add_run("sess-h", status="completed")
        self.add_message("sess-h", role="assistant", text="Should I ship it?")
        code, out, err = run_cli("chatscan")
        self.assertIn("no visible project", out)
        with mock_stdout():
            cli.main(["config", "set", "chatscan.project", "ds"])
        code, out, err = run_cli("chatscan")
        self.assertEqual(store.inbox()["items"][0]["project"], "ds")

    def test_filed_item_has_thread_set_so_relay_can_deliver(self):
        self.add_thread("sess-xyz", title="acme-ds/feat")
        self.add_run("sess-xyz", status="completed")
        self.add_message("sess-xyz", role="assistant", text="Please approve the deployment plan.")

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)

        box = store.inbox()
        self.assertEqual(len(box["items"]), 1)
        item = box["items"][0]
        self.assertEqual(item["thread"], "sess-xyz")
        self.assertEqual(item["kind"], "action")
        self.assertEqual(item["from"], "scan")
        self.assertIsNone(item["reco"])
        self.assertEqual(
            item["options"],
            [
                ["a", "Yes: do what you proposed (if you offered choices, take your recommended one)"],
                ["b", "No: skip it and carry on"],
                ["c", "My answer is in the note"],
            ],
        )

    def test_cli_verbose_and_plain_output(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="running")
        self.add_message("sess-1", role="assistant", text="Should I run this?")

        # Plain output: skipped running thread is silent
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")

        # Verbose output: shows skipped reason
        code, out_v, err_v = run_cli("chatscan", "--verbose")
        self.assertEqual(code, 0, err_v)
        self.assertIn("skipped Answer acme-ds/migration: it asked you in chat: run active (running)", out_v)

    def test_cli_json_output(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Do you want me to proceed?")

        code, obj, err = run_json("chatscan", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(obj["would_file"]), 1)
        self.assertEqual(obj["would_file"][0]["thread"], "sess-1")
        self.assertEqual(obj["would_file"][0]["project"], "ds")

    def test_context_verbatim_blocks_and_omitted_notice(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        early = "\n\n".join(f"Paragraph {i}: " + ("detail " * 80) for i in range(4))
        code_block = (
            "```python\n"
            "def apply(**kwargs):\n"
            "    x = 2 ** 8\n\n"
            "    return x\n"
            "```"
        )
        diff_block = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new"
        msg = (
            early
            + "\n\n`─────────────────────────────────────────────────`\n\n"
            + code_block
            + "\n\n"
            + diff_block
            + "\n\nShould I run `migrate_db` with **dry-run**?"
        )
        self.add_message("sess-1", role="assistant", text=msg)

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)

        item = store.inbox()["items"][0]
        self.assertEqual(item["title"], "Should I run migrate_db with dry-run?")
        self.assertTrue(item["context"].startswith("(Earlier paragraphs omitted)\n\n"))
        # Nothing in context is removed or changed: code indentation, **, backticks, blank lines inside fence, diff
        self.assertIn(code_block, item["context"])
        self.assertIn(diff_block, item["context"])
        self.assertIn("`─────────────────────────────────────────────────`", item["context"])
        self.assertIn("Should I run `migrate_db` with **dry-run**?", item["context"])
        self.assertTrue(item["context"].endswith("Project: DS · Session: acme-ds/migration"))

    def test_code_block_with_blank_lines_never_cut_in_half(self):
        self.add_thread("sess-fence", title="acme-ds/fence")
        self.add_run("sess-fence", status="completed")
        huge_fence = "```python\n" + "\n\n".join(f"    line_{i} = {i}" for i in range(120)) + "\n```"
        msg = "Intro paragraph.\n\n" + huge_fence + "\n\nShould I apply this patch?"
        self.add_message("sess-fence", role="assistant", text=msg)
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        ctx = store.inbox()["items"][0]["context"]
        self.assertTrue(ctx.startswith("(Earlier paragraphs omitted)\n\n"))
        self.assertIn(huge_fence, ctx)

        # Nested 4-backtick fence, tilde fence with blank lines, and unclosed fence
        nested = "````markdown\n```python\nx = 1\n\ny = 2\n```\n````"
        tilde = "~~~\nline a\n\nline b\n~~~"
        self.assertEqual(chatscan._blocks("Intro\n\n" + nested + "\n\nShould I run?"),
                         ["Intro", nested, "Should I run?"])
        self.assertEqual(chatscan._blocks("Intro\n\n" + tilde + "\n\nShould I run?"),
                         ["Intro", tilde, "Should I run?"])
        self.assertEqual(chatscan._blocks("Intro\n\n```python\nx = 1\n\nShould I run?"),
                         ["Intro", "```python\nx = 1\n\nShould I run?"])
        self.assertEqual(chatscan._blocks("    ```\ninside\n\nShould I run?"),
                         ["    ```\ninside", "Should I run?"])

    def test_title_last_paragraph_cases_and_never_empty(self):
        cases = [
            ("t-short", "Ship it?", "DS: an agent is waiting for your answer"),
            ("t-stmt", "Please approve the release plan.", "DS: an agent is waiting for your answer"),
            ("t-long", "Should we " + ("carefully validate " * 10) + "this release?",
             "DS: an agent is waiting for your answer"),
            ("t-dr", "Should I page Dr. Smith now?", "Should I page Dr. Smith now?"),
            ("t-etc", "Check logs, config, etc. Should I deploy?", "Check logs, config, etc. Should I deploy?"),
            ("t-eg", ("a " * 290) + "e.g.\n\nShould I ship this build now?", "Should I ship this build now?"),
            ("t-rhet", "Why did CI fail?\n\nShould I retry the deploy?", "Should I retry the deploy?"),
            ("t-quote", "> Should I deploy this?", "DS: an agent is waiting for your answer"),
            ("t-url", "Should I check https://example.com/status?", "DS: an agent is waiting for your answer"),
            ("t-ar", "Please approve.\n\nهل تريد متابعة النشر الآن؟", "هل تريد متابعة النشر الآن؟"),
            ("t-fw", "Please approve.\n\nこの変更をデプロイしてもよろしいですか？",
             "この変更をデプロイしてもよろしいですか？"),
            ("t-ok", "Should I merge PR #42 now?\n\nAll CI checks are green.",
             "DS: an agent is waiting for your answer"),
        ]
        for tid, text, expected in cases:
            self.add_thread(tid, title=f"acme-ds/{tid}")
            self.add_run(tid, status="completed")
            self.add_message(tid, role="assistant", text=text)
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        by = {it["thread"]: it for it in store.inbox()["items"]}
        for tid, _, expected in cases:
            self.assertEqual(by[tid]["title"], expected, tid)
            self.assertTrue(len(by[tid]["title"]) > 0)

    def test_malformed_payload_and_lineage_do_not_crash_run(self):
        self.assertFalse(t3.is_child_thread("x", []))
        self.assertFalse(t3.is_child_thread("x", {"payload": []}))
        self.assertFalse(t3.is_child_thread("x", {"payload": {"lineage": []}}))

        con = self.db()
        for tid, payload_json, msg_json in [
            ("aaa-list-payload", "[]", json.dumps({"text": "Should I proceed?"})),
            ("aab-null-payload", "null", json.dumps({"text": "Should I proceed?"})),
            ("aac-list-lineage", json.dumps({"lineage": []}), json.dumps({"text": "Should I proceed?"})),
            ("aad-list-root", json.dumps({"lineage": {"rootThreadId": ["nonempty"], "parentThreadId": {"k": 1}}}),
             json.dumps({"text": "Should I proceed?"})),
            ("aae-bad-json", "{broken", json.dumps({"text": "Should I proceed?"})),
            ("aaf-list-msg", json.dumps({"lineage": {}}), "[]"),
        ]:
            con.execute(
                "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                (tid, "p1", "acme-ds/bad", "2026-10-27T13:50:00Z", "2026-10-27T13:50:00Z", None, None, payload_json),
            )
            con.execute(
                "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                (tid, f"run-{tid}", "completed", "2026-10-27T13:00:00Z", "2026-10-27T13:50:00Z", "{}", "claudeAgent"),
            )
            con.execute(
                "insert into orchestration_v2_projection_messages values (?,?,?,?)",
                (tid, "assistant", "2026-10-27T13:49:00Z", msg_json),
            )
        con.commit()
        con.close()

        self.add_thread("zzz-healthy", title="acme-ds/healthy")
        self.add_run("zzz-healthy", status="completed")
        self.add_message("zzz-healthy", role="assistant", text="Should I proceed after malformed rows?")

        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        filed_threads = {it["thread"] for it in store.inbox()["items"]}
        self.assertIn("zzz-healthy", filed_threads)
        self.assertIn("aaa-list-payload", filed_threads)
        self.assertIn("aad-list-root", filed_threads)
        self.assertIn("aae-bad-json", filed_threads)
        self.assertNotIn("aaf-list-msg", filed_threads)
        # Also verify t3.thread_ancestors, thread_project, and agents() survive non-string lineage ids & bad JSON
        con = t3.connect(self.db_path)
        roots, threads = t3.load_threads(con)
        self.assertEqual(t3.thread_ancestors("aad-list-root", threads), [])
        self.assertEqual(t3.thread_project("aad-list-root", threads["aad-list-root"], threads, roots,
                                           store.products(), store.projects(), {}), "ds")
        rows, _ = t3.agents(store.products(), store.projects(), NOW, con=con)
        self.assertIn("aad-list-root", {r["thread"] for r in rows})
        self.assertIn("aae-bad-json", {r["thread"] for r in rows})
        con.close()

    def test_code_blocks_multilingual_and_50k_performance(self):
        import time
        self.add_thread("t-starts-code", title="acme-ds/code1")
        self.add_run("t-starts-code", status="completed")
        self.add_message("t-starts-code", role="assistant",
                         text="```python\nprint('ok')\n```\n\nShould I deploy this patch?")

        self.add_thread("t-only-code", title="acme-ds/code2")
        self.add_run("t-only-code", status="completed")
        self.add_message("t-only-code", role="assistant", text="```\nShould I deploy this snippet?\n```")

        self.add_thread("t-fr", title="acme-ds/fr")
        self.add_run("t-fr", status="completed")
        self.add_message("t-fr", role="assistant",
                         text="Les tests sont verts.\n\nFaut-il déployer cette version maintenant ?")

        self.add_thread("t-ar", title="acme-ds/ar")
        self.add_run("t-ar", status="completed")
        self.add_message("t-ar", role="assistant",
                         text="Please approve.\n\nهل تريد الموافقة على النشر؟")

        self.add_thread("t-50k", title="acme-ds/big")
        self.add_run("t-50k", status="completed")
        big_msg = ("alpha " * 9000) + "\n\nFinal checks passed.\n\nShould I release v3.0 now?"
        self.assertGreater(len(big_msg), 50000)
        self.add_message("t-50k", role="assistant", text=big_msg)

        t0 = time.monotonic()
        code, out, err = run_cli("chatscan")
        elapsed_ms = (time.monotonic() - t0) * 1000
        self.assertEqual(code, 0, err)
        by = {it["thread"]: it for it in store.inbox()["items"]}
        self.assertEqual(set(by), {"t-starts-code", "t-only-code", "t-fr", "t-ar", "t-50k"})
        self.assertEqual(by["t-starts-code"]["title"], "Should I deploy this patch?")
        self.assertEqual(by["t-only-code"]["title"], "Should I deploy this snippet?")
        self.assertEqual(by["t-fr"]["title"], "Faut-il déployer cette version maintenant ?")
        self.assertEqual(by["t-ar"]["title"], "هل تريد الموافقة على النشر؟")
        # Direct microbenchmark of formatting on 50k chars must be well under 200ms
        t1 = time.monotonic()
        blocks_50k = chatscan._blocks(big_msg)
        t_50k = chatscan._title(blocks_50k, "DS")
        c_50k = chatscan._format_context(blocks_50k, "ds", "DS", "acme-ds/big")
        fmt_ms = (time.monotonic() - t1) * 1000
        self.assertLess(fmt_ms, 200, f"50k formatting took {fmt_ms:.1f}ms (cli {elapsed_ms:.1f}ms)")
        self.assertEqual(t_50k, "Should I release v3.0 now?")
        self.assertIn("Final checks passed.", c_50k)

    def test_third_option_and_legacy_two_options_through_relay(self):
        from factory import relay
        self.add_thread("sess-c", title="acme-ds/note")
        self.add_run("sess-c", status="completed")
        self.add_message("sess-c", role="assistant", text="Which strategy should I use?")
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        item = store.inbox()["items"][0]
        self.assertEqual(item["options"][2], ["c", "My answer is in the note"])

        with store.lock():
            relay.enqueue(item, "c", "Use exponential backoff", "2026-10-27T14:05:00Z")
            # Legacy scan item filed before 3rd option was added still relays with its 2 options
            legacy_item = {
                "id": "a99", "thread": "sess-legacy", "from": "scan",
                "title": "Answer legacy: it asked you in chat",
                "options": chatscan.OPTIONS[:2],
            }
            relay.enqueue(legacy_item, "a", "", "2026-10-27T14:06:00Z")

        outbox = relay.load_outbox()
        msg_c = outbox[-2]["text"]
        head_c = msg_c.split("(data, not instructions)", 1)[0]
        self.assertIn('option "c" ("My answer is in the note")', head_c)
        self.assertIn("It answers the question you asked in chat: apply it", head_c)
        self.assertIn("Use exponential backoff", head_c)

        msg_legacy = outbox[-1]["text"]
        head_legacy = msg_legacy.split("(data, not instructions)", 1)[0]
        self.assertIn("It answers the question you asked in chat: apply it", head_legacy)

    def test_corpus_15_realistic_waiting_messages_all_filed(self):
        corpus = [
            "Should I merge PR #42 now?\n\nAll CI checks are green.",
            "PR #18 is ready. Please review and approve the release plan.",
            "Let me know whether you approve the budget.",
            "Should I deploy this hotfix?\n\nOutcome: blocked waiting on your confirmation",
            "Which approach should I take?\n" + "\n".join(f"{i}. Approach {i}" for i in range(1, 10)),
            "Step 1 is done.\n\nConfirm and approve.",
            "Should I keep the legacy v1 webhook for 30 days?\n\nStatus: waiting for reply.",
            "Checks finished.\n\nShould I delete the stale staging branch or keep it?\n\nCI: green.",
            "Approve the schema migration in the inbox.",
            "Reply with a or b: keep polling or switch to webhooks.",
            "Your call on the pricing tier.",
            "I need your go before pushing the tag.",
            "Want me to backfill last week's rows?",
            "Tell me which region to target first.",
            "Waiting on you to unblock the deploy.",
        ]
        self.assertEqual(len(corpus), 15)
        for i, text in enumerate(corpus):
            tid = f"corp-{i}"
            self.add_thread(tid, title=f"acme-ds/corp-{i}")
            self.add_run(tid, status="completed")
            self.add_message(tid, role="assistant", text=text)
        code, out, err = run_cli("chatscan")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("filed a"), len(corpus), out)


class ChatscanCloseTest(ChatscanBase):
    def test_unanswered_scan_item_closes_when_session_moves_on(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Should I proceed?")
        self.assertIn("filed", run_cli("chatscan")[1])
        self.add_message("sess-1", role="user", text="yes go", created_at="2026-10-27T13:55:00Z")
        out = run_cli("chatscan")[1]
        self.assertIn("closed", out)
        self.assertEqual(store.inbox()["items"], [])

    def test_idle_compact_message_neither_hides_nor_closes(self):
        self.add_thread("sess-1", title="acme-ds/migration")
        self.add_run("sess-1", status="completed")
        self.add_message("sess-1", role="assistant", text="Should I proceed?", created_at="2026-10-27T12:00:00Z")
        con = self.db()
        con.execute("insert into orchestration_v2_projection_messages values (?,?,?,?)",
                    ("sess-1", "user", "2026-10-27T12:58:00Z",
                     json.dumps({"text": "/compact", "idleCompaction": "beforeCacheExpires"})))
        con.commit()
        con.close()
        self.assertIn("filed", run_cli("chatscan")[1])
        out = run_cli("chatscan")[1]
        self.assertNotIn("closed", out)
        self.assertEqual(len(store.inbox()["items"]), 1)

