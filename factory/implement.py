"""Implement-spec pipeline: validate a spec's ticket decomposition and group it into build waves."""
import re

from .review import _check_keys, _load_review_file, _require_non_empty_str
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
_FENCE_RE = re.compile(r"^```.*?^```[^\n]*$", re.MULTILINE | re.DOTALL)


def _sections(body):
    parts = _H2_RE.split(_FENCE_RE.sub("", body))  # a heading inside a code fence is not a section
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
