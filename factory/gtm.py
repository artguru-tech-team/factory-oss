"""GTM pack: the go-to-market state of each product, and the rules that keep its counting honest.

Plain Python, stdlib only.  Mirrors growth.py in style.  State in gtm.json via store.read/write under store.lock().

A product is counted one of three ways (see `mode`): from zero (a new launch), beyond a baseline (a live product
whose owner kept the measured numbers) or from today (no baseline).  The Rule of 100 counts only actions done after
a channel started; earlier ones are stored as `before` and shown apart, never added.  Nothing here contacts a person.
The day-100 verdict is not set here: an owner action on the page records it.
"""
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config, gtm_registry, packs, secrets, store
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
        out = view(p, now, product=product)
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


def view(p, now=None, product=None):
    """One product as a page needs it: the counting mode, goal progress, per-channel counts, the baseline and its lost lines."""
    now, m, b = _now_dt(now), mode(p), p["baseline"]
    on = packs.enabled("gtm", product) if product is not None else p["on"]
    return {
        "on": on, "via": p["via"], "enabledAt": p["enabledAt"], "context": p["context"], "stage": p["stage"],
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
    prod_ids = set(st["products"]) | {k for k in (set(store.products()) | set(packs.overrides("gtm"))) if packs.enabled("gtm", k)}
    return {"products": {k: view(st["products"].get(k) or _new_product(), now, product=k) for k in sorted(prod_ids)},
            "packs": _packs_view(st),
            "integrations": _ints_view(st),
            "priority": list(gtm_registry.IPRIO),
            "channels": [{"id": c, "name": n, "locked": LOCKED.get(c)} for c, n in CHANNELS.items()],
            "stages": STAGES, "thresholds": _thresholds(), "lost": lost(), "log": st["log"][-20:]}


def status(product=None, now=None):
    if product is None:
        return overview(now)
    st = state()
    p = st["products"].get(product)
    if p is None and packs.enabled("gtm", product):
        p = _new_product()
    elif p is None:
        p = _get(st, product)
    return view(p, now, product=product)


# ---------- commands ----------

def _channel():
    return {"on": False, "target": TARGET, "before": 0, "done": 0, "startedAt": None,
            "rounds": [], "verdict": None, "verdictAt": None}


def products():
    """The product keys GTM keeps state for: `factory pack on|off gtm` accepts these besides products.json."""
    return set(state()["products"])


def registered(product):
    """A product GTM may hold state for: in products.json or already in gtm.json, else FactoryError (a typo)."""
    store.check_id(product, "product")
    if product not in store.products() and product not in products():
        raise FactoryError(f"no product {product!r} (see: factory product list)")
    return product


def _known(product):
    """Record a registered product in gtm.json before switching it, so a typo never turns the pack on."""
    registered(product)
    with _txn() as st:
        st["products"].setdefault(product, _new_product())


def _check_on(product):
    """A product GTM may act on: a valid id with the gtm pack on, else FactoryError. Agent setup is exempt: it is how
    a product gets switched on, and undo of a batch item is exempt: withdrawing a post never sends anything."""
    store.check_id(product, "product")
    if not packs.enabled("gtm", product):
        raise FactoryError(f"the gtm pack is off for {product}: `factory pack on gtm --product {product}` first")
    return product


def turn(product, on, now=None):
    store.check_id(product, "product")
    now = _now_dt(now)
    _known(product)
    if on:
        packs.on("gtm", product)
    else:
        packs.off("gtm", product)
    with _txn() as st:
        p = st["products"].setdefault(product, _new_product())
        p["on"] = on
        if on and not p["enabledAt"]:
            p["enabledAt"] = store.iso(now)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": f"GTM {'on' if on else 'off'}"}][-LOG_MAX:]
        out = view(p, now, product=product)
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
    _check_on(product)
    _count(count, "customer count")
    if circle not in (None, 1, 2, 3):
        raise FactoryError("circle must be 1, 2 or 3")

    return _edit(product, f"customers {count}", lambda p: _set_count(p, count, circle, now), now)


def _set_count(p, count, circle, now):
    """Store the customer count; a circle gets only what was gained after counting began."""
    if circle:
        if p["customers"].get("at"):
            # ponytail: no high-water mark, so customers regained after a drop count again; store a peak if churn matters
            ref = max(p["customers"]["count"], base(p))
        else:  # the first count: what existed before counting started is never a circle's result
            ref = count if mode(p) == "today" and p["goal"].get("startValue") is None else base(p)
        p["circles"][circle - 1] += max(0, count - ref)
    p["customers"].update({"count": count, "source": "manual", "at": store.iso(_now_dt(now))})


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
    _check_on(product)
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
    _check_on(product)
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
        out = view(p, now, product=product)
    store.emit("gtm.changed", product=product, text=f"verdict {cid} {norm}")
    return out


def customer_log(product, count=None, delta=None, circle=None, now=None):
    """Record a new customer/metric count from the page (either absolute count or +delta, defaulting to +1)."""
    _check_on(product)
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
        _set_count(p, new_count, p["circle"] if circle is None else circle, now)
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
    _known(product)
    packs.on("gtm", product)
    with _txn() as st:
        p = st["products"].setdefault(product, _new_product())
        p["on"] = True
        p["via"] = "hand"
        if not p["enabledAt"]:
            p["enabledAt"] = store.iso(now)
        p["context"].update({"positioning": pos, "customer": cust, "voice": voice_clean})
        p["goal"]["count"] = goal
        for cid in cleaned_chs:
            c = p["channels"].setdefault(cid, _channel())
            c["on"] = True
            if not c["startedAt"]:
                c["startedAt"] = store.iso(now)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": "GTM on by hand"}][-LOG_MAX:]
        out = view(p, now, product=product)
    store.emit("gtm.changed", product=product, text="GTM on by hand")
    return out


# ---------- packs, integrations and sources (phase 2) ----------

def _packs_view(st=None):
    core_by_name = {p["name"]: p for p in packs.list()}
    prod_keys = set(store.products()) | (set(st["products"]) if st else set())
    out = []
    for pk in gtm_registry.PACKS:
        pid = pk["id"]
        core = core_by_name.get(pid)
        if core is None:
            out.append({
                **pk,
                "enforced": False,
                "later": True,
                "default": None,
                "note": "later",
                "products": [],
            })
        else:
            known = sorted(prod_keys | set(packs.overrides(pid)))
            out.append({
                **pk,
                "enforced": True,
                "later": False,
                "default": core["default"],
                "note": None,
                "products": [p for p in known if packs.enabled(pid, p)],
            })
    return out


def _int_view(idef, rec):
    return {**idef, "state": rec.get("state") or "not-connected", "keyName": rec.get("keyName"),
            "checkedAt": rec.get("checkedAt"), "error": rec.get("error"), "askItem": rec.get("askItem")}


def _ints_view(st):
    return [_int_view(idef, st["integrations"].get(idef["id"]) or {}) for idef in gtm_registry.INTS]


def packs_list():
    return _packs_view(state())


def pack_set(pack_id, product, on, now=None):
    """Enable or disable a core pack for a product via factory.packs. Non-core packs are 'later' and not switchable."""
    core_names = {p["name"] for p in packs.list()}
    if pack_id not in core_names:
        if pack_id in gtm_registry.PACKS_BY_ID:
            raise FactoryError(f"pack {pack_id!r} is not available yet (later)")
        raise FactoryError(f"unknown pack {pack_id!r}: use {', '.join(sorted(core_names))}")
    store.check_id(product, "product")
    if type(on) is not bool:
        raise FactoryError("on must be true or false")
    now = _now_dt(now)
    text = f"pack {pack_id} {'on' if on else 'off'}"
    if pack_id == "gtm":
        _known(product)
    if on:
        packs.on(pack_id, product)
    else:
        packs.off(pack_id, product)
    with _txn() as st:
        if pack_id == "gtm":
            p = st["products"].setdefault(product, _new_product())
            p["on"] = on
            if on and not p["enabledAt"]:
                p["enabledAt"] = store.iso(now)
        st["log"] = [*st["log"], {"at": store.iso(now), "product": product, "text": text}][-LOG_MAX:]
    store.emit("gtm.changed", product=product, text=text)
    return {"pack": pack_id, "product": product, "on": on, "enforced": True, "note": None}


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
    secrets.check_name(key_name)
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
    _check_on(product)
    if kind not in SOURCE_KINDS:
        raise FactoryError(f"unknown source kind {kind!r}: use {', '.join(SOURCE_KINDS)}")
    store.check_id(product, "product")
    cmd = _text(command, "command")
    config.set_value(f"gtm.source.{kind}.{product}", cmd)
    return {"kind": kind, "product": product, "command": cmd}


def source_pull(kind, product, now=None):
    """Run the configured source command; timeout or bad JSON raises and keeps the last read."""
    _check_on(product)
    if kind not in SOURCE_KINDS:
        raise FactoryError(f"unknown source kind {kind!r}: use {', '.join(SOURCE_KINDS)}")
    store.check_id(product, "product")
    now = _now_dt(now)
    entry = {**gtm_registry.pull_source(kind, product), "at": store.iso(now), "source": "command"}
    _edit(product, f"source {kind} pulled", lambda p: p.setdefault("sources", {}).__setitem__(kind, entry), now)
    return entry


# ---------- dashboard routes ----------

def _gtm_payload():
    from . import gtm_batch, gtm_setup
    return {**overview(), "batch": gtm_batch.overview(), "setup": gtm_setup.overview()}


def gtm_data():
    """GET /api/gtm: each product's GTM state (counting mode, goal progress, channel counts, baseline), batch and lost lines."""
    try:
        return 200, _gtm_payload()
    except FactoryError as e:
        return 500, {"error": str(e)}


def save_gtm(who, patch):
    """POST /api/gtm {action: pack|integration|batch.*|verdict|customer.log|on|setup.*, ...}: owner-only GTM mutations; worker and service callers refused."""
    from . import gtm_batch, gtm_setup
    _str, _num, _flag = store.req_str, store.req_num, store.req_flag
    if not getattr(who, "owner", False) or getattr(who, "worker", False) or getattr(who, "service", False):
        return 403, {"error": "only the owner can change GTM settings", "refused": "role"}
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    who_id = getattr(who, "id", "") or "owner"
    try:
        if action == "pack":
            res = pack_set(_str(patch, "pack"), _str(patch, "product"), _flag(patch, "on", None))
            return 200, {"ok": True, **res, "gtm": _gtm_payload()}
        if action == "integration":
            op = _str(patch, "op")
            iid = _str(patch, "id")
            if op == "connect":
                res = integration_connect(iid, _str(patch, "keyName"))
            elif op == "disconnect":
                res = integration_disconnect(iid)
            elif op == "check":
                res = integration_check(iid)
            elif op == "request-consent":
                res = integration_request_consent(iid, _str(patch, "product", optional=True))
            elif op == "fallback":
                res = integration_fallback(iid, _check_on(_str(patch, "product")), _flag(patch, "on", True))
            else:
                return 400, {"error": "op must be connect, disconnect, check, request-consent or fallback"}
            return 200, {"ok": True, "integration": res, "gtm": _gtm_payload()}
        if action == "verdict":
            res = verdict(_str(patch, "product"), _str(patch, "channel"), _str(patch, "choice"))
            return 200, {"ok": True, "product": res, "gtm": _gtm_payload()}
        if action == "customer.log":
            res = customer_log(
                _str(patch, "product"),
                count=_num(patch, "count", whole=True, optional=True),
                delta=_num(patch, "delta", whole=True, optional=True),
                circle=_num(patch, "circle", whole=True, optional=True),
            )
            return 200, {"ok": True, "product": res, "gtm": _gtm_payload()}
        if action == "on":
            goal = _num(patch, "goal", whole=True, optional=True)
            voice = patch.get("voice", "")
            channels = patch.get("channels")
            res = turn_on_by_hand(
                _str(patch, "product"), _str(patch, "positioning"), _str(patch, "customer"),
                voice=voice, goal=TARGET if goal is None else goal, channels=channels,
            )
            return 200, {"ok": True, "product": res, "gtm": _gtm_payload()}
        if action == "batch.approve":
            res = gtm_batch.approve(_str(patch, "product"), _str(patch, "id"), who_id)
            return 200, {"ok": True, "item": res, "gtm": _gtm_payload()}
        if action in ("batch.approve_all", "batch.approve-all"):
            res = gtm_batch.approve_all(_str(patch, "product"), who_id)
            return 200, {"ok": True, **res, "gtm": _gtm_payload()}
        if action == "batch.skip":
            res = gtm_batch.skip(_str(patch, "product"), _str(patch, "id"))
            return 200, {"ok": True, "item": res, "gtm": _gtm_payload()}
        if action == "batch.undo":
            res = gtm_batch.undo(_str(patch, "product"), _str(patch, "id"))
            return 200, {"ok": True, "item": res, "gtm": _gtm_payload()}
        if action == "batch.edit":
            res = gtm_batch.edit(_str(patch, "product"), _str(patch, "id"), _str(patch, "draft"))
            return 200, {"ok": True, "item": res, "gtm": _gtm_payload()}
        if action == "batch.recheck":
            res = gtm_batch.recheck(_str(patch, "product"), _str(patch, "id"))
            return 200, {"ok": True, "item": res, "gtm": _gtm_payload()}
        if action == "setup.run":
            res = gtm_setup.run_setup(_str(patch, "product"))
            return 200, {"ok": True, "setup": res, "gtm": _gtm_payload()}
        if action == "setup.decide":
            row_id = _str(patch, "rowId", optional=True) or _str(patch, "id")
            res = gtm_setup.decide(_str(patch, "product"), row_id, _str(patch, "status"),
                                   token=_str(patch, "token", optional=True), values=patch.get("values"))
            return 200, {"ok": True, "setup": res, "gtm": _gtm_payload()}
        if action in ("setup.accept_all", "setup.accept-all"):
            res = gtm_setup.accept_all(_str(patch, "product"), grp=_str(patch, "grp", optional=True))
            return 200, {"ok": True, "setup": res, "gtm": _gtm_payload()}
        if action == "setup.apply":
            res = gtm_setup.apply(_str(patch, "product"), who_id)
            return 200, {"ok": True, **res, "gtm": _gtm_payload()}
        if action == "setup.cancel":
            res = gtm_setup.cancel(_str(patch, "product"))
            return 200, {"ok": True, "setup": res, "gtm": _gtm_payload()}
        if action == "setup.plan":
            res = gtm_setup.set_plan(_str(patch, "product"), _flag(patch, "ok", True))
            return 200, {"ok": True, "setup": res, "gtm": _gtm_payload()}
    except FactoryError as e:
        return 400, {"error": str(e)}
    return 400, {"error": "action must be pack, integration, verdict, customer.log, on, batch.* or setup.*"}


ROUTES = {
    "GET": {"/api/gtm": lambda _h: gtm_data()},
    "POST": {"/api/gtm": lambda h, b: save_gtm(h.who, b)},
}


# ---------- CLI ----------

def _counted(v):
    t = v["goal"]["title"]
    return t if t.startswith("counted") else f"counted {t}"


def _gtm_line(name, v):
    on = [c for c in v["channels"] if c["on"]]
    return (f"{name}\t{'on' if v['on'] else 'off'}\t{v['stageName'] or 'no stage'}\t{_counted(v)}\t"
            f"{v['goal']['progress']} of {v['goal']['count']} {v['goal']['unit']}"
            + "".join(f"\n  {c['name']}: {c['done']} of {c['target']} {c['unit']}" + (f", {c['beforeToday']} {c['beforeLabel']}" if c["beforeLabel"] else "")
                      for c in on))


def _cli_status(a):
    r = status(a.product)
    if a.product:
        return r, _gtm_line(a.product, r)
    return r, "\n".join(_gtm_line(k, v) for k, v in r["products"].items()) or "no products"


def _cli_on(a):
    return turn(a.product, a.cmdname.endswith(" on")), f"ok: GTM {a.cmdname.rsplit(' ', 1)[1]} for {a.product}"


def _cli_context(a):
    return set_context(a.product, a.field, a.text), f"ok: {a.field} set for {a.product}"


def _read_json(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            return json.load(f)
    except OSError as e:
        raise FactoryError(f"cannot read {path}: {e.strerror}")
    except ValueError as e:
        raise FactoryError(f"{path} is not valid JSON: {e}")


def _cli_stage_set(a):
    ev = _read_json(a.evidence_file) if a.evidence_file else None
    return set_stage(a.product, a.value, why=a.why or "", evidence=ev), f"ok: {a.product} is {STAGES[a.value]}"


def _cli_stage_suggest(a):
    v = suggest_stage(a.product, a.active, a.age_days, a.months)
    return v, f"ok: suggested {v['stage']['detected']} ({v['stage']['conf']} confidence); stage is {v['stage']['value']}"


def _cli_baseline(a):
    if a.cmdname.endswith(" set"):
        v = baseline_set(a.product, None if a.zero else _read_json(a.file), zero=a.zero)
    elif a.cmdname.endswith(" edit"):
        pairs = dict(x.partition("=")[::2] for x in a.value)
        v = baseline_edit(a.product, {k: int(n) if n.lstrip("-").isdigit() else n for k, n in pairs.items()})
    else:
        v = (baseline_keep if a.cmdname.endswith(" keep") else baseline_skip)(a.product)
    return v, f"ok: {a.product} is {_counted(v)}" + (f" ({v['note']})" if v.get("note") and v["note"] != "baseline kept" else "")


def _cli_goal(a):
    if a.cmdname.endswith(" set"):
        return goal_set(a.product, a.count, a.unit, a.base_metric), f"ok: goal is {a.count} for {a.product}"
    return goal_log(a.product, a.count, a.circle), f"ok: {a.product} is at {a.count}"


def _cli_channels(a):
    return set_channel(a.product, a.channel, a.state == "on"), f"ok: {a.channel} {a.state} for {a.product}"


def _cli_rule100(a):
    if a.cmdname.endswith(" set"):
        return set_target(a.product, a.channel, a.count), f"ok: {a.channel} target is {a.count}"
    return log_action(a.product, a.channel, a.n, a.at), f"ok: {a.n} action(s) logged in {a.channel}"


def _cli_circle(a):
    v = set_circle(a.product, n=a.n if a.cmdname.endswith(" focus") else None,
                   side=a.side if a.cmdname.endswith(" side") else None)
    return v, f"ok: {a.cmdname} for {a.product}"


def _cli_packs(a):
    if a.cmdname.endswith(" list"):
        rows = packs_list()
        return rows, "\n".join(
            f"{r['id']}\t{'later' if r.get('later') else 'enforced'}\t{','.join(r['products']) or '-'}"
            for r in rows
        )
    res = pack_set(a.pack, a.product, a.state == "on")
    return res, f"ok: {a.pack} {a.state} for {a.product}"


def _cli_integration(a):
    sub = a.cmdname.rsplit(" ", 1)[1]
    if sub == "list":
        rows = integration_list()
        return rows, "\n".join(f"{r['id']}\t{r['state']}\t{r['keyName'] or '-'}" for r in rows)
    if sub == "connect":
        r = integration_connect(a.id, a.key_name)
    elif sub == "disconnect":
        r = integration_disconnect(a.id)
    elif sub == "check":
        r = integration_check(a.id)
    elif sub == "fallback":
        r = integration_fallback(a.id, _check_on(a.product), on=not a.off)
        return r, f"ok: fallback {a.id} {'off' if a.off else 'on'} for {a.product}"
    else:
        r = integration_request_consent(a.id, a.product)
    return r, f"ok: {a.id} is {r['state']}" + (f" ({r['error']})" if r.get("error") else "")


def _cli_source(a):
    if a.cmdname.endswith(" set"):
        return source_set(a.kind, a.product, a.command), f"ok: gtm.source.{a.kind}.{a.product} set"
    r = source_pull(a.kind, a.product)
    return r, f"ok: {a.product} {a.kind} {r['name']}={r['value']}"


def _cli_batch(a):
    from . import gtm_batch
    sub = a.cmdname.rsplit(" ", 1)[1]
    if sub == "brief":
        txt = gtm_batch.brief(a.product)
        return {"product": a.product, "brief": txt}, txt
    if sub == "propose":
        items = gtm_batch.propose(a.product, _read_json(a.file), date=a.date)
        return items, f"ok: {len(items)} pending item(s) proposed for {a.product}"
    if sub == "show":
        it = gtm_batch.show_item(a.product, a.id)
        chk = ", ".join(f"{'PASS' if c['ok'] else 'FAIL'}:{c['l']}" for c in it["checks"])
        return it, f"{it['id']} [{it['type']}] {it['status']} | {it['title']}\nchecks: {chk}\ndraft: {it['draft']}"
    if sub == "memo":
        it = gtm_batch.memo()
        return it, f"ok: filed {it['id']}" if it else "quiet: no drafts waiting or memo already open"
    res = gtm_batch.list_batch(a.product)
    if a.product:
        lines = [f"{i['id']}\t{i['type']}\t{i['status']}\t{'pass' if i['passes'] else 'fail'}\t{i['title']}" for i in res["items"]]
        return res, "\n".join(lines) or f"no batch items for {a.product}"
    lines = [f"{p}\t{v['counts']['pending']} pending\t{v['counts']['approved']} approved\t{v['counts']['skipped']} skipped"
             for p, v in res.items()]
    return res, "\n".join(lines) or "no batch items"


def _cli_setup(a):
    from . import gtm_setup
    sub = a.cmdname.rsplit(" ", 1)[1]
    if sub == "brief":
        txt = gtm_setup.brief(a.product)
        return {"product": a.product, "brief": txt}, txt
    if sub == "run":
        r = gtm_setup.run_setup(a.product)
        return r, f"ok: setup {r['run']['phase']} for {a.product} (msg {r['run'].get('msgId') or '-'})"
    if sub == "step":
        r = gtm_setup.step(a.product, a.id, a.note)
        return r, f"ok: step {a.id} recorded ({r['run']['step']} done)"
    if sub == "fail":
        r = gtm_setup.fail(a.product, a.step, a.error)
        return r, f"ok: failed at {a.step} ({r['run']['step']} step(s) kept)"
    if sub == "propose":
        r = gtm_setup.propose(a.product, _read_json(a.file))
        return r, f"ok: {len(r['rows'])} setup row(s) proposed for {a.product}"
    r = gtm_setup.show(a.product)
    if a.product:
        lines = [f"{row['id']}\t{row['status']}\t{row['effectiveToken']}\t{row['command']}" for row in r["rows"]]
        return r, f"{a.product}\t{r['run']['phase']}\t{r['effectiveStage'] or 'no stage'}\n" + "\n".join(lines)
    lines = [f"{p}\t{v['run']['phase']}\t{v['counts']['total']} rows" for p, v in r["products"].items()]
    return r, "\n".join(lines) or "no setup runs"


def register_cli(_subparsers, cmd, group, common, parser_class):
    """Register the `factory gtm` CLI group."""
    g = group("gtm", "go-to-market state per product: stage, baseline, goal, channels and the Rule of 100")
    p = cmd(g, "status", _cli_status, "show each product's counting mode, goal progress and channel counts")
    p.add_argument("product", nargs="?")
    for name in ("on", "off"):
        p = cmd(g, name, _cli_on, f"turn GTM {name} for a product", write=True)
        p.add_argument("product")

    def on_only(fn):  # setup applies these for a product that is still off, so the check sits on the command
        return lambda a: (_check_on(a.product), fn(a))[1]

    def gtm_sub(name, help):
        return g.add_parser(name, parents=[common], help=help).add_subparsers(dest="sub2", required=True, parser_class=parser_class)

    s = gtm_sub("context", "what the agent writes from")
    p = cmd(s, "set", on_only(_cli_context), "set the positioning, customer or voice text", write=True)
    p.add_argument("product")
    p.add_argument("--field", required=True, choices=CONTEXT_FIELDS)
    p.add_argument("--text", required=True)
    s = gtm_sub("stage", "new launch, live with users or established")
    p = cmd(s, "set", on_only(_cli_stage_set), "set the stage (the owner's choice always wins)", write=True)
    p.add_argument("product")
    p.add_argument("value", choices=list(STAGES))
    p.add_argument("--why")
    p.add_argument("--evidence-file", help="JSON list of {k, v}")
    p = cmd(s, "suggest", on_only(_cli_stage_suggest), "store the stage the evidence suggests (it sets the stage only when none is set)", write=True)
    p.add_argument("product")
    p.add_argument("--active", type=int, required=True, help="active users")
    p.add_argument("--age-days", type=int, required=True)
    p.add_argument("--months", type=int, default=0, help="months of history")
    s = gtm_sub("baseline", "what the counters are measured against")
    p = cmd(s, "set", on_only(_cli_baseline), "store a measured baseline (--file) and keep it, or --zero for a new launch", write=True)
    p.add_argument("product")
    one = p.add_mutually_exclusive_group(required=True)
    one.add_argument("--file", help="JSON: source, window, metrics, traffic, actions")
    one.add_argument("--zero", action="store_true", help="a new launch; measured numbers are kept")
    p = cmd(s, "edit", on_only(_cli_baseline), "fix measured numbers: --value KEY=N (repeat)", write=True)
    p.add_argument("product")
    p.add_argument("--value", action="append", required=True)
    cmd(s, "keep", on_only(_cli_baseline), "go back to the measured numbers", write=True).add_argument("product")
    cmd(s, "skip", on_only(_cli_baseline), "no baseline: count from today (the measured numbers stay stored)", write=True).add_argument("product")
    s = gtm_sub("goal", "the number the product is working toward")
    p = cmd(s, "set", on_only(_cli_goal), "set the goal count (and its unit and base metric)", write=True)
    p.add_argument("product")
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--unit")
    p.add_argument("--base-metric")
    p = cmd(s, "log", on_only(_cli_goal), "record the metric now (a number); --circle credits the gain to a circle", write=True)
    p.add_argument("product")
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--circle", type=int, choices=(1, 2, 3))
    s = gtm_sub("channels", "which channels are on (cold email stays locked)")
    p = cmd(s, "set", on_only(_cli_channels), "turn a channel on (its count starts) or off", write=True)
    p.add_argument("product")
    p.add_argument("channel")
    p.add_argument("state", choices=("on", "off"))
    s = gtm_sub("rule100", "100 real actions per channel")
    p = cmd(s, "set", on_only(_cli_rule100), "set a channel's target (default 100)", write=True)
    p.add_argument("product")
    p.add_argument("channel")
    p.add_argument("--count", type=int, required=True)
    p = cmd(s, "log", on_only(_cli_rule100), "log manual actions in a channel (--at before the channel started goes to `before`, not the count)", write=True)
    p.add_argument("product")
    p.add_argument("channel")
    p.add_argument("--n", type=int, default=1)
    p.add_argument("--at", help="ISO date of the action (default now)")
    s = gtm_sub("circle", "the three circles")
    p = cmd(s, "focus", on_only(_cli_circle), "set the circle the product works on now", write=True)
    p.add_argument("product")
    p.add_argument("n", type=int, choices=(1, 2, 3))
    p = cmd(s, "side", on_only(_cli_circle), "set the side of a two-sided product to grow first", write=True)
    p.add_argument("product")
    p.add_argument("side", choices=SIDES)
    s = gtm_sub("packs", "pack switches per product (reads and writes factory.packs; non-core packs are later)")
    cmd(s, "list", _cli_packs, "list packs and their enabled products")
    p = cmd(s, "set", _cli_packs, "switch a core pack on or off for a product", write=True)
    p.add_argument("pack")
    p.add_argument("state", choices=("on", "off"))
    p.add_argument("--product", required=True)
    s = gtm_sub("integration", "connected tools and owner consent")
    cmd(s, "list", _cli_integration, "list all integrations and their state")
    p = cmd(s, "connect", _cli_integration, "store a secret name and check the connection", write=True)
    p.add_argument("id")
    p.add_argument("--key-name", required=True)
    cmd(s, "disconnect", _cli_integration, "disconnect an integration", write=True).add_argument("id")
    cmd(s, "check", _cli_integration, "run the integration check", write=True).add_argument("id")
    p = cmd(s, "fallback", _cli_integration, "record manual fallback for a product", write=True)
    p.add_argument("id")
    p.add_argument("--product", required=True)
    p.add_argument("--off", action="store_true")
    p = cmd(s, "request-consent", _cli_integration, "file an inbox ask for owner consent on a vendor page", write=True)
    p.add_argument("id")
    p.add_argument("--product", required=True)
    s = gtm_sub("source", "analytics and SEO command sources")
    for op, h in (("set", "configure a source command"), ("pull", "run a source command")):
        p = cmd(s, op, _cli_source, h, write=True)
        p.add_argument("kind", choices=SOURCE_KINDS)
        p.add_argument("product")
        if op == "set":
            p.add_argument("command")
    s = gtm_sub("batch", "Today's batch of drafted outreach items (approve/skip/edit are page-only)")
    cmd(s, "brief", _cli_batch, "print the brief an agent drafts Today's batch from (read-only)").add_argument("product")
    p = cmd(s, "propose", _cli_batch, "validate and store drafted items (always pending)", write=True)
    p.add_argument("product")
    p.add_argument("--file", required=True, help="JSON list of batch items")
    p.add_argument("--date", help="batch ISO date (default today)")
    cmd(s, "list", _cli_batch, "list Today's batch items").add_argument("product", nargs="?")
    p = cmd(s, "show", _cli_batch, "show one batch item and its safety checks")
    p.add_argument("product")
    p.add_argument("id")
    cmd(s, "memo", _cli_batch, "file one inbox action item when drafts wait in Today's batch", write=True)
    s = gtm_sub("setup", "agent setup run, proposals and analysis (decide/apply are page-only)")
    cmd(s, "brief", _cli_setup, "print the read-only setup brief for a product").add_argument("product")
    cmd(s, "run", _cli_setup, "start or retry an agent setup run via the dispatcher", write=True).add_argument("product")
    p = cmd(s, "step", _cli_setup, "record one completed read step during a setup run", write=True)
    p.add_argument("product")
    p.add_argument("--id", required=True)
    p.add_argument("--note", required=True)
    p = cmd(s, "fail", _cli_setup, "record a setup failure while keeping completed steps", write=True)
    p.add_argument("product")
    p.add_argument("--step", required=True)
    p.add_argument("--error", required=True)
    p = cmd(s, "propose", _cli_setup, "validate and store proposed settings and analysis (never applies)", write=True)
    p.add_argument("product")
    p.add_argument("--file", required=True, help="JSON file with stage, baseline, rows and analysis")
    cmd(s, "show", _cli_setup, "show setup run state, rows and analysis").add_argument("product", nargs="?")
