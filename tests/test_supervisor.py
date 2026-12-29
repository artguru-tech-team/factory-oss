import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import build, cli, config, fixlane, jobs, pm, relay, store, supervisor, t3, levels
from factory.store import FactoryError

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
TODAY = "2026-11-10"


def vps_ctx(disk, now=NOW):
    return {"now": now, "release": {}, "disk_pct": disk, "mem_pct": None}


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None), err.getvalue()


class Base(unittest.TestCase):
    SIG = f"app:develop-fix-not-dispatched:{TODAY}"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.caches = os.path.join(self.tmp.name, "caches")  # never the host's real quota: empty fails open
        env = mock.patch.dict(os.environ, {"FACTORY_T3_CACHE_DIR": self.caches})
        env.start()
        self.addCleanup(env.stop)
        # the claim, send and bookkeeping live in release.send_queue_relay (tested in test_release)
        p = mock.patch.object(supervisor.release, "send_queue_relay", return_value=True)
        self.enqueue = p.start()
        self.addCleanup(p.stop)
        self.real_ask = store.add_ask_item  # the tests that file a real inbox item re-enable it
        p = mock.patch.object(supervisor.store, "add_ask_item", return_value={"id": "d1"})
        self.ask = p.start()
        self.addCleanup(p.stop)
        # one dispatch finding that keeps recurring: a release plan with an undelivered develop-fix
        self.ctx = self.release_ctx()

    def release_ctx(self, verdict=None, queue_log=None, agents=None):
        rel = {"products": {"app": {"mode": "live", "thread": "t-app", "project": "proj"}},
               "verdicts": {TODAY: {"app": verdict or {"verdict": "wait", "reasons": ["red PR"]}}},
               "queue_log": queue_log or [], "paused": {}}
        q = {"agents": agents if agents is not None else [{"job": "develop-fix"}], "merge": [], "pending_actions": [], "asks": []}
        return {"now": NOW, "release": rel, "queue_today": {"app": q}}

    def at(self, minutes):
        return NOW + timedelta(minutes=minutes)

    def run_at(self, minutes=0, live=True, ctx=None):
        ctx = dict(ctx or self.ctx)
        ctx["now"] = self.at(minutes)
        return supervisor.run(live=live, now=ctx["now"], ctx=ctx)


