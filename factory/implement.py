"""Implement-spec pipeline: validate a spec's ticket decomposition, group it into build waves, and keep one
implementation record per spec in implement/<id>.json."""
import math
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone

from . import config, feature, fixlane, levels, runner, sources, store, versions
from .review import _check_keys, _load_review_file, _require_non_empty_str, parse_repo_pr
from .store import FactoryError

MAX_TICKETS = 12
AIM_TICKETS = 8
SHAPES = ("cli", "schema", "worker", "glue", "test", "docs")
DECOMPOSE_KEYS = ("spec", "tickets")
TICKET_KEYS = ("position", "title", "body", "shape", "depends_on")
MAX_TITLE_LEN = 120
REQUIRED_SECTIONS = ("What", "Done when")

# Splits a body into [preamble, heading, text, heading, text, ...] on level-2 headings only.
_H2_RE = re.compile(r"^##[ \t]+(.*?)[ \t\r]*$", re.MULTILINE)


def _sections(body):
    parts = _H2_RE.split(body)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def _validate_ticket(item, index):
    """Validate tickets[index] and return a clean copy."""
    prefix = f"tickets[{index}]"
    if not isinstance(item, dict):
        raise FactoryError(f"{prefix}: must be an object")
    _check_keys(item, TICKET_KEYS, prefix)

    position = item["position"]
    if type(position) is not int or position != index + 1:
        raise FactoryError(f"{prefix}.position: must be {index + 1} (positions run 1..N in order)")

    title = _require_non_empty_str(item["title"], f"{prefix}.title", MAX_TITLE_LEN)
    if "\n" in title or "\r" in title:
        raise FactoryError(f"{prefix}.title: must be one line")
    body = _require_non_empty_str(item["body"], f"{prefix}.body")
    sections = _sections(body)
    for name in REQUIRED_SECTIONS:
        if not sections.get(name, "").strip():
            raise FactoryError(f"{prefix}.body: needs a '## {name}' heading followed by text")

    shape = item["shape"]
    if not isinstance(shape, str) or shape not in SHAPES:
        raise FactoryError(f"{prefix}.shape: must be one of {', '.join(SHAPES)}")

    depends_on = item["depends_on"]
    if not isinstance(depends_on, list):
        raise FactoryError(f"{prefix}.depends_on: must be a list")
    if len(set(map(repr, depends_on))) != len(depends_on):
        raise FactoryError(f"{prefix}.depends_on: lists a position twice")
    for j, dep in enumerate(depends_on):
        # Only earlier positions are allowed, so the dependency graph cannot hold a cycle.
        if type(dep) is not int or not 1 <= dep < position:
            earlier = f"1..{position - 1}" if position > 1 else "none, the first ticket has no earlier one"
            raise FactoryError(f"{prefix}.depends_on[{j}]: must name an earlier position ({earlier})")

    return {"position": position, "title": title, "body": body, "shape": shape, "depends_on": list(depends_on)}


def validate_decompose(data):
    """Pure validator for a spec decomposition. Returns a clean copy or raises FactoryError."""
    if not isinstance(data, dict):
        raise FactoryError("decompose: must be a JSON object")
    _check_keys(data, DECOMPOSE_KEYS)
    spec = _require_non_empty_str(data["spec"], "spec")
    raw = data["tickets"]
    if not isinstance(raw, list) or not raw:
        raise FactoryError("tickets: must be a non-empty list")
    if len(raw) > MAX_TICKETS:
        raise FactoryError(f"decompose: {len(raw)} tickets, the most is {MAX_TICKETS}")
    return {"spec": spec, "tickets": [_validate_ticket(t, i) for i, t in enumerate(raw)]}


def waves(tickets):
    """Group validated tickets into waves of positions: a ticket runs one wave after its latest dependency."""
    level = {}
    for t in tickets:
        level[t["position"]] = 1 + max((level[d] for d in t["depends_on"]), default=0)
    out = [[] for _ in range(max(level.values(), default=0))]
    for pos, n in level.items():
        out[n - 1].append(pos)
    return out


def check(file_path):
    """Load and validate a decomposition file; return (clean copy, waves, warnings)."""
    clean = validate_decompose(_load_review_file(file_path))
    n = len(clean["tickets"])
    warnings = [f"decompose: {n} tickets, aim for {AIM_TICKETS} or fewer"] if n > AIM_TICKETS else []
    return clean, waves(clean["tickets"]), warnings


# ---------- implementation record ----------

IMPLEMENT_DIR = "implement"
SEQ_REL = f"{IMPLEMENT_DIR}/seq.json"
IID_RE = re.compile(r"^i[0-9]+$")
STAGES = ("decompose", "decompose-failed", "decomposed", "filed", "building", "reviewing", "done")

DECOMPOSE_BRIEF = (
    "Implementation {id} (project: {project}): split spec issue #{spec} of {repo} into build tickets.\n"
    "Read the issue with `gh issue view {spec} -R {repo}` and the code it touches, in a clone of "
    "https://github.com/{repo} at {work_repo} (clone it there if missing).\n\n"
    "Write one JSON object and nothing else:\n"
    '{{"spec": "{repo}#{spec}", "tickets": [{{"position": 1, "title": "...", "body": "## What\\n...\\n\\n'
    '## Done when\\n...", "shape": "cli", "depends_on": []}}]}}\n'
    "Positions run 1..N in order; depends_on lists earlier positions only; shape is one of {shapes}; "
    "every body has a '## What' and a '## Done when' section; at most {max} tickets, aim for {aim}.\n"
    "Save it to a file and run `factory implement decompose-record {id} --file <path>`. If it prints an error, "
    "fix the file and run it again; if it says the implementation is busy, wait a few seconds and rerun it "
    "unchanged. Write no code and open no PR."
)


def _rel(iid):
    if not isinstance(iid, str) or not IID_RE.match(iid):
        raise FactoryError(f"bad implementation id {iid!r}: expected i<n>")
    return f"{IMPLEMENT_DIR}/{iid}.json"


def _read(iid):
    rec = store.read(_rel(iid), None)
    if not isinstance(rec, dict):
        raise FactoryError(f"no implementation {iid!r}")
    return rec


def _lock(iid):
    """The per-record lock every writer below holds, so their read-modify-write never races."""
    return feature._feature_lock(iid, rel_fn=_rel)


def _busy(iid):
    return FactoryError(f"implementation {iid} is busy, try again")


def _event(rec, event):
    rec["events"].append({"at": store.now_iso(), "stage": rec["stage"], "event": event})


def _gated(rec, key, title, context, act):
    """Every agent launch or message of the pipeline: the send-agent level gate (key names the step, so one approval
    covers one step), then the product budget (an approved ask passes it, as in feature.py), then act().
    Raises levels.ActionBlocked or FactoryError when it may not run."""
    product = store.find_project(rec["project"]).get("product")
    with levels.gate("send-agent", f"implement:{rec['id']}:{key}", product=product, project=rec["project"],
                     title=title, context=context) as who:
        cap = feature._check_budget(product, allow_over=who == "owner")
        if cap and who != "owner":
            raise FactoryError(cap)
        return act()


def _gated_launch(rec, key, title, context, brief, run_title, work_id):
    return _gated(rec, key, title, context, lambda: feature._launch(brief, run_title, work_id))


def _gated_send(rec, key, title, context, run_id, text):
    return _gated(rec, key, title, context, lambda: runner.get().send(run_id, text))


def _launch_decompose(rec, note=""):
    brief = DECOMPOSE_BRIEF.format(
        id=rec["id"], project=rec["project"], repo=rec["repo"], spec=rec["spec"],
        work_repo=os.path.join(store.path("work", rec["id"]), "repo"),
        shapes=", ".join(SHAPES), max=MAX_TICKETS, aim=AIM_TICKETS,
    )
    # One key per attempt: an approval asked for a launch that was blocked is used by the retry of that launch.
    attempt = sum("launched decompose agent" in e["event"] for e in rec["events"])
    return _gated_launch(rec, f"decompose:{attempt}", f"Launch the decompose agent for {rec['id']}",
                         f"Split {rec['repo']}#{rec['spec']} into tickets (project {rec['project']}).",
                         brief + note, f"implement {rec['id']}: decompose", rec["id"])


def start(target, project):
    """Check the spec issue exists, write the record at stage decompose and launch the decompose agent."""
    repo, spec = parse_repo_pr(target)
    store.find_project(project)
    feature._gh("issue", "view", str(spec), "-R", repo, "--json", "number")
    iid = feature._next_id(SEQ_REL, "i")
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = {"id": iid, "repo": repo, "spec": spec, "project": project, "stage": "decompose",
               "tickets": [], "error": None, "events": []}
        _event(rec, "created")
        feature._write_feature(rec, _rel)  # on disk before the agent can call decompose-record
        try:
            run_id = _launch_decompose(rec)
        except Exception as e:
            rec["stage"], rec["error"] = "decompose-failed", f"launch failed: {e}"
            _event(rec, rec["error"])
            feature._write_feature(rec, _rel)
            raise FactoryError(f"{iid}: launch failed: {e}; run factory implement retry {iid}") from e
        _event(rec, f"launched decompose agent ({run_id})")
        feature._write_feature(rec, _rel)
    return rec, iid


