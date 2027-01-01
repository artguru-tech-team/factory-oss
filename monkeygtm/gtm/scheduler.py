"""Keeps the factory moving while the dashboard server runs.

- wake    : when the owner answers, approves, comments or chats, a work run starts ~20 s later
- watch   : every morning at `watch` the server syncs the data sources and scans for big moves
            (team.scan); if the Analyst has open alerts, a watch run starts
- daily   : once a day at `daily` (catches up later the same day if the computer was off)
- weekly  : once a week, on `weekly.day` at `weekly.time` (catches up later that week)
- autopilot: at each of `work_times` (default 11:00, 15:00, 19:00) a work run picks up everything the
            agents can do alone; with `autopilot` on they ship it themselves (merge, deploy, check
            production) and leave only human-only work for the owner
- chain   : when a work run ends and left doable work behind, the next one starts right away (`chain`),
            up to `max_work_runs` a day; a run that changed nothing doesn't chain
- blocked : tasks that are blocked, waiting or scheduled never start a run (gtm/flow.py)
- work    : also every `work_every_hours` (0 = off) when the agent queue has something
- health  : every few hours gtm/health.py checks our live pages; a broken one becomes a fix task
- backup  : once a day gtm/backup.py copies the database outside the repo
- email   : gtm/notify.py emails the owner what needs them, at `notify.json` times
- reels   : every `reels.every_hours` (8) in active hours, a reels run (Editor) makes short vertical videos
            (gtm-reels skill); they land on the Posts tab and are published like posts (daily mix, post switch).
- posts   : every `every_hours` (3) while the PC is on, a posts run (Designer) makes a few posts across products
            (gtm/posts.py, state/posts.json); scheduled posts are published every minute. Posts runs live in
            their own lane: they never block or replace a work run.
- budget  : every run spends the owner's Claude plan (gtm/budget.py). When Claude says a limit is reached, every
            start waits until its reset and then carries on by itself; scheduled runs also yield while the owner
            is busy in Claude and keep to the agents' weekly share. A reply still wakes an agent (only a reached
            limit stops it). Each job runs on its own model (gtm/t3.py `models`, `schedule set --model`).

Config: state/schedule.json (defaults below). Memory of what already ran: state/schedule-state.json.
Runs go through trigger.trigger(), so the same webhook, cooldown and "already running" guards apply.
"""
from __future__ import annotations

import datetime as dt
import json
import threading

from . import db, trigger
from .db import GtmError

CONFIG = db.STATE / "schedule.json"
STATE = db.STATE / "schedule-state.json"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULTS = {
    "enabled": True,
    "wake_on_reply": True,
    "watch": "07:30",
    "daily": "08:30",
    "weekly": {"day": "mon", "time": "09:00"},
    "work_every_hours": 0,
    "work_times": ["11:00", "15:00", "19:00"],
    "autopilot": True,
    "chain": True,
    "max_work_runs": 6,
    "active_hours": ["08:00", "22:00"],
}
RETRY_MIN = 30  # after a failed scheduled request, wait this long before trying the same job again
GAP_MIN = 10    # minimum minutes between two scheduled starts (an agent takes a while to register its run)
WAKE_DEBOUNCE_S = 20
WAKE_GAP_MIN = 2
TICK_S = 15

_lock = threading.Lock()
_budget_err = {"msg": ""}
_poke: dict = {}  # {"at": datetime, "why": str, "retry_at": datetime | None}


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def config() -> dict:
    cfg = {**DEFAULTS, **_read(CONFIG, {})}
    cfg["weekly"] = {**DEFAULTS["weekly"], **(cfg.get("weekly") or {})}
    return cfg


MODEL_ALIASES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}


def _set_models(cfg: dict, models: dict) -> None:
    """{job: model}: "opus", "sonnet", "haiku", a full claude-… id, or "default" to drop the override."""
    cur = dict(cfg.get("models") or {})
    for job, model in models.items():
        if job not in trigger.JOBS:
            raise GtmError(f"model: job must be one of: {', '.join(trigger.JOBS)}")
        model = MODEL_ALIASES.get(str(model).strip().lower(), str(model).strip())
        if model in ("", "default"):
            cur.pop(job, None)
        elif not model.startswith("claude-"):
            raise GtmError(f"model must be opus, sonnet, haiku, default or a claude-… id, got {model!r}")
        else:
            cur[job] = model
    if cur:
        cfg["models"] = cur
    else:
        cfg.pop("models", None)


