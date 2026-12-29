#!/usr/bin/env python3
"""Setup for the shared-links browser test (feature f5): a FACTORY_HOME with one product, a prototype with v1 and v2
(the v1 file is a small to-do app), a link that shows v1 only, the page built, then the dashboard server and the share
server on free ports (share.url points at the second). Prints one JSON line; serves until killed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import config, serve, share_serve, shares, store
from tests import datasource_env

BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
TODO = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><body style="font:14px sans-serif">
<h3>Steps</h3><form id=f><input id=n aria-label="New step"><button>Add</button></form><ul id=l><li>Create your account</li></ul>
<script>f.onsubmit=e=>{e.preventDefault();const li=document.createElement('li');li.textContent=n.value;l.append(li);n.value=''}</script>"""


def main():
    home = tempfile.mkdtemp(prefix="factory-shares-ui-")
    os.environ["FACTORY_HOME"] = home
    os.environ.update(datasource_env(home))

    def fy(*args):
        return subprocess.check_output([BIN, *args], text=True)

    fy("product", "set", "app", "--name", "App", "--repo", "acme/app")
    fy("project", "add", "p1", "--product", "app", "--kind", "build", "--name", "Pay link")
    f = os.path.join(home, "todo.html")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(TODO)
    pid = json.loads(fy("--json", "proto", "add", "--product", "app", "--project", "p1", "--feature", "Checkout in one page", "--file", f))["id"]
    old = shares.create(pid, 1, "anyone")  # shows v1; v2 comes after it
    fy("--json", "proto", "add", "--product", "app", "--project", "p1", "--feature", "Checkout in one page", "--file", f)
    gone = shares.create(pid, 1, "anyone", days=1)
    links = store.read(shares.FILE, [])
    for x in links:  # its end passed: the list shows it under Stopped links as Time is up
        if x["id"] == gone["id"]:
            x["ends"] = "2026-01-02T00:00:00Z"
    store.write(shares.FILE, links)

    share = ThreadingHTTPServer(("127.0.0.1", 0), share_serve.ShareHandler)
    threading.Thread(target=share.serve_forever, daemon=True).start()
    config.set_value("share.url", f"http://127.0.0.1:{share.server_address[1]}")
    subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/?k={store.key()}", "factoryHome": home,
                                 "proto": pid, "old": old["id"], "oldUrl": shares.url(old["id"]), "gone": gone["id"]}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        share.shutdown()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
