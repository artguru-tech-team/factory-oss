"""Implement-spec pipeline: validate a spec's ticket decomposition, group it into build waves, and keep one
implementation record per spec in implement/<id>.json."""
import os
import re

from . import feature, store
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


def _launch_decompose(rec, note=""):
    brief = DECOMPOSE_BRIEF.format(
        id=rec["id"], project=rec["project"], repo=rec["repo"], spec=rec["spec"],
        work_repo=os.path.join(store.path("work", rec["id"]), "repo"),
        shapes=", ".join(SHAPES), max=MAX_TICKETS, aim=AIM_TICKETS,
    )
    return feature._launch(brief + note, f"implement {rec['id']}: decompose", rec["id"])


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
