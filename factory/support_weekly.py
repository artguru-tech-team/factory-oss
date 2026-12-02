"""Weekly bug analysis: read GitHub intake issues across configured product repos,
compute weekly bug metrics with plain code (no model, stdlib only), and file one
applied inbox item per ISO week.

Plain Python, stdlib only. Issue titles and bodies are untrusted data.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import statistics
import unicodedata

from . import digest, intake, store, support, sweep
from .store import FactoryError

HISTORY_MAX = 30


def iso_week(dt):
    """ISO week string, for example 2026-W47."""
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def already_posted_this_week(cfg, now):
    """True if an inbox item was already posted in this ISO week."""
    target = iso_week(now)
    return any(isinstance(e, dict) and e.get("week") == target and e.get("posted")
               for e in (cfg.get("weekly") or {}).get("history", []))


def _posted_in_inbox(now):
    """True when an open inbox item from this job is dated in this ISO week (the item is the proof)."""
    week = iso_week(now)
    for it in store.inbox().get("items", []):
        at = sweep._parse_ts(it.get("at")) if isinstance(it, dict) else None
        if at and it.get("from") == "support-weekly" and iso_week(at) == week:
            return True
    return False


def _clean_title(title):
    """Untrusted issue text: collapsed to one line, control and format characters (a bidi override
    could reverse the rest of the line) dropped, PII and URLs scrubbed, cut to 60 characters, @ defused."""
    line = "".join(c for c in intake._one_line(title) if unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp"))
    return digest.scrub(store.strip_links(line)).replace("@", "@​")[:60]


def _issue_source(issue):
    """Extract source from source:* label, defaulting to manual."""
    for lbl in issue.get("labels") or []:
        name = lbl.get("name") if isinstance(lbl, dict) else (lbl if isinstance(lbl, str) else "")
        if name and name.startswith("source:"):
            return _clean_title(name[len("source:"):]) or "manual"
    return "manual"


def _calc_median_days(issues):
    """Median days from created_at to closed_at for closed issues."""
    deltas = []
    for it in issues:
        c_at = sweep._parse_ts(it.get("created_at"))
        cl_at = sweep._parse_ts(it.get("closed_at"))
        if c_at and cl_at:
            deltas.append(max(0.0, (cl_at - c_at).total_seconds() / 86400.0))
    return round(statistics.median(deltas), 1) if deltas else None


def _record_history(now, entry):
    """Append one run to weekly.history under the lock, capped at 30."""
    with store.lock():
        fresh = support.support()
        weekly = fresh.setdefault("weekly", {"enabled": False, "history": []})
        hist = weekly.setdefault("history", [])
        hist.append({"at": store.iso(now), **entry})
        del hist[:-HISTORY_MAX]
        support.save_support(fresh)


def _read_issues(repos, now):
    """Intake issues of every repo, each tagged with `_repo`, plus {repo: error} for repos that failed.
    Two reads keep the numbers right however many issues a repo has: every open one (open now, oldest
    open), and the ones updated in the last 14 days (opened or closed in either week)."""
    issues, failed = {}, {}
    since = store.iso(now - timedelta(days=14))
    for r in repos:
        try:
            items = (sweep.list_source_issues(r, state="open", label="intake")
                     + sweep.list_source_issues(r, state="all", label="intake", since=since))
        except Exception as e:
            failed[r] = sweep._err_text(e)
            continue
        for it in items:
            it["_repo"] = r
            issues[(r, it.get("number"))] = it
    return list(issues.values()), failed


def _within(issues, field, start, end, end_inclusive):
    """Issues whose `field` timestamp falls in [start, end] (or [start, end) when not end_inclusive)."""
    out = []
    for it in issues:
        ts = sweep._parse_ts(it.get(field))
        if ts and start <= ts and (ts <= end if end_inclusive else ts < end):
            out.append(it)
    return out


def _week_block(opened, closed):
    """The per-week numbers of the summary."""
    return {
        "opened": len(opened),
        "closed": len(closed),
        "median_days_to_close": _calc_median_days(closed),
        "opened_by_repo": dict(Counter(it["_repo"] for it in opened)),
        "opened_by_source": dict(Counter(_issue_source(it) for it in opened)),
    }


def _by_title(issues):
    """Issues grouped by normalized title (untitled ones dropped)."""
    groups = {}
    for it in issues:
        norm = intake.normalize(it.get("title") or "")
        if norm:
            groups.setdefault(norm, []).append(it)
    return groups


def _top_recurring(opened_this, opened_last):
    """Up to 5 titles opened more than once this week or also opened last week."""
    groups_last = _by_title(opened_last)
    found = []
    for norm, grp in _by_title(opened_this).items():
        cnt_this, cnt_last = len(grp), len(groups_last.get(norm, []))
        if cnt_this > 1 or cnt_last > 0:
            trend = ("new" if cnt_last == 0 else "up" if cnt_this > cnt_last
                     else "down" if cnt_this < cnt_last else "same")
            found.append({"title": _clean_title(grp[0].get("title") or ""), "count": cnt_this,
                          "this_week": cnt_this, "last_week": cnt_last, "trend": trend})
    found.sort(key=lambda x: (-x["count"], -x["last_week"], x["title"]))
    return found[:5]


def _inbox_context(this, last, open_now, oldest_open, top_recurring, failed_repos=()):
    line1 = (f"Opened: {this['opened']} ({last['opened']} last week) · "
             f"Closed: {this['closed']} ({last['closed']} last week) · "
             f"Open now: {open_now}")
    med_this, med_last = this["median_days_to_close"], last["median_days_to_close"]
    med_this_str = f"{med_this}d" if med_this is not None else "—"
    med_last_str = f"{med_last}d" if med_last is not None else "—"
    oldest_str = (f" · Oldest open: {_clean_title(oldest_open['repo'])}#{oldest_open['number']} ({oldest_open['days']}d)"
                  if oldest_open else "")
    line2 = f"Median to close: {med_this_str} ({med_last_str} last week){oldest_str}"
    if top_recurring:
        rec_parts = [f"{_clean_title(r['title'])} ({r['count']}, {r['trend']})" for r in top_recurring[:3]]
        line3 = f"Recurring: {', '.join(rec_parts)}"
    else:
        src_parts = [f"{k} {v}" for k, v in sorted(this["opened_by_source"].items(), key=lambda kv: -kv[1])]
        line3 = f"By source: {', '.join(src_parts) if src_parts else 'none'}"
    if failed_repos:  # the numbers cover the other repos only: say so
        line3 += f" · Not read: {', '.join(_clean_title(r) for r in failed_repos)}"
    return f"{line1}\n{line2}\n{line3}"


def run(dry=False, now=None):
    """Compute weekly bug metrics and post one inbox item per ISO week. Returns (summary, text)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    support_cfg = support.support()
    weekly_cfg = support_cfg.get("weekly") or {}
    if not weekly_cfg.get("enabled", False):
        return {"enabled": False}, "support weekly disabled"

    intake_cfg = intake.intake()
    by_name = {}  # one repo may be spelled in two cases in the two configs: read it once
    for r in [*(support_cfg.get("repos") or {}).values(), *(intake_cfg.get("repos") or {}).values()]:
        by_name.setdefault(r.lower(), r)
    repos = list(by_name.values())
    if not repos:
        raise FactoryError("support weekly has no repos (factory support config set repos.<product>)")
    project = digest.digest().get("project")  # the digest's project, where the sweep's items go too
    if not project or project not in {p["id"] for p in store.projects()}:
        raise FactoryError("support weekly files its item in the digest's project: set it "
                           "(factory digest config set project <id>)")

    all_issues, failed_repos = _read_issues(repos, now)
    week_str = iso_week(now)
    if len(failed_repos) == len(repos):
        err = f"all repos failed: {', '.join(f'{k}: {v}' for k, v in failed_repos.items())}"
        return {"all_failed": True, "error": err, "failed_repos": failed_repos, "week": week_str}, f"error: {err}"

    # This week = the 7 days ending at now (end inclusive); last week = the 7 days before it
    start = now - timedelta(days=7)
    last_start = now - timedelta(days=14)
    opened_this = _within(all_issues, "created_at", start, now, True)
    opened_last = _within(all_issues, "created_at", last_start, start, False)
    closed_this = _within(all_issues, "closed_at", start, now, True)
    closed_last = _within(all_issues, "closed_at", last_start, start, False)
    this = _week_block(opened_this, closed_this)
    last = _week_block(opened_last, closed_last)
    top_recurring = _top_recurring(opened_this, opened_last)

    open_issues = [it for it in all_issues if (it.get("state") or "").upper() == "OPEN"]
    open_now = len(open_issues)
    oldest_open = None
    if open_issues:
        earliest = min(open_issues, key=lambda it: sweep._parse_ts(it.get("created_at")) or now)
        c_at = sweep._parse_ts(earliest.get("created_at"))
        age_days = max(0, (now - c_at).days) if c_at else 0
        oldest_open = {"number": earliest.get("number"), "days": age_days, "repo": earliest.get("_repo")}

    # Quiet week: nothing opened and nothing closed in either week
    quiet = not (opened_this or closed_this or opened_last or closed_last)

    item, already_posted, busy = None, False, False
    entry = {"week": week_str, "opened": this["opened"], "closed": this["closed"]}
    if dry:
        already_posted = not quiet and already_posted_this_week(support_cfg, now)
    elif quiet:
        _record_history(now, {**entry, "posted": False})
    else:
        # one run at a time: the check, the post and the history write are one unit (a cron run and a
        # manual run must not both post), and the inbox itself is checked in case a run died after posting
        with store.lock("support-weekly.lock", wait=False) as got:
            busy = not got
            if got:
                already_posted = already_posted_this_week(support.support(), now) or _posted_in_inbox(now)
                if not already_posted:
                    item = store.add_ask_item(
                        project=project,
                        kind="applied",
                        title=f"Read the weekly bug summary: {this['opened']} opened, {this['closed']} closed"[:80],
                        short="Weekly bug summary",
                        context=_inbox_context(this, last, open_now, oldest_open, top_recurring, failed_repos),
                        options=[["seen", "Seen"]],
                        reco="seen",
                        why="",
                        sender="support-weekly",
                        thread=None,
                        at=store.iso(now),
                    )
                _record_history(now, {**entry, "posted": item is not None})

    base = {
        "week": week_str,
        "opened": this["opened"],
        "closed": this["closed"],
        "open_now": open_now,
        "oldest_open": oldest_open,
        "median_days_to_close": this["median_days_to_close"],
        "opened_by_repo": this["opened_by_repo"],
        "opened_by_source": this["opened_by_source"],
        "top_recurring": top_recurring,
        "this_week": this,
        "last_week": last,
    }
    if quiet:
        text = "quiet week: nothing opened and nothing closed"
        if failed_repos:
            text += f"\nfailed repos: {', '.join(failed_repos)}"
        return {**base, "failed_repos": failed_repos, "quiet": True, "posted": False, "dry": dry,
                "result": "quiet week"}, text

    summary = {
        **base,
        "failed_repos": failed_repos,
        "quiet": False,
        "dry": dry,
        "posted": item is not None,
        "item": item.get("id") if item else None,
        "result": f"{this['opened']} opened, {this['closed']} closed",
    }

    lines = [f"{'dry-run: ' if dry else ''}weekly bug summary ({week_str}): "
             f"{this['opened']} opened, {this['closed']} closed, {open_now} open now"]
    if item:
        lines.append(f"posted inbox item {item.get('id')}")
    elif busy:
        lines.append("another weekly run is in progress: nothing posted")
    elif already_posted:
        lines.append("inbox item already posted this week")
    if failed_repos:
        lines.append(f"failed repos: {', '.join(failed_repos.keys())}")
    return summary, "\n".join(lines)
