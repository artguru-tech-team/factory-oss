"""The supervisor: a deterministic program (no LLM) that compares what the factory says with what is true.

`factory supervise` runs a list of checks, each a pure function over already-loaded state and `now`. A check
returns findings {signature, severity, title, evidence, action}. A finding is stored by signature in
supervisor.json, acted on at most twice per signature per 24 h, escalated once after that, then left quiet
until it clears. See docs/COMMANDS.md "Supervisor"."""
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone

from . import assign, autopilot, budget, comms, config, fixlane, jobs, levels, pm, queue, quota, relay, release, sources, store, t3
from .store import FactoryError

REL = "supervisor.json"
LOCK = "supervisor.lock"
SENDER = "super"  # the inbox "from" handle (an agent handle: 2 to 8 letters or digits)
BUDGET = 2  # actions per signature per window
MAX_ESCALATIONS = 3  # inbox items per run; the rest wait for the next run
DEGRADED_FAILS = 3  # consecutive failed actions on one finding that make `status` say degraded
WINDOW = timedelta(hours=24)
LATE_MIN, DEAD_MIN = 35, 60  # late: 5 min of slack over the */30 cron, so a build in the run's minute does not flicker
STALE_UPDATE_DAYS = 3
STUCK_MIN = 10  # silent running turn before flagging stuck (distinct from t3.SILENT = 2 h)
STUCK_TOOL_MIN = 30  # running tool call with no result yet is exempted until 30 min
LOOP_MIN = 5  # identical consecutive tool calls in a row before flagging looping
# Waiting and polling repeat the same call on purpose (t3_thread_wait, `answers --wait`, `sleep 60; gh ...`,
# a background task's {"Action": "status"}).
# ponytail: name and text patterns; a tool that polls under another name still reads as a loop.
_POLL_NAME_RE = re.compile(r"wait|sleep|poll", re.IGNORECASE)
_POLL_INPUT_RE = re.compile(r'--wait\b|(?:^|[\s;&|(])(?:sleep|watch)\s|"action":"status"', re.IGNORECASE)
STUCK_MAX_AGE = timedelta(hours=48)
DEFER_MAX = timedelta(days=3)  # a relaunch deferred longer than this goes to the owner
CLAIM_AGE = timedelta(days=7)
STATUSES = ("open", "resolved", "muted", "false_alarm", "escalated")
DEFAULTS = {"disk_warn": 80, "disk_crit": 90, "mem_warn": 90}


def _parse(s):
    return release._try_parse_utc(s) if isinstance(s, str) else None


def _muted(rec, now):
    return rec["status"] == "muted" and (_parse(rec.get("muted_until")) or now) > now


def finding(signature, severity, title, evidence, action):
    return {"signature": signature, "severity": severity, "title": title, "evidence": evidence, "action": action}


# ---------- checks: pure functions over loaded state ----------

def check_release(ctx):
    """Release plan versus fact, per live product (ctx: release, queue_today, now)."""
    rel, now = ctx["release"], ctx["now"]
    date = now.astimezone(release.TUNIS).date().isoformat()
    out = []
    for product, cfg in sorted((rel.get("products") or {}).items()):
        if cfg.get("mode") != "live" or not cfg.get("thread"):
            continue
        v = (rel.get("verdicts") or {}).get(date, {}).get(product)
        if not v:
            continue  # the plan has not run today: nothing to compare yet
        reason = str((v.get("reasons") or [""])[0])
        if v.get("error") or reason.startswith("could not read"):
            out.append(finding(f"{product}:plan-read-failed:{date}", "crit", f"{product}: today's release plan could not be read",
                               v.get("error") or reason, {"kind": "escalate", "project": cfg.get("project") or None}))
        # no `continue`: a failed plan read is exactly when the queue relay never fires, so still check develop-fix
        q =(ctx.get("queue_today") or {}).get(product) or {}
        wants_fix = any(a.get("job") == "develop-fix" for a in q.get("agents") or [])
        # queue.today already drops develop-fix once queue_log has it for today
        if wants_fix and not v.get("queue_relayed") and not comms.relay_off(rel, product):
            out.append({**finding(f"{product}:develop-fix-not-dispatched:{date}", "warn",
                               f"{product}: the plan has a develop-fix job but the queue message never went out",
                               "queue today lists develop-fix; verdict queue_relayed is unset",
                               {"kind": "dispatch", "product": product, "date": date, "thread": cfg["thread"], "project": cfg.get("project") or None}),
                        "queue": q})  # not stored: perform sends it through release.send_queue_relay
    return out


def computed_health(p, updates, today, now):
    """(health, why) from facts: a phase past due with units left is offTrack, no update in 3 days is atRisk."""
    for ph in p.get("phases") or []:
        if ph.get("due") and ph["due"] < today.isoformat() and ph.get("merged", 0) < ph.get("total", 0):
            return "offTrack", f"phase {ph['name']} was due {ph['due']} with {ph.get('merged', 0)} of {ph['total']} units merged"
    last = max((t for t in (_parse(u.get("at")) for u in updates) if t), default=None) or _parse(p.get("createdAt"))
    if last and now - last > timedelta(days=STALE_UPDATE_DAYS):
        return "atRisk", f"no update since {last.date().isoformat()}"
    return "onTrack", "on schedule with a recent update"


def check_health(ctx):
    """Self-reported health versus facts, per active project (ctx: projects [(project, updates)], now)."""
    now = ctx["now"]
    out = []
    for p, updates in ctx.get("projects") or []:
        if pm.done(p):
            continue
        ups = sorted(updates, key=lambda u: str(u.get("at")))
        if not ups:
            continue  # nothing was self-reported, nothing to differ from
        reported = ups[-1].get("health")
        computed, why = computed_health(p, ups, now.astimezone(release.TUNIS).date(), now)
        if computed == reported:
            continue
        off = computed == "offTrack"
        out.append(finding(f"{p['id']}:health-mismatch", "crit" if off else "warn",
                           f"{p['id']}: reported {reported}, facts say {computed}",
                           f"computed {computed} ({why}); reported {reported} at {ups[-1].get('at')}",
                           {"kind": "agent", "agent": "drift", "project": p["id"]} if off else {"kind": "record", "project": p["id"]}))
    return out


def check_vps(ctx):
    """Disk of / and memory (ctx: disk_pct, mem_pct, thresholds)."""
    th = {**DEFAULTS, **(ctx.get("thresholds") or {})}
    out = []
    d = ctx.get("disk_pct")
    if d is not None and d >= th["disk_warn"]:
        crit = d >= th["disk_crit"]
        out.append(finding("vps:disk", "crit" if crit else "warn", "VPS disk is filling up",
                           f"disk / over {th['disk_crit'] if crit else th['disk_warn']}% used", {"kind": "infra"}))
    m = ctx.get("mem_pct")
    if m is not None and m >= th["mem_warn"]:
        out.append(finding("vps:memory", "warn", "VPS memory is nearly full", f"memory over {th['mem_warn']}% used", {"kind": "infra"}))
    return out


def _job_silence(name, job_runs):
    """(silenced, why, at) for a job name or log filename against jobs.json records."""
    if not isinstance(job_runs, dict):
        return False, None, None
    for key in (name, name[:-4] if isinstance(name, str) and name.endswith(".log") else None):
        rec = job_runs.get(key)
        if jobs.is_silenced(rec):
            return True, jobs.silenced_why(rec), jobs.silenced_at(rec)
    return False, None, None


def check_jobs(ctx):
    """Job heartbeats: a log in the state dir older than its max age in minutes (ctx: jobs, mtimes, now)."""
    now = ctx["now"]
    out = []
    for name, max_min in sorted((ctx.get("jobs") or {}).items()):
        if _job_silence(name, ctx.get("job_runs"))[0]:
            continue
        mt = (ctx.get("mtimes") or {}).get(name)
        if mt is None:
            ev = f"{name} has no log yet"
        elif now - mt > timedelta(minutes=max_min):
            ev = f"{name} not written for over {max_min} minutes"
        else:
            continue
        out.append(finding(f"job:{name}:stale", "warn", f"job {name} looks stalled", ev, {"kind": "rerun", "lane": name}))
    return out


def check_job_runs(ctx):
    """Wrapped-job run records: a job that missed its window (no end for every + grace minutes), or failed
    FAILS_MAX times in a row (ctx: job_runs, now). Records come from `factory job run` (jobs.json)."""
    now = ctx["now"]
    out = []
    for name, rec in sorted((ctx.get("job_runs") or {}).items()):
        if not isinstance(rec, dict) or jobs.is_silenced(rec):
            continue
        win = jobs.window(rec)
        if win is not None:
            ended = _parse(rec.get("ended"))
            if ended is None or now - ended > timedelta(minutes=win):
                out.append(finding(f"jobrun:{name}:missed", "warn", f"job {name} missed its window",
                                   f"{name} has no recorded end within {win} min "
                                   f"(last end {rec.get('ended') or 'never'})", {"kind": "rerun", "lane": name}))
        fails = rec.get("fails", 0)
        if isinstance(fails, int) and fails >= jobs.FAILS_MAX:
            out.append(finding(f"jobrun:{name}:failing", "crit", f"job {name} failed {fails} times in a row",
                               f"last exit {rec.get('exit')} at {rec.get('ended') or 'never'}",
                               {"kind": "escalate"}))  # three verified failures in a row reach the owner; a late window alone does not
    return out


