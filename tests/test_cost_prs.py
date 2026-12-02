"""Tests for per-PR and per-issue cost accounting (tokens.compute_pr_costs)."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from factory import sources, store, t3, tokens
from factory.store import FactoryError

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _ev(sid, model, inp, out, cr=0, cw=0, dt=None):
    t = (dt or NOW - timedelta(hours=2)).timestamp()
    return {
        "provider": "Claude",
        "session_id": sid,
        "time": t,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cr,
        "cache_write": cw,
        "total": inp + cw + out,
        "cost": tokens.model_cost(model, inp, out, cr, cw),
    }


def _pr_link(repo, n):
    """One entry of a T3 thread payload's `pullRequests`, as T3 writes it."""
    url = f"https://github.com/{repo}/pull/{n}"
    return {"host": "github.com", "repository": repo, "number": n, "url": url, "source": "created",
            "linkedAt": "2026-11-30T10:50:00.000Z", "snapshot": {"state": "merged", "headBranch": "feat/x"},
            "stack": None}


def _issue_link(repo, n):
    """One entry of a T3 thread payload's `issues`, as T3 writes it."""
    return {"tracker": "github", "host": "github.com", "scope": repo, "key": str(n), "projectId": "p1",
            "url": f"https://github.com/{repo}/issues/{n}", "source": "agent",
            "linkedAt": "2026-11-30T10:50:00.000Z", "displayKey": f"#{n}", "title": f"Issue {n}"}


def _pr(n, repo="acme/acme-web", ago=timedelta(hours=6), branch=None, body="", closes=()):
    return {"repo": repo, "number": n, "title": f"PR {n}", "branch": branch or f"feat/{n}",
            "mergedAt": _iso(NOW - ago), "body": body, "closes": list(closes)}


def _issue(n, repo="acme/acme-web", ago=timedelta(hours=6), reason="COMPLETED"):
    return {"repo": repo, "number": n, "title": f"Issue {n}", "closedAt": _iso(NOW - ago), "stateReason": reason}


def _thread(tid, branch="", task="Build", project="acme-web", **extra):
    return {"thread": tid, "project": project, "product": "acme", "branch": branch, "task": task, **extra}


def _costs(prs=(), issues=(), events=(), threads=None, window="30d", **kw):
    return tokens.compute_pr_costs(projects=PROJECTS, products=PRODUCTS, window=window, events=list(events),
                                   session_to_thread=threads or {}, prs=list(prs), issues=list(issues),
                                   now=NOW, **kw)


PRODUCTS = {
    "acme": {"name": "Acme", "workspaces": ["/w/acme"], "repos": ["acme/acme-web", "acme/acme-api"]},
}
PROJECTS = [
    {"id": "acme-web", "product": "acme", "name": "Acme Web", "kind": "build", "match": ["acme-web/"], "prs": [], "phases": []},
    {"id": "acme-api", "product": "acme", "name": "Acme API", "kind": "build", "match": ["acme-api/"], "prs": [], "phases": []},
]


class CostPrsLinkingAndRollupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_linking_priority_t3_branch_closes_and_rollup(self):
        # PR #142: linked via t3 (builder), branch (reviewer), and Closes #88 (triage session on issue #88)
        # PR #143: linked only via branch
        # PR #144: linked only via Closes #89 (issue #89 session rolls up via "closes")
        # PR #145: no linked sessions -> cost unknown, excluded from avg
        # Issue #201: standalone closed issue -> keeps its own triage session, not in PR avg
        prs = [
            {
                "repo": "acme/acme-web",
                "number": 142,
                "title": "feat(auth): PKCE rotation",
                "branch": "feat/pkce",
                "mergedAt": _iso(NOW - timedelta(hours=6)),
                "body": "Fixes #88",
                "closes": [("acme/acme-web", 88)],
            },
            {
                "repo": "acme/acme-web",
                "number": 143,
                "title": "fix(ui): table keyboard nav",
                "branch": "fix/table-kbd",
                "mergedAt": _iso(NOW - timedelta(days=2)),
                "body": "",
                "closes": [],
            },
            {
                "repo": "acme/acme-web",
                "number": 144,
                "title": "fix(api): handle empty body",
                "branch": "fix/empty-body",
                "mergedAt": _iso(NOW - timedelta(days=3)),
                "body": "Closes #89",
                "closes": [],
            },
            {
                "repo": "acme/acme-web",
                "number": 145,
                "title": "docs: fix typo",
                "branch": "docs/typo",
                "mergedAt": _iso(NOW - timedelta(days=1)),
                "body": "",
                "closes": [],
            },
        ]
        issues = [
            {
                "repo": "acme/acme-web",
                "number": 88,
                "title": "Users logged out mid-session",
                "closedAt": _iso(NOW - timedelta(hours=6)),
                "stateReason": "COMPLETED",
            },
            {
                "repo": "acme/acme-web",
                "number": 89,
                "title": "Empty body 500 error",
                "closedAt": _iso(NOW - timedelta(days=3)),
                "stateReason": "COMPLETED",
            },
            {
                "repo": "acme/acme-web",
                "number": 201,
                "title": "Duplicate 429 report",
                "closedAt": _iso(NOW - timedelta(days=4)),
                "stateReason": "NOT_PLANNED",
            },
        ]

        # claude-sonnet-4-6: in $3/M, out $15/M, cr $0.30/M, cw $3.75/M
        # claude-haiku-4-5: in $1/M, out $5/M, cr $0.10/M, cw $1.25/M
        events = [
            # s1 (builder for PR #142, matches t3 AND branch -> t3 wins, counted once): $3 + $3 = $6.00
            _ev("s1", "claude-sonnet-4-6", 1_000_000, 200_000, cr=500_000, cw=0),
            # s2 (reviewer for PR #142, branch only): $1.50 + $1.50 = $3.00
            _ev("s2", "claude-sonnet-4-6", 500_000, 100_000),
            # s3 (triage on issue #88 -> rolls into PR #142 via closes): $1 + $1 = $2.00
            _ev("s3", "claude-haiku-4-5", 1_000_000, 200_000),
            # s4 (builder for PR #143 via branch): $3.00
            _ev("s4", "claude-sonnet-4-6", 1_000_000, 0),
            # s5 (triage on issue #89 -> links PR #144 via closes): $1.00
            _ev("s5", "claude-haiku-4-5", 1_000_000, 0),
            # s6 (standalone triage on issue #201): $1.00
            _ev("s6", "claude-haiku-4-5", 1_000_000, 0),
            # s_main (on generic branch "main" -> must NOT match anything)
            _ev("s_main", "claude-sonnet-4-6", 1_000_000, 0),
        ]
        session_to_thread = {
            "s1": {
                "thread": "t1", "hc": "1AAA", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "feat/pkce", "task": "Implement PKCE",
                "pullRequests": [_pr_link("acme/acme-web", 142)],
                "linkedIssues": [_issue_link("acme/acme-web", 88)],
            },
            "s2": {
                "thread": "t2", "hc": "2BBB", "who": "Delegate", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "feat/pkce", "task": "Review PR #142",
            },
            "s3": {
                "thread": "t3", "hc": "1CCC", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "", "task": "Triage: investigate #88 logout",
                "linkedIssues": [_issue_link("acme/acme-web", 88)],
            },
            "s4": {
                "thread": "t4", "hc": "1DDD", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "fix/table-kbd", "task": "acme-web/fix/table-kbd",
            },
            "s5": {
                "thread": "t5", "hc": "1EEE", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "", "task": "Triage: empty body",
                "linkedIssues": [_issue_link("acme/acme-web", 89)],
            },
            "s6": {
                "thread": "t6", "hc": "1FFF", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "", "task": "Triage: 429 spikes",
                "linkedIssues": [_issue_link("acme/acme-web", 201)],
            },
            "s_main": {
                "thread": "t_m", "hc": "1MMM", "who": "Thread", "provider": "Claude",
                "project": "acme-web", "product": "acme",
                "branch": "main", "task": "General chat",
            },
        }

        res = tokens.compute_pr_costs(
            projects=PROJECTS, products=PRODUCTS, window="7d",
            events=events, session_to_thread=session_to_thread,
            prs=prs, issues=issues, now=NOW,
        )
        by_id = {r["id"]: r for r in res["rows"]}

        # PR #142: t3 wins as row linkedBy; s1 (t3, $6.15 incl cache_read) + s2 (branch, $3.00) + s3 (closes, $2.00)
        # Wait: s1 cache_read = 500_000 * 0.30 / 1e6 = $0.15 -> s1 = $6.15!
        pr142 = by_id["pr-acme/acme-web-142"]
        self.assertEqual(pr142["linkedBy"], "t3")
        self.assertFalse(pr142["unknown"])
        self.assertEqual(pr142["roleUsd"], {"builder": 6.15, "reviewer": 3.0, "triage": 2.0})
        self.assertEqual(pr142["totalUsd"], 11.15)
        self.assertEqual({s["id"]: s["linkedBy"] for s in pr142["sessions"]}, {"s1": "t3", "s2": "branch", "s3": "closes"})
        # cache_read priced in USD ($0.15) but NOT counted in tokens.total
        self.assertEqual(pr142["tokens"]["cache"], 500_000)
        self.assertEqual(pr142["tokens"]["total"], 1_200_000 + 600_000 + 1_200_000)
        # per-model USD
        self.assertEqual(pr142["modelUsd"], {"claude-sonnet-4-6": 9.15, "claude-haiku-4-5": 2.0})

        # Issue #88: rolled into PR #142 (inclPr=142, rolledUp=True)
        iss88 = by_id["issue-acme/acme-web-88"]
        self.assertEqual(iss88["closedByPr"], "acme/acme-web#142")
        self.assertEqual(iss88["inclPr"], "acme/acme-web#142")
        self.assertTrue(iss88["rolledUp"])
        self.assertEqual(iss88["totalUsd"], 11.15)
        self.assertEqual(iss88["sessions"], pr142["sessions"])

        # PR #143: linked by branch
        pr143 = by_id["pr-acme/acme-web-143"]
        self.assertEqual(pr143["linkedBy"], "branch")
        self.assertEqual(pr143["totalUsd"], 3.0)

        # PR #144: linked by "Closes #89" in PR body
        pr144 = by_id["pr-acme/acme-web-144"]
        self.assertEqual(pr144["linkedBy"], "closes")
        self.assertEqual(pr144["totalUsd"], 1.0)
        iss89 = by_id["issue-acme/acme-web-89"]
        self.assertEqual(iss89["inclPr"], "acme/acme-web#144")
        self.assertTrue(iss89["rolledUp"])

        # PR #145: unknown
        pr145 = by_id["pr-acme/acme-web-145"]
        self.assertTrue(pr145["unknown"])
        self.assertIsNone(pr145["totalUsd"])
        self.assertIsNone(pr145["linkedBy"])

        # Issue #201: standalone closed issue
        iss201 = by_id["issue-acme/acme-web-201"]
        self.assertFalse(iss201["rolledUp"])
        self.assertIsNone(iss201["inclPr"])
        self.assertEqual(iss201["state"], "Closed (not planned)")
        self.assertEqual(iss201["roleUsd"], {"builder": 0.0, "reviewer": 0.0, "triage": 1.0})
        self.assertEqual(iss201["totalUsd"], 1.0)

        # Per-project totals: 3 costed PRs ($11.15 + $3.00 + $1.00 = $15.15), 1 unknown PR (#145 excluded from avg!),
        # 1 standalone issue ($1.00) -> total usd = $16.15 (NO double counting of #88/#89!), avgUsd = 15.15 / 3 = $5.05
        proj_web = next(p for p in res["projects"] if p["id"] == "acme-web")
        self.assertEqual(proj_web["prCount"], 4)
        self.assertEqual(proj_web["costedPrCount"], 3)
        self.assertEqual(proj_web["unknownPrCount"], 1)
        self.assertEqual(proj_web["issueCount"], 3)
        self.assertEqual(proj_web["rolledUpIssueCount"], 2)
        self.assertEqual(proj_web["prUsd"], 15.15)
        self.assertEqual(proj_web["totalUsd"], 16.15)
        self.assertEqual(proj_web["avgUsd"], 5.05)

    def test_native_subagent_counted_once_and_delegate_counted_separately(self):
        # Verify via real T3 SQLite fixture + thread_attribution_map AND compute_pr_costs
        db_path = os.path.join(self.tmp.name, "statev2.sqlite")
        con = sqlite3.connect(db_path)
        for table, cols in t3.COLUMNS.items():
            con.execute(f"create table {table} ({', '.join(cols)})")
        con.execute("create table projection_thread_pull_requests (thread_id, host, repository, number, url, source, linked_at, snapshot_json, stack_json)")
        con.execute("insert into projection_projects values (?,?,?)", ("p1", "/w/acme", None))

        parent_payload = {
            "branch": "feat/subagent-check",
            "lineage": {"rootThreadId": "t-parent"},
            "issues": [_issue_link("acme/acme-web", 7),
                       {**_issue_link("acme/acme-web", 8), "tracker": "linear"}],
            "branchPullRequest": {"projectId": "p1", "repository": "Acme/Acme-Web", "number": 50,
                                  "url": "https://github.com/acme/acme-web/pull/50"},
            "linkedPullRequest": None,
        }
        sub_payload = {
            "branch": "feat/subagent-check",
            "lineage": {"parentThreadId": "t-parent", "rootThreadId": "t-parent"},
        }
        del_payload = {
            "branch": "feat/subagent-check",
            "lineage": {"parentThreadId": "t-parent", "rootThreadId": "t-parent"},
        }
        con.executemany(
            "insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)",
            [
                ("t-parent", "p1", "acme-web/feat/subagent-check", "2026-11-30T10:00:00Z", "2026-11-30T11:00:00Z", None, None, json.dumps(parent_payload)),
                ("thread:provider:claudeAgent:native-thread:sub1", "p1", "Subagent scan", "2026-11-30T10:05:00Z", "2026-11-30T10:10:00Z", None, None, json.dumps(sub_payload)),
                ("thread:delegated-task:rev1", "p1", "Review PR #50", "2026-11-30T10:20:00Z", "2026-11-30T10:40:00Z", None, None, json.dumps(del_payload)),
            ],
        )
        # Native subagent shares parent's nativeId "sess-parent" (inserted FIRST to verify parent wins on collision)
        con.executemany(
            "insert into orchestration_v2_projection_provider_threads values (?,?,?)",
            [
                ("thread:provider:claudeAgent:native-thread:sub1", "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": "sess-parent"}})),
                ("t-parent", "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": "sess-parent"}})),
                ("thread:delegated-task:rev1", "claudeAgent", json.dumps({"nativeThreadRef": {"nativeId": "sess-del"}})),
            ],
        )
        con.execute(
            "insert into projection_thread_pull_requests values (?,?,?,?,?,?,?,?,?)",
            ("t-parent", "github.com", "acme/acme-web", 50, "https://github.com/acme/acme-web/pull/50", "agent", "2026-11-30T10:50:00Z", "{}", "null"),
        )
        con.commit()
        con.close()

        with mock.patch.dict(os.environ, {"FACTORY_T3_DB": db_path}):
            with t3.connect() as ro_con:
                thread_map, _ = t3.thread_attribution_map(ro_con, PRODUCTS, PROJECTS)

        self.assertEqual(thread_map["sess-parent"]["thread"], "t-parent")
        self.assertEqual(thread_map["sess-parent"]["pullRequests"], [("acme/acme-web", 50)])
        self.assertEqual(thread_map["sess-parent"]["linkedIssues"], [("acme/acme-web", 7)])  # GitHub only
        self.assertEqual(thread_map["sess-parent"]["branchPullRequests"], [("acme/acme-web", 50)])
        self.assertEqual(thread_map["sess-parent"]["created"], "2026-11-30T10:00:00Z")

        events = [
            _ev("sess-parent", "claude-sonnet-4-6", 1_000_000, 0),  # $3.00 (includes native subagent)
            _ev("sess-del", "claude-haiku-4-5", 1_000_000, 0),      # $1.00 (separate delegate)
        ]
        prs = [
            {
                "repo": "acme/acme-web",
                "number": 50,
                "title": "feat: subagent check",
                "branch": "feat/subagent-check",
                "mergedAt": _iso(NOW - timedelta(hours=12)),
                "body": "",
                "closes": [],
            }
        ]
        res = tokens.compute_pr_costs(
            projects=PROJECTS, products=PRODUCTS, window="24h",
            events=events, session_to_thread=thread_map,
            prs=prs, issues=[], now=NOW,
        )
        row = res["rows"][0]
        self.assertEqual(row["totalUsd"], 2.5)  # half the parent ($1.50, the rest is open issue #7) + $1.00
        self.assertEqual(row["roleUsd"], {"builder": 1.5, "reviewer": 1.0, "triage": 0.0})
        self.assertEqual(len(row["sessions"]), 2)

    def test_window_by_merge_date_with_full_lifetime_cost(self):
        # PR #10 merged 2 days ago (in 7d window), but its session ran 20 days ago -> full lifetime cost included
        # PR #11 merged 10 days ago (outside 7d, inside 30d), even though an event ran 1 day ago -> excluded from 7d
        prs = [
            {
                "repo": "acme/acme-api",
                "number": 10,
                "title": "feat: long-running work",
                "branch": "feat/long",
                "mergedAt": _iso(NOW - timedelta(days=2)),
                "body": "",
                "closes": [],
            },
            {
                "repo": "acme/acme-api",
                "number": 11,
                "title": "feat: older merge",
                "branch": "feat/older",
                "mergedAt": _iso(NOW - timedelta(days=10)),
                "body": "",
                "closes": [],
            },
        ]
        events = [
            _ev("s10", "claude-sonnet-4-6", 1_000_000, 0, dt=NOW - timedelta(days=20)),  # $3.00
            _ev("s11", "claude-sonnet-4-6", 1_000_000, 0, dt=NOW - timedelta(days=1)),   # $3.00
        ]
        session_to_thread = {
            "s10": {"thread": "t10", "project": "acme-api", "product": "acme", "branch": "feat/long", "task": "Build"},
            "s11": {"thread": "t11", "project": "acme-api", "product": "acme", "branch": "feat/older", "task": "Build"},
        }

        res_7d = tokens.compute_pr_costs(
            projects=PROJECTS, products=PRODUCTS, window="7d",
            events=events, session_to_thread=session_to_thread, prs=prs, issues=[], now=NOW,
        )
        self.assertEqual([r["number"] for r in res_7d["rows"]], [10])
        self.assertEqual(res_7d["rows"][0]["totalUsd"], 3.0)

        res_30d = tokens.compute_pr_costs(
            projects=PROJECTS, products=PRODUCTS, window="30d",
            events=events, session_to_thread=session_to_thread, prs=prs, issues=[], now=NOW,
        )
        self.assertEqual([r["number"] for r in res_30d["rows"]], [10, 11])

        res_24h = tokens.compute_pr_costs(
            projects=PROJECTS, products=PRODUCTS, window="24h",
            events=events, session_to_thread=session_to_thread, prs=prs, issues=[], now=NOW,
        )
        self.assertEqual(res_24h["rows"], [])
        self.assertIsNone(res_24h["summary"]["avgUsd"])

        with self.assertRaises(FactoryError):
            tokens.compute_pr_costs(projects=PROJECTS, products=PRODUCTS, window="90d", events=[], session_to_thread={}, prs=[], issues=[], now=NOW)

    def test_split_sessions_and_totals_reconcile(self):
        # s_multi: PRs #1 and #2 plus issue #3 (closed by #2) -> 2 items, $3 each way
        # s_old:   PR #1 and PR #9, merged before the 7d window -> half its spend lands on a row
        # s_none:  linked to nothing -> unattributed; s_other: no project, linked to nothing
        prs = [_pr(1), _pr(2, body="Closes #3"), _pr(9, ago=timedelta(days=10))]
        threads = {
            "s_multi": _thread("a", pullRequests=[_pr_link("acme/acme-web", 1), _pr_link("acme/acme-web", 2)],
                               linkedIssues=[_issue_link("acme/acme-web", 3)]),
            "s_old": _thread("b", task="Review PR", pullRequests=[_pr_link("acme/acme-web", 1),
                                                               _pr_link("acme/acme-web", 9)]),
            "s_none": _thread("c"),
        }
        events = [_ev("s_multi", "claude-sonnet-4-6", 2_000_000, 0),  # $6
                  _ev("s_old", "claude-sonnet-4-6", 1_000_000, 0),    # $3
                  _ev("s_none", "claude-sonnet-4-6", 1_000_000, 0),   # $3
                  _ev("s_other", "claude-haiku-4-5", 1_000_000, 0)]   # $1
        for window, linked in (("30d", 9.0), ("7d", 7.5)):
            res = _costs(prs, [_issue(3)], events, threads, window=window)
            by_n = {r["number"]: r for r in res["rows"]}
            self.assertEqual(by_n[1]["totalUsd"], 4.5)
            self.assertEqual(by_n[1]["roleUsd"], {"builder": 3.0, "reviewer": 1.5, "triage": 0.0})
            self.assertEqual(by_n[1]["tokens"]["total"], 1_500_000)
            self.assertEqual(by_n[2]["totalUsd"], 3.0)
            self.assertTrue(by_n[1]["shared"] and by_n[2]["shared"])
            self.assertEqual({s["id"]: s["splitOver"] for s in by_n[1]["sessions"]}, {"s_multi": 2, "s_old": 2})
            s = res["summary"]
            self.assertEqual((s["allUsd"], s["linkedUsd"], s["unattributedUsd"]), (13.0, linked, 13.0 - linked))
            self.assertEqual(sum(p["projectSpendUsd"] for p in res["projects"]), s["allUsd"])
            self.assertEqual(sum(p["totalUsd"] for p in res["projects"]), s["totalUsd"])
            unassigned = next(p for p in res["projects"] if p["id"] == "unassigned")
            self.assertEqual(unassigned["projectSpendUsd"], 1.0)
            # invariant: row costs == distinct linked session costs (when every item is a row) <= all spend
            row_sum = sum(r["totalUsd"] or 0 for r in res["rows"] if not r["rolledUp"])
            self.assertEqual(row_sum, linked)
            self.assertLessEqual(row_sum, s["allUsd"])
            if window == "30d":
                self.assertEqual(row_sum, 6.0 + 3.0)

    def test_partial_rows_stay_out_of_the_average(self):
        prs = [_pr(n) for n in range(1, 6)]

        def linked(n, **extra):
            return _thread(f"t{n}", pullRequests=[_pr_link("acme/acme-web", n)], **extra)

        threads = {"ok1": linked(1),
                   "ok2": linked(2), "unknown-model": linked(2),
                   "ok3": linked(3), "free": linked(3),
                   "ok4": linked(4), "silent": {**linked(4), "thread": "t4-silent"},
                   "sub": linked(4, who="Subagent"),
                   "old": linked(5, created=_iso(NOW - timedelta(days=45)))}
        free = {**_ev("free", "opencode/some-free-model", 1000, 10), "cost": 0.0, "provider": "OpenCode"}
        events = [_ev(s, "claude-sonnet-4-6", 1_000_000, 0) for s in ("ok1", "ok2", "ok3", "ok4", "old")]
        events += [_ev("unknown-model", "mystery-1", 1000, 10), free]
        res = _costs(prs, events=events, threads=threads)
        by_n = {r["number"]: r for r in res["rows"]}
        self.assertEqual([by_n[n]["partial"] for n in range(1, 6)], [False, True, True, True, True])
        self.assertEqual([by_n[n]["unpricedSessions"] for n in range(1, 6)], [0, 1, 1, 1, 0])
        silent = next(s for s in by_n[4]["sessions"] if s["id"] == "silent")
        self.assertTrue(silent["noTelemetry"])
        self.assertEqual({s["id"] for s in by_n[4]["sessions"]}, {"ok4", "silent"})  # the native subagent is in its parent
        self.assertTrue(by_n[5]["sessions"][0]["predatesTelemetry"])
        s = res["summary"]
        self.assertEqual((s["costedPrCount"], s["partialPrCount"], s["unknownPrCount"]), (1, 4, 0))
        self.assertEqual((s["avgUsd"], s["totalUsd"]), (3.0, 15.0))

    def test_a_priced_thread_is_partial_when_the_cache_is_older_than_its_session(self):
        cache = os.path.join(self.tmp.name, "usage.json")
        with open(cache, "w") as f:
            f.write("{}")
        written = (NOW - timedelta(hours=1)).timestamp()
        os.utime(cache, (written, written))

        def sid(n, ago, provider="Claude"):
            return _thread(f"t{n}", provider=provider, sessionSeen=_iso(NOW - ago),
                           pullRequests=[_pr_link("acme/acme-web", n)])

        old, new = timedelta(hours=3), timedelta(minutes=5)
        threads = {"a1": sid(1, old), "a2": sid(1, old),             # priced under a1 only
                   "b1": sid(2, old), "b2": sid(2, new),             # b2 is newer than the cache
                   "c1": sid(3, new),                                # has telemetry, but ran on after the cache was written
                   "d1": sid(4, old),                                # no telemetry under any id
                   "e1": sid(5, old, "OpenCode"), "e2": sid(5, new, "OpenCode"),  # read live, no cache
                   "f1": sid(6, new)}                                # nothing yet, newer than the cache
        events = [_ev(s, "claude-sonnet-4-6", 1_000_000, 0) for s in ("a1", "b1", "c1", "e1")]
        with mock.patch.dict(os.environ, {"FACTORY_USAGE_CACHE": cache}):
            res = _costs([_pr(n) for n in range(1, 7)], events=events, threads=threads)
        by_n = {r["number"]: r for r in res["rows"]}
        stale = "usage cache older than this session"
        self.assertEqual({n: (r["partial"], r["unknown"], r["reason"]) for n, r in by_n.items()},
                         {1: (False, False, None), 2: (True, False, stale), 3: (True, False, stale),
                          4: (False, True, "no telemetry"), 5: (False, False, None), 6: (False, True, stale)})
        a2 = next(s for s in by_n[1]["sessions"] if s["id"] == "a2")
        self.assertEqual((a2["noTelemetry"], a2["unpriced"], by_n[1]["unpricedSessions"]), (True, False, 0))

    def test_the_share_outside_the_list_adds_up(self):
        # one session over a merged PR, an open PR and a PR of the other project: a third each
        threads = {"s": _thread("a", pullRequests=[_pr_link("acme/acme-web", 1), _pr_link("acme/acme-web", 50),
                                                   _pr_link("acme/acme-api", 2)])}
        prs = [_pr(1), _pr(2, repo="acme/acme-api", branch="x")]
        events = [_ev("s", "claude-sonnet-4-6", 1_000_000, 0)]
        for project, total in ((None, 2.0), ("acme-web", 2.0)):
            threads["s"]["project"] = "acme-web"
            s = _costs(prs, events=events, threads=threads, project=project)["summary"]
            self.assertEqual((s["totalUsd"], s["outsideListUsd"], s["linkedSessionsUsd"]),
                             (s["totalUsd"], round(3.0 - s["totalUsd"], 2), 3.0))
        self.assertEqual(_costs(prs, events=events, threads=threads)["summary"]["outsideListUsd"], 1.0)

    def test_linked_and_unattributed_add_up_to_the_cent(self):
        threads = {"s": _thread("a", pullRequests=[_pr_link("acme/acme-web", 1)])}
        events = [{**_ev(s, "claude-sonnet-4-6", 1, 0), "cost": 0.005} for s in ("s", "other")]
        s = _costs([_pr(1)], events=events, threads=threads)["summary"]
        self.assertEqual(round(s["linkedUsd"] + s["unattributedUsd"], 2), s["allUsd"])

    def test_branch_only_without_a_t3_link(self):
        prs = [_pr(1, branch="feat/x"), _pr(2, branch="feat/x", repo="acme/acme-api"),
               _pr(3, branch="release/1.2"), _pr(4)]
        threads = {"by-branch": _thread("a", branch="feat/x"),
                   "release": _thread("b", branch="release/1.2",
                                      branchPullRequests=[["acme/acme-web", 3]]),
                   "t3-wins": _thread("c", branch="feat/x", pullRequests=[_pr_link("acme/acme-web", 4)]),
                   "number-in-title": _thread("d", task="Triage: #4 again")}
        events = [_ev(s, "claude-sonnet-4-6", 1_000_000, 0) for s in threads]
        by_n = {r["number"]: r for r in _costs(prs, events=events, threads=threads)["rows"]}
        self.assertEqual({n: [s["id"] for s in r["sessions"]] for n, r in by_n.items()},
                         {1: ["by-branch"], 2: ["by-branch"], 3: [], 4: ["t3-wins"]})
        self.assertEqual((by_n[1]["totalUsd"], by_n[2]["totalUsd"]), (1.5, 1.5))

    def test_a_negated_closing_word_rolls_nothing_up(self):
        for body in ("This does not fix #9.", "It doesn't close #9", "Not going to resolve #9"):
            res = _costs([_pr(1, body=body, closes=[("acme/acme-web", 9)])], [_issue(9)])
            self.assertFalse(any(r["rolledUp"] for r in res["rows"]), body)
        for body in ("Not a refactor. Fixes #9", "## Why not\nFixes #9", "This not only fixes #9"):
            res = _costs([_pr(1, body=body)], [_issue(9)])
            self.assertEqual(next(r for r in res["rows"] if r["kind"] == "issue")["inclPr"],
                             "acme/acme-web#1", body)
        both = [("acme/acme-web", 9), ("acme/acme-web", 10)]
        for body in ("Closes #9 later, this does not close #10", "Closes #9. We cannot close #10",
                     "Closes #9, never fully closes #10", "Closes #9; does **not** close #10",
                     "Closes #9 but won\u2019t fix #10"):
            self.assertEqual(tokens._closed_refs(_pr(1, body=body, closes=both)), [both[0]], body)

    def test_the_cut_keeps_totals_and_never_orphans_a_rolled_up_issue(self):
        prs = [_pr(n, ago=timedelta(hours=n), body="Closes #90" if n == 5 else "") for n in range(1, 6)]
        threads = {f"s{n}": _thread(f"t{n}", pullRequests=[_pr_link("acme/acme-web", n)]) for n in range(1, 6)}
        events = [_ev(s, "claude-sonnet-4-6", 1_000_000, 0) for s in threads]
        res = _costs(prs, [_issue(90, ago=timedelta(minutes=1))], events, threads, limit=3)
        self.assertEqual([r["number"] for r in res["rows"]], [1, 2])  # #90 was newest; its PR is past the cut
        self.assertTrue(res["summary"]["truncated"])
        self.assertEqual((res["summary"]["prCount"], res["summary"]["totalUsd"], res["summary"]["count"]), (5, 15.0, 6))
        proj_web = next(p for p in res["projects"] if p["id"] == "acme-web")
        self.assertEqual((proj_web["prCount"], proj_web["totalUsd"]), (5, 15.0))

    def test_unknown_only_project_has_no_average(self):
        res = _costs([_pr(1)])
        self.assertIsNone(res["summary"]["avgUsd"])
        self.assertEqual(res["summary"]["unknownPrCount"], 1)
        self.assertEqual(res["summary"]["unknownIssueCount"], 0)
        self.assertFalse(res["rows"][0]["partial"])

    def test_unknown_issue_count_and_rollup_dedupe(self):
        # PR #1: unknown, closes #11 (rolled up -> not double-counted in unknownIssueCount)
        # PR #2: costed, merged before window, closes #12 (not rolled up -> counted)
        # Issue #13: unlinked unknown issue, oldest so it falls past limit=3
        # Issue #14: standalone priced issue -> not unknown
        prs = [_pr(1, ago=timedelta(hours=1), body="Closes #11"),
               _pr(2, ago=timedelta(days=40), body="Closes #12"),
               _pr(3, ago=timedelta(hours=2))]
        issues = [_issue(11, ago=timedelta(hours=3)),
                  _issue(12, ago=timedelta(hours=4)),
                  _issue(13, ago=timedelta(days=5)),
                  _issue(14, ago=timedelta(hours=5))]
        threads = {
            "s3": _thread("t3", pullRequests=[_pr_link("acme/acme-web", 3)]),
            "s14": _thread("t14", task="Triage #14", linkedIssues=[_issue_link("acme/acme-web", 14)]),
        }
        events = [_ev("s3", "claude-sonnet-4-6", 1_000_000, 0),
                  _ev("s14", "claude-haiku-4-5", 1_000_000, 0)]
        res = _costs(prs, issues, events, threads, limit=3)
        self.assertTrue(res["summary"]["truncated"])
        self.assertNotIn("issue-acme/acme-web-13", [r["id"] for r in res["rows"]])
        self.assertEqual(res["summary"]["unknownPrCount"], 1)
        self.assertEqual(res["summary"]["rolledUpIssueCount"], 1)
        self.assertEqual(res["summary"]["unknownIssueCount"], 2)  # #12 and #13; #11 rolled into PR #1
        proj_web = next(p for p in res["projects"] if p["id"] == "acme-web")
        self.assertEqual(proj_web["unknownIssueCount"], 2)

        # With double-count avoidance off (rolledUp=False), rolled-up unknown issues count too
        zero_roles = dict.fromkeys(tokens._ROLES, 0.0)
        zero_tok = {k: 0.0 for k, _ in tokens._TOKEN_FIELDS}
        base = {"_usd": 0.0, "_roles": zero_roles, "_tokens": zero_tok, "unknown": True, "partial": False}
        rows_on = [
            {**base, "kind": "pr", "rolledUp": False},
            {**base, "kind": "issue", "rolledUp": True},
            {**base, "kind": "issue", "rolledUp": False},
        ]
        rows_off = [{**r, "rolledUp": False} for r in rows_on]
        self.assertEqual(tokens._totals(rows_on)["unknownIssueCount"], 1)
        self.assertEqual(tokens._totals(rows_off)["unknownIssueCount"], 2)

    def test_fetch_pr_issue_history_caches_and_serves_stale_reads(self):
        calls, down = [], set()

        def fake_gh(*args):
            q = next(a for a in args if a.startswith("q="))
            calls.append(q)
            kind = "pr" if "is:pr" in q else "issue"
            if "acme/acme-api" in q or kind in down:
                raise FactoryError("HTTP 404")
            node = ({"number": 7, "title": "PR 7", "mergedAt": "2026-11-30T10:00:00Z", "headRefName": "feat/7",
                     "body": "", "closingIssuesReferences": {
                         "nodes": [{"number": 2, "repository": {"nameWithOwner": "acme/acme-web"}}]}}
                    if kind == "pr" else {"number": 2, "closedAt": "2026-11-30T10:00:00Z"})
            return {"data": {"search": {"nodes": [node], "pageInfo": {"hasNextPage": True, "endCursor": "c"}}}}

        def fetch(at, **kw):
            warnings = []
            prs, issues = tokens.fetch_pr_issue_history(["acme/acme-web", "acme/acme-api"], at, warnings, limit=1, **kw)
            return prs, issues, warnings

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh):
            down.add("issue")
            prs, issues, warnings = fetch(NOW)
            self.assertEqual(([p["number"] for p in prs], issues), ([7], []))  # a failed issue read keeps the PRs
            self.assertTrue(all("sort:updated-desc" in q for q in calls))
            self.assertTrue(any("cut at 1" in w for w in warnings), warnings)
            self.assertTrue(any("acme/acme-api" in w for w in warnings), warnings)
            down.clear()
            fetch(NOW)
            calls.clear()
            prs, issues, warnings = fetch(NOW + timedelta(minutes=59))
            self.assertEqual([q for q in calls if "acme/acme-web" in q], [])  # cached
            self.assertEqual((prs[0]["closes"], issues[0]["number"]), ([["acme/acme-web", 2]], 2))
            self.assertTrue(any("cut at 1" in w for w in warnings), warnings)
            down.update({"pr", "issue"})
            prs, issues, warnings = fetch(NOW + timedelta(minutes=61))
            self.assertEqual((len(prs), len(issues)), (1, 1))
            self.assertTrue(any("showing the read of" in w for w in warnings), warnings)

    def test_two_repo_spellings_do_not_create_two_rows(self):
        queries = []

        def fake_gh(*args):
            q = next(a for a in args if a.startswith("q="))
            queries.append(q)
            if "is:issue" in q:
                return {"data": {"search": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}
            return {"data": {"search": {"nodes": [{
                "number": 50, "title": "Mixed PR", "mergedAt": _iso(NOW - timedelta(hours=3)),
                "headRefName": "feat/cap", "body": "", "closingIssuesReferences": {"nodes": []},
            }], "pageInfo": {"hasNextPage": False}}}}

        with mock.patch.object(sources, "gh_json", side_effect=fake_gh):
            fetched_prs, fetched_issues = tokens.fetch_pr_issue_history(["Acme/Acme-Web", "acme/acme-web"], NOW, [])
        self.assertEqual(len([q for q in queries if "is:pr" in q]), 1)
        self.assertEqual(len(fetched_prs), 1)

        threads = {"s1": _thread("t1", pullRequests=[_pr_link("acme/acme-web", 50)])}
        events = [_ev("s1", "claude-sonnet-4-6", 1_000_000, 0)]
        res = _costs([_pr(50, repo="Acme/Acme-Web"), _pr(50, repo="acme/acme-web")],
                     fetched_issues, events, threads)
        self.assertEqual(len(res["rows"]), 1)
        self.assertEqual((res["summary"]["prCount"], res["rows"][0]["totalUsd"]), (1, 3.0))


if __name__ == "__main__":
    unittest.main()
