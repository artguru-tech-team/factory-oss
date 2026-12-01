"""The supervisor: a deterministic program (no LLM) that compares what the factory says with what is true.

`factory supervise` runs a list of checks, each a pure function over already-loaded state and `now`. A check
returns findings {signature, severity, title, evidence, action}. A finding is stored by signature in
supervisor.json, acted on at most twice per signature per 24 h, escalated once after that, then left quiet
until it clears. See README "Supervisor"."""
import json
import os
import re
import shutil
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

from . import assign, comms, config, fixlane, jobs, pm, queue, relay, release, sources, store, t3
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
STUCK_MIN = 45  # silent running turn before flagging stuck (distinct from t3.SILENT = 2 h)
STUCK_MAX_AGE = timedelta(hours=48)
CLAIM_SESSION_AGE = timedelta(days=7)
CLAIM_UPDATE_AGE = timedelta(hours=48)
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
                    if not created_dt or (now - created_dt) > timedelta(hours=48):
                        continue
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
                    f = finding(sig, "warn", f'agent thread "{title}" died', f'"{title}": {reason}',
                                {"kind": "relaunch", "thread": tid, "title": title})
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


def _t3_configured():
    disp = config.get("assign.dispatcher")
    if disp and isinstance(disp, str):
        return True
    if os.environ.get("FACTORY_T3_DB"):
        return os.path.exists(t3.db_path())
    try:
        home_live = os.path.realpath(store.home()) == os.path.realpath(os.path.expanduser("~/.factory"))
    except FactoryError:
        home_live = False
    return home_live and os.path.exists(t3.db_path())


def _open_t3(ctx):
    con = ctx.get("t3_con")
    if con is not None:
        return con, False
    if not _t3_configured():
        return None, False
    return t3.connect(), True


def _message_text(payload_json):
    try:
        payload = json.loads(payload_json or "{}")
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    text = payload.get("text")
    if isinstance(text, str):
        return text
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


_TS_KEYS = ("updatedAt", "createdAt", "completedAt", "startedAt", "at", "timestamp")


def _json_timestamps(payload_json):
    try:
        payload = json.loads(payload_json or "{}")
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    return [dt for k in _TS_KEYS if (dt := _parse(payload.get(k))) is not None]


def _thread_link(tid, t3_url=None, t3_env=None):
    url = t3_url
    if url is None:
        try:
            url = config.t3_url()
        except FactoryError:
            url = None
    env = t3_env if t3_env is not None else t3.environment_id()
    if url and env:
        return f"{url}/threads/{urllib.parse.quote(env, safe='-_')}/{urllib.parse.quote(tid, safe='-_')}"
    return f"t3-thread://{tid}"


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
_OPENED_PR_RE = re.compile(r"\b(?:opened|created|submitted|filed|draft(?:ed)?)\s+(?:a\s+|the\s+)?(?:pr|pull\s+request)\b", re.I)
_MERGED_VERB_RE = re.compile(r"\b(merged|shipped|landed)\b", re.I)
_UNIT_WORD_RE = re.compile(r"\b(units?|phases?|milestones?|tasks?|features?|projects?|work)\b", re.I)
_DONE_WORD_RE = re.compile(r"\b(merged|shipped|landed|done|completed|finished)\b", re.I)
_COUNT_BEFORE_RE = re.compile(
    r"\b(\d+)\s*(?:/\s*(\d+)\s*)?(?:units?|tasks?|prs?|items?)\s+(?:are\s+|were\s+|is\s+)?(merged|shipped|landed|done|completed)\b",
    re.I,
)
_COUNT_AFTER_RE = re.compile(r"\b(merged|shipped|landed)\s+(\d+)\s+(?:units?|tasks?|prs?|items?)\b", re.I)
_ALL_DONE_RE = re.compile(
    r"\b(?:all|every)\s+(?:\d+\s+)?(?:units?|tasks?|phases?|items?)\s+(?:are\s+|were\s+)?(merged|shipped|landed|done|completed)\b",
    re.I,
)
_SUBJECT_RE = re.compile(
    r"\b((?:unit|phase|milestone|feature|task)\s+[\w.-]+"
    r"(?:\s+(?!is\b|are\b|was\b|were\b|merged\b|shipped\b|landed\b|done\b|completed\b|finished\b|"
    r"in\b|on\b|at\b|for\b|with\b|by\b|via\b)[\w.-]+)?"
    r"|(?!(?:merged|shipped|landed|done|completed|finished|this|the|a|an|one)\b)[\w.-]+\s+unit)\b",
    re.I,
)
_PR_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)/pull/(\d+)")
_PR_REPO_RE = re.compile(r"\b([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)#(\d+)\b")
_PR_WORD_RE = re.compile(r"(?<![A-Za-z0-9_/.-])(?:PR|pull\s+request)\s*#?(\d+)\b", re.I)
_PR_HASH_RE = re.compile(r"(?<![A-Za-z0-9_/.-])#(\d+)\b")
_ISSUE_PREFIX_RE = re.compile(
    r"(?:issue|issues|fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved|bug|ticket|item|decision)\s*$",
    re.I,
)


