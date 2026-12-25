"""Reddit: replies to fresh threads and own posts in the right subreddits, per product.

- The **Community** agent (gtm-reddit skill) finds threads where someone asks for what a product solves, and
  subreddits where an own post fits; it reads each subreddit's rules and drafts a reply or a post (`suggested`).
- **The owner approves** each one on the Reddit tab (the owner's standing rule since 2026-11-26: agents post on
  Reddit only after that click). Approve posts it through Composio with the owner's Reddit account, within safety
  limits (max per day, a gap between posts, one per subreddit per day); over a limit it waits (`queued`) and the
  scheduler posts it when allowed. The owner can also post by hand and paste the link (`posted` by hand).
- **Results:** the scheduler re-reads score and comments of posted items for 14 days and flags removals.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from . import db
from .db import GtmError, connect, now, tx

CONFIG = db.STATE / "reddit.json"
STATUSES = ("suggested", "queued", "posting", "posted", "failed", "skipped", "removed")
KINDS = ("reply", "post")
DEFAULTS = {"enabled": True, "every_hours": 12, "account": "", "username": "", "per_day": 3, "gap_minutes": 45,
            "track_days": 14, "products": {}}
# products: {pid: {"on": bool, "target": 5, "subreddits": [...], "keywords": [...], "brief": ""}}


def _read() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return {}


def _write(raw: dict) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")


def config() -> dict:
    raw = _read()
    cfg = {**DEFAULTS, **raw}
    prods = dict(raw.get("products") or {})
    for p in db.products():
        prods[p["id"]] = {"on": False, "target": 5, "subreddits": [], "keywords": [], "brief": "", **(prods.get(p["id"]) or {})}
    cfg["products"] = prods
    return cfg


def _list(v) -> list[str]:
    items = v if isinstance(v, list) else str(v or "").split(",")
    return [x.strip() for x in items if str(x).strip()]


def set_config(**changes) -> dict:
    raw = _read()
    for k, v in changes.items():
        if v is None:
            continue
        if k in ("per_day", "gap_minutes", "every_hours", "track_days"):
            v = int(v)
            if v < 0 or (k == "per_day" and v > 20):
                raise GtmError(f"{k} out of range")
        if k == "username":
            v = str(v).strip().removeprefix("u/").removeprefix("/u/")
        raw[k] = v
    _write(raw)
    return config()


def set_product(pid: str, on=None, target=None, subreddits=None, keywords=None, brief=None) -> dict:
    if pid not in {p["id"] for p in db.products()}:
        raise GtmError(f"unknown product {pid}", 404)
    raw = _read()
    cur = raw.setdefault("products", {}).setdefault(pid, {})
    if on is not None:
        cur["on"] = bool(on)
    if target is not None:
        t = int(target)
        if not 1 <= t <= 20:
            raise GtmError("target must be 1 to 20")
        cur["target"] = t
    if subreddits is not None:
        cur["subreddits"] = [re.sub(r"^/?r/", "", s) for s in _list(subreddits)]
    if keywords is not None:
        cur["keywords"] = _list(keywords)
    if brief is not None:
        cur["brief"] = str(brief).strip()[:1000]
    _write(raw)
    return config()


# ------------------------------------------------------------------ rows

def _item(r) -> dict:
    return {"id": r["id"], "key": r["key"], "productId": r["product_id"], "kind": r["kind"], "subreddit": r["subreddit"],
            "thread": {"id": r["thread_id"], "title": r["thread_title"], "url": r["thread_url"], "author": r["thread_author"],
                       "score": r["thread_score"], "comments": r["thread_comments"], "createdAt": r["thread_created"]},
            "title": r["title"], "body": r["body"], "why": r["why"], "rules": r["rules_note"], "fit": r["fit"],
            "status": r["status"], "approvedAt": r["approved_at"], "postedAt": r["posted_at"], "postedId": r["posted_id"],
            "postedUrl": r["posted_url"], "postedBy": r["posted_by"], "score": r["score"], "comments": r["comments"],
            "checkedAt": r["checked_at"], "error": r["error"], "ownerNote": r["owner_note"], "createdBy": r["created_by"],
            "createdAt": r["created_at"], "updatedAt": r["updated_at"]}


def _get(c, ref):
    ref = str(ref)
    r = c.execute("SELECT * FROM reddit_items WHERE key=? OR id=?", (ref.upper(), int(ref) if ref.isdigit() else -1)).fetchone()
    if not r:
        raise GtmError(f"no Reddit item {ref}", 404)
    return r


def items(product_id: str | None = None, status: str | None = None) -> list[dict]:
    with connect() as c:
        q, a = "SELECT * FROM reddit_items WHERE 1=1", []
        if product_id:
            q += " AND product_id=?"; a.append(product_id)
        if status:
            q += " AND status=?"; a.append(status)
        return [_item(r) for r in c.execute(q + " ORDER BY updated_at DESC", a)]


def item(ref) -> dict:
    with connect() as c:
        return _item(_get(c, ref))


def _thread_id(url_or_id: str) -> str:
    v = (url_or_id or "").strip()
    if re.fullmatch(r"t[13]_[a-z0-9]+", v):
        return v
    m = re.search(r"/comments/([a-z0-9]+)", v)
    if m:
        return "t3_" + m[1]
    raise GtmError(f"can't read a Reddit post id from {v!r} (want a /comments/ URL or t3_…)")


# ------------------------------------------------------------------ the agent's writes

def add(product_id: str, kind: str, subreddit: str, body: str, why: str, actor: str = "community", title: str = "",
        thread_url: str = "", thread_title: str = "", thread_author: str = "", thread_score=None, thread_comments=None,
        thread_created: str = "", rules: str = "", fit=None, run_id=None) -> dict:
    db._check(kind, KINDS, "kind")
    subreddit = re.sub(r"^/?r/", "", (subreddit or "").strip())
    if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", subreddit):
        raise GtmError("subreddit name looks wrong (no r/, 2-21 letters, digits, _)")
    if not (body or "").strip():
        raise GtmError("the draft is empty")
    if not (why or "").strip():
        raise GtmError("say why this fits (--why)")
    if not (rules or "").strip():
        raise GtmError("read the subreddit's rules first and sum up what matters (--rules)")
    tid = ""
    if kind == "reply":
        tid = _thread_id(thread_url)
        if not thread_title.strip():
            raise GtmError("a reply needs --thread-title")
    elif not (title or "").strip():
        raise GtmError("a post needs --title")
    if title and len(title) > 300:
        raise GtmError("Reddit titles are 300 characters max")
    with tx() as c:
        prod = db._need_product(c, product_id)
        if tid and c.execute("SELECT 1 FROM reddit_items WHERE thread_id=? AND product_id=? AND status NOT IN ('skipped')",
                             (tid, prod["id"])).fetchone():
            raise GtmError("that thread already has a draft for this product", 409)
        n = c.execute("SELECT COUNT(*) FROM reddit_items WHERE product_id=?", (prod["id"],)).fetchone()[0] + 1
        while c.execute("SELECT 1 FROM reddit_items WHERE key=?", (f"{prod['prefix']}-R{n}",)).fetchone():
            n += 1
        key = f"{prod['prefix']}-R{n}"
        c.execute("INSERT INTO reddit_items (key, product_id, kind, subreddit, thread_id, thread_title, thread_url, "
                  "thread_author, thread_score, thread_comments, thread_created, title, body, why, rules_note, fit, status, "
                  "run_id, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (key, prod["id"], kind, subreddit, tid, thread_title.strip(), thread_url.strip(), thread_author.strip(),
                   thread_score, thread_comments, thread_created, title.strip(), body.strip(), why.strip(), rules.strip(),
                   int(fit) if fit else None, "suggested", run_id, actor, now(), now()))
        db._log(c, prod["id"], "reddit", None, key, actor, "draft",
                f"Reddit {kind} drafted for r/{subreddit}: {(title or thread_title)[:80]}")
        return _item(c.execute("SELECT * FROM reddit_items WHERE key=?", (key,)).fetchone())


def edit(ref, actor: str, title=None, body=None) -> dict:
    with tx() as c:
        r = _get(c, ref)
        if r["status"] not in ("suggested", "queued", "failed"):
            raise GtmError(f"{r['key']} is {r['status']}: can't edit it now", 409)
        if title is not None:
            c.execute("UPDATE reddit_items SET title=?, updated_at=? WHERE id=?", (str(title).strip()[:300], now(), r["id"]))
        if body is not None:
            if not str(body).strip():
                raise GtmError("the draft is empty")
            c.execute("UPDATE reddit_items SET body=?, updated_at=? WHERE id=?", (str(body).strip(), now(), r["id"]))
        return _item(c.execute("SELECT * FROM reddit_items WHERE id=?", (r["id"],)).fetchone())


# ------------------------------------------------------------------ posting (only after the owner's Approve)

def _posted_today(c) -> list:
    since = (dt.datetime.now().astimezone() - dt.timedelta(hours=24)).isoformat(timespec="seconds")
    return c.execute("SELECT subreddit, posted_at FROM reddit_items WHERE posted_by='agent' AND posted_at >= ? "
                     "ORDER BY posted_at DESC", (since,)).fetchall()


def _blocker(c, subreddit: str) -> str | None:
    cfg = config()
    done = _posted_today(c)
    if len(done) >= int(cfg["per_day"]):
        return f"{cfg['per_day']} posted in the last 24 h (the daily limit)"
    if any(d["subreddit"].lower() == subreddit.lower() for d in done):
        return f"already posted in r/{subreddit} in the last 24 h"
    if done:
        last = dt.datetime.fromisoformat(done[0]["posted_at"])
        wait = last + dt.timedelta(minutes=int(cfg["gap_minutes"])) - dt.datetime.now().astimezone()
        if wait.total_seconds() > 0:
            return f"waiting {int(wait.total_seconds() // 60) + 1} min between posts"
    return None


def _find_thing(obj, prefix: str):
    """The first {name: t1_/t3_…} node in Composio's answer."""
    if isinstance(obj, dict):
        name = obj.get("name") or obj.get("fullname") or ""
        if isinstance(name, str) and name.startswith(prefix):
            return obj
        if isinstance(obj.get("id"), str) and obj["id"].startswith(prefix):
            return obj
        for v in obj.values():
            if (hit := _find_thing(v, prefix)) is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            if (hit := _find_thing(v, prefix)) is not None:
                return hit
    return None