def set_config(**changes) -> dict:
    cfg = _read(CONFIG, {})
    models = changes.pop("models", None)
    cfg.update({k: v for k, v in changes.items() if v is not None})
    if models:
        _set_models(cfg, models)
    merged = {**DEFAULTS, **cfg}
    merged["weekly"] = {**DEFAULTS["weekly"], **(merged.get("weekly") or {})}
    for t in (merged["daily"], merged["watch"], merged["weekly"]["time"], *merged["active_hours"], *merged["work_times"]):
        _hm(t)
    if merged["weekly"]["day"] not in DAYS:
        raise GtmError(f"weekly day must be one of: {', '.join(DAYS)}")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return config()


def _hm(s: str) -> dt.time:
    try:
        h, m = str(s).split(":")
        return dt.time(int(h), int(m))
    except (ValueError, TypeError):
        raise GtmError(f"time must be HH:MM, got {s!r}")


def _save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")


def _any_running() -> bool:
    return any(trigger.running(j) for j in trigger.JOBS if j not in trigger.SIDE_LANES)


def _gtm_runs(n: int) -> list[dict]:
    """Runs of the main lane (posts runs have their own)."""
    return [r for r in db.runs(n) if r["job"] not in trigger.SIDE_LANES]


def _has_work(autopilot: bool = False) -> bool:
    """Something an agent can move right now (blocked, waiting and scheduled tasks don't count)."""
    from . import flow
    return flow.has_work(autopilot)


def _signature(cfg: dict) -> str:
    from . import flow
    return flow.signature(bool(cfg.get("autopilot")))


def _chain(now: dt.datetime, cfg: dict, st: dict) -> int | None:
    """The id of the work run to follow up right away, or None. A run chains when it finished fine, left
    doable work behind, and changed something (else the next one would spin on the same items)."""
    if not (cfg.get("autopilot") and cfg.get("chain")):
        return None
    start, end = (_hm(t) for t in cfg["active_hours"])
    if not (start <= now.time() < end):
        return None
    runs = _gtm_runs(60)
    r = runs[0] if runs else None
    if not r or r["status"] != "ok" or r["task"] or not r["finishedAt"]:
        return None
    if st.get("chained_after") == r["id"]:
        return None
    if now - dt.datetime.fromisoformat(r["finishedAt"]) > dt.timedelta(minutes=45):
        return None  # only right after a run; an old run waits for the next slot
    today = now.date().isoformat()
    started = sum(1 for x in runs if x["job"] == "work" and not x["task"] and x["startedAt"][:10] == today)
    stuck = r["job"] == "work" and _signature(cfg) == st.get("work_sig")  # a daily or watch run just made the work
    if started >= int(cfg.get("max_work_runs") or 0) or stuck or not _has_work(autopilot=True):
        st["chained_after"] = r["id"]  # decided once per finished run
        _save_state(st)
        return None
    return r["id"]


def _work_slot(now: dt.datetime, cfg: dict) -> str | None:
    """The latest autopilot slot that has come today, e.g. "2026-11-22 15:00"."""
    passed = sorted(t for t in cfg.get("work_times") or [] if _hm(t) <= now.time())
    return f"{now.date().isoformat()} {passed[-1]}" if passed else None


def _open_alerts() -> bool:
    from . import team
    return bool(team.alerts("open", limit=1))


# ------------------------------------------------------------------ wake on reply

def poke(why: str) -> None:
    """The owner just did something an agent should react to."""
    with _lock:
        _poke.update(at=dt.datetime.now().astimezone(), why=why, retry_at=None)


def pending_wake() -> dict | None:
    with _lock:
        return {"at": _poke["at"].isoformat(timespec="seconds"), "why": _poke["why"]} if _poke.get("at") else None


