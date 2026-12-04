"""Action levels per agent action: catalogue, scoped policy (project > product > global), locks, and the one gate
every autonomous write goes through. The rule everywhere here: when in doubt, ask the owner (fail closed)."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config, store
from .store import FactoryError

LEVELS = ("allowed", "ask", "off")
RANK = {lvl: n for n, lvl in enumerate(LEVELS)}  # higher is tighter
SCOPES = ("global", "products", "projects")
SKIP_DAYS = 14  # "Not now", or an ask closed without an answer, holds the action this long
APPROVAL_DAYS = 7  # an approval nothing used within this long is stale: ask again (covers a weekend between runs)
SKIPS_REL = "levels-skips.json"  # {"<action>:<target>": day}: one levels.skipped event per target per day
EARNED_REL = "levels-earned.json"  # {events, downgrades, dismissed}: earned autonomy history and alerts
EARNED_AUTONOMY = {
    "window_days": 30,
    "min_approved": 14,
    "max_declined": 0,
    "max_undone": 0,
    "max_incidents": 0,
    "dismiss_days": 30,
}
SENDER = "levels"

GROUPS = (
    {"id": "read", "title": "Read-only",
     "desc": "Reads repos, logs, support tickets, and T3 sessions. Zero writes."},
    {"id": "repo", "title": "Reversible in the repo",
     "desc": "Opens branches, PRs, prototypes, or dispatches agents. Easy to close or revert."},
    {"id": "external", "title": "Reversible outside",
     "desc": "Updates project or launch status in Factory, or rolls back a release."},
    {"id": "irreversible", "title": "Irreversible / money / production",
     "desc": "Ships to users, changes main/Now priority, emails customers, or spends money."},
)

ACTIONS = (
    {"id": "read-repo", "enforced": False, "group": "read", "name": "Read repos, issues & CI status",
     "desc": "Inspect codebases, pull request checks, support tickets, and roadmap files.",
     "hook": "pm.sources", "default": "allowed", "locked": False},
    {"id": "read-t3", "enforced": False, "group": "read", "name": "Inspect T3 threads & liveness",
     "desc": "Read active agent sessions and detect threads silent for 2+ hours.",
     "hook": "t3.agents", "default": "allowed", "locked": False},
    {"id": "open-pr", "enforced": False, "group": "repo", "name": "Open a PR",
     "desc": "Push a branch and open a pull request for review; merge stays gated below.",
     "hook": "ship.pr", "default": "allowed", "locked": False},
    {"id": "design-default", "enforced": False, "group": "repo", "name": "Pick a design default",
     "desc": "Choose a reversible UI or implementation default instead of blocking, and record it under Applied by default.",
     "hook": "agent.default", "default": "allowed", "locked": False},
    {"id": "fix-source", "group": "repo", "name": "Fix a broken source via PR",
     "desc": "Send an agent when a non-money data source fails 2 days in a row.",
     "hook": "pm.auto:fix", "default": "allowed", "locked": False},
    {"id": "prototype-ask", "group": "repo", "name": "Prototype a support ask",
     "desc": "Build a throwaway prototype when 3+ tickets request a feature not on the roadmap.",
     "hook": "pm.auto:prototype", "default": "allowed", "locked": False},
    {"id": "draft-roadmap", "group": "repo", "name": "Draft a roadmap",
     "desc": "Generate candidate roadmap rows for a product with none; rows wait on Roadmaps.",
     "hook": "pm.auto:roadmap", "default": "allowed", "locked": False},
    {"id": "send-agent", "group": "repo", "name": "Send an agent",
     "desc": "Dispatch an unstick or next-unit agent on an active project within daily cap.",
     "hook": "pm.auto:unit", "default": "allowed", "locked": False},
    {"id": "relaunch-agent", "group": "repo", "name": "Relaunch a stalled agent",
     "desc": "Re-send a brief when a supervised thread dies or goes silent past the grace window.",
     "hook": "pm.liveness", "default": "allowed", "locked": False},
    {"id": "nudge-agent", "group": "repo", "name": "Nudge a quiet project",
     "desc": "Send the project's agent session the autopilot nudge when it goes quiet; Send an agent still applies to the message.",
     "hook": "pm.auto:nudge", "default": "allowed", "locked": False},
    {"id": "close-project", "group": "external", "name": "Close a finished project",
     "desc": "Archive a project once all planned units are merged.",
     "hook": "pm.auto:close", "default": "allowed", "locked": False},
    {"id": "mark-keep", "group": "external", "name": "Mark a launch Keep at day 7",
     "desc": "Mark a launch Keep when comms, error count, and support tickets are all green.",
     "hook": "pm.auto:keep", "default": "allowed", "locked": False},
    {"id": "mark-built", "group": "external", "name": "Mark a validated prototype Built",
     "desc": "Promote a validated prototype once its shipping PR lands.",
     "hook": "pm.auto:built", "default": "allowed", "locked": False},
    {"id": "redate-phase", "group": "external", "name": "Re-date a late phase",
     "desc": "Give a late phase the due date its own pace predicts; a second slip with no unit merged is asked instead.",
     "hook": "pm.auto:redate", "default": "allowed", "locked": False},
    {"id": "rollback-release", "enforced": False, "group": "external", "name": "Roll back a release",
     "desc": "Revert a live deployment back to the previous known-good release tag.",
     "hook": "release.rollback", "default": "ask", "locked": False,
     "note": "governed by the release plan"},
    {"id": "merge-pr", "enforced": False, "group": "irreversible", "name": "Merge a PR",
     "desc": "Merge an approved pull request into the default branch after green checks.",
     "hook": "ship.merge", "default": "ask", "locked": True,
     "note": "governed by the release plan",
     "lockWhy": "Locked: PR merges always wait for the owner."},
    {"id": "change-now", "enforced": False, "group": "irreversible", "name": "Change the Now priority",
     "desc": "Reorder or replace items in a product's Now lane.",
     "hook": "pm.reorder", "default": "ask", "locked": True,
     "note": "governed by pm approve (owner)",
     "lockWhy": "Locked: Now priority changes always wait for the owner."},
    {"id": "deploy-prod", "enforced": False, "group": "irreversible", "name": "Deploy to production",
     "desc": "Push a release live to users on production hosts.",
     "hook": "release.deploy", "default": "ask", "locked": True,
     "note": "governed by the release plan",
     "lockWhy": "Locked: production deploys always wait for the owner."},
    {"id": "email-customer", "enforced": False, "group": "irreversible", "name": "Email a customer",
     "desc": "Send release notes, replies, or lifecycle emails to external recipients.",
     "hook": "comms.email", "default": "ask", "locked": True,
     "note": "governed by the comms rules",
     "lockWhy": "Locked: customer emails always wait for the owner."},
    {"id": "spend-money", "enforced": False, "group": "irreversible", "name": "Spend money (credits, plans)",
     "desc": "Top up API credits, upgrade billing plans, or resolve 402 billing failures.",
     "hook": "billing.spend", "default": "ask", "locked": True,
     "lockWhy": "Locked: money actions always wait for the owner."},
)

# Not one of the catalogue rows: a second gate under its parent, shown there with a note. Its effective level is the
# tighter of the two, so the old `unstick` rule keeps stopping unstick sends only.
INTERNAL = (
    {"id": "unstick-feature", "parent": "send-agent", "group": "repo", "name": "Unstick a stuck feature",
     "desc": "The pm `unstick` rule: send an agent to a feature stuck in its stage.",
     "hook": "pm.auto:unstick", "default": "allowed", "locked": False},
)

for _a in (*ACTIONS, *INTERNAL):
    _a.setdefault("enforced", True)  # False: no levels.gate() call site checks it (not enforced yet or governed by another flow)
NOT_ENFORCED = "not enforced yet"


def _note(act):
    """Status note for an action row: explicit governed-by flow, 'not enforced yet', or None when enforced."""
    return act.get("note") or (None if act["enforced"] else NOT_ENFORCED)

ACTION_BY_ID = {a["id"]: a for a in (*ACTIONS, *INTERNAL)}
ACTION_IDS = tuple(a["id"] for a in ACTIONS)
LOCKED_ACTIONS = frozenset(a["id"] for a in ACTIONS if a["locked"])
UNLOCKED = tuple(a for a, act in ACTION_BY_ID.items() if not act["locked"])

PM_RULE_ORDER = ("close", "built", "nudge", "redate", "keep", "fix", "unstick", "prototype", "roadmap")
PM_RULE_TO_ACTION = {
    "close": "close-project",
    "built": "mark-built",
    "nudge": "nudge-agent",
    "redate": "redate-phase",
    "keep": "mark-keep",
    "fix": "fix-source",
    "unstick": "unstick-feature",
    "prototype": "prototype-ask",
    "roadmap": "draft-roadmap",
}

PM_AGENT_KIND_TO_ACTION = {
    "roadmap": "draft-roadmap",
    "unstick": "unstick-feature",
    "build": "send-agent",
    "prototype": "prototype-ask",
    "fix": "fix-source",
    "drift": "send-agent",
    "unit": "send-agent",
}


class ActionBlocked(FactoryError):
    """An autonomous action that may not run now. level: "off", "ask" (an ask is open) or "held" (the owner said not now)."""

    def __init__(self, message, action=None, level=None, ask_id=None):
        super().__init__(message)
        self.action = action
        self.level = level
        self.ask_id = ask_id


def validate_action(action):
    """Return the catalogue entry for action, or raise FactoryError if unknown."""
    if not isinstance(action, str) or action not in ACTION_BY_ID:
        raise FactoryError(f"unknown action {action!r}: use {', '.join(ACTION_IDS)}")
    return ACTION_BY_ID[action]


def validate_level(lvl):
    """Return normalized level ('allowed'|'ask'|'off'), or raise FactoryError."""
    if not isinstance(lvl, str) or lvl not in LEVELS:
        raise FactoryError(f"bad level {lvl!r}: use {', '.join(LEVELS)}")
    return lvl


def _all_ask():
    return dict.fromkeys(UNLOCKED, "ask")


def _clean_map(raw):
    """One scope's {action: level}. Anything unrecognised reads as "ask": a bad value for its action, a scope that is
    not an object or names an unknown action for every action of that scope."""
    if not isinstance(raw, dict) or set(raw) - set(ACTION_BY_ID):
        return _all_ask()
    return {k: v if v in LEVELS else "ask" for k, v in raw.items() if not ACTION_BY_ID[k]["locked"]}


def _legacy_pm():
    """{action: level} that pm.json's old `auto.off` rules turn into, read until config.json is migrated. A file that
    cannot be read raises (nothing runs, nothing is marked migrated); a value of another shape reads as "ask"."""
    st = store.read("pm.json", {})  # raises on invalid JSON
    if not isinstance(st, dict):
        raise FactoryError(f"{store.path('pm.json')} is not a JSON object: fix or restore it before factory acts alone")
    auto = st.get("auto", {})
    off = auto.get("off", []) if isinstance(auto, dict) else None
    out = {}
    if not isinstance(off, list) or any(r not in PM_RULE_TO_ACTION for r in off):
        out = dict.fromkeys(PM_RULE_TO_ACTION.values(), "ask")
    out.update({PM_RULE_TO_ACTION[r]: "off" for r in (off if isinstance(off, list) else []) if r in PM_RULE_TO_ACTION})
    return out


def load(cfg=None):
    """The normalized policy {global, products, projects} from config.json. Until a write stores it with `migrated`,
    pm.json's old off rules are folded into global."""
    cfg = config.load() if cfg is None else cfg
    raw = cfg.get("levels", {})
    if not isinstance(raw, dict) or not all(isinstance(raw.get(k, {}), dict) for k in SCOPES):
        return {"global": _all_ask(), "products": {}, "projects": {}}
    pol = {"global": _clean_map(raw.get("global", {})),
           **{k: {sid: _clean_map(m) for sid, m in raw.get(k, {}).items()} for k in SCOPES[1:]}}
    if raw.get("migrated") is not True:
        for action, lvl in _legacy_pm().items():
            pol["global"].setdefault(action, lvl)
    return pol


