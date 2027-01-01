"""The `gtm` CLI. Agents write through it; the owner reads and decides on the dashboard.

Every command prints JSON with --json, and exits 1 with a one-line error on failure.
Refs: tasks by key (ACM-12) or id, projects by key (ACM-P1), legacy id (E1) or id, decisions by key (D-001).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import db
from .db import GtmError

AGENT = "agent"


def out(args, obj, text: str) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False) if args.json else text)


def body_of(args, attr="body", file_attr="body_file") -> str | None:
    f = getattr(args, file_attr, None)
    if f:
        return Path(f).read_text(encoding="utf-8")
    return getattr(args, attr, None)


def parse_option(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise GtmError(f'--option must look like key="label", got {raw!r}')
    k, v = raw.split("=", 1)
    if not db.slug(k) or not v.strip():
        raise GtmError(f"--option needs a key and a label, got {raw!r}")
    return k, v


# ------------------------------------------------------------------ commands

def c_product(args):
    if args.sub == "list":
        ps = db.products()
        out(args, ps, "\n".join(f"{p['id']:10} {p['prefix']:4} {p['status']:7} {p['name']}" for p in ps) or "(none)")
    elif args.sub == "add":
        p = db.product_add(args.id, args.name, prefix=args.prefix or "", url=args.url or "", status=args.status)
        out(args, p, f"ok: product {p['id']} ({p['prefix']})")
    elif args.sub == "set":
        p = db.product_update(args.id, actor=args.by or "owner", status=args.status, name=args.name, url=args.url,
                              repo=args.repo, tagline=args.tagline, stage=args.stage, pricing=args.pricing, icp=args.icp,
                              goalMetric=args.goal_metric, goalTarget=args.goal_target, goalDue=args.goal_due,
                              goalNote=args.goal_note, budgetMonthly=args.budget, description=args.description)
        out(args, p, f"ok: {p['id']} updated")
    elif args.sub == "review":
        cur = next((x["review"] for x in db.products() if x["id"] == args.id), None)
        if cur is None:
            raise GtmError(f"unknown product {args.id}")
        if args.state is None:
            r = cur
        else:
            r = db.product_update(args.id, actor=args.by or "owner", review={
                "on": args.state == "on", "branch": args.branch, "base": args.base, "reviewer": args.reviewer,
                "note": args.note})["review"]
        mode = (f"REVIEW BRANCH: put every code change in `{r['branch']}` (PR into it, merge there), keep one open PR "
                f"{r['branch']} -> {r['base'] or '(default branch)'} for {('@' + r['reviewer']) if r['reviewer'] else 'the reviewer'}; "
                f"never merge into {r['base'] or 'the default branch'} or production, never deploy") if r["on"] \
            else "AUTOPILOT: ship it yourself (PR, checks, merge, deploy, test production; see ship.md)"
        out(args, r, mode + (f"\nnote: {r['note']}" if r.get("note") else ""))
    elif args.sub in ("new", "setup", "kickoff", "park", "activate", "remove"):
        from . import products
        if args.sub == "new":
            r = products.add(args.name, url=args.url, repo=args.repo, prefix=args.prefix, research=not args.no_research)
            k = r["kickoff"]
            out(args, r, f"ok: product {r['product']['id']} ({r['product']['prefix']}), {len(r['files'])} files"
                         + (f", research task {k['key']}" if k else ""))
        elif args.sub == "setup":
            allp = products.setup_all()
            rows = [allp[args.id]] if args.id else list(allp.values())
            out(args, rows, "\n".join(f"{s['productId']:12} {s['done']}/{s['total']} " + " ".join(
                ("+" if x["done"] else "-") + x["id"] for x in s["steps"]) for s in rows))
        elif args.sub == "kickoff":
            t = products.kickoff(args.id)
            out(args, t, f"ok: {t['key']} ({t['status']})")
        elif args.sub == "remove":
            out(args, products.remove(args.id), f"ok: {args.id} removed")
        else:
            p = products.set_status(args.id, "parked" if args.sub == "park" else "active")
            out(args, p, f"ok: {p['id']} {p['status']}")
    elif args.sub == "show":
        p = next((x for x in db.products() if x["id"] == args.id), None)
        if not p:
            raise GtmError(f"unknown product {args.id}")
        out(args, p, json.dumps(p, indent=2, ensure_ascii=False))


def project_fields(args) -> dict:
    return {"kind": args.kind, "status": args.status, "health": args.health, "channel": args.channel,
            "hypothesis": args.hypothesis, "description": body_of(args, "description", "description_file"),
            "metric": args.metric, "unit": args.unit, "baseline": args.baseline, "target": args.target,
            "startDate": args.start, "dueDate": args.due, "decision": getattr(args, "decision", None)}


def c_project(args):
    if args.sub == "list":
        ps = db.projects(args.product)
        lines = [f"{p['key']:8} {p['status']:8} {p['kind']:10} {p['name']}"
                 + (f"  [{p['latest']['value']:g}{' ' + p['unit'] if p['unit'] else ''} → {p['target']:g}]"
                    if p["latest"] and p["target"] is not None else "") for p in ps]
        out(args, ps, "\n".join(lines) or "(no projects)")
    elif args.sub == "show":
        p = db.project_get(args.ref)
        p["metrics"] = db.metrics(args.ref)
        p["tasks"] = [t for t in db.tasks(p["productId"]) if t["projectId"] == p["id"]]
        p["comments"] = db.comments("project", args.ref)
        out(args, p, json.dumps(p, indent=2, ensure_ascii=False))
    elif args.sub == "add":
        p = db.project_add(args.product, args.name, actor=args.by or AGENT, **project_fields(args))
        out(args, p, p["key"])
    elif args.sub == "set":
        f = project_fields(args)
        if args.name:
            f["name"] = args.name
        p = db.project_update(args.ref, actor=args.by or AGENT, **f)
        out(args, p, f"ok: {p['key']} updated")


def c_metric(args):
    m = db.metric_add(args.project, args.value, date=args.date, note=args.note or "", source=args.source or "",
                      actor=args.by or AGENT)
    out(args, m, f"ok: {args.project} = {m['value']:g} on {m['date']}")


def task_fields(args) -> dict:
    return {"description": body_of(args, "description", "description_file"), "status": args.status,
            "assignee": args.assignee, "agent": args.agent, "priority": args.priority, "projectId": args.project,
            "dueDate": args.due, "labels": args.labels}


def c_task(args):
    if args.sub == "list":
        ts = db.tasks(args.product, args.status)
        if args.assignee:
            ts = [t for t in ts if t["assignee"] == args.assignee]
        lines = [f"{t['key']:8} {t['status']:11} {t['assignee']:5} P{t['priority']} {t['title']}" for t in ts]
        out(args, ts, "\n".join(lines) or "(no tasks)")
    elif args.sub == "show":
        t = db.task_get(args.ref)
        t["comments"] = db.comments("task", args.ref)
        out(args, t, json.dumps(t, indent=2, ensure_ascii=False))
    elif args.sub == "add":
        t = db.task_add(args.product, args.title, actor=args.by or AGENT, **task_fields(args))
        out(args, t, t["key"])
    elif args.sub == "set":
        f = task_fields(args)
        if args.title:
            f["title"] = args.title
        if args.link is not None:
            f["link"] = args.link
        t = db.task_update(args.ref, actor=args.by or AGENT, **f)
        out(args, t, f"ok: {t['key']} {t['status']}")
    elif args.sub == "move":
        t = db.task_update(args.ref, actor=args.by or AGENT, status=args.status)
        out(args, t, f"ok: {t['key']} → {t['status']}")
    elif args.sub == "done":
        t = db.task_complete(args.ref, note=args.note or "", link=args.link or "", actor=args.by or AGENT)
        out(args, t, f"ok: {t['key']} done")


def c_comment(args):
    body = body_of(args)
    c = db.comment_add(args.entity, args.ref, body or "", author=args.by or AGENT)
    out(args, c, "ok")


def c_ask(args):
    d = db.decision_add(args.product, args.title, body=body_of(args) or "",
                        options=[parse_option(o) for o in args.option], reco=args.reco or "", why=args.why or "",
                        effort=args.effort or "", impact=args.impact or "", project=args.project, task=args.task,
                        expires_days=args.expires_days, actor=args.by or AGENT, auto=args.auto)
    out(args, d, d["key"] + (" (started without the owner: plan it now)" if d["auto"] else ""))


def c_decision(args):
    if args.sub == "list":
        ds = db.decisions(None if args.status == "all" else args.status, args.product)
        lines = [f"{d['key']:6} {d['status']:9} {d['productId']:8} "
                 + (f"-> {d['answer']['choice']} " if d["answer"] else "") + d["title"] for d in ds]
        out(args, ds, "\n".join(lines) or "(none)")
    elif args.sub == "show":
        d = db.decision_get(args.ref)
        out(args, d, json.dumps(d, indent=2, ensure_ascii=False))
    elif args.sub == "answer":
        d = db.decision_answer(args.ref, args.choice, args.note or "")
        out(args, d, f"ok: {d['key']} → {args.choice} ({d['status']})")
    elif args.sub == "reopen":
        d = db.decision_reopen(args.ref, actor=args.by or "owner")
        out(args, d, f"ok: {d['key']} is open again (expires {d['expiresOn']})")
    elif args.sub == "resolve":
        d = db.decision_resolve(args.ref, args.resolution or "", actor=args.by or AGENT)
        out(args, d, f"ok: {d['key']} resolved")
    elif args.sub == "start":
        d = db.decision_auto(args.ref, args.choice or "", actor=args.by or AGENT)
        out(args, d, f"ok: {d['key']} started without the owner → {d['answer']['choice']}")
    elif args.sub == "stop":
        d = db.decision_stop(args.ref, args.note or "")
        out(args, d, f"ok: {d['key']} stopped")


def c_queue(args):
    q = db.queue()
    lines = [f"CHAT     #{m['id']} | owner: {m['body'][:160]}" for m in q["chat"]]
    for d in q["answeredDecisions"]:
        a = d["answer"]
        lines.append(f"DECISION {d['key']} → {a['choice']}" + (f" (note: {a['note']})" if a["note"] else "")
                     + f" | {d['title']}")
    from . import flow
    board = flow.Board()
    for t in q["todoTasks"]:
        wait = board.blockers(t)
        hold = f" (BLOCKED by {', '.join(wait)}: skip)" if wait else " (on hold: skip)" if board.idle(t) else ""
        lines.append(f"TASK     {t['key']} [{', '.join(t['labels'])}] P{t['priority']} | {t['title']}{hold}")
    for m in q["ownerComments"]:
        lines.append(f"COMMENT  {m['key']} | owner: {m['comment']['body'][:120]}")
    for i in flow.ideas():
        if i["missing"]:
            lines.append(f"IDEAS    {i['productId']}: {i['have']} of {i['want']} ready ideas, add {i['missing']} in the daily run")
    out(args, q, "\n".join(lines) or "(queue empty)")


def c_ideas(args):
    from . import flow
    rows = flow.ideas()
    out(args, rows, "\n".join(
        f"{r['productId']:11} {r['have']}/{r['want']} ready ideas" + (f"  → add {r['missing']}" if r["missing"] else "  ok")
        + ("" if r["goal"] else "  (no goal set: propose one)") + (f"  [{', '.join(r['keys'])}]" if r["keys"] else "")
        for r in rows) or "(no active products)")


def c_focus(args):
    from . import flow
    items = flow.owner_items()
    out(args, items, "\n".join(
        f"{n}. {i['kind']:7} {i['key']:7} ~{i['min']} min | {i['title']}" + (f"  [{i['why']}]" if i["why"] else "")
        for n, i in enumerate(items, 1)) or "(nothing waits on the owner)")


def c_health(args):
    from . import health
    if args.sub == "list":
        ts = health.targets()
        return out(args, ts, "\n".join(f"{t['productId']:11} {t['url']}" + (f"  must show: {t['contains']}" if t["contains"] else "")
                                       for t in ts) or "(nothing to check)")
    down = health.check(act=args.sub == "check")
    n = len(health.targets())
    out(args, {"checked": n, "down": down},
        "\n".join(f"DOWN {d['url']} {d['problem']}" + (f" → {d['task']}" if d.get("task") else "") for d in down)
        or f"all {n} pages are up")


def c_backup(args):
    from . import backup
    if args.sub == "now":
        f = backup.run()
        return out(args, {"file": str(f)}, f"ok: {f}")
    b = backup.last()
    out(args, b or {}, f"last copy: {b['day']} · {b['size'] // 1024} KB · {b['count']} kept · {b['file']}" if b
        else f"no copy yet (folder: {backup.folder()})")


def _server_post(path: str, body: dict):
    """Publishing needs the dashboard process (it keeps the media tunnel open): ask it when it runs."""
    import json as _j, urllib.error as _ue, urllib.request as _u
    req = _u.Request("http://127.0.0.1:3050" + path, data=_j.dumps(body).encode(), method="POST",
                     headers={"Content-Type": "application/json", "X-GTM": "1"})
    try:
        with _u.urlopen(req, timeout=900) as r:
            return _j.load(r)
    except _ue.HTTPError as e:
        raise GtmError(_j.loads(e.read() or b"{}").get("error") or f"HTTP {e.code}")
    except OSError:
        return None


def c_reddit(args):
    from . import reddit
    s = args.sub
    if s == "plan":
        pl = reddit.plan()
        lines = [f"DRAFT {p['productId']:12} {p['draft']} more · subs: {', '.join(p['subreddits']) or '(find them)'}"
                 + (f" · keywords: {', '.join(p['keywords'])}" if p['keywords'] else "") + (f" · brief: {p['brief']}" if p['brief'] else "")
                 for p in pl["picks"]]
        lines.append(f"account: {pl['account'] or '(auto)'} · username: {pl['username'] or 'not set'}")
        out(args, pl, "\n".join(lines))
    elif s == "feedback":
        fb = reddit.feedback()
        out(args, fb, "\n".join(f"{f['key']:8} {f['status']:8} r/{f['subreddit']:20} {f['kind']:5} score={f['score']} comments={f['comments']} {f['title'][:60]}"
                                 + (f" · note: {f['note']}" if f['note'] else "") for f in fb) or "(no feedback yet)")
    elif s == "list":
        ls = reddit.items(args.product, args.status)
        out(args, ls, "\n".join(f"{i['key']:8} {i['status']:9} r/{i['subreddit']:20} {i['kind']:5} {(i['title'] or i['thread']['title'])[:70]}" for i in ls) or "(none)")
    elif s == "show":
        i = reddit.item(args.ref)
        out(args, i, json.dumps(i, indent=2, ensure_ascii=False))
    elif s == "add":
        body = args.body or (Path(args.body_file).read_text(encoding="utf-8") if args.body_file else "")
        i = reddit.add(args.product, args.kind, args.subreddit, body, args.why, actor=args.by or "community", title=args.title,
                       thread_url=args.thread_url, thread_title=args.thread_title, thread_author=args.thread_author,
                       thread_score=args.thread_score, thread_comments=args.thread_comments, thread_created=args.thread_created,
                       rules=args.rules, fit=args.fit, run_id=args.run)
        out(args, i, f"ok: {i['key']} r/{i['subreddit']} {i['kind']}")
    elif s == "edit":
        body = args.body or (Path(args.body_file).read_text(encoding="utf-8") if args.body_file else None)
        i = reddit.edit(args.ref, actor=args.by or "community", title=args.title, body=body)
        out(args, i, f"ok: {i['key']} edited")
    elif s == "skip":
        i = reddit.skip(args.ref, args.note)
        out(args, i, f"ok: {i['key']} skipped")
    elif s == "refresh":
        n = reddit.refresh()
        out(args, {"updated": n}, f"ok: {n} updated")
    elif s == "switch":
        cfg = reddit.set_product(args.product, on=args.state == "on", subreddits=args.subreddits, keywords=args.keywords,
                                 brief=args.brief, target=args.target)
        out(args, cfg["products"][args.product], f"ok: {args.product} Reddit {'on' if cfg['products'][args.product]['on'] else 'off'}")
    elif s == "settings":
        cfg = reddit.set_config(username=args.username, per_day=args.per_day, gap_minutes=args.gap)
        out(args, {k: cfg[k] for k in ("username", "per_day", "gap_minutes", "account")},
            f"username={cfg['username'] or '-'} per_day={cfg['per_day']} gap={cfg['gap_minutes']}m")


def c_crm(args):
    from . import crm
    s = args.sub
    if s == "plan":
        pl = crm.plan()
        lines = [f"FIND  {p['productId']:12} {p['find']} more (target {p['target']}){' kinds=' + ','.join(p['kinds']) if p['kinds'] else ''}"
                 + (f" · brief: {p['brief']}" if p['brief'] else "") for p in pl["picks"]]
        lines += [f"DRAFT {k}" for k in pl["draft"]] + [f"FOLLOW {k}" for k in pl["followUps"]]
        out(args, pl, "\n".join(lines) or "nothing to do: every pitch list is full, no drafts or follow-ups due")
    elif s == "feedback":
        fb = crm.feedback()
        out(args, fb, "\n".join(f"{f['key']:9} {f['action']:9} {f['person']} ({f['headline'][:50]}): {f['touch'][:160]}" for f in fb) or "(no feedback yet)")
    elif s == "list":
        ls = crm.leads(args.product, args.stage)
        out(args, ls, "\n".join(f"{l['key']:9} {l['stage']:10} {l['fit'] or '-':>2} {l['kind']:9} {l['person']['name']} · {l['person']['headline'][:60]}" for l in ls) or "(none)")
    elif s == "show":
        l = crm.lead(args.ref)
        out(args, l, json.dumps(l, indent=2, ensure_ascii=False))
    elif s == "add":
        l = crm.add(args.product, args.name, args.why, args.source_url, actor=args.by or "connector", headline=args.headline,
                    company=args.company, role=args.role, location=args.location, linkedin=args.linkedin, website=args.website,
                    email=args.email, x=args.x, kind=args.kind, fit=args.fit, angle=args.angle, run_id=args.run)
        out(args, l, f"ok: {l['key']} {l['person']['name']}")
    elif s == "draft":
        msg = args.message or (Path(args.message_file).read_text(encoding="utf-8") if args.message_file else "")
        l = crm.draft(args.ref, msg, actor=args.by or "connector", channel=args.channel, next_step=args.next_step)
        out(args, l, f"ok: {l['key']} {l['stage']}")
    elif s == "note":
        l = crm.note(args.ref, args.text, actor=args.by or "connector")
        out(args, l, f"ok: note on {l['key']}")
    elif s == "set":
        l = crm.update(args.ref, actor=args.by or "connector", kind=args.kind, fit=args.fit, why=args.why, angle=args.angle,
                       nextStep=args.next_step, nextDue=args.due)
        out(args, l, f"ok: {l['key']} updated")
    elif s == "move":
        l = crm.move(args.ref, args.action, args.note, actor="owner", due=args.due)
        out(args, l, f"ok: {l['key']} {l['stage']}")
    elif s == "switch":
        cfg = crm.set_product(args.product, on=args.state == "on", target=args.target, kinds=args.kinds, brief=args.brief)
        pc = cfg["products"][args.product]
        out(args, pc, f"ok: {args.product} pitch list {'on' if pc['on'] else 'off'} (target {pc['target']})")


def c_posts(args):
    from . import posts
    s = args.sub
    line = lambda p: (f"{p['key']:9} {p['status']:10} {p['format']:6} "
                      + (f"{p['score']}/10 " if p["score"] else "-/10 ")
                      + (f"@{p['scheduledAt'][:16].replace('T', ' ')} " if p["scheduledAt"] else "") + p["title"])
    if s == "plan":
        pl = posts.plan()
        img = pl["images"]
        return out(args, pl, "\n".join(
            [f"make {len(pl['picks'])} post(s), one at a time, in this order: "
             + (", ".join(f"{q['productId']} {q['kind']}" for q in pl["picks"]) or "(today's quota is done)")
             + "  (carousel = 2-10 slides in one post: repeat --file)",
             f"images: {img['provider']} · last status {img['status']}" + (f" ({img['note']})" if img["note"] else "")
             + (f" · checked {img['checkedAt']}" if img["checkedAt"] else "")]
            + [f"  {pid:11} " + ("ON HOLD (never scheduled by itself) · " if v.get("hold") else "")
               + ("POSTING · " if v.get("posting") else "")
               + "per day " + "/".join(f"{v['daily'][k]} {k}" for k in ("static", "carousel", "reel"))
               + " (made today " + "/".join(str(v['madeToday'].get(k, 0)) for k in ("static", "carousel", "reel")) + ") · "
               + (f"slots {' '.join(v['slots'])} · " if v.get("slots") else "")
               + f"switch {'ON (auto-schedule)' if v['switch'] else 'off (waits for the owner)'} · "
               f"{v['waiting']} waiting · style: {v['style'] or 'no brand kit'} · channels: {', '.join(v['channels']) or 'none'}\n"
               f"  {'':11} layout: {v['layout']} · don't reuse: {', '.join(v['avoidLayouts']) or '-'}\n"
               f"  {'':11} look at the last posts first: {' · '.join(r['key'] + ' ' + r['file'] for r in v['recent']) or '-'}"
               for pid, v in pl["products"].items()]
            + ["layouts: " + " · ".join(f"{k} ({d})" for k, d in pl["layouts"].items())]))
    if s == "list":
        ps = posts.posts(args.product, args.status)
        return out(args, ps, "\n".join(line(p) for p in ps) or "(no posts)")
    if s == "show":
        p = posts.post_get(args.ref)
        return out(args, p, "\n".join([line(p), "", p["caption"], "",
                                       f"media: {', '.join(str(posts.MEDIA / p['key'] / m['file']) for m in p['media'])}",
                                       f"concept: {p['concept']}", f"self score: {p['selfScore']}",
                                       f"owner: {p['score']}/10 {p['feedback']}" if p["score"] else "owner: not scored yet",
                                       f"results: {json.dumps(p['results'])}" if p["results"] else ""]).strip())
    if s == "reels":
        pl = posts.reels_plan()
        sc = lambda r: f"{r['score']}/10" if r["score"] else "-/10"
        lines = [f"make {len(pl['picks'])} reel(s), one at a time, for: "
                 f"{', '.join(pl['picks']) or '(reels off or no product in the rotation)'} · every {pl['everyHours']} h"]
        for pid, v in pl["products"].items():
            if pid not in pl["picks"]:
                continue
            lines.append(f"  {pid:11} " + ("ON HOLD · " if v["hold"] else "") + f"last reel: {v['lastReel'] or 'never'}")
            lines.append(f"  {'':11} its last reels: " + (" · ".join(
                f"{r['key']} {sc(r)} {r['title']}" + (f" (→ {r['note']})" if r["note"] else "") for r in v["recentReels"]) or "-"))
            lines.append(f"  {'':11} best posts to turn into motion: " + (" · ".join(
                f"{r['key']} {sc(r)} {r['title']} {r['file']}" for r in v["best"]) or "-"))
        return out(args, pl, "\n".join(lines))
    if s == "feedback":
        f = posts.feedback(args.product, kind="reel" if args.reels else ("image" if args.images else None))
        fmt = lambda x: f"  {x['key']:9} {x['score']}/10 (self {x['selfScore'] or '-'}) {x['title']}" + (f"\n            → {x['feedback']}" if x["feedback"] else "")
        return out(args, f, "\n".join(
            [f"{f['count']} scored · avg last 10: {f['avgRecent']} · before: {f['avgBefore']} · {f['unscored']} not scored yet"]
            + [f"  {k}: avg {v['avg']} over {v['n']}" for k, v in f["perProduct"].items()]
            + ["best:"] + [fmt(x) for x in f["best"]] + ["worst:"] + [fmt(x) for x in f["worst"]]
            + ["recent:"] + [fmt(x) for x in f["recent"]]))
    if s == "render":
        f = posts.render(args.html, args.out, args.format, args.scale)
        return out(args, {"file": str(f)}, f"ok: {f}")
    if s == "add":
        caption = Path(args.caption_file).read_text(encoding="utf-8") if args.caption_file else (args.caption or "")
        p = posts.post_add(args.product, args.title, caption, args.file, args.format, concept=args.concept or "",
                           notes=args.notes or "", image_source=args.image_source or "", self_score=args.self_score,
                           run_id=args.run, actor=args.by or "designer", auto_schedule=False, layout=args.layout)
        pc = posts.config()["products"].get(args.product, {})
        if pc.get("switch") and not pc.get("hold") and p["channelIds"]:  # switch on: schedule through the dashboard (Facebook fetches the image right away)
            try:
                p = _server_post(f"/api/posts/{p['id']}/schedule", {}) or posts.schedule(p["key"], actor=args.by or "designer")
            except GtmError as e:
                db.log(args.product, f"{p['key']} made, but couldn't be scheduled: {e}", actor=args.by or "designer",
                       action="post", entity=None)
        return out(args, p, line(p))
    if s == "set":
        caption = Path(args.caption_file).read_text(encoding="utf-8") if args.caption_file else args.caption
        p = posts.post_update(args.ref, actor=args.by or "designer", title=args.title, caption=caption,
                              concept=args.concept, notes=args.notes)
        return out(args, p, line(p))
    if s == "score":
        p = posts.score(args.ref, args.value, args.note or "")
        return out(args, p, line(p))
    if s == "schedule":  # Facebook fetches the image during the call: only the dashboard keeps the media tunnel open
        p = _server_post(f"/api/posts/{posts.post_get(args.ref)['id']}/schedule", {"at": args.at})
        p = p or posts.schedule(args.ref, at=args.at, actor=args.by or "owner")
        return out(args, p, line(p))
    if s in ("unschedule", "reject"):
        fn = {
              "unschedule": lambda: posts.unschedule(args.ref, actor=args.by or "owner"),
              "reject": lambda: posts.reject(args.ref, actor=args.by or "owner")}[s]
        p = fn()
        return out(args, p, line(p))
    if s == "publish":
        p = _server_post(f"/api/posts/{posts.post_get(args.ref)['id']}/publish", {})
        p = p or posts.publish(args.ref, actor=args.by or "owner")
        return out(args, p, line(p) + "".join(f"\n  {v.get('platform')}: {v.get('state')} {v.get('link') or v.get('error') or ''}"
                                              for v in p["results"].values()))
    if s == "images":
        img = posts.note_images(args.status, args.note or "")
        return out(args, img, f"images: {img['status']} {img['note']}")
    if s == "switch":
        cfg = posts.set_product(args.product, switch=args.state == "on")
        return out(args, cfg["products"][args.product], f"{args.product}: post switch {args.state}")
    if s == "hold":
        cfg = posts.set_product(args.product, hold=args.state == "on")
        return out(args, cfg["products"][args.product],
                   f"{args.product}: " + ("on hold: posts are made but never scheduled by themselves" if args.state == "on"
                                          else "hold off: the 48 h auto-accept and the switch apply again"))
    if s == "daily":
        parse = lambda t: {k.strip(): int(v) for k, v in (x.split("=") for x in t.split(",") if x.strip())}
        if args.target and args.mix:
            if args.target in ("default", "idle"):
                posts.set_config(**{"daily" if args.target == "default" else "idle_daily": parse(args.mix)})
            else:
                posts.set_product(args.target, daily={} if args.mix == "reset" else parse(args.mix))
        if args.day_start or args.day_end:
            posts.set_config(day_start=args.day_start, day_end=args.day_end)
        cfg = posts.config()
        rows = {p["id"]: {"posting": posts.posting(p["id"], cfg), "daily": posts.daily_mix(p["id"], cfg),
                          "custom": bool((cfg["products"].get(p["id"]) or {}).get("daily")),
                          "slots": posts.slot_times(p["id"], cfg) if posts.posting(p["id"], cfg) else []}
                for p in db.products() if (cfg["products"].get(p["id"]) or {}).get("on")}
        fmt = lambda m: "/".join(f"{m[k]} {k}" for k in ("static", "carousel", "reel"))
        return out(args, {"default": cfg["daily"], "idle": cfg["idle_daily"], "products": rows}, "\n".join(
            [f"default (posting products): {fmt(cfg['daily'])} · not posting yet: {fmt(cfg['idle_daily'])} · "
             f"slots spread {cfg['day_start']}-{cfg['day_end']}"]
            + [f"  {pid:14} {'posting' if v['posting'] else 'drafts  '} {fmt(v['daily'])}{' (own mix)' if v['custom'] else ''}"
               + (f" · slots {' '.join(v['slots'])}" if v["slots"] else "") for pid, v in rows.items()]))
    if s == "rotation":
        cfg = posts.set_product(args.product, on=args.state == "on")
        return out(args, cfg["products"][args.product], f"{args.product}: {'in' if args.state == 'on' else 'out of'} the posts rotation")
    if s == "settings":
        cfg = posts.set_config(enabled=None if args.enabled is None else args.enabled == "on", every_hours=args.every,
                               per_run=args.per_run, times=args.times.split(",") if args.times else None,
                               lead_hours=args.lead)
        if args.reels is not None or args.reels_every or args.reels_per_run:
            rc = dict(cfg["reels"])
            if args.reels is not None: rc["enabled"] = args.reels == "on"
            if args.reels_every: rc["every_hours"] = args.reels_every
            if args.reels_per_run: rc["per_run"] = args.reels_per_run
            cfg = posts.set_config(reels=rc)
        return out(args, cfg, json.dumps({k: cfg[k] for k in ("enabled", "every_hours", "per_run", "times", "lead_hours", "reels")}))
    if s == "channels":
        cs = posts.channels(args.product)
        return out(args, cs, "\n".join(f"#{c['id']:<3} {c['productId']:11} {c['platform']:9} {c['via']:8} {c['handle'] or c['name']}"
                                       f" {'' if c['enabled'] else '(off)'} account={c['account'] or '-'} id={c['externalId'] or '-'}"
                                       for c in cs) or "(no channels)")
    if s == "channel":
        if args.action == "add":
            c = posts.channel_add(args.product, args.platform, args.name or args.handle or args.platform, via=args.via,
                                  account=args.account or "", external_id=args.external or "", handle=args.handle or "")
        elif args.action == "remove":
            posts.channel_remove(args.product)
            return out(args, {"ok": True}, "removed")
        else:
            c = posts.channel_set(args.product, name=args.name, handle=args.handle, account=args.account,
                                  externalId=args.external, enabled=None if args.enable is None else args.enable == "on")
        return out(args, c, f"#{c['id']} {c['productId']} {c['platform']} via {c['via']}: {c['handle'] or c['name']}")
    if s == "discover":
        d = posts.discover()
        lines = [f"composio {k}: " + (", ".join(f"{a['id']} {a['info']}" for a in v) or "-") for k, v in d["composio"].items()]
        lines += [f"buffer {b['service']}: {b['id']} {b['displayName'] or b['name']}" + (" (DISCONNECTED)" if b["isDisconnected"] else "")
                  for b in d["buffer"]] + [f"error: {e}" for e in d["errors"]]
        return out(args, d, "\n".join(lines))


def c_chat(args):
    from . import team
    if args.sub == "reply":
        text = Path(args.file).read_text(encoding="utf-8") if args.file else (args.text or sys.stdin.read())
        m = team.say(text, author=args.by or "reporter")
        return out(args, m, f"ok: replied as {m['author']}")
    ms = team.messages(30)
    open_ids = {m["id"] for m in team.unanswered()}
    lines = [f"{'→ ' if m['id'] in open_ids else '  '}#{m['id']} {m['author']:10} {m['createdAt'][5:16]} {m['body'][:300]}" for m in ms]
    out(args, {"messages": ms, "unanswered": sorted(open_ids)},
        "\n".join(lines) + ("\n(→ = waiting for your reply)" if open_ids else "") if lines else "(no messages)")


def c_learn(args):
    from . import team
    r = team.learn(args.product, args.text, kind=args.kind, source=args.source, author=args.by or AGENT)
    out(args, r, f"ok: learning {r['id']} saved")


def c_learnings(args):
    from . import team
    rs = team.learnings(args.product)
    out(args, rs, "\n".join(f"#{r['id']:<3} [{r['kind']}] ({r['productId']}) {r['text']}" + (f"  ← {r['source']}" if r["source"] else "")
                            for r in rs) or "(nothing learned yet)")


def c_copy(args):
    from . import copycheck
    if args.sub == "template":
        print(json.dumps(copycheck.TEMPLATE, indent=2, ensure_ascii=False))
        return
    if not args.file:
        raise GtmError("gtm copy check SCRIPT.json")
    rep = copycheck.check_file(args.file)
    out(args, rep, copycheck.render(rep))
    if not rep["pass"]:
        raise GtmError("the script doesn't pass yet: fix the ✗ lines, then check again")


def c_forget(args):
    from . import team
    out(args, team.unlearn(args.id, author=args.by or AGENT), "ok: forgotten")


def c_alerts(args):
    from . import team
    if args.sub == "scan":
        new = team.scan()
        return out(args, new, "\n".join(f"#{a['id']} [{a['kind']}] {a['text']}" for a in new) or "(nothing new)")
    if args.sub in ("done", "dismiss"):
        if not args.id:
            raise GtmError("give the alert id")
        a = team.alert_close(args.id, args.note, by=args.by or "analyst", status="done" if args.sub == "done" else "dismissed")
        return out(args, a, f"ok: alert {a['id']} {a['status']}")
    rs = team.alerts(None if args.sub == "all" else "open")
    out(args, rs, "\n".join(f"#{a['id']} [{a['kind']}] {a['status']:9} {a['text']}" + (f" → {a['note']}" if a["note"] else "")
                            for a in rs) or "(no open alerts)")


def c_team(args):
    from . import team
    rs = team.roster()
    out(args, rs, "\n".join(f"{r['name']:11} {'WORKING: ' + r['step'] if r['working'] else 'idle':50} "
                            f"{r['actionsThisWeek']} actions this week" for r in rs))


def c_report(args):
    text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    r = db.report_add(args.product, args.kind, text, title=args.title or "", actor=args.by or AGENT)
    out(args, r, f"ok: report {r['id']} ({r['title']})")


def c_log(args):
    db.log(args.product, args.text, actor=args.by or AGENT, action=args.action, entity=args.entity)
    out(args, {"ok": True}, "ok")


def c_run(args):
    if args.sub == "start":
        import os  # inside a T3 thread MonkeyGTM started, this returns the run it registered at launch
        r = db.run_start(args.job, agent=args.by or "", thread=os.environ.get("T3CODE_THREAD_ID", ""))
        out(args, r, str(r["id"]))
    elif args.sub == "step":
        from . import team
        s = team.run_step(args.id, args.text, agent=args.by or "", entity=args.entity or "")
        out(args, s, "ok")
    elif args.sub == "finish":
        r = db.run_finish(args.id, "failed" if args.failed else "ok", args.summary or "")
        out(args, r, f"ok: run {r['id']} {r['status']}")
    elif args.sub == "stop":
        from . import control
        r = control.stop_run(args.id, actor="owner")
        out(args, r, f"ok: run {r['id']} stopped (the agent stops at its next step)")
    elif args.sub == "next":
        from . import trigger
        job = trigger.next_job()
        out(args, {"job": job}, job)
    elif args.sub == "list":
        rs = db.runs()
        out(args, rs, "\n".join(f"{r['id']:4} {r['job']:8} {r['status']:8} {r['startedAt']} {r['summary']}"
                                for r in rs) or "(no runs)")


def c_secret(args):
    from . import secrets
    if args.sub == "set":
        secrets.set(args.name, sys.stdin.readline())
        out(args, {"ok": True}, f"ok: {args.name} set ({secrets.masked(args.name)})")
    elif args.sub == "remove":
        secrets.remove(args.name)
        out(args, {"ok": True}, f"ok: {args.name} removed")
    else:
        ns = secrets.names()
        out(args, ns, "\n".join(f"{n}: {secrets.masked(n)}" for n in ns) or "(no secrets)")


def c_tools(args):
    from . import toolbox
    d = toolbox.summary(force=True)

    def line(i):
        u = i["usage"]
        return (f"{i['kind']:7} {i['id']:24} used {u['count']:>3}x" + (f" (last {u['last'][:10]})" if u["last"] else "")
                + (f" · in {', '.join(i['wiredIn'])}" if i.get("wiredIn") else ""))
    items = d["jobs"] + d["skills"] + d["mcps"] + d["plugins"] + d["services"]
    if not args.all:
        items = [i for i in items if i["kind"] == "job" or i.get("wiredIn") or i["usage"]["count"]]
    lines = [line(i) for i in items]
    lines += [f"pack    {p['name']}: {len(p['members'])} skills, {p['used']} used, {p['count']} mentions" for p in d["packs"]]
    out(args, d, "\n".join(lines))


def c_composio(args):
    from . import composio, secrets
    if args.sub == "key":
        secrets.set("composio-consumer-key", sys.stdin.readline())
        out(args, {"ok": True}, f"ok: Composio consumer key set ({secrets.masked('composio-consumer-key')})")
    elif args.sub == "status":
        obj = {"mode": composio.mode(), "consumerKey": secrets.masked("composio-consumer-key")}
        out(args, obj, f"mode: {obj['mode']} (Composio Connect MCP with your consumer key)\nconsumer key: {obj['consumerKey']}")
    elif args.sub == "accounts":
        tks = [t.strip() for t in (args.toolkit or "google_analytics,google_search_console,metaads,googleads,supabase,stripe,lemlist").split(",") if t.strip()]
        res = composio.connections(tks)
        lines = []
        for tk, r in res.items():
            if not r["accounts"]:
                lines.append(f"{tk:24} not connected")
            for acc in r["accounts"]:
                lines.append(f"{tk:24} {acc['status']:8} {acc['id']:36} {acc['info']}")
        out(args, res, "\n".join(lines) or "(nothing)")
    elif args.sub == "search":
        d = composio.search(args.use_case)
        lines = [f"tools: {', '.join(d['primary']) or 'none found'}",
                 "connected: " + (", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in d["connected"].items()) or "-")]
        lines += [f"  {k}: {v}" for k, v in d["notes"].items() if v]
        lines += ["pitfalls:"] + [f"  - {p}" for p in d["pitfalls"][:5]] if d["pitfalls"] else []
        return out(args, d, chr(10).join(lines))
    elif args.sub == "exec":
        data = composio.execute(args.slug, json.loads(args.args or "{}"), args.account or "")
        print(json.dumps(data, indent=2, ensure_ascii=False)[:20000])

def c_source(args):
    from . import growth
    if args.sub == "types":
        ts = growth.connectors.public_types()
        out(args, ts, "\n".join(f"{t['type']:14} {t['via']:9} {t['label']}  fields: "
                                 + ", ".join(f["key"] for f in t["fields"]) for t in ts))
    elif args.sub == "list":
        ss = growth.sources(args.product)
        lines = [f"{s['id']:3} {s['productId']:8} {s['type']:13} {s['lastStatus']:7} {'on ' if s['enabled'] else 'off'} "
                 f"{s['name']}" + (f"  ! {s['lastError']}" if s["lastError"] else "") for s in ss]
        out(args, ss, "\n".join(lines) or "(no sources)")
    elif args.sub == "add":
        s = growth.source_add(args.product, args.type, args.name or "", json.loads(args.config or "{}"),
                              actor=args.by or "agent")
        out(args, s, f"ok: source {s['id']} added ({s['name']})")
    elif args.sub == "set":
        s = growth.source_update(args.id, actor=args.by or "agent", name=args.name,
                                 enabled=None if args.enable is None else args.enable == "on",
                                 config=json.loads(args.config) if args.config else None)
        out(args, s, f"ok: source {s['id']} updated")
    elif args.sub == "remove":
        growth.source_remove(args.id, actor=args.by or "agent")
        out(args, {"ok": True}, f"ok: source {args.id} removed")


def c_sync(args):
    from . import growth
    res = growth.sync(product_id=args.product, source_id=args.source, days=args.days, actor=args.by or "agent")
    lines = [("ok   " if r["ok"] else "FAIL ") + f"{r['source']}: " + (f"{r['rows']} values" if r["ok"] else r["error"])
             for r in res]
    out(args, res, "\n".join(lines) or "(no enabled sources)")


def c_value(args):
    from . import growth
    r = growth.manual_value(args.product, args.metric, args.value, args.date, actor=args.by or "agent")
    out(args, r, f"ok: {args.product} {r['metric']} = {r['value']:g} on {r['date']}")


def c_analytics(args):
    from . import growth
    a = growth.analytics(args.product, args.days)

    def fmt(v):
        return "-" if v is None else f"{v:,.2f}".rstrip("0").rstrip(".")
    lines = [f"{a['start']} -> {a['end']} ({a['days']} days)"]
    for m in a["metrics"]:
        d = "" if m["delta"] is None else f"  {m['delta'] * 100:+.0f}%"
        lines.append(f"  {m['label']:24} {fmt(m['current']):>12}{d}")
    if not a["metrics"]:
        lines.append("  (no data yet)")
    out(args, a, "\n".join(lines))


def c_webhook(args):
    from . import trigger
    if args.sub == "set":
        trigger.set_url(sys.stdin.readline())
        out(args, {"ok": True}, f"ok: webhook set ({trigger.masked()})")
    elif args.sub == "clear":
        trigger.clear(); out(args, {"ok": True}, "ok: webhook cleared")
    else:
        out(args, {"webhook": trigger.masked()}, f"webhook: {trigger.masked()}")


def c_trigger(args):
    from . import trigger
    r = trigger.trigger(args.job, actor="cli", task=args.task)
    url = (r.get("run") or {}).get("threadUrl") or ""
    out(args, r, f"ok: {r.get('task') or args.job} run started in T3" + (f": {url}" if url else ""))


def c_migrate(args):
    """Import the v1 JSON state (products/, parked/, state/inbox.json, experiments.json, reports/, activity)."""
    root = db.ROOT
    if db.products():
        raise GtmError("database already has products; migrate runs once on an empty database")
    meta = {}  # {folder: (name, key prefix, url)} for a product whose name differs from its folder
    legacy = {}
    for folder, status in (("products", "active"), ("parked", "parked")):
        for d in sorted((root / folder).glob("*/brief.md")):
            pid = d.parent.name
            name, prefix, url = meta.get(pid, (pid.title(), "", ""))
            db.product_add(pid, name, prefix=prefix, url=url, status=status)
            exps = d.parent / "experiments.json"
            if exps.exists():
                for e in json.loads(exps.read_text(encoding="utf-8")):
                    p = db.project_add(pid, e["title"], actor="migrate", kind="experiment",
                                       status={"running": "active", "kill": "killed", "scale": "active",
                                               "iterate": "active"}.get(e["status"], e["status"])
                                       if e["status"] in ("planned", "running", "kill", "iterate", "scale", "done")
                                       else "planned",
                                       channel=e.get("channel", ""), hypothesis=e.get("hypothesis", ""),
                                       metric=e.get("metric", ""), description=(
                                           f"**Target:** {e['target']}\n\n**Budget:** {e.get('budget', '')}\n\n"
                                           f"**Window:** {e.get('window', '')}").strip(),
                                       decision=e.get("decision", ""), legacyId=e["id"])
                    legacy[(pid, e["id"])] = p["key"]
    inbox = root / "state" / "inbox.json"
    n_dec = n_rep = 0
    if inbox.exists():
        for it in json.loads(inbox.read_text(encoding="utf-8"))["items"]:
            if it["kind"] == "report":
                db.report_add(it["product"], "daily", it["body"], title=it["title"], actor=it.get("agent") or "reporter")
                n_rep += 1
                continue
            if it["kind"] != "decide":
                continue
            d = db.decision_add(it["product"], it["title"], body=it["body"],
                                options=[(o["key"], o["label"]) for o in it["options"]], reco=it.get("reco", ""),
                                why=it.get("why", ""), effort=it.get("effort", ""), impact=it.get("impact", ""),
                                project=legacy.get((it["product"], it.get("exp"))), actor=it.get("agent") or "strategist")
            if it["status"] in ("answered", "resolved") and it.get("answer"):
                db.decision_answer(d["key"], it["answer"]["choice"], it["answer"].get("note", ""))
            n_dec += 1
    for f in (root / "state" / "inbox.json", *(root / "products").glob("*/experiments.json"),
              *(root / "parked").glob("*/experiments.json")):
        if f.exists():
            f.rename(f.with_suffix(".json.migrated"))
    out(args, {"products": len(db.products()), "projects": len(legacy), "decisions": n_dec, "reports": n_rep},
        f"ok: migrated {len(db.products())} products, {len(legacy)} projects, {n_dec} decisions, {n_rep} reports")


def c_triage(args):
    from . import triage
    if args.sub == "verdict":
        v = triage.verdict(args.key, args.verdict, args.why, how=args.how or "", agent=args.agent or "builder",
                           unlock=args.unlock or "", by=args.by or "chaser")
        return out(args, v, f"ok: {v['key']} -> {v['verdict']}" + (f" ({v['agent']})" if v["agent"] else ""))
    p = triage.plan()
    lines = [f"CHECK {t['key']:8} {t['title']}" for t in p["check"]] or ["nothing to check: every Your-move task has a verdict"]
    lines += [f"done  {r['key']:8} {r['verdict']:6} {r['why'][:90]}" for r in p["recent"][-10:]]
    out(args, p, chr(10).join(lines))


def c_chaser(args):
    from . import chaser
    if args.sub in ("on", "off"):
        chaser.set_config(enabled=args.sub == "on")
    elif args.sub == "set":
        chaser.set_config(channels=args.channels.split(",") if args.channels else None, morning=args.morning,
                          evening=args.evening, chase_every_hours=args.every, max_chases=args.max_chases,
                          daily_max=args.count, daily_minutes=args.minutes,
                          days=args.days.split(",") if args.days else None)
    elif args.sub == "quiet":
        chaser.quiet(hours=args.hours, until=args.until)
    elif args.sub == "loud":
        chaser.set_config(quiet_until="")
    elif args.sub == "test":
        sent = chaser.test(args.channel)
        return out(args, {"ok": True, "sent": sent}, f"ok: the Chaser reached you on {', '.join(sent)}")
    elif args.sub == "repick":
        chaser.redo_today()
    elif args.sub == "tick":
        sent = chaser.tick()
        return out(args, {"sent": sent}, f"sent: {sent or 'nothing due'}")
    s = chaser.status()
    t = s["today"]
    ready = ", ".join(f"{c}{'' if s['ready'][c] else ' (not set up)'}" for c in s["channels"])
    week = "".join({"kept": "#", "missed": "x", "clean": "o"}.get(r or "", ".") for r in s["week"])
    lines = [f"chaser: {'on' if s['on'] else 'off'} · via {ready} · {s['morning']} pick, chase every "
             f"{s['chaseEveryHours']:g} h (max {s['maxChases']}), {s['evening']} scorecard"
             + (f" · quiet until {s['quietUntil']}" if s["quietUntil"] else ""),
             f"today: {', '.join(t['picked']) or 'not picked yet'}"
             + (f" · done {', '.join(t['done']) or 'none'} · open {', '.join(t['open']) or 'none'} · chased {t['chases']}x"
                if t["picked"] else "") + (f" · {t['result']}" if t["result"] else ""),
             f"streak {s['streak']} (best {s['best']}) · cleared {s['cleared']} · last 7 days {week} · "
             f"{s['waiting']} waiting on you"]
    out(args, s, chr(10).join(lines))


def c_notify(args):
    from . import notify
    if args.sub == "on" or args.sub == "off":
        notify.set_config(enabled=args.sub == "on")
    elif args.sub == "set":
        notify.set_config(times=args.times.split(",") if args.times else None)
    elif args.sub == "test":
        subject = notify.send_now()
        return out(args, {"ok": True, "subject": subject}, f"ok: emailed {notify.status()['to']}: {subject}")
    elif args.sub == "send":
        first = notify.agent_note(args.text, args.by or "agent")
        return out(args, {"ok": True}, f"ok: emailed the owner: {first}")
    s = notify.status()
    out(args, s, f"reminder email: {'on' if s['enabled'] else 'off'} · to {s['to']} · at {', '.join(s['times'])}"
                 f" · last sent {s['last'] or 'never'}")


def c_serve(args):
    from .server import serve
    serve(args.host, args.port, schedule=not args.no_schedule)


def _control_text(s: dict) -> str:
    from .db import AGENTS
    if s["paused"]:
        line = "agents: PAUSED " + (f"until {s['until']}" if s["until"] else "until you resume") + "  (gtm resume)"
    else:
        line = "agents: working"
    if s["off"]:
        line += "\n  off: " + ", ".join(AGENTS[a]["name"] + (f" until {v['until']}" if v["until"] else "")
                                       for a, v in s["off"].items() if a in AGENTS)
    return line


def c_pause(args):
    from . import control
    s = control.pause(minutes=args.minutes, until=args.until, note=args.note or "", actor="owner")
    out(args, s, _control_text(s))


def c_resume(args):
    from . import control
    s = control.resume(actor="owner")
    out(args, s, _control_text(s))


def c_agent(args):
    from . import control
    if args.sub == "status":
        s = control.status()
    else:
        s = control.set_agent(args.agent or "", args.sub == "on", minutes=args.minutes, until=args.until, actor="owner")
    out(args, s, _control_text(s))


def _usd(v: float) -> str:
    return f"${v:,.0f}" if abs(v) >= 10 else f"${v:,.2f}"


def _budget_text(b: dict | None, short: bool = False) -> str:
    """The Claude budget in a few lines (gtm/budget.py). Dollars are plan usage priced as API dollars."""
    if not b:
        return "claude budget: unknown"
    if b["limit"]:
        head = f"claude budget: {b['limit']['kind'].upper()} LIMIT reached, agents wait until {b['limit']['until'][11:16]} and then carry on"
    elif not b["enabled"]:
        head = "claude budget: off (runs never wait for it; a reached limit still stops them)"
    elif not b["ready"]:
        head = "claude budget: first scan of the transcripts running (about a minute)"
    else:
        head = "claude budget: " + (b["hold"] if b["hold"] else "ok")
    if short or not b["ready"]:
        return head
    jobs = " · ".join(f"{j} {_usd(v)}" for j, v in list(b["byJob"].items())[:6]) or "nothing yet"
    return "\n".join([
        head,
        f"  agents  {_usd(b['agentsWeek'])} this week of a {_usd(b['agentsShare'])} share (pace now {_usd(b['paceNow'])}) · today {_usd(b['agentsToday'])}",
        f"  you     {_usd(b['ownerWeek'])} this week · today {_usd(b['ownerToday'])} · last hour {_usd(b['ownerLastHour'])}"
        f" (scheduled runs yield above {_usd(b['ownerBusy'])}/h)",
        f"  by job  {jobs}",
        f"  week    resets {b['weekResetAt']} (next {b['weekReset'][:16].replace('T', ' ')}) · plan usage priced as API dollars,"
        f" from the transcripts, scanned {str(b['scannedAt'] or 'never')[11:16]}"])


def c_budget(args):
    """The owner's Claude budget: what agents and the owner used this week, and why runs wait."""
    from . import budget
    if args.sub == "set":
        budget.set_config(agents_week=args.agents_week, owner_busy=args.owner_busy, week_reset=args.week_reset,
                          enabled=True if args.on else (False if args.off else None))
    elif args.sub == "scan":
        budget.scan()
    elif args.sub == "clear":
        budget.clear(actor="owner")
    b = budget.status()
    out(args, b, _budget_text(b))


