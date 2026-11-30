"""PR code review validation and storage in reviews.jsonl."""
import json
import re

from . import store
from .store import FactoryError

REL = "reviews.jsonl"
LENSES = ("adversarial", "coupling", "spec", "security", "money", "privacy", "hygiene")
VERDICTS = ("clean", "not-clean")
AXES = ("standards", "spec")
SEVERITIES = ("blocker", "important", "nit")
REVIEW_KEYS = ("verdict", "findings", "rules_wanted")
FINDING_KEYS = ("axis", "severity", "path", "line", "title", "body", "evidence")
MAX_TITLE_LEN = 120
MAX_TEXT_LEN = 4000  # body, evidence, path and each rules_wanted entry

REPO_RE = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
SHA_RE = re.compile(r"[0-9a-f]{40}")


def _require_non_empty_str(val, field, max_len=MAX_TEXT_LEN):
    """Return val when it is a non-blank, storable string of at most max_len characters,
    else raise FactoryError naming field."""
    if not isinstance(val, str) or not val.strip():
        raise FactoryError(f"{field}: must be a non-empty string")
    if len(val) > max_len:
        raise FactoryError(f"{field}: must be at most {max_len} characters")
    try:
        val.encode("utf-8")
    except UnicodeEncodeError:
        raise FactoryError(f"{field}: must be valid text (it holds a lone surrogate)")
    return val


def _check_keys(obj, expected_order, prefix=""):
    """Ensure obj has every expected key and no unknown keys."""
    for key in expected_order:
        if key not in obj:
            path = f"{prefix}.{key}" if prefix else key
            raise FactoryError(f"{path}: missing required field")
    extra = sorted(set(obj) - set(expected_order))
    if extra:
        path = f"{prefix}.{extra[0]}" if prefix else extra[0]
        raise FactoryError(f"{path}: unknown field")


def _validate_finding(item, index):
    """Validate one finding dict at findings[index] and return a clean copy."""
    prefix = f"findings[{index}]"
    if not isinstance(item, dict):
        raise FactoryError(f"{prefix}: must be an object")
    _check_keys(item, FINDING_KEYS, prefix)

    axis = item["axis"]
    if not isinstance(axis, str) or axis not in AXES:
        raise FactoryError(f"{prefix}.axis: must be one of {', '.join(AXES)}")

    severity = item["severity"]
    if not isinstance(severity, str) or severity not in SEVERITIES:
        raise FactoryError(f"{prefix}.severity: must be one of {', '.join(SEVERITIES)}")

    # null for a finding with no file, e.g. a spec requirement that is missing
    fpath = item["path"]
    if fpath is not None:
        fpath = _require_non_empty_str(fpath, f"{prefix}.path")

    line = item["line"]
    if line is not None and (type(line) is not int or line < 1):
        raise FactoryError(f"{prefix}.line: must be an integer >= 1 or null")

    title = _require_non_empty_str(item["title"], f"{prefix}.title", MAX_TITLE_LEN)

    body = _require_non_empty_str(item["body"], f"{prefix}.body")
    evidence = _require_non_empty_str(item["evidence"], f"{prefix}.evidence")

    return {
        "axis": axis,
        "severity": severity,
        "path": fpath,
        "line": line,
        "title": title,
        "body": body,
        "evidence": evidence,
    }


def validate_review(data):
    """Pure validator for a reviewer JSON verdict. Returns a clean copy or raises FactoryError."""
    if not isinstance(data, dict):
        raise FactoryError("review: must be a JSON object")
    _check_keys(data, REVIEW_KEYS)

    verdict = data["verdict"]
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        raise FactoryError(f"verdict: must be one of {', '.join(VERDICTS)}")

    raw_findings = data["findings"]
    if not isinstance(raw_findings, list):
        raise FactoryError("findings: must be a list")
    findings = [_validate_finding(item, i) for i, item in enumerate(raw_findings)]

    raw_rules = data["rules_wanted"]
    if not isinstance(raw_rules, list):
        raise FactoryError("rules_wanted: must be a list")
    rules_wanted = [_require_non_empty_str(r, f"rules_wanted[{i}]") for i, r in enumerate(raw_rules)]

    if verdict == "not-clean" and not findings:
        raise FactoryError("findings: a not-clean verdict needs at least one finding")
    if verdict == "clean":
        for i, item in enumerate(findings):
            if item["severity"] in ("blocker", "important"):
                raise FactoryError(
                    f"verdict: cannot be 'clean' with findings[{i}].severity={item['severity']!r}"
                )

    return {
        "verdict": verdict,
        "findings": findings,
        "rules_wanted": rules_wanted,
    }


def parse_repo_pr(target):
    """Parse '<owner/repo>#<pr>' into (repo, pr_int) or raise FactoryError."""
    if not isinstance(target, str) or "#" not in target:
        raise FactoryError(f"target: expected <owner/repo>#<pr>, got {target!r}")
    repo, _, pr_str = target.strip().partition("#")
    if not REPO_RE.fullmatch(repo):
        raise FactoryError(f"repo: expected owner/repo, got {repo!r}")
    if not re.fullmatch(r"[0-9]+", pr_str) or int(pr_str) < 1:
        raise FactoryError(f"pr: must be a positive integer, got {pr_str!r}")
    return repo, int(pr_str)


def _reject_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


def _reject_constant(token):
    raise ValueError(f"unexpected JSON constant {token!r}")


def _load_review_file(file_path):
    try:
        with open(file_path, encoding="utf-8") as f:
            return json.loads(f.read(), parse_constant=_reject_constant,
                              object_pairs_hook=_reject_duplicate_keys)
    except OSError as e:
        raise FactoryError(f"file: could not read {file_path!r}: {e.strerror or e}")
    except (UnicodeDecodeError, ValueError) as e:
        raise FactoryError(f"file: invalid JSON ({e})")


def record(target, sha, lens, model, file_path):
    """Validate inputs and review JSON, then append one record to reviews.jsonl under store.lock()."""
    repo, pr = parse_repo_pr(target)
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise FactoryError(f"sha: must be a 40-char lowercase hex SHA, got {sha!r}")
    if not isinstance(lens, str) or lens not in LENSES:
        raise FactoryError(f"lens: must be one of {', '.join(LENSES)}")
    model = _require_non_empty_str(model, "model").strip()

    raw = _load_review_file(file_path)
    validated = validate_review(raw)

    entry = {
        "at": store.now_iso(),
        "repo": repo,
        "pr": pr,
        "sha": sha,
        "lens": lens,
        "model": model,
        "review": validated,
    }
    with store.lock():
        store.append_line(REL, entry)
    return entry


def list_reviews(repo=None, pr=None):
    """Return stored reviews newest last, optionally filtered by repo and/or pr."""
    if repo is not None and not REPO_RE.fullmatch(repo):
        raise FactoryError(f"repo: expected owner/repo, got {repo!r}")
    if pr is not None and (type(pr) is not int or pr < 1):
        raise FactoryError(f"pr: must be a positive integer, got {pr!r}")
    rows = store.read_lines(REL)
    if repo is not None:
        rows = [r for r in rows if r.get("repo") == repo]
    if pr is not None:
        rows = [r for r in rows if r.get("pr") == pr]
    return rows
