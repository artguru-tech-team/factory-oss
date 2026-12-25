"""The Chaser: holds the owner to the things only they can do, until the list is clean.

Every day (all code, no agent run, no cost):
- morning : picks today's few things from the owner's ranked list (gtm/flow.py), yesterday's misses first,
            and sends them: "Today: HOO-14, INI-6, HOO-4 (~18 min)".
- chase   : every `chase_every_hours` while any of them is still open, one nudge with the next one and its
            first step. The tone climbs: friendly, then firm, then last call. Max `max_chases` a day.
- done    : the moment all of today's are done, a short "done, streak N" message.
- evening : if some are still open, the scorecard: what got done, what slipped (it comes back first
            tomorrow), the streak reset. Also what the agents shipped and started without you.
- stale   : anything that waited more than `stale_days` gets named, so it's done or dropped.

A day counts when all of that day's picks are done. Streak = days in a row.
Channels: email (the agents' Gmail, fixed recipient), WhatsApp (CallMeBot, to the owner's own number),
Telegram (the owner's own bot and chat). The owner switches it on, off or quiet; the agent switch
on Team › Agents (`gtm agent off chaser`) silences it too. While it's on, it replaces the twice-daily digest.
Config: state/chaser.json · memory: state/chaser-state.json.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import urllib.parse
import urllib.request

from . import db, secrets
from .db import GtmError

CONFIG = db.STATE / "chaser.json"
STATE = db.STATE / "chaser-state.json"
CHANNELS = ("email", "whatsapp", "telegram")
DEFAULTS = {"enabled": True, "channels": ["email"], "morning": "09:30", "evening": "20:00",
            "chase_every_hours": 3, "max_chases": 3, "daily_max": 3, "daily_minutes": 30, "stale_days": 7,
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "quiet_until": None}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SECRETS = {"whatsapp": ("whatsapp-phone", "whatsapp-callmebot-key"),
           "telegram": ("telegram-bot-token", "telegram-chat-id")}
KEEP_DAYS = 60
SETUP = {
    "whatsapp": "get a free CallMeBot key: https://www.callmebot.com/blog/free-api-whatsapp-messages/ , then "
                "`echo +1XXXXXXXXXX | bin/gtm secret set whatsapp-phone` and "
                "`echo KEY | bin/gtm secret set whatsapp-callmebot-key`",
    "telegram": "make a bot with @BotFather, send it /start, then `echo TOKEN | bin/gtm secret set telegram-bot-token` "
                "and `echo CHAT_ID | bin/gtm secret set telegram-chat-id` (chat id: @userinfobot)",
}


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def _write(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _hm(s: str) -> dt.time:
    if not re.fullmatch(r"\d{1,2}:\d{2}", s or ""):
        raise GtmError(f"time must be HH:MM, got {s!r}")
    return dt.time(*map(int, s.split(":")))


def config() -> dict:
    return {**DEFAULTS, **_read(CONFIG, {})}


def set_config(**changes) -> dict:
    cfg = _read(CONFIG, {})
    for k, v in changes.items():
        if v is None:
            continue
        if k in ("morning", "evening"):
            _hm(v)
        if k == "channels":
            v = [c.strip().lower() for c in v if c.strip()]
            bad = [c for c in v if c not in CHANNELS]
            if bad or not v:
                raise GtmError(f"channels are {', '.join(CHANNELS)}")
        if k == "days":
            v = [d.strip().lower()[:3] for d in v if d.strip()]
            if not v or any(d not in DAYS for d in v):
                raise GtmError("days are mon,tue,wed,thu,fri,sat,sun")
        if k in ("chase_every_hours", "max_chases", "daily_max", "daily_minutes", "stale_days"):
            v = float(v) if k == "chase_every_hours" else int(v)
            if v < (0.5 if k == "chase_every_hours" else 0) or (k == "max_chases" and v > 6):
                raise GtmError(f"{k} is out of range")
        cfg[k] = v
    merged = {**DEFAULTS, **cfg}
    if _hm(merged["morning"]) >= _hm(merged["evening"]):
        raise GtmError("the morning time must be before the evening time")
    _write(CONFIG, cfg)
    return config()


def quiet(hours: float | None = None, until: str | None = None) -> dict:
    """The owner asks for quiet (a day off, travel). No picks, chases or reviews until then; the streak waits."""
    if until:
        t = dt.datetime.fromisoformat(until)
        t = t if t.tzinfo else t.astimezone()
    else:
        t = _now() + dt.timedelta(hours=float(hours or 24))
    return set_config(quiet_until=t.isoformat(timespec="minutes"))


def _state() -> dict:
    return _read(STATE, {"days": {}, "streak": 0, "best": 0, "cleared": 0})


def _save(st: dict) -> None:
    cut = (dt.date.today() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    st["days"] = {k: v for k, v in st.get("days", {}).items() if k >= cut}
    _write(STATE, st)


# ------------------------------------------------------------------ channels

def channel_ready(ch: str) -> bool:
    if ch == "email":
        from . import notify
        c = notify.config()
        return bool(c.get("to") and c.get("account"))
    return all(secrets.get(n) for n in SECRETS.get(ch, ("-",)))


def _http(url: str, data: bytes | None = None) -> None:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "MonkeyGTM/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 (fixed hosts below)
        body = r.read(2000).decode("utf-8", "replace")
        if r.status >= 300 or "ERROR" in body.upper()[:200]:
            raise GtmError(f"send failed: {body[:120]}")


def _send_one(ch: str, msg: dict) -> None:
    if ch == "email":
        from . import notify
        notify._send(msg["subject"], msg["html"])
    elif ch == "whatsapp":
        phone, key = (secrets.get(n) for n in SECRETS["whatsapp"])
        q = urllib.parse.urlencode({"phone": phone, "text": msg["text"], "apikey": key})
        _http("https://api.callmebot.com/whatsapp.php?" + q)
    elif ch == "telegram":
        token, chat = (secrets.get(n) for n in SECRETS["telegram"])
        data = urllib.parse.urlencode({"chat_id": chat, "text": msg["text"], "disable_web_page_preview": "true"}).encode()
        _http(f"https://api.telegram.org/bot{token}/sendMessage", data)


def send(msg: dict, cfg: dict | None = None) -> list[str]:
    """Send on every ready channel. Returns the channels it reached; raises only if none worked."""
    cfg = cfg or config()
    sent, errors = [], []
    for ch in cfg["channels"]:
        if not channel_ready(ch):
            errors.append(f"{ch}: not set up ({SETUP.get(ch, 'see gtm notify')})")
            continue
        try:
            _send_one(ch, msg)
            sent.append(ch)
        except Exception as e:  # one channel down never stops the others
            errors.append(f"{ch}: {e}")
    if errors:
        db.log("all", f"Chaser couldn't reach you on {'; '.join(errors)}", actor="chaser", action="run")
    if not sent:
        raise GtmError("no channel worked: " + "; ".join(errors), 409)
    db.log("all", f"Chased you ({', '.join(sent)}): {msg['subject']}", actor="chaser", action="run")
    return sent


# ------------------------------------------------------------------ picking and checking

def _open_items() -> dict[str, dict]:
    from . import flow
    return {i["key"]: i for i in flow.owner_items()}


def _pushable_keys(items: dict) -> set[str]:
    """Items the Chaser may push: decisions, approvals, and owner tasks its triage confirmed (or that waited a day)."""
    from . import triage
    tasks = {t["key"]: t for t in db.tasks(status="owner")}
    return {k for k, i in items.items() if i["kind"] != "Do" or k not in tasks or triage.pushable(tasks[k])}


def _age_days(item: dict) -> int:
    try:
        return (dt.date.today() - dt.date.fromisoformat(item["at"][:10])).days
    except (ValueError, TypeError):
        return 0


def _urgent(items: dict) -> list[str]:
    """Open items about something that is down (gtm/flow.py is_urgent): no triage wait, first in line."""
    return [k for k, i in items.items() if i.get("urgent") and not i["waitsOn"]]


def pick(cfg: dict, st: dict, today: str) -> list[str]:
    """Today's few: anything urgent first, then yesterday's misses, then the ranked list, within the count and minutes."""
    items = _open_items()
    ok = _pushable_keys(items)
    urgent = _urgent(items)
    doable = [k for k, i in items.items() if not i["waitsOn"] and k in ok and k not in urgent]
    prev = sorted((d for d in st.get("days", {}) if d < today), reverse=True)
    carry = [k for k in (st["days"][prev[0]].get("picked", []) if prev else []) if k in doable]
    out, mins = [], 0
    for k in urgent + carry + [k for k in doable if k not in carry]:
        m = items[k]["min"]
        if out and (len(out) >= cfg["daily_max"] or mins + m > cfg["daily_minutes"]):
            if k in carry or k in urgent:  # a miss always comes back, and something down always goes on the list
                out.append(k); mins += m
            continue
        out.append(k); mins += m
    return out


def progress(day: dict, items: dict | None = None) -> tuple[list[str], list[str]]:
    """(done, open) among a day's picks. Done = no longer waiting on the owner."""
    items = _open_items() if items is None else items
    picked = day.get("picked", [])
    return [k for k in picked if k not in items], [k for k in picked if k in items]


