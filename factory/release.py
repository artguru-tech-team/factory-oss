"""Daily release manager: release config, state, and product registry."""
import copy
import fnmatch
import json
import math
import os
import posixpath
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import cases, config, relay, screens, secrets, sources, store
from .store import FactoryError

_sleep = time.sleep
_monotonic = time.monotonic

GRACE_SAMPLES = 2

TUNIS = ZoneInfo("Africa/Tunis")

MIGRATION_GLOBS = ("**/migrations/**", "prisma/**", "supabase/migrations/**")
AUTH_GLOBS = ("**/auth/**", "**/middleware.*")
INFRA_GLOBS = (".github/workflows/**", "helm/**", "charts/**")
MONEY_GLOBS = ("**/payout*", "**/wallet*", "**/payment*", "**/checkout*", "**/fee[s_./-]*")

DEFAULT_RED = list(MIGRATION_GLOBS + AUTH_GLOBS + INFRA_GLOBS + MONEY_GLOBS)
_RED_KINDS = (
    ("migration", MIGRATION_GLOBS),
    ("money path", MONEY_GLOBS),
    ("auth", AUTH_GLOBS),
    ("infra", INFRA_GLOBS),
)


def _parse_utc(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _try_parse_utc(s: str) -> datetime | None:
    try:
        return _parse_utc(s)
    except (ValueError, TypeError):
        return None


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)

LOCKFILES = {
    "package-lock.json",
    "bun.lock",
    "bun.lockb",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements.txt",
    "poetry.lock",
    "go.sum",
}

ENV_VAR_RE = re.compile(r'(?:process\.env\.|getEnv\(["\']?)([A-Z0-9_]+)')


def _match_glob(path: str, pattern: str) -> bool:
    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch("/" + path, pattern)


def _has_test_file(files: list[str]) -> bool:
    for f in files:
        f_lower = f.lower()
        if "test" in f_lower or "spec" in f_lower or "__tests__" in f_lower:
            return True
    return False


def score_pr(
    pr: dict, red_paths: list[str] | None = None, yellow_paths: list[str] | None = None
) -> tuple[str, list[str]]:
    if red_paths is None:
        red_paths = []
    if yellow_paths is None:
        yellow_paths = []

    red_reasons: list[str] = []
    yellow_reasons: list[str] = []

    def _add(reasons: list[str], reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    if pr.get("filesComplete") is False:
        _add(red_reasons, "file list incomplete")

    if "risk:critical" in (pr.get("labels") or []):
        _add(red_reasons, "risk-review critical")

    files = pr.get("files") or []
    for f in files:
        for kind, globs in _RED_KINDS:
            if not any(_match_glob(f, pat) for pat in globs):
                continue
            # A built-in red kind that also matches a product yellow path is
            # yellow instead of red; explicit red_paths still win (see below).
            # Only infra (CI and deploy config) can be relaxed: a broad glob must never
            # hide a migration, money or auth change.
            yellow_glob = kind == "infra" and next((p for p in yellow_paths if _match_glob(f, p)), None)
            if yellow_glob:
                _add(yellow_reasons, f"{kind} (yellow path {yellow_glob})")
            else:
                _add(red_reasons, kind)

    for pattern in red_paths:
        if any(_match_glob(f, pattern) for f in files):
            _add(red_reasons, f"red path {pattern}")

    if (pr.get("changed") or 0) > 400:
        _add(yellow_reasons, "over 400 changed lines")

    if not _has_test_file(files):
        _add(yellow_reasons, "no test file changed")

    patch = pr.get("patch") or ""
    for line in patch.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            for m in ENV_VAR_RE.finditer(line):
                _add(yellow_reasons, f"new env var {m.group(1)}")

    for f in files:
        if posixpath.basename(f) in LOCKFILES:
            _add(yellow_reasons, "dependency bump")

    if red_reasons:
        color = "red"
    elif yellow_reasons:
        color = "yellow"
    else:
        color = "green"

    return color, red_reasons + yellow_reasons


def release_score(scored: list[tuple[str, list[str]]]) -> str:
    red_count = 0
    yellow_count = 0
    for color, _ in scored:
        if color == "red":
            red_count += 1
        elif color == "yellow":
            yellow_count += 1

    if red_count > 0 or yellow_count >= 4:
        return "red"
    if yellow_count > 0:
        return "yellow"
    return "green"


RELEASE_REL = "release.json"

DEFAULT_RELEASE = {
    "products": {},
    "paused": {},
    "holds": {},
    "journal": [],
    "verdicts": {},
    "stale_asked": {},
    "shipped_prs": {},
    "versioned": {},
    "queue_actions": {},
    "queue_log": [],
    "queue_asked": {},
    "day_overrides": {},
    "day_override_used": [],
}

ALLOWED_FLOWS = ("release-branch", "gitflow", "pr", "factory")
ALLOWED_MODES = ("shadow", "live")


def _argv_ok(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) for x in v)


def _is_valid_check(c):
    if not isinstance(c, dict):
        return False
    name = c.get("name")
    kind = c.get("kind")
    if not isinstance(name, str) or not name:
        return False
    if kind == "http":
        url = c.get("url")
        return isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))
    if kind in ("errors", "business"):
        return _argv_ok(c.get("cmd")) and _argv_ok(c.get("baseline_cmd"))
    return False


def _is_valid_product(prod, name: str = ""):
    if not (
        isinstance(prod, dict)
        and isinstance(prod.get("repo"), str)
        and prod.get("flow") in ALLOWED_FLOWS
        and isinstance(prod.get("base"), str)
        and isinstance(prod.get("head"), str)
        and (prod.get("thread") is None or isinstance(prod.get("thread"), str))
        and isinstance(prod.get("red_paths"), list)
        and all(isinstance(x, str) for x in prod.get("red_paths"))
        and isinstance(prod.get("yellow_paths", []), list)
        and all(isinstance(x, str) for x in prod.get("yellow_paths", []))
        and isinstance(prod.get("project"), str)
        and prod.get("mode") in ALLOWED_MODES
    ):
        return False
    for k in ("display_name", "color", "short", "flow_label", "discord_secret"):
        if prod.get(k) is not None and not isinstance(prod[k], str):
            return False
    if prod.get("semver") is not None and not isinstance(prod["semver"], bool):
        return False
    cm = prod.get("comms")
    if cm is not None and not (isinstance(cm, dict) and all(
            isinstance(cm.get(k, []), list) and all(isinstance(x, str) and x.strip() for x in cm.get(k, []))
            for k in ("langs", "audiences", "internal_scopes"))
            and isinstance(cm.get("feature_emails", True), bool)):
        return False
    checks = prod.get("checks")
    if not isinstance(checks, list):
        return False
    for c in checks:
        if not _is_valid_check(c):
            c_name = c.get("name") if isinstance(c, dict) and c.get("name") else "<unnamed>"
            prod_name = name or prod.get("project") or "<unknown>"
            raise FactoryError(f"malformed check {c_name!r} in product {prod_name!r}")
    return True


def automation_url() -> str | None:
    """The dashboard's Develop queue link (config site.url), or None when it is not set."""
    base = config.get("site.url")
    return f"{base.rstrip('/')}/#/all/pipeline/flow/items/prs" if isinstance(base, str) and base.strip() else None


def close_comment() -> str:
    url = automation_url()
    return f"Closed from develop queue: {url}" if url else "Closed from develop queue"


def release():
    """release.json, refused unless it has the expected shape."""
    data = store.read(RELEASE_REL, copy.deepcopy(DEFAULT_RELEASE))
    ok = isinstance(data, dict)
    if ok:
        if "shipped_prs" not in data:
            data["shipped_prs"] = {}
        if "versioned" not in data:
            data["versioned"] = {}
        versioned = data["versioned"]
        if "queue_actions" not in data:
            data["queue_actions"] = {}
        if "queue_log" not in data:
            data["queue_log"] = []
        if "queue_asked" not in data:
            data["queue_asked"] = {}
        if "day_overrides" not in data:
            data["day_overrides"] = {}
        if "day_override_used" not in data:
            data["day_override_used"] = []
        products = data.get("products")
        paused = data.get("paused")
        holds = data.get("holds")
        journal = data.get("journal")
        verdicts = data.get("verdicts")
        stale_asked = data.get("stale_asked")
        shipped_prs = data.get("shipped_prs")
        queue_actions = data.get("queue_actions")
        queue_log = data.get("queue_log")
        queue_asked = data.get("queue_asked")
        day_overrides = data.get("day_overrides")
        ok = (
            isinstance(products, dict)
            and isinstance(paused, dict)
            and isinstance(holds, dict)
            and isinstance(journal, list)
            and isinstance(verdicts, dict)
            and isinstance(stale_asked, dict)
            and isinstance(shipped_prs, dict)
            and isinstance(queue_actions, dict)
            and isinstance(queue_log, list)
            and all(isinstance(x, dict) for x in queue_log)
            and isinstance(queue_asked, dict)
            and isinstance(versioned, dict)
            and all(isinstance(v, list) and all(isinstance(x, dict) for x in v) for v in versioned.values())
            and all(isinstance(k, str) and isinstance(v, list) for k, v in queue_asked.items())
            and isinstance(day_overrides, dict)
            and all(isinstance(k, str) and isinstance(v, dict) for k, v in day_overrides.items())
            and isinstance(data.get("day_override_used"), list)
        )
        if ok:
            for k, v in products.items():
                if not (isinstance(k, str) and _is_valid_product(v, k)):
                    ok = False
                    break
            for k, v in shipped_prs.items():
                if not (isinstance(k, str) and isinstance(v, list) and all(isinstance(x, int) for x in v)):
                    ok = False
                    break
            for k, v in queue_actions.items():
                if not (isinstance(k, str) and isinstance(v, dict) and "action" not in v):
                    ok = False
                    break
                for flag, val in v.items():
                    if flag == "applied":
                        if not (isinstance(val, dict) and all(isinstance(ak, str) and isinstance(av, str) for ak, av in val.items())):
                            ok = False
                            break
                    elif not isinstance(val, str):
                        ok = False
                        break
                if not ok:
                    break
    if not ok:
        raise FactoryError(f"{store.path(RELEASE_REL)} is not a release config: fix or restore it")
    return data


def save_release(data):
    store.write(RELEASE_REL, data)


_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _apply_meta(cur, a):
    """Display flags (name, colour, short id, flow label) and the comms block onto a product entry."""
    for key in ("display_name", "color", "short", "flow_label"):
        v = getattr(a, key, None)
        if v is not None:
            if key == "color" and not _HEX.match(v):
                raise FactoryError(f"--color must be a hex colour like #4670CF, got {v!r}")
            cur[key] = v
    for key in ("pr_cap", "cuts_per_day"):
        v = getattr(a, key, None)
        if v is not None:
            if v < 1:
                raise FactoryError(f"--{key.replace('_', '-')} must be 1 or more, got {v}")
            cur[key] = v
    ci_wf = getattr(a, "ci_workflow", None)
    if ci_wf is not None:
        if ci_wf.strip():
            cur["ci_workflow"] = ci_wf.strip()
        else:
            cur.pop("ci_workflow", None)
    semver = getattr(a, "semver", None)
    if semver is not None:
        cur["semver"] = bool(semver)
    discord_secret = getattr(a, "discord_secret", None)
    if discord_secret is not None:
        ds = discord_secret.strip()
        if ds:
            secrets.check_name(ds)
            cur["discord_secret"] = ds
        else:
            cur.pop("discord_secret", None)
    given = {k: getattr(a, f"comms_{k}", None) for k in ("langs", "audiences", "internal_scopes")}
    if any(v is not None for v in given.values()):
        comms = cur.setdefault("comms", {"langs": [], "audiences": [], "internal_scopes": []})
        for k, v in given.items():
            if v is not None:
                if any(not x.strip() for x in v):
                    raise FactoryError(f"--comms-{k.replace('_', '-')} values must not be empty")
                comms[k] = list(v)
    fe = getattr(a, "comms_feature_emails", None)
    if fe is not None:
        comms = cur.setdefault("comms", {"langs": [], "audiences": [], "internal_scopes": []})
        if not comms.get("langs"):
            raise FactoryError("--comms-feature-emails needs a comms product: set --comms-langs first")
        comms["feature_emails"] = fe == "on"


_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", re.ASCII)


def _check_repo(data, repo: str, name: str) -> None:
    if not _REPO_RE.fullmatch(repo) or any(part in (".", "..") for part in repo.split("/")):
        raise FactoryError(f"--repo must be OWNER/REPO (for example acme/app), got {repo!r}")
    for other, prod in data["products"].items():
        if other != name and prod.get("repo", "").lower() == repo.lower():
            raise FactoryError(f"repo {repo} is already used by product {other!r}")


