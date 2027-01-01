"""Composio access through Composio Connect MCP (standard library only).

Auth: the owner's consumer key (`ck_…`) in secret `composio-consumer-key`, sent as the
`x-consumer-api-key` header to https://connect.composio.dev/mcp. Tools run through the
COMPOSIO_MULTI_EXECUTE_TOOL meta-tool. Only the owner's own Composio account is used.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from . import secrets
from .db import GtmError

URL = "https://connect.composio.dev/mcp"
TIMEOUT = 120
PROTOCOL = "2025-06-18"
_lock = threading.Lock()
_session = {"id": None}


def mode() -> str:
    return "mcp" if secrets.get("composio-consumer-key") else "none"


def _key() -> str:
    k = secrets.get("composio-consumer-key")
    if not k:
        raise GtmError("Composio isn't connected: run `gtm composio key` and paste your consumer key "
                       "(Composio → For You → Sessions & API Key)", 409)
    return k


def _post(body: dict, session_id: str | None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "x-consumer-api-key": _key(), "User-Agent": "monkeygtm"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            sid = r.headers.get("Mcp-Session-Id") or session_id
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read()[:200].decode("utf-8", "replace")
        if e.code in (401, 403):
            raise GtmError("Composio refused the consumer key (revoked or regenerated?): set it again with "
                           "`gtm composio key`", 401)
        raise GtmError(f"Composio HTTP {e.code}: {detail}", 502)
    except (urllib.error.URLError, TimeoutError) as e:
        raise GtmError(f"couldn't reach Composio: {getattr(e, 'reason', e)}", 502)
    if "id" not in body:
        return None, sid
    for line in raw.splitlines():  # streamable HTTP answers as SSE or plain JSON
        if line.startswith("data:"):
            return json.loads(line[5:]), sid
    return (json.loads(raw) if raw.strip() else {}), sid


def _rpc(method: str, params: dict) -> dict:
    with _lock:
        for attempt in (1, 2):
            if not _session["id"]:
                _, sid = _post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "gtmonkey", "version": "1"}}}, None)
                _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
                _session["id"] = sid
            try:
                res, _ = _post({"jsonrpc": "2.0", "id": 2, "method": method, "params": params}, _session["id"])
            except GtmError as e:
                if attempt == 1 and "HTTP 4" in str(e):  # expired session: start a new one once
                    _session["id"] = None
                    continue
                raise
            if "error" in res:
                raise GtmError(f"Composio MCP error: {res['error'].get('message', res['error'])}", 502)
            return res.get("result", {})
    return {}


def _call_meta(name: str, arguments: dict) -> dict:
    result = _rpc("tools/call", {"name": name, "arguments": arguments})
    text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        raise GtmError(f"unexpected Composio answer: {text[:200]}", 502)
    if (result.get("isError") or not out.get("successful", True)) and not (out.get("data") or {}).get("results"):
        raise GtmError(f"{name} failed: {out.get('error') or text[:200]}", 502)  # per-tool errors are reported by execute()
    return out.get("data") or {}


def search(use_case: str) -> dict:
    """Which Composio tools could do this, whether we're connected, and the known pitfalls (read-only)."""
    data = _call_meta("COMPOSIO_SEARCH_TOOLS", {"queries": [{"use_case": use_case}]})
    r = (data.get("results") or [{}])[0]
    schemas = data.get("tool_schemas") or {}
    conn = {c.get("toolkit"): bool(c.get("has_active_connection")) for c in data.get("toolkit_connection_statuses") or []}
    return {"useCase": use_case, "primary": r.get("primary_tool_slugs") or [], "related": r.get("related_tool_slugs") or [],
            "connected": conn, "plan": r.get("recommended_plan_steps") or [], "pitfalls": r.get("known_pitfalls") or [],
            "notes": {s: (schemas.get(s) or {}).get("description", "")[:300] for s in r.get("primary_tool_slugs") or []}}


def execute(tool_slug: str, arguments: dict, account: str = "",
            thought: str = "Read-only metrics fetch for the MonkeyGTM growth dashboard") -> dict:
    """Run one Composio tool and return its `data`. Raises GtmError when the tool reports failure."""
    item = {"tool_slug": tool_slug, "arguments": arguments}
    if account:
        item["account"] = account
    data = _call_meta("COMPOSIO_MULTI_EXECUTE_TOOL", {
        "tools": [item], "sync_response_to_workbench": False,
        "thought": thought})
    results = data.get("results") or []
    if not results:
        raise GtmError(f"{tool_slug}: no result from Composio", 502)
    resp = results[0].get("response") or results[0]
    if not resp.get("successful", False):
        err = resp.get("error") or results[0].get("error")
        raise GtmError(f"{tool_slug} failed: {str(err)[:300] if err else 'unknown error'}", 502)
    if "data" not in resp and "data_preview" in resp:
        # Composio sends only a cut-down preview when the payload is big (~40 KB+): never treat it as empty.
        raise GtmError(f"{tool_slug}: response too large, Composio sent only a preview; "
                       "ask for fewer rows a call and page (GA4: limit 100 + offset)", 502)
    return resp.get("data") or {}


def connections(toolkits: list[str]) -> dict:
    """Status per toolkit, read-only: {toolkit: {status, accounts:[{id, info}]}}."""
    data = _call_meta("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": t, "action": "list"} for t in toolkits]})
    out = {}
    for tk, r in (data.get("results") or {}).items():
        accs = []
        for a in r.get("accounts") or []:
            info = a.get("user_info") or {}
            label = info.get("name") or info.get("email") or ", ".join(
                s.get("siteUrl", "") for s in info.get("siteEntry", [])[:6]) or ""
            accs.append({"id": a.get("id", ""), "status": a.get("status", ""), "default": a.get("is_default", False),
                         "info": label})
        out[tk] = {"status": r.get("status", ""), "accounts": accs}
    return out
