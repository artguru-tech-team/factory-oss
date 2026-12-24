"""Develop queue: open PR reading, classification, train scheduling, and overrides."""
import re
import time
from datetime import datetime
from urllib.parse import quote, urlsplit

from . import cases, config, release, review_trust, sources, store
from .store import FactoryError

_sleep = time.sleep

TUNIS = release.TUNIS
_parse_utc = release._parse_utc
_try_parse_utc = release._try_parse_utc
_now_utc = release._now_utc


OPEN_PRS_QUERY = """query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100, after: $cursor) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        baseRefName
        headRefName
        headRefOid
        isDraft
        mergeable
        createdAt
        updatedAt
        author {
          login
        }
        labels(first: 50) {
          nodes {
            name
          }
        }
        commits(last: 1) {
          nodes {
            commit {
              oid
              statusCheckRollup {
                state
                contexts(first: 100) {
                  nodes {
                    __typename
                    ... on CheckRun {
                      name
                      conclusion
                    }
                    ... on StatusContext {
                      context
                      state
                      description
                      targetUrl
                      creator {
                        login
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}"""

BAD_CONCLUSIONS = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
_RUNS_JQ = "{workflow_runs: [(.workflow_runs // [])[] | {id, workflow_id, name, path, head_sha, status, conclusion, created_at, html_url}]}"
_SKIP_CONCLUSIONS = {"", "cancelled", "skipped", "neutral", "stale"}
MAJOR_BUMP_RE = re.compile(r"from\s+v?(\d+)(?:\.\S*)?\s+to\s+v?(\d+)\b", re.IGNORECASE)
FEAT_RE = re.compile(r"^feat", re.IGNORECASE)
DOCS_RE = re.compile(r"^docs", re.IGNORECASE)
REPO_PR_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)$")
RELEASE_HEAD_RE = re.compile(r"^(develop$|release/|release-please--|revert|hotfix/|[^/]+/chore/release-)")
ALLOWED_ACTIONS = {"ok", "front", "hold", "unhold", "agent", "retarget", "close"}


def _split_repo(repo_str: str) -> tuple[str, str]:
    parts = repo_str.strip().split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise FactoryError(f"invalid repo {repo_str!r}")
    return parts[0], parts[1]


def wanted_base(product: dict) -> str:
    """The base the queue merges onto: the product's own base (default main on
    the factory flow, develop everywhere else)."""
    if product.get("flow") == "factory":
        return product.get("base") or "main"
    return product.get("base") or "develop"


def _clean_gh_text(text: str | None, limit: int = 80) -> str:
    """Sanitize untrusted GitHub text: strip links, collapse to one line, cut to limit."""
    s = store.strip_links(text or "")
    s = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in s)
    return " ".join(s.split())[:limit].strip()


def _safe_gh_url(url: str | None) -> str:
    u = url.strip() if isinstance(url, str) else ""
    p = urlsplit(u) if u and not any(ch.isspace() for ch in u) else None
    return u if p and p.scheme in ("http", "https") and p.netloc and "@" not in p.netloc else ""


def _commit_link(repo: str, sha: str, raw_url: str | None = None) -> str:
    return _safe_gh_url(raw_url) or (f"https://github.com/{repo}/commit/{sha}" if repo and sha else "")


def _run_key(r: dict) -> tuple[str, int]:
    rid = r.get("id")
    return (r.get("created_at") or "", rid if isinstance(rid, int) else int(rid) if isinstance(rid, str) and rid.isdigit() else 0)


def _red_reason(failing: list[str], sha: str, c_url: str, s_sha: str, s_at: str, since_at_least: bool) -> str:
    since_word = "since at least" if since_at_least else "since"
    bits = ([f"{s_at[:16].replace('T', ' ')} UTC"] if s_at else []) + ([f"on {s_sha[:7]}"] if s_sha and s_sha != sha else [])
    return f"{', '.join(failing) or 'CI'} failing on {sha[:7] or '?'}" + (f" ({since_word} {' '.join(bits)})" if bits else "") + (f" {c_url}" if c_url else "")


def base_ci(repo: str, branch: str) -> dict:
    """Judge a base branch's own CI from push workflow runs and head commit statuses.

    ponytail: a deleted workflow whose last run failed stays red until it leaves the
    last 100 push runs; the page names the workflow, so a person can see it. Check runs of other
    apps are not read: add them when a product's CI lives there.
    "unsettled" says the head commit itself has no verdict yet (checks running or cancelled): the plan
    goes on with the last verdict, the recheck before a merge waits.
    """
    def _unk(detail: str, reason: str | None = None) -> dict:
        d = _clean_gh_text(detail) or "unknown"
        return {"state": "unknown", "branch": branch, "failing": [], "detail": d, "reason": reason or f"{branch} CI not read ({d})"}
    try:
        runs_res = sources.gh_json("api", "-X", "GET", f"repos/{repo}/actions/runs", "-f", f"branch={branch}", "-f", "event=push", "-f", "per_page=100", "--jq", _RUNS_JQ)
        status_res = sources.gh_json("api", f"repos/{repo}/commits/{quote(branch, safe='')}/status")
    except Exception as e:
        msg = _clean_gh_text(str(e)) or "gh error"
        return _unk(msg, f"{branch} CI not read: {msg}")
    if not isinstance(runs_res, dict) or not isinstance(status_res, dict) or (runs_res.get("workflow_runs") is not None and not isinstance(runs_res.get("workflow_runs"), list)):
        return _unk("invalid response")

    by_wf: dict[str, list[dict]] = {}
    for r in sorted((x for x in (runs_res.get("workflow_runs") or ()) if isinstance(x, dict)), key=_run_key, reverse=True):
        if (r.get("status") or "").lower() == "completed" and (r.get("conclusion") or "").lower() not in _SKIP_CONCLUSIONS:
            wf_key = str(r["workflow_id"]) if r.get("workflow_id") is not None else (r.get("path") or r.get("name") or str(r.get("id") or ""))
            by_wf.setdefault(wf_key, []).append(r)

    red_wfs, green_wfs = [], []
    for wf_runs in by_wf.values():
        if (wf_runs[0].get("conclusion") or "").lower() == "success":
            green_wfs.append(wf_runs[0])
            continue
        first_ok = next((i for i, x in enumerate(wf_runs[1:], 1) if (x.get("conclusion") or "").lower() == "success"), None)
        since_run = wf_runs[first_ok - 1] if first_ok is not None else wf_runs[-1]
        red_wfs.append((wf_runs[0], since_run, first_ok is not None))

    statuses = status_res.get("statuses") if isinstance(status_res.get("statuses"), list) else []
    red_st = [s for s in statuses if isinstance(s, dict) and (s.get("state") or "").lower() in ("failure", "error")]
    green_st = any(isinstance(s, dict) and (s.get("state") or "").lower() == "success" for s in statuses)

    head = status_res.get("sha") or ""
    on_head: dict = {}  # workflow -> its newest run on the head commit
    for r in sorted((x for x in (runs_res.get("workflow_runs") or ()) if isinstance(x, dict) and head and x.get("head_sha") == head), key=_run_key, reverse=True):
        on_head.setdefault(r.get("workflow_id") or r.get("path"), r)
    unsettled = (any((r.get("status") or "").lower() != "completed" or (r.get("conclusion") or "").lower() == "cancelled" for r in on_head.values())
                 or any(isinstance(s, dict) and (s.get("state") or "").lower() == "pending" for s in statuses))

    if red_wfs or red_st:
        red_wfs.sort(key=lambda x: _run_key(x[0]), reverse=True)
        failing = list(dict.fromkeys([_clean_gh_text(h.get("name") or h.get("path")) or "workflow" for h, _, _ in red_wfs] + [_clean_gh_text(s.get("context")) or "status" for s in red_st]))
        if red_wfs:
            latest = red_wfs[0][0]
            _, oldest, saw_green = min(red_wfs, key=lambda x: _run_key(x[1]))
            sha = latest.get("head_sha") or ""
            c_url = _commit_link(repo, sha, latest.get("html_url"))
            s_sha, s_at = oldest.get("head_sha") or sha, oldest.get("created_at") or ""
            s_url, since_at_least = _commit_link(repo, s_sha, oldest.get("html_url")), not saw_green
        else:
            sha = status_res.get("sha") or ""
            c_url = _commit_link(repo, sha)  # target_url is any site the status names
            s_sha, s_at, s_url, since_at_least = sha, "", c_url, False
        return {"state": "red", "branch": branch, "failing": failing, "commit": sha, "commit_url": c_url,
                "since_commit": s_sha, "since_at": s_at, "since_url": s_url, "since_at_least": since_at_least,
                "reason": _red_reason(failing, sha, c_url, s_sha, s_at, since_at_least)}
    if green_wfs or green_st:
        latest_g = max(green_wfs, key=_run_key) if green_wfs else None
        sha = (latest_g.get("head_sha") if latest_g else status_res.get("sha")) or ""
        return {"state": "green", "branch": branch, "failing": [], "unsettled": unsettled, "commit": sha, "commit_url": _commit_link(repo, sha, latest_g.get("html_url") if latest_g else None), "reason": ""}
    return _unk("no finished push checks")


