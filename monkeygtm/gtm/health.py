"""Production check: are our own sites up and showing what they should?

Pure Python (costs no agent time). The scheduler runs it every morning with the scan and again every few
hours. A page that fails twice in a row becomes a priority-1 fix task for the Builder, so the next run
repairs it; if it's still down at the next check the owner gets one email.

What to check: `products/<p>/health.json`, a list of {"url": "...", "contains": "text the page must show"}
(`contains` is optional). `"task": "INI-57"` names the open task that already covers a known break: no new fix
task is made for it, and no email while that task waits on the owner (the Chaser chases those).
Without the file, the product's own URL is checked.
State: state/health.json.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.request

from . import db
from .db import GtmError

STATE = db.STATE / "health.json"
EVERY_HOURS = 4
TIMEOUT = 20
AGENT = "Mozilla/5.0 (compatible; uptime-check/1.0)"


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def targets() -> list[dict]:
    """[{productId, product, url, contains}] for every active product."""
    out = []
    for p in db.products():
        if p["status"] != "active":
            continue
        rows = _read(db.ROOT / "products" / p["id"] / "health.json", None)
        if not isinstance(rows, list) or not rows:
            rows = [{"url": p["url"]}] if p["url"] else []
        for r in rows:
            if isinstance(r, dict) and str(r.get("url") or "").startswith(("http://", "https://")):
                out.append({"productId": p["id"], "product": p["name"], "url": r["url"],
                            "contains": str(r.get("contains") or ""), "task": str(r.get("task") or "")})
    return out


def _fetch(url: str) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read(600_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, OSError, ValueError) as e:
        return 0, str(getattr(e, "reason", e))[:120]


def _public_dns_ok(host: str) -> bool:
    """True when public DNS (Google, then Cloudflare) resolves the host: a local getaddrinfo miss is then
    this PC's resolver hiccuping, not the site."""
    for url in (f"https://dns.google/resolve?name={host}&type=A",
                f"https://cloudflare-dns.com/dns-query?name={host}&type=A"):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/dns-json", "User-Agent": AGENT})
            with urllib.request.urlopen(req, timeout=10) as r:
                if json.loads(r.read().decode("utf-8", "replace")).get("Answer"):
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return False


def _host(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0].lower()


def probe(t: dict) -> str:
    """'' when the page is fine, else what's wrong in a few words."""
    code, body = _fetch(t["url"])
    if code == 0:
        return f"no answer ({body})" if body else "no answer"
    if code != 200:
        return f"returns {code}"
    if t["contains"] and t["contains"].lower() not in body.lower():
        return f"is up but doesn't show \"{t['contains']}\""
    return ""


