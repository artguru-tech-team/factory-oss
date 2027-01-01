"""Serve the built page and the answers API on 127.0.0.1.

GET  /                 the built page (~/.factory/site/factory.html)
GET  /api/answers      saved answers of the open inbox items
GET  /api/inbox/open   open inbox item ids ({"open": [ids...]})
GET  /api/inbox/item   ?id: one inbox item, open or answered, with its answer (owner)
GET  /i/<item id>      a link to an inbox item: the owner lands in Focus on it, anyone else gets a page without it
GET  /api/events       ?since=SEQ: the event log after SEQ ({"missed", "oldest", "events"})
GET  /api/uploads/<id> one attached video or image, in byte ranges
POST /api/inbox/snooze {"id": "<item id>", "until": "YYYY-MM-DD" | "YYYY-MM-DDTHH:MM:SSZ" (within 14 days) | null} or {"id": ..., "undo": <the snooze it returned>}
POST /api/answers      {"<item id>": {"choice": "a", "note": "...", "files": [{"id"}]}}: merged into answers.json
GET  /api/ask[/route]  the Ask panel: questions of a context, or who would answer; POST /api/ask sends one, or holds
                       a "Do it" until the owner answers its Today item (owner)
GET  /api/flow         one row per item across the seven stages, from stored data (flow.data; owner)
GET  /api/flow/item    one row (?id): its next-action button, stage history and questions asked about it (owner)
GET  /api/doctor       the last `factory doctor` run, from the cache; POST re-runs the checks (doctor.py; owner)
GET  /api/team         people and their roles (team.view); POST changes them (team.save)
POST /api/team/notify  {"person", "notify", "digest_time"}: one person's mail choice (team.save_notify)
POST /api/inbox/send|nudge|timeout|takeback  {"item", ...}: the owner (or a member, for what waits on them) sends an item on, or the owner manages one sent (delegate.py)
POST /api/inbox/handback  {"item", "note"} and /api/inbox/answer (as /api/answers): the person an item was sent to
GET  /api/phones       Settings > People & instances > Phones: pairing requests and paired phones (phone.py; owner). POST /api/phones/pair,
                       /confirm {"id", "number"}, /deny {"id"}, /remove {"id"}
GET  /pair, /m/...     the phone app (phone.py): no Access login and no key; its api needs the phone's session cookie

Every POST route is in POST_ROUTES, and team.RULES says who may call it.

Requests from this machine need the key (~/.factory/.key): ?k=KEY or an X-Factory-Key header, never a cookie (a
cookie on 127.0.0.1 reaches every port). Requests that came through the Cloudflare tunnel need a valid Access JWT (access_jwt.py) instead.
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sys
import threading
import traceback
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack, closing
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape as html_esc
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import access_jwt, ask, assign, autopilot, board, budget, build, cases, comms, config, delegate, doctor, effort, feature, fit, fixlane, flow, github_access, instances, intake, levels, notes, notify, office, packs, phone, pm, qr, questions, queue, quota, relay, release, review, roadmap, shares, sources, store, supervisor, support_outputs, t3, team, uploads, uptime

MAX_BODY = 64 * 1024
MAX_NOTE = 4000
MAX_FEATURE_IDEA = 500
MAX_NAME = 140
MAX_STEPS = 2000
MISSING_KEY = (b"<!doctype html><meta charset=utf-8><title>Missing key</title><body style='font:16px system-ui;"
               b"padding:2rem;background:#08090a;color:#d0d6e0'><p>Open the dashboard's public URL and sign in "
               b"with Cloudflare Access. From this machine, add <code>?k=</code> and the key in "
               b"<code>~/.factory/.key</code>.</p>")
PHONE_COOKIE = "factory_phone"  # the phone's session (phone.py), HttpOnly, on <instance>/m/ only
SESSION_AGE = phone.SESSION_DAYS * 86400  # the phone cookie's Max-Age, renewed on use
CLAIM_COOKIE = "factory_pair"  # a phone's claim on one pairing request, until the desktop confirms it
PHONE_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "template", "phone.html")


def csp(page):
    """Only the page's own inline script may run. If a domain zone has Cloudflare's Google tag
    gateway on, which injects GTM (and through it Microsoft Clarity) into every HTML response;
    this header keeps those scripts and their requests off the dashboard."""
    hashes = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode()
                      for m in re.findall(rb"<script(?![^>]*\bsrc\b)[^>]*>(.*?)</script>", page, re.S | re.I)) or "'none'"
    return ("default-src 'none'; script-src %s; style-src 'unsafe-inline'; font-src data:; img-src 'self' data: blob:; media-src 'self' blob:; "
            "connect-src 'self'; frame-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'" % hashes)


def save_answers(patch, who=team.OWNER, fresh_only=False):
    """Validate and merge answers; returns (status, body). who (team.Who) is the caller: anyone but the owner
    answers only what team.answer_refusal allows, and the saved answer names them. fresh_only refuses (409),
    under the lock, an item that already has an answer."""
    if not isinstance(patch, dict) or not 0 < len(patch) <= 50:
        return 400, {"error": "expected {id: {choice, note, files}}"}
    now = store.now_iso()
    relay_queue = []
    close_threadless = []
    touched = False
    held = next((it for it in store.inbox().get("items", []) if isinstance(it, dict) and it.get("id") in patch
                 and it.get("from") == ask.KIND and it.get("ask_id")), None)
    if held:
        return save_held(held, patch, who)
    attached = []
    try:  # where a note on an item with no thread goes reads T3: before the lock, which every writer waits on
        routes = {it["id"]: relay.threadless_route(it) for it in store.inbox().get("items", [])
                  if isinstance(it, dict) and it.get("id") in patch and not it.get("thread")}
    except store.FactoryError:
        routes = {}
    with store.lock():
        box = store.inbox()
        items = {it["id"]: it for it in box.get("items", []) if isinstance(it, dict) and "id" in it}
        resolved = {it["id"]: it for it in box.get("resolved", []) if isinstance(it, dict) and "id" in it}
        data = store.read("answers.json", {})
        for k, v in patch.items():
            it = items.get(k)
            if not it:
                res = resolved.get(k)
                if res:
                    ans = res.get("answer") or data.get(k)
                    answered_at = ans.get("at") if isinstance(ans, dict) else None
                    resolved_at = res.get("resolvedAt")
                    return 409, {
                        "error": "already handled",
                        "id": k,
                        "answeredAt": answered_at,
                        "resolvedAt": resolved_at,
                    }
                return 404, {"error": f"no open inbox item {k!r}"}
            if fresh_only and k in data:  # the phone only shows unanswered items: a queued offline answer never replaces a newer one
                return 409, {"error": "Already answered on another device. This answer was not saved.", "id": k}
            if why := team.answer_refusal(who, it, data.get(k)):
                return 403, {"error": why, "refused": "role"}
            if it.get("case") and not who.owner:  # a case answer changes the approved acceptance cases
                return 403, {"error": "Only the owner can answer an acceptance case.", "refused": "role"}
            if not isinstance(v, dict) or not isinstance(v.get("choice"), str) or v["choice"] not in {o[0] for o in it["options"]}:
                return 400, {"error": f"{k}: choice must be one of the item's options"}
            note = v.get("note") or ""
            if not isinstance(note, str) or len(note) > MAX_NOTE:
                return 400, {"error": f"{k}: note must be text under {MAX_NOTE} characters"}
            if it.get("from") == "scan" and v["choice"] == "c" and not note.strip():
                return 400, {"error": "Write your answer in the note first, or pick another option"}
            try:
                files = uploads.media(v.get("files"))
            except uploads.UploadError as e:
                return 400, {"error": f"{k}: {e}"}
            if files and not who.owner:  # uploading is the owner's, and so is handing a file to an agent
                return 403, {"error": "Only the owner can attach files.", "refused": "role"}
            data[k] = {"choice": v["choice"], "note": note, "at": now}
            if files:
                data[k]["files"] = files
                attached.append((files, it.get("project")))
            if not who.owner:  # no "by" means the owner answered: agents and the decision log read it
                data[k]["by"] = {"id": who.id, "name": who.name, **({"worker": True} if who.worker else {}),
                                 **({"sent": True} if not who.worker and team.active_delegation(it) else {})}
            if it.get("delegation") or it.get("history"):  # an item that was sent on keeps a line for the answer
                delegate.on_answer(it, who, next((o[1] for o in it["options"] if o[0] == v["choice"]), v["choice"]), datetime.now(timezone.utc))
                touched = True
            if it.get("thread"):
                relay_queue.append((it, v["choice"], note, now, None, None))
            elif note.strip() or files or relay.acts(it, v["choice"]):
                action, target_thread, route_reason = routes.get(k) or relay.threadless_route(it)
                if action != "skip":
                    relay_queue.append((it, v["choice"], note, now, target_thread, route_reason))
            else:
                close_threadless.append(k)
        # first, all at once: a protos.json that cannot be read, or a bad case, must not leave a half-saved answer
        signed, save_cases = cases.apply_answers([(items[k], v["choice"]) for k, v in patch.items()])
        signed = [k for k in signed if not items[k].get("thread")]
        store.write("answers.json", data)
        if touched:
            store.write("inbox.json", box)
        try:  # after the answers: if it fails, the answer is on record and `settle` applies it; the relay still runs
            save_cases()
        except Exception as e:
            sys.stderr.write(f"case update failed, the answer is saved and settle applies it: {e}\n")
            signed = []  # a check sign-off lives only in the case: its question stays open to be answered again
        for k in signed:  # a manual-check sign-off with no builder thread: the answer is all it needed
            store.close_item(k)
        for cid in close_threadless:
            try:
                relay.close_threadless_entries(cid, now)
            except Exception as e:
                sys.stderr.write(f"relay close failed: {e}\n")
        enqueued_any = False
        if relay_queue:
            for it, choice, note, at, target_thread, route_reason in relay_queue:
                try:
                    entry = relay.enqueue(it, choice, note, at, thread=target_thread, route_reason=route_reason,
                                          by=data[it["id"]].get("by"), files=data[it["id"]].get("files"))
                    if not isinstance(entry, dict) or entry.get("state") == "queued":
                        enqueued_any = True
                except Exception as e:
                    sys.stderr.write(f"relay enqueue failed: {e}\n")
    for files, project in attached:  # kept as long as the item's project
        uploads.attach(files, "project", project)
    if enqueued_any:
        try:
            relay.trigger_delivery_async()
        except Exception as e:
            sys.stderr.write(f"relay trigger failed: {e}\n")
    return 200, open_answers()


def save_snooze(patch):
    """{id, until: "YYYY-MM-DD" | null} or {id, undo: <the snooze that call returned>}."""
    if not isinstance(patch, dict) or not isinstance(patch.get("id"), str) \
            or ("until" in patch) == ("undo" in patch) or not isinstance(patch.get("undo", {}), dict):
        return 400, {"error": "expected {id, until} or {id, undo: <snooze>}"}
    try:
        return 200, {"id": patch["id"], "snooze": pm.snooze_item(patch["id"], patch.get("until"), undo=patch.get("undo"))}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_held(item, patch, who):
    """Approve or Reject a held "Do it" (ask.decide). It is the owner's, and answered on its own. An Approve also
    returns `held` {to, fellBack, warning} beside the answers: who it was queued for, and a reached budget."""
    if why := team.answer_refusal(who, item, None):
        return 403, {"error": why, "refused": "role"}
    v = patch[item["id"]]
    if len(patch) != 1 or not isinstance(v, dict) or v.get("choice") not in ("approve", "reject"):
        return 400, {"error": f"{item['id']}: answer it on its own, with approve or reject"}
    try:
        files = uploads.media(v.get("files"))
    except uploads.UploadError as e:
        return 400, {"error": f"{item['id']}: {e}"}
    note = v.get("note") or ""
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        return 400, {"error": f"{item['id']}: note must be text under {MAX_NOTE} characters"}
    try:
        rec, warning = ask.decide(item, v["choice"], note, files)
    except ask.AlreadyDecided:
        return 409, {"error": "already handled", "id": item["id"]}
    except store.FactoryError as e:  # the item stays open and its row shows why
        return 400, {"error": str(e).rstrip(".")}
    uploads.attach(files, "project", item.get("project"))
    if v["choice"] != "approve":
        return 200, open_answers()
    relay.trigger_delivery_async()
    return 200, {**open_answers(), "held": {"to": rec["to"], "fellBack": rec["fellBack"], "warning": warning}}


def open_answers():
    ids = {it["id"] for it in store.read("inbox.json", {"items": []})["items"] if isinstance(it, dict) and "id" in it}
    return {k: v for k, v in store.read("answers.json", {}).items() if k in ids}


ITEM_LINK_REFUSED = (b"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                     b"<title>Link for the owner</title><body style='font:15px/1.5 system-ui;margin:0;padding:2rem 1rem;"
                     b"background:#08090a;color:#d0d6e0'><main role=alert style='max-width:440px;margin:10vh auto;padding:20px;"
                     b"border-radius:12px;box-shadow:inset 0 0 0 1px #23252a;background:#0f1011'>"
                     b"<h1 style='font-size:18px;font-weight:600;color:#f7f8f8;margin:0 0 8px'>This link is for the owner</h1>"
                     b"<p>Links to inbox items open only for the owner. %WHO%, so the item is not shown here, not even its title.</p>"
                     b"<p>If the owner wants you to answer it, they send it to you with <b>Send to\xe2\x80\xa6</b>, and it shows in "
                     b"your own Today.</p><p><a href='%HOME%' style='color:#f7f8f8'>Go to my Today</a></p></main>")


def inbox_item(ref):
    """One inbox item by id, open or answered: what Focus shows for a link to it. None when no item has that id."""
    box = store.inbox()
    it = next((x for x in box.get("items", []) if x.get("id") == ref), None)
    state = "open"
    if it is None:
        it = next((x for x in box.get("resolved", []) if x.get("id") == ref and not x.get("superseded")), None)
        state = "answered"
    if it is None:
        return None
    out = {k: it.get(k) for k in ("id", "project", "title", "short", "options", "reco", "at")}
    out["state"] = state
    if state == "answered":  # as the decision log reads it
        out["answer"] = {**build.decision(it), "note": (it.get("answer") or {}).get("note") or ""}
    return out


def open_inbox():
    box = store.inbox()
    open_ids = [it["id"] for it in box.get("items", []) if isinstance(it, dict) and "id" in it]
    closed = {}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    data = store.read("answers.json", {})
    for res in box.get("resolved", []):
        if not isinstance(res, dict) or not res.get("id"):
            continue
        k = res["id"]
        resolved_at = res.get("resolvedAt")
        ans = res.get("answer") or data.get(k)
        answered_at = ans.get("at") if isinstance(ans, dict) else None
        ts = resolved_at or answered_at
        if ts and isinstance(ts, str):
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff:
                    closed[k] = {"resolvedAt": resolved_at, "answeredAt": answered_at}
            except Exception:
                pass
    state = {it["id"]: v for it in box.get("items", []) if isinstance(it, dict) and "id" in it and (v := delegate.view(it))}
    snooze = {it["id"]: it["snooze"] for it in box.get("items", []) if isinstance(it, dict) and "id" in it and it.get("snooze")}
    out = {"open": open_ids, "closed": closed, "snooze": snooze}
    if state:  # only when something was sent on, so a box that never was keeps its old answer
        out["state"] = state
    return out
def live_agent_rows():
    """The current agents rows that name a T3 thread, by thread id."""
    with closing(t3.connect()) as con:
        rows, _ = t3.agents(store.products(), store.projects(), con=con)
    return {r["thread"]: r for r in rows if r.get("thread") and t3.own_row(r)}


def live_agent_threads():
    """Return set of live T3 thread IDs from current agents data."""
    return set(live_agent_rows())


def is_subagent_thread(thread):
    return isinstance(thread, str) and t3.role_of(thread)[0] == "3"


def save_message(patch):
    """Validate thread and text; enqueues message; returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected {thread, text}"}
    if "retry" in patch:
        retry_id = patch.get("retry")
        if not isinstance(retry_id, str):
            return 400, {"error": "retry id must be a string"}
        entry = next((x for x in relay.load_outbox() if x.get("id") == retry_id), None)
        if not entry or entry.get("kind") not in (*relay.MESSAGE_KINDS, "answer"):
            return 400, {"error": f"unknown message {retry_id!r}"}
        if is_subagent_thread(entry.get("thread") or ""):
            return 400, {"error": "subagents cannot receive messages; message the parent"}
        # an idle dispatcher drops out of the agents rows after 24 h: open in T3 is enough to retry
        if entry.get("thread") not in live_agent_threads() and relay.is_thread_live(entry.get("thread")) is not True:
            return 400, {"error": "unknown or non-T3 thread"}
        with store.lock():
            outbox = relay.load_outbox()
            target = next((x for x in outbox if x.get("id") == retry_id), None)
            # only a finished attempt can be retried: retrying one in flight would send it twice
            if not target or target.get("state") not in ("failed", "stale", "queued", "undelivered"):
                return 400, {"error": "message is being sent or already sent"}
            target["state"] = "queued"
            target["tries"] = 0
            target["confirmTries"] = 0
            target["sends"] = target.get("sends", 0) + 1
            target["bodyId"] = f"{target['id']}-r{target['sends']}"
            target.pop("lastError", None)
            target.pop("claimedAt", None)
            target.pop("undeliveredAt", None)
            target.pop("undeliveredQueuedRunId", None)
            store.write(relay.RELAY_REL, outbox)
        relay.trigger_delivery_async()
        return 200, entry
    thread = patch.get("thread")
    if not isinstance(thread, str):
        return 400, {"error": "unknown or non-T3 thread"}
    if is_subagent_thread(thread):
        return 400, {"error": "subagents cannot receive messages; message the parent"}
    if thread not in live_agent_threads():
        return 400, {"error": "unknown or non-T3 thread"}
    text = patch.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        return 400, {"error": "text must be 1..2000 characters"}
    text = text.strip()
    try:
        files = uploads.check(patch.get("files"))
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    item_id = patch.get("item")
    if item_id is not None:
        # a message sent from a Waiting on you row quotes the question it is about
        if not isinstance(item_id, str):
            return 400, {"error": "item must be an inbox item id"}
        it = next((x for x in store.inbox().get("items", []) if isinstance(x, dict) and x.get("id") == item_id), None)
        if not it:
            return 404, {"error": f"no open inbox item {item_id!r}"}
        # ponytail: checked outside the lock, so two tabs linking one question at once can both send; the
        # second is told the winner in itemThread. Single owner, so rare; one lock over check+enqueue+link fixes it.
        if it.get("thread") and it["thread"] != thread:
            return 400, {"error": f"{item_id} belongs to another session; message that one", "itemThread": it["thread"]}
        title = str(it.get("title") or "")
        text = f"About {item_id} ({title[:120]}): {text}"
    entry = relay.enqueue_message(thread, text + uploads.agent_text(files))
    uploads.attach(files, "message", thread)
    if item_id is not None:
        item_thread = it.get("thread")
        if patch.get("link") is True and not item_thread:
            try:  # the message is queued: a failed link must not make the page resend it
                item_thread = link_item(item_id, thread)
            except Exception as e:
                sys.stderr.write(f"link {item_id} to {thread}: {e}\n")
        # the row badge shows the thread the item really has, not the one the page asked for
        entry = {**entry, "itemThread": item_thread}
    relay.trigger_delivery_async()
    return 200, entry


def link_item(item_id, thread):
    """Record thread on an open inbox item asked outside T3 (never replaces one). An answer saved
    before the link was never relayed, so it is relayed now, in the same lock. Returns the item's
    thread afterwards (None when the item is gone)."""
    with store.lock():
        box = store.inbox()
        it = next((x for x in box.get("items", []) if isinstance(x, dict) and x.get("id") == item_id), None)
        if not it or it.get("thread"):
            return it.get("thread") if it else None
        it["thread"] = thread
        store.write("inbox.json", box)
        ans = store.read("answers.json", {}).get(item_id)
        if isinstance(ans, dict) and ans.get("choice"):
            ans_at = ans.get("at")
            already_routed = any(
                x.get("itemId") == item_id
                and x.get("thread")
                and x.get("state") != "stale"
                and (not ans_at or x.get("at") == ans_at)
                for x in relay.load_outbox()
            )
            if not already_routed:
                relay.enqueue(it, ans["choice"], ans.get("note") or "", ans_at or store.now_iso(), by=ans.get("by"),
                              files=ans.get("files"))
        return thread


