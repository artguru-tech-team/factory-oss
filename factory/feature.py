"""Features: walk one idea to a released feature through 7 gated stages."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import re
import subprocess
import sys

from . import budget, cases, config, levels, protogate, questions, review, review_trust, runner, sources, store, uploads
from .store import FactoryError

STAGES = ["idea", "proto", "validated", "built", "reviewed", "pr", "released"]
CURS = ("run", "wait", "fail", "done")
FEATURES_DIR = "features"
SEQ_REL = "features/seq.json"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
FID_RE = re.compile(r"^f[0-9]+$")
GH_TIMEOUT = 60
MAX_ERRORS = 3  # errors in a row before a feature fails: one gh timeout or 5xx only retries next run
MAX_CONFLICT_FIXES = 5  # merge conflicts sent back to the reviewer before a feature fails

PROTO_BRIEF = (
    protogate.PROTO_INSTRUCTIONS + "\n"
    "Work in a clone of https://github.com/{repo} at {work_repo} (clone it there if missing).\n\n"
    "Feature {id} (project: {project}, product: {product}):\n"
    "{idea}{answers}{material}\n\n"
    "Register it with:\n"
    'factory proto add --product {product} --project {project} --feature "{id} {idea_short}" '
    '--file <path> --evidence <evidence.json> --cases <cases.json> --look-at "<what to check>"\n'
    "Then stop: the design review starts by itself."
)

BUILD_BRIEF = (
    "Follow the factory-builder agent and the factory-policies skill.\n"
    "Work in a clone of https://github.com/{repo} at {work_repo} (clone it there if missing).\n\n"
    "Feature {id} (project: {project}, product: {product}):\n"
    "{idea}{answers}{material}\n\n"
    "Implement what the validated prototype {proto_id} shows (read `factory proto show {proto_id}` "
    "and its decisions), on branch factory/feat/{id} from the repo's default branch, with tests.\n"
    "Run `factory proto cases show {proto_id}`: write one test per non-manual case (`factory proto cases test {proto_id} <case> <ref>`), "
    "never change a case (flag bad wording with `factory proto cases wrong {proto_id} <case> ... --thread <your thread>`, "
    "then `factory proto cases settle {proto_id} <case>` once the owner has answered), "
    "and after opening the PR link it with `factory proto cases link {proto_id} {repo}#<pr>` (add `--cases <ids>` when the feature is split across PRs).\n"
    "Push the branch and open a PR to the repo's default branch with `gh pr create -R {repo}`; never merge."
)

REVIEW_BRIEF = (
    "Follow the factory-reviewer agent and the factory-policies skill.\n"
    "Work in a clone of https://github.com/{repo} at {work_repo} (clone it there if missing).\n\n"
    "Feature {id} (project: {project}, product: {product}): PR #{pr} on {repo}.\n"
    "Check acceptance cases with `factory proto cases show {proto_id}` (and ensure PR #{pr} is linked via "
    "`factory proto cases link {proto_id} {repo}#{pr}`): verify one test per non-manual case, never change a case, "
    "and in the `spec` review JSON include every case id in `cases` (never `clean` with a failed case, an untested "
    "non-manual case, or an open `wrong`); when the PR is linked to a subset (`link <pr>: c1, c2`), judge only those "
    "cases and mark the others `not-tested`, never `failed`.\n"
    "Run the review loop from the factory-policies skill on PR #{pr} of {repo}; "
    "when a round is clean, post the `factory/review=success` status on the exact head SHA; never merge.\n"
    "First check `gh pr view {pr} -R {repo} --json mergeable`: if it is CONFLICTING, merge the default branch "
    "into factory/feat/{id} (`git fetch origin && git merge origin/<default branch>`), resolve every conflict "
    "keeping the intent of both sides (both entries in logs such as DECISIONS.md, both imports, relations and "
    "styles), run the tests, push, and review the new head.{builder_note}"
)


def _idea_short(idea):
    cleaned = re.sub(r'["$`\\]', "", idea or "")
    return " ".join(cleaned.split())[:60].strip()


def expected_proto_id(rec):
    """The id the prototyper of rec is asked to register (PROTO_BRIEF: product, feature id, short idea)."""
    return store.slug(f"{rec['product']} {rec['id']} {_idea_short(rec['idea'])}")


def stage_name(at):
    if isinstance(at, int) and 0 <= at < len(STAGES):
        return STAGES[at]
    return "released"


def _parse_iso(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _elapsed_hours(since_iso, now_dt):
    if not since_iso:
        return 0.0
    try:
        dt = _parse_iso(since_iso)
    except ValueError:
        return 0.0
    return round(max(0.0, (now_dt - dt).total_seconds() / 3600.0), 4)


def _feature_rel(fid):
    if not isinstance(fid, str) or not FID_RE.match(fid):
        raise FactoryError(f"bad feature id {fid!r}: expected f<n>")
    return f"{FEATURES_DIR}/{fid}.json"


def _read_feature(fid):
    rec = store.read(_feature_rel(fid), None)
    if not isinstance(rec, dict):
        raise FactoryError(f"no feature {fid!r}")
    return rec


def _list_features(project=None):
    root = store.path(FEATURES_DIR)
    if not os.path.isdir(root):
        return []
    ids = sorted(
        (n[:-5] for n in os.listdir(root) if n.endswith(".json") and FID_RE.match(n[:-5])),
        key=lambda fid: int(fid[1:]),
    )
    out = []
    for fid in ids:
        rel = _feature_rel(fid)
        try:
            rec = store.read(rel, None)
        except (FactoryError, OSError, UnicodeDecodeError) as e:
            sys.stderr.write(f"warning: skipping unreadable feature {store.path(rel)}: {e}\n")
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("id"), str):
            sys.stderr.write(f"warning: skipping invalid feature {store.path(rel)}\n")
            continue
        if project is None or rec.get("project") == project:
            out.append(rec)
    return out


def owner_of(pid, failed=False, recs=None):
    """The unfinished feature prototype pid belongs to, or None: its proto_id, or at stage 1 the id its prototyper is
    asked to register. A failed feature owns nothing: failed=True looks among those instead. Skips a malformed record."""
    for rec in _list_features() if recs is None else recs:
        try:
            at = rec.get("at") or 0
            if at < 7 and rec.get("cur") != "done" and (rec.get("cur") == "fail") == failed and (
                    rec.get("proto_id") == pid or (at == 1 and expected_proto_id(rec) == pid)):
                return rec
        except (KeyError, TypeError):
            continue
    return None


def _next_id(seq_rel=SEQ_REL, prefix="f"):
    with store.lock():
        seq_data = store.read(seq_rel, {"seq": 0})
        if not isinstance(seq_data, dict) or type(seq_data.get("seq", 0)) is not int:
            raise FactoryError(f"{store.path(seq_rel)} is invalid")
        n = seq_data.get("seq", 0) + 1
        store.write(seq_rel, {"seq": n})
    return f"{prefix}{n}"


def _write_feature(rec, rel_fn=_feature_rel):
    rel = rel_fn(rec["id"])
    with store.lock():
        store.write(rel, rec)


def _update_feature(fid, mutator):
    rel = _feature_rel(fid)
    with store.lock():
        rec = store.read(rel, None)
        if not isinstance(rec, dict):
            raise FactoryError(f"no feature {fid!r}")
        mutator(rec)
        store.write(rel, rec)
        return rec


@contextmanager
def _feature_lock(fid, rel_fn=_feature_rel):
    """Non-blocking per-record lock (<dir>/<id>.lock next to the record), separate from store.lock() and never
    taken inside it. rel_fn maps an id to its record path and validates it."""
    rel = rel_fn(fid)
    store.mkdir(os.path.dirname(store.path(rel)))
    with open(store.path(rel[:-len(".json")] + ".lock"), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _work_repo(fid):
    return os.path.join(store.path("work", fid), "repo")


def _check_budget(product, now=None, allow_over=False):
    """Enforce per-product and per-account 100% monthly budgets on automated feature transitions.
    Returns cap_message when blocked, or a warning string when allow_over=True (also logged to stderr)."""
    warns = []
    if product:
        try:
            st = budget.check_product(product, now=now)
            warns.extend(st.get("warnings") or [])
            if st.get("over"):
                msg = budget.cap_message(product)
                if not allow_over:
                    for w in warns:
                        sys.stderr.write(f"warning: {w}\n")
                    return msg
                warns.insert(0, f"{msg} (allowed for owner; at {round(st['pct'])}% of {budget.fmt_usd(st['monthlyUsd'])} USD)")
        except Exception as e:
            warns.append(f"budget check failed ({product}): {e or type(e).__name__}")
    try:
        if budget.configured_account_budgets():
            acct_st = budget.check_accounts(now=now)
            for w in acct_st.get("warnings") or []:
                if w not in warns:
                    warns.append(w)
            if acct_st.get("allOver"):
                msg = budget.accounts_cap_message()
                if not allow_over:
                    for w in warns:
                        sys.stderr.write(f"warning: {w}\n")
                    return msg
                warns.append(f"{msg} (allowed for owner)")
    except Exception as e:
        warns.append(f"account budget check failed: {e or type(e).__name__}")
    if not warns:
        return None
    warn = "; ".join(warns)
    sys.stderr.write(f"warning: {warn}\n")
    return warn if allow_over else None


def _launch(brief, title, fid):
    """Create <factory home>/work/<id> and launch via runner.get() outside store.lock()."""
    work_dir = store.path("work", fid)
    store.mkdir(work_dir)
    return runner.launch_with_cwd(brief, title, work_dir)


def _gh(*args):
    """Run gh via subprocess with timeout, raising FactoryError on failure."""
    env = sources.gh_env()  # the machine's GitHub login is not an added instance's: its own token, or refused
    cmd = ["gh", *args]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=GH_TIMEOUT, env=env)
        return res.stdout
    except FileNotFoundError:
        raise FactoryError("gh is not installed")
    except subprocess.CalledProcessError as e:
        lines = (e.stderr or e.stdout or "").strip().splitlines()
        msg = lines[-1] if lines else f"exit {e.returncode}"
        raise FactoryError(f"gh {' '.join(args[:2])} failed: {msg}")
    except subprocess.TimeoutExpired:
        raise FactoryError(f"gh {' '.join(args[:2])} timed out")


def _gh_json(*args):
    out = _gh(*args)
    try:
        return json.loads(out)
    except ValueError as e:
        raise FactoryError(f"gh {' '.join(args[:2])} returned invalid JSON: {e}")


def _head_sha(repo, pr_num):
    """Return PR headRefOid on repo, or None when missing."""
    pr_info = _gh_json("pr", "view", str(pr_num), "-R", repo, "--json", "headRefOid")
    return (pr_info.get("headRefOid") or None) if isinstance(pr_info, dict) else None


def _parse_logins(raw):
    """Logins from a config value (list, JSON list string, or comma-separated string)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = raw.split(",")
        if isinstance(raw, str):
            raw = raw.split(",")
    if not isinstance(raw, list):
        return set()
    return {x.strip() for x in raw if isinstance(x, str) and x.strip()}


