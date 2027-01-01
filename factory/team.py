"""Who is calling the dashboard, and which writes each role may do.

People come from config `team.people`, one entry per person, so no name or email is ever in code:
  {"<id>": {"email": "...", "name": "...", "role": "owner" | "member" | "viewer",
            "projects": {"<project id>": "pm" | "reviewer" | "viewer"},
            "notify": "inbox" | "digest" | "instant", "digest_time": "08:00" | "09:00" | "17:00",
            "status": "active" | "invited", "invitedAt": "<iso>", "invitedBy": "<person id>"}}
A viewer reads everything in the instance and answers, sends and hands back nothing. An invited entry already works as a
login: the person's first request makes it active (accept).
With no `team` in the config the install has a single owner: whoever passes the login, as before.
With several instances (store.instances()), a home with no team grants no login anything. Once
there is a team, no config command empties or removes it: that would hand every login the owner's rights.

Identity is the email inside the verified Cloudflare Access JWT (access_jwt.py), never a plain request
header. A request from this machine with the ?k= key is the owner (the CLI, agents and cron jobs), so a
bad team config cannot lock the owner out.

RULES names every POST route of serve.py. A route with no rule there is refused for everyone.

view() and save() are the Team screen: GET and POST /api/team.
"""
import copy
from typing import NamedTuple

from . import config, store

ORG_ROLES = ("owner", "member", "viewer")
STATUSES = ("active", "invited")
OWNER_NEEDED = "An instance needs at least one owner."
PROJECT_ROLES = ("pm", "reviewer", "viewer")
NOTIFY = ("inbox", "digest", "instant")  # how a person hears about asks that wait on them (notify.py sends it)
DIGEST_TIMES = ("08:00", "09:00", "17:00")  # UTC, weekdays


class Who(NamedTuple):
    owner: bool = False
    id: str = ""  # the key in team.people; "" for someone who is not on the team
    name: str = ""
    email: str = ""
    pm: frozenset = frozenset()  # ids of the projects this person manages
    service: bool = False  # an Access service token: a machine, not a person
    worker: bool = False  # an autopilot worker finishing an item sent to it (delegate.done); never a login
    role: str = ""  # the org role of a person on the team ("" for the machine, a service or a stranger)
    invited: bool = False  # still `status: invited` in the config: accept() makes it active on the first request


OWNER = Who(owner=True)  # this machine, or whoever passes the login while no people are configured
SERVICE = Who(service=True)
NOBODY = Who()


def _email(value):
    """A login email in comparable form, or "". ASCII only: lower() folds some other letters onto ASCII ones."""
    if not isinstance(value, str) or not value.isascii():
        return ""
    value = value.strip().lower()
    local, at, domain = value.partition("@")
    return value if local and at and domain and "@" not in domain and value.isprintable() and " " not in value else ""


