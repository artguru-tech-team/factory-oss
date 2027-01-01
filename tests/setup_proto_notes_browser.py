#!/usr/bin/env python3
"""Setup for the prototype notes browser test (feature f11): a FACTORY_HOME with one product and project, three
waiting prototypes (a servers table), an anyone link on the first, the page built, then the dashboard server and the
share server on free ports. Prints one JSON line; serves until killed."""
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
PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><body style="font:14px sans-serif;margin:16px">
<h3 id=title>Servers</h3><p class=lede>3 servers checked 4 min ago</p>
<div class=card id=disk style="padding:12px;border:1px solid #ccc;width:240px">Highest disk use <b>71%</b></div>
<table id=tbl style="margin-top:12px"><tr><th>Server</th><th>Disk</th></tr><tr><td>app-1</td><td>71%</td></tr><tr><td>db-1</td><td>48%</td></tr></table>
<button id=ask onclick="this.textContent='Asked'">Ask the infra agent</button>"""


def main():
    home = tempfile.mkdtemp(prefix="factory-notes-ui-")
    os.environ["FACTORY_HOME"] = home
    os.environ.update(datasource_env(home))

    def fy(*args):
        return subprocess.check_output([BIN, *args], text=True)

    fy("config", "set", "proto.gate", "false", "--json")
    fy("product", "set", "app", "--name", "App", "--repo", "acme/app")
    fy("project", "add", "p1", "--product", "app", "--kind", "build", "--name", "Infra lane")
    f = os.path.join(home, "servers.html")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(PAGE)
    ids = [json.loads(fy("--json", "proto", "add", "--product", "app", "--project", "p1", "--feature", name, "--file", f))["id"]
           for name in ("Infra lane", "Metrics page", "Release panel", "Factory supervisor")]
    link = shares.create(ids[0], 1, "anyone")
    share = ThreadingHTTPServer(("127.0.0.1", 0), share_serve.ShareHandler)
    threading.Thread(target=share.serve_forever, daemon=True).start()
    config.set_value("share.url", f"http://127.0.0.1:{share.server_address[1]}")
    subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/?k={store.key()}", "home": home,
                                 "protos": ids, "link": link["id"], "linkUrl": shares.url(link["id"]), "bin": BIN}) + "\n")
    sys.stdout.flush()
    try:
        for line in sys.stdin:  # "build": rebuild the page after the test added a version
            if line.strip() == "build":
                subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)
                sys.stdout.write("built\n")
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        share.shutdown()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