def product_add(a):
    with store.lock():
        data = release()
        if a.name in data["products"]:
            raise FactoryError(f"product {a.name!r} already exists")
        _check_repo(data, a.repo, a.name)
        if a.flow not in ALLOWED_FLOWS:
            raise FactoryError(f"unknown flow {a.flow!r} (choose from {', '.join(ALLOWED_FLOWS)})")
        red_paths = list(a.red_path) if getattr(a, "red_path", None) else []
        entry = {
            "repo": a.repo,
            "flow": a.flow,
            "base": getattr(a, "base", None) or "develop",
            "head": getattr(a, "head", None) or "main",
            "thread": getattr(a, "thread", None),
            "red_paths": red_paths,
            "project": a.project,
            "mode": "shadow",
            "checks": [],
        }
        _apply_meta(entry, a)
        data["products"][a.name] = entry
        save_release(data)
    return entry, f"ok: product {a.name} added"


def product_set(a):
    with store.lock():
        data = release()
        if a.name not in data["products"]:
            raise FactoryError(f"unknown product {a.name!r}")
        cur = data["products"][a.name]
        if getattr(a, "thread", None) is not None:
            cur["thread"] = a.thread
        if getattr(a, "mode", None) is not None:
            if a.mode not in ALLOWED_MODES:
                raise FactoryError(f"unknown mode {a.mode!r} (choose from {', '.join(ALLOWED_MODES)})")
            cur["mode"] = a.mode
        if getattr(a, "repo", None) is not None:
            _check_repo(data, a.repo, a.name)
            if a.repo.lower() != cur["repo"].lower():
                # PR numbers restart in the new repo: drop state that holds the old repo's numbers.
                data["shipped_prs"].pop(a.name, None)
                data["versioned"].pop(a.name, None)
                data["queue_asked"].pop(a.name, None)
                ((data.get("queue") or {}).get("products") or {}).pop(a.name, None)
            cur["repo"] = a.repo
        if getattr(a, "red_path", None) is not None:
            cur["red_paths"] = list(a.red_path)
        if getattr(a, "yellow_path", None) is not None:
            cur["yellow_paths"] = list(a.yellow_path)
        _apply_meta(cur, a)
        save_release(data)
    return cur, f"ok: product {a.name} updated"


FACTORY_WAIT = "factory deploys all of main"


def par(fn, items):
    """fn over items on up to 6 threads, results in the order of items."""
    items = list(items)
    if len(items) < 2:
        return [fn(i) for i in items]
    with ThreadPoolExecutor(min(6, len(items))) as ex:
        return list(store.pmap(ex, fn, items))


def newest_green_sha(product: dict, limit: int = 30) -> tuple[str | None, str | None]:
    """Return (newest_green_sha, tip_sha) along product's base branch first-parent line.

    limit is a ceiling: the walk also stops where the first-parent line leaves the
    100-commit list, and at the first commit whose CI cannot be read (an unread commit
    is never reported as not green, so the caller falls back to the tip)."""
    repo = product["repo"]
    base = product.get("base", "develop")
    # The dated list mixes in PR-branch commits; the walk below keeps first parents only.
    commits = sources.gh_json("api", f"repos/{repo}/commits?sha={base}&per_page=100") or []
    if not isinstance(commits, list) or not commits:
        return (None, None)
    first = commits[0]
    tip_sha = first.get("sha") if isinstance(first, dict) else None
    if not tip_sha:
        return (None, None)
    by_sha = {c["sha"]: c for c in commits if isinstance(c, dict) and c.get("sha")}

    def parent_of(sha):
        parents = by_sha[sha].get("parents") or []
        return parents[0].get("sha") if isinstance(parents, list) and parents and isinstance(parents[0], dict) else None

    cur_sha: str | None = tip_sha
    seen: set[str] = set()
    steps = 0
    while cur_sha and cur_sha in by_sha and cur_sha not in seen and steps < limit:
        seen.add(cur_sha)
        steps += 1
        parent = parent_of(cur_sha)
        try:
            # A green commit over a failed parent may only have skipped the tests (a path filter):
            # it does not prove the parent's code, so the walk goes on below.
            if ci_green(product, cur_sha, require_checks=True) and _proves_parent(product, cur_sha, parent):
                return (cur_sha, tip_sha)
        except Exception:
            return (None, tip_sha)
        if not parent:
            break
        cur_sha = parent
    return (None, tip_sha)


