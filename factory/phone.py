"""The factory on a phone: pairing, the phone's session, its daily digest notice.

One installed app talks to one instance: everything here reads and writes phones.json in the bound instance's home.

Pairing (Settings > People & instances > Phones on the desktop, the owner signed in there):
  1. The desktop asks for a request (new_request): a request id `r` for the QR link <instance>/pair?r=<r> and a
     8-character code (XXXX-XXXX) to type instead. Neither signs anyone in: they only name the request. Good for PAIR_TTL, once.
  2. The phone opens the link (any QR scanner) or types the code (start). The request gets a 2-digit number that the
     phone shows, and the phone gets a claim cookie. A second phone on the same request cancels it.
  3. The desktop owner picks the number the phone shows among three (confirm), or presses Deny (deny). A wrong
     number or Deny cancels the request.
  4. The phone, polling with its claim (status), gets its session: a random token in an HttpOnly cookie. Only hashes
     of r, the code, the claim and the session are stored.
A session ends after SESSION_DAYS unused, when the phone signs out, or when the desktop removes it.

The digest notice (run_digest, cron): once a day at the phone's chosen local time, one Web Push with no payload; the
app's service worker then fetches the digest (digest_data: yesterday's CI runs and merged PRs, UTC day) and shows it.
Nothing else sends a notice.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets as pysecrets
import struct
import threading
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, sources, store, team
from .store import FactoryError

STATE = "phones.json"
LOCK = "phones.lock"
DIGEST_REL = "phone-digest.json"
DIGEST_RETRY = timedelta(minutes=10)
DIGEST_LOCK = "phone-digest.lock"
VAPID_REL = os.path.join("secrets", "phone-vapid")
VAPID_LOCK = "phone-vapid.lock"
PAIR_TTL = timedelta(minutes=5)
CLAIM_GRACE = timedelta(seconds=60)  # after the desktop confirms, the phone's next poll picks up its session
SESSION_DAYS = 30
TOUCH_EVERY = timedelta(hours=1)  # a session's last use is written at most this often
MAX_CLIENTS = 500  # clients kept in the attempts file: past it the oldest go (a code is 1.1e12 wide: a reset counter buys nothing)
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U
CODE_LEN = 8
MAX_CODE_TRIES = 10  # typed codes (any outcome) from one client in one PAIR_TTL: then its codes are refused until the window passes
KEEP = timedelta(days=SESSION_DAYS)  # how long a closed request or a removed phone stays (it says "removed")
DEFAULT_TIME = "08:00"
PUSH_HOSTS = ("fcm.googleapis.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")
GONE = (404, 410)  # what a push service answers for a subscription that no longer exists
CI_BAD = ("failure", "timed_out", "startup_failure")

EXPIRED = "This pairing request expired. On your computer: Settings › Phones › Add a phone for a new one."
USED = "This pairing request was already used, so it is cancelled. Ask the dashboard for a new one."
REFUSED = "Your computer refused this phone: the number did not match, or someone pressed Deny. This request is cancelled."
WRONG_CODE = "Wrong code. Check the 8 characters on your computer."
TOO_MANY = "Too many codes tried. Wait 5 minutes, then ask the dashboard for a new code."


class Refused(Exception):
    """A phone request that may not go on: status, body."""

    def __init__(self, status, body):
        super().__init__(body.get("error", ""))
        self.status, self.body = status, body


def _h(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _dt(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _now(now):
    return (now or datetime.now(timezone.utc)).replace(microsecond=0)


def _load():
    st = store.read(STATE, {})
    if not isinstance(st, dict):
        raise FactoryError(f"{STATE} must be an object")
    for k in ("requests", "phones"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def _prune(st, now):
    st["requests"] = {k: q for k, q in st["requests"].items() if _dt(q["at"]) + KEEP > now}
    st["phones"] = {k: p for k, p in st["phones"].items()
                    if _dt(p.get("removed") or p["last"]) + KEEP > now}


def _expired(q, now):
    return now >= _dt(q["at"]) + PAIR_TTL


def _close(q, state, now):
    q["state"], q["closed"] = state, store.iso(now)


# ---------- desktop side ----------

def new_request(by, now=None):
    """A pairing request for the desktop: {id, r, code, expires}. by is who asked: {"email"} or {"key": True}.
    r and the code are returned once and stored only as hashes."""
    now = _now(now)
    if by.get("key"):
        by = {**by, "kid": _kid()}  # the key it was paired with: another key, another machine owner
    with store.lock(LOCK):
        st = _load()
        _prune(st, now)
        live = {q["code"] for q in st["requests"].values() if q["state"] in ("new", "scanned")}
        code = next(c for c in iter(lambda: "".join(pysecrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN)), None) if _h(c) not in live)
        r = pysecrets.token_urlsafe(16)
        rid = _h(r)[:16]
        st["requests"][rid] = {"r": _h(r), "code": _h(code), "at": store.iso(now), "state": "new", "by": by}
        store.write(STATE, st)
    return {"id": rid, "r": r, "code": f"{code[:4]}-{code[4:]}", "expires": store.iso(now + PAIR_TTL)}


def confirm(rid, number, now=None):
    """The desktop owner picked `number`: the request is approved when it is the phone's, else cancelled."""
    now = _now(now)
    with store.lock(LOCK):
        st = _load()
        q = st["requests"].get(rid) if isinstance(rid, str) else None
        if not q or q["state"] != "scanned":
            return 409, {"error": "No phone is waiting on this pairing request."}
        if _expired(q, now):
            _close(q, "expired", now)
            store.write(STATE, st)
            return 410, {"error": "This pairing request expired: add the phone again."}
        if not isinstance(number, int) or isinstance(number, bool) or not hmac.compare_digest(str(number), str(q["number"])):
            _close(q, "refused", now)
            store.write(STATE, st)
            return 409, {"error": "Wrong number: the request is cancelled and the phone stays signed out.", "state": "refused"}
        q["state"], q["approved"] = "approved", store.iso(now)
        store.write(STATE, st)
    return 200, {"state": "approved"}