def _account() -> str:
    from . import connections
    acc = connections.use("reddit") or config().get("account") or ""
    if acc:
        return acc
    from . import composio
    res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": "reddit", "action": "list"}]})
    accs = [a for a in ((res.get("results") or {}).get("reddit") or {}).get("accounts") or []
            if str(a.get("status", "")).lower() == "active"]
    if not accs:
        raise GtmError("Reddit isn't connected in Composio", 409)
    set_config(account=accs[0]["id"])
    return accs[0]["id"]


def _send(r) -> dict:
    from . import composio
    acc = _account()
    if r["kind"] == "reply":
        d = composio.execute("REDDIT_POST_REDDIT_COMMENT", {"thing_id": r["thread_id"], "text": r["body"]}, account=acc,
                             thought=f"Post the owner-approved Reddit reply {r['key']}")
        thing = _find_thing(d, "t1_") or {}
    else:
        d = composio.execute("REDDIT_CREATE_REDDIT_POST", {"subreddit": r["subreddit"], "title": r["title"], "kind": "self",
                                                           "text": r["body"]}, account=acc,
                             thought=f"Post the owner-approved Reddit post {r['key']}")
        thing = _find_thing(d, "t3_") or {}
    raw = json.dumps(d)
    name = thing.get("name") or (thing.get("id") if str(thing.get("id", "")).startswith(("t1_", "t3_")) else "")
    if not name:
        m = re.search(r'"(t[13]_[a-z0-9]+)"', raw)
        name = m[1] if m else ""
    link = thing.get("permalink") or thing.get("url") or ""
    if not link:
        m = re.search(r'https://www\.reddit\.com/r/[^"\s]+', raw)
        link = m[0] if m else ""
    if link.startswith("/"):
        link = "https://www.reddit.com" + link
    if not name and not link:
        raise GtmError(f"Reddit didn't confirm the post: {raw[:200]}", 502)
    return {"id": name, "url": link}


