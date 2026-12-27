"""f6: inbox items rewritten for quick reading (factory/rewrite.py). One test per prototype acceptance case c1 to c4
and c8; c5 to c7 (the Rewrite, Try again, See original and Undo buttons) are in tests/test_rewrite_browser.mjs."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from unittest import mock

from factory import build, cli, config, rewrite, serve, store, team
from tests import datasource_env

REAL_START = rewrite.start
FAKE = [sys.executable, os.path.join(os.path.dirname(__file__), "fake_rewrite_model.py")]
CONTEXT = ("1. A buyer paid EUR 12.40 (PayPal) on 21/12 for a credits pack (ord_7f3a2b91c4).\n"
           "2. Replaces d1207. PR: https://github.com/example-org/shop/pull/222, head 3600cce.\n"
           "What you do: open the supplier dashboard. 2 minutes.")


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class RewriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name, "FACTORY_INBOX_REWRITE": "on",
                                           **datasource_env(self.tmp.name)})
        env.start()
        self.addCleanup(env.stop)
        store.write("products.json", {"acme": {"name": "Acme", "repos": []}})
        store.write("products/acme/projects/ops.json", {
            "id": "ops", "product": "acme", "kind": "run", "name": "Operations", "feat": "", "prio": 10, "next": [],
            "prs": [], "match": [], "createdAt": store.now_iso()})
        config.set_value("inbox.rewrite.command", FAKE)
        # the detached process runs right after the ask here (start is called under store.lock(), not reentrant)
        self.started = []
        start = mock.patch.object(rewrite, "start", side_effect=self.started.append)
        start.start()
        self.addCleanup(start.stop)

    def ask(self, title, kind="urgent", context=CONTEXT):
        code, out, err = run_cli("ask", "--project", "ops", "--kind", kind, "--title", title, "--context", context,
                                 "--option", "a=Refund the buyer", "--option", "b=Send the credits by hand", "--reco", "a")
        self.assertEqual(code, 0, err)
        while self.started:
            rewrite.run(self.started.pop())
        return out.split()[0]

    def item(self, item_id):
        return next(x for x in store.inbox()["items"] if x["id"] == item_id)

    # c1
    def test_c1_a_new_ask_lands_rewritten_short_and_verb_first(self):
        item = self.item(self.ask("Check the supplier for the 21/12 order, then refund EUR 12.40?", kind="action"))
        rw = build.lever(item)["rewrite"]
        self.assertEqual(rw["state"], "done")
        self.assertLess(len(rw["title"]), 80)
        self.assertLessEqual(len(rw["lines"]), 3)
        self.assertTrue(0 < len(rw["steps"]) <= 5)
        self.assertRegex(rw["short"], rewrite.TIME)
        for bad in ({**rw, "title": "x" * 80}, {**rw, "lines": ["a", "b", "c", "d"]}, {**rw, "steps": ["s"] * 6},
                    {"title": "Refund?", "short": "Next: answer", "lines": [" ".join(rewrite.kept_values(item))], "steps": ["Open it."]}):
            with self.assertRaises(rewrite.GuardError):
                rewrite.check(item, bad)

    # c2
    def test_c2_a_saved_rewrite_keeps_every_option_link_amount_and_id(self):
        with mock.patch.object(rewrite, "start"):
            before = self.item(self.ask("Refund EUR 12.40 for order ord_7f3a2b91c4?"))
        kept = rewrite.kept_values(before)
        self.assertEqual(kept, ["https://github.com/example-org/shop/pull/222", "EUR 12.40", "ord_7f3a2b91c4", "d1207",
                                "3600cce"])
        rewrite.run(before["id"])
        after = self.item(before["id"])
        self.assertEqual(after["rewrite"]["state"], "done")
        text = rewrite.rewritten_text(after["rewrite"])
        for value in kept:
            self.assertIn(value, text)
        self.assertEqual(after["options"], before["options"])
        self.assertEqual((after["title"], after["context"]), (before["title"], before["context"]))

    # c3
    def test_c3_a_rewrite_that_drops_a_value_is_refused_and_says_which(self):
        item = self.item(self.ask("DROP Refund EUR 12.40?"))
        rw = item["rewrite"]
        self.assertEqual(rw["state"], "failed")
        self.assertIn('"EUR 12.40"', rw["error"])
        self.assertIn("The original text is kept", rw["error"])
        self.assertNotIn("title", rw)
        self.assertEqual(item["context"], CONTEXT)
        code, out, _ = run_cli("inbox", "rewrite", item["id"])  # the CLI says it too, and exits 1
        self.assertEqual(code, 1)
        self.assertIn("dropped", out)
        self.assertIn('"EUR 12.40"', out)

    # c4
    def test_c4_a_failed_or_slow_rewrite_never_loses_or_delays_the_ask(self):
        with mock.patch.object(rewrite, "TIMEOUT", 1):
            item = self.item(self.ask("SLOW Refund EUR 12.40?"))
        self.assertEqual(item["rewrite"]["state"], "failed")
        self.assertIn("timed out", item["rewrite"]["error"])
        self.assertEqual(item["title"], "SLOW Refund EUR 12.40?")
        # the real start: a detached process. One that cannot even start still files the item at once, pending,
        # and the page shows it failed after PENDING_MAX, with its original text and a Rewrite button
        with mock.patch.object(rewrite, "start", new=REAL_START), \
                mock.patch.object(rewrite.subprocess, "Popen", side_effect=OSError("no process")):
            t = time.monotonic()
            item_id = self.ask("SLOW Refund EUR 12.40?")
            self.assertLess(time.monotonic() - t, 3)
        item = self.item(item_id)
        self.assertEqual(item["rewrite"]["state"], "pending")
        later = store.datetime.now(store.timezone.utc) + timedelta(seconds=rewrite.PENDING_MAX + 1)
        shown = rewrite.view(item["rewrite"], now=later)
        self.assertEqual(shown["state"], "failed")
        self.assertIn("original text is kept", shown["error"])

    # c8
    def test_c8_an_answer_on_a_rewritten_item_keeps_its_option_id(self):
        item_id = self.ask("Refund EUR 12.40?")
        self.assertEqual(self.item(item_id)["rewrite"]["state"], "done")
        self.assertEqual(serve.save_answers({item_id: {"choice": "b", "note": ""}}, team.OWNER)[0], 200)
        code, out, _ = run_cli("--json", "answers")
        self.assertEqual(code, 0)
        got = json.loads(out)
        self.assertEqual([(x["id"], x["choice"], x["choiceLabel"]) for x in got],
                         [(item_id, "b", "Send the credits by hand")])

    def test_undo_drops_the_rewrite_and_a_closed_item_is_never_written(self):
        item_id = self.ask("Refund EUR 12.40?")
        code, out, _ = run_cli("inbox", "rewrite", item_id, "--undo")
        self.assertEqual(code, 0, out)
        self.assertNotIn("rewrite", self.item(item_id))
        self.assertEqual(serve.save_rewrite({"id": item_id})[1]["rewrite"]["state"], "done")
        self.assertEqual(serve.save_rewrite({"id": item_id, "undo": True}), (200, {"id": item_id, "rewrite": None}))
        self.assertEqual(serve.save_rewrite({"id": item_id, "undo": "yes"})[0], 400)
        self.assertEqual(serve.save_rewrite({"id": "d999"})[0], 400)

    def test_off_switch_and_added_instance_start_nothing(self):
        with mock.patch.dict(os.environ, {"FACTORY_INBOX_REWRITE": "off"}):
            self.assertNotIn("rewrite", self.item(self.ask("Refund EUR 12.40?")))
        with mock.patch.object(store, "added_instance", return_value=True):
            self.assertFalse(rewrite.auto())


if __name__ == "__main__":
    unittest.main()