def deny(rid, now=None):
    """Deny, or cancel a request nobody scanned yet."""
    now = _now(now)
    with store.lock(LOCK):
        st = _load()
        q = st["requests"].get(rid) if isinstance(rid, str) else None
        if not q or q["state"] not in ("new", "scanned", "approved"):
            return 409, {"error": "This pairing request is already closed."}
        _close(q, "refused", now)
        store.write(STATE, st)
    return 200, {"state": "refused"}


def remove(pid, now=None):
    """Remove a phone: its next request is refused and the app wipes what it saved."""
    now = _now(now)
    with store.lock(LOCK):
        st = _load()
        p = st["phones"].get(pid) if isinstance(pid, str) else None
        if not p or p.get("removed"):
            return 404, {"error": "No such phone."}
        p["removed"] = store.iso(now)
        p.pop("push", None)
        store.write(STATE, st)
    return 200, {"removed": pid}


def listing(now=None):
    """Settings > People & instances > Phones: open requests (with the three numbers once a phone scanned) and paired phones."""
    now = _now(now)
    st = _load()
    reqs = []
    for rid, q in st["requests"].items():
        if q["state"] in ("new", "scanned") and not _expired(q, now):
            reqs.append({"id": rid, "state": q["state"], "at": q["at"], "expires": store.iso(_dt(q["at"]) + PAIR_TTL),
                         **({"device": q.get("ua", ""), "scanned": q.get("scanned"), "choices": q["choices"]}
                            if q["state"] == "scanned" else {})})
        elif q.get("closed") and _dt(q["closed"]) + PAIR_TTL > now:
            reqs.append({"id": rid, "state": q["state"], "at": q["at"]})
    phones = [{"id": pid, "device": p.get("ua", ""), "at": p["at"], "last": p["last"], "push": bool(p.get("push"))}
              for pid, p in st["phones"].items() if not p.get("removed")]
    return {"requests": sorted(reqs, key=lambda x: x["at"], reverse=True),
            "phones": sorted(phones, key=lambda x: x["at"], reverse=True)}