def _finish(key: str, actor: str) -> dict:
    """Send a claimed ('posting') item outside any transaction, then record the result."""
    with connect() as c:
        r = c.execute("SELECT * FROM reddit_items WHERE key=?", (key,)).fetchone()
    try:
        res = _send(r)
    except GtmError as e:
        with tx() as c:
            c.execute("UPDATE reddit_items SET status='failed', error=?, updated_at=? WHERE id=?", (str(e)[:500], now(), r["id"]))
            db._log(c, r["product_id"], "reddit", None, r["key"], actor, "run", f"Reddit {r['kind']} {r['key']} failed: {e}")
        return {"ok": False, "error": str(e)}
    with tx() as c:
        c.execute("UPDATE reddit_items SET status='posted', posted_at=?, posted_id=?, posted_url=?, posted_by='agent', "
                  "error='', updated_at=? WHERE id=?", (now(), res["id"], res["url"], now(), r["id"]))
        db._log(c, r["product_id"], "reddit", None, r["key"], actor, "shipped",
                f"Posted on r/{r['subreddit']} ({r['kind']}): {res['url'] or res['id']}")
    return {"ok": True, **res}


def approve(ref, note: str = "") -> dict:
    """The owner's OK: post now if the limits allow, else queue it."""
    with tx() as c:
        r = _get(c, ref)
        if r["status"] not in ("suggested", "failed", "queued"):
            raise GtmError(f"{r['key']} is {r['status']}", 409)
        why = _blocker(c, r["subreddit"])
        c.execute("UPDATE reddit_items SET approved_at=?, owner_note=COALESCE(NULLIF(?,''),owner_note), status=?, error=?, "
                  "updated_at=? WHERE id=?", (now(), note.strip(), "queued" if why else "posting", why or "", now(), r["id"]))
        key = r["key"]
    out = {"queued": True, "why": why} if why else _finish(key, "owner")
    return {**out, "item": item(key)}


