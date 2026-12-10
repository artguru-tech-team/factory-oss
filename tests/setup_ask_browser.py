#!/usr/bin/env python3
"""Setup for the Ask panel browser test: the Assign-an-agent fixture (T3 sessions, relay stub) with free2 as the
factory PM, free1 as the autopilot session of project ds, and per viewport two questions on ds: one asked by the
busy session and one asked outside T3. A release product and a supervisor job give those rows their Ask button.
Prints one JSON line with the URL, FACTORY_HOME and the item ids."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import pm, release, serve, store
from tests import setup_assign_browser as sab


def main():
    temp_dir = tempfile.mkdtemp(prefix="factory-ask-")
    key = sab.setup(temp_dir)
    pm.set_thread("free2")
    cfg = store.autopilot()
    cfg["projects"]["ds"] = dict(cfg["projects"]["ap"], thread="free1")
    store.save_autopilot(cfg)
    store.write("release.json", {**release.release(), "products": {"web": {
        "display_name": "Acme web", "repo": "acme/web", "flow": sorted(release.ALLOWED_FLOWS)[0], "base": "main",
        "head": "develop", "red_paths": [], "checks": [], "project": "ds", "mode": "shadow"}}})
    now = store.now_iso()
    store.write("supervisor.json", {"last_run": now, "findings": {}, "snapshot": {
        "at": now, "jobs": [{"name": "nightly-backup", "max_min": 60, "last": now, "stale": False}]}})
    items = {}
    for view in ("desktop", "mobile"):
        asked = store.add_ask_item("ds", "urgent", f"Pick the retry window ({view})", "Decision", "42 retries last week.",
                                   [["6h", "6 h"], ["1h", "1 h"]], "6h", "", "claude", "busy")
        other = store.add_ask_item("ds", "urgent", f"Expire the old claim tokens? ({view})", "Decision", "1,204 left.",
                                   [["exp", "Expire"], ["keep", "Keep them"]], "exp", "", "claude", None)
        items[view] = {"asked": asked["id"], "other": other["id"]}
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/?k={key}"
    sys.stdout.write(json.dumps({"url": url, "factoryHome": temp_dir, "items": items}) + "\n")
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
