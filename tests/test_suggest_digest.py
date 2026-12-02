"""Unit tests for factory/suggest_digest.py."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import cli, config, org, store, suggest_digest, suggest_look, suggestions

NOW = datetime(2026, 11, 29, 18, 30, tzinfo=timezone.utc)


class TestSuggestDigest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"FACTORY_HOME": self.tmp.name})
        self.env.start()
        config.set_value("office.publicProducts", json.dumps(["alpha", "beta"]), as_json=True)
        store.write("products.json", {"acme": {"name": "Acme", "repos": ["o/r"]}})
        os.makedirs(store.path("products/acme/projects"), exist_ok=True)
        store.write("products/acme/projects/proj-alpha.json", {
            "id": "proj-alpha", "product": "acme", "kind": "run", "name": "Suggestions", "feat": "",
            "prio": 10, "next": [], "prs": [], "match": [], "createdAt": store.now_iso(),
        })
        config.set_value("office.suggestDigest.project", "proj-alpha")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _add(self, product, text, screened=1, email=None, ip_hash="iphash-secret-999", created_at=None):
        iid = suggestions.add_idea(product, text, email, ip_hash)
        with suggestions._connect() as conn:
            if created_at is not None:
                conn.execute(
                    "UPDATE ideas SET screened = ?, created_at = ? WHERE id = ?",
                    (screened, store.iso(created_at), iid),
                )
            else:
                conn.execute("UPDATE ideas SET screened = ? WHERE id = ?", (screened, iid))
            conn.commit()
        return iid

    def test_grouping_per_product_and_roadmap_fit(self):
        self._add("alpha", "Add dark mode toggle to settings", screened=1, created_at=NOW - timedelta(hours=2))
        self._add("alpha", "Please add a dark mode toggle in settings!", screened=1, created_at=NOW - timedelta(hours=1))
        self._add("alpha", "Export monthly invoices as CSV", screened=1, created_at=NOW - timedelta(hours=1))
        self._add("beta", "Add dark mode toggle to settings", screened=1, created_at=NOW - timedelta(hours=1))
        # Pending idea (screened=0) must be skipped
        self._add("alpha", "Pending idea should not appear", screened=0, created_at=NOW - timedelta(minutes=30))
        # Older than 24 h must be excluded on first run
        self._add("alpha", "Very old idea from last week", screened=1, created_at=NOW - timedelta(hours=30))

        calls = []

        def fake_look(product, text):
            calls.append((product, text))
            if product == "alpha" and "dark mode" in text.lower():
                return {"fit": "Close to a planned item: Dark mode", "effort": "About a day", "source": "jev"}
            return None

        with mock.patch.object(suggest_look, "first_look", side_effect=fake_look):
            summary, text = suggest_digest.run(now=NOW)

        self.assertTrue(summary["posted"])
        self.assertEqual(summary["count"], 4)
        self.assertEqual(len(calls), 3)  # 2 alpha groups + 1 beta group

        items = store.inbox()["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["kind"], "applied")
        self.assertEqual(item["from"], "suggest-digest")
        self.assertEqual(item["reco"], "seen")
        self.assertEqual(item["options"], [["seen", "Seen"]])
        self.assertEqual(item["project"], "proj-alpha")
        self.assertEqual(item["title"], "Read 4 new office suggestions")
        self.assertLess(len(item["title"]), 80)

        ctx = item["context"]
        self.assertIn("1. alpha · #1, #2 · 2 similar · status: under-review", ctx)
        self.assertIn("Add dark mode toggle to settings", ctx)
        self.assertIn("Roadmap fit: Close to a planned item: Dark mode.", ctx)
        self.assertIn("2. alpha · #3 · status: under-review", ctx)
        self.assertIn("Export monthly invoices as CSV", ctx)
        self.assertIn("Roadmap fit: fit unknown.", ctx)
        self.assertIn("3. beta · #4 · status: under-review", ctx)
        self.assertIn("factory suggestions list", ctx)
        self.assertNotIn("projects/suggestions", ctx)
        self.assertNotIn("Pending idea", ctx)
        self.assertNotIn("Very old idea", ctx)
        self.assertIn("ok:", text)

    def test_held_section_and_no_first_look_for_held(self):
        self._add("alpha", "Add keyboard shortcuts for navigation", screened=1, created_at=NOW - timedelta(hours=1))
        held_id = self._add("beta", "Visit example.com for details\non new pricing", screened=2, created_at=NOW - timedelta(hours=1))

        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}) as m:
            summary, _ = suggest_digest.run(now=NOW)

        self.assertEqual(m.call_count, 1)  # only the passed group, never the held idea
        item = store.inbox()["items"][0]
        self.assertEqual(item["title"], "Read 2 new office suggestions (1 held)")
        ctx = item["context"]
        self.assertIn("Held for review (not public yet):", ctx)
        self.assertIn(f"- #{held_id} beta · status: under-review: Visit [link] for details on new pricing", ctx)
        self.assertIn("factory suggestions pass <id> / factory suggestions hide <id>", ctx)

    def test_nothing_new_posts_nothing(self):
        with mock.patch.object(suggest_look, "first_look") as m:
            summary, text = suggest_digest.run(now=NOW)
        self.assertFalse(summary["posted"])
        self.assertEqual(text, "no new suggestions")
        self.assertEqual(store.inbox()["items"], [])
        self.assertIsNone(config.get("office.suggestDigest.lastRunAt"))
        m.assert_not_called()

    def test_second_run_same_day_posts_nothing(self):
        self._add("alpha", "Support offline queue sync", screened=1, created_at=NOW - timedelta(hours=2))
        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}) as m:
            s1, _ = suggest_digest.run(now=NOW)
            self._add("alpha", "Another suggestion later same day", screened=1, created_at=NOW - timedelta(minutes=1))
            s2, t2 = suggest_digest.run(now=NOW + timedelta(minutes=5))

        self.assertTrue(s1["posted"])
        self.assertFalse(s2["posted"])
        self.assertEqual(t2, "already posted today")
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(m.call_count, 1)

    def test_window_moves_across_days(self):
        id1 = self._add("alpha", "First day suggestion one", screened=1, created_at=NOW - timedelta(hours=3))
        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}):
            s1, _ = suggest_digest.run(now=NOW)
        self.assertTrue(s1["posted"])
        self.assertEqual(config.get("office.suggestDigest.lastId"), id1)

        day2 = NOW + timedelta(days=1)
        id2 = self._add("beta", "Second day suggestion two", screened=1, created_at=day2 - timedelta(hours=2))
        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}):
            s2, _ = suggest_digest.run(now=day2)
        self.assertTrue(s2["posted"])
        self.assertEqual(s2["count"], 1)
        self.assertEqual(config.get("office.suggestDigest.lastId"), id2)

        items = store.inbox()["items"]
        self.assertEqual(len(items), 2)
        self.assertNotIn("First day suggestion", items[1]["context"])
        self.assertIn("Second day suggestion two", items[1]["context"])

    def test_dry_run_writes_no_state_and_calls_no_first_look(self):
        self._add("alpha", "Allow custom webhook retries", screened=1, created_at=NOW - timedelta(hours=1))
        self._add("beta", "Visit bad.example.org today", screened=2, created_at=NOW - timedelta(hours=1))

        with mock.patch.object(suggest_look, "first_look") as m:
            summary, text = suggest_digest.run(dry=True, now=NOW)

        m.assert_not_called()
        self.assertFalse(summary["posted"])
        self.assertTrue(summary["dry"])
        self.assertIn("Read 2 new office suggestions (1 held)", text)
        self.assertIn("fit not checked", text)
        self.assertEqual(store.inbox()["items"], [])
        self.assertIsNone(config.get("office.suggestDigest.lastId"))
        self.assertIsNone(config.get("office.suggestDigest.lastRunAt"))

    def test_twenty_call_cap(self):
        for i in range(25):
            # Distinct words > 3 chars so none group together
            self._add(
                "alpha",
                f"Unique feature alpha{i:02d} capability module{i:02d} widget{i:02d}",
                screened=1,
                created_at=NOW - timedelta(hours=1),
            )

        with mock.patch.object(
            suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}
        ) as m:
            summary, _ = suggest_digest.run(now=NOW)

        self.assertEqual(m.call_count, 20)
        item = store.inbox()["items"][0]
        self.assertEqual(item["context"].count("fit not checked"), 5)
        self.assertEqual(item["context"].count("Not on the public roadmap yet."), 20)
        self.assertEqual(len(summary["groups"]), 25)

    def test_no_email_or_hashes_and_truncates_newlines(self):
        long_text = "Line one\nLine two " + ("x" * 100)
        self._add(
            "alpha",
            long_text,
            screened=1,
            email="private-user@example.com",
            ip_hash="secret-ip-hash-xyz",
            created_at=NOW - timedelta(hours=1),
        )
        self._add(
            "beta",
            "Held line\nsecond line " + ("y" * 100),
            screened=2,
            email="held-user@example.com",
            ip_hash="secret-ip-hash-abc",
            created_at=NOW - timedelta(hours=1),
        )
        config.set_value("office.suggestDigest.project", "proj-alpha")

        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}):
            suggest_digest.run(now=NOW)

        item = store.inbox()["items"][0]
        blob = json.dumps(item)
        self.assertEqual(item["project"], "proj-alpha")
        self.assertNotIn("private-user@example.com", blob)
        self.assertNotIn("held-user@example.com", blob)
        self.assertNotIn("secret-ip-hash", blob)
        self.assertIn("Line one Line two " + ("x" * 100), item["context"])
        self.assertIn("Held line second line " + ("y" * 100), item["context"])

    def test_word_boundary_clip_and_hidden_suggestions_skipped(self):
        long_words = " ".join(["feature"] * 60)  # > 300 chars with word boundaries
        vis_id = self._add("alpha", long_words, screened=1, created_at=NOW - timedelta(hours=2))
        hid_id = self._add("alpha", "Secret hidden suggestion should never appear", screened=1, created_at=NOW - timedelta(hours=1))
        hid_held_id = self._add("beta", "Hidden held suggestion", screened=2, created_at=NOW - timedelta(hours=1))
        suggestions.hide(hid_id)
        suggestions.hide(hid_held_id)

        with mock.patch.object(suggest_look, "first_look", return_value={"fit": "Not on the public roadmap yet."}):
            summary, _ = suggest_digest.run(now=NOW)
        self.assertTrue(summary["posted"])
        self.assertEqual(summary["count"], 1)
        ctx = store.inbox()["items"][0]["context"]
        self.assertIn(f"#{vis_id}", ctx)
        self.assertIn("feature...", ctx)
        self.assertNotIn("featur...", ctx)
        self.assertNotIn("Secret hidden suggestion", ctx)
        self.assertNotIn("Hidden held suggestion", ctx)

    def test_only_hidden_suggestions_produce_no_item(self):
        hid1 = self._add("alpha", "Hidden passed idea", screened=1, created_at=NOW - timedelta(hours=1))
        hid2 = self._add("beta", "Hidden held idea", screened=2, created_at=NOW - timedelta(hours=1))
        suggestions.hide(hid1)
        suggestions.hide(hid2)
        with mock.patch.object(suggest_look, "first_look") as fl:
            summary, text = suggest_digest.run(now=NOW)
        fl.assert_not_called()
        self.assertFalse(summary["posted"])
        self.assertEqual(text, "no new suggestions")
        self.assertEqual(store.inbox()["items"], [])

    def test_project_unset_or_missing_fails_before_first_look_and_writes_nothing(self):
        self._add("alpha", "Add dark mode toggle to settings", screened=1, created_at=NOW - timedelta(hours=1))
        for value in ("", "no-such-project"):
            config.set_value("office.suggestDigest.project", value)
            with mock.patch.object(suggest_look, "first_look") as fl:
                with self.assertRaises(store.FactoryError):
                    suggest_digest.run(now=NOW)
                fl.assert_not_called()
            self.assertEqual(store.inbox()["items"], [])
            self.assertIsNone(config.get("office.suggestDigest.lastId"))

    def test_held_text_masks_contact_details(self):
        self._add("alpha", "mail me at held-user@example.com or +33 6 12 34 56 78, see shop.example.com",
                  screened=2, created_at=NOW - timedelta(hours=1))
        suggest_digest.run(now=NOW)
        ctx = store.inbox()["items"][0]["context"]
        self.assertNotIn("held-user@example.com", ctx)
        self.assertNotIn("12 34 56", ctx)
        self.assertNotIn("shop.example.com", ctx)
        self.assertIn("[email]", ctx)

    def test_mask_folds_hidden_characters_and_keeps_dates(self):
        m = suggest_digest._mask_contacts
        self.assertEqual(m("mail held\u200b@example.com now"), "mail [email] now")
        self.assertEqual(m("mail user\uff20example\uff0ecom now"), "mail [email] now")
        self.assertNotIn("shop", m("see shop\u2060.example.com"))
        for name in ("j\u00f6hn", "\u674e", "jos\u00e9.garcia"):
            self.assertEqual(m(f"write {name}@example.com now"), "write [email] now")
        self.assertEqual(m("Release 2026-11-29 please"), "Release 2026-11-29 please")
        self.assertEqual(m("call +33 6 12 34 56 78 today"), "call [phone] today")
        self.assertEqual(m("node.js and v2.0, e.g. index.html"), "node.js and v2.0, e.g. index.html")

    def test_passed_group_text_is_masked_too(self):
        self._add("alpha", "Ping me on +33 6 12 34 56 78 about dark mode", screened=1, created_at=NOW - timedelta(hours=1))
        with mock.patch.object(suggest_look, "first_look", return_value=None):
            suggest_digest.run(now=NOW)
        ctx = store.inbox()["items"][0]["context"]
        self.assertIn("[phone]", ctx)
        self.assertNotIn("56 78", ctx)

    def test_cli_dry_run_and_json_and_org_cron(self):
        self._add("alpha", "Improve filter performance", screened=1, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        out = io.StringIO()
        with mock.patch.object(suggest_look, "first_look") as m, contextlib.redirect_stdout(out):
            code = cli.main(["suggestions", "digest", "--dry-run", "--json"])
        self.assertEqual(code, 0)
        m.assert_not_called()
        parsed = json.loads(out.getvalue())
        self.assertTrue(parsed["dry"])
        self.assertEqual(parsed["count"], 1)

        agents = {a["id"]: a for a in org.REGISTRY}
        self.assertIn("suggest-digest", agents)
        self.assertEqual(agents["suggest-digest"]["at"], ["18:30"])
        self.assertEqual(agents["suggest-digest"]["reports"], "pm")
        self.assertEqual(agents["suggest-digest"]["grp"], "Intake")
        self.assertEqual(agents["suggest-digest"]["cli"], "factory suggestions digest")

        crontab_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "deploy", "crontab.txt")
        with open(crontab_path, encoding="utf-8") as f:
            crontab = f.read()
        self.assertIn("# factory-suggest-digest", crontab)
        self.assertIn("30 18 * * *", crontab)
        self.assertIn("factory suggestions digest", crontab)

    def test_mask_contacts_strips_glued_urls_and_markdown_links(self):
        self._add(
            "alpha",
            "Idea with foohttps://evil.example/x and [click](https://evil.example/y) and ht\u200btps://evil.example/z",
            screened=2,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        res, _ = suggest_digest.run(dry=True, now=datetime.now(timezone.utc))
        ctx = res["context"]
        self.assertNotIn("http://", ctx.lower())
        self.assertNotIn("https://", ctx.lower())
        self.assertNotIn("evil.example", ctx.lower())


if __name__ == "__main__":
    unittest.main()
