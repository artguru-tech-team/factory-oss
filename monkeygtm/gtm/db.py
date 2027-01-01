"""SQLite store for the GTM factory: products, projects, tasks, decisions, reports,
comments, metrics, activity and agent runs. Contract: docs/api.md.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import sqlite3
from pathlib import Path

ROOT = Path(os.environ.get("GTM_HOME") or Path(__file__).resolve().parent.parent)
STATE = ROOT / "state"
DB_PATH = STATE / "gtm.db"

TASK_STATUSES = ("backlog", "todo", "in_progress", "review", "owner", "done", "canceled")
PROJECT_KINDS = ("experiment", "campaign", "ongoing")
PROJECT_STATUSES = ("idea", "planned", "active", "paused", "done", "killed")
HEALTH = ("on_track", "at_risk", "off_track")
DECISION_STATUSES = ("open", "answered", "resolved", "expired")
REPORT_KINDS = ("daily", "weekly", "research")
ENTITY_TYPES = ("task", "project", "decision")
COLORS = ["#5e6ad2", "#2f9e6e", "#d9822b", "#c2410c", "#7c3aed", "#0e7490", "#be185d"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
  url TEXT NOT NULL DEFAULT '', prefix TEXT NOT NULL UNIQUE, color TEXT NOT NULL DEFAULT '',
  task_seq INTEGER NOT NULL DEFAULT 0, project_seq INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL REFERENCES products(id),
  name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'experiment', status TEXT NOT NULL DEFAULT 'planned',
  health TEXT, channel TEXT NOT NULL DEFAULT '', hypothesis TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '', metric TEXT NOT NULL DEFAULT '', unit TEXT NOT NULL DEFAULT '',
  baseline REAL, target REAL, start_date TEXT, due_date TEXT, decision TEXT NOT NULL DEFAULT '',
  legacy_id TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL REFERENCES products(id),
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL, title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'backlog',
  assignee TEXT NOT NULL DEFAULT 'agent', agent TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 0,
  due_date TEXT, labels TEXT NOT NULL DEFAULT '[]', sort REAL NOT NULL DEFAULT 0, link TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL,
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
  options TEXT NOT NULL DEFAULT '[]', reco TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '',
  effort TEXT NOT NULL DEFAULT '', impact TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
  answer_choice TEXT, answer_note TEXT NOT NULL DEFAULT '', answered_at TEXT,
  resolution TEXT NOT NULL DEFAULT '', resolved_at TEXT, created_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, expires_on TEXT);
CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
  body TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, entity_type TEXT NOT NULL, entity_id INTEGER NOT NULL, author TEXT NOT NULL,
  body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS comments_entity ON comments(entity_type, entity_id);
CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  date TEXT NOT NULL, value REAL NOT NULL, note TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activity (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL DEFAULT 'all', entity_type TEXT NOT NULL DEFAULT '',
  entity_id INTEGER, entity_key TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL DEFAULT 'note', text TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS activity_created ON activity(created_at);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, job TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running', started_at TEXT NOT NULL,
  finished_at TEXT, summary TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS post_channels (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), platform TEXT NOT NULL,
  name TEXT NOT NULL, handle TEXT NOT NULL DEFAULT '', via TEXT NOT NULL DEFAULT 'composio',
  account TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL REFERENCES products(id),
  title TEXT NOT NULL DEFAULT '', caption TEXT NOT NULL DEFAULT '', format TEXT NOT NULL DEFAULT 'feed',
  media TEXT NOT NULL DEFAULT '[]', channel_ids TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'ready',
  scheduled_at TEXT, published_at TEXT, results TEXT NOT NULL DEFAULT '{}', score INTEGER, feedback TEXT NOT NULL DEFAULT '',
  scored_at TEXT, self_score INTEGER, concept TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  image_source TEXT NOT NULL DEFAULT '', run_id INTEGER, created_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), type TEXT NOT NULL,
  name TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
  last_sync_at TEXT, last_status TEXT NOT NULL DEFAULT 'never', last_error TEXT NOT NULL DEFAULT '',
  last_rows INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS series (
  product_id TEXT NOT NULL, metric TEXT NOT NULL, date TEXT NOT NULL, value REAL NOT NULL,
  source_id INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
  PRIMARY KEY (product_id, metric, date, source_id));
CREATE INDEX IF NOT EXISTS series_lookup ON series(product_id, metric, date);
CREATE TABLE IF NOT EXISTS run_steps (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, agent TEXT NOT NULL DEFAULT '', text TEXT NOT NULL,
  entity_key TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS run_steps_run ON run_steps(run_id);
CREATE TABLE IF NOT EXISTS learnings (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL DEFAULT 'all', kind TEXT NOT NULL DEFAULT 'fact',
  text TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, author TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL, metric TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,
  text TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'open',
  note TEXT NOT NULL DEFAULT '', handled_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, handled_at TEXT);
-- Reddit replies and posts (gtm/reddit.py)
CREATE TABLE IF NOT EXISTS reddit_items (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL REFERENCES products(id),
  kind TEXT NOT NULL, subreddit TEXT NOT NULL, thread_id TEXT NOT NULL DEFAULT '', thread_title TEXT NOT NULL DEFAULT '',
  thread_url TEXT NOT NULL DEFAULT '', thread_author TEXT NOT NULL DEFAULT '', thread_score INTEGER, thread_comments INTEGER,
  thread_created TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '', rules_note TEXT NOT NULL DEFAULT '', fit INTEGER, status TEXT NOT NULL DEFAULT 'suggested',
  approved_at TEXT, posted_at TEXT, posted_id TEXT NOT NULL DEFAULT '', posted_url TEXT NOT NULL DEFAULT '',
  posted_by TEXT NOT NULL DEFAULT '', score INTEGER, comments INTEGER, checked_at TEXT, error TEXT NOT NULL DEFAULT '',
  owner_note TEXT NOT NULL DEFAULT '', run_id INTEGER, created_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
-- people to pitch (gtm/crm.py)
CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, headline TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', linkedin TEXT NOT NULL DEFAULT '',
  website TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', x_handle TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'web', source_url TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS people_linkedin ON people(linkedin) WHERE linkedin != '';
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL REFERENCES products(id),
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE, kind TEXT NOT NULL DEFAULT 'customer',
  stage TEXT NOT NULL DEFAULT 'suggested', fit INTEGER, why TEXT NOT NULL DEFAULT '', angle TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT 'linkedin', message TEXT NOT NULL DEFAULT '', next_step TEXT NOT NULL DEFAULT '',
  next_due TEXT, owner_note TEXT NOT NULL DEFAULT '', last_touch_at TEXT, run_id INTEGER,
  created_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(product_id, person_id));
CREATE TABLE IF NOT EXISTS touches (
  id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE, kind TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS touches_lead ON touches(lead_id);
"""

