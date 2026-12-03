#!/usr/bin/env python3
"""Setup for the Changelog browser test: temp FACTORY_HOME, neutral fixtures, free port."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import comms, release, serve, store, t3
from tests import datasource_env


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(empty):
    home = tempfile.mkdtemp(prefix="factory-changelog-")
    os.environ["FACTORY_HOME"] = home
    db = os.path.join(home, "statev2.sqlite")
    con = sqlite3.connect(db)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.commit()
    con.close()
    os.environ.update(datasource_env(home, FACTORY_T3_DB=db))
    cli = [os.path.join(os.path.dirname(__file__), "..", "bin", "factory")]

    prods = ("web",) if empty else ("web", "app", "core", "idleprod")
    for name in prods:
        subprocess.check_call(cli + ["product", "set", name, "--name", name.title(), "--repo", "acme/" + name],
                              stdout=subprocess.DEVNULL)
        subprocess.check_call(cli + ["release", "product", "add", name, "--repo", "acme/" + name, "--flow", "pr",
                                     "--project", name, "--display-name", name.title(), "--flow-label", "develop -> main"],
                              stdout=subprocess.DEVNULL)

    if not empty:
        now = datetime.now(timezone.utc)
        t_roll = iso(now - timedelta(minutes=15))
        t_reland = iso(now - timedelta(hours=2))
        t_rb = iso(now - timedelta(hours=6))
        t_web_pending = iso(now - timedelta(hours=7))
        t_core = iso(now - timedelta(hours=8))
        t_web = iso(now - timedelta(days=1))
        t_app = iso(now - timedelta(days=2))
        t_old = iso(now - timedelta(days=3))

        rel = release.release()
        rel["products"]["web"]["comms"] = {"langs": ["en", "fr"], "audiences": ["users"]}
        rel["products"]["app"]["comms"] = {"langs": ["en"], "audiences": ["users"]}
        rel["holds"] = {
            "app": {"since": t_rb, "issue": "Reverted due to crash — see https://github.com/acme/app/issues/77"},
        }
        rel["journal"] = [
            {"at": t_old, "product": "core", "event": "shipped", "prs": [9], "sha": "000111a", "note": ""},
            {"at": t_app, "product": "app", "event": "shipped", "prs": [201, 202], "sha": "222333b", "note": ""},
            {"at": t_web, "product": "web", "event": "shipped", "prs": [101, 102], "sha": "444555c", "note": "", "repo": "acme/web"},
            {"at": t_core, "product": "core", "event": "shipped", "prs": [301], "sha": "666777d", "note": "", "repo": "acme/core"},
            {"at": t_web_pending, "product": "web", "event": "shipped", "prs": [103, 104], "sha": "777888d", "note": "", "repo": "acme/web"},
            {"at": t_rb, "product": "app", "event": "rolled-back", "prs": [201], "sha": "222333b",
             "note": "Reverted due to crash — see https://github.com/acme/app/issues/77", "repo": "acme/app"},
            {"at": t_reland, "product": "app", "event": "relanded", "prs": [201], "sha": "888999e",
             "note": "Fixed with guard check"},
            {"at": t_roll, "product": "web", "event": "started", "prs": [105], "sha": "aaabbb1",
             "note": "Deploying and watching error monitors", "repo": "acme/web"},
        ]
        rel["queue"] = {
            "at": iso(now),
            "products": {
                "web": {
                    "at": iso(now),
                    "pipe": {"dev": [
                        {"number": 106, "title": "feat: bulk row actions (FEAT-10 P1)", "mergedAt": iso(now - timedelta(hours=1))},
                        {"number": 107, "title": "chore: bump lint (Unit 2)", "mergedAt": iso(now - timedelta(hours=2))},
                    ]},
                },
                "app": {"at": iso(now), "pipe": {"dev": [{"number": 203, "title": "[agent] fix: guard null check (#200)", "mergedAt": iso(now - timedelta(hours=1))}]}},
                "core": {"at": iso(now), "pipe": {"dev": []}},
                "idleprod": {"at": iso(now), "pipe": {"dev": []}},
            },
        }
        release.save_release(rel)

        cm = comms.comms()
        cm["changelogs"] = {
            f"core@{t_old}": {
                "product": "core", "at": t_old, "items": [
                    {"n": 9, "title": "fix: secret legacy thing", "url": "https://github.com/acme/legacy-core/pull/9",
                     "group": "internal", "user": False, "copy": {}},
                ],
            },
            f"app@{t_app}": {
                "product": "app", "at": t_app, "repo": "acme/app", "items": [
                    {"n": 201, "title": "fix: push badge reset", "url": "https://github.com/acme/app/pull/201",
                     "repo": "acme/app", "group": "fixed", "user": True, "copy": {}},
                    {"n": 202, "title": "PR #202", "unreadable": True, "reason": "PR could not be read",
                     "repo": "acme/app", "group": "internal", "user": False, "copy": {}},
                ],
            },
            f"web@{t_web}": {
                "product": "web", "at": t_web, "repo": "acme/web", "items": [
                    {"n": 101, "title": "[claude] feat: instant csv export", "url": "https://github.com/acme/web/pull/101",
                     "repo": "acme/web", "group": "new", "user": True,
                     "copy": {"en": "Added instant CSV export.", "fr": "Export CSV instantane ajoute."}},
                    {"n": 102, "title": "chore: update linter rules", "url": "https://github.com/acme/web/pull/102",
                     "repo": "acme/web", "group": "internal", "user": False, "copy": {}},
                ],
            },
            f"core@{t_core}": {
                "product": "core", "at": t_core, "repo": "acme/core", "items": [
                    {"n": 301, "title": "fix: cache key collision", "url": "https://github.com/acme/core/pull/301",
                     "repo": "acme/core", "group": "internal", "user": False, "copy": {}},
                ],
            },
        }
        cm["plain"] = {
            "acme/app#201": {"text": "The badge count now clears once you open a message.", "by": "t-a", "at": t_app,
                             "checkedBy": "t-b", "checkedAt": t_app},
            "acme/web#102": {"text": "Our code checks are stricter than before.", "by": "t-a", "at": t_web},
        }
        comms.save_comms(cm)

    subprocess.check_call(cli + ["build"], stdout=subprocess.DEVNULL)
    return store.key()


def main():
    key = seed("empty" in sys.argv[1:])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={key}", "key": key, "port": port,
                                 "factoryHome": os.environ["FACTORY_HOME"]}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
