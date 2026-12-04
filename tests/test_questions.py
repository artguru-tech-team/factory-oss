"""POST /api/questions: the model writes the questions, the factory checks them."""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from copy import deepcopy
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import digest, questions, secrets, serve, store, uploads

GOOD = {"found": ["Gift cards are in the roadmap."], "questions": [
    {"q": "Which colour is the card?", "why": "It sets the picture.", "options": ["Blue", "Red"], "need": False},
    {"q": "Who can send a gift card?", "why": "It sets the sign-in.", "options": ["Anyone", "Members"], "need": True}]}


def changed(fn):
    r = deepcopy(GOOD)
    fn(r)
    return r


class QuestionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write("products.json", {"acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []}})
        store.add_project("acme", "build", "Gift cards")
        store.write("roadmap.json", {"items": [{"id": "r1", "product": "acme", "title": "Wallet refunds", "lane": "next"}], "sources": {}})
        conf = deepcopy(digest.DEFAULT_DIGEST)
        conf["llm"].update(base_url="https://llm.example.com/v1", model="m")
        store.write(digest.DIGEST_REL, conf)
        questions._trees.clear()
        self.model = self.patch(digest, "call_model", return_value=(GOOD, 0.002, {}))
        self.patch(secrets, "get_secret", return_value="k")
        self.tree = self.patch(questions.subprocess, "run", return_value=mock.Mock(stdout="src/card/GiftCard.tsx\nsrc/card/GiftCard.test.tsx\nREADME.md\n"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def patch(self, obj, name, **kw):
        p = mock.patch.object(obj, name, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def post(self, body, key=None, **headers):
        url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/questions?k={key or store.key()}"
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def history(self):
        return store.read(questions.REL, {"history": []})["history"]

    def test_feature_questions(self):
        store.append_line("updates/gift-cards.jsonl", {"at": store.now_iso(), "agent": "x", "health": "on", "text": "The card page is live"})
        code, res = self.post({"project": "gift-cards", "idea": "Send a gift card by email"})
        self.assertEqual(code, 200, res)
        self.assertEqual([q["need"] for q in res["questions"]], [True, False])  # the required one first
        self.assertEqual(res["found"], GOOD["found"])
        prompt, kw = self.model.call_args[0][1], self.model.call_args[1]
        for part in ("IDEA: Send a gift card by email", "PRODUCT: Acme", "PROJECT: Gift cards", "Wallet refunds (next)", "GiftCard.tsx", "The card page is live"):
            self.assertIn(part, prompt)
        self.assertNotIn("test.tsx", prompt)
        self.assertLessEqual(kw["timeout"], questions.DEADLINE)
        self.assertEqual(self.history()[0]["cost_usd"], 0.002)

    def test_project_questions(self):
        code, _ = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertEqual(code, 200)
        self.assertIn("IDEA FOR A NEW PROJECT", self.model.call_args[0][1])
        self.assertIn("OPEN PROJECTS: Gift cards", self.model.call_args[0][1])

    def test_gates_and_bad_input(self):
        body = {"project": "gift-cards", "idea": "Send a card"}
        self.assertEqual(self.post(body, key="wrong")[0], 403)
        self.assertEqual(self.post(body, **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.post(body, **{"Content-Type": "text/plain"})[0], 415)
        for bad, code in (("x", 400), ({}, 400), ({"project": "nope", "idea": "Send a card"}, 404), ({"project": 1, "idea": "Send a card"}, 404),
                          ({"product": "nope", "idea": "Send a card"}, 400), ({"product": "acme", "idea": "abc"}, 400),
                          ({"product": "acme", "idea": "x" * 141}, 400)):
            self.assertEqual(self.post(bad)[0], code, bad)
        self.model.assert_not_called()

    def test_reply_is_checked(self):
        q = lambda r: r["questions"][0]
        for bad in ([], {}, {"questions": []}, changed(lambda r: r["questions"].pop()),
                    changed(lambda r: r["questions"].extend(r["questions"] * 2)),
                    changed(lambda r: q(r).update(need=True)), changed(lambda r: r["questions"][1].update(need=False)),
                    changed(lambda r: r["questions"][1].update(need="true")), changed(lambda r: q(r).update(options=["Blue"])),
                    changed(lambda r: q(r).update(options=["Blue", "blue"])), changed(lambda r: q(r).update(options=["Blue", {"x": 1}])),
                    changed(lambda r: q(r).update(q="x" * 500)), changed(lambda r: q(r).update(q=None)),
                    changed(lambda r: q(r).update(why="")), changed(lambda r: r.update(found=["x" * 500])),
                    changed(lambda r: q(r).update(q="Who can send a gift card?"))):
            with self.assertRaises(store.FactoryError, msg=bad):
                questions.validate(bad)
        r = questions.validate(changed(lambda r: q(r).update(q="Which\n colour? [see](https://evil.example/x)")))
        self.assertNotIn("evil.example", r["questions"][1]["q"])
        self.assertNotIn("\n", r["questions"][1]["q"])
        self.assertEqual(questions.validate(changed(lambda r: r.pop("found")))["found"], [])
        self.assertEqual(questions.validate(changed(lambda r: q(r).update(options=["5", "10"])))["questions"][1]["options"], ["5", "10"])

    def test_a_bad_reply_is_asked_once_more_then_fails_with_no_template(self):
        self.model.side_effect = [({}, 0.001, {}), (GOOD, 0.002, {})]
        self.assertEqual(self.post({"product": "acme", "idea": "Mobile app"})[0], 200)
        self.model.side_effect = digest.ModelError("llm returned no choices", cost=0.003)
        code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertEqual((code, list(res)), (502, ["error"]))
        self.assertIn("no choices", res["error"])
        self.assertEqual([h["cost_usd"] for h in self.history()], [0.001, 0.002, 0.003, 0.003])
        self.assertIn("error", self.history()[0])

    def test_a_slow_gateway_and_a_missing_setting(self):
        self.model.side_effect = lambda *a, **k: time.sleep(7)
        with mock.patch.object(questions, "DEADLINE", 3.2):
            at = time.monotonic()
            code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertLess(time.monotonic() - at, 6)
        self.assertEqual((code, "no answer in time" in res["error"]), (502, True))
        self.model.side_effect = store.FactoryError("POST https://llm.example.com/v1/chat/completions -> HTTP 500")
        code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertIn("(HTTP 500)", res["error"])
        n = len(self.history())
        store.write(digest.DIGEST_REL, digest.DEFAULT_DIGEST)
        code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertEqual((code, len(self.history())), (503, n))  # no call was made, so none is counted

    def test_a_taken_name_is_refused_before_the_questions(self):
        code, res = self.post({"product": "acme", "idea": "gift cards"})
        self.assertEqual((code, "already exists" in res["error"]), (400, True))
        self.model.assert_not_called()

    def test_an_email_on_the_cut_of_an_update_is_masked(self):
        store.append_line("updates/gift-cards.jsonl", {"at": store.now_iso(), "text": "x " * 193 + "jo.doe@example.com"})
        self.assertNotIn("jo.doe", questions.context("an idea", "acme", store.find_project("gift-cards")))

    def test_limits(self):
        with mock.patch.object(questions, "DAILY_MAX", 1):
            self.assertEqual(self.post({"product": "acme", "idea": "Mobile app"})[0], 200)
            code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertEqual((code, "daily limit" in res["error"]), (429, True))
        store.write(questions.REL, {"history": [{"at": "2020-01-01T00:00:00Z", "cost_usd": 0}] * 60})
        self.assertEqual(self.post({"product": "acme", "idea": "Mobile app"})[0], 200)  # yesterday's calls do not count
        with mock.patch.object(questions, "DEADLINE", 1), store.lock("questions.lock"):
            code, res = self.post({"product": "acme", "idea": "Mobile app"})
        self.assertEqual((code, "another form" in res["error"]), (429, True))

    def test_without_a_key_or_file_names(self):
        self.tree.side_effect = subprocess.TimeoutExpired("gh", 10)
        self.assertEqual(self.post({"project": "gift-cards", "idea": "Send a gift card"})[0], 200)
        with mock.patch.object(secrets, "get_secret", side_effect=store.FactoryError("no secret")):
            self.assertEqual(self.post({"project": "gift-cards", "idea": "Send a gift card"})[0], 503)

    def test_files_name_their_question(self):
        item = uploads.check([{"url": "https://example.com/v", "about": 2}, {"url": "https://example.com/w", "about": 9}])
        self.assertIn("https://example.com/v, for question 2\n- https://example.com/w", uploads.agent_text(item))


if __name__ == "__main__":
    unittest.main()
