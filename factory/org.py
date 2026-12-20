"""The org chart: Factory's own agents — who each one is, who it reports to, what it did when.

The registry below is code: the agents the factory itself runs, with their jobs, schedules,
reads and commands. Nothing instance-specific lives here (a store's shop manager, product
names): an instance adds its own agents with config `org.extra` (a JSON list of agents with
the same fields, set with `factory config set org.extra ... --as-json`).

`org_data(now, warnings)` builds the Org chart view's data: the registry plus the config
extras, the last 24 h of event-log actions each mapped to the agent that did them, and each
agent's status — ok, late (no action in the window its schedule implies) or failing (its last
run errored: the supervisor's heartbeat, a state file's last history entry, or a failed
delivery event). An event log that cannot be read adds a warning and sets the error state
instead of breaking the build: the page shows the roles without the activity.
"""
import os
import re
from datetime import datetime, timedelta, timezone

from . import config, release, store, supervisor, t3
from .store import FactoryError

WINDOW = timedelta(hours=24)
GRACE = timedelta(minutes=30)  # a daily job may still be running right after its scheduled time
FUTURE = timedelta(minutes=5)  # clock skew: an event slightly ahead of now still counts
EVERY_SLACK = 2  # an every-N-min job is late once nothing happened for 2x N minutes

# Agents whose every scheduled run leaves an event (`factory <cmd>` writes state, so `cli`
# events exist even on a no-op run). The other scheduled jobs run quietly when there is
# nothing to do (relay, autopilot, chatscan) or are not factory commands at all (build,
# watchdog): only their job heartbeat (config `supervisor.jobs`, the log mtime) can show
# those late, so a quiet day never paints them red.
TICK = frozenset({"triage", "fixrun", "sweep", "support", "digest", "suggest-digest", "merges", "release"})

# (command words) -> agent id, first match wins ("fixlane triage" before "fixlane")
CLI_AGENT = (
    (("fixlane", "triage"), "triage"),
    (("fixlane",), "fixrun"),
    (("supervise",), "supervisor"),
    (("pm",), "pm"),
    (("release",), "release"),
    (("autopilot",), "autopilot"),
    (("merges",), "merges"),
    (("comms",), "comms"),
    (("sweep",), "sweep"),
    (("support", "outputs"), None),  # the weekly outputs: not the sweep's run
    (("support",), "support"),
    (("digest",), "digest"),
    (("suggestions", "digest"), "suggest-digest"),
    (("chatscan",), "chatscan"),
    (("relay",), "relay"),
    (("growth",), "growth"),
)

# state files whose newest history entry says whether the agent's last run errored
LAST_RUN_ERROR_REL = {"digest": "digest.json", "support": "support.json", "sweep": "sweep.json"}

OWNER_ITEM = re.compile(r"^[ad]\d")
HHMM = re.compile(r"^\d{1,2}:\d{2}$")

SESSION_ROLES = ("prototyper", "builder", "reviewer", "simplifier", "triage-session")
LIVE_STATES = frozenset({"running", "waiting", "stalled", "quota"})
FINISHED_STATES = frozenset({"done", "failed"})

