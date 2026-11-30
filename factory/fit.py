"""Weekly PM fit check: flag pairs of open build features whose open PRs touch the same files.

Plain Python, no LLM: reads open build projects and their open PR file lists via `gh`,
detects same-product overlaps, and lets the owner dismiss pairs or file an Inbox Decision.
State lives in fit.json.
"""
from datetime import datetime, timezone

from . import pm, sources, store
from .store import FactoryError

FIT_REL = "fit.json"
ASK_SENDER = "pm-fit"
NOT_A_CONFLICT = "d"  # the ask's option that dismisses the pair, like the page's Not a conflict
HUB_MIN = 4  # ponytail: a file 4+ open features of one product change is a hub (cli, the page), not a clash; make it config if a product needs another bar


def state():
    """fit.json, refused unless it has {lastRun, pairs, dismissed, asked}."""
    data = store.read(FIT_REL, {"lastRun": None, "pairs": [], "dismissed": [], "dismissedPairs": {}, "asked": {}})
    if not isinstance(data, dict):
        raise FactoryError(f"{store.path(FIT_REL)} is not a fit check state file: fix or restore it")
    last_run = data.get("lastRun")
    pairs = data.setdefault("pairs", [])
    dismissed = data.setdefault("dismissed", [])
    dismissed_pairs = data.setdefault("dismissedPairs", {})
    asked = data.setdefault("asked", {})
    ok = (
        (last_run is None or isinstance(last_run, str))
        and isinstance(pairs, list)
        and all(isinstance(p, dict) and isinstance(p.get("id"), str) for p in pairs)
        and isinstance(dismissed, list)
        and all(isinstance(x, str) for x in dismissed)
        and isinstance(dismissed_pairs, dict)
        and all(isinstance(k, str) and isinstance(v, dict) for k, v in dismissed_pairs.items())
        and isinstance(asked, dict)
        and all(isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in asked.items())
    )
    if not ok:
        raise FactoryError(f"{store.path(FIT_REL)} is not a fit check state file: fix or restore it")
    return data


def data(warnings=None):
    """Fit check payload for DATA.fit: {lastRun, pairs, dismissed, asked[, error]}."""
    try:
        st = state()
    except FactoryError as e:
        if warnings is not None:
            warnings.append(f"{FIT_REL}: {e}")
        return {"lastRun": None, "pairs": [], "dismissed": [], "asked": {}, "error": str(e)}
    answers = _answers()
    asked = _asked(st)
    gone = _answered_not_a_conflict(asked, answers)
    pairs = []
    for p in st["pairs"]:
        if p.get("id") in gone:
            continue
        choice = (answers.get(asked.get(p.get("id"))) or {}).get("choice")
        pairs.append({**p, "answered": choice} if choice else p)
    out = {"lastRun": st.get("lastRun"), "pairs": pairs, "dismissed": st["dismissed"], "asked": asked,
           "hubs": st.get("hubs") or {}, "skipped": st.get("skipped") or []}
    if st.get("warnings"):
        out["warnings"], out["failedAt"] = st["warnings"], st.get("failedAt")
    return out


def _answers():
    """answers.json: {inbox id: {choice, note, at}}."""
    a = store.read("answers.json", {})
    return a if isinstance(a, dict) else {}


def _answered_not_a_conflict(asked, answers):
    """Pair ids whose inbox ask the owner answered with Not a conflict: dismissed like the page button."""
    return {pid for pid, iid in asked.items() if (answers.get(iid) or {}).get("choice") == NOT_A_CONFLICT}


def _project_pr_refs(p):
    """Deduplicated PR refs on the project or any of its phases."""
    refs = list(p.get("prs") or [])
    for ph in p.get("phases") or []:
        for ref, _ in ph.get("prs") or []:
            refs.append(ref)
    return list(dict.fromkeys(r for r in refs if r is not None and str(r).strip()))


def _why_line(files):
    head = ", ".join(files[:3])
    more = len(files) - 3
    return f"Both change {head}" + (f" and {more} more" if more > 0 else "")


def fit_pairs(projects, files_by_pr, dismissed=(), hubs=None):
    """Pure overlap detector across open, non-done build projects of the same product.

    A file HUB_MIN or more of a product's open features change is a hub, not a clash; when `hubs`
    is a dict it receives {product: [hub files]} so the page can name them.

    Returns [{id, product, a, b, files, why}] sorted by (product, id).
    """
    dismissed_set = set(dismissed or ())
    files_by_pr = files_by_pr or {}
    by_product = {}
    for p in projects or ():
        if p.get("kind") != "build" or p.get("closedAt") or pm.done(p):
            continue
        pid = p.get("id")
        prod = p.get("product")
        if not pid or not prod:
            continue
        changed = {
            f
            for ref in _project_pr_refs(p)
            for f in (files_by_pr.get(ref) or ())
            if isinstance(f, str) and f
        }
        if changed:
            by_product.setdefault(prod, []).append((pid, changed))

    out = []
    for prod, entries in sorted(by_product.items()):
        seen = {}
        for _, files in entries:
            for f in files:
                seen[f] = seen.get(f, 0) + 1
        if hubs is not None and (h := sorted(f for f, n in seen.items() if n >= HUB_MIN)):
            hubs[prod] = h
        entries = [(pid, {f for f in files if seen[f] < HUB_MIN}) for pid, files in entries]
        entries.sort(key=lambda item: item[0])
        for i in range(len(entries)):
            id_a, files_a = entries[i]
            for j in range(i + 1, len(entries)):
                id_b, files_b = entries[j]
                if id_a == id_b:
                    continue
                pair_id = f"{id_a}:{id_b}"
                if pair_id in dismissed_set:
                    continue
                shared = sorted(files_a & files_b)
                if not shared:
                    continue
                out.append({
                    "id": pair_id,
                    "product": prod,
                    "a": id_a,
                    "b": id_b,
                    "files": shared,
                    "why": _why_line(shared),
                })
    out.sort(key=lambda item: (item["product"], item["id"]))
    return out


