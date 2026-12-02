#!/usr/bin/env python3
"""Setup for the Action levels browser test: the Autopilot test's temp FACTORY_HOME, plus a second product, two
things the PM did alone and one choice applied by default, then serve the built page."""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import levels, serve, store
from tests.setup_autopilot_browser import iso, setup_temp_factory


def _seed_approvals(action, count, now, *, product=None, project=None, target_prefix="t"):
    """Seed `count` clean approved asks for `action` inside the 30-day window."""
    for i in range(count):
        at = now - timedelta(days=20) + timedelta(hours=i)
        verdict, ask_id = levels.check_in(action, f"{target_prefix}-{i}", product=product, project=project, now=at,
                                          title=f"Approve {action} {i}")
        assert verdict == "ask", (action, verdict)
        answers = store.read("answers.json", {})
        answers[ask_id] = {"choice": "approve", "note": "", "at": iso(at + timedelta(minutes=5))}
        store.write("answers.json", answers)
        v2, _ = levels.check_in(action, f"{target_prefix}-{i}", product=product, project=project, now=at + timedelta(minutes=10))
        assert v2 == "approved", (action, v2)


def main():
    info = setup_temp_factory()
    run = lambda *a: subprocess.check_call([info["bin"], *a], env=info["env"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run("product", "set", "web", "--name", "Web", "--repo", "o/web")
    run("project", "add", "shop", "--product", "web", "--kind", "build", "--name", "Shop")
    run("project", "add", "longp", "--product", "web", "--kind", "build",
        "--name", "Extremely Long Project Label That Would Overflow Scope Bar At 390px")
    for pid in ("shop", "longp"):
        p = store.find_project(pid)
        p.update(phases=[{"name": "A", "total": 3, "start": "2026-10-20", "due": "2026-10-31", "merged": 1, "inPR": 0, "blocked": 0}])
        store.save_project(p)

    now = datetime.now(timezone.utc)
    levels.set_level("relaunch-agent", "ask", by="owner")
    _seed_approvals("relaunch-agent", levels.EARNED_AUTONOMY["min_approved"], now, product="bk", target_prefix="rel")
    # Seed 14 clean approvals on project rel for design-default (global allowed) without leaving an initial override
    levels.set_level("design-default", "ask", project="rel", by="owner")
    _seed_approvals("design-default", levels.EARNED_AUTONOMY["min_approved"], now, project="rel", target_prefix="dd")
    levels.reset_level("design-default", project="rel", by="owner")
    # rollback-release is ask by default: 14 clean approvals on bk (used for 390px product accept) plus 1 decline on web
    # so global shows only relaunch-agent as an upgrade suggestion and web starts with zero overrides.
    _seed_approvals("rollback-release", levels.EARNED_AUTONOMY["min_approved"], now, product="bk", target_prefix="rb")
    _, dec_id = levels.check_in("rollback-release", "rb-web-dec", product="web", now=now - timedelta(days=5),
                                title="Approve rollback-release web")
    answers = store.read("answers.json", {})
    answers[dec_id] = {"choice": "notnow", "note": "", "at": iso(now - timedelta(days=5))}
    store.write("answers.json", answers)
    levels.check_in("rollback-release", "rb-web-dec", product="web", now=now - timedelta(days=4))

    at = iso(now - timedelta(hours=2))
    did = [{"rule": "keep", "kind": "keep", "target": "bk:launch1", "title": "Keep Fast search 2.0", "why": "Day 7 was green: 0 new errors.",
            "at": at, "verdictAt": at},
           {"rule": "unit", "kind": "unit", "target": "shop", "title": "Next unit on Shop", "why": "Unit 1 of 3 merged.",
            "at": iso(now - timedelta(hours=1)), "thread": "Shop unit 2"}]
    store.write("pm.json", {"snoozed": {}, "lastSweep": {}, "auto": {"cap": 3, "busy": 0},
                            "sent": {"unit:shop": {"by": "pm", "at": iso(now), "title": "Shop unit 2"}},
                            "launches": {"bk:launch1": {"verdict": {"by": "keep", "at": at, "verdict": "keep"}}},
                            "runs": [{"at": at, "total": 0, "counts": {}, "checked": {"projects": 2, "prototypes": 0}, "did": did}]})
    run("ask", "--project", "ds", "--kind", "applied", "--title", "Pagination on the events list",
        "--option", "cursor=Cursor pages, 25 per page", "--option", "offset=Offset pages, 50 per page", "--reco", "cursor",
        "--why", "The log only grows, so a cursor never repeats a row.")
    run("build")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={info['key']}", "factoryHome": info["factoryHome"]}) + "\n")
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
