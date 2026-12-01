#!/usr/bin/env python3
"""Setup for the Cost per PR and issue (Usage tab) browser test.

Creates an isolated temp FACTORY_HOME with strictly placeholder repos,
projects, T3 threads, Claude usage cache, and mocked PR/issue history.
Prints one JSON line with the URL; serves until killed.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import build, serve, sources, store, t3, tokens
from tests import datasource_env

NOW = datetime.now(timezone.utc)


def ago(days=0, hours=0, minutes=0):
    return store.iso(NOW - timedelta(days=days, hours=hours, minutes=minutes))


def _pr_link(repo, num, branch="feat/work"):
    return {
        "host": "github.com",
        "repository": repo,
        "number": num,
        "url": f"https://github.com/{repo}/pull/{num}",
        "source": "created",
        "linkedAt": ago(days=1),
        "snapshot": {"state": "merged", "headBranch": branch},
        "stack": None,
    }


def _issue_link(repo, num):
    return {
        "tracker": "github",
        "host": "github.com",
        "scope": repo,
        "key": str(num),
        "projectId": "p-acme",
        "url": f"https://github.com/{repo}/issues/{num}",
        "source": "agent",
        "linkedAt": ago(days=1),
        "displayKey": f"#{num}",
        "title": f"Issue {num}",
    }


def seed_t3_db(db_path):
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p-acme", "/w/acme", None))
    con.execute("insert into projection_projects values (?,?,?)", ("p-beta", "/w/beta", None))

    def add_thread(tid, pid, title, sid, model="claude-opus-4-6", branch="",
                   prs=(), issues=(), hours_ago=8):
        seen = ago(hours=hours_ago)
        created = ago(days=2)
        payload = {
            "model": model,
            "branch": branch,
            "pullRequests": list(prs),
            "issues": list(issues),
        }
        con.execute(
            "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
            (tid, pid, title, created, seen, None, None, json.dumps(payload)),
        )
        con.execute(
            "insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
            (tid, f"run-{tid}", "completed", seen, seen, json.dumps({"modelSelection": {"model": model}}), "claudeAgent"),
        )
        con.execute(
            "insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
            (tid, model, "claudeAgent", seen),
        )
        con.execute(
            "insert into orchestration_v2_projection_provider_threads values (?,?,?)",
            (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": sid}, "sessionId": sid, "updatedAt": seen})),
        )

    add_thread("t-build-142", "p-acme", "Build webhook retries for acme-web", "s-build-142",
               model="claude-opus-4-6", branch="feat/webhook-retries",
               prs=[_pr_link("acme/acme-web", 142, "feat/webhook-retries")], hours_ago=5)
    add_thread("t-rev-142", "p-acme", "Review webhook retries PR #142", "s-rev-142",
               model="claude-sonnet-4-6", branch="feat/webhook-retries",
               prs=[_pr_link("acme/acme-web", 142, "feat/webhook-retries")], hours_ago=4)
    add_thread("t-tri-88", "p-acme", "Triage retry backoff issue #88", "s-tri-88",
               model="claude-sonnet-4-6", issues=[_issue_link("acme/acme-web", 88)], hours_ago=6)
    add_thread("t-branch-138", "p-acme", "Implement rate limiter middleware", "s-branch-138",
               model="claude-sonnet-4-6", branch="feat/rate-limiter", hours_ago=48)
    add_thread("t-tri-91", "p-acme", "Triage duplicate email template request", "s-tri-91",
               model="claude-sonnet-4-6", issues=[_issue_link("acme/acme-web", 91)], hours_ago=72)
    add_thread("t-part-131a", "p-beta", "Build CLI export subcommand", "s-part-131a",
               model="claude-opus-4-6", prs=[_pr_link("acme/beta-cli", 131, "feat/cli-export")], hours_ago=96)
    add_thread("t-part-131b", "p-beta", "Review CLI export subcommand", "s-part-131b",
               model="claude-sonnet-4-6", prs=[_pr_link("acme/beta-cli", 131, "feat/cli-export")], hours_ago=95)
    add_thread("t-shared-118", "p-acme", "Refactor session cookie parser across PRs", "s-shared-118",
               model="claude-sonnet-4-6",
               prs=[_pr_link("acme/acme-web", 118, "feat/cookie-a"),
                    _pr_link("acme/acme-web", 119, "feat/cookie-b")],
               hours_ago=280)

    con.commit()
    con.close()


def seed_usage_cache(cache_path):
    sessions = [
        "s-build-142",
        "s-rev-142",
        "s-tri-88",
        "s-branch-138",
        "s-tri-91",
        "s-part-131a",
        "s-shared-118",
    ]
    models = ["claude-opus-4-6", "claude-sonnet-4-6"]

    def ms(hours_ago):
        return int((NOW - timedelta(hours=hours_ago)).timestamp() * 1000)

    # v17 row layout: [ms, model, session, input, cache read, cache write, output, reasoning, dedupe key, ..., 1h cache write]
    rows = [
        # s-build-142 (opus)
        [ms(5), 0, 0, 120000, 18000, 45000, 320000, 0, "m-142b", None, 0, None, None, 0],
        # s-rev-142 (sonnet)
        [ms(4), 1, 1, 60000, 9000, 12000, 110000, 0, "m-142r", None, 0, None, None, 0],
        # s-tri-88 (sonnet)
        [ms(6), 1, 2, 24000, 3200, 4000, 28000, 0, "m-88t", None, 0, None, None, 0],
        # s-branch-138 (sonnet)
        [ms(48), 1, 3, 95000, 14000, 18000, 140000, 0, "m-138b", None, 0, None, None, 0],
        # s-tri-91 (sonnet)
        [ms(72), 1, 4, 18000, 2500, 2000, 15000, 0, "m-91t", None, 0, None, None, 0],
        # s-part-131a (opus) — 131b intentionally has no telemetry
        [ms(96), 0, 5, 85000, 11000, 20000, 180000, 0, "m-131a", None, 0, None, None, 0],
        # s-shared-118 (sonnet, 12 days ago — 30d window only)
        [ms(280), 1, 6, 70000, 10000, 8000, 90000, 0, "m-118s", None, 0, None, None, 0],
    ]
    data = {
        "version": 17,
        "scannedAt": ago(minutes=1),
        "sources": {},
        "coveredSince": {},
        "sessions": sessions,
        "models": models,
        "files": {"claude-sess-1": {"s": 100, "m": 1.5, "p": "claude", "r": rows, "t": [], "mr": 0, "o": 100, "gl": 64, "gh": 1, "cs": None}},
    }
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def save_proj(pid, prod, name, match):
    store.save_project({
        "id": pid,
        "product": prod,
        "kind": "build",
        "name": name,
        "feat": f"FEAT-{pid.upper()}",
        "prio": 1,
        "next": ["Ship next milestone"],
        "prs": [],
        "match": match,
        "createdAt": ago(days=20),
        "phases": [{"name": "Delivery", "merged": 2, "inPR": 0, "blocked": 0, "total": 2,
                    "start": (NOW - timedelta(days=15)).date().isoformat(),
                    "due": (NOW + timedelta(days=10)).date().isoformat()}],
        "scopes": [],
        "added": 1,
        "history": {},
    })


def fake_history(repos, now=None, warnings=None, limit=tokens.PR_FETCH_LIMIT):
    prs = [
        {
            "repo": "acme/acme-web",
            "number": 142,
            "title": "Add exponential backoff to webhook delivery",
            "url": "https://github.com/acme/acme-web/pull/142",
            "mergedAt": ago(hours=4),
            "branch": "feat/webhook-retries",
            "body": "Closes #88",
            "closes": [("acme/acme-web", 88)],
        },
        {
            "repo": "acme/acme-api",
            "number": 138,
            "title": "Enforce token-bucket rate limits per workspace",
            "url": "https://github.com/acme/acme-api/pull/138",
            "mergedAt": ago(hours=46),
            "branch": "feat/rate-limiter",
            "body": "",
            "closes": [],
        },
        {
            "repo": "acme/beta-cli",
            "number": 131,
            "title": "Add JSON export command to CLI",
            "url": "https://github.com/acme/beta-cli/pull/131",
            "mergedAt": ago(hours=94),
            "branch": "feat/cli-export",
            "body": "",
            "closes": [],
        },
        {
            "repo": "acme/acme-api",
            "number": 125,
            "title": "Hotfix healthcheck readiness timeout",
            "url": "https://github.com/acme/acme-api/pull/125",
            "mergedAt": ago(hours=130),
            "branch": "fix/healthcheck-timeout",
            "body": "",
            "closes": [],
        },
        {
            "repo": "acme/acme-web",
            "number": 118,
            "title": "Parse signed session cookies (part 1)",
            "url": "https://github.com/acme/acme-web/pull/118",
            "mergedAt": ago(days=12),
            "branch": "feat/cookie-a",
            "body": "",
            "closes": [],
        },
        {
            "repo": "acme/acme-web",
            "number": 119,
            "title": "Validate rotated cookie keys (part 2)",
            "url": "https://github.com/acme/acme-web/pull/119",
            "mergedAt": ago(days=12, hours=1),
            "branch": "feat/cookie-b",
            "body": "",
            "closes": [],
        },
    ]
    issues = [
        {
            "repo": "acme/acme-web",
            "number": 88,
            "title": "Webhook retries stall on 502 responses",
            "url": "https://github.com/acme/acme-web/issues/88",
            "closedAt": ago(hours=4),
            "stateReason": "COMPLETED",
        },
        {
            "repo": "acme/acme-web",
            "number": 91,
            "title": "Allow duplicate email template slugs",
            "url": "https://github.com/acme/acme-web/issues/91",
            "closedAt": ago(hours=70),
            "stateReason": "NOT_PLANNED",
        },
    ]
    return prs, issues


def main():
    tmp = tempfile.mkdtemp(prefix="factory-cost-prs-")
    db_path = os.path.join(tmp, "statev2.sqlite")
    env = {**os.environ, "FACTORY_HOME": tmp, **datasource_env(tmp, FACTORY_T3_DB=db_path)}
    for k, v in env.items():
        os.environ[k] = v
    seed_t3_db(db_path)
    with open(os.path.join(tmp, "environment-id"), "w", encoding="utf-8") as f:
        f.write("env-local-test")

    seed_usage_cache(env["FACTORY_USAGE_CACHE"])

    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/acme-web", "acme/acme-api"], "run_labels": []},
        "beta": {"name": "Beta", "workspaces": ["/w/beta"], "repos": ["acme/beta-cli"], "run_labels": []},
    })
    save_proj("acme-web", "acme", "Acme Web", ["acme-web", "webhook", "cookie"])
    save_proj("acme-api", "acme", "Acme API", ["acme-api", "rate-limiter", "healthcheck"])
    save_proj("beta-cli", "beta", "Beta CLI", ["beta-cli", "cli export"])

    sources.gh_json = lambda *a, **kw: (
        {"createdAt": ago(days=2)} if a and a[0] == "issue"
        else [{"event": "labeled", "created_at": ago(hours=6), "label": {"name": "waiting"}}]
    )
    tokens.fetch_pr_issue_history = fake_history
    build.board_data = lambda products, now, warnings: {
        "cards": [], "fetchedAt": ago(minutes=5), "error": None, "repoErrors": {},
        "auto_promote": True, "max_per_day": 3,
    }
    build.build(now=NOW)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    print(json.dumps({"url": f"http://127.0.0.1:{port}/?k={store.key()}", "factoryHome": tmp}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
