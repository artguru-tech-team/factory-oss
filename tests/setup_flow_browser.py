#!/usr/bin/env python3
"""Setup for the Flow browser test: the Assign-an-agent fixture (T3 sessions, relay stub) with free2 as the factory PM,
a second product, a product manager snapshot for the four projects, one open question, and three bug cards, one of them
seen moving into Review four days ago. For the row drawer: a waiting prototype and an answered question on rel, and a
feature log on ds. Prints one JSON line with the URL and FACTORY_HOME."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import ask, flow, pm, serve, store
from tests import setup_assign_browser as sab

BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))


def main():
    temp_dir = tempfile.mkdtemp(prefix="factory-flow-")
    key = sab.setup(temp_dir)
    pm.set_thread("free2")
    acme = next(iter(store.products()))
    subprocess.check_call([BIN, "product", "set", "pulse", "--name", "Pulse App"], stdout=subprocess.DEVNULL)
    store.add_ask_item("rel", "urgent", "Validate the release prototype", "Decision", "v2 is up.",
                       [["ok", "Validate"], ["no", "Send back"]], "ok", "", "claude", None)
    subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)  # after the question, so Today holds it
    now = datetime.now(timezone.utc)

    def row(pid, stage, days, note, stuck=False):
        return {"id": pid, "project": pid, "title": store.find_project(pid)["name"], "product": acme,
                "stageName": stage, "days": days, "limit": pm.STUCK_DAYS.get(stage), "stuck": stuck, "note": note,
                "asked": None}

    store.write(pm.SNAP_REL, {"at": store.iso(now - timedelta(minutes=20)), "errors": {"life": []}, "lifecycle": [
        row("ds", "Build", 2, "PR #12 merged to develop. Next: PR2 payer details."),
        row("rel", "Prototype", 1, "Prototype v2 is up."),
        row("ap", "Day 7", 7, "Day 7 numbers read."),
        row("apgone", "Roadmap", 20, "", stuck=True)]})

    def card(n, col, title, product=acme, **kw):
        return {"id": f"acme/shop#{n}", "num": n, "col": col, "repo": "acme/shop", "product": product, "title": title,
                "stuck": False, "pr": None, "url": f"https://example.test/acme/shop/{n}", **kw}

    def board(third):
        store.write("board-cache.json", {"fetchedAt": store.iso(now), "error": None, "repoErrors": {}, "cards": [
            card(2008, "building", "Premium post stays locked after payment"), card(1793, "waiting", "Swipe follow-ups", stuck=True),
            card(1763, third, "postMessage error in the embedded checkout", product="pulse")]})

    board("building")
    flow.record(now - timedelta(days=5))
    board("review")
    flow.record(now - timedelta(days=4))
    store.save_protos([{"id": "rel-proto", "product": acme, "project": "rel", "feature": "Release notes",
                        "versions": [{"v": 2, "status": "waiting", "file": "protos/rel-proto/v2.html"}]}])
    store.write("features/f1.json", {"id": "f1", "project": "ds", "product": acme, "idea": "payer details", "at": 3,
                                     "cur": "run", "since": store.iso(now - timedelta(days=2)), "history": [
        {"at": store.iso(now - timedelta(days=6)), "event": "launched prototyper", "stage": "proto"},
        {"at": store.iso(now - timedelta(days=2)), "event": "prototype validated, build launched", "stage": "built"}]})
    asked = ask.send("Why is it still waiting?", "project", "rel")
    ask.reply(asked["id"], "Version 2 needs your OK before the build starts.")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/?k={key}"
    sys.stdout.write(json.dumps({"url": url, "factoryHome": temp_dir, "product": acme}) + "\n")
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