def paused_or_held(data: dict, prod_name: str) -> str:
    """'' when the product is in play; else why it is out — paused (itself or
    through the global *) or on hold. The recheck and the merge batch read
    the same fields the same way."""
    paused = data.get("paused") or {}
    if paused.get(prod_name) or paused.get("*"):
        return f"product {prod_name} is paused"
    hold = (data.get("holds") or {}).get(prod_name)
    if hold:
        return f"product {prod_name} is on hold ({hold.get('issue', 'held')})"
    return ""


def is_bot_login(login: str | None) -> bool:
    if not login:
        return False
    login_lower = login.lower()
    return login_lower.endswith("[bot]") or login_lower == "dependabot"


def open_prs(product: dict) -> list[dict]:
    """Read the open PRs of a product's repository via GraphQL."""
    repo = product.get("repo", "")
    owner, name = _split_repo(repo)
    trusted_creators = config.review_creators(repo)

    prs = []
    cursor = None
    has_next = True

    while has_next:
        args = [
            "api", "graphql",
            "-f", f"query={OPEN_PRS_QUERY}",
            "-f", f"owner={owner}",
            "-f", f"name={name}",
        ]
        if cursor:
            args.extend(["-f", f"cursor={cursor}"])

        try:
            res = sources.gh_json(*args)
        except Exception as e:
            raise FactoryError(f"gh failure reading {repo}: {e}") from e

        if not isinstance(res, dict) or not isinstance(res.get("data"), dict):
            errors = res.get("errors") if isinstance(res, dict) else None
            err_msg = str(errors) if errors else "invalid response"
            raise FactoryError(f"gh failure reading {repo}: {err_msg}")

        repo_data = res["data"].get("repository")
        if not repo_data or "pullRequests" not in repo_data:
            raise FactoryError(f"gh failure reading {repo}: repository not found or inaccessible")

        pr_data = repo_data["pullRequests"]
        nodes = pr_data.get("nodes") or []
        for node in nodes:
            if not isinstance(node, dict) or node.get("isDraft"):
                continue

            # Parse author
            author_obj = node.get("author") or {}
            login = author_obj.get("login", "")
            is_bot = is_bot_login(login)

            # Parse labels
            labels_nodes = (node.get("labels") or {}).get("nodes") or []
            labels = [lbl.get("name") for lbl in labels_nodes if isinstance(lbl, dict) and lbl.get("name")]

            # Parse commit & statuses
            commits_nodes = (node.get("commits") or {}).get("nodes") or []
            last_commit = commits_nodes[0].get("commit") if commits_nodes else {}
            head_ref_oid = node.get("headRefOid") or ""
            commit_oid = last_commit.get("oid") or ""
            head_moved = bool(head_ref_oid and commit_oid and head_ref_oid != commit_oid)
            head_sha = "" if head_moved else (head_ref_oid or commit_oid)

            status_rollup = last_commit.get("statusCheckRollup") or {}
            contexts_nodes = (status_rollup.get("contexts") or {}).get("nodes") or []

            failing_contexts = 0
            has_pending = False
            review_state = None

            for ctx in contexts_nodes:
                typename = ctx.get("__typename")
                if typename == "CheckRun":
                    conc = (ctx.get("conclusion") or "").upper()
                    if conc in BAD_CONCLUSIONS:
                        failing_contexts += 1
                    elif conc not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
                        has_pending = True
                elif typename == "StatusContext":
                    st = (ctx.get("state") or "").upper()
                    c_name = ctx.get("context", "")
                    if c_name == "factory/review":
                        creator_login = ((ctx.get("creator") or {}).get("login") or "").strip()
                        if st == "SUCCESS" and review_trust.base_mismatch_reason(
                            ctx.get("description"), node.get("baseRefName", "")
                        ):
                            review_state = "STALE_BASE"
                        elif trusted_creators is not None and st == "SUCCESS":
                            if review_trust.ci_review_ok(
                                repo, node.get("number"), head_sha, creator_login, ctx.get("targetUrl")
                            ):
                                review_state = "SUCCESS"
                            else:
                                review_state = "UNTRUSTED"
                        else:
                            review_state = st
                    if st in ("FAILURE", "ERROR"):
                        failing_contexts += 1
                    elif st in ("PENDING", "EXPECTED"):
                        has_pending = True

            rollup_state = (status_rollup.get("state") or "").upper()
            if rollup_state in ("FAILURE", "ERROR") and failing_contexts == 0:
                failing_contexts = 1
            elif rollup_state in ("PENDING", "EXPECTED"):
                has_pending = True
            mergeable_state = node.get("mergeable", "UNKNOWN")
            if mergeable_state == "UNKNOWN":
                has_pending = True  # GitHub is still computing it

            prs.append({
                "number": node.get("number"),
                "title": node.get("title", ""),
                "baseRefName": node.get("baseRefName", ""),
                "headRefName": node.get("headRefName", ""),
                "isDraft": node.get("isDraft", False),
                "mergeable": node.get("mergeable", "UNKNOWN"),
                "createdAt": node.get("createdAt", ""),
                "updatedAt": node.get("updatedAt", ""),
                "author": login,
                "is_bot": is_bot,
                "labels": labels,
                "failing_contexts": failing_contexts,
                "has_pending": has_pending,
                "review_state": review_state,
                "head": head_ref_oid,
            })

        page_info = pr_data.get("pageInfo") or {}
        has_next = page_info.get("hasNextPage", False)
        cursor = page_info.get("endCursor")

    return prs


