"""Owner attachments on the message boxes: session, steer, Ask, PM talk, autopilot ask-again and PR send-back."""
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import ask, autopilot, board, pm, relay, serve, sources, store, uploads
from tests import test_attach


class MessageFilesTest(unittest.TestCase):
    setUp = test_attach.AttachTest.setUp
    upload = test_attach.AttachTest.upload

    def live(self):
        for p in (mock.patch.object(serve, "live_agent_threads", return_value={"t-1"}),
                  mock.patch.object(pm, "_resolve_control_thread", return_value=("t-1", {"task": "agent"}, {})),
                  mock.patch.object(pm, "agent_thread", return_value="t-1"),
                  mock.patch.object(relay, "is_thread_live", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def one(self, uid, words):
        """The only queued message: it names the file for the agent and keeps the owner's words apart."""
        [entry] = relay.load_outbox()
        self.assertIn(uploads.file_path(uid), entry["text"])
        self.assertEqual(entry["raw"], words)
        self.assertEqual([f["id"] for f in entry["files"]], [uid])
        self.assertIsNotNone(uploads.meta(uid)["used"])
        return entry

    def test_a_session_message_may_be_files_only(self):
        self.live()
        a = self.upload()
        code, body = serve.save_message({"thread": "t-1", "text": "", "files": [{"id": a}]})
        self.assertEqual(code, 200, body)
        self.one(a, "1 file, no text.")

    def test_a_message_with_no_text_and_no_file_is_still_refused(self):
        self.live()
        self.assertEqual(serve.save_message({"thread": "t-1", "text": " "})[0], 400)
        self.assertEqual(serve.save_control({"action": "message", "thread": "t-1", "text": ""})[0], 400)
        self.assertEqual(serve.save_pm_talk({"text": ""})[0], 400)
        self.assertEqual(serve.save_ask({"text": ""})[0], 400)
        self.assertEqual(relay.load_outbox(), [])

    def test_steer_sends_files_and_two_file_only_messages_are_two(self):
        self.live()
        a, b = self.upload(), self.upload("shot.png", b"png")
        for uid in (a, b):
            code, body = serve.save_control({"action": "message", "thread": "t-1", "text": "", "files": [{"id": uid}]})
            self.assertEqual(code, 200, body)
        self.assertEqual([m["files"][0]["id"] for m in relay.load_outbox()], [a, b])

    def test_the_ask_panel_keeps_the_files_on_the_question(self):
        self.live()
        a = self.upload()
        code, rec = serve.save_ask({"text": "why?", "files": [{"id": a}]})
        self.assertEqual(code, 200, rec)
        self.one(a, "why?")
        self.assertEqual(ask.get(rec["id"])["files"][0]["id"], a)

    def test_a_held_do_it_sends_its_files_after_the_yes(self):
        self.live()
        a = self.upload()
        code, rec = serve.save_ask({"text": "merge this one", "mode": "do", "kind": "project", "id": self.pid,
                                    "files": [{"id": a}]})
        self.assertEqual(code, 200, rec)
        self.assertEqual(relay.load_outbox(), [])
        self.assertIsNotNone(uploads.meta(a)["used"])  # kept while it waits
        [item] = store.inbox()["items"]
        self.assertIn("Files attached: 1", item["context"])
        self.assertNotIn("demo.mp4", item["context"])  # team members read the item
        with mock.patch.object(pm, "owner_warning", return_value=None):
            ask.decide(item, "approve")
        self.one(a, "merge this one")

    def test_a_team_member_reads_the_words_without_the_files(self):
        self.live()
        a = self.upload()
        serve.save_control({"action": "message", "thread": "t-1", "text": "see this", "files": [{"id": a}]})
        serve.save_message({"thread": "t-1", "text": "and this", "files": [{"id": a}, {"url": "https://example.com/x"}]})
        # a brief goes on after its list
        relay.enqueue_message("t-1", "Brief." + uploads.agent_text([{"id": a, "name": "demo.mp4"}]) + "\n\nThen launch it.")
        with store.lock():  # an answered decision has no `raw`
            relay.enqueue({"id": "d1", "thread": "t-1"}, "a", "my note", store.now_iso(),
                          files=[{"id": a, "name": "demo.mp4", "size": 10}])
            store.write(relay.RELAY_REL, [{**x, "state": "sent"} for x in relay.load_outbox()])  # an answer lists once sent
        history = [relay.without_files(x) for x in relay.thread_history("t-1")]
        self.assertEqual(len(history), 4)
        seen = str(history)
        for kept in ("see this", "and this", "Brief.", "Then launch it.", "answered d1", "my note"):
            self.assertIn(kept, seen)
        for private in (a, "demo.mp4", uploads.file_path(a), "example.com/x"):
            self.assertNotIn(private, seen)

    def test_links_with_a_video_stay_in_the_words_and_need_words(self):
        self.live()
        a = self.upload()
        files = [{"id": a}, {"url": "https://example.com/x"}]
        code, entry = serve.save_message({"thread": "t-1", "text": "and this", "files": files})
        self.assertEqual(code, 200, entry)
        self.assertTrue(entry["raw"].startswith("and this"))
        self.assertIn("https://example.com/x", entry["raw"])  # the link goes in the words, which is where the history prints it
        n = len(relay.load_outbox())
        code, body = serve.save_message({"thread": "t-1", "text": "", "files": files})
        self.assertEqual((code, len(relay.load_outbox())), (400, n), body)  # nothing to say about a link: nothing queued

    def test_a_held_do_it_keeps_its_files_for_the_whole_wait(self):
        self.live()
        a = self.upload()
        serve.save_ask({"text": "merge this one", "mode": "do", "kind": "project", "id": self.pid, "files": [{"id": a}]})
        later = datetime.now(timezone.utc) + timedelta(days=uploads.KEEP_LOOSE_DAYS - 1)
        uploads.sweep(later)
        self.assertTrue(os.path.isdir(uploads.file_path(a).rsplit("/", 1)[0]))  # held, so used: past the unused day

    def test_pm_talk_sends_files_and_shows_them(self):
        self.live()
        a = self.upload()
        code, body = serve.save_pm_talk({"text": "look", "files": [{"id": a}]})
        self.assertEqual(code, 200, body)
        self.one(a, "look")
        self.assertEqual(pm.talk_view()["items"][0]["files"][0]["id"], a)

    def test_autopilot_ask_again_sends_files(self):
        cfg = store.autopilot()
        cfg.setdefault("projects", {})[self.pid] = autopilot.make_entry("t-1", "ship", 4, False)
        store.save_autopilot(cfg)
        a = self.upload()
        code, body = serve.save_autopilot({"action": "ask", "project": self.pid, "note": "narrower", "files": [{"id": a}]})
        self.assertEqual(code, 200, body)
        [entry] = relay.load_outbox()
        self.assertIn(uploads.file_path(a), entry["text"])
        self.assertIn("narrower", entry["text"])

    def test_a_pr_send_back_names_the_files_by_id_only(self):
        a = self.upload("customer name.mp4")
        card = {"col": "review", "pr": {"number": 7}}
        with mock.patch.object(board, "_check"), mock.patch.object(board, "_cached_card", return_value=card), \
                mock.patch.object(sources, "run") as run:
            code, body = serve.save_board({"action": "send_back", "repo": "acme/app", "number": 3,
                                           "text": "see the clip", "files": [{"id": a}]})
        self.assertEqual(code, 200, body)
        comment = run.call_args.args[-1]
        self.assertIn(f"factory upload path {a}", comment)
        self.assertNotIn("customer name", comment)
        self.assertNotIn(uploads.file_path(a), comment)
        self.assertIsNotNone(uploads.meta(a)["used"])

    def test_a_files_only_message_is_no_signal_for_the_pm(self):
        self.live()
        for text in ("", "the export button is cut off"):
            self.assertEqual(serve.save_message({"thread": "t-1", "text": text, "files": [{"id": self.upload()}]})[0], 200)
        # about an inbox item, the words get a prefix that names it: still no words of the owner's
        with mock.patch.object(store, "inbox", return_value={"items": [{"id": "d1", "title": "Ship the export?"}]}):
            code, body = serve.save_message({"thread": "t-1", "text": "", "item": "d1", "files": [{"id": self.upload()}]})
        self.assertEqual(code, 200, body)
        seen = json.dumps(pm.signals())
        self.assertIn("the export button is cut off", seen)
        self.assertNotIn("no text.", seen)

    def test_a_relative_home_still_gives_full_upload_paths(self):
        a = self.upload()
        with mock.patch.dict(os.environ, {"FACTORY_HOME": os.path.relpath(os.environ["FACTORY_HOME"])}):
            self.assertTrue(os.path.isabs(uploads.file_path(a)))

    def test_only_videos_and_images_are_taken(self):
        self.live()
        files = [{"id": self.upload("notes.pdf")}]
        for code, body in (serve.save_control({"action": "message", "thread": "t-1", "text": "x", "files": files}),
                           serve.save_ask({"text": "x", "files": files}),
                           serve.save_pm_talk({"text": "x", "files": files}),
                           serve.save_autopilot({"action": "ask", "project": self.pid, "files": files}),
                           serve.save_board({"action": "send_back", "repo": "acme/app", "number": 3, "text": "x",
                                             "files": files})):
            self.assertEqual(code, 400, body)
        self.assertEqual(relay.load_outbox(), [])


if __name__ == "__main__":
    unittest.main()