# ---------- phone side ----------

ATTEMPTS = "phone-code-attempts.json"  # in the machine's home, not an instance's: switching the instance id in the URL resets nothing
ATTEMPTS_LOCK = "phone-code-attempts.lock"


def code_limit(client, now=None):
    """Counts one typed code from `client`, whatever it turns out to be (wrong, expired, used or right), and raises
    Refused(429) when it is the MAX_CODE_TRIES + 1st in PAIR_TTL. A refused try is not counted, so the window ends.
    Per client, so a stranger cannot lock the owner out of pairing. Kept in a file: a restart does not reset it."""
    now = _now(now)
    with store.bind(store.root()), store.lock(ATTEMPTS_LOCK):
        try:
            seen = store.read(ATTEMPTS, {})
        except FactoryError:  # a damaged file starts the count again; it is rewritten below
            seen = {}
        seen = seen if isinstance(seen, dict) else {}
        cut = store.iso(now - PAIR_TTL)
        seen = {c: ts for c, ts in ((c, [t for t in ts if isinstance(t, str) and t > cut])
                                    for c, ts in seen.items() if isinstance(ts, list)) if ts}
        times = seen.get(client, [])
        if len(times) >= MAX_CODE_TRIES:
            store.write(ATTEMPTS, seen)
            raise Refused(429, {"error": TOO_MANY})
        seen[client] = times + [store.iso(now)]
        for c in sorted(seen, key=lambda c: seen[c][-1])[:max(0, len(seen) - MAX_CLIENTS)]:  # ended windows are gone already: the oldest next
            del seen[c]
        store.write(ATTEMPTS, seen)


def start(r=None, code=None, ua="", now=None):
    """The phone opened the QR link (r) or typed the code. Returns (number, claim token); raises Refused."""
    now = _now(now)
    with store.lock(LOCK):
        st = _load()
        _prune(st, now)
        if code is not None:
            code = re.sub(r"[\s-]", "", code).upper() if isinstance(code, str) else ""  # case, dash and spaces do not matter
            hit = next((q for q in st["requests"].values() if q["state"] == "new" and not _expired(q, now) and q["code"] == _h(code)),
                       None) if re.fullmatch(f"[{CODE_ALPHABET}]{{{CODE_LEN}}}", code) else None
            if hit is None:  # unknown, closed, expired, or already scanned: one answer, so no code can be told apart from another
                raise Refused(400, {"error": WRONG_CODE})
        else:
            hit = next((q for q in st["requests"].values() if isinstance(r, str) and q["r"] == _h(r)), None)
            if hit is None:
                raise Refused(410, {"error": EXPIRED})
        if _expired(hit, now):
            if hit["state"] in ("new", "scanned"):
                _close(hit, "expired", now)
                store.write(STATE, st)
            raise Refused(410, {"error": EXPIRED})
        if hit["state"] != "new":  # scanned twice, or a second phone: nobody gets in on it
            if hit["state"] in ("scanned", "approved"):  # the link is unguessable: reuse cancels it
                _close(hit, "refused", now)
                store.write(STATE, st)
            raise Refused(410, {"error": EXPIRED if hit["state"] == "expired" else USED})
        number = 10 + pysecrets.randbelow(90)
        decoys = set()
        while len(decoys) < 2:
            d = 10 + pysecrets.randbelow(90)
            if d != number:
                decoys.add(d)
        claim = pysecrets.token_urlsafe(32)
        hit.update(state="scanned", number=number, choices=sorted(decoys | {number}), claim=_h(claim),
                   ua=_device(ua), scanned=store.iso(now))
        store.write(STATE, st)
    return number, claim