REGISTRY = [
    {"id": "owner", "name": "You (owner)", "ini": "ME", "reports": None,
     "job": "Decides gates: merges, prod, money, secrets, priorities. Everything else is the agents' job.",
     "when": "Answers the inbox", "reads": ["Inbox items", "Dashboard"],
     "writes": ["Answers (a / b / note)"], "cli": "factory answers"},
    # leads
    {"id": "supervisor", "name": "Supervisor", "ini": "SV", "reports": "owner", "lead": True,
     "job": "Every 30 min, compares each project's plan and self-reported health with the facts (PRs, CI, "
            "releases, agent threads). Opens a finding when they disagree, sends the right agent, relaunches "
            "a dead agent once, and asks you only when that fails.",
     "when": "Every 30 min", "every": 30,
     "reads": ["Plans and updates", "GitHub PRs and CI", "T3 agent threads", "Release state"],
     "writes": ["Findings", "Messages to agents", "Escalations to your inbox (max 2/day per finding)"],
     "cli": "factory supervise", "watchesAll": True},
    {"id": "pm", "name": "Product manager", "ini": "PM", "reports": "owner", "lead": True,
     "job": "Reads what slipped across every project (stuck reviews, quiet plans, missed dates) and sends "
            "an agent to unstick it. Files one inbox item when it needs your call.",
     "when": "On supervisor findings + daily",
     "reads": ["Project plans", "Supervisor drift findings"],
     "writes": ["Unstick messages to agents", "PM inbox items"], "cli": "factory pm"},
    {"id": "release", "name": "Release manager", "ini": "RM", "reports": "owner", "lead": True,
     "job": "Each weekday, decides per product whether to cut a release, reviews its risk, merges, deploys, "
            "watches health and rolls back on its own for live products.",
     "when": "Weekdays 07:30, 11:00, 12:00 and 14:00", "at": ["07:30", "11:00", "12:00", "14:00"], "days": "1-5",
     "reads": ["develop / main", "CI", "Release plan"], "writes": ["Release PRs", "Deploys", "Release reports"],
     "cli": "factory release plan"},
    {"id": "plumbing", "name": "Plumbing", "ini": "PL", "reports": "owner", "lead": True, "group": True,
     "job": "Small scheduled jobs that move messages and keep the page and server alive. No decisions.",
     "when": "Every 5 to 15 min", "reads": [], "writes": [], "cli": "crontab"},
    # under the PM
    {"id": "dispatcher", "name": "Dispatcher", "ini": "DP", "reports": "pm",
     "job": "One T3 thread that launches every agent session the factory asks for, on the account with "
            "quota left, and checks it 1 min after launch.",
     "when": "On request", "reads": ["Launch requests"], "writes": ["New T3 agent threads"],
     "cli": "factory relay"},
    {"id": "prototyper", "name": "Prototyper", "ini": "PT", "reports": "dispatcher", "multi": True,
     "job": "Builds a clickable HTML prototype before product code is written, then stops for the owner's validation.",
     "when": "While a session runs", "reads": ["Feature idea", "Product repo"],
     "writes": ["HTML prototype", "Validation ask"], "cli": "factory proto add",
     "skills": ["factory-policies"]},
    {"id": "builder", "name": "Builder", "ini": "BD", "reports": "dispatcher", "multi": True,
     "job": "Implements one filled brief in its own worktree and returns a patch or opens a PR. "
            "Sessions whose name names no other role, and every session's asks and updates, count here.",
     "when": "While a session runs", "reads": ["Filled brief", "Repo worktree"],
     "writes": ["Patch / PR", "Updates", "Asks"], "cli": "factory update / factory ask",
     "skills": ["factory-policies"]},
    {"id": "reviewer", "name": "Reviewer", "ini": "RV", "reports": "dispatcher", "multi": True,
     "job": "Reviews one PR head from one angle, read-only, and posts review status or findings.",
     "when": "While a session runs", "reads": ["PR diff", "Repo (read-only)"],
     "writes": ["Review status", "Findings"], "cli": "factory update / factory ask",
     "skills": ["factory-policies"]},
    {"id": "simplifier", "name": "Simplifier", "ini": "SM", "reports": "dispatcher", "multi": True,
     "job": "Behaviour-preserving cleanup of a PR diff before review, read-only.",
     "when": "While a session runs", "reads": ["PR diff", "Repo (read-only)"],
     "writes": ["Cleanup notes", "Review handoff"], "cli": "factory update",
     "skills": ["factory-policies"]},
    {"id": "triage-session", "name": "Triage session", "ini": "TS", "reports": "dispatcher", "multi": True,
     "job": "The session the fix-lane triage job asks the dispatcher to launch: it reads the waiting intake "
            "issues, promotes the ones whose cause it found, and rejects the rest with a reason.",
     "when": "While a session runs", "reads": ["Intake item", "Repo"],
     "writes": ["Fix brief", "Rejection reason"], "cli": "factory update / factory ask",
     "skills": ["factory-policies", "intake"]},
    {"id": "projects", "name": "Project agents", "ini": "PA", "reports": "dispatcher", "multi": True,
     "job": "Long-running sessions that own one project from start to finish.",
     "when": "While a session runs", "reads": ["Their project's plan"], "writes": ["Updates", "Asks"],
     "cli": "factory update"},
    {"id": "triage", "name": "Fix lane: triage", "ini": "FT", "reports": "pm",
     "job": "Each morning, turns new intake issues into filled fix briefs, or rejects them with a reason. "
            "Labels the good ones 'factory'.",
     "when": "Daily 06:00", "at": ["06:00"], "reads": ["Intake issues"],
     "writes": ["Fix briefs", "factory label"], "cli": "factory fixlane triage"},
    {"id": "fixrun", "name": "Fix lane: build", "ini": "FB", "reports": "pm", "log": "fixlane.log",
     "job": "Starts a builder for each labelled issue, then collects results every 15 min: opens the PR, or "
            "marks the task stuck / failed.",
     "when": "Daily 07:00, collect every 15 min", "at": ["07:00"], "reads": ["Labelled issues"],
     "writes": ["Fix PRs", "stuck label"], "cli": "factory fixlane run"},
    {"id": "autopilot", "name": "Autopilot", "ini": "AP", "reports": "pm", "every": 30, "log": "autopilot.log",
     "job": "Every 30 min, nudges the session of each opted-in project that went quiet, or when its CI "
            "finishes or a PR merges.",
     "when": "Every 30 min", "reads": ["Opted-in projects", "PR / CI events"], "writes": ["Nudge messages"],
     "cli": "factory autopilot run"},
    {"id": "growth", "name": "Growth", "ini": "GR", "reports": "pm",
     "job": "Reads product metrics and ranks experiment ideas per product. Asks you which to run.",
     "when": "Weekly", "reads": ["Product metrics"], "writes": ["Ranked ideas", "Growth asks"],
     "cli": "factory growth"},
    # intake (under the PM)
    {"id": "sweep", "name": "Prod error sweep", "ini": "PS", "reports": "pm", "grp": "Intake",
     "at": ["07:00"], "log": "sweep.log",
     "job": "Files new production errors (Sentry) as intake issues, at most N a day.",
     "when": "Daily 07:00", "reads": ["Sentry"], "writes": ["Intake issues"], "cli": "factory sweep run"},
    {"id": "support", "name": "Support sweep", "ini": "SS", "reports": "pm", "grp": "Intake",
     "at": ["07:30"], "log": "support.log",
     "job": "Groups support chats into bug clusters and files them as intake issues.",
     "when": "Daily 07:30", "reads": ["Support chats"], "writes": ["Intake issues"],
     "cli": "factory support sweep"},
    {"id": "digest", "name": "Support digest", "ini": "SD", "reports": "pm", "grp": "Intake",
     "at": ["18:00"], "log": "digest.log",
     "job": "Each evening, summarises the top customer asks from support into one digest.",
     "when": "Daily 18:00", "reads": ["Support chats", "LLM proxy"], "writes": ["Digest"],
     "cli": "factory digest run"},
    {"id": "suggest-digest", "name": "Suggestions digest", "ini": "SG", "reports": "pm", "grp": "Intake",
     "at": ["18:30"], "log": "suggest-digest.log",
     "job": "Each evening, groups new office suggestions, notes roadmap fit and posts one digest.",
     "when": "Daily 18:30", "reads": ["Suggestions", "First look"], "writes": ["Digest"],
     "cli": "factory suggestions digest"},
    {"id": "chatscan", "name": "Chat scan", "ini": "CS", "reports": "pm", "grp": "Intake",
     "every": 15, "log": "chatscan.log",
     "job": "Every 15 min, finds agent sessions that ended on a question in chat and puts that question in "
            "your inbox.",
     "when": "Every 15 min", "reads": ["T3 sessions"], "writes": ["Inbox items"], "cli": "factory chatscan"},
    # under the release manager
    {"id": "merges", "name": "Merge batch", "ini": "MB", "reports": "release", "at": ["08:30"], "days": "1-5",
     "job": "Each weekday 08:30, lists every review-clean PR the release manager does not merge, in one "
            "inbox item. One answer merges them all.",
     "when": "Weekdays 08:30 (ships with next release)", "reads": ["Open PRs", "factory/review status"],
     "writes": ["One merge item", "Merges"], "cli": "factory merges ask"},
    {"id": "comms", "name": "Release comms", "ini": "RC", "reports": "release",
     "job": "Writes the release notes and announcements after a release ships.",
     "when": "After each release", "reads": ["Release PRs"], "writes": ["Notes", "Announcements"],
     "cli": "factory comms"},
    # plumbing
    {"id": "relay", "name": "Relay", "ini": "RL", "reports": "plumbing", "every": 5, "log": "relay.log",
     "job": "Every 5 min, delivers your inbox answers to the agent session that asked.",
     "when": "Every 5 min", "reads": ["Answers"], "writes": ["Messages to sessions"],
     "cli": "factory relay retry"},
    {"id": "build", "name": "Page build", "ini": "PB", "reports": "plumbing", "every": 10, "log": "build.log",
     "quiet": True,
     "job": "Every 10 min, rebuilds this dashboard from the factory state.",
     "when": "Every 10 min", "reads": ["Factory state"], "writes": ["The dashboard page"],
     "cli": "factory build"},
    {"id": "watchdog", "name": "Watchdog", "ini": "WD", "reports": "plumbing", "every": 5,
     "log": "watchdog.log", "quiet": True,
     "job": "Every 5 min, restarts the dashboard server if it stopped.",
     "when": "Every 5 min", "reads": ["Server port"], "writes": ["Restarts"], "cli": "deploy/watchdog.sh"},
]