def _trusted_reviewers():
    """Trusted GitHub logins: config review.trusted if set, else the gh user. A config naming no login
    trusts no one (nothing merges); an unreadable config or gh user raises, so advance counts it as an error."""
    raw = config.get("review.trusted")
    if raw is not None:
        return _parse_logins(raw)
    login = _gh("api", "user", "-q", ".login").strip()
    if not login:
        raise FactoryError("gh api user returned no login")
    return {login}


def _review_clean(repo, sha, pr_num=None, base=None):
    """Return True iff the newest factory/review commit status on sha is success from a trusted creator, and a PR
    linked to acceptance cases has a spec review of sha that judged them (no other lens checks the cases)."""
    if pr_num is not None and cases.spec_review_missing(repo, pr_num, sha):
        return False
    statuses = _gh_json("api", f"repos/{repo}/commits/{sha}/statuses")
    if not isinstance(statuses, list):
        return False
    matching = [s for s in statuses if isinstance(s, dict) and s.get("context") == "factory/review"]
    if not matching:
        return False
    newest = max(matching, key=lambda s: s.get("updated_at") or s.get("created_at") or "")
    if (newest.get("state") or "").lower() != "success":
        return False
    if base and review_trust.base_mismatch_reason(newest.get("description"), base):
        return False
    creator = newest.get("creator")
    login = creator.get("login") if isinstance(creator, dict) else None
    if not login:
        return False
    if config.review_creators(repo) is not None:
        return review_trust.ci_review_ok(
            repo, pr_num, sha, login, newest.get("target_url"), gh_json=_gh_json,
        )
    return login in _trusted_reviewers()


def _ask_dismissed(ask_id, answers=None):
    """True when ask_id is no longer in open inbox items and has no answer in answers.json."""
    if not ask_id:
        return False
    if answers is None:
        answers = store.read("answers.json", {})
    ans = answers.get(ask_id)
    if isinstance(ans, dict) and ans.get("choice"):
        return False
    items = store.inbox().get("items") or []
    return not any(isinstance(it, dict) and it.get("id") == ask_id for it in items)