def _wake(now: dt.datetime, st: dict) -> str | None:
    with _lock:
        p = dict(_poke)
    if not p.get("at") or not _allowed("work"):
        return None  # with the Builder off, the reply waits until it's back on
    runs = _gtm_runs(8)
    if any(dt.datetime.fromisoformat(r["startedAt"]) >= p["at"] for r in runs):  # a run started after it: it saw it
        with _lock:
            if _poke.get("at") == p["at"]:
                _poke.clear()
        return None
    if now - p["at"] < dt.timedelta(seconds=WAKE_DEBOUNCE_S) or (p.get("retry_at") and now < p["retry_at"]):
        return None
    last = st.get("last_trigger")
    if _any_running() or (last and now - dt.datetime.fromisoformat(last) < dt.timedelta(minutes=WAKE_GAP_MIN)):
        return None  # retried on a later tick, once the current run is over
    if _held("work", "wake"):
        return None  # a reached Claude limit: the reply wakes an agent once it resets
    try:
        trigger.trigger("work", actor="wake")
    except GtmError as e:
        with _lock:
            _poke["retry_at"] = now + dt.timedelta(minutes=5)
        if st.get("wake_failed_day") != now.date().isoformat():
            st["wake_failed_day"] = now.date().isoformat()
            _save_state(st)
            db.log("all", f"Couldn't wake an agent after your reply: {e}", actor="scheduler", action="run")
        _cant_start("reply", e)
        return None
    with _lock:
        if _poke.get("at") == p["at"]:
            _poke.clear()
    st["last_trigger"] = st["work"] = now.isoformat(timespec="seconds")
    st["work_sig"] = _signature(config())
    _save_state(st)
    return "work"


# ------------------------------------------------------------------ outages (PC off or asleep)

OUTAGE_MIN = 20  # a gap this long between two ticks means the PC (or the app) was off


def _missed(start: dt.datetime, end: dt.datetime, cfg: dict) -> dict:
    """Scheduled moments that fell inside an outage."""
    from . import notify
    a, b = (_hm(t) for t in cfg["active_hours"])
    runs = sorted({*cfg.get("work_times", []), cfg["daily"]})
    emails = notify.config().get("times") or [] if notify.config().get("enabled") else []
    out = {"runs": [], "emails": []}
    day = start.date()
    while day <= end.date():
        for kind, times in (("runs", runs), ("emails", emails)):
            for t in times:
                at = dt.datetime.combine(day, _hm(t), tzinfo=start.tzinfo)
                if start < at <= end and (kind == "emails" or a <= at.time() < b):
                    out[kind].append(at.strftime("%a %H:%M") if day != end.date() else t)
        day += dt.timedelta(days=1)
    return out


def _note_outage(now: dt.datetime, cfg: dict, st: dict) -> None:
    last = st.get("last_tick")
    st["last_tick"] = now.isoformat(timespec="seconds")
    if not last:
        return _save_state(st)
    gap_start = dt.datetime.fromisoformat(last)
    if now - gap_start < dt.timedelta(minutes=OUTAGE_MIN):
        return _save_state(st)
    m = _missed(gap_start, now, cfg)
    fmt = lambda x: x.strftime("%H:%M") if x.date() == now.date() else x.strftime("%a %H:%M")
    text = f"{fmt(gap_start)}–{now.strftime('%H:%M')}"
    item = {"from": gap_start.isoformat(timespec="seconds"), "to": now.isoformat(timespec="seconds"), "text": text,
            "missedRuns": m["runs"], "missedEmails": m["emails"]}
    st["outages"] = ([item] + (st.get("outages") or []))[:10]
    _save_state(st)
    if m["runs"] or m["emails"]:
        bits = []
        if m["runs"]:
            bits.append(f"missed {len(m['runs'])} run{'s' if len(m['runs']) != 1 else ''} ({', '.join(m['runs'])})")
        if m["emails"]:
            bits.append(f"{len(m['emails'])} reminder email{'s' if len(m['emails']) != 1 else ''}")
        db.log("all", f"PC was off {text}: {' and '.join(bits)}. Catching up now (one run, not one per slot).",
               actor="scheduler", action="outage")


def last_outage(since: str | None = None) -> dict | None:
    """The most recent outage that skipped something (after `since`, if given)."""
    for o in _read(STATE, {}).get("outages") or []:
        if (o.get("missedRuns") or o.get("missedEmails")) and (not since or o["to"] > since):
            return o
    return None


