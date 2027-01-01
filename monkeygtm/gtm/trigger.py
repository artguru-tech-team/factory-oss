"""Start an agent run: a new T3 thread through the `t3` CLI (gtm/t3.py), or, when that isn't
installed, the T3 webhook task.

The webhook URL is a secret: stored in state/secrets/webhook (git-ignored), never
printed in full, never sent to the browser.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.request

from . import db, t3
from .db import GtmError

JOBS = ("work", "daily", "weekly", "watch", "posts", "prospects", "reddit", "reels", "triage")
SIDE_LANES = ("posts", "prospects", "reddit", "reels", "triage")  # run beside the main lane, never block it
SECRET = db.STATE / "secrets" / "webhook"
REQUESTS = db.STATE / "run-requests.json"  # FIFO of requested jobs; the agent pops one with `gtm run next`
_last: dict[str, float] = {}
COOLDOWN = 60  # seconds between two requests for the same job


def webhook_url() -> str | None:
    try:
        url = SECRET.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return url if url.startswith("https://") else None


def masked() -> str:
    url = webhook_url()
    if not url:
        return "not set"
    host = url.split("/")[2]
    return f"https://{host}/…{url[-4:]}"


def set_url(url: str) -> None:
    url = url.strip()
    if not url.startswith("https://"):
        raise GtmError("the webhook URL must start with https://")
    SECRET.parent.mkdir(parents=True, exist_ok=True)
    SECRET.write_text(url + "\n", encoding="utf-8")


def clear() -> None:
    SECRET.unlink(missing_ok=True)


def _requests() -> list[dict]:
    try:
        return json.loads(REQUESTS.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []


def _save_requests(items: list[dict]) -> None:
    REQUESTS.parent.mkdir(parents=True, exist_ok=True)
    REQUESTS.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


def next_job() -> str:
    """Pop the oldest requested job (T3 doesn't pass the webhook body to the agent). Default: work."""
    items = _requests()
    cutoff = (dt.datetime.now().astimezone() - dt.timedelta(hours=6)).isoformat(timespec="seconds")
    items = [i for i in items if i.get("at", "") >= cutoff and i.get("job") in JOBS]
    job = items.pop(0)["job"] if items else "work"
    _save_requests(items)
    return job


def can_run() -> bool:
    return t3.available() or webhook_url() is not None


def via() -> str | None:
    return "t3" if t3.available() else "webhook" if webhook_url() else None


def _recent_running(hours: int = 2) -> list[dict]:
    cutoff = (dt.datetime.now().astimezone() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    return [r for r in db.runs(30) if r["status"] == "running" and r["startedAt"] >= cutoff]


def running(job: str) -> dict | None:
    """A run of this job (not a single-ticket run) that started less than 2 hours ago and hasn't finished."""
    return next((r for r in _recent_running() if r["job"] == job and not r["task"]), None)


MAX_TICKET_RUNS = 3


def _launch(job: str, actor: str, task: dict | None) -> dict:
    model = t3.model_for(job, task)
    t = t3.start(t3.title(job, task), t3.prompt(job, actor, task), model=model)
    lead = (task or {}).get("agent") or ""
    run = db.run_start(job, agent=lead, thread=t["threadId"], task=task["key"] if task else "", actor=actor, model=model)
    if task and task["status"] in ("backlog", "todo"):
        db.task_update(task["key"], actor=actor, status="in_progress")
    try:
        info = t3.show(t["threadId"])
        if info["link"]:
            db.run_thread_update(run["id"], state=info["status"], url=info["link"])
    except (GtmError, ValueError, OSError):
        pass
    return db.run_get(run["id"])


def trigger(job: str, actor: str = "owner", task=None) -> dict:
    """Start a run. With `task` (a key or id), the run does that one ticket and nothing else."""
    if job not in JOBS:
        raise GtmError(f"job must be one of: {', '.join(JOBS)}")
    where = {"owner": "from the dashboard", "scheduler": "by the schedule",
             "wake": "because you replied"}.get(actor, "from the CLI")
    from . import control
    tk = db.task_get(task) if task is not None else None
    ok, why = control.job_allowed(job, (tk or {}).get("agent") or ("builder" if tk else ""))
    if not ok:
        raise GtmError(f"Not started: {why}", 409)
    from . import budget
    wait = budget.hold("work" if tk is not None else job, actor)  # a reached Claude limit stops every start
    if wait:
        raise GtmError(f"Not started: {wait}", 409)
    if tk is not None:
        if tk["assignee"] != "agent":
            raise GtmError(f"{tk['key']} is yours (Your move), not an agent's", 409)
        if tk["status"] in ("done", "canceled", "review", "owner"):
            raise GtmError(f"{tk['key']} is {tk['status']}: nothing for an agent to run", 409)
        live = _recent_running(6)
        if any(r["task"] == tk["key"] for r in live):
            raise GtmError(f"{tk['key']} is already running in T3", 409)
        if sum(1 for r in live if r["task"]) >= MAX_TICKET_RUNS:
            raise GtmError(f"{MAX_TICKET_RUNS} tickets are already running; wait for one to finish", 409)
        if not t3.available():
            raise GtmError("running one ticket needs the t3 command (T3 Code's CLI)", 409)
        run = _launch("work", actor, tk)
        db.log(tk["productId"], f"{tk['key']} started in T3 {where}", actor=actor, action="run", entity=tk["key"])
        return {"ok": True, "job": "work", "task": tk["key"], "run": run, "via": "t3"}
    if running(job):
        raise GtmError(f"a {job} run is already in progress", 409)
    now = time.monotonic()
    if now - _last.get(job, -COOLDOWN) < COOLDOWN:
        raise GtmError(f"a {job} run was just requested; wait a minute", 409)
    if t3.available():
        run = _launch(job, actor, None)
        _last[job] = now
        db.log("all", f"{job.title()} run started in T3 {where}", actor=actor, action="run")
        return {"ok": True, "job": job, "run": run, "via": "t3"}
    url = webhook_url()
    if not url:
        raise GtmError("can't start agents: install T3 Code's `t3` command, or run `gtm webhook set`", 409)
    queued = _requests() + [{"job": job, "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}]
    _save_requests(queued)
    req = urllib.request.Request(url, data=json.dumps({"job": job}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "monkeygtm"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
        _save_requests(queued[:-1])  # the run won't start: don't leave its request behind
        if isinstance(e, urllib.error.HTTPError):
            raise GtmError(f"T3 refused the run request (HTTP {e.code})", 502)
        raise GtmError(f"couldn't reach T3 ({getattr(e, 'reason', e)}); is T3 Connect on?", 502)
    _last[job] = now
    db.log("all", f"{job.title()} run requested {where}", actor=actor, action="run")
    return {"ok": True, "job": job, "status": status, "via": "webhook"}