def _existing_release_url(repo, tag):
    """Return existing GitHub release URL for tag on repo, or None if not found."""
    try:
        info = _gh_json("release", "view", tag, "-R", repo, "--json", "url")
    except FactoryError as e:
        low = str(e).lower()
        if "not found" in low or "404" in low:
            return None
        raise
    return info.get("url") if isinstance(info, dict) else None


def _resolve_if_open(ask_id):
    if not ask_id:
        return
    try:
        store.resolve_item(ask_id)
    except FactoryError as e:
        if "no open inbox item" not in str(e):
            raise


def _brief_vars(rec):
    about = questions.project_text(rec["project"])
    return {
        "id": rec["id"],
        "idea": rec["idea"],
        "idea_short": _idea_short(rec["idea"]),
        "answers": questions.agent_text(rec.get("answers")),
        "material": uploads.agent_text(rec.get("files")) + (f"\n\nAbout the whole project:{about}" if about else ""),
        "repo": rec["repo"],
        "project": rec["project"],
        "product": rec["product"],
        "proto_id": rec.get("proto_id") or "",
        "pr": rec.get("pr") or "",
        "work_repo": _work_repo(rec["id"]),
    }


def _proto_brief(rec, reason=None):
    text = PROTO_BRIEF.format(**_brief_vars(rec))
    if reason:
        text += f"\n\nPrevious prototype feedback (rev {rec.get('rev', 0)}): {reason}"
    return text


def _build_brief(rec):
    return BUILD_BRIEF.format(**_brief_vars(rec))


def _review_brief(rec, builder_note=""):
    plan_note = review.plan_summary_for_brief(f"{rec['repo']}#{rec['pr']}", gh_json=_gh_json)
    return REVIEW_BRIEF.format(**_brief_vars(rec), builder_note=f"{plan_note}{builder_note}")


def _file_validate_ask(rec):
    idea_short = _idea_short(rec["idea"])
    title = f'Validate the prototype of "{idea_short}"'
    context = (
        f"Prototype {rec['proto_id']} (rev {rec['rev']}) is waiting for review.\n"
        f"Decide on the dashboard, Pipeline > Flow, Prototype column (`factory serve`) or `factory proto`.\n"
        f"The factory reads the verdict from the prototype, not from this answer."
    )
    return store.add_ask_item(
        rec["project"], "action", title, "Validate prototype", context,
        [["a", "Validated in Prototypes"], ["b", "Sent back"]],
        "a", "Prototype ready for validation",
        sender="feature", thread=None,
    )


def _file_merge_ask(rec):
    idea_short = _idea_short(rec["idea"])
    title = f"Merge PR #{rec['pr']}: {idea_short}"
    context = (
        f"PR #{rec['pr']} on {rec['repo']} passed the review loop (factory/review=success).\n"
        f"Merge squashes and deletes the branch, then publishes GitHub Release feature-{rec['id']}."
    )
    return store.add_ask_item(
        rec["project"], "action", title, "Merge and release", context,
        [["merge", "Merge"], ["notnow", "Not now"]],
        "merge", "Review clean; ships feature release",
        sender="feature", thread=None,
    )


def _blocked(rec, who, now):
    """After the level gate: the monthly spend cap stops a PM step (the message), but an approved ask (who "owner")
    passes it with the warning on stderr."""
    msg = _check_budget(rec.get("product"), now=now, allow_over=who == "owner")
    return None if who == "owner" else msg


def _launching(rec, key, title, context, now_dt=None, by="pm"):
    """The send-agent gate around a pipeline step that starts or messages an agent. key names the step, so one
    approval never covers a later revision or head."""
    return levels.gate("send-agent", f"feature:{rec['id']}:{key}", product=rec.get("product"), project=rec.get("project"),
                       title=title, context=context, now=now_dt, by=by)


def create(idea, repo, project, now=None, by="pm", files=(), answers=()):
    """Create a feature record at stage 1 (proto) and launch the prototyper. Gated as send-agent unless by="owner"."""
    clean_idea = (idea or "").strip()
    if not clean_idea:
        raise FactoryError("idea is empty")
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise FactoryError(f"bad --repo {repo!r}: use owner/name")
    proj = store.find_project(project)
    if hidden := store.why_hidden(proj):
        raise FactoryError(f"project {project!r} is hidden ({hidden})")
    product = proj["product"]
    with levels.gate("send-agent", f"feature-create:{project}:{_idea_short(clean_idea)}", product=product, project=project,
                     title=f"Launch prototyper for {_idea_short(clean_idea)}", context=clean_idea, now=now, by=by):
        fid = _next_id()
        now_iso = store.iso(now) if now else store.now_iso()
        rec = {
            "id": fid,
            "idea": clean_idea,
            "repo": repo,
            "project": project,
            "product": product,
            "at": 1,
            "cur": "run",
            "run_id": None,
            "proto_id": None,
            "pr": None,
            "merged": False,
            "release": None,
            "ask_id": None,
            "rev": 0,
            "msg": None,
            "snooze_until": None,
            "born": now_iso,
            "since": now_iso,
            "history": [{"at": now_iso, "event": "created", "stage": "idea"}],
            "own": {},
            "took": {"idea": 0},
            "files": list(files),
            "answers": list(answers),
        }
        warn = _check_budget(product, now=now, allow_over=True)  # after the level gate
        run_id = _launch(_proto_brief(rec), f"feature {fid}: prototype", fid)
    rec["run_id"] = run_id
    rec["history"].append({"at": now_iso, "event": f"launched prototyper ({run_id})", "stage": "proto"})
    _write_feature(rec)
    uploads.attach(rec["files"], "feature", fid)
    return ({**rec, "warning": warn} if warn else rec), fid


def list_features(project=None):
    """List features, optionally filtered by project."""
    rows = _list_features(project=project)
    lines = [
        f"{r['id']}\t{stage_name(r.get('at'))}\t{r.get('cur', '?')}\t"
        f"{r.get('project', '')}\t{r.get('repo', '')}\t{_idea_short(r.get('idea', ''))}"
        for r in rows
    ]
    return rows, "\n".join(lines) or "no features"