def decompose_record(iid, file_path):
    """Store the agent's decomposition: valid moves to decomposed with every ticket waiting; invalid moves to
    decompose-failed, keeps the one-line error and raises it so the agent sees it."""
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] not in ("decompose", "decompose-failed"):
            raise FactoryError(f"implementation {iid} is {rec['stage']}, not decompose")
        try:
            clean, ws, warnings = check(file_path)
        except FactoryError as e:
            rec["stage"], rec["error"] = "decompose-failed", str(e)
            _event(rec, f"decomposition rejected: {e}")
            feature._write_feature(rec, _rel)
            raise
        rec["stage"], rec["error"] = "decomposed", None
        rec["tickets"] = [{**t, "status": "waiting", "issue": None, "run_id": None, "patch": None, "conflicts": []}
                          for t in clean["tickets"]]
        _event(rec, f"decomposed: {len(ws)} waves")
        feature._write_feature(rec, _rel)
    n = len(rec["tickets"])
    return rec, "\n".join([f"ok: {iid} decomposed, {n} tickets in {len(ws)} waves"] + [f"warning: {w}" for w in warnings])


def retry(iid):
    """Relaunch the decompose agent, only after a failed decomposition."""
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] != "decompose-failed":
            raise FactoryError(f"implementation {iid} is {rec['stage']}, retry needs decompose-failed")
        run_id = _launch_decompose(rec, f"\n\nNote: a previous attempt failed: {rec.get('error') or 'unknown error'}")
        rec["stage"], rec["error"] = "decompose", None
        _event(rec, f"retried: launched decompose agent ({run_id})")
        feature._write_feature(rec, _rel)
    return rec, f"ok: {iid} retried"


def _line(rec):
    return f"{rec['id']}\t{rec.get('stage')}\t{rec.get('project')}\t{rec.get('repo')}#{rec.get('spec')}\t{len(rec.get('tickets') or [])} tickets"


def show(iid):
    rec = _read(iid)
    lines = [_line(rec)]
    if rec.get("error"):
        lines.append(f"error: {rec['error']}")
    if rec.get("pr"):
        lines.append(f"PR #{rec['pr']}" + (f", merge ask {rec['ask_id']}" if rec.get("ask_id") else ""))
    if rec.get("spec_check"):
        c = rec["spec_check"]
        lines.append(f"spec check: {c['verdict']} on {c['sha'][:12]}: {c['note']}")
    lines += [f"  {t['position']}. [{t['status']}] {t['title']}"
              + (" (fresh builder: result needs its --attempt token)" if t.get("fresh_attempt") else "")
              for t in rec.get("tickets") or []]
    lines += [f"  {e.get('at', '')} [{e.get('stage', '')}] {e.get('event', '')}" for e in rec.get("events") or []]
    return rec, "\n".join(lines)


def list_records():
    root = store.path(IMPLEMENT_DIR)
    ids = sorted((n[:-5] for n in os.listdir(root) if IID_RE.match(n[:-5]) and n.endswith(".json")),
                 key=lambda i: int(i[1:])) if os.path.isdir(root) else []
    rows = [r for r in (store.read(_rel(i), None) for i in ids) if isinstance(r, dict)]
    return rows, "\n".join(map(_line, rows)) or "no implementations"


def spool_started_on(day):
    """How many isolated implement spool tasks started on UTC day (YYYY-MM-DD), across every record."""
    rows, _ = list_records()
    return sum(1 for rec in rows for t in rec.get("tickets") or []
               for started in t.get("spool_starts") or [] if started.startswith(day))


# ---------- file: one issue per ticket and the integration branch ----------

LABEL = ("implement", "Ticket of a factory implementation (not built by the fix lane)", "1D76DB")


def _branch(iid):
    return f"factory/impl/{iid}"


def _issue_args(rec, t):
    """gh args for ticket t's issue. Never the `factory` label: the fix lane would build the ticket a second time."""
    by_pos = {x["position"]: x for x in rec["tickets"]}
    footer = f"Part of #{rec['spec']}."
    if t["depends_on"]:
        deps = (f"#{by_pos[d]['issue']}" if by_pos[d]["issue"] else f"#<t{d}>" for d in t["depends_on"])
        footer += f" Depends on: {', '.join(deps)}."
    return ("issue", "create", "-R", rec["repo"], "--title", f"[{rec['id']} t{t['position']}] {t['title']}",
            "--body", f"{t['body'].rstrip()}\n\n{footer}", "--label", LABEL[0])


def _show_call(args):
    # A multi-line body shows as its last line (the footer), so each call stays one line.
    return shlex.join(["gh"] + [f"...{a.splitlines()[-1]}" if "\n" in a else a for a in args])


def file(iid, dry_run=False):
    """Create one issue per ticket in position order, the integration branch and a spec comment, storing each
    result on the record right after the call that made it, so a rerun after a crash files only what is missing."""
    from . import board
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] != "decomposed":
            raise FactoryError(f"implementation {iid} is {rec['stage']}, file needs decomposed")
        repo, branch = rec["repo"], _branch(iid)
        branch_args = ("api", f"repos/{repo}/git/refs", "-f", f"ref=refs/heads/{branch}")
        if dry_run:
            calls = [("label", "create", LABEL[0], "--repo", repo, "--description", LABEL[1], "--color", LABEL[2])]
            calls += [_issue_args(rec, t) for t in rec["tickets"] if not t["issue"]]
            if not rec.get("branch"):
                calls.append(branch_args + ("-f", "sha=<default branch head>"))
            if not rec.get("spec_comment"):
                calls.append(("issue", "comment", str(rec["spec"]), "-R", repo, "--body", "<ticket list>"))
            return {"dryRun": True, "calls": [["gh", *c] for c in calls]}, "\n".join(map(_show_call, calls))

        board._ensure_label(repo, *LABEL)
        for t in rec["tickets"]:
            if t["issue"]:
                continue
            url = feature._gh(*_issue_args(rec, t)).strip()
            m = re.search(r"/issues/([0-9]+)$", url)
            if not m:
                raise FactoryError(f"gh issue create printed no issue URL: {url!r}")
            t["issue"] = int(m.group(1))
            _event(rec, f"filed t{t['position']} as #{t['issue']}")
            feature._write_feature(rec, _rel)
        if not rec.get("branch"):
            # Stored before the create, so a rerun after a crash can tell its own branch from an older one
            # with the same name (ids restart in another factory home).
            if not rec.get("branch_sha"):
                rec["branch_sha"] = feature._gh("api", f"repos/{repo}/commits/HEAD", "--jq", ".sha").strip()
                feature._write_feature(rec, _rel)
            sha = rec["branch_sha"]
            try:
                feature._gh(*branch_args, "-f", f"sha={sha}")
            except FactoryError as e:
                if "already exists" not in str(e):
                    raise
                have = feature._gh("api", f"repos/{repo}/git/ref/heads/{branch}", "--jq", ".object.sha").strip()
                if have != sha:
                    raise FactoryError(f"branch {branch} already exists on {repo} at {have[:12]}, not {sha[:12]}: "
                                       "delete it or check it is not from another implementation") from e
            rec["branch"] = branch
            _event(rec, f"created branch {branch}")
            feature._write_feature(rec, _rel)
        if not rec.get("spec_comment"):
            lines = [f"- t{t['position']} #{t['issue']} {t['title']}" for t in rec["tickets"]]
            body = "\n".join([f"Implementation {iid}: {len(lines)} tickets, integration branch `{branch}`.", ""] + lines)
            rec["spec_comment"] = feature._gh("issue", "comment", str(rec["spec"]), "-R", repo, "--body", body).strip() or True
            feature._write_feature(rec, _rel)
        rec["stage"] = "filed"
        _event(rec, f"filed {len(rec['tickets'])} tickets")
        feature._write_feature(rec, _rel)
    return rec, f"ok: {iid} filed {len(rec['tickets'])} tickets on {repo}, branch {branch}"


# ---------- plan: tickets as units of the build project ----------