def check(now: dt.datetime | None = None, act: bool = True) -> list[dict]:
    """Check every target. Returns the failing ones as [{productId, product, url, problem, task}]."""
    now = now or dt.datetime.now().astimezone()
    st = _read(STATE, {})
    was_down = {d["url"]: d for d in st.get("down") or []}
    down = []
    for t in targets():
        problem = probe(t)
        for pause in (5, 25):  # two retries: a cold start or a deploy in progress isn't an outage
            if not problem:
                break
            time.sleep(pause)
            problem = probe(t)
        if problem:
            prev = was_down.get(t["url"]) or {}
            down.append({**t, "problem": problem, "since": prev.get("since") or now.isoformat(timespec="seconds"),
                         "task": prev.get("task") or t.get("task") or ""})
    checked = len(targets())
    if down and len(down) == checked and all(d["problem"].startswith("no answer") for d in down):
        # nothing answers at all: this PC is offline, not the sites. Try again in a few minutes.
        if act:
            st.update(checkedAt=now.isoformat(timespec="seconds"), offline=True)
            STATE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
        return []
    # getaddrinfo failed but public DNS resolves the host: this PC's resolver, not the site. Look again soon.
    dns_hosts = {_host(d["url"]) for d in down if "getaddrinfo" in d["problem"]}
    local_dns = {h for h in dns_hosts if _public_dns_ok(h)}
    if local_dns:
        down = [d for d in down if not ("getaddrinfo" in d["problem"] and _host(d["url"]) in local_dns)]
        if act:
            st["offline"] = True
    if act:
        # one task per host and problem kind: a dead domain is one fix, not one task per page
        groups: dict[tuple, list[dict]] = {}
        for d in down:
            groups.setdefault((d["productId"], _host(d["url"]), d["problem"].startswith("no answer")), []).append(d)
        for g in groups.values():
            if len(g) > 1 and g[0]["problem"].startswith("no answer"):
                lead = {**g[0], "also": [x["url"] for x in g[1:]]}
                lead["task"] = next((x["task"] for x in g if x["task"]), "")
                _raise(lead, repeat=any(x["url"] in was_down for x in g))
                for x in g:
                    x["task"] = lead["task"]
            else:
                for d in g:
                    _raise(d, repeat=d["url"] in was_down)
        for url, d in was_down.items():
            if url not in {x["url"] for x in down}:
                db.log(d["productId"], f"Back up: {url}", actor="scheduler", action="note")
        st = {"checkedAt": now.isoformat(timespec="seconds"), "checked": checked, "down": down,
              **({"offline": True} if local_dns else {})}
        STATE.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
    return down


def _raise(d: dict, repeat: bool) -> None:
    """First time: a fix task for the Builder. Still down at the next check: one email to the owner."""
    open_task = d["task"] and next((t for t in db.tasks(d["productId"]) if t["key"] == d["task"]
                                    and t["status"] not in ("done", "canceled")), None)
    if not open_task:
        nl = chr(10)
        desc = nl.join([
            f"The production check found a broken page: **{d['url']}** {d['problem']}."
            + (f" The same host fails on {len(d['also'])} more: " + ", ".join(d["also"]) + "." if d.get("also") else ""),
            "", "## Work (agent, first thing this run)",
            "1. Open the page and find the cause (a recent deploy, data, a cache, the host).",
            "2. Fix it the way `products/<p>/ship.md` says, or revert the change that broke it "
            "(CLAUDE.md \"Ship it yourself\").",
            "3. Check the page returns 200 and shows its content, then `done` with the URL as `--link`.",
            "4. If only the owner can fix it (domain, billing, host login), make an `owner` task with the exact steps.",
        ])
        try:
            t = db.task_add(d["productId"], f"Fix: {d['url'].split('://', 1)[1][:60]} {d['problem'][:40]}",
                            actor="scheduler", description=desc, status="todo", priority=1, agent="builder",
                            labels=["down"])
            d["task"] = t["key"]
            more = f" (+{len(d['also'])} pages on the same host)" if d.get("also") else ""
            db.log(d["productId"], f"Down: {d['url']} {d['problem']}{more}. {t['key']} fixes it in the next run",
                   actor="scheduler", action="down", entity=t["key"])
        except GtmError:
            pass
    elif repeat and open_task.get("assignee") != "owner":
        try:
            from . import notify
            notify.system_alert(f"down:{d['url']}", f"MonkeyGTM: {d['product']} page still down",
                                f"{d['url']} {d['problem']} (since {d['since'][11:16]}). Task {d['task']} is on it; "
                                "open MonkeyGTM if you want to look.", every_hours=12)
        except Exception:
            pass


def due(now: dt.datetime) -> bool:
    st = _read(STATE, {})
    last = st.get("checkedAt")
    wait = dt.timedelta(minutes=15) if st.get("offline") else dt.timedelta(hours=EVERY_HOURS)
    return not last or now - dt.datetime.fromisoformat(last) >= wait


def status() -> dict:
    st = _read(STATE, {})
    return {"checkedAt": st.get("checkedAt"), "checked": st.get("checked", 0), "down": st.get("down") or []}
