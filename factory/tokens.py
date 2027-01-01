"""Token counts and costs across Claude, Antigravity, and OpenCode telemetry.

Telemetry sources:
- Claude: T3's usage scan cache (newest ~/.t3/userdata/usage-scan-cache-v<N>.json and its .changes file)
- Antigravity: SQLite conversation DBs (~/.t3/userdata/providers/antigravity/*/antigravity-acp/conversations/<id>.db)
  table gen_metadata (protobuf data blob)
- OpenCode: SQLite database (~/.local/share/opencode/opencode.db) table session_message and message

Counting rule:
input + cache writes + output counted towards total; cache reads tracked separately.
Est. cost from per-model USD price table in MODEL_PRICES, EUR beside it with fixed rate constant EUR_USD_RATE.
"""
import contextlib
import glob
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from . import store
from .store import FactoryError, iso

CACHE_VERSION = 4
CLAUDE_LAYOUT_CHECKED = 23  # newest T3 usage cache layout checked by hand
WINDOW = timedelta(hours=24)
SESSION_GAP_WINDOW = timedelta(days=7)
SESSION_GAP_SLACK = timedelta(hours=1)  # a run that ended just before the scan may not be in it yet
SESSION_GAP_SHARE = 0.2  # a single odd session among many is not a broken reader
RUN_SLACK = 60  # seconds: T3 and Claude stamp the same run with their own clocks
# saved for an added instance in place of the warnings themselves, which describe the machine's files
SCOPED_WARNING = "Claude token usage was only partly read, or its format is not checked yet"
EUR_USD_RATE = 0.92  # 1 USD = 0.92 EUR (fixed rate)

# Per-model prices in USD per 1,000,000 tokens (official first-party rates)
# 5-min cache write = 1.25x input, 1-hour cache write = 2x input
MODEL_PRICES = {
    # Claude models
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.0},
    "claude-opus-5": {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25},
    "claude-opus-4-7": {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25},
    "claude-opus-4-6": {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.10, "cache_write": 2.50},
    "claude-sonnet-5": {"input": 2.0, "output": 10.0, "cache_read": 0.20, "cache_write": 2.50},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0, "cache_read": 0.10, "cache_write": 1.25},
    "claude-fable-5-2": {"input": 8.0, "output": 40.0, "cache_read": 0.20, "cache_write": 10.0},
    "claude-fable-5-1": {"input": 10.0, "output": 50.0, "cache_read": 0.25, "cache_write": 12.50},
    "claude-fable-5": {"input": 10.0, "output": 50.0, "cache_read": 0.25, "cache_write": 12.50},
}

MODEL_ALIASES = {
    "claude-haiku-4-5-20251001": "claude-haiku-4-5",
}


T3_KEYS = ("thread", "parentThread")  # Open in T3 fields carried to the Tokens table


def normalize_model(model):
    if not model:
        return ""
    m = model.lower().strip()
    for prefix in ("opencode/", "opencode-go/", "antigravity/", "claude/"):
        if m.startswith(prefix):
            m = m[len(prefix):]
    return m


def canonical_model(model):
    """Canonical model name: provider prefix and -thinking suffix stripped, alias resolved."""
    m = normalize_model(model).removesuffix("-thinking")  # thinking variants bill at the base model's price
    return MODEL_ALIASES.get(m, m)


def model_cost(model, input_tokens, output_tokens, cache_read=0, cache_write=0, cache_write_1h=0):
    """USD, or None for an unpriced model. cache_write_1h is the part of cache_write with the 1-hour TTL."""
    p = MODEL_PRICES.get(canonical_model(model))
    if not p:
        return None
    cost = (input_tokens * p["input"] + output_tokens * p["output"]
            + cache_read * p["cache_read"] + cache_write * p["cache_write"]
            + cache_write_1h * (2 * p["input"] - p["cache_write"])) / 1_000_000.0
    return cost


def _reason(e):
    """Why a file could not be read, without the path that the text of an OSError carries."""
    return e.strerror or type(e).__name__ if isinstance(e, OSError) else str(e)


def _changes_path(path):
    return os.path.realpath(path) + ".changes"  # a linked cache has its changes beside the real file


def cache_mtime(path):
    """When T3 last wrote the cache or its changes. OSError without a cache."""
    mtime = os.path.getmtime(path)
    with contextlib.suppress(OSError):
        mtime = max(mtime, os.path.getmtime(_changes_path(path)))
    return mtime


def cache_path():
    """FACTORY_USAGE_CACHE, else the last-written cache: T3 renames the file on every format change,
    and a downgraded T3 leaves a stale higher-numbered one behind."""
    if os.environ.get("FACTORY_USAGE_CACHE"):
        return os.environ["FACTORY_USAGE_CACHE"]
    prefix = os.path.expanduser("~/.t3/userdata/usage-scan-cache-v")
    found = []
    for p in glob.glob(glob.escape(prefix) + "*.json"):
        if p[len(prefix):-5].isdigit():
            with contextlib.suppress(OSError):  # deleted between glob and stat
                found.append((cache_mtime(p), p))
    return max(found)[1] if found else prefix + "*.json"


def opencode_db_path():
    return os.environ.get("FACTORY_OPENCODE_DB") or os.path.expanduser("~/.local/share/opencode/opencode.db")


def antigravity_dir():
    return os.environ.get("FACTORY_ANTIGRAVITY_DIR") or os.path.expanduser("~/.t3/userdata/providers/antigravity")


def _entry_ok(f, models, sessions):
    """One `files` entry of the usage cache. Checked by shape, not version number: v9 to v23 Claude rows
    start with the same numbers, [ms, model, session, input, cache read, cache write, output, reasoning,
    dedupe key], and later versions only append (column 13: the 1-hour part of the cache write)."""
    if not (isinstance(f, dict) and "p" in f and isinstance(f.get("r"), list)):
        return False
    return f["p"] != "claude" or all(
        isinstance(r, list) and len(r) >= 7
        and all(isinstance(v, (int, float)) for v in r[:8] + r[13:14])
        and isinstance(r[1], int) and 0 <= r[1] < len(models)
        and isinstance(r[2], int) and 0 <= r[2] < len(sessions)
        and isinstance(models[r[1]], str) and isinstance(sessions[r[2]], (str, type(None)))
        and (len(r) < 9 or r[8] is None or isinstance(r[8], str))  # a number here means a column was inserted
        for r in f["r"])


def _expand_refs(files):
    """Since v23 a Claude row that repeats one from an earlier file is [that file, first row, count], and the
    entry names its session. Put the full rows back. A reference that leads nowhere stays, for _entry_ok to drop."""
    earlier = {}

    def rows(f):
        for r in f["r"]:
            if not (isinstance(r, list) and len(r) == 3):
                yield r
                continue
            source, first, count = r
            source = earlier.get(source) if isinstance(source, str) else None
            if (source and isinstance(f.get("session"), int) and isinstance(first, int) and isinstance(count, int)
                    and 0 <= first < first + count <= len(source["r"])):
                for s in source["r"][first:first + count]:
                    yield [*s[:2], f["session"], *s[3:]] if isinstance(s, list) else s
            else:
                yield r

    for path, f in files.items():
        if isinstance(f, dict) and f.get("p") == "claude" and isinstance(f.get("r"), list):
            f["r"] = list(rows(f))
            earlier[path] = f


def _read_cache(path, warnings, base_id=None):
    """One cache file and the paths it lists. Entries with an unexpected shape are dropped with a warning.
    base_id: for a changes file, the base it must belong to; (None, []) when it was made for another one."""
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if base_id is not None and isinstance(d, dict) and isinstance(d.get("baseId"), str) and d["baseId"] != base_id:
        return None, []  # left behind: nothing in it counts, not even what is wrong with it
    if not (isinstance(d, dict) and isinstance(d.get("sessions"), list) and isinstance(d.get("models"), list)
            and isinstance(d.get("files"), dict)):
        raise FactoryError(f"T3 usage cache format changed (expected sessions, models and files): {store.machine_path(path)}")
    paths = list(d["files"])
    _expand_refs(d["files"])
    bad = [k for k, f in d["files"].items() if not _entry_ok(f, d["models"], d["sessions"])]
    if bad:
        warnings.append(f"T3 usage cache format changed ({len(bad)} of {len(d['files'])} file entries skipped, "
                        f"unexpected shape): {store.machine_path(path)}")
        for k in bad:
            del d["files"][k]
    return d, paths


def _apply_changes(d, paths, path, warnings):
    """Since v23 T3 leaves the cache as it is and writes what changed since to <cache>.changes, until it writes
    the whole cache again. Same rules as T3: a changed entry replaces the whole old one, and changes made for
    another base are ignored. Returns when the changes were written, or 0 when none were applied."""
    changes_file = _changes_path(path)
    if not isinstance(d.get("baseId"), str) or not os.path.exists(changes_file):
        return 0
    try:
        written = os.path.getmtime(changes_file)  # before reading, as in load()
        changes, changed_paths = _read_cache(changes_file, warnings, d["baseId"])
    except (FactoryError, OSError, ValueError) as e:
        warnings.append(f"T3 usage cache changes unreadable, newer Claude usage is missing: {_reason(e)}")
        return 0
    if changes is None or changes.get("baseId") != d["baseId"]:
        return 0
    # Its rows index its own models and sessions: add those lists after ours and move the indexes along.
    # Only Claude rows are moved, the only ones read from this cache.
    for f in changes["files"].values():
        if f["p"] == "claude":
            f["r"] = [[r[0], r[1] + len(d["models"]), r[2] + len(d["sessions"]), *r[3:]] for r in f["r"]]
    d["models"] += changes["models"]
    d["sessions"] += changes["sessions"]
    d["files"].update(changes["files"])
    # `order` is [start, count] runs over the base's paths, then the new ones. A path in no run is gone.
    order = changes.get("order")
    if order is None:
        return written
    known = set(paths)
    paths = paths + [p for p in changed_paths if p not in known]
    if not (isinstance(order, list) and all(
            isinstance(run, list) and len(run) == 2 and all(isinstance(n, int) for n in run)
            and 0 <= run[0] < run[0] + run[1] <= len(paths) for run in order)):
        warnings.append(f"T3 usage cache format changed (order of files): {store.machine_path(changes_file)}")
        return written
    d["files"] = {p: d["files"][p] for start, count in order for p in paths[start:start + count] if p in d["files"]}
    return written


