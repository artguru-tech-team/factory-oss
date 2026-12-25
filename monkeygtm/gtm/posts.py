"""Posts: the social creative studio (adopted from the Social Planner app, now part of MonkeyGTM).

Every few hours a `posts` run (gtm-posts skill, the Designer agent) makes a few designed posts, rotating
across products. Images come from Antigravity's image model (through T3) and are composed with code
(HTML/CSS rendered by headless Chrome). The owner scores each post out of 10 with a note; the Designer
reads those scores before every run, so the posts get better over time.

Per product a **post switch** decides what happens to a finished post:
  on  -> it is scheduled on the product's channels at the next free slot (the owner can still unschedule it)
  off -> it waits on the Posts tab until the owner presses Schedule
Publishing goes through Composio (Instagram, Facebook) or Buffer (any channel connected there).
Facebook takes the schedule itself; Instagram and Buffer posts go out from this PC at their time.

Config: state/posts.json. Media: state/posts/<KEY>/. Tables: post_channels, posts (gtm/db.py).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import db, secrets
from .db import GtmError, connect, now, tx

CONFIG = db.STATE / "posts.json"
MEDIA = db.STATE / "posts"
PLATFORMS = ("instagram", "facebook", "tiktok", "x", "threads", "linkedin")
FORMATS = {"feed": (1080, 1350), "square": (1080, 1080), "story": (1080, 1920), "landscape": (1200, 628)}
STATUSES = ("draft", "ready", "scheduled", "publishing", "published", "failed", "rejected")
DEFAULTS = {
    "enabled": True,          # the 3-hourly posts run
    "every_hours": 3,
    "per_run": 3,             # posts per run, spread across products (fewer if image limits say so)
    "lead_hours": 3,          # with the switch on, the earliest a new post goes out (time to unschedule it)
    "late_hours": 6,          # a post missed while the PC was off still goes out within this window
    "times": ["09:00", "18:30"],
    "products": {},           # {product_id: {"on": bool, "switch": bool, "times": [...]}}
    "images": {"provider": "antigravity", "status": "unknown", "checkedAt": None, "note": ""},
    # the Editor's reels lane (owner, 2026-11-30): short vertical videos, scored on the Posts tab like posts
    "reels": {"enabled": True, "every_hours": 8, "per_run": 2},
    # Daily mix (owner, 2026-12-01): every posting product (in the rotation, switch on, not on hold, channels
    # connected) gets this many posts a day, published at evenly spread slots between day_start and day_end.
    # A product can override it (`products[pid].daily`); products not posting yet get idle_daily (drafts to score).
    "daily": {"static": 1, "reel": 1, "carousel": 1},
    "idle_daily": {"static": 1, "reel": 0, "carousel": 0},
    "day_start": "09:00",
    "day_end": "21:00",
}
REEL = "reel"  # the layout value of every video post: outside the image-layout rotation
KINDS = ("static", "carousel", "reel")
CHROME = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------ config

def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def config() -> dict:
    raw = _read(CONFIG, {})
    cfg = {**DEFAULTS, **raw}
    cfg["images"] = {**DEFAULTS["images"], **(raw.get("images") or {})}
    cfg["reels"] = {**DEFAULTS["reels"], **(raw.get("reels") or {})}
    cfg["daily"] = {**DEFAULTS["daily"], **(raw.get("daily") or {})}
    cfg["idle_daily"] = {**DEFAULTS["idle_daily"], **(raw.get("idle_daily") or {})}
    prods = dict(raw.get("products") or {})
    for p in db.products():
        prods[p["id"]] = {"on": p["status"] == "active", "switch": False, **(prods.get(p["id"]) or {})}
    cfg["products"] = prods
    return cfg


def set_config(**changes) -> dict:
    raw = _read(CONFIG, {})
    for k, v in changes.items():
        if v is None:
            continue
        if k == "products":
            for pid, pv in v.items():
                db.products()  # validates the db exists
                raw.setdefault("products", {}).setdefault(pid, {}).update(pv)
        elif k == "images":
            raw.setdefault("images", {}).update(v)
        elif k in ("daily", "idle_daily"):
            raw.setdefault(k, {}).update(_mix(v))
        else:
            raw[k] = v
    for t in (raw.get("times") or []) + [raw.get("day_start") or "09:00", raw.get("day_end") or "21:00"]:
        _hm(t)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return config()


def _mix(v: dict) -> dict:
    """A daily mix {static, carousel, reel}: whole numbers 0-10."""
    out = {}
    for k, n in (v or {}).items():
        if k not in KINDS:
            raise GtmError(f"daily mix keys are {', '.join(KINDS)}, got {k!r}")
        try:
            n = int(n)
        except (TypeError, ValueError):
            raise GtmError(f"{k}: a whole number, got {n!r}")
        if not 0 <= n <= 10:
            raise GtmError(f"{k}: 0-10 a day")
        out[k] = n
    return out


def set_product(pid: str, on: bool | None = None, switch: bool | None = None, times: list | None = None,
                hold: bool | None = None, daily: dict | None = None) -> dict:
    """hold = never schedule this product's posts by itself (no 48 h auto-accept, no switch): the owner decides.
    daily = this product's posts per day by kind ({} = back to the default mix)."""
    if pid not in {p["id"] for p in db.products()}:
        raise GtmError(f"unknown product {pid}", 404)
    patch = {k: v for k, v in (("on", on), ("switch", switch), ("times", times), ("hold", hold)) if v is not None}
    if daily is not None:
        raw = _read(CONFIG, {})
        cur = ((raw.get("products") or {}).get(pid) or {}).get("daily") or {}
        patch["daily"] = {**cur, **_mix(daily)} if daily else None
    for t in times or []:
        _hm(t)
    return set_config(products={pid: patch})


def kind_of(p: dict) -> str:
    """static (one image), carousel (2+ images) or reel (a video)."""
    media = p.get("media") or []
    if p.get("layout") == REEL or (media and all(m.get("kind") == "video" for m in media)):
        return "reel"
    return "carousel" if sum(1 for m in media if m.get("kind") == "image") >= 2 else "static"


def _live_channels(pid: str, healthy: bool = False) -> list[int]:
    """Enabled channels of a product; healthy=True also leaves out broken ones (see channel_health)."""
    with connect() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM post_channels WHERE product_id=? AND enabled=1", (pid,))]
    if healthy and ids:
        bad = {cid for cid, h in channel_health().items() if h["broken"]}
        ids = [i for i in ids if i not in bad]
    return ids


BROKEN_AFTER = 3     # failures in a row on one channel: it counts as broken (a lost login, a removed account)
BROKEN_RETRY_H = 24  # a broken channel is still tried once a day, so a fixed login comes back by itself
UNSCORED_MAX = 3     # a product that isn't posting makes no new posts while this many wait unscored
# Failures that say nothing about the login: platform rate limits, platform outages, this PC's network.
# They never count toward "broken" (no reconnect task for the owner); the post is simply tried again (ACM-140).
_TRANSIENT = re.compile(r"request limit reached|rate limit|too many (calls|requests)|\(code: ?(4|17|32|613)\)|"
                        r"experiencing issues with publishing|temporar|timed? ?out|getaddrinfo|name resolution|"
                        r"connection (reset|aborted|refused)|could not resolve host|no working public link|never showed up in DNS|"
                        r"monkeygtm was closed", re.I)


def transient_error(err: str) -> bool:
    return bool(_TRANSIENT.search(err or ""))


def channel_health(now_: dt.datetime | None = None) -> dict[int, dict]:
    """{channel id: {broken, fails, lastError, lastAt}} from the latest publish results on each channel.
    Broken = the last BROKEN_AFTER results failed and the last try was less than BROKEN_RETRY_H ago."""
    n = now_ or dt.datetime.now().astimezone()
    hist: dict[int, list] = {}
    with connect() as c:
        for r in c.execute("SELECT results FROM posts WHERE results NOT IN ('', '{}') AND updated_at >= ?",
                           (db.days_ago(45),)):
            try:
                res_all = json.loads(r["results"] or "{}") or {}
            except ValueError:
                continue
            for cid, res in res_all.items():
                if isinstance(res, dict) and res.get("at") and res.get("state") in ("sent", "handed", "failed"):
                    hist.setdefault(int(cid), []).append(res)
    out = {}
    for cid, items in hist.items():
        items.sort(key=lambda x: x["at"], reverse=True)
        fails = 0
        for x in items:
            if x["state"] == "failed" and transient_error(x.get("error", "")):
                continue  # a rate limit or outage: neither a strike nor a sign it works
            if x["state"] != "failed":
                break
            fails += 1
        last = items[0]
        due = n - dt.datetime.fromisoformat(last["at"]) >= dt.timedelta(hours=BROKEN_RETRY_H)
        out[cid] = {"broken": fails >= BROKEN_AFTER and not due, "fails": fails,
                    "lastError": (last.get("error") or "") if fails else "", "lastAt": last["at"]}
    return out


