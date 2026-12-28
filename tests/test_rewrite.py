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

from factory import build, cli, config, notify, rewrite, secrets, serve, store, team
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
        self.assertIn("verb first", rewrite.PROMPT)  # a regex cannot judge it; the prompt asks and the owner checks (c9)
        for bad in ({**rw, "title": "x" * 80}, {**rw, "lines": ["a", "b", "c", "d"]}, {**rw, "steps": ["s"] * 6},
                    {"title": "Refund?", "short": "Next: answer", "lines": [" ".join(rewrite.kept_values(item))], "steps": ["Open it."]},
                    {**rw, "steps": []},  # an action item needs steps
                    {**rw, "short": "Next: answer", "lines": [*rw["lines"][:2], "waited 3 days"]}):  # the time is in short or steps
            with self.assertRaises(rewrite.GuardError):
                rewrite.check(item, bad)

    # c2
    def test_c2_a_saved_rewrite_keeps_every_option_link_amount_and_id(self):
        with mock.patch.object(rewrite, "start"):
            before = self.item(self.ask("Refund EUR 12.40 for order ord_7f3a2b91c4?"))
        kept = rewrite.kept_values(before)
        self.assertEqual(kept, ["https://github.com/example-org/shop/pull/222", "EUR 12.40", "ord_7f3a2b91c4", "21/12", "d1207",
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

    def test_c3_the_guard_matches_whole_values_and_refuses_changed_or_added_ones(self):
        def refused(before, after, options=()):
            item = {"title": before, "short": "", "context": "", "options": list(options)}
            try:
                rewrite.check(item, {"title": after})
            except rewrite.GuardError as e:
                return str(e)
            return None
        for before, after in (("Refund EUR 12 to the buyer", "Refund EUR 120 to the buyer"), ("Merge PR #12", "Merge PR #123"),
                              ("Spend $5", "Spend $50"), ("Cost 1.50 USDT", "Cost 1.50 USD"), ("Pay 40 euros", "Pay 400 euros"),
                              ("Wire 4,215.60 now", "Wire 4,215.06 now"), ("Refund EUR 12.40?", "Refund EUR 12.40 plus EUR 3?"),
                              ("Pay 4,215.60 to the supplier", "Pay 4,215.60 USD to the supplier"),  # an invented currency
                              ("Release on 2026-12-28?", "Release on 2026-12-29?"), ("Refund EUR 12k?", "Refund EUR 12?"),
                              ("Silent since 2026-12-28T10:00:00Z", "Silent since 2026-12-29T10:00:00Z"),
                              ("Budget 1.2M EUR", "Budget 1.2 EUR"),
                              ("Ship window 2026-12-28-2026-12-30?", "Ship window 2026-12-29-2026-12-30?"),
                              ("Rename backup-2026-12-28-full?", "Rename backup-2026-11-28-full?"),
                              ("Release on 2026-12-28 14:00 UTC?", "Release on 2026-12-28 16:00 UTC?"),
                              ("Approve EUR 12 million budget?", "Approve EUR 12 thousand budget?"),
                              ("Refund 1,975 (paid in TND; our fee is USD 10)?", "Refund USD 1,975 (fee USD 10)?"),
                              ("Refund 1,975 after echo $HOME?", "Refund $1,975 after echo $HOME?"),
                              ("Budget EUR 12 Million", "Budget EUR 12 Thousand"), ("Budget 12 Million EUR", "Budget 12 Thousand EUR"),
                              ("Ship 1,975 units", "Ship 1,975 million units"), ("Budget EUR 12mn", "Budget EUR 17mn"),
                              ("Budget EUR 12 m", "Budget EUR 12 k"), ("Upgrade to 1.2.3", "Upgrade to 1.2.4"),
                              ("Pay 1 200 DT", "Pay 9 200 DT"), ("Delta -50 EUR", "Delta 50 EUR"), ("Meet at 2pm", "Meet at 3pm"),
                              ("Meet at 14h00", "Meet at 15h00"), ("Deploy 2026-12-28 14:00 UTC", "Deploy 2026-12-28 14:00 CET"),
                              ("Upload it (due 9 Feb)", "Upload it by 10 Feb"), ("Silent since Mar 14", "Silent since Mar 15"),
                              ("Due 28/12", "Due 29/12"), ("Due January 5th", "Due January 6th"), ("Due 5th of May", "Due 6th of May"),
                              ("Ship in March 2027", "Ship in April 2027"), ("Due Dec. 5", "Due Dec. 6"), ("Due Friday", "Due Thursday"),
                              ("Run `rm -rf build/cache`", "Run `rm -rf build`"), ("Email refunds@example.com", "Email help@example.com"),
                              ("Pin v1.2", "Pin v1.3"), ("Delta \u221250 EUR", "Delta 50 EUR")):
            self.assertIsNotNone(refused(before, after), (before, after))
        self.assertIn('added "EUR 3"', refused("Refund EUR 12.40?", "Refund EUR 12.40 plus EUR 3?"))
        self.assertIsNone(refused("Debit 2,450 or more? Balances are in TND", "Debit 2,450 TND or more?"))  # kept
        self.assertIsNone(refused("https://github.com/o/r/pull/12 is blocked", "PR #12 is blocked: https://github.com/o/r/pull/12"))
        self.assertIsNone(refused("Debit the balance?", "Debit 3,118.40?", [["b", "Debit 3,118.40 of balance"]]))
        self.assertIsNone(refused("Pay EUR 12 and USD 10 by 14:00 UTC, see https://example.com/at/10:30",
                                  "By 14:00 UTC: pay EUR 12 and USD 10 (https://example.com/at/10:30)"))  # reordered, kept
        self.assertIsNone(refused("Score 3:1, ship 3 items of 200 each", "Ship 3 items of 200 each (score 3:1)"))
        self.assertIsNone(refused("Clear the cache by `rm -rf build/cache`", "Open `Settings`, then run `rm -rf build/cache`"))
        self.assertIsNone(refused("Refund ord_7f3a2b91c4 (#12)", "Run `shop refund ord_7f3a2b91c4`, then `gh pr merge 12` for #12"))
        for after in ("Run `shop refund ord_9e9e9e9e9e`", "Run `shop pay EUR 1240`", "Run `gh pr merge #13`"):  # a new span's values
            self.assertIsNotNone(refused("Refund EUR 12.40 for ord_7f3a2b91c4", "Refund EUR 12.40 for ord_7f3a2b91c4. " + after), after)
        t = time.monotonic()
        rewrite.values("a." * 50000 + "@x")  # a long email-like run stays linear
        self.assertLess(time.monotonic() - t, 1)
        self.assertIsNone(refused("May I ship in March?", "Ship in March?"))  # a month alone is no date
        for before, after in (("The queue filled up at 7pm.", "Clear the queue that filled at 7pm?"), ("Full at 7pm today", "It was full at 7pm."),
                              ("Restart the API at 03:00", "Approve the restart at 03:00"),
                              ("Window 15:30 - 16:00 (Paris)", "Approve the window 15:30 to 16:00")):
            self.assertIsNone(refused(before, after), (before, after))  # a time keeps no space or full stop
        self.assertEqual(rewrite.values("at 6pm. Then 15:30 (x), 9 a.m. or 9 Feb 2027"), ["6pm", "15:30", "9 a.m.", "9 Feb 2027"])
        self.assertEqual(rewrite.check({"title": "x", "short": "", "context": ""},
                                       {"title": "Do it", "short": "about 2 min", "steps": ["1. Open it.", "2) Save."]})["steps"],
                         ["Open it.", "Save."])

    def test_c4_exact_text_approvals_and_a_broken_config_never_start_a_rewrite(self):
        for sender in rewrite.VERBATIM:
            self.assertFalse(rewrite.auto(sender))
        self.assertTrue(rewrite.auto("shop"))
        with mock.patch.object(config, "get", side_effect=store.FactoryError("config.json is not a JSON object")):
            self.assertFalse(rewrite.auto("shop"))
            item = store.add_ask_item("ops", "urgent", "Refund EUR 12.40?", "Decision", "", [["a", "Yes"], ["b", "No"]],
                                      "a", "", "shop", None)
        self.assertNotIn("rewrite", item)

    def test_an_item_answered_by_line_number_keeps_its_numbered_lines_word_for_word(self):
        lines = [f"{n}. [check] Rule {n} (seen in 2 of 12 runs): Change {n}. Recommended: accept" for n in range(1, 6)]
        item = store.add_ask_item("ops", "applied", "Weekly retro", "Decision", "Pick the fixes.\n" + "\n".join(lines),
                                  [["a", "Accept"], ["b", "Reject"]], "a", "", "retro", None)
        self.assertEqual(item["rewrite"]["state"], "pending")
        rw = rewrite.check(item, {"title": "Pick retro fixes", "lines": ["1. Rule 4: reject", "2. Rule 1: accept", "3. a", "4. b"]})
        self.assertEqual(rw["lines"], lines)

    def test_an_undo_while_the_rewrite_runs_is_kept(self):
        item = store.add_ask_item("ops", "urgent", "Refund EUR 12.40?", "Decision", "", [["a", "Yes"], ["b", "No"]],
                                  "a", "", "shop", None)
        rewrite.undo(item["id"])  # the detached process has not finished yet
        rewrite._set(item["id"], {"state": "done", "title": "x"}, rewrite.original_text(item))
        self.assertNotIn("rewrite", self.item(item["id"]))
        real = rewrite.call_model

        def undo_meanwhile(it):
            rewrite.undo(it["id"])
            return real(it)
        with mock.patch.object(rewrite, "call_model", side_effect=undo_meanwhile):  # the button's caller is told so
            with self.assertRaisesRegex(store.FactoryError, "nothing was stored"):
                rewrite.run(item["id"])
        self.assertNotIn("rewrite", self.item(item["id"]))

    def test_a_pending_rewrite_with_a_date_and_no_time_zone_reads_as_failed(self):
        self.assertEqual(rewrite.view({"state": "pending", "at": "2026-12-27T10:00:00"})["state"], "failed")

    def test_the_pm_memo_is_rewritten_without_its_live_snoozed_line(self):
        item = {"title": "Memo", "short": "", "context": "Merge #12 first.\nSnoozed, nothing to do: d1207 Refund.",
                "from": "pm"}
        self.assertTrue(rewrite.auto("pm"))
        self.assertEqual(rewrite.kept_values(item), ["#12"])
        self.assertEqual(rewrite.kept_values({**item, "from": "shop"}), ["#12", "d1207"])  # the page draws it live for pm only

    def test_mails_keep_the_agents_title(self):  # the model writes its title from the context, which no mail carries
        item = self.item(self.ask("Refund EUR 12.40?"))
        self.assertNotIn(item["rewrite"]["title"], notify._line(item))
        self.assertIn(item["title"], notify._line(item))

    def test_page_constants_match_the_server(self):
        html = open(build.TEMPLATE, encoding="utf-8").read()
        self.assertIn(f"RW_MAX={rewrite.PENDING_MAX}e3,RW_NEVER={json.dumps(list(rewrite.NEVER), separators=(",", ":"))};", html)
        self.assertIn("!RW_NEVER.includes(l.from)", html)  # and the page reads it (tests/test_rewrite_browser.mjs checks the row)

    def test_a_held_do_it_is_never_rewritten(self):  # its row names who Approve reaches, redrawn live by ask.today_row
        item = store.add_ask_item("ops", "action", "Do it: ship the fix", "", "", [["a", "Approve"], ["b", "Reject"]],
                                  "a", "", "ask", None)
        self.assertEqual(serve.save_rewrite({"id": item["id"]})[0], 400)
        self.assertNotIn("rewrite", self.item(item["id"]))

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
            self.assertEqual(serve.save_rewrite({"id": "d1"}), (400, {"error": rewrite.NO_LOGIN}))

    def test_an_added_instance_rewrites_with_its_own_model_key_only(self):
        item_id = self.ask("Refund EUR 12.40?")
        rewrite.undo(item_id)  # it landed rewritten on instance #1
        with mock.patch("sys.stdin", io.StringIO("sk-test-key\n")):
            secrets.set_secret(rewrite.MODEL_KEY)
        seen = {}
        real = rewrite.subprocess.run

        def spy(cmd, **kw):
            seen.update(kw["env"], cwd=kw["cwd"])
            return real(cmd, **kw)
        with mock.patch.object(store, "added_instance", return_value=True), mock.patch.object(rewrite.shutil, "which", return_value="/x"):
            self.assertEqual(rewrite._command(), ["claude", *rewrite.ADDED_ARGS])  # never the instance's inbox.rewrite.command
        self.assertEqual(rewrite.ADDED_ARGS[-2:], ("--setting-sources", "user"))  # no CLAUDE.md of the machine's tree
        with mock.patch.object(store, "added_instance", return_value=True), \
                mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "machine-key", "CLAUDE_CONFIG_DIR": "/machine",
                                             "GH_TOKEN": "machine-token"}), \
                mock.patch.object(rewrite, "_command", return_value=FAKE), \
                mock.patch.object(rewrite.subprocess, "run", side_effect=spy):
            self.assertTrue(rewrite.auto())
            self.assertEqual(rewrite.run(item_id)["state"], "done")
        self.assertEqual(seen["ANTHROPIC_API_KEY"], "sk-test-key")
        self.assertEqual(seen["HOME"], seen["cwd"])  # an empty temporary HOME: no path of the machine's tree
        self.assertFalse(os.path.exists(seen["cwd"]))  # removed afterwards
        self.assertEqual(seen["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertNotIn("CLAUDE_CONFIG_DIR", seen)
        self.assertNotIn("GH_TOKEN", seen)  # none of the server's other variables either
        self.assertFalse(seen["cwd"].startswith(store.path()))  # never inside the machine's tree: claude reads it and git
        self.assertEqual(seen["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"], "1")
        rewrite.undo(item_id)
        with mock.patch.object(store, "added_instance", return_value=True), mock.patch.object(rewrite, "_command", return_value=FAKE), \
                mock.patch.object(rewrite.subprocess, "run", side_effect=FileNotFoundError(2, "No such file", "/srv/x/claude")):
            rw = rewrite.run(item_id)
        self.assertEqual(rw["error"], "The rewrite could not start (No such file). The original text is kept.")  # no path

    def test_a_new_try_never_loses_a_good_rewrite(self):
        item_id = self.ask("Refund EUR 12.40?")
        done = self.item(item_id)["rewrite"]
        self.assertEqual(done["state"], "done")
        with mock.patch.object(rewrite, "call_model", side_effect=store.FactoryError("The rewrite timed out")):
            self.assertEqual(rewrite.run(item_id), done)
        self.assertEqual(self.item(item_id)["rewrite"], done)


if __name__ == "__main__":
    unittest.main()
