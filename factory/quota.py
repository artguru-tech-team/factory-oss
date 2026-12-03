"""Per-account quota left, read from the host app's cache files.

The host app measures every account's quota and writes one `<instanceId>.json` per
account into its cache directory (`usageLimits.windows`). This module reads those
files and says what is free, per account and per model family, so a dispatcher can
pick an account without guessing. The reading itself is read-only: nothing is written to
the host app's files, and nothing but the fields below ever leaves this module.

Two things sit on top of the readings, kept in `quota-marks.json` in the factory home: a run
that died with a limit message marks that one family out (`set_mark(..., source="run")`), and
a hand entry sets a family where no number is readable (`source="hand"`). A mark stands until
its `until` passes or the host app writes a newer reading; `route()` turns the result into the
ordered launch picks the Quota board and the dispatcher read.
"""
import glob
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

from . import store
from .store import FactoryError, iso

FAMILIES = ("gemini", "claude-gpt", "claude", "fable", "all")   # fixed order: the table, the free map and the summary
DEFAULT_FAMILY = "gemini"                    # the family of the default worker model
OUT_USED = 99.0                              # a family at this used percent or more is out
STALE_AFTER = timedelta(hours=6)
MAX_BACK = timedelta(days=35)                 # the longest plan window is a month: a later back-on time is a typo
LOW_UNDER = 15.0                             # under this percent left a route is kept for small tasks
MARKS_REL = "quota-marks.json"
ERRORS_KEPT = 50
NEVER = "never"                              # a mark's `until` for an account switched off for good
FREE_ID = "opencode-free"                    # free models have no meter: a fixed row that only a mark can close
FREE_NAME = "OpenCode free"


def cache_dir():
    return os.environ.get("FACTORY_T3_CACHE_DIR") or os.path.expanduser("~/.t3/caches")


def family_of(text, driver=None):
    """The quota family of a window label or a model slug.

    gemini and claude-gpt are the two separate families of an Antigravity account. On the Claude
    account a plain window ("Weekly") is claude and a model-scoped one ("Weekly · Fable") is fable,
    so one sub-limit never reads as the whole account out. Anything else is all."""
    t = text.lower() if isinstance(text, str) else ""
    if driver == "claudeAgent":  # the Claude account's own windows: never one of Antigravity's families
        if "fable" in t:
            return "fable"
        return None if "·" in t else "claude"  # an unknown model-scoped sub-window never decides the account
    if "gemini" in t:
        return "gemini"
    if "fable" in t:
        return "fable"
    if any(k in t for k in ("claude", "gpt", "opus", "sonnet", "haiku")):
        return "claude-gpt"
    return "claude" if driver == "claudeAgent" else "all"


def _ts(v):
    """An ISO 8601 timestamp as an aware datetime, or None."""
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        t = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _pct(v):
    """A used percent as a float, or None when the window carries no readable reading."""
    if isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _name_key(name):
    """Natural order, case-insensitive: acct-2 comes before acct-10."""
    return [(1, int(p), "") if p.isdigit() else (0, 0, p) for p in re.split(r"(\d+)", (name or "").lower()) if p]


def _families(windows, now, stale, driver=None):
    """{family: {left, window, resetsAt, out}} from one account's windows.

    A family's used percent is its highest window's; a window whose reset time has passed
    counts as free again. The label and reset time kept are the deciding window's."""
    got = {}
    for w in windows:
        label = w.get("label") if isinstance(w.get("label"), str) else w.get("id")
        label = label if isinstance(label, str) else None
        fam = family_of(label, driver)
        if fam is None:
            continue
        used = _pct(w.get("usedPercent"))
        if used is None:
            continue
        reset = _ts(w.get("resetsAt"))
        if reset is not None and reset <= now:
            used = 0.0
        cur = got.get(fam)
        if cur is None or used > cur["used"]:
            got[fam] = {"used": used, "window": label, "resetsAt": iso(reset) if reset else None}
    if "fable" in got and "claude" in got and got["claude"]["used"] > got["fable"]["used"]:
        got["fable"] = got["claude"]  # a sub-limit is never freer than the account's own window
    return {fam: {"left": round(max(0.0, min(100.0, 100.0 - v["used"])), 1),
                  "window": v["window"],
                  "resetsAt": v["resetsAt"],
                  "out": (v["used"] >= OUT_USED) and not stale,
                  "source": "t3"}
            for fam, v in got.items()}


