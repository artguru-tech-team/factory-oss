"""The Claude budget: agents run on the owner's Claude plan, so they pace themselves and never lock the owner out.

- meter       : reads the Claude Code transcripts of every project (~/.claude/projects/**/*.jsonl, only the bytes
                added since the last look) and adds up usage per hour, split into agent runs and the owner's own
                sessions. Amounts are $ at API list prices: not a bill (the plan is flat), a yardstick for how fast
                the 5-hour and weekly limits go. Pure Python, costs no agent time.
- limit hit   : when a run ends on "You've hit your 5-hour limit · resets 3:20am", no agent run starts until then.
                Afterwards they carry on by themselves: no Pause button needed, no "finish run #N" task for a run
                that never started working.
- owner first : while the owner is using Claude a lot (>= `owner_busy` $ in the last hour, all projects), scheduled
                runs wait their turn. A reply on the dashboard still wakes an agent; the owner's buttons still work.
- weekly share: agents get `agents_week` $ a week (the week resets with the plan, `week_reset`). Ahead of pace,
                scheduled side runs (posts, reels, Reddit, prospects, triage) and autopilot work runs wait; over the
                share, every scheduled run waits until the reset.

Config: state/budget.json (the owner's numbers) · state: state/budget-state.json · meter: state/usage.json and
state/usage-index.json. Contract: docs/api.md.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from pathlib import Path

from . import db
from .db import GtmError

CONFIG = db.STATE / "budget.json"
STATE = db.STATE / "budget-state.json"
USAGE = db.STATE / "usage.json"
INDEX = db.STATE / "usage-index.json"
ROOT = Path.home() / ".claude" / "projects"
DEFAULTS = {"enabled": True, "agents_week": 250.0, "owner_busy": 10.0, "week_reset": "mon 05:00"}
SIDE = ("posts", "reels", "reddit", "prospects", "triage")
KEEP_DAYS = 15         # hourly buckets kept
FIRST_LOOK_DAYS = 9    # on the very first scan, files older than this are skipped
SCAN_EVERY_MIN = 5
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# $ per million tokens: input, output, cache read. Cache writes: 1 h = 2x input, 5 min = 1.25x input.
PRICES = {"opus": (4.0, 20.0, 0.20), "sonnet": (2.0, 10.0, 0.10), "haiku": (0.10, 0.50, 0.01),
          "fable": (8.0, 40.0, 0.20), "mythos": (8.0, 40.0, 0.20)}
AGENT_MARK = b"You are a MonkeyGTM agent run"
JOB_RE = re.compile(rb"This run's job: \*\*(\w+)\*\*")
LIMIT_RE = re.compile(r"hit your ([\w-]+) limit\W+resets ([^()\n\\]+?)\s*\(([^)\n\\]+)\)", re.I)
EPOCH_RE = re.compile(r"usage limit reached\|(\d{9,11})\b", re.I)
WHEN_RE = re.compile(r"(?:([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)", re.I)

_lock = threading.Lock()
_scanning = threading.Event()
_last_scan = 0.0


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.replace(path)


def _fmt(iso: str | None) -> str:
    if not iso:
        return ""
    t = dt.datetime.fromisoformat(iso).astimezone()
    return t.strftime("%H:%M") if t.date() == _now().date() else t.strftime("%a %H:%M")


# ------------------------------------------------------------------ the owner's numbers

def config() -> dict:
    return {**DEFAULTS, **_read(CONFIG, {})}


def _anchor(value: str) -> tuple[int, dt.time]:
    try:
        day, hm = str(value).lower().split()
        h, m = hm.split(":")
        return DAYS.index(day[:3]), dt.time(int(h), int(m))
    except (ValueError, IndexError):
        raise GtmError(f"week_reset must look like 'mon 05:00', got {value!r}")


def set_config(**changes) -> dict:
    cur = _read(CONFIG, {})
    for k, v in changes.items():
        if v is None:
            continue
        if k in ("agents_week", "owner_busy"):
            v = float(v)
            if v < 0:
                raise GtmError(f"{k} can't be negative")
        elif k == "week_reset":
            _anchor(v)
            v = str(v).lower()
        elif k == "enabled":
            v = bool(v)
        else:
            raise GtmError(f"unknown budget setting: {k}")
        cur[k] = v
    _write(CONFIG, cur)
    return config()


def week_start(now: dt.datetime | None = None, cfg: dict | None = None) -> dt.datetime:
    now = now or _now()
    wd, t = _anchor((cfg or config())["week_reset"])
    start = dt.datetime.combine(now.date() - dt.timedelta(days=(now.weekday() - wd) % 7), t, now.tzinfo)
    return start - dt.timedelta(days=7) if start > now else start


# ------------------------------------------------------------------ the meter

def _family(model: str) -> str:
    m = (model or "").lower()
    return next((k for k in PRICES if k in m), "opus")


def cost(usage: dict, model: str) -> float:
    """$ at API list prices for one model call."""
    i, o, r = PRICES[_family(model)]
    cc = usage.get("cache_creation") or {}
    w1, w5 = cc.get("ephemeral_1h_input_tokens"), cc.get("ephemeral_5m_input_tokens")
    if w1 is None and w5 is None:
        w1, w5 = 0, usage.get("cache_creation_input_tokens") or 0
    return ((usage.get("input_tokens") or 0) * i + (w1 or 0) * i * 2 + (w5 or 0) * i * 1.25
            + (usage.get("cache_read_input_tokens") or 0) * r + (usage.get("output_tokens") or 0) * o) / 1e6


def _head_kind(path: Path) -> tuple[str, str]:
    """(kind, job) of a transcript from its first lines: an agent run (and its job) or the owner's session."""
    try:
        with open(path, "rb") as f:
            for line in f.read(262144).split(b"\n"):
                if b'"queue-operation"' in line and b'"enqueue"' in line or b'"type":"user"' in line:
                    if AGENT_MARK in line:
                        m = JOB_RE.search(line)
                        return "agent", m.group(1).decode() if m else ""
                    return "owner", ""
    except OSError:
        pass
    return "", ""


