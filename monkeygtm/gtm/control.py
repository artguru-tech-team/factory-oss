"""The owner's brakes on the agents.

- pause   : every agent stops. No run starts (schedule, wake on reply, the Run buttons), scheduled posts and
            approved Reddit items wait, and runs already going stop at their next `run step` (the CLI refuses it
            and tells the agent to put its work back and finish). Optional end time: the pause lifts by itself.
- agents  : switch one agent off (and on). A job whose agents are all off doesn't start; a shared run (the
            daily run is Scout + Strategist + Reporter) skips the part of an agent that is off.
- stop    : end one run that is going now. It's marked "Stopped by you" and the agent's next step is refused.

Read-only upkeep keeps going while paused: data sync, the Analyst's scan, production checks, backups, emails.
State: state/control.json. Contract: docs/api.md.
"""
from __future__ import annotations

import datetime as dt
import json

from . import db
from .db import AGENTS, GtmError

FILE = db.STATE / "control.json"
STOPPED = "Stopped by you"
# Who works in each job. A job starts only if at least one of them is switched on.
JOB_AGENTS = {"daily": ["scout", "strategist", "reporter"], "weekly": ["analyst", "reporter"], "watch": ["analyst"],
              "work": ["builder"], "posts": ["designer", "copywriter"], "reels": ["editor", "copywriter"],
              "reddit": ["community"], "prospects": ["connector"], "triage": ["chaser"]}


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _read() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return {}


