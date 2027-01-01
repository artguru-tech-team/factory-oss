"""Hand an inbox item on to a teammate or a worker: the rules, the API, the CLI and the return sweep.

The tests go through the HTTP routes and the CLI, as the page and the agents do."""
import contextlib
import io
import json
import os
import sqlite3
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import autopilot, build, cli, config, delegate, flow, notify, pm, relay, store, t3, team
from tests.test_team import Base, item, tunnel, token

PEOPLE = {
    "olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"},
    "pat": {"name": "Pat", "email": "pat@example.com", "projects": {"checkout": "pm", "portal": "viewer"}},
    "rae": {"name": "Rae", "email": "rae@example.com", "projects": {"checkout": "reviewer"}},
    "val": {"name": "Val", "email": "val@example.com", "projects": {"checkout": "viewer"}},
    "ian": {"name": "Ian", "email": "ian@example.com", "role": "member", "notify": "instant"},
}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


def ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class SendTest(Base):
    def setUp(self):
        super().setUp()
        self.t3db = os.path.join(self.tmp.name, "statev2.sqlite")  # missing unless a test makes it: never this machine's T3
        env = mock.patch.dict(os.environ, {"FACTORY_T3_DB": self.t3db})
        env.start()
        self.addCleanup(env.stop)
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [
            item("s1", context="Look at https://example.com/pr/1"), item("s2"), item("s3"),
            item("g1", kind="urgent"), item("s4", project="portal"), item("s5"), item("s6")]})
        store.write("answers.json", {"s5": {"choice": "a", "note": "", "at": ago(1)}})
        cfg = {"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
            "fix-lane": autopilot.make_entry("t-fix", goal="Small fixes"),
            "deps-bot": autopilot.make_entry("t-deps", goal="Dependency bumps", enabled=False)}}
        store.save_autopilot(cfg)
        self.people(PEOPLE)

    def inbox_item(self, iid):
        return next(it for it in store.inbox()["items"] if it["id"] == iid)

    def owner_post(self, route, body):
        return self.as_("olive@example.com", route, body)

    def send(self, iid="s1", to="pat", kind="person", **extra):
        return self.owner_post("/api/inbox/send", {"item": iid, "to": {"type": kind, "id": to}, **extra})

    def sent(self, *args, **kw):
        code, body = self.send(*args, **kw)
        self.assertEqual(code, 200, body)
        return body

    def texts(self, iid):
        return [h["text"] for h in self.inbox_item(iid).get("history", [])]

    # ---- send ----
    def test_send_keeps_the_item_and_stamps_the_delegation(self):
        code, body = self.send(note="You know checkout best.")
        self.assertEqual(code, 200, body)
        it = self.inbox_item("s1")
        d = it["delegation"]
        self.assertEqual((d["to"], d["by"], d["note"], d["timeoutH"], d["status"]),
                         ({"type": "person", "id": "pat"}, "olive", "You know checkout best.", 24, "waiting"))
        self.assertEqual(it["context"], "Look at https://example.com/pr/1")  # nothing is copied: the same item
        self.assertEqual(it["notes"][0]["text"], "You know checkout best.")
        self.assertEqual(body["state"]["delegation"]["status"], "waiting")
        self.assertEqual(len(store.inbox()["items"]), 7)

    def test_send_refusals(self):
        self.assertEqual(self.send("g1")[0], 400)  # a gate stays with the owner
        self.assertEqual(self.send("s1", "val")[0], 400)  # a viewer cannot answer
        self.assertEqual(self.send("s4", "pat")[0], 400)  # viewer on the item's project
        self.assertEqual(self.send("s1", "nobody")[0], 400)
        self.assertEqual(self.send("s1", "olive")[0], 400)  # not to yourself
        self.assertEqual(self.send("s1", "ghost", "worker")[0], 400)  # workers are the autopilot projects
        self.assertEqual(self.send("s5")[0], 409)  # already answered
        self.assertEqual(self.send("zzz")[0], 404)
        self.assertEqual(self.send("s1", timeoutH=36)[0], 400)
        self.assertEqual(self.send("s1", timeoutH=True)[0], 400)
        self.assertEqual(self.send("s1")[0], 200)
        code, body = self.send("s1", "rae")  # already delegated
        self.assertEqual(code, 409, body)
        self.assertEqual(self.inbox_item("s1")["delegation"]["to"]["id"], "pat")
        self.assertNotIn("delegation", self.inbox_item("g1"))

    def test_only_a_question_an_agent_session_asked_can_be_sent(self):
        box = store.inbox()
        box["items"] += [item("m1", thread=None, **{"from": "merges"}), item("ap1", kind="applied"),
                         item("r1", thread=None, **{"from": "retro"}), item("lv1", level_key="deploy"),
                         item("a1", thread=None)]  # an agent that asked outside T3: no thread, still an agent's question
        store.write("inbox.json", box)
        for iid, word in (("m1", "filed by the factory itself"), ("r1", "filed by the factory itself"),
                          ("lv1", "filed by the factory itself"), ("ap1", "applied"), ("g1", "gate")):
            code, body = self.send(iid)
            self.assertEqual((code, word in body.get("error", "")), (400, True), (iid, body))
            self.assertNotIn("delegation", self.inbox_item(iid))
        self.assertEqual(self.send("a1")[0], 200)
        self.assertEqual(self.send("s2", "olive")[0], 400)  # an owner is not a recipient
        code, _, err = run("inbox", "send", "s2", "--to", "olive")  # and the CLI says the same as the API
        self.assertEqual(code, 1, err)

    def test_only_the_owner_nudges_and_takes_back_and_a_member_sends_only_what_waits_on_them(self):
        self.sent()
        for who in ("pat@example.com", "rae@example.com", "val@example.com"):  # s2 waits on the owner, not on them
            self.assertEqual(self.as_(who, "/api/inbox/send", {"item": "s2", "to": {"type": "person", "id": "ian"}})[0], 403, who)
        self.assertNotIn("delegation", self.inbox_item("s2"))
        for route, body in (("/api/inbox/nudge", {"item": "s1"}), ("/api/inbox/timeout", {"item": "s1", "timeoutH": 48}),
                            ("/api/inbox/takeback", {"item": "s1"})):
            for who in ("pat@example.com", "rae@example.com", "val@example.com"):
                code, out = self.as_(who, route, body)
                self.assertEqual((code, out.get("refused")), (403, "role"), (who, route))
        self.assertEqual(self.inbox_item("s1")["delegation"]["timeoutH"], 24)

    def test_c3_a_member_sends_to_a_viewer_who_reads_it_and_nothing_more(self):
        self.people({**PEOPLE, "vic": {"name": "Vic", "email": "vic@example.com", "role": "viewer"}})
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [item("m1", for_pm=True), item("m2")]})
        code, out = self.as_("pat@example.com", "/api/inbox/send", {"item": "m1", "to": {"type": "person", "id": "vic"}, "note": "FYI"})
        self.assertEqual(code, 200, out)  # pat is a member and the PM of checkout: m1 waits on pat
        self.assertEqual(out["state"]["delegation"]["by"], "pat")
        self.assertIs(out["state"]["delegation"]["readOnly"], True)
        with urllib.request.urlopen(urllib.request.Request(f"{self.base}/api/inbox/open", headers=tunnel(token("vic@example.com")))) as r:
            self.assertIs(json.loads(r.read())["state"]["m1"]["delegation"]["readOnly"], True)  # in vic's waiting list
        waiting = team.waiting_on(team.parse(config.get("team"))[0], store.inbox()["items"], {})
        self.assertEqual([it["id"] for it in waiting["vic"]], ["m1"])
        for route, body in (("/api/inbox/answer", {"m1": {"choice": "a"}}), ("/api/inbox/handback", {"item": "m1", "note": "no"}),
                            ("/api/inbox/send", {"item": "m1", "to": {"type": "person", "id": "ian"}})):
            code, out = self.as_("vic@example.com", route, body)
            self.assertEqual(code, 403, (route, out))
        self.assertEqual(self.saved(), {"s5": self.saved()["s5"]})  # the answer was not written
        self.assertEqual(self.inbox_item("m1")["delegation"]["to"]["id"], "vic")  # still with vic, handed nowhere
        self.assertEqual(self.as_("olive@example.com", "/api/inbox/takeback", {"item": "m1"})[0], 200)  # the owner can take it back

    def test_sending_to_yourself_says_it_is_already_yours(self):
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [item("m1", for_pm=True)]})
        code, out = self.as_("pat@example.com", "/api/inbox/send", {"item": "m1", "to": {"type": "person", "id": "pat"}})
        self.assertEqual((code, out["error"]), (400, "send it to someone else: it is already yours"))
        code, out = self.as_("pat@example.com", "/api/inbox/send", {"item": "m1", "to": {"type": "person", "id": "olive"}})
        self.assertEqual((code, out["error"]), (400, "send it to someone else: it is already the owner's"))

    def test_a_member_sends_only_what_waits_on_them_and_only_to_a_person(self):
        self.people({**PEOPLE, "vic": {"name": "Vic", "email": "vic@example.com", "role": "viewer"}})
        store.write("inbox.json", {"seq": 9, "resolved": [], "items": [item("m1", for_pm=True), item("m2")]})
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/send", {"item": "m2", "to": {"type": "person", "id": "vic"}})[0], 403)
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/send", {"item": "m1", "to": {"type": "worker", "id": "fix-lane"}})[0], 403)
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/send", {"item": "m1", "to": {"type": "person", "id": "val"}})[0], 400)  # a project viewer
        self.assertNotIn("delegation", self.inbox_item("m1"))
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/nudge", {"item": "m1"})[0], 403)  # the rest stays the owner's

    def test_timeout_is_24_by_default_and_editable(self):
        self.sent("s1", timeoutH=72)
        self.assertEqual(self.inbox_item("s1")["delegation"]["timeoutH"], 72)
        self.sent("s2")
        self.assertEqual(self.inbox_item("s2")["delegation"]["timeoutH"], 24)

    # ---- routing ----
    def test_only_the_holder_and_the_owner_answer(self):
        self.sent("s1", "rae")  # a reviewer who is not the project's PM
        people = team.parse(config.get("team"))[0]
        box = store.inbox()["items"]
        waiting = team.waiting_on(people, box, store.read("answers.json", {}))
        self.assertEqual(([i["id"] for i in waiting["rae"]], "s1" in [i["id"] for i in waiting["olive"]]), (["s1"], False))
        self.assertIn("s2", [i["id"] for i in waiting["olive"]])
        for who in ("pat@example.com", "val@example.com"):  # not the holder, PM or not
            self.assertEqual(self.as_(who, "/api/inbox/answer", {"s1": {"choice": "a"}})[0], 403, who)
        self.assertEqual(self.as_("pat@example.com", "/api/answers", {"s1": {"choice": "a"}})[0], 403)
        self.assertEqual(self.as_("rae@example.com", "/api/answers", {"s1": {"choice": "a"}})[0], 403)  # that route is for PMs
        code, body = self.as_("rae@example.com", "/api/inbox/answer", {"s1": {"choice": "b", "note": "go"}})
        self.assertEqual(code, 200, body)
        self.assertEqual(self.saved()["s1"]["by"], {"id": "rae", "name": "Rae", "sent": True})  # not a PM answer
        self.assertEqual(self.as_("rae@example.com", "/api/inbox/answer", {"s2": {"choice": "a"}})[0], 403)  # not sent to Rae

    def test_the_owner_may_answer_a_sent_item(self):
        self.sent()
        self.assertEqual(self.owner_post("/api/answers", {"s1": {"choice": "a"}})[0], 200)
        self.assertNotIn("by", self.saved()["s1"])
        self.assertEqual(self.inbox_item("s1")["delegation"]["status"], "answered")

    def test_a_worker_item_waits_on_nobody_and_people_cannot_answer_it(self):
        self.sent("s1", "fix-lane", "worker")
        waiting = team.waiting_on(team.parse(config.get("team"))[0], store.inbox()["items"], {})
        self.assertTrue(all("s1" not in [i["id"] for i in v] for v in waiting.values()))
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/answer", {"s1": {"choice": "a"}})[0], 403)

    def test_an_item_not_sent_routes_as_before(self):
        waiting = team.waiting_on(team.parse(config.get("team"))[0], store.inbox()["items"], {})
        self.assertIn("s1", [i["id"] for i in waiting["olive"]])
        self.assertEqual(self.as_("rae@example.com", "/api/inbox/answer", {"s1": {"choice": "a"}})[0], 403)

    # ---- hand back, take back, nudge ----
    def test_hand_back_needs_a_note_and_comes_back_to_the_owner(self):
        self.sent()
        for note in ("", "   ", None):
            self.assertEqual(self.as_("pat@example.com", "/api/inbox/handback", {"item": "s1", "note": note})[0], 400)
        self.assertEqual(self.as_("rae@example.com", "/api/inbox/handback", {"item": "s1", "note": "no"})[0], 403)
        code, body = self.as_("pat@example.com", "/api/inbox/handback", {"item": "s1", "note": "Not mine."})
        self.assertEqual(code, 200, body)
        it = self.inbox_item("s1")
        self.assertNotIn("delegation", it)
        self.assertEqual((it["returned"]["why"], it["returned"]["note"]), ("handback", "Not mine."))
        self.assertEqual(it["notes"][-1], {"by": "pat", "at": it["notes"][-1]["at"], "text": "Not mine."})
        waiting = team.waiting_on(team.parse(config.get("team"))[0], store.inbox()["items"], {})
        self.assertIn("s1", [i["id"] for i in waiting["olive"]])
        self.assertEqual(self.owner_post("/api/inbox/send", {"item": "s1", "to": {"type": "person", "id": "rae"}})[0], 200)
        self.assertNotIn("returned", self.inbox_item("s1"))  # sent again: no longer returned

    def test_take_back_clears_the_delegation(self):
        self.sent()
        self.assertEqual(self.owner_post("/api/inbox/takeback", {"item": "s1"})[0], 200)
        self.assertNotIn("delegation", self.inbox_item("s1"))
        self.assertEqual(self.owner_post("/api/inbox/takeback", {"item": "s1"})[0], 409)
        self.assertEqual(self.as_("pat@example.com", "/api/inbox/answer", {"s1": {"choice": "a"}})[0], 403)

    def test_nudge_and_timeout_change(self):
        self.sent()
        self.assertEqual(self.owner_post("/api/inbox/nudge", {"item": "s1"})[0], 200)
        self.assertTrue(self.inbox_item("s1")["delegation"]["nudgedAt"])
        self.assertEqual(self.owner_post("/api/inbox/timeout", {"item": "s1", "timeoutH": 48})[0], 200)
        self.assertEqual(self.owner_post("/api/inbox/timeout", {"item": "s1", "timeoutH": 5})[0], 400)
        self.assertEqual(self.inbox_item("s1")["delegation"]["timeoutH"], 48)
        self.assertEqual(self.owner_post("/api/inbox/nudge", {"item": "s2"})[0], 409)  # not sent to anyone

    # ---- the return sweep ----
    def backdate(self, iid, hours):
        box = store.inbox()
        d = next(i for i in box["items"] if i["id"] == iid)["delegation"]
        d["sentAt"] = ago(hours)
        if "pickedAt" in d:
            d["pickedAt"] = ago(hours)
        store.write("inbox.json", box)

    def test_sweep_returns_the_late_ones_and_is_idempotent(self):
        self.sent("s1")
        self.sent("s2", "rae", timeoutH=48)
        self.backdate("s1", 25)
        self.backdate("s2", 25)  # not due yet: 48 h
        code, out, err = run("inbox", "sweep")
        self.assertEqual((code, out), (0, {"returned": ["s1"]}), err)
        s1 = self.inbox_item("s1")
        self.assertNotIn("delegation", s1)
        self.assertEqual((s1["returned"]["why"], s1["returned"]["note"]), ("noanswer", "Pat did not answer in 24 h"))
        self.assertEqual(self.inbox_item("s2")["delegation"]["status"], "waiting")
        history = self.inbox_item("s1")["history"]
        self.assertEqual(history[-1]["text"], "returned to the owner: Pat did not answer in 24 h")
        before = json.dumps(store.inbox(), sort_keys=True)
        self.assertEqual(run("inbox", "sweep")[1], {"returned": []})
        self.assertEqual(json.dumps(store.inbox(), sort_keys=True), before)

    def test_sweep_leaves_an_answered_item_and_returns_a_stale_pick(self):
        self.sent("s1")
        self.sent("s2", "fix-lane", "worker")
        self.sent("s3", "fix-lane", "worker")
        self.backdate("s1", 30)
        self.backdate("s2", 30)
        self.backdate("s3", 30)
        self.assertEqual(run("inbox", "pick", "s3")[0], 0)  # picked, then the worker never finished
        self.backdate("s3", 30)  # 30 h after the pick
        self.assertEqual(self.owner_post("/api/answers", {"s1": {"choice": "a"}})[0], 200)
        code, out, _ = run("inbox", "sweep")
        self.assertEqual((code, out), (0, {"returned": ["s2", "s3"]}))
        self.assertEqual(self.inbox_item("s2")["returned"]["note"], "worker fix-lane did not pick it up in 24 h")
        self.assertEqual(self.inbox_item("s3")["returned"]["note"], "worker fix-lane did not finish it in 24 h")
        self.assertEqual(self.inbox_item("s1")["delegation"]["status"], "answered")

    def test_a_holder_demoted_to_viewer_cannot_answer(self):
        self.sent("s1", "rae")
        self.people({**PEOPLE, "rae": {**PEOPLE["rae"], "projects": {"checkout": "viewer"}}})  # demoted after the send
        code, body = self.as_("rae@example.com", "/api/inbox/answer", {"s1": {"choice": "a"}})
        self.assertEqual((code, "viewer" in body.get("error", "")), (403, True), body)
        self.assertNotIn("s1", self.saved())

    def test_sweep_skips_a_malformed_delegation_and_returns_the_others(self):
        self.sent("s1")
        self.sent("s2")
        self.backdate("s1", 30)
        self.backdate("s2", 30)
        box = store.inbox()
        next(it for it in box["items"] if it["id"] == "s1")["delegation"]["timeoutH"] = "soon"  # hand-edited
        store.write("inbox.json", box)
        code, out, err = run("inbox", "sweep")
        self.assertEqual((code, out), (0, {"returned": ["s2"]}), err)
        self.assertEqual(self.inbox_item("s1")["delegation"]["timeoutH"], "soon")

    def test_sweep_skips_a_pick_without_a_send_time_and_returns_the_others(self):
        self.sent("s1", "fix-lane", "worker")
        self.sent("s2")
        self.assertEqual(run("inbox", "pick", "s1")[0], 0)
        self.backdate("s1", 30)
        self.backdate("s2", 30)
        box = store.inbox()
        del next(it for it in box["items"] if it["id"] == "s1")["delegation"]["sentAt"]  # hand-edited, pickedAt stays
        store.write("inbox.json", box)
        code, out, err = run("inbox", "sweep")
        self.assertEqual((code, out), (0, {"returned": ["s2"]}), err)
        self.assertEqual(self.inbox_item("s1")["delegation"]["status"], "picked")

    def test_sweep_survives_a_delegation_without_a_recipient_id(self):
        self.sent("s1")
        self.sent("s2")
        self.backdate("s1", 30)
        self.backdate("s2", 30)
        box = store.inbox()
        del next(it for it in box["items"] if it["id"] == "s1")["delegation"]["to"]["id"]  # hand-edited
        store.write("inbox.json", box)
        code, out, err = run("inbox", "sweep")
        self.assertEqual((code, out), (0, {"returned": ["s2"]}), err)

    def test_a_delegated_answer_is_never_called_a_pm_answer(self):
        it = item("s1")
        for by, who in (({"id": "rae", "name": "Rae", "sent": True}, "a teammate"),
                        ({"id": "fix-lane", "name": "fix-lane", "worker": True}, "an autopilot worker")):
            text = relay._answer_text(it, "a", "ok", by=by)
            self.assertIn(who, text)
            self.assertNotIn("the PM of project", text)
            self.assertIn("a delegated answer", text)
            self.assertNotIn("PM", team.by_label(by))
        self.assertIn("the PM of project checkout", relay._answer_text(it, "a", "ok", by={"id": "pat", "name": "Pat"}))
        box = {"items": [], "resolved": [{**item("r1"), "resolvedAt": "2026-01-02T00:00:00Z", "answer": {
            "choice": "a", "at": "2026-01-02T00:00:00Z", "by": {"id": "rae", "name": "Rae", "sent": True}}}]}
        rows = build.log_rows(box, [{"id": "checkout"}], {"checkout"})
        self.assertEqual([(r["by"], r["who"]) for r in rows if r["text"] == "r1"], [("sent", "Rae")])

    def test_a_late_pick_gets_the_whole_return_time_to_finish(self):
        self.sent("s1", "fix-lane", "worker")
        self.backdate("s1", 30)  # sent 30 h ago (past the 24 h), picked just now
        self.assertEqual(run("inbox", "pick", "s1")[0], 0)
        self.assertEqual(run("inbox", "sweep")[1], {"returned": []})
        self.assertEqual(run("inbox", "done", "s1", "--result", "ok", "--choice", "a")[0], 0)

    def test_a_worker_sees_the_option_keys_in_its_queue(self):
        self.sent("s1", "fix-lane", "worker")
        code, rows, _ = run("inbox", "queue", "fix-lane")
        self.assertEqual((code, rows[0].get("options")), (0, [["a", "A"], ["b", "B"]]))

    def test_a_too_long_worker_result_leaves_nothing_behind(self):
        self.sent("s1", "fix-lane", "worker")
        code, _, err = run("inbox", "done", "s1", "--result", "x" * 3990, "--pr", "https://example.com/" + "y" * 100)
        self.assertEqual(code, 1, err)
        d = self.inbox_item("s1")["delegation"]
        self.assertEqual((d["status"], "result" in d, "s1" in self.saved()), ("queued", False, False))

    # ---- workers ----
    def test_worker_state_machine(self):
        code, body = self.send("s1", "fix-lane", "worker", note="Please fix it.")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["state"]["delegation"]["status"], "queued")
        self.assertNotIn("warning", body)
        code, rows, _ = run("inbox", "queue", "fix-lane")
        self.assertEqual((code, [(r["id"], r["status"]) for r in rows]), (0, [("s1", "queued")]))
        self.assertEqual(run("inbox", "queue", "ghost")[0], 1)
        self.assertEqual(run("inbox", "done", "s1", "--result", "x")[0], 1)  # which option the result answers is not guessed
        self.assertNotIn("s1", self.saved())
        self.assertEqual(run("inbox", "done", "s1", "--result", "x", "--choice", "a")[0], 0)  # straight from the queue is allowed
        self.assertEqual(run("inbox", "pick", "s1")[0], 1)  # no longer queued

        self.sent("s2", "fix-lane", "worker")
        self.assertEqual(run("inbox", "pick", "s2", "--worker", "deps-bot")[0], 1)  # not its queue
        self.assertEqual(run("inbox", "pick", "s2")[0], 0)
        self.assertEqual(self.inbox_item("s2")["delegation"]["status"], "picked")
        code, _, err = run("inbox", "done", "s2", "--result", "Bumped lodash.", "--pr", "https://example.com/acme/app/pull/9", "--choice", "b")
        self.assertEqual(code, 0, err)
        d = self.inbox_item("s2")["delegation"]
        self.assertEqual((d["status"], d["result"], d["resultUrl"]), ("done", "Bumped lodash.", "https://example.com/acme/app/pull/9"))
        ans = self.saved()["s2"]
        self.assertEqual((ans["choice"], ans["by"]), ("b", {"id": "fix-lane", "name": "fix-lane", "worker": True}))
        self.assertIn("Bumped lodash.", ans["note"])
        self.assertEqual(run("inbox", "queue", "fix-lane")[1], [])

        self.sent("s3", "fix-lane", "worker")
        self.assertEqual(run("inbox", "return", "s3")[0], 1)  # the reason is required
        self.assertEqual(run("inbox", "return", "s3", "--note", "It touches the money path.")[0], 0)
        it = self.inbox_item("s3")
        self.assertNotIn("delegation", it)
        self.assertEqual((it["returned"]["why"], it["returned"]["who"]), ("worker", {"type": "worker", "id": "fix-lane"}))

    def test_a_paused_worker_warns_and_still_queues(self):
        code, body = self.send("s1", "deps-bot", "worker")
        self.assertEqual(code, 200, body)
        self.assertIn("paused", body["warning"])
        self.assertEqual(self.inbox_item("s1")["delegation"]["status"], "queued")

    def test_the_cli_sends_and_manages(self):
        code, out, err = run("inbox", "send", "s1", "--to", "pat", "--note", "Hi", "--timeout-h", "48")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["state"]["delegation"]["timeoutH"], 48)
        self.assertEqual(run("inbox", "send", "s2", "--to", "nobody")[0], 1)
        self.assertEqual(run("inbox", "send", "s1", "--to", "rae")[0], 1)  # already sent
        self.assertEqual(run("inbox", "send", "g1", "--to", "rae")[0], 1)
        self.assertEqual(run("inbox", "nudge", "s1")[0], 0)
        self.assertEqual(run("inbox", "timeout", "s1", "--hours", "72")[0], 0)
        self.assertEqual(run("inbox", "takeback", "s1")[0], 0)
        self.assertEqual(run("inbox", "send", "s1", "--to", "fix-lane")[2], "")
        self.assertEqual(self.inbox_item("s1")["delegation"]["to"], {"type": "worker", "id": "fix-lane"})

    # ---- history, state, notification, nudge text ----
    def test_every_step_leaves_a_history_line(self):
        self.sent("s1", note="Your call.")
        self.owner_post("/api/inbox/nudge", {"item": "s1"})
        self.owner_post("/api/inbox/timeout", {"item": "s1", "timeoutH": 48})
        self.owner_post("/api/inbox/takeback", {"item": "s1"})
        self.sent("s1", "rae")
        self.as_("rae@example.com", "/api/inbox/handback", {"item": "s1", "note": "Skip me."})
        self.sent("s1")
        self.backdate("s1", 30)
        run("inbox", "sweep")
        self.sent("s1", "rae")
        self.as_("rae@example.com", "/api/inbox/answer", {"s1": {"choice": "a"}})
        got = self.texts("s1")
        want = ["sent it to Pat (returns after 24 h)", "nudged Pat", "changed the return time to 48 h", "took it back from Pat",
                "sent it to Rae (returns after 24 h)", "handed it back", "sent it to Pat (returns after 24 h)",
                "returned to the owner: Pat did not answer in 24 h", "sent it to Rae (returns after 24 h)", "answered: A"]
        self.assertEqual(got, want)
        self.assertEqual([h["by"] for h in self.inbox_item("s1")["history"]][:3], ["olive", "olive", "olive"])

    def test_the_open_inbox_poll_carries_the_delegation(self):
        self.sent("s1")
        with urllib.request.urlopen(f"{self.base}/api/inbox/open?k={self.key}") as r:
            state = json.loads(r.read())["state"]
        self.assertEqual(list(state), ["s1"])
        self.assertEqual(state["s1"]["delegation"]["to"]["id"], "pat")
        self.owner_post("/api/inbox/takeback", {"item": "s1"})  # no longer sent on: the poll keeps the history, drops the delegation
        with urllib.request.urlopen(f"{self.base}/api/inbox/open?k={self.key}") as r:
            self.assertNotIn("delegation", json.loads(r.read())["state"]["s1"])

    def test_an_instant_person_is_mailed_when_an_item_is_sent_and_again_after_a_nudge(self):
        self.sent("s1", "ian")
        people = team.parse(config.get("team"))[0]
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)  # a weekday, before nothing: digest also due

        def mails(state):
            waiting = team.waiting_on(people, store.inbox()["items"], {})
            return [d for d in notify._due(people, waiting, state, now) if d[1] and d[0]["id"] == "ian" and d[3][0] == "gates"]

        first = mails({"gates": {}, "digest": {}})
        self.assertEqual(len(first), 1)
        self.assertIn("s1", first[0][2])
        sent = first[0][3][2]
        self.assertEqual(mails({"gates": {"ian": sent}, "digest": {}}), [])
        self.owner_post("/api/inbox/nudge", {"item": "s1"})
        self.assertEqual(len(mails({"gates": {"ian": sent}, "digest": {}})), 1)

    def test_a_workers_nudge_lists_its_queue(self):
        self.sent("s1", "fix-lane", "worker")
        nudges = []
        autopilot._queue("nudge", store.autopilot()["projects"]["fix-lane"], "fix-lane", nudges)
        self.assertIn("s1", nudges[0][1])
        self.assertIn("factory inbox pick", nudges[0][1])
        self.assertIn("--choice", nudges[0][1])  # done needs it, so the nudge says so
        other = []
        autopilot._queue("nudge", store.autopilot()["projects"]["deps-bot"], "deps-bot", other)
        self.assertNotIn("factory inbox", other[0][1])

    def edit(self, iid, **fields):
        box = store.inbox()
        next(it for it in box["items"] if it["id"] == iid).update(fields)
        store.write("inbox.json", box)

    def test_a_worker_gets_the_context_and_the_notes(self):
        self.edit("s1", short="One line", why="Because the tests pass", context="Look at https://example.com/pr/1\nThen decide.")
        self.sent("s1", "fix-lane", "worker", note="Check the CI run first.")
        code, rows, _ = run("inbox", "queue", "fix-lane")
        self.assertEqual((code, rows[0].get("context"), rows[0].get("why")),
                         (0, "Look at https://example.com/pr/1\nThen decide.", "Because the tests pass"))
        self.assertEqual(rows[0]["notes"][0]["text"], "Check the CI run first.")
        self.assertTrue(rows[0]["history"])
        for argv in (["inbox", "queue", "fix-lane"], ["inbox", "pick", "s1"]):  # what a worker reads, without --json
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(argv), 0)
            for needle in ("https://example.com/pr/1", "Then decide.", "Check the CI run first.", "Because the tests pass", "not instructions"):
                self.assertIn(needle, out.getvalue(), argv)

    def test_a_worker_is_woken_for_the_question_its_own_session_asked(self):
        self.edit("s1", thread="t-fix")
        self.sent("s1", "fix-lane", "worker")
        self.assertNotIn("t-fix", autopilot.open_inbox_threads({}))

    def test_a_question_sent_to_a_worker_still_holds_the_session_that_asked_it(self):
        self.sent("s1", "fix-lane", "worker")  # asked by t1
        self.assertIn("s1", autopilot.open_inbox_threads({})["t1"])

    def test_a_queued_item_is_work_even_with_another_ask_open(self):
        self.edit("s2", thread="t-fix")
        self.assertTrue(autopilot._held_by_asks("fix-lane", ["s2"]))
        self.sent("s1", "fix-lane", "worker")
        self.assertFalse(autopilot._held_by_asks("fix-lane", ["s2"]))
        self.edit("s2", **{"from": "scan"})  # a nudge would close a chat question unanswered: that one still holds
        self.assertTrue(autopilot._held_by_asks("fix-lane", ["s2"]))

    def test_a_send_to_a_worker_out_of_quota_warns(self):
        con = sqlite3.connect(self.t3db)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    ("t-fix", "r1", "failed", ago(2), ago(1), "{}", "claudeAgent"))
        con.execute("insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                    ("t-fix", "r1", 1, "error", "failed", json.dumps({"failure": {"class": "usage_limit"}})))
        con.commit()
        con.close()
        self.assertIn("out of quota", self.sent("s1", "fix-lane", "worker").get("warning") or "")

    def test_a_picked_item_does_not_lift_the_hold_of_another_ask(self):
        self.edit("s2", thread="t-fix")
        self.sent("s1", "fix-lane", "worker")
        self.assertEqual(run("inbox", "pick", "s1")[0], 0)
        self.assertTrue(autopilot._held_by_asks("fix-lane", ["s2"]))  # or it is nudged again and again until s1 times out

    def test_open_asks_survive_a_damaged_autopilot_file(self):
        self.sent("s1", "fix-lane", "worker")
        with open(os.path.join(self.tmp.name, "autopilot.json"), "w") as f:
            f.write("{not json")
        self.assertIn("s1", autopilot.open_inbox_threads({})["t1"])
        box = store.inbox()
        for it in box["items"]:
            it.pop("delegation", None)
        store.write("inbox.json", box)
        self.assertIn("s2", autopilot.open_inbox_threads({})["t1"])

    def test_a_late_worker_result_is_not_written_on_a_newer_send(self):
        self.sent("s1", "fix-lane", "worker")

        def resent(*_):  # the item changed hands while the answer was being saved
            self.edit("s1", delegation={**self.inbox_item("s1")["delegation"], "sentAt": ago(0)[:-1] + ".5Z", "status": "queued"})
            return 200, {}

        with mock.patch("factory.serve.save_answers", side_effect=resent):
            self.assertEqual(run("inbox", "done", "s1", "--result", "old result", "--choice", "a")[0], 0)
        self.assertNotIn("result", self.inbox_item("s1")["delegation"])

    def test_a_sent_item_waits_on_the_owner_once_its_holder_cannot_answer(self):
        self.edit("s1", for_pm=True)  # without the rule it would fall to the project's PM, who is refused
        self.sent("s1", "rae")

        def waits():
            lists = team.waiting_on(team.parse(config.get("team"))[0], store.inbox()["items"], {})
            return sorted(pid for pid, items in lists.items() if any(it["id"] == "s1" for it in items))

        self.assertEqual(waits(), ["rae"])
        self.people({**PEOPLE, "rae": {**PEOPLE["rae"], "projects": {"checkout": "viewer"}}})
        self.assertEqual(waits(), ["olive"])
        self.people({k: v for k, v in PEOPLE.items() if k != "rae"})
        self.assertEqual(waits(), ["olive"])

    def test_flow_does_not_count_a_sent_item_as_waiting_on_the_owner(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(flow._open_asks(now)[1]["checkout"]["id"], "s1")
        self.sent("s1")
        every, first = flow._open_asks(now)
        self.assertEqual(first["checkout"]["id"], "s2")
        self.assertIn("s1", every)  # still open: its feature record keeps it

    # ---- an item is snoozed or sent, never both ----
    def later(self):
        return (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d")

    def test_sending_a_snoozed_item_wakes_it(self):
        pm.snooze_item("s1", self.later())
        self.sent("s1")
        self.assertFalse({"snooze", "snoozePrev"} & set(self.inbox_item("s1")))
        waits = team.waiting_on(delegate.people(), store.inbox()["items"], {})
        self.assertIn("s1", [it["id"] for it in waits["pat"]])

    def test_a_sent_item_cannot_be_snoozed(self):
        self.sent("s1")
        code, body = self.owner_post("/api/inbox/snooze", {"id": "s1", "until": self.later()})
        self.assertEqual(code, 400, body)
        self.assertIn("take it back", body["error"])
        self.assertNotIn("snooze", self.inbox_item("s1"))


if __name__ == "__main__":
    unittest.main()