def product_for_project(project):
    """The product key of a project id, or None when there is no such project."""
    return next((p.get("product") for p in store.projects() if p.get("id") == project), None) if project else None


def _own(action, product, project, pol):
    """(level, source) set for this action itself: project > product > global > default."""
    for source, level_map in (("project", pol["projects"].get(project)), ("product", pol["products"].get(product)),
                              ("global", pol["global"])):
        if level_map and action in level_map:
            return level_map[action], source
    return ACTION_BY_ID[action]["default"], "default"


def resolve(action, product=None, project=None, pol=None):
    """An action's effective level and where it comes from. Locks always win; a child action (unstick-feature) is
    never looser than its parent."""
    act = validate_action(action)
    if project and product is None:
        product = product_for_project(project)
    if act["locked"]:
        level_, source = "ask", "locked"
    else:
        pol = load() if pol is None else pol
        level_, source = _own(action, product, project, pol)
        if parent := act.get("parent"):
            up = resolve(parent, product, project, pol)
            if RANK[up["level"]] > RANK[level_]:
                level_, source = up["level"], up["source"]
    return {"action": action, "level": level_, "source": source, "locked": act["locked"],
            "override": source in ("project", "product"), "default": act["default"], "product": product, "project": project}


def level(action, product=None, project=None):
    """The effective level ('allowed'|'ask'|'off') of action at the given scope."""
    return resolve(action, product=product, project=project)["level"]


