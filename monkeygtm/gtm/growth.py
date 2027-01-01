"""Growth data: data sources, daily metric series, sync, and the analytics rollup."""
from __future__ import annotations

import datetime as dt
import json

from . import connectors
from .db import GtmError, _check, _date, _log, _need_product, _num, connect, now, today, tx

# How each metric is shown and rolled up over a period: sum (flows), last (stocks), avg (rates).
CATALOG = {
    "sessions": ("Sessions", "", "sum"), "users": ("Users", "", "sum"), "new_users": ("New users", "", "sum"),
    "key_events": ("Key events", "", "sum"), "organic_clicks": ("Organic clicks", "", "sum"),
    "organic_impressions": ("Organic impressions", "", "sum"), "avg_position": ("Avg. search position", "", "avg"),
    "ad_spend": ("Ad spend", "money", "sum"), "ad_clicks": ("Ad clicks", "", "sum"),
    "ad_impressions": ("Ad impressions", "", "sum"), "conversions": ("Ad conversions", "", "sum"),
    "signups": ("Signups", "", "sum"), "trials": ("Trials", "", "sum"), "sales": ("Sales", "", "sum"),
    "revenue": ("Revenue", "money", "sum"), "mrr": ("MRR", "money", "last"),
    "installs": ("Active installs", "", "last"), "customers": ("Customers", "", "last"),
    "emails_sent": ("Emails sent", "", "sum"), "replies": ("Replies", "", "sum"),
    "checkouts": ("Checkouts started", "", "sum"), "checkout_clicks": ("Checkout clicks", "", "sum"), "leads": ("Email leads", "", "sum"),
}
ORDER = list(CATALOG)
LOWER_IS_BETTER = {"avg_position", "ad_spend"}
BACKFILL_DAYS = 30


def describe(metric: str) -> dict:
    label, unit, agg = CATALOG.get(metric, (metric.replace("_", " ").capitalize(), "", "sum"))
    return {"key": metric, "label": label, "unit": unit, "agg": agg, "lowerIsBetter": metric in LOWER_IS_BETTER}


# ------------------------------------------------------------------ sources

def _source(r) -> dict:
    t = connectors.TYPES.get(r["type"], {})
    return {"id": r["id"], "productId": r["product_id"], "type": r["type"], "typeLabel": t.get("label", r["type"]),
            "via": t.get("via", ""), "name": r["name"], "config": json.loads(r["config"] or "{}"),
            "enabled": bool(r["enabled"]), "lastSyncAt": r["last_sync_at"], "lastStatus": r["last_status"],
            "lastError": r["last_error"], "lastRows": r["last_rows"], "createdAt": r["created_at"]}


def _clean_config(stype: str, config) -> dict:
    if isinstance(config, str):
        try:
            config = json.loads(config or "{}")
        except json.JSONDecodeError:
            raise GtmError("config must be JSON")
    if not isinstance(config, dict):
        raise GtmError("config must be an object")
    allowed = {f["key"] for f in next(t["fields"] for t in connectors.public_types() if t["type"] == stype)}
    out = {}
    for k, v in config.items():
        if k not in allowed:
            continue
        f = next(f for t in connectors.public_types() if t["type"] == stype for f in t["fields"] if f["key"] == k)
        if f.get("json") and isinstance(v, str) and v.strip():
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                raise GtmError(f"{f['label']} must be valid JSON")
        out[k] = v
    return out


def source_add(product_id: str, stype: str, name: str = "", config=None, actor: str = "owner") -> dict:
    _check(stype, tuple(connectors.TYPES), "type")
    cfg = _clean_config(stype, config or {})
    with tx() as c:
        p = _need_product(c, product_id)
        name = (name or "").strip() or connectors.TYPES[stype]["label"]
        cur = c.execute("INSERT INTO sources(product_id,type,name,config,created_at) VALUES (?,?,?,?,?)",
                        (p["id"], stype, name, json.dumps(cfg), now()))
        _log(c, p["id"], "source", cur.lastrowid, name, actor, "created", f"Data source added: {name}")
        return _source(c.execute("SELECT * FROM sources WHERE id=?", (cur.lastrowid,)).fetchone())


def source_update(sid, actor: str = "owner", **fields) -> dict:
    with tx() as c:
        r = c.execute("SELECT * FROM sources WHERE id=?", (int(sid),)).fetchone()
        if not r:
            raise GtmError(f"no source {sid}", 404)
        vals = {}
        if fields.get("name") is not None:
            if not str(fields["name"]).strip():
                raise GtmError("name can't be empty")
            vals["name"] = str(fields["name"]).strip()
        if fields.get("enabled") is not None:
            vals["enabled"] = 1 if fields["enabled"] else 0
        if fields.get("config") is not None:
            vals["config"] = json.dumps(_clean_config(r["type"], fields["config"]))
        if vals:
            c.execute(f"UPDATE sources SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?", (*vals.values(), r["id"]))
            _log(c, r["product_id"], "source", r["id"], r["name"], actor, "updated", f"Data source updated: {r['name']}")
        return _source(c.execute("SELECT * FROM sources WHERE id=?", (r["id"],)).fetchone())