def _offered(d, driver):
    """The families the provider offers a model of on this account (the cache file's `models`), or None when
    that cannot be told: no list, an empty one, or no slug that names a family."""
    models = d.get("models") if isinstance(d.get("models"), list) else []
    got = {family_of(m["slug"], driver) for m in models if isinstance(m, dict) and isinstance(m.get("slug"), str)}
    return got - {None, "all"} or None


def _account(d, path, now):
    """One account row, or None when the file carries no reading: disabled, no windows, unreadable."""
    ul = d.get("usageLimits") if isinstance(d.get("usageLimits"), dict) else {}
    raw = ul.get("windows")
    windows = [w for w in raw if isinstance(w, dict)] if isinstance(raw, list) else []
    checked = _ts(ul.get("checkedAt"))
    stale = checked is None or (now - checked) > STALE_AFTER
    driver = d.get("driver") if isinstance(d.get("driver"), str) else None
    families = _families(windows, now, stale, driver)
    if offered := _offered(d, driver):  # a window for a family with no model on offer cannot be launched
        families = {f: c for f, c in families.items() if f == "all" or f in offered}
    if not families:
        return None
    stem = os.path.basename(path)[:-len(".json")]
    aid = d.get("instanceId") if isinstance(d.get("instanceId"), str) and d["instanceId"] else stem
    name = d.get("displayName") if isinstance(d.get("displayName"), str) and d["displayName"].strip() else aid
    return {"id": aid, "name": name, "driver": driver,
            "checkedAt": iso(checked) if checked else None, "stale": stale, "families": families}


def _cache_rows(now):
    """Every enabled account that carries a reading, sorted by name (natural order), before any mark.

    Files that are disabled, unreadable, or carry no windows are skipped; a cache
    directory that does not exist is no accounts, not an error."""
    rows = []
    for path in sorted(glob.glob(os.path.join(cache_dir(), "*.json"))):
        if not os.path.isfile(path):  # a FIFO or a folder named *.json would block or fail open()
            continue
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("enabled") is False:
                continue
            row = _account(d, path, now)
        except Exception:  # one bad host file costs its own row, never the command or the dispatch
            continue
        if row:
            rows.append(row)
    return sorted(rows, key=lambda r: (_name_key(r["name"]), r["id"]))


def accounts(now=None):
    """The cache rows with the live marks laid over them (a run error, a hand entry)."""
    now = now or datetime.now(timezone.utc)
    return _apply_marks(_cache_rows(now), _read_marks()["marks"], now)


def _read_marks():
    """{marks: {"<account>|<family>": mark}, errors: [...]}; a missing or damaged file is no marks,
    because a dispatch must never fail on its own notes."""
    try:
        d = store.read(MARKS_REL, {})
    except FactoryError:
        d = {}
    marks = d.get("marks") if isinstance(d, dict) and isinstance(d.get("marks"), dict) else {}
    errors = d.get("errors") if isinstance(d, dict) and isinstance(d.get("errors"), list) else []
    return {"marks": {k: v for k, v in marks.items() if isinstance(v, dict)}, "errors": [e for e in errors if isinstance(e, dict)]}


def _apply_marks(rows, marks, now):
    """Put each live mark on its cell. A mark yields to a host reading taken after it, and to its own
    `until`: both mean the number it recorded is no longer the best one. The exception is a run mark that
    names its reset: the run saw the limit, so it stands until that time even over a newer reading."""
    if not marks:
        return rows
    for r in rows:
        checked = _ts(r.get("checkedAt"))
        for fam, cell in r["families"].items():
            m = marks.get(f"{r['id']}|{fam}")
            if not m:
                continue
            at, until = _ts(m.get("at")), _ts(m.get("until"))
            forever = m.get("until") == NEVER
            if at is None or (until is not None and until <= now):
                continue
            if checked is not None and checked > at and not (forever or (m.get("source") == "run" and until)):
                continue
            out = m.get("state") == "out"
            left = 0.0 if out else _pct(m.get("left"))
            if left is None:
                continue
            cell.update(left=round(max(0.0, min(100.0, left)), 1), out=out,
                        resetsAt=iso(until) if until else None, window=None,
                        source="run" if m.get("source") == "run" else "hand", at=iso(at))
    return rows


