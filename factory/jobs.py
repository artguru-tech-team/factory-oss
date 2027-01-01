"""Scheduled-job run records: what a wrapped cron job did, kept in the factory state.

`factory job run <name> [--every N] [--grace M] -- <command...>` records the start, runs the
command, records the end and its exit code, and passes the exit code through. The supervisor
reads the records and raises a finding when a job with a window misses it (no end for
`every + grace` minutes) or fails FAILS_MAX times in a row. See docs/COMMANDS.md "Supervisor".

jobs.json is telemetry, never a gate: an unreadable file is reset (one line on stderr), so a
broken record file never stops the jobs it measures; the records rebuild as jobs run."""
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import timedelta

from . import config, release, store
from .secrets import get_secret, list_secrets

REL = "jobs.json"
FAILS_MAX = 3  # consecutive failed runs that make the supervisor raise a finding
BUSY = 75  # EX_TEMPFAIL: the job was already running, so this run started nothing
# The jobs a remote scheduler may run (dispatch.py). A fixed list: a new cron line is not remotely
# runnable until it is named here. Only these take a per-job lock. The watchdogs and @reboot lines
# stay on cron, because they restart the services (the dispatch route too), and an overlapping or
# hung watchdog run must never hold back the next one.
MOVABLE = frozenset("""
    gtm-batch autopilot build chatscan comms-relay digest fixlane-collect fixlane-run fixlane-triage implement merges-apply
    inbox-sweep inbox-tidy merges-ask notify phone-digest pm-fill pm-fit pm-memo relay release release-2 release-self release-self-2 retro retro-apply roadmap-publish suggest-digest
    supervise supervise-stuck support support-outputs support-weekly sweep uptime-escalate""".split())


def moved():
    """The jobs switched to the remote scheduler (config dispatch.moved). `cron sync` leaves their lines
    out of the crontab, and the dispatch route starts no other job."""
    value = config.get("dispatch.moved")
    if value is None:
        return set()
    if not isinstance(value, list) or not all(isinstance(j, str) for j in value):
        raise store.FactoryError("config dispatch.moved must be a list of job ids")
    return MOVABLE & set(value)


def switch(name, on):
    """Move one job to the remote scheduler (on) or back to cron (off), in the config history."""
    if name not in MOVABLE:
        raise store.FactoryError(f"job {name!r} cannot move: only {', '.join(sorted(MOVABLE))}")
    moved()  # a value that is not a list is refused, never rewritten
    config.update("dispatch.moved", lambda cur: sorted(set(cur or []) | {name} if on else set(cur or []) - {name}))


def load():
    """jobs.json as {name: record}, never raising: a damaged file reads as empty and is rebuilt."""
    try:
        with open(store.path(REL), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"factory: {REL} could not be read ({e}); starting it fresh", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) and all(isinstance(k, str) for k in data) else {}


def is_silenced(rec):
    """True when a job record has silencing enabled."""
    return isinstance(rec, dict) and bool(rec.get("silenced"))


def silenced_why(rec):
    """Reason string when a job record is silenced, else None."""
    if not is_silenced(rec):
        return None
    why = rec.get("silenced_why")
    return why.strip() if isinstance(why, str) and why.strip() else None


def silenced_at(rec):
    """ISO timestamp when a job record was silenced, else None."""
    if not is_silenced(rec):
        return None
    at = rec.get("silenced_at")
    return at.strip() if isinstance(at, str) and at.strip() else None


