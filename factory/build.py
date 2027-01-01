"""Render ~/.factory/site/factory.html from the factory state, T3, the token scan and GitHub.

Every number on the page is computed here or in the page from these sources. A failing source
stops the build, so the last good page stays and shows its age; the exceptions are PRs gh cannot
read and projects not ready to draw, which are left out with a warning (DATA.warnings, stdout).
"""
import contextlib
import glob
import json
import os
import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

from . import ask, assign, autopilot, board, budget, cases, config, delegate, ds_kit, effort, feature, fit, fixlane, flow, intake, jobs, levels, office, office_public, org, packs, pm, protogate, relay, release, review, roadmap, skills, sources, store, supervisor, t3, tokens, uploads, uptime
from .store import FactoryError, iso, now_iso

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "template", "factory.html")
MARKER = "/*DATA*/null"
UI_MARKER = "/*UI*/"  # template/ui/*.js go here, into the one inline script the CSP hashes
PROV_COLORS = {"Claude": "var(--mist)", "Antigravity": "var(--iris)", "OpenCode": "var(--orange)",
               "LiteLLM": "var(--teal)", "Codex": "var(--lav)"}
EXTRA_DONE_WINDOW = timedelta(hours=24)
FUTURE_SLACK = timedelta(minutes=5)


def manual_series(p, today):
    """Daily [scope, merged] from the snapshots `factory plan` records, carried forward, from the
    earlier of the first phase start and today (the page plots it from the same day)."""
    start = min([date.fromisoformat(ph["start"]) for ph in p.get("phases") or []] + [today])
    hist = sorted(p.get("history", {}).items())
    # before the first snapshot nothing was recorded as merged; the scope is the first one recorded
    series, cur = [], [hist[0][1][0], 0] if hist else [0, 0]
    for i in range((today - start).days + 1):
        d = (start + timedelta(days=i)).isoformat()
        for day, v in hist:
            if day <= d:
                cur = v
        series.append(list(cur))
    return series


def derived(ph, rows):
    """A phase's merged and in-PR counts from its PRs; None when they cannot be derived. Blocked stays
    as set by hand (plan phase/units keep linked units + blocked within the total)."""
    got = sources.phase_counts(ph, rows)
    return {"merged": got[0], "inPR": got[1]} if got else None


def sync_phases(raw, rows, warnings):
    """Phases with linked PRs take their counts from GitHub; changed counts are saved (with a history
    snapshot, so the graph follows) under the state lock, re-read so a concurrent write is not lost.
    ponytail: two builds racing can save the older gh read last; the next build corrects it."""
    stale = set()
    for p in raw:
        for ph in p.get("phases", []):
            got = sources.phase_counts(ph, rows)
            if got and got[2]:
                warnings.append(f"{p['id']}: phase {ph['name']} has a PR closed without merging ({got[2]} units count as neither)")
            new = derived(ph, rows)
            if new and any(ph[k] != v for k, v in new.items()):
                stale.add(p["id"])
    if not stale:
        return raw
    with store.lock():
        for pid in stale:
            fresh = store.find_project(pid)
            for ph in fresh["phases"]:
                if new := derived(ph, rows):
                    ph.update(new)
            store.snapshot(fresh)
            store.save_project(fresh)
    return [store.find_project(p["id"]) if p["id"] in stale else p for p in raw]


def project_data(p, product, today, warnings):
    repo = (product.get("repos") or [None])[0]
    ups = sorted(store.read_lines(f"updates/{p['id']}.jsonl"), key=lambda u: u["at"], reverse=True)[:10]
    out = {k: p.get(k) for k in ("id", "product", "kind", "name", "feat", "prio", "closedAt", "closeNote", "parked")}
    out.update(next=p.get("next") or [], prs=[sources.pr_key(n, repo) for n in p.get("prs", [])],
               updates=[[u["at"], u["agent"], u["health"], u["text"]] for u in ups])
    if p.get("answers"):
        out["answers"] = p["answers"]
    if p["kind"] == "build" and p.get("source") == "ds-kit":
        kit = ds_kit.ds_kit(today)
        if not kit:
            warnings.append(f"{p['id']}: source ds-kit but kit.repo is unset, shown empty (factory config set kit.repo <path>)")
        kit = kit or dict(phases=[], scopes=[["Whole programme", []]], added=0, series=[],
                                            undatedMerged=0, prs=[], next=[])
        out.update(phases=kit["phases"], scopes=kit["scopes"], added=kit["added"], series=kit["series"],
                   undatedMerged=kit["undatedMerged"])
        out["prs"] = out["prs"] or kit["prs"]
        out["next"] = out["next"] or kit["next"]
    elif hidden := store.why_hidden(p):
        warnings.append(f"{p['id']}: {hidden}, not shown")
        return None
    elif p["kind"] == "build":
        names = [ph["name"] for ph in p["phases"]]
        out.update(phases=[[ph["name"], ph["merged"], ph["total"], ph["start"], ph["due"], ph["inPR"], ph["blocked"]]
                           for ph in p["phases"]],
                   # the page reads scopes[0] as the whole project, as in the prototype ("Whole programme")
                   scopes=[["Whole project", list(range(len(names)))]]
                   + [[n, [names.index(x) for x in idx]] for n, idx in p.get("scopes", [])],
                   added=p.get("added", 0), series=manual_series(p, today), undatedMerged=0,
                   # Flow lists a PR linked to a phase on the project's row
                   phasePrs=[k for ph in p["phases"] for k, _ in ph.get("prs", [])])
    elif p["kind"] == "loop":
        out.update({k: p.get(k) for k in ("metric", "unit", "baseline", "target", "running", "lastActive", "createdAt")})
        out["exps"] = [e[:3] for e in p["exps"]]
    else:
        out["daily"], out["items"] = sources.run_lane(product, today)
    return out


def decision(it):
    """How a resolved inbox item was decided, as the decision log and an item link show it: when, the chosen
    option's label, and by whom (you, pm, worker, sent with `who`; closed by the factory; or the agent's default)."""
    a = it.get("answer")
    # an ask closed by the factory (comms bundle) has an answer with a note and no choice
    choice = a.get("choice") if a else it.get("reco")
    label = next((t for k, t in it.get("options") or [] if k == choice), choice or (a or {}).get("note") or "resolved")
    pm_by = (a or {}).get("by")  # set only when a project PM answered instead of the owner
    return {"at": (a or {}).get("at") or it["resolvedAt"], "choice": label,
            "by": ("worker" if pm_by.get("worker") else "sent" if pm_by.get("sent") else "pm") if pm_by else "you" if choice and a else "closed" if a else "default",
            **({"who": pm_by["name"]} if pm_by else {})}


def log_rows(box, projects, ids):
    rows = []
    for it in box.get("resolved", []):
        if it["project"] not in ids or it.get("superseded"):
            continue
        d = decision(it)
        rows.append({"at": d.pop("at"), "project": it["project"], "item": it["id"], "text": it["title"], **d})
    for it in box.get("items", []):
        if it["kind"] == "applied" and it["project"] in ids:
            label = next((t for k, t in it["options"] if k == it["reco"]), it["reco"])
            rows.append({"at": it["at"], "project": it["project"], "text": it["title"], "choice": label, "by": "default"})
    for p in projects:
        if p["id"] not in ids:
            continue
        for e in p.get("exps", [])[1:]:
            if len(e) > 3:
                rows.append({"at": e[3], "project": p["id"], "text": e[0],
                             "choice": f"{'Kept' if e[2] else 'Discarded'} ({e[1]})", "by": "loop"})
    return rows