def set_mark(account, family, out=False, left=None, until=None, source="hand", error=None, who=None, did=None, now=None):
    """Mark one family of one account out (`out`) or at `left` percent, from a run error or by hand.

    `until` is when the family is back, as an ISO timestamp, or `never` (with `out`): switched off until a
    hand entry or a clear replaces it. With `error` the run error is also kept
    in the board's feed, with `did` saying what was done about it."""
    now = now or datetime.now(timezone.utc)
    known = {r["id"]: list(r["families"]) for r in _cache_rows(now)}
    known[FREE_ID] = ["all"]
    if account not in known:
        raise FactoryError(f"no account {account!r} with a quota reading; known: {', '.join(sorted(known))}")
    if family not in FAMILIES:
        raise FactoryError(f"unknown family {family!r}; use one of {', '.join(FAMILIES)}")
    if family not in (have := known[account]):
        raise FactoryError(f"account {account} has no {family} family; it has: {', '.join(have)}")
    if out == (left is not None):
        raise FactoryError("say either out or a percent left")
    if left is not None and ((left := _pct(left)) is None or not 0 <= left <= 100):
        raise FactoryError("percent left is a number from 0 to 100")
    if until == NEVER:
        if not out:
            raise FactoryError("until never goes with out: it switches the family off for good")
    elif until is not None:
        if (u := _ts(until)) is None:
            raise FactoryError(f"bad time {until!r}: use ISO 8601, e.g. 2026-01-31T12:00:00Z")
        if u <= now:
            raise FactoryError(f"back-on time {until} is in the past: a mark that has already ended changes nothing")
        if u > now + MAX_BACK:
            raise FactoryError(f"back-on time {until} is more than {MAX_BACK.days} days away; the longest plan window is a month")
        until = iso(u)
    mark = {"state": "out" if out else "left", "left": None if out else float(left), "until": until,
            "source": source, "at": iso(now)}
    with store.lock():
        d = _read_marks()
        key = f"{account}|{family}"
        if d["marks"].get(key, {}).get("until") == NEVER and (source == "run" or (out and until is None)):
            mark = d["marks"][key]  # switched off for good: a run error, or "out" saved again without a date, keeps it so
        d["marks"][key] = mark
        if error:
            d["errors"].append({"at": iso(now), "who": (who or "").strip()[:160], "account": account, "family": family,
                                "error": error.strip()[:200], "until": until, "did": (did or "").strip()[:300]})
        d["errors"] = d["errors"][-ERRORS_KEPT:]
        store.write(MARKS_REL, d)
    return mark


def clear_mark(account, family=None):
    """Drop the marks of an account (or of one family); returns how many were dropped."""
    with store.lock():
        d = _read_marks()
        gone = [k for k in d["marks"] if k.split("|")[0] == account and (family is None or k.endswith("|" + family))]
        for k in gone:
            del d["marks"][k]
        if gone:
            store.write(MARKS_REL, d)
    return len(gone)


def _most_left(rows, fam):
    # a stale reading is shown, never called out, and never offered as free either: nobody knows (a mark is fresh)
    return sorted((r for r in rows if fam in r["families"] and not r["families"][fam]["out"]
                   and not (r["stale"] and r["families"][fam]["source"] == "t3")),
                  key=lambda r: (-r["families"][fam]["left"], r["id"]))


def free_map(rows):
    """{family: [ids]} of the accounts with a fresh reading whose family is not out, most left first."""
    return {fam: [r["id"] for r in _most_left(rows, fam)] for fam in FAMILIES}