def sync_plan(rec):
    """Make sure the build project has a phase `Tickets <id>` with one unit per ticket, then set its counts from
    the ticket statuses. The phase has no --pr links, so build.sync_phases leaves these hand counts alone."""
    name, n = f"Tickets {rec['id']}", len(rec["tickets"])
    with store.lock():
        p = store.project_of_kind(rec["project"], "build")
        ph = next((ph for ph in p["phases"] if ph["name"] == name), None)
        if ph is None:
            today = datetime.now(timezone.utc).date()
            p["phases"].append({"name": name, "merged": 0, "inPR": 0, "blocked": 0, "total": n,
                                "start": today.isoformat(), "due": (today + timedelta(days=2)).isoformat()})
            p["phases"].sort(key=lambda x: (x["start"], x["due"]))
            store.snapshot(p)
            store.save_project(p)
        elif ph["total"] != n:  # the ticket list changed (a sync before decompose, a retry): start and due stay
            ph["total"] = n
            ph["merged"], ph["inPR"], ph["blocked"] = 0, 0, 0
            store.snapshot(p)
            store.save_project(p)
    statuses = [t["status"] for t in rec["tickets"]]
    ph = store.set_units(rec["project"], name, statuses.count("merged"), statuses.count("built"),
                         statuses.count("conflict") + statuses.count("invalid"))
    return ph, f"ok: {rec['project']} phase {name}: {ph['merged']} merged, {ph['inPR']} in PR, {ph['blocked']} blocked of {ph['total']}"


def plan_sync(iid):
    return sync_plan(_read(iid))


# ---------- advance: one builder per ready ticket ----------

MAX_BUILDERS = 3
BUILD_TICKET_BRIEF = (
    "Implementation {id} ticket t{pos} (project: {project}): build issue #{issue} of {repo}.\n"
    "Follow the factory-builder agent rules. Read the ticket with `gh issue view {issue} -R {repo}`: its "
    "'## What' is the work and its '## Done when' is the proof to paste.\n"
    "Base: the integration branch `{base}` of {repo} (`git fetch origin {base}`). Work on branch `{branch}` "
    "made from it. Never push, open a PR or merge.\n"
    "Return the work with `git format-patch origin/{base} --stdout > <patch file>`, a RESULT.md with the proof, and "
    "`factory implement result {id} {pos} --patch <absolute patch path> --result <absolute RESULT.md path> "
    "--model <your model id>`. If it "
    "says the implementation is busy, wait a few seconds and rerun it unchanged."
)


def _ticket_brief(rec, t):
    """Build the normal ticket brief for t."""
    iid, pos = rec["id"], t["position"]
    return BUILD_TICKET_BRIEF.format(id=iid, pos=pos, project=rec["project"], repo=rec["repo"],
                                     issue=t["issue"], base=_branch(iid), branch=f"agent/impl-{iid}-t{pos}")


def _ready(rec):
    status = {t["position"]: t["status"] for t in rec["tickets"]}
    return [t for t in rec["tickets"] if t["status"] == "waiting" and all(status[d] == "merged" for d in t["depends_on"])]


def _max_builders():
    n = config.get("implement.max_builders", MAX_BUILDERS)
    if type(n) is str and n.isdigit():
        n = int(n)
    if type(n) is not int or n < 1:
        raise FactoryError(f"config implement.max_builders must be a whole number of at least 1, not {n!r}")
    return n


def _free_slots(rec):
    return _max_builders() - sum(t["status"] == "building" for t in rec["tickets"])


def _advance_one(iid):
    """Launch builders for ready tickets of one record; return (rec, message). Launch errors leave the ticket
    waiting and end the message with the reason."""
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] in ("reviewing", "done"):
            return rec, _review_step(rec)
        if rec["stage"] not in ("filed", "building"):
            raise FactoryError(f"implementation {iid} is {rec['stage']}, advance needs filed, building, reviewing or done")
        _max_builders()  # fail fast on bad config before merging or retrying
        launched, reasons, merged, picked = [], [], [], set()
        for t in [t for t in rec["tickets"] if t.get("spool_task")]:  # isolated builds the gate has judged
            try:
                if (msg := _pickup(rec, t)):
                    merged.append(msg)
                    picked.add(t["position"])
            except FactoryError as e:
                reasons.append(f"t{t['position']} not picked up: {e}")
        for t in [t for t in rec["tickets"] if t["status"] in ("built", "conflict", "invalid")]:
            try:  # merged in position order, one at a time under the record lock
                if t["status"] == "built":
                    merged.append(_merge_one(rec, t))
                elif t.get("unsent") and t["position"] not in picked:  # a send-back just tried waits for the next run
                    merged.append(_retry_hold(rec, t))
            except FactoryError as e:
                reasons.append(f"t{t['position']} not merged: {e}")
                break
        todo = _ready(rec)[:max(_free_slots(rec), 0)]
        for t in todo:
            pos = t["position"]
            try:
                title, context = f"Launch a builder for {iid} t{pos}", f"{rec['repo']}#{t['issue']} {t['title']}"
                if _isolated(rec):
                    held, t["run_id"] = None, _gated(rec, f"t{pos}", title, context, lambda: _spool_task(rec, t))
                else:
                    held = versions.instructions(BUILD_SKILL, BUILD_AGENT)  # before the launch: a failure launches nothing
                    t["run_id"] = _gated_launch(rec, f"t{pos}", title, context, _ticket_brief(rec, t),
                                                f"implement {iid} t{pos}", f"{iid}-t{pos}")
            except Exception as e:
                reasons.append(f"t{pos} not launched: {e}")
                if isinstance(e, levels.ActionBlocked) and e.level == "ask":
                    continue  # one ask per ticket, all filed in this run
                break
            t["status"], rec["stage"] = "building", "building"
            t["instructions"] = held
            launched.append(f"t{pos}")
            _event(rec, f"launched builder for t{pos} ({t['run_id']})")
            feature._write_feature(rec, _rel)
        fresh = [r for r in reasons if r != _last_event(rec, r.split(":", 1)[0] + ":")]
        for r in fresh:  # a cron rerun blocked for the same reason adds nothing to the log
            _event(rec, r)
        if fresh:
            feature._write_feature(rec, _rel)
        if all(t["status"] == "merged" for t in rec["tickets"]):
            merged.append(_closeout(rec))
    sync_plan(rec)
    return rec, "\n".join([f"launched {', '.join(launched) or 'none'}"] + merged + reasons)


def _last_event(rec, prefix):
    return next((e["event"] for e in reversed(rec["events"]) if e["event"].startswith(prefix)), None)


def advance(iid=None, every=False):
    """advance ID, or --all for cron: every filed, building or reviewing record (done ones skipped), busy ones
    reported and skipped."""
    if not every:
        return _advance_one(iid)
    out, lines = [], []
    for r in list_records()[0]:
        if r.get("stage") not in ("filed", "building", "reviewing"):
            continue
        try:
            rec, msg = _advance_one(r["id"])
            out.append(rec)
        except FactoryError as e:
            msg = f"error: {e}"
        lines.append("\n".join(f"{r['id']}: {ln}" for ln in msg.splitlines()))
    return out, "\n".join(lines) or "no implementation to advance"


# Builders follow the factory-builder agent, which reads its brief and RESULT.md rules from factory-policies.
BUILD_SKILL, BUILD_AGENT = "factory-policies", "factory-builder"


def result(iid, pos, patch, result_md, attempt=None, model=None):
    """Store a builder's patch and result paths on its ticket, mark it built and update the plan counts.
    Once a fresh builder owns the ticket, only a result with its attempt token is taken: the old builder has
    no way to be stopped, and a late patch from it must not count as the fresh one.
    The fingerprint joins the model to the instructions held at launch; without a model, or for a ticket
    launched before versions existed, none is stored, so no false row reaches the metrics."""
    for path, what in ((patch, "patch"), (result_md, "result")):
        if not os.path.isfile(path):
            raise FactoryError(f"{what} file not found: {path}")
    model = (model or "").strip()  # a blank --model is no model
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        t = next((t for t in rec["tickets"] if t["position"] == pos), None)
        if t is None:
            raise FactoryError(f"implementation {iid} has no ticket t{pos}")
        if t["status"] not in ("building", "conflict", "invalid"):  # sent back: the builder returns a new patch
            raise FactoryError(f"{iid} t{pos} is {t['status']}, result needs building, conflict or invalid")
        token = t.get("fresh_attempt")
        if token and attempt != token:
            # Never say here how to get the token: the most likely caller is the old builder this fence stops.
            raise FactoryError(f"{iid} t{pos} was handed to a fresh builder: this result is refused. If your brief "
                               "gave you no --attempt token, stop working on this ticket.")
        def copy(dst_patch, dst_result):
            for src, dst in ((patch, dst_patch), (result_md, dst_result)):
                if os.path.realpath(src) != os.path.realpath(dst):  # a retried builder may hand back these very files
                    shutil.copyfile(src, dst)
        _built(rec, t, copy, model)
    sync_plan(rec)
    return rec, f"ok: {iid} t{pos} built"


