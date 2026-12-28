"""GTM pack: the go-to-market state of each product, and the rules that keep its counting honest.

Plain Python, stdlib only.  Mirrors growth.py in style.  State in gtm.json via store.read/write under store.lock().

A product is counted one of three ways (see `mode`): from zero (a new launch), beyond a baseline (a live product
whose owner kept the measured numbers) or from today (no baseline).  The Rule of 100 counts only actions done after
a channel started; earlier ones are stored as `before` and shown apart, never added.  Nothing here contacts a person.
The day-100 verdict is not set here: an owner action on the page records it.
"""
import re
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config, store
from .store import FactoryError

GTM_REL = "gtm.json"
LOG_MAX = 200
CHANNELS = {"reddit": "Reddit replies", "pitch": "People to pitch", "post": "Social posts",
            "community": "Community servers", "cold": "Cold email"}
LOCKED = {"cold": "needs a cold-email tool, not available yet"}
STAGES = {"new": "New launch", "live": "Live with users", "est": "Established"}
SIDES = ("brand", "creator", "both")
BASELINE_MODES = ("zero", "keep", "edit", "none")
VERDICTS = (None, "scale", "change", "kill")  # a channel's day-100 verdict, recorded by the owner's page
CONTEXT_FIELDS = ("positioning", "customer", "voice")
STAGE_DEFAULTS = {"new_active": 100, "new_days": 90, "est_active": 10000, "est_months": 12}
TARGET = 100
MAX_COUNT = 10 ** 9
TEXT_MAX = 600
RECOMMEND = "The agent recommends keeping the measured baseline."
LOST = (  # what the owner gives up by choosing no baseline (prototype v3, baseline tab)
    "No before and after. You cannot say what the agent's work added.",
    "The Rule of 100 counts from today, so growth that would have happened anyway counts as a result. Day 100 looks better than it is.",
    "The day-100 verdict (Scale, Change, Kill) has no reference. The agent can only use absolute numbers.",
    "No seasonality check. A seasonal peak looks like the agent's work.",
    "A channel that was already growing looks like a win.",
)
UNITS = {  # the label under a channel's count, by counting mode
    "zero": "actions done", "baseline": "new actions beyond baseline", "today": "actions done since today"}


def lost():
    """The five things lost by choosing no baseline."""
    return list(LOST)


# ---------- helpers ----------

def _ts(s):
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)  # every date is read in UTC, as stored
    except (ValueError, TypeError, OverflowError):
        return None


def _now_dt(now=None):
    return now or datetime.now(timezone.utc)


def _count(v, what, low=0):
    """A whole number from low to MAX_COUNT: a bool, a float or text is refused."""
    if type(v) is not int or not low <= v <= MAX_COUNT:
        raise FactoryError(f"{what} must be a whole number from {low} to {MAX_COUNT}, got {v!r}")
    return v


def _text(v, what):
    t = " ".join(str(v or "").split())
    if not t:
        raise FactoryError(f"{what} is empty")
    return t[:TEXT_MAX]


def _channel_id(ch):
    if ch not in CHANNELS:
        raise FactoryError(f"unknown channel {ch!r}: use {', '.join(CHANNELS)}")
    return ch


# ---------- state ----------

def _new_product():
    return {"on": False, "via": "hand", "enabledAt": None,
            "context": dict.fromkeys(CONTEXT_FIELDS, ""),
            "stage": {"value": None, "detected": None, "conf": None, "evidence": [], "why": "", "by": None, "at": None},
            "baseline": {"mode": None, "source": "", "window": "", "asOf": None, "metrics": {}, "traffic": [],
                         "actions": {}, "at": None},
            "goal": {"unit": "customers", "count": TARGET, "baseMetric": None, "startValue": None},
            "customers": {"count": 0, "source": "manual", "at": None},
            "circle": 1, "circles": [0, 0, 0], "side": None, "channels": {}}


def _empty():
    return {"version": 1, "products": {}, "log": []}


def _like(v, tpl):
    """True when v is a dict with every key of tpl, each of the same exact type (a None in tpl takes any type)."""
    return isinstance(v, dict) and all(k in v and (t is None or type(v[k]) is type(t)) for k, t in tpl.items())


def _nat(n):
    return type(n) is int and 0 <= n <= MAX_COUNT


def _ok_channel(cid, c):
    return (cid in CHANNELS and _like(c, _channel()) and all(_nat(c[k]) for k in ("target", "done", "before"))
            and (c["startedAt"] is None or isinstance(c["startedAt"], str)) and c["verdict"] in VERDICTS)


