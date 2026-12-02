#!/usr/bin/env python3
"""Setup for the Help, Tooltips, and Measured-Labels browser test.

Creates a self-contained temp FACTORY_HOME with strictly placeholder fixture
data spanning every route in GROUPS (cards, sprint, board, lifecycle, protos,
inbox, queue, release, comms, agents, org, skills, autopilot, supervisor, pm,
growth, support outputs, tokens, quota, spend, jobs, coverage).
Prints one JSON line with the URL; serves until killed.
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
from factory import assign, budget, build, comms, digest, quota, queue, release, relay, serve, sources, store, t3, tokens
from tests import datasource_env

NOW = datetime.now(timezone.utc)


def ago(days=0, hours=0, minutes=0):
    return store.iso(NOW - timedelta(days=days, hours=hours, minutes=minutes))


def day(offset):
    return (NOW + timedelta(days=offset)).date().isoformat()


def phase(name, merged, total, start_off=-20, due_off=10, in_pr=0, blocked=0):
    return {"name": name, "merged": merged, "inPR": in_pr, "blocked": blocked,
            "total": total, "start": day(start_off), "due": day(due_off)}


def save_proj(pid, prod, name, phases, history=None, **kw):
    hist = history if history is not None else {
        day(-10): [sum(p["total"] for p in phases), max(0, sum(p["merged"] for p in phases) - 2)],
        day(-3): [sum(p["total"] for p in phases), max(0, sum(p["merged"] for p in phases) - 1)],
        day(0): [sum(p["total"] for p in phases), sum(p["merged"] for p in phases)],
    }
    store.save_project({
        "id": pid, "product": prod, "kind": "build", "name": name,
        "feat": kw.pop("feat", f"FEAT-{pid.upper()}"), "prio": kw.pop("prio", 1),
        "next": kw.pop("next", ["Finish remaining unit tests"]),
        "prs": kw.pop("prs", []), "match": [], "createdAt": ago(days=12),
        "phases": phases, "scopes": kw.pop("scopes", []), "added": kw.pop("added", 1),
        "history": hist, **kw,
    })


def seed_t3_db(db_path):
    con = sqlite3.connect(db_path)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("p-acme", "/w/acme", None))
    con.execute("insert into projection_projects values (?,?,?)", ("p-beta", "/w/beta", None))
    con.execute("insert into projection_projects values (?,?,?)", ("p-delta", "/w/delta", None))

    def add_thread(tid, pid, title, status, updated, waiting=False, err=None, model="claude-opus-4-6", inst="acct-ok"):
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    (tid, pid, title, updated, updated, None, None, json.dumps({"model": model})))
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    (tid, f"run-{tid}", status, ago(days=3), updated,
                     json.dumps({"modelSelection": {"model": model}, **({"error": err} if err else {})}), inst))
        con.execute("insert into orchestration_v2_projection_provider_sessions values (?,?,?,?)",
                    (tid, model, "claudeAgent", updated))
        con.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                    (tid, "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": tid}, "sessionId": tid})))
        if waiting:
            con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", (tid, "pending"))

    add_thread("t-build", "p-acme", "Build acme-build webhooks", "running", ago(minutes=15), model="claude-opus-4-6", inst="acct-ok")
    add_thread("t-rev", "p-acme", "Review acme-rev PR", "running", ago(hours=1), waiting=True, model="claude-sonnet-4-6", inst="acct-ok")
    add_thread("t-fail", "p-beta", "Fix beta-shipped deploy", "failed", ago(hours=2), err="test run exited 1", inst="acct-warn")
    add_thread("t-quota", "p-delta", "Refactor delta-flow cache", "failed", ago(hours=3), err="rate limit exceeded 429", inst="acct-cap")
    con.commit()
    con.close()


def seed_usage_cache(cache_path):
    month_start = NOW.replace(day=1, hour=0, minute=5, second=0, microsecond=0)
    t1 = max(month_start, NOW - timedelta(hours=18))
    t2 = max(month_start, NOW - timedelta(days=2))
    ms1 = int(t1.timestamp() * 1000)
    ms2 = int(t2.timestamp() * 1000)
    entry = {
        "s": 100, "m": 1.5, "p": "claude",
        "r": [
            [ms1, 0, 0, 14000, 4000, 1200, 3200, 0, "m1", None, 0, None, None, 0],
            [ms2, 1, 1, 9000, 2500, 600, 1800, 0, "m2", None, 0, None, None, 0],
            [ms1, 0, 2, 100000, 0, 0, 14000, 0, "m3", None, 0, None, None, 0],
            [ms1, 0, 3, 100000, 0, 0, 28000, 0, "m4", None, 0, None, None, 0],
        ],
        "t": [], "mr": 0, "o": 100, "gl": 64, "gh": 1, "cs": None,
    }
    data = {
        "version": 17,
        "scannedAt": ago(minutes=5),
        "sources": {},
        "coveredSince": {},
        "sessions": ["t-build", "t-rev", "t-fail", "t-quota"],
        "models": ["claude-opus-4-6", "claude-sonnet-4-6"],
        "files": {"/x/a.jsonl": entry},
    }
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.utime(cache_path, (NOW.timestamp(), NOW.timestamp()))


def seed_skills(skills_dir):
    sdir = os.path.join(skills_dir, "sample-check")
    os.makedirs(sdir, exist_ok=True)
    with open(os.path.join(sdir, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write("---\nname: sample-check\ndescription: Run sample verification checks on builds.\n---\n")


def seed_quota_caches(cache_dir):
    os.makedirs(cache_dir, exist_ok=True)
    checked = ago(minutes=2)
    resets = store.iso(NOW + timedelta(days=3))
    for aid, name, driver, used in (
        ("acct-ok", "Worker 1", "antigravity", 20.0),
        ("acct-warn", "Worker 2", "antigravity", 40.0),
        ("acct-cap", "Worker 3", "claudeAgent", 60.0),
    ):
        label = "Weekly" if driver == "claudeAgent" else "Gemini · Weekly"
        with open(os.path.join(cache_dir, f"{aid}.json"), "w", encoding="utf-8") as f:
            json.dump({
                "instanceId": aid,
                "displayName": name,
                "driver": driver,
                "enabled": True,
                "usageLimits": {"checkedAt": checked, "windows": [{"label": label, "usedPercent": used, "resetsAt": resets}]},
            }, f)


def seed(temp_dir, env):
    seed_quota_caches(env["FACTORY_T3_CACHE_DIR"])
    store.write("products.json", {
        "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/web"], "run_labels": ["acme:bug"]},
        "beta": {"name": "Beta", "workspaces": ["/w/beta"], "repos": ["beta/app"], "run_labels": []},
        "delta": {"name": "Delta", "workspaces": ["/w/delta"], "repos": ["delta/api"], "run_labels": []},
    })
    budget.set_monthly("acme", 20.0)
    budget.set_monthly("beta", 1.0)
    budget.set_monthly("delta", 1.0)
    budget.set_account_monthly("acct-ok", 20.0, by="owner", now=NOW)
    budget.set_account_monthly("acct-warn", 1.0, by="owner", now=NOW)
    budget.set_account_monthly("acct-cap", 1.0, by="owner", now=NOW)

    # Acme covers every sprint column + loop + run
    save_proj("acme-proto", "acme", "Usage metering flow", [phase("Design", 0, 6, -4, 10)],
              feat="ACME-2", history={day(-4): [6, 0], day(0): [6, 0]})
    save_proj("acme-build", "acme", "Webhook delivery queue", [phase("Core", 2, 8, -10, 12, in_pr=1, blocked=1)],
              feat="ACME-1", prio=1)
    save_proj("acme-rev", "acme", "Search filter bar", [phase("UI", 4, 10, -14, 5, in_pr=2)],
              prs=["acme/web#12"])
    save_proj("acme-ship", "acme", "Billing invoice export", [phase("Export", 5, 5, -18, 2)])
    save_proj("acme-done", "acme", "CSV importer", [phase("Import", 6, 6, -20, -2)],
              feat="ACME-5", closedAt=ago(days=2), closeNote="in prod")

    # Loop and run projects
    store.save_project({
        "id": "acme-loop", "product": "acme", "kind": "loop", "name": "Latency loop",
        "feat": "FEAT-LOOP", "metric": "p95_ms", "unit": "ms", "baseline": 400, "target": 200,
        "exps": [["baseline", 400, True], ["cache lookup", 310, True], ["bad pool", 340, False], ["index tune", 240, True]],
        "running": "batch serialize", "lastActive": ago(hours=2), "createdAt": ago(days=10), "next": [],
    })
    store.save_project({
        "id": "acme-run", "product": "acme", "kind": "run", "name": "Support triage lane",
        "feat": "FEAT-RUN", "daily": [[10, 6], [12, 8], [14, 9], [16, 12]],
        "items": [["#101", "Export times out", day(-4), "in progress"], ["#102", "Reset link expires", day(-1), "queued"]],
        "createdAt": ago(days=14), "next": [],
    })

    # Beta and Delta for multi-product viewAll & graphs
    save_proj("beta-shipped", "beta", "Role permissions", [phase("Auth", 4, 4, -14, -1)])
    save_proj("delta-flow", "delta", "Webhook retries", [phase("Workers", 3, 9, -12, 8)])

    store.append_line("updates/acme-build.jsonl", {"at": ago(hours=3), "agent": "ab", "health": "onTrack", "text": "2 units merged"})
    store.write_text("protos/acme-proto-flow/v1.html", "<!doctype html><title>Proto v1</title><p>Draft 1</p>")
    store.write_text("protos/acme-proto-flow/v2.html", "<!doctype html><title>Proto v2</title><p>Draft 2</p>")
    store.write_text("protos/acme-build-proto/v1.html", "<!doctype html><title>Build Proto</title><p>Validated</p>")
    store.save_protos([
        {"id": "acme-proto-flow", "product": "acme", "feature": "Usage metering flow", "project": "acme-proto",
         "versions": [
             {"v": 2, "status": "waiting", "date": ago(days=1), "file": "protos/acme-proto-flow/v2.html",
              "note": "Check table column spacing", "look_at": ["Column alignment"], "decisions": ["Keep dense rows"],
              "sent_back_reason": None, "pr": None, "agent": "ab", "thread": "t-build"},
             {"v": 1, "status": "sent-back", "date": ago(days=3), "file": "protos/acme-proto-flow/v1.html",
              "note": "Initial mockup", "look_at": [], "decisions": None, "sent_back_reason": "Needs summary card",
              "pr": None, "agent": "ab", "thread": "t-build"},
         ]},
        {"id": "acme-build-proto", "product": "acme", "feature": "Webhook delivery queue", "project": "acme-build",
         "versions": [
             {"v": 1, "status": "validated", "date": ago(days=5), "file": "protos/acme-build-proto/v1.html",
              "note": "Approved", "look_at": [], "decisions": None, "sent_back_reason": None,
              "pr": "12", "agent": "ab", "thread": "t-build"},
         ]},
    ])

    # Inbox questions
    store.add_ask_item("acme-build", "urgent", "Choose webhook retry backoff", "Retry curve", "Exponential vs linear.",
                       [["a", "Exponential (1m, 5m, 30m)"], ["b", "Linear (every 5m)"], ["c", "Manual retry only"]],
                       "a", "Exponential protects downstream servers.", "ab", "t-build", at=ago(hours=4))
    store.add_ask_item("delta-flow", "action", "Enable strict schema check?", "Schema check", "Reject malformed payloads.",
                       [["a", "Enable strict"], ["b", "Log warning only"]],
                       "a", "Prevents bad state.", None, None, at=ago(days=1))
    merge_ask = store.add_ask_item("acme-rev", "action", "Merge PR #12 for Search filter bar", "Merge PR #12",
                                   "PR #12 passed CI and review.",
                                   [["merge", "Merge"], ["notnow", "Not now"]],
                                   "merge", "All checks are green.", "ar", "t-rev", at=ago(hours=2))

    # Followed features spanning validate gate, merge gate, failed, moving, and released
    store.write("features/seq.json", {"seq": 5})
    for fid, feat in [
        ("f1", {"id": "f1", "idea": "Usage metering flow", "repo": "acme/web", "project": "acme-proto", "product": "acme",
                "at": 2, "cur": "wait", "proto_id": "acme-proto-flow", "pr": None, "merged": False, "rev": 1,
                "born": ago(days=3), "since": ago(hours=5), "own": {}, "took": {"idea": 0.2, "proto": 2.4}}),
        ("f2", {"id": "f2", "idea": "Search filter autocomplete", "repo": "acme/web", "project": "acme-rev", "product": "acme",
                "at": 6, "cur": "wait", "proto_id": None, "pr": 12, "merged": False, "ask_id": merge_ask["id"],
                "born": ago(days=5), "since": ago(hours=3), "own": {"validated": 0.8},
                "took": {"idea": 0.2, "proto": 2.1, "built": 6.5, "reviewed": 2.0, "pr": 0.6}}),
        ("f3", {"id": "f3", "idea": "Dead-letter retry worker", "repo": "acme/web", "project": "acme-build", "product": "acme",
                "at": 3, "cur": "fail", "msg": "Unit test timed out", "fail_kind": "error", "rechecks": 0,
                "born": ago(days=4), "since": ago(hours=2), "own": {"validated": 1.1},
                "took": {"idea": 0.3, "proto": 3.0}}),
        ("f4", {"id": "f4", "idea": "Rate-limit header tuning", "repo": "delta/api", "project": "delta-flow", "product": "delta",
                "at": 4, "cur": "run", "note": "round 2",
                "born": ago(days=2), "since": ago(hours=1), "own": {"validated": 0.4},
                "took": {"idea": 0.2, "proto": 1.8, "built": 4.2}}),
        ("f5", {"id": "f5", "idea": "CSV bulk invoice export", "repo": "acme/web", "project": "acme-done", "product": "acme",
                "at": 7, "cur": "done", "pr": 11, "merged": True,
                "born": ago(days=6), "since": ago(days=1), "doneAt": ago(days=1),
                "own": {"validated": 1.5, "released": 0.5},
                "took": {"idea": 0.2, "proto": 2.5, "built": 8.0, "reviewed": 3.0, "pr": 0.8, "released": 1.2}}),
    ]:
        store.write(f"features/{fid}.json", feat)

    # History log (for inbox/history and drawer activity)
    store.append_line("log.jsonl", {"at": ago(days=2), "project": "acme-build", "text": "Retry policy approved", "choice": "Exponential", "by": "you"})

    # Autopilot
    store.write("autopilot.json", {"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
        "acme-build": {"thread": "t-build", "goal": "Merge webhook retry workers", "every_hours": 3, "max_per_day": 4,
                       "enabled": True, "events": {"ci": True, "merged": False, "review": True},
                       "checked_at": ago(minutes=10), "held": [], "history": [{"at": ago(hours=1), "result": "nudged"}]},
    }})

    # Roadmap
    store.write("roadmap.json", {"sources": {}, "items": [
        {"id": "ACME-1", "product": "acme", "title": "Webhook delivery queue", "lane": "now", "rank": 1, "source": "factory", "due": day(12)},
        {"id": "ACME-2", "product": "acme", "title": "Usage metering flow", "lane": "now", "rank": 2, "source": "factory", "due": day(10)},
        {"id": "ACME-3", "product": "acme", "title": "Scheduled CSV reports", "lane": "next", "rank": 1, "source": "factory"},
        {"id": "ACME-4", "product": "acme", "title": "Audit log export", "lane": "later", "rank": 1, "source": "factory"},
        {"id": "ACME-5", "product": "acme", "title": "CSV importer", "lane": "done", "rank": 1, "source": "factory", "done": day(-2)},
    ]})

    # Digest & PM
    store.write("digest.json", dict(digest.DEFAULT_DIGEST, enabled=True,
                                    chatwoot={"base_url": "https://support.example.invalid", "account_id": 1, "inboxes": [1]},
                                    history=[{"at": ago(days=1), "conversations": 18, "cost_usd": 0.04,
                                              "result": "Webhook retries (3 tickets)", "error": None, "posted": True}]))
    pm_run = {"at": ago(hours=1), "total": 1, "counts": {"finished": 1}, "checked": {"projects": 7, "prototypes": 2, "launches": 1},
              "unread": [], "did": [{"rule": "unstick", "kind": "unstick", "target": "acme-proto",
                                     "title": "Unstick Usage metering", "why": "Over 14d in Roadmap", "at": ago(hours=1), "thread": "t-build"}],
              "held": []}
    store.write("pm.json", {
        "snoozed": {}, "lastSweep": {}, "runs": [pm_run],
        "stages": {"acme:ACME-1": {"stage": "Building", "at": ago(days=3)}, "acme:ACME-2": {"stage": "Roadmap", "at": ago(days=18)}},
        "launches": {"acme:a1b2c3d": {"at": ago(days=5), "checks": {"d1": {"at": ago(days=4), "chips": [
            {"name": "Comms sent", "state": "y", "detail": "delivered"},
            {"name": "Errors since launch", "state": "y", "detail": "1 (baseline 2)"},
        ]}}}},
        "roadmaps": {"beta": {"at": ago(days=1), "sources": "4 issues", "rows": [
            {"id": "beta-r1", "lane": "now", "title": "Team role presets", "goal": "Faster onboarding", "evidence": "#14", "status": "proposed"}
        ]}},
    })

    # Growth
    store.write("growth.json", {
        "products": {"acme": {"autonomy": "propose", "focus": True}, "beta": {"autonomy": "observe", "focus": False}},
        "weights": {"impact": 1, "confidence": 1, "effort": 1},
        "rules": [{"id": "r1", "label": "No checkout discounts", "tag": "pricing", "product": "acme", "on": True}],
        "metrics": {"acme": {"name": "Weekly active teams", "value": "142", "detail": "+8% vs last week", "source": "analytics", "at": ago(hours=2)}},
        "ideas": [{"id": "g1", "product": "acme", "title": "Add onboarding checklist", "impact": 8, "confidence": 7, "effort": 2,
                   "reversible": True, "tags": ["onboarding"], "status": "proposed", "why": "Low activation on step 2", "guardrail": "0 errors", "metric": "D1 activation"}],
        "decisions": [{"kind": "pick", "idea": {"id": "g1"}}],
        "runs": [{"at": ago(hours=6), "did": ["Read acme analytics (142)"], "trace": ["acme: analytics ok"], "errors": []}],
        "dissent": {}, "log": [{"at": ago(hours=6), "product": "acme", "text": "Proposed g1"}], "money_tags": ["pricing", "billing"],
    })

    # Support outputs
    store.write("support_outputs.json", {"items": [
        {"id": "so-1", "kind": "content", "format": "guide", "title": "Configuring webhook retries", "hook": "Never lose an event when an endpoint restarts.",
         "chats": 4, "flags": ["owner-approval"], "state": "draft"},
        {"id": "so-2", "kind": "faq", "question": "What happens when a rate limit hits?", "answer": "Deliveries back off automatically.",
         "title": "Rate limit backoff FAQ", "chats": 2, "flags": [], "state": "approved"},
    ]})

    # Supervisor + Jobs + Org
    snap = {
        "at": ago(minutes=5),
        "jobs": [{"name": "build", "max_min": 60, "last": ago(minutes=10), "stale": False}],
        "runs": [{"name": "sweep", "window": 60, "ended": ago(minutes=15), "exit": 0, "fails": 0, "late": False, "failing": False, "heartbeat": True}, {"name": "build", "window": 20, "ended": ago(minutes=5), "exit": 0, "fails": 0, "late": False, "failing": False, "heartbeat": False}],
        "health": [{"project": "acme-build", "reported": "onTrack", "computed": "onTrack", "why": "units merged"}],
        "vps": {"disk_pct": 42, "mem_pct": 58, "thresholds": {"disk_warn": 75, "disk_crit": 90, "mem_warn": 80}},
    }
    store.write("supervisor.json", {
        "last_run": ago(minutes=5), "live": True,
        "findings": {"sig-1": {"signature": "sig-1", "status": "open", "severity": "warn", "title": "2 slow checks",
                               "evidence": "queue wait 4m", "action": {"kind": "dispatch", "cmd": "retry"}, "check": "queue", "did": "quiet",
                               "first_seen": ago(hours=4), "last_seen": ago(minutes=5), "actions_at": []}},
        "snapshot": snap,
    })
    store.append_line("events.jsonl", {"type": "update", "at": ago(hours=1), "agent": "pm", "project": "acme-build", "text": "Daily sweep completed"})
    store.append_line("events.jsonl", {"type": "ask", "at": ago(hours=2), "agent": "builder", "project": "acme-build", "text": "Choose backoff"})

    # Board cache + Queue + Release + Comms
    store.write("board-cache.json", {
        "fetchedAt": ago(minutes=20), "error": None, "repoErrors": {},
        "cards": [
            {"id": "acme/web#31", "repo": "acme/web", "repoShort": "web", "num": 31, "product": "acme",
             "title": "Webhook signature header check", "col": "triage", "source": "sentry", "stuck": False, "auto": True},
            {"id": "acme/web#32", "repo": "acme/web", "repoShort": "web", "num": 32, "product": "acme",
             "title": "Export timeout on large filter", "col": "waiting", "source": "support", "stuck": True, "auto": False},
        ],
    })
    store.write("release.json", dict(release.DEFAULT_RELEASE, products={
        "acme": {"repo": "acme/web", "flow": "pr", "base": "develop", "head": "main", "thread": None, "red_paths": [],
                 "project": "acme-build", "mode": "live", "comms": {"langs": ["en"], "audiences": ["users"]},
                 "checks": [{"name": "errors", "kind": "errors", "cmd": ["errors-now"], "baseline_cmd": ["errors-baseline"]}]},
    }, shipped_prs={"acme": [1490]}, journal=[{"at": ago(days=5), "product": "acme", "event": "shipped", "prs": [1490], "sha": "a1b2c3d", "note": ""}],
    queue={
        "at": ago(minutes=10),
        "products": {"acme": {
            "train": {"blocked": False, "days": [[{"number": 12, "title": "Search filter bar", "kind": "feature"}], [], [], []]},
            "pipe": {"open": 1, "dev": [{"number": 1498, "title": "Export CSV", "mergedAt": ago(days=1)}], "rel": [],
                     "prod": {"at": ago(days=5), "sha": "a1b2c3d"}, "health": []},
            "prs": [{"number": 12, "repo": "acme/web", "title": "Search filter bar", "head": "feat/search", "base": "develop",
                     "createdAt": ago(days=2), "updatedAt": ago(hours=2), "review_state": "SUCCESS", "failing_contexts": 0,
                     "mergeable": "MERGEABLE", "author": "acme-bot",
                     "classification": {"group": "ready", "status": "ready", "why": "Checks green", "does": "Merges in next train"}}],
        }},
    }))
    store.write("comms.json", {
        "changelogs": {"acme": [{"key": "cl-1", "at": ago(days=5), "label": "2026-11-24", "sha": "a1b2c3d",
                                 "items": [{"n": 1490, "title": "feat: invoice export", "group": "new", "copy": {"en": "Export invoices in one click."}}]}]},
        "since": {}, "deferred": {}, "relayed": {},
        "jobs": {"f-acme-1490": {"id": "f-acme-1490", "product": "acme", "kind": "feature", "prs": [{"n": 1490}], "status": "sent",
                                 "sent_at": ago(days=4), "recipients": 120, "subject": {"en": "New invoice export"}}},
    })


def main():
    temp_dir = tempfile.mkdtemp(prefix="factory-help-")
    db_path = os.path.join(temp_dir, "statev2.sqlite")
    env = {**os.environ, "FACTORY_HOME": temp_dir, **datasource_env(temp_dir, FACTORY_T3_DB=db_path)}
    for k, v in env.items():
        os.environ[k] = v
    seed_t3_db(db_path)
    seed_usage_cache(env["FACTORY_USAGE_CACHE"])
    seed_skills(env["FACTORY_CLAUDE_SKILLS"])
    seed(temp_dir, env)

    # Mock remote gh calls for build() and live serving
    sources.prs_for = lambda keys, warnings=None: {k: ("Search filter bar", "pass", "Open") for k in keys}
    sources.run_lane = lambda prod, today: (
        [[10, 6], [12, 8], [14, 9], [16, 12]],
        [["#101", "Export times out", day(-4), "in progress"], ["#102", "Reset link expires", day(-1), "queued"]],
    )
    sources.gh_json = lambda *a, **kw: (
        {"createdAt": ago(days=2)} if a and a[0] == "issue"
        else [{"event": "labeled", "created_at": ago(hours=6), "label": {"name": "waiting"}}]
    )
    tokens.fetch_pr_issue_history = lambda repos, now=None, warnings=None, limit=1000: (
        [
            {"repo": "acme/web", "number": 12, "title": "Search filter bar", "url": "https://github.com/acme/web/pull/12",
             "mergedAt": ago(hours=5), "branch": "feat/search", "body": "Closes #101", "closes": [("acme/web", 101)]},
        ],
        [
            {"repo": "acme/web", "number": 101, "title": "Export times out", "url": "https://github.com/acme/web/issues/101",
             "closedAt": ago(hours=5), "stateReason": "COMPLETED"},
        ],
    )
    build.board_data = lambda products, now, warnings: {
        "cards": store.read("board-cache.json", {}).get("cards", []),
        "fetchedAt": ago(minutes=20), "error": None, "repoErrors": {},
        "auto_promote": True, "max_per_day": 3,
    }
    build.build(now=NOW)

    # Mock remote API calls during live serving
    quota.board = lambda needs_claude=False, private=False: {
        "builtAt": ago(minutes=2),
        "accounts": [{"id": "acct-1", "name": "Primary Claude", "driver": "claudeAgent", "stale": False, "checkedAt": ago(minutes=2),
                      "families": {"claude": {"status": "ok", "left": 82, "out": False, "window": "5h", "source": "t3", "at": ago(minutes=2)}}}],
        "route": {"open": 1, "total": 1, "pick": {"label": "Primary Claude · claude", "left": 82}, "later": [], "skipped": []},
        "errors": [],
    }
    queue.collect = lambda *a, **kw: {
        "at": ago(minutes=10),
        "products": {"acme": {
            "train": {"blocked": False, "days": [[{"number": 12, "title": "Search filter bar", "kind": "feature"}], [], [], []]},
            "pipe": {"open": 1, "dev": [{"number": 1498, "title": "Export CSV", "mergedAt": ago(days=1)}], "rel": [],
                     "prod": {"at": ago(days=5), "sha": "a1b2c3d"}, "health": []},
            "prs": [{"number": 12, "repo": "acme/web", "title": "Search filter bar", "head": "feat/search", "base": "develop",
                     "cre": ago(days=2), "upd": ago(hours=2), "rev": "SUCCESS", "fails": 0, "mg": "MERGEABLE",
                     "c": {"group": "ready", "status": "ready", "why": "Checks green"}}],
        }},
    }
    release.unreleased_prs = lambda cfg, **kw: ([{"number": 1498, "title": "Export CSV"}], "abc1234", [])
    comms.pr_facts = lambda repo, ns: {n: {"title": f"PR #{n}"} for n in ns}
    assign.dispatcher = lambda: "t-disp"
    relay.trigger_delivery_async = lambda: None
    relay.is_thread_live = lambda t: bool(t)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={store.key()}", "factoryHome": temp_dir}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
