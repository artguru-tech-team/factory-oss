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

from . import config, gtm_registry, secrets, store
from .store import FactoryError

GTM_REL = "gtm.json"
LOG_MAX = 200
SOURCE_KINDS = ("analytics", "seo")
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
            "circle": 1, "circles": [0, 0, 0], "side": None, "channels": {}, "fallbacks": {}, "sources": {}}


def _empty():
    return {"version": 1, "products": {}, "packs": {}, "integrations": {}, "log": []}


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
          and isinstance(data.get("products"), dict)
          and isinstance(data.setdefault("packs", {}), dict) and all(isinstance(v, dict) for v in data["packs"].values())
          and isinstance(data.setdefault("integrations", {}), dict) and all(isinstance(v, dict) for v in data["integrations"].values()))
    for p in data["products"].values() if ok else ():
        if isinstance(p, dict):  # a file written before phase 2 has no fallbacks or sources yet
            p.setdefault("fallbacks", {}), p.setdefault("sources", {})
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
            "verdictAt": c.get("verdictAt"), "rounds": list(c.get("rounds") or []), "locked": LOCKED.get(cid)}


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
        "fallbacks": dict(p.get("fallbacks") or {}),
        "sources": dict(p.get("sources") or {}),
    }


def overview(now=None):
    """GET /api/gtm: every product, packs, integrations, channels, stage thresholds and the last log lines."""
    st = state()
    return {"products": {k: view(p, now) for k, p in sorted(st["products"].items())},
            "packs": _packs_view(st),
            "integrations": _ints_view(st),
            "priority": list(gtm_registry.IPRIO),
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
    store.check_id(product, "product")
    now = _now_dt(now)
    with _txn() as st:
        p = st["products"].setdefault(product, _new_product())
        f(p)
        pmap = st["packs"].setdefault("gtm", {})
        if on:
            pmap[product] = True
        else:
            pmap.pop(product, None)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": f"GTM {'on' if on else 'off'}"}][-LOG_MAX:]
        out = view(p, now)
    store.emit("gtm.changed", product=product, text=f"GTM {'on' if on else 'off'}")
    return out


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


def count_approved(product, cid, n):
    """The Rule of 100 counts approved batch items (+1 on approve, -1 on undo); drafts never count.  Returns
    whether it counted: a product without GTM state or a channel that is off keeps no count."""
    if product not in state()["products"]:
        return False
    hit = []

    def f(p):
        c = p["channels"].get(cid)
        if c and c["on"]:
            c["done"] = max(0, c["done"] + n)
            hit.append(1)
    _edit(product, f"{cid} {n:+d} (batch)", f)
    return bool(hit)


def set_circle(product, n=None, side=None):
    if n not in (None, 1, 2, 3) or (side is not None and side not in SIDES):
        raise FactoryError(f"circle is 1, 2 or 3 and side is {', '.join(SIDES)}")

    def f(p):
        if n:
            p["circle"] = n
        if side:
            p["side"] = side
    return _edit(product, f"circle {n or ''} {side or ''}".strip(), f)


def verdict(product, cid, choice, now=None):
    """Owner-only day-100 verdict: scale or kill records the choice; change saves the round and restarts at 0."""
    store.check_id(product, "product")
    _channel_id(cid)
    norm = choice.strip().lower() if isinstance(choice, str) else ""
    if norm not in VERDICTS[1:]:
        raise FactoryError(f"unknown verdict {choice!r}: use {', '.join(VERDICTS[1:])}")
    now = _now_dt(now)
    with _txn() as st:
        p = _get(st, product)
        c = p["channels"].get(cid)
        if not c or not c.get("on"):
            raise FactoryError(f"channel {cid} is off")
        if not verdict_allowed(c, now):
            raise FactoryError(f"day-100 verdict for {cid} unlocks at day {TARGET}")
        if norm == "change":
            c.setdefault("rounds", []).append({
                "startedAt": c["startedAt"], "endedAt": store.iso(now),
                "done": c["done"], "before": c.get("before", 0), "target": c["target"],
                "verdict": "change", "verdictAt": store.iso(now),
            })
            c.update({"done": 0, "before": 0, "startedAt": store.iso(now), "verdict": None, "verdictAt": None})
        else:
            c.update({"verdict": norm, "verdictAt": store.iso(now)})
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": f"verdict {cid} {norm}"}][-LOG_MAX:]
        out = view(p, now)
    store.emit("gtm.changed", product=product, text=f"verdict {cid} {norm}")
    return out


def customer_log(product, count=None, delta=None, circle=None, now=None):
    """Record a new customer/metric count from the page (either absolute count or +delta, defaulting to +1)."""
    if count is not None and delta is not None:
        raise FactoryError("give count or delta, not both")
    if count is not None:
        _count(count, "customer count")
    else:
        delta = 1 if delta is None else _count(delta, "delta", low=1)
    if circle not in (None, 1, 2, 3):
        raise FactoryError("circle must be 1, 2 or 3")

    def f(p):
        new_count = count if count is not None else p["customers"]["count"] + delta
        _count(new_count, "customer count")
        use_circle = p["circle"] if circle is None else circle
        if use_circle:
            p["circles"][use_circle - 1] += max(0, new_count - p["customers"]["count"])
        p["customers"].update({"count": new_count, "source": "manual", "at": store.iso(_now_dt(now))})
    return _edit(product, "customer logged", f, now)


def turn_on_by_hand(product, positioning, customer, voice="", goal=TARGET, channels=None, now=None):
    """Turn GTM on by hand from the dialog: requires positioning and customer, sets goal and selected channels."""
    store.check_id(product, "product")
    pos = _text(positioning, "positioning")
    cust = _text(customer, "customer")
    if not isinstance(voice, str):
        raise FactoryError("voice must be text")
    voice_clean = " ".join(voice.split())[:TEXT_MAX]
    _count(goal, "goal count", low=1)
    chs = ["reddit", "pitch", "post"] if channels is None else channels
    if not isinstance(chs, list):
        raise FactoryError("channels must be a list")
    cleaned_chs = []
    for cid in chs:
        if not isinstance(cid, str):
            raise FactoryError("channel id must be text")
        _channel_id(cid)
        if cid in LOCKED:
            raise FactoryError(f"{CHANNELS[cid]} is locked: {LOCKED[cid]}")
        if cid not in cleaned_chs:
            cleaned_chs.append(cid)
    now = _now_dt(now)
    with _txn() as st:
        p = st["products"].setdefault(product, _new_product())
        p["on"] = True
        p["via"] = "hand"
        if not p["enabledAt"]:
            p["enabledAt"] = store.iso(now)
        st["packs"].setdefault("gtm", {})[product] = True
        p["context"].update({"positioning": pos, "customer": cust, "voice": voice_clean})
        p["goal"]["count"] = goal
        for cid in cleaned_chs:
            c = p["channels"].setdefault(cid, _channel())
            c["on"] = True
            if not c["startedAt"]:
                c["startedAt"] = store.iso(now)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": "GTM on by hand"}][-LOG_MAX:]
        out = view(p, now)
    store.emit("gtm.changed", product=product, text="GTM on by hand")
    return out


# ---------- packs, integrations and sources (phase 2) ----------

def _packs_view(st):
    return [{**pk, "enforced": pk["id"] == "gtm", "note": None if pk["id"] == "gtm" else "recorded, not enforced yet",
             "products": sorted(k for k, v in (st["packs"].get(pk["id"]) or {}).items() if v)}
            for pk in gtm_registry.PACKS]


def _int_view(idef, rec):
    return {**idef, "state": rec.get("state") or "not-connected", "keyName": rec.get("keyName"),
            "checkedAt": rec.get("checkedAt"), "error": rec.get("error"), "askItem": rec.get("askItem")}


def _ints_view(st):
    return [_int_view(idef, st["integrations"].get(idef["id"]) or {}) for idef in gtm_registry.INTS]


def packs_list():
    return _packs_view(state())


def pack_set(pack_id, product, on, now=None):
    """Record a pack switch for a product. Only `gtm` is enforced; others record and return enforced=False."""
    if pack_id not in gtm_registry.PACKS_BY_ID:
        raise FactoryError(f"unknown pack {pack_id!r}: use {', '.join(gtm_registry.PACKS_BY_ID)}")
    store.check_id(product, "product")
    if type(on) is not bool:
        raise FactoryError("on must be true or false")
    now, enforced = _now_dt(now), pack_id == "gtm"
    text = f"pack {pack_id} {'on' if on else 'off'}"
    with _txn() as st:
        pmap = st["packs"].setdefault(pack_id, {})
        if on:
            pmap[product] = True
        else:
            pmap.pop(product, None)
        if enforced:
            p = st["products"].setdefault(product, _new_product())
            p["on"] = on
            if on and not p["enabledAt"]:
                p["enabledAt"] = store.iso(now)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": text}][-LOG_MAX:]
    store.emit("gtm.changed", product=product, text=text)
    return {"pack": pack_id, "product": product, "on": on, "enforced": enforced,
            "note": None if enforced else "recorded, not enforced yet"}


def _int_def(iid):
    if iid not in gtm_registry.INTS_BY_ID:
        raise FactoryError(f"unknown integration {iid!r}: use {', '.join(gtm_registry.INTS_BY_ID)}")
    return gtm_registry.INTS_BY_ID[iid]


def _int_edit(iid, text, fn, now=None, product=""):
    idef, now = _int_def(iid), _now_dt(now)
    with _txn() as st:
        cur = st["integrations"].setdefault(iid, {"state": "not-connected", "keyName": None, "checkedAt": None,
                                                "error": None, "askItem": None})
        fn(cur)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": text}][-LOG_MAX:]
        out = _int_view(idef, cur)
    store.emit("gtm.changed", product=product, text=text)
    return out


def integration_list():
    return _ints_view(state())


def integration_connect(iid, key_name, now=None):
    """Store the secret NAME (never its value) and run check; connected is written only when check passes."""
    idef = _int_def(iid)
    if idef["mode"] != "connect":
        raise FactoryError(f"{idef['name']} {'is not available yet' if idef['mode'] == 'later' else 'uses owner consent: run request-consent instead'}")
    # Owner rule (a3390): Buffer and Postiz are either-or, never both.  ponytail: integrations are per instance,
    # so this is one scheduler per instance; make it per product if one instance must serve both.
    for other in {idef.get("alt"), *(i for i, d in gtm_registry.INTS_BY_ID.items() if d.get("alt") == iid)} - {None}:
        if (state()["integrations"].get(other) or {}).get("state", "not-connected") != "not-connected":
            raise FactoryError(f"{idef['name']} and {_int_def(other)['name']} are either-or: "
                               f"run `factory gtm integration disconnect {other}` first")
    secrets._check_name(key_name)
    secrets.get_secret(key_name)  # verified in secrets/ and discarded immediately
    now = _now_dt(now)
    _int_edit(iid, f"integration {iid} key {key_name}",
              lambda c: c.update({"state": "not-connected", "keyName": key_name, "checkedAt": None, "error": None, "askItem": None}), now)
    return integration_check(iid, now=now)


def integration_check(iid, now=None):
    """Run the integration's configured check; sets connected only on pass, unreachable (or awaiting-owner) on fail."""
    idef = _int_def(iid)
    if idef["mode"] == "later":
        raise FactoryError(f"{idef['name']} is not available yet")
    now = _now_dt(now)
    rec = dict(state()["integrations"].get(iid) or {})
    if idef["mode"] == "connect" and not rec.get("keyName"):
        raise FactoryError(f"{idef['name']} has no key configured: connect it first")
    err = None
    try:
        if idef["mode"] == "connect":
            secrets.get_secret(rec["keyName"])
        gtm_registry.run_cmd(f"gtm.check.{iid}")
        new_state = "connected"
    except FactoryError as e:
        err = str(e)
        new_state = "awaiting-owner" if idef["mode"] == "consent" and rec.get("state") == "awaiting-owner" else "unreachable"
    return _int_edit(iid, f"integration {iid} {new_state}",
                     lambda c: c.update({"state": new_state, "checkedAt": store.iso(now), "error": err}), now)


def integration_disconnect(iid, now=None):
    return _int_edit(iid, f"integration {iid} disconnected",
                     lambda c: c.update({"state": "not-connected", "keyName": None, "checkedAt": store.iso(_now_dt(now)),
                                         "error": None, "askItem": None}), now)


def _consent_project(product):
    projs = [p for p in store.projects() if not store.why_hidden(p) and not p.get("closedAt")]
    if product:
        return next((p["id"] for p in projs if p.get("product") == product), product)
    return next((p["id"] for p in projs), "gtm")


def integration_request_consent(iid, product=None, now=None):
    """File one inbox ask with the vendor link and set awaiting-owner; never sets connected."""
    idef = _int_def(iid)
    if idef["mode"] != "consent":
        raise FactoryError(f"{idef['name']} does not use owner consent")
    if product:
        store.check_id(product, "product")
    now, proj = _now_dt(now), _consent_project(product)
    with store.lock():
        st = state()
        cur = st["integrations"].get(iid) or {}
        if cur.get("state") == "awaiting-owner" and cur.get("askItem") in {i.get("id") for i in store.inbox().get("items", [])}:
            return _int_view(idef, cur)
        item = store.insert_ask_item(
            proj, "action", f"Connect {idef['name']} on vendor page"[:80], "Needs your click on a vendor page",
            f"Open {idef['url']} and grant access for {product or 'this instance'}.\nThen run: factory gtm integration check {iid}",
            [["done", "Done on vendor page"], ["later", "Not now"]], "done",
            f"{idef['name']} requires owner consent on the vendor page before it can connect.", "gtm", None, store.iso(now))
        st["integrations"][iid] = {"state": "awaiting-owner", "keyName": None, "checkedAt": None, "error": None, "askItem": item["id"]}
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product or "", "text": f"integration {iid} awaiting owner"}][-LOG_MAX:]
        store.write(GTM_REL, st)
        out = _int_view(idef, st["integrations"][iid])
    store.emit("gtm.changed", product=product or "", text=f"integration {iid} awaiting owner")
    return out


