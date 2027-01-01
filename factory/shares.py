"""Share one prototype version with someone outside the factory (feature f5).

A link lives in its instance's shares.json and opens exactly one version of one prototype of that instance, nothing
else. `factory share serve` (share_serve.py) is the only server outsiders reach; it has no route into the dashboard.

Secrets:
  The link token is HMAC-SHA256(.share-key, link id), base64url (43 characters, 256 bits). It is never written down:
  shares.json keeps its SHA-256 for the lookup, and the owner's screen derives it again from the key to show the link.
  Deleting .share-key kills every link of that instance.
  An invite code is 6 digits, kept as an HMAC, good for CODE_TTL, CODE_TRIES wrong tries, CODE_SENDS mails per
  CODE_WINDOW for one address on one link, compared in constant time.
  After the right code the outsider gets a signed cookie for SESSION_TTL; every request checks the link again, so
  switching it off or its end time stops it on the next request.

Settings: config share.url (machine home), the address `factory share serve` is reached at; mail goes out through
notify.send (notify.from, notify.provider, secret mail-key of the link's instance).
"""
import base64
import hashlib
import hmac
import os
import re
import secrets as pysecrets
import sys
import threading
from datetime import datetime, timedelta, timezone

from . import config, notes, notify, store, team
from .store import FactoryError

FILE = "shares.json"
KEY_FILE = ".share-key"
DEFAULT_URL = "http://127.0.0.1:3049"
OPENS_FILE = "share-opens.json"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_EMAILS = 50
MAX_DAYS = 366
CODE_TTL = timedelta(minutes=10)
CODE_TRIES = 5
CODE_SENDS = 3
CODE_WINDOW = timedelta(minutes=15)
SESSION_TTL = timedelta(hours=12)
DAY = timedelta(days=1)
CODE_SENDS_DAY = 10  # mails to one address on one link in 24 h
CODE_FAILS_DAY = 20  # wrong codes for one address on one link in 24 h: past it, no code is checked until the day rolls
LATER = 4  # background asks at once per instance home: past it an ask is dropped with the same answer
_later, _later_lock = {}, threading.Lock()
ASKS_DAY = 100  # email-form posts of addresses not invited, on one link in 24 h: past it, every address gets the same
#                 answer ("maybe": a code went out if it is invited), so guessing tells nothing and locks nobody out
LINK_FAILS_DAY = 50  # wrong codes on one link in 24 h, all addresses: past it, no code is checked until the day rolls


def _now():
    return datetime.now(timezone.utc)


def _read_key():
    try:
        with open(store.path(KEY_FILE), encoding="utf-8") as f:
            raw = f.read().strip()
    except FileNotFoundError:
        return None
    return raw.encode() if re.fullmatch(r"[0-9a-f]{64}", raw) else None


def _key():
    """This instance's share key (64 hex characters, mode 600), made on first use. It never takes store.lock (callers
    hold it, and it is not reentrant): a temp file is hard-linked into place, so the first writer wins."""
    k = _read_key()
    if k is None:
        p = store.path(KEY_FILE)
        tmp = f"{p}.{os.getpid()}.{pysecrets.token_hex(4)}"
        try:
            store.mkdir(os.path.dirname(p))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as e:  # a read-only or full home: say so, so find() skips this instance
            raise FactoryError(f"cannot make {p}: {e.strerror}")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(pysecrets.token_hex(32) + "\n")
            os.link(tmp, p)
        except FileExistsError:
            pass
        except OSError as e:  # a filesystem without hard links, or a full disk
            raise FactoryError(f"cannot make {p}: {e.strerror}")
        finally:
            os.unlink(tmp)
        k = _read_key()
        if k is None:
            raise FactoryError(f"{p} is not 64 hex characters: delete it (that kills this instance's links)")
    return k


def _mac(*parts):
    return hmac.new(_key(), "|".join(parts).encode(), hashlib.sha256)


def token(link_id):
    return base64.urlsafe_b64encode(_mac("link", link_id).digest()).decode().rstrip("=")


def token_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def base_url():
    with store.bind(store.root()):  # one share server for the machine
        u = config.get("share.url") or DEFAULT_URL
    return str(u).rstrip("/")


def url(link_id):
    return f"{base_url()}/s/{token(link_id)}"


def _parse(raw):
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def day(iso):
    """'29 Dec 2026', as the owner's screen shows a date (UTC)."""
    d = _parse(iso)
    return f"{d.day} {d:%b %Y}" if d else str(iso)[:10]