def c_schedule(args):
    from . import scheduler
    if args.sub in ("on", "off"):
        scheduler.set_config(enabled=args.sub == "on")
    elif args.sub == "set":
        cur = scheduler.config()
        weekly = None
        if args.weekly_day or args.weekly_time:
            weekly = {"day": args.weekly_day or cur["weekly"]["day"], "time": args.weekly_time or cur["weekly"]["time"]}
        scheduler.set_config(daily=args.daily, weekly=weekly, work_every_hours=args.work_every,
                             work_times=args.work_times.split(",") if args.work_times else None,
                             autopilot=None if args.autopilot is None else args.autopilot == "on",
                             chain=None if args.chain is None else args.chain == "on", max_work_runs=args.max_runs,
                             active_hours=args.active.split("-") if args.active else None, watch=args.watch,
                             wake_on_reply=None if args.wake is None else args.wake == "on",
                             models=dict(_pair(m) for m in args.model) if args.model else None)
    s = scheduler.status()
    from . import t3
    short = {"claude-opus-5-5": "opus", "claude-sonnet-5-5": "sonnet", "claude-haiku-5-5": "haiku"}
    models = " · ".join(f"{j} {short.get(m, m)}" for j, m in t3.models().items())
    c, st = s["config"], s["state"]
    lines = [_control_text(s["control"]),
             f"schedule: {'on' if c['enabled'] else 'off'}" + ("" if s["webhook"] else " (no webhook set: nothing will run)"),
             f"  wake    {'on' if c['wake_on_reply'] else 'off'}: a work run starts ~20 s after you reply",
             f"  watch   {c['watch']} sync + scan      last scan: {st.get('scan', 'never')}, watch run: {st.get('watch', 'never')}",
             f"  daily   {c['daily']}            last: {st.get('daily', 'never')}",
             f"  weekly  {c['weekly']['day']} {c['weekly']['time']}        last: {st.get('weekly', 'never')}",
             f"  work    at {', '.join(c['work_times'])} (autopilot {'on' if c['autopilot'] else 'off'})"
             + (f", and every {c['work_every_hours']}h if queued" if c['work_every_hours'] else "")
             + f"   last: {st.get('work', 'never')}",
             f"  chain   {'on' if c['chain'] else 'off'}: the next run starts right away while doable work is left"
             f" (max {c['max_work_runs']} a day)",
             f"  active  {'-'.join(c['active_hours'])}",
             f"  health  {s['health']['checked']} pages checked {s['health']['checkedAt'] or 'never'}"
             + (f", {len(s['health']['down'])} DOWN" if s["health"]["down"] else ", all up" if s["health"]["checkedAt"] else ""),
             f"  backup  " + (f"{s['backup']['day']} ({s['backup']['count']} kept)" if s["backup"] else "none yet"),
             f"  models  {models}",
             _budget_text(s.get("budget"), short=True)]
    out(args, s, "\n".join(lines))