def _validate_scope(product, project):
    if product and project:
        raise FactoryError("pass --product or --project, not both")
    if product:
        prods = store.products()
        if prods and product not in prods:
            raise FactoryError(f"no product {product!r} (see: factory product list)")
    if project:
        if store.projects():
            store.find_project(project)


def loosened(old, new):
    """The first "action (scope)" whose level is looser in new than in old, or None."""
    scopes = [("global", None, None)]
    scopes += [(f"product {p}", p, None) for p in sorted({*old["products"], *new["products"]})]
    scopes += [(f"project {x}", product_for_project(x), x) for x in sorted({*old["projects"], *new["projects"]})]
    for name, product, project in scopes:
        for action in UNLOCKED:
            if RANK[_own(action, product, project, new)[0]] < RANK[_own(action, product, project, old)[0]]:
                return f"{action} ({name})"
    return None


def _without_override(action, product, project, pol):
    """Effective level that (product, project) gets for action without an override at that exact scope."""
    scope_key = "projects" if project else "products"
    sid = project or product
    stripped = {**pol, scope_key: {**pol[scope_key], sid: {k: v for k, v in pol[scope_key].get(sid, {}).items() if k != action}}}
    return resolve(action, product=product, project=project, pol=stripped)["level"]


def refuse_loosening(old, new, by):
    """Only the owner (a click on the page: by="owner") loosens a level. The CLI, which agents run too, only tightens."""
    if by == "owner":
        return
    if what := loosened(old, new):
        raise FactoryError(f"refused: this loosens {what}. The CLI only tightens a level (allowed -> ask -> off): "
                           "loosen it on the dashboard (Settings > Policies > Action levels)")
    for scope_key, label, prod_fn in (
        ("products", "product", lambda s: (s, None)),
        ("projects", "project", lambda s: (product_for_project(s), s)),
    ):
        for sid in sorted(new[scope_key]):
            prod, proj = prod_fn(sid)
            old_map = old[scope_key].get(sid, {})
            for action, lvl in sorted(new[scope_key][sid].items()):
                if action in LOCKED_ACTIONS:
                    continue
                base = _without_override(action, prod, proj, new)
                if action not in old_map:
                    if RANK[lvl] <= RANK[base]:
                        raise FactoryError(f"refused: {action} ({label} {sid}) is already {base}: nothing to tighten")
                elif RANK[lvl] < RANK[base] and RANK[base] > RANK[_without_override(action, prod, proj, old)]:
                    raise FactoryError(f"refused: tightening {action} leaves looser override ({label} {sid}) at {lvl}: "
                                       "use `factory levels set` to tighten child overrides too")


def _children(action):
    return [c["id"] for c in INTERNAL if c["parent"] == action]


def _tighten_one(level_map, act, lvl):
    """Raise level_map[act] to lvl when it is looser; True when it changed."""
    if act in level_map and RANK[level_map[act]] < RANK[lvl]:
        level_map[act] = lvl
        return True
    return False


def _tighten_children(pol, action, lvl, product=None):
    """Tighten any child overrides for action that are looser than lvl; return their scope labels."""
    tightened = []
    for act in (action, *_children(action)):  # a child action is never looser
        tag = "" if act == action else f" ({act})"
        for p in sorted(pol["products"]):
            if (product is None or (act != action and p == product)) and _tighten_one(pol["products"][p], act, lvl):
                tightened.append(f"product {p}{tag}")
        for x in sorted(pol["projects"]):
            if (product is None or product_for_project(x) == product) and _tighten_one(pol["projects"][x], act, lvl):
                tightened.append(f"project {x}{tag}")
    return tightened


def _scope_info(product=None, project=None):
    """Return (scope_type, scope_id, scope_key) for global, product, or project scope."""
    if project:
        return "project", project, f"project:{project}"
    if product:
        return "product", product, f"product:{product}"
    return "global", None, "global"


def _earned_read():
    """Normalized earned-autonomy history {events, downgrades, dismissed} from EARNED_REL."""
    raw = store.read(EARNED_REL, {})
    if not isinstance(raw, dict):
        return {"events": [], "downgrades": {}, "dismissed": {}}
    return {
        "events": [e for e in raw.get("events", []) if isinstance(e, dict)],
        "downgrades": {k: dict(v) for k, v in raw.get("downgrades", {}).items() if isinstance(v, dict)}
        if isinstance(raw.get("downgrades"), dict) else {},
        "dismissed": {k: dict(v) for k, v in raw.get("dismissed", {}).items() if isinstance(v, dict)}
        if isinstance(raw.get("dismissed"), dict) else {},
    }


def _ack_earned_locked(action, product=None, project=None):
    """Acknowledge any active downgrade and clear dismissal when an action moves to allowed. Caller holds store.lock()."""
    earned = _earned_read()
    key = f"{_scope_info(product, project)[2]}::{action}"
    changed = False
    if key in earned["downgrades"] and not earned["downgrades"][key].get("ack"):
        earned["downgrades"][key]["ack"] = True
        changed = True
    if key in earned["dismissed"]:
        earned["dismissed"].pop(key, None)
        changed = True
    if changed:
        store.write(EARNED_REL, earned)