def show(fid):
    """Show one feature record."""
    rec = _read_feature(fid)
    lines = [
        f"{rec['id']}\t{stage_name(rec.get('at'))} (at={rec.get('at')})\t{rec.get('cur')}",
        f"project: {rec.get('project')} ({rec.get('product')})  repo: {rec.get('repo')}",
        f"idea: {rec.get('idea')}",
        f"proto: {rec.get('proto_id') or '-'}  pr: {rec.get('pr') or '-'}  "
        f"merged: {bool(rec.get('merged'))}  release: {rec.get('release') or '-'}",
        f"ask: {rec.get('ask_id') or '-'}  rev: {rec.get('rev', 0)}  "
        f"run: {rec.get('run_id') or '-'}  snooze: {rec.get('snooze_until') or '-'}",
    ]
    if rec.get("msg"):
        lines.append(f"msg: {rec['msg']}")
    for h in rec.get("history") or []:
        lines.append(f"  {h.get('at', '')} [{h.get('stage', '')}] {h.get('event', '')}")
    return rec, "\n".join(lines)


def _advance_result(rec, action, detail):
    return {
        "id": rec["id"],
        "at": rec["at"],
        "stage": stage_name(rec["at"]),
        "cur": rec["cur"],
        "action": action,
        "detail": detail,
    }, f"{rec['id']}\t{detail}"


def _move(fid, now_dt, now_iso, event, stage, acct=None, accts=(), extra_events=(), **fields):
    """Field updates, optional took/own hours and history lines in one locked write."""
    def mutate(rec):
        items = list(accts) + ([acct] if acct else [])
        for item in items:
            if len(item) == 3:
                bucket, key, since_iso = item
            else:
                bucket, key = item
                since_iso = rec.get("since")
            d = rec.setdefault(bucket, {})
            d[key] = round(d.get(key, 0.0) + _elapsed_hours(since_iso, now_dt), 4)
        rec.update(fields)
        rec.pop("errors", None)  # a transition (or a fail) ends a run of errors
        if rec.get("cur") != "fail":
            rec.pop("fail_kind", None)
        if "rechecks" not in fields:
            rec.pop("rechecks", None)  # only back-to-back retries count
        h = rec.setdefault("history", [])
        h.append({"at": now_iso, "event": event, "stage": stage})
        h.extend({"at": now_iso, "event": ev, "stage": st} for ev, st in extra_events)
    return _update_feature(fid, mutate)


def _fail(fid, stage, msg, now_iso, **fields):
    """cur=fail. fail_kind "error": repeated errors (retry re-checks); "outcome": the stage's result is wrong (retry relaunches)."""
    fields.setdefault("fail_kind", "outcome")
    cur_rec = _read_feature(fid)
    if cur_rec.get("rechecks"):
        fields.setdefault("rechecks", cur_rec["rechecks"])  # a fail is not progress: the next retry relaunches
    if cur_rec.get("at") == 6:
        if cur_rec.get("ask_id"):
            _resolve_if_open(cur_rec["ask_id"])
            fields.setdefault("ask_id", None)
        fields.setdefault("snooze_until", None)
    rec = _move(fid, None, now_iso, msg, stage, cur="fail", msg=msg, **fields)
    return _advance_result(rec, "failed", msg)


def _ready_version(rec, proto):
    """The version of a stage 1 feature's prototype that stage 2 can read, or None: waiting for the owner, or decided
    before this run. A send-back the feature already acted on (sent_v) still waits for its next version."""
    v = max((proto or {}).get("versions") or [], key=lambda v: v.get("v", 0), default={})
    seen = rec.get("sent_v", None if rec.get("rev") else 0)  # None: sent back before sent_v was stored, no telling
    if v.get("status") in ("waiting", "validated") or (v.get("status") == "sent-back" and seen not in (None, v.get("v"))):
        return v
    return None


def _advance_proto(rec, now_dt, now_iso, by="pm"):
    fid = rec["id"]
    pid = expected_proto_id(rec)
    proto = store.find_proto(store.protos(), pid)
    if v := _ready_version(rec, proto):
        waiting = v["status"] == "waiting"
        ask_id = _file_validate_ask({**rec, "proto_id": pid})["id"] if waiting else None  # decided: nothing to ask
        said = f"ready; ask {ask_id} filed" if waiting else f"already {v['status']}"
        updated = _move(
            fid, now_dt, now_iso, f"prototype {pid} {said}", "validated",
            acct=("took", "proto"),
            at=2, cur="wait", proto_id=pid, ask_id=ask_id,
            msg=None, since=now_iso,
        )
        return _advance_result(updated, "advanced", f"proto {pid} " + (f"waiting; ask {ask_id}" if waiting else said))

    sub = protogate.active_submission(pid)
    if sub:
        if sub.get("state") == "changes" and not sub.get("thread") and not sub.get("author_notified"):
            run_id = rec.get("run_id")
            if run_id:
                r = runner.get()
                if r.status(run_id) != "running":
                    r.send(run_id, protogate.changes_message(sub), kind="release", label="Design review")
                    protogate.mark_author_notified(sub["check_id"])
        return _advance_result(rec, "none", f"prototype in design review (round {sub['round']})")

    st = runner.get().status(rec["run_id"])
    if st == "failed":
        return _fail(fid, "proto", "prototyper run failed", now_iso)
    if st == "done":
        why = (
            f"prototyper finished without a waiting version for {pid}"
            if proto else f"prototyper finished without creating proto {pid}"
        )
        return _fail(fid, "proto", why, now_iso)
    if st == "waiting" and _stopped(st):  # a headless run stopped to ask instead of registering a prototype
        return _fail(fid, "proto", "prototyper stopped with a question and no prototype", now_iso)
    return _advance_result(rec, "none", f"proto {st}")


