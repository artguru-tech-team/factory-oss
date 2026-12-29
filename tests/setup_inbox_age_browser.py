#!/usr/bin/env python3
"""Setup for the f10 inbox age browser test: one item per age step, an urgent one, an applied one,
a snoozed one and one back from snooze. Prints one JSON line with the URL and item ids; serves until killed.
EMPTY=1 serves an inbox with nothing in it.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store
from tests import datasource_env


def main():
    now = datetime.now(timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-age-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    store.write("products.json", {"acme": {"name": "Acme", "repos": []}})
    store.write("products/acme/projects/ops.json", {
        "id": "ops", "product": "acme", "kind": "run", "name": "Operations", "feat": "", "prio": 10, "next": [],
        "prs": [], "match": [], "createdAt": store.iso(now)})

    def ask(title, minutes, kind="action", snooze=None):
        extra = None
        if snooze is not None:
            until = (now + timedelta(days=snooze)).strftime("%Y-%m-%dT08:00:00Z")
            extra = {"snooze": {"until": until, "at": store.iso(now - timedelta(days=3))}}
        return store.add_ask_item("ops", kind, title, "short", "Pick one.", [["a", "Do it"], ["b", "Not now"]], "a", "",
                                  "agent", None, at=store.iso(now - timedelta(minutes=minutes)), extra=extra)["id"]

    ids = {} if os.environ.get("EMPTY") else {
        "fresh": ask("Label printer: which model first", 20),
        "h1": ask("Choose the export format", 90),
        "h2": ask("Merge the tracking copy change?", 6 * 60),
        "h3": ask("Which region hosts the read replica?", 26 * 60),
        "h4": ask("Retry policy for failed nightly syncs", 4 * 1440),
        "old": ask("Weekly digest: send day", 5 * 1440),
        "urgent": ask("Sign-up page returns 500", 25, "urgent"),
        "applied": ask("Cache the pricing page for 10 minutes", 2 * 1440, "applied"),
        "asleep": ask("Renew the domain", 5 * 1440, snooze=3),
        "back": ask("Rotate the backup key", 6 * 1440, snooze=-1),
    }
    key = store.key()
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/?k={key}", "ids": ids}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