def classify(
    pr: dict,
    product_dict: dict,
    is_dev_red: bool,
    overrides: dict,
    now: datetime,
) -> dict:
    repo = product_dict.get("repo", "")
    key = f"{repo}#{pr['number']}"
    flags = overrides.get(key) if isinstance(overrides.get(key), dict) else {}

    # Handle explicit hold or close overrides
    if "close" in flags:
        return {
            "group": "held",
            "status": "closed",
            "why": "closed by dashboard action",
            "does": "close",
        }
    if "hold" in flags:
        return {
            "group": "held",
            "status": "hold",
            "why": "held by dashboard action",
            "does": "wait",
        }

    # Wanted base: product's own base (main for factory, develop otherwise)
    flow = product_dict.get("flow")
    wanted = wanted_base(product_dict)

    base_ref = pr.get("baseRefName", "")
    # The release manager's own release, revert and hotfix PRs into main are the release
    # stage, not queue items
    if flow != "factory" and base_ref != wanted and RELEASE_HEAD_RE.match(pr.get("headRefName", "")):
        return {"group": "release", "status": "release", "why": "release PR in flight", "does": "release manager ships it"}
    is_bot = pr.get("is_bot", False)
    mergeable = pr.get("mergeable", "UNKNOWN")
    failing_contexts = pr.get("failing_contexts", 0)
    title = pr.get("title", "")
    updated_at_str = pr.get("updatedAt", "")
    review_state = pr.get("review_state")

    now_utc = _now_utc(now)
    updated_at = _parse_utc(updated_at_str) if updated_at_str else now_utc
    idle_days = (now_utc - updated_at).total_seconds() / 86400.0

    # 1. Wrong base: base is not develop (main for Factory)
    if base_ref != wanted:
        return {
            "group": "you",
            "status": "base",
            "why": f"base is {base_ref}, not {wanted}",
            "does": "retarget or close",
        }

    # 2. Bot, red or conflicting: dependabot/bot PR with failing checks or conflicts
    if is_bot and (failing_contexts > 0 or mergeable == "CONFLICTING"):
        why, status = "failing checks or conflicts on bot PR", "red" if failing_contexts > 0 else "conf"
        if is_dev_red:
            why, does = f"{wanted} is red; waiting for {wanted} fix", f"wait for {wanted} fix"
        else:
            bot_ref = pr.get("createdAt") or updated_at_str
            bot_age = (now_utc - _parse_utc(bot_ref)).total_seconds() / 86400.0 if bot_ref else 0.0
            if bot_age > 30:
                why, does, status = f"bot PR {int(bot_age)}d old (Dependabot stops rebasing after 30d)", "stale: needs a new PR", "stale"
            else:
                does = "wait for Dependabot rebase" if mergeable == "CONFLICTING" else "failing CI: needs fix or close"
        return {
            "group": "fix",
            "status": status,
            "why": why,
            "does": does,
        }

    # 3. Bot, major bump: `from vX` to `vY`, X differs from Y
    if is_bot:
        m = MAJOR_BUMP_RE.search(title)
        if m and m.group(1) != m.group(2):
            return {
                "group": "you",
                "status": "major",
                "why": f"major bump from v{m.group(1)} to v{m.group(2)}",
                "does": "list for the owner",
            }
        if m and m.group(1) == m.group(2) and m.group(1) != "0":
            # 4. Bot, ready: green patch or minor bump on a 1.x+ major (0.x steps take the review loop)
            # CI green (failing_contexts == 0), no conflicts
            if pr.get("has_pending"):
                return {"group": "bots", "status": "pending", "why": "CI still running", "does": "waits for CI"}
            if failing_contexts == 0 and mergeable != "CONFLICTING":
                return {
                    "group": "bots",
                    "status": "ready",
                    "why": "green dependency bump",
                    "does": "Wednesday batch",
                }

    # 5. Stale: conflicts or red CI, and idle over 60 days
    if (mergeable == "CONFLICTING" or failing_contexts > 0) and idle_days > 60:
        return {
            "group": "you",
            "status": "stale",
            "why": f"broken and idle {int(idle_days)} days",
            "does": "revive or close",
        }

    # 6. Conflicts: mergeable is CONFLICTING
    if mergeable == "CONFLICTING":
        return {
            "group": "fix",
            "status": "conf",
            "why": "merge conflicts",
            "does": "rebase agent",
        }

    # 7. Red CI: failing checks
    if failing_contexts > 0:
        if is_dev_red:
            why = f"failing checks ({wanted} is red)"
            does = f"wait for {wanted} fix"
        else:
            why = f"{failing_contexts} failing check(s)"
            does = "fix agent"
        return {
            "group": "fix",
            "status": "red",
            "why": why,
            "does": does,
        }

    # 8. Stale docs: title starts with docs, idle over 60 days
    if DOCS_RE.match(title) and idle_days > 60:
        return {
            "group": "you",
            "status": "stale",
            "why": f"docs PR idle {int(idle_days)} days",
            "does": "merge as is or close",
        }

    # CI still running: not green yet, nothing to do but wait
    if pr.get("has_pending"):
        return {"group": "review", "status": "review", "why": "CI still running", "does": "waits for CI"}

    # 9. Needs review: no factory/review success on the head commit
    if review_state != "SUCCESS":
        return {
            "group": "review",
            "status": "review",
            "why": "needs factory/review success",
            "does": "review loop agent",
        }

    # 9b. Linked to acceptance cases: the clean status needs a spec review of this head that judged them
    if why := cases.spec_review_missing(repo, pr["number"], pr.get("head") or ""):  # no head: fails closed
        return {"group": "review", "status": "review", "why": why, "does": "review loop agent (spec lens)"}

    # 10. Feature, ready: title starts with feat, CI green, review clean
    if FEAT_RE.match(title):
        if "ok" in flags:
            return {
                "group": "ready",
                "status": "ready",
                "why": "feature approved by the owner",
                "does": "merges on train day",
            }
        return {
            "group": "ready",
            "status": "feat",
            "why": "feature needs owner's OK",
            "does": "merges on train day once OK",
        }

    # 11. Ready: CI green, review clean, no conflicts
    return {
        "group": "ready",
        "status": "ready",
        "why": "CI green and review clean",
        "does": "merges on train day",
    }