def _ci_results(product: dict, sha: str) -> tuple[set[str], set[str]]:
    """(failed, passed) status contexts and check names of one commit. A name that both failed
    and passed (a rerun) counts as passed. Pending, cancelled and skipped are neither."""
    repo = product["repo"]
    status = sources.gh_json("api", f"repos/{repo}/commits/{sha}/status") or {}
    runs = (sources.gh_json("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs") or []
    results = [(s.get("context"), s.get("state")) for s in status.get("statuses") or []]
    results += [(r.get("name"), r.get("conclusion")) for r in runs]
    passed = {n for n, c in results if c == "success"}
    failed = {n for n, c in results if c in ("failure", "error", "timed_out")} - passed
    return failed, passed


def _proves_parent(product: dict, sha: str, parent: str | None) -> bool:
    """A green commit over a red parent proves the parent's code only when every check that failed
    on the parent passed here: a fix. A docs-only commit whose path filter skipped them proves nothing."""
    if not parent:
        return True
    failed, _ = _ci_results(product, parent)
    if not failed or ci_green(product, parent):  # ci_green excuses a Dependabot update job
        return True
    return failed <= _ci_results(product, sha)[1]


def _compare_commits(repo: str, base_ref: str, head_ref: str) -> tuple[dict, list[dict]]:
    """Read `compare/{base_ref}...{head_ref}`, paginating past GitHub's 250-commit limit."""
    compare = sources.gh_json("api", f"repos/{repo}/compare/{base_ref}...{head_ref}") or {}
    commits = compare.get("commits") or []
    total_commits = compare.get("total_commits", 0)
    if total_commits > len(commits):
        # One compare response stops at 250 commits: read them all again, 100 per page.
        commits = []
        for page in range(1, total_commits // 100 + 2):
            more = sources.gh_json("api", f"repos/{repo}/compare/{base_ref}...{head_ref}?per_page=100&page={page}")
            commits += (more or {}).get("commits") or []
        commits = list({c["sha"]: c for c in commits}.values())  # main moving between pages must not fake a full read
    if total_commits > len(commits):
        raise FactoryError(f"compare truncated: {len(commits)} of {total_commits} commits")
    return compare, commits


def unreleased_prs(product: dict, details: bool = True, base_sha: str | None = None) -> tuple[list[dict], str | None, list[str]]:
    """details=False builds each PR from the commit lookup alone: number, title and mergedAt, no labels, files or patch."""
    repo = product["repo"]
    base = product.get("base", "develop")
    flow = product.get("flow")
    if flow == "factory":
        live_dir = os.path.expanduser("~/factory-live")
        head = sources.run("git", "-C", live_dir, "rev-parse", "HEAD").strip()
    else:
        head = product.get("head", "main")

    if base_sha is None:
        base_commit = sources.gh_json("api", f"repos/{repo}/commits/{base}") or {}
        base_sha = base_commit.get("sha")
    _, commits = _compare_commits(repo, head, base_sha)

    unmapped_commits = []
    kept_pr_numbers = {}
    look = lambda c: sources.gh_json("api", f"repos/{repo}/commits/{c['sha']}/pulls") or []
    commit_pulls = par(look, commits) if not details else [look(c) for c in commits]  # the release plan stays sequential
    for c, pulls in zip(commits, commit_pulls):
        sha = c["sha"]
        commit_has_kept_pr = False
        for pr in pulls:
            if not pr.get("merged_at"):
                continue
            if pr.get("base", {}).get("ref") != base:
                continue
            kept_pr_numbers[pr["number"]] = pr
            commit_has_kept_pr = True
        parents = c.get("parents") or []
        if len(parents) == 1 and not commit_has_kept_pr:
            unmapped_commits.append(sha)

    prs = []
    for num, found in kept_pr_numbers.items():
        if not details:
            prs.append({"number": num, "title": found.get("title", ""), "mergedAt": found.get("merged_at", "")})
            continue
        pr_info = sources.gh_json("api", f"repos/{repo}/pulls/{num}")
        title = pr_info.get("title", "")
        merged_at = pr_info.get("merged_at", "")
        labels = [
            label["name"] if isinstance(label, dict) else str(label)
            for label in (pr_info.get("labels") or [])
        ]
        additions = pr_info.get("additions") or 0
        deletions = pr_info.get("deletions") or 0
        changed = additions + deletions
        changed_files = pr_info.get("changed_files") or 0

        files = []
        patches = []
        for page in range(1, 31):
            page_files = sources.gh_json(
                "api", f"repos/{repo}/pulls/{num}/files?per_page=100&page={page}"
            ) or []
            for item in page_files:
                if "filename" in item:
                    files.append(item["filename"])
                patch = item.get("patch")
                if patch:
                    patches.append(patch)
            if len(page_files) < 100:
                break

        files_complete = (len(files) == changed_files)
        patch_str = "\n".join(patches)

        prs.append({
            "number": num,
            "title": title,
            "mergedAt": merged_at,
            "labels": labels,
            "files": files,
            "changed": changed,
            "filesComplete": files_complete,
            "patch": patch_str,
        })

    prs.sort(key=lambda p: p["mergedAt"])
    return prs, base_sha, unmapped_commits


def decide(
    prs: list[dict],
    state: dict,
    product: str,
    ci_green: bool,
    now: datetime,
    unmapped: list[str] | int = 0,
    base_sha: str | None = None,
) -> dict:
    state = state or {}
    prod_cfg = (state.get("products", {}) or {}).get(product, {})
    flow = prod_cfg.get("flow")
    cap = prod_cfg.get("pr_cap") or 10
    cuts_per_day = prod_cfg.get("cuts_per_day") or 1
    now_utc = _now_utc(now)
    now_tunis = now_utc.astimezone(TUNIS)
    today_tunis = now_tunis.date()
    weekday_tunis = now_tunis.weekday()
    # an owner-approved override for today lifts the day rules (weekend wait, Friday bug/fix filter) and nothing else
    day_free = ((state.get("day_overrides") or {}).get(product) or {}).get("date") == today_tunis.isoformat()

    unmapped_list = unmapped if isinstance(unmapped, list) else []
    unmapped_count = len(unmapped_list) if isinstance(unmapped, list) else int(unmapped or 0)
    unmapped_reason = None
    if unmapped_count > 0:
        if unmapped_list:
            short_shas = [s[:7] for s in unmapped_list[:3]]
            sha_part = ", ".join(short_shas) + (", ..." if unmapped_count > 3 else "")
            unmapped_reason = f"{unmapped_count} commit(s) on develop without a PR ({sha_part}): not shipped"
        else:
            unmapped_reason = f"{unmapped_count} commit(s) on develop without a PR: not shipped"

    # Oldest first, except PRs the owner moved to the front (`factory release queue-action <repo>#<n> front`):
    # they come first, so they make the PR cap (and, on the factory, are the red that ships solo).
    repo = ((state.get("products", {}) or {}).get(product, {}).get("repo") or "").lower()
    fronted = {k.lower() for k, v in (state.get("queue_actions") or {}).items() if isinstance(v, dict) and "front" in v}
    prs_sorted = sorted(prs, key=lambda p: (f"{repo}#{p['number']}" not in fronted, p.get("mergedAt", "")))

    candidate_prs = []
    no_release_prs = []
    for p in prs_sorted:
        labels = p.get("labels") or []
        if "no-release" in labels:
            no_release_prs.append(p)
        else:
            candidate_prs.append(p)

    no_release_held = [{"number": p["number"], "reason": "no-release label"} for p in no_release_prs]

    def _score(ps: list[dict]) -> str:
        return release_score([(p.get("color", "green"), p.get("scoreReasons", [])) for p in ps])

    candidate_score = _score(candidate_prs)

    def _wait(reason: str, routine: bool = False) -> dict:
        """routine: the wait ends by itself (a weekend, today's release), so the release thread gets no notice."""
        v = {
            "verdict": "wait",
            "ship": [],
            "held": list(no_release_held),
            "reasons": [reason],
            "score": candidate_score,
            "baseSha": base_sha,
        }
        if routine:
            v["routine"] = True
        return v

    # 1. wait if no PRs left after dropping no-release
    if not candidate_prs:
        return _wait("nothing to release", routine=True)

    # 2. wait if paused[product] or paused["*"]
    paused = state.get("paused") or {}
    if paused.get(product) or paused.get("*"):
        return _wait("paused", routine=True)

    # 3. wait if a hold exists for product (reason names the hold's issue)
    holds = state.get("holds") or {}
    if product in holds:
        issue = holds[product].get("issue", "")
        return _wait(f"on hold: {issue}")

    # 4. wait if a journal "rolled-back" for product is under 24h old
    journal = state.get("journal") or []
    for entry in journal:
        if entry.get("product") == product and entry.get("event") == "rolled-back":
            at_str = entry.get("at")
            if at_str:
                at_dt = _try_parse_utc(at_str)
                if at_dt is None:
                    continue
                delta = now_utc - at_dt
                if timedelta(0) <= delta < timedelta(hours=24):
                    return _wait("rolled back under 24h ago", routine=True)

    # 5. one cut a day by default: wait if a journal "shipped" or "started" has today's Africa/Tunis date.
    # With cuts_per_day > 1: wait once that many cuts started or shipped today, or while today's last cut is open.
    today_events = _events_on(journal, product, today_tunis)
    cuts_today = max(sum(1 for _, ev in today_events if ev == ev_name) for ev_name in ("started", "shipped"))
    if cuts_per_day == 1:
        if any(ev in ("shipped", "started") for _, ev in today_events):
            return _wait("already released today", routine=True)
    else:
        if cuts_today >= cuts_per_day:
            return _wait("already released today", routine=True)
        if cuts_today and today_events[-1][1] not in CUT_FINISHED:
            return _wait("today's earlier release is still open", routine=True)

    # 6. wait if Saturday or Sunday (Africa/Tunis)
    if weekday_tunis in (5, 6) and not day_free:
        return _wait("weekend", routine=True)

    # 7. wait if not ci_green
    if not ci_green:
        return _wait("CI is not green")

    # 8. take the oldest `cap` PRs (default 10, the rest held: "over the N-PR cap"), whatever their colour
    held_reasons: dict[int, str] = {}
    for p in no_release_prs:
        held_reasons[p["number"]] = "no-release label"
    kept = candidate_prs[:cap]
    for p in candidate_prs[cap:]:
        held_reasons[p["number"]] = f"over the {cap}-PR cap"

    # 9. Friday: keep only green PRs labelled bug/fix; none -> wait
    if weekday_tunis == 4 and not day_free:
        friday_kept = []
        for p in kept:
            labels = p.get("labels") or []
            is_bug_or_fix = any(l in ("bug", "fix") for l in labels)
            if p.get("color") == "green" and is_bug_or_fix:
                friday_kept.append(p)
            else:
                held_reasons[p["number"]] = "Friday: only green bug/fix PRs"
        if not friday_kept:
            return _wait("Friday: no green bug/fix PR", routine=True)
        kept = friday_kept

    # Determine verdict & ship
    ship_prs = sorted(kept, key=lambda p: p.get("mergedAt", ""))  # cherry-pick in merge order
    verdict = "ship-all" if len(ship_prs) == len(prs) and unmapped_count == 0 else "cherry-pick"
    count = len(ship_prs)
    reds = sum(1 for p in ship_prs if p.get("color") == "red")
    if reds:
        colours = f"{reds} red"
    elif any(p.get("color") == "yellow" for p in ship_prs):
        colours = "green/yellow"
    else:
        colours = "all green"
    reasons = [f"{count} PR{'s' if count != 1 else ''}, {colours}"]

    if unmapped_reason:
        reasons.append(unmapped_reason)

    stall = None
    if flow == "factory" and (verdict != "ship-all" or _score(kept) == "red"):
        # Factory deploys all of main: it cannot cherry-pick or leave a PR behind.
        all_reds = [p for p in candidate_prs if p.get("color") == "red"]
        friday_held = [
            p["number"] for p in candidate_prs
            if weekday_tunis == 4 and not day_free
            and (p.get("color") != "green" or not {"bug", "fix"} & set(p.get("labels") or []))
        ]
        wait_reason = None
        if no_release_prs:
            wait_reason = f"{FACTORY_WAIT}: #{no_release_prs[0]['number']} has the no-release label"
        elif friday_held:
            wait_reason = f"{FACTORY_WAIT}: Friday, and #{friday_held[0]} is not a green bug/fix PR"
        elif unmapped_reason:
            wait_reason = f"{FACTORY_WAIT}: {unmapped_reason}"
        elif all_reds and len(candidate_prs) > 1:
            stall = all_reds[0]["number"]
            wait_reason = (
                f"{FACTORY_WAIT}: red #{stall} cannot ship alone "
                f"({len(candidate_prs)} PRs on main); needs a manual release"
            )
        if wait_reason:
            verdict = "wait"
            for p in ship_prs:
                held_reasons.setdefault(p["number"], wait_reason)
            ship_prs = []
            reasons = [wait_reason]
        else:
            # Only the yellow or 10-PR limits held PRs back: ship all of main as one release.
            verdict = "solo-red" if all_reds else "ship-all"
            ship_prs = candidate_prs
            held_reasons = {}
            reasons = [f"factory deploys all of main: {len(ship_prs)} PRs"]
            if len(ship_prs) > cap:
                reasons.append(f"over the {cap}-PR cap")
            if not all_reds and _score(ship_prs) == "red":
                reasons.append("4 or more yellows make this release red")

    ship = [p["number"] for p in ship_prs]
    ship_set = set(ship)

    # Build held in mergedAt ascending order
    held = []
    for p in prs_sorted:
        num = p["number"]
        if num not in ship_set and num in held_reasons:
            held.append({"number": num, "reason": held_reasons[num]})

    if ship_prs:
        score = _score(ship_prs)
    else:
        score = candidate_score

    out = {
        "verdict": verdict,
        "ship": ship,
        "held": held,
        "reasons": reasons,
        "score": score,
        "baseSha": base_sha,
    }
    if stall is not None:
        out["stall"] = stall
    return out


VALID_EVENTS = (
    "started",
    "shipped",
    "rolled-back",
    "rollback-failed",
    "held",
    "queue-merged",
    "queue-retargeted",
    "queue-closed",
    "queue-agent-sent",
    "versioned",
)


def _format_time(now: datetime | None = None) -> str:
    return store.iso(_now_utc(now))


def record(
    product: str,
    event: str,
    prs: list[int] | None = None,
    sha: str | None = None,
    note: str = "",
    now: datetime | None = None,
) -> dict:
    if event not in VALID_EVENTS:
        raise FactoryError(f"unknown event {event!r} (choose from {', '.join(VALID_EVENTS)})")
    # `versioned` decides what `release version` skips: a typo here would hide a real release for good.
    if event == "versioned" and not (re.fullmatch(r"[0-9a-f]{40}", sha or "") and _SEMVER_RE.fullmatch(note or "")):
        raise FactoryError("versioned needs --sha <full 40-character commit> and --note <X.Y.Z tag>")
    with store.lock():
        data = release()
        if product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        if product == "factory" and event == "started":
            pending = store.read("self-update.json", {})
            if isinstance(pending, dict) and pending.get("pending"):
                raise FactoryError("a self-update is in progress or interrupted; see factory self-update status")
        iso = _format_time(now)
        prs_list = [int(p) for p in (prs or [])]
        if event in ("shipped", "rolled-back"):
            last_started_idx = -1
            journal = data.get("journal", [])
            for idx, j_entry in enumerate(journal):
                if j_entry.get("product") == product and j_entry.get("event") == "started":
                    last_started_idx = idx
            held_prs = set()
            if last_started_idx != -1:
                for j_entry in journal[last_started_idx + 1:]:
                    if j_entry.get("product") == product and j_entry.get("event") == "held":
                        held_prs.update(j_entry.get("prs") or [])
            prs_list = [p for p in prs_list if p not in held_prs]
        # PR numbers mean nothing without their repo once a product moves: an entry about a shipped release
        # (rollback, reland) has that release's repo, everything else the product's repo of today
        undone = next((e for e in reversed(data["journal"]) if event not in ("started", "shipped") and e.get("product") == product
                       and e.get("event") == "shipped" and set(e.get("prs") or ()) & set(prs_list)), None)
        entry = {
            "at": iso,
            "product": product,
            "event": event,
            "prs": prs_list,
            "sha": sha,
            "note": note or "",
            "repo": undone.get("repo", "") if undone else data["products"][product].get("repo", ""),
        }
        if event == "rolled-back":
            data["holds"][product] = {"since": iso, "issue": note or ""}
        elif event == "rollback-failed":
            data["paused"][product] = True
        if event in ("shipped", "rolled-back"):
            prod_shipped = data.setdefault("shipped_prs", {}).setdefault(product, [])
            seen = set()
            deduped = []
            for p in prod_shipped + entry["prs"]:
                if p not in seen:
                    seen.add(p)
                    deduped.append(p)
            data["shipped_prs"][product] = deduped[-2000:]
        if event == "versioned":
            # Not a release step: kept only in `versioned`, so the trimmed journal (holds, waits, status
            # tails, the dashboard) never sees it.
            _set_versioned(data, product, sha, note or "", posted=True)
        else:
            data["journal"].append(entry)
            data["journal"] = data["journal"][-500:]
        save_release(data)
    return entry


def pause(product: str = "*") -> dict:
    with store.lock():
        data = release()
        if product != "*" and product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        data["paused"][product] = True
        save_release(data)
    return data["paused"]


def resume(product: str = "*") -> dict:
    with store.lock():
        data = release()
        if product != "*" and product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        data["paused"].pop(product, None)
        save_release(data)
    return data["paused"]


def override_ask(products: list[str], why: str, thread: str = "", now: datetime | None = None) -> dict:
    """Open the one kind of ask a day override accepts: option a = release these products today despite the
    weekend or Friday rule. The item carries release_override {products, date}; allow() checks it, not free text."""
    with store.lock():
        data = release()
        unknown = [p for p in products if p not in data.get("products", {})]
        if not products or unknown:
            raise FactoryError(f"unknown product(s): {', '.join(unknown) or '(none given)'}")
        day = _now_utc(now).astimezone(TUNIS).date().isoformat()
        names = ", ".join(products)
        project = data["products"][products[0]].get("project") or "release"
        return store.insert_ask_item(
            project, "action", f"Release {names} today ({day}) despite the weekend or Friday rule?",
            f"The day rules hold {names} today. Yes lifts them for today only; every other gate still applies.",
            why, [["a", f"Yes: release {names} today"], ["b", "No: wait for the next normal run"]], "b",
            "The day rules exist because fewer people watch a weekend or Friday release.", "release", thread,
            extra={"release_override": {"products": list(products), "date": day}})


def allow(product: str, ask_id: str, now: datetime | None = None) -> dict:
    """Skip the day rules (weekend wait, Friday bug/fix filter) for `product` today, Africa/Tunis time.

    Only an ask opened by override_ask() for this product and today, answered "a" by the owner today, grants it,
    once per product. Trust assumption: an answer without `by` is the owner's (the inbox write path adds `by` for
    every agent and worker answer)."""
    with store.lock():
        data = release()
        if product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        day = _now_utc(now).astimezone(TUNIS).date().isoformat()
        box = store.inbox()
        item = next((x for x in box.get("items", []) + box.get("resolved", []) if x.get("id") == ask_id), None)
        grant = (item or {}).get("release_override")
        if not isinstance(grant, dict):
            raise FactoryError(f"ask {ask_id!r} is not a release override ask: open one with `factory release override-ask`")
        if product not in (grant.get("products") or []) or grant.get("date") != day:
            raise FactoryError(f"ask {ask_id!r} covers {grant.get('products')} on {grant.get('date')}, not {product!r} on {day}")
        ans = store.read("answers.json", {}).get(ask_id) or item.get("answer")
        if not isinstance(ans, dict) or ans.get("by"):
            raise FactoryError(f"ask {ask_id!r} has no owner answer (unanswered, or answered by an agent)")
        if ans.get("choice") != "a":
            raise FactoryError(f"ask {ask_id!r}: the owner chose {ans.get('choice')!r}, not 'a' (release today)")
        try:
            answered = datetime.fromisoformat(str(ans.get("at")).replace("Z", "+00:00")).astimezone(TUNIS).date().isoformat()
        except ValueError:
            answered = None
        if answered != day:
            raise FactoryError(f"ask {ask_id!r} was answered on {answered}, not today ({day})")
        key = f"{ask_id}:{product}"
        used = data.setdefault("day_override_used", [])
        if key in used:
            raise FactoryError(f"ask {ask_id!r} already granted {product!r} a day override")
        used.append(key)
        data["day_override_used"] = used[-1000:]  # an ask is only valid on its own day, so old keys can go
        data["day_overrides"][product] = {"date": day, "ask": ask_id}
        data["journal"].append({"at": _format_time(now), "product": product, "event": "day-override", "prs": [],
                                "sha": None, "note": f"ask {ask_id}, {day}", "repo": data["products"][product].get("repo", "")})
        data["journal"] = data["journal"][-500:]
        save_release(data)
    return data["day_overrides"][product]


UNHOLD_AFTER = timedelta(hours=24)  # a rollback hold can be lifted after this


def unhold(product: str, now: datetime | None = None) -> dict:
    with store.lock():
        data = release()
        holds = data.get("holds", {})
        if product not in holds:
            raise FactoryError(f"no hold on {product}")
        hold = holds[product]
        since_str = hold.get("since")
        if not since_str or not isinstance(since_str, str):
            raise FactoryError(f"corrupt hold on {product}: missing since")
        try:
            since_dt = _parse_utc(since_str)
        except (ValueError, TypeError) as e:
            raise FactoryError(f"corrupt hold on {product}: unparsable since {since_str!r}") from e
        now_utc = _now_utc(now)
        elapsed = now_utc - since_dt
        if elapsed < UNHOLD_AFTER:
            rem = UNHOLD_AFTER - elapsed
            rem_hours = rem.total_seconds() / 3600
            rem_str = f"{int(rem_hours)}" if rem_hours == int(rem_hours) else f"{rem_hours:.1f}"
            raise FactoryError(f"hold on {product} is under 24h old: {rem_str} hours remain")
        removed = data["holds"].pop(product)
        save_release(data)
    return removed


def reland(product: str, prs: list[int], note: str = "", now: datetime | None = None) -> dict:
    """Put rolled-back PRs back in the plan: drop them from shipped_prs and journal "relanded".

    A rollback counts its PRs as done so the plan does not ship them again by itself. When the
    rollback was a false alarm, the owner can reland them instead of opening new PRs.
    Only a PR whose latest shipped/rolled-back event is "rolled-back" can be relanded, and only while
    the base branch still has its code, i.e. the plan would see it as unreleased (a cherry-pick
    rollback). After a ship-all or factory rollback the revert sits on the base branch:
    reland it with a PR that reverts the revert instead.
    """
    prs = list(dict.fromkeys(int(p) for p in prs or []))
    if not prs:
        raise FactoryError("reland needs at least one --pr")
    prod_cfg = release().get("products", {}).get(product)
    if prod_cfg is None:
        raise FactoryError(f"unknown product {product!r}")
    if prod_cfg.get("flow") == "factory":
        raise FactoryError("the factory flow reverts on main: reland with a PR that reverts the revert")
    unreleased = {p["number"] for p in unreleased_prs(prod_cfg)[0]}
    gone = [n for n in prs if n not in unreleased]
    if gone:
        raise FactoryError(f"PR #{gone[0]} is no longer on {prod_cfg.get('base', 'the base branch')} "
                           "(the rollback revert reached it): reland with a PR that reverts the revert")
    with store.lock():
        data = release()
        if product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        last = {}
        for e in data.get("journal", []):
            if e.get("product") == product and e.get("event") in ("shipped", "rolled-back", "relanded"):
                for n in e.get("prs") or []:
                    last[n] = e["event"]
        for n in prs:
            if last.get(n) != "rolled-back":
                raise FactoryError(f"PR #{n} was not rolled back (last event: {last.get(n) or 'none'})")
        shipped = data.setdefault("shipped_prs", {}).setdefault(product, [])
        data["shipped_prs"][product] = [n for n in shipped if n not in prs]
        entry = {"at": _format_time(now), "product": product, "event": "relanded", "prs": prs,
                 "sha": None, "note": note or ""}
        data["journal"].append(entry)
        save_release(data)
    return entry


def _build_product_status(data: dict, product: str, today_tunis: str, global_paused: bool) -> tuple[dict, list[str]]:
    paused = bool(data.get("paused", {}).get(product) or global_paused)
    hold = data.get("holds", {}).get(product, None)
    verdict = data.get("verdicts", {}).get(today_tunis, {}).get(product, None)
    prod_data = data.get("products", {}).get(product)
    mode = prod_data.get("mode") if prod_data else None
    project = prod_data.get("project") if prod_data else None
    all_prod_journal = [e for e in data.get("journal", []) if e.get("product") == product]
    started_entries = [e for e in all_prod_journal if e.get("event") == "started"]
    last_started = started_entries[-1] if started_entries else None
    prod_journal = all_prod_journal[-5:]
    override = data.get("day_overrides", {}).get(product)
    override = override if override and override.get("date") == today_tunis else None
    obj = {
        "override": override,
        "paused": paused,
        "hold": hold,
        "verdict": verdict,
        "mode": mode,
        "project": project,
        "lastStarted": last_started,
        "journal": prod_journal,
    }
    lines = [
        f"paused: {'yes' if paused else 'no'}",
        f"hold: {hold['since']} ({hold['issue']})" if hold else "hold: none",
        f"day override: {override['date']} (ask {override['ask']})" if override else "day override: none",
        f"today's verdict: {verdict.get('verdict', 'unknown')}" if verdict else "today's verdict: none",
        "journal:",
    ]
    if prod_journal:
        for e in prod_journal:
            lines.append(f"  {e.get('at')} {e.get('event')} sha={e.get('sha')} note={e.get('note')}")
    else:
        lines.append("  (no journal entries)")
    return obj, lines


def status(product: str | None = None, now: datetime | None = None) -> tuple[dict, str]:
    data = release()
    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).strftime("%Y-%m-%d")

    global_paused = bool(data.get("paused", {}).get("*"))

    if product is not None:
        if product not in data.get("products", {}) and product not in data.get("paused", {}):
            raise FactoryError(f"unknown product {product!r}")
        obj, p_lines = _build_product_status(data, product, today_tunis, global_paused)
        lines = [f"product: {product}"] + p_lines
        return obj, "\n".join(lines)
    else:
        products = data.get("products", {})
        prod_statuses = {}
        lines = [
            f"global pause: {'yes' if global_paused else 'no'}",
        ]
        for p in sorted(products.keys()):
            p_obj, p_lines = _build_product_status(data, p, today_tunis, global_paused)
            prod_statuses[p] = p_obj
            lines.append(f"product: {p}")
            lines.extend(f"  {l}" for l in p_lines)
        obj = {
            "paused": global_paused,
            "products": prod_statuses,
        }
        return obj, "\n".join(lines)


GREEN_CONCLUSIONS = ("success", "skipped", "neutral")
VOUCHING_EVENTS = ("push", "schedule", "workflow_run")  # triggers that run the commit's own tree with no inputs


def _workflow_runs(repo: str, head_sha: str) -> list:
    wf_runs = []
    for page in range(1, 11):
        runs_res = sources.gh_json(
            "api", f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=100&page={page}") or {}
        page_runs = runs_res.get("workflow_runs", []) if isinstance(runs_res, dict) else []
        wf_runs.extend(page_runs)
        if len(page_runs) < 100:
            break
    return wf_runs


def _red_check_runs(runs: list, suite_key: dict) -> list:
    """The check runs that keep CI red, judging each job by its newest attempt that ran to the end.

    One attempt is one check suite (one workflow run). A new run of a workflow on the same commit
    leaves the old run's check runs in place, so check runs are grouped by (workflow file, trigger,
    job name) and then by suite. The trigger stays in the key: a manual dispatch may do different
    work than the push run it follows, so it never replaces it. Attempts whose runs of that name
    were all cancelled are skipped, and the newest remaining attempt decides: every run of that
    name in it must be green (two jobs of one run can share a name). With several attempts the
    deciding one must hold a success, since a skipped or neutral job proves nothing ran.
    A group whose attempts were all cancelled carries no verdict: it stays red unless the same job
    of the same workflow file ran to a success under another trigger. A skipped or neutral job
    never vouches (nothing ran). Only push, schedule and workflow_run vouch: a dispatch may do other
    work (inputs, payload) and a pull_request run tests a merge ref. Accepted trade-off: a schedule
    pass vouches for a push job even if the push run had push-only steps.
    A check run with no known workflow keys on its own suite, and one with no suite on its own id.
    """
    groups: dict = {}
    mapped = set()  # owners that are a known (workflow file, trigger)
    for r in runs:
        suite = (r.get("check_suite") or {}).get("id")
        attempt = suite if suite is not None else ("run", r.get("id"))
        owner = suite_key.get(suite, attempt)
        if suite in suite_key:
            mapped.add(owner)
        groups.setdefault((owner, r.get("name")), {}).setdefault(attempt, []).append(r)
    verdicts = {}  # group key -> red check runs, or None when every attempt was cancelled
    lenders = set()  # (workflow file, job name) that ran to a success under an automatic trigger
    for key, attempts in groups.items():
        ordered = sorted(attempts.values(), key=lambda a: min(r.get("id", 0) for r in a))
        finished = [a for a in ordered if any(r.get("conclusion") != "cancelled" for r in a)]
        if not finished:
            verdicts[key] = None
            continue
        decisive = finished[-1]
        bad = [r for r in decisive if r.get("conclusion") not in GREEN_CONCLUSIONS]
        succeeded = any(r.get("conclusion") == "success" for r in decisive)
        if not bad and len(ordered) > 1 and not succeeded:
            bad = decisive
        verdicts[key] = bad
        owner, name = key
        if not bad and succeeded and owner in mapped and owner[1] in VOUCHING_EVENTS:
            lenders.add((owner[0], name))
    red = []
    for (owner, name), bad in verdicts.items():
        if bad is None:
            # all cancelled: green only when this job of the same workflow file succeeded under
            # another trigger in VOUCHING_EVENTS
            passed = owner in mapped and (owner[0], name) in lenders
            bad = [] if passed else [r for a in groups[(owner, name)].values() for r in a]
        red += bad
    return red


def ci_green(product: dict, sha: str | None = None, require_checks: bool = False) -> bool:
    """require_checks: a commit where no status or check ran is not green (a docs-only commit
    under paths-ignore must not stand in for the red code below it)."""
    repo = product["repo"]
    target_sha = sha or product.get("base", "develop")
    status_res = sources.gh_json("api", f"repos/{repo}/commits/{target_sha}/status") or {}
    statuses_ok = (status_res.get("state") == "success" or status_res.get("total_count", 0) == 0)
    if not statuses_ok:
        return False
    ci_wf = product.get("ci_workflow")
    if ci_wf:
        runs_res = sources.gh_json("api", f"repos/{repo}/actions/runs?head_sha={target_sha}") or {}
        wf_runs = runs_res.get("workflow_runs", []) if isinstance(runs_res, dict) else []
        matching = [w for w in wf_runs if w.get("name", "").lower() == ci_wf.lower()]
        if not matching:
            return False
        matching.sort(key=lambda w: w.get("id", 0), reverse=True)
        latest = matching[0]
        return latest.get("status") == "completed" and latest.get("conclusion") in ("success", "skipped", "neutral")
    runs = []
    for page in range(1, 11):
        runs_res = sources.gh_json("api", f"repos/{repo}/commits/{target_sha}/check-runs?per_page=100&page={page}") or {}
        page_runs = runs_res.get("check_runs", []) if isinstance(runs_res, dict) else (runs_res or [])
        runs.extend(page_runs)
        if len(page_runs) < 100:
            break
    wf_runs = None
    bad = [r for r in runs if r.get("conclusion") not in GREEN_CONCLUSIONS]
    names = [r.get("name") for r in runs]
    if any(names.count(r.get("name")) > 1 for r in bad):
        # Several attempts of one job: map each check suite to its workflow file and trigger to group them.
        head_sha = runs[0].get("head_sha") or target_sha
        wf_runs = _workflow_runs(repo, head_sha)
        suite_key = {w["check_suite_id"]: (w["path"], w.get("event")) for w in wf_runs
                     if w.get("check_suite_id") and w.get("path")}
        bad = _red_check_runs(runs, suite_key)
    if bad and all(r.get("name") == "Dependabot" and r.get("conclusion") == "failure" for r in bad):
        # A Dependabot update job fails when no update is possible, not when code is
        # broken. A check name is not an identity, so skip only checks whose suite
        # belongs to a GitHub-run Dependabot workflow (path dynamic/dependabot/...).
        # target_sha may be a branch name; the runs filter needs the commit sha.
        if wf_runs is None:
            wf_runs = _workflow_runs(repo, bad[0].get("head_sha") or target_sha)
        dependabot_suites = {w.get("check_suite_id") for w in wf_runs
                             if w.get("check_suite_id") and w.get("event") == "dynamic"
                             and str(w.get("path", "")).startswith("dynamic/dependabot/")}
        bad = [r for r in bad if (r.get("check_suite") or {}).get("id") not in dependabot_suites]
    if require_checks and not runs and not status_res.get("total_count"):
        return False
    return not bad


def _format_queue_lines(q: dict) -> list[str]:
    lines = []
    merges = q.get("merge", [])
    lines.append("Merges today:")
    if merges:
        for m in merges:
            kind_str = f" [{m['kind']}]" if m.get("kind") else ""
            lines.append(f"  - {m['repo_pr']} {m.get('title', '')}{kind_str}")
        lines.append("Reminder: run `factory release queue-recheck <repo_pr>` before each and `factory release queue-done <repo_pr> merged` after.")
    else:
        lines.append("  (none)")

    agents = (q.get("agents") or [])[:3]
    lines.append("Agent jobs:")
    if agents:
        for ag in agents:
            if ag.get("repo_pr"):
                title_str = f": {ag.get('title', '')}" if ag.get("title") else ""
                lines.append(f"  - {ag['repo_pr']} ({ag['job']}){title_str}")
            else:
                reason = " ".join(str(ag.get("reason") or "").split())
                lines.append(f"  - {ag['job']}: {reason}" if reason else f"  - {ag['job']}")
    else:
        lines.append("  (none)")

    auto_url = automation_url()
    pending = q.get("pending_actions") or []
    lines.append("Pending actions:")
    if pending:
        for pa in pending:
            act = pa.get("action")
            if act == "close":
                lines.append(f"  - {pa['repo_pr']}: close (comment: {close_comment()})")
            else:
                lines.append(f"  - {pa['repo_pr']}: {act}")
    else:
        lines.append("  (none)")

    asks = q.get("asks_new") if "asks_new" in q else (q.get("asks") or [])
    lines.append("Waiting on you:")
    if asks:
        for ask in asks:
            c = ask.get("classification") or {}
            why = c.get("why")
            why_str = f" ({why})" if why else ""
            repo = ask.get("repo")
            num = ask.get("number")
            prefix = f"{repo}#{num}" if repo else f"#{num}"
            lines.append(f"  - {prefix} {ask.get('title', '')}{why_str}")
        place = f"{screens.name('projects/flow')} > Other PRs"
        if auto_url:
            lines.append(f"  (decide in {place}: {auto_url})")
        else:
            lines.append(f"  (decide in {place})")
    else:
        lines.append("  (none)")

    return lines


def _queue_today_if_any(name: str, now) -> dict | None:
    """Today's develop-queue work for a product, or None when there is none (or it cannot be read)."""
    data = release()
    prod_cfg = data.get("products", {}).get(name, {})
    if prod_cfg.get("flow") == "factory":
        return None
    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).date()
    if today_tunis.weekday() >= 4:  # Fri (4), Sat (5), Sun (6)
        return None
    from . import queue as queue_mod  # queue.py imports this module, so import late
    try:
        q = queue_mod.today(name, now=now)
    except Exception:
        return None
    asks_to_check = q.get("asks_new") if "asks_new" in q else q.get("asks")
    return q if (q.get("merge") or q.get("agents") or q.get("pending_actions") or asks_to_check) else None


def claim_queue_relay(name: str, day: str) -> dict | None:
    """Mark today's queue message for `name` as sent, once. Returns a copy of the verdict, or None when
    there is no verdict for `day` or another run already claimed it."""
    with store.lock():
        cur_state = release()
        v_today = cur_state.get("verdicts", {}).get(day, {}).get(name)
        if not v_today or v_today.get("queue_relayed"):
            return None
        v_today["queue_relayed"] = day
        save_release(cur_state)
        return copy.deepcopy(v_today)


class QueueRelayError(FactoryError):
    """The queue message could not be sent; the claim was released and queueRelayError stored."""


def send_queue_relay(name: str, q_today: dict, day: str, now: datetime | None = None) -> bool:
    """Claim, send and book today's queue message for `name`. False when another run already claimed it.
    On a failed send the claim is released (queue_relayed False, queueRelayError) and the error re-raised."""
    if claim_queue_relay(name, day) is None:
        return False
    prod_cfg = (release().get("products") or {}).get(name) or {}
    try:
        relay.enqueue_message(prod_cfg["thread"], queue_message(name, q_today, now=now), kind="release")
    except Exception as e:
        try:
            with store.lock():
                cur_state = release()
                if name in cur_state.get("verdicts", {}).get(day, {}):
                    cur_state["verdicts"][day][name]["queue_relayed"] = False
                    cur_state["verdicts"][day][name]["queueRelayError"] = str(e)
                    save_release(cur_state)
        except Exception as e2:  # still report the failed send, so the caller's loop goes on
            print(f"could not release the queue relay claim for {name}: {e2}", file=sys.stderr)
        raise QueueRelayError(str(e)) from e
    try:
        _book_queue_relay(name, q_today, day, prod_cfg)
    except Exception as e:  # the message went out: keep the claim, never resend over a bookkeeping error
        print(f"queue relay bookkeeping failed for {name}: {e}", file=sys.stderr)
    return True


def _book_queue_relay(name: str, q_today: dict, day: str, prod_cfg: dict) -> None:
    """After a sent queue message: clear an old send error and remember which asks were sent."""
    with store.lock():
        cur_state = release()
        v = cur_state.get("verdicts", {}).get(day, {}).get(name)
        cleared = v is not None and v.pop("queueRelayError", None) is not None
        if not cleared and not q_today.get("asks_new"):
            return  # nothing to write
        if q_today.get("asks_new"):
            q_asked = cur_state.setdefault("queue_asked", {}).setdefault(name, [])
            repo = prod_cfg.get("repo", "")
            prod_snap = (cur_state.get("queue", {}).get("products") or {}).get(name)
            if prod_snap is not None and "prs" in prod_snap:
                current_nums = {p["number"] for p in prod_snap.get("prs", []) if isinstance(p, dict) and "number" in p}
                def _pr_num(k: str) -> int | None:
                    m = re.search(r"#(\d+)(?::|$)", k)
                    return int(m.group(1)) if m else None
                q_asked = [k for k in q_asked if _pr_num(k) in current_nums]
            for a in q_today.get("asks_new", []):
                st = (a.get("classification") or {}).get("status", "")
                k = f"{repo}#{a['number']}:{st}" if st else f"{repo}#{a['number']}"
                if k not in q_asked:
                    q_asked.append(k)
            cur_state["queue_asked"][name] = q_asked
        save_release(cur_state)


def queue_message(product: str, q: dict, now: datetime | None = None) -> str:
    now_utc = _now_utc(now)
    d_str = now_utc.astimezone(TUNIS).strftime("%Y-%m-%d")
    lines = [
        f"Release manager (factory release queue, {d_str}):",
        f"Product: {product}",
    ]
    lines.extend(_format_queue_lines(q))
    return "\n".join(lines)


def plan_message(product: str, verdict: dict, prs: list[dict], queue_today: dict | None = None) -> str:
    at_str = verdict.get("at")
    dt = _try_parse_utc(at_str) if at_str else None
    d_str = (dt or _now_utc()).astimezone(TUNIS).strftime("%Y-%m-%d")

    v_name = verdict.get("verdict", "")
    lines = [
        f"Release manager (factory release plan, {d_str}):",
        f"Product: {product}",
        f"Verdict: {v_name}",
    ]
    base_sha = verdict.get("baseSha")
    if base_sha:
        lines.append(f"Cut from: {base_sha}")
    reasons = verdict.get("reasons") or []
    if reasons:
        lines.append(f"Reasons: {'; '.join(reasons)}")

    pr_by_num = {p["number"]: p for p in prs}
    ship_nums = verdict.get("ship") or []
    lines.append("Ship:")
    if ship_nums:
        for num in ship_nums:
            p = pr_by_num.get(num, {})
            title = p.get("title", "")
            color = p.get("color", "green")
            score_reasons = p.get("scoreReasons") or []
            s_reasons = f" ({', '.join(score_reasons)})" if score_reasons else ""
            lines.append(f"  - #{num} {title} [{color}]{s_reasons}")
    else:
        lines.append("  (none)")

    held_items = verdict.get("held") or []
    lines.append("Held:")
    if held_items:
        for item in held_items:
            num = item.get("number")
            reason = item.get("reason", "")
            p = pr_by_num.get(num, {})
            title = p.get("title", "")
            t_str = f" {title}" if title else ""
            lines.append(f"  - #{num}{t_str}: {reason}")
    else:
        lines.append("  (none)")

    if ship_nums and (verdict.get("score") == "red" or any(pr_by_num.get(n, {}).get("color") == "red" for n in ship_nums)):
        lines.append("Watch: 60 minutes")
    repo = (release().get("products", {}).get(product) or {}).get("repo")
    if not repo:
        repos = (store.products().get(product) or {}).get("repos") or []
        repo = repos[0] if repos else None
    checklist = cases.release_checklist_lines(repo, ship_nums)
    if checklist:
        lines.append("Manual checks:")
        lines.extend(checklist)

    lines.append(f"Follow the release-manager skill for {product}.")

    if queue_today:
        lines.append("")
        lines.append("Merge these only after the watch window ends.")
        lines.extend(_format_queue_lines(queue_today))

    return "\n".join(lines)


def _working_days_between(d_start, d_end) -> int:
    if d_end <= d_start:
        return 0
    cur = d_start + timedelta(days=1)
    days = 0
    while cur <= d_end:
        if cur.weekday() < 5:
            days += 1
        cur += timedelta(days=1)
    return days


def _has_release_in_flight(journal: list[dict], today_date, verdicts: dict | None = None, product: str | None = None) -> bool:
    events_by_prod: dict[str, list[str]] = {}
    for entry in journal:
        at_str = entry.get("at")
        if not at_str:
            continue
        dt = _try_parse_utc(at_str)
        if dt is None:
            continue
        if dt.astimezone(TUNIS).date() == today_date:
            events_by_prod.setdefault(entry.get("product"), []).append((dt, entry.get("event")))

    def since_verdict(evts, v):
        # A product with several cuts a day: only events after today's verdict belong to its cut.
        at = _try_parse_utc(v.get("at") or "")
        return [ev for dt, ev in evts if at is None or dt >= at]

    if product is not None:
        today_str = today_date.strftime("%Y-%m-%d") if hasattr(today_date, "strftime") else str(today_date)
        today_verdicts = verdicts.get(today_str, {}) if verdicts else {}
        v = today_verdicts.get(product, {})
        if not (v.get("relayed") is True and bool(v.get("ship"))):
            return False
        evts = since_verdict(events_by_prod.get(product, []), v)
        started_idx = -1
        terminal_idx = -1
        for idx, ev in enumerate(evts):
            if ev == "started":
                started_idx = idx
            elif ev in ("shipped", "rolled-back", "rollback-failed"):
                terminal_idx = idx
        if started_idx != -1:
            return terminal_idx < started_idx
        return terminal_idx == -1

    for prod, timed in events_by_prod.items():
        if prod == "factory":
            continue
        evts = [ev for _, ev in timed]
        started_idx = -1
        terminal_idx = -1
        for idx, ev in enumerate(evts):
            if ev == "started":
                started_idx = idx
            elif ev in ("shipped", "rolled-back", "rollback-failed"):
                terminal_idx = idx
        if started_idx != -1 and started_idx > terminal_idx:
            return True

    if verdicts:
        today_str = today_date.strftime("%Y-%m-%d") if hasattr(today_date, "strftime") else str(today_date)
        today_verdicts = verdicts.get(today_str, {})
        for prod, v in today_verdicts.items():
            if prod == "factory":
                continue
            if v.get("relayed") is True and bool(v.get("ship")):
                evts = since_verdict(events_by_prod.get(prod, []), v)
                if not any(ev in ("shipped", "rolled-back", "rollback-failed") for ev in evts):
                    return True

    return False


def _waiting_message(product: str, prs: list[dict], reason: str, today) -> str | None:
    """The release thread's notice when the plan waits and a PR has waited more than 3 working days, else None."""
    days = [m.astimezone(TUNIS).date() for p in prs if "no-release" not in (p.get("labels") or [])
            if (m := _try_parse_utc(p.get("mergedAt") or "")) is not None]
    if not days:
        return None
    oldest = min(days)
    waited = _working_days_between(oldest, today)
    if waited <= 3:
        return None
    return "\n".join([
        f"Release manager (factory release waiting, {today.isoformat()}):",
        f"Product: {product}",
        f"{len(days)} waiting PR{'s' if len(days) > 1 else ''}, the oldest since {oldest} "
        f"({waited} working days). Why: {reason}",
        "Fix what blocks the release. Do not cut or merge from this message, and do not ask the owner to ship or hold.",
    ])


def _close_ship_or_hold_items() -> None:
    """Close the unanswered "Ship or hold" inbox items an older plan filed. The caller holds store.lock()."""
    answers = store.read("answers.json", {})
    for it in store.inbox()["items"]:
        if it.get("from") == "release" and it["id"] not in answers and (it.get("title") or "").startswith("Ship or hold "):
            store.close_item(it["id"], superseded=True)


CUT_FINISHED = ("shipped", "rolled-back", "rollback-failed")
FACTORY_OPEN = "the factory's own release is still open"  # a later cut's wait: nothing was read


def _events_on(journal: list, product: str, day) -> list:
    """The product's journal (time, event) pairs dated `day` in Africa/Tunis, oldest first."""
    out = []
    for e in journal:
        at = _try_parse_utc(e.get("at") or "") if e.get("product") == product else None
        if at is not None and at.astimezone(TUNIS).date() == day:
            out.append((at, e.get("event")))
    return sorted(out, key=lambda t: t[0])


def _keep_stored(state: dict, name: str, stored: dict, today_date) -> bool:
    """True when today's relayed verdict stands. A product with cuts_per_day > 1 plans again when
    that verdict was a wait, or when its cut started after the verdict and has finished."""
    if not stored or not (stored.get("relayed") is True or stored.get("queue_relayed")):
        return False
    if ((state.get("products") or {}).get(name) or {}).get("cuts_per_day", 1) <= 1:
        return True
    if not stored.get("ship"):
        return False
    stored_at = _try_parse_utc(stored.get("at") or "")
    events = _events_on(state.get("journal") or [], name, today_date)
    started = any(ev == "started" and (stored_at is None or at >= stored_at) for at, ev in events)
    finished = bool(events) and events[-1][1] in CUT_FINISHED
    return not (started and finished)


def plan(now: datetime | None = None, only: str | None = None, dry: bool = False, later_cut: bool = False) -> dict:
    now_utc = _now_utc(now)
    today_tunis = now_utc.astimezone(TUNIS).strftime("%Y-%m-%d")
    today_date = now_utc.astimezone(TUNIS).date()
    iso_now = _format_time(now_utc)

    state = release()
    products_cfg = state.get("products", {})

    if only is not None:
        if only not in products_cfg:
            raise FactoryError(f"unknown product {only!r}")
        products_to_process = [only]
    else:
        products_to_process = [p for p in sorted(products_cfg.keys()) if p != "factory"]
    if later_cut:
        # The midday run: only products that cut more than once a day; the others keep their morning plan.
        products_to_process = [p for p in products_to_process if p != "factory"
                               and (products_cfg[p].get("cuts_per_day") or 1) > 1]

    computed_verdicts: dict[str, dict] = {}
    computed_prs: dict[str, list[dict]] = {}
    to_relay: list[str] = []
    to_queue_relay: list[str] = []
    to_ask: list[dict] = []
    to_notify: list[tuple[str, str, str]] = []  # (product, release thread, message)
    new_stale_asked: dict[str, str] = {}

    for name in products_to_process:
        prod_cfg = products_cfg[name]
        today_stored = state.get("verdicts", {}).get(today_tunis, {}).get(name)
        if _keep_stored(state, name, today_stored, today_date):
            computed_verdicts[name] = today_stored
            continue

        cut_at_green = False
        factory_events = _events_on(state.get("journal", []), "factory", today_date)
        factory_open = (factory_events and factory_events[-1][1] not in CUT_FINISHED) or _has_release_in_flight(
            state.get("journal", []), today_date, verdicts=state.get("verdicts", {}), product="factory")
        if later_cut and factory_open:
            v = {
                "verdict": "wait",
                "ship": [],
                "held": [],
                "reasons": [FACTORY_OPEN],
                "score": "green",
            }
            prs = []
        elif name == "factory" and _has_release_in_flight(state.get("journal", []), today_date, verdicts=state.get("verdicts", {})):
            v = {
                "verdict": "wait",
                "ship": [],
                "held": [],
                "reasons": ["other releases still in flight"],
                "score": "green",
            }
            prs = []
        else:
            try:
                green, tip = (None, None) if prod_cfg.get("flow") == "factory" else newest_green_sha(prod_cfg)
                shipped_set = set(state.get("shipped_prs", {}).get(name, []))
                prs, base_sha, unmapped_commits = unreleased_prs(prod_cfg, base_sha=green)
                cut_at_green = bool(green) and green != tip
                if cut_at_green and all(p["number"] in shipped_set or "no-release" in (p.get("labels") or [])
                                        for p in prs):
                    cut_at_green = False  # nothing new at the green commit: judge the tip itself
                    green = None
                    prs, base_sha, unmapped_commits = unreleased_prs(prod_cfg)
                # After a walk the tip is already judged: green only when the walk stopped on it. Without a walk
                # (the factory flow, or no commit list) judge the tip itself; the factory keeps its old rule.
                factory_flow = prod_cfg.get("flow") == "factory"
                ci = True if green else (ci_green(prod_cfg, base_sha, require_checks=not factory_flow) if tip is None else False)
                prs = [p for p in prs if p["number"] not in shipped_set]
                red_paths = prod_cfg.get("red_paths", [])
                yellow_paths = prod_cfg.get("yellow_paths", [])
                for pr in prs:
                    color, score_reasons = score_pr(pr, red_paths, yellow_paths)
                    pr["color"] = color
                    pr["scoreReasons"] = score_reasons
                v = decide(prs, state, name, ci, now, unmapped=unmapped_commits, base_sha=base_sha)
                if cut_at_green:
                    v["reasons"].append(f'{prod_cfg.get("base", "develop")} tip {tip[:7]} not green; cut from {green[:7]}')
            except Exception as err:
                cut_at_green = False
                v = {
                    "verdict": "wait",
                    "ship": [],
                    "held": [],
                    "reasons": [f"could not read: {err}"],
                    "score": "green",
                }
                prs = []

        if v.get("ship"):
            try:
                failing = production_failing(name)
            except Exception as err:
                failing = [{"name": "checks", "detail": f"could not run: {err}"}]
            v = {**v, "gate_checked": True}
            if failing:
                names = [f["name"] for f in failing]
                v = {**v, "verdict": "wait", "ship": [], "gate": names,
                     "reasons": [f"production already failing {', '.join(names)}: "
                                 + "; ".join(f"{f['name']} {f['detail']}".strip() for f in failing)]}

        read_ok = not str((v.get("reasons") or [""])[0]).startswith(("could not read", "other releases still in flight", FACTORY_OPEN))
        if not dry:
            try:
                from . import queue as queue_mod
                queue_dev = (
                    {name: [{"number": p["number"], "title": p.get("title", ""),
                             "mergedAt": p.get("mergedAt")} for p in prs]}
                    if read_ok and not cut_at_green else None
                )
                queue_mod.queue(product=name, now=now, dev_by_product=queue_dev)
            except Exception as err:
                v["queue_error"] = str(err)

        if today_stored and today_stored.get("queue_relayed"):
            v["queue_relayed"] = today_stored["queue_relayed"]  # keep the once-a-day queue message deduped
        computed_verdicts[name] = v
        computed_prs[name] = prs

        mode = prod_cfg.get("mode")
        thread = prod_cfg.get("thread")
        if not dry and mode == "live" and thread:
            if v.get("ship"):
                to_relay.append(name)
            else:
                if not (today_stored and today_stored.get("queue_relayed")) and _queue_today_if_any(name, now):
                    to_queue_relay.append(name)

        if not dry and mode == "live" and v.get("verdict") == "wait":
            wait_reason = store.strip_links("; ".join(v.get("reasons", [])))  # check details quote outside servers
            paused = state.get("paused") or {}  # a pause or hold is already known: no daily notice for it
            routine = v.get("routine")  # the wait ends by itself: nothing to fix
            if thread and not routine and not (paused.get(name) or paused.get("*") or name in (state.get("holds") or {})):
                notice = _waiting_message(name, prs, wait_reason, today_date)
                if notice:
                    to_notify.append((name, thread, notice))
            stall_key = f"{name}:stall#{v['stall']}" if v.get("stall") else None
            if stall_key and stall_key not in state.get("stale_asked", {}):
                to_ask.append({
                    "project": prod_cfg.get("project", ""),
                    "kind": "urgent",
                    "title": f"Release {name} by hand: red PR #{v['stall']} cannot ship alone",
                    "short": "Factory release is stuck",
                    "context": wait_reason,
                    "options": [
                        ["manual", "I deploy main by hand after checking the red PR"],
                        ["revert", "Revert the red PR on main so the daily release resumes"],
                    ],
                    "reco": "manual",
                    "why": "Factory deploys all of main, so a red PR merged with others blocks every daily run",
                    "sender": "release",
                    "thread": prod_cfg.get("thread"),
                    "ask_key": stall_key,
                })
                new_stale_asked[stall_key] = today_tunis
            gate_key = f"{name}:gate:{today_tunis}" if v.get("gate") else None
            if gate_key and gate_key not in state.get("stale_asked", {}):
                to_ask.append({
                    "project": prod_cfg.get("project", ""),
                    "kind": "urgent",
                    "title": f"Check {name} production: {', '.join(v['gate'])} failing, release held"[:80],
                    "short": "Release held",
                    "context": wait_reason,
                    "options": [
                        ["wait", "Keep holding: it ships at the next run once the checks pass"],
                        ["fix", "I fix the check or its probe today (token, URL, query)"],
                    ],
                    "reco": "wait",
                    "why": "A watch that starts on a failing check would blame and roll back the release",
                    "sender": "release",
                    "thread": prod_cfg.get("thread"),
                    "ask_key": gate_key,
                })
                new_stale_asked[gate_key] = today_tunis

    if dry:
        return {
            name: (v if ("at" in v and "relayed" in v) else {**v, "at": iso_now, "relayed": False})
            for name, v in computed_verdicts.items()
        }

    marked_ask_keys: set[str] = set()
    with store.lock():
        cur_state = release()
        cur_state.setdefault("verdicts", {}).setdefault(today_tunis, {})
        cur_state.setdefault("stale_asked", {})
        for name, v in computed_verdicts.items():
            existing = cur_state["verdicts"][today_tunis].get(name, {})
            if _keep_stored(cur_state, name, existing, today_date):
                continue
            new_v = {
                **v,
                "at": iso_now,
                "relayed": False,
            }
            if "queue_relayed" in existing:
                new_v["queue_relayed"] = existing["queue_relayed"]
            cur_state["verdicts"][today_tunis][name] = new_v
        for k, val in new_stale_asked.items():
            if k not in cur_state["stale_asked"]:
                cur_state["stale_asked"][k] = val
                marked_ask_keys.add(k)
        _close_ship_or_hold_items()
        # one notice a product a day, claimed under the lock so two plan runs cannot both send it
        to_notify = [n for n in to_notify if cur_state["stale_asked"].get(f"{n[0]}:waiting") != today_tunis]
        for name, _, _ in to_notify:
            cur_state["stale_asked"][f"{name}:waiting"] = today_tunis
        save_release(cur_state)

    for name, thread, notice in to_notify:
        try:
            relay.enqueue_message(thread, notice, kind="release")
        except Exception as e:  # the notice is extra: never stop the plans below over it
            print(f"waiting notice for {name} failed: {e}", file=sys.stderr)
            try:
                with store.lock():  # give back today's claim so the next plan run sends it
                    cur_state = release()
                    cur_state["stale_asked"].pop(f"{name}:waiting", None)
                    save_release(cur_state)
            except Exception as e2:
                print(f"waiting notice for {name}: could not give back the claim: {e2}", file=sys.stderr)

    for item in to_ask:
        if item["ask_key"] in marked_ask_keys:
            store.add_ask_item(
                project=item["project"],
                kind=item["kind"],
                title=item["title"],
                short=item["short"],
                context=item["context"],
                options=item["options"],
                reco=item["reco"],
                why=item["why"],
                sender=item["sender"],
                thread=item["thread"],
            )

    actually_relayed: set[str] = set()
    for name in to_relay:
        q_today = _queue_today_if_any(name, now)

        with store.lock():
            cur_state = release()
            v_today = cur_state.get("verdicts", {}).get(today_tunis, {}).get(name)
            if not v_today or v_today.get("relayed") is True:
                continue
            already_queue_relayed = bool(v_today.get("queue_relayed"))
            v_today["relayed"] = True
            if q_today and not already_queue_relayed:
                v_today["queue_relayed"] = today_tunis
            save_release(cur_state)
            claimed_v = copy.deepcopy(v_today)

        prod_cfg = products_cfg[name]
        thread = prod_cfg["thread"]
        prs = computed_prs.get(name, [])
        try:
            msg = plan_message(name, claimed_v, prs, queue_today=None if already_queue_relayed else q_today)
            relay.enqueue_message(thread, msg, kind="release")
            actually_relayed.add(name)
            if q_today and not already_queue_relayed and q_today.get("asks_new"):
                with store.lock():
                    cur_state = release()
                    q_asked = cur_state.setdefault("queue_asked", {}).setdefault(name, [])
                    repo = prod_cfg.get("repo", "")
                    prod_snap = (cur_state.get("queue", {}).get("products") or {}).get(name)
                    if prod_snap is not None and "prs" in prod_snap:
                        current_nums = {p["number"] for p in prod_snap.get("prs", []) if isinstance(p, dict) and "number" in p}
                        def _pr_num(k: str) -> int | None:
                            m = re.search(r"#(\d+)(?::|$)", k)
                            return int(m.group(1)) if m else None
                        q_asked = [k for k in q_asked if _pr_num(k) in current_nums]
                    for a in q_today.get("asks_new", []):
                        st = (a.get("classification") or {}).get("status", "")
                        k = f"{repo}#{a['number']}:{st}" if st else f"{repo}#{a['number']}"
                        if k not in q_asked:
                            q_asked.append(k)
                    cur_state["queue_asked"][name] = q_asked
                    save_release(cur_state)
        except Exception as e:
            with store.lock():
                cur_state = release()
                if name in cur_state.get("verdicts", {}).get(today_tunis, {}):
                    cur_state["verdicts"][today_tunis][name]["relayed"] = False
                    if not already_queue_relayed:
                        cur_state["verdicts"][today_tunis][name]["queue_relayed"] = False
                    cur_state["verdicts"][today_tunis][name]["relayError"] = str(e)
                    save_release(cur_state)

    for name in to_queue_relay:
        q_today = _queue_today_if_any(name, now)
        if not q_today:
            continue

        try:
            if send_queue_relay(name, q_today, today_tunis, now=now):
                actually_relayed.add(name)
        except QueueRelayError:
            pass  # send_queue_relay released the claim and stored queueRelayError

    final_state = release()
    stored_today = final_state.get("verdicts", {}).get(today_tunis, {})
    res_verdicts: dict[str, dict] = {}
    for name, v in computed_verdicts.items():
        if name in stored_today:
            res_verdicts[name] = stored_today[name]
        else:
            is_rel = name in actually_relayed
            res_verdicts[name] = {**v, "at": iso_now, "relayed": is_rel}
    return res_verdicts


def _argv(s: str, name: str = "cmd") -> list[str]:
    if not isinstance(s, str) or not s.strip():
        raise FactoryError(f"--{name} is required")
    try:
        parts = shlex.split(s)
    except ValueError as e:
        raise FactoryError(f"bad --{name}: {e}") from e
    if not parts:
        raise FactoryError(f"--{name} is required")
    return parts


def check_add(
    product: str,
    name: str,
    kind: str,
    url: str | None = None,
    cmd: str | None = None,
    baseline_cmd: str | None = None,
) -> tuple[dict, str]:
    if not name or not str(name).strip():
        raise FactoryError("check name is required")
    name = str(name).strip()

    if kind not in ("http", "errors", "business"):
        raise FactoryError(f"unknown check kind {kind!r} (choose from http, errors, business)")

    if kind == "http":
        if not url:
            raise FactoryError("http check requires --url")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise FactoryError(f"http check --url must start with http:// or https://: {url!r}")
        if cmd is not None or baseline_cmd is not None:
            raise FactoryError("http check does not take --cmd or --baseline-cmd")
        entry = {"name": name, "kind": "http", "url": url}
    else:
        if url is not None:
            raise FactoryError(f"{kind} check does not take --url")
        if not cmd or not baseline_cmd:
            raise FactoryError(f"{kind} check requires both --cmd and --baseline-cmd")

        cmd_list = _argv(cmd, "cmd")
        baseline_list = _argv(baseline_cmd, "baseline-cmd")

        entry = {
            "name": name,
            "kind": kind,
            "cmd": cmd_list,
            "baseline_cmd": baseline_list,
        }

    with store.lock():
        data = release()
        if product not in data.get("products", {}):
            raise FactoryError(f"unknown product {product!r}")
        prod = data["products"][product]
        checks = prod.setdefault("checks", [])
        if any(c.get("name") == name for c in checks):
            raise FactoryError(f"check {name!r} already exists for product {product!r}")
        checks.append(entry)
        save_release(data)

    return entry, f"ok: check {name} added to {product}"


SIGNAL_TIMEOUT = 60


def _run_signal_command(cmd: list[str], timeout: float | None = None) -> tuple[bool, int | None, str]:
    if timeout is None:
        timeout = SIGNAL_TIMEOUT
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, None, f"command timed out after {timeout}s"
    except Exception as e:
        return False, None, f"command failed: {e}"

    if res.returncode != 0:
        err_msg = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        return False, None, f"command exited {res.returncode}: {err_msg}"

    out = res.stdout.strip()
    try:
        val = int(out)
        return True, val, ""
    except ValueError:
        return False, None, f"output not an integer: {out!r}"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_http_opener = urllib.request.build_opener(_NoRedirectHandler)


def _result(name: str, kind: str, ok: bool, value, baseline, detail: str) -> dict:
    return {
        "name": name,
        "kind": kind,
        "ok": ok,
        "value": value,
        "baseline": baseline,
        "detail": detail,
    }


def _run_http_check(c: dict) -> dict:
    name = c.get("name", "")
    url = c.get("url", "")
    ok = False
    value = None
    detail = ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "factory-release-check/1.0"})
        with _http_opener.open(req, timeout=10) as resp:
            code = resp.status
            value = code
            ok = code == 200
            detail = "" if ok else f"status {code}"
    except urllib.error.HTTPError as e:
        value = e.code
        if 300 <= e.code < 400:
            loc = e.headers.get("Location", "") if hasattr(e, "headers") and e.headers else ""
            detail = f"redirect {e.code} to {loc}"
        else:
            detail = str(e)
    except urllib.error.URLError as e:
        detail = str(e.reason) if hasattr(e, "reason") else str(e)
    except TimeoutError:
        detail = "timed out"
    except Exception as e:
        detail = str(e)

    return _result(name, "http", ok, value, None, detail)


