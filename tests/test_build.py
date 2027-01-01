import glob
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import board, build, cli, levels, screens, skills, sources, store, t3, tokens
from tests import datasource_env
from tests.test_instances import write_registry

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)


def run(*argv):
    assert cli.main(list(argv)) == 0, argv


class CollectTest(unittest.TestCase):
    """build.collect() on a small state with every external source mocked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        with mock.patch("sys.stdout"):
            run("product", "set", "bk", "--name", "Acme", "--repo", "o/r")
            run("project", "add", "b", "--product", "bk", "--kind", "build", "--name", "Build")
            run("project", "add", "empty", "--product", "bk", "--kind", "build", "--name", "No phases")
            run("project", "add", "lp", "--product", "bk", "--kind", "loop", "--name", "Hidden loop")
            run("project", "add", "run", "--product", "bk", "--kind", "run", "--name", "Run lane")
        store.write(store.project_rel("bk", "b"), {**store.find_project("b"), "prs": ["o/r#7"], "phases": [
            {"name": "A", "total": 4, "start": "2026-10-20", "due": "2026-10-31", "merged": 2, "inPR": 1, "blocked": 0}],
            "history": {"2026-10-22": [4, 1], "2026-10-25": [4, 2]}, "scopes": [["Before the flip", ["A"]]]})
        # a loop with a recorded run but no target: hidden, so its run must not reach the log
        store.write(store.project_rel("bk", "lp"), {**store.find_project("lp"), "baseline": 1.0, "target": None,
                                                    "exps": [["Baseline", 1.0, 1], ["x", 1.2, 1, "2026-10-26T10:00:00Z"]]})
        store.write("inbox.json", {"seq": 2, "resolved": [], "items": [
            {"id": "d1", "project": "b", "kind": "urgent", "title": "Q", "at": "2026-10-27T10:00:00Z",
             "options": [["a", "A"], ["b", "B"]], "reco": "a"},
            {"id": "d2", "project": "lp", "kind": "urgent", "title": "Lost", "at": "2026-10-27T10:00:00Z",
             "options": [["a", "A"], ["b", "B"]], "reco": "a"}]})
        agents = [{"hc": "2ABC", "product": "bk", "project": "lp", "provider": "Claude", "state": "running"}]
        files = {"/x/a.jsonl": {
            "s": 100, "m": 1.5, "p": "claude",
            "r": [[int(NOW.timestamp() * 1000) - 1000, 0, 0, 500, 0, 0, 0, 0, "m0", None, 0, None, None, 0]],
            "t": [], "mr": 0, "o": 100, "gl": 64, "gh": 1, "cs": None,
        }}
        # the token view reads the usage cache file itself: give it this fixture, never the machine's real one
        usage = os.path.join(self.tmp.name, "usage-scan-cache.json")
        with open(usage, "w") as f:
            json.dump({"version": 17, "sources": {}, "coveredSince": {}, "sessions": ["s1"],
                       "models": ["claude-sonnet-5-5"], "files": files}, f)
        os.utime(usage, (NOW.timestamp(), NOW.timestamp()))
        nowhere = os.path.join(self.tmp.name, "nowhere")
        env = mock.patch.dict(os.environ, datasource_env(nowhere, FACTORY_USAGE_CACHE=usage))
        env.start()
        self.addCleanup(env.stop)
        patches = [mock.patch.object(t3, "connect", return_value=mock.MagicMock()),
                   mock.patch.object(t3, "agents", return_value=(agents, {"2ABC": ["s1"]})),
                   mock.patch.object(t3, "unknown_statuses", return_value={"queued": 2}),
                   mock.patch.object(tokens, "load", return_value=({"sessions": ["s1"], "models": ["claude-sonnet-5-5"], "files": files}, NOW)),
                   mock.patch.object(sources, "prs_for", return_value={"o/r#7": ["T", "pass", "Open"]}),
                   mock.patch.object(skills, "collect", return_value=([], [], 0.001)),
                   mock.patch.object(sources, "run_lane", return_value=([[1, 0]] * 14, [])),
                   mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}),
                   mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], []))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_collect(self):
        d = build.collect(NOW)
        # a build with no phases yet is drawn ("no plan yet"); the loop with no target stays hidden
        self.assertEqual(sorted(p["id"] for p in d["projects"]), ["b", "empty", "run"])
        self.assertEqual(next(p for p in d["projects"] if p["id"] == "empty")["phases"], [])
        self.assertTrue(any(w.startswith("lp: no baseline or target") for w in d["warnings"]))
        self.assertTrue(any("inbox d2" in w for w in d["warnings"]))
        self.assertTrue(any("'queued' is unknown (2 run(s))" in w for w in d["warnings"]))
        b = next(p for p in d["projects"] if p["id"] == "b")
        # 10-20 .. 10-27: nothing recorded before the first snapshot, then carried forward
        self.assertEqual(b["series"], [[4, 0], [4, 0], [4, 1], [4, 1], [4, 1], [4, 2], [4, 2], [4, 2]])
        self.assertEqual(b["scopes"], [["Whole project", [0]], ["Before the flip", [0]]])
        self.assertEqual(b["phases"], [["A", 2, 4, "2026-10-20", "2026-10-31", 1, 0]])
        self.assertEqual([lv["id"] for lv in d["levers"]], ["d1"])
        self.assertEqual(d["levers"][0]["target"], "no session")
        self.assertEqual(d["log"], [])
        self.assertEqual(d["agents"][0]["project"], None)   # its project is not on the page
        self.assertEqual(d["agents"][0]["tokens"], 500)
        self.assertEqual(d["prs"], {"o/r#7": ["T", "pass", "Open"]})
        self.assertIn("projectCosts", d)
        self.assertIn("prCosts", d)
        self.assertIn("summary", d["prCosts"])
        self.assertEqual(d["prCosts"]["summary"]["window"], "30d")
        self.assertIn("projects", d["prCosts"])
        self.assertIn("rows", d["prCosts"])
        self.assertIn("effort", d)
        self.assertEqual(d["effort"]["pool"], 12)
        self.assertIn("summary", d["projectCosts"])
        self.assertIn("projects", d["projectCosts"])
        self.assertIsNone(d["t3"])

    def test_t3_config_null_vs_set_and_not_in_public_data(self):
        from factory import config
        env_file = os.path.join(self.tmp.name, "environment-id")
        db_file = os.path.join(self.tmp.name, "statev2-t3.sqlite")

        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_file}):
            # No T3 at all -> None, and no warning (factory without T3 installed)
            d_none = build.collect(NOW)
            self.assertIsNone(d_none["t3"])
            self.assertFalse(any("environment id" in w for w in d_none["warnings"]))

            # T3 db present but no environment id -> None, with a warning naming it
            open(db_file, "w").close()
            d_noenv = build.collect(NOW)
            self.assertIsNone(d_noenv["t3"])
            self.assertTrue(any("environment id" in w for w in d_noenv["warnings"]))

            # Environment id and no t3.url -> T3's hosted link page by default
            with open(env_file, "w", encoding="utf-8") as f:
                f.write("env-1234\n")
            with mock.patch.object(build.t3, "closed_threads", return_value=[]):
                self.assertEqual(build.collect(NOW)["t3"]["url"], "https://app.t3.codes")

            # Both set -> dict with stripped URL and env, and NOT in public feed
            config.set_value("t3.url", "https://t3.example.com/")
            config.set_value("office.publicProducts", '["bk"]', as_json=True)
            config.set_value("office.hiddenProjects", '[]', as_json=True)
            with mock.patch.object(build.t3, "closed_threads", return_value=["thr-x"]) as closed:
                d = build.collect(NOW)
            self.assertEqual(d["t3"], {"url": "https://t3.example.com", "env": "env-1234", "closed": ["thr-x"]})
            self.assertEqual(list(build._thread_ids({"levers": [{"thread": "a"}, {"thread": None}],
                                                     "x": {"rows": [{"parentThread": "b", "thread": "c"}]}})),
                             ["a", "b", "c"])
            closed.assert_called_once()
            with mock.patch.object(build.t3, "closed_threads", side_effect=OSError("db gone")):
                d_err = build.collect(NOW)
            self.assertEqual(d_err["t3"]["closed"], [])
            self.assertTrue(any("closed sessions" in w for w in d_err["warnings"]))

            pub_in = build.public_view(d)
            self.assertNotIn("t3", pub_in)
            self.assertNotIn("prCosts", pub_in)
            self.assertNotIn("control", pub_in)
            self.assertIn("control", d)
            self.assertIn("counts", d["control"])
            self.assertIn("queue", d["control"])

            build.render(d)
            pub_out = store.read(os.path.join("site-public", "office-public.json"), {})
            self.assertNotIn("t3", pub_out)
            self.assertNotIn("prCosts", pub_out)
            self.assertNotIn("t3.example.com", json.dumps(pub_out))
            self.assertNotIn("env-1234", json.dumps(pub_out))

            office_out = store.read(os.path.join("site", "office.json"), {})
            self.assertNotIn("t3", office_out)

            # Invalid t3.url warns and falls back to None instead of crashing build
            config.set_value("t3.url", "ftp://bad.example.com")
            d_bad = build.collect(NOW)
            self.assertIsNone(d_bad["t3"])
            self.assertTrue(any("t3.url:" in w for w in d_bad["warnings"]))

    def test_collect_mocks_thread_handles_without_reading_t3_db(self):
        with mock.patch.object(t3, "thread_handles", return_value={"thread-custom": "1ABC"}) as mock_th:
            store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
                {"id": "d1", "project": "b", "kind": "urgent", "title": "Q", "at": "2026-10-27T10:00:00Z",
                 "options": [["a", "A"]], "thread": "thread-custom"}
            ]})
            d = build.collect(NOW)
            mock_th.assert_called_once()
            lv = next(l for l in d["levers"] if l["id"] == "d1")
            self.assertEqual(lv["target"], "1ABC")

    def test_collect_includes_digest_block(self):
        d = build.collect(NOW)
        self.assertIn("digest", d)
        self.assertIn("enabled", d["digest"])
        self.assertIn("daily_cap_usd", d["digest"])
        self.assertIn("spend_today", d["digest"])
        self.assertIn("at", d["digest"])
        self.assertIn("result", d["digest"])
        self.assertIn("error", d["digest"])
        page_path = build.render(d)
        with open(page_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("Support digest", content)

    def test_a_lever_says_whether_it_was_filed_for_the_pm(self):
        box = store.inbox()
        box["items"].append({"id": "a3", "project": "b", "kind": "action", "title": "Date?", "for_pm": True,
                             "at": "2026-10-27T10:00:00Z", "options": [["a", "A"], ["b", "B"]]})
        store.write("inbox.json", box)
        self.assertEqual({lv["id"]: lv["for_pm"] for lv in build.collect(NOW)["levers"]}, {"d1": False, "a3": True})

    def test_collect_includes_uptime_and_warns_on_error(self):
        d = build.collect(NOW)
        self.assertEqual(d["uptime"], {"configured": False, "error": None, "groups": [], "alerts": [], "dispatchAfter": 10})

        with mock.patch("factory.uptime.status", return_value={"configured": True, "error": "timeout", "groups": []}):
            d2 = build.collect(NOW)
        self.assertEqual(d2["uptime"]["error"], "timeout")
        self.assertEqual(d2["uptime"]["dispatchAfter"], 10)
        self.assertTrue(any("uptime: timeout" in w for w in d2["warnings"]))

    def test_agents_down_fallback(self):
        saved_rows = [{"hc": "1SAV", "who": "Builder", "provider": "Claude", "model": "opus",
                       "via": "T3 thread", "product": "bk", "project": "b", "state": "failed",
                       "t3Status": "failed", "since": "2026-10-26T12:00:00Z", "tokens": None,
                       "task": "Task A", "thread": "t-saved", "parent": None, "reason": "quota",
                       "raw": "Quota exceeded", "resetAt": "2026-11-01T00:00:00Z"}]
        saved_rates = [{"provider": "Claude", "model": "opus", "runs": 10, "ok": 80}]
        store.write("agents-last.json", {"rows": saved_rows, "rates": saved_rates, "readAt": "2026-10-26T12:00:00Z"})

        with mock.patch.object(t3, "connect", side_effect=sqlite3.OperationalError("disk I/O error")):
            d = build.collect(NOW)

        self.assertIsNotNone(d)
        self.assertEqual(d["agentRates"], saved_rates)
        self.assertEqual(d["agentsDown"], {"error": "disk I/O error", "at": "2026-10-26T12:00:00Z"})
        self.assertEqual(len(d["agents"]), 1)
        self.assertEqual(d["agents"][0]["hc"], "1SAV")
        self.assertTrue(any("T3 unreadable (disk I/O error)" in w for w in d["warnings"]))
        self.assertEqual(d["agents"][0]["state"], "unknown")  # never claimed as failed while T3 is not read

    def test_a_good_read_is_saved_and_shown_when_the_schema_breaks(self):
        build.collect(NOW)
        saved = store.read("agents-last.json", {})
        self.assertEqual([r["hc"] for r in saved["rows"]], ["2ABC"])
        self.assertEqual(saved["sessions"], {"2ABC": ["s1"]})
        with mock.patch.object(t3, "connect", side_effect=t3.T3SchemaError("missing column run_id")):
            d = build.collect(NOW)
        self.assertEqual([(a["hc"], a["state"]) for a in d["agents"]], [("2ABC", "unknown")])
        self.assertEqual(d["agentsDown"]["at"], store.iso(NOW))
        self.assertFalse([w for w in d["warnings"] if "is unknown" in w])  # no false unknown-status warning

    def test_a_build_that_could_not_read_t3_logs_no_status_change(self):
        for down, calls in (({"error": "x", "at": None}, 0), (None, 1)):
            data = {"written": True, "agentsDown": down, "agents": [], "builtAt": "2026-10-27T14:00:00Z"}
            with mock.patch.object(build, "collect", return_value=data), mock.patch.object(build, "render", return_value="p"), \
                 mock.patch.object(build, "agent_events") as ev:
                build.build(NOW)
            self.assertEqual(ev.call_count, calls)

    def test_a_failed_save_never_hides_a_good_read(self):
        write = store.write
        def refuse(rel, data):
            if rel == "agents-last.json":
                raise OSError("disk full")
            return write(rel, data)
        with mock.patch.object(store, "write", side_effect=refuse):
            d = build.collect(NOW)
        self.assertIsNone(d["agentsDown"])
        self.assertEqual(d["agents"][0]["state"], "running")
        self.assertTrue(any("agents-last.json not saved: disk full" in w for w in d["warnings"]))


class ThreadCollisionTest(unittest.TestCase):
    """Archived and live threads sharing a hash prefix must not misattribute lever targets."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_archived_live_prefix_collision_lever_target(self):
        # Repro: archived t27 + live t78 sharing prefix 7cf
        # Agents tab assigns 17CF to t78 (t27 is archived).
        # Lever targets must match the Agents tab (17CF for t78, 'no session' for archived t27).
        with mock.patch("sys.stdout"):
            cli.main(["product", "set", "bk", "--name", "Acme", "--repo", "o/r", "--workspace", "/w/acme-monorepo"])
            cli.main(["project", "add", "b", "--product", "bk", "--kind", "build", "--name", "Build"])

        store.write(store.project_rel("bk", "b"), {**store.find_project("b"), "prs": ["o/r#7"], "phases": [
            {"name": "A", "total": 4, "start": "2026-10-20", "due": "2026-10-31", "merged": 2, "inPR": 1, "blocked": 0}]})

        now = datetime(2026, 10, 27, 12, 5, tzinfo=timezone.utc)

        db_path = os.path.join(self.tmp.name, "statev2_collision.sqlite")
        con = sqlite3.connect(db_path)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.executemany("insert into projection_projects values (?,?,?)",
                        [("p1", "/w/acme-monorepo", None)])

        def thread(tid, pid, title, created, archived=None):
            payload = {"lineage": {"rootThreadId": tid}}
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        (tid, pid, title, created, created, archived, None, json.dumps(payload)))

        def runrow(tid, status, req):
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        (tid, f"run-{tid}-{req}", status, req, None, json.dumps({"modelSelection": {"model": "m"}}), "claudeAgent"))

        thread("t27", "p1", "Old thread", "2026-10-27T10:00:00Z", archived="2026-10-27T11:00:00Z")
        runrow("t27", "running", "2026-10-27T10:00:00Z")
        thread("t78", "p1", "Live thread", "2026-10-27T12:00:00Z")
        runrow("t78", "running", "2026-10-27T12:00:00Z")
        con.commit()
        con.close()

        store.write("inbox.json", {"seq": 1, "resolved": [], "items": [
            {"id": "d1", "project": "b", "kind": "urgent", "title": "Live item", "at": "2026-10-27T10:00:00Z",
             "options": [["a", "A"]], "thread": "t78"},
            {"id": "d2", "project": "b", "kind": "urgent", "title": "Archived item", "at": "2026-10-27T10:00:00Z",
             "options": [["a", "A"]], "thread": "t27"},
        ]})

        nowhere = os.path.join(self.tmp.name, "nowhere")
        with mock.patch.dict(os.environ, datasource_env(nowhere, FACTORY_T3_DB=db_path)), \
                mock.patch.object(sources, "prs_for", return_value={}), \
                mock.patch.object(sources, "run_lane", return_value=([[0, 0]] * 14, [])), \
                mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
                mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}), \
                mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], [])):  # never gh or real transcripts
            d = build.collect(now)
            # Agents tab has t78 with 17CF
            self.assertEqual([(a["thread"], a["hc"]) for a in d["agents"]], [("t78", "17CF")])
            # Levers: d1 for live thread t78 matches Agents tab 17CF
            lv1 = next(l for l in d["levers"] if l["id"] == "d1")
            self.assertEqual(lv1["target"], "17CF")
            # d2 for archived thread t27 has no live session
            lv2 = next(l for l in d["levers"] if l["id"] == "d2")
            self.assertEqual(lv2["target"], "no session")