def agents_data(products, projects, now, warnings, cost_ctx=None):
    proj_out = {}
    try:
        with closing(t3.connect()) as con:
            rows, sessions = t3.agents(products, projects, now, con, proj_out=proj_out, include_gone_proj=True)
            thread_map, hcs = t3.thread_attribution_map(con, products, projects, proj=proj_out or None)
            rates = [] if store.added_instance() else t3.success_rates(con, now)  # outcomes of the machine's agents
        if store.added_instance():
            # T3 is the machine's: this instance keeps the threads linked to its own projects. A thread with no
            # project stays on instance #1's page, and a token or cost row follows its thread.
            ids = {p["id"] for p in projects}
            rows = [r for r in rows if t3.own_row(r)]
            kept = {r["hc"] for r in rows}
            sessions = {hc: s for hc, s in sessions.items() if hc in kept}
            thread_map = {sid: t for sid, t in thread_map.items() if t.get("project") in ids}
            mine = {t["thread"] for t in thread_map.values()}
            hcs = {tid: hc for tid, hc in hcs.items() if tid in mine}  # all of it is filtered before agents-last.json is written
        agents_down = None
    except (sqlite3.Error, t3.T3SchemaError, OSError, store.FactoryError) as e:
        saved = store.read("agents-last.json", {})
        # the last good read, with every state unknown: no view may claim a state the banner says is not read
        rows = [{**r, "state": "unknown"} for r in saved.get("rows") or []]
        rates = saved.get("rates") or []
        sessions, thread_map, hcs = saved.get("sessions") or {}, saved.get("threadMap") or {}, saved.get("hcs") or {}
        agents_down = {"error": str(e), "at": saved.get("readAt")}
        warnings.append(f"T3 unreadable ({e}); showing last good read from {saved.get('readAt') or 'never'}")
    else:
        try:  # kept for the next build that cannot read T3; a failed save never hides a good read
            store.write("agents-last.json", {"rows": rows, "rates": rates, "sessions": sessions,
                                             "threadMap": thread_map, "hcs": hcs, "readAt": store.iso(now)})
        except (OSError, store.FactoryError) as e:
            warnings.append(f"agents-last.json not saved: {e}")
    unknown = {} if agents_down else t3.unknown_statuses(rows)  # saved rows are marked unknown, not new statuses
    for st, n in unknown.items():
        warnings.append(f"T3 run status {st!r} is unknown ({n} run(s)): those agents show as 'Unknown T3 status'; "
                        "teach factory/t3.py what it means")
    ids = {p["id"] for p in projects}
    taken = {r["hc"] for r in rows}
    for hc, a in store.read("agents-extra.json", {}).items():
        if a.get("product") not in products or (a.get("project") and a["project"] not in ids):
            continue
        if hc in taken:
            warnings.append(f"agent {hc}: the handle is also a T3 thread's, not shown (use another handle)")
            continue
        if a.get("state") == "done" and now - t3.ts(a["updatedAt"]) > EXTRA_DONE_WINDOW:
            continue
        rows.append({"hc": hc, "who": a.get("who") or hc, "provider": a.get("provider") or "unknown",
                     "model": a.get("model") or "", "via": a.get("via") or "factory CLI", "product": a["product"],
                     "project": a.get("project"), "state": a["state"], "since": a["since"], "tokens": None,
                     "task": a.get("task") or "", "branch": a.get("branch") or ""})
    for r in rows:
        tid = r.get("thread")
        is_subagent = bool(tid and t3.role_of(tid)[0] == "3")
        r["canReceive"] = bool(tid and not is_subagent)
        if is_subagent:
            parent = r.get("parent")
            r["disabledHint"] = f"subagent: message its parent {parent}" if parent else "subagent: message its parent"
        elif not tid:
            r["disabledHint"] = "not in T3: no way to deliver"

    token_warnings = []
    out_events = [] if cost_ctx is not None else None
    token_history, agent_tokens, meta = tokens.token_history_and_agents(
        rows, sessions, now, warnings, thread_map=thread_map, hcs=hcs,
        token_warnings=token_warnings, out_events=out_events, only_sessions=set(thread_map) if store.added_instance() else None,
        proj=None if agents_down or store.added_instance() else proj_out)  # T3's sessions are the machine's
    if cost_ctx is not None:
        cost_ctx["events"] = out_events
        cost_ctx["thread_map"] = thread_map
    return rows, meta, token_history, agent_tokens, token_warnings, rates, agents_down


def skills_data(now, warnings):
    if store.added_instance():  # the skills, their descriptions and who used them are the machine's ~/.claude
        return []
    try:
        skills_list, skill_warns, _ = skills.collect(now=now)
        warnings.extend(skill_warns)
        return skills_list
    except Exception as e:
        warnings.append(f"skills data collection error: {e}")
        return []


def protos_data(warnings, heads=None):
    """The prototype list, or ([], error) when protos.json is corrupt: the page shows its error banner.
    heads: {"owner/repo#n": head sha} of open PRs; a spec review of an older commit is not shown as the PR's result."""
    try:
        protos = store.protos()
    except FactoryError as e:
        warnings.append(f"protos.json: {e}")
        return [], str(e)
    try:
        warnings += protogate.failed_warnings()
    except FactoryError as e:
        warnings.append(f"proto-checks.json: {e}")
    for v in (v for p in protos for v in p.get("versions") or []):
        # machine paths, for the next version's evidence only: every reader of the page gets this data
        ((v.get("checks") or {}).get("evidence") or {}).pop("design_system", None)
    try:
        reviews = review.list_reviews()
    except FactoryError as e:
        warnings.append(f"reviews.jsonl: {e}")
        reviews = []
    latest_spec = {}
    for r in reversed(reviews):
        if not isinstance(r, dict) or r.get("lens") != "spec":
            continue
        rev = r.get("review")
        if not isinstance(rev, dict) or not isinstance(rev.get("cases"), list):
            continue
        repo, pr = r.get("repo"), r.get("pr")
        if not isinstance(repo, str) or type(pr) is not int:
            continue
        key = f"{repo}#{pr}".lower()
        if key not in latest_spec:
            latest_spec[key] = {
                "for": r.get("cases_for") or [],
                "at": r.get("at"),
                "sha": str(r.get("sha") or "")[:7],
                "full_sha": str(r.get("sha") or ""),
                "verdict": rev.get("verdict"),
                "cases": {
                    rc["id"]: {"result": rc.get("result"), "evidence": rc.get("evidence")}
                    for rc in rev["cases"]
                    if isinstance(rc, dict) and isinstance(rc.get("id"), str)
                },
            }
    for p in protos:
        for v in p["versions"]:
            v["token"] = store.proto_token(f"protos/{p['id']}/v{v.get('v')}.html")
            merged = None
            for lpr, subset in cases._version_links(v).items():  # each linked PR speaks only for its own cases
                cpr = lpr.lower()
                rev = latest_spec.get(cpr)
                # Only a review that judged this very version (not an older one the PR was linked to) counts.
                # heads=None: no head list to check against. With one, a PR missing from it (closed, or its routing
                # row had no sha) has an unknown head, and a result that may be stale is not shown as the PR's.
                if not rev or (heads is not None and rev["full_sha"] != heads.get(cpr)):
                    continue  # new commits since that review: its case results may no longer hold
                if cases.version_key(p["id"], v.get("v")) not in rev["for"]:
                    continue
                reworded = {c["id"] for c in v.get("cases") or [] if max(c.get("text_at") or "", c.get("test_at") or "") >= (rev["at"] or "~")}
                if merged is None:
                    merged = {**{k: x for k, x in rev.items() if k != "full_sha"}, "cases": {}, "reviewed": set()}
                elif rev["verdict"] != "clean":
                    merged["verdict"] = rev["verdict"]
                merged["reviewed"] |= {c.get("id") for c in v.get("cases") or [] if isinstance(c, dict)} if subset is None else set(subset)
                for k, x in rev["cases"].items():
                    if k not in reworded and (subset is None or k in subset) and (
                            k not in merged["cases"] or x.get("result") == "passed"):
                        merged["cases"][k] = x
            if merged:
                # cases whose linked PR has no current review (or that are in no link): open, not reworded
                reviewed = merged.pop("reviewed")
                merged["open"] = [c["id"] for c in v.get("cases") or [] if isinstance(c, dict) and c.get("id") not in reviewed]
                v["cases_review"] = merged
    return protos, None