def _advance_validated(rec, now_dt, now_iso, by="pm"):
    fid = rec["id"]
    proto = store.find_proto(store.protos(), rec.get("proto_id"))
    if not proto or not proto.get("versions"):
        raise FactoryError(f"prototype {rec.get('proto_id')!r} not found")
    latest = max(proto["versions"], key=lambda v: v.get("v", 0))
    status = latest.get("status")

    if status == "validated":
        with _launching(rec, f"build:v{latest.get('v')}", f"Launch builder for feature {fid}",
                        f"Prototype {rec.get('proto_id')} is validated; ready to build on {rec['repo']}.", now_dt, by) as who:
            if (blocked := _blocked(rec, who, now_dt)):
                return _advance_result(rec, "none", blocked)
            new_run_id = _launch(_build_brief(rec), f"feature {fid}: build", fid)
        _resolve_if_open(rec.get("ask_id"))
        updated = _move(
            fid, now_dt, now_iso,
            f"prototype validated; launched builder ({new_run_id})", "built",
            accts=(("took", "validated"), ("own", "validated")),
            at=3, cur="run", run_id=new_run_id, ask_id=None,
            msg=None, since=now_iso,
        )
        return _advance_result(updated, "advanced", f"validated; launched builder ({new_run_id})")

    if status == "sent-back":
        reason = latest.get("sent_back_reason") or latest.get("note") or "changes requested"
        shown = uploads.agent_text(latest.get("sent_back_files"))  # the paths go to the agent, not the history
        new_rev = (rec.get("rev") or 0) + 1
        with _launching(rec, f"proto-rev:{new_rev}", f"Relaunch prototyper for feature {fid}",
                        f"Prototype {rec.get('proto_id')} sent back (rev {new_rev}): {reason}", now_dt, by) as who:
            if (blocked := _blocked(rec, who, now_dt)):
                return _advance_result(rec, "none", blocked)
            r = runner.get()
            run_id = rec.get("run_id")
            st = r.status(run_id) if run_id else "running"
            if st != "running":
                msg = (
                    f"Prototype {rec['proto_id']} was sent back (rev {new_rev}): {reason}\n"
                    f"{protogate.PROTO_INSTRUCTIONS}\n"
                    f"Update the prototype, answer every feedback point in evidence.json, and register the new version with:\n"
                    f'factory proto add --product {rec["product"]} --project {rec["project"]} --feature "{fid} {_idea_short(rec["idea"])}" '
                    f'--file <path> --evidence <evidence.json> --cases <cases.json> --look-at "<what to check>"\n'
                    f"Then stop: the design review starts by itself.{shown}"
                )
                r.send(run_id, msg)
                new_run_id = run_id
            else:
                new_run_id = _launch(
                    _proto_brief({**rec, "rev": new_rev}, reason=reason + shown),
                    f"feature {fid}: prototype rev {new_rev}",
                    fid,
                )
        _resolve_if_open(rec.get("ask_id"))

        updated = _move(
            fid, now_dt, now_iso,
            f"sent back (rev {new_rev}): {reason}", "proto",
            accts=(("took", "validated"), ("own", "validated")),
            rev=new_rev, sent_v=latest.get("v"), at=1, cur="run", run_id=new_run_id, ask_id=None,
            msg=None, since=now_iso,
        )
        return _advance_result(updated, "sent-back", f"sent back (rev {new_rev})")

    ask_id = rec.get("ask_id")
    if _ask_dismissed(ask_id) or (not ask_id and status == "waiting"):  # no ask: it came here already decided
        ask_item = _file_validate_ask(rec)
        updated = _move(
            fid, now_dt, now_iso,
            (said := "ask dismissed; filed again" if ask_id else "new version waiting; ask filed"), "validated",
            ask_id=ask_item["id"],
        )
        return _advance_result(updated, "asked", f"{said} ({ask_item['id']})")

    return _advance_result(rec, "none", f"waiting on prototype validation ({status})")


def _open_feature_pr(rec, head=None):
    """The open PR on head (default factory/feat/<id>) from the repo owner's own branch, or None."""
    prs = _gh_json(
        "pr", "list", "-R", rec["repo"], "--head", head or f"factory/feat/{rec['id']}",
        "--state", "open", "--json", "number,headRefOid,headRepositoryOwner",
    )
    owner = rec["repo"].split("/", 1)[0].lower()
    prs = [
        p for p in (prs if isinstance(prs, list) else [])
        if isinstance(p, dict)
        and isinstance(p.get("headRepositoryOwner"), dict)
        and (p["headRepositoryOwner"].get("login") or "").lower() == owner
    ]
    return int(prs[0]["number"]) if prs else None


def _launch_review(rec, pr_num, now_dt, now_iso, event, builder_note="", who="pm", check_budget=True):
    if check_budget and (blocked := _blocked(rec, who, now_dt)):
        return _advance_result(rec, "none", blocked)
    new_run_id = _launch(_review_brief({**rec, "pr": pr_num}, builder_note), f"feature {rec['id']}: review", rec["id"])
    updated = _move(
        rec["id"], now_dt, now_iso, f"{event}; launched reviewer ({new_run_id})", "reviewed",
        acct=("took", "built") if now_dt else None,
        pr=pr_num, at=4, cur="run", run_id=new_run_id, msg=None, since=now_iso,
    )
    return _advance_result(updated, "advanced", f"PR #{pr_num} found; launched reviewer ({new_run_id})")


def _stopped(st):
    """A run that will not go on by itself: done or failed, or waiting on a backend nobody can answer."""
    return st in ("done", "failed") or (st == "waiting" and not getattr(runner.get(), "answerable", False))


def _advance_built(rec, now_dt, now_iso, by="pm"):
    fid = rec["id"]
    st = runner.get().status(rec["run_id"])
    if not _stopped(st):  # running, or waiting on an answer in T3
        return _advance_result(rec, "none", f"builder {st}")
    # the outcome decides, not the run's exit: a run that stopped or failed after opening its PR still built it
    pr_num = _open_feature_pr(rec)
    if not pr_num:
        return _fail(fid, "built", f"builder {st} with no open PR on factory/feat/{fid}", now_iso)
    event, note = f"PR #{pr_num} opened", ""
    if st != "done":
        event = f"PR #{pr_num} open, builder run {st}"
        note = (f"\nThe builder run ended {st} after opening the PR: check the PR implements all of prototype "
                f"{rec.get('proto_id') or ''} (`factory proto show`) before calling it clean.")
    with _launching(rec, f"review:{pr_num}", f"Launch reviewer for feature {fid} PR #{pr_num}",
                    f"PR #{pr_num} on {rec['repo']} is open and ready for review.", now_dt, by) as who:
        return _launch_review(rec, pr_num, now_dt, now_iso, event, note, who)


def _advance_reviewed(rec, now_dt, now_iso, by="pm"):
    fid = rec["id"]
    st = runner.get().status(rec["run_id"])
    if st == "failed":
        return _fail(fid, "reviewed", "reviewer run failed", now_iso)
    if st not in ("done", "waiting"):
        return _advance_result(rec, "none", f"reviewer {st}")

    pr_num = rec.get("pr")
    sha = _head_sha(rec["repo"], pr_num)
    if not sha:
        raise FactoryError(f"PR #{pr_num} on {rec['repo']} has no headRefOid")

    if _review_clean(rec["repo"], sha, pr_num=pr_num):
        ask_item = _file_merge_ask(rec)
        updated = _move(
            fid, now_dt, now_iso,
            f"PR #{pr_num} review clean (factory/review=success)", "pr",
            accts=(("took", "reviewed", rec.get("since")), ("took", "pr", now_iso)),
            extra_events=((f"waiting to merge PR #{pr_num}; ask {ask_item['id']} filed", "released"),),
            at=6, cur="wait", ask_id=ask_item["id"], review_sha=sha,
            msg=None, since=now_iso,
        )
        return _advance_result(updated, "advanced", f"PR #{pr_num} review clean; merge ask {ask_item['id']}")

    if st == "done":
        return _fail(fid, "reviewed", f"reviewer finished without factory/review=success on PR #{pr_num}", now_iso)
    if not _stopped(st):  # waiting on an answer in T3: it goes on once answered
        return _advance_result(rec, "none", "reviewer waiting")
    # a headless run stopped to ask instead of posting a clean status
    return _fail(fid, "reviewed", f"reviewer stopped with a question and no review status on PR #{pr_num}", now_iso)


