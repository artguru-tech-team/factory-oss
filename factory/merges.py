"""The daily merge batch: one owner answer each morning for every review-clean PR.

The batch covers only what nothing else merges: live products on the `factory`
flow and every `shadow` product (the develop queue merges every other live
product), plus any repo in config `merges.repos` that is no product's repo.
`merges ask` (cron, weekdays 08:30) lists their open PRs, keeps the ones that
pass the same checks as the queue's recheck (`factory/review` SUCCESS on the
head, CI green, the wanted base, not draft, no `no-release` label, not a
release PR, product not paused or held, not held in `queue_actions`), leaves
out any PR that already has its own open merge ask, and files one action item
listing them. The batch is stored in `merges.json` with each PR's exact head.
`merges apply` (cron, every 15 min) reads the answered batches: `b` drops the
batch, `a` merges every listed PR that still passes the checks on its exact
stored head (a `skip #N` note leaves one out). The note must hold nothing but
skip clauses; anything else means the owner said something the batch did not
understand, and nothing merges. Agents never merge and never ask per PR: they
post the `factory/review` status and stop (a PR in a product the develop
queue merges needs no ask either); the batch asks."""
import re
import sys

from . import config, release, review_trust, sources, store
from .queue import (BAD_CONCLUSIONS, RELEASE_HEAD_RE, _split_repo,
                    paused_or_held, wanted_base)
from .store import FactoryError

MERGES_REL = "merges.json"
SENDER = "merges"
DEFAULT_PROJECT = "factory-run"

# The PR fields both queries select, defined once and shared.
_PR_FIELDS = """        number
        title
        state
        isDraft
        baseRefName
        headRefName
        headRefOid
        labels(first: 50) {
          nodes {
            name
          }
        }
        commits(last: 1) {
          nodes {
            commit {
              oid
              statusCheckRollup {
                state
                contexts(first: 100) {
                  nodes {
                    __typename
                    ... on CheckRun {
                      name
                      conclusion
                    }
                    ... on StatusContext {
                      context
                      state
                      description
                      targetUrl
                      creator {
                        login
                      }
                    }
                  }
                }
              }
            }
          }
        }"""

LIST_QUERY = """query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      name
    }
    pullRequests(states: OPEN, first: 100, after: $cursor) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
""" + _PR_FIELDS + """
      }
    }
  }
}"""

