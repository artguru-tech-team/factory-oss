#!/usr/bin/env python3
"""Setup for the instances browser test: one machine with two instances, `main` (Bakery) and `acme-studio` (Gallery),
each with its own product, project, Today item, decision and policy override. Olive owns main and is a member of
acme-studio. Both pages are built the way cron builds them (`factory instances each -- factory build`); a real signed
Access login reaches the real server in this process. Prints one JSON line with the URL and the logins' tokens;
serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from factory import access_jwt, config, levels, serve, store
from tests import datasource_env

TEAM_URL = "https://example.cloudflareaccess.com"
OPTIONS = [["a", "Approve"], ["b", "Hold"]]
PEOPLE = {
    "main": {"olive": {"name": "Olive Reyes", "email": "olive@example.com", "role": "owner"},
             "dan": {"name": "Dan Webb", "email": "dan@example.com"}},
    "acme-studio": {"ann": {"name": "Ann Cole", "email": "ann@example.com", "role": "owner"},
                    "olive": {"name": "Olive Reyes", "email": "olive@example.com"}},
}
CONTENT = {  # what each instance holds: the page of one must never show a word of the other
    "main": {"product": "bakery", "name": "Bakery", "project": "oven", "pname": "Oven upgrade",
             "item": "Approve the oven firmware update", "decision": "Pick the bread supplier", "action": levels.ACTION_IDS[0], "machine": True},
    "acme-studio": {"product": "gallery", "name": "Gallery", "project": "prints", "pname": "Print shop",
                    "item": "Approve the print run", "decision": "Choose the frame vendor", "action": levels.ACTION_IDS[1], "machine": False},
}


def seed(iid, c):
    store.write("products.json", {c["product"]: {"name": c["name"], "repos": [f"example/{c['product']}"]}})
    os.makedirs(store.path("products", c["product"], "projects"), exist_ok=True)
    store.write(f"products/{c['product']}/projects/{c['project']}.json", {
        "id": c["project"], "product": c["product"], "kind": "build", "name": c["pname"], "feat": "", "prio": 10,
        "next": [], "prs": [], "match": [], "phases": [], "createdAt": "2026-12-01T09:00:00Z"})
    store.write("inbox.json", {"seq": 2, "items": [
        {"id": f"{iid}-d1", "project": c["project"], "kind": "urgent", "title": c["item"], "short": c["item"], "context": "Waiting on you.",
         "at": "2026-12-01T10:00:00Z", "options": OPTIONS, "reco": "a"}],
        "resolved": [{"id": f"{iid}-d0", "project": c["project"], "kind": "urgent", "title": c["decision"], "options": OPTIONS,
                      "resolvedAt": "2026-11-30T10:00:00Z", "answer": {"choice": "a", "at": "2026-11-30T10:00:00Z"}}]})
    levels.set_level(c["action"], "off", product=c["product"], by="owner")


def main():
    root = tempfile.mkdtemp(prefix="factory-instances-")
    os.environ["FACTORY_HOME"] = root
    os.environ.update(datasource_env(root))
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing = mock.MagicMock()
    signing.get_signing_key_from_jwt.return_value.key = key.public_key()
    access_jwt._get_jwks = lambda *a, **k: signing
    config.set_value("access.team", TEAM_URL)  # the Access settings are the machine's: they live in instance #1
    config.set_value("access.aud", "aud-1")
    config.set_value("team.people", json.dumps(PEOPLE["main"]), as_json=True)
    subprocess.check_call([bin_path, "instances", "init", "--name", "Bakery HQ"], stdout=subprocess.DEVNULL)
    reg = store.instances()
    reg["acme-studio"] = {"name": "Gallery Studio", "dir": "instances/acme-studio", "createdAt": "2026-12-01T09:00:00Z"}
    store.write(store.REGISTRY, {"version": 1, "instances": reg})
    for iid, c in CONTENT.items():
        with store.bind(store.instance_dir(iid)):
            store.mkdir(store.home())
            if iid != "main":
                config.set_value("team.people", json.dumps(PEOPLE[iid]), as_json=True)
            seed(iid, c)
    subprocess.check_call([bin_path, "instances", "each", "--", bin_path, "build"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tokens = {e.split("@")[0]: jwt.encode({"iss": TEAM_URL, "aud": "aud-1", "email": e}, key, algorithm="RS256")
              for e in ("olive@example.com", "dan@example.com", "ann@example.com", "north-shop@example.com")}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}", "factoryHome": root, "tokens": tokens,
                                 "content": CONTENT}) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