def _pr_files(pr_key):
    """Fetch changed file paths for one PR via gh pr view --json files."""
    repo, num = pr_key.split("#", 1)
    raw = sources.gh_json("pr", "view", num, "--repo", repo, "--json", "files")
    files = []
    for item in (raw or {}).get("files") or []:
        if isinstance(item, dict):
            path = item.get("path") or item.get("filename")
        elif isinstance(item, str):
            path = item
        else:
            path = None
        if isinstance(path, str) and path:
            files.append(path)
    return sorted(set(files))


def _normalize_projects(projects, products):
    """Resolve PR refs to owner/repo#N on shallow copies of eligible open build projects."""
    out = []
    for p in projects:
        prod = p.get("product")
        if prod not in products or p.get("kind") != "build" or p.get("closedAt") or pm.done(p):
            continue
        default_repo = (products[prod].get("repos") or [None])[0]
        refs = [sources.pr_key(r, default_repo) for r in _project_pr_refs(p)]
        phases = [{**ph, "prs": []} for ph in (p.get("phases") or [])]
        out.append({**p, "prs": list(dict.fromkeys(refs)), "phases": phases})
    return out


def _asked(st):
    """The pairs already asked about: {pair id: inbox id}, skipping an in-flight ask (None)."""
    return {k: v for k, v in st["asked"].items() if isinstance(v, str) and v}


def _compute(st, norm_projects, files_by_pr):
    """This run's pairs (tagged with the inbox id each was asked under), the asked map, and the hubs.
    A pair the owner answered Not a conflict stays out for good; it is not in `dismissed`, so
    Restore does not offer it."""
    asked = _asked(st)
    hidden = set(st["dismissed"]) | _answered_not_a_conflict(asked, _answers())
    hubs = {}
    pairs = fit_pairs(norm_projects, files_by_pr, hidden, hubs)
    for p in pairs:
        if p["id"] in asked:
            p["asked"] = asked[p["id"]]
    return pairs, asked, hubs

def run(dry=False, now=None):
    """Compute fit pairs across all products, fetch each open PR's files once, and save fit.json."""
    now = now or datetime.now(timezone.utc)
    products = store.products()
    norm_projects = _normalize_projects(store.projects(), products)
    all_keys = sorted({k for p in norm_projects for k in p["prs"]})
    warnings = []
    rows = sources.prs_for(all_keys, warnings) if all_keys else {}
    open_keys = sorted(k for k, row in rows.items() if row[2] not in ("Merged", "Closed"))

    files_by_pr = {}
    for k in open_keys:
        try:
            files_by_pr[k] = _pr_files(k)
        except FactoryError as e:
            warnings.append(f"PR {k} files not read: {e}")

    now_str = store.iso(now)
    if dry:
        st = state()
        pairs, asked, hubs = _compute(st, norm_projects, files_by_pr)
        return {"lastRun": now_str, "pairs": pairs, "dismissed": list(st["dismissed"]), "asked": asked,
                "hubs": hubs, "dry": True, "warnings": warnings}
    # A repo or an open PR's files that could not be read would drop real pairs: keep the last good
    # ones and fail. A single PR GitHub does not know (a typo in a plan) only skips that PR.
    fatal = [w for w in warnings if w.startswith("PRs of ") or " files not read: " in w]
    if fatal:
        with store.lock():
            st = state()
            st["warnings"], st["failedAt"] = fatal, now_str
            store.write(FIT_REL, st)
        raise FactoryError("fit check not saved, the last good pairs stay: " + "; ".join(fatal))
    with store.lock():
        st = state()
        pairs, asked, hubs = _compute(st, norm_projects, files_by_pr)
        new = {"lastRun": now_str, "pairs": pairs, "dismissed": list(st["dismissed"]),
               "dismissedPairs": dict(st["dismissedPairs"]), "asked": asked, "hubs": hubs}
        if warnings:
            new["skipped"] = warnings
        store.write(FIT_REL, new)
    return {"lastRun": now_str, "pairs": pairs, "dismissed": new["dismissed"], "asked": asked,
            "hubs": hubs, "dry": False, "warnings": warnings}