def _change_locked(mutate, by):
    """Apply mutate(policy) while holding store.lock(), refusing non-owner loosening."""
    cfg = config.load()
    old, new = load(cfg), load(cfg)
    mutate(new)
    refuse_loosening(old, new, by)
    cfg["levels"] = {"global": new["global"], **{k: {s: m for s, m in new[k].items() if m} for k in SCOPES[1:]},
                     "migrated": True}
    store.write(config.CONFIG_REL, cfg)
    return new


def _change(mutate, by, on_stored=None):
    """Apply mutate(policy) under store.lock(), refusing a loosening that is not the owner's, and store the result."""
    with store.lock():
        new = _change_locked(mutate, by)
        if on_stored is not None:
            on_stored(new)
    return new


def set_level(action, lvl, product=None, project=None, by="pm"):
    """Set action's level at global, product, or project scope. Locked actions cannot leave 'ask'."""
    act = validate_action(action)
    lvl = validate_level(lvl)
    _validate_scope(product, project)
    if act["locked"]:
        raise FactoryError(f"action {action!r} is locked at 'ask': {act['lockWhy']}")

    tightened = []

    def mutate(pol):
        if project:
            if by != "owner":
                cur = resolve(action, project=project, pol=pol)["level"]
                if RANK[lvl] == RANK[cur]:
                    raise FactoryError(f"refused: {action} (project {project}) is already {cur}: nothing to tighten")
                own = pol["projects"].get(project, {})  # a child's looser override at this same project tightens with it
                tightened.extend(f"project {project} ({c})" for c in _children(action) if _tighten_one(own, c, lvl))
            pol["projects"].setdefault(project, {})[action] = lvl
        elif product:
            if by != "owner":
                cur = resolve(action, product=product, pol=pol)["level"]
                tightened.extend(_tighten_children(pol, action, lvl, product=product))
                if RANK[lvl] == RANK[cur] and not tightened:
                    raise FactoryError(f"refused: {action} (product {product}) is already {cur}: nothing to tighten")
            pol["products"].setdefault(product, {})[action] = lvl
        else:
            pol["global"][action] = lvl
            if by != "owner":
                tightened.extend(_tighten_children(pol, action, lvl))

    def after(_pol):
        if lvl == "allowed":
            _ack_earned_locked(action, product=product, project=project)

    res = resolve(action, product=product, project=project, pol=_change(mutate, by, on_stored=after))
    if tightened:
        res["tightened"] = tightened
    return res


def reset_level(action, product=None, project=None, by="pm"):
    """Remove an override at product/project scope, or reset global scope back to default."""
    act = validate_action(action)
    _validate_scope(product, project)
    if act["locked"]:
        raise FactoryError(f"action {action!r} is locked at 'ask': {act['lockWhy']}")

    def mutate(pol):
        if project or product:
            pol["projects" if project else "products"].get(project or product, {}).pop(action, None)
        else:
            pol["global"][action] = act["default"]

    def after(pol):
        if resolve(action, product=product, project=project, pol=pol)["level"] == "allowed":
            _ack_earned_locked(action, product=product, project=project)

    return resolve(action, product=product, project=project, pol=_change(mutate, by, on_stored=after))


def reset_all(product=None, project=None, by="pm"):
    """Remove all action overrides at the given product or project scope (removing an override loosens: owner only)."""
    if not product and not project:
        raise FactoryError("pass product or project")
    _validate_scope(product, project)

    def mutate(pol):
        pol["projects" if project else "products"].pop(project or product, None)

    def after(pol):
        for aid in UNLOCKED:
            if resolve(aid, product=product, project=project, pol=pol)["level"] == "allowed":
                _ack_earned_locked(aid, product=product, project=project)

    _change(mutate, by, on_stored=after)


def set_pm_rules(on=(), off=(), by="pm"):
    """Set the global levels behind `factory pm auto` rules: on -> allowed, off -> off."""
    def mutate(pol):
        pol["global"].update({PM_RULE_TO_ACTION[r]: "allowed" for r in on})
        for r in off:
            action = PM_RULE_TO_ACTION[r]
            pol["global"][action] = "off"
            if by != "owner":
                _tighten_children(pol, action, "off")

    _change(mutate, by)


def _pm_did_action(kind):
    if kind in ("keep", "close", "built", "nudge", "redate"):
        return PM_RULE_TO_ACTION[kind]
    if kind == "relaunch":
        return "relaunch-agent"
    return PM_AGENT_KIND_TO_ACTION.get(kind)


def _record_trouble(kind, action, reason, *, product=None, project=None, target=None, now=None):
    """Record an undo or incident for action, and auto-downgrade to 'ask' when it was 'allowed'."""
    act = validate_action(action)
    now = now or datetime.now(timezone.utc)
    if project and product is None:
        product = product_for_project(project)
    known_prods = store.products()
    known_projs = {p["id"] for p in store.projects()}
    if project and project not in known_projs:
        project = None
    if product and known_prods and product not in known_prods:
        product = None

    stamp = store.iso(now)
    prune_before = now - timedelta(days=EARNED_AUTONOMY["window_days"] * 2)
    downgraded = False
    down_scope = None

    with store.lock():
        earned = _earned_read()
        events = [e for e in earned["events"] if (ts := _when(e.get("at"))) is None or ts >= prune_before]
        event = {
            "kind": kind,
            "action": action,
            "product": product,
            "project": project,
            "target": target,
            "reason": str(reason or ""),
            "at": stamp,
        }
        events.append(event)
        earned["events"] = events

        pol = load()
        res = resolve(action, product=product, project=project, pol=pol)
        if res["level"] == "allowed" and not act["locked"]:
            src = res["source"]
            if src == "project" and project:
                down_type, down_id, down_key = "project", project, f"project:{project}"
            elif src == "product" and product:
                down_type, down_id, down_key = "product", product, f"product:{product}"
            else:
                down_type, down_id, down_key = "global", None, "global"

            def mutate(p):
                if down_type == "project":
                    own = p["projects"].get(down_id, {})
                    for c in _children(action):
                        _tighten_one(own, c, "ask")
                    p["projects"].setdefault(down_id, {})[action] = "ask"
                elif down_type == "product":
                    _tighten_children(p, action, "ask", product=down_id)
                    p["products"].setdefault(down_id, {})[action] = "ask"
                else:
                    p["global"][action] = "ask"
                    _tighten_children(p, action, "ask")

            _change_locked(mutate, "pm")
            earned["downgrades"][f"{down_key}::{action}"] = {
                "action": action,
                "scope": {"type": down_type, "id": down_id},
                "at": stamp,
                "reason": str(reason or f"Auto-downgraded from Allowed to Ask first after {kind}."),
                "trigger": kind,
                "ack": False,
            }
            event["downgraded"] = True
            downgraded = True
            down_scope = {"type": down_type, "id": down_id}

        store.write(EARNED_REL, earned)

    if downgraded:
        store.emit("levels.downgraded", action=action, trigger=kind, reason=str(reason or ""),
                   product=down_scope["id"] if down_scope["type"] == "product" else product,
                   project=down_scope["id"] if down_scope["type"] == "project" else project)
    else:
        store.emit(f"levels.{kind}", action=action, reason=str(reason or ""), product=product, project=project)
    return {"downgraded": downgraded, "action": action, "scope": down_scope}


