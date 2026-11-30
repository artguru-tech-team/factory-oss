"""Public feed builder: builds the redacted, allowlist-only public office feed."""
import hashlib
import re
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import config, store, t3

LABEL_TABLE = {
    "feat": "Building a feature for {p}",
    "fix": "Fixing a bug on {p}",
    "refactor": "Cleaning up code in {p}",
    "chore": "Maintenance on {p}",
    "docs": "Writing docs for {p}",
    "perf": "Speeding up {p}",
    "test": "Writing tests for {p}",
}

IDLE_WINDOW = timedelta(hours=6)  # finished agents stay at their desk this long
IDLE_LABEL = "Between tasks on {p}"  # done and failed look the same: no error goes public
IDLE_PER_ROOM = 4  # a burst of failed runs must not fill a room: only the newest few stay

PROVIDER_MAP = {
    "claude": "Claude",
    "antigravity": "Antigravity",
    "opencode": "OpenCode",
    "codex": "Codex",
}

def public_salt() -> bytes:
    """Read or create ~/.factory/.public-salt (mode 0o600, 64 hex chars).

    The caller must hold store.lock() (build.render does): two first builds would otherwise write
    different salts. A file that is not 64 hex chars is replaced, which changes every public id once.
    """
    p = store.path(".public-salt")
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if re.fullmatch(r"[0-9a-f]{64}", raw):
            return raw.encode("utf-8")
    except FileNotFoundError:
        pass
    token = secrets.token_hex(32)
    store.write_text(".public-salt", token + "\n")
    return token.encode("utf-8")


def _agent_label(task: str, product_name: str) -> str:
    """Generate generic label: 2nd segment of task when >= 3 segments, else generic."""
    segments = task.split("/")
    kind = segments[1].strip() if len(segments) >= 3 else ""
    template = LABEL_TABLE.get(kind, "Working on {p}")
    return template.format(p=product_name)


def _agent_provider(raw_prov: str) -> str:
    """Map provider name to allowlisted title case, else 'AI agent'."""
    key = (raw_prov or "").strip().lower()
    return PROVIDER_MAP.get(key, "AI agent")


def _s(a: dict, key: str) -> str:
    """a[key] when it is a string, else "": one odd row must not break the whole feed."""
    v = a.get(key)
    return v if isinstance(v, str) else ""


def _dt(raw: str):
    """raw parsed as an aware UTC datetime, else None."""
    try:
        dt = t3.ts(raw)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError, TypeError, AttributeError):
        return None  # one odd row must not empty the office


def _since(raw: str):
    """A parsed ISO timestamp, re-serialised, else None: only a date can leave through this field."""
    dt = _dt(raw)
    return store.iso(dt) if dt else None  # no source time zone


def _agent_public_id(salt: bytes, a: dict) -> str:
    """HMAC-SHA256(salt, thread id or hc), first 10 hex chars."""
    identifier = _s(a, "thread") or _s(a, "hc")
    return hmac.new(salt, identifier.encode("utf-8"), hashlib.sha256).hexdigest()[:10]


BRAND_NAME_MAX = 24
PROJECT_NAME_MAX = 40
LOGO_MAX = 100_000  # characters of the data URI
B64 = r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{4}|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{2}==)"
LOGO_RE = re.compile(r"data:image/(?:png|webp|svg\+xml);base64," + B64)

VOTE_URL_MAX = 2048


def _https_url(url: str):
    """The URL parsed, when it is https with a host, short enough and free of the characters a
    browser's URL parser refuses (the office client builds its sign-in link with the WHATWG
    parser, which rejects raw whitespace and controls); else None."""
    if not url or len(url) > VOTE_URL_MAX or re.search(r"[\s\x00-\x1f\x7f]", url):
        return None
    parts = urlparse(url)
    return parts if parts.scheme == "https" and parts.netloc else None


def _vote_urls(products: dict, warnings: list) -> None:
    """Each public product gains "voteUrl" from config office.voteUrl.<product> when it is an
    https URL: the public office links "Sign in with <product>" to it, and its client keeps https
    only, so anything else would silently hide the link and the owner should know why. A key no
    public product has warns like a typo but may be a product kept private.
    """
    raw = config.get("office.voteUrl")
    if raw is None:
        return
    if not isinstance(raw, dict):
        warnings.append("public office feed: office.voteUrl must be a group of per-product keys "
                        "(office.voteUrl.<product> = an https URL each); no vote sign-in is shown")
        return
    unknown, invalid = [], []
    for key in sorted(raw):
        url = raw[key].strip() if isinstance(raw[key], str) else ""
        parts = _https_url(url)
        if parts and key in products:
            products[key]["voteUrl"] = url
        elif key not in products:
            unknown.append(key)
        else:
            invalid.append(key)
    if unknown:
        warnings.append(f"public office feed: office.voteUrl lists keys no public product has (a typo, or a "
                        f"product not made public yet: keep it if that product is private): {', '.join(unknown)}")
    if invalid:
        warnings.append(f"public office feed: office.voteUrl.<product> must be an https URL of at most "
                        f"{VOTE_URL_MAX} characters; no vote sign-in is shown for: {', '.join(invalid)}")


