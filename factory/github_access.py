"""GitHub access management for added instances: per-instance token and repo checks."""
import hashlib
import os
import sys
import threading

from . import config, secrets, sources, store
from .store import FactoryError

MAX_TOKEN_LEN = 500
_locks = {}  # one lock per instance home: an action on one instance never waits for another's


def instance_lock():
    """Per-instance lock shared between token changes and background GitHub cache writes."""
    return _locks.setdefault(store.home(), threading.Lock())


def _fingerprint(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _text(v):
    return v if isinstance(v, str) and v.strip() else None


def _by(who):
    return f"github-access ({who.id or 'owner'})"


def _record(by, login, repos, fresh=False, token_fp=None):
    """Write the github status (login, savedAt, repo visibility, tokenFp): savedAt stays unless the token is new."""
    def upd(current):
        meta = _clean_meta(current)
        same_tok = token_fp is None or meta["tokenFp"] == token_fp
        saved = None if (fresh or not same_tok) else meta["savedAt"]
        return {
            "login": login,
            "savedAt": saved or store.now_iso(),
            "repos": repos,
            "tokenFp": token_fp if token_fp is not None else meta["tokenFp"],
        }
    return config.update("github", upd, by=by)


def _clean_meta(raw):
    if not isinstance(raw, dict):
        return {"login": None, "savedAt": None, "repos": {}, "tokenFp": None, "rejected": False, "error": None}
    login = _text(raw.get("login"))
    saved_at = _text(raw.get("savedAt"))
    token_fp = _text(raw.get("tokenFp"))
    rejected = bool(raw.get("rejected"))
    error = _text(raw.get("error"))
    repos = raw.get("repos") if isinstance(raw.get("repos"), dict) else {}
    clean_repos = {}
    for k, v in repos.items():
        if isinstance(k, str) and isinstance(v, dict):
            clean_repos[sources.norm_repo(k)] = {
                "visible": v.get("visible") if isinstance(v.get("visible"), bool) else None,
                "error": v.get("error") if isinstance(v.get("error"), str) else None,
            }
    return {"login": login, "savedAt": saved_at, "repos": clean_repos,
            "tokenFp": token_fp, "rejected": rejected, "error": error}


def _all_repos(products):
    seen, out = set(), []
    for p in products.values():
        for r in p.get("repos") or []:
            k = sources.norm_repo(r)
            if k and k not in seen:
                seen.add(k)
                out.append(r)
    return out


def view(who):
    """Status of GitHub access for the current added instance. Never returns a token value."""
    if not store.added_instance():
        return 403, {"error": "Instance #1 uses the machine's GitHub login.", "refused": "instance"}
    products = store.products()
    token, why = sources._instance_token()
    connected = token is not None
    unreadable = None
    if not connected and why and "cannot be read" in why:
        unreadable = why
    meta = _clean_meta(config.get("github"))
    token_matches = connected and meta["tokenFp"] in (None, _fingerprint(token))  # None: saved before fingerprints
    # A read never calls GitHub: a token saved with `secret set` (or replaced out of band) shows as not checked until the owner checks it.
    repo_map = meta["repos"]
    rows = []
    for pkey, prod in products.items():
        pname = prod.get("name") or pkey
        for repo in prod.get("repos") or []:
            entry = repo_map.get(sources.norm_repo(repo), {}) if token_matches else {}
            rows.append({
                "product": pkey,
                "productName": pname,
                "repo": repo,
                "visible": entry.get("visible"),
                "error": entry.get("error"),
            })
    rejected = bool(token_matches and meta["rejected"])
    return 200, {
        "connected": connected,
        "login": meta["login"] if token_matches else None,
        "savedAt": meta["savedAt"] if token_matches else None,
        "unreadable": unreadable,
        "rejected": rejected,
        "error": meta["error"] if rejected else None,
        "canEdit": bool(who.owner),
        "products": [{"key": k, "name": v.get("name") or k} for k, v in products.items()],
        "repos": rows,
        "productRepos": {k: list(v.get("repos") or []) for k, v in products.items()},
    }


def _save_token(who, patch):
    raw_token = patch.get("token")
    if not isinstance(raw_token, str):
        return 400, {"error": "Paste a GitHub token."}
    token = raw_token.strip()
    if not token or len(token) > MAX_TOKEN_LEN or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in token):
        return 400, {"error": "Paste a single-line GitHub token with no spaces."}

    was_replacing = sources._instance_token()[0] is not None
    products = store.products()
    repos = _all_repos(products)
    try:
        login, repo_results = sources.check_token_and_repos(token, repos)
    except sources.TokenRejected:
        if was_replacing:
            return 400, {
                "error": "GitHub answered 401 Bad credentials: the token is rejected (expired, revoked or mistyped), so the new token was not saved. The existing token stays in use.",
                "rejected": True,
            }
        return 400, {
            "error": "GitHub answered 401 Bad credentials: the token is rejected (expired, revoked or mistyped). Create a new token and paste it here.",
            "rejected": True,
        }
    except FactoryError as e:
        msg = str(e)
        if was_replacing:
            return 400, {"error": f"{msg} The new token was not saved."}
        return 400, {"error": msg}

    try:
        old = secrets.get_secret(sources.GITHUB_TOKEN)
    except (FactoryError, OSError):  # an unreadable old token is replaced, like a missing one
        old = None
    secrets.set_secret_value(sources.GITHUB_TOKEN, token)
    try:
        _record(_by(who), login, repo_results, fresh=True, token_fp=_fingerprint(token))
    except Exception:  # the token and its status change together or not at all
        try:
            if old:
                secrets.set_secret_value(sources.GITHUB_TOKEN, old)
            else:
                secrets.delete_secret(sources.GITHUB_TOKEN)
        except Exception as undo:
            print(f"github access: could not undo the token save: {type(undo).__name__}", file=sys.stderr)
        raise
    return view(who)


