"""Autopilot: opt-in scheduled nudges that keep a project's T3 session moving while you are away.

Plain Python, no LLM call of its own. A nudge is a warm message pushed through the relay into the
project's existing thread. Goals touching production, money or a merge are nudged with one more line
(GATE): the session does the work up to that gate and asks you there.
"""
import copy
import re
import sys
import unicodedata
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone

from . import delegate, feature, levels, relay, runner, sources, store, t3, team

EVERY_CHOICES = (1, 3, 6, 12, 24)
DEFAULT_EVERY = 3
DEFAULT_MAX_PER_DAY = 4
DEFAULT_DAILY_CAP = 12
MAX_PER_DAY_LIMIT = store.MAX_PER_DAY_LIMIT
HISTORY_MAX = 50
EVENTS = ("ci", "merged", "review")  # PR events a project can wake on; all off by default
NO_WAKE = "Turn on the timer or at least one event."
GH_DOWN = "PR events paused: GitHub unreachable"
PR_LOOKBACK = 3  # newest PRs read when looking for the linked one
PR_FIELDS = "state,mergedAt,statusCheckRollup,reviews,headRefOid"
# A goal matching any of these gets the GATE line in its nudge. Matched after NFKC
# normalisation with camelCase and snake_case split into words ("PROD_API_KEY", "prodDeploy" and
# "payment_webhook" count), case-insensitive. A false match only adds that line; a miss
# nudges an agent toward production without it, so the list leans wide, with three carve-outs:
# "product*" is not "prod", "migrate" counts only near database words (a design-system migration
# is ordinary work), and "pay" only as paying people out (not "pay attention").
SENSITIVE_RE = re.compile(
    r"\b(merg\w*|deploy\w*|releas\w*|prod(?!uct(?!ion))\w*|payouts?|payments?|payroll\w*|"
    r"pa(?:y|id|ying)\s+(?:the\s+)?(?:out|creators?|users?|clippers?)|wallets?|money|migrations?|"
    r"(?:db|database|schema|tables?|prisma|sql)\s+(?:\w+\s+){0,2}migrat\w*|"
    r"migrat\w*\s+(?:\w+\s+){0,2}(?:db|database|schema|tables?|prisma|sql))\b", re.IGNORECASE)


# T3 thread states (t3.agents()). "done" means the last turn finished and the session sits idle:
# that is the one state a nudge is for. "stalled" is a turn still open but silent, so not idle.
SKIP = {"running": "skipped working", "stalled": "skipped working", "unknown": "skipped working",
        "quota": "skipped working", "waiting": "skipped waiting on you",
        "failed": "skipped failed: check the session"}


def touches_sensitive(goal):
    text = unicodedata.normalize("NFKC", goal or "")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).replace("_", " ")  # prodDeploy, PROD_API_KEY
    return bool(SENSITIVE_RE.search(text))


def rolling(entry, pid):
    """True when the goal can never be met: the automatic goal of an open run or loop project moves to the next item."""
    if entry.get("goal_source") != "auto":
        return False
    try:
        proj = store.find_project(pid)
    except store.FactoryError:
        return False
    return proj.get("kind", "build") != "build" and not proj.get("closedAt")


def nudge_text(goal, project, source="the dashboard", workers=1, reviewer=None, can_done=True):
    rev_clause = f"Assigned reviewer for this project is {reviewer}. " if reviewer and reviewer.lower() != "you" else ""
    return (f"Autopilot nudge from the factory dashboard (goal set from {source}): {goal}. "
            f"Keep going toward it. If something blocks you, ask with `factory ask`. "
            f"{rev_clause}"
            f"{GATE if touches_sensitive(goal) else ''}"
            f"{WORKERS.format(n=workers) if workers > 1 else ''}"
            f"{f'When the goal is met, run `factory autopilot done {project}`.' if can_done else ''}").rstrip()


def ask_message(project, note=None):
    """The message sent to a session asking it to propose a goal."""
    msg = (
        f"The owner is setting up autopilot for project '{project}' on your session.\n"
        f"Please propose a clear, concise done criteria (one line goal) and explain why.\n"
        f"Reply with: factory autopilot propose {project} \"<goal>\" --why \"...\"\n"
        f"If you are busy with another task or unable, reply with: factory autopilot propose {project} --error busy"
    )
    if note and str(note).strip():
        msg += f"\n\nNote from the owner: {str(note).strip()}"
    return msg


def workers_error(v):
    if not store.workers_ok(v):
        return f"bad --workers {v!r}: a whole number from 1 to {store.MAX_WORKERS}"
    return None


# A goal names its end state ("live on prod", "merged"), so the word list matches most goals. The session
# still gets nudged: it does the work up to the gate itself and asks there, never "unblock me" (2026-11-10).
GATE = ("This goal reaches production, money or a merge: do every step before that point yourself, then ask "
        "one specific `factory ask` at the gate (what, why, the numbers). Never ask only to be unblocked. ")


# With workers > 1 the session may fan out. Autopilot does not re-nudge while any of its delegates
# still runs (decide), so one nudge never stacks a second batch of workers on the first.
WORKERS = ("You may run up to {n} workers in parallel. Split the remaining work into independent units that a "
           "brief fully describes, and start each with `delegate_task` on a workhorse account, following your instructions "
           "for which accounts to try and how to probe (if no workhorse has quota, do the work yourself). Review every result against its brief before you build on it. Workers never merge, "
           "deploy, or touch money or secrets: keep those steps yourself. ")


