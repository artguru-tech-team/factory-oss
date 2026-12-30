#!/usr/bin/env python3
"""Setup for the inbox prototype links browser test: three prototypes and one open item per case of the prototype link
(named with a version, an old version, no id with one or several prototypes in the project, a deleted one, two named,
none). With --broken, protos.json cannot be read. Prints one JSON line with the URL and the item ids; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import relay, serve, store
from tests import datasource_env

OPTIONS = [["a", "Validated in Prototypes"], ["b", "Sent back"]]


def main():
    now = datetime.now(timezone.utc)
    iso = lambda h: store.iso(now - timedelta(hours=h))
    tmp = tempfile.mkdtemp(prefix="factory-inbox-proto-links-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    relay.trigger_delivery_async = lambda *a, **k: None  # nothing leaves this machine

    store.write("products.json", {"shop": {"name": "Demo shop", "repos": ["demo/shop"]},
                                  "notes": {"name": "Notes app", "repos": ["demo/notes"]}})
    for prod, pid in (("shop", "shop-run"), ("notes", "notes-sync"), ("notes", "notes-import"), ("shop", "shop-misc")):
        os.makedirs(store.path(f"products/{prod}/projects"), exist_ok=True)
        store.write(f"products/{prod}/projects/{pid}.json", {
            "id": pid, "product": prod, "kind": "run", "name": pid, "feat": "", "prio": 10, "next": [], "prs": [],
            "match": [], "createdAt": iso(300)})

    def version(v, status, h, note):
        rel = f"protos/{pid}/v{v}.html"
        os.makedirs(store.path(f"protos/{pid}"), exist_ok=True)
        with open(store.path(rel), "w", encoding="utf-8") as f:
            f.write(f"<!DOCTYPE html><title>{pid} v{v}</title><p>{note}</p>")
        return {"v": v, "status": status, "date": iso(h), "agent": "proto-agent", "thread": None, "file": rel, "note": note,
                "look_at": [], "decisions": [], "sent_back_reason": None, "pr": None}

    protos = []
    for pid, prod, project, feature, vers in (
            ("shop-gift-cards-checkout", "shop", "shop-run", "Gift cards at checkout", [(2, "waiting", 3, "Partial redeem"), (1, "superseded", 50, "Full redeem only")]),
            ("notes-offline-sync-banner", "notes", "notes-sync", "Offline sync banner", [(1, "waiting", 7, "Banner and retry")]),
            ("shop-loyalty-points", "shop", "shop-misc", "Loyalty points", [(1, "waiting", 9, "Points line")]),
            ("shop-wish-list", "shop", "shop-misc", "Wish list", [(1, "validated", 20, "Heart button")])):
        protos.append({"id": pid, "product": prod, "project": project, "feature": feature,
                       "versions": [version(v, st, h, note) for v, st, h, note in vers]})
    if "--broken" in sys.argv:
        with open(store.path("protos.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
    else:
        store.save_protos(protos)

    def ask(project, title, context, hours):
        return store.add_ask_item(project, "action", title, "Validate prototype", context, OPTIONS, "a", "Prototype ready",
                                  "proto-agent", None, at=iso(hours))["id"]

    ids = {
        "named": ask("shop-run", "Validate the gift cards prototype", "Prototype shop-gift-cards-checkout v2 is waiting for review.", 1),
        "old": ask("shop-run", "Validate the gift cards prototype (first pass)", "Prototype shop-gift-cards-checkout v1 is waiting for review.", 2),
        "project": ask("notes-sync", "The offline banner prototype is ready", "Does the retry button belong in the banner?", 3),
        "several": ask("shop-misc", "Which prototype sets the layout?", "Both prototypes reuse the summary block.", 4),
        "gone": ask("notes-import", "Is the import wizard still wanted?", "Prototype notes-import-wizard v1 has had no answer for 4 days.", 5),
        "two": ask("shop-misc", "Loyalty or wish list first?", "shop-wish-list and shop-loyalty-points share a header.", 6),
        "plain": ask("shop-run", "Merge PR #212", "Review loop is clean on the head commit.", 7),
    }
    # a manual acceptance case ask names its prototype in its case field only
    ids["case"] = store.add_ask_item("shop-misc", "urgent", "Manual acceptance case c3 checked?", "Case check", "Look at it on a phone.",
                                     OPTIONS, "a", "Owner sign-off", "proto-agent", None, at=iso(8),
                                     extra={"case": "shop-wish-list v1 c3"})["id"]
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
