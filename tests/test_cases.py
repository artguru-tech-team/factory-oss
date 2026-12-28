import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from factory import build, cases, cli, config, feature, release, review, serve, store
from factory.store import FactoryError

SHA = "a" * 40


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run_cli("--json", *argv)
    return code, (json.loads(out) if code == 0 and out.strip() else None), err


def sample_cases(n=5, manual_last=False):
    items = []
    for i in range(1, n + 1):
        items.append({
            "text": f"Given state {i}, when action {i} runs, then outcome {i} holds.",
            "manual": bool(manual_last and i == n),
        })
    return items


class AcceptanceCasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {
                "FACTORY_HOME": self.tmp.name,
                "FACTORY_T3_DB": os.path.join(self.tmp.name, "no-t3.sqlite"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        config.set_value("proto.gate", "false", as_json=True)

        self.ok("product", "set", "app", "--name", "App", "--repo", "acme/app")
        self.ok("project", "add", "p1", "--product", "app", "--kind", "build", "--name", "Core")

    def ok(self, *argv):
        code, obj, err = run_json(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, out, err = run_json(*argv)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, None)
        return err

    def _owner_says(self, ask, choice):
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_answers({ask: {"choice": choice, "note": ""}})
        self.assertEqual(code, 200, body)

    def _write_json(self, name, data):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return p

    def _add_proto(self, feature_name="Pay link", thread=None):
        html = os.path.join(self.tmp.name, "proto.html")
        with open(html, "w", encoding="utf-8") as f:
            f.write("<!doctype html><p>proto</p>")
        argv = ["proto", "add", "--product", "app", "--project", "p1", "--feature", feature_name, "--file", html]
        if thread:
            argv += ["--thread", thread]
        return self.ok(*argv)

    def _give_tests(self):
        """Attach a test to every non-manual case of every version: a clean spec review needs one."""
        protos = store.protos()
        for p in protos:
            for v in p["versions"]:
                for c in v.get("cases") or []:
                    if not c.get("manual") and not c.get("test"):
                        c["test"] = f"tests/test_pay.py::{c['id']}"
        store.save_protos(protos)

    def _add_and_approve(self, cases=None, feature_name="Pay link", manual_last=False):
        proto = self._add_proto(feature_name=feature_name)
        pid = proto["id"]
        items = sample_cases(5, manual_last=manual_last) if cases is None else cases
        path = self._write_json("cases.json", items)
        self.ok("proto", "cases", "set", pid, "--file", path)
        stored = store.find_proto(store.protos(), pid)["versions"][0]["cases"]
        payload = [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in stored]
        code, body = serve.save_proto({"id": pid, "v": proto["v"], "action": "validate", "cases": payload})
        self.assertEqual(code, 200, body)
        return pid, stored

    def test_text_validation_and_set_count_warnings(self):
        pid = self._add_proto()["id"]

        bad_texts = [
            "",
            "   ",
            "When x, given y, then z.",
            "Given x, then y, when z.",
            "Given x and when y only.",
            "Forgiven when then.",
            "Given whenever then.",
            "Given x\nwhen y\nthen z",
            "Given x\rwhen y then z",
            "Given " + ("a" * 485) + " when b then c",  # > 500 chars
        ]
        for idx, bad in enumerate(bad_texts):
            p = self._write_json(f"bad_{idx}.json", [{"text": bad, "manual": False}])
            err = self.fails("proto", "cases", "set", pid, "--file", p)
            self.assertIn("text", err, bad)

        # Exactly 500 chars, case-insensitive GWT words -> allowed
        exact = "GIVEN " + ("x" * 480) + " WHEN y THEN z"
        self.assertEqual(len(exact), 500)
        p_ok = self._write_json("ok5.json", [{"text": exact, "manual": False}] + sample_cases(4))
        code, out, err = run_cli("proto", "cases", "set", pid, "--file", p_ok)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertNotIn("warning:", out)

        # < 5 warns and still saves, and ids do not reuse c1..c5
        p_few = self._write_json("few.json", sample_cases(2))
        code, out, err = run_cli("proto", "cases", "set", pid, "--file", p_few)
        self.assertEqual(code, 0, err)
        self.assertIn("warning:", out)
        self.assertIn("warning:", err)
        saved = store.protos()[0]["versions"][0]["cases"]
        self.assertEqual([c["id"] for c in saved], ["c6", "c7"])

        # > 10 warns and still saves
        p_many = self._write_json("many.json", sample_cases(11))
        code, out, err = run_cli("proto", "cases", "set", pid, "--file", p_many)
        self.assertEqual(code, 0, err)
        self.assertIn("warning:", out)
        saved2 = store.protos()[0]["versions"][0]["cases"]
        self.assertEqual(len(saved2), 11)
        self.assertEqual(saved2[0]["id"], "c8")

    def test_cases_set_refused_after_approval_or_sendback_and_show_prints_state(self):
        pid = self._add_proto()["id"]
        p5 = self._write_json("c5.json", sample_cases(5, manual_last=True))
        self.ok("proto", "cases", "set", pid, "--file", p5)

        code, out, _ = run_cli("proto", "cases", "show", pid)
        self.assertEqual(code, 0)
        self.assertIn("c1", out)
        self.assertIn("[waiting]", out)

        code, pshow_out, _ = run_cli("proto", "show", pid)
        self.assertEqual(code, 0)
        self.assertIn("c1", pshow_out)

        # Approve
        stored = store.protos()[0]["versions"][0]["cases"]
        code, body = serve.save_proto({
            "id": pid, "v": 1, "action": "validate",
            "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in stored],
        })
        self.assertEqual(code, 200, body)

        # Refused once approved
        err = self.fails("proto", "cases", "set", pid, "--file", p5)
        self.assertIn("cannot accept proposed cases", err)

        # Sendback also refuses cases set
        pid2 = self._add_proto(feature_name="Other")["id"]
        code, _ = serve.save_proto({"id": pid2, "v": 1, "action": "sendback", "reason": "fix layout"})
        self.assertEqual(code, 200)
        err2 = self.fails("proto", "cases", "set", pid2, "--file", p5)
        self.assertIn("sent-back", err2)

    def test_proto_add_copies_cases_and_old_versions_unchanged(self):
        # Old version without cases keys keeps working unchanged
        v1_old = self._add_proto(feature_name="Legacy")
        self.assertNotIn("cases", v1_old)
        v2_old = self._add_proto(feature_name="Legacy")
        self.assertNotIn("cases", v2_old)
        code, body = serve.save_proto({"id": "app-legacy", "v": 2, "action": "validate"})
        self.assertEqual(code, 200, body)
        self.assertNotIn("cases", store.find_proto(store.protos(), "app-legacy")["versions"][0])

        # Version with cases copies them to v2 with reset fields + from_v
        pid, stored = self._add_and_approve(manual_last=True)
        self.ok("proto", "cases", "link", pid, "acme/app#7")
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_a.py:10")
        self._owner_says(self.ok("proto", "cases", "check", pid, "c5", "--note", "checked in v1")["ask"], "a")
        self.ok("proto", "cases", "wrong", pid, "c2", "--reason", "clarity",
                "--proposed", "Given revised 2, when action 2 runs, then outcome 2 holds.", "--thread", "t1")

        v2 = self._add_proto(feature_name="Pay link")
        self.assertEqual(v2["v"], 2)
        self.assertIsNone(v2["cases_approved"])
        self.assertIsNone(v2["cases_pr"])
        self.assertEqual(len(v2["cases"]), 5)
        for c in v2["cases"]:
            self.assertEqual(c["from_v"], 1)
            self.assertIsNone(c["test"])
            self.assertNotIn("wrong", c)
            self.assertNotIn("checked", c)

    def test_validate_cases_rules_stale_and_atomic_write(self):
        pid = self._add_proto()["id"]
        p5 = self._write_json("c5.json", sample_cases(5))
        self.ok("proto", "cases", "set", pid, "--file", p5)

        # Missing cases key when version has cases -> 400 and nothing changes
        code, body = serve.save_proto({"id": pid, "v": 1, "action": "validate"})
        self.assertEqual(code, 400)
        self.assertIn("out of date", body["error"])
        self.assertIn("reload", body["error"])
        v = store.protos()[0]["versions"][0]
        self.assertEqual(v["status"], "waiting")
        self.assertIsNone(v["cases_approved"])

        # Empty list without no_cases: true -> 400, unchanged
        code, body = serve.save_proto({"id": pid, "v": 1, "action": "validate", "cases": []})
        self.assertEqual(code, 400)
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "waiting")