NOT_DRIVABLE = "is a delegate, subagent or scheduled-task thread: pick the session that started it"
NOT_DRIVABLE_SKIP = "skipped: not a top-level session, set another with factory autopilot set <project> --thread"


def drivable(thread):
    """Only a top-level T3 session can be put on autopilot. Delegates, subagents and scheduled-task
    runs (ids "thread:project:...", e.g. the relay's delivery runs) are one-off workers."""
    return (bool(thread) and isinstance(thread, str) and t3.role_of(thread)[0] == "1"
            and not thread.startswith("thread:project:"))


def thread_taken(cfg, thread, pid):
    """The other project already driving this session, or None: two goals on one session would
    get two nudges in one run."""
    return next((p for p, e in cfg.get("projects", {}).items() if p != pid and e.get("thread") == thread), None)


def agent_rows(products, projects, now=None, con=None):
    """{thread id: {"state": ...}} for every open T3 thread. A T3 read failure propagates to run().

    agents() leaves out threads idle for more than a day; an open thread missing from it is read
    from its last run status (done / waiting / running / failed / unknown — never nudged).
    con: a T3 connection the caller already holds (it stays open)."""
    with (closing(t3.connect()) if con is None else nullcontext(con)) as con:
        proj_out = {}
        rows = {r["thread"]: r for r in t3.agents(products, projects, now, con=con, proj_out=proj_out)[0] if r.get("thread")}
        # workers: children agents() calls running (a child silent for hours is "stalled" there), plus
        # fallback children it dropped (no product) whose active run spoke within t3.SILENT. A hung
        # delegate never blocks its session forever.
        live = [tid for tid, r in rows.items() if r.get("state") == "running"]
        roots, threads = proj_out["roots"], proj_out["threads"]
        last = {tid: runs[-1]["status"] for tid, runs in proj_out["runs_by_tid"].items()}
        instance = {tid: runs[-1]["instance"] for tid, runs in proj_out["runs_by_tid"].items()}
        started = {tid: runs[-1]["requested_raw"] for tid, runs in proj_out["runs_by_tid"].items()}
        for tid, sub in proj_out["subagents"].items():
            if tid not in last:
                last[tid], instance[tid], started[tid] = sub["status"], sub["instance"], sub["requested_raw"]
        waiting = proj_out["waiting"]
        now = now or datetime.now(timezone.utc)
        hcs = t3.handles_for(threads)
        links, own = store.thread_links(), store.autopilot_links()
        for tid, t in threads.items():
            if tid in rows or tid not in last:
                continue
            st = last[tid]
            age = now - (t["updated"] or now)
            silent = age > t3.SILENT
            is_wait = tid in waiting or (st == "waiting" and age <= t3.DONE_WINDOW)
            # an active run silent SILENT+ is stalled, as in agents(): autopilot skips both alike, pm fill counts only running
            state = ("waiting" if is_wait else ("stalled" if silent else "running") if st in t3.ACTIVE
                     else "failed" if st in t3.FAILED else "done" if st in t3.DONE else "unknown")
            if state == "running":
                live.append(tid)
            rows[tid] = {"thread": tid, "state": state, "t3Status": st,
                         "since": store.iso(t["updated"] or now),
                         "updated": store.iso(t["updated"]) if t["updated"] else None,
                         "hc": hcs.get(tid), "task": t["title"],
                         "instance": instance.get(tid), "startedAt": started.get(tid),
                         "product": t3.thread_product(t, threads, roots, products),
                         "project": t3.thread_project(tid, t, threads, roots, products, projects, links, own)}
        for r in rows.values():
            r.setdefault("workers_running", 0)
        for tid in live:
            for anc in t3.thread_ancestors(tid, threads):  # never tid itself
                if anc in rows:
                    rows[anc]["workers_running"] += 1
        for r in rows.values():
            if r.get("state") == "stalled" and r.get("workers_running", 0) > 0:
                r["state"] = "running"
    return {tid: r for tid, r in rows.items() if t3.own_row(r)}


def _all_paused(cfg):
    """True when autopilot is paused or Control's pause-all is active. A pm.json that cannot be read counts as paused."""
    if cfg.get("paused"):
        return True
    try:
        doc = store.read("pm.json", {})
        if not isinstance(doc, dict):
            raise store.FactoryError(f"{store.path('pm.json')} is not a state file")
    except (OSError, store.FactoryError) as e:
        sys.stderr.write(f"warning: treated as paused: {e}\n")
        return True
    return bool(doc.get("pausedAll"))


def set_enabled(pid, enabled, note=None, now=None):
    """Turn one project's autopilot on or off. KeyError: no such autopilot project; FactoryError: on without a goal.
    note: a history line ("paused by owner (stop)"). Returns True when the flag changed."""
    with store.lock():
        cfg = store.autopilot()
        entry = cfg.get("projects", {}).get(pid)
        if entry is None:
            raise KeyError(f"no autopilot project {pid!r}")
        if enabled and entry.get("goal_status") != "set" and not entry.get("goal"):
            raise store.FactoryError("cannot enable autopilot without a set goal")
        changed = bool(entry.get("enabled", True)) != enabled
        entry["enabled"] = enabled
        if changed:
            _record(entry, note or ("turned on" if enabled else "turned off"), now or datetime.now(timezone.utc), pid)
        store.save_autopilot(cfg)
    return changed


