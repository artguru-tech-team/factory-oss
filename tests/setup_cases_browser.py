#!/usr/bin/env python3
"""Setup for the Acceptance Cases browser test: temp FACTORY_HOME, stub T3 DB and relay webhook,
prototypes covering waiting/edit/add/delete, version-change (approved vs unapproved copy),
approved+reviewed (passed, failed, not-tested auto/manual, open wrong), unreviewed, empty, and legacy,
plus a feature and flow item. Prints one JSON line with URL and FACTORY_HOME."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import cases, pm, review, serve, store
from tests import setup_assign_browser as sab

BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
SHA = "b7c9d1e" + "0" * 33


def main():
    temp_dir = tempfile.mkdtemp(prefix="factory-cases-ui-")
    key = sab.setup(temp_dir)
    subprocess.check_call([BIN, "config", "set", "proto.gate", "false", "--as-json"], stdout=subprocess.DEVNULL)
    pm.set_thread("free2")
    acme = next(iter(store.products()))
    now = datetime.now(timezone.utc)

    # Set up acme/app product and build project
    subprocess.check_call([BIN, "product", "set", "app", "--name", "App", "--repo", "acme/app"], stdout=subprocess.DEVNULL)
    subprocess.check_call([BIN, "project", "add", "p1", "--product", "app", "--kind", "build", "--name", "Pay link"], stdout=subprocess.DEVNULL)

    proto_html = os.path.join(temp_dir, "proto.html")
    with open(proto_html, "w", encoding="utf-8") as f:
        f.write("<!doctype html><html><body><p>Mock prototype screen</p></body></html>")

    def add_proto(feature_name, project="p1", product="app"):
        out = subprocess.check_output(
            [BIN, "--json", "proto", "add", "--product", product, "--project", project,
             "--feature", feature_name, "--file", proto_html],
            text=True,
        )
        return json.loads(out)

    def set_cases(pid, items):
        p = os.path.join(temp_dir, f"{pid}-cases.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(items, f)
        subprocess.check_call([BIN, "proto", "cases", "set", pid, "--file", p], stdout=subprocess.DEVNULL)

    # 1. Waiting prototype with 5 cases (c5 is manual)
    p_wait = add_proto("Pay link")["id"]
    set_cases(p_wait, [
        {"text": f"Given state {i}, when action {i} runs, then outcome {i} holds.", "manual": i == 5}
        for i in range(1, 6)
    ])

    # 1b. Waiting prototype on project 'rel' for Flow drawer test
    p_flow = add_proto("Flow check", project="rel", product=acme)["id"]
    set_cases(p_flow, [
        {"text": "Given flow drawer is open, when Validate is clicked, then prototype drawer opens.", "manual": False},
    ])

    # 2. Version change: v1 approved, v2 waiting with copied cases (from_v: 1)
    p_vchg = add_proto("Versioned")["id"]
    set_cases(p_vchg, [
        {"text": f"Given v1 rule {i}, when checked, then rule {i} passes.", "manual": i == 5}
        for i in range(1, 6)
    ])
    v1_cases = store.find_proto(store.protos(), p_vchg)["versions"][0]["cases"]
    code, body = serve.save_proto({
        "id": p_vchg, "v": 1, "action": "validate",
        "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in v1_cases],
    })
    assert code == 200, body
    add_proto("Versioned")  # creates v2 waiting with from_v: 1

    # 3. Unapproved copy: v1 sent-back without approving cases, v2 waiting with from_v: 1
    p_uncopy = add_proto("Unapproved copy")["id"]
    set_cases(p_uncopy, [
        {"text": "Given draft one, when sent back, then still proposed.", "manual": False},
    ])
    code, body = serve.save_proto({"id": p_uncopy, "v": 1, "action": "sendback", "reason": "Try again"})
    assert code == 200, body
    add_proto("Unapproved copy")  # v2 waiting with from_v: 1 from unapproved v1

    # 4. Approved + reviewed + open wrong
    p_rev = add_proto("Reviewed flow")["id"]
    set_cases(p_rev, [
        {"text": "Given valid token, when submit runs, then payment succeeds.", "manual": False},
        {"text": "Given expired token, when submit runs, then payment is blocked.", "manual": False},
        {"text": "Given network drop, when retry runs, then no duplicate charge occurs.", "manual": False},
        {"text": "Given slow connection, when user taps twice, then only one order saves.", "manual": True},
        {"text": "Given narrow screen, when user opens checkout, then all buttons fit.", "manual": True},
    ])
    rev_cases = store.find_proto(store.protos(), p_rev)["versions"][0]["cases"]
    code, body = serve.save_proto({
        "id": p_rev, "v": 1, "action": "validate",
        "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in rev_cases],
    })
    assert code == 200, body
    cases.link_pr(p_rev, "acme/app#42")
    cases.set_test(p_rev, "c1", "tests/test_pay.py:18")
    cases.set_test(p_rev, "c2", "tests/test_pay.py:42")
    wrong_res = cases.flag_wrong(
        p_rev, "c4",
        "Button disables immediately on first tap instead of showing a warning.",
        "Given slow connection, when user taps twice, then the button locks on first tap and one order saves.",
        thread="free1",
    )
    rev_file = os.path.join(temp_dir, "spec-review.json")
    with open(rev_file, "w", encoding="utf-8") as f:
        json.dump({
            "verdict": "not-clean",
            "findings": [{"axis": "spec", "severity": "blocker", "path": "pay.py", "line": 42,
                          "title": "Expired token allowed", "body": "Did not reject", "evidence": "test_pay.py:42 failed"}],
            "rules_wanted": [],
            "cases": [
                {"id": "c1", "result": "passed", "evidence": "tests/test_pay.py:18 passed (14 ms)."},
                {"id": "c2", "result": "failed", "evidence": "tests/test_pay.py:42 failed: expired token returned 200."},
                {"id": "c3", "result": "not-tested", "evidence": "No test written yet for retry path."},
                {"id": "c4", "result": "passed", "evidence": "Verified manual double-tap lock in staging."},
                {"id": "c5", "result": "not-tested", "evidence": "Pending manual check at 390 px."},
            ],
        }, f)
    review.record("acme/app#42", SHA, "spec", "opus", rev_file)

    # 5. Approved without review yet
    p_unrev = add_proto("Unreviewed")["id"]
    set_cases(p_unrev, [
        {"text": "Given fresh account, when onboarding starts, then step one shows.", "manual": False},
        {"text": "Given mobile viewport, when menu opens, then items stack cleanly.", "manual": True},
    ])
    unrev_cases = store.find_proto(store.protos(), p_unrev)["versions"][0]["cases"]
    code, body = serve.save_proto({
        "id": p_unrev, "v": 1, "action": "validate",
        "cases": [{"id": c["id"], "text": c["text"], "manual": c["manual"]} for c in unrev_cases],
    })
    assert code == 200, body

    # 6. Empty cases (explicit cases: []) and 7. Legacy without cases key
    p_empty = add_proto("Empty cases")["id"]
    set_cases(p_empty, [])
    p_legacy = add_proto("Legacy flow")["id"]

    # Feature + Flow row pointing at p_wait so flow.js and ffDecideProto can be tested
    store.write("features/f1.json", {
        "id": "f1", "project": "p1", "product": "app", "idea": "Pay link checkout",
        "at": 2, "cur": "wait", "proto_id": p_wait, "since": store.iso(now - timedelta(hours=4)),
        "history": [{"at": store.iso(now - timedelta(hours=6)), "event": "prototype ready", "stage": "proto"}],
    })
    store.write(pm.SNAP_REL, {
        "at": store.iso(now - timedelta(minutes=5)),
        "errors": {"life": []},
        "lifecycle": [{
            "id": "rel", "project": "rel", "title": "Release", "product": acme,
            "stageName": "Prototype", "days": 1, "limit": 7, "stuck": False,
            "note": "Prototype v1 is up.", "asked": None,
        }],
    })

    subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/?k={key}"
    sys.stdout.write(json.dumps({
        "url": url,
        "factoryHome": temp_dir,
        "protos": {
            "wait": p_wait,
            "vchg": p_vchg,
            "uncopy": p_uncopy,
            "reviewed": p_rev,
            "unreviewed": p_unrev,
            "empty": p_empty,
            "legacy": p_legacy,
        },
        "wrongAsk": wrong_res["ask"],
    }) + "\n")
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