def silence(name, why=None, off=False, now=None):
    """Silence a job so the supervisor raises no finding for it, or clear silence with off=True."""
    store.check_id(name, "job")
    if off and why is not None:
        raise store.FactoryError("use --why or --off, not both")
    if not off and (not isinstance(why, str) or not why.strip()):
        raise store.FactoryError("--why is required when silencing a job")
    with store.lock():
        recs = load()
        if off:
            rec = recs.get(name)
            if rec is None:
                return {"silenced": False}
            rec.pop("silenced", None)
            rec.pop("silenced_why", None)
            rec.pop("silenced_at", None)
            if not rec:
                recs.pop(name, None)
            store.write(REL, recs)
            return {**rec, "silenced": False}
        rec = recs.setdefault(name, {})
        rec["silenced"] = True
        rec["silenced_why"] = why.strip()
        rec["silenced_at"] = store.now_iso() if now is None else store.iso(now)
        store.write(REL, recs)
        return dict(rec)


def record(name, every=None, grace=None, now=None):
    """Write the start of one run: the window it is expected in, and when it began."""
    now = store.now_iso() if now is None else store.iso(now)
    with store.lock():
        recs = load()
        prev = recs.get(name, {})
        entry = {"every": every, "grace": grace if grace is not None else every, "started": now,
                 "ended": prev.get("ended"), "exit": prev.get("exit"),
                 "fails": prev.get("fails") if isinstance(prev.get("fails"), int) else 0,
                 "runs": prev.get("runs") if isinstance(prev.get("runs"), int) else 0}
        if is_silenced(prev):
            entry["silenced"] = True
            if silenced_why(prev):
                entry["silenced_why"] = silenced_why(prev)
            if prev.get("silenced_at"):
                entry["silenced_at"] = prev["silenced_at"]
        recs[name] = entry
        store.write(REL, recs)


def finish(name, code, now=None):
    """Write the end of one run: when it ended, its exit code, and the failure streak."""
    now = store.now_iso() if now is None else store.iso(now)
    with store.lock():
        recs = load()
        rec = recs.setdefault(name, {})
        ok = code == 0
        fails = rec.get("fails") if isinstance(rec.get("fails"), int) else 0
        rec.update(ended=now, exit=code, fails=0 if ok else fails + 1,
                   runs=(rec.get("runs") if isinstance(rec.get("runs"), int) else 0) + 1)
        store.write(REL, recs)


def window(rec):
    """Minutes an end is expected in (every + grace, grace defaulting to every), or None when the
    job has no schedule. One place for the supervisor check and the snapshot to agree on."""
    every = rec.get("every")
    if not isinstance(every, int) or every <= 0:
        return None
    grace = rec.get("grace")
    return every + (grace if isinstance(grace, int) and grace >= 0 else every)


def _http_get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        resp.read()


def _kuma_url():
    """config uptime.url stripped, or "" when unset or not a string."""
    url = config.get("uptime.url")
    return url.strip().rstrip("/") if isinstance(url, str) else ""


def heartbeat(name, code, ms, fetch=None):
    """Tell the job's Uptime Kuma Push monitor the job ran: status=up, msg ok or "exit N", ping=ms.

    A liveness signal only: a push that stops arriving (dead cron, host or CLI) is what Kuma
    alerts on. Failed runs stay the supervisor's call (3 in a row), so one bad run pages nobody.
    Never raises and never changes the job's exit code, even on Ctrl-C during the ping (the
    job already ended and was recorded, so a hand-run job reports its own code, not 130). Any
    error prints at most one line: a secret's own message (it names the fix, never the value),
    else only the error type, since the URL holds the token. `fetch` (url, timeout=5) is for tests."""
    try:
        _heartbeat(name, code, ms, fetch or _http_get)
    except (Exception, KeyboardInterrupt) as e:  # the job already ended and was recorded: keep its code
        try:
            why = e if isinstance(e, store.FactoryError) else type(e).__name__
            print(f"factory: job {name}: uptime kuma heartbeat failed ({why})", file=sys.stderr)
        except Exception:  # stderr closed or gone: stay silent
            pass


def _token(name):
    """The job's push token, None when unset; raises FactoryError when set but unreadable."""
    return get_secret(f"uptime-push-{name}") if f"uptime-push-{name}" in list_secrets() else None