def assign_agents(classified_prs: list[dict], overrides: dict | None = None, repo: str = "", today: str = "",
                  slots: int = 3) -> None:
    for p in classified_prs:
        p.pop("agent_today", None)
        p.pop("agent_queued", None)
    # Newest updated first (sent-now first); the top 3 get agent_today, the rest are queued
    agent_prs = [
        p for p in classified_prs
        if p.get("classification", {}).get("does") in ("rebase agent", "fix agent", "review loop agent")
    ]
    overrides = overrides or {}
    def sent(p):
        at = (overrides.get(f"{repo}#{p['number']}") or {}).get("agent")
        return bool(at and today) and _parse_utc(at).astimezone(TUNIS).date().isoformat() == today
    agent_prs.sort(key=lambda p: p.get("updatedAt", ""), reverse=True)
    agent_prs.sort(key=lambda p: not sent(p))  # stable: sent-now first, then newest

    for idx, p in enumerate(agent_prs):
        p["agent_today"] = idx < slots
        if idx >= slots:
            p["agent_queued"] = True


def train(
    classified_prs: list[dict],
    overrides: dict,
    today_tunis_date,
    is_dev_red: bool,
    repo: str = "",
    base_ci: dict | None = None,
) -> dict:
    ci_state = (base_ci or {}).get("state")
    if is_dev_red or ci_state in ("red", "unknown"):
        is_red = is_dev_red or ci_state == "red"
        return {"blocked": True, "ci_state": "red" if is_red else "unknown",
                "reason": (base_ci or {}).get("reason") or ("develop CI is red" if is_red else "develop CI not read"),
                "develop_agent": is_red, "days": [[], [], [], []], "left": 0,
                **({"detail": base_ci["detail"]} if (base_ci or {}).get("detail") else {})}

    # Filter out held PRs
    active_prs = [p for p in classified_prs if p.get("classification", {}).get("group") != "held"]

    # Map overrides for front
    def is_front(p):
        key = f"{repo}#{p['number']}"
        return "front" in (overrides.get(key) or {})

    # Sort active PRs into fixes, features, bot bumps and review PRs
    ready_fixes = []
    features = []
    bot_ready = []
    review_prs = []

    for p in active_prs:
        c = p.get("classification", {})
        group = c.get("group")
        status = c.get("status")
        title = p.get("title", "")

        if group == "bots" and status == "ready":
            bot_ready.append(p)
        elif group == "ready":
            if status == "feat" or FEAT_RE.match(title):
                features.append(p)
            else:
                ready_fixes.append(p)
        elif group == "review":
            review_prs.append(p)

    # Front-moved first, then oldest first
    def pr_sort_key(p):
        front_rank = 0 if is_front(p) else 1
        return (front_rank, p.get("createdAt", ""))

    ready_fixes.sort(key=pr_sort_key)
    features.sort(key=pr_sort_key)
    bot_ready.sort(key=pr_sort_key)
    review_prs.sort(key=pr_sort_key)

    days: list[list[dict]] = [[], [], [], []]  # Mon (0), Tue (1), Wed (2), Thu (3)
    wd = today_tunis_date.weekday() if today_tunis_date else 0
    first = wd if wd < 4 else 0  # Fri, Sat, Sun: next week's train
    open_days = range(first, 4)

    # 1. Ready fixes in batches of 3 oldest first:
    fix_idx = 0
    for day_idx in open_days:
        while fix_idx < len(ready_fixes) and len(days[day_idx]) < 3:
            p_dict = ready_fixes[fix_idx]
            days[day_idx].append({
                "number": p_dict["number"],
                "title": p_dict["title"],
                "kind": "fix",
            })
            fix_idx += 1

    # 2. Each feature alone on its own empty day
    feat_idx = 0
    for day_idx in open_days:
        if len(days[day_idx]) == 0 and feat_idx < len(features):
            p = features[feat_idx]
            entry = {
                "number": p["number"],
                "title": p["title"],
                "kind": "feature",
            }
            if p.get("classification", {}).get("status") == "feat":
                entry["needs_ok"] = True
            days[day_idx].append(entry)
            feat_idx += 1

    # 3. Up to 5 bot-ready PRs as one Wednesday batch
    wednesday_batch = bot_ready[:5]
    if wednesday_batch:
        if 2 in open_days:
            for b in wednesday_batch:
                days[2].append({
                    "number": b["number"],
                    "title": b["title"],
                    "kind": "bot",
                })

    # 4. Review PRs fill later days that have room (<3) and no feature, marked "cond": true
    rev_idx = 0
    for day_idx in (open_days[1:] if wd < 4 else open_days):
        has_feature = any(item.get("kind") == "feature" for item in days[day_idx])
        if not has_feature:
            while len(days[day_idx]) < 3 and rev_idx < len(review_prs):
                p = review_prs[rev_idx]
                days[day_idx].append({
                    "number": p["number"],
                    "title": p["title"],
                    "kind": "review",
                    "cond": True,
                })
                rev_idx += 1

    # left = train-eligible PRs that did not fit this week
    placed = {item["number"] for d in days for item in d}
    left = sum(1 for p in ready_fixes + features + bot_ready + review_prs if p["number"] not in placed)

    return {
        "days": days,
        "left": left,
    }


def reclassify(product: str, now: datetime | None = None, _data: dict | None = None) -> dict:
    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).date()

    def _apply(data: dict) -> dict:
        products_cfg = data.get("products", {})
        if product not in products_cfg:
            raise FactoryError(f"unknown product {product!r}")
        prod_cfg = products_cfg[product]
        repo = prod_cfg.get("repo", "")

        snap = data.get("queue")
        if not snap or not isinstance(snap.get("products"), dict):
            return {}
        prod_snap = snap["products"].get(product)
        if not prod_snap or prod_snap.get("error"):
            return prod_snap or {}

        stored_prs, overrides = prod_snap.get("prs", []), data.get("queue_actions", {})
        bci, br = prod_snap.get("base_ci"), wanted_base(prod_cfg)
        base_ci_val = bci if isinstance(bci, dict) and bci.get("state") in ("green", "red", "unknown") else {
            "state": "unknown", "branch": br, "failing": [], "detail": "no snapshot CI", "reason": f"{br} CI not read (no snapshot CI)"}
        is_dev_red = base_ci_val.get("state") == "red"

        classified = []
        for p in stored_prs:
            c = classify(p, prod_cfg, is_dev_red, overrides, now_utc)
            p_copy = dict(p)
            p_copy["classification"] = c
            p_copy["repo"] = repo
            p_copy["base"] = p.get("baseRefName", p.get("base", ""))
            p_copy["head"] = p.get("headRefName", p.get("head", ""))
            classified.append(p_copy)

        assign_agents(classified, overrides, repo, today_tunis.isoformat(), slots=2 if is_dev_red else 3)
        # the train belongs to the week the snapshot was read in (the view labels it from `at`)
        snap_at = prod_snap.get("at") or snap.get("at")
        plan_day = _parse_utc(snap_at).astimezone(TUNIS).date() if snap_at else today_tunis
        train_res = train(classified, overrides, plan_day, is_dev_red, repo=repo, base_ci=base_ci_val)

        prod_snap["base_ci"] = base_ci_val
        prod_snap["prs"] = classified
        prod_snap["train"] = train_res
        return prod_snap

    if _data is not None:
        return _apply(_data)

    with store.lock():
        data = release.release()
        res = _apply(data)
        release.save_release(data)
        return res