def set_paused(paused):
    """Pause or resume the whole autopilot (the owner's own switch: Control's pause-all never touches it)."""
    with store.lock():
        cfg = store.autopilot()
        cfg["paused"] = bool(paused)
        cfg["pausedAt"] = store.now_iso() if paused else None
        store.save_autopilot(cfg)
    return {"paused": cfg["paused"], "pausedAt": cfg["pausedAt"]}


def set_limit(key, value):
    """Write `daily_cap` or `default_max_per_day`; the caller validated the value."""
    with store.lock():
        cfg = store.autopilot()
        cfg[key] = value
        store.save_autopilot(cfg)
    return cfg


def deliverable(thread, forced=False):
    """Checked again by the relay right before an autopilot nudge goes out (it may have waited in
    the outbox): True to send, False to drop it (paused, project off or gone, session not idle),
    None when T3 is unreadable (keep it queued). forced: a confirmed "Send anyway"."""
    try:
        cfg = store.autopilot()
    except store.FactoryError:
        return False
    mine = [pid for pid, e in cfg.get("projects", {}).items() if e.get("enabled") and e.get("thread") == thread]
    if not drivable(thread) or _all_paused(cfg) or not mine:
        return False
    from . import effort
    if not forced and any(map(effort.is_paused, mine)):
        return False
    try:
        rows = agent_rows(store.products(), store.projects())
    except Exception:
        return None
    row = rows.get(thread) or {}
    state = row.get("state")
    asks = open_inbox_threads().get(thread)
    if state == "done" and not all(_held_by_asks(pid, asks) for pid in mine):
        return not row.get("workers_running")
    return forced and state in ("done", "waiting") and not row.get("workers_running")


def _session_of(worker):
    """The session of an autopilot worker, or None when it is not one or the settings cannot be read."""
    try:
        return (store.autopilot()["projects"].get(worker) or {}).get("thread")
    except store.FactoryError:  # the page and the Control view still list who waits
        return None


def open_inbox_threads(threads=None):
    """{thread id: [unanswered inbox item ids]}: the questions a session is waiting on you for.
    An answered item waits on the agent (it applies the answer, then resolves it), not on you.
    An open ask from a delegated child thread also counts as waiting on the parent session."""
    if threads is None:
        try:
            with closing(t3.connect()) as con:
                _, threads = t3.load_threads(con)
        except Exception:
            threads = {}
    out, answered = {}, store.read("answers.json", {})
    for it in store.read("inbox.json", {"items": []}).get("items", []):
        if isinstance(it, dict) and it.get("thread") and it.get("id") not in answered:
            tid = it["thread"]
            it_id = str(it.get("id") or "?")
            d = team.active_delegation(it)  # sent to a worker: that worker's session is the one to answer, not one that waits
            holder = _session_of(d["to"].get("id")) if d and d["to"]["type"] == "worker" else None
            for t in [tid, *(t3.thread_ancestors(tid, threads) if threads else [])]:
                if t != holder and it_id not in out.setdefault(t, []):
                    out[t].append(it_id)
    return out


def _other_work(pid):
    """True when project pid has work an open inbox item does not have to stop: a phase of its plan, the current one or
    a later one, has a unit that is neither merged, in an open PR nor blocked, and no prototype holds its first unit."""
    from . import pm  # late: pm imports autopilot
    try:
        p = store.find_project(pid)
        return any(map(pm._free_unit, p.get("phases") or [])) and not pm._hold_line(p)
    except store.FactoryError:  # no such project, or prototypes cannot be read: wait for the owner
        return False


def _held_by_asks(pid, ids):
    """True when the open inbox items `ids` of project pid's session stop its nudge: it has nothing else to do (no free
    plan unit, no item the owner sent it that it has not picked up), or
    one is a question chatscan found in the chat (it closes that item, unanswered, once the session gets a new message)."""
    if not ids:
        return False
    scans = {it.get("id") for it in store.inbox()["items"] if it.get("from") == "scan"}
    return bool(scans & set(ids)) or not (_other_work(pid) or delegate.unpicked(pid))


def _asks_line(ids, pid):
    """What a nudge says about the items its session already has open with the owner, or ""."""
    return (f" Still waiting on the owner: {', '.join(ids)}. Do not file them again and do not do what they ask "
            "approval for: work on a unit they do not block. If your last message asked the owner something else, file that "
            "with `factory ask` first. If every unit left is blocked, record it with "
            f"`factory plan units {pid} <phase> --blocked N` and stop; lower N once the answer is in.") if ids else ""


def name_ids(ids, shown=3):
    """"d45, a43" or "d45, a43, a50 +2 more": short enough for a table cell."""
    more = len(ids) - shown
    return ", ".join(ids[:shown]) + (f" +{more} more" if more > 0 else "")


def waiting_result(ids):
    """The skip result, naming the inbox items to answer so the reader can act on it."""
    return f"skipped waiting on you: answer {name_ids(ids)}" if ids else "skipped waiting on you"


def _parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _due(entry, now):
    if entry.get("every_hours", DEFAULT_EVERY) == 0:  # timer off
        return False
    last = entry.get("last_nudge_at")
    if not last:
        return True
    try:
        return (now - _parse(last)) >= timedelta(hours=entry.get("every_hours", DEFAULT_EVERY))
    except ValueError:
        return True


def _nudged_today(entry, now):
    return (entry.get("nudged_on") or {}).get(now.date().isoformat(), 0)


