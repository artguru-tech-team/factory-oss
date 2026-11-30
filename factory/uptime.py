"""Uptime Kuma webhook receiver and status-page reader."""
import json
import os
import urllib.parse
import urllib.request

from . import config, store

ALERTS_REL = "uptime.jsonl"
DOWN_OPTIONS = [
    ["a", "Restart the app on its server"],
    ["b", "Roll back to the previous release"],
    ["c", "Ignore: false alarm"],
]
TIMEOUT = 5
MAX_MSG = 2000  # Kuma's message, as kept in the inbox and the log
MAX_READ = 2 << 20  # bytes read from one status-page response


def _read_capped(resp):
    body = resp.read(MAX_READ + 1)
    if len(body) > MAX_READ:
        raise ValueError(f"status page larger than {MAX_READ >> 20} MB")
    return body


def _http_get(url, timeout=TIMEOUT):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return _read_capped(resp)


def _fetch_json(fetch, url):
    res = fetch(url, timeout=TIMEOUT)
    if isinstance(res, dict):
        return res
    if hasattr(res, "read"):
        with res:
            res = _read_capped(res)
    if isinstance(res, (bytes, bytearray)):
        res = res.decode("utf-8")
    if isinstance(res, str):
        return json.loads(res)
    raise ValueError(f"unexpected response type {type(res).__name__}")


def _text(v):
    """A Kuma string field, capped; anything else (null, a number) becomes ""."""
    s = v.strip() if isinstance(v, str) else ""
    return s if len(s) <= MAX_MSG else s[:MAX_MSG] + " [cut]"


def _validate_alert(payload):
    """Check the fields the handler uses: heartbeat.status, monitor.id, monitor.name.
    Other fields are read leniently, so a new Kuma field type never loses a page.
    Returns (clean_fields, error_msg)."""
    if not isinstance(payload, dict):
        return None, "expected a JSON object"
    hb = payload.get("heartbeat")
    mon = payload.get("monitor")
    if not isinstance(hb, dict) or not isinstance(mon, dict):
        return None, "expected 'heartbeat' and 'monitor' objects"
    st = hb.get("status")
    if type(st) is not int or st not in (0, 1, 2, 3):
        return None, "heartbeat.status must be 0, 1, 2, or 3"
    mid = mon.get("id")
    if type(mid) is not int:
        return None, "monitor.id must be an integer"
    mname = mon.get("name")
    if not isinstance(mname, str) or not mname.strip():
        return None, "monitor.name must be a non-empty string"
    return {
        "status": st,
        "id": mid,
        "name": " ".join(mname.split())[:200],
        "msg": _text(hb.get("msg")) or _text(payload.get("msg")),
        "time": _text(hb.get("time"))[:40],
    }, None


def _alert_context(msg_text, time_str):
    """Build (short, context) from Kuma's message and timestamp (at most 3 lines)."""
    lines = [ln.strip() for ln in (msg_text or "").splitlines() if ln.strip()]
    first = lines[0] if lines else "Down"
    short = (f"{first} ({time_str})" if time_str else first)[:120]
    ctx_lines = lines[:2] if time_str else lines[:3]
    if time_str:
        ctx_lines.append(time_str)
    if not ctx_lines:
        ctx_lines = ["Down"]
    return short, "\n".join(ctx_lines[:3])


def _open_item(mid):
    """The open inbox item filed for this monitor, or None. The caller holds store.lock()."""
    return next((it for it in store.inbox().get("items", [])
                 if isinstance(it, dict) and it.get("uptime") == mid), None)


def _log(mid, name, st, msg, item):
    store.append_line(ALERTS_REL, {"at": store.now_iso(), "monitor": mid, "name": name,
                                   "status": st, "msg": msg, "item": item})


