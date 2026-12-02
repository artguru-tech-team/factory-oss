"""Read the T3 agent registry (~/.t3/userdata/statev2.sqlite), read-only.

The schema is internal to T3, so every column read here is listed in COLUMNS and checked
before any query; a change fails loudly with the missing table or column.
"""
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from contextlib import closing

from . import store
from .store import FactoryError, iso

COLUMNS = {
    "projection_projects": ["project_id", "workspace_root", "deleted_at"],
    "orchestration_v2_projection_threads": ["thread_id", "project_id", "title", "created_at", "updated_at",
                                            "archived_at", "deleted_at", "payload_json"],
    "orchestration_v2_projection_runs": ["thread_id", "run_id", "status", "requested_at", "completed_at",
                                         "payload_json", "provider_instance_id"],
    "orchestration_v2_projection_provider_sessions": ["thread_id", "model", "driver", "updated_at"],
    "orchestration_v2_projection_provider_threads": ["thread_id", "driver", "payload_json"],
    "orchestration_v2_projection_runtime_requests": ["thread_id", "status"],
    "orchestration_v2_projection_subagents": ["child_thread_id", "status", "started_at", "completed_at",
                                              "payload_json", "driver", "provider_instance_id"],
    "orchestration_v2_projection_messages": ["thread_id", "role", "created_at", "payload_json"],
    "orchestration_v2_projection_turn_items": ["thread_id", "run_id", "ordinal", "type", "status", "payload_json"],
}
# Activity windows: done, failed and stalled threads silent for DONE_WINDOW drop off; a "running" run whose thread
# has been silent for SILENT is shown as stalled, never as a ghost "running" row.
DONE_WINDOW = timedelta(hours=24)
SILENT = timedelta(hours=2)
CLOSED_REQUESTS = ("resolved", "cancelled", "canceled", "expired", "failed", "rejected")
ORDER = ["waiting", "running", "stalled", "unknown", "quota", "failed", "done"]
# Every run and subagent status of T3 0.1.3 (OrchestrationV2RunStatus and the OrchestrationV2Subagent
# status literals in its bundle). A status outside these is shown as "unknown" (never as done) and
# reported by factory doctor and the build.
ACTIVE = ("preparing", "queued", "starting", "pending", "running", "waiting")
FAILED = ("failed", "interrupted", "rolled_back")
DONE = ("completed", "cancelled", "idle")
KNOWN_RUN = ACTIVE + FAILED + DONE
PROVIDERS = {"claudeAgent": "Claude", "antigravity": "Antigravity", "opencode": "OpenCode", "codex": "Codex"}


class T3SchemaError(FactoryError):
    pass


def db_path():
    return os.environ.get("FACTORY_T3_DB") or os.path.expanduser("~/.t3/userdata/statev2.sqlite")


def environment_id(path=None):
    """Read the T3 environment id from `environment-id` beside statev2.sqlite, or None if missing/unreadable."""
    db = path or db_path()
    env_file = os.path.join(os.path.dirname(db), "environment-id")
    try:
        with open(env_file, encoding="utf-8") as f:
            val = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not val or any(c.isspace() for c in val) or "/" in val:
        return None
    return val


def closed_threads(tids):
    """The ids in tids that T3 no longer has open (archived, deleted or unknown). Raises when T3
    cannot be read; the caller then greys nothing out."""
    with closing(connect()) as con:
        _, live = load_threads(con)
    return sorted(t for t in set(tids) if t not in live)