def _parse_repo_pr(repo_pr: str) -> tuple[str, int]:
    m = REPO_PR_RE.match(repo_pr.strip())
    if not m:
        raise FactoryError(f"invalid repo#n format: {repo_pr!r} (expected owner/repo#number)")
    return m.group(1), int(m.group(2))


def record_queue_action(repo_pr: str, action: str, now: datetime | None = None) -> dict:
    repo, num = _parse_repo_pr(repo_pr)

    if action not in ALLOWED_ACTIONS:
        raise FactoryError(f"unknown action {action!r} (choose from {', '.join(sorted(ALLOWED_ACTIONS))})")

    now_utc = _now_utc(now)
    iso_now = release._format_time(now_utc)

    with store.lock():
        data = release.release()
        # Validate that repo belongs to a configured product (case-insensitively)
        products = data.get("products", {})
        prod_entry = next(((name, p) for name, p in products.items() if p.get("repo", "").lower() == repo.lower()), None)
        if not prod_entry:
            raise FactoryError(f"repo {repo!r} does not belong to any configured product")
        prod_name, prod_cfg = prod_entry
        canonical_repo = prod_cfg.get("repo", repo)

        actions = data.setdefault("queue_actions", {})
        key = f"{canonical_repo}#{num}"

        flags = actions.get(key) if isinstance(actions.get(key), dict) else {}
        if action == "unhold":
            removed = any([flags.pop("hold", None) is not None, flags.pop("close", None) is not None])
        else:
            flags[action] = iso_now
            if "applied" in flags and isinstance(flags["applied"], dict):
                flags["applied"].pop(action, None)
                if not flags["applied"]:
                    flags.pop("applied", None)
            removed = False
        if flags:
            actions[key] = flags
        else:
            actions.pop(key, None)

        if data.get("queue", {}).get("products", {}).get(prod_name):
            reclassify(prod_name, now=now_utc, _data=data)

        release.save_release(data)
        return {"repo_pr": key, "action": action, "flags": flags, "removed": removed}


RELEASE_END = ("shipped", "rolled-back")


def live_pipe(data: dict, name: str, pipe: dict, today_tunis, read_at: str | None = None) -> dict:
    """The pipe row's release facts, read from the release state now: the queue snapshot is
    taken at plan time (read_at), so a release that ends later that day must not still show
    as unreleased, nor its release PR as open."""
    events = [j for j in data.get("journal", []) if j.get("product") == name]
    # rel: the snapshot's release PRs, unless the product's last release event ended a release after the read
    last = next((j for j in reversed(events) if j.get("event") in RELEASE_END + ("started",)), None)
    end_at = _try_parse_utc(last.get("at") or "") if last and last.get("event") in RELEASE_END else None
    snap_at = _try_parse_utc(read_at or "")
    ended = bool(end_at and snap_at and end_at > snap_at)
    shipped = set(data.get("shipped_prs", {}).get(name, []))
    # prod: the last shipped journal entry ({at, sha})
    prod_entry = next(({"at": j.get("at"), "sha": j.get("sha")} for j in reversed(events)
                       if j.get("event") == "shipped"), None)
    # health: None = no check ran today, [] = the gate ran and passed, names = the gate held the release
    verdict = (data.get("verdicts", {}).get(today_tunis.isoformat(), {}) or {}).get(name) or {}
    health = list(verdict["gate"]) if verdict.get("gate") else [] if verdict.get("gate_checked") else None
    return {**pipe, "dev": [p for p in pipe.get("dev") or [] if isinstance(p, dict) and p.get("number") not in shipped],
            "rel": [] if ended else pipe.get("rel") or [], "prod": prod_entry, "health": health}


def queue(
    product: str | None = None,
    now: datetime | None = None,
    dev_by_product: dict | None = None,
) -> tuple[dict, str]:
    now_utc = _now_utc(now)
    iso_now = release._format_time(now_utc)
    today_tunis = now_utc.astimezone(TUNIS).date()

    data = release.release()
    products_cfg = data.get("products", {})

    if product is not None:
        if product not in products_cfg:
            raise FactoryError(f"unknown product {product!r}")
        target_products = [product]
    else:
        target_products = list(products_cfg)

    overrides = data.get("queue_actions", {})

    products_out = {}
    lines = []

    for name in target_products:
        prod_cfg = products_cfg[name]
        repo = prod_cfg.get("repo", "")
        error_msg = None
        prs_list = []
        train_res = {}
        bci = None

        try:
            raw_prs = open_prs(prod_cfg)
            bci = base_ci(repo, wanted_base(prod_cfg))
            is_dev_red = bci.get("state") == "red"

            classified = []
            for p in raw_prs:
                c = classify(p, prod_cfg, is_dev_red, overrides, now_utc)
                p_copy = dict(p)
                p_copy["classification"] = c
                p_copy["repo"] = repo
                p_copy["base"] = p.get("baseRefName", "")
                p_copy["head"] = p.get("headRefName", "")
                classified.append(p_copy)

            # a red develop gets one fix agent of its own, out of the day's 3
            assign_agents(classified, overrides, repo, today_tunis.isoformat(), slots=2 if is_dev_red else 3)
            train_res = train(classified, overrides, today_tunis, is_dev_red, repo=repo, base_ci=bci)
            prs_list = classified
        except Exception as e:
            error_msg = str(e)

        # Pipeline data
        open_count = sum(1 for p in prs_list if not p.get("is_bot") and p.get("classification", {}).get("group") != "release")
        dev_prs = []
        pipe_err = None

        if error_msg is not None:
            # Skip the pipe dev lookup entirely when open_prs failed for that product
            dev_prs = []
        elif dev_by_product is not None and name in dev_by_product:
            dev_prs = [
                {
                    "number": p["number"],
                    "title": p.get("title", ""),
                    "mergedAt": p.get("mergedAt", ""),
                }
                for p in dev_by_product[name]
            ]
        else:
            try:
                unreleased, _, _ = release.unreleased_prs(prod_cfg)
                dev_prs = [
                    {
                        "number": p["number"],
                        "title": p.get("title", ""),
                        "mergedAt": p.get("mergedAt", ""),
                    }
                    for p in unreleased
                ]
            except Exception as e:
                pipe_err = str(e)

        rel_prs = [
            {"number": p["number"], "title": p.get("title", "")}
            for p in prs_list
            if p.get("classification", {}).get("group") == "release"
        ]

        pipe = {
            "open": open_count,
            "dev": dev_prs,
            "rel": rel_prs,
        }
        pipe = live_pipe(data, name, pipe, today_tunis)
        if pipe_err:
            pipe["error"] = pipe_err

        products_out[name] = {
            "at": iso_now,
            "prs": prs_list,
            "train": train_res,
            "pipe": pipe,
            "error": error_msg,
        }
        if bci is not None:
            products_out[name]["base_ci"] = bci

        # Format text output per product
        lines.append(f"product: {name} ({repo})")
        if error_msg:
            lines.append(f"  error: {error_msg}")
        else:
            # Train summary
            days_labels = ["Mon", "Tue", "Wed", "Thu"]
            if train_res.get("blocked"):
                tag = "UNKNOWN" if train_res.get("ci_state") == "unknown" else "BLOCKED"
                lines.append(f"  train: {tag} ({train_res.get('reason')})")
            else:
                train_days = train_res.get("days", [[], [], [], []])
                for idx, day_prs in enumerate(train_days):
                    d_name = days_labels[idx]
                    if day_prs:
                        items_str = ", ".join(f"#{item['number']}" + ("(cond)" if item.get("cond") else "") + ("(needs-ok)" if item.get("needs_ok") else "") for item in day_prs)
                        lines.append(f"  {d_name}: {items_str}")
                    else:
                        lines.append(f"  {d_name}: (empty)")
                lines.append(f"  left: {train_res.get('left', 0)}")

            # Groups summary count
            counts: dict[str, int] = {}
            for p in prs_list:
                g = p.get("classification", {}).get("group", "unknown")
                counts[g] = counts.get(g, 0) + 1
            groups_order = ["ready", "you", "review", "fix", "bots", "held", "release"]
            counts_str = ", ".join(f"{g}: {counts.get(g, 0)}" for g in groups_order if counts.get(g, 0) > 0)
            lines.append(f"  counts: {counts_str or 'none'}")

    snapshot = {
        "at": iso_now,
        "products": products_out,
    }

    # Save to release.json["queue"]
    with store.lock():
        cur_data = release.release()
        if product is not None and isinstance(cur_data.get("queue"), dict):
            prev = dict(cur_data["queue"].get("products") or {})
            prev.update(products_out)
            snapshot = {"at": iso_now, "products": prev}
        cur_data["queue"] = snapshot
        # dashboard actions recorded while this run read GitHub are re-applied, not overwritten
        for pname in products_out:
            if pname in (cur_data.get("products") or {}):
                reclassify(pname, now=now_utc, _data=cur_data)
        release.save_release(cur_data)

    return snapshot, "\n".join(lines)