        # Invalid case text in validate -> 400, status NOT changed
        code, body = serve.save_proto({
            "id": pid, "v": 1, "action": "validate",
            "cases": [{"id": "c1", "text": "No gwt keywords", "manual": False}],
        })
        self.assertEqual(code, 400)
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "waiting")

        # Unknown id in validate -> 400
        code, body = serve.save_proto({
            "id": pid, "v": 1, "action": "validate",
            "cases": [{"id": "c99", "text": "Given a, when b, then c.", "manual": False}],
        })
        self.assertEqual(code, 400)

        # Delete c5 (highest id) and add a new item (id: null) -> must NOT reuse c5!
        with mock.patch("factory.store.save_protos", wraps=store.save_protos) as save_spy:
            code, body = serve.save_proto({
                "id": pid, "v": 1, "action": "validate",
                "cases": [
                    {"id": "c1", "text": "Given edited 1, when x, then y.", "manual": False},
                    {"id": None, "text": "Given new item, when x, then y.", "manual": True},
                ],
            })
        self.assertEqual(code, 200, body)
        self.assertEqual(save_spy.call_count, 1)
        saved_v = save_spy.call_args[0][0][0]["versions"][0]
        self.assertEqual(saved_v["status"], "validated")
        self.assertIsNotNone(saved_v["cases_approved"])
        self.assertEqual([c["id"] for c in saved_v["cases"]], ["c1", "c6"])
        self.assertTrue(saved_v["cases"][1]["manual"])

        # Stale version validate -> 409
        self._add_proto()  # v2
        code, body = serve.save_proto({
            "id": pid, "v": 1, "action": "validate",
            "cases": [], "no_cases": True,
        })
        self.assertEqual(code, 409)
        self.assertEqual(store.protos()[0]["versions"][0]["status"], "waiting")

        # Empty cases allowed only with no_cases: true
        code, body = serve.save_proto({
            "id": pid, "v": 2, "action": "validate",
            "cases": [], "no_cases": True,
        })
        self.assertEqual(code, 200, body)
        v2 = store.protos()[0]["versions"][0]
        self.assertEqual(v2["status"], "validated")
        self.assertEqual(v2["cases"], [])
        self.assertIsNotNone(v2["cases_approved"])

        # No CLI command may approve cases
        code, _, _ = run_cli("proto", "cases", "approve", pid)
        self.assertNotEqual(code, 0)

    def test_builder_link_and_test_and_refusals(self):
        # Waiting version cannot link or test
        pid = self._add_proto()["id"]
        p5 = self._write_json("c5.json", sample_cases(5))
        self.ok("proto", "cases", "set", pid, "--file", p5)
        self.assertIn("not validated", self.fails("proto", "cases", "link", pid, "acme/app#1"))
        self.assertIn("not validated", self.fails("proto", "cases", "test", pid, "c1", "tests/a.py:1"))

        # Validated version WITHOUT approved cases (legacy) cannot link or test
        leg = self._add_proto(feature_name="Legacy")["id"]
        serve.save_proto({"id": leg, "v": 1, "action": "validate"})
        self.assertIn("no approved cases", self.fails("proto", "cases", "link", leg, "acme/app#2"))

        # Approve pid
        stored = store.find_proto(store.protos(), pid)["versions"][0]["cases"]
        serve.save_proto({
            "id": pid, "v": 1, "action": "validate",
            "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in stored],
        })
        self.ok("proto", "cases", "link", pid, "acme/app#10")
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_pay.py:42")

        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertEqual(v["cases_pr"], "acme/app#10")
        self.assertEqual(v["cases"][0]["test"], "tests/test_pay.py:42")
        self.assertEqual(v["cases"][0]["text"], stored[0]["text"])
        self.assertFalse(v["cases"][0]["manual"])

        # Second link to same PR from another proto/version is refused
        pid2, _ = self._add_and_approve(feature_name="Second")
        err = self.fails("proto", "cases", "link", pid2, "acme/app#10")
        self.assertIn("already linked", err)

    def test_wrong_and_settle_accept_and_keep(self):
        pid, stored = self._add_and_approve()
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_pay.py:1")
        self.ok("proto", "cases", "test", pid, "c2", "tests/test_pay.py:2")

        proposed1 = "Given updated 1, when action 1 runs, then outcome 1 holds."
        res1 = self.ok(
            "proto", "cases", "wrong", pid, "c1",
            "--reason", "Button label changed", "--proposed", proposed1,
            "--thread", "t-build",
        )
        ask1 = res1["ask"]
        box = store.inbox()
        item1 = next(it for it in box["items"] if it["id"] == ask1)
        self.assertIn(stored[0]["text"], item1["context"])
        self.assertIn(proposed1, item1["context"])
        self.assertIn("Button label changed", item1["context"])
        self.assertEqual([k for k, _ in item1["options"]], ["a", "b"])

        # Second open wrong on same case refused
        err = self.fails(
            "proto", "cases", "wrong", pid, "c1",
            "--reason", "Another", "--proposed", proposed1,
        )
        self.assertIn("already has an open wrong", err)

        # Settle before answered fails and changes nothing
        err = self.fails("proto", "cases", "settle", pid, "c1")
        self.assertIn("not answered", err)
        self.assertIsNotNone(store.protos()[0]["versions"][0]["cases"][0].get("wrong"))

        # Answer 'a' -> replaces text, clears test, clears wrong, resolves inbox item
        store.write("answers.json", {ask1: {"choice": "a", "note": "", "at": store.now_iso()}})
        self.ok("proto", "cases", "settle", pid, "c1")
        c1 = store.protos()[0]["versions"][0]["cases"][0]
        self.assertEqual(c1["text"], proposed1)
        self.assertIsNone(c1["test"])
        self.assertNotIn("wrong", c1)
        self.assertFalse(any(it["id"] == ask1 for it in store.inbox()["items"]))
        self.assertTrue(any(it["id"] == ask1 for it in store.inbox()["resolved"]))

        # Answer 'b' on c2 -> keeps original text and test, clears wrong, resolves item
        proposed2 = "Given updated 2, when action 2 runs, then outcome 2 holds."
        res2 = self.ok(
            "proto", "cases", "wrong", pid, "c2",
            "--reason", "Not sure", "--proposed", proposed2,
        )
        ask2 = res2["ask"]
        store.write("answers.json", {ask2: {"choice": "b", "note": "", "at": store.now_iso()}})
        self.ok("proto", "cases", "settle", pid, "c2")
        c2 = store.protos()[0]["versions"][0]["cases"][1]
        self.assertEqual(c2["text"], stored[1]["text"])
        self.assertEqual(c2["test"], "tests/test_pay.py:2")
        self.assertNotIn("wrong", c2)
        self.assertTrue(any(it["id"] == ask2 for it in store.inbox()["resolved"]))

    def test_settle_after_the_item_was_already_closed(self):
        pid, stored = self._add_and_approve()
        proposed = "Given updated 1, when action 1 runs, then outcome 1 holds."

        def flag(case):
            return self.ok("proto", "cases", "wrong", pid, case, "--reason", "r", "--proposed", proposed)["ask"]

        # answered, then closed by `factory resolve` before settle: the answer still applies
        ask = flag("c1")
        store.write("answers.json", {ask: {"choice": "a", "note": "", "at": store.now_iso()}})
        store.resolve_item(ask)
        store.write("answers.json", {})
        self.assertEqual(self.ok("proto", "cases", "settle", pid, "c1")["case"]["text"], proposed)
        # closed without an answer: the approved wording stays and the case is free again
        store.resolve_item(flag("c2"))
        case = self.ok("proto", "cases", "settle", pid, "c2")["case"]
        self.assertEqual(case["text"], stored[1]["text"])
        self.assertNotIn("wrong", case)

    def test_built_version_still_takes_a_link_and_a_test(self):
        pid, _ = self._add_and_approve()
        store.mark_proto_built(pid)
        self.ok("proto", "cases", "link", pid, "acme/app#7")
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_pay.py:1")

    def test_spec_review_of_an_unlinked_feature_pr_is_refused(self):
        pid, _ = self._add_and_approve()
        store.write("features/f1.json", {"id": "f1", "repo": "acme/app", "pr": 55, "proto_id": pid, "at": 6, "cur": "run"})
        clean_plain = self._write_json("plain.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        err = self.fails("review", "record", "acme/app#55", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)
        self.assertIn("not linked", err)
        self.assertIn(f"factory proto cases link {pid} acme/app#55", err)
        # once linked, the normal case rules apply
        self.ok("proto", "cases", "link", pid, "acme/app#55")
        err = self.fails("review", "record", "acme/app#55", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)
        self.assertIn("requires 'cases'", err)

    def test_feature_pr_not_yet_on_its_record_is_found_by_its_lane_branch(self):
        pid, _ = self._add_and_approve()
        store.write("features/f1.json", {"id": "f1", "repo": "acme/app", "pr": None, "proto_id": pid, "at": 3, "cur": "run"})
        clean_plain = self._write_json("plain.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        for branch, refused in [("factory/feat/f1", True), ("someone/else", False), (None, False)]:
            info = store.FactoryError("offline") if branch is None else {"headRefName": branch}
            free = []

            def gh(*_a, info=info, free=free):
                with store.lock(wait=False) as ok:  # GitHub is read before the global lock, never under it
                    free.append(ok)
                if isinstance(info, Exception):
                    raise info
                return info

            with self.subTest(branch=branch), mock.patch.object(feature, "_gh_json", side_effect=gh):
                args = ("review", "record", "acme/app#56", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)
                if refused:
                    self.assertIn(f"factory proto cases link {pid} acme/app#56", self.fails(*args))
                else:  # not found as the lane PR: the reviewer still has to say which prototype, if any
                    self.assertIn('"prototype": "none"', self.fails(*args))
                    self.ok(*args[:-1], self._write_json("none.json", {"verdict": "clean", "findings": [],
                                                                       "rules_wanted": [], "prototype": "none"}))
                self.assertTrue(free and all(free))

    def test_unlinked_pr_in_a_repo_with_a_waiting_prototype_needs_the_reviewer_to_name_it(self):
        pid, _ = self._add_and_approve()
        store.write("features/f2.json", {"id": "f2", "repo": "acme/app", "pr": 70, "proto_id": pid, "at": 6, "cur": "run"})
        args = ("review", "record", "acme/app#57", SHA, "--lens", "spec", "--model", "opus", "--file")
        base = {"verdict": "clean", "findings": [], "rules_wanted": []}
        err = self.fails(*args, self._write_json("p0.json", base))  # a hand-opened PR on another branch
        self.assertIn('"prototype": "none"', err)
        self.assertIn(f"factory proto cases link {pid} acme/app#57",
                      self.fails(*args, self._write_json("p1.json", {**base, "prototype": pid})))
        self.ok(*args, self._write_json("p2.json", {**base, "prototype": "none"}))
        # The owner confirms a reviewer's "none" (a3309): the PR is not review-clean until they say yes
        ask = next(x["id"] for x in store.inbox()["items"] if x.get("case") == "none acme/app#57")
        self.assertIn("not confirmed", cases.spec_review_missing("acme/app", 57, SHA))
        self._owner_says(ask, "a")
        self.assertIsNone(cases.spec_review_missing("acme/app", 57, SHA))
        self.assertFalse(any(x["id"] == ask for x in store.inbox()["items"]))  # answered: nothing left to do
        n_items = len(store.inbox()["items"])
        self.ok(*args, self._write_json("p2r.json", {**base, "prototype": "none"}))  # the same head again
        self.assertEqual(len(store.inbox()["items"]), n_items)  # the yes on this head still holds
        self.assertIsNone(cases.spec_review_missing("acme/app", 57, SHA))
        # A later push is code the owner has not seen: its "none" is confirmed again
        self.ok("review", "record", "acme/app#57", "9" * 40, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p2n.json", {**base, "prototype": "none"}))
        self.assertIn("not confirmed", cases.spec_review_missing("acme/app", 57, "9" * 40))
        stale = next(x["id"] for x in store.inbox()["items"] if x.get("case") == "none acme/app#57")
        self.ok("review", "record", "acme/app#57", "d" * 40, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p2b.json", {**base, "prototype": "none"}))
        open_57 = [x["id"] for x in store.inbox()["items"] if x.get("case") == "none acme/app#57"]
        self.assertEqual(len(open_57), 1)  # the older head's open question is closed, not left for the owner
        self.assertNotIn(stale, open_57)
        self._owner_says(open_57[0], "a")
        self.assertIsNone(cases.spec_review_missing("acme/app", 57, "d" * 40))
        # A prototype that starts waiting after the yes was never shown: the owner is asked again
        pid2, _ = self._add_and_approve(feature_name="Refund link")
        store.write("features/f3.json", {"id": "f3", "repo": "acme/app", "pr": 71, "proto_id": pid2, "at": 6, "cur": "run"})
        self.assertIn("started waiting", cases.spec_review_missing("acme/app", 57, "d" * 40))  # at merge time too
        self.ok("review", "record", "acme/app#57", "f" * 40, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p2e.json", {**base, "prototype": "none"}))
        self.assertIn("not confirmed", cases.spec_review_missing("acme/app", 57, "f" * 40))
        ask2 = next(x for x in store.inbox()["items"] if x.get("case") == "none acme/app#57")
        self.assertEqual(sorted(ask2["none_of"]), sorted([pid, pid2]))
        store.mark_proto_built(pid2)
        # The owner says No on another PR: it must be linked
        self.ok("review", "record", "acme/app#58", SHA, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p2c.json", {**base, "prototype": "none"}))
        ask58 = next(x["id"] for x in store.inbox()["items"] if x.get("case") == "none acme/app#58")
        pm = serve.team.Who(id="p1", name="Sam", pm=frozenset({"p1"}))
        with mock.patch.object(serve.team, "answer_refusal", return_value=None):
            self.assertEqual(serve.save_answers({ask58: {"choice": "a", "note": ""}}, who=pm)[0], 403)
        self._owner_says(ask58, "b")
        self.assertIn("link it", cases.spec_review_missing("acme/app", 58, SHA))
        # A new head, or no spec review at all: the gate does not pass an unlinked PR while a prototype waits
        self.assertIn("needs a spec review", cases.spec_review_missing("acme/app", 57, "e" * 40))
        self.assertIn("needs a spec review", cases.spec_review_missing("acme/app", 59, SHA))
        self.assertIsNone(cases.spec_review_missing("other/repo", 5, SHA))  # nothing waits there
        # After the owner's No, linking and a new spec review of the same head clear the block
        self.ok("proto", "cases", "link", pid, "acme/app#58")
        for i in range(1, 6):
            self.ok("proto", "cases", "test", pid, f"c{i}", f"tests/test_pay.py:{i}")
        spec = {**base, "cases": [{"id": f"c{i}", "result": "passed", "evidence": "e"} for i in range(1, 6)]}
        self.ok("review", "record", "acme/app#58", SHA, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p2d.json", spec))
        self.assertIsNone(cases.spec_review_missing("acme/app", 58, SHA))
        self.ok("review", "record", "other/repo#5", SHA, "--lens", "spec", "--model", "opus", "--file",
                self._write_json("p3.json", base))  # no prototype waits in that repo
        store.mark_proto_built(pid)
        self.ok(*args, self._write_json("p4.json", base))  # built: no longer waiting for a PR

    def test_a_linked_pr_is_not_review_clean_without_a_spec_review_of_that_commit(self):
        pid, _ = self._add_and_approve(manual_last=True)
        for i in range(1, 5):
            self.ok("proto", "cases", "test", pid, f"c{i}", f"tests/test_pay.py:{i}")
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        trusted = [{"context": "factory/review", "state": "success", "creator": {"login": "lead"},
                    "updated_at": "2026-12-01T00:00:00Z"}]
        with mock.patch.object(feature, "_gh_json", return_value=trusted), \
             mock.patch.object(feature, "_trusted_reviewers", return_value={"lead"}), \
             mock.patch.object(feature.config, "review_creators", return_value=None):
            self.assertFalse(feature._review_clean("acme/app", SHA, pr_num=42))  # an adversarial-only loop
            self.assertTrue(feature._review_clean("acme/app", SHA, pr_num=43))  # not linked: status alone
            spec = {"verdict": "clean", "findings": [], "rules_wanted": [], "cases": [
                {"id": f"c{i}", "result": "passed", "evidence": "e"} for i in range(1, 6)]}
            self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("spec.json", spec))
            self.assertTrue(feature._review_clean("acme/app", SHA, pr_num=42))
            self.assertFalse(feature._review_clean("acme/app", "b" * 40, pr_num=42))  # a newer head needs its own

    def test_the_merge_batch_and_queue_wait_for_a_spec_review_of_a_linked_pr(self):
        from factory import merges, queue
        from datetime import datetime, timezone
        pid, _ = self._add_and_approve(manual_last=True)
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        batch_pr = {"state": "OPEN", "is_draft": False, "head": SHA, "base": "develop", "head_ref": "feat/x",
                    "title": "feat: pay link", "failing": 0, "pending": False, "review_state": "SUCCESS",
                    "labels": [], "number": 42}
        queue_pr = {"number": 42, "title": "feat: pay link", "baseRefName": "develop", "is_bot": False,
                    "mergeable": "MERGEABLE", "failing_contexts": 0, "updatedAt": "2026-11-01T10:00:00Z",
                    "review_state": "SUCCESS", "head": SHA}
        product = {"repo": "acme/app", "flow": "release-branch", "base": "develop"}
        now = datetime(2026, 11, 2, tzinfo=timezone.utc)
        with mock.patch.object(merges.config, "review_creators", return_value=None):
            ok, why = merges._check(batch_pr, False, "develop", "acme/app")
            self.assertFalse(ok)
            self.assertIn("spec review", why)
            self.assertIn("spec review", queue.classify(queue_pr, product, False, {}, now)["why"])
            spec = {"verdict": "clean", "findings": [], "rules_wanted": [], "cases": [
                {"id": f"c{i}", "result": "passed" if i < 5 else "not-tested", "evidence": "e"} for i in range(1, 6)]}
            for i in range(1, 5):
                self.ok("proto", "cases", "test", pid, f"c{i}", f"tests/test_pay.py:{i}")
            self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("spec.json", spec))
            self.assertEqual(merges._check(batch_pr, False, "develop", "acme/app"), (True, "ok"))
            self.assertNotIn("spec review", queue.classify(queue_pr, product, False, {}, now)["why"])
            # A later not-clean spec review of the same head replaces the clean one
            bad_same = {"verdict": "not-clean", "findings": [{"severity": "important", "axis": "spec", "path": "a.py",
                        "line": 1, "title": "t", "body": "b", "evidence": "e"}], "rules_wanted": [],
                        "cases": [{"id": f"c{i}", "result": "failed" if i == 1 else "passed", "evidence": "e"} for i in range(1, 6)]}
            self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("bad_same.json", bad_same))
            self.assertFalse(merges._check(batch_pr, False, "develop", "acme/app")[0])
            self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("spec2.json", spec))
            self.assertEqual(merges._check(batch_pr, False, "develop", "acme/app"), (True, "ok"))
            # A wrong question filed after the clean review blocks until it is settled
            flagged = self.ok("proto", "cases", "wrong", pid, "c2", "--reason", "r", "--proposed",
                              "Given a link, when it is paid, then the owner is told.")
            self.assertIn("wrong question", merges._check(batch_pr, False, "develop", "acme/app")[1])
            self.assertIn("wrong question", queue.classify(queue_pr, product, False, {}, now)["why"])
            self._owner_says(flagged["ask"], "b")
            self.ok("proto", "cases", "settle", pid, "c2")
            self.assertEqual(merges._check(batch_pr, False, "develop", "acme/app"), (True, "ok"))  # wording kept
            # A test ref swapped after the clean review: that review did not judge it
            import time; time.sleep(1.1)  # store.now_iso has 1-second steps
            self.ok("proto", "cases", "test", pid, "c1", "x")
            self.assertFalse(merges._check(batch_pr, False, "develop", "acme/app")[0])
            self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("spec3.json", spec))
            self.assertEqual(merges._check(batch_pr, False, "develop", "acme/app"), (True, "ok"))
            # No head on the queue row: fails closed
            self.assertIn("spec review", queue.classify({**queue_pr, "head": ""}, product, False, {}, now)["why"])
            # A not-clean spec review of a head does not count
            other = "c" * 40
            bad = {"verdict": "not-clean", "findings": [{"severity": "important", "axis": "spec", "path": "a.py",
                   "line": 1, "title": "t", "body": "b", "evidence": "e"}], "rules_wanted": [],
                   "cases": [{"id": f"c{i}", "result": "failed" if i == 1 else "passed", "evidence": "e"} for i in range(1, 6)]}
            self.ok("review", "record", "acme/app#42", other, "--lens", "spec", "--model", "opus",
                    "--file", self._write_json("bad.json", bad))
            self.assertFalse(merges._check({**batch_pr, "head": other}, False, "develop", "acme/app")[0])
            # Wording accepted after the clean review: that review judged the old wording
            protos = store.protos()
            protos[0]["versions"][0]["cases"][0]["text_at"] = "2999-01-01T00:00:00Z"
            store.save_protos(protos)
            self.assertFalse(merges._check(batch_pr, False, "develop", "acme/app")[0])
            code, out, _ = run_cli("proto", "cases", "gate", "acme/app#42", SHA)  # the merge hook's call
            self.assertEqual(code, 3)
            self.assertIn("blocked:", out)

    def test_unlinked_feature_pr_is_not_refused_while_link_would_fail(self):
        import copy
        pid, _ = self._add_and_approve()
        protos = store.protos()
        p = next(x for x in protos if x["id"] == pid)
        v2 = copy.deepcopy(p["versions"][0])
        v2.update(v=v2["v"] + 1, cases_approved=None, cases_pr=None, status="validated")  # newer cases not approved yet
        p["versions"].insert(0, v2)
        store.save_protos(protos)
        store.write("features/f1.json", {"id": "f1", "repo": "acme/app", "pr": 55, "proto_id": pid, "at": 6, "cur": "run"})
        clean_plain = self._write_json("plain.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        self.ok("review", "record", "acme/app#55", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)

    def test_review_record_enforces_cases_for_linked_spec_only(self):
        pid, stored = self._add_and_approve(manual_last=True)  # c1..c4 auto, c5 manual
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        self._give_tests()

        # Unlinked PR behaves as today
        clean_plain = self._write_json("plain.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        self.ok("review", "record", "acme/app#99", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)

        # Other lens on linked PR behaves as today
        self.ok("review", "record", "acme/app#42", SHA, "--lens", "adversarial", "--model", "opus", "--file", clean_plain)

        # Linked PR + lens spec missing cases -> refused
        err = self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus", "--file", clean_plain)
        self.assertIn("requires 'cases'", err)

        def rev_cases(overrides=None, verdict="clean", findings=None):
            ov = overrides or {}
            lst = []
            for c in stored:
                res, ev = ov.get(c["id"], ("passed", f"verified {c['id']}"))
                lst.append({"id": c["id"], "result": res, "evidence": ev})
            return {"verdict": verdict, "findings": findings or [], "rules_wanted": [], "cases": lst}

        # Missing one id -> refused
        missing = rev_cases()
        missing["cases"].pop()
        self.assertIn("missing", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                            "--file", self._write_json("rmiss.json", missing)))

        # Unknown id -> refused
        unk = rev_cases()
        unk["cases"].append({"id": "c99", "result": "passed", "evidence": "extra"})
        self.assertIn("unknown", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                            "--file", self._write_json("runk.json", unk)))

        # Empty evidence -> refused
        empty_ev = rev_cases({"c1": ("passed", "   ")})
        self.assertIn("evidence", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                             "--file", self._write_json("rev.json", empty_ev)))

        # Clean with failed case -> refused
        failed = rev_cases({"c1": ("failed", "assertion failed")})
        self.assertIn("failed", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                           "--file", self._write_json("rfail.json", failed)))

        # Clean with non-manual not-tested -> refused
        untested_auto = rev_cases({"c2": ("not-tested", "no test yet")})
        self.assertIn("not-tested", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                               "--file", self._write_json("runtested.json", untested_auto)))

        # not-clean with failed case -> accepted
        not_clean = rev_cases(
            {"c1": ("failed", "assertion failed")},
            verdict="not-clean",
            findings=[{"axis": "spec", "severity": "blocker", "path": "a.py", "line": 1,
                       "title": "Case c1 failed", "body": "Did not block", "evidence": "test failed"}],
        )
        self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("rnotclean.json", not_clean))

        # Clean with open wrong -> refused
        self.ok("proto", "cases", "wrong", pid, "c3", "--reason", "bad", "--proposed",
                "Given fixed 3, when action 3 runs, then outcome 3 holds.")
        self.assertIn("wrong", self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                                          "--file", self._write_json("rwrong.json", rev_cases())))
        ask_id = store.protos()[0]["versions"][0]["cases"][2]["wrong"]["ask"]
        store.write("answers.json", {ask_id: {"choice": "b", "note": "", "at": store.now_iso()}})
        self.ok("proto", "cases", "settle", pid, "c3")

        # Clean with manual case not-tested -> accepted
        clean_manual = rev_cases({"c5": ("not-tested", "manual release check")})
        rec = self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus",
                      "--file", self._write_json("rclean.json", clean_manual))
        self.assertEqual(rec["review"]["verdict"], "clean")
        self.assertEqual(len(rec["review"]["cases"]), 5)

    def test_release_checklist_and_manual_check(self):
        self.ok("release", "product", "add", "app", "--repo", "acme/app", "--flow", "release-branch", "--project", "p1")
        pid, _ = self._add_and_approve(manual_last=True)
        self.ok("proto", "cases", "link", pid, "acme/app#12")

        # Cannot check a non-manual case
        self.assertIn("not a manual case", self.fails("proto", "cases", "check", pid, "c1", "--note", "nope"))

        verdict = {"verdict": "ship", "ship": [12], "held": [], "at": "2026-11-02T07:00:00Z"}
        prs = [{"number": 12, "title": "Pay link", "color": "green", "scoreReasons": []}]
        msg1 = release.plan_message("app", verdict, prs)
        self.assertIn("Manual checks:", msg1)
        self.assertIn("- [ ] app-pay-link c5 (#12):", msg1)
        self.assertNotIn("c1", msg1)

        # The builder's check alone is not a sign-off: it asks the owner
        ask = self.ok("proto", "cases", "check", pid, "c5", "--note", "verified on staging")["ask"]
        self.assertIn("- [ ] app-pay-link c5 (#12):", release.plan_message("app", verdict, prs))
        self.assertIn("already waits for the owner", self.fails("proto", "cases", "check", pid, "c5"))
        with store.lock():
            latest = store.protos()[0]["versions"][0]
            self.assertIn("manual check", cases.apply_validate(
                latest, {"cases": [{"id": c["id"], "text": c["text"]} for c in latest["cases"]]}) or "")
        pm = serve.team.Who(id="p1", name="Sam", pm=frozenset({"p1"}))
        with mock.patch.object(serve.team, "answer_refusal", return_value=None):
            self.assertEqual(serve.save_answers({ask: {"choice": "a", "note": ""}}, who=pm)[0], 403)
        self.assertIn("- [ ] app-pay-link c5 (#12):", release.plan_message("app", verdict, prs))
        # The owner's Yes marks it done and closes the threadless question; a later No would clear it
        protos = store.protos()  # the wording changed while the question was open: a Yes does not sign it off
        protos[0]["versions"][0]["cases"][4]["text"] = "Given new wording, when it runs, then it holds."
        store.save_protos(protos)
        self._owner_says(ask, "a")
        self.assertNotIn("checked", store.protos()[0]["versions"][0]["cases"][4])
        self.assertFalse(any(x["id"] == ask for x in store.inbox()["items"]))  # threadless: nobody else closes it
        ask = self.ok("proto", "cases", "check", pid, "c5", "--note", "verified on staging")["ask"]
        self._owner_says(ask, "a")
        self.assertFalse(any(x["id"] == ask for x in store.inbox()["items"]))
        msg2 = release.plan_message("app", verdict, prs)
        self.assertIn("- [x] app-pay-link c5 (#12):", msg2)
        self.assertIn("verified on staging", msg2)

        # Held PRs do not appear in ship checklist
        verdict_held = {"verdict": "wait", "ship": [], "held": [{"number": 12, "reason": "red"}], "at": "2026-11-02T07:00:00Z"}
        msg3 = release.plan_message("app", verdict_held, prs)
        self.assertNotIn("Manual checks:", msg3)

    def test_feature_briefs_mention_acceptance_cases(self):
        rec = {"id": "f1", "idea": "Pay link", "repo": "acme/app", "project": "p1", "product": "app",
               "proto_id": "app-f1-pay-link", "pr": 12}
        b_brief = feature._build_brief(rec)
        with mock.patch.object(review, "plan_summary_for_brief", return_value=""):
            r_brief = feature._review_brief(rec)
        for brief in (b_brief, r_brief):
            self.assertIn("factory proto cases show app-f1-pay-link", brief)
            self.assertIn("factory proto cases link app-f1-pay-link acme/app#", brief)
            self.assertIn("one test per non-manual case", brief)
            self.assertIn("never change a case", brief)

    def test_clean_spec_review_needs_a_test_ref_on_every_non_manual_case(self):
        pid, stored = self._add_and_approve(manual_last=True)  # c1..c4 auto, c5 manual
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        for cid in ("c1", "c2", "c3"):
            self.ok("proto", "cases", "test", pid, cid, f"tests/test_pay.py:{cid}")
        review = {"verdict": "clean", "findings": [], "rules_wanted": [],
                  "cases": [{"id": c["id"], "result": "passed", "evidence": "ok"} for c in stored]}
        path = self._write_json("rnotest.json", review)
        err = self.fails("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus", "--file", path)
        self.assertIn("c4", err)
        self.assertIn("test", err)
        self.ok("proto", "cases", "test", pid, "c4", "tests/test_pay.py:c4")  # c5 is manual: no test needed
        self.ok("review", "record", "acme/app#42", SHA, "--lens", "spec", "--model", "opus", "--file", path)

    def test_save_answers_writes_no_answer_when_the_case_cannot_be_updated(self):
        pid, _ = self._add_and_approve()
        ask = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1",
                      "--proposed", "Given updated 1, when action 1 runs, then outcome 1 holds.")["ask"]
        with open(store.path(store.PROTOS_REL), "w", encoding="utf-8") as f:
            f.write("{}")  # not a list of prototypes
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            try:
                code, _ = serve.save_answers({ask: {"choice": "a", "note": ""}})
            except store.FactoryError:
                code = None
        self.assertNotEqual(code, 200)
        self.assertNotIn(ask, store.read("answers.json", {}))

    def test_only_the_owner_can_answer_a_case(self):
        pid, stored = self._add_and_approve()
        ask = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1",
                      "--proposed", "Given updated 1, when action 1 runs, then outcome 1 holds.")["ask"]
        pm = serve.team.Who(id="p1", name="Sam", pm=frozenset({"p"}))
        # Even when the role rules would let this person answer the item, the case stays the owner's
        with mock.patch.object(serve.team, "answer_refusal", return_value=None), \
             mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, body = serve.save_answers({ask: {"choice": "a", "note": ""}}, who=pm)
        self.assertEqual((code, body.get("refused")), (403, "role"))
        self.assertEqual(store.protos()[0]["versions"][0]["cases"][0]["text"], stored[0]["text"])
        self.assertNotIn(ask, store.read("answers.json", {}))

    def test_an_answered_but_unsettled_case_question_stays_open(self):
        pid, _ = self._add_and_approve()
        for i in range(1, 6):
            self.ok("proto", "cases", "test", pid, f"c{i}", f"tests/test_pay.py:{i}")
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        ask1 = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1",
                       "--proposed", "Given updated 1, when action 1 runs, then outcome 1 holds.")["ask"]
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            self.assertEqual(serve.save_answers({ask1: {"choice": "b", "note": ""}})[0], 200)
        self.assertIn("wrong_done", store.protos()[0]["versions"][0]["cases"][0])
        clean = {"verdict": "clean", "findings": [], "rules_wanted": [],
                 "cases": [{"id": f"c{i}", "result": "passed", "evidence": "e"} for i in range(1, 6)]}
        with self.assertRaisesRegex(FactoryError, "open wrong question"):
            cases.check_review("acme/app", 42, clean)
        # The owner's Validate would rebuild the cases and strand the question: refused until it is settled
        latest = store.protos()[0]["versions"][0]
        err = cases.apply_validate(latest, {"cases": [{"id": c["id"], "text": c["text"]} for c in latest["cases"]]})
        self.assertIn("open wrong question", err or "")
        err = cases.apply_validate(latest, {"cases": [], "no_cases": True})  # clearing them would strand it too
        self.assertIn("open wrong question", err or "")
        # A stored answer that is not the owner's does not change a case at settle
        ask2 = self.ok("proto", "cases", "wrong", pid, "c2", "--reason", "r2",
                       "--proposed", "Given updated 2, when action 2 runs, then outcome 2 holds.")["ask"]
        answers = store.read("answers.json", {})
        answers[ask2] = {"choice": "a", "note": "", "at": store.now_iso(), "by": {"id": "p1", "name": "Sam"}}
        store.write("answers.json", answers)
        self.assertIn("not the owner", self.fails("proto", "cases", "settle", pid, "c2"))
        self.assertIn("wrong", store.protos()[0]["versions"][0]["cases"][1])

    def test_a_failing_case_answer_saves_no_other_case_answer(self):
        pid, stored = self._add_and_approve()
        ask1 = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1",
                       "--proposed", "Given updated 1, when action 1 runs, then outcome 1 holds.")["ask"]
        ask2 = self.ok("proto", "cases", "wrong", pid, "c2", "--reason", "r2",
                       "--proposed", "Given updated 2, when action 2 runs, then outcome 2 holds.")["ask"]
        protos = store.protos()
        protos[0]["versions"][0]["cases"][1]["wrong"] = {"ask": ask2}  # malformed: no proposed wording
        store.save_protos(protos)
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            with self.assertRaises(Exception):
                serve.save_answers({ask1: {"choice": "a", "note": ""}, ask2: {"choice": "a", "note": ""}})
        self.assertEqual(store.protos()[0]["versions"][0]["cases"][0]["text"], stored[0]["text"])
        self.assertEqual(store.read("answers.json", {}), {})

    def test_answer_is_recorded_before_the_case_is_saved(self):
        pid, stored = self._add_and_approve()
        ask = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1",
                      "--proposed", "Given updated 1, when action 1 runs, then outcome 1 holds.")["ask"]
        real = store.save_protos
        with mock.patch.object(store, "save_protos", side_effect=OSError("disk full")), \
             mock.patch("factory.relay.enqueue") as m_enqueue, mock.patch("factory.relay.trigger_delivery_async"), \
             contextlib.redirect_stderr(io.StringIO()):
            serve.save_answers({ask: {"choice": "a", "note": ""}})
        if store.inbox()["items"][0].get("thread"):
            m_enqueue.assert_called()  # the builder's thread still hears the answer
        self.assertEqual(store.read("answers.json", {})[ask]["choice"], "a")  # on record
        self.assertEqual(store.protos()[0]["versions"][0]["cases"][0]["text"], stored[0]["text"])
        self.assertEqual(real, store.save_protos)
        res = self.ok("proto", "cases", "settle", pid, "c1")  # the recorded answer still lands
        self.assertEqual(res["case"]["text"], "Given updated 1, when action 1 runs, then outcome 1 holds.")

    def test_save_answers_applies_wrong_at_once_and_settle_still_succeeds(self):
        pid, stored = self._add_and_approve()
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_pay.py:1")
        self.ok("proto", "cases", "test", pid, "c2", "tests/test_pay.py:2")
        self.ok("proto", "cases", "test", pid, "c3", "tests/test_pay.py:3")

        prop1 = "Given updated 1, when action 1 runs, then outcome 1 holds."
        prop2 = "Given updated 2, when action 2 runs, then outcome 2 holds."
        prop3 = "Given updated 3, when action 3 runs, then outcome 3 holds."
        ask1 = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r1", "--proposed", prop1)["ask"]
        ask2 = self.ok("proto", "cases", "wrong", pid, "c2", "--reason", "r2", "--proposed", prop2)["ask"]
        ask3 = self.ok("proto", "cases", "wrong", pid, "c3", "--reason", "r3", "--proposed", prop3)["ask"]

        # Answering 'a' applies at once and leaves the inbox item open
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, _ = serve.save_answers({ask1: {"choice": "a", "note": ""}})
        self.assertEqual(code, 200)
        c1 = store.protos()[0]["versions"][0]["cases"][0]
        self.assertEqual(c1["text"], prop1)
        self.assertIsNone(c1["test"])
        self.assertNotIn("wrong", c1)
        self.assertTrue(any(it["id"] == ask1 for it in store.inbox()["items"]))

        # The owner changes to 'b' while the item is open: the first wording and its test come back
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, _ = serve.save_answers({ask1: {"choice": "b", "note": "actually keep"}})
        self.assertEqual(code, 200)
        c1_after = store.protos()[0]["versions"][0]["cases"][0]
        self.assertEqual((c1_after["text"], c1_after["test"]), (stored[0]["text"], "tests/test_pay.py:1"))

        # settle afterwards still succeeds and closes the item
        res1 = self.ok("proto", "cases", "settle", pid, "c1")
        self.assertEqual(res1["ask"], ask1)
        self.assertFalse(any(it["id"] == ask1 for it in store.inbox()["items"]))
        self.assertTrue(any(it["id"] == ask1 for it in store.inbox()["resolved"]))
        self.assertNotIn("wrong_done", store.protos()[0]["versions"][0]["cases"][0])

        # Answering 'b' keeps wording + test, clears wrong, leaves open, then settles cleanly
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, _ = serve.save_answers({ask2: {"choice": "b", "note": ""}})
        self.assertEqual(code, 200)
        c2 = store.protos()[0]["versions"][0]["cases"][1]
        self.assertEqual(c2["text"], stored[1]["text"])
        self.assertEqual(c2["test"], "tests/test_pay.py:2")
        self.assertNotIn("wrong", c2)
        self.assertTrue(any(it["id"] == ask2 for it in store.inbox()["items"]))
        # ... and the other way round
        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, _ = serve.save_answers({ask2: {"choice": "a", "note": ""}})
        self.assertEqual(code, 200)
        res2 = self.ok("proto", "cases", "settle", pid, "c2")
        self.assertEqual(res2["ask"], ask2)
        c2 = store.protos()[0]["versions"][0]["cases"][1]
        self.assertEqual((c2["text"], c2["test"]), (prop2, None))

        # Note-only / non-a-b answer leaves wrong open and case untouched
        with store.lock():
            item3 = next(it for it in store.inbox()["items"] if it["id"] == ask3)
            cases.apply_answers([(item3, "")])[1]()
            with mock.patch.object(store, "protos", side_effect=AssertionError("read for an unrelated item")):
                cases.apply_answers([({"id": "d99"}, "a")])[1]()
        c3 = store.protos()[0]["versions"][0]["cases"][2]
        self.assertEqual(c3["text"], stored[2]["text"])
        self.assertEqual(c3["test"], "tests/test_pay.py:3")
        self.assertEqual(c3["wrong"]["ask"], ask3)
        store.write("answers.json", {ask3: {"choice": "", "note": "note only", "at": store.now_iso()}})
        err = self.fails("proto", "cases", "settle", pid, "c3")
        self.assertIn("unexpected answer", err)
        self.assertEqual(store.protos()[0]["versions"][0]["cases"][2]["wrong"]["ask"], ask3)

    def test_build_protos_data_merges_each_subset_pr_review(self):
        """Each linked PR speaks only for its own cases: c1,c2 passed on #10 still show after #11 judged c3,c4."""
        pid, stored = self._add_and_approve(manual_last=True)
        self._give_tests()
        ids = [c["id"] for c in stored]
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2")
        self.ok("proto", "cases", "link", pid, "acme/app#11", "--cases", ",".join(i for i in ids if i not in ("c1", "c2")))
        first = True
        for pr, mine in ((10, {"c1", "c2"}), (11, set(ids) - {"c1", "c2"})):
            if not first:  # before #11's review its cases are open (waiting), not reworded
                self.assertEqual(build.protos_data([])[0][0]["versions"][0]["cases_review"]["open"],
                                 [i for i in ids if i not in ("c1", "c2")])
            first = False
            f = self._write_json(f"s{pr}.json", {"verdict": "clean", "findings": [], "rules_wanted": [], "prototype": pid,
                                                "cases": [{"id": i, "result": "passed" if i in mine else "not-tested",
                                                           "evidence": f"#{pr}"} for i in ids]})
            self.ok("review", "record", f"acme/app#{pr}", SHA, "--lens", "spec", "--model", "opus", "--file", f)
        cr = build.protos_data([])[0][0]["versions"][0]["cases_review"]
        self.assertEqual(cr["verdict"], "clean")
        self.assertEqual(cr["open"], [])
        self.assertEqual({i: (x["result"], x["evidence"]) for i, x in cr["cases"].items() if i in ("c1", "c3")},
                         {"c1": ("passed", "#10"), "c3": ("passed", "#11")})

    def test_build_protos_data_attaches_latest_spec_review(self):
        pid, stored = self._add_and_approve(manual_last=True)
        self.ok("proto", "cases", "link", pid, "acme/app#42")
        self._give_tests()

        # No reviews yet -> no cases_review attached
        warns = []
        protos, err = build.protos_data(warns)
        self.assertIsNone(err)
        self.assertEqual(warns, [])
        self.assertNotIn("cases_review", protos[0]["versions"][0])

        # Non-spec review does not attach
        plain = self._write_json("adv.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        self.ok("review", "record", "acme/app#42", SHA, "--lens", "adversarial", "--model", "opus", "--file", plain)
        protos, _ = build.protos_data([])
        self.assertNotIn("cases_review", protos[0]["versions"][0])

        # First spec review with cases (older)
        sha1 = "1" * 40
        r1 = self._write_json("r1.json", {
            "verdict": "not-clean",
            "findings": [{"axis": "spec", "severity": "blocker", "path": "a.py", "line": 1,
                          "title": "Failed", "body": "bad", "evidence": "fail"}],
            "rules_wanted": [],
            "cases": [
                {"id": c["id"], "result": "failed" if c["id"] == "c1" else "passed", "evidence": f"r1 {c['id']}"}
                for c in stored
            ],
        })
        self.ok("review", "record", "acme/app#42", sha1, "--lens", "spec", "--model", "opus", "--file", r1)

        # Second spec review with cases (newer)
        sha2 = "2" * 40
        r2 = self._write_json("r2.json", {
            "verdict": "clean",
            "findings": [],
            "rules_wanted": [],
            "cases": [
                {"id": c["id"], "result": "not-tested" if c["id"] == "c5" else "passed", "evidence": f"r2 {c['id']}"}
                for c in stored
            ],
        })
        self.ok("review", "record", "acme/app#42", sha2, "--lens", "spec", "--model", "opus", "--file", r2)

        # Spec review without cases appended afterwards -> ignored in favor of newest spec review that has cases
        store.append_line(review.REL, {
            "at": store.now_iso(), "repo": "acme/app", "pr": 42, "sha": "3" * 40,
            "lens": "spec", "model": "opus",
            "review": {"verdict": "clean", "findings": [], "rules_wanted": []},
        })

        protos, _ = build.protos_data([])
        cr = protos[0]["versions"][0].get("cases_review")
        self.assertIsNotNone(cr)
        self.assertEqual(cr["sha"], "2222222")
        self.assertEqual(cr["verdict"], "clean")
        self.assertEqual(cr["cases"]["c1"], {"result": "passed", "evidence": "r2 c1"})
        self.assertEqual(cr["cases"]["c5"], {"result": "not-tested", "evidence": "r2 c5"})
        self.assertNotIn("full_sha", cr)
        # The PR's head moved on since that review: its case results are not shown as the PR's
        self.assertIsNone(build.protos_data([], heads={"acme/app#42": "4" * 40})[0][0]["versions"][0].get("cases_review"))
        self.assertIsNotNone(build.protos_data([], heads={"acme/app#42": "2" * 40})[0][0]["versions"][0].get("cases_review"))
        self.assertIsNone(build.protos_data([], heads={})[0][0]["versions"][0].get("cases_review"))  # head unknown
        # A test re-pointed after the review: that case's result is no longer shown as current
        ps = store.protos()
        ps[0]["versions"][0]["cases"][0]["test_at"] = "2999-01-01T00:00:00Z"
        store.save_protos(ps)
        self.assertNotIn("c1", build.protos_data([])[0][0]["versions"][0]["cases_review"]["cases"])

        # A new wording accepted after that review: its "passed" was about the old one, so it is not shown
        ask = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "r", "--proposed",
                      "Given a new rule, when it runs, then it holds.")["ask"]
        store.write("answers.json", {ask: {"choice": "a", "note": "", "at": store.now_iso()}})
        self.ok("proto", "cases", "settle", pid, "c1")
        shown = build.protos_data([])[0][0]["versions"][0]["cases_review"]["cases"]
        self.assertNotIn("c1", shown)
        self.assertIn("c2", shown)

    def test_relink_pr_to_newer_version_of_same_proto(self):
        pid, _ = self._add_and_approve()
        self.ok("proto", "cases", "link", pid, "acme/app#10")

        # Add v2 of the same proto (copies cases from v1) and validate it
        v2 = self._add_proto()
        self.assertEqual(v2["v"], 2)
        code, body = serve.save_proto({
            "id": pid, "v": 2, "action": "validate",
            "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in v2["cases"]],
        })
        self.assertEqual(code, 200, body)
        self._give_tests()

        # A spec review recorded after v2 was approved but while the PR is still linked to v1 judges v1
        def spec_review(name, evidence):
            f = self._write_json(name, {"verdict": "clean", "findings": [], "rules_wanted": [],
                                        "cases": [{"id": c["id"], "result": "passed", "evidence": evidence}
                                                  for c in v2["cases"]]})
            self.ok("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus", "--file", f)
        spec_review("v1-review.json", "v1 wording")

        # Relinking the same PR moves it from v1 to v2
        res = self.ok("proto", "cases", "link", pid, "acme/app#10")
        self.assertEqual(res["v"], 2)
        self.assertEqual(res["cases_pr"], "acme/app#10")

        versions = {v["v"]: v for v in store.find_proto(store.protos(), pid)["versions"]}
        self.assertIsNone(versions[1]["cases_pr"])
        self.assertEqual(versions[2]["cases_pr"], "acme/app#10")
        self.assertEqual([(p["id"], v["v"]) for p, v in cases.linked_versions("acme/app", 10)], [(pid, 2)])

        # The v1 review is not shown on v2; a review recorded after the relink is
        def v2_review():
            return {v["v"]: v for v in build.protos_data([])[0][0]["versions"]}[2].get("cases_review")
        self.assertIsNone(v2_review())
        spec_review("v2-review.json", "v2 wording")
        self.assertEqual(v2_review()["cases"][v2["cases"][0]["id"]]["evidence"], "v2 wording")

        # A different prototype still cannot steal the PR link
        pid2, _ = self._add_and_approve(feature_name="Other")
        err = self.fails("proto", "cases", "link", pid2, "acme/app#10")
        self.assertIn("already linked", err)

    def test_wrong_refused_while_wrong_done_unsettled(self):
        pid, _ = self._add_and_approve()
        prop1 = "Given updated 1, when action 1 runs, then outcome 1 holds."
        prop2 = "Given second 1, when action 1 runs, then outcome 1 holds."
        ask1 = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "first", "--proposed", prop1)["ask"]

        with mock.patch("factory.relay.enqueue"), mock.patch("factory.relay.trigger_delivery_async"):
            code, _ = serve.save_answers({ask1: {"choice": "a", "note": ""}})
        self.assertEqual(code, 200)

        # Unsettled wrong_done refuses a second wrong flag
        err = self.fails("proto", "cases", "wrong", pid, "c1", "--reason", "second", "--proposed", prop2)
        self.assertIn("factory proto cases settle", err)
        self.assertIn("first", err)

        c1 = store.protos()[0]["versions"][0]["cases"][0]
        self.assertEqual(c1["wrong_done"]["ask"], ask1)
        self.assertNotIn("wrong", c1)
        self.assertEqual(len(store.inbox()["items"]), 1)

        # Once settled, the case can be flagged again
        self.ok("proto", "cases", "settle", pid, "c1")
        ask2 = self.ok("proto", "cases", "wrong", pid, "c1", "--reason", "second", "--proposed", prop2)["ask"]
        self.assertNotEqual(ask2, ask1)

    def test_a_subset_link_keeps_the_prototype_waiting_until_every_case_is_linked(self):
        """A later unlinked PR in the repo still has to name the prototype while some case is in no link."""
        pid, _ = self._add_and_approve(manual_last=True)
        store.write("features/f2.json", {"id": "f2", "repo": "acme/app", "pr": 70, "proto_id": pid, "at": 6, "cur": "run"})
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2")
        self.assertEqual(cases._unlinked_protos("acme/app"), [pid])
        plain = self._write_json("ph2.json", {"verdict": "clean", "findings": [], "rules_wanted": []})
        self.assertIn("prototype", self.fails("review", "record", "acme/app#11", SHA, "--lens", "spec",
                                              "--model", "opus", "--file", plain))
        ids = [c["id"] for c in store.find_proto(store.protos(), pid)["versions"][0]["cases"]]
        self.assertIn("in no linked PR", self.fails("proto", "built", pid, "--pr", "10"))
        self.ok("proto", "cases", "link", pid, "acme/app#11", "--cases", ",".join(i for i in ids if i not in ("c1", "c2")))
        self.assertEqual(cases._unlinked_protos("acme/app"), [])
        self.ok("proto", "built", pid, "--pr", "10")
        self.assertIn("is built", self.fails("proto", "cases", "unlink", pid, "acme/app#11"))
        # nor can a relink shrink a subset of a built version: those cases would be gated by no PR
        self.assertIn("gated by no PR", self.fails("proto", "cases", "link", pid, "acme/app#11", "--cases", "c3"))
        self.assertEqual(cases.unlinked_case_ids(store.find_proto(store.protos(), pid)["versions"][0]), [])

    def test_a_split_prototype_with_an_unlinked_case_is_refused_before_the_mark_built_gate(self):
        """No owner ask is filed for a mark-built that would fail, and the PM does not plan one."""
        from factory import levels, pm
        pid, _ = self._add_and_approve()
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1")
        levels.set_level("mark-built", "ask", project="p1")
        before = len(store.inbox()["items"])
        self.assertIn("in no linked PR", self.fails("proto", "built", pid, "--pr", "10"))
        with self.assertRaisesRegex(FactoryError, "in no linked PR"):
            pm.mark_built("p1", pid)
        self.assertEqual(len(store.inbox()["items"]), before)
        # the PM still lists it (its build agent is still needed) but offers no Mark built and plans none
        with mock.patch("factory.pm.done", return_value=True):
            f = next(f for f in pm.sweep()["findings"] if f["group"] == "proto" and f["key"] == pid)
        self.assertIn("in no linked PR", f["evidence"])
        self.assertNotIn("proto-built", [a["action"] for a in f["actions"]])
        self.assertFalse(f["markable"])
        # the owner card asks for the missing link, not for a Mark built that would be refused
        sw = {"counts": dict.fromkeys(pm.GROUPS, 0), "findings": [{**f, "id": "x"}], "unreleased": []}
        card = next(d for d in pm.decisions(sw, {"signals": []}, []) if d["kind"] == "sweep")
        self.assertEqual(card["reco"], pm.PROTO_BLOCKED_RECO)

    def test_link_subset_relink_unknown_and_legacy_records(self):
        pid, _ = self._add_and_approve(manual_last=True)

        # Unknown case id and empty --cases are refused without modifying state
        self.assertIn("unknown case id", self.fails("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c99"))
        self.assertIn("at least one", self.fails("proto", "cases", "link", pid, "acme/app#10", "--cases", ""))
        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertIsNone(v.get("cases_pr"))
        self.assertIsNone(v.get("cases_prs"))

        # Link PR 1 to subset c1,c2 (dedupes duplicates)
        res1 = self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2,c1")
        self.assertEqual(res1["cases"], ["c1", "c2"])
        self.assertEqual(res1["cases_pr"], "acme/app#10")

        # Link PR 2 to subset c3,c4 on the same version; both stay linked
        res2 = self.ok("proto", "cases", "link", pid, "acme/app#11", "--cases", "c3,c4")
        self.assertEqual(res2["cases"], ["c3", "c4"])
        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertEqual(v["cases_prs"], {"acme/app#10": ["c1", "c2"], "acme/app#11": ["c3", "c4"]})
        self.assertEqual([(p["id"], ver["v"]) for p, ver in cases.linked_versions("acme/app", 10)], [(pid, 1)])
        self.assertEqual([(p["id"], ver["v"]) for p, ver in cases.linked_versions("acme/app", 11)], [(pid, 1)])

        # Relinking PR 1 replaces only PR 1's subset
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c5")
        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertEqual(v["cases_prs"], {"acme/app#10": ["c1", "c5"], "acme/app#11": ["c3", "c4"]})

        # A link without --cases never drops a phase PR out of the gate: refused while another PR holds a subset
        self.assertIn("split across PRs", self.fails("proto", "cases", "link", pid, "acme/app#10"))
        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertEqual(v["cases_prs"], {"acme/app#10": ["c1", "c5"], "acme/app#11": ["c3", "c4"]})

        # unlink undoes a wrong link; then a whole link replaces the remaining one, as on main
        self.assertIn("is not linked", self.fails("proto", "cases", "unlink", pid, "acme/app#99"))
        self.ok("proto", "cases", "unlink", pid, "acme/app#11")
        self.assertEqual(cases.linked_versions("acme/app", 11), [])
        self.ok("proto", "cases", "unlink", pid, "acme/app#10")
        self.ok("proto", "cases", "link", pid, "acme/app#10")
        self.ok("proto", "cases", "link", pid, "acme/app#12")
        v = store.find_proto(store.protos(), pid)["versions"][0]
        self.assertEqual(v["cases_prs"], {"acme/app#12": None})
        # a subset next to a whole link is refused: unlink the whole one first
        self.assertIn("covers every case", self.fails("proto", "cases", "link", pid, "acme/app#13", "--cases", "c1"))

        # Legacy record with only cases_pr and no cases_prs reads as all cases
        protos = store.protos()
        protos[0]["versions"][0]["cases_pr"] = "acme/app#12"
        protos[0]["versions"][0].pop("cases_prs", None)
        store.save_protos(protos)
        self.assertEqual([(p["id"], ver["v"]) for p, ver in cases.linked_versions("acme/app", 12)], [(pid, 1)])
        self.assertIsNone(cases._linked_subset(store.protos()[0]["versions"][0], "acme/app", 12))

    def test_subset_spec_review_gate_and_no_cases_unchanged(self):
        pid, _ = self._add_and_approve(manual_last=True)  # c1..c4 auto, c5 manual
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2")
        # Only c1 and c2 have tests written; c3 and c4 belong to later PRs
        self.ok("proto", "cases", "test", pid, "c1", "tests/test_pay.py:1")
        self.ok("proto", "cases", "test", pid, "c2", "tests/test_pay.py:2")

        # Out-of-subset cases marked not-tested -> clean verdict allowed and merge gate passes
        clean_out_not_tested = {
            "verdict": "clean",
            "findings": [],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "ok 1"},
                {"id": "c2", "result": "passed", "evidence": "ok 2"},
                {"id": "c3", "result": "not-tested", "evidence": "later PR"},
                {"id": "c4", "result": "not-tested", "evidence": "later PR"},
                {"id": "c5", "result": "not-tested", "evidence": "manual"},
            ],
        }
        self.ok("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("sub_ok.json", clean_out_not_tested))
        self.assertIsNone(cases.spec_review_missing("acme/app", 10, SHA))

        # Submitting only the subset cases also passes
        clean_only_subset = {
            "verdict": "clean",
            "findings": [],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "ok 1"},
                {"id": "c2", "result": "passed", "evidence": "ok 2"},
            ],
        }
        self.ok("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("sub_only.json", clean_only_subset))

        # In-subset non-manual case marked not-tested -> refused
        in_not_tested = {
            "verdict": "clean",
            "findings": [],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "ok 1"},
                {"id": "c2", "result": "not-tested", "evidence": "skipped"},
            ],
        }
        err = self.fails("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                         "--file", self._write_json("sub_bad.json", in_not_tested))
        self.assertIn("not-tested", err)

        # Out-of-subset case marked failed -> clean still refused
        out_failed = {
            "verdict": "clean",
            "findings": [],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "ok 1"},
                {"id": "c2", "result": "passed", "evidence": "ok 2"},
                {"id": "c3", "result": "failed", "evidence": "broken"},
            ],
        }
        self.assertIn("failed", self.fails("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                                           "--file", self._write_json("sub_fail.json", out_failed)))

        # Unknown case id in review -> refused; missing in-subset case -> refused
        unk = {"verdict": "clean", "findings": [], "rules_wanted": [],
               "cases": [{"id": "c1", "result": "passed", "evidence": "ok"},
                         {"id": "c2", "result": "passed", "evidence": "ok"},
                         {"id": "c99", "result": "passed", "evidence": "extra"}]}
        self.assertIn("unknown", self.fails("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                                            "--file", self._write_json("sub_unk.json", unk)))
        miss = {"verdict": "clean", "findings": [], "rules_wanted": [],
                "cases": [{"id": "c1", "result": "passed", "evidence": "ok"}]}
        self.assertIn("missing", self.fails("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                                            "--file", self._write_json("sub_miss.json", miss)))

        # Expanding subset via relink invalidates the older review that had c3 not-tested
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2,c3")
        self.assertIsNotNone(cases.spec_review_missing("acme/app", 10, SHA))

        # No --cases behaves unchanged: refuses clean when any non-manual case is not-tested
        self.ok("proto", "cases", "unlink", pid, "acme/app#10")  # a whole link is refused next to a subset one
        self.ok("proto", "cases", "link", pid, "acme/app#12")
        self.ok("proto", "cases", "test", pid, "c3", "tests/test_pay.py:3")
        self.ok("proto", "cases", "test", pid, "c4", "tests/test_pay.py:4")
        err_all = self.fails("review", "record", "acme/app#12", SHA, "--lens", "spec", "--model", "opus",
                             "--file", self._write_json("all_not_tested.json", clean_out_not_tested))
        self.assertIn("not-tested", err_all)

    def test_cases_show_shows_pr_subsets_and_covered_only_when_passed(self):
        pid, _ = self._add_and_approve(manual_last=True)
        self.ok("proto", "cases", "link", pid, "acme/app#10", "--cases", "c1,c2")
        self.ok("proto", "cases", "link", pid, "acme/app#11", "--cases", "c3,c4")
        for i in range(1, 5):
            self.ok("proto", "cases", "test", pid, f"c{i}", f"tests/test_pay.py:{i}")

        # Linked but not yet reviewed: shows which PR covers which cases, none marked covered
        obj0 = self.ok("proto", "cases", "show", pid)
        self.assertEqual(obj0["cases_prs"], {"acme/app#10": ["c1", "c2"], "acme/app#11": ["c3", "c4"]})
        self.assertEqual([c["covered"] for c in obj0["cases"]], [False, False, False, False, False])
        code, txt0, _ = run_cli("proto", "cases", "show", pid)
        self.assertEqual(code, 0)
        self.assertIn("link acme/app#10: c1, c2", txt0)
        self.assertIn("link acme/app#11: c3, c4", txt0)
        self.assertIn("covered=0/5", txt0)
        self.assertNotIn("[covered:", txt0)

        # PR #10 fails c2 and passes c1 -> only c1 is covered
        rev10_bad = {
            "verdict": "not-clean",
            "findings": [{"axis": "spec", "severity": "blocker", "path": "a.py", "line": 1,
                          "title": "c2 failed", "body": "bad", "evidence": "fail"}],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "ok 1"},
                {"id": "c2", "result": "failed", "evidence": "fail 2"},
            ],
        }
        self.ok("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("r10_bad.json", rev10_bad))
        obj1 = self.ok("proto", "cases", "show", pid)
        self.assertEqual([c["covered"] for c in obj1["cases"]], [True, False, False, False, False])
        self.assertEqual(obj1["cases"][0]["passed_prs"], ["acme/app#10"])
        self.assertEqual(obj1["cases"][1]["linked_prs"], ["acme/app#10"])
        self.assertEqual(obj1["cases"][1]["passed_prs"], [])

        # PR #10 re-reviewed clean and PR #11 passes c3,c4 -> c1..c4 covered
        rev10_ok = {
            "verdict": "clean", "findings": [], "rules_wanted": [],
            "cases": [{"id": "c1", "result": "passed", "evidence": "ok 1"},
                      {"id": "c2", "result": "passed", "evidence": "ok 2"}],
        }
        rev11_ok = {
            "verdict": "clean", "findings": [], "rules_wanted": [],
            "cases": [{"id": "c3", "result": "passed", "evidence": "ok 3"},
                      {"id": "c4", "result": "passed", "evidence": "ok 4"}],
        }
        self.ok("review", "record", "acme/app#10", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("r10_ok.json", rev10_ok))
        self.ok("review", "record", "acme/app#11", SHA, "--lens", "spec", "--model", "opus",
                "--file", self._write_json("r11_ok.json", rev11_ok))
        obj2 = self.ok("proto", "cases", "show", pid)
        self.assertEqual([c["covered"] for c in obj2["cases"]], [True, True, True, True, False])
        code, txt2, _ = run_cli("proto", "cases", "show", pid)
        self.assertEqual(code, 0)
        self.assertIn("covered=4/5", txt2)
        self.assertIn("[covered: acme/app#10]", txt2)
        self.assertIn("[covered: acme/app#11]", txt2)


if __name__ == "__main__":
    unittest.main()