def dismiss(pair_id):
    """Dismiss a fit pair so the weekly check never flags it again."""
    if not isinstance(pair_id, str) or not pair_id.strip():
        raise FactoryError("pair id is required")
    with store.lock():
        st = state()
        dismissed = list(st["dismissed"])
        dismissed_pairs = dict(st.get("dismissedPairs") or {})
        idx = next((i for i, p in enumerate(st["pairs"]) if p.get("id") == pair_id), None)
        if idx is not None:
            pair = st["pairs"].pop(idx)
            dismissed_pairs[pair_id] = pair
            if pair_id not in dismissed:
                dismissed.append(pair_id)
        elif pair_id not in dismissed:
            raise FactoryError(f"no fit pair {pair_id!r} (run: factory pm fit)")
        st["dismissed"] = sorted(set(dismissed))
        st["dismissedPairs"] = dismissed_pairs
        store.write(FIT_REL, st)
    return {"pair": pair_id, "dismissed": st["dismissed"]}


def restore():
    """Restore all dismissed fit pairs."""
    with store.lock():
        st = state()
        restored = len(st["dismissed"])
        dismissed_pairs = dict(st.get("dismissedPairs") or {})
        existing = {p["id"] for p in st["pairs"] if isinstance(p, dict) and "id" in p}
        asked = _asked(st)
        for pid in st["dismissed"]:
            pair = dismissed_pairs.get(pid)
            if pair and pid not in existing:
                p_copy = dict(pair)
                if pid in asked:
                    p_copy["asked"] = asked[pid]
                else:
                    p_copy.pop("asked", None)
                st["pairs"].append(p_copy)
                existing.add(pid)
        st["pairs"].sort(key=lambda p: (p.get("product", ""), p.get("id", "")))
        st["dismissed"] = []
        st["dismissedPairs"] = {}
        store.write(FIT_REL, st)
    return {"restored": restored}


def ask(pair_id, now=None):
    """File one Inbox Decision to reconcile a pair; idempotent per pair_id."""
    if not isinstance(pair_id, str) or not pair_id.strip():
        raise FactoryError("pair id is required")
    thread = pm.agent_thread()
    if not thread:  # the answer must reach an agent that acts on it
        raise FactoryError(pm.NO_AGENT)
    with store.lock():
        st = state()
        existing_id = st["asked"].get(pair_id)
        if isinstance(existing_id, str) and existing_id:
            return {"id": existing_id, "pair": pair_id, "asked": existing_id, "alreadyAsked": True}
        if existing_id is None and pair_id in st["asked"]:
            raise FactoryError(f"fit ask for {pair_id!r} is already in flight")
        pair = next((p for p in st["pairs"] if p.get("id") == pair_id), None)
        if pair is None:
            if pair_id in st["dismissed"]:
                raise FactoryError(f"pair {pair_id!r} is dismissed (restore it first)")
            raise FactoryError(f"no fit pair {pair_id!r} (run: factory pm fit)")
        st["asked"][pair_id] = None
        store.write(FIT_REL, st)

    names = {p["id"]: p.get("name") or p["id"] for p in store.projects()}
    name_a = names.get(pair["a"], pair["a"])
    name_b = names.get(pair["b"], pair["b"])
    files = pair.get("files") or []
    first_file = files[0] if files else "shared files"
    title = f"Reconcile {name_a} and {name_b}: both change {first_file}"
    file_lines = "\n".join(f"- {f}" for f in files) if files else "- (none listed)"
    context = (f"Fit pair {pair_id}. Open PRs for {name_a} ({pair['a']}) and {name_b} ({pair['b']}) both touch:\n"
               f"{file_lines}")
    options = [
        ["a", f"Change {name_a}'s plan"],
        ["b", f"Change {name_b}'s plan"],
        ["c", "Merge both into one plan"],
        [NOT_A_CONFLICT, "Not a conflict"],
    ]
    why = pair.get("why") or f"Both change {first_file}"
    at = store.iso(now) if now is not None else None
    try:
        item = store.add_ask_item(
            pair["a"],
            "action",
            title,
            "Reconcile feature plans",
            context,
            options,
            "a",
            why,
            ASK_SENDER,
            thread,  # the PM agent gets the answer and tells the project that changes its plan
            at=at,
        )
    except Exception:
        with store.lock():
            st = state()
            if st["asked"].get(pair_id) is None:
                st["asked"].pop(pair_id, None)
                store.write(FIT_REL, st)
        raise

    with store.lock():
        st = state()
        st["asked"][pair_id] = item["id"]
        for p in st["pairs"]:
            if p.get("id") == pair_id:
                p["asked"] = item["id"]
        store.write(FIT_REL, st)

    lever = {
        k: item.get(k)
        for k in ("id", "project", "kind", "title", "short", "from", "at", "context", "options", "reco", "why", "thread")
    }
    lever["applied"], lever["isAction"], lever["target"] = False, True, "no session"
    return {"id": item["id"], "pair": pair_id, "asked": item["id"], "alreadyAsked": False, "lever": lever}
