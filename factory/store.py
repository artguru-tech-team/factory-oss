"""State in ~/.factory (or $FACTORY_HOME): JSON files, atomic writes, one lock."""
import contextvars
import fcntl
import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


class FactoryError(Exception):
    """A user-facing error: printed as one line, exit code 1."""


LIVE_PATH = os.path.expanduser("~/factory-live")


def _is_live_checkout():
    return os.path.realpath(os.path.dirname(__file__)) == os.path.join(os.path.realpath(LIVE_PATH), "factory")


def root():
    """The machine's factory home: instance #1, and where instances.json lives. A command run with --instance
    has FACTORY_HOME on that instance's home and FACTORY_MACHINE_HOME on this one, children included."""
    m = os.environ.get("FACTORY_MACHINE_HOME")
    return os.path.expanduser(m) if m else _env_home()


def _env_home():
    h = os.environ.get("FACTORY_HOME")
    if h:
        return os.path.expanduser(h)
    if not _is_live_checkout():
        raise FactoryError(
            "this is a development checkout: set FACTORY_HOME "
            "(e.g. export FACTORY_HOME=$(mktemp -d)); "
            "set FACTORY_HOME=~/.factory explicitly to use the live state"
        )
    return os.path.expanduser("~/.factory")


# The home of the instance this request is for (set by the server after the membership check). A context
# variable, so two requests never share it; a thread started inside a request does not inherit it (see carry).
_BOUND = contextvars.ContextVar("factory_home", default=None)
_BOUND_ID = contextvars.ContextVar("factory_instance", default=None)  # the registry id of the bound home, when the binder knows it
INSTANCE_ENV = "FACTORY_BOUND_INSTANCE"  # the same for a process (not FACTORY_INSTANCE: that is the CLI's --instance)
REQUIRE_BOUND = False  # set by the server once instances.json exists: no binding then means a bug, not instance #1


def home():
    bound = _BOUND.get()
    if bound is not None:
        return bound
    if REQUIRE_BOUND:
        raise FactoryError("no instance is bound to this request (a helper thread lost it): refusing to guess one")
    return _env_home()


@contextmanager
def bind(d, iid=None):
    """Everything inside the block reads and writes the home d. iid is its registry id, when known."""
    token, id_token = _BOUND.set(d), _BOUND_ID.set(iid)
    try:
        yield d
    finally:
        _BOUND_ID.reset(id_token)
        _BOUND.reset(token)


def carry(fn):
    """fn run in a copy of this context, so a thread started inside a request keeps the request's instance.
    One copy per call: a context cannot be entered by two threads at once."""
    return functools.partial(contextvars.copy_context().run, fn)


def pmap(ex, fn, items):
    """ex.map(fn, items) with every call in a copy of the caller's context."""
    items = list(items)
    return ex.map(lambda ctx, i: ctx.run(fn, i), [contextvars.copy_context() for _ in items], items)


# ---------- instances ----------

REGISTRY = "instances.json"