def _drop_github_caches():
    # under the locks their writers take, so a refresh that checked for the token before it was deleted has
    # either written already (and is dropped here) or waits and then finds no token
    for cache_rel, lock in (("board-cache.json", ".lock"), ("pr-history.json", "pr-history.lock")):
        with store.lock(lock):
            try:
                os.remove(store.path(cache_rel))
            except FileNotFoundError:
                pass


def _drop_repo_caches(norm):
    if os.path.exists(store.path("board-cache.json")):
        with store.lock():
            try:
                cached = store.read("board-cache.json", None)
            except FactoryError:
                cached = None
            if isinstance(cached, dict):
                cards = cached.get("cards")
                repo_errs = cached.get("repoErrors")
                new_cards = ([c for c in cards if not (isinstance(c, dict) and sources.norm_repo(c.get("repo")) == norm)]
                             if isinstance(cards, list) else cards)
                new_errs = ({k: v for k, v in repo_errs.items() if sources.norm_repo(k) != norm}
                            if isinstance(repo_errs, dict) else repo_errs)
                if new_cards != cards or new_errs != repo_errs:
                    cached["cards"] = new_cards
                    if isinstance(repo_errs, dict):
                        cached["repoErrors"] = new_errs
                    store.write("board-cache.json", cached)
    if os.path.exists(store.path("pr-history.json")):
        with store.lock("pr-history.lock"):
            try:
                hist = store.read("pr-history.json", None)
            except FactoryError:
                hist = None
            if isinstance(hist, dict):
                kept = {k: v for k, v in hist.items()
                        if not (isinstance(k, str) and sources.norm_repo(k.partition(" ")[0]) == norm)}
                if len(kept) != len(hist):
                    store.write("pr-history.json", kept)


def _remove_token(who):
    # Delete the secret first so a failure leaves config connected; once deleted, clear config and drop caches
    secrets.delete_secret(sources.GITHUB_TOKEN)
    try:
        config.update("github", lambda _: {"login": None, "savedAt": None, "repos": {}, "tokenFp": None}, by=_by(who))
    finally:
        _drop_github_caches()
    return view(who)


def _check_saved(who):
    token, why = sources._instance_token()
    if token is None:
        return 400, {"error": why or "Save a GitHub token first."}
    products = store.products()
    repos = _all_repos(products)
    fp = _fingerprint(token)
    try:
        login, repo_results = sources.check_token_and_repos(token, repos)
    except sources.TokenRejected:
        msg = "GitHub answered 401 Bad credentials: the saved token is rejected (expired or revoked). Replace or remove it."

        def mark_rejected(current):
            meta = _clean_meta(current)
            if meta["tokenFp"] != fp:
                meta = _clean_meta(None)
            return {"login": meta["login"], "savedAt": meta["savedAt"], "repos": meta["repos"],
                    "tokenFp": fp, "rejected": True, "error": msg}

        config.update("github", mark_rejected, by=_by(who))
        return 400, {"error": msg, "rejected": True}
    except FactoryError as e:
        return 400, {"error": str(e)}
    _record(_by(who), login, repo_results, token_fp=fp)
    return view(who)