def _record(entry, result, now, project=None):
    """Append one history entry, but never two of the same non-nudge result in a row ("nudged" is
    always appended). A nudge also bumps the daily counter `nudged_on` (today's and yesterday's
    keys only) and the last nudge time."""
    hist = entry.setdefault("history", [])
    if result != "nudged" and hist and hist[-1].get("result") == result:
        hist[-1].setdefault("since", hist[-1]["at"])  # first time this result was seen
        hist[-1]["at"] = store.iso(now)              # last time: shows how long it has been stuck
        return
    hist.append({"at": store.iso(now), "result": result})
    store.emit("nudge", project=project, thread=entry.get("thread"), result=result)
    del hist[:-HISTORY_MAX]
    if result == "nudged":
        entry["last_nudge_at"] = hist[-1]["at"]
        nudged = entry.setdefault("nudged_on", {})
        today = now.date().isoformat()
        nudged[today] = nudged.get(today, 0) + 1
        keep = {today, (now.date() - timedelta(days=1)).isoformat()}
        for day in list(nudged):
            if day not in keep:
                del nudged[day]


def _closed(proj):
    return bool(proj and proj.get("closedAt"))


def _parked(proj):
    return bool(proj and proj.get("parked"))


def next_items(proj):
    """The non-blank items on a project's next list ([] for no project)."""
    return [x for x in ((proj or {}).get("next") or []) if x is not None and str(x).strip()]


def make_entry(thread, goal="", every_hours=DEFAULT_EVERY, enabled=True,
               max_per_day=None, events=None, workers=1,
               goal_source="cli", goal_status="set", asked_at=None):
    """Build one autopilot project entry; shared by `factory autopilot add`, the page add and auto-enrol."""
    ev = events_of({"events": events}) if events is not None else events_of({})
    entry = {
        "thread": thread,
        "goal": goal,
        "every_hours": every_hours,
        "enabled": enabled,
        "events": ev,
        "workers": workers,
        "goal_source": goal_source,
        "last_nudge_at": None,
        "history": [],
    }
    if max_per_day is not None:  # absent = follows default_max_per_day
        entry["max_per_day"] = max_per_day
    if goal_status:
        entry["goal_status"] = goal_status
    if asked_at:
        entry["asked_at"] = asked_at
    return entry


def default_max(cfg):
    """The per-project daily max a project without its own one gets."""
    return cfg.get("default_max_per_day") or DEFAULT_MAX_PER_DAY


def max_per_day(cfg, entry):
    """A project's daily nudge max: its own `max_per_day`, else the config default."""
    return entry.get("max_per_day") or default_max(cfg)


def max_error(v):
    if not store.per_day_ok(v):
        return f"max per day must be a whole number from 1 to {MAX_PER_DAY_LIMIT}"
    return None


PICK_STATES = ("running", "waiting", "done")  # failed, stalled and unknown sessions are not worth driving


def _pick_thread(cfg, pid, agents, now):
    """Newest top-level T3 thread linked to pid, active within t3.DONE_WINDOW and not driving another project, or None."""
    cands = [
        (row.get("since") or "", tid)
        for tid, row in agents.items()
        if row.get("project") == pid
        and drivable(tid)
        and row.get("state") in PICK_STATES
        and row.get("since") and now - _parse(row["since"]) < t3.DONE_WINDOW
        and not thread_taken(cfg, tid, pid)
    ]
    return max(cands)[1] if cands else None


def _goal(proj):
    name = proj.get("name") or proj.get("id")
    if proj.get("kind", "build") == "build":
        return f"{name}: every plan unit merged through the review loop"
    return f"{name}: the next item on the project's next list done, and the dashboard kept true"


def _enrol(cfg, projects, agents, dry, only, now):
    """Auto-enrol every open project without an autopilot entry yet, except ones removed with `autopilot remove`.
    Returns (status lines, enrolled ids)."""
    lines, enrolled = [], set()
    projs = cfg.setdefault("projects", {})
    removed = set(cfg.get("removed") or [])
    for proj in sorted(projects, key=lambda p: p.get("id") or ""):
        pid = proj.get("id")
        if not pid or (only and pid != only) or pid in projs or pid in removed or _closed(proj) or _parked(proj):
            continue
        thread = _pick_thread(cfg, pid, agents, now)
        if not thread:
            lines.append(f"skipped {pid} no agent thread")
            continue
        enrolled.add(pid)
        projs[pid] = make_entry(
            thread,
            goal=_goal(proj),
            every_hours=DEFAULT_EVERY,
            enabled=True,
            events={k: True for k in EVENTS},
            goal_source="auto",
        )
        lines.append(f"{'would enrol' if dry else 'enrolled'} {pid} {thread}")
    return lines, enrolled