def instances():
    """The registry as {id: entry}, or None when the factory runs one instance (no instances.json). The
    primary instance is the machine home itself (dir "."); any other lives in <home>/instances/<id>, so a
    hand edit cannot point an instance outside the home."""
    try:
        with open(os.path.join(root(), REGISTRY), encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise FactoryError(f"{REGISTRY} is not valid JSON ({e}); fix or restore it")
    found = doc.get("instances") if isinstance(doc, dict) else None
    if not isinstance(found, dict) or not found:
        raise FactoryError(f"{REGISTRY} needs an \"instances\" object with at least one instance")
    primary = 0
    for iid, e in found.items():
        check_id(iid, "instance id")
        if not isinstance(e, dict):
            raise FactoryError(f"{REGISTRY}: instance {iid} must be an object")
        if e.get("primary") is True:
            primary += 1
            want = "."
        else:
            want = f"instances/{iid}"
        if e.get("dir") != want:
            raise FactoryError(f"{REGISTRY}: instance {iid} must have dir {want!r}")
    if primary != 1:
        raise FactoryError(f"{REGISTRY} needs exactly one primary instance, found {primary}")
    return found


def primary_id(reg=None):
    return next(i for i, e in (reg or instances() or {}).items() if e.get("primary"))


def is_primary():
    """True in a one-instance factory and in instance #1's home; False in any other instance's home."""
    return not added_instance()


def instance_dir(iid, reg=None):
    """The home of instance iid. Raises FactoryError when there is no such instance. Pass reg (one request
    reads the registry once) to look up in the registry already read."""
    reg = reg if reg is not None else instances()
    if reg is None:
        raise FactoryError("this factory has one instance: run `factory instances init` to add more")
    if iid not in reg:
        raise FactoryError(f"no instance {iid!r}: `factory instances list` shows them")
    return os.path.normpath(os.path.join(root(), reg[iid]["dir"]))


def instance_env(iid):
    """The environment of a process that runs on instance iid: its home, the machine home where the registry lives,
    and its id (so it knows which instance it is without reading paths)."""
    return {"FACTORY_HOME": instance_dir(iid), "FACTORY_MACHINE_HOME": root(), INSTANCE_ENV: iid}


_ADDED = {}  # (home, machine home, id) -> answer: called for every gh call and T3 row, so no file is read twice
_ADDED_FOR = [None]  # the (machine home, registry stamp) the answers above were made for


def forget_instances():
    """Drop the cached answers of added_instance()."""
    _ADDED.clear()
    _ADDED_FOR[0] = None


def _registry_stamp(r):
    """Which version of instances.json this is: an edit, a rewrite or a removal gives another stamp."""
    try:
        st = os.stat(os.path.join(r, REGISTRY))
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)  # ctime: an in-place edit that kept size and mtime still moves it


def added_instance():
    """True for work on an instance other than #1: a request bound to its home, or a process started with instance_env.
    The id the binder gave (bind, or $FACTORY_BOUND_INSTANCE) decides when there is one: any id but the registry's
    primary is added, and a registry that cannot be read says added. A primary id on a home that is not the machine
    home contradicts itself, and is added too. Without an id the paths decide, and only ever toward added: a home
    that is not the machine home, or is <x>/instances/<id> with instances.json in <x> (symlinked or not).
    An answer is cached until instances.json changes; the failure to read it is answered but never cached."""
    iid = _BOUND_ID.get() if _BOUND.get() is not None else os.environ.get(INSTANCE_ENV) or None
    try:
        h, r = home(), root()  # no home configured raises: nothing is known, so nothing is answered from the cache
        stamp = (r, _registry_stamp(r))
        if _ADDED_FOR[0] != stamp:  # the registry changed (or another machine home): every old answer goes, so the cache cannot grow
            _ADDED.clear()
            _ADDED_FOR[0] = stamp
        key = (h, r, iid)
        if key not in _ADDED:
            _ADDED[key] = _added(h, r, iid)
        return _ADDED[key]
    except FactoryError:  # one bad read must not mark instance #1 as added until the next restart: answered, not cached
        return True


def _added(h, r, iid):
    same = os.path.realpath(h) == os.path.realpath(r)
    if iid is not None:
        reg = instances()  # a registry that cannot be read raises: the caller fails closed
        return reg is None or iid != primary_id(reg) or not same
    return not same or any(_is_instance_path(x) for x in (os.path.realpath(h), os.path.abspath(h)))


def _is_instance_path(h):
    instances_dir = os.path.dirname(h)
    return os.path.basename(instances_dir) == "instances" and os.path.exists(os.path.join(os.path.dirname(instances_dir), REGISTRY))


def machine_path(p):
    """A path on the machine, for a message: the page of an added instance never shows it."""
    try:
        home()  # no home configured at all: not an added instance
    except FactoryError:
        return p
    return "(path not shown)" if added_instance() else p


def path(*parts):
    return os.path.join(home(), *parts)


def iso(dt):
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def now_iso():
    return iso(datetime.now(timezone.utc))


