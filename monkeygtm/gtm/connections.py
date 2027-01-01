"""Connections: every outside account MonkeyGTM uses, its live status, and the owner's actions on it.

Composio accounts (Instagram, Facebook Pages, LinkedIn, Reddit, Gmail, Search Console, GA4, X, TikTok, Threads)
are listed with COMPOSIO_MANAGE_CONNECTIONS (read-only), tested with one harmless read where we have one, and
connected with a Composio sign-in link. Buffer is an API key (secret `buffer-api-key`). Disconnecting is done in
Composio itself (destructive, outside the dashboard), so the page links there instead.
"""
from __future__ import annotations

import json
import re
import time

from . import db, secrets
from .db import GtmError

CONFIG = db.STATE / "connections.json"  # {"use": {"reddit": account_id, "linkedin": account_id, ...}}
CATALOG = [
    {"id": "instagram", "label": "Instagram", "short": "IG", "color": "#d6249f", "uses": ["Posts"],
     "hint": "A Business or Creator account linked to a Facebook Page. One sign-in per account."},
    {"id": "facebook", "label": "Facebook Pages", "short": "FB", "color": "#1877f2", "uses": ["Posts"],
     "hint": "Log in once: every Page you manage becomes available."},
    {"id": "linkedin", "label": "LinkedIn", "short": "in", "color": "#0a66c2", "uses": ["People"],
     "hint": "Reads your profile so pitches sound like you. LinkedIn doesn't let apps search people."},
    {"id": "reddit", "label": "Reddit", "short": "R", "color": "#ff4500", "uses": ["Reddit"],
     "hint": "Posts the replies and posts you approve on the Reddit tab."},
    {"id": "gmail", "label": "Gmail", "short": "M", "color": "#ea4335", "uses": ["Reminder emails"],
     "hint": "The agents' mailbox sends your digest and urgent lines."},
    {"id": "google_search_console", "label": "Search Console", "short": "SC", "color": "#4285f4", "uses": ["Numbers"],
     "hint": "Search clicks, impressions and positions for each site."},
    {"id": "google_analytics", "label": "Google Analytics", "short": "GA", "color": "#f9ab00", "uses": ["Numbers"],
     "hint": "Visits and conversions (GA4)."},
    {"id": "twitter", "label": "X (Twitter)", "short": "X", "color": "#111111", "uses": ["Posts (later)"],
     "hint": "Not used yet: X posts go through Buffer."},
    {"id": "tiktok", "label": "TikTok", "short": "TT", "color": "#111111", "uses": ["Posts (later)"],
     "hint": "Not used yet: TikTok posts go through Buffer."},
]
_cache: dict = {"at": 0.0, "data": None}
TTL = 120


def _read() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def use(feature: str) -> str:
    """The account id the owner picked for a feature (reddit, linkedin), or ''."""
    return (_read().get("use") or {}).get(feature, "")


def set_use(feature: str, account: str) -> dict:
    if feature not in ("reddit", "linkedin"):
        raise GtmError("only Reddit and LinkedIn have an account choice")
    raw = _read()
    raw.setdefault("use", {})[feature] = account
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    if feature == "reddit":
        from . import reddit
        acc = next((a for t in status(force=False)["toolkits"] if t["id"] == "reddit" for a in t["accounts"]
                    if a["id"] == account), None)
        reddit.set_config(account=account, **({"username": acc["name"]} if acc and acc.get("name") else {}))
    _cache["data"] = None
    return status(force=False)