def _cant_start(job: str, err: Exception) -> None:
    """Email the owner when agents can't start (T3 closed, usually). Throttled in notify."""
    try:
        from . import notify
        notify.system_alert("start-failed", "MonkeyGTM: agents couldn't start",
                            f"The {job} run couldn't start: {err}" + chr(10) * 2 + "Most likely T3 Code isn't running. Open it: "
                            "MonkeyGTM retries every 30 minutes and will catch up on its own.")
    except Exception:
        pass


# ------------------------------------------------------------------ the schedule

def _allowed(job: str) -> bool:
    from . import control
    return control.job_allowed(job)[0]


def _held(job: str, actor: str = "scheduler") -> str | None:
    """Why the Claude budget keeps this run waiting (gtm/budget.py), or None. Waiting isn't failing: nothing is
    logged or emailed, and a missed slot catches up once the hold clears. Budget trouble never stops the schedule."""
    try:
        from . import budget
        return budget.hold(job, actor)
    except Exception:
        return None


def due(now: dt.datetime, cfg: dict, st: dict, alerts_open: bool = False, allowed=lambda job: True) -> str | None:
    """The one scheduled job to start now, or None. Jobs whose agents the owner switched off are skipped."""
    start, end = (_hm(t) for t in cfg["active_hours"])
    if not (start <= now.time() < end):
        return None
    today = now.date().isoformat()
    week = "%d-W%02d" % now.isocalendar()[:2]

    def retry_ok(job):
        err = st.get(f"{job}_failed_at")
        return not err or now - dt.datetime.fromisoformat(err) >= dt.timedelta(minutes=RETRY_MIN)

    w = cfg["weekly"]
    slot = now.date() - dt.timedelta(days=now.weekday()) + dt.timedelta(days=DAYS.index(w["day"]))
    if st.get("weekly") != week and (now.date() > slot or (now.date() == slot and now.time() >= _hm(w["time"]))) \
            and retry_ok("weekly") and allowed("weekly"):
        return "weekly"
    if st.get("daily") != today and now.time() >= _hm(cfg["daily"]) and retry_ok("daily") and allowed("daily"):
        return "daily"
    if alerts_open and st.get("watch") != today and retry_ok("watch") and allowed("watch"):
        return "watch"
    if not allowed("work"):
        return None
    slot = _work_slot(now, cfg)
    if slot and st.get("work_slot", "") < slot and retry_ok("work"):
        return "work"
    every = float(cfg.get("work_every_hours") or 0)
    last = st.get("work")
    if every > 0 and retry_ok("work") and (not last or now - dt.datetime.fromisoformat(last) >= dt.timedelta(hours=every)):
        return "work"
    return None


_publishing = threading.Event()


def _publish_posts() -> None:
    """Scheduled posts whose time has come go out (in the background: Buffer can take minutes)."""
    if _publishing.is_set():
        return
    _publishing.set()

    def go():
        try:
            from . import posts
            posts.publish_due()
        except Exception as e:
            db.log("all", f"Publishing posts failed: {e}", actor="scheduler", action="run")
        finally:
            _publishing.clear()
    threading.Thread(target=go, name="gtm-posts-publish", daemon=True).start()


def _posts_run(now: dt.datetime, st: dict) -> str | None:
    """Every few hours while the PC is on: a posts run, unless one is going or nothing needs making."""
    from . import posts
    pc = posts.config()
    if not pc.get("enabled") or trigger.running("posts") or not _allowed("posts"):
        return None
    last, failed = st.get("posts"), st.get("posts_failed_at")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=float(pc.get("every_hours") or 3)):
        return None
    if failed and now - dt.datetime.fromisoformat(failed) < dt.timedelta(minutes=RETRY_MIN):
        return None
    if not posts.plan()["picks"]:
        return None
    if _held("posts"):
        return None
    try:
        trigger.trigger("posts", actor="scheduler")
    except GtmError as e:
        st["posts_failed_at"] = now.isoformat(timespec="seconds")
        _save_state(st)
        if st.get("posts_failed_day") != now.date().isoformat():
            st["posts_failed_day"] = now.date().isoformat()
            _save_state(st)
            db.log("all", f"Posts run couldn't start: {e}", actor="scheduler", action="run")
        return None
    st["posts"] = now.isoformat(timespec="seconds")
    st.pop("posts_failed_at", None)
    _save_state(st)
    return "posts"


