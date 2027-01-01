"""Tests for multi-provider token telemetry reading, decoding, cost, and history bucketing."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import store, t3, tokens


def encode_varint(val):
    buf = bytearray()
    while val >= 0x80:
        buf.append((val & 0x7F) | 0x80)
        val >>= 7
    buf.append(val & 0x7F)
    return bytes(buf)


def encode_varint_field(fn, val):
    return encode_varint((fn << 3) | 0) + encode_varint(val)


def encode_bytes_field(fn, b):
    return encode_varint((fn << 3) | 2) + encode_varint(len(b)) + b


def craft_antigravity_blob(prompt=1000, cand=200, cached=400, thought=50, sec=1793277000, model=b"gemini-3.8-flash-high"):
    usage = (encode_varint_field(2, prompt) +
             encode_varint_field(3, cand) +
             encode_varint_field(5, cached) +
             encode_varint_field(9, thought))
    f9_4 = encode_varint_field(1, sec)
    f9 = encode_bytes_field(4, f9_4)
    f1 = (encode_bytes_field(4, usage) +
          encode_bytes_field(9, f9) +
          encode_bytes_field(21, model))
    return encode_bytes_field(1, f1)


class AntigravityDecoderTest(unittest.TestCase):
    def test_decode_crafted_blob(self):
        blob = craft_antigravity_blob(prompt=1234, cand=56, cached=789, thought=12, sec=1793277123, model=b"gemini-3.8-flash-high")
        res = tokens.decode_antigravity_blob(blob)
        self.assertIsNotNone(res)
        self.assertEqual(res["model"], "gemini-3.8-flash-high")
        self.assertEqual(res["prompt"], 1234)
        self.assertEqual(res["cand"], 56)
        self.assertEqual(res["cached"], 789)
        self.assertEqual(res["thought"], 12)
        self.assertEqual(res["sec"], 1793277123)

    def test_decode_empty_or_truncated(self):
        self.assertIsNone(tokens.decode_antigravity_blob(b""))
        self.assertIsNone(tokens.decode_antigravity_blob(b"\x00\x01\x02"))


class ModelCostTest(unittest.TestCase):
    def test_known_claude_model(self):
        # Sonnet 5.5: input $2/M, output $10/M, cache_read $0.10/M, cache_write $2.50/M
        cost = tokens.model_cost("claude-sonnet-5-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(cost, 2.0 + 10.0 + 0.10 + 2.50)

    def test_all_official_claude_prices(self):
        # claude-opus-5-5: 4/20, read 0.20, write 5.0
        c = tokens.model_cost("claude-opus-5-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 4.0 + 20.0 + 0.20 + 5.0)

        # claude-opus-5: 5/25, read 0.50, write 6.25
        c = tokens.model_cost("claude-opus-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 5.0 + 25.0 + 0.50 + 6.25)

        # claude-sonnet-4-6: 3/15, read 0.30, write 3.75
        c = tokens.model_cost("claude-sonnet-4-6", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 3.0 + 15.0 + 0.30 + 3.75)

        # claude-haiku-5-5: 0.10/0.50, read 0.01, write 0.125
        c = tokens.model_cost("claude-haiku-5-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 0.10 + 0.50 + 0.01 + 0.125)

        # claude-haiku-4-5: 1/5, read 0.10, write 1.25
        c = tokens.model_cost("claude-haiku-4-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 1.0 + 5.0 + 0.10 + 1.25)

        # claude-fable-5-1: 10/50, read 0.25, write 12.50
        c = tokens.model_cost("claude-fable-5-1", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 10.0 + 50.0 + 0.25 + 12.50)

    def test_unpriced_models_return_none(self):
        # Gemini, big-pickle, kimi, gpt-4o, deepseek: no official first-party price source -> None ("—")
        for m in ("gemini-3.8-flash-high", "gemini-3-pro", "big-pickle", "kimi-k2", "gpt-4o", "deepseek-v4.1-flash-free"):
            self.assertIsNone(tokens.model_cost(m, 1_000_000, 500_000), f"Expected None for {m}")

    def test_no_substring_fallback_pricing(self):
        # Empty string, generic prefixes, or random substrings must return None, not match Opus
        self.assertIsNone(tokens.model_cost("", 1000, 1000))
        self.assertIsNone(tokens.model_cost("claude", 1000, 1000))
        self.assertIsNone(tokens.model_cost("opus", 1000, 1000))
        self.assertIsNone(tokens.model_cost("sonnet", 1000, 1000))

    def test_model_alias(self):
        # claude-haiku-4-5-20251001 should resolve via alias map to claude-haiku-4-5
        self.assertEqual(tokens.canonical_model("claude/claude-haiku-4-5-20251001-thinking"), "claude-haiku-4-5")
        c = tokens.model_cost("claude-haiku-4-5-20251001", 1_000_000, 1_000_000)
        self.assertAlmostEqual(c, 1.0 + 5.0)

    def test_fable_5_2_and_thinking_variants(self):
        self.assertAlmostEqual(tokens.model_cost("claude-fable-5-2", 1_000_000, 1_000_000, 1_000_000, 1_000_000),
                               8.0 + 40.0 + 0.20 + 10.0)
        self.assertEqual(tokens.model_cost("claude-opus-4-6-thinking", 1000, 500),
                         tokens.model_cost("claude-opus-4-6", 1000, 500))
        self.assertIsNone(tokens.model_cost("gemini-4-argon-thinking", 1000, 500))

    def test_unknown_model_returns_none(self):
        self.assertIsNone(tokens.model_cost("mysterious-custom-llm-v1", 1000, 1000))

    def test_eur_rate_constant(self):
        self.assertEqual(tokens.EUR_USD_RATE, 0.92)


class ClaudeUsageCacheTest(unittest.TestCase):
    # Row shapes copied from real caches, ids replaced:
    # [ms, model, session, input, cache read, cache write, output, reasoning, dedupe key, ...]
    V17_ROWS = [
        [1793993871229, 1, 1, 2, 255555, 715, 1174, 0, "msg_a:req_a", None, 0, None, None, 715],
        [1794678351864, 0, 0, 2, 341825, 1332, 568, 0, "msg_b:req_b", None, 0, None],
    ]
    MODELS = ["claude-opus-5-5", "claude-sonnet-5-5"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, ".t3", "userdata")
        os.makedirs(self.dir)
        env = mock.patch.dict(os.environ, {"HOME": self.tmp.name, "FACTORY_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FACTORY_USAGE_CACHE", None)

    def write(self, version, rows):
        entry = {"s": 100, "m": 1.5, "p": "claude", "r": rows, "t": [], "mr": 0, "o": 100, "gl": 64, "gh": 1, "cs": None}
        doc = {"files": {"/x/a.jsonl": entry}, "sources": {}, "coveredSince": {}, "version": version,
               "models": self.MODELS, "sessions": ["sess-a", "sess-b"]}
        path = os.path.join(self.dir, f"usage-scan-cache-v{version}.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        return path

    def load(self, cache_data=None, now=None):
        warnings = []
        events, _ = tokens.load_claude_events(0, warnings, now, cache_data)
        return events, warnings

    def test_v9_and_v17_rows_parse_and_price(self):
        results = []
        for version, rows in ((9, [r[:9] for r in self.V17_ROWS]), (17, self.V17_ROWS)):
            path = self.write(version, rows)
            events, warnings = self.load()
            self.assertEqual(warnings, [])
            results.append(events)
            os.unlink(path)
        counts = [[{k: v for k, v in e.items() if k not in ("cost", "cache_write_1h")} for e in r] for r in results]
        self.assertEqual(counts[0], counts[1])
        self.assertEqual([e["session_id"] for e in results[1]], ["sess-b", "sess-a"])
        # sonnet 5.5: 2 in, 1174 out, 255555 read, 715 write; opus 5.5: 2 in, 568 out, 341825 read, 1332 write
        # v17 says the sonnet write is a 1-hour one ($4.00/M); a v9 row has no such column ($2.50/M)
        for events, sonnet_write in zip(results, (2.5, 4.0)):
            self.assertAlmostEqual(sum(e["cost"] for e in events),
                                   (2 * 2 + 1174 * 10 + 255555 * 0.1 + 715 * sonnet_write
                                    + 2 * 4 + 568 * 20 + 341825 * 0.2 + 1332 * 5) / 1e6)

    def test_one_hour_cache_writes_cost_twice_input(self):
        # 1000 written, 400 of them for 1 hour; then a row claiming more 1-hour tokens than it wrote
        rows = [[1793993871229, 0, 0, 0, 0, 1000, 0, 0, "a", None, 0, None, None, 400],
                [1793993871230, 0, 0, 0, 0, 0, 0, 0, "b", None, 0, None, None, 99]]
        self.write(17, rows)
        saved = {}
        for _ in ("parsed", "saved events"):
            events, _warnings = self.load(saved)
            self.assertAlmostEqual(sum(e["cost"] for e in events), (600 * 5.0 + 400 * 8.0) / 1e6)
        # events saved before the column existed must be parsed again
        with mock.patch.object(tokens.store, "path", return_value=os.path.join(self.dir, "tokens-cache.json")):
            with open(tokens.store.path("tokens-cache.json"), "w") as f:
                json.dump({"version": 2, "claude": saved["claude"], "antigravity": {}}, f)
            self.assertEqual(tokens.load_tokens_cache()["claude"], {})

    def test_cache_older_than_a_day_warns_on_both_paths(self):
        path = self.write(17, self.V17_ROWS)
        written = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)
        os.utime(path, (written.timestamp(),) * 2)
        saved = {}
        for _ in ("parsed", "saved events"):
            events, warnings = self.load(saved, written + timedelta(hours=25))
            self.assertEqual(len(events), 2)
            self.assertEqual(warnings, ["Claude usage cache last written 2026-11-18: "
                                        "open T3's usage view to refresh it"])
        self.assertEqual(self.load(saved, written + timedelta(hours=23))[1], [])

    def test_every_claude_row_is_checked_and_newer_versions_warn(self):
        good = self.V17_ROWS[1]
        bad_entries = {
            "inserted column": {"p": "claude", "r": [good, good[:3] + [0] + good[3:]]},
            "text in a number": {"p": "claude", "r": [good + [None, "715"]]},
            "float index": {"p": "claude", "r": [[good[0], 0.0] + good[2:]]},
            "row not a list": {"p": "claude", "r": [{"ms": 1}]},
            "r not a list": {"p": "claude", "r": 5},
            "no p": {"r": [good]},
        }
        path = self.write(tokens.CLAUDE_LAYOUT_CHECKED + 1, self.V17_ROWS)
        with open(path) as f:
            doc = json.load(f)
        doc["files"].update(bad_entries)
        with open(path, "w") as f:
            json.dump(doc, f)
        saved = {}
        for _ in ("parsed", "saved events"):
            events, warnings = self.load(saved, datetime.now(timezone.utc))
            self.assertEqual(len(events), 2)  # the sound entry still counts
            self.assertIn("6 of 7 file entries skipped", warnings[0])
            self.assertIn(f"newer than v{tokens.CLAUDE_LAYOUT_CHECKED}", warnings[1])

    def test_last_written_cache_wins(self):
        stale = self.write(18, self.V17_ROWS[:1])  # left behind by a downgraded T3
        older = self.write(9, self.V17_ROWS[:1])
        newest = self.write(17, self.V17_ROWS)
        for path, mtime in ((older, 1000), (stale, 2000), (newest, 3000)):
            os.utime(path, (mtime, mtime))
        self.assertEqual(tokens.cache_path(), newest)
        self.assertEqual(len(self.load()[0]), 2)
        gone = os.path.join(self.dir, "usage-scan-cache-v99.json")  # listed by glob, deleted before stat
        with mock.patch.object(tokens.glob, "glob", return_value=[gone, newest]):
            self.assertEqual(tokens.cache_path(), newest)

    def test_missing_unreadable_or_reshaped_cache_warns(self):
        self.assertIn("not found", self.load()[1][0])
        path = self.write(17, self.V17_ROWS)
        with open(path, "w") as f:
            f.write("{not json")
        self.assertIn("unreadable", self.load()[1][0])
        self.write(18, [{"ms": 1793993871229, "input": 2}])
        events, warnings = self.load()
        self.assertEqual(events, [])
        self.assertIn("format changed", warnings[0])

    # T3 v23: the cache stays as it was and <cache>.changes holds what changed since
    @staticmethod
    def row(ms, model, session, output, key):
        return [ms, model, session, 1, 0, 0, output, 0, key, None, 0, None]

    def write_v23(self, files, name="usage-scan-cache-v23.json", mtime=None, models=MODELS,
                  sessions=("sess-a", "sess-b"), base_id="base-1", **extra):
        doc = {"files": {p: {"p": "claude", "t": [], **f} for p, f in files.items()}, "baseId": base_id,
               "version": 23, "models": list(models), "sessions": list(sessions), **extra}
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            json.dump(doc, f)
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def write_changes(self, files, **kw):
        kw = {"models": ["claude-haiku-4-5", "claude-opus-5-5"], "sessions": ["sess-c", "sess-a"], **kw}
        return self.write_v23(files, "usage-scan-cache-v23.json.changes", **kw)

    def seen(self, saved=None, now=None):
        events, warnings = self.load(saved, now)
        return sorted((e["session_id"], e["model"], e["output"]) for e in events), warnings

    @staticmethod
    def proj(now, **sessions):
        """T3 projections with one Claude thread per session: session=(run status, hours since the run ended)."""
        ids = [s.replace("_", "-") for s in sessions]
        return {"tid_by_native": {s: "t-" + s for s in ids}, "native_by_tid": {"t-" + s: [s] for s in ids},
                "native_driver": dict.fromkeys(ids, "claudeAgent"),
                "native_account": dict.fromkeys(ids, "claude-1"),
                "runs_by_tid": {"t-" + s: [{"status": st, "instance": "claude-1", "completed": now - timedelta(hours=h),
                                            "requested": now - timedelta(hours=h, minutes=10)}]
                                for s, (st, h) in zip(ids, sessions.values())}}

    def test_session_gap_names_sessions_without_usage(self):
        now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
        at5h = (now - timedelta(hours=5)).timestamp()
        events = [{"session_id": "sess-a", "time": at5h}]

        def gap(proj, at=now):
            return tokens.session_gap(proj, events, at, now)
        self.assertIsNone(gap(self.proj(now, sess_a=("completed", 5))))
        self.assertIn("1 of 2 Claude sessions", gap(self.proj(now, sess_a=("completed", 5), sess_b=("completed", 5))))
        for why, run in {"failed": ("failed", 5), "older than the window": ("completed", 24 * 8),
                         "ended just before the scan": ("completed", 0.5)}.items():
            with self.subTest(why):
                self.assertIsNone(gap(self.proj(now, sess_a=("completed", 5), sess_b=run)))
        lone = self.proj(now, sess_b=("completed", 5))
        self.assertIsNone(gap(lone, at=now - timedelta(hours=9)))  # ran after the scan: an old scan has its own warning
        self.assertIsNone(gap(lone, at=None))
        self.assertIsNone(gap({**lone, "native_driver": {"sess-b": "codex"}}))
        many = self.proj(now, sess_b=("completed", 5))
        for i in range(5):
            one = self.proj(now, **{f"sess_{i}": ("completed", 5)})
            for k in many:
                many[k].update(one[k])
            events.append({"session_id": f"sess-{i}", "time": at5h})
        self.assertIsNone(gap(many))  # one odd session among many is not a broken reader

    def test_session_gap_looks_at_the_latest_run_of_the_right_session(self):
        now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
        old = [{"session_id": "sess-a", "time": (now - timedelta(hours=50)).timestamp()}]
        resumed = self.proj(now, sess_a=("completed", 5))
        resumed["runs_by_tid"]["t-sess-a"] += self.proj(now, sess_a=("completed", 50))["runs_by_tid"]["t-sess-a"]
        self.assertIn("1 of 1", tokens.session_gap(resumed, old, now, now))  # its older usage does not cover the new run

        at = now - timedelta(hours=5, minutes=10)  # the new run began 15 seconds after the one before it ended
        resumed["runs_by_tid"]["t-sess-a"][1].update(requested=at - timedelta(hours=1), completed=at - timedelta(seconds=15))
        before = [{"session_id": "sess-a", "time": at.timestamp() - 15}]
        self.assertIn("1 of 1", tokens.session_gap(resumed, before, now, now))
        self.assertIsNone(tokens.session_gap(resumed, [{"session_id": "sess-a", "time": at.timestamp() - 5}], now, now))

        # nor does the usage of a run that is not judged itself, because it began before the week did
        at = now - timedelta(days=7) + timedelta(seconds=5)
        resumed["runs_by_tid"]["t-sess-a"] = [
            {"status": "completed", "instance": "claude-1", "requested": a, "completed": b}
            for a, b in ((at - timedelta(hours=1), at - timedelta(seconds=3)), (at, at + timedelta(minutes=1)))]
        before = [{"session_id": "sess-a", "time": at.timestamp() - 4}]
        self.assertIn("1 of 1", tokens.session_gap(resumed, before, now, now))

        # a thread handed from one account to another has two sessions, each with its own runs
        moved = self.proj(now, sess_a=("completed", 50))
        moved["native_by_tid"]["t-sess-a"].append("sess-b")
        moved["tid_by_native"]["sess-b"] = "t-sess-a"
        moved["native_driver"]["sess-b"] = "claudeAgent"
        moved["native_account"]["sess-b"] = "claude-2"
        moved["runs_by_tid"]["t-sess-a"].append({"status": "completed", "instance": "claude-2",
                                                 "requested": now - timedelta(hours=6), "completed": now - timedelta(hours=5)})
        self.assertIn("1 of 2", tokens.session_gap(moved, old, now, now))
        moved["native_account"].clear()  # whose run it was is not known: say nothing
        self.assertIsNone(tokens.session_gap(moved, old, now, now))

    def check_scan(self, proj, now, added=False):
        with mock.patch.object(t3, "connect", return_value=mock.MagicMock()), \
                mock.patch.object(store, "added_instance", return_value=added), \
                mock.patch.object(t3, "load_projections", return_value=proj):
            return tokens.check_scan(now)

    def test_doctor_fails_on_every_token_warning(self):
        now = datetime.now(timezone.utc)
        ms = int((now - timedelta(hours=5)).timestamp() * 1000)
        good = {"/a": {"r": [self.row(ms, 0, 0, 10, "a1")]}}
        ran = self.proj(now, sess_a=("completed", 5))
        with self.assertRaisesRegex(store.FactoryError, "not found"):
            self.check_scan(ran, now)
        self.write_v23(good)
        later = now + timedelta(seconds=5)
        self.assertIn("scanned", self.check_scan(ran, later))
        with self.assertRaisesRegex(store.FactoryError, "1 of 1 Claude sessions"):
            self.check_scan(self.proj(now, sess_b=("completed", 5)), later)
        # T3's sessions are the machine's: an added instance is not told about them
        line = self.check_scan(self.proj(now, sess_b=("completed", 5)), later, added=True)
        self.assertIn("scanned", line)
        self.assertNotIn(self.dir, line)
        with self.assertRaisesRegex(store.FactoryError, "last written"):
            self.check_scan(ran, now + timedelta(hours=25))
        self.write_v23({**good, "/odd": {"r": "x"}})
        with self.assertRaisesRegex(store.FactoryError, "format changed"):
            self.check_scan(ran, later)
        self.write_v23(good)
        with mock.patch.object(t3, "connect", side_effect=store.FactoryError("no T3")), \
                mock.patch.object(store, "added_instance", return_value=False):
            self.assertIn("scanned", tokens.check_scan(later))  # the "t3 database" check says that one

    def test_changes_replace_add_and_drop_files(self):
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]},
                        "/gone": {"r": [self.row(1000, 1, 1, 20, "g1")]},
                        "/kept": {"r": [self.row(1000, 1, 1, 30, "k1")]}})
        # /a grew and /new is new; both index the lists of the changes file. /gone is in no run of `order`.
        changed = {"/new": {"r": [self.row(2000, 0, 0, 40, "n1")]},
                   "/a": {"r": [self.row(1000, 1, 1, 10, "a1"), self.row(2000, 1, 1, 50, "a2")]}}
        kept = [("sess-a", "claude-opus-5-5", 10), ("sess-a", "claude-opus-5-5", 50),
                ("sess-b", "claude-sonnet-5-5", 30), ("sess-c", "claude-haiku-4-5", 40)]
        gone = ("sess-b", "claude-sonnet-5-5", 20)
        self.write_changes(changed, order=[[0, 1], [3, 1], [2, 1]])
        self.assertEqual(self.seen(), (kept, []))
        self.write_changes(changed)  # no `order`: every file is still there
        self.assertEqual(self.seen(), (sorted(kept + [gone]), []))
        for order in ([[0, 9]], [[-1, 1]], [[0, 0]], [[0]], "x"):
            with self.subTest(order=order):
                self.write_changes(changed, order=order)
                events, warnings = self.seen()
                self.assertEqual(events, sorted(kept + [gone]))
                self.assertIn("order of files", warnings[0])

    def test_changes_for_another_base_or_unreadable_leave_the_cache_as_it_is(self):
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}})
        base = [("sess-a", "claude-opus-5-5", 10)]
        changed = {"/a": {"r": [self.row(1000, 1, 1, 99, "a1")]}}
        path = self.write_changes(changed, base_id="base-0")
        self.assertEqual(self.seen(), (base, []))
        for text in ("{not json", "[]"):
            with self.subTest(text=text):
                with open(path, "w") as f:
                    f.write(text)
                events, warnings = self.seen()
                self.assertEqual(events, base)
                self.assertIn("newer Claude usage is missing", warnings[0])

    def test_a_broken_changed_entry_keeps_the_old_one_and_the_rest_still_applies(self):
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}, "/gone": {"r": [self.row(1000, 1, 1, 20, "g1")]}})
        for broken in (self.row(1000, -1, 1, 99, "a1"), self.row(1000, 1, -1, 99, "a1"), self.row(1000, 2, 1, 99, "a1")):
            with self.subTest(broken=broken):
                self.write_changes({"/a": {"r": [broken]}}, order=[[0, 1]])
                events, warnings = self.seen()
                self.assertEqual(events, [("sess-a", "claude-opus-5-5", 10)])
                self.assertIn("1 of 1 file entries skipped", warnings[0])

    def test_changes_count_as_the_last_write(self):
        day = 86400
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}}, mtime=10 * day)
        other = self.write(22, self.V17_ROWS)
        os.utime(other, (11 * day,) * 2)
        now = datetime.fromtimestamp(12 * day, timezone.utc)
        saved = {}
        for output in (20, 30):  # the second change must not be hidden by the saved events
            self.write_changes({"/a": {"r": [self.row(1000, 1, 1, output, "a1")]}}, mtime=12 * day + output)
            self.assertEqual(self.seen(saved, now), ([("sess-a", "claude-opus-5-5", output)], []))
        self.assertEqual(tokens.load()[1].timestamp(), 12 * day + 30)
        self.assertEqual(tokens._usage_cache_written().timestamp(), 12 * day + 30)

    def test_changes_left_behind_count_for_nothing(self):
        day = 86400
        now = datetime.fromtimestamp(12 * day, timezone.utc)
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}}, mtime=10 * day)
        self.write_changes({"/a": {"r": "broken"}}, base_id="older", mtime=12 * day)
        saved, home = {}, os.path.join(self.dir, "tokens-cache.json")
        for _ in ("parsed", "saved events"):
            events, warnings = self.seen(saved, now)
            self.assertEqual(events, [("sess-a", "claude-opus-5-5", 10)])
            self.assertEqual(warnings, ["Claude usage cache last written 1970-01-11: open T3's usage view to refresh it"])
        with mock.patch.object(tokens.store, "path", return_value=home):
            tokens.save_tokens_cache({**saved, "antigravity": {}})
            self.assertEqual(tokens._usage_cache_written().timestamp(), 10 * day)

    def test_a_session_or_model_that_is_no_name_drops_the_entry(self):
        good = {"r": [self.row(1000, 0, 0, 10, "a1")]}
        for lists in ({"sessions": ["sess-a", []]}, {"models": ["claude-opus-5-5", {}]}):
            with self.subTest(lists=lists):
                self.write_v23({"/a": good, "/b": {"r": [self.row(1000, 1, 1, 20, "b1")]}}, **lists)
                events, warnings = self.seen()
                self.assertEqual(events, [("sess-a", "claude-opus-5-5", 10)])
                self.assertIn("1 of 2 file entries skipped", warnings[0])

    def test_an_added_instance_keeps_the_warning_without_the_details(self):
        home = os.path.join(self.dir, "tokens-cache.json")
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}, "/b": {"r": "x"}})
        with mock.patch.object(tokens.store, "path", return_value=home), \
                mock.patch.object(store, "added_instance", return_value=True):
            for expected in ("format changed", tokens.SCOPED_WARNING, tokens.SCOPED_WARNING):
                warnings = []
                tokens.token_history_and_agents([], {}, only_sessions={"sess-a"}, token_warnings=warnings)
                self.assertTrue(any(expected in w for w in warnings), warnings)
                with open(home) as f:
                    self.assertNotIn(self.dir, f.read())

    def test_a_file_that_cannot_be_opened_is_not_named(self):
        self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}})
        self.write_changes({})
        real = open
        for name, expected in {".changes": "changes unreadable", ".json": "cache unreadable"}.items():
            def no_access(path, *args, **kwargs):
                if str(path).endswith(name):
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *args, **kwargs)
            with self.subTest(name), mock.patch("builtins.open", no_access):
                warning = self.seen()[1][0]
                self.assertIn(expected, warning)
                self.assertIn("Permission denied", warning)
                self.assertNotIn(self.dir, warning)

    def test_doctor_counts_usage_stamped_just_outside_the_week(self):
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=7)
        self.write_v23({"/a": {"r": [self.row(int((start.timestamp() - 15) * 1000), 0, 0, 10, "a1")]}})
        ran = self.proj(now, sess_a=("completed", 5))
        ran["runs_by_tid"]["t-sess-a"][0].update(requested=start + timedelta(seconds=5), completed=start + timedelta(seconds=30))
        self.assertIn("scanned", self.check_scan(ran, now))

    def test_changes_are_found_beside_a_linked_cache(self):
        real = os.path.join(self.tmp.name, "elsewhere")
        os.rename(self.dir, real)
        os.makedirs(self.dir)
        linked, self.dir = self.dir, real
        path = self.write_v23({"/a": {"r": [self.row(1000, 0, 0, 10, "a1")]}})
        self.write_changes({"/a": {"r": [self.row(1000, 1, 1, 20, "a1")]}})
        os.symlink(path, os.path.join(linked, os.path.basename(path)))
        self.assertEqual(self.seen(), ([("sess-a", "claude-opus-5-5", 20)], []))

    def test_v23_rows_that_point_to_another_file(self):
        first = {"r": [self.row(1000, 0, 0, 10, "a1"), self.row(1001, 0, 0, 20, "a2")]}
        fork = {"session": 1, "r": [["/a", 0, 2], self.row(2000, 1, 1, 30, "b1")]}
        self.write_v23({"/a": first, "/b": fork})
        own = [("sess-a", "claude-opus-5-5", 10), ("sess-a", "claude-opus-5-5", 20), ("sess-b", "claude-sonnet-5-5", 30)]
        self.assertEqual(self.seen(), (own, []))  # the repeated rows count once
        # the first file is gone: its rows now count for the file that repeats them
        self.write_changes({}, order=[[1, 1]])
        self.assertEqual(self.seen(), ([("sess-b", "claude-opus-5-5", 10), ("sess-b", "claude-opus-5-5", 20), own[2]], []))
        os.unlink(os.path.join(self.dir, "usage-scan-cache-v23.json.changes"))
        for ref in (["/nowhere", 0, 1], ["/a", 1, 2], ["/a", -1, 1], ["/a", 0, 0], [5, 0, 1], ["/b", 0, 1]):
            with self.subTest(ref=ref):
                self.write_v23({"/a": first, "/b": {"session": 1, "r": [ref]}})
                events, warnings = self.seen()
                self.assertEqual(events, own[:2])
                self.assertIn("1 of 2 file entries skipped", warnings[0])
        self.write_v23({"/b": {"session": 1, "r": [["/a", 0, 1]]}, "/a": first})  # only earlier files can be pointed to
        self.assertEqual(self.seen()[0], own[:2])


class OpenCodeStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "opencode.db")
        con = sqlite3.connect(self.db_path)
        con.execute("CREATE TABLE session_v2 (id TEXT, cost REAL, model TEXT, time_created INTEGER)")
        con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, time_created INTEGER, data TEXT)")
        con.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")

        # session_v2 rows: ses_1 (cost 1.25), ses_2 (free)
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?)", ("ses_1", 1.25, "big-pickle", 1793277000 * 1000))
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?)", ("ses_2", 0.0, "deepseek-v4.1-flash-free", 1793278000 * 1000))

        # session_message: ses_1 assistant message with 1000 in, 200 out, 50 reasoning, 300 cr
        d1 = json.dumps({
            "modelID": "big-pickle",
            "cost": 1.25,
            "tokens": {"input": 1000, "output": 200, "reasoning": 50, "cache": {"read": 300, "write": 0}}
        })
        con.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?)", ("m1", "ses_1", "assistant", 1793277000 * 1000, d1))

        # legacy message table:
        # ses_1 legacy copy (should be de-duplicated because ses_1 is in v2!)
        con.execute("INSERT INTO message VALUES (?, ?, ?, ?)", ("m_leg1", "ses_1", 1793277000 * 1000, d1))
        # ses_legacy_only (should be loaded because it's not in v2)
        d_leg = json.dumps({
            "modelID": "claude-sonnet-5-5",
            "tokens": {"input": 500, "output": 100, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        })
        con.execute("INSERT INTO message VALUES (?, ?, ?, ?)", ("m_leg2", "ses_legacy_only", 1793276000 * 1000, d_leg))

        con.commit()
        con.close()

    def test_load_opencode_events_v2_and_dedup_legacy(self):
        with mock.patch.object(tokens, "opencode_db_path", return_value=self.db_path):
            evs = tokens.load_opencode_events(1793270000)
            # Exactly 2 events: ses_1 from session_message, and ses_legacy_only from message (legacy ses_1 is de-duplicated)
            self.assertEqual(len(evs), 2)
            ev1 = next(e for e in evs if e["session_id"] == "ses_1")
            self.assertEqual(ev1["input"], 1000)
            self.assertEqual(ev1["output"], 250)
            self.assertEqual(ev1["cache_read"], 300)
            self.assertEqual(ev1["total"], 1250)
            self.assertEqual(ev1["cost"], 1.25)

            ev_leg = next(e for e in evs if e["session_id"] == "ses_legacy_only")
            self.assertEqual(ev_leg["input"], 500)
            self.assertEqual(ev_leg["total"], 600)

    def test_missing_opencode_db_is_not_an_error_no_warnings(self):
        with mock.patch.object(tokens, "opencode_db_path", return_value="/nonexistent/opencode.db"):
            warnings = []
            evs = tokens.load_opencode_events(1793270000, warnings)
            self.assertEqual(evs, [])
            self.assertEqual(len(warnings), 0)


class AntigravityStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        conv_dir = os.path.join(self.tmp.name, "inst1", "antigravity-acp", "conversations")
        os.makedirs(conv_dir)
        self.db_path = os.path.join(conv_dir, "conv-abc.db")
        con = sqlite3.connect(self.db_path)
        con.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB)")
        blob = craft_antigravity_blob(prompt=5000, cand=300, cached=1200, sec=1793277500, model=b"gemini-3.8-flash-high")
        con.execute("INSERT INTO gen_metadata VALUES (?, ?)", (0, blob))
        con.commit()
        con.close()

    def test_load_antigravity_events_and_wal_freshness(self):
        db_mtime = os.path.getmtime(self.db_path)
        wal_mtime = db_mtime + 500
        wal_path = self.db_path + "-wal"
        with open(wal_path, "wb") as f:
            f.write(b"wal data")
        os.utime(wal_path, (wal_mtime, wal_mtime))

        cache_data = {"antigravity": {}}
        with mock.patch.object(tokens, "antigravity_dir", return_value=self.tmp.name):
            evs = tokens.load_antigravity_events(1793270000, cache_data=cache_data)
            self.assertEqual(len(evs), 1)
            ev = evs[0]
            self.assertEqual(ev["session_id"], "conv-abc")
            self.assertEqual(ev["provider"], "Antigravity")
            self.assertEqual(ev["input"], 5000)
            self.assertEqual(ev["output"], 300)
            self.assertEqual(ev["cache_read"], 1200)
            self.assertEqual(ev["total"], 5300)
            # gemini-3.8-flash-high is unpriced, returns None
            self.assertIsNone(ev["cost"])

            # Verify cached entry stored under db_path with max mtime
            self.assertIn(self.db_path, cache_data["antigravity"])
            key = cache_data["antigravity"][self.db_path]["key"]
            self.assertEqual(key[0], wal_mtime)  # WAL mtime wins


class TokenHistoryAndAgentsTest(unittest.TestCase):
    def test_aggregation_and_agent_attribution(self):
        now = datetime.fromtimestamp(1793280000, timezone.utc)
        now_sec = now.timestamp()

        c_events = [
            {"provider": "Claude", "session_id": "c_sess", "time": now_sec - 3600,
             "model": "claude-sonnet-5-5", "input": 10000, "output": 2000, "cache_read": 1000, "cache_write": 500,
             "total": 12500, "cost": 0.04},
        ]
        oc_events = [
            {"provider": "OpenCode", "session_id": "oc_sess", "time": now_sec - 7200,
             "model": "big-pickle", "input": 4000, "output": 1000, "cache_read": 200, "cache_write": 100,
             "total": 5100, "cost": 0.01},
        ]
        ag_events = [
            {"provider": "Antigravity", "session_id": "ag_sess", "time": now_sec - 1800,
             "model": "gemini-3.8-flash-high", "input": 8000, "output": 500, "cache_read": 500, "cache_write": 0,
             "total": 8500, "cost": None},
        ]

        rows = [
            {"hc": "1C01", "who": "Claude Agent", "provider": "Claude", "model": "claude-sonnet-5-5", "thread": "t1"},
            {"hc": "2O02", "who": "OpenCode Agent", "provider": "OpenCode", "model": "big-pickle", "thread": "t2"},
            {"hc": "2A03", "who": "Antigravity Agent", "provider": "Antigravity", "model": "gemini-3.8-flash-high", "thread": "t3"},
            {"hc": "3S05", "who": "Subagent", "provider": "Claude", "model": "claude-opus-5-5", "thread": "t4", "parent": "1C01"},
            {"hc": "4X04", "who": "Extra CLI Agent", "provider": "Claude", "via": "factory CLI"},
        ]
        sessions = {
            "1C01": ["c_sess"],
            "2O02": ["oc_sess"],
            "2A03": ["ag_sess"],
            "3S05": [],  # native subagent with role 3, no nativeThreadRef
        }

        with mock.patch.object(tokens, "load_claude_events", return_value=(c_events, now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=oc_events), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=ag_events), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now)

            # Check 24h summary
            h24 = th["24h"]
            self.assertEqual(h24["tot"], 12500 + 5100 + 8500)
            self.assertEqual(h24["claude"], 12500)
            self.assertEqual(h24["opencode"], 5100)
            self.assertEqual(h24["antigravity"], 8500)
            self.assertEqual(len(h24["bars"]), 7)  # 7 slots covering rolling 24h
            self.assertEqual(sum(b["total"] for b in h24["bars"]), h24["tot"])

            # Check cache_write is tracked
            self.assertEqual(h24["cache_write"], 600)  # 500 + 100

            # Check 7d summary (7 daily bars)
            self.assertEqual(len(th["7d"]["bars"]), 7)

            # Check 30d summary (30 daily bars)
            self.assertEqual(len(th["30d"]["bars"]), 30)

            # Check agent rows updated with 24h tokens
            self.assertEqual(rows[0]["tokens"], 12500)
            self.assertEqual(rows[1]["tokens"], 5100)
            self.assertEqual(rows[2]["tokens"], 8500)
            self.assertIsNone(rows[3]["tokens"])  # subagent is unmetered
            self.assertIsNone(rows[4]["tokens"])  # extra CLI agent has unmetered

            # Check subagent counted in parent
            sub_at = next(a for a in at if a["hc"] == "3S05")
            self.assertTrue(sub_at["unmetered"])
            self.assertEqual(sub_at["parent"], "1C01")
            self.assertIn("counted in parent session 1C01", sub_at["why"])

            # Check extra CLI agent
            extra_at = next(a for a in at if a["hc"] == "4X04")
            self.assertTrue(extra_at["unmetered"])
            self.assertIn("factory CLI", extra_at["why"])

    def test_historical_threads_grouped_by_session_in_7d(self):
        now = datetime.fromtimestamp(1793280000, timezone.utc)
        now_sec = now.timestamp()

        # An event from 4 days ago
        hist_time = now_sec - 4 * 86400
        hist_events = [
            {"provider": "Claude", "session_id": "hist_sess_1", "time": hist_time,
             "model": "claude-sonnet-5-5", "input": 50000, "output": 10000, "cache_read": 5000, "cache_write": 2000,
             "total": 62000, "cost": 0.20},
        ]
        rows = []  # no active agents in 24h
        sessions = {}
        thread_map = {
            "hist_sess_1": {
                "thread": "tid_hist",
                "hc": "1H01",
                "who": "Old Worker",
                "provider": "Claude",
                "model": "claude-sonnet-5-5",
                "project": "proj-1",
                "parent": None,
            }
        }

        with mock.patch.object(tokens, "load_claude_events", return_value=(hist_events, now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now, thread_map=thread_map)

            # In 7d, KPI has 62000 tokens
            self.assertEqual(th["7d"]["tot"], 62000)
            # In 7d agents table, 1H01 is present with 62000 tokens!
            agents_7d = th["7d"]["agents"]
            self.assertEqual(len(agents_7d), 1)
            self.assertEqual(agents_7d[0]["hc"], "1H01")
            self.assertEqual(agents_7d[0]["tot"], 62000)
            self.assertEqual(sum(a["tot"] for a in agents_7d), th["7d"]["tot"])

    def test_rolling_24h_window_includes_events_between_20h_and_24h(self):
        now = datetime(2026, 10, 29, 12, 5, tzinfo=timezone.utc)
        now_sec = now.timestamp()
        event_22h_ago = now_sec - 22 * 3600
        c_events = [
            {"provider": "Claude", "session_id": "c_sess", "time": event_22h_ago,
             "model": "claude-sonnet-5-5", "input": 1000, "output": 500, "cache_read": 0, "cache_write": 0,
             "total": 1500, "cost": 0.01},
        ]
        rows = [{"hc": "1C01", "who": "Claude Agent", "provider": "Claude", "model": "claude-sonnet-5-5", "thread": "t1"}]
        sessions = {"1C01": ["c_sess"]}
        with mock.patch.object(tokens, "load_claude_events", return_value=(c_events, now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 1), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now)
            # Must be included in 24h total and row tokens
            self.assertEqual(th["24h"]["tot"], 1500)
            self.assertEqual(rows[0]["tokens"], 1500)

    def test_24h_table_includes_unknown_sessions_and_merges_no_data_agents(self):
        now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
        now_sec = now.timestamp()
        events = [
            {"provider": "Antigravity", "session_id": "0443deec-1234", "time": now_sec - 3600,
             "model": "gemini-3.8-flash-high", "input": 8000, "output": 2000, "cache_read": 0, "cache_write": 0,
             "total": 10000, "cost": None},
        ]
        rows = [
            {"hc": "1A01", "who": "Active Agent", "provider": "Claude", "model": "claude-sonnet-5-5", "thread": "t1"},
            {"hc": "3S02", "who": "Subagent", "provider": "Claude", "model": "claude-opus-5-5", "thread": "t2", "parent": "1A01"},
        ]
        sessions = {"1A01": []}
        with mock.patch.object(tokens, "load_claude_events", return_value=([], now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=events), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 1), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now)
            agents_24h = th["24h"]["agents"]
            # 24h table must include the unknown session
            unknown_entry = next((a for a in agents_24h if "0443DEEC" in a["hc"]), None)
            self.assertIsNotNone(unknown_entry)
            self.assertEqual(unknown_entry["tot"], 10000)
            # Sum of metered entries in 24h table equals 24h KPI total
            self.assertEqual(sum(a["tot"] for a in agents_24h if not a["unmetered"]), th["24h"]["tot"])
            # T3 active agents with no telemetry must be merged in
            sub_entry = next(a for a in agents_24h if a["hc"] == "3S02")
            self.assertTrue(sub_entry["unmetered"])
            self.assertIn("counted in parent", sub_entry["why"])
            no_data_entry = next(a for a in agents_24h if a["hc"] == "1A01")
            self.assertTrue(no_data_entry["unmetered"])
            self.assertIn("No telemetry", no_data_entry["why"])

    def test_cache_cost_computed_at_read_time_and_version_invalidation(self):
        now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
        cache_data = {
            "version": getattr(tokens, "CACHE_VERSION", 2),
            "claude": {
                "mtime": 123456.0,
                "scanned_at": now.isoformat(),
                "events": [{
                    "provider": "Claude", "session_id": "c1", "time": now.timestamp() - 100,
                    "model": "claude-opus-5-5", "input": 1_000_000, "output": 1_000_000,
                    "cache_read": 0, "cache_write": 0, "total": 2_000_000
                }],
            },
            "antigravity": {},
        }
        with mock.patch.object(tokens, "cache_path", return_value="/tmp/mock-cache.json"), \
             mock.patch("os.path.exists", return_value=True), \
             mock.patch("os.path.getmtime", return_value=123456.0):
            orig_prices = dict(tokens.MODEL_PRICES["claude-opus-5-5"])
            try:
                tokens.MODEL_PRICES["claude-opus-5-5"]["input"] = 0.0
                tokens.MODEL_PRICES["claude-opus-5-5"]["output"] = 0.0
                evs, _ = tokens.load_claude_events(now.timestamp() - 1000, cache_data=cache_data)
                self.assertAlmostEqual(evs[0]["cost"], 0.0)
            finally:
                tokens.MODEL_PRICES["claude-opus-5-5"] = orig_prices

        # Cache format version invalidation
        old_cache = {"version": 999, "claude": {"mtime": 1.0, "events": []}, "antigravity": {}}
        with tempfile.TemporaryDirectory() as tmp:
            cp = os.path.join(tmp, "tokens-cache.json")
            with open(cp, "w") as f:
                json.dump(old_cache, f)
            with mock.patch.object(tokens.store, "path", return_value=cp):
                loaded = tokens.load_tokens_cache()
                self.assertEqual(loaded["claude"], {})

    def test_corrupt_or_wrong_shape_cache_recovers_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = os.path.join(tmp, "tokens-cache.json")
            with mock.patch.object(tokens.store, "path", return_value=cp):
                with open(cp, "w") as f:
                    f.write("")
                loaded = tokens.load_tokens_cache()
                self.assertEqual(loaded["claude"], {})

                with open(cp, "w") as f:
                    f.write("{broken json: ")
                loaded = tokens.load_tokens_cache()
                self.assertEqual(loaded["claude"], {})

                with open(cp, "w") as f:
                    f.write("[]")
                loaded = tokens.load_tokens_cache()
                self.assertEqual(loaded["claude"], {})

    def test_counted_in_parent_applied_only_to_subagent(self):
        now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
        rows = [
            {"hc": "2D01", "who": "Claude Delegate", "provider": "Claude", "model": "claude-sonnet-5-5", "thread": "t1", "parent": "1C01"},
            {"hc": "3S02", "who": "Subagent", "provider": "Claude", "model": "claude-sonnet-5-5", "thread": "t2", "parent": "1C01"},
        ]
        sessions = {"2D01": [], "3S02": []}
        with mock.patch.object(tokens, "load_claude_events", return_value=([], now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now)
            agents_24h = th["24h"]["agents"]
            delegate = next(a for a in agents_24h if a["hc"] == "2D01")
            subagent = next(a for a in agents_24h if a["hc"] == "3S02")
            self.assertEqual(subagent["parent"], "1C01")
            self.assertIn("counted in parent", subagent["why"])
            self.assertIsNone(delegate["parent"])
            self.assertNotIn("counted in parent", delegate["why"])

    def test_opencode_explicit_zero_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "opencode.db")
            con = sqlite3.connect(db_path)
            con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, time_created INTEGER, data TEXT)")
            d = json.dumps({
                "modelID": "free-model-v1",
                "cost": 0,
                "tokens": {"input": 100, "output": 50, "reasoning": 0, "cache": {"read": 0, "write": 0}}
            })
            con.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?)", ("m1", "s1", "assistant", 1000 * 1000, d))
            con.commit()
            con.close()
            with mock.patch.object(tokens, "opencode_db_path", return_value=db_path):
                evs = tokens.load_opencode_events(0)
                self.assertEqual(len(evs), 1)
                self.assertEqual(evs[0]["cost"], 0.0)

    def test_24h_bars_cover_exact_kpi_window_at_hh_05(self):
        now = datetime(2026, 10, 29, 12, 5, 0, tzinfo=timezone.utc)
        now_sec = now.timestamp()
        cutoff = now_sec - 24 * 3600

        # Events:
        # e_old: 10s before rolling cutoff -> must be excluded
        # e0: 10s after rolling cutoff -> Bar 0 (partial first bar: yesterday 12:05 to 16:00)
        # e1..e5: in each intermediate 4h block
        # e6: 10s before now -> Bar 6 (partial 7th bar: today 12:00 to 12:05)
        e_old = {"provider": "Claude", "session_id": "s_old", "time": cutoff - 10,
                 "model": "claude-sonnet-5-5", "input": 100, "output": 50, "cache_read": 0, "cache_write": 0,
                 "total": 150, "cost": 0.001}
        e0 = {"provider": "Claude", "session_id": "s0", "time": cutoff + 10,
              "model": "claude-sonnet-5-5", "input": 1000, "output": 200, "cache_read": 0, "cache_write": 0,
              "total": 1200, "cost": 0.01}
        e1 = {"provider": "OpenCode", "session_id": "s1", "time": now_sec - 20 * 3600,
              "model": "big-pickle", "input": 500, "output": 100, "cache_read": 0, "cache_write": 0,
              "total": 600, "cost": None}
        e2 = {"provider": "Antigravity", "session_id": "s2", "time": now_sec - 16 * 3600,
              "model": "gemini-3.8-flash-high", "input": 2000, "output": 300, "cache_read": 0, "cache_write": 0,
              "total": 2300, "cost": None}
        e3 = {"provider": "Claude", "session_id": "s3", "time": now_sec - 12 * 3600,
              "model": "claude-sonnet-5-5", "input": 800, "output": 200, "cache_read": 0, "cache_write": 0,
              "total": 1000, "cost": 0.01}
        e4 = {"provider": "OpenCode", "session_id": "s4", "time": now_sec - 8 * 3600,
              "model": "big-pickle", "input": 400, "output": 100, "cache_read": 0, "cache_write": 0,
              "total": 500, "cost": None}
        e5 = {"provider": "Antigravity", "session_id": "s5", "time": now_sec - 4 * 3600,
              "model": "gemini-3.8-flash-high", "input": 1500, "output": 200, "cache_read": 0, "cache_write": 0,
              "total": 1700, "cost": None}
        e6 = {"provider": "Claude", "session_id": "s6", "time": now_sec - 10,
              "model": "claude-sonnet-5-5", "input": 2000, "output": 500, "cache_read": 0, "cache_write": 0,
              "total": 2500, "cost": 0.02}

        all_events = [e_old, e0, e1, e2, e3, e4, e5, e6]
        c_events = [e for e in all_events if e["provider"] == "Claude"]
        oc_events = [e for e in all_events if e["provider"] == "OpenCode"]
        ag_events = [e for e in all_events if e["provider"] == "Antigravity"]

        rows = []
        sessions = {}
        with mock.patch.object(tokens, "load_claude_events", return_value=(c_events, now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=oc_events), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=ag_events), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, at, meta = tokens.token_history_and_agents(rows, sessions, now)
            h24 = th["24h"]
            expected_tot = e0["total"] + e1["total"] + e2["total"] + e3["total"] + e4["total"] + e5["total"] + e6["total"]
            self.assertEqual(h24["tot"], expected_tot)
            bars = h24["bars"]
            self.assertEqual(len(bars), 7)
            # Bars must sum to the KPI
            self.assertEqual(sum(b["total"] for b in bars), h24["tot"])
            # First bar has e0
            self.assertEqual(bars[0]["total"], e0["total"])
            self.assertEqual(bars[0]["label"], "12:05")
            # Last bar has e6
            self.assertEqual(bars[6]["total"], e6["total"])
            self.assertEqual(bars[6]["label"], "12:00")
            # Providers in bars sum to KPI providers
            for p in ("Claude", "OpenCode", "Antigravity"):
                self.assertEqual(sum(b[p.lower()] for b in bars), h24[p.lower()])

    def test_24h_bars_includes_events_newer_than_now_in_last_bar(self):
        # Events written by running agents during slow build: now is fixed before gh calls,
        # OpenCode/Antigravity read later. Events at -60s and +3s relative to now=12:05.
        # Both must be included in the KPI and in the bars (last bar has no upper bound).
        now = datetime(2026, 10, 29, 12, 5, 0, tzinfo=timezone.utc)
        now_sec = now.timestamp()

        e_prev = {"provider": "OpenCode", "session_id": "s1", "time": now_sec - 60,
                  "model": "big-pickle", "input": 80, "output": 20, "cache_read": 0, "cache_write": 0,
                  "total": 100, "cost": None}
        e_post = {"provider": "Antigravity", "session_id": "s2", "time": now_sec + 3,
                  "model": "gemini-3.8-flash-high", "input": 80, "output": 20, "cache_read": 0, "cache_write": 0,
                  "total": 100, "cost": None}

        with mock.patch.object(tokens, "load_claude_events", return_value=([], now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[e_prev]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[e_post]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, _, _ = tokens.token_history_and_agents([], {}, now)
            h24 = th["24h"]
            # KPI is 200
            self.assertEqual(h24["tot"], 200)
            bars = h24["bars"]
            self.assertEqual(len(bars), 7)
            # Bars sum must match KPI (200, not 100)
            self.assertEqual(sum(b["total"] for b in bars), 200)
            # Last bar has both events (>= 12:00 start with no upper bound)
            self.assertEqual(bars[-1]["total"], 200)
            self.assertEqual(bars[-1]["opencode"], 100)
            self.assertEqual(bars[-1]["antigravity"], 100)
            self.assertEqual(bars[-1]["label"], "12:00")
            # First bar has real cutoff label
            self.assertEqual(bars[0]["label"], "12:05")

    def test_24h_bars_cover_exact_kpi_window_at_hh_55(self):
        # Test at 12:55 UTC
        now_1255 = datetime(2026, 10, 29, 12, 55, 0, tzinfo=timezone.utc)
        now_sec = now_1255.timestamp()
        cutoff = now_sec - 24 * 3600

        e_old = {"provider": "Claude", "session_id": "s_old", "time": cutoff - 60,
                 "model": "claude-sonnet-5-5", "input": 500, "output": 100, "cache_read": 0, "cache_write": 0,
                 "total": 600, "cost": 0.005}
        e0 = {"provider": "Claude", "session_id": "s0", "time": cutoff + 60,
              "model": "claude-sonnet-5-5", "input": 1000, "output": 200, "cache_read": 0, "cache_write": 0,
              "total": 1200, "cost": 0.01}
        e6 = {"provider": "Claude", "session_id": "s6", "time": now_sec - 60,
              "model": "claude-sonnet-5-5", "input": 3000, "output": 500, "cache_read": 0, "cache_write": 0,
              "total": 3500, "cost": 0.03}

        with mock.patch.object(tokens, "load_claude_events", return_value=([e_old, e0, e6], now_1255)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, _, _ = tokens.token_history_and_agents([], {}, now_1255)
            h24 = th["24h"]
            self.assertEqual(h24["tot"], e0["total"] + e6["total"])
            self.assertEqual(len(h24["bars"]), 7)
            self.assertEqual(sum(b["total"] for b in h24["bars"]), h24["tot"])
            self.assertEqual(h24["bars"][0]["total"], e0["total"])
            self.assertEqual(h24["bars"][6]["total"], e6["total"])

        # Test at 15:55 UTC (late in the 4-hour block)
        now_1555 = datetime(2026, 10, 29, 15, 55, 0, tzinfo=timezone.utc)
        now_sec = now_1555.timestamp()
        cutoff = now_sec - 24 * 3600

        e0 = {"provider": "Claude", "session_id": "s0", "time": cutoff + 60,
              "model": "claude-sonnet-5-5", "input": 2000, "output": 500, "cache_read": 0, "cache_write": 0,
              "total": 2500, "cost": 0.02}
        e6 = {"provider": "Claude", "session_id": "s6", "time": now_sec - 60,
              "model": "claude-sonnet-5-5", "input": 4000, "output": 1000, "cache_read": 0, "cache_write": 0,
              "total": 5000, "cost": 0.04}

        with mock.patch.object(tokens, "load_claude_events", return_value=([e0, e6], now_1555)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, _, _ = tokens.token_history_and_agents([], {}, now_1555)
            h24 = th["24h"]
            self.assertEqual(h24["tot"], e0["total"] + e6["total"])
            self.assertEqual(len(h24["bars"]), 7)
            self.assertEqual(sum(b["total"] for b in h24["bars"]), h24["tot"])
            self.assertEqual(h24["bars"][0]["total"], e0["total"])
            self.assertEqual(h24["bars"][6]["total"], e6["total"])

    def test_24h_bar_labels_unique_right_after_a_block(self):
        # the cron build runs at hh:00:0x: yesterday's first bar must not read the same as today's last
        now = datetime(2026, 10, 29, 4, 0, 5, tzinfo=timezone.utc)
        labels = [b["label"] for b in tokens.build_bars_24h([], now)]
        self.assertEqual(len(set(labels)), len(labels), labels)
        self.assertEqual((labels[0], labels[-1]), ("04:00:05", "04:00"))

    def test_24h_bars_on_exact_block_boundary(self):
        now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=timezone.utc)
        now_sec = now.timestamp()
        cutoff = now_sec - 24 * 3600
        e = {"provider": "Claude", "session_id": "s", "time": cutoff + 100,
             "model": "claude-sonnet-5-5", "input": 1000, "output": 200, "cache_read": 0, "cache_write": 0,
             "total": 1200, "cost": 0.01}
        with mock.patch.object(tokens, "load_claude_events", return_value=([e], now)), \
             mock.patch.object(tokens, "load_opencode_events", return_value=[]), \
             mock.patch.object(tokens, "load_antigravity_events", return_value=[]), \
             mock.patch.object(tokens, "load_tokens_cache", return_value={"version": getattr(tokens, "CACHE_VERSION", 2), "antigravity": {}, "claude": {}}), \
             mock.patch.object(tokens, "save_tokens_cache"):
            th, _, _ = tokens.token_history_and_agents([], {}, now)
            h24 = th["24h"]
            self.assertEqual(h24["tot"], 1200)
            self.assertEqual(len(h24["bars"]), 6)  # Exactly 6 full 4-hour slots
            self.assertEqual(sum(b["total"] for b in h24["bars"]), h24["tot"])


class ProjectCostsTest(unittest.TestCase):
    def test_format_token_volume(self):
        self.assertEqual(tokens.format_token_volume(0), "0")
        self.assertEqual(tokens.format_token_volume(500), "500")
        self.assertEqual(tokens.format_token_volume(1500), "1.5K")
        self.assertEqual(tokens.format_token_volume(50000), "50K")
        self.assertEqual(tokens.format_token_volume(6200000), "6.2M")
        self.assertEqual(tokens.format_token_volume(25000000), "25M")
        self.assertEqual(tokens.format_token_volume(1400000000), "1.4B")

    def test_compute_project_costs_normal(self):
        projects = [
            {
                "id": "proj-auth",
                "name": "Auth Service",
                "kind": "build",
                "prs": ["repo#101", "repo#102"],
                "phases": [
                    {"name": "Phase 1", "merged": 2, "total": 3, "prs": [["repo#101", 1], ["repo#102", 1]]},
                ],
            },
            {
                "id": "proj-billing",
                "name": "Billing Service",
                "kind": "build",
                "prs": ["repo#201"],
                "phases": [
                    {"name": "Phase 1", "merged": 1, "total": 2, "prs": [["repo#201", 1]]},
                ],
            },
        ]
        events = [
            {"session_id": "ses-a1", "total": 1_000_000, "cost": 10.00},
            {"session_id": "ses-a2", "total": 500_000, "cost": 5.00},
            {"session_id": "ses-b1", "total": 2_000_000, "cost": 20.00},
            {"session_id": "ses-orphan", "total": 100_000, "cost": 1.00},
        ]
        session_to_thread = {
            "ses-a1": {"thread": "t1", "project": "proj-auth"},
            "ses-a2": {"thread": "t2", "project": "proj-auth"},
            "ses-b1": {"thread": "t3", "project": "proj-billing"},
        }
        merged_prs = {
            "repo#101": "Merged",
            "repo#102": "Merged",
            "repo#201": "Open",
        }
        autopilot_cfg = {
            "projects": {
                "proj-auth": {"goal": "ship auth", "history": [{"result": "done"}]},
                "proj-billing": {"goal": "ship billing", "history": [{"result": "nudged"}]},
            }
        }

        res = tokens.compute_project_costs(
            projects,
            events=events,
            session_to_thread=session_to_thread,
            merged_prs_map=merged_prs,
            autopilot_cfg=autopilot_cfg,
        )

        p_map = {p["id"]: p for p in res["projects"]}
        self.assertIn("proj-auth", p_map)
        self.assertIn("proj-billing", p_map)

        pa = p_map["proj-auth"]
        self.assertEqual(pa["tokens"], 1_500_000)
        self.assertEqual(pa["tokensFormatted"], "1.5M")
        self.assertEqual(pa["costUsd"], 15.00)
        self.assertEqual(pa["costEur"], round(15.00 * tokens.EUR_USD_RATE, 2))
        self.assertEqual(pa["completedUnits"], 2)
        self.assertEqual(pa["totalUnits"], 3)
        self.assertEqual(pa["units"], "2 / 3")
        self.assertEqual(pa["mergedPrs"], 2)
        self.assertEqual(pa["completedGoals"], 1)
        self.assertEqual(pa["costPerMergedPr"], 7.50)  # 15.00 / 2
        self.assertEqual(pa["costPerUnit"], 7.50)      # 15.00 / 2
        self.assertEqual(pa["costPerGoal"], 15.00)     # 15.00 / 1

        pb = p_map["proj-billing"]
        self.assertEqual(pb["tokens"], 2_000_000)
        self.assertEqual(pb["costUsd"], 20.00)
        self.assertEqual(pb["completedUnits"], 1)
        self.assertEqual(pb["mergedPrs"], 0)  # repo#201 is Open
        self.assertEqual(pb["completedGoals"], 0)
        self.assertIsNone(pb["costPerMergedPr"])
        self.assertEqual(pb["costPerUnit"], 20.00)
        self.assertIsNone(pb["costPerGoal"])

        # Summary verification
        s = res["summary"]
        self.assertEqual(s["totalTokens"], 3_500_000)
        self.assertEqual(s["totalCostUsd"], 35.00)
        self.assertEqual(s["totalMergedPrs"], 2)
        self.assertEqual(s["totalCompletedUnits"], 3)
        self.assertEqual(s["totalCompletedGoals"], 1)
        self.assertEqual(s["costPerMergedPr"], 17.50)   # 35.00 / 2
        self.assertEqual(s["costPerUnit"], round(35.00 / 3, 2))  # 11.67
        self.assertEqual(s["costPerGoal"], 35.00)       # 35.00 / 1

    def test_compute_project_costs_zero_and_missing_edge_cases(self):
        projects = [
            {
                "id": "proj-empty",
                "name": "Empty Project",
                "kind": "build",
                "phases": [],
            },
            {
                "id": "proj-closed",
                "name": "Closed Project",
                "kind": "build",
                "closedAt": "2026-11-20T10:00:00Z",
                "phases": [{"name": "P1", "merged": 0, "total": 0}],
            },
        ]
        autopilot_cfg = {
            "projects": {
                "proj-closed": {"goal": "closed goal met", "history": []},
            }
        }
        res = tokens.compute_project_costs(
            projects,
            events=[],
            session_to_thread={},
            merged_prs_map={},
            autopilot_cfg=autopilot_cfg,
        )
        p_map = {p["id"]: p for p in res["projects"]}
        pe = p_map["proj-empty"]
        self.assertEqual(pe["tokens"], 0)
        self.assertIsNone(pe["costUsd"])
        self.assertIsNone(pe["costPerMergedPr"])
        self.assertIsNone(pe["costPerUnit"])
        self.assertIsNone(pe["costPerGoal"])

        pc = p_map["proj-closed"]
        self.assertEqual(pc["completedGoals"], 1)  # closed project with goal

    def test_compute_project_costs_mixed_case_from_pr_state_and_dedup(self):
        from factory import sources, store
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"FACTORY_HOME": tmp.name}):
            with mock.patch.object(sources, "gh_json", return_value={
                "state": "MERGED", "mergedAt": "2026-11-20T10:00:00Z", "title": "cap pr",
            }):
                sources.pr_state("Acme/App", 2)
            self.assertIn("Acme/App#2", store.read(sources.MERGED_PRS_REL, {}))
            projects = [
                {"id": "p-cap", "name": "Cap", "kind": "build", "prs": ["Acme/App#2"], "phases": []},
                {"id": "p-low", "name": "Low", "kind": "build", "prs": ["acme/app#2"],
                 "phases": [{"name": "P1", "merged": 1, "total": 1, "prs": [["Acme/App#2", 1]]}]},
                {"id": "p-map", "name": "Map", "kind": "build", "prs": ["acme/app#9"], "phases": []},
            ]
            events = [
                {"session_id": "s1", "total": 1000, "cost": 6.0},
                {"session_id": "s2", "total": 1000, "cost": 4.0},
                {"session_id": "s3", "total": 1000, "cost": 8.0},
            ]
            smap = {
                "s1": {"thread": "t1", "project": "p-cap"},
                "s2": {"thread": "t2", "project": "p-low"},
                "s3": {"thread": "t3", "project": "p-map"},
            }
            res = tokens.compute_project_costs(
                projects, events=events, session_to_thread=smap,
                merged_prs_map={"Acme/App#9": ["mapped", "pass", "Merged"]},
                autopilot_cfg={"projects": {}},
            )
        by_id = {r["id"]: r for r in res["projects"]}
        self.assertEqual((by_id["p-cap"]["mergedPrs"], by_id["p-cap"]["costPerMergedPr"]), (1, 6.0))
        self.assertEqual((by_id["p-low"]["mergedPrs"], by_id["p-low"]["costPerMergedPr"]), (1, 4.0))
        self.assertEqual((by_id["p-map"]["mergedPrs"], by_id["p-map"]["costPerMergedPr"]), (1, 8.0))



if __name__ == "__main__":
    unittest.main()