class ChecksTest(Base):
    def test_develop_fix_planned_but_relay_never_fired(self):
        (f,) = supervisor.check_release(self.ctx)
        self.assertEqual(f["signature"], self.SIG)
        self.assertEqual(f["action"]["kind"], "dispatch")
        self.assertEqual(f["action"]["thread"], "t-app")
        self.assertEqual(f["action"]["product"], "app")
        self.assertEqual(f["queue"]["agents"], [{"job": "develop-fix"}])

    def test_develop_fix_quiet_when_fact_matches_plan(self):
        sent = self.release_ctx(verdict={"reasons": [], "queue_relayed": TODAY})
        self.assertEqual(supervisor.check_release(sent), [])
        # once queue_log has today's develop-fix, queue.today stops listing the job
        self.assertEqual(supervisor.check_release(self.release_ctx(agents=[])), [])

    def test_develop_fix_ignored_when_relay_is_off(self):
        ctx = self.release_ctx()
        ctx["release"]["paused"] = {"app": "x"}
        self.assertEqual(supervisor.check_release(ctx), [])
        ctx = self.release_ctx()
        ctx["release"]["products"]["app"]["mode"] = "shadow"
        self.assertEqual(supervisor.check_release(ctx), [])

    def test_plan_read_failed_compare_truncated(self):
        ctx = self.release_ctx(verdict={"verdict": "wait", "reasons": ["could not read: compare truncated: 250 of 300 commits"]})
        f, fix = supervisor.check_release(ctx)
        self.assertEqual(f["signature"], f"app:plan-read-failed:{TODAY}")
        self.assertEqual(f["action"], {"kind": "escalate", "project": "proj"})
        self.assertIn("compare truncated", f["evidence"])
        # the failed read is why the queue relay never fired: the develop-fix still gets dispatched
        self.assertEqual(fix["signature"], self.SIG)
        self.assertEqual(fix["action"]["kind"], "dispatch")

    def test_plan_not_run_yet_is_not_a_finding(self):
        ctx = self.release_ctx()
        ctx["release"]["verdicts"] = {}
        self.assertEqual(supervisor.check_release(ctx), [])

    def project(self, due, merged, total=4):
        return {"id": "feat", "kind": "build", "createdAt": "2026-10-01T00:00:00Z",
                "phases": [{"name": "p1", "due": due, "merged": merged, "total": total}]}

    def health(self, p, reported, last="2026-11-10T09:00:00Z"):
        return supervisor.check_health({"now": NOW, "projects": [(p, [{"at": last, "health": reported}])]})

    def test_health_overdue_phase_goes_to_the_drift_agent(self):
        (f,) = self.health(self.project("2026-11-01", 1), "onTrack")
        self.assertEqual((f["signature"], f["severity"], f["action"]), ("feat:health-mismatch", "crit",
                                                                      {"kind": "agent", "agent": "drift", "project": "feat"}))
        self.assertIn("1 of 4 units", f["evidence"])

    def test_health_stale_update_is_recorded_only(self):
        (f,) = self.health(self.project("2026-12-01", 1), "onTrack", last="2026-11-05T09:00:00Z")
        self.assertEqual((f["severity"], f["action"]), ("warn", {"kind": "record", "project": "feat"}))
        self.assertIn("computed atRisk", f["evidence"])

    def test_health_matching_or_done_or_unreported_is_quiet(self):
        self.assertEqual(self.health(self.project("2026-12-01", 1), "onTrack"), [])
        self.assertEqual(self.health(self.project("2026-11-01", 1), "offTrack"), [])
        self.assertEqual(self.health(self.project("2026-11-01", 4), "offTrack"), [])
        self.assertEqual(supervisor.check_health({"now": NOW, "projects": [(self.project("2026-11-01", 1), [])]}), [])

    def test_coverage_flags_uncovered_and_off_and_skips_closed_removed_and_enabled(self):
        p_open = {"id": "a", "kind": "build", "phases": [{"name": "p1", "total": 2, "merged": 1}]}
        p_off = {"id": "b", "kind": "build", "phases": [{"name": "p1", "total": 2, "merged": 1}]}
        p_off_hist = {"id": "c", "kind": "build", "phases": [{"name": "p1", "total": 2, "merged": 1}]}
        p_closed = {"id": "d", "kind": "build", "closedAt": "2026-11-01T00:00:00Z", "phases": []}
        p_removed = {"id": "e", "kind": "build", "phases": []}
        p_on = {"id": "f", "kind": "build", "phases": [{"name": "p1", "total": 2, "merged": 1}]}
        ctx = {
            "now": NOW,
            "projects": [(p, []) for p in (p_open, p_off, p_off_hist, p_closed, p_removed, p_on)],
            "autopilot": {
                "b": {"thread": "t-b", "enabled": False, "history": []},
                "c": {"thread": "t-c", "enabled": False, "history": [{"at": "2026-11-08T10:00:00Z", "result": "done"}]},
                "f": {"thread": "t-f", "enabled": True, "history": []},
            },
            "autopilot_removed": ["e"],
        }
        got = {f["signature"]: f for f in supervisor.check_coverage(ctx)}
        self.assertEqual(set(got), {"a:no-autopilot", "b:no-autopilot", "c:no-autopilot"})
        self.assertEqual((got["a:no-autopilot"]["severity"], got["a:no-autopilot"]["title"],
                          got["a:no-autopilot"]["evidence"], got["a:no-autopilot"]["action"]),
                         ("warn", "a: no agent will move it", "no autopilot entry", {"kind": "record", "project": "a"}))
        self.assertEqual(got["b:no-autopilot"]["evidence"], "autopilot off")
        self.assertEqual(got["c:no-autopilot"]["evidence"], "autopilot off since 2026-11-08T10:00:00Z")
        self.assertIn(("coverage", supervisor.check_coverage), supervisor.CHECKS)

        # load_ctx reads autopilot projects + removed, and falls back to {} on corrupt autopilot.json
        store.save_autopilot({"paused": False, "pausedAt": None, "daily_cap": 12,
                              "projects": {"a": {"thread": "t1", "goal": "g", "every_hours": 3, "enabled": True, "max_per_day": 4, "history": []}},
                              "removed": ["e"]})
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)):
            loaded = supervisor.load_ctx(NOW)
        self.assertIn("a", loaded["autopilot"])
        self.assertEqual(loaded["autopilot_removed"], ["e"])
        # a parked project is out of the supervisor's facts: no drift agent, no coverage flag
        ph = [{"name": "A", "total": 2, "merged": 1, "inPR": 0, "blocked": 0, "start": "2026-10-01", "due": "2026-10-02"}]
        for pid, extra in (("live", {}), ("pk", {"parked": {"reason": "budget", "at": "2026-11-01T00:00:00Z"}})):
            store.save_project({"id": pid, "product": "bk", "kind": "build", "name": pid, "phases": ph, **extra})
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)):
            ids = [p["id"] for p, _ in supervisor.load_ctx(NOW)["projects"]]
        self.assertIn("live", ids)
        self.assertNotIn("pk", ids)
        store.write_text("autopilot.json", "{corrupt")
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)):
            loaded_bad = supervisor.load_ctx(NOW)
        self.assertIsNone(loaded_bad["autopilot"])
        self.assertEqual(loaded_bad["autopilot_removed"], [])
        # an unreadable autopilot.json is one finding, not one per project
        bad = supervisor.check_coverage(dict(ctx, autopilot=None))
        self.assertEqual([f["signature"] for f in bad], ["coverage:autopilot-unreadable"])

    def test_load_ctx_reads_base_ci_live_only_for_stale_red_snapshots(self):
        iso = lambda h: (NOW - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rel = {}
        rel["products"] = {n: {"mode": "live", "repo": f"acme/{n}"} for n in ("old", "fresh", "green", "boom", "undated", "err", "none")}
        rel["products"]["off"] = {"mode": "off", "repo": "acme/off"}
        red = {"state": "red", "branch": "develop"}
        rel["queue"] = {"at": iso(0), "products": {
            "old": {"at": iso(7), "base_ci": red}, "fresh": {"at": iso(1), "base_ci": red},
            "green": {"at": iso(30), "base_ci": {"state": "green"}}, "boom": {"at": iso(30), "base_ci": red},
            "undated": {"base_ci": red}, "off": {"at": iso(30), "base_ci": red},
            "err": {"at": iso(30), "base_ci": red, "error": "gh 502"}, "none": {"at": iso(30)}}}
        def live(repo, branch):
            if repo == "acme/boom":
                raise RuntimeError("gh 502")
            return {"state": "green", "repo": repo, "branch": branch}
        with mock.patch.object(supervisor.shutil, "disk_usage", return_value=mock.Mock(used=1, total=10)), \
                mock.patch.object(supervisor.release, "release", return_value=rel), \
                mock.patch.object(supervisor.queue, "today", return_value={}), \
                mock.patch.object(supervisor.queue, "base_ci", side_effect=live) as read:
            got = supervisor.load_ctx(NOW)["base_ci_live"]
        self.assertEqual(sorted(got), ["boom", "old", "undated"])
        self.assertEqual(got["old"], {"state": "green", "repo": "acme/old", "branch": "develop", "read_at": store.iso(NOW)})
        self.assertEqual(got["boom"], {"state": "unknown", "reason": "gh 502"})
        self.assertEqual(read.call_count, 3)

    def test_live_base_ci_falls_back_to_the_last_good_read_never_to_an_older_snapshot(self):
        iso = lambda h: (NOW - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cfg, ps = {"mode": "live", "repo": "acme/app"}, {"at": iso(30), "base_ci": {"state": "red"}}
        # run() stores each good read: a later run with a failed read uses it
        rel = {"products": {"app": cfg}, "queue": {"products": {"app": ps}}, "queue_log": []}
        green = {"state": "green", "branch": "develop", "read_at": iso(3)}
        supervisor.run(live=False, now=NOW, only="develop_ci", ctx={"now": NOW, "release": rel, "base_ci_live": {"app": green}})
        self.assertEqual(supervisor.state()["base_ci_live"], {"app": green})
        with mock.patch.object(supervisor.queue, "base_ci", side_effect=RuntimeError("gh 502")):
            self.assertEqual(supervisor._live_base_ci("app", cfg, ps, NOW), green)
            # a stored read older than the snapshot is not used: the snapshot is newer
            self.assertEqual(supervisor._live_base_ci("app", cfg, {**ps, "at": iso(1)}, NOW),
                             {"state": "unknown", "reason": "gh 502"})
            # nor one past the staleness window: a long outage must not keep an old green
            self.assertEqual(supervisor._live_base_ci("app", cfg, ps, NOW + timedelta(hours=15))["state"], "unknown")
        with mock.patch.object(supervisor.queue, "base_ci", return_value={"state": "unknown", "reason": "no finished push checks"}):
            got = supervisor._live_base_ci("app", cfg, ps, NOW)
        self.assertEqual(got, green)
        # so a green develop with a stale red snapshot stays closed through a failed read
        self.assertEqual(supervisor.check_develop_ci({"now": NOW, "release": rel, "base_ci_live": {"app": got}}), [])
        # a failed read is never stored
        supervisor.run(live=False, now=NOW, only="develop_ci",
                       ctx={"now": NOW, "release": rel, "base_ci_live": {"app": {"state": "unknown"}}})
        self.assertEqual(supervisor.state()["base_ci_live"], {"app": green})
        # a hand-broken base_ci_live is replaced, not a crash in every run
        st = supervisor.state(); st["base_ci_live"] = ["x"]; store.write(supervisor.REL, st)
        supervisor.run(live=False, now=NOW, only="develop_ci", ctx={"now": NOW, "release": rel, "base_ci_live": {"app": green}})
        self.assertEqual(supervisor.state()["base_ci_live"], {"app": green})

    def test_coverage_flags_an_enabled_entry_whose_session_cannot_be_nudged(self):
        ph = [{"name": "p1", "total": 2, "merged": 1}]
        ctx = {"now": NOW, "projects": [({"id": i, "kind": "build", "phases": ph}, []) for i in ("g", "f", "w")],
               "autopilot": {
                   "g": {"thread": "t-g", "enabled": True, "history": [{"at": "x", "result": "skipped thread gone"}]},
                   "f": {"thread": "t-f", "enabled": True, "history": [{"at": "x", "result": "skipped failed: check the session"}]},
                   "w": {"thread": "t-w", "enabled": True, "history": [{"at": "x", "result": "skipped waiting on you"}]}}}
        got = {f["signature"]: f["evidence"] for f in supervisor.check_coverage(ctx)}
        self.assertEqual(got, {"g:no-autopilot": "autopilot session cannot be nudged: skipped thread gone",
                               "f:no-autopilot": "autopilot session cannot be nudged: skipped failed: check the session"})

    def test_vps_thresholds(self):
        self.assertEqual(supervisor.check_vps(vps_ctx(79)), [])
        (w,) = supervisor.check_vps(vps_ctx(85))
        self.assertEqual((w["severity"], w["action"]), ("warn", {"kind": "infra"}))
        (c,) = supervisor.check_vps(vps_ctx(91))
        self.assertEqual((c["signature"], c["severity"]), ("vps:disk", "crit"))
        self.assertEqual(supervisor.check_vps({**vps_ctx(10), "mem_pct": 95})[0]["signature"], "vps:memory")
        self.assertEqual(supervisor.check_vps({**vps_ctx(10), "mem_pct": 95, "thresholds": {"mem_warn": 99}}), [])

    def test_job_heartbeats(self):
        ctx = {"now": NOW, "jobs": {"build.log": 30, "chat.log": 30, "new.log": 30},
               "mtimes": {"build.log": NOW - timedelta(minutes=10), "chat.log": NOW - timedelta(minutes=45), "new.log": None}}
        got = {f["signature"]: f for f in supervisor.check_jobs(ctx)}
        self.assertEqual(set(got), {"job:chat.log:stale", "job:new.log:stale"})
        self.assertEqual(got["job:chat.log:stale"]["action"]["kind"], "rerun")

    def test_job_runs_findings_store_and_resolve_in_a_run(self):
        config.set_value("supervisor.project", "fac-x")
        late = {"build": {"every": 10, "grace": 10, "ended": store.iso(NOW - timedelta(minutes=40)), "exit": 1, "fails": 4}}
        ctx = {**vps_ctx(10), "job_runs": late}
        out = supervisor.run(live=True, now=NOW, ctx=ctx)
        did = {r["signature"]: r["did"] for r in out["findings"]}
        self.assertEqual(did["jobrun:build:missed"], "recorded")  # a late window is recorded only
        self.assertTrue(did["jobrun:build:failing"].startswith("inbox"), did)  # 3+ verified failures reach the owner
        self.assertIn("failed 4 times in a row", self.ask.call_args[0][2])
        recs = supervisor.state()["findings"]
        self.assertEqual((recs["jobrun:build:missed"]["status"], recs["jobrun:build:failing"]["status"]), ("open", "escalated"))
        self.assertEqual(self.run_at(0, ctx=ctx)["findings"][0]["did"], "quiet")  # one item for the episode, quiet while it stays escalated
        fresh = {**ctx, "job_runs": {"build": {"every": 10, "grace": 10, "ended": store.iso(NOW - timedelta(minutes=1)), "exit": 0, "fails": 0}}}
        out = supervisor.run(live=True, now=NOW, ctx=fresh)
        self.assertEqual(out["findings"], [])
        self.assertEqual(set(out["resolved"]), {"jobrun:build:missed", "jobrun:build:failing"})
        recs = supervisor.state()["findings"]
        self.assertEqual(recs["jobrun:build:failing"]["status"], "resolved")

    def test_job_runs_snapshot_reads_the_records(self):
        jobs.record("build", every=10, now=NOW - timedelta(minutes=2))
        jobs.finish("build", 0, now=NOW - timedelta(minutes=2))
        snap = supervisor.snapshot({**vps_ctx(10), "job_runs": jobs.load()})
        self.assertEqual([r["name"] for r in snap["runs"]], ["build"])
        self.assertEqual((snap["runs"][0]["window"], snap["runs"][0]["late"]), (20, False))


class EngineTest(Base):
    def rec(self):
        return supervisor.state()["findings"][self.SIG]

    def test_budget_third_occurrence_escalates_once_fourth_is_quiet(self):
        for m in (0, 30):
            self.assertTrue(self.run_at(m)["findings"][0]["did"].startswith("dispatched"))
        self.assertEqual((self.enqueue.call_count, self.ask.call_count), (2, 0))
        third = self.run_at(60)["findings"][0]
        self.assertTrue(third["did"].startswith("inbox"), third)
        self.assertEqual(self.ask.call_count, 1)
        self.assertIn("gave up", self.ask.call_args[0][2])
        self.assertEqual(self.rec()["status"], "escalated")
        self.assertEqual(self.run_at(90)["findings"][0]["did"], "quiet")
        self.assertEqual((self.enqueue.call_count, self.ask.call_count), (2, 1))

    def test_budget_window_slides(self):
        for minutes in (0, 30, 25 * 60):  # the third is 24 h after the first two: it acts again, no escalation
            out = supervisor.run(live=True, now=self.at(minutes), ctx=vps_ctx(85, self.at(minutes)))
            self.assertEqual(out["findings"][0]["did"], "recorded")
        self.assertEqual(self.ask.call_count, 0)

    def test_resolved_when_absent_then_reopens(self):
        self.run_at(0)
        gone = self.release_ctx(verdict={"reasons": [], "queue_relayed": TODAY})
        out = self.run_at(30, ctx=gone)
        self.assertEqual(out["resolved"], [self.SIG])
        self.assertEqual(self.rec()["status"], "resolved")
        self.run_at(60)
        self.assertEqual(self.rec()["status"], "open")
        self.assertEqual(self.rec()["first_seen"], store.iso(NOW))

    def test_false_alarm_reopens_when_evidence_changes(self):
        ctx = vps_ctx(85)
        supervisor.run(live=True, now=NOW, ctx=ctx)
        supervisor.false_alarm("vps:disk")
        later = NOW + timedelta(minutes=30)
        out = supervisor.run(live=True, now=later, ctx={**ctx, "now": later})
        self.assertEqual(out["findings"][0]["did"], "false alarm")
        later = NOW + timedelta(minutes=60)
        out = supervisor.run(live=True, now=later, ctx={**vps_ctx(95), "now": later})
        self.assertEqual((out["findings"][0]["status"], out["findings"][0]["did"]), ("open", "recorded"))

    def test_mute_expires(self):
        self.run_at(0)
        supervisor.mute(self.SIG, 1, now=NOW)
        self.assertEqual(self.run_at(30)["findings"][0]["did"], "muted")
        self.assertEqual(self.enqueue.call_count, 1)
        out = self.run_at(61)
        self.assertTrue(out["findings"][0]["did"].startswith("dispatched"))
        self.assertEqual(self.enqueue.call_count, 2)

    def test_dry_run_sends_nothing_and_keeps_the_budget(self):
        for m in (0, 30, 60, 90):
            self.assertEqual(self.run_at(m, live=False)["findings"][0]["did"], "would dispatch")
        self.assertEqual((self.enqueue.call_count, self.ask.call_count), (0, 0))
        rec = self.rec()
        self.assertEqual((rec["actions_at"], rec["attempts"], rec["status"], rec["would"]), ([], 0, "open", "would dispatch"))
        self.assertEqual(supervisor.state()["last_run"], store.iso(self.at(90)))

    def test_dry_run_escalation_creates_no_inbox_item(self):
        ctx = self.release_ctx(verdict={"reasons": ["could not read: boom"]})
        out = self.run_at(0, live=False, ctx=ctx)
        self.assertEqual(out["findings"][0]["did"], "would escalate")
        self.assertEqual(self.ask.call_count, 0)

    def test_escalate_action_files_one_item_then_stays_quiet(self):
        ctx = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        for m in (0, 30, 60):
            self.run_at(m, ctx=ctx)
        self.assertEqual(self.ask.call_count, 1)
        args = self.ask.call_args[0]
        self.assertEqual((args[0], args[1], args[9]), ("proj", "urgent", None))
        self.assertEqual((args[5], args[6]), ([["fix", "Have an agent fix it"], ["mute", "Mute it (factory supervise mute)"]], "fix"))
        self.assertTrue(supervisor.relay.acts({"from": supervisor.SENDER}, args[6]))  # the reco reaches an agent without a note
        self.assertEqual(self.ask.call_args[1]["extra"], {"signature": f"app:plan-read-failed:{TODAY}"})  # the item keeps its finding

    def test_an_escalated_escalate_finding_stays_quiet_as_today(self):
        ctx = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            self.run_at(0, ctx=ctx)  # an old-style escalation: one real item, no item id stored
        sig = f"app:plan-read-failed:{TODAY}"
        self.assertEqual(supervisor.state()["findings"][sig]["status"], "escalated")
        out = self.run_at(30, ctx=ctx)
        self.assertEqual(out["findings"][0]["did"], "quiet")
        items = store.inbox()["items"]
        self.assertEqual((len(items), self.ask.call_count), (1, 0))  # no second item, nothing resolved
        self.assertEqual(supervisor.state()["findings"][sig]["status"], "escalated")

    def test_dispatch_skips_when_the_release_run_already_claimed_it(self):
        self.enqueue.return_value = False
        out = self.run_at(0)
        self.assertEqual(out["findings"][0]["did"], "already sent by the release run")
        rec = supervisor.state()["findings"][self.SIG]
        self.assertEqual(rec["actions_at"], [])  # a no-op spends no budget

    def test_escalations_are_capped_per_run(self):
        ctx = {"now": NOW, "projects": [({"id": f"p{i}", "phases": [{"name": "x", "due": "2026-01-01", "merged": 0, "total": 1}]},
                                         [{"at": "2026-11-09T00:00:00Z", "health": "onTrack"}]) for i in range(5)]}
        out = self.run_at(0, ctx=ctx)
        dids = [r["did"] for r in out["findings"]]
        self.assertEqual(self.ask.call_count, supervisor.MAX_ESCALATIONS)
        self.assertEqual(sum(d.startswith("deferred") for d in dids), 5 - supervisor.MAX_ESCALATIONS)
        stored = [r.get("did", "") for r in supervisor.state()["findings"].values()]
        self.assertEqual(sum(d.startswith("deferred") for d in stored), 5 - supervisor.MAX_ESCALATIONS)  # the dashboard shows it
        self.run_at(30, ctx=ctx)  # the deferred ones go out next run, the sent ones stay quiet
        self.assertEqual(self.ask.call_count, 5)

    def test_flapping_escalation_files_once_per_24h(self):
        bad = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        good = self.release_ctx(agents=[])
        self.run_at(0, ctx=bad)
        self.run_at(30, ctx=good)  # resolved
        self.run_at(60, ctx=bad)  # back within 24 h: quiet
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(supervisor.state()["findings"][f"app:plan-read-failed:{TODAY}"]["status"], "open")
        # a health mismatch keeps its signature across days: after 24 h it may file again
        proj = [({"id": "p", "phases": [{"name": "x", "due": "2026-01-01", "merged": 0, "total": 1}]},
                 [{"at": "2026-11-09T00:00:00Z", "health": "onTrack"}])]
        for m in (0, 30, 60 * 25):
            self.run_at(m, ctx={"now": NOW, "projects": proj if m != 30 else []})
        self.assertEqual(self.ask.call_count, 3)

    def test_failed_escalations_do_not_use_up_the_cap(self):
        ctx = {"now": NOW, "projects": [({"id": f"p{i}", "phases": [{"name": "x", "due": "2026-01-01", "merged": 0, "total": 1}]},
                                         [{"at": "2026-11-09T00:00:00Z", "health": "onTrack"}]) for i in range(5)]}
        self.ask.side_effect = [FactoryError("no project")] * 2 + [{"id": "d1"}] * 10
        self.run_at(0, ctx=ctx)
        self.assertEqual(self.ask.call_count, 2 + supervisor.MAX_ESCALATIONS)

    def test_repeated_failures_make_status_degraded(self):
        bad = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])  # an escalate finding
        self.ask.side_effect = FactoryError("inbox down")
        for m in (0, 30, 60):
            self.run_at(m, ctx=bad)
        self.assertEqual(supervisor.heartbeat(self.at(61))[0], "degraded")
        self.ask.side_effect = None
        self.run_at(90, ctx=bad)
        self.assertEqual(supervisor.heartbeat(self.at(91))[0], "alive")

    def test_failures_are_forgotten_when_a_finding_resolves(self):
        bad = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        sig = f"app:plan-read-failed:{TODAY}"
        self.ask.side_effect = FactoryError("inbox down")
        for m in (0, 30, 60):
            self.run_at(m, ctx=bad)
        self.run_at(90, ctx=self.release_ctx(agents=[]))  # resolved
        self.assertNotIn("fails", supervisor.state()["findings"][sig])
        self.run_at(120, ctx=bad)  # back, first run fails once more: not degraded yet
        self.assertEqual(supervisor.heartbeat(self.at(121))[0], "alive")

    def test_status_is_dead_on_a_corrupt_state_file(self):
        store.write(supervisor.REL, {"findings": "nope"})
        self.assertEqual(supervisor.heartbeat(NOW), ("dead", None))

    def test_failed_send_is_retried_once_then_escalates(self):
        self.enqueue.side_effect = RuntimeError("relay down")
        self.assertTrue(self.run_at(0)["findings"][0]["did"].startswith("error"))
        self.assertEqual(len(self.rec()["actions_at"]), 1)  # a failed dispatch spends the budget
        self.assertTrue(self.run_at(30)["findings"][0]["did"].startswith("error"))
        self.assertEqual(self.ask.call_count, 0)
        self.assertEqual(self.rec()["message_state"], "failed")
        self.run_at(60)  # budget spent: one "gave up" inbox item instead of a retry every run
        self.assertEqual((self.enqueue.call_count, self.ask.call_count), (2, 1))
        rec = self.rec()
        self.assertEqual(rec["status"], "escalated")
        (args, _), = self.ask.call_args_list
        self.assertTrue(args[2].startswith("Supervisor gave up:"))
        self.assertIn("The last dispatch failed: relay down; no more will be sent.", args[4])
        self.assertEqual((rec["message"], rec["message_state"]), (f"{args[2]}\n\n{args[4]}", "sent"))

    def test_a_failed_gave_up_item_does_not_blame_the_dispatch(self):
        self.ask.side_effect = [FactoryError("inbox down"), {"id": "d1"}]
        for m in (0, 30, 60, 90):  # two good dispatches spend the budget, the gave-up item fails once, then files
            self.run_at(m)
        self.assertEqual((self.enqueue.call_count, self.ask.call_count), (2, 2))
        ctx = self.ask.call_args_list[-1][0][4]
        self.assertNotIn("inbox down", ctx)
        self.assertIn("2 actions in 24 h did not clear it", ctx)

    def test_dispatch_errors_quoted_after_failed_gave_up_and_a_mute(self):
        self.enqueue.side_effect = RuntimeError("relay down")
        self.ask.side_effect = [FactoryError("inbox down"), {"id": "d1"}]
        self.run_at(0)
        self.run_at(30)
        supervisor.mute(self.SIG, 0.5, now=self.at(31))  # reopening from a mute keeps the dispatch error
        self.run_at(60)  # still muted: quiet
        self.run_at(90)  # reopened, budget spent: the gave-up item fails (inbox down)
        self.run_at(120)  # retried: files
        self.assertEqual(self.ask.call_count, 2)
        ctx = self.ask.call_args_list[-1][0][4]
        self.assertIn("The last dispatch failed: relay down", ctx)
        self.assertNotIn("inbox down", ctx)

    def test_a_resolved_finding_forgets_its_dispatch_error(self):
        self.enqueue.side_effect = RuntimeError("relay down")
        self.run_at(0)
        self.assertEqual(self.rec()["dispatch_error"], "relay down")
        self.run_at(30, ctx=self.release_ctx(agents=[]))  # resolved: a later gave-up item must not quote it
        self.assertNotIn("dispatch_error", self.rec())

    def test_one_failed_send_then_a_good_one(self):
        self.enqueue.side_effect = [RuntimeError("relay down"), True]
        self.run_at(0)
        self.assertTrue(self.run_at(30)["findings"][0]["did"].startswith("dispatched"))
        rec = self.rec()
        self.assertEqual((len(rec["actions_at"]), rec["fails"], rec["message_state"]), (2, 0, "sent"))
        self.run_at(60)  # budget spent by one failure and one send: the item says actions did not clear it
        (args, _), = self.ask.call_args_list
        self.assertIn("2 actions in 24 h did not clear it", args[4])

    def test_a_dispatch_the_release_run_already_sent_shows_no_message(self):
        self.enqueue.return_value = False
        self.assertEqual(self.run_at(0)["findings"][0]["did"], "already sent by the release run")
        self.assertNotIn("message", self.rec())

    def test_failed_escalation_is_retried_every_run(self):
        bad = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        self.ask.side_effect = [FactoryError("inbox down"), {"id": "d1"}]
        self.run_at(0, ctx=bad)
        self.run_at(30, ctx=bad)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(supervisor.state()["findings"][f"app:plan-read-failed:{TODAY}"]["status"], "escalated")

    def test_message_is_stored_dry_and_live(self):
        self.run_at(0, live=False)
        msg = self.rec()["message"]
        self.assertIn("Release manager (factory release queue", msg)
        self.assertIn("Product: app", msg)
        self.assertEqual(self.rec()["message_state"], "would")
        self.run_at(30)
        self.assertEqual((self.rec()["message"], self.rec()["message_state"]), (msg, "sent"))  # the text the dry run showed
        self.run_at(60, ctx=self.release_ctx(agents=[]))  # resolved: the message goes with it
        self.assertNotIn("message", self.rec())
        self.assertNotIn("message_state", self.rec())

    def test_escalation_message_is_its_inbox_title_and_context(self):
        bad = self.release_ctx(verdict={"reasons": ["could not read: boom"]}, agents=[])
        self.run_at(0, ctx=bad, live=False)
        rec = supervisor.state()["findings"][f"app:plan-read-failed:{TODAY}"]
        self.assertEqual(rec["message"], f"{rec['title']}\n\n{rec['evidence']}")
        self.run_at(30, ctx=bad)
        (args, _), = self.ask.call_args_list
        self.assertEqual((args[2], args[4]), (rec["title"], rec["evidence"]))

    def test_a_message_that_cannot_be_built_does_not_stop_the_run(self):
        with mock.patch.object(supervisor.release, "queue_message", side_effect=KeyError("x")):
            out = self.run_at(0, live=False)
        self.assertEqual(out["findings"][0]["did"], "would dispatch")
        self.assertIn("could not be built", self.rec()["message"])

    def test_crashing_check_does_not_resolve_its_findings(self):
        self.run_at(0)
        with mock.patch.object(supervisor, "CHECKS", (("release", mock.Mock(side_effect=ValueError("bad"))),)):
            out = supervisor.run(live=False, now=NOW, ctx=self.ctx)
        self.assertEqual(out["resolved"], [])
        self.assertEqual(self.rec()["status"], "open")
        self.assertIn("supervisor:check-failed:release", supervisor.state()["findings"])

    def test_bad_state_file_is_refused(self):
        store.write(supervisor.REL, {"findings": []})
        with self.assertRaises(FactoryError):
            supervisor.state()


