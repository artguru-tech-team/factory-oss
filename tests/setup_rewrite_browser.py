#!/usr/bin/env python3
"""Setup for the rewrite browser test (f6): an inbox with an original item, one already rewritten, a fresh pending
one, a stale pending one, one whose first rewrite fails and one whose rewrite drops an amount. The model is
tests/fake_rewrite_model.py. Prints one JSON line with the URL and item ids; serves until killed."""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import config, rewrite, serve, store
from tests import datasource_env


def main():
    now = datetime.now(timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-rewrite-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    store.write("products.json", {"acme": {"name": "Acme", "repos": []}})
    store.write("products/acme/projects/ops.json", {
        "id": "ops", "product": "acme", "kind": "run", "name": "Operations", "feat": "", "prio": 10, "next": [],
        "prs": [], "match": [], "createdAt": store.iso(now)})
    config.set_value("inbox.rewrite.command", [sys.executable, os.path.join(os.path.dirname(__file__), "fake_rewrite_model.py")])

    def ask(title, kind="urgent", rw=None, days=1):
        context = ("A buyer paid EUR 12.40 on 21/12 (ord_7f3a2b91c4) and got nothing. The supplier answered "
                   "PRODUCT_UNAVAILABLE, so a refund may mean we pay twice. See https://example.com/orders/7f3a2b91c4")
        return store.add_ask_item("ops", kind, title, "Decision", context, [["a", "Refund the buyer"], ["b", "Send it by hand"]],
                                  "a", "", "shop", None, at=store.iso(now - timedelta(days=days)),
                                  extra={"rewrite": rw} if rw else None)["id"]

    ids = {
        "orig": ask("Credits pack order not delivered: check the supplier, then I refund EUR 12.40 SLOW", "action"),  # SLOW: the loading state stays visible
        "done": ask("Question about the refund of the order from the 21/12 for the credits pack"),
        "fresh": ask("Fresh ask", "action", rw={"state": "pending", "at": store.iso(now + timedelta(minutes=30))}),
        "gate": ask("Fresh gate about EUR 12.40", rw={"state": "pending", "at": store.iso(now + timedelta(minutes=30))}),
        "stale": ask("Stale ask about EUR 12.40", rw={"state": "pending", "at": store.iso(now - timedelta(minutes=10))}),
        "failonce": ask("FAILONCE Pick the backup day"),
        "drop": ask("DROP Charge EUR 12.40 to the budget"),
    }
    ids["held"] = store.add_ask_item("ops", "action", "Do it: ship the fix", "", "", [["a", "Approve"], ["b", "Reject"]],
                                     "a", "", "ask", None, at=store.iso(now - timedelta(days=1)))["id"]  # never rewritten
    assert rewrite.run(ids["done"])["state"] == "done"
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