_ts = t3.utc_ts


# ---------- config extras ----------

def _extra_agents(warnings):
    """Agents this instance adds (a shop manager, a product's own agent): config `org.extra`."""
    try:
        raw = config.get("org.extra", [])
    except FactoryError as e:
        warnings.append(f"org.extra: {e}")
        return []
    if raw is None:
        return []
    if not isinstance(raw, list):
        warnings.append("org.extra: not a JSON list of agents, ignored (factory config set org.extra ... --as-json)")
        return []
    out = []
    for i, a in enumerate(raw):
        if not (isinstance(a, dict) and isinstance(a.get("id"), str) and store.ID.match(a["id"])
                and isinstance(a.get("name"), str) and a["name"].strip()):
            warnings.append(f"org.extra: entry {i} needs an id (a-z, 0-9, '-') and a name, ignored")
            continue
        if any(x["id"] == a["id"] for x in REGISTRY) or any(x["id"] == a["id"] for x in out):
            warnings.append(f"org.extra: duplicate id {a['id']!r}, ignored")
            continue
        log = a.get("log")
        out.append({
            "id": a["id"], "name": a["name"], "ini": str(a.get("ini") or a["id"][:2].upper())[:3],
            "reports": a.get("reports") if isinstance(a.get("reports"), str) else "", "lead": bool(a.get("lead")), "group": bool(a.get("group")),
            "grp": a.get("grp") if isinstance(a.get("grp"), str) else None,
            "job": str(a.get("job") or ""), "when": str(a.get("when") or ""),
            "every": a["every"] if type(a.get("every")) is int and 1 <= a["every"] <= 10080 else None,
            "at": [x for x in a.get("at") or [] if isinstance(x, str) and HHMM.match(x)] or None,
            "days": a.get("days") if a.get("days") == "1-5" else None,
            "log": log if isinstance(log, str) and log and os.path.basename(log) == log else None,
            "reads": [str(r) for r in a.get("reads") or [] if isinstance(r, str)],
            "writes": [str(r) for r in a.get("writes") or [] if isinstance(r, str)],
            "cli": str(a.get("cli") or ""), "quiet": bool(a.get("quiet")), "multi": bool(a.get("multi")),
            "skills": [str(s) for s in a.get("skills") or [] if isinstance(s, str)],
        })
    return out