def _extract_pr_refs(seg):
    spans, raw = [], []

    def overlaps(a, b):
        return any(not (b <= s or a >= e) for s, e in spans)

    for rx, has_repo in ((_PR_URL_RE, True), (_PR_REPO_RE, True), (_PR_WORD_RE, False)):
        for m in rx.finditer(seg):
            if overlaps(m.start(), m.end()):
                continue
            spans.append((m.start(), m.end()))
            raw.append((m.group(1) if has_repo else None, int(m.group(2 if has_repo else 1))))
    for m in _PR_HASH_RE.finditer(seg):
        if overlaps(m.start(), m.end()) or _ISSUE_PREFIX_RE.search(seg[:m.start()]):
            continue
        spans.append((m.start(), m.end()))
        raw.append((None, int(m.group(1))))
    out, by_num = [], {}
    for repo, num in raw:
        if num in by_num:
            if repo and not by_num[num][0]:
                by_num[num][0] = repo
            continue
        pair = [repo, num]
        by_num[num] = pair
        out.append(pair)
    return [(repo, num) for repo, num in out]


def _parse_done_claims(text, is_update=False):
    claims = []
    for raw_seg in _SENT_SPLIT.split(text or ""):
        seg = raw_seg.strip()
        if not seg or seg.endswith("?"):
            continue
        if _NEG_CLAIM_RE.search(seg) or _PENDING_CLAIM_RE.search(seg):
            continue
        prs = _extract_pr_refs(seg)
        merged_m = _MERGED_VERB_RE.search(seg)
        if _OPENED_PR_RE.search(seg) and not merged_m:
            continue
        c1 = _COUNT_BEFORE_RE.search(seg)
        c2 = _COUNT_AFTER_RE.search(seg)
        all_m = _ALL_DONE_RE.search(seg)
        done_m = _DONE_WORD_RE.search(seg)
        has_pr_claim = bool(prs) and bool(merged_m or (_UNIT_WORD_RE.search(seg) and done_m))
        has_unit_claim = bool(c1 or c2 or all_m or (_UNIT_WORD_RE.search(seg) and done_m))
        has_update_claim = is_update and bool(merged_m)
        if not (has_pr_claim or has_unit_claim or has_update_claim):
            continue
        verb = (merged_m.group(1) if merged_m else c1.group(3) if c1 else all_m.group(1) if all_m else done_m.group(1)).lower()
        count = int(c1.group(1)) if c1 else (int(c2.group(2)) if c2 else None)
        subj_m = _SUBJECT_RE.search(seg)
        if subj_m:
            subject = subj_m.group(1).strip()
        elif c1:
            subject = f"{c1.group(1)} units"
        elif c2:
            subject = f"{c2.group(2)} units"
        elif all_m:
            subject = "all units"
        elif prs:
            subject = f"PR #{prs[0][1]}"
        else:
            subject = "work"
        claims.append({"subject": subject, "verb": verb, "prs": prs, "count": count, "all_done": bool(all_m)})
    return claims


def _resolve_pr_key(repo, num, project, product, products, prs, merged_prs):
    if repo:
        return f"{repo}#{num}"
    suffix = f"#{num}"
    if project:
        linked = list(project.get("prs") or []) + [
            k for ph in project.get("phases") or [] for k, _ in ph.get("prs") or []
        ]
        for k in linked:
            if isinstance(k, str) and k.endswith(suffix):
                return k
        prod_id = project.get("product")
        repos = (products.get(prod_id) or {}).get("repos") or [] if prod_id else []
        if repos:
            return f"{repos[0]}#{num}"
    if product:
        repos = (products.get(product) or {}).get("repos") or []
        if repos:
            return f"{repos[0]}#{num}"
    hits = {k for source in (prs or {}, merged_prs or {}) for k in source if isinstance(k, str) and k.endswith(suffix)}
    return next(iter(hits)) if len(hits) == 1 else None


