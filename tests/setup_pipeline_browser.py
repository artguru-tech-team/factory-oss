#!/usr/bin/env python3
"""Setup for the Today and Pipeline browser test: the product manager test's factory (sweep findings, signals,
prototypes, a Now lane, releases) plus supervisor findings, a rollback, a growth loop, a parked project, a fit
pair and a read of the open PRs. Prints one JSON line with the URL; serves until killed.
"""
import json
import os
from datetime import datetime
from unittest import mock

import setup_pm_browser as base

from factory import fit, pm, queue, release, serve, store

base_seed, base_release = base.seed, base.seed_release
# the build reads the disputes row's PR through the fake gh
os.environ["FAKE_GH_PR_VIEW_JSON"] = json.dumps({"number": 1510, "title": "feat: audit log evidence", "state": "OPEN",
                                                 "isDraft": False, "reviewDecision": "APPROVED", "statusCheckRollup": []})


def seed():
    base_seed()
    # before the build, so the page knows which PR the disputes row carries
    store.save_project(dict(store.find_project("disputes"), prs=["acme/app#1510"]))
    finding = lambda sig, sev, title, seen: {"signature": sig, "severity": sev, "title": title, "evidence": "exit 1 twice",
                                             "status": "open", "actions_at": [], "first_seen": seen, "last_seen": base.ago(0)}
    store.write("supervisor.json", {"last_run": base.ago(0), "findings": {
        "jobrun:nightly-export:t": finding("jobrun:nightly-export:t", "crit", "Job nightly-export failed", base.ago(0)),
        "disk:/:t": finding("disk:/:t", "warn", "Disk almost full", base.ago(12))}})
    store.save_project({"id": "activation", "product": "acme", "kind": "loop", "name": "Signup activation", "feat": "",
                        "prio": None, "next": [], "prs": [], "match": [], "createdAt": base.ago(20), "metric": "activated in a day",
                        "unit": "%", "baseline": 20.0, "target": 40.0, "running": "shorter signup form",
                        "exps": [["baseline", 20.0, True], ["welcome email", 27.5, True]]})
    base.project("mobile", "Mobile app", [base.phase("Build", 0, 4, base.day(60))],
                 parked={"reason": "waits for the design", "at": base.ago(3)})
    fit.add_plan_pair("kyc-lock", "usdc", "Both change the account settings page", now=base.NOW)
    store.write("fit.json", {**store.read("fit.json", {}), "lastRun": base.ago(1)})
    # a prototype that waits for a verdict, with an older version
    version = lambda v, status, days: {"v": v, "status": status, "date": base.ago(days), "file": f"protos/acme-search/v{v}.html",
                                       "note": "", "look_at": [], "decisions": None, "sent_back_reason": None, "pr": None,
                                       "agent": None, "thread": None}
    for v in (1, 2):
        store.write_text(f"protos/acme-search/v{v}.html", "<!doctype html><title>Search</title><p>Prototype</p>")
    store.save_protos([*store.protos(), {"id": "acme-search", "product": "acme", "feature": "Faster search", "project": "healthy",
                                         "versions": [version(2, "waiting", 1), version(1, "sent-back", 4)]}])


def seed_release():
    base_release()
    rel = release.release()
    rel["journal"].append({"at": base.ago(0), "product": "shop", "event": "rolled-back", "prs": [310], "sha": "5e1f00d",
                           "note": "errors rose after the deploy"})
    release.save_release(rel)

    def pr(n, title):
        return {"number": n, "title": title, "baseRefName": "develop", "headRefName": f"x/{n}", "isDraft": False,
                "mergeable": "MERGEABLE", "createdAt": base.ago(2), "updatedAt": base.ago(1), "author": "dev",
                "is_bot": False, "labels": [], "failing_contexts": 0, "has_pending": False, "review_state": "SUCCESS"}

    # #1600 is still in review, so it takes no train day and #1510 gets one on any weekday
    prs = {"acme/app": [pr(1510, "feat: audit log evidence"), {**pr(1600, "fix: typo on the pricing page"), "review_state": None}]}
    with mock.patch.object(queue, "open_prs", side_effect=lambda cfg, *a, **k: prs.get(cfg["repo"], [])), \
         mock.patch.object(queue, "base_ci", side_effect=lambda repo, br: {"state": "green", "branch": br, "failing": [], "reason": ""}):
        queue.queue(now=datetime.now(base.timezone.utc))
    pm.set_thread("t-pm-agent")  # a fit ask goes to the product manager's session
    pm.save_snapshot(serve.pm_data()[1])  # what a morning run stores: Flow's rows come from it


base.seed, base.seed_release = seed, seed_release

if __name__ == "__main__":
    base.main()