CHECK_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      name
    }
    pullRequest(number: $number) {
""" + _PR_FIELDS + """
    }
  }
}"""

_NUM_RE = re.compile(r"#(\d+)")

_SKIP_WORD_RE = re.compile(r"skip\b\s*:?\s*(?:PR\b\s*)?", re.IGNORECASE)
_REF_RE = re.compile(r"([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+)?\s*#(\d+)")
_BETWEEN_RE = re.compile(r"[\s,;\n]*\band\b[\s,;\n]*|[\s,;\n]+", re.IGNORECASE)



def _batch_base(prod):
    """The base the batch merges onto: the queue's base on the factory flow, else the product's own base
    (default develop), so a shadow product registered with --base main is not left without a merge path."""
    return wanted_base(prod) if prod.get("flow") == "factory" else (prod.get("base") or "develop")

def _parse_pr(node: dict) -> dict:
    """One PR row from either query: the head, and the facts the checks need."""
    commits_nodes = (node.get("commits") or {}).get("nodes") or []
    commit = commits_nodes[0].get("commit") if commits_nodes else {}
    head = node.get("headRefOid") or commit.get("oid") or ""
    if node.get("headRefOid") and commit.get("oid") and node["headRefOid"] != commit["oid"]:
        # CI and review were read from a commit other than the head: never vouch for it
        return {"number": node.get("number"), "title": node.get("title", ""), "state": "MOVED",
                "is_draft": bool(node.get("isDraft")), "head": head,
                "base": node.get("baseRefName", ""), "head_ref": node.get("headRefName", ""),
                "labels": [], "failing": 1, "pending": False, "review_state": None,
                "review_description": "", "review_creator": None, "review_target_url": None}

    rollup = commit.get("statusCheckRollup") or {}
    contexts_nodes = (rollup.get("contexts") or {}).get("nodes") or []
    failing = 0
    pending = False
    review_state = None
    review_description = ""
    review_creator = None
    review_target_url = None
    for ctx in contexts_nodes:
        if ctx.get("__typename") == "CheckRun":
            conc = (ctx.get("conclusion") or "").upper()
            if conc in BAD_CONCLUSIONS:
                failing += 1
            elif conc not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
                pending = True
        elif ctx.get("__typename") == "StatusContext":
            state = (ctx.get("state") or "").upper()
            if ctx.get("context") == "factory/review":
                review_state = state
                review_description = ctx.get("description") or ""
                review_creator = ((ctx.get("creator") or {}).get("login") or "").strip() or None
                review_target_url = ctx.get("targetUrl")
            if state in ("FAILURE", "ERROR"):
                failing += 1
            elif state in ("PENDING", "EXPECTED"):
                pending = True
    rollup_state = (rollup.get("state") or "").upper()
    if rollup_state in ("FAILURE", "ERROR") and failing == 0:
        failing = 1
    elif rollup_state in ("PENDING", "EXPECTED"):
        pending = True

    labels_nodes = (node.get("labels") or {}).get("nodes") or []
    labels = [lbl.get("name") for lbl in labels_nodes if isinstance(lbl, dict) and lbl.get("name")]
    return {
        "number": node.get("number"),
        "title": node.get("title", ""),
        "state": (node.get("state") or "OPEN").upper(),
        "is_draft": bool(node.get("isDraft")),
        "head": head,
        "base": node.get("baseRefName", ""),
        "head_ref": node.get("headRefName", ""),
        "labels": labels,
        "failing": failing,
        "pending": pending,
        "review_state": review_state,
        "review_description": review_description,
        "review_creator": review_creator,
        "review_target_url": review_target_url,
    }


def _check(pr: dict, held: bool, base: str, repo: str = "") -> tuple[bool, str]:
    """The batch's gate: the same checks as the queue's recheck, plus the
    batch's own base and release-PR rules."""
    if pr["state"] == "MOVED":
        return False, "head moved while reading checks, retry"
    if pr["state"] != "OPEN":
        return False, f"PR is {pr['state'].lower()}, not open"
    if pr["is_draft"]:
        return False, "PR is draft"
    if not pr["head"]:
        return False, "head commit unknown"
    if pr["base"] != base:
        return False, f"base is {pr['base']}, not {base}"
    if RELEASE_HEAD_RE.match(pr["head_ref"]) or pr["title"].lower().startswith("release:"):
        return False, "release PR in flight (the release manager ships it)"
    if pr["failing"] > 0:
        return False, "checks failing on the head commit"
    if pr["pending"]:
        return False, "checks still running"
    if pr["review_state"] != "SUCCESS":
        return False, f"factory/review is {pr['review_state'] or 'missing'}, needs SUCCESS"
    if why := review_trust.base_mismatch_reason(pr.get("review_description"), pr.get("base")):
        return False, why
    if repo and config.review_creators(repo) is not None:
        if not review_trust.ci_review_ok(
            repo, pr.get("number"), pr.get("head"), pr.get("review_creator"), pr.get("review_target_url")
        ):
            return False, review_trust.REFUSAL_REASON
    if "no-release" in pr["labels"]:
        return False, "has no-release label"
    if held:
        return False, "held in queue_actions"
    return True, "ok"


def _scope(data: dict) -> list[dict]:
    """The repos only the batch merges, each with its wanted base: live
    products on the factory flow and every shadow product (the develop queue
    merges every other live product), then `merges.repos` entries that are no
    product's repo (base: the repo's default branch). Order kept, duplicates
    dropped; a repo that is a product's repo follows that product's rule."""
    rows: list[dict] = []
    seen: set[str] = set()
    for name in sorted(data.get("products", {})):
        prod = data["products"][name]
        if not isinstance(prod, dict) or not prod.get("repo"):
            continue
        repo = prod["repo"]
        seen.add(repo.lower())
        if prod.get("mode", "shadow") == "live" and prod.get("flow") != "factory":
            continue  # the develop queue merges these
        rows.append({"repo": repo, "base": _batch_base(prod), "product": name})
    extra = config.get("merges.repos", [])
    if isinstance(extra, str):
        extra = [extra]
    if not isinstance(extra, list):
        raise FactoryError("config merges.repos is not a list of owner/repo")
    for repo in extra:
        if not isinstance(repo, str) or "/" not in repo or not repo.strip():
            raise FactoryError(f"config merges.repos has a bad repo {repo!r}: use owner/repo")
        r = repo.strip()
        if r.lower() in seen:
            continue  # a product's repo follows the product's own rule
        seen.add(r.lower())
        rows.append({"repo": r, "base": None, "product": None})
    return rows


