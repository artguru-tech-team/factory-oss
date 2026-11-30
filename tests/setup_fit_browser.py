#!/usr/bin/env python3
"""Setup for the Projects > Sprint > Fit check browser test.

Seeds a temp FACTORY_HOME with fake `gh` returning open PRs and file lists for
acme (overlapping open build projects) and beta (disjoint open build projects),
starts in the never-run state (no fit.json yet), builds, and serves until killed.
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
from factory import fit, pm, serve, store, t3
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
            print(json.dumps([
                {"number": 101, "title": "Checkout flow PR", "state": "OPEN", "isDraft": False,
                 "reviewDecision": "APPROVED", "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
                {"number": 102, "title": "Coupon rules PR", "state": "OPEN", "isDraft": False,
                 "reviewDecision": "APPROVED", "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
                {"number": 103, "title": "Audit export PR", "state": "OPEN", "isDraft": True,
                 "reviewDecision": "", "statusCheckRollup": []},
            ]))
        elif repo == "beta/app":
            print(json.dumps([
                {"number": 201, "title": "Beta search PR", "state": "OPEN", "isDraft": False,
                 "reviewDecision": "", "statusCheckRollup": []},
                {"number": 202, "title": "Beta tags PR", "state": "OPEN", "isDraft": False,
                 "reviewDecision": "", "statusCheckRollup": []},
            ]))
        else:
            print("[]")
        sys.exit(0)
    if argv[1] == "view":
        num = int(argv[2])
        repo = argv[argv.index("--repo") + 1] if "--repo" in argv else ""
        fields = argv[argv.index("--json") + 1] if "--json" in argv else ""
        if fields == "files":
            files_map = {
                ("acme/app", 101): ["src/billing.py", "src/events.py", "src/router.py", "src/views.py"],
                ("acme/app", 102): ["src/billing.py", "src/events.py", "src/router.py", "src/views.py"],
                ("acme/app", 103): ["src/unrelated.py"],
                ("beta/app", 201): ["src/beta_search.py"],
                ("beta/app", 202): ["src/beta_tags.py"],
            }
            print(json.dumps({"files": [{"path": p} for p in files_map.get((repo, num), [])]}))
        else:
            print(json.dumps({
                "number": num, "title": f"PR #{num}", "state": "MERGED",
                "isDraft": False, "reviewDecision": "APPROVED", "statusCheckRollup": [],
            }))
        sys.exit(0)
sys.exit(0)
"""


def ago(days):
    return store.iso(NOW - timedelta(days=days))


def day(offset):
    return (NOW + timedelta(days=offset)).date().isoformat()


def save_build(pid, prod, name, prs, closed_at=None):
    merged, total = (4, 4) if closed_at else (1, 4)
    store.save_project({
        "id": pid,
        "product": prod,
        "kind": "build",
        "name": name,
        "feat": "",
        "prio": None,
        "next": [],
        "prs": prs,
        "match": [],
        "createdAt": ago(20),
        "phases": [{"name": "Build", "merged": merged, "inPR": 0 if closed_at else 1, "blocked": 0,
                    "total": total, "start": day(-10), "due": day(10)}],
        "scopes": [],
        "added": 0,
        "history": {day(-10): [total, 0], day(0): [total, merged]},
        **({"closedAt": closed_at} if closed_at else {}),
    })


def seed():
    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []},
        "beta": {"name": "Beta", "workspaces": [], "repos": ["beta/app"], "run_labels": []},
        "gamma": {"name": "Gamma", "workspaces": [], "repos": ["gamma/app"], "run_labels": []},
    })
    pm.set_thread("t-pm-agent")  # a fit ask needs the PM agent thread
    save_build("acme-checkout", "acme", "Checkout flow", ["acme/app#101"])
    save_build("acme-coupons", "acme", "Coupon rules", ["acme/app#102"])
    save_build("acme-audit", "acme", "Audit export", ["acme/app#103"])
    save_build("acme-legacy", "acme", "Legacy billing", ["acme/app#104"], closed_at=ago(2))
    save_build("beta-search", "beta", "Beta search", ["beta/app#201"])
    save_build("beta-tags", "beta", "Beta tags", ["beta/app#202"])
    save_build("gamma-auth", "gamma", "Session auth", [])
    save_build("gamma-roles", "gamma", "Role switcher", [])
    fit.add_plan_pair("gamma-auth", "gamma-roles", "Both rewrite session cookies on login", now=NOW)


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-fit-")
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
        "bin": info["bin"],
        "env": info["env"],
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