def save_assign(patch):
    """Assign an agent to a project: {project, mode:"new", provider, brief} asks the dispatcher session to
    launch one; {project, mode:"existing", thread, brief} links a free live session and briefs it.
    Returns (status, relay entry) like save_message, so Retry reuses /api/messages."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected {project, mode, brief, provider|thread}"}
    brief = patch.get("brief")
    if not isinstance(brief, str) or not brief.strip() or len(brief.strip()) > 2000:
        return 400, {"error": "brief must be 1..2000 characters"}
    brief = brief.strip()
    mode = patch.get("mode")
    if mode not in ("new", "existing"):
        return 400, {"error": "mode must be new or existing"}
    pid = patch.get("project")
    try:
        project = store.find_project(pid) if isinstance(pid, str) else None
    except store.FactoryError:
        project = None
    if not project:
        return 404, {"error": f"no project {pid!r}"}
    try:
        files = uploads.check(patch.get("files"))
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    brief += questions.project_text(pid) + uploads.agent_text(files)
    if mode == "new":
        from . import effort
        if effort.is_paused(pid) and patch.get("force") is not True:
            return 409, {"error": f"project {pid!r} is paused in the effort dial (level 0)", "paused": True}
        provider = patch.get("provider")
        if provider not in assign.PROVIDERS:
            return 400, {"error": f"provider must be one of {', '.join(assign.PROVIDERS)}"}
        disp = assign.dispatcher()
        if not disp:
            return 409, {"error": "the dispatcher session is offline", "fix": assign.FIX}
        asked = assign.live_pending(assign.read_pending(), pid, datetime.now(timezone.utc))  # a corrupt file fails here, before anything is queued
        if asked and patch.get("force") is not True:
            return 409, {"error": f"an agent is already starting for this project (asked {asked})", "pending": True}
        entry = relay.enqueue_message(disp, assign.dispatch_text(project, provider, brief))
        with store.lock():
            assign.add_pending(pid, provider, entry["id"], datetime.now(timezone.utc))
    else:
        rows = live_agent_rows()
        thread = patch.get("thread")
        if not isinstance(thread, str) or thread not in rows:
            return 400, {"error": "unknown or non-T3 thread"}
        if is_subagent_thread(thread):
            return 400, {"error": "subagents cannot receive messages; message the parent"}
        if thread == config.get("assign.dispatcher"):
            return 400, {"error": "the dispatcher session launches agents; it cannot be one"}
        # the same project again is a re-send (Edit brief after a failed delivery), not a conflict
        if rows[thread].get("project") not in (None, pid):
            return 409, {"error": f"thread already works on project {rows[thread]['project']!r}"}
        with store.lock():
            linked = store.thread_links().get(thread)
            if linked not in (None, pid) and linked in {p["id"] for p in store.projects()}:  # another tab linked it since the rows were read
                return 409, {"error": f"thread already works on project {linked!r}"}
            store.set_thread_link(thread, pid)
        entry = relay.enqueue_message(thread, brief)
    uploads.attach(files, "project", pid)
    relay.trigger_delivery_async()
    return 200, entry


def save_proto(patch):
    """Validate or send back a prototype's latest version; returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected {id, action, reason}"}
    pid = patch.get("id")
    action = patch.get("action")
    if not isinstance(pid, str) or action not in ("validate", "sendback"):
        return 400, {"error": "id and action (validate|sendback) are required"}
    seen = patch.get("v")
    if type(seen) is not int:
        return 400, {"error": "v (the version on screen) is required"}
    reason = patch.get("reason") or ""
    if not isinstance(reason, str):
        return 400, {"error": "reason must be text"}
    reason = reason.strip()
    if len(reason) > 2000:
        return 400, {"error": "reason must be at most 2000 characters"}
    ids = patch.get("notes") or [] if action == "sendback" else []
    if action == "sendback" and not reason and not ids:
        return 400, {"error": "a reason or a ticked note is required to send back"}
    try:
        files = uploads.media(patch.get("files")) if action == "sendback" else []
    except uploads.UploadError as e:
        return 400, {"error": str(e)}
    with store.lock():
        protos = store.protos()
        proto = store.find_proto(protos, pid)
        if not proto:
            return 404, {"error": f"no prototype {pid!r}"}
        latest = proto["versions"][0]
        if latest.get("v") != seen:
            # an agent added a newer version after the page was built: never decide on one nobody has opened
            return 409, {"error": f"v{latest.get('v')} replaced v{seen}", "version": latest}
        if latest.get("status") != "waiting":
            # the page was built before this decision (another tab, or a reload before the next build)
            return 409, {"error": f"v{latest.get('v')} is already {latest.get('status')}", "version": latest}
        date = datetime.now(timezone.utc).strftime("%d %b %Y")
        picked = []
        try:
            if action == "validate":
                if err := cases.apply_validate(latest, patch):
                    return 400, {"error": err}
                latest["status"] = "validated"
                latest["decisions"] = [f"Validated on {date}"]
                if archived := notes.archive_locked(pid, latest["v"]):
                    latest["archived_notes"] = archived
            else:
                picked = notes.send_locked(pid, latest["v"], ids) if ids else []
                latest["status"] = "sent-back"
                # every reader of a send-back (the feature pipeline, pm fill, proto context) reads the reason: the notes
                # go in it, and the owner's own words stay apart for the page
                latest["sent_back_reason"] = "\n\n".join(x for x in (notes.agent_text(pid, picked), reason) if x)
                if picked:
                    latest["sent_back_notes"] = len(picked)
                    latest["sent_back_note"] = reason
                if files:
                    latest["sent_back_files"] = files
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        store.save_protos(protos)
        thread = latest.get("thread")
        name = proto.get("feature") or ""
        v = latest.get("v")
        if action == "validate":
            text = f"Prototype {name} v{v}: validated"
        else:
            text = f"Prototype {name} v{v}: sent back: {latest['sent_back_reason']}"
    uploads.attach(files + [f for n in picked for f in n.get("files") or []], "project", proto.get("project"))
    try:
        f = feature.owner_of(pid)
        if f and (f.get("at") or 0) <= 2:  # later stages never read the prototype again
            # the feature pipeline reads the decision and starts the next agent itself: a message would start a second one
            waits = feature_waits(f)
            why = f"feature {f['id']} takes it from here" + (f" when {waits}" if waits else "")
            return 200, {"delivered": False, "feature": f["id"], "waits": bool(waits), "why": why, "version": latest}
        to, who, ids = proto_route(proto, thread)
        failed = feature.owner_of(pid, failed=True)
        failed = f"feature {failed['id']} failed: Retry on its page" if failed else ""
        if not to:
            why = "not in T3: no agent of it, project thread, PM agent or dispatcher can take it"
            return 200, {"delivered": False, "version": latest, "why": f"{why}; {failed}" if failed else why}
        if to != thread:
            gone = (f"Its original agent ({thread}) is gone, stopped or replaced" if thread
                    else "No original agent thread is recorded for it")
            text = (f"{text}\nThis is about prototype {pid} (project {', '.join(ids) or 'none'}). {gone}, so this "
                    "reaches you: pass it on to whoever continues that work.")
        if failed:
            text += f"\nIts {failed}."
        if f:
            text += f"\nFeature {f['id']} is past the prototype stage and does not read this decision."
        if to != thread:
            now = datetime.now(timezone.utc)
            if any(pm._guarded([], "fill", lambda: pm.fill_continues(pm.state(), i, now), False) for i in ids):
                text += f" If nobody continues, pm fill sends an agent after {pm.SENT_DAYS} days."
        relay.enqueue_message(to, text + uploads.agent_text(files))
    except Exception as e:  # the decision is saved (T3 unreadable, outbox corrupt): say so instead of a 500
        sys.stderr.write(f"factory serve: proto relay failed: {type(e).__name__}\n")
        return 200, {"delivered": False, "why": f"message not queued ({type(e).__name__})", "version": latest}
    try:
        latest = mark_handed(pid, v, to)
    except Exception as e:  # queued all the same: without the mark, fill may send an agent early
        sys.stderr.write(f"factory serve: proto handoff not recorded: {type(e).__name__}\n")
    relay.trigger_delivery_async()
    return 200, {"delivered": True, "to": who, "thread": to, "version": latest}


def save_notes(patch):
    """POST /api/proto-notes {action, id (prototype), ...}: the owner's notes on a prototype (feature f11).
    add {text, pin: {sel, dx, dy} | null, vp, files}, edit {note, text, files}, delete {note}, restore {note},
    check {note, ok}, settings {value: on|off|default, project?}. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    a, pid = patch.get("action"), patch.get("id")
    try:
        if a == "settings":
            return 200, {"settings": notes.set_default(patch.get("value"), patch.get("project"))}
        if not isinstance(pid, str):
            return 400, {"error": "id (the prototype) is required"}
        if a in ("add", "edit"):
            files = uploads.media(patch.get("files"))
            if a == "add":
                note = notes.add(pid, patch.get("text"), patch.get("pin"), patch.get("vp"), files)
            else:
                note = notes.edit(pid, patch.get("note"), patch.get("text"), files)
            uploads.attach(files, "proto", pid)
            return 200, {"note": note}
        if a == "delete":
            return 200, {"note": notes.delete(pid, patch.get("note"))}
        if a == "restore":
            return 200, {"note": notes.restore(pid, patch.get("note"))}
        if a == "check":
            if not isinstance(patch.get("ok"), bool):
                return 400, {"error": "ok must be true (Fixed) or false (Not fixed)"}
            return 200, {"notes": notes.check(pid, patch.get("note"), patch["ok"])}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 400, {"error": "action is add, edit, delete, restore, check or settings"}


def notes_data(q):
    """GET /api/proto-notes[?id=<prototype>]: one prototype's notes, or the unsent counts of all and the Settings."""
    pid = q.get("id", [None])[0]
    try:
        if pid:
            return 200, {"notes": notes.listing(pid)}
        return 200, {"summary": notes.summary(), "settings": notes.settings()}
    except store.FactoryError as e:
        return 500, {"error": str(e)}


def mark_handed(pid, v, thread):
    """Record on version v of prototype pid that `thread` got the owner's decision (pm fill reads it). The version."""
    with store.lock():
        protos = store.protos()
        version = next(x for x in store.find_proto(protos, pid)["versions"] if x.get("v") == v)
        version["handed"] = {"thread": thread, "at": store.now_iso()}
        store.save_protos(protos)
    return version


def feature_waits(f):
    """What has to end before feature f acts on a decision, "" when nothing does."""
    waits = []
    if pm._guarded([], "autopilot", lambda: autopilot._all_paused(store.autopilot()), True):
        waits.append("autopilot is no longer paused")
    if pm._guarded([], "levels", lambda: levels.level("send-agent", f.get("product"), f.get("project")), None) == "off":
        waits.append("the send-agent level is no longer off")
    return " and ".join(waits)


def proto_route(proto, thread):
    """(thread, who, project ids) for a prototype decision no feature takes: the first thread pm.can_continue accepts,
    of the version's own, its project's (the autopilot's, then the linked ones, newest link first), the PM agent and the
    dispatcher. thread None: nobody. Raises when T3 cannot be read."""
    if relay.is_thread_live(thread or "-") is None:  # any id: None means T3 cannot be read, never "nobody is live"
        raise store.FactoryError("T3 cannot be read")
    projects = pm._guarded([], "projects", store.projects, [])
    links = pm._guarded([], "thread-projects.json", store.thread_links, {})
    ap = pm._guarded([], "autopilot", lambda: store.autopilot()["projects"], {})
    ids = [p["id"] for p in projects if not p.get("closedAt") and pm.proto_in(proto, p, links)]
    own = [ap[i]["thread"] for i in ids if i in ap and ap[i]["enabled"]]
    own += [t for t, i in reversed(list(links.items())) if i in ids]
    st = pm.state()
    for tid, who in [(thread, "the agent"), *((t, "the project's thread") for t in own),
                     (pm.agent_thread(), "the PM agent"), (assign.dispatcher(), "the dispatcher")]:
        if pm.can_continue(st, tid) is True:
            return tid, who, ids
    return None, None, ids


def save_features(patch):
    """POST /api/features: create or retry a feature. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected {action, ...}"}
    action = patch.get("action")
    if action == "create":
        project = patch.get("project")
        idea = patch.get("idea")
        repo = patch.get("repo")
        if not isinstance(project, str) or not project.strip():
            return 400, {"error": "project is required"}
        if not isinstance(idea, str) or not idea.strip():
            return 400, {"error": "idea is required"}
        idea = idea.strip()
        if len(idea) > MAX_FEATURE_IDEA:
            return 400, {"error": f"idea must be at most {MAX_FEATURE_IDEA} characters"}
        if repo is not None and not isinstance(repo, str):
            return 400, {"error": "repo must be text"}
        project = project.strip()
        repo = (repo or "").strip()
        try:
            proj = store.find_project(project)
            if not repo:
                repos = (store.products().get(proj["product"]) or {}).get("repos") or []
                if len(repos) == 1:
                    repo = repos[0]
                elif not repos:
                    return 400, {"error": f"repo is required (product {proj['product']!r} has no configured repos)"}
                else:
                    return 400, {"error": f"repo is required (product {proj['product']!r} has multiple repos)"}
            rec, _ = feature.create(idea, repo, project, by="owner", files=uploads.check(patch.get("files")),
                                    answers=questions.check_answers(patch.get("answers")))
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    elif action == "retry":
        fid = patch.get("id")
        if not isinstance(fid, str) or not fid.strip():
            return 400, {"error": "id is required"}
        fid = fid.strip()
        try:
            rec, _ = feature.retry(fid, by="owner")
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        if isinstance(rec, dict) and rec.get("action") == "busy":
            return 409, {"error": "the feature is being advanced right now; try again in a minute"}
        if not isinstance(rec, dict) or "action" in rec or "idea" not in rec:
            rec, _ = feature.show(fid)
    else:
        return 400, {"error": "action must be create or retry"}
    try:
        relay.trigger_delivery_async()
    except Exception as e:
        sys.stderr.write(f"feature relay trigger failed: {e}\n")
    return 200, rec


def _named(patch, field):
    """A product and one line of text, or an error message."""
    if not isinstance(patch, dict):
        return None, None, "expected a JSON object"
    product, text = patch.get("product"), patch.get(field)
    if not isinstance(product, str) or product not in store.products():
        return None, None, "unknown product"
    text = " ".join(text.split()) if isinstance(text, str) else ""
    if not 4 <= len(text) <= MAX_NAME:
        return None, None, f"{field} must be 4 to {MAX_NAME} characters"
    return product, text, None


def create_project(patch):
    """POST /api/projects {product, name, kind, metric, baseline, target}: returns (status, the project as the page
    draws it). A loop needs its metric, baseline and target: the build does not show one without them."""
    product, name, err = _named(patch, "name")
    if err:
        return 400, {"error": err}
    kind, extra = patch.get("kind"), {}
    if kind == "loop":
        metric = patch.get("metric")
        if not isinstance(metric, str) or not metric.strip() or len(metric) > MAX_NAME:
            return 400, {"error": "say what is measured"}
        extra["metric"] = " ".join(metric.split())
        for k in ("baseline", "target"):
            v = patch.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return 400, {"error": f"{k} must be a number"}
            extra[k] = v
    elif kind != "build":
        return 400, {"error": "kind must be build or loop"}
    try:
        files = uploads.check(patch.get("files"))
        p = store.add_project(product, kind, name, files=files, answers=questions.check_answers(patch.get("answers")), **extra)
        uploads.attach(files, "project", p["id"])
        return 200, build.project_data(p, store.products()[product], datetime.now(timezone.utc).date(), [])
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def ask_questions(patch):
    """POST /api/questions {project, idea, repo} for a feature, or {product, idea} for a new project. Returns
    (status, {found, questions})."""
    if isinstance(patch, dict) and patch.get("project") is not None:
        try:
            project = store.find_project(patch["project"]) if isinstance(patch["project"], str) else None
        except store.FactoryError:
            project = None
        if not project:
            return 404, {"error": "no such project"}
        patch = {**patch, "product": project["product"]}
    else:
        project = None
    product, idea, err = _named(patch, "idea")
    if err:
        return 400, {"error": err}
    if not project:
        try:  # before the questions, not after the owner answered them
            store.refuse_same_name(product, idea, store.projects())
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    repos = store.products()[product].get("repos") or []
    repo = patch.get("repo") if patch.get("repo") in repos else repos[0] if repos else None
    try:
        return 200, questions.ask(idea, product, project, repo)
    except store.FactoryError as e:
        return getattr(e, "status", 502), {"error": str(e)}


def report_bug(patch):
    """POST /api/bugs {product, title, steps, repo, new}: file an intake issue for the owner. 409 with the open
    issues that look the same, unless new is true. Returns (status, body)."""
    product, title, err = _named(patch, "title")
    if err:
        return 400, {"error": err}
    steps, repo = patch.get("steps") or "", patch.get("repo")
    if not isinstance(steps, str) or len(steps) > MAX_STEPS:
        return 400, {"error": f"steps must be at most {MAX_STEPS} characters"}
    try:
        mapped = intake.intake()["repos"].get(product)
        repos = store.products()[product].get("repos") or []
        if repo is None:
            repo = mapped or (repos[0] if len(repos) == 1 else None)
        elif repo not in repos and repo != mapped:
            return 400, {"error": "this repo is not one of the product's"}
        if not repo:
            return 400, {"error": "pick the repo" if repos else f"no repo is set for {product}, so there is nowhere to file a bug"}
        files = uploads.check(patch.get("files"))
        jam = next((x["url"] for x in files if intake.JAM_RE.match(x.get("url", ""))), None)
        res, _ = intake.run(product, title, steps, jam=jam, group="the dashboard", new=patch.get("new") is True, owner_repo=repo,
                            material=uploads.ref_lines([x for x in files if not jam or x.get("url") != jam]))
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    if not res["filed"]:
        return 409, {"error": "already reported", **res}
    uploads.attach(files, "bug", f"{res['repo']}#{res['number']}")
    return 200, res


def save_upload(query, data):
    """POST /api/uploads?name=&size=&type= with the first slice, then ?id=&offset= with each next one.
    Returns (status, {id, have, size})."""
    def arg(k):
        return query.get(k, [""])[0]

    def num(k):
        if not re.fullmatch(r"[0-9]{1,12}", arg(k)):
            raise uploads.UploadError(f"{k} must be a whole number")
        return int(arg(k))
    try:
        if arg("id"):
            uid, offset = arg("id"), num("offset")
        else:
            uid, offset = uploads.start(arg("name"), num("size"), arg("type"))["id"], 0
        return 200, {"id": uid, "have": uploads.append(uid, offset, data), "size": uploads.meta(uid)["size"]}
    except uploads.UploadError as e:
        return e.status, {"error": str(e), **e.extra}


def save_autopilot(patch):
    """POST /api/autopilot: toggle / save / add / send / cap / default / pause / resume. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    if action in ("pause", "resume"):
        return 200, autopilot.set_paused(action == "pause")
    if action in ("cap", "default"):
        value = patch.get("value")
        if action == "default" and (err := autopilot.max_error(value)):
            return 400, {"error": err}
        if type(value) is not int or value < 1:
            return 400, {"error": "value must be a whole number, 1 or more"}
        key = "daily_cap" if action == "cap" else "default_max_per_day"
        autopilot.set_limit(key, value)
        return 200, {key: value}
    if action == "toggle":
        pid, enabled = patch.get("project"), patch.get("enabled")
        if not isinstance(pid, str) or not isinstance(enabled, bool):
            return 400, {"error": "project (string) and enabled (boolean) are required"}
        try:
            autopilot.set_enabled(pid, enabled)
        except KeyError as e:
            return 404, {"error": e.args[0]}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        return 200, {"project": pid, "enabled": enabled}
    if action == "save":
        pid = patch.get("project")
        if not isinstance(pid, str):
            return 400, {"error": "project is required"}
        goal, every = patch.get("goal"), patch.get("every_hours")
        use_proposal = patch.get("use_proposal") is True
        if not use_proposal and goal is not None and (not isinstance(goal, str) or not goal.strip()):
            return 400, {"error": "goal must be non-empty text"}
        if every is not None and (err := autopilot.every_error(every)):
            return 400, {"error": err}
        events = patch.get("events")
        if events is not None and (err := autopilot.events_error(events)):
            return 400, {"error": err}
        workers = patch.get("workers")
        if workers is not None and (err := autopilot.workers_error(workers)):
            return 400, {"error": err}
        own = patch.get("max_per_day")
        if own is not None and (err := autopilot.max_error(own)):
            return 400, {"error": err}
        with store.lock():
            cfg = store.autopilot()
            entry = cfg.get("projects", {}).get(pid)
            if entry is None:
                return 404, {"error": f"no autopilot project {pid!r}"}
            on = {**autopilot.events_of(entry), **(events or {})}
            if (err := autopilot.wake_error(entry.get("every_hours", autopilot.DEFAULT_EVERY) if every is None else every, on)):
                return 400, {"error": err}
            if use_proposal:
                prop = entry.get("proposal")
                if not prop or not prop.get("goal"):
                    return 400, {"error": "no proposed goal to use"}
                entry["goal"] = prop["goal"]
                entry["goal_status"] = "set"
                entry["proposal"] = None
                entry["goal_source"] = "proposal"
            elif goal is not None:
                if goal.strip() != (entry.get("goal") or "").strip():  # the page sends the goal with every save
                    entry["goal_source"] = "page"
                entry["goal"] = goal.strip()
                entry["goal_status"] = "set"
                entry["proposal"] = None
            if every is not None:
                entry["every_hours"] = every
            if events is not None:
                entry["events"] = on
            if workers is not None:
                entry["workers"] = workers
            if own is not None:
                entry["max_per_day"] = own
            elif "max_per_day" in patch:  # null: back to the default
                entry.pop("max_per_day", None)
            store.save_autopilot(cfg)
        return 200, entry
    if action == "add":
        pid = patch.get("project")
        thread = patch.get("thread")
        goal = patch.get("goal")
        every = patch.get("every_hours", autopilot.DEFAULT_EVERY)
        enabled = patch.get("enabled", False)
        events = patch.get("events", {})
        ask = patch.get("ask") is True
        if (err := autopilot.events_error(events)):
            return 400, {"error": err}
        events = {**autopilot.events_of({}), **events}
        if not isinstance(pid, str):
            return 400, {"error": "project is required"}
        if not isinstance(thread, str):
            return 400, {"error": "thread is required"}
        if not ask:
            if not isinstance(goal, str) or not goal.strip():
                return 400, {"error": "goal must be non-empty text"}
        else:
            goal = ""
            enabled = False
        if (err := autopilot.every_error(every)) or (err := autopilot.wake_error(every, events)):
            return 400, {"error": err}
        if not isinstance(enabled, bool):
            return 400, {"error": "enabled must be a boolean"}
        own = patch.get("max_per_day")
        if own is not None and (err := autopilot.max_error(own)):
            return 400, {"error": err}
        try:
            store.find_project(pid)
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        if not autopilot.drivable(thread):
            return 400, {"error": f"thread {autopilot.NOT_DRIVABLE}"}
        try:
            if thread not in autopilot.agent_rows(store.products(), store.projects()):
                return 400, {"error": "thread is not a live T3 thread"}
        except Exception as e:
            return 400, {"error": f"cannot read T3: {type(e).__name__}"}
        with store.lock():
            cfg = store.autopilot()
            if pid in cfg.get("projects", {}):
                return 409, {"error": f"project {pid!r} is already on autopilot"}
            if (other := autopilot.thread_taken(cfg, thread, pid)):
                return 409, {"error": f"that session already runs autopilot for {other!r}"}
            cfg["projects"][pid] = autopilot.make_entry(
                thread, goal.strip(), every, enabled, max_per_day=own, events=events, goal_source="page",
                goal_status="asked" if ask else "set", asked_at=store.now_iso() if ask else None)
            store.save_autopilot(cfg)
        if ask:
            msg = autopilot.ask_message(pid)
            relay.enqueue_message(thread, msg, kind="autopilot")
            try:
                relay.trigger_delivery_async()
            except Exception:
                pass
        return 200, cfg["projects"][pid]
    if action == "ask":
        pid = patch.get("project")
        if not isinstance(pid, str):
            return 400, {"error": "project is required"}
        note = patch.get("note")
        with store.lock():
            cfg = store.autopilot()
            entry = cfg.get("projects", {}).get(pid)
            if entry is None:
                return 404, {"error": f"no autopilot project {pid!r}"}
            thread = entry.get("thread")
            if not thread:
                return 400, {"error": "no thread configured for this project"}
            entry["goal_status"] = "asked"
            entry["proposal"] = None
            entry["asked_at"] = store.now_iso()
            autopilot._record(entry, "asked session for goal" + (f": {note}" if note else ""), datetime.now(timezone.utc), pid)
            store.save_autopilot(cfg)
        msg = autopilot.ask_message(pid, note=note)
        relay.enqueue_message(thread, msg, kind="autopilot")
        try:
            relay.trigger_delivery_async()
        except Exception:
            pass
        return 200, entry
    if action == "propose":
        pid = patch.get("project")
        if not isinstance(pid, str):
            return 400, {"error": "project is required"}
        err = patch.get("error")
        goal = patch.get("goal")
        why = patch.get("why", "")
        with store.lock():
            cfg = store.autopilot()
            entry = cfg.get("projects", {}).get(pid)
            if entry is None:
                return 404, {"error": f"no autopilot project {pid!r}"}
            if err:
                if err not in ("busy", "failed"):
                    return 400, {"error": "error must be busy or failed"}
                entry["goal_status"] = err
                entry["proposal"] = None
                autopilot._record(entry, f"proposal error: {err}", datetime.now(timezone.utc), pid)
            else:
                if not isinstance(goal, str) or not goal.strip():
                    return 400, {"error": "goal must be non-empty text"}
                entry["proposal"] = {"goal": goal.strip(), "why": str(why).strip(), "at": store.now_iso()}
                entry["goal_status"] = "proposed"
                autopilot._record(entry, f"proposed goal: {goal.strip()}", datetime.now(timezone.utc), pid)
            store.save_autopilot(cfg)
        return 200, entry
    if action == "send":
        pid = patch.get("project")
        if not isinstance(pid, str):
            return 400, {"error": "project is required"}
        try:
            res = autopilot.nudge_project(pid, allow_waiting=patch.get("confirmed") is True, by="owner")
        except store.FactoryError as e:
            return 404, {"error": str(e)}
        return 200, res
    return 400, {"error": f"unknown action {action!r}"}