def parse(team):
    """The `team` config value as (people, problems). people is None when no people are configured. A broken
    entry grants nothing and the others still count, so a mistake never makes anyone an owner."""
    if team is None:
        return None, []
    if not isinstance(team, dict):
        return [], ["team must be an object"]
    problems = [f"team.{k} is not a known key" for k in team if k != "people"]
    if not isinstance(team.get("people"), dict) or not team["people"]:
        return [], problems + ["team.people must be an object with one entry per person"]
    people = []
    for pid, entry in team["people"].items():
        at = f"team.people.{pid}"
        if not isinstance(entry, dict):
            problems.append(f"{at} must be an object")
            continue
        problems += [f"{at}.{k} is not a known key" for k in entry
                     if k not in ("email", "name", "role", "projects", "notify", "digest_time", "status", "invitedAt", "invitedBy")]
        email, role, projects = _email(entry.get("email")), entry.get("role", "member"), entry.get("projects", {})
        if not email:
            problems.append(f"{at}.email must be an email address (ASCII)")
            continue
        if role not in ORG_ROLES:
            problems.append(f"{at}.role must be one of {', '.join(ORG_ROLES)}")
            continue
        status = entry.get("status", "active")
        if status not in STATUSES:
            problems.append(f"{at}.status must be one of {', '.join(STATUSES)}")
            continue
        if not isinstance(projects, dict):
            problems.append(f"{at}.projects must map a project id to a role")
            projects = {}
        problems += [f"{at}.projects.{k} must be one of {', '.join(PROJECT_ROLES)}"
                     for k, v in projects.items() if v not in PROJECT_ROLES]
        name = entry.get("name")
        if role == "viewer" and "pm" in projects.values():  # a PM answers items: a viewer answers none
            problems.append(f"{at} is a viewer, so it cannot be the PM of a project")
            projects = {k: v for k, v in projects.items() if v != "pm"}
        notify, when = entry.get("notify", NOTIFY[0]), entry.get("digest_time", DIGEST_TIMES[0])
        if notify not in NOTIFY:
            problems.append(f"{at}.notify must be one of {', '.join(NOTIFY)}")
            notify = NOTIFY[0]
        if when not in DIGEST_TIMES:
            problems.append(f"{at}.digest_time must be one of {', '.join(DIGEST_TIMES)}")
            when = DIGEST_TIMES[0]
        people.append({"id": pid, "email": email, "role": role,
                       "name": name.strip() if isinstance(name, str) and name.strip() else pid,
                       "projects": {k: v for k, v in projects.items() if v in PROJECT_ROLES},
                       "notify": notify, "digest_time": when, "status": status,
                       **{k: entry[k] for k in ("invitedAt", "invitedBy") if isinstance(entry.get(k), str)}})
    emails = [p["email"] for p in people]
    problems += [f"two people share the email of team.people.{p['id']}"
                 for i, p in enumerate(people) if p["email"] in emails[:i]]
    managers = {}
    for p in people:
        for project, role in p["projects"].items():
            if role == "pm":
                managers.setdefault(project, []).append(p)
    for project, found in managers.items():
        if len(found) > 1:  # which one is meant is a guess: neither manages it until the config says
            problems.append(f"project {project} has more than one pm: {', '.join(p['id'] for p in found)}")
            for p in found:
                del p["projects"][project]
    if not any(p["role"] == "owner" for p in people):
        problems.append('team.people needs at least one person with "role": "owner"')
    return people, problems


def check(cfg):
    """Refuse a config write that would leave the team broken, without an owner, or gone."""
    team = cfg.get("team")
    if team is None:  # an undo or a null: with no team every login is the owner again
        problems = ["a team cannot be removed; to keep it to one person, list only the owner in team.people"]
    else:
        problems = parse(team)[1]
    if problems:
        raise store.FactoryError("team config not saved: " + "; ".join(problems))


def person(email):
    """Who a verified login email is."""
    try:
        people = parse(config.get("team"))[0]
    except store.FactoryError:
        return NOBODY
    raw, email = email, _email(email)
    if people is None and store.instances() is not None:  # several instances: an instance with no team grants nobody anything
        return Who(email=email)
    if people is None:
        # the email: whoever adds the first person is added too. One _email() refuses is kept, so that save is
        # refused rather than leaving its own login off the new team
        return OWNER._replace(email=email or str(raw or "").strip())  # not lower(): it folds some letters onto ASCII
    found = [p for p in people if email and p["email"] == email]
    # an owner entry wins; any other duplicate is a guess about who this is, so it grants nothing
    hit = next((p for p in found if p["role"] == "owner"), found[0] if len(found) == 1 else None)
    if not hit:
        return Who(email=email)
    return Who(owner=hit["role"] == "owner", id=hit["id"], name=hit["name"], email=email, role=hit["role"],
               pm=frozenset(k for k, v in hit["projects"].items() if v == "pm"), invited=hit["status"] == "invited")