def _judge_errors(now_val: int, base_val: int) -> tuple[bool, str]:
    # 2x baseline plus 3 standard deviations of a Poisson count, never under 5: short or quiet
    # windows are mostly noise, and 2x alone rolled back ~5-11% of healthy releases at 6-20 errors/h
    limit = round(max(5.0, 2 * base_val + 3 * math.sqrt(max(base_val, 0))), 1)
    if now_val > limit:
        return False, f"{now_val} > {limit:g} (baseline {base_val})"
    return True, ""


def _judge_business(now_val: int, base_val: int) -> tuple[bool, str]:
    if base_val >= 10 and now_val < 0.5 * base_val:
        return False, f"{now_val} < 0.5 * baseline ({base_val})"
    return True, ""


def _run_signal_check(c: dict, judge) -> dict:
    name = c.get("name", "")
    kind = c.get("kind", "")
    cmd = c.get("cmd", [])
    baseline_cmd = c.get("baseline_cmd", [])

    cmd_ok, now_val, cmd_err = _run_signal_command(cmd)
    if not cmd_ok:
        return _result(name, kind, False, now_val, None, f"cmd error: {cmd_err}")

    base_ok, base_val, base_err = _run_signal_command(baseline_cmd)
    if not base_ok:
        return _result(name, kind, False, now_val, base_val, f"baseline_cmd error: {base_err}")

    ok, detail = judge(now_val, base_val)
    return _result(name, kind, ok, now_val, base_val, detail)


