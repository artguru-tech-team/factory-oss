"""What can move right now, and what the owner should do first.

- Agents: a task counts as work only when nothing blocks it. Blocked, waiting and scheduled tasks don't
  start a run (the daily run re-checks them once a day).
- Owner: every item waiting on them is ranked by what it unblocks, its deadline and its size, so Home and
  the reminder email can lead with one thing.
"""
from __future__ import annotations

import datetime as dt
import re

from . import db

IDLE_LABELS = {"blocked", "waiting", "scheduled"}  # an agent can't move these now
CLOSED = ("done", "canceled")
KEY = re.compile(r"\b([A-Z][A-Z0-9]{0,5}-\d+)\b")  # task keys (ACM-7) and decision keys (D-024)
IDEAS_MIN = 5  # agent-doable ideas each active product should always have


def blocked_by(description: str) -> list[str]:
    """Task and decision keys named under the task's `## Blocked by` heading."""
    m = re.search(r"^##\s*Blocked by\s*$(.*?)(?=^##\s|\Z)", description or "", re.I | re.M | re.S)
    return list(dict.fromkeys(KEY.findall(m.group(1)))) if m else []


class Board:
    """One read of the tasks and decisions, with the blocking links between them."""

    def __init__(self):
        self.products = {p["id"]: p for p in db.products()}
        self.live = {pid for pid, p in self.products.items() if p["status"] != "parked"}
        self.tasks = db.tasks()
        self.decisions = db.decisions()
        self.by_key = {t["key"]: t for t in self.tasks}
        self.dec_by_key = {d["key"]: d for d in self.decisions}

    def is_open(self, key: str) -> bool:
        if key in self.by_key:
            return self.by_key[key]["status"] not in CLOSED
        if key in self.dec_by_key:
            return self.dec_by_key[key]["status"] == "open"
        return False  # unknown or long gone: doesn't block

    def blockers(self, task: dict) -> list[str]:
        """The keys still in this task's way."""
        return [k for k in blocked_by(task["description"]) if k != task["key"] and self.is_open(k)]

    def idle(self, task: dict) -> bool:
        """True when no agent can move this task right now."""
        labels = {x.lower() for x in task.get("labels") or []}
        if labels & {"waiting", "scheduled"}:
            return True
        named = blocked_by(task["description"])
        if named:  # the description says what it waits for: trust it over a stale label
            return bool(self.blockers(task))
        return "blocked" in labels

    def agent_tasks(self, *statuses: str) -> list[dict]:
        return [t for t in self.tasks if t["status"] in statuses and t["assignee"] == "agent"
                and t["productId"] in self.live and not self.idle(t)]

    def unblocks(self, key: str) -> list[str]:
        """Every open task that can't move until `key` is done (direct and through other tasks)."""
        out, todo = [], [key]
        while todo:
            k = todo.pop(0)
            for t in self.tasks:
                if t["status"] in CLOSED or t["key"] in out or t["key"] == key:
                    continue
                if k in blocked_by(t["description"]):
                    out.append(t["key"]); todo.append(t["key"])
        return out


def parked(board: Board | None = None) -> dict:
    """To do tasks nobody can move yet, by task id: the open keys in their way (`on`) and the day to look again
    (`until`). The board shows them apart, so To do only holds work an agent can start now."""
    b = board or Board()
    return {t["id"]: {"on": b.blockers(t), "until": t["dueDate"]} for t in b.tasks
            if t["status"] == "todo" and b.idle(t)}


# ------------------------------------------------------------------ the agents' side

def doable(autopilot: bool = False, board: Board | None = None) -> dict:
    """What an agent run could act on now: {chat, comments, decisions, tasks, ideas} (keys or ids)."""
    b = board or Board()
    q = db.queue()
    out = {"chat": [m["id"] for m in q["chat"]], "comments": [m["key"] for m in q["ownerComments"]],
           "decisions": [d["key"] for d in q["answeredDecisions"]],
           "tasks": [t["key"] for t in b.agent_tasks("todo")], "ideas": []}
    if autopilot:  # unfinished work and ideas the agents pick up on their own
        out["tasks"] += [t["key"] for t in b.agent_tasks("in_progress")]
        out["ideas"] = [t["key"] for t in b.agent_tasks("backlog")]
    return out


def has_work(autopilot: bool = False) -> bool:
    return any(doable(autopilot).values())


def signature(autopilot: bool = False) -> str:
    """Changes whenever the doable work changes: a run that leaves it identical made no progress."""
    d = doable(autopilot)
    return "|".join(f"{k}:{','.join(map(str, sorted(v, key=str)))}" for k, v in sorted(d.items()))


