#!/usr/bin/env python3
"""Setup for the snooze browser test: an inbox with a memo, an item back from snooze and two snoozed ones.
Prints one JSON line with the URL and item ids; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store
from tests import datasource_env


def main():
    now = datetime.now(timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-snooze-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    store.write("products.json", {"acme": {"name": "Acme", "repos": []}})
    store.write("products/acme/projects/ops.json", {
        "id": "ops", "product": "acme", "kind": "run", "name": "Operations", "feat": "", "prio": 10, "next": [],
        "prs": [], "match": [], "createdAt": store.iso(now)})

    def ask(title, kind="action", sender="agent", context="Pick one.", days=1, snooze=None):
        extra = None
        if snooze is not None:
            until = (now + timedelta(days=snooze)).strftime("%Y-%m-%dT08:00:00Z")
            extra = {"snooze": {"until": until, "at": store.iso(now - timedelta(days=3))}}
        return store.add_ask_item("ops", kind, title, "short", context, [["a", "Do it"], ["b", "Not now"]], "a", "",
                                  sender, None, at=store.iso(now - timedelta(days=days)), extra=extra)["id"]

    ids = {
        "urgent": ask("Merge the retry change", "urgent"),
        "memo": ask("2 decisions: close a project", sender="pm",
                    context="1. Open Today (1 min)\n2. Close it.\nSnoozed, nothing to do: a9 Stale line from the morning."),
        "action": ask("Check the video upload limit"),
        "applied": ask("Count signals over 7 days", "applied"),
        "back": ask("Rotate the backup key", days=6, snooze=-1),
        "soon": ask("Pick the retro theme", days=8, snooze=1),
        "later": ask("Renew the domain", days=15, snooze=40),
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