def _publish_release(rec, ask_id, ans, now_dt, now_iso):
    fid = rec["id"]
    pr_num = rec.get("pr")
    repo = rec["repo"]
    merged_info = _gh_json("pr", "view", str(pr_num), "-R", repo, "--json", "mergeCommit,title,body")
    mc = (merged_info or {}).get("mergeCommit") if isinstance(merged_info, dict) else None
    merge_sha = mc.get("oid") if isinstance(mc, dict) else mc
    if not merge_sha:
        raise FactoryError(f"PR #{pr_num} on {repo} has no mergeCommit SHA")
    pr_title = (merged_info.get("title") or "") if isinstance(merged_info, dict) else ""
    pr_body = (merged_info.get("body") or "") if isinstance(merged_info, dict) else ""
    notes = f"{pr_title}\n\n{pr_body}" if pr_body else pr_title
    idea_short = _idea_short(rec["idea"])
    tag = f"feature-{fid}"
    release_url = _existing_release_url(repo, tag)
    if not release_url:
        rel_out = _gh(
            "release", "create", tag, "-R", repo,
            "--target", merge_sha, "--title", idea_short, "--notes", notes,
        )
        release_url = next((ln.strip() for ln in reversed(rel_out.splitlines()) if ln.strip()), "")
    _resolve_if_open(ask_id)
    ans_at = ans.get("at") if isinstance(ans, dict) else None
    updated = _move(
        fid, now_dt, now_iso,
        f"merged PR #{pr_num}; published release {release_url or tag}", "released",
        accts=(("own", "released", rec.get("since")), ("took", "released", ans_at or rec.get("since"))),
        merged=True, release=release_url, ask_id=None, at=7, cur="done",
        snooze_until=None, msg=None, since=now_iso,
    )
    return _advance_result(updated, "released", f"merged PR #{pr_num}; release {release_url}")