def drain_queue() -> int:
    """Post queued (owner-approved) items as the limits allow. Called by the scheduler."""
    n = 0
    while True:
        with tx() as c:
            nxt = None
            for r in c.execute("SELECT * FROM reddit_items WHERE status='queued' ORDER BY approved_at").fetchall():
                if not _blocker(c, r["subreddit"]):
                    nxt = r["key"]
                    c.execute("UPDATE reddit_items SET status='posting', updated_at=? WHERE id=?", (now(), r["id"]))
                    break
                c.execute("UPDATE reddit_items SET error=? WHERE id=?", (_blocker(c, r["subreddit"]), r["id"]))
        if not nxt:
            return n
        if _finish(nxt, "scheduler").get("ok"):
            n += 1


def skip(ref, note: str = "") -> dict:
    with tx() as c:
        r = _get(c, ref)
        if r["status"] not in ("suggested", "queued", "failed"):
            raise GtmError(f"{r['key']} is {r['status']}", 409)
        c.execute("UPDATE reddit_items SET status='skipped', owner_note=?, updated_at=? WHERE id=?",
                  (note.strip(), now(), r["id"]))
        return _item(c.execute("SELECT * FROM reddit_items WHERE id=?", (r["id"],)).fetchone())


def posted_by_hand(ref, url: str) -> dict:
    m = re.search(r"/comments/([a-z0-9]+)(?:/[^/]*/([a-z0-9]+))?", url or "")
    if not m:
        raise GtmError("paste the link to your post or comment on reddit.com")
    pid = f"t1_{m[2]}" if m[2] else f"t3_{m[1]}"
    with tx() as c:
        r = _get(c, ref)
        c.execute("UPDATE reddit_items SET status='posted', posted_at=?, posted_id=?, posted_url=?, posted_by='owner', "
                  "error='', updated_at=? WHERE id=?", (now(), pid, url.strip(), now(), r["id"]))
        return _item(c.execute("SELECT * FROM reddit_items WHERE id=?", (r["id"],)).fetchone())


# ------------------------------------------------------------------ results