def production_failing(product: str) -> list[dict]:
    """Checks that already fail before a release: two samples, both bad. A broken probe (expired
    token, API down) counts too, because the watch would roll the release back on it."""
    first = [c for c in check(product)["checks"] if not c.get("ok")]
    if not first:
        return []
    again = {c["name"] for c in check(product)["checks"] if not c.get("ok")}
    return [{"name": c["name"], "detail": c.get("detail") or ""} for c in first if c["name"] in again]


def check(product: str) -> dict:
    data = release()
    if product not in data.get("products", {}):
        raise FactoryError(f"unknown product {product!r}")
    prod = data["products"][product]
    checks = prod.get("checks", [])

    results = []
    for c in checks:
        kind = c.get("kind")
        if kind == "http":
            res = _run_http_check(c)
        elif kind == "errors":
            res = _run_signal_check(c, _judge_errors)
        elif kind == "business":
            res = _run_signal_check(c, _judge_business)
        else:
            res = _result(
                c.get("name", ""),
                kind,
                False,
                None,
                None,
                f"unknown check kind {kind!r}",
            )
        results.append(res)

    all_ok = all(r["ok"] for r in results)
    return {
        "ok": all_ok,
        "checks": results,
    }


def watch(
    product: str,
    minutes: float | int,
    every: float | int = 300,
) -> tuple[dict, str]:
    data = release()
    if product not in data.get("products", {}):
        raise FactoryError(f"unknown product {product!r}")
    prod = data["products"][product]
    checks = prod.get("checks", [])
    if not checks:
        raise FactoryError(f"no checks configured for {product}")
    today = (data.get("verdicts") or {}).get(_now_utc().astimezone(TUNIS).strftime("%Y-%m-%d")) or {}
    verdict = today.get(product) or {}
    if verdict.get("ship") and verdict.get("score") == "red" and minutes < 60:
        minutes = 60  # a red release (a red PR, or 4+ yellows) is watched 60 minutes whatever was asked

    # error-count checks (`sweep count`) read this so they count only errors since the watch began
    from .sweep import WATCH_SINCE_ENV
    prev_since = os.environ.get(WATCH_SINCE_ENV)
    os.environ[WATCH_SINCE_ENV] = _now_utc().isoformat()
    try:
        return _watch_loop(product, checks, minutes, every)
    finally:
        if prev_since is None:
            os.environ.pop(WATCH_SINCE_ENV, None)
        else:
            os.environ[WATCH_SINCE_ENV] = prev_since


