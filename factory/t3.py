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
    wanted = set(tids)
    with closing(connect()) as con:
        if not wanted:
            return []
        live = set()
        for chunk in _chunks(sorted(wanted), 500):
            ph = ",".join("?" * len(chunk))
            live.update(
                r[0] for r in con.execute(
                    f"select thread_id from orchestration_v2_projection_threads "
                    f"where thread_id in ({ph}) and archived_at is null and deleted_at is null",
                    chunk,
                )
            )
    return sorted(t for t in wanted if t not in live)


def connect(path=None):
    path = path or db_path()
    if not os.path.exists(path):
        raise FactoryError(f"T3 database not found: {store.machine_path(path)}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    check_schema(con)
    return con


def _json_dict(raw):
    try:
        d = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _cols(con, table):
    return {r[1] for r in con.execute(f"pragma table_info('{table}')")}


def _chunks(seq, size=200):
    """Yield slices of seq up to `size` items."""
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def check_schema(con):
    missing = []
    for table, cols in COLUMNS.items():
        have = _cols(con, table)
        if not have:
            missing.append(f"table {table}")
            continue
        missing += [f"{table}.{c}" for c in cols if c not in have]
    if missing:
        raise T3SchemaError("T3 schema changed, factory cannot read: " + ", ".join(missing)
                            + " (update factory/t3.py COLUMNS and the queries)")


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def utc_ts(s):
    """A UTC datetime from an ISO string, or None when it is missing or unparsable."""
    if not isinstance(s, str) or not s.strip():
        return None
    try:
        dt = ts(s.strip())
    except ValueError:
        return None
    if dt and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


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
        rows = con.execute(
            "select thread_id, created_at from orchestration_v2_projection_threads "
            "where archived_at is null and deleted_at is null"
        ).fetchall()
        return handles({tid: role_of(tid)[0] for tid, _ in rows}, dict(rows))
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
    roots = {pid: root for pid, root in con.execute(
        "select project_id, workspace_root from projection_projects where deleted_at is null")}
    threads = {}
    sql = ("select thread_id, project_id, title, created_at, updated_at, archived_at, deleted_at, payload_json "
           "from orchestration_v2_projection_threads")
    if not include_gone:
        sql += " where archived_at is null and deleted_at is null"
    for tid, pid, title, created, updated, archived, deleted, payload in con.execute(sql):
        gone = bool(archived or deleted)
        threads[tid] = {"pid": pid, "title": title or "", "created": created, "updated": utc_ts(updated),
                        "payload": _json_dict(payload), "gone": gone}
    return roots, threads


def load_projections(con, include_gone=False, with_runs=True):
    """Load threads and the orchestration projection tables in one pass."""
    roots, threads = load_threads(con, include_gone=include_gone)
    native_by_tid, tid_by_native, pt_driver, native_driver, native_seen, native_account = {}, {}, {}, {}, {}, {}
    pt_cols = {r[1] for r in con.execute("pragma table_info('orchestration_v2_projection_provider_threads')")}
    inst_col = "p.provider_instance_id" if "provider_instance_id" in pt_cols else "null"
    pt_rows = con.execute(
        f"select p.thread_id, p.driver, p.payload_json, t.created_at, p.rowid, {inst_col} "
        "from orchestration_v2_projection_provider_threads p "
        "join orchestration_v2_projection_threads t on t.thread_id = p.thread_id"  # a row of a thread that is gone owns nothing
    ).fetchall()
    # Deterministic ownership when threads share a nativeId: parent/top-level role first, then oldest thread, then rowid.
    pt_rows.sort(key=lambda r: (role_of(r[0] or "")[0], r[3] is None, r[3] or "", r[0] or "", r[4]))
    for tid, driver, payload, _, _, inst in pt_rows:
        pt_driver.setdefault(tid, driver)
        session = _json_dict(payload)
        ref = session.get("nativeThreadRef")
        nid = ref.get("nativeId") if isinstance(ref, dict) else None
        if isinstance(nid, str) and nid:
            native_driver.setdefault(nid, driver)
            seen = session.get("updatedAt") or session.get("createdAt") or ""
            if isinstance(seen, str):
                native_seen[nid] = max(native_seen.get(nid, ""), seen)
            if tid_by_native.setdefault(nid, tid) != tid:
                continue
            if isinstance(inst, str) and inst:
                native_account.setdefault(nid, inst)
            if nid not in native_by_tid.get(tid, ()):
                native_by_tid.setdefault(tid, []).append(nid)

    session_model, ps_driver = {}, {}
    for tid, model, driver, _ in con.execute(
            "select thread_id, model, driver, updated_at from orchestration_v2_projection_provider_sessions order by updated_at"):
        session_model[tid], ps_driver[tid] = model, driver

    runs_by_tid, subagents = {}, {}
    if with_runs:
        for tid, run_id, status, req, done, payload, inst in con.execute(
                "select thread_id, run_id, status, requested_at, completed_at, payload_json, provider_instance_id "
                "from orchestration_v2_projection_runs order by requested_at"):
            if not include_gone and tid not in threads:
                continue
            ms = _json_dict(payload).get("modelSelection")
            model = ms.get("model") if isinstance(ms, dict) else None
            runs_by_tid.setdefault(tid, []).append({
                "run_id": run_id, "status": status,
                "requested": utc_ts(req), "completed": utc_ts(done),
                "requested_raw": req,
                "model": model, "instance": inst,
            })
        for tid, status, started, done, payload, driver, inst in con.execute(
                "select child_thread_id, status, started_at, completed_at, payload_json, driver, provider_instance_id "
                "from orchestration_v2_projection_subagents order by started_at"):
            if not tid or tid in subagents or (not include_gone and tid not in threads):
                continue
            subagents[tid] = {
                "status": status, "requested": utc_ts(started), "completed": utc_ts(done),
                "requested_raw": started,
                "model": _json_dict(payload).get("model"), "instance": inst, "driver": driver,
            }

    return {
        "roots": roots,
        "threads": threads,
        "native_by_tid": native_by_tid,
        "tid_by_native": tid_by_native,
        "pt_driver": pt_driver,
        "ps_driver": ps_driver,
        "native_driver": native_driver,
        "native_seen": native_seen,
        "native_account": native_account,
        "session_model": session_model,
        "runs_by_tid": runs_by_tid,
        "subagents": subagents,
    }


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
    if store.added_instance():  # T3 is the machine's: a thread is this instance's only through a link in its own files,
        return inherited  # never through a workspace, a title or a `match` text, which this instance's owner controls
    if not product:
        return inherited
    if not inherited:
        return project_of([_root_title(thread_info, threads), thread_info["title"]], product, projects)
    return project_of([thread_info["title"]], product, projects) or inherited


def own_row(row):
    """True when this instance may show or act on the agent row. Instance #1 may on every row. An added instance
    may on a thread linked to one of its projects (thread_project gives it a project only through a link)."""
    return not store.added_instance() or bool(row.get("project"))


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


def last_failures(con, pairs):
    """{(tid, run_id): failure_dict|None} for the latest failed error item of each (thread_id, run_id)."""
    keys = [(tid, rid) for tid, rid in dict.fromkeys(pairs) if tid and rid is not None]
    if not keys:
        return {}
    best = {}  # (tid, rid) -> (ordinal, payload_json)
    for chunk in _chunks(keys, 200):
        vals = ",".join("(?,?)" for _ in chunk)
        args = [x for pair in chunk for x in pair]
        for tid, rid, ordinal, payload in con.execute(
            f"with keys(tid, rid) as (values {vals}) "
            "select k.tid, k.rid, ti.ordinal, ti.payload_json "
            "from keys k join orchestration_v2_projection_turn_items ti "
            "on ti.thread_id = k.tid and ti.run_id = k.rid and ti.type = 'error' and ti.status = 'failed'",
            args,
        ):
            key = (tid, rid)
            prev = best.get(key)
            if prev is None or ordinal > prev[0]:
                best[key] = (ordinal, payload)
    return {k: _json_dict(payload).get("failure") for k, (_, payload) in best.items()}


def last_failure(con, tid, run_id=None):
    """The failure dict of the thread's last failed error item (of run_id when given), else None."""
    if run_id is not None:
        return last_failures(con, [(tid, run_id)]).get((tid, run_id))
    rows = con.execute(
        "select ordinal, payload_json from orchestration_v2_projection_turn_items "
        "where thread_id=? and type='error' and status='failed'",
        (tid,),
    ).fetchall()
    if not rows:
        return None
    best = max(rows, key=lambda r: r[0])
    return _json_dict(best[1]).get("failure")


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
            "where completed_at >= ? and status in ('completed', 'failed', 'interrupted', 'rolled_back')",
            (cutoff_iso,)):
        ms = _json_dict(payload).get("modelSelection")
        model = (ms.get("model") if isinstance(ms, dict) else None) or ""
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