def has_owner():
    """True when this home's team has an owner."""
    return any(p["role"] == "owner" for p in parse(config.get("team"))[0] or [])


def reviewers(project_id):
    """Names of the people with the reviewer role on a project, each on one line: they go into agents' instructions."""
    try:
        people = parse(config.get("team"))[0]
    except store.FactoryError:
        return []
    return [" ".join(p["name"].split()) for p in people or [] if p["projects"].get(project_id) == "reviewer"]


# who may POST each route
OWNER_ONLY = "owner"
PROJECT_ASK = "owner, or a project's PM (then item by item: answer_refusal)"
PROJECT_TEAM = "owner, or a project's PM (then only that project's reviewers and viewers: save)"
SELF = "a person on the team, for their own notification choice (an owner: anyone's)"
MEMBER = "owner or a member (a member sends only an item that waits on them: delegate.send)"
HOLDER = "a person on the team, for an item the owner sent them (then item by item: answer_refusal, delegate.hand_back)"
ALERT = "owner, or the uptime monitor's service token"
MACHINE = "the pushing machine's own token, checked by the handler"
MACHINE_ROUTE = "/api/machines/{id}/agents"
SERVICE_REFUSAL = "a service token may only push machine agents or uptime alerts"

RULES = {
    "/api/alerts": ALERT,
    "/api/answers": PROJECT_ASK,
    "/api/ask": OWNER_ONLY,
    "/api/assign": OWNER_ONLY,
    "/api/autopilot": OWNER_ONLY,
    "/api/board": OWNER_ONLY,
    "/api/budget": OWNER_ONLY,
    "/api/bugs": OWNER_ONLY,
    "/api/control": OWNER_ONLY,
    "/api/packs": OWNER_ONLY,
    "/api/doctor": OWNER_ONLY,
    "/api/effort": OWNER_ONLY,
    "/api/features": OWNER_ONLY,
    "/api/github-access": OWNER_ONLY,
    "/api/growth": OWNER_ONLY,
    "/api/gtm": OWNER_ONLY,
    "/api/inbox/answer": HOLDER,
    "/api/inbox/handback": HOLDER,
    "/api/inbox/nudge": OWNER_ONLY,
    "/api/inbox/send": MEMBER,
    "/api/inbox/takeback": OWNER_ONLY,
    "/api/inbox/timeout": OWNER_ONLY,
    "/api/inbox/snooze": OWNER_ONLY,
    "/api/instances": OWNER_ONLY,  # and only on instance #1: serve.INSTANCE_LOCAL_POST leaves it out
    "/api/levels": OWNER_ONLY,
    "/api/messages": OWNER_ONLY,
    "/api/phones/confirm": OWNER_ONLY,
    "/api/phones/deny": OWNER_ONLY,
    "/api/phones/pair": OWNER_ONLY,
    "/api/phones/remove": OWNER_ONLY,
    "/api/pm": OWNER_ONLY,
    "/api/pm/talk": OWNER_ONLY,
    "/api/projects": OWNER_ONLY,
    "/api/proto-notes": OWNER_ONLY,
    "/api/protos": OWNER_ONLY,
    "/api/questions": OWNER_ONLY,
    "/api/queue": OWNER_ONLY,
    "/api/quota": OWNER_ONLY,
    "/api/release": OWNER_ONLY,
    "/api/review-routing": OWNER_ONLY,
    "/api/roadmap": OWNER_ONLY,
    "/api/shares": OWNER_ONLY,
    "/api/starter": OWNER_ONLY,
    "/api/supervisor": OWNER_ONLY,
    "/api/support-outputs": OWNER_ONLY,
    "/api/team": PROJECT_TEAM,
    "/api/team/notify": SELF,
    "/api/uploads": OWNER_ONLY,
    MACHINE_ROUTE: MACHINE,
}


def _refused(who, allowed):
    if who.id:
        return f"{who.name}, only {allowed} can do this"
    return f"{who.email or 'this login'} is not on the team, so the dashboard is read-only for you"


