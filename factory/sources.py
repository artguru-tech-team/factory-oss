"""External sources read by the build: GitHub (gh) and DS dashboard notes.

Everything here is read-only (git show, gh list/view; no fetch). The ds-kit plan source lives in ds_kit.py.
"""
import json
import os
import re
import subprocess
import threading
import time
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta, timezone

from . import config, ds_kit, notify, store, team
from .store import FactoryError

# ---------- commands ----------


class GithubRefused(FactoryError):
    """gh is the machine's GitHub login: an instance other than #1 may not use it."""


GITHUB_REFUSED = ("GitHub is not available on this instance: it has no GitHub token of its own. The machine's operator "
                  "saves one with `factory --instance {iid} secret set github-token` (the token on stdin)")
GITHUB_UNREADABLE = ("GitHub is not available on this instance: its saved GitHub token cannot be read (wrong mode or "
                     "owner, or not one line). The machine's operator saves it again with "
                     "`factory --instance {iid} secret set github-token`")
GITHUB_TOKEN = "github-token"  # an added instance's own token, in its secrets/ (never the machine's gh login)
GH_CONFIG = "gh-config"  # an added instance's own, empty gh config dir: gh never reads the machine's hosts.yml
GH_HOME = "gh-home"  # its own, empty HOME for gh and the git gh signs in: never the machine's ~/.netrc or ~/.ssh


def _instance_token():
    """(token, None), or (None, why it cannot be used). A token file of the wrong mode or owner is not "no token":
    the answer says so, so the fix named is the right one."""
    from . import secrets
    if not os.path.exists(store.path("secrets", GITHUB_TOKEN)):
        return None, GITHUB_REFUSED.format(iid=os.path.basename(store.home()))
    try:
        return secrets.get_secret(GITHUB_TOKEN), None
    except (FactoryError, OSError):  # their text names the machine's path: the page of an added instance never shows it
        return None, GITHUB_UNREADABLE.format(iid=os.path.basename(store.home()))


def github_allowed():
    """False on an added instance with no token of its own: callers skip their GitHub reads and show no data."""
    return not store.added_instance() or _instance_token()[0] is not None


class TokenRejected(FactoryError):
    """GitHub rejected the candidate or saved token (HTTP 401)."""


_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def validate_repo_name(repo):
    """Validate an owner/name repo string using GitHub's allowed characters; returns stripped string or raises FactoryError."""
    if not isinstance(repo, str):
        raise FactoryError("repo must be text in the form owner/name")
    # a pasted clone URL works too; GitHub never names a repo "*.git", so the suffix is always the clone form
    clean = re.sub(r"^(?:https?://github\.com/|git@github\.com:)", "", repo.strip()).removesuffix(".git")
    parts = clean.split("/")
    if len(parts) != 2:
        raise FactoryError("Malformed repo name: use the form owner/name (e.g. acme/app).")
    owner, name = parts
    if not _OWNER_RE.fullmatch(owner) or not _REPO_NAME_RE.fullmatch(name) or name in (".", ".."):
        raise FactoryError("Malformed repo name: use the form owner/name with GitHub's allowed characters.")
    return clean


def _added_gh_env(token):
    """Environment for gh on an added instance using a specific token (never the machine's login)."""
    if not store.added_instance():
        raise GithubRefused("Instance #1 uses the machine's GitHub login.")
    if not isinstance(token, str) or not token or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in token):
        raise FactoryError("Paste a single-line GitHub token with no spaces.")
    cfg, home = store.path(GH_CONFIG), store.path(GH_HOME)
    store.mkdir(cfg)
    store.mkdir(home)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "SSH_"))}
    return {**env, "HOME": home, "GH_TOKEN": token, "GH_CONFIG_DIR": cfg, "GH_PROMPT_DISABLED": "1"}


def gh_env():
    """The environment of a gh process: None (inherit, the machine's login) on instance #1. On an added instance,
    its own token, its own empty config dir and HOME, with every GH_, GITHUB_ and SSH_ variable of the machine dropped.
    Every gh process passes env=gh_env()."""
    if not store.added_instance():
        return None
    token, why = _instance_token()
    if token is None:
        raise GithubRefused(why)
    return _added_gh_env(token)


