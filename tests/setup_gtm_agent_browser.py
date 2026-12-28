#!/usr/bin/env python3
"""Setup for the Settings > Agent setup browser test (cases c1-c4, c7, c9, c10)."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import assign, board, build, gtm_setup, packs, relay, serve, skills, sources, store, t3, tokens
from tests.test_gtm_setup import full_proposal


def _market_proposal():
    p = full_proposal("acme-market", stage="live", active=1000, total=4300, age_years=1.5)
    p["baseline"] = {
        "source": "Analytics export", "window": "8 weeks to 2026-12-24",
        "note": "Creators and brands counted apart so the thin side stays visible.",
        "metrics": {"creators": {"label": "Creators registered", "value": 4300},
                    "active": {"label": "Recurring creators", "value": 1000},
                    "brands": {"label": "Active brands, last 90 days", "value": 38}},
        "traffic": [{"label": "Video feeds", "value": 2600}, {"label": "Direct", "value": 1800}],
        "actions": {"reddit": 8, "pitch": 11, "post": 7},
    }
    p["rows"] = [r for r in p["rows"] if r["id"] not in ("goal", "side", "ch:reddit", "r100:reddit")] + [
        {"id": "goal", "kind": "goal", "grp": "sg", "label": "Goal",
         "options": [{"key": "25", "label": "25"}, {"key": "15", "label": "15"}], "token": "25",
         "reason": "25 new active brands is a 66% lift.", "src": "Analytics", "needsOwner": False,
         "extra": {"unit": "new active brands", "baseMetric": "brands"}},
        {"id": "side", "kind": "side", "grp": "ci", "label": "Side to grow first",
         "options": [{"key": "brand", "label": "Brand side (demand)"}, {"key": "creator", "label": "Creator side"}],
         "token": "brand", "reason": "Demand is the thin side: 31% of recurring creators had no campaign.",
         "src": "Analytics", "needsOwner": False},
    ]
    p["analysis"] = {
        "stageFor": "live",
        "first": {"title": "Grow the brand (thin) side first. Circle 1: brands you already worked with",
                  "why": "1,000 recurring creators post monthly (31% had no campaign). Demand is the thin side (38 brands).",
                  "lines": [{"k": "Creators without campaign", "v": "31%"}, {"k": "Recurring per brand", "v": "26 to 1"}]},
        "side": "brand",
        "moves": [
            {"title": "Re-open the 23 brands that tested and stopped", "why": "Quote their campaign results.",
             "metric": "Active brands", "from": "38", "to": "50", "n": "23 messages"},
            {"title": "Pitch small brands with an upcoming launch", "why": "Matches brands that paid.",
             "metric": "New brands/week", "from": "4", "to": "8", "n": "100 pitches"},
            {"title": "Post verified campaign results aimed at brands", "why": "Real view numbers convert.",
             "metric": "Brand demos/week", "from": "3", "to": "7", "n": "100 posts"},
            {"title": "Ask top creators which brands they work with", "why": "Warm intros beat cold pitches.",
             "metric": "Brands via intro", "from": "0", "to": "8", "n": "100 asks"},
        ],
        "not": ["Would not recruit more creators. Supply is not short; extra creators split campaigns."],
        "risks": ["Oversupply lowers earnings per creator.", "With 38 brands, two leaving moves metrics by 5%."],
    }
    return p


def _shop_proposal():
    p = full_proposal("acme-shop", stage="new", active=23, total=23, age_years=0.1)
    p["rows"] = [r for r in p["rows"] if r["id"] in ("stage", "baseline", "pk:gtm")]
    p["rows"][0]["reason"] = 'Check <img src=x onerror="window.__gtmXss=1"> wording: 23 customers.'
    return p


def _seed_proposed(pid, prop):
    with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
            mock.patch.object(relay, "enqueue_message", return_value={"id": f"msg-{pid}"}):
        gtm_setup.run_setup(pid)
    for sid, note in (
        ("repo", "Read README and docs"), ("analytics", "Read analytics metrics"),
        ("channels", "Checked Postiz, OpenSEO, Search Console, Reddit"), ("baseline", "Measured baseline"),
        ("stage", "Detected stage"), ("proposals", "Drafted proposals and moves"),
    ):
        gtm_setup.step(pid, sid, note)
    gtm_setup.propose(pid, prop)


def _complete_steps(product, only_missing=False):
    steps = [("repo", "Read README"), ("analytics", "Read analytics"), ("channels", "Checked channels"),
             ("baseline", "Measured baseline"), ("stage", "Detected Live with users"), ("proposals", "Drafted proposals")]
    existing = {s["id"] for s in (gtm_setup.state().get(product) or {}).get("run", {}).get("steps", [])}
    for sid, note in steps:
        if only_missing and sid in existing:
            continue
        time.sleep(0.08)
        cur = gtm_setup.state().get(product)
        if not cur or cur["run"]["phase"] != "running":
            return
        gtm_setup.step(product, sid, note)
    time.sleep(0.08)
    cur = gtm_setup.state().get(product)
    if cur and cur["run"]["phase"] == "running":
        gtm_setup.propose(product, _market_proposal() if product == "acme-market" else full_proposal(product))


def main():
    home = tempfile.mkdtemp(prefix="gtm-agent-browser-")
    os.environ["FACTORY_HOME"] = home
    for pid, name in (
        ("acme-tips", "Acme Tips"), ("acme-market", "Acme Market"), ("acme-shop", "Acme Shop"),
        ("acme-running", "Acme Running"), ("acme-failed", "Acme Failed"), ("acme-idle", "Acme Idle"),
    ):
        prods = store.products()
        prods[pid] = {"id": pid, "name": name, "repos": [f"acme/{pid}"], "workspaces": [f"/tmp/{pid}"]}
        store.write("products.json", prods)

    packs.off("growth", "acme-tips")
    _seed_proposed("acme-tips", full_proposal("acme-tips"))
    _seed_proposed("acme-market", _market_proposal())
    _seed_proposed("acme-shop", _shop_proposal())
    gtm_setup.accept_all("acme-shop")
    gtm_setup.apply("acme-shop", who_id="owner")

    with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
            mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-run"}):
        gtm_setup.run_setup("acme-running")
    gtm_setup.step("acme-running", "repo", "Read README and 1,204 commits")
    gtm_setup.step("acme-running", "analytics", "Read 14,200 users, 3,900 active")

    with mock.patch.object(assign, "dispatcher", return_value="thread-disp-1"), \
            mock.patch.object(relay, "enqueue_message", return_value={"id": "msg-fail"}):
        gtm_setup.run_setup("acme-failed")
    gtm_setup.step("acme-failed", "repo", "Read README and docs")
    gtm_setup.step("acme-failed", "analytics", "Read analytics metrics")
    gtm_setup.fail("acme-failed", "channels", "Analytics answered 401")

    with mock.patch.object(t3, "connect", side_effect=OSError("no t3")), \
            mock.patch.object(sources, "prs_for", return_value={}), \
            mock.patch.object(sources, "run_lane", return_value=([], [])), \
            mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
            mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}), \
            mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, None)), \
            mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], [])):
        build.render(build.collect())

    def fake_enqueue(thread_id, text, kind="message", label=""):
        for pid in ("acme-failed", "acme-idle", "acme-tips", "acme-market", "acme-shop"):
            if f"product {pid}." in text:
                threading.Thread(target=_complete_steps, args=(pid, "Retry run:" in text), daemon=True).start()
                break
        return {"id": f"msg-fake-{int(time.time() * 1000)}"}

    p1 = mock.patch.object(assign, "dispatcher", return_value="thread-fake-disp")
    p2 = mock.patch.object(relay, "enqueue_message", side_effect=fake_enqueue)
    p1.start()
    p2.start()

    key = store.key()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/?k={key}", "factoryHome": home}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        p1.stop()
        p2.stop()
        srv.server_close()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
