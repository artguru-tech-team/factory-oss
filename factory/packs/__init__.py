"""Pack registry: optional product-scoped feature packs loaded from packs/*/pack.json."""
import builtins
import importlib
import json
import os

from .. import config, store
from ..store import FactoryError

PACKS_DIR = os.path.dirname(os.path.abspath(__file__))
REQUIRED_KEYS = ("name", "what", "module", "commands", "routes", "pages", "schedules", "default")


def _pack_dirs():
    if not os.path.isdir(PACKS_DIR):
        return []
    out = []
    for entry in sorted(os.listdir(PACKS_DIR)):
        if entry.startswith((".", "_")):
            continue
        full = os.path.join(PACKS_DIR, entry)
        if os.path.isdir(full):
            out.append((entry, full))
    return out


def _str_list(val, field, path):
    if not isinstance(val, builtins.list) or not all(isinstance(x, str) and x.strip() for x in val):
        raise FactoryError(f"{path}: {field} must be a list of non-empty strings")
    return builtins.list(val)


def _validate(doc, expected_name, path):
    if not isinstance(doc, dict):
        raise FactoryError(f"{path}: pack.json must be a JSON object")
    missing = [k for k in REQUIRED_KEYS if k not in doc]
    if missing:
        raise FactoryError(f"{path}: missing required key(s): {', '.join(missing)}")
    extra = sorted(set(doc) - set(REQUIRED_KEYS))
    if extra:
        raise FactoryError(f"{path}: unknown key(s): {', '.join(extra)}")

    name = doc["name"]
    if not isinstance(name, str) or not store.ID.match(name):
        raise FactoryError(f"{path}: bad pack name {name!r}")
    if name != expected_name:
        raise FactoryError(f"{path}: name {name!r} must match directory {expected_name!r}")

    what = doc["what"]
    if not isinstance(what, str) or not what.strip() or "\n" in what or "\r" in what:
        raise FactoryError(f"{path}: what must be a single non-empty line")

    module = doc["module"]
    if not isinstance(module, str) or not module or not all(p.isidentifier() for p in module.split(".")):
        raise FactoryError(f"{path}: bad module {module!r}")

    commands = _str_list(doc["commands"], "commands", path)

    routes = doc["routes"]
    if not isinstance(routes, dict) or set(routes) != {"GET", "POST"}:
        raise FactoryError(f"{path}: routes must be an object with GET and POST lists")
    clean_routes = {}
    for method in ("GET", "POST"):
        items = routes[method]
        if not isinstance(items, builtins.list) or not all(isinstance(r, str) and r.startswith("/") for r in items):
            raise FactoryError(f"{path}: routes.{method} must be a list of paths starting with '/'")
        clean_routes[method] = builtins.list(items)

    pages = _str_list(doc["pages"], "pages", path)
    schedules = _str_list(doc["schedules"], "schedules", path)

    default = doc["default"]
    if type(default) is not bool:
        raise FactoryError(f"{path}: default must be true or false")

    return {
        "name": name,
        "what": what.strip(),
        "module": module,
        "commands": commands,
        "routes": clean_routes,
        "pages": pages,
        "schedules": schedules,
        "default": default,
    }


