"""Owner attachments (videos, images): inbox answers, roadmap notes, prototype send-backs."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import ask, build, cli, pm, relay, roadmap, serve, store, team, uploads
from tests.test_protos import add_products
from tests.test_supervisor import make_fake_t3_db


class AttachTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = os.path.join(self.tmp.name, "statev2.sqlite")  # never the host's T3
        make_fake_t3_db(db)
        for p in (mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name, "FACTORY_T3_DB": db}),
                  mock.patch.object(uploads, "KEEP_FREE", 0),
                  mock.patch.object(relay, "trigger_delivery_async")):
            p.start()
            self.addCleanup(p.stop)
        add_products()
        self.pid = store.add_project("shop", "build", "Gift cards")["id"]

    def upload(self, name="demo.mp4", data=b"0123456789"):
        uid = uploads.start(name, len(data))["id"]
        uploads.append(uid, 0, data)
        return uid

    def ask(self, thread="t-1", sender="agent"):
        return store.add_ask_item(self.pid, "action", "Merge it?", "short", "context", [["a", "Yes"], ["b", "No"]],
                                  "a", "", sender, thread)["id"]

    def answer(self, iid, files, note="watch it", who=team.OWNER):
        return serve.save_answers({iid: {"choice": "a", "note": note, "files": files}}, who)

    # ---------- inbox answer ----------

    def test_the_files_go_with_the_answer_to_the_agent(self):
        iid, a, b = self.ask(), self.upload(), self.upload("shot.PNG", b"png")
        code, answers = self.answer(iid, [{"id": a}, {"id": b}])
        self.assertEqual(code, 200)
        self.assertEqual(answers[iid]["files"], [{"id": a, "name": "demo.mp4", "size": 10},
                                                 {"id": b, "name": "shot.PNG", "size": 3}])
        [entry] = relay.load_outbox()
        for uid in (a, b):
            self.assertIn(uploads.file_path(uid), entry["text"])
            self.assertEqual(uploads.meta(uid)["used"]["id"], self.pid)
        [row] = cli.answered()
        self.assertEqual([f["path"] for f in row["files"]], [uploads.file_path(a), uploads.file_path(b)])
        self.assertEqual(store.resolve_item(iid)["answer"]["files"][0]["id"], a)

    def test_the_project_brief_shows_the_files_of_an_answer(self):
        iid, a = self.ask(), self.upload()
        self.answer(iid, [{"id": a}])
        obj, text = pm.project_brief(self.pid)
        [item] = obj["openItems"]
        self.assertEqual([f["path"] for f in item["answer"]["files"]], [uploads.file_path(a)])
        self.assertIn(f"{uploads.file_path(a)} (demo.mp4), for question {iid}", text)  # agents read the text

    def test_an_approved_held_request_sends_the_files(self):
        rec = {"id": "q1", "text": "tidy the table", "ctx": None, "mode": "do", "thread": "t-1", "to": "agent",
               "scope": ["shop", self.pid], "fellBack": None}
        with store.lock():
            item = store.insert_ask_item(self.pid, "action", "Do it: x", "short", "context",
                                         [["approve", "Approve"], ["reject", "Reject"]], None, "", "ask", None,
                                         extra={"ask_id": "q1", "ask_to": ["t-1", "agent"]})
            store.append_line(ask.ASKS_REL, {**rec, "item": item["id"]})
        self.assertFalse(build.lever(item)["no_agent"])
        a = self.upload()
        with mock.patch.object(pm, "_resolve_control_thread"), mock.patch.object(pm, "owner_warning", return_value=None), \
                mock.patch.object(relay, "is_thread_live", return_value=True):
            code, answers = serve.save_answers({item["id"]: {"choice": "approve", "files": [{"id": a}]}}, team.OWNER)
        self.assertEqual(code, 200, answers)
        [entry] = relay.load_outbox()
        self.assertIn(uploads.file_path(a), entry["text"])
        self.assertEqual(store.read("answers.json", {})[item["id"]]["files"][0]["id"], a)
        self.assertEqual(uploads.meta(a)["used"]["id"], self.pid)

    def test_an_answer_without_files_is_as_before(self):
        iid = self.ask()
        self.assertEqual(self.answer(iid, [])[0], 200)
        self.assertNotIn("files", store.read("answers.json", {})[iid])
        self.assertNotIn("Files and links", relay.load_outbox()[0]["text"])

    def test_only_videos_and_images_and_only_from_the_owner(self):
        iid = self.ask()
        half = uploads.start("half.mp4", 10)["id"]
        for files in ([{"id": self.upload("notes.pdf")}], [{"url": "https://example.com/v.mp4"}], [{"id": half}],
                      [{"id": self.upload()}] * (uploads.MAX_ITEMS + 1)):
            self.assertEqual(self.answer(iid, files)[0], 400, files)
        store.write("inbox.json", {**store.inbox(), "items": [{**store.inbox()["items"][0], "for_pm": True}]})
        pm = team.Who(False, "p1", "Sam")
        with mock.patch.object(team, "answer_refusal", return_value=None):
            self.assertEqual(self.answer(iid, [{"id": self.upload()}], who=pm)[0], 403)
        self.assertEqual(store.read("answers.json", {}), {})
        self.assertEqual(relay.load_outbox(), [])

    def test_files_alone_reach_an_agent_when_the_item_has_no_thread(self):
        iid, a = self.ask(thread=None, sender="release"), self.upload()
        with mock.patch.object(relay, "threadless_route", return_value=("route", "t-disp", "no thread.")):
            self.assertEqual(self.answer(iid, [{"id": a}], note="")[0], 200)
        [entry] = relay.load_outbox()
        self.assertEqual(entry["thread"], "t-disp")
        self.assertIn(uploads.file_path(a), entry["text"])

    def test_a_session_linked_later_gets_the_files(self):
        iid, a = self.ask(thread=None, sender="release"), self.upload()
        self.assertEqual(self.answer(iid, [{"id": a}])[0], 200)
        self.assertEqual(serve.link_item(iid, "t-2"), "t-2")
        [entry] = [e for e in relay.load_outbox() if e["state"] != "stale"]
        self.assertIn(uploads.file_path(a), entry["text"])
        inbox, answers = relay._load_inbox_and_answers()
        self.assertTrue(relay._is_current_answer(entry, inbox, answers))

    def test_changed_files_replace_the_queued_message(self):
        iid, a, b = self.ask(), self.upload(), self.upload("b.png")
        with mock.patch.object(store, "now_iso", return_value="2026-01-01T00:00:00Z"):  # two saves in one second
            self.answer(iid, [{"id": a}])
            first = relay.load_outbox()[0]
            self.answer(iid, [{"id": b}])
        [entry] = relay.load_outbox()
        self.assertNotEqual(entry["id"], first["id"])
        inbox, answers = relay._load_inbox_and_answers()
        self.assertFalse(relay._is_current_answer(first, inbox, answers))
        self.assertTrue(relay._is_current_answer(entry, inbox, answers))
        self.assertIn(uploads.file_path(b), relay._reroute_text(entry, inbox[iid], answers[iid]))

    # ---------- roadmap note ----------

    def road(self, **patch):
        return serve.save_roadmap({"action": "set", **patch})

    def test_a_note_keeps_its_files_until_told_otherwise(self):
        rid, a = roadmap.add("shop", "next", "Attach videos")["id"], self.upload()
        code, res = self.road(id=rid, note="Done means: it plays", files=[{"id": a}])
        self.assertEqual((code, res["item"]["files"]), (200, [{"id": a, "name": "demo.mp4", "size": 10}]))
        self.assertEqual(self.road(id=rid, title="Attach videos and images")[1]["item"]["files"][0]["id"], a)
        text = cli.roadmap_list(mock.Mock(product="shop"))[1]
        self.assertIn(f"file: {uploads.file_path(a)} (demo.mp4)", text)
        self.assertEqual(self.road(id=rid, files=[{"id": self.upload("x.exe")}])[0], 400)
        self.assertNotIn("files", self.road(id=rid, files=[])[1]["item"])

    def test_a_file_in_an_open_row_is_not_swept(self):
        rid, a = roadmap.add("shop", "next", "Attach videos")["id"], self.upload()
        self.road(id=rid, files=[{"id": a}])
        late = datetime.now(timezone.utc) + timedelta(days=uploads.KEEP_LOOSE_DAYS + 1)
        uploads.sweep(late)
        self.assertEqual(uploads.meta(a)["name"], "demo.mp4")
        self.road(id=rid, files=[])
        uploads.sweep(late)
        with self.assertRaises(uploads.UploadError):
            uploads.meta(a)

    def test_an_unreadable_roadmap_blocks_no_upload_and_loses_no_row_file(self):
        rid, a = roadmap.add("shop", "next", "Attach videos")["id"], self.upload()
        self.road(id=rid, files=[{"id": a}])
        with open(os.path.join(self.tmp.name, "roadmap.json"), "w") as f:
            f.write("{not json")
        uploads.sweep(datetime.now(timezone.utc) + timedelta(days=uploads.KEEP_LOOSE_DAYS + 1))
        self.assertEqual(uploads.meta(a)["name"], "demo.mp4")
        self.upload("next.png")

    # ---------- prototype review ----------

    def proto(self):
        store.save_protos([{"id": "shop-x", "product": "shop", "feature": "X", "project": self.pid, "versions": [
            {"v": 1, "status": "waiting", "date": "2026-01-01T00:00:00Z", "thread": "t-proto",
             "file": "protos/shop-x/v1.html"}]}])

    def test_send_back_carries_the_files(self):
        self.proto()
        a, sent = self.upload(), []
        with mock.patch.object(serve, "proto_route", return_value=("t-proto", "the agent", [])), \
                mock.patch.object(serve, "mark_handed", side_effect=lambda *x: store.protos()[0]["versions"][0]), \
                mock.patch.object(relay, "enqueue_message", side_effect=lambda t, text, **kw: sent.append(text)):
            code, res = serve.save_proto({"id": "shop-x", "v": 1, "action": "sendback", "reason": "bigger button",
                                          "files": [{"id": a}]})
        self.assertEqual(code, 200)
        self.assertEqual(res["version"]["sent_back_files"], [{"id": a, "name": "demo.mp4", "size": 10}])
        self.assertIn(uploads.file_path(a), sent[0])
        self.assertEqual(uploads.meta(a)["used"]["id"], self.pid)
        shown = cli.proto_show(mock.Mock(id="shop-x"))[1]
        self.assertIn(uploads.file_path(a), shown)

    def test_a_refused_file_leaves_the_prototype_waiting(self):
        self.proto()
        code, _ = serve.save_proto({"id": "shop-x", "v": 1, "action": "sendback", "reason": "no",
                                    "files": [{"id": self.upload("a.zip")}]})
        self.assertEqual((code, store.protos()[0]["versions"][0]["status"]), (400, "waiting"))

    # ---------- showing them on the page ----------

    def get(self, path, key=None, **headers):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}{path}?k={key or store.key()}"
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_the_page_reads_a_video_in_ranges(self):
        a = self.upload()
        code, h, body = self.get(f"/api/uploads/{a}")
        self.assertEqual((code, h["Content-Type"], body), (200, "video/mp4", b"0123456789"))
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", h["Content-Security-Policy"])
        for ask, want, part in (("bytes=2-4", "bytes 2-4/10", b"234"), ("bytes=7-", "bytes 7-9/10", b"789"),
                                ("bytes=-3", "bytes 7-9/10", b"789"), ("bytes=8-99", "bytes 8-9/10", b"89")):
            code, h, body = self.get(f"/api/uploads/{a}", Range=ask)
            self.assertEqual((code, h["Content-Range"], body), (206, want, part), ask)
        self.assertEqual(self.get(f"/api/uploads/{a}", Range="bytes=10-")[0], 416)

    def test_the_page_gets_no_other_file(self):
        self.assertEqual(self.get(f"/api/uploads/{self.upload('evil.html', b'<script>')}")[0], 404)
        self.assertEqual(self.get(f"/api/uploads/{'0' * 24}")[0], 404)
        self.assertEqual(self.get(f"/api/uploads/{self.upload()}", key="wrong")[0], 403)


if __name__ == "__main__":
    unittest.main()