def _pair(text: str) -> tuple[str, str]:
    job, _, model = str(text).partition("=")
    if not job.strip() or not model.strip():
        raise GtmError(f"--model takes job=model (work=opus, posts=sonnet, daily=default), got {text!r}")
    return job.strip(), model.strip()


# ------------------------------------------------------------------ parser

def c_images(args) -> None:
    from . import images
    if args.sub == "budget":
        on = True if args.on else (False if args.off else None)
        b = images.set_budget(args.monthly, args.daily, args.per_run, on)
        return out(args, b, f"paid images {'on' if b['enabled'] else 'OFF'}: ${b['monthly']}/month, ${b['daily']}/day, {b['per_run']} per run")
    if args.sub == "generate":
        if not (args.prompt and args.out):
            raise GtmError("generate needs --prompt and --out")
        r = images.generate(args.prompt, args.out, ratio=args.ratio, model=args.model or images.DEFAULT_MODEL,
                            run=args.run or "", product=args.product or "", refs=args.ref or [])
        return out(args, r, f"ok: {r['out']} (${r['cost']:.4f}); month ${r['month']:.2f}/${r['monthly']:.2f}, today ${r['today']:.2f}/${r['daily']:.2f}")
    if args.sub == "check":
        price = images.check(args.model or images.DEFAULT_MODEL, args.run or "")
        return out(args, {"ok": True, "price": price}, f"ok: next image costs ${price:.4f}")
    s = images.spend()
    out(args, s, (f"paid images {'on' if s['enabled'] else 'OFF'} · key {'set' if s['keySet'] else 'MISSING'} · {s['model']} at ${s['price']}/image (1K) · "
                  f"month ${s['month']:.2f} of ${s['monthly']:.2f} ({s['imagesMonth']} images, {s['failedMonth']} failed, free) · "
                  f"today ${s['today']:.2f} of ${s['daily']:.2f} · max {s['perRun']} per run"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gtm", description="GTM factory: agents work through this CLI, the owner decides on the dashboard.")
    p.add_argument("--json", action="store_true", help="print JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    def by(x):
        x.add_argument("--by", help="who is acting (agent name, e.g. strategist, builder)")

    # product
    pr = sub.add_parser("product", help="products"); ps = pr.add_subparsers(dest="sub", required=True)
    ps.add_parser("list")
    a = ps.add_parser("add"); a.add_argument("id"); a.add_argument("--name", required=True)
    a.add_argument("--prefix"); a.add_argument("--url"); a.add_argument("--status", default="active", choices=["active", "parked"])
    s = ps.add_parser("set"); s.add_argument("id"); s.add_argument("--status", choices=["active", "parked"])
    s.add_argument("--name"); s.add_argument("--url"); s.add_argument("--repo"); s.add_argument("--tagline")
    s.add_argument("--stage", choices=[*db.STAGES, ""]); s.add_argument("--pricing"); s.add_argument("--icp")
    s.add_argument("--description"); s.add_argument("--goal-metric"); s.add_argument("--goal-target")
    s.add_argument("--goal-due"); s.add_argument("--goal-note"); s.add_argument("--budget"); by(s)
    sh = ps.add_parser("show"); sh.add_argument("id")
    x = ps.add_parser("review", help="code changes go to a review branch for someone to check (on) or ship on autopilot (off); no state = show")
    x.add_argument("id"); x.add_argument("state", nargs="?", choices=["on", "off"]); x.add_argument("--branch")
    x.add_argument("--base", help="the branch the review PR targets (default: the repo's default branch)")
    x.add_argument("--reviewer", help="GitHub username"); x.add_argument("--note"); by(x)
    x = ps.add_parser("new", help="add a product with its research files, and kick off its research")
    x.add_argument("name"); x.add_argument("--url", default=""); x.add_argument("--repo", default="")
    x.add_argument("--prefix", default=""); x.add_argument("--no-research", action="store_true")
    x = ps.add_parser("setup", help="what each product still needs"); x.add_argument("id", nargs="?")
    x = ps.add_parser("kickoff", help="a To-do task to research it and pitch its first experiments"); x.add_argument("id")
    x = ps.add_parser("park"); x.add_argument("id")
    x = ps.add_parser("activate"); x.add_argument("id")
    x = ps.add_parser("remove", help="delete a product added by mistake (refused once it has work)"); x.add_argument("id")
    pr.set_defaults(fn=c_product)

    # project
    pj = sub.add_parser("project", help="projects (experiments, campaigns, ongoing channels)")
    pjs = pj.add_subparsers(dest="sub", required=True)
    l = pjs.add_parser("list"); l.add_argument("--product")
    sh = pjs.add_parser("show"); sh.add_argument("ref")
    for name in ("add", "set"):
        x = pjs.add_parser(name)
        if name == "add":
            x.add_argument("product"); x.add_argument("name")
        else:
            x.add_argument("ref"); x.add_argument("--name"); x.add_argument("--decision")
        x.add_argument("--kind", choices=db.PROJECT_KINDS); x.add_argument("--status", choices=db.PROJECT_STATUSES)
        x.add_argument("--health", choices=[*db.HEALTH, ""]); x.add_argument("--channel"); x.add_argument("--hypothesis")
        x.add_argument("--description"); x.add_argument("--description-file"); x.add_argument("--metric")
        x.add_argument("--unit"); x.add_argument("--baseline"); x.add_argument("--target")
        x.add_argument("--start", help="YYYY-MM-DD"); x.add_argument("--due", help="YYYY-MM-DD"); by(x)
    pj.set_defaults(fn=c_project)

    m = sub.add_parser("metric", help="record a project metric value")
    m.add_argument("project"); m.add_argument("value"); m.add_argument("--date"); m.add_argument("--note")
    m.add_argument("--source"); by(m); m.set_defaults(fn=c_metric)

    # task
    tk = sub.add_parser("task", help="tasks (kanban cards)"); tks = tk.add_subparsers(dest="sub", required=True)
    l = tks.add_parser("list"); l.add_argument("--product"); l.add_argument("--status", choices=db.TASK_STATUSES)
    l.add_argument("--assignee", choices=["agent", "owner"])
    sh = tks.add_parser("show"); sh.add_argument("ref")
    for name in ("add", "set"):
        x = tks.add_parser(name)
        if name == "add":
            x.add_argument("product"); x.add_argument("title")
        else:
            x.add_argument("ref"); x.add_argument("--title"); x.add_argument("--link")
        x.add_argument("--description"); x.add_argument("--description-file")
        x.add_argument("--status", choices=db.TASK_STATUSES); x.add_argument("--assignee", choices=["agent", "owner"])
        x.add_argument("--agent", help="agent name working it"); x.add_argument("--priority", type=int, choices=range(5))
        x.add_argument("--project", help="project ref, or 'none'"); x.add_argument("--due", help="YYYY-MM-DD")
        x.add_argument("--labels", help="comma separated"); by(x)
    mv = tks.add_parser("move"); mv.add_argument("ref"); mv.add_argument("status", choices=db.TASK_STATUSES); by(mv)
    dn = tks.add_parser("done"); dn.add_argument("ref"); dn.add_argument("--note"); dn.add_argument("--link"); by(dn)
    tk.set_defaults(fn=c_task)

    cm = sub.add_parser("comment", help="comment on a task, project or decision")
    cm.add_argument("entity", choices=db.ENTITY_TYPES); cm.add_argument("ref")
    cm.add_argument("body", nargs="?"); cm.add_argument("--body-file"); by(cm); cm.set_defaults(fn=c_comment)

    # decisions
    a = sub.add_parser("ask", help="ask the owner a decision (shows in the inbox)")
    a.add_argument("--product", required=True); a.add_argument("--title", required=True)
    a.add_argument("--body"); a.add_argument("--body-file")
    a.add_argument("--option", action="append", default=[], help='key="label" (repeat); default yes/no')
    a.add_argument("--reco"); a.add_argument("--why"); a.add_argument("--effort"); a.add_argument("--impact")
    a.add_argument("--project"); a.add_argument("--task"); a.add_argument("--expires-days", type=int, default=7)
    a.add_argument("--auto", action="store_true",
                   help="start, then tell: agent-only, free, reversible work starts on --reco now; the owner can Stop it")
    by(a); a.set_defaults(fn=c_ask)

    dc = sub.add_parser("decision", help="decisions"); dcs = dc.add_subparsers(dest="sub", required=True)
    l = dcs.add_parser("list"); l.add_argument("--status", default="open", choices=[*db.DECISION_STATUSES, "all"])
    l.add_argument("--product")
    sh = dcs.add_parser("show"); sh.add_argument("ref")
    an = dcs.add_parser("answer"); an.add_argument("ref"); an.add_argument("choice"); an.add_argument("--note")
    ro = dcs.add_parser("reopen", help="put a decision back in the inbox"); ro.add_argument("ref"); by(ro)
    rs = dcs.add_parser("resolve"); rs.add_argument("ref"); rs.add_argument("--resolution"); by(rs)
    x = dcs.add_parser("start", help="turn an open decision into a self-started one (agent-only, free, reversible)")
    x.add_argument("ref"); x.add_argument("--choice", help="option key (default: the recommendation)"); by(x)
    x = dcs.add_parser("stop", help="the owner stops a self-started decision"); x.add_argument("ref"); x.add_argument("--note")
    dc.set_defaults(fn=c_decision)

    q = sub.add_parser("queue", help="what agents must act on now"); q.set_defaults(fn=c_queue)
    x = sub.add_parser("ideas", help="ready ideas per product (each needs 5 the agents can do alone)"); x.set_defaults(fn=c_ideas)
    x = sub.add_parser("focus", help="what waits on the owner, the one to start with first"); x.set_defaults(fn=c_focus)
    x = sub.add_parser("health", help="production check: check (default), look (no tasks made), list")
    x.add_argument("sub", nargs="?", default="check", choices=["check", "look", "list"]); x.set_defaults(fn=c_health)
    x = sub.add_parser("backup", help="daily database copy: status (default), now")
    x.add_argument("sub", nargs="?", default="status", choices=["status", "now"]); x.set_defaults(fn=c_backup)

    po = sub.add_parser("posts", help="the social creative studio: plan, add, score, schedule, publish")
    pos = po.add_subparsers(dest="sub", required=True)
    pos.add_parser("plan", help="what this posts run makes (products in rotation, switches, image status)")
    x = pos.add_parser("list"); x.add_argument("--product"); x.add_argument("--status", choices=["draft", "ready", "scheduled", "publishing", "published", "failed", "rejected"])
    x = pos.add_parser("show"); x.add_argument("ref")
    x = pos.add_parser("feedback", help="the owner's scores and notes: read before designing"); x.add_argument("--product")
    x.add_argument("--reels", action="store_true", help="videos only"); x.add_argument("--images", action="store_true", help="image posts only")
    pos.add_parser("reels", help="what the Editor's reels run makes (picks, last reels and scores, best posts to animate)")
    x = pos.add_parser("render", help="HTML -> PNG at a post size with headless Chrome")
    x.add_argument("html"); x.add_argument("out"); x.add_argument("--format", default="feed", choices=["feed", "square", "story", "landscape"])
    x.add_argument("--scale", type=float, default=1)
    x = pos.add_parser("add", help="store a finished post (copies the files)"); x.add_argument("product")
    x.add_argument("--title", required=True); x.add_argument("--caption"); x.add_argument("--caption-file")
    x.add_argument("--file", action="append", default=[], help="PNG/JPG/MP4, repeat for a carousel")
    x.add_argument("--format", default="feed", choices=["feed", "square", "story", "landscape"])
    x.add_argument("--concept", help="the idea in one line"); x.add_argument("--notes", help="how it was made")
    x.add_argument("--layout", required=True, choices=list(__import__("gtm.posts", fromlist=["LAYOUTS"]).LAYOUTS) + ["reel"],
                   help="the design template; not one of the product's last 6 (see `posts plan`); reel = an MP4 video")
    x.add_argument("--image-source", help="e.g. antigravity:gemini, code-only, screenshot")
    x.add_argument("--self-score", type=int, help="your honest 1-10 before the owner sees it"); x.add_argument("--run", type=int); by(x)
    x = pos.add_parser("set"); x.add_argument("ref"); x.add_argument("--title"); x.add_argument("--caption"); x.add_argument("--caption-file")
    x.add_argument("--concept"); x.add_argument("--notes"); by(x)
    x = pos.add_parser("score", help="the owner's grade"); x.add_argument("ref"); x.add_argument("value", type=int); x.add_argument("--note")
    for name in ("schedule", "unschedule", "reject", "publish"):
        x = pos.add_parser(name); x.add_argument("ref"); by(x)
        if name == "schedule":
            x.add_argument("--at", help="ISO time; default: the next free slot")
    x = pos.add_parser("images", help="record what the image model allowed this run"); x.add_argument("status", choices=["ok", "limited", "down"])
    x.add_argument("--note")
    x = pos.add_parser("hold", help="per product: on = make posts but never schedule them by themselves (owner decides)")
    x.add_argument("product"); x.add_argument("state", choices=["on", "off"])
    x = pos.add_parser("switch", help="per product: on = finished posts get scheduled on its channels by themselves")
    x.add_argument("product"); x.add_argument("state", choices=["on", "off"])
    x = pos.add_parser("daily", help="posts per day by kind: `daily` shows it · `daily hooli static=2,carousel=2,reel=1` · `daily default static=1,carousel=1,reel=1` · `daily idle static=1` · `daily P reset`")
    x.add_argument("target", nargs="?", help="a product id, default (posting products) or idle (not posting yet)")
    x.add_argument("mix", nargs="?", help="static=N,carousel=N,reel=N, or reset"); x.add_argument("--day-start"); x.add_argument("--day-end")
    x = pos.add_parser("rotation", help="per product: take part in the posts runs"); x.add_argument("product"); x.add_argument("state", choices=["on", "off"])
    x = pos.add_parser("settings"); x.add_argument("--enabled", choices=["on", "off"]); x.add_argument("--every", type=float)
    x.add_argument("--per-run", type=int); x.add_argument("--times", help="HH:MM,HH:MM"); x.add_argument("--lead", type=float)
    x.add_argument("--reels", choices=["on", "off"], help="the Editor's reels lane"); x.add_argument("--reels-every", type=float)
    x.add_argument("--reels-per-run", type=int)
    x = pos.add_parser("channels"); x.add_argument("--product")
    x = pos.add_parser("channel", help="add | set | remove a posting channel")
    x.add_argument("action", choices=["add", "set", "remove"]); x.add_argument("product", help="product id (add) or channel id (set, remove)")
    x.add_argument("platform", nargs="?", choices=["instagram", "facebook", "tiktok", "x", "threads", "linkedin"])
    x.add_argument("--via", default="composio", choices=["composio", "buffer"]); x.add_argument("--account", help="Composio account id")
    x.add_argument("--external", help="IG user id, FB page id, or Buffer channel id"); x.add_argument("--handle"); x.add_argument("--name")
    x.add_argument("--enable", choices=["on", "off"])
    pos.add_parser("discover", help="accounts connected in Composio and Buffer")
    po.set_defaults(fn=c_posts)

    rp = sub.add_parser("report", help="file a brief (markdown from --file or stdin)")
    rp.add_argument("product", help="a product id or 'all'"); rp.add_argument("--kind", required=True, choices=db.REPORT_KINDS)
    rp.add_argument("--file"); rp.add_argument("--title"); by(rp); rp.set_defaults(fn=c_report)

    lg = sub.add_parser("log", help="add a line to the activity feed")
    lg.add_argument("--product", required=True); lg.add_argument("--entity", help="task/project/decision ref")
    lg.add_argument("--action", default="note", choices=["note", "shipped", "draft", "data", "pr", "reverted"])
    lg.add_argument("text"); by(lg); lg.set_defaults(fn=c_log)

    rn = sub.add_parser("run", help="record agent job runs"); rns = rn.add_subparsers(dest="sub", required=True)
    s = rns.add_parser("start"); s.add_argument("job"); by(s)
    f = rns.add_parser("finish"); f.add_argument("id"); f.add_argument("--summary"); f.add_argument("--failed", action="store_true")
    sp = rns.add_parser("stop", help="stop a run that's going (owner)"); sp.add_argument("id")
    rns.add_parser("list"); rns.add_parser("next", help="which job this run should do (daily, weekly, watch or work)")
    st = rns.add_parser("step", help="say what you're doing now (shown live)"); st.add_argument("id"); st.add_argument("text")
    st.add_argument("--entity", help="task/decision key it's about"); by(st)
    rn.set_defaults(fn=c_run)

    ch = sub.add_parser("chat", help="Chat with the owner: list (default), reply")
    ch.add_argument("sub", nargs="?", default="list", choices=["list", "reply"]); ch.add_argument("text", nargs="?")
    ch.add_argument("--file", help="read the reply from a file"); by(ch); ch.set_defaults(fn=c_chat)

    le = sub.add_parser("learn", help="remember something for future runs (memory)")
    le.add_argument("product", help="product id, or all"); le.add_argument("text")
    le.add_argument("--kind", default="fact", choices=["win", "flop", "pref", "fact"]); le.add_argument("--source", default="")
    by(le); le.set_defaults(fn=c_learn)
    ls = sub.add_parser("learnings", help="what the team has learned (read at the start of every run)")
    ls.add_argument("product", nargs="?"); ls.set_defaults(fn=c_learnings)
    cp = sub.add_parser("copy", help="the Copywriter's check: score a script's hook, body and CTA before building it")
    cp.add_argument("sub", choices=["check", "template"]); cp.add_argument("file", nargs="?"); cp.set_defaults(fn=c_copy)
    fg = sub.add_parser("forget", help="remove a learning"); fg.add_argument("id"); by(fg); fg.set_defaults(fn=c_forget)

    al = sub.add_parser("alerts", help="the Analyst's watch list: list (open), all, done, dismiss, scan")
    al.add_argument("sub", nargs="?", default="list", choices=["list", "all", "done", "dismiss", "scan"])
    al.add_argument("id", nargs="?"); al.add_argument("--note", default=""); by(al); al.set_defaults(fn=c_alerts)
    tm = sub.add_parser("team", help="the agents and what they're doing"); tm.set_defaults(fn=c_team)

    se = sub.add_parser("secret", help="local secrets (value read from stdin)")
    ses = se.add_subparsers(dest="sub", required=True)
    x = ses.add_parser("set"); x.add_argument("name")
    x = ses.add_parser("remove"); x.add_argument("name")
    ses.add_parser("list")
    se.set_defaults(fn=c_secret)

    x = sub.add_parser("tools", help="the skills, MCP servers and services the agents use, and how often (the Toolbox page)")
    x.add_argument("--all", action="store_true", help="also what's installed but unused"); x.set_defaults(fn=c_tools)

    co = sub.add_parser("composio", help="Composio connection")
    cos = co.add_subparsers(dest="sub", required=True)
    cos.add_parser("key", help="set your Composio consumer key, ck_... (stdin)")
    cos.add_parser("status")
    x = cos.add_parser("accounts", help="connected accounts per toolkit"); x.add_argument("--toolkit", help="comma separated")
    x = cos.add_parser("exec", help="run one Composio tool and print its data"); x.add_argument("slug")
    x.add_argument("--args", help="JSON arguments"); x.add_argument("--account", help="account id or alias")
    x = cos.add_parser("search", help="which Composio tools could do a job (read-only)"); x.add_argument("use_case")
    co.set_defaults(fn=c_composio)

    so = sub.add_parser("source", help="data sources feeding analytics")
    sos = so.add_subparsers(dest="sub", required=True)
    sos.add_parser("types")
    x = sos.add_parser("list"); x.add_argument("--product")
    x = sos.add_parser("add"); x.add_argument("product"); x.add_argument("type"); x.add_argument("--name")
    x.add_argument("--config", help="JSON config"); by(x)
    x = sos.add_parser("set"); x.add_argument("id"); x.add_argument("--name"); x.add_argument("--config")
    x.add_argument("--enable", choices=["on", "off"]); by(x)
    x = sos.add_parser("remove"); x.add_argument("id"); by(x)
    so.set_defaults(fn=c_source)

    sy = sub.add_parser("sync", help="pull fresh numbers from every enabled data source")
    sy.add_argument("--product"); sy.add_argument("--source", type=int); sy.add_argument("--days", type=int); by(sy)
    sy.set_defaults(fn=c_sync)

    va = sub.add_parser("value", help="record a metric value by hand (e.g. sales 3)")
    va.add_argument("product"); va.add_argument("metric"); va.add_argument("value"); va.add_argument("--date"); by(va)
    va.set_defaults(fn=c_value)

    an = sub.add_parser("analytics", help="growth metrics for a product or all")
    an.add_argument("--product"); an.add_argument("--days", type=int, default=30)
    an.set_defaults(fn=c_analytics)

    wh = sub.add_parser("webhook", help="the T3 webhook that starts agent runs (URL read from stdin)")
    whs = wh.add_subparsers(dest="sub", required=True)
    whs.add_parser("set"); whs.add_parser("clear"); whs.add_parser("status"); wh.set_defaults(fn=c_webhook)
    nt = sub.add_parser("notify", help="email the owner what needs them (fixed recipient)")
    nts = nt.add_subparsers(dest="sub")
    nts.add_parser("status"); nts.add_parser("on"); nts.add_parser("off"); nts.add_parser("test")
    x = nts.add_parser("set"); x.add_argument("--times", help="HH:MM,HH:MM")
    x = nts.add_parser("send", help="one urgent line to the owner (max 3 a day)"); x.add_argument("text"); by(x)
    nt.set_defaults(fn=c_notify, sub="status")
    ch = sub.add_parser("chaser", help="the Chaser: picks your few things each morning and chases you until done")
    chs = ch.add_subparsers(dest="sub")
    for n in ("status", "on", "off", "loud", "repick", "tick"):
        chs.add_parser(n)
    x = chs.add_parser("set", help="how and when it chases you")
    x.add_argument("--channels", help="email,whatsapp,telegram"); x.add_argument("--morning", help="HH:MM")
    x.add_argument("--evening", help="HH:MM"); x.add_argument("--every", type=float, help="hours between chases")
    x.add_argument("--max-chases", type=int); x.add_argument("--count", type=int, help="things a day (max)")
    x.add_argument("--minutes", type=int, help="minutes a day (max)"); x.add_argument("--days", help="mon,tue,…")
    x = chs.add_parser("quiet", help="no chasing for a while (a day off)")
    x.add_argument("--hours", type=float, default=24); x.add_argument("--until", help="ISO date-time")
    x = chs.add_parser("test", help="send a test message"); x.add_argument("channel", nargs="?")
    ch.set_defaults(fn=c_chaser, sub="status")
    tr = sub.add_parser("triage", help="the Chaser's check: does each Your-move task really need the owner?")
    trs = tr.add_subparsers(dest="sub")
    trs.add_parser("plan", help="owner tasks to check")
    x = trs.add_parser("verdict", help="record one verdict (moves the task)"); x.add_argument("key")
    x.add_argument("verdict", choices=["agent", "unlock", "owner"]); x.add_argument("--why", required=True)
    x.add_argument("--how", help="tool slugs / API / steps the agent uses"); x.add_argument("--agent", default="builder")
    x.add_argument("--unlock", help="the small owner task that unblocks it (verdict unlock)"); by(x)
    tr.set_defaults(fn=c_triage, sub="plan")

    rd = sub.add_parser("reddit", help="Reddit replies and posts (the Community agent's drafts; the owner approves)")
    rds = rd.add_subparsers(dest="sub", required=True)
    rds.add_parser("plan", help="what this reddit run drafts: products, subreddits, keywords; recent items")
    rds.add_parser("feedback", help="the owner's skips, removals and scores: read first")
    x = rds.add_parser("list"); x.add_argument("--product"); x.add_argument("--status")
    x = rds.add_parser("show"); x.add_argument("ref")
    x = rds.add_parser("add", help="a drafted reply or post"); x.add_argument("product"); x.add_argument("kind", choices=["reply", "post"])
    x.add_argument("--subreddit", required=True); x.add_argument("--body"); x.add_argument("--body-file")
    x.add_argument("--why", required=True); x.add_argument("--rules", required=True, help="what the sub's rules allow, in a line")
    x.add_argument("--title", default=""); x.add_argument("--thread-url", default=""); x.add_argument("--thread-title", default="")
    x.add_argument("--thread-author", default=""); x.add_argument("--thread-score", type=int); x.add_argument("--thread-comments", type=int)
    x.add_argument("--thread-created", default=""); x.add_argument("--fit", type=int); x.add_argument("--run", type=int); by(x)
    x = rds.add_parser("edit"); x.add_argument("ref"); x.add_argument("--title"); x.add_argument("--body"); x.add_argument("--body-file"); by(x)
    x = rds.add_parser("skip", help="the owner's"); x.add_argument("ref"); x.add_argument("--note", default="")
    x = rds.add_parser("refresh", help="re-read scores of what was posted")
    x = rds.add_parser("switch", help="turn a product's Reddit list on or off"); x.add_argument("product"); x.add_argument("state", choices=["on", "off"])
    x.add_argument("--subreddits"); x.add_argument("--keywords"); x.add_argument("--brief"); x.add_argument("--target", type=int)
    x = rds.add_parser("settings"); x.add_argument("--username"); x.add_argument("--per-day", type=int); x.add_argument("--gap", type=int)
    rd.set_defaults(fn=c_reddit)

    cr = sub.add_parser("crm", help="people to pitch (the Connector's CRM): plan, list, add, draft, move")
    crs = cr.add_subparsers(dest="sub", required=True)
    crs.add_parser("plan", help="what this prospects run does: who to find, messages to draft, follow-ups due")
    crs.add_parser("feedback", help="the owner's skips and outcomes: read before suggesting more people")
    x = crs.add_parser("list"); x.add_argument("--product"); x.add_argument("--stage")
    x = crs.add_parser("show"); x.add_argument("ref")
    x = crs.add_parser("add", help="suggest a real person (needs --why and --source-url)"); x.add_argument("product"); x.add_argument("name")
    x.add_argument("--why", required=True); x.add_argument("--source-url", required=True); x.add_argument("--headline", default="")
    x.add_argument("--company", default=""); x.add_argument("--role", default=""); x.add_argument("--location", default="")
    x.add_argument("--linkedin", default=""); x.add_argument("--website", default=""); x.add_argument("--email", default="")
    x.add_argument("--x", default=""); x.add_argument("--kind", default="customer"); x.add_argument("--fit", type=int)
    x.add_argument("--angle", default=""); x.add_argument("--run", type=int); by(x)
    x = crs.add_parser("draft", help="the message the owner will send"); x.add_argument("ref")
    x.add_argument("--message"); x.add_argument("--message-file"); x.add_argument("--channel", default="linkedin")
    x.add_argument("--next-step", default=""); by(x)
    x = crs.add_parser("note"); x.add_argument("ref"); x.add_argument("text"); by(x)
    x = crs.add_parser("set"); x.add_argument("ref"); x.add_argument("--kind"); x.add_argument("--fit", type=int)
    x.add_argument("--why"); x.add_argument("--angle"); x.add_argument("--next-step"); x.add_argument("--due"); by(x)
    x = crs.add_parser("move", help="the owner's moves (agents never send)"); x.add_argument("ref")
    x.add_argument("action", choices=["approve", "skip", "sent", "replied", "meeting", "won", "lost", "reopen"])
    x.add_argument("--note", default=""); x.add_argument("--due")
    x = crs.add_parser("switch", help="turn a product's pitch list on or off"); x.add_argument("product"); x.add_argument("state", choices=["on", "off"])
    x.add_argument("--target", type=int); x.add_argument("--kinds"); x.add_argument("--brief")
    cr.set_defaults(fn=c_crm)

    im = sub.add_parser("images", help="paid Gemini images with hard caps (status, budget, check, generate)")
    im.add_argument("sub", nargs="?", default="status", choices=["status", "budget", "check", "generate"])
    im.add_argument("--monthly", type=float); im.add_argument("--daily", type=float); im.add_argument("--per-run", type=int)
    im.add_argument("--on", action="store_true"); im.add_argument("--off", action="store_true")
    im.add_argument("--prompt"); im.add_argument("--out"); im.add_argument("--ratio", default="3:4")
    im.add_argument("--model"); im.add_argument("--run"); im.add_argument("--product")
    im.add_argument("--ref", action="append", help="reference image path (max 3)")
    im.set_defaults(fn=c_images)

    tg = sub.add_parser("trigger", help="start an agent run now as a T3 thread (or via the T3 webhook)")
    tg.add_argument("job", nargs="?", default="work", choices=["work", "daily", "weekly", "watch", "posts", "prospects", "reddit", "reels", "triage"])
    tg.add_argument("--task", help="run just this ticket (ACM-12) in its own T3 thread"); tg.set_defaults(fn=c_trigger)

    mg = sub.add_parser("migrate", help="one-time import of the v1 JSON state"); mg.set_defaults(fn=c_migrate)

    sv = sub.add_parser("serve", help="run the dashboard on 127.0.0.1")
    sv.add_argument("--host", default="127.0.0.1"); sv.add_argument("--port", type=int, default=3050)
    sv.add_argument("--no-schedule", action="store_true", help="don't start scheduled agent runs")
    sv.set_defaults(fn=c_serve)

    pz = sub.add_parser("pause", help="pause every agent (owner): no run starts, running ones stop at their next step")
    pz.add_argument("--minutes", type=float, help="lift the pause after this many minutes")
    pz.add_argument("--until", help="lift the pause at this time (ISO, e.g. 2026-12-07T08:00)"); pz.add_argument("--note")
    pz.set_defaults(fn=c_pause)
    sub.add_parser("resume", help="lift the pause (owner)").set_defaults(fn=c_resume)
    ag = sub.add_parser("agent", help="switch one agent off or on (owner): agent off designer [--minutes 120]")
    ag.add_argument("sub", nargs="?", default="status", choices=["status", "on", "off"]); ag.add_argument("agent", nargs="?")
    ag.add_argument("--minutes", type=float); ag.add_argument("--until"); ag.set_defaults(fn=c_agent)

    sc = sub.add_parser("schedule", help="automatic agent runs while the server is up (status, on, off, set)")
    sc.add_argument("sub", nargs="?", default="status", choices=["status", "on", "off", "set"])
    sc.add_argument("--daily", help="HH:MM"); sc.add_argument("--weekly-day", choices=["mon", "tue", "wed", "thu", "fri", "sat", "sun"])
    sc.add_argument("--weekly-time", help="HH:MM"); sc.add_argument("--work-every", type=float, help="hours, 0 = never")
    sc.add_argument("--work-times", help="autopilot run times, HH:MM,HH:MM"); sc.add_argument("--autopilot", choices=["on", "off"])
    sc.add_argument("--chain", choices=["on", "off"], help="start the next run right away while work is left")
    sc.add_argument("--max-runs", type=int, help="most work runs a day")
    sc.add_argument("--active", help="HH:MM-HH:MM, when runs may start")
    sc.add_argument("--watch", help="HH:MM, morning sync + scan"); sc.add_argument("--wake", choices=["on", "off"])
    sc.add_argument("--model", action="append", help="job=model: opus, sonnet, haiku, a claude-… id, or default (repeatable)")
    sc.set_defaults(fn=c_schedule)

    bu = sub.add_parser("budget", help="the Claude budget (owner): this week's use, holds, the agents' share")
    bu.add_argument("sub", nargs="?", default="status", choices=["status", "set", "scan", "clear"])
    bu.add_argument("--agents-week", type=float, help="agents' weekly share in API-priced dollars (0 = no share)")
    bu.add_argument("--owner-busy", type=float, help="scheduled runs wait while the owner used more than this in the last hour")
    bu.add_argument("--week-reset", help="when Claude's weekly limit resets, e.g. 'mon 05:00'")
    bu.add_argument("--on", action="store_true"); bu.add_argument("--off", action="store_true")
    bu.set_defaults(fn=c_budget)
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
        return 0
    except GtmError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