def status(link, now=None):
    """on, off (switched off), expired (its end time passed, switched off or not: switching it on needs more days)
    or dead (.share-key was deleted, so its token is gone for good)."""
    if not hmac.compare_digest(str(link.get("hash", "")), token_hash(token(link["id"]))):
        return "dead"
    ends = link.get("ends") and _parse(link["ends"])
    if link.get("ends") and (ends is None or ends <= (now or _now())):
        return "expired"
    return "on" if link.get("on") else "off"


def _row_ok(x):
    return (isinstance(x, dict) and isinstance(x.get("id"), str) and isinstance(x.get("proto"), str)
            and isinstance(x.get("codes", {}), dict) and type(x.get("opens", 0)) is int
            and isinstance(x.get("emails", []), list))


def _links():
    data = store.read(FILE, [])
    if not isinstance(data, list) or not all(_row_ok(x) for x in data):
        raise FactoryError(f"{store.path(FILE)} is not a list of links: fix or restore it")
    return data


def _versions(pid):
    proto = store.find_proto(store.protos(), pid)
    if not proto:
        raise FactoryError(f"no prototype {pid!r}")
    return proto, [v["v"] for v in proto["versions"]]


def _project(pid):
    try:
        return (store.find_proto(store.protos(), pid) or {}).get("project")
    except FactoryError:
        return None


def address_mac(addr):
    """A link visitor's address as the notes keep it for a day: keyed with .share-key, so it cannot be brute-forced
    back from the file."""
    return _mac("notes-address", addr).hexdigest()[:32]


def notes_on(link):
    return notes.link_on(link, _project(link["proto"])) and not notes.closed(link)


def view(link, latest=None, opens=None, project=False):
    """What the owner's screen shows of a link: never its hash or its codes. notes is the link's own switch (None: it
    follows Settings), notesOn whether people with it may add notes now."""
    out = {k: link.get(k) for k in ("id", "proto", "v", "access", "emails", "ends", "on", "offAt", "createdAt", "opens",
                                    "notes")}
    out["notesOn"] = (notes.link_on(link, _project(link.get("proto")) if project is False else project)
                      and not notes.closed(link))
    out["opens"] = int(link.get("opens") or 0) + (_opens() if opens is None else opens).get(link["id"], 0)
    out["status"] = status(link)
    out["url"] = None if out["status"] == "dead" else url(link["id"])
    if latest is not None:
        out["latest"] = latest
    return out


def listing():
    """Every link of this instance, newest first, with the latest version of its prototype."""
    try:
        protos = store.protos()
    except FactoryError:
        protos = []
    latest = {p["id"]: p["versions"][0]["v"] for p in protos}
    projects = {p["id"]: p.get("project") for p in protos}
    opens = _opens()
    return {"links": [view(x, latest.get(x.get("proto")), opens, projects.get(x.get("proto"))) for x in reversed(_links())],
            "notes": notes.settings()}