def record_undo(action, reason, *, product=None, project=None, target=None, now=None):
    """Record an owner Undo for action and auto-downgrade to 'ask' when the action was 'allowed'."""
    return _record_trouble("undo", action, reason, product=product, project=project, target=target, now=now)


def record_incident(action, reason, *, product=None, project=None, target=None, now=None):
    """Record a failure/incident caused by action and auto-downgrade to 'ask' when the action was 'allowed'."""
    return _record_trouble("incident", action, reason, product=product, project=project, target=target, now=now)


def dismiss_upgrade(action, product=None, project=None, now=None):
    """Dismiss an earned-autonomy upgrade suggestion at this scope for EARNED_AUTONOMY['dismiss_days'] days."""
    act = validate_action(action)
    _validate_scope(product, project)
    if act["locked"]:
        raise FactoryError(f"action {action!r} is locked at 'ask': {act['lockWhy']}")
    now = now or datetime.now(timezone.utc)
    scope_type, scope_id, scope_key = _scope_info(product, project)
    with store.lock():
        earned = _earned_read()
        earned["dismissed"][f"{scope_key}::{action}"] = {
            "action": action,
            "scope": {"type": scope_type, "id": scope_id},
            "at": store.iso(now),
        }
        store.write(EARNED_REL, earned)
    return {"action": action, "scope": {"type": scope_type, "id": scope_id}, "dismissedAt": store.iso(now)}


def ack_downgrade(action, product=None, project=None):
    """Acknowledge a downgrade alert and keep the action at Ask first."""
    act = validate_action(action)
    _validate_scope(product, project)
    if act["locked"]:
        raise FactoryError(f"action {action!r} is locked at 'ask': {act['lockWhy']}")
    scope_type, scope_id, scope_key = _scope_info(product, project)
    with store.lock():
        earned = _earned_read()
        k = f"{scope_key}::{action}"
        if k in earned["downgrades"]:
            earned["downgrades"][k]["ack"] = True
            store.write(EARNED_REL, earned)
    return {"action": action, "scope": {"type": scope_type, "id": scope_id}, "ack": True}


def _ask_scope(item, proj_to_prod):
    """(product, project) scope of an inbox ask item."""
    if "level_product" in item or "level_project" in item:
        proj = item.get("level_project")
        prod = item.get("level_product") or (proj_to_prod.get(proj) if proj else None)
        return prod, proj
    proj = item.get("project")
    return (proj_to_prod[proj], proj) if proj in proj_to_prod else (None, None)


