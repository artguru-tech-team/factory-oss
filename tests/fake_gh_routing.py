#!/usr/bin/env python3
"""Fake `gh` for the Review routing browser test: five open PRs of o/r with different risks, never the
network. setup_review_routing_browser.py copies it to <FACTORY_HOME>/bin/gh and puts that directory first
on PATH. FACTORY_ROUTING_FAIL=1 makes every gh call fail (GitHub unreachable); FACTORY_ROUTING_EMPTY=1
returns no open PRs.
"""
import json
import os
import sys

REPO = "o/r"
# number: (title, labels, changed files)
PRS = {
    142: ("Fix idempotency key collision on payout retry", [], ["payouts/retry.py", "src/stripe_events.py"]),
    209: ("Rotate signing keys on JWKS cache miss", ["risk:high"], ["src/auth/jwks.ts"]),
    51: ("Add CSV export filter for archived tenants", [], ["exports/tenants.ts"]),
    314: ("Debounce shipping address autocomplete on blur", ["risk:medium"], ["ui/shipping_form.tsx"]),
    88: ("Clarify webhook retry backoff in API reference", ["risk:low"], ["docs/webhooks.md"]),
}


def arg(argv, flag):
    try:
        return argv[argv.index(flag) + 1]
    except (ValueError, IndexError):
        return None


def main():
    argv = sys.argv[1:]
    if not argv:
        return
    if os.environ.get("FACTORY_ROUTING_FAIL") == "1":
        sys.stderr.write("gh: GitHub unreachable (fake)\n")
        sys.exit(1)
    if argv[0] == "pr" and argv[1] == "list":
        empty = os.environ.get("FACTORY_ROUTING_EMPTY") == "1"
        print(json.dumps([] if empty else [
            {"number": n, "title": t, "headRefOid": f"{n:040x}", "isDraft": False,
             "updatedAt": "2026-12-01T00:00:00Z",
             "url": f"https://github.com/{REPO}/pull/{n}"} for n, (t, _, _) in PRS.items()]))
        return
    if argv[0] == "pr" and argv[1] == "view":
        n = int(argv[2])
        title, labels, files = PRS[n]
        print(json.dumps({"body": "", "headRefOid": f"{n:040x}", "baseRefName": "main", "isCrossRepository": False,
                          "labels": [{"name": l} for l in labels], "changedFiles": len(files), "comments": []}))
        return
    if argv[0] == "api" and "/pulls/" in argv[1]:
        n = int(argv[1].split("/pulls/")[1].split("/")[0])
        page = int(argv[1].rsplit("=", 1)[1])
        print(json.dumps([{"filename": f} for f in PRS[n][2]] if page == 1 else []))
        return
    if argv[0] == "api" and argv[1] == "graphql":
        query = arg(argv, "-f") or ""
        refs = {"totalCount": 0, "nodes": []}
        if "pullRequest(number" in " ".join(argv):
            print(json.dumps({"data": {"repository": {"pullRequest": {"closingIssuesReferences": refs}}}}))
        else:  # the board's query
            print(json.dumps({"data": {"open": {"nodes": []}, "merged": {"nodes": []}}}))
        return
    # anything else the build asks: succeed with nothing


if __name__ == "__main__":
    main()