def _over_budget_reasons(rows=None, now=None, account_budgets=None):
    """{account_id: skip_reason} for worker accounts at or above 100% of their monthly USD budget."""
    if account_budgets is not None:
        out = {}
        for aid, v in account_budgets.items():
            if v is True:
                out[aid] = "monthly budget reached"
            elif isinstance(v, str) and v:
                out[aid] = v
            elif isinstance(v, dict) and v.get("over"):
                mtd, cap = v.get("mtdUsd"), v.get("monthlyUsd")
                if mtd is not None and cap is not None:
                    out[aid] = f"monthly budget reached (${mtd:.2f} / ${cap:.2f} USD)"
                else:
                    out[aid] = "monthly budget reached"
        return out
    try:
        from . import budget
        if not budget.configured_account_budgets():
            return {}
        worker_rows = [r for r in rows if isinstance(r, dict) and r.get("id") != FREE_ID] if rows is not None else None
        res = budget.check_accounts(now=now, accounts=worker_rows)
        out = {}
        for aid, info in (res.get("overAccounts") or {}).items():
            out[aid] = f"monthly budget reached (${info['mtdUsd']:.2f} / ${info['monthlyUsd']:.2f} USD)"
        return out
    except Exception:
        return {}


def free(family, now=None):
    """The ids of the accounts with this family free and under monthly budget, most left first."""
    rows = accounts(now)
    over = _over_budget_reasons(rows=rows, now=now)
    return [aid for aid in free_map(rows)[family] if aid not in over]


def report(rows):
    return {"accounts": rows, "free": free_map(rows)}


def table(rows):
    """One line per account, then a line counting the accounts free per family."""
    if not rows:
        return f"no account with a quota reading in {cache_dir()}"
    lines = []
    for r in rows:
        head = r["name"]
        if r["stale"]:
            head += f" (stale: {r['checkedAt']})" if r["checkedAt"] else " (stale)"
        parts = []
        for fam in FAMILIES:
            f = r["families"].get(fam)
            if not f:
                continue
            part = f"{fam} {f['left']:g}% left"
            if f["out"]:
                part += f" (out until {f['resetsAt']})" if f["resetsAt"] else " (out)"
            parts.append(part)
        lines.append(f"{head}  " + ", ".join(parts))
    counts = [f"{fam} on {len(ids)} account{'s' if len(ids) != 1 else ''}" for fam, ids in free_map(rows).items()]
    lines.append("free: " + ", ".join(counts))
    return "\n".join(lines)


# ---------- the board: routes in launch order ----------

# (driver, family) -> launch rank; lower first. Antigravity Gemini, then its Claude and GPT family, then the
# free models, then the paid OpenCode plan, then the Claude plan.
RANKS = {("antigravity", "gemini"): 1, ("antigravity", "claude-gpt"): 1.5, ("opencode-free", "all"): 2,
         ("opencode", "all"): 3, ("claudeAgent", "claude"): 4}
CLAUDE_MODELS = {("antigravity", "claude-gpt"), ("opencode", "all"), ("claudeAgent", "claude")}
FAMILY_LABEL = {"gemini": "Gemini", "claude-gpt": "Claude & GPT"}


def _driver(r):
    return "opencode-free" if r["id"] == FREE_ID else r["driver"]


def _status(r, cell):
    if cell["source"] == "t3" and r["stale"]:
        return "unknown"
    if cell["out"]:
        return "out"
    if cell["left"] is None:
        return "free"          # a free model: no meter, open until a run error says otherwise
    return "low" if cell["left"] < LOW_UNDER else "ok"


def route(rows, needs_claude=False, private=False, account_budgets=None, now=None):
    """The launch order for one task: {pick, later, skipped, open, total}.

    pick and later are routes {id, family, label, left, status}, best first; skipped are {label, why};
    open is how many routes this task can use, of total. A route is
    skipped when the task needs a Claude model it does not have, when the task has private code and the
    route is a free model, when it is out, when its reading is stale (unknown is never assumed open),
    when under LOW_UNDER percent is left, or when the account reached 100% of its monthly spend budget.
    Most left first within a rank."""
    over_reasons = _over_budget_reasons(rows=rows, now=now, account_budgets=account_budgets)
    cands = []
    for r in rows:
        for fam, cell in r["families"].items():
            rank = RANKS.get((_driver(r), fam))
            if rank is None:
                continue
            drv = _driver(r)
            label = r["name"] + (f" / {FAMILY_LABEL[fam]}" if drv == "antigravity" else "")
            cands.append((rank, -(cell["left"] or 0), label, r, fam, cell, drv, _status(r, cell)))
    ok, skipped = [], []
    for rank, _, label, r, fam, cell, drv, st in sorted(cands, key=lambda c: c[:3]):
        why = None
        if needs_claude and (drv, fam) not in CLAUDE_MODELS:
            why = "the task needs a Claude model"
        elif private and drv == "opencode-free":
            why = "free models may keep prompts and the task has private code"
        elif st == "out":
            why = "out" + (f" until {cell['resetsAt']}" if cell["resetsAt"] else "")
        elif st == "unknown":
            why = "quota unknown, not assumed open"
        elif st == "low":
            why = f"under {LOW_UNDER:g}% left, kept for small tasks"
        elif r["id"] in over_reasons:
            why = over_reasons[r["id"]]
        if why:
            skipped.append({"label": label, "why": why})
        else:
            ok.append({"id": r["id"], "family": fam, "label": label, "left": cell["left"], "status": st})
    return {"pick": ok[0] if ok else None, "later": ok[1:], "skipped": skipped, "open": len(ok), "total": len(cands)}