def decide(cfg, pid, now, agents, inbox_threads, dry, require_due, allow_waiting=False, gated=True):
    """Decide one project entry and, unless dry, record the result in its history.

    Returns (result, action) where action is "nudge" | "blocked" | None. The caller applies the side effects (the
    relay enqueue; for "blocked", _file_level) outside store.lock(), which both take. gated=False: the owner's click.
    """
    entry = cfg["projects"][pid]

    def fin(result):
        if not dry:
            _record(entry, result, now, pid)
        return result

    if require_due and not _due(entry, now) and not pending(entry):
        return "not due", None
    if entry.get("goal_status") == "asked":
        return fin("skipped waiting for goal"), None
    proj = next((p for p in store.projects() if p.get("id") == pid), None)
    if _closed(proj):
        return fin("skipped project closed"), None
    if _parked(proj):
        return fin("skipped parked"), None
    from . import effort
    if effort.is_paused(pid):
        return fin("skipped paused in effort dial"), None
    thread = entry.get("thread")
    if thread and not drivable(thread):
        return fin(NOT_DRIVABLE_SKIP), None
    if not thread or thread not in agents:
        return fin("skipped thread gone"), None
    if not entry.get("goal"):
        return fin("skipped no goal set"), None
    state = agents[thread]["state"]
    # an open item stops the nudge only when the plan has nothing else to do; a question open in T3 itself always does
    waiting = state == "waiting" or _held_by_asks(pid, inbox_threads.get(thread))
    if waiting and not allow_waiting:
        return fin(waiting_result(inbox_threads.get(thread))), None
    if state in SKIP and state != "waiting":
        return fin(SKIP[state]), None
    if state not in ("done", "waiting"):
        return fin("skipped working"), None
    if agents[thread].get("workers_running"):
        return fin("skipped workers running"), None
    mine_cap = max_per_day(cfg, entry)
    if (mine := _nudged_today(entry, now)) >= mine_cap:
        return fin(f"skipped project cap ({mine}/{mine_cap} today)"), None
    total_cap = cfg.get("daily_cap", DEFAULT_DAILY_CAP)
    if (total := sum(_nudged_today(e, now) for e in cfg["projects"].values())) >= total_cap:
        return fin(f"skipped daily cap ({total}/{total_cap} across projects)"), None
    if _undelivered(thread):
        return fin("skipped earlier nudge not delivered yet"), None
    if gated:
        verdict = levels.peek("send-agent", f"autopilot:{pid}", project=pid, now=now)
        if verdict not in ("allowed", "approved"):
            result = ("skipped send-agent is off" if verdict == "off" else
                      "skipped not approved: held" if verdict == "held" else "skipped waiting on approval")
            if dry:
                return ("would ask send-agent" if verdict == "ask" else result), None
            return fin(result), "blocked"
    return fin("nudged"), (None if dry else "nudge")


# ---------- PR events ----------

def pr_keys(pid, products, projects):
    """The project's PR keys (owner/repo#N), newest number first."""
    proj = next((p for p in projects if p.get("id") == pid), None) or {}
    repo = (((products or {}).get(proj.get("product")) or {}).get("repos") or [None])[0]
    keys = set()
    for ref in proj.get("prs", []):
        try:
            keys.add(sources.pr_key(ref, repo))
        except store.FactoryError:
            pass  # a bad reference is the plan's problem, not an event
    return sorted(keys, key=lambda k: int(k.rsplit("#", 1)[1]), reverse=True)


def linked_pr(keys):
    """(key, gh JSON) of the newest open PR, else the most recently merged one, else None.
    Reads at most PR_LOOKBACK PRs. A gh failure raises FactoryError (GitHub unreachable)."""
    merged = None
    for k in keys[:PR_LOOKBACK]:
        repo, n = k.split("#")
        pr = sources.gh_json("pr", "view", n, "--repo", repo, "--json", PR_FIELDS)
        if pr.get("state") == "OPEN":
            return k, pr
        if pr.get("state") == "MERGED" and (merged is None or (pr.get("mergedAt") or "") > (merged[1].get("mergedAt") or "")):
            merged = (k, pr)
    return merged


def pr_state(key, pr):
    """What the three events compare: merged?, CI (none / pending / pass / fail), newest change request."""
    checks = pr.get("statusCheckRollup") or []
    bad = [c for c in checks if (c.get("conclusion") or c.get("state") or "") in sources.BAD]
    rest = [c for c in checks if c not in bad]
    ci = "none" if not checks else "pending" if sources.ci_of(rest) == "run" else "fail" if bad else "pass"
    asked = sorted((r for r in pr.get("reviews") or [] if r.get("state") == "CHANGES_REQUESTED"),
                   key=lambda r: r.get("submittedAt") or "")
    return {"pr": key, "merged": pr.get("state") == "MERGED", "ci": ci, "sha": (pr.get("headRefOid") or "")[:7],
            "failed": [c.get("name") or c.get("context") or "check" for c in bad],
            "review": asked[-1] if asked else None}


def review_comments(review_id):
    """Comment count of one review (one extra call, only when a new change request shows up), or None."""
    try:
        out = sources.gh_json("api", "graphql", "-f", f"id={review_id}", "-f",
                              "query=query($id:ID!){node(id:$id){... on PullRequestReview{comments{totalCount}}}}")
        return out["data"]["node"]["comments"]["totalCount"]
    except (store.FactoryError, KeyError, TypeError, ValueError):
        return None


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _newer(key, old):
    """True when key is a later PR of the same repo than old (a newly opened PR, not a fallback)."""
    (r1, n1), (r2, n2) = key.rsplit("#", 1), (old or "#0").rsplit("#", 1)
    return r1 == r2 and int(n1) > int(n2)