def _product_for(data: dict, repo: str) -> tuple[str | None, dict | None]:
    """The product a repo belongs to (case-insensitive, first wins), or None."""
    for name, prod in data.get("products", {}).items():
        if isinstance(prod, dict) and (prod.get("repo") or "").lower() == repo.lower():
            return name, prod
    return None, None


def _held(actions: dict, repo: str, number) -> bool:
    flags = actions.get(f"{repo}#{number}")
    return isinstance(flags, dict) and ("hold" in flags or "close" in flags)


def _own_merge_ask(box_items: list, repo: str, number) -> bool:
    """An open item whose title starts with 'Merge' and names that PR number."""
    for it in box_items:
        title = it.get("title") or ""
        if title.startswith("Merge") and str(number) in _NUM_RE.findall(title):
            return True
    return False


def _batch_open(box_items: list) -> str | None:
    return next((it.get("id") for it in box_items if isinstance(it, dict) and it.get("from") == SENDER), None)


def _list_repo(repo: str) -> tuple[list[dict], str]:
    """Every open PR of one repo with its default branch, one page at a time."""
    owner, name = _split_repo(repo)
    nodes: list[dict] = []
    default_branch = ""
    cursor = None
    has_next = True
    while has_next:
        args = ["api", "graphql", "-f", f"query={LIST_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"]
        if cursor:
            args.extend(["-f", f"cursor={cursor}"])
        try:
            res = sources.gh_json(*args)
        except Exception as e:
            raise FactoryError(f"gh failure reading {repo}: {e}") from e
        if not isinstance(res, dict) or not isinstance(res.get("data"), dict):
            errors = res.get("errors") if isinstance(res, dict) else None
            raise FactoryError(f"gh failure reading {repo}: {errors or 'invalid response'}")
        repo_data = res["data"].get("repository")
        if not repo_data or "pullRequests" not in repo_data:
            raise FactoryError(f"gh failure reading {repo}: repository not found or inaccessible")
        default_branch = (repo_data.get("defaultBranchRef") or {}).get("name") or default_branch
        pr_data = repo_data["pullRequests"]
        nodes.extend(pr_data.get("nodes") or [])
        page_info = pr_data.get("pageInfo") or {}
        has_next = page_info.get("hasNextPage", False)
        cursor = page_info.get("endCursor")
    return nodes, default_branch


def _fetch_pr(repo: str, number: int) -> tuple[dict, str]:
    """One PR and the repo's default branch, for the apply-time re-check."""
    owner, name = _split_repo(repo)
    try:
        res = sources.gh_json(
            "api", "graphql", "-f", f"query={CHECK_QUERY}",
            "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}",
        )
    except Exception as e:
        raise FactoryError(f"gh failure reading {repo}#{number}: {e}") from e
    if not isinstance(res, dict) or not isinstance(res.get("data"), dict):
        errors = res.get("errors") if isinstance(res, dict) else None
        raise FactoryError(f"gh failure reading {repo}#{number}: {errors or 'invalid response'}")
    repo_data = res["data"].get("repository")
    pr = repo_data.get("pullRequest") if isinstance(repo_data, dict) else None
    if not pr:
        raise FactoryError(f"PR {repo}#{number} not found")
    default_branch = (repo_data.get("defaultBranchRef") or {}).get("name") or ""
    return pr, default_branch


def _parse_skips(note: str) -> tuple[bool, list[tuple[str | None, int]]]:
    """The note of an `a` answer, parsed strictly: (understood, skip clauses).

    Understood is a note that is empty or holds nothing but skip clauses —
    `skip #N`, `skip owner/repo#N`, `skip PR #N`, a `:` after `skip` — joined
    by `,`, `;`, `and`, whitespace or newlines. Anything else ("only #3",
    "don't merge #4", "no", "Skip all") means the owner said something the
    batch did not understand, and nothing merges."""
    text = (note or "").strip()
    if not text:
        return True, []
    m = _SKIP_WORD_RE.match(text)
    if not m:
        return False, []
    skips: list[tuple[str | None, int]] = []
    pos = m.end()
    while True:
        m = _REF_RE.match(text, pos)
        if not m:
            return False, []
        skips.append((m.group(1), int(m.group(2))))
        pos = m.end()
        if pos >= len(text):
            return True, skips
        m = _BETWEEN_RE.match(text, pos)
        if not m:
            return False, []
        pos = m.end()
        if pos >= len(text):
            return False, []  # the note ends on a separator, not a clause
        m = _SKIP_WORD_RE.match(text, pos)
        if m:
            pos = m.end()