def _broken_channel(ch: dict, h: dict, actor: str = "scheduler") -> None:
    """A channel just counted as broken: one owner task to reconnect it (unless one is open, or was dismissed
    in the last 7 days). Posts keep going out on the product's other channels meanwhile."""
    plat = ch["platform"].title() if ch["platform"] != "x" else "X"
    with connect() as c:
        rows = c.execute("SELECT key, status, updated_at FROM tasks WHERE product_id=? AND lower(title) LIKE '%reconnect%' "
                         "AND lower(title) LIKE ?", (ch["productId"], f"%{ch['platform'].lower()}%")).fetchall()
    week = db.days_ago(7)
    if any(r["status"] not in ("done", "canceled") or (r["status"] == "canceled" and r["updated_at"] >= week) for r in rows):
        return
    who = ch["handle"] or ch["name"]
    if ch["via"] == "buffer":
        steps = (f"- [ ] Open Buffer (https://publish.buffer.com) and go to **Channels**\n"
                 f"- [ ] Find **{plat} · {who}** and press **Reconnect**, then log in when asked\n")
    else:
        steps = (f"- [ ] Open the dashboard's **Connections** page (`#/connections`)\n"
                 f"- [ ] Find **{plat} · {who}** and press **Reconnect**, then log in when asked\n")
    err = (h.get("lastError") or "no error text").replace("\n", " ")[:300]
    desc = (f"## To do (~3 min)\n{steps}- [ ] Press **Mark done** (no note needed)\n"
            f"## When done\nNothing to send. {plat} is tried again once a day, so posts go out there by themselves once it works.\n"
            f"## Details\n{plat} failed {h.get('fails', 0)} times in a row for {who}: \"{err}\" (last try "
            f"{str(h.get('lastAt', ''))[:16].replace('T', ' ')}). Posts still go out on the product's other channels; "
            f"{plat} is skipped until it works again. Only you can log in to the account.")
    t = db.task_add(ch["productId"], f"Reconnect the {who} {plat} login (posts fail there)", actor=actor,
                    status="owner", assignee="owner", priority=2, description=desc)
    db.log(ch["productId"], f"{plat} ({who}) failed {h.get('fails', 0)} times in a row: skipped until it's reconnected ({t['key']})",
           actor=actor, action="post", entity=t["key"])


def posting(pid: str, cfg: dict | None = None) -> bool:
    """A posting product: in the rotation, post switch on, not on hold, at least one working channel connected."""
    pc = ((cfg or config())["products"].get(pid) or {})
    return bool(pc.get("on") and pc.get("switch") and not pc.get("hold") and _live_channels(pid, healthy=True))


def daily_mix(pid: str, cfg: dict | None = None) -> dict:
    """Posts per day by kind for this product: its own mix, else the default (posting) or idle mix."""
    cfg = cfg or config()
    own = (cfg["products"].get(pid) or {}).get("daily")
    base = cfg["daily"] if posting(pid, cfg) else cfg["idle_daily"]
    return {k: int({**base, **(own or {})}.get(k, 0)) for k in KINDS}


def made_today(pid: str | None = None, day: dt.date | None = None) -> dict:
    """{product: {kind: n}} of posts made on this day (rejected ones don't count)."""
    day = day or dt.date.today()
    out: dict = {}
    for p in posts(pid, limit=400):
        if p["status"] == "rejected" or not p["createdAt"]:
            continue
        if dt.datetime.fromisoformat(p["createdAt"]).astimezone().date() != day:
            continue
        k = out.setdefault(p["productId"], {x: 0 for x in KINDS})
        k[kind_of(p)] += 1
    return out


def _hm(s: str) -> dt.time:
    try:
        h, m = str(s).split(":")
        return dt.time(int(h), int(m))
    except (ValueError, TypeError):
        raise GtmError(f"time must be HH:MM, got {s!r}")


# ------------------------------------------------------------------ rows

def _channel(r) -> dict:
    return {"id": r["id"], "productId": r["product_id"], "platform": r["platform"], "name": r["name"],
            "handle": r["handle"], "via": r["via"], "account": r["account"], "externalId": r["external_id"],
            "enabled": bool(r["enabled"]), "createdAt": r["created_at"]}


def _post(r) -> dict:
    key = r["key"]
    media = json.loads(r["media"] or "[]")
    for m in media:
        f = MEDIA / key / m["file"]
        v = int(f.stat().st_mtime) if f.is_file() else 0  # a replaced file gets a new URL, so no stale browser copy
        m["url"] = f"/media/posts/{key}/{m['file']}?v={v}"
    return {"id": r["id"], "key": key, "productId": r["product_id"], "title": r["title"], "caption": r["caption"],
            "format": r["format"], "media": media, "channelIds": json.loads(r["channel_ids"] or "[]"),
            "status": r["status"], "scheduledAt": r["scheduled_at"], "publishedAt": r["published_at"],
            "results": json.loads(r["results"] or "{}"), "score": r["score"], "feedback": r["feedback"],
            "scoredAt": r["scored_at"], "selfScore": r["self_score"], "notes": r["notes"], "concept": r["concept"],
            "layout": r["layout"], "kind": kind_of({"layout": r["layout"], "media": media}), "imageSource": r["image_source"], "runId": r["run_id"], "createdBy": r["created_by"],
            "createdAt": r["created_at"], "updatedAt": r["updated_at"]}


def _get(c, ref) -> dict:
    ref = str(ref).strip()
    r = c.execute("SELECT * FROM posts WHERE key=? COLLATE NOCASE OR CAST(id AS TEXT)=?", (ref, ref)).fetchone()
    if not r:
        raise GtmError(f"no post {ref}", 404)
    return r


def post_get(ref) -> dict:
    with connect() as c:
        return _post(_get(c, ref))


def posts(product_id: str | None = None, status: str | None = None, limit: int = 200) -> list[dict]:
    q, args = "SELECT * FROM posts WHERE 1=1", []
    if product_id:
        q += " AND product_id=?"; args.append(product_id)
    if status:
        q += " AND status=?"; args.append(status)
    with connect() as c:
        return [_post(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit))]


def channels(product_id: str | None = None) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT * FROM post_channels" + (" WHERE product_id=?" if product_id else "") +
                         " ORDER BY product_id, platform", (product_id,) if product_id else ())
        return [_channel(r) for r in rows]


# ------------------------------------------------------------------ channels

def channel_add(product_id: str, platform: str, name: str, via: str = "composio", account: str = "",
                external_id: str = "", handle: str = "", enabled: bool = True) -> dict:
    db._check(platform, PLATFORMS, "platform")
    db._check(via, ("composio", "buffer"), "via")
    if via == "buffer" and not external_id:
        raise GtmError("a Buffer channel needs --external (the Buffer channel id: `gtm posts buffer`)")
    with tx() as c:
        db._need_product(c, product_id)
        dup = c.execute("SELECT id FROM post_channels WHERE product_id=? AND platform=? AND via=? AND external_id=?",
                        (product_id, platform, via, external_id)).fetchone()
        if dup:
            raise GtmError(f"that channel is already there (#{dup['id']})", 409)
        cur = c.execute("INSERT INTO post_channels (product_id, platform, name, handle, via, account, external_id, "
                        "enabled, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (product_id, platform, name.strip() or platform, handle, via, account, external_id,
                         int(enabled), now()))
        return _channel(c.execute("SELECT * FROM post_channels WHERE id=?", (cur.lastrowid,)).fetchone())


def channel_set(cid, **fields) -> dict:
    cols = {"name": "name", "handle": "handle", "account": "account", "externalId": "external_id",
            "enabled": "enabled"}
    with tx() as c:
        if not c.execute("SELECT 1 FROM post_channels WHERE id=?", (int(cid),)).fetchone():
            raise GtmError(f"no channel #{cid}", 404)
        for k, v in fields.items():
            if v is not None and k in cols:
                c.execute(f"UPDATE post_channels SET {cols[k]}=? WHERE id=?", (int(v) if k == "enabled" else v, int(cid)))
        return _channel(c.execute("SELECT * FROM post_channels WHERE id=?", (int(cid),)).fetchone())


def channel_remove(cid) -> None:
    with tx() as c:
        c.execute("DELETE FROM post_channels WHERE id=?", (int(cid),))


# ------------------------------------------------------------------ Buffer (GraphQL; free plan ~100 calls a day)

BUFFER = "https://api.buffer.com"


