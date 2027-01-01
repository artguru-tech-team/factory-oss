"""Local dashboard server (127.0.0.1 only). API contract: docs/api.md.

Guards against other websites driving it: the Host must be local; writes need a JSON
body, the X-GTM header (forces a CORS preflight we never approve) and, if present,
a local Origin.
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import composio, db, flow, growth, notify, scheduler, secrets, team, trigger
from .db import GtmError

WEB = Path(__file__).resolve().parent / "web"


def web_version() -> str:
    """Newest change time of the dashboard's own files (not vendor): the app reloads when it moves."""
    try:
        return str(int(max(p.stat().st_mtime for p in WEB.rglob("*") if p.is_file() and "vendor" not in p.parts)))
    except ValueError:
        return "0"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".webp": "image/webp", ".mp4": "video/mp4",
         ".ico": "image/x-icon", ".woff2": "font/woff2", ".json": "application/json"}


BRAND_TYPES = {**TYPES, ".ttf": "font/ttf", ".otf": "font/otf", ".woff": "font/woff"}


def _host_ok(value: str | None) -> bool:
    if not value:
        return False
    host = value.split("]")[0] + "]" if value.startswith("[") else value.rsplit(":", 1)[0]
    return host in LOCAL_HOSTS


def _origin_ok(value: str | None) -> bool:
    if value is None:
        return True
    for prefix in ("http://", "https://"):
        if value.startswith(prefix):
            return _host_ok(value[len(prefix):])
    return False


def _reddit_to_review() -> int:
    from . import reddit
    try:
        return sum(1 for i in reddit.items(status="suggested"))
    except Exception:
        return 0


def _crm_to_review() -> int:
    from . import crm
    try:
        s = crm.summary()
        return s["toReview"] + s["due"]
    except Exception:
        return 0


def _posts_to_score() -> int:
    from . import posts
    try:
        return sum(1 for p in posts.posts(limit=200) if not p["score"] and p["status"] not in ("rejected", "failed"))
    except Exception:
        return 0


def _chaser_status():
    from . import chaser
    try:
        return chaser.status()
    except Exception:  # never break the dashboard over the Chaser
        return None