def ideas() -> list[dict]:
    """Per active product: how many agent-doable ideas are waiting, and how many are missing."""
    b = Board()
    out = []
    for pid in sorted(b.live):
        if b.products[pid]["status"] != "active":
            continue
        have = [t["key"] for t in b.agent_tasks("backlog") if t["productId"] == pid]
        out.append({"productId": pid, "have": len(have), "want": IDEAS_MIN, "missing": max(0, IDEAS_MIN - len(have)),
                    "keys": have, "goal": bool(b.products[pid]["goal"]["metric"] and b.products[pid]["goal"]["target"])})
    return out


# ------------------------------------------------------------------ the owner's side

def _minutes(task: dict) -> int:
    m = re.search(r"##\s*To do\s*\(~?\s*(\d+)\s*min", task.get("description") or "", re.I)
    return int(m.group(1)) if m else 5


def _first_step(task: dict) -> str:
    for line in (task.get("description") or "").splitlines():
        m = re.match(r"\s*[-*]\s+\[ \]\s+(.*)", line)
        if m:
            return re.sub(r"[*`]", "", m.group(1)).strip()
    return ""


def _days(iso: str | None, today: dt.date) -> int | None:
    try:
        return (dt.date.fromisoformat((iso or "")[:10]) - today).days
    except ValueError:
        return None


# Something is down (a checkout, a site): it goes first on the owner's list and the Chaser pushes it at once.
URGENT_RE = re.compile(r"\b(?:outage|offline|unreachable|(?:is|are|went|goes|site|checkout|store|server|payments?|login)\s+down)\b", re.I)


def is_urgent(title: str, labels) -> bool:
    return bool({"urgent", "down"} & set(labels or [])) or bool(URGENT_RE.search(title or ""))


def owner_items(board: Board | None = None) -> list[dict]:
    """Everything waiting on the owner, the one to start with first. Each item says what it unblocks."""
    b = board or Board()
    today = dt.date.today()
    names = {pid: p["name"] for pid, p in b.products.items()}
    items = []
    for d in b.decisions:
        if d["status"] == "open":
            reco = next((o["label"] for o in d["options"] if o["key"] == d["reco"]), "")
            items.append({"kind": "Decide", "uid": f"d{d['id']}", "key": d["key"], "title": d["title"],
                          "productId": d["productId"], "min": 1, "hint": f"Agents suggest: {reco}" if reco else "",
                          "priority": 0, "due": None, "at": d["createdAt"], "waitsOn": []})
    for t in b.tasks:
        if t["status"] in ("owner", "review"):
            do = t["status"] == "owner"
            items.append({"kind": "Do" if do else "Approve", "uid": f"t{t['id']}", "key": t["key"], "title": t["title"],
                          "productId": t["productId"], "min": _minutes(t) if do else 2,
                          "hint": _first_step(t) if do else "Look, then Approve or send back",
                          "priority": t["priority"], "due": t["dueDate"], "at": t["updatedAt"],
                          "waitsOn": b.blockers(t) if do else [], "urgent": is_urgent(t["title"], t.get("labels"))})
    for i in items:
        i["product"] = names.get(i["productId"], "All")
        i["unblocks"] = b.unblocks(i["key"])
        left = _days(i["due"], today)
        age = -(_days(i["at"], today) or 0)
        score = 100 * len(i["unblocks"])
        if left is not None:
            score += 120 if left < 0 else 80 if left <= 2 else 30 if left <= 7 else 0
        score += {1: 40, 2: 20}.get(i["priority"], 0)
        score += {"Decide": 10, "Approve": 5}.get(i["kind"], 0)
        score += max(0, 10 - i["min"]) + min(age, 14)
        i["urgent"] = bool(i.get("urgent"))
        if i["urgent"]:
            score += 500  # something is down: before anything that merely unblocks
        if i["waitsOn"]:
            score -= 1000  # can't be done yet: it goes last
        i["score"] = score
        bits = ["Urgent: something is down"] if i["urgent"] else []
        if i["waitsOn"]:
            bits.append(f"Waits on {', '.join(i['waitsOn'])}")
        if i["unblocks"]:
            bits.append(f"Unblocks {', '.join(i['unblocks'][:3])}" + (f" +{len(i['unblocks']) - 3}" if len(i["unblocks"]) > 3 else ""))
        if left is not None and left <= 7:
            bits.append("overdue" if left < 0 else "due today" if left == 0 else "due tomorrow" if left == 1 else f"due in {left} days")
        g = b.products.get(i["productId"], {}).get("goal") or {}
        if i["unblocks"] and g.get("metric") and g.get("target"):
            bits.append(f"on the way to {i['product']}'s goal")
        i["why"] = " · ".join(bits)
    items.sort(key=lambda i: (-i["score"], i["at"]))
    return items