def _gql(query: str, variables: dict | None = None) -> dict:
    key = secrets.get("buffer-api-key")
    if not key:
        raise GtmError("Buffer isn't connected: `gtm secret set buffer-api-key`", 409)
    req = urllib.request.Request(BUFFER, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                                          "User-Agent": "monkeygtm"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        raise GtmError("Buffer rejected the API key" if e.code == 401 else f"Buffer HTTP {e.code}", 502)
    except (urllib.error.URLError, TimeoutError) as e:
        raise GtmError(f"couldn't reach Buffer: {getattr(e, 'reason', e)}", 502)
    if body.get("errors"):
        raise GtmError("Buffer: " + "; ".join(e.get("message", "") for e in body["errors"]), 502)
    return body.get("data") or {}


def buffer_channels() -> list[dict]:
    out = []
    for org in (_gql("query { account { organizations { id name } } }").get("account") or {}).get("organizations") or []:
        chs = _gql("query($input: ChannelsInput!) { channels(input: $input) { id name displayName service isDisconnected } }",
                   {"input": {"organizationId": org["id"]}}).get("channels") or []
        out += [{**ch, "organization": org["name"]} for ch in chs]
    return out


_buffer_orgs: list[str] = []


def _claimed(p: dict) -> set[str]:
    """The platform ids our other posts already hold (two posts can share a caption)."""
    with connect() as c:
        rows = c.execute("SELECT results FROM posts WHERE id!=? AND results NOT IN ('', '{}')", (p["id"],)).fetchall()
    return {str(r["id"]) for row in rows for r in json.loads(row["results"]).values() if isinstance(r, dict) and r.get("id")}


def _in_buffer(ch: dict, text: str, since: dt.datetime, taken: set[str] = frozenset()) -> dict | None:
    """This post in Buffer, or None: same text on that channel, made after `since`. Buffer can answer "aborted due to
    timeout" and post anyway (HOO-P41, P64, P67: all live on TikTok). It costs a call or two of the ~100 a day, so it's
    asked only after a real error."""
    if not _buffer_orgs:
        _buffer_orgs.extend(o["id"] for o in (_gql("query { account { organizations { id } } }").get("account") or {})
                            .get("organizations") or [])
    flat = lambda t: " ".join((t or "").split())
    hits = []
    for org in _buffer_orgs:
        after = None
        for _ in range(3):
            d = _gql("""query($input: PostsInput!, $after: String) { posts(first: 100, after: $after, input: $input) {
                edges { node { id text status sentAt externalLink } } pageInfo { hasNextPage endCursor } } }""", {
                "after": after, "input": {"organizationId": org, "sort": [{"field": "createdAt", "direction": "desc"}], "filter": {
                    "channelIds": [ch["externalId"]],
                    "createdAt": {"start": since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}}}).get("posts") or {}
            hits += [e["node"] for e in d.get("edges") or []]
            after = (d.get("pageInfo") or {}).get("endCursor")
            if not after or not d["pageInfo"].get("hasNextPage"):
                break
    hits = [h for h in reversed(hits) if flat(h["text"]) == flat(text) and h["id"] not in taken
            and h["status"] not in ("error", "draft")]
    return next((h for h in hits if h["status"] == "sent"), hits[0] if hits else None)


def _buffer_post(channel: dict, text: str, assets: list[dict], kind: str = "static") -> dict:
    """assets: [{"image": {"url"}}...] (several = a carousel) or [{"video": {"url"}}] (a reel)."""
    inp = {"channelId": channel["externalId"], "text": text, "assets": assets,
           "schedulingType": "automatic", "mode": "shareNow"}
    if channel["platform"] == "instagram":
        inp["metadata"] = {"instagram": {"type": {"carousel": "carousel", "reel": "reel"}.get(kind, "post"),
                                         "shouldShareToFeed": True}}
    start = dt.datetime.now().astimezone()
    try:
        d = _gql("""mutation($input: CreatePostInput!) { createPost(input: $input) {
            ... on PostActionSuccess { post { id status } } ... on MutationError { message } } }""",
                 {"input": inp}).get("createPost") or {}
        if not d.get("post"):
            raise GtmError(d.get("message") or "Buffer didn't create the post", 502)
        pid = d["post"]["id"]
    except GtmError as e:
        if not re.search(r"timed? ?out|couldn't reach Buffer|Buffer HTTP 5", str(e), re.I):
            raise  # a clear no
        time.sleep(20)  # no answer isn't a no: is it there?
        hit = _in_buffer(channel, text, start - dt.timedelta(minutes=2))
        if not hit:
            raise
        pid = hit["id"]
    return _buffer_wait(pid)


def _buffer_wait(pid: str) -> dict:
    """Follow a post in Buffer until it's out."""
    post, waited = None, 0
    for at in (15, 30, 60, 90, 120, 180, 300, 450, 600):  # Buffer sends it a little later; check sparingly
        time.sleep(at - waited)
        waited = at
        try:
            post = _gql("query($input: PostInput!) { post(input: $input) { id status sentAt externalLink error { message } } }",
                        {"input": {"id": pid}}).get("post")
        except GtmError:
            continue
        if post and post.get("status") == "sent":
            return {"id": pid, "link": post.get("externalLink") or ""}
        if post and post.get("status") == "error":
            raise GtmError(f"Buffer couldn't publish it: {(post.get('error') or {}).get('message', '')}", 502)
    raise GtmError(f"still {(post or {}).get('status', 'processing')} in Buffer after 10 minutes: check Buffer", 502)


# ------------------------------------------------------------------ discovery (what the owner has connected)

TOOLKITS = {"instagram": "instagram", "facebook": "facebook", "tiktok": "tiktok", "x": "twitter",
            "threads": "threads", "linkedin": "linkedin"}


def discover() -> dict:
    """Connected accounts we could post to: Composio (per platform) and Buffer channels. Read-only."""
    out = {"composio": {}, "buffer": [], "errors": []}
    try:
        from . import composio
        res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {
            "toolkits": [{"name": t, "action": "list"} for t in TOOLKITS.values()]}).get("results") or {}
        for plat, tk in TOOLKITS.items():
            accs = []
            for a in (res.get(tk) or {}).get("accounts") or []:
                if str(a.get("status", "")).lower() != "active":
                    continue
                u = a.get("user_info") or {}
                accs.append({"id": a.get("id", ""), "alias": a.get("alias") or "", "userId": str(u.get("id") or ""),
                             "info": u.get("username") and "@" + u["username"] or u.get("name") or a.get("alias") or ""})
            out["composio"][plat] = accs
    except GtmError as e:
        out["errors"].append(f"Composio: {e}")
    try:
        out["buffer"] = buffer_channels() if secrets.get("buffer-api-key") else []
    except GtmError as e:
        out["errors"].append(f"Buffer: {e}")
    return out


# ------------------------------------------------------------------ making posts

def _next_key(c, product_id: str) -> str:
    prefix = c.execute("SELECT prefix FROM products WHERE id=?", (product_id,)).fetchone()["prefix"]
    n = c.execute("SELECT COUNT(*) FROM posts WHERE product_id=?", (product_id,)).fetchone()[0] + 1
    while c.execute("SELECT 1 FROM posts WHERE key=?", (f"{prefix}-P{n}",)).fetchone():
        n += 1
    return f"{prefix}-P{n}"


def render(html_file: str | Path, out: str | Path, fmt: str = "feed", scale: float = 1) -> Path:
    """Screenshot an HTML file at the format's size with headless Chrome (fonts and images loaded)."""
    if fmt not in FORMATS:
        raise GtmError(f"format must be one of: {', '.join(FORMATS)}")
    w, h = FORMATS[fmt]
    exe = next((p for p in CHROME if Path(p).is_file()), None) or shutil.which("chrome")
    if not exe:
        raise GtmError("Chrome or Edge is needed to render posts", 409)
    html_file, out = Path(html_file).resolve(), Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--virtual-time-budget=8000",
                    "--run-all-compositor-stages-before-draw", f"--force-device-scale-factor={scale}",
                    f"--window-size={w},{h}", f"--screenshot={out}", html_file.as_uri()],
                   check=True, capture_output=True, timeout=120, creationflags=_NO_WINDOW)
    if not out.is_file():
        raise GtmError("Chrome made no screenshot", 502)
    return out


_URL = re.compile(r"(?:https?://)?(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?![a-z0-9@-])(?:/[^\s?#]*)?(?:\?[^\s#]*)?(?:#\S*)?", re.I)


def clean_caption(text: str) -> str:
    """The owner's rule (chat #10, 26 Nov 2026): links in post captions look clean. No utm_ tags, no
    https://, no www.: 'initech.example/pricing'. Facebook and Instagram still show up as referrers in GA4."""
    def fix(m: re.Match) -> str:
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:!)»":
            tail, url = url[-1] + tail, url[:-1]
        if "?" not in url and "://" not in url and not url.lower().startswith("www."):
            return m.group(0)  # already clean
        p = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
        host = p.netloc.lower().removeprefix("www.")
        path = "" if p.path in ("", "/") else p.path
        out = host + path + ("?" + urllib.parse.urlencode(q) if q else "") + ("#" + p.fragment if p.fragment else "")
        return out + tail
    return _URL.sub(fix, text or "")


def post_add(product_id: str, title: str, caption: str, files: list[str], fmt: str = "feed", concept: str = "",
             notes: str = "", image_source: str = "", self_score: int | None = None, run_id=None,
             actor: str = "designer", auto_schedule: bool = True, layout: str = "") -> dict:
    """Store a finished post. Files (PNG/JPG/MP4) are copied into state/posts/<KEY>/.
    auto_schedule=False lets the CLI schedule through the dashboard process (it keeps the media tunnel open)."""
    if fmt not in FORMATS:
        raise GtmError(f"format must be one of: {', '.join(FORMATS)}")
    if not files:
        raise GtmError("a post needs at least one image or video (--file)")
    paths = [Path(f).resolve() for f in files]
    for p in paths:
        if not p.is_file():
            raise GtmError(f"no such file: {p}", 404)
        if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov"):
            raise GtmError(f"{p.name}: use PNG, JPG, WebP or MP4")
    if self_score is not None and not 1 <= int(self_score) <= 10:
        raise GtmError("self score is 1–10")
    if layout not in LAYOUTS and layout != REEL:
        raise GtmError(f"--layout must be one of: {', '.join(LAYOUTS)}, or {REEL} for a video (see `gtm posts plan`)")
    if layout == REEL and not all(Path(f).suffix.lower() in (".mp4", ".mov") for f in files):
        raise GtmError("a reel is an MP4 (or MOV) only")
    if layout != REEL and any(Path(f).suffix.lower() in (".mp4", ".mov") for f in files):
        raise GtmError("a video is a reel: use --layout reel")
    if len(files) > 10:
        raise GtmError("a carousel has 2 to 10 slides")
    with tx() as c:
        db._need_product(c, product_id)
        used = recent_layouts(product_id, c)
        if layout != REEL and layout in used:
            raise GtmError(f"{product_id} used the '{layout}' layout in its last {LAYOUT_GAP} posts: pick another "
                           f"(free now: {', '.join(x for x in LAYOUTS if x not in used)})", 409)
        key = _next_key(c, product_id)
        folder = MEDIA / key
        folder.mkdir(parents=True, exist_ok=True)
        media = []
        for i, p in enumerate(paths, 1):
            name = f"{i}{p.suffix.lower()}"
            shutil.copyfile(p, folder / name)
            media.append({"file": name, "kind": "video" if p.suffix.lower() in (".mp4", ".mov") else "image"})
        chans = [r["id"] for r in c.execute("SELECT id FROM post_channels WHERE product_id=? AND enabled=1", (product_id,))]
        ts = now()
        cur = c.execute(
            "INSERT INTO posts (key, product_id, title, caption, format, media, channel_ids, status, results, concept, "
            "notes, image_source, self_score, run_id, created_by, created_at, updated_at, layout) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, product_id, title.strip(), clean_caption(caption).strip(), fmt, json.dumps(media), json.dumps(chans), "ready", "{}",
             concept, notes, image_source, self_score, run_id, actor, ts, ts, layout))
        db._log(c, product_id, "post", cur.lastrowid, key, actor, "post", f"Made post {key}: {title.strip()}")
        pid = cur.lastrowid
    p = post_get(pid)
    pc = config()["products"].get(product_id, {})
    if auto_schedule and pc.get("switch") and not pc.get("hold") and p["channelIds"]:
        try:
            return schedule(key, actor=actor)
        except GtmError as e:
            db.log(product_id, f"{key} made, but couldn't be scheduled: {e}", actor=actor, action="post", entity=None)
    return p


