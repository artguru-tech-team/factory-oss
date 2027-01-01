#!/usr/bin/env python3
"""Setup for the GTM > Overview, Focus mode, and Turn on GTM by hand browser test."""
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import board, build, gtm, gtm_batch, serve, skills, sources, store, t3, tokens

NOW = datetime.now(timezone.utc)
DAY10 = NOW - timedelta(days=9)
DAY100 = NOW - timedelta(days=99)


def main():
    home = tempfile.mkdtemp(prefix="gtm-overview-browser-")
    os.environ["FACTORY_HOME"] = home
    for pid, name in (
        ("acme-tips", "Acme Tips"),
        ("acme-market", "Acme Market"),
        ("acme-shop", "Acme Shop"),
        ("acme-off", "Acme Off"),
    ):
        prods = store.products()
        prods[pid] = {"id": pid, "name": name, "repos": [f"acme/{pid}"], "workspaces": [f"/tmp/{pid}"]}
        store.write("products.json", prods)

    measured = {
        "source": "analytics export", "window": "8 weeks",
        "metrics": {"users": {"label": "Users", "value": 14200}, "active": {"label": "Active users", "value": 3900}},
        "traffic": [{"label": "Search", "value": 800}],
        "actions": {"reddit": 40, "pitch": 11, "post": 24, "community": 5},
    }

    # 1. acme-tips: live product with kept baseline (c6), day-100 community channel, and Focus mode batch
    gtm.turn("acme-tips", True, now=DAY100)
    gtm.set_stage("acme-tips", "live", now=DAY100)
    gtm.baseline_set("acme-tips", measured, now=DAY100)
    gtm.goal_set("acme-tips", 500, unit="active users", base_metric="active")
    gtm.goal_log("acme-tips", 3900, now=DAY10)
    gtm.set_circle("acme-tips", 2)
    gtm.set_channel("acme-tips", "reddit", True, now=DAY10)
    gtm.log_action("acme-tips", "reddit", 6, now=NOW)
    gtm.set_channel("acme-tips", "pitch", True, now=DAY10)
    gtm.set_channel("acme-tips", "community", True, now=DAY100)
    gtm.log_action("acme-tips", "community", 100, now=NOW)

    gtm_batch.propose("acme-tips", [
        {"id": "p1", "type": "pitch", "title": "Lena T. (unverified)", "why": "Guessed email",
         "draft": "Hi Lena, want to test one small skill pack?",
         "addr": {"state": "unverified", "source": "guess"}},
        {"id": "r1", "type": "reddit", "title": "r/ExampleTools: prompt reuse", "why": "Fits voice",
         "draft": "Keep each task in one small skill file. What repeats most for you?"},
        {"id": "s1", "type": "post", "title": "Post: One skill, one task", "why": "Real example",
         "draft": "One skill, one task. Paste a brief note and get the missing questions.", "at": "Today 11:00"},
    ])

    # 2. acme-market: live product where owner chose No baseline (c5)
    gtm.turn("acme-market", True, now=DAY10)
    gtm.set_stage("acme-market", "live", now=DAY10)
    gtm.baseline_set("acme-market", measured, now=DAY10)
    gtm.goal_set("acme-market", 25, unit="active brands", base_metric="active")
    gtm.goal_log("acme-market", 3900, now=DAY10)
    gtm.baseline_skip("acme-market", now=NOW)
    gtm.set_channel("acme-market", "reddit", True, now=DAY10)
    gtm.log_action("acme-market", "reddit", 3, now=NOW)

    # 3. acme-shop: new launch counting from zero (c6)
    gtm.turn("acme-shop", True, now=DAY10)
    gtm.set_stage("acme-shop", "new", now=DAY10)
    gtm.baseline_set("acme-shop", zero=True, now=DAY10)
    gtm.goal_set("acme-shop", 100, unit="paying customers")
    gtm.goal_log("acme-shop", 23, now=NOW)
    gtm.set_channel("acme-shop", "post", True, now=DAY10)
    gtm.log_action("acme-shop", "post", 4, now=NOW)

    # 4. acme-off stays off to verify empty state and Turn on GTM by hand dialog

    with mock.patch.object(t3, "connect", side_effect=OSError("no t3")), \
            mock.patch.object(sources, "prs_for", return_value={}), \
            mock.patch.object(sources, "run_lane", return_value=([], [])), \
            mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
            mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}), \
            mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, None)), \
            mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], [])):
        build.render(build.collect())

    key = store.key()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={key}", "factoryHome": home}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
