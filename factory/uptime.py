"""Uptime Kuma webhook receiver and status-page reader."""
import json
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


def _http_get(url, timeout=TIMEOUT):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read()


def _fetch_json(fetch, url):
    res = fetch(url, timeout=TIMEOUT)
    if isinstance(res, dict):
        return res
    if hasattr(res, "read"):
        with res:
            res = res.read()
    if isinstance(res, (bytes, bytearray)):
        res = res.decode("utf-8")
    if isinstance(res, str):
        return json.loads(res)
    raise ValueError(f"unexpected response type {type(res).__name__}")


def _validate_alert(payload):
    """Validate an Uptime Kuma webhook dict. Returns (clean_fields, error_msg)."""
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
    for field, val in (
        ("heartbeat.msg", hb.get("msg")),
        ("heartbeat.time", hb.get("time")),
        ("monitor.url", mon.get("url")),
        ("msg", payload.get("msg")),
    ):
        if val is not None and not isinstance(val, str):
            return None, f"{field} must be a string"
    ping = hb.get("ping")
    if ping is not None and (isinstance(ping, bool) or not isinstance(ping, (int, float))):
        return None, "heartbeat.ping must be a number or null"
    msg_text = (hb.get("msg") or "").strip() or (payload.get("msg") or "").strip()
    return {
        "status": st,
        "id": mid,
        "name": " ".join(mname.split()),
        "msg": msg_text,
        "time": (hb.get("time") or "").strip(),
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


def handle_alert(payload):
    """Handle one Uptime Kuma webhook payload. Returns (status_code, body)."""
    if isinstance(payload, dict) and {"heartbeat", "monitor"} <= payload.keys() \
            and payload["heartbeat"] is None and payload["monitor"] is None:
        return 200, {"ok": True, "ignored": True}  # Kuma's "Test" button sends no heartbeat or monitor
    fields, err = _validate_alert(payload)
    if err:
        return 400, {"error": err}

    st = fields["status"]
    if st in (2, 3):
        return 200, {"ok": True, "ignored": True, "status": st}

    mid = fields["id"]
    mname = fields["name"]

    if st == 0:
        project = config.get("uptime.project")
        if not isinstance(project, str) or not project.strip():
            return 503, {"error": "uptime.project is not configured"}
        project = project.strip()
        thread = config.get("uptime.thread")
        thread = thread.strip() if isinstance(thread, str) and thread.strip() else None

        with store.lock("uptime.lock"):
            box = store.inbox()
            existing = next(
                (it for it in box.get("items", []) if isinstance(it, dict) and it.get("uptime") == mid),
                None,
            )
            if existing:
                item_id = existing["id"]
                body = {"ok": True, "item": item_id, "deduped": True}
            else:
                title = f"Down: {mname}"[:80]
                short, context = _alert_context(fields["msg"], fields["time"])
                item = store.add_ask_item(
                    project, "urgent", title, short, context, DOWN_OPTIONS,
                    "a", "fastest way back up", "uptime", thread, extra={"uptime": mid},
                )
                item_id = item["id"]
                body = {"ok": True, "item": item_id}
            store.append_line(ALERTS_REL, {
                "at": store.now_iso(),
                "monitor": mid,
                "name": mname,
                "status": 0,
                "msg": fields["msg"],
                "item": item_id,
            })
        return 200, body

    # st == 1 (up)
    with store.lock("uptime.lock"):
        with store.lock():
            box = store.inbox()
            existing = next(
                (it for it in box.get("items", []) if isinstance(it, dict) and it.get("uptime") == mid),
                None,
            )
            closed_id = store.close_item(existing["id"])["id"] if existing else None
        store.append_line(ALERTS_REL, {
            "at": store.now_iso(),
            "monitor": mid,
            "name": mname,
            "status": 1,
            "msg": fields["msg"],
            "item": closed_id,
        })
    return 200, {"ok": True, "item": closed_id}


def recent_alerts(n=20):
    """Return up to n recent alerts from uptime.jsonl, newest first."""
    if n <= 0:
        return []
    rows = store.read_lines(ALERTS_REL)
    return list(reversed(rows))[:n]


def status(fetch=None):
    """Fetch group and monitor status from Uptime Kuma's public status-page API."""
    try:
        raw_url = config.get("uptime.url")
        raw_slug = config.get("uptime.status_page")
    except Exception as e:
        return {"configured": True, "error": str(e) or type(e).__name__, "groups": []}

    url = raw_url.strip().rstrip("/") if isinstance(raw_url, str) else ""
    slug = raw_slug.strip().strip("/") if isinstance(raw_slug, str) else ""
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
                    "status": newest.get("status"),
                    "ping": newest.get("ping"),
                    "uptime24": u24 if isinstance(u24, (int, float)) and not isinstance(u24, bool) else None,
                    "msg": newest.get("msg"),
                    "time": newest.get("time"),
                })
            groups.append({"name": str(g.get("name") or ""), "monitors": monitors})
        return {"configured": True, "error": None, "groups": groups}
    except Exception as e:
        return {"configured": True, "error": str(e) or type(e).__name__, "groups": []}