def post_update(ref, actor: str = "designer", **fields) -> dict:
    cols = {"title": "title", "caption": "caption", "concept": "concept", "notes": "notes", "channelIds": "channel_ids"}
    with tx() as c:
        r = _get(c, ref)
        if r["status"] in ("publishing", "published"):
            raise GtmError(f"{r['key']} is {r['status']}: it can't change now", 409)
        for k, v in fields.items():
            if v is None or k not in cols:
                continue
            if k == "channelIds":
                v = json.dumps([int(x) for x in v])
            if k == "caption":
                v = clean_caption(v)
            c.execute(f"UPDATE posts SET {cols[k]}=?, updated_at=? WHERE id=?", (v, now(), r["id"]))
        return _post(_get(c, r["id"]))


def score(ref, value: int, feedback: str = "") -> dict:
    """The owner's grade (1–10) and note. The Designer reads these before every run."""
    value = int(value)
    if not 1 <= value <= 10:
        raise GtmError("score is 1–10")
    with tx() as c:
        r = _get(c, ref)
        c.execute("UPDATE posts SET score=?, feedback=?, scored_at=?, updated_at=? WHERE id=?",
                  (value, feedback.strip(), now(), now(), r["id"]))
        db._log(c, r["product_id"], "post", r["id"], r["key"], "owner", "scored",
                f"Scored {r['key']} {value}/10" + (f": {feedback.strip()[:120]}" if feedback.strip() else ""))
        return _post(_get(c, r["id"]))


def slot_times(pid: str, cfg: dict | None = None) -> list[str]:
    """Publishing times for one day: the product's own times when it set enough of them, else as many slots as its
    daily mix, evenly spread from day_start to day_end (3 a day: 09:00, 15:00, 21:00)."""
    cfg = cfg or config()
    own = (cfg["products"].get(pid) or {}).get("times") or []
    n = sum(daily_mix(pid, cfg).values()) if posting(pid, cfg) else 0
    if own and len(own) >= n:
        return sorted(own)
    if n <= len(cfg["times"]) and not own:
        return sorted(cfg["times"])
    a, b = _hm(cfg["day_start"]), _hm(cfg["day_end"])
    a_m, b_m = a.hour * 60 + a.minute, b.hour * 60 + b.minute
    step = (b_m - a_m) / max(n - 1, 1)
    return [f"{int(a_m + i * step) // 60:02d}:{int(a_m + i * step) % 60:02d}" for i in range(n)]


def _slots(pid: str, start: dt.datetime, days: int = 21):
    times = slot_times(pid)
    for d in range(days):
        day = start.date() + dt.timedelta(days=d)
        for t in times:
            yield dt.datetime.combine(day, _hm(t), tzinfo=start.tzinfo)


def next_slot(pid: str, after: dt.datetime | None = None) -> dt.datetime:
    cfg = config()
    base = (after or dt.datetime.now().astimezone()) + dt.timedelta(hours=float(cfg["lead_hours"]))
    with connect() as c:
        taken = {r[0][:16] for r in c.execute("SELECT scheduled_at FROM posts WHERE product_id=? AND scheduled_at IS NOT NULL "
                                              "AND status IN ('scheduled','publishing','published')", (pid,))}
    for s in _slots(pid, base):
        if s > base and s.isoformat()[:16] not in taken:
            return s
    raise GtmError("no free slot in the next 3 weeks", 409)


def schedule(ref, at: str | None = None, actor: str = "owner") -> dict:
    """Put a post on its channels' calendar. Facebook gets it now (it schedules natively);
    Instagram and Buffer channels are published from this PC at that time."""
    p = post_get(ref)
    if p["status"] in ("published", "publishing", "scheduled"):
        raise GtmError(f"{p['key']} is already {p['status']}", 409)
    if not p["channelIds"]:
        raise GtmError(f"{p['key']} has no channels: add one for {p['productId']} (`gtm posts channel add`)", 409)
    when = dt.datetime.fromisoformat(at).astimezone() if at else next_slot(p["productId"])
    if when < dt.datetime.now().astimezone() + dt.timedelta(minutes=15):
        raise GtmError("pick a time at least 15 minutes ahead")
    out = {cid: r for cid, r in p["results"].items() if r.get("state") in OUT}  # a second try only fills the gaps
    with tx() as c:
        c.execute("UPDATE posts SET status='scheduled', scheduled_at=?, results=?, updated_at=? WHERE id=?",
                  (when.isoformat(timespec="minutes"), json.dumps(out), now(), p["id"]))
        db._log(c, p["productId"], "post", p["id"], p["key"], actor, "post",
                f"Scheduled {p['key']} for {when.strftime('%a %d %b %H:%M')}")
    p = post_get(p["id"])
    _handoff(p)
    return post_get(p["id"])


def unschedule(ref, actor: str = "owner") -> dict:
    p = post_get(ref)
    if p["status"] != "scheduled":
        raise GtmError(f"{p['key']} isn't scheduled", 409)
    notes = []
    for cid, res in p["results"].items():  # posts already handed to Facebook: delete them there
        if res.get("state") == "handed" and res.get("platform") == "facebook" and res.get("id"):
            try:
                from . import composio
                composio.execute("FACEBOOK_DELETE_POST", {"post_id": res["id"]}, account=res.get("account", ""),
                                 thought=f"Owner unscheduled {p['key']}: remove its scheduled Facebook post")
            except GtmError as e:
                notes.append(f"Facebook: delete it by hand in Meta Business Suite ({e})")
    with tx() as c:
        c.execute("UPDATE posts SET status='ready', scheduled_at=NULL, results='{}', updated_at=? WHERE id=?",
                  (now(), p["id"]))
        db._log(c, p["productId"], "post", p["id"], p["key"], actor, "post",
                f"Unscheduled {p['key']}" + (f". {' '.join(notes)}" if notes else ""))
    return post_get(p["id"])


def reject(ref, actor: str = "owner") -> dict:
    p = post_get(ref)
    if p["status"] == "scheduled":
        unschedule(ref, actor)
    if p["status"] in ("publishing", "published"):
        raise GtmError(f"{p['key']} is already out", 409)
    with tx() as c:
        c.execute("UPDATE posts SET status='rejected', updated_at=? WHERE id=?", (now(), p["id"]))
    return post_get(p["id"])


# ------------------------------------------------------------------ publishing

OUT = ("sent", "handed")  # a channel that has the post
RETRY_MIN = 20  # no public link (Cloudflare trouble): the post keeps its slot. Tried again as soon as links work, else this often
WARM_HOURS = 3  # the tunnel is open this long before a post's time: on a slow day its address takes that long to exist
STUCK_MIN = 45  # "publishing" this long with nothing new saved: the app was closed in the middle of it
_active: set[int] = set()  # posts this process is publishing right now


def _no_link(res: dict) -> bool:
    """This channel never got the post: our temporary link didn't work, so trying again can't post it twice."""
    from . import share
    return res.get("state") == "failed" and (res.get("error") or "").startswith(share.NO_LINK)


def _last_miss(p: dict) -> dt.datetime | None:
    """When this post last failed for want of a public link, at or after its time (None: it didn't)."""
    if not p["scheduledAt"]:
        return None
    slot = dt.datetime.fromisoformat(p["scheduledAt"])
    ats = [dt.datetime.fromisoformat(r["at"]) for r in p["results"].values() if _no_link(r) and r.get("at")]
    return max((a for a in ats if a >= slot), default=None)


def _sending(p: dict, ch: dict) -> None:
    """Saved just before the platform is asked to publish. If the app is closed now, we know it may be out."""
    _save_result(p["id"], ch["id"], {"state": "sending", "platform": ch["platform"], "at": now()})


def _channel_get(cid) -> dict | None:
    with connect() as c:
        r = c.execute("SELECT * FROM post_channels WHERE id=?", (int(cid),)).fetchone()
        return _channel(r) if r else None


def _first_image(p: dict) -> Path | None:
    m = next((m for m in p["media"] if m["kind"] == "image"), None)
    return MEDIA / p["key"] / m["file"] if m else None


def _images(p: dict) -> list[Path]:
    return [MEDIA / p["key"] / m["file"] for m in p["media"] if m["kind"] == "image"]


def _video(p: dict) -> Path | None:
    m = next((m for m in p["media"] if m["kind"] == "video"), None)
    return MEDIA / p["key"] / m["file"] if m else None