def _ok_product(p):
    """True when a stored product has every field the views and commands read, with the right type and range."""
    t = _new_product()
    if not (_like(p, t) and all(_like(p[k], t[k]) for k in ("context", "stage", "baseline", "goal", "customers"))):
        return False
    st, b, g = p["stage"], p["baseline"], p["goal"]
    return (p["circle"] in (1, 2, 3) and len(p["circles"]) == 3 and all(map(_nat, p["circles"]))
            and (st["value"] is None or st["value"] in tuple(STAGES)) and all(isinstance(e, dict) for e in st["evidence"])
            and (b["mode"] is None or b["mode"] in BASELINE_MODES)
            and all(_like(m, {"label": "", "value": 0}) and _nat(m["value"]) for m in b["metrics"].values())
            and all(map(_nat, b["actions"].values()))
            and (g["baseMetric"] is None or isinstance(g["baseMetric"], str)) and (g["startValue"] is None or _nat(g["startValue"]))
            and _nat(g["count"]) and _nat(p["customers"]["count"])
            and all(_ok_channel(k, c) for k, c in p["channels"].items()))


def state():
    """gtm.json with every key present. Raises FactoryError, naming the file, when it is not a GTM state file."""
    data = store.read(GTM_REL, None)
    if data is None:
        return _empty()
    ok = (isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("log"), list)
          and isinstance(data.get("products"), dict))
    bad = next((k for k, p in data["products"].items() if not _ok_product(p)), None) if ok else None
    if not ok or bad is not None:
        raise FactoryError(f"{store.path(GTM_REL)} is not a GTM state file{f' (product {bad})' if bad else ''}: fix or restore it")
    return data


@contextmanager
def _txn():
    """Under the store lock: yield the state, save it when the block ends without raising."""
    with store.lock():
        st = state()
        yield st
        store.write(GTM_REL, st)


def _edit(product, text, fn, now=None):
    """Run fn(p) on a product's record under the lock, log `text`, return the product's view."""
    store.check_id(product, "product")
    now = _now_dt(now)
    with _txn() as st:
        p = st["products"].setdefault(product, _new_product())
        was = mode(p)
        fn(p)
        _pin_start(p, entered=was != "today" and mode(p) == "today")
        text = text() if callable(text) else text
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": text}][-LOG_MAX:]
        out = view(p, now)
    store.emit("gtm.changed", product=product, text=text)
    return out


def _get(st, product):
    store.check_id(product, "product")
    if product not in st["products"]:
        raise FactoryError(f"no GTM state for {product}: set its stage or run `factory gtm on {product}`")
    return st["products"][product]


# ---------- the counting rules ----------

def mode(p):
    """How a product is counted: `zero` (a new launch), `baseline` (the owner kept or edited the measured numbers) or
    `today` (no baseline chosen, or none measured yet)."""
    if p["stage"].get("value") == "new":
        return "zero"
    return "baseline" if p["baseline"].get("mode") in ("keep", "edit") else "today"


def _base_metric(p):
    """The baseline metric the goal is measured from: the one the owner named, else `active`, else the first measured."""
    mets = p["baseline"]["metrics"]
    key = p["goal"].get("baseMetric")
    return key if key in mets else ("active" if "active" in mets else next(iter(mets), None))


def _pin_start(p, entered=False):
    """Counting from today needs the count when today's counting began. On entering the mode the start is the count
    now (or unknown until the first count); while in it, the first known count fills an unknown start."""
    if mode(p) != "today":
        return
    known = p["customers"]["count"] if p["customers"].get("at") else None
    if entered or p["goal"].get("startValue") is None:
        p["goal"]["startValue"] = known


def base(p):
    """The number goal progress is measured from: the baseline metric, the count when counting from today began, or 0.
    Counting from today with no count known yet uses the current count, so nothing that already existed counts."""
    m = mode(p)
    if m == "baseline":
        return p["baseline"]["metrics"].get(_base_metric(p), {}).get("value", 0)
    if m == "today":
        start = p["goal"].get("startValue")
        return p["customers"]["count"] if start is None else start
    return 0


def progress(p):
    """What counts toward the goal: the metric now minus the base, never below 0."""
    return max(0, p["customers"]["count"] - base(p))


def day(ch, now=None):
    """The channel's day number (1 on the day it started), or None before it started."""
    s = _ts(ch.get("startedAt"))
    return None if s is None else max(1, (_now_dt(now).date() - s.date()).days + 1)


