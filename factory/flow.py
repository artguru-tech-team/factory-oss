"""The Flow screen: one row per item across seven stages, merged from the product manager's stored snapshot (open
projects and Now rows), the feature records and the bug board's cached cards. Nothing here calls GitHub.

flow.json keeps {item id: {stage, at[, card]}}, written by the build (`record`). `at` is when a build saw the item change
stage; it is null for an item that was already there the first time, because when it got there is unknown. `card` is
kept for a merged bug: the board drops it after a day, and it stays listed until its PR ships, for at most MERGED_KEEP
from `card.mergedAt` (the first build that saw it merged)."""
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone

from . import autopilot, board, config, feature, growth, levels, org, pm, release, runner, sources, store, t3, team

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
BUG_STEP = {"intake": (BUILD, "Triage it"), "triage": (BUILD, "Waiting for a builder"),
            "building": (BUILD, "Build in progress"), "review": (REVIEW, "Review and merge its PR")}
MERGED_KEEP = timedelta(days=30)  # a PR that no release ever logs must not stay listed for good
HISTORY_SHOWN = 40
NO_SNAPSHOT = "No product manager run yet, so projects are missing: run `factory pm memo`."


def _hidden(projects, pid):
    """True for a project that is gone, closed or parked. projects None: unknown, so nothing is hidden."""
    if projects is None:
        return False
    p = projects.get(pid)
    return not p or bool(p.get("closedAt") or p.get("parked"))


def _project_rows(snap, projects, now):
    """{item id: row} from the snapshot's lifecycle rows, with their days counted up to now."""
    out, at = {}, pm._ts(snap.get("at"))
    passed = max(0, (now - at).days) if at else 0
    for r in snap.get("lifecycle") or []:
        pid = r.get("project")
        if pid and _hidden(projects, pid):
            continue
        name, days, limit = r.get("stageName"), r.get("days"), r.get("limit")
        today = None if days is None else days + passed
        # the PM's own verdict, with its exceptions; plus a limit crossed since it ran
        over = bool(r.get("stuck")) or (not r.get("unread") and limit is not None and days is not None
                                        and days <= limit < today)
        out[r["id"]] = {
            "id": r["id"], "type": "feature", "title": r.get("title") or r["id"], "product": r.get("product"),
            "project": pid, "stage": PM_STAGE.get(name, IDEA), "days": today,
            "since": (at - timedelta(days=days)).date().isoformat() if at and days is not None else None,
            "limitDays": limit, "over": over, "unsure": bool(r.get("unread")),
            "next": pm.STUCK_NEXT[name].capitalize() if over and name in pm.STUCK_NEXT else r.get("note"),
            "waitsOnYou": False}  # questions are read live, never from the snapshot
    return out


def _moved(f):
    """When a record last did something. A failure only appends to `history`: `since` stays at the stage's start."""
    h = f.get("history")
    last = h[-1] if f.get("cur") == "fail" and isinstance(h, list) and h else None
    return (pm._ts(last.get("at")) if isinstance(last, dict) else None) or pm._ts(f.get("since"))