def _asked_for(thread, asked):
    """True when the launch ledger asked for this thread's title before (or within a minute after) it was created."""
    title, created = (thread.get("title") or "").strip(), t3.ts(thread.get("created"))
    if not title or not created:
        return False
    return any(x["title"].strip() == title and (t3.ts(x["at"]) or created) <= created + timedelta(minutes=1)
               for x in asked)


def check_agents(ctx):
    """Dispatcher child threads that died and fix-gate stuck tasks (ctx: now, t3_con?, fixlane_state?)."""
    now = ctx["now"]
    out = []

    # 1. T3 dead agent threads
    dispatcher = config.get("assign.dispatcher")
    if dispatcher and isinstance(dispatcher, str):
        con = ctx.get("t3_con")
        own_con = False
        if con is None:  # an unreadable T3 raises: run() records supervisor:check-failed:agents
            con = t3.connect()
            own_con = True
        if con is not None:
            try:
                roots, every = t3.load_threads(con, include_gone=True)  # archived relaunches count too
                threads = {k: v for k, v in every.items() if not v.get("gone")}
                asked = relay.launches(now)
                claims = pm.death_claims(now)  # titles the PM sent and watches: its liveness asks first, once
                try:
                    pm_st = pm.state()
                except FactoryError:
                    pm_st = None  # perform() reads it again and sends nothing while it cannot
                try:
                    t_products, t_projects = store.products(), store.projects()
                    t_links, t_own = store.thread_links(), store.autopilot_links()
                    t_proj_prod = {p["id"]: p.get("product") for p in t_projects}
                except Exception:
                    t_products, t_projects, t_links, t_own, t_proj_prod = {}, [], {}, {}, {}
                # past 48 h a thread stays watched while its relaunch is deferred or its ask is live, muted or not
                held = {s: r for s, r in state()["findings"].items() if r.get("status") in ("open", "muted")}
                relaunches = {}  # base title -> creation times of its "(relaunch)" threads
                for v in every.values():
                    title = (v.get("title") or "").strip()
                    if title.endswith(" (relaunch)"):
                        relaunches.setdefault(title[:-len(" (relaunch)")], []).append(t3.ts(v.get("created")))
                for tid, t in threads.items():
                    if tid == dispatcher or t.get("gone"):
                        continue
                    # A thread the factory asked the dispatcher to launch: its title is in the launch ledger, asked
                    # before it was created (T3 keeps no parent link for agent launches); a child in T3's own
                    # lineage counts too.
                    if dispatcher not in t3.thread_ancestors(tid, threads) and not _asked_for(t, asked):
                        continue
                    created_dt = t3.ts(t.get("created"))
                    if created_dt and any(c and c > created_dt for c in relaunches.get((t.get("title") or "").strip(), [])):
                        continue  # relaunched already: a "(relaunch)" of this title created after this thread
                    if not created_dt:
                        continue
                    if (now - created_dt) > timedelta(hours=48):
                        rec = held.get(f"agent:{tid}:dead")
                        if not rec or not (rec.get("deferred_since") or levels.ask_live(f"relaunch-agent:{tid}", now)):
                            continue
                    mark = pm.thread_record(pm_st, tid) if pm_st else None
                    if mark and mark.get("via") != SENDER and pm.held_from_auto(mark, now):
                        continue  # somebody stopped or relaunched it (the supervisor's own relaunch stays quiet in _decide)
                    if (t.get("title") or "").strip() in claims:
                        continue  # the PM sent it and is watching it (pm fill liveness): its relaunch ask owns the death
                    runs = con.execute(
                        "select run_id, status, requested_at, completed_at, payload_json "
                        "from orchestration_v2_projection_runs where thread_id = ? "
                        "order by requested_at, rowid", (tid,)
                    ).fetchall()
                    if not runs:
                        runs = con.execute(
                            "select null, status, started_at, completed_at, payload_json "
                            "from orchestration_v2_projection_subagents where child_thread_id = ? "
                            "order by started_at, rowid", (tid,)
                        ).fetchall()
                    if not runs:
                        continue
                    latest_run = runs[-1]
                    latest_status = latest_run[1]
                    c_dt = t3.ts(latest_run[3]) if latest_run[3] else None
                    has_later_success = bool(c_dt) and any(r[1] in ("completed", "done") and r[3] and (t3.ts(r[3]) or c_dt) > c_dt for r in runs)
                    if has_later_success:
                        continue
                    if latest_status not in ("failed", "errored", "rolled_back"):
                        continue  # interrupted: stopped on purpose (owner or parent cancelled it), not dead

                    run_id = latest_run[0]
                    failure = (run_id is not None and t3.last_failure(con, tid, run_id)) or t3.last_failure(con, tid)

                    reason_key, reset_at = t3.failure_reason(failure)
                    if reset_at:
                        continue  # a usage limit with a reset time: T3 resumes the thread itself then
                    reason = reason_key or "unknown"

                    title = t.get("title") or ""
                    sig = f"agent:{tid}:dead"
                    act = {"kind": "relaunch", "thread": tid, "title": title}
                    try:
                        r_proj = t3.thread_project(tid, t, threads, roots, t_products, t_projects, t_links, t_own)
                        r_prod = t3.thread_product(t, threads, roots, t_products) or (t_proj_prod.get(r_proj) if r_proj else None)
                        if r_proj:
                            act["project"] = r_proj
                        if r_prod:
                            act["product"] = r_prod
                    except Exception:
                        pass
                    f = finding(sig, "warn", f'agent thread "{title}" died', f'"{title}": {reason}', act)
                    f["reason"] = reason
                    out.append(f)
            finally:
                if own_con:
                    con.close()

    # 2. Fixlane stuck tasks
    fl_st = ctx.get("fixlane_state")
    if fl_st is None:
        try:
            fl_st = fixlane.load_state()
        except Exception:
            fl_st = {}
    tasks = fl_st.get("tasks", {})
    if isinstance(tasks, dict):
        for task_id, task in sorted(tasks.items()):
            if not isinstance(task, dict):
                continue
            st_state = task.get("state")
            if st_state not in ("stuck", "failed"):
                continue
            reasons = task.get("reasons") or []  # a gate rejection is state "refused": never retried
            collected_at = t3.ts(task.get("collectedAt") or task.get("startedAt"))
            if not collected_at or (now - collected_at) > timedelta(hours=48):
                continue
            if "no result in 6 h" in reasons and now - collected_at < timedelta(hours=24):
                continue  # fixlane still collects a late result for 24 h; a retry now would cut that off

            repo = task.get("github") or task.get("repo") or ""
            num = task.get("number")
            issue = f"{repo}#{num}" if repo and num is not None else task_id
            older_tasks = [
                t for tid, t in tasks.items()
                if tid != task_id and isinstance(t, dict)
                and (t.get("github") or t.get("repo") or "") == repo
                and t.get("number") == num
                and t.get("state") in ("retired", "stuck", "failed")
            ]
            proj = config.get("supervisor.project")
            if older_tasks:
                out.append(finding(
                    f"fixlane:{task_id}:stuck", "warn",
                    f"fixlane: {issue} stuck twice",
                    f'task {task_id} for {issue} stopped as stuck after retry: {", ".join(str(r) for r in reasons)}',
                    {"kind": "escalate", "project": proj, "issue": issue, "task": task_id,
                     "title": f"Fixlane: {issue} stuck twice",
                     "context": f'Issue {issue} is stuck again ({", ".join(str(r) for r in reasons)}).'}
                ))
            else:
                out.append(finding(
                    f"fixlane:{task_id}:stuck", "warn",
                    f"fixlane: task {task_id} stuck",
                    f'task {task_id} for {issue} stopped as stuck: {", ".join(str(r) for r in reasons)}',
                    {"kind": "fixlane-retry", "task": task_id}
                ))

    return out


NO_AGENT_KINDS = ("escalate", "rerun", "infra", "record")  # every other action kind starts or re-sends an agent: pause-all holds it
DEAD_SESSION = ("skipped thread gone", "skipped failed")  # autopilot.decide results: enabled, but nothing moves


def check_coverage(ctx):
    """Open unfinished projects with no enabled autopilot entry (ctx: projects, autopilot, autopilot_removed?)."""
    if "autopilot" in ctx and ctx["autopilot"] is None:  # load_ctx could not read autopilot.json
        return [finding("coverage:autopilot-unreadable", "warn", "autopilot.json could not be read",
                        "check_coverage cannot tell which projects have an agent", {"kind": "record"})]
    ap = ctx.get("autopilot") or {}
    removed = set(ctx.get("autopilot_removed") or ())
    out = []
    for p, _ in ctx.get("projects") or []:
        pid = p["id"]
        if p.get("closedAt") or pm.done(p) or pid in removed:
            continue
        entry = ap.get(pid)
        if entry is None:
            ev = "no autopilot entry"
        elif not entry.get("enabled", True):
            hist = entry.get("history") or []
            last_at = hist[-1].get("at") if hist and isinstance(hist[-1], dict) else None
            ev = f"autopilot off since {last_at}" if last_at else "autopilot off"
        else:
            last = ((entry.get("history") or [{}])[-1] or {}).get("result") or ""
            if not last.startswith(DEAD_SESSION):
                continue
            ev = f"autopilot session cannot be nudged: {last}"
        out.append(finding(f"{pid}:no-autopilot", "warn", f"{pid}: no agent will move it", ev,
                           {"kind": "record", "project": pid}))
    return out