def check_id(value, what="id"):
    if not ID.match(value or ""):
        raise FactoryError(f"bad {what} {value!r}: use a-z, 0-9 and '-', 1 to 40 characters")
    return value


def req_str(p, key, optional=False):
    """Read a required (or optional) non-empty string field from a JSON request dict."""
    v = p.get(key)
    if optional and v in (None, ""):  # the page sends "" for an empty box
        return None
    if not isinstance(v, str) or not v.strip():
        raise FactoryError(f"{key} must be a non-empty text")
    return v


def req_num(p, key, whole=False, optional=False):
    """Read a numeric field from a JSON request dict (refusing booleans)."""
    v = p.get(key)
    if v is None and optional:
        return None
    if type(v) is bool or not isinstance(v, int if whole else (int, float)):
        raise FactoryError(f"{key} must be a {'whole ' if whole else ''}number")
    return v


def req_flag(p, key="undo", default=False):
    """Read a boolean field from a JSON request dict; `default=None` makes it required."""
    v = p.get(key, default)
    if type(v) is not bool:
        raise FactoryError(f"{key} must be true or false")
    return v


def slug(s):
    """'Pay link' -> 'pay-link'; the prototype id is the slug of product + feature."""
    out = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return out or "x"


def check_mode_600(rel):
    p = path(rel)
    if os.path.exists(p):
        mode = os.stat(p).st_mode & 0o777
        if mode != 0o600:
            raise FactoryError(f"{p} has mode {oct(mode)}, want 0o600 (chmod 600 it)")
    return p


def mkdir(d):
    """Create d and make every directory from home() down to it mode 700 (makedirs sets only the leaf)."""
    os.makedirs(d, exist_ok=True)
    root, d = os.path.abspath(home()), os.path.abspath(d)
    while True:
        os.chmod(d, 0o700)
        if d == root or not d.startswith(root + os.sep):
            break
        d = os.path.dirname(d)