# The agent team. Agents act through the CLI with `--by <id>`; tasks can be assigned to one (tasks.agent).
AGENTS = {
    "scout": {"name": "Scout", "role": "Finds signals", "color": "#0e7490", "jobs": ["daily"],
              "does": "Watches communities, competitors and search for openings."},
    "strategist": {"name": "Strategist", "role": "Pitches ideas", "color": "#7c3aed", "jobs": ["daily"],
                   "does": "Turns signals into 1–3 clear decisions for you."},
    "builder": {"name": "Builder", "role": "Does the work", "color": "#d9822b", "jobs": ["work"],
                "does": "Ships what you approve: drafts, pages, PRs, lists. Answers your comments."},
    "analyst": {"name": "Analyst", "role": "Reads the numbers", "color": "#2f9e6e", "jobs": ["watch", "weekly"],
                "does": "Watches the metrics, digs into jumps and drops, calls experiments."},
    "reporter": {"name": "Reporter", "role": "Keeps you posted", "color": "#be185d", "jobs": ["daily", "weekly"],
                 "does": "Writes the daily brief and weekly review, and answers you in Chat."},
    "designer": {"name": "Designer", "role": "Makes the posts", "color": "#0f766e", "jobs": ["posts"],
                 "does": "Every few hours designs social posts (image model + code) and learns from your scores."},
    "editor": {"name": "Editor", "role": "Makes the videos", "color": "#c2410c", "jobs": ["reels"],
               "does": "Edits short vertical videos (reels): hook in the first second, motion in every frame, voice and "
                       "sound, real data. Learns from your scores."},
    "copywriter": {"name": "Copywriter", "role": "Writes the words", "color": "#b45309", "jobs": ["reels", "posts"],
                   "does": "Writes and checks the hook, body and call to action of every reel and post before it's made "
                           "(gtm copy check), and learns which words you score highest."},
    "community": {"name": "Community", "role": "Writes for Reddit", "color": "#ea580c", "jobs": ["reddit"],
                  "does": "Finds threads where people ask for what we make, drafts helpful replies and posts; you approve each one."},
    "connector": {"name": "Connector", "role": "Finds people to pitch", "color": "#4f46e5", "jobs": ["prospects"],
                  "does": "Finds real people worth pitching each product to, drafts the messages you send, keeps follow-ups on time."},
    "chaser": {"name": "Chaser", "role": "Keeps you on it", "color": "#b91c1c", "jobs": ["triage", "chase"],
               "does": "Checks every Your-move task: if an agent can do it (Composio, an API, the browser), hands it to "
                       "one. Then picks your few real ones each morning, chases you until they're done, keeps your streak."},
}
RUN_COLUMNS = {"agent": "TEXT NOT NULL DEFAULT ''", "step": "TEXT NOT NULL DEFAULT ''", "step_at": "TEXT",
               # the T3 thread this run happens in (gtm/t3.py follows it until it ends)
               "thread": "TEXT NOT NULL DEFAULT ''", "thread_url": "TEXT NOT NULL DEFAULT ''",
               "thread_state": "TEXT NOT NULL DEFAULT ''", "task": "TEXT NOT NULL DEFAULT ''",
               "reply": "TEXT NOT NULL DEFAULT ''", "actor": "TEXT NOT NULL DEFAULT ''",
               "model": "TEXT NOT NULL DEFAULT ''"}  # the Claude model the run's thread used (gtm/t3.py)

# Decision columns added later. auto = the agents started it on their own recommendation ("start, then tell").
DECISION_COLUMNS = {"auto": "INTEGER NOT NULL DEFAULT 0", "stopped_at": "TEXT"}
POST_COLUMNS = {"layout": "TEXT NOT NULL DEFAULT ''"}  # the post's design template (gtm/posts.py LAYOUTS)
AUTO_PER_WEEK = 2  # self-started decisions per product per 7 days; past that, agents ask

# Product columns added after v1 (ALTER TABLE on existing databases).
PRODUCT_COLUMNS = {
    "tagline": "TEXT NOT NULL DEFAULT ''", "description": "TEXT NOT NULL DEFAULT ''",
    "repo": "TEXT NOT NULL DEFAULT ''", "stage": "TEXT NOT NULL DEFAULT ''", "pricing": "TEXT NOT NULL DEFAULT ''",
    "icp": "TEXT NOT NULL DEFAULT ''", "goal_metric": "TEXT NOT NULL DEFAULT ''", "goal_target": "REAL",
    "goal_due": "TEXT", "goal_note": "TEXT NOT NULL DEFAULT ''", "budget_monthly": "REAL",
    "currency": "TEXT NOT NULL DEFAULT 'USD'", "links": "TEXT NOT NULL DEFAULT '[]'", "notes": "TEXT NOT NULL DEFAULT ''",
    "review": "TEXT NOT NULL DEFAULT '{}'",
    "hide_numbers": "INTEGER NOT NULL DEFAULT 0",  # owner: keep this product out of Numbers, totals and cards
}
# Review branch (per product): agents put code changes in `branch` (a PR into `base`) for `reviewer` to check,
# instead of merging and deploying themselves.
REVIEW_DEFAULT = {"on": False, "branch": "monkeygtm", "base": "", "reviewer": "", "note": ""}


def review_of(raw) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        v = {}
    return {**REVIEW_DEFAULT, **{k: v[k] for k in REVIEW_DEFAULT if k in v}}
STAGES = ("idea", "building", "pre-launch", "launched", "growing", "mature")


class GtmError(Exception):
    """A user-facing error. `code` maps to an HTTP status."""

    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today() -> str:
    return dt.date.today().isoformat()


def days_ago(n: int) -> str:
    return (dt.datetime.now().astimezone() - dt.timedelta(days=n)).isoformat(timespec="seconds")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@contextlib.contextmanager
def connect():
    STATE.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
        for col, decl in PRODUCT_COLUMNS.items():
            if col not in have:
                conn.execute(f"ALTER TABLE products ADD COLUMN {col} {decl}")
        have = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
        for col, decl in RUN_COLUMNS.items():
            if col not in have:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {col} {decl}")
        have = {r[1] for r in conn.execute("PRAGMA table_info(decisions)")}
        for col, decl in DECISION_COLUMNS.items():
            if col not in have:
                conn.execute(f"ALTER TABLE decisions ADD COLUMN {col} {decl}")
        have = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
        for col, decl in POST_COLUMNS.items():
            if col not in have:
                conn.execute(f"ALTER TABLE posts ADD COLUMN {col} {decl}")
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def tx():
    """One write transaction (BEGIN IMMEDIATE) with expiry housekeeping."""
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("UPDATE decisions SET status='expired', resolved_at=? WHERE status='open' AND expires_on < ?",
                      (now(), today()))
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


# ------------------------------------------------------------------ serializers