def _parent(path: Path) -> Path | None:
    """<project>/<session>/subagents/agent-x.jsonl -> <project>/<session>.jsonl"""
    if path.parent.name != "subagents":
        return None
    session = path.parent.parent
    return session.parent / (session.name + ".jsonl")


def scan() -> dict:
    """Add the transcript lines written since the last scan to the hourly buckets. Only new bytes are read."""
    global _last_scan
    with _lock:
        idx = _read(INDEX, {})
        usage = _read(USAGE, {})
        hours = usage.setdefault("hours", {})
        first = not idx
        oldest = time.time() - FIRST_LOOK_DAYS * 86400
        if not ROOT.is_dir():
            return {"files": 0, "added": 0.0}
        files = sorted(ROOT.glob("**/*.jsonl"), key=lambda p: (p.parent.name == "subagents", str(p)))
        added, touched = 0.0, 0
        for path in files:
            key = str(path)
            try:
                size, mtime = path.stat().st_size, path.stat().st_mtime
            except OSError:
                continue
            e = idx.get(key)
            if e is None:
                if mtime < oldest:  # older than the meter: never counted
                    idx[key] = {"pos": size, "kind": "", "job": ""}
                    continue
                e = idx[key] = {"pos": 0, "kind": "", "job": ""}
            if size < e["pos"]:
                e["pos"] = 0  # rewritten
            if size == e["pos"]:
                continue
            if not e["kind"]:
                parent = _parent(path)
                if parent is not None:
                    pe = idx.get(str(parent)) or {}
                    e["kind"], e["job"] = (pe.get("kind"), pe.get("job", "")) if pe.get("kind") else _head_kind(parent)
                else:
                    e["kind"], e["job"] = _head_kind(path)
            try:
                with open(path, "rb") as f:
                    f.seek(e["pos"])
                    chunk = f.read()
            except OSError:
                continue
            end = chunk.rfind(b"\n")
            if end < 0:
                continue
            seen = set(e.get("ids") or [])
            ids = list(e.get("ids") or [])
            for line in chunk[:end].split(b"\n"):
                if b'"usage"' not in line or b'"assistant"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get("message") or {}
                mid, u, ts = m.get("id"), m.get("usage"), d.get("timestamp")
                if not (mid and isinstance(u, dict) and ts) or mid in seen:
                    continue
                seen.add(mid)
                ids.append(mid)
                c = cost(u, m.get("model"))
                try:
                    hk = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%dT%H")
                except ValueError:
                    continue
                b = hours.setdefault(hk, {"a": 0.0, "o": 0.0})
                if e["kind"] == "agent":
                    b["a"] = round(b["a"] + c, 4)
                    if e["job"]:
                        j = b.setdefault("j", {})
                        j[e["job"]] = round(j.get(e["job"], 0.0) + c, 4)
                else:
                    b["o"] = round(b["o"] + c, 4)
                added += c
            e["ids"] = ids[-20:]  # a message's lines sit together: the last few ids are enough to skip repeats
            e["pos"] += end + 1
            touched += 1
        cutoff = (_now() - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H")
        usage["hours"] = {k: v for k, v in hours.items() if k >= cutoff}
        usage["scannedAt"] = _now().isoformat(timespec="seconds")
        if first:
            usage["since"] = (_now() - dt.timedelta(days=FIRST_LOOK_DAYS)).isoformat(timespec="seconds")
        live = {str(p) for p in files}
        idx = {k: v for k, v in idx.items() if k in live}
        _write(INDEX, idx)
        _write(USAGE, usage)
        _last_scan = time.time()
        return {"files": touched, "added": round(added, 2)}


def maybe_scan(now: dt.datetime | None = None) -> None:
    """Every few minutes, in the background (the first scan reads a few days of transcripts)."""
    if _scanning.is_set() or time.time() - _last_scan < SCAN_EVERY_MIN * 60:
        return
    _scanning.set()

    def go():
        try:
            scan()
        except Exception as e:  # the meter never stops the schedule
            try:
                db.log("all", f"Claude usage meter failed: {e}", actor="scheduler", action="run")
            except Exception:
                pass
        finally:
            _scanning.clear()
    threading.Thread(target=go, name="gtm-budget-scan", daemon=True).start()


def totals(now: dt.datetime | None = None, cfg: dict | None = None) -> dict:
    now = now or _now()
    cfg = cfg or config()
    u = _read(USAGE, {})
    hours = u.get("hours") or {}
    ws = week_start(now, cfg)
    wk, day = ws.strftime("%Y-%m-%dT%H"), now.strftime("%Y-%m-%dT00")
    cur, prev = now.strftime("%Y-%m-%dT%H"), (now - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H")
    out = {"agentsWeek": 0.0, "ownerWeek": 0.0, "agentsToday": 0.0, "ownerToday": 0.0, "byJob": {}}
    for k, b in hours.items():
        if k >= wk:
            out["agentsWeek"] += b.get("a", 0)
            out["ownerWeek"] += b.get("o", 0)
            for j, v in (b.get("j") or {}).items():
                out["byJob"][j] = out["byJob"].get(j, 0) + v
        if k >= day:
            out["agentsToday"] += b.get("a", 0)
            out["ownerToday"] += b.get("o", 0)
    left = (60 - now.minute) / 60  # the part of the previous hour that falls in the last 60 minutes
    out["ownerLastHour"] = (hours.get(cur) or {}).get("o", 0) + (hours.get(prev) or {}).get("o", 0) * left
    elapsed = (now - ws).total_seconds() / (7 * 86400)
    out["paceNow"] = float(cfg["agents_week"]) * min(1.0, elapsed + 1 / 7)  # a day's share up front
    out["weekStart"] = ws.isoformat(timespec="minutes")
    out["weekReset"] = (ws + dt.timedelta(days=7)).isoformat(timespec="minutes")
    out["scannedAt"] = u.get("scannedAt")
    out["ready"] = bool(u.get("scannedAt"))
    out["byJob"] = {j: round(v, 2) for j, v in sorted(out["byJob"].items(), key=lambda x: -x[1])}
    for k in ("agentsWeek", "ownerWeek", "agentsToday", "ownerToday", "ownerLastHour", "paceNow"):
        out[k] = round(out[k], 2)
    return out


# ------------------------------------------------------------------ limits and holds

def _tz(name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name.strip())
    except Exception:  # Windows without tzdata: the PC's own zone
        return None


def parse_limit(text: str, at: dt.datetime | None = None) -> tuple[str, dt.datetime] | None:
    """("5-hour" | "weekly", reset time) from "You've hit your 5-hour limit · resets 3:20am (Europe/Paris)"."""
    m = LIMIT_RE.search(text or "")
    if not m:
        old = EPOCH_RE.search(text or "")  # older Claude Code: "Claude AI usage limit reached|1765000000"
        return ("usage", dt.datetime.fromtimestamp(int(old.group(1))).astimezone()) if old else None
    kind = m.group(1).lower()
    at = (at or _now()).astimezone()
    w = WHEN_RE.search(m.group(2))
    if not w:
        return kind, at + dt.timedelta(hours=1 if "hour" in kind else 12)
    mon, day, h, mi, ap = w.groups()
    hour = int(h) % 12 + (12 if ap.lower() == "pm" else 0)
    tz = _tz(m.group(3)) or at.tzinfo
    base = at.astimezone(tz)
    if mon and mon.lower()[:3] in MONTHS:
        month = MONTHS.index(mon.lower()[:3]) + 1
        year = base.year + (1 if month < base.month - 6 else 0)
        t = dt.datetime(year, month, int(day), hour, int(mi or 0), tzinfo=tz)
    else:
        t = base.replace(hour=hour, minute=int(mi or 0), second=0, microsecond=0)
        if t <= base:
            t += dt.timedelta(days=1)
    return kind, t.astimezone()


def _state() -> dict:
    return _read(STATE, {})


def on_limit(text: str, at: dt.datetime | None = None) -> dict | None:
    """A run ended on a Claude limit: hold every agent run until it resets. Returns {kind, until} or None."""
    p = parse_limit(text, at)
    if not p:
        return None
    kind, until = p
    now = _now()
    if until <= now:
        return None  # it already reset (an old failure seen late)
    st = _state()
    cur = st.get("limit_until")
    if not cur or dt.datetime.fromisoformat(cur) < until:
        st.update(limit_until=until.isoformat(timespec="minutes"), limit_kind=kind,
                  limit_seen=now.isoformat(timespec="seconds"))
        st.pop("limit_cleared", None)
        _write(STATE, st)
        db.log("all", f"Claude's {kind} limit is reached: agents wait until {_fmt(st['limit_until'])}, then carry on "
                      "by themselves", actor="scheduler", action="paused")
        if kind == "weekly":  # the plan's week: keep the meter's week in step with it
            cfg = config()
            anchor = f"{DAYS[until.weekday()]} {until:%H:%M}"
            if cfg["week_reset"] != anchor:
                set_config(week_reset=anchor)
    return {"kind": kind, "until": st["limit_until"]}


def settle(now: dt.datetime | None = None) -> bool:
    """Lift a limit hold whose reset time has passed (and say so once). True when it just lifted."""
    st = _state()
    cur = st.get("limit_until")
    if not cur or dt.datetime.fromisoformat(cur) > (now or _now()):
        return False
    kind = st.pop("limit_kind", "")
    st.pop("limit_until", None)
    _write(STATE, st)
    db.log("all", f"Claude's {kind} limit reset: agents carry on", actor="scheduler", action="paused")
    return True


def clear(actor: str = "owner") -> dict:
    """The owner lifts a limit hold early (e.g. after upgrading the plan)."""
    st = _state()
    if st.pop("limit_until", None):
        st.pop("limit_kind", None)
        _write(STATE, st)
        db.log("all", "Claude limit hold lifted by you: agents may start again", actor=actor, action="paused")
    return status()


def hold(job: str, actor: str = "scheduler", now: dt.datetime | None = None) -> str | None:
    """Why this run must wait right now, or None. The owner's own starts (dashboard, CLI, a reply) only wait
    for a reached limit; scheduled starts also yield to the owner and keep to the agents' weekly share."""
    cfg = config()
    if not cfg.get("enabled", True):
        return None
    now = now or _now()
    cur = _state().get("limit_until")
    if cur and dt.datetime.fromisoformat(cur) > now:
        return f"Claude's {_state().get('limit_kind', '')} limit is reached; agents wait until {_fmt(cur)}"
    if actor != "scheduler":
        return None
    t = totals(now, cfg)
    if not t["ready"]:
        return None
    busy = float(cfg["owner_busy"])
    if busy > 0 and t["ownerLastHour"] >= busy:
        return f"you're using Claude a lot right now (${t['ownerLastHour']:.0f} in the last hour); scheduled runs wait their turn"
    share = float(cfg["agents_week"])
    if share > 0:
        if t["agentsWeek"] >= share:
            return (f"agents used this week's share (${t['agentsWeek']:.0f} of ${share:.0f}); scheduled runs wait for "
                    f"the reset {_fmt(t['weekReset'])}")
        if (job in SIDE or job == "work") and t["agentsWeek"] > t["paceNow"]:
            return f"agents are ahead of this week's pace (${t['agentsWeek']:.0f}, pace ${t['paceNow']:.0f}); posts, reels and extra work wait"
    return None


def post_scores_by_model(days: int = 30) -> list[dict]:
    """The owner's post scores by the model that made them: is a cheaper model as good?"""
    since = db.days_ago(days)
    with db.connect() as c:
        rows = c.execute("SELECT COALESCE(NULLIF(r.model,''), 'claude-opus-5-5') AS model, COUNT(*) AS n, "
                         "AVG(p.score) AS avg FROM posts p JOIN runs r ON r.id = p.run_id "
                         "WHERE p.score IS NOT NULL AND p.created_at >= ? GROUP BY 1 ORDER BY n DESC", (since,))
        return [{"model": r["model"], "n": r["n"], "avg": round(r["avg"], 1)} for r in rows]


def status(now: dt.datetime | None = None) -> dict:
    now = now or _now()
    cfg = config()
    st = _state()
    t = totals(now, cfg)
    cur = st.get("limit_until")
    limit = {"kind": st.get("limit_kind", ""), "until": cur} if cur and dt.datetime.fromisoformat(cur) > now else None
    try:
        scores = post_scores_by_model()
    except Exception:
        scores = []
    return {**t, "enabled": cfg["enabled"], "agentsShare": cfg["agents_week"], "ownerBusy": cfg["owner_busy"],
            "weekResetAt": cfg["week_reset"], "limit": limit, "hold": hold("posts", "scheduler", now),
            "scanning": _scanning.is_set(), "postScoresByModel": scores}
