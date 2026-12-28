#!/usr/bin/env python3
"""Setup for the Settings > Packs & Integrations browser test."""
import json
import os
import shutil
import sys
import tempfile
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import board, build, config, gtm, serve, skills, sources, store, t3, tokens


def main():
    home = tempfile.mkdtemp(prefix="gtm-browser-")
    os.environ["FACTORY_HOME"] = home
    for pid, name in (("acme-shop", "Acme Shop"), ("acme-tips", "Acme Tips"), ("acme-market", "Acme Market")):
        p = {"id": pid, "name": name, "repos": [f"acme/{pid}"], "workspaces": [f"/tmp/{pid}"]}
        prods = store.products()
        prods[pid] = p
        store.write("products.json", prods)

    # Seed secrets (values never leave secrets/)
    store.write_text("secrets/postiz-key", "SECRET-POSTIZ-VALUE\n")
    store.write_text("secrets/openseo-key", "SECRET-OPENSEO-VALUE\n")

    # Postiz: check fails -> unreachable; OpenSEO: check passes -> connected; GSC -> awaiting-owner
    config.set_value("gtm.check.postiz", f"{sys.executable} -c 'import sys; sys.exit(1)'")
    config.set_value("gtm.check.openseo", f"{sys.executable} -c 'pass'")
    gtm.integration_connect("postiz", "postiz-key")
    gtm.integration_connect("openseo", "openseo-key")
    gtm.integration_request_consent("gsc", "acme-tips")
    gtm.pack_set("build", "acme-shop", True)
    gtm.pack_set("gtm", "acme-tips", True)

    with mock.patch.object(t3, "connect", side_effect=OSError("no t3")), \
            mock.patch.object(sources, "prs_for", return_value={}), \
            mock.patch.object(sources, "run_lane", return_value=([], [])), \
            mock.patch.object(skills, "collect", return_value=([], [], 0.0)), \
            mock.patch.object(board, "collect", return_value={"cards": [], "fetchedAt": None, "error": None}), \
            mock.patch.object(tokens, "load", return_value=({"sessions": [], "models": [], "files": {}}, None)), \
            mock.patch.object(tokens, "fetch_pr_issue_history", return_value=([], [])):
        build.render(build.collect())

    key = store.key()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = srv.server_address[1]
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{port}/?k={key}", "factoryHome": home}) + "\n")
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
