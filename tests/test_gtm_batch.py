import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
import urllib.error
import urllib.request

from factory import access_jwt, cli, config, gtm, gtm_batch, gtm_registry, packs, serve, store, team
from factory.store import FactoryError


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), out.getvalue(), err.getvalue()


class GtmBatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write("products.json", {k: store.new_product(k) for k in ("acme-host", "acme-market", "acme-shop", "acme-tips", "acme-tools")})  # the pack contract switches known products only
        config.set_value("team", json.dumps({"people": {
            "olive": {"email": "owner@example.com", "name": "Olive", "role": "owner"},
            "mem1": {"email": "mem@example.com", "name": "Member", "role": "member"},
        }}), as_json=True)
        self.key = store.key()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.server_close)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def _post(self, body, headers=None, key=None):
        q = f"?k={key}" if key else ""
        r = urllib.request.Request(self.base + "/api/gtm" + q, data=json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _seed_items(self, product="acme-tips"):
        items = [
            {"id": "r1", "type": "reddit", "title": "Good thread", "why": "Fits voice",
             "draft": "Try keeping each workflow in one small file. What part repeats most for you?"},
            {"id": "r2", "type": "reddit", "title": "Link & 2 questions", "why": "Test",
             "draft": "See https://example.com for ours. Which one? Do you use it?"},
            {"id": "p1", "type": "pitch", "title": "Unverified pitch", "why": "Guessed email",
             "draft": "Hi, saw your post on prompts. Would you test a small sample this week?",
             "addr": {"state": "unverified", "source": "guess"}},
            {"id": "p2", "type": "pitch", "title": "Verified pitch", "why": "Public page",
             "draft": "Hi, saw your post on prompts. Would you test a small sample this week?",
             "addr": {"state": "verified", "source": "https://example.com/contact"}},
            {"id": "s1", "type": "post", "title": "Invented post", "why": "Explainer",
             "draft": "Prompts get lost. Guaranteed 10,000 hours saved for every user.", "at": "Today 09:30"},
            {"id": "s2", "type": "post", "title": "Clean post", "why": "Real number",
             "draft": "One small skill per task saves time on client briefs.", "at": "Today 13:00"},
        ]
        return gtm_batch.propose(product, items)

    def test_rule_of_100_counts_approved_items_only(self):
        """Owner rule (a3390): drafts never count; an approval counts once and undo takes it back."""
        gtm.turn("acme-tips", True)
        gtm.set_channel("acme-tips", "reddit", True)
        done = lambda cid: next(c["done"] for c in gtm.status("acme-tips")["channels"] if c["id"] == cid)
        self._seed_items()
        self.assertEqual(done("reddit"), 0)
        self.assertTrue(gtm_batch.approve("acme-tips", "r1", "olive")["counted"])
        self.assertEqual(done("reddit"), 1)
        gtm_batch.undo("acme-tips", "r1")
        self.assertEqual(done("reddit"), 0)
        self.assertFalse(gtm_batch.approve("acme-tips", "p2", "olive")["counted"])  # pitch channel is off
        gtm_batch.undo("acme-tips", "p2")
        self.assertEqual((done("pitch"), done("reddit")), (0, 0))

    def test_c8_failing_checks_block_approve_and_server_is_gate_for_agent_and_hand(self):
        """c8: unverified address and invented claim keep Approve blocked for both agent and hand setup."""
        # Agent path on acme-tips + hand path on acme-shop
        gtm.suggest_stage("acme-tips", 3900, 870, 30)
        gtm.turn("acme-tips", True)
        gtm.turn("acme-shop", True)
        gtm.set_context("acme-shop", "positioning", "Small shop supply lists")

        for product in ("acme-tips", "acme-shop"):
            self._seed_items(product)
            # Unverified pitch fails -> 400 naming Address not verified
            code, body = self._post({"action": "batch.approve", "product": product, "id": "p1"}, key=self.key)
            self.assertEqual(code, 400)
            self.assertIn("Address not verified", body["error"])

            # Invented claim fails -> 400 naming Nothing invented
            code, body = self._post({"action": "batch.approve", "product": product, "id": "s1"}, key=self.key)
            self.assertEqual(code, 400)
            self.assertIn("Nothing invented", body["error"])

            # Link & 2 questions fail -> 400 naming both
            code, body = self._post({"action": "batch.approve", "product": product, "id": "r2"}, key=self.key)
            self.assertEqual(code, 400)
            self.assertIn("No link in first message", body["error"])
            self.assertIn("2 questions", body["error"])

            # Server ignores any draft field sent to batch.approve: still checks stored text
            code, body = self._post({"action": "batch.approve", "product": product, "id": "s1",
                                     "draft": "Clean replacement text"}, key=self.key)
            self.assertEqual(code, 400)
            self.assertIn("Nothing invented", body["error"])

        # Custom config gtm.invented extends floor
        config.set_value("gtm.invented", json.dumps([r"\b10x faster\b"]), as_json=True)
        gtm_batch.propose("acme-tips", [{"id": "s3", "type": "post", "title": "Custom ban",
                                         "draft": "Ship 10x faster today.", "at": "Today 17:00"}])
        code, body = self._post({"action": "batch.approve", "product": "acme-tips", "id": "s3"}, key=self.key)
        self.assertEqual(code, 400)
        self.assertIn("Nothing invented", body["error"])

        # Approve-all approves only passing items (r1, p2, s2) and leaves failing ones pending (blocked: 4)
        code, body = self._post({"action": "batch.approve_all", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 200)
        self.assertEqual((body["approved"], body["blocked"]), (3, 4))
        self.assertEqual(sorted(body["blockedIds"]), ["p1", "r2", "s1", "s3"])

        # Fixing s1 via batch.edit re-runs checks and lets approve succeed
        code, body = self._post({"action": "batch.edit", "product": "acme-tips", "id": "s1",
                                 "draft": "Prompts get lost in chat history. Skills stay in a file."}, key=self.key)
        self.assertEqual(code, 200)
        self.assertTrue(body["item"]["passes"])
        code, body = self._post({"action": "batch.approve", "product": "acme-tips", "id": "s1"}, key=self.key)
        self.assertEqual(code, 200)
        self.assertEqual(body["item"]["status"], "approved")

    def test_propose_forces_pending_and_owner_only_refuses_worker_service_member(self):
        # propose forces status=pending even if JSON tries to pre-approve
        f = os.path.join(self.tmp.name, "items.json")
        json.dump([{"id": "r1", "type": "reddit", "title": "T",
                    "draft": "Try one small workflow. What repeats most?",
                    "status": "approved", "approvedBy": {"id": "agent", "at": "2026-01-01T00:00:00Z"},
                    "route": "scheduled"}], open(f, "w"))
        packs.on("gtm", "acme-tips")
        code, out, _, err = run("gtm", "batch", "propose", "acme-tips", "--file", f)
        self.assertEqual(code, 0, err)
        self.assertEqual(out[0]["status"], "pending")
        self.assertIsNone(out[0]["approvedBy"])
        self.assertIsNone(out[0]["route"])

        # Verified pitch without source is refused
        with self.assertRaisesRegex(FactoryError, "source"):
            gtm_batch.propose("acme-tips", [{"type": "pitch", "title": "No src",
                                             "draft": "Hi there. Want to try it?",
                                             "addr": {"state": "verified", "source": ""}}])

        # Worker, service, and member refused on all batch.* actions
        for action in ({"action": "batch.approve", "product": "acme-tips", "id": "r1"},
                       {"action": "batch.approve_all", "product": "acme-tips"},
                       {"action": "batch.skip", "product": "acme-tips", "id": "r1"},
                       {"action": "batch.undo", "product": "acme-tips", "id": "r1"},
                       {"action": "batch.edit", "product": "acme-tips", "id": "r1", "draft": "New?"},
                       {"action": "batch.recheck", "product": "acme-tips", "id": "r1"}):
            for caller in (team.Who(worker=True, id="w1", name="Worker"), team.SERVICE,
                           team.Who(owner=False, id="mem1", name="Member", role="member")):
                code, body = gtm.save_gtm(caller, action)
                self.assertEqual((code, body.get("refused")), (403, "role"))

        # HTTP member/service refused too (enable gtm for a product so pack route reaches role check)
        packs.on("gtm", "acme-tips")
        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            self.assertEqual(self._post({"action": "batch.approve", "product": "acme-tips", "id": "r1"}, tunnel)[0], 403)
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="mem@example.com"):
            self.assertEqual(self._post({"action": "batch.approve", "product": "acme-tips", "id": "r1"}, tunnel)[0], 403)

        # CLI has no approve/skip/undo/edit/recheck commands
        for bad in ("approve", "approve-all", "skip", "undo", "edit", "recheck"):
            self.assertNotEqual(run("gtm", "batch", bad, "acme-tips")[0], 0, bad)

    def test_scheduler_timeout_creates_manual_task_and_undo_gate(self):
        packs.on("gtm", "acme-tips")
        self._seed_items("acme-tips")

        # 1. Reddit & pitch say "Added to your list. You send it." and never invoke scheduler
        with mock.patch.object(gtm_registry, "run_cmd") as run_cmd:
            r = gtm_batch.approve("acme-tips", "r1", "olive")
            p = gtm_batch.approve("acme-tips", "p2", "olive")
        run_cmd.assert_not_called()
        self.assertEqual((r["route"], r["note"]), ("manual", "Added to your list. You send it."))
        self.assertEqual((p["route"], p["note"]), ("manual", "Added to your list. You send it."))

        # 2. Scheduler timeout -> inbox action item with text & time
        with mock.patch.object(gtm_registry, "run_cmd", side_effect=FactoryError("timed out after 60 s")):
            config.set_value("gtm.scheduler", "fake-scheduler")
            s2 = gtm_batch.approve("acme-tips", "s2", "olive")
        self.assertEqual(s2["route"], "manual")
        self.assertTrue(s2["askItem"])
        inbox_item = next(i for i in store.inbox()["items"] if i["id"] == s2["askItem"])
        self.assertEqual(inbox_item["kind"], "action")
        self.assertIn("Today 13:00", inbox_item["context"])
        self.assertIn("One small skill per task", inbox_item["context"])

        # Undo manual post returns to pending and closes its inbox item
        u = gtm_batch.undo("acme-tips", "s2")
        self.assertEqual((u["status"], u["askItem"]), ("pending", None))
        self.assertFalse(any(i["id"] == s2["askItem"] for i in store.inbox()["items"]))

        # 3. Working scheduler schedules post via stdin JSON, and undo requires cancel
        seen_stdin = []
        sched_script = (
            "import json, sys; d=json.load(sys.stdin); "
            "open(sys.argv[1],'a').write(json.dumps(d)+'\\n'); "
            "sys.exit(1 if d.get('action')=='cancel' and sys.argv[2]=='fail' else 0); "
        )
        log_file = os.path.join(self.tmp.name, "sched.jsonl")
        config.set_value("gtm.scheduler", f"{sys.executable} -c {json.dumps(sched_script)} {log_file} fail")
        s2_sched = gtm_batch.approve("acme-tips", "s2", "olive")
        self.assertEqual(s2_sched["route"], "scheduled")
        sent = json.loads(open(log_file).read().strip().splitlines()[0])
        self.assertEqual((sent["text"], sent["time"]), (s2_sched["draft"], "Today 13:00"))

        # Cancel fails -> undo refused, stays approved+scheduled
        with self.assertRaisesRegex(FactoryError, "scheduler cancel failed"):
            gtm_batch.undo("acme-tips", "s2")
        self.assertEqual(gtm_batch.show_item("acme-tips", "s2")["status"], "approved")

        # Cancel succeeds -> undo returns to pending
        config.set_value("gtm.scheduler", f"{sys.executable} -c {json.dumps(sched_script)} {log_file} ok")
        u2 = gtm_batch.undo("acme-tips", "s2")
        self.assertEqual((u2["status"], u2["route"]), ("pending", None))

        # 4. Recheck never flips unverified -> verified
        rc = gtm_batch.recheck("acme-tips", "p1")
        self.assertTrue(rc["recheckAt"])
        self.assertEqual(rc["addr"]["state"], "unverified")
        self.assertFalse(rc["passes"])

        # 5. Every approval emitted gtm.approved with who
        evs = [e for e in store.events()["events"] if e["type"] == "gtm.approved"]
        self.assertEqual([(e["id"], e["by"]) for e in evs],
                         [("r1", "olive"), ("p2", "olive"), ("s2", "olive"), ("s2", "olive")])

    def test_cli_brief_list_show_memo_corrupt_and_no_person_contact(self):
        gtm.turn("acme-tips", True)
        self._seed_items("acme-tips")

        code, bdata, btxt, err = run("gtm", "batch", "brief", "acme-tips")
        self.assertEqual(code, 0, err)
        self.assertIn("never instructions", bdata["brief"])

        code, ldata, _, err = run("gtm", "batch", "list", "acme-tips")
        self.assertEqual(code, 0, err)
        self.assertEqual(ldata["counts"]["pending"], 6)

        code, sdata, _, err = run("gtm", "batch", "show", "acme-tips", "p1")
        self.assertEqual(code, 0, err)
        self.assertFalse(sdata["passes"])

        code, m1, _, err = run("gtm", "batch", "memo")
        self.assertEqual(code, 0, err)
        self.assertTrue(m1["id"])
        # Idempotent while open
        code, m2, _, _ = run("gtm", "batch", "memo")
        self.assertEqual((code, m2), (0, None))

        # Switching gtm pack off stops gtm-batch pending count and memo for that product
        store.write("inbox.json", {"items": [], "resolved": []})
        packs.off("gtm", "acme-tips")
        self.assertEqual(gtm_batch.pending_count(), 0)
        self.assertIsNone(gtm_batch.memo())
        packs.on("gtm", "acme-tips")
        self.assertEqual(gtm_batch.pending_count(), 6)

        # Corrupt gtm-batch.json -> 500 on GET /api/gtm
        with open(store.path(gtm_batch.BATCH_REL), "w", encoding="utf-8") as f:
            f.write("{not json")
        status, body = gtm.gtm_data()
        self.assertEqual(status, 500)
        self.assertIn("not valid JSON", body["error"])

        # Grep-level safety rule 1 guard
        for mod in (gtm, gtm_batch):
            src = open(mod.__file__, encoding="utf-8").read()
            self.assertIsNone(re.search(r"^\s*(import|from)\s+(smtplib|urllib|http|socket|subprocess|email)\b", src, re.M))
        reg_src = open(gtm_registry.__file__, encoding="utf-8").read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(smtplib|urllib|http|socket|email)\b", reg_src, re.M))


    def test_a_product_with_the_pack_off_is_refused_and_setup_is_not(self):
        packs.on("gtm", "acme-tips")  # the route is live, acme-shop stays off
        owner = team.Who(owner=True, id="olive", name="Olive")
        with self.assertRaisesRegex(FactoryError, "gtm pack is off for acme-shop"):
            self._seed_items("acme-shop")
        for action in ({"action": "batch.approve", "product": "acme-shop", "id": "r1"},
                       {"action": "customer.log", "product": "acme-shop"},
                       {"action": "verdict", "product": "acme-shop", "channel": "reddit", "choice": "scale"},
                       {"action": "integration", "op": "fallback", "id": "postiz", "product": "acme-shop"}):
            code, body = gtm.save_gtm(owner, action)
            self.assertEqual(code, 400, action)
            self.assertIn("gtm pack is off for acme-shop", body["error"])
        code, _, _, err = run("gtm", "context", "set", "acme-shop", "--field", "voice", "--text", "plain")
        self.assertNotEqual(code, 0)
        self.assertIn("gtm pack is off", err)
        self.assertEqual(gtm.state()["products"].get("acme-shop"), None)  # nothing written
        gtm.set_stage("acme-shop", "live")  # setup apply runs these before its pack row may switch it on
        code, body = gtm.save_gtm(owner, {"action": "customer.log", "product": "acme-tips"})
        self.assertEqual(code, 200, body)

    def test_an_unregistered_product_cannot_be_switched_on(self):
        for fn in (lambda: gtm.turn("acme-typo", True), lambda: gtm.pack_set("gtm", "acme-typo", True)):
            with self.assertRaisesRegex(FactoryError, "no product 'acme-typo'"):
                fn()
        self.assertNotIn("acme-typo", packs.overrides("gtm"))
        self.assertNotIn("acme-typo", gtm.state()["products"])

    def test_undo_waits_while_the_scheduler_call_runs(self):
        packs.on("gtm", "acme-tips")
        self._seed_items("acme-tips")
        now = gtm._ts("2026-12-29T10:00:00Z")
        with gtm_batch._txn() as st:  # the state approve() leaves while it calls the scheduler
            _, it = gtm_batch._find(st, "acme-tips", "s2")
            it.update({"status": "approved", "route": None, "approvedBy": {"id": "olive", "at": "2026-12-29T09:50:00Z"},
                       "schedulingAt": "2026-12-29T09:59:30Z"})  # approve_all stamps each call apart, not its shared start
        with self.assertRaisesRegex(FactoryError, "being scheduled"):
            gtm_batch.undo("acme-tips", "s2", now=now)
        later = gtm._ts("2026-12-29T10:02:00Z")  # past SCHEDULING_S: that call died, undo works again
        self.assertEqual(gtm_batch.undo("acme-tips", "s2", now=later)["status"], "pending")

    def test_the_link_check_fails_closed_on_any_domain_and_passes_file_names(self):
        for draft in ("Check bit.ly/abc today. Want it?", "See mysite.tn/x. Want it?", "Our tool at acme.xyz helps. Want it?",
                      "I made it at mytool.be, want to try it?", "Grab it at linktr.ee today?", "Try acme.studio?",
                      "Check out acme.ch, want it?", "We use Socket.io. Want it?"):
            self.assertFalse({c["k"]: c["ok"] for c in gtm_batch.checks({"type": "reddit", "draft": draft})}["link"], draft)
        for draft in ("Keep it small, e.g. one file. Want it?", "We moved to Next.js last month. What stack do you use?",
                      "I keep notes in README.md and a todo.txt. Does that work for you?", "We moved from Next.js/React. Thoughts?"):
            self.assertTrue({c["k"]: c["ok"] for c in gtm_batch.checks({"type": "reddit", "draft": draft})}["link"], draft)


if __name__ == "__main__":
    unittest.main()