def load(path=None, warnings=None):
    """The usage cache with T3's later changes applied, and when T3 last wrote what was read."""
    path = path or cache_path()
    warnings = [] if warnings is None else warnings
    try:
        written = os.path.getmtime(path)  # before reading: a write in between must look newer than what we return
        d, paths = _read_cache(path, warnings)
    except FileNotFoundError:
        raise FactoryError(f"T3 usage cache not found: {store.machine_path(path)}")
    if paths and not d["files"]:
        raise FactoryError(warnings.pop())
    written = max(written, _apply_changes(d, paths, path, warnings))
    version = d.get("version")
    if isinstance(version, int) and version > CLAUDE_LAYOUT_CHECKED:
        warnings.append(f"T3 usage cache v{version} is newer than v{CLAUDE_LAYOUT_CHECKED}, the last layout "
                        f"checked by hand: check the Claude token numbers: {store.machine_path(path)}")
    return d, datetime.fromtimestamp(written, timezone.utc)


def decode_antigravity_blob(data):
    """Pure-Python varint/wire decoder for Antigravity gen_metadata protobuf BLOB.

    Extracts:
      field 1 -> sub-message
        field 4 = UsageMetadata (tag 2: prompt, 3: cand, 5: cached, 9: thought)
        field 9 -> field 4 -> field 1 = step epoch seconds
        field 21 = model name
    """
    try:
        pos, L = 0, len(data)
        f1_data = None
        while pos < L:
            b = data[pos]; pos += 1; tag = b & 0x7F; shift = 7
            while b & 0x80 and pos < L:
                b = data[pos]; pos += 1; tag |= (b & 0x7F) << shift; shift += 7
            wire, fn = tag & 7, tag >> 3
            if wire == 0:
                while pos < L and (data[pos] & 0x80): pos += 1
                if pos < L: pos += 1
            elif wire == 2:
                b = data[pos]; pos += 1; l = b & 0x7F; shift = 7
                while b & 0x80 and pos < L:
                    b = data[pos]; pos += 1; l |= (b & 0x7F) << shift; shift += 7
                if fn == 1: f1_data = data[pos:pos+l]; break
                pos += l
            elif wire == 1: pos += 8
            elif wire == 5: pos += 4
            else: break
        if not f1_data:
            return None

        pos, L = 0, len(f1_data)
        usage = None; f9_data = None; model = ""
        while pos < L:
            b = f1_data[pos]; pos += 1; tag = b & 0x7F; shift = 7
            while b & 0x80 and pos < L:
                b = f1_data[pos]; pos += 1; tag |= (b & 0x7F) << shift; shift += 7
            wire, fn = tag & 7, tag >> 3
            if wire == 0:
                while pos < L and (f1_data[pos] & 0x80): pos += 1
                if pos < L: pos += 1
            elif wire == 2:
                b = f1_data[pos]; pos += 1; l = b & 0x7F; shift = 7
                while b & 0x80 and pos < L:
                    b = f1_data[pos]; pos += 1; l |= (b & 0x7F) << shift; shift += 7
                sub = f1_data[pos:pos+l]; pos += l
                if fn == 4: usage = sub
                elif fn == 9: f9_data = sub
                elif fn == 21: model = sub.decode("utf-8", "replace")
            elif wire == 1: pos += 8
            elif wire == 5: pos += 4
            else: break

        prompt = cand = cached = thought = 0
        if usage:
            pos, L = 0, len(usage)
            while pos < L:
                b = usage[pos]; pos += 1; tag = b & 0x7F; shift = 7
                while b & 0x80 and pos < L:
                    b = usage[pos]; pos += 1; tag |= (b & 0x7F) << shift; shift += 7
                wire, fn = tag & 7, tag >> 3
                if wire == 0:
                    b = usage[pos]; pos += 1; val = b & 0x7F; shift = 7
                    while b & 0x80 and pos < L:
                        b = usage[pos]; pos += 1; val |= (b & 0x7F) << shift; shift += 7
                    if fn == 2: prompt = val
                    elif fn == 3: cand = val
                    elif fn == 5: cached = val
                    elif fn == 9: thought = val
                elif wire == 2:
                    b = usage[pos]; pos += 1; l = b & 0x7F; shift = 7
                    while b & 0x80 and pos < L:
                        b = usage[pos]; pos += 1; l |= (b & 0x7F) << shift; shift += 7
                    pos += l
                elif wire == 1: pos += 8
                elif wire == 5: pos += 4
                else: break

        sec = 0
        if f9_data:
            pos, L = 0, len(f9_data); f9_4 = None
            while pos < L:
                b = f9_data[pos]; pos += 1; tag = b & 0x7F; shift = 7
                while b & 0x80 and pos < L:
                    b = f9_data[pos]; pos += 1; tag |= (b & 0x7F) << shift; shift += 7
                wire, fn = tag & 7, tag >> 3
                if wire == 2:
                    b = f9_data[pos]; pos += 1; l = b & 0x7F; shift = 7
                    while b & 0x80 and pos < L:
                        b = f9_data[pos]; pos += 1; l |= (b & 0x7F) << shift; shift += 7
                    if fn == 4: f9_4 = f9_data[pos:pos+l]; break
                    pos += l
                elif wire == 0:
                    while pos < L and (f9_data[pos] & 0x80): pos += 1
                    if pos < L: pos += 1
                elif wire == 1: pos += 8
                elif wire == 5: pos += 4
                else: break
            if f9_4:
                pos, L = 0, len(f9_4)
                while pos < L:
                    b = f9_4[pos]; pos += 1; tag = b & 0x7F; shift = 7
                    while b & 0x80 and pos < L:
                        b = f9_4[pos]; pos += 1; tag |= (b & 0x7F) << shift; shift += 7
                    wire, fn = tag & 7, tag >> 3
                    if wire == 0 and fn == 1:
                        b = f9_4[pos]; pos += 1; sec = b & 0x7F; shift = 7
                        while b & 0x80 and pos < L:
                            b = f9_4[pos]; pos += 1; sec |= (b & 0x7F) << shift; shift += 7
                        break
                    elif wire == 0:
                        while pos < L and (f9_4[pos] & 0x80): pos += 1
                        if pos < L: pos += 1
                    elif wire == 2:
                        b = f9_4[pos]; pos += 1; l = b & 0x7F; shift = 7
                        while b & 0x80 and pos < L:
                            b = f9_4[pos]; pos += 1; l |= (b & 0x7F) << shift; shift += 7
                        pos += l
                    elif wire == 1: pos += 8
                    elif wire == 5: pos += 4
                    else: break

        return {"model": model, "prompt": prompt, "cand": cand, "cached": cached, "thought": thought, "sec": sec}
    except Exception:
        return None


def load_tokens_cache():
    p = store.path("tokens-cache.json")
    default = {"version": CACHE_VERSION, "antigravity": {}, "claude": {}}
    try:
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            return default
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return default

    if not isinstance(d, dict) or d.get("version") != CACHE_VERSION:
        return default
    if not isinstance(d.get("antigravity"), dict) or not isinstance(d.get("claude"), dict):
        return default
    return d


def save_tokens_cache(cache_data, dirty=True):
    if not dirty:
        return
    try:
        cache_data["version"] = CACHE_VERSION
        store.write_text("tokens-cache.json", json.dumps(cache_data, ensure_ascii=False) + "\n")
    except Exception:
        pass


def load_claude_events(since_sec, warnings=None, now=None, cache_data=None):
    """Load Claude events since since_sec from T3 usage scan cache."""
    warnings = [] if warnings is None else warnings
    path = cache_path()
    if not os.path.exists(path):
        warnings.append(f"Claude usage cache not found: {store.machine_path(path)}")
        return [], None

    try:
        mtime = cache_mtime(path)
        saved = (cache_data or {}).get("claude", {})
        if saved.get("mtime") == mtime and "events" in saved and saved.get("since_sec", 0) <= since_sec:
            events = [e for e in saved["events"] if e["time"] >= since_sec]
            scanned_at = datetime.fromisoformat(saved["scanned_at"]) if saved.get("scanned_at") \
                else datetime.fromtimestamp(mtime, timezone.utc)
            parse_warnings = saved.get("warnings", [])
        else:
            parse_warnings = []
            cache, scanned_at = load(path, parse_warnings)
            since_ms = since_sec * 1000
            best = {}
            for f in cache["files"].values():
                if f.get("p") != "claude":
                    continue
                for i, r in enumerate(f["r"]):
                    # Keep only 30 days of events
                    if r[0] < since_ms:
                        continue
                    k = r[8] if len(r) > 8 and r[8] else (id(f), i)
                    if k not in best or r[6] > best[k][6]:
                        best[k] = r

            sessions = cache["sessions"]
            models = cache["models"]
            # Cache token counts only, no cost
            events = [{
                "provider": "Claude",
                "session_id": sessions[r[2]] if 0 <= r[2] < len(sessions) else None,
                "time": r[0] / 1000.0,
                "model": models[r[1]] if 0 <= r[1] < len(models) else "",
                "input": r[3],
                "output": r[6],
                "cache_read": r[4],
                "cache_write": r[5],
                # never more than the whole cache write
                "cache_write_1h": min(r[13], r[5]) if len(r) > 13 else 0,
                "total": r[3] + r[5] + r[6],
            } for r in best.values()]

            if cache_data is not None:
                cache_data["claude"] = {
                    "mtime": mtime,
                    "since_sec": since_sec,
                    "scanned_at": scanned_at.isoformat(),
                    "events": events,
                    "warnings": parse_warnings,  # repeated while these saved events are served
                }

        if (now or datetime.now(timezone.utc)) - scanned_at > WINDOW:
            warnings.append(f"Claude usage cache last written {scanned_at:%Y-%m-%d}: "
                            "open T3's usage view to refresh it")

        # Compute cost dynamically at read time!
        events = [
            {**e, "cost": model_cost(e.get("model", ""), e.get("input", 0), e.get("output", 0),
                                     e.get("cache_read", 0), e.get("cache_write", 0), e.get("cache_write_1h", 0))}
            for e in events
        ]
    except Exception as e:
        warnings.append(f"Claude usage cache unreadable: {_reason(e)}")
        return [], None

    warnings.extend(parse_warnings)
    return events, scanned_at