def _built(rec, t, put, model):
    """Mark t built with its patch and RESULT.md, which put(patch_path, result_path) writes into the factory home.
    The caller holds the record lock."""
    # Copied into the factory home: the builder's worktree can be cleaned before the merge step reads them.
    # A subfolder of the builder's working folder, so a file written there is never copied onto itself.
    work = store.path("work", f"{rec['id']}-t{t['position']}", "result")
    patch, result = os.path.join(work, "ticket.patch"), os.path.join(work, "RESULT.md")
    try:  # a full disk is a FactoryError: advance goes on with the other tickets, this one stays as it was
        store.mkdir(work)
        put(patch, result)
    except OSError as e:
        raise FactoryError(f"the patch was not stored: {e}") from e
    t["patch"], t["result"] = patch, result
    t["status"] = "built"
    t.pop("versions", None)  # an earlier attempt's fingerprint never stands for this one
    if model and t.get("instructions"):  # launched before versions existed: nothing true to record
        t["versions"] = versions.fingerprint(BUILD_SKILL, BUILD_AGENT, model, held=t["instructions"])
    t.pop("unsent", None)
    task_id = t.pop("spool_task", None)  # a result by hand ends the wait for an isolated build
    if not any(x.get("spool_task") for x in rec["tickets"]):
        _close_runner_ask(rec)  # no ticket waits on the runner any more
    _event(rec, f"t{t['position']} built: {t['patch']}")
    feature._write_feature(rec, _rel)
    if task_id:
        _drop_task(task_id)  # after the record is saved: the sandbox never builds a task nobody waits for


# ---------- isolated builders: the fix lane's sandboxed runner builds the ticket ----------
# For a repo in implement.isolated, no T3 builder is launched. The ticket becomes a spool task of the fix lane
# (fixlane.write_task) with kind "implement": the fix agent builds it as its own Unix user, with no network but the
# model, no GitHub credential and no other repo on disk, and hands its patch to the gate. The gate's check mode
# judges the patch with no push and writes its verdict, the checked patch included, to
# <spool>/out/implement/<task>.json.result.json, a folder only the gate can write. The factory reads nothing else:
# a patch the agent leaves anywhere else never reaches the merge. Old verdicts there are the gate's to prune: the
# factory cannot write that folder, and a verdict for a task it dropped is ignored by its task id.
# Until a verdict exists, the root-written pickup marker of the sandboxed runner (<fixlane.runner_state>/seen and
# tasks/<id>) tells a runner outage or a queue from a build that failed, so only the latter spends an attempt.

VERDICT_DIR = ("out", "implement")
MAX_VERDICT_BYTES = 1024 * 1024  # the gate refuses patches over 200 kB; the RESULT.md rides along
DEFAULT_RUNNER_STATE = "/var/lib/fix-agent"
RUNNER_UID = 0  # the marker counts only when root wrote it
RUNNER_STALE_MINUTES = 40  # the runner starts every 5 minutes
QUEUE_CAP_HOURS = 24
OUTAGE_ASK_HOURS = 24  # a runner down this long gets one owner item per implementation
DONE_GRACE_MINUTES = 30  # time for the gate to judge the patch of a finished build


def _isolated(rec):
    repos = config.get("implement.isolated", [])
    if not isinstance(repos, list) or not all(isinstance(r, str) for r in repos):
        raise FactoryError('config implement.isolated must be a JSON list of owner/repo names, like ["o/r"]')
    return rec["repo"].lower() in {r.strip().lower() for r in repos}


def _spool_task(rec, t, note=""):
    """Write ticket t as a spool task for the isolated builder: the ticket text (it cannot run gh) and src.tar of the
    integration branch tip from a fresh clone. Stores the task on t and returns its run id."""
    gate_repo, _ = fixlane.match_repo_rule(rec["repo"], fixlane.load_rules())
    if not gate_repo:
        raise FactoryError(f"{rec['repo']} is not in the fix lane rules, so the gate cannot check its patches")
    try:  # a FactoryError, like every failure here, so the callers keep the ticket for a retry
        cap = fixlane._parse_non_neg_int("fixlane.max_per_day", fixlane.DEFAULT_MAX_PER_DAY)
    except (TypeError, ValueError) as e:  # TypeError: a JSON null, list or object
        raise FactoryError(f"config fixlane.max_per_day is not a whole number of at least 0: {e}") from e
    if fixlane.runner_started_today(datetime.now(timezone.utc)) >= cap:  # the callers leave the ticket for a retry
        raise FactoryError(f"the sandboxed runner's daily cap is reached (fixlane.max_per_day {cap})")
    n = t.get("spool_n", 0) + 1
    task_id = f"impl-{rec['id']}-t{t['position']}-{n}-{secrets.token_hex(3)}"  # ids restart in another factory home
    tmp = None
    try:  # a full disk or a refused chown is a FactoryError: callers leave the ticket for a retry, never stranded
        tmp = tempfile.mkdtemp(prefix="factory-spool-")
        repo_dir = os.path.join(tmp, "repo")
        tip = _fresh_clone(rec, repo_dir)
        task = {"id": task_id, "kind": "implement", "repo": gate_repo, "number": t["issue"], "title": t["title"],
                "body": t["body"].rstrip() + note, "labels": [], "base": _branch(rec["id"]), "base_sha": tip,
                "url": f"https://github.com/{rec['repo']}/issues/{t['issue']}"}
        fixlane.write_task(fixlane.get_tasks_dir(), task,
                           lambda tar: _git(repo_dir, "archive", "--format=tar", "-o", tar, tip))
    except OSError as e:
        raise FactoryError(f"spool task not written: {e}") from e
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    started_at = store.now_iso()
    t.update(spool_task=task_id, spool_n=n, spool_base=tip, spool_at=started_at)
    t["spool_starts"] = [*(t.get("spool_starts") or []), started_at][-10:]  # bounded: a ticket gets few attempts
    return f"spool:{task_id}"


def _verdict_problem(res, task_id, base_sha):
    """Why a gate verdict cannot be used for this task, or None."""
    if not isinstance(res, dict):
        return "unreadable gate verdict"
    if res.get("task") != task_id:
        return "the gate verdict is for another task"
    if res.get("decision") not in ("pr", "refuse"):
        return f"unknown gate decision {res.get('decision')!r}"
    if res["decision"] == "pr":
        stats = res.get("stats")
        if not isinstance(stats, dict) or stats.get("base_sha") != base_sha:
            return "the gate checked the patch against another base than the task's"
        if not isinstance(res.get("patch"), str) or not res["patch"].strip():
            return "the gate verdict holds no patch"
    return None


def _drop_task(task_id):
    """Remove a judged spool task, best effort: the factory owns the folder, so the sticky bit does not stop it."""
    shutil.rmtree(os.path.join(fixlane.get_tasks_dir(), task_id), ignore_errors=True)


def _utf8(s):
    """s as text the record can store: JSON may carry lone surrogates (a file name the gate quoted), UTF-8 cannot."""
    return str(s).encode("utf-8", "replace").decode("utf-8")