class TwoInstanceTest(unittest.TestCase):
    """Case c1: each instance's page holds only its own data. One machine, one T3 database, two homes: `main` (the
    machine home) and `acme-studio`. Acme's product watches the parent folder of every workspace, so T3 hands its
    build every thread on the machine, and the build must keep only the ones linked to Acme's own projects."""
    THREADS = {  # thread: (workspace, linked project, native session)
        "t-main": ("/w/main", "main-proj", "s-main"),
        "t-free": ("/w/main", None, "s-free"),
        "t-op": ("/w/main", None, "s-op"),  # instance #1's, with a title that Acme's product key and match text would claim
        "t-acme": ("/w/acme", "acme-proj", "s-acme")}

    TITLES = {"t-op": "factory/feat/billing MARK-op-secret"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.homes = {"main": root, "acme-studio": os.path.join(root, "instances", "acme-studio")}
        write_registry(root)
        for iid, (home, ws) in enumerate(zip(self.homes.values(), ("/w/main", "/w"))):
            tag = "main" if iid == 0 else "acme"
            with store.bind(home), mock.patch("sys.stdout"):
                store.mkdir(home)
                run("product", "set", f"{tag}-prod", "--name", f"MARK-{tag}-product", "--repo", f"o/{tag}", "--workspace", ws)
                run("project", "add", f"{tag}-proj", "--product", f"{tag}-prod", "--kind", "build", "--name", f"MARK-{tag}-project")
                if tag == "acme":  # a match text that instance #1's thread title also contains
                    run("project", "set", "acme-proj", "--match", "feat")
                store.write("inbox.json", {"seq": 2, "items": [
                    {"id": f"{tag}-d1", "project": f"{tag}-proj", "kind": "urgent", "title": f"MARK-{tag}-item", "at": "2026-10-27T10:00:00Z",
                     "options": [["a", "A"], ["b", "B"]], "reco": "a"}],
                    "resolved": [{"id": f"{tag}-d0", "project": f"{tag}-proj", "kind": "urgent", "title": f"MARK-{tag}-decision",
                                  "options": [["a", "A"]], "resolvedAt": "2026-10-26T10:00:00Z", "answer": {"choice": "a", "at": "2026-10-26T10:00:00Z"}}]})
                levels.set_level(levels.ACTION_IDS[iid], "off", product=f"{tag}-prod", by="owner")
        for tid, (_, pid, _) in self.THREADS.items():  # each home links its own threads
            if pid:
                with store.bind(self.homes["main" if pid.startswith("main") else "acme-studio"]):
                    store.set_thread_link(tid, pid)
        self.db = os.path.join(root, "statev2.sqlite")
        con = sqlite3.connect(self.db)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        for pid, ws in (("w-main", "/w/main"), ("w-acme", "/w/acme")):
            con.execute("insert into projection_projects values (?,?,?)", (pid, ws, None))
        for tid, (ws, _, sid) in self.THREADS.items():
            con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                        (tid, "w-main" if ws == "/w/main" else "w-acme", self.TITLES.get(tid, f"MARK-{tid}-title"), "2026-10-27T11:00:00Z",
                         "2026-10-27T11:30:00Z", None, None, json.dumps({"lineage": {"rootThreadId": tid}})))
            con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                        (tid, f"run-{tid}", "running", "2026-10-27T11:00:00Z", None, "{}", "claudeAgent"))
            con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                        (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": sid}})))
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",  # an earlier, finished run of instance #1's thread
                    ("t-op", "run-t-op-done", "completed", "2026-10-27T09:00:00Z", "2026-10-27T10:00:00Z",
                     json.dumps({"modelSelection": {"model": "MARK-op-model"}}), "claudeAgent"))
        con.commit()
        con.close()
        self.events = [{"provider": "Claude", "session_id": sid, "time": NOW.timestamp() - 600, "model": "claude-sonnet-5-5",
                        "input": 100, "output": 50, "cache_read": 0, "cache_write": 0, "total": 150, "cost": 1.0}
                       for sid in ("s-main", "s-free", "s-op", "s-acme", "s-other-machine-user")]
        nowhere = os.path.join(root, "nowhere")
        os.makedirs(os.path.join(nowhere, "claude-skills", "machine-skill"))  # the machine's own skills and quota accounts
        with open(os.path.join(nowhere, "claude-skills", "machine-skill", "SKILL.md"), "w") as f:
            f.write("---\nname: machine-skill\ndescription: MARK-machine-skill used on this machine\n---\nbody\n")
        os.makedirs(os.path.join(nowhere, "t3-caches"))
        with open(os.path.join(nowhere, "t3-caches", "machine-account.json"), "w") as f:
            json.dump({"instanceId": "machine-account", "displayName": "MARK-machine-account", "driver": "antigravity",
                       "usageLimits": {"checkedAt": store.iso(datetime.now(timezone.utc)), "windows": [
                           {"label": "Gemini · Weekly", "usedPercent": 10.0}]}}, f)
        patches = [mock.patch.dict(os.environ, {"FACTORY_HOME": root, **datasource_env(
                       nowhere, FACTORY_T3_DB=self.db, FACTORY_CLAUDE_SKILLS=os.path.join(nowhere, "claude-skills"))}),
                   mock.patch.object(tokens, "load_events", side_effect=lambda *a, **k: (list(self.events), NOW)),
                   mock.patch.object(sources, "prs_for", return_value={}),
                   mock.patch.object(sources, "run_lane", return_value=([[0, 0]] * 14, [])),
                   mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}),
                   mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], []))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def page(self, iid):
        with store.bind(self.homes[iid]):
            return build.collect(NOW)

    def test_c1_the_two_pages_share_no_data(self):
        main, acme = self.page("main"), self.page("acme-studio")
        for key in ("products", "answers"):
            self.assertFalse(set(main[key]) & set(acme[key]), key)
        for key, ident in (("projects", "id"), ("levers", "id"), ("log", "text"), ("agents", "thread")):
            self.assertFalse({r[ident] for r in main[key]} & {r[ident] for r in acme[key]}, key)
            self.assertTrue(main[key] and acme[key], f"{key}: both pages have rows to compare")
        self.assertFalse(set(main["levels"]["overrides"]["products"]) & set(acme["levels"]["overrides"]["products"]))
        # nothing of the other instance's own data anywhere in a page; instance #1 may still list the machine's threads
        for data, other in ((main, "acme"), (acme, "main")):
            for needle in (f"MARK-{other}-", f"{other}-prod", f"{other}-proj", f"{other}-d"):
                self.assertNotIn(needle, json.dumps(data))
        for needle in ("t-main", "t-free", "t-op", "MARK-op-secret", "s-main", "s-free", "s-op", "s-other-machine-user",
                       "machine-skill", "MARK-machine-account", "MARK-op-model"):  # the machine's: instance #1 only
            self.assertNotIn(needle, json.dumps(acme))
        self.assertIn("MARK-op-model", json.dumps(main["agentRates"]))
        self.assertEqual(acme["agentRates"], [])
        self.assertIn("MARK-machine-skill", json.dumps(main))  # the fixtures are real: instance #1 does show them
        self.assertIn("MARK-machine-account", json.dumps(main["accountBudgets"]))

    def test_an_added_instance_keeps_only_threads_linked_to_its_projects(self):
        main, acme = self.page("main"), self.page("acme-studio")
        self.assertEqual(sorted(a["thread"] for a in acme["agents"]), ["t-acme"])
        self.assertEqual(sorted(a["thread"] for a in main["agents"]), ["t-free", "t-main", "t-op"])  # no project: instance #1 only
        self.assertEqual([a["hc"] for a in acme["agentTokens"] if a["tot"]], [acme["agents"][0]["hc"]])  # one metered row, no stranger's session
        self.assertEqual(acme["tokenHistory"]["24h"]["claude"], 150)  # the bars and totals count Acme's one session
        self.assertEqual(main["tokenHistory"]["24h"]["claude"], 750)  # instance #1 still counts the whole machine
        self.assertEqual({r["id"] for r in acme["projectCosts"]["projects"]}, {"acme-proj"})
        self.assertIsNone(acme["control"])  # the fill queue and accounts are the machine's
        stranger = [a for a in main["agentTokens"] if a["who"].startswith("Session ")]
        self.assertEqual(len(stranger), 1)  # instance #1 still lists a session T3 does not know

    def test_an_added_instances_home_holds_none_of_the_machines_data(self):
        """The page is filtered, and so are the files the build keeps beside it (agents-last.json): every file in
        Acme's home is scanned for what belongs to instance #1 and to the machine."""
        self.page("main"), self.page("acme-studio")
        last = json.load(open(os.path.join(self.homes["acme-studio"], "agents-last.json")))
        self.assertEqual(sorted(r["thread"] for r in last["rows"]), ["t-acme"])
        self.assertEqual(sorted(last["hcs"]), ["t-acme"])  # the handles of its own threads, not the machine's
        seen = 0
        for dirpath, _, files in os.walk(self.homes["acme-studio"]):
            for name in files:
                seen += 1
                text = open(os.path.join(dirpath, name), errors="replace").read()
                for needle in ("t-main", "t-free", "t-op", "MARK-op-secret", "s-main", "s-free", "s-op", "s-other-machine-user",
                               "MARK-machine-account", "MARK-op-model", "MARK-main-"):
                    self.assertNotIn(needle, text, f"{needle} in {name}")
        self.assertGreater(seen, 5)
        main_last = json.load(open(os.path.join(self.homes["main"], "agents-last.json")))
        self.assertIn("t-op", main_last["hcs"])  # the control: instance #1 keeps the machine's handles

    def test_a_thread_is_an_added_instances_only_through_a_link(self):
        """Acme's `match` text, product workspace and product key all fit instance #1's unlinked thread t-op, and
        Acme's owner controls all three. None of them gives Acme the thread: not the page, not autopilot, not send-to."""
        from factory import autopilot, serve
        orig = t3.agents
        with mock.patch.object(t3, "agents", side_effect=lambda p, pr, now=None, **k: orig(p, pr, NOW, **k)):
            with store.bind(self.homes["acme-studio"]):
                self.assertEqual(serve.live_agent_threads(), {"t-acme"})  # the send-to check
                _, lines = autopilot.run(dry=True, now=NOW)
                self.assertNotIn("enrol", lines)  # autopilot does nothing on an added instance (see its own tests)
                self.assertNotIn("t-op", lines)
                self.assertEqual(sorted(autopilot.agent_rows(store.products(), store.projects(), NOW)), ["t-acme"])
            with store.bind(self.homes["main"]):
                self.assertEqual(serve.live_agent_threads(), {"t-main", "t-free", "t-op"})  # instance #1 keeps the machine
                self.assertIn("t-op", autopilot.agent_rows(store.products(), store.projects(), NOW))
        with mock.patch.dict(os.environ, store.instance_env("acme-studio")):  # the same on a CLI run on Acme's home
            self.assertEqual(t3.thread_project("t-op", {"pid": "w-main", "title": self.TITLES["t-op"], "payload": {}},
                                               {}, {"w-main": "/w/main"}, store.products(), store.projects(), {}), None)

    def test_focus_counts_nothing_of_the_machine_on_an_added_instance(self):
        """Focus's "unblocks" for an item that names the machine's thread or the machine's PR: 0 on Acme's page, and it
        reads neither T3 nor gh (it works on the rows the build already holds)."""
        project = lambda pid, prs: {"id": pid, "closedAt": None, "parked": False, "prs": prs, "phases": []}
        item = lambda pid, thread, text: {"id": "x", "project": pid, "thread": thread, "title": "Ship it?", "short": "", "context": text}
        machine = [{"thread": "t-op", "hc": "AAAA", "state": "waiting", "project": None}]  # instance #1's, linked to no project
        own = [{"thread": "t-acme", "hc": "BBBB", "state": "waiting", "project": "acme-proj"}]
        prs = {"o/main#5": ["Machine PR", "pass", "Open"], "o/acme#7": ["Acme PR", "pass", "Open"]}
        boom = AssertionError("Focus read the machine")
        with mock.patch.object(t3, "connect", side_effect=boom), mock.patch.object(sources, "prs_for", side_effect=boom):
            with store.bind(self.homes["acme-studio"]):
                got = build.focus_data(item("acme-proj", "t-op", "https://github.com/o/main/pull/5"), machine + own, [project("acme-proj", ["o/acme#7"])], prs)
                self.assertEqual(got["unblocks"], {"agents": 0, "projects": 0, "prs": 0})
                mine = build.focus_data(item("acme-proj", "t-acme", "https://github.com/o/main/pull/5 and #7"), machine + own, [project("acme-proj", ["o/acme#7"])], prs)
                self.assertEqual(mine["unblocks"], {"agents": 1, "projects": 0, "prs": 1})  # its own thread and its own PR still count
            with store.bind(self.homes["main"]):  # the control: instance #1 counts the machine's
                got = build.focus_data(item("main-proj", "t-op", "https://github.com/o/main/pull/5"), machine, [project("main-proj", [])], prs)
                self.assertEqual(got["unblocks"], {"agents": 1, "projects": 0, "prs": 1})

    def test_a_cli_run_on_an_added_instance_filters_too(self):
        """`factory --instance acme-studio build` runs on Acme's home, with the machine home beside it."""
        env = store.instance_env("acme-studio")
        self.assertEqual(env, {"FACTORY_HOME": self.homes["acme-studio"], "FACTORY_MACHINE_HOME": self.homes["main"], "FACTORY_BOUND_INSTANCE": "acme-studio"})
        self.assertEqual(store.instance_env("main"), {"FACTORY_HOME": self.homes["main"], "FACTORY_MACHINE_HOME": self.homes["main"], "FACTORY_BOUND_INSTANCE": "main"})
        with mock.patch.dict(os.environ, env):
            self.assertEqual(sorted(a["thread"] for a in build.collect(NOW)["agents"]), ["t-acme"])