def _product(r) -> dict:
    return {"id": r["id"], "name": r["name"], "status": r["status"], "url": r["url"], "prefix": r["prefix"],
            "color": r["color"], "createdAt": r["created_at"], "tagline": r["tagline"],
            "description": r["description"], "repo": r["repo"], "stage": r["stage"], "pricing": r["pricing"],
            "icp": r["icp"], "goal": {"metric": r["goal_metric"], "target": r["goal_target"], "due": r["goal_due"],
                                      "note": r["goal_note"]},
            "budgetMonthly": r["budget_monthly"], "currency": r["currency"],
            "links": json.loads(r["links"] or "[]"), "notes": r["notes"], "review": review_of(r["review"]),
            "hideNumbers": bool(r["hide_numbers"])}


def _project(c, r) -> dict:
    latest = c.execute("SELECT date, value FROM metrics WHERE project_id=? ORDER BY date DESC, id DESC LIMIT 1",
                       (r["id"],)).fetchone()
    counts = c.execute("SELECT COUNT(*) t, SUM(status='done') d FROM tasks WHERE project_id=? AND status!='canceled'",
                       (r["id"],)).fetchone()
    return {"id": r["id"], "key": r["key"], "productId": r["product_id"], "name": r["name"], "kind": r["kind"],
            "status": r["status"], "health": r["health"], "channel": r["channel"], "hypothesis": r["hypothesis"],
            "description": r["description"], "metric": r["metric"], "unit": r["unit"], "baseline": r["baseline"],
            "target": r["target"], "startDate": r["start_date"], "dueDate": r["due_date"], "decision": r["decision"],
            "legacyId": r["legacy_id"], "latest": dict(latest) if latest else None,
            "taskCounts": {"total": counts["t"] or 0, "done": counts["d"] or 0},
            "createdAt": r["created_at"], "updatedAt": r["updated_at"]}


def _task(c, r) -> dict:
    n = c.execute("SELECT COUNT(*) FROM comments WHERE entity_type='task' AND entity_id=?", (r["id"],)).fetchone()[0]
    return {"id": r["id"], "key": r["key"], "productId": r["product_id"], "projectId": r["project_id"],
            "title": r["title"], "description": r["description"], "status": r["status"], "assignee": r["assignee"],
            "agent": r["agent"], "priority": r["priority"], "dueDate": r["due_date"],
            "labels": json.loads(r["labels"] or "[]"), "sort": r["sort"], "link": r["link"], "commentCount": n,
            "createdBy": r["created_by"], "createdAt": r["created_at"], "updatedAt": r["updated_at"],
            "completedAt": r["completed_at"]}


def _decision(r) -> dict:
    ans = None
    if r["answer_choice"] is not None:
        ans = {"choice": r["answer_choice"], "note": r["answer_note"], "at": r["answered_at"]}
    return {"id": r["id"], "key": r["key"], "productId": r["product_id"], "projectId": r["project_id"],
            "taskId": r["task_id"], "title": r["title"], "body": r["body"], "options": json.loads(r["options"]),
            "reco": r["reco"], "why": r["why"], "effort": r["effort"], "impact": r["impact"], "status": r["status"],
            "answer": ans, "resolution": r["resolution"], "resolvedAt": r["resolved_at"],
            "createdBy": r["created_by"], "createdAt": r["created_at"], "expiresOn": r["expires_on"],
            "auto": bool(r["auto"]), "stoppedAt": r["stopped_at"]}


def _report(r) -> dict:
    return {"id": r["id"], "productId": r["product_id"], "kind": r["kind"], "title": r["title"], "body": r["body"],
            "createdAt": r["created_at"], "readAt": r["read_at"]}


def _comment(r) -> dict:
    return {"id": r["id"], "entityType": r["entity_type"], "entityId": r["entity_id"], "author": r["author"],
            "body": r["body"], "createdAt": r["created_at"]}


def _metric(r) -> dict:
    return {"id": r["id"], "projectId": r["project_id"], "date": r["date"], "value": r["value"], "note": r["note"],
            "source": r["source"], "createdAt": r["created_at"]}


def _activity(r) -> dict:
    return {"id": r["id"], "productId": r["product_id"], "entityType": r["entity_type"], "entityId": r["entity_id"],
            "entityKey": r["entity_key"], "actor": r["actor"], "action": r["action"], "text": r["text"],
            "createdAt": r["created_at"]}


def _run(r) -> dict:
    return {"id": r["id"], "job": r["job"], "status": r["status"], "startedAt": r["started_at"],
            "finishedAt": r["finished_at"], "summary": r["summary"], "agent": r["agent"], "step": r["step"],
            "stepAt": r["step_at"], "thread": r["thread"], "threadUrl": r["thread_url"],
            "threadState": r["thread_state"], "task": r["task"], "reply": r["reply"], "actor": r["actor"],
            "model": r["model"]}


# ------------------------------------------------------------------ helpers

def _log(c, product_id: str, entity_type: str, entity_id, entity_key: str, actor: str, action: str, text: str):
    c.execute("INSERT INTO activity(product_id, entity_type, entity_id, entity_key, actor, action, text, created_at)"
              " VALUES (?,?,?,?,?,?,?,?)",
              (product_id or "all", entity_type, entity_id, entity_key, actor or "", action, text, now()))


def _need_product(c, product_id: str, allow_all: bool = False) -> sqlite3.Row | None:
    if allow_all and product_id == "all":
        return None
    r = c.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not r:
        known = ", ".join(x[0] for x in c.execute("SELECT id FROM products ORDER BY id"))
        raise GtmError(f"unknown product '{product_id}' (known: {known or 'none'})")
    return r


def _row(c, table: str, ref) -> sqlite3.Row:
    """Find a row by integer id or by key (ACM-12, D-001)."""
    ref = str(ref).strip()
    if table in ("projects", "tasks", "decisions") and not ref.isdigit():
        r = c.execute(f"SELECT * FROM {table} WHERE upper(key)=upper(?)", (ref,)).fetchone()
        if not r and table == "projects":
            r = c.execute("SELECT * FROM projects WHERE upper(legacy_id)=upper(?)", (ref,)).fetchone()
    else:
        r = c.execute(f"SELECT * FROM {table} WHERE id=?", (int(ref) if ref.isdigit() else -1,)).fetchone()
    if not r:
        raise GtmError(f"no {table[:-1]} {ref}", 404)
    return r


def _check(value, allowed, name):
    if value is not None and value not in allowed:
        raise GtmError(f"{name} must be one of: {', '.join(allowed)}")


def _date(value, name):
    if value in (None, ""):
        return None
    try:
        dt.date.fromisoformat(str(value))
    except ValueError:
        raise GtmError(f"{name} must be YYYY-MM-DD")
    return str(value)


def _num(value, name):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise GtmError(f"{name} must be a number")


# ------------------------------------------------------------------ products