def refusal(who, route):
    """Why `who` may not POST to route, or None."""
    rule = RULES.get(route)
    if rule is None:
        return f"{route} has no role rule, so nobody may call it (add it to RULES in factory/team.py)"
    if rule == MACHINE:
        return None
    if who.service:
        return None if rule == ALERT else SERVICE_REFUSAL
    for_pms = rule in (PROJECT_ASK, PROJECT_TEAM)
    if who.owner or (for_pms and who.pm) or (rule in (SELF, HOLDER) and who.id) or (rule == MEMBER and who.role == "member"):
        return None
    return _refused(who, "the owner or the project's PM" if for_pms else "the owner or a member" if rule == MEMBER else "the owner")


DELEGATION_ACTIVE = ("waiting", "queued", "picked")


def active_delegation(item):
    """The delegation of an open item while it is with someone (delegate.py), else None."""
    d = item.get("delegation") if isinstance(item, dict) else None
    ok = isinstance(d, dict) and isinstance(d.get("to"), dict) and d.get("status") in DELEGATION_ACTIVE
    return d if ok and d["to"].get("type") in ("person", "worker") else None


def by_label(by):
    """How an answer's `by` reads next to a name: who the person was when they answered instead of the owner."""
    return ("an autopilot worker the owner sent it to" if by.get("worker") else
            "a teammate it was sent to, not the owner" if by.get("sent") else "project PM, not the owner")


def is_viewer(person, project):
    """True when this team person can only look at the project (a viewer on it, or on every project they have)."""
    roles = person["projects"]
    return roles.get(project) == "viewer" or (bool(roles) and all(r == "viewer" for r in roles.values()))


def _on_team(pid):
    try:
        return next((p for p in parse(config.get("team"))[0] or [] if p["id"] == pid), None)
    except store.FactoryError:
        return None


def answer_refusal(who, item, prior):
    """Why `who` may not answer this open inbox item, or None. prior is the saved answer, if any.
    Money, production, merge and customer email gates are the owner's. A PM answers only on a project they
    manage, and only an `applied` or `action` item its author filed for the PM (`factory ask --for-pm`):
    a scope, date or unblock question. `urgent` is a gate, and nothing the factory files by itself is marked."""
    if who.owner:
        return None
    if d := active_delegation(item):  # sent by the owner: only who it was sent to, whatever their role on the project
        to = d["to"]
        if not who.id or to.get("id") != who.id or (to["type"] == "worker") != who.worker:
            return f"{item.get('id')} was sent to {to.get('id')}: only they or the owner can answer it"
        if not who.worker and (p := _on_team(who.id)) and (p["role"] == "viewer" or is_viewer(p, item.get("project"))):  # a viewer, or demoted after the send
            return f"{who.name} is a viewer and cannot answer Inbox items"
        return f"{item.get('id')} is already answered" if prior else None
    if item.get("project") not in who.pm:
        return _refused(who, "the owner or that project's PM")
    if item.get("for_pm") is not True or item.get("kind") not in ("applied", "action"):
        return f"{item.get('id')} is the owner's to answer: it was not filed for the project's PM"
    if prior and not prior.get("by"):
        return f"the owner already answered {item.get('id')}"
    return None


MAX_NAME = 80


def view(who):
    """What the Team screen shows `who`. Other people's emails, and what is wrong with the config, go to owners."""
    people, problems = parse(config.get("team"))
    if who.email:  # this change may have just put the caller on the team
        who = person(who.email)
    return {"configured": people is not None, "problems": problems if who.owner else [],
            "me": {"id": who.id, "email": who.email, "owner": who.owner, "role": who.role, "pm": sorted(who.pm)},
            "people": [{**p, "email": p["email"] if who.owner or (who.id and p["id"] == who.id) else ""} for p in people or []]}