def session_gap(proj, events, scanned_at, now):
    """A warning when Claude sessions that T3 ran have no usage in `events` during their latest run, else None. It
    needs nothing of the cache's layout, so it also catches a format change that no other check knows.
    proj: t3.load_projections()."""
    if scanned_at is None:  # no scan to compare with: load_claude_events says so
        return None
    used = {}
    for e in events:
        used.setdefault(e.get("session_id"), []).append(e["time"])
    account = proj["native_account"]
    since, until = now - SESSION_GAP_WINDOW, scanned_at - SESSION_GAP_SLACK
    ran = missing = 0
    for sid, tid in proj["tid_by_native"].items():
        if proj["native_driver"].get(sid) != "claudeAgent":
            continue
        ids = proj["native_by_tid"].get(tid, ())
        # a run that failed may have used nothing, and one that two sessions of the thread could have done says nothing
        runs = [r for r in proj["runs_by_tid"].get(tid, ())
                if r["status"] == "completed" and r["requested"] and r["completed"]
                and since <= r["requested"] and r["completed"] <= until
                and [i for i in ids if not (account.get(i) and r["instance"]) or account[i] == r["instance"]] == [sid]]
        if runs:
            last = max(runs, key=lambda r: r["completed"])
            start, end = last["requested"].timestamp() - RUN_SLACK, last["completed"].timestamp() + RUN_SLACK
            # usage up to the end of an earlier run is that run's, also when this one began seconds later
            start = max([start, *(r["completed"].timestamp() for r in proj["runs_by_tid"][tid]
                                  if r["completed"] and r["completed"] <= last["requested"])])
            ran += 1
            missing += not any(start < at <= end for at in used.get(sid, ()))
    if missing and missing >= ran * SESSION_GAP_SHARE:
        return (f"{missing} of {ran} Claude sessions that T3 ran in the last {SESSION_GAP_WINDOW.days} days have no token "
                "usage for their latest run: the usage cache is read wrong or incomplete, so Claude tokens and costs are too low")
    return None


def check_scan(now=None):
    """For factory doctor: one line when the Claude numbers can be trusted, a FactoryError naming what is wrong if not."""
    from . import t3
    now = now or datetime.now(timezone.utc)
    warnings = []
    events, scanned_at = load_claude_events((now - SESSION_GAP_WINDOW).timestamp() - RUN_SLACK, warnings, now)
    if not store.added_instance():  # T3's sessions are the machine's, not this instance's
        try:
            with closing(t3.connect()) as con:
                gap = session_gap(t3.load_projections(con, include_gone=True), events, scanned_at, now)
        except (sqlite3.Error, OSError, FactoryError):
            gap = None  # the "t3 database" check reports it
        if gap:
            warnings.append(gap)
    if warnings:
        raise FactoryError("; ".join(warnings))
    return f"{store.machine_path(cache_path())} (scanned {scanned_at:%Y-%m-%d %H:%M} UTC)"


def load_opencode_events(since_sec, warnings=None):
    """Load OpenCode events since since_sec from opencode.db (read-only)."""
    events = []
    path = opencode_db_path()
    if not os.path.exists(path):
        # Finding 1: missing OpenCode DB is not an error
        return events
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        since_ms = since_sec * 1000

        v2_session_ids = set()
        has_v2 = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_v2'").fetchone())
        if has_v2:
            for (sid,) in con.execute("SELECT id FROM session_v2"):
                v2_session_ids.add(sid)

        has_sm = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_message'").fetchone())
        if has_sm:
            cur = con.execute("SELECT session_id, time_created, data FROM session_message WHERE time_created >= ?", (since_ms,))
            for sess_id, time_created, data_str in cur:
                try:
                    d = json.loads(data_str or "{}")
                except Exception:
                    continue
                tok = d.get("tokens")
                if not tok:
                    continue
                m = d.get("modelID") or (d.get("model") if isinstance(d.get("model"), str) else (d.get("model") or {}).get("modelID") or (d.get("model") or {}).get("id")) or ""
                inp = tok.get("input", 0)
                out = tok.get("output", 0) + tok.get("reasoning", 0)
                cw = (tok.get("cache") or {}).get("write", 0)
                cr = (tok.get("cache") or {}).get("read", 0)
                tot = inp + cw + out
                raw_cost = d.get("cost")
                if raw_cost is not None:
                    try:
                        cost = float(raw_cost)
                    except (ValueError, TypeError):
                        cost = model_cost(m, inp, out, cr, cw)
                else:
                    cost = model_cost(m, inp, out, cr, cw)
                events.append({
                    "provider": "OpenCode",
                    "session_id": sess_id,
                    "time": time_created / 1000.0,
                    "model": m,
                    "input": inp,
                    "output": out,
                    "cache_read": cr,
                    "cache_write": cw,
                    "total": tot,
                    "cost": cost,
                })

        has_msg = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message'").fetchone())
        if has_msg:
            cur = con.execute("SELECT session_id, time_created, data FROM message WHERE time_created >= ?", (since_ms,))
            for sess_id, time_created, data_str in cur:
                if sess_id in v2_session_ids:
                    continue  # de-duplicate legacy messages whose sessions also exist in v2
                try:
                    d = json.loads(data_str or "{}")
                except Exception:
                    continue
                tok = d.get("tokens")
                if not tok:
                    continue
                m = d.get("modelID") or (d.get("model") if isinstance(d.get("model"), str) else (d.get("model") or {}).get("modelID")) or ""
                inp = tok.get("input", 0)
                out = tok.get("output", 0) + tok.get("reasoning", 0)
                cw = (tok.get("cache") or {}).get("write", 0)
                cr = (tok.get("cache") or {}).get("read", 0)
                tot = inp + cw + out
                raw_cost = d.get("cost")
                if raw_cost is not None:
                    try:
                        cost = float(raw_cost)
                    except (ValueError, TypeError):
                        cost = model_cost(m, inp, out, cr, cw)
                else:
                    cost = model_cost(m, inp, out, cr, cw)
                events.append({
                    "provider": "OpenCode",
                    "session_id": sess_id,
                    "time": time_created / 1000.0,
                    "model": m,
                    "input": inp,
                    "output": out,
                    "cache_read": cr,
                    "cache_write": cw,
                    "total": tot,
                    "cost": cost,
                })
        con.close()
    except Exception as e:
        if warnings is not None:
            warnings.append(f"OpenCode database read error ({store.machine_path(path)}): {e}")
    return events


def load_antigravity_events(since_sec, warnings=None, cache_data=None):
    """Load Antigravity events since since_sec from conversation DBs (read-only)."""
    events = []
    base = antigravity_dir()
    db_env = os.environ.get("FACTORY_ANTIGRAVITY_DB")
    if db_env:
        dbs = [db_env]
    else:
        dbs = glob.glob(os.path.join(base, "*", "antigravity-acp", "conversations", "*.db"))
    if not dbs:
        return events

    ag_cache = (cache_data or {}).get("antigravity", {})
    new_cache = {}

    for db_path in dbs:
        try:
            mtime = os.path.getmtime(db_path)
            size = os.path.getsize(db_path)
            wal_path = db_path + "-wal"
            if os.path.exists(wal_path):
                try:
                    wal_mtime = os.path.getmtime(wal_path)
                    mtime = max(mtime, wal_mtime)
                    size += os.path.getsize(wal_path)
                except OSError:
                    pass

            # Skip if file freshness is older than window (Finding 8: keep 30 days)
            if mtime < since_sec:
                continue

            cache_key = [mtime, size, CACHE_VERSION]
            cached_entry = ag_cache.get(db_path)
            if cached_entry and cached_entry.get("key") == cache_key:
                raw_events = cached_entry.get("events", [])
                new_cache[db_path] = cached_entry
                for ev in raw_events:
                    if ev["time"] >= since_sec:
                        # Finding 4: compute cost at read time!
                        cost = model_cost(ev.get("model", ""), ev.get("input", 0), ev.get("output", 0),
                                          ev.get("cache_read", 0), ev.get("cache_write", 0))
                        events.append({**ev, "cost": cost})
                continue

            conv_id = os.path.splitext(os.path.basename(db_path))[0]
            db_events = []
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            for (blob,) in con.execute("SELECT data FROM gen_metadata WHERE length(data) > 20"):
                res = decode_antigravity_blob(blob)
                if not res:
                    continue
                inp = res["prompt"]
                out = res["cand"]
                cr = res["cached"]
                cw = 0
                tot = inp + cw + out
                # Finding 4: cache token counts only, no cost
                ev = {
                    "provider": "Antigravity",
                    "session_id": conv_id,
                    "time": float(res["sec"]),
                    "model": res["model"],
                    "input": inp,
                    "output": out,
                    "cache_read": cr,
                    "cache_write": cw,
                    "total": tot,
                }
                db_events.append(ev)
                if ev["time"] >= since_sec:
                    cost = model_cost(res["model"], inp, out, cr, cw)
                    events.append({**ev, "cost": cost})
            con.close()
            new_cache[db_path] = {"key": cache_key, "events": db_events}
        except Exception as e:
            if warnings is not None:
                warnings.append(f"Antigravity conversation read error ({os.path.basename(db_path)}): {e}")

    if cache_data is not None:
        cache_data["antigravity"] = new_cache

    return events