def _get_routes(path: str, q: dict):
    one = lambda k, d=None: q.get(k, [d])[0]
    if path == "/api/bootstrap":
        sched = scheduler.status()
        board = flow.Board()
        return {**db.bootstrap(), "webVersion": web_version(), "webhookConfigured": trigger.can_run(), "runVia": trigger.via(),
                "composioConfigured": composio.mode() != "none",
                "control": sched["control"], "team": team.roster(), "steps": team.steps(60), "messages": team.messages(80),
                "alerts": team.alerts(limit=30), "learningsCount": len(team.learnings()),
                "schedule": {"enabled": sched["config"]["enabled"], "wake": sched["config"]["wake_on_reply"],
                             "daily": sched["config"]["daily"], "weekly": sched["config"]["weekly"],
                             "watch": sched["config"]["watch"], "workEvery": sched["config"]["work_every_hours"],
                             "active": sched["config"]["active_hours"], "pendingWake": sched["wake"],
                             "workTimes": sched["config"]["work_times"], "autopilot": sched["config"]["autopilot"],
                             "chain": sched["config"]["chain"], "maxRuns": sched["config"]["max_work_runs"],
                             "lastSlot": sched["state"].get("work_slot")},
                "email": notify.status(), "plan": team.plan(), "chaser": _chaser_status(),
                # the owner's list, ranked: the first one is "start here" (gtm/flow.py)
                "focus": [{k: i[k] for k in ("uid", "key", "why", "unblocks", "waitsOn", "min", "urgent")}
                          for i in flow.owner_items(board)],
                "parked": flow.parked(board),
                "ideas": flow.ideas(), "health": sched["health"], "backup": sched["backup"], "budget": sched.get("budget"),
                "reverts": [a for a in db.activity(200) if a["action"] == "reverted"][:20],
                "outages": [a for a in db.activity(300) if a["action"] == "outage"][:10],
                "notes": [a for a in db.activity(300) if a["action"] in ("down", "auto", "stopped", "paused")][:30],
                "postsToScore": _posts_to_score(), "crmToReview": _crm_to_review(), "redditToReview": _reddit_to_review()}
    if path == "/api/posts":
        from . import posts
        return posts.summary()
    if path == "/api/budget":
        from . import budget
        return budget.status()
    if path == "/api/learnings":
        return team.learnings(one("productId") or None)
    if path == "/api/toolbox":
        from . import toolbox
        return toolbox.summary(force=one("refresh") == "1")
    if path == "/api/connections":
        from . import connections
        return connections.status(force=one("refresh") == "1")
    if path == "/api/reddit":
        from . import reddit
        return reddit.summary()
    if path == "/api/crm":
        from . import crm
        return crm.summary()
    if (m := re.fullmatch(r"/api/crm/leads/([A-Za-z0-9-]+)", path)):
        from . import crm
        return crm.lead(m[1])
    if path == "/api/channels/available":
        from . import posts
        return posts.available()
    if (m := re.fullmatch(r"/api/products/([a-z0-9-]+)/brand", path)):
        from . import products
        return products.brand(m[1])
    if path == "/api/products/setup":
        from . import products
        return products.setup_all()
    if path == "/api/overview":
        return growth.overview(int(one("days", 30) or 30))
    if path == "/api/analytics":
        return growth.analytics(one("productId") or None, int(one("days", 30) or 30))
    if path == "/api/sources":
        return {"sources": growth.sources(one("productId") or None), "types": growth.connectors.public_types()}
    if path == "/api/activity":
        return db.activity(limit=int(one("limit", 100) or 100), entity_type=one("entityType"),
                           entity_id=one("entityId"), product_id=one("productId"))
    if path == "/api/comments":
        return db.comments(one("entityType", ""), one("entityId", ""))
    if m := re.fullmatch(r"/api/projects/(\d+)/metrics", path):
        return db.metrics(m[1])
    raise GtmError("not found", 404)


def _reddit_routes(method: str, path: str, b: dict):
    from . import reddit
    if method == "POST" and path == "/api/reddit/settings":
        return reddit.set_config(username=b.get("username"), per_day=b.get("perDay"), gap_minutes=b.get("gapMinutes"),
                                 **({"enabled": b["enabled"]} if isinstance(b.get("enabled"), bool) else {}))
    if method == "POST" and (m := re.fullmatch(r"/api/reddit/products/([a-z0-9-]+)", path)):
        return reddit.set_product(m[1], on=b.get("on") if isinstance(b.get("on"), bool) else None, target=b.get("target"),
                                  subreddits=b.get("subreddits"), keywords=b.get("keywords"), brief=b.get("brief"))
    if method == "POST" and path == "/api/reddit/run":
        return trigger.trigger("reddit", actor="owner")
    if method == "POST" and path == "/api/reddit/refresh":
        return {"updated": reddit.refresh()}
    if method == "POST" and (m := re.fullmatch(r"/api/reddit/items/([A-Za-z0-9-]+)/(approve|skip|edit|manual)", path)):
        ref, act = m[1], m[2]
        if act == "approve":
            return reddit.approve(ref, str(b.get("note") or ""))
        if act == "skip":
            return reddit.skip(ref, str(b.get("note") or ""))
        if act == "manual":
            return reddit.posted_by_hand(ref, str(b.get("url") or ""))
        return reddit.edit(ref, actor="owner", title=b.get("title"), body=b.get("body"))
    return None


