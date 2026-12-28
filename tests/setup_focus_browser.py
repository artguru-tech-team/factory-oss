#!/usr/bin/env python3
"""Setup for the Inbox Focus browser test: a team (owner, a PM, a viewer, a member with nothing waiting), ten open items
the owner can answer (waiting agents from a seeded T3 database, open PRs from a fake gh, projects with blocked phases and
due days), one item for the PM, and one sent to the viewer to read. FOCUS_T3=1 turns Open in T3 on. Real signed Access logins reach the real server in this
process. Prints one JSON line with the URL, FACTORY_HOME, the logins' tokens and the item ids; serves until killed.
"""
import json, os, shutil, sqlite3, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from factory import access_jwt, config, delegate, relay, serve, store, t3, team
from tests import datasource_env

TEAM_URL = "https://example.cloudflareaccess.com"
PEOPLE = {
    "olive": {"name": "Olive Reyes", "email": "olive@example.com", "role": "owner"},
    "sam": {"name": "Sam Rivera", "email": "sam@example.com", "projects": {"p-ops": "pm"}},
    "lina": {"name": "Lina Haddad", "email": "lina@example.com", "projects": {"p-docs": "reviewer"}},
    "vic": {"name": "Vic Okafor", "email": "vic@example.com", "role": "viewer"},
}
OPT3 = [["a", "Retry twice, then alert"], ["b", "Retry until it works"], ["c", "Never retry, always alert"]]
OPT4 = OPT3 + [["d", "Decide later"]]
OPT2 = [["a", "Yes, merge it"], ["b", "Hold for the next window"]]
LONG = "\n".join(f"Line {n}: the nightly sync writes a cursor after each batch, and a failed batch leaves the cursor where it was." for n in range(1, 16))

FAKE_GH = """#!/usr/bin/env python3
import json, sys
argv = sys.argv[1:]
prs = [{"number": n, "title": f"Change {n}", "state": "OPEN", "isDraft": False, "statusCheckRollup": [{"conclusion": "SUCCESS"}], "reviewDecision": ""} for n in (11, 12, 13)]
if argv[:2] == ["pr", "list"]:
    print(json.dumps(prs))
elif argv[:2] == ["pr", "view"]:
    print(json.dumps(next((p for p in prs if str(p["number"]) == argv[2]), prs[0])))
elif argv[:1] == ["api"]:
    print(json.dumps({"data": {"open": {"nodes": []}, "merged": {"nodes": []}}} if argv[1] == "graphql" else {"total_count": 0, "items": []} if argv[1].startswith("search/") else []))
"""