_gh_slots = threading.BoundedSemaphore(8)  # at most 8 gh processes at once: parallel reads stay under GitHub's secondary limits


def _redact(text, token):
    return text.replace(token, "[redacted]") if token and text else text


CHECK_SECONDS = 60  # a whole token check (user plus every repo) runs gh for at most this long, plus any wait for a free gh slot


def run_gh_with_token(token, *args, timeout=20):
    """Run `gh *args` on an added instance with a candidate or saved token, never the machine's login."""
    env = _added_gh_env(token)
    cmd = ("gh", *args)
    try:
        with _gh_slots:
            return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=timeout, env=env).stdout
    except FileNotFoundError:
        raise FactoryError("gh is not installed on this machine")
    except subprocess.CalledProcessError as e:
        raw = _redact((e.stderr or e.stdout or "").strip(), token)
        lines = raw.splitlines()
        msg = lines[-1] if lines else f"exit {e.returncode}"
        low = raw.lower()
        if re.search(r"\bhttp 401\b", low) or "bad credentials" in low or "requires authentication" in low:
            raise TokenRejected("GitHub rejected this token (expired, revoked or mistyped).")
        if "rate limit" in low:
            raise FactoryError("GitHub's rate limit was reached: try again in a few minutes.")
        if re.search(r"\bhttp 40[34]\b", low) or "resource not accessible" in low:
            raise FactoryError("token cannot see it")
        raise FactoryError(f"gh {' '.join(args[:2])} failed: {msg}")
    except subprocess.TimeoutExpired:
        raise FactoryError("GitHub did not answer in time. Try again.")


def check_token_and_repos(token, repos):
    """Validate a candidate token via `gh api user` and check each repo via `gh api repos/<owner>/<name>`.
    Returns (login, {repo: {"visible": bool, "error": str | None}})."""
    deadline = time.monotonic() + CHECK_SECONDS
    out = run_gh_with_token(token, "api", "user")
    try:
        user = json.loads(out)
    except ValueError:
        raise FactoryError("GitHub returned an unreadable response for user check.")
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login.strip():
        raise FactoryError("GitHub did not return a login for this token.")
    login = login.strip()
    seen = {}
    for repo in repos:
        key = norm_repo(repo)
        if not key or key in seen:
            continue
        left = deadline - time.monotonic()
        if left < 1:
            seen[key] = {"visible": None, "error": "GitHub was slow: use Check again"}
            continue
        visible, err = check_repo_with_token(token, repo, timeout=min(20, left))
        seen[key] = {"visible": visible, "error": err}
    return login, seen


def check_repo_with_token(token, repo, timeout=20):
    """Check one repo via `gh api repos/<owner>/<name>` with `token`. Returns (visible, error_or_None): visible is
    False only when GitHub says the token cannot see it, and None when the repo could not be checked (a malformed
    name, a timeout, a rate limit)."""
    try:
        clean = validate_repo_name(repo)
        run_gh_with_token(token, "api", f"repos/{clean}", timeout=timeout)
        return True, None
    except TokenRejected:
        raise
    except FactoryError as e:
        msg = str(e)
        if msg == "token cannot see it":
            return False, "Token cannot see it"
        return None, msg


