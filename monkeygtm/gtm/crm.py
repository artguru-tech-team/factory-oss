"""People to pitch: a small CRM (Attio style) per product.

- **People** are real persons found by the Connector agent (public profiles, articles, talks), each with a source URL.
  A person can be pitched for several products: one **lead** per (person, product).
- **Lead stages:** suggested → approved → drafted → contacted → replied → meeting → won | lost, or skipped.
- **Who does what:** the Connector suggests ≥ `target` people per product with the pitch list on, scores the fit and
  writes why + the angle. The owner approves or skips. The Connector drafts the message. **The owner sends it**
  (DMs and emails to people are human-only, CLAUDE.md L4) and presses Sent; a follow-up is due after `follow_days`.
- **Every change is a touch** on the lead's timeline; skips and outcomes become learnings.
- The people source is pluggable (`source` on each person): `web` today; a LinkedIn tool can be added when connected.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from . import db
from .db import GtmError, connect, now, tx

CONFIG = db.STATE / "crm.json"
STAGES = ("suggested", "approved", "drafted", "contacted", "replied", "meeting", "won", "lost", "skipped")
OPEN = ("suggested", "approved", "drafted", "contacted", "replied", "meeting")
KINDS = ("customer", "partner", "investor", "press", "creator", "advisor", "community")
DEFAULTS = {"enabled": True, "every_hours": 24, "follow_days": 5, "products": {}}
# products: {pid: {"on": bool, "target": 10, "kinds": [...], "brief": "who to look for"}}

# Tables: people, leads, touches (in db.SCHEMA, created on connect).


def _ensure(c) -> None:
    """Kept for call sites; the tables are part of db.SCHEMA."""


# ------------------------------------------------------------------ config

def _read() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return {}


def config() -> dict:
    raw = _read()
    cfg = {**DEFAULTS, **raw}
    prods = dict(raw.get("products") or {})
    for p in db.products():
        prods[p["id"]] = {"on": False, "target": 10, "kinds": [], "brief": "", **(prods.get(p["id"]) or {})}
    cfg["products"] = prods
    return cfg


def set_config(**changes) -> dict:
    raw = _read()
    for k, v in changes.items():
        if v is not None:
            raw[k] = v
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return config()


def set_product(pid: str, on=None, target=None, kinds=None, brief=None) -> dict:
    if pid not in {p["id"] for p in db.products()}:
        raise GtmError(f"unknown product {pid}", 404)
    raw = _read()
    cur = raw.setdefault("products", {}).setdefault(pid, {})
    if on is not None:
        cur["on"] = bool(on)
    if target is not None:
        t = int(target)
        if not 1 <= t <= 50:
            raise GtmError("target must be 1 to 50")
        cur["target"] = t
    if kinds is not None:
        kinds = [k for k in (kinds if isinstance(kinds, list) else str(kinds).split(",")) if k.strip()]
        for k in kinds:
            db._check(k.strip(), KINDS, "kind")
        cur["kinds"] = [k.strip() for k in kinds]
    if brief is not None:
        cur["brief"] = str(brief).strip()[:1000]
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return config()


# ------------------------------------------------------------------ serializers

def _person(r) -> dict:
    return {"id": r["id"], "name": r["name"], "headline": r["headline"], "company": r["company"], "role": r["role"],
            "location": r["location"], "linkedin": r["linkedin"], "website": r["website"], "email": r["email"],
            "x": r["x_handle"], "source": r["source"], "sourceUrl": r["source_url"], "notes": r["notes"],
            "createdAt": r["created_at"]}


def _lead(c, r, touches: bool = False) -> dict:
    p = c.execute("SELECT * FROM people WHERE id=?", (r["person_id"],)).fetchone()
    out = {"id": r["id"], "key": r["key"], "productId": r["product_id"], "person": _person(p), "kind": r["kind"],
           "stage": r["stage"], "fit": r["fit"], "why": r["why"], "angle": r["angle"], "channel": r["channel"],
           "message": r["message"], "nextStep": r["next_step"], "nextDue": r["next_due"], "ownerNote": r["owner_note"],
           "lastTouchAt": r["last_touch_at"], "createdBy": r["created_by"], "createdAt": r["created_at"],
           "updatedAt": r["updated_at"],
           "otherProducts": [x[0] for x in c.execute("SELECT product_id FROM leads WHERE person_id=? AND id!=?",
                                                     (r["person_id"], r["id"]))]}
    if touches:
        out["touches"] = [{"id": t["id"], "kind": t["kind"], "body": t["body"], "author": t["author"],
                           "at": t["created_at"]} for t in
                          c.execute("SELECT * FROM touches WHERE lead_id=? ORDER BY id DESC", (r["id"],))]
    return out


def _touch(c, lead_id: int, kind: str, body: str, author: str) -> None:
    c.execute("INSERT INTO touches (lead_id, kind, body, author, created_at) VALUES (?,?,?,?,?)",
              (lead_id, kind, body, author, now()))
    c.execute("UPDATE leads SET last_touch_at=?, updated_at=? WHERE id=?", (now(), now(), lead_id))


def _get(c, ref) -> "db.sqlite3.Row":
    ref = str(ref)
    r = c.execute("SELECT * FROM leads WHERE key=? OR id=?", (ref.upper(), int(ref) if ref.isdigit() else -1)).fetchone()
    if not r:
        raise GtmError(f"no lead {ref}", 404)
    return r


def _norm_linkedin(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    m = re.search(r"linkedin\.com/(in|company)/([^/?#]+)", url, re.I)
    if not m:
        raise GtmError(f"not a LinkedIn profile URL: {url}")
    return f"https://www.linkedin.com/{m[1].lower()}/{m[2].lower()}"


def _url(v: str, name: str) -> str:
    v = (v or "").strip()
    if v and not re.match(r"https?://", v):
        raise GtmError(f"{name} must start with http(s)://")
    return v


# ------------------------------------------------------------------ reads

def leads(product_id: str | None = None, stage: str | None = None) -> list[dict]:
    with connect() as c:
        _ensure(c)
        q, a = "SELECT * FROM leads WHERE 1=1", []
        if product_id:
            q += " AND product_id=?"; a.append(product_id)
        if stage:
            q += " AND stage=?"; a.append(stage)
        return [_lead(c, r) for r in c.execute(q + " ORDER BY updated_at DESC", a)]


def lead(ref) -> dict:
    with connect() as c:
        _ensure(c)
        return _lead(c, _get(c, ref), touches=True)


def summary() -> dict:
    cfg = config()
    all_ = leads()
    today = db.today()
    per = {}
    for pid, pc in cfg["products"].items():
        mine = [l for l in all_ if l["productId"] == pid]
        per[pid] = {"on": pc["on"], "target": pc["target"],
                    "suggested": sum(l["stage"] == "suggested" for l in mine),
                    "open": sum(l["stage"] in OPEN for l in mine),
                    "won": sum(l["stage"] == "won" for l in mine)}
    return {"config": cfg, "leads": all_, "perProduct": per, "stages": STAGES, "kinds": KINDS,
            "due": sum(1 for l in all_ if l["stage"] in ("contacted", "replied", "meeting") and l["nextDue"]
                       and l["nextDue"] <= today),
            "toReview": sum(l["stage"] in ("suggested", "drafted") for l in all_)}


def plan() -> dict:
    """What the next prospects run does: products with the pitch list on and fewer than `target` open suggestions,
    approved leads that need a message, and follow-ups that are due."""
    cfg = config()
    s = summary()
    picks = []
    for pid, pc in cfg["products"].items():
        prod = next((p for p in db.products() if p["id"] == pid), None)
        if not pc["on"] or not prod or prod["status"] != "active":
            continue
        need = pc["target"] - s["perProduct"][pid]["suggested"]
        if need > 0:
            picks.append({"productId": pid, "find": need, "target": pc["target"], "kinds": pc["kinds"],
                          "brief": pc["brief"]})
    today = db.today()
    draft = [l["key"] for l in s["leads"] if l["stage"] == "approved"]
    follow = [l["key"] for l in s["leads"] if l["stage"] == "contacted" and l["nextDue"] and l["nextDue"] <= today]
    return {"picks": picks, "draft": draft, "followUps": follow,
            "known": [{"name": l["person"]["name"], "linkedin": l["person"]["linkedin"], "productId": l["productId"],
                       "stage": l["stage"]} for l in s["leads"]]}


def feedback() -> list[dict]:
    """The owner's skips and outcomes, newest first: read before suggesting more people."""
    out = []
    with connect() as c:
        _ensure(c)
        for t in c.execute("SELECT t.*, l.key, l.product_id, l.kind AS lead_kind, p.name, p.headline FROM touches t "
                           "JOIN leads l ON l.id=t.lead_id JOIN people p ON p.id=l.person_id "
                           "WHERE t.author='owner' ORDER BY t.id DESC LIMIT 60"):
            out.append({"key": t["key"], "productId": t["product_id"], "person": t["name"], "headline": t["headline"],
                        "leadKind": t["lead_kind"], "action": t["kind"], "touch": t["body"],
                        "at": t["created_at"]})
    return out


