"""Outside contributions: list what non-collaborators have open, and mirror a fork PR's head to `contrib/pr-N`
in the base repo so CI runs on that SHA with the repo's secrets. The mirror is for CI only: the contributor's
own PR is the one that merges, so they stay its author. Issue and PR text is untrusted data."""
import re
from datetime import datetime, timezone
from fnmatch import fnmatchcase

from . import selfupdate, sources, store
from .store import FactoryError

INSIDERS = {"OWNER", "MEMBER", "COLLABORATOR"}
# a PR touching one of these is `needs-owner`: never merged without an owner decision
SENSITIVE = ("hooks/*", ".github/*", "bin/*", "skills/*", "agents/*", ".claude/*", "CLAUDE.md", "AGENTS.md",
             "*conftest.py", "factory/selfupdate*.py", "factory/review*.py", "factory/merges.py",
             "factory/secrets.py", "factory/access_jwt.py", "factory/github_access.py", "factory/contrib.py")
MAX_PAGES = 30  # 3000 rows, which is also where GitHub stops listing a PR's files
WORKFLOWS = ".github"  # workflows and any local action they use run from the pushed commit


def _pages(path):
    out = []
    sep = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        batch = sources.gh_json("api", f"{path}{sep}per_page=100&page={page}")
        out.extend(batch)
        if len(batch) < 100:
            break
    return out


def origin_repo():
    try:
        return selfupdate._github_repo(".")
    except FactoryError:
        raise FactoryError("no github.com origin in this directory: run inside a checkout of the repo")


def repos(repo=None):
    """--repo, else the `factory` product's repos, else this checkout's origin."""
    if repo:
        return [sources.validate_repo_name(repo)]
    return list((store.products().get("factory") or {}).get("repos") or []) or [origin_repo()]


def printable(text):
    """Text an outsider wrote, safe for a terminal: one line, no escape codes."""
    return "".join(c if c.isprintable() else " " for c in str(text or ""))


def _login(item):
    return (item.get("user") or {}).get("login") or ""


def _sensitive_of(repo, number):
    files = _pages(f"repos/{repo}/pulls/{number}/files")
    names = [n for f in files for n in (f["filename"], f.get("previous_filename")) if n]
    hit = sorted({n for n in names if any(fnmatchcase(n, pat) for pat in SENSITIVE)})
    if len(files) >= MAX_PAGES * 100:
        hit.append("(too many files to check them all)")
    return hit


