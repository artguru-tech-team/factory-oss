#!/usr/bin/env python3
"""Setup for the inbox search and item links browser test (f9): a team (owner, a member, a viewer), items waiting, one
snoozed, one sent to the member, one answered with a note and one answered and closed, one about a prototype named
'Welcome screen' and one in the project 'Onboarding'. Ids start at 3701, so '37' is in every id. Real signed Access
logins reach the real server in this process. Prints one JSON line with the URL, the logins' tokens and the item ids;
serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from factory import access_jwt, config, delegate, relay, serve, store, team
from tests import datasource_env

TEAM_URL = "https://example.cloudflareaccess.com"
PEOPLE = {
    "olive": {"name": "Olive Reyes", "email": "olive@example.com", "role": "owner"},
    "sam": {"name": "Sam Rivera", "email": "sam@example.com", "role": "member"},
    "vic": {"name": "Vic Okafor", "email": "vic@example.com", "role": "viewer"},
}
OPT = [["a", "Retry twice, then alert"], ["b", "Retry until it works"], ["c", "Never retry, always alert"]]
PROTO = "acme-welcome-screen"


def main():
    now = datetime.now(timezone.utc)
    ago = lambda h: store.iso(now - timedelta(hours=h))
    tmp = tempfile.mkdtemp(prefix="factory-inbox-find-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    relay.trigger_delivery_async = lambda *a, **k: None  # nothing leaves this machine

    store.write("products.json", {"acme": {"name": "Acme", "repos": ["acme/app"]}, "beta": {"name": "Beta", "repos": ["acme/beta"]}})
    for pid, prod, name in (("p-sync", "acme", "Sync"), ("p-onb", "beta", "Onboarding"), ("p-site", "acme", "Site")):
        store.save_project({"id": pid, "product": prod, "kind": "build", "name": name, "prio": 1, "phases": [], "prs": [],
                            "createdAt": ago(200), "history": {}})
    store.write("roadmap.json", {"sources": {}, "items": [{"id": "R1", "product": "acme", "lane": "now", "rank": 1, "title": "Sync"}]})
    os.makedirs(store.path(f"protos/{PROTO}"), exist_ok=True)  # Focus links the prototype page, which loads this file
    with open(store.path(f"protos/{PROTO}/v2.html"), "w", encoding="utf-8") as f:
        f.write(f"<!DOCTYPE html><title>{PROTO} v2</title><p>Welcome screen</p>")
    store.write("protos.json", [{"id": PROTO, "product": "acme", "feature": "Welcome screen", "project": "p-site",
                                 "versions": [{"v": 2, "status": "waiting", "date": ago(5), "file": f"protos/{PROTO}/v2.html"}]}])

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing = mock.MagicMock()
    signing.get_signing_key_from_jwt.return_value.key = key.public_key()
    access_jwt._get_jwks = lambda *a, **k: signing
    config.set_value("access.team", TEAM_URL)
    config.set_value("access.aud", "aud-1")
    config.set_value("team.people", json.dumps(PEOPLE), as_json=True)

    box = store.inbox()
    box["seq"] = 3700
    store.write("inbox.json", box)

    def ask(project, title, context="Plain context.", hours=3):
        return store.add_ask_item(project, "action", title, "Pick one.", context, OPT, "a", "The first option is the safe default.",
                                  "agent1", None, at=ago(hours))["id"]

    ids = {
        "retry": ask("p-sync", "Retry policy for failed nightly syncs", hours=6),           # a3701
        "welcome": ask("p-site", "Is the first screen right?", f"Prototype: https://factory.example.com/#/acme/projects/prototypes/{PROTO}/v2\nLook at it.", 5),
        "onb": ask("p-onb", "Which step comes first?", hours=4),                           # a3703
        "snz": ask("p-sync", "Rotate the sync credentials?", hours=3),                     # a3704
        "sent": ask("p-sync", "Which region hosts the replica?", hours=2),                 # a3705
        "done": ask("p-sync", "Retry limit for the sync job", hours=9),                    # a3706
        "closed": ask("p-site", "Drop the old footer?", hours=10),                         # a3707
    }
    owner = team.OWNER._replace(id="olive", name="Olive Reyes", owner=True)
    with store.lock():
        box = store.inbox()
        next(x for x in box["items"] if x["id"] == ids["snz"])["snooze"] = {"until": store.iso(now + timedelta(days=2)), "at": ago(1)}
        store.write("inbox.json", box)
    delegate.send(owner, ids["sent"], {"type": "person", "id": "sam"}, "Sam, your call.", 24, now=now - timedelta(hours=1))
    store.write("answers.json", {ids["done"]: {"choice": "b", "note": "Five tries is plenty.", "at": ago(1)},
                                 ids["closed"]: {"choice": "a", "note": "Nobody clicks it.", "at": ago(8)}})
    store.resolve_item(ids["closed"], at=ago(8))  # only the decision log still holds it

    tokens = {pid: jwt.encode({"iss": TEAM_URL, "aud": "aud-1", "email": PEOPLE[pid]["email"]}, key, algorithm="RS256") for pid in PEOPLE}
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/", "key": store.key(), "tokens": tokens, "ids": ids}) + "\n")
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