# ------------------------------------------------------------------ messages

def _dash() -> str:
    """The dashboard link in emails: straight into Focus mode on today's list."""
    from . import notify
    return notify.config()["dashboard"].split("#")[0] + "#/home?focus=today"


def _title(i: dict) -> str:
    """The title without the minutes it often repeats ("… (8 min)", "(first backlinks, ~20 min)")."""
    t = re.sub(r"\s*\((?:[^()]*,\s*)?~?\d+\s*min\)", "", i["title"]).strip()
    return t or i["title"]


def _line(i: dict) -> str:
    return f"{'Urgent: ' if i.get('urgent') else ''}{i['key']} {_title(i)} (~{i['min']} min)"


def _msg(subject: str, lines: list[str], extra_html: str = "") -> dict:
    """One message for every channel: plain text for WhatsApp/Telegram, simple HTML for email."""
    text = "\n".join(lines).strip()
    e = html.escape
    body = "".join(f"<p style='margin:0 0 8px'>{e(l)}</p>" if l else "<div style='height:6px'></div>" for l in lines)
    return {"subject": subject, "text": f"🐒 {text}",  # the dashboard is local-only: no link on the phone
            "html": (f"<div style='font:15px/1.5 -apple-system,Segoe UI,Arial,sans-serif;color:#111;max-width:560px'>"
                     f"{body}{extra_html}<p><a href='{e(_dash())}' style='background:#111;color:#fff;padding:8px 14px;"
                     f"border-radius:6px;text-decoration:none'>Start focus mode</a></p>"
                     f"<p style='color:#999;font-size:12px'>The Chaser, MonkeyGTM · quiet a day: "
                     f"<code>gtm chaser quiet</code></p></div>")}


