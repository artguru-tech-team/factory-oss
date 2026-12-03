#!/usr/bin/env python3
"""Setup for the Agents > Control browser test: temp FACTORY_HOME with T3 threads
in running, waiting, stalled, quota-blocked, and idle states, quota account caches
(ok, out of quota, unverified, free), queued unit and prototype items, and a
live serve.Handler instance.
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
from factory import assign, autopilot, budget, config, pm, relay, serve, store, t3
from tests import datasource_env


def iso(dt):
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def seed_quota(cache_dir, now):
    def write_acct(aid, name, driver, checked, windows):
        with open(os.path.join(cache_dir, f"{aid}.json"), "w", encoding="utf-8") as f:
            json.dump({
                "instanceId": aid,
                "displayName": name,
                "driver": driver,
                "enabled": True,
                "usageLimits": {"checkedAt": iso(checked), "windows": windows},
            }, f)

    write_acct("worker-1", "Worker-1", "antigravity", now - timedelta(minutes=10), [
        {"label": "Gemini 3.8 Flash", "usedPercent": 16, "resetsAt": iso(now + timedelta(hours=4))},
    ])
    write_acct("worker-2", "Worker-2", "antigravity", now - timedelta(minutes=10), [
        {"label": "Gemini 3.8 Flash", "usedPercent": 100, "resetsAt": iso(now + timedelta(hours=2))},
    ])
    write_acct("worker-3", "Worker-3", "antigravity", now - timedelta(hours=8), [
        {"label": "Gemini 3.8 Pro", "usedPercent": 20, "resetsAt": iso(now + timedelta(hours=3))},
    ])
    write_acct("claude-1", "Claude-1", "claudeAgent", now - timedelta(minutes=15), [
        {"label": "Weekly", "usedPercent": 32, "resetsAt": iso(now + timedelta(days=2))},
    ])


def seed_t3(db_path, now):
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("ws-acme", "/w/acme-app", None))
    con.execute("insert into projection_projects values (?,?,?)", ("ws-oss", "/w/acme-oss", None))

    def add_thread(tid, ws, title, status, updated, requested, instance, model,
                   user_brief=None, assistant_out=None, waiting_req=False, failure=None):
        upd = iso(updated)
        req = iso(requested)
        done = upd if status in t3.DONE + t3.FAILED else None
        payload = json.dumps({"lineage": {"rootThreadId": tid}})
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    (tid, ws, title, req, upd, None, None, payload))
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    (tid, f"run-{tid}", status, req, done,
                     json.dumps({"modelSelection": {"model": model}}), instance))
        if waiting_req:
            con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", (tid, "pending"))
        if user_brief:
            con.execute("insert into orchestration_v2_projection_messages values (?,?,?,?)",
                        (tid, "user", req, json.dumps({"text": user_brief})))
        if assistant_out:
            con.execute("insert into orchestration_v2_projection_messages values (?,?,?,?)",
                        (tid, "assistant", upd, json.dumps({"text": assistant_out})))
        if failure:
            con.execute("insert into orchestration_v2_projection_turn_items values (?,?,?,?,?,?)",
                        (tid, f"run-{tid}", 1, "error", "failed", json.dumps({"failure": failure})))

    add_thread(
        "t-run", "ws-acme", "Next unit on p-run", "running",
        now - timedelta(minutes=3), now - timedelta(minutes=78),
        "worker-1", "gemini-3.8-flash-high",
        user_brief="Implement SEPA mandate retry backoff with idempotency keys.",
        assistant_out="Running pytest tests/test_sepa_retry.py — 14 passed, 1 fixture update pending.",
    )
    add_thread(
        "t-wait", "ws-acme", "Next unit on p-wait", "waiting",
        now - timedelta(minutes=35), now - timedelta(hours=3, minutes=12),
        "worker-1", "gemini-3.8-flash-high",
        user_brief="Confirm VAT reverse-charge PDF layout.",
        assistant_out="Waiting on Inbox d45: Should reverse-charge lines go in a separate table?",
        waiting_req=True,
    )
    add_thread(
        "t-stalled", "ws-acme", "Next unit on p-stalled", "running",
        now - timedelta(hours=2, minutes=24), now - timedelta(hours=3, minutes=18),
        "worker-3", "gemini-3.8-pro",
        user_brief="Persist S3 multipart upload ETags per chunk.",
        assistant_out="No output for 2h 24m (cargo test --package sync-worker hung after disconnect).",
    )
    add_thread(
        "t-quota", "ws-acme", "Next unit on p-quota", "failed",
        now - timedelta(minutes=18), now - timedelta(minutes=52),
        "worker-2", "gemini-3.8-flash-high",
        user_brief="Prune expired OAuth PKCE state rows every 15 minutes.",
        failure={"class": "usage_limit", "message": "429 quota exceeded on Worker-2 / Gemini (out until 19:00 UTC)"},
    )
    add_thread(
        "t-idle", "ws-oss", "Next unit on p-idle", "completed",
        now - timedelta(minutes=40), now - timedelta(minutes=62),
        "opencode-free", "qwen-coder",
        user_brief="Update quickstart documentation snippets to match v2 headers.",
        assistant_out="Last turn finished: PR #19 ready for review, sitting idle.",
    )
    con.commit()
    con.close()


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-control-")
    now = datetime.now(timezone.utc)
    db_path = os.path.join(temp_dir, "statev2.sqlite")
    cache_dir = os.path.join(temp_dir, "caches")
    bin_dir = os.path.join(temp_dir, "bin")
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(bin_dir, exist_ok=True)

    gh = os.path.join(bin_dir, "gh")
    with open(gh, "w", encoding="utf-8") as f:
        f.write("""#!/usr/bin/env python3
