"""The Flow screen: one row per item across seven stages, merged from the product manager's stored snapshot (open
projects and Now rows), the feature records and the bug board's cached cards. Nothing here calls GitHub.

flow.json keeps {item id: {stage, at}}, written by the build (`record`). `at` is when a build saw the item change
stage; it is null for an item that was already there the first time, because when it got there is unknown."""
from contextlib import closing
from datetime import datetime, timedelta, timezone

from . import autopilot, config, org, pm, release, sources, store, t3

REL = "flow.json"
STAGES = ("Idea", "Prototype", "Validated", "Build", "Review", "Released", "Day 7/30")
IDEA, PROTOTYPE, VALIDATED, BUILD, REVIEW, RELEASED, DAY = range(len(STAGES))
PM_STAGE = {"Signal": IDEA, "Roadmap": IDEA, "Prototype": PROTOTYPE, "Validated": VALIDATED, "Build": BUILD,
            "Review": REVIEW, "Develop": REVIEW, "Prod": RELEASED, "Announced": RELEASED, "Day 7": DAY, "Day 30": DAY}
# the product manager's stage limits, in days (pm.STUCK_DAYS), so Flow and its Lifecycle view agree
LIMITS = tuple(pm.STUCK_DAYS.get(n) for n in ("Roadmap", "Prototype", "Validated", "Build", "Review", "Prod", None))
FEATURE_STAGE = (IDEA, PROTOTYPE, VALIDATED, BUILD, REVIEW, REVIEW, REVIEW, RELEASED)  # by a feature record's `at`
FEATURE_NEXT = {IDEA: "Prototype not started", PROTOTYPE: "Prototype in progress", VALIDATED: "Build not started",
                BUILD: "Build in progress", REVIEW: "Review in progress", RELEASED: "Released"}
BUG_STAGE = {"intake": BUILD, "triage": BUILD, "building": BUILD, "review": REVIEW}
BUG_NEXT = {"intake": "Triage it", "triage": "Waiting for a builder", "building": "Build in progress",
            "review": "Review and merge its PR"}
NO_SNAPSHOT = "No product manager run yet, so projects are missing: run `factory pm memo`."