def build_bars_24h(events, now):
    """Stacked bars for 24 h view covering rolling 24 h window with aligned ticks."""
    cutoff = now - timedelta(hours=24)
    t = cutoff.replace(minute=0, second=0, microsecond=0)
    t -= timedelta(hours=t.hour % 4)
    ticks = []
    while True:
        t += timedelta(hours=4)
        if t >= now:
            break
        if t > cutoff:
            ticks.append(t)
    edges = [cutoff] + ticks + [now]

    t_edges = [dt.timestamp() for dt in edges]
    bars = []
    n_slots = len(edges) - 1
    for i in range(n_slots):
        t_start = t_edges[i]
        is_last = (i == n_slots - 1)
        if is_last:
            slot_events = [e for e in events if e["time"] >= t_start]
        else:
            t_end = t_edges[i + 1]
            slot_events = [e for e in events if t_start <= e["time"] < t_end]

        label = edges[0].strftime("%H:%M") if i == 0 else edges[i].strftime("%H:00")
        if i == 0 and n_slots > 1 and label == edges[-2].strftime("%H:00"):
            label = edges[0].strftime("%H:%M:%S")  # yesterday's hh:00:ss would repeat today's hh:00 (cron at hh:00)
        provs = {}
        tot = 0
        for e in slot_events:
            p = e["provider"]
            provs[p] = provs.get(p, 0) + e["total"]
            tot += e["total"]
        bars.append({
            "label": label,
            "total": tot,
            "providers": provs,
            "claude": provs.get("Claude", 0),
            "antigravity": provs.get("Antigravity", 0),
            "opencode": provs.get("OpenCode", 0),
            "litellm": provs.get("LiteLLM", 0),
        })
    return bars


def build_bars_daily(events, num_days, start_date):
    """Daily stacked bars for 7 d or 30 d view."""
    bars = []
    for i in range(num_days):
        d = start_date + timedelta(days=i)
        d_start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()
        d_end = d_start + 86400
        slot_events = [e for e in events if d_start <= e["time"] < d_end]
        provs = {}
        tot = 0
        for e in slot_events:
            p = e["provider"]
            provs[p] = provs.get(p, 0) + e["total"]
            tot += e["total"]
        label = d.strftime("%a %d") if num_days == 7 else d.strftime("%d")
        bars.append({
            "label": label,
            "date": d.isoformat(),
            "total": tot,
            "providers": provs,
            "claude": provs.get("Claude", 0),
            "antigravity": provs.get("Antigravity", 0),
            "opencode": provs.get("OpenCode", 0),
            "litellm": provs.get("LiteLLM", 0),
        })
    return bars


def summarize_window(events, bars):
    tot = sum(e["total"] for e in events)
    inp = sum(e["input"] for e in events)
    out = sum(e["output"] for e in events)
    cr = sum(e["cache_read"] for e in events)
    cw = sum(e["cache_write"] for e in events)
    by_prov = {}
    cost = 0.0
    has_cost = False
    priced_tot = 0
    unpriced_tot = 0
    for e in events:
        p = e["provider"]
        by_prov[p] = by_prov.get(p, 0) + e["total"]
        if e.get("cost") is not None:
            cost += e["cost"]
            has_cost = True
            priced_tot += e["total"]
        else:
            unpriced_tot += e["total"]

    return {
        "tot": tot,
        "input": inp,
        "output": out,
        "cache": cr,
        "cache_write": cw,
        "cost": round(cost, 2) if has_cost else None,
        "priced": priced_tot,
        "unpriced": unpriced_tot,
        "byProvider": by_prov,
        "claude": by_prov.get("Claude", 0),
        "antigravity": by_prov.get("Antigravity", 0),
        "opencode": by_prov.get("OpenCode", 0),
        "litellm": by_prov.get("LiteLLM", 0),
        "bars": bars,
    }


def load_events(since_sec, warnings=None, now=None, cache_data=None):
    """Load Claude, OpenCode, and Antigravity events since since_sec, reusing tokens-cache.json."""
    own_cache = cache_data is None
    tokens_cache = load_tokens_cache() if own_cache else cache_data
    orig_cache_str = json.dumps(tokens_cache, sort_keys=True) if own_cache else None
    c_events, scanned_at = load_claude_events(since_sec, warnings=warnings, now=now, cache_data=tokens_cache)
    oc_events = load_opencode_events(since_sec, warnings=warnings)
    ag_events = load_antigravity_events(since_sec, warnings=warnings, cache_data=tokens_cache)
    if own_cache and json.dumps(tokens_cache, sort_keys=True) != orig_cache_str:
        save_tokens_cache(tokens_cache, dirty=True)
    return c_events + oc_events + ag_events, scanned_at