def _machine_file(rel):
    try:
        with open(os.path.join(store.root(), rel), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def machine_repos_shape_ok(cfg=None):
    """False when `machine_repos` in the machine config is not {instance id: [owner/repo, ...]} (the old shape was a list)."""
    cfg = _machine_file("config.json") if cfg is None else cfg
    v = cfg.get("machine_repos") if isinstance(cfg, dict) else None
    return v is None or (isinstance(v, dict) and all(isinstance(k, str) and isinstance(r, list) for k, r in v.items()))


def machine_repos():
    """The repos the bound instance may read with the machine's gh login (owner decision d3509). An added instance: only
    those listed under its own id in `machine_repos` of the machine's config.json ({"<instance id>": ["owner/repo"]}),
    so no team reads another's repos or instance #1's. An old list-shaped value grants nothing. Instance #1: its own
    products' repos."""
    cfg = _machine_file("config.json")
    repos = []
    v = cfg.get("machine_repos") if isinstance(cfg, dict) else None
    iid = store.instance_id()
    if isinstance(v, dict) and iid and isinstance(v.get(iid), list):
        repos += v[iid]
    if not store.added_instance():
        prods = _machine_file("products.json")
        repos += [r for p in (prods.values() if isinstance(prods, dict) else []) if isinstance(p, dict) for r in p.get("repos") or []]
    return {n for r in repos if isinstance(r, str) and (n := norm_repo(r))}  # never "": a call naming no repo has no allowed repo


MACHINE_READS = {("run", "list"), ("pr", "list")}  # the only gh commands the machine's login runs for an instance


def _machine_gh(cmd):
    """Refuse a machine-login gh call that is not a list of runs or PRs of one repo the machine owner allowed."""
    args = cmd[1:]
    named = [a for a in args if a.startswith(("--repo", "-R"))]  # --repo, --repo=x, -R, -Rx: gh reads the last one it sees
    repo = args[args.index("--repo") + 1] if named == ["--repo"] and "--repo" in args[:-1] else None  # exactly one, plainly spelled
    if tuple(args[:2]) not in MACHINE_READS or not norm_repo(repo) or norm_repo(repo) not in machine_repos():
        raise GithubRefused(f"the machine's GitHub login does not read {repo or 'that'}: it is not one the machine's operator allowed")


def run(*cmd, input=None, machine=False):
    """machine=True: a read the owner let every instance make with the machine's login (the phone digest, d3509).
    It is held to machine_repos() here, whoever calls."""
    tool = os.path.basename(cmd[0])
    if machine and tool == "gh":
        _machine_gh(cmd)
        env = None
    elif tool == "gh":  # the door for gh: an added instance runs it with its own token only
        env = gh_env()
    elif store.added_instance():  # git and the rest would run with the machine's files and credentials
        raise GithubRefused(f"{tool} is not available on this instance: only gh runs here, with the instance's own token")
    else:
        env = None
    try:
        with _gh_slots if tool == "gh" else nullcontext():
            return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120, env=env, input=input).stdout
    except FileNotFoundError:
        raise FactoryError(f"{cmd[0]} is not installed")
    except subprocess.CalledProcessError as e:
        lines = (e.stderr or e.stdout or "").strip().splitlines()
        raise FactoryError(f"{' '.join(cmd[:3])} failed: {lines[-1] if lines else 'exit ' + str(e.returncode)}")
    except subprocess.TimeoutExpired:
        raise FactoryError(f"{' '.join(cmd[:3])} timed out")


def gh_json(*args):
    return json.loads(run("gh", *args))


