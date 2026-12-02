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
from factory import serve, store
from tests.setup_autopilot_browser import iso, setup_temp_factory


def main():
    info = setup_temp_factory()
    run = lambda *a: subprocess.check_call([info["bin"], *a], env=info["env"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run("product", "set", "web", "--name", "Web", "--repo", "o/web")
    run("project", "add", "shop", "--product", "web", "--kind", "build", "--name", "Shop")
    shop = store.find_project("shop")
    shop.update(phases=[{"name": "A", "total": 3, "start": "2026-10-20", "due": "2026-10-31", "merged": 1, "inPR": 0, "blocked": 0}])
    store.save_project(shop)

    now = datetime.now(timezone.utc)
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