def connect(path=None):
    path = path or db_path()
    if not os.path.exists(path):
        raise FactoryError(f"T3 database not found: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    check_schema(con)
    return con


def check_schema(con):
    missing = []
    for table, cols in COLUMNS.items():
        have = {r[1] for r in con.execute(f"pragma table_info('{table}')")}
        if not have:
            missing.append(f"table {table}")
            continue
        missing += [f"{table}.{c}" for c in cols if c not in have]
    if missing:
        raise T3SchemaError("T3 schema changed, factory cannot read: " + ", ".join(missing)
                            + " (update factory/t3.py COLUMNS and the queries)")


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def handles(roles, created=None, taken=()):
    """{thread id: handle}: role digit + the shortest sha1 prefix (3+ characters) not taken yet.

    Older threads pick first (by creation time), so a newer thread can never change the handle of
    one that already had it while both are listed. `taken` holds handles already given elsewhere."""
    out, taken, created = {}, set(taken), created or {}
    for tid in sorted(roles, key=lambda t: (created.get(t) or "", t)):
        h = hashlib.sha1(tid.encode()).hexdigest().upper()
        n = 3
        while roles[tid] + h[:n] in taken:
            n += 1
        out[tid] = roles[tid] + h[:n]
        taken.add(out[tid])
    return out


def handles_for(threads, taken=()):
    """Handles for a {thread id: info} map from load_threads: the one place every view computes them."""
    return handles({tid: role_of(tid)[0] for tid in threads}, {tid: t["created"] for tid, t in threads.items()}, taken)


def thread_handles(con=None):
    """Return {thread_id: handle} for live T3 threads using handles()."""
    own = con is None
    con = con or connect()
    try:
        roots, threads = load_threads(con)
        return handles_for(threads)
    finally:
        if own:
            con.close()


def role_of(thread_id):
    if thread_id.startswith("thread:delegated-task:"):
        return "2", "Delegate", "T3 delegate"
    if thread_id.startswith("thread:provider:"):
        return "3", "Subagent", "T3 subagent"
    return "1", "Thread", "T3 thread"


def _lineage(info):
    p = info.get("payload") if isinstance(info, dict) else None
    lin = p.get("lineage") if isinstance(p, dict) else None
    if not isinstance(lin, dict):
        return {}
    return {k: v for k, v in lin.items() if isinstance(v, str) or k not in ("rootThreadId", "parentThreadId")}


def _parse_payload(raw):
    try:
        p = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return p if isinstance(p, dict) else {}


def is_child_thread(tid, thread_info=None):
    """True for subagent threads (delegates and provider subagents also fail autopilot.drivable)."""
    return ((isinstance(tid, str) and tid.startswith("thread:subagent:"))
            or _lineage(thread_info).get("relationshipToParent") == "subagent")


def product_of(root, products):
    for key, prod in products.items():
        for ws in prod.get("workspaces", []):
            ws = ws.rstrip("/")
            if root == ws or root.startswith(ws + "/"):
                return key
    return None


def project_of(texts, product, projects):
    texts = [t.lower() for t in texts if t]
    for p in projects:
        if p["product"] == product and any(m.lower() in t for m in p.get("match", []) for t in texts):
            return p["id"]
    return None


def load_threads(con, include_gone=False):
    roots = {pid: root for pid, root, deleted in con.execute(
        "select project_id, workspace_root, deleted_at from projection_projects") if not deleted}
    threads = {}
    for tid, pid, title, created, updated, archived, deleted, payload in con.execute(
            "select thread_id, project_id, title, created_at, updated_at, archived_at, deleted_at, payload_json "
            "from orchestration_v2_projection_threads"):
        gone = bool(archived or deleted)
        if gone and not include_gone:
            continue
        threads[tid] = {"pid": pid, "title": title or "", "created": created, "updated": ts(updated),
                        "payload": _parse_payload(payload), "gone": gone}
    return roots, threads


def thread_ancestors(tid, threads):
    """Return ancestor thread IDs (parent, root) of a delegated or subagent thread."""
    ancestors, seen, cur = [], {tid}, tid
    while cur:
        info = threads.get(cur)
        if not info:
            break
        lineage = _lineage(info)
        root = lineage.get("rootThreadId")
        if root and root not in seen:
            seen.add(root)
            ancestors.append(root)
        parent = lineage.get("parentThreadId")
        if parent and parent not in seen:
            seen.add(parent)
            ancestors.append(parent)
            cur = parent
        else:
            break
    return ancestors


def _root_title(thread_info, threads):
    root_id = _lineage(thread_info).get("rootThreadId")
    return threads.get(root_id, {}).get("title", "") if isinstance(root_id, str) and root_id else ""


def thread_product(thread_info, threads, roots, products):
    """The product of a thread: its workspace first; for a session started outside every product
    workspace (e.g. the parent folder of all repos), the first segment of its own or its root
    session's title when that names a product (sessions are named <product>/<type>/<feature>)."""
    product = product_of(roots.get(thread_info["pid"], ""), products)
    if product:
        return product
    for title in (thread_info["title"], _root_title(thread_info, threads)):
        head = (title or "").split("/", 1)[0].strip().lower()
        if "/" in (title or "") and head in products:
            return head
    return None


def thread_project(tid, thread_info, threads, roots, products, projects, links, own=None):
    """The project of a thread: its own explicit link (thread-projects.json, `links`), then the project whose
    enabled autopilot drives it (`own`, store.autopilot_links(); never inherited), then its own
    title, then an ancestor's link, then the root's title. So a delegate whose title names a project
    keeps it, and a linked root's title never outvotes its link. With no link this is the plain
    title match. Callers load `links` once (store.thread_links()) per loop."""
    ids = {p["id"] for p in projects}
    if links.get(tid) in ids:
        return links[tid]
    if own and own.get(tid) in ids:
        return own[tid]
    product = thread_product(thread_info, threads, roots, products)
    root = _lineage(thread_info).get("rootThreadId")
    nearest_first = sorted(thread_ancestors(tid, threads), key=lambda t: t == root)  # the root lists first; it goes last
    inherited = next((links[t] for t in nearest_first if links.get(t) in ids), None)
    if not product:
        return inherited
    if not inherited:
        return project_of([_root_title(thread_info, threads), thread_info["title"]], product, projects)
    return project_of([thread_info["title"]], product, projects) or inherited


def thread_by_native_id(con, native_id):
    for tid, payload in con.execute("select thread_id, payload_json from orchestration_v2_projection_provider_threads"):
        if native_id and (json.loads(payload or "{}").get("nativeThreadRef") or {}).get("nativeId") == native_id:
            return tid
    return None


def thread_from_cwd(threads, cwd):
    """The thread whose worktree holds cwd, longest path first; None when two tie."""
    cwd = os.path.normpath(cwd)
    hits = sorted(((len(wt), tid) for tid, t in threads.items()
                   if (wt := t["payload"].get("worktreePath")) and (cwd + "/").startswith(os.path.normpath(wt) + "/")),
                  reverse=True)
    if hits and (len(hits) == 1 or hits[0][0] > hits[1][0]):
        return hits[0][1]
    return None


# the agent's own environment names its provider session; T3 maps it to the thread. A native
# subagent (Claude's Task tool) runs in its parent's process, so it resolves to the parent.
NATIVE_ENV = ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID")


def whoami(products, projects, thread_id=None, cwd=None, con=None):
    """The caller's handle, thread id, title and project, as the page shows them."""
    own = con is None
    con = con or connect()
    try:
        roots, threads = load_threads(con)
        sessions = [os.environ[v] for v in NATIVE_ENV if os.environ.get(v)]
        tid = thread_id or next(filter(None, (thread_by_native_id(con, x) for x in sessions)), None)
        # a session T3 has not recorded must not borrow the thread of the worktree it runs in
        if not tid and not sessions:
            tid = thread_from_cwd(threads, cwd or os.getcwd())
        if not tid:
            raise FactoryError("cannot tell which T3 thread this is: pass --thread <id>")
        if tid not in threads:
            raise FactoryError(f"no live T3 thread {tid!r} (archived, deleted or unknown)")
        hcs = handles_for(threads)
        t = threads[tid]
        return {"handle": hcs[tid], "thread": tid, "title": t["title"],
                "project": thread_project(tid, t, threads, roots, products, projects, store.thread_links(), store.autopilot_links())}
    finally:
        if own:
            con.close()


def unknown_statuses(rows):
    """{status: count} of the agents() rows shown as "Unknown T3 status": the build warning and
    `factory doctor` count exactly what the page shows (an old row in a new status never alarms)."""
    out = {}
    for r in rows:
        if r["state"] == "unknown":
            out[r["t3Status"]] = out.get(r["t3Status"], 0) + 1
    return out


def last_failure(con, tid, run_id=None):
    """The failure dict of the thread's last failed error item (of run_id when given), else None."""
    sql = "select payload_json from orchestration_v2_projection_turn_items where thread_id=? and type='error' and status='failed'"
    args = [tid]
    if run_id is not None:
        sql += " and run_id=?"
        args.append(run_id)
    row = con.execute(sql + " order by ordinal desc limit 1", args).fetchone()
    if not row:
        return None
    try:
        return (json.loads(row[0] or "{}") or {}).get("failure")
    except Exception:
        return None


def failure_reason(failure):
    """Map a failure dict (from turn_items payload_json["failure"]) to (key, resetAt|None).

    Keys: quota / capacity / timeout / plan / provider / unknown
    None failure -> unknown.
    """
    if not failure or not isinstance(failure, dict):
        return "unknown", None
    cls = failure.get("class") or ""
    code = failure.get("code") or ""
    msg = failure.get("message") or ""
    reset = failure.get("resetAt") or None

    # code oom_kill -> provider even with class usage_limit
    if code == "oom_kill" or cls == "oom_kill":
        return "provider", None

    # plan: provider.go-limit code
    if code == "provider.go-limit":
        return "plan", None

    # quota: usage_limit class (unless oom_kill above), or provider quota/free-limit codes
    if cls == "usage_limit" or code in ("provider.quota", "provider.free-limit"):
        return "quota", reset

    # capacity: UNAVAILABLE code or "No capacity" message
    if code == "UNAVAILABLE" or "no capacity" in msg.lower():
        return "capacity", None

    # timeout: provider.transport code, or "timed out" / "sent nothing for" in message
    if code == "provider.transport" or "timed out" in msg.lower() or "sent nothing for" in msg.lower():
        return "timeout", None

    # anything else is a provider error
    return "provider", None


def success_rates(con, now=None):
    """List of {provider, model, runs, ok} where ok is an integer percent, worst first.

    Counts runs with completed_at in the last 7 days: completed -> ok, failed/interrupted/rolled_back
    -> runs (denominator). Cancelled/idle/other statuses are ignored.
    Provider is resolved via PROVIDERS using the run's provider_instance_id driver prefix.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(days=7)
    cutoff_iso = iso(cutoff)
    by = {}  # (provider, model) -> [runs, ok_count]
    for status, payload, inst in con.execute(
            "select status, payload_json, provider_instance_id "
            "from orchestration_v2_projection_runs "
            "where completed_at >= ?", (cutoff_iso,)):
        if status not in ("completed", "failed", "interrupted", "rolled_back"):
            continue
        model = (json.loads(payload or "{}").get("modelSelection") or {}).get("model") or ""
        driver = (inst or "").split("_")[0]
        provider = PROVIDERS.get(driver, driver or "unknown")
        key = (provider, model)
        c = by.setdefault(key, [0, 0])
        c[0] += 1
        c[1] += status == "completed"
    result = []
    for (provider, model), (runs, ok_count) in by.items():
        ok = round(100 * ok_count / runs)
        result.append({"provider": provider, "model": model, "runs": runs, "ok": ok})
    result.sort(key=lambda r: (r["ok"], -r["runs"]))
    return result


def _run_state(status, is_waiting, silent, updated=None, requested=None, completed=None):
    """Map a run status, open runtime-request flag, and thread silence to (state, since)."""
    # a run left in status waiting on a dead thread falls through to stalled, so it leaves the page
    if is_waiting or (status == "waiting" and silent <= DONE_WINDOW):
        return "waiting", updated
    if status in ACTIVE:
        return ("stalled" if silent > SILENT else "running"), requested
    if status in FAILED:
        return "failed", completed or updated
    if status in DONE:
        return "done", completed or updated
    return "unknown", completed or updated


def thread_status(con, tid, now=None):
    """Return 'running', 'waiting', 'done', or 'failed' for one T3 thread."""
    row = con.execute(
        "select status, requested_at, completed_at from orchestration_v2_projection_runs "
        "where thread_id = ? order by requested_at desc, rowid desc limit 1",
        (tid,),
    ).fetchone()
    if not row:
        return "running"
    t_row = con.execute(
        "select updated_at from orchestration_v2_projection_threads where thread_id = ?",
        (tid,),
    ).fetchone()
    updated = ts(t_row[0]) if t_row else None
    is_waiting = any(
        st not in CLOSED_REQUESTS
        for (st,) in con.execute(
            "select status from orchestration_v2_projection_runtime_requests where thread_id = ?",
            (tid,),
        )
    )
    now = now or datetime.now(timezone.utc)
    silent = now - (updated or now)
    state, _ = _run_state(row[0], is_waiting, silent, updated, ts(row[1]), ts(row[2]))
    return "running" if state in ("stalled", "unknown") else state


def agents(products, projects, now=None, con=None):
    """One row per T3 thread that is active, waiting, failed, or was busy in the last 24 h.

    Returns (rows, sessions) where sessions maps an agent handle to the Claude session ids of its
    thread, for token attribution."""
    now = now or datetime.now(timezone.utc)
    con = con or connect()
    roots, threads = load_threads(con)
    last_run = {}
    for tid, run_id, status, req, done, payload, inst in con.execute(
            "select thread_id, run_id, status, requested_at, completed_at, payload_json, provider_instance_id "
            "from orchestration_v2_projection_runs order by requested_at"):
        last_run[tid] = {"run_id": run_id, "status": status, "requested": ts(req), "completed": ts(done),
                         "model": (json.loads(payload or "{}").get("modelSelection") or {}).get("model"), "instance": inst}
    session_model, driver_of = {}, {}
    for tid, model, driver, _ in con.execute(
            "select thread_id, model, driver, updated_at from orchestration_v2_projection_provider_sessions order by updated_at"):
        session_model[tid], driver_of[tid] = model, driver
    native = {}
    for tid, driver, payload in con.execute(
            "select thread_id, driver, payload_json from orchestration_v2_projection_provider_threads"):
        driver_of.setdefault(tid, driver)
        ref = json.loads(payload or "{}").get("nativeThreadRef") or {}
        if ref.get("nativeId"):
            native.setdefault(tid, []).append(ref["nativeId"])
    # native subagents (Claude's Task tool) have no run rows: their subagent row carries the state
    for tid, status, started, done, payload, driver, inst in con.execute(
            "select child_thread_id, status, started_at, completed_at, payload_json, driver, provider_instance_id "
            "from orchestration_v2_projection_subagents"):
        if tid and tid not in last_run:
            last_run[tid] = {"status": status, "requested": ts(started), "completed": ts(done),
                             "model": json.loads(payload or "{}").get("model"), "instance": inst}
            driver_of.setdefault(tid, driver)
    waiting = {tid for tid, st in con.execute(
        "select thread_id, status from orchestration_v2_projection_runtime_requests") if st not in CLOSED_REQUESTS}

    rows, sessions = [], {}
    hcs = handles_for(threads)
    links, own = store.thread_links(), store.autopilot_links()
    for tid, t in threads.items():
        run = last_run.get(tid)
        product = thread_product(t, threads, roots, products)
        if not run or not product:
            continue
        silent = now - (t["updated"] or now)
        state, since = _run_state(run["status"], tid in waiting, silent,
                                  t["updated"], run["requested"], run["completed"])
        if state in ("done", "failed", "stalled", "unknown") and silent > DONE_WINDOW:
            continue
        _, who, via = role_of(tid)
        driver = driver_of.get(tid) or (run["instance"] or "").split("_")[0]
        hc = hcs[tid]
        project = thread_project(tid, t, threads, roots, products, projects, links, own)
        lineage = _lineage(t)
        parent_tid = lineage.get("parentThreadId") or lineage.get("rootThreadId")
        parent_hc = hcs.get(parent_tid) if parent_tid else None
        row = {"hc": hc, "who": who, "provider": PROVIDERS.get(driver, driver or "unknown"),
               "model": run["model"] or session_model.get(tid) or "", "via": via, "product": product,
               "project": project, "state": state,
               "t3Status": run["status"],
               "since": iso(since or now),
               "updated": iso(t["updated"]) if t["updated"] else None,
               "tokens": None, "task": t["title"], "branch": (t.get("payload") or {}).get("branch") or "",
               "thread": tid,
               "parent": parent_hc}
        if state == "failed":
            run_id = run.get("run_id")
            failure = None
            if run_id is not None:
                err_row = con.execute(
                    "select payload_json from orchestration_v2_projection_turn_items "
                    "where thread_id=? and run_id=? and type='error' and status='failed' "
                    "order by ordinal desc limit 1",
                    (tid, run_id)).fetchone()
                if err_row:
                    failure = (json.loads(err_row[0] or "{}") or {}).get("failure")
            reason_key, reset_at = failure_reason(failure)
            if failure is None and run["status"] == "interrupted":  # stopped by hand, no error recorded
                reason_key = "stopped"
            row["reason"] = reason_key
            raw_msg = (failure or {}).get("message") or ""
            row["raw"] = raw_msg[:300]
            row["resetAt"] = reset_at
        rows.append(row)
        sessions[hc] = native.get(tid, [])
    rows.sort(key=lambda r: r["since"], reverse=True)
    rows.sort(key=lambda r: ORDER.index(r["state"]))
    return rows, sessions


def refs(items):
    """Pull request and issue references as unique (repo in lower case, number) pairs. Reads T3's
    pull request links ({repository, number}), its GitHub issue links ({tracker: "github",
    scope: "owner/repo", key: "185"}) and plain (repo, number) pairs."""
    out = {}
    for it in items or ():
        if isinstance(it, dict) and "tracker" in it:
            it = (it.get("scope"), it.get("key")) if it["tracker"] == "github" else None
        elif isinstance(it, dict):
            it = (it.get("repository"), it.get("number"))
        if it and it[0] and str(it[1]).isdigit():
            out[(str(it[0]).lower(), int(it[1]))] = None
    return list(out)


def thread_attribution_map(con, products, projects):
    """Map every native session id in T3 to its thread info and handle, for historical token attribution."""
    roots, threads = load_threads(con, include_gone=True)

    # live threads get exactly the Agents tab handles; archived and deleted ones pick from what is left
    hcs = handles_for({tid: t for tid, t in threads.items() if not t["gone"]})
    hcs.update(handles_for({tid: t for tid, t in threads.items() if t["gone"]}, hcs.values()))

    driver_of = {}
    native, native_driver, native_seen = {}, {}, {}
    for tid, driver, payload in con.execute(
            "select thread_id, driver, payload_json from orchestration_v2_projection_provider_threads"):
        driver_of.setdefault(tid, driver)
        session = json.loads(payload or "{}")
        ref = session.get("nativeThreadRef") or {}
        if ref.get("nativeId"):
            nid = ref["nativeId"]
            native_driver.setdefault(nid, driver)
            seen = session.get("updatedAt") or session.get("createdAt") or ""
            native_seen[nid] = max(native_seen.get(nid, ""), seen)
            # Native subagents share their parent's process/session; prefer the non-subagent parent on collision.
            if nid not in native or (role_of(native[nid])[0] == "3" and role_of(tid)[0] != "3"):
                native[nid] = tid

    session_model = {}
    for tid, model, driver, _ in con.execute(
            "select thread_id, model, driver, updated_at from orchestration_v2_projection_provider_sessions order by updated_at"):
        session_model[tid] = model
        driver_of.setdefault(tid, driver)

    table_prs = {}
    cols = {r[1] for r in con.execute("pragma table_info('projection_thread_pull_requests')")}
    if {"thread_id", "repository", "number"} <= cols:
        for tid, repo, num in con.execute("select thread_id, repository, number from projection_thread_pull_requests"):
            table_prs.setdefault(tid, []).append((repo, num))

    mapped = {}
    links, own = store.thread_links(), store.autopilot_links()
    proj_product = {p["id"]: p.get("product") for p in projects}
    for nid, tid in native.items():
        t = threads.get(tid)
        if not t:
            continue
        _, who, via = role_of(tid)
        driver = native_driver.get(nid) or driver_of.get(tid)  # one thread can switch providers
        hc = hcs.get(tid)
        payload = t.get("payload") or {}
        project = thread_project(tid, t, threads, roots, products, projects, links, own)
        product = thread_product(t, threads, roots, products) or (proj_product.get(project) if project else None)
        lineage = _lineage(t)
        parent_tid = lineage.get("parentThreadId") or lineage.get("rootThreadId")
        mapped[nid] = {
            "thread": tid,
            "hc": hc,
            "who": who,
            "provider": PROVIDERS.get(driver, driver or "unknown"),
            "model": session_model.get(tid) or "",
            "via": via,
            "product": product,
            "project": project,
            "product": product,
            "branch": payload.get("branch") or "",
            "task": t.get("title") or "",
            "parent": hcs.get(parent_tid) if parent_tid else None,
            "parentThread": parent_tid or None,
            "created": t["created"],
            "sessionSeen": native_seen.get(nid) or None,  # this session id's last activity
            "pullRequests": refs(table_prs.get(tid, []) + (payload.get("pullRequests") or [])),
            "branchPullRequests": refs([payload.get("branchPullRequest")]),
            "linkedIssues": refs(payload.get("issues")),
        }
    return mapped, hcs


def _dropped_notice(payload_json):
    """True when a message or notice says a hook dropped the prompt before it (cache-tax and the like)."""
    try:
        payload = json.loads(payload_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return False
    text = payload.get("text") or payload.get("message") or ""
    return isinstance(text, str) and text.startswith("Prompt dropped by a hook")


def _extract_agent_user_text(payload_json):
    """Return (text, message_id, run_id) from a user message payload_json, or (None, None, None) if non-agent/invalid."""
    try:
        payload = json.loads(payload_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    created_by = payload.get("createdBy")
    creation_source = payload.get("creationSource")
    if created_by is not None and created_by != "agent":
        return None, None, None
    if creation_source is not None and creation_source != "mcp":
        return None, None, None
    t = payload.get("text")
    if not isinstance(t, str):
        return None, None, None
    mid = payload.get("id") or payload.get("messageId")
    rid = payload.get("runId")
    return t, mid, rid


def thread_user_messages(con, thread_id):
    """Return list of text strings from user messages in thread_id.

    Checks orchestration_v2_projection_messages (written at queue time)
    and orchestration_v2_projection_turn_items (turn start).
    Optionally enforces createdBy == 'agent' and creationSource == 'mcp'
    when present on the matched row. Leaves out prompts a hook dropped.
    """
    texts = []
    seen = set()

    # 1. projection_messages (written at queue time), in order, so a prompt a hook dropped can be spotted:
    # T3 still writes the user row, then the provider answers "Prompt dropped by a hook: ...".
    dropped = set()
    last_user = None
    for role, payload_json in con.execute(
        "select role, payload_json from orchestration_v2_projection_messages where thread_id = ? "
        "order by created_at, rowid", (thread_id,)
    ):
        if role == "user":
            last_user = _extract_agent_user_text(payload_json)[0]
            if last_user and last_user not in seen:
                seen.add(last_user)
                texts.append(last_user)
        elif role == "assistant" and last_user:
            if _dropped_notice(payload_json):
                dropped.add(last_user)
            last_user = None

    # 2. turn_items (turn start). A drop can live only here: the item right after the user_message
    # (ordinal + 1) is a system_notice ("message") or assistant_message ("text") naming the hook.
    items = {}
    for ordinal, typ, payload_json in con.execute(
        "select ordinal, type, payload_json from orchestration_v2_projection_turn_items where thread_id = ? "
        "and type in ('user_message', 'system_notice', 'assistant_message')", (thread_id,)
    ):
        items[ordinal] = (typ, payload_json)
    for ordinal, (typ, payload_json) in sorted(items.items()):
        if typ != "user_message":
            continue
        t = _extract_agent_user_text(payload_json)[0]
        if not t:
            continue
        nxt = items.get(ordinal + 1)
        if nxt and nxt[0] != "user_message" and _dropped_notice(nxt[1]):
            dropped.add(t)
        if t not in seen:
            seen.add(t)
            texts.append(t)

    # sqlite3.Error propagates: a locked or busy read must not look like "not in the thread"
    return [t for t in texts if t not in dropped]


_QUEUED_RUN_STATUSES = ("queued", "starting", "preparing", "pending")
_STARTED_RUN_STATUSES = ("running", "waiting", "completed", "idle")


def _short_run_error(con, thread_id, run, prefix=None):
    """Short single-line error reason for a run that failed to start."""
    failure = last_failure(con, thread_id, run["run_id"])
    detail = ""
    if isinstance(failure, dict):
        msg = " ".join(str(failure.get("message") or "").split())
        if msg:
            detail = msg[:160]
        else:
            code = failure.get("code") or failure.get("class")
            if code:
                detail = str(code)[:80]
    if not detail:
        model = run.get("model")
        detail = f"run {run['status']} without starting" + (f" ({model})" if model else "")
    if prefix:
        return f"{prefix}: {detail}"[:200]
    return detail[:200]


def matched_message_run(con, thread_id, matched_texts, now=None, sent_at=None):
    """Classify the T3 run(s) associated with matched relay user message texts in thread_id.

    Returns (state, reason):
      - ("delivered", None): run started, joined an active/started run, or no run info found (old schema)
      - ("waiting", None): run is still queued/starting and not stuck > 60m behind an unstarted ended run
      - ("undelivered", reason): run ended without starting, or waited > 60m behind one that did
    """
    if not matched_texts:
        return "delivered", None
    run_cols = {r[1] for r in con.execute("pragma table_info('orchestration_v2_projection_runs')")}
    if not run_cols or "run_id" not in run_cols or "payload_json" not in run_cols:
        return "delivered", None

    wanted = set(matched_texts)
    msg_cols = {r[1] for r in con.execute("pragma table_info('orchestration_v2_projection_messages')")}
    ti_cols = {r[1] for r in con.execute("pragma table_info('orchestration_v2_projection_turn_items')")}

    links = []
    if msg_cols:
        mid_col = "message_id" if "message_id" in msg_cols else "null"
        rid_col = "run_id" if "run_id" in msg_cols else "null"
        for row_mid, row_rid, payload_json in con.execute(
            f"select {mid_col}, {rid_col}, payload_json from orchestration_v2_projection_messages "
            "where thread_id = ? and role = 'user' order by created_at, rowid", (thread_id,)
        ):
            t, pl_mid, pl_rid = _extract_agent_user_text(payload_json)
            if t in wanted:
                links.append((row_mid or pl_mid, row_rid or pl_rid))
    if ti_cols:
        ti_rid_col = "run_id" if "run_id" in ti_cols else "null"
        for row_rid, payload_json in con.execute(
            f"select {ti_rid_col}, payload_json from orchestration_v2_projection_turn_items "
            "where thread_id = ? and type = 'user_message' order by ordinal", (thread_id,)
        ):
            t, pl_mid, pl_rid = _extract_agent_user_text(payload_json)
            if t in wanted:
                links.append((pl_mid, row_rid or pl_rid))

    by_mid = {}
    no_mid = []
    for mid, rid in links:
        if mid:
            if mid not in by_mid or (rid and not by_mid[mid]):
                by_mid[mid] = rid
        elif rid:
            no_mid.append((None, rid))
    resolved_links = list(by_mid.items()) + no_mid
    if not resolved_links:
        return "delivered", None

    has_ordinal = "ordinal" in run_cols
    ord_col = "ordinal" if has_ordinal else "null"
    order_by = "ordinal asc, rowid asc" if has_ordinal else "requested_at asc, rowid asc"
    runs = []
    by_run_id = {}
    by_msg_id = {}
    for r_id, status, req_at, done_at, payload_json, ordinal in con.execute(
        f"select run_id, status, requested_at, completed_at, payload_json, {ord_col} "
        f"from orchestration_v2_projection_runs where thread_id = ? order by {order_by}",
        (thread_id,),
    ):
        try:
            pl = json.loads(payload_json or "{}")
        except (json.JSONDecodeError, TypeError, ValueError):
            pl = {}
        if not isinstance(pl, dict):
            pl = {}
        user_mid = pl.get("userMessageId") or None
        run = {
            "run_id": r_id,
            "ordinal": ordinal,
            "status": status,
            "requested_at": req_at,
            "completed_at": done_at,
            "started_at": pl.get("startedAt") or None,
            "user_message_id": user_mid,
            "model": (pl.get("modelSelection") or {}).get("model") or None,
        }
        idx = len(runs)
        runs.append(run)
        if r_id:
            by_run_id[r_id] = idx
        if user_mid:
            by_msg_id[user_mid] = idx

    now_dt = now or datetime.now(timezone.utc)
    outcomes = []
    for mid, rid in resolved_links:
        idx = by_run_id.get(rid) if rid else None
        if idx is None and mid:
            idx = by_msg_id.get(mid)
        if idx is None:
            outcomes.append(("delivered", None))
            continue
        r = runs[idx]
        if r["started_at"] or r["status"] in _STARTED_RUN_STATUSES:
            outcomes.append(("delivered", None))
            continue
        if r["status"] in _QUEUED_RUN_STATUSES:
            blocking = None
            for j in range(idx - 1, -1, -1):
                prev = runs[j]
                if prev["status"] in _QUEUED_RUN_STATUSES and not prev["started_at"]:
                    continue
                if prev["started_at"] or prev["status"] in ("running", "waiting"):
                    break
                if not prev["started_at"] and prev["status"] not in ("completed", "idle"):
                    blocking = prev
                break
            if blocking is not None:
                req_dt = ts(r["requested_at"]) or sent_at
                if req_dt is not None and (now_dt - req_dt) > timedelta(minutes=60):
                    outcomes.append((
                        "undelivered",
                        _short_run_error(con, thread_id, blocking, prefix=f"queued > 60m behind {blocking['status']} run"),
                    ))
                    continue
            outcomes.append(("waiting", None))
            continue
        outcomes.append(("undelivered", _short_run_error(con, thread_id, r)))

    if not outcomes or any(st == "delivered" for st, _ in outcomes):
        return "delivered", None
    if any(st == "waiting" for st, _ in outcomes):
        return "waiting", None
    return outcomes[-1]


def thread_exists(con, thread_id):
    """True if thread_id is a known thread in orchestration_v2_projection_threads."""
    row = con.execute("select 1 from orchestration_v2_projection_threads where thread_id = ?", (thread_id,)).fetchone()
    return bool(row)


def thread_messages(con, thread_id, limit=40):
    """The conversation of one T3 thread for the Office's 'view the session' panel.

    Read-only from orchestration_v2_projection_messages.
    Returns [{"role": "user"|"assistant", "text": <str, cut to 4000 chars>, "at"}],
    oldest first, last limit (max 200).
    """
    try:
        limit = int(limit)
    except (ValueError, TypeError):
        limit = 40
    limit = max(1, min(limit, 200))

    # newest rows first, a margin over limit for rows without text, then back to oldest first
    rows = con.execute(
        "select role, created_at, payload_json from orchestration_v2_projection_messages "
        "where thread_id = ? and role in ('user', 'assistant') "
        "order by created_at desc, rowid desc limit ?", (thread_id, limit * 3)
    ).fetchall()[::-1]

    messages = []
    for role, created_at, payload_json in rows:
        try:
            payload = json.loads(payload_json or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):  # a valid JSON row that is not an object: skip it, never 500
            continue
        text = payload.get("text")
        if not isinstance(text, str):
            content = payload.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(b["text"] for b in content
                                 if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
            else:
                text = ""
        if not text:
            continue
        messages.append({
            "role": role,
            "text": text[:4000],
            "at": created_at,
        })
    return messages[-limit:]