def _add_features(rows, records, projects, snap_at, asks):
    """Feature records are live, the snapshot is not: a project's open record sets its stage, as does one released
    after the snapshot. A record that last moved before the snapshot's later stage began (before the snapshot itself,
    when that stage is undated) is stale and sets nothing, unless its question is still open. One row per project: the
    record waiting on you, else the open one that moved last."""
    fresh = []
    for f in records:
        done, old, moved = f["at"] >= 7, rows.get(f["project"]), _moved(f)
        if done and old and snap_at and (pm._ts(f.get("doneAt")) or snap_at) <= snap_at:
            continue
        # at 2 the prototype exists: it is validated once no question about it is open
        stage = PROTOTYPE if f["at"] == 2 and f.get("ask_id") else FEATURE_STAGE[max(0, min(f["at"], 7))]
        asked = f.get("ask_id") in asks
        reached = old and (pm._ts(old["since"]) or snap_at)
        if not asked and old and old["stage"] > stage and moved and reached and reached > moved:
            continue
        rank = (asked, not done, moved.timestamp() if moved else 0, int(f["id"][1:]))
        fresh.append((rank, f, stage, moved))
    by_project = {x[1]["project"]: x[1:] for x in sorted(fresh, key=lambda x: x[0])}  # the last one wins
    for pid, (f, stage, moved) in by_project.items():
        if _hidden(projects, pid):
            continue
        p = (projects or {}).get(pid)
        at = f["at"]
        old = rows.get(pid) or {}
        # the snapshot's text (stuck reason or latest update) holds while it speaks of this stage, and until the record
        # moves again
        news = snap_at and moved and moved > snap_at
        said = old.get("next") if old and not news and (old["stage"] == stage or not old["over"]) else None
        rows[pid] = {
            "id": pid, "type": "feature", "title": old.get("title") or (p or {}).get("name") or f["idea"] or pid,
            "product": old.get("product") or f["product"], "project": pid, "stage": stage, "since": f.get("since"),
            "limitDays": LIMITS[stage], "waitsOnYou": False, "ask": f.get("ask_id"),
            # the one record this row is about, and its prototype: the next action, Validate and the drawer read these
            "record": f["id"], "proto": f.get("proto_id") or (feature.expected_proto_id(f) if at == 1 else None),
            "next": f"Failed: {f.get('msg') or 'see the feature'}" if f.get("cur") == "fail" else said or FEATURE_NEXT[stage],
            "run": f.get("run_id") if f.get("cur") != "done" else None}


def _shipped(pr, rel):
    """True when a merged PR is in prod: a release shipped it, or no release product covers its repo."""
    repo = sources.norm_repo(pr.get("repo"))
    keys = [k for k, cfg in rel["products"].items() if sources.norm_repo(cfg.get("repo")) == repo]
    return not keys or any(pr.get("number") in rel["shipped_prs"].get(k, ()) for k in keys)


def _remembered(cards, seen, now):
    """Merged bugs the board no longer lists: kept until their PR ships (MERGED_KEEP at most), then shown Released as
    long as the board shows a merge."""
    listed = {c["id"] for c in cards}
    for cid, s in seen.items():
        if cid in listed or not s.get("card"):
            continue
        at, merged = pm._ts(s.get("at")), pm._ts(s["card"].get("mergedAt"))
        if s["stage"] == RELEASED:
            keep = at and now - at < board.MERGE_WINDOW
        else:
            keep = not merged or now - merged < MERGED_KEEP
        if keep:
            yield {**s["card"], "id": cid, "col": "merged"}


def _bug_rows(rows, cards, seen, rel, now):
    for c in [*cards, *_remembered(cards, seen, now)]:
        col, pr = c["col"], c.get("pr") or {}
        if col == "waiting":  # needs-decision says nothing about the stage: it stays where it was last seen
            stage = max(BUILD, (seen.get(c["id"]) or {}).get("stage", BUILD))
            nxt = "Decide: the issue needs your call"
        elif col == "merged":
            stage = RELEASED if rel and _shipped(pr, rel) else REVIEW
            nxt = "Released" if stage == RELEASED else "Merged, not in prod yet"
        else:
            stage, nxt = BUG_STEP[col]
        stuck = bool(c.get("stuck"))
        merged = ((seen.get(c["id"]) or {}).get("card") or {}).get("mergedAt") if col == "merged" else None
        merged = merged if pm._ts(merged) else None
        rows[c["id"]] = {
            "id": c["id"], "type": "bug", "title": c.get("title") or c["id"], "product": c.get("product"),
            "project": None, "url": c.get("url"), "stage": stage,
            # the PR that closes it, so Flow can list it on this row and not under "Other PRs"
            "pr": f"{pr['repo']}#{pr['number']}" if pr.get("repo") and pr.get("number") else None,
            "since": merged if stage == REVIEW else None,  # the wait for prod starts at the merge, not at the review
            "limitDays": None if stage >= RELEASED else pm.STUCK_DAYS["Develop"] if col == "merged" else LIMITS[stage],
            "stuck": stuck, "next": "Check why it is stuck" if stuck and col != "waiting" else nxt,
            "waitsOnYou": col == "waiting",
            "unsure": col == "merged" and rel is None,  # in prod or not cannot be told
            "card": {**{k: c.get(k) for k in ("title", "product", "url", "pr")}, "mergedAt": merged}
            if col == "merged" else None}