def _reels_run(now: dt.datetime, st: dict) -> str | None:
    """The Editor's lane: a reels run every `reels.every_hours` (8) during active hours, unless one is going."""
    from . import posts
    rc = posts.config()["reels"]
    if not rc.get("enabled") or trigger.running("reels") or not _allowed("reels"):
        return None
    last, failed = st.get("reels"), st.get("reels_failed_at")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=float(rc.get("every_hours") or 8)):
        return None
    if failed and now - dt.datetime.fromisoformat(failed) < dt.timedelta(minutes=RETRY_MIN):
        return None
    a, b = (_hm(t) for t in config()["active_hours"])
    if not a <= now.time() < b or not posts.reels_plan()["picks"]:
        return None
    if _held("reels"):
        return None
    try:
        trigger.trigger("reels", actor="scheduler")
    except GtmError as e:
        st["reels_failed_at"] = now.isoformat(timespec="seconds")
        _save_state(st)
        db.log("all", f"Reels run couldn't start: {e}", actor="scheduler", action="run")
        return None
    st["reels"] = now.isoformat(timespec="seconds")
    st.pop("reels_failed_at", None)
    _save_state(st)
    return "reels"


TRIAGE_EVERY_H = 3  # the Chaser's triage looks at new Your-move tasks at most this often


def _triage_run(now: dt.datetime, st: dict) -> str | None:
    """The Chaser's lane: when owner tasks nobody checked yet exist, a run checks whether an agent can do them."""
    from . import chaser, triage
    if not chaser.config().get("enabled") or trigger.running("triage") or not _allowed("triage"):
        return None
    a, b = (_hm(t) for t in config()["active_hours"])
    if not a <= now.time() < b or not triage.pending():
        return None
    last, failed = st.get("triage"), st.get("triage_failed_at")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=TRIAGE_EVERY_H):
        return None
    if failed and now - dt.datetime.fromisoformat(failed) < dt.timedelta(minutes=RETRY_MIN):
        return None
    if _held("triage"):
        return None
    try:
        trigger.trigger("triage", actor="scheduler")
    except GtmError as e:
        st["triage_failed_at"] = now.isoformat(timespec="seconds")
        _save_state(st)
        db.log("all", f"Triage run couldn't start: {e}", actor="scheduler", action="run")
        return None
    st["triage"] = now.isoformat(timespec="seconds")
    st.pop("triage_failed_at", None)
    _save_state(st)
    return "triage"


def _prospects_run(now: dt.datetime, st: dict) -> str | None:
    """The Connector's lane: new people for products whose pitch list is short (at most every `every_hours`),
    and, sooner, messages for people the owner approved and follow-ups that are due."""
    from . import crm
    cfg = crm.config()
    if not cfg.get("enabled") or trigger.running("prospects") or not _allowed("prospects"):
        return None
    pl = crm.plan()
    last, failed = st.get("prospects"), st.get("prospects_failed_at")
    since = now - dt.datetime.fromisoformat(last) if last else dt.timedelta(days=365)
    if failed and now - dt.datetime.fromisoformat(failed) < dt.timedelta(minutes=RETRY_MIN):
        return None
    a, b = (_hm(t) for t in config()["active_hours"])
    if not a <= now.time() < b:
        return None
    find = pl["picks"] and since >= dt.timedelta(hours=float(cfg.get("every_hours") or 24))
    write = (pl["draft"] or pl["followUps"]) and since >= dt.timedelta(minutes=20)
    if not (find or write):
        return None
    if _held("prospects"):
        return None
    try:
        trigger.trigger("prospects", actor="scheduler")
    except GtmError as e:
        st["prospects_failed_at"] = now.isoformat(timespec="seconds")
        _save_state(st)
        db.log("all", f"Prospects run couldn't start: {e}", actor="scheduler", action="run")
        return None
    st["prospects"] = now.isoformat(timespec="seconds")
    st.pop("prospects_failed_at", None)
    _save_state(st)
    return "prospects"


_reddit_busy = threading.Event()


