#!/usr/bin/env python3
"""Setup for the sprint board browser test: a temp FACTORY_HOME seeded with build projects
covering every column rule (Proto, Build, Review, Ship, Done this week), Everything shipped
on beta, late and no-forecast cards, waiting-on-you inbox items, agents, prototypes, PRs,
and a roadmap Now lane for Priority. Prints one JSON line with the URL; serves until killed.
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

FAKE_GH = """#!/usr/bin/env python3
import json
import sys

argv = sys.argv[1:]
if len(argv) >= 2 and argv[0] == "pr":
    if argv[1] == "list":
        repo = argv[argv.index("--repo") + 1] if "--repo" in argv else ""
        if repo == "acme/app":
            print(json.dumps([{
                "number": 101,
                "title": "Add sprint review flow",
                "state": "OPEN",
                "isDraft": False,
                "reviewDecision": "APPROVED",
                "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
            }]))
        else:
            print("[]")
        sys.exit(0)
    if argv[1] == "view":
        num = int(argv[2])
        print(json.dumps({
            "number": num,
            "title": f"PR #{num} merged work",
            "state": "MERGED",
            "isDraft": False,
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
        }))
        sys.exit(0)
sys.exit(0)
"""


def ago(days):
    return store.iso(NOW - timedelta(days=days))


def day(offset):
    return (NOW + timedelta(days=offset)).date().isoformat()


def phase(name, merged, total, start_offset, due_offset, in_pr=0):
    return {
        "name": name,
        "merged": merged,
        "inPR": in_pr,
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
        "gamma": {"name": "Gamma", "workspaces": [], "repos": ["gamma/app"], "run_labels": []},
        "delta": {"name": "Delta", "workspaces": [], "repos": ["delta/app"], "run_labels": []},
    })
    # Proto: waiting prototype (even with 1 merged unit, unvalidated proto stays in Proto)
    save_build(
        "acme-proto-wait", "acme", "Checkout one page",
        [phase("Prototype", 1, 4, -10, 20)],
        {day(-10): [4, 0], day(-2): [4, 1], day(0): [4, 1]},
    )
    # Proto: no prototype at all and 0 merged units
    save_build(
        "acme-proto-none", "acme", "Ledger export",
        [phase("Build", 0, 5, -5, 25)],
        {day(-5): [5, 0], day(0): [5, 0]},
    )
    # Build: validated prototype, open units, no open PR; slow 7d velocity -> forecast slip (late forecast pill)
    save_build(
        "acme-build-val", "acme", "Billing retries",
        [phase("Build", 2, 8, -14, 3)],
        {day(-14): [8, 0], day(-7): [8, 1], day(0): [8, 2]},
    )
    # Build: no prototype at all, but has merged units -> past Proto into Build;
    # also no merges in last 7 days ("no forecast") and due date passed ("late: ...")
    save_build(
        "acme-build-noproto", "acme", "Audit log filters",
        [phase("Build", 2, 6, -18, -2)],
        {day(-18): [6, 0], day(-10): [6, 2], day(0): [6, 2]},
    )
    # Review: open PR (#101 with passing CI), active agent, waiting inbox item
    save_build(
        "acme-review", "acme", "Catalog search",
        [phase("Build", 4, 6, -12, 12, in_pr=1)],
        {day(-12): [6, 0], day(-7): [6, 2], day(0): [6, 4]},
        prs=["acme/app#101"],
    )
    # Ship: all units merged, not closed/released yet
    save_build(
        "acme-ship", "acme", "Public office",
        [phase("Build", 5, 5, -15, 5)],
        {day(-15): [5, 0], day(-5): [5, 3], day(-1): [5, 5]},
        prs=["acme/app#102"],
    )
    # Done (this week): closed in last 7 days with all units merged
    save_build(
        "acme-done-week", "acme", "Role permissions",
        [phase("Build", 6, 6, -20, -1)],
        {day(-20): [6, 0], day(-10): [6, 3], day(-2): [6, 6]},
        prs=["acme/app#103"],
        closedAt=ago(2),
    )
    # Closed > 7 days ago: must NOT appear on board
    save_build(
        "acme-done-old", "acme", "Legacy webhooks",
        [phase("Build", 4, 4, -30, -15)],
        {day(-30): [4, 0], day(-16): [4, 4]},
        closedAt=ago(14),
    )
    # Closed before finishing: dropped, must NOT appear on board
    save_build(
        "acme-dropped", "acme", "Abandoned draft",
        [phase("Build", 1, 4, -15, -3)],
        {day(-15): [4, 0], day(-10): [4, 1], day(0): [4, 1]},
        closedAt=ago(1),
    )
    # Parked: set aside on purpose — must NOT appear on board or counts, shows in Parked (1)
    save_build(
        "acme-parked", "acme", "Budget translations",
        [phase("Build", 1, 5, -15, -3)],
        {day(-15): [5, 0], day(-10): [5, 1], day(0): [5, 1]},
        parked={"reason": "Waiting on Q1 translation budget.", "at": ago(3)},
    )
    # Loop project: must NOT appear on Sprint board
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
    # Beta: nothing in flight, 1 shipped this week -> Everything shipped state
    save_build(
        "beta-done", "beta", "Onboarding wizard",
        [phase("Build", 4, 4, -14, -1)],
        {day(-14): [4, 0], day(-3): [4, 4]},
        closedAt=ago(1),
    )

    # Delta: every unit merged with a sent-back prototype -> Ship (never stuck in Proto)
    save_build(
        "delta-sentback", "delta", "Export wizard",
        [phase("Build", 3, 3, -10, 5)],
        {day(-10): [3, 0], day(-1): [3, 3]},
    )
    store.write_text("protos/acme-checkout/v1.html", "<!doctype html><title>Checkout</title><p>Waiting</p>")
    store.write_text("protos/acme-retries/v1.html", "<!doctype html><title>Retries</title><p>Validated</p>")
    store.save_protos([
        {
            "id": "acme-checkout",
            "product": "acme",
            "feature": "Checkout one page",
            "project": "acme-proto-wait",
            "versions": [{
                "v": 1, "status": "waiting", "date": ago(2),
                "file": "protos/acme-checkout/v1.html",
                "note": "Waiting on review", "look_at": [], "decisions": None,
                "sent_back_reason": None, "pr": None, "agent": None, "thread": None,
            }],
        },
        {
            "id": "delta-export", "product": "delta", "feature": "Export wizard", "project": "delta-sentback",
            "versions": [{"v": 1, "status": "sent-back", "date": ago(4), "file": "protos/acme-checkout/v1.html",
                          "note": "", "look_at": [], "decisions": None, "sent_back_reason": "redo", "pr": None,
                          "agent": None, "thread": None}],
        },
        {
            "id": "acme-retries",
            "product": "acme",
            "feature": "Billing retries",
            "project": "acme-build-val",
            "versions": [{
                "v": 1, "status": "validated", "date": ago(5),
                "file": "protos/acme-retries/v1.html",
                "note": "Validated", "look_at": [], "decisions": None,
                "sent_back_reason": None, "pr": None, "agent": None, "thread": None,
            }],
        },
    ])

    store.write("agents-extra.json", {
        "ag-rev": {
            "who": "Builder",
            "provider": "Claude",
            "model": "sonnet",
            "via": "factory CLI",
            "product": "acme",
            "project": "acme-review",
            "state": "running",
            "since": ago(1),
            "task": "Review round on #101",
        }
    })
    store.add_ask_item(
        "acme-review", "decision", "Merge #101 catalog search index?",
        "Merge PR #101", "Ready for merge.",
        [["merge", "Merge now"], ["hold", "Hold"]], "merge", "Production index.", "builder", None, at=ago(1),
    )
    store.write("roadmap.json", {
        "sources": {},
        "items": [
            {"id": "ACME-1", "product": "acme", "title": "Catalog search", "lane": "now", "rank": 1, "source": "factory"},
            {"id": "ACME-2", "product": "acme", "title": "Billing retries", "lane": "now", "rank": 2, "source": "factory"},
        ],
    })


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-sprint-")
    os.environ["FACTORY_HOME"] = temp_dir
    bin_dir = os.path.join(temp_dir, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    gh_path = os.path.join(bin_dir, "gh")
    with open(gh_path, "w", encoding="utf-8") as f:
        f.write(FAKE_GH)
    os.chmod(gh_path, 0o755)

    db_path = os.path.join(temp_dir, "statev2.sqlite")
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.commit()
    con.close()
    env = {
        **os.environ,
        "FACTORY_HOME": temp_dir,
        "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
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
    sys.stdout.write(json.dumps({
        "url": f"http://127.0.0.1:{port}/?k={info['key']}",
        "factoryHome": info["factoryHome"],
        "port": port,
    }) + "\n")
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