def _stale(items: dict, cfg: dict, skip: list[str]) -> list[str]:
    old = sorted((i for k, i in items.items() if k not in skip and _age_days(i) >= cfg["stale_days"]),
                 key=_age_days, reverse=True)
    act = {"Approve": "Approve it, send it back, or cancel it.", "Decide": "Pick one; the agents' choice is fine."}
    return [f"{i['key']} has waited {_age_days(i)} days. {act.get(i['kind'], 'Do it, or ask an agent to drop it.')}"
            for i in old[:2]]


def morning_msg(picked: list[str], items: dict, st: dict, cfg: dict, carried: list[str]) -> dict:
    total = sum(items[k]["min"] for k in picked)
    rest = len(items) - len(picked)
    lines = [f"Today: {len(picked)} thing{'s' if len(picked) != 1 else ''}, about {total} min. That's it."]
    if st.get("streak"):
        lines.append(f"Streak: {st['streak']} day{'s' if st['streak'] != 1 else ''}. Keep it.")
    lines.append("")
    for n, k in enumerate(picked, 1):
        i = items[k]
        tag = " (from yesterday)" if k in carried else ""
        lines.append(f"{n}. {_line(i)}{tag}")
        if n == 1 and (i["hint"] or i["why"]):
            lines.append(f"   Start: {i['hint'] or i['why']}")
    from . import triage
    moved = [r for r in triage.recent(since=st.get("last_review_at") or (_now() - dt.timedelta(days=1)).isoformat())
             if r["verdict"] != "owner"]
    if moved:
        lines += ["", f"Off your plate: I handed {len(moved)} to the agents ("
                  + ", ".join(f"{r['key']} to {r['agent']}" for r in moved[:4]) + (" …" if len(moved) > 4 else "") + ")."]
    lines += [""] + _stale(items, cfg, picked)
    if rest > 0:
        lines.append(f"{rest} more wait after these. Not today.")
    from . import notify
    started = notify.started_since(st.get("last_review_at"))
    extra = ""
    if started:
        extra = ("<p style='margin-top:16px'><b>Started without you</b> <span style='color:#666'>(press Stop on Home "
                 "to undo)</span></p><ul>" + "".join(f"<li>{html.escape(x['key'])} {html.escape(x['title'])}</li>"
                                                     for x in started) + "</ul>")
    first = items[picked[0]]
    return _msg(f"Today: {first['key']} first, {len(picked)} things, ~{total} min", lines, extra)


