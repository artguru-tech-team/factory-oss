import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from factory import serve, store, support_outputs


def seed_items():
    items = [
        {
            "id": support_outputs.item_id("content", "How to export monthly reports"),
            "kind": "content",
            "title": "How to export monthly reports",
            "format": "video",
            "hook": "I spend an hour exporting reports by hand every Friday",
            "state": "draft",
            "chats": 3,
            "flags": ["owner-approval"],
            "created_at": "2026-11-18T08:15:00Z",
            "updated_at": "2026-11-18T08:15:00Z",
            "week": "2026-W47",
        },
        {
            "id": support_outputs.item_id("faq", "Can I invite a read-only teammate?"),
            "kind": "faq",
            "title": "Can I invite a read-only teammate?",
            "question": "Can I invite a read-only teammate?",
            "answer": "Open Settings > Team and choose Viewer.\nViewers can read reports without editing.",
            "state": "draft",
            "chats": 4,
            "flags": [],
            "created_at": "2026-11-18T08:15:00Z",
            "updated_at": "2026-11-18T08:15:00Z",
            "week": "2026-W47",
        },
        {
            "id": support_outputs.item_id("battle", "Competitor X has dark mode"),
            "kind": "battle",
            "title": "Competitor X has dark mode",
            "type": "competitor",
            "counter": "Our dashboard includes a built-in dark theme in Appearance settings.",
            "proof_needed": "Short clip of the theme toggle",
            "state": "approved",
            "chats": 2,
            "flags": [],
            "created_at": "2026-11-18T08:15:00Z",
            "updated_at": "2026-11-18T08:15:00Z",
            "week": "2026-W47",
        },
        {
            "id": support_outputs.item_id("help", "Where to find API keys"),
            "kind": "help",
            "title": "Where to find API keys",
            "article_outline": "1. Open Settings 2. Choose Developer 3. Generate token",
            "bot_reply": "You can create and revoke API tokens under Settings > Developer.",
            "state": "discarded",
            "chats": 2,
            "flags": [],
            "created_at": "2026-11-18T08:15:00Z",
            "updated_at": "2026-11-18T08:15:00Z",
            "week": "2026-W47",
        },
    ]
    store.write(support_outputs.OUTPUTS_REL, {"items": items, "discarded": [items[3]["id"]]})
    return items