def _seen():
    """flow.json. Unreadable or wrong-shaped counts as empty, entry by entry: the next build rewrites it."""
    try:
        raw = store.read(REL, {})
    except (OSError, store.FactoryError):
        return {}

    def ok(v):
        if not isinstance(v, dict) or type(v.get("stage")) is not int or not 0 <= v["stage"] < len(STAGES):
            return False
        card = v.get("card", {})
        return isinstance(card, dict) and isinstance(card.get("pr") or {}, dict) \
            and all(isinstance(card.get(k), (str, type(None))) for k in ("title", "product", "url"))

    return {k: v for k, v in raw.items() if ok(v)} if isinstance(raw, dict) else {}


def _about(it):
    """The item id an inbox entry is about, or None. Several senders file under an unrelated "anchor" project."""
    sender = it.get("from")
    if sender in (pm.MEMO_SENDER, growth.MEMO_SENDER):
        return None
    if sender == pm.UNSTICK_SENDER:
        return it.get("feature")
    if sender == levels.SENDER:
        return it.get("level_project")
    if sender == "ask" and it.get("about"):  # a held "Do it" (ask.KIND) names the item it was asked on
        return it["about"]
    return it.get("project")


def _elsewhere(it, now):
    """True while an open question does not wait on you: it is snoozed, or sent to someone."""
    return store.snoozed(it, now) or bool(team.active_delegation(it))


def _open_asks(now):
    """({id: open question}, {item id it is about: the oldest one waiting on you}). A snoozed or sent question is still
    open, so it keeps its feature record, but it does not wait on you."""
    answers, every, first = store.read("answers.json", {}), {}, {}
    for it in store.inbox()["items"]:
        if it.get("kind") == "applied" or it.get("for_pm") or it["id"] in answers:
            continue
        every[it["id"]] = it
        if not _elsewhere(it, now) and (key := _about(it)):
            first.setdefault(key, it)
    return every, first


def items(now=None):
    """(rows without owners, warnings, {source: when it was read}, lost). A source that cannot be read adds a warning
    and the others still list. lost(item id) is True when the source that would list it could not be read."""
    from .build import features_data  # build imports this module to record stages
    now, warnings, bad = now or datetime.now(timezone.utc), [], set()

    def read(source, name, fn, default=None):
        before = len(warnings)
        out = pm._guarded(warnings, name, fn, default)
        if len(warnings) > before:
            bad.add(source)
        return out

    projects = read("snapshot", "projects", lambda: {p["id"]: p for p in store.projects()})
    seen = _seen()
    every, first = read(None, "inbox", lambda: _open_asks(now), ({}, {}))
    snap = read("snapshot", "product manager snapshot", lambda: store.read(pm.SNAP_REL, None), {})
    if snap is None:
        warnings.append(NO_SNAPSHOT)
    snap = snap if isinstance(snap, dict) else {}
    rows = read("snapshot", "product manager snapshot", lambda: _project_rows(snap, projects, now), {})
    life = read("snapshot", "product manager snapshot",
                lambda: [str(e) for e in (snap.get("errors") or {}).get("life") or []], [])
    warnings += [f"product manager: {e}" for e in life]
    if any(not e.startswith(("unreleased ", "lifecycle ")) for e in life):  # those two name their own rows
        bad.add("snapshot")
    records = read("features", "features", lambda: features_data(now, warnings), [])
    read("features", "features",
         lambda: _add_features(rows, records, projects, pm._ts(snap.get("at")), set(every)))
    cached = read("bug", "bug board", lambda: dict(store.read("board-cache.json", {})), {})
    rel = read(None, "release.json", release.release)
    read("bug", "bug board", lambda: _bug_rows(rows, cached.get("cards") or [], seen, rel, now))
    if cached.get("error"):
        bad.add("bug")
        warnings.append(f"bug board: {cached['error']}")
    repo_errors = read("bug", "bug board", lambda: dict((cached.get("repoErrors") or {}).items()), {})
    warnings += [f"bug board {repo}: {e}" for repo, e in repo_errors.items()]
    for row in rows.values():
        if row["type"] == "feature":  # a row with no record shows the snapshot's stage: wrong if a record is unreadable
            row["unsure"] = bool(row.get("unsure")) or "snapshot" in bad or ("features" in bad and "run" not in row)
        own = every.get(row.pop("ask", None))
        if own and _elsewhere(own, now):
            own = None
        _finish(row, own or first.get(row["id"]), seen.get(row["id"]), now)

    def lost(item):
        if "#" in item:  # a bug: <repo>#<number>
            return "bug" in bad or item.split("#")[0] in repo_errors
        return bool(bad & {"snapshot", "features"}) or any(e.startswith(f"lifecycle {item}: ") for e in life)

    as_of = {"pm": snap.get("at"), "board": cached.get("fetchedAt")}
    return list(rows.values()), list(dict.fromkeys(warnings)), as_of, lost