# ---------- session attribution ----------

_BRANCH_NAME = re.compile(r"^[\w.-]+/(?:feat|fix|refactor|chore|docs|perf|test|run)/(?P<name>\S+)$")
_PROTO_WORD = re.compile(r"(?<![a-z])proto(?:type)?(?![a-z])")
_FIX_WORD = re.compile(r"(?<![a-z])fix(?:es|ing)?(?![a-z])")
_REVIEW_WORDS = re.compile(
    r"(?<![a-z])(?:review(?:ers?|s)?|lens|(?<!release[-_ ])(?<!deploy[-_ ])verif(?:y|ies|iers?|ication)|audit"
    r"|coupling|spec compliance)(?![a-z])|adversarial|prd-verify"
)
# the titles `factory pm send-agent` gives builder threads, whatever the project slug says
_ROLE_LABEL = re.compile(r"(simplif\w*|review\w*|audit\w*|triage|proto\w*|verif\w*)\s*:")
_FACTORY_BUILD = re.compile(r"next unit on |get .+ back on track|unstick ")
# a title that starts (after an optional "C3:" label) with a build verb is a builder, whatever it names
_BUILD_START = re.compile(
    r"(?:(?!simplif|review|audit|triage|proto|verif)[\w.-]+:\s*)?(?:build(?:s|ing)?|built|implement(?:s|ed|ing)?|add(?:s|ed|ing)?|creat(?:e|es|ed|ing)"
    r"|wir(?:e|es|ed|ing)|refactor(?:s|ed|ing)?|address(?:es|ed|ing)?)(?![a-z-])")