def _pr_status(pr_key, prs, merged_prs):
    row = (prs or {}).get(pr_key)
    if isinstance(row, (list, tuple)) and len(row) >= 3:
        return row[2]
    if isinstance(row, dict) and row.get("state"):
        return {"MERGED": "Merged", "CLOSED": "Closed", "OPEN": "Open"}.get(row["state"], row["state"])
    cached = (merged_prs or {}).get(pr_key)
    if isinstance(cached, (list, tuple)) and len(cached) >= 3 and cached[2] == "Merged":
        return "Merged"
    if isinstance(cached, dict) and cached.get("state") == "MERGED":
        return "Merged"
    return None


def _session_claims_from_t3(con, now, products, projects_by_id):
    roots, threads = t3.load_threads(con)
    disp = config.get("assign.dispatcher")
    links, own = store.thread_links(), store.autopilot_links()
    projects_list = list(projects_by_id.values())
    out = []
    for tid, t in sorted(threads.items()):
        if tid == disp:
            continue
        row = con.execute(
            "select role, created_at, payload_json from orchestration_v2_projection_messages "
            "where thread_id = ? and json_extract(payload_json, '$.idleCompaction') is null "
            "order by created_at desc, rowid desc limit 1",
            (tid,),
        ).fetchone()
        if not row or row[0] != "assistant":
            continue
        msg_at = _parse(row[1]) or t.get("updated")
        if msg_at and now - msg_at > CLAIM_SESSION_AGE:
            continue
        text = _message_text(row[2])
        if not text:
            continue
        prod = t3.thread_product(t, threads, roots, products)
        pid = t3.thread_project(tid, t, threads, roots, products, projects_list, links, own)
        out.append({"thread": tid, "title": t.get("title") or tid, "project": pid, "product": prod, "text": text, "at": row[1]})
    return out