def _watch_loop(product, checks, minutes, every):
    start = _monotonic()
    deadline = start + (float(minutes) * 60.0)
    samples = 0
    http_streak = 0
    signal_streak = 0
    grace_samples = 0

    log_file = store.path(f"release-watch-{product}.log")
    os.makedirs(os.path.dirname(log_file), exist_ok=True)

    while True:
        now = _monotonic()
        if samples > 0 and now >= deadline and http_streak == 0 and signal_streak == 0:
            obj = {"result": "pass", "samples": samples}
            return obj, f"watch pass ({samples} samples)"

        if now >= deadline:
            grace_samples += 1

        res = check(product)
        samples += 1

        chk_list = res.get("checks", [])
        http_checks = [c for c in chk_list if c.get("kind") == "http"]
        signal_checks = [c for c in chk_list if c.get("kind") in ("errors", "business")]

        http_streak = http_streak + 1 if any(not c.get("ok") for c in http_checks) else 0
        signal_streak = signal_streak + 1 if any(not c.get("ok") for c in signal_checks) else 0

        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "at": store.now_iso(),
                    "sample": samples,
                    "ok": res.get("ok", False),
                    "http_streak": http_streak,
                    "signal_streak": signal_streak,
                    "last": res,
                }) + "\n")
        except Exception:
            pass

        kind = "http" if http_streak >= 3 else "signal" if signal_streak >= 2 else None
        if kind:
            obj = {
                "result": "rollback",
                "kind": kind,
                "samples": samples,
                "last": res,
            }
            return obj, f"watch rollback: {kind} failure after {samples} samples"

        now = _monotonic()
        if now >= deadline:
            if http_streak == 0 and signal_streak == 0:
                obj = {"result": "pass", "samples": samples}
                return obj, f"watch pass ({samples} samples)"
            if grace_samples >= GRACE_SAMPLES:
                kind = "http" if http_streak > 0 else "signal"
                obj = {
                    "result": "rollback",
                    "kind": kind,
                    "reason": "still failing after the watch window",
                    "samples": samples,
                    "last": res,
                }
                return obj, f"watch rollback: {kind} failure after {samples} samples"
            _sleep(every)
        else:
            _sleep(min(every, max(0, deadline - now)))