def out_of_quota(con, tid):
    """True when the thread's last run stopped on a usage limit. Reads that one thread: cheap enough to do on a click."""
    run = con.execute("select run_id, status from orchestration_v2_projection_runs "
                      "where thread_id = ? order by requested_at desc, rowid desc limit 1", (tid,)).fetchone()
    return bool(run) and run[1] in FAILED and failure_reason(last_failure(con, tid, run[0]))[0] == "quota"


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


def agents(products, projects, now=None, con=None, proj=None, proj_out=None, include_gone_proj=False):
    """One row per T3 thread that is active, waiting, failed, or was busy in the last 24 h.

    Returns (rows, sessions) where sessions maps an agent handle to the Claude session ids of its
    thread, for token attribution."""
    now = now or datetime.now(timezone.utc)
    con = con or connect()
    proj = proj or load_projections(con, include_gone=include_gone_proj, with_runs=True)  # passed by a caller that has it
    if isinstance(proj_out, dict):
        proj_out.update(proj)
    roots = proj["roots"]
    threads = {tid: t for tid, t in proj["threads"].items() if not t["gone"]}
    last_run = {tid: runs[-1] for tid, runs in proj["runs_by_tid"].items()}
    session_model = proj["session_model"]
    driver_of = {**proj["pt_driver"], **proj["ps_driver"]}
    native = proj["native_by_tid"]
    # native subagents (Claude's Task tool) have no run rows: their subagent row carries the state
    for tid, sub in proj["subagents"].items():
        if tid not in last_run:
            last_run[tid] = sub
            driver_of.setdefault(tid, sub["driver"])
    waiting = {tid for tid, st in con.execute(
        "select thread_id, status from orchestration_v2_projection_runtime_requests") if st not in CLOSED_REQUESTS}
    if isinstance(proj_out, dict):
        proj_out["waiting"] = waiting

    rows, sessions = [], {}
    failed_items = []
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
               "thread": tid, "instance": run["instance"],
               "startedAt": iso(run["requested"]) if run["requested"] else None,
               "parent": parent_hc,
               "account": run.get("instance") or None}
        if state == "failed":
            failed_items.append((row, tid, run))
        rows.append(row)
        sessions[hc] = native.get(tid, [])
    if failed_items:
        failures = last_failures(con, [(tid, run.get("run_id")) for _, tid, run in failed_items])
        for row, tid, run in failed_items:
            failure = failures.get((tid, run.get("run_id")))
            reason_key, reset_at = failure_reason(failure)
            if failure is None and run["status"] == "interrupted":  # stopped by hand, no error recorded
                reason_key = "stopped"
            row["reason"] = reason_key
            raw_msg = (failure or {}).get("message") or ""
            row["raw"] = raw_msg[:300]
            row["resetAt"] = reset_at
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