def detect(seen, st):
    """(new seen, events) for a PR state against the last one saved. The very first look only records it
    (no wake for what was there before events were turned on). When the linked PR changes, the last state
    of the PR it was watching (st["prev"]) is compared first, so its merge still wakes; then a newer PR
    is compared with a blank state (its first CI result or change request wakes) and a fallback to an
    older PR is only recorded. Each event is {type, short, text}."""
    n = st["pr"].rsplit("#", 1)[1]
    ci = "pending" if st["ci"] == "pending" else f"{st['ci']}:{st['sha']}"  # a new push is a new CI result
    rid, rat = (st["review"] or {}).get("id"), (st["review"] or {}).get("submittedAt") or ""
    new = {"pr": st["pr"], "ci": ci, "merged": st["merged"], "reviewId": rid, "reviewAt": rat}
    if not seen:
        return new, []
    out = []
    if seen.get("pr") != st["pr"]:
        prev = st.get("prev")
        if prev and prev["pr"] == seen.get("pr"):
            out = detect(seen, prev)[1]
        if seen.get("pr") and not _newer(st["pr"], seen["pr"]):
            return new, out
        seen = {"pr": st["pr"]}
    if st["ci"] in ("pass", "fail") and ci != seen.get("ci"):
        text = (f"CI finished on #{n}: {_plural(len(st['failed']), 'check')} failed ({', '.join(st['failed'])}). Fix them and continue."
                if st["ci"] == "fail" else f"CI finished on #{n}: all checks passed. Continue with the next step.")
        out.append({"type": "ci", "short": f"CI finished on #{n}", "text": text})
    if rid and rid != seen.get("reviewId") and rat > (seen.get("reviewAt") or ""):  # a dismissed newer one never revives an older one
        c = st.get("review_comments")
        asked = f"Review on #{n} asked for changes" + (f": {_plural(c, 'comment')}" if c is not None else "")
        out.append({"type": "review", "short": f"Review on #{n} asked for changes", "text": asked + ". Address them."})
    if st["merged"] and not seen.get("merged"):
        out.append({"type": "merged", "short": f"#{n} merged", "text": f"#{n} merged. Continue with the next step of the plan."})
    return new, out


DOWN = "down"  # observe() could not read this project's PR


def observe(cfg, products, projects, only=None):
    """{pid: PR state, None when no PR is linked, or DOWN}. One gh read per linked PR, for the enabled
    projects with an event on. A failed read pauses events for that project only."""
    states = {}
    for pid, e in sorted(cfg.get("projects", {}).items()):
        on = events_of(e)
        if (only and pid != only) or not e.get("enabled", True) or not any(on.values()):
            continue
        try:
            hit = linked_pr(pr_keys(pid, products, projects))
            st = states[pid] = pr_state(*hit) if hit else None
            seen = e.get("seen") or {}
            if st and on["review"] and st["review"] and seen and st["review"].get("id") != seen.get("reviewId"):
                st["review_comments"] = review_comments(st["review"]["id"])
            if st and seen.get("pr") and seen["pr"] != st["pr"]:  # the linked PR changed: read the one we watched once more
                try:
                    repo, n = seen["pr"].split("#")
                    st["prev"] = pr_state(seen["pr"], sources.gh_json("pr", "view", n, "--repo", repo, "--json", PR_FIELDS))
                except (store.FactoryError, ValueError, AttributeError, TypeError, KeyError):
                    pass  # an old PR gone for good must never block the new one: its last events are skipped
        except (store.FactoryError, ValueError, AttributeError, TypeError, KeyError):  # gh down or an odd reply
            states[pid] = DOWN
    return states


def _watch(entry, pid, states, now, dry=False):
    """Compare the observed PR with entry["seen"]; each wanted event goes to entry["held"] until a nudge
    delivers it. GitHub down: say so once in the history and keep the timer going."""
    on = events_of(entry)
    if not any(on.values()):
        return
    if pid not in states:
        return
    if states[pid] == DOWN:
        if not entry.get("gh_down") and not dry:  # once per outage, not every run
            _record(entry, GH_DOWN, now, pid)
        entry["gh_down"] = True
        return
    entry.pop("gh_down", None)
    entry["checked_at"] = store.iso(now)
    if states[pid] is None:
        entry.setdefault("seen", {"pr": None})  # so the first PR linked later is compared with a blank state
        return
    entry["seen"], found = detect(entry.get("seen"), states[pid])
    for ev in found:
        if on[ev["type"]]:
            entry.setdefault("held", []).append({"at": store.iso(now), "type": ev["type"], "pr": states[pid]["pr"], "text": ev["text"]})
            if not dry:
                _record(entry, "event: " + ev["short"], now, pid)


def _undelivered(thread):
    """True when a nudge to this thread is still queued/sending/sent: never stack a second one."""
    return any(it.get("kind") == "autopilot" and it.get("thread") == thread
               and it.get("state") in ("queued", "sending", "sent")
               for it in relay.load_outbox())


def every_error(v):
    """The one rule for an interval, shared by the CLI and the page. 0 = timer off."""
    if type(v) is not int or (v and v not in EVERY_CHOICES):
        return f"every_hours must be one of 0 (timer off), {', '.join(map(str, EVERY_CHOICES))}"
    return None


def events_of(entry):
    """{ci, merged, review: bool}; a config saved before events existed has them all off."""
    on = entry.get("events") if isinstance(entry.get("events"), dict) else {}
    return {k: on.get(k) is True for k in EVENTS}


def events_error(v):
    """The one rule for an events patch ({ci, merged, review} booleans), shared by the page routes."""
    if not isinstance(v, dict) or set(v) - set(EVENTS) or not all(isinstance(x, bool) for x in v.values()):
        return "events must be {ci, merged, review} booleans"
    return None


def wake_error(every, events):
    """A project must wake on something: the timer or at least one event."""
    return None if every or any(events.values()) else NO_WAKE