def handle_alert(payload):
    """Handle one Uptime Kuma webhook payload. Returns (status_code, body)."""
    if isinstance(payload, dict) and payload.get("heartbeat") is None and "heartbeat" in payload:
        # Kuma's Test button and its certificate-expiry warnings carry no heartbeat: log them, file nothing
        mon = payload.get("monitor") if isinstance(payload.get("monitor"), dict) else {}
        mid = mon.get("id") if type(mon.get("id")) is int else None
        _log(mid, _text(mon.get("name"))[:200], None, _text(payload.get("msg")), None)
        return 200, {"ok": True, "ignored": True}
    fields, err = _validate_alert(payload)
    if err:
        return 400, {"error": err}

    st, mid, mname = fields["status"], fields["id"], fields["name"]
    if st in (2, 3):
        return 200, {"ok": True, "ignored": True, "status": st}

    if st == 1:
        with store.lock():
            existing = _open_item(mid)
            closed_id = store.close_item(existing["id"])["id"] if existing else None
        _log(mid, mname, 1, fields["msg"], closed_id)
        return 200, {"ok": True, "item": closed_id}

    project = config.get("uptime.project")
    project = project.strip() if isinstance(project, str) else ""
    if not project:
        return 503, {"error": "uptime.project is not configured"}
    try:
        hidden = store.why_hidden(store.find_project(project))
    except (store.FactoryError, KeyError, TypeError):  # a malformed project file is no project either
        return 503, {"error": f"uptime.project names no project: {project!r}"}
    if hidden:  # the page would drop its items
        return 503, {"error": f"uptime.project {project!r} is not on the page: {hidden}"}
    thread = config.get("uptime.thread")
    thread = thread.strip() if isinstance(thread, str) and thread.strip() else None

    # read and insert under one lock, so a resolve in between cannot swallow this down
    with store.lock():
        existing = _open_item(mid)
        if existing:
            item_id, body = existing["id"], {"ok": True, "item": existing["id"], "deduped": True}
        else:
            short, context = _alert_context(fields["msg"], fields["time"])
            item_id = store.insert_ask_item(
                project, "urgent", f"Down: {mname}"[:80], short, context, DOWN_OPTIONS,
                "a", "fastest way back up", "uptime", thread, extra={"uptime": mid},
            )["id"]
            body = {"ok": True, "item": item_id}
    _log(mid, mname, 0, fields["msg"], item_id)
    return 200, body


def recent_alerts(n=20):
    """Up to n recent alerts from uptime.jsonl, newest first. Reads only the file's tail
    and skips a torn or foreign line, so one bad write never hides the others."""
    if n <= 0:
        return []
    try:
        with open(store.path(ALERTS_REL), "rb") as f:
            f.seek(0, os.SEEK_END)
            start = max(0, f.tell() - 256 * 1024)
            f.seek(start)
            tail = f.read().decode("utf-8", "replace").split("\n")  # not splitlines: U+2028 may sit in a msg
        if start:
            tail = tail[1:]  # it began mid-line
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(tail):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
            if len(out) == n:
                break
    return out


def status(fetch=None):
    """Fetch group and monitor status from Uptime Kuma's public status-page API."""
    try:
        raw_url = config.get("uptime.url")
        raw_slug = config.get("uptime.status_page")
    except Exception as e:
        return {"configured": True, "error": str(e) or type(e).__name__, "groups": []}

    for key, v in (("uptime.url", raw_url), ("uptime.status_page", raw_slug)):
        if v is not None and not isinstance(v, str):
            return {"configured": True, "error": f"{key} must be a string", "groups": []}
    url = (raw_url or "").strip().rstrip("/")
    slug = (raw_slug or "").strip().strip("/")
    if not url or not slug:
        return {"configured": False, "error": None, "groups": []}
    if not url.startswith(("http://", "https://")):
        return {"configured": True, "error": "uptime.url must start with http:// or https://", "groups": []}

    fetch_fn = fetch or _http_get
    quoted = urllib.parse.quote(slug, safe="")
    try:
        page_doc = _fetch_json(fetch_fn, f"{url}/api/status-page/{quoted}")
        hb_doc = _fetch_json(fetch_fn, f"{url}/api/status-page/heartbeat/{quoted}")
        if not isinstance(page_doc, dict) or not isinstance(hb_doc, dict):
            raise ValueError("status page response must be a JSON object")
        public_groups = page_doc.get("publicGroupList")
        if public_groups is None:
            public_groups = []
        if not isinstance(public_groups, list):
            raise ValueError("publicGroupList must be a list")
        hb_list = hb_doc.get("heartbeatList")
        if hb_list is None:
            hb_list = {}
        if not isinstance(hb_list, dict):
            raise ValueError("heartbeatList must be an object")
        uptime_list = hb_doc.get("uptimeList")
        if uptime_list is None:
            uptime_list = {}
        if not isinstance(uptime_list, dict):
            raise ValueError("uptimeList must be an object")

        groups = []
        for g in public_groups:
            if not isinstance(g, dict):
                continue
            monitors = []
            for m in (g.get("monitorList") or []):
                if not isinstance(m, dict):
                    continue
                mid = m.get("id")
                beats = hb_list.get(str(mid))
                newest = beats[-1] if isinstance(beats, list) and beats and isinstance(beats[-1], dict) else {}
                u24 = uptime_list.get(f"{mid}_24")
                monitors.append({
                    "id": mid,
                    "name": str(m.get("name") or ""),
                    "status": newest.get("status") if newest.get("status") in (0, 1, 2, 3)
                    and type(newest.get("status")) is int else None,
                    "ping": newest.get("ping"),
                    "uptime24": u24 if isinstance(u24, (int, float)) and not isinstance(u24, bool) else None,
                    "msg": newest.get("msg"),
                    "time": newest.get("time"),
                })
            groups.append({"name": str(g.get("name") or ""), "monitors": monitors})
        return {"configured": True, "error": None, "groups": groups}
    except Exception as e:
        return {"configured": True, "error": str(e) or type(e).__name__, "groups": []}
