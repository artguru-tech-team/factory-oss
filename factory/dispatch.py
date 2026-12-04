"""The signed dispatch route: a remote scheduler asks this host to run one of the factory's own jobs.

POST /dispatch   {"job": "<job id>", "run": "<caller's run id>", "poll": false}
  X-Factory-Timestamp: unix seconds
  X-Factory-Signature: v1=<hex HMAC-SHA256 of "<timestamp>.<body>" with the secret dispatch-signing-key>

A request names a job and never carries a command. The command is that job's own line in
deploy/crontab.txt, so it is wrapped in `factory job run` like a cron run: same records, same log, same
per-job lock. The route is off until the secret is set. It listens on 127.0.0.1 in a process of its own
and serves nothing else.

The answer is the run's state: 202 while the job runs (ask again with "poll": true), 200 with its exit
code when it ended, 423 when the job was already running. The same run id never starts a second process
while this server lives.
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cron, jobs, secrets, store
from .store import FactoryError

SECRET = "dispatch-signing-key"
MIN_KEY = 32          # characters: a shorter key leaves the route off
SKEW = 300            # seconds a request's timestamp may differ from this host's clock
MAX_BODY = 1024
HOLD = 4              # seconds a first request waits for the job to end before it answers 202
KEEP_RUNS = 1000      # run ids remembered, so a retried request attaches instead of starting again
SEEN_REL = "dispatch-seen.json"
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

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


def commands():
    """{job id: shell command} for every movable job with a live line in deploy/crontab.txt. A line
    commented out there (a job the owner has not switched on yet) cannot be run from here either."""
    return {job: command for job, _, command in cron.job_lines(cron.FILE.read_text())
            if job in jobs.MOVABLE}


def _first_use(signature, expires, now):
    """Remember a verified signature until its timestamp is too old to pass; False on a replay."""
    with store.lock():
        seen = {s: e for s, e in store.read(SEEN_REL, {}).items() if e >= now}
        if signature in seen:
            return False
        seen[signature] = expires
        store.write(SEEN_REL, seen)
    return True


def _process(key, command):
    """The process for this (job, run id): the one already started, else a new one when command is given."""
    with _guard:
        proc = _runs.get(key)
        if proc is None and command is not None:
            # a session of its own: a signal to this server never reaches a running job
            proc = _runs[key] = subprocess.Popen(
                ["/bin/sh", "-c", command], cwd=os.path.expanduser("~"), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ended = [k for k, p in _runs.items() if p.poll() is not None]  # poll() also reaps
            for k in ended[:max(0, len(_runs) - KEEP_RUNS)]:
                del _runs[k]
    return proc


def _run(job, run_id, poll, command):
    proc = _process((job, run_id), None if poll else command)
    if proc is None:  # a poll for a run this server never started, e.g. after a restart
        return 410, {"error": "unknown run"}
    try:
        code = proc.wait(timeout=0 if poll else HOLD)
    except subprocess.TimeoutExpired:
        return 202, {"job": job, "done": False}
    if code == jobs.BUSY:  # the lock was held: nothing ran, so this run id may try again
        with _guard:
            _runs.pop((job, run_id), None)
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
    if not _first_use(signature, int(timestamp) + SKEW, now):
        return 409, {"error": "replayed request"}
    try:
        request = json.loads(body)
        job, run_id, poll = request["job"], request["run"], request.get("poll", False)
        if not (isinstance(job, str) and isinstance(run_id, str) and RUN_ID.fullmatch(run_id)
                and isinstance(poll, bool)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return 400, {"error": "bad request"}
    command = commands().get(job)
    if command is None:
        return 404, {"error": "unknown job"}
    status, answer = _run(job, run_id, poll, command)
    if status != 202:
        sys.stderr.write(f"dispatch: {job} run {run_id}: {status}\n")
    return status, answer


class Handler(BaseHTTPRequestHandler):
    timeout = 10  # a client that sends less than its Content-Length cannot hold a thread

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


def serve(port=3048):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    state = "on" if _key() else f"off until `factory secret set {SECRET}` ({MIN_KEY} characters or more)"
    print(f"factory: serving dispatch http://127.0.0.1:{port}/dispatch ({state})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def status():
    """What the route would run now: {"on": bool, "jobs": [{"job", "cron"}]}."""
    return {"on": _key() is not None,
            "jobs": [{"job": job, "cron": when} for job, when, _ in cron.job_lines(cron.FILE.read_text())
                     if job in jobs.MOVABLE]}