# ------------------------------------------------------------------ writes (agents)

def add(product_id: str, name: str, why: str, source_url: str, actor: str = "connector", headline: str = "",
        company: str = "", role: str = "", location: str = "", linkedin: str = "", website: str = "", email: str = "",
        x: str = "", kind: str = "customer", fit: int | None = None, angle: str = "", run_id=None) -> dict:
    """A suggested person for a product. Needs a source URL (where the agent found them) and a why."""
    if not (name or "").strip():
        raise GtmError("name is required")
    if not (why or "").strip():
        raise GtmError("say why this person fits (--why)")
    source_url = _url(source_url, "source URL")
    if not source_url:
        raise GtmError("every person needs --source-url: the public page you found them on (no invented people)")
    db._check(kind, KINDS, "kind")
    if fit is not None and not 1 <= int(fit) <= 10:
        raise GtmError("fit is 1 to 10")
    li = _norm_linkedin(linkedin)
    with tx() as c:
        _ensure(c)
        prod = db._need_product(c, product_id)
        row = c.execute("SELECT * FROM people WHERE linkedin=?", (li,)).fetchone() if li else None
        if not row:
            row = c.execute("SELECT * FROM people WHERE lower(name)=lower(?) AND lower(company)=lower(?)",
                            (name.strip(), company.strip())).fetchone()
        if row:
            pid = row["id"]
            c.execute("UPDATE people SET headline=COALESCE(NULLIF(?,''),headline), company=COALESCE(NULLIF(?,''),company), "
                      "role=COALESCE(NULLIF(?,''),role), location=COALESCE(NULLIF(?,''),location), "
                      "linkedin=COALESCE(NULLIF(?,''),linkedin), website=COALESCE(NULLIF(?,''),website), "
                      "email=COALESCE(NULLIF(?,''),email), x_handle=COALESCE(NULLIF(?,''),x_handle), updated_at=? WHERE id=?",
                      (headline, company, role, location, li, _url(website, "website"), email, x, now(), pid))
            if c.execute("SELECT 1 FROM leads WHERE product_id=? AND person_id=?", (prod["id"], pid)).fetchone():
                raise GtmError(f"{name} is already on {prod['name']}'s list", 409)
        else:
            pid = c.execute("INSERT INTO people (name, headline, company, role, location, linkedin, website, email, "
                            "x_handle, source, source_url, created_by, created_at, updated_at) VALUES "
                            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (name.strip(), headline.strip(), company.strip(), role.strip(), location.strip(), li,
                             _url(website, "website"), email.strip(), x.strip().lstrip("@"), "web", source_url,
                             actor, now(), now())).lastrowid
        n = c.execute("SELECT COUNT(*) FROM leads WHERE product_id=?", (prod["id"],)).fetchone()[0] + 1
        while c.execute("SELECT 1 FROM leads WHERE key=?", (f"{prod['prefix']}-L{n}",)).fetchone():
            n += 1
        key = f"{prod['prefix']}-L{n}"
        lid = c.execute("INSERT INTO leads (key, product_id, person_id, kind, stage, fit, why, angle, run_id, created_by, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (key, prod["id"], pid, kind, "suggested", int(fit) if fit else None, why.strip(), angle.strip(),
                         run_id, actor, now(), now())).lastrowid
        _touch(c, lid, "suggested", f"Suggested ({kind}, fit {fit or '?'}/10): {why.strip()[:300]}\nSource: {source_url}", actor)
        db._log(c, prod["id"], "lead", lid, key, actor, "created", f"Suggested {name} to pitch for {prod['name']}")
        return _lead(c, c.execute("SELECT * FROM leads WHERE id=?", (lid,)).fetchone())