@contextmanager
def lock(name=".lock", wait=True):
    """Exclusive lock on a file in the factory home. The default guards every json write;
    a named one serializes one feature's longer operations without blocking the others.
    With wait=False it never blocks: it yields False when another process holds the lock."""
    mkdir(home())
    with open(path(name), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read(rel, default):
    try:
        with open(path(rel), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise FactoryError(f"{path(rel)} is not valid JSON ({e}); fix or restore it")


def write(rel, data):
    write_text(rel, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_bytes(rel, data, mode=0o600):
    """Write bytes through a temp file of its own, then rename into place."""
    p = path(rel)
    mkdir(os.path.dirname(p))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=os.path.basename(p) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_text(rel, text, mode=0o600):
    """Write through a temp file of its own (two writers never share one), then rename into place."""
    write_bytes(rel, text.encode("utf-8"), mode)


def append_line(rel, obj):
    p = path(rel)
    mkdir(os.path.dirname(p))
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")


def read_lines(rel):
    try:
        with open(path(rel), encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
    except FileNotFoundError:
        return []
    out = []
    for n, line in enumerate(lines, 1):
        try:
            out.append(json.loads(line))
        except ValueError:
            raise FactoryError(f"{path(rel)} line {n} is not valid JSON; fix or remove that line")
    return out


# ---------- event log ----------

EVENTS = "events.jsonl"
EVENTS_OLD = "events.1.jsonl"
EVENTS_MAX_BYTES = 20 * 1024 * 1024  # about 50,000 events; past it the next emit moves EVENTS to EVENTS_OLD
EVENTS_LOCK = "events.lock"


def _is_event(e):
    return isinstance(e, dict) and type(e.get("seq")) is int  # not bool: True would count as seq 1


def _event_files():
    """Every event on disk, oldest first. A torn or foreign line is skipped, never fatal.
    Both files are opened under the emit lock (an open file keeps reading the same generation even if a
    rotation renames it), then parsed outside it, so a long read never holds up writers."""
    handles = []
    with lock(EVENTS_LOCK):
        for rel in (EVENTS_OLD, EVENTS):
            try:
                handles.append(open(path(rel), encoding="utf-8"))
            except FileNotFoundError:
                pass
    out = []
    for f in handles:
        with f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if _is_event(e):
                    out.append(e)
    return out


def _last_seq(rel):
    """Seq of the last valid line of a log file, reading only its tail; None when it has none."""
    try:
        f = open(path(rel), "rb")
    except FileNotFoundError:
        return None
    with f:
        end, size = f.seek(0, 2), 4096
        while True:
            start = max(0, end - size)
            f.seek(start)
            lines = f.read(end - start).split(b"\n")
            for line in reversed(lines[1:] if start else lines):  # the first piece of a tail may be cut
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if _is_event(e):
                    return e["seq"]
            if not start:
                return None
            size *= 4


def emit(typ, **data):
    """Append one event {"seq", "at", "type", ...data} to the log; returns its seq, or None on failure.
    The log is the only record of the last seq, so a crash at any point can lose at most the event being
    written, never repeat a seq. Never raises: the caller's own write has already happened and must stand
    (failure = one line on stderr)."""
    try:
        with lock(EVENTS_LOCK):
            seq = max(_last_seq(EVENTS) or 0, _last_seq(EVENTS_OLD) or 0)  # a damaged tail never sends seq back
            p = path(EVENTS)
            size = os.path.getsize(p) if os.path.exists(p) else 0
            if size >= EVENTS_MAX_BYTES:
                os.replace(p, path(EVENTS_OLD))
            elif size:
                with open(p, "rb+") as f:  # a torn last line (crash mid-write) must not swallow this event
                    f.seek(-1, 2)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
            seq += 1
            append_line(EVENTS, {"seq": seq, "at": now_iso(), "type": typ, **data})
            return seq
    except Exception as e:
        print(f"factory: events: could not log {typ!r}: {type(e).__name__}", file=sys.stderr)
        return None


def events(since=None, typ=None, project=None, limit=200):
    """{"missed", "oldest", "events"}: events after `since` (all when None); the newest `limit` without
    `since`, the oldest `limit` with it. missed: re-read state, events after `since` are gone (retention or reset)."""
    if since is not None and since < 0:
        raise FactoryError("since must be 0 or more")
    allev = _event_files()
    oldest = allev[0]["seq"] if allev else None
    newest = allev[-1]["seq"] if allev else 0
    # missed: the events right after `since` were dropped by retention, or the log was reset below `since`
    missed = since is not None and ((oldest is not None and since < oldest - 1) or since > newest)
    rows = [e for e in allev if (since is None or e["seq"] > since) and typ in (None, e["type"])
            and project in (None, e.get("project"))]
    return {"missed": missed, "oldest": oldest, "events": rows[-limit:] if since is None else rows[:limit]}


def key():
    """The ?k= key, created on first use with mode 600. An empty key file is replaced."""
    try:
        with open(path(".key"), encoding="utf-8") as f:
            k = f.read().strip()
        if k:
            return k
    except FileNotFoundError:
        pass
    with lock():
        try:
            with open(path(".key"), encoding="utf-8") as f:
                k = f.read().strip()
        except FileNotFoundError:
            k = ""
        if not k:
            k = secrets.token_urlsafe(24)
            write_text(".key", k + "\n")
    return k


def rotate_key():
    """Under store.lock(), replace .key with a new random key (mode 600, atomic)."""
    with lock():
        k = secrets.token_urlsafe(24)
        write_text(".key", k + "\n")
        return k


# ---------- products and projects ----------

_MD_LINK_RE = re.compile(r"\[([^\[\]\r\n]*)\]\(([^()\r\n]*(?:\([^()\r\n]*\)[^()\r\n]*)*)\)")
_PLAIN_URL_RE = re.compile(r"(?i)(?:https?://|ftp://|\bwww\.)[^\s<>\"'`]+")


def strip_links(text):
    """Normalise NFKC and drop format/bidi chars first, then neutralise markdown/bare URLs while keeping text."""
    if text is None:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    s = s.replace("\r\n", "\n").replace("\r", " ")
    for _ in range(5):
        nxt = _MD_LINK_RE.sub(
            lambda m: (
                (f"{m.group(1).strip()} [url]" if m.group(1).strip() else "[url]")
                if re.match(r"\s*(?:https?://|ftp://|www\.|//)", m.group(2), re.I)
                else m.group(1)
            ),
            s,
        )
        if nxt == s:
            break
        s = nxt
    s = _PLAIN_URL_RE.sub("[url]", s)
    s = re.sub(r"\]\s*\(", "] (", s)
    return "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in s.split("\n")).strip()


def inbox():
    return read("inbox.json", {"seq": 0, "items": [], "resolved": []})


def snoozed(item, now=None):
    """True while an open inbox item waits under Snoozed. snooze.until is when it comes back."""
    s = item.get("snooze")
    return isinstance(s, dict) and str(s.get("until", "")) > iso(now or datetime.now(timezone.utc))


def add_ask_item(project, kind, title, short, context, options, reco, why, sender, thread, at=None, extra=None):
    """Insert one open inbox item (under store.lock()): the shared write path for every ask."""
    with lock():
        return insert_ask_item(project, kind, title, short, context, options, reco, why, sender, thread, at, extra)


def insert_ask_item(project, kind, title, short, context, options, reco, why, sender, thread, at=None, extra=None):
    """add_ask_item for a caller that already holds store.lock() (it is not reentrant).
    extra adds keys; it never replaces a core one."""
    box = inbox()
    box["seq"] += 1
    item = {"id": ("a" if kind == "action" else "d") + str(box["seq"]), "project": project, "kind": kind,
            "title": title, "short": short, "from": sender, "thread": thread, "at": at or now_iso(),
            "context": context, "options": options, "reco": reco, "why": why}
    for k, v in (extra.items() if isinstance(extra, dict) else ()):
        item.setdefault(k, v)
    from . import rewrite  # it imports store
    auto = rewrite.auto(sender)
    if auto:
        item["rewrite"] = rewrite.pending()
    box["items"].append(item)
    write("inbox.json", box)
    if auto:  # ponytail: one process per new item; a queue when a sweep files dozens at once
        rewrite.start(item["id"])
    return item


def close_item(item_id, at=None, superseded=False):
    """Move one open inbox item to the decision log. The caller holds store.lock() (it is not reentrant).
    superseded: a newer item replaces it, nobody decided anything, so the log does not show it.
    Returns the item; raises FactoryError when no open item has that id."""
    box = inbox()
    item = next((x for x in box["items"] if x["id"] == item_id), None)
    if not item:
        raise FactoryError(f"no open inbox item {item_id!r}")
    box["items"].remove(item)
    item["resolvedAt"] = at or now_iso()
    item["answer"] = read("answers.json", {}).get(item_id)
    if superseded:
        item["superseded"] = True
    box["resolved"].append(item)
    write("inbox.json", box)
    return item


def resolve_item(item_id, at=None):
    """close_item under store.lock(): the resolve path `factory resolve` uses."""
    with lock():
        return close_item(item_id, at)


def products():
    return read("products.json", {})


def new_product(key, name=None):
    return {"name": name or key, "workspaces": [], "repos": [], "run_labels": ["bug", "small-feature"]}


def project_rel(product, pid):
    return os.path.join("products", product, "projects", pid + ".json")


LINKS_REL = "thread-projects.json"


def thread_links():
    """{thread id: project id} set by `factory agent assign`; stale project ids are ignored by t3.thread_project."""
    links = read(LINKS_REL, {})
    return links if isinstance(links, dict) else {}


def set_thread_link(thread, project):
    """Link thread to project (None removes the link); the caller holds lock(). Returns the previous project."""
    links = thread_links()
    prev = links.pop(thread, None)
    if project:
        links[thread] = project
    write(LINKS_REL, links)
    return prev


def autopilot_links():
    """{thread id: project id} of enabled autopilot entries. t3.thread_project applies them to that thread only:
    an autopilot session (often a dispatcher) starts delegates for other projects, so they must not inherit it."""
    try:
        ap = autopilot().get("projects", {})
    except FactoryError:
        ap = {}
    return {e["thread"]: pid for pid, e in ap.items() if e.get("enabled") and e.get("thread")}


def projects():
    out = []
    root = path("products")
    if not os.path.isdir(root):
        return out
    for product in sorted(os.listdir(root)):
        d = os.path.join(root, product, "projects")
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if name.endswith(".json"):
                out.append(read(project_rel(product, name[:-5]), None))
    return [p for p in out if p]


def find_project(pid):
    for p in projects():
        if p["id"] == pid:
            return p
    raise FactoryError(f"no project {pid!r} (see: factory project list)")


def why_hidden(p):
    """Why a project cannot be drawn yet, or None. The build skips such projects; ask refuses them.
    A build project with no plan yet is drawn empty: hiding it left a new project with no page,
    no + New feature and no Assign."""
    if p["kind"] == "loop" and (not p.get("exps") or p.get("target") is None):
        return f"no baseline or target yet (factory loop meta {p['id']} ...)"
    return None


def project_of_kind(pid, kind):
    p = find_project(pid)
    if p["kind"] != kind:
        raise FactoryError(f"project {pid!r} is a {p['kind']} project, not {kind}")
    return p


def phase_of(p, name):
    for ph in p["phases"]:
        if ph["name"] == name:
            return ph
    raise FactoryError(f"no phase {name!r} in {p['id']} (phases: {', '.join(x['name'] for x in p['phases']) or 'none'})")


def snapshot(p):
    """Record today's scope and merged count: the project graph is drawn from these."""
    p["history"][datetime.now(timezone.utc).date().isoformat()] = [sum(x["total"] for x in p["phases"]),
                                             sum(x["merged"] for x in p["phases"])]


def set_units(pid, phase, merged, in_pr, blocked):
    """Set a build phase's unit counts by hand; None keeps a count. Returns the phase."""
    with lock():
        p = project_of_kind(pid, "build")
        ph = phase_of(p, phase)
        if ph.get("prs") and (merged is not None or in_pr is not None):
            raise FactoryError(f"counts of {phase} come from its PRs ({', '.join(k for k, _ in ph['prs'])}): the build sets them; "
                               f"only --blocked is set by hand (unlink with factory plan phase ... --pr '')")
        new = {k: v if v is not None else ph[k] for k, v in (("merged", merged), ("inPR", in_pr), ("blocked", blocked))}
        if ph.get("prs") and sum(u for _, u in ph["prs"]) + ph.get("handMerged", 0) + new["blocked"] > ph["total"]:
            raise FactoryError(f"blocked {new['blocked']} + the units its PRs carry ({sum(u for _, u in ph['prs'])})"
                               f" + kept merged ({ph.get('handMerged', 0)}) is more than the phase total {ph['total']}")
        if not ph.get("prs") and sum(new.values()) > ph["total"]:
            raise FactoryError(f"merged + in PR + blocked = {sum(new.values())} is more than the phase total {ph['total']}")
        ph.update(new)
        snapshot(p)
        save_project(p)
    return ph


def refuse_same_name(product, name, existing):
    """The page shows a new project only after the next build, so the owner may create it again."""
    same = next((p for p in existing if p["product"] == product and not p.get("closedAt")
                 and p["name"].casefold() == name.casefold()), None)
    if same:
        raise FactoryError(f"{same['name']!r} already exists on this product. A new project can take up to "
                           "10 min to show after a reload")


def add_project(product, kind, name, pid=None, feat="", prio=None, metric="", unit="", baseline=None, target=None, files=(), answers=()):
    """Create a project. With no pid, one is made from the name, and the name of an open project is refused."""
    if product not in products():
        raise FactoryError(f"no product {product!r} (add it: factory product set {product} --name ...)")
    if pid is not None:
        check_id(pid, "project id")
    check_target(baseline, target)
    with lock():
        existing = projects()
        taken = {p["id"] for p in existing}
        if pid is None:
            refuse_same_name(product, name, existing)
            base = slug(name)[:36].strip("-")  # room for "-999"
            pid, n = base, 2
            while pid in taken:
                pid, n = f"{base}-{n}", n + 1
        elif pid in taken:
            raise FactoryError(f"project {pid!r} already exists")
        p = {"id": pid, "product": product, "kind": kind, "name": name, "feat": feat,
             "prio": prio, "next": [], "prs": [], "match": [], "createdAt": now_iso()}
        if files:
            p["files"] = list(files)
        if answers:
            p["answers"] = list(answers)
        if kind == "build":
            p.update(phases=[], scopes=[], added=0, history={})
        elif kind == "loop":
            p.update(metric=metric, unit=unit, baseline=baseline, target=target,
                     exps=[] if baseline is None else [["Baseline", baseline, 1]], running=None, lastActive=None)
        save_project(p)
    return p


def check_target(baseline, target):
    if baseline is not None and target is not None and target <= baseline:
        raise FactoryError("the target must be above the baseline: the page only draws metrics where higher "
                           "is better (for a lower-is-better metric, record its inverse or the saving)")


def save_project(p):
    write(project_rel(p["product"], p["id"]), p)


# ---------- prototypes ----------

PROTOS_REL = "protos.json"


def protos():
    """protos.json, refused unless it is a list of {id, versions: [dict, ...]} (a bad shape would blank the page)."""
    data = read(PROTOS_REL, [])
    ok = isinstance(data, list) and all(
        isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("versions"), list)
        and p["versions"] and all(isinstance(v, dict) and type(v.get("v")) is int for v in p["versions"])
        for p in data)
    if not ok:
        raise FactoryError(f"{path(PROTOS_REL)} is not a list of prototypes: fix or restore it")
    return data


def proto_token(rel):
    """Opens only this one prototype file: the page links use it instead of the dashboard key,
    so a prototype's own scripts never see the key."""
    return hmac.new(key().encode(), rel.encode(), hashlib.sha256).hexdigest()[:32]


def save_protos(protos):
    write(PROTOS_REL, protos)


def find_proto(protos, pid):
    return next((p for p in protos if p.get("id") == pid), None)


# ---------- autopilot ----------

AUTOPILOT_REL = "autopilot.json"
MAX_WORKERS = 4  # parallel delegate workers one autopilot nudge may start


def workers_ok(v):
    return type(v) is int and 1 <= v <= MAX_WORKERS


MAX_PER_DAY_LIMIT = 1000  # biggest per-project daily nudge max, own or default


def per_day_ok(v):
    return type(v) is int and 1 <= v <= MAX_PER_DAY_LIMIT


def autopilot():
    """autopilot.json, refused unless it is {paused, projects: {id: {thread, goal, ...}}}
    (a bad shape would blank the Autopilot view)."""
    data = read(AUTOPILOT_REL, {"paused": False, "pausedAt": None, "daily_cap": 12, "projects": {}})

    def entry_ok(v):
        if not isinstance(v, dict):
            return False
        if not isinstance(v.get("thread"), str) or not isinstance(v.get("goal"), str):
            return False
        every = v.get("every_hours")  # 0 = timer off
        if type(every) is not int or not 0 <= every <= 1000:
            return False
        if v.get("max_per_day") is not None and not per_day_ok(v["max_per_day"]):  # None = follows the default
            return False
        for k, kind in (("events", dict), ("seen", dict), ("held", list), ("proposal", dict)):
            if v.get(k) is not None and not isinstance(v[k], kind):
                return False
        if v.get("goal_status") is not None and not isinstance(v["goal_status"], str):
            return False
        if v.get("asked_at") is not None and not isinstance(v["asked_at"], str):
            return False
        if not all(isinstance(h, dict) and isinstance(h.get("text"), str) for h in v.get("held") or []):
            return False
        if not isinstance(v.get("enabled"), bool):
            return False
        if "workers" in v and not workers_ok(v["workers"]):
            return False
        hist = v.get("history", [])
        if not isinstance(hist, list) or not all(isinstance(h, dict) for h in hist):
            return False
        nudged = v.get("nudged_on")
        if nudged is not None and not isinstance(nudged, dict):
            return False
        return True

    ok = (isinstance(data, dict) and isinstance(data.get("projects"), dict)
          and type(data.get("daily_cap", 12)) is int
          and per_day_ok(data.get("default_max_per_day", 4))
          and isinstance(data.get("removed", []), list) and all(isinstance(x, str) for x in data.get("removed", []))
          and all(isinstance(k, str) and entry_ok(v) for k, v in data.get("projects", {}).items()))
    if not ok:
        raise FactoryError(f"{path(AUTOPILOT_REL)} is not an autopilot config: fix or restore it")
    return data


def save_autopilot(data):
    write(AUTOPILOT_REL, data)

ROADMAP_REL = "roadmap.json"


def roadmap():
    """roadmap.json, refused unless it has {items: [...], sources: {...}}."""
    data = read(ROADMAP_REL, {"items": [], "sources": {}})
    if not isinstance(data, dict) or not isinstance(data.get("items"), list) or not isinstance(data.get("sources"), dict):
        raise FactoryError(f"{path(ROADMAP_REL)} is not valid: fix or restore it")
    local = data.get("local", {})
    if not isinstance(local, dict) or not all(isinstance(v, dict) for v in local.values()):
        raise FactoryError(f"{path(ROADMAP_REL)} has an invalid local map: fix or restore it")
    for it in data["items"]:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not isinstance(it.get("product"), str):
            raise FactoryError(f"{path(ROADMAP_REL)} has invalid item: fix or restore it")
        if not isinstance(it.get("title"), str) or not isinstance(it.get("lane"), str):
            raise FactoryError(f"{path(ROADMAP_REL)} has invalid item: fix or restore it")
    return data


def save_roadmap(data):
    write(ROADMAP_REL, data)


def proto_built_target(proto):
    """Newest version of proto that got past review, or its newest version when none did."""
    versions = proto.get("versions", [])
    # the newest version that got past review; an older validated one under a built one is history
    return next((v for v in versions if v.get("status") in ("validated", "built")), versions[0])


def validated_proto_target(proto):
    """Return proto_built_target(proto) when it can be marked built: validated, and once any PR is linked,
    every case in some link. Otherwise raise FactoryError (callers check before the mark-built gate)."""
    target = proto_built_target(proto)
    if target.get("status") != "validated":
        raise FactoryError(f"{proto.get('id')} v{target.get('v')} is {target.get('status')}, not validated")
    from . import cases  # here, not at the top: cases imports this module
    if target.get("cases_prs") and (left := cases.unlinked_case_ids(target)):
        raise FactoryError(f"{proto.get('id')}: cases {', '.join(left)} are in no linked PR: link the PR that builds them first")
    return target


def mark_proto_built(proto_id, pr=0):
    """Mark a prototype's newest reviewed version built; it must be validated."""
    with lock():
        all_protos = protos()
        proto = find_proto(all_protos, proto_id)
        if proto is None:
            raise FactoryError(f"no prototype {proto_id!r} (see: factory proto list)")
        target = validated_proto_target(proto)
        target["status"] = "built"
        target["pr"] = pr
        save_protos(all_protos)
    return target


def unmark_proto_built(proto_id):
    """Undo the PM's own mark (pm undo built): the newest built version goes back to validated. Refuses a
    version that carries a PR count, so it never reverts an owner's `factory proto built --pr N`."""
    with lock():
        all_protos = protos()
        proto = find_proto(all_protos, proto_id)
        if proto is None:
            raise FactoryError(f"no prototype {proto_id!r} (see: factory proto list)")
        target = proto_built_target(proto)
        if target.get("status") != "built" or target.get("pr"):
            raise FactoryError(f"{proto_id} v{target.get('v')} was not marked built by the PM: nothing to undo")
        target["status"] = "validated"
        target.pop("pr", None)
        save_protos(all_protos)
    return target