def _role_of_branch(name):
    """The role a `{project}/{kind}/{name}` branch or branch-shaped title names, or None
    when the text is not branch-shaped. Branches are named after the work, so only a
    prototype or an intake-triage branch is not a build."""
    m = _BRANCH_NAME.match(name.strip())
    if not m:
        return None
    n = m.group("name")
    if _PROTO_WORD.search(n):
        return "prototyper"
    if n.startswith("intake-triage"):
        return "triage-session"
    return "builder"


def session_role(session):
    """The session role id (one of SESSION_ROLES) for one agent session row.

    The role is a guess from names; the page says so. The title decides first:
    a branch-shaped title (`proj/feat/x`) goes by its branch rule; a title starting with a
    build verb (build, implement, add, create, wire, refactor, address; after an optional "C3:" label)
    is a builder; a fix word before any review word, or "review fixes", is a builder;
    then `simplif` -> simplifier, a review word (review/reviewer/reviews, lens,
    verify/verification, audit, coupling, spec compliance, adversarial, prd-verify) ->
    reviewer, `proto`/`prototype` -> prototyper, `triage` -> triage session. A title
    that names no role falls back to the session's branch, then to builder.
    """
    if not isinstance(session, dict):
        return "builder"
    title = (str(session.get("task") or "").strip() or str(session.get("title") or "").strip()).lower()
    if (r := _role_of_branch(title)) is not None:
        return r
    if (m := _ROLE_LABEL.match(title)):  # "Simplify: fix x", "Triage: build failure": the label names the role
        w = m.group(1)
        return ("simplifier" if w.startswith("simplif") else "prototyper" if w.startswith("proto")
                else "triage-session" if w == "triage" else "reviewer")
    if _FACTORY_BUILD.match(title):  # a project slug in the title is not a role: the branch decides
        return _role_of_branch(str(session.get("branch") or "").lower()) or "builder"
    if _BUILD_START.match(title):  # "Build prototype x", "Add audit log viewer", "Address review comments"
        return "builder"
    fix, rev = _FIX_WORD.search(title), _REVIEW_WORDS.search(title)
    # the first word wins ("Fix PR review comments" builds, "Review of fix PR 12" reviews);
    # "review ... fixes" (e.g. "review round 1 fixes", "review-fixes") is fixing what a review
    # found, unless it names a PR ("Review of fix PR 12", "Adversarial review of PR 12 fixes")
    review_fix = re.search(r"\breview\b(.*)\bfix(?:es|ing)?(?![a-z])", title)
    names_pr = bool(
        review_fix and (
            re.search(r"(?<![a-z])pr(?![a-z])|#\d", review_fix.group(1))
            or re.match(r"\s+(?:pr(?![a-z])|#\d)", title[review_fix.end():])
        )
    )
    if fix and (not rev or fix.start() < rev.start() or (review_fix and not names_pr)):
        return "builder"
    if "simplif" in title:
        return "simplifier"
    if rev:
        return "reviewer"
    if _PROTO_WORD.search(title):
        return "prototyper"
    if re.search(r"(?<![a-z])triage(?![a-z])", title):
        return "triage-session"
    return _role_of_branch(str(session.get("branch") or "").lower()) or "builder"