def _add_repo(who, patch):
    product = patch.get("product")
    raw_repo = patch.get("repo")
    products = store.products()
    if not isinstance(product, str) or product not in products:
        return 400, {"error": "Choose a product on this instance."}
    try:
        repo = sources.validate_repo_name(raw_repo)
    except FactoryError as e:
        return 400, {"error": str(e)}

    norm = sources.norm_repo(repo)
    if any(sources.norm_repo(r) == norm for r in (products[product].get("repos") or [])):
        return 400, {"error": f"{repo} is already on {products[product].get('name') or product}."}

    token, _ = sources._instance_token()
    if token is None:
        return 400, {"error": "Save a GitHub token first: a repo is checked against the token when you add it."}

    try:
        visible, err = sources.check_repo_with_token(token, repo)
    except FactoryError as e:
        return 400, {"error": str(e)}

    if not visible:
        if err == "Token cannot see it":
            return 400, {
                "error": f"The token cannot see {repo}. On GitHub, open the token, add this repository under \"Repository access\", then add it here again."
            }
        return 400, {"error": f"Could not check {repo}: {err}"}

    with store.lock():
        ps = store.products()
        if product not in ps:
            return 400, {"error": "Choose a product on this instance."}
        cur_repos = list(ps[product].get("repos") or [])
        if not any(sources.norm_repo(r) == norm for r in cur_repos):
            cur_repos.append(repo)
            ps[product]["repos"] = cur_repos
            store.write("products.json", ps)

    def upd(current):
        meta = _clean_meta(current)
        meta["repos"][norm] = {"visible": True, "error": None}
        return meta

    config.update("github", upd, by=_by(who))
    return view(who)


def _remove_repo(who, patch):
    product = patch.get("product")
    raw_repo = patch.get("repo")
    products = store.products()
    if not isinstance(product, str) or product not in products:
        return 400, {"error": "Choose a product on this instance."}
    if not isinstance(raw_repo, str) or not raw_repo.strip():
        return 400, {"error": "Choose a repo to remove."}
    norm = sources.norm_repo(raw_repo)

    removed = False
    still_used = False
    with store.lock():
        ps = store.products()
        if product not in ps:
            return 400, {"error": "Choose a product on this instance."}
        cur_repos = list(ps[product].get("repos") or [])
        kept = [r for r in cur_repos if sources.norm_repo(r) != norm]
        removed = len(kept) != len(cur_repos)
        if removed:
            ps[product]["repos"] = kept
            store.write("products.json", ps)
        still_used = any(sources.norm_repo(r) == norm for p in ps.values() for r in (p.get("repos") or []))

    if not removed:
        return 404, {"error": f"{raw_repo} is not on this product."}

    if not still_used:
        def upd(current):
            meta = _clean_meta(current)
            meta["repos"].pop(norm, None)
            return meta

        config.update("github", upd, by=_by(who))
        _drop_repo_caches(norm)
    return view(who)


def save(who, patch):
    """Handle POST /api/github-access for an added instance's owner."""
    if not store.added_instance():
        return 403, {"error": "Instance #1 uses the machine's GitHub login.", "refused": "instance"}
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    actions = {"save": lambda: _save_token(who, patch), "remove": lambda: _remove_token(who),
               "check": lambda: _check_saved(who), "add-repo": lambda: _add_repo(who, patch),
               "remove-repo": lambda: _remove_repo(who, patch)}
    action = patch.get("action")
    run = actions.get(action) if isinstance(action, str) else None
    if run is None:
        return 400, {"error": "action must be save, remove, check, add-repo or remove-repo"}
    with instance_lock():  # a remove during a save's check is not undone by it
        status, body = run()
    if patch.get("action") == "remove" and status == 200:
        _rebuild()
    return status, body


def _rebuild():
    """The served page is a snapshot: rebuild it after a Remove so a reload shows no GitHub data (c16). Runs after
    the lock; a failure is logged and the answer stays true (the token is gone either way)."""
    from . import build
    try:
        build.render(build.collect())  # the page only: no roadmap sync or other network step in a request
    except Exception as e:
        print(f"warning: github-access rebuild after remove: {e}", file=sys.stderr)