def _finish(row, question, seen, now):
    """Add age and over, and let an open question set the next action."""
    days = row.pop("days", None)  # the snapshot counts whole days: no hours are claimed for it
    if not row["since"] and seen and seen["stage"] == row["stage"]:
        row["since"] = seen.get("at")
    t, age = pm._ts(row["since"]), None
    if days is None and t:
        hours = max(0, int((now - t).total_seconds() // 3600))
        days, age = hours // 24, f"{hours}h" if hours < 48 else None
    row["age"] = age or (None if days is None else f"{days}d")
    if "over" not in row:
        limit = row["limitDays"]
        row["over"] = limit is not None and days is not None and days > limit
    row["days"] = days
    if question:
        row.update(waitsOnYou=True, next=question.get("title") or question["id"], question=question["id"])
        named = question.get("proto")  # [id, version] on an unstick validation question
        if "record" not in row and isinstance(named, list) and named:
            row["proto"] = named[0]
    row["next"] = pm._clip(" ".join(str(row["next"] or "").split()), 120)


def _live_threads(rows, warnings, cfg):
    """{item id: (thread id, role name)} for the project rows with a live session: its feature run, its autopilot
    session, then its other agents that have not failed. One read of T3 for the whole table."""
    from . import ask  # ask imports this module for its item context
    try:
        auto = store.autopilot()["projects"]
        # the runs and autopilot sessions the rows name: one the cached read has not seen was started since
        named = frozenset([r["run"] for r in rows if r.get("run")] + [e["thread"] for e in auto.values() if e.get("thread")])

        key = (store.home(), "flow.sessions")

        def read():  # ~5 s on a busy T3 database: a read over 60 s old is served at once and refreshed in the background
            prev = (pm._launch_cache.get(key) or (None, None, None))[1]
            seen = named | (prev[0] if prev else frozenset())  # only grows: a drawer names one row, the table all
            products, projects = store.products(), store.projects()
            with closing(t3.connect()) as con:
                proj = t3.load_projections(con)
                return seen, proj["threads"], t3.agents(products, projects, con=con, proj=proj)[0]
        got, err = pm._cached(key, read, ttl=60, max_age=600)
        # read again now, so a session just started shows as owner; never while T3 fails, which keeps the last good read
        if got is not None and err is None and not named <= got[0]:
            named |= got[0]  # read() sees it: the entry it would grow is popped below
            with pm._cache_lock:
                pm._launch_cache.pop(key, None)
            got, err = pm._cached(key, read, ttl=60, max_age=600)
        if got is None:
            warnings.append(f"sessions could not be read, so owners may be wrong ({err})")
            return {}
        if err:  # the refresh failed: the owners come from the last good read
            warnings.append("sessions could not be read again, so owners may be out of date")
        _, threads, agents = got
    except Exception as e:
        warnings.append(f"sessions could not be read, so owners may be wrong ({type(e).__name__})")
        return {}
    by_thread = {a["thread"]: a for a in agents}
    dispatcher = config.get("assign.dispatcher", cfg=cfg)
    out = {}
    for row in rows:
        pid = row["project"]
        if not pid:
            continue
        entry = auto.get(pid) or {}
        found = [row.get("run"), entry.get("thread") if entry.get("enabled", True) else None]
        found = [runner.resolve(x, threads) for x in found] + ask.project_agents(agents, pid, dispatcher)
        tid = next((t for t in found if t in threads and autopilot.drivable(t)
                    and not t3.is_child_thread(t, threads[t])), None)
        if tid:
            agent = by_thread.get(tid) or {"task": threads[tid].get("title")}
            out[row["id"]] = (tid, org.session_role(agent).split("-")[0].capitalize())
    return out


def data(now=None, only=None):
    """GET /api/flow. only: keep just that item id."""
    rows, warnings, as_of, _ = items(now)
    if only is not None:
        rows = [r for r in rows if r["id"] == only]
    cfg = pm._guarded(warnings, "config", config.load, {})
    live = _live_threads(rows, warnings, cfg)
    names = pm._guarded(warnings, "products", store.products, {})
    pms = {p: pm._guarded(warnings, "config", lambda: pm.agent_thread(p, cfg), None)
           for p in {r["product"] for r in rows if r["product"]}}
    for row in rows:
        for internal in ("run", "unsure", "card"):
            row.pop(internal, None)
        thread, role = live.get(row["id"], (None, None))
        product = row["product"]
        if role:
            owner = ("agent", role)
        elif pms.get(product):
            owner = ("agent", f"{(names.get(product) or {}).get('name') or product} PM")
        else:
            owner = ("person", "You")
        row.update(thread=thread, owner={"kind": owner[0], "name": owner[1]})
    rows.sort(key=lambda r: (not r["waitsOnYou"], not (r["over"] or r.get("stuck")), r["stage"], str(r["title"]).lower()))
    return {"stages": STAGES, "rows": rows, "warnings": list(dict.fromkeys(warnings)), "asOf": as_of}


def _action(row, now, warnings):
    """The button the drawer offers for the row's next action, from stored data; the POST behind it checks again.
    {kind: validate, proto, v, name, url} -> POST /api/protos; {kind: unstick} -> POST /api/pm; {kind: nudged, at, undo?} or
    {kind: asked, item}: an unstick is already out; {kind: snoozed, item}: its question waits under Snoozed; {kind: sent, item}: its question is with someone else;
    None: nothing to press. undo: an unstick note is there to remove, whatever else the row offers."""
    pid = row["project"]
    st = pm._guarded(warnings, "pm.json", pm.state, {"nudged": {}, "sent": {}})
    at = pm._ts((st["nudged"].get(row["id"]) or {}).get("at"))
    note = at if at and now - at < timedelta(days=pm.NUDGE_DAYS) else None
    if row["stage"] == PROTOTYPE and pid:
        protos = store.protos()
        if "proto" in row:  # the row's record or its question names one: approving another would start the wrong build
            mine = [x for x in protos if x["id"] == row["proto"]]
        else:
            mine = pm._open_protos(store.find_project(pid), protos, store.thread_links())
        x = next((x for x in mine if x["versions"][0].get("status") == "waiting"), None)
        if x:
            v = x["versions"][0]
            rel = str(v.get("file") or f"protos/{x['id']}/v{v['v']}.html")
            return {"kind": "validate", "proto": x["id"], "v": v["v"], "name": x.get("feature") or x["id"],
                    "url": f"{rel}?t={store.proto_token(rel)}" if rel.startswith("protos/") else None,
                    "hasCases": bool(v.get("cases")),
                    **({"cases": v["cases"]} if v.get("cases") else {}),
                    **({"undo": True} if note else {})}
    if note:
        return {"kind": "nudged", "at": store.iso(note), "undo": True}  # the note Undo removes; a sent agent stays
    # unstick works on the product manager's own rows, never a bug; at its Prototype stage it only asks for a validation
    snap = store.read(pm.SNAP_REL, {})
    stage = next((r.get("stageName") for r in snap.get("lifecycle") or [] if r.get("id") == row["id"]), "Prototype")
    # a record that put the row in another stage than the snapshot: unstick would send that other stage's agent
    if stage == "Prototype" or PM_STAGE.get(stage, IDEA) != row["stage"] \
            or not _project_rows(snap, None, now)[row["id"]]["over"]:
        return None
    item, asked_in = pm._open_questions(now).get(row["id"]) or (None, None)  # the server's own refusal rule
    if item and asked_in in (None, stage):
        if item in store.read("answers.json", {}):
            return {"kind": "asked", "item": item}
        it = next((x for x in store.inbox()["items"] if x["id"] == item), {})
        if store.snoozed(it, now):
            return {"kind": "snoozed", "item": item}
        # sent on: the question has no link in the drawer (_open_asks), so say who has it
        return {"kind": "sent", "item": item} if team.active_delegation(it) else None  # else it waits on you: the drawer links to it
    if sent := pm._agent(st, "unstick", row["id"], now)["sent"]:  # the PM's own send records only `sent`, not `nudged`
        return {"kind": "nudged", "at": sent["at"]}
    return {"kind": "unstick"}


def _history(ref, pid):
    """{items: [{at, text}] newest first, note}: the stage changes the builds saw, plus the log of the project's own
    features. Nothing earlier is known, and the note says since when."""
    # ponytail: store.events reads the whole log on each drawer open; index events by item if the log grows large
    events = store.events(typ="item.stage", limit=sys.maxsize)["events"]
    out = [{"at": e.get("at"), "text": f"Moved from {e['from']} to {e.get('stage')}" if e.get("from")
            else f"First seen in {e.get('stage')}"} for e in events if e.get("item") == ref]
    for f in feature._list_features(pid) if pid else []:
        log = f.get("history")
        out += [{"at": h.get("at"), "text": f"{f['id']}: {pm._clip(' '.join(str(h.get('event') or '').split()), 160)}"}
                for h in (log if isinstance(log, list) else []) if isinstance(h, dict)]
    out = sorted((x for x in out if pm._ts(x["at"])), key=lambda x: pm._ts(x["at"]))[::-1][:HISTORY_SHOWN]
    if not events:
        note = "No stage change is recorded yet: recording starts with the next build."
    else:
        note = f"Stage changes are recorded since {str(events[0].get('at'))[:10]}."
        if not out:
            note = f"Nothing is recorded for this item yet. {note}"
    return {"items": out, "note": note}


def _asked(ref, pid):
    """The questions and "Do it" requests about an item: asked on its row, its project, or one of its inbox items."""
    from . import ask  # ask imports this module for its item context
    box = store.inbox()
    return ask.asked(("item", ref), ("project", pid),  # no context has a null id
                     *(("inbox", x.get("id")) for x in [*box["items"], *box["resolved"]] if _about(x) == ref))


def item(ref, now=None):
    """GET /api/flow/item?id: one row with its button, its history and what was asked about it. None: no such item."""
    now = now or datetime.now(timezone.utc)
    got = data(now, only=ref)
    if not got["rows"]:
        return None
    row, warnings = got["rows"][0], got["warnings"]
    pid = row["project"]
    return {"row": row, "stages": STAGES,
            "action": pm._guarded(warnings, "next action", lambda: _action(row, now, warnings), None),
            "history": pm._guarded(warnings, "history", lambda: _history(ref, pid), None),
            "asks": pm._guarded(warnings, "conversations", lambda: _asked(ref, pid), None),
            "warnings": warnings}


def record(now=None):
    """Note each item's stage and emit one `item.stage` event per change (`from` null: the first sight of it). A row
    whose source failed keeps what was seen and logs nothing; a gone item is forgotten once its source reads again."""
    with store.lock("flow.lock"):  # one build at a time, read to event: an older read never undoes a newer one
        rows, _, _, lost = items(now)
        at, events, seen = store.iso(now) if now else store.now_iso(), [], _seen()
        new = {k: v for k, v in seen.items() if lost(k)}
        for row in rows:
            old = seen.get(row["id"])
            if row["unsure"]:
                if old:
                    new[row["id"]] = old
                continue
            same = old and old["stage"] == row["stage"]
            card = row.get("card")
            new[row["id"]] = {"stage": row["stage"], "at": old.get("at") if same else at if old else None,
                              **({"card": {**card, "mergedAt": card["mergedAt"] or at}} if card else {})}
            if not same:
                events.append({"item": row["id"], "stage": STAGES[row["stage"]],
                               "from": STAGES[old["stage"]] if old else None, "project": row["project"]})
        # events first: a failed write repeats them at the next build, a failed emit after the write would lose them
        for e in events:
            store.emit("item.stage", **e)
        store.write(REL, new)  # always: this is also what replaces a damaged file