def product_add(pid: str, name: str, prefix: str = "", url: str = "", status: str = "active") -> dict:
    pid = slug(pid)
    if not pid:
        raise GtmError("product id is required")
    _check(status, ("active", "parked"), "status")
    prefix = (prefix or re.sub(r"[^A-Z]", "", name.upper())[:3] or pid[:3].upper()).upper()
    with tx() as c:
        if c.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
            raise GtmError(f"product {pid} already exists", 409)
        if c.execute("SELECT 1 FROM products WHERE prefix=?", (prefix,)).fetchone():
            raise GtmError(f"prefix {prefix} is taken; pass --prefix", 409)
        n = c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        c.execute("INSERT INTO products(id,name,status,url,prefix,color,created_at) VALUES (?,?,?,?,?,?,?)",
                  (pid, name, status, url, prefix, COLORS[n % len(COLORS)], now()))
        _log(c, pid, "product", None, pid, "owner", "created", f"Product {name} added")
        return _product(c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone())


PRODUCT_FIELDS = {"name": "name", "status": "status", "url": "url", "color": "color", "tagline": "tagline",
                  "description": "description", "repo": "repo", "stage": "stage", "pricing": "pricing",
                  "icp": "icp", "goalMetric": "goal_metric", "goalTarget": "goal_target", "goalDue": "goal_due",
                  "goalNote": "goal_note", "budgetMonthly": "budget_monthly", "currency": "currency",
                  "links": "links", "notes": "notes", "review": "review",
                  "hideNumbers": "hide_numbers"}


def product_update(pid: str, actor: str = "owner", **fields) -> dict:
    vals = {}
    for k, v in fields.items():
        if k not in PRODUCT_FIELDS or v is None:
            continue
        if k == "status":
            _check(v, ("active", "parked"), "status")
        elif k == "stage":
            v = v or ""
            if v:
                _check(v, STAGES, "stage")
        elif k == "name" and not str(v).strip():
            raise GtmError("name can't be empty")
        elif k == "color" and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)):
            raise GtmError("color must look like #1a2b3c")
        elif k in ("goalTarget", "budgetMonthly"):
            v = _num(v, k)
        elif k == "goalDue":
            v = _date(v, k)
        elif k == "hideNumbers":
            v = 1 if v in (True, 1, "1", "true", "on", "yes") else 0
        elif k == "links":
            if not isinstance(v, list):
                raise GtmError("links must be a list of {label, url}")
            clean = []
            for l in v:
                url = str((l or {}).get("url", "")).strip()
                if not url:
                    continue
                if not re.match(r"https?://", url):
                    raise GtmError(f"link must start with http(s)://: {url}")
                clean.append({"label": str(l.get("label", "")).strip()[:60] or url, "url": url[:500]})
            v = json.dumps(clean)
        elif k == "review":
            if not isinstance(v, dict):
                raise GtmError("review must be {on, branch, base, reviewer}")
            with connect() as c0:
                cur = review_of((c0.execute("SELECT review FROM products WHERE id=?", (pid,)).fetchone() or [""])[0])
            cur.update({k2: v[k2] for k2 in REVIEW_DEFAULT if k2 in v and v[k2] is not None})
            cur["on"] = bool(cur["on"])
            for k2 in ("branch", "base"):
                cur[k2] = str(cur[k2]).strip()
                if cur[k2] and not re.fullmatch(r"[A-Za-z0-9._/-]{1,80}", cur[k2]) or ".." in cur[k2]:
                    raise GtmError(f"review {k2} isn't a valid branch name")
            cur["reviewer"] = str(cur["reviewer"]).strip().lstrip("@")
            if cur["reviewer"] and not re.fullmatch(r"[A-Za-z0-9-]{1,39}", cur["reviewer"]):
                raise GtmError("reviewer must be a GitHub username")
            cur["note"] = str(cur["note"] or "")[:300]
            if cur["on"] and not cur["branch"]:
                raise GtmError("a review branch needs a branch name")
            v = json.dumps(cur)
        elif k in ("url", "repo") and v and not re.match(r"https?://", str(v)):
            raise GtmError(f"{k} must start with http(s)://")
        vals[PRODUCT_FIELDS[k]] = v
    with tx() as c:
        r = _need_product(c, pid)
        if vals:
            c.execute(f"UPDATE products SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?", (*vals.values(), pid))
            _log(c, pid, "product", None, pid, actor, "updated",
                 f"{r['name']} settings updated: {', '.join(k.replace('_', ' ') for k in vals)}")
        return _product(c.execute("SELECT * FROM products WHERE id=?", (r["id"],)).fetchone())


def products(active_only: bool = False) -> list[dict]:
    with connect() as c:
        q = "SELECT * FROM products" + (" WHERE status='active'" if active_only else "") + " ORDER BY status, name"
        return [_product(r) for r in c.execute(q)]


# ------------------------------------------------------------------ projects

PROJECT_FIELDS = {"name": "name", "kind": "kind", "status": "status", "health": "health", "channel": "channel",
                  "hypothesis": "hypothesis", "description": "description", "metric": "metric", "unit": "unit",
                  "baseline": "baseline", "target": "target", "startDate": "start_date", "dueDate": "due_date",
                  "decision": "decision", "legacyId": "legacy_id"}


def _project_values(fields: dict) -> dict:
    out = {}
    for k, v in fields.items():
        if k not in PROJECT_FIELDS or v is None:
            continue
        if k == "kind":
            _check(v, PROJECT_KINDS, "kind")
        elif k == "status":
            _check(v, PROJECT_STATUSES, "status")
        elif k == "health":
            v = v or None
            _check(v, HEALTH, "health")
        elif k in ("baseline", "target"):
            v = _num(v, k)
        elif k in ("startDate", "dueDate"):
            v = _date(v, k)
        elif k == "name" and not str(v).strip():
            raise GtmError("name can't be empty")
        out[PROJECT_FIELDS[k]] = v
    return out


def project_add(product_id: str, name: str, actor: str = "owner", **fields) -> dict:
    if not (name or "").strip():
        raise GtmError("name is required")
    vals = _project_values({**fields, "name": name.strip()})
    with tx() as c:
        p = _need_product(c, product_id)
        c.execute("UPDATE products SET project_seq=project_seq+1 WHERE id=?", (p["id"],))
        seq = c.execute("SELECT project_seq FROM products WHERE id=?", (p["id"],)).fetchone()[0]
        key = f"{p['prefix']}-P{seq}"
        vals.update({"key": key, "product_id": p["id"], "created_at": now(), "updated_at": now()})
        cur = c.execute(f"INSERT INTO projects({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})",
                        tuple(vals.values()))
        _log(c, p["id"], "project", cur.lastrowid, key, actor, "created", f"Project {key} created: {name}")
        return _project(c, c.execute("SELECT * FROM projects WHERE id=?", (cur.lastrowid,)).fetchone())


