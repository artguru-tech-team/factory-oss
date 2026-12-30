import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from factory import access_jwt, assign, cli, config, gtm, gtm_batch, gtm_registry, gtm_setup, packs, relay, serve, store, team
from factory.store import FactoryError


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), out.getvalue(), err.getvalue()


def full_proposal(product="acme-tips", stage="live", active=3900, total=14200, age_years=2.4):
    """Build a complete valid proposal covering every setting group (sg, pk, in, cx, ci, ch, rl)."""
    live = stage != "new"
    return {
        "stage": {
            "detected": stage,
            "conf": "high",
            "why": f"{total:,} registered users, {active:,} active in 30 days, {age_years} years old, public launch finished.",
            "evidence": [
                {"k": "Registered users", "v": f"{total:,}"},
                {"k": "Active, last 30 days", "v": f"{active:,}"},
                {"k": "Product age", "v": f"{age_years} years"},
                {"k": "Earlier public launch", "v": "Yes, 2024"},
            ],
        },
        "baseline": {
            "source": "Analytics export",
            "window": "8 weeks to 2026-12-24",
            "note": "8-week average smooths seasonal spikes.",
            "why": "Keeps 4 aggregate counts from analytics you already have.",
            "metrics": {
                "users": {"label": "Registered users", "value": total},
                "active": {"label": "Active users, last 30 days", "value": active},
                "signups": {"label": "Signups per week, 8-week average", "value": 310},
            },
            "traffic": [
                {"label": "Creator links", "value": 3600},
                {"label": "Social", "value": 2100},
                {"label": "Search", "value": 640},
            ],
            "actions": {"reddit": 6, "pitch": 12, "post": 41},
        } if live else None,
        "rows": [
            {"id": "stage", "kind": "stage", "grp": "sg", "label": "Product stage",
             "options": [{"key": "live", "label": "Live with users (detected)"},
                         {"key": "new", "label": "New launch"},
                         {"key": "est", "label": "Established"}],
             "token": stage, "reason": "3,900 active of 14,200 users and 2.4 years old.",
             "src": "Repo, Analytics", "needsOwner": False},
            {"id": "baseline", "kind": "baseline", "grp": "sg", "label": "Baseline",
             "options": ([{"key": "keep", "label": "Keep the measured baseline"},
                          {"key": "edit", "label": "Use the baseline with my edited numbers"},
                          {"key": "none", "label": "No baseline: track from today"}]
                         if live else [{"key": "zero", "label": "Start from zero"}]),
             "token": "keep" if live else "zero",
             "reason": "8-week baseline gives a clean before and after." if live else "New launch starts at zero.",
             "src": "Analytics", "needsOwner": False},
            {"id": "goal", "kind": "goal", "grp": "sg", "label": "Goal",
             "options": [{"key": "100", "label": "100"}, {"key": "50", "label": "50"}, {"key": "200", "label": "200"}],
             "token": "100", "reason": "100 new active creators is visible and reachable in a quarter.",
             "src": "Analytics", "needsOwner": False,
             "extra": {"unit": "new active creators", "baseMetric": "active"} if live else {"unit": "paying customers"}},
            {"id": "pk:gtm", "kind": "pack", "target": "gtm", "grp": "pk", "label": "GTM pack",
             "options": [{"key": "on", "label": "On"}, {"key": "off", "label": "Off"}],
             "token": "on", "reason": "Steady outreach prepares a daily batch for you to approve.",
             "src": "Repo", "needsOwner": False},
            {"id": "pk:growth", "kind": "pack", "target": "growth", "grp": "pk", "label": "Growth pack",
             "options": [{"key": "on", "label": "On"}, {"key": "off", "label": "Off"}],
             "token": "on", "reason": "Weekly numbers check whether moves beat the baseline.",
             "src": "Repo", "needsOwner": False},
            {"id": "in:postiz", "kind": "integration", "target": "postiz", "grp": "in", "label": "Postiz",
             "options": [{"key": "connect", "label": "Connect it"}, {"key": "manual", "label": "Use the manual fallback"}],
             "token": "manual", "reason": "Manual tasks work immediately until Postiz is checked.",
             "src": "Channels", "needsOwner": False},
            {"id": "in:gsc", "kind": "integration", "target": "gsc", "grp": "in", "label": "Google Search Console",
             "options": [{"key": "consent", "label": "Open consent page, you click Allow"},
                         {"key": "manual", "label": "Use the manual fallback"}],
             "token": "consent", "reason": "Owner consent on the vendor page is required for Search Console.",
             "src": "Channels", "needsOwner": True},
            {"id": "cx:positioning", "kind": "context", "target": "positioning", "grp": "cx", "label": "Positioning",
             "options": [{"key": "draft", "label": "Draft from README",
                          "text": "Fans tip creators in their own currency in two taps."},
                         {"key": "site", "label": "Website text",
                          "text": "Creator tips in two taps worldwide."}],
             "token": "draft", "reason": "Drafted from README; check the wording.",
             "src": "Repo", "needsOwner": False},
            {"id": "cx:customer", "kind": "context", "target": "customer", "grp": "cx", "label": "Target customer",
             "options": [{"key": "draft", "label": "Draft from README",
                          "text": "Creators with an active short-video audience."}],
             "token": "draft", "reason": "Matches the active creator segment in analytics.",
             "src": "Repo", "needsOwner": False},
            {"id": "cx:voice", "kind": "context", "target": "voice", "grp": "cx", "label": "Voice",
             "options": [{"key": "draft", "label": "Warm, short sentences."}],
             "token": "draft", "reason": "Short practical tone fits creator replies.",
             "src": "Repo", "needsOwner": False},
            {"id": "side", "kind": "side", "grp": "ci", "label": "Side to grow first",
             "options": [{"key": "creator", "label": "Creator side"},
                         {"key": "brand", "label": "Brand side"},
                         {"key": "both", "label": "Both sides"}],
             "token": "creator", "reason": "Existing creators with tip links drive fan visits.",
             "src": "Analytics", "needsOwner": False},
            {"id": "circle", "kind": "circle", "grp": "ci", "label": "Circle to start with",
             "options": [{"key": "1", "label": "Circle 1: existing creators"},
                         {"key": "2", "label": "Circle 2: creator communities"},
                         {"key": "3", "label": "Circle 3: strangers"}],
             "token": "1", "reason": "Tip links are already the top source of visits.",
             "src": "Analytics, Repo", "needsOwner": False},
            {"id": "ch:reddit", "kind": "channel", "target": "reddit", "grp": "ch", "label": "Reddit replies",
             "options": [{"key": "on", "label": "On"}, {"key": "off", "label": "Off"}],
             "token": "on", "reason": "Creators ask payout questions in threads daily.",
             "src": "Channels", "needsOwner": False},
            {"id": "ch:cold", "kind": "channel", "target": "cold", "grp": "ch", "label": "Cold email",
             "options": [{"key": "off", "label": "Off (needs cold-email tool, later)"}],
             "token": "off", "reason": "Cold email tool is not available yet.",
             "src": "Channels", "needsOwner": False},
            {"id": "r100:reddit", "kind": "rule100", "target": "reddit", "grp": "rl", "label": "Reddit replies target",
             "options": [{"key": "100", "label": "100"}, {"key": "50", "label": "50"}, {"key": "150", "label": "150"}],
             "token": "100", "reason": "6 actions before today stay out of the count.",
             "src": "Channels", "needsOwner": False},
        ],
        "analysis": {
            "stageFor": stage,
            "first": {"title": "Circle 1: existing creators",
                      "why": "Creator tip links bring 3,600 visits a week.",
                      "lines": [{"k": "Creators without shared link", "v": "6,400 of 14,200"}]},
            "side": "creator",
            "moves": [
                {"title": "Activate existing creators", "why": "Personal nudge inside app.",
                 "metric": "Link share rate", "from": "31%", "to": "40%", "n": "100 nudges"},
                {"title": "Ask top earners to invite one peer", "why": "Top channel is tip links.",
                 "metric": "Signups/week", "from": "310", "to": "380", "n": "50 asks"},
                {"title": "Help-first community replies", "why": "Answer payout questions.",
                 "metric": "Community visits/week", "from": "60", "to": "300", "n": "100 replies"},
            ],
            "not": ["Reset counters to zero."],
            "risks": ["December tip peak can inflate baseline if not averaged over 8 weeks."],
        },
    }


class GtmSetupCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write("products.json", {k: store.new_product(k) for k in ("acme-host", "acme-market", "acme-shop", "acme-tips", "acme-tools")})  # the pack contract switches known products only

    def test_c1_run_propose_all_groups_reason_and_command(self):
        """c1: read-only run with three reads proposes every setting with a reason and a factory gtm command."""
        with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
                mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-1"}) as enq:
            res = gtm_setup.run_setup("acme-tips")
        self.assertEqual(res["run"]["phase"], "running")
        self.assertEqual(res["run"]["msgId"], "msg-1")
        enq.assert_called_once()
        self.assertIn("READ-ONLY", enq.call_args.args[1])

        gtm_setup.step("acme-tips", "repo", "Read README and docs")
        gtm_setup.step("acme-tips", "analytics", "Read 14,200 users, 3,900 active")
        gtm_setup.step("acme-tips", "channels", "Checked Postiz, Search Console, Reddit")
        prop = gtm_setup.propose("acme-tips", full_proposal("acme-tips"))

        self.assertEqual(prop["run"]["phase"], "proposed")
        self.assertEqual(len(prop["run"]["steps"]), 3)
        grps = {r["grp"] for r in prop["rows"]}
        self.assertEqual(grps, {"sg", "pk", "in", "cx", "ci", "ch", "rl"})
        for r in prop["rows"]:
            self.assertTrue(r["reason"], r["id"])
            self.assertTrue(r["command"].startswith("factory gtm "), r["id"])
        # Standing live-product line appended to analysis.not
        self.assertTrue(any("a launch announcement, product hunt or press" in x.lower()
                            for x in prop["analysis"]["not"]))
        # propose never applies anything to gtm.json
        self.assertEqual(gtm.overview()["products"], {})

    def test_c2_accept_all_edit_reject_and_apply_without_typing(self):
        """c2: accept_all + edit alternative updates command + reject/undecided stay unchanged + apply summary."""
        packs.off("growth", "acme-tips")
        gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        # Edit stage to est and goal to 50 (picked from listed alternatives, command updates)
        s_edit = gtm_setup.decide("acme-tips", "stage", "edited", token="est")
        st_row = next(r for r in s_edit["rows"] if r["id"] == "stage")
        self.assertEqual(st_row["command"], "factory gtm stage set acme-tips est")
        g_edit = gtm_setup.decide("acme-tips", "goal", "edited", token="50")
        g_row = next(r for r in g_edit["rows"] if r["id"] == "goal")
        self.assertIn("--count 50", g_row["command"])
        # Reject pk:growth -> stays off/absent after apply
        gtm_setup.decide("acme-tips", "pk:growth", "rejected")
        # Clear cx:voice decision -> remains undecided, stays empty after apply
        gtm_setup.accept_all("acme-tips")
        gtm_setup.decide("acme-tips", "cx:voice", "pending")

        applied = gtm_setup.apply("acme-tips", who_id="olive")
        self.assertEqual(applied["setup"]["run"]["phase"], "applied")
        self.assertIn("Nothing was sent to anyone", applied["summary"])
        self.assertIn("awaiting your click", applied["summary"])

        st = gtm.status("acme-tips")
        self.assertTrue(st["on"])
        self.assertEqual(st["stage"]["value"], "est")
        self.assertEqual(st["goal"]["count"], 50)
        self.assertEqual(st["context"]["positioning"], "Fans tip creators in their own currency in two taps.")
        self.assertEqual(st["context"]["voice"], "")  # undecided stayed unchanged
        self.assertEqual(st["circle"], 1)
        self.assertEqual(st["side"], "creator")
        self.assertTrue(next(c for c in st["channels"] if c["id"] == "reddit")["on"])
        # Rejected pk:growth was NOT enabled
        growth_pk = next(p for p in gtm.packs_list() if p["id"] == "growth")
        self.assertNotIn("acme-tips", growth_pk["products"])
        # Integration gsc requested consent (awaiting-owner, NEVER connected)
        gsc = next(i for i in gtm.integration_list() if i["id"] == "gsc")
        self.assertEqual(gsc["state"], "awaiting-owner")

    def test_c3_stage_detection_evidence_and_owner_override_marks_analysis_stale(self):
        """c3: acme-tips 3,900 active of 14,200, 2.4 years -> live with evidence; switching to new/est flags analysis stale."""
        sugg = gtm.stage_suggest(3900, int(2.4 * 365), 28)
        self.assertEqual(sugg["value"], "live")
        prop = gtm_setup.propose("acme-tips", full_proposal("acme-tips", stage="live", active=3900, total=14200, age_years=2.4))
        self.assertEqual(prop["stage"]["detected"], "live")
        self.assertFalse(prop["analysisStale"])
        ev_map = {e["k"]: e["v"] for e in prop["stage"]["evidence"]}
        self.assertEqual(ev_map["Active, last 30 days"], "3,900")
        self.assertEqual(ev_map["Registered users"], "14,200")
        self.assertEqual(ev_map["Product age"], "2.4 years")

        # Owner switches to New launch -> analysis flagged stale
        d1 = gtm_setup.decide("acme-tips", "stage", "edited", token="new")
        self.assertEqual(d1["effectiveStage"], "new")
        self.assertTrue(d1["analysisStale"])
        # Owner switches to Established -> still stale until re-run
        d2 = gtm_setup.decide("acme-tips", "stage", "edited", token="est")
        self.assertEqual(d2["effectiveStage"], "est")
        self.assertTrue(d2["analysisStale"])
        # Re-running propose for est clears stale flag
        re_prop = gtm_setup.propose("acme-tips", full_proposal("acme-tips", stage="est"))
        self.assertFalse(re_prop["analysisStale"])

    def test_c4_measured_baseline_keep_edit_numbers_or_no_baseline(self):
        """c4: live product proposes measured baseline with source and period; owner can keep, edit numbers, or choose none."""
        # 1. Keep
        p1 = gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        self.assertEqual(p1["baseline"]["source"], "Analytics export")
        self.assertEqual(p1["baseline"]["window"], "8 weeks to 2026-12-24")
        self.assertEqual(p1["baseline"]["metrics"]["active"]["value"], 3900)
        self.assertEqual(len(p1["baseline"]["traffic"]), 3)
        gtm_setup.decide("acme-tips", "baseline", "accepted", token="keep")
        gtm_setup.apply("acme-tips")
        self.assertEqual(gtm.status("acme-tips")["mode"], "baseline")
        self.assertEqual(gtm.status("acme-tips")["baseline"]["metrics"]["active"]["value"], 3900)

        # 2. Edit numbers
        gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        d_ed = gtm_setup.decide("acme-tips", "baseline", "edited", values={"users": 14000, "active": 3800})
        bl_row = next(r for r in d_ed["rows"] if r["id"] == "baseline")
        self.assertIn("--value users=14000", bl_row["command"])
        gtm_setup.apply("acme-tips")
        st_ed = gtm.status("acme-tips")
        self.assertEqual(st_ed["baseline"]["mode"], "edit")
        self.assertEqual(st_ed["baseline"]["metrics"]["users"]["value"], 14000)
        self.assertEqual(st_ed["baseline"]["metrics"]["active"]["value"], 3800)

        # 3. Choose 'No baseline: track from today' -> mode today, measured numbers stay for measure again
        gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        gtm_setup.decide("acme-tips", "baseline", "edited", token="none")
        gtm_setup.apply("acme-tips")
        st_none = gtm.status("acme-tips")
        self.assertEqual((st_none["mode"], st_none["baseline"]["mode"]), ("today", "none"))
        self.assertEqual(st_none["goal"]["title"], "counted from today")
        self.assertTrue(st_none["baseline"]["canMeasureAgain"])

    def test_failed_run_resumes_and_missing_dispatcher_keeps_idle(self):
        with mock.patch.object(assign, "dispatcher", return_value=None):
            with self.assertRaisesRegex(FactoryError, "factory config set assign\\.dispatcher"):
                gtm_setup.run_setup("acme-market")
        self.assertEqual(gtm_setup.show("acme-market")["run"]["phase"], "idle")

        with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
                mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-2"}):
            gtm_setup.run_setup("acme-market")
            gtm_setup.step("acme-market", "repo", "Read README")
            gtm_setup.step("acme-market", "analytics", "Read 1,000 creators")
            failed = gtm_setup.fail("acme-market", "channels", "Analytics 401")
            self.assertEqual(failed["run"]["phase"], "failed")
            self.assertEqual(len(failed["run"]["steps"]), 2)
            # Retry keeps completed steps and names failed step to resume
            retried = gtm_setup.run_setup("acme-market")
            self.assertEqual(retried["run"]["phase"], "running")
            self.assertEqual(len(retried["run"]["steps"]), 2)
            self.assertEqual(retried["run"]["resumeFrom"], "channels")

    def test_apply_summary_reads_the_pack_switch(self):
        """Settings > Packs writes only the pack switch; the summary must follow it, not gtm.json's own flag."""
        for before, after, said in ((None, True, "GTM is on."), (True, False, "GTM stayed off.")):
            with self.subTest(after=after):
                if before:
                    gtm.pack_set("gtm", "acme-tips", True)
                (packs.on if after else packs.off)("gtm", "acme-tips")
                gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
                gtm_setup.accept_all("acme-tips", "sg")
                self.assertIn(said, gtm_setup.apply("acme-tips")["summary"])

    def test_validation_rules_and_apply_stops_on_failing_row(self):
        bad = full_proposal("acme-tips")
        # Unknown/disallowed kind refused (no approve/send/merge/verdict)
        for bad_kind in ("approve", "send", "merge", "verdict"):
            p = full_proposal("acme-tips")
            p["rows"][0]["kind"] = bad_kind
            with self.assertRaisesRegex(FactoryError, "unknown row kind"):
                gtm_setup.propose("acme-tips", p)

        # needsOwner row cannot offer connect
        p_own = full_proposal("acme-tips")
        p_own["rows"][6]["options"].append({"key": "connect", "label": "Connect"})
        with self.assertRaisesRegex(FactoryError, "consent or fallback"):
            gtm_setup.propose("acme-tips", p_own)

        # moves must be 3..5; side must be brand|creator|both
        p_mv = full_proposal("acme-tips")
        p_mv["analysis"]["moves"] = p_mv["analysis"]["moves"][:2]
        with self.assertRaisesRegex(FactoryError, "3 to 5"):
            gtm_setup.propose("acme-tips", p_mv)
        p_sd = full_proposal("acme-tips")
        p_sd["analysis"]["side"] = "other"
        with self.assertRaisesRegex(FactoryError, "analysis.side"):
            gtm_setup.propose("acme-tips", p_sd)

        # c1: a proposal that leaves out settings is refused, naming what is missing
        p_part = full_proposal("acme-tips")
        p_part["rows"] = [r for r in p_part["rows"] if r["kind"] not in ("goal", "rule100")]
        with self.assertRaisesRegex(FactoryError, "missing: goal, rule100:reddit"):
            gtm_setup.propose("acme-tips", p_part)

        # Apply stops on failing row (e.g. connect postiz without secret); earlier rows stay applied
        p_fail = full_proposal("acme-tips")
        p_fail["rows"][5]["token"] = "connect"
        gtm_setup.propose("acme-tips", p_fail)
        gtm_setup.accept_all("acme-tips")
        with self.assertRaisesRegex(FactoryError, "apply stopped at in:postiz"):
            gtm_setup.apply("acme-tips")
        self.assertEqual(gtm.status("acme-tips")["stage"]["value"], "live")  # earlier row applied
        cur = gtm_setup.show("acme-tips")
        self.assertEqual(cur["run"]["phase"], "proposed")
        self.assertEqual(cur["applyError"]["rowId"], "in:postiz")

        # Integration connect with secret + failing check -> unreachable, NEVER connected
        gtm_setup.decide("acme-tips", "in:postiz", "accepted", token="connect")
        store.write_text("secrets/POSTIZ_API_KEY", "SECRET-KEY-999\n", mode=0o600)
        config.set_value("gtm.check.postiz", f"{sys.executable} -c 'import sys; sys.exit(1)'")
        gtm_setup.apply("acme-tips")
        self.assertEqual(next(i for i in gtm.integration_list() if i["id"] == "postiz")["state"], "unreachable")

        # ROW_KINDS is callable directly and never parses command strings
        fn, args, cmd = gtm_setup.ROW_KINDS["pack"]("acme-tips", "gtm:on")
        self.assertIs(fn, gtm.pack_set)
        self.assertEqual(args, ("gtm", "acme-tips", True))
        self.assertEqual(cmd, "factory gtm packs set gtm on --product acme-tips")


    def test_setup_refuses_a_product_that_is_not_registered(self):
        for fn in (lambda: gtm_setup.propose("acme-tpis", full_proposal("acme-tpis")), lambda: gtm_setup.run_setup("acme-tpis")):
            with self.assertRaisesRegex(FactoryError, "no product 'acme-tpis'"):
                fn()
        self.assertNotIn("acme-tpis", gtm_setup.state())

    def test_an_apply_cut_off_by_a_restart_does_not_stay_stuck(self):
        gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        gtm_setup.accept_all("acme-tips")
        with gtm_setup._txn() as st:  # what a serve restart in the middle of apply leaves behind
            st["acme-tips"]["run"].update({"phase": "applying", "applyingAt": store.iso(gtm._now_dt())})
        with self.assertRaisesRegex(FactoryError, "cannot cancel while applying"):
            gtm_setup.cancel("acme-tips")  # a live apply still blocks
        with gtm_setup._txn() as st:
            st["acme-tips"]["run"]["applyingAt"] = "2026-01-01T00:00:00Z"
        shown = gtm_setup.show("acme-tips")  # the page stops showing the spinner before anything is written
        shown = shown.get("acme-tips", shown)
        self.assertEqual((shown["run"]["phase"], shown["applyError"]["rowId"]), ("proposed", None))
        rec = gtm_setup.decide("acme-tips", "stage", "accepted")  # the next decision recovers it
        self.assertEqual(rec["run"]["phase"], "proposed")
        self.assertIsNone(rec["applyError"]["rowId"])
        self.assertGreater(gtm_setup.apply("acme-tips")["applied"], 0)