def draft(ref, message: str, actor: str = "connector", channel: str = "linkedin", next_step: str = "") -> dict:
    if not (message or "").strip():
        raise GtmError("the message is empty")
    db._check(channel, ("linkedin", "email", "x", "other"), "channel")
    with tx() as c:
        _ensure(c)
        r = _get(c, ref)
        if r["stage"] not in ("approved", "drafted", "contacted", "replied", "meeting"):
            raise GtmError(f"{r['key']} is {r['stage']}: the owner approves a person before you draft", 409)
        stage = "drafted" if r["stage"] in ("approved", "drafted") else r["stage"]
        c.execute("UPDATE leads SET message=?, channel=?, stage=?, next_step=COALESCE(NULLIF(?,''),next_step), "
                  "updated_at=? WHERE id=?", (message.strip(), channel, stage, next_step, now(), r["id"]))
        _touch(c, r["id"], "drafted", ("Follow-up drafted" if stage != "drafted" else "Message drafted") +
               f" ({channel}):\n{message.strip()}", actor)
        return _lead(c, c.execute("SELECT * FROM leads WHERE id=?", (r["id"],)).fetchone(), touches=True)


def note(ref, body: str, actor: str) -> dict:
    if not (body or "").strip():
        raise GtmError("the note is empty")
    with tx() as c:
        _ensure(c)
        r = _get(c, ref)
        _touch(c, r["id"], "note", body.strip(), actor)
        return _lead(c, c.execute("SELECT * FROM leads WHERE id=?", (r["id"],)).fetchone(), touches=True)


