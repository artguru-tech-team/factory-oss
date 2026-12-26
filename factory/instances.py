"""Create an added instance. Used by `factory instances add` and by the page (owners of instance #1)."""
import os
import shutil

from . import config, store, team
from .store import FactoryError, check_id


def create(iid, name, owner_email, owner_name, product, product_name=None, by="instances add"):
    """Write instances/<iid> with the owner as its only person and its first product, then its registry entry.
    The home is complete before the entry exists, so the server never serves a half-made instance. Returns the entry."""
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
                store.write("products.json", {product: store.new_product(product, product_name)})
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