def main():
    now = datetime.now(timezone.utc)
    ago = lambda h: now - timedelta(hours=h)
    day = lambda d: (now + timedelta(days=d)).date().isoformat()
    tmp = tempfile.mkdtemp(prefix="factory-focus-")
    bin_dir = os.path.join(tmp, "bin")
    os.makedirs(bin_dir)
    with open(os.path.join(bin_dir, "gh"), "w", encoding="utf-8") as f:
        f.write(FAKE_GH)
    os.chmod(os.path.join(bin_dir, "gh"), 0o755)
    db = os.path.join(tmp, "statev2.sqlite")
    os.environ["FACTORY_HOME"] = tmp
    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
    os.environ.update(datasource_env(tmp, FACTORY_T3_DB=db))
    relay.trigger_delivery_async = lambda *a, **k: None  # nothing leaves this machine

    iso = store.iso
    con = sqlite3.connect(db)
    for table, cols in t3.COLUMNS.items():
        con.execute(f"create table {table} ({', '.join(cols)})")
    con.execute("insert into projection_projects values (?,?,?)", ("ws-acme", "/w/acme-app", None))
    threads = ["t-top", "t-soon", "t-late", "t-none", "t-f1", "t-f2", "t-sam", "t-vic"]
    for tid in threads:  # one session per item, waiting on its answer
        con.execute("insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
                    (tid, "ws-acme", f"Session {tid}", iso(ago(5)), iso(ago(0.2)), None, None, json.dumps({"lineage": {"rootThreadId": tid}})))
        con.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?,?)",
                    (tid, f"run-{tid}", "waiting", iso(ago(5)), None, json.dumps({"modelSelection": {"model": "sonnet"}}), "claude-1"))
        con.execute("insert into orchestration_v2_projection_runtime_requests values (?,?)", (tid, "pending"))
    if os.environ.get("FOCUS_T3"):  # Open in T3 on (test_focus_t3_browser.mjs): T3's environment id, and t-late closed in T3
        with open(os.path.join(tmp, "environment-id"), "w", encoding="utf-8") as f:
            f.write("env-test")
        con.execute("update orchestration_v2_projection_threads set archived_at=? where thread_id='t-late'", (iso(ago(1)),))
    con.commit()
    con.close()

    store.write("products.json", {"acme": {"name": "Acme", "workspaces": ["/w/acme-app"], "repos": ["acme/app"]}})

    def project(pid, phases, prs=()):
        store.save_project({"id": pid, "product": "acme", "kind": "build", "name": pid.replace("p-", "").title(), "prio": 1,
                            "phases": phases, "prs": list(prs), "createdAt": iso(ago(200)), "history": {}})

    phase = lambda due, blocked: [{"name": "Build", "total": 5, "merged": 1, "inPR": 1, "blocked": blocked, "start": day(-10), "due": day(due)}]
    project("p-pay", phase(3, 2), ["acme/app#11", "acme/app#12"])
    project("p-ops", phase(4, 1))
    project("p-docs", phase(20, 1))
    project("p-run", [], ["acme/app#13"])
    project("p-plain", [])
    store.write("roadmap.json", {"sources": {}, "items": [{"id": "R1", "product": "acme", "lane": "now", "rank": 1, "title": "Pay"}]})

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing = mock.MagicMock()
    signing.get_signing_key_from_jwt.return_value.key = key.public_key()
    access_jwt._get_jwks = lambda *a, **k: signing
    config.set_value("access.team", TEAM_URL)
    config.set_value("access.aud", "aud-1")
    config.set_value("team.people", json.dumps(PEOPLE), as_json=True)

    def ask(project_id, title, short, context, options=OPT3, reco="a", thread=None, hours=3, **extra):
        return store.add_ask_item(project_id, "action", title, short, context, options, reco, "The first option is the safe default.",
                                  "agent1", thread, at=iso(ago(hours)), extra=extra or None)["id"]

    ids = {}
    ids["top"] = ask("p-pay", "Retry policy for failed nightly syncs", "When a sync fails, retry on its own or stop and wait for you?",
                     LONG + "\nChanges: https://github.com/acme/app/pull/11 and #12.", OPT4, thread="t-top", hours=9)
    ids["tieSoon"] = ask("p-ops", "Which region hosts the read replica?", "Pick where the reporting replica runs.", "Reporting agents wait for a region.", thread="t-soon", hours=8)
    ids["tieLate"] = ask("p-docs", "Rename the Workspaces tab to Teams?", "Rename across the app?", "About 30 places and the docs.", OPT2, thread="t-late", hours=7)
    ids["tieNone"] = ask("p-run", "Merge the tracking copy change?", "Keep this wording?", "Copy only. https://github.com/acme/app/pull/13 waits on it.", OPT2, thread="t-none", hours=6)
    ids["f1"] = ask("p-plain", "Weekly digest: send day", "Which day should the digest go out?", "The job is built and idle.", thread="t-f1", hours=5)
    ids["f2"] = ask("p-plain", "Label printer: which model first", "Which printer does the first driver target?", "Interviews were split.", OPT2, thread="t-f2", hours=4)
    ids["f3"] = ask("p-plain", "Remove the old CSV export?", "Nobody used it for 60 days.", "Two scripts still import its helper.", OPT2, hours=3)
    ids["f4"] = ask("p-plain", "Archive the changelog entries?", "Older than a year.", "Housekeeping.", OPT2, hours=2.5)
    ids["f5"] = ask("p-plain", "Drop the weekly summary mail?", "Zero opens in 4 weeks.", "Mail is cheap but noisy.", OPT2, hours=2)
    ids["f6"] = ask("p-plain", "Round refund amounts to the cent?", "Exports show 3 decimals.", "Two customers reported it.", OPT3, hours=1)
    ids["forSam"] = ask("p-ops", "Which retry count should the new CI job use?", "Pick the retry count.", "The job flakes about 1 run in 8.", OPT3, thread="t-sam", hours=1, for_pm=True)
    ids["toVic"] = ask("p-docs", "Add the release date to the docs home page?", "Docs: release banner.", "2.14 ships on Friday.", OPT2, thread="t-vic", hours=1)
    owner = team.OWNER._replace(id="olive", name="Olive Reyes", owner=True)
    delegate.send(owner, ids["toVic"], {"type": "person", "id": "vic"}, "For your information.", 24, now=ago(0.5))

    tokens = {pid: jwt.encode({"iss": TEAM_URL, "aud": "aud-1", "email": PEOPLE[pid]["email"]}, key, algorithm="RS256") for pid in PEOPLE}
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/", "factoryHome": tmp, "tokens": tokens, "ids": ids}) + "\n")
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