def verdict_allowed(ch, now=None):
    """A day-100 verdict (scale, change, kill) is allowed from day 100 on, never earlier."""
    d = day(ch, now)
    return d is not None and d >= TARGET


def _thresholds():
    got = config.get("gtm.stage")
    got = got if isinstance(got, dict) else {}
    return {k: v if type(v) in (int, float) and v > 0 else STAGE_DEFAULTS[k] for k, v in {**STAGE_DEFAULTS, **got}.items()
            if k in STAGE_DEFAULTS}


def stage_suggest(active_users, age_days, history_months=0):
    """A stage from the evidence: (value, conf, evidence, why).  The owner can always change it.
    New under `new_active` active users or `new_days` days; established from `est_active` users and `est_months` of history."""
    t = _thresholds()
    _count(active_users, "active users")
    _count(age_days, "age in days")
    _count(history_months, "history in months")
    if active_users < t["new_active"] or age_days < t["new_days"]:
        value, why = "new", f"under {t['new_active']:g} active users or {t['new_days']:g} days old"
    elif active_users >= t["est_active"] and history_months >= t["est_months"]:
        value, why = "est", f"{t['est_active']:g} active users and {t['est_months']:g} months of history"
    else:
        value, why = "live", f"from {t['new_active']:g} active users, not yet established"
    near = any(abs(n - c) <= 0.25 * c for n, c in ((active_users, t["new_active"]), (active_users, t["est_active"])))
    return {"value": value, "conf": "medium" if near else "high", "why": why,
            "evidence": [{"k": "Active users", "v": f"{active_users:,}"}, {"k": "Age", "v": f"{age_days / 365:.1f} years"},
                         {"k": "History", "v": f"{history_months} months"}]}


# ---------- views ----------

def _channel_view(p, cid, c, now):
    m = mode(p)
    before = p["baseline"]["actions"].get(cid, 0) + c.get("before", 0) if m == "baseline" else None
    return {"id": cid, "name": CHANNELS[cid], "on": c["on"], "target": c["target"], "done": c["done"],
            "unit": UNITS[m], "beforeToday": before, "beforeLabel": "before today, not counted" if before is not None else None,
            "day": day(c, now), "verdictAllowed": verdict_allowed(c, now), "verdict": c.get("verdict"),
            "locked": LOCKED.get(cid)}


def view(p, now=None):
    """One product as a page needs it: the counting mode, goal progress, per-channel counts, the baseline and its lost lines."""
    now, m, b = _now_dt(now), mode(p), p["baseline"]
    return {
        "on": p["on"], "via": p["via"], "enabledAt": p["enabledAt"], "context": p["context"], "stage": p["stage"],
        "stageName": STAGES.get(p["stage"].get("value")), "mode": m,
        "baseline": {**b, "lost": lost(), "recommend": RECOMMEND, "canMeasureAgain": bool(b["metrics"])},
        "goal": {**p["goal"], "current": p["customers"]["count"], "base": base(p), "progress": progress(p),
                 "title": "counted from today" if m == "today" else "counted from zero" if m == "zero" else "beyond the baseline"},
        "circle": p["circle"], "circles": [{"n": i + 1, "count": n, "locked": LOCKED["cold"] if i == 2 else None}
                                           for i, n in enumerate(p["circles"])],
        "side": p["side"],
        "channels": [_channel_view(p, cid, p["channels"].get(cid) or _channel(), now) for cid in CHANNELS],
    }


def overview(now=None):
    """GET /api/gtm: every product, the channel list, the stage thresholds and the last log lines."""
    st = state()
    return {"products": {k: view(p, now) for k, p in sorted(st["products"].items())},
            "channels": [{"id": c, "name": n, "locked": LOCKED.get(c)} for c, n in CHANNELS.items()],
            "stages": STAGES, "thresholds": _thresholds(), "lost": lost(), "log": st["log"][-20:]}


def status(product=None, now=None):
    if product is None:
        return overview(now)
    st = state()
    return view(_get(st, product), now)


# ---------- commands ----------

def _channel():
    return {"on": False, "target": TARGET, "before": 0, "done": 0, "startedAt": None,
            "rounds": [], "verdict": None, "verdictAt": None}


def turn(product, on, now=None):
    def f(p):
        p["on"] = on
        if on and not p["enabledAt"]:
            p["enabledAt"] = store.iso(_now_dt(now))
    return _edit(product, f"GTM {'on' if on else 'off'}", f, now)


def set_context(product, field, text):
    if field not in CONTEXT_FIELDS:
        raise FactoryError(f"unknown field {field!r}: use {', '.join(CONTEXT_FIELDS)}")
    text = _text(text, field)
    return _edit(product, f"context {field} set", lambda p: p["context"].__setitem__(field, text))