import json, sys
argv = sys.argv[1:]
prs = [
    {"number": 142, "title": "SEPA retry backoff", "state": "OPEN", "isDraft": True, "statusCheckRollup": [{"conclusion": "SUCCESS"}], "reviewDecision": ""},
    {"number": 141, "title": "VAT invoice export", "state": "OPEN", "isDraft": True, "statusCheckRollup": [{"conclusion": "SUCCESS"}], "reviewDecision": ""},
    {"number": 79, "title": "S3 multipart checkpoint", "state": "OPEN", "isDraft": True, "statusCheckRollup": [{"status": "IN_PROGRESS"}], "reviewDecision": ""},
    {"number": 315, "title": "OAuth PKCE state cleanup", "state": "OPEN", "isDraft": True, "statusCheckRollup": [{"conclusion": "SUCCESS"}], "reviewDecision": ""},
    {"number": 19, "title": "Refresh quickstart curl examples", "state": "OPEN", "isDraft": False, "statusCheckRollup": [{"conclusion": "SUCCESS"}], "reviewDecision": "APPROVED"},
]
if len(argv) >= 2 and argv[0] == "pr" and argv[1] == "list":
    print(json.dumps(prs))
elif len(argv) >= 2 and argv[0] == "pr" and argv[1] == "view":
    n = int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 142
    hit = next((p for p in prs if p["number"] == n), prs[0])
    print(json.dumps(hit))
elif len(argv) >= 2 and argv[0] == "api":
    if argv[1] == "graphql":
        print(json.dumps({"data": {"open": {"nodes": []}, "merged": {"nodes": []}}}))
    elif argv[1].startswith("search/"):
        print(json.dumps({"total_count": 0, "items": []}))
    else:
        print(json.dumps([]))
""")
    os.chmod(gh, 0o755)

    seed_t3(db_path, now)
    seed_quota(cache_dir, now)
    with open(os.path.join(temp_dir, "environment-id"), "w", encoding="utf-8") as f:
        f.write("env-demo\n")

    env = {
        **os.environ,
        "FACTORY_HOME": temp_dir,
        "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
        **datasource_env(temp_dir, FACTORY_T3_DB=db_path, FACTORY_T3_CACHE_DIR=cache_dir),
    }
    os.environ["FACTORY_HOME"] = temp_dir
    for k, v in env.items():
        if k.startswith("FACTORY_"):
            os.environ[k] = v

    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": ["/w/acme-app"], "repos": ["acme/app"]},
        "oss": {"name": "OSS", "workspaces": ["/w/acme-oss"], "repos": ["acme/oss-cli"]},
    })
    config.set_value("assign.dispatcher", "t-disp")
    config.set_value("t3.url", "https://t3.example.test")
    config.set_value("office.publicProducts", '["oss"]', as_json=True)

    def add_proj(pid, prod="acme", phases=None, prs=None, created_days_ago=5, prio=1):
        store.save_project({
            "id": pid,
            "product": prod,
            "kind": "build",
            "name": f"Project {pid}",
            "prio": prio,
            "phases": phases if phases is not None else [
                {"name": "P1", "total": 3, "merged": 1, "inPR": 1, "blocked": 0,
                 "start": "2026-11-01", "due": "2026-12-15"},
            ],
            "prs": prs or [],
            "createdAt": iso(now - timedelta(days=created_days_ago)),
            "history": {},
        })

    add_proj("p-run", "acme", prs=["acme/app#142"], prio=1)
    add_proj("p-wait", "acme", prs=["acme/app#141"], prio=2)
    add_proj("p-stalled", "acme", prs=["acme/app#79"], prio=3)
    add_proj("p-quota", "acme", prs=["acme/app#315"], prio=4)
    add_proj("p-idle", "oss", prs=["acme/oss-cli#19"], prio=5)
    add_proj("p-q1", "acme", prio=1)
    add_proj("p-q2", "oss", phases=[], created_days_ago=8, prio=2)

    store.write("roadmap.json", {
        "sources": {},
        "items": [
            {"id": "ACME-1", "product": "acme", "lane": "now", "rank": 1, "source": "factory", "project": "p-q1", "title": "Invoice PDF layout"},
            {"id": "ACME-2", "product": "acme", "lane": "now", "rank": 2, "source": "factory", "project": "p-run", "title": "SEPA retry"},
        ],
    })
    store.write("inbox.json", {
        "seq": 1,
        "resolved": [],
        "items": [
            {"id": "d45", "project": "p-wait", "kind": "action",
             "title": "Confirm reverse-charge VAT PDF layout",
             "options": [["a", "Separate table"], ["b", "Inline lines"]],
             "at": iso(now - timedelta(hours=3)), "thread": "t-wait"},
        ],
    })
    store.save_autopilot({
        "paused": False,
        "pausedAt": None,
        "daily_cap": 12,
        "projects": {
            "p-run": autopilot.make_entry("t-run", goal="Ship SEPA retry", enabled=True),
            "p-idle": autopilot.make_entry("t-idle", goal="Refresh v2 docs", enabled=False),
        },
    })
    pm.set_auto(busy=6, cap=12, by="owner")
    budget.set_monthly("oss", 100.0)

    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], env=env, stdout=subprocess.DEVNULL)
    return {"factoryHome": temp_dir, "key": store.key(), "bin": bin_path, "env": env}


def main():
    info = setup_temp_factory()
    off = os.path.join(info["factoryHome"], "dispatcher-off")
    assign.dispatcher = lambda: None if os.path.exists(off) else "t-disp"
    relay.trigger_delivery_async = lambda: None
    budget.mtd_spend = lambda **kw: {"byProduct": {"oss": 120.0}, "byAccount": {}, "unattributedUsd": 0.0,
                                     "accountUnattributedUsd": 0.0, "warnings": []}  # OSS is over its cap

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
