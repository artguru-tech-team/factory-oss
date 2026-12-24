"""The Chaser's triage: does each "Your move" task really need the owner?

A triage run (gtm-triage skill, `--by chaser`, its own lane like posts) looks at every owner task nobody checked
yet and asks: can an agent do it end to end with what we have (Composio tools, an API with a stored token, the
a site's WordPress MCP, the T3 browser on public pages, a script)? Then it records one verdict per task:

- agent  : an agent can do it. The task goes to that agent (To do, label `chaser-moved`) with how to do it.
           Owner's rule (2026-12-09): the owner already meant to do this action, so a moved task is their OK for
           exactly that action on our own accounts; never for money, messages to people, posting as the owner,
           the owner's passwords, or legal claims.
- unlock : an agent could do it after one small owner step (connect an account, grant a scope, a token). The
           task goes to the agent, blocked by the small owner task (`## Blocked by KEY`), which is what gets pushed.
- owner  : it really needs the owner. It stays, label `owner-checked`, with the reason in a comment. Only these
           (and unlock steps) are what the Chaser pushes.

State: state/triage.json (verdicts, for the Chaser's messages and the dashboard). Contract: docs/api.md.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from . import db
from .db import AGENTS, GtmError

FILE = db.STATE / "triage.json"
VERDICTS = ("agent", "unlock", "owner")
CHECKED = "owner-checked"
MOVED = "chaser-moved"
PUSH_UNCHECKED_AFTER_H = 24  # an owner task nobody could check yet is pushed anyway after this long


def _read() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return {}


def _write(st: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")


def _labels(t: dict) -> list[str]:
    return [x for x in (t.get("labels") or [])]


def checked(t: dict) -> bool:
    return CHECKED in {x.lower() for x in _labels(t)}


def pending() -> list[dict]:
    """Owner tasks on live products that the Chaser hasn't checked yet."""
    live = {p["id"] for p in db.products() if p["status"] != "parked"}
    return [t for t in db.tasks(status="owner") if t["productId"] in live and not checked(t)]


def pushable(t: dict, now: dt.datetime | None = None) -> bool:
    """May the Chaser push this owner task? Checked ones yes; unchecked ones only once they've waited a day."""
    if checked(t):
        return True
    now = now or dt.datetime.now().astimezone()
    try:
        at = dt.datetime.fromisoformat(t["updatedAt"])
    except (TypeError, ValueError):
        return True
    return now - at >= dt.timedelta(hours=PUSH_UNCHECKED_AFTER_H)


def plan() -> dict:
    tasks = pending()
    return {"check": [{"key": t["key"], "productId": t["productId"], "title": t["title"], "updatedAt": t["updatedAt"]}
                      for t in tasks],
            "recent": recent(7)}


def _section(desc: str, heading: str, body: str) -> str:
    """Replace (or add) a `## heading` section in a task description."""
    pat = re.compile(rf"^##\s*{re.escape(heading)}\s*$.*?(?=^##\s|\Z)", re.I | re.M | re.S)
    block = f"## {heading}\n{body.strip()}\n\n"
    return pat.sub(block, desc, count=1) if pat.search(desc or "") else (desc or "").rstrip() + "\n\n" + block


def verdict(key: str, kind: str, why: str, how: str = "", agent: str = "builder", unlock: str = "",
            by: str = "chaser") -> dict:
    kind = (kind or "").lower()
    if kind not in VERDICTS:
        raise GtmError(f"verdict must be one of: {', '.join(VERDICTS)}")
    why = " ".join((why or "").split())
    if not why:
        raise GtmError("say why (one line the owner can trust)")
    t = db.task_get(key)
    if t["status"] != "owner":
        raise GtmError(f"{t['key']} isn't a Your-move task (it's {t['status']})", 409)
    labels = [x for x in _labels(t) if x not in (CHECKED, MOVED)]
    if kind in ("agent", "unlock"):
        agent = (agent or "builder").lower()
        if agent not in AGENTS or agent == "chaser":
            raise GtmError("agent must be one of the working agents (builder, analyst, designer, …)")
        how = (how or "").strip()
        if not how:
            raise GtmError("say how the agent does it (tool slugs, API, steps)")
        desc = _section(t["description"], "How an agent does it (Chaser)", how)
        if kind == "unlock":
            u = db.task_get(unlock) if unlock else None
            if not u or u["status"] != "owner":
                raise GtmError("unlock needs --unlock KEY: the small owner task (status owner) that unblocks it", 409)
            desc = _section(desc, "Blocked by", f"- {u['key']} ({u['title']})")
        db.task_update(t["key"], actor=by, description=desc, assignee="agent", agent=agent, status="todo",
                       labels=labels + [MOVED])
        note = (f"Chaser: an agent can do this, so I moved it to {AGENTS[agent]['name']}. {why}\n\nHow: {how}"
                if kind == "agent" else
                f"Chaser: {AGENTS[agent]['name']} does this once you do {u['key']} ({u['title']}). {why}\n\nHow: {how}")
        if kind == "unlock" and CHECKED not in u["labels"]:
            db.task_update(u["key"], actor=by, labels=_labels(u) + [CHECKED])
    else:
        db.task_update(t["key"], actor=by, labels=labels + [CHECKED])
        note = f"Chaser checked: this really needs you. {why}"
    db.comment_add("task", t["key"], note, author=by)
    st = _read()
    st[t["key"]] = {"verdict": kind, "why": why, "agent": agent if kind != "owner" else "", "unlock": unlock.upper(),
                    "title": t["title"], "productId": t["productId"],
                    "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    _write(st)
    db.log(t["productId"], f"Chaser: {t['key']} " + {"agent": f"moved to {agent}", "unlock": f"moved to {agent} after "
           f"{unlock.upper()}", "owner": "really needs you"}[kind], actor=by, action="updated", entity=t["key"])
    return {"key": t["key"], **st[t["key"]]}


def recent(days: int = 7, since: str | None = None) -> list[dict]:
    cut = since or (dt.datetime.now().astimezone() - dt.timedelta(days=days)).isoformat(timespec="seconds")
    return sorted(({"key": k, **v} for k, v in _read().items() if v.get("at", "") > cut), key=lambda x: x["at"])


def summary() -> dict:
    week = recent(7)
    return {"pending": len(pending()), "movedThisWeek": sum(1 for v in week if v["verdict"] != "owner"),
            "keptThisWeek": sum(1 for v in week if v["verdict"] == "owner"), "recent": week[-8:]}