def source_remove(sid, actor: str = "owner") -> dict:
    with tx() as c:
        r = c.execute("SELECT * FROM sources WHERE id=?", (int(sid),)).fetchone()
        if not r:
            raise GtmError(f"no source {sid}", 404)
        c.execute("DELETE FROM series WHERE source_id=?", (r["id"],))
        c.execute("DELETE FROM sources WHERE id=?", (r["id"],))
        _log(c, r["product_id"], "source", r["id"], r["name"], actor, "removed", f"Data source removed: {r['name']}")
        return {"ok": True}


def sources(product_id: str | None = None) -> list[dict]:
    with connect() as c:
        q, a = "SELECT * FROM sources", ()
        if product_id:
            q, a = q + " WHERE product_id=?", (product_id,)
        return [_source(r) for r in c.execute(q + " ORDER BY product_id, id", a)]


# ------------------------------------------------------------------ series

def upsert(c, product_id: str, rows, source_id: int = 0) -> int:
    n = 0
    for metric, date, value in rows:
        c.execute("INSERT INTO series(product_id,metric,date,value,source_id,updated_at) VALUES (?,?,?,?,?,?) "
                  "ON CONFLICT(product_id,metric,date,source_id) DO UPDATE SET value=excluded.value, "
                  "updated_at=excluded.updated_at", (product_id, metric, date, float(value), source_id, now()))
        n += 1
    return n


def manual_value(product_id: str, metric: str, value, date: str | None = None, actor: str = "owner") -> dict:
    metric = (metric or "").strip().lower().replace(" ", "_")
    if not metric.replace("_", "").isalnum():
        raise GtmError("metric keys use letters, digits and _ (e.g. signups)")
    v = _num(value, "value")
    if v is None:
        raise GtmError("value is required")
    d = _date(date, "date") or today()
    with tx() as c:
        p = _need_product(c, product_id)
        upsert(c, p["id"], [(metric, d, v)], 0)
        _log(c, p["id"], "metric", None, metric, actor, "data", f"{describe(metric)['label']} = {v:g} on {d} (manual)")
    return {"ok": True, "metric": metric, "date": d, "value": v}


# ------------------------------------------------------------------ sync

def _days_back(r, end: dt.date) -> int:
    """How far back to ask: from the last sync, or from the last day we have when that's older. A source that failed
    for two weeks, or was late (Search Console can take 3 days), gets its missing days back instead of a hole."""
    if not r["last_sync_at"]:
        return BACKFILL_DAYS
    since = r["last_sync_at"][:10]
    with connect() as c:
        last = c.execute("SELECT MAX(date) FROM series WHERE source_id=?", (r["id"],)).fetchone()[0]
    return max(3, (end - dt.date.fromisoformat(min(since, last or since))).days + 3)


def sync(product_id: str | None = None, source_id=None, days: int | None = None, actor: str = "agent") -> list[dict]:
    """Fetch every enabled source (or one) and store its rows. One failing source never stops the others."""
    with connect() as c:
        q = ("SELECT s.* FROM sources s JOIN products p ON p.id=s.product_id WHERE s.enabled=1 AND s.type!='manual'")
        a = []
        if source_id is not None:
            q += " AND s.id=?"; a.append(int(source_id))
        elif product_id:
            q += " AND s.product_id=?"; a.append(product_id)
        else:
            q += " AND p.status='active'"
        rows = c.execute(q, a).fetchall()
    results = []
    end = dt.date.today()
    for r in rows:
        back = days or _days_back(r, end)
        start = end - dt.timedelta(days=min(back, 365) - 1)
        try:
            data = connectors.fetch(r["type"], json.loads(r["config"] or "{}"), start, end)
            with tx() as c:
                n = upsert(c, r["product_id"], data, r["id"])
                c.execute("UPDATE sources SET last_sync_at=?, last_status='ok', last_error='', last_rows=? WHERE id=?",
                          (now(), n, r["id"]))
                _log(c, r["product_id"], "source", r["id"], r["name"], actor, "data",
                     f"Synced {r['name']}: {n} values ({start} → {end})")
            results.append({"source": r["name"], "ok": True, "rows": n})
        except GtmError as e:
            with tx() as c:
                c.execute("UPDATE sources SET last_sync_at=?, last_status='failed', last_error=? WHERE id=?",
                          (now(), str(e)[:500], r["id"]))
                _log(c, r["product_id"], "source", r["id"], r["name"], actor, "data", f"Sync failed for {r['name']}: {e}")
            results.append({"source": r["name"], "ok": False, "error": str(e)})
    return results


