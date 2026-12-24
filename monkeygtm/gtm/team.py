"""The agent team: live steps while a run works, memory (learnings), chat with the owner, and alerts
the Analyst raises when the numbers move. Contract: docs/api.md.
"""
from __future__ import annotations

import datetime as dt

from . import growth
from .db import AGENTS, GtmError, _check, _log, _need_product, connect, now, tx

LEARNING_KINDS = ("win", "flop", "pref", "fact")
ALERT_STATUSES = ("open", "done", "dismissed")


# ------------------------------------------------------------------ live steps

def _step(r) -> dict:
    return {"id": r["id"], "runId": r["run_id"], "agent": r["agent"], "text": r["text"], "entityKey": r["entity_key"],
            "createdAt": r["created_at"]}


def run_step(run_id, text: str, agent: str = "", entity: str = "") -> dict:
    """What an agent is doing right now. Shown live on the dashboard."""
    text = " ".join((text or "").split())[:200]
    if not text:
        raise GtmError("step text is empty")
    agent = agent.lower() if agent and agent.lower() in AGENTS else ""
    from . import control, db
    control.check_step(db.run_get(run_id), agent)  # the owner's brakes: pause, an agent switched off, a stopped run
    with tx() as c:
        r = c.execute("SELECT * FROM runs WHERE id=?", (int(run_id),)).fetchone()
        if r["status"] != "running":
            raise GtmError(f"run {run_id} already finished", 409)
        t = now()
        cur = c.execute("INSERT INTO run_steps(run_id,agent,text,entity_key,created_at) VALUES (?,?,?,?,?)",
                        (r["id"], agent, text, (entity or "").upper(), t))
        c.execute("UPDATE runs SET step=?, step_at=?, agent=CASE WHEN ?<>'' THEN ? ELSE agent END WHERE id=?",
                  (text, t, agent, agent, r["id"]))
        return _step(c.execute("SELECT * FROM run_steps WHERE id=?", (cur.lastrowid,)).fetchone())


def steps(limit: int = 60, run_id=None) -> list[dict]:
    with connect() as c:
        if run_id:
            q = c.execute("SELECT * FROM run_steps WHERE run_id=? ORDER BY id DESC LIMIT ?", (int(run_id), limit))
        else:
            q = c.execute("SELECT * FROM run_steps ORDER BY id DESC LIMIT ?", (limit,))
        return [_step(r) for r in q]


