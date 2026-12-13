#!/usr/bin/env python3
"""Setup for the empty-instance browser test: a new FACTORY_HOME with no product, project, item or agent, the page
built once, then a server. Prints one JSON line with the URL; serves until killed.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import serve, store
from tests import datasource_env

BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))


def main():
    home = tempfile.mkdtemp(prefix="factory-empty-")
    os.environ["FACTORY_HOME"] = home
    os.environ.update(datasource_env(home))
    subprocess.check_call([BIN, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={store.key()}", "factoryHome": home, "port": port}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