def _stage_times(raw):
    """Normalize own/took stage times to a {stage_name: hours} dict."""
    if isinstance(raw, list):
        return {feature.STAGES[i]: v for i, v in enumerate(raw) if i < len(feature.STAGES) and v is not None}
    if isinstance(raw, dict):
        out = {}
        for k, v in raw.items():
            if isinstance(k, str) and k.isdigit() and int(k) < len(feature.STAGES):
                out[feature.STAGES[int(k)]] = v
            elif isinstance(k, int) and 0 <= k < len(feature.STAGES):
                out[feature.STAGES[k]] = v
            elif isinstance(k, str):
                out[k] = v
        return out
    return {}


def features_data(now, warnings):
    """Feature records for the page: sorted by project, dropping released ones older than 30 days."""
    root = store.path(feature.FEATURES_DIR)
    if not os.path.exists(root):
        return []
    if not os.path.isdir(root):
        warnings.append(f"features: {root} is not a directory")
        return []
    try:
        names = os.listdir(root)
    except OSError as e:
        warnings.append(f"features unreadable ({e})")
        return []
    cutoff = release._now_utc(now) - timedelta(days=30)
    out = []
    for name in sorted(names):
        if not name.endswith(".json") or not feature.FID_RE.match(name[:-5]):
            continue
        rel = f"{feature.FEATURES_DIR}/{name}"
        try:
            rec = store.read(rel, None)
        except (OSError, ValueError, FactoryError) as e:
            warnings.append(f"{rel}: {e}")
            continue
        if not isinstance(rec, dict):
            warnings.append(f"{rel}: expected a JSON object")
            continue
        fid = rec.get("id")
        proj = rec.get("project")
        if not isinstance(fid, str) or not fid or not isinstance(proj, str) or not proj:
            warnings.append(f"{rel}: expected string id and project")
            continue
        at = rec.get("at")
        done_at = rec.get("doneAt") or (rec.get("since") if isinstance(at, int) and at >= 7 else None)
        if isinstance(at, int) and at >= 7 and isinstance(done_at, str) and done_at:
            try:
                if feature._parse_iso(done_at) < cutoff:
                    continue
            except ValueError:
                pass
        ask_id = rec.get("ask_id")
        ask_ids = list(rec.get("ask_ids") or [])
        if ask_id and ask_id not in ask_ids:
            ask_ids.append(ask_id)
        out.append({
            "id": fid,
            "idea": rec.get("idea") or "",
            "repo": rec.get("repo") or "",
            "project": proj,
            "product": rec.get("product") or "",
            "at": at if isinstance(at, int) else 0,
            "cur": rec.get("cur") or "run",
            "run_id": rec.get("run_id"),
            "proto_id": rec.get("proto_id"),
            "pr": rec.get("pr"),
            "merged": bool(rec.get("merged")),
            "release": rec.get("release"),
            "ask_id": ask_id,
            "ask_ids": ask_ids,
            "rev": rec.get("rev") or 0,
            "msg": rec.get("msg"),
            "fail_kind": rec.get("fail_kind"),
            "rechecks": rec.get("rechecks"),
            "snooze_until": rec.get("snooze_until"),
            "born": rec.get("born"),
            "since": rec.get("since"),
            "doneAt": done_at,
            "history": rec.get("history") or [],
            "own": _stage_times(rec.get("own")),
            "took": _stage_times(rec.get("took")),
        })
    out.sort(key=lambda r: (
        str(r.get("project") or ""),
        int(r["id"][1:]) if isinstance(r.get("id"), str) and r["id"][1:].isdigit() else 0,
        str(r.get("id") or ""),
    ))
    return out


AP_STATE_LABEL = {"running": "Working", "waiting": "Waiting on you", "stalled": "Working",
                  "done": "Idle", "failed": "Failed: check the session", "quota": "Quota blocked",
                  "unknown": "Unknown", "gone": "Thread gone"}


def _idle_label(since, now):
    """'Idle 2h 40m' for a done session, from its last activity time."""
    if not since:
        return "Idle"
    try:
        delta = now - t3.ts(since)
    except (ValueError, TypeError):
        return "Idle"
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "Idle"
    if mins < 60:
        return f"Idle {mins}m"
    hours, rem = divmod(mins, 60)
    if hours < 24:
        return f"Idle {hours}h {rem:02d}m" if rem else f"Idle {hours}h"
    return f"Idle {hours // 24}d"