def project_update(ref, actor: str = "owner", **fields) -> dict:
    vals = _project_values(fields)
    with tx() as c:
        r = _row(c, "projects", ref)
        if vals:
            vals["updated_at"] = now()
            c.execute(f"UPDATE projects SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?",
                      (*vals.values(), r["id"]))
            shown = {k: v for k, v in vals.items() if k not in ("updated_at", "description", "hypothesis")}
            text = ", ".join(f"{k.replace('_', ' ')} → {v}" for k, v in shown.items()) or "details edited"
            _log(c, r["product_id"], "project", r["id"], r["key"], actor, "updated", text)
        return _project(c, c.execute("SELECT * FROM projects WHERE id=?", (r["id"],)).fetchone())


def project_get(ref) -> dict:
    with connect() as c:
        return _project(c, _row(c, "projects", ref))


def projects(product_id: str | None = None) -> list[dict]:
    with connect() as c:
        q, a = "SELECT * FROM projects", ()
        if product_id:
            q, a = q + " WHERE product_id=?", (product_id,)
        return [_project(c, r) for r in c.execute(q + " ORDER BY product_id, id", a).fetchall()]


def metric_add(ref, value, date: str | None = None, note: str = "", source: str = "", actor: str = "") -> dict:
    v = _num(value, "value")
    if v is None:
        raise GtmError("value is required")
    d = _date(date, "date") or today()
    with tx() as c:
        r = _row(c, "projects", ref)
        cur = c.execute("INSERT INTO metrics(project_id,date,value,note,source,created_at) VALUES (?,?,?,?,?,?)",
                        (r["id"], d, v, note, source, now()))
        unit = f" {r['unit']}" if r["unit"] else ""
        _log(c, r["product_id"], "project", r["id"], r["key"], actor, "metric",
             f"{r['metric'] or 'metric'}: {v:g}{unit} ({d})" + (f" — {note}" if note else ""))
        return _metric(c.execute("SELECT * FROM metrics WHERE id=?", (cur.lastrowid,)).fetchone())


def metrics(ref) -> list[dict]:
    with connect() as c:
        r = _row(c, "projects", ref)
        return [_metric(m) for m in c.execute("SELECT * FROM metrics WHERE project_id=? ORDER BY date, id", (r["id"],))]


# ------------------------------------------------------------------ tasks

def _task_values(c, fields: dict, product_id: str) -> dict:
    out = {}
    for k, v in fields.items():
        if v is None:
            continue
        if k == "title":
            if not str(v).strip():
                raise GtmError("title can't be empty")
            out["title"] = str(v).strip()
        elif k == "description":
            out["description"] = str(v)
        elif k == "status":
            _check(v, TASK_STATUSES, "status")
            out["status"] = v
        elif k == "assignee":
            _check(v, ("agent", "owner"), "assignee")
            out["assignee"] = v
        elif k == "agent":
            v = str(v).strip().lower()
            if v and v not in AGENTS:
                raise GtmError(f"agent must be one of: {', '.join(AGENTS)} (or empty for any agent)")
            out["agent"] = v
        elif k == "priority":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise GtmError("priority must be 0–4")
            if not 0 <= v <= 4:
                raise GtmError("priority must be 0–4")
            out["priority"] = v
        elif k == "projectId":
            if v in ("", 0, "0", "none"):
                out["project_id"] = None
            else:
                pr = _row(c, "projects", v)
                if pr["product_id"] != product_id:
                    raise GtmError(f"project {pr['key']} belongs to another product")
                out["project_id"] = pr["id"]
        elif k == "dueDate":
            out["due_date"] = _date(v, "dueDate")
        elif k == "sort":
            out["sort"] = _num(v, "sort")
        elif k == "labels":
            labels = v if isinstance(v, list) else [x.strip() for x in str(v).split(",")]
            out["labels"] = json.dumps([str(x) for x in labels if str(x).strip()])
        elif k == "link":
            out["link"] = str(v)
    return out


def task_add(product_id: str, title: str, actor: str = "owner", **fields) -> dict:
    if not (title or "").strip():
        raise GtmError("title is required")
    with tx() as c:
        p = _need_product(c, product_id)
        given = {k: v for k, v in fields.items() if v is not None}
        vals = _task_values(c, {"status": "backlog", "assignee": "agent", **given, "title": title}, p["id"])
        if "sort" not in vals:
            top = c.execute("SELECT MIN(sort) FROM tasks WHERE product_id=? AND status=?",
                            (p["id"], vals["status"])).fetchone()[0]
            vals["sort"] = (top if top is not None else 1000.0) - 1000.0
        c.execute("UPDATE products SET task_seq=task_seq+1 WHERE id=?", (p["id"],))
        seq = c.execute("SELECT task_seq FROM products WHERE id=?", (p["id"],)).fetchone()[0]
        key = f"{p['prefix']}-{seq}"
        vals.update({"key": key, "product_id": p["id"], "created_by": actor, "created_at": now(), "updated_at": now()})
        if vals["status"] == "done":
            vals["completed_at"] = now()
        cur = c.execute(f"INSERT INTO tasks({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})",
                        tuple(vals.values()))
        _log(c, p["id"], "task", cur.lastrowid, key, actor, "created", f"{key} created: {vals['title']}")
        return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (cur.lastrowid,)).fetchone())


STATUS_LABEL = {"backlog": "Ideas", "todo": "To do", "in_progress": "In progress", "review": "Review",
                "owner": "Your move", "done": "Done", "canceled": "Canceled"}


def task_update(ref, actor: str = "owner", **fields) -> dict:
    with tx() as c:
        r = _row(c, "tasks", ref)
        vals = _task_values(c, fields, r["product_id"])
        vals = {k: v for k, v in vals.items() if r[k] != v}
        if vals:
            if "status" in vals:
                vals["completed_at"] = now() if vals["status"] == "done" else None
            vals["updated_at"] = now()
            c.execute(f"UPDATE tasks SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?", (*vals.values(), r["id"]))
            if "status" in vals:
                _log(c, r["product_id"], "task", r["id"], r["key"], actor, "status",
                     f"{r['key']} moved to {STATUS_LABEL[vals['status']]}")
            other = [k for k in vals if k not in ("status", "completed_at", "updated_at", "sort")]
            if other:
                _log(c, r["product_id"], "task", r["id"], r["key"], actor, "updated",
                     f"{r['key']} updated: {', '.join(k.replace('_id', '').replace('_', ' ') for k in other)}")
        return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (r["id"],)).fetchone())


def task_get(ref) -> dict:
    with connect() as c:
        return _task(c, _row(c, "tasks", ref))


def tasks(product_id: str | None = None, status: str | None = None, include_old_canceled: bool = False) -> list[dict]:
    with connect() as c:
        q, a = "SELECT * FROM tasks WHERE 1=1", []
        if product_id:
            q += " AND product_id=?"; a.append(product_id)
        if status:
            q += " AND status=?"; a.append(status)
        if not include_old_canceled:
            q += " AND NOT (status='canceled' AND updated_at < ?)"; a.append(days_ago(30))
        return [_task(c, r) for r in c.execute(q + " ORDER BY status, sort, id", a).fetchall()]