def status(force: bool = False) -> dict:
    """Live state of every connection. Cached 2 minutes; `force` re-asks Composio."""
    if not force and _cache["data"] and time.monotonic() - _cache["at"] < TTL:
        return _cache["data"]
    out = {"composio": {"ok": bool(secrets.get("composio-consumer-key")), "error": ""}, "toolkits": [],
           "buffer": {"ok": bool(secrets.get("buffer-api-key")), "channels": None, "error": ""}, "checkedAt": db.now()}
    res = {}
    if out["composio"]["ok"]:
        try:
            from . import composio
            res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {
                "toolkits": [{"name": t["id"], "action": "list"} for t in CATALOG]}).get("results") or {}
        except GtmError as e:
            out["composio"].update(ok=False, error=str(e))
    picked = _read().get("use") or {}
    for t in CATALOG:
        r = res.get(t["id"]) or {}
        accs = []
        for a in r.get("accounts") or []:
            u = a.get("user_info") or {}
            st = str(a.get("status", "")).lower()
            accs.append({"id": a.get("id", ""), "status": st, "alias": a.get("alias") or "",
                         "name": u.get("username") or a.get("alias") or u.get("name") or "",
                         "fullName": u.get("name") or "", "default": bool(a.get("is_default")),
                         "createdAt": a.get("created_at") or ""})
        live = [a for a in accs if a["status"] == "active"]
        state = "connected" if live else ("broken" if accs else "missing")
        out["toolkits"].append({**t, "state": state, "accounts": accs, "picked": picked.get(t["id"], ""),
                                "pending": r.get("status") == "initiated" and not accs})
    if out["buffer"]["ok"]:
        try:
            from . import posts
            out["buffer"]["channels"] = [{"id": c["id"], "name": c.get("displayName") or c.get("name"),
                                          "service": c.get("service"), "off": bool(c.get("isDisconnected"))}
                                         for c in posts.buffer_channels()]
        except GtmError as e:
            out["buffer"]["error"] = str(e)
    _cache.update(at=time.monotonic(), data=out)
    return out


def connect(toolkit: str) -> dict:
    """A Composio sign-in link for a new account (opens in the owner's browser)."""
    if toolkit not in {t["id"] for t in CATALOG}:
        raise GtmError(f"unknown connection {toolkit}", 404)
    from . import composio
    res = composio._call_meta("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": toolkit, "action": "add"}]})
    r = (res.get("results") or {}).get(toolkit) or {}
    url = r.get("redirect_url") or r.get("redirectUrl") or ""
    if not url:
        m = re.search(r'https://[^"\s]+', json.dumps(r))
        url = m[0] if m else ""
    if not url:
        raise GtmError(f"Composio gave no sign-in link: {json.dumps(r)[:200]}", 502)
    _cache["data"] = None
    return {"url": url}


def _rate_limited(d) -> bool:
    return isinstance(d, dict) and (d.get("status_code") == 429 or "429" in str(d.get("http_error", "")))


def test(toolkit: str, account: str) -> dict:
    """One harmless read with that account, to prove it works. Never writes."""
    from . import composio
    acc = next((a for t in status()["toolkits"] if t["id"] == toolkit for a in t["accounts"] if a["id"] == account), None)
    if not acc:
        raise GtmError("unknown account", 404)
    why = "Read-only connection test from the MonkeyGTM Connections page"
    try:
        if toolkit == "linkedin":
            d = composio.execute("LINKEDIN_GET_MY_INFO", {}, account=account, thought=why)
            first = ((d.get("firstName") or {}).get("localized") or {})
            last = ((d.get("lastName") or {}).get("localized") or {})
            head = ((d.get("headline") or {}).get("localized") or {})
            name = " ".join(x for x in (next(iter(first.values()), ""), next(iter(last.values()), "")) if x)
            return {"ok": True, "text": f"{name}: {next(iter(head.values()), '')}".strip(": ")}
        if toolkit == "reddit":
            d = composio.execute("REDDIT_GET_REDDIT_USER_ABOUT", {"username": acc["name"] or acc["alias"]}, account=account, thought=why)
            if _rate_limited(d):
                return {"ok": False, "limited": True, "text": "Connected, but Reddit is rate-limiting it right now (HTTP 429). "
                        "Posting may fail until it clears; try again later."}
            u = d.get("data") if isinstance(d.get("data"), dict) else d
            return {"ok": True, "text": f"u/{u.get('name', acc['name'])} · {u.get('link_karma', '?')} post karma · "
                                        f"{u.get('comment_karma', '?')} comment karma"}
        if toolkit == "facebook":
            d = composio.execute("FACEBOOK_LIST_MANAGED_PAGES", {}, account=account, thought=why)
            pages = d.get("data") if isinstance(d, dict) else d
            return {"ok": True, "text": f"{len(pages or [])} Pages: " + ", ".join(p.get("name", "") for p in (pages or [])[:6])}
    except GtmError as e:
        return {"ok": False, "text": str(e)[:300]}
    return {"ok": acc["status"] == "active", "text": f"Status: {acc['status']} (no read test for {toolkit})"}