def earned_autonomy(pol=None, now=None):
    """Compute 30-day track records, owner-only upgrade suggestions, and active auto-downgrades per scope.
    Never modifies levels: upgrade suggestions only surface to the owner on the dashboard."""
    now = now or datetime.now(timezone.utc)
    pol = load() if pol is None else pol
    window_start = now - timedelta(days=EARNED_AUTONOMY["window_days"])
    dismiss_cutoff = now - timedelta(days=EARNED_AUTONOMY["dismiss_days"])

    products = store.products()
    projects = store.projects()
    proj_to_prod = {p["id"]: p.get("product") for p in projects}
    prod_ids = sorted({*products, *pol["products"]})
    proj_ids = sorted({p["id"] for p in projects} | set(pol["projects"]))

    def blank_stats():
        return {aid: {"approved": 0, "declined": 0, "undone": 0, "incidents": 0,
                      "bar": EARNED_AUTONOMY["min_approved"]} for aid in ACTION_BY_ID}

    stats_global = blank_stats()
    stats_prods = {pid: blank_stats() for pid in prod_ids}
    stats_projs = {xid: blank_stats() for xid in proj_ids}

    def bump(aid, bucket, prod, proj):
        stats_global[aid][bucket] += 1
        if prod and prod in stats_prods:
            stats_prods[prod][aid][bucket] += 1
        if proj and proj in stats_projs:
            stats_projs[proj][aid][bucket] += 1

    seen_app_global = set()
    seen_app_prods = {pid: set() for pid in prod_ids}
    seen_app_projs = {xid: set() for xid in proj_ids}

    def bump_approved(aid, tgt, prod, proj):
        if (aid, tgt) not in seen_app_global:
            seen_app_global.add((aid, tgt))
            stats_global[aid]["approved"] += 1
        if prod and prod in stats_prods and (aid, tgt) not in seen_app_prods[prod]:
            seen_app_prods[prod].add((aid, tgt))
            stats_prods[prod][aid]["approved"] += 1
        if proj and proj in stats_projs and (aid, tgt) not in seen_app_projs[proj]:
            seen_app_projs[proj].add((aid, tgt))
            stats_projs[proj][aid]["approved"] += 1

    box = store.inbox()
    answers = store.read("answers.json", {})
    if not isinstance(answers, dict):
        answers = {}
    for items in (box.get("items", []), box.get("resolved", [])):
        for item in items:
            if not isinstance(item, dict):
                continue
            aid = item.get("level_action")
            if aid not in ACTION_BY_ID:
                continue
            ans = _answer(item, answers)
            choice = ans.get("choice")
            if choice == "approve":
                ts = _when(ans.get("at") or item.get("resolvedAt") or item.get("at"))
                if ts is None or ts < window_start:
                    continue
                if not item.get("level_used") and (now - ts) >= timedelta(days=APPROVAL_DAYS):
                    continue  # approval expired unused
                prod, proj = _ask_scope(item, proj_to_prod)
                lk = str(item.get("level_key") or "")
                tgt = lk[len(aid) + 1:] if lk.startswith(f"{aid}:") else (lk or item.get("id"))
                bump_approved(aid, tgt, prod, proj)
            elif choice:
                ts = _when(ans.get("at") or item.get("resolvedAt") or item.get("at"))
                if ts is None or ts < window_start:
                    continue
                prod, proj = _ask_scope(item, proj_to_prod)
                bump(aid, "declined", prod, proj)

    earned = _earned_read()
    seen_undos = set()
    for ev in earned["events"]:
        aid, kind = ev.get("action"), ev.get("kind")
        if aid not in ACTION_BY_ID or kind not in ("undo", "incident"):
            continue
        ts = _when(ev.get("at"))
        if ts is None or ts < window_start:
            continue
        prod, proj = ev.get("product"), ev.get("project")
        if proj and prod is None:
            prod = proj_to_prod.get(proj)
        bump(aid, "undone" if kind == "undo" else "incidents", prod, proj)
        if kind == "undo":
            seen_undos.add((aid, ev.get("target"), ev.get("at")))

    from . import pm
    try:
        st = pm.state()
    except Exception:
        st = None
    if isinstance(st, dict):
        for run in st.get("runs") or []:
            if not isinstance(run, dict):
                continue
            for e in pm._entries(run, "did"):
                try:
                    undone_at = e.get("undone")
                    if not undone_at:
                        continue
                    ts = _when(undone_at)
                    if ts is None or ts < window_start:
                        continue
                    kind, target = e.get("kind"), e.get("target")
                    aid = _pm_did_action(kind)
                    if aid not in ACTION_BY_ID or (aid, target, undone_at) in seen_undos:
                        continue
                    prod, proj = _pm_entry_scope(pm, st, e, kind, target)
                    if proj and prod is None:
                        prod = proj_to_prod.get(proj)
                    bump(aid, "undone", prod, proj)
                    seen_undos.add((aid, target, undone_at))
                except Exception:
                    continue

    def scope_view(scope_type, scope_id, scope_key, sc_stats):
        prod = scope_id if scope_type == "product" else (proj_to_prod.get(scope_id) if scope_type == "project" else None)
        proj = scope_id if scope_type == "project" else None
        downs = []
        for drec in earned["downgrades"].values():
            sc = drec.get("scope") or {}
            if sc.get("type") != scope_type or sc.get("id") != scope_id or drec.get("ack"):
                continue
            aid = drec.get("action")
            if aid not in ACTION_BY_ID or ACTION_BY_ID[aid]["locked"]:
                continue
            if resolve(aid, product=prod, project=proj, pol=pol)["level"] != "ask":
                continue
            downs.append({
                "action": aid,
                "at": drec.get("at") or "",
                "reason": drec.get("reason") or "",
                "trigger": drec.get("trigger") or "undo",
            })
        down_ids = {d["action"] for d in downs}
        ups = []
        for aid, act in ACTION_BY_ID.items():
            if act["locked"] or aid in down_ids:
                continue
            if resolve(aid, product=prod, project=proj, pol=pol)["level"] != "ask":
                continue
            if (parent := act.get("parent")) and resolve(parent, product=prod, project=proj, pol=pol)["level"] != "allowed":
                continue
            st_row = sc_stats[aid]
            if not (
                st_row["approved"] >= EARNED_AUTONOMY["min_approved"]
                and st_row["declined"] <= EARNED_AUTONOMY["max_declined"]
                and st_row["undone"] <= EARNED_AUTONOMY["max_undone"]
                and st_row["incidents"] <= EARNED_AUTONOMY["max_incidents"]
            ):
                continue
            dis = earned["dismissed"].get(f"{scope_key}::{aid}")
            if dis and (d_ts := _when(dis.get("at"))) and d_ts >= dismiss_cutoff:
                continue
            ups.append({
                "action": aid,
                "from": "ask",
                "to": "allowed",
                "approved": st_row["approved"],
                "declined": st_row["declined"],
                "undone": st_row["undone"],
                "incidents": st_row["incidents"],
                "reason": (f"{st_row['approved']} approved, {st_row['declined']} declined, "
                           f"{st_row['undone']} undone in {EARNED_AUTONOMY['window_days']} days."),
            })
        return {"stats": sc_stats, "upgrades": ups, "downgrades": downs}

    return {
        "thresholds": dict(EARNED_AUTONOMY),
        "scopes": {
            "global": scope_view("global", None, "global", stats_global),
            "products": {pid: scope_view("product", pid, f"product:{pid}", stats_prods[pid]) for pid in prod_ids},
            "projects": {xid: scope_view("project", xid, f"project:{xid}", stats_projs[xid]) for xid in proj_ids},
        },
    }


def _pm_entry_scope(pm_mod, st, e, kind, target):
    """Resolve (product, project) for a pm.json did entry using stored scope before pm._agent_scope."""
    sent = st.get("sent") if isinstance(st.get("sent"), dict) else {}
    sent_as = kind
    if kind == pm_mod.RELAUNCH_KIND:  # scope it as the send it relaunched: sent key relaunch:<kind>:<target>
        sent_as = next((p[1] for k in sent if len(p := k.split(":", 2)) == 3 and p[0] == kind and p[2] == target), kind)
    sent_rec = sent.get(f"{sent_as}:{target}")
    scope = e.get("scope") or (sent_rec.get("scope") if isinstance(sent_rec, dict) else None)
    if isinstance(scope, (list, tuple)) and len(scope) == 2:
        return scope[0], scope[1]
    return pm_mod._agent_scope(sent_as, target)


