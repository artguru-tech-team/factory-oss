"""Per-product monthly spend budgets: config, month-to-date cost, warnings (80%) and dispatch caps (100%)."""
import json
import math
from datetime import datetime, timezone

from . import config, store, t3, tokens
from .store import FactoryError

WARN_PCT = 80.0
CAP_PCT = 100.0


def fmt_usd(amount):
    """Format a USD budget amount cleanly ('200' for whole dollars, '19.50' otherwise)."""
    v = float(amount)
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 else f"{v:.2f}"


def _now_utc(now=None):
    """Return now normalized to UTC."""
    if now is None:
        return datetime.now(timezone.utc)
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


def month_bounds(now=None):
    """(month_key 'YYYY-MM', month_start_ts, next_month_ts) in UTC."""
    now = _now_utc(now)
    start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    if now.month == 12:
        nxt = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)
    return start.strftime("%Y-%m"), start.timestamp(), nxt.timestamp()


def _row_status(limit, mtd):
    """(pct, status) for a monthly limit (or None) and month-to-date USD spend."""
    if limit is None:
        return None, "unbounded"
    pct = round((float(mtd) / limit) * 100.0, 1)
    st = "cap" if pct >= CAP_PCT else "warn" if pct >= WARN_PCT else "ok"
    return pct, st


def _info_product(info, proj_product):
    """Resolve product key from a thread attribution record, falling back to its project's product."""
    if not isinstance(info, dict):
        return None
    prod = info.get("product")
    if not prod and info.get("project"):
        prod = proj_product.get(info["project"])
    return prod


def get_monthly(product):
    """Configured monthly USD budget for product, or None when unset (no limit)."""
    v = config.get(f"budget.{product}.monthly")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    return float(v)


def configured_budgets(products=None):
    """{product: monthly_usd} for every product with a positive monthly budget."""
    products = store.products() if products is None else products
    out = {}
    for key in products:
        val = get_monthly(key)
        if val is not None:
            out[key] = val
    return out


def set_monthly(product, monthly):
    """Set or clear (0) a product's monthly USD budget via config.set_value."""
    products = store.products()
    if product not in products:
        raise FactoryError(f"unknown product {product!r} (see: factory product list)")
    if isinstance(monthly, bool) or not isinstance(monthly, (int, float)) or not math.isfinite(monthly):
        raise FactoryError("monthly budget must be a finite USD amount")
    val = float(monthly)
    if val < 0:
        raise FactoryError("monthly budget must be >= 0 USD (0 clears the budget)")
    if val == 0:
        config.set_value(f"budget.{product}.monthly", "null", as_json=True)
        return None
    rounded = round(val, 2)
    stored = rounded if rounded > 0 else val
    config.set_value(f"budget.{product}.monthly", json.dumps(stored), as_json=True)
    return float(stored)


def _session_attribution(products, projects, warnings=None):
    """Best-effort native session_id -> {product, project} map from T3 DB, falling back to cache/links."""
    try:
        with t3.connect() as con:
            tmap, _ = t3.thread_attribution_map(con, products, projects)
            return tmap
    except Exception as e:
        if warnings is not None:
            warnings.append(f"T3 thread attribution unreadable ({e or type(e).__name__}); using fallback links")

    tmap = {}
    try:
        saved = store.read("agents-last.json", {})
        if isinstance(saved, dict) and isinstance(saved.get("threadMap"), dict):
            for sid, info in saved["threadMap"].items():
                if isinstance(info, dict):
                    tmap[sid] = info
    except Exception as e:
        if warnings is not None:
            warnings.append(f"agents-last.json unreadable ({e or type(e).__name__})")
    try:
        for tid, pid in store.thread_links().items():
            if tid not in tmap:
                tmap[tid] = {"thread": tid, "project": pid}
    except Exception as e:
        if warnings is not None:
            warnings.append(f"thread links unreadable ({e or type(e).__name__})")
    return tmap