def _post_update(project: str, text: str, health: str) -> None:
    """One project update line, written the way `factory update` writes it."""
    p = store.find_project(project)
    with store.lock():
        store.append_line(f"updates/{p['id']}.jsonl",
                          {"at": store.now_iso(), "agent": SENDER, "health": health, "text": text})


def _at_risk(results: list[dict]) -> bool:
    """True when a PR came back not-merged for a reason other than a skip."""
    return any((r.get("result") or "").startswith("not merged:") for r in results)


def ask(dry: bool = False) -> tuple[dict, str]:
    """List the review-clean PRs and file one batch item (nothing while one is open)."""
    data = release.release()
    project = config.get("merges.project", DEFAULT_PROJECT)
    p = store.find_project(project)
    if hidden := store.why_hidden(p):
        raise FactoryError(f"project {project!r} is not on the page yet ({hidden}): "
                           "the owner would never see the batch")
    rows = _scope(data)
    box = store.inbox()
    open_id = _batch_open(box["items"])
    if open_id:
        return {"filed": None, "reason": "a merge batch item is already open", "item": open_id, "prs": []}, \
            f"ok: batch {open_id} is still open, nothing filed"

    # a stored batch whose item was resolved without results is dead weight: drop it
    open_ids = {it.get("id") for it in box["items"]}
    batches = store.read(MERGES_REL, {})
    stale = [k for k, b in batches.items()
             if k not in open_ids and isinstance(b, dict) and not b.get("results")]
    if stale and not dry:
        with store.lock():
            cur = store.read(MERGES_REL, {})
            for k in stale:
                cur.pop(k, None)
            store.write(MERGES_REL, cur)

    actions = data.get("queue_actions", {})
    clean: list[dict] = []
    errors: list[str] = []
    for row in rows:
        if row["product"] and paused_or_held(data, row["product"]):
            continue  # a paused or held product: none of its PRs is listed
        try:
            nodes, default_branch = _list_repo(row["repo"])
        except FactoryError as e:
            errors.append(str(e))
            continue
        base = default_branch if row["base"] is None else row["base"]
        if not base:
            errors.append(f"could not read the default branch of {row['repo']}")
            continue
        for node in nodes:
            pr = _parse_pr(node)
            ok, _why = _check(pr, _held(actions, row["repo"], pr["number"]), base, row["repo"])
            if not ok:
                continue
            if _own_merge_ask(box["items"], row["repo"], pr["number"]):
                continue
            clean.append({"repo": row["repo"], "number": pr["number"], "head": pr["head"], "title": pr["title"]})

    lines = [
        f"[{pr['repo']}#{pr['number']}](https://github.com/{pr['repo']}/pull/{pr['number']}) "
        f"{store.strip_links(pr['title'])[:70]} (head {pr['head'][:7]})"
        for pr in clean
    ]
    out_text = ["ok: " + (f"{len(clean)} review-clean PR(s)" if clean else "no review-clean PRs, nothing filed")]
    out_text.extend(f"error: {e}" for e in errors)
    if not clean:
        return {"filed": None, "prs": [], "errors": errors}, "\n".join(out_text)
    if dry:
        return {"filed": None, "dry_run": True, "prs": clean, "context": lines}, \
            "dry run: would file one item for " + "\n".join(lines)

    item = store.add_ask_item(
        project, "action", f"Merge {len(clean)} review-clean PRs", "Merge batch", "\n".join(lines),
        [["a", "Merge all listed (write 'skip #N' in the note to leave one out)"], ["b", "Not today"]],
        "a", "one answer merges every review-clean PR; the note can skip any", SENDER, None,
    )
    with store.lock():
        cur = store.read(MERGES_REL, {})
        cur[item["id"]] = {"at": store.now_iso(), "prs": clean}
        store.write(MERGES_REL, cur)
    out_text[0] = f"ok: filed {item['id']} for {len(clean)} PR(s)"
    return {"filed": item["id"], "prs": clean, "errors": errors}, "\n".join(out_text)