def _pm_summary():
    """For the levels page: the PM's caps and today's use, and what it did alone that can still be undone
    (pm.UNDO_DAYS days), newest first. An unreadable pm.json is said so, not shown as defaults."""
    from . import pm  # here, not at the top: pm imports this module
    now = datetime.now(timezone.utc)
    try:
        st = pm.state()
    except FactoryError as e:
        return {"pm": None, "did": [], "pmError": str(e)}
    auto = pm.auto_view(st, now)
    since = now - timedelta(days=pm.UNDO_DAYS)
    earned = _earned_read()
    down_undos = {(ev.get("action"), ev.get("target"), ev.get("at"))
                  for ev in earned["events"] if ev.get("kind") == "undo" and ev.get("downgraded")}
    down_alerts = {(d.get("action"), d.get("at"))
                   for d in earned["downgrades"].values() if d.get("trigger") == "undo"}
    did = []
    for run in reversed(st["runs"]):
        if not isinstance(run, dict) or (pm._ts(run.get("at")) or since) < since:  # what pm.undo accepts
            continue
        for e in reversed(pm._entries(run, "did")):
            kind, target = e.get("kind"), e["target"]
            if not isinstance(kind, str) or not isinstance(e.get("title"), str):
                continue
            product, project = _pm_entry_scope(pm, st, e, kind, target)
            aid = _pm_did_action(kind)
            undone = e.get("undone")
            triggered = bool(undone and aid and ((aid, target, undone) in down_undos or (aid, undone) in down_alerts))
            did.append({"kind": kind, "target": target, "title": e["title"], "why": str(e.get("why") or ""),
                        "at": e.get("at") or run.get("at") or "", "thread": e.get("thread"), "undone": undone,
                        "triggeredDowngrade": triggered, "product": product, "project": project})
    return {"pm": {k: auto[k] for k in ("cap", "busy", "usedToday")}, "did": did, "pmError": None}


def view(product=None, project=None, now=None):
    """Resolved view of the catalogue at the given scope; an internal action sits under its parent row (`sub`)."""
    _validate_scope(product, project)
    if project and product is None:
        product = product_for_project(project)
    pol = load()
    rows = []
    counts = {"allowed": 0, "ask": 0, "off": 0, "locked": 0}
    for act in ACTIONS:
        res = resolve(act["id"], product=product, project=project, pol=pol)
        counts[res["level"]] += 1
        counts["locked"] += act["locked"]
        row = {**{k: act[k] for k in ("id", "group", "name", "desc", "hook", "default", "locked", "enforced")},
               **{k: res[k] for k in ("level", "source", "override")},
               "note": _note(act)}
        row["sub"] = [{"id": c["id"], "name": c["name"], "level": resolve(c["id"], product, project, pol)["level"],
                       "note": f"{c['desc']} Never looser than {act['name']}."} for c in INTERNAL if c["parent"] == act["id"]]
        rows.append(row)
    scope_type = "project" if project else "product" if product else "global"
    earned_all = earned_autonomy(pol=pol, now=now)
    earned_scope = (earned_all["scopes"]["projects"].get(project) if project
                    else earned_all["scopes"]["products"].get(product) if product
                    else earned_all["scopes"]["global"])
    return {
        "scope": {"type": scope_type, "product": product, "project": project},
        "groups": [dict(g) for g in GROUPS],
        "actions": rows,
        "counts": counts,
        "earned": {"thresholds": earned_all["thresholds"], **(earned_scope or {"stats": {}, "upgrades": [], "downgrades": []})},
    }


def data(warnings=None, now=None):
    """Build-time data block for the owner dashboard (never included in public_view)."""
    catalogue = [{**a, "note": _note(a)} for a in ACTIONS]
    try:
        pol = load()
        products = store.products()
        projects = store.projects()

        def at(product=None, project=None):
            return {a: resolve(a, product=product, project=project, pol=pol) for a in ACTION_BY_ID}

        top = at()
        return {
            "groups": [dict(g) for g in GROUPS],
            "actions": catalogue,
            "internal": [dict(a) for a in INTERNAL],
            "global": {a: top[a]["level"] for a in ACTION_IDS},
            "overrides": {"products": pol["products"], "projects": pol["projects"]},
            "resolved": {
                "global": top,
                "products": {pid: at(product=pid) for pid in sorted(products)},
                "projects": {p["id"]: at(product=p.get("product"), project=p["id"]) for p in projects},
            },
            "earned": earned_autonomy(pol=pol, now=now),
            **_pm_summary(),
            "error": None,
        }
    except Exception as e:
        msg = str(e) or type(e).__name__
        if warnings is not None:
            warnings.append(f"levels: {msg}")
        return {
            "groups": [dict(g) for g in GROUPS],
            "actions": catalogue,
            "internal": [dict(a) for a in INTERNAL],
            "global": {a: "ask" for a in ACTION_IDS},  # an unreadable policy never shows as allowed
            "overrides": {"products": {}, "projects": {}},
            "resolved": {"global": {}, "products": {}, "projects": {}},
            "earned": None,
            "pm": None,
            "did": [],
            "pmError": None,
            "error": msg,
        }


# ---------- the gate ----------

def _anchor_project(project=None, product=None):
    """A visible project id to hang an ask on, falling back cleanly in minimal test states."""
    projs = store.projects()
    if project:
        match = next((p for p in projs if p.get("id") == project), None)
        if match is not None and not store.why_hidden(match):
            return project
        if match is None and not projs:
            return project
    shown = [p for p in projs if not p.get("closedAt") and not store.why_hidden(p)]
    cand = next((p["id"] for p in shown if product and p.get("product") == product), None) or (shown[0]["id"] if shown else None)
    return cand or project or config.get("supervisor.project") or (projs[0]["id"] if projs else None) or product or "factory"


def _when(s):
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _answer(item, answers):
    a = answers.get(item.get("id")) or item.get("answer")
    return a if isinstance(a, dict) else {}