class SeriesTest(unittest.TestCase):
    def test_not_started_build_keeps_todays_merges(self):
        p = {"phases": [{"start": "2026-11-10"}], "history": {"2026-10-27": [5, 2]}}
        self.assertEqual(build.manual_series(p, NOW.date()), [[5, 2]])  # today, before the first phase


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        self.data = {
            "builtAt": "2026-10-27T12:00:00Z",
            "products": {}, "projects": [], "agents": [], "tokens": {},
            "levers": [], "answers": {}, "prs": {}, "log": [], "provColors": {},
            "warnings": []
        }

    def test_naive_built_at_stamp_does_not_crash(self):
        store.write_text(os.path.join("site", "built-at"), "2026-10-27T11:00:00\n")
        out = build.render(self.data)
        self.assertTrue(self.data["written"])

    def test_unparsable_built_at_stamp_warns(self):
        store.write_text(os.path.join("site", "built-at"), "invalid-stamp\n")
        build.render(self.data)
        self.assertTrue(any("unparsable" in w for w in self.data["warnings"]))

    def test_stamp_written_before_page(self):
        store.write_text(".public-salt", "0" * 64 + "\n")
        written = []
        with mock.patch("factory.store.write_text", side_effect=lambda rel, *args, **kwargs: written.append(rel)):
            build.render(self.data)
        self.assertEqual(
            written,
            [
                os.path.join("site", "built-at"),
                os.path.join("site", "factory.html"),
                os.path.join("site", "office.json"),
                os.path.join("site-public", "office-public.json"),
            ],
        )


class SubagentBuildAndClosedMsgTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        with mock.patch("sys.stdout"):
            run("product", "set", "bk", "--name", "Acme", "--repo", "o/r")
            run("project", "add", "b", "--product", "bk", "--kind", "build", "--name", "Build")

    def test_subagent_can_receive_false_and_parent_hint_in_data(self):
        agents = [
            {"hc": "1A01", "who": "Thread", "thread": "thread-1", "product": "bk", "project": "b", "provider": "Claude", "state": "running"},
            {"hc": "2B02", "who": "Delegate", "thread": "thread:delegated-task:2", "product": "bk", "project": "b", "provider": "Claude", "state": "done"},
            {"hc": "3C03", "who": "Subagent", "thread": "thread:provider:claudeAgent:3", "product": "bk", "project": "b", "provider": "Claude", "state": "running", "parent": "1A01"},
            {"hc": "3D04", "who": "Subagent", "thread": "thread:provider:claudeAgent:4", "product": "bk", "project": "b", "provider": "Claude", "state": "running", "parent": None},
            {"hc": "4E05", "who": "Extra", "thread": None, "product": "bk", "project": "b", "provider": "Claude", "state": "running"},
        ]
        patches = [
            mock.patch.object(t3, "connect", return_value=mock.MagicMock()),
            mock.patch.object(t3, "agents", return_value=(agents, {})),
            mock.patch.object(t3, "thread_attribution_map", return_value=({}, {})),
            mock.patch.object(t3, "unknown_statuses", return_value={}),
            mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, NOW)),
            mock.patch.object(sources, "prs_for", return_value={}),
            mock.patch.object(skills, "collect", return_value=([], [], 0.001)),
            mock.patch.object(sources, "run_lane", return_value=([], [])),
            mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}),
            mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], [])),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        d = build.collect(NOW)
        agent_by_hc = {a["hc"]: a for a in d["agents"]}

        # 1A01 (Thread) and 2B02 (Delegate) can receive messages
        self.assertTrue(agent_by_hc["1A01"]["canReceive"])
        self.assertTrue(agent_by_hc["2B02"]["canReceive"])

        # Role 3 subagents have canReceive=False
        self.assertFalse(agent_by_hc["3C03"]["canReceive"])
        self.assertFalse(agent_by_hc["3D04"]["canReceive"])

        # Non-T3 agent has canReceive=False
        self.assertFalse(agent_by_hc["4E05"]["canReceive"])

        # Parent hint data present in DATA
        self.assertEqual(agent_by_hc["3C03"]["parent"], "1A01")
        self.assertEqual(agent_by_hc["3C03"]["disabledHint"], "subagent: message its parent 1A01")

        self.assertIsNone(agent_by_hc["3D04"]["parent"])
        self.assertEqual(agent_by_hc["3D04"]["disabledHint"], "subagent: message its parent")

        self.assertEqual(agent_by_hc["4E05"]["disabledHint"], "not in T3: no way to deliver")

    def test_built_page_closed_msg_wording(self):
        # Test closedMsg wording via executing the built page in node (no string-matching of JS source)
        data = {
            "builtAt": "2026-10-27T12:00:00Z",
            "products": {"bk": {"name": "Acme"}}, "projects": [], "agents": [], "tokens": {},
            "levers": [], "answers": {}, "prs": {}, "log": [], "provColors": {},
            "warnings": []
        }
        path = build.render(data)
        node_script = f'''
const fs = require("fs");
const html = fs.readFileSync("{path}", "utf8");
const scriptMatch = html.match(/<script>([\\s\\S]*?)<\\/script>/);
const vm = require("vm");
const dummy = {{ addEventListener: () => {{}}, querySelector: () => dummy, querySelectorAll: () => [], dataset: {{}}, style: {{}}, classList: {{ add: () => {{}}, remove: () => {{}} }} }};
const ctx = vm.createContext({{
  URLSearchParams, Date, String, Boolean, isNaN, Math, Object, Array, RegExp, JSON,
  setInterval: () => {{}}, setTimeout: () => {{}}, clearInterval: () => {{}}, clearTimeout: () => {{}},
  fetch: () => new Promise(() => {{}}),
  document: {{ addEventListener: () => {{}}, querySelector: () => dummy, querySelectorAll: () => [], getElementById: () => dummy }},
  window: {{ addEventListener: () => {{}} }},
  addEventListener: () => {{}},
  scrollTo: () => {{}},
  confirm: () => true,
  location: {{ hash: '', search: '', reload: () => {{}} }},
  navigator: {{ platform: 'MacIntel' }},
  console: console,
}});
vm.runInContext(scriptMatch[1], ctx);
const res = {{
  withTimeKept: ctx.closedMsg({{ resolvedAt: "2026-10-30T10:00:00Z" }}, true),
  noTimeKept: ctx.closedMsg({{}}, true),
  withAnsweredKept: ctx.closedMsg({{ answeredAt: "2026-10-30T10:00:00Z" }}, true),
  withTimeNotKept: ctx.closedMsg({{ resolvedAt: "2026-10-30T10:00:00Z" }}, false),
  noTimeNotKept: ctx.closedMsg({{}}, false),
}};
process.stdout.write(JSON.stringify(res));
'''
        out = subprocess.check_output(["node", "-e", node_script], text=True)
        res = json.loads(out)
        self.assertEqual(res["withTimeKept"], "Already handled by the agent (closed at 10:00 UTC). Your draft is kept; saving will not change anything.")
        self.assertEqual(res["noTimeKept"], "Already handled by the agent. Your draft is kept; saving will not change anything.")
        self.assertEqual(res["withAnsweredKept"], "Already handled by the agent (the answer was applied at 10:00 UTC). Your draft is kept; saving will not change anything.")
        self.assertEqual(res["withTimeNotKept"], "Already handled by the agent (closed at 10:00 UTC).")
        self.assertEqual(res["noTimeNotKept"], "Already handled by the agent.")

    def test_built_page_open_in_t3_rendering(self):
        # Execute the built page JS in node to verify the T3 link states and the unset hint
        base = {
            "builtAt": "2026-10-27T12:00:00Z",
            "products": {"bk": {"name": "Acme"}},
            "projects": [{"id": "b", "product": "bk", "kind": "build", "name": "Build",
                          "phases": [["A", 1, 2, "2026-10-20", "2026-10-31", 0, 0]],
                          "scopes": [["Whole project", [0]]], "series": [[2, 1]], "prs": [], "next": [], "updates": []}],
            "agents": [
                {"hc": "1A01", "who": "Thread", "provider": "Claude", "model": "sonnet", "via": "T3 thread",
                 "product": "bk", "project": "b", "state": "running", "since": "2026-10-27T11:50:00Z",
                 "tokens": 100, "task": "Build A", "thread": "thr-live", "canReceive": True},
                {"hc": "3C03", "who": "Subagent", "provider": "Claude", "model": "sonnet", "via": "T3 subagent",
                 "product": "bk", "project": "b", "state": "running", "since": "2026-10-27T11:55:00Z",
                 "tokens": None, "task": "Sub A", "thread": "thr-sub", "parent": "1A01", "canReceive": False},
                {"hc": "4CLI", "who": "Extra", "provider": "Claude", "model": "sonnet", "via": "factory CLI",
                 "product": "bk", "project": "b", "state": "running", "since": "2026-10-27T11:55:00Z",
                 "tokens": None, "task": "CLI task", "thread": None, "canReceive": False},
            ],
            "assign": {"dispatcher": "offline", "fix": "", "providers": [], "free": [], "pending": {}},
            "tokens": {"window": "24 h"},
            "tokenHistory": {"24h": {"tot": 100, "input": 100, "output": 0, "cache": 0, "cache_write": 0, "cost": None,
                                     "byProvider": {"Claude": 100}, "bars": [{"label": "12h", "total": 100, "providers": {"Claude": 100}}],
                                     "agents": [
                                         {"hc": "1A01", "who": "Thread", "provider": "Claude", "model": "sonnet", "project": "b",
                                          "thread": "thr-live", "input": 100, "output": 0, "cache": 0, "cache_write": 0, "tot": 100, "cost": None, "unmetered": False},
                                         {"hc": "3C03", "who": "Subagent", "provider": "Claude", "model": "sonnet", "project": "b",
                                          "thread": "thr-sub", "parent": "1A01", "parentThread": "thr-live",
                                          "input": None, "output": None, "cache": None, "cache_write": None, "tot": None, "cost": None, "unmetered": True},
                                     ]},
                             "sourcesLoaded": True},
            "autopilot": {"paused": False, "daily_cap": 12, "next_run": "12:30", "last_nudged": 0, "last_skipped": 0,
                          "projects": [{"project": "b", "thread": "thr-gone", "goal": "Ship it", "every_hours": 3,
                                        "enabled": True, "max_per_day": 4, "workers": 1, "workersRunning": 0,
                                        "state": "gone", "stateLabel": "Thread gone", "goal_status": "set",
                                        "nudge": "gone", "history": [], "waitingOn": [], "events": {"ci": False, "merged": False, "review": False},
                                        "held": [], "nudged_today": 0}],
                          "sessions": []},
            "levers": [
                {"id": "d1", "project": "b", "kind": "urgent", "short": "Decision", "title": "Live Q",
                 "at": "2026-10-27T11:50:00Z", "context": "ctx", "options": [["a", "A"]], "reco": "a", "thread": "thr-live", "target": "1A01"},
                {"id": "d2", "project": "b", "kind": "action", "short": "Question", "title": "Closed Q",
                 "at": "2026-10-27T11:00:00Z", "context": "ctx", "options": [["a", "A"]], "reco": "a", "thread": "thr-closed", "target": "no session"},
                {"id": "d3", "project": "b", "kind": "action", "short": "Question", "title": "No Thread Q",
                 "at": "2026-10-27T10:00:00Z", "context": "ctx", "options": [["a", "A"]], "reco": "a", "thread": None, "target": "no session"},
            ],
            "answers": {}, "prs": {}, "log": [], "provColors": {}, "warnings": [],
        }
        res_by_mode = {}
        for mode, t3_val in (("set", {"url": "https://t3.example.com", "env": "env-0000",
                                      "closed": ["thr-closed", "thr-gone"]}), ("unset", None)):
            path = build.render({**base, "t3": t3_val})
            node_script = f'''
const fs = require("fs");
const html = fs.readFileSync("{path}", "utf8");
const scriptMatch = html.match(/<script>([\\s\\S]*?)<\\/script>/);
const vm = require("vm");
const dummy = {{ addEventListener: () => {{}}, querySelector: () => dummy, querySelectorAll: () => [], dataset: {{}}, style: {{}}, classList: {{ add: () => {{}}, remove: () => {{}} }} }};
const ctx = vm.createContext({{
  URLSearchParams, Date, String, Boolean, isNaN, Math, Object, Array, RegExp, JSON,
  setInterval: () => {{}}, setTimeout: () => {{}}, clearInterval: () => {{}}, clearTimeout: () => {{}},
  fetch: () => new Promise(() => {{}}),
  document: {{ addEventListener: () => {{}}, querySelector: () => dummy, querySelectorAll: () => [], getElementById: () => dummy }},
  window: {{ addEventListener: () => {{}} }},
  addEventListener: () => {{}},
  scrollTo: () => {{}},
  confirm: () => true,
  location: {{ hash: '', search: '', reload: () => {{}} }},
  navigator: {{ platform: 'MacIntel' }},
  console: console,
}});
vm.runInContext(scriptMatch[1], ctx);
vm.runInContext('openLever = "d1"', ctx);  // a let binding: set it inside the context
const out = {{
  liveBtn: ctx.t3Btn("thr-live", "btn", "Open in T3", "1A01"),
  closedBtn: ctx.t3Btn("thr-closed", "btn", "Open in T3", "1X00"),
  noneBtn: ctx.t3Btn(null, "btn", "Open in T3"),
  realIdBtn: ctx.t3Btn("thread:task:a%3Ab.c", "btn", "Open in T3"),
  inboxHtml: ctx.inbox("bk", false),
  agentsHtml: ctx.viewAgents("bk"),
  projHtml: vm.runInContext('agentsBox(DATA.projects[0])', ctx),
  tokensHtml: ctx.viewTokens("bk", "by-agent"),
  apHtml: ctx.viewAutopilotTab("bk"),
}};
process.stdout.write(JSON.stringify(out));
'''
            res_by_mode[mode] = json.loads(subprocess.check_output(["node", "-e", node_script], text=True))

        s = res_by_mode["set"]
        self.assertIn('href="https://t3.example.com/threads/env-0000/thr-live"', s["liveBtn"])
        self.assertIn('target="_blank" rel="noopener noreferrer"', s["liveBtn"])
        self.assertIn('aria-disabled="true"', s["closedBtn"])
        self.assertIn('data-tip="Session closed in T3"', s["closedBtn"])
        self.assertNotIn("href", s["closedBtn"])
        live = 'href="https://t3.example.com/threads/env-0000/thr-live"'
        self.assertEqual(s["inboxHtml"].count(live), 2)  # row icon and the open item's labelled button
        self.assertIn('aria-label="Open in T3: session closed in T3"', s["inboxHtml"])  # thr-closed item
        self.assertIn(live, s["agentsHtml"])
        self.assertIn('href="https://t3.example.com/threads/env-0000/thr-sub"', s["agentsHtml"])
        self.assertIn(live, s["projHtml"])
        self.assertIn("child of", s["projHtml"])
        self.assertEqual(s["noneBtn"], "")
        self.assertIn('href="https://t3.example.com/threads/env-0000/thread%3Atask%3Aa%253Ab%2Ec"', s["realIdBtn"])  # as T3 encodes ids
        self.assertNotIn("Open in T3 is off", s["agentsHtml"])
        self.assertIn('href="https://t3.example.com/threads/env-0000/thr-live"', s["tokensHtml"])
        self.assertIn("Open parent in T3", s["tokensHtml"])
        self.assertIn('aria-disabled="true"', s["apHtml"])

        u = res_by_mode["unset"]
        for k in ("liveBtn", "closedBtn", "noneBtn", "realIdBtn"):
            self.assertEqual(u[k], "")
        for k in ("inboxHtml", "agentsHtml", "projHtml", "tokensHtml", "apHtml"):
            self.assertNotIn("t3b", u[k])
            self.assertNotIn("t3p", u[k])
        self.assertIn("Open in T3 is off", u["agentsHtml"])


