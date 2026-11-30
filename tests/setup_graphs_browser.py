#!/usr/bin/env python3
"""Setup for the graphs browser test: a temp FACTORY_HOME seeded with build projects across
two products (different start dates, two unfinished with no merges in 7 days, one finished
product, plus a loop project). Prints one JSON line with the URL; serves until killed.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store, t3
from tests import datasource_env

NOW = datetime.now(timezone.utc)


def ago(days):
    return store.iso(NOW - timedelta(days=days))


def day(offset):
    return (NOW + timedelta(days=offset)).date().isoformat()


def phase(name, merged, total, start_offset, due_offset):
    return {
        "name": name,
        "merged": merged,
        "inPR": 0,
        "blocked": 0,
        "total": total,
        "start": day(start_offset),
        "due": day(due_offset),
    }


def save_build(pid, prod, name, phases, history, **kw):
    store.save_project({
        "id": pid,
        "product": prod,
        "kind": "build",
        "name": name,
        "feat": "",
        "prio": None,
        "next": [],
        "prs": [],
        "match": [],
        "createdAt": ago(30),
        "phases": phases,
        "scopes": [],
        "added": 0,
        "history": history,
        **kw,
    })


def seed():
    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []},
        "beta": {"name": "Beta", "workspaces": [], "repos": ["beta/app"], "run_labels": []},
        "delta": {"name": "Delta", "workspaces": [], "repos": ["delta/app"], "run_labels": []},
        "omega": {"name": "Omega", "workspaces": [], "repos": ["omega/app"], "run_labels": []},
        "gamma": {"name": "Gamma", "workspaces": [], "repos": ["gamma/app"], "run_labels": []},
    })
    # Product acme: projects with staggered start dates, varied velocities, 2 with no 7-day merges, 1 finished
    save_build(
        "acme-fast", "acme", "Fast checkout flow",
        [phase("Build", 8, 10, -30, 20)],
        {day(-30): [10, 0], day(-14): [10, 3], day(-7): [10, 4], day(0): [10, 8]},
    )
    save_build(
        "acme-slow", "acme", "Billing webhooks",
        [phase("Build", 6, 12, -18, 10)],
        {day(-18): [12, 0], day(-10): [12, 4], day(-7): [12, 4], day(0): [12, 6]},
    )
    save_build(
        "acme-quiet", "acme", "Admin audit log",
        [phase("Build", 1, 5, -12, 15)],
        # the one merge is already in the first day's snapshot: it must still count in its week
        {day(-12): [5, 1], day(0): [5, 1]},
    )
    save_build(
        "acme-quiet-2", "acme", "Workspace exports",
        [phase("Build", 0, 4, -8, 25)],
        {day(-8): [4, 0], day(0): [4, 0]},
    )
    save_build(
        "acme-done", "acme", "Role permissions",
        [phase("Build", 6, 6, -20, -2)],
        {day(-20): [6, 0], day(-10): [6, 3], day(-3): [6, 6]},
    )
    # Starts in 5 days: counted as "not started", never as "no forecast"
    save_build(
        "acme-later", "acme", "Usage reports",
        [phase("Build", 0, 3, 5, 30)],
        {day(0): [3, 0]},
    )
    store.save_project({
        "id": "acme-loop",
        "product": "acme",
        "kind": "loop",
        "name": "Query latency loop",
        "feat": "perf",
        "prio": None,
        "next": [],
        "prs": [],
        "match": [],
        "createdAt": ago(10),
        "lastActive": ago(1),
        "metric": "p95 ms",
        "unit": "ms",
        "baseline": 120.0,
        "target": 60.0,
        "running": None,
        "exps": [["Baseline", 120.0, 1], ["Add index", 88.0, 1]],
    })
    store.save_project({
        "id": "gamma-loop", "product": "gamma", "kind": "loop", "name": "Signup rate loop", "feat": "growth",
        "prio": None, "next": [], "prs": [], "match": [], "createdAt": ago(10), "lastActive": ago(1),
        "metric": "signup %", "unit": "%", "baseline": 2.0, "target": 3.0, "running": None,
        "exps": [["Baseline", 2.0, 1]],
    })
    # Product delta: one project on track -> the green "every project on or before its due date" line
    save_build(
        "delta-on", "delta", "Search filters",
        [phase("Build", 4, 6, -10, 20)],
        {day(-10): [6, 0], day(-5): [6, 2], day(0): [6, 4]},
    )
    # Beta also has a project closed with 2 of 5 merged: dropped, it must not block Everything shipped
    save_build(
        "beta-dropped", "beta", "Legacy importer",
        [phase("Build", 2, 5, -20, -3)],
        {day(-20): [5, 0], day(-15): [5, 2], day(0): [5, 2]},
        closedAt=ago(1),
    )
    # Product omega: its only build project was closed with 1 of 4 merged -> never "Everything shipped"
    save_build(
        "omega-dropped", "omega", "Plugin marketplace",
        [phase("Build", 1, 4, -20, -5)],
        {day(-20): [4, 0], day(-12): [4, 1], day(0): [4, 1]},
        closedAt=ago(3),
    )
    # Product beta: every build project is finished -> "Everything shipped: all 13 units merged."
    save_build(
        "beta-one", "beta", "Onboarding wizard",
        [phase("Build", 8, 8, -25, -5)],
        {day(-25): [8, 0], day(-12): [8, 5], day(-6): [8, 8]},
        # the PM sweep closes finished projects: a closed one still counts
        closedAt=ago(2),
    )
    save_build(
        "beta-two", "beta", "API key rotation",
        [phase("Build", 5, 5, -14, -1)],
        {day(-14): [5, 0], day(-4): [5, 5]},
    )


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-graphs-")
    os.environ["FACTORY_HOME"] = temp_dir
    db_path = os.path.join(temp_dir, "statev2.sqlite")
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.commit()
    con.close()
    env = {
        **os.environ,
        "FACTORY_HOME": temp_dir,
        **datasource_env(temp_dir, FACTORY_T3_DB=db_path),
    }
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    seed()
    subprocess.check_call([bin_path, "build"], env=env, stdout=subprocess.DEVNULL)
    return {"factoryHome": temp_dir, "key": store.key(), "bin": bin_path, "env": env}


def main():
    info = setup_temp_factory()
    os.environ["FACTORY_HOME"] = info["factoryHome"]
    for k, v in info["env"].items():
        if k not in os.environ or k in ("FACTORY_HOME", "PATH"):
            os.environ[k] = v
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={info['key']}", "factoryHome": info["factoryHome"],
                                 "port": port}) + "\n")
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
