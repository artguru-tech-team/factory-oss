#!/usr/bin/env python3
"""Setup for the inbox item links browser test: open items, one sent to a person, one in a worker's queue and one
already answered. Prints one JSON line with the URL and the item ids; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import autopilot, config, delegate, relay, serve, store, team
from tests import datasource_env

OPTIONS = [["a", "Option a"], ["b", "Option b"]]


def main():
    now = datetime.now(timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-inbox-item-links-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    relay.trigger_delivery_async = lambda *a, **k: None  # nothing leaves this machine

    store.write("products.json", {"acme": {"name": "Acme", "repos": ["acme/app"]}})
    os.makedirs(store.path("products/acme/projects"), exist_ok=True)
    store.write("products/acme/projects/checkout.json", {
        "id": "checkout", "product": "acme", "kind": "run", "name": "Checkout", "feat": "", "prio": 10, "next": [],
        "prs": [], "match": [], "createdAt": store.iso(now)})
    store.write("roadmap.json", {"sources": {}, "items": [{"id": "R1", "product": "acme", "lane": "now", "rank": 1, "title": "Checkout"}]})
    config.set_value("team.people", json.dumps({
        "olive": {"name": "Olive Reyes", "email": "olive@example.com", "role": "owner"},
        "sam": {"name": "Sam Rivera", "email": "sam@example.com", "projects": {"checkout": "pm"}}}), as_json=True)
    store.save_autopilot({"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
        "fix-lane": autopilot.make_entry("t-fix", goal="Small fixes, one PR each", every_hours=1)}})

    def ask(title, context):
        return store.add_ask_item("checkout", "action", title, "Short", context, OPTIONS, "a", "Because.", "chk1", "t-chk1",
                                  at=store.iso(now - timedelta(hours=2)))["id"]

    ids = {
        "open": ask("Open question", "Plain context."),
        "other": ask("A second open question", "Plain context."),
        "person": ask("Question sent to a person", "Plain context."),
        "worker": ask("Question in a worker queue", "Plain context."),
        "answered": ask("Question already answered", "Plain context."),
    }
    # filler, so an item further down the list starts below the fold
    for i in range(12):
        ask(f"Filler question {i}", "Plain context.")
    last = ask("The last open question", "Plain context.")
    ids["last"] = last
    owner = team.OWNER._replace(id="olive", name="Olive Reyes", owner=True)
    delegate.send(owner, ids["person"], {"type": "person", "id": "sam"}, "Sam, your call.", 24, now=now - timedelta(hours=1))
    delegate.send(owner, ids["worker"], {"type": "worker", "id": "fix-lane"}, "Bump it.", 24, now=now - timedelta(hours=1))
    store.resolve_item(ids["answered"])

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
