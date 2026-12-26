"""Create an added instance. Used by `factory instances add` and by the page (owners of instance #1)."""
import os
import shutil

from . import config, store, team
from .store import FactoryError, check_id



class IdTaken(FactoryError):
    """The instance id is in the registry or its folder exists: a caller that made the id can say so in its terms."""


def create(iid, name, owner_email, owner_name, product, product_name=None, by="instances add", sample=True):
    """Write instances/<iid> with the owner as its only person, its first product and (when sample is true)
    starter content, then its registry entry. The home is complete before the entry exists, so the server never
    serves a half-made instance. Returns the entry."""
    check_id(iid, "instance id")
    check_id(product, "product key")
    name, owner = str(name or "").strip(), str(owner_name or "").strip()
    product_name = str(product_name or "").strip() or None  # none or blank: the product key is its name
    for what, v in (("name", name), ("owner name", owner), ("product name", product_name or product)):
        if not v:
            raise FactoryError(f"give the {what}")
        if len(v) > team.MAX_NAME or not v.isprintable():
            raise FactoryError(f"the {what} must be one line of at most {team.MAX_NAME} characters")
    email = team._email(owner_email)
    if not email:
        raise FactoryError("the owner email must be an email address (ASCII)")
    with store.bind(store.root()), store.lock():  # the registry's lock, whichever instance the caller is bound to
        reg = store.instances()
        if reg is None:
            raise FactoryError("this factory has one instance: run `factory instances init` first")
        if iid in reg:
            raise IdTaken(f"instance {iid!r} already exists")
        if any(str(e.get("name", "")).strip().lower() == name.lower() for e in reg.values()):
            raise FactoryError(f"an instance named {name!r} already exists")
        rel = f"instances/{iid}"
        d = os.path.join(store.root(), rel)
        if os.path.exists(d):
            raise IdTaken(f"{rel} already exists in the factory home: move it away or pick another id")
        try:
            with store.bind(d, iid):
                pid = team._new_id(owner, {})
                config.update("team", lambda _: {"people": {pid: {"email": email, "name": owner, "role": "owner"}}}, by=by)
                first = store.new_product(product, product_name)
                store.write("products.json", {product: first})
                if sample:
                    _write_sample(product, first["name"], by)
            entry = {"name": name, "dir": rel, "createdAt": store.now_iso()}
            doc = store.read(store.REGISTRY, {})
            doc["instances"][iid] = entry
            store.write(store.REGISTRY, doc)  # last, and atomic: the instance exists only once this is written
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)  # a failed registry write leaves no folder that blocks a retry
            raise
        finally:
            store.forget_instances()
    return {"id": iid, **entry, "owner": email, "product": product}


def _write_sample(product, product_name, by):
    """Starter content in the current home: two build projects, three open inbox items, one agent and the marker.
    The caller is inside the new instance's bind, so a failure deletes its folder with the rest of create."""
    launch = store.add_project(product, "build", f"{product_name} launch")
    fix = store.add_project(product, "build", f"{product_name} import fix")
    titles = [f"Review the starter launch plan for {product_name}",
              f"Approve the first {product_name} release checklist",
              f"Connect a data source for {product_name}"]
    options = [["a", "Approve"], ["b", "Hold"]]
    item_ids = []
    with store.lock():
        for title in titles:
            item = store.insert_ask_item(
                launch["id"], "applied", title, title[:80],
                f"A sample item for {product_name}, applied by default: it shows how Today lists agent choices.",
                options, "a", "Sample content: Remove sample content on the Today banner clears it.", "starter", None)
            item_ids.append(item["id"])
        now = store.now_iso()
        extra = store.read("agents-extra.json", {})
        extra["planner1"] = {"hc": "planner1", "since": now, "project": launch["id"], "product": product,
                             "task": f"{product_name} starter plan", "state": "waiting", "updatedAt": now}
        store.write("agents-extra.json", extra)
    config.update("starter", lambda _: {
        "sample": True,
        "items": item_ids,
        "projects": [[product, launch["id"]], [product, fix["id"]]],
        "agents": ["planner1"],
    }, by=by)


def _sample_marker(marker):
    """The starter marker while it holds sample content, its project pairs checked; else FactoryError.
    It is config, so a hand edit must not point a write elsewhere or fail halfway."""
    if not isinstance(marker, dict) or marker.get("sample") is not True:
        raise FactoryError("this instance has no sample content")
    for key in ("items", "agents"):
        v = marker.get(key) or []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise FactoryError(f"config starter.{key} must be a list of ids")
    projects = marker.get("projects") or []
    if not isinstance(projects, list) or not all(isinstance(x, list) and len(x) == 2 for x in projects):
        raise FactoryError("config starter.projects must be a list of [product, project id] pairs")
    for product, pid in projects:
        check_id(product, "product key")
        check_id(pid, "project id")
    return marker


def remove_sample(by="sample remove"):
    """Close the sample projects and delete the sample inbox items and agent, in the current home; the product, the
    team and the policies stay. Closed, not deleted: their ids stay taken, so roles, links and items that point at
    them never attach to a new project. Every step runs under the config lock and can run again, and the marker is
    cleared last, so a failure halfway leaves sample content that Remove finishes. A sample project the owner put work
    on (an open item of its own, a plan, PRs, next steps, a feature link, files or updates) stays open, with its agent. Returns {items, projects (closed), kept, agents}."""
    done = {}

    def apply(marker):  # under the config lock, so a Keep in between cannot be overtaken
        marker = _sample_marker(marker)
        ids, agents, pairs = set(marker.get("items") or []), marker.get("agents") or [], marker.get("projects") or []
        now, box = store.now_iso(), store.inbox()
        real_work = {x.get("project") for x in box["items"] if x.get("id") not in ids}
        closed, kept_open = [], []
        for product, pid in pairs:
            proj = store.read(store.project_rel(product, pid), None)
            if not isinstance(proj, dict):
                continue
            if proj.get("closedAt"):  # by a Remove that failed later on, or by hand: closed either way
                closed.append(pid)
                continue
            if (pid in real_work or any(proj.get(k) for k in ("next", "prs", "phases", "scopes", "feat", "match", "files"))
                    or os.path.exists(store.path("updates", f"{pid}.jsonl"))):
                kept_open.append(pid)  # the owner put real work on it: it is theirs now, not sample content
                continue
            proj.pop("parked", None)  # untouched, so it has no plan or roadmap row: closing it is setting closedAt
            store.write(store.project_rel(product, pid), {**proj, "closedAt": now, "closeNote": "Sample content removed."})
            closed.append(pid)
        kept = [x for x in box["items"] if x.get("id") not in ids]
        if len(kept) != len(box["items"]):
            box["items"] = kept
            store.write("inbox.json", box)
        extra = store.read("agents-extra.json", {})
        gone = [h for h in agents if isinstance(extra.get(h), dict) and extra[h].get("project") in closed]
        if gone:  # only a sample row on a closed sample project: an agent on a kept or other project stays
            store.write("agents-extra.json", {h: v for h, v in extra.items() if h not in gone})
        done.update(items=sorted(ids), projects=closed, kept=kept_open, agents=gone)
        return {"sample": False}
    config.update("starter", apply, by=by)
    return done


def keep_sample(by="sample keep"):
    """Keep the sample content as the instance's own and only clear the starter marker in the current home."""
    config.update("starter", lambda m: _sample_marker(m) and {"sample": False}, by=by)