def status(claim, now=None):
    """The phone polls with its claim. Returns ({"state": "waiting", "number"}, None) or ({"state": "paired"},
    session token); raises Refused when the request is closed."""
    now = _now(now)
    with store.lock(LOCK):
        st = _load()
        q = next((x for x in st["requests"].values() if claim and x.get("claim") == _h(claim)), None)
        if q is None:
            raise Refused(410, {"error": "No pairing in progress on this phone. Start again."})
        if q["state"] == "scanned":
            if not _expired(q, now):
                return {"state": "waiting", "number": q["number"]}, None
            _close(q, "expired", now)
            store.write(STATE, st)
            raise Refused(410, {"error": EXPIRED})
        if q["state"] == "approved" and now <= _dt(q["approved"]) + CLAIM_GRACE:
            token = pysecrets.token_urlsafe(32)
            pid = _h(token)[:12]
            st["phones"][pid] = {"token": _h(token), "by": q["by"], "ua": q.get("ua", ""), "at": store.iso(now), "last": store.iso(now)}
            q["pid"] = pid
            _close(q, "used", now)
            store.write(STATE, st)
            return {"state": "paired"}, token
        if q["state"] == "used" and now <= _dt(q["closed"]) + CLAIM_GRACE:  # the answer with the session got lost on the way:
            p = st["phones"].get(q.get("pid"))                              # the claim is the phone's own secret, so it gets a new
            if p and not p.get("removed") and not p.get("used"):            # session, if the first one was never used
                token = pysecrets.token_urlsafe(32)
                p["token"] = _h(token)
                store.write(STATE, st)
                return {"state": "paired"}, token
        if q["state"] == "approved":
            _close(q, "expired", now)
            store.write(STATE, st)
        raise Refused(403 if q["state"] == "refused" else 410, {"error": REFUSED if q["state"] == "refused" else EXPIRED})


def _device(ua):
    """A short device name from the User-Agent, for Settings > People & instances > Phones."""
    ua = ua if isinstance(ua, str) else ""
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android")) if k in ua), "Phone")
    br = next((n for k, n in (("CriOS", "Chrome"), ("FxiOS", "Firefox"), ("EdgA", "Edge"), ("Firefox", "Firefox"),
                              ("Chrome", "Chrome"), ("Safari", "Safari")) if k in ua), "browser")
    return f"{os_} · {br}"


def auth(token, now=None):
    """The phone a session token belongs to: (id, entry, renewed). Raises Refused 401 with signedOut or removed."""
    now = _now(now)
    if not token:
        raise Refused(401, {"error": "This phone is not signed in.", "signedOut": True})
    with store.lock(LOCK):
        st = _load()
        pid = next((k for k, p in st["phones"].items() if hmac.compare_digest(p["token"], _h(token))), None)
        p = st["phones"].get(pid)
        if p is None:
            raise Refused(401, {"error": "This phone is not signed in.", "signedOut": True})
        if p.get("removed"):
            raise Refused(401, {"error": "This phone was removed from the dashboard.", "removed": True})
        if _dt(p["last"]) + timedelta(days=SESSION_DAYS) <= now:
            raise Refused(401, {"error": "The session ended after 30 days unused. Pair this phone again.", "signedOut": True})
        renewed = _dt(p["last"]) + TOUCH_EVERY <= now
        if renewed or not p.get("used"):
            if renewed:
                p["last"] = store.iso(now)
            p["used"] = True  # the session arrived: status() no longer sends a new one for the claim
            store.write(STATE, st)
    return pid, p, renewed


def _kid():
    """A short fingerprint of the machine key now in force (the key itself is never stored)."""
    with store.bind(store.root()):  # the machine's key, never an instance's own .key (rotate changes only the machine's)
        return _h(store.key())[:12]