def urgent_msg(keys: list[str], items: dict, counted: bool) -> dict:
    first = items[keys[0]]
    lines = ["Something is down. This one can't wait:", ""] + [_line(items[k]) for k in keys]
    if first["hint"]:
        lines.append(f"Start: {first['hint']}")
    lines += ["", "It's first on today's list now." if counted else "It's first on your list."]
    return _msg(f"Urgent: {_title(first)}", lines)


TONES = [
    "Quick one: {key} is next. {min} min. {step}",
    "Still open: {open_n} of today's {n}. Next: {key} ({min} min). {step}",
    "Last call for today: {left} min left on your list. {key} now and the day counts.{streak}",
]


def chase_msg(n_chase: int, open_keys: list[str], picked: list[str], items: dict, st: dict) -> dict:
    nxt = items[open_keys[0]]
    left = sum(items[k]["min"] for k in open_keys)
    tone = TONES[min(n_chase, len(TONES) - 1)]
    step = f"Step 1: {nxt['hint']}" if nxt["hint"] else ""
    streak = f" Your {st['streak']}-day streak is on the line." if st.get("streak") else ""
    head = tone.format(key=nxt["key"], min=nxt["min"], step=step, open_n=len(open_keys), n=len(picked), left=left,
                       streak=streak)
    lines = [head, "", _line(nxt)]
    if nxt["why"]:
        lines.append(nxt["why"])
    if len(open_keys) > 1:
        lines.append("Then: " + ", ".join(open_keys[1:]))
    return _msg(f"{nxt['key']} is waiting on you ({len(open_keys)} left today)", lines)


def done_msg(picked: list[str], st: dict, items: dict) -> dict:
    lines = [f"Done. All {len(picked)} of today's. Streak: {st['streak']} day{'s' if st['streak'] != 1 else ''}"
             + (" (your best)" if st["streak"] >= st.get("best", 0) and st["streak"] > 1 else "") + "."]
    if items:
        nxt = next((i for i in items.values() if not i["waitsOn"]), None)
        if nxt:
            lines += ["", f"Got {nxt['min']} more minutes? {_line(nxt)}. Optional."]
    return _msg(f"Done for today. Streak {st['streak']}", lines)