def _source(entry):
    return {"cli": "the CLI", "auto": "auto-enrolment"}.get(entry.get("goal_source"), "the dashboard")


def pending(entry):
    """Held events not yet sent with a nudge."""
    return [h for h in entry.get("held") or [] if not h.get("nudge")]


def settle(entry):
    """Held events sent with a nudge carry its text in "nudge" until the outbox shows how it ended:
    delivered (or no longer in the outbox) drops them, stale or failed puts them back on hold, so the relay
    giving up on a nudge never loses its events."""
    last = {it.get("raw"): it.get("state") for it in relay.load_outbox()
            if it.get("kind") == "autopilot" and it.get("thread") == entry.get("thread")}  # the newest item wins
    keep = []
    for h in entry.get("held") or []:
        if h.get("nudge"):
            st = last.get(h["nudge"])
            if st in ("stale", "failed", "undelivered"):
                h.pop("nudge")
            elif st not in ("queued", "sending", "sent"):  # sent = posted, not yet confirmed in the session
                continue
        keep.append(h)
    if keep:
        entry["held"] = keep
    else:
        entry.pop("held", None)


def event_nudge_text(held, goal, workers=1, reviewer=None):
    """One nudge listing every held event, oldest first."""
    rev_clause = [f"Assigned reviewer for this project is {reviewer}."] if reviewer and reviewer.lower() != "you" else []
    return " ".join([h["text"] for h in held] + rev_clause + ([GATE.strip()] if touches_sensitive(goal) else [])
                    + ([WORKERS.format(n=workers).strip()] if workers > 1 else []))


def _proto_hold(pid):
    """What a nudge starts with while project pid may not build yet: its prototype waits or was sent back."""
    from . import pm  # late: pm imports autopilot
    try:
        hold = pm._hold_line(store.find_project(pid))
    except store.FactoryError:  # no such project, or prototypes cannot be read: the nudge goes out as before
        return ""
    return f"Project {pid} may not build yet. {hold}" if hold else ""


def _queue(action, entry, pid, nudges, forced=False, asks=None):
    if action == "nudge":
        from . import effort
        hold = _proto_hold(pid)
        workers = 1 if hold else effort.project_workers(pid) or entry.get("workers", 1)
        rev_name = effort.reviewer_name(pid)
        held = pending(entry)
        text = event_nudge_text(held, entry.get("goal", ""), workers, reviewer=rev_name) if held else nudge_text(entry.get("goal", ""), pid, _source(entry), workers, reviewer=rev_name, can_done=not rolling(entry, pid))
        text = hold + text + _asks_line(asks, pid) + delegate.queue_line(pid)
        for h in held:
            h["nudge"] = text  # kept until settle() sees how the nudge ended
        nudges.append((entry["thread"], text, forced, pid))


def _nudge_gate(pid, goal, now, by="pm"):
    return levels.gate("send-agent", f"autopilot:{pid}", project=pid, now=now, by=by,
                       title=f"Nudge autopilot on {pid}", context=f"Goal: {goal or ''}")


def _file_level(pid, goal, now):
    """For a "blocked" decision, after store.lock() is released: file the ask or log the skip. Returns the ask id."""
    return levels.check_in("send-agent", f"autopilot:{pid}", project=pid, now=now, consume=False,
                           title=f"Nudge autopilot on {pid}", context=f"Goal: {goal or ''}")[1]


def _apply(nudges, now, by="pm", queued=None):
    """Side effects after store.lock() is released (the relay takes its own lock). A nudge the outbox
    or its level's gate refused puts its events back on hold and gives back its daily slot. Returns {pid: error};
    queued, when given, gets {pid: the message's id}."""
    failed = {}
    for thread, text, forced, pid in nudges:
        try:
            with _nudge_gate(pid, None, now, by):
                entry = runner.get().send(thread, text, kind="autopilot", label="forced" if forced else None)
            if queued is not None:
                queued[pid] = (entry or {}).get("id")
        except Exception as e:
            failed[pid] = str(e)
            with store.lock():
                cfg = store.autopilot()
                entry = cfg.get("projects", {}).get(pid)
                if entry is not None:
                    for h in entry.get("held") or []:
                        if h.get("nudge") == text:
                            h.pop("nudge")
                    day = now.date().isoformat()
                    if entry.get("nudged_on", {}).get(day):
                        entry["nudged_on"][day] -= 1
                    _record(entry, f"not queued: {e}", now, pid)
                    store.save_autopilot(cfg)
    return failed


def run(dry=False, only=None, now=None):
    """The `factory autopilot run` core. Returns (summary dict, one-line-per-project text). Two runs never
    overlap: the second would save a PR state older than the first one's and wake twice.
    On an added instance it does nothing: the agents, the relay and the model login it would use are the machine's."""
    if store.added_instance():
        return {"paused": False, "skipped": "added instance", "results": {}}, "autopilot skipped: this is an added instance, and its agents are the machine's"
    if dry:
        return _run(dry, only, now)
    with store.lock(".autopilot-run.lock", wait=False) as got:
        if not got:
            return {"paused": False, "results": {}}, "another autopilot run is in progress: this one does nothing"
        return _run(dry, only, now)