def token_history_and_agents(rows, sessions, now=None, warnings=None, thread_map=None, hcs=None, token_warnings=None,
                             out_events=None, only_sessions=None, proj=None):
    """Collect telemetry across providers, produce tokenHistory and agentTokens.
    proj: when given, T3's projections, to warn about sessions without token usage.
    only_sessions: when given, only events of these session ids count (an event with no session never does)."""
    now = now or datetime.now(timezone.utc)
    now_utc = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    today = now.date()

    tok_warn = token_warnings if token_warnings is not None else []

    # 1. Window cutoffs
    # Finding 2: Totals and per-agent counts: rolling now-24h; only the bar buckets are aligned.
    cutoff_rolling_24h = (now - WINDOW).timestamp()

    start_date_7d = today - timedelta(days=6)
    cutoff_7d = datetime(start_date_7d.year, start_date_7d.month, start_date_7d.day, tzinfo=timezone.utc).timestamp()

    start_date_30d = today - timedelta(days=29)
    cutoff_30d = datetime(start_date_30d.year, start_date_30d.month, start_date_30d.day, tzinfo=timezone.utc).timestamp()
    month_start_ts = datetime(now_utc.year, now_utc.month, 1, tzinfo=timezone.utc).timestamp()
    load_since = min(cutoff_30d, (now_utc - timedelta(days=30)).timestamp(), month_start_ts)

    # 2. Load telemetry events with persistence cache
    tokens_cache = load_tokens_cache()
    scope = None
    if only_sessions is not None:  # an added instance: its cache holds its own sessions, so a new set of sessions starts it over
        scope = hashlib.sha256("\n".join(sorted(only_sessions)).encode()).hexdigest()
        if tokens_cache.get("scope") != scope:
            tokens_cache = {"version": CACHE_VERSION, "antigravity": {}, "claude": {}}
    orig_cache_str = json.dumps(tokens_cache, sort_keys=True)

    loaded_events, scanned_at = load_events(load_since, tok_warn, now, cache_data=tokens_cache)
    if proj and (gap := session_gap(proj, loaded_events, scanned_at, now_utc)):
        tok_warn.append(gap)

    if only_sessions is not None:  # what is saved is cut down first: the machine's other sessions never reach this home
        claude = tokens_cache.get("claude") or {}
        if "events" in claude:
            claude = {**claude, "events": [e for e in claude["events"] if e.get("session_id") in only_sessions],
                      "warnings": [SCOPED_WARNING] if claude.get("warnings") else []}
        tokens_cache = {"version": CACHE_VERSION, "scope": scope, "antigravity": {}, "claude": claude}
    new_cache_str = json.dumps(tokens_cache, sort_keys=True)
    dirty = (orig_cache_str != new_cache_str)
    # Finding 8: write only when something changed. An added instance with no session set cannot cut the cache down: it saves nothing.
    save_tokens_cache(tokens_cache, dirty=dirty and (only_sessions is not None or not store.added_instance()))

    if only_sessions is not None:
        loaded_events = [e for e in loaded_events if e.get("session_id") in only_sessions]
    if out_events is not None:
        out_events.extend(loaded_events)

    all_events = [e for e in loaded_events if e["time"] >= cutoff_30d]
    claude_loaded = os.path.exists(cache_path()) and scanned_at is not None
    opencode_loaded = os.path.exists(opencode_db_path())
    antigravity_loaded = bool(os.environ.get("FACTORY_ANTIGRAVITY_DB")) or bool(glob.glob(os.path.join(antigravity_dir(), "*", "antigravity-acp", "conversations", "*.db")))
    sources_loaded = claude_loaded or opencode_loaded or antigravity_loaded or bool(all_events)

    if warnings is not None and token_warnings is None:
        warnings.extend(tok_warn)

    ev_rolling_24h = [e for e in all_events if e["time"] >= cutoff_rolling_24h]
    ev_7d = [e for e in all_events if e["time"] >= cutoff_7d]
    ev_30d = all_events

    # 3. Stacked bars and summaries
    bars_24h = build_bars_24h(ev_rolling_24h, now)
    bars_7d = build_bars_daily(ev_7d, 7, start_date_7d)
    bars_30d = build_bars_daily(ev_30d, 30, start_date_30d)

    summary_24h = summarize_window(ev_rolling_24h, bars_24h)
    summary_7d = summarize_window(ev_7d, bars_7d)
    summary_30d = summarize_window(ev_30d, bars_30d)

    # 4. Helper to aggregate tokens for a group of events
    def agg_events(match_events):
        if not match_events:
            return 0, 0, 0, 0, 0, None
        inp = sum(e["input"] for e in match_events)
        out = sum(e["output"] for e in match_events)
        cr = sum(e["cache_read"] for e in match_events)
        cw = sum(e["cache_write"] for e in match_events)
        tot = sum(e["total"] for e in match_events)
        cost = 0.0
        has_cost = False
        for e in match_events:
            if e.get("cost") is not None:
                cost += e["cost"]
                has_cost = True
        return inp, out, cr, cw, tot, (round(cost, 2) if has_cost else None)

    # Session attribution map
    session_to_thread = dict(thread_map or {})
    rows_by_hc = {r["hc"]: r for r in rows if "hc" in r}
    for hc, sids in (sessions or {}).items():
        r_info = rows_by_hc.get(hc)
        for sid in sids:
            if sid not in session_to_thread:
                parent_hc = r_info.get("parent") if (r_info and r_info.get("who") == "Subagent") else None
                session_to_thread[sid] = {
                    "thread": r_info.get("thread") if r_info else None,
                    "hc": hc,
                    "who": r_info.get("who", hc) if r_info else hc,
                    "provider": r_info.get("provider", "unknown") if r_info else "unknown",
                    "model": r_info.get("model", "") if r_info else "",
                    "via": r_info.get("via", "") if r_info else "",
                    "project": r_info.get("project") if r_info else None,
                    "account": r_info.get("account") if r_info else None,
                    "parent": parent_hc,
                    "parentThread": rows_by_hc.get(parent_hc, {}).get("thread") if parent_hc else None,
                }

    # Finding 3: Build table directly from events
    def build_table_from_events(period_events):
        sess_ev = {}
        for e in period_events:
            sid = e.get("session_id")
            if sid:
                sess_ev.setdefault(sid, []).append(e)

        threads_agg = {}
        for sid, ev_list in sess_ev.items():
            tinfo = session_to_thread.get(sid)
            if tinfo:
                key = tinfo["hc"]
                if key not in threads_agg:
                    threads_agg[key] = {
                        "hc": tinfo["hc"],
                        "who": tinfo["who"],
                        "provider": tinfo["provider"],
                        "model": tinfo["model"] or (ev_list[0]["model"] if ev_list else ""),
                        "project": tinfo["project"],
                        "parent": tinfo.get("parent"),
                        **{k: tinfo.get(k) for k in T3_KEYS},
                        "sids": set(),
                        "events": [],
                    }
                threads_agg[key]["sids"].add(sid)
                threads_agg[key]["events"].extend(ev_list)
            else:
                key = sid
                prov = ev_list[0]["provider"] if ev_list else "unknown"
                mod = ev_list[0]["model"] if ev_list else ""
                threads_agg[key] = {
                    "hc": sid[:8].upper(),
                    "who": f"Session {sid[:8]}",
                    "provider": prov,
                    "model": mod,
                    "project": None,
                    "parent": None,
                    "thread": None,
                    "parentThread": None,
                    "sids": {sid},
                    "events": ev_list,
                }

        table_rows = []
        for tagg in threads_agg.values():
            inp, out, cr, cw, tot, cost = agg_events(tagg["events"])
            table_rows.append({
                "hc": tagg["hc"],
                "who": tagg["who"],
                "provider": tagg["provider"],
                "model": tagg["model"],
                "project": tagg["project"],
                "parent": tagg.get("parent"),
                **{k: tagg.get(k) for k in T3_KEYS},
                "input": inp,
                "output": out,
                "cache": cr,
                "cache_write": cw,
                "tot": tot,
                "cost": cost,
                "unmetered": False,
                "why": "",
            })
        table_rows.sort(key=lambda r: (1 if r["unmetered"] or r["tot"] is None else 0, -(r["tot"] or 0)))
        return table_rows

    # Build all three tables from events the same way
    agents_24h_from_events = build_table_from_events(ev_rolling_24h)
    agents_7d = build_table_from_events(ev_7d)
    agents_30d = build_table_from_events(ev_30d)

    found_24h_hcs = {a["hc"]: a for a in agents_24h_from_events}
    for r in rows:
        hc = r.get("hc")
        if hc in found_24h_hcs:
            r["tokens"] = found_24h_hcs[hc]["tot"]
        else:
            r["tokens"] = None

    # Merge in 24 h agent rows only for "counted in parent" / "No data" entries
    merged_24h_agents = list(agents_24h_from_events)
    for r in rows:
        hc = r.get("hc")
        if hc not in found_24h_hcs:
            # Finding 7: "counted in parent" apply only when who == "Subagent"
            is_subagent = (r.get("who") == "Subagent") and bool(r.get("parent"))
            if is_subagent:
                p_hc = r.get("parent")
                merged_24h_agents.append({
                    "hc": hc,
                    "who": r.get("who", hc),
                    "provider": r.get("provider", "unknown"),
                    "model": r.get("model", ""),
                    "project": r.get("project"),
                    "parent": p_hc,
                    "thread": r.get("thread"),
                    "parentThread": rows_by_hc.get(p_hc, {}).get("thread") if p_hc else None,
                    "input": None, "output": None, "cache": None, "cache_write": None, "tot": None, "cost": None,
                    "unmetered": True,
                    "why": f"Tokens counted in parent session {r['parent']}.",
                })
            else:
                why = "Agent created outside T3 (via factory CLI); no telemetry stream." if (r.get("via") == "factory CLI") else f"No telemetry recorded for {r.get('provider', 'agent')} in 24h."
                merged_24h_agents.append({
                    "hc": hc,
                    "who": r.get("who", hc),
                    "provider": r.get("provider", "unknown"),
                    "model": r.get("model", ""),
                    "project": r.get("project"),
                    "parent": None,
                    "thread": r.get("thread"),
                    "parentThread": None,
                    "input": None, "output": None, "cache": None, "cache_write": None, "tot": None, "cost": None,
                    "unmetered": True,
                    "why": why,
                })

    merged_24h_agents.sort(key=lambda a: (1 if a["unmetered"] or a["tot"] is None else 0, -(a["tot"] or 0)))

    token_history = {
        "24h": {**summary_24h, "agents": merged_24h_agents},
        "7d": {**summary_7d, "agents": agents_7d},
        "30d": {**summary_30d, "agents": agents_30d},
        "sourcesLoaded": sources_loaded,
    }

    claude_all_24h = token_history["24h"]["claude"]
    meta = {
        "window": "24 h",
        "scannedAt": iso(scanned_at or now),
        "claudeAll": claude_all_24h,
        "note": "Recorded tokens: input + cache writes + output from Claude, Antigravity, and OpenCode telemetry. "
                "Cache reads excluded from total. Agents outside T3 or without recorded telemetry show 'No data'.",
    }
    return token_history, merged_24h_agents, meta


def format_token_volume(tokens):
    """Format token counts: 6200000 -> '6.2M', 850000 -> '850K', 1400000000 -> '1.4B', 450 -> '450'."""
    if not tokens or tokens <= 0:
        return "0"
    if tokens >= 1_000_000_000:
        val = tokens / 1_000_000_000.0
        return f"{val:.1f}B" if val < 10 else f"{round(val)}B"
    if tokens >= 1_000_000:
        val = tokens / 1_000_000.0
        return f"{val:.1f}M" if val < 10 else f"{round(val)}M"
    if tokens >= 1_000:
        val = tokens / 1_000.0
        return f"{val:.1f}K" if val < 10 else f"{round(val)}K"
    return str(tokens)


