import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import build, cli, org, store, supervisor, t3, tokens, sources, skills, board
from tests import datasource_env

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)  # a Wednesday


def iso(dt):
    return store.iso(dt)


class OrgDataTest(unittest.TestCase):
    """org.org_data on a temp state: registry, event mapping, statuses, extras, error state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.tz("UTC")
        self.seq = 0

    def tz(self, name):
        """The server's local time zone, which cron's schedule is read in."""
        old = os.environ.get("TZ")
        os.environ["TZ"] = name
        time.tzset()

        def back():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(back)

    def ev(self, typ, at, **data):
        self.seq += 1
        store.append_line("events.jsonl", {"seq": self.seq, "at": iso(at), "type": typ, **data})

    def test_registry_has_every_lead_and_no_orphan(self):
        agents = org.org_data(NOW, [])["agents"]
        ids = {a["id"] for a in agents}
        leads = {a["id"] for a in agents if a["reports"] == "owner" and a.get("lead")}
        self.assertEqual(leads, {"supervisor", "pm", "release", "plumbing"})
        self.assertIn("owner", ids)
        for a in agents:
            self.assertIn(a["reports"], ids | {None}, a["id"])
        # the registry's own schedule fields are well formed
        for a in agents:
            self.assertTrue(a["when"], a["id"])
            if a.get("at"):
                for hm in a["at"]:
                    self.assertRegex(hm, r"^\d{2}:\d{2}$")

    def test_actions_map_to_the_right_agent(self):
        self.ev("cli", NOW - timedelta(minutes=3), cmd="merges ask", project=None, ok=True)
        self.ev("cli", NOW - timedelta(hours=2), cmd="release plan", project=None, ok=True)
        self.ev("nudge", NOW - timedelta(minutes=40), project="p1", thread="t1", result="nudged")
        self.ev("agent.status", NOW - timedelta(minutes=60), thread="t9", project="p1",
                hc="13D7", old="running", new="done")
        self.ev("finding.opened", NOW - timedelta(minutes=90), signature="p1:health-mismatch",
                severity="warn", project="p1")
        # a command with no single agent behind it (the owner's, a session's) is not mapped
        self.ev("cli", NOW - timedelta(minutes=10), cmd="product set", project=None, ok=True)
        # a session asking the owner and posting an update; the weekly support outputs are not the sweep
        self.ev("cli", NOW - timedelta(minutes=50), cmd="ask", project="p1", ok=True)
        self.ev("cli", NOW - timedelta(minutes=55), cmd="update", project="p1", ok=True)
        self.ev("cli", NOW - timedelta(minutes=58), cmd="support outputs run", project=None, ok=True)
        # outside the 24 h window
        self.ev("cli", NOW - timedelta(hours=30), cmd="digest run", project=None, ok=True)
        d = org.org_data(NOW, [])
        got = {(x["agent"], x["kind"]) for x in d["actions"]}
        self.assertIn(("merges", "run"), got)
        self.assertIn(("release", "run"), got)
        self.assertIn(("autopilot", "nudge"), got)
        self.assertIn(("builder", "update"), got)
        self.assertIn(("supervisor", "finding.opened"), got)
        self.assertIn(("builder", "ask"), got)
        self.assertIn(("builder", "update"), got)
        self.assertNotIn(("support", "run"), got)
        self.assertNotIn(("digest", "run"), got)   # outside the window
        self.assertNotIn(("owner", "run"), got)     # product set is nobody's action here
        self.assertIsNone(d["error"])

    def test_an_owner_answer_is_labelled_answered(self):
        self.ev("relay.delivered", NOW - timedelta(minutes=30), item="a17", thread="t1")
        self.ev("relay.delivered", NOW - timedelta(minutes=20), item="pm-talk-3", thread="t2")
        d = org.org_data(NOW, [])
        owner = [x for x in d["actions"] if x["agent"] == "owner"]
        relay = [x for x in d["actions"] if x["agent"] == "relay"]
        self.assertEqual([(x["kind"], x["text"]) for x in owner], [("answered", "Answered a17")])
        self.assertEqual([x["kind"] for x in relay], ["deliver", "deliver"])

    def test_an_agent_with_no_action_in_its_window_is_late(self):
        # Wednesday noon: triage (daily 06:00) had its window pass with no event at all
        d = org.org_data(NOW, [])
        by = {a["id"]: a for a in d["agents"]}
        self.assertEqual(by["triage"]["status"], "late")
        self.assertIn("06:00", by["triage"]["problem"])
        self.assertEqual(by["sweep"]["status"], "late")
        # the digest (18:00) has no slot yet today: yesterday's run left the 24 h window, so it is not judged
        self.assertEqual(by["digest"]["status"], "ok")
        # a run inside the window clears it
        self.ev("cli", NOW - timedelta(hours=1), cmd="sweep run", project=None, ok=True)
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["sweep"]["status"], "ok")

    def test_the_schedule_is_read_in_the_server_local_time(self):
        self.tz("Europe/Berlin")  # UTC+1 in November: cron's 06:00 is 05:00Z
        self.ev("cli", datetime(2026, 11, 25, 5, 0, 30, tzinfo=timezone.utc), cmd="fixlane triage", project=None, ok=True)
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["triage"]["status"], "ok")
        self.tz("UTC")  # on a UTC server the same run is an hour before its 06:00 slot: the slot was missed
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["triage"]["status"], "late")

    def test_a_weekday_job_is_not_late_on_saturday(self):
        sat = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)
        self.ev("cli", datetime(2026, 11, 27, 14, 0, 20, tzinfo=timezone.utc), cmd="release plan", project=None, ok=True)
        self.ev("cli", datetime(2026, 11, 27, 8, 30, 20, tzinfo=timezone.utc), cmd="merges ask", project=None, ok=True)
        by = {a["id"]: a for a in org.org_data(sat, [])["agents"]}
        self.assertEqual((by["release"]["status"], by["merges"]["status"]), ("ok", "ok"))

    def test_a_failing_agent_comes_from_its_last_run(self):
        # the supervisor's heartbeat: dead when it never ran
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["supervisor"]["status"], "failing")
        # its last delivery failed
        self.ev("relay.delivered", NOW - timedelta(minutes=40), item="a17", thread="t1")
        self.ev("relay.failed", NOW - timedelta(minutes=5), item="a17", thread="t1", error="webhook 404")
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["relay"]["status"], "failing")
        self.assertIn("webhook 404", by["relay"]["problem"])
        # a state file's last run errored
        store.write("digest.json", {"enabled": True, "history": [
            {"at": iso(NOW - timedelta(hours=2)), "result": "x"},
            {"at": iso(NOW - timedelta(hours=1)), "error": "HTTP 402 from the LLM proxy"}]})
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        d = org.org_data(NOW, [])
        by = {a["id"]: a for a in d["agents"]}
        self.assertEqual(by["digest"]["status"], "failing")
        self.assertIn("HTTP 402", by["digest"]["problem"])
        # the failed run is also a dot on its lane
        self.assertIn(("digest", "fail", iso(NOW - timedelta(hours=1))), {(x["agent"], x["kind"], x["at"]) for x in d["actions"]})
        # the sweep's per-source errors read as text, not a dict
        store.write("sweep.json", {"history": [{"at": iso(NOW - timedelta(hours=1)), "error": {"tracker": "HTTP 500"}}]})
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["sweep"]["problem"], "last run errored: tracker: HTTP 500")

    def test_an_unreadable_events_file_warns_and_sets_the_error_state(self):
        os.mkdir(store.path("events.jsonl"))  # a directory where the log should be: unreadable
        warnings = []
        d = org.org_data(NOW, warnings)
        self.assertIsNotNone(d["error"])
        self.assertEqual(d["actions"], [])
        self.assertTrue(any("events" in w for w in warnings))
        self.assertGreater(len(d["agents"]), 10)  # the registry still shows: roles only

    def test_a_job_heartbeat_shows_a_quiet_job_late(self):
        # relay runs quietly when there is nothing to deliver; its log mtime is the fact.
        open(store.path("relay.log"), "w").close()
        os.utime(store.path("relay.log"), (NOW.timestamp() - 3600, NOW.timestamp() - 3600))
        by = {a["id"]: a for a in org.org_data(NOW, [])["agents"]}
        self.assertEqual(by["relay"]["status"], "late")
        self.assertIn("log not written", by["relay"]["problem"])

    def test_org_extra_adds_an_agent(self):
        store.write("config.json", {"org": {"extra": [
            {"id": "shop", "name": "Shop manager", "ini": "SM", "reports": "pm",
             "job": "Daily store check.", "when": "Daily 07:00 Paris",
             "reads": ["Orders"], "writes": ["Morning report"], "cli": "shop check"}]}})
        d = org.org_data(NOW, [])
        shop = next(a for a in d["agents"] if a["id"] == "shop")
        self.assertEqual(shop["name"], "Shop manager")
        self.assertEqual(shop["reports"], "pm")
        self.assertEqual(shop["status"], "ok")
        # a broken entry warns and is skipped, never raises
        store.write("config.json", {"org": {"extra": [{"id": "shop", "reports": "ghost"}, {"name": "no id"}]}})
        warnings = []
        d = org.org_data(NOW, warnings)
        self.assertNotIn("shop", {a["id"] for a in d["agents"]})
        self.assertTrue(any("org.extra" in w for w in warnings))
        # reports that is not an agent id, no reports at all, or too deep to draw: warned, never a crash
        store.write("config.json", {"org": {"extra": [
            {"id": "a1", "name": "List", "reports": ["pm"]}, {"id": "a2", "name": "Top"},
            {"id": "a3", "name": "Deep", "reports": "dispatcher"}, {"id": "a4", "name": "Deeper", "reports": "a3"}]}})
        warnings = []
        d = org.org_data(NOW, warnings)
        self.assertEqual({"a1", "a2", "a4"} & {a["id"] for a in d["agents"]}, set())
        self.assertIn("a3", {a["id"] for a in d["agents"]})  # under the dispatcher: level 3, the deepest drawn
        self.assertEqual(sum("org.extra" in w for w in warnings), 3)

    def test_session_roles_in_registry_and_depth(self):
        d = org.org_data(NOW, [])
        by = {a["id"]: a for a in d["agents"]}
        self.assertNotIn("builders", by)
        for rid in ("prototyper", "builder", "reviewer", "simplifier", "triage-session"):
            self.assertIn(rid, by)
            role = by[rid]
            self.assertEqual(role["reports"], "dispatcher")
            self.assertTrue(role["multi"])
            self.assertTrue(role.get("skills"), rid)
            self.assertEqual(role["sessions"], {"live": 0, "last24h": 0})
            self.assertIsNone(role["failRate"])
        self.assertIn("triage", by)     # scheduled Fix lane: triage stays
        self.assertIn("projects", by)   # Project agents stays

    def test_session_role_attribution(self):
        cases = [
            # real title shapes
            ({"task": "Adversarial review PR 42"}, "reviewer"),
            ({"task": "PRD verify PR 42"}, "reviewer"),
            ({"task": "Privacy lens PR 42"}, "reviewer"),
            ({"task": "Coupling check for acme#7"}, "reviewer"),
            ({"task": "Spec compliance check of PR 9"}, "reviewer"),
            ({"task": "prd-verify PR 3"}, "reviewer"),
            ({"task": "Adversarial review of fix PR 12"}, "reviewer"),
            ({"task": "Review of fix PR 12"}, "reviewer"),
            ({"task": "pr-reviewer hygiene pass"}, "reviewer"),
            ({"task": "PR reviews for #12"}, "reviewer"),
            ({"task": "Verification of PR 12"}, "reviewer"),
            ({"task": "Simplify pass on PR 42"}, "simplifier"),
            ({"task": "Prototype checkout trust score"}, "prototyper"),
            ({"task": "acme/feat/cards-proto"}, "prototyper"),
            ({"task": "Triage intake #19"}, "triage-session"),
            ({"task": "Factory triage of issue 12"}, "triage-session"),
            ({"task": "PR review of fix PR 12"}, "reviewer"),
            ({"task": "Security audit of fix PR 12"}, "reviewer"),
            ({"task": "Review fixes r2"}, "builder"),
            ({"task": "Simplify: refactor fill() in pm.py"}, "simplifier"),
            ({"task": "Simplify: fix PR comments"}, "simplifier"),
            ({"task": "Triage: fix intake #19"}, "triage-session"),
            ({"task": "Proto: fix checkout"}, "prototyper"),
            ({"task": "Review: build & test PR 42"}, "reviewer"),
            ({"task": "Triage: build failure on main"}, "triage-session"),
            ({"task": "Next unit on review-hub"}, "builder"),
            ({"task": "Get proto-app back on track"}, "builder"),
            ({"task": "Build prototype acme-checkout"}, "builder"),
            ({"task": "Implement email verification"}, "builder"),
            ({"task": "Add audit log viewer"}, "builder"),
            ({"task": "Address PR 28 review comments"}, "builder"),
            ({"task": "PR 28 review-fixes"}, "builder"),
            ({"task": "PR 1576: review round 1 fixes"}, "builder"),
            ({"task": "V2 PR 49 review round 1 fixes"}, "builder"),
            ({"task": "Prototype for support ask 42"}, "prototyper"),
            ({"task": "Fix PR review comments"}, "builder"),
            ({"task": "Review of fix #12"}, "reviewer"),
            ({"task": "Adversarial review of PR 12 fixes"}, "reviewer"),
            ({"task": "C3: build triage module"}, "builder"),
            ({"task": "Added triage support"}, "builder"),
            ({"task": "Add-on triage"}, "triage-session"),
            ({"task": "PR verifier pass"}, "reviewer"),
            ({"task": "release_verify"}, "builder"),
            ({"task": "   ", "title": "Review PR 12"}, "reviewer"),
            ({"task": "acme/chore/intake-triage-0101"}, "triage-session"),
            # false positives that stay builder
            ({"task": "acme/feat/live-swipe review fixes r2"}, "builder"),
            ({"task": "acme/feat/suggest-triage-digest"}, "builder"),     # branch named after the work
            ({"task": "acme/feat/review-record"}, "builder"),
            ({"task": "Profile panel preview"}, "builder"),               # 'preview' is not review
            ({"task": "Protocol parser cleanup"}, "builder"),             # 'protocol' is not proto
            ({"task": "release-verify"}, "builder"),
            ({"task": "deploy-verify"}, "builder"),
            ({"task": "Build C3 triage module"}, "builder"),
            ({"task": "Next unit on acme", "branch": "acme/feat/effort-reviewer-dispatch"}, "builder"),
            # a title that names no role falls back to the branch
            ({"task": "Next unit on acme", "branch": "acme/feat/live-swipe-proto"}, "prototyper"),
            ({"task": "Build unit E1b", "branch": "acme/feat/e1b"}, "builder"),
            ({"who": "Reviewer"}, "builder"),                             # who is not read
            ({}, "builder"),
            (None, "builder"),
        ]
        for sess, want in cases:
            with self.subTest(sess=sess):
                self.assertEqual(org.session_role(sess), want)

    def test_sessions_and_fail_rate(self):
        sessions = [
            # prototyper: 1 live, 0 finished -> failRate None
            {"hc": "1P01", "thread": "t-p1", "task": "acme/proto/cards", "state": "running",
             "since": iso(NOW - timedelta(minutes=20))},
            # builder: 1 live (old start, still live), 1 done, 1 failed (unattributed fallback), 1 old done (>24h)
            {"hc": "2B01", "thread": "t-b1", "task": "acme/feat/search", "state": "waiting",
             "since": iso(NOW - timedelta(hours=30))},
            {"hc": "2B02", "thread": "t-b2", "task": "Unattributed task", "state": "done",
             "since": iso(NOW - timedelta(hours=2))},
            {"hc": "2B03", "thread": "t-b3", "task": "Some other work", "state": "failed",
             "since": iso(NOW - timedelta(hours=3))},
            {"hc": "2B04", "thread": "t-b4", "task": "Old build", "state": "done",
             "since": iso(NOW - timedelta(hours=30))},
            # reviewer: 2 done, 0 failed -> failRate 0.0
            {"hc": "2R01", "thread": "t-r1", "task": "Review PR #10", "state": "done",
             "since": iso(NOW - timedelta(hours=1))},
            {"hc": "2R02", "thread": "t-r2", "task": "adversarial review #11", "state": "done",
             "since": iso(NOW - timedelta(hours=4))},
            # simplifier: 1 failed, 0 done -> failRate 1.0
            {"hc": "2S01", "thread": "t-s1", "task": "Simplify PR #10", "state": "failed",
             "since": iso(NOW - timedelta(hours=5))},
            # triage-session: unknown state does not count as live or finished
            {"hc": "2T01", "thread": "t-t1", "task": "Triage intake", "state": "unknown",
             "since": iso(NOW - timedelta(minutes=10))},
        ]
        self.ev("agent.status", NOW - timedelta(minutes=15), thread="t-r1", project="p1", hc="2R01",
                old="running", new="done")
        self.ev("agent.status", NOW - timedelta(minutes=10), thread="t-unknown", project="p1", hc="9ZZZ",
                old="running", new="done")
        d = org.org_data(NOW, [], agents=sessions)
        by = {a["id"]: a for a in d["agents"]}
        self.assertEqual(by["prototyper"]["sessions"], {"live": 1, "last24h": 1})
        self.assertIsNone(by["prototyper"]["failRate"])
        self.assertEqual(by["builder"]["sessions"], {"live": 1, "last24h": 3})
        self.assertEqual(by["builder"]["failRate"], 0.5)
        self.assertEqual(by["reviewer"]["sessions"], {"live": 0, "last24h": 2})
        self.assertEqual(by["reviewer"]["failRate"], 0.0)
        self.assertEqual(by["simplifier"]["sessions"], {"live": 0, "last24h": 1})
        self.assertEqual(by["simplifier"]["failRate"], 1.0)
        self.assertEqual(by["triage-session"]["sessions"], {"live": 0, "last24h": 0})
        self.assertIsNone(by["triage-session"]["failRate"])
        act_agents = {(x["agent"], x.get("handle")) for x in d["actions"]}
        # a finished row with no readable time is not counted as finished in the last 24 h
        bad = [{"hc": "2B09", "task": "Old build", "state": "done", "since": "garbage"}]
        self.assertEqual(org._session_stats(bad, NOW)["builder"], ({"live": 0, "last24h": 0}, None))
        # T3 unreadable: agents_down hides counts even when rows have real states
        unread = [{"hc": "2B01", "task": "acme/feat/x", "state": "unknown", "since": iso(NOW)},
                  {"hc": "2B02", "task": "acme/feat/y", "state": "running", "since": iso(NOW)}]
        d2 = org.org_data(NOW, [], agents=unread, agents_down={"error": "T3 unreadable"})
        b2 = {a["id"]: a for a in d2["agents"]}
        self.assertIsNone(b2["builder"]["sessions"])
        self.assertIsNone(b2["builder"]["failRate"])
        self.assertIn(("reviewer", "2R01"), act_agents)
        self.assertIn(("builder", "9ZZZ"), act_agents)


class SessionStatsTest(unittest.TestCase):
    def test_all_unknown_rows_claim_no_counts_without_agents_down(self):
        rows = [{"hc": "2B01", "task": "acme/feat/x", "state": "unknown", "since": "2026-11-25T11:00:00Z"}]
        self.assertEqual(org._session_stats(rows, NOW)["builder"], (None, None))


class CollectOrgTest(unittest.TestCase):
    """build.collect puts the org data in the page like supervisor_data."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        with mock.patch("sys.stdout"):
            self.cli("product", "set", "bk", "--name", "Acme", "--repo", "o/r")
            self.cli("project", "add", "b", "--product", "bk", "--kind", "build", "--name", "Build")
        store.write(store.project_rel("bk", "b"), {**store.find_project("b"), "prs": [], "phases": [
            {"name": "A", "total": 4, "start": "2026-11-20", "due": "2026-11-30", "merged": 0, "inPR": 0, "blocked": 0}]})
        usage = os.path.join(self.tmp.name, "usage-scan-cache.json")
        with open(usage, "w") as f:
            import json
            json.dump({"version": 17, "sources": {}, "coveredSince": {}, "sessions": [], "models": [], "files": {}}, f)
        os.utime(usage, (NOW.timestamp(), NOW.timestamp()))
        env = mock.patch.dict(os.environ, datasource_env(self.tmp.name, FACTORY_USAGE_CACHE=usage))
        env.start()
        self.addCleanup(env.stop)
        patches = [mock.patch.object(t3, "connect", return_value=mock.MagicMock()),
                   mock.patch.object(t3, "agents", return_value=([], {})),
                   mock.patch.object(t3, "thread_attribution_map", return_value=({}, {})),
                   mock.patch.object(t3, "unknown_statuses", return_value={}),
                   mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, NOW)),
                   mock.patch.object(sources, "prs_for", return_value={}),
                   mock.patch.object(skills, "collect", return_value=([], [], 0.001)),
                   mock.patch.object(sources, "run_lane", return_value=([], [])),
                   mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *argv):
        assert cli.main(list(argv)) == 0, argv

    def test_collect_includes_org_and_renders_the_page(self):
        store.append_line("events.jsonl", {"seq": 1, "at": iso(NOW - timedelta(minutes=5)),
                                           "type": "cli", "cmd": "merges ask", "ok": True})
        d = build.collect(NOW)
        self.assertIn("org", d)
        self.assertEqual(set(d["org"]), {"agents", "actions", "error"})
        self.assertEqual(d["org"]["actions"][0]["agent"], "merges")
        page = build.render(d)
        with open(page, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("Org chart", content)

    def test_t3_down_with_extra_agent_hides_measured_counts(self):
        store.write("agents-extra.json", {
            "1EXT": {"product": "bk", "project": "b", "state": "running",
                     "since": iso(NOW - timedelta(minutes=10)),
                     "updatedAt": iso(NOW - timedelta(minutes=5)),
                     "task": "acme/feat/ext"},
        })
        with mock.patch.object(t3, "connect", side_effect=sqlite3.OperationalError("disk I/O error")):
            d = build.collect(NOW)
        self.assertIsNotNone(d["agentsDown"])
        self.assertEqual(d["agents"][0]["state"], "running")
        by = {a["id"]: a for a in d["org"]["agents"]}
        for rid in org.SESSION_ROLES:
            self.assertIsNone(by[rid]["sessions"], rid)
            self.assertIsNone(by[rid]["failRate"], rid)


if __name__ == "__main__":
    unittest.main()