def integration_fallback(iid, product, on=True, now=None):
    _int_def(iid)
    store.check_id(product, "product")
    if type(on) is not bool:
        raise FactoryError("on must be true or false")
    def f(p):
        fb = p.setdefault("fallbacks", {})
        if on:
            fb[iid] = True
        else:
            fb.pop(iid, None)
    return _edit(product, f"fallback {iid} {'on' if on else 'off'}", f, now)


def source_set(kind, product, command):
    if kind not in SOURCE_KINDS:
        raise FactoryError(f"unknown source kind {kind!r}: use {', '.join(SOURCE_KINDS)}")
    store.check_id(product, "product")
    cmd = _text(command, "command")
    config.set_value(f"gtm.source.{kind}.{product}", cmd)
    return {"kind": kind, "product": product, "command": cmd}


def source_pull(kind, product, now=None):
    """Run the configured source command; timeout or bad JSON raises and keeps the last read."""
    if kind not in SOURCE_KINDS:
        raise FactoryError(f"unknown source kind {kind!r}: use {', '.join(SOURCE_KINDS)}")
    store.check_id(product, "product")
    now = _now_dt(now)
    entry = {**gtm_registry.pull_source(kind, product), "at": store.iso(now), "source": "command"}
    _edit(product, f"source {kind} pulled", lambda p: p.setdefault("sources", {}).__setitem__(kind, entry), now)
    return entry
