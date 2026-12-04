"""Who is calling the dashboard, and which writes each role may do.

People come from config `team.people`, one entry per person, so no name or email is ever in code:
  {"<id>": {"email": "...", "name": "...", "role": "owner" | "member",
            "projects": {"<project id>": "pm" | "reviewer" | "viewer"}}}
With no `team` in the config the install has a single owner: whoever passes the login, as before. Once
there is a team, no config command empties or removes it: that would hand every login the owner's rights.

Identity is the email inside the verified Cloudflare Access JWT (access_jwt.py), never a plain request
header. A request from this machine with the ?k= key is the owner (the CLI, agents and cron jobs), so a
bad team config cannot lock the owner out.

RULES names every POST route of serve.py. A route with no rule there is refused for everyone.
"""
from typing import NamedTuple

from . import config, store

ORG_ROLES = ("owner", "member")
PROJECT_ROLES = ("pm", "reviewer", "viewer")


class Who(NamedTuple):
    owner: bool = False
    id: str = ""  # the key in team.people; "" for someone who is not on the team
    name: str = ""
    email: str = ""
    pm: frozenset = frozenset()  # ids of the projects this person manages
    service: bool = False  # an Access service token: a machine, not a person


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
        problems += [f"{at}.{k} is not a known key" for k in entry if k not in ("email", "name", "role", "projects")]
        email, role, projects = _email(entry.get("email")), entry.get("role", "member"), entry.get("projects", {})
        if not email:
            problems.append(f"{at}.email must be an email address (ASCII)")
            continue
        if role not in ORG_ROLES:
            problems.append(f"{at}.role must be one of {', '.join(ORG_ROLES)}")
            continue
        if not isinstance(projects, dict):
            problems.append(f"{at}.projects must map a project id to a role")
            projects = {}
        problems += [f"{at}.projects.{k} must be one of {', '.join(PROJECT_ROLES)}"
                     for k, v in projects.items() if v not in PROJECT_ROLES]
        name = entry.get("name")
        people.append({"id": pid, "email": email, "role": role,
                       "name": name.strip() if isinstance(name, str) and name.strip() else pid,
                       "projects": {k: v for k, v in projects.items() if v in PROJECT_ROLES}})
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
    if people is None:
        return OWNER
    email = _email(email)
    found = [p for p in people if email and p["email"] == email]
    # an owner entry wins; any other duplicate is a guess about who this is, so it grants nothing
    hit = next((p for p in found if p["role"] == "owner"), found[0] if len(found) == 1 else None)
    if not hit:
        return Who(email=email)
    return Who(owner=hit["role"] == "owner", id=hit["id"], name=hit["name"], email=email,
               pm=frozenset(k for k, v in hit["projects"].items() if v == "pm"))


# who may POST each route
OWNER_ONLY = "owner"
PROJECT_ASK = "owner, or a project's PM (then item by item: answer_refusal)"
ALERT = "owner, or the uptime monitor's service token"
MACHINE = "the pushing machine's own token, checked by the handler"
MACHINE_ROUTE = "/api/machines/{id}/agents"
SERVICE_REFUSAL = "a service token may only push machine agents or uptime alerts"

RULES = {
    "/api/alerts": ALERT,
    "/api/answers": PROJECT_ASK,
    "/api/assign": OWNER_ONLY,
    "/api/autopilot": OWNER_ONLY,
    "/api/board": OWNER_ONLY,
    "/api/budget": OWNER_ONLY,
    "/api/bugs": OWNER_ONLY,
    "/api/control": OWNER_ONLY,
    "/api/effort": OWNER_ONLY,
    "/api/features": OWNER_ONLY,
    "/api/growth": OWNER_ONLY,
    "/api/levels": OWNER_ONLY,
    "/api/messages": OWNER_ONLY,
    "/api/pm": OWNER_ONLY,
    "/api/pm/talk": OWNER_ONLY,
    "/api/projects": OWNER_ONLY,
    "/api/protos": OWNER_ONLY,
    "/api/questions": OWNER_ONLY,
    "/api/queue": OWNER_ONLY,
    "/api/quota": OWNER_ONLY,
    "/api/release": OWNER_ONLY,
    "/api/review-routing": OWNER_ONLY,
    "/api/roadmap": OWNER_ONLY,
    "/api/supervisor": OWNER_ONLY,
    "/api/support-outputs": OWNER_ONLY,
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
    if who.owner or (rule == PROJECT_ASK and who.pm):
        return None
    return _refused(who, "the owner or the project's PM" if rule == PROJECT_ASK else "the owner")


def answer_refusal(who, item, prior):
    """Why `who` may not answer this open inbox item, or None. prior is the saved answer, if any.
    Money, production, merge and customer email gates are the owner's. A PM answers only on a project they
    manage, and only an `applied` or `action` item its author filed for the PM (`factory ask --for-pm`):
    a scope, date or unblock question. `urgent` is a gate, and nothing the factory files by itself is marked."""
    if who.owner:
        return None
    if item.get("project") not in who.pm:
        return _refused(who, "the owner or that project's PM")
    if item.get("for_pm") is not True or item.get("kind") not in ("applied", "action"):
        return f"{item.get('id')} is the owner's to answer: it was not filed for the project's PM"
    if prior and not prior.get("by"):
        return f"the owner already answered {item.get('id')}"
    return None