def read_json_file(p):
    try:
        with open(os.path.expanduser(p), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def iso_day(s):
    return s[:10] if s else None


# ---------- pull requests ----------

BAD = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
PR_FIELDS = "number,title,state,isDraft,statusCheckRollup,reviewDecision,mergedAt"


def ci_of(checks):
    if not checks:
        return "none"
    if any((c.get("conclusion") or c.get("state") or "") in BAD for c in checks):
        return "fail"
    if any(c.get("status") not in (None, "COMPLETED") or c.get("state") in ("PENDING", "EXPECTED") for c in checks):
        return "run"
    return "pass"


def pr_row(p):
    if p["state"] == "MERGED":
        status = "Merged"
    elif p["state"] == "CLOSED":
        status = "Closed"
    elif p.get("isDraft"):
        status = "Draft"
    else:
        status = {"APPROVED": "Approved", "CHANGES_REQUESTED": "Changes requested",
                  "REVIEW_REQUIRED": "Review required"}.get(p.get("reviewDecision") or "", "Open")
    return [p["title"], ci_of(p.get("statusCheckRollup")), status]


PR_REF = re.compile(r"^(?:([A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)#)?([0-9]+)$")


def pr_key(ref, default_repo):
    """'1252' or 'owner/repo#1252' -> 'owner/repo#1252'."""
    m = PR_REF.match(str(ref))
    if not m or not (m.group(1) or default_repo):
        raise FactoryError(f"bad PR reference {ref!r}: use a number (the product's first repo) or owner/repo#N")
    return f"{m.group(1) or default_repo}#{int(m.group(2))}"


MERGED_PRS_REL = "prs-merged.json"  # a merged PR never changes state again: read it from GitHub once
MERGED_AT_REL = "prs-merged-at.json"  # merge times kept separate so prs-merged.json stays 3-element for older versions


def norm_repo(val):
    return val.strip().lower() if isinstance(val, str) else ""


def _read_cache(rel):
    try:
        data = store.read(rel, {})
        return data if isinstance(data, dict) else {}
    except FactoryError:  # only a cache: a bad file means reading GitHub again, never a broken build
        return {}


def _merged_prs():
    return _read_cache(MERGED_PRS_REL)


def _merged_at():
    return _read_cache(MERGED_AT_REL)


def _has_time(v):
    if isinstance(v, dict):
        return bool(v.get("mergedAt"))
    if isinstance(v, list):
        return len(v) > 3 and v[3] is not None
    return v is not None


def norm_cache(mapping):
    """Normalize merged cache keys to lowercase; when two spellings exist, keep the one with a merge time."""
    out = {}
    if not isinstance(mapping, dict):
        return out
    for k, v in mapping.items():
        if not isinstance(k, str):
            continue
        lk = k.lower()
        if lk not in out or (_has_time(v) and not _has_time(out[lk])):
            out[lk] = v
    return out


def _resolved_cache(mapping, loader, normalized):
    if mapping is None:
        return norm_cache(loader())
    return mapping if normalized else norm_cache(mapping)


def _write_merged(entries, times):
    with store.lock("prs-merged.lock"):  # its own lock: `factory plan phase` calls this under the state lock
        store.write(MERGED_PRS_REL, {**_merged_prs(), **entries})
        store.write(MERGED_AT_REL, {**_merged_at(), **times})


def pr_state(repo, n, cache=None, merged=None, persist=True, merged_at=None, normalized=False):
    """Check a PR's state from the merged cache or GitHub: returns (state, mergedAt)."""
    key = pr_key(f"{repo}#{n}", None)
    ckey = key.lower()
    if cache is not None and ckey in cache:
        return cache[ckey]
    cached = _resolved_cache(merged, _merged_prs, normalized).get(ckey)
    if cached and (isinstance(cached, list) and len(cached) >= 3 and cached[2] == "Merged"
                   or isinstance(cached, dict) and cached.get("state") == "MERGED"):
        if isinstance(cached, dict):
            m = cached.get("mergedAt")
        else:
            m = cached[3] if len(cached) > 3 else None
        if m is None:
            at_map = _resolved_cache(merged_at, _merged_at, normalized)
            if ckey in at_map:
                m = at_map[ckey]
        res = ("merged", m)
        if cache is not None:
            cache[ckey] = res
        return res
    try:
        data = gh_json("pr", "view", str(n), "--repo", repo, "--json", "state,mergedAt,title")
        st = data.get("state")
        if st == "MERGED":
            m = data.get("mergedAt")
            res = ("merged", m)
            if persist:
                try:
                    _write_merged({key: [data.get("title") or "", "none", "Merged"]}, {key: m})
                except Exception:
                    pass
        elif st in ("OPEN", "CLOSED"):
            res = (st.lower(), None)
        else:
            res = (None, None)
    except Exception:
        res = (None, None)
    if cache is not None:
        cache[ckey] = res
    return res


def prs_for(keys, warnings):
    """Title, CI state and status of each PR key, one gh call per repo plus one per PR not open
    and not already known merged. A repo or PR gh cannot read is left out (the page shows
    "Not found on GitHub") and warned about."""
    if not github_allowed():
        return {}
    out, by_repo = {}, {}
    merged, found, found_at = norm_cache(_merged_prs()), {}, {}
    for k in keys:
        repo, n = k.split("#")
        by_repo.setdefault(repo, set()).add(int(n))
    for repo, nums in by_repo.items():
        try:
            open_prs = gh_json("pr", "list", "--repo", repo, "--state", "open", "--limit", "200", "--json", PR_FIELDS)
        except FactoryError as e:
            warnings.append(f"PRs of {repo} not shown: {e}")
            continue
        for p in open_prs:
            if p["number"] in nums:
                out[f"{repo}#{p['number']}"] = pr_row(p)
        for n in nums:
            k = f"{repo}#{n}"
            if k in out:
                continue
            ck = k.lower()
            v = merged.get(ck)
            if isinstance(v, list) and len(v) >= 3:
                out[k] = v[:3]
                continue
            if isinstance(v, dict) and v.get("state") == "MERGED":
                out[k] = [v.get("title") or "", "none", "Merged"]
                continue
            try:
                p = gh_json("pr", "view", str(n), "--repo", repo, "--json", PR_FIELDS)
                out[k] = pr_row(p)
            except FactoryError as e:
                warnings.append(f"PR {repo}#{n} not shown: {e}")
                continue
            # its CI can still change after the merge (checks running, a rerun of a failure): keep reading those
            if out[k][2] == "Merged" and out[k][1] in ("pass", "none"):
                found[k] = out[k]
                found_at[k] = p.get("mergedAt")
    if found:
        _write_merged(found, found_at)
    return out


# ---------- phases counted from their PRs ----------

def phase_counts(ph, rows):
    """(merged, inPR, closed) units of a phase with linked PRs, read from prs_for rows; None when it
    has no PRs or a PR could not be read (its stored counts then stand). Each linked PR carries the
    units given to it (`--pr 222:9`, default 1); units no PR carries stay to do."""
    links = ph.get("prs") or []
    if not links or any(k not in rows for k, _ in links):
        return None
    out = {"Merged": 0, "Closed": 0, "open": 0}
    for k, units in links:
        st = rows[k][2]
        out[st if st in ("Merged", "Closed") else "open"] += units
    return out["Merged"] + ph.get("handMerged", 0), out["open"], out["Closed"]


def phase_prs_keys(projects):
    """Every PR key a manual build project names, on the project or on a phase."""
    return sorted({k for p in projects if p["kind"] == "build" and p.get("source") != "ds-kit"
                   for k in p.get("prs", []) + [k for ph in p.get("phases", []) for k, _ in ph.get("prs", [])]})


def stale_phases(projects, rows, today):
    """Warnings for phases whose counts look out of date: units in PR while no PR of theirs (or of the
    project, for a phase with none) is open, or more than 2 days past due and not all merged."""
    out = []
    for p in projects:
        if p["kind"] != "build" or p.get("source") == "ds-kit":
            continue
        for ph in p.get("phases", []):
            got = phase_counts(ph, rows)
            merged, in_pr = (got[0], got[1]) if got else (ph["merged"], ph["inPR"])
            keys = [k for k, _ in ph.get("prs") or []] or p.get("prs", [])
            # a PR gh could not read says nothing about the phase: the read failure is reported on its own
            if in_pr and all(k in rows for k in keys) and not any(rows[k][2] not in ("Merged", "Closed") for k in keys):
                out.append(f"{p['id']}: phase {ph['name']} counts {in_pr} in PR but none of its PRs is open "
                           f"(factory plan units {p['id']} \"{ph['name']}\" ..., or link them: factory plan phase ... --pr N:UNITS)")
            late = (today - date.fromisoformat(ph["due"])).days
            if late > 2 and merged + ph["blocked"] < ph["total"]:
                out.append(f"{p['id']}: phase {ph['name']} is {late} days past due at {merged} of {ph['total']} merged")
        # an open PR no phase links will never move the bar: its phase stays typed by hand (2026-11-03).
        # Merged ones are left alone: linking them after the fact can undercount a hand-counted phase.
        linked = {k for ph in p.get("phases", []) for k, _ in ph.get("prs") or []}
        loose = [k for k in p.get("prs", []) if k not in linked and k in rows and rows[k][2] not in ("Merged", "Closed")]
        if p.get("phases") and loose:
            out.append(f"{p['id']}: open {', '.join(loose)} not linked to a phase, so its progress is typed by hand "
                       f"(factory plan phase {p['id']} \"<phase>\" --total T --start D --due D --pr N:UNITS, "
                       f"listing the phase's existing links too: --pr replaces them; --keep-merged on a first link "
                       f"keeps its units merged by hand)")
    return out


# ---------- run lane ----------

RUN_DAYS = 14
ISSUE_LIMIT = 1000


def run_lane(product, today=None):
    """Intake vs closed over 14 days and the open items, from issues with the run labels."""
    today = today or date.today()
    start = today - timedelta(days=RUN_DAYS - 1)
    issues, repos = {}, product.get("repos", [])
    for i, repo in enumerate(repos):
        for label in product.get("run_labels", []):
            got = gh_json("issue", "list", "--repo", repo, "--state", "all", "--label", label, "--limit", str(ISSUE_LIMIT),
                          "--json", "number,title,createdAt,closedAt,state")
            if len(got) >= ISSUE_LIMIT:
                raise FactoryError(f"{repo} has {ISSUE_LIMIT}+ issues labelled {label}: raise ISSUE_LIMIT, the counts would be wrong")
            for it in got:
                name = ("" if i == 0 else repo.split("/")[1]) + f"#{it['number']}"
                issues[name] = it
    open_at_start = sum(1 for it in issues.values() if iso_day(it["createdAt"]) < start.isoformat()
                        and (not it["closedAt"] or iso_day(it["closedAt"]) >= start.isoformat()))
    daily = []
    for d in range(RUN_DAYS):
        day = (start + timedelta(days=d)).isoformat()
        came = sum(1 for it in issues.values() if start.isoformat() <= iso_day(it["createdAt"]) <= day)
        closed = sum(1 for it in issues.values() if it["closedAt"] and start.isoformat() <= iso_day(it["closedAt"]) <= day)
        daily.append([open_at_start + came, closed])
    items = sorted(([name, it["title"], iso_day(it["createdAt"]), "Open"] for name, it in issues.items()
                    if it["state"] == "OPEN"), key=lambda x: x[2])
    return daily, items


def ds_notes_items(project, notes_path=None, answered_path=None):
    """Inbox items for the open decisions and actions."""
    notes_path = notes_path or ds_kit.kit_notes()
    answered_path = answered_path or config.get("kit.answered")
    if answered_path is not None and not isinstance(answered_path, str):
        raise FactoryError("kit.answered must be a path")
    if not notes_path:
        raise FactoryError("no notes file: pass --notes or factory config set kit.notes <path>")
    store.find_project(project)
    notes_path = os.path.expanduser(notes_path)
    notes = read_json_file(notes_path)
    done = read_json_file(os.path.expanduser(answered_path)) if answered_path else {}
    if not notes:
        raise FactoryError(f"no notes at {notes_path}")
    at = store.iso(datetime.fromtimestamp(os.path.getmtime(notes_path), timezone.utc))
    out = []
    for d in notes.get("decisions", []):
        if d["id"] in done:
            continue
        store.check_id("ds-" + d["id"], "decision id")
        if not all(re.fullmatch(r"[a-z0-9]{1,12}", o[0]) for o in d["options"]):
            raise FactoryError(f"decision {d['id']}: option keys must be a-z or 0-9")
        why = d.get("why", "")
        applied = d.get("reco") in {o[0] for o in d["options"]} and ("par défaut" in why.lower() or "by default" in why.lower())
        out.append({"id": "ds-" + d["id"], "project": project, "kind": "applied" if applied else "urgent",
                    "title": d["title"], "short": "Applied by default" if applied else "Decision", "from": None,
                    "thread": None,
                    "at": at, "context": d.get("context", "") + (f" See {d['link']}." if d.get("link") else ""),
                    "options": [list(o) for o in d["options"]], "reco": d.get("reco"), "why": why})
    for x in notes.get("actions", []):
        if x["id"] in done:
            continue
        store.check_id("ds-" + x["id"], "action id")
        out.append({"id": "ds-" + x["id"], "project": project, "kind": "action", "title": x["title"],
                    "short": "Action for you", "from": None, "thread": None, "at": at,
                    "context": x.get("context", "") + (f" See {x['link']}." if x.get("link") else ""),
                    "options": [["done", "Done"], ["blocked", "Blocked"]], "reco": None, "why": ""})
    return out


# ---------- doctor ----------


def doctor_checks():
    from . import t3, tokens
    checks = []

    def check(name, fn):
        try:
            checks.append((name, True, fn() or "ok"))
        except FactoryError as e:
            checks.append((name, False, str(e)))
        except Exception as e:  # an unexpected error fails this check only, so the others still report
            checks.append((name, False, f"{type(e).__name__}: {e}"))

    def key_mode():
        store.key()
        return store.check_mode_600(".key")

    def products():
        ps = store.products()
        if not ps:
            raise FactoryError("no products: factory product set acme --name Acme --workspace ... --repo ...")
        return ", ".join(ps)

    def t3_db():
        with closing(t3.connect()) as con:
            unknown = t3.unknown_statuses(t3.agents(store.products(), store.projects(), con=con)[0])
        if unknown:
            raise FactoryError(f"unknown T3 run status(es) {sorted(unknown)}: factory/t3.py KNOWN_RUN must learn them")
        return t3.db_path() + " (schema and run statuses ok)"

    def usage():
        _, at = tokens.load()
        return f"{tokens.cache_path()} (scanned {at.strftime('%Y-%m-%d %H:%M')} UTC)"

    def gh():
        run("gh", "auth", "status")
        return "logged in"

    def relay_check():
        from . import relay
        return relay.doctor_status()

    def phases():
        ps = [p for p in store.projects() if p["kind"] == "build" and p.get("source") != "ds-kit"]
        unread = []  # a PR gh cannot read is reported as such, not as a stale phase
        rows = prs_for(phase_prs_keys(ps), unread)
        found = unread + stale_phases(ps, rows, date.today())
        if found:
            raise FactoryError("; ".join(found))
        return f"{sum(len(p['phases']) for p in ps)} phases current"

    check("state", key_mode)
    check("relay", relay_check)
    check("products", products)
    check("t3 database", t3_db)
    check("token scan", usage)
    check("gh", gh)
    check("phases", phases)
    for p in store.products().values():
        for repo in p.get("repos", []):
            check(f"repo {repo}", lambda repo=repo: run("gh", "repo", "view", repo, "--json", "name") and "reachable")

    def access():
        team, aud = config.get("access.team"), config.get("access.aud")
        if team is None and aud is None:
            return "not configured: tunnelled requests are refused"
        if not isinstance(team, str) or not team.startswith("https://") or not isinstance(aud, str) or not aud:
            raise FactoryError("access.team must be https://<team>.cloudflareaccess.com and access.aud set")
        machine_aud = config.get("access.machine_aud")
        if machine_aud is None:
            return team
        if not isinstance(machine_aud, str) or not machine_aud or machine_aud != machine_aud.strip() or machine_aud == aud:
            raise FactoryError("access.machine_aud must be the machines app AUD tag: not empty, no spaces around it, not access.aud")
        return team + " (+ machines app)"

    def team_config():
        people, problems = team.parse(config.get("team"))
        known = {p["id"] for p in store.projects()}
        problems += [f"team.people.{p['id']}.projects.{k} is not a project" for p in people or [] for k in p["projects"] if k not in known]
        if problems:
            raise FactoryError("; ".join(problems))
        if people is None:
            return "no people configured: whoever passes the login is the owner"
        return f"{len(people)} people, {sum(p['role'] == 'owner' for p in people)} owner(s)"

    def board_labels():
        from . import board
        missing = board.missing_labels_for_products()
        return "; ".join(missing) if missing else "all labels present"

    check("access", access)
    check("team", team_config)
    check("mail", notify.check)
    check("board labels", board_labels)
    if any(p.get("source") == "ds-kit" for p in store.projects()):
        def kit():
            repo = ds_kit.kit_repo()
            if not repo:
                raise FactoryError("a ds-kit project exists but kit.repo is unset (factory config set kit.repo <path>)")
            ref = ds_kit.kit_ref()
            return run("git", "-C", repo, "rev-parse", "--short", ref).strip() + f" ({ref})"

        def notes():
            kn = ds_kit.kit_notes()
            if not kn or not os.access(kn, os.R_OK):
                raise FactoryError(f"cannot read {kn}")
            return kn
        check("ds kit", kit)
        check("ds notes", notes)

    from . import sweep
    checks.extend(sweep.doctor_checks())
    from . import fixlane
    check("fixlane", fixlane.doctor)
    from . import office
    check("office", office.doctor_status)
    check("machines", office.doctor_machines)
    return checks