def _heartbeat(name, code, ms, fetch):
    url = _kuma_url()
    token = _token(name) if url else None
    if not token:
        return  # not configured: nothing to ping
    msg = "ok" if code == 0 else f"exit {code}"
    fetch(f"{url}/api/push/{urllib.parse.quote(token, safe='')}?"
          + urllib.parse.urlencode({"status": "up", "msg": msg, "ping": int(ms)}), timeout=5)


def skipped(name, now=None):
    """A run that found its job already running. It records nothing, unless the running one started
    longer ago than its window: that is a hung job holding the lock, and each skipped run then counts as
    a failure, so the supervisor files the "3 in a row" finding instead of the job stopping quietly."""
    now = release._now_utc() if now is None else now
    with store.lock():
        recs = load()
        rec = recs.get(name)
        if not isinstance(rec, dict):
            return
        win = window(rec)
        started = release._try_parse_utc(rec["started"]) if isinstance(rec.get("started"), str) else None
        if win is None or started is None or now - started <= timedelta(minutes=win):
            return
        fails = rec.get("fails") if isinstance(rec.get("fails"), int) else 0
        rec.update(exit=BUSY, fails=fails + 1)
        store.write(REL, recs)


def run(name, argv, every=None, grace=None, now=None):
    """Run one job and return its exit code. A MOVABLE job holds its own lock while it runs, so cron
    and the dispatch route never run it twice at once; a run that finds it held returns BUSY."""
    if name not in MOVABLE:
        return _run(name, argv, every, grace, now)
    # the lock file is not inherited by the command (Python opens it close-on-exec)
    with store.lock(f"job-{name}.lock", wait=False) as got:
        if got:
            return _run(name, argv, every, grace, now)
    print(f"factory: job {name}: already running, skipped", file=sys.stderr)
    skipped(name, now)
    return BUSY


def _run(name, argv, every, grace, now):
    """Record the start, run argv (no shell), record the end, return the command's exit code."""
    record(name, every=every, grace=grace, now=now)
    started = time.monotonic()
    try:
        code = subprocess.run(argv).returncode
    except OSError as e:  # the command itself could not start: that is a failed run
        print(f"factory: job {name}: {e}", file=sys.stderr)
        code = 127
    if code < 0:  # killed by a signal: report it the way a shell does (137 for SIGKILL), not -9
        code = 128 - code
    if code == BUSY and name in MOVABLE:  # BUSY means "nothing ran": a command's own 75 is a failure
        print(f"factory: job {name}: the command exited {BUSY}, recorded as 1", file=sys.stderr)
        code = 1
    finish(name, code, now=now)
    heartbeat(name, code, int((time.monotonic() - started) * 1000))
    return code


def snapshot(now, recs=None):
    """The runs the dashboard shows: one row per recorded job, `late` when it missed its window."""
    def push_on(name):  # "on" only when a ping would really go out; nothing here fails the snapshot
        try:
            return bool(_kuma_url()) and _token(name) is not None
        except (OSError, ValueError, store.FactoryError):  # ValueError: a secret that is not UTF-8
            return False
    out = []
    source = load() if recs is None else recs
    for name, rec in sorted((source or {}).items()):
        if not isinstance(rec, dict):
            continue
        ended = release._try_parse_utc(rec["ended"]) if isinstance(rec.get("ended"), str) else None
        win = window(rec)
        fails = rec.get("fails", 0)
        out.append({"name": name, "every": rec.get("every") if isinstance(rec.get("every"), int) else None,
                    "window": win,
                    "ended": rec.get("ended"), "exit": rec.get("exit"),
                    "fails": fails, "runs": rec.get("runs", 0),
                    "heartbeat": push_on(name),
                    "late": win is not None and (ended is None or now - ended > timedelta(minutes=win)),
                    "failing": isinstance(fails, int) and fails >= FAILS_MAX,
                    "silenced": is_silenced(rec),
                    "silenced_why": silenced_why(rec),
                    "silenced_at": silenced_at(rec)})
    return out
