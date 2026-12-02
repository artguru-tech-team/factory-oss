#!/usr/bin/env python3
"""Setup for the Features browser test (U6 + U7): a temp FACTORY_HOME seeded with acme
projects and features spanning every stage (proto running, validate gate, build running,
build failed, review running, merge gate, released, and an empty project), plus a built
dashboard and local HTTP server. Prints one JSON line with URL and paths; serves until killed.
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
from factory import assign, comms, release, relay, serve, store, t3
from tests import datasource_env

NOW = datetime.now(timezone.utc)


def ago(hours=0, days=0):
    return store.iso(NOW - timedelta(days=days, hours=hours))


def day(offset):
    return (NOW + timedelta(days=offset)).date().isoformat()


def phase(name, merged, total, due):
    return {"name": name, "merged": merged, "inPR": 0, "blocked": 0, "total": total, "start": day(-20), "due": due}


def save_proj(pid, name, phases, **kw):
    store.save_project({
        "id": pid, "product": "acme", "kind": "build", "name": name, "feat": "", "prio": None,
        "next": [], "prs": [], "match": [], "createdAt": ago(days=10), "phases": phases,
        "scopes": [], "added": 0,
        "history": {NOW.date().isoformat(): [sum(p["total"] for p in phases), sum(p["merged"] for p in phases)]},
        **kw,
    })


def save_feat(fid, idea, project, at, cur, since_h, born_h, **kw):
    rec = {
        "id": fid, "idea": idea, "repo": "acme/app", "project": project, "product": "acme",
        "at": at, "cur": cur, "run_id": f"title:feature {fid}", "proto_id": None, "pr": None,
        "merged": False, "release": None, "ask_id": None, "rev": 0, "msg": None,
        "snooze_until": None, "born": ago(hours=born_h), "since": ago(hours=since_h),
        "history": [{"at": ago(hours=born_h), "event": "created", "stage": "idea"}],
        "own": {}, "took": {}, **kw,
    }
    store.write(f"features/{fid}.json", rec)
    return rec


def seed():
    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": [], "repos": ["acme/app"], "run_labels": []},
    })
    save_proj("disputes", "Audit log: who changed what", [phase("Build", 2, 4, day(5))])
    save_proj("healthy", "Gift cards for shops", [phase("Build", 5, 14, day(10))])
    save_proj("kyc-lock", "Lock SSO: require SSO for admins", [phase("Build", 1, 4, day(20))])
    save_proj("empty-proj", "Empty project for new feature", [])  # a new project with no plan yet is still shown

    store.write_text(
        "protos/acme-f1-export-audit-log-as-csv/v1.html",
        "<!doctype html><title>Export audit log</title><p>Prototype v1</p>",
    )
    store.write_text(
        "protos/acme-f9-bulk-audit-export/v1.html",
        "<!doctype html><title>Bulk audit export</title><p>Prototype v1</p>",
    )
    store.save_protos([
        {
            "id": "acme-f1-export-audit-log-as-csv",
            "product": "acme",
            "feature": "f1 Export audit log as CSV",
            "project": "disputes",
            "versions": [{
                "v": 1, "status": "waiting", "date": ago(hours=26),
                "file": "protos/acme-f1-export-audit-log-as-csv/v1.html",
                "note": "CSV export flow with filters and download state.",
                "look_at": ["Column selection"], "decisions": None,
                "sent_back_reason": None, "pr": None, "agent": None, "thread": None,
            }],
        },
        {
            "id": "acme-f9-bulk-audit-export",
            "product": "acme",
            "feature": "f9 Bulk audit export",
            "project": "disputes",
            "versions": [{
                "v": 1, "status": "waiting", "date": ago(hours=12),
                "file": "protos/acme-f9-bulk-audit-export/v1.html",
                "note": "Bulk export across audit logs.",
                "look_at": ["Column order"], "decisions": None,
                "sent_back_reason": None, "pr": None, "agent": None, "thread": None,
            }],
        },
    ])

    val_ask = store.add_ask_item(
        "disputes", "action", 'Validate the prototype of "Export audit log as CSV"',
        "Validate prototype", "Prototype ready for review.",
        [["a", "Validated in Prototypes"], ["b", "Sent back"]], "a", "Prototype ready",
        sender="feature", thread=None, at=ago(hours=26),
    )
    val_ask2 = store.add_ask_item(
        "disputes", "action", 'Validate the prototype of "Bulk audit export"',
        "Validate prototype", "Prototype ready for review.",
        [["a", "Validated in Prototypes"], ["b", "Sent back"]], "a", "Prototype ready",
        sender="feature", thread=None, at=ago(hours=12),
    )
    merge_ask = store.add_ask_item(
        "healthy", "action", "Merge PR #412: Gift card balance email",
        "Merge and release", "PR #412 on acme/app passed the review loop.",
        [["merge", "Merge"], ["notnow", "Not now"]], "merge", "Review clean",
        sender="feature", thread=None, at=ago(hours=5),
    )

    save_feat("f1", "Export audit log as CSV", "disputes", 2, "wait", since_h=26, born_h=30,
              proto_id="acme-f1-export-audit-log-as-csv", ask_id=val_ask["id"],
              took={"idea": 0.2, "proto": 3.1})
    save_feat("f2", "Filter audit log by user", "disputes", 4, "run", since_h=1.5, born_h=60,
              pr=408, took={"idea": 0.3, "proto": 2.4, "built": 9.0}, own={"validated": 4.0})
    save_feat("f3", "Gift card balance email", "healthy", 6, "wait", since_h=5, born_h=96,
              pr=412, ask_id=merge_ask["id"],
              took={"idea": 0.2, "proto": 2.8, "built": 11.0, "reviewed": 5.5}, own={"validated": 3.0})
    save_feat("f4", "Gift card refund to wallet", "healthy", 3, "fail", since_h=3.2, born_h=50,
              msg="2 of 41 tests fail (refund rounding).", fail_kind="error",
              took={"idea": 0.2, "proto": 2.5}, own={"validated": 6.0})
    save_feat("f5", "Require SSO for contractors", "kyc-lock", 1, "run", since_h=0.7, born_h=1,
              took={"idea": 0.2})
    save_feat("f6", "Admin session timeout", "kyc-lock", 3, "run", since_h=2, born_h=40,
              took={"idea": 0.2, "proto": 2.9}, own={"validated": 2.0})
    save_feat("f7", "SSO sign-in failure alerts", "kyc-lock", 7, "done", since_h=46, born_h=120,
              merged=True, pr=398, release="https://github.com/acme/app/releases/tag/feature-f7",
              took={"idea": 0.2, "proto": 3.0, "built": 12.0, "reviewed": 4.0},
              own={"validated": 6.0, "released": 1.2})
    save_feat("f8", "Gift card expiry reminder", "healthy", 6, "fail", since_h=2.0, born_h=80,
              pr=415, msg="PR #415 CI failed: unit",
              took={"idea": 0.2, "proto": 2.1, "validated": 1.5, "built": 8.0, "reviewed": 3.0},
              own={"validated": 1.5})
    save_feat("f9", "Bulk audit export", "disputes", 2, "wait", since_h=12, born_h=16,
              proto_id="acme-f9-bulk-audit-export", ask_id=val_ask2["id"],
              took={"idea": 0.1, "proto": 2.2})
    store.write("features/seq.json", {"seq": 9})

    run_entry = {
        "at": ago(hours=0), "total": 0, "counts": {},
        "checked": {"projects": 4, "prototypes": 1, "launches": 0},
        "unread": [], "did": [], "held": [],
    }
    store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "runs": [run_entry], "stages": {}, "launches": {}, "roadmaps": {}})
    store.write("release.json", dict(release.DEFAULT_RELEASE, products={}, journal=[]))


def setup_temp_factory():
    temp_dir = tempfile.mkdtemp(prefix="factory-features-")
    os.environ["FACTORY_HOME"] = temp_dir
    bin_dir = os.path.join(temp_dir, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    gh = os.path.join(bin_dir, "gh")
    shutil.copyfile(os.path.join(os.path.dirname(__file__), "fake_gh_board.py"), gh)
    os.chmod(gh, 0o755)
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
    assign.dispatcher = lambda: "t-dispatcher"
    relay.trigger_delivery_async = lambda: None
    comms.pr_facts = lambda repo, ns: {}
    release.unreleased_prs = lambda cfg, **kw: ([], "sha", [])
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