def _reddit_upkeep(st: dict, now: dt.datetime) -> None:
    """Post owner-approved Reddit items the limits now allow, and re-read results every 2 h (background thread)."""
    if _reddit_busy.is_set():
        return
    last = st.get("reddit_refresh")
    do_refresh = not last or now - dt.datetime.fromisoformat(last) >= dt.timedelta(hours=2)
    if do_refresh:
        st["reddit_refresh"] = now.isoformat(timespec="seconds")
        _save_state(st)
    _reddit_busy.set()

    def go():
        try:
            from . import reddit
            reddit.drain_queue()
            if do_refresh:
                reddit.refresh()
        except Exception as e:  # Reddit trouble never stops the schedule
            db.log("all", f"Reddit upkeep failed: {e}", actor="scheduler", action="run")
        finally:
            _reddit_busy.clear()
    threading.Thread(target=go, name="gtm-reddit", daemon=True).start()


def _reddit_run(now: dt.datetime, st: dict) -> str | None:
    """The Community agent's lane: new drafts for products whose Reddit list is short, every `every_hours`."""
    from . import reddit
    cfg = reddit.config()
    if not cfg.get("enabled") or trigger.running("reddit") or not _allowed("reddit"):
        return None
    last, failed = st.get("reddit"), st.get("reddit_failed_at")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=float(cfg.get("every_hours") or 12)):
        return None
    if failed and now - dt.datetime.fromisoformat(failed) < dt.timedelta(minutes=RETRY_MIN):
        return None
    a, b = (_hm(t) for t in config()["active_hours"])
    if not a <= now.time() < b or not reddit.plan()["picks"]:
        return None
    if _held("reddit"):
        return None
    try:
        trigger.trigger("reddit", actor="scheduler")
    except GtmError as e:
        st["reddit_failed_at"] = now.isoformat(timespec="seconds")
        _save_state(st)
        db.log("all", f"Reddit run couldn't start: {e}", actor="scheduler", action="run")
        return None
    st["reddit"] = now.isoformat(timespec="seconds")
    st.pop("reddit_failed_at", None)
    _save_state(st)
    return "reddit"


def _morning_scan(now: dt.datetime, cfg: dict, st: dict) -> None:
    """Pull fresh numbers and look for big moves. Pure Python: costs no agent time."""
    if st.get("scan") == now.date().isoformat() or now.time() < _hm(cfg["watch"]):
        return
    from . import growth, team
    st["scan"] = now.date().isoformat()
    _save_state(st)
    try:
        growth.sync(actor="analyst")
    except Exception as e:  # a failing source is recorded per source; never stop the scan
        db.log("all", f"Morning sync failed: {e}", actor="analyst", action="data")
    team.scan()


def _merge_runs(now: dt.datetime, st: dict) -> None:
    for r in db.runs(50):  # runs started by hand (dashboard, CLI, T3) count too
        started = dt.datetime.fromisoformat(r["startedAt"])
        if r["job"] in ("daily", "watch") and started.date() == now.date():
            st[r["job"]] = now.date().isoformat()
        elif r["job"] == "weekly" and started.isocalendar()[:2] == now.isocalendar()[:2]:
            st["weekly"] = "%d-W%02d" % now.isocalendar()[:2]
        elif r["job"] == "work" and (not st.get("work") or r["startedAt"] > st["work"]):
            st["work"] = r["startedAt"]
        elif r["job"] in trigger.SIDE_LANES and (not st.get(r["job"]) or r["startedAt"] > st[r["job"]]):
            st[r["job"]] = r["startedAt"]