def _when(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _paused(t):
    """Seconds the runner was down while t's current spool task waited."""
    task, paused = t.get("spool_paused") or (None, 0)
    return paused if task == t["spool_task"] else 0


def _timed_out(t, now, hours=fixlane.TIMEOUT_HOURS):
    """Hours since t was spooled, less the time the runner was down meanwhile."""
    return now - _when(t["spool_at"]) - timedelta(seconds=_paused(t)) >= timedelta(hours=hours)


def _runner_down(rec, t, now):
    """The runner is down: the ticket waits, spends nothing and its clock stops. Once the outage has lasted
    OUTAGE_ASK_HOURS, the owner gets one item for the implementation. Raises FactoryError: advance logs the reason."""
    task, since = t.get("runner_down") or (None, None)
    if task != t["spool_task"]:
        since = store.iso(now)
        t["runner_down"] = [t["spool_task"], since]
        feature._write_feature(rec, _rel)
    if now - _when(since) >= timedelta(hours=OUTAGE_ASK_HOURS) and not rec.get("runner_down_ask"):
        folder = config.get("fixlane.runner_state") or DEFAULT_RUNNER_STATE
        item = store.add_ask_item(
            rec["project"], "action", f"Isolated runner down: {rec['id']} waits since {since[:10]}", "Runner down",
            f"The isolated tickets of {rec['id']} ({rec['repo']}) wait: the sandboxed runner's heartbeat "
            f"({folder}/seen) has been more than {RUNNER_STALE_MINUTES} minutes old since {since[:16]} UTC. They spend "
            "no attempt while it is down. Restart the runner, or return a ticket by hand with "
            f"`factory implement result {rec['id']} <pos>`.",
            [["restart", "I restarted the runner"], ["wait", "Keep waiting"]], "restart",
            "No isolated build starts while the runner is down", sender="implement", thread=None)
        rec["runner_down_ask"] = item["id"]
        _event(rec, f"isolated runner down since {since[:16]}: ask {item['id']} filed")
        feature._write_feature(rec, _rel)
    raise FactoryError(f"the isolated runner is down since {since[:16]}; the ticket waits and spends nothing")


def _close_runner_ask(rec):
    """Resolve the owner item about a runner outage, if one is open. True when the record changed."""
    ask = rec.pop("runner_down_ask", None)
    if ask:
        try:
            store.resolve_item(ask)
        except FactoryError:
            pass  # the owner already answered it
    return bool(ask)


def _runner_back(rec, t, now, alive):
    """No outage on this look: add the last outage's length to the spool task's paused time, and resolve the owner
    item when the heartbeat was read fresh (alive). Writes the record when it changed."""
    down = t.pop("runner_down", None)
    if down and down[0] == t["spool_task"]:
        t["spool_paused"] = [down[0], _paused(t) + (now - _when(down[1])).total_seconds()]
    if (alive and _close_runner_ask(rec)) or down:
        feature._write_feature(rec, _rel)


def _read_marker(path):
    """(text, mtime) of one small file of the runner's marker, or None when it cannot be trusted."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != RUNNER_UID or st.st_nlink != 1 or st.st_size > 64:
            return None
        return os.read(fd, 64).decode("utf-8"), st.st_mtime
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


def _marker_time(text):
    """A finite unix time, or ValueError."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def _runner_view(task_id, now):
    """What the runner's marker says about a task: ("outage",), ("queued",), ("started", unix time, heartbeat read
    fresh), ("done", mtime), or None when it says nothing that can be trusted. A started task whose runner went down
    is an outage too: the runner retries it when it is back."""
    if task_id.startswith(".") or not re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
        return None
    folder = os.path.expanduser(config.get("fixlane.runner_state") or DEFAULT_RUNNER_STATE)
    record = os.path.join(folder, "tasks", task_id)
    try:
        os.lstat(record)
        present = True
    except FileNotFoundError:
        present = False
    except OSError:
        return None
    def heartbeat():  # "fresh", "stale", or None when seen cannot be trusted
        seen = _read_marker(os.path.join(folder, "seen"))
        if seen is None:
            return None
        return "stale" if now.timestamp() - _marker_time(seen[0]) > RUNNER_STALE_MINUTES * 60 else "fresh"

    try:
        if present:
            read = _read_marker(record)
            if read is None:
                return None
            words = read[0].split()
            if words == ["done"]:
                return ("done", read[1])
            n, started = words
            if int(n) < 0:
                return None
            if int(n):
                at, beat = _marker_time(started), heartbeat()
                return ("outage",) if beat == "stale" else ("started", at, beat == "fresh")
            _marker_time(started)  # "0 <t>": not picked up
        beat = heartbeat()
        return None if beat is None else ("outage",) if beat == "stale" else ("queued",)
    except ValueError:
        return None


def _pickup(rec, t):
    """One look at t's spool task. A gate-checked patch makes the ticket built; a refusal, or no readable verdict
    in fixlane.TIMEOUT_HOURS (an unreadable one waits until then), holds it invalid, which sends it back as a new
    spool task (then a fresh one, then the owner). With no verdict file, the runner's marker sets the clock: an
    outage stops it (one owner item after OUTAGE_ASK_HOURS), a queued task has QUEUE_CAP_HOURS, a started one the
    timeout from its start, a finished one DONE_GRACE_MINUTES; no trusted marker means the timeout from spool_at.
    The judged task folder is removed. Returns a line for advance, or None while the build runs; raises
    FactoryError, leaving the ticket waiting, when the verdict cannot be looked at or the runner is down. The
    caller holds the record lock."""
    task_id, base, pos = t["spool_task"], t["spool_base"], t["position"]
    now = datetime.now(timezone.utc)
    verdict = os.path.join(fixlane.get_spool_dir(), *VERDICT_DIR, f"{task_id}.json.result.json")
    if os.path.lexists(verdict):
        gate_uid = fixlane.user_uid("fixlane.gate_user", "fixgate")
        if gate_uid is None:  # a config mistake: wait, never spend the ticket's attempts on it
            raise FactoryError(f"fixlane.gate_user {config.get('fixlane.gate_user', 'fixgate')!r} is no user")
        # Only the gate writes there; its uid on the file still guards against a deploy that left the folder
        # writable for the agent. lstat names the reason; the read checks the same on the file it opened.
        try:
            st = os.lstat(verdict)
        except OSError as e:
            raise FactoryError(f"cannot read the gate verdict: {e}") from e
        if st.st_uid != gate_uid or st.st_nlink != 1:
            why = (f"the gate verdict file is not the gate user's own (uid {st.st_uid}, {st.st_nlink} links, "
                   f"expected uid {gate_uid}, 1 link)")
        else:
            res = fixlane._safe_read_task_json(verdict, MAX_VERDICT_BYTES, owner_uid=gate_uid)
            if res is None and not _timed_out(t, now):  # unreadable for now: waits like a silent build, spends nothing
                return None
            why = _verdict_problem(res, task_id, base)
            if why is None and res["decision"] == "pr":
                def put(dst_patch, dst_result):
                    for dst, text in ((dst_patch, res["patch"]), (dst_result, res.get("result_md") or "")):
                        with open(dst, "w", encoding="utf-8") as f:
                            f.write(_utf8(text))
                model = res.get("model") if isinstance(res.get("model"), str) else ""
                _built(rec, t, put, _utf8(model).strip())  # removes the judged task folder
                return f"t{pos} built by the isolated builder"
            if why is None:
                reasons = res.get("reasons") if isinstance(res.get("reasons"), list) else []
                why = "the gate refused the patch: " + ("; ".join(_utf8(r)[:200] for r in reasons[:5]) or "no reason given")
    else:  # failed.txt is not read: the agent writes it, so it could end a task the gate is judging, and its
        # text would reach the next builder's brief. A failed build ends at the timeout.
        view = _runner_view(task_id, now)
        kind = view[0] if view else None
        why = f"the isolated builder sent no result in {fixlane.TIMEOUT_HOURS} h"
        if kind == "outage":
            _runner_down(rec, t, now)
        _runner_back(rec, t, now, kind == "queued" or (kind == "started" and view[2]))
        if kind == "queued":
            expired = _timed_out(t, now, QUEUE_CAP_HOURS)
            why = f"the isolated runner did not pick the task up in {QUEUE_CAP_HOURS} h"
        elif kind == "started":
            expired = now.timestamp() - view[1] - _paused(t) >= fixlane.TIMEOUT_HOURS * 3600
        elif kind == "done":
            expired = now.timestamp() - view[1] >= DONE_GRACE_MINUTES * 60
            why = "the isolated build ended without a gate verdict"
        else:
            expired = _timed_out(t, now)
        if not expired:
            return None
    t.pop("spool_task")
    msg = _hold(rec, t, "invalid", base, reason=why)
    _drop_task(task_id)  # after the record is saved; a runner that has not started it never builds it now
    return msg


# ---------- merge: apply each built ticket onto the integration branch ----------
# Threat model: agents run as the same OS user as the factory, so nothing here stops a determined one. It stops a
# careless or prompt-injected agent from steering the merge through state it leaves on disk: every merge works in a
# fresh clone made from the remote in a new temporary folder and deleted afterwards, so no folder an agent could
# have written between runs is ever read. PATH for git and gh is trusted, as everywhere else in the factory.

CLONE_URL = "https://github.com/{repo}.git"
# Every git call of the merge: hooks, fsmonitor and any configured credential helper off, a fixed identity, and
# the gh CLI as the only credential helper.
GIT_CFG = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=user",
           "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
           "-c", "commit.gpgsign=false", "-c", "user.name=factory", "-c", "user.email=factory@localhost",
           "-c", "core.attributesFile=/dev/null", "-c", "advice.graftFileDeprecated=false")
# No system or user git config or attributes: they could hold url rewrites, filters, helpers or a merge driver
# (`* merge=union` would merge a real conflict silently); the attributes file is read even with no config. No
# replace refs or grafts either: they could swap the commits the merge checks out or reads (GIT_NO_REPLACE_OBJECTS
# does not turn grafts off, an empty graft file does).
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull, "GIT_ATTR_NOSYSTEM": "1"}
FACTORY_AUTHOR = "factory <factory@localhost>"
MAX_SEND_BACKS = 1  # per kind: 1 send-back to the builder; then 1 fresh builder per ticket before asking the owner
SEND_BACK_MSG = {
    "conflict": "Implementation {id} t{pos}: your patch no longer applies to the integration branch `{base}` of "
                "{repo}. Conflicting files: {files}.\nThe branch is now at {tip}. Fetch it (`git fetch origin {base}`), "
                "rebase your branch on origin/{base}, resolve the conflicts and rerun your checks.",
    "invalid": "Implementation {id} t{pos}: your patch cannot be merged into the integration branch `{base}` of "
               "{repo}: {reason}.\nThe branch is now at {tip}. Fetch it (`git fetch origin {base}`), check that your "
               "branch holds your commits on top of origin/{base} and that they change something the branch does "
               "not have yet, and rerun your checks.",
}
SEND_BACK_TAIL = (
    " Never push, open a PR or merge.\nReturn the work with `git format-patch origin/{base} --stdout > <patch file>`, "
    "an updated RESULT.md and `factory implement result {id} {pos} --patch <absolute patch path> --result <absolute "
    "RESULT.md path> --model <your model id>`."
)
HISTORY = {"conflict": "conflicts", "invalid": "invalid"}  # the ticket list that keeps each send-back