def check_done_claims(ctx):
    """Done/merged/shipped claims in agent last messages or `factory update` must match cached/gh PR state and plan counts."""
    now = ctx["now"]
    projects_pairs = ctx.get("projects") or []
    projects_by_id = {p["id"]: p for p, _ in projects_pairs if isinstance(p, dict) and p.get("id")}
    products = ctx.get("products") if "products" in ctx else store.products()
    merged_prs = ctx.get("merged_prs") if "merged_prs" in ctx else sources._merged_prs()
    prs = dict(ctx.get("prs") or {})

    items = []  # (source_kind, source_id, who, label, project, product, claim)
    for p, updates in projects_pairs:
        if not isinstance(p, dict) or pm.done(p):
            continue
        pid = p["id"]
        ups = sorted((u for u in updates or [] if isinstance(u, dict)), key=lambda u: str(u.get("at") or ""))
        if not ups:
            continue
        latest_by_agent = {}
        for u in ups:
            at = _parse(u.get("at"))
            if u is ups[-1] or (at and now - at <= CLAIM_UPDATE_AGE):
                latest_by_agent[str(u.get("agent") or "")] = u
        for agent, u in sorted(latest_by_agent.items()):
            for cl in _parse_done_claims(u.get("text") or "", is_update=True):
                items.append(("update", pid if not agent else f"{pid}:{agent}", pid,
                              f"update by {agent or 'agent'} at {u.get('at') or 'unknown'}",
                              p, p.get("product"), cl))

    sessions = ctx.get("sessions")
    if sessions is None:
        con, own_con = _open_t3(ctx)
        if con is not None:
            try:
                sessions = _session_claims_from_t3(con, now, products, projects_by_id)
            finally:
                if own_con:
                    con.close()
        else:
            sessions = []

    for s in sessions or []:
        if not isinstance(s, dict):
            continue
        if s.get("role") not in (None, "assistant"):
            continue
        text = s.get("last_message") if s.get("last_message") is not None else (s.get("text") or "")
        tid = s.get("thread") or s.get("id") or ""
        pid = s.get("project")
        p = projects_by_id.get(pid) if pid else None
        if p and pm.done(p):
            continue
        prod = s.get("product") or (p.get("product") if p else None)
        who = pid or (s.get("title") or tid)
        label = f'session "{s.get("title") or tid}" ({tid})' if tid else f'session "{who}"'
        for cl in _parse_done_claims(text, is_update=False):
            items.append(("session", tid or who, who, label, p, prod, cl))

    if not items:
        return []

    resolved_items = []
    missing_keys = set()
    for kind, src_id, who, label, p, prod, cl in items:
        pr_keys = []
        for repo, num in cl["prs"]:
            k = _resolve_pr_key(repo, num, p, prod, products, prs, merged_prs)
            pr_keys.append((num, k))
            if k and _pr_status(k, prs, merged_prs) is None:
                missing_keys.add(k)
        resolved_items.append((kind, src_id, who, label, p, cl, pr_keys))

    if missing_keys and "prs" not in ctx:
        try:
            prs.update(sources.prs_for(sorted(missing_keys), []))
        except Exception:
            pass

    out = []
    for kind, src_id, who, label, p, cl, pr_keys in resolved_items:
        pid = p["id"] if p else None
        action = {"kind": "record", **({"project": pid} if pid else {})}
        pr_flagged = False
        for num, k in pr_keys:
            if not k:
                continue
            st = _pr_status(k, prs, merged_prs)
            if st is None or st == "Merged":
                continue
            state_word = "closed" if st == "Closed" else "open"
            sig = f"done-claim:{kind}:{src_id}:{num}"
            out.append(finding(
                sig, "warn",
                f"{who}: claims {cl['subject']} {cl['verb']}, PR #{num} is {state_word}",
                f"{label} claims {cl['subject']} {cl['verb']}, but PR {k} is {state_word}",
                action,
            ))
            pr_flagged = True
        if pr_flagged or not p or p.get("kind") != "build" or not p.get("phases"):
            continue
        phases = p["phases"]
        plan_merged = sum(ph.get("merged", 0) for ph in phases)
        plan_total = sum(ph.get("total", 0) for ph in phases)
        mismatch = None
        if cl["all_done"] and plan_total > 0 and plan_merged < plan_total:
            mismatch = f"plan shows {plan_merged} of {plan_total} merged"
        elif cl["count"] is not None and plan_merged < cl["count"]:
            mismatch = f"plan shows {plan_merged} merged"
        elif plan_merged == 0:
            mismatch = "plan shows 0 merged"
        else:
            for _, k in pr_keys:
                if not k:
                    continue
                for ph in phases:
                    units = next((u for pk, u in (ph.get("prs") or []) if pk == k), None)
                    if units is not None and ph.get("merged", 0) < units:
                        mismatch = f"plan phase {ph.get('name') or '?'} shows {ph.get('merged', 0)} merged"
                        break
                if mismatch:
                    break
        if mismatch:
            sig = f"done-claim:{kind}:{src_id}:plan"
            out.append(finding(
                sig, "warn",
                f"{who}: claims {cl['subject']} {cl['verb']}, {mismatch}",
                f"{label} claims {cl['subject']} {cl['verb']}, but {mismatch}",
                action,
            ))
    return out


def _last_thread_output(con, tid, run_id, thread_updated, requested, now):
    """Latest output timestamp for a running turn across thread, provider session, messages, and turn items."""
    cutoff = now + timedelta(minutes=5)
    candidates = [dt for dt in (thread_updated, requested) if dt is not None and dt <= cutoff]
    for (u_at,) in con.execute(
        "select updated_at from orchestration_v2_projection_provider_sessions where thread_id = ?", (tid,)
    ):
        if (dt := _parse(u_at)) is not None and dt <= cutoff:
            candidates.append(dt)
    msg_row = con.execute(
        "select created_at from orchestration_v2_projection_messages "
        "where thread_id = ? and json_extract(payload_json, '$.idleCompaction') is null "
        "order by created_at desc, rowid desc limit 1",
        (tid,),
    ).fetchone()
    if msg_row and (dt := _parse(msg_row[0])) is not None and dt <= cutoff:
        candidates.append(dt)
    sql = "select payload_json from orchestration_v2_projection_turn_items where thread_id = ?"
    args = [tid]
    if run_id is not None:
        sql += " and (run_id = ? or run_id is null)"
        args.append(run_id)
    for (pj,) in con.execute(sql, args):
        candidates.extend(dt for dt in _json_timestamps(pj) if dt <= cutoff)
    return max(candidates, default=None)


