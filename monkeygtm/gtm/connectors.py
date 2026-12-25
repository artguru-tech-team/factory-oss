"""Data connectors: turn a source config into daily metric rows (metric, date, value).

Built-in types run Composio tools; `composio_tool` runs any Composio tool; `http_json`
calls any JSON API directly (for tools Composio doesn't have); `manual` takes values
typed in the dashboard or CLI. Add a new type by adding one entry to TYPES.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from . import composio, secrets
from .db import GtmError

Row = tuple[str, str, float]  # metric, YYYY-MM-DD, value


# ------------------------------------------------------------------ helpers

def _rows(obj, test):
    """First list (searched depth-first) whose first element is a dict passing `test`."""
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and test(obj[0]):
            return obj
        for x in obj:
            r = _rows(x, test)
            if r is not None:
                return r
    elif isinstance(obj, dict):
        for v in obj.values():
            r = _rows(v, test)
            if r is not None:
                return r
    return None


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _iso(d: str) -> str:
    d = str(d).strip()
    if re.fullmatch(r"\d{8}", d):
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return d[:10]


def _get(row: dict, path: str):
    """Read a dotted path like 'segments.date' or 'metrics.costMicros'."""
    cur = row
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        if part in cur:
            cur = cur[part]
            continue
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", part).lower()
        camel = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), part)
        cur = cur.get(snake, cur.get(camel))
    return cur


def _fill(template, start: str, end: str):
    """Replace {start} / {end} / {secret:name} in strings inside a JSON-like template."""
    if isinstance(template, str):
        s = template.replace("{start}", start).replace("{end}", end)
        def sec(m):
            v = secrets.get(m.group(1))
            if not v:
                raise GtmError(f"secret '{m.group(1)}' is not set (gtm secret set {m.group(1)})")
            return v
        return re.sub(r"\{secret:([a-z0-9_-]+)\}", sec, s)
    if isinstance(template, list):
        return [_fill(x, start, end) for x in template]
    if isinstance(template, dict):
        return {k: _fill(v, start, end) for k, v in template.items()}
    return template


def _map_rows(rows, date_field: str, fields: dict, scale: dict | None = None) -> list[Row]:
    out = []
    for r in rows or []:
        d = _get(r, date_field)
        if not d:
            continue
        for metric, field in fields.items():
            v = _num(_get(r, field))
            if v is not None:
                out.append((metric, _iso(d), v * (scale or {}).get(metric, 1)))
    return out


# ------------------------------------------------------------------ built-in fetchers

def ga4(cfg, start, end) -> list[Row]:
    prop = str(cfg.get("property_id", "")).strip().removeprefix("properties/")
    if not prop.isdigit():
        raise GtmError("GA4 needs property_id (the numeric GA4 property id)")
    names = {"sessions": "sessions", "totalUsers": "users", "newUsers": "new_users", "keyEvents": "key_events"}
    data = composio.execute("GOOGLE_ANALYTICS_RUN_REPORT", {
        "property": f"properties/{prop}", "dateRanges": [{"startDate": start, "endDate": end}],
        "dimensions": [{"name": "date"}], "metrics": [{"name": n} for n in names], "limit": 1000,
        "keepEmptyRows": True}, cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "dimensionValues" in r) or []
    out = []
    for r in rows:
        d = _iso(r["dimensionValues"][0]["value"])
        for (ga, key), mv in zip(names.items(), r.get("metricValues", [])):
            v = _num(mv.get("value"))
            if v is not None:
                out.append((key, d, v))
    domain = str(cfg.get("checkout_link_domain", "")).strip()
    if domain:  # outbound clicks to the checkout (enhanced-measurement 'click' events), e.g. checkout.freemius.com
        out += _daily(_ga4_checkout_rows(prop, domain, ["date"], start, end, cfg), "checkout_clicks", start, end)
    return out


def _ga4_checkout_rows(prop, domain, dims, start, end, cfg) -> list[tuple[str, float]]:
    flt = {"andGroup": {"expressions": [
        {"filter": {"fieldName": "eventName", "stringFilter": {"value": "click"}}},
        {"filter": {"fieldName": "linkDomain", "stringFilter": {"matchType": "CONTAINS", "value": domain}}}]}}
    data = composio.execute("GOOGLE_ANALYTICS_RUN_REPORT", {
        "property": f"properties/{prop}", "dateRanges": [{"startDate": start, "endDate": end}],
        "dimensions": [{"name": d} for d in dims], "metrics": [{"name": "eventCount"}],
        "dimensionFilter": flt, "limit": 1000}, cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "dimensionValues" in r) or []
    return [(r["dimensionValues"][0]["value"], _num(r["metricValues"][0].get("value")) or 0.0) for r in rows]


def _daily(pairs, metric, start, end) -> list[Row]:
    """GA4 omits days with no events: fill them with 0."""
    seen = {_iso(k): v for k, v in pairs}
    out, day = [], dt.date.fromisoformat(start)
    while day.isoformat() <= end:
        out.append((metric, day.isoformat(), seen.get(day.isoformat(), 0.0)))
        day += dt.timedelta(days=1)
    return out


def ga4_checkout_pages(cfg, start: str, end: str) -> list[dict]:
    """Checkout clicks per page path, most first (for the weekly review)."""
    prop = str(cfg.get("property_id", "")).strip().removeprefix("properties/")
    domain = str(cfg.get("checkout_link_domain", "")).strip()
    if not (prop.isdigit() and domain):
        return []
    rows = _ga4_checkout_rows(prop, domain, ["pagePath"], start, end, cfg)
    return [{"page": p, "clicks": v} for p, v in sorted(rows, key=lambda x: -x[1])]


def gsc(cfg, start, end) -> list[Row]:
    site = str(cfg.get("site_url", "")).strip()
    if not site:
        raise GtmError("Search Console needs site_url (https://example.com/ or sc-domain:example.com)")
    data = composio.execute("GOOGLE_SEARCH_CONSOLE_SEARCH_ANALYTICS_QUERY", {
        "site_url": site, "start_date": start, "end_date": end, "dimensions": ["date"], "row_limit": 1000},
        cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "keys" in r and "clicks" in r) or []
    out = []
    for r in rows:
        d = _iso(r["keys"][0])
        out += [("organic_clicks", d, float(r.get("clicks", 0))), ("organic_impressions", d, float(r.get("impressions", 0)))]
        if r.get("position") is not None and float(r.get("impressions") or 0) > 0:  # 0 = no data that day
            out.append(("avg_position", d, float(r["position"])))
    return out


def meta_ads(cfg, start, end) -> list[Row]:
    acct = str(cfg.get("ad_account_id", "")).strip()
    if not acct:
        raise GtmError("Meta Ads needs ad_account_id (act_123…)")
    if not acct.startswith("act_"):
        acct = "act_" + acct
    data = composio.execute("METAADS_GET_INSIGHTS", {
        "object_id": acct, "level": "account", "fields": ["spend", "impressions", "clicks"],
        "time_range": {"since": start, "until": end}, "time_increment": 1, "limit": 500}, cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "date_start" in r) or []
    return _map_rows(rows, "date_start", {"ad_spend": "spend", "ad_impressions": "impressions", "ad_clicks": "clicks"})


def google_ads(cfg, start, end) -> list[Row]:
    cid = re.sub(r"[^0-9]", "", str(cfg.get("customer_id", "")))
    if not cid:
        raise GtmError("Google Ads needs customer_id")
    q = ("SELECT segments.date, metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions "
         f"FROM customer WHERE segments.date BETWEEN '{start}' AND '{end}'")
    data = composio.execute("GOOGLEADS_SEARCH_GAQL", {"query": q, "customer_id": cid}, cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "segments" in r) or []
    return _map_rows(rows, "segments.date", {"ad_spend": "metrics.costMicros", "ad_clicks": "metrics.clicks",
                                             "ad_impressions": "metrics.impressions", "conversions": "metrics.conversions"},
                     scale={"ad_spend": 1 / 1_000_000})


def supabase_sql(cfg, start, end) -> list[Row]:
    ref, sql, metric = cfg.get("project_ref", ""), cfg.get("sql", ""), cfg.get("metric", "")
    if not (ref and sql and metric):
        raise GtmError("Supabase needs project_ref, sql (returning columns date, value) and metric")
    if not re.match(r"(?is)^\s*(select|with)\b", sql):
        raise GtmError("Supabase sql must be a SELECT")
    data = composio.execute("SUPABASE_RUN_READ_ONLY_QUERY", {"ref": ref, "query": _fill(sql, start, end)},
                            cfg.get("account_id", ""))
    rows = _rows(data, lambda r: "date" in r and "value" in r) or []
    return _map_rows(rows, "date", {metric: "value"})


def composio_tool(cfg, start, end) -> list[Row]:
    slug, args = cfg.get("tool_slug", ""), cfg.get("arguments", {})
    date_field, fields = cfg.get("date_field", ""), cfg.get("fields", {})
    if not (slug and date_field and fields):
        raise GtmError("composio_tool needs tool_slug, arguments, date_field and fields {metric: field}")
    if isinstance(args, str):
        args = json.loads(args or "{}")
    if isinstance(fields, str):
        fields = json.loads(fields or "{}")
    data = composio.execute(slug, _fill(args, start, end), cfg.get("account_id", ""))
    rows = _rows(data, lambda r: _get(r, date_field) is not None) or []
    return _map_rows(rows, date_field, fields)


def http_json(cfg, start, end) -> list[Row]:
    url, date_field, fields = cfg.get("url", ""), cfg.get("date_field", ""), cfg.get("fields", {})
    if not (url.startswith("https://") and date_field and fields):
        raise GtmError("http_json needs an https url, date_field and fields {metric: field}")
    headers = cfg.get("headers", {})
    if isinstance(headers, str):
        headers = json.loads(headers or "{}")
    if isinstance(fields, str):
        fields = json.loads(fields or "{}")
    req = urllib.request.Request(_fill(url, start, end), headers={"Accept": "application/json", "User-Agent": "monkeygtm",
                                                                  **_fill(headers, start, end)})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise GtmError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}", 502)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise GtmError(f"request failed: {getattr(e, 'reason', e)}", 502)
    rows = _rows(data, lambda r: _get(r, date_field) is not None) or []
    return _map_rows(rows, date_field, fields)


def freemius(cfg, start, end) -> list[Row]:
    """Freemius (not in Composio): sales and revenue per day from payments, plus today's active installs.
    Auth: bearer token in secret `freemius-api-key` (Freemius → product → Settings → API keys)."""
    pid = str(cfg.get("product_id") or secrets.get("freemius-product-id") or "").strip()
    token = secrets.get(cfg.get("token_secret") or "freemius-api-key")
    if not pid.isdigit():
        raise GtmError("Freemius needs product_id (numeric)")
    if not token:
        raise GtmError("Freemius token missing: gtm secret set freemius-api-key")
    base = f"https://api.freemius.com/v1/products/{pid}"

    def get(path):
        req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                                          "User-Agent": "monkeygtm"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise GtmError(f"Freemius HTTP {e.code}" + (" (token rejected)" if e.code in (401, 403) else ""), 502)
        except (urllib.error.URLError, TimeoutError) as e:
            raise GtmError(f"couldn't reach Freemius: {getattr(e, 'reason', e)}", 502)

    sales, revenue = {}, {}
    for page in range(40):  # up to 40 × 50 payments; stops at the first short page
        pays = get(f"/payments.json?count=50&offset={page * 50}").get("payments") or []
        for p in pays:
            day = str(p.get("created") or "")[:10]
            if not (start <= day <= end):
                continue
            gross = _num(p.get("gross")) or 0.0
            refund = str(p.get("type", "")).lower() == "refund" or gross < 0
            revenue[day] = revenue.get(day, 0.0) + (-abs(gross) if refund else gross)
            if not refund and not p.get("is_renewal"):
                sales[day] = sales.get(day, 0) + 1
        if len(pays) < 50:
            break
    out: list[Row] = []
    d = dt.date.fromisoformat(start)
    while d.isoformat() <= end:  # zeros on quiet days, so charts show "no sales" rather than gaps
        k = d.isoformat()
        out += [("sales", k, float(sales.get(k, 0))), ("revenue", k, round(revenue.get(k, 0.0), 2))]
        d += dt.timedelta(days=1)
    product = get(".json")
    if product.get("active_installs_count") is not None:
        out.append(("installs", dt.date.today().isoformat(), float(product["active_installs_count"])))
    return out


def woocommerce(cfg, start, end) -> list[Row]:
    """A WooCommerce store (REST API v3, read-only use): orders and revenue per day from reports/sales.
    Auth: consumer key and secret stored as secrets (WooCommerce → Settings → Advanced → REST API)."""
    base = str(cfg.get("store_url") or "").rstrip("/")
    key, sec = secrets.get(cfg.get("key_secret") or ""), secrets.get(cfg.get("secret_secret") or "")
    if not base.startswith("https://"):
        raise GtmError("WooCommerce needs the store's https URL")
    if not (key and sec):
        raise GtmError("WooCommerce keys missing: gtm secret set <key_secret> / <secret_secret>")
    q = urllib.parse.urlencode({"date_min": start, "date_max": end, "consumer_key": key, "consumer_secret": sec})
    req = urllib.request.Request(f"{base}/wp-json/wc/v3/reports/sales?{q}",
                                 headers={"Accept": "application/json", "User-Agent": "monkeygtm"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read() or b"[]")
    except urllib.error.HTTPError as e:
        raise GtmError(f"WooCommerce HTTP {e.code}" + (" (keys rejected)" if e.code in (401, 403) else ""), 502)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:  # never echo the URL: it holds the keys
        raise GtmError(f"couldn't reach the store: {getattr(e, 'reason', type(e).__name__)}", 502)
    totals = (data[0] if isinstance(data, list) and data else {}).get("totals") or {}
    out: list[Row] = []
    for day, t in sorted(totals.items()):
        if start <= day <= end:
            refunds = _num(t.get("refunds")) or 0.0
            out += [("sales", day, float(t.get("orders") or 0)),
                    ("revenue", day, round((_num(t.get("sales")) or 0.0) - refunds, 2))]
    return out


LIBSQL_PRESETS = {
    # An example: a shop with an `orders` table (paid_at and created_at are UTC ISO strings, so the first 10 chars are the day).
    "shop": {
        "sales": "select substr(paid_at,1,10) as date, count(*) as value from orders where status = 'paid' and paid_at >= '{start}' and substr(paid_at,1,10) <= '{end}' group by 1",
        "revenue": "select substr(paid_at,1,10) as date, sum(amount) as value from orders where status = 'paid' and paid_at >= '{start}' and substr(paid_at,1,10) <= '{end}' group by 1",
        "checkouts": "select substr(created_at,1,10) as date, count(*) as value from orders where created_at >= '{start}' and substr(created_at,1,10) <= '{end}' group by 1",
    },
}


def libsql(cfg, start, end) -> list[Row]:
    """Any Turso / libSQL database over its HTTP API. Each query returns (date, value) rows for one metric.
    Use a read-only token: `turso db tokens create <db> --read-only`."""
    url = str(cfg.get("url") or "").strip()
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    if not url.startswith("https://"):
        raise GtmError("Turso needs the database URL (libsql://… or https://…)")
    token = secrets.get(cfg.get("token_secret") or "")
    if not token:
        raise GtmError(f"Turso token missing: gtm secret set {cfg.get('token_secret') or '<name>'} (use a read-only token)")
    queries = cfg.get("queries") or {}
    if isinstance(queries, str):
        queries = json.loads(queries or "{}")
    if not queries and cfg.get("preset"):
        queries = LIBSQL_PRESETS.get(cfg["preset"], {})
    if not queries:
        raise GtmError("Turso needs queries ({metric: SQL returning date, value}) or a preset")
    reqs = []
    for metric, sql in queries.items():
        if not re.match(r"(?is)^\s*(select|with)\b", sql) or ";" in sql.strip().rstrip(";"):
            raise GtmError(f"{metric}: only single SELECT queries are allowed")
        reqs.append({"type": "execute", "stmt": {"sql": _fill(sql, start, end)}})
    reqs.append({"type": "close"})
    req = urllib.request.Request(url.rstrip("/") + "/v2/pipeline", data=json.dumps({"requests": reqs}).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "monkeygtm"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise GtmError(f"Turso HTTP {e.code}" + (" (token rejected)" if e.code in (401, 403) else ""), 502)
    except (urllib.error.URLError, TimeoutError) as e:
        raise GtmError(f"couldn't reach Turso: {getattr(e, 'reason', e)}", 502)
    out: list[Row] = []
    for metric, item in zip(queries, res.get("results", [])):
        if item.get("type") == "error":
            raise GtmError(f"{metric}: {item.get('error', {}).get('message', 'query failed')}")
        result = (item.get("response") or {}).get("result") or {}
        cols = [c.get("name") for c in result.get("cols", [])]
        if "date" not in cols or "value" not in cols:
            raise GtmError(f"{metric}: the query must return columns named date and value")
        di, vi = cols.index("date"), cols.index("value")
        seen = {}
        for row in result.get("rows", []):
            d, v = row[di].get("value"), _num(row[vi].get("value"))
            if d and v is not None:
                seen[_iso(d)] = v
        day = dt.date.fromisoformat(start)
        while day.isoformat() <= end:  # zeros on quiet days: "no sales" shows as 0, not as a missing metric
            out.append((metric, day.isoformat(), seen.get(day.isoformat(), 0.0)))
            day += dt.timedelta(days=1)
    return out


# ------------------------------------------------------------------ registry (drives the UI form too)

TYPES = {
    "ga4": {"label": "Google Analytics 4", "via": "composio", "toolkit": "google_analytics", "fetch": ga4,
            "fields": [{"key": "property_id", "label": "GA4 property id", "placeholder": "123456789"},
                       {"key": "checkout_link_domain", "label": "Checkout link domain (optional: counts clicks to it)", "placeholder": "checkout.freemius.com"}],
            "metrics": ["sessions", "users", "new_users", "key_events", "checkout_clicks"]},
    "gsc": {"label": "Google Search Console", "via": "composio", "toolkit": "google_search_console", "fetch": gsc,
            "fields": [{"key": "site_url", "label": "Site", "placeholder": "sc-domain:acme.example"}],
            "metrics": ["organic_clicks", "organic_impressions", "avg_position"]},
    "meta_ads": {"label": "Meta Ads", "via": "composio", "toolkit": "metaads", "fetch": meta_ads,
                 "fields": [{"key": "ad_account_id", "label": "Ad account id", "placeholder": "act_123456"}],
                 "metrics": ["ad_spend", "ad_impressions", "ad_clicks"]},
    "google_ads": {"label": "Google Ads", "via": "composio", "toolkit": "googleads", "fetch": google_ads,
                   "fields": [{"key": "customer_id", "label": "Customer id", "placeholder": "123-456-7890"}],
                   "metrics": ["ad_spend", "ad_clicks", "ad_impressions", "conversions"]},
    "supabase_sql": {"label": "Supabase SQL", "via": "composio", "toolkit": "supabase", "fetch": supabase_sql,
                     "fields": [{"key": "project_ref", "label": "Project ref", "placeholder": "abcdefghijklmnopqrst"},
                                {"key": "metric", "label": "Metric key", "placeholder": "signups"},
                                {"key": "sql", "label": "SQL (columns date, value)", "multiline": True,
                                 "placeholder": "select created_at::date as date, count(*) as value from auth.users where created_at >= '{start}' group by 1"}],
                     "metrics": []},
    "composio_tool": {"label": "Any Composio tool", "via": "composio", "toolkit": "", "fetch": composio_tool,
                      "fields": [{"key": "tool_slug", "label": "Tool slug", "placeholder": "LEMLIST_GET_CAMPAIGN_STATS"},
                                 {"key": "arguments", "label": "Arguments (JSON, {start}/{end} allowed)", "multiline": True, "json": True},
                                 {"key": "date_field", "label": "Date field in each row", "placeholder": "date"},
                                 {"key": "fields", "label": "Fields (JSON {metric: field})", "multiline": True, "json": True}],
                      "metrics": []},
    "http_json": {"label": "Custom API (not in Composio)", "via": "direct", "toolkit": "", "fetch": http_json,
                  "fields": [{"key": "url", "label": "URL ({start}/{end} allowed)", "placeholder": "https://api.example.com/stats?from={start}&to={end}"},
                             {"key": "headers", "label": "Headers (JSON, use {secret:name})", "multiline": True, "json": True,
                              "placeholder": "{\"Authorization\": \"Bearer {secret:freemius-token}\"}"},
                             {"key": "date_field", "label": "Date field in each row", "placeholder": "date"},
                             {"key": "fields", "label": "Fields (JSON {metric: field})", "multiline": True, "json": True}],
                  "metrics": []},
    "woocommerce": {"label": "WooCommerce store", "via": "direct", "toolkit": "", "fetch": woocommerce,
                    "fields": [{"key": "store_url", "label": "Store URL", "placeholder": "https://shop.example.com"},
                               {"key": "key_secret", "label": "Consumer key secret name", "placeholder": "shop-wc-key"},
                               {"key": "secret_secret", "label": "Consumer secret secret name", "placeholder": "shop-wc-secret"}],
                    "metrics": ["sales", "revenue"]},
    "freemius": {"label": "Freemius", "via": "direct", "toolkit": "", "fetch": freemius,
                 "fields": [{"key": "product_id", "label": "Product id", "placeholder": "12345"},
                            {"key": "token_secret", "label": "Token secret name", "placeholder": "freemius-api-key"}],
                 "metrics": ["sales", "revenue", "installs"]},
    "libsql": {"label": "Turso / libSQL database", "via": "direct", "toolkit": "", "fetch": libsql,
               "fields": [{"key": "url", "label": "Database URL", "placeholder": "libsql://your-db.turso.io"},
                          {"key": "token_secret", "label": "Token secret name (read-only token)", "placeholder": "shop-turso-token"},
                          {"key": "preset", "label": "Preset (optional)", "placeholder": "shop"},
                          {"key": "queries", "label": "Queries (JSON {metric: SQL returning date, value})", "multiline": True, "json": True}],
               "metrics": []},
    "manual": {"label": "Manual entry", "via": "manual", "toolkit": "", "fetch": None, "fields": [], "metrics": []},
}

ACCOUNT_FIELD = {"key": "account_id", "label": "Composio account (optional, if you have several)", "placeholder": "metaads_blue-fox"}


def public_types() -> list[dict]:
    out = []
    for k, t in TYPES.items():
        fields = t["fields"] + ([ACCOUNT_FIELD] if t["via"] == "composio" else [])
        out.append({"type": k, "label": t["label"], "via": t["via"], "toolkit": t["toolkit"], "fields": fields,
                    "metrics": t["metrics"]})
    return out


def fetch(source_type: str, cfg: dict, start: dt.date, end: dt.date) -> list[Row]:
    t = TYPES.get(source_type)
    if not t:
        raise GtmError(f"unknown source type {source_type}")
    if not t["fetch"]:
        return []
    return t["fetch"](cfg, start.isoformat(), end.isoformat())