def _git(cwd, *args):
    # Every repo_dir here is a fresh clone this module made from CLONE_URL in a new temporary folder (_fresh_clone):
    # its config is git's default, never one a tenant or an agent wrote, so no remote URL token or extraHeader is in it.
    # No global or system config is read (GIT_ENV). The only credential is gh's: on an added instance, its own token.
    base = sources.gh_env() or os.environ
    env = {k: v for k, v in base.items() if not k.startswith("GIT_")} | GIT_ENV
    try:
        return subprocess.run(["git", "-C", cwd, *GIT_CFG, *args], capture_output=True, text=True, check=True,
                              timeout=300, env=env).stdout
    except subprocess.CalledProcessError as e:
        lines = (e.stderr or e.stdout or "").strip().splitlines()
        why = next((ln for ln in lines if ln.startswith(("fatal:", "error:"))), lines[-1] if lines else None)
        raise FactoryError(f"git {args[0]} failed: {why or f'exit {e.returncode}'}") from e
    except subprocess.TimeoutExpired as e:
        raise FactoryError(f"git {args[0]} timed out") from e


def _fresh_clone(rec, repo_dir):
    """Clone only the integration branch from the remote into repo_dir, a new folder. Returns the tip sha. Full
    history: the crash-after-push check reads every commit since branch_sha."""
    _git(os.path.dirname(repo_dir), "clone", "-q", "--no-tags", "--single-branch", "--branch", _branch(rec["id"]),
         CLONE_URL.format(repo=rec["repo"]), repo_dir)
    # Wins over every .gitattributes in the tree, including one an earlier ticket merged: plain text merges only.
    os.makedirs(os.path.join(repo_dir, ".git", "info"), exist_ok=True)
    with open(os.path.join(repo_dir, ".git", "info", "attributes"), "w", encoding="utf-8") as f:
        f.write("* merge=text\n")
    return _git(repo_dir, "rev-parse", "HEAD").strip()


def _what(kind, entry):
    return f"conflict on {', '.join(entry['files']) or 'unknown files'}" if kind == "conflict" \
        else f"invalid patch ({entry['reason']})"


def _record_unsent(rec, t, prefix, msg):
    """Mark t unsent and persist the event once per distinct error so advance retries on the next run."""
    was_unsent = t.get("unsent")
    t["unsent"] = True
    if _last_event(rec, prefix) != msg:
        _event(rec, msg)
        feature._write_feature(rec, _rel)
    elif not was_unsent:
        feature._write_feature(rec, _rel)
    return msg


def _send_back(rec, t):
    """Ask the ticket's builder for a new patch, through the send-agent gate (one key per kind and attempt). A
    blocked or failed send leaves the ticket conflict or invalid with the reason, and advance sends it again later."""
    iid, pos, kind = rec["id"], t["position"], t["status"]
    hist = t[HISTORY[kind]]
    last = hist[-1]
    fields = dict(id=iid, pos=pos, repo=rec["repo"], base=_branch(iid), tip=last["tip"],
                  files=", ".join(last.get("files", [])) or "unknown", reason=last.get("reason"))
    text = (SEND_BACK_MSG[kind] + SEND_BACK_TAIL).format(**fields)
    if t.get("fresh_attempt"):
        text += f" Add `--attempt {t['fresh_attempt']}` to that command."
    what = _what(kind, last)
    key, title, context = f"t{pos}:{kind}:{len(hist)}", f"Send {iid} t{pos} back to its builder", f"{rec['repo']}#{t['issue']} {what}"
    try:
        # The way the ticket was built, not the config now: a repo taken out of implement.isolated has no thread to
        # message for a ticket built in the sandbox. The isolated builder keeps nothing between tasks: a new task
        # carries the failure.
        if str(t.get("run_id") or "").startswith("spool:"):
            note = f"\n\nA previous build of this ticket failed: {what}. Your source tree is the integration branch now."
            t["run_id"] = _gated(rec, key, title, context, lambda: _spool_task(rec, t, note))
        else:
            _gated_send(rec, key, title, context, t["run_id"], text)
    except FactoryError as e:
        return _record_unsent(rec, t, f"t{pos} {kind} message not sent:", f"t{pos} {kind} message not sent: {e}")
    t.pop("unsent", None)
    _event(rec, f"t{pos} sent back to its builder ({t['run_id']}) for a new patch on {last['tip'][:12]}")
    feature._write_feature(rec, _rel)
    return f"t{pos} {what}: sent back to its builder"


def _handoff_block(rec, t, kind):
    """Short handoff block for a fresh builder: ticket, branch, tip, failure history, and no old thread note."""
    iid, pos = rec["id"], t["position"]
    last = t[HISTORY[kind]][-1]
    entries = []
    for k, key in HISTORY.items():
        for idx, e in enumerate(t.get(key) or []):
            entries.append((e.get("at", ""), idx, k, e))
    entries.sort(key=lambda x: (x[0], x[1]))
    failures = [f"- attempt {n}: {_what(k, e)} (at {e['tip'][:12]})" for n, (_, _, k, e) in enumerate(entries, 1)]
    return "\n".join([
        "",
        f"Handoff for ticket t{pos} (#{t['issue']} {t['title']}):",
        f"- Integration branch: `{_branch(iid)}`",
        f"- Base tip: {last['tip']}",
        "- Previous failures:",
        *failures,
        "Note: the previous builder's thread is not available; start from the branch.",
    ])


def _launch_fresh_builder(rec, t):
    """Launch one fresh builder for a ticket that failed its send-back, through the send-agent gate. A blocked or
    failed launch, or no free builder slot, leaves the ticket conflict or invalid with the reason, and advance
    retries on the next run."""
    iid, pos, kind = rec["id"], t["position"], t["status"]
    hist = t[HISTORY[kind]]
    last = hist[-1]
    what = _what(kind, last)
    # The ticket is already saved as held: every failure here (bad config, no slot, gate, launcher) must leave the
    # unsent retry marker, or no later advance would ever pick it up again.
    try:
        if _free_slots(rec) <= 0:
            raise FactoryError("no free builder slot")
        token = secrets.token_hex(4)
        key, title, context = (f"t{pos}:{kind}:{len(hist)}:fresh", f"Launch a fresh builder for {iid} t{pos}",
                               f"{rec['repo']}#{t['issue']} {what}")
        if _isolated(rec):  # every isolated build starts fresh: this one also carries the failure history
            held = None
            run_id = _gated(rec, key, title, context, lambda: _spool_task(rec, t, "\n" + _handoff_block(rec, t, kind)))
        else:
            held = versions.instructions(BUILD_SKILL, BUILD_AGENT)  # before the launch: a failure launches nothing
            brief = (_ticket_brief(rec, t) + _handoff_block(rec, t, kind)
                     + f"\nAdd `--attempt {token}` to every `factory implement result` command you run for this "
                     "ticket: a result without it is refused.")
            run_id = _gated_launch(rec, key, title, context, brief, f"implement {iid} t{pos}: fresh",
                                   f"{iid}-t{pos}-fresh")
    except Exception as e:
        return _record_unsent(rec, t, f"t{pos} {kind} fresh builder not launched:",
                              f"t{pos} {kind} fresh builder not launched: {e}")
    t["run_id"] = run_id
    t["fresh_run_id"] = run_id
    t["fresh_attempt"] = token  # isolated too: a T3 builder from before the repo went isolated must stay fenced
    t["status"] = "building"
    t["instructions"] = held
    rec["stage"] = "building"
    t.pop("unsent", None)
    _event(rec, f"t{pos} launched fresh builder ({run_id}) on {last['tip'][:12]}")
    feature._write_feature(rec, _rel)
    return f"t{pos} {what}: launched fresh builder"


def _retry_hold(rec, t):
    """Retry a previously blocked send-back or fresh builder launch for a held ticket."""
    hist = t.get(HISTORY[t["status"]], [])
    if len(hist) <= MAX_SEND_BACKS:
        return _send_back(rec, t)
    return _launch_fresh_builder(rec, t)