def check_stuck_sessions(ctx):
    """Running threads with no new output for 45+ min while in a turn (distinct from t3.SILENT = 2 h)."""
    now = ctx["now"]
    rows = ctx.get("stuck_sessions")
    out = []
    if rows is None:
        con, own_con = _open_t3(ctx)
        if con is None:
            return []
        try:
            roots, threads = t3.load_threads(con)
            runs = {}
            for tid, run_id, status, req, done in con.execute(
                "select thread_id, run_id, status, requested_at, completed_at "
                "from orchestration_v2_projection_runs order by requested_at, rowid"
            ):
                runs[tid] = {"run_id": run_id, "status": status, "requested": t3.ts(req), "completed": t3.ts(done)}
            for tid, status, started, done in con.execute(
                "select child_thread_id, status, started_at, completed_at "
                "from orchestration_v2_projection_subagents order by started_at, rowid"
            ):
                if tid and tid not in runs:
                    runs[tid] = {"run_id": None, "status": status, "requested": t3.ts(started), "completed": t3.ts(done)}
            waiting = {
                tid for tid, st in con.execute(
                    "select thread_id, status from orchestration_v2_projection_runtime_requests"
                ) if st not in t3.CLOSED_REQUESTS
            }
            products = ctx.get("products") if "products" in ctx else store.products()
            projects = [p for p, _ in ctx.get("projects") or [] if isinstance(p, dict)] or store.projects()
            links, own = store.thread_links(), store.autopilot_links()
            rows = []
            for tid, t in sorted(threads.items()):
                run = runs.get(tid)
                if not run or run["status"] not in t3.ACTIVE or run["status"] == "waiting" or tid in waiting or run["completed"]:
                    continue
                last_out = _last_thread_output(con, tid, run["run_id"], t.get("updated"), run["requested"], now)
                if last_out is None:
                    continue
                rows.append({
                    "thread": tid, "title": t.get("title") or tid, "status": run["status"],
                    "last_output": last_out,
                    "project": t3.thread_project(tid, t, threads, roots, products, projects, links, own),
                })
        finally:
            if own_con:
                con.close()

    for r in rows:
        last_out = r["last_output"] if isinstance(r.get("last_output"), datetime) else _parse(r.get("last_output"))
        if last_out is None:
            continue
        silent = now - last_out
        if silent < timedelta(minutes=STUCK_MIN) or silent > STUCK_MAX_AGE:
            continue
        tid = r["thread"]
        title = r.get("title") or tid
        mins = int(silent.total_seconds() // 60)
        link = r.get("link") or _thread_link(tid, ctx.get("t3_url"), ctx.get("t3_env"))
        proj = r.get("project")
        action = {"kind": "record", "thread": tid, "link": link, "recommendation": "relaunch on another account",
                  **({"project": proj} if proj else {})}
        out.append(finding(
            f"agent:{tid}:stuck", "warn",
            f'session "{title}" stuck ({mins} min with no output)',
            f'running ({r.get("status") or "running"}) with no new output for {mins} min; thread {link}; '
            "recommended action: relaunch on another account",
            action,
        ))
    return out


CHECKS = (("release", check_release), ("health", check_health), ("vps", check_vps), ("jobs", check_jobs),
          ("jobruns", check_job_runs), ("agents", check_agents), ("coverage", check_coverage),
          ("done_claims", check_done_claims), ("stuck_sessions", check_stuck_sessions))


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
    queue_today = {}
    for name, cfg in (rel.get("products") or {}).items():
        if cfg.get("mode") == "live":
            try:
                queue_today[name] = queue.today(name, now=now)
            except Exception:
                pass  # a product whose queue cannot be read has no develop-fix claim to compare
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
    return {
        "release": rel, "queue_today": queue_today, "now": now, "jobs": logs, "mtimes": mtimes,
        "job_runs": jobs.load(),
        "products": store.products(),
        "merged_prs": sources._merged_prs(),
        "projects": [(p, store.read_lines(f"updates/{p['id']}.jsonl")) for p in store.projects() if not pm.done(p) and not p.get("parked")],  # parked: no drift agent, no coverage flag
        "disk_pct": 100 * du.used / du.total, "mem_pct": _mem_pct(),
        "thresholds": {k: _num(f"supervisor.{k}", v) for k, v in DEFAULTS.items()},
        "fixlane_state": fl_st,
        "autopilot": None if ap is None else ap.get("projects", {}),
        "autopilot_removed": (ap or {}).get("removed", []),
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

def _escalate(project, title, context):
    project = project or config.get("supervisor.project")
    if not project:
        raise FactoryError("no project to file the inbox item under: set config supervisor.project")
    return store.add_ask_item(project, "urgent", title, "Supervisor", context,
                              [["seen", "Seen, I will handle it"], ["mute", "Mute it (factory supervise mute)"]],
                              "seen", "The supervisor found a gap between the plan and the facts.", SENDER, None)["id"]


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
    return (f'The agent thread "{title}" ({tid}) died: {f.get("reason") or "unknown"}. '
            'Relaunch it once with the same brief, on the next account with quota for its model family '
            '(run `factory quota`; Antigravity Gemini first, then the workhorse order). '
            f'Title the new thread "{title} (relaunch)".')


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


def perform(f, action, budget_hit=False, now=None, last_error=None):
    """Do one action (live only). Returns (result, counts against the budget); raises on failure."""
    kind = action["kind"]
    if kind == "dispatch":
        if not release.send_queue_relay(action["product"], f["queue"], action["date"], now=now):
            return "already sent by the release run", False
        return f"dispatched to {action['thread']}", True
    if kind == "relaunch":
        title = action.get("title") or ""
        tid = action.get("thread")
        reason = f.get("reason") or "unknown"
        project = store.thread_links().get(tid) or config.get("supervisor.project")
        if title.strip().endswith("(relaunch)"):
            item_id = _escalate(project, f"An agent died twice: {title}. Reason: {reason}.", f"Reason: {reason}.")
            return f"inbox {item_id}", True
        disp = assign.dispatcher()
        if not disp:
            item_id = _escalate(project, f"Dispatcher offline for {title}", f'The agent thread "{title}" ({tid}) died: {reason}.')
            return f"inbox {item_id}", True
        relay.enqueue_message(disp, _relaunch_text(f, action), kind="release", label="Supervisor")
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
        fixlane.retry(target)
        return f"retried fixlane task {task_id} for {target}", True
    if kind == "agent":
        try:  # a PM send: the cap, the 3-day rule and the offline dispatcher all apply inside
            title = pm.send_as_pm(action["agent"], action["project"], now=now,
                                  why=f"The supervisor asked for it: {f['title']}.")["title"]
        except pm.CapReached as e:  # the PM is out of agent sends for today: retry the next run, do not escalate
            return f"deferred: {e}", False
        return "agent asked: " + title, True
    if kind == "escalate":
        esc = ((action["title"], action["context"]) if action.get("title") and action.get("context")
               else _escalation(f, budget_hit, last_error, action.get("agent_at")))
        return "inbox " + _escalate(action.get("project"), *esc), True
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
        project = store.thread_links().get(tid) or config.get("supervisor.project")
        if title.strip().endswith("(relaunch)"):
            return {"kind": "escalate", "project": project, "dead_twice": True,
                    "title": f"An agent died twice: {title}. Reason: {reason}.",
                    "context": f"Reason: {reason}."}, False
        if not assign.dispatcher():
            return {"kind": "escalate", "project": project, "dispatcher_offline": True,
                    "title": f"Dispatcher offline for {title}",
                    "context": f'The agent thread "{title}" ({tid}) died: {reason}, but the dispatcher is offline.'}, False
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


def run(live=None, now=None, ctx=None):
    """One supervisor run. live None reads config supervisor.live (default off); True or False forces it."""
    now = release._now_utc(now)
    live = is_live() if live is None else live
    iso = store.iso(now)
    report = {"at": iso, "live": live, "findings": [], "resolved": []}
    ctx = ctx or load_ctx(now)
    escalations = 0
    evs = []  # (type, signature, severity, project): logged after the state is written; findings are stored in every run, live or not
    with store.lock(LOCK):
        st = state()
        recs, found, failed = st["findings"], {}, set()
        for name, fn in CHECKS:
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
                        if row["did"].startswith("inbox "):
                            rec["escalated_item"] = row["did"][len("inbox "):]
                        evs.append(("finding.escalated", sig, f["severity"], f["action"].get("project")))
                    rec.pop("would", None)
            rec["did"] = row["did"]  # what this run did or would do, deferrals included (the dashboard shows it)
            report["findings"].append(row)
        for sig, rec in recs.items():
            if (sig not in found and rec.get("check") not in failed
                    and rec["status"] in ("open", "escalated", "muted") and not _muted(rec, now)):
                rec["status"] = "resolved"
                rec.pop("would", None)
                rec.pop("did", None)
                rec.pop("fails", None)
                rec.pop("message", None)
                rec.pop("message_state", None)
                rec.pop("dispatch_error", None)
                report["resolved"].append(sig)
                evs.append(("finding.resolved", sig, rec.get("severity"), (rec.get("action") or {}).get("project")))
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