def _session_stats(sessions, now, agents_down=None):
    """{role_id: ({"live", "last24h"}, failRate)} from already-loaded agent session rows."""
    rows = [s for s in sessions or [] if isinstance(s, dict)]
    if agents_down or (rows and all(s.get("state") == "unknown" for s in rows)):  # T3 was not read: claim no counts
        return {r: (None, None) for r in SESSION_ROLES}
    counts = {r: [0, 0, 0] for r in SESSION_ROLES}  # [live, finished in 24 h, failed in 24 h]
    for s in rows:
        st = s.get("state")
        dt = _ts(s.get("since"))
        in_24h = dt is not None and now - WINDOW <= dt <= now + FUTURE
        c = counts[session_role(s)]
        if st in LIVE_STATES:
            c[0] += 1
        elif st in FINISHED_STATES and in_24h:
            c[1] += 1
            c[2] += st == "failed"
    return {r: ({"live": live, "last24h": live + fin}, round(failed / fin, 4) if fin else None)
            for r, (live, fin, failed) in counts.items()}


# ---------- event mapping ----------

def _cli_agent(cmd):
    """The agent that owns a `cli` event's command, or None (the owner's and the sessions'
    commands — update, ask, answers, project, plan — have no single agent behind them)."""
    parts = (cmd or "").split()
    for prefix, agent in CLI_AGENT:
        if parts[:len(prefix)] == list(prefix):
            return agent
    return None


def _map_event(e, role_by_thread=None, role_by_hc=None):
    """[{agent, kind, text, project, handle}]: one row per action, usually 0 or 1; a delivered
    owner answer is 2 (the relay delivered it, and you answered it)."""
    typ = e.get("type")
    if typ == "cli" and (e.get("cmd") or "").split()[:1] in (["ask"], ["update"]):
        # an agent session asking the owner, or posting a project update (the sessions' own commands)
        ask = e["cmd"].split()[0] == "ask"
        return [{"agent": "builder", "kind": "ask" if ask else "update",
                 "text": f"{'Asked you' if ask else 'Update'} on {e.get('project') or 'a project'}", "project": e.get("project")}]
    if typ == "cli":
        agent = _cli_agent(e.get("cmd"))
        return [{"agent": agent, "kind": "run", "text": f"factory {e.get('cmd') or ''}".rstrip(),
                 "project": e.get("project")}] if agent else []
    if typ == "agent.status":
        hc = e.get("hc")
        tid = e.get("thread")
        agent = ((role_by_thread or {}).get(tid) or (role_by_hc or {}).get(hc) or "builder")
        return [{"agent": agent, "kind": "update", "handle": hc,
                 "text": f"{hc} {e.get('old')} → {e.get('new')}", "project": e.get("project")}]
    if typ == "relay.delivered":
        item = e.get("item")
        out = [{"agent": "relay", "kind": "deliver", "text": str(item or "")}]
        if isinstance(item, str) and OWNER_ITEM.match(item) and not e.get("pm"):  # "pm": a project PM answered
            out.append({"agent": "owner", "kind": "answered", "text": f"Answered {item}"})
        return out
    if typ == "relay.failed":
        return [{"agent": "relay", "kind": "relay.failed", "text": str(e.get("error") or e.get("item") or "")}]
    if typ == "relay.undelivered":
        return [{"agent": "relay", "kind": "relay.undelivered", "text": str(e.get("error") or e.get("item") or "")}]
    if typ == "relay.stale":
        return [{"agent": "relay", "kind": "relay.stale",
                 "text": f"answer {e.get('item')} went stale before delivery"}]
    if typ == "nudge":
        return [{"agent": "autopilot", "kind": "nudge", "text": str(e.get("result") or ""),
                 "project": e.get("project")}]
    if typ in ("finding.opened", "finding.resolved", "finding.escalated"):
        return [{"agent": "supervisor", "kind": typ, "text": str(e.get("signature") or ""),
                 "project": e.get("project")}]
    return []


