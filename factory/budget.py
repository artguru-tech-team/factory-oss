"""Per-product and per-account monthly spend budgets: config, month-to-date cost, warnings (80%) and dispatch caps (100%)."""
import json
import math
import sys
from datetime import datetime, timezone

from . import config, store, t3, tokens
from .store import FactoryError

WARN_PCT = 80.0
CAP_PCT = 100.0
OWNER_CONTROL = "the Change control on Factory > Spend & quota > Spend"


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


def _finite(v):
    """float(v) when v is a finite number (not bool), else None. A JSON integer too large for a float is not one."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _positive_usd(v):
    """Return float(v) when v is a finite positive number (not bool), else None."""
    f = _finite(v)
    return f if f is not None and f > 0 else None


def _validate_usd(monthly):
    """Validate a monthly budget USD value (>= 0; 0 clears and returns None)."""
    val = _finite(monthly)
    if val is None:
        raise FactoryError("monthly budget must be a finite USD amount")
    if val < 0:
        raise FactoryError("monthly budget must be >= 0 USD (0 clears the budget)")
    if val == 0:
        return None
    rounded = round(val, 2)
    return float(rounded if rounded > 0 else val)


def get_monthly(product):
    """Configured monthly USD budget for product, or None when unset (no limit)."""
    return _positive_usd(config.get(f"budget.{product}.monthly"))


def configured_budgets(products=None):
    """{product: monthly_usd} for every product with a positive monthly budget."""
    products = store.products() if products is None else products
    out = {}
    for key in products:
        val = get_monthly(key)
        if val is not None:
            out[key] = val
    return out


def set_monthly(product, monthly, by="owner"):
    """Set, lower, or (for owner only) raise/clear (0) a product's monthly USD budget.
    A product removed from products.json keeps its cap, which can still be changed here."""
    if product not in store.products() and get_monthly(product) is None:
        raise FactoryError(f"unknown product {product!r} (see: factory product list)")
    stored = _validate_usd(monthly)
    if stored is None:
        config.set_value(f"budget.{product}.monthly", "null", as_json=True, by=by)
        return None
    config.set_value(f"budget.{product}.monthly", json.dumps(stored), as_json=True, by=by)
    return float(stored)


def _accounts_from_cfg(cfg, strict=True):
    """Extract budget.accounts dict from a full config object."""
    b = cfg.get("budget") if isinstance(cfg, dict) else None
    raw = b.get("accounts") if isinstance(b, dict) else None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        if strict:
            raise FactoryError("budget.accounts must be a JSON object")
        return {}
    return raw


def _caps(cfg, strict):
    """{(kind, id): raw cap} for every product and worker account budget in a full config object."""
    b = cfg.get("budget") if isinstance(cfg, dict) else None
    out = {("product", k): v.get("monthly")
           for k, v in (b.items() if isinstance(b, dict) else ()) if k != "accounts" and isinstance(v, dict)}
    out.update({("account", k): v for k, v in _accounts_from_cfg(cfg, strict).items()})
    return out


def refuse_loosening(old_cfg, new_cfg, by="cli"):
    """Refuse raising or clearing any product or worker account monthly budget unless by == 'owner'."""
    if by == "owner":
        return
    old_accts, new_accts = (config._get_in(c, ["budget", "accounts"], None) for c in (old_cfg, new_cfg))
    # strict: a hand-edited, malformed budget.accounts stops only the writes that change it
    old_caps, new_caps = _caps(old_cfg, strict=False), _caps(new_cfg, strict=old_accts != new_accts)
    for (kind, name), raw in sorted(old_caps.items()):
        old_lim = _positive_usd(raw)
        new_lim = _positive_usd(new_caps.get((kind, name)))
        if old_lim is None:
            continue
        if new_lim is None:
            raise _owner_only(kind, f"remove {name} monthly budget")
        if new_lim > old_lim:
            raise _owner_only(kind, f"raise {name} monthly budget from ${fmt_usd(old_lim)} to ${fmt_usd(new_lim)} USD")


def _owner_only(kind, what):
    return FactoryError(
        f"cannot {what} from CLI: only the owner can raise or remove {'an account' if kind == 'account' else 'a product'} "
        f"budget, with {OWNER_CONTROL}"
    )


def _raw_account_budgets():
    """Validated dict from config budget.accounts ({} when unset)."""
    raw = config.get("budget.accounts")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FactoryError("budget.accounts must be a JSON object")
    return raw


def get_account_monthly(account):
    """Configured monthly USD budget for worker account, or None when unset (no limit)."""
    return _positive_usd(_raw_account_budgets().get(account))


def configured_account_budgets():
    """{account_id: monthly_usd} for every worker account with a positive monthly budget."""
    out = {}
    for aid, raw in _raw_account_budgets().items():
        if isinstance(aid, str) and aid:
            val = _positive_usd(raw)
            if val is not None:
                out[aid] = val
    return out


def known_accounts(now=None, include_free=True):
    """{account_id: row} of known worker accounts from quota.accounts (plus FREE_ID when include_free)."""
    from . import quota
    rows = quota.accounts(now=now)
    out = {r["id"]: r for r in rows}
    if include_free and quota.FREE_ID not in out:
        out[quota.FREE_ID] = {"id": quota.FREE_ID, "name": quota.FREE_NAME, "driver": "opencode"}
    return out


def set_account_monthly(account, monthly, by="owner", now=None):
    """Set, lower, or (for owner only) raise/clear a worker account's monthly USD budget.

    Only the owner (by='owner') may raise an existing cap or remove (0) a cap;
    non-owner callers (e.g. CLI) may only set a first cap or lower an existing one.
    """
    if not isinstance(account, str) or not account.strip() or any(c.isspace() for c in account):
        raise FactoryError("account id must be a non-empty single word (see: factory quota)")
    account = account.strip()
    known = known_accounts(now=now, include_free=True)
    configured = configured_account_budgets()
    if account not in known and account not in configured:
        raise FactoryError(f"unknown account {account!r} (see: factory quota)")
    stored = _validate_usd(monthly)

    def _apply(raw):
        if raw is None:
            cur_map = {}
        elif isinstance(raw, dict):
            cur_map = dict(raw)
        else:
            raise FactoryError("budget.accounts must be a JSON object")
        current = _positive_usd(cur_map.get(account))
        if by != "owner":
            if stored is None:
                raise _owner_only("account", f"remove {account} monthly budget")
            if current is not None and stored > current:
                raise _owner_only("account", f"raise {account} monthly budget from ${fmt_usd(current)} to ${fmt_usd(stored)} USD")
        if stored is None:
            cur_map.pop(account, None)
        else:
            cur_map[account] = stored
        return cur_map

    config.update("budget.accounts", _apply, by=by, loosen=(by == "owner"))
    return None if stored is None else float(stored)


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


def _account_from_windows(windows, t):
    """Return the account whose [start, end] run window contains event timestamp t, or None."""
    if not isinstance(windows, list):
        return None
    for w in reversed(windows):
        if not isinstance(w, dict):
            continue
        start, end = w.get("start"), w.get("end")
        if start is not None and t >= start and (end is None or t <= end):
            return w.get("account")
    return None


def mtd_spend(now=None, products=None, projects=None, accounts=None, events=None, session_to_thread=None):
    """Month-to-date USD spend summary across products and worker accounts for the current UTC month."""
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
    if accounts is None:
        acct_ids = set()
        try:
            from . import quota
            acct_ids.update(r["id"] for r in quota.accounts(now=now))
        except Exception as e:
            warns.append(f"accounts unreadable: {e or type(e).__name__}")
        try:
            acct_ids.update(configured_account_budgets())
        except Exception as e:
            warns.append(f"account budgets unreadable: {e or type(e).__name__}")
        accounts = sorted(acct_ids)

    if events is None:
        try:
            events, _ = tokens.load_events(start_ts, warnings=warns, now=now)
        except Exception as e:
            warns.append(f"token telemetry unreadable: {e or type(e).__name__}")
            events = []

    if session_to_thread is None:
        session_to_thread = _session_attribution(products, projects, warnings=warns)

    proj_product = {p["id"]: p.get("product") for p in projects}
    prod_totals = {k: 0.0 for k in products}
    acct_totals = {k: 0.0 for k in accounts}
    prod_unattributed = 0.0
    acct_unattributed = 0.0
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
        if prod in prod_totals:
            prod_totals[prod] += float(cost)
        else:
            prod_unattributed += float(cost)
        acct = e.get("account")
        if not acct and isinstance(tinfo, dict):
            acct = tinfo.get("account") or _account_from_windows(tinfo.get("accountWindows"), t)
        if isinstance(acct, str) and acct.strip():
            acct = acct.strip()
            acct_totals[acct] = acct_totals.get(acct, 0.0) + float(cost)
        else:
            acct_unattributed += float(cost)
    return {
        "byProduct": {k: round(v, 2) for k, v in prod_totals.items()},
        "byAccount": {k: round(v, 2) for k, v in acct_totals.items()},
        "unattributedUsd": round(prod_unattributed, 2),
        "accountUnattributedUsd": round(acct_unattributed, 2),
        "warnings": warns,
    }


def mtd_spend_by_product(now=None, products=None, projects=None, events=None, session_to_thread=None):
    """Month-to-date USD spend summary: {byProduct, byAccount, unattributedUsd, accountUnattributedUsd, warnings}."""
    return mtd_spend(
        now=now, products=products, projects=projects,
        events=events, session_to_thread=session_to_thread,
    )


def mtd_spend_by_account(now=None, accounts=None, events=None, session_to_thread=None):
    """Month-to-date USD spend summary by worker account: {byAccount, unattributedUsd, warnings}."""
    res = mtd_spend(
        now=now, accounts=accounts,
        events=events, session_to_thread=session_to_thread,
    )
    return {
        "byAccount": res["byAccount"],
        "unattributedUsd": res["accountUnattributedUsd"],
        "warnings": res["warnings"],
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


def status_accounts(now=None, accounts=None, events=None, session_to_thread=None,
                    skip_spend_if_unconfigured=False, meta=None):
    """Per-account monthly budget status rows for CLI, quota routing, supervisor, and Spend UI."""
    from . import quota
    now = _now_utc(now)
    month, _, _ = month_bounds(now)
    warns = []
    if accounts is None:
        try:
            acct_rows = quota.accounts(now=now)
        except Exception as e:
            warns.append(f"accounts unreadable: {e or type(e).__name__}")
            acct_rows = []
    else:
        acct_rows = list(accounts)
    known_map = {r["id"]: r for r in acct_rows if isinstance(r, dict) and r.get("id")}
    configured = configured_account_budgets()
    if skip_spend_if_unconfigured and not configured:
        if meta is not None:
            meta.update({"unattributedUsd": 0.0, "warnings": warns})
        return []
    all_ids = list(known_map.keys()) + [aid for aid in sorted(configured) if aid not in known_map]
    spend = mtd_spend_by_account(
        now=now, accounts=all_ids, events=events, session_to_thread=session_to_thread,
    )
    all_warns = list(dict.fromkeys([*warns, *(spend.get("warnings") or [])]))
    if meta is not None:
        meta.update({"unattributedUsd": spend["unattributedUsd"], "warnings": all_warns})
    spent = spend["byAccount"]
    rows = []
    for aid in all_ids:
        info = known_map.get(aid) or {}
        limit = configured.get(aid)
        mtd = spent.get(aid, 0.0)
        pct, st = _row_status(limit, mtd)
        rows.append({
            "account": aid,
            "name": info.get("name") or (quota.FREE_NAME if aid == quota.FREE_ID else aid),
            "driver": info.get("driver"),
            "month": month,
            "monthlyUsd": limit,
            "mtdUsd": mtd,
            "mtdEur": round(mtd * tokens.EUR_USD_RATE, 2),
            "pct": pct,
            "status": st,
        })
    return rows


def _check_budget_item(id_field, target, limit, month, spent_map, spend_result, map_key, unattr_key, loader):
    """Shared budget check implementation for one product or one worker account."""
    if limit is None:
        return {
            id_field: target,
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
    if spend_result is not None and map_key in spend_result:
        spent_map = spend_result.get(map_key) or {}
        warns = list(spend_result.get("warnings") or [])
        unattr = float(spend_result.get(unattr_key) or 0.0)
    elif spent_map is None:
        spend = loader()
        spent_map = spend[map_key]
        warns = list(spend["warnings"])
        unattr = float(spend.get("unattributedUsd") or 0.0)
    else:
        warns, unattr = [], 0.0
    mtd = float(spent_map.get(target, 0.0))
    pct, st = _row_status(limit, mtd)
    return {
        id_field: target,
        "month": month,
        "monthlyUsd": limit,
        "mtdUsd": mtd,
        "pct": pct,
        "status": st,
        "warn": pct >= WARN_PCT,
        "over": pct >= CAP_PCT,
        "warnings": warns,
        "unattributedUsd": unattr,
    }


def check_product(product, now=None, spent_map=None, spend_result=None):
    """Budget check for one product: {product, month, monthlyUsd, mtdUsd, pct, status, warn, over, warnings, unattributedUsd}."""
    now = _now_utc(now)
    month, _, _ = month_bounds(now)
    return _check_budget_item(
        "product", product, get_monthly(product), month,
        spent_map, spend_result, "byProduct", "unattributedUsd",
        lambda: mtd_spend_by_product(now=now),
    )


def check_account(account, now=None, spent_map=None, spend_result=None):
    """Budget check for one worker account: {account, month, monthlyUsd, mtdUsd, pct, status, warn, over, warnings, unattributedUsd}."""
    now = _now_utc(now)
    month, _, _ = month_bounds(now)
    return _check_budget_item(
        "account", account, get_account_monthly(account), month,
        spent_map, spend_result, "byAccount", "accountUnattributedUsd" if (spend_result and "accountUnattributedUsd" in spend_result) else "unattributedUsd",
        lambda: mtd_spend_by_account(now=now),
    )


def check_accounts(now=None, accounts=None, spend_result=None, private=False):
    """Aggregate budget check across worker accounts: {allOver, overAccounts, checks, warnings, unattributedUsd}."""
    now = _now_utc(now)
    configured = configured_account_budgets()
    if not configured:
        return {"allOver": False, "overAccounts": {}, "checks": [], "warnings": [], "unattributedUsd": 0.0}
    warns = []
    if accounts is None:
        try:
            from . import quota
            worker_ids = [r["id"] for r in quota.accounts(now=now)]
            # Include FREE_ID when quota.board would route to it so allOver stays false while free route is open.
            # Note: products/projects config does not record repo visibility, so automated dispatch callers
            # pass private=False; private-repo dispatches only exclude FREE_ID when private=True is supplied.
            if quota.free_route_usable(now=now, private=private) and quota.FREE_ID not in worker_ids:
                worker_ids.append(quota.FREE_ID)
        except Exception as e:
            warns.append(f"accounts unreadable: {e or type(e).__name__}")
            return {"allOver": False, "overAccounts": {}, "checks": [], "warnings": warns, "unattributedUsd": 0.0}
    else:
        worker_ids = [r["id"] if isinstance(r, dict) else r for r in accounts]

    if spend_result is not None and "byAccount" in spend_result:
        sr = spend_result
    else:
        sr = mtd_spend_by_account(now=now, accounts=list(dict.fromkeys([*worker_ids, *configured])))

    warns.extend(sr.get("warnings") or [])
    unattr = float(sr.get("accountUnattributedUsd", sr.get("unattributedUsd", 0.0)) or 0.0)
    spent_map = sr.get("byAccount") or {}
    checks = [
        check_account(aid, now=now, spent_map=spent_map)
        for aid in dict.fromkeys([*worker_ids, *configured])
    ]
    over_accounts = {c["account"]: c for c in checks if c["over"]}
    # Only count accounts known now (stale configured caps for absent accounts never make allOver true)
    all_over = bool(worker_ids) and all(aid in over_accounts for aid in worker_ids)
    return {
        "allOver": all_over,
        "overAccounts": over_accounts,
        "checks": checks,
        "warnings": list(dict.fromkeys(warns)),
        "unattributedUsd": unattr,
    }


def accounts_block_reason(now=None, spend_result=None, warnings=None, private=False):
    """Return accounts_cap_message() when configured account budgets exist and every open worker route is over cap."""
    try:
        if not configured_account_budgets():
            return None
        st = check_accounts(now=now, spend_result=spend_result, private=private)
        for w in st.get("warnings") or []:
            if warnings is not None:
                if w not in warnings:
                    warnings.append(w)
            else:
                sys.stderr.write(f"warning: {w}\n")
        if st.get("allOver"):
            return accounts_cap_message()
    except Exception as e:
        msg = f"account budget check failed: {e or type(e).__name__}"
        if warnings is not None:
            warnings.append(msg)
        else:
            sys.stderr.write(f"warning: {msg}\n")
    return None


def warn_message(product, pct, monthly_usd):
    """80% warning finding title: '<target> at <N>% of its <limit> USD budget'."""
    return f"{product} at {round(pct)}% of its {fmt_usd(monthly_usd)} USD budget"


def cap_message(product):
    """100% dispatch cap error: what happened and what the owner can do."""
    return f"{product} has used its monthly budget. Raise it with {OWNER_CONTROL} or wait for next month."


def accounts_cap_message():
    """100% dispatch cap error when every worker account is over its monthly budget."""
    return "every worker account reached its monthly budget: raise one or wait for next month"