# ------------------------------------------------------------------ overview

def overview(days: int = 30) -> dict:
    """Portfolio totals (active products) plus each product's numbers, goal and sources."""
    with connect() as c:
        prods = [dict(r) for r in c.execute("SELECT id, status FROM products ORDER BY status, name")]
    per = {}
    for p in prods:
        a = analytics(p["id"], days)
        per[p["id"]] = {"metrics": a["metrics"], "goal": a["goal"], "sources": a["sources"]}
    total = analytics(None, days)
    return {"start": total["start"], "end": total["end"], "days": total["days"], "portfolio": total["metrics"],
            "products": per}


# ------------------------------------------------------------------ analytics rollup

def _roll(values: list[tuple[str, float]], agg: str):
    if not values:
        return None
    if agg == "last":
        return values[-1][1]
    if agg == "avg":
        return sum(v for _, v in values) / len(values)
    return sum(v for _, v in values)


def analytics(product_id: str | None = None, days: int = 30) -> dict:
    days = max(1, min(int(days), 365))
    end = dt.date.today()
    start = end - dt.timedelta(days=days - 1)
    pstart = start - dt.timedelta(days=days)
    with connect() as c:
        if product_id and product_id != "all":
            _need_product(c, product_id)
            scope, args = "product_id=?", [product_id]
        else:
            # "All products" = active ones the owner didn't hide from Numbers (products.hide_numbers)
            scope, args = "product_id IN (SELECT id FROM products WHERE status='active' AND hide_numbers=0)", []
        rows = c.execute(f"SELECT metric, date, SUM(value) v, COUNT(*) n FROM series WHERE {scope} AND date>=? "
                         "AND date<=? GROUP BY metric, date ORDER BY date", (*args, pstart.isoformat(), end.isoformat())).fetchall()
        by_product = c.execute(f"SELECT product_id, metric, date, SUM(value) v FROM series WHERE {scope} AND date>=? "
                               "GROUP BY product_id, metric, date ORDER BY date", (*args, start.isoformat())).fetchall()
    per = {}
    for r in rows:
        d = describe(r["metric"])
        # an average metric summed over several sources/products becomes their mean
        val = r["v"] / r["n"] if d["agg"] == "avg" else r["v"]
        per.setdefault(r["metric"], []).append((r["date"], val))
    metrics = []
    for m, pts in per.items():
        d = describe(m)
        cur = [(x, v) for x, v in pts if x >= start.isoformat()]
        prev = [(x, v) for x, v in pts if x < start.isoformat()]
        cv, pv = _roll(cur, d["agg"]), _roll(prev, d["agg"])
        delta = None if cv is None or not pv else (cv - pv) / abs(pv)
        metrics.append({**d, "current": cv, "previous": pv, "delta": delta,
                        "series": [{"date": x, "value": v} for x, v in cur],
                        "previousSeries": [{"date": x, "value": v} for x, v in prev]})
    metrics.sort(key=lambda m: (ORDER.index(m["key"]) if m["key"] in ORDER else 999, m["key"]))
    products = {}
    for r in by_product:
        products.setdefault(r["product_id"], {}).setdefault(r["metric"], []).append((r["date"], r["v"]))
    table = [{"productId": pid, "values": {m: _roll(v, describe(m)["agg"]) for m, v in ms.items()}}
             for pid, ms in products.items()]
    goal = None
    if product_id and product_id != "all":
        with connect() as c:
            p = c.execute("SELECT goal_metric, goal_target, goal_due, goal_note FROM products WHERE id=?",
                          (product_id,)).fetchone()
            if p and p["goal_metric"]:
                gd = describe(p["goal_metric"])
                if gd["agg"] == "sum":  # "first 50 sales": everything recorded so far
                    cur = c.execute("SELECT SUM(value) FROM series WHERE product_id=? AND metric=?",
                                    (product_id, p["goal_metric"])).fetchone()[0]
                else:                   # MRR, installs: the latest value
                    row = c.execute("SELECT SUM(value) FROM series WHERE product_id=? AND metric=? GROUP BY date "
                                    "ORDER BY date DESC LIMIT 1", (product_id, p["goal_metric"])).fetchone()
                    cur = row[0] if row else None
                goal = {**gd, "target": p["goal_target"], "due": p["goal_due"], "note": p["goal_note"], "current": cur,
                        "pct": (cur / p["goal_target"]) if cur is not None and p["goal_target"] else None}
    return {"start": start.isoformat(), "end": end.isoformat(), "days": days, "metrics": metrics, "goal": goal,
            "byProduct": table, "sources": sources(None if not product_id or product_id == "all" else product_id),
            "types": connectors.public_types()}