def compute_project_costs(projects, products=None, events=None, session_to_thread=None,
                          merged_prs_map=None, autopilot_cfg=None, now=None):
    """Token spend and cost accounting joined to projects:
    - Token volume
    - Cost in USD and EUR (at EUR_USD_RATE)
    - Completed plan units
    - Merged PR count
    - Completed autopilot goals
    - Cost per merged PR (USD / merged_prs)
    - Cost per plan unit (USD / completed_units)
    - Cost per goal (USD / completed_goals)
    """
    now = now or datetime.now(timezone.utc)
    if products is None:
        try:
            products = store.products()
        except Exception:
            products = {}

    # 1. Telemetry events and session attribution map
    if events is None:
        cutoff_30d = (now - timedelta(days=30)).timestamp()
        events, _ = load_events(cutoff_30d, now=now)

    if session_to_thread is None:
        session_to_thread = {}
        try:
            from . import t3
            with t3.connect() as con:
                session_to_thread, _ = t3.thread_attribution_map(con, products, projects)
        except Exception:
            links = store.thread_links()
            for tid, pid in links.items():
                session_to_thread[tid] = {"thread": tid, "project": pid}

    # 2. Known merged PRs
    known_merged = {}
    norm = lambda m: {k.lower(): v for k, v in m.items() if isinstance(k, str)} if isinstance(m, dict) else {}
    try:
        from . import sources
        norm = sources.norm_cache
        known_merged = norm(sources._merged_prs())
    except Exception:
        pass
    if merged_prs_map is None:
        merged_prs_map = known_merged
    else:
        merged_prs_map = {**known_merged, **norm(merged_prs_map)}

    # 3. Autopilot configuration
    if autopilot_cfg is None:
        try:
            autopilot_cfg = store.autopilot()
        except Exception:
            autopilot_cfg = {"projects": {}}

    # Group events by project
    project_events = {}
    for e in events:
        sid = e.get("session_id")
        tinfo = session_to_thread.get(sid) if sid else None
        pid = tinfo.get("project") if tinfo else None
        if pid:
            project_events.setdefault(pid, []).append(e)

    ap_projects = autopilot_cfg.get("projects", {})

    project_rows = []
    for p in projects:
        pid = p["id"]
        evs = project_events.get(pid, [])

        tot_tokens = sum(e.get("total", 0) for e in evs)
        has_cost = False
        cost_sum = 0.0
        for e in evs:
            if e.get("cost") is not None:
                cost_sum += e["cost"]
                has_cost = True
        cost_usd = round(cost_sum, 2) if has_cost else (0.0 if evs else None)
        cost_eur = round(cost_usd * EUR_USD_RATE, 2) if cost_usd is not None else None

        # Plan units
        if p.get("kind") == "build" and p.get("source") == "ds-kit":
            try:
                from . import ds_kit
                kit = ds_kit.ds_kit(now.date()) or {}
                completed_units = kit.get("undatedMerged", 0) + sum(ph[1] for ph in kit.get("phases", []))
                total_units = kit.get("undatedMerged", 0) + sum(ph[2] for ph in kit.get("phases", []))
            except Exception:
                completed_units = 0
                total_units = 0
        elif p.get("kind") == "build":
            phases = p.get("phases", [])
            completed_units = 0
            total_units = 0
            for ph in phases:
                if isinstance(ph, dict):
                    completed_units += ph.get("merged", 0)
                    total_units += ph.get("total", 0)
                elif isinstance(ph, (list, tuple)) and len(ph) >= 3:
                    completed_units += ph[1]
                    total_units += ph[2]
        else:
            completed_units = 0
            total_units = 0

        # Merged PRs
        phase_pr_keys = []
        for ph in p.get("phases", []):
            if isinstance(ph, dict):
                for item in ph.get("prs", []):
                    key = item[0] if isinstance(item, (list, tuple)) else item
                    phase_pr_keys.append(key)
        all_pr_keys = {str(k).lower() for k in (p.get("prs", []) + phase_pr_keys) if k}
        merged_prs = 0
        for k in all_pr_keys:
            val = merged_prs_map.get(k)
            if val in ("Merged", "MERGED"):
                merged_prs += 1
            elif isinstance(val, (list, tuple)) and len(val) > 2 and val[2] in ("Merged", "MERGED"):
                merged_prs += 1
            elif isinstance(val, dict) and (val.get("state") == "MERGED" or val.get("status") == "Merged"):
                merged_prs += 1
            elif k in known_merged:
                merged_prs += 1

        # Completed autopilot goals
        ap_entry = ap_projects.get(pid, {})
        history = ap_entry.get("history", [])
        done_goals = sum(1 for h in history if h.get("result") == "done")
        if done_goals == 0 and p.get("closedAt") and ap_entry.get("goal"):
            done_goals = 1

        # Costs per entity
        cost_pr = round(cost_usd / merged_prs, 2) if (cost_usd is not None and merged_prs > 0) else None
        cost_unit = round(cost_usd / completed_units, 2) if (cost_usd is not None and completed_units > 0) else None
        cost_goal = round(cost_usd / done_goals, 2) if (cost_usd is not None and done_goals > 0) else None

        units_str = f"{completed_units} / {total_units}" if total_units > 0 else (str(completed_units) if completed_units > 0 else "0")

        row = {
            "id": pid,
            "product": p.get("product"),
            "name": p.get("name") or pid,
            "units": units_str,
            "completedUnits": completed_units,
            "totalUnits": total_units,
            "prs": merged_prs,
            "mergedPrs": merged_prs,
            "tokens": tot_tokens,
            "tokensFormatted": format_token_volume(tot_tokens),
            "costUsd": cost_usd,
            "costEur": cost_eur,
            "costPr": cost_pr,
            "costUnit": cost_unit,
            "costGoal": cost_goal,
            "costPerMergedPr": cost_pr,
            "costPerUnit": cost_unit,
            "costPerGoal": cost_goal,
            "completedGoals": done_goals,
        }
        project_rows.append(row)

    # Sort project rows by total cost desc, then tokens desc
    project_rows.sort(key=lambda r: (r["costUsd"] or 0.0, r["tokens"]), reverse=True)

    # Summary totals
    tot_tokens_all = sum(r["tokens"] for r in project_rows)
    tot_cost_usd_all = sum(r["costUsd"] for r in project_rows if r["costUsd"] is not None)
    tot_cost_eur_all = round(tot_cost_usd_all * EUR_USD_RATE, 2)
    tot_merged_prs_all = sum(r["mergedPrs"] for r in project_rows)
    tot_completed_units_all = sum(r["completedUnits"] for r in project_rows)
    tot_completed_goals_all = sum(r["completedGoals"] for r in project_rows)

    avg_cost_pr = round(tot_cost_usd_all / tot_merged_prs_all, 2) if tot_merged_prs_all > 0 else None
    avg_cost_unit = round(tot_cost_usd_all / tot_completed_units_all, 2) if tot_completed_units_all > 0 else None
    avg_cost_goal = round(tot_cost_usd_all / tot_completed_goals_all, 2) if tot_completed_goals_all > 0 else None

    summary = {
        "totalTokens": tot_tokens_all,
        "totalTokensFormatted": format_token_volume(tot_tokens_all),
        "totalCostUsd": round(tot_cost_usd_all, 2),
        "totalCostEur": tot_cost_eur_all,
        "totalMergedPrs": tot_merged_prs_all,
        "totalCompletedUnits": tot_completed_units_all,
        "totalCompletedGoals": tot_completed_goals_all,
        "costPerMergedPr": avg_cost_pr,
        "costPerUnit": avg_cost_unit,
        "costPerGoal": avg_cost_goal,
        "eurUsdRate": EUR_USD_RATE,
    }

    return {
        "summary": summary,
        "projects": project_rows,
    }


PR_COST_WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}
TELEMETRY_WINDOW = timedelta(days=30)  # how far back session telemetry is loaded
PR_COST_LIMIT = 200  # rows in data.json; totals always cover every row
PR_FETCH_LIMIT = 1000  # GitHub search never returns more
PR_HISTORY_REL = "pr-history.json"
PR_HISTORY_TTL = timedelta(minutes=60)
_GENERIC_BRANCHES = frozenset({"main", "master", "develop", "head"})  # and every release/ branch
_ROLES = ("builder", "reviewer", "triage")
_ROLE_BUCKETS = {"reviewer": "reviewer", "triage-session": "triage"}  # every other session role builds
_TOKEN_FIELDS = (("in", "input"), ("out", "output"), ("cache", "cache_read"),
                 ("cache_write", "cache_write"), ("total", "total"))
_LINK_PRIORITY = {"t3": 0, "branch": 1, "closes": 2}
_STALE_CACHE = "usage cache older than this session"
_CLOSES_RE = re.compile(
    # "does not fix #9" closes nothing; a negation never reaches across a line, and "not only" is none
    r"((?:\b(?:not(?![ \t]+only\b)|never|cannot)|n['\u2019]t)[ \t*]+(?:\w+[ \t*]+){0,2})?"
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*([\w.-]+/[\w.-]+)?#([0-9]+)\b",
    re.IGNORECASE,
)

_PR_SEARCH_QUERY = (
    "query($q:String!,$c:String){"
    "search(query:$q,type:ISSUE,first:100,after:$c){"
    "nodes{... on PullRequest{number title url mergedAt headRefName body "
    "closingIssuesReferences(first:20){nodes{number repository{nameWithOwner}}}}}"
    "pageInfo{hasNextPage endCursor}}}"
)
_ISSUE_SEARCH_QUERY = (
    "query($q:String!,$c:String){"
    "search(query:$q,type:ISSUE,first:100,after:$c){"
    "nodes{... on Issue{number title url closedAt stateReason}}"
    "pageInfo{hasNextPage endCursor}}}"
)


def _pr_item(repo, node):
    closes = [((c.get("repository") or {}).get("nameWithOwner") or repo, c["number"])
              for c in (node.get("closingIssuesReferences") or {}).get("nodes") or [] if c and c.get("number")]
    return {"repo": repo, "number": node["number"], "title": node.get("title") or "",
            "url": node.get("url"), "mergedAt": node.get("mergedAt") or "",
            "branch": node.get("headRefName") or "", "body": node.get("body") or "", "closes": closes}


def _issue_item(repo, node):
    return {"repo": repo, "number": node["number"], "title": node.get("title") or "",
            "url": node.get("url"), "closedAt": node.get("closedAt") or "",
            "stateReason": node.get("stateReason") or ""}


_SEARCHES = {
    "prs": (_PR_SEARCH_QUERY, "is:pr is:merged merged", _pr_item),
    "issues": (_ISSUE_SEARCH_QUERY, "is:issue is:closed closed", _issue_item),
}


def _search_nodes(query_doc, q_str, limit):
    """(nodes, capped) of one GitHub search, newest update first."""
    from . import sources
    nodes, cursor = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={query_doc}", "-f", f"q={q_str}"]
        if cursor:
            args += ["-f", f"c={cursor}"]
        data = sources.gh_json(*args)
        if data.get("errors"):
            raise FactoryError("gh graphql: " + "; ".join(e.get("message", "") for e in data["errors"]))
        search = (data.get("data") or {}).get("search") or {}
        batch = search.get("nodes") or []
        nodes.extend(batch)
        page = search.get("pageInfo") or {}
        more = bool(page.get("hasNextPage") and page.get("endCursor") and batch)
        if not more or len(nodes) >= limit:
            return nodes[:limit], more or len(nodes) > limit
        cursor = page["endCursor"]


def _pr_history():
    try:
        return store.read(PR_HISTORY_REL, {})
    except FactoryError:  # only a cache: a bad file means reading GitHub again
        return {}