def list_items(repo_list, now=None):
    """Open issues and PRs by people who are not collaborators (bots skipped)."""
    now = now or datetime.now(timezone.utc)
    rows = []
    for repo in repo_list:
        mirrors = None
        for item in _pages(f"repos/{repo}/issues?state=open"):
            author, n = _login(item), item["number"]
            if item.get("author_association") in INSIDERS or author.endswith("[bot]"):
                continue
            is_pr = "pull_request" in item
            age = now - datetime.fromisoformat(item["created_at"])
            row = {"repo": repo, "kind": "pr" if is_pr else "issue", "number": n, "author": author,
                   "ageHours": int(age.total_seconds() // 3600), "title": item.get("title") or ""}
            theirs, replies = [item["created_at"]], []
            notes = _pages(f"repos/{repo}/issues/{n}/comments")
            if is_pr:
                sha = sources.gh_json("api", f"repos/{repo}/pulls/{n}")["head"]["sha"]
                if mirrors is None:
                    mirrors = _mirrors(repo)
                hit = _sensitive_of(repo, n)
                row.update(sha=sha, mirrored=mirrors.get(n) == sha,
                           needsOwner=bool(hit), sensitive=hit)
                notes += _pages(f"repos/{repo}/pulls/{n}/comments") + _pages(f"repos/{repo}/pulls/{n}/reviews")
                # ponytail: GitHub gives no push time here, so the head commit's date (set by the author)
                # stands for it; `mirrored: false` still shows a new head.
                theirs.append(sources.gh_json("api", f"repos/{repo}/commits/{sha}")["commit"]["committer"]["date"])
            for note in notes:
                at = note.get("submitted_at") or note.get("created_at")  # a pending review has neither
                if not at:
                    continue
                if _login(note) == author:
                    theirs.append(at)
                elif note.get("author_association") in INSIDERS:
                    replies.append(at)
            row["answered"] = any(at > max(theirs) for at in replies)  # all UTC ISO strings
            rows.append(row)
    return rows


def _mirrors(repo):
    """{PR number: SHA} of the repo's contrib/pr-N branches."""
    out = {}
    for ref in sources.gh_json("api", f"repos/{repo}/git/matching-refs/heads/contrib/pr-"):
        m = re.fullmatch(r"refs/heads/contrib/pr-(\d+)", ref["ref"])
        if m:
            out[int(m[1])] = ref["object"]["sha"]
    return out


def clean(repo_list, dry=False):
    """Delete the contrib/pr-N branches whose PR is merged or closed."""
    gone = []
    for repo in repo_list:
        for number in _mirrors(repo):
            try:
                state = sources.gh_json("api", f"repos/{repo}/pulls/{number}")["state"]
            except FactoryError:  # not a PR (or unreadable): keep the branch, clean the others
                continue
            if state != "closed":  # merged is closed too
                continue
            if not dry:
                sources.run("gh", "api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/contrib/pr-{number}")
            gone.append({"repo": repo, "number": number, "branch": f"contrib/pr-{number}", "deleted": not dry})
    return gone


def _git(*args):
    return sources.run("git", *args).strip()


def _open_fork_head(repo, number):
    pr = sources.gh_json("api", f"repos/{repo}/pulls/{number}")
    if pr.get("state") != "open":
        raise FactoryError(f"{repo}#{number} is not open")
    source = ((pr["head"].get("repo") or {}).get("full_name") or "")  # empty: the fork was deleted
    if source.lower() == repo.lower():
        raise FactoryError(f"{repo}#{number} is not from a fork: CI already runs on its branch")
    return pr["head"]["sha"]


def mirror(number, reviewed, repo=None, dry=False):
    """Push the fork PR's exact head SHA to `contrib/pr-<number>` through this checkout's origin, only
    when it is the SHA the maintainer read (`reviewed`, all 40 characters: a short prefix can be
    ground onto a new commit): the author can push a new head between the review and the mirror."""
    reviewed = str(reviewed or "").lower()
    if not re.fullmatch(r"[0-9a-f]{40}", reviewed):
        raise FactoryError("give the full 40-character head SHA you reviewed")
    here = origin_repo()
    repo = sources.validate_repo_name(repo) if repo else here
    if repo.lower() != here.lower():
        raise FactoryError(f"run inside a checkout of {repo}: origin here is {here}")
    sha = _open_fork_head(repo, number)
    if sha.lower() != reviewed:
        raise FactoryError(f"{repo}#{number} head is {sha[:12]}, not the {reviewed[:12]} you reviewed: "
                           "read the new diff, then mirror that SHA")
    _git("fetch", "--quiet", "--no-tags", "origin", "HEAD")
    trusted = _git("ls-tree", "--full-tree", "FETCH_HEAD", WORKFLOWS)
    _git("fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{number}/head")
    if _git("rev-parse", "FETCH_HEAD") != sha:
        raise FactoryError(f"{repo}#{number} changed while it was fetched: run mirror again")
    # A push runs the workflow files of the pushed commit, with this repo's secrets. No override on purpose.
    if _git("ls-tree", "--full-tree", sha, WORKFLOWS) != trusted:
        raise FactoryError(f"refused: {WORKFLOWS} at {sha[:12]} differs from the default branch, and a push would "
                           "run the PR's copy with this repo's secrets. Ask the author to update their branch; "
                           "a PR that edits a workflow needs an owner decision")
    hit = _sensitive_of(repo, number)
    if _open_fork_head(repo, number) != sha:
        raise FactoryError(f"{repo}#{number} changed before the push: run mirror again")
    branch = f"contrib/pr-{number}"
    if not dry:
        _git("push", "--quiet", "origin", f"+{sha}:refs/heads/{branch}")
    return {"repo": repo, "number": number, "sha": sha, "branch": branch, "pushed": not dry,
            "runs": f"https://github.com/{repo}/actions?query=branch%3Acontrib%2Fpr-{number}",
            "needsOwner": bool(hit), "sensitive": hit}