def _ends(days=None, until=None, now=None):
    now = now or _now()
    if days is not None:
        if type(days) is not int or not 1 <= days <= MAX_DAYS:
            raise FactoryError(f"days must be a whole number from 1 to {MAX_DAYS}")
        return store.iso(now + timedelta(days=days))
    if until is not None:
        if not isinstance(until, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
            raise FactoryError("until must be a date YYYY-MM-DD")
        try:
            start = datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise FactoryError("until must be a real date")
        end = start + DAY - timedelta(seconds=1)  # the whole last day, UTC
        if end <= now or end > now + timedelta(days=MAX_DAYS):
            raise FactoryError(f"until must be a day from today to {MAX_DAYS} days ahead")
        return store.iso(end)
    return None


def create(pid, v, access, emails=(), days=None, until=None):
    _, versions = _versions(pid)
    if type(v) is not int or v not in versions:
        raise FactoryError(f"prototype {pid!r} has no version v{v}")
    if access not in ("anyone", "emails"):
        raise FactoryError('access is "anyone" or "emails"')
    clean = []
    if access == "emails":
        if not isinstance(emails, list) or not emails:
            raise FactoryError("add at least one email")
        for e in emails:
            got = team._email(e)
            if not got or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", got):
                raise FactoryError(f"{str(e)[:80]!r} is not an email address")
            if got not in clean:
                clean.append(got)
        if len(clean) > MAX_EMAILS:
            raise FactoryError(f"at most {MAX_EMAILS} emails per link")
    if days is not None and until is not None:
        raise FactoryError("give days or until, not both")
    ends = _ends(days, until)
    link_id = "s" + pysecrets.token_hex(8)
    link = {"id": link_id, "proto": pid, "v": v, "access": access, "emails": clean, "ends": ends, "on": True,
            "offAt": None, "createdAt": store.now_iso(), "opens": 0, "hash": token_hash(token(link_id)), "codes": {}}
    with store.lock():
        links = _links()
        links.append(link)
        store.write(FILE, links)
    return view(link, versions[0])


def _change(link_id, fn):
    with store.lock():
        links = _links()
        link = next((x for x in links if x["id"] == link_id), None)
        if link is None:
            raise FactoryError(f"no link {link_id!r}")
        fn(link)
        store.write(FILE, links)
    try:
        latest = _versions(link["proto"])[1][0]
    except FactoryError:
        latest = None
    return view(link, latest)


def switch(link_id, on):
    def apply(link):
        st = status({**link, "on": True}) if on else None
        if st == "dead":
            raise FactoryError("This link's key was deleted: make a new link")
        if st == "expired":
            raise FactoryError("Time is up for this link: give it more days to switch it on")
        link["on"], link["offAt"] = bool(on), None if on else store.now_iso()
    return _change(link_id, apply)


def extend(link_id, days):
    if days is None:  # no days would leave the link on with no end
        raise FactoryError("say how many days to add")
    ends = _ends(days=days)

    def apply(link):
        if status(link) == "dead":
            raise FactoryError("This link's key was deleted: make a new link")
        link["ends"], link["on"], link["offAt"] = ends, True, None
    return _change(link_id, apply)


def move(link_id):
    """Show the prototype's latest version on this link: the same link, the newer version."""
    def apply(link):
        if status(link) == "dead":
            raise FactoryError("This link's key was deleted: make a new link")
        link["v"] = _versions(link["proto"])[1][0]
    return _change(link_id, apply)


def set_notes(link_id, value):
    """A link's own notes switch: on, off, or default (follow Settings)."""
    if value not in ("on", "off", "default"):
        raise FactoryError("say on, off or default")

    def apply(link):
        if value == "default":
            link.pop("notes", None)
        else:
            link["notes"] = value == "on"
    return _change(link_id, apply)


def invite(link, mailer=None):
    """Mail each invited address the link; how many went out. None when mail or share.url is not set up (the owner
    sends it)."""
    if link["access"] != "emails":
        return 0
    if base_url() == DEFAULT_URL:  # share.url unset: a mailed 127.0.0.1 link opens nothing and cannot be taken back
        return None
    mailer = mailer or notify.send
    sent = 0
    for to in link["emails"]:
        text = (f"A prototype was shared with you: {proto_name(link)}, version {link['v']}.\n\nOpen {link['url']}\n"
                "To open it, type this address there and the 6-digit code we then send to it.")
        try:
            if not mailer(to, "A prototype was shared with you", text):
                return None
            sent += 1
        except (FactoryError, OSError):
            pass
    return sent


def api(patch):
    """POST /api/shares: {action: create|on|off|extend|move|notes, ...}. Owner only (team.RULES)."""
    if not isinstance(patch, dict):
        return 400, {"error": "send a JSON object"}
    a = patch.get("action")
    try:
        if a == "create":
            link = create(patch.get("proto"), patch.get("v"), patch.get("access"), patch.get("emails") or [],
                          patch.get("days"), patch.get("until"))
            # local: share.url is unset, so the link opens on this machine only and nobody was mailed
            return 200, {"link": link, "mailed": invite(link), "local": base_url() == DEFAULT_URL}
        if not isinstance(patch.get("id"), str):
            return 400, {"error": "give the link id"}
        if a in ("on", "off"):
            return 200, {"link": switch(patch["id"], a == "on")}
        if a == "extend":
            return 200, {"link": extend(patch["id"], patch.get("days"))}
        if a == "move":
            return 200, {"link": move(patch["id"])}
        if a == "notes":
            return 200, {"link": set_notes(patch["id"], patch.get("notes"))}
    except FactoryError as e:
        return 400, {"error": str(e)}
    return 400, {"error": "action is create, on, off, extend, move or notes"}


# ---------- the outsider side (share_serve.py); every call is bound to the link's instance ----------

def homes():
    """(home, instance id) of every instance; a one-instance factory is its home with no id."""
    reg = store.instances()
    if reg is None:
        return [(store.root(), None)]
    return [(store.instance_dir(iid, reg), iid) for iid in reg]


def find(tok):
    """(home, instance id, link) for a share token, or None. Every instance is looked at, compared in constant time."""
    if not isinstance(tok, str) or not TOKEN.fullmatch(tok):
        return None
    h, found = token_hash(tok), None
    for home, iid in homes():
        with store.bind(home, iid):
            try:
                links = _links()
            except FactoryError as e:  # one broken instance must not stop every other instance's links
                sys.stderr.write(f"share serve: instance {iid or '#1'} skipped: {type(e).__name__}\n")
                continue
            for link in links:
                # the stored hash finds the row; the token must also be this instance's HMAC of the id, so deleting
                # .share-key kills every link of the instance
                if hmac.compare_digest(str(link.get("hash", "")), h) and found is None \
                        and hmac.compare_digest(token(link["id"]), tok):
                    found = (home, iid, link)
    return found


def proto_file(link):
    """The bytes of the one prototype file this link shows (bound to its instance)."""
    pid = str(link.get("proto", ""))
    if not pid or store.slug(pid) != pid or type(link.get("v")) is not int:  # the rule proto add makes ids with
        raise FactoryError("this link is broken")
    with open(store.path("protos", link["proto"], f"v{link['v']}.html"), "rb") as f:
        return f.read()


def proto_name(link):
    try:
        proto = store.find_proto(store.protos(), link["proto"])
    except FactoryError:
        proto = None
    return (proto or {}).get("feature") or link["proto"]


def _opens():
    """View counts by link id. Only a counter: a bad file reads as no views and never fails an open or the list."""
    try:
        data = store.read(OPENS_FILE, {})
    except FactoryError:
        return {}
    return {k: v for k, v in data.items() if type(v) is int} if isinstance(data, dict) else {}


def count_open(link_id):
    """Outsiders reach this on every open: it takes its own lock and file, so a flood of opens never waits on or
    holds up the instance's json lock."""
    try:
        with store.lock(".share-opens.lock"):
            opens = _opens()
            opens[link_id] = int(opens.get(link_id) or 0) + 1
            store.write(OPENS_FILE, opens)
    except (FactoryError, OSError):  # a full or read-only disk loses a count, never the open
        pass


def _code_mac(link_id, email, code):
    return _mac("code", link_id, email, code).hexdigest()


def _recent(times, now, span):
    return [t for t in (times if isinstance(times, list) else []) if (d := _parse(t)) and d > now - span]


def send_code(link, email, mailer):
    """Mail a fresh code to an invited address. Returns "sent", "not-invited", "limit", "no-mail" or "maybe".
    An address not invited counts against the link's ASKS_DAY; past it every address gets "maybe" after the same work
    (one read under the lock, one thread started), and the thread mails an invited one when its own limits allow, a
    failure unreported, so on this form neither the answer nor its timing tells who is invited
    (check_code still answers faster for an address with no code: docs/DECISIONS.md). An invited address gets CODE_SENDS
    per CODE_WINDOW and CODE_SENDS_DAY a day, and none once it has CODE_FAILS_DAY wrong codes or the link
    LINK_FAILS_DAY that day.
    mailer(to, subject, text) -> bool is notify.send in the server, a double in tests."""
    email = team._email(email)
    now = _now()
    with store.lock():
        links = _links()
        x = next((y for y in links if y["id"] == link["id"]), None)
        if x is None:
            return "not-invited"
        invited = bool(email) and email in (x.get("emails") or [])
        asks = _recent(x.get("asks"), now, DAY)
        full = len(asks) >= ASKS_DAY
        if not full:
            if not invited:
                x["asks"] = asks + [store.iso(now)]
                store.write(FILE, links)
                return "not-invited"
            code = _reserve(links, x, email, now)
            if code is None:
                return "limit"
    if full:  # the bookkeeping and the mail run in the background for every address, invited or not
        with _later_lock:
            slots = _later.setdefault(store.home(), threading.BoundedSemaphore(LATER))
        if slots.acquire(blocking=False):  # a flood of asks never piles up threads waiting on the json lock
            try:
                threading.Thread(target=store.carry(lambda: _send_later(link["id"], email, mailer, now, slots)),
                                 daemon=True).start()
            except BaseException:  # the thread never ran, so its finally will not give the slot back
                slots.release()
                raise
        return "maybe"
    return "sent" if _mail(email, code, mailer) else "no-mail"


def _reserve(links, x, email, now):
    """A new code for an invited address, written under the caller's lock; None when a limit is reached."""
    codes = x["codes"] = x.get("codes") or {}
    entry = codes.get(email) if isinstance(codes.get(email), dict) else {}
    sent, fails = _recent(entry.get("sent"), now, DAY), _recent(entry.get("fails"), now, DAY)
    if (len(_recent(sent, now, CODE_WINDOW)) >= CODE_SENDS or len(sent) >= CODE_SENDS_DAY
            or len(fails) >= CODE_FAILS_DAY or len(_recent(x.get("fails"), now, DAY)) >= LINK_FAILS_DAY):
        return None
    code = f"{pysecrets.randbelow(10 ** 6):06d}"
    codes[email] = {"mac": _code_mac(x["id"], email, code), "exp": store.iso(now + CODE_TTL), "tries": 0,
                    "sent": sent + [store.iso(now)], "fails": fails}
    store.write(FILE, links)
    return code


def _send_later(link_id, email, mailer, now, slots):
    try:
        with store.lock():
            links = _links()
            x = next((y for y in links if y["id"] == link_id), None)
            if x is None or not email or email not in (x.get("emails") or []):
                return
            code = _reserve(links, x, email, now)
        if code:
            _mail(email, code, mailer)
    finally:
        slots.release()


def _mail(email, code, mailer):
    text = (f"Your code to open the shared prototype: {code}\n\n"
            f"It works for {int(CODE_TTL.total_seconds() // 60)} minutes. If you did not ask for it, ignore this mail.")
    try:
        return mailer(email, "Your code for a shared prototype", text)
    except Exception:  # noqa: BLE001 - a failed mail is "no-mail", never a traceback (nothing is logged)
        return False


def check_code(link, email, code):
    """True when code is the live code of this address; a wrong try counts, and the last allowed try burns it."""
    email = team._email(email)
    code = str(code or "").strip()
    now = _now()
    with store.lock():
        links = _links()
        x = next((y for y in links if y["id"] == link["id"]), None)
        entry = ((x or {}).get("codes") or {}).get(email)
        if not isinstance(entry, dict) or not email or email not in (x.get("emails") or []):
            return False
        exp = _parse(entry.get("exp"))
        fails, link_fails = _recent(entry.get("fails"), now, DAY), _recent(x.get("fails"), now, DAY)
        if len(fails) >= CODE_FAILS_DAY or len(link_fails) >= LINK_FAILS_DAY:
            return False  # past a day cap nothing is checked or written, so shares.json stops growing
        good = (bool(re.fullmatch(r"\d{6}", code)) and exp is not None and now < exp
                and int(entry.get("tries") or 0) < CODE_TRIES
                and hmac.compare_digest(str(entry.get("mac", "")), _code_mac(x["id"], email, code)))
        if good:
            entry.pop("mac", None)  # one use
        else:
            entry["tries"] = int(entry.get("tries") or 0) + 1
            entry["fails"] = fails + [store.iso(now)]
            x["fails"] = link_fails + [store.iso(now)]
            if entry["tries"] >= CODE_TRIES or len(entry["fails"]) >= CODE_FAILS_DAY:
                entry.pop("mac", None)
        store.write(FILE, links)
    return good


def session(link, email, now=None):
    """The cookie value that lets email into this link until SESSION_TTL from now."""
    exp = int(((now or _now()) + SESSION_TTL).timestamp())
    e = base64.urlsafe_b64encode(email.encode()).decode().rstrip("=")
    return f"{e}.{exp}.{_mac('session', link['id'], email, str(exp)).hexdigest()}"


def session_ok(link, value, now=None):
    """True when value is a live session cookie of an address still invited on this link."""
    try:
        e, exp, sig = str(value).split(".")
        email = base64.urlsafe_b64decode(e + "=" * (-len(e) % 4)).decode()
        exp_i = int(exp)
    except (ValueError, UnicodeDecodeError):
        return False
    if exp_i <= (now or _now()).timestamp() or email not in (link.get("emails") or []):
        return False
    return hmac.compare_digest(sig, _mac("session", link["id"], email, exp).hexdigest())


def cookie_secure():
    """Secure when share.url is https: a browser drops a Secure cookie sent over plain http, and nobody gets in."""
    return base_url().startswith("https://")