class DriftAgentTest(Base):
    """Off-track health: the drift PM agent takes the finding; the owner's inbox item only when the dispatcher
    is offline, the target is ineligible, or an agent asked 3 days ago did not clear it."""

    def setUp(self):
        super().setUp()
        p = {"id": "feat", "product": "acme", "kind": "build", "createdAt": "2026-10-01T00:00:00Z",
             "phases": [{"name": "p1", "due": "2026-11-01", "merged": 1, "total": 4}],
             "next": ["ship the checkout PR"]}
        store.save_project(p)
        store.append_line("updates/feat.jsonl", {"at": "2026-11-10T09:00:00Z", "health": "onTrack", "agent": "ab", "text": "x"})
        self.ctx = {"now": NOW, "release": {}, "projects": [(store.find_project("feat"), store.read_lines("updates/feat.jsonl"))]}
        self.sent = []

    def relay_enqueue(self, thread, text, **kw):
        self.sent.append((thread, text))
        return {"id": f"m-{len(self.sent)}"}

    def live(self):
        """The dispatcher session is online and the relay accepts its messages (patched per test: offline is the default)."""
        patches = (mock.patch("factory.assign.dispatcher", return_value="disp-thread"),
                   mock.patch("factory.relay.enqueue_message", side_effect=self.relay_enqueue))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_at(self, minutes=0, live=True, ctx=None):
        ctx = dict(ctx or self.ctx)
        ctx["now"] = self.at(minutes)
        return supervisor.run(live=live, now=ctx["now"], ctx=ctx)

    def rec(self):
        return supervisor.state()["findings"]["feat:health-mismatch"]

    def test_offtrack_with_a_live_dispatcher_sends_one_drift_agent_and_no_inbox_item(self):
        self.live()
        out = self.run_at(0)
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        self.assertEqual(self.ask.call_count, 0)
        (thread, text), = self.sent
        self.assertEqual((thread, text.split('"')[1]), ("disp-thread", "Get feat back on track"))
        self.assertIn("phase p1 was due 2026-11-01 with 1 of 4 units merged", text)
        st = store.read("pm.json", {})
        self.assertEqual(st["sent"]["drift:feat"]["by"], "pm")
        self.assertEqual([(e["kind"], e["target"], e["thread"]) for e in st["runs"][-1]["did"]],
                         [("drift", "feat", "Get feat back on track")])
        self.assertEqual(st["runs"][-1]["did"][0]["why"], f"The supervisor asked for it: {self.rec()['title']}.")
        rec = self.rec()
        self.assertEqual((rec["status"], rec["last_result"]), ("open", "agent asked: Get feat back on track"))

    def test_a_new_off_track_episode_gets_a_new_agent_not_a_stale_owner_item(self):
        self.live()
        self.run_at(0)  # episode 1: an agent is asked
        self.run_at(60, ctx={**self.ctx, "projects": []})  # the agent fixed it: the finding resolves
        self.assertEqual(self.rec()["status"], "resolved")
        out = self.run_at(30 * 24 * 60)  # 30 days later, off track again
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        self.assertEqual((len(self.sent), self.ask.call_count), (2, 0))

    def test_off_track_again_within_three_days_waits_for_the_agent_already_asked(self):
        self.live()
        self.run_at(0)  # an agent is asked
        self.run_at(6 * 60, ctx={**self.ctx, "projects": []})  # clears, for example the agent reported off track
        outs = [self.run_at(24 * 60 + 30 * i) for i in range(4)]  # back the next day, 4 runs
        self.assertEqual([o["findings"][0]["did"] for o in outs], ["quiet"] * 4)
        self.assertEqual((len(self.sent), self.ask.call_count, self.rec().get("fails")), (1, 0, None))

    def test_a_new_episode_after_a_false_alarm_gets_a_new_agent(self):
        self.live()
        self.run_at(0)
        supervisor.false_alarm("feat:health-mismatch")
        self.run_at(24 * 60, ctx={**self.ctx, "projects": []})  # clears while marked a false alarm
        store.append_line("updates/feat.jsonl", {"at": "2026-12-05T09:00:00Z", "health": "onTrack", "agent": "ab", "text": "y"})
        ctx = {**self.ctx, "projects": [(store.find_project("feat"), store.read_lines("updates/feat.jsonl"))]}
        self.run_at(30 * 24 * 60, ctx=ctx)  # off track again 30 days later, with new evidence
        self.assertEqual((len(self.sent), self.ask.call_count), (2, 0))

    def test_a_new_episode_after_a_mute_gets_a_new_agent(self):
        self.live()
        self.run_at(0)
        supervisor.mute("feat:health-mismatch", 24 * 10, now=self.at(1))
        self.run_at(24 * 60, ctx={**self.ctx, "projects": []})  # clears during the mute
        self.run_at(11 * 24 * 60)  # the mute is over and the project is off track again
        self.assertEqual((len(self.sent), self.ask.call_count), (2, 0))

    def test_a_cap_of_zero_files_the_owners_item(self):
        self.live()
        pm.set_auto(cap=0, by="owner")  # the owner turned the PM's sends off: the finding must still reach someone
        out = self.run_at(0)
        self.assertTrue(out["findings"][0]["did"].startswith("inbox"), out["findings"][0])
        self.assertEqual((self.sent, self.ask.call_count), ([], 1))

    def test_offtrack_with_an_offline_dispatcher_files_the_owners_item_as_today(self):
        out = self.run_at(0)  # no assign.dispatcher config: the dispatcher session is offline
        self.assertEqual(self.rec()["action"], {"kind": "agent", "agent": "drift", "project": "feat"})
        self.assertTrue(out["findings"][0]["did"].startswith("inbox"), out["findings"][0])
        self.assertEqual((self.sent, self.ask.call_count), ([], 1))
        args = self.ask.call_args[0]
        self.assertEqual((args[0], args[1], args[9]), ("feat", "urgent", None))
        self.assertEqual([args[2], args[4]], self.rec()["message"].split("\n\n"))
        self.assertEqual(self.rec()["status"], "escalated")

    def test_a_second_run_within_three_days_sends_and_files_nothing(self):
        self.live()
        self.run_at(0)
        out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "quiet")
        self.assertEqual((len(self.sent), self.ask.call_count), (1, 0))

    def test_still_offtrack_three_days_after_the_send_files_the_item_saying_an_agent_was_asked(self):
        self.live()
        self.run_at(0)
        out = self.run_at(3 * 24 * 60 + 60)
        self.assertTrue(out["findings"][0]["did"].startswith("inbox"), out["findings"][0])
        self.assertEqual(len(self.sent), 1)  # no second agent: the owner's item says the first one did not clear it
        self.assertEqual(self.ask.call_count, 1)
        args = self.ask.call_args[0]
        self.assertEqual(args[2], self.rec()["title"])
        self.assertIn("An agent was asked on 2026-11-10 and the project is still off track.", args[4])
        self.assertIn("computed offTrack (phase p1 was due 2026-11-01 with 1 of 4 units merged)", args[4])
        self.assertEqual(self.rec()["status"], "escalated")

    def test_a_reached_cap_defers_to_the_next_run_and_files_no_inbox_item(self):
        self.live()
        full = pm.CapReached("the limit of 3 agents per day is reached")
        with mock.patch.object(supervisor.pm, "send_as_pm", side_effect=full):  # today's PM sends are used up
            out = self.run_at(0)
        self.assertEqual(out["findings"][0]["did"], "deferred: the limit of 3 agents per day is reached")
        self.assertEqual((self.sent, self.ask.call_count), ([], 0))
        rec = self.rec()
        self.assertEqual((rec["status"], rec["actions_at"], rec["attempts"]), ("open", [], 0))
        out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        self.assertEqual(self.ask.call_count, 0)

    def test_an_older_open_escalation_item_resolves_when_the_agent_is_asked(self):
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            self.run_at(0)  # the dispatcher is offline: the owner's item, as today
        iid = self.rec()["escalated_item"]
        self.assertEqual([x["id"] for x in store.inbox()["items"]], [iid])
        self.run_at(30, ctx={"now": self.at(30), "release": {}, "projects": []})  # the finding clears
        self.live()
        out = self.run_at(60)
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        box = store.inbox()
        self.assertEqual(box["items"], [])
        self.assertEqual([(x["id"], x["resolvedAt"]) for x in box["resolved"]], [(iid, store.iso(self.at(60)))])
        self.assertNotIn("escalated_item", self.rec())

    def old_escalation(self):
        """An agent finding the pre-hand-over code escalated: status escalated, the owner's item open, no item id."""
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            self.run_at(0)  # the dispatcher is offline: the owner's item, as the old code filed it
        st = supervisor.state()
        st["findings"]["feat:health-mismatch"].pop("escalated_item")  # the old code stored no item id
        store.write(supervisor.REL, st)
        (item,) = [x for x in store.inbox()["items"] if x["from"] == supervisor.SENDER]
        return item

    def test_an_escalation_from_before_the_handover_goes_to_the_agent_and_closes_the_owners_item(self):
        item = self.old_escalation()
        self.assertEqual(item["title"], "feat: reported onTrack, facts say offTrack")
        self.live()
        out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        (thread, text), = self.sent  # exactly one drift message
        self.assertEqual((thread, text.split('"')[1]), ("disp-thread", "Get feat back on track"))
        self.assertEqual(self.ask.call_count, 0)  # no second owner item
        box = store.inbox()
        self.assertEqual(box["items"], [])
        self.assertEqual([(x["id"], x["resolvedAt"]) for x in box["resolved"]], [(item["id"], store.iso(self.at(30)))])
        rec = self.rec()
        self.assertEqual((rec["status"], rec["actions_at"]), ("open", [store.iso(self.at(0)), store.iso(self.at(30))]))
        self.assertNotIn("escalated_item", rec)

    def test_a_handover_with_the_dispatcher_offline_sends_nothing_and_is_tried_again_later(self):
        self.old_escalation()
        out = self.run_at(30)  # the dispatcher is still offline
        self.assertEqual(out["findings"][0]["did"], "quiet")
        self.assertEqual((self.sent, self.ask.call_count), ([], 0))
        self.assertEqual(len(store.inbox()["items"]), 1)  # the old item stays, no second one
        self.assertEqual(self.rec()["status"], "escalated")
        self.live()
        out = self.run_at(60)  # a later run hands it over once the dispatcher is back
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual(self.rec()["status"], "open")

    def test_a_handover_waits_when_an_agent_was_asked_less_than_three_days_ago(self):
        self.old_escalation()
        st = pm.state()
        st["sent"]["drift:feat"] = {"at": store.iso(self.at(10)), "msgId": "m-1", "by": "pm"}  # the PM asked after the item was filed
        store.write(pm.PM_REL, st)
        self.live()
        out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "quiet")
        self.assertEqual((self.sent, self.ask.call_count), ([], 0))
        self.assertEqual(len(store.inbox()["items"]), 1)
        self.assertEqual(self.rec()["status"], "escalated")

    def test_a_handover_blocked_by_the_cap_stays_escalated_and_sends_after_the_reset(self):
        self.old_escalation()
        self.live()
        full = pm.CapReached("the limit of 3 agents per day is reached")
        with mock.patch.object(supervisor.pm, "send_as_pm", side_effect=full):  # today's PM sends are used up
            out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "deferred: the limit of 3 agents per day is reached")
        self.assertEqual((self.sent, self.ask.call_count), ([], 0))
        rec = self.rec()
        self.assertEqual((rec["status"], rec["actions_at"], rec["attempts"]), ("escalated", [store.iso(self.at(0))], 1))
        self.assertEqual(len(store.inbox()["items"]), 1)  # never an owner item for a blocked hand-over
        out = self.run_at(60)  # the cap reset: the hand-over goes out
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        (thread, text), = self.sent
        self.assertEqual(self.rec()["status"], "open")
        self.assertEqual(store.inbox()["items"], [])  # the owner's item closed itself

    def test_the_fallback_resolves_only_the_item_with_this_sender_project_and_title(self):
        item = self.old_escalation()
        other_title = self.real_ask("feat", "urgent", "feat: something else", "Supervisor", "x",
                                    [["seen", "Seen"]], "seen", "why", supervisor.SENDER, None)
        other_project = self.real_ask("other", "urgent", item["title"], "Supervisor", "x",
                                      [["seen", "Seen"]], "seen", "why", supervisor.SENDER, None)
        other_sender = self.real_ask("feat", "urgent", item["title"], "Supervisor", "x",
                                     [["seen", "Seen"]], "seen", "why", "someone-else", None)
        self.live()
        out = self.run_at(30)
        self.assertEqual(out["findings"][0]["did"], "agent asked: Get feat back on track")
        self.assertEqual([x["id"] for x in store.inbox()["items"]],
                         [other_title["id"], other_project["id"], other_sender["id"]])
        self.assertEqual([x["id"] for x in store.inbox()["resolved"]], [item["id"]])

    def test_the_fallback_matches_the_item_when_the_reported_status_changed_since(self):
        item = self.old_escalation()
        box = store.inbox()
        box["items"][0]["title"] = "feat: reported atRisk, facts say offTrack"  # filed when the project said atRisk
        store.write("inbox.json", box)
        self.live()
        self.run_at(30)
        self.assertEqual(store.inbox()["items"], [])
        self.assertEqual([x["id"] for x in store.inbox()["resolved"]], [item["id"]])

    def test_the_owner_can_undo_the_agent_the_supervisor_asked_for(self):
        self.live()
        self.run_at(0)
        r = pm.undo("drift", "feat", now=self.at(1))
        self.assertEqual(r["thread"], "Get feat back on track")
        self.assertEqual(store.read("pm.json", {})["runs"][-1]["did"][0]["undone"], store.iso(self.at(1)))
        self.assertIn("Stop the T3 thread", self.sent[-1][1])

    def test_dry_run_sends_and_asks_nothing(self):
        self.live()
        out = self.run_at(0, live=False)
        self.assertEqual(out["findings"][0]["did"], "would agent")
        self.assertEqual((self.sent, self.ask.call_count), ([], 0))
        self.assertIsNone(store.read("pm.json", None))
        rec = self.rec()
        self.assertEqual((rec["status"], rec.get("would"), rec["actions_at"]), ("open", "would agent", []))



