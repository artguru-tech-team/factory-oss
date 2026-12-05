"""The signed dispatch route: a remote scheduler asks this host to run one of the factory's own jobs.

POST /dispatch   {"job": "<job id>", "run": "<caller's run id>", "poll": false}
  X-Factory-Timestamp: unix seconds
  X-Factory-Signature: v1=<hex HMAC-SHA256 of "<timestamp>.<body>" with the secret dispatch-signing-key>

A request names a job and never carries a command. The command is that job's own line in
deploy/crontab.txt, so it is wrapped in `factory job run` like a cron run: same records, same log, same
per-job lock. The route is off until the secret is set. It listens on 127.0.0.1 in a process of its own
and serves nothing else.

The answer is the run's state: 202 while the job runs (ask again with "poll": true), 200 with its exit
code when it ended, 423 when the job was already running. A run id starts a process at most once: after
a restart of this server its result is gone, and it answers 410 instead of running the job again.

A job starts only after the owner moved it (`factory dispatch move <job>`): that switches it on here,
creates its schedule at the remote scheduler (trigger.dev, scheduler/ in this repo) and removes its
cron line. `factory dispatch back <job>` is the rollback.
"""
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config, cron, jobs, secrets, store
from .store import FactoryError
from .suggest_look import _OPENER  # refuses redirects, so a key or a signed request never follows one

SECRET = "dispatch-signing-key"
MIN_KEY = 32          # characters: a shorter key leaves the route off
SKEW = 300            # seconds a request's timestamp may differ from this host's clock
MAX_BODY = 1024
HOLD = 4              # seconds a first request waits for the job to end before it answers 202
KEEP_RUNS = 1000      # ended processes remembered, so a retried request can read the result
RUN_MEMORY = 86400    # seconds a started run id is kept on disk, far past the scheduler's retries
DEADLINE = 15         # seconds one connection may last, however slowly it sends
MAX_CONNECTIONS = 32  # connections handled at once; one more is closed unread
SEEN_REL = "dispatch-seen.json"
STARTED_REL = "dispatch-runs.json"
SCHEDULES_REL = "dispatch-schedules.json"  # {job: [cron, timezone]} as last written to the scheduler
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

TRIGGER_API = "https://api.trigger.dev"
TRIGGER_KEY = "trigger-secret-key"   # the scheduler project's own secret key, used to write schedules
TASK = "factory-job"                 # the one task in scheduler/; a schedule's externalId names the job
ON_CRON = "job is still on cron"     # scheduler/src/dispatch.ts matches this text

_runs = {}            # (job, run id) -> the process this server started for it
_guard = threading.Lock()


def _key():
    """The signing key, or None (unset, unreadable or too short), which turns the route off."""
    try:
        key = secrets.get_secret(SECRET)
    except (FactoryError, OSError, ValueError):  # ValueError: a secret file that is not UTF-8
        return None
    return key.encode("utf-8") if len(key) >= MIN_KEY else None


