"""GitHub access management for added instances: per-instance token and repo checks."""
import copy
import os

from . import config, secrets, sources, store
from .store import FactoryError

MAX_TOKEN_LEN = 500


def _clean_meta(raw):
    if not isinstance(raw, dict):
        return {"login": None, "savedAt": None, "repos": {}}
    login = raw.get("login") if isinstance(raw.get("login"), str) and raw.get("login").strip() else None
    saved_at = raw.get("savedAt") if isinstance(raw.get("savedAt"), str) and raw.get("savedAt").strip() else None
    repos = raw.get("repos") if isinstance(raw.get("repos"), dict) else {}
    clean_repos = {}
    for k, v in repos.items():
        if isinstance(k, str) and isinstance(v, dict):
            clean_repos[sources.norm_repo(k)] = {
                "visible": v.get("visible") if isinstance(v.get("visible"), bool) else None,
                "error": v.get("error") if isinstance(v.get("error"), str) else None,
            }
    return {"login": login, "savedAt": saved_at, "repos": clean_repos}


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
    error = None
    if connected and (meta["login"] is None or any(sources.norm_repo(r) not in meta["repos"] for r in _all_repos(products))):
        try:
            login, checked = sources.check_token_and_repos(token, _all_repos(products))
            saved_at = meta["savedAt"] or store.now_iso()
            config.update("github", lambda _: {"login": login, "savedAt": saved_at, "repos": checked}, by="github-access (sync)")
            meta = {"login": login, "savedAt": saved_at, "repos": checked}
        except FactoryError as e:
            error = str(e)
    repo_map = meta["repos"]
    rows = []
    for pkey, prod in products.items():
        pname = prod.get("name") or pkey
        for repo in prod.get("repos") or []:
            entry = repo_map.get(sources.norm_repo(repo), {}) if connected else {}
            rows.append({
                "product": pkey,
                "productName": pname,
                "repo": repo,
                "visible": entry.get("visible") if connected else None,
                "error": entry.get("error") if connected else None,
            })
    return 200, {
        "connected": connected,
        "login": meta["login"] if connected else None,
        "savedAt": meta["savedAt"] if connected else None,
        "unreadable": unreadable,
        "error": error,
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

    existing_token, _ = sources._instance_token()
    was_replacing = existing_token is not None
    products = store.products()
    repos = _all_repos(products)
    try:
        login, repo_results = sources.check_token_and_repos(token, repos)
    except sources.TokenRejected:
        if was_replacing:
            return 400, {
                "error": "GitHub answered 401 Bad credentials: the token is rejected (expired, revoked or mistyped), so the new token was not saved. The existing token stays in use."
            }
        return 400, {
            "error": "GitHub answered 401 Bad credentials: the token is rejected (expired, revoked or mistyped). Create a new token and paste it here."
        }
    except FactoryError as e:
        msg = str(e)
        if was_replacing:
            return 400, {"error": f"{msg} The new token was not saved."}
        return 400, {"error": msg}

    secrets.set_secret_value(sources.GITHUB_TOKEN, token)
    now = store.now_iso()
    by = f"github-access ({who.id or 'owner'})"
    config.update("github", lambda _: {"login": login, "savedAt": now, "repos": repo_results}, by=by)
    return view(who)


def _remove_token(who):
    secrets.delete_secret(sources.GITHUB_TOKEN)
    by = f"github-access ({who.id or 'owner'})"
    config.update("github", lambda _: {"login": None, "savedAt": None, "repos": {}}, by=by)
    for cache_rel in ("board-cache.json", "pr-history.json"):
        try:
            os.remove(store.path(cache_rel))
        except FileNotFoundError:
            pass
    return view(who)


def _check_saved(who):
    token, why = sources._instance_token()
    if token is None:
        return 400, {"error": why or "Save a GitHub token first."}
    products = store.products()
    repos = _all_repos(products)
    try:
        login, repo_results = sources.check_token_and_repos(token, repos)
    except FactoryError as e:
        return 400, {"error": str(e)}
    by = f"github-access ({who.id or 'owner'})"

    def upd(current):
        meta = _clean_meta(current)
        return {
            "login": login,
            "savedAt": meta["savedAt"] or store.now_iso(),
            "repos": repo_results,
        }

    config.update("github", upd, by=by)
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

    token, why = sources._instance_token()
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

    by = f"github-access ({who.id or 'owner'})"

    def upd(current):
        meta = copy.deepcopy(_clean_meta(current))
        meta["repos"][norm] = {"visible": True, "error": None}
        return meta

    config.update("github", upd, by=by)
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
        by = f"github-access ({who.id or 'owner'})"

        def upd(current):
            meta = copy.deepcopy(_clean_meta(current))
            meta["repos"].pop(norm, None)
            return meta

        config.update("github", upd, by=by)
    return view(who)


def save(who, patch):
    """Handle POST /api/github-access for an added instance's owner."""
    if not store.added_instance():
        return 403, {"error": "Instance #1 uses the machine's GitHub login.", "refused": "instance"}
    if not isinstance(patch, dict):
        return 400, {"error": "expected a JSON object"}
    action = patch.get("action")
    if action == "save":
        return _save_token(who, patch)
    if action == "remove":
        return _remove_token(who)
    if action == "check":
        return _check_saved(who)
    if action == "add-repo":
        return _add_repo(who, patch)
    if action == "remove-repo":
        return _remove_repo(who, patch)
    return 400, {"error": "action must be save, remove, check, add-repo or remove-repo"}
