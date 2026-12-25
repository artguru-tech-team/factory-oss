"""Configuration in ~/.factory/config.json (or $FACTORY_HOME/config.json)."""
import copy
import json
import os
import re
from urllib.parse import urlparse
from . import store
from .store import FactoryError

CONFIG_REL = "config.json"
CONFIG_HISTORY_REL = "config-history.json"
HISTORY_LIMIT = 200
_MISSING = object()
UNCHANGED = object()  # what an update() callback returns when there is nothing to write: no write, no history row


def load():
    """Load config dictionary from config.json."""
    cfg = store.read(CONFIG_REL, {})
    if not isinstance(cfg, dict):
        raise FactoryError(f"{CONFIG_REL} is not a JSON object")
    return cfg


def get(key, default=None, cfg=None):
    """Get a config value by dotted key, returning default if unset. cfg: an already loaded config."""
    cur = load() if cfg is None else cfg
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def owner():
    """The dashboard owner's name for messages and errors (config owner.name)."""
    try:
        name = get("owner.name")
    except FactoryError:  # a broken config.json must never stop an answer reaching its agent
        name = None
    return name.strip() if isinstance(name, str) and name.strip() else "the owner"


def review_creators(repo):
    """Return the set of trusted creator logins for factory/review on repo, or None if unconfigured."""
    raw = get("review.ci_creators")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise FactoryError("review.ci_creators must be a JSON object mapping owner/repo to a list of logins")
    target = (repo or "").strip().lower()
    for k, v in raw.items():
        if isinstance(k, str) and k.strip().lower() == target:
            if v is None:
                return None
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise FactoryError(f"review.ci_creators[{k!r}] must be a list of GitHub logins")
            return {x.strip() for x in v if x.strip()}
    return None


T3_HOSTED_URL = "https://app.t3.codes"  # T3's link page: offers the desktop app, the mobile app or the web


def t3_url():
    """The origin of T3's thread link page (config t3.url, default T3_HOSTED_URL), trailing slashes
    stripped. "Open in T3" links are <origin>/threads/<environment id>/<thread id>."""
    raw = get("t3.url")
    if raw is None:
        return T3_HOSTED_URL
    if not isinstance(raw, str):
        raise FactoryError("t3.url must be a string URL")
    url = raw.strip().rstrip("/")
    if not url:
        return T3_HOSTED_URL
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query or parts.fragment or re.search(r"[\s\x00-\x1f\x7f]", url):
        raise FactoryError("t3.url must be an http:// or https:// origin, with no path, query or fragment")
    return url


def _validate_key(key):
    if not key or not all(k for k in key.split(".")):
        raise FactoryError(f"bad config key {key!r}")
    return key.split(".")


def _load_history():
    hist = store.read(CONFIG_HISTORY_REL, [])
    if not isinstance(hist, list):
        raise FactoryError(f"{CONFIG_HISTORY_REL} is not a JSON list")
    for e in hist:
        if not (isinstance(e, dict) and isinstance(e.get("key"), str) and isinstance(e.get("at"), str)):
            raise FactoryError("config-history.json has an invalid entry")
    return hist


def entry_has(entry, side):
    """True when `side` ('old' or 'new') in a history entry was set (distinguishing JSON null from unset)."""
    flag = f"{side}Set"
    if flag in entry:
        return bool(entry[flag])
    return side in entry and entry[side] is not None


def _get_in(cfg, parts, default=_MISSING):
    cur = cfg
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _prune_empty(cfg, parts):
    """Remove empty intermediate dicts left after deleting a nested key."""
    parents = [cfg]
    cur = cfg
    for part in parts[:-1]:
        cur = cur.get(part)
        if not isinstance(cur, dict):
            return
        parents.append(cur)
    for parent, part in zip(reversed(parents[:-1]), reversed(parts[:-1])):
        if isinstance(parent.get(part), dict) and not parent[part]:
            del parent[part]
        else:
            break