def _crm_routes(method: str, path: str, b: dict):
    from . import crm
    if method == "POST" and path == "/api/crm/settings":
        return crm.set_config(**{k: b[k] for k in ("enabled",) if isinstance(b.get(k), bool)},
                              **({"follow_days": int(b["followDays"])} if b.get("followDays") else {}))
    if method == "POST" and (m := re.fullmatch(r"/api/crm/products/([a-z0-9-]+)", path)):
        cfg = crm.set_product(m[1], on=b.get("on") if isinstance(b.get("on"), bool) else None, target=b.get("target"),
                              kinds=b.get("kinds"), brief=b.get("brief"))
        return cfg
    if method == "POST" and path == "/api/crm/run":
        return trigger.trigger("prospects", actor="owner")
    if method == "POST" and (m := re.fullmatch(r"/api/crm/leads/([A-Za-z0-9-]+)/(move|note|message|edit)", path)):
        ref, act = m[1], m[2]
        if act == "move":
            return crm.move(ref, str(b.get("action") or ""), str(b.get("note") or ""), actor="owner", due=b.get("due") or None)
        if act == "note":
            return crm.note(ref, str(b.get("body") or ""), actor="owner")
        if act == "message":
            return crm.update(ref, actor="owner", message=str(b.get("message") or ""))
        return crm.update(ref, actor="owner", **{k: b.get(k) for k in ("kind", "fit", "nextStep", "nextDue")})
    if method == "POST" and (m := re.fullmatch(r"/api/crm/people/(\d+)/remove", path)):
        return crm.remove_person(m[1])
    return None


def _posts_routes(method: str, path: str, b: dict):
    from . import posts
    if method == "POST" and path == "/api/posts/settings":
        return posts.set_config(enabled=b.get("enabled") if isinstance(b.get("enabled"), bool) else None,
                                per_run=int(b["perRun"]) if b.get("perRun") else None,
                                every_hours=float(b["everyHours"]) if b.get("everyHours") else None,
                                daily=b.get("daily") if isinstance(b.get("daily"), dict) else None,
                                idle_daily=b.get("idleDaily") if isinstance(b.get("idleDaily"), dict) else None,
                                day_start=str(b["dayStart"]) if b.get("dayStart") else None,
                                day_end=str(b["dayEnd"]) if b.get("dayEnd") else None)
    if method == "POST" and (m := re.fullmatch(r"/api/posts/products/([a-z0-9-]+)", path)):
        return posts.set_product(m[1], on=b.get("on") if isinstance(b.get("on"), bool) else None,
                                 switch=b.get("switch") if isinstance(b.get("switch"), bool) else None,
                                 daily=b.get("daily") if isinstance(b.get("daily"), dict) else None)
    if method == "POST" and path == "/api/posts/run":
        return trigger.trigger("posts", actor="owner")
    if method == "POST" and (m := re.fullmatch(r"/api/posts/(\d+)/(score|schedule|unschedule|reject|publish|caption)", path)):
        pid, act = m[1], m[2]
        if act == "score":
            return posts.score(pid, int(b.get("score") or 0), str(b.get("feedback") or ""))
        if act == "schedule":
            return posts.schedule(pid, at=b.get("at") or None, actor="owner")
        if act == "unschedule":
            return posts.unschedule(pid)
        if act == "reject":
            return posts.reject(pid)
        if act == "caption":
            return posts.post_update(pid, actor="owner", caption=str(b.get("caption") or ""))
        return posts.publish(pid, actor="owner")
    if method == "POST" and path == "/api/channels/connect":
        return posts.connect_link(str(b.get("platform") or ""))
    if method == "POST" and path == "/api/channels":
        return posts.channel_add(str(b.get("productId") or ""), str(b.get("platform") or ""), str(b.get("name") or ""),
                                 via=str(b.get("via") or "composio"), account=str(b.get("account") or ""),
                                 external_id=str(b.get("externalId") or ""), handle=str(b.get("handle") or ""))
    if method == "POST" and (m := re.fullmatch(r"/api/channels/(\d+)/remove", path)):
        posts.channel_remove(m[1])
        return {"removed": int(m[1])}
    if method == "POST" and (m := re.fullmatch(r"/api/channels/(\d+)", path)):
        return posts.channel_set(m[1], enabled=b.get("enabled") if isinstance(b.get("enabled"), bool) else None)
    return None