def _hold(rec, t, kind, tip, **entry):
    """Mark the ticket conflict or invalid, then send it back to its builder, launch one fresh builder after
    MAX_SEND_BACKS, or ask the owner after that."""
    iid, pos = rec["id"], t["position"]
    t["status"] = kind
    hist = t.setdefault(HISTORY[kind], [])
    hist.append({"at": store.now_iso(), **entry, "tip": tip})
    what = _what(kind, hist[-1])
    _event(rec, f"t{pos} {what} at {tip[:12]}")
    feature._write_feature(rec, _rel)
    if len(hist) <= MAX_SEND_BACKS:
        return _send_back(rec, t)
    if len(hist) == MAX_SEND_BACKS + 1 and not t.get("fresh_run_id"):
        return _launch_fresh_builder(rec, t)
    t.pop("unsent", None)
    title, label, why = (("Resolve the merge conflict", "Resolve conflict", f"conflicted {len(hist)} times with")
                         if kind == "conflict" else
                         ("Fix the invalid patch", "Fix patch", f"was invalid {len(hist)} times on"))
    fresh_note = ", and a fresh builder tried too" if t.get("fresh_run_id") else ""
    item = store.add_ask_item(
        rec["project"], "action", f"{title} of {iid} t{pos}: {t['title']}", label,
        f"Ticket t{pos} (#{t['issue']} on {rec['repo']}) {why} the integration branch {_branch(iid)} at "
        f"{tip[:12]}: {what}. Its builder already sent a new patch once{fresh_note}.\n"
        f"Fix the patch by hand and return it with `factory implement result {iid} {pos}"
        + (f" --attempt {t['fresh_attempt']}" if t.get("fresh_attempt") else "")
        + " --model <your model id>`, or drop the ticket.",
        [["rebase", "Fix by hand"], ["drop", "Drop the ticket"]],
        "rebase", f"The builder's new patch hit the same problem: {what}", sender="implement", thread=None,
    )
    t["ask_id"] = item["id"]
    _event(rec, f"t{pos} {kind} again: ask {item['id']} filed")
    feature._write_feature(rec, _rel)
    return f"t{pos} {what} again: ask {item['id']} filed"