def _advance_released(rec, now_dt, now_iso, by="pm"):
    fid = rec["id"]
    ask_id = rec.get("ask_id")
    if rec.get("merged"):
        answers = store.read("answers.json", {})
        ans = answers.get(ask_id) if ask_id else None
        return _publish_release(rec, ask_id, ans, now_dt, now_iso)

    answers = store.read("answers.json", {})
    ans = answers.get(ask_id) if ask_id else None
    choice = ans.get("choice") if isinstance(ans, dict) else None

    snooze_until = rec.get("snooze_until")
    if snooze_until:
        try:
            snooze_dt = _parse_iso(snooze_until)
        except ValueError:
            snooze_dt = now_dt
        if snooze_dt > now_dt:
            if choice != "merge":
                return _advance_result(rec, "none", f"snoozed until {snooze_until}")
            rec = _update_feature(fid, lambda cur_rec: cur_rec.__setitem__("snooze_until", None))
        elif not ask_id or choice == "notnow":
            _resolve_if_open(ask_id)
            ask_item = _file_merge_ask(rec)
            updated = _move(
                fid, now_dt, now_iso,
                "snooze ended; merge ask filed again", "released",
                snooze_until=None, ask_id=ask_item["id"],
            )
            return _advance_result(updated, "unsnoozed", f"snooze ended; merge ask {ask_item['id']}")
        else:
            rec = _update_feature(fid, lambda cur_rec: cur_rec.__setitem__("snooze_until", None))

    if not ask_id:
        ask_item = _file_merge_ask(rec)
        updated = _update_feature(fid, lambda cur_rec: cur_rec.__setitem__("ask_id", ask_item["id"]))
        return _advance_result(updated, "asked", f"filed merge ask {ask_item['id']}")

    if not isinstance(ans, dict) or not choice:
        if _ask_dismissed(ask_id, answers):
            ask_item = _file_merge_ask(rec)
            updated = _move(
                fid, now_dt, now_iso,
                "ask dismissed; filed again", "released",
                ask_id=ask_item["id"],
            )
            return _advance_result(updated, "asked", f"ask dismissed; filed again ({ask_item['id']})")
        return _advance_result(rec, "none", f"waiting on merge ask {ask_id}")

    if choice == "notnow":
        until = store.iso(now_dt + timedelta(hours=24))
        updated = _move(
            fid, now_dt, now_iso,
            f"merge snoozed 24h until {until}", "released",
            snooze_until=until,
        )
        return _advance_result(updated, "snoozed", f"snoozed until {until}")

    if choice == "merge":
        pr_num = rec.get("pr")
        repo = rec["repo"]
        pr_info = _gh_json(
            "pr", "view", str(pr_num), "-R", repo, "--json",
            "state,isDraft,headRefOid,baseRefName,headRepositoryOwner,statusCheckRollup,mergeCommit,mergeable",
        )
        if not isinstance(pr_info, dict):
            raise FactoryError(f"PR #{pr_num} on {repo} returned invalid JSON")

        state = pr_info.get("state")
        if state == "MERGED":
            _update_feature(fid, lambda cur_rec: cur_rec.__setitem__("merged", True))
            return _publish_release(rec, ask_id, ans, now_dt, now_iso)

        def fail_merge(msg):
            _resolve_if_open(ask_id)
            return _fail(fid, "released", msg, now_iso, ask_id=None)

        if state != "OPEN":
            return fail_merge(f"PR #{pr_num} state is {state or 'unknown'}, not OPEN")

        head_sha = pr_info.get("headRefOid") or None
        if not head_sha:
            raise FactoryError(f"PR #{pr_num} on {repo} has no headRefOid")

        review_sha = rec.get("review_sha")
        if head_sha != review_sha:
            with _launching(rec, f"re-review:{head_sha}", f"Launch re-reviewer for feature {fid} PR #{pr_num}",
                            f"PR #{pr_num} head moved since last review.", now_dt, by) as who:
                if (blocked := _blocked(rec, who, now_dt)):
                    return _advance_result(rec, "none", blocked)
                new_run_id = _launch(_review_brief(rec), f"feature {fid}: review", fid)
            _resolve_if_open(ask_id)
            updated = _move(
                fid, now_dt, now_iso,
                "head moved since review", "reviewed",
                at=4, cur="run", run_id=new_run_id, ask_id=None, review_sha=None,
                msg=None, since=now_iso,
            )
            return _advance_result(updated, "re-review", "head moved since review")

        if pr_info.get("isDraft"):
            return fail_merge(f"PR #{pr_num} is a draft")

        repo_owner = repo.split("/", 1)[0]
        head_owner = (
            (pr_info.get("headRepositoryOwner") or {}).get("login")
            if isinstance(pr_info.get("headRepositoryOwner"), dict) else None
        )
        if not head_owner or head_owner.lower() != repo_owner.lower():
            return fail_merge(f"PR #{pr_num} headRepositoryOwner {head_owner!r} is not {repo_owner!r}")

        repo_info = _gh_json("repo", "view", repo, "--json", "defaultBranchRef")
        default_branch = (
            (repo_info.get("defaultBranchRef") or {}).get("name")
            if isinstance(repo_info, dict) else None
        )
        base_ref = pr_info.get("baseRefName")
        if not default_branch or base_ref != default_branch:
            return fail_merge(f"PR #{pr_num} base {base_ref!r} is not default branch {default_branch!r}")

        if not _review_clean(repo, review_sha, pr_num=pr_num, base=base_ref):
            return fail_merge(f"PR #{pr_num} head missing trusted factory/review=success status")

        checks = [c for c in (pr_info.get("statusCheckRollup") or []) if isinstance(c, dict)]
        ci = sources.ci_of(checks)
        if ci == "fail":
            bad = [
                c.get("name") or c.get("context") or "check" for c in checks
                if (c.get("conclusion") or c.get("state") or "") in sources.BAD
            ]
            return fail_merge(f"PR #{pr_num} CI failed: {', '.join(bad) or 'check failed'}")
        if ci == "run":
            pending_ev = f"PR #{pr_num} CI pending"
            if not (rec.get("history") and rec["history"][-1].get("event") == pending_ev):
                _update_feature(
                    fid,
                    lambda cur_rec: cur_rec.setdefault("history", []).append(
                        {"at": now_iso, "event": pending_ev, "stage": "released"}
                    ),
                )
            return _advance_result(rec, "none", pending_ev)

        mergeable = pr_info.get("mergeable")
        if mergeable == "UNKNOWN":  # GitHub is still computing it: look again next run
            return _advance_result(rec, "none", f"PR #{pr_num} mergeability pending")
        if mergeable == "CONFLICTING":  # the base moved under the PR: the reviewer merges it in, resolves, re-reviews
            fixes = (rec.get("conflict_fixes") or 0) + 1
            if fixes > MAX_CONFLICT_FIXES:
                return fail_merge(f"PR #{pr_num} has merge conflicts ({MAX_CONFLICT_FIXES} fixes tried)")
            with _launching(rec, f"conflict:{head_sha}",
                            f"Launch reviewer to resolve conflicts for feature {fid} PR #{pr_num}",
                            f"PR #{pr_num} conflicts with {base_ref}.", now_dt, by) as who:
                if (blocked := _blocked(rec, who, now_dt)):
                    return _advance_result(rec, "none", blocked)
                note = (f"\nPR #{pr_num} conflicts with {base_ref}: merge origin/{base_ref} into factory/feat/{fid}, "
                        "resolve, run the tests and push before reviewing.")
                new_run_id = _launch(_review_brief(rec, note), f"feature {fid}: resolve conflicts", fid)
            _resolve_if_open(ask_id)
            updated = _move(
                fid, now_dt, now_iso,
                f"PR #{pr_num} conflicts with {base_ref}; launched reviewer to resolve ({new_run_id})", "reviewed",
                at=4, cur="run", run_id=new_run_id, ask_id=None, review_sha=None, conflict_fixes=fixes,
                msg=None, since=now_iso,
            )
            return _advance_result(updated, "conflict", f"PR #{pr_num} conflicts; reviewer resolving")

        # a refused merge raises: advance counts it, and the feature fails after MAX_ERRORS in a row
        _gh(
            "pr", "merge", str(pr_num), "-R", repo,
            "--squash", "--delete-branch", "--match-head-commit", review_sha,
        )
        _update_feature(fid, lambda cur_rec: cur_rec.__setitem__("merged", True))
        return _publish_release(rec, ask_id, ans, now_dt, now_iso)

    return _advance_result(rec, "none", f"ignored answer {choice!r}")


def advance(fid, now=None, by="pm"):
    """Check one feature's current stage and advance at most one transition. A step that starts an agent goes through
    the send-agent gate unless by="owner"."""
    with _feature_lock(fid) as got:
        if not got:
            return _advance_result(_read_feature(fid), "busy", "already advancing")
        rec = _read_feature(fid)
        now_dt = now or datetime.now(timezone.utc)
        now_iso = store.iso(now_dt)
        at = rec.get("at", 0)
        cur = rec.get("cur")

        if at >= 7:
            return _advance_result(rec, "none", "already released")
        if cur == "fail":
            return _advance_result(rec, "none", f"failed: {rec.get('msg') or ''}".strip())

        stage = stage_name(at)
        handler = {2: _advance_validated, 3: _advance_built, 4: _advance_reviewed, 6: _advance_released}.get(at)
        if at == 1 and cur == "run":
            handler = _advance_proto
        try:
            if handler:
                out = handler(rec, now_dt, now_iso, by)
                if rec.get("errors") or rec.get("rechecks"):  # a poll that did not raise ends both runs
                    _update_feature(fid, lambda r: (r.pop("errors", None), r.pop("rechecks", None)))
                return out
        except levels.ActionBlocked as e:  # not an error: the level says wait or never
            return _advance_result(rec, "ask" if e.level == "ask" else "skipped", str(e))
        except Exception as e:
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            n = (rec.get("errors") or 0) + 1
            if n >= MAX_ERRORS:
                return _fail(fid, stage, f"{err} ({n} errors in a row)", now_iso, fail_kind="error")

            def count(cur_rec):
                cur_rec["errors"] = n
                cur_rec.setdefault("history", []).append(
                    {"at": now_iso, "event": f"error {n}/{MAX_ERRORS}, trying again next run: {err}", "stage": stage})
            return _advance_result(_update_feature(fid, count), "error", f"{err} (trying again next run)")
        return _advance_result(rec, "none", f"no transition at stage {at} ({cur})")


