"""Create an added instance. Used by `factory instances add` and by the page (owners of instance #1)."""
import os
import shutil

from . import config, store, team
from .store import FactoryError, check_id


def create(iid, name, owner_email, owner_name, product, product_name=None, by="instances add", sample=True):
    """Write instances/<iid> with the owner as its only person, its first product and (when sample is true)
    starter content, then its registry entry. The home is complete before the entry exists, so the server never
    serves a half-made instance. Returns the entry."""
    check_id(iid, "instance id")
    check_id(product, "product key")
    name, owner = str(name or "").strip(), str(owner_name or "").strip()
    for what, v in (("name", name), ("owner name", owner), ("product name", product_name or "x")):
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
            raise FactoryError(f"instance {iid!r} already exists")
        if any(str(e.get("name", "")).strip().lower() == name.lower() for e in reg.values()):
            raise FactoryError(f"an instance named {name!r} already exists")
        rel = f"instances/{iid}"
        d = os.path.join(store.root(), rel)
        if os.path.exists(d):
            raise FactoryError(f"{rel} already exists in the factory home: move it away or pick another id")
        try:
            with store.bind(d, iid):
                pid = team._new_id(owner, {})
                config.update("team", lambda _: {"people": {pid: {"email": email, "name": owner, "role": "owner"}}}, by=by)
                first = store.new_product(product, product_name)
                store.write("products.json", {product: first})
                if sample:
                    _write_sample(product, first["name"], by)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        entry = {"name": name, "dir": rel, "createdAt": store.now_iso()}
        doc = store.read(store.REGISTRY, {})
        doc["instances"][iid] = entry
        store.write(store.REGISTRY, doc)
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
                f"Starter sample for {product_name}. Approve to keep going, or hold it for later.",
                options, "a", "This is sample content the owner can remove or keep.", "starter", None)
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


def _starter_marker():
    marker = config.get("starter")
    if not isinstance(marker, dict) or marker.get("sample") is not True:
        raise FactoryError("this instance has no sample content")
    return marker


def remove_sample(by="sample remove"):
    """Delete the sample inbox items, projects and agent in the current home, then clear the starter marker.
    Returns what was sample content: {items: [ids], projects: [ids], agents: [handles]}, for the page to drop."""
    marker = _starter_marker()
    ids = set(marker.get("items") or [])
    projects, marked_agents = marker.get("projects") or [], marker.get("agents") or []
    with store.lock():
        box = store.inbox()
        kept = [x for x in box["items"] if x.get("id") not in ids]
        if len(kept) != len(box["items"]):
            box["items"] = kept
            store.write("inbox.json", box)
        for product, pid in projects:
            check_id(product, "product key")  # the marker is config: a hand edit must not point a delete elsewhere
            check_id(pid, "project id")
            rel = store.project_rel(product, pid)
            if os.path.exists(store.path(rel)):
                os.unlink(store.path(rel))
        extra = store.read("agents-extra.json", {})
        agents = [h for h in marked_agents if h in extra]
        for h in agents:
            extra.pop(h)
        if agents:
            store.write("agents-extra.json", extra)
    config.update("starter", lambda _: {"sample": False}, by=by)
    return {"items": sorted(ids), "projects": [pid for _, pid in projects], "agents": marked_agents}


def keep_sample(by="sample keep"):
    """Keep the sample content and only clear the starter marker in the current home."""
    _starter_marker()
    config.update("starter", lambda _: {"sample": False}, by=by)