_FENCED_CODE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_DQUOTE_RE = re.compile(r'"[^"\n]*"|“[^”\n]*”')
_SQUOTE_RE = re.compile(r"(?<!\w)'[^'\n]*'(?!\w)|‘[^’\n]*’")
_SENT_SPLIT = re.compile(r"(?:\r?\n|;|(?<=[.!?])\s+)")
_NEG_CLAIM_RE = re.compile(
    r"\b(?:not|never|no|isn't|aren't|wasn't|weren't|hasn't|haven't|didn't|cannot|can't|won't)\s+"
    r"(?:yet\s+|been\s+|be\s+)?(?:merged|shipped|landed|done|completed|finished)\b|"
    r"\bunmerged\b|\bnot\s+yet\s+(?:merged|shipped|landed|done)\b",
    re.I,
)
_PENDING_CLAIM_RE = re.compile(
    r"\b(?:will|would|should|could|can|may|might|must|need(?:s)?\s+to|waiting\s+(?:for|to|on)|"
    r"ready\s+(?:to|for)|before|until|once|when|if|unless|please|to\s+be|needs?\s+merge|"
    r"for\s+merge|for\s+review|in\s+review|still\s+open|is\s+open|are\s+open)\b",
    re.I,
)
_OPENED_PR_RE = re.compile(r"\b(?:opened|created|submitted|filed|draft(?:ed)?)\b", re.I)
_MERGED_VERB_RE = re.compile(r"\b(merged|shipped|landed)\b", re.I)
_PR_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)/pull/(\d+)")
_PR_REPO_RE = re.compile(r"\b([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)#(\d+)\b")
_PR_WORD_RE = re.compile(r"(?<![A-Za-z0-9_/.-])(?:PR|pull\s+request)\s*#?(\d+)\b", re.I)
_CLAIM_GAP = 40


def _strip_quoted_and_code(text):
    """Remove fenced code, inline code, and quoted strings before scanning for done claims."""
    s = _FENCED_CODE_RE.sub(" ", text or "")
    s = _INLINE_CODE_RE.sub(" ", s)
    s = _DQUOTE_RE.sub(" ", s)
    return _SQUOTE_RE.sub(" ", s)


def _extract_pr_refs(seg):
    """Return [(repo_or_none, num, start, end)] for explicit PR references in seg."""
    spans, out = [], []

    def overlaps(a, b):
        return any(not (b <= s or a >= e) for s, e in spans)

    for rx, has_repo in ((_PR_URL_RE, True), (_PR_REPO_RE, True), (_PR_WORD_RE, False)):
        for m in rx.finditer(seg):
            if overlaps(m.start(), m.end()):
                continue
            spans.append((m.start(), m.end()))
            out.append((m.group(1) if has_repo else None, int(m.group(2 if has_repo else 1)), m.start(), m.end()))
    return out


def _parse_done_claims(text):
    """Extract claims with an explicit PR reference next to merged|landed|shipped."""
    claims = []
    for raw_seg in _SENT_SPLIT.split(_strip_quoted_and_code(text)):
        seg = raw_seg.strip()
        if not seg or seg.endswith("?") or _NEG_CLAIM_RE.search(seg) or _PENDING_CLAIM_RE.search(seg):
            continue
        verbs = list(_MERGED_VERB_RE.finditer(seg))
        if not verbs:
            continue
        for repo, num, start, end in _extract_pr_refs(seg):
            ctx_slice = seg[max(0, start - 20):min(len(seg), end + 12)]
            near = [v for v in verbs if (v.start() - end if v.start() >= end else start - v.end()) <= _CLAIM_GAP]
            if not near:
                continue
            if _OPENED_PR_RE.search(ctx_slice) and not any(0 <= v.start() - end <= 15 for v in near):
                continue
            best = min(near, key=lambda v: v.start() - end if v.start() >= end else start - v.end())
            claims.append({"repo": repo, "num": num, "verb": best.group(1).lower()})
    return claims


def _claim_pr_keys(repo, num, project, products):
    """Candidate owner/repo#N keys for a claim: explicit repo, else every repo of the product."""
    if repo:
        try:
            return [sources.pr_key(f"{repo}#{num}", None)]
        except FactoryError:
            return []
    repos = (products.get(project.get("product")) or {}).get("repos") or []
    keys = []
    for r in repos:
        try:
            k = sources.pr_key(num, r)
        except FactoryError:
            continue
        if k not in keys:
            keys.append(k)
    for ref in project.get("prs") or []:
        if isinstance(ref, str) and ref.endswith(f"#{num}"):
            try:
                k = sources.pr_key(ref, None)
                if k not in keys:
                    keys.append(k)
            except FactoryError:
                pass
    return keys


def _ctx_pr_state(val):
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        return {"Merged": "merged", "Closed": "closed", "Open": "open"}.get(val[2], str(val[2]).lower())
    if isinstance(val, dict) and val.get("state"):
        return str(val["state"]).lower()
    return None


def check_done_claims(ctx):
    """Newest `factory update` per project (<= 7 d) with an explicit PR merged/landed/shipped claim must match PR state."""
    now = ctx["now"]
    products = ctx.get("products") if "products" in ctx else store.products()
    merged_prs = ctx.get("merged_prs") if "merged_prs" in ctx else sources._merged_prs()
    prs_ctx = ctx.get("prs") or {}
    pr_cache = {}
    out = []

    for p, updates in ctx.get("projects") or []:
        if not isinstance(p, dict) or pm.done(p) or not updates:
            continue
        ups = [u for u in updates if isinstance(u, dict)]
        if not ups:
            continue
        u = max(ups, key=lambda x: str(x.get("at") or ""))
        at = _parse(u.get("at"))
        if not at or now - at > CLAIM_AGE:
            continue
        pid = p["id"]
        seen_nums = set()
        for cl in _parse_done_claims(u.get("text") or ""):
            num = cl["num"]
            if (cl["repo"], num) in seen_nums:
                continue
            seen_nums.add((cl["repo"], num))
            keys = _claim_pr_keys(cl["repo"], num, p, products)
            if not keys:
                continue
            keys.sort(key=lambda k: k not in merged_prs and k not in prs_ctx)
            states = []
            for k in keys:
                if k in prs_ctx:
                    st = _ctx_pr_state(prs_ctx[k])
                else:
                    repo_k, _, n_str = k.partition("#")
                    st, _ = sources.pr_state(repo_k, int(n_str), cache=pr_cache, merged=merged_prs, persist=False)
                states.append((k, st))
                if st == "merged":
                    break
            if any(st == "merged" for _, st in states):
                continue
            hit = next(((k, st) for k, st in states if st in ("open", "closed")), None)
            if hit is None:
                continue
            k, st = hit
            agent = str(u.get("agent") or "agent")
            at_str = u.get("at") or "unknown"
            out.append(finding(
                f"done-claim:update:{pid}:{num}", "warn",
                f"{pid}: claims PR #{num} {cl['verb']}, PR is {st}",
                f"update by {agent} at {at_str} claims PR #{num} {cl['verb']}, but {k} is {st}",
                {"kind": "record", "project": pid},
            ))
    return out


def _current_turn(items):
    """Items of the newest run, newest first, stopping at the user message that opened it."""
    cur_run = None
    for it in items:
        if it[0]:
            if cur_run is None:
                cur_run = it[0]
            elif it[0] != cur_run:
                return
        if it[2] == "user_message":
            return
        yield it


def _running_tool_call_started(items):
    """Start UTC datetime of an unfinished tool call in the latest turn, else None. Not only the newest item:
    while a command runs, some providers keep a newer assistant message open above it."""
    for _, _, typ, status, upd_dt, payload in _current_turn(items):
        if typ not in t3.TOOL_ITEM_TYPES or status not in ("running", "pending"):
            continue
        if payload.get("completedAt") or payload.get("output") is not None or payload.get("result") is not None:
            continue
        return t3.utc_ts(payload.get("startedAt")) or t3.utc_ts(payload.get("updatedAt")) or upd_dt
    return None


def _tool_call_key(typ, payload):
    """Canonical (tool_name, normalized_input) for a tool turn item, or (None, None) when unknown."""
    if typ not in t3.TOOL_ITEM_TYPES or not isinstance(payload, dict):
        return None, None
    name = payload.get("toolName") or payload.get("name") or payload.get("tool") or typ
    raw = None
    for field in ("input", "arguments", "args", "command", "query"):
        if field in payload and payload[field] is not None:
            raw = payload[field]
            break
    if raw is None and typ == "file_change" and (payload.get("fileName") or payload.get("path")):
        raw = {
            "fileName": payload.get("fileName") or payload.get("path"),
            "operation": payload.get("operation"),
            "diffStr": payload.get("diffStr"),
        }
    if raw is None:
        return None, None
    try:
        norm = raw if isinstance(raw, str) else json.dumps(raw, sort_keys=True, separators=(",", ":"))
    except TypeError:
        norm = repr(raw)
    return str(name), norm


