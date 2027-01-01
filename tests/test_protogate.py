import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import build, cli, config, feature, pm, protogate, relay, runner, store
from tests import datasource_env
from tests.test_feature import FakeRunnerState, make_fake_runner

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run_cli("--json", *argv)
    return code, (json.loads(out) if code == 0 and out.strip() else None), err


def sample_cases(n=5):
    return [
        {"text": f"Given state {i}, when action {i} runs, then outcome {i} holds.", "manual": False}
        for i in range(1, n + 1)
    ]


def _extract_token(brief):
    m = re.search(r"--token\s+(\S+)", brief)
    if not m:
        raise AssertionError(f"no --token found in brief:\n{brief}")
    return m.group(1)


class ProtoGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "FACTORY_HOME": self.tmp.name,
            **datasource_env(self.tmp.name),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)

        self.runner_state = FakeRunnerState(acquire_lock=True)
        self.backends = mock.patch.dict(runner.BACKENDS, {"fake": make_fake_runner(self.runner_state)})
        self.backends.start()
        self.addCleanup(self.backends.stop)
        config.set_value("runner.backend", "fake")

        self.ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(self.ws, exist_ok=True)
        self.ok("product", "set", "acme", "--name", "Acme", "--repo", "acme/app", "--workspace", self.ws)
        self.ok("project", "add", "p1", "--product", "acme", "--kind", "build", "--name", "Core")

    def ok(self, *argv):
        code, obj, err = run_json(*argv)
        self.assertEqual(code, 0, err)
        return obj

    def fails(self, *argv):
        code, out, err = run_json(*argv)
        self.assertNotEqual(code, 0)
        self.assertIsNone(out)
        return err

    def _write(self, name, content):
        p = os.path.join(self.tmp.name, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        kw = {} if isinstance(content, bytes) else {"encoding": "utf-8"}
        with open(p, mode, **kw) as f:
            f.write(content)
        return p

    def _write_json(self, name, data):
        return self._write(name, json.dumps(data))

    def _make_script(self, name, body):
        p = self._write(name, body)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        return p

    def _valid_evidence(self, **overrides):
        img = self._write("screen.png", PNG_BYTES)
        ds = self._write(os.path.join("ws", "DESIGN.md"), "# Design\n")
        ev = {
            "base": {"screens": [{"file": img, "what": "Home shell", "source": "/home @ abc123"}]},
            "design_system": {"files": [ds]},
            "related": [],
            "shape": "Place controls inside the existing drawer.",
        }
        ev.update(overrides)
        return ev

    def _valid_html(self, name="proto.html"):
        return self._write(name, "<!doctype html><html><body><main>Prototype content</main></body></html>")

    def _valid_cases(self, name="cases.json", n=5):
        return self._write_json(name, sample_cases(n))

    def test_rules_set_show_and_validation(self):
        self.assertIn("no proto rules for acme", run_cli("proto", "rules", "show", "acme")[1])
        rules_file = self._write("rules.md", "Keep navigation inside the top bar.\n")
        res = self.ok("proto", "rules", "set", "acme", "--file", rules_file)
        self.assertEqual(res["target"], "acme")
        self.assertTrue(os.path.isfile(store.path("proto-rules", "acme.md")))
        shown = self.ok("proto", "rules", "show", "acme")
        self.assertTrue(shown["present"])
        self.assertIn("Keep navigation", shown["text"])

        all_file = self._write("all.md", "Always provide a 390px layout.\n")
        self.ok("proto", "rules", "set", "all", "--file", all_file)
        self.assertIn("390px", self.ok("proto", "rules", "show", "all")["text"])

        # Refusals
        self.assertIn("no product 'nope'", self.fails("proto", "rules", "set", "nope", "--file", rules_file))
        empty_f = self._write("empty.md", "   \n")
        self.assertIn("must not be empty", self.fails("proto", "rules", "set", "acme", "--file", empty_f))
        big_f = self._write("big.md", "x" * 20001)
        self.assertIn("20000", self.fails("proto", "rules", "set", "acme", "--file", big_f))
        bad_utf8 = self._write("bad.md", b"\xff\xfe")
        self.assertIn("not UTF-8", self.fails("proto", "rules", "set", "acme", "--file", bad_utf8))

    def test_context_related_others_sent_back_design_docs_and_rules(self):
        config.set_value("proto.gate", "false", as_json=True)
        h = self._valid_html()
        # Same project -> related
        self.ok("proto", "add", "--product", "acme", "--project", "p1", "--feature", "Wallet screen", "--file", h)
        # Same feature (will share id with target) -> excluded from related & others
        self.ok("proto", "add", "--product", "acme", "--no-project", "--feature", "Checkout summary", "--file", h)
        # Different project, >= 2 significant words folded (checkout, resumen/summary? use accent-folded words)
        self.ok("project", "add", "p2", "--product", "acme", "--kind", "build", "--name", "Other")
        self.ok("proto", "add", "--product", "acme", "--project", "p2", "--feature", "Chéckout receipt summary", "--file", h)
        # Unrelated prototype -> goes to others
        self.ok("proto", "add", "--product", "acme", "--project", "p2", "--feature", "Billing invoice", "--file", h)
        config.set_value("proto.gate", "true", as_json=True)

        # Add 16 send-backs to test cap=15, newest first, 300 char cap
        with store.lock():
            protos = store.protos()
            for i in range(16):
                protos[0]["versions"].append({
                    "v": 100 + i,
                    "status": "sent-back",
                    "date": f"2026-10-{10 + i:02d}T12:00:00Z",
                    "sent_back_reason": f"Reason {i}: " + ("word " * 80),
                })
            store.save_protos(protos)

        self._write(os.path.join("ws", "DESIGN.md"), "# Design")
        self._write(os.path.join("ws", "docs", "PRODUCT.md"), "# Product")
        self.ok("proto", "rules", "set", "acme", "--file", self._write("r1.md", "Acme rule"))
        self.ok("proto", "rules", "set", "all", "--file", self._write("r2.md", "Global rule"))

        ctx = self.ok("proto", "context", "--product", "acme", "--feature", "Checkout summary", "--project", "p1")
        rel_ids = [r["id"] for r in ctx["related"]]
        self.assertIn("acme-wallet-screen", rel_ids)
        self.assertIn("acme-ch-ckout-receipt-summary", rel_ids)
        self.assertNotIn("acme-checkout-summary", rel_ids)
        self.assertEqual([o["id"] for o in ctx["others"]], ["acme-billing-invoice"])
        self.assertEqual(len(ctx["sent_back"]), 15)
        self.assertTrue(ctx["sent_back"][0]["reason"].startswith("Reason 15:"))
        self.assertLessEqual(len(ctx["sent_back"][0]["reason"]), 300)
        self.assertEqual(len(ctx["design_docs"]), 2)
        self.assertEqual(ctx["rules"]["product"], "Acme rule")
        self.assertEqual(ctx["rules"]["all"], "Global rule")

    def test_refusals_and_all_problems_in_one_message(self):
        fake_browser = self._make_script("fake-browser.py", """#!/usr/bin/env python3
import sys, json
url = sys.argv[-1]
if "w=390" in url:
    res = {"__pg": True, "errors": ["ReferenceError: x is not defined"], "scrollWidth": 520, "clientWidth": 390, "blank": True}
else:
    res = {"__pg": True, "errors": [], "scrollWidth": 1440, "clientWidth": 1440, "blank": False}
print(f'<!doctype html><html><body><pre id="__pg_result">{json.dumps(res)}</pre></body></html>')
""")
        fake_det = self._make_script("fake-det.py", """#!/usr/bin/env python3
import sys, json
print(json.dumps([
    {"antipattern": "side-tab", "severity": "warning", "snippet": "border-left: 4px solid"},
    {"antipattern": "em-dash-overuse", "severity": "advisory", "snippet": "—"}
]))
sys.exit(2)
""")
        config.set_value("proto.browser", fake_browser)
        config.set_value("proto.detector", fake_det)

        h = self._valid_html()
        # Missing both --evidence and --cases + render failures + detector finding in ONE error
        err = self.fails("proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link", "--file", h)
        self.assertIn("--evidence", err)
        self.assertIn("--cases", err)
        self.assertIn("390x844", err)
        self.assertIn("ReferenceError", err)
        self.assertIn("horizontal overflow", err)
        self.assertIn("blank", err)
        self.assertIn("side-tab", err)
        self.assertNotIn("em-dash-overuse", err)
        self.assertIn("factory proto context", err)
        self.assertEqual(store.protos(), [])
        self.assertEqual(self.runner_state.launched, [])

        # Bad evidence fields & bad cases
        bad_img = self._write("not_img.png", b"not actually a png")
        bad_ev = self._write_json("bad_ev.json", {
            "base": {"screens": [{"file": bad_img, "what": "x", "source": "y"}], "new_surface": "both"},
            "design_system": {"files": [os.path.join(self.tmp.name, "missing.md")]},
            "related": [{"id": "no-such-proto", "use": "x"}],
            "unknown_key": 1,
        })
        bad_cases = self._write_json("bad_cases.json", sample_cases(3))
        err2 = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", h, "--evidence", bad_ev, "--cases", bad_cases,
        )
        self.assertIn("evidence.unknown_key", err2)
        self.assertIn("exactly one of 'screens' or 'new_surface'", err2)
        self.assertIn("missing.md", err2)
        self.assertIn("does not exist", err2)
        self.assertIn("evidence.shape", err2)
        self.assertIn("expected 5 to 10 acceptance cases, got 3", err2)

        # Bad magic bytes caught when screens is alone
        bad_ev2 = self._write_json("bad_ev2.json", {
            "base": {"screens": [{"file": bad_img, "what": "x", "source": "y"}]},
            "design_system": {"none": "new project"},
            "related": [],
            "shape": "ok",
        })
        err3 = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", h, "--evidence", bad_ev2, "--cases", self._valid_cases(),
        )
        self.assertIn("magic bytes", err3)

    def test_detector_exit_1_refused_as_scan_failed_and_waiver_passes(self):
        fake_det_1 = self._make_script("det-fail.py", """#!/usr/bin/env python3
import sys
print("[]")
print("browser failed to launch", file=sys.stderr)
sys.exit(1)
""")
        config.set_value("proto.detector", fake_det_1)
        ev_file = self._write_json("ev.json", self._valid_evidence())
        err = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev_file, "--cases", self._valid_cases(),
        )
        self.assertIn("scan failed: browser failed to launch", err)

        # Now exit 2 with finding waived in evidence.waive + advisory ignored
        fake_det_2 = self._make_script("det-waive.py", """#!/usr/bin/env python3
import sys, json
print(json.dumps([
    {"antipattern": "overused-font", "severity": "warning", "snippet": "Inter"},
    {"antipattern": "em-dash-overuse", "severity": "advisory", "snippet": "—"}
]))
sys.exit(2)
""")
        config.set_value("proto.detector", json.dumps(["python3", fake_det_2]), as_json=True)
        ev_waive = self._write_json("ev_waive.json", self._valid_evidence(
            waive=[{"rule": "overused-font", "why": "Existing app shell uses Inter"}]
        ))
        res = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev_waive, "--cases", self._valid_cases(),
        )
        self.assertTrue(res["held"])
        self.assertEqual(res["round"], 1)

        # Clean review stores waiver with reason on version.checks
        token = _extract_token(self.runner_state.launched[0]["brief"])
        rev_file = self._write_json("rev.json", {
            "verdict": "clean",
            "summary": "Matches captured shell.",
            "findings": [{"severity": "nit", "area": "copy", "title": "Button label", "body": "Prefer Save"}],
        })
        self.ok("proto", "review", res["check_id"], "--token", token, "--file", rev_file)
        v1 = store.protos()[0]["versions"][0]
        self.assertEqual(v1["checks"]["waivers"], [{"rule": "overused-font", "why": "Existing app shell uses Inter"}])
        self.assertEqual(v1["checks"]["render"], "skipped")
        self.assertEqual(v1["checks"]["detector"]["status"], "passed")
        self.assertEqual(v1["checks"]["nits"][0]["title"], "Button label")

    def test_held_lifecycle_tokens_replace_rounds_and_round3_registers(self):
        self.ok("proto", "rules", "set", "acme", "--file", self._write("r.md", "Keep footer clean."))
        h = self._valid_html()
        ev = self._write_json("ev.json", self._valid_evidence())
        cs = self._valid_cases()

        # Submit r1
        r1 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", h, "--evidence", ev, "--cases", cs, "--thread", "t-author",
        )
        chk1 = r1["check_id"]
        brief1 = self.runner_state.launched[0]["brief"]
        self.assertIn("Keep footer clean.", brief1)
        tok1 = _extract_token(brief1)

        # Submit replacement before r1 is reviewed -> chk1 replaced, tok1 invalid
        r1b = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", h, "--evidence", ev, "--cases", cs, "--thread", "t-author",
        )
        chk1b = r1b["check_id"]
        self.assertEqual(r1b["round"], 2)  # a replaced submission still used its round
        tok1b = _extract_token(self.runner_state.launched[1]["brief"])

        # Wrong token refused, replaced check refused
        rev_clean = self._write_json("rev_clean.json", {"verdict": "clean", "summary": "Good", "findings": []})
        self.assertIn("not reviewing", self.fails("proto", "review", chk1, "--token", tok1, "--file", rev_clean))
        self.assertIn("invalid token", self.fails("proto", "review", chk1b, "--token", "wrong", "--file", rev_clean))

        # Validation of review.json
        bad_clean = self._write_json("bad_clean.json", {
            "verdict": "clean", "summary": "No",
            "findings": [{"severity": "important", "area": "flow", "title": "Broken", "body": "Dead button"}],
        })
        self.assertIn("refused with blocker or important", self.fails("proto", "review", chk1b, "--token", tok1b, "--file", bad_clean))
        bad_nc = self._write_json("bad_nc.json", {"verdict": "not-clean", "summary": "No", "findings": []})
        self.assertIn("needs at least one", self.fails("proto", "review", chk1b, "--token", tok1b, "--file", bad_nc))

        # Round 2 not-clean -> changes + message enqueued to t-author
        rev_nc = self._write_json("rev_nc.json", {
            "verdict": "not-clean",
            "summary": "Missing empty state.",
            "findings": [{"severity": "blocker", "area": "states", "title": "No empty state", "body": "Add empty state."}],
        })
        out1 = self.ok("proto", "review", chk1b, "--token", tok1b, "--file", rev_nc)
        self.assertFalse(out1["registered"])
        self.assertEqual(out1["state"], "changes")
        outbox = relay.load_outbox()
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["thread"], "t-author")
        self.assertIn("No empty state", outbox[0]["text"])
        self.assertIn("factory proto add", outbox[0]["text"])
        self.assertTrue(outbox[0]["text"].startswith("Design review round 2"))  # word for word, not as the owner's
        self.assertEqual(outbox[0]["label"], "Design review")

        shown_chk = self.ok("proto", "checks", chk1b)
        self.assertEqual(shown_chk["review"]["findings"][0]["title"], "No empty state")
        self.assertIn("No empty state", run_cli("proto", "checks", chk1b)[1])

        # Round 3 not-clean -> registers anyway with checks.review == "not-clean"
        r3 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", h, "--evidence", ev, "--cases", cs,
        )
        self.assertEqual(r3["round"], 3)
        tok3 = _extract_token(self.runner_state.launched[2]["brief"])
        out3 = self.ok("proto", "review", r3["check_id"], "--token", tok3, "--file", rev_nc)
        self.assertTrue(out3["registered"])
        v = store.protos()[0]["versions"][0]
        self.assertEqual((v["v"], v["status"]), (1, "waiting"))
        self.assertEqual(v["checks"]["review"], "not-clean")
        self.assertEqual(v["checks"]["round"], 3)
        self.assertEqual(v["checks"]["findings"][0]["title"], "No empty state")

        # Second verdict refused
        self.assertIn("not reviewing", self.fails("proto", "review", r3["check_id"], "--token", tok3, "--file", rev_clean))

    def test_inherited_base_and_14_day_limit_and_sent_back_answers(self):
        ev = self._write_json("ev.json", self._valid_evidence())
        r1 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev, "--cases", self._valid_cases(),
        )
        tok1 = _extract_token(self.runner_state.launched[0]["brief"])
        rev_clean = self._write_json("rev_clean.json", {"verdict": "clean", "summary": "ok", "findings": []})
        self.ok("proto", "review", r1["check_id"], "--token", tok1, "--file", rev_clean)

        # Mark v1 sent-back (dated 10 days ago)
        t_cap = datetime.now(timezone.utc) - timedelta(days=10)
        with store.lock():
            protos = store.protos()
            v1 = protos[0]["versions"][0]
            v1["status"] = "sent-back"
            v1["sent_back_reason"] = "Make CTA clearer"
            v1["checks"]["evidence"]["captured_at"] = store.iso(t_cap)
            store.save_protos(protos)

        # Delete original screen file to verify persisted screen copy is used for inheritance
        os.unlink(os.path.join(self.tmp.name, "screen.png"))

        # v2 omitting base, design_system, cases, and answers -> fails on missing answers (inherited base/ds ok!)
        ev_no_ans = self._write_json("ev_no_ans.json", {"related": [], "shape": "Clearer CTA."})
        err = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev_no_ans,
        )
        self.assertIn("evidence.answers", err)
        self.assertNotIn("evidence.base", err)
        self.assertNotIn("evidence.design_system", err)
        self.assertNotIn("missing --cases", err)

        # v2 with answers passes and keeps captured_at (does not refresh it)
        ev_ans = self._write_json("ev_ans.json", {
            "related": [],
            "shape": "Clearer CTA.",
            "answers": [{"point": "Make CTA clearer", "done": "Increased contrast and label"}],
        })
        r2 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev_ans,
        )
        tok2 = _extract_token(self.runner_state.launched[1]["brief"])
        self.ok("proto", "review", r2["check_id"], "--token", tok2, "--file", rev_clean)
        v2 = store.protos()[0]["versions"][0]
        self.assertEqual(v2["v"], 2)
        self.assertEqual(v2["checks"]["evidence"]["captured_at"], store.iso(t_cap))
        self.assertEqual(len(v2["cases"]), 5)

        # Push captured_at past 14 days -> inheriting is refused
        with store.lock():
            protos = store.protos()
            protos[0]["versions"][0]["checks"]["evidence"]["captured_at"] = store.iso(
                datetime.now(timezone.utc) - timedelta(days=14, minutes=1)
            )
            store.save_protos(protos)
        err_old = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev_ans,
        )
        self.assertIn("evidence.base", err_old)
        self.assertIn("evidence.design_system", err_old)

    def test_tick_relaunch_then_missing_and_launch_error_handled(self):
        ev = self._write_json("ev.json", self._valid_evidence())
        r1 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link",
            "--file", self._valid_html(), "--evidence", ev, "--cases", self._valid_cases(),
        )
        cid = r1["check_id"]
        run1 = r1["run_id"]
        tok1 = _extract_token(self.runner_state.launched[0]["brief"])

        # Mark first run done without a verdict -> tick relaunches once with new token
        self.runner_state.statuses[run1] = "done"
        actions1 = protogate.tick()
        self.assertEqual(len(actions1), 1)
        self.assertIn("relaunched", actions1[0])
        run2 = self.runner_state.launched[1]["id"]
        tok2 = _extract_token(self.runner_state.launched[1]["brief"])
        self.assertNotEqual(tok1, tok2)

        # Old token no longer works
        rev_clean = self._write_json("rev_clean.json", {"verdict": "clean", "summary": "ok", "findings": []})
        self.assertIn("invalid token", self.fails("proto", "review", cid, "--token", tok1, "--file", rev_clean))

        # Second failure (>60 min timeout) -> registers with checks.review == "missing"
        protogate.tick(now=datetime.now(timezone.utc) + timedelta(minutes=61))
        v = store.protos()[0]["versions"][0]
        self.assertEqual((v["v"], v["status"]), (1, "waiting"))
        self.assertEqual(v["checks"]["review"], "missing")
        self.assertIn("60 minutes", v["checks"]["review_reason"])

        # Launch raising on initial add does not lose submission; relaunch raising registers missing
        ev_other = self._write_json("ev_other.json", self._valid_evidence(
            related=[{"id": "acme-pay-link", "use": "separate surface on same project"}]
        ))
        with mock.patch.object(protogate, "_launch_reviewer", side_effect=store.FactoryError("no dispatcher")):
            r_err = self.ok(
                "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Other link",
                "--file", self._valid_html(), "--evidence", ev_other, "--cases", self._valid_cases(),
            )
            self.assertIsNone(r_err["run_id"])
            self.assertIn("no dispatcher", r_err["launch_error"])
            actions_err = protogate.tick()
            self.assertEqual(len(actions_err), 1)
            p_other = store.find_proto(store.protos(), "acme-other-link")
            self.assertEqual(p_other["versions"][0]["checks"]["review"], "missing")

        # factory build guards protogate.tick errors into warnings
        with mock.patch.object(protogate, "tick", side_effect=RuntimeError("boom")):
            code, obj, err = run_json("build")
            self.assertEqual(code, 0, err)
            self.assertTrue(any("boom" in w for w in obj["warnings"]))

    def _held(self, **kw):
        ev = self._write_json("ev.json", self._valid_evidence(**kw))
        return self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--project", "p1",
                       "--file", self._valid_html(), "--evidence", ev, "--cases", self._valid_cases())

    def test_detector_silent_or_contradictory_output_is_a_failed_scan(self):
        for body in ("exit 0", "echo '[]'; exit 2", "echo '[1]'; exit 2"):
            det = self._make_script("det.sh", "#!/bin/sh\n" + body + "\n")
            problems = []
            res = protogate._run_detector_checks([det], None, "http://127.0.0.1:1", [], problems)
            self.assertEqual(res["status"], "failed", body)
            self.assertIn("scan failed", problems[0])

    def test_detector_advisory_only_passes_whatever_the_exit_code(self):
        for code in (0, 2):
            body = "echo '[{\"antipattern\": \"em-dash-overuse\", \"severity\": \"advisory\"}]'; exit %d" % code
            det = self._make_script("det-advisory.sh", f"#!/bin/sh\n{body}\n")
            problems = []
            res = protogate._run_detector_checks([det], None, "http://127.0.0.1:1", [], problems)
            self.assertEqual((res["status"], res["advisory"], problems), ("passed", 2, []))

    def test_screen_deleted_during_the_checks_leaves_nothing_held(self):
        ev = self._valid_evidence()
        screen = ev["base"]["screens"][0]["file"]

        def checks(*_):
            os.unlink(screen)
            return "passed", "passed"

        config.set_value("proto.browser", "unused")
        with mock.patch.object(protogate, "_run_http_checks", checks):
            err = self.fails(
                "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Pay link", "--file",
                self._valid_html(), "--evidence", self._write_json("ev.json", ev), "--cases", self._valid_cases(),
            )
        self.assertIn("can no longer be read", err)
        self.assertNotIn(screen, err)
        self.assertEqual(protogate._read_checks_store()["checks"], [])
        self.assertFalse(os.path.exists(store.path("protos")))
        self.assertEqual(self.runner_state.launched, [])

    def test_unanswered_changes_register_after_24_hours(self):
        held = self._held()
        now = datetime.now(timezone.utc)
        data = store.read(protogate.CHECKS_REL, {})
        data["checks"][0].update(state="changes", verdict="not-clean", reviewed_at=store.iso(now), review={
            "verdict": "not-clean", "summary": "No shell", "findings": [
                {"severity": "important", "area": "shell", "title": "No nav", "body": "Add it"}]})
        store.write(protogate.CHECKS_REL, data)
        self.assertEqual(protogate.tick(now + timedelta(hours=23)), [])
        self.assertEqual(store.protos(), [])
        self.assertEqual(len(protogate.tick(now + timedelta(hours=25))), 1)
        v = store.protos()[0]["versions"][0]
        self.assertEqual((v["status"], v["checks"]["review"], v["checks"]["findings"][0]["title"]),
                         ("waiting", "not-clean", "No nav"))
        self.assertEqual(protogate.tick(now + timedelta(hours=26)), [])
        self.assertIsNone(protogate.active_submission(held["id"]))

    def test_tick_waits_for_a_launch_in_flight_and_for_an_unreadable_status(self):
        self._held()
        now = datetime.now(timezone.utc)
        with mock.patch.object(protogate.runner, "get", side_effect=RuntimeError("database is locked")):
            self.assertEqual(protogate.tick(now), [])
        data = store.read(protogate.CHECKS_REL, {})
        data["checks"][0]["run_id"] = None
        store.write(protogate.CHECKS_REL, data)
        self.assertEqual(protogate.tick(now), [])
        self.assertEqual(len(protogate.tick(now + timedelta(minutes=10))), 1)

    def test_one_submission_that_cannot_register_does_not_block_the_others(self):
        self._held()
        now = datetime.now(timezone.utc)
        data = store.read(protogate.CHECKS_REL, {})
        bad = data["checks"][0]
        bad.update(run_id=None, last_error="launch failed", launch_attempts=2)
        good = {**bad, "check_id": "chk-2", "pid": "acme-other", "feature": "Other"}
        bad["project"] = "gone"
        data.update(seq=2, checks=[bad, good])
        store.write(protogate.CHECKS_REL, data)
        self.assertEqual(len(protogate.tick(now)), 2)
        self.assertEqual([c["state"] for c in store.read(protogate.CHECKS_REL, {})["checks"]], ["failed", "missing"])
        self.assertEqual([p["id"] for p in store.protos()], ["acme-other"])
        self.assertEqual(protogate.tick(now), [])

    def test_sending_again_before_the_verdict_does_not_reset_the_rounds(self):
        self.assertEqual([self._held()["round"] for _ in range(4)], [1, 2, 3, 3])
        self.assertEqual([c["state"] for c in store.read(protogate.CHECKS_REL, {})["checks"]],
                         ["replaced", "replaced", "replaced", "reviewing"])

    def test_owner_decision_during_the_review_replaces_the_submission(self):
        config.set_value("proto.gate", False)
        self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--project", "p1", "--file", self._valid_html())
        config.set_value("proto.gate", True)
        pid = store.protos()[0]["id"]
        held = self._held(related=[{"id": pid, "use": "Same flow"}])
        protos = store.protos()
        protos[0]["versions"][0].update(status="sent-back", sent_back_reason="Wrong shell")
        store.write("protos.json", protos)
        self.assertEqual(len(protogate.tick()), 1)
        self.assertEqual(store.read(protogate.CHECKS_REL, {})["checks"][0]["state"], "replaced")
        self.assertEqual(len(store.protos()[0]["versions"]), 1)
        self.assertIsNone(protogate.project_submission("p1"))
        self.assertEqual(held["round"], 1)

    def _register_v1_then_hold(self):
        config.set_value("proto.gate", False)
        self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--project", "p1", "--file", self._valid_html())
        config.set_value("proto.gate", True)
        pid = store.protos()[0]["id"]
        return pid, self._held(related=[{"id": pid, "use": "Same flow"}])

    def _review(self, check_id, verdict="clean"):
        token = _extract_token(self.runner_state.launched[-1]["brief"])
        return run_cli("proto", "review", check_id, "--token", token, "--file",
                       self._write_json("rev.json", {"verdict": verdict, "summary": "ok", "findings": []}))

    def _resubmit(self, check_id, ev):
        """Run the command the author gets, as printed."""
        cmd = protogate._add_command_for(protogate.list_or_show_checks(check_id)[0])
        for slot, path in (("<path>", self._valid_html()), ("<evidence.json>", ev), ("<cases.json>", self._valid_cases())):
            cmd = cmd.replace(slot, path)
        return self.ok(*shlex.split(cmd)[1:])

    def test_the_resubmit_command_keeps_the_note(self):
        ev = self._write_json("ev.json", self._valid_evidence())
        for note in ("v1: it's the new flow", "--draft"):
            held = self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--project", "p1", f"--note={note}",
                           "--file", self._valid_html(), "--evidence", ev, "--cases", self._valid_cases())
            held = self._resubmit(held["check_id"], ev)
            self.assertEqual(protogate.list_or_show_checks(held["check_id"])[0]["note"], note)

    def test_the_resubmit_command_runs_as_printed(self):
        held = self._held()  # first version: the prototype is not registered yet, so the project is named
        held = self._resubmit(held["check_id"], self._write_json("ev.json", self._valid_evidence()))
        self.assertEqual((held["round"], self._review(held["check_id"])[0]), (2, 0))
        self.ok("project", "add", "p2", "--product", "acme", "--kind", "build", "--name", "Other")
        ev = self._write_json("ev.json", self._valid_evidence(related=[{"id": held["id"], "use": "Same flow"}]))
        held = self._held(related=[{"id": held["id"], "use": "Same flow"}])
        for move in (["--project", "p2"], ["--no-project"]):
            self.ok("proto", "link", held["id"], *move)
            held = self._resubmit(held["check_id"], ev)

    def test_owner_decision_while_the_checks_run_refuses_the_submission(self):
        pid, _ = self._register_v1_then_hold()
        before = protogate._read_checks_store()

        def checks(*_):
            protos = store.protos()
            protos[0]["versions"][0]["status"] = "validated"
            store.write("protos.json", protos)
            return "passed", "passed"

        config.set_value("proto.browser", "unused")
        ev = self._write_json("ev.json", self._valid_evidence(related=[{"id": pid, "use": "Same flow"}]))
        with mock.patch.object(protogate, "_run_http_checks", checks):
            err = self.fails("proto", "add", "--product", "acme", "--project", "p1", "--feature", "Checkout", "--file",
                             self._valid_html(), "--evidence", ev, "--cases", self._valid_cases())
        self.assertIn("changed while the checks ran", err)
        self.assertEqual(protogate._read_checks_store(), before)

    def test_owner_validation_during_the_review_wins(self):
        pid, held = self._register_v1_then_hold()
        protos = store.protos()
        protos[0]["versions"][0]["status"] = "validated"
        store.write("protos.json", protos)
        code, _, err = self._review(held["check_id"])
        self.assertEqual(code, 1)
        self.assertIn("became validated", err)
        self.assertEqual([v["status"] for v in store.protos()[0]["versions"]], ["validated"])

    def test_link_during_the_review_registers_in_the_new_project(self):
        self.ok("project", "add", "p2", "--product", "acme", "--kind", "build", "--name", "Other")
        pid, held = self._register_v1_then_hold()
        self.ok("proto", "link", pid, "--project", "p2")
        self.assertIsNone(protogate.project_submission("p1"))
        self.assertEqual(protogate.project_submission("p2")["pid"], pid)
        self.assertEqual(self._review(held["check_id"])[0], 0)
        self.assertEqual((store.protos()[0]["project"], store.protos()[0]["versions"][0]["v"]), ("p2", 2))

    def test_submitted_project_wins_unless_the_prototype_moved_during_the_review(self):
        config.set_value("proto.gate", False)
        self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--no-project", "--file", self._valid_html())
        config.set_value("proto.gate", True)
        pid = store.protos()[0]["id"]
        held = self._held(related=[{"id": pid, "use": "Same flow"}])
        self.assertEqual(self._review(held["check_id"])[0], 0)
        self.assertEqual((store.protos()[0]["project"], store.protos()[0].get("no_project")), ("p1", None))
        held = self._held(related=[{"id": pid, "use": "Same flow"}])
        self.ok("proto", "link", pid, "--no-project")
        self.assertIsNone(protogate.project_submission("p1"))
        self.assertEqual(self._review(held["check_id"])[0], 0)
        self.assertEqual((store.protos()[0]["project"], store.protos()[0]["no_project"]), (None, True))

    def test_closed_project_still_takes_a_prototype(self):
        self.ok("project", "close", "p1")
        held = self._held()
        self.assertEqual(self._review(held["check_id"])[0], 0)
        self.assertEqual(store.protos()[0]["project"], "p1")

    def test_prototype_under_a_roadmap_row_gets_its_next_version(self):
        config.set_value("proto.gate", False)
        for feature in ("Checkout", "Refund"):
            self.ok("proto", "add", "--product", "acme", "--feature", feature, "--project", "p1", "--file", self._valid_html())
        config.set_value("proto.gate", True)
        protos = store.protos()
        for p in protos:
            p["project"] = "FEAT-7"
        store.write("protos.json", protos)
        ev = self._write_json("ev.json", self._valid_evidence(related=[{"id": "acme-refund", "use": "Same row"}]))
        for project in (None, "FEAT-7"):  # no project carries the row, then p1 does
            if project:
                self.ok("project", "set", "p1", "--feat", project)
            self.assertEqual([r["id"] for r in protogate.context("acme", "Checkout", "FEAT-7")[0]["related"]], ["acme-refund"])
        held = self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--file", self._valid_html(),
                       "--evidence", ev, "--cases", self._valid_cases())
        self.assertEqual(protogate.project_submission("p1", "FEAT-7", "acme")["pid"], held["id"])
        self.assertIsNone(protogate.project_submission("b1", "FEAT-7", "beta"))
        held = self._resubmit(held["check_id"], ev)
        self.assertEqual(self._review(held["check_id"])[0], 0)
        checkout = store.find_proto(store.protos(), "acme-checkout")
        self.assertEqual((checkout["project"], checkout["versions"][0]["v"]), ("FEAT-7", 2))

    def test_missing_held_page_warns_without_its_path(self):
        held = self._held()
        os.unlink(store.path("protos", held["id"], "held", held["check_id"], "proto.html"))
        self.assertEqual(self._review(held["check_id"])[0], 1)
        self.assertEqual(len(protogate.failed_warnings()), 1)
        self.assertNotIn(self.tmp.name, protogate.failed_warnings()[0])

    def test_unreadable_checks_file_holds_the_project_without_raising(self):
        with open(store.path("proto-checks.json"), "w", encoding="utf-8") as f:
            f.write("{bad")
        self.assertEqual(pm._in_design_review(store.find_project("p1"))["kind"], "protos_unreadable")

    def test_changed_page_fails_with_a_build_warning(self):
        held = self._held()
        path = store.path("protos", held["id"], "held", held["check_id"], "proto.html")
        with open(path, "a", encoding="utf-8") as f:
            f.write("<p>later</p>")
        self.assertIn("changed after it was submitted", self._review(held["check_id"])[2])
        self.assertEqual(store.protos(), [])
        warnings = []
        build.protos_data(warnings)
        self.assertEqual(len(warnings), 1)
        self.assertIn("changed after it was submitted", warnings[0])

    def test_page_data_carries_no_machine_path(self):
        held = self._held()
        self.assertEqual(self._review(held["check_id"])[0], 0)
        self.assertTrue(store.protos()[0]["versions"][0]["checks"]["evidence"]["design_system"])
        data, _ = build.protos_data([])
        self.assertNotIn(self.tmp.name, json.dumps(data))

    def test_no_build_unit_before_the_owner_sees_a_held_first_prototype(self):
        self.ok("plan", "phase", "p1", "Phase 1", "--total", "2", "--start", "2026-12-01", "--due", "2027-01-30")
        self._held()
        with self.assertRaisesRegex(store.FactoryError, "in design review"):
            pm._agent_brief("unit", "p1", datetime.now(timezone.utc))

    def test_no_second_prototyper_while_in_design_review(self):
        self._held()
        with self.assertRaisesRegex(store.FactoryError, "in design review"):
            pm._agent_brief("prototype", "p1", datetime.now(timezone.utc))
        why = pm._proto_reason(datetime.now(timezone.utc), {}, store.find_project("p1"), [], {}, lambda: [])
        self.assertEqual(why["kind"], "proto_review")

    def test_run_project_does_not_relate_its_prototypes(self):
        self.ok("project", "add", "small", "--product", "acme", "--kind", "run", "--name", "Small work")
        config.set_value("proto.gate", False)
        self.ok("proto", "add", "--product", "acme", "--feature", "Export button", "--project", "small", "--file", self._valid_html())
        ctx, _ = protogate.context("acme", "Dark theme", project="small")
        self.assertEqual((ctx["related"], [o["feature"] for o in ctx["others"]]), ([], ["Export button"]))

    def test_new_cases_keep_ids_unique_across_versions(self):
        config.set_value("proto.gate", False)
        for _ in range(2):
            self.ok("proto", "add", "--product", "acme", "--feature", "Checkout", "--project", "p1",
                    "--file", self._valid_html(), "--cases", self._valid_cases())
        new, old = store.protos()[0]["versions"]
        self.assertEqual((old["cases"][0]["id"], new["cases"][0]["id"]), ("c1", "c6"))

    def test_gate_off_is_unchanged(self):
        config.set_value("proto.gate", "false", as_json=True)
        res = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Direct proto",
            "--file", self._valid_html(),
        )
        self.assertEqual((res["v"], res["status"]), (1, "waiting"))
        self.assertNotIn("checks", res)
        self.assertEqual(self.runner_state.launched, [])

    def test_feature_advance_does_not_fail_while_in_review_and_notifies_changes(self):
        f = self.ok("feature", "Add export button", "--repo", "acme/app", "--project", "p1")
        fid = f["id"]
        proto_run = self.runner_state.launched[0]["id"]
        ev = self._write_json("ev.json", self._valid_evidence())
        r1 = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", f"{fid} Add export button",
            "--file", self._valid_html(), "--evidence", ev, "--cases", self._valid_cases(),
        )
        # Prototyper finished -> feature must NOT fail while design review is reviewing
        self.runner_state.statuses[proto_run] = "done"
        adv1 = self.ok("feature", "advance", fid)
        self.assertEqual(adv1["action"], "none")
        self.assertIn("design review (round 1)", adv1["detail"])
        self.assertNotEqual(feature._read_feature(fid)["cur"], "fail")

        # Reviewer says not-clean -> no --thread was given, so feature.advance sends findings to proto_run once
        tok1 = _extract_token(self.runner_state.launched[1]["brief"])
        rev_nc = self._write_json("rev_nc.json", {
            "verdict": "not-clean",
            "summary": "Needs mobile drawer.",
            "findings": [{"severity": "important", "area": "mobile", "title": "Overflow", "body": "Fix 390px."}],
        })
        self.ok("proto", "review", r1["check_id"], "--token", tok1, "--file", rev_nc)
        adv2 = self.ok("feature", "advance", fid)
        self.assertEqual(adv2["action"], "none")
        self.assertEqual(len(self.runner_state.sent), 1)
        self.assertEqual(self.runner_state.sent[0]["run_id"], proto_run)
        self.assertIn("Overflow", self.runner_state.sent[0]["text"])
        self.assertEqual(self.runner_state.sent[0]["kind"], "release")  # never delivered as the owner's words
        # Second advance doesn't duplicate the send
        self.runner_state.statuses[proto_run] = "done"
        self.ok("feature", "advance", fid)
        self.assertEqual(len(self.runner_state.sent), 1)

    @unittest.skipUnless(os.environ.get("FACTORY_TEST_BROWSER"), "set FACTORY_TEST_BROWSER to a Chromium binary")
    def test_real_browser_render_check(self):
        config.set_value("proto.browser", os.environ["FACTORY_TEST_BROWSER"])
        ev = self._write_json("ev.json", self._valid_evidence())
        good = self._valid_html("good.html")
        res = self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Good real",
            "--file", good, "--evidence", ev, "--cases", self._valid_cases(),
        )
        self.assertTrue(res["held"])

        tall = self._write("tall.html", "<!doctype html><html><body style='margin:0'>"
                                        "<div style='width:100vw;height:300vh'>Tall</div></body></html>")
        self.assertTrue(self.ok(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Tall real", "--file", tall,
            "--evidence", ev,
            "--cases", self._valid_cases())["held"])

        bad_overflow = self._write(
            "bad_overflow.html",
            "<!doctype html><html><body style='margin:0'><div style='width:600px'>Wide</div></body></html>",
        )
        err = self.fails(
            "proto", "add", "--product", "acme", "--project", "p1", "--feature", "Wide real",
            "--file", bad_overflow, "--evidence", ev, "--cases", self._valid_cases(),
        )
        self.assertIn("390x844", err)
        self.assertIn("horizontal overflow", err)


if __name__ == "__main__":
    unittest.main()