def _write(st: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")


def _expired(until: str | None) -> bool:
    return bool(until) and dt.datetime.fromisoformat(until) <= _now()


def _settle() -> dict:
    """Lift pauses whose end time has passed (and say so once)."""
    st = _read()
    changed = False
    p = st.get("pause")
    if p and _expired(p.get("until")):
        st.pop("pause")
        changed = True
        db.log("all", "Agents back to work: the pause ended", actor="owner", action="paused")
    for aid, a in list((st.get("off") or {}).items()):
        if _expired(a.get("until")):
            st["off"].pop(aid)
            changed = True
            db.log("all", f"{AGENTS[aid]['name'] if aid in AGENTS else aid} back on: the pause ended", actor="owner",
                   action="paused")
    if changed:
        _write(st)
    return st


def status() -> dict:
    st = _settle()
    p = st.get("pause")
    return {"paused": bool(p), "since": p.get("since") if p else None, "until": p.get("until") if p else None,
            "note": p.get("note", "") if p else "",
            "off": {k: {"since": v.get("since"), "until": v.get("until")} for k, v in (st.get("off") or {}).items()}}


def paused() -> bool:
    return status()["paused"]


def agent_on(agent: str) -> bool:
    return agent not in status()["off"]


def _until(minutes: float | None = None, until: str | None = None) -> str | None:
    if until:
        try:
            t = dt.datetime.fromisoformat(until)
        except ValueError:
            raise GtmError("until must be an ISO date-time, e.g. 2026-12-07T08:00")
        if t.tzinfo is None:
            t = t.astimezone()
        if t <= _now():
            raise GtmError("until must be in the future")
        return t.isoformat(timespec="minutes")
    if minutes:
        return (_now() + dt.timedelta(minutes=float(minutes))).isoformat(timespec="minutes")
    return None


def _fmt(until: str | None) -> str:
    if not until:
        return "until you resume them"
    t = dt.datetime.fromisoformat(until)
    return f"until {t.strftime('%H:%M') if t.date() == _now().date() else t.strftime('%a %H:%M')}"


def pause(minutes: float | None = None, until: str | None = None, note: str = "", actor: str = "owner") -> dict:
    end = _until(minutes, until)
    st = _read()
    st["pause"] = {"since": _now().isoformat(timespec="seconds"), "until": end, "note": (note or "").strip()[:200]}
    _write(st)
    live = [r for r in db.runs(20) if r["status"] == "running"]
    db.log("all", f"Agents paused {_fmt(end)}" + (f" ({len(live)} run{'s' if len(live) != 1 else ''} stop at their next step)"
                                                  if live else ""), actor=actor, action="paused")
    return status()


def resume(actor: str = "owner") -> dict:
    st = _read()
    if st.pop("pause", None) is not None:
        _write(st)
        db.log("all", "Agents back to work", actor=actor, action="paused")
        from . import scheduler
        scheduler.poke("resume")  # catch up on replies and approvals that came in while paused
    return status()


def set_agent(agent: str, on: bool, minutes: float | None = None, until: str | None = None, actor: str = "owner") -> dict:
    agent = (agent or "").lower()
    if agent not in AGENTS:
        raise GtmError(f"agent must be one of: {', '.join(AGENTS)}")
    st = _read()
    off = st.setdefault("off", {})
    name = AGENTS[agent]["name"]
    if on:
        if off.pop(agent, None) is not None:
            _write(st)
            db.log("all", f"{name} switched back on", actor=actor, action="paused")
    else:
        end = _until(minutes, until)
        off[agent] = {"since": _now().isoformat(timespec="seconds"), "until": end}
        _write(st)
        db.log("all", f"{name} switched off {_fmt(end)}", actor=actor, action="paused")
    return status()


def job_allowed(job: str, task_agent: str = "") -> tuple[bool, str]:
    """May a run of this job start now? (False, why) when paused or its agents are off."""
    s = status()
    if s["paused"]:
        return False, f"agents are paused {_fmt(s['until'])}; resume them first"
    if task_agent:
        if task_agent in s["off"]:
            return False, f"{AGENTS[task_agent]['name']} is switched off"
        return True, ""
    crew = JOB_AGENTS.get(job, [])
    if crew and all(a in s["off"] for a in crew):
        names = " and ".join(AGENTS[a]["name"] for a in crew)
        return False, f"{names} {'is' if len(crew) == 1 else 'are'} switched off"
    return True, ""


def off_for(job: str) -> list[str]:
    """Agents of this job the owner switched off (the run skips their part)."""
    off = status()["off"]
    return [a for a in JOB_AGENTS.get(job, []) if a in off]


STOP_HOW = ("Stop now: don't merge, deploy, publish or send anything more. Put every task you moved to in_progress back "
            "to todo (`bin/gtm task move KEY todo`) with a one-line comment on where you stopped, then end your turn "
            "with a 1-line summary.")


def check_step(run: dict, agent: str = "") -> None:
    """Called on every `run step`: the brake that reaches runs already going."""
    if run["status"] != "running" and (run.get("summary") or "").startswith(STOPPED):
        raise GtmError(f"STOPPED: the owner stopped run {run['id']}. {STOP_HOW}", 409)
    s = status()
    if s["paused"]:
        if run["status"] == "running":
            db.run_finish(run["id"], "failed", f"{STOPPED}: agents paused")
        raise GtmError(f"PAUSED: the owner paused every agent {_fmt(s['until'])}. {STOP_HOW}", 409)
    if agent and agent in s["off"]:
        raise GtmError(f"OFF: the owner switched {AGENTS[agent]['name']} off. Skip {AGENTS[agent]['name']}'s part of this "
                       "run; carry on with the other agents' parts, or finish the run if nothing is left.", 409)


def stop_run(rid, actor: str = "owner") -> dict:
    r = db.run_get(rid)
    if r["status"] != "running":
        raise GtmError(f"run {r['id']} isn't running", 409)
    out = db.run_finish(r["id"], "failed", STOPPED)
    if r["task"]:  # a one-ticket run: the ticket goes back to To do, so nothing hangs in progress
        try:
            if db.task_get(r["task"])["status"] == "in_progress":
                db.task_update(r["task"], actor=actor, status="todo")
        except GtmError:
            pass
    what = r["task"] or f"{r['job']} run"
    db.log("all", f"You stopped {what} (run #{r['id']}); the agent stops at its next step", actor=actor, action="paused",
           entity=r["task"] or None)
    return out