class _Refused(Exception):
    def __init__(self, status, error, **extra):
        super().__init__(error)
        self.status, self.body = status, {"error": error, **extra}


def save(who, patch):
    """One change from the Team screen: (status, body). RULES lets an owner or a project's PM get here; what a PM
    may change is checked here, under the config lock."""
    if not isinstance(patch, dict) or patch.get("action") not in ("add", "invite", "assign", "remove", "role"):
        return 400, {"error": "action must be add, invite, assign, remove or role"}
    try:
        by = f"team page ({who.id})" if who.id else "team page"
        config.update("team.people", lambda current: _changed(who, current, patch), by=by)
        return 200, view(who)
    except _Refused as e:
        return e.status, e.body
    except store.FactoryError as e:  # check() refused the result
        return 400, {"error": str(e)}


def save_notify(who, patch):
    """One person's notification choice from the Team screen: (status, body). The patch names `notify`, `digest_time`
    or both: the page sends only the field it changed, so an old page cannot undo the other one. An owner may
    change anyone's, anybody else only their own."""
    fields = {k: patch.get(k) for k in ("notify", "digest_time") if isinstance(patch, dict) and k in patch}
    if not fields or fields.get("notify", NOTIFY[0]) not in NOTIFY or fields.get("digest_time", DIGEST_TIMES[0]) not in DIGEST_TIMES:
        return 400, {"error": f"notify must be one of {', '.join(NOTIFY)} and digest_time one of {', '.join(DIGEST_TIMES)}"}
    try:
        by = f"team page ({who.id})" if who.id else "team page"
        config.update("team.people", lambda current: _notify_changed(who, current, patch["person"] if "person" in patch else None, fields), by=by)
        return 200, view(who)
    except _Refused as e:
        return e.status, e.body
    except store.FactoryError as e:
        return 400, {"error": str(e)}


def _notify_changed(who, current, pid, fields):
    """team.people with one person's notification fields set. Runs inside the config lock."""
    if who.email:
        who = person(who.email)  # read again under the lock, as _changed does
    if not who.owner and (not who.id or pid != who.id):
        raise _Refused(403, "you can only change your own notifications", refused="role")
    if config.get("team") is None:
        raise _Refused(404, "no people are configured yet")
    if problems := parse(config.get("team"))[1]:
        raise _Refused(400, "fix the team config first: " + ("; ".join(problems) if who.owner else "ask the owner"))
    if not isinstance(pid, str) or pid not in (current or {}):
        raise _Refused(404, "no person with that id (reload the page)")
    people = copy.deepcopy(current)
    people[pid].update(fields)
    return people


def _changed(who, current, patch):
    """team.people after one change. Runs inside the config lock; raising leaves the config as it was."""
    if who.email:
        who = person(who.email)  # read again under the lock: another save may just have taken the role away
    if not who.owner and (patch["action"] != "assign" or not who.pm):
        raise _Refused(403, PM_LIMIT, refused="role")
    team = config.get("team")
    if problems := parse(team)[1]:  # rewriting a broken map could drop what someone meant to keep
        raise _Refused(400, "fix the team config first: " + ("; ".join(problems) if who.owner else "ask the owner"))
    people = copy.deepcopy(current or {})
    action = patch["action"]
    if action in ("add", "invite"):
        _add(who, people, patch, first=team is None, invited=action == "invite")
    elif team is None:
        raise _Refused(404, "no people are configured yet")
    else:
        pid = patch.get("person")
        if not isinstance(pid, str) or pid not in people:
            raise _Refused(404, "no person with that id (reload the page)")
        if action == "role":
            _set_org_role(people, pid, patch)
        else:
            if patch.get("was") != people[pid].get("projects", {}):  # an old page must not undo a role it never showed
                raise _Refused(409, "this person's roles changed since the page loaded: check them and try again")
            if not who.owner:
                _pm_only(who, people[pid], patch)
            (_assign if action == "assign" else _remove)(people, pid, patch)
        if not any(e.get("role") == "owner" for e in people.values()):  # before check(): it names the fix
            raise _Refused(400, OWNER_NEEDED, refused="owner")
    # a login must not take away its own way in; this machine (no email) stays the owner whatever the team says
    if who.owner and who.email and not any(
            _email(e["email"]) == who.email and e.get("role") == "owner" for e in people.values()):
        raise _Refused(400, "that would take away your own owner access: ask another owner")
    return people