def task_review(ref, action: str, note: str = "") -> dict:
    _check(action, ("approve", "changes"), "action")
    if action == "changes" and not note.strip():
        raise GtmError("say what should change")
    with tx() as c:
        r = _row(c, "tasks", ref)
        if r["status"] != "review":
            raise GtmError(f"{r['key']} is not in review", 409)
        labels = [x for x in json.loads(r["labels"] or "[]") if x not in ("approved", "changes-requested")]
        labels.append("approved" if action == "approve" else "changes-requested")
        c.execute("UPDATE tasks SET status='todo', assignee='agent', labels=?, updated_at=? WHERE id=?",
                  (json.dumps(labels), now(), r["id"]))
        body = "Approved." + (f" {note.strip()}" if note.strip() else "") if action == "approve" \
            else f"Changes requested: {note.strip()}"
        c.execute("INSERT INTO comments(entity_type,entity_id,author,body,created_at) VALUES ('task',?,?,?,?)",
                  (r["id"], "owner", body, now()))
        _log(c, r["product_id"], "task", r["id"], r["key"], "owner", "review",
             f"{r['key']} {'approved' if action == 'approve' else 'sent back'}" + (f": {note.strip()}" if note.strip() else ""))
        return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (r["id"],)).fetchone())


def task_complete(ref, note: str = "", link: str = "", actor: str = "owner") -> dict:
    with tx() as c:
        r = _row(c, "tasks", ref)
        if r["status"] in ("done", "canceled"):
            raise GtmError(f"{r['key']} is already {r['status']}", 409)
        c.execute("UPDATE tasks SET status='done', completed_at=?, updated_at=?, link=CASE WHEN ?!='' THEN ? ELSE link END"
                  " WHERE id=?", (now(), now(), link.strip(), link.strip(), r["id"]))
        if note.strip() or link.strip():
            body = "Done." + (f" {note.strip()}" if note.strip() else "") + (f" Link: {link.strip()}" if link.strip() else "")
            c.execute("INSERT INTO comments(entity_type,entity_id,author,body,created_at) VALUES ('task',?,?,?,?)",
                      (r["id"], actor, body, now()))
        _log(c, r["product_id"], "task", r["id"], r["key"], actor, "done", f"{r['key']} done: {r['title']}")
        return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (r["id"],)).fetchone())


# ------------------------------------------------------------------ comments

def comment_add(entity_type: str, ref, body: str, author: str = "owner") -> dict:
    _check(entity_type, ENTITY_TYPES, "entityType")
    if not (body or "").strip():
        raise GtmError("comment is empty")
    with tx() as c:
        r = _row(c, entity_type + "s", ref)
        cur = c.execute("INSERT INTO comments(entity_type,entity_id,author,body,created_at) VALUES (?,?,?,?,?)",
                        (entity_type, r["id"], author or "owner", body.strip(), now()))
        _log(c, r["product_id"], entity_type, r["id"], r["key"], author, "comment",
             f"Comment on {r['key']}: {body.strip()[:140]}")
        return _comment(c.execute("SELECT * FROM comments WHERE id=?", (cur.lastrowid,)).fetchone())


def comments(entity_type: str, ref) -> list[dict]:
    _check(entity_type, ENTITY_TYPES, "entityType")
    with connect() as c:
        r = _row(c, entity_type + "s", ref)
        return [_comment(x) for x in c.execute(
            "SELECT * FROM comments WHERE entity_type=? AND entity_id=? ORDER BY id", (entity_type, r["id"]))]


# ------------------------------------------------------------------ decisions

DEFAULT_OPTIONS = [{"key": "yes", "label": "Yes, do it"}, {"key": "no", "label": "No"}]


def decision_add(product_id: str, title: str, body: str = "", options=None, reco: str = "", why: str = "",
                 effort: str = "", impact: str = "", project=None, task=None, expires_days: int = 7,
                 actor: str = "", auto: bool = False) -> dict:
    """auto=True is "start, then tell": the agents go with their own recommendation right away (the decision
    is born answered) and the owner gets a Stop button. Only for agent-only, free, reversible work."""
    if not (title or "").strip():
        raise GtmError("title is required")
    if auto and not reco:
        raise GtmError("--auto needs --reco: the option the agents start on")
    opts =[{"key": slug(k), "label": v.strip()} for k, v in (options or [])] or DEFAULT_OPTIONS
    if len({o["key"] for o in opts}) != len(opts):
        raise GtmError("option keys must be unique")
    if reco and reco not in {o["key"] for o in opts}:
        raise GtmError(f"reco '{reco}' is not one of the options")
    with tx() as c:
        _need_product(c, product_id, allow_all=True)
        pid = _row(c, "projects", project)["id"] if project else None
        tid = _row(c, "tasks", task)["id"] if task else None
        n = c.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] + 1
        key = f"D-{n:03d}"
        while c.execute("SELECT 1 FROM decisions WHERE key=?", (key,)).fetchone():
            n += 1
            key = f"D-{n:03d}"
        exp = (dt.date.today() + dt.timedelta(days=expires_days)).isoformat()
        if auto:
            _auto_room(c, product_id)
        cur = c.execute(
            "INSERT INTO decisions(key,product_id,project_id,task_id,title,body,options,reco,why,effort,impact,"
            "created_by,created_at,expires_on) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, product_id, pid, tid, title.strip(), body, json.dumps(opts), reco or "", why, effort, impact,
             actor, now(), exp))
        if auto:
            _auto_start(c, cur.lastrowid, key, product_id, reco, opts, title.strip(), actor)
        else:
            _log(c, product_id, "decision", cur.lastrowid, key, actor, "asked", f"{key} asked: {title.strip()}")
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (cur.lastrowid,)).fetchone())


AUTO_NOTE = "Started without you: agent-only, free and reversible. Press Stop on Home to undo it."


def _auto_room(c, product_id: str) -> None:
    n = c.execute("SELECT COUNT(*) FROM decisions WHERE product_id=? AND auto=1 AND created_at>=?",
                  (product_id, days_ago(7))).fetchone()[0]
    if n >= AUTO_PER_WEEK:
        raise GtmError(f"{product_id} already has {n} self-started things this week (max {AUTO_PER_WEEK}): "
                       "ask the owner instead (drop --auto), or put it in Ideas", 409)


def _auto_start(c, did, key: str, product_id: str, choice: str, opts: list, title: str, actor: str) -> None:
    label = next((o["label"] for o in opts if o["key"] == choice), choice)
    c.execute("UPDATE decisions SET auto=1, status='answered', answer_choice=?, answer_note=?, answered_at=? WHERE id=?",
              (choice, AUTO_NOTE, now(), did))
    _log(c, product_id, "decision", did, key, actor, "auto", f"{key} started without you: {title} → {label}")


