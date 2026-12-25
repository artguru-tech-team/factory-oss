#!/usr/bin/env python3
"""Setup for the inbox send browser test: a team (owner, a PM, a reviewer, a viewer), two autopilot workers and items in
every state (open, sent, returned, in a worker's queue). Real signed Access logins reach the real server in this process.
Prints one JSON line with the URL, FACTORY_HOME, the logins' tokens and the item ids; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from factory import access_jwt, autopilot, config, delegate, relay, serve, store, team
from tests import datasource_env

TEAM_URL = "https://example.cloudflareaccess.com"
PEOPLE = {
    "olive": {"name": "Olive Reyes", "email": "olive@example.com", "role": "owner"},
    "sam": {"name": "Sam Rivera", "email": "sam@example.com", "projects": {"checkout": "pm"}, "notify": "digest"},
    "lina": {"name": "Lina Haddad", "email": "lina@example.com", "projects": {"dashboard": "reviewer"}, "notify": "instant"},
    "jo": {"name": "Jo Park", "email": "jo@example.com", "projects": {"docs": "viewer"}},
    "vic": {"name": "Vic Okafor", "email": "vic@example.com", "role": "viewer"},
}
OPTIONS = [["a", "Quarantine the test for now"], ["b", "Retry the test up to 3 times in CI"], ["c", "Fix the test: use the mock clock"]]


def main():
    now = datetime.now(timezone.utc)
    ago = lambda h: now - timedelta(hours=h)
    tmp = tempfile.mkdtemp(prefix="factory-inbox-send-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))
    relay.trigger_delivery_async = lambda *a, **k: None  # nothing leaves this machine

    store.write("products.json", {"acme": {"name": "Acme", "repos": ["acme/app"]}})
    for pid, name in (("checkout", "Checkout"), ("dashboard", "Dashboard"), ("docs", "Docs")):
        os.makedirs(store.path("products/acme/projects"), exist_ok=True)
        store.write(f"products/acme/projects/{pid}.json", {
            "id": pid, "product": "acme", "kind": "run", "name": name, "feat": "", "prio": 10, "next": [], "prs": [],
            "match": [], "createdAt": store.iso(now)})
    store.write("roadmap.json", {"sources": {}, "items": [{"id": "R1", "product": "acme", "lane": "now", "rank": 1, "title": "Checkout"}]})
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing = mock.MagicMock()
    signing.get_signing_key_from_jwt.return_value.key = key.public_key()
    access_jwt._get_jwks = lambda *a, **k: signing
    config.set_value("access.team", TEAM_URL)
    config.set_value("access.aud", "aud-1")
    config.set_value("team.people", json.dumps(PEOPLE), as_json=True)
    cfg = {"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {
        "fix-lane": autopilot.make_entry("t-fix", goal="Fix lane: small fixes, one PR each", every_hours=1),
        "deps-bot": autopilot.make_entry("t-deps", goal="Dependency bumps", enabled=False)}}
    store.save_autopilot(cfg)

    def ask(project, kind, title, short, context, reco="c", sender="chk1", at=None):
        return store.add_ask_item(project, kind, title, short, context, OPTIONS, reco, "Option c removes the cause. It is about 20 lines.",
                                  sender, "t-" + sender, at=store.iso(at or ago(3)))["id"]

    ids = {}
    ids["open"] = ask("checkout", "action", "Flaky payment webhook test: how should we handle it?", "CI failed twice on the same test",
                      "test_webhook_retry fails about 1 run in 6 on main. It waits on a real 2 s timer and the CI runner is slow.\n"
                      "PR: https://github.com/acme/app/pull/412\nCI: https://github.com/acme/app/actions/runs/8812", at=ago(3))
    ids["gate"] = ask("checkout", "urgent", "Merge PR #405: new pricing table", "Gate: touches money", "The review loop is clean on head 9c1e2a4.", "b", "chk2", ago(5))
    ids["system"] = store.add_ask_item("checkout", "action", "Merge 2 review-clean PRs", "Merge batch", "One line per PR.", OPTIONS, "a",
                                       "The factory merges what the answer says.", "merges", None, at=store.iso(ago(6)))["id"]
    ids["second"] = ask("dashboard", "action", "Which tab should the sprint view open on?", "Cards or Board", "70% of visits switch to Board right away.", "b", "dsh1", ago(20))
    ids["sweep"] = ask("checkout", "action", "Rename the Ready column to Ready for review?", "Board column names", "Two teammates asked what Ready means.", "a", "dsh2", ago(40))
    ids["toSam"] = ask("checkout", "action", "Accept the new review lens defaults?", "Security lens on by default", "The review plan would turn the security lens on for every PR that touches auth.", "a", "rev1", ago(60))
    ids["toLina"] = ask("dashboard", "action", "Keep the old /status route for one more release?", "Two scripts still call it", "Removing it breaks two scripts.", "a", "api1", ago(50))
    ids["late"] = ask("dashboard", "action", "Drop the weekly digest mail?", "Nobody opened the last 4", "The weekly digest mail had 0 opens in 4 weeks.", "a", "pm01", ago(90))
    ids["handback"] = ask("checkout", "action", "Add the 2.14 release date to the docs home page?", "Docs: release banner", "2.14 ships on Friday.", "a", "rel1", ago(30))
    ids["queued"] = ask("docs", "action", "Bump lodash in admin to clear the audit warning", "npm audit: 1 high", "npm audit reports 1 high in lodash 4.17.20.", "a", "dep1", ago(9))
    ids["picked"] = ask("docs", "action", "Update the docs home banner to 2.14", "Docs: release banner", "2.14 ships on Friday.", "a", "dep2", ago(8))
    ids["done"] = ask("docs", "action", "Round refund amounts to the cent in exports", "CSV export shows 3 decimals", "Two customers reported 12.499 in the CSV export.", "a", "sup1", ago(30))
    ids["workerReturn"] = ask("checkout", "action", "Change the refund flow to skip the review step?", "It touches the money path", "A customer asked for faster refunds.", "b", "sup2", ago(30))
    ids["empty"] = ask("docs", "action", "Archive the old changelog entries?", "Docs housekeeping", "Entries older than a year.", "a", "dep3", ago(2))

    ids["pmItem"] = store.add_ask_item("checkout", "action", "Which retry count should the new CI job use?", "CI retries", "The job flakes about 1 run in 8.",
                                       OPTIONS, "b", "Three retries cover the flake.", "chk3", "t-chk3", at=store.iso(ago(1)), extra={"for_pm": True})["id"]

    owner = team.OWNER._replace(id="olive", name="Olive Reyes", owner=True)
    delegate.send(owner, ids["toSam"], {"type": "person", "id": "sam"}, "Sam, you run the board every morning: your call.", 24, now=ago(6))
    delegate.send(owner, ids["toLina"], {"type": "person", "id": "lina"}, "Lina, you review most of these. Does 4 min per review bother you?", 24, now=ago(23))
    delegate.send(owner, ids["sweep"], {"type": "person", "id": "sam"}, "Sam, can you look?", 24, now=ago(2))
    delegate.send(owner, ids["handback"], {"type": "person", "id": "sam"}, "Jo set this up, ask her.", 24, now=ago(1))
    delegate.send(owner, ids["late"], {"type": "person", "id": "lina"}, "Jo set this up, ask her.", 72, now=ago(73))
    delegate.sweep(now)  # the one at 73 h of 72 h comes back: "did not answer"
    delegate.send(owner, ids["queued"], {"type": "worker", "id": "deps-bot"}, "Bump it and open a PR.", 24, now=ago(0.5))
    delegate.send(owner, ids["picked"], {"type": "worker", "id": "fix-lane"}, "", 24, now=ago(8))
    delegate.pick(ids["picked"], "fix-lane", now=ago(7))
    delegate.send(owner, ids["done"], {"type": "worker", "id": "fix-lane"}, "", 24, now=ago(28))
    delegate.done(ids["done"], "Opened PR #417 (lodash 4.17.21). CI run 8803 passed.", "https://github.com/acme/app/pull/417", "fix-lane", "a", now=ago(6))
    delegate.send(owner, ids["workerReturn"], {"type": "worker", "id": "fix-lane"}, "", 24, now=ago(28))
    delegate.worker_return(ids["workerReturn"], "The fix touches the money path (refund). Money paths always ask a human.", "fix-lane", now=ago(27))

    tokens = {pid: jwt.encode({"iss": TEAM_URL, "aud": "aud-1", "email": PEOPLE[pid]["email"]}, key, algorithm="RS256") for pid in PEOPLE}
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({
        "url": f"http://127.0.0.1:{srv.server_address[1]}/", "factoryHome": tmp, "tokens": tokens, "ids": ids,
        "bin": bin_path,
    }) + "\n")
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