def refresh(limit: int = 25) -> int:
    """Re-read score and comments of what we posted in the last `track_days` days. Read-only."""
    from . import composio
    cfg = config()
    since = (dt.datetime.now().astimezone() - dt.timedelta(days=int(cfg["track_days"]))).isoformat(timespec="seconds")
    with connect() as c:
        rows = c.execute("SELECT * FROM reddit_items WHERE status IN ('posted','removed') AND posted_id != '' AND posted_at >= ? "
                         "ORDER BY checked_at IS NOT NULL, checked_at LIMIT ?", (since, limit)).fetchall()
    if not rows:
        return 0
    acc = _account()
    got = {}
    posts = [r["posted_id"] for r in rows if r["posted_id"].startswith("t3_")]
    if posts:
        d = composio.execute("REDDIT_GET_POSTS_BY_FULLNAME", {"fullnames": posts}, account=acc,
                             thought="Read score and comments of the owner's Reddit posts")
        for pid in posts:
            t = _find_thing(d, pid) or {}
            if t:
                got[pid] = (t.get("score"), t.get("num_comments"),
                            bool(t.get("removed_by_category")) or t.get("selftext") in ("[removed]", "[deleted]"))
    for r in rows:
        if r["posted_id"].startswith("t1_"):
            try:
                d = composio.execute("REDDIT_RETRIEVE_SPECIFIC_COMMENT", {"id": r["posted_id"]}, account=acc,
                                     thought="Read the score of the owner's Reddit comment")
            except GtmError:
                continue
            t = _find_thing(d, r["posted_id"]) or {}
            if t:
                got[r["posted_id"]] = (t.get("score"), len((t.get("replies") or {}).get("data", {}).get("children", []))
                                       if isinstance(t.get("replies"), dict) else 0, t.get("body") in ("[removed]", "[deleted]"))
    with tx() as c:
        for r in rows:
            if r["posted_id"] not in got:
                continue
            score, comments, removed = got[r["posted_id"]]
            c.execute("UPDATE reddit_items SET score=?, comments=?, checked_at=?, status=?, updated_at=? WHERE id=?",
                      (score, comments, now(), "removed" if removed else "posted", now(), r["id"]))
            if removed and r["status"] != "removed":
                db._log(c, r["product_id"], "reddit", None, r["key"], "scheduler", "data",
                        f"r/{r['subreddit']} removed {r['key']}: check the sub's rules")
    return len(got)


# ------------------------------------------------------------------ summaries for the agent and the tab

def summary() -> dict:
    cfg = config()
    all_ = items()
    per = {}
    for pid, pc in cfg["products"].items():
        mine = [i for i in all_ if i["productId"] == pid]
        posted = [i for i in mine if i["status"] == "posted"]
        per[pid] = {"on": pc["on"], "target": pc["target"], "suggested": sum(i["status"] == "suggested" for i in mine),
                    "posted": len(posted), "score": sum(i["score"] or 0 for i in posted)}
    with connect() as c:
        today = len(_posted_today(c))
    return {"config": cfg, "items": all_, "perProduct": per, "toReview": sum(i["status"] == "suggested" for i in all_),
            "queued": sum(i["status"] == "queued" for i in all_), "postedToday": today}


def plan() -> dict:
    cfg = config()
    s = summary()
    picks = []
    for pid, pc in cfg["products"].items():
        prod = next((p for p in db.products() if p["id"] == pid), None)
        if not pc["on"] or not prod or prod["status"] != "active":
            continue
        need = pc["target"] - s["perProduct"][pid]["suggested"]
        if need > 0:
            picks.append({"productId": pid, "draft": need, "subreddits": pc["subreddits"], "keywords": pc["keywords"],
                          "brief": pc["brief"]})
    return {"picks": picks, "account": cfg.get("account") or "", "username": cfg.get("username") or "",
            "recent": [{"key": i["key"], "subreddit": i["subreddit"], "kind": i["kind"], "status": i["status"],
                        "thread": i["thread"]["id"], "score": i["score"]} for i in s["items"][:60]]}


def feedback() -> list[dict]:
    """What the owner skipped (and why), what got removed, and how posted items scored."""
    out = []
    for i in items():
        if i["status"] == "skipped" or i["status"] == "removed" or (i["status"] == "posted" and i["score"] is not None):
            out.append({"key": i["key"], "productId": i["productId"], "subreddit": i["subreddit"], "kind": i["kind"],
                        "status": i["status"], "score": i["score"], "comments": i["comments"],
                        "note": i["ownerNote"], "title": i["title"] or i["thread"]["title"]})
    return out[:60]