def fetch_pr_issue_history(repos, now=None, warnings=None, limit=PR_FETCH_LIMIT):
    """Merged PRs and closed issues of the last 30 days in each repo, read from GitHub at most
    once an hour (pr-history.json). A failed read serves the last good one, with a warning."""
    from . import sources, t3
    if not sources.github_allowed():
        return [], []
    now = now or datetime.now(timezone.utc)
    warnings = [] if warnings is None else warnings
    since = (now - TELEMETRY_WINDOW).date().isoformat()
    cache, fresh = _pr_history(), {}
    out = {kind: [] for kind in _SEARCHES}
    for repo in {r.lower(): r for r in repos if r}.values():
        for kind, (query, qualifier, item) in _SEARCHES.items():
            key = f"{repo.lower()} {kind}"
            hit = cache.get(key)
            if not hit or now - t3.ts(hit["fetchedAt"]) >= PR_HISTORY_TTL:
                try:
                    nodes, capped = _search_nodes(query, f"repo:{repo} {qualifier}:>={since} sort:updated-desc", limit)
                    hit = fresh[key] = {"fetchedAt": iso(now), "capped": capped,
                                        "items": [item(repo, n) for n in nodes if n and n.get("number")]}
                except Exception as e:
                    stale = f"; showing the read of {hit['fetchedAt']}" if hit else ""
                    warnings.append(f"PR/issue cost history: {kind} of {repo} not read: {e}{stale}")
            if not hit:
                continue
            if hit["capped"]:
                warnings.append(f"PR/issue cost history: {kind} of {repo} cut at {len(hit['items'])}, "
                                "the least recently updated are missing")
            out[kind] += hit["items"]
    if fresh:
        try:
            with store.lock("pr-history.lock"):  # a Remove takes it too, so it never sees a write after the token is gone
                if not sources.github_allowed():
                    return [], []
                store.write(PR_HISTORY_REL, {**_pr_history(), **fresh})
        except (OSError, FactoryError) as e:
            warnings.append(f"{PR_HISTORY_REL} not saved: {e}")
    return out["prs"], out["issues"]


def _closed_refs(pr):
    """The issues a merged PR closes: GitHub's list plus the body's "Closes #N", minus the
    ones the body only negates."""
    from . import t3
    said, negated = [], set()
    for neg, repo, num in _CLOSES_RE.findall(pr.get("body") or ""):
        ref = ((repo or pr["repo"]).lower(), int(num))
        if neg:
            negated.add(ref)
        else:
            said.append(ref)
    negated -= set(said)
    return [r for r in dict.fromkeys(t3.refs(pr.get("closes")) + said) if r not in negated]


def _item_key(item):
    return item["repo"].lower(), int(item["number"])


def _session_targets(session_to_thread, prs_by_key, issue_closed_by, repo_to_product):
    """{session id: {item key: basis}}: every item a session's cost is split over, merged or
    closed in the window or not. T3's own PR and issue links come first (an issue a PR closed
    counts as that PR); the branch is used only for a session with no T3 link."""
    from . import t3
    by_thread = {i["thread"]: i for i in session_to_thread.values() if i.get("thread")}
    by_branch = {}
    for key, pr in prs_by_key.items():
        by_branch.setdefault(pr.get("branch") or "", []).append(key)

    out = {}
    for sid, info in session_to_thread.items():
        branch = str(info.get("branch") or "").strip()
        direct = t3.refs(info.get("pullRequests")) + t3.refs(info.get("linkedIssues"))
        if not direct and not branch and info.get("parentThread") in by_thread:
            parent_prs = t3.refs(by_thread[info["parentThread"]].get("pullRequests"))
            if len(parent_prs) == 1:  # a child with nothing of its own works on its parent's only PR
                direct = parent_prs
        targets = {}
        for ref in direct:
            target = issue_closed_by.get(ref, ref)
            if target == ref:
                targets[target] = "t3"
            else:
                targets.setdefault(target, "closes")
        low = branch.lower()
        if not direct and low not in _GENERIC_BRANCHES and not low.startswith("release/"):
            named = [k for k in by_branch.get(branch, ()) if branch
                     and (not info.get("product") or repo_to_product.get(k[0]) in (None, info["product"]))]
            for ref in t3.refs(info.get("branchPullRequests")) + named:
                targets[ref] = "branch"
        if targets:
            out[sid] = targets
    return out


def _usage_cache_written():
    """When T3 last wrote the Claude usage cache; with no cache, no Claude session is covered."""
    try:
        mtime = cache_mtime(cache_path())
        saved = load_tokens_cache().get("claude") or {}
        if saved.get("mtime") == mtime and saved.get("scanned_at"):  # without changes that were left behind
            return datetime.fromisoformat(saved["scanned_at"])
        return datetime.fromtimestamp(mtime, timezone.utc)
    except OSError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _session_cost(sid, info, events, split, cutoff, thread_priced, cache_written):
    """One session's whole spend over the loaded telemetry, split over `split` items.
    `thread_priced`: the session's thread has telemetry under one of its session ids, so this id
    having none is not missing spend."""
    from . import org, t3
    models = {}
    for e in events:
        if e.get("cost"):
            m = normalize_model(e.get("model") or "") or "unknown"
            models[m] = models.get(m, 0.0) + e["cost"]
    main = max(models, key=models.get) if models else (events[-1].get("model") if events else None)
    created, seen = info.get("created"), info.get("sessionSeen")
    provider = info.get("provider") or (events[0].get("provider") if events else "unknown")
    # only Claude is read from a cache file: a session active after its last write is understated, even with events
    stale = provider == "Claude" and bool(seen) and t3.ts(seen) > cache_written
    silent = not events and not thread_priced
    # tokens without a price (unknown model, a $0 OpenCode route) are spend nobody counted
    no_price = any(not e.get("cost") and (e.get("total") or e.get("cache_read")) for e in events)
    predates = bool(created) and t3.ts(created) < cutoff
    why = [text for text, hit in ((_STALE_CACHE, stale), ("no telemetry", silent and not stale),
                                  ("no price for its model", no_price),
                                  ("older than the 30 days of telemetry", predates)) if hit]
    return {
        "id": sid,
        "hc": info.get("hc") or sid[:8].upper(),
        "thread": info.get("thread"),
        "parentThread": info.get("parentThread"),
        "who": info.get("who") or "Thread",
        "provider": provider,
        "role": _ROLE_BUCKETS.get(org.session_role(info), "builder"),
        "model": main or info.get("model") or "",
        "splitOver": split,
        "noTelemetry": not events,
        "unpriced": silent or no_price,
        "cacheStale": stale,
        "predatesTelemetry": predates,
        "reason": "; ".join(why) or None,
        "_usd": sum(models.values()) / split,
        "_models": {m: v / split for m, v in models.items()},
        "_tokens": {k: sum(e.get(f) or 0 for e in events) / split for k, f in _TOKEN_FIELDS},
    }


def _row(kind, item, links, costs, project, product, closed_by=None, rolled_up=False):
    """One PR or issue row from its linked sessions' shares ({session id: basis})."""
    repo, num = item["repo"], int(item["number"])
    closed_at = item.get("mergedAt" if kind == "pr" else "closedAt") or ""
    sessions, models = [], {}
    roles = dict.fromkeys(_ROLES, 0.0)
    tok = dict.fromkeys((k for k, _ in _TOKEN_FIELDS), 0.0)
    for sid, basis in sorted(links.items(), key=lambda kv: (_LINK_PRIORITY[kv[1]], kv[0])):
        c = costs[sid]
        roles[c["role"]] += c["_usd"]
        for m, v in c["_models"].items():
            models[m] = models.get(m, 0.0) + v
        for k, v in c["_tokens"].items():
            tok[k] += v
        sessions.append({**{k: v for k, v in c.items() if not k.startswith("_")}, "linkedBy": basis,
                         "tokens": {k: round(v) for k, v in c["_tokens"].items()},
                         "usd": round(c["_usd"], 4) if c["_usd"] else None})
    usd = sum(roles.values())
    unknown = not any(s["usd"] for s in sessions)
    why = dict.fromkeys(w for s in sessions if s["reason"] for w in s["reason"].split("; "))
    if kind == "pr":
        state = "Merged"
    else:
        state = "Closed (not planned)" if item.get("stateReason") == "NOT_PLANNED" else "Closed"
    return {
        "id": f"{kind}-{repo}-{num}",
        "repo": repo,
        "number": num,
        "kind": kind,
        "title": item.get("title") or "",
        "url": item.get("url") or f"https://github.com/{repo}/{'pull' if kind == 'pr' else 'issues'}/{num}",
        "branch": item.get("branch") or "",
        "state": state,
        "project": project,
        "product": product,
        "closedAt": closed_at,
        "mergedAt": closed_at if kind == "pr" else None,
        "closesIssues": [],
        "closedByPr": closed_by,
        "inclPr": closed_by if rolled_up else None,
        "rolledUp": rolled_up,
        "sessions": sessions,
        "roleUsd": {k: round(v, 2) for k, v in roles.items()},
        "modelUsd": {k: round(v, 2) for k, v in sorted(models.items(), key=lambda kv: -kv[1])},
        "totalUsd": None if unknown else round(usd, 2),
        "totalEur": None if unknown else round(usd * EUR_USD_RATE, 2),
        "tokens": {k: round(v) for k, v in tok.items()},
        "linkedBy": None if unknown else sessions[0]["linkedBy"],
        "unknown": unknown,
        "shared": any(s["splitOver"] > 1 for s in sessions),
        "unpricedSessions": sum(s["unpriced"] for s in sessions),
        "partial": not unknown and bool(why),
        "reason": "; ".join(why) or (("no price for its sessions" if sessions else "no linked session")
                                     if unknown else None),
        "_usd": usd,
        "_roles": roles,
        "_tokens": tok,
    }