class HeartbeatAndCliTest(Base):
    def test_heartbeat_alive_late_dead(self):
        self.assertEqual(supervisor.heartbeat(NOW)[0], "dead")
        self.run_at(0, live=False)
        for minutes, want in ((29, "alive"), (34, "alive"), (35, "late"), (59, "late"), (60, "dead")):
            self.assertEqual(supervisor.heartbeat(NOW + timedelta(minutes=minutes))[0], want)

    def test_live_config_values(self):
        self.assertFalse(supervisor.is_live())
        for v in ("true", True):
            with mock.patch.object(supervisor.config, "get", return_value=v):
                self.assertTrue(supervisor.is_live())

    def test_cli_status_list_mute_false_alarm(self):
        code, obj, _ = cli_run("supervise", "status")
        self.assertEqual((code, obj["state"]), (3, "dead"))
        with mock.patch.object(supervisor, "load_ctx", return_value=self.ctx):
            code, rep, err = cli_run("supervise", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual((rep["live"], rep["findings"][0]["did"]), (False, "would dispatch"))
        self.assertEqual(cli_run("supervise", "status")[1]["state"], "alive")
        self.assertEqual(cli_run("supervise", "list")[1][0]["signature"], self.SIG)
        self.assertEqual(cli_run("supervise", "mute", self.SIG, "--hours", "2")[1]["status"], "muted")
        self.assertEqual(cli_run("supervise", "false-alarm", self.SIG)[0], 0)
        self.assertEqual(cli_run("supervise", "mute", "nope")[0], 1)
        self.assertEqual(cli_run("supervise", "--dry-run", "--live")[0], 1)
        self.assertEqual(self.enqueue.call_count, 0)

    def test_config_live_makes_a_bare_run_live_and_dry_run_overrides(self):
        store.write("config.json", {"supervisor": {"live": True}})
        with mock.patch.object(supervisor, "load_ctx", return_value=self.ctx), mock.patch.object(cli.relay, "send_queued"):
            self.assertTrue(cli_run("supervise")[1]["live"])
            self.assertFalse(cli_run("supervise", "--dry-run")[1]["live"])
        self.assertEqual(self.enqueue.call_count, 1)


class SnapshotTest(Base):
    def snap_ctx(self):
        proj = {"id": "web", "phases": []}
        ups = [{"at": "2026-11-09T10:00:00Z", "health": "onTrack"}]
        stale = {"id": "old", "phases": []}
        return {**self.ctx, "jobs": {"chatscan": 15, "digest": 60}, "projects": [(proj, ups), (stale, [{"at": "2026-11-01T10:00:00Z", "health": "onTrack"}]), ({"id": "none", "phases": []}, [])],
                "mtimes": {"chatscan": NOW - timedelta(minutes=5), "digest": None},
                "disk_pct": 41.2345, "mem_pct": None, "thresholds": {"disk_warn": 75}}

    def test_run_stores_what_it_saw(self):
        self.run_at(0, live=False, ctx=self.snap_ctx())
        sn = supervisor.state()["snapshot"]
        json.dumps(sn)
        self.assertEqual([(j["name"], j["stale"]) for j in sn["jobs"]], [("chatscan", False), ("digest", True)])
        self.assertEqual(sn["jobs"][1]["last"], None)
        self.assertEqual([(h["project"], h["reported"], h["computed"]) for h in sn["health"]],
                         [("web", "onTrack", "onTrack"), ("old", "onTrack", "atRisk")])
        self.assertEqual((sn["vps"]["disk_pct"], sn["vps"]["mem_pct"], sn["vps"]["thresholds"]["disk_warn"]), (41.2, None, 75))

    def test_a_snapshot_failure_does_not_break_the_run(self):
        self.run_at(0, live=False, ctx=self.snap_ctx())
        with mock.patch.object(supervisor, "snapshot", side_effect=KeyError("x")):
            self.run_at(1, live=False)
        st = supervisor.state()
        self.assertNotIn("snapshot", st)
        self.assertTrue(st["last_run"])

    def test_run_stores_its_mode(self):
        self.run_at(0, live=False)
        self.assertIs(supervisor.state()["live"], False)

    def test_did_is_cleared_when_a_finding_resolves_or_the_owner_closes_it(self):
        hot = {"now": NOW, "disk_pct": 95, "thresholds": {}}
        self.run_at(0, live=False, ctx=hot)
        self.assertEqual(supervisor.state()["findings"]["vps:disk"]["did"], "would infra")
        self.run_at(30, live=False, ctx={**hot, "now": self.at(30), "disk_pct": 10})
        rec = supervisor.state()["findings"]["vps:disk"]
        self.assertEqual((rec["status"], rec.get("did")), ("resolved", None))
        self.run_at(60, live=False, ctx={**hot, "now": self.at(60)})
        supervisor.mute("vps:disk", 24, now=self.at(61))
        self.assertNotIn("did", supervisor.state()["findings"]["vps:disk"])
        self.run_at(90, live=False, ctx={**hot, "now": self.at(90)})
        supervisor.false_alarm("vps:disk")
        self.assertNotIn("did", supervisor.state()["findings"]["vps:disk"])


class DashboardDataTest(Base):
    def rec(self, sig, status, sev, seen, **kw):
        return {"signature": sig, "status": status, "severity": sev, "title": sig, "evidence": "e", "check": "vps", "action": {"kind": "infra"},
                "attempts": 1, "actions_at": [], "first_seen": seen, "last_seen": seen, **kw}

    def seed(self, recs):
        store.write(supervisor.REL, {"last_run": store.iso(NOW), "findings": {r["signature"]: r for r in recs}, "snapshot": {"jobs": []}})

    def data(self):
        w = []
        return build.supervisor_data(NOW, w), w

    def test_sorted_open_first_crit_first_newest_first_and_resolved_expire(self):
        h = lambda n: store.iso(NOW - timedelta(hours=n))
        self.seed([self.rec("warn-new", "open", "warn", h(1)), self.rec("crit-old", "open", "crit", h(5)),
                   self.rec("crit-new", "escalated", "crit", h(2)), self.rec("done-1h", "resolved", "crit", h(1)),
                   self.rec("done-30h", "resolved", "warn", h(30)), self.rec("muted-3h", "muted", "warn", h(3), would="would infra")])
        d, _ = self.data()
        self.assertEqual([f["signature"] for f in d["findings"]], ["crit-new", "crit-old", "warn-new", "done-1h", "muted-3h"])
        self.assertEqual((d["status"], d["live"], d["snapshot"], d["error"]), ("alive", False, {"jobs": []}, None))
        self.assertEqual(d["findings"][-1]["did"], "would infra")

    def test_message_and_its_outcome_reach_the_page(self):
        self.seed([self.rec("a", "open", "warn", store.iso(NOW), message="hello", message_state="failed")])
        (f,), _ = self.data()[0]["findings"], None
        self.assertEqual((f["message"], f["messageState"]), ("hello", "failed"))

    def test_did_is_the_last_result_when_live(self):
        self.seed([self.rec("a", "open", "warn", store.iso(NOW), would="would infra", last_result="sent")])
        store.write("config.json", {"supervisor": {"live": True}})
        d, _ = self.data()
        self.assertEqual((d["live"], d["findings"][0]["did"]), (True, "sent"))

    def test_the_mode_shown_is_the_last_run_s_not_the_config(self):
        self.seed([self.rec("a", "open", "warn", store.iso(NOW), would="would infra")])
        st = store.read(supervisor.REL, {})
        store.write(supervisor.REL, {**st, "live": False})
        store.write("config.json", {"supervisor": {"live": True}})
        d, _ = self.data()
        self.assertEqual((d["live"], d["findings"][0]["did"]), (False, "would infra"))

    def test_budget_counts_only_dispatch_and_escalate_inside_24h(self):
        h = lambda n: store.iso(NOW - timedelta(hours=n))
        self.seed([self.rec("d", "open", "warn", h(0), action={"kind": "dispatch"}, actions_at=[h(30), h(3), h(2), h(1)]),  # 3 inside 24 h: a dispatch that also escalated
                   self.rec("e", "escalated", "crit", h(0), action={"kind": "escalate"}, actions_at=[h(1)], last_result="inbox a9"),
                   self.rec("i", "open", "warn", h(0), actions_at=[h(1)])])
        d, _ = self.data()
        got = {f["signature"]: (f["used"], f["budget"]) for f in d["findings"]}
        self.assertEqual(got, {"d": (2, 2), "e": (1, 1), "i": (None, None)})
        self.assertEqual([f["lastResult"] for f in d["findings"] if f["signature"] == "e"], ["inbox a9"])

    def test_an_unparsable_last_run_is_no_run(self):
        self.seed([])
        store.write(supervisor.REL, {**store.read(supervisor.REL, {}), "last_run": "garbage"})
        d, _ = self.data()
        self.assertEqual((d["status"], d["lastRun"]), ("dead", None))
        store.write(supervisor.REL, {**store.read(supervisor.REL, {}), "last_run": store.iso(NOW).replace("Z", "+00:00")})
        self.assertEqual(self.data()[0]["lastRun"], store.iso(NOW))  # normalised for the page's Date parser

    def test_a_snapshot_of_the_wrong_shape_is_dropped(self):
        for bad in ("x", {"jobs": "abc"}, {"health": [1]}, {"vps": {"disk_pct": "9"}}, {"vps": {"thresholds": {"disk_warn": "x"}}}):
            store.write(supervisor.REL, {"last_run": store.iso(NOW), "findings": {}, "snapshot": bad})
            self.assertIsNone(self.data()[0]["snapshot"], bad)

    def test_a_naive_now_does_not_crash(self):
        self.seed([self.rec("a", "resolved", "warn", store.iso(NOW))])
        build.supervisor_data(NOW.replace(tzinfo=None), [])

    def test_no_file_is_dead_without_error(self):
        d, w = self.data()
        self.assertEqual((d["status"], d["lastRun"], d["findings"], d["error"], w), ("dead", None, [], None, []))

    def test_corrupt_file_is_dead_with_an_error_and_never_raises(self):
        store.write(supervisor.REL, {"last_run": None, "findings": {"x": "junk"}})
        d, w = self.data()
        self.assertEqual((d["status"], d["findings"], d["snapshot"]), ("dead", [], None))
        self.assertIn("not a supervisor state file", d["error"])
        self.assertEqual(len(w), 1)


def make_fake_t3_db(db_path):
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p1", "/w/acme", None))
    con.commit()
    con.close()


class WatchAgentsTest(Base):
    def setUp(self):
        super().setUp()
        self.db = os.path.join(self.tmp.name, "statev2.sqlite")
        make_fake_t3_db(self.db)
        p = mock.patch.dict(os.environ, {"FACTORY_T3_DB": self.db})
        p.start()
        self.addCleanup(p.stop)

        store.write("config.json", {
            "assign": {"dispatcher": "t-disp"},
            "supervisor": {"project": "acme-proj", "live": True},
        })

        self.seed_thread("t-disp", "Dispatcher", NOW)

    def seed_thread(self, tid, title, created, root=None, parent=None, archived=None):
        payload = {"lineage": {}}
        if root:
            payload["lineage"]["rootThreadId"] = root
        if parent:
            payload["lineage"]["parentThreadId"] = parent
        iso = created.isoformat().replace("+00:00", "Z") if isinstance(created, datetime) else created
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                (tid, "p1", title, iso, iso, archived, None, json.dumps(payload))
            )

    def seed_run(self, tid, run_id, status, req=NOW, done=NOW, model="gemini-3.8-flash-high", inst="antigravity"):
        req_iso = req.isoformat().replace("+00:00", "Z") if isinstance(req, datetime) else req
        done_iso = done.isoformat().replace("+00:00", "Z") if isinstance(done, datetime) else done
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                (tid, run_id, status, req_iso, done_iso, json.dumps({"modelSelection": {"model": model}}), inst)
            )

    def seed_error(self, tid, run_id, failure_dict):
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                (tid, run_id, 1, "error", "failed", json.dumps({"failure": failure_dict}))
            )

    def test_dispatcher_child_failed_capacity_gives_relaunch_message(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {
            "class": "provider_error",
            "code": "UNAVAILABLE",
            "message": "No capacity available for model gemini-3.8-flash-high",
        })

        out = supervisor.run(live=True, now=NOW)
        findings = [f for f in out["findings"] if f["signature"] == "agent:t-child:dead"]
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f["action"], "relaunch")
        self.assertEqual(f["status"], "open")

        items = relay.load_outbox()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["thread"], "t-disp")
        self.assertEqual(item["kind"], "release")
        self.assertEqual(item["label"], "Supervisor")
        self.assertIn('The agent thread "Intake triage" (t-child) died: capacity.', item["text"])
        self.assertIn('Title the new thread "Intake triage (relaunch)".', item["text"])

    def test_no_relaunch_while_no_worker_account_can_run_it(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        os.makedirs(self.caches)

        def worker(used):
            with open(os.path.join(self.caches, "w1.json"), "w", encoding="utf-8") as f:
                json.dump({"instanceId": "w1", "driver": "antigravity", "usageLimits": {
                    "checkedAt": store.iso(NOW), "windows": [{"label": "Gemini · Weekly", "usedPercent": used,
                                                             "resetsAt": store.iso(NOW + timedelta(days=1))}]}}, f)

        worker(100)
        out = supervisor.run(live=True, now=NOW)
        [f] = [f for f in out["findings"] if f["signature"] == "agent:t-child:dead"]
        self.assertEqual(f["status"], "open")
        self.assertIn("deferred: no worker route is open", f["did"])
        self.assertIn("next reset", f["did"])
        self.assertEqual(relay.load_outbox(), [])
        self.assertEqual(store.read("supervisor.json", {})["findings"]["agent:t-child:dead"]["attempts"], 0)

        worker(10)
        supervisor.run(live=True, now=NOW + timedelta(minutes=5))
        self.assertEqual(len(relay.load_outbox()), 1)

    def _deferred(self):
        """A dead thread whose relaunch waits for quota; returns the function that sets the used percent."""
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        os.makedirs(self.caches)

        def worker(used, at=NOW):
            with open(os.path.join(self.caches, "w1.json"), "w", encoding="utf-8") as f:
                json.dump({"instanceId": "w1", "driver": "antigravity", "usageLimits": {
                    "checkedAt": store.iso(at), "windows": [{"label": "Gemini · Weekly", "usedPercent": used,
                                                            "resetsAt": store.iso(NOW + timedelta(days=6))}]}}, f)

        worker(100)
        supervisor.run(live=True, now=NOW)
        return worker

    def test_a_deferred_relaunch_is_sent_when_quota_returns_after_48_hours(self):
        worker = self._deferred()
        later = NOW + timedelta(hours=60)
        worker(10, later)
        supervisor.run(live=True, now=later)
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_a_relaunch_deferred_over_3_days_asks_the_owner_once(self):
        self._deferred()
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            for hours in (60, 73, 74, 100):
                supervisor.run(live=True, now=NOW + timedelta(hours=hours))
        [item] = [i for i in store.inbox()["items"] if i["from"] == supervisor.SENDER]
        self.assertIn("An agent died: Intake triage", item["title"])
        self.assertIn("no worker route is open", item["context"])
        self.assertEqual(relay.load_outbox(), [])

    def test_a_relaunch_that_turned_into_an_ask_is_sent_when_approved(self):
        worker = self._deferred()
        levels.set_level("relaunch-agent", "ask", by="owner")
        later = NOW + timedelta(hours=60)
        worker(10, later)
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            supervisor.run(live=True, now=later)
            supervisor.run(live=True, now=later + timedelta(minutes=5))
            [item] = [i for i in store.inbox()["items"] if i.get("level_key") == "relaunch-agent:t-child"]
            self.assertEqual(store.read("supervisor.json", {})["findings"]["agent:t-child:dead"]["status"], "open")
            store.write("answers.json", {item["id"]: {"choice": "approve", "at": store.iso(later + timedelta(hours=1))}})
            supervisor.run(live=True, now=later + timedelta(hours=2))
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_a_muted_deferred_relaunch_comes_back_when_the_mute_ends(self):
        worker = self._deferred()
        supervisor.mute("agent:t-child:dead", 72, now=NOW)
        supervisor.run(live=True, now=NOW + timedelta(hours=60))
        later = NOW + timedelta(hours=80)
        worker(10, later)
        with mock.patch.object(supervisor.relay, "enqueue_message", side_effect=OSError("disk full")):
            supervisor.run(live=True, now=later)  # the first try after the mute fails: the thread is still watched
        self.assertEqual(store.read("supervisor.json", {})["findings"]["agent:t-child:dead"]["status"], "open")
        later += timedelta(hours=25)
        worker(10, later)
        supervisor.run(live=True, now=later)
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_a_deferred_relaunch_of_a_stopped_thread_is_never_sent(self):
        worker = self._deferred()
        st = pm.state()
        st["threads"]["t-child"] = {"act": pm.STOPPED, "at": store.iso(NOW), "by": "owner"}
        store.write(pm.PM_REL, st)
        later = NOW + timedelta(hours=60)
        worker(10, later)
        supervisor.run(live=True, now=later)
        self.assertEqual(relay.load_outbox(), [])

    def test_a_thread_stopped_on_purpose_is_not_relaunched(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "interrupted")  # the owner or its parent cancelled it
        out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"] == "agent:t-child:dead"], [])
        self.assertEqual(relay.load_outbox(), [])

    def test_a_death_the_pm_sent_and_is_watching_is_left_to_the_pm(self):
        # a send in its starting window claims the title: pm fill reads the thread and asks the dispatcher itself
        store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "sent": {
            "unit:p1": {"at": store.iso(NOW - timedelta(minutes=30)), "msgId": "m-1", "by": "pm", "title": "Intake triage"}}})
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"] == "agent:t-child:dead"], [])
        self.assertEqual(relay.load_outbox(), [])

    def test_a_send_past_its_starting_window_keeps_the_supervisor_on_the_death(self):
        store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "sent": {
            "unit:p1": {"at": store.iso(NOW - timedelta(hours=2)), "msgId": "m-1", "by": "pm", "title": "Intake triage"}}})
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        out = supervisor.run(live=True, now=NOW)
        self.assertIn("agent:t-child:dead", {f["signature"] for f in out["findings"]})
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_a_usage_limit_with_a_reset_is_left_to_t3s_own_resume(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"class": "usage_limit", "message": "You have reached your quota",
                                          "resetAt": "2026-11-25T06:00:00Z"})
        out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"] == "agent:t-child:dead"], [])
        self.assertEqual(relay.load_outbox(), [])

    def test_a_stuck_task_whose_reason_names_the_fix_gate_is_still_retried(self):
        with mock.patch.object(fixlane.sources, "run", return_value=""):
            fixlane.save_state({"tasks": {"t1": {"id": "t1", "repo": "acme/repo", "number": 7, "state": "stuck",
                                                 "reasons": ["fix-gate worker crashed"],
                                                 "collectedAt": store.iso(NOW)}}})
            out = supervisor.run(live=True, now=NOW)
        f = next(f for f in out["findings"] if f["signature"] == "fixlane:t1:stuck")
        self.assertEqual(f["action"], "fixlane-retry")

    def test_a_thread_already_relaunched_is_not_relaunched_again_after_24h(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        supervisor.run(live=True, now=NOW)
        self.assertEqual(len(relay.load_outbox()), 1)
        self.seed_thread("t-new", "Intake triage (relaunch)", self.at(10), root="t-disp", parent="t-disp")
        self.seed_run("t-new", "r2", "completed", req=self.at(10), done=self.at(40))
        for i in range(1, 54):  # every 30 min for 26 h
            supervisor.run(live=True, now=self.at(30 * i))
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_an_archived_relaunch_still_prevents_a_second_relaunch(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        supervisor.run(live=True, now=NOW)
        self.seed_thread("t-new", "Intake triage (relaunch)", self.at(10), root="t-disp", parent="t-disp",
                         archived=store.iso(self.at(300)))
        for i in range(1, 54):
            supervisor.run(live=True, now=self.at(30 * i))
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_an_older_relaunch_of_the_same_title_does_not_hide_a_new_death(self):
        self.seed_thread("t-old", "Intake triage (relaunch)", self.at(-3 * 24 * 60), root="t-disp", parent="t-disp")
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        out = supervisor.run(live=True, now=NOW)
        self.assertIn("agent:t-child:dead", {f["signature"] for f in out["findings"]})
        self.assertEqual(len(relay.load_outbox()), 1)

    def test_an_unreadable_t3_is_a_check_failure_and_keeps_the_dead_finding(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        supervisor.run(live=True, now=NOW)
        with mock.patch.object(supervisor.t3, "connect", side_effect=FactoryError("T3 schema changed")):
            out = supervisor.run(live=True, now=self.at(30))
        sigs = {f["signature"] for f in out["findings"]}
        self.assertIn("supervisor:check-failed:agents", sigs)
        self.assertNotEqual(supervisor.state()["findings"]["agent:t-child:dead"]["status"], "resolved")

    def test_a_top_level_thread_the_factory_asked_for_is_watched_like_a_real_launch(self):
        # T3 records no parent for an agent launch: the thread is found through the launch ledger
        with mock.patch.object(supervisor.relay, "now_iso", return_value=store.iso(self.at(-2))):
            relay.enqueue_message("t-disp", 'Launch a T3 worktree thread, titled "Unstick acme-app", give it this brief: x')
        self.seed_thread("t-launched", "Unstick acme-app", NOW)  # no lineage, as T3 writes it
        self.seed_run("t-launched", "r1", "failed")
        self.seed_error("t-launched", "r1", {"code": "UNAVAILABLE", "message": "No capacity available"})
        out = supervisor.run(live=True, now=NOW)
        self.assertIn("agent:t-launched:dead", {f["signature"] for f in out["findings"]})
        texts = [x["text"] for x in relay.load_outbox() if x.get("label") == "Supervisor"]
        self.assertEqual(len(texts), 1)
        self.assertIn('Title the new thread "Unstick acme-app (relaunch)"', texts[0])

    def test_a_top_level_thread_nobody_asked_for_is_not_watched(self):
        self.seed_thread("t-mine", "Some session of the owner", NOW)
        self.seed_run("t-mine", "r1", "failed")
        self.seed_error("t-mine", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        out = supervisor.run(live=True, now=NOW)
        self.assertNotIn("agent:t-mine:dead", {f["signature"] for f in out["findings"]})

    def test_a_ledger_title_asked_after_the_thread_was_created_does_not_count(self):
        self.seed_thread("t-old", "Unstick acme-app", self.at(-120))
        self.seed_run("t-old", "r1", "failed")
        self.seed_error("t-old", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        relay.enqueue_message("t-disp", 'Launch a T3 worktree thread, titled "Unstick acme-app", give it: x')
        out = supervisor.run(live=True, now=NOW)
        self.assertNotIn("agent:t-old:dead", {f["signature"] for f in out["findings"]})

    def test_next_run_inside_24h_sends_nothing_new(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        supervisor.run(live=True, now=NOW)
        self.assertEqual(len(relay.load_outbox()), 1)

        out2 = supervisor.run(live=True, now=self.at(30))
        self.assertEqual(len(relay.load_outbox()), 1)
        f2 = next(f for f in out2["findings"] if f["signature"] == "agent:t-child:dead")
        self.assertEqual(f2["did"], "quiet")

    def test_dead_relaunch_thread_gives_owner_item_and_no_second_relaunch(self):
        self.seed_thread("t-rel", "Intake triage (relaunch)", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-rel", "r1", "failed")
        self.seed_error("t-rel", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        out = supervisor.run(live=True, now=NOW)
        self.assertEqual(len(relay.load_outbox()), 0)
        self.assertEqual(self.ask.call_count, 1)

        args = self.ask.call_args[0]
        self.assertIn("An agent died twice: Intake triage (relaunch)", args[2])
        self.assertIn("capacity", args[2] + " " + args[4])

        out2 = supervisor.run(live=True, now=self.at(30))
        self.assertEqual(len(relay.load_outbox()), 0)
        self.assertEqual(self.ask.call_count, 1)

    def test_thread_whose_later_run_succeeded_is_not_dead(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed", req=NOW - timedelta(minutes=20), done=NOW - timedelta(minutes=10))
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})
        self.seed_run("t-child", "r2", "completed", req=NOW - timedelta(minutes=5), done=NOW)

        out = supervisor.run(live=True, now=NOW)
        agent_findings = [f for f in out["findings"] if f["signature"] == "agent:t-child:dead"]
        self.assertEqual(agent_findings, [])
        self.assertEqual(len(relay.load_outbox()), 0)

    def test_thread_older_than_48h_is_ignored(self):
        old_time = NOW - timedelta(hours=49)
        self.seed_thread("t-old", "Intake triage", old_time, root="t-disp", parent="t-disp")
        self.seed_run("t-old", "r1", "failed", req=old_time, done=old_time)
        self.seed_error("t-old", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        out = supervisor.run(live=True, now=NOW)
        agent_findings = [f for f in out["findings"] if f["signature"] == "agent:t-old:dead"]
        self.assertEqual(agent_findings, [])
        self.assertEqual(len(relay.load_outbox()), 0)

    def test_thread_not_child_of_dispatcher_is_ignored(self):
        self.seed_thread("t-other", "Other task", NOW, root="t-other-disp", parent="t-other-disp")
        self.seed_run("t-other", "r1", "failed")
        self.seed_error("t-other", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        out = supervisor.run(live=True, now=NOW)
        agent_findings = [f for f in out["findings"] if f["signature"] == "agent:t-other:dead"]
        self.assertEqual(agent_findings, [])
        self.assertEqual(len(relay.load_outbox()), 0)

    def test_dispatcher_offline_gives_owner_item(self):
        with sqlite3.connect(self.db) as con:
            con.execute("update orchestration_v2_projection_threads set archived_at = ? where thread_id = 't-disp'",
                        (NOW.isoformat().replace("+00:00", "Z"),))

        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        supervisor.run(live=True, now=NOW)
        self.assertEqual(len(relay.load_outbox()), 0)
        self.assertEqual(self.ask.call_count, 1)

    def test_dry_run_sends_nothing(self):
        self.seed_thread("t-child", "Intake triage", NOW, root="t-disp", parent="t-disp")
        self.seed_run("t-child", "r1", "failed")
        self.seed_error("t-child", "r1", {"code": "UNAVAILABLE", "message": "No capacity"})

        out = supervisor.run(live=False, now=NOW)
        findings = [f for f in out["findings"] if f["signature"] == "agent:t-child:dead"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["did"], "would relaunch")
        self.assertEqual(len(relay.load_outbox()), 0)
        self.assertEqual(self.ask.call_count, 0)

    def test_a_failed_retry_names_its_error_in_the_owners_item(self):
        fixlane.save_state({"tasks": {"t1": {"id": "t1", "repo": "acme/repo", "number": 7, "state": "failed",
                                             "reasons": ["stream ended without finish_reason"],
                                             "collectedAt": store.iso(NOW)}}})
        with mock.patch.object(supervisor.fixlane, "retry", side_effect=FactoryError("gh: HTTP 502")):
            supervisor.run(live=True, now=NOW)
            supervisor.run(live=True, now=self.at(30))
            supervisor.run(live=True, now=self.at(60))
        self.assertEqual(self.ask.call_count, 1)
        args = self.ask.call_args[0]
        self.assertIn("HTTP 502", args[2] + " " + args[4])

    def test_a_no_result_stop_waits_24h_for_a_late_result_before_retry(self):
        fixlane.save_state({"tasks": {"t1": {"id": "t1", "repo": "acme/repo", "number": 7, "state": "stuck",
                                             "reasons": ["no result in 6 h"], "collectedAt": store.iso(NOW)}}})
        with mock.patch.object(fixlane.sources, "run", return_value=""):
            out = supervisor.run(live=True, now=self.at(60))
            self.assertNotIn("fixlane:t1:stuck", {f["signature"] for f in out["findings"]})
            out = supervisor.run(live=True, now=self.at(25 * 60))
        f = next(f for f in out["findings"] if f["signature"] == "fixlane:t1:stuck")
        self.assertEqual(f["action"], "fixlane-retry")

    def test_fixlane_stuck_stream_error_retried_once_second_stuck_escalates_and_gate_rejection_never_retried(self):
        with mock.patch.object(fixlane.sources, "run", return_value=""):
            # 1. Stuck from stream error is retried once
            fixlane.save_state({"tasks": {
                "t1": {
                    "id": "t1", "repo": "acme/repo", "number": 101, "state": "failed",
                    "reasons": ["stream ended without finish_reason"],
                    "collectedAt": store.iso(NOW),
                }
            }})

            out1 = supervisor.run(live=True, now=NOW)
            fl1 = next(f for f in out1["findings"] if f["signature"] == "fixlane:t1:stuck")
            self.assertEqual(fl1["action"], "fixlane-retry")
            st = fixlane.load_state()
            self.assertEqual(st["tasks"]["t1"]["state"], "retired")
            self.assertEqual(self.ask.call_count, 0)

            # 2. A second stuck for the same issue escalates once
            st["tasks"]["t2"] = {
                "id": "t2", "repo": "acme/repo", "number": 101, "state": "failed",
                "reasons": ["stream ended without finish_reason"],
                "collectedAt": store.iso(self.at(30)),
            }
            fixlane.save_state(st)

            out2 = supervisor.run(live=True, now=self.at(30))
            fl2 = next(f for f in out2["findings"] if f["signature"] == "fixlane:t2:stuck")
            self.assertEqual(fl2["action"], "escalate")
            self.assertEqual(self.ask.call_count, 1)

            # 3. A gate rejection is never retried
            st["tasks"]["t3"] = {
                "id": "t3", "repo": "acme/repo", "number": 102, "state": "refused",
                "reasons": ["refused by the gate", "lint check failed"],
                "collectedAt": store.iso(self.at(30)),
            }
            fixlane.save_state(st)

            out3 = supervisor.run(live=True, now=self.at(35))
            fl3 = [f for f in out3["findings"] if f["signature"] == "fixlane:t3:stuck"]
            self.assertEqual(fl3, [])


class SilenceAndLiveTest(Base):
    def test_silence_skips_job_runs_and_heartbeats_and_resolves_open_findings(self):
        config.set_value("supervisor.project", "fac-x")
        late = {
            "digest": {"every": 1440, "grace": 60, "ended": store.iso(NOW - timedelta(hours=30)), "exit": 1, "fails": 3},
            "build": {"every": 10, "grace": 10, "ended": store.iso(NOW - timedelta(minutes=40)), "exit": 0, "fails": 0},
        }
        store.write(jobs.REL, late)
        ctx = {**vps_ctx(10), "jobs": {"digest.log": 60, "build.log": 30},
               "mtimes": {"digest.log": NOW - timedelta(hours=2), "build.log": NOW - timedelta(minutes=5)},
               "job_runs": jobs.load()}
        out1 = supervisor.run(live=False, now=NOW, ctx=ctx)
        sigs1 = {r["signature"] for r in out1["findings"]}
        self.assertEqual(sigs1, {"job:digest.log:stale", "jobrun:digest:missed", "jobrun:digest:failing", "jobrun:build:missed"})

        # Silencing digest removes its findings and resolves them on the next run; build stays flagged
        rec = jobs.silence("digest", why="moving to trigger.dev, not yet armed", now=NOW)
        self.assertTrue(rec["silenced"])
        self.assertEqual(rec["silenced_why"], "moving to trigger.dev, not yet armed")
        # Subsequent jobs.record keeps the silence flag intact
        jobs.record("digest", every=1440, grace=60, now=self.at(5))
        self.assertTrue(jobs.is_silenced(jobs.load()["digest"]))

        ctx2 = {**ctx, "now": self.at(30), "mtimes": {"digest.log": NOW - timedelta(hours=2), "build.log": self.at(25)}, "job_runs": jobs.load()}
        out2 = supervisor.run(live=False, now=self.at(30), ctx=ctx2)
        self.assertEqual({r["signature"] for r in out2["findings"]}, {"jobrun:build:missed"})
        self.assertEqual(set(out2["resolved"]), {"job:digest.log:stale", "jobrun:digest:missed", "jobrun:digest:failing"})

        # Snapshot and build.supervisor_data expose silenced + reason + silenced_at on both job rows
        snap = supervisor.state()["snapshot"]
        d_hb = next(j for j in snap["jobs"] if j["name"] == "digest.log")
        d_run = next(r for r in snap["runs"] if r["name"] == "digest")
        self.assertEqual((d_hb["silenced"], d_hb["silenced_why"], d_hb["silenced_at"]),
                         (True, "moving to trigger.dev, not yet armed", store.iso(NOW)))
        self.assertEqual((d_run["silenced"], d_run["silenced_why"], d_run["silenced_at"]),
                         (True, "moving to trigger.dev, not yet armed", store.iso(NOW)))

        # Unsilencing via --off brings the findings back and clears snapshot immediately via build.supervisor_data
        jobs.silence("digest", off=True)
        d = build.supervisor_data(self.at(35), [])
        d_hb2 = next(j for j in d["snapshot"]["jobs"] if j["name"] == "digest.log")
        d_run2 = next(r for r in d["snapshot"]["runs"] if r["name"] == "digest")
        self.assertEqual((d_hb2["silenced"], d_hb2["silenced_why"], d_hb2["silenced_at"]), (False, None, None))
        self.assertEqual((d_run2["silenced"], d_run2["silenced_why"], d_run2["silenced_at"]), (False, None, None))
        out3 = supervisor.run(live=False, now=self.at(60), ctx={**ctx, "now": self.at(60), "job_runs": jobs.load()})
        self.assertIn("jobrun:digest:missed", {r["signature"] for r in out3["findings"]})

    def test_silence_never_ran_stays_until_off_and_clears_snapshot_on_off(self):
        config.set_value("supervisor.project", "fac-x")
        jobs.silence("future-job", why="not armed yet", now=NOW)
        jobs.silence("other-job", why="paused", now=NOW)
        ctx = {**vps_ctx(10), "jobs": {"future-job.log": 60}, "mtimes": {}, "job_runs": jobs.load()}
        out = supervisor.run(live=False, now=self.at(120), ctx=ctx)
        self.assertEqual(out["findings"], [])
        # Both silenced jobs stay visible with silenced_at even long after silencing
        snap_runs = {r["name"]: r for r in jobs.snapshot(self.at(10000))}
        self.assertEqual(sum(1 for r in snap_runs.values() if r["silenced"]), 2)
        self.assertEqual(snap_runs["future-job"]["silenced_at"], store.iso(NOW))
        d1 = build.supervisor_data(self.at(10000), [])
        self.assertEqual(sum(1 for r in d1["snapshot"]["runs"] if r["silenced"]), 2)

        # Unsilencing a never-ran job removes its empty jobs.json entry; _sv_snapshot drops the synthetic row
        # and clears the matching heartbeat row without waiting for the next cron.
        jobs.silence("future-job", off=True)
        d2 = build.supervisor_data(self.at(10005), [])
        self.assertFalse(any(r["name"] == "future-job" for r in d2["snapshot"]["runs"]))
        hb = next(j for j in d2["snapshot"]["jobs"] if j["name"] == "future-job.log")
        self.assertEqual((hb["silenced"], hb["silenced_why"], hb["silenced_at"]), (False, None, None))
        self.assertEqual(sum(1 for r in d2["snapshot"]["runs"] if r["silenced"]), 1)

        # If a ran job's record disappears from jobs.json while snapshot still carries silenced=True, clear it
        st = supervisor.state()
        st["snapshot"]["runs"].append({"name": "ghost", "every": 60, "window": 120, "ended": store.iso(NOW),
                                       "exit": 0, "fails": 0, "runs": 3, "silenced": True, "silenced_why": "stale"})
        store.write(supervisor.REL, st)
        d3 = build.supervisor_data(self.at(10010), [])
        ghost = next(r for r in d3["snapshot"]["runs"] if r["name"] == "ghost")
        self.assertEqual((ghost["silenced"], ghost["silenced_why"], ghost["silenced_at"]), (False, None, None))

    def test_cli_supervisor_silence_and_validation(self):
        # Validation errors
        self.assertEqual(cli_run("supervisor", "silence", "digest")[0], 1)
        self.assertEqual(cli_run("supervisor", "silence", "digest", "--why", "   ")[0], 1)
        self.assertEqual(cli_run("supervisor", "silence", "digest", "--why", "x", "--off")[0], 1)
        self.assertEqual(cli_run("supervisor", "silence", "BAD_ID", "--why", "x")[0], 1)

        # Silence a job that has not run yet via `factory supervisor silence` (human output and --json)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["supervisor", "silence", "digest", "--why", "moving to trigger.dev, not yet armed"])
        self.assertEqual(code, 0)
        self.assertIn("silenced (moving to trigger.dev, not yet armed)", out.getvalue())

        # `factory job list` shows silenced
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["job", "list"])
        self.assertEqual(code, 0)
        self.assertIn("silenced (moving to trigger.dev, not yet armed)", out.getvalue())

        # Also works via `factory supervise silence --off`
        code, obj, _ = cli_run("supervise", "silence", "digest", "--off")
        self.assertEqual(code, 0)
        self.assertEqual(obj, {"job": "digest", "silenced": False})
        self.assertEqual(jobs.load(), {})

    def test_set_live_and_configured_live(self):
        self.assertFalse(supervisor.is_live())
        self.assertTrue(supervisor.set_live(True))
        self.assertTrue(supervisor.is_live())
        self.run_at(0, live=False)
        d = build.supervisor_data(NOW, [])
        self.assertFalse(d["live"])
        self.assertTrue(d["configuredLive"])
        self.assertFalse(supervisor.set_live(False))
        self.assertFalse(supervisor.is_live())
        with self.assertRaises(store.FactoryError):
            supervisor.set_live("yes")


class PaperclipChecksTest(Base):
    def setUp(self):
        super().setUp()
        self.db = os.path.join(self.tmp.name, "statev2.sqlite")
        make_fake_t3_db(self.db)
        p = mock.patch.dict(os.environ, {"FACTORY_T3_DB": self.db})
        p.start()
        self.addCleanup(p.stop)
        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/app"], "run_labels": []},
        })
        store.save_project({
            "id": "acme-feat", "product": "acme", "kind": "build", "name": "Acme feat",
            "prs": ["acme/app#42"], "createdAt": store.iso(NOW - timedelta(days=2)),
            "phases": [{"name": "Core", "total": 4, "merged": 0, "inPR": 1, "blocked": 0,
                        "start": "2026-11-01", "due": "2026-11-30", "prs": [["acme/app#42", 1]]}],
        })

    def _seed_thread(self, tid, title, updated, created=None, root=None, parent=None, pid="p1"):
        created = created or updated
        lineage = {}
        if root:
            lineage["rootThreadId"] = root
        if parent:
            lineage["parentThreadId"] = parent
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                (tid, pid, title, store.iso(created), store.iso(updated), None, None, json.dumps({"lineage": lineage})),
            )

    def _seed_run(self, tid, run_id, status, req, done=None):
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                (tid, run_id, status, store.iso(req), store.iso(done) if done else None,
                 json.dumps({"modelSelection": {"model": "gemini-3.8-flash-high"}}), "antigravity"),
            )

    def test_done_claim_explicit_pr_open_raises_readonly_finding(self):
        store.append_line("updates/acme-feat.jsonl", {
            "at": store.iso(NOW - timedelta(minutes=10)), "agent": "bd", "health": "onTrack",
            "text": "unit 1 merged, PR #42",
        })
        with mock.patch.object(supervisor.sources, "gh_json", return_value={"state": "OPEN"}):
            dry = supervisor.run(live=False, now=NOW)
            live = supervisor.run(live=True, now=NOW)
        f_dry = next(r for r in dry["findings"] if r["signature"] == "done-claim:update:acme-feat:42")
        self.assertEqual(f_dry["did"], "would record")
        f = next(r for r in live["findings"] if r["signature"] == "done-claim:update:acme-feat:42")
        self.assertEqual((f["action"], f["did"]), ("record", "recorded"))
        rec = supervisor.state()["findings"][f["signature"]]
        self.assertIn("claims PR #42 merged, PR is open", rec["title"])
        self.assertIn("acme/app#42 is open", rec["evidence"])
        self.assertEqual(relay.load_outbox(), [])
        self.assertEqual(self.ask.call_count, 0)
        dash = build.supervisor_data(NOW, [])
        row = next(r for r in dash["findings"] if r["signature"] == f["signature"])
        self.assertIn("claims PR #42 merged, PR is open", row["title"])

    def test_done_claim_inside_backticks_or_quotes_is_ignored(self):
        store.save_project({
            "id": "acme-old", "product": "acme", "kind": "build", "name": "Acme old",
            "createdAt": store.iso(NOW - timedelta(days=10)), "phases": [],
        })
        store.append_line("updates/acme-old.jsonl", {
            "at": store.iso(NOW - timedelta(days=8)), "agent": "bd", "health": "onTrack",
            "text": "PR #42 merged",
        })
        store.append_line("updates/acme-feat.jsonl", {
            "at": store.iso(NOW - timedelta(minutes=5)), "agent": "bd", "health": "onTrack",
            "text": (
                "Example `PR #42 merged` and fenced:\n```\nPR #43 shipped\n```\n"
                'Also "PR #44 landed" and \'PR #45 merged\', plus 3 units merged without a PR ref.'
            ),
        })
        with mock.patch.object(supervisor.sources, "gh_json") as mock_gh:
            out = supervisor.run(live=True, now=NOW)
        mock_gh.assert_not_called()
        self.assertEqual([f for f in out["findings"] if f["signature"].startswith("done-claim:")], [])

    def test_done_claim_merged_in_products_second_repo_has_no_finding(self):
        store.write("products.json", {
            "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/app", "acme/api"], "run_labels": []},
        })
        store.append_line("updates/acme-feat.jsonl", {
            "at": store.iso(NOW - timedelta(minutes=5)), "agent": "bd", "health": "onTrack",
            "text": "PR #42 merged",
        })

        def fake_gh(*args):
            repo = args[args.index("--repo") + 1]
            return {"state": "MERGED", "mergedAt": store.iso(NOW)} if repo == "acme/api" else {"state": "OPEN"}

        with mock.patch.object(supervisor.sources, "gh_json", side_effect=fake_gh) as mock_gh:
            out = supervisor.run(live=True, now=NOW)
        self.assertEqual(mock_gh.call_count, 2)
        self.assertEqual([f for f in out["findings"] if f["signature"].startswith("done-claim:")], [])

    def test_done_claim_when_gh_is_unreadable_is_skipped(self):
        store.append_line("updates/acme-feat.jsonl", {
            "at": store.iso(NOW - timedelta(minutes=5)), "agent": "bd", "health": "onTrack",
            "text": "PR #42 merged",
        })
        with mock.patch.object(supervisor.sources, "gh_json", side_effect=FactoryError("gh failed")):
            out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"].startswith("done-claim:")], [])

    def test_stuck_session_silent_45min_while_running_raises_finding(self):
        self._seed_thread("t-stuck", "acme-feat builder", NOW - timedelta(minutes=50), created=NOW - timedelta(minutes=60))
        self._seed_run("t-stuck", "r1", "running", NOW - timedelta(minutes=60))

        # Distinct from t3.SILENT (2h): t3.agents still shows it as running at 50 min, while supervisor flags it stuck
        with t3.connect(self.db) as con:
            t3_rows, _ = t3.agents(store.products(), store.projects(), now=NOW, con=con)
        self.assertEqual(t3_rows[0]["state"], "running")

        dry = supervisor.run(live=False, now=NOW)
        live = supervisor.run(live=True, now=NOW)
        self.assertEqual(next(f for f in dry["findings"] if f["signature"] == "agent:t-stuck:stuck")["did"], "would record")
        f = next(r for r in live["findings"] if r["signature"] == "agent:t-stuck:stuck")
        self.assertEqual((f["action"], f["did"]), ("record", "recorded"))
        rec = supervisor.state()["findings"]["agent:t-stuck:stuck"]
        self.assertEqual(rec["title"], "acme-feat builder silent 10+ min while running")
        self.assertEqual(rec["action"]["thread"], "t-stuck")
        self.assertEqual(rec["action"]["recommendation"], "relaunch on another account")
        self.assertIn("relaunch on another account", rec["evidence"])
        self.assertEqual(relay.load_outbox(), [])
        self.assertEqual(self.ask.call_count, 0)
        dash = build.supervisor_data(NOW, [])
        row = next(r for r in dash["findings"] if r["signature"] == "agent:t-stuck:stuck")
        self.assertEqual(row["thread"], "t-stuck")

    def test_stuck_session_ignores_parent_with_active_child_worker(self):
        self._seed_thread("t-parent", "acme-feat coordinator", NOW - timedelta(minutes=50), created=NOW - timedelta(minutes=60))
        self._seed_run("t-parent", "r1", "running", NOW - timedelta(minutes=60))
        self._seed_thread("t-child", "worker 1", NOW - timedelta(minutes=2), created=NOW - timedelta(minutes=10),
                          root="t-parent", parent="t-parent")
        self._seed_run("t-child", "r2", "running", NOW - timedelta(minutes=10))

        out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"].endswith(":stuck")], [])

    def test_stuck_session_ignores_queued_waiting_stalled_and_active_turns(self):
        self._seed_thread("t-queued", "queued task", NOW - timedelta(minutes=50), created=NOW - timedelta(minutes=60))
        self._seed_run("t-queued", "r1", "queued", NOW - timedelta(minutes=60))
        self._seed_thread("t-wait-status", "waiting task", NOW - timedelta(minutes=50), created=NOW - timedelta(minutes=60))
        self._seed_run("t-wait-status", "r2", "waiting", NOW - timedelta(minutes=60))
        self._seed_thread("t-wait-req", "asking user", NOW - timedelta(minutes=50), created=NOW - timedelta(minutes=60))
        self._seed_run("t-wait-req", "r3", "running", NOW - timedelta(minutes=60))
        self._seed_thread("t-stalled", "2h stalled", NOW - timedelta(minutes=130), created=NOW - timedelta(minutes=140))
        self._seed_run("t-stalled", "r4", "running", NOW - timedelta(minutes=140))
        self._seed_thread("t-active", "long active turn", NOW - timedelta(minutes=5), created=NOW - timedelta(minutes=60))
        self._seed_run("t-active", "r5", "running", NOW - timedelta(minutes=60))
        with sqlite3.connect(self.db) as con:
            con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", ("t-wait-req", "pending"))

        out = supervisor.run(live=True, now=NOW)
        self.assertEqual([f for f in out["findings"] if f["signature"].endswith(":stuck")], [])

    def _seed_turn_item(self, tid, run_id, ordinal, typ, status, payload):
        with sqlite3.connect(self.db) as con:
            con.execute(
                "insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                (tid, run_id, ordinal, typ, status, json.dumps(payload)),
            )

    def test_stuck_session_threshold_10min_flags_12min_not_8min(self):
        self._seed_thread("t-12m", "silent 12m", NOW - timedelta(minutes=12), created=NOW - timedelta(minutes=30))
        self._seed_run("t-12m", "r1", "running", NOW - timedelta(minutes=30))
        self._seed_thread("t-8m", "silent 8m", NOW - timedelta(minutes=8), created=NOW - timedelta(minutes=30))
        self._seed_run("t-8m", "r2", "running", NOW - timedelta(minutes=30))

        out = supervisor.run(live=True, now=NOW, only="stuck")
        sigs = {f["signature"] for f in out["findings"]}
        self.assertIn("agent:t-12m:stuck", sigs)
        self.assertNotIn("agent:t-8m:stuck", sigs)

    def test_stuck_session_exempts_running_tool_call_under_30min(self):
        # Running tool call started 20 min ago -> exempted
        self._seed_thread("t-tool-20m", "long test cmd", NOW - timedelta(minutes=20), created=NOW - timedelta(minutes=25))
        self._seed_run("t-tool-20m", "r1", "running", NOW - timedelta(minutes=25))
        self._seed_turn_item("t-tool-20m", "r1", 1, "command_execution", "running",
                             {"input": "pytest -q", "startedAt": store.iso(NOW - timedelta(minutes=20))})

        # Running tool call started 35 min ago -> not exempted
        self._seed_thread("t-tool-35m", "hung cmd", NOW - timedelta(minutes=35), created=NOW - timedelta(minutes=40))
        self._seed_run("t-tool-35m", "r2", "running", NOW - timedelta(minutes=40))
        self._seed_turn_item("t-tool-35m", "r2", 1, "command_execution", "running",
                             {"input": "hang", "startedAt": store.iso(NOW - timedelta(minutes=35))})

        # Completed tool call 12 min ago -> not running -> flagged
        self._seed_thread("t-tool-done", "finished tool", NOW - timedelta(minutes=12), created=NOW - timedelta(minutes=20))
        self._seed_run("t-tool-done", "r3", "running", NOW - timedelta(minutes=20))
        self._seed_turn_item("t-tool-done", "r3", 1, "dynamic_tool", "completed",
                             {"toolName": "Read", "input": {"path": "/a"},
                              "startedAt": store.iso(NOW - timedelta(minutes=13)),
                              "completedAt": store.iso(NOW - timedelta(minutes=12))})

        # Running reasoning item 12 min ago -> not a tool call -> flagged
        self._seed_thread("t-reason", "stuck thinking", NOW - timedelta(minutes=12), created=NOW - timedelta(minutes=20))
        self._seed_run("t-reason", "r4", "running", NOW - timedelta(minutes=20))
        self._seed_turn_item("t-reason", "r4", 1, "reasoning", "running",
                             {"startedAt": store.iso(NOW - timedelta(minutes=12))})

        # Running command under a newer, still-open assistant message (seen live) -> exempted
        self._seed_thread("t-tool-msg", "suite under open msg", NOW - timedelta(minutes=24), created=NOW - timedelta(minutes=30))
        self._seed_run("t-tool-msg", "r5", "running", NOW - timedelta(minutes=30))
        self._seed_turn_item("t-tool-msg", "r5", 1, "command_execution", "running",
                             {"input": "pytest -q", "startedAt": store.iso(NOW - timedelta(minutes=24))})
        self._seed_turn_item("t-tool-msg", "r5", 2, "assistant_message", "running", {})

        out = supervisor.run(live=True, now=NOW, only="stuck")
        sigs = {f["signature"] for f in out["findings"]}
        self.assertNotIn("agent:t-tool-msg:stuck", sigs)
        self.assertNotIn("agent:t-tool-20m:stuck", sigs)
        self.assertIn("agent:t-tool-35m:stuck", sigs)
        self.assertIn("agent:t-tool-done:stuck", sigs)
        self.assertIn("agent:t-reason:stuck", sigs)

    def test_stuck_session_flags_looping_on_5_identical_tool_calls_in_a_row(self):
        # 5 identical dynamic_tool calls (interleaved with reasoning, different dict key order) -> flagged even at 1 min silent
        self._seed_thread("t-loop", "looping reader", NOW - timedelta(minutes=1), created=NOW - timedelta(minutes=10))
        self._seed_run("t-loop", "r1", "running", NOW - timedelta(minutes=10))
        ord_n = 1
        for i in range(5):
            self._seed_turn_item("t-loop", "r1", ord_n, "reasoning", "completed", {"text": f"step {i}"})
            ord_n += 1
            payload = {"toolName": "Read", "input": {"a": 1, "b": 2} if i % 2 == 0 else {"b": 2, "a": 1}}
            self._seed_turn_item("t-loop", "r1", ord_n, "dynamic_tool", "completed", payload)
            ord_n += 1

        # 4 identical calls -> not flagged
        self._seed_thread("t-4x", "four calls", NOW - timedelta(minutes=1), created=NOW - timedelta(minutes=10))
        self._seed_run("t-4x", "r2", "running", NOW - timedelta(minutes=10))
        for i in range(4):
            self._seed_turn_item("t-4x", "r2", i + 1, "command_execution", "completed", {"input": "git status"})

        # 5 calls where the last call has a different input -> not flagged
        self._seed_thread("t-diff", "broke loop", NOW - timedelta(minutes=1), created=NOW - timedelta(minutes=10))
        self._seed_run("t-diff", "r3", "running", NOW - timedelta(minutes=10))
        for i in range(5):
            self._seed_turn_item("t-diff", "r3", i + 1, "command_execution", "completed", {"input": "ls"})
        self._seed_turn_item("t-diff", "r3", 6, "command_execution", "completed", {"input": "pwd"})

        out = supervisor.run(live=True, now=NOW, only="stuck")
        sigs = {f["signature"] for f in out["findings"]}
        self.assertIn("agent:t-loop:looping", sigs)
        self.assertNotIn("agent:t-4x:looping", sigs)
        self.assertNotIn("agent:t-diff:looping", sigs)
        rec = supervisor.state()["findings"]["agent:t-loop:looping"]
        self.assertEqual(rec["action"]["kind"], "record")
        self.assertEqual(rec["action"]["thread"], "t-loop")
        self.assertIn("Read", rec["title"])
        self.assertIn("5 times in a row", rec["evidence"])

    def test_repeated_wait_and_poll_calls_are_not_looping(self):
        polls = {
            "t-wait": ("dynamic_tool", {"toolName": "mcp__t3-code__t3_thread_wait",
                                        "input": {"threadId": "t-child", "timeoutMs": 45000}}),
            "t-answers": ("command_execution", {"input": "factory --json answers --wait 590"}),
            "t-sleep": ("command_execution", {"input": "sleep 60; gh pr checks 7"}),
            "t-task": ("dynamic_tool", {"toolName": "Run manage_task", "input": {"Action": "status", "TaskId": "task-198"}}),
        }
        for n, (tid, (typ, payload)) in enumerate(polls.items()):
            self._seed_thread(tid, f"poller {tid}", NOW - timedelta(minutes=1), created=NOW - timedelta(minutes=10))
            self._seed_run(tid, f"r{n}", "running", NOW - timedelta(minutes=10))
            for i in range(6):
                self._seed_turn_item(tid, f"r{n}", i + 1, typ, "completed", payload)

        out = supervisor.run(live=True, now=NOW, only="stuck")
        self.assertEqual([f["signature"] for f in out["findings"] if f["signature"].endswith(":looping")], [])

    def test_supervise_only_stuck_preserves_other_checks_and_dedupes_5min_runs(self):
        t0 = NOW - timedelta(minutes=15)
        full = supervisor.run(live=True, now=t0, ctx=vps_ctx(85, now=t0))
        self.assertEqual({f["signature"] for f in full["findings"]}, {"vps:disk"})
        prev_last_run = supervisor.state()["last_run"]
        prev_snapshot = supervisor.state()["snapshot"]

        self._seed_thread("t-12m", "silent worker", NOW - timedelta(minutes=12), created=NOW - timedelta(minutes=30))
        self._seed_run("t-12m", "r1", "running", NOW - timedelta(minutes=30))

        with mock.patch.object(supervisor, "load_ctx", side_effect=AssertionError("must not load full ctx")):
            with mock.patch.object(supervisor.release, "_now_utc", return_value=NOW):
                code, rep1, err = cli_run("supervise", "--only", "stuck", "--live")
        self.assertEqual(code, 0, err)
        self.assertEqual([f["signature"] for f in rep1["findings"]], ["agent:t-12m:stuck"])
        self.assertEqual(rep1["findings"][0]["did"], "recorded")
        self.assertEqual(rep1["resolved"], [])

        st = supervisor.state()
        self.assertEqual(st["last_run"], prev_last_run)
        self.assertEqual(st["snapshot"], prev_snapshot)
        self.assertEqual(st["findings"]["vps:disk"]["status"], "open")
        self.assertEqual(st["findings"]["agent:t-12m:stuck"]["attempts"], 0)
        self.assertEqual(st["findings"]["agent:t-12m:stuck"]["actions_at"], [])

        # Repeated 5-min run does not re-open, does not escalate, and respects mute
        rep2 = supervisor.run(live=True, now=NOW + timedelta(minutes=5), only="stuck")
        self.assertEqual(rep2["findings"][0]["did"], "recorded")
        self.assertEqual(self.ask.call_count, 0)
        supervisor.mute("agent:t-12m:stuck", 1, now=NOW + timedelta(minutes=5))
        rep3 = supervisor.run(live=True, now=NOW + timedelta(minutes=10), only="stuck")
        self.assertEqual(rep3["findings"][0]["did"], "muted")

        # Thread recovers -> once mute expires, resolves only agent:t-12m:stuck, leaves vps:disk open
        with sqlite3.connect(self.db) as con:
            con.execute("update orchestration_v2_projection_threads set updated_at=? where thread_id=?",
                        (store.iso(NOW + timedelta(minutes=62)), "t-12m"))
        rep4 = supervisor.run(live=True, now=NOW + timedelta(minutes=66), only="stuck")
        self.assertEqual(rep4["resolved"], ["agent:t-12m:stuck"])
        self.assertEqual(supervisor.state()["findings"]["vps:disk"]["status"], "open")

        # Unknown --only check fails cleanly
        self.assertEqual(cli_run("supervise", "--only", "no-such-check")[0], 1)

    def test_stuck_and_looping_false_alarm_stays_quiet_across_5min_runs(self):
        self._seed_thread("t-silent-fa", "silent worker", NOW - timedelta(minutes=12), created=NOW - timedelta(minutes=30))
        self._seed_run("t-silent-fa", "r1", "running", NOW - timedelta(minutes=30))

        self._seed_thread("t-loop-fa", "looping worker", NOW - timedelta(minutes=1), created=NOW - timedelta(minutes=15))
        self._seed_run("t-loop-fa", "r1", "running", NOW - timedelta(minutes=15))
        for i in range(5):
            self._seed_turn_item("t-loop-fa", "r1", i + 1, "dynamic_tool", "completed",
                                 {"toolName": "Read", "input": {"path": "/a"}})

        rep1 = supervisor.run(live=True, now=NOW, only="stuck")
        self.assertEqual({f["signature"] for f in rep1["findings"]}, {"agent:t-silent-fa:stuck", "agent:t-loop-fa:looping"})
        supervisor.false_alarm("agent:t-silent-fa:stuck")
        supervisor.false_alarm("agent:t-loop-fa:looping")

        # 5 minutes later: silent thread is now 17 min silent and looping thread made a 6th identical call
        t2 = NOW + timedelta(minutes=5)
        self._seed_turn_item("t-loop-fa", "r1", 6, "dynamic_tool", "completed",
                             {"toolName": "Read", "input": {"path": "/a"}})
        rep2 = supervisor.run(live=True, now=t2, only="stuck")
        by_sig = {f["signature"]: f for f in rep2["findings"]}
        self.assertEqual(by_sig["agent:t-silent-fa:stuck"]["did"], "false alarm")
        self.assertEqual(by_sig["agent:t-loop-fa:looping"]["did"], "false alarm")

        st = supervisor.state()["findings"]
        self.assertEqual(st["agent:t-silent-fa:stuck"]["status"], "false_alarm")
        self.assertEqual(st["agent:t-silent-fa:stuck"]["action"]["silent_min"], 17)
        self.assertEqual(st["agent:t-loop-fa:looping"]["status"], "false_alarm")
        self.assertIn("(6x)", st["agent:t-loop-fa:looping"]["title"])

        # A new silent incident (later updated_at) or new looping turn reopens the false alarm
        with sqlite3.connect(self.db) as con:
            con.execute("update orchestration_v2_projection_threads set updated_at=? where thread_id=?",
                        (store.iso(t2), "t-silent-fa"))
            con.execute("update orchestration_v2_projection_threads set updated_at=? where thread_id=?",
                        (store.iso(t2 + timedelta(minutes=11)), "t-loop-fa"))
        self._seed_run("t-loop-fa", "r2", "running", t2 + timedelta(minutes=10))
        for i in range(5):
            self._seed_turn_item("t-loop-fa", "r2", 7 + i, "dynamic_tool", "completed",
                                 {"toolName": "Read", "input": {"path": "/a"}})
        rep3 = supervisor.run(live=True, now=t2 + timedelta(minutes=12), only="stuck")
        by_sig3 = {f["signature"]: f for f in rep3["findings"]}
        self.assertEqual(by_sig3["agent:t-silent-fa:stuck"]["did"], "recorded")
        self.assertEqual(by_sig3["agent:t-loop-fa:looping"]["did"], "recorded")
        self.assertEqual(supervisor.state()["findings"]["agent:t-silent-fa:stuck"]["status"], "open")
        self.assertEqual(supervisor.state()["findings"]["agent:t-loop-fa:looping"]["status"], "open")

    def test_escalate_strips_links_from_evidence_and_error(self):
        with mock.patch.object(supervisor.store, "add_ask_item", new=self.real_ask):
            title, ctx = supervisor._escalation(
                {"title": "Check [link](https://evil.example/t)", "evidence": "Saw foohttps://evil.example/e"},
                budget_hit=True,
                last_error="post failed at https://evil.example/err",
            )
            supervisor._escalate("acme-proj", title, ctx)
        it = store.inbox()["items"][-1]
        self.assertNotIn("evil.example", it["title"])
        self.assertNotIn("evil.example", it["context"])
        self.assertIn("[url]", it["context"])


if __name__ == "__main__":
    unittest.main()