def mtd_spend_by_product(now=None, products=None, projects=None, events=None, session_to_thread=None):
    """Month-to-date USD spend summary: {byProduct, unattributedUsd, warnings} for the current UTC month."""
    now = _now_utc(now)
    _, start_ts, next_ts = month_bounds(now)
    warns = []
    if products is None:
        try:
            products = store.products()
        except Exception as e:
            warns.append(f"products unreadable: {e or type(e).__name__}")
            products = {}
    if projects is None:
        try:
            projects = store.projects()
        except Exception as e:
            warns.append(f"projects unreadable: {e or type(e).__name__}")
            projects = []

    if events is None:
        try:
            events, _ = tokens.load_events(start_ts, warnings=warns, now=now)
        except Exception as e:
            warns.append(f"token telemetry unreadable: {e or type(e).__name__}")
            events = []

    if session_to_thread is None:
        session_to_thread = _session_attribution(products, projects, warnings=warns)

    proj_product = {p["id"]: p.get("product") for p in projects}
    totals = {k: 0.0 for k in products}
    unattributed = 0.0
    for e in events:
        t = e.get("time")
        if not isinstance(t, (int, float)) or isinstance(t, bool) or not (start_ts <= t < next_ts):
            continue
        cost = e.get("cost")
        if cost is None:
            continue
        sid = e.get("session_id")
        tinfo = session_to_thread.get(sid) if sid else None
        prod = _info_product(tinfo, proj_product)
        if prod in totals:
            totals[prod] += float(cost)
        else:
            unattributed += float(cost)
    return {
        "byProduct": {k: round(v, 2) for k, v in totals.items()},
        "unattributedUsd": round(unattributed, 2),
        "warnings": warns,
    }


def status_all(now=None, products=None, projects=None, events=None, session_to_thread=None,
               skip_spend_if_unconfigured=False, meta=None):
    """Per-product monthly budget status rows for CLI, supervisor, and Spend UI."""
    now = _now_utc(now)
    month, _, _ = month_bounds(now)
    if products is None:
        products = store.products()
    limits = {k: get_monthly(k) for k in products}
    if skip_spend_if_unconfigured and not any(v is not None for v in limits.values()):
        if meta is not None:
            meta.update({"unattributedUsd": 0.0, "warnings": []})
        return []
    spend = mtd_spend_by_product(
        now=now, products=products, projects=projects,
        events=events, session_to_thread=session_to_thread,
    )
    if meta is not None:
        meta.update({"unattributedUsd": spend["unattributedUsd"], "warnings": spend["warnings"]})
    spent = spend["byProduct"]
    rows = []
    for key, p in products.items():
        limit = limits[key]
        mtd = spent.get(key, 0.0)
        pct, st = _row_status(limit, mtd)
        rows.append({
            "product": key,
            "name": p.get("name") or key,
            "month": month,
            "monthlyUsd": limit,
            "mtdUsd": mtd,
            "mtdEur": round(mtd * tokens.EUR_USD_RATE, 2),
            "pct": pct,
            "status": st,
        })
    return rows


def check_product(product, now=None, spent_map=None, spend_result=None):
    """Budget check for one product: {product, month, monthlyUsd, mtdUsd, pct, status, warn, over, warnings, unattributedUsd}."""
    now = _now_utc(now)
    month, _, _ = month_bounds(now)
    limit = get_monthly(product)
    if limit is None:
        return {
            "product": product,
            "month": month,
            "monthlyUsd": None,
            "mtdUsd": None,
            "pct": None,
            "status": "unbounded",
            "warn": False,
            "over": False,
            "warnings": [],
            "unattributedUsd": 0.0,
        }
    if spend_result is not None:
        spent_map = spend_result.get("byProduct") or {}
        warns = list(spend_result.get("warnings") or [])
        unattr = float(spend_result.get("unattributedUsd") or 0.0)
    elif spent_map is None:
        spend = mtd_spend_by_product(now=now)
        spent_map = spend["byProduct"]
        warns = list(spend["warnings"])
        unattr = float(spend["unattributedUsd"])
    else:
        warns, unattr = [], 0.0
    mtd = float(spent_map.get(product, 0.0))
    pct, st = _row_status(limit, mtd)
    over = pct >= CAP_PCT
    warn = pct >= WARN_PCT
    return {
        "product": product,
        "month": month,
        "monthlyUsd": limit,
        "mtdUsd": mtd,
        "pct": pct,
        "status": st,
        "warn": warn,
        "over": over,
        "warnings": warns,
        "unattributedUsd": unattr,
    }


def warn_message(product, pct, monthly_usd):
    """80% warning finding title: '<product> at <N>% of its <limit> USD budget'."""
    return f"{product} at {round(pct)}% of its {fmt_usd(monthly_usd)} USD budget"


def cap_message(product):
    """100% dispatch cap error: '<product> reached its monthly budget: raise it with factory budget set'."""
    return f"{product} reached its monthly budget: raise it with factory budget set"