PM_LIMIT = "as a project's PM you can only set the reviewers and viewers of that project"


def _pm_only(who, entry, patch):
    """Refuse a PM's change unless every project in it is one they manage and it moves nobody into or out of PM."""
    changes, held = patch.get("projects"), entry.get("projects", {})
    if not isinstance(changes, dict) or not changes or any(
            k not in who.pm or v not in ("reviewer", "viewer", "none") or held.get(k) == "pm" for k, v in changes.items()):
        raise _Refused(403, PM_LIMIT, refused="role")


def _new_id(name, people):
    """An id for a new entry, from the name only: every login reads ids and names, only owners read addresses.
    A removed person's id is not given again, so an old page cannot take the new entry for the removed one."""
    base = store.slug(name) if any(c.isascii() and c.isalnum() for c in name) else "person"
    used = set(people) | _past_ids()
    n, pid = 1, base
    while pid in used:
        n += 1
        pid = f"{base}-{n}"
    return pid


def _past_ids():
    """Every id the config history mentions, whichever level of `team` was written. History also keeps the broken
    values a repair replaced: those mention nobody."""
    ids = set()
    for change in config.history():  # ponytail: 200 changes are kept, plenty for a page left open
        parts = change["key"].split(".")
        if parts[0] != "team":
            continue
        if len(parts) > 2:  # team.people.<id>...
            ids.add(parts[2])
            continue
        for value in (change.get("old"), change.get("new")):
            if len(parts) == 1:
                value = value.get("people") if isinstance(value, dict) else None
            if isinstance(value, dict):
                ids.update(value)
    return ids


def _add(who, people, patch, first, invited=False):
    email, role, name = _email(patch.get("email")), patch.get("role", "member"), patch.get("name", "")
    if not email:
        raise _Refused(400, "give an email address (ASCII)")
    if role not in ORG_ROLES:
        raise _Refused(400, f"role must be one of {', '.join(ORG_ROLES)}")
    if not isinstance(name, str) or len(name.strip()) > MAX_NAME or not name.strip().isprintable():
        raise _Refused(400, f"name must be one line of at most {MAX_NAME} characters")
    name = name.strip()
    if not name:  # the screen cannot rename, and other logins never see the address
        raise _Refused(400, "give a name")
    if any(_email(e["email"]) == email for e in people.values()):
        raise _Refused(400, "that email is already on the team")
    if first and who.email:  # without this the first save would lock out whoever made it
        if email == who.email:
            role = "owner"
        else:
            people[_new_id("Owner", people)] = {"email": who.email, "role": "owner", "name": "Owner"}
    people[_new_id(name, people)] = {"email": email, "role": role, "name": name, **(
        {"status": "invited", "invitedAt": store.now_iso(), "invitedBy": who.id or "owner"} if invited else {})}


def _set_org_role(people, pid, patch):
    """Owner, member or viewer for one person; save() refuses a result with no owner."""
    role = patch.get("role")
    if role not in ORG_ROLES:
        raise _Refused(400, f"role must be one of {', '.join(ORG_ROLES)}")
    if role == "viewer" and (held := sorted(k for k, v in people[pid].get("projects", {}).items() if v == "pm")):
        raise _Refused(400, f"{people[pid].get('name', pid)} is the PM of {', '.join(held)}; pick another PM first")
    people[pid]["role"] = role