def _jpeg(img: Path, fit45: bool = False) -> Path:
    """Instagram takes JPEG: a cached .jpg copy of a PNG/WebP slide (white behind any transparency).
    fit45: Instagram's feed refuses images taller than 4:5 (a 9:16 story image), so pad it to 4:5 with its own
    edge colour. The image itself is only placed, never cropped or stretched (the product stays as it is)."""
    try:
        from PIL import Image
    except ImportError:
        return img
    im0 = Image.open(img)
    tall = fit45 and im0.height / im0.width > 1.25 + 1e-3
    if img.suffix.lower() in (".jpg", ".jpeg") and not tall:
        return img
    out = img.parent / "_jpg" / (img.stem + ("-45" if tall else "") + ".jpg")
    if out.is_file() and out.stat().st_mtime >= img.stat().st_mtime:
        return out
    out.parent.mkdir(exist_ok=True)
    im = im0
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    im = im.convert("RGB")
    if tall:
        w = round(im.height * 0.8)
        px = [im.getpixel((x, y)) for x in (0, im.width - 1) for y in (0, im.height // 2, im.height - 1)]
        edge = tuple(sorted(c[i] for c in px)[len(px) // 2] for i in range(3))
        canvas = Image.new("RGB", (w, im.height), edge)
        canvas.paste(im, ((w - im.width) // 2, 0))
        im = canvas
    im.save(out, "JPEG", quality=92)
    return out


def _save_result(pid: int, cid, res: dict) -> None:
    with tx() as c:
        r = c.execute("SELECT results FROM posts WHERE id=?", (pid,)).fetchone()
        results = json.loads(r["results"] or "{}")
        results[str(cid)] = res
        c.execute("UPDATE posts SET results=?, updated_at=? WHERE id=?", (json.dumps(results), now(), pid))


def _handoff(p: dict) -> None:
    """At scheduling time: give Facebook channels the post with its time (Facebook publishes it, PC on or off)."""
    when = dt.datetime.fromisoformat(p["scheduledAt"])
    for cid in p["channelIds"]:
        ch = _channel_get(cid)
        if not ch or ch["via"] != "composio" or ch["platform"] != "facebook":
            continue
        if (p["results"].get(str(cid)) or {}).get("state") in OUT:
            continue
        kind = kind_of(p)
        if kind == "carousel":
            continue  # Facebook's multi-photo post can't be scheduled: it goes out from this PC at its time
        if kind == "reel":
            try:
                from . import composio, share
                d = composio.execute("FACEBOOK_CREATE_VIDEO_POST", {
                    "page_id": ch["externalId"], "file_url": share.public_url(_video(p)), "title": p["title"][:250],
                    "description": clean_caption(p["caption"]), "published": False,
                    "scheduled_publish_time": int(when.timestamp())},
                    account=ch["account"], thought=f"Schedule reel {p['key']} on the owner's Page")
                _save_result(p["id"], cid, {"state": "handed", "platform": "facebook", "account": ch["account"],
                                            "id": d.get("post_id") or d.get("id"), "at": now()})
            except GtmError as e:
                _save_result(p["id"], cid, {"state": "failed", "platform": "facebook", "error": str(e)[:400], "at": now()})
            continue
        img = _first_image(p)
        try:
            from . import composio, share
            args = {"page_id": ch["externalId"], "message": clean_caption(p["caption"]), "published": False,
                    "scheduled_publish_time": int(when.timestamp())}
            for attempt in range(3):  # Facebook sometimes can't fetch a fresh tunnel link: new link, try again
                if img:
                    args["url"] = share.public_url(img)
                try:
                    d = composio.execute("FACEBOOK_CREATE_PHOTO_POST" if img else "FACEBOOK_CREATE_POST", args,
                                         account=ch["account"], thought=f"Schedule post {p['key']} on the owner's Page")
                    break
                except GtmError as e:
                    if not img or attempt == 2 or "retrieve the image" not in str(e):
                        raise
                    if attempt == 1:
                        share.stop()  # second miss: a whole new tunnel hostname
                    time.sleep(20)
            _save_result(p["id"], cid, {"state": "handed", "platform": "facebook", "account": ch["account"],
                                        "id": d.get("post_id") or d.get("id"), "at": now()})
        except GtmError as e:
            _save_result(p["id"], cid, {"state": "failed", "platform": "facebook", "error": str(e)[:400], "at": now()})


def _on_instagram(p: dict, ch: dict) -> dict | None:
    """This post on the Instagram account itself, or None. Instagram can answer "Application request limit reached
    (code: 4)" and publish anyway (ACM-P58, P67, P68, P70: all live), so an error never proves a post isn't out.
    It's ours when the caption is the same, it's newer than the post, and no other post of ours has claimed it. If it's
    there twice, the first one counts."""
    from . import composio
    flat = lambda t: " ".join((t or "").split())
    stamp = lambda m: dt.datetime.fromisoformat(m["timestamp"]).astimezone()
    cap, made = flat(clean_caption(p["caption"])), dt.datetime.fromisoformat(p["createdAt"]).astimezone()
    if not cap:
        return None
    taken, after, found = _claimed(p), None, None
    for _ in range(5):  # newest first, 20 a page, back to the day the post was made
        d = composio.execute("INSTAGRAM_GET_IG_USER_MEDIA", {
            "ig_user_id": ch["externalId"], "fields": "id,timestamp,permalink,caption", "limit": 20,
            **({"after": after} if after else {})}, account=ch["account"])
        rows = d.get("data") or []
        for m in rows:
            if flat(m.get("caption")) == cap and stamp(m) >= made and str(m["id"]) not in taken:
                found = {"state": "sent", "id": m["id"], "link": m.get("permalink", ""),
                         "at": stamp(m).isoformat(timespec="seconds")}
        after = ((d.get("paging") or {}).get("cursors") or {}).get("after")
        if not rows or not after or stamp(rows[-1]) < made:
            break
    return found


def _publish_one(p: dict, ch: dict) -> dict:
    """One post on one channel. Kinds: static (one image), carousel (2-10 images), reel (one MP4)."""
    from . import composio, share
    kind, img, imgs, vid = kind_of(p), _first_image(p), _images(p), _video(p)
    cap = clean_caption(p["caption"])
    before = p["results"].get(str(ch["id"])) or {}
    again = before.get("state") in ("failed", "skipped", "sending")  # a second try: is it out already?
    if ch["via"] == "buffer":
        if again and not _no_link(before):  # can't look: it raises, better late than twice
            hit = _in_buffer(ch, cap, dt.datetime.fromisoformat(p["createdAt"]), _claimed(p))
            if hit and hit["status"] != "sent":
                hit = {**hit, "externalLink": _buffer_wait(hit["id"])["link"]}
            if hit:
                at = hit.get("sentAt") and dt.datetime.fromisoformat(hit["sentAt"]).astimezone().isoformat(timespec="seconds")
                return {"state": "sent", "id": hit["id"], "link": hit.get("externalLink") or "", **({"at": at} if at else {})}
        if kind == "reel":
            assets = [{"video": {"url": share.public_url(vid)}}]
        else:
            assets = [{"image": {"url": share.public_url(_jpeg(i))}} for i in imgs]
        if ch["platform"] in ("instagram", "tiktok") and not assets:
            raise GtmError(f"{ch['platform']} needs an image or a video")
        _sending(p, ch)
        r = _buffer_post(ch, cap, assets, kind)
        return {"state": "sent", "id": r["id"], "link": r["link"]}
    if ch["platform"] == "instagram":
        thought = f"Publish post {p['key']} on the owner's Instagram (scheduled from the Posts tab)"
        if again:
            try:
                out = _on_instagram(p, ch)
            except GtmError:
                if not _no_link(before):
                    raise  # can't tell: better late than twice
                out = None
            if out:
                return out
        if kind == "carousel":
            cont = composio.execute("INSTAGRAM_CREATE_CAROUSEL_CONTAINER", {
                "ig_user_id": ch["externalId"], "caption": cap,
                "child_image_urls": [share.public_url(_jpeg(i, fit45=True)) for i in imgs]}, account=ch["account"], thought=thought)
        elif kind == "reel":
            cont = composio.execute("INSTAGRAM_POST_IG_USER_MEDIA", {
                "ig_user_id": ch["externalId"], "media_type": "REELS", "video_url": share.public_url(vid),
                "caption": cap, "share_to_feed": True}, account=ch["account"], thought=thought)
        else:
            if not img:
                raise GtmError("Instagram needs an image")
            cont = composio.execute("INSTAGRAM_POST_IG_USER_MEDIA", {"ig_user_id": ch["externalId"],
                                    "image_url": share.public_url(_jpeg(img, fit45=True)), "caption": cap},
                                    account=ch["account"], thought=thought)
        _sending(p, ch)
        try:
            d = composio.execute("INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH", {
                "ig_user_id": ch["externalId"], "creation_id": cont.get("id") or cont.get("creation_id"),
                "max_wait_seconds": 300 if kind == "reel" else 120, "poll_interval_seconds": 10 if kind == "reel" else 3},
                account=ch["account"], thought=thought)
        except GtmError:
            for wait in (0, 15):  # it can take a few seconds to show up
                time.sleep(wait)
                try:
                    out = _on_instagram(p, ch)
                except GtmError:
                    out = None  # the next try looks first
                if out:
                    return out
            raise
        link = ""
        try:
            link = composio.execute("INSTAGRAM_GET_IG_MEDIA", {"ig_media_id": d.get("id"), "fields": "permalink"},
                                    account=ch["account"]).get("permalink", "")
        except GtmError:
            pass
        return {"state": "sent", "id": d.get("id"), "link": link}
    if ch["platform"] == "facebook":  # carousels always; statics and reels only when the hand-off failed
        thought = f"Publish post {p['key']} on the owner's Page"
        if kind == "carousel":
            tool, args = "FACEBOOK_CREATE_MULTI_PHOTO_POST", {
                "page_id": ch["externalId"], "message": cap, "photo_urls": [share.public_url(i) for i in imgs]}
        elif kind == "reel":
            tool, args = "FACEBOOK_CREATE_VIDEO_POST", {
                "page_id": ch["externalId"], "file_url": share.public_url(vid), "title": p["title"][:250],
                "description": cap, "published": True}
        else:
            tool = "FACEBOOK_CREATE_PHOTO_POST" if img else "FACEBOOK_CREATE_POST"
            args = {"page_id": ch["externalId"], "message": cap, "published": True}
            if img:
                args["url"] = share.public_url(img)
        _sending(p, ch)
        d = composio.execute(tool, args, account=ch["account"], thought=thought)
        return {"state": "sent", "id": d.get("post_id") or d.get("id")}
    raise GtmError(f"{ch['platform']} through Composio isn't wired yet: connect it in Buffer instead")


# Errors that mean the platform couldn't download our temporary link, not that the channel is broken (HOO-35).
_MEDIA_MISS = ("could not fetch", "could not be fetched", "retrieve the image", "missing or invalid image",
               "could not be read", "getaddrinfo")  # public_url itself already tries 3 tunnels


def _publish_with_retry(p: dict, ch: dict) -> dict:
    """_publish_one, tried again when the platform couldn't fetch the media link: once on the same tunnel (a new address
    can take long to exist), then on a fresh one."""
    from . import share
    for attempt in range(3):
        try:
            return _publish_one(p, ch)
        except GtmError as e:
            if attempt == 2 or not any(m in str(e).lower() for m in _MEDIA_MISS):
                raise
            if attempt == 1:
                share.stop()  # the next public_url starts (and checks) a whole new tunnel
            time.sleep(20)


def publish(ref, actor: str = "scheduler") -> dict:
    """Publish a post on every channel that hasn't got it yet."""
    p = post_get(ref)
    if p["status"] in ("published", "rejected"):
        raise GtmError(f"{p['key']} is {p['status']}", 409)
    if p["id"] in _active:
        raise GtmError(f"{p['key']} is already going out", 409)
    _active.add(p["id"])
    try:
        return _publish(p, actor)
    finally:
        _active.discard(p["id"])


def _publish(p: dict, actor: str) -> dict:
    missed = _last_miss(p)
    with tx() as c:
        c.execute("UPDATE posts SET status='publishing', updated_at=? WHERE id=?", (now(), p["id"]))
    health = channel_health()
    live = []  # the channels this post is for that still exist and are switched on
    for cid in p["channelIds"]:
        ch = _channel_get(cid)
        if not ch or not ch["enabled"]:
            continue  # removed or switched off by the owner: not counted for or against the post
        live.append(cid)
        res = p["results"].get(str(cid)) or {}
        if res.get("state") in OUT:
            continue
        h = health.get(int(cid)) or {}
        if h.get("broken"):  # failed again and again: skip it (retried once a day) rather than fail every post
            _save_result(p["id"], cid, {"state": "skipped", "platform": ch["platform"], "at": now(),
                                        "error": f"skipped: {ch['platform']} failed {h['fails']} times in a row"})
            try:
                _broken_channel(ch, h, actor)
            except Exception:
                pass
            continue
        retry = h.get("fails", 0) >= BROKEN_AFTER  # a broken channel's once-a-day try: a miss doesn't fail the post
        try:
            out = _publish_with_retry(p, ch)
            _save_result(p["id"], cid, {"at": now(), **out, "platform": ch["platform"]})
        except Exception as e:  # one channel failing never stops the others
            _save_result(p["id"], cid, {"state": "failed", "platform": ch["platform"], "error": str(e)[:400], "at": now(),
                                        **({"retry": True} if retry else {})})
            if retry:
                try:
                    _broken_channel(ch, {**h, "fails": h["fails"] + 1, "lastError": str(e)[:300], "lastAt": now()}, actor)
                except Exception:
                    pass
    p = post_get(p["id"])
    vals = [p["results"].get(str(c)) or {} for c in live]
    tried = [v for v in vals if v.get("state") != "skipped" and not v.get("retry")]
    ok = bool(tried) and all(v.get("state") in OUT for v in tried)  # a skipped broken channel doesn't fail it
    skipped = [v.get("platform", "") for v in vals if v.get("state") == "skipped" or v.get("retry")]
    left = [v for v in tried if v.get("state") not in OUT]
    wait = bool(left and p["scheduledAt"]) and all(_no_link(v) for v in left)  # nothing wrong with the post: it keeps its slot
    out_at = max((v["at"] for v in vals if v.get("state") == "sent"), default=now())  # now, or when it really went out
    with tx() as c:
        c.execute("UPDATE posts SET status=?, published_at=?, updated_at=? WHERE id=?",
                  ("published" if ok else "scheduled" if wait else "failed", out_at if ok else None, now(), p["id"]))
        if wait and not missed:  # said once, not at every try
            db._log(c, p["productId"], "post", p["id"], p["key"], actor, "post",
                    f"{p['key']} waits: no public link for its {'video' if p['kind'] == 'reel' else 'picture'} right now "
                    "(Cloudflare). It goes out as soon as one works")
        elif not wait:
            bad = [f"{v.get('platform')}: {v.get('error', '')[:120]}" for v in vals if v.get("state") in ("failed", "skipped")]
            db._log(c, p["productId"], "post", p["id"], p["key"], actor, "posted" if ok else "post-failed",
                    (f"Posted {p['key']}" + (f" (skipped broken {', '.join(skipped)})" if skipped else "")) if ok
                    else f"{p['key']} didn't go out: {'; '.join(bad) or 'no working channel'}")
    return post_get(p["id"])


AUTO_ACCEPT_HOURS = 48  # owner, 2026-11-29: a post waiting this long is accepted and scheduled by itself
_accept_failed: set[str] = set()


def auto_accept(now_: dt.datetime | None = None) -> list[str]:
    """Posts waiting on the Posts tab for over 48 h are accepted: scheduled at the next free slot, when the
    product has social channels connected. Without channels they stay where they are (the owner can download them)."""
    n = now_ or dt.datetime.now().astimezone()
    cutoff = (n - dt.timedelta(hours=AUTO_ACCEPT_HOURS)).isoformat(timespec="seconds")
    with connect() as c:
        rows = list(c.execute("SELECT id, key, product_id, channel_ids FROM posts WHERE status='ready' AND created_at<? "
                              "ORDER BY created_at", (cutoff,)))
        live = {}
        for r in c.execute("SELECT product_id, id FROM post_channels WHERE enabled=1"):
            live.setdefault(r[0], []).append(r[1])
    held = {k for k, v in config()["products"].items() if (v or {}).get("hold")}
    done = []
    for r in rows:
        if r["product_id"] in held:
            continue
        chans = live.get(r["product_id"]) or []
        if not chans:
            continue
        if not json.loads(r["channel_ids"] or "[]"):  # made before its channels were connected
            with tx() as c:
                c.execute("UPDATE posts SET channel_ids=?, updated_at=? WHERE id=?", (json.dumps(chans), now(), r["id"]))
        try:
            schedule(r["key"], actor="scheduler")
        except GtmError as e:
            if r["key"] not in _accept_failed:  # say it once, not every minute
                _accept_failed.add(r["key"])
                db.log(r["product_id"], f"{r['key']} waited 48 h but couldn't be scheduled: {e}", actor="scheduler",
                       action="post", entity=None)
            continue
        db.log(r["product_id"], f"{r['key']} waited over 48 h: accepted and scheduled by itself", actor="scheduler",
               action="post", entity=None)
        done.append(r["key"])
    return done


def _unstick(n: dt.datetime) -> None:
    """Posts left on "publishing" by an app that was closed. Nothing was being sent: back in the queue. Something was:
    it may be out already, so it stops for a look rather than risk posting twice."""
    for p in posts(status="publishing"):
        if p["id"] in _active or n - dt.datetime.fromisoformat(p["updatedAt"]) < dt.timedelta(minutes=STUCK_MIN):
            continue
        cut = {cid: r for cid, r in p["results"].items() if r.get("state") == "sending"}
        for cid, r in cut.items():
            _save_result(p["id"], cid, {**r, "state": "failed", "at": now(), "error":
                         f"MonkeyGTM was closed while this was going out: look at {r.get('platform')} before posting it again"})
        back = not cut and bool(p["scheduledAt"])
        with tx() as c:
            c.execute("UPDATE posts SET status=?, updated_at=? WHERE id=?", ("scheduled" if back else "failed", now(), p["id"]))
            db._log(c, p["productId"], "post", p["id"], p["key"], "scheduler", "post" if back else "post-failed",
                    f"{p['key']} was cut off when MonkeyGTM closed: " + ("trying it again" if back else
                    f"check {', '.join(r.get('platform', '') for r in cut.values()) or 'its channels'}, it may be out already"))


def publish_due(now_: dt.datetime | None = None) -> list[str]:
    """Called by the scheduler every minute: accept posts waiting over 48 h, then publish scheduled posts whose
    time has come."""
    n = now_ or dt.datetime.now().astimezone()
    auto_accept(n)
    _unstick(n)
    late = dt.timedelta(hours=float(config()["late_hours"]))
    done = []
    todo = lambda p: [c for c in p["channelIds"] if (p["results"].get(str(c)) or {}).get("state") not in OUT]
    queue = [(p, dt.datetime.fromisoformat(p["scheduledAt"])) for p in posts(status="scheduled")]
    from . import share
    links = any(at - n < dt.timedelta(hours=WARM_HOURS) and todo(p) for p, at in queue) and share.warm()
    for p, at in queue:
        if at > n:
            continue
        pending = todo(p)
        if not pending:  # everything was handed to the platforms: it's out
            with tx() as c:
                c.execute("UPDATE posts SET status='published', published_at=?, updated_at=? WHERE id=?",
                          (p["scheduledAt"], now(), p["id"]))
            done.append(p["key"])
            continue
        missed = _last_miss(p)
        if n - at > late:  # too late (PC off, or no public link all that time): a new slot rather than stale copy
            why = "had no public link for too long (Cloudflare)" if missed else "missed its slot (PC off)"
            with tx() as c:
                c.execute("UPDATE posts SET status='ready', scheduled_at=NULL, updated_at=? WHERE id=?", (now(), p["id"]))
                db._log(c, p["productId"], "post", p["id"], p["key"], "scheduler", "post-failed",
                        f"{p['key']} {why}; it's back on the Posts tab to schedule again")
            continue
        if missed and not links and n - missed < dt.timedelta(minutes=RETRY_MIN):
            continue
        if publish(p["key"])["status"] == "published":
            done.append(p["key"])
    return done


# ------------------------------------------------------------------ the run: what to make, and what we learned

STYLES = ("gemini", "code", "both")  # rotation for products with a brand kit (owner, 2026-11-26)


def style_of(image_source: str) -> str:
    """gemini = an AI image is the post; code = HTML/CSS only; both = AI image composed with a coded UI or layout."""
    s = (image_source or "").lower()
    if s.startswith("both") or s.startswith("hybrid"):
        return "both"
    return "code" if not s or s.startswith("code") else "gemini"


def next_style(product_id: str) -> str | None:
    """With a brand kit, alternate gemini / code / both: the style used least in the last 3 posts, oldest first."""
    from . import products
    try:
        if not (products.brand_dir(product_id) / "tokens.json").exists():
            return None
    except GtmError:
        return None
    with connect() as c:
        recent = [style_of(r[0]) for r in c.execute(
            "SELECT image_source FROM posts WHERE product_id=? ORDER BY created_at DESC LIMIT 3", (product_id,))]
    return min(STYLES, key=lambda st: (recent.count(st), -(recent.index(st) if st in recent else 9)))


# Design templates (owner, 2026-11-28: "never the same post template twice for a product").
# Every post names one; a product can't reuse a layout from its last LAYOUT_GAP posts.
LAYOUTS = {
    "photo-hero": "full-bleed image, headline in a band or scrim at one edge",
    "split": "image on one half, text or UI on the other (vertical or diagonal cut)",
    "big-number": "one giant number fills the post, a short line of context",
    "ui-mock": "the product's real UI as the hero, in a phone or browser frame",
    "ranked-list": "a numbered list or leaderboard of 3-5 rows",
    "versus": "two columns compared: A vs B, before/after, myth vs fact",
    "chart": "a bar, line or progress chart is the hero",
    "quote": "a big pull quote or testimonial with who said it",
    "type-poster": "bold typography only, no image: one strong statement",
    "collage": "3-5 cards, cut-outs or screenshots layered and tilted",
    "checklist": "steps or ticks: how-to, what you need, a mini guide",
    "question": "a big question with answer options or a poll look",
}
LAYOUT_GAP = 6


def recent_layouts(product_id: str, c=None) -> list[str]:
    """The layouts of a product's last LAYOUT_GAP posts (rejected ones don't count), newest first."""
    q = ("SELECT layout FROM posts WHERE product_id=? AND status!='rejected' AND layout NOT IN ('','reel') "
         "ORDER BY created_at DESC LIMIT ?")
    if c is not None:
        return [r[0] for r in c.execute(q, (product_id, LAYOUT_GAP))]
    with connect() as c2:
        return [r[0] for r in c2.execute(q, (product_id, LAYOUT_GAP))]


def next_layout(product_id: str) -> str:
    """The layout this product used longest ago (or never), so each post looks different from the last ones."""
    with connect() as c:
        last = {r[0]: r[1] for r in c.execute(
            "SELECT layout, MAX(created_at) FROM posts WHERE product_id=? AND status!='rejected' AND layout NOT IN ('','reel') "
            "GROUP BY layout", (product_id,))}
    names = list(LAYOUTS)
    return min(names, key=lambda x: (last.get(x) or "", names.index(x)))


def quota(kinds: tuple = KINDS, cfg: dict | None = None) -> list[dict]:
    """What's still owed today, one item per post: [{productId, kind, posting}], posting products first, then
    round-robin across products (least recent post first), so one run covers several products."""
    cfg = cfg or config()
    today = made_today()
    prods = [p for p in db.products() if (cfg["products"].get(p["id"]) or {}).get("on")]
    with connect() as c:
        last = {r[0]: r[1] for r in c.execute("SELECT product_id, MAX(created_at) FROM posts GROUP BY product_id")}
    unscored = _unscored()
    owed = {}
    for pr in prods:
        if not posting(pr["id"], cfg) and unscored.get(pr["id"], 0) >= UNSCORED_MAX:
            continue  # its posts only wait to be scored: no new ones until the owner scores some (see plan()["skipped"])
        mix, done = daily_mix(pr["id"], cfg), today.get(pr["id"], {})
        left = [(k, mix[k] - done.get(k, 0)) for k in kinds if mix[k] - done.get(k, 0) > 0]
        items = []
        while any(n > 0 for _, n in left):  # alternate kinds: static, carousel, static...
            for i, (k, n) in enumerate(left):
                if n > 0:
                    items.append(k)
                    left[i] = (k, n - 1)
        if items:
            owed[pr["id"]] = items
    order = sorted(owed, key=lambda pid: (not posting(pid, cfg), last.get(pid) or ""))
    out, i = [], 0
    while any(owed.values()):
        for pid in order:
            if owed[pid]:
                out.append({"productId": pid, "kind": owed[pid].pop(0), "posting": posting(pid, cfg)})
        i += 1
    return out


def _unscored() -> dict[str, int]:
    """{product: posts waiting on the Posts tab (ready or draft) that the owner hasn't scored yet}."""
    with connect() as c:
        return {r[0]: r[1] for r in c.execute("SELECT product_id, COUNT(*) FROM posts WHERE status IN ('ready','draft') "
                                              "AND score IS NULL GROUP BY product_id")}


def plan() -> dict:
    """What this posts run makes: up to `per_run` image posts (static or carousel) from today's quota
    (owner, 2026-12-01: each posting product gets its daily mix, e.g. 1 static + 1 carousel + 1 reel)."""
    cfg = config()
    with connect() as c:
        last = {r[0]: r[1] for r in c.execute("SELECT product_id, MAX(created_at) FROM posts WHERE layout!='reel' "
                                              "GROUP BY product_id")}
        waiting = {r[0]: r[1] for r in c.execute(
            "SELECT product_id, COUNT(*) FROM posts WHERE status IN ('ready','draft') GROUP BY product_id")}
        recent = {}
        for r in c.execute("SELECT key, product_id, layout, concept, media FROM posts WHERE status!='rejected' "
                           "AND layout!='reel' ORDER BY created_at DESC"):
            lst = recent.setdefault(r["product_id"], [])
            if len(lst) < 4:
                m = (json.loads(r["media"] or "[]") or [{}])[0].get("file", "")
                lst.append({"key": r["key"], "layout": r["layout"], "concept": r["concept"],
                            "file": str(MEDIA / r["key"] / m) if m else ""})
    prods = [p for p in db.products() if (cfg["products"].get(p["id"]) or {}).get("on")]
    picks = quota(("static", "carousel"), cfg)[:int(cfg["per_run"])]
    chans = channels()
    today = made_today()
    unscored = _unscored()
    health = channel_health()
    skipped = [{"productId": p["id"], "why": f"{unscored[p['id']]} posts wait unscored and it isn't posting yet: "
                                             "no new ones until the owner scores some"}
               for p in prods if not posting(p["id"], cfg) and unscored.get(p["id"], 0) >= UNSCORED_MAX]
    broken = [{"productId": ch["productId"], "channel": f"{ch['platform']}:{ch['handle'] or ch['name']}",
               "fails": health[ch["id"]]["fails"]} for ch in chans if ch["enabled"] and (health.get(ch["id"]) or {}).get("broken")]
    return {"perRun": cfg["per_run"], "picks": picks, "images": cfg["images"], "layouts": LAYOUTS,
            "skipped": skipped, "brokenChannels": broken,
            "products": {p["id"]: {"switch": bool((cfg["products"].get(p["id"]) or {}).get("switch")),
                                   "posting": posting(p["id"], cfg), "daily": daily_mix(p["id"], cfg),
                                   "madeToday": today.get(p["id"], {k: 0 for k in KINDS}),
                                   "slots": slot_times(p["id"], cfg) if posting(p["id"], cfg) else [],
                                   "hold": bool((cfg["products"].get(p["id"]) or {}).get("hold")),
                                   "style": next_style(p["id"]), "layout": next_layout(p["id"]),
                                   "avoidLayouts": recent_layouts(p["id"]), "recent": recent.get(p["id"], []),
                                   "waiting": waiting.get(p["id"], 0), "lastPost": last.get(p["id"]),
                                   "channels": [f"{ch['platform']}:{ch['handle'] or ch['name']} ({ch['via']})"
                                                for ch in chans if ch["productId"] == p["id"] and ch["enabled"]]}
                         for p in prods}}


def reels_plan() -> dict:
    """What the Editor's reels run makes: `per_run` reels, rotating across the products in the posts rotation
    (least recent reel first). For each: its last reels with their scores, and its best-scored image posts,
    which are the proven concepts to turn into motion."""
    cfg = config()
    rc = cfg["reels"]
    prods = [p for p in db.products() if (cfg["products"].get(p["id"]) or {}).get("on")]
    with connect() as c:
        last = {r[0]: r[1] for r in c.execute(
            "SELECT product_id, MAX(created_at) FROM posts WHERE layout='reel' GROUP BY product_id")}
        info = {}
        for p in prods:
            reels = [dict(key=r["key"], title=r["title"], concept=r["concept"], score=r["score"], note=r["feedback"],
                          file=str(MEDIA / r["key"] / (json.loads(r["media"] or "[]") or [{}])[0].get("file", "")))
                     for r in c.execute("SELECT * FROM posts WHERE product_id=? AND layout='reel' AND status!='rejected' "
                                        "ORDER BY created_at DESC LIMIT 4", (p["id"],))]
            best = [dict(key=r["key"], title=r["title"], concept=r["concept"], score=r["score"], note=r["feedback"],
                         file=str(MEDIA / r["key"] / (json.loads(r["media"] or "[]") or [{}])[0].get("file", "")))
                    for r in c.execute("SELECT * FROM posts WHERE product_id=? AND score>=7 ORDER BY score DESC, "
                                       "scored_at DESC LIMIT 4", (p["id"],))]
            info[p["id"]] = {"recentReels": reels, "best": best, "lastReel": last.get(p["id"]),
                             "posting": posting(p["id"], cfg), "reelsPerDay": daily_mix(p["id"], cfg)["reel"],
                             "hold": bool((cfg["products"].get(p["id"]) or {}).get("hold"))}
    picks = [q["productId"] for q in quota(("reel",), cfg)][:int(rc["per_run"])] if rc.get("enabled") else []
    return {"perRun": rc["per_run"], "everyHours": rc["every_hours"], "enabled": rc["enabled"], "picks": picks,
            "products": info}


def feedback(product_id: str | None = None, limit: int = 12, kind: str | None = None) -> dict:
    """The owner's scores: averages (recent vs before), best and worst with their notes, and unscored posts.
    kind: None = everything, 'reel' = videos only, 'image' = image posts only."""
    keep = lambda p: kind is None or (p["layout"] == REEL) == (kind == "reel")
    scored = [p for p in posts(product_id, limit=400) if p["score"] and keep(p)]
    scored.sort(key=lambda p: p["scoredAt"] or "", reverse=True)
    avg = lambda xs: round(sum(p["score"] for p in xs) / len(xs), 1) if xs else None
    by_product = {}
    for p in scored:
        by_product.setdefault(p["productId"], []).append(p)
    pick = lambda p: {k: p[k] for k in ("key", "productId", "title", "score", "selfScore", "feedback", "concept",
                                        "imageSource", "format", "layout")}
    return {"count": len(scored), "avgRecent": avg(scored[:10]), "avgBefore": avg(scored[10:30]),
            "perProduct": {k: {"avg": avg(v), "n": len(v)} for k, v in by_product.items()},
            "best": [pick(p) for p in sorted(scored[:40], key=lambda p: -p["score"])[:3]],
            "worst": [pick(p) for p in sorted(scored[:40], key=lambda p: p["score"])[:3]],
            "recent": [pick(p) for p in scored[:limit]],
            "unscored": len([p for p in posts(product_id, limit=400)
                             if not p["score"] and p["status"] != "rejected" and keep(p)])}


def note_images(status: str, note: str = "") -> dict:
    """The run records what the image model allowed this time (ok, limited, down)."""
    return set_config(images={"status": status, "note": note[:300],
                              "checkedAt": dt.datetime.now().astimezone().isoformat(timespec="seconds")})["images"]


def summary() -> dict:
    """For the dashboard: settings, channels, posts and the score trend."""
    cfg = config()
    conf = {k: cfg[k] for k in ("enabled", "every_hours", "per_run", "times", "lead_hours", "products", "images",
                                "daily", "idle_daily", "day_start", "day_end", "reels")}
    conf["mix"] = {p["id"]: {"daily": daily_mix(p["id"], cfg), "posting": posting(p["id"], cfg),
                             "custom": bool((cfg["products"].get(p["id"]) or {}).get("daily")),
                             "slots": slot_times(p["id"], cfg) if posting(p["id"], cfg) else []}
                   for p in db.products()}
    conf["madeToday"] = made_today()
    return {"config": conf,
            "channels": channels(), "posts": posts(limit=120), "feedback": feedback(),
            "buffer": bool(secrets.get("buffer-api-key")), "paidImages": _paid_images()}


def _paid_images() -> dict:
    try:
        from . import images
        return images.spend()
    except Exception:
        return {}


# ------------------------------------------------------------------ connecting channels (the owner's dialog)

COMPOSIO_PLATFORMS = ("instagram", "facebook")  # the ones we publish to through Composio; the rest go through Buffer
BUFFER_SERVICES = {"instagram": "instagram", "facebook": "facebook", "tiktok": "tiktok", "twitter": "x", "x": "x",
                   "threads": "threads", "linkedin": "linkedin"}


def available() -> dict:
    """Every account the owner could link to a product, with who already uses it. Never returns tokens."""
    linked = {}
    for ch in channels():
        linked.setdefault((ch["via"], ch["platform"], ch["externalId"]), []).append(ch["productId"])
    out, errors = [], []
    try:
        from . import composio
        res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {
            "toolkits": [{"name": TOOLKITS[p], "action": "list"} for p in COMPOSIO_PLATFORMS]}).get("results") or {}
        for plat in COMPOSIO_PLATFORMS:
            for a in (res.get(TOOLKITS[plat]) or {}).get("accounts") or []:
                if str(a.get("status", "")).lower() != "active":
                    continue
                acc, u = a.get("id", ""), a.get("user_info") or {}
                if plat == "instagram":
                    uid = str(u.get("id") or "")
                    handle = "@" + u["username"] if u.get("username") else ""
                    out.append({"via": "composio", "platform": plat, "account": acc, "externalId": uid,
                                "name": handle or u.get("name") or acc, "handle": handle,
                                "picture": u.get("profile_picture_url") or "", "linkedTo": linked.get(("composio", plat, uid), [])})
                else:  # one Facebook login manages several Pages: each Page is a channel
                    try:
                        pages = composio.execute("FACEBOOK_LIST_MANAGED_PAGES", {}, account=acc,
                                                 thought="List the owner's Facebook Pages to link one to a product")
                    except GtmError as e:
                        errors.append(f"Facebook ({acc}): {e}")
                        continue
                    for pg in (pages.get("data") if isinstance(pages, dict) else pages) or []:
                        pid = str(pg.get("id") or "")
                        out.append({"via": "composio", "platform": plat, "account": acc, "externalId": pid,
                                    "name": f"{pg.get('name', pid)} (Page)", "handle": "",
                                    "picture": ((pg.get("picture") or {}).get("data") or {}).get("url", ""),
                                    "linkedTo": linked.get(("composio", plat, pid), [])})
    except GtmError as e:
        errors.append(f"Composio: {e}")
    if secrets.get("buffer-api-key"):
        try:
            for ch in buffer_channels():
                plat = BUFFER_SERVICES.get(str(ch.get("service", "")).lower())
                if not plat or ch.get("isDisconnected"):
                    continue
                out.append({"via": "buffer", "platform": plat, "account": ch.get("organization", ""), "externalId": ch["id"],
                            "name": ch.get("displayName") or ch.get("name") or ch["id"],
                            "handle": "@" + ch["name"] if ch.get("name") else "", "picture": "",
                            "linkedTo": linked.get(("buffer", plat, ch["id"]), [])})
        except GtmError as e:
            errors.append(f"Buffer: {e}")
    used = {ch["account"] for ch in channels()}
    seen, uniq = {}, []
    for x in out:  # two Facebook logins can manage the same Page: keep one, preferring the login already in use
        k = (x["via"], x["platform"], x["externalId"])
        if k not in seen:
            seen[k] = len(uniq); uniq.append(x)
        elif x["account"] in used and uniq[seen[k]]["account"] not in used:
            uniq[seen[k]] = x
    out = uniq
    return {"accounts": out, "errors": errors, "buffer": bool(secrets.get("buffer-api-key")),
            "composioPlatforms": list(COMPOSIO_PLATFORMS)}


def connect_link(platform: str) -> dict:
    """A Composio sign-in link to connect a new Instagram or Facebook account (opens in the owner's browser)."""
    if platform not in COMPOSIO_PLATFORMS:
        raise GtmError(f"connect {platform} in Buffer (publish.buffer.com), then refresh", 400)
    from . import composio
    res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {
        "toolkits": [{"name": TOOLKITS[platform], "action": "add"}]}).get("results") or {}
    r = res.get(TOOLKITS[platform]) or {}
    url = r.get("redirect_url") or r.get("redirectUrl") or ""
    if not url:
        for v in r.values() if isinstance(r, dict) else []:
            if isinstance(v, str) and v.startswith("https://"):
                url = v
                break
    if not url:
        raise GtmError(f"Composio gave no sign-in link: {str(r)[:200]}", 502)
    return {"url": url}