def _write_routes(method: str, path: str, b: dict):
    if path.startswith("/api/connections"):
        from . import connections
        if method == "POST" and (m := re.fullmatch(r"/api/connections/([a-z_]+)/(connect|test|use)", path)):
            if m[2] == "connect":
                return connections.connect(m[1])
            if m[2] == "test":
                return connections.test(m[1], str(b.get("account") or ""))
            return connections.set_use(m[1], str(b.get("account") or ""))
    if path.startswith("/api/reddit"):
        res = _reddit_routes(method, path, b)
        if res is not None:
            return res
    if path.startswith("/api/crm"):
        res = _crm_routes(method, path, b)
        if res is not None:
            return res
    if path.startswith(("/api/posts", "/api/channels")):
        res = _posts_routes(method, path, b)
        if res is not None:
            return res
    if method == "POST" and path == "/api/chat":
        m = team.say(str(b.get("body") or ""), author="owner")
        scheduler.poke("chat")
        return m
    if method == "POST" and path == "/api/learnings":
        return team.learn(str(b.get("productId") or "all"), str(b.get("text") or ""), kind=str(b.get("kind") or "pref"),
                          author="owner")
    if method == "POST" and (m := re.fullmatch(r"/api/learnings/(\d+)/remove", path)):
        return team.unlearn(m[1])
    if method == "POST" and (m := re.fullmatch(r"/api/alerts/(\d+)/dismiss", path)):
        return team.alert_close(m[1], str(b.get("note") or ""), by="owner", status="dismissed")
    if method == "POST" and path == "/api/schedule":
        if isinstance(b.get("email"), bool):
            from . import notify
            notify.set_config(enabled=b["email"])
        ch = {k: b[k] for k in ("enabled", "wake_on_reply", "autopilot", "chain") if isinstance(b.get(k), bool)}
        if isinstance(b.get("work_times"), list):
            ch["work_times"] = sorted({str(t).strip() for t in b["work_times"] if str(t).strip()})
        if isinstance(b.get("max_work_runs"), int) and 0 <= b["max_work_runs"] <= 20:
            ch["max_work_runs"] = b["max_work_runs"]
        if isinstance(b.get("active_hours"), list) and len(b["active_hours"]) == 2:
            ch["active_hours"] = [str(t).strip() for t in b["active_hours"]]
        return scheduler.set_config(**ch)
    if method == "POST" and path == "/api/chaser":
        from . import chaser
        if b.get("test"):
            return {"sent": chaser.test(str(b["test"]) if b["test"] in chaser.CHANNELS else None)}
        if b.get("quiet_hours"):
            chaser.quiet(hours=float(b["quiet_hours"]))
        if b.get("loud"):
            chaser.set_config(quiet_until="")
        ch = {k: b[k] for k in ("enabled",) if isinstance(b.get(k), bool)}
        for k in ("morning", "evening"):
            if isinstance(b.get(k), str):
                ch[k] = b[k].strip()
        if isinstance(b.get("channels"), list):
            ch["channels"] = [str(c) for c in b["channels"]]
        for k in ("chase_every_hours", "max_chases", "daily_max", "daily_minutes"):
            if isinstance(b.get(k), (int, float)) and not isinstance(b.get(k), bool):
                ch[k] = b[k]
        if ch:
            chaser.set_config(**ch)
        return chaser.status()
    if method == "POST" and path == "/api/control/pause":
        from . import control
        return control.pause(minutes=b.get("minutes") or None, until=b.get("until") or None, note=str(b.get("note") or ""))
    if method == "POST" and path == "/api/control/resume":
        from . import control
        return control.resume()
    if method == "POST" and path == "/api/control/agent":
        from . import control
        return control.set_agent(str(b.get("agent") or ""), bool(b.get("on")), minutes=b.get("minutes") or None,
                                 until=b.get("until") or None)
    if method == "POST" and (m := re.fullmatch(r"/api/runs/(\d+)/stop", path)):
        from . import control
        return control.stop_run(m[1])
    if method == "POST" and path == "/api/tasks":
        return db.task_add(b.get("productId", ""), b.get("title", ""), actor="owner",
                           **{k: b.get(k) for k in ("projectId", "description", "status", "assignee", "agent", "priority",
                                                    "dueDate", "labels")})
    if method == "PATCH" and (m := re.fullmatch(r"/api/tasks/(\d+)", path)):
        return db.task_update(m[1], actor="owner", **{k: b.get(k) for k in (
            "title", "description", "status", "assignee", "agent", "priority", "projectId", "dueDate", "sort", "labels")})
    if method == "POST" and (m := re.fullmatch(r"/api/tasks/(\d+)/review", path)):
        return db.task_review(m[1], b.get("action", ""), str(b.get("note") or ""))
    if method == "POST" and (m := re.fullmatch(r"/api/tasks/(\d+)/complete", path)):
        return db.task_complete(m[1], str(b.get("note") or ""), str(b.get("link") or ""))
    if method == "POST" and path == "/api/comments":
        return db.comment_add(b.get("entityType", ""), b.get("entityId", ""), str(b.get("body") or ""))
    if method == "POST" and (m := re.fullmatch(r"/api/decisions/(\d+)/answer", path)):
        return db.decision_answer(m[1], str(b.get("choice") or ""), str(b.get("note") or ""))
    if method == "POST" and (m := re.fullmatch(r"/api/decisions/(\d+)/stop", path)):
        return db.decision_stop(m[1], str(b.get("note") or ""))
    if method == "POST" and (m := re.fullmatch(r"/api/reports/(\d+)/read", path)):
        return db.report_read(m[1])
    if method == "POST" and path == "/api/projects":
        fields = {k: b.get(k) for k in db.PROJECT_FIELDS if k != "name"}
        return db.project_add(b.get("productId", ""), b.get("name", ""), actor="owner", **fields)
    if method == "PATCH" and (m := re.fullmatch(r"/api/projects/(\d+)", path)):
        return db.project_update(m[1], actor="owner", **{k: b.get(k) for k in db.PROJECT_FIELDS if k in b})
    if method == "POST" and path == "/api/runs/trigger":
        return trigger.trigger(str(b.get("job") or "work"))
    if method == "POST" and (m := re.fullmatch(r"/api/tasks/(\d+)/run", path)):
        return trigger.trigger("work", actor="owner", task=m[1])
    if method == "PATCH" and (m := re.fullmatch(r"/api/products/([a-z0-9-]+)", path)):
        return db.product_update(m[1], actor="owner", **{k: b.get(k) for k in db.PRODUCT_FIELDS if k in b})
    if method == "POST" and path == "/api/products":
        from . import products
        return products.add(str(b.get("name") or ""), url=str(b.get("url") or ""), repo=str(b.get("repo") or ""),
                            tagline=str(b.get("tagline") or ""), goal_metric=str(b.get("goalMetric") or ""),
                            goal_target=b.get("goalTarget"), goal_due=str(b.get("goalDue") or ""),
                            prefix=str(b.get("prefix") or ""), research=b.get("research") is not False)
    if method == "POST" and (m := re.fullmatch(r"/api/products/([a-z0-9-]+)/(kickoff|park|activate|remove|brand-refresh)", path)):
        from . import products
        if m[2] == "kickoff":
            return products.kickoff(m[1])
        if m[2] == "remove":
            return products.remove(m[1])
        if m[2] == "brand-refresh":
            return products.brand_refresh(m[1])
        return products.set_status(m[1], "parked" if m[2] == "park" else "active")
    if method == "POST" and path == "/api/sources":
        return growth.source_add(str(b.get("productId", "")), str(b.get("type", "")), str(b.get("name") or ""),
                                 b.get("config") or {})
    if method == "PATCH" and (m := re.fullmatch(r"/api/sources/(\d+)", path)):
        return growth.source_update(m[1], name=b.get("name"), enabled=b.get("enabled"), config=b.get("config"))
    if method == "POST" and (m := re.fullmatch(r"/api/sources/(\d+)/remove", path)):
        return growth.source_remove(m[1])
    if method == "POST" and (m := re.fullmatch(r"/api/sources/(\d+)/sync", path)):
        return {"results": growth.sync(source_id=m[1], actor="owner")}
    if method == "POST" and path == "/api/sync":
        return {"results": growth.sync(product_id=b.get("productId") or None, actor="owner")}
    if method == "POST" and path == "/api/metrics/manual":
        return growth.manual_value(str(b.get("productId", "")), str(b.get("metric", "")), b.get("value"),
                                   b.get("date") or None)
    raise GtmError("not found", 404)