def _totals(rows):
    """Totals of a set of rows. A rolled-up issue's cost is its PR's, so it is not added again;
    the average is over fully costed PRs only."""
    spent = [r for r in rows if not r["rolledUp"]]
    prs = [r for r in rows if r["kind"] == "pr"]
    issues = [r for r in rows if r["kind"] == "issue"]
    full = [r for r in prs if not r["unknown"] and not r["partial"]]
    usd = sum(r["_usd"] for r in spent)
    return {
        "totalUsd": round(usd, 2),
        "totalEur": round(usd * EUR_USD_RATE, 2),
        "prUsd": round(sum(r["_usd"] for r in prs), 2),
        **{f"{role}Usd": round(sum(r["_roles"][role] for r in spent), 2) for role in _ROLES},
        "tokens": {k: round(sum(r["_tokens"][k] for r in spent)) for k, _ in _TOKEN_FIELDS},
        "count": len(rows),
        "prCount": len(prs),
        "costedPrCount": len(full),
        "partialPrCount": sum(r["partial"] for r in prs),
        "unknownPrCount": sum(r["unknown"] for r in prs),
        "issueCount": len(issues),
        "rolledUpIssueCount": sum(r["rolledUp"] for r in issues),
        "unknownIssueCount": sum(r["unknown"] for r in issues if not r["rolledUp"]),
        "avgUsd": round(sum(r["_usd"] for r in full) / len(full), 2) if full else None,
    }


def compute_pr_costs(projects=None, products=None, window="30d", project=None, events=None,
                     session_to_thread=None, prs=None, issues=None, now=None, warnings=None, limit=None):
    """Cost per merged PR and closed issue in `window` (24h / 7d / 30d), linked to T3 sessions.

    The window picks items by merge or close date; an item's cost is its sessions' shares over the
    whole loaded telemetry, each session split equally over every item it links to. An issue
    closed by a PR rolls into that PR. `allUsd` is all spend dated in the window, `linkedUsd` the
    part of it that lands on a merged PR or closed issue of the window, and `unattributedUsd` the
    rest (both over every project, whatever `project` is). On the rows' own whole-telemetry basis,
    `linkedSessionsUsd` counts each session on the rows once, and `outsideListUsd` is the part of
    it split to links that are not rows (open PRs, other windows or projects), so
    `totalUsd + outsideListUsd == linkedSessionsUsd`. `limit` cuts the returned rows only.
    """
    from . import t3
    now = now or datetime.now(timezone.utc)
    w = str(window or "30d").replace(" ", "").lower()
    if w not in PR_COST_WINDOWS:
        raise FactoryError(f"bad window {window!r}: use 24h, 7d, or 30d")
    cutoff = now - PR_COST_WINDOWS[w]
    products = store.products() if products is None else products
    projects = store.projects() if projects is None else projects
    if events is None:
        events, _ = load_events((now - TELEMETRY_WINDOW).timestamp(), warnings=warnings, now=now)
    if session_to_thread is None:
        try:
            with closing(t3.connect()) as con:
                session_to_thread, _ = t3.thread_attribution_map(con, products, projects)
        except (sqlite3.Error, OSError, FactoryError) as e:
            session_to_thread = {}
            if warnings is not None:
                warnings.append(f"PR/issue cost: no session links, T3 unreadable: {e}")
    if prs is None or issues is None:
        repos = [r for prod in products.values() for r in (prod.get("repos") or [])]
        fetched_prs, fetched_issues = fetch_pr_issue_history(repos, now, warnings)
        prs = fetched_prs if prs is None else prs
        issues = fetched_issues if issues is None else issues

    repo_to_product = {r.lower(): pk for pk, prod in products.items() for r in (prod.get("repos") or [])}
    prs_by_key = {_item_key(pr): pr for pr in prs}
    closes, issue_closed_by = {}, {}
    for key, pr in sorted(prs_by_key.items(), key=lambda kv: kv[1].get("mergedAt") or "", reverse=True):
        closes[key] = _closed_refs(pr)
        for ref in closes[key]:
            if ref in prs_by_key:
                continue
            # the latest closing PR wins, but one in the issue's own repo beats another repo's
            if ref not in issue_closed_by or (ref[0] == key[0] != issue_closed_by[ref][0]):
                issue_closed_by[ref] = key

    def _in_window(item, field):
        return bool(item.get(field)) and t3.ts(item[field]) >= cutoff

    window_prs = {k: pr for k, pr in prs_by_key.items() if _in_window(pr, "mergedAt")}
    window_issues = {_item_key(i): i for i in issues if _in_window(i, "closedAt")}

    events_by_sid = {}
    for ev in events:
        events_by_sid.setdefault(ev.get("session_id"), []).append(ev)

    targets = _session_targets(session_to_thread, prs_by_key, issue_closed_by, repo_to_product)
    priced_threads = {i["thread"] for sid, i in session_to_thread.items()
                      if i.get("thread") and sid in events_by_sid}
    cache_written = _usage_cache_written()
    links, costs = {}, {}
    for sid, items in targets.items():
        info = session_to_thread[sid]
        if info.get("who") == "Subagent" and sid not in events_by_sid:
            continue  # a native subagent is billed inside its parent's session
        costs[sid] = _session_cost(sid, info, events_by_sid.get(sid, []), len(items), now - TELEMETRY_WINDOW,
                                   info.get("thread") in priced_threads, cache_written)
        for key, basis in items.items():
            links.setdefault(key, {})[sid] = basis

    ids = {p["id"] for p in projects}
    explicit = {}
    for p in projects:
        for k in p.get("prs", []):
            explicit[str(k).lower()] = p["id"]
        for ph in p.get("phases", []):
            for item in ph.get("prs", []) if isinstance(ph, dict) else []:
                explicit[str(item[0] if isinstance(item, (list, tuple)) else item).lower()] = p["id"]

    def _project(key, item, sids):
        repo, num = key
        if f"{repo}#{num}" in explicit:
            return explicit[f"{repo}#{num}"]
        for sid in sorted(sids, key=lambda s: (_LINK_PRIORITY[sids[s]], s)):
            if session_to_thread[sid].get("project") in ids:
                return session_to_thread[sid]["project"]
        prod = repo_to_product.get(repo)
        if not prod:
            return None
        matched = t3.project_of([item.get("title"), item.get("branch"), f"{item['repo']}/"], prod, projects)
        if matched:
            return matched
        pids = [p["id"] for p in projects if p.get("product") == prod]
        named = next((i for i in pids if i.lower() == repo.split("/")[-1]), None)
        return named or (pids[0] if len(pids) == 1 else None)

    def _label(key):
        return f"{prs_by_key[key]['repo']}#{key[1]}"

    by_key = {}
    for key, pr in window_prs.items():
        sids = links.get(key, {})
        by_key[key] = _row("pr", pr, sids, costs, _project(key, pr, sids), repo_to_product.get(key[0]))
        by_key[key]["closesIssues"] = [n for repo, n in closes[key] if repo == key[0]]
    for key, iss in window_issues.items():
        closer = issue_closed_by.get(key)
        pr_row = by_key.get(closer)
        sids = links.get(closer if pr_row else key, {})
        proj = pr_row["project"] if pr_row else _project(key, iss, sids)
        by_key[key] = _row("issue", iss, sids, costs, proj, repo_to_product.get(key[0]),
                           closed_by=_label(closer) if closer else None, rolled_up=pr_row is not None)

    # All spend dated in the window, per project, and the part of it that lands on a row.
    spend, linked = {}, 0.0
    for sid, evs in events_by_sid.items():
        usd = sum(e.get("cost") or 0.0 for e in evs if e["time"] >= cutoff.timestamp())
        pid = (session_to_thread.get(sid) or {}).get("project")
        pid = pid if pid in ids else None
        spend[pid] = spend.get(pid, 0.0) + usd
        if sid in costs:
            on_rows = sum(1 for k in targets[sid] if k in by_key and not by_key[k]["rolledUp"])
            linked += usd * on_rows / len(targets[sid])
    all_usd = sum(spend.values())

    all_rows = [r for r in by_key.values() if not project or r["project"] == project]
    all_rows.sort(key=lambda r: (r["closedAt"], r["repo"], r["number"]), reverse=True)

    buckets = [(p["id"], p.get("name") or p["id"], p.get("product")) for p in projects
               if not project or p["id"] == project]
    if not project and (spend.get(None) or any(r["project"] is None for r in all_rows)):
        buckets.append((None, "Unassigned", None))
    per_project = [{"id": pid or "unassigned", "name": name, "product": prod,
                    "projectSpendUsd": round(spend.get(pid, 0.0), 2),
                    **_totals([r for r in all_rows if r["project"] == pid])}
                   for pid, name, prod in buckets]
    per_project.sort(key=lambda x: (x["totalUsd"], x["prCount"]), reverse=True)

    rows = all_rows if limit is None else all_rows[:limit]
    shown = {r["id"] for r in rows if r["kind"] == "pr"}
    # a rolled-up issue never stays in the cut without the PR that carries its cost
    rows = [r for r in rows if not r["rolledUp"] or "pr-" + r["inclPr"].replace("#", "-") in shown]
    totals = _totals(all_rows)
    on_rows = {sid for k, r in by_key.items() if not r["rolledUp"] and (not project or r["project"] == project)
               for sid in links.get(k, {})}
    linked_sessions = round(sum(costs[s]["_usd"] * costs[s]["splitOver"] for s in on_rows), 2)
    summary = {
        "window": w,
        **totals,
        "linkedSessionsUsd": linked_sessions,
        "outsideListUsd": round(linked_sessions - totals["totalUsd"], 2),
        "allUsd": round(all_usd, 2),
        "linkedUsd": round(linked, 2),
        # from the rounded figures, so the three always add up to the cent
        "unattributedUsd": round(round(all_usd, 2) - round(linked, 2), 2),
        "eurUsdRate": EUR_USD_RATE,
        "truncated": len(rows) < len(all_rows),
    }
    for r in all_rows:
        for k in ("_usd", "_roles", "_tokens"):
            del r[k]

    return {"summary": summary, "projects": per_project, "rows": rows}