def _public_projects(data: dict, products: dict) -> dict:
    """Open projects of public products, minus config office.hiddenProjects: {id: {name, product}}.

    Fail closed: an unset hide list, or one that is not a list of strings, shows no project at all,
    with a warning. '[]' is the explicit "show every open project".
    """
    warnings = data.setdefault("warnings", [])
    hidden = config.get("office.hiddenProjects")
    if hidden is None:
        warnings.append("public office feed: office.hiddenProjects is unset, no project is shown; "
                        "factory config set office.hiddenProjects '[\"id\", ...]' --as-json ('[]' shows every open project)")
        return {}
    if not isinstance(hidden, list) or not all(isinstance(h, str) for h in hidden):
        warnings.append("public office feed: office.hiddenProjects must be a list of project ids; no project is shown")
        return {}
    hidden = {h.strip() for h in hidden}
    rows = [p for p in data.get("projects") or [] if isinstance(p, dict)]
    unknown = sorted(hidden - {_s(p, "id") for p in rows} - {""})
    if unknown:
        warnings.append(f"public office feed: office.hiddenProjects lists ids no dashboard project has (a typo, or a project "
                        f"not drawn yet: keep it if that project is private): {', '.join(unknown)}")
    out = {}
    for p in rows:
        pid, prod = _s(p, "id"), _s(p, "product")
        if pid and prod in products and pid not in hidden and not p.get("closedAt"):
            out[pid] = {"name": (_s(p, "name").strip() or pid)[:PROJECT_NAME_MAX], "product": prod}
    return out


def _brand():
    """{name, logo?} from config office.brand (the tower's roof sign and flag), else None.

    The logo must be an image data URI: the public page's CSP allows no other image host.
    """
    name = config.get("office.brand.name")
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > BRAND_NAME_MAX:
        return None
    logo = config.get("office.brand.logo")
    if isinstance(logo, str) and len(logo) <= LOGO_MAX and LOGO_RE.fullmatch(logo):
        return {"name": name, "logo": logo}
    return {"name": name}


def build_public_feed(data: dict, salt: bytes) -> dict:
    """Assemble public feed from build.collect() data and salt."""
    built_str = data.get("builtAt") or store.iso(datetime.now(timezone.utc))
    built_dt = _dt(built_str)

    products_raw = data.get("products", {})
    products = {}
    for k, v in products_raw.items():
        name = v.get("name") if isinstance(v, dict) else None
        products[k] = {"name": name if isinstance(name, str) and name else k}
    _vote_urls(products, data.setdefault("warnings", []))
    projects = _public_projects(data, products)


    candidates = []
    seen: set[str] = set()
    for a in data.get("agents") or []:
        if not isinstance(a, dict) or re.match(r"probe(\b|_)", _s(a, "task").strip(), re.I):
            continue
        state = _s(a, "state")
        if state in ("done", "failed"):
            # finished within IDLE_WINDOW: sits idle at the desk; older ones have left
            ended = _dt(_s(a, "since"))
            if not ended or not built_dt or not timedelta(0) <= built_dt - ended <= IDLE_WINDOW:
                continue
            state = "idle"
        elif state not in ("running", "waiting", "stalled"):
            continue
        prod_key = _s(a, "product")
        if prod_key not in products:
            continue
        if not (_s(a, "thread") or _s(a, "hc")):
            continue  # no identity to hash: every such row would share one id
        pub_id = _agent_public_id(salt, a)
        if pub_id in seen:
            continue  # same thread listed twice: one character
        seen.add(pub_id)
        candidates.append((a, state, prod_key, pub_id))

    # idle agents last, newest first, ties by id (input order puts failed before done and would show
    # which failed), at most IDLE_PER_ROOM per product
    idle = sorted((c for c in candidates if c[1] == "idle"), key=lambda c: (_since(_s(c[0], "since")), c[3]), reverse=True)
    per_room: dict[str, int] = {}
    kept = []
    for c in idle:
        per_room[c[2]] = per_room.get(c[2], 0) + 1
        if per_room[c[2]] <= IDLE_PER_ROOM:
            kept.append(c)
    candidates = [c for c in candidates if c[1] != "idle"] + kept

    # Precompute public id mapping for parent resolution
    hc_to_id: dict[str, str] = {}
    for a, _, _, pub_id in candidates:
        for key in ("hc", "thread"):
            if _s(a, key):
                hc_to_id[_s(a, key)] = pub_id

    public_agents = []
    for a, state, prod_key, pub_id in candidates:
        prod_name = products[prod_key]["name"]
        label = IDLE_LABEL.format(p=prod_name) if state == "idle" else _agent_label(_s(a, "task"), prod_name)
        provider = _agent_provider(_s(a, "provider"))

        parent_ref = _s(a, "parent")
        if (
            not parent_ref
            or parent_ref == _s(a, "hc")
            or parent_ref == _s(a, "thread")
        ):
            parent = None
        else:
            parent = hc_to_id.get(parent_ref)

        pid = _s(a, "project")
        public_agents.append(
            {
                "id": pub_id,
                "parent": parent,
                "product": prod_key,
                "state": state,
                "provider": provider,
                "since": _since(_s(a, "since")),
                "label": label,
                # an agent of a hidden, closed or unknown project sits in its product's own room
                "project": pid if projects.get(pid, {}).get("product") == prod_key else None,
            }
        )

    feed = {
        "builtAt": built_str,
        "products": products,
        "projects": projects,
        "agents": public_agents,
    }
    brand = _brand()
    if brand:
        feed["brand"] = brand
    return feed