def _apply_one(data: dict, repo: str, number: int, head: str, skips: list, dry: bool) -> str:
    if any(n == number and (r is None or (r or "").lower() == repo.lower()) for r, n in skips):
        return "skipped by owner"
    prod_name, prod = _product_for(data, repo)
    if prod_name is not None:
        if prod.get("mode", "shadow") == "live" and prod.get("flow") != "factory":
            return "not merged: the develop queue merges this product now"
        why = paused_or_held(data, prod_name)
        if why:
            return f"not merged: {why}"
    try:
        node, default_branch = _fetch_pr(repo, number)
    except FactoryError as e:
        return f"not merged: {e}"
    base = _batch_base(prod) if prod_name is not None else default_branch
    if prod_name is None and not base:
        return f"not merged: default branch of {repo} unknown"
    pr = _parse_pr(node)
    if pr["head"] != head:
        return "not merged: head moved since the batch was filed"
    ok, why = _check(pr, _held(data.get("queue_actions", {}), repo, number), base, repo)
    if not ok:
        return f"not merged: {why}"
    if dry:
        return "would merge"
    try:
        sources.run("gh", "pr", "merge", str(number), "--repo", repo, "--merge", "--match-head-commit", head)
    except Exception as e:
        return f"not merged: {e}"
    return "merged"


def apply(dry: bool = False) -> tuple[dict, str]:
    """Apply every answered batch: merge, skip or record the reason, then resolve.
    Two runs never overlap: the second would merge the same answered batch twice."""
    if dry:
        return _apply(dry)
    with store.lock(".merges-apply.lock", wait=False) as got:
        if not got:
            return {"applied": [], "dry_run": dry}, "another merges apply is in progress: this one does nothing"
        return _apply(dry)


def _apply(dry: bool) -> tuple[dict, str]:
    batches = store.read(MERGES_REL, {})
    answers = store.read("answers.json", {})
    box = store.inbox()
    open_items = {it.get("id"): it for it in box["items"] if isinstance(it, dict)}
    done: list[dict] = []
    lines: list[str] = []
    stored: list[tuple[str, dict | None]] = []  # (item id, batch to store) or (item id, None) to drop
    for item_id, batch in batches.items():
        if not isinstance(batch, dict):
            continue
        ans = answers.get(item_id)
        if not isinstance(ans, dict) or item_id not in open_items:
            continue
        choice, note = ans.get("choice"), ans.get("note") or ""
        prs = batch.get("prs") or []

        if choice == "b":
            done.append({"item": item_id, "choice": "b"})
            lines.append(f"{item_id}: not today, batch dropped")
            if not dry:
                store.resolve_item(item_id)
                stored.append((item_id, None))
            continue
        if choice != "a":
            lines.append(f"{item_id}: ignored answer {choice!r}")
            continue

        understood, skips = _parse_skips(note)
        listed = [(pr.get("repo") or "", pr.get("number")) for pr in prs]
        unknown = [f"#{n}" for r, n in skips
                   if not any(n == ln and (r is None or r.lower() == lr.lower()) for lr, ln in listed)]
        if understood and unknown:  # a typo ("skip #21" for #12) must not merge the PR the owner meant to keep
            understood, note = False, f"{note} (not in this batch: {', '.join(unknown)})"
        data = release.release()
        results = []
        if not understood:
            why = f"note not understood: {note}"
            for pr in prs:
                results.append({"repo": pr.get("repo"), "number": pr.get("number"),
                                "result": f"not merged: {why}"})
                lines.append(f"{pr.get('repo')}#{pr.get('number')}: not merged: {why}")
        else:
            for pr in prs:
                repo, number = pr.get("repo"), pr.get("number")
                result = _apply_one(data, repo, number, pr.get("head") or "", skips, dry)
                results.append({"repo": repo, "number": number, "result": result})
                lines.append(f"{repo}#{number}: {result}")
        done.append({"item": item_id, "choice": "a", "results": results})
        lines.append(f"{item_id}: applied")
        if not dry:
            store.resolve_item(item_id)
            stored.append((item_id, {**batch, "answer": "a", "results": results, "appliedAt": store.now_iso()}))

    if stored and not dry:
        with store.lock():
            cur = store.read(MERGES_REL, {})
            for item_id, payload in stored:
                if payload is None:
                    cur.pop(item_id, None)
                else:
                    cur[item_id] = payload
            store.write(MERGES_REL, cur)
        for item_id, payload in stored:
            if payload is None:
                continue
            text = "Merge batch " + item_id + ": " + \
                "; ".join(f"{r['repo']}#{r['number']} {r['result']}" for r in payload["results"])
            health = "atRisk" if _at_risk(payload["results"]) else "onTrack"
            try:
                _post_update(open_items[item_id].get("project") or config.get("merges.project", DEFAULT_PROJECT),
                             text, health)
            except Exception as e:
                print(f"factory: merges: could not post the batch update: {e}", file=sys.stderr)
    return {"applied": done, "dry_run": dry}, "\n".join(lines) or "ok: no answered batches"