def thread_attribution_map(con, products, projects, proj=None):
    """Map every native session id in T3 to its thread info and handle, for historical token attribution."""
    proj = proj or load_projections(con, include_gone=True, with_runs=False)
    roots, threads = proj["roots"], proj["threads"]

    # live threads get exactly the Agents tab handles; archived and deleted ones pick from what is left
    hcs = handles_for({tid: t for tid, t in threads.items() if not t["gone"]})
    hcs.update(handles_for({tid: t for tid, t in threads.items() if t["gone"]}, hcs.values()))

    driver_of = {**proj["ps_driver"], **proj["pt_driver"]}
    native = proj["tid_by_native"]
    native_driver = proj["native_driver"]
    native_seen = proj["native_seen"]
    native_account = proj["native_account"]
    session_model = proj["session_model"]

    need_windows = sorted({tid for nid, tid in native.items() if tid in threads and not native_account.get(nid)})
    run_windows = {}
    if need_windows:
        raw_runs = {}
        for chunk in _chunks(need_windows, 500):
            ph = ",".join("?" * len(chunk))
            for tid, req_at, comp_at, inst in con.execute(
                    f"select thread_id, requested_at, completed_at, provider_instance_id "
                    f"from orchestration_v2_projection_runs where thread_id in ({ph}) order by requested_at",
                    chunk):
                req_dt = ts(req_at)
                if req_dt is None:
                    continue
                comp_dt = ts(comp_at)
                raw_runs.setdefault(tid, []).append([
                    req_dt.timestamp(),
                    comp_dt.timestamp() if comp_dt is not None else None,
                    inst if isinstance(inst, str) and inst else None,
                ])
        for tid, wins in raw_runs.items():
            out_wins = []
            for i, (start_t, end_t, inst) in enumerate(wins):
                if end_t is None and i + 1 < len(wins):
                    end_t = wins[i + 1][0]
                if inst:
                    out_wins.append({"start": start_t, "end": end_t, "account": inst})
            if out_wins:
                run_windows[tid] = out_wins
        need_sub = [tid for tid in need_windows if tid not in run_windows]
        for chunk in _chunks(need_sub, 500):
            ph = ",".join("?" * len(chunk))
            for tid, started_at, comp_at, inst in con.execute(
                    f"select child_thread_id, started_at, completed_at, provider_instance_id "
                    f"from orchestration_v2_projection_subagents where child_thread_id in ({ph}) order by started_at",
                    chunk):
                if not tid or tid in run_windows or not (isinstance(inst, str) and inst):
                    continue
                start_dt = ts(started_at)
                if start_dt is None:
                    continue
                comp_dt = ts(comp_at)
                run_windows.setdefault(tid, []).append({
                    "start": start_dt.timestamp(),
                    "end": comp_dt.timestamp() if comp_dt is not None else None,
                    "account": inst,
                })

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
        direct_acct = native_account.get(nid)
        mapped[nid] = {
            "thread": tid,
            "hc": hc,
            "who": who,
            "provider": PROVIDERS.get(driver, driver or "unknown"),
            "model": session_model.get(tid) or "",
            "via": via,
            "product": product,
            "project": project,
            "branch": payload.get("branch") or "",
            "task": t.get("title") or "",
            "account": direct_acct or None,
            **({"accountWindows": run_windows[tid]} if not direct_acct and tid in run_windows else {}),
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
    text = _json_dict(payload_json).get("text") or _json_dict(payload_json).get("message") or ""
    return isinstance(text, str) and text.startswith("Prompt dropped by a hook")


def _extract_agent_user_text(payload_json):
    """Return (text, message_id, run_id) from a user message payload_json, or (None, None, None) if non-agent/invalid."""
    payload = _json_dict(payload_json)
    if not payload:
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
    return t, payload.get("id") or payload.get("messageId"), payload.get("runId")


def _load_user_messages(con, thread_id):
    """Read user messages and optional (message_id, run_id) links for thread_id in one pass per table."""
    texts, seen, dropped, links = [], set(), set(), {}
    msg_cols = _cols(con, "orchestration_v2_projection_messages")
    mid_col = "message_id" if "message_id" in msg_cols else "null"
    rid_col = "run_id" if "run_id" in msg_cols else "null"
    last_user = None
    for role, row_mid, row_rid, payload_json in con.execute(
        f"select role, {mid_col}, {rid_col}, payload_json from orchestration_v2_projection_messages "
        "where thread_id = ? order by created_at, rowid", (thread_id,)
    ):
        if role == "user":
            t, pl_mid, pl_rid = _extract_agent_user_text(payload_json)
            last_user = t
            if t:
                if t not in seen:
                    seen.add(t)
                    texts.append(t)
                mid, rid = row_mid or pl_mid, row_rid or pl_rid
                if mid or rid:
                    links.setdefault(t, []).append((mid, rid))
        elif role == "assistant" and last_user:
            if _dropped_notice(payload_json):
                dropped.add(last_user)
            last_user = None

    ti_cols = _cols(con, "orchestration_v2_projection_turn_items")
    ti_rid_col = "run_id" if "run_id" in ti_cols else "null"
    items = {}
    for ordinal, typ, row_rid, payload_json in con.execute(
        f"select ordinal, type, {ti_rid_col}, payload_json from orchestration_v2_projection_turn_items "
        "where thread_id = ? and type in ('user_message', 'system_notice', 'assistant_message')", (thread_id,)
    ):
        items[ordinal] = (typ, row_rid, payload_json)
    for ordinal, (typ, row_rid, payload_json) in sorted(items.items()):
        if typ != "user_message":
            continue
        t, pl_mid, pl_rid = _extract_agent_user_text(payload_json)
        if not t:
            continue
        nxt = items.get(ordinal + 1)
        if nxt and nxt[0] != "user_message" and _dropped_notice(nxt[2]):
            dropped.add(t)
        if t not in seen:
            seen.add(t)
            texts.append(t)
        rid = row_rid or pl_rid
        if pl_mid or rid:
            links.setdefault(t, []).append((pl_mid, rid))

    return [t for t in texts if t not in dropped], links


def thread_user_messages(con, thread_id):
    """Return list of text strings from user messages in thread_id.

    Checks orchestration_v2_projection_messages (written at queue time)
    and orchestration_v2_projection_turn_items (turn start).
    Optionally enforces createdBy == 'agent' and creationSource == 'mcp'
    when present on the matched row. Leaves out prompts a hook dropped.
    """
    return _load_user_messages(con, thread_id)[0]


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
    return (f"{prefix}: {detail}" if prefix else detail)[:200]


def matched_message_run(con, thread_id, matched_texts, now=None, sent_at=None):
    """Classify the T3 run(s) associated with matched relay user message texts in thread_id.

    Returns (state, reason, queued_run_id):
      - ("delivered", None, None): run started, joined an active/started run, or no run link / timed-out missing run
      - ("waiting", None, None): run is queued/starting, or linked run row is missing within 15m of sent_at
      - ("undelivered", reason, queued_run_id): run ended without starting, or queued run blocked >60m / thread gone
    """
    if not matched_texts:
        return "delivered", None, None
    run_cols = _cols(con, "orchestration_v2_projection_runs")
    if not run_cols or "run_id" not in run_cols or "payload_json" not in run_cols:
        return "delivered", None, None

    _, links_by_text = _load_user_messages(con, thread_id)
    raw_links = [pair for t in matched_texts for pair in links_by_text.get(t, ())]
    with_rid = {(mid, rid) for mid, rid in raw_links if rid}
    mids_with_rid = {mid for mid, _ in with_rid if mid}
    resolved_links = list(with_rid) + [(mid, None) for mid, rid in raw_links if not rid and mid and mid not in mids_with_rid]
    if not resolved_links:
        return "delivered", None, None

    has_ordinal = "ordinal" in run_cols
    ord_col = "ordinal" if has_ordinal else "null"
    order_by = "ordinal asc, rowid asc" if has_ordinal else "requested_at asc, rowid asc"
    runs, by_run_id, by_msg_id = [], {}, {}
    for r_id, status, req_at, done_at, payload_json, ordinal in con.execute(
        f"select run_id, status, requested_at, completed_at, payload_json, {ord_col} "
        f"from orchestration_v2_projection_runs where thread_id = ? order by {order_by}",
        (thread_id,),
    ):
        pl = _json_dict(payload_json)
        user_mid = pl.get("userMessageId") or None
        run = {
            "run_id": r_id, "ordinal": ordinal, "status": status,
            "requested_at": req_at, "completed_at": done_at,
            "started_at": pl.get("startedAt") or None, "user_message_id": user_mid,
            "model": (pl.get("modelSelection") or {}).get("model") or None,
        }
        idx = len(runs)
        runs.append(run)
        if r_id:
            by_run_id[r_id] = idx
        if user_mid:
            by_msg_id[user_mid] = idx

    t_row = con.execute(
        "select archived_at, deleted_at from orchestration_v2_projection_threads where thread_id = ?",
        (thread_id,),
    ).fetchone()
    thread_gone = bool(t_row and (t_row[0] or t_row[1]))

    now_dt = now or datetime.now(timezone.utc)
    outcomes = []
    for mid, rid in resolved_links:
        idx = by_run_id.get(rid) if rid else None
        if idx is None and mid:
            idx = by_msg_id.get(mid)
        if idx is None:
            if rid and sent_at is not None and (now_dt - sent_at) < timedelta(minutes=15):
                outcomes.append(("missing_waiting", None, None))
            else:
                outcomes.append(("fallback_delivered", None, None))
            continue
        r = runs[idx]
        if r["started_at"] or r["status"] in _STARTED_RUN_STATUSES:
            outcomes.append(("delivered", None, None))
            continue
        if r["status"] in _QUEUED_RUN_STATUSES:
            if thread_gone:
                outcomes.append(("undelivered", "thread archived or deleted while run was queued", r["run_id"]))
                continue
            blocking = None
            for j in range(idx - 1, -1, -1):
                prev = runs[j]
                if prev["status"] in ("running", "waiting") or (prev["started_at"] and prev["status"] in _QUEUED_RUN_STATUSES):
                    blocking = None
                    break
                if blocking is None and not prev["started_at"] and prev["status"] not in _QUEUED_RUN_STATUSES + _STARTED_RUN_STATUSES:
                    blocking = prev
            if blocking is not None:
                req_dt = ts(r["requested_at"]) or sent_at
                if req_dt is not None and (now_dt - req_dt) > timedelta(minutes=60):
                    outcomes.append((
                        "undelivered",
                        _short_run_error(con, thread_id, blocking, prefix=f"queued > 60m behind {blocking['status']} run"),
                        r["run_id"],
                    ))
                    continue
            outcomes.append(("waiting", None, None))
            continue
        outcomes.append(("undelivered", _short_run_error(con, thread_id, r), None))

    for kind in ("delivered", "waiting"):
        hit = next((o for o in outcomes if o[0] == kind), None)
        if hit:
            return hit
    undeliv = [o for o in outcomes if o[0] == "undelivered"]
    if undeliv:
        return undeliv[-1]
    if any(o[0] == "missing_waiting" for o in outcomes):
        return "waiting", None, None
    return "delivered", None, None


def thread_exists(con, thread_id):
    """True if thread_id is a known thread in orchestration_v2_projection_threads."""
    row = con.execute("select 1 from orchestration_v2_projection_threads where thread_id = ?", (thread_id,)).fetchone()
    return bool(row)


def _msg_text(payload_json):
    """Extract text from a projection_messages payload_json string, or ''."""
    try:
        payload = json.loads(payload_json or "{}")
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    text = payload.get("text")
    if isinstance(text, str):
        return text
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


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
        text = _msg_text(payload_json)
        if not text:
            continue
        messages.append({
            "role": role,
            "text": text[:4000],
            "at": created_at,
        })
    return messages[-limit:]


LAST_OUTPUT_MAX = 500


def control_meta(con, thread_ids, brief=False):
    """{thread_id: {lastOutput, lastOutputAt[, brief]}} for Agents > Live > Control: the newest assistant message of each thread
    (text capped at LAST_OUTPUT_MAX) and, with brief, its first user message. SQL picks both via the thread/created index,
    so no thread's whole conversation is read. The instance and start time are on the t3.agents row."""
    tids = [t for t in dict.fromkeys(thread_ids) if isinstance(t, str) and t]
    meta = {tid: {"lastOutput": None, "lastOutputAt": None, **({"brief": None} if brief else {})} for tid in tids}
    for chunk in _chunks(tids, 200):
        vals = ",".join("(?)" for _ in chunk)
        asst_pick = (
            "select (select m.rowid from orchestration_v2_projection_messages m "
            "where m.thread_id = tids.tid and m.role = 'assistant' "
            "order by m.created_at desc, m.rowid desc limit 1) as rid from tids"
        )
        if brief:
            picks_sql = (
                f"{asst_pick} union all "
                "select (select m.rowid from orchestration_v2_projection_messages m "
                "where m.thread_id = tids.tid and m.role = 'user' "
                "order by m.created_at asc, m.rowid asc limit 1) as rid from tids"
            )
        else:
            picks_sql = asst_pick
        for tid, role, created_at, payload_json in con.execute(
            f"with tids(tid) as (values {vals}), picks(rid) as ({picks_sql}) "
            "select thread_id, role, created_at, payload_json "
            "from orchestration_v2_projection_messages "
            "where rowid in (select rid from picks where rid is not null)",
            chunk,
        ):
            text = _msg_text(payload_json).strip()
            if role == "assistant":
                meta[tid].update(lastOutput=text[:LAST_OUTPUT_MAX] or None, lastOutputAt=created_at)
            elif text:
                meta[tid]["brief"] = text[:4000]
    return meta


TOOL_ITEM_TYPES = frozenset((
    "command_execution",
    "dynamic_tool",
    "file_change",
    "file_search",
    "web_search",
    "mcp_tool_call",
    "tool_call",
))


def recent_turn_items(con, thread_id, limit=40, ti_cols=None):
    """Newest turn items of thread_id as [(run_id, ordinal, type, status, updated_dt, payload)]."""
    cols = ti_cols if ti_cols is not None else _cols(con, "orchestration_v2_projection_turn_items")
    upd_col = "updated_at" if "updated_at" in cols else "null"
    rows = con.execute(
        f"select run_id, ordinal, type, status, {upd_col}, payload_json "
        "from orchestration_v2_projection_turn_items "
        "where thread_id = ? order by ordinal desc, rowid desc limit ?",
        (thread_id, limit),
    ).fetchall()
    return [
        (run_id, ordinal, typ, status, utc_ts(upd), _json_dict(payload))
        for run_id, ordinal, typ, status, upd, payload in rows
    ]