def update(ref, actor: str, **fields) -> dict:
    cols = {"kind": "kind", "fit": "fit", "why": "why", "angle": "angle", "nextStep": "next_step",
            "nextDue": "next_due", "message": "message"}
    with tx() as c:
        _ensure(c)
        r = _get(c, ref)
        for k, v in fields.items():
            if v is None or k not in cols:
                continue
            if k == "kind":
                db._check(v, KINDS, "kind")
            if k == "fit" and not 1 <= int(v) <= 10:
                raise GtmError("fit is 1 to 10")
            if k == "nextDue" and v:
                v = db._date(v, "next due")
            c.execute(f"UPDATE leads SET {cols[k]}=?, updated_at=? WHERE id=?", (v or None if k == "nextDue" else v, now(), r["id"]))
        return _lead(c, c.execute("SELECT * FROM leads WHERE id=?", (r["id"],)).fetchone(), touches=True)


# ------------------------------------------------------------------ the owner's moves

MOVES = {  # action: (allowed from, to, touch label)
    "approve": (("suggested", "skipped"), "approved", "Approved: draft a message"),
    "skip": (OPEN, "skipped", "Skipped"),
    "sent": (("drafted", "approved", "contacted", "replied", "meeting"), "contacted", "Sent"),
    "replied": (("contacted", "drafted", "meeting"), "replied", "They replied"),
    "meeting": (("contacted", "replied"), "meeting", "Meeting booked"),
    "won": (OPEN, "won", "Won"),
    "lost": (OPEN, "lost", "Lost"),
    "reopen": (("skipped", "lost", "won"), "suggested", "Reopened"),
}


def move(ref, action: str, note_text: str = "", actor: str = "owner", due: str | None = None) -> dict:
    if action not in MOVES:
        raise GtmError(f"action must be one of: {', '.join(MOVES)}")
    allowed, to, label = MOVES[action]
    with tx() as c:
        _ensure(c)
        r = _get(c, ref)
        if r["stage"] not in allowed:
            raise GtmError(f"{r['key']} is {r['stage']}: can't {action}", 409)
        follow = int(config().get("follow_days") or 5)
        next_due = r["next_due"]
        next_step = r["next_step"]
        if action == "sent":
            next_due = due or (dt.date.today() + dt.timedelta(days=follow)).isoformat()
            next_step = "Follow up if no reply"
        elif action == "replied":
            next_due, next_step = dt.date.today().isoformat(), "Answer them (the Connector drafts a reply)"
        elif action == "meeting":
            next_due, next_step = due or next_due, "Meeting"
        elif action in ("won", "lost", "skip"):
            next_due, next_step = None, ""
        c.execute("UPDATE leads SET stage=?, next_due=?, next_step=?, owner_note=COALESCE(NULLIF(?,''),owner_note), "
                  "updated_at=? WHERE id=?", (to, next_due, next_step, note_text.strip(), now(), r["id"]))
        _touch(c, r["id"], action, label + (f": {note_text.strip()}" if note_text.strip() else ""), actor)
        p = c.execute("SELECT name FROM people WHERE id=?", (r["person_id"],)).fetchone()
        db._log(c, r["product_id"], "lead", r["id"], r["key"], actor, "updated", f"{p['name']}: {label.lower()}")
        out = _lead(c, c.execute("SELECT * FROM leads WHERE id=?", (r["id"],)).fetchone(), touches=True)
    return out


def remove_person(person_id) -> dict:
    with tx() as c:
        _ensure(c)
        c.execute("DELETE FROM touches WHERE lead_id IN (SELECT id FROM leads WHERE person_id=?)", (int(person_id),))
        c.execute("DELETE FROM leads WHERE person_id=?", (int(person_id),))
        c.execute("DELETE FROM people WHERE id=?", (int(person_id),))
    return {"removed": int(person_id)}