RECHECK_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      title
      state
      baseRefName
      headRefOid
      isDraft
      mergeable
      author {
        login
      }
      labels(first: 50) {
        nodes {
          name
        }
      }
      commits(last: 1) {
        nodes {
          commit {
            oid
            author {
              user {
                login
              }
            }
            committer {
              email
              user {
                login
              }
            }
            signature {
              isValid
            }
            statusCheckRollup {
              state
              contexts(first: 100) {
                nodes {
                  __typename
                  ... on CheckRun {
                    name
                    conclusion
                  }
                  ... on StatusContext {
                    context
                    state
                    description
                    targetUrl
                    creator {
                      login
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}"""


def today(product: str, now: datetime | None = None) -> dict:
    data = release.release()
    products_cfg = data.get("products", {})
    if product not in products_cfg:
        raise FactoryError(f"unknown product {product!r}")

    prod_cfg = products_cfg[product]
    repo = prod_cfg.get("repo", "")
    flow = prod_cfg.get("flow", "")
    mode = prod_cfg.get("mode", "shadow")

    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).date()
    wd = today_tunis.weekday()  # 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri, 5=Sat, 6=Sun

    queue_data = data.get("queue") or {}
    prod_snap = (queue_data.get("products") or {}).get(product) or {}
    snapshot_at = prod_snap.get("at") or queue_data.get("at")

    snap_dt = _try_parse_utc(snapshot_at) if snapshot_at else None
    snap_tunis_date = snap_dt.astimezone(TUNIS).date() if snap_dt else None
    has_error = bool(prod_snap.get("error"))
    is_fresh = bool(snap_tunis_date and snap_tunis_date == today_tunis and not has_error)

    train_data = prod_snap.get("train") or {}
    prs = prod_snap.get("prs") or []
    blocked = bool(train_data.get("blocked", False))

    # Merge items for today's train cell (Tunis date; none on Fri-Sun)
    # Factory (flow "factory") never gets merge items (its own flow merges into main).
    # No merge and no agents unless fresh (Tunis date is today and no error)
    merge = []
    if is_fresh and flow != "factory" and wd < 4 and not blocked:
        days = train_data.get("days") or [[], [], [], []]
        if wd < len(days):
            for item in days[wd]:
                num = item.get("number")
                merge.append({
                    "repo_pr": f"{repo}#{num}",
                    "number": num,
                    "title": item.get("title", ""),
                    "kind": item.get("kind", ""),
                })

    # Agents: count today's queue-agent-sent events from queue_log
    # and dashboard agent relays today
    # at most 3 per product per day including develop-fix
    agents = []
    if is_fresh:
        sent_keys_today = set()
        sent_today = 0
        for entry in data.get("queue_log", []):
            if entry.get("product") == product and entry.get("what") in ("agent-sent", "queue-agent-sent"):
                entry_at = entry.get("at")
                if entry_at and _parse_utc(entry_at).astimezone(TUNIS).date() == today_tunis:
                    sent_today += 1
                    if entry.get("repo_pr"):
                        sent_keys_today.add(entry.get("repo_pr"))

        actions_data = data.get("queue_actions") or {}
        for key, flags in actions_data.items():
            if isinstance(flags, dict) and "agent_relayed" in flags:
                m = REPO_PR_RE.match(key)
                if m and m.group(1).lower() == repo.lower():
                    relayed_at = flags.get("agent_relayed")
                    if relayed_at and _try_parse_utc(relayed_at) and _try_parse_utc(relayed_at).astimezone(TUNIS).date() == today_tunis:
                        if key not in sent_keys_today:
                            sent_today += 1
                            sent_keys_today.add(key)

        remaining_slots = max(0, 3 - sent_today)
        has_dev_fix = bool(train_data.get("develop_agent"))
        dev_fix_already_sent = f"{product}:develop-fix" in sent_keys_today
        needs_dev_fix = has_dev_fix and not dev_fix_already_sent
        dev_fix_slot = 1 if (needs_dev_fix and remaining_slots > 0) else 0
        pr_slots = max(0, remaining_slots - dev_fix_slot)

        pr_agents = []
        for p in prs:
            if p.get("agent_today"):
                key = f"{repo}#{p['number']}"
                if key in sent_keys_today:
                    continue
                if len(pr_agents) >= pr_slots:
                    break
                c = p.get("classification") or {}
                does = c.get("does", "")
                if "rebase" in does:
                    job = "rebase"
                elif "fix" in does:
                    job = "fix"
                elif "review" in does:
                    job = "review"
                else:
                    job = does
                pr_agents.append({
                    "repo_pr": key,
                    "number": p["number"],
                    "title": p.get("title", ""),
                    "job": job,
                })
        agents.extend(pr_agents)
        if dev_fix_slot:
            bci = prod_snap.get("base_ci") if isinstance(prod_snap.get("base_ci"), dict) else {}
            dag: dict = {"job": "develop-fix"}
            if bci.get("state") == "red":
                failing = [nm for f in (bci.get("failing") or ()) if (nm := _clean_gh_text(f))]
                for k in ("branch", "commit", "commit_url", "since_commit", "since_at", "since_url"):
                    if v := bci.get(k):
                        dag[k] = _clean_gh_text(v) if k == "branch" else (_safe_gh_url(v) if k.endswith("_url") else str(v))
                if failing:
                    dag["failing"] = failing
                r_txt = _red_reason(failing, dag.get("commit", ""), dag.get("commit_url", ""), dag.get("since_commit", ""), dag.get("since_at", ""), bool(bci.get("since_at_least"))) if (dag.get("commit") or failing) else _clean_gh_text(bci.get("reason"))
                if r_txt:
                    dag["reason"] = r_txt
            elif train_data.get("reason"):
                dag["reason"] = _clean_gh_text(train_data["reason"])
            agents.append(dag)

    # Pending actions: for queue_actions flags retarget/close not yet applied
    actions_data = data.get("queue_actions") or {}
    pending_actions = []
    for key, flags in actions_data.items():
        if isinstance(flags, dict):
            m = REPO_PR_RE.match(key)
            if m and m.group(1).lower() == repo.lower():
                applied = flags.get("applied") if isinstance(flags.get("applied"), dict) else {}
                for act in ("retarget", "close"):
                    if act in flags and act not in applied:
                        pending_actions.append({"repo_pr": key, "action": act})
    pending_actions.sort(key=lambda x: (x["repo_pr"], x["action"]))

    # Asks: PRs in group "you"
    asks = [p for p in prs if (p.get("classification") or {}).get("group") == "you"]
    asked_keys = set((data.get("queue_asked") or {}).get(product) or [])
    asks_new = []
    for a in asks:
        num = a.get("number")
        c = a.get("classification") or {}
        st = c.get("status")
        k_with_status = f"{repo}#{num}:{st}" if st else None
        k_plain = f"{repo}#{num}"
        is_asked = False
        if k_with_status and k_with_status in asked_keys:
            is_asked = True
        elif not k_with_status and (k_plain in asked_keys or str(num) in asked_keys or num in asked_keys):
            is_asked = True
        if not is_asked:
            asks_new.append(a)

    res = {
        "product": product,
        "merge": merge,
        "agents": agents,
        "pending_actions": pending_actions,
        "asks": asks,
        "asks_new": asks_new,
        "blocked": blocked,
        "mode": mode,
        "snapshot_at": snapshot_at,
    }
    if not is_fresh:
        res["stale"] = True
        res["snapshot_date"] = snap_tunis_date.isoformat() if snap_tunis_date else None
    return res


def recheck(repo_pr: str, now: datetime | None = None) -> tuple[bool, str, str]:
    repo, number = _parse_repo_pr(repo_pr)

    data = release.release()
    products = data.get("products", {})
    prod_name = None
    canonical_repo = None
    for name, p in products.items():
        if p.get("repo", "").lower() == repo.lower():
            prod_name = name
            canonical_repo = p.get("repo")
            break
    if not prod_name or not canonical_repo:
        return False, f"unknown repo {repo!r}", ""

    prod_cfg = products[prod_name]
    mode = prod_cfg.get("mode", "shadow")
    if mode != "live":
        return False, f"product {prod_name} is in shadow mode", ""

    flow = prod_cfg.get("flow", "")
    if flow == "factory":
        return False, "flow is factory", ""

    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).date()
    if today_tunis.weekday() >= 4:
        return False, "no queue merges on Friday-Sunday", ""

    out_reason = paused_or_held(data, prod_name)
    if out_reason:
        return False, out_reason, ""

    if release._has_release_in_flight(data.get("journal", []), today_tunis, verdicts=data.get("verdicts", {}), product=prod_name):
        return False, "release in flight", ""

    today_data = today(prod_name, now=now_utc)
    if not any(m.get("number") == number for m in today_data.get("merge", [])):
        return False, f"PR {canonical_repo}#{number} is not on today's merge list", ""

    owner, name = _split_repo(canonical_repo)
    wanted = wanted_base(prod_cfg)

    res = None
    pr = None
    mergeable = None
    head_sha = ""
    repo_data = {}

    for attempt in range(4):
        if attempt > 0:
            _sleep(5)
        try:
            res = sources.gh_json(
                "api", "graphql",
                "-f", f"query={RECHECK_QUERY}",
                "-f", f"owner={owner}",
                "-f", f"name={name}",
                "-F", f"number={number}",
            )
        except Exception as e:
            raise FactoryError(f"gh failure reading {canonical_repo}#{number}: {e}") from e

        if not isinstance(res, dict) or not isinstance(res.get("data"), dict):
            errors = res.get("errors") if isinstance(res, dict) else None
            err_msg = str(errors) if errors else "invalid response"
            raise FactoryError(f"gh failure reading {canonical_repo}#{number}: {err_msg}")

        repo_data = res["data"].get("repository") if isinstance(res["data"], dict) else {}
        pr = repo_data.get("pullRequest") if isinstance(repo_data, dict) else None
        if not pr:
            return False, f"PR {canonical_repo}#{number} not found", ""

        mergeable = (pr.get("mergeable") or "UNKNOWN").upper()
        if mergeable != "UNKNOWN":
            break

    head_sha = pr.get("headRefOid") or ""
    commits_nodes = (pr.get("commits") or {}).get("nodes") or []
    last_commit = commits_nodes[0].get("commit") if commits_nodes else {}
    if not head_sha and last_commit.get("oid"):
        head_sha = last_commit.get("oid")
    if not head_sha:
        return False, "head commit unknown", ""
    if last_commit.get("oid") and last_commit.get("oid") != head_sha:
        # CI and review were read from a different commit than the head: never vouch for it
        return False, "head moved while reading checks, retry", head_sha

    bci = base_ci(canonical_repo, wanted)
    if bci["state"] != "green":
        if bci["state"] == "red":
            return False, f"{wanted} CI is red: {bci['reason']}", head_sha
        return False, bci.get("reason") or f"{wanted} CI not read", head_sha
    if bci.get("unsettled"):
        return False, f"{wanted} CI has no verdict on its newest commit yet (running or cancelled), retry", head_sha

    # 1. PR open
    state = (pr.get("state") or "").upper()
    if state != "OPEN":
        return False, f"PR is {state.lower()}, not open", head_sha

    # 2. Base is develop
    base_ref = pr.get("baseRefName", "")
    if base_ref != wanted:
        return False, f"base is {base_ref}, not {wanted}", head_sha

    # 3. Not draft
    if pr.get("isDraft"):
        return False, "PR is draft", head_sha

    # 4. Mergeable MERGEABLE
    if mergeable != "MERGEABLE":
        return False, f"mergeable is {mergeable}", head_sha

    # 5. Check author bot
    author_obj = pr.get("author") or {}
    author_login = author_obj.get("login", "")
    is_bot = is_bot_login(author_login)

    # 6. CI rollup state
    status_rollup = last_commit.get("statusCheckRollup") or {}
    rollup_state = (status_rollup.get("state") or "").upper()
    if rollup_state in ("FAILURE", "ERROR"):
        return False, f"checks failing (rollup: {rollup_state})", head_sha
    if rollup_state in ("PENDING", "EXPECTED"):
        return False, f"checks pending (rollup: {rollup_state})", head_sha
    if rollup_state != "SUCCESS":
        return False, f"checks {rollup_state.lower()} (rollup: {rollup_state})", head_sha

    title = pr.get("title", "")
    m = MAJOR_BUMP_RE.search(title)
    if is_bot and m and m.group(1) != m.group(2):
        return False, f"major bump from v{m.group(1)} to v{m.group(2)}", head_sha

    commit_author_obj = last_commit.get("author") or {}
    commit_author_user = commit_author_obj.get("user") or {}
    commit_author_login = commit_author_user.get("login")

    commit_committer_obj = last_commit.get("committer") or {}
    commit_committer_user = commit_committer_obj.get("user") or {}
    commit_committer_login = commit_committer_user.get("login")

    # 0.x versions: a minor step (0.3 -> 0.4) can break, so only 1.x+ same-major bumps count
    is_single_bump = bool(m and m.group(1) == m.group(2) and m.group(1) != "0")
    # GitHub signs Dependabot's commits: committer is "GitHub <noreply@github.com>" with no user.
    # Anyone else's push changes the author, so the author check carries the weight.
    committer_is_github = (not commit_committer_login
                           and (commit_committer_obj.get("email") or "").lower() == "noreply@github.com"
                           and bool((last_commit.get("signature") or {}).get("isValid")))
    commit_bot_ok = bool(commit_author_login and is_bot_login(commit_author_login) and
                         ((commit_committer_login and is_bot_login(commit_committer_login)) or committer_is_github))
    bot_path = bool(is_bot and is_single_bump and commit_bot_ok)

    if not bot_path:
        # factory/review status SUCCESS on the head
        contexts_nodes = (status_rollup.get("contexts") or {}).get("nodes") or []
        review_state = None
        review_creator = None
        review_target_url = None
        review_desc = ""
        for ctx in contexts_nodes:
            if ctx.get("__typename") == "StatusContext" and ctx.get("context") == "factory/review":
                review_state = (ctx.get("state") or "").upper()
                review_creator = ((ctx.get("creator") or {}).get("login") or "").strip() or None
                review_target_url = ctx.get("targetUrl")
                review_desc = ctx.get("description") or ""
                break
        if review_state != "SUCCESS":
            return False, f"factory/review is {review_state or 'missing'}, needs SUCCESS", head_sha
        if why := review_trust.base_mismatch_reason(review_desc, base_ref):
            return False, why, head_sha
        if config.review_creators(canonical_repo) is not None:
            if not review_trust.ci_review_ok(
                canonical_repo, number, head_sha, review_creator, review_target_url
            ):
                return False, review_trust.REFUSAL_REASON, head_sha

    # No no-release label
    labels_nodes = (pr.get("labels") or {}).get("nodes") or []
    labels = [lbl.get("name") for lbl in labels_nodes if isinstance(lbl, dict) and lbl.get("name")]
    if "no-release" in labels:
        return False, "has no-release label", head_sha

    # Not held/closed in queue_actions (lookup by canonical key)
    actions = data.get("queue_actions", {})
    canonical_key = f"{canonical_repo}#{number}"
    flags = actions.get(canonical_key) if isinstance(actions.get(canonical_key), dict) else {}
    if "hold" in flags:
        return False, "held in queue_actions", head_sha
    if "close" in flags:
        return False, "closed in queue_actions", head_sha

    # For a feature (title ^feat) an ok flag
    if not is_bot and FEAT_RE.match(title) and "ok" not in flags:
        return False, "feature needs ok flag", head_sha

    if bot_path:
        return True, "ok (bot: review status to be posted by the release manager)", head_sha

    return True, "ok", head_sha


def queue_done(
    repo_pr: str,
    what: str,
    note: str = "",
    now: datetime | None = None,
    develop_fix: bool = False,
) -> dict:
    valid_whats = ("merged", "retargeted", "closed", "agent-sent")
    if what not in valid_whats:
        raise FactoryError(f"unknown what {what!r} (choose from {', '.join(valid_whats)})")

    data = release.release()
    products = data.get("products", {})

    is_dev_fix = develop_fix or repo_pr.endswith(":develop-fix") or (repo_pr in products and what == "agent-sent")

    if is_dev_fix:
        prod_name = repo_pr[:-12] if repo_pr.endswith(":develop-fix") else repo_pr
        if prod_name not in products:
            raise FactoryError(f"unknown product {prod_name!r}")
        if what != "agent-sent":
            raise FactoryError("only agent-sent is allowed for develop-fix")
        canonical_key = f"{prod_name}:develop-fix"
        prs_list = []
    else:
        repo, number = _parse_repo_pr(repo_pr)

        prod_name = None
        canonical_repo = None
        for name, p_cfg in products.items():
            if p_cfg.get("repo", "").lower() == repo.lower():
                prod_name = name
                canonical_repo = p_cfg.get("repo")
                break
        if not prod_name or not canonical_repo:
            raise FactoryError(f"repo {repo!r} does not belong to any configured product")

        canonical_key = f"{canonical_repo}#{number}"
        prs_list = [number]

        if what == "merged":
            try:
                pr_info = sources.gh_json("api", f"repos/{canonical_repo}/pulls/{number}")
            except Exception as e:
                raise FactoryError(f"gh failure checking {canonical_key}: {e}") from e
            if not (isinstance(pr_info, dict) and (pr_info.get("merged") is True or pr_info.get("merged_at"))):
                raise FactoryError(f"PR {canonical_key} is not merged on GitHub")

    now_utc = _now_utc(now)
    iso_now = release._format_time(now_utc)
    tunis_date = now_utc.astimezone(TUNIS).date().isoformat()

    with store.lock():
        cur_data = release.release()
        queue_log = cur_data.setdefault("queue_log", [])

        # Dedupe on (what, canonical_key, tunis_date)
        for item in queue_log:
            item_date = _parse_utc(item["at"]).astimezone(TUNIS).date().isoformat() if item.get("at") else None
            if (
                item.get("what") == what
                and item.get("repo_pr") == canonical_key
                and item_date == tunis_date
            ):
                return item

        entry = {
            "at": iso_now,
            "product": prod_name,
            "repo_pr": canonical_key,
            "prs": prs_list,
            "what": what,
            "event": f"queue-{what}",
            "note": note or "",
        }
        queue_log.append(entry)
        if len(queue_log) > 1000:
            queue_log = queue_log[-1000:]
        cur_data["queue_log"] = queue_log

        if what in ("retargeted", "closed"):
            flag = "retarget" if what == "retargeted" else "close"
            actions = cur_data.setdefault("queue_actions", {})
            pr_flags = actions.setdefault(canonical_key, {})
            applied = pr_flags.setdefault("applied", {})
            applied[flag] = iso_now
            entry["applied"] = {flag: iso_now}

        release.save_release(cur_data)
        return entry