_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_MAJOR_SUBJECT_RE = re.compile(r"^\w+(?:\([^)\n]+\))?!:")
_FEAT_SUBJECT_RE = re.compile(r"^feat(?:\([^)\n]+\))?:", re.IGNORECASE)
_MERGE_PR_RE = re.compile(r"^Merge pull request #\d+\b")
_BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)
_SQUASH_PR_RE = re.compile(r"\(#\d+\)$")
_DISCORD_MAX_CHARS = 2000
_DISCORD_MAX_BULLETS = 10


def _sha_matches(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    a, b = a.strip().lower(), b.strip().lower()
    if a == b:
        return True
    return len(a) >= 7 and len(b) >= 7 and (a.startswith(b) or b.startswith(a))


def _lines(c: dict) -> list[str]:
    msg = ((c.get("commit") or {}).get("message") or "").strip()
    return [ln.strip() for ln in msg.splitlines() if ln.strip()]


def _pr_title(c: dict) -> str:
    """A merge commit's PR title (first body line), else the commit subject."""
    lines = _lines(c)
    if not lines:
        return ""
    return lines[1] if _MERGE_PR_RE.match(lines[0]) and len(lines) > 1 else lines[0]


def _bump_from_commits(commits: list[dict], major: int, minor: int, patch: int) -> tuple[str, str, str]:
    """Compute (new_version, bump_kind, reason) from conventional subjects, merge PR titles and footers.

    Before 1.0.0 a breaking change bumps the minor version: 0.x makes no stability promise."""
    has_feat = False
    for c in commits:
        msg = ((c.get("commit") or {}).get("message") or "").strip()
        heads = {(msg.splitlines() or [""])[0].strip(), _pr_title(c)}
        if any(_MAJOR_SUBJECT_RE.match(h) for h in heads) or _BREAKING_FOOTER_RE.search(msg):
            if major == 0:
                return f"0.{minor + 1}.0", "minor", "minor (breaking change before 1.0.0)"
            return f"{major + 1}.0.0", "major", "major (breaking change)"
        if any(_FEAT_SUBJECT_RE.match(h) for h in heads):
            has_feat = True
    if has_feat:
        return f"{major}.{minor + 1}.0", "minor", "minor (feat)"
    return f"{major}.{minor}.{patch + 1}", "patch", "patch"


def _commit_titles(commits: list[dict]) -> list[str]:
    """One line per merged PR: merge-commit PR titles and squash subjects ending in `(#N)`. A range with
    neither (direct pushes) lists every subject. Branch commits of merged PRs are left out."""
    def is_pr(c):
        head = (_lines(c) or [""])[0]
        return bool(_MERGE_PR_RE.match(head) or _SQUASH_PR_RE.search(head))
    prs = [c for c in commits if is_pr(c)]
    titles = []
    for t in (_pr_title(c) for c in (prs or commits)):
        if t and t not in titles:
            titles.append(t)
    return titles


def _format_discord_content(display_name: str, ver: str, titles: list[str], release_url: str) -> str:
    header = f"**{display_name} {ver}** is out"
    footer = release_url.strip()
    for keep in range(min(len(titles), _DISCORD_MAX_BULLETS), -1, -1):
        bullets = [f"- {titles[i]}" for i in range(keep)]
        rem = len(titles) - keep
        more = [f"…and {rem} more"] if rem > 0 else []
        parts = [header, *bullets, *more]
        if footer:
            parts.append(footer)
        candidate = "\n".join(parts)
        if len(candidate) <= _DISCORD_MAX_CHARS:
            return candidate
    # Header alone too long (a huge display name): cut the header, never the release link.
    room = _DISCORD_MAX_CHARS - (len(footer) + 1 if footer else 0)
    return "\n".join([header[:room]] + ([footer] if footer else []))


_DISCORD_HOSTS = ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com")


def _redact_webhook(text: str, webhook_url: str | None = None) -> str:
    if not text:
        return ""
    if webhook_url:
        text = text.replace(webhook_url, "[redacted]")
    return re.sub(r"https?://[^\s/]+/api/webhooks/[^\s]+", "[redacted]", text)


def _post_discord(secret_name: str, content: str) -> tuple[bool, str]:
    webhook_url: str | None = None
    try:
        webhook_url = secrets.get_secret(secret_name)
        if urllib.parse.urlsplit(webhook_url).hostname not in _DISCORD_HOSTS or not webhook_url.startswith("https://"):
            return False, "invalid webhook URL"
        # Titles come from merged PRs: never let them ping @everyone, roles or users.
        payload = json.dumps({"content": content, "allowed_mentions": {"parse": []}}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={
                "User-Agent": "factory-release/1",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15):
            pass
        return True, "sent"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except urllib.error.URLError as e:
        detail = _redact_webhook(str(e.reason), webhook_url) or type(e).__name__
        return False, detail
    except Exception as e:
        detail = _redact_webhook(str(e), webhook_url) or type(e).__name__
        return False, detail


def _skipped(product: str, sha: str, msg: str, dry_run: bool, **extra) -> tuple[dict, str]:
    return {"product": product, "sha": sha, **extra, "skipped": True, "reason": msg, "dry_run": dry_run}, msg


def version(product: str, sha: str, dry_run: bool = False) -> tuple[dict, str]:
    """Tag and publish a semver GitHub release for `product` at `sha`, and optionally post to Discord."""
    sha = (sha or "").strip().lower()
    # A commit SHA only: it goes into an API path and `--target`, and a branch name would tag whatever it
    # points at today.
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
        raise FactoryError(f"bad --sha {sha!r}: a commit SHA (7 to 40 hex characters)")
    if product not in release().get("products", {}):
        raise FactoryError(f"unknown product {product!r}")
    # One run per product at a time: two runs would compute the same tag, or announce the same unposted one.
    with store.lock(f".version-{product}.lock", wait=False) as got:
        if not got:
            raise FactoryError(f"another `factory release version {product}` is running; rerun when it ends")
        return _version(product, sha, dry_run)


def _version(product: str, sha: str, dry_run: bool) -> tuple[dict, str]:
    data = release()
    prod_cfg = data["products"][product]
    if not prod_cfg.get("semver"):
        return _skipped(product, sha, f"versioning off for {product}", dry_run)

    repo = prod_cfg["repo"]
    if len(sha) < 40:  # stored and passed to --target in full, so prefix matches stay unambiguous
        sha = str((sources.gh_json("api", f"repos/{repo}/commits/{sha}") or {}).get("sha") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise FactoryError(f"cannot resolve the commit on {repo}")
    # ponytail: newest 200 releases only; page with `gh api` if a product ever has more.
    releases = sources.gh_json(
        "release", "list", "-R", repo, "--exclude-drafts", "--limit", "200", "--json", "tagName,isPrerelease"
    ) or []
    existing_tags = {str(r.get("tagName") or "").strip() for r in releases}
    latest = _latest_semver(releases)
    # A release this command created whose post or record never happened (Discord down, a crash). Only if
    # the release really exists: a failed `gh release create` leaves an entry with no release behind it.
    earlier = next((v for v in reversed(data["versioned"].get(product, []))
                    if not v.get("posted") and not _sha_matches(v.get("sha"), sha)
                    and v.get("tag") in existing_tags), None)
    if earlier and not dry_run:
        # A newer deploy ran before the rerun that would have finished it: finish it first, whatever this SHA
        # turns out to need, or it is never announced. Stop if that fails, so the next run tries again.
        e_tag = earlier["tag"]
        e_obj, e_text = _announce(product, prod_cfg, earlier["sha"], e_tag, None, "finished an earlier run",
                                  "resumed", [], f"https://github.com/{repo}/releases/tag/{e_tag}")
        if not e_obj["recorded"]:
            return e_obj, e_text + f"\nnot cut: {product} at {sha[:7]} waits until {e_tag} is recorded"
        obj, text = _version(product, sha, dry_run)  # fresh state: that entry is posted now
        return obj, e_text + "\n" + text

    # This SHA's own release first, whatever the compare against the highest tag says (a higher tag made by
    # hand would make it `behind`): done means skip, created but unposted means finish it.
    mine = _versioned(data, product, sha)
    if mine and mine.get("posted"):
        return _skipped(product, sha, f"already released: {mine['tag']} targets {sha[:7]}", dry_run, version=mine["tag"])
    if mine and mine.get("tag") in existing_tags:
        tag = mine["tag"]
        if dry_run:
            return _skipped(product, sha, f"would finish an earlier run: {tag} targets {sha[:7]} but is "
                            "not recorded (post to Discord, then record)", dry_run, version=tag)
        # An earlier run created the release but stopped before recording it (Discord failed, a crash):
        # finish the post and the record. The release page holds the notes, so no bullets here.
        url = f"https://github.com/{repo}/releases/tag/{tag}"
        return _announce(product, prod_cfg, sha, tag, None, "finished an earlier run", "resumed", [], url)

    if not releases:
        prev_ver = None
        new_ver = "0.1.0"
        bump_kind = "initial"
        bump_reason = "first release"
        titles: list[str] = []
    else:
        if latest is None:
            raise FactoryError(f"no published X.Y.Z release for {product} among its newest {len(releases)} releases")
        (major, minor, patch), last_tag = latest
        prev_ver = last_tag

        compare, commits = _compare_commits(repo, last_tag, sha)
        base_sha = ((compare.get("base_commit") or {}).get("sha") or "").strip()
        if compare.get("status") == "identical" or _sha_matches(base_sha, sha):
            return _skipped(product, sha, f"already released: {last_tag} targets {sha[:7]} (made outside "
                            "`factory release version`)", dry_run, version=prev_ver)
        if compare.get("status") == "behind":  # an older SHA redeployed (a rollback): nothing to release
            return _skipped(product, sha, "no new commits", dry_run, version=prev_ver)
        if compare.get("status") != "ahead":
            raise FactoryError(f"{sha[:7]} is not ahead of {last_tag} (compare status {compare.get('status')!r})")
        if not commits:
            return _skipped(product, sha, "no new commits", dry_run, version=prev_ver)

        new_ver, bump_kind, bump_reason = _bump_from_commits(commits, major, minor, patch)
        new_ver = ("v" if last_tag.startswith("v") else "") + new_ver  # keep the repo's tag scheme
        titles = _commit_titles(commits)

    if new_ver in existing_tags or _tag_exists(repo, new_ver):
        raise FactoryError(f"tag {new_ver} already exists on {repo} (a pre-release?); release it by hand or delete it")

    display_name = prod_cfg.get("display_name") or product
    preview_url = f"https://github.com/{repo}/releases/tag/{new_ver}"
    discord_secret = prod_cfg.get("discord_secret")

    if dry_run:
        discord_text = _format_discord_content(display_name, new_ver, titles, preview_url)
        discord_note = f"would post via {discord_secret}" if discord_secret else "off"
        obj = {
            "product": product,
            "sha": sha,
            "version": new_ver,
            "previous_version": prev_ver,
            "bump": bump_kind,
            "reason": bump_reason,
            "discord_text": discord_text,
            "dry_run": True,
        }
        text = (
            f"version: {new_ver} ({bump_reason})\n"
            f"previous: {prev_ver or 'none'}\n"
            f"discord ({discord_note}):\n"
            f"{discord_text}"
        )
        if earlier:
            obj["would_finish"] = earlier["tag"]
            text = f"would first finish {earlier['tag']} ({earlier['sha'][:7]}): created but never recorded\n" + text
        return obj, text

    _mark_created(product, sha, new_ver)
    try:
        out = sources.run(
            "gh", "release", "create", new_ver, "-R", repo, "--target", sha, "--title", new_ver, "--generate-notes"
        )
    except BaseException:
        # A timeout or lost reply can follow a release GitHub did create: keep the entry then, so a rerun
        # finishes it. Drop it only when the tag is surely absent, or it could later match a tag someone
        # else publishes by hand. Unsure (the check fails too): keep it; resume needs the tag to exist anyway.
        try:
            created = _tag_exists(repo, new_ver)
        except Exception:
            created = True
        if not created:
            _unmark_created(product, sha, new_ver)
        raise
    release_url = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "") or preview_url
    obj, text = _announce(product, prod_cfg, sha, new_ver, prev_ver, bump_reason, bump_kind, titles, release_url)
    return obj, text


def _latest_semver(releases: list[dict]) -> tuple[tuple[int, int, int], str] | None:
    """Highest published X.Y.Z by number, not the newest by date: a backport cut after a newer major
    must not become the baseline."""
    best = None
    for r in releases:
        tag = str(r.get("tagName") or "").strip()
        m = _SEMVER_RE.fullmatch(tag)
        if m and not r.get("isPrerelease"):
            key = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if best is None or key > best[0]:
                best = (key, tag)
    return best


def _versioned(data: dict, product: str, sha: str) -> dict | None:
    """The release this command created at `sha`, posted or not; None for a release made any other way."""
    return next((v for v in data["versioned"].get(product, []) if _sha_matches(v.get("sha"), sha)), None)


def _set_versioned(data: dict, product: str, sha: str, tag: str, posted: bool) -> None:
    # Kept outside the journal, which is trimmed to 500 entries for all products: a trimmed record would make
    # a rerun post the same release to Discord again.
    # One entry per release and per commit: a newer tag at the same SHA replaces the old one.
    entries = [v for v in data["versioned"].get(product, []) if v.get("tag") != tag and not _sha_matches(v.get("sha"), sha)]
    entries.append({"sha": sha, "tag": tag, "posted": posted})
    data["versioned"][product] = entries[-200:]


def _mark_created(product: str, sha: str, tag: str) -> None:
    """Note the release before creating it, so a crash or failed post later is finished by the next run."""
    with store.lock():
        data = release()
        _set_versioned(data, product, sha, tag, posted=False)
        save_release(data)


def _unmark_created(product: str, sha: str, tag: str) -> None:
    with store.lock():
        data = release()
        entries = data["versioned"].get(product, [])
        data["versioned"][product] = [v for v in entries if not (v.get("tag") == tag and v.get("sha") == sha
                                                                 and not v.get("posted"))]
        save_release(data)


def _tag_exists(repo: str, tag: str) -> bool:
    """A plain git tag (no release) of that name would make `gh release create --target` reuse it."""
    refs = sources.gh_json("api", f"repos/{repo}/git/matching-refs/tags/{tag}") or []
    return any(r.get("ref") == f"refs/tags/{tag}" for r in refs)


def _announce(product, prod_cfg, sha, ver, prev_ver, reason, bump, titles, release_url) -> tuple[dict, str]:
    """Post to Discord, then record `versioned`. Recorded only once nothing is left to do, so a rerun
    after a failed post (or a crash) finds the release unrecorded and finishes it."""
    display_name = prod_cfg.get("display_name") or product
    discord_secret = prod_cfg.get("discord_secret")
    discord_text = _format_discord_content(display_name, ver, titles, release_url)
    if discord_secret:
        ok, detail = _post_discord(discord_secret, discord_text)
        discord_status = "sent" if ok else f"failed ({detail})"
    else:
        ok, discord_status = True, "off"
    # ponytail: post then record, so record() failing after a sent post makes a rerun post a second, bare
    # announcement. Rare (store lock or disk error) and better than a post that can never be retried.
    if ok:
        record(product, "versioned", sha=sha, note=ver)

    lines = [f"ok: {product} {ver} ({reason}) {release_url}"]
    if discord_secret:
        lines.append(f"discord: {discord_status}")
    if not ok:
        lines.append(f"not recorded: rerun `factory release version {product} --sha {sha}` to retry the post")
    obj = {
        "product": product,
        "sha": sha,
        "version": ver,
        "previous_version": prev_ver,
        "bump": bump,
        "reason": reason,
        "release_url": release_url,
        "discord": discord_status,
        "discord_text": discord_text,
        "recorded": ok,
        "dry_run": False,
    }
    return obj, "\n".join(lines)