def _newest(key):
    """(the newest ask filed under key, open or resolved, and whether it is still open) or (None, False)."""
    box = store.inbox()
    found = [(it, is_open) for name, is_open in (("items", True), ("resolved", False))
             for it in box.get(name, []) if isinstance(it, dict) and it.get("level_key") == key]
    seq = lambda x: int(str(x[0].get("id", "a0"))[1:] or 0)
    return max(found, key=seq, default=(None, False))


def _ask_state(item, is_open, now):
    """"waiting", "approved", "held", or None when the ask is spent and a new one is due. Only the owner's own
    "approve" approves: a recommendation, a note or a closed ask never does."""
    if item is None or item.get("level_used"):
        return None
    ans = _answer(item, store.read("answers.json", {}))
    choice = ans.get("choice")
    if not choice and is_open:
        return "waiting"
    when = _when(ans.get("at") or item.get("resolvedAt"))
    age = now - when if when else timedelta(0)
    if choice == "approve":
        return "approved" if when and age < timedelta(days=APPROVAL_DAYS) else None
    return "held" if age < timedelta(days=SKIP_DAYS) else None


def peek(action, target, product=None, project=None, now=None):
    """What the gate would do, changing nothing: "allowed", "off", "approved", "waiting", "held" or "ask" (it would file one)."""
    lvl = resolve(action, product=product, project=project)["level"]
    if lvl != "ask":
        return lvl
    item, is_open = _newest(f"{action}:{target}")
    return _ask_state(item, is_open, now or datetime.now(timezone.utc)) or "ask"


def open_asks(prefix):
    """The keys with this prefix whose ask still waits on the owner."""
    answers = store.read("answers.json", {})
    return {it["level_key"] for it in store.inbox().get("items", [])
            if isinstance(it, dict) and str(it.get("level_key", "")).startswith(prefix) and not _answer(it, answers)}


def ask_live(key, now):
    """True while the newest ask under key still waits on the owner, or is approved and not used yet."""
    return _ask_state(*_newest(key), now) in ("waiting", "approved")


def log_skip(action, target, why, product=None, project=None, now=None):
    """Record a skipped autonomous action (level 'off') in the event log, once per target per day."""
    validate_action(action)
    if project and product is None:
        product = product_for_project(project)
    day = (now or datetime.now(timezone.utc)).date().isoformat()
    key = f"{action}:{target}"
    with store.lock():
        seen = store.read(SKIPS_REL, {})
        seen = {k: v for k, v in seen.items() if v == day} if isinstance(seen, dict) else {}
        if key in seen:
            return None
        store.write(SKIPS_REL, {**seen, key: day})
    return store.emit("levels.skipped", action=action, target=target, why=why, product=product, project=project)


def check_in(action, target, *, project=None, product=None, title=None, context="", now=None, consume=True, extra=None):
    """gate() without the body: log the skip, file the ask, or (consume) use up an approval. Returns (verdict, ask id).
    Takes store.lock(): never call it while holding that lock."""
    now = now or datetime.now(timezone.utc)
    act = validate_action(action)
    if project and product is None:
        product = product_for_project(project)
    key = f"{action}:{target}"
    lvl = resolve(action, product=product, project=project)["level"]
    if lvl == "off":
        log_skip(action, target, f"{action} is off", product=product, project=project, now=now)
        return "off", None
    with store.lock():
        item, is_open = _newest(key)
        if lvl == "allowed":
            if is_open and not _answer(item, store.read("answers.json", {})):
                store.close_item(item["id"], store.iso(now))  # the level was loosened: the question is moot
            return "allowed", None
        state = _ask_state(item, is_open, now)
        if state == "approved" and consume:
            _mark_used(item["id"], store.iso(now), now)
        if state:
            if state == "held" and is_open:
                store.close_item(item["id"], store.iso(now))  # answered: it is the owner's no, not an open question
            return state, item["id"]
        if is_open:
            store.close_item(item["id"], store.iso(now))  # a stale approval or an ended hold: ask afresh
        item = store.insert_ask_item(
            _anchor_project(project=project, product=product), "action",
            (title or f"Approve: {act['name']}")[:80], act["name"],
            f"{context}\nApprove runs this once, the next time factory tries it (within {APPROVAL_DAYS} days; a command "
            f"you ran yourself needs running again). Not now holds it for {SKIP_DAYS} days.".strip(),
            [["approve", "Approve"], ["notnow", "Not now"]], None,
            f"The level of {action} is ask first.", SENDER, None, at=store.iso(now),
            extra={"level_key": key, "level_action": action, **(extra or {}),
                   **({"level_product": product} if product is not None else {}),
                   **({"level_project": project} if project is not None else {})})
        return "ask", item["id"]


def _mark_used(item_id, at, now):
    """Move an approved ask to the decision log and mark its approval used (or, at=None, hand it back). Caller holds
    store.lock()."""
    if any(it.get("id") == item_id for it in store.inbox()["items"]):
        store.close_item(item_id, store.iso(now))
    box = store.inbox()
    for it in box["resolved"]:
        if it.get("id") == item_id:
            it.pop("level_used", None) if at is None else it.__setitem__("level_used", at)
    store.write("inbox.json", box)


@contextmanager
def gate(action, target, *, project=None, product=None, title=None, context="", now=None, by="pm", extra=None):
    """The one check before an autonomous write; run the write in the body. by="owner" (the owner's own click) is never
    blocked. Yields who the action runs as: "pm" (allowed) or "owner" (the owner approved its ask: one use, handed back
    when the body raises). Otherwise raises ActionBlocked; at "ask" one item per action and target is filed."""
    if by == "owner":
        yield "owner"
        return
    now = now or datetime.now(timezone.utc)
    verdict, ask_id = check_in(action, target, project=project, product=product, title=title, context=context, now=now, extra=extra)
    if verdict == "allowed":
        yield "pm"
    elif verdict == "approved":
        try:
            yield "owner"
        except BaseException:
            with store.lock():
                _mark_used(ask_id, None, now)
            raise
    elif verdict == "off":
        raise ActionBlocked(f"{action} is off for {target}", action=action, level="off")
    elif verdict == "held":
        raise ActionBlocked(f"{action} is held: not approved on ask {ask_id}", action=action, level="held", ask_id=ask_id)
    else:
        raise ActionBlocked(f"{action} requires approval (ask {ask_id})", action=action, level="ask", ask_id=ask_id)