def decision_auto(ref, choice: str = "", actor: str = "") -> dict:
    """Turn an open decision into a self-started one (the agents go with `choice`, default the recommendation)."""
    with tx() as c:
        r = _row(c, "decisions", ref)
        if r["status"] != "open":
            raise GtmError(f"{r['key']} is {r['status']}", 409)
        opts = json.loads(r["options"])
        choice = choice or r["reco"]
        if choice not in {o["key"] for o in opts}:
            raise GtmError(f"'{choice}' is not an option of {r['key']}")
        _auto_room(c, r["product_id"])
        _auto_start(c, r["id"], r["key"], r["product_id"], choice, opts, r["title"], actor)
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone())


def decision_stop(ref, note: str = "") -> dict:
    """The owner stops something the agents started on their own: its open tasks are canceled, and a comment
    asks the agents to undo what already went live."""
    with tx() as c:
        r = _row(c, "decisions", ref)
        if not r["auto"]:
            raise GtmError(f"{r['key']} wasn't started by the agents", 409)
        if r["stopped_at"]:
            raise GtmError(f"{r['key']} is already stopped", 409)
        tag = r["key"].lower()
        canceled = []
        for t in c.execute("SELECT * FROM tasks WHERE product_id=? AND assignee='agent'"
                           " AND status IN ('backlog','todo','in_progress')", (r["product_id"],)).fetchall():
            if tag in [x.lower() for x in json.loads(t["labels"] or "[]")]:
                c.execute("UPDATE tasks SET status='canceled', updated_at=? WHERE id=?", (now(), t["id"]))
                canceled.append(t["key"])
        c.execute("UPDATE decisions SET stopped_at=?, status='resolved', resolved_at=?, resolution=? WHERE id=?",
                  (now(), now(), "Stopped by owner" + (f": {note.strip()}" if note.strip() else ""), r["id"]))
        body = ("Stop this. Undo anything from it that already went live, and tell me here what you undid."
                + (f" {note.strip()}" if note.strip() else ""))
        c.execute("INSERT INTO comments(entity_type,entity_id,author,body,created_at) VALUES ('decision',?,?,?,?)",
                  (r["id"], "owner", body, now()))
        _log(c, r["product_id"], "decision", r["id"], r["key"], "owner", "stopped",
             f"{r['key']} stopped by you" + (f" ({', '.join(canceled)} canceled)" if canceled else ""))
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone())


def decision_answer(ref, choice: str, note: str = "") -> dict:
    with tx() as c:
        r = _row(c, "decisions", ref)
        if r["status"] not in ("open", "answered"):
            raise GtmError(f"{r['key']} is {r['status']}", 409)
        if choice not in {o["key"] for o in json.loads(r["options"])}:
            raise GtmError(f"'{choice}' is not an option of {r['key']}")
        closes = choice in ("no", "skip", "not-now")
        c.execute("UPDATE decisions SET answer_choice=?, answer_note=?, answered_at=?, status=?, resolved_at=?,"
                  " resolution=? WHERE id=?",
                  (choice, note.strip(), now(), "resolved" if closes else "answered", now() if closes else None,
                   "Declined by owner" if closes else "", r["id"]))
        label = next(o["label"] for o in json.loads(r["options"]) if o["key"] == choice)
        _log(c, r["product_id"], "decision", r["id"], r["key"], "owner", "answered",
             f"{r['key']} answered: {label}" + (f" — {note.strip()}" if note.strip() else ""))
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone())


def decision_reopen(ref, actor: str = "owner", days: int = 7) -> dict:
    """Put a decision back in the inbox: clears the answer and resets the expiry."""
    with tx() as c:
        r = _row(c, "decisions", ref)
        if r["status"] == "open":
            raise GtmError(f"{r['key']} is already open", 409)
        exp = (dt.date.today() + dt.timedelta(days=days)).isoformat()
        c.execute("UPDATE decisions SET status='open', answer_choice=NULL, answer_note='', answered_at=NULL,"
                  " resolution='', resolved_at=NULL, expires_on=? WHERE id=?", (exp, r["id"]))
        _log(c, r["product_id"], "decision", r["id"], r["key"], actor, "reopened", f"{r['key']} reopened")
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone())


def decision_resolve(ref, resolution: str = "", actor: str = "") -> dict:
    with tx() as c:
        r = _row(c, "decisions", ref)
        if r["status"] == "resolved":
            raise GtmError(f"{r['key']} is already resolved", 409)
        c.execute("UPDATE decisions SET status='resolved', resolved_at=?, resolution=? WHERE id=?",
                  (now(), resolution, r["id"]))
        _log(c, r["product_id"], "decision", r["id"], r["key"], actor, "resolved",
             f"{r['key']} resolved" + (f": {resolution}" if resolution else ""))
        return _decision(c.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone())


def decisions(status: str | None = None, product_id: str | None = None) -> list[dict]:
    with tx() as c:  # tx so expiry is applied
        q, a = "SELECT * FROM decisions WHERE 1=1", []
        if status:
            q += " AND status=?"; a.append(status)
        if product_id:
            q += " AND product_id=?"; a.append(product_id)
        return [_decision(r) for r in c.execute(q + " ORDER BY id", a).fetchall()]


def decision_get(ref) -> dict:
    with connect() as c:
        return _decision(_row(c, "decisions", ref))


# ------------------------------------------------------------------ reports, activity, runs

def report_add(product_id: str, kind: str, body: str, title: str = "", actor: str = "") -> dict:
    _check(kind, REPORT_KINDS, "kind")
    if not body.strip():
        raise GtmError("empty report")
    title = title or next((l.strip("# ").strip() for l in body.splitlines() if l.strip()), kind)
    with tx() as c:
        _need_product(c, product_id, allow_all=True)
        cur = c.execute("INSERT INTO reports(product_id,kind,title,body,created_at) VALUES (?,?,?,?,?)",
                        (product_id, kind, title, body, now()))
        _log(c, product_id, "report", cur.lastrowid, f"{kind} brief", actor, "report", f"{kind.title()} brief: {title}")
        return _report(c.execute("SELECT * FROM reports WHERE id=?", (cur.lastrowid,)).fetchone())


def report_read(rid) -> dict:
    with tx() as c:
        r = _row(c, "reports", rid)
        c.execute("UPDATE reports SET read_at=COALESCE(read_at, ?) WHERE id=?", (now(), r["id"]))
        return _report(c.execute("SELECT * FROM reports WHERE id=?", (r["id"],)).fetchone())


def log(product_id: str, text: str, actor: str = "", action: str = "note", entity=None) -> dict:
    with tx() as c:
        _need_product(c, product_id, allow_all=True)
        etype, eid, ekey = "", None, ""
        if entity:
            for table, t in (("tasks", "task"), ("projects", "project"), ("decisions", "decision")):
                with contextlib.suppress(GtmError):
                    r = _row(c, table, entity)
                    etype, eid, ekey = t, r["id"], r["key"]
                    break
            else:
                raise GtmError(f"no task, project or decision {entity}", 404)
        _log(c, product_id, etype, eid, ekey, actor, action, text)
        return {"ok": True}