class Api(unittest.TestCase):
    """GET and POST /api/support-outputs, called directly and over HTTP with a temp FACTORY_HOME."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def get_data(self, **query):
        q = {k: [v] if isinstance(v, str) else v for k, v in query.items()}
        return serve.support_outputs_data(q)

    def post(self, **patch):
        return serve.save_support_outputs(patch)

    def ok(self, **patch):
        status, body = self.post(**patch)
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"))
        return body

    def test_list_and_filters(self):
        self.assertEqual(self.get_data(), (200, {"items": []}))
        items = seed_items()
        status, body = self.get_data()
        self.assertEqual(status, 200)
        self.assertEqual([i["id"] for i in body["items"]], [i["id"] for i in items])

        status, drafts = self.get_data(state="draft")
        self.assertEqual((status, [i["id"] for i in drafts["items"]]), (200, [items[0]["id"], items[1]["id"]]))

        status, faqs = self.get_data(kind="faq")
        self.assertEqual((status, [i["id"] for i in faqs["items"]]), (200, [items[1]["id"]]))

        status, both = self.get_data(state="draft", kind="content")
        self.assertEqual((status, [i["id"] for i in both["items"]]), (200, [items[0]["id"]]))

    def test_bad_state_and_kind_are_400(self):
        seed_items()
        for q, msg in (({"state": "unknown"}, "unknown state"),
                       ({"state": ""}, "unknown state"),
                       ({"kind": "roadmap"}, "unknown kind"),
                       ({"kind": "regress"}, "unknown kind"),
                       ({"kind": ""}, "unknown kind")):
            status, body = self.get_data(**q)
            self.assertEqual(status, 400, q)
            self.assertIn(msg, body["error"])

    def test_approve_edit_and_discard(self):
        items = seed_items()
        cid, fid, bid = items[0]["id"], items[1]["id"], items[2]["id"]

        approved = self.ok(action="approve", id=cid)
        self.assertEqual(approved["state"], "approved")
        self.assertEqual(support_outputs.list_items(kind="content")[0]["state"], "approved")

        # edit sanitises PII, URLs, comments, @ mentions and updates state + flags
        edited = self.ok(
            action="edit",
            id=fid,
            text="<!-- note -->Email user@example.com or @team at https://example.com/a?b=1 for $29.\nLine two.",
        )
        self.assertEqual(edited["state"], "edited")
        self.assertIn("[email]", edited["answer"])
        self.assertIn("[url]", edited["answer"])
        self.assertIn("[amount]", edited["answer"])
        self.assertIn("@\u200bteam", edited["answer"])
        self.assertNotIn("user@example.com", edited["answer"])
        self.assertNotIn("<!--", edited["answer"])
        self.assertIn("\n", edited["answer"])
        self.assertIn("owner-approval", edited["flags"])

        discarded = self.ok(action="discard", id=bid)
        self.assertEqual(discarded["state"], "discarded")
        self.assertEqual(support_outputs.list_items(kind="battle")[0]["state"], "discarded")

    def test_discarded_item_refused_for_approve_and_edit(self):
        items = seed_items()
        did = items[3]["id"]
        for patch in ({"action": "approve", "id": did},
                      {"action": "edit", "id": did, "text": "Try to revive discarded item"}):
            status, body = serve.save_support_outputs(patch)
            self.assertEqual(status, 400, patch)
            self.assertIn("stays discarded", body["error"])
        self.assertEqual(support_outputs.list_items(kind="help")[0]["state"], "discarded")

    def test_unknown_id_and_bad_inputs_are_400(self):
        items = seed_items()
        fid = items[1]["id"]
        self.assertEqual(serve.save_support_outputs([1])[0], 400)
        self.assertEqual(serve.save_support_outputs("bad")[0], 400)
        for patch, msg in (
            ({}, "action must be one of"),
            ({"action": "publish", "id": fid}, "action must be one of"),
            ({"action": ["approve"], "id": fid}, "action must be one of"),
            ({"action": "approve"}, "id must be a non-empty text"),
            ({"action": "approve", "id": ""}, "id must be a non-empty text"),
            ({"action": "approve", "id": 123}, "id must be a non-empty text"),
            ({"action": "approve", "id": "faq-00000000"}, "no support output item"),
            ({"action": "discard", "id": "faq-00000000"}, "no support output item"),
            ({"action": "edit", "id": "faq-00000000", "text": "hello"}, "no support output item"),
            ({"action": "edit", "id": fid}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": ""}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": "   "}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": 123}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": None}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": ["list"]}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": True}, "text must be a non-empty text"),
            ({"action": "edit", "id": fid, "text": "\u202e\x00"}, "--text is empty"),
        ):
            status, body = serve.save_support_outputs(patch)
            self.assertEqual(status, 400, patch)
            self.assertIn(msg, body["error"])

    def test_corrupt_state_file_gives_error_body_not_crash(self):
        for bad_raw in ("{not valid json", '{"items": "not a list"}', "123"):
            store.write_text(support_outputs.OUTPUTS_REL, bad_raw)
            status, body = self.get_data()
            self.assertEqual(status, 500, bad_raw)
            self.assertIn("error", body)
            p_status, p_body = self.post(action="approve", id="faq-12345678")
            self.assertEqual(p_status, 400, bad_raw)
            self.assertIn("error", p_body)

    def test_routes_over_http(self):
        items = seed_items()
        cid, fid, did = items[0]["id"], items[1]["id"], items[3]["id"]
        srv = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}/api/support-outputs"
        key = store.key()
        authed = f"{base}?k={key}"

        def http_call(url, data=None, method="GET", headers=None):
            req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = json.loads(e.read().decode("utf-8"))
                e.close()
                return e.code, body

        # Missing key -> 403
        status, body = http_call(base)
        self.assertEqual(status, 403)
        self.assertIn("error", body)

        status, body = http_call(base, data=b'{"action":"approve","id":"x"}', method="POST",
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)

        # GET all and filtered
        status, body = http_call(authed)
        self.assertEqual((status, len(body["items"])), (200, 4))

        status, body = http_call(f"{authed}&state=draft&kind=faq")
        self.assertEqual((status, [i["id"] for i in body["items"]]), (200, [fid]))

        # Bad query filter -> 400
        status, body = http_call(f"{authed}&state=nope")
        self.assertEqual(status, 400)
        self.assertIn("unknown state", body["error"])

        status, body = http_call(f"{authed}&kind=nope")
        self.assertEqual(status, 400)
        self.assertIn("unknown kind", body["error"])

        # Wrong content type -> 415
        status, body = http_call(authed, data=b'{"action":"approve","id":"' + cid.encode() + b'"}',
                                 method="POST", headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)

        # Bad JSON body -> 400
        status, body = http_call(authed, data=b"{nope", method="POST",
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("not JSON", body["error"])

        # Non-string text -> 400
        status, body = http_call(authed, data=json.dumps({"action": "edit", "id": fid, "text": 42}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("text must be", body["error"])

        # Valid approve, edit, discard over HTTP
        status, body = http_call(authed, data=json.dumps({"action": "approve", "id": cid}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
        self.assertEqual((status, body["state"]), (200, "approved"))

        status, body = http_call(
            authed,
            data=json.dumps({"action": "edit", "id": fid, "text": "Reach us at help@example.com"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual((status, body["state"], body["answer"]), (200, "edited", "Reach us at [email]"))

        status, body = http_call(authed, data=json.dumps({"action": "discard", "id": cid}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
        self.assertEqual((status, body["state"]), (200, "discarded"))

        # Discarded item refused over HTTP -> 400
        status, body = http_call(authed, data=json.dumps({"action": "approve", "id": did}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("stays discarded", body["error"])

        # Corrupt state file over HTTP -> 500 JSON error body, not a dropped connection
        store.write_text(support_outputs.OUTPUTS_REL, "{corrupt")
        status, body = http_call(authed)
        self.assertEqual(status, 500)
        self.assertIn("not valid JSON", body["error"])


if __name__ == "__main__":
    unittest.main()