def _wakes(method: str, path: str, b: dict) -> bool:
    """Owner actions an agent should react to right away (the scheduler starts a work run ~20 s later)."""
    if method == "POST" and re.fullmatch(r"/api/(comments|decisions/\d+/(answer|stop)|tasks/\d+/(review|complete))", path):
        return True
    # a task handed to the agents: created in To do, or moved there
    is_task = (method == "POST" and path == "/api/tasks") or (method == "PATCH" and re.fullmatch(r"/api/tasks/\d+", path))
    return bool(is_task and b.get("status") == "todo" and b.get("assignee") != "owner")


class Handler(BaseHTTPRequestHandler):
    server_version = "gtm"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; img-src 'self' data:; media-src 'self'; "
                         "font-src 'self' https://fonts.gstatic.com; "
                         "connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _static(self, rel: str) -> None:
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents or not target.is_file() or target.suffix not in TYPES:
            return self._json(404, {"error": "not found"})
        self._send(200, target.read_bytes(), TYPES[target.suffix])

    def _media(self, rel: str) -> None:
        from . import posts
        root = posts.MEDIA.resolve()
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file() or target.suffix.lower() not in TYPES:
            return self._json(404, {"error": "not found"})
        self._send(200, target.read_bytes(), TYPES[target.suffix.lower()])

    def do_GET(self):
        if not _host_ok(self.headers.get("Host")):
            return self._json(403, {"error": "local access only"})
        url = urlsplit(self.path)
        if url.path.startswith("/static/"):
            return self._static(url.path[len("/static/"):])
        if url.path.startswith("/media/posts/"):
            return self._media(url.path[len("/media/posts/"):])
        if (m := re.fullmatch(r"/media/brand/([a-z0-9-]+)/(.+)", url.path)):
            from . import products
            f = products.brand_file(m[1], unquote(m[2]))
            if not f:
                return self._json(404, {"error": "not found"})
            return self._send(200, f.read_bytes(), BRAND_TYPES.get(f.suffix.lower(), "application/octet-stream"))
        if not url.path.startswith("/api/"):
            return self._static("index.html")  # client-side routes
        try:
            return self._json(200, _get_routes(url.path, parse_qs(url.query)))
        except GtmError as e:
            return self._json(e.code, {"error": str(e)})
        except ValueError as e:
            return self._json(400, {"error": str(e)})

    def _write(self, method: str):
        if not _host_ok(self.headers.get("Host")) or not _origin_ok(self.headers.get("Origin")):
            return self._json(403, {"error": "local access only"})
        if self.headers.get("X-GTM") != "1" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(400, {"error": "bad request"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 256_000:
                return self._json(413, {"error": "body too large"})
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except (ValueError, json.JSONDecodeError) as e:
            return self._json(400, {"error": f"invalid JSON: {e}"})
        try:
            path = urlsplit(self.path).path
            res = _write_routes(method, path, body)
            if _wakes(method, path, body):
                scheduler.poke(path)
            return self._json(200, res)
        except GtmError as e:
            return self._json(e.code, {"error": str(e)})

    def do_POST(self):
        self._write("POST")

    def do_PATCH(self):
        self._write("PATCH")


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # Python's 5 refuses connections when a page loads its files at once: a blank dashboard


def serve(host: str = "127.0.0.1", port: int = 3050, schedule: bool = True) -> None:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise GtmError("the dashboard only listens on 127.0.0.1")
    httpd = _Server((host, port), Handler)
    if schedule:
        from . import notify, scheduler
        scheduler.start()
    print(f"GTM dashboard: http://127.0.0.1:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