def activity(limit: int = 100, entity_type: str | None = None, entity_id=None, product_id: str | None = None):
    with connect() as c:
        q, a = "SELECT * FROM activity WHERE 1=1", []
        if entity_type and entity_id is not None:
            r = _row(c, entity_type + "s", entity_id)
            q += " AND entity_type=? AND entity_id=?"; a += [entity_type, r["id"]]
        if product_id:
            q += " AND (product_id=? OR product_id='all')"; a.append(product_id)
        q += " ORDER BY id DESC LIMIT ?"; a.append(max(1, min(int(limit), 1000)))
        return [_activity(r) for r in c.execute(q, a)]


def run_start(job: str, agent: str = "", thread: str = "", task: str = "", actor: str = "", model: str = "") -> dict:
    """Record a run. Inside a T3 thread MonkeyGTM started, this returns the run made at launch."""
    agent = (agent or "").lower()
    if agent and agent not in AGENTS:
        agent = ""
    with tx() as c:
        if thread:
            r = c.execute("SELECT * FROM runs WHERE thread=? AND status='running' ORDER BY id DESC LIMIT 1",
                          (thread,)).fetchone()
            if r:  # launched by MonkeyGTM: the agent picks up its own run
                if agent and agent != r["agent"]:
                    c.execute("UPDATE runs SET agent=? WHERE id=?", (agent, r["id"]))
                return _run(c.execute("SELECT * FROM runs WHERE id=?", (r["id"],)).fetchone())
        cur = c.execute("INSERT INTO runs(job,status,started_at,agent,thread,task,actor,model) VALUES (?,?,?,?,?,?,?,?)",
                        (job, "running", now(), agent, thread or "", task or "", actor or "", model or ""))
        return _run(c.execute("SELECT * FROM runs WHERE id=?", (cur.lastrowid,)).fetchone())


def run_thread_update(rid, state: str | None = None, url: str | None = None, reply: str | None = None) -> None:
    sets, args = [], []
    for col, v in (("thread_state", state), ("thread_url", url), ("reply", reply)):
        if v is not None:
            sets.append(f"{col}=?"); args.append(v[:8000])
    if sets:
        with tx() as c:
            c.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", (*args, int(rid)))


def runs_following(since: str) -> list[dict]:
    """Runs whose T3 thread hasn't ended yet (or hasn't been seen ending)."""
    with connect() as c:
        return [_run(r) for r in c.execute(
            "SELECT * FROM runs WHERE thread<>'' AND thread_state NOT IN "
            "('completed','failed','interrupted','cancelled','rolled_back') AND started_at>=? ORDER BY id", (since,))]


def run_finish(rid, status: str = "ok", summary: str = "") -> dict:
    _check(status, ("ok", "failed"), "status")
    with tx() as c:
        r = _row(c, "runs", rid)
        if r["status"] != "running" and (r["summary"] or "").startswith("Stopped by you"):
            return _run(r)  # the owner stopped it: keep that, whatever the agent says after
        c.execute("UPDATE runs SET status=?, finished_at=?, summary=? WHERE id=?", (status, now(), summary, r["id"]))
        _log(c, "all", "run", r["id"], f"{r['job']} run", r["job"], "run",
             f"{r['job']} run {'finished' if status == 'ok' else 'failed'}" + (f": {summary}" if summary else ""))
        return _run(c.execute("SELECT * FROM runs WHERE id=?", (r["id"],)).fetchone())


def run_get(rid) -> dict:
    with connect() as c:
        return _run(_row(c, "runs", rid))


def runs(limit: int = 30) -> list[dict]:
    with connect() as c:
        return [_run(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]


# ------------------------------------------------------------------ agent queue & bootstrap

def queue() -> dict:
    """What agents must act on next."""
    with tx() as c:
        answered = [_decision(r) for r in c.execute("SELECT * FROM decisions WHERE status='answered' ORDER BY id")]
        todo = [_task(c, r) for r in c.execute(
            "SELECT t.* FROM tasks t JOIN products p ON p.id=t.product_id"
            " WHERE t.status='todo' AND t.assignee='agent' AND p.status='active' ORDER BY t.priority=0, t.priority, t.sort")]
        # Entities whose newest comment is from the owner (an unanswered message to agents).
        mentions = []
        for r in c.execute("""SELECT entity_type, entity_id, MAX(id) mid FROM comments GROUP BY entity_type, entity_id"""):
            last = c.execute("SELECT * FROM comments WHERE id=?", (r["mid"],)).fetchone()
            if last["author"] == "owner":
                ent = c.execute(f"SELECT key, title FROM {r['entity_type']}s WHERE id=?", (r["entity_id"],)).fetchone() \
                    if r["entity_type"] in ("task", "decision") else \
                    c.execute("SELECT key, name AS title FROM projects WHERE id=?", (r["entity_id"],)).fetchone()
                if ent:
                    mentions.append({"entityType": r["entity_type"], "key": ent["key"], "title": ent["title"],
                                     "comment": _comment(last)})
        last_reply = c.execute("SELECT MAX(id) FROM messages WHERE author<>'owner'").fetchone()[0] or 0
        chat = [{"id": r["id"], "body": r["body"], "createdAt": r["created_at"]} for r in c.execute(
            "SELECT * FROM messages WHERE author='owner' AND id>? ORDER BY id", (last_reply,))]
        return {"chat": chat, "answeredDecisions": answered, "todoTasks": todo, "ownerComments": mentions}


def bootstrap() -> dict:
    cutoff = days_ago(30)
    with tx() as c:
        prods = [_product(r) for r in c.execute("SELECT * FROM products ORDER BY status, name")]
        projs = [_project(c, r) for r in c.execute("SELECT * FROM projects ORDER BY product_id, id").fetchall()]
        tsk = [_task(c, r) for r in c.execute(
            "SELECT * FROM tasks WHERE NOT (status='canceled' AND updated_at < ?) ORDER BY status, sort, id",
            (cutoff,)).fetchall()]
        dec = [_decision(r) for r in c.execute(
            "SELECT * FROM decisions WHERE status IN ('open','answered') OR COALESCE(resolved_at, created_at) >= ?"
            " ORDER BY id", (cutoff,))]
        reps = [_report(r) for r in c.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 30")]
        rns = [_run(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 30")]
    counts = {
        "decisions": sum(d["status"] == "open" for d in dec),
        "reviews": sum(t["status"] == "review" for t in tsk),
        "ownerTasks": sum(t["status"] == "owner" for t in tsk),
        "unreadReports": sum(r["readAt"] is None for r in reps),
    }
    counts["inbox"] = counts["decisions"] + counts["reviews"] + counts["ownerTasks"]  # briefs are reading, not a to-do
    return {"products": prods, "projects": projs, "tasks": tsk, "decisions": dec, "reports": reps, "runs": rns,
            "counts": counts, "now": now()}