def _looping_tool_call(items):
    """Return (tool_name, count, run_id, input_digest) when the latest LOOP_MIN+ tool calls
    in the current turn are identical."""
    target = None
    count = 0
    loop_run = None
    for run_id, _, typ, _, _, payload in _current_turn(items):
        if typ not in t3.TOOL_ITEM_TYPES:
            continue
        key = _tool_call_key(typ, payload)
        if key[0] is None:
            break
        if target is None:
            target = key
            loop_run = run_id
            count = 1
        elif key == target:
            count += 1
        else:
            break
    if count < LOOP_MIN or _POLL_NAME_RE.search(target[0]) or _POLL_INPUT_RE.search(target[1]):
        return None
    digest = hashlib.sha256(target[1].encode("utf-8", errors="replace")).hexdigest()[:8]
    return target[0], count, loop_run, digest


def check_stuck_sessions(ctx):
    """Running threads silent 10+ min (unless an unfinished tool call started < 30 min ago),
    or repeating the same tool call with identical input 5+ times in a row."""
    now = ctx["now"]
    rows = ctx.get("agent_rows")
    con = ctx.get("t3_con")
    own_con = False
    if rows is None:
        if "agent_rows" in ctx or (con is None and not os.path.exists(t3.db_path())):
            return []
        if con is None:
            con = t3.connect()
            own_con = True
    try:
        if rows is None:
            products = ctx.get("products") if "products" in ctx else store.products()
            projects = store.projects() or [p for p, _ in ctx.get("projects") or [] if isinstance(p, dict)]
            rows = autopilot.agent_rows(products, projects, now, con=con)

        out = []
        ti_cols = t3._cols(con, "orchestration_v2_projection_turn_items") if con is not None else None
        items = rows.items() if isinstance(rows, dict) else ((r.get("thread"), r) for r in rows)
        for tid, r in sorted(items, key=lambda kv: str(kv[0] or "")):
            if not tid or not isinstance(r, dict):
                continue
            if r.get("state") != "running" or r.get("t3Status") not in (None, "running"):
                continue
            if r.get("workers_running"):
                continue
            last_at = _parse(r["updated"] if "updated" in r else r.get("since"))
            if last_at is None:
                continue
            silent = now - last_at
            if silent > STUCK_MAX_AGE:
                continue

            turn_items = t3.recent_turn_items(con, tid, ti_cols=ti_cols) if con is not None else []
            task = (r.get("task") or "").strip() or tid
            proj = r.get("project")
            action = {"kind": "record", "thread": tid, "recommendation": "relaunch on another account",
                      **({"project": proj} if proj else {})}

            if silent >= timedelta(minutes=STUCK_MIN):
                tool_started = _running_tool_call_started(turn_items)
                if not (tool_started is not None and (now - tool_started) < timedelta(minutes=STUCK_TOOL_MIN)):
                    mins = int(silent.total_seconds() // 60)
                    out.append(finding(
                        f"agent:{tid}:stuck", "warn",
                        f"{task} silent {STUCK_MIN}+ min while running",
                        f"thread {tid} silent since {store.iso(last_at)} while running; "
                        "recommendation: relaunch on another account",
                        {**action, "silent_min": mins},
                    ))

            loop = _looping_tool_call(turn_items)
            if loop is not None:
                tool_name, repeat_count, loop_run, digest = loop
                loop_ref = f"turn {loop_run}, input {digest}" if loop_run else f"input {digest}"
                out.append(finding(
                    f"agent:{tid}:looping", "warn",
                    f"{task} repeating {tool_name} ({repeat_count}x)",
                    f"thread {tid} called {tool_name} at least {LOOP_MIN} times in a row with identical input "
                    f"({loop_ref}); recommendation: relaunch on another account",
                    dict(action),
                ))
        return out
    finally:
        if own_con:
            con.close()


def _budget_extra(unattr, warns, kind_label):
    parts = []
    if unattr > 0:
        parts.append(f"{unattr:.2f} USD this month not attributed to {kind_label}")
    if warns:
        parts.append(f"read warnings: {'; '.join(warns)}")
    return ("; " + "; ".join(parts)) if parts else ""


def check_budgets(ctx):
    """Per-product and per-account monthly spend budget check: one finding per target per month from 80%."""
    out = []
    proj_map = ctx.get("budget_projects") or {}
    meta = ctx.get("budget_meta") or {}
    unattr = meta.get("unattributedUsd") or 0.0
    warns = meta.get("warnings") or []
    acct_meta = ctx.get("account_budget_meta") or {}
    acct_unattr = acct_meta.get("unattributedUsd") or 0.0
    acct_warns = acct_meta.get("warnings") or []
    month_default = budget.month_bounds(ctx.get("now"))[0]
    extra = _budget_extra(unattr, warns, "a product")
    for b in ctx.get("budgets") or []:
        limit = b.get("monthlyUsd")
        pct = b.get("pct")
        if limit is None or pct is None or pct < budget.WARN_PCT:
            continue
        prod = b["product"]
        month = b.get("month") or month_default
        sev = "crit" if pct >= budget.CAP_PCT else "warn"
        title = budget.warn_message(prod, pct, limit)
        evidence = f"month-to-date spend ${b.get('mtdUsd', 0.0):.2f} / ${limit:.2f} USD ({month}){extra}"
        out.append(finding(f"budget:{prod}:{month}", sev, title, evidence,
                           {"kind": "escalate", "project": proj_map.get(prod)}))
    acct_extra = _budget_extra(acct_unattr, acct_warns, "an account")
    acct_proj = config.get("supervisor.project") or next((p for p in proj_map.values() if p), None)
    for b in ctx.get("account_budgets") or []:
        limit = b.get("monthlyUsd")
        pct = b.get("pct")
        if limit is None or pct is None or pct < budget.WARN_PCT:
            continue
        acct = b["account"]
        month = b.get("month") or month_default
        sev = "crit" if pct >= budget.CAP_PCT else "warn"
        title = budget.warn_message(acct, pct, limit)
        evidence = f"month-to-date spend ${b.get('mtdUsd', 0.0):.2f} / ${limit:.2f} USD ({month}){acct_extra}"
        out.append(finding(f"budget:account:{acct}:{month}", sev, title, evidence,
                           {"kind": "escalate", "project": acct_proj}))
    all_warns = list(dict.fromkeys([*warns, *acct_warns]))
    if all_warns and not out:
        first_proj = next((p for p in proj_map.values() if p), None) or acct_proj
        ev_parts = list(all_warns)
        if unattr > 0:
            ev_parts.append(f"{unattr:.2f} USD this month not attributed to a product")
        if acct_unattr > 0:
            ev_parts.append(f"{acct_unattr:.2f} USD this month not attributed to an account")
        out.append(finding(f"budget:read-error:{month_default}", "warn",
                           f"budget spend read error ({month_default})", "; ".join(ev_parts),
                           {"kind": "escalate", "project": first_proj}))
    return out


def check_relay(ctx):
    """Undelivered relay items that could not be rerouted (dispatcher target or no live target)."""
    try:
        items = relay.load_outbox()
    except Exception:
        return []
    dispatcher = config.get("assign.dispatcher")
    try:
        box = store.inbox()
    except Exception:
        box = {}
    open_items = {it["id"]: it for it in box.get("items", []) if isinstance(it, dict) and "id" in it}
    known = {**{it["id"]: it for it in box.get("resolved", []) if isinstance(it, dict) and "id" in it}, **open_items}
    out = []
    by_id = {it["id"]: it for it in items if isinstance(it, dict) and "id" in it}
    answers = store.read("answers.json", {})
    for it in items:
        if not isinstance(it, dict) or it.get("state") != "undelivered":
            continue
        if it.get("reroutedAt"):  # handed to the dispatcher: a finding only when that message never left either
            sent = by_id.get(it.get("rerouteId")) or {}
            if sent.get("state") not in ("failed", "stale") or not relay._is_current_answer(it, open_items, answers):
                continue
        tid = it.get("thread")
        is_disp = bool(dispatcher and tid == dispatcher)
        is_answer = it.get("kind") not in relay.MESSAGE_KINDS
        item_id = relay._extract_item_id(it) if is_answer else None
        open_item = open_items.get(item_id) if item_id else None
        if not is_disp and not (open_item and relay._is_current_answer(it, open_items, answers)):
            continue  # the item is closed, or the owner answered it again since
        proj = (open_item or {}).get("project") or config.get("supervisor.project")
        err = it.get("lastError") or "run ended without starting"
        if is_disp:
            title = f"dispatcher failed to open for {it.get('id')}"
            ev = f"dispatcher thread {tid} failed without starting: {err}"
        else:
            ans = answers.get(item_id) or {}
            label = next((o[1] for o in open_item.get("options") or [] if o[0] == ans.get("choice")), ans.get("choice") or "")
            by = (ans.get("by") or {}).get("name")
            whose = f"{by}'s" if by else "Your"
            title = f"{whose} answer reached no agent: {open_item.get('title')}"[:120]
            ev = (f'{by or "You"} answered "{label}"' + (f' and wrote: "{ans["note"]}"' if ans.get("note") else "")
                  + (". It is saved and goes out by itself once an agent is there" if relay._waits_for_agent(it)
                     else ". It is saved, but the delivery failed: answer the item again"
                     + ("" if relay.acts(open_item, ans.get("choice")) else ", with a note,") + " to send it")
                  + f". Now: {err}.")
        # a failed answer to our own item about an earlier failed answer is recorded, not escalated: a new item
        # would offer "fix" again and loop. A first failed answer still reaches the owner once.
        # a reroute carries the answer on; one whose answer was pruned (7 days) is recorded rather than risk a loop
        orig = by_id.get(it["rerouteOf"]) if it.get("rerouteOf") else it
        about = known.get(relay._extract_item_id(orig)) if orig and orig.get("kind") not in relay.MESSAGE_KINDS else None
        kind = "record" if orig is None or str((about or {}).get("signature") or "").startswith("relay:") else "escalate"
        act = {"kind": kind, **({"project": proj} if proj else {})}
        out.append(finding(f"relay:{it.get('id')}:undelivered", "crit", title, ev, act))
    return out


DEVELOP_CI_STALE = timedelta(hours=6)


def _snapshot_red_stale(ps, now):
    """(red, stale) for one product's queue snapshot; the release jobs refresh it Mon-Fri only."""
    if not isinstance(ps, dict) or ps.get("error"):
        return False, False
    bci, tr = ps.get("base_ci") or {}, ps.get("train") or {}
    red = (bci.get("state") or tr.get("ci_state") or ("red" if tr.get("blocked") and tr.get("develop_agent") else None)) == "red"
    snap = _parse(ps.get("at"))
    return red, snap is None or now - snap > DEVELOP_CI_STALE


def _live_base_ci(name, cfg, ps, now):
    """Base CI read live, stamped read_at. A read with no verdict falls back to the last good read stored by run(),
    when that is newer than the snapshot and itself within DEVELOP_CI_STALE; else the snapshot decides."""
    try:
        got = queue.base_ci(cfg.get("repo") or "", queue.wanted_base(cfg))
    except Exception as e:
        got = {"state": "unknown", "reason": str(e) or type(e).__name__}
    if got.get("state") in ("green", "red"):
        return {**got, "read_at": store.iso(now)}
    try:
        last = (store.read(REL, {}).get("base_ci_live") or {}).get(name)
    except Exception:
        last = None
    snap = _parse(ps.get("at"))
    if (isinstance(last, dict) and (at := _parse(last.get("read_at"))) and now - at <= DEVELOP_CI_STALE
            and (snap is None or at > snap)):
        return last  # an old good read expires like the snapshot: a long outage must not hide a new red
    return got


def check_develop_ci(ctx):
    """Escalate when base CI is red >24h or develop-fix logged 'nothing to fix' and stays red.
    A stale red snapshot is judged on ctx["base_ci_live"] (the newest good read, see _live_base_ci). With no verdict
    anywhere newer, the snapshot still decides, so an escalated finding is not resolved and filed again, and a stale
    warn says why."""
    rel, now, out = ctx["release"], ctx["now"], []
    qroot = rel.get("queue") or {}
    for prod, cfg in sorted((rel.get("products") or {}).items()):
        ps = (qroot.get("products") or {}).get(prod)
        red, stale = _snapshot_red_stale(ps, now)
        if not isinstance(cfg, dict) or cfg.get("mode") != "live" or not red:
            continue
        bci, tr = ps.get("base_ci") or {}, ps.get("train") or {}
        branch = queue._clean_gh_text(bci.get("branch") or queue.wanted_base(cfg), 80)
        since_dt, snap_dt = _parse(bci.get("since_at")), _parse(ps.get("at"))
        live = (ctx.get("base_ci_live") or {}).get(prod) or {} if stale else {}
        if live.get("state") == "green":
            continue
        if live.get("state") == "red":
            # a red read from commit statuses alone has no since_at: the snapshot's red age still counts
            bci, snap_dt, since_dt = live, _parse(live.get("read_at")) or now, _parse(live.get("since_at")) or since_dt
        elif stale:
            when = snap_dt.strftime("%Y-%m-%d %H:%M UTC") if snap_dt else "an undated run"
            out.append(finding(f"{prod}:develop-ci-snapshot-stale", "warn", f"{prod}: {branch} CI snapshot is stale",
                               f"The release queue snapshot from {when} said {branch} CI was red and a live read gave no verdict"
                               f" ({queue._clean_gh_text(live.get('reason') or 'not read', 120)}). "
                               f"Refresh it: factory release queue --product {prod}", {"kind": "record"}))
        red_24h = bool(since_dt and (now - since_dt) > timedelta(hours=24))
        nothing = [e for e in (rel.get("queue_log") or []) if isinstance(e, dict) and e.get("product") == prod and e.get("repo_pr") == f"{prod}:develop-fix"
                   and re.search(r"\bnothing\s+to\s+fix\b", str(e.get("note") or ""), re.I) and (eat := _parse(e.get("at")))
                   and (eat >= since_dt if since_dt else (now - eat) <= timedelta(days=7)) and (snap_dt is None or snap_dt >= eat)]
        if red_24h or nothing:
            why = ([f"{branch} CI red >24h"] if red_24h else []) + ([f"develop-fix reported '{queue._clean_gh_text(nothing[-1].get('note'), 80)}'"] if nothing else [])
            reason = queue._clean_gh_text(bci.get("reason") or tr.get("reason") or f"{branch} CI is red", 200)
            out.append(finding(f"{prod}:develop-red", "crit", f"{prod}: {branch} CI stuck red",
                               f"{'; '.join(why)}. {reason}", {"kind": "escalate", "project": cfg.get("project") or None}))
    return out


CHECKS = (("release", check_release), ("develop_ci", check_develop_ci), ("health", check_health), ("vps", check_vps), ("jobs", check_jobs),
          ("jobruns", check_job_runs), ("agents", check_agents), ("coverage", check_coverage),
          ("done_claims", check_done_claims), ("stuck_sessions", check_stuck_sessions),
          ("budgets", check_budgets), ("relay", check_relay))
CHECK_ALIASES = {"stuck": "stuck_sessions"}


def _select_checks(only=None):
    if only is None:
        return CHECKS
    target = CHECK_ALIASES.get(only, only)
    selected = tuple(c for c in CHECKS if c[0] == target)
    if not selected:
        names = ", ".join(sorted({*(name for name, _ in CHECKS), *CHECK_ALIASES}))
        raise FactoryError(f"unknown supervisor check {only!r} (choose from: {names})")
    return selected


# ---------- loading the facts the checks read ----------

def _mem_pct(meminfo="/proc/meminfo"):
    try:
        with open(meminfo) as f:
            kv = {k: int(v.split()[0]) for k, _, v in (ln.partition(":") for ln in f if ":" in ln)}
        return 100 * (1 - kv["MemAvailable"] / kv["MemTotal"])
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        return None


def _num(key, default):
    v = config.get(key)
    return v if type(v) in (int, float) else default


def load_ctx(now):
    rel = release.release()
    queue_today, base_ci_live = {}, {}  # base_ci_live: products whose queue snapshot is red and stale
    for name, cfg in (rel.get("products") or {}).items():
        if cfg.get("mode") == "live":
            try:
                queue_today[name] = queue.today(name, now=now)
            except Exception:
                pass  # a product whose queue cannot be read has no develop-fix claim to compare
            ps = ((rel.get("queue") or {}).get("products") or {}).get(name)
            if all(_snapshot_red_stale(ps, now)):
                base_ci_live[name] = _live_base_ci(name, cfg, ps, now)
    logs = config.get("supervisor.jobs")
    logs = {k: v for k, v in logs.items() if os.path.basename(k) == k and type(v) in (int, float)} if isinstance(logs, dict) else {}
    mtimes = {}
    for name in logs:
        try:
            mtimes[name] = datetime.fromtimestamp(os.stat(store.path(name)).st_mtime, timezone.utc)
        except OSError:
            mtimes[name] = None
    du = shutil.disk_usage("/")
    fl_st = None
    try:
        fl_st = fixlane.load_state()
    except Exception:
        pass
    try:
        ap = store.autopilot()
    except Exception:
        ap = None
    all_projects = store.projects()
    budget_projects = {}
    for p in sorted(all_projects, key=lambda x: (bool(x.get("closedAt")), bool(x.get("parked")))):
        budget_projects.setdefault(p.get("product"), p["id"])
    budget_meta = {}
    acct_budget_meta = {}
    try:
        budgets = budget.status_all(now=now, projects=all_projects, skip_spend_if_unconfigured=True, meta=budget_meta)
    except Exception as e:
        budgets = []
        budget_meta = {"unattributedUsd": 0.0, "warnings": [f"budget check failed: {e or type(e).__name__}"]}
    try:
        account_budgets = budget.status_accounts(now=now, skip_spend_if_unconfigured=True, meta=acct_budget_meta)
    except Exception as e:
        account_budgets = []
        acct_budget_meta = {"unattributedUsd": 0.0, "warnings": [f"account budget check failed: {e or type(e).__name__}"]}
    return {
        "release": rel, "queue_today": queue_today, "base_ci_live": base_ci_live, "now": now, "jobs": logs, "mtimes": mtimes,
        "job_runs": jobs.load(),
        "products": store.products(),
        "merged_prs": sources._merged_prs(),
        "projects": [(p, store.read_lines(f"updates/{p['id']}.jsonl")) for p in all_projects if not pm.done(p) and not p.get("parked")],  # parked: no drift agent, no coverage flag
        "disk_pct": 100 * du.used / du.total, "mem_pct": _mem_pct(),
        "thresholds": {k: _num(f"supervisor.{k}", v) for k, v in DEFAULTS.items()},
        "fixlane_state": fl_st,
        "autopilot": None if ap is None else ap.get("projects", {}),
        "autopilot_removed": (ap or {}).get("removed", []),
        "budgets": budgets,
        "budget_projects": budget_projects,
        "budget_meta": budget_meta,
        "account_budgets": account_budgets,
        "account_budget_meta": acct_budget_meta,
    }


def snapshot(ctx):
    """The facts a run saw, for the dashboard: job ages, wrapped-job run records, reported versus
    computed health, VPS usage."""
    now = ctx["now"]
    job_runs = ctx.get("job_runs")
    logs = []
    for name, max_min in sorted((ctx.get("jobs") or {}).items()):
        mt = (ctx.get("mtimes") or {}).get(name)
        silenced, why, at = _job_silence(name, job_runs)
        logs.append({"name": name, "max_min": max_min, "last": store.iso(mt) if mt else None,
                     "stale": mt is None or now - mt > timedelta(minutes=max_min),
                     "silenced": silenced, "silenced_why": why, "silenced_at": at})
    health = []
    today = now.astimezone(release.TUNIS).date()
    for p, updates in ctx.get("projects") or []:
        ups = sorted(updates, key=lambda u: str(u.get("at")))
        if pm.done(p) or not ups:
            continue
        computed, why = computed_health(p, ups, today, now)
        health.append({"project": p["id"], "reported": ups[-1].get("health"), "computed": computed, "why": why})
    pct = lambda v: None if v is None else round(v, 1)
    runs = jobs.snapshot(now, recs=job_runs) if "job_runs" in ctx else jobs.snapshot(now)
    return {"at": store.iso(now), "jobs": logs, "runs": runs, "health": health,
            "vps": {"disk_pct": pct(ctx.get("disk_pct")), "mem_pct": pct(ctx.get("mem_pct")),
                    "thresholds": {**DEFAULTS, **(ctx.get("thresholds") or {})}}}


# ---------- state ----------

def state():
    data = store.read(REL, {"last_run": None, "findings": {}})
    ok = (isinstance(data, dict) and isinstance(data.get("findings"), dict)
          and all(isinstance(r, dict) and r.get("status") in STATUSES and isinstance(r.get("actions_at"), list)
                  for r in data["findings"].values()))
    if not ok:
        raise FactoryError(f"{store.path(REL)} is not a supervisor state file: fix or restore it")
    return data


def is_live():
    v = config.get("supervisor.live", False)
    return v is True or str(v).lower() in ("true", "1", "yes", "on")


def set_live(live):
    """Set config supervisor.live (True = live, False = dry run) via config.set_value under the store lock."""
    if not isinstance(live, bool):
        raise FactoryError("live must be a boolean")
    return bool(config.set_value("supervisor.live", "true" if live else "false", as_json=True))


def heartbeat(now=None):
    """('alive'|'degraded'|'late'|'dead', minutes since the last run or None). Degraded: running, but an
    action has failed DEGRADED_FAILS runs in a row, so a finding is not reaching anyone."""
    now = release._now_utc(now)
    try:
        st = state()
    except FactoryError:
        return "dead", None  # an unreadable state file is a dead watchdog, not a crash
    last = _parse(st.get("last_run"))
    if not last:
        return "dead", None
    mins = (now - last).total_seconds() / 60
    if mins >= DEAD_MIN:
        return "dead", int(mins)
    if any(r.get("fails", 0) >= DEGRADED_FAILS and r["status"] not in ("resolved", "muted", "false_alarm")
           for r in st["findings"].values()):
        return "degraded", int(mins)
    return ("alive" if mins < LATE_MIN else "late"), int(mins)


# ---------- acting ----------

def _escalate(project, title, context, signature=None):
    """File the owner's inbox item for a finding; the item keeps the finding's signature when given."""
    project = project or config.get("supervisor.project")
    if not project:
        raise FactoryError("no project to file the inbox item under: set config supervisor.project")
    return store.add_ask_item(project, "urgent", store.strip_links(title), "Supervisor", store.strip_links(context),
                              [["fix", "Have an agent fix it"], ["mute", "Mute it (factory supervise mute)"]],
                              "fix", "The supervisor found a gap between the plan and the facts.", SENDER, None,
                              extra={"signature": signature} if signature else None)["id"]


def _escalation(f, budget_hit, last_error=None, agent_at=None):
    """(title, context) of the inbox item an escalate action files. last_error: the failed dispatch that spent
    the budget, so the item does not read as if the message went out. agent_at: an agent was asked for this
    finding pm.SENT_DAYS+ ago and it is still open: the item says so."""
    if agent_at:
        return f["title"], f"{f['evidence']}. An agent was asked on {agent_at[:10]} and the project is still off track."
    if not budget_hit:
        return f["title"], f["evidence"]
    if last_error:
        why = f"the last dispatch failed: {last_error}"
    else:
        why = f"{BUDGET} actions in 24 h did not clear it"
    return f"Supervisor gave up: {f['title']}", f"{f['evidence']}. {why[0].upper() + why[1:]}; no more will be sent."


def _relaunch_text(f, action):
    """The dispatcher message that relaunches a dead agent thread once."""
    title, tid = action.get("title") or "", action.get("thread")
    return (f'The agent thread "{pm._one_line(title)}" ({tid}) died: {pm._one_line(f.get("reason") or "unknown")}. '
            'Relaunch it once with the same brief, on the next account with quota for its model family '
            '(run `factory quota`; Antigravity Gemini first, then the workhorse order). '
            f'Title the new thread "{pm._relaunch_title(title)}".')


def message(f, action, budget_hit=False, now=None, last_error=None):
    """The text an action sends (the Supervisor tab shows it), or None for actions that send nothing."""
    if action["kind"] == "dispatch":  # the same builder send_queue_relay uses
        return release.queue_message(action["product"], f["queue"], now=now)
    if action["kind"] == "relaunch":
        return _relaunch_text(f, action)
    if action["kind"] == "escalate":
        if action.get("title") and action.get("context"):
            return f"{action['title']}\n\n{action['context']}"
        return "\n\n".join(_escalation(f, budget_hit, last_error, action.get("agent_at")))
    return None


def _relaunch_product(action, tid, title):
    """Best-effort product key for a supervisor relaunch action."""
    if action.get("product"):
        return action["product"]
    try:
        projects = store.projects()
    except Exception:
        projects = []
    proj_prod = {p["id"]: p.get("product") for p in projects}
    try:
        proj = action.get("project") or (store.thread_links().get(tid) if tid else None)
    except Exception:
        proj = action.get("project")
    if proj and proj_prod.get(proj):
        return proj_prod[proj]
    try:
        for key, rec in (pm.state().get("sent") or {}).items():
            if isinstance(rec, dict) and rec.get("title") == title:
                k, _, tgt = key.partition(":")
                if k != pm.RELAUNCH_KIND and (prod := pm._target_product(k, tgt)):
                    return prod
    except Exception:
        pass
    if tid:
        try:
            products = store.products()
            with t3.connect() as con:
                roots, threads = t3.load_threads(con, include_gone=True)
            if (t := threads.get(tid)):
                links = store.thread_links()
                own = store.autopilot_links()
                p_id = t3.thread_project(tid, t, threads, roots, products, projects, links, own)
                return t3.thread_product(t, threads, roots, products) or (proj_prod.get(p_id) if p_id else None)
        except Exception:
            pass
    return None


def _record_relaunch_incident(f, action, now=None):
    """Record an incident on relaunch-agent when a relaunched thread dies again."""
    orig = f.get("action") or {}
    tid = action.get("thread") or orig.get("thread")
    title = action.get("relaunch_title") or orig.get("title") or action.get("title") or ""
    reason = f.get("reason") or "unknown"
    project = action.get("project") or orig.get("project") or (store.thread_links().get(tid) if tid else None) or config.get("supervisor.project")
    try:
        prod = _relaunch_product(orig if orig.get("product") else action, tid, title)
    except Exception:
        prod = None
    levels.record_incident("relaunch-agent", f"Relaunched agent died again: {title} ({reason}).",
                           product=prod, project=project, target=tid, now=now)


def perform(f, action, budget_hit=False, now=None, last_error=None):
    """Do one action (live only). Returns (result, counts against the budget); raises on failure."""
    kind = action["kind"]
    if kind not in NO_AGENT_KINDS and pm.paused_all():  # Control's pause-all: nothing starts or re-sends an agent
        return "deferred: all factory agents are paused", False
    if kind == "dispatch":
        if not release.send_queue_relay(action["product"], f["queue"], action["date"], now=now):
            return "already sent by the release run", False
        return f"dispatched to {action['thread']}", True
    if kind == "relaunch":
        title = action.get("title") or ""
        tid = action.get("thread")
        reason = f.get("reason") or "unknown"
        project = action.get("project") or store.thread_links().get(tid) or config.get("supervisor.project")
        at = now or datetime.now(timezone.utc)
        if pm.held_from_auto(pm.thread_record(pm.state(), tid or title), at):
            return "deferred: somebody stopped or relaunched this thread", False
        disp = assign.dispatcher()
        if not disp:
            item_id = _escalate(project, f"Dispatcher offline for {title}", f'The agent thread "{title}" ({tid}) died: {reason}.')
            return f"inbox {item_id}", True
        try:
            try:
                prod = _relaunch_product(action, tid, title)
            except Exception as e:
                prod = None
                sys.stderr.write(f"warning: product lookup failed for relaunch {tid}: {e or type(e).__name__}\n")
            # one key per thread, shared with pm liveness: one ask, one approval, one relaunch
            with levels.gate("relaunch-agent", tid or title, project=project, product=prod, now=now,
                             title=f"Relaunch dead agent: {title}",
                             context=f'The agent thread "{title}" ({tid}) died: {reason}.') as who:
                # the level gate ran first (off or ask never get here); then the budget: an approved ask runs as the owner
                try:
                    if warn := pm._check_budget("relaunch", tid or title, now, by=who, product=prod):
                        sys.stderr.write(f"warning: {warn}\n")
                except pm.BudgetReached as e:
                    return f"deferred: {e}", False
                if who != "owner" and (no_worker := quota.launch_check(now)[0]):
                    return f"deferred: {no_worker}", False  # nothing sent, claimed or counted: the finding stays open
                sent_as = pm._send_of(pm.state(), title) or (pm._infer_agent_kind(title), tid)
                with pm.claim_thread(tid or title, pm.RELAUNCHED, at, who, kind=sent_as[0], target=sent_as[1],
                                     project=action.get("project") or store.thread_links().get(tid) or pm._title_project(title),
                                     title=pm._relaunch_title(title), auto=True, via=SENDER):
                    relay.enqueue_message(disp, _relaunch_text(f, action), kind="release", label="Supervisor")
        except levels.ActionBlocked as e:
            if e.level == "ask":
                return f"ask {e.ask_id}", False
            # never relaunched: the owner still hears of the death, once
            item_id = _escalate(project, f"An agent died: {title}. Reason: {reason}.", f"Not relaunched: {e}.")
            return f"inbox {item_id}", True
        return f"relaunched to {disp}", True
    if kind == "fixlane-retry":
        task_id = action.get("task")
        st = fixlane.load_state()
        t = st.get("tasks", {}).get(task_id)
        if not t:
            raise FactoryError(f"fixlane task {task_id} not found")
        repo = t.get("github") or t.get("repo")
        number = t.get("number")
        target = f"{repo}#{number}"
        project = action.get("project")
        try:
            with levels.gate("relaunch-agent", f"fixlane:{task_id}", project=project, product=fixlane.product_of(repo),
                             now=now, title=f"Retry fix lane task {task_id}", context=f.get("evidence") or target):
                fixlane.retry(target)
        except levels.ActionBlocked as e:
            if e.level == "ask":
                return f"ask {e.ask_id}", False
            item_id = _escalate(project or config.get("supervisor.project"), f"Fixlane: task {task_id} is stuck",
                                f"Not retried: {e}.")
            return f"inbox {item_id}", True
        return f"retried fixlane task {task_id} for {target}", True
    if kind == "agent":
        proj = action.get("project")
        try:  # a PM send: the cap, the 3-day rule and the offline dispatcher all apply inside
            title = pm.send_as_pm(action["agent"], proj, now=now,
                                  why=f"The supervisor asked for it: {f['title']}.")["title"]
        except levels.ActionBlocked as e:
            return (f"ask {e.ask_id}" if e.level == "ask" else f"skipped: {e}"), False
        except (pm.CapReached, pm.BudgetReached) as e:  # the PM is out of agent sends for today or the product is over budget: retry the next run, do not escalate
            return f"deferred: {e}", False
        return "agent asked: " + title, True
    if kind == "escalate":
        esc = ((action["title"], action["context"]) if action.get("title") and action.get("context")
               else _escalation(f, budget_hit, last_error, action.get("agent_at")))
        item_id = _escalate(action.get("project"), *esc, f.get("signature"))
        if action.get("dead_twice") and not action.get("dead_twice_recorded"):
            try:  # the inbox item is filed: a failed level write must not file it again next run
                _record_relaunch_incident(f, action, now=now)
            except Exception as e:
                print(f"supervisor: could not record the relaunch incident: {e}", file=sys.stderr)
        return "inbox " + item_id, True
    return "recorded", False  # rerun, infra, record: v1 records only


def _agent_action(act, now, since=None):
    """The action an agent finding needs, or None when quiet: an agent asked less than pm.SENT_DAYS ago is still on
    it; an agent asked that long ago with the finding still open did not clear it, and the owner's item says so. An
    offline dispatcher, or a target that is not eligible for a reason other than a recent ask, falls back to today's
    owner's item. Anything unreadable in pm.json does too: a broken hand-off must still reach the owner.
    since: when this episode of the finding opened; a send before it belongs to an earlier episode and is ignored.
    A PM cap of 0 means the owner turned the PM's sends off, so the finding goes to the owner."""
    try:
        sent = _parse((pm.state()["sent"].get(f"{act['agent']}:{act['project']}") or {}).get("at"))
        if sent and now - sent < timedelta(days=pm.SENT_DAYS):
            return None  # an agent is on it, whatever episode asked it (send_agent would refuse a second ask anyway)
        if sent and since and sent < since:
            sent = None
        if not sent and pm.auto_policy()["cap"] == 0:
            return {"kind": "escalate", "project": act["project"]}
        if sent:  # asked SENT_DAYS+ ago and the finding is still here: the agent did not fix it
            return {"kind": "escalate", "project": act["project"], "agent_at": store.iso(sent)}
        pm._dispatcher()
        pm._agent_brief(act["agent"], act["project"], now)
    except FactoryError:
        return {"kind": "escalate", "project": act["project"]}
    return act


def _resolve_escalation_item(rec, at):
    """An agent takes the finding over: close the owner's inbox item an earlier escalation filed, the way
    `factory resolve` does. No item, or one already answered or resolved: nothing to close."""
    iid = rec.pop("escalated_item", None)
    if not iid:
        # an escalation filed before the agent hand-over stored no item id: find the owner's open item
        project = (rec.get("action") or {}).get("project") or config.get("supervisor.project")
        # the health title names the reported status, which may have changed since: compare without it
        key = lambda t: re.sub(r": reported \w+, ", ": ", t or "")
        iid = next((x["id"] for x in store.inbox()["items"] if x.get("from") == SENDER
                    and x.get("project") == project and key(x.get("title")) == key(rec.get("title"))), None)
    if not iid:
        return
    try:
        store.resolve_item(iid, at)
    except FactoryError:
        pass


def _decide(rec, f, now):
    """(action, budget_hit) the next occurrence needs, or (None, False) when quiet."""
    rec["actions_at"] = [t for t in rec["actions_at"] if (_parse(t) or now) > now - WINDOW]
    act = f["action"]
    if rec["status"] == "escalated" and act["kind"] != "agent":
        return None, False  # one inbox item per signature per 24 h, even when it flaps
    if act["kind"] == "escalate" and rec["actions_at"]:
        return None, False
    if act["kind"] == "agent":
        act = _agent_action(act, now, _parse(rec.get("opened_at") or rec.get("first_seen")))
        if act is None or (rec["status"] == "escalated" and act["kind"] != "agent"):
            return None, False  # an agent is on it, or the owner already has an item: never file a second one
    if rec["status"] == "escalated":
        # an escalation from before the agent hand-over: the agent gets the finding, never a second owner item
        if len(rec["actions_at"]) >= BUDGET:
            return None, False  # the budget is spent: a later run tries the hand-over again
        return act, False
    if act["kind"] == "relaunch":
        if rec["actions_at"]:
            return None, False  # relaunched once per 24 h
        title = act.get("title") or ""
        tid = act.get("thread")
        reason = f.get("reason") or "unknown"
        project = act.get("project") or store.thread_links().get(tid) or config.get("supervisor.project")
        if title.strip().endswith("(relaunch)"):
            return {"kind": "escalate", "project": project, "dead_twice": True,
                    "dead_twice_recorded": bool(rec.get("dead_twice_recorded")),
                    "thread": tid, "relaunch_title": title, "product": act.get("product"),
                    "title": f"An agent died twice: {title}. Reason: {reason}.",
                    "context": f"Reason: {reason}."}, False
        if not assign.dispatcher():
            return {"kind": "escalate", "project": project, "dispatcher_offline": True,
                    "title": f"Dispatcher offline for {title}",
                    "context": f'The agent thread "{title}" ({tid}) died: {reason}, but the dispatcher is offline.'}, False
        if (since := _parse(rec.get("deferred_since"))) and now - since > DEFER_MAX:
            return {"kind": "escalate", "project": project,
                    "title": f"An agent died: {title}. Reason: {reason}.",
                    "context": f"Not relaunched for {DEFER_MAX.days} days. {rec.get('last_result')}"}, False
    if act["kind"] == "fixlane-retry":
        if rec["actions_at"]:
            proj = act.get("project") or config.get("supervisor.project")
            err = rec.get("dispatch_error")
            return {"kind": "escalate", "project": proj,
                    "title": (f"Fixlane: the retry of task {act.get('task')} failed" if err
                              else f"Fixlane: task {act.get('task')} stuck twice"),
                    "context": f.get("evidence", "Fixlane task stuck twice.") + (f". The retry failed: {err}" if err else "")}, True
    if act["kind"] not in ("record", "escalate") and len(rec["actions_at"]) >= BUDGET:
        return {"kind": "escalate", "project": act.get("project")}, True
    return act, False


def _set_message(rec, f, action, budget_hit, now, last_error, state):
    """Store the text this action sent, failed to send or would send, with that outcome (the Supervisor tab
    labels it by the outcome, not by the mode of a later run). state None, or an action that sends nothing,
    clears it."""
    try:
        text = message(f, action, budget_hit, now, last_error) if state else None
    except Exception as err:  # a preview must never stop the run
        text = f"(message could not be built: {type(err).__name__})"
    if text is None:
        rec.pop("message", None)
        rec.pop("message_state", None)
    else:
        rec["message"], rec["message_state"] = text, state


def _in_ran(sig, rec, ran):
    return rec.get("check") in ran or any(sig == f"supervisor:check-failed:{name}" for name in ran)


def run(live=None, now=None, ctx=None, only=None):
    """One supervisor run. live None reads config supervisor.live (default off); True or False forces it.
    only: run a single check (or alias like 'stuck') without resolving other checks or overwriting snapshot/last_run."""
    now = release._now_utc(now)
    live = is_live() if live is None else live
    checks = _select_checks(only)
    ran = {name for name, _ in checks}
    iso = store.iso(now)
    report = {"at": iso, "live": live, "findings": [], "resolved": []}
    if ctx is None:
        ctx = {"now": now} if ran == {"stuck_sessions"} else load_ctx(now)
    escalations = 0
    evs = []  # (type, signature, severity, project): logged after the state is written; findings are stored in every run, live or not
    with store.lock(LOCK):
        st = state()
        recs, found, failed = st["findings"], {}, set()
        for name, fn in checks:
            try:
                for f in fn(ctx):
                    found[f["signature"]] = {**f, "check": name}
            except Exception as err:
                failed.add(name)
                sig = f"supervisor:check-failed:{name}"
                found[sig] = {**finding(sig, "warn", f"supervisor check {name} failed", f"{type(err).__name__}: {err}", {"kind": "record"}), "check": "supervisor"}
        for sig, f in sorted(found.items(), key=lambda kv: kv[1]["severity"] != "crit"):
            rec = recs.get(sig)
            if rec is None:
                rec = recs[sig] = {"signature": sig, "first_seen": iso, "opened_at": iso, "attempts": 0, "status": "open", "actions_at": []}
                evs.append(("finding.opened", sig, f["severity"], f["action"].get("project")))
            quiet = None
            if rec["status"] == "false_alarm" and rec.get("false_alarm_evidence") == f["evidence"]:
                quiet = "false alarm"
            elif _muted(rec, now):
                quiet = "muted"
            elif rec["status"] in ("false_alarm", "muted", "resolved"):
                if rec["status"] == "resolved":
                    evs.append(("finding.opened", sig, f["severity"], f["action"].get("project")))
                rec["opened_at"] = iso  # a new episode: an agent asked in an earlier one does not count
                if rec["status"] == "muted" and rec.get("deferred_since"):
                    rec["deferred_since"] = iso  # the relaunch is still owed: keep the thread watched
                else:
                    rec.pop("deferred_since", None)
                rec["status"] = "open"
                rec.pop("fails", None)  # a reopened finding starts with a clean failure count
            rec.update(last_seen=iso, severity=f["severity"], title=f["title"], evidence=f["evidence"], check=f["check"], action=f["action"])
            row = {"signature": sig, "severity": f["severity"], "status": rec["status"], "action": f["action"]["kind"]}
            action, budget_hit = (None, False) if quiet else _decide(rec, f, now)
            if not quiet and action is not None and action["kind"] == "escalate" and escalations >= MAX_ESCALATIONS:
                quiet = "deferred: escalation cap for this run"
            last_error = rec.get("dispatch_error")  # a failed dispatch spent the budget: the gave-up item names it
            if quiet or action is None:
                row["did"] = quiet or "quiet"
            elif not live:
                row["did"] = "would " + ("escalate (budget)" if budget_hit else action["kind"])
                rec["would"] = row["did"]
                escalations += action["kind"] == "escalate"
                _set_message(rec, f, action, budget_hit, now, last_error, "would")
            else:
                try:
                    row["did"], counted = perform(f, action, budget_hit, now=now, last_error=last_error)
                    rec["last_result"] = row["did"]
                except Exception as err:
                    row["did"] = rec["last_result"] = f"error: {err}"
                    rec["fails"] = rec.get("fails", 0) + 1  # an escalate is retried every run, a dispatch until the budget is spent
                    if action["kind"] != "escalate":  # a failing dispatch spends the budget, then escalates once
                        rec["actions_at"].append(iso)
                        rec["dispatch_error"] = str(err)
                    _set_message(rec, f, action, budget_hit, now, last_error, "failed")
                else:
                    if action["kind"] == "relaunch" and not counted and row["did"].startswith("deferred:"):
                        rec.setdefault("deferred_since", iso)
                    else:
                        rec.pop("deferred_since", None)
                    if action["kind"] == "dispatch":
                        rec.pop("dispatch_error", None)
                    # "already sent by the release run": the release run sent its own text, not this one
                    _set_message(rec, f, action, budget_hit, now, last_error, "sent" if counted else None)
                    rec["fails"] = 0
                    escalations += action["kind"] == "escalate"
                    if counted:
                        rec["actions_at"].append(iso)
                        rec["attempts"] += 1
                        if action["kind"] == "agent":
                            _resolve_escalation_item(rec, iso)  # an agent takes over: the owner's earlier item closes itself
                            if rec["status"] == "escalated":
                                rec["status"] = "open"  # the hand-over worked: a later escalation can file a new item
                    if action["kind"] == "escalate" or row["did"].startswith("inbox "):
                        rec["status"], rec["escalated_at"] = "escalated", iso
                        if action.get("dead_twice"):
                            rec["dead_twice_recorded"] = True
                        if row["did"].startswith("inbox "):
                            rec["escalated_item"] = row["did"][len("inbox "):]
                        evs.append(("finding.escalated", sig, f["severity"], f["action"].get("project")))
                    rec.pop("would", None)
            rec["did"] = row["did"]  # what this run did or would do, deferrals included (the dashboard shows it)
            report["findings"].append(row)
        for sig, rec in recs.items():
            if (sig not in found and (only is None or _in_ran(sig, rec, ran)) and rec.get("check") not in failed
                    and rec["status"] in ("open", "escalated", "muted") and not _muted(rec, now)):
                rec["status"] = "resolved"
                rec.pop("would", None)
                rec.pop("did", None)
                rec.pop("fails", None)
                rec.pop("message", None)
                rec.pop("message_state", None)
                rec.pop("dispatch_error", None)
                rec.pop("deferred_since", None)
                report["resolved"].append(sig)
                evs.append(("finding.resolved", sig, rec.get("severity"), (rec.get("action") or {}).get("project")))
        good = {p: v for p, v in (ctx.get("base_ci_live") or {}).items() if v.get("state") in ("green", "red")}
        if good:  # _live_base_ci falls back to these when a later read has no verdict
            prev = st.get("base_ci_live")
            st["base_ci_live"] = {**(prev if isinstance(prev, dict) else {}), **good}
        if only is None:
            st["last_run"], st["live"] = iso, live
            try:
                st["snapshot"] = snapshot(ctx)
            except Exception as err:
                st.pop("snapshot", None)  # show nothing rather than facts from an older run
                print(f"supervisor: snapshot failed: {type(err).__name__}: {err}", file=sys.stderr)
        store.write(REL, st)
    for typ, sig, severity, project in evs:
        store.emit(typ, signature=sig, severity=severity, project=project)
    return report


# ---------- owner actions ----------

def _set(signature, fn):
    with store.lock(LOCK):
        st = state()
        rec = st["findings"].get(signature)
        if rec is None:
            raise FactoryError(f"no finding {signature!r} (see: factory supervise list)")
        fn(rec)
        store.write(REL, st)
        return rec


def mute(signature, hours, now=None):
    until = store.iso(release._now_utc(now) + timedelta(hours=hours))
    return _set(signature, lambda r: (r.pop("did", None), r.update(status="muted", muted_until=until)))


def false_alarm(signature):
    return _set(signature, lambda r: (r.pop("did", None), r.update(status="false_alarm", false_alarm_evidence=r.get("evidence"))))