def who(phone):
    """The person a phone acts for: whoever paired it, as the team says now. None when they are no longer an owner, or when
    a key-paired phone's key was rotated."""
    by = phone.get("by") or {}
    if by.get("key"):  # paired with the machine key: it stops at `factory key rotate`, which changes _kid()
        return team.OWNER if hmac.compare_digest(str(by.get("kid") or ""), _kid()) else None
    w = team.person(by.get("email") or "")
    return w if w.owner else None


def settings(pid, patch, name="Factory"):
    """{push: <subscription> | null, time: "HH:MM", tz: "<IANA zone>"}: the phone's digest notice."""
    if not isinstance(patch, dict) or not set(patch) <= {"push", "time", "tz"}:
        return 400, {"error": "expected {push, time, tz}"}
    t = patch.get("time")  # a field left out keeps its saved value
    if t is not None and (not isinstance(t, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", t)):
        return 400, {"error": "time must be HH:MM"}
    tz = patch.get("tz")
    try:
        if tz is not None:
            if not isinstance(tz, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+/-]{0,63}", tz):
                raise ValueError(tz)
            ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # OSError: a name that is a directory of the zone database
        return 400, {"error": "tz must be a time zone name like Europe/Paris"}
    sub = patch.get("push")
    if sub is not None:
        ep = sub.get("endpoint") if isinstance(sub, dict) else None
        if not push_endpoint_ok(ep):
            return 400, {"error": "push endpoint must be an https address of a browser push service"}
        sub = {"endpoint": ep}
    with store.lock(LOCK):
        st = _load()
        p = st["phones"].get(pid)
        if not p or p.get("removed"):
            return 401, {"error": "This phone was removed from the dashboard.", "removed": True}
        if "push" in patch:
            if sub:
                p["push"] = sub
                p.pop("failed", None)  # a phone that subscribed again (the app heals a changed key) gets its notice tried again
            else:
                p.pop("push", None)
        p["time"], p["tz"] = min(t, LAST_SLOT) if t else p.get("time", DEFAULT_TIME), tz or p.get("tz", "UTC")
        store.write(STATE, st)
    return 200, me(pid, p, name)


def me(pid, p, name="Factory"):
    return {"phone": {"id": pid, "device": p.get("ua", ""), "push": bool(p.get("push")), "time": p.get("time", DEFAULT_TIME),
                      "tz": p.get("tz", "UTC"), "at": p["at"]}, "instance": {"name": name}}


def push_endpoint_ok(ep):
    """A push endpoint the server may POST to: https on a known browser push service, nothing else (no SSRF)."""
    if not isinstance(ep, str) or len(ep) > 1024:
        return False
    try:
        u = urlparse(ep)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:  # a bad port or bracketed host
        return False
    return (u.scheme == "https" and not u.username and not u.password and port in (None, 443)
            and any(host == h or (h.startswith(".") and host.endswith(h)) for h in PUSH_HOSTS))


# ---------- inbox, for the app ----------

def inbox_view(who=team.OWNER, now=None):
    """The items that wait on `who` (team.waiting_on, the desktop's rule), and the snoozed ones that will."""
    now = now or datetime.now(timezone.utc)
    answered = store.read("answers.json", {})
    keep = ("id", "kind", "title", "project", "options", "reco", "at", "from")
    people = team.parse(config.get("team"))[0] or []
    me = who.id if any(p["id"] == who.id for p in people) else None
    if me is None:  # the machine's owner (a key pairing, or no team): what waits on the owners
        me, people = "", people + [{"id": "", "role": "owner", "projects": {}}]
    box = [it for it in store.inbox().get("items", []) if isinstance(it, dict) and "id" in it]
    mine = {it["id"] for it in team.waiting_on(people, [{**it, "snooze": None} for it in box], answered)[me]}
    items, snoozed = [], []
    for it in box:
        if it["id"] not in mine:
            continue
        row = {k: it.get(k) for k in keep}
        row["context"] = (it.get("context") or "")[:400]
        if store.snoozed(it, now):
            snoozed.append({**row, "until": it["snooze"]["until"], "snooze": it["snooze"]})
        else:
            items.append(row)
    items.sort(key=lambda x: str(x.get("at") or ""), reverse=True)
    snoozed.sort(key=lambda x: x["until"])
    return {"items": items, "snoozed": snoozed, "at": store.iso(now.replace(microsecond=0))}


# ---------- the daily digest ----------

def _repos():
    out = []
    for prod in store.products().values():
        for r in (prod.get("repos") or []) if isinstance(prod, dict) else []:
            if isinstance(r, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", r) and r not in out:
                out.append(r)
    return out


def _gh(*args):
    return json.loads(sources.run("gh", *args, machine=True))  # every instance, added ones too (owner decision d3509)


def digest_data(day=None, now=None):
    """Yesterday's (UTC) CI runs and merged PRs over the instance's product repos, cached per day.
    Every instance reads them with the machine's GitHub login (owner decision d3509)."""
    now = now or datetime.now(timezone.utc)
    day = day or (now - timedelta(days=1)).strftime("%Y-%m-%d")
    def saved():
        cache = store.read(DIGEST_REL, {})
        if isinstance(cache, dict) and cache.get("day") == day and (
                not cache.get("errors") or _dt(cache.get("at") or "1970-01-01T00:00:00Z") + DIGEST_RETRY > now):
            return cache  # a read with a repo GitHub did not answer is kept DIGEST_RETRY, not the whole day
    if (cache := saved()) is not None:
        return cache
    with store.lock(DIGEST_LOCK):  # one reader at a time: phones opening the Digest together make one set of gh calls
        if (cache := saved()) is not None:
            return cache
        return _read_digest(day, now)


def _read_digest(day, now):
    out = {"day": day, "at": store.iso(now), "ci": {"pass": 0, "fail": 0}, "failed": [], "merged": [], "repos": 0,
           "errors": 0, "unread": []}
    failed = {}
    allowed = sources.machine_repos()
    for repo in _repos():
        if sources.norm_repo(repo) not in allowed:  # the machine's operator did not allow it: named as not read, no outage
            out["unread"].append(repo)
            continue
        try:
            runs = _gh("run", "list", "--repo", repo, "--created", day, "--limit", "500",
                                   "--json", "conclusion,workflowName")
            prs = _gh("pr", "list", "--repo", repo, "--state", "merged", "--search", f"merged:{day}",
                                  "--limit", "100", "--json", "number,title")
        except (FactoryError, ValueError):
            out["errors"] += 1
            out["unread"].append(repo)
            continue
        out["repos"] += 1
        for run in runs:
            c = run.get("conclusion")
            if c == "success":
                out["ci"]["pass"] += 1
            elif c in CI_BAD:
                out["ci"]["fail"] += 1
                k = (run.get("workflowName") or "?", repo)
                failed[k] = failed.get(k, 0) + 1
        out["merged"] += [{"repo": repo, "number": p["number"], "title": p.get("title", "")} for p in prs]
    out["failed"] = [{"name": n, "repo": r, "runs": c} for (n, r), c in sorted(failed.items(), key=lambda x: -x[1])]
    store.write(DIGEST_REL, out)  # GitHub down or one repo unread: kept DIGEST_RETRY (the next cron run reads again)
    return out


def digest_empty(d):
    return not (d["ci"]["pass"] or d["ci"]["fail"] or d["merged"])


def notice_text(d, waiting):
    """The notice the service worker shows: title and body."""
    title = f"Daily digest: {d['ci']['pass']} CI runs passed, {d['ci']['fail']} failed, {len(d['merged'])} PRs merged"
    body = (f"Failing: {', '.join(f['name'] for f in d['failed'][:2])}. " if d["failed"] else "") + \
        f"{waiting} item{'' if waiting == 1 else 's'} wait in your inbox." + \
        (f" Not read: {', '.join(d['unread'][:3])}." if d.get("unread") else "")
    return title, body


LAST_SLOT = "23:45"  # the last cron mark of a day: a later chosen time is saved as this


def _slot(hhmm):
    """The first cron run (every 15 minutes) at or after a chosen time, so a notice never comes early: 08:05 is due at 08:15.
    A time after the day's last mark is saved as LAST_SLOT (settings), so every slot is a time of its own day and a run
    missed is caught up later that day."""
    m = -(-(int(hhmm[:2]) * 60 + int(hhmm[3:])) // 15) * 15
    return min("%02d:%02d" % divmod(m, 60), LAST_SLOT)


def run_digest(now=None, send=None):
    """Cron: one notice per phone that allowed it, once a day, at or after its local time. Returns what it did."""
    now = _now(now)
    send = send or send_push
    done = []
    st = _load()
    due = []
    for pid, p in st["phones"].items():
        if p.get("removed") or not p.get("push") or _dt(p["last"]) + timedelta(days=SESSION_DAYS) <= now:
            continue
        if who(p) is None:  # whoever paired it is no longer an owner: no notice about an inbox it may not open
            continue
        try:
            zone = ZoneInfo(p.get("tz") or "UTC")
        except (ZoneInfoNotFoundError, ValueError, OSError):  # one bad zone must not stop the other phones' notices
            zone = timezone.utc
        local = now.astimezone(zone)
        if local.strftime("%H:%M") >= _slot(p.get("time", DEFAULT_TIME)) and p.get("sent") != local.strftime("%Y-%m-%d") \
                and p.get("failed") != local.strftime("%Y-%m-%d"):
            due.append((pid, local.strftime("%Y-%m-%d")))
    if not due:
        return done
    d = digest_data(now=now)
    if d.get("errors") and not d.get("repos"):  # GitHub did not answer: nothing is marked sent, the next run tries again
        return [{"phone": pid, "sent": False, "status": "github unreachable"} for pid, _ in due]
    empty = digest_empty(d)
    if empty and d.get("errors"):  # an empty day with a repo GitHub did not answer proves nothing: not marked sent, tried again
        return [{"phone": pid, "sent": False, "status": "github partly unreadable"} for pid, _ in due]
    for pid, day in due:
        ep = st["phones"][pid]["push"]["endpoint"]
        now_p = _load()["phones"].get(pid) or {}  # the snapshot is old (the GitHub read took a while): ask again before pushing
        if now_p.get("removed") or (now_p.get("push") or {}).get("endpoint") != ep:
            continue
        status = None if empty else send(ep)  # None: the push service did not answer
        with store.lock(LOCK):
            cur = _load()
            p = cur["phones"].get(pid)
            if p is None or p.get("removed") or (p.get("push") or {}).get("endpoint") != ep:
                continue  # removed, or subscribed again, while the push was out: the answer is about an endpoint it no longer has
            if status in GONE:  # the push service says the subscription no longer exists (Web Push: 404, 410)
                p.pop("push", None)  # the phone shows the notice off, to turn on again
            elif empty or (status is not None and 200 <= status < 300):  # any other answer keeps it: a signing or service
                p["sent"] = day                                         # problem is not a dead phone, and the next run tries again
            if status is not None and 400 <= status < 500 and status not in GONE and status != 429:
                p["failed"] = day  # a refusal that will not change on retry: skip this phone for the rest of the day, not 96 runs
            store.write(STATE, cur)
        done.append({"phone": pid, "sent": status is not None and 200 <= status < 300, "host": urlparse(ep).netloc,
                     "status": "nothing to report" if empty else "push service unreachable" if status is None else status})
    return done


# ---------- Web Push (VAPID, no payload) ----------

def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _vapid():
    """The instance's VAPID private key, made on first use (secrets/phone-vapid, mode 600). Made under a lock and read
    again inside it: two first callers at once (the cron digest, a phone's key request) must end with one key."""
    from cryptography.hazmat.primitives.asymmetric import ec

    def read():
        raw = open(store.check_mode_600(VAPID_REL), encoding="utf-8").read().strip()
        return ec.derive_private_key(int.from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), "big"), ec.SECP256R1())
    try:
        return read()
    except FileNotFoundError:
        with store.lock(VAPID_LOCK):
            try:
                return read()
            except FileNotFoundError:
                key = ec.generate_private_key(ec.SECP256R1())
                store.write_text(VAPID_REL, _b64(key.private_numbers().private_value.to_bytes(32, "big")) + "\n")
                return key


def public_key():
    from cryptography.hazmat.primitives import serialization
    return _b64(_vapid().public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def send_push(endpoint):
    """POST an empty push to endpoint. Returns the HTTP status (None when it could not be reached)."""
    import jwt
    if not push_endpoint_ok(endpoint):
        return 400
    u = urlparse(endpoint)
    sub = config.get("notify.url")
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
              "sub": sub if isinstance(sub, str) and sub.startswith("https://") else "mailto:factory@localhost"}
    tok = jwt.encode(claims, _vapid(), algorithm="ES256")
    req = urllib.request.Request(endpoint, data=b"", method="POST",
                                 headers={"TTL": "86400", "Urgency": "normal", "Authorization": f"vapid t={tok}, k={public_key()}"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError):
        return None


# ---------- the app's files ----------

def _png(size, rgb):
    """A plain square PNG icon in one colour."""
    row = b"\x00" + bytes(rgb) * size
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)  # noqa: E731
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b""))


