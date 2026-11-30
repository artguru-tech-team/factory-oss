#!/usr/bin/env python3
"""Setup for the Org chart browser test: a temp FACTORY_HOME with sample events (every event
type the org chart maps), fresh job-log heartbeats, a live supervisor state, a fake `gh` on PATH
and an empty T3 DB, then serve the built page. Prints one JSON line with the URL and
FACTORY_HOME; then serves until killed.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store, supervisor, t3
from tests import datasource_env


def seed_events(home):
    """A day in the life: every event type the org chart maps, newest last."""
    now = datetime.now(timezone.utc)

    def ev(typ, at, **data):
        ev.seq += 1
        store.append_line("events.jsonl", {"seq": ev.seq, "at": store.iso(at), "type": typ, **data})
    ev.seq = 0

    ev("cli", now - timedelta(hours=10), cmd="fixlane triage", project=None, ok=True)
    ev("relay.stale", now - timedelta(hours=10), item="d43", thread="t4", error="thread gone")
    ev("cli", now - timedelta(hours=8), cmd="digest run", project=None, ok=True)
    ev("cli", now - timedelta(hours=7), cmd="release plan", project=None, ok=True)
    ev("finding.opened", now - timedelta(hours=6), signature="p1:health-mismatch",
       severity="warn", project="p1")
    ev("cli", now - timedelta(hours=5), cmd="sweep run", project="p1", ok=True)
    ev("agent.status", now - timedelta(hours=4), thread="t9", project="p1", hc="13D7",
       old="running", new="done")
    ev("nudge", now - timedelta(hours=3), project="p1", thread="t9", result="nudged")
    ev("finding.escalated", now - timedelta(hours=2), signature="p1:health-mismatch",
       severity="warn", project="p1")
    ev("agent.status", now - timedelta(hours=2), thread="t8", project="p1", hc="27CF",
       old="queued", new="running")
    ev("relay.delivered", now - timedelta(minutes=90), item="d43", thread="t4")
    ev("relay.delivered", now - timedelta(minutes=30), item="a17", thread="t9")
    ev("relay.failed", now - timedelta(minutes=5), item="a99", thread="t7", error="webhook answered 500")
    ev("cli", now - timedelta(minutes=3), cmd="merges ask", project=None, ok=True)

    # a live supervisor, and job heartbeats fresh enough to be ok
    st = {"last_run": store.iso(now - timedelta(minutes=10)), "live": False, "findings": {}}
    with open(os.path.join(home, "supervisor.json"), "w") as f:
        json.dump(st, f)
    for name, minutes in (("relay.log", 3), ("build.log", 2), ("watchdog.log", 4),
                           ("autopilot.log", 20), ("chatscan.log", 10), ("fixlane.log", 30)):
        p = os.path.join(home, name)
        open(p, "w").close()
        os.utime(p, (time.time() - minutes * 60, time.time() - minutes * 60))


def seed_t3_db(db_path):
    """Seed one or more T3 sessions for every session role (prototyper, builder, reviewer, simplifier, triage)."""
    now = datetime.now(timezone.utc)

    def ago(hours=0, minutes=0):
        return store.iso(now - timedelta(hours=hours, minutes=minutes))

    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p-bk", "/w/acme", None))

    def add_thread(tid, title, status, minutes_ago, branch="", model="claude-sonnet-4-6"):
        ts_str = ago(minutes=minutes_ago)
        payload = {"lineage": {"rootThreadId": tid}}
        if branch:
            payload["branch"] = branch
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    (tid, "p-bk", title, ts_str, ts_str, None, None, json.dumps(payload)))
        done = ts_str if status in ("completed", "failed") else None
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    (tid, f"run-{tid}", status, ts_str, done,
                     json.dumps({"modelSelection": {"model": model}}), "claudeAgent"))
        con.execute("insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
                    (tid, model, "claudeAgent", ts_str))

    # prototyper: 1 live, 0 finished -> failRate None
    add_thread("t-proto-1", "bk/proto/checkout-flow", "running", 15, branch="factory/proto/checkout-flow")
    # builder: 1 live + 1 unattributed fallback done + 1 failed -> 1 live, 3 in 24h, failRate 50%
    add_thread("t-build-1", "bk/feat/search-filters", "running", 25, branch="factory/feat/search-filters")
    add_thread("t-build-2", "bk/fix-pagination", "completed", 90)
    add_thread("t-build-3", "bk/feat/broken-build", "failed", 140, branch="factory/feat/broken-build")
    # reviewer: 1 live + 1 done -> 1 live, 2 in 24h, failRate 0%
    add_thread("t-rev-1", "bk/review/pr-42", "completed", 45, branch="factory/feat/pr-42")
    add_thread("t-rev-2", "bk/review/adversarial-pr-43", "running", 10)
    # simplifier: 1 done -> 0 live, 1 in 24h, failRate 0%
    add_thread("t-simp-1", "Simplify pass on PR 42", "completed", 65, branch="factory/chore/simplify-pr-42")
    # triage-session: 1 done + 1 failed -> 0 live, 2 in 24h, failRate 50%
    add_thread("t-triage-1", "Triage intake 1", "completed", 180, branch="factory/chore/intake-triage-1")
    add_thread("t-triage-2", "Triage intake 2", "failed", 120, branch="factory/chore/intake-triage-2")

    con.commit()
    con.close()


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-org-")
    os.environ["FACTORY_HOME"] = temp_dir

    bin_dir = os.path.join(temp_dir, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    gh = os.path.join(bin_dir, "gh")
    shutil.copyfile(os.path.join(os.path.dirname(__file__), "fake_gh_board.py"), gh)
    os.chmod(gh, 0o755)

    db_path = os.path.join(temp_dir, "statev2.sqlite")
    seed_t3_db(db_path)

    env = {
        **os.environ,
        "FACTORY_HOME": temp_dir,
        "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
        **datasource_env(temp_dir, FACTORY_T3_DB=db_path),
    }
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))

    subprocess.check_call([bin_path, "product", "set", "bk", "--name", "Acme", "--repo", "o/r"],
                          env=env, stdout=subprocess.DEVNULL)
    subprocess.check_call([bin_path, "project", "add", "b", "--product", "bk", "--kind", "build",
                           "--name", "Build"], env=env, stdout=subprocess.DEVNULL)
    seed_events(temp_dir)
    subprocess.check_call([bin_path, "build"], env=env, stdout=subprocess.DEVNULL)

    key = store.key()
    return {"factoryHome": temp_dir, "t3Db": db_path, "key": key, "bin": bin_path, "env": env}


def main():
    info = setup_temp_factory()
    os.environ["FACTORY_HOME"] = info["factoryHome"]
    for k, v in info["env"].items():
        if k not in os.environ or k == "FACTORY_HOME" or k == "PATH":
            os.environ[k] = v
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    out = {"url": f"http://127.0.0.1:{port}/?k={info['key']}", "factoryHome": info["factoryHome"],
           "key": info["key"], "port": port, "bin": info["bin"], "env": info["env"]}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(info["factoryHome"], ignore_errors=True)


if __name__ == "__main__":
    main()