def _next_run(now):
    """The next :00/:30 cron boundary as HH:MM (the autopilot cron runs every 30 minutes)."""
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=((now.minute // 30) + 1) * 30)
    return nxt.strftime("%H:%M")


def autopilot_data(products, projects, now, warnings):
    """The autopilot config plus one row per project (thread state, next due, last result).

    Thread states come from autopilot.agent_rows (the same source `autopilot run` reads) plus the
    open inbox threads; a T3 read failure leaves every row "unknown" and sets t3Error for the page."""
    try:
        cfg = store.autopilot()
    except FactoryError as e:
        warnings.append(f"autopilot.json: {e}")
        return {"paused": False, "pausedAt": None, "daily_cap": autopilot.DEFAULT_DAILY_CAP,
                "default_max_per_day": autopilot.DEFAULT_MAX_PER_DAY, "projects": [], "error": str(e), "t3Error": None}
    try:
        by_thread = autopilot.agent_rows(products, projects, now)
        t3_error = None
    except Exception as e:
        by_thread, t3_error = {}, (str(e).splitlines()[0] if str(e) else type(e).__name__)
    inbox_threads = autopilot.open_inbox_threads()
    rows = []
    for pid in sorted(cfg.get("projects", {})):
        entry = cfg["projects"][pid]
        goal = entry.get("goal", "")
        every = entry.get("every_hours", autopilot.DEFAULT_EVERY)
        thread = entry.get("thread")
        enabled = bool(entry.get("enabled", True))
        hist = entry.get("history", [])
        last_result = hist[-1].get("result") if hist else None
        last_nudge = entry.get("last_nudge_at")
        try:
            next_due = store.iso(t3.ts(last_nudge) + timedelta(hours=every)) if last_nudge and every else None
        except (ValueError, TypeError):
            next_due = None
        keys = autopilot.pr_keys(pid, products, projects)
        linked = (entry.get("seen") or {}).get("pr") or (keys[0] if keys else None)
        if t3_error:
            row, state = None, "unknown"
        else:
            row = by_thread.get(thread)
            state = "waiting" if (row and thread in inbox_threads) else (row["state"] if row else "gone")
        waiting_on = [] if t3_error else inbox_threads.get(thread, [])
        state_label = _idle_label(row.get("since"), now) if state == "done" else AP_STATE_LABEL.get(state, "Unknown")
        if state == "waiting" and waiting_on:
            state_label = f"Waiting on you: {autopilot.name_ids(waiting_on)}"
        goal_status = entry.get("goal_status") or ("set" if goal else "waiting")
        asked_at = entry.get("asked_at")
        if goal_status == "asked" and asked_at:
            try:
                if (now - t3.ts(asked_at)).total_seconds() >= 24 * 3600:
                    goal_status = "timeout"
            except Exception:
                pass
        proposal = entry.get("proposal")
        prop_sens = autopilot.touches_sensitive(proposal.get("goal")) if proposal else False
        if goal_status == "asked":
            nudge = "waiting_goal"
        elif not enabled and last_result == "done":
            nudge = "skip"
        elif not enabled:
            nudge = "off"
        elif state == "gone":
            nudge = "gone"
        elif autopilot.touches_sensitive(goal):
            nudge = "gate"
        else:
            nudge = "warm"
        rows.append({
            "project": pid, "thread": thread, "goal": goal, "every_hours": every, "enabled": enabled,
            "max_per_day": autopilot.max_per_day(cfg, entry), "own_max": entry.get("max_per_day") is not None,
            "workers": entry.get("workers", 1), "workersRunning": (row or {}).get("workers_running", 0),
            "last_nudge_at": last_nudge, "next_due": next_due,
            "state": state, "stateLabel": state_label,
            "goal_status": goal_status, "proposal": proposal, "proposal_sensitive": prop_sens, "asked_at": asked_at,
            "idle_since": row.get("since") if row else None,
            "tokens": row.get("tokens") if row else None,
            "last_result": last_result,
            "last_result_at": hist[-1].get("at") if hist else None,
            "nudge": nudge, "history": hist[-autopilot.HISTORY_MAX:], "waitingOn": waiting_on,
            "events": autopilot.events_of(entry), "pr": int(linked.rsplit("#", 1)[1]) if linked else None,
            "held": autopilot.pending(entry), "gh_down": bool(entry.get("gh_down")),
            "checked_at": entry.get("checked_at"), "nudged_today": autopilot._nudged_today(entry, now),
        })
    nudged = sum(1 for r in rows if r["last_result"] == "nudged")
    skipped = sum(1 for r in rows if r["last_result"] and str(r["last_result"]).startswith("skipped"))
    try:  # Control's pause-all: its own flag, shown next to the owner's pause
        paused_all = pm.paused_all()
    except (OSError, FactoryError) as e:  # unknown counts as paused, like autopilot's own check
        warnings.append(f"pause-all cannot be read, shown as paused: {e}")
        paused_all = True
    return {"paused": bool(cfg.get("paused")), "pausedAt": cfg.get("pausedAt"), "pausedAll": paused_all,
            "daily_cap": cfg.get("daily_cap", autopilot.DEFAULT_DAILY_CAP),
            "default_max_per_day": autopilot.default_max(cfg), "projects": rows,
            "error": None, "t3Error": t3_error,
            "next_run": _next_run(now), "last_check": max((r["checked_at"] for r in rows if r["checked_at"]), default=None),
            "last_nudged": nudged, "last_skipped": skipped,
            "sessions": autopilot_sessions(by_thread)}


def autopilot_sessions(by_thread):
    """Every open top-level session the Add drawer can offer, newest first: the same rows the CLI
    accepts (agent_rows), in every product, so the page and `factory autopilot add` agree.
    Left out: failed or unknown (every run would skip them). Sessions outside every product are
    kept (product None): the drawer offers them in their own group."""
    rows = [{k: r.get(k) for k in ("thread", "hc", "task", "product", "project", "state", "since")}
            for tid, r in by_thread.items()
            if autopilot.drivable(tid) and r.get("state") not in ("failed", "unknown")]
    return sorted(rows, key=lambda r: r["since"] or "", reverse=True)


def board_data(products, now, warnings):
    """The board cards plus the auto-promote toggle. A gh failure is a warning, never a crash."""
    try:
        data = board.collect(products, now)
    except Exception as e:  # collect should never raise; this is a last line of defence
        warnings.append(f"board: {e}")
        return {"cards": [], "fetchedAt": None, "error": str(e).splitlines()[0], "auto_promote": board.auto_promote(),
                "max_per_day": fixlane.max_per_day()}
    data["auto_promote"] = board.auto_promote()
    data["max_per_day"] = fixlane.max_per_day()
    if data.get("error"):
        warnings.append(f"board: {data['error']}")
    for repo, err in (data.get("repoErrors") or {}).items():
        warnings.append(f"board: {repo}: {err}")
    return data



def roadmap_data(projects, agents, today, warnings):
    """The roadmap items, flags, sources, and cap. Corrupt roadmap.json shows error, never crash."""
    try:
        data = roadmap.load()
    except Exception as e:
        warnings.append(f"roadmap.json: {e}")
        return {
            "items": [],
            "flags": [],
            "sources": {},
            "cap": roadmap.cap(),
            "error": str(e),
        }
    items_list = data.get("items", [])
    fl = roadmap.annotate(items_list, projects, agents, today.isoformat())
    return {
        "items": items_list,
        "flags": fl,
        "sources": data.get("sources", {}),
        "cap": roadmap.cap(),
        "error": None,
    }

def _with_silence(row, silenced, why=None, at=None):
    """Overlay live silence state on a snapshot row, or clear stale silence flags."""
    if silenced or "silenced" in row:
        return {**row, "silenced": bool(silenced), "silenced_why": why if silenced else None, "silenced_at": at if silenced else None}
    return row


def _sv_snapshot(sn, now=None):
    """The facts snapshot if it has the shape the page reads, else None (a bad file must not break the tab)."""
    if not isinstance(sn, dict):
        return None
    rows = lambda k: isinstance(sn.get(k, []), list) and all(isinstance(r, dict) for r in sn.get(k, []))
    vps = sn.get("vps", {})
    num = lambda v: v is None or type(v) in (int, float)
    if not (rows("jobs") and rows("health") and isinstance(vps, dict)
            and num(vps.get("disk_pct")) and num(vps.get("mem_pct"))
            and isinstance(vps.get("thresholds", {}), dict) and all(num(v) for v in vps.get("thresholds", {}).values())):
        return None
    job_runs = jobs.load()
    has_silenced = any(jobs.is_silenced(r) for r in job_runs.values())
    if not has_silenced and not any(r.get("silenced") for r in sn.get("jobs") or ()) and not any(r.get("silenced") for r in sn.get("runs") or ()):
        return sn
    out = dict(sn)
    if sn.get("jobs"):
        out["jobs"] = [
            _with_silence(r, *supervisor._job_silence(r.get("name"), job_runs))
            for r in sn["jobs"]
        ]
    if isinstance(sn.get("runs"), list):
        seen = set()
        new_runs = []
        for r in sn["runs"]:
            name = r.get("name")
            if isinstance(name, str):
                seen.add(name)
            rec = job_runs.get(name)
            if rec is not None:
                new_runs.append(_with_silence(r, jobs.is_silenced(rec), jobs.silenced_why(rec), jobs.silenced_at(rec)))
            elif r.get("silenced") and not r.get("runs") and r.get("ended") is None and r.get("every") is None:
                continue  # synthetic never-run row existed only while silenced; --off removed its empty record
            else:
                new_runs.append(_with_silence(r, False))
        extra = {k: v for k, v in job_runs.items() if k not in seen and jobs.is_silenced(v)}
        if extra:
            new_runs.extend(jobs.snapshot(release._now_utc(now), recs=extra))
        out["runs"] = new_runs
    return out


def supervisor_data(now=None, warnings=None):
    """The supervisor's last run for the Automation tab: heartbeat, the findings worth showing
    (open first, crit first, then newest; closed ones only for 24 h) and the facts snapshot."""
    now = release._now_utc(now)
    warnings = [] if warnings is None else warnings
    try:
        st = supervisor.state()
    except FactoryError as e:
        warnings.append(f"supervisor.json: {e}")
        return {"status": "dead", "minutes": None, "lastRun": None, "live": False, "configuredLive": False, "findings": [], "snapshot": None, "error": str(e)}
    status, minutes = supervisor.heartbeat(now)
    parsed = supervisor._parse(st.get("last_run"))
    last_run = store.iso(parsed) if parsed else None  # normalised: the page parses it with Date
    configured_live = supervisor.is_live()
    live = st["live"] if isinstance(st.get("live"), bool) else configured_live  # the mode of the run the cards show
    rows = []
    for rec in st["findings"].values():
        seen = supervisor._parse(rec.get("last_seen"))
        is_open = rec["status"] in ("open", "escalated")
        if not is_open and (not seen or now - seen > supervisor.WINDOW):
            continue
        act = rec.get("action") or {}
        kind = act.get("kind")
        used = sum(1 for t in rec["actions_at"] if (supervisor._parse(t) or now) > now - supervisor.WINDOW)
        row = {"signature": rec.get("signature"), "severity": rec.get("severity"), "status": rec["status"],
               "title": rec.get("title"), "evidence": rec.get("evidence"), "check": rec.get("check"),
               "action": kind, "did": rec.get("did") or (rec.get("last_result") if live else rec.get("would")),
               "lastResult": rec.get("last_result"), "message": rec.get("message"), "messageState": rec.get("message_state"),
               # only dispatch, escalate, relaunch and fixlane-retry spend the budget (supervisor.perform); escalate/relaunch/fixlane-retry file/send once
               "used": min(used, supervisor.BUDGET if kind == "dispatch" else 1) if kind in ("dispatch", "escalate", "relaunch", "fixlane-retry") else None,
               "budget": {"dispatch": supervisor.BUDGET, "escalate": 1, "relaunch": 1, "fixlane-retry": 1}.get(kind),
               "first_seen": rec.get("first_seen"), "last_seen": rec.get("last_seen")}
        if isinstance(act.get("thread"), str) and act["thread"]:
            row["thread"] = act["thread"]
        rows.append(row)
    rows.sort(key=lambda r: str(r["last_seen"] or ""), reverse=True)
    rows.sort(key=lambda r: (r["status"] not in ("open", "escalated"), r["severity"] != "crit"))
    return {"status": status, "minutes": minutes, "lastRun": last_run, "live": live, "configuredLive": configured_live, "findings": rows,
            "snapshot": _sv_snapshot(st.get("snapshot"), now=now), "error": None}


ROUTING_MAX_PRS = 30
ROUTING_CACHE = "review-routing-cache.json"
ROUTING_TTL = 6 * 3600  # a linked issue's labels change without touching the PR's updatedAt


def routing_pr(p):
    """The page's slice of one review.plan(): what the Review routing rows draw and the override drawer edits."""
    return {"risk": p["triage_risk"], "tier": p["effective_tier"], "fallback": p["unknown_fallback"],
            "locked": p["money_locked"], "ghError": p["gh_error"], "overridden": p["overridden"],
            "override": p["override"], "blocked": p["override_blocked"], "why": p["why"], "rounds": p["rounds"],
            "lenses": [{"lens": s["lens"], "model": s["model"]} for s in p["lenses"]],
            "skipped": p["skipped_lenses"], "secForced": p["security_forced"]}


def _slim(args, resp):
    """What plan() reads of a REST file list is the paths: the patches would bloat the cache."""
    if args and args[0] == "api" and isinstance(resp, list) and "/files" in args[1]:
        return [{k: f[k] for k in ("filename", "previous_filename") if isinstance(f, dict) and k in f} for f in resp]
    return resp


def _replay_plan(repo, number, calls):
    """review.plan() over the gh answers saved with the cache entry: no gh call, so the routing table and
    the overrides can change without a fetch. A call the entry lacks counts as gh unreachable."""
    return review.plan(f"{repo}#{number}", gh_json=lambda *a: calls[json.dumps(a)])


def _fetch_plan(repo, number):
    """review.plan() over live gh, recording each answer. Returns (plan, calls)."""
    calls = {}

    def gh(*a):
        calls[json.dumps(a)] = resp = _slim(a, sources.gh_json(*a))
        return resp

    return review.plan(f"{repo}#{number}", gh_json=gh), calls


def _entry_fresh(entry, now):
    at = entry.get("at")
    return type(at) in (int, float) and 0 <= now - at < ROUTING_TTL  # a time in the future is not fresh


def _read_routing_cache():
    """Best-effort {key: entry} from ROUTING_CACHE; {} when missing, corrupt, or wrong shape."""
    try:
        cache = store.read(ROUTING_CACHE, {})
    except FactoryError:
        return {}
    if not isinstance(cache, dict):
        return {}
    return {k: e for k, e in cache.items() if isinstance(k, str) and isinstance(e, dict) and isinstance(e.get("calls"), dict)}


def _routing_plan(row, entry, now):
    """(plan, cache entry) of one listed PR. The entry is reused while fresh and for the same head and
    updatedAt. A failed read shows the locked plan, as the review loop would use, and keeps no entry."""
    repo, number = row["repo"], row["number"]
    key = [row.get("headRefOid"), row.get("updatedAt")]
    if entry and entry.get("key") == key and None not in key and _entry_fresh(entry, now):
        p = _replay_plan(repo, number, entry["calls"])
        if not p["gh_error"]:
            return p, entry
    p, calls = _fetch_plan(repo, number)
    return p, None if p["gh_error"] else {"key": key, "at": now, "calls": calls}


def cached_plans():
    """{"owner/repo#N": routing_pr} for every fresh PR in the cache, recomputed with no gh: what the
    endpoint returns after a routing table or override edit. Display only: the review loop reads live."""
    out, now = {}, time.time()
    for k, e in _read_routing_cache().items():
        repo, _, number = k.rpartition("#")
        if release._REPO_RE.fullmatch(repo) and number.isdigit() and int(number) >= 1 and _entry_fresh(e, now):
            out[k] = routing_pr(_replay_plan(repo, int(number), e["calls"]))
    return out


def plan_for(repo, number):
    """routing_pr of one PR, read live, as the review loop does."""
    return routing_pr(review.plan(f"{repo}#{number}"))


def review_routing_data(products, warnings):
    """Settings > Policies > Review routing: the routing table and, for the open PRs of the products'
    repos (at most ROUTING_MAX_PRS, one `gh pr list` per repo per build), the plan each gets. A PR's gh
    reads are cached in review-routing-cache.json by (repo, number, head, updatedAt). A gh failure is an
    error on the page and a warning, never a failed build."""
    out = {"lenses": list(review.PLAN_LENSES), "tiers": list(review.TIERS), "maxRounds": review.MAX_ROUNDS,
           "moneyMinRounds": review.MONEY_MIN_ROUNDS, "table": None, "prs": [], "more": 0,
           "repoErrors": {}, "error": None}
    try:
        out["table"] = review.routing_table()
    except FactoryError as e:
        out["error"] = str(e)
        warnings.append(f"review routing: {e}")
        return out
    repos = sorted({r for p in products.values() for r in p.get("repos") or []}) if sources.github_allowed() else []
    rows = []
    for repo in repos:
        try:
            listed = sources.gh_json("pr", "list", "--repo", repo, "--state", "open", "--limit", str(ROUTING_MAX_PRS + 1),
                                     "--json", "number,title,headRefOid,updatedAt,isDraft,url")
            if not isinstance(listed, list):
                raise FactoryError("gh pr list returned no list")
            rows += [{"repo": repo, **r} for r in listed if isinstance(r, dict) and type(r.get("number")) is int]
        except Exception as e:
            out["repoErrors"][repo] = board._err(e)
    if repos and len(out["repoErrors"]) == len(repos):
        out["error"] = "; ".join(f"{r}: {m}" for r, m in out["repoErrors"].items())
    for repo, msg in out["repoErrors"].items():
        warnings.append(f"review routing: {repo}: {msg}")
    rows.sort(key=lambda r: (r["repo"], r["number"]))
    out["more"] = max(0, len(rows) - ROUTING_MAX_PRS)
    rows = rows[:ROUTING_MAX_PRS]
    cache = _read_routing_cache()
    now = time.time()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:  # plan() never raises: a gh failure locks that PR
            done = list(store.pmap(pool, lambda r: _routing_plan(r, cache.get(f"{r['repo']}#{r['number']}"), now), rows))
    except Exception as e:  # e.g. a damaged review.overrides: the table still shows
        out["error"] = out["error"] or f"plans: {board._err(e)}"
        warnings.append(f"review routing: {e}")
        return out
    # entries of PRs now merged or closed drop out; a repo whose list failed keeps its entries
    keep = {k: e for k, e in cache.items() if k.rpartition("#")[0] in out["repoErrors"]}
    keep.update({f"{r['repo']}#{r['number']}": e for r, (_, e) in zip(rows, done) if e})
    if keep != cache:
        with store.lock():
            store.write(ROUTING_CACHE, keep)
    out["prs"] = [{"repo": r["repo"], "number": r["number"], "title": r.get("title") or "", "url": r.get("url"),
                   "draft": bool(r.get("isDraft")), "sha": r.get("headRefOid") or p["sha"],
                   **routing_pr(p)}
                  for r, (p, _) in zip(rows, done)]
    return out


def digest_data(now, warnings):
    try:
        from . import digest as digest_mod
        cfg = digest_mod.digest()
    except Exception as e:
        warnings.append(f"digest.json: {e}")
        return {"enabled": False, "daily_cap_usd": 1.0, "spend_today": 0.0,
                "at": None, "result": None, "error": str(e), "last_run": None}
    hist = cfg.get("history", [])
    last = hist[-1] if hist else {}
    spend = digest_mod.today_spend(cfg, now) + digest_mod.other_jobs_spend(now)
    cap = float(cfg.get("daily_cap_usd", 1.0))
    last_run = {
        "at": last.get("at"),
        "result": last.get("result"),
        "error": last.get("error"),
    } if last else None
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "daily_cap_usd": cap,
        "spend_today": spend,
        "today_spend": spend,
        "at": last.get("at"),
        "result": last.get("result"),
        "error": last.get("error"),
        "last_run": last_run,
    }


def uptime_data(warnings):
    """Uptime Kuma status-page snapshot and recent webhook alerts. Errors become warnings."""
    st = uptime.status()
    if st.get("error"):
        warnings.append(f"uptime: {st['error']}")
    try:
        alerts = uptime.recent_alerts()
    except Exception as e:
        warnings.append(f"uptime.jsonl: {e}")
        alerts = []
    return {**st, "alerts": alerts, "dispatchAfter": uptime.dispatch_after()}


def _gtm_pending():
    """Today's batch count for the nav, read only while the gtm pack is on: a broken pack module never stops a build."""
    try:
        if not packs.active("gtm"):
            return 0
        from . import gtm_batch
        return gtm_batch.pending_count()
    except (store.FactoryError, ImportError):
        return 0


def collect(now=None):
    now = now or datetime.now(timezone.utc)
    today = now.date()
    warnings = []
    products = store.products()  # none on a new instance: the page opens on Settings > Products & sources
    raw = [p for p in store.projects() if p["product"] in products]
    asked = sources.phase_prs_keys(raw)
    rows = sources.prs_for(asked, warnings)
    raw = sync_phases(raw, rows, warnings)
    warnings.extend(sources.stale_phases(raw, rows, today))
    projects = [x for x in (project_data(p, products[p["product"]], today, warnings) for p in raw) if x]
    ids = {p["id"] for p in projects}
    cost_ctx = {}
    agents, tok, token_history, agent_tokens, token_warnings, agent_rates, agents_down = agents_data(
        products, raw, now, warnings, cost_ctx=cost_ctx)
    if "events" in cost_ctx and "thread_map" in cost_ctx:
        all_events = cost_ctx["events"]
        session_to_thread = cost_ctx["thread_map"]
    else:
        cutoff_events = min((now - timedelta(days=30)).timestamp(), budget.month_bounds(now)[1])
        all_events, _ = tokens.load_events(cutoff_events, warnings=token_warnings, now=now)
        session_to_thread = None
    cutoff_30d_costs = (now - timedelta(days=30)).timestamp()
    events_30d = [e for e in all_events if (e.get("time") or 0) >= cutoff_30d_costs]
    try:
        project_costs = tokens.compute_project_costs(
            raw, products=products, events=events_30d, session_to_thread=session_to_thread,
            merged_prs_map=rows, now=now)
    except Exception as e:
        warnings.append(f"project cost accounting: {e}")
        project_costs = {"summary": {}, "projects": []}
    budget_meta = {}
    try:
        product_budgets = budget.status_all(
            now=now, products=products, projects=raw, events=all_events,
            session_to_thread=session_to_thread, meta=budget_meta)
    except Exception as e:
        warnings.append(f"product budgets: {e}")
        product_budgets = []
    acct_budget_meta = {}
    try:
        account_budgets = budget.status_accounts(
            now=now, accounts=[] if store.added_instance() else None, events=all_events,  # the quota accounts are the machine's
            session_to_thread=session_to_thread, meta=acct_budget_meta)
    except Exception as e:
        warnings.append(f"account budgets: {e}")
        account_budgets = []
    for w in [*(budget_meta.get("warnings") or []), *(acct_budget_meta.get("warnings") or [])]:
        if w not in warnings:
            warnings.append(w)
        if w not in token_warnings:
            token_warnings.append(w)
    try:
        pr_costs = tokens.compute_pr_costs(
            raw, products=products, window="30d", events=events_30d, session_to_thread=session_to_thread,
            now=now, warnings=warnings, limit=tokens.PR_COST_LIMIT,
        )
    except Exception as e:
        warnings.append(f"PR cost accounting: {e}")
        pr_costs = {"summary": {}, "projects": [], "rows": []}
    for a in agents:
        if a["project"] not in ids:
            a["project"] = None
    box = store.read("inbox.json", {"items": [], "resolved": []})
    levers = []
    t3_hcs = {}
    try:
        t3_hcs = t3.thread_handles()
    except Exception:
        pass
    for a in agents:  # if T3 could not be read again, the agent rows still name live threads
        if a.get("thread") and a.get("hc"):
            t3_hcs.setdefault(a["thread"], a["hc"])

    for it in box["items"]:
        if it["project"] not in ids:
            warnings.append(f"inbox {it['id']}: project {it['project']!r} is not on the page")
            continue
        levers.append(lever(it, t3_hcs))
    open_ids = {lv["id"] for lv in levers}
    answers = {k: v for k, v in store.read("answers.json", {}).items() if k in open_ids}
    pr_keys = sorted({k for p in projects for k in p["prs"]})
    routing_block = review_routing_data(products, warnings)
    heads = {f"{r['repo']}#{r['number']}".lower(): r["sha"] for r in routing_block["prs"] if r.get("sha")}
    protos, proto_error = protos_data(warnings, heads=heads)
    autopilot_rows = autopilot_data(products, raw, now, warnings)
    board_rows = board_data(products, now, warnings)
    digest_block = digest_data(now, warnings)
    try:
        assign_block = assign.data(agents, now)
    except FactoryError as e:
        warnings.append(f"assign: {e}")
        assign_block = assign.empty()
    roadmap_block = roadmap_data(projects, agents, today, warnings)
    effort_block = effort.data(warnings)
    try:
        pm_total = pm.sweep(now)["total"]
    except Exception as e:  # a malformed phase must cost the PM badge, not the whole page
        warnings.append(f"product manager: {e}")
        pm_total = 0
    t3_url = None
    try:
        t3_url = config.t3_url()
    except FactoryError as e:
        warnings.append(f"t3.url: {e}")
    t3_env = t3.environment_id()
    if t3_url and not t3_env and os.path.exists(t3.db_path()):
        warnings.append(f"Open in T3 is off: the T3 environment id cannot be read next to {store.machine_path(t3.db_path())}")
    t3_cfg = {"url": t3_url, "env": t3_env} if (t3_url and t3_env) else None
    all_prs = {**rows, **sources.prs_for([k for k in pr_keys if k not in asked], warnings)}
    for lv in levers:
        lv.update(focus_data(lv, agents, projects, all_prs))
    try:  # its agents, accounts and fill queue are the machine's: /api/control answers instance #1 only
        control_block = None if store.added_instance() else pm.control_view(
            now, prs=all_prs, events=all_events, session_to_thread=session_to_thread)
    except Exception as e:
        warnings.append(f"control: {e}")
        control_block = None
    try:
        bug_repos = intake.intake()["repos"]
    except FactoryError as e:
        warnings.append(str(e))
        bug_repos = {}
    starter_marker = config.get("starter")
    data = {
        "builtAt": iso(now),
        "t3": t3_cfg,
        "assign": assign_block,
        "products": {k: {"name": v.get("name", k)} for k, v in products.items()},
        "productRepos": {k: list(v.get("repos") or []) for k, v in products.items()},
        "bugRepos": bug_repos,
        "projects": projects, "agents": agents, "tokens": tok,
        "agentRates": agent_rates, "agentsDown": agents_down,
        "tokenHistory": token_history, "agentTokens": agent_tokens,
        "tokenWarnings": token_warnings,
        "tokenSourcesLoaded": token_history.get("sourcesLoaded", True),
        "eurUsdRate": tokens.EUR_USD_RATE,
        "projectCosts": project_costs,
        "productBudgets": product_budgets,
        "productBudgetUnattributedUsd": budget_meta.get("unattributedUsd", 0.0),
        "prCosts": pr_costs,
        "accountBudgets": account_budgets,
        "accountBudgetUnattributedUsd": acct_budget_meta.get("unattributedUsd", 0.0),
        "skills": skills_data(now, warnings),
        "protos": protos, "protoError": proto_error,
        "features": features_data(now, warnings),
        "autopilot": autopilot_rows,
        "board": board_rows,
        "supervisor": supervisor_data(now, warnings),
        "reviewRouting": routing_block,
        "uptime": uptime_data(warnings),
        "effort": effort_block,
        "levels": levels.data(warnings),
        "org": org.org_data(now, warnings, agents=agents, agents_down=agents_down),
        "roadmap": roadmap_block,
        "pm": {"total": pm_total},
        "control": control_block,
        "fit": fit.data(warnings),
        "digest": digest_block,
        "levers": levers, "answers": answers,
        "prs": all_prs, "log": log_rows(box, raw, ids), "provColors": PROV_COLORS,
        "warnings": list(dict.fromkeys(warnings)), "relayConfigured": bool(relay.get_webhook()),
        "githubAllowed": sources.github_allowed(),
        "machineRoutes": not store.added_instance(),  # false: the page hides the screens that read the machine's routes
        "starter": isinstance(starter_marker, dict) and starter_marker.get("sample") is True,  # the Today banner until removed or kept
        "gtmPending": _gtm_pending(),
        "officeInstalled": bool(os.path.exists(store.path("site", "office.html"))),
    }
    if t3_cfg:  # every session the page links to, so a closed one shows a disabled button
        try:
            t3_cfg["closed"] = t3.closed_threads(_thread_ids(data))
        except Exception as e:  # T3 unreadable: grey nothing out, but say why
            t3_cfg["closed"] = []
            data["warnings"].append(f"Open in T3: cannot read T3 to find closed sessions: {e}")
    return data


def _thread_ids(obj):
    """Every T3 thread id the page data names (values of "thread" and "parentThread" keys)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("thread", "parentThread") and isinstance(v, str) and v:
                yield v
            else:
                yield from _thread_ids(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _thread_ids(v)


def public_view(data):
    """data with only the products named in config office.publicProducts (fail closed: none when unset)."""
    allowed = config.get("office.publicProducts") or []
    if not isinstance(allowed, list):
        allowed = []
    if not allowed:
        data.setdefault("warnings", []).append(
            "public office feed: no public products; set them with factory config set office.publicProducts '[\"key\", ...]' --as-json")
    out = {k: v for k, v in data.items() if k not in (
        "t3", "levels", "productBudgets", "productBudgetUnattributedUsd",
        "prCosts", "reviewRouting", "accountBudgets", "accountBudgetUnattributedUsd",
        "control", "gtmPending",
    )}
    out["products"] = {k: v for k, v in data.get("products", {}).items() if k in allowed}
    if isinstance(out.get("autopilot"), dict):
        out["autopilot"] = {k: v for k, v in out["autopilot"].items() if k != "pausedAll"}
    return out


def lever(it, handles=None):
    """An open inbox item as the page lists it. handles: {thread id: agent handle}."""
    if it.get("ask_to"):  # a held "Do it"
        it = ask.today_row(it)
    lv = {k: it.get(k) for k in ("id", "project", "kind", "title", "short", "from", "at", "context", "options", "reco", "why", "thread")}
    lv.update({k: it[k] for k in ("case", "none_of") if it.get(k)})  # the prototype a case ask names: the Inbox links it
    lv["applied"], lv["isAction"] = it["kind"] == "applied", it["kind"] == "action"
    tid = it.get("thread")
    lv["target"] = ((handles or {}).get(tid) if tid else None) or "no session"
    # a held "Do it" is code-routed, yet Approve sends its agent the request, the note and the files
    lv["no_agent"] = not tid and relay.code_read(it) and it.get("from") != ask.KIND  # the attach box then promises no agent
    lv["for_pm"] = it.get("for_pm") is True  # the page shows it as waiting on the project's PM
    if why := delegate.not_sendable(it):
        lv["noSend"] = why  # the page shows a lock instead of Send to...
    lv.update(delegate.view(it))  # delegation, returned, history, notes: only when the item was sent on
    lv["snooze"] = it.get("snooze")
    return lv


PR_IN_TEXT = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)|#(\d+)")


def focus_data(lv, agents, projects, prs):
    """What waits on this open item, for the Inbox's Focus mode, from data the page already has.
    agents: sessions paused on it (the one that asked, from its thread, and its parent). projects: 1 when its project is live and a phase
    has units blocked. prs: open PRs it names, by link or #N (a bare #N means one of its project's PRs).
    due: the soonest due day of an unfinished phase of its project, or None (an item has no deadline of its own).
    On an added instance only its own count: agents linked to its projects, and PRs of its projects. It reads no T3 and no gh."""
    p = next((x for x in projects if x["id"] == lv["project"]), None)
    live = bool(p) and not p.get("closedAt") and not p.get("parked")
    phases = [ph for ph in (p or {}).get("phases") or [] if ph[1] < ph[2]]  # [name, merged, total, start, due, inPR, blocked]
    text = " ".join(str(lv.get(k) or "") for k in ("title", "short", "context"))
    own = {k.lower() for k in (p or {}).get("prs") or []}
    mine = {}  # bare number -> the project's PRs with it; a number in two repos is ambiguous
    for k in (p or {}).get("prs") or []:
        mine.setdefault(k.split("#")[1], []).append(k)
    added = store.added_instance()  # an added instance owns its projects' PRs and its linked threads, not the machine's
    named = {}
    for repo, num, bare in PR_IN_TEXT.findall(text):
        key = f"{repo}#{num}" if num else (mine[bare][0] if len(mine.get(bare, [])) == 1 else None)
        row = next((v for k, v in prs.items() if key and k.lower() == key.lower()), None)
        if row and row[2] not in ("Merged", "Closed") and (not added or key.lower() in own):
            named[key.lower()] = key
    asked = next((a for a in agents if lv.get("thread") and a.get("thread") == lv["thread"]), None)
    paused = lambda a: a.get("state") == "waiting" and t3.own_row(a) and (a is asked or bool(asked and asked.get("parent")) and a.get("hc") == asked["parent"])  # the asking session, and the one that started it
    waiting = [a for a in agents if paused(a)]
    blocked = live and any(ph[6] for ph in phases)
    return {"unblocks": {"agents": len(waiting), "projects": int(blocked), "prs": len(named)},
            "unblocksNames": {"agents": [a.get("hc") or a.get("thread") for a in waiting if a.get("hc") or a.get("thread")],
                              "projects": [p.get("name") or p["id"]] if blocked else [],
                              "prs": sorted(named.values())},
            "due": min((ph[4] for ph in phases if ph[4]), default=None) if live else None}


def render(data):
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    if tpl.count(MARKER) != 1:
        raise FactoryError(f"template {TEMPLATE} must contain {MARKER} exactly once")
    ui = ""
    for path in sorted(glob.glob(os.path.join(os.path.dirname(TEMPLATE), "ui", "*.js"))):
        with open(path, encoding="utf-8") as f:
            ui += f.read()
    tpl = tpl.replace(UI_MARKER, ui)
    # cron and agents build concurrently: write under the state lock, and never let a build that
    # started earlier replace the page a later one already wrote. The stamp goes first, so a crash
    # between the two writes can only make the next older build skip, never a newer one.
    built = t3.ts(data["builtAt"])
    with store.lock():
        raw = None
        try:
            with open(store.path("site", "built-at"), encoding="utf-8") as f:
                raw = f.read().strip()
                stamp = t3.ts(raw)
                if stamp and stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
        except FileNotFoundError:
            stamp = None
        except ValueError:
            data.setdefault("warnings", []).append(
                f"{store.path('site', 'built-at')} said {raw!r}, unparsable: ignored")
            stamp = None
        if stamp and stamp > datetime.now(timezone.utc) + FUTURE_SLACK:
            data.setdefault("warnings", []).append(
                f"{store.path('site', 'built-at')} said {iso(stamp)}, in the future (clock change?): ignored")
            stamp = None
        if stamp and stamp > built:
            data.setdefault("warnings", []).append(f"a build from {iso(stamp)} already wrote the page; this one was skipped")
            data["written"] = False
            return store.path("site", "factory.html")
        # The public feed is built before the page so its warnings reach the dashboard. On any failure it is
        # replaced by an empty office, never left stale: a product just made private must vanish.
        try:
            public = office_public.build_public_feed(public_view(data), office_public.public_salt())
        except Exception as e:
            data.setdefault("warnings", []).append(f"public office feed: {e}; published an empty office")
            public = {"builtAt": data["builtAt"], "products": {}, "projects": {}, "agents": []}
        # "<" only occurs inside JSON strings; escaping all of them stops "</script>" and "<!--<script" breakouts
        blob = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        store.write_text(os.path.join("site", "built-at"), data["builtAt"] + "\n")
        store.write_text(os.path.join("site", "factory.html"), tpl.replace(MARKER, blob))
        if not store.added_instance():  # the office feed names the machine; /api/office answers instance #1 only
            store.write(os.path.join("site", "office.json"), office.build_office_data(data))
        try:
            store.write(os.path.join("site-public", "office-public.json"), public)
        except OSError as e:
            # the old feed must not stay online: a product just made private would stay public
            with contextlib.suppress(OSError):
                os.remove(store.path("site-public", "office-public.json"))
            data.setdefault("warnings", []).append(f"public office feed not written: {e}")
    data["written"] = True
    return store.path("site", "factory.html")


def agent_events(agents, built_at):
    """Log an agent.status event for each agent whose state changed since the previous build."""
    try:
        with store.lock("events-agents.lock"):  # two builds at once must not both log the same change
            _agent_events(agents, built_at)
    except Exception as e:  # the page matters more than its event log
        print(f"warning: agent events: {type(e).__name__}", file=sys.stderr)


def _agent_events(agents, built_at):
    try:
        raw = store.read("events-agents.json", {})
    except FactoryError:  # damaged: start a new baseline instead of failing every build
        raw = {}
    if isinstance(raw, dict) and isinstance(raw.get("agents"), dict):
        prev, prev_at = raw["agents"], raw.get("at")
    else:  # damaged, or the flat map older builds wrote
        prev, prev_at = (raw if isinstance(raw, dict) else {}), None
    if isinstance(prev_at, str) and built_at < prev_at:
        return  # a build that collected later already logged and saved newer states
    cur = {}
    for a in agents:
        key = a.get("thread") or a["hc"]
        cur[key] = a["state"]
        if key in prev and prev[key] != a["state"]:
            store.emit("agent.status", thread=a.get("thread"), project=a.get("project"), hc=a["hc"],
                       old=prev[key], new=a["state"])
    store.write("events-agents.json", {"at": built_at, "agents": cur})


def build(now=None):
    try:
        roadmap.sync()  # a failing source is recorded in roadmap.json sources and shown on the page
    except Exception as e:
        print(f"warning: roadmap sync: {e}", file=sys.stderr)
    try:
        uploads.sweep(now)
    except Exception as e:
        print(f"warning: uploads sweep: {e}", file=sys.stderr)
    data = collect(now)
    path = render(data)
    if data["written"]:
        if not data.get("agentsDown"):  # states not read this build: no status change to log
            agent_events(data["agents"], data["builtAt"])
        try:
            flow.record(now)
        except Exception as e:  # the page matters more than the stage log
            print(f"warning: flow stages: {type(e).__name__}", file=sys.stderr)
    return path, data