def colour(label):
    """The icon colour: lime for instance #1, another one per added instance so two installs look apart."""
    if label == "Factory":
        return (0xE4, 0xF2, 0x22)
    palette = ((0x02, 0xB8, 0xCC), (0xF2, 0x99, 0x4A), (0x63, 0x66, 0xF1), (0x27, 0xA6, 0x44), (0xEB, 0x57, 0x57))
    return palette[int(_h(label), 16) % len(palette)]


def icon(label, size):
    return _png(size, colour(label))


def manifest(label):
    """The web app manifest. label is "Factory" for instance #1, else the instance id from the address: it never
    says whether an instance exists."""
    return json.dumps({"name": label if label == "Factory" else f"Factory {label}", "short_name": label,
                       "start_url": "./", "scope": "./", "display": "standalone", "background_color": "#08090a",
                       "theme_color": "#08090a",
                       "icons": [{"src": f"icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)]})


SW = r"""// The factory phone app's service worker: the app shell offline, and the daily digest notice.
const SHELL = "factory-shell-v1:" + self.registration.scope;  // one cache per instance's app (phone.html wipe)
self.addEventListener("install", e => { e.waitUntil(caches.open(SHELL).then(c => c.add("./")).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || u.pathname.includes("/api/")) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok && e.request.mode === "navigate") { const c = r.clone(); caches.open(SHELL).then(s => s.put("./", c)); }
    return r;
  }).catch(() => caches.open(SHELL).then(c => c.match(e.request.mode === "navigate" ? "./" : e.request)).then(r => r || Response.error())));
});
self.addEventListener("push", e => {
  e.waitUntil(fetch("api/digest?notice=1", {credentials: "same-origin"}).then(r => r.ok ? r.json() : null).catch(() => null)
    .then(d => self.registration.showNotification(d && d.notice ? d.notice.title : "Daily digest",
      {body: d && d.notice ? d.notice.body : "Yesterday's CI results and merges are ready.", tag: "digest", data: {url: "./#digest"}})));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({type: "window"}).then(ws => {
    for (const w of ws) if (new URL(w.url).pathname.startsWith(new URL("./", location.href).pathname)) { w.navigate("./#digest"); return w.focus(); }
    return self.clients.openWindow("./#digest");
  }));
});
"""