def roster() -> list[dict]:
    """Each agent with what it's doing now and when it last did something."""
    with connect() as c:
        running = c.execute("SELECT * FROM runs WHERE status='running' AND started_at>=? ORDER BY id DESC",
                            ((dt.datetime.now().astimezone() - dt.timedelta(hours=2)).isoformat(timespec="seconds"),)).fetchall()
        out = []
        for aid, a in AGENTS.items():
            last = c.execute("SELECT text, created_at FROM activity WHERE actor=? ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
            week = c.execute("SELECT COUNT(*) FROM activity WHERE actor=? AND created_at>=?",
                             (aid, (dt.datetime.now().astimezone() - dt.timedelta(days=7)).isoformat(timespec="seconds"))).fetchone()[0]
            tasks = c.execute("SELECT COUNT(*) FROM tasks WHERE agent=? AND status IN ('todo','in_progress')", (aid,)).fetchone()[0]
            run = next((r for r in running if r["agent"] == aid), None)
            out.append({"id": aid, **a, "working": bool(run), "step": run["step"] if run else "",
                        "runId": run["id"] if run else None, "lastActiveAt": last["created_at"] if last else None,
                        "lastAction": last["text"] if last else "", "actionsThisWeek": week, "openTasks": tasks})
        return out


# ------------------------------------------------------------------ memory

def _learning(r) -> dict:
    return {"id": r["id"], "productId": r["product_id"], "kind": r["kind"], "text": r["text"], "source": r["source"],
            "author": r["author"], "createdAt": r["created_at"]}


def learn(product_id: str, text: str, kind: str = "fact", source: str = "", author: str = "owner") -> dict:
    _check(kind, LEARNING_KINDS, "kind")
    text = (text or "").strip()
    if not text:
        raise GtmError("learning text is empty")
    with tx() as c:
        _need_product(c, product_id or "all", allow_all=True)
        cur = c.execute("INSERT INTO learnings(product_id,kind,text,source,author,created_at) VALUES (?,?,?,?,?,?)",
                        (product_id or "all", kind, text[:1000], (source or "").strip(), author or "owner", now()))
        _log(c, product_id or "all", "", None, "", author, "learn", f"Learned ({kind}): {text[:140]}")
        return _learning(c.execute("SELECT * FROM learnings WHERE id=?", (cur.lastrowid,)).fetchone())


def learnings(product_id: str | None = None) -> list[dict]:
    """A product's learnings plus the ones for every product ('all')."""
    with connect() as c:
        if product_id and product_id != "all":
            q = c.execute("SELECT * FROM learnings WHERE product_id IN (?, 'all') ORDER BY id DESC", (product_id,))
        else:
            q = c.execute("SELECT * FROM learnings ORDER BY id DESC")
        return [_learning(r) for r in q]


def unlearn(lid, author: str = "owner") -> dict:
    with tx() as c:
        r = c.execute("SELECT * FROM learnings WHERE id=?", (int(lid),)).fetchone()
        if not r:
            raise GtmError(f"no learning {lid}", 404)
        c.execute("DELETE FROM learnings WHERE id=?", (r["id"],))
        _log(c, r["product_id"], "", None, "", author, "learn", f"Forgot: {r['text'][:140]}")
        return {"ok": True}


# ------------------------------------------------------------------ chat

def _message(r) -> dict:
    return {"id": r["id"], "author": r["author"], "body": r["body"], "createdAt": r["created_at"]}


def say(body: str, author: str = "owner") -> dict:
    body = (body or "").strip()
    if not body:
        raise GtmError("message is empty")
    author = (author or "owner").lower()
    if author != "owner" and author not in AGENTS:
        raise GtmError(f"author must be owner or one of: {', '.join(AGENTS)}")
    with tx() as c:
        cur = c.execute("INSERT INTO messages(author,body,created_at) VALUES (?,?,?)", (author, body[:8000], now()))
        if author != "owner":
            _log(c, "all", "", None, "", author, "chat", f"Replied in Chat: {body[:140]}")
        return _message(c.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone())


def messages(limit: int = 80) -> list[dict]:
    with connect() as c:
        return [_message(r) for r in reversed(c.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall())]


def unanswered() -> list[dict]:
    """The owner's messages after the last agent reply."""
    with connect() as c:
        last = c.execute("SELECT MAX(id) FROM messages WHERE author<>'owner'").fetchone()[0] or 0
        return [_message(r) for r in c.execute("SELECT * FROM messages WHERE author='owner' AND id>? ORDER BY id", (last,))]


# ------------------------------------------------------------------ alerts (the Analyst's watch list)

def _alert(r) -> dict:
    return {"id": r["id"], "productId": r["product_id"], "metric": r["metric"], "kind": r["kind"], "text": r["text"],
            "status": r["status"], "note": r["note"], "handledBy": r["handled_by"], "createdAt": r["created_at"],
            "handledAt": r["handled_at"]}


def alerts(status: str | None = None, limit: int = 50) -> list[dict]:
    with connect() as c:
        if status:
            q = c.execute("SELECT * FROM alerts WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
        else:
            q = c.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
        return [_alert(r) for r in q]


def alert_close(aid, note: str = "", by: str = "analyst", status: str = "done") -> dict:
    _check(status, ALERT_STATUSES[1:], "status")
    with tx() as c:
        r = c.execute("SELECT * FROM alerts WHERE id=?", (int(aid),)).fetchone()
        if not r:
            raise GtmError(f"no alert {aid}", 404)
        c.execute("UPDATE alerts SET status=?, note=?, handled_by=?, handled_at=? WHERE id=?",
                  (status, note.strip(), by, now(), r["id"]))
        _log(c, r["product_id"], "", None, "", by, "watch",
             f"Alert {'handled' if status == 'done' else 'dismissed'}: {r['text'][:100]}" + (f" → {note[:120]}" if note else ""))
        return _alert(c.execute("SELECT * FROM alerts WHERE id=?", (r["id"],)).fetchone())


def _series(c, product_id: str, metric: str, start: dt.date, end: dt.date) -> list[float]:
    rows = c.execute("SELECT date, SUM(value) v, COUNT(*) n FROM series WHERE product_id=? AND metric=? AND date>=? AND date<=?"
                     " GROUP BY date ORDER BY date", (product_id, metric, start.isoformat(), end.isoformat())).fetchall()
    agg = growth.describe(metric)["agg"]
    return [(r["v"] / r["n"]) if agg == "avg" else r["v"] for r in rows]


def scan(today: dt.date | None = None) -> list[dict]:
    """Compare the last 7 full days with the 7 before, for every active product and metric, and record
    new alerts for big moves, first data, failing sources and goals falling behind. Returns new alerts."""
    end = (today or dt.date.today()) - dt.timedelta(days=1)  # yesterday: today is partial
    week = "%d-W%02d" % end.isocalendar()[:2]
    found = []
    with connect() as c:
        prods = c.execute("SELECT * FROM products WHERE status='active'").fetchall()
        for p in prods:
            pid = p["id"]
            for (metric,) in c.execute("SELECT DISTINCT metric FROM series WHERE product_id=?", (pid,)).fetchall():
                d = growth.describe(metric)
                # Sources lag (Search Console ~2-3 days, GA4 ~1): end the weeks on the last day with data,
                # or a half-empty week reads as a crash (an alert once said clicks "-58%": it was just lag).
                last = c.execute("SELECT MAX(date) FROM series WHERE product_id=? AND metric=? AND date<=?",
                                 (pid, metric, end.isoformat())).fetchone()[0]
                m_end = min(end, dt.date.fromisoformat(last)) if last else end
                if (end - m_end).days > 7:
                    continue  # stale metric: the failing-source check covers it
                m_cs, m_pe, m_ps = m_end - dt.timedelta(days=6), m_end - dt.timedelta(days=7), m_end - dt.timedelta(days=13)
                cur, prev = _series(c, pid, metric, m_cs, m_end), _series(c, pid, metric, m_ps, m_pe)
                if not cur:
                    continue
                if d["agg"] == "last":
                    cv, pv = cur[-1], (prev[-1] if prev else None)
                elif d["agg"] == "avg":
                    cv, pv = sum(cur) / len(cur), (sum(prev) / len(prev) if prev else None)
                else:
                    cv, pv = sum(cur), (sum(prev) if prev else 0)
                label = d["label"]
                if d["agg"] == "avg":  # search position: absolute move of 3+ places
                    if pv is not None and abs(cv - pv) >= 3:
                        better = (cv < pv) if d["lowerIsBetter"] else (cv > pv)
                        found.append((pid, metric, "jump" if better else "drop",
                                      f"{p['name']}: {label} moved from {pv:.1f} to {cv:.1f} in a week ({'better' if better else 'worse'})"))
                    continue
                floor = 100 if "impressions" in metric else 10
                if not pv and cv >= floor:
                    found.append((pid, metric, "first", f"{p['name']}: {label} took off: {cv:g} in the last 7 days, from nothing before"))
                elif pv and max(cv, pv) >= floor and abs(cv - pv) / pv >= 0.5:
                    up = cv > pv
                    good = up != d["lowerIsBetter"]
                    found.append((pid, metric, "jump" if good else "drop",
                                  f"{p['name']}: {label} {'up' if up else 'down'} {abs(cv - pv) / pv:.0%} week over week ({pv:g} → {cv:g})"))
            for s in c.execute("SELECT * FROM sources WHERE product_id=? AND enabled=1 AND last_status='error'", (pid,)).fetchall():
                found.append((pid, s["type"], "source", f"{p['name']}: the {s['name'] or s['type']} data source is failing: {s['last_error'][:160]}"))
            if p["goal_metric"] and p["goal_target"] and p["goal_due"]:
                g = growth.analytics(pid, 30)["goal"]
                try:
                    due = dt.date.fromisoformat(p["goal_due"])
                    created = dt.date.fromisoformat(p["created_at"][:10])
                except ValueError:
                    due = None
                if g and g.get("pct") is not None and due and due > end and (due - created).days > 0:
                    pace = (end - created).days / (due - created).days
                    if pace >= 0.2 and g["pct"] < pace * 0.75:
                        found.append((pid, p["goal_metric"], "goal",
                                      f"{p['name']}: goal behind pace: {g['pct']:.0%} done, {pace:.0%} of the time used (due {p['goal_due']})"))
    grouped: dict = {}  # one alert per product and kind per week ("Globex took off: sessions, users")
    for pid, metric, kind, text in found:
        g = grouped.setdefault((pid, kind), [[], []])
        g[0].append(metric); g[1].append(text)
    found = []
    for (pid, kind), (metrics, texts) in grouped.items():
        name = texts[0].split(":", 1)[0]
        found.append((pid, ",".join(metrics), kind,
                      texts[0] if len(texts) == 1 else f"{name}: " + "; ".join(t.split(": ", 1)[1] for t in texts)))
    new = []
    with tx() as c:
        for pid, metric, kind, text in found:
            fp = f"{pid}:{kind}:{week}"
            if c.execute("SELECT 1 FROM alerts WHERE fingerprint=?", (fp,)).fetchone():
                continue
            cur = c.execute("INSERT INTO alerts(product_id,metric,kind,text,fingerprint,created_at) VALUES (?,?,?,?,?,?)",
                            (pid, metric, kind, text, fp, now()))
            _log(c, pid, "", None, "", "analyst", "watch", f"Spotted: {text}")
            new.append(_alert(c.execute("SELECT * FROM alerts WHERE id=?", (cur.lastrowid,)).fetchone()))
    return new


# ------------------------------------------------------------------ the agents' plan for today

def plan(now=None) -> list[dict]:
    """What each remaining autopilot run will most likely pick up, in the work skill's order:
    to-do tasks and unfinished ones first (all of them, in the next run), then up to 3 ideas per run.
    A forecast from the queue, not a promise: the agents decide in the run."""
    import datetime as _dt
    from . import db, notify, scheduler
    cfg = scheduler.config()
    now = now or _dt.datetime.now().astimezone()
    hm = now.strftime("%H:%M")
    from . import control
    on = cfg.get("enabled") and control.job_allowed("work")[0]
    slots = sorted(t for t in cfg.get("work_times") or [] if t > hm) if on else []
    live = {p["id"] for p in db.products() if p["status"] != "parked"}
    tasks = [t for t in db.tasks() if t["assignee"] == "agent" and t["productId"] in live]
    order = lambda t: (t["priority"] or 9, t["createdAt"])
    running = {r["task"] for r in db.runs(10) if r["status"] == "running" and r["task"]}
    first = sorted((t for t in tasks if t["status"] in ("todo", "in_progress") and t["key"] not in running), key=order)
    from . import flow
    board = flow.Board()
    first = [t for t in first if not board.idle(t)]  # blocked, waiting and scheduled tasks don't get picked up
    ideas = sorted((t for t in tasks if t["status"] == "backlog" and not board.idle(t)), key=order)
    slim = lambda t: {"key": t["key"], "title": t["title"], "productId": t["productId"], "blocked": False}
    out = []
    for i, s in enumerate(slots):
        picks = (first if i == 0 else []) + ideas[i * 3:(i + 1) * 3]
        out.append({"time": s, "kind": "run", "items": [slim(t) for t in picks]})
    n = notify.config()
    from . import chaser
    if n.get("enabled") and n.get("to") and not chaser.replaces_digest():
        for t in n.get("times") or []:
            if t > hm:
                out.append({"time": t, "kind": "email", "items": []})
    if chaser.is_on():
        cc = chaser.config()
        for t, what in ((cc["morning"], "chase-morning"), (cc["evening"], "chase-evening")):
            if t > hm:
                out.append({"time": t, "kind": what, "items": []})
    return sorted(out, key=lambda x: x["time"])