def sign(key, timestamp, body):
    mac = hmac.new(key, timestamp.encode("ascii") + b"." + body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def _lines():
    """{job id: (cron schedule, shell command)} for every movable job with a live line in
    deploy/crontab.txt. A line commented out there (a job the owner has not switched on yet) cannot be
    run or moved from here either."""
    return {job: (when, command) for job, when, command in cron.job_lines(cron.FILE.read_text())
            if job in jobs.MOVABLE}


def _first_use(rel, token, expires, now):
    """Remember a token in the state file `rel` until it expires; False when it is already there."""
    with store.lock():
        seen = {t: e for t, e in store.read(rel, {}).items() if e >= now}
        if token in seen:
            return False
        seen[token] = expires
        store.write(rel, seen)
    return True


def _forget(rel, token):
    with store.lock():
        seen = store.read(rel, {})
        if seen.pop(token, None) is not None:
            store.write(rel, seen)


def _spawn(command):
    # a session of its own: a signal to this server never reaches a running job
    return subprocess.Popen(["/bin/sh", "-c", command], cwd=os.path.expanduser("~"), start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _start(job, run_id, command):
    """(process, None) for this run id, started now or earlier by this server, else (None, answer)."""
    with _guard:
        proc = _runs.get((job, run_id))
        if proc is not None:
            return proc, None
        if command is None:  # a poll for a run this server never started, e.g. after a restart
            return None, (410, {"error": "unknown run"})
        # one process per job: the job's lock would refuse a second one, but only after it had started
        if any(name == job and p.poll() is None for (name, _), p in _runs.items()):
            return None, (423, {"error": "already running"})
        now, token = time.time(), f"{job} {run_id}"
        if not _first_use(STARTED_REL, token, now + RUN_MEMORY, now):  # started before a restart
            return None, (410, {"error": "unknown run"})
        try:
            proc = _runs[(job, run_id)] = _spawn(command)
        except OSError:
            _forget(STARTED_REL, token)
            raise
        ended = [k for k, p in _runs.items() if p.poll() is not None]  # poll() also reaps
        for k in ended[:max(0, len(_runs) - KEEP_RUNS)]:
            del _runs[k]
    return proc, None


def _run(job, run_id, poll, command):
    proc, refusal = _start(job, run_id, None if poll else command)
    if proc is None:
        if refusal[0] == 423:
            jobs.skipped(job)  # nothing started to record it, and a hung run must still count as failing
        return refusal
    try:
        code = proc.wait(timeout=0 if poll else HOLD)
    except subprocess.TimeoutExpired:
        return 202, {"job": job, "done": False}
    if code == jobs.BUSY:  # cron held the job's lock: nothing ran, so this run id may try again
        with _guard:
            _runs.pop((job, run_id), None)
            _forget(STARTED_REL, f"{job} {run_id}")
        return 423, {"error": "already running"}
    return 200, {"job": job, "done": True, "exit": 128 - code if code < 0 else code}


def handle(headers, body, now=None):
    """(status, answer) for one POST /dispatch. Nothing in the body is read before the signature holds."""
    key = _key()
    if key is None:
        return 503, {"error": "dispatch is off"}
    now = time.time() if now is None else now
    timestamp = headers.get("X-Factory-Timestamp") or ""
    signature = headers.get("X-Factory-Signature") or ""
    fresh = (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 12
             and abs(now - int(timestamp)) <= SKEW)
    if not fresh or not hmac.compare_digest(sign(key, timestamp, body).encode(), signature.encode()):
        return 401, {"error": "unauthorized"}
    if not _first_use(SEEN_REL, signature, int(timestamp) + SKEW, now):
        return 409, {"error": "replayed request"}
    try:
        request = json.loads(body)
        job, run_id, poll = request["job"], request["run"], request.get("poll", False)
        if not (isinstance(job, str) and isinstance(run_id, str) and RUN_ID.fullmatch(run_id)
                and isinstance(poll, bool)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return 400, {"error": "bad request"}
    line = _lines().get(job)
    if line is None:
        return 404, {"error": "unknown job"}
    if not poll and job not in jobs.moved():  # a poll only reads a run, so it still works after a rollback
        return 403, {"error": ON_CRON}
    status, answer = _run(job, run_id, poll, line[1])
    if status != 202:
        sys.stderr.write(f"dispatch: {job} run {run_id}: {status}\n")
    return status, answer


def _cut(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:  # already closed
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 10  # one read; setup() bounds the whole connection

    def setup(self):
        super().setup()
        self.deadline = threading.Timer(DEADLINE, _cut, [self.connection])
        self.deadline.daemon = True
        self.deadline.start()

    def finish(self):
        self.deadline.cancel()
        super().finish()

    def version_string(self):
        return "factory"

    def log_message(self, fmt, *args):
        pass

    def _reply(self, status, answer):
        body = json.dumps(answer).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            length = self.headers.get("Content-Length") or ""
            if self.path != "/dispatch":
                status, answer = 404, {"error": "not found"}
            elif not (length.isascii() and length.isdigit() and len(length) <= 6
                      and 0 < int(length) <= MAX_BODY):
                status, answer = 413, {"error": "body too large or empty"}
            else:
                status, answer = handle(self.headers, self.rfile.read(int(length)))
        except Exception as e:  # the type only: a message could hold request text
            sys.stderr.write(f"dispatch: {type(e).__name__}\n")
            status, answer = 500, {"error": "internal error"}
        self._reply(status, answer)


class Server(ThreadingHTTPServer):
    """At most MAX_CONNECTIONS threads, so strangers cannot use up this user's process slots."""

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*args)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:  # no thread started, so none will give the slot back
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def serve(port=3048):
    server = Server(("127.0.0.1", port), Handler)
    state = "on" if _key() else f"off until `factory secret set {SECRET}` ({MIN_KEY} characters or more)"
    print(f"factory: serving dispatch http://127.0.0.1:{port}/dispatch ({state})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def status():
    """What the route may run and where each job is scheduled: {"on", "jobs": [{"job", "cron", "at"}]}."""
    moved = jobs.moved()
    return {"on": _key() is not None,
            "jobs": [{"job": job, "cron": when, "at": "trigger.dev" if job in moved else "cron"}
                     for job, (when, _) in _lines().items()]}


def timezone():
    """The IANA zone the schedules are written in: the host's, as cron reads them."""
    zone = config.get("dispatch.timezone")
    if isinstance(zone, str) and zone.strip():
        return zone.strip()
    target = os.path.realpath("/etc/localtime")
    if "/zoneinfo/" not in target:
        raise FactoryError("cannot tell the host's timezone: factory config set dispatch.timezone <IANA name>")
    return target.split("/zoneinfo/", 1)[1]


def _http(method, url, headers, body=None):
    """(status, parsed JSON or {}) of one request; FactoryError naming only the host when none came back."""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"User-Agent": "factory-dispatch", "Content-Type": "application/json",
                                          **headers})
    try:
        try:
            with _OPENER.open(req, timeout=20) as res:
                status, raw = res.status, res.read()
        except urllib.error.HTTPError as e:
            with e:
                status, raw = e.code, e.read()
    except (OSError, ValueError, http.client.HTTPException) as e:  # the last: a cut or garbled answer
        raise FactoryError(f"no answer from {urllib.parse.urlparse(url).netloc} ({type(e).__name__})")
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


def _api(method, path, body=None):
    """One call to the scheduler's management API."""
    status, answer = _http(method, TRIGGER_API + path, {"Authorization": f"Bearer {secrets.get_secret(TRIGGER_KEY)}"},
                           None if body is None else json.dumps(body).encode("utf-8"))
    if status >= 300:
        raise FactoryError(f"the scheduler answered {status} for {method} {path.split('?')[0]}")
    return answer


def _dedup(job):
    return f"{TASK}-{job}"


def _create_schedule(job, when):
    """Create or update (the deduplication key) the job's schedule; the seconds a plan may still delay
    a run by, else None."""
    # window "0m": trigger.dev would otherwise start each run at a time spread over the next hour
    answer = _api("POST", "/api/v1/schedules", {"task": TASK, "cron": when, "timezone": timezone(), "window": "0m",
                                                "externalId": job, "deduplicationKey": _dedup(job)})
    with store.lock():
        store.write(SCHEDULES_REL, {**store.read(SCHEDULES_REL, {}), job: [when, timezone()]})
    policy = answer.get("appliedSchedulePolicy")
    return policy.get("minimumWindowSeconds") if isinstance(policy, dict) else None


def _delete_schedule(job):
    """Delete this job's schedule; the number deleted."""
    _forget(SCHEDULES_REL, job)  # never trust the record of a schedule we are removing
    found, page, pages = [], 1, 1
    while page <= pages:
        answer = _api("GET", f"/api/v1/schedules?page={page}&perPage=100")
        try:
            found += [s["id"] for s in answer.get("data", []) if s.get("deduplicationKey") == _dedup(job)]
            pages = int(answer.get("pagination", {}).get("totalPages", 1))
        except (AttributeError, KeyError, TypeError, ValueError):
            raise FactoryError("the scheduler's list of schedules has a shape this code does not know")
        page += 1
    for schedule in found:
        _api("DELETE", f"/api/v1/schedules/{urllib.parse.quote(schedule, safe='')}")
    return len(found)


# move, back and refresh run one at a time: a release's refresh must not rewrite a schedule `back` just deleted
@store.lock("dispatch.lock")
def refresh():
    """Rewrite the schedule of each moved job whose cron line or timezone changed since it was written
    (`factory cron sync`, so every release, calls this). One line per job rewritten or left behind."""
    moved, lines = jobs.moved(), []
    for job, (when, _) in _lines().items():
        if job not in moved:
            continue
        try:
            if store.read(SCHEDULES_REL, {}).get(job) == [when, timezone()]:
                continue
            _create_schedule(job, when)
            lines.append(f"schedule: {job} now runs at {when}")
        except FactoryError as e:  # the job keeps running on its old timing: say so, never fail the sync
            lines.append(f"warning: the schedule for {job} still has its old timing ({e})")
    return lines


def _probe(job):
    """Prove the public route accepts this host's signature before a job depends on it: a signed poll of
    a run that does not exist starts nothing and must answer 410."""
    key = _key()
    if key is None:
        raise FactoryError(f"the route is off: set the secret {SECRET} ({MIN_KEY} characters or more)")
    base = config.get("dispatch.url")
    if not isinstance(base, str) or not base.startswith(("https://", "http://127.0.0.1:")):
        raise FactoryError("set the route's public address: factory config set dispatch.url https://<host>")
    body = json.dumps({"job": job, "run": f"probe-{time.time_ns()}", "poll": True}).encode("utf-8")
    stamp = str(int(time.time()))
    status, _ = _http("POST", base.rstrip("/") + "/dispatch",
                      {"X-Factory-Timestamp": stamp, "X-Factory-Signature": sign(key, stamp, body)}, body)
    if status != 410:
        raise FactoryError(f"the route at dispatch.url answered {status} to a signed probe, not 410: "
                           "is `factory dispatch serve` running there with the same secret?")


@store.lock("dispatch.lock")
def move(job):
    """Hand one job to the remote scheduler: switch it on, create its schedule, remove its cron line.
    Nothing stays changed when a step fails."""
    when = _lines().get(job, (None,))[0]
    if when is None:
        raise FactoryError(f"job {job!r} has no live line in deploy/crontab.txt that the route may run")
    if job in cron.paused_jobs():
        raise FactoryError(f"job {job!r} is paused by hand in the installed crontab: moving it would start it again; "
                           "uncomment its line first")
    secrets.get_secret(TRIGGER_KEY)
    _probe(job)
    was = job in jobs.moved()
    jobs.switch(job, True)
    try:
        delay = _create_schedule(job, when)
        changes = cron.sync()
    except BaseException:
        if not was:
            jobs.switch(job, False)
            try:
                _delete_schedule(job)
            except FactoryError as e:  # the route refuses the job now, so a left schedule runs nothing
                sys.stderr.write(f"factory: the schedule for {job} may be left behind: {e}\n")
        raise
    warning = None
    if delay:
        warning = (f"the plan delays each run by up to {delay // 60} minutes (never past the next one); "
                   f"`factory dispatch back {job}` if the job cannot wait that long")
    return {"job": job, "at": "trigger.dev", "cron": when, "timezone": timezone(), "crontab": changes,
            "warning": warning}


@store.lock("dispatch.lock")
def back(job):
    """Rollback: refuse the job on the route, put its cron line back, then delete its schedule. The
    scheduler being down never blocks the first two. If the crontab cannot be written, the job stays
    moved, so it is never left running nowhere."""
    was = job in jobs.moved()
    jobs.switch(job, False)
    try:
        changes = cron.sync()
    except BaseException:
        if was:
            jobs.switch(job, True)
        raise
    result = {"job": job, "at": "cron", "crontab": changes, "schedulesDeleted": None, "warning": None}
    try:
        result["schedulesDeleted"] = _delete_schedule(job)
    except FactoryError as e:
        result["warning"] = (f"the job is back on cron, but its schedule was not deleted ({e}); the route "
                             f"refuses it meanwhile. Run `factory dispatch back {job}` again later")
    return result