# ---------- status ----------

def _jobs_config():
    """config `supervisor.jobs` as {log name: max age minutes}, or {} when unset or invalid."""
    try:
        jobs = config.get("supervisor.jobs")
    except FactoryError:
        return {}
    if not isinstance(jobs, dict):
        return {}
    return {k: v for k, v in jobs.items() if isinstance(k, str) and os.path.basename(k) == k
            and type(v) in (int, float)}


def _beats(agents, now):
    """{agent id: (status, problem)} from the job heartbeats: the mtime of each agent's log
    file in the state dir, against the age in config `supervisor.jobs` (an every-N-min job
    defaults to 2x N). A missing log means the job is not set up here: the other rules decide."""
    jobs = _jobs_config()
    out = {}
    for a in agents:
        name = a.get("log")
        if not name:
            continue
        max_min = jobs.get(name)
        if max_min is None:
            max_min = a["every"] * EVERY_SLACK if a.get("every") else None
        if max_min is None:  # a daily job nobody tuned: only the schedule rules know its age
            continue
        try:
            mt = datetime.fromtimestamp(os.path.getmtime(store.path(name)), timezone.utc)
        except OSError:
            continue
        age = (now - mt).total_seconds() / 60
        out[a["id"]] = ("ok", None) if age <= max(1, max_min) else \
            ("late", f"log not written for {max(int(age), 1)} min")
    return out


def _last_due(a, now):
    """Today's newest scheduled start time that is at least GRACE in the past, or None. Cron runs in the
    server's local time, so the schedule is read there. Only today counts: a run's `cli` event is written when
    it ends and leaves the 24 h window a day later, so yesterday's run (or Friday's, for a weekday job on a
    Saturday) cannot be checked against it."""
    day = now.astimezone()
    if a.get("days") == "1-5" and day.weekday() >= 5:
        return None
    due = None
    for hm in a.get("at") or []:
        h, m = hm.split(":")
        t = day.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
        if t <= now - GRACE and (due is None or t > due):
            due = t
    return due


def _last_run_error(agent_id, now):
    """(why the agent's last run errored, when) from its state file's newest history entry, or None."""
    rel = LAST_RUN_ERROR_REL.get(agent_id)
    if not rel:
        return None
    try:
        data = store.read(rel, {})
    except FactoryError:
        return None  # the digest view reports unreadable state; the org card stays neutral
    hist = data.get("history") if isinstance(data, dict) else None
    if not isinstance(hist, list) or not hist or not isinstance(hist[-1], dict):
        return None
    last = hist[-1]
    if not last.get("error"):
        return None
    at = _ts(last.get("at"))
    if not at or not now - WINDOW <= at <= now + FUTURE:  # an old error is lateness, not failure
        return None
    err = last["error"]
    if isinstance(err, dict):  # the sweep stores {source: message}
        err = "; ".join(f"{k}: {v}" for k, v in err.items())
    return f"last run errored: {str(err)[:300]}", at