def _merge_one(rec, t):
    """Apply one built ticket's patch onto the integration branch in a fresh temporary clone, commit, push that
    branch only, close the issue and mark it merged; a conflict or an invalid patch sends the ticket back. The
    temporary clone is deleted in every case. The caller holds the record lock."""
    tmp = tempfile.mkdtemp(prefix="factory-merge-")
    try:
        return _merge_in(rec, t, os.path.join(tmp, "repo"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _merge_in(rec, t, repo_dir):
    iid, pos, branch = rec["id"], t["position"], _branch(rec["id"])
    subject = f"t{pos}: {t['title']} (#{t['issue']})"
    tip = _fresh_clone(rec, repo_dir)
    # A crash after the push left the factory's commit on the branch: do not apply it a second time.
    log = _git(repo_dir, "log", "--format=%H%x09%an <%ae>%x09%s", f"{rec['branch_sha']}..HEAD").splitlines() \
        if rec.get("branch_sha") else []
    sha = next((ln.split("\t", 1)[0] for ln in log if ln.split("\t", 1)[1] == f"{FACTORY_AUTHOR}\t{subject}"), None)
    if sha is None:
        try:  # parses the patch only, so a broken patch is told apart from one that conflicts
            numstat = _git(repo_dir, "apply", "--numstat", t["patch"]).splitlines()
        except FactoryError as e:
            return _hold(rec, t, "invalid", tip, reason=str(e))
        if not numstat:
            return _hold(rec, t, "invalid", tip, reason="the patch changes no file")
        try:
            _git(repo_dir, "apply", "--3way", "--index", t["patch"])
        except FactoryError:
            files = _git(repo_dir, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--diff-filter=U").split() \
                or [ln.split("\t")[-1] for ln in numstat]
            return _hold(rec, t, "conflict", tip, files=list(dict.fromkeys(files)))
        if not _git(repo_dir, "diff", "--cached", "--name-only").strip():
            return _hold(rec, t, "invalid", tip, reason="the branch already has every change of the patch")
        _git(repo_dir, "commit", "-q", "-m", subject)
        # The explicit URL, never a remote name: the clone's config picks no push target. Never forced.
        _git(repo_dir, "push", "-q", CLONE_URL.format(repo=rec["repo"]), f"HEAD:refs/heads/{branch}")
        sha = _git(repo_dir, "rev-parse", "HEAD").strip()
    t["status"], t["merged_sha"] = "merged", sha
    _event(rec, f"t{pos} merged into {branch} at {sha[:12]}")
    feature._write_feature(rec, _rel)
    try:
        feature._gh("issue", "close", str(t["issue"]), "-R", rec["repo"], "--comment", f"Merged into `{branch}` at {sha}.")
    except FactoryError as e:  # the merge stands; the owner closes the issue
        _event(rec, f"t{pos} issue #{t['issue']} not closed: {e}")
        feature._write_feature(rec, _rel)
        return f"t{pos} merged at {sha[:12]}; issue #{t['issue']} not closed: {e}"
    return f"t{pos} merged at {sha[:12]}"


def merge(iid, pos):
    """merge ID POS: merge one built ticket now (advance does it for every built ticket)."""
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] not in ("filed", "building"):
            raise FactoryError(f"implementation {iid} is {rec['stage']}, merge needs filed or building")
        t = next((t for t in rec["tickets"] if t["position"] == pos), None)
        if t is None:
            raise FactoryError(f"implementation {iid} has no ticket t{pos}")
        if t["status"] != "built":
            raise FactoryError(f"{iid} t{pos} is {t['status']}, merge needs built")
        msg = _merge_one(rec, t)
    sync_plan(rec)
    return rec, msg


# ---------- closeout: the integration PR, the review loop and the spec check ----------
# The pipeline never merges the PR: when the review is clean and the spec check passed, it asks the owner to.

REVIEW_BRIEF = (
    "Follow the factory-reviewer agent and the factory-policies skill.\n"
    "Work in a clone of https://github.com/{repo} at {work_repo} (clone it there if missing).\n\n"
    "Implementation {id} (project: {project}): PR #{pr} on {repo} merges the integration branch `{branch}`, built "
    "from spec issue #{spec} in {n} tickets.\n"
    "Run the review loop from the factory-policies skill on PR #{pr} of {repo}; when a round is clean, post the "
    "`factory/review=success` status on the exact head SHA; never merge.\n"
    "Then read the PR head (`gh pr view {pr} -R {repo} --json headRefOid`), run /prd-verify on PR #{pr} at that "
    "head with spec issue #{spec} (`gh issue view {spec} -R {repo}`) as the PRD, and record its verdict with "
    "`factory implement spec-check {id} --verdict pass|fail --sha <that headRefOid> --note \"<one line>\"`: pass "
    "only when every requirement of the spec is implemented. If it says the head moved, rerun /prd-verify on the "
    "new head; if it says the implementation is busy, wait a few seconds and rerun it unchanged."
)


def _note_once(rec, prefix, msg):
    """Log msg unless the last event with this prefix says the same, so a cron rerun blocked for the same reason
    adds nothing to the log."""
    if _last_event(rec, prefix) != msg:
        _event(rec, msg)
        feature._write_feature(rec, _rel)
    return msg


def _closeout(rec):
    """Every ticket is merged: open one PR from the integration branch to the default branch (open-pr gate), move to
    reviewing and launch the reviewer. The PR number is stored right after gh pr create, and a rerun with none
    stored adopts the open PR of the branch before creating one. The caller holds the record lock."""
    iid, repo, branch = rec["id"], rec["repo"], _branch(rec["id"])
    if not rec.get("pr"):
        product = store.find_project(rec["project"]).get("product")
        try:
            with levels.gate("open-pr", f"implement:{iid}:pr", product=product, project=rec["project"],
                             title=f"Open the integration PR of {iid}",
                             context=f"{branch} of {repo} into the default branch: {len(rec['tickets'])} merged "
                                     f"tickets of spec #{rec['spec']}."):
                pr = feature._open_feature_pr(rec, branch)
                if pr:  # adopted: it must target the default branch, as the one gh pr create opens does
                    base = (feature._gh_json("pr", "view", str(pr), "-R", repo, "--json", "baseRefName") or {}).get(
                        "baseRefName")
                    default = feature._gh("api", f"repos/{repo}", "--jq", ".default_branch").strip()
                    if base != default:
                        raise FactoryError(f"open PR #{pr} of {branch} targets {base!r}, not the default branch "
                                           f"{default!r}: close or retarget it")
                else:  # no --base: gh opens it against the repo's default branch
                    lines = [f"- t{t['position']} #{t['issue']} {t['title']}" for t in rec["tickets"]]
                    body = "\n".join([f"Implements spec #{rec['spec']} (implementation {iid}).", "", "Tickets:"] + lines)
                    url = feature._gh("pr", "create", "-R", repo, "--head", branch, "--title",
                                      f"[{iid}] Implement spec #{rec['spec']}", "--body", body).strip()
                    m = re.search(r"/pull/([0-9]+)$", url)
                    if not m:
                        raise FactoryError(f"gh pr create printed no PR URL: {url!r}")
                    pr = int(m.group(1))
                rec["pr"] = pr
                feature._write_feature(rec, _rel)
        except FactoryError as e:
            return _note_once(rec, "PR not opened:", f"PR not opened: {e}")
        _event(rec, f"opened PR #{rec['pr']} from {branch}")
    rec["stage"] = "reviewing"
    feature._write_feature(rec, _rel)
    return _review_step(rec)


def _run_ended(run_id):
    """A status read, not a launch: whether the run will not go on by itself (feature._stopped). A run the runner
    no longer knows counts as ended. Any other read error counts as still running, as in feature.py, so one
    flaky read never ends an advance --all pass; the next tick reads again."""
    try:
        return feature._stopped(runner.get().status(run_id))
    except Exception as e:
        return "unknown run" in str(e)


def _stall(rec, head, what):
    """File one owner item per head saying the review stalled, with what happened and the PR link."""
    if rec.get("stall_sha") == head:
        return
    feature._resolve_if_open(rec.get("stall_id"))
    iid, repo, pr = rec["id"], rec["repo"], rec["pr"]
    item = store.add_ask_item(
        rec["project"], "action", f"Review of PR #{pr} stalled: implementation {iid}", "Unblock the review",
        f"{what}\nPR: https://github.com/{repo}/pull/{pr}\nA push to the PR relaunches the reviewer on the new head "
        f"once this run has ended.",
        [["fix", "I push a fix to the PR"], ["close", "I close the PR, the implementation stops here"]],
        "fix", "Nothing moves until the PR changes", sender="implement", thread=None,
    )
    rec["stall_id"], rec["stall_sha"] = item["id"], head
    _event(rec, f"review stalled at {head[:12]}: {what} (ask {item['id']})")
    feature._write_feature(rec, _rel)


def _review_step(rec):
    """reviewing or done: launch the reviewer on a head it has not seen, move to done once the review is clean and
    the spec check passed on the current head, and file the merge ask once per head. A new head after done sends
    the record back to reviewing; a new head after the reviewer ended relaunches it. A failed spec check, or a
    reviewer that ended on the current head without done, files one owner item per head. The caller holds the
    record lock."""
    iid, repo, pr = rec["id"], rec["repo"], rec["pr"]
    head = feature._head_sha(repo, pr)
    if not head:
        raise FactoryError(f"PR #{pr} on {repo} has no head SHA")
    if rec["stage"] == "done":
        if head == rec.get("ask_sha"):
            return f"done: PR #{pr} waits for the owner to merge it (ask {rec['ask_id']})"
        rec["stage"], rec["review_sha"] = "reviewing", None
        feature._resolve_if_open(rec.get("ask_id"))  # it asked to merge an older head
        rec["ask_id"], rec["ask_sha"] = None, None  # a force-push back to that head needs a new ask
        _event(rec, f"PR #{pr} has a new head {head[:12]}: back to reviewing")
        feature._write_feature(rec, _rel)
    if rec.get("review_sha"):
        check = rec.get("spec_check") or {}
        clean = feature._review_clean(repo, head, pr_num=pr)
        passed = check.get("verdict") == "pass" and check.get("sha") == head
        if clean and passed:
            return _done(rec, head)
        spec = ("not recorded" if not check else check["verdict"] if check.get("sha") == head
                else f"{check['verdict']} on an older head {check['sha'][:12]}")
        status = f"reviewing PR #{pr} at {head[:12]}: review {'clean' if clean else 'not clean'}, spec check {spec}"
        if check.get("sha") == head and check["verdict"] == "fail":
            _stall(rec, head, f"The spec check failed on head {head[:12]}: {check['note']}")
        elif _run_ended(rec.get("review_run")):
            if head != rec["review_sha"]:  # the PR moved since the reviewer started: review the new head
                rec["review_sha"] = None
            else:
                _stall(rec, head, f"The reviewer run ended on head {head[:12]} with review "
                                  f"{'clean' if clean else 'not clean'} and spec check {spec}.")
        if rec.get("review_sha"):
            return status + (f" (stalled: ask {rec['stall_id']})" if rec.get("stall_sha") == head else "")
    # the first review, a blocked launch, a new push after done, or a new head after the reviewer ended
    # ponytail: no timeout, a run that never reports an end waits until the owner stops it; add a stall item if seen
    if rec.get("review_run") and not _run_ended(rec["review_run"]):  # one reviewer per PR at a time
        return f"reviewing PR #{pr} at {head[:12]}: waits for the previous reviewer run to end"
    brief = REVIEW_BRIEF.format(id=iid, project=rec["project"], repo=repo, pr=pr, branch=_branch(iid),
                                spec=rec["spec"], n=len(rec["tickets"]),
                                work_repo=os.path.join(store.path("work", iid), "repo"))
    try:  # one key per head: a new head is a new approval
        run_id = _gated_launch(rec, f"review:{head[:12]}", f"Launch the reviewer for {iid} PR #{pr}",
                               f"Review loop and spec check of PR #{pr} on {repo} (spec #{rec['spec']}).",
                               brief, f"implement {iid}: review", iid)
    except Exception as e:
        return _note_once(rec, "reviewer not launched:", f"reviewer not launched: {e}")
    rec["review_sha"], rec["review_run"] = head, run_id
    feature._resolve_if_open(rec.get("stall_id"))  # a stall on an older head is over
    rec["stall_id"], rec["stall_sha"] = None, None
    _event(rec, f"launched reviewer on PR #{pr} at {head[:12]} ({run_id})")
    feature._write_feature(rec, _rel)
    return f"PR #{pr}: launched reviewer at {head[:12]}"


def _done(rec, head):
    """Review clean and spec check passed on head: stage done, the merge ask filed once per head."""
    iid, repo, pr = rec["id"], rec["repo"], rec["pr"]
    rec["stage"] = "done"
    feature._resolve_if_open(rec.get("stall_id"))
    rec["stall_id"], rec["stall_sha"] = None, None
    if rec.get("ask_sha") != head:
        item = store.add_ask_item(
            rec["project"], "action", f"Merge PR #{pr}: implementation {iid} of spec #{rec['spec']}", "Merge PR",
            f"PR #{pr} on {repo} merges {_branch(iid)} ({len(rec['tickets'])} tickets) into the default branch. It "
            f"passed the review loop (factory/review=success) and the spec check on head {head[:12]}.\n"
            f"The factory never merges it: merge it on GitHub yourself.",
            [["merge", "I merge it on GitHub myself"], ["notnow", "Leave it open, the factory does nothing"]],
            "merge", "Review clean and spec check passed", sender="implement", thread=None,
        )
        rec["ask_id"], rec["ask_sha"] = item["id"], head
    _event(rec, f"PR #{pr} review clean and spec check passed at {head[:12]}: merge ask {rec['ask_id']}")
    feature._write_feature(rec, _rel)
    return f"PR #{pr} done at {head[:12]}: merge ask {rec['ask_id']}"


def spec_check(iid, verdict, sha, note):
    """Store the reviewer's /prd-verify verdict with the PR head it verified; only reviewing takes one, and only
    for the PR's current head, so a verdict on an older head never counts for a newer one."""
    if verdict not in ("pass", "fail"):
        raise FactoryError(f"--verdict must be pass or fail, not {verdict!r}")
    sha = _require_non_empty_str(sha, "--sha")
    note = _require_non_empty_str(note, "--note")
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] != "reviewing":
            raise FactoryError(f"implementation {iid} is {rec['stage']}, spec-check needs reviewing")
        head = feature._head_sha(rec["repo"], rec["pr"])
        if not head:
            raise FactoryError(f"PR #{rec['pr']} on {rec['repo']} has no head SHA")
        if sha != head:
            raise FactoryError(f"head moved to {head[:12]}: rerun /prd-verify on it")
        rec["spec_check"] = {"verdict": verdict, "note": note, "sha": head, "at": store.now_iso()}
        feature._resolve_if_open(rec.get("stall_id"))  # a new verdict ends a stall; a new fail files a new item
        rec["stall_id"], rec["stall_sha"] = None, None
        _event(rec, f"spec check {verdict} at {head[:12]}: {note}")
        feature._write_feature(rec, _rel)
    return rec, f"ok: {iid} spec check {verdict} at {head[:12]}"
