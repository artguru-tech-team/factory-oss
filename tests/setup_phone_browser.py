#!/usr/bin/env python3
"""Setup for the phone app browser test: an inbox with three items and a built desktop page.
Prints one JSON line with the base URL and the machine key; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store
from tests import datasource_env


def main():
    now = datetime.now(timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-phone-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    store.write("products.json", {"acme": {"name": "Acme", "repos": []}})
    store.write("products/acme/projects/ops.json", {
        "id": "ops", "product": "acme", "kind": "run", "name": "Operations", "feat": "", "prio": 10, "next": [],
        "prs": [], "match": [], "createdAt": store.iso(now)})

    def ask(title, kind="action", hours=1):
        return store.add_ask_item("ops", kind, title, "short", "Review loop clean after 2 rounds, CI green.",
                                  [["a", "Approve"], ["b", "Decline"]], "a", "", "agent", None,
                                  at=store.iso(now - timedelta(hours=hours)))["id"]

    ids = {"merge": ask("Merge PR #212 into main"), "deploy": ask("Deploy release 1.9.0", hours=2),
           "urgent": ask("Fix lane stuck for 6 h", "urgent", 3)}
    key = store.key()
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"base": f"http://127.0.0.1:{srv.server_address[1]}", "key": key, "ids": ids}) + "\n")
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