def _clip(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= 120 else text[:117] + "..."


def _project_rows(snap, projects):
    """{item id: row} from the snapshot's lifecycle rows. projects None: they could not be read, so keep every row."""
    out, at = {}, pm._ts(snap.get("at"))
    for r in snap.get("lifecycle") or []:
        pid = r.get("project")
        if pid and projects is not None:
            p = projects.get(pid)
            if not p or p.get("closedAt") or p.get("parked"):
                continue
        name, days = r.get("stageName"), r.get("days")
        stage = PM_STAGE.get(name, IDEA)
        out[r["id"]] = {
            "id": r["id"], "type": "feature", "title": r.get("title") or r["id"], "product": r.get("product"),
            "project": pid, "stage": stage, "days": days,
            "since": (at - timedelta(days=days)).date().isoformat() if at and days is not None else None,
            "limitDays": r.get("limit"), "over": bool(r.get("stuck")),  # the PM's own verdict, with its exceptions
            "next": pm.STUCK_NEXT[name].capitalize() if r.get("stuck") and name in pm.STUCK_NEXT else r.get("note"),
            "waitsOnYou": bool(r.get("asked"))}
    return out


def _add_features(rows, records, projects, snap_at, asks):
    """Feature records are live, the snapshot is not: a project's open record sets its stage, as does one released
    after the snapshot. One row per project: the record with a question waiting on you, else the newest open one."""
    by_project = {}
    for f in sorted(records, key=lambda f: (f.get("ask_id") in asks, f["at"] < 7, int(f["id"][1:]))):
        done = f["at"] >= 7
        if not done or not snap_at or (pm._ts(f.get("doneAt")) or snap_at) > snap_at or f["project"] not in rows:
            by_project[f["project"]] = f
    for pid, f in by_project.items():
        p = (projects or {}).get(pid)
        if projects is not None and (not p or p.get("closedAt") or p.get("parked")):
            continue
        at = f["at"]
        # at 2 the prototype exists: it is validated once no question about it is open
        stage = PROTOTYPE if at == 2 and f.get("ask_id") else FEATURE_STAGE[max(0, min(at, 7))]
        old = rows.get(pid) or {}
        rows[pid] = {
            "id": pid, "type": "feature", "title": old.get("title") or (p or {}).get("name") or f["idea"] or pid,
            "product": old.get("product") or f["product"], "project": pid, "stage": stage, "since": f.get("since"),
            "limitDays": LIMITS[stage], "waitsOnYou": old.get("waitsOnYou", False),
            "next": f"Failed: {f.get('msg') or 'see the feature'}" if f.get("cur") == "fail" else FEATURE_NEXT[stage],
            "run": f.get("run_id") if f.get("cur") != "done" else None}


def _shipped(pr, rel):
    """True when a merged PR is in prod: a release shipped it, or no release product covers its repo."""
    repo = sources.norm_repo(pr.get("repo"))
    keys = [k for k, cfg in rel["products"].items() if sources.norm_repo(cfg.get("repo")) == repo]
    return not keys or any(pr.get("number") in rel["shipped_prs"].get(k, ()) for k in keys)


def _bug_rows(rows, cards, seen, rel):
    for c in cards:
        col, pr = c["col"], c.get("pr") or {}
        if col == "waiting":  # needs-decision says nothing about the stage: it stays where it was last seen
            stage = max(BUILD, (seen.get(c["id"]) or {}).get("stage", BUILD))
            nxt = "Decide: the issue needs your call"
        elif col == "merged":
            stage = RELEASED if rel and _shipped(pr, rel) else REVIEW
            nxt = "Released" if stage == RELEASED else "Merged, not in prod yet"
        else:
            stage, nxt = BUG_STAGE[col], BUG_NEXT[col]
        rows[c["id"]] = {
            "id": c["id"], "type": "bug", "title": c.get("title") or c["id"], "product": c.get("product"),
            "project": None, "url": c.get("url"), "stage": stage, "since": None,
            "limitDays": None if stage >= RELEASED else LIMITS[stage], "stuck": bool(c.get("stuck")),
            "next": "Check why it is stuck" if c.get("stuck") and col != "waiting" else nxt,
            "waitsOnYou": col == "waiting"}


def _open_asks():
    """{item id the question is about: the oldest open question waiting on you}."""
    answers, out = store.read("answers.json", {}), {}
    for it in store.inbox()["items"]:
        if it.get("kind") == "applied" or it.get("for_pm") or it["id"] in answers:
            continue
        # an unstick question is about its feature, whichever project it was filed under
        key = it.get("feature") if it.get("from") == pm.UNSTICK_SENDER else None
        out.setdefault(key or it.get("project"), it)
    return out


def items(now=None):
    """(rows without owners, warnings, {source: when it was read}). A source that cannot be read adds a warning and the
    others still list."""
    from .build import features_data  # build imports this module to record stages
    now, warnings = now or datetime.now(timezone.utc), []
    read = lambda name, fn, default=None: pm._guarded(warnings, name, fn, default)
    projects = read("projects", lambda: {p["id"]: p for p in store.projects()})
    seen = read(REL, lambda: dict(store.read(REL, {})), {})
    asks = read("inbox", _open_asks, {})
    snap = read("product manager snapshot", lambda: store.read(pm.SNAP_REL, None), {})
    if snap is None:
        warnings.append(NO_SNAPSHOT)
    snap = snap if isinstance(snap, dict) else {}
    rows = read("product manager snapshot", lambda: _project_rows(snap, projects), {})
    warnings += [f"product manager: {e}" for e in (snap.get("errors") or {}).get("life") or []]
    records = read("features", lambda: features_data(now, warnings), [])
    read("features", lambda: _add_features(rows, records, projects, pm._ts(snap.get("at")),
                                           {it["id"] for it in asks.values()}))
    board = read("bug board", lambda: dict(store.read("board-cache.json", {})), {})
    rel = read("release.json", release.release)
    read("bug board", lambda: _bug_rows(rows, board.get("cards") or [], seen, rel))
    if board.get("error"):
        warnings.append(f"bug board: {board['error']}")
    warnings += [f"bug board {repo}: {e}" for repo, e in (board.get("repoErrors") or {}).items()]
    for row in rows.values():
        _finish(row, asks.get(row["id"]), seen.get(row["id"]), now)
    return list(rows.values()), list(dict.fromkeys(warnings)), {"pm": snap.get("at"), "board": board.get("fetchedAt")}


def _finish(row, question, seen, now):
    """Add age and over, and let an open question set the next action."""
    days = row.pop("days", None)  # the snapshot counts whole days: no hours are claimed for it
    if not row["since"] and seen and seen.get("stage") == row["stage"]:
        row["since"] = seen.get("at")
    t, age = pm._ts(row["since"]), None
    if days is None and t:
        hours = max(0, int((now - t).total_seconds() // 3600))
        days, age = hours // 24, f"{hours}h" if hours < 48 else None
    row["age"] = age or (None if days is None else f"{days}d")
    if "over" not in row:
        limit = row["limitDays"]
        row["over"] = row.pop("stuck", False) or (limit is not None and days is not None and days > limit)
    if question:
        row.update(waitsOnYou=True, next=question.get("title") or question["id"])
    row["next"] = _clip(row["next"])


def _live_threads(rows, warnings):
    """{item id: (thread id, role name)} for the project rows with a live session: its feature run, its autopilot
    session, then its other agents that have not failed. One read of T3 for the whole table."""
    from . import ask  # ask imports this module for its item context
    try:
        products, projects = store.products(), store.projects()
        with closing(t3.connect()) as con:
            threads = t3.load_threads(con)[1]
            agents = t3.agents(products, projects, con=con)[0]
        auto = store.autopilot()["projects"]
    except Exception as e:
        warnings.append(f"sessions could not be read, so owners may be wrong ({type(e).__name__})")
        return {}
    by_thread, dispatcher = {a["thread"]: a for a in agents}, config.get("assign.dispatcher")
    agents.sort(key=lambda a: ask._STATE_RANK.get(a["state"], 4))
    out = {}
    for row in rows:
        pid = row["project"]
        if not pid:
            continue
        entry = auto.get(pid) or {}
        found = [row.get("run"), entry.get("thread") if entry.get("enabled", True) else None]
        found += [a["thread"] for a in agents if a.get("project") == pid and a["state"] not in ("failed", "unknown")
                  and a["thread"] != dispatcher]
        tid = next((t for t in found if t in threads and autopilot.drivable(t)
                    and not t3.is_child_thread(t, threads[t])), None)
        if tid:
            agent = by_thread.get(tid) or {"task": threads[tid].get("title")}
            out[row["id"]] = (tid, org.session_role(agent).split("-")[0].capitalize())
    return out


def data(now=None):
    """GET /api/flow."""
    rows, warnings, as_of = items(now)
    live = _live_threads(rows, warnings)
    names = pm._guarded(warnings, "products", store.products, {})
    for row in rows:
        row.pop("run", None)
        thread, role = live.get(row["id"], (None, None))
        product = row["product"]
        if role:
            owner = ("agent", role)
        elif product and pm._guarded(warnings, "config", lambda: pm.agent_thread(product), None):
            owner = ("agent", f"{(names.get(product) or {}).get('name') or product} PM")
        else:
            owner = ("person", "You")
        row.update(thread=thread, owner={"kind": owner[0], "name": owner[1]})
    rows.sort(key=lambda r: (not r["waitsOnYou"], not r["over"], r["stage"], str(r["title"]).lower()))
    return {"stages": STAGES, "rows": rows, "warnings": list(dict.fromkeys(warnings)), "asOf": as_of}


def record(now=None):
    """Note each item's stage and emit one `item.stage` event per change (`from` null: the first sight of it). Items
    that are gone are forgotten only when every source was read."""
    rows, warnings, _ = items(now)
    at, events = store.iso(now) if now else store.now_iso(), []
    with store.lock():
        seen = store.read(REL, {})
        new = {} if not warnings else dict(seen)
        for row in rows:
            old = seen.get(row["id"])
            if old and old.get("stage") == row["stage"]:
                new[row["id"]] = old
                continue
            new[row["id"]] = {"stage": row["stage"], "at": at if old else None}
            events.append({"item": row["id"], "stage": STAGES[row["stage"]],
                           "from": STAGES[old["stage"]] if old else None, "project": row["project"]})
        if new != seen:
            store.write(REL, new)
    for e in events:
        store.emit("item.stage", **e)