def set_stage(product, value, why="", evidence=None, by="owner", now=None):
    if value not in STAGES:
        raise FactoryError(f"unknown stage {value!r}: use {', '.join(STAGES)}")
    if evidence is not None and not (isinstance(evidence, list) and all(
            isinstance(e, dict) and isinstance(e.get("k"), str) and isinstance(e.get("v"), (str, int, float)) for e in evidence)):
        raise FactoryError("evidence must be a list of {k, v}")

    def f(p):
        s = p["stage"]
        s.update({"value": value, "why": " ".join(str(why or "").split())[:TEXT_MAX], "by": by, "at": store.iso(_now_dt(now))})
        # the evidence and confidence belong to the stage's value: a suggestion's stay in `suggested`
        s.update({"conf": None, "evidence": [{"k": e["k"][:60], "v": str(e["v"])[:120]} for e in evidence or []][:10]})
    return _edit(product, f"stage {value}", f, now)


def suggest_stage(product, active_users, age_days, history_months=0, now=None):
    """Store what the evidence suggests as `detected`; the stage itself changes only when none is set yet."""
    s = stage_suggest(active_users, age_days, history_months)

    def f(p):
        st = p["stage"]
        st.update({"detected": s["value"], "suggested": {k: s[k] for k in ("value", "conf", "evidence", "why")}})
        if st["value"] is None:  # the stage's own confidence and evidence are written only when the suggestion becomes the stage
            st.update({"value": s["value"], "why": s["why"], "by": "agent", "conf": s["conf"], "evidence": s["evidence"],
                       "at": store.iso(_now_dt(now))})
    return _edit(product, f"stage suggested: {s['value']}", f, now)


def _measured(raw):
    """A measured baseline file: {source, window, metrics: {key: {label, value}}, traffic: [{label, value}], actions: {channel: n}}."""
    if not isinstance(raw, dict) or not isinstance(raw.get("metrics"), dict) or not raw["metrics"]:
        raise FactoryError("the baseline needs a `metrics` object: {key: {label, value}}")
    metrics = {}
    for k, m in raw["metrics"].items():
        if not isinstance(m, dict) or not isinstance(m.get("label"), str) or not re.fullmatch(r"[a-z0-9_-]{1,40}", str(k)):
            raise FactoryError(f"metric {k!r} must be a lower-case key with {{label, value}}")
        metrics[k] = {"label": m["label"][:80], "value": _count(m.get("value"), f"metric {k}")}
    traffic = raw.get("traffic") or []
    if not isinstance(traffic, list) or not all(isinstance(t, dict) and isinstance(t.get("label"), str) for t in traffic):
        raise FactoryError("traffic must be a list of {label, value}")
    actions = raw.get("actions") or {}
    if not isinstance(actions, dict):
        raise FactoryError("actions must be {channel: count}")
    return {"source": _text(raw.get("source"), "baseline source"), "window": str(raw.get("window") or "")[:80],
            "metrics": metrics, "traffic": [{"label": t["label"][:80], "value": _count(t.get("value"), "traffic")} for t in traffic][:20],
            "actions": {_channel_id(c): _count(n, f"actions in {c}") for c, n in actions.items()}}


def baseline_set(product, raw=None, zero=False, now=None):
    """Store a measured baseline and keep it, or --zero for a new launch.  --zero keeps any measured numbers, so
    `baseline keep` can return to them."""
    m = {"mode": "zero"} if zero else {"mode": "keep", **_measured(raw)}

    def f(p):
        p["baseline"].update({**m, "asOf": store.iso(_now_dt(now)), "at": store.iso(_now_dt(now))})
    return _edit(product, "baseline zero" if zero else "baseline measured and kept", f, now)


def baseline_edit(product, values, now=None):
    """Fix measured numbers by key: the baseline is then the owner's (`edit`)."""
    if not isinstance(values, dict) or not values:
        raise FactoryError("give at least one KEY=N")

    def f(p):
        mets = p["baseline"]["metrics"]
        for k, v in values.items():
            if k not in mets:
                raise FactoryError(f"no measured metric {k!r}: use {', '.join(mets) or 'baseline set first'}")
            mets[k]["value"] = _count(v, f"metric {k}")
        p["baseline"].update({"mode": "edit", "at": store.iso(_now_dt(now))})
    return _edit(product, "baseline edited", f, now)