def _status(a, acts, now, beats):
    """(status, problem) for one agent: ok, late, or failing. `acts` is its actions, newest
    first, each with `at` as a UTC ISO string."""
    if a["id"] == "supervisor":
        try:
            st, mins = supervisor.heartbeat(now)
        except Exception as e:  # the org card never breaks on the watchdog's own state
            if str(e):
                return "failing", f"could not read its state: {str(e).splitlines()[0]}"
            st, mins = "dead", None
        if st == "degraded":
            return "failing", "its last actions failed in a row; a finding may not be reaching anyone"
        if st == "dead":
            return "failing", (f"no run for {mins} min" if mins else "no run yet")
        if st == "late":
            return "late", f"no run for {mins} min"
        return "ok", None
    newest = acts[0]["at"] if acts else None
    # its last run errored, from the events
    if acts and acts[0]["kind"] in ("relay.failed", "relay.stale", "relay.undelivered"):
        return "failing", str(acts[0].get("text") or "its last delivery failed")
    # its last run errored, from a state file (digest, support sweep, error sweep)
    err = _last_run_error(a["id"], now)
    if err:
        return "failing", err[0]
    # a job heartbeat settles it (fresh log: ok; stale log: late)
    if a["id"] in beats:
        return beats[a["id"]]
    # no action in the window its schedule implies
    if a["id"] in TICK and a.get("at"):
        due = _last_due(a, now)
        if due and (newest is None or newest < store.iso(due.astimezone(timezone.utc))):
            return "late", f"no action since {due.astimezone(timezone.utc):%H:%M} UTC"
    return "ok", None


# ---------- data ----------

def org_data(now, warnings, agents=None, agents_down=None):
    """{"agents", "actions", "error"} for the Org chart view. Never raises: an unreadable
    source adds a warning and shows in `error`, with the registry still in `agents`."""
    now = release._now_utc(now)
    roles = [dict(a) for a in REGISTRY]
    roles += _extra_agents(warnings)
    ids = {a["id"] for a in roles}
    parent = {a["id"]: a["reports"] for a in roles}

    def depth(i):  # the owner is 0; the chart draws down to 3 (leads, their agents, one level below)
        n, seen = 0, set()
        while parent.get(i) is not None and i not in seen:
            seen.add(i)
            i, n = parent[i], n + 1
        return n if i == "owner" else None

    keep = []
    for a in roles:
        if a["id"] == "owner" or (a["reports"] in ids and (d := depth(a["id"])) is not None and d <= 3):
            keep.append(a)
        else:
            warnings.append(f"org.extra: agent {a['id']!r} must report to a known agent at most 2 levels under the owner "
                            f"(reports {a['reports']!r}), ignored")
    roles = keep
    ids = {a["id"] for a in roles}
    role_by_thread, role_by_hc = {}, {}
    for s in agents or []:
        if isinstance(s, dict):
            r = session_role(s)
            if s.get("thread"):
                role_by_thread[s["thread"]] = r
            if s.get("hc"):
                role_by_hc[s["hc"]] = r
    error = None
    try:
        raw = store.events(limit=5000)["events"]
    except (OSError, FactoryError, ValueError) as e:
        raw = []
        error = str(e).splitlines()[0] if str(e) else type(e).__name__
        warnings.append(f"events: could not read the event log ({error}); the org chart shows roles only")
    actions = []
    for e in raw:
        at = _ts(e.get("at"))
        if not at or not now - WINDOW <= at <= now + FUTURE:
            continue
        for row in _map_event(e, role_by_thread, role_by_hc):
            if row["agent"] not in ids:
                continue
            actions.append({"at": store.iso(at), **row})
    for a in roles:  # a failed run writes no `cli` event: its state file's error is the dot on its lane
        if err := _last_run_error(a["id"], now):
            actions.append({"at": store.iso(err[1]), "agent": a["id"], "kind": "fail", "text": err[0]})
    actions.sort(key=lambda x: x["at"], reverse=True)
    by_agent = {}
    for x in actions:
        by_agent.setdefault(x["agent"], []).append(x)
    beats = _beats(roles, now)
    sess_stats = _session_stats(agents, now, agents_down=agents_down)
    for a in roles:
        st, problem = _status(a, by_agent.get(a["id"], []), now, beats)
        a["status"], a["problem"] = st, problem
        if a["id"] in SESSION_ROLES:
            a["sessions"], a["failRate"] = sess_stats[a["id"]]
    return {"agents": roles, "actions": actions, "error": error}
