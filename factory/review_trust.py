"""Trust verification for CI-posted factory/review commit statuses."""
import re

from . import config, sources

WORKFLOW_PATH = ".github/workflows/review.yml"
REFUSAL_REASON = "factory/review is not from the CI review run for this head"
_RUN_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]*)"
)
# git refs hold no whitespace but may hold ; , | ) ]: read to the next space, then drop the writer's one trailing ;
_BASE_DESC_RE = re.compile(r"(?:^|[\s(\[,;|])base[:=]\s*(\S+)")


def reviewed_base(description):
    """Return the base branch recorded in a factory/review status description, or None."""
    if not isinstance(description, str) or not description:
        return None
    for m in _BASE_DESC_RE.finditer(description):
        base = re.sub(r"[;,|)\]]$", "", m.group(1))
        if base:
            return base
    return None


def base_mismatch_reason(description, current_base):
    """Return a refusal message if description records a base differing from current_base, else None."""
    rev_base = reviewed_base(description)
    if not rev_base:
        return None
    if not current_base or rev_base != current_base:
        return f"factory/review ran against base {rev_base!r}, not {current_base or 'unknown'!r}; re-run the review"
    return None


def _parse_run_url(repo, target_url):
    """Return the workflow run id when target_url matches https://github.com/<repo>/actions/runs/<id>."""
    if not isinstance(repo, str) or not isinstance(target_url, str):
        return None
    m = _RUN_URL_RE.fullmatch(target_url)
    if not m:
        return None
    url_repo, run_id = m.group(1), m.group(2)
    owner, _, name = url_repo.partition("/")
    if owner in (".", "..") or name in (".", ".."):
        return None
    if url_repo.lower() != repo.strip().lower():
        return None
    return run_id


def ci_review_ok(repo, pr_number, head_sha, creator, target_url, gh_json=None):
    """Return True iff a factory/review status on pr_number/head_sha came from a trusted CI review run."""
    trusted = config.review_creators(repo)
    if not trusted:
        return False
    login = creator.strip() if isinstance(creator, str) else ""
    if not login or login not in trusted:
        return False
    if type(pr_number) is not int or pr_number < 1:
        return False
    if not isinstance(head_sha, str) or not head_sha.strip():
        return False
    run_id = _parse_run_url(repo, target_url)
    if not run_id:
        return False

    gh = gh_json or sources.gh_json
    canonical_repo = repo.strip()
    try:
        run = gh("api", f"repos/{canonical_repo}/actions/runs/{run_id}")
    except Exception:
        return False
    if not isinstance(run, dict):
        return False
    # A not-clean or invalid review fails its run, so a success status pointing at that run is refused.
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return False
    if run.get("event") != "pull_request_target":
        return False
    wf_path = run.get("path")
    if not isinstance(wf_path, str) or wf_path.partition("@")[0] != WORKFLOW_PATH:
        return False
    pull_requests = run.get("pull_requests")
    if not isinstance(pull_requests, list):
        return False
    for pr in pull_requests:
        if not isinstance(pr, dict):
            continue
        if type(pr.get("number")) is not int or pr.get("number") != pr_number:
            continue
        head = pr.get("head")
        if isinstance(head, dict) and head.get("sha") == head_sha:
            return True
    return False