def _apply_change(key, parts, val, hist, cfg=None, by="set", loosen=False):
    """Apply one config write and append a bounded history entry; caller holds store.lock() and passes validated hist.
    A write under `levels` that makes any action level looser, or under `budget` that raises or removes any product or
    account cap, is refused unless loosen (the owner's page): the CLI, which agents run too, and an undo only tighten."""
    if cfg is None:
        cfg = load()
    need_levels = parts[0] == "levels"
    need_budget = parts[0] == "budget"
    before = copy.deepcopy(cfg) if not loosen and (need_levels or need_budget) else None
    old_raw = _get_in(cfg, parts, _MISSING)
    old_set = old_raw is not _MISSING
    old = copy.deepcopy(old_raw) if old_set else None
    new_set = val is not _MISSING

    if not new_set:
        cur = cfg
        for i, part in enumerate(parts[:-1]):
            if part not in cur:
                cur = None
                break
            cur = cur[part]
            if not isinstance(cur, dict):
                raise FactoryError(f"{'.'.join(parts[:i + 1])} is a value, not a group")
        if cur is not None and parts[-1] in cur:
            del cur[parts[-1]]
            _prune_empty(cfg, parts)
        new_val = None
    else:
        cur = cfg
        for i, part in enumerate(parts[:-1]):
            cur = cur.setdefault(part, {})
            if not isinstance(cur, dict):
                raise FactoryError(f"{'.'.join(parts[:i + 1])} is a value, not a group")
        if isinstance(cur.get(parts[-1]), dict) and not isinstance(val, dict):
            raise FactoryError(f"{key} is a group of keys; set its keys one by one")
        new_val = copy.deepcopy(val)
        cur[parts[-1]] = new_val

    if before is not None:
        if need_levels:
            from . import levels  # late: levels imports this module
            levels.refuse_loosening(levels.load(before), levels.load(cfg), "pm")
        if need_budget:
            from . import budget  # late: budget imports this module
            budget.refuse_loosening(before, cfg, by=by)
    if parts[0] == "team":
        from . import team  # late: team imports this module
        team.check(cfg)
    store.write(CONFIG_REL, cfg)
    entry = {
        "key": key,
        "old": old,
        "oldSet": old_set,
        "new": copy.deepcopy(new_val),
        "newSet": new_set,
        "at": store.now_iso(),
        "by": by,
    }
    hist.append(entry)
    if len(hist) > HISTORY_LIMIT:
        hist = hist[-HISTORY_LIMIT:]
    store.write(CONFIG_HISTORY_REL, hist)
    return entry


def set_value(key, val_str, as_json=False, by="set"):
    """Set a config value by dotted key. Stored as a string unless as_json (then parsed as JSON)."""
    parts = _validate_key(key)
    if as_json:
        try:
            val = json.loads(val_str)
        except ValueError as e:
            raise FactoryError(f"value is not JSON: {e}")
    else:
        val = val_str

    with store.lock():
        hist = _load_history()
        entry = _apply_change(key, parts, val, hist, by=by)
    return entry["new"]


def update(key, fn, by="update", loosen=False):
    """Read-modify-write one dotted key under a single store.lock() and record it in the config history:
    fn(current value, or None when unset) returns the new one. fn runs inside the lock, which is not reentrant."""
    parts = _validate_key(key)
    with store.lock():
        hist = _load_history()
        current = _get_in(load(), parts, None)
        new = fn(current)
        if new is UNCHANGED:
            return current
        return _apply_change(key, parts, new, hist, by=by, loosen=loosen)["new"]


def history(key=None):
    """Return recorded config changes (last 200), optionally filtered to one dotted key."""
    if key is not None:
        _validate_key(key)
    hist = _load_history()
    if key is None:
        return hist
    return [e for e in hist if e["key"] == key]


def undo(key=None, by="undo"):
    """Restore the previous value of the last config change (or of `key`) if unchanged since, and record the undo."""
    if key is not None:
        _validate_key(key)
    with store.lock():
        hist = _load_history()
        if key is None:
            target = hist[-1] if hist else None
        else:
            target = next((e for e in reversed(hist) if e["key"] == key), None)
        if target is None:
            raise FactoryError(f"no config history for {key!r}" if key else "no config history to undo")
        tkey = target["key"]
        parts = _validate_key(tkey)
        cfg = load()
        cur = _get_in(cfg, parts, _MISSING)
        if entry_has(target, "new"):
            if cur is _MISSING or json.dumps(cur, sort_keys=True) != json.dumps(target.get("new"), sort_keys=True):
                raise FactoryError(f"{tkey} changed since: run factory config set instead")
        elif cur is not _MISSING:
            raise FactoryError(f"{tkey} changed since: run factory config set instead")
        val = copy.deepcopy(target.get("old")) if entry_has(target, "old") else _MISSING
        return _apply_change(tkey, parts, val, hist, cfg=cfg, by=by)


def flatten(d, prefix=""):
    """Flatten nested dict into list of (dotted_key, value) sorted by key."""
    items = []
    if not isinstance(d, dict):
        return items
    for k in sorted(d.keys()):
        v = d[k]
        full_key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            items.extend(flatten(v, full_key))
        else:
            items.append((full_key, v))
    return items