def _run(dry, only, now):
    now = now or datetime.now(timezone.utc)
    products, projects = store.products(), store.projects()
    try:
        agents = agent_rows(products, projects, now)
        t3_error = None
    except Exception as e:  # a T3 read failure skips all with "T3 unreadable", never crashes
        agents, t3_error = {}, (str(e).splitlines()[0] if str(e) else type(e).__name__)
    inbox_threads = open_inbox_threads()
    nudges, results, blocked = [], {}, []
    peek = store.autopilot()  # the PR reads run outside the lock (gh is slow)
    paused_now = _all_paused(peek)
    if not dry and not paused_now:
        try:
            feature.advance_all(project=only)
        except Exception as e:
            sys.stderr.write(f"feature advance error: {e}\n")
    states = {} if paused_now else observe(peek, products, projects, only)
    with store.lock():
        cfg = store.autopilot()
        if _all_paused(cfg):
            return {"paused": True, "results": {}}, "autopilot is paused: run does nothing"
        orig_cfg = None if dry else copy.deepcopy(cfg)
        if dry:
            cfg = copy.deepcopy(cfg)  # a dry run changes nothing, not even what it saw
        enrol_lines, enrolled = ([], set()) if t3_error else _enrol(cfg, projects, agents, dry, only, now)
        removed = set(cfg.get("removed") or [])
        # hand-set entries first, so auto-enrolled ones never take the shared daily cap from them; a project
        # enrolled this run waits for the next one (no burst of nudges on the first run)
        for pid in sorted(cfg.get("projects", {}), key=lambda k: (cfg["projects"][k].get("goal_source") == "auto", k)):
            if (only and pid != only) or pid in enrolled:
                continue
            entry = cfg["projects"][pid]
            if not entry.get("enabled", True):
                # a build project marked done while its next list still holds work goes back on; every other
                # way to turn an entry off writes its own history line, so a "done" tail means nobody did since
                hist = entry.get("history") or []
                proj = next((p for p in projects if p.get("id") == pid), None)
                if (t3_error or pid in removed or not hist or hist[-1].get("result") != "done" or not proj
                        or proj.get("kind", "build") != "build" or _closed(proj) or _parked(proj)
                        or not next_items(proj)):
                    continue
                tid = entry.get("thread")
                if (tid not in agents or agents[tid].get("project") not in (None, pid) or not drivable(tid)
                        or thread_taken(cfg, tid, pid)):
                    # the old session is gone, not drivable, or now drives another project or entry: take the
                    # project's newest free one, and with none stay off so the next run looks again
                    tid = _pick_thread(cfg, pid, agents, now)
                    if not tid:
                        continue
                entry["thread"] = tid
                entry["enabled"] = True
                entry["goal"] = ("Next still lists work after the plan: plan each next item as a phase and "
                                 "build it, drop it, or close the project")
                entry["goal_source"] = "auto"
                entry["goal_status"] = "set"
                if not dry:
                    _record(entry, "reopened: next has work", now, pid)
            settle(entry)
            _watch(entry, pid, states, now, dry)
            if t3_error:
                results[pid] = "T3 unreadable"
                continue
            res, action = decide(cfg, pid, now, agents, inbox_threads, dry, require_due=True)
            if res == "not due":
                continue
            results[pid] = res
            if action == "blocked":
                blocked.append((pid, entry.get("goal")))
            _queue(action, entry, pid, nudges, asks=inbox_threads.get(entry.get("thread")))
        if not dry and cfg != orig_cfg:
            store.save_autopilot(cfg)
    for pid, goal in blocked:
        if ask_id := _file_level(pid, goal, now):
            results[pid] += f" ({ask_id})"
    for pid, err in _apply(nudges, now).items():
        results[pid] = f"not queued: {err}"
    lines = enrol_lines + [f"{pid}\t{res}" for pid, res in sorted(results.items())]
    out = "\n".join(lines) or "no projects on autopilot"
    return {"paused": False, "results": results}, out


def nudge_project(pid, now=None, allow_waiting=False, by="pm"):
    """The POST `send` action: nudge one project now (same checks as run, minus "due").

    allow_waiting: you confirmed "Send anyway" on a session that waits on you. by="owner" (the page) is never held by
    the send-agent level."""
    now = now or datetime.now(timezone.utc)
    products, projects = store.products(), store.projects()
    try:
        agents = agent_rows(products, projects, now)
    except Exception:
        return {"result": "T3 unreadable", "delivered": False}
    inbox_threads = open_inbox_threads()
    nudges = []
    with store.lock():
        cfg = store.autopilot()
        if _all_paused(cfg):
            return {"result": "paused", "delivered": False}
        entry = cfg.get("projects", {}).get(pid)
        if entry is None:
            raise store.FactoryError(f"project {pid!r} is not on autopilot (see: factory autopilot list)")
        if not entry.get("enabled", True):
            return {"result": "skipped: autopilot off for this project", "delivered": False}
        settle(entry)
        res, action = decide(cfg, pid, now, agents, inbox_threads, dry=False, require_due=False,
                             allow_waiting=allow_waiting, gated=by != "owner")
        _queue(action, entry, pid, nudges, forced=allow_waiting, asks=inbox_threads.get(entry.get("thread")))
        store.save_autopilot(cfg)
    if action == "blocked" and (ask_id := _file_level(pid, entry.get("goal"), now)):
        res += f" ({ask_id})"
    queued = {}
    failed = _apply(nudges, now, by, queued)
    if pid in failed:
        return {"result": f"the outbox refused it ({failed[pid]})", "delivered": False}
    relay.trigger_delivery_async()
    return {"result": res, "delivered": action == "nudge", "waitingOn": inbox_threads.get(entry.get("thread"), []),
            **({"msgId": queued[pid]} if queued.get(pid) else {})}