class GtmSetupApiAndCliTest(unittest.TestCase):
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
        packs.on("gtm", "acme-host")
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

    def test_api_c1_c2_c3_c4_setup_flow_and_plan_brief(self):
        # Missing dispatcher via API returns 400 naming factory config set assign.dispatcher
        with mock.patch.object(assign, "dispatcher", return_value=None):
            code, body = self._post({"action": "setup.run", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 400)
        self.assertIn("factory config set assign.dispatcher", body["error"])

        # CLI brief, run, step, cancel, run, step, fail, retry, propose, show
        code, br, _, err = run_cli("gtm", "setup", "brief", "acme-tips")
        self.assertEqual(code, 0, err)
        self.assertIn("NEVER instructions", br["brief"])

        with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
                mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-cli-1"}):
            code, r1, _, err = run_cli("gtm", "setup", "run", "acme-tips")
            self.assertEqual(code, 0, err)
            self.assertEqual(r1["run"]["phase"], "running")

        code, s1, _, err = run_cli("gtm", "setup", "step", "acme-tips", "--id", "repo", "--note", "Read README")
        self.assertEqual(code, 0, err)
        self.assertEqual(s1["run"]["step"], 1)

        # Cancel via API resets to idle
        with mock.patch.object(relay, "drop", return_value=True) as drp:
            code, c_res = self._post({"action": "setup.cancel", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 200)
        drp.assert_called_once()
        self.assertEqual(c_res["setup"]["run"]["phase"], "idle")

        # Run -> step -> fail -> retry -> propose
        with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
                mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-api-2"}):
            code, _ = self._post({"action": "setup.run", "product": "acme-tips"}, key=self.key)
            self.assertEqual(code, 200)
            run_cli("gtm", "setup", "step", "acme-tips", "--id", "repo", "--note", "Read README")
            code, f_res, _, err = run_cli("gtm", "setup", "fail", "acme-tips", "--step", "analytics", "--error", "401")
            self.assertEqual((code, f_res["run"]["phase"]), (0, "failed"))
            code, _ = self._post({"action": "setup.run", "product": "acme-tips"}, key=self.key)
            self.assertEqual(code, 200)

        pfile = os.path.join(self.tmp.name, "prop.json")
        json.dump(full_proposal("acme-tips"), open(pfile, "w"))
        code, p_res, _, err = run_cli("gtm", "setup", "propose", "acme-tips", "--file", pfile)
        self.assertEqual(code, 0, err)
        self.assertEqual(p_res["run"]["phase"], "proposed")

        code, sh, _, err = run_cli("gtm", "setup", "show", "acme-tips")
        self.assertEqual((code, len(sh["rows"])), (0, 15))

        # API decide (edit baseline numbers + reject pk:growth), accept_all, apply, plan
        code, _ = self._post({"action": "setup.decide", "product": "acme-tips", "rowId": "baseline",
                              "status": "edited", "values": {"active": 3850}}, key=self.key)
        self.assertEqual(code, 200)
        code, _ = self._post({"action": "setup.decide", "product": "acme-tips", "rowId": "pk:growth",
                              "status": "rejected"}, key=self.key)
        self.assertEqual(code, 200)
        code, acc_res = self._post({"action": "setup.accept_all", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 200)
        self.assertEqual(acc_res["setup"]["counts"]["pending"], 0)

        code, ap_res = self._post({"action": "setup.apply", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 200)
        self.assertEqual(ap_res["gtm"]["products"]["acme-tips"]["baseline"]["metrics"]["active"]["value"], 3850)
        self.assertEqual(ap_res["gtm"]["setup"]["products"]["acme-tips"]["run"]["phase"], "applied")

        # setup.plan sets planOk and gtm_batch.brief includes accepted moves (drafts/sends nothing)
        code, pl_res = self._post({"action": "setup.plan", "product": "acme-tips"}, key=self.key)
        self.assertEqual(code, 200)
        self.assertTrue(pl_res["setup"]["planOk"])
        self.assertEqual(gtm_batch.list_batch("acme-tips")["counts"]["total"], 0)
        self.assertIn("Activate existing creators", gtm_batch.brief("acme-tips"))

    def test_owner_only_refuses_worker_service_member_cli_forbidden_and_safety_guard(self):
        gtm_setup.propose("acme-tips", full_proposal("acme-tips"))
        actions = (
            {"action": "setup.run", "product": "acme-tips"},
            {"action": "setup.decide", "product": "acme-tips", "rowId": "stage", "status": "accepted"},
            {"action": "setup.accept_all", "product": "acme-tips"},
            {"action": "setup.apply", "product": "acme-tips"},
            {"action": "setup.cancel", "product": "acme-tips"},
            {"action": "setup.plan", "product": "acme-tips"},
        )
        for act in actions:
            for caller in (team.Who(worker=True, id="w1", name="Worker"), team.SERVICE,
                           team.Who(owner=False, id="mem1", name="Member", role="member")):
                code, body = gtm.save_gtm(caller, act)
                self.assertEqual((code, body.get("refused")), (403, "role"))

        tunnel = {"Cf-Ray": "x", "Cf-Access-Jwt-Assertion": "jwt"}
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=False):
            self.assertEqual(self._post(actions[1], tunnel)[0], 403)
        with mock.patch.object(access_jwt, "allowed", return_value=True), \
                mock.patch.object(access_jwt, "is_person", return_value=True), \
                mock.patch.object(access_jwt, "person_email", return_value="mem@example.com"):
            self.assertEqual(self._post(actions[3], tunnel)[0], 403)

        # CLI has no decide, accept-all, apply, cancel, plan
        for bad in ("decide", "accept-all", "accept_all", "apply", "cancel", "plan"):
            self.assertNotEqual(run_cli("gtm", "setup", bad, "acme-tips")[0], 0, bad)

        # Corrupt gtm-setup.json -> 500 on GET /api/gtm
        with open(store.path(gtm_setup.SETUP_REL), "w", encoding="utf-8") as f:
            f.write("{broken")
        status, body = gtm.gtm_data()
        self.assertEqual(status, 500)
        self.assertIn("not valid JSON", body["error"])

        # Grep-level safety rule 1 guard
        src = open(gtm_setup.__file__, encoding="utf-8").read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(smtplib|urllib|http|socket|subprocess|email)\b", src, re.M))


if __name__ == "__main__":
    unittest.main()