def _load_one(entry, pack_dir):
    manifest = os.path.join(pack_dir, "pack.json")
    try:
        with open(manifest, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        raise FactoryError(f"{manifest}: missing pack.json")
    except OSError as e:
        raise FactoryError(f"{manifest}: cannot read ({e.strerror})")
    except ValueError as e:
        raise FactoryError(f"{manifest}: not valid JSON ({e})")
    return _validate(doc, entry, manifest)


def list():
    """Load and validate every packs/*/pack.json, returning manifests sorted by name."""
    packs = [_load_one(entry, full) for entry, full in _pack_dirs()]
    packs.sort(key=lambda p: p["name"])
    return packs


def _valid():
    """The packs whose pack.json loads; a broken one is skipped here and reported by `factory pack doctor`, so one
    bad manifest never takes down serve or another pack's routes."""
    out = []
    for entry, full in _pack_dirs():
        try:
            out.append(_load_one(entry, full))
        except FactoryError:
            continue
    return sorted(out, key=lambda p: p["name"])


def get(name):
    """Return one validated pack manifest by name or raise FactoryError."""
    for p in _valid():
        if p["name"] == name:
            return p
    raise FactoryError(f"unknown pack {name!r}")


def overrides(name):
    """Per-product boolean overrides for pack `name` from config `packs.<name>`."""
    raw = config.get("packs")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FactoryError("config packs must be a JSON object")
    entry = raw.get(name)
    if entry is None:
        return {}
    if not isinstance(entry, dict):
        raise FactoryError(f"config packs.{name} must be a JSON object")
    out = {}
    for prod, val in entry.items():
        if type(val) is not bool:
            raise FactoryError(f"config packs.{name}.{prod} must be true or false")
        out[prod] = val
    return out


def enabled(name, product=None):
    """True when pack `name` is enabled for `product` (or any known product / default when product is None)."""
    pack = get(name)
    ov = overrides(name)
    if product is not None:
        store.check_id(product, "product")
        return ov[product] if product in ov else pack["default"]
    known = known_products(pack)  # an override for a product nobody knows any more never counts
    if known:
        return any(ov.get(p, pack["default"]) for p in known)
    return pack["default"]


def known_products(pack):
    """The products a pack can be on or off for: products.json, plus any its module's `products()` says it acts on
    (growth keeps ideas and metrics for keys outside products.json)."""
    try:
        extra = getattr(load_module(pack), "products", None)
    except ImportError as e:  # a manifest that loads with a module that does not: report it, never a traceback
        raise FactoryError(f"cannot import {pack['module']}: {e}")
    return set(store.products()) | (set(extra()) if callable(extra) else set())


def active(name):
    """True when pack `name`'s routes should answer: it is on for a product it knows. A damaged state file
    answers True, so the route reports the error instead of a 404."""
    try:
        return enabled(name)
    except FactoryError:
        return True


def _set(name, product, value):
    pack = get(name)
    store.check_id(product, "product")
    if product not in known_products(pack):
        raise FactoryError(f"no product {product!r} (see: factory product list)")
    config.update(f"packs.{name}.{product}", lambda _: value, by="pack.on" if value else "pack.off")
    return {"pack": name, "product": product, "enabled": value}


def on(name, product):
    """Enable pack `name` for `product` in config.json."""
    return _set(name, product, True)


def off(name, product):
    """Disable pack `name` for `product` in config.json (keeps all pack data)."""
    return _set(name, product, False)


def load_module(pack):
    """Import and return the pack's Python module."""
    return importlib.import_module(pack["module"])


def _pack_routes(pack):
    """{"GET": {path: handler}, "POST": {...}} for one pack, checked against its module's ROUTES, or FactoryError."""
    try:
        mod = load_module(pack)
    except ImportError as e:
        raise FactoryError(f"cannot import {pack['module']}: {e}")
    declared = getattr(mod, "ROUTES", None)
    if not isinstance(declared, dict):
        raise FactoryError(f"{pack['module']} must define ROUTES")
    out = {}
    for method in ("GET", "POST"):
        handlers = declared.get(method, {})
        missing = [path for path in pack["routes"][method] if path not in handlers]
        if missing:
            raise FactoryError(f"{pack['module']}.ROUTES[{method!r}] is missing {', '.join(missing)}")
        out[method] = {path: handlers[path] for path in pack["routes"][method]}
    return out


def routes():
    """Return (get_routes, post_routes), each mapping path -> (pack_name, handler). A pack whose routes do not
    load is skipped (`factory pack doctor` reports it); the first pack to claim a path keeps it."""
    get_routes = {}
    post_routes = {}
    for pack in _valid():
        try:
            mine = _pack_routes(pack)
        except FactoryError:
            continue
        for method, target in (("GET", get_routes), ("POST", post_routes)):
            for path, handler in mine[method].items():
                target.setdefault(path, (pack["name"], handler))
    return get_routes, post_routes


def register_cli(subparsers, cmd, group, common, parser_class):
    """Register CLI groups for every valid pack (broken manifests are left for `pack doctor`)."""
    for entry, full in _pack_dirs():
        try:
            pack = _load_one(entry, full)
            mod = load_module(pack)
        except (FactoryError, ImportError):
            continue
        reg = getattr(mod, "register_cli", None)
        if reg:
            reg(subparsers, cmd=cmd, group=group, common=common, parser_class=parser_class)


def _row(name, ok, default, on_products, off_products, error):
    return {"name": name, "ok": ok, "default": default, "on_products": on_products,
            "off_products": off_products, "error": error}


def doctor():
    """Inspect every pack directory without crashing on invalid manifests or broken config."""
    rows = []
    try:
        prod_keys = set(store.products())
        state_err = None
    except FactoryError as e:
        prod_keys = set()
        state_err = str(e)

    for entry, full in _pack_dirs():
        try:
            pack = _load_one(entry, full)
            _pack_routes(pack)
            ov = overrides(pack["name"]) if state_err is None else {}
        except Exception as e:
            rows.append(_row(entry, False, None, [], [], str(e)))
            continue
        if state_err is not None:
            rows.append(_row(pack["name"], False, pack["default"], [], [], state_err))
            continue
        try:
            known = sorted(known_products(pack))  # an override for a product nobody knows any more is not shown
        except FactoryError as e:
            rows.append(_row(pack["name"], False, pack["default"], [], [], str(e)))
            continue
        on_prods = [p for p in known if ov.get(p, pack["default"])]
        off_prods = [p for p in known if not ov.get(p, pack["default"])]
        rows.append(_row(pack["name"], True, pack["default"], on_prods, off_prods, None))
    return rows
