#!/usr/bin/env python3
"""Setup for the GTM > Today's batch browser test."""
import json
import os
import shutil
import sys
import tempfile
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import board, build, config, gtm, gtm_batch, serve, skills, sources, store, t3, tokens


def main():
    home = tempfile.mkdtemp(prefix="gtm-batch-browser-")
    os.environ["FACTORY_HOME"] = home
    for pid, name in (("acme-shop", "Acme Shop"), ("acme-tips", "Acme Tips"), ("acme-market", "Acme Market")):
        prods = store.products()
        prods[pid] = {"id": pid, "name": name, "repos": [f"acme/{pid}"], "workspaces": [f"/tmp/{pid}"]}
        store.write("products.json", prods)

    store.write_text("secrets/postiz-key", "SECRET-POSTIZ-VALUE\n")
    config.set_value("gtm.check.postiz", f"{sys.executable} -c 'import sys; sys.exit(1)'")
    gtm.integration_connect("postiz", "postiz-key")
    gtm.pack_set("gtm", "acme-tips", True)
    gtm.pack_set("gtm", "acme-market", True)

    gtm_batch.propose("acme-tips", [
        {"id": "r1", "type": "reddit", "title": "r/ExampleTools: reuse prompts", "why": "Fits voice",
         "draft": "Keep each task as a small skill file. What repeats most often for you?"},
        {"id": "r2", "type": "reddit", "title": "r/SideProject: paid pack", "why": "Has link",
         "draft": "See https://example.com for mine. Which task? Do you use one?"},
        {"id": "p1", "type": "pitch", "title": "Lena T. (design studio)", "why": "Guessed address",
         "draft": "Hi Lena, your studio lists a workflow service. Want a sample?",
         "addr": {"state": "unverified", "source": "guess"}},
        {"id": "p2", "type": "pitch", "title": "Maya R. (newsletter)", "why": "Public page",
         "draft": "Hi Maya, I made a skill pack for client prompts. Would you test it?",
         "addr": {"state": "verified", "source": "https://example.com/contact"}},
        {"id": "s1", "type": "post", "title": "Post: Skills vs prompts", "why": "Explainer",
         "draft": "Prompts get lost. Guaranteed 10,000 hours saved for every user.", "at": "Today 09:30"},
        {"id": "s2", "type": "post", "title": "Post: One skill, one task", "why": "Real number",
         "draft": "One skill, one task. This week: the Brief skill.", "at": "Today 13:00"},
    ])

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