def baseline_keep(product, now=None):
    """Go back to the measured numbers after `none` (measure again).  With nothing measured, today's customer count
    becomes the baseline; its source and the returned note say so."""
    text = ["baseline kept"]

    def f(p):
        if not p["baseline"]["metrics"]:
            if not p["customers"].get("at"):
                raise FactoryError("nothing measured and no customer count yet: `factory gtm goal log "
                                   f"{product} --count N` first, then keep it as the baseline")
            p["baseline"].update({"source": "today's customer count (nothing was measured)", "window": "",
                                  "metrics": {"customers": {"label": "Customers", "value": p["customers"]["count"]}}})
            p["goal"]["baseMetric"] = "customers"
            text[0] = "baseline from today's customer count (nothing was measured)"
        p["baseline"].update({"mode": "keep", "at": store.iso(_now_dt(now))})
    out = _edit(product, lambda: text[0], f, now)
    return {**out, "note": text[0]}


def baseline_skip(product, now=None):
    """No baseline: count from today.  The measured numbers stay stored, so measuring again is one command."""
    def f(p):
        p["baseline"].update({"mode": "none", "at": store.iso(_now_dt(now))})  # _edit restarts the count on entry only
    return _edit(product, "baseline skipped: counted from today", f, now)


def goal_set(product, count, unit=None, base_metric=None):
    _count(count, "goal count", low=1)

    def f(p):
        if base_metric is not None and base_metric not in p["baseline"]["metrics"]:
            raise FactoryError(f"no measured metric {base_metric!r}: set a baseline first")
        p["goal"].update({"count": count, **({"unit": _text(unit, "unit")[:40]} if unit else {}),
                          **({"baseMetric": base_metric} if base_metric else {})})
    return _edit(product, f"goal {count}", f)


def goal_log(product, count, circle=None, now=None):
    """Record the metric now (an absolute number).  With a circle, the gain since the last number counts for that circle."""
    _count(count, "customer count")
    if circle not in (None, 1, 2, 3):
        raise FactoryError("circle must be 1, 2 or 3")

    def f(p):
        if circle:
            if p["customers"].get("at"):
                # ponytail: no high-water mark, so customers regained after a drop count again; store a peak if churn matters
                ref = max(p["customers"]["count"], base(p))
            else:  # the first count: what existed before counting started is never a circle's result
                ref = count if mode(p) == "today" and p["goal"].get("startValue") is None else base(p)
            p["circles"][circle - 1] += max(0, count - ref)
        p["customers"].update({"count": count, "source": "manual", "at": store.iso(_now_dt(now))})
    return _edit(product, f"customers {count}", f, now)


def set_channel(product, cid, on, now=None):
    _channel_id(cid)
    if on and cid in LOCKED:
        raise FactoryError(f"{CHANNELS[cid]} is locked: {LOCKED[cid]}")

    def f(p):
        c = p["channels"].setdefault(cid, _channel())
        c["on"] = on
        if on and not c["startedAt"]:
            c["startedAt"] = store.iso(_now_dt(now))
    return _edit(product, f"channel {cid} {'on' if on else 'off'}", f, now)


def set_target(product, cid, count):
    _channel_id(cid)
    _count(count, "target", low=1)
    return _edit(product, f"{cid} target {count}", lambda p: p["channels"].setdefault(cid, _channel()).__setitem__("target", count))


def log_action(product, cid, n=1, at=None, now=None):
    """One or more manual actions in a channel.  An action dated before the channel started goes to `before`, never to `done`."""
    _channel_id(cid)
    _count(n, "actions", low=1)
    when = _ts(at) if at else _now_dt(now)
    date_only = bool(at) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(at).strip()) is not None
    if when is None or when > _now_dt(now):
        raise FactoryError(f"--at must be a past date, got {at!r}")

    def f(p):
        c = p["channels"].get(cid)
        if not c or not c["on"]:
            raise FactoryError(f"channel {cid} is off: `factory gtm channels set {product} {cid} on` starts its count")
        s = _ts(c["startedAt"])
        counted = s is None or (when.date() >= s.date() if date_only else when >= s)
        c["done" if counted else "before"] += n
    return _edit(product, f"{cid} +{n}", f, now)


def set_circle(product, n=None, side=None):
    if n not in (None, 1, 2, 3) or (side is not None and side not in SIDES):
        raise FactoryError(f"circle is 1, 2 or 3 and side is {', '.join(SIDES)}")

    def f(p):
        if n:
            p["circle"] = n
        if side:
            p["side"] = side
    return _edit(product, f"circle {n or ''} {side or ''}".strip(), f)