def save_board(patch):
    """POST /api/board: promote / close / send_back / auto_promote / refresh. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    if action == "auto_promote":
        enabled = patch.get("enabled")
        if not isinstance(enabled, bool):
            return 400, {"error": "enabled (boolean) is required"}
        with store.lock():
            data = board.set_auto_promote(enabled)
        return 200, {"auto_promote": data["auto_promote"]}
    if action == "refresh":
        data = board.collect(store.products())
        data["auto_promote"] = board.auto_promote()
        data["max_per_day"] = fixlane.max_per_day()
        return 200, data
    repo, number, text = patch.get("repo"), patch.get("number"), patch.get("text")
    try:
        result = board.act(action, repo, number, text)
    except board.BoardError as e:  # a validation/state refusal (400/409/502), not a gh failure
        return e.status, {"error": str(e)}
    return 200, result


def roadmap_data(query):
    """GET /api/roadmap?product=P: items with flags, live agents and progress, sources, cap."""
    try:
        return 200, roadmap.view(query.get("product", [None])[0])
    except store.FactoryError as e:
        return 500, {"error": str(e)}


def save_effort(patch):
    """POST /api/effort: update pool, project levels, reviewers, and reviewer assignments. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}

    try:
        updated = False
        if "pool" in patch:
            effort.set_pool(patch["pool"])
            updated = True

        if "level" in patch and "project" in patch:
            effort.set_level(patch["project"], patch["level"])
            updated = True
        elif "levels" in patch:
            effort.set_levels(patch["levels"])
            updated = True
        elif "lv" in patch:
            effort.set_levels(patch["lv"])
            updated = True

        if "reviewer" in patch and "project" in patch:
            effort.set_reviewer_assignment(patch["project"], patch["reviewer"])
            updated = True
        elif "reviewer_assignments" in patch:
            effort.set_reviewer_assignments(patch["reviewer_assignments"])
            updated = True
        elif "rv" in patch:
            effort.set_reviewer_assignments(patch["rv"])
            updated = True

        if "reviewers" in patch:
            if isinstance(patch["reviewers"], list):
                with store.lock():
                    cfg = effort.load()
                    validated_revs = []
                    for r in patch["reviewers"]:
                        if not isinstance(r, dict):
                            continue
                        rid = str(r.get("id", "")).strip()
                        name = str(r.get("name", "")).strip() or rid
                        rate = effort.validate_reviewer_rate(r.get("rate", 4))
                        if rid:
                            validated_revs.append({"id": rid, "name": name, "rate": rate})
                    if not any(r["id"] == effort.DEFAULT_REVIEWER_ID for r in validated_revs):
                        validated_revs.insert(0, dict(effort.DEFAULT_REVIEWERS[0]))
                    cfg["reviewers"] = validated_revs
                    store.write(effort.EFFORT_REL, cfg)
                updated = True

        action = patch.get("action")
        if action == "add_reviewer":
            effort.add_reviewer(patch.get("name", ""), patch.get("rate", 4), patch.get("id"))
            updated = True
        elif action == "remove_reviewer":
            effort.remove_reviewer(patch.get("id"))
            updated = True
        elif action == "set_rate":
            effort.set_reviewer_rate(patch.get("id"), patch.get("rate"))
            updated = True
        elif action == "recalculate_dates":
            dates = effort.recalculate_dates(project_id=patch.get("project"))
            return 200, {"dates": dates}
        elif action == "apply_dates":
            if not patch.get("project"):
                return 400, {"error": "project is required to apply dates"}
            recalc = effort.apply_recalculated_dates(patch["project"])
            return 200, recalc
        elif action == "split":
            return 200, effort.project_split(project_id=patch.get("project"))
        elif action == "reviewer_workload":
            workloads = effort.reviewer_workloads()
            note = effort.reviewer_bottleneck_note(workloads=workloads)
            return 200, {"workloads": workloads, "note": note}

        if not updated:
            return 400, {"error": "pool field is required (or levels, reviewers, reviewer_assignments)"}

        res = effort.data()
        res["message"] = "Applied. Dispatch and reviewer assignments use the new split from the next nudge."
        return 200, res
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_levels(patch):
    """POST /api/levels: {action: set, id, level} | {action: reset, id} | {action: reset-all} |
    {action: dismiss-upgrade, id} | {action: ack-downgrade, id}, each with an optional product or project scope,
    or {action: caps[, cap][, busy]}. A locked action is refused whatever the verb. This is the owner's page, so
    every write is by="owner": the one way to loosen a level or raise a cap (the CLI only tightens). Returns
    (status, {ok, levels: the fresh page block})."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    scope = {k: None if patch.get(k) == "" else patch.get(k) for k in ("product", "project")}
    if any(v is not None and not isinstance(v, str) for v in scope.values()):
        return 400, {"error": "product and project must be strings"}
    try:
        if action in ("set", "reset", "dismiss-upgrade", "ack-downgrade"):
            act = levels.validate_action(patch.get("id"))
            if act["locked"]:
                return 400, {"error": act["lockWhy"]}
            if action == "set":
                levels.set_level(act["id"], patch.get("level"), by="owner", **scope)
            elif action == "reset":
                levels.reset_level(act["id"], by="owner", **scope)
            elif action == "dismiss-upgrade":
                levels.dismiss_upgrade(act["id"], **scope)
            else:
                levels.ack_downgrade(act["id"], **scope)
        elif action == "reset-all":
            levels.reset_all(by="owner", **scope)
        elif action == "caps":
            if patch.get("cap") is None and patch.get("busy") is None:
                return 400, {"error": "cap or busy is required"}
            pm.set_auto(cap=patch.get("cap"), busy=patch.get("busy"), by="owner")
        else:
            return 400, {"error": "action must be one of set, reset, reset-all, caps, dismiss-upgrade, ack-downgrade"}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "levels": levels.data()}


def quota_data(query):
    """GET /api/quota[?needs_claude=1&private=1]: the Quota board, read fresh (the host app's files are small and local)."""
    return quota.board(needs_claude=query.get("needs_claude") == ["1"], private=query.get("private") == ["1"])


def save_quota(patch):
    """POST /api/quota: {action: "set", account, family, out | left, until?} sets a family by hand;
    {action: "clear", account, family?} goes back to the host app's reading. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action, account, family = patch.get("action"), patch.get("account"), patch.get("family")
    if not isinstance(account, str) or not account:
        return 400, {"error": "account is required"}
    if family is not None and not isinstance(family, str):
        return 400, {"error": "family must be a string"}
    try:
        if action == "clear":
            return 200, {"cleared": quota.clear_mark(account, family)}
        if action == "set":
            return 200, quota.set_mark(account, family or "", out=patch.get("out") is True, left=patch.get("left"),
                                       until=patch.get("until") or None)
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 400, {"error": "action is set or clear"}


def save_budget(patch):
    """POST /api/budget: {action: "set", product | account, monthly} or {action: "clear", product | account}.
    Owner dashboard action (by="owner"): sets, raises, lowers, or clears product and worker account monthly caps.
    Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    if action not in ("set", "clear"):
        return 400, {"error": "action must be set or clear"}
    product, account = patch.get("product"), patch.get("account")
    if (product is not None and not isinstance(product, str)) or (account is not None and not isinstance(account, str)):
        return 400, {"error": "product and account must be strings"}
    product = product.strip() if isinstance(product, str) and product.strip() else None
    account = account.strip() if isinstance(account, str) and account.strip() else None
    if bool(product) == bool(account):
        return 400, {"error": "pass either product or account, not both"}
    try:
        if action == "set":
            monthly = patch.get("monthly")
            if monthly is None:
                return 400, {"error": "monthly is required"}
            val = (budget.set_account_monthly(account, monthly, by="owner")
                   if account else budget.set_monthly(product, monthly, by="owner"))
        else:
            val = (budget.set_account_monthly(account, 0, by="owner")
                   if account else budget.set_monthly(product, 0, by="owner"))
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    pmeta, ameta = {}, {}
    out = {
        "ok": True,
        "monthlyUsd": val,
        "productBudgets": budget.status_all(meta=pmeta),
        "productBudgetUnattributedUsd": pmeta.get("unattributedUsd", 0.0),
        "accountBudgets": budget.status_accounts(meta=ameta),
        "accountBudgetUnattributedUsd": ameta.get("unattributedUsd", 0.0),
    }
    if account:
        out["account"] = account
    else:
        out["product"] = product
    return 200, out


ROADMAP_FIELDS = ("id", "lane", "before", "id_in", "id_out", "product", "title", "due", "note", "project")


def save_roadmap(patch):
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    bad = [k for k in ROADMAP_FIELDS if patch.get(k) is not None and not isinstance(patch[k], str)]
    if bad:
        return 400, {"error": f"must be strings: {', '.join(bad)}"}
    action = patch.get("action")
    if action not in ("move", "swap", "add", "set"):
        return 400, {"error": "action must be move, swap, add, or set"}
    try:
        if action == "move":
            iid = patch.get("id")
            lane = patch.get("lane")
            if not iid or not lane:
                return 400, {"error": "id and lane are required"}
            before = patch.get("before")
            item = roadmap.move(iid, lane, before=before)
            return 200, {"ok": True, "item": item}
        elif action == "swap":
            id_in = patch.get("id_in")
            id_out = patch.get("id_out")
            if not id_in or not id_out:
                return 400, {"error": "id_in and id_out are required"}
            before = patch.get("before")
            res = roadmap.swap(id_in, id_out, before=before)
            return 200, {"ok": True, **res}
        elif action == "add":
            prod = patch.get("product")
            lane = patch.get("lane")
            title = patch.get("title")
            if not prod or not lane or not title:
                return 400, {"error": "product, lane, and title are required"}
            try:
                files = uploads.check(patch.get("files"))
            except uploads.UploadError as e:
                return 400, {"error": str(e)}
            item = roadmap.add(prod, lane, title)
            if files:
                warning = item.get("warning")
                item = roadmap.update(item["id"], note="Files and links:\n" + "\n".join(uploads.ref_lines(files)))
                uploads.attach(files, "roadmap", item["id"])
                if warning:
                    item = {**item, "warning": warning}
            return 200, {"ok": True, "item": item}
        elif action == "set":
            iid = patch.get("id")
            if not iid:
                return 400, {"error": "id is required"}
            files = None if patch.get("files") is None else uploads.media(patch["files"])  # None: leave them
            item = roadmap.update(iid, title=patch.get("title"), due=patch.get("due"),
                                  note=patch.get("note"), project=patch.get("project"), files=files)
            if files:
                uploads.attach(files, "roadmap", iid)
            return 200, {"ok": True, "item": item}
    except roadmap.RoadmapError as e:
        if e.code == "now_full":
            return 409, {"error": "now_full", "now": e.now}
        elif e.code == "notion_error":
            return 502, {"error": str(e)}
        elif e.code == "notion_partial":
            return 502, {"error": str(e), "partial": True}
        elif e.code == "readonly":
            return 423, {"error": str(e)}
        return 400, {"error": str(e)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}

def board_data():
    """GET /api/board: the cached board (cards, fetchedAt, error, repoErrors) plus auto_promote."""
    if not sources.github_allowed():
        return {"cards": [], "fetchedAt": None, "error": None, "repoErrors": {},
                "auto_promote": board.auto_promote(), "max_per_day": fixlane.max_per_day(),
                "githubAllowed": False}
    cached = store.read("board-cache.json", {"cards": [], "fetchedAt": None})
    return {"cards": cached.get("cards", []), "fetchedAt": cached.get("fetchedAt"),
            "error": cached.get("error"), "repoErrors": cached.get("repoErrors", {}),
            "auto_promote": board.auto_promote(), "max_per_day": fixlane.max_per_day(),
            "githubAllowed": True}


def board_timeline(query):
    repo = query.get("repo", [None])[0]
    raw = query.get("number", [None])[0]
    if not repo or not raw:
        return 400, {"error": "repo and number are required"}
    try:
        number = int(raw)
    except (ValueError, TypeError):
        return 400, {"error": "number must be a positive whole number"}
    try:
        return 200, board.timeline(repo, number)
    except board.BoardError as e:
        return e.status, {"error": str(e)}


def _product_meta(name, p):
    """Display fields the dashboard reads for a product (name, colour, short id, flow label)."""
    return {"name": comms.product_name(name), "color": p.get("color") or "", "short": p.get("short") or name,
            "flow_label": p.get("flow_label") or ""}


def queue_data():
    """GET /api/queue: release.json["queue"] snapshot plus products config names, flows and modes."""
    rel = release.release()
    snap = rel.get("queue")
    if not snap:
        snap = {"at": None, "products": {}}
    else:
        snap = dict(snap)
        today = datetime.now(timezone.utc).astimezone(queue.TUNIS).date()
        snap["products"] = {
            name: {**ps, "pipe": queue.live_pipe(rel, name, ps["pipe"], today, ps.get("at") or snap.get("at"))}
            if isinstance(ps, dict) and isinstance(ps.get("pipe"), dict) else ps
            for name, ps in (snap.get("products") or {}).items()}

    prods_cfg = {}
    for name, p in rel.get("products", {}).items():
        prods_cfg[name] = {
            **_product_meta(name, p),
            "repo": p.get("repo"),
            "flow": p.get("flow"),
            "mode": p.get("mode"),
            "base": queue.wanted_base(p),
        }
    snap["product_configs"] = prods_cfg

    return snap


def release_data():
    """GET /api/release: per-product release state (today's verdict, hold, pause, mode, last journal events)."""
    rel = release.release()
    now = release._now_utc(None)
    status, _ = release.status(now=now)
    own_paused = rel.get("paused", {})
    # release events only: develop-queue events share the journal and would push "shipped" out of any window
    rel_journal = [e for e in rel.get("journal", []) if isinstance(e, dict) and not str(e.get("event", "")).startswith("queue-")]
    products = {}
    for name, st in status["products"].items():
        p = rel.get("products", {}).get(name, {})
        events = [e for e in rel_journal if e.get("product") == name]
        last = events[-1] if events else None
        # "held" is written between started and shipped, so judge in flight on start/finish events only
        run = next((e for e in reversed(events) if e.get("event") in ("started", "shipped", "rolled-back", "rollback-failed")), None)
        v = st.get("verdict") or None
        reasons = (v or {}).get("reasons") or []
        err = next((str(r) for r in reasons if str(r).startswith("could not read")), None)
        hold = st.get("hold")
        if isinstance(hold, dict):
            since = release._try_parse_utc(str(hold.get("since") or ""))
            left = max(0.0, (release.UNHOLD_AFTER - (now - since)).total_seconds() / 3600) if since else 0.0
            hold = {**hold, "remaining_hours": math.ceil(left * 10) / 10}  # round up: never enable Unhold early
        else:
            hold = None
        products[name] = {
            **_product_meta(name, p),
            "repo": p.get("repo"),
            "mode": p.get("mode"),
            "paused": bool(own_paused.get(name)),
            "verdict": {k: v[k] for k in ("verdict", "reasons", "ship", "held", "at", "score", "relayError") if k in v} if v else None,
            "error": err,
            "hold": hold,
            "inFlightSince": run.get("at") if run and run.get("event") == "started" else None,
            "lastEvent": last.get("event") if last else None,
            "journal": events[-5:],
        }
    return {"paused": status["paused"], "products": products, "journal": rel_journal[-5:]}


def save_release(patch):
    """POST /api/release: {action: pause|resume|unhold, product: <name>|"*"}. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action, product = patch.get("action"), patch.get("product")
    if action not in ("pause", "resume", "unhold"):
        return 400, {"error": "action must be pause, resume or unhold"}
    if not isinstance(product, str) or not product:
        return 400, {"error": "product is required"}
    if product == "*" and action == "unhold":
        return 400, {"error": "unhold needs one product"}
    try:
        {"pause": release.pause, "resume": release.resume, "unhold": release.unhold}[action](product)
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, release_data()


def save_supervisor(patch):
    """POST /api/supervisor: {live: bool} sets supervisor.live under the store lock. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    live = patch.get("live")
    if not isinstance(live, bool):
        return 400, {"error": "live (boolean) is required"}
    try:
        supervisor.set_live(live)
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, build.supervisor_data()


def review_routing_state():
    """GET /api/review-routing: the routing table, the per-PR overrides and the cached plans as saved
    now (no gh), so a reload before the next build still shows an edit. Returns (status, body)."""
    try:
        return 200, {"table": review.routing_table(), "overrides": review._overrides(config.get("review.overrides")),
                     "plans": build.cached_plans()}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_review_routing(patch):
    """POST /api/review-routing, one of
    {action: "set", tier, lenses?: [lens...], rounds?, models?: {lens: model}}: edit one tier of the routing table;
    {action: "override", target: "owner/repo#N", tier, why}: route that PR by another tier;
    {action: "reset", target}: drop its override.
    review.routing_update refuses what the money lock forbids; a target must be a product repo.
    "set" answers {table, plans} (every cached plan, recomputed with no gh); the others the one PR's plan.
    Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    try:
        if action == "set":
            lenses, models = patch.get("lenses"), patch.get("models")
            if lenses is not None and not (isinstance(lenses, list) and all(isinstance(l, str) for l in lenses)):
                raise store.FactoryError("lenses must be a list of lens names")
            if models is not None and not isinstance(models, dict):
                raise store.FactoryError("models must map a lens to a model name")
            review.routing_update(_str(patch, "tier"), enabled=None if lenses is None else set(lenses),
                                  rounds=_num(patch, "rounds", whole=True, optional=True), picked=models)
            return 200, {"table": review.routing_table(), "plans": build.cached_plans()}
        if action in ("override", "reset"):
            repo, number = review.parse_repo_pr(_str(patch, "target"))
            if repo.lower() not in {r.lower() for p in store.products().values() for r in p.get("repos") or []}:
                raise store.FactoryError(f"{repo} is not a repo of a configured product")
            if action == "reset":
                review.override(f"{repo}#{number}", off=True)
            else:
                review.override(f"{repo}#{number}", tier=_str(patch, "tier"), why=patch.get("why"))
            return 200, {"repo": repo, "number": number, **build.plan_for(repo, number)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 400, {"error": "action is set, override or reset"}


def comms_data():
    """GET /api/comms: changelogs, jobs, due, and rules summary per comms product in the release config."""
    rel = release.release()
    configured_products = rel.get("products", {})
    with store.lock():
        c_data = comms.comms()

    all_changelogs = c_data.get("changelogs", {})
    all_jobs = c_data.get("jobs", {})

    products = {}
    for prod, cfg in comms.comms_products().items():
        prod_data = _product_meta(prod, configured_products[prod])
        if prod not in c_data.get("since", {}):
            prod_data["not_started"] = True

        # 1. changelogs (newest first, at most 10)
        prod_cls = [
            cl for cl in all_changelogs.values()
            if isinstance(cl, dict) and cl.get("product") == prod
        ]
        prod_cls.sort(key=lambda x: x.get("at") or "", reverse=True)
        prod_data["changelogs"] = prod_cls[:10]

        # 2. jobs (all statuses, newest first)
        prod_j = [
            j for j in all_jobs.values()
            if isinstance(j, dict) and j.get("product") == prod
        ]
        prod_j.sort(key=lambda x: x.get("updated") or x.get("at") or x.get("id") or "", reverse=True)
        prod_data["jobs"] = prod_j
        prod_data["deferred"] = c_data.get("deferred", {}).get(prod, {})

        # 3. rules summary (internal list, big definition, Friday 10:00 Tunis, language order)
        internal_scopes_combined = sorted(comms.INTERNAL_SCOPES | cfg.get("internal_scopes", set()))
        internal_list = sorted(set(comms.INTERNAL_PREFIXES) | set(internal_scopes_combined) | {"no-comms", "dependencies", "admin", "agent"})
        prod_data["rules"] = {
            "internal_list": internal_list,
            "big_definition": "A PR linked to a roadmap FEAT row, or labelled 'big'. Everything else is small.",
            "friday_timing": "Friday 10:00 Tunis",
            "language_order": cfg.get("langs", []),
            "audiences": cfg.get("audiences", []),
        }

        # 4. the current due() list and window facts. A failure for one product must not break the others: return error for that product.
        try:
            prod_data["due"] = comms.due(prod, write=False)
        except Exception as e:
            prod_data["error"] = str(e)
            prod_data["due"] = []

        try:
            prod_data["window"] = comms.window(prod)
        except Exception as e:
            prod_data.setdefault("error", str(e))
            prod_data["window"] = {
                "not_started": True,
                "cutoff": None,
                "until": None,
                "pending": [],
                "big_pending": [],
                "unsynced": [],
            }

        products[prod] = prod_data

    return {"products": products}


_GH_PR_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)$", re.IGNORECASE)
_GH_ISSUE_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+", re.IGNORECASE)
_CL_PALETTE = ("#4670cf", "#8b5cf6", "#02b8cc", "#f2994a", "#e4f222", "#27a644")


def _pr_url_repo(url) -> str | None:
    m = _GH_PR_URL_RE.match(str(url or "").strip())
    return m.group(1) if m else None


def _rel_entry(
    prod: str, status: str, at: str, *,
    id: str | None = None, started_at: str | None = None, relanded_at: str | None = None,
    reland_note: str = "", sha: str = "", note: str = "", issue_url: str = "",
    items: list | None = None, pending_sync: bool = False,
) -> dict:
    return {
        "id": id or f"rel-{prod}-{at}", "product": prod, "status": status,
        "at": at, "startedAt": started_at, "relandedAt": relanded_at, "relandNote": reland_note,
        "sha": sha, "note": note, "issueUrl": issue_url,
        "items": items if items is not None else [], "pendingSync": pending_sync,
    }


def _wait_reason(rel: dict, prod: str, prod_name: str, p_cfg: dict, ps: dict, pipe: dict, today_tunis, dev_prs: list) -> tuple[str, bool, str | None, str]:
    err = ps.get("error") or pipe.get("error")
    if err:
        return f"Could not read waiting PRs: {err}", False, str(err), ""
    hold = (rel.get("holds") or {}).get(prod)
    if isinstance(hold, dict):
        raw_issue = (hold.get("issue") or "").strip()
        m_iss = _GH_ISSUE_URL_RE.search(raw_issue)
        hold_url = m_iss.group(0) if m_iss else ""
        clean_note = _GH_ISSUE_URL_RE.sub("", raw_issue).strip(" .:-—()[]")
        clean_note = re.sub(r"\bsee\s*$", "", clean_note, flags=re.IGNORECASE).strip(" .:-—")
        if clean_note.lower() in ("see", "issue"):
            clean_note = ""
        return f"Release hold active after rollback{f': {clean_note}' if clean_note else ''}.", True, None, hold_url
    paused = rel.get("paused") or {}
    if paused.get("*"):
        return "Releases are paused for all products.", False, None, ""
    if paused.get(prod):
        return f"Releases are paused for {prod_name}.", False, None, ""
    train = ps.get("train") if isinstance(ps.get("train"), dict) else {}
    if train.get("blocked"):
        return f"Blocked: {train.get('reason') or 'develop CI is red'}.", False, None, ""
    health = pipe.get("health")
    if isinstance(health, list) and health:
        return f"Production check failing ({', '.join(str(x) for x in health)}): next release held.", False, None, ""
    rel_prs = pipe.get("rel") or []
    if rel_prs and isinstance(rel_prs[0], dict) and rel_prs[0].get("number"):
        return f"Release PR #{rel_prs[0]['number']} is open and waiting for the next release window.", False, None, ""
    verdict = (rel.get("verdicts") or {}).get(today_tunis.isoformat(), {}).get(prod) or {}
    reasons = verdict.get("reasons") or []
    if dev_prs and reasons:
        return "; ".join(str(r) for r in reasons), False, None, ""
    if not dev_prs:
        return "Nothing was waiting at the last check.", False, None, ""
    nxt = "11:00" if p_cfg.get("flow") == "factory" else "07:30"
    return f"Waiting for the next weekday release window ({nxt} Tunis).", False, None, ""


def changelog_data() -> dict:
    """GET /api/changelog: read-only timeline, per-product status, and merged-not-in-prod items."""
    now_utc = datetime.now(timezone.utc)
    now_iso = store.iso(now_utc)
    try:
        rel = release.release()
    except Exception as e:
        print(f"changelog: failed to read release.json: {e}", file=sys.stderr)
        return {"generatedAt": now_iso, "error": "The release journal could not be read.", "products": [], "releases": [], "comingNext": {}}

    comms_err = None
    changelogs = {}
    plain = {}
    seen_repos: dict[str, set[str]] = {}
    try:
        c_data = comms.comms()
        plain = c_data["plain"]
        raw_cl = c_data.get("changelogs", {})
        if isinstance(raw_cl, dict):
            for k, cl in raw_cl.items():
                if not isinstance(k, str) or not isinstance(cl, dict):
                    continue
                cl_at = cl.get("at")
                if not isinstance(cl_at, str) or release._try_parse_utc(cl_at) is None:
                    continue
                cl_prod = cl.get("product") if isinstance(cl.get("product"), str) else ""
                cl_repo = cl.get("repo") if isinstance(cl.get("repo"), str) else ""
                if cl_prod and cl_repo:
                    seen_repos.setdefault(cl_prod, set()).add(cl_repo.lower())
                clean_items = []
                for it in (cl.get("items") if isinstance(cl.get("items"), list) else []):
                    if not isinstance(it, dict) or type(it.get("n")) is not int or it["n"] <= 0:
                        continue
                    it_repo = it.get("repo") if isinstance(it.get("repo"), str) else ""
                    it_url = it.get("url") if isinstance(it.get("url"), str) else ""
                    url_repo = _pr_url_repo(it_url) or ""
                    if cl_prod and (it_repo or url_repo):
                        seen_repos.setdefault(cl_prod, set()).add((it_repo or url_repo).lower())
                    clean_items.append({
                        "n": it["n"],
                        "title": it["title"] if isinstance(it.get("title"), str) else "",
                        "repo": it_repo,
                        "url": it_url,
                        "group": it["group"] if isinstance(it.get("group"), str) else "",
                        "big": bool(it.get("big")),
                        "mergedAt": it["mergedAt"] if isinstance(it.get("mergedAt"), str) else None,
                        "copy": it["copy"] if isinstance(it.get("copy"), dict) else {},
                        "unreadable": bool(it.get("unreadable")),
                        "reason": it["reason"] if isinstance(it.get("reason"), str) else "",
                    })
                changelogs[k] = {
                    "product": cl_prod,
                    "at": cl_at,
                    "repo": cl_repo,
                    "sha": cl["sha"] if isinstance(cl.get("sha"), str) else "",
                    "items": clean_items,
                }
    except Exception as e:
        print(f"changelog: failed to read comms.json: {e}", file=sys.stderr)
        comms_err = "The changelog notes could not be read."

    proj_by_pr = {}
    try:
        for p in store.projects():
            if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]:
                p_name = p.get("name") if isinstance(p.get("name"), str) and p["name"] else p["id"]
                info = {"id": p["id"], "name": p_name}
                for ref in (p.get("prs") if isinstance(p.get("prs"), list) else []):
                    if isinstance(ref, str) and "#" in ref:
                        proj_by_pr[ref.lower()] = info
    except Exception as e:
        print(f"changelog: failed to read projects.json: {e}", file=sys.stderr)

    today_tunis = now_utc.astimezone(queue.TUNIS).date()
    snap = rel.get("queue") if isinstance(rel.get("queue"), dict) else {}
    snap_prods = snap.get("products") if isinstance(snap.get("products"), dict) else {}

    journal_by_prod: dict[str, list[dict]] = {}
    for e in (rel.get("journal") if isinstance(rel.get("journal"), list) else []):
        if not isinstance(e, dict):
            continue
        prod, ev, at = e.get("product"), e.get("event"), e.get("at")
        if not isinstance(prod, str) or not prod or not isinstance(ev, str) or not isinstance(at, str) or not at:
            continue
        dt = release._try_parse_utc(at)
        if dt is None:
            continue
        e_repo = e.get("repo") if isinstance(e.get("repo"), str) else ""
        if e_repo:
            seen_repos.setdefault(prod, set()).add(e_repo.lower())
        raw_prs = e.get("prs")
        prs = [n for n in raw_prs if type(n) is int and n > 0] if isinstance(raw_prs, list) else []
        journal_by_prod.setdefault(prod, []).append({
            "event": ev,
            "at": at,
            "dt": dt,
            "prs": prs,
            "repo": e_repo,
            "sha": e["sha"] if isinstance(e.get("sha"), str) else "",
            "note": e["note"] if isinstance(e.get("note"), str) else "",
        })

    products_out = []
    releases_out = []
    coming_out = {}

    holds = rel.get("holds") if isinstance(rel.get("holds"), dict) else {}
    for idx, (prod, p_cfg) in enumerate((rel.get("products") or {}).items()):
        meta = _product_meta(prod, p_cfg)
        raw_color = meta["color"] if isinstance(meta["color"], str) else ""
        color = raw_color if release._HEX.match(raw_color) else _CL_PALETTE[idx % len(_CL_PALETTE)]
        prod_repo = p_cfg.get("repo") if isinstance(p_cfg.get("repo"), str) else ""
        has_comms = comms.comms_cfg(prod, rel) is not None
        products_out.append({
            "id": prod, "name": meta["name"], "color": color, "short": meta["short"],
            "repo": prod_repo, "flow": p_cfg.get("flow") or "", "hasComms": has_comms,
            "hold": bool(isinstance(holds.get(prod), dict)),
        })

        try:
            cfg = comms.comms_cfg(prod, rel)
            first_lang = (cfg.get("langs") or ["en"])[0] if cfg else "en"
            ps = snap_prods.get(prod) if isinstance(snap_prods.get(prod), dict) else {}
            raw_pipe = ps.get("pipe") if isinstance(ps.get("pipe"), dict) else {}
            pipe = queue.live_pipe(rel, prod, raw_pipe, today_tunis, ps.get("at") or snap.get("at"))
            has_other_repo = bool(seen_repos.get(prod, set()) - ({prod_repo.lower()} if prod_repo else set()))

            q_lookup = {}
            for src_list in (ps.get("prs") or [], pipe.get("dev") or [], pipe.get("rel") or []):
                for pr in src_list:
                    if isinstance(pr, dict) and type(pr.get("number")) is int and pr["number"] > 0:
                        q_repo = (pr.get("repo") if isinstance(pr.get("repo"), str) else "") or _pr_url_repo(pr.get("url")) or prod_repo
                        if q_repo:
                            q_lookup.setdefault((q_repo.lower(), pr["number"]), pr)

            def _build_item(n, raw_it=None, fallback_repo=""):
                raw_it = raw_it if isinstance(raw_it, dict) else {}
                stored_repo = raw_it.get("repo") or _pr_url_repo(raw_it.get("url"))
                known_repo = fallback_repo or stored_repo or ("" if has_other_repo else prod_repo)
                mismatch = bool(
                    (not stored_repo and not fallback_repo)
                    or (stored_repo and known_repo and stored_repo.lower() != known_repo.lower())
                    or (stored_repo and not fallback_repo and prod_repo and stored_repo.lower() != prod_repo.lower())
                )
                if mismatch:
                    return {
                        "n": n, "repo": "", "url": "", "title": "", "sentence": f"PR #{n}",
                        "copies": {}, "draft": True, "group": "improved", "big": False,
                        "mergedAt": None, "project": None, "unreadable": False, "repoMismatch": True,
                    }
                item_repo = stored_repo or known_repo
                is_unreadable = bool(raw_it.get("unreadable") or raw_it.get("reason") == "PR could not be read")
                q_pr = q_lookup.get((item_repo.lower(), n)) or {} if item_repo else {}
                raw_title = (raw_it.get("title") or "") or (q_pr.get("title") if isinstance(q_pr.get("title"), str) else "") or f"PR #{n}"
                raw_copy = raw_it.get("copy") if (isinstance(raw_it.get("copy"), dict) and not is_unreadable) else {}
                primary = (raw_copy.get(first_lang) or "").strip() if isinstance(raw_copy.get(first_lang), str) else ""
                pl = plain.get(f"{item_repo}#{n}".lower()) if item_repo else None
                pl = pl if isinstance(pl, dict) and isinstance(pl.get("text"), str) and pl["text"].strip() else {}
                # a written sentence wins over the product's user copy only once somebody checked it
                shown = (pl.get("text") or "").strip() if pl.get("checkedBy") or not primary else ""
                others = {k: v.strip() for k, v in raw_copy.items()
                          if (k != first_lang or shown) and isinstance(v, str) and v.strip()}
                sentence = shown or primary or (f"PR #{n} (could not be read)" if is_unreadable else (comms.clean_pr_title(raw_title) or f"PR #{n}"))
                grp = comms.display_group(prod, {**raw_it, "title": raw_title, "unreadable": is_unreadable}, rel)
                pr_url = f"https://github.com/{item_repo}/pull/{n}" if (release._REPO_RE.fullmatch(item_repo) and type(n) is int and n > 0) else ""
                merged_at = raw_it.get("mergedAt") or (q_pr.get("mergedAt") if isinstance(q_pr.get("mergedAt"), str) else None)
                return {
                    "n": n,
                    "repo": item_repo,
                    "url": pr_url,
                    "title": raw_title,
                    "sentence": sentence,
                    "copies": others,
                    "draft": not (pl.get("checkedBy") if shown else primary),
                    "group": grp,
                    "big": bool(raw_it.get("big")) if cfg else False,
                    "mergedAt": merged_at,
                    "project": proj_by_pr.get(f"{item_repo}#{n}".lower()) if item_repo else None,
                    "unreadable": is_unreadable,
                    "repoMismatch": False,
                }

            prod_journal = journal_by_prod.get(prod, [])
            last_rb: dict[tuple[str, int], datetime] = {}
            last_ship: dict[tuple[str, int], datetime] = {}
            for e in prod_journal:
                ev, dt = e["event"], e["dt"]
                if ev == "shipped":
                    cl = changelogs.get(f"{prod}@{e['at']}")
                    r_repo = ((cl["repo"] if cl else "") or e["repo"] or ("" if has_other_repo else prod_repo)).lower()
                    entries = [((it["repo"] or _pr_url_repo(it["url"]) or r_repo).lower(), it["n"]) for it in cl["items"]] if cl else [(r_repo, n) for n in e["prs"]]
                    for key in entries:
                        if key[0] and (key not in last_ship or dt > last_ship[key]):
                            last_ship[key] = dt
                elif ev == "rolled-back":
                    r_repo = (e["repo"] or ("" if has_other_repo else prod_repo)).lower()
                    for n in e["prs"]:
                        # an older entry has no repo: the release that shipped this number last is the one it undid
                        key = (r_repo, n) if r_repo else max((k for k in last_ship if k[1] == n), key=last_ship.get, default=("", n))
                        for k in {key, ("", n)}:
                            if k not in last_rb or dt > last_rb[k]:
                                last_rb[k] = dt

            prod_rels = []
            known_pr_items: dict[tuple[str, int], dict] = {}
            started_ev = None

            def _resolve_items(prs, repo):
                key_repo = repo.lower() if repo else ""
                return [
                    dict(known_pr_items[(key_repo, n)]) if (key_repo, n) in known_pr_items else _build_item(n, None, repo)
                    for n in prs
                ]

            for e in prod_journal:
                ev, at = e["event"], e["at"]
                if ev == "started":
                    started_ev = e
                elif ev in ("shipped", "rolled-back", "rollback-failed"):
                    started_at = started_ev["at"] if started_ev else None
                    started_ev = None
                    prs = e["prs"]
                    if ev == "shipped":
                        cl = changelogs.get(f"{prod}@{at}")
                        rel_repo = (cl["repo"] if cl else "") or e["repo"] or ("" if has_other_repo else prod_repo)
                        if comms_err and not cl:
                            prod_rels.append(_rel_entry(
                                prod, "unreadable", at,
                                started_at=started_at, sha=e["sha"], note=comms_err,
                            ))
                            continue
                        if cl:
                            items = [_build_item(it["n"], it, rel_repo) for it in cl["items"]]
                            for built in items:
                                if not built["repoMismatch"] and not built["unreadable"] and built["repo"]:
                                    known_pr_items[(built["repo"].lower(), built["n"])] = built
                            pending_sync = False
                        else:
                            items = _resolve_items(prs, rel_repo)
                            pending_sync = bool(prs and rel_repo)
                        for built in items:
                            key = ((built["repo"] or "").lower(), built["n"])  # unknown repo: any rollback of this number counts
                            rb_dt, ship_dt = last_rb.get(key), last_ship.get(key)
                            built["live"] = not (rb_dt is not None and rb_dt >= e["dt"] and not (ship_dt is not None and ship_dt > rb_dt))
                        prod_rels.append(_rel_entry(
                            prod, "shipped", at,
                            started_at=started_at, sha=e["sha"], note=e["note"],
                            items=items, pending_sync=pending_sync,
                        ))
                    else:
                        rel_repo = e["repo"] or ("" if has_other_repo else prod_repo)
                        items = _resolve_items(prs, rel_repo)
                        m_iss = _GH_ISSUE_URL_RE.search(e["note"])
                        prod_rels.append(_rel_entry(
                            prod, ev, at,
                            started_at=started_at, sha=e["sha"], note=e["note"],
                            issue_url=m_iss.group(0) if m_iss else "", items=items,
                        ))
                elif ev == "relanded":
                    reland_prs = set(e["prs"])
                    for prev in reversed(prod_rels):
                        if prev["status"] == "rolled-back":
                            if not reland_prs or ({it["n"] for it in prev["items"]} & reland_prs):
                                prev["relandedAt"] = at
                                prev["relandNote"] = e["note"]
                                break

            if started_ev:
                s_repo = started_ev["repo"] or ("" if has_other_repo else prod_repo)
                s_items = _resolve_items(started_ev["prs"], s_repo)
                is_fresh = (now_utc - started_ev["dt"]) <= timedelta(hours=6)
                s_status = "rolling-out" if is_fresh else "stale-rollout"
                s_note = started_ev["note"] or ("Deploying and watching error monitors" if is_fresh else "")
                prod_rels.append(_rel_entry(
                    prod, s_status, started_ev["at"],
                    started_at=started_ev["at"], sha=started_ev["sha"], note=s_note, items=s_items,
                ))

            releases_out.extend(prod_rels)
            dev_prs = [p for p in (pipe.get("dev") or []) if isinstance(p, dict) and type(p.get("number")) is int and p["number"] > 0]
            wait_why, is_hold, cn_err, hold_url = _wait_reason(rel, prod, meta["name"], p_cfg, ps, pipe, today_tunis, dev_prs)
            cn_items = [_build_item(p["number"], {"title": p.get("title") if isinstance(p.get("title"), str) else "", "mergedAt": p.get("mergedAt") if isinstance(p.get("mergedAt"), str) else None}, prod_repo)
                        for p in sorted(dev_prs, key=lambda x: x.get("mergedAt") if isinstance(x.get("mergedAt"), str) else "", reverse=True)]
            coming_out[prod] = {"items": cn_items, "waitReason": wait_why, "hold": is_hold, "holdIssueUrl": hold_url, "error": cn_err,
                                "readAt": ps.get("at") or snap.get("at")}  # merged PRs are read once or twice a day: the page says when
        except Exception as err:
            print(f"changelog: failed to build data for {prod}: {err}", file=sys.stderr)
            releases_out.append(_rel_entry(
                prod, "unreadable", now_iso,
                id=f"rel-{prod}-err", note=f"Could not read changelog for {meta['name']}.",
            ))
            coming_out[prod] = {
                "items": [], "waitReason": f"Could not read status for {meta['name']}.",
                "hold": False, "holdIssueUrl": "", "error": f"Could not read status for {meta['name']}.",
            }

    releases_out.sort(key=lambda r: r.get("at") or "", reverse=True)
    return {
        "generatedAt": now_iso,
        "products": products_out,
        "releases": releases_out,
        "comingNext": coming_out,
        "commsError": comms_err,
    }


def plain_todo(product: str | None = None) -> list[dict]:
    """Every change the changelog page shows with a known repo, newest release first, then "coming next",
    each once, with its plain sentence entry (or None) and the stored PR body (never fetched here)."""
    data = changelog_data()
    if data.get("error") or data.get("commsError"):
        raise store.FactoryError(data.get("error") or data["commsError"])
    if product and product not in {p["id"] for p in data["products"]}:
        raise store.FactoryError(f"unknown product {product!r}")
    c_data = comms.comms()
    bodies = {}
    for cl in c_data["changelogs"].values():
        for it in (cl.get("items") or []) if isinstance(cl, dict) else []:
            if isinstance(it, dict) and isinstance(it.get("body"), str):
                repo = it.get("repo") or _pr_url_repo(it.get("url")) or cl.get("repo")
                bodies[f"{repo}#{it.get('n')}".lower()] = it["body"]
    rows = [(r["product"], it) for r in data["releases"] for it in r["items"]]
    rows += [(prod, it) for prod, cn in data["comingNext"].items() for it in cn["items"]]
    out = {}
    for prod, it in rows:
        if (product and prod != product) or not it["repo"] or it["repoMismatch"] or it["unreadable"]:
            continue
        key = f"{it['repo']}#{it['n']}".lower()
        if it["title"] == f"PR #{it['n']}":
            continue  # its changelog is not stored yet: nothing to write a sentence from
        stored = c_data["plain"].get(key)
        stored = stored if isinstance(stored, dict) and isinstance(stored.get("text"), str) and stored["text"].strip() else None
        out.setdefault(key, {"key": key, "product": prod, "repo": it["repo"], "number": it["n"], "title": it["title"],
                             "group": it["group"], "body": bodies.get(key, "")[:600], "plain": stored})
    return list(out.values())


PM_ACTIONS = ("close", "reopen", "snooze", "nudge", "proto-built")
PM_ROW_ACTIONS = ("approve", "approve-all", "restore", "reject", "unreject")
PM_SIGNAL_ACTIONS = ("ignore", "ok", "unhide")
PM_LAUNCH_ACTIONS = ("verdict", "unverdict", "kit", "told")
PM_LIFE_ACTIONS = ("unstick",)
PM_AGENT_ACTIONS = ("send-agent", "restart-agent")
PM_AUTO_ACTIONS = ("auto", "undo", "answer", "redate")
PM_RM_ACTIONS = ("roadmap-row", "roadmap-all")
PM_FIT_ACTIONS = ("fit-dismiss", "fit-restore", "fit-ask")


def pm_data():
    """GET /api/pm: the product manager page, served from the morning run's precomputed snapshot merged with the
    cheap live reads (see pm.serve_payload), so the page opens without computing anything. Reading it never
    stores a snapshot: a GET has no role rule, so it writes nothing."""
    try:
        return 200, pm.serve_payload()
    except store.FactoryError as e:
        return 500, {"error": str(e)}


def save_doctor(_body):
    """POST /api/doctor: run every check again (they can be slow: GET /api/doctor only returns the last run)."""
    return 200, doctor.run()

_str = store.req_str
_num = store.req_num


def support_outputs_data(query):
    """GET /api/support-outputs[?state=&kind=]: the weekly support output items."""
    state = query.get("state", [None])[0]
    kind = query.get("kind", [None])[0]
    if state is not None and state not in support_outputs.STATES:
        return 400, {"error": f"unknown state {state!r} (one of {', '.join(support_outputs.STATES)})"}
    if kind is not None and kind not in support_outputs.KINDS:
        return 400, {"error": f"unknown kind {kind!r} (one of {', '.join(support_outputs.KINDS)})"}
    try:
        return 200, {"items": support_outputs.list_items(state=state, kind=kind)}
    except store.FactoryError as e:
        return 500, {"error": str(e)}


SUPPORT_OUTPUT_ACTIONS = {
    "approve": lambda p: support_outputs.approve_item(_str(p, "id")),
    "edit": lambda p: support_outputs.edit_item(_str(p, "id"), _str(p, "text")),
    "discard": lambda p: support_outputs.discard_item(_str(p, "id")),
}


def save_support_outputs(patch):
    """POST /api/support-outputs: {action: approve|edit|discard, id, text?}. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    act = SUPPORT_OUTPUT_ACTIONS.get(patch.get("action")) if isinstance(patch.get("action"), str) else None
    if act is None:
        return 400, {"error": f"action must be one of {', '.join(SUPPORT_OUTPUT_ACTIONS)}"}
    try:
        return 200, {"ok": True, **act(patch)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def pm_talk_data():
    """GET /api/pm/talk: the PM agent box (set, live, the last messages)."""
    try:
        return 200, pm.talk_view()
    except store.FactoryError as e:
        return 500, {"error": str(e)}


def save_pm_talk(patch):
    """POST /api/pm/talk {text}: queue the owner's message to the PM agent. Returns (status, the queued relay entry)."""
    if not isinstance(patch, dict) or not isinstance(patch.get("text"), str):
        return 400, {"error": "expected {text}"}
    try:
        entry = pm.talk(patch["text"])
    except pm.NoAgent as e:
        return 409, {"error": str(e)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    relay.trigger_delivery_async()
    return 200, entry


def ask_data(path, q):
    """GET /api/ask/route?kind&id (who would answer), /api/ask?kind&id (that context's questions), /api/ask?id (one)."""
    kind, ref = q.get("kind", [""])[0], q.get("id", [""])[0]
    try:
        if path == "/api/ask/route":
            return 200, ask.route(kind, ref)
        return 200, ask.get(ref) if ref and not kind else ask.conversation(kind, ref)
    except ask.Unknown as e:
        return 404, {"error": str(e)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_ask(patch):
    """POST /api/ask {text[, kind, id, to, mode]}: queue the owner's question, or "Do it" (mode "do"). Returns
    (status, the stored record); a held request also carries `lever`, its new Today row."""
    if not isinstance(patch, dict) or not all(isinstance(patch.get(k) or "", str) for k in ("text", "kind", "id", "to", "mode")):
        return 400, {"error": "expected {text[, kind, id, to, mode]}"}
    try:
        rec = ask.send(patch.get("text"), patch.get("kind") or "", patch.get("id") or "", patch.get("to"),
                       patch.get("mode") or "ask")
    except pm.NoAgent as e:
        return 409, {"error": str(e)}
    except ask.Unknown as e:
        return 404, {"error": str(e)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    if rec["msg"]:
        relay.trigger_delivery_async()
    elif item := next((x for x in store.inbox()["items"] if x["id"] == rec.get("item")), None):
        rec = {**rec, "lever": build.lever(item)}
    return 200, rec


def save_pm_row(patch):
    """approve {product, row, shown, rank} | approve-all {product, shown, proposed} | restore {product, ids, expect}
    (Undo of an approve) | reject / unreject {product, row}. shown, proposed, ids and expect are lists of row ids:
    the orders the page showed, so a lane that changed since is a 400, not a wrong move."""
    action, prod, row = patch["action"], patch.get("product"), patch.get("row")
    if not isinstance(prod, str) or prod not in store.products():
        return 400, {"error": "product must be a configured product"}
    if action in ("approve", "reject", "unreject") and (not isinstance(row, str) or not row.strip()):
        return 400, {"error": "row is required"}
    need = {"approve": ("shown",), "approve-all": ("shown", "proposed"), "restore": ("ids", "expect")}.get(action, ())
    for k in need:
        if not isinstance(patch.get(k), list) or not all(isinstance(i, str) for i in patch[k]):
            return 400, {"error": f"{k} must be a list of row ids"}
    if action == "approve" and (type(patch.get("rank")) is not int or patch["rank"] < 1):
        return 400, {"error": "rank must be the row's shown proposed place"}
    try:
        if action == "approve":
            return 200, {"ok": True, **pm.approve(prod, row, shown=patch["shown"], rank=patch["rank"])}
        if action == "approve-all":
            return 200, {"ok": True, **pm.approve(prod, shown=patch["shown"], proposed=patch["proposed"])}
        if action == "restore":
            return 200, {"ok": True, **pm.restore(prod, patch["ids"], patch["expect"])}
        return 200, {"ok": True, **pm.reject(prod, row, undo=action == "unreject")}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_pm_roadmap(patch):
    """Roadmaps tab: {action: roadmap-row, row, op: approve|drop, at[, undo: true]} or {action: roadmap-all, product, at}.
    at is the proposal's at the page shows: another proposal since is a 409. An unknown product or row is a 400;
    a roadmap.py failure (Now full, Notion down) a 500 naming the row."""
    undo, at = patch.get("undo", False), patch.get("at")
    if not isinstance(undo, bool):
        return 400, {"error": "undo must be true or false"}
    if not isinstance(at, str) or not at:
        return 400, {"error": "at (the proposal's at) is required"}
    try:
        if patch["action"] == "roadmap-all":
            prod = patch.get("product")
            if not isinstance(prod, str) or prod not in store.products():
                return 400, {"error": "product must be a configured product"}
            return 200, {"ok": True, **pm.approve_roadmap(prod, at)}
        rid, op = patch.get("row"), patch.get("op")
        if not isinstance(rid, str) or not rid:
            return 400, {"error": "row is required"}
        if op not in ("approve", "drop"):
            return 400, {"error": "op must be approve or drop"}
        return 200, {"ok": True, **pm.roadmap_row(rid, op, at, undo)}
    except pm.StaleProposal as e:
        return 409, {"error": str(e)}
    except pm.RoadmapWriteError as e:
        return 500, {"error": str(e), "row": e.row}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def save_pm(patch):
    """POST /api/pm: {action, project[, days]}, a Now priority action (save_pm_row), a signal action
    {action: ignore|ok|unhide, signal} or a launch verdict {action: verdict, launch, verdict: keep|iterate|rollback}
    | {action: unverdict, launch} | Draft the missing {action: kit, launch[, undo: true]}, Mark as told {action: told, launch[, undo: true]}, a Lifecycle unstick {action: unstick, feature[, undo: true]}, {action: send-agent, kind, target[, dry: true]} (messages the dispatcher), the PM's policy {action: auto[, on: [rule], off: [rule], cap: n]},
    Re-date all late projects from their pace {action: redate}
    and Undo of something it did alone {action: undo, kind, target}
    or a Roadmaps action (save_pm_roadmap). Returns (status, body); a bad request is a 400, nothing written."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action, pid, days = patch.get("action"), patch.get("project"), patch.get("days", pm.SNOOZE)
    if action in PM_ROW_ACTIONS:
        return save_pm_row(patch)
    if action in PM_SIGNAL_ACTIONS:
        sid = patch.get("signal")
        if not isinstance(sid, str) or not sid:
            return 400, {"error": "signal is required"}
        try:
            return 200, {"ok": True, **pm.hide_signal(sid, None if action == "unhide" else action)}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action in PM_LAUNCH_ACTIONS:
        lid, by = patch.get("launch"), patch.get("verdict") if action == "verdict" else None
        if not isinstance(lid, str) or not lid:
            return 400, {"error": "launch is required"}
        if action == "verdict" and by not in pm.VERDICTS:
            return 400, {"error": f"verdict must be one of {', '.join(pm.VERDICTS)}"}
        if action in ("kit", "told") and not isinstance(patch.get("undo", False), bool):
            return 400, {"error": "undo must be true or false"}
        try:
            if action == "kit":
                return 200, {"ok": True, **pm.kit(lid, patch.get("undo", False))}
            if action == "told":
                return 200, {"ok": True, **pm.told(lid, patch.get("undo", False))}
            return 200, {"ok": True, **pm.verdict(lid, by, by="owner")}
        except pm.KitError as e:
            return 500, {"error": str(e)}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action in PM_LIFE_ACTIONS:
        fid, undo = patch.get("feature"), patch.get("undo", False)
        if not isinstance(fid, str) or not fid:
            return 400, {"error": "feature is required"}
        if not isinstance(undo, bool):
            return 400, {"error": "undo must be true or false"}
        try:
            r = pm.unstick(fid, undo, by="owner")
        except pm.DispatcherOffline as e:
            return 409, {"error": str(e), "fix": assign.FIX}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        if r.get("thread"):
            relay.trigger_delivery_async()
        return 200, {"ok": True, **r}
    if action == "restart-agent":
        try:
            r = pm.restart_agent()
        except pm.DispatcherOffline as e:
            return 409, {"error": str(e), "fix": assign.FIX}
        except pm.RestartRefused as e:
            return 409, {"error": str(e)}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        relay.trigger_delivery_async()
        return 200, {"ok": True, "id": r["id"]}
    if action in PM_AGENT_ACTIONS:
        kind, target, dry, text = patch.get("kind"), patch.get("target"), patch.get("dry", False), patch.get("text")
        if not isinstance(kind, str) or not kind or not isinstance(target, str) or not target:
            return 400, {"error": "kind and target are required"}
        if not isinstance(dry, bool):
            return 400, {"error": "dry must be true or false"}
        if not dry and not isinstance(text, str):  # the page always sends what it previewed; only the CLI sends unseen
            return 400, {"error": "text must be the previewed message"}
        try:
            r = pm.send_agent(kind, target, dry, text=text, by="owner")
        except pm.DispatcherOffline as e:
            return 409, {"error": str(e), "fix": assign.FIX}
        except pm.MessageChanged as e:
            return 409, {"error": str(e)}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        if not dry:
            relay.trigger_delivery_async()
        return 200, {"ok": True, **r}
    if action == "auto":
        on, off, cap, busy = patch.get("on", []), patch.get("off", []), patch.get("cap"), patch.get("busy")
        if any(not isinstance(x, list) or not all(isinstance(i, str) for i in x) for x in (on, off)):
            return 400, {"error": "on and off must be lists of rule names"}
        if cap is not None and type(cap) is not int:
            return 400, {"error": "cap must be a whole number"}
        if busy is not None and type(busy) is not int:
            return 400, {"error": "busy must be a whole number"}
        try:
            return 200, {"ok": True, **pm.set_auto(on, off, cap, busy, by="owner")}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action == "undo":
        kind, target = patch.get("kind"), patch.get("target")
        if not isinstance(kind, str) or not kind or not isinstance(target, str) or not target:
            return 400, {"error": "kind and target are required"}
        try:
            r = pm.undo(kind, target)
        except pm.DispatcherOffline as e:
            return 409, {"error": str(e), "fix": assign.FIX}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
        if kind not in pm.CHEAP_KINDS:  # those undid nothing a dispatcher delivers
            relay.trigger_delivery_async()
        return 200, {"ok": True, **r}
    if action == "redate":
        try:
            return 200, {"ok": True, **pm.redate()}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action == "answer":
        undo = patch.get("undo", False)
        if not isinstance(undo, bool):
            return 400, {"error": "undo must be true or false"}
        try:
            return 200, {"ok": True, **pm.answer(patch.get("key"), patch.get("choice"), undo)}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action in PM_RM_ACTIONS:
        return save_pm_roadmap(patch)
    if action in PM_FIT_ACTIONS:
        try:
            if action == "fit-restore":
                res = fit.restore()
            else:
                pair_id = patch.get("pair")
                if not isinstance(pair_id, str) or not pair_id.strip():
                    return 400, {"error": "pair is required"}
                res = fit.dismiss(pair_id) if action == "fit-dismiss" else fit.ask(pair_id)
            return 200, {"ok": True, **res, "fit": fit.data()}
        except store.FactoryError as e:
            return 400, {"error": str(e)}
    if action not in PM_ACTIONS:
        return 400, {"error": "action must be one of " + ", ".join(PM_ACTIONS + PM_ROW_ACTIONS + PM_SIGNAL_ACTIONS + PM_LAUNCH_ACTIONS
                                                                   + PM_LIFE_ACTIONS + PM_AGENT_ACTIONS + PM_AUTO_ACTIONS + PM_RM_ACTIONS + PM_FIT_ACTIONS)}
    if not isinstance(pid, str) or not pid.strip():
        return 400, {"error": "project is required"}
    try:
        if action == "close":
            pm.close(pid, "closed from the page", by="owner")
        elif action == "reopen":
            pm.reopen(pid)
        elif action == "snooze":
            pm.snooze(pid, days)
        elif action == "nudge":
            return 200, {"ok": True, **pm.nudge(pid, by="owner")}
        else:
            pm.mark_built(pid, patch.get("proto"), by="owner")
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True}


def save_queue(patch, machine=True):
    """POST /api/queue: {repo_pr, action}. Returns (status, body). The agent action relays work to the machine's
    agents, so an instance other than #1 (machine=False) may not ask for it; the other actions stay in its own files."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    repo_pr = patch.get("repo_pr")
    action = patch.get("action")
    if not isinstance(repo_pr, str) or not repo_pr.strip():
        return 400, {"error": "repo_pr is required"}
    if not isinstance(action, str) or not action.strip():
        return 400, {"error": "action is required"}

    action_clean = action.strip()
    repo_pr_clean = repo_pr.strip()

    if action_clean == "agent":
        if not machine:
            return 403, INSTANCE_REFUSAL
        rel = release.release()
        try:
            repo, num = queue._parse_repo_pr(repo_pr_clean)
        except store.FactoryError as e:
            return 400, {"error": str(e)}

        prod_name = None
        prod_cfg = None
        for pname, p in rel.get("products", {}).items():
            if p.get("repo", "").lower() == repo.lower():
                prod_name = pname
                prod_cfg = p
                break
        if not prod_cfg:
            return 400, {"error": f"repo {repo!r} does not belong to any configured product"}

        canonical_key = f"{prod_cfg.get('repo')}#{num}"
        snap = rel.get("queue", {}).get("products", {}).get(prod_name, {})
        prs = snap.get("prs", [])
        pr_obj = next((p for p in prs if p.get("number") == num), None)
        planned_job = (pr_obj.get("classification") or {}).get("does") if pr_obj else None
        if planned_job not in ("rebase agent", "fix agent", "review loop agent"):
            return 400, {"error": "no agent job for this PR"}

        try:
            res = queue.record_queue_action(repo_pr_clean, action_clean)
        except store.FactoryError as e:
            return 400, {"error": str(e)}

        now_utc = release._now_utc(None)
        today_tunis = now_utc.astimezone(release.TUNIS).date()
        iso_now = release._format_time(now_utc)

        cur_rel = release.release()
        sent_keys_today = set()
        sent_count = 0
        for entry in cur_rel.get("queue_log", []):
            if entry.get("product") == prod_name and entry.get("what") in ("agent-sent", "queue-agent-sent"):
                entry_at = entry.get("at")
                if entry_at and release._parse_utc(entry_at).astimezone(release.TUNIS).date() == today_tunis:
                    sent_count += 1
                    if entry.get("repo_pr"):
                        sent_keys_today.add(entry.get("repo_pr"))

        actions_data = cur_rel.get("queue_actions") or {}
        already_relayed_today = False
        for k, flags in actions_data.items():
            if isinstance(flags, dict) and "agent_relayed" in flags:
                m = queue.REPO_PR_RE.match(k)
                if m and m.group(1).lower() == prod_cfg.get("repo", "").lower():
                    relayed_at = flags.get("agent_relayed")
                    if relayed_at and release._try_parse_utc(relayed_at) and release._try_parse_utc(relayed_at).astimezone(release.TUNIS).date() == today_tunis:
                        if k == canonical_key:
                            already_relayed_today = True
                        if k not in sent_keys_today:
                            sent_count += 1
                            sent_keys_today.add(k)

        if sent_count >= 3 or already_relayed_today:
            return 200, {"queued": True}

        # claim the relay under the lock first, so a double click cannot relay twice
        with store.lock():
            cur = release.release()
            pr_flags = cur.setdefault("queue_actions", {}).setdefault(canonical_key, {})
            prev = release._try_parse_utc(pr_flags.get("agent_relayed") or "")
            if prev and prev.astimezone(release.TUNIS).date() == today_tunis:
                return 200, {"queued": True}
            pr_flags["agent_relayed"] = iso_now
            release.save_release(cur)

        if prod_cfg.get("mode") == "live" and prod_cfg.get("flow") != "factory":
            thread = prod_cfg.get("thread")
            if thread:
                job = "fix"
                title = ""
                if pr_obj:
                    title = pr_obj.get("title", "")
                    does = planned_job
                    if "rebase" in does:
                        job = "rebase"
                    elif "fix" in does:
                        job = "fix"
                    elif "review" in does:
                        job = "review"
                    elif does:
                        job = does
                d_str = today_tunis.strftime("%Y-%m-%d")
                title_part = f": {title}" if title else ""
                msg = (
                    f"Release manager (factory release queue, {d_str}):\n"
                    f"Product: {prod_name}\n"
                    f"Agent jobs:\n"
                    f"  - {canonical_key} ({job}){title_part}\n"
                    f"    once done: factory release queue-done {canonical_key} agent-sent"
                )
                try:
                    relay.enqueue_message(thread, msg, kind="release")
                    relay.trigger_delivery_async()
                except Exception as e:
                    # release the claim so today's list still offers this job; the action stays recorded
                    with store.lock():
                        cur = release.release()
                        flags = (cur.get("queue_actions") or {}).get(canonical_key)
                        if isinstance(flags, dict) and flags.get("agent_relayed") == iso_now:
                            flags.pop("agent_relayed", None)
                            release.save_release(cur)
                    return 200, {**res, "relay_error": str(e)}

        return 200, res

    try:
        res = queue.record_queue_action(repo_pr_clean, action_clean)
    except store.FactoryError as e:
        return 400, {"error": str(e)}

    return 200, res


EVENTS_LIMIT_MAX = 5000  # one answer stays small; a reader pages on with ?since=


def events_data(q):
    """GET /api/events?since=SEQ: the same answer shape as `factory events` (default limit 1000, at most
    EVENTS_LIMIT_MAX). Returns (status, body)."""
    try:
        since = int(q["since"][0]) if "since" in q else None
        limit = int(q.get("limit", ["1000"])[0])
    except ValueError:
        return 400, {"error": "since and limit must be integers"}
    if limit < 1 or (since is not None and since < 0):
        return 400, {"error": "limit must be at least 1 and since 0 or more"}
    return 200, store.events(since, q.get("type", [None])[0], q.get("project", [None])[0], min(limit, EVENTS_LIMIT_MAX))


PROTO_PATH = re.compile(r"/protos/([a-z0-9-]+)/v(\d+)\.html")

# What a person on an instance other than #1 may reach. Every other route reads or drives the whole machine (T3
# threads and agents, quota and token accounts, the machine's model and GitHub logins, host files, its own
# services), so it answers at instance #1 only, for people, the machine key and the service token alike. A route that is not named here is closed, so a
# new one stays closed until someone decides it is instance-local; test_serve pins both lists.
# Each entry says which credential it uses; "none" means none. The machine's GitHub login (gh) and model
# account are not for instances other than #1: who may use them there is an open owner question, so every
# route that uses them is closed. An instance's own secrets/ files are its own.
INSTANCE_LOCAL_GET = frozenset({
    "/",  # none: the page built for this instance
    "/factory.html",  # none
    "/api/answers",  # none
    "/api/board",  # none: reads the board cache file
    "/api/board/timeline",  # none
    "/api/changelog",  # none
    "/api/effort",  # none
    "/api/events",  # none
    "/api/github-access",  # the instance's own GitHub token in its secrets/
    "/api/growth",  # none
    "/api/gtm",  # none
    "/api/packs",  # none
    "/api/inbox/item",  # none
    "/api/inbox/open",  # none
    "/api/instances",  # none: the caller's own instances, by id and name
    "/api/levels",  # none
    "/api/phones",  # none: this instance's phones.json
    "/api/proto-notes",  # none
    "/api/queue",  # none
    "/api/roadmap",  # none
    "/api/shares",  # the instance's own .share-key: a link opens one prototype file of this instance only
    "/api/supervisor",  # the instance's own push token in its secrets/
    "/api/support-outputs",  # none
    "/api/team",  # none
})
INSTANCE_LOCAL_POST = frozenset({
    "/api/answers",  # none; the answer is recorded and never relayed to a thread (see relay.enqueue)
    "/api/effort",  # none
    "/api/github-access",  # the instance's own GitHub token in its secrets/
    "/api/growth",  # none
    "/api/gtm",  # the instance's own secrets/ and gtm.json
    "/api/packs",  # the instance's own config.json pack switches
    "/api/inbox/answer",  # none
    "/api/inbox/handback",  # none
    "/api/inbox/nudge",  # none; a person's nudge is a history line, and a worker's is refused. Never relayed to a thread
    "/api/inbox/send",  # none; a send to a person only: a worker send is refused here, and nothing is relayed to a thread
    "/api/inbox/snooze",  # none
    "/api/inbox/takeback",  # none
    "/api/inbox/timeout",  # none
    "/api/levels",  # none
    "/api/phones/confirm",  # none: this instance's phones.json
    "/api/phones/deny",  # none
    "/api/phones/pair",  # none
    "/api/phones/remove",  # none
    "/api/projects",  # none: reads the local design-kit git repo named in the instance's config
    "/api/proto-notes",  # none
    "/api/protos",  # none
    "/api/queue",  # none; its agent action relays to the machine's agents and is refused separately
    "/api/roadmap",  # the instance's own roadmap token in its secrets/
    "/api/shares",  # the instance's own .share-key and shares.json
    "/api/starter",  # none; it only touches the instance's own files
    "/api/supervisor",  # the instance's own push token in its secrets/
    "/api/support-outputs",  # none
    "/api/team",  # the instance's own mail-key secret, for an invite mail (notify.invite)
    "/api/team/notify",  # none
    "/api/uploads",  # none
})
INSTANCE_REFUSAL = {"error": "not a member of this instance", "refused": "instance"}
ROUTE_REFUSAL = {"error": "not available on this instance", "refused": "instance"}  # a member asking for a machine route


def instance_allowed(method, path):
    """True for a route a person on an instance other than #1 may use."""
    if method == "POST":
        return path in INSTANCE_LOCAL_POST
    return path in INSTANCE_LOCAL_GET or bool(PROTO_PATH.fullmatch(path) or UPLOAD_PATH.fullmatch(path) or ITEM_LINK_PATH.fullmatch(path))


def member_of(reg, email):
    """(instance id, role) for each instance, in registry order, that the login email belongs to."""
    for iid in reg:
        with store.bind(store.instance_dir(iid, reg), iid):
            w = team.person(email)
        if w.id or w.owner:
            yield iid, "owner" if w.owner else "member"


def instances_data(who, current):
    """The instances the caller is in, for the page's instance picker. The machine key is in all of them."""
    reg = store.instances()
    if reg is None:
        return {"instances": [], "current": None}
    mine = {iid: "owner" for iid in reg} if who is team.OWNER else dict(member_of(reg, who.email))
    return {"instances": [{"id": iid, "name": reg[iid].get("name") or iid, "role": role} for iid, role in mine.items()],
            "current": current}


def phones_pair(h):
    """POST /api/phones/pair: a pairing request, with the link the QR holds and the QR itself. The link names the
    request only; the code is shown beside it, for a phone that types it instead."""
    got = phone.new_request({"email": h.who.email} if h.who.email else {"key": True})
    base = config.get("notify.url")
    if not (isinstance(base, str) and re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?", base)):
        host = h.headers.get("Host", "")
        tunnel = h.headers.get("Cf-Ray") or h.headers.get("Cf-Connecting-Ip")
        if not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?", host) or re.fullmatch(r"(localhost|127\.[0-9.]+|0\.0\.0\.0)(:[0-9]+)?", host):
            # a phone cannot open this machine's loopback address: no QR, the typed code still works
            return 200, {"id": got["id"], "code": got["code"], "expires": got["expires"], "url": None, "qr": None,
                         "noQr": "No QR: this page is open on this machine's own address, which a phone cannot reach. "
                                 "Type the code in the app, or set the dashboard's https address once with "
                                 "factory config set notify.url https://<your dashboard>."}
        base = ("https://" if tunnel else "http://") + host
    url = base.rstrip("/") + h.prefix + "pair?r=" + got["r"]
    return 200, {"id": got["id"], "code": got["code"], "expires": got["expires"], "url": url, "qr": qr.svg(url)}


def create_instance(h, b):
    """POST /api/instances {name, ownerEmail, ownerName, productName, sample?, id?, product?}: an owner of instance #1 (or this
    machine) creates an instance. The route is not in INSTANCE_LOCAL_POST, so every other instance refuses it.
    id and product default to the slugs of name and productName; sample (default true) adds the starter content. Answers the picker's list with the new one in it
    for the machine; a person who did not name themselves its owner does not see it there."""
    if not isinstance(b, dict):
        return 400, {"error": "send a JSON object"}
    fields = {k: b.get(k) for k in ("name", "ownerEmail", "ownerName", "productName", "id", "product")}
    if any(v is not None and not isinstance(v, str) for v in fields.values()):
        return 400, {"error": "every field is text"}
    sample = b.get("sample", True)
    if not isinstance(sample, bool):
        return 400, {"error": "sample is true or false"}
    if not (fields["productName"] or "").strip():
        return 400, {"error": "give the first product's name"}
    iid = (fields["id"] or "").strip() or store.slug(fields["name"] or "")[:40].strip("-")
    product = (fields["product"] or "").strip() or store.slug(fields["productName"] or "")[:40].strip("-")
    try:
        row = instances.create(iid, fields["name"], fields["ownerEmail"], fields["ownerName"], product,
                               fields["productName"], by=f"instances page ({h.who.id or 'owner'})", sample=sample)
    except instances.IdTaken as e:
        if (fields["id"] or "").strip():
            return 400, {"error": str(e)}
        hint = "use some letters a-z in the name" if iid == "x" else "change the name"  # the page has no id field
        return 400, {"error": f"The name gives the id {iid!r}, which is taken: {hint}."}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, {"created": row, **instances_data(h.who, h.instance)}


def save_starter(patch):
    """POST /api/starter {"action": "remove" | "keep"}: remove the sample items, projects and agent, or keep them.
    Owner only (team.RULES) and instance-local: it only touches the instance's own files."""
    if not isinstance(patch, dict) or patch.get("action") not in ("remove", "keep"):
        return 400, {"error": 'send {"action": "remove"} or {"action": "keep"}'}
    try:
        if patch["action"] == "remove":
            removed = instances.remove_sample(by="starter banner")
        else:
            instances.keep_sample(by="starter banner")
            removed = {}
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, {"starter": False, "removed": removed}  # the built page still lists them until the next build


def save_team(h, patch):
    """POST /api/team: team.save, then what follows a saved change. A removed person's items go back to the owner.
    An invite is mailed when the mailer is set up; either way the answer carries the instance's link for the screen."""
    status, body = team.save(h.who, patch)
    if status != 200:
        return status, body
    leaving = patch["person"] if patch["action"] == "remove" or (patch["action"] == "role" and patch.get("role") == "viewer") else None
    if leaving:  # removed, or now a viewer who cannot answer what was sent to them: it goes back to the owner
        try:
            delegate.take_back_all(leaving, why="person removed" if patch["action"] == "remove" else "made a viewer")
        except (store.FactoryError, OSError) as e:  # the team change is saved: a failed inbox write must not read as a failed change
            sys.stderr.write(f"factory serve: take_back_all({leaving}) failed: {e}\n")
            body = {**body, "warning": "The change is saved, but the items sent to this person could not be taken back: take them back from Delegated."}
    elif patch["action"] == "invite":
        try:
            mailed, error = notify.invite(team._email(patch["email"]), patch.get("role", "member"), h.prefix), ""
        except (store.FactoryError, OSError) as e:  # the invite is saved: a failed mail only means the owner shares the link
            mailed, error = False, str(e)
        body = {**body, "invite": {"mailed": mailed, **({"error": error} if error else {})}}
    return status, body


PHONE_PATH = re.compile(r"(?:/i/([a-z0-9][a-z0-9-]{0,39}))?(/pair|/m|/m/.*)")  # the phone app (Handler._phone)
INSTANCE_PREFIX = re.compile(r"/i/([a-z0-9][a-z0-9-]{0,39})(/.*)?")  # /i/<id>/...: the instance a request is for
THREAD_MSGS_PATH = re.compile(r"^/api/threads/([^/]+)/messages$")
UPLOAD_PATH = re.compile(r"^/api/uploads/([0-9a-f]{24})$")
ITEM_LINK_PATH = re.compile(r"/i/([ad][0-9]{1,9})", re.I)  # /i/a3702: a link to an inbox item (store.insert_ask_item ids)
MACHINE_AGENTS_PATH = re.compile(r"^/api/machines/([a-z0-9-]{1,32})/agents$")
MAX_MACHINE_BODY = 1024 * 1024
# string-or-null fields a remote machine may send (no per-row tokens: the Office never reads them)
ALLOWED_AGENT_KEYS = (
    "hc", "who", "provider", "model", "via", "product", "project",
    "state", "t3Status", "since", "task", "thread", "parent", "reason", "raw", "resetAt",
)
KNOWN_STATES = {"waiting", "running", "stalled", "unknown", "quota", "failed", "done"}


def save_machine_agents(machine_id, patch, headers):
    """Validate and store pushed agents from a remote machine."""
    loc_id = office.machine_info()["id"]
    if machine_id == "vps" or machine_id == loc_id:
        return 400, {"error": f"cannot push for local machine {machine_id!r}"}

    token_header = headers.get("X-Factory-Machine-Token")
    stored_hash = office.machines_doc().get(machine_id, {}).get("tokenHash")
    given_hash = hashlib.sha256(token_header.strip().encode("utf-8")).hexdigest() if token_header else ""
    # constant-time compare even when there is nothing to match (unknown machine or no token)
    ok_hash = stored_hash if isinstance(stored_hash, str) and stored_hash and token_header else "0" * 64
    if not hmac.compare_digest(given_hash, ok_hash):
        return 403, {"error": "unknown machine or bad token"}

    if not isinstance(patch, dict) or not isinstance(patch.get("agents"), list):
        return 400, {"error": "expected dict with 'agents' list"}

    raw_agents = patch["agents"]
    if len(raw_agents) > 300:
        return 400, {"error": "at most 300 agent rows allowed"}
    if not all(isinstance(r, dict) for r in raw_agents):
        return 400, {"error": "agent rows must be objects"}

    clean_rows = []
    for r in raw_agents:
        if not isinstance(r.get("hc"), str) or not r["hc"].strip():
            continue  # a row without a handle cannot be shown or linked
        # only strings (cut to 500) or null: anything else would break the Office for every building
        row = {k: (r[k][:500] if isinstance(r.get(k), str) else None) for k in ALLOWED_AGENT_KEYS}
        if row["state"] not in KNOWN_STATES:
            row["state"] = "unknown"
        # handles and thread ids are only unique per machine: prefix them with the machine id
        for k in ("hc", "parent", "thread"):
            if row[k]:
                row[k] = f"{machine_id}:{row[k]}"
        row["canReceive"] = False
        row["machine"] = machine_id
        clean_rows.append(row)

    with store.lock():
        machines = office.machines_doc()
        if machine_id not in machines:
            return 403, {"error": "unknown machine or bad token"}
        machines[machine_id]["lastPushAt"] = store.now_iso()
        machines[machine_id]["agents"] = clean_rows
        store.write("machines.json", machines)

    return 200, {"ok": True, "accepted": len(clean_rows)}



CONTROL_ACTIONS = (
    "stop", "relaunch", "message", "pause-autopilot", "resume-autopilot",
    "pause-all", "resume-all", "queue-skip", "queue-move", "fill-now",
)


def packs_data():
    """GET /api/packs: every pack and the products it is on and off for. Core, so a pack that is off for every
    product (its own routes answer 404) can still be switched on from Settings > Packs."""
    return 200, {"packs": packs.doctor()}


def save_packs(patch):
    """POST /api/packs {pack, product, on}: switch one pack for one product (owner only, see team.RULES)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    try:
        on = store.req_flag(patch, "on", None)
        res = (packs.on if on else packs.off)(store.req_str(patch, "pack"), store.req_str(patch, "product"))
    except store.FactoryError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, **res, "packs": packs.doctor()}


def control_data():
    """GET /api/control: live Agents > Live > Control snapshot."""
    try:
        return 200, pm.control_view()
    except store.FactoryError as e:
        return 500, {"error": str(e)}


def save_control(patch):
    """POST /api/control: owner actions on Agents > Live > Control. Returns (status, body)."""
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    if not isinstance(action, str) or action not in CONTROL_ACTIONS:
        return 400, {"error": f"action must be one of {', '.join(CONTROL_ACTIONS)}"}
    try:
        if action == "stop":
            thread = patch.get("thread")
            if not isinstance(thread, str) or not thread.strip():
                return 400, {"error": "thread is required"}
            r = pm.control_stop(thread, by="owner")
            relay.trigger_delivery_async()
            return 200, {"ok": True, **r}
        if action == "relaunch":
            thread, account = patch.get("thread"), patch.get("account")
            family, private = patch.get("family"), patch.get("private", False)
            if not isinstance(thread, str) or not thread.strip():
                return 400, {"error": "thread is required"}
            if not isinstance(account, str) or not account.strip():
                return 400, {"error": "account is required"}
            if family is not None and not isinstance(family, str):
                return 400, {"error": "family must be a string"}
            if type(private) is not bool:
                return 400, {"error": "private must be true or false"}
            r = pm.control_relaunch(thread, account, family=family, private=private, by="owner")
            relay.trigger_delivery_async()
            return 200, {"ok": True, **r}
        if action == "message":
            thread, text = patch.get("thread"), patch.get("text")
            if not isinstance(thread, str) or not thread.strip():
                return 400, {"error": "thread is required"}
            if not isinstance(text, str) or not text.strip():
                return 400, {"error": "text must be 1..2000 characters"}
            entry = pm.control_message(thread, text, by="owner")
            relay.trigger_delivery_async()
            return 200, {"ok": True, "entry": entry, **({"warning": entry["warning"]} if entry.get("warning") else {})}
        if action in ("pause-autopilot", "resume-autopilot"):
            project = patch.get("project")
            if not isinstance(project, str) or not project.strip():
                return 400, {"error": "project is required"}
            r = pm.control_project_autopilot(project, paused=(action == "pause-autopilot"), by="owner")
            return 200, {"ok": True, **r}
        if action in ("pause-all", "resume-all"):
            r = pm.control_pause_all(paused=(action == "pause-all"), by="owner")
            return 200, {"ok": True, **r}
        if action == "queue-skip":
            target, skipped = patch.get("target"), patch.get("skipped", True)
            if not isinstance(target, str) or not target.strip():
                return 400, {"error": "target is required"}
            if type(skipped) is not bool:
                return 400, {"error": "skipped must be true or false"}
            r = pm.control_queue_skip(target, skipped=skipped, by="owner")
            return 200, {"ok": True, **r}
        if action == "queue-move":
            target, to = patch.get("target"), patch.get("to")
            if not isinstance(target, str) or not target.strip():
                return 400, {"error": "target is required"}
            if type(to) is not int:
                return 400, {"error": "to must be a whole number"}
            r = pm.control_queue_move(target, to, by="owner")
            return 200, {"ok": True, **r}
        if action == "fill-now":
            dry = patch.get("dry", False)
            if type(dry) is not bool:
                return 400, {"error": "dry must be true or false"}
            r = pm.fill(dry=dry, by="owner")
            if not dry and r.get("sent"):
                relay.trigger_delivery_async()
            return 200, {"ok": True, **r}
    except pm.DispatcherOffline as e:
        return 409, {"error": str(e), "fix": assign.FIX}
    except KeyError as e:
        return 404, {"error": e.args[0] if e.args else str(e)}
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")  # NaN / Infinity would be saved and then fail to write


PACK_GET_ROUTES, PACK_POST_ROUTES = packs.routes()


def _pack_off(name):
    """The 404 body of a pack route while no product has the pack on: the page shows it as switched off."""
    return {"error": f"the {name} pack is off for every product", "packOff": name}


# every POST route: (handler, parsed body) -> (status, body). Each needs a rule in team.RULES.
POST_ROUTES = {
    "/api/alerts": lambda h, b: uptime.handle_alert(b),
    "/api/answers": lambda h, b: save_answers(b, h.who),
    "/api/ask": lambda h, b: save_ask(b),
    "/api/assign": lambda h, b: save_assign(b),
    "/api/autopilot": lambda h, b: save_autopilot(b),
    "/api/board": lambda h, b: save_board(b),
    "/api/budget": lambda h, b: save_budget(b),
    "/api/bugs": lambda h, b: report_bug(b),
    "/api/control": lambda h, b: save_control(b),
    "/api/packs": lambda h, b: save_packs(b),
    "/api/doctor": lambda h, b: save_doctor(b),
    "/api/effort": lambda h, b: save_effort(b),
    "/api/features": lambda h, b: save_features(b),
    "/api/github-access": lambda h, b: github_access.save(h.who, b),
    "/api/inbox/answer": lambda h, b: save_answers(b, h.who),
    "/api/inbox/handback": lambda h, b: delegate.api("handback", h.who, b),
    "/api/inbox/nudge": lambda h, b: delegate.api("nudge", h.who, b),
    "/api/inbox/send": lambda h, b: delegate.api("send", h.who, b),
    "/api/inbox/takeback": lambda h, b: delegate.api("takeback", h.who, b),
    "/api/inbox/timeout": lambda h, b: delegate.api("timeout", h.who, b),
    "/api/inbox/snooze": lambda h, b: save_snooze(b),
    "/api/instances": lambda h, b: create_instance(h, b),
    "/api/levels": lambda h, b: save_levels(b),
    "/api/messages": lambda h, b: save_message(b),
    "/api/phones/confirm": lambda h, b: phone.confirm(b.get("id"), b.get("number")) if isinstance(b, dict) else (400, {"error": "expected {id, number}"}),
    "/api/phones/deny": lambda h, b: phone.deny(b.get("id")) if isinstance(b, dict) else (400, {"error": "expected {id}"}),
    "/api/phones/pair": lambda h, b: phones_pair(h),
    "/api/phones/remove": lambda h, b: phone.remove(b.get("id")) if isinstance(b, dict) else (400, {"error": "expected {id}"}),
    "/api/pm": lambda h, b: save_pm(b),
    "/api/pm/talk": lambda h, b: save_pm_talk(b),
    "/api/projects": lambda h, b: create_project(b),
    "/api/protos": lambda h, b: save_proto(b),
    "/api/proto-notes": lambda h, b: save_notes(b),
    "/api/questions": lambda h, b: ask_questions(b),
    "/api/queue": lambda h, b: save_queue(b, machine=not h.other_instance),
    "/api/quota": lambda h, b: save_quota(b),
    "/api/release": lambda h, b: save_release(b),
    "/api/review-routing": lambda h, b: save_review_routing(b),
    "/api/roadmap": lambda h, b: save_roadmap(b),
    "/api/shares": lambda h, b: shares.api(b),
    "/api/starter": lambda h, b: save_starter(b),
    "/api/supervisor": lambda h, b: save_supervisor(b),
    "/api/support-outputs": lambda h, b: save_support_outputs(b),
    "/api/team": lambda h, b: save_team(h, b),
    "/api/team/notify": lambda h, b: team.save_notify(h.who, b),
    "/api/uploads": lambda h, b: save_upload(parse_qs(urlparse(h.path).query), b),  # b: the raw slice
    team.MACHINE_ROUTE: lambda h, b: save_machine_agents(
        MACHINE_AGENTS_PATH.fullmatch(urlparse(h.path).path).group(1), b, h.headers),
    **{path: fn for path, (_pack, fn) in PACK_POST_ROUTES.items()},
}


class Handler(BaseHTTPRequestHandler):
    server_version = "factory"
    timeout = 15  # a client that sends less than its Content-Length cannot hold a thread
    instance = None  # the id of the instance this request is for; _gate sets it when there is a registry

    def _send(self, code, body, ctype, headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj, cookies=()):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   [("Set-Cookie", c) for c in cookies])

    other_instance = False  # a person on an instance other than #1: the machine's agents are not theirs

    def _refuse_instance(self):
        # one answer for an instance that does not exist and one the caller is not in: it never says which exist
        self._json(403, INSTANCE_REFUSAL)

    def _missing_key(self, path):
        if path.startswith("/api/") or self.command != "GET":
            self._json(403, {"error": "missing or wrong key"})
        else:
            self._send(401, MISSING_KEY, "text/html; charset=utf-8", [("Content-Security-Policy", csp(MISSING_KEY))])

    def _gate(self):
        """Returns the URL path when the request may go on, with self.who set to the caller, else answers it
        and returns None. With several instances (instances.json), /i/<id>/ names the instance, a path without
        it is instance #1, and the request is bound to that instance's home for the rest of its life."""
        url = urlparse(self.path)
        q = parse_qs(url.query)
        given = (q.get("k", [""])[0] or self.headers.get("X-Factory-Key", "")).encode()
        self.prefix = "/"  # where this instance's page is: save_team puts it in an invite
        with store.bind(store.root()):  # the Access settings and the machine key belong to the machine
            if not access_jwt.allowed(self.headers):
                self._json(403, {"error": "Cloudflare Access login required"})
                return None
            via_tunnel = bool(self.headers.get("Cf-Ray") or self.headers.get("Cf-Connecting-Ip"))
            person = via_tunnel and access_jwt.is_person(self.headers)
            email = access_jwt.person_email(self.headers) if person else None
            key_ok = not via_tunnel and bool(given) and hmac.compare_digest(given, store.key().encode())
        path = url.path
        try:
            reg = store.instances()
        except store.FactoryError as e:  # the ids in a broken registry stay in the log, out of the answer
            sys.stderr.write(f"factory serve: {e}\n")
            self._json(500, {"error": "the instance registry is invalid; see the server log"})
            return None
        if reg is not None:
            store.REQUIRE_BOUND = True  # one-way: from now on a read with no instance bound fails, never falls back to #1
        elif store.REQUIRE_BOUND:  # never reset, so concurrent requests cannot flip it
            self._json(500, {"error": "instances.json was removed while the server runs: restart `factory serve`"})
            return None
        service = via_tunnel and not person  # an Access service token: a machine, not a person
        if service and self.command != "POST":
            self._json(403, {"error": team.SERVICE_REFUSAL})
            return None
        if reg is not None:
            m = INSTANCE_PREFIX.fullmatch(path)
            # /i/a3702 is a link to an item of instance #1, unless an instance has that id. Only for the key or a person of
            # instance #1: anyone else gets the redirect below, as for any instance id, so it does not tell which ids exist
            if m and m.group(2) is None and m.group(1) not in reg and ITEM_LINK_PATH.fullmatch(path) and (
                    key_ok or person and store.primary_id(reg) in dict(member_of(reg, email))):
                m = None
            if m and m.group(2) is None and self.command == "GET":  # the page fetches relative to /i/<id>/
                self._send(302, b"", "text/plain; charset=utf-8", [("Location", path + "/" + ("?" + url.query if url.query else ""))])
                return None
            if m and m.group(2) is None:  # a POST must name a route under /i/<id>/
                self._json(404, {"error": "post to /i/<id>/api/..., not /i/<id>"})
                return None
            iid, path = (m.group(1), m.group(2) or "/") if m else (store.primary_id(reg), path)
            self.instance = iid
            if iid not in reg:
                if service and (why := team.refusal(team.SERVICE, self._service_route(path))):
                    self._json(403, {"error": why, "refused": "role"})  # the answer a known instance gives for that route
                elif via_tunnel or key_ok:
                    self._refuse_instance()
                else:  # what a known instance answers without a key, so the answers do not say which ids exist
                    self._missing_key(path)
                return None
            self.path = path + ("?" + url.query if url.query else "")
            self._scope.enter_context(store.bind(store.instance_dir(iid, reg), iid))
            self.other_instance = not reg[iid].get("primary")  # for everyone: people, the key and the service token
            if self.other_instance:
                self.prefix = f"/i/{iid}/"
        # through the tunnel, the Access JWT checked above is the login: no key in the links the owner opens.
        # From this machine (no Cloudflare headers, so no JWT) the key is still required.
        if via_tunnel:
            if person:
                self.who = team.person(email)
                if reg is not None and not (self.who.id or self.who.owner):
                    if m is None and path == "/" and self.command == "GET" and (first := self._first_instance(reg, email)):
                        self._send(302, b"", "text/plain; charset=utf-8", [("Location", f"/i/{first}/")])
                    else:
                        self._refuse_instance()
                    return None
                if self._closed_here(path):
                    return None
                if self.who.invited:  # the first request of an invited person makes the entry active
                    try:
                        team.accept(self.who.id)
                    except store.FactoryError:  # the invite works as it is: a config that cannot be written is not their problem
                        pass
            else:
                # A service token is a machine credential (uptime alerts, machine agent push): it counts as the
                # machine operator, so it skips the membership check. team.refusal still limits it to those routes,
                # and on an instance other than #1 it gets the instance-local ones only (a route it may not use
                # answers the role refusal first, as on an id that does not exist).
                self.who = team.SERVICE
                if team.refusal(team.SERVICE, self._service_route(path)) is None and self._closed_here(path):
                    return None
            return path
        token = q.get("t", [""])[0].encode()
        if token and PROTO_PATH.fullmatch(path) and hmac.compare_digest(
                token, store.proto_token(path.lstrip("/")).encode()):
            self.who = team.NOBODY  # the token opens one prototype file of this instance, nothing else
            return path
        if not key_ok:
            self._missing_key(path)
            return None
        self.who = team.OWNER  # the machine key: the operator, on every instance
        if self._closed_here(path):  # but the machine's routes answer at the root, not through another instance's home
            return None
        return path

    def _item_link(self, item_id):
        """/i/<id>: the owner goes to the page, which opens Focus on the item (?open=); the item is not in this
        answer. Anyone else gets a page that says the link is the owner's and names nothing of the item."""
        if not self.who.owner:
            who = (f"You are signed in as <b>{html_esc(self.who.email)}</b>" + (f" ({html_esc(self.who.role)})" if self.who.role else "")
                   if self.who.email else "You are not signed in as the owner")
            page = ITEM_LINK_REFUSED.replace(b"%WHO%", who.encode()).replace(b"%HOME%", self.prefix.encode())
            return self._send(403, page, "text/html; charset=utf-8", [("Content-Security-Policy", csp(page))])
        k = parse_qs(urlparse(self.path).query).get("k", [""])[0]
        query = "?" + "&".join(([f"k={quote(k)}"] if k else []) + [f"open={item_id}"])
        return self._send(302, b"", "text/plain; charset=utf-8", [("Location", self.prefix + query + "#/all/today/waiting")])

    def _cookie(self, name):
        try:
            c = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return c[name].value if name in c else ""

    @staticmethod
    def _service_route(path):
        return team.MACHINE_ROUTE if MACHINE_AGENTS_PATH.fullmatch(path) else path

    def _closed_here(self, path):
        """True (after answering 403) when this instance is not #1 and the route is not instance-local: threads,
        quota, agents and the machine's logins belong to the machine, so they answer at instance #1 only."""
        if self.other_instance and not instance_allowed(self.command, path):
            # a member or the key holder knows the instance exists; a service token must not learn it, so it gets the
            # answer an unknown id gives
            self._json(403, INSTANCE_REFUSAL if self.who is team.SERVICE else ROUTE_REFUSAL)
            return True
        return False

    @staticmethod
    def _first_instance(reg, email):
        """The first instance (registry order) that email belongs to, or None."""
        return next((iid for iid, _ in member_of(reg, email)), None)

    def do_GET(self):
        self._safe(self._get)

    def do_POST(self):
        self._safe(self._post)

    def _safe(self, fn):
        try:
            with ExitStack() as self._scope:  # _gate binds the request to its instance in here
                fn()
        except store.FactoryError as e:  # e.g. a corrupt state file: say so instead of dropping the connection
            self._json(500, {"error": str(e)})
        except Exception as e:  # hand-edited state with a missing field: still an answer, never a dropped request
            sys.stderr.write(f"factory serve: {type(e).__name__} on {urlparse(self.path).path}\n")
            self._json(500, {"error": f"server error ({type(e).__name__}); see the server log"})

    def _get(self):
        if self._phone():
            return
        p = self._gate()
        if p is None:
            return
        if p == "/api/answers":
            return self._json(200, open_answers())
        if p == "/api/doctor":  # paths and repo names: the owner's, reads too
            if why := team.refusal(self.who, "/api/doctor"):
                return self._json(403, {"error": why, "refused": "role"})
            return self._json(200, doctor.data())
        if p in ("/api/ask", "/api/ask/route", "/api/flow", "/api/flow/item"):
            # the questions and answers, and every item with who it waits on, are the owner's, reads too
            if why := team.refusal(self.who, "/api/ask"):
                return self._json(403, {"error": why, "refused": "role"})
            if p == "/api/flow":
                return self._json(200, flow.data())
            if p == "/api/flow/item":
                ref = parse_qs(urlparse(self.path).query).get("id", [""])[0]
                got = flow.item(ref)
                return self._json(200, got) if got else self._json(404, {"error": f"no item {ref!r} in the flow"})
            return self._json(*ask_data(p, parse_qs(urlparse(self.path).query)))
        if p == "/api/inbox/open":
            return self._json(200, open_inbox())
        if p == "/api/inbox/item":  # its title, context and answer are the owner's
            if not self.who.owner:
                return self._json(403, {"error": "inbox item links are for the owner", "refused": "role"})
            ref = parse_qs(urlparse(self.path).query).get("id", [""])[0].lower()
            got = inbox_item(ref)
            return self._json(200, got) if got else self._json(404, {"error": f"No inbox item {ref}"})
        m = ITEM_LINK_PATH.fullmatch(p)
        if m:
            return self._item_link(m.group(1).lower())
        if p == "/api/messages":
            url = urlparse(self.path)
            thread = parse_qs(url.query).get("thread", [None])[0]
            if not thread:
                return self._json(400, {"error": "thread parameter required"})
            history = relay.thread_history(thread)
            if team.refusal(self.who, "/api/ask"):  # what the owner asked, in the Ask panel or the talk box, is private
                history = [x for x in history if x.get("kind") not in (ask.KIND, pm.TALK_KIND)]
            return self._json(200, history)
        if p == "/api/events":
            self._json(*events_data(parse_qs(urlparse(self.path).query)))
            return
        if p == "/api/board/timeline":
            url = urlparse(self.path)
            self._json(*board_timeline(parse_qs(url.query)))
            return
        if p == "/api/roadmap":
            url = urlparse(self.path)
            self._json(*roadmap_data(parse_qs(url.query)))
            return
        if p == "/api/effort":
            url = urlparse(self.path)
            q = parse_qs(url.query)
            include_dates = q.get("dates", ["0"])[0] in ("1", "true")
            include_split = q.get("split", ["0"])[0] in ("1", "true")
            project_filter = q.get("project", [None])[0]
            if include_split:
                return self._json(200, effort.project_split(project_id=project_filter))
            return self._json(200, effort.data(include_dates=include_dates, include_split=include_split))
        if p == "/api/board":
            return self._json(200, board_data())
        if p == "/api/quota":
            return self._json(200, quota_data(parse_qs(urlparse(self.path).query)))
        if p == "/api/queue":
            return self._json(200, queue_data())
        if p == "/api/levels":
            return self._json(200, levels.data())
        if p == "/api/pm":
            return self._json(*pm_data())
        if p == "/api/pm/talk":
            if why := team.refusal(self.who, "/api/pm/talk"):  # the owner's talk with the PM agent is private, reads too
                return self._json(403, {"error": why, "refused": "role"})
            return self._json(*pm_talk_data())
        if p == "/api/control":
            return self._json(*control_data())
        if p == "/api/packs":
            return self._json(*packs_data())
        if p in PACK_GET_ROUTES:
            pack_name, handler = PACK_GET_ROUTES[p]
            if not packs.active(pack_name):
                return self._json(404, _pack_off(pack_name))
            return self._json(*handler(self))
        if p == "/api/support-outputs":
            return self._json(*support_outputs_data(parse_qs(urlparse(self.path).query)))
        if p == "/api/release":
            return self._json(200, release_data())
        if p == "/api/supervisor":
            return self._json(200, build.supervisor_data())
        if p == "/api/review-routing":
            return self._json(*review_routing_state())
        if p == "/api/comms":
            return self._json(200, comms_data())
        if p == "/api/changelog":
            return self._json(200, changelog_data())
        if p == "/api/team":
            return self._json(200, team.view(self.who))
        if p == "/api/proto-notes":  # outsiders' names and notes: the owner's, reads too
            if why := team.refusal(self.who, "/api/proto-notes"):
                return self._json(403, {"error": why, "refused": "role"})
            return self._json(*notes_data(parse_qs(urlparse(self.path).query)))
        if p == "/api/shares":  # the links carry their tokens and the invited emails: the owner's, reads too
            if why := team.refusal(self.who, "/api/shares"):
                return self._json(403, {"error": why, "refused": "role"})
            return self._json(200, shares.listing())
        if p == "/api/github-access":
            return self._json(*github_access.view(self.who))
        if p == "/api/instances":
            return self._json(200, instances_data(self.who, self.instance))
        if p == "/api/phones":  # who paired which phone is the owner's, reads too
            if why := team.refusal(self.who, "/api/phones/pair"):
                return self._json(403, {"error": why, "refused": "role"})
            return self._json(200, phone.listing())
        if p == "/api/office":
            office_file = store.path("site", "office.json")
            try:
                with open(office_file, "r", encoding="utf-8") as f:
                    doc = json.load(f)
            except FileNotFoundError:
                return self._json(503, {"error": "not built yet: run factory build"})
            box = store.inbox()
            open_items = []
            for it in box.get("items", []):
                if isinstance(it, dict) and "id" in it and not store.snoozed(it):
                    open_items.append({
                        k: it.get(k) for k in ("id", "kind", "title", "context", "options", "reco", "project", "from", "thread", "at")
                    })
            doc["inbox"] = open_items
            # answered but not yet resolved by the agent: the Office shows these as answered, never as open again
            doc["answers"] = open_answers()

            now_dt = datetime.now(timezone.utc)
            loc_machine = doc.get("machine") or office.machine_info()
            machines_list, remote_agents = office.get_machines_and_agents(
                loc_machine, doc.get("builtAt"), now_dt
            )
            doc["machines"] = machines_list
            for a in doc.get("agents", []):
                a.setdefault("machine", loc_machine["id"])  # office.json built before machines existed
            doc["agents"] = doc.get("agents", []) + remote_agents
            return self._json(200, doc)
        m = THREAD_MSGS_PATH.fullmatch(p)
        if m:
            if why := team.refusal(self.who, "/api/messages"):  # the full transcript is the owner's alone
                return self._json(403, {"error": why, "refused": "role"})
            raw_tid = unquote(m.group(1))
            if not re.fullmatch(r"[A-Za-z0-9_.:/%-]{1,1024}", raw_tid):  # delegate ids carry a literal %
                return self._json(404, {"error": "thread not found"})
            limit = parse_qs(urlparse(self.path).query).get("limit", [40])[0]  # thread_messages parses and clamps it
            with closing(t3.connect()) as con:
                if not t3.thread_exists(con, raw_tid):
                    return self._json(404, {"error": f"thread {raw_tid!r} not found"})
                msgs = t3.thread_messages(con, raw_tid, limit=limit)
            return self._json(200, msgs)
        if p in ("/", "/factory.html"):
            try:
                with open(store.path("site", "factory.html"), "rb") as f:
                    page = f.read()
                return self._send(200, page, "text/html; charset=utf-8", [("Content-Security-Policy", csp(page))])
            except FileNotFoundError:
                return self._json(503, {"error": "page not built yet: run factory build"})
        if p == "/office/":  # the bundle fetches relative api/...: only /office resolves them to /api/...
            q = urlparse(self.path).query
            return self._send(301, b"", "text/plain; charset=utf-8", [("Location", "/office" + ("?" + q if q else ""))])
        if p == "/office":
            try:
                with open(store.path("site", "office.html"), "rb") as f:
                    page = f.read()
                return self._send(200, page, "text/html; charset=utf-8", [("Content-Security-Policy", csp(page))])
            except FileNotFoundError:
                hint = b"<!doctype html><p>Office not installed: run <code>factory office install &lt;file.html&gt;</code></p>\n"
                return self._send(404, hint, "text/html; charset=utf-8", [("Content-Security-Policy", csp(hint))])
        m = UPLOAD_PATH.fullmatch(p)
        if m:
            return self._upload(m.group(1))
        m = PROTO_PATH.fullmatch(p)
        if m:
            rel = os.path.join("protos", m.group(1), f"v{int(m.group(2))}.html")
            try:
                with open(store.path(rel), "rb") as f:
                    content = f.read()
                if parse_qs(urlparse(self.path).query).get("annot") == ["1"]:  # the drawer's preview: pins and picking
                    content += notes.annotator_tag()
                return self._send(200, content, "text/html; charset=utf-8",
                                  [("Content-Security-Policy", "sandbox allow-scripts")])
            except FileNotFoundError:
                return self._json(404, {"error": "not found"})
        return self._json(404, {"error": "not found"})

    def _upload(self, uid):
        """One attached video or image, for the page to show. A video player asks for byte ranges."""
        try:
            ctype = uploads.MEDIA[uploads.meta(uid)["ext"]]  # other files are for agents, never for the browser
            f = open(uploads.file_path(uid), "rb")
        except (uploads.UploadError, KeyError, OSError):
            return self._json(404, {"error": "not found"})
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, code = 0, size - 1, 200
            r = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", self.headers.get("Range", ""))
            if r and any(r.groups()):
                a, b = r.groups()
                if a:
                    start, end = int(a), min(int(b), size - 1) if b else size - 1
                else:
                    start = max(size - int(b), 0)
                code = 206
                if start > end:
                    return self._send(416, b"", ctype, [("Content-Range", f"bytes */{size}")])
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "private, max-age=3600, no-transform")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; img-src 'self'; media-src 'self'")
            self.end_headers()
            f.seek(start)
            left = end - start + 1
            try:
                while left and (part := f.read(min(left, 64 * 1024))):
                    self.wfile.write(part)
                    left -= len(part)
            except OSError:  # the player stopped reading or seeked away: it asks again
                self.close_connection = True

    def _post(self):
        if self._phone():
            return
        p = self._gate()
        if p is None:
            return
        m_push = MACHINE_AGENTS_PATH.fullmatch(p)
        route = team.MACHINE_ROUTE if m_push else p
        if route not in POST_ROUTES or p == team.MACHINE_ROUTE:  # the placeholder itself is not a path
            return self._json(404, {"error": "not found"})
        # the one role check every write passes, before the body is read
        if why := team.refusal(self.who, route):
            return self._json(403, {"error": why, "refused": "role"})
        if route in PACK_POST_ROUTES and not packs.active(PACK_POST_ROUTES[route][0]):  # after the role check: no leak
            return self._json(404, _pack_off(PACK_POST_ROUTES[route][0]))
        # no key in the URL, so the Access cookie is the only credential: refuse what another page can forge.
        # A cross-site JSON POST needs a preflight, which this server never grants (no OPTIONS).
        # octet-stream needs that preflight too
        want = "application/octet-stream" if p == "/api/uploads" else "application/json"
        length = self._read_body(want, MAX_MACHINE_BODY if m_push else uploads.SLICE if p == "/api/uploads" else MAX_BODY)
        if not length:
            return
        if p == "/api/uploads":
            data = self.rfile.read(length)
            if len(data) != length:
                return self._json(400, {"error": "the slice was cut off"})
            return self._json(*POST_ROUTES[route](self, data))
        try:
            patch = json.loads(self.rfile.read(length), parse_constant=_no_constant)
        except (ValueError, RecursionError):
            return self._json(400, {"error": "body is not JSON"})
        self._json(*POST_ROUTES[route](self, patch))

    # ---------- the phone app (phone.py) ----------

    def _read_body(self, want, max_body):
        """The checks every POST passes (a cookie or the Access login is the credential, so refuse what another page
        can forge: a cross-site JSON POST needs a preflight, which this server never grants). The body length, or
        None after answering."""
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != want:
            return self._json(415, {"error": f"send {want}"})
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self._json(403, {"error": "cross-site request refused"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 < length <= max_body:
            return self._json(413, {"error": "body too large or empty"})
        return length

    def _phone(self):
        """True (after answering) for the phone app's paths: /pair, /m/ and /m/api/..., on instance #1 or under
        /i/<id>/. They skip the Access login and the machine key: the pairing routes need nothing, every other api
        route needs the phone's session cookie. An instance id that does not exist answers as one where nothing is
        paired, so these routes never say which ids exist."""
        url = urlparse(self.path)
        m = PHONE_PATH.fullmatch(url.path)
        if not m:
            return False
        iid, sub = m.group(1), m.group(2)
        try:
            reg = store.instances()
        except store.FactoryError as e:
            sys.stderr.write(f"factory serve: {e}\n")
            self._json(500, {"error": "the instance registry is invalid; see the server log"})
            return True
        if reg is not None:
            store.REQUIRE_BOUND = True
            real = iid or store.primary_id(reg)
            known = real in reg
            name = (reg[real].get("name") or real) if known else ""
        else:
            real, known, name = None, iid is None, "Factory"
        if known:
            self._scope.enter_context(store.bind(store.instance_dir(real, reg) if reg is not None else store.root(), real))
        self.phone_base = (f"/i/{iid}/" if iid else "/") + "m/"
        label = iid or "Factory"  # the address's own id: the label never says which id is the primary
        if self.command == "GET":
            self._phone_get(sub, label, name, known)
        else:
            self._phone_post(sub, known, name)
        return True

    def _set_cookie(self, name, value, path, max_age):
        secure = "; Secure" if self.headers.get("Cf-Ray") or self.headers.get("Cf-Connecting-Ip") else ""
        return f"{name}={value}; Path={path}; Max-Age={max_age}; HttpOnly; SameSite=Strict{secure}"

    def _session(self, known):
        """(phone id, entry, who, cookies to send) for the session cookie, or None after answering 401."""
        try:
            if not known:
                raise phone.Refused(401, {"error": "This phone is not signed in.", "signedOut": True})
            pid, p, renewed = phone.auth(self._cookie(PHONE_COOKIE))
            who = phone.who(p)
            if who is None:  # whoever paired it is no longer an owner here
                raise phone.Refused(401, {"error": "This phone was removed from the dashboard.", "removed": True})
        except phone.Refused as e:
            self._json(e.status, e.body)
            return None
        cookies = [self._set_cookie(PHONE_COOKIE, self._cookie(PHONE_COOKIE), self.phone_base, SESSION_AGE)] if renewed else []
        return pid, p, who, cookies

    def _phone_get(self, sub, label, name, known):
        if sub == "/m":
            return self._send(302, b"", "text/plain; charset=utf-8", [("Location", self.phone_base)])
        if sub in ("/pair", "/m/"):
            try:
                with open(PHONE_PAGE, encoding="utf-8") as f:
                    page = f.read().replace("__APP__", self.phone_base).replace("__LABEL__", label).encode("utf-8")
            except FileNotFoundError:
                return self._json(503, {"error": "template/phone.html is missing"})
            return self._send(200, page, "text/html; charset=utf-8", [
                ("Content-Security-Policy", csp(page).replace("default-src 'none';", "default-src 'none'; manifest-src 'self'; worker-src 'self';"))])
        if sub == "/m/manifest.webmanifest":
            return self._send(200, phone.manifest(label).encode(), "application/manifest+json")
        if sub == "/m/sw.js":
            return self._send(200, phone.SW.encode(), "text/javascript; charset=utf-8")
        if sub in ("/m/icon-192.png", "/m/icon-512.png"):
            return self._send(200, phone.icon(label, int(sub[-7:-4])), "image/png")
        if sub == "/m/api/pair/status":
            claim = self._cookie(CLAIM_COOKIE)
            try:
                if not known:
                    raise phone.Refused(410, {"error": "No pairing in progress on this phone. Start again."})
                body, token = phone.status(claim)
            except phone.Refused as e:
                return self._json(e.status, e.body, [self._set_cookie(CLAIM_COOKIE, "", self.phone_base + "api/pair/", 0)])
            cookies = [self._set_cookie(PHONE_COOKIE, token, self.phone_base, SESSION_AGE),
                       self._set_cookie(CLAIM_COOKIE, "", self.phone_base + "api/pair/", 0)] if token else []
            return self._json(200, body, cookies)
        if not sub.startswith("/m/api/"):
            return self._json(404, {"error": "not found"})
        s = self._session(known)
        if s is None:
            return
        pid, p, who, cookies = s
        if sub == "/m/api/me":
            return self._json(200, phone.me(pid, p, name), cookies)
        if sub == "/m/api/inbox":
            return self._json(200, phone.inbox_view(who), cookies)
        if sub == "/m/api/digest":
            d = phone.digest_data()
            waiting = len(phone.inbox_view(who)["items"])
            title, body = phone.notice_text(d, waiting)
            return self._json(200, {**d, "waiting": waiting, "notice": None if phone.digest_empty(d) else {"title": title, "body": body}}, cookies)
        if sub == "/m/api/push/key":
            return self._json(200, {"key": phone.public_key()}, cookies)
        return self._json(404, {"error": "not found"})

    def _visitor(self):
        """The address a pairing try is counted under. The tunnel's Cf-Connecting-Ip is trusted only on a request that
        came from this machine (the tunnel's daemon) and carries Cf-Ray too; anything else, a forged header included,
        is counted under the socket's own address. An IPv6 visitor holds a whole /64."""
        peer = self.client_address[0]
        ip = self.headers.get("Cf-Connecting-Ip")
        try:
            if ip and self.headers.get("Cf-Ray") and ipaddress.ip_address(peer).is_loopback:
                peer = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            pass
        if ":" in peer:
            try:
                peer = str(ipaddress.ip_network(peer + "/64", strict=False))
            except ValueError:
                pass
        return peer

    def _phone_post(self, sub, known, name="Factory"):
        if self.command != "POST":
            return self._json(405, {"error": "GET or POST"})
        if sub not in ("/m/api/pair/start", "/m/api/answers", "/m/api/snooze", "/m/api/settings", "/m/api/signout"):
            return self._json(404, {"error": "not found"})
        length = self._read_body("application/json", MAX_BODY)  # the session is a cookie: the same checks as _post
        if not length:
            return
        try:
            body = json.loads(self.rfile.read(length), parse_constant=_no_constant)
        except (ValueError, RecursionError):
            return self._json(400, {"error": "body is not JSON"})
        if sub == "/m/api/pair/start":
            if not isinstance(body, dict) or len(body) != 1 or not isinstance(body.get("r", body.get("code")), str):
                return self._json(400, {"error": "expected {r} or {code}"})
            client = self._visitor()
            try:
                if "code" in body:  # a typed code is guessable; a scanned link carries a 128-bit token and needs no limit
                    phone.code_limit(client)  # per client; it survives a restart
                if not known:
                    raise phone.Refused(410 if "r" in body else 400, {"error": phone.EXPIRED if "r" in body else phone.WRONG_CODE})
                number, claim = phone.start(r=body.get("r"), code=body.get("code"), ua=self.headers.get("User-Agent", ""))
            except phone.Refused as e:
                return self._json(e.status, e.body)
            return self._json(200, {"number": number}, [self._set_cookie(CLAIM_COOKIE, claim, self.phone_base + "api/pair/", 600)])
        s = self._session(known)
        if s is None:
            return
        pid, _, who, cookies = s
        if sub == "/m/api/signout":
            phone.remove(pid)
            return self._json(200, {"signedOut": True}, [self._set_cookie(PHONE_COOKIE, "", self.phone_base, 0)])
        if sub == "/m/api/settings":
            return self._json(*phone.settings(pid, body, name), cookies)
        route = "/api/answers" if sub == "/m/api/answers" else "/api/inbox/snooze"
        if why := team.refusal(who, route):
            return self._json(403, {"error": why, "refused": "role"})
        status, out = save_answers(body, who, fresh_only=True) if route == "/api/answers" else save_snooze(body)
        return self._json(status, out, cookies)

    def log_message(self, fmt, *args):
        # never log the query string: it carries the key
        sys.stderr.write("%s %s %s\n" % (self.log_date_time_string(), getattr(self, "command", "-"),
                                          urlparse(getattr(self, "path", "") or "").path))


def warm_pm():
    """Fill the Product manager's GitHub caches, so the first page open after a start is fast."""
    try:
        with store.bind(store.root()):  # instance #1: the machine's own home
            pm.overview()
    except Exception:
        traceback.print_exc()


def run(port=3045):
    store.key()
    if store.instances() is not None:
        store.REQUIRE_BOUND = True
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"factory: serving http://127.0.0.1:{port}/?k=<key in {os.path.join(store.root(), '.key')}>", file=sys.stderr)
    threading.Thread(target=warm_pm, daemon=True).start()
    srv.serve_forever()