def tick(now: dt.datetime | None = None, scheduled: bool = True) -> str | None:
    cfg = config()
    if not cfg.get("enabled"):
        return None
    now = now or dt.datetime.now().astimezone()
    st = _read(STATE, {})
    if scheduled:
        _note_outage(now, cfg, st)
        _morning_scan(now, cfg, st)
        try:
            from . import notify
            notify.maybe_send(now)
        except Exception as e:  # an email problem never stops the schedule
            db.log("all", f"Reminder email failed: {e}", actor="scheduler", action="run")
        try:
            from . import chaser
            chaser.tick(now)
        except Exception as e:  # the Chaser never stops the schedule
            db.log("all", f"Chaser failed: {e}", actor="chaser", action="run")
        from . import backup, health
        backup.maybe(now)
        a, b = (_hm(t) for t in cfg["active_hours"])
        if a <= now.time() < b and health.due(now):
            try:
                health.check(now)
            except Exception as e:  # a check problem never stops the schedule
                db.log("all", f"Production check failed: {e}", actor="scheduler", action="run")
        try:
            from . import budget
            budget.maybe_scan(now)  # what Claude cost, from the transcripts (background thread, every 5 min)
            budget.settle(now)      # a limit whose reset has come: agents carry on
        except Exception as e:  # the budget never stops the schedule
            if str(e) != _budget_err["msg"]:
                _budget_err["msg"] = str(e)
                db.log("all", f"Claude budget check failed: {e}", actor="scheduler", action="run")
        from . import control
        if control.paused():  # nothing goes out and no run starts; read-only upkeep above keeps going
            return None
        _publish_posts()
        _reddit_upkeep(st, now)
    else:
        from . import control
        if control.paused():
            return None
    if not trigger.can_run():
        return None
    if scheduled:
        _merge_runs(now, st)
        if _triage_run(now, st):
            return "triage"
        if _posts_run(now, st):
            return "posts"
        if _prospects_run(now, st):
            return "prospects"
        if _reels_run(now, st):
            return "reels"
        if _reddit_run(now, st):
            return "reddit"
    if cfg.get("wake_on_reply") and (job := _wake(now, st)):
        return job
    if not scheduled:
        return None
    job = due(now, cfg, st, alerts_open=_open_alerts(), allowed=_allowed)
    after = None if job or not _allowed("work") else _chain(now, cfg, st)
    if after:
        job = "work"
    last = st.get("last_trigger")
    if not job or _any_running() or (last and now - dt.datetime.fromisoformat(last) < dt.timedelta(minutes=GAP_MIN)):
        return None
    if _held(job):
        return None  # the slot stays open and catches up once the hold clears
    slot = _work_slot(now, cfg)
    if job == "work" and not _has_work(autopilot=bool(cfg.get("autopilot"))):
        st["work"] = now.isoformat(timespec="seconds")  # nothing to do: check again next slot
        if slot:
            st["work_slot"] = slot
        _save_state(st)
        return None
    try:
        trigger.trigger(job, actor="scheduler")
    except GtmError as e:
        first_today = st.get(f"{job}_failed_day") != now.date().isoformat()
        st[f"{job}_failed_at"] = now.isoformat(timespec="seconds")
        st[f"{job}_failed_day"] = now.date().isoformat()
        _save_state(st)
        if first_today:  # tell the owner once a day, not every half hour
            db.log("all", f"Scheduled {job} run couldn't start: {e}", actor="scheduler", action="run")
        _cant_start(job, e)
        return None
    if job == "weekly":
        st["weekly"] = "%d-W%02d" % now.isocalendar()[:2]
    elif job in ("daily", "watch"):
        st[job] = now.date().isoformat()
    else:
        st["work"] = now.isoformat(timespec="seconds")
        st["work_sig"] = _signature(cfg)
        if after:
            st["chained_after"] = after
        if slot:
            st["work_slot"] = slot
    st["last_trigger"] = now.isoformat(timespec="seconds")
    st.pop(f"{job}_failed_at", None)
    _save_state(st)
    return job


def status() -> dict:
    from . import backup, health
    from . import control
    try:
        from . import budget
        spend = budget.status()
    except Exception:
        spend = None
    return {"config": config(), "state": _read(STATE, {}), "control": control.status(), "webhook": trigger.can_run(), "via": trigger.via(),
            "wake": pending_wake(), "health": health.status(), "backup": backup.last(), "budget": spend}


def start() -> threading.Thread:
    stop = threading.Event()

    def loop():
        n = 0
        while not stop.wait(TICK_S):
            n += 1
            try:
                if n % 4 == 0:  # once a minute: record runs whose T3 thread ended (even with the schedule off)
                    from . import t3
                    t3.follow()
                tick(scheduled=n % 4 == 0)  # wake checks every 15 s, the schedule every minute
            except Exception as e:  # never kill the server over the schedule
                try:
                    db.log("all", f"Scheduler error: {e}", actor="scheduler", action="run")
                except Exception:
                    pass

    t = threading.Thread(target=loop, name="gtm-scheduler", daemon=True)
    t.stop = stop  # type: ignore[attr-defined]
    t.start()
    return t
