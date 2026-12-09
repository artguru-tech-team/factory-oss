"""Implement-spec pipeline: validate a spec's ticket decomposition, group it into build waves, and keep one
implementation record per spec in implement/<id>.json."""
import os
import re
import shlex
import shutil
from datetime import datetime, timedelta, timezone

from . import config, feature, levels, store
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


def _gated_launch(rec, key, title, context, brief, run_title, work_id):
    """Every agent launch of the pipeline: the send-agent level gate (key names the step, so one approval covers
    one launch), then the product budget (an approved ask passes it, as in feature.py), then the launch.
    Raises levels.ActionBlocked or FactoryError when it may not launch."""
    product = store.find_project(rec["project"]).get("product")
    with levels.gate("send-agent", f"implement:{rec['id']}:{key}", product=product, project=rec["project"],
                     title=title, context=context) as who:
        cap = feature._check_budget(product, allow_over=who == "owner")
        if cap and who != "owner":
            raise FactoryError(cap)
        return feature._launch(brief, run_title, work_id)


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
    lines += [f"  {t['position']}. [{t['status']}] {t['title']}" for t in rec.get("tickets") or []]
    lines += [f"  {e.get('at', '')} [{e.get('stage', '')}] {e.get('event', '')}" for e in rec.get("events") or []]
    return rec, "\n".join(lines)


def list_records():
    root = store.path(IMPLEMENT_DIR)
    ids = sorted((n[:-5] for n in os.listdir(root) if IID_RE.match(n[:-5]) and n.endswith(".json")),
                 key=lambda i: int(i[1:])) if os.path.isdir(root) else []
    rows = [r for r in (store.read(_rel(i), None) for i in ids) if isinstance(r, dict)]
    return rows, "\n".join(map(_line, rows)) or "no implementations"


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
    ph = store.set_units(rec["project"], name, *map(statuses.count, ("merged", "built", "conflict")))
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
    "`factory implement result {id} {pos} --patch <absolute patch path> --result <absolute RESULT.md path>`. If it "
    "says the implementation is busy, wait a few seconds and rerun it unchanged."
)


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


def _advance_one(iid):
    """Launch builders for ready tickets of one record; return (rec, message). Launch errors leave the ticket
    waiting and end the message with the reason."""
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        if rec["stage"] not in ("filed", "building"):
            raise FactoryError(f"implementation {iid} is {rec['stage']}, advance needs filed or building")
        free = _max_builders() - sum(t["status"] == "building" for t in rec["tickets"])
        todo = _ready(rec)[:max(free, 0)]
        launched, reasons = [], []
        for t in todo:
            pos = t["position"]
            brief = BUILD_TICKET_BRIEF.format(id=iid, pos=pos, project=rec["project"], repo=rec["repo"],
                                              issue=t["issue"], base=_branch(iid), branch=f"agent/impl-{iid}-t{pos}")
            try:
                t["run_id"] = _gated_launch(rec, f"t{pos}", f"Launch a builder for {iid} t{pos}",
                                            f"{rec['repo']}#{t['issue']} {t['title']}", brief,
                                            f"implement {iid} t{pos}", f"{iid}-t{pos}")
            except Exception as e:
                reasons.append(f"t{pos} not launched: {e}")
                if isinstance(e, levels.ActionBlocked) and e.level == "ask":
                    continue  # one ask per ticket, all filed in this run
                break
            t["status"], rec["stage"] = "building", "building"
            launched.append(f"t{pos}")
            _event(rec, f"launched builder for t{pos} ({t['run_id']})")
            feature._write_feature(rec, _rel)
        if reasons:
            for r in reasons:
                _event(rec, r)
            feature._write_feature(rec, _rel)
    sync_plan(rec)
    return rec, "\n".join([f"launched {', '.join(launched) or 'none'}"] + reasons)


def advance(iid=None, every=False):
    """advance ID, or --all for cron: every filed or building record, busy ones reported and skipped."""
    if not every:
        return _advance_one(iid)
    out, lines = [], []
    for r in list_records()[0]:
        if r.get("stage") not in ("filed", "building"):
            continue
        try:
            rec, msg = _advance_one(r["id"])
            out.append(rec)
        except FactoryError as e:
            msg = f"error: {e}"
        lines.append("\n".join(f"{r['id']}: {ln}" for ln in msg.splitlines()))
    return out, "\n".join(lines) or "no implementation to advance"


def result(iid, pos, patch, result_md):
    """Store a builder's patch and result paths on its ticket, mark it built and update the plan counts."""
    for path, what in ((patch, "patch"), (result_md, "result")):
        if not os.path.isfile(path):
            raise FactoryError(f"{what} file not found: {path}")
    with _lock(iid) as got:
        if not got:
            raise _busy(iid)
        rec = _read(iid)
        t = next((t for t in rec["tickets"] if t["position"] == pos), None)
        if t is None:
            raise FactoryError(f"implementation {iid} has no ticket t{pos}")
        if t["status"] != "building":
            raise FactoryError(f"{iid} t{pos} is {t['status']}, result needs building")
        # Copied into the factory home: the builder's worktree can be cleaned before the merge step reads them.
        # A subfolder of the builder's working folder, so a file written there is never copied onto itself.
        work = store.path("work", f"{iid}-t{pos}", "result")
        store.mkdir(work)
        t["patch"], t["result"] = os.path.join(work, "ticket.patch"), os.path.join(work, "RESULT.md")
        shutil.copyfile(patch, t["patch"])
        shutil.copyfile(result_md, t["result"])
        t["status"] = "built"
        _event(rec, f"t{pos} built: {t['patch']}")
        feature._write_feature(rec, _rel)
    sync_plan(rec)
    return rec, f"ok: {iid} t{pos} built"