def evening_msg(done: list[str], open_keys: list[str], items: dict, st: dict, since: str | None) -> dict:
    lines = [f"Today: {len(done)} of {len(done) + len(open_keys)} done. Streak back to 0."
             if open_keys else f"Today: all {len(done)} done."]
    if open_keys:
        lines.append("Slipped (first thing tomorrow): " + ", ".join(open_keys))
        nxt = items[open_keys[0]]
        lines += ["", f"Still 10 minutes tonight? {_line(nxt)} saves tomorrow."]
    from . import notify
    shipped = notify.shipped_since(since)
    extra = ""
    if shipped:
        extra = ("<p style='margin-top:16px'><b>The agents shipped</b></p><ul>"
                 + "".join(f"<li>{html.escape(s['key'])} {html.escape(s['title'])}</li>" for s in shipped) + "</ul>")
    return _msg(f"Scorecard: {len(done)}/{len(done) + len(open_keys)} done"
                + (f", {open_keys[0]} slipped" if open_keys else ""), lines, extra)


# ------------------------------------------------------------------ the clock

def is_on(cfg: dict | None = None) -> bool:
    from . import control
    cfg = cfg or config()
    return bool(cfg["enabled"]) and control.agent_on("chaser")


def replaces_digest() -> bool:
    cfg = config()
    return is_on(cfg) and "email" in cfg["channels"]


def _quiet(cfg: dict, now: dt.datetime) -> bool:
    q = cfg.get("quiet_until")
    return bool(q) and dt.datetime.fromisoformat(q) > now


def tick(now: dt.datetime | None = None) -> str | None:
    """Called every minute by the scheduler. Sends at most one message. Returns what it sent."""
    cfg = config()
    if not is_on(cfg):
        return None
    now = now or _now()
    if _quiet(cfg, now) or DAYS[now.weekday()] not in cfg["days"]:
        return None
    st = _state()
    today = now.date().isoformat()
    day = st["days"].get(today)
    morning, evening = _hm(cfg["morning"]), _hm(cfg["evening"])
    t = now.time()
    if t < morning:
        return None

    if day is None:  # first look today (late if the PC was off this morning)
        if t >= evening:
            return None
        items = _open_items()
        picked = pick(cfg, st, today)
        prev = sorted((d for d in st["days"] if d < today), reverse=True)
        carried = [k for k in picked if prev and k in st["days"][prev[0]].get("picked", [])]
        day = st["days"][today] = {"picked": picked, "at": now.isoformat(timespec="seconds"), "chases": [],
                                   "urgent": [k for k in picked if items[k].get("urgent")]}
        if not picked:
            day["result"] = "clean"
            _save(st)
            return None
        _save(st)
        try:
            send(morning_msg(picked, items, st, cfg, carried), cfg)
        except GtmError:
            return None
        day["last_contact"] = now.isoformat(timespec="seconds")
        _save(st)
        return "morning"

    items = _open_items()
    if t < evening:  # something went down since the morning: say it once, right away, and put it on today's list
        new = [k for k in _urgent(items) if k not in day["picked"] and k not in day.get("urgent", [])]
        if new:
            day.setdefault("urgent", []).extend(new)
            counted = not day.get("result")
            if counted:
                day["picked"] = new + day["picked"]
            day["last_contact"] = now.isoformat(timespec="seconds")
            _save(st)
            try:
                send(urgent_msg(new, items, counted), cfg)
            except GtmError:
                return None
            return "urgent"
    if day.get("result"):
        return None
    done, open_keys = progress(day, items)

    if not open_keys:  # all done: cheer once, the day counts
        st["streak"] = st.get("streak", 0) + 1
        st["best"] = max(st.get("best", 0), st["streak"])
        st["cleared"] = st.get("cleared", 0) + len(done)
        day.update(result="kept", done=done, closed_at=now.isoformat(timespec="seconds"))
        st["last_review_at"] = now.isoformat(timespec="seconds")
        _save(st)
        try:
            send(done_msg(day["picked"], st, items), cfg)
        except GtmError:
            pass
        return "done"

    if t >= evening:  # the scorecard: the day didn't count
        since = st.get("last_review_at")
        st["streak"] = 0
        st["cleared"] = st.get("cleared", 0) + len(done)
        day.update(result="missed", done=done, missed=open_keys, closed_at=now.isoformat(timespec="seconds"))
        st["last_review_at"] = now.isoformat(timespec="seconds")
        _save(st)
        try:
            send(evening_msg(done, open_keys, items, st, since), cfg)
        except GtmError:
            pass
        return "evening"

    last = dt.datetime.fromisoformat(day.get("last_contact") or day["at"])
    if len(day["chases"]) < cfg["max_chases"] and now - last >= dt.timedelta(hours=cfg["chase_every_hours"]) \
            and (dt.datetime.combine(now.date(), evening, now.tzinfo) - now) > dt.timedelta(minutes=45):
        n = len(day["chases"])
        last_slot = n == cfg["max_chases"] - 1
        msg = chase_msg(len(TONES) - 1 if last_slot else min(n, len(TONES) - 2), open_keys, day["picked"], items, st)
        day["chases"].append(now.isoformat(timespec="seconds"))
        day["last_contact"] = now.isoformat(timespec="seconds")
        _save(st)
        try:
            send(msg, cfg)
        except GtmError:
            return None
        return "chase"
    return None