def accept(pid):
    """An invited person made their first request: the entry becomes active."""
    def done(current):
        if (current or {}).get(pid, {}).get("status") != "invited":  # another first request got here first
            return config.UNCHANGED
        people = copy.deepcopy(current)
        people[pid]["status"] = "active"
        return people
    config.update("team.people", done, by="invite accepted")


def _set_role(entry, project, role):
    projects = entry.get("projects", {})
    if role == "none":
        projects.pop(project, None)
    else:
        projects[project] = role
    if projects:
        entry["projects"] = projects
    else:
        entry.pop("projects", None)


def _assign(people, pid, patch):
    """Set one person's role on some projects. Taking a project from another PM needs `replace` to name that PM, so
    a page that saw someone else there cannot do it unseen."""
    changes, replace = patch.get("projects"), patch.get("replace", {})
    if not isinstance(changes, dict) or not changes:
        raise _Refused(400, "projects must map a project id to a role")
    if not isinstance(replace, dict):
        raise _Refused(400, "replace must map a project id to its current PM")
    known = {p["id"] for p in store.projects()} | set(people[pid].get("projects", {}))
    conflicts = []
    for project, role in changes.items():
        if project not in known:
            raise _Refused(400, f"no project {project!r}")
        if role not in PROJECT_ROLES and role != "none":
            raise _Refused(400, f"role must be one of {', '.join(PROJECT_ROLES)}, none")
        if role == "pm":
            for other, entry in people.items():
                if other == pid or entry.get("projects", {}).get(project) != "pm":
                    continue
                if replace.get(project) != other:
                    conflicts.append({"project": project, "person": other})
                _set_role(entry, project, "reviewer" if patch.get("keep_reviewer") is True else "none")
        _set_role(people[pid], project, role)
    if conflicts:
        raise _Refused(409, "a project already has a PM: confirm who replaces whom", conflicts=conflicts)


def _remove(people, pid, patch):
    """Drop a person. takeover {project: person id, or "" for nobody} names who gets the projects they managed;
    a project with no PM falls to the owner."""
    takeover = patch.get("takeover", {})
    if not isinstance(takeover, dict):
        raise _Refused(400, "takeover must map a project id to a person id")
    managed = people.pop(pid).get("projects", {})
    for project, heir in takeover.items():
        if managed.get(project) != "pm":
            raise _Refused(400, f"that person is not the PM of {project!r}")
        if heir == "":
            continue
        if not isinstance(heir, str) or heir not in people:
            raise _Refused(400, "takeover must name someone who stays on the team")
        _set_role(people[heir], project, "pm")


def waiting_on(people, items, answered):
    """{person id: [open inbox items that wait on that person]}. The rule the Inbox page draws (tmMine in
    template/factory.html) and answer_refusal enforces: an item filed `--for-pm`, not urgent, goes to the
    project's PM when it has one; everything else, and every urgent gate, waits on the owners. An `applied`
    item is only information, an answered one is done and a snoozed one waits for its day."""
    owners = [p for p in people if p["role"] == "owner"]
    out = {p["id"]: [] for p in people}
    for it in items:
        if it.get("id") in answered or store.snoozed(it):
            continue
        if d := active_delegation(it):  # sent by the owner: it waits on that person alone (a worker's queue is not a person's)
            if d["to"]["type"] == "person":  # one removed or demoted since can no longer answer: the owners can take it back
                holder = next((p for p in people if p["id"] == d["to"]["id"]
                               and (p["role"] == "viewer" or not is_viewer(p, it.get("project")))), None)  # a viewer holds it to read
                for p in [holder] if holder else owners:
                    out[p["id"]].append(it)
            continue
        if it.get("kind") == "applied":
            continue
        pm = None
        if it.get("for_pm") is True and it.get("kind") != "urgent":
            pm = next((p for p in people if p["projects"].get(it.get("project")) == "pm"), None)
        for p in [pm] if pm else owners:
            out[p["id"]].append(it)
    return out