class LogRowsTest(unittest.TestCase):
    def test_ask_closed_by_the_factory_has_no_choice(self):
        # comms bundle closes an ask with {"note": ...} and no choice: the build must not crash on it
        box = {"items": [], "resolved": [
            {"id": "d1", "project": "b", "title": "Approve the email", "resolvedAt": "2026-11-16T17:00:00Z",
             "options": [["approve", "Approve"]], "reco": "approve", "answer": {"note": "bundled into f-1"}},
            {"id": "d2", "project": "b", "title": "Q", "resolvedAt": "2026-11-16T18:00:00Z",
             "options": [["a", "A"]], "reco": "a", "answer": {"choice": "a", "at": "2026-11-16T17:59:00Z"}}]}
        rows = build.log_rows(box, [], {"b"})
        self.assertEqual([(r["choice"], r["by"]) for r in rows], [("bundled into f-1", "closed"), ("A", "you")])



class BuildLockTest(unittest.TestCase):
    def test_a_build_started_while_one_runs_skips_without_building(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["FACTORY_HOME"] = tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        with mock.patch("factory.build.build") as run, store.lock("build.lock"):
            res, text = cli.build(None)
        run.assert_not_called()
        self.assertEqual((res["running"], text), (True, "skipped: another build is still running"))
        with store.lock("build.lock", wait=False) as got:  # released once the holder exits
            self.assertTrue(got)


class MergedPrCacheTest(unittest.TestCase):
    def test_a_merged_pr_is_read_from_github_once(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["FACTORY_HOME"] = tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        state = {"1": "MERGED", "2": "CLOSED", "3": "MERGED"}
        checks = {"3": [{"status": "IN_PROGRESS"}]}  # merged while a check still ran
        views = []

        def gh(*args):
            if args[:2] == ("pr", "list"):
                return []
            views.append(args[2])
            return {"number": int(args[2]), "title": "t", "state": state[args[2]], "isDraft": False,
                    "statusCheckRollup": checks.get(args[2], [])}

        keys = ["acme/app#1", "acme/app#2", "acme/app#3"]
        with mock.patch.object(sources, "gh_json", gh):
            first = sources.prs_for(keys, [])
            checks["3"] = [{"status": "COMPLETED", "conclusion": "SUCCESS"}]
            with store.lock():  # `factory plan phase` calls it under the state lock: the cache must not deadlock
                second = sources.prs_for(keys, [])
        # the closed one can be reopened and #3's CI was still running: both are read again
        self.assertEqual(views, ["1", "2", "3", "2", "3"])
        self.assertEqual((first["acme/app#1"], second["acme/app#1"]), (["t", "none", "Merged"],) * 2)
        self.assertEqual((first["acme/app#3"][1], second["acme/app#3"][1]), ("run", "pass"))

    def test_a_corrupt_cache_reads_github_again(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["FACTORY_HOME"] = tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write_text(sources.MERGED_PRS_REL, "{not json")
        gh = lambda *a: [] if a[:2] == ("pr", "list") else {"number": 1, "title": "t", "state": "MERGED", "isDraft": False}
        with mock.patch.object(sources, "gh_json", gh):
            self.assertEqual(sources.prs_for(["acme/app#1"], []), {"acme/app#1": ["t", "none", "Merged"]})

    def test_pr_state_persists_merged_at_and_reads_legacy_entries(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["FACTORY_HOME"] = tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        store.write(sources.MERGED_PRS_REL, {
            "acme/app#1": ["legacy", "pass", "Merged"],
            "acme/app#4": ["four", "pass", "Merged", "2026-11-18T00:00:00Z"],
        })
        self.assertEqual(sources.pr_state("acme/app", 1), ("merged", None))
        self.assertEqual(sources.pr_state("acme/app", 4), ("merged", "2026-11-18T00:00:00Z"))
        with mock.patch.object(sources, "gh_json", return_value={
            "state": "MERGED", "mergedAt": "2026-11-20T10:00:00Z", "title": "new pr",
        }) as gh:
            self.assertEqual(sources.pr_state("Acme/App", 2), ("merged", "2026-11-20T10:00:00Z"))
            self.assertEqual(gh.call_count, 1)
        with mock.patch.object(sources, "gh_json", return_value={"state": "MERGED", "title": "undated"}):
            self.assertEqual(sources.pr_state("acme/app", 3), ("merged", None))
        # Written prs-merged.json entries unpack as exactly 3 elements; keys keep the caller's repo casing on disk
        on_disk = store.read(sources.MERGED_PRS_REL, {})
        self.assertIn("Acme/App#2", on_disk)
        self.assertNotIn("acme/app#2", on_disk)
        title, ci, status = on_disk["Acme/App#2"]
        self.assertEqual((title, ci, status), ("new pr", "none", "Merged"))
        self.assertEqual(len(on_disk["acme/app#3"]), 3)
        times = store.read(sources.MERGED_AT_REL, {})
        self.assertEqual(times["Acme/App#2"], "2026-11-20T10:00:00Z")
        self.assertNotIn("acme/app#2", times)
        self.assertIn("acme/app#3", times)
        self.assertIsNone(times["acme/app#3"])
        # Re-read with empty in-memory cache and different repo case (no second gh call, disk key unchanged)
        with mock.patch.object(sources, "gh_json", side_effect=AssertionError("unexpected gh call")):
            self.assertEqual(sources.pr_state("acme/app", 2, cache={}), ("merged", "2026-11-20T10:00:00Z"))
        no_view = lambda *a: [] if a[:2] == ("pr", "list") else (_ for _ in ()).throw(AssertionError("unexpected gh view"))
        with mock.patch.object(sources, "gh_json", side_effect=no_view):
            self.assertEqual(sources.prs_for(["acme/app#2", "acme/app#4"], []), {
                "acme/app#2": ["new pr", "none", "Merged"],
                "acme/app#4": ["four", "pass", "Merged"],
            })
        # prs_for also keeps the caller's written casing on disk in both files and hits on lowercase re-read
        gh_prs_for = lambda *a: [] if a[:2] == ("pr", "list") else {
            "number": 10, "title": "ten", "state": "MERGED", "isDraft": False,
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
            "mergedAt": "2026-11-22T09:00:00Z",
        }
        with mock.patch.object(sources, "gh_json", side_effect=gh_prs_for):
            self.assertEqual(sources.prs_for(["Acme/App#10"], []), {"Acme/App#10": ["ten", "pass", "Merged"]})
        self.assertIn("Acme/App#10", store.read(sources.MERGED_PRS_REL, {}))
        self.assertNotIn("acme/app#10", store.read(sources.MERGED_PRS_REL, {}))
        self.assertEqual(store.read(sources.MERGED_AT_REL, {}).get("Acme/App#10"), "2026-11-22T09:00:00Z")
        with mock.patch.object(sources, "gh_json", side_effect=no_view):
            self.assertEqual(sources.prs_for(["acme/app#10"], []), {"acme/app#10": ["ten", "pass", "Merged"]})
        self.assertNotIn("acme/app#10", store.read(sources.MERGED_PRS_REL, {}))

    def test_non_object_merged_caches_and_two_spellings_keeping_merge_time(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["FACTORY_HOME"] = tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        for bad in ("[]", "null"):
            store.write_text(sources.MERGED_PRS_REL, bad)
            store.write_text(sources.MERGED_AT_REL, bad)
            gh = lambda *a: [] if a[:2] == ("pr", "list") else {"number": 1, "title": "t", "state": "MERGED", "isDraft": False}
            with mock.patch.object(sources, "gh_json", gh):
                self.assertEqual(sources.prs_for(["acme/app#1"], []), {"acme/app#1": ["t", "none", "Merged"]})
                self.assertEqual(sources.pr_state("acme/app", 1), ("merged", None))
        # Two spellings of one key on disk: keep the one with a merge time
        store.write(sources.MERGED_PRS_REL, {"Acme/App#5": ["a", "pass", "Merged"], "acme/app#5": ["b", "pass", "Merged"]})
        store.write(sources.MERGED_AT_REL, {"Acme/App#5": "2026-11-21T10:00:00Z", "acme/app#5": None})
        self.assertEqual(sources.pr_state("acme/app", 5), ("merged", "2026-11-21T10:00:00Z"))
        # Null or scalar cached values in prs-merged.json are skipped instead of crashing prs_for
        store.write(sources.MERGED_PRS_REL, {"acme/app#6": None, "acme/app#7": "bad", "acme/app#8": 42, "acme/app#9": ["short"]})
        gh_bad = lambda *a: [] if a[:2] == ("pr", "list") else {"number": int(a[2]), "title": "ok", "state": "MERGED", "isDraft": False}
        with mock.patch.object(sources, "gh_json", gh_bad):
            got = sources.prs_for(["acme/app#6", "acme/app#7", "acme/app#8", "acme/app#9"], [])
        self.assertEqual(got, {f"acme/app#{n}": ["ok", "none", "Merged"] for n in (6, 7, 8, 9)})


class FeaturesDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def _write_feat(self, fid, **kw):
        rec = {
            "id": fid, "idea": f"Feature {fid}", "repo": "acme/app", "project": "b", "product": "bk",
            "at": 1, "cur": "run", "run_id": "title:x", "proto_id": None, "pr": None, "merged": False,
            "release": None, "ask_id": None, "rev": 0, "msg": None, "snooze_until": None,
            "born": "2026-10-20T10:00:00Z", "since": "2026-10-25T10:00:00Z", "history": [],
            "own": {}, "took": {}, **kw,
        }
        store.write(f"features/{fid}.json", rec)

    def test_missing_and_unreadable_features_dir(self):
        warnings = []
        self.assertEqual(build.features_data(NOW, warnings), [])
        self.assertEqual(warnings, [])

        # unreadable directory (file in place of dir) gives [] + warning, never crashes
        store.write_text("features", "not-a-dir")
        warnings = []
        self.assertEqual(build.features_data(NOW, warnings), [])
        self.assertTrue(any("features" in w for w in warnings))

    def test_corrupt_feature_file_warns_and_continues(self):
        self._write_feat("f1", project="alpha")
        store.write_text("features/f2.json", "{bad json")
        warnings = []
        got = build.features_data(NOW, warnings)
        self.assertEqual([f["id"] for f in got], ["f1"])
        self.assertTrue(any("f2.json" in w for w in warnings))

    def test_stages_sorting_ask_ids_and_30d_dropoff(self):
        # f1..f7 across stages, sorted by project, plus old released dropped
        self._write_feat("f1", project="zeta", at=0, cur="run")
        self._write_feat("f2", project="alpha", at=1, cur="run")
        self._write_feat("f3", project="alpha", at=2, cur="wait", proto_id="bk-f3", ask_id="a10")
        self._write_feat("f4", project="beta", at=3, cur="fail", msg="tests failed")
        self._write_feat("f5", project="beta", at=4, cur="run", pr=41)
        self._write_feat("f6", project="beta", at=6, cur="wait", pr=42, ask_id="a11")
        # released 10 days ago: kept
        self._write_feat("f7", project="gamma", at=7, cur="done", merged=True,
                         since="2026-10-17T12:00:00Z", release="https://example.com/rel/f7")
        # released 31 days ago: dropped
        self._write_feat("f8", project="gamma", at=7, cur="done", merged=True,
                         since="2026-09-26T11:59:59Z")

        warnings = []
        got = build.features_data(NOW, warnings)
        self.assertEqual(warnings, [])
        self.assertEqual([f["id"] for f in got], ["f2", "f3", "f4", "f5", "f6", "f7", "f1"])
        by_id = {f["id"]: f for f in got}
        self.assertEqual(by_id["f3"]["ask_ids"], ["a10"])
        self.assertEqual(by_id["f6"]["ask_ids"], ["a11"])
        self.assertEqual(by_id["f2"]["ask_ids"], [])
        self.assertEqual(by_id["f7"]["doneAt"], "2026-10-17T12:00:00Z")
        self.assertIsNone(by_id["f6"]["doneAt"])

    def test_non_string_id_or_project_warns_and_skips_without_crash(self):
        self._write_feat("f1", project="alpha", took=[0.1, 2.5], own={"2": 1.0})
        self._write_feat("f2", id=42, project="alpha")
        self._write_feat("f3", project=123)
        self._write_feat("f4", project=None)

        warnings = []
        got = build.features_data(NOW, warnings)
        self.assertEqual([f["id"] for f in got], ["f1"])
        self.assertEqual(got[0]["took"], {"idea": 0.1, "proto": 2.5})
        self.assertEqual(got[0]["own"], {"validated": 1.0})
        self.assertEqual(len(warnings), 3)
        for fid in ("f2", "f3", "f4"):
            self.assertTrue(any(fid in w for w in warnings), warnings)


class PrCostsBoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        with mock.patch("sys.stdout"):
            run("product", "set", "bk", "--name", "Acme", "--repo", "acme/app")
            run("project", "add", "b", "--product", "bk", "--kind", "build", "--name", "Build")

    def test_collect_pr_costs_bounded_30d_200_and_excluded_from_public_view(self):
        from datetime import timedelta
        many_prs = [
            {
                "repo": "acme/app",
                "number": i,
                "title": f"PR {i}",
                "branch": f"b-{i}",
                "mergedAt": (NOW - timedelta(hours=i % 48)).isoformat().replace("+00:00", "Z"),
                "body": "",
                "closes": [],
            }
            for i in range(1, 230)
        ]
        nowhere = os.path.join(self.tmp.name, "nowhere")
        with mock.patch.dict(os.environ, datasource_env(nowhere)), \
             mock.patch.object(t3, "connect", side_effect=OSError("no t3")), \
             mock.patch.object(sources, "prs_for", return_value={}), \
             mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
             mock.patch.object(sources, "run_lane", return_value=([], [])), \
             mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}), \
             mock.patch.object(tokens, "fetch_pr_issue_history", return_value=(many_prs, [])):
            d = build.collect(NOW)

        self.assertEqual(len(d["prCosts"]["rows"]), 200)
        self.assertTrue(d["prCosts"]["summary"]["truncated"])
        self.assertEqual(d["prCosts"]["summary"]["window"], "30d")
        self.assertNotIn("prCosts", build.public_view(d))


class ScreenNames(unittest.TestCase):
    def test_every_screen_written_in_messages_and_docs_is_in_the_menu(self):
        names = set(screens.names().values())
        names |= {n.rsplit(" > ", 1)[0] for n in names if n.count(" > ") == 2}  # a tab that holds pills
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = [os.path.join(root, "README.md")] + glob.glob(os.path.join(root, "docs", "*.md"))
        paths += glob.glob(os.path.join(root, "factory", "*.py")) + glob.glob(os.path.join(root, "skills", "*", "*.md"))
        wrong = []
        for path in paths:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for m in re.finditer(r"\b(?:Today|Pipeline|Agents|Factory|Settings) > [A-Z]", text):
                at = text[m.start():]
                hit = max((n for n in names if at.startswith(n)), key=len, default=None)
                if not hit or at[len(hit):].startswith(" > "):
                    wrong.append(f"{os.path.relpath(path, root)}: {at[:50]!r}")
        self.assertEqual(wrong, [])

    def test_every_view_a_message_names_is_in_the_menu(self):
        # screens.name falls back to the view path, so a removed view would only show up here
        root, views = os.path.dirname(os.path.dirname(os.path.abspath(__file__))), set(screens.names())
        named = {v for path in glob.glob(os.path.join(root, "factory", "*.py"))
                 for v in re.findall(r"screens\.name\('([^']+)'\)", open(path, encoding="utf-8").read())}
        self.assertTrue(named)
        self.assertEqual(named - views, set())

    def test_a_menu_that_does_not_parse_falls_back_to_the_view_path(self):
        screens._parse.cache_clear()
        with mock.patch.object(screens, "TEMPLATE", os.devnull):
            self.assertEqual(screens.name("inbox/waiting"), "inbox > waiting")
        # the failure is not remembered: the menu is read again, without a restart
        self.assertEqual(screens.name("inbox/waiting"), "Today > Waiting on me")


if __name__ == "__main__":
    unittest.main()