def advance_all(now=None, project=None):
    """Advance every non-released feature (at < 7). Turns stage errors into feature failures."""
    features = [r for r in _list_features(project=project) if (r.get("at") or 0) < 7]
    results = []
    lines = []
    for rec in features:
        fid = rec["id"]
        try:
            res, line = advance(fid, now=now)
            results.append(res)
            lines.append(line)
        except Exception as e:
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            now_iso = store.iso(now) if now else store.now_iso()
            try:
                cur_rec = _read_feature(fid)
                res, line = _fail(fid, stage_name(cur_rec.get("at", 0)), err, now_iso)
                results.append(res)
                lines.append(line)
                continue
            except Exception:
                pass
            results.append({"id": fid, "action": "error", "error": err})
            lines.append(f"{fid}\terror: {err}")
    return {"results": results}, "\n".join(lines) or "no features to advance"


def retry(fid, now=None, by="pm"):
    """Relaunch or resume the current stage for a failed feature. A relaunch goes through the send-agent gate unless
    by="owner" (the page)."""
    with _feature_lock(fid) as got:
        if not got:
            return _advance_result(_read_feature(fid), "busy", "already advancing")
        rec = _read_feature(fid)
        if rec.get("cur") != "fail":
            raise FactoryError(f"feature {fid} is {rec.get('cur')}, not fail")

        at = rec.get("at", 1)
        now_iso = store.iso(now) if now else store.now_iso()
        if at == 2:
            updated = _move(
                fid, None, now_iso,
                "retried validated: waiting on prototype", "validated",
                at=2, cur="wait", msg=None, since=now_iso,
            )
            return updated, f"ok: {fid} retried (validated)"

        if at == 6:
            if rec.get("merged"):
                _resolve_if_open(rec.get("ask_id"))
                updated = _move(
                    fid, None, now_iso,
                    "retried released: continuing to release", "released",
                    at=6, cur="wait", ask_id=None, msg=None, since=now_iso,
                )
                return updated, f"ok: {fid} retried (released)"
            pr_num = rec.get("pr")
            if pr_num:
                pr_info = _gh_json("pr", "view", str(pr_num), "-R", rec["repo"], "--json", "state")
                state = pr_info.get("state") if isinstance(pr_info, dict) else None
                if state == "MERGED":
                    _resolve_if_open(rec.get("ask_id"))
                    updated = _move(
                        fid, None, now_iso,
                        f"retried released: PR #{pr_num} already merged", "released",
                        at=6, cur="wait", merged=True, ask_id=None, msg=None, since=now_iso,
                    )
                    return updated, f"ok: {fid} retried (released)"
                review_sha = rec.get("review_sha")
                if state == "OPEN" and review_sha:
                    head_sha = _head_sha(rec["repo"], pr_num)
                    if head_sha == review_sha and _review_clean(rec["repo"], review_sha, pr_num=pr_num):
                        _resolve_if_open(rec.get("ask_id"))
                        ask_item = _file_merge_ask(rec)
                        updated = _move(
                            fid, None, now_iso,
                            f"retried released: merge ask {ask_item['id']} filed", "released",
                            at=6, cur="wait", ask_id=ask_item["id"], msg=None, since=now_iso,
                        )
                        return updated, f"ok: {fid} retried (released)"

        if at == 1 and _ready_version(rec, store.find_proto(store.protos(), expected_proto_id(rec))):
            updated = _move(fid, None, now_iso, "retried proto: its version is there, checking again", "proto",
                            cur="run", msg=None)  # a new prototyper would race the owner's decision on this one
            return updated, f"ok: {fid} retried (proto, checking again)"

        # the stage's agent finished or still works: check again, never start a second one
        # the first retry after errors re-checks the agent it has; the second retry in a row, or a run the
        # runner no longer knows (backend switched, run dir gone), starts a new one
        if at in (1, 3, 4) and rec.get("run_id") and rec.get("fail_kind") == "error" and not rec.get("rechecks"):
            try:
                st = runner.get().status(rec["run_id"])
            except Exception as e:
                st = None if "unknown run" in str(e) else "unknown"
            if st in ("running", "waiting", "done", "unknown"):
                updated = _move(fid, None, now_iso, f"retried {stage_name(at)}: agent {st}, checking again",
                                stage_name(at), cur="run", msg=None, rechecks=1)
                return updated, f"ok: {fid} retried ({stage_name(at)}, checking again)"

        # a gh failure raises here: retry refuses rather than risk a second builder on an open PR's branch
        open_pr = _open_feature_pr(rec) if at == 3 else None
        if open_pr:  # the builder's PR is open: review it, do not build again
            pr_num = open_pr
            note = ("\nThe builder failed before; check the PR implements all of the validated prototype "
                    "before calling it clean.")
            with _launching(rec, f"retry:{at}", f"Retry feature {fid}: review PR #{pr_num}", rec.get("msg") or "", now, by):
                warn = _check_budget(rec.get("product"), now=now, allow_over=True)  # after the level gate
                _launch_review(rec, pr_num, None, now_iso, "retried built: PR open", note, check_budget=False)
            updated = _read_feature(fid)
            if warn:
                updated = {**updated, "warning": warn}
            return updated, f"ok: {fid} retried (built, PR #{pr_num} open, reviewer launched)"

        prev_msg = rec.get("msg") or "unknown error"
        suffix = f"\n\nNote: a previous run failed: {prev_msg}"
        target_at = at
        if at == 1:
            brief = _proto_brief(rec) + suffix
            title = f"feature {fid}: prototype"
        elif at == 3:
            brief = _build_brief(rec) + suffix
            title = f"feature {fid}: build"
        elif at in (4, 6):
            brief = _review_brief(rec) + suffix
            title = f"feature {fid}: review"
            target_at = 4
        else:
            raise FactoryError(f"feature {fid} cannot retry stage {stage_name(at)}")

        with _launching(rec, f"retry:{at}", f"Retry {title}", prev_msg, now, by):
            warn = _check_budget(rec.get("product"), now=now, allow_over=True)  # after the level gate
            new_run_id = _launch(brief, title, fid)
        if at in (4, 6):
            _resolve_if_open(rec.get("ask_id"))
        extra_fields = {"ask_id": None, "review_sha": None} if at == 6 else {}
        updated = _move(
            fid, None, now_iso,
            f"retried {stage_name(target_at)}: launched ({new_run_id})", stage_name(target_at),
            at=target_at, cur="run", run_id=new_run_id,
            msg=None, since=now_iso, **extra_fields,
        )
        if warn:
            updated = {**updated, "warning": warn}
        return updated, f"ok: {fid} retried ({stage_name(target_at)})"