# ------------------------------------------------------------------ for the CLI and the dashboard

def status() -> dict:
    cfg, st = config(), _state()
    today = dt.date.today().isoformat()
    day = st["days"].get(today) or {}
    items = _open_items()
    done, open_keys = progress(day, items) if day.get("picked") else ([], [])
    week = [st["days"].get((dt.date.today() - dt.timedelta(days=n)).isoformat(), {}).get("result") for n in range(6, -1, -1)]
    return {"on": is_on(cfg), "enabled": cfg["enabled"], "channels": cfg["channels"],
            "ready": {c: channel_ready(c) for c in CHANNELS}, "morning": cfg["morning"], "evening": cfg["evening"],
            "chaseEveryHours": cfg["chase_every_hours"], "maxChases": cfg["max_chases"], "dailyMax": cfg["daily_max"],
            "dailyMinutes": cfg["daily_minutes"], "days": cfg["days"], "quietUntil": cfg.get("quiet_until"),
            "today": {"picked": day.get("picked", []), "done": done, "open": open_keys,
                      "chases": len(day.get("chases", [])), "result": day.get("result")},
            "streak": st.get("streak", 0), "best": st.get("best", 0), "cleared": st.get("cleared", 0),
            "week": week, "waiting": len(items), "triage": _triage_summary()}


def _triage_summary() -> dict:
    from . import triage
    return triage.summary()


def test(channel: str | None = None) -> list[str]:
    cfg = config()
    if channel:
        if channel not in CHANNELS:
            raise GtmError(f"channels are {', '.join(CHANNELS)}")
        cfg = {**cfg, "channels": [channel]}
    items = _open_items()
    first = next((i for i in items.values() if not i["waitsOn"]), None)
    lines = ["Test from the Chaser. This is where I'll find you."]
    if first:
        lines += ["", f"Right now, first on your list: {_line(first)}"]
    return send(_msg("The Chaser can reach you here", lines), cfg)


def redo_today() -> dict:
    """Forget today's pick so the next tick picks again (after the owner changes the settings)."""
    st = _state()
    st["days"].pop(dt.date.today().isoformat(), None)
    _save(st)
    return status()