def launch_check(now=None):
    """(why no worker can run a build launch, a warning), each None when there is nothing to say. Asks the same
    route choice as `factory quota route`, so "enough left" is its LOW_UNDER floor. The free models do not count:
    their limit ends after a few small tasks. An old reading under the floor still holds until its reset time.
    Fails open: when no account's quota can be told it is a warning, never a block."""
    now = now or datetime.now(timezone.utc)
    try:
        b = board(now)
        if any(r["id"] != FREE_ID for r in [b["route"]["pick"], *b["route"]["later"]] if r):
            return None, None
        # only what the route choice could ever pick: other drivers say nothing about the workers
        cells = [c for r in b["accounts"] if r["id"] != FREE_ID for f, c in r["families"].items() if (r["driver"], f) in RANKS]
        resets = [_ts(c["resetsAt"]) for c in cells]
        resets = [t for t in resets if t and t > now]
        unknown = [c for c in cells if c["status"] == "unknown"
                   and not (c["left"] is not None and c["left"] < LOW_UNDER and (t := _ts(c["resetsAt"])) and t > now)]
        if len(unknown) == len(cells):  # nothing is known; one unknown account next to spent ones is never picked
            return None, f"worker quota unreadable ({cache_dir()}): not blocking"
    except Exception as e:
        return None, f"worker quota unreadable ({e or type(e).__name__}): not blocking"
    when = f"next reset {iso(min(resets))}" if resets else "no reset time known"
    return f"no worker route is open with at least {LOW_UNDER:g}% left (factory quota route); {when}", None


def free_route_usable(now=None, private=False):
    """True when quota.board would consider opencode-free open (ignores spend budgets so check_accounts never recurses)."""
    if private:
        return False
    now = now or datetime.now(timezone.utc)
    row = {"id": FREE_ID, "name": FREE_NAME, "driver": "opencode", "checkedAt": None, "stale": False,
           "families": {"all": {"left": None, "window": "no meter, rate limited per request", "resetsAt": None, "out": False, "source": "none"}}}
    _apply_marks([row], _read_marks()["marks"], now)
    return _status(row, row["families"]["all"]) in ("free", "ok")


def board(now=None, needs_claude=False, private=False, account_budgets=None):
    """Everything the Quota board shows: the accounts with the free-model row added, each cell with its
    status and source, the default route, and the run errors of the last 24 hours."""
    now = now or datetime.now(timezone.utc)
    m = _read_marks()
    rows = _cache_rows(now)
    rows.append({"id": FREE_ID, "name": FREE_NAME, "driver": "opencode", "checkedAt": None, "stale": False,
            "families": {"all": {"left": None, "window": "no meter, rate limited per request", "resetsAt": None, "out": False, "source": "none"}}})
    _apply_marks(rows, m["marks"], now)
    for r in rows:
        for cell in r["families"].values():
            cell["status"] = _status(r, cell)
    recent = [e for e in reversed(m["errors"]) if (t := _ts(e.get("at"))) and now - t <= timedelta(hours=24)]
    return {"builtAt": iso(now), "accounts": rows, "route": route(rows, needs_claude, private, account_budgets=account_budgets, now=now), "errors": recent}
