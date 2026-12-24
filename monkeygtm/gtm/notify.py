"""Email the owner what needs them, from the agents' Gmail (Composio), to their main address.

- digest  : at each of `times` (default 09:30 and 19:45), if anything waits on the owner, one short
            email: what to decide, do or approve, with the time each takes, and what agents shipped.
- note    : agents can send one urgent line (`gtm notify send "…" --by builder`), max 3 a day.

The recipient is fixed in state/notify.json; nothing here can email anyone else.
Config: state/notify.json · memory of what was sent: state/notify-state.json.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re

from . import db
from .db import GtmError

CONFIG = db.STATE / "notify.json"
STATE = db.STATE / "notify-state.json"
DEFAULTS = {"enabled": True, "account": "", "to": "", "times": ["09:30", "19:45"],
            "dashboard": "http://127.0.0.1:3050/#/home"}
AGENT_NOTES_PER_DAY = 3


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def config() -> dict:
    return {**DEFAULTS, **_read(CONFIG, {})}


def set_config(**changes) -> dict:
    cfg = _read(CONFIG, {})
    cfg.update({k: v for k, v in changes.items() if v is not None})
    for t in cfg.get("times") or []:
        if not re.fullmatch(r"\d{1,2}:\d{2}", t):
            raise GtmError(f"time must be HH:MM, got {t!r}")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return config()


def _save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")


def masked(addr: str) -> str:
    u, _, dom = (addr or "").partition("@")
    return f"{u[:3]}***@{dom}" if dom else "not set"


def status() -> dict:
    c = config()
    return {"enabled": bool(c["enabled"] and c["to"] and c["account"]), "to": masked(c["to"]), "times": c["times"],
            "last": _read(STATE, {}).get("last_sent_at")}


def _send(subject: str, body_html: str) -> None:
    c = config()
    if not (c["to"] and c["account"]):
        raise GtmError("reminder email isn't set up (state/notify.json needs account and to)", 409)
    from . import composio
    composio.execute("GMAIL_SEND_EMAIL", {"recipient_email": c["to"], "subject": subject[:150], "body": body_html,
                                          "is_html": True}, account=c["account"],
                     thought="Send the MonkeyGTM owner their own reminder email")


# ------------------------------------------------------------------ what needs the owner

def owner_items() -> list[dict]:
    """Everything waiting on the owner, the one to start with first (ranked in gtm/flow.py)."""
    from . import flow
    return flow.owner_items()


def started_since(since: str | None, limit: int = 5) -> list[dict]:
    """What the agents started on their own recommendation (the owner can stop each on Home)."""
    prods = {p["id"]: p["name"] for p in db.products()}
    out = [d for d in db.decisions() if d["auto"] and not d["stoppedAt"] and (not since or d["createdAt"] > since
                                                                             or (d["answer"] or {}).get("at", "") > since)]
    return [{"key": d["key"], "title": d["title"], "product": prods.get(d["productId"], "All")} for d in out[-limit:]]


def shipped_since(since: str | None, limit: int = 8) -> list[dict]:
    b = db.bootstrap()
    prods = {p["id"]: p["name"] for p in b["products"]}
    done = [t for t in b["tasks"] if t["status"] == "done" and t["completedAt"] and (not since or t["completedAt"] > since)]
    done.sort(key=lambda t: t["completedAt"], reverse=True)
    return [{"key": t["key"], "title": t["title"], "product": prods.get(t["productId"], ""), "link": t["link"]}
            for t in done[:limit]]


def digest(since: str | None = None) -> tuple[str, str] | None:
    items = owner_items()
    if not items:
        return None
    total = sum(i["min"] for i in items)
    n = len(items)
    first = items[0]
    subject = (f"MonkeyGTM: start with {first['key']} ({first['min']} min)"
               + (f", then {n - 1} more (~{total} min)" if n > 1 else ""))
    e = html.escape
    lead = (f'<div style="border:2px solid #5b5fc7;border-radius:8px;padding:12px 14px;margin:0 0 16px">'
            f'<div style="color:#5b5fc7;font-weight:bold;font-size:12px;letter-spacing:.04em">START HERE · '
            f'{e(first["kind"]).upper()} · ~{first["min"]} MIN</div>'
            f'<div style="font-size:16px;margin:4px 0"><b>{e(first["key"])}</b> {e(first["title"])}</div>'
            + (f'<div style="color:#1a7f4b">{e(first["why"])}</div>' if first["why"] else "")
            + (f'<div style="color:#666">{e(first["hint"])}</div>' if first["hint"] else "") + "</div>")
    rows = "".join(
        f'<li style="margin:0 0 12px"><b>{e(i["kind"])}</b> · {e(i["product"])} · ~{i["min"]} min<br>'
        f'<span style="font-size:15px">{e(i["title"])}</span>'
        + (f'<br><span style="color:#666">{e(i["why"] or i["hint"])}</span>' if (i["why"] or i["hint"]) else "") + "</li>"
        for i in items[1:])
    started = "".join(f'<li>{e(x["key"])} {e(x["title"])} <span style="color:#666">({e(x["product"])})</span></li>'
                      for x in started_since(since))
    shipped = shipped_since(since)
    done = "".join(f'<li>{e(s["key"])} {e(s["title"])} <span style="color:#666">({e(s["product"])})</span></li>'
                   for s in shipped)
    url = config()["dashboard"]
    from . import scheduler
    out = scheduler.last_outage(since)
    off = (f'<p style="color:#8a5a00">Your PC was off {html.escape(out["text"])}. MonkeyGTM caught up when it came back.</p>'
           if out else "")
    body = (f'<div style="font:14px/1.5 -apple-system,Segoe UI,Arial,sans-serif;color:#111;max-width:560px">'
            f'<p style="font-size:16px"><b>{n} thing{"s" if n != 1 else ""} need{"" if n != 1 else "s"} you</b> '
            f'(about {total} min).</p>{off}{lead}'
            + (f'<p><b>Then</b></p><ol start="2" style="padding-left:20px">{rows}</ol>' if rows else "")
            + f'<p><a href="{e(url)}" style="background:#5b5fc7;color:#fff;padding:8px 14px;border-radius:6px;'
            f'text-decoration:none">Open MonkeyGTM</a></p>'
            + (f'<p style="margin-top:20px"><b>Agents shipped</b></p><ul style="padding-left:20px;color:#333">{done}</ul>'
               if done else "")
            + (f'<p style="margin-top:20px"><b>Started without you</b> <span style="color:#666">(agent-only, free, '
               f'reversible; press Stop on Home to undo)</span></p><ul style="padding-left:20px;color:#333">{started}</ul>'
               if started else "")
            + '<p style="color:#999;font-size:12px">MonkeyGTM autopilot · reply to Chat on the dashboard, not here.</p></div>')
    return subject, body


def maybe_send(now: dt.datetime | None = None) -> bool:
    """Send the digest once per slot (called every minute by the scheduler)."""
    c = config()
    if not (c["enabled"] and c["to"] and c["account"]):
        return False
    from . import chaser
    if chaser.replaces_digest():  # the Chaser's morning list and evening scorecard take the digest's place
        return False
    now = now or dt.datetime.now().astimezone()
    passed = sorted(t for t in c["times"] if dt.time(*map(int, t.split(":"))) <= now.time())
    if not passed:
        return False
    slot = f"{now.date().isoformat()} {passed[-1]}"
    st = _read(STATE, {})
    if st.get("last_slot", "") >= slot:
        return False
    st["last_slot"] = slot  # one try per slot, sent or not
    _save_state(st)
    d = digest(st.get("last_sent_at"))
    if not d:
        return False
    try:
        _send(*d)
    except GtmError as e:
        st["last_error"] = f"{now.isoformat(timespec='seconds')} {e}"
        _save_state(st)
        db.log("all", f"Reminder email failed: {e}", actor="scheduler", action="run")
        return False
    st["last_sent_at"] = now.isoformat(timespec="seconds")
    st.pop("last_error", None)
    _save_state(st)
    db.log("all", f"Emailed you: {d[0]}", actor="reporter", action="run")
    return True


def send_now() -> str:
    """Send the digest right away (CLI `gtm notify test`)."""
    d = digest(None)
    if not d:
        d = ("MonkeyGTM: nothing needs you", '<p style="font:14px Arial">Nothing waits on you. Agents keep going.</p>')
    _send(*d)
    st = _read(STATE, {})
    st["last_sent_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    _save_state(st)
    return d[0]


def system_alert(key: str, subject: str, text: str, every_hours: float = 6) -> bool:
    """A problem the owner should fix (agents can't start). At most once per `every_hours` per key."""
    c = config()
    if not (c["enabled"] and c["to"] and c["account"]):
        return False
    st = _read(STATE, {})
    last = (st.get("alerts") or {}).get(key)
    now = dt.datetime.now().astimezone()
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=every_hours):
        return False
    body = (f'<div style="font:14px/1.5 Arial,sans-serif;max-width:560px"><p>{html.escape(text).replace(chr(10), "<br>")}</p>'
            f'<p style="color:#666">MonkeyGTM · <a href="{html.escape(c["dashboard"])}">Open MonkeyGTM</a></p></div>')
    try:
        _send(subject, body)
    except GtmError:
        return False
    st.setdefault("alerts", {})[key] = now.isoformat(timespec="seconds")
    _save_state(st)
    db.log("all", f"Emailed you: {subject}", actor="scheduler", action="run")
    return True


def agent_note(text: str, by: str) -> str:
    """One urgent line from an agent to the owner. Max AGENT_NOTES_PER_DAY a day."""
    text = (text or "").strip()
    if not text:
        raise GtmError("say what the owner needs to know")
    st = _read(STATE, {})
    today = dt.date.today().isoformat()
    sent = st.get("notes", {}).get(today, 0)
    if sent >= AGENT_NOTES_PER_DAY:
        raise GtmError(f"already {sent} emails from agents today; put it in Chat instead", 409)
    first = text.splitlines()[0][:90]
    body = (f'<div style="font:14px/1.5 Arial,sans-serif;max-width:560px"><p>{html.escape(text).replace(chr(10), "<br>")}</p>'
            f'<p style="color:#666">— {html.escape(by.title() or "An agent")}, MonkeyGTM · '
            f'<a href="{html.escape(config()["dashboard"])}">Open MonkeyGTM</a></p></div>')
    _send(f"MonkeyGTM: {first}", body)
    st.setdefault("notes", {})[today] = sent + 1
    st["notes"] = {k: v for k, v in st["notes"].items() if k >= today}
    _save_state(st)
    db.log("all", f"Emailed you: {first}", actor=by or "agent", action="run")
    return first
