"""Weekly PM fit check: flag pairs of open build features whose open PRs touch the same files.

Plain Python, no LLM: reads open build projects and their open PR file lists via `gh`,
detects same-product overlaps, and lets the owner dismiss pairs or file an Inbox Decision.
State lives in fit.json.
"""
from datetime import datetime, timezone

from . import pm, relay, sources, store
from .store import FactoryError

FIT_REL = "fit.json"
ASK_SENDER = "pm-fit"
NOT_A_CONFLICT = "d"  # the ask's option that dismisses the pair, like the page's Not a conflict
HUB_MIN = 4  # ponytail: a file 4+ open features of one product change is a hub (cli, the page), not a clash; make it config if a product needs another bar
REASON_MAX = 300


def state():
    """fit.json, refused unless it has {lastRun, pairs, dismissed, asked}."""
    data = store.read(FIT_REL, {"lastRun": None, "pairs": [], "dismissed": [], "dismissedPairs": {}, "asked": {}, "planPairs": {}})
    if not isinstance(data, dict):
        raise FactoryError(f"{store.path(FIT_REL)} is not a fit check state file: fix or restore it")
    last_run = data.get("lastRun")
    pairs = data.setdefault("pairs", [])
    dismissed = data.setdefault("dismissed", [])
    dismissed_pairs = data.setdefault("dismissedPairs", {})
    asked = data.setdefault("asked", {})
    plan_pairs = data.setdefault("planPairs", {})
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
        and isinstance(plan_pairs, dict)
        and all(isinstance(k, str) and isinstance(v, dict) for k, v in plan_pairs.items())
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


def _open_build(p):
    return p.get("kind") == "build" and not p.get("closedAt") and not pm.done(p)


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
        if not _open_build(p):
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
        if prod not in products or not _open_build(p):
            continue
        default_repo = (products[prod].get("repos") or [None])[0]
        refs = [sources.pr_key(r, default_repo) for r in _project_pr_refs(p)]
        phases = [{**ph, "prs": []} for ph in (p.get("phases") or [])]
        out.append({**p, "prs": list(dict.fromkeys(refs)), "phases": phases})
    return out


def _asked(st):
    """The pairs already asked about: {pair id: inbox id}, skipping an in-flight ask (None)."""
    return {k: v for k, v in st["asked"].items() if isinstance(v, str) and v}


def _merge_plan_pair(pairs, plan_pair):
    """Merge one plan pair into `pairs`: enrich a file pair to source='both' or add/replace the plan pair."""
    pid = plan_pair["id"]
    reason = plan_pair["why"]
    existing = next((p for p in pairs if p.get("id") == pid), None)
    if existing is not None:
        if existing.get("files"):
            existing["reason"] = reason
            existing["source"] = "both"
        else:
            existing.update(plan_pair)
    else:
        pairs.append(dict(plan_pair))


def add_plan_pair(a, b, reason, now=None):
    """Add or update a plan-reading conflict pair between two open build projects of the same product."""
    if not isinstance(a, str) or not a.strip() or not isinstance(b, str) or not b.strip():
        raise FactoryError("two project ids are required")
    a, b = a.strip(), b.strip()
    if a == b:
        raise FactoryError("cannot pair a project with itself")
    if not isinstance(reason, str):
        raise FactoryError("reason is required")
    reason = reason.strip()
    if not reason:
        raise FactoryError("reason is required")
    if len(reason) > REASON_MAX:
        raise FactoryError(f"reason must be at most {REASON_MAX} characters (got {len(reason)})")

    by_id = {p.get("id"): p for p in store.projects() if isinstance(p, dict) and p.get("id")}
    for pid in (a, b):
        if pid not in by_id:
            raise FactoryError(f"unknown project {pid!r}")
    pa, pb = by_id[a], by_id[b]
    for pid, proj in ((a, pa), (b, pb)):
        if proj.get("closedAt"):
            raise FactoryError(f"project {pid!r} is closed")
        if proj.get("kind") != "build":
            raise FactoryError(f"project {pid!r} is not a build project")
        if pm.done(proj):
            raise FactoryError(f"project {pid!r} is already done")
    prod_a, prod_b = pa.get("product"), pb.get("product")
    if not prod_a or prod_a != prod_b:
        raise FactoryError(f"projects {a!r} and {b!r} belong to different products ({prod_a!r} vs {prod_b!r})")

    id_a, id_b = sorted((a, b))
    pair_id = f"{id_a}:{id_b}"
    now_str = store.iso(now or datetime.now(timezone.utc))
    plan_pair = {
        "id": pair_id,
        "product": prod_a,
        "a": id_a,
        "b": id_b,
        "files": [],
        "why": reason,
        "source": "plan",
        "at": now_str,
    }
    with store.lock():
        st = state()
        if pair_id in st["dismissed"]:
            raise FactoryError(f"pair {pair_id!r} is dismissed: restore it first")
        asked = _asked(st)
        if pair_id in _answered_not_a_conflict(asked, _answers()):
            raise FactoryError(f"pair {pair_id!r} was answered not a conflict")
        st["planPairs"][pair_id] = plan_pair
        _merge_plan_pair(st["pairs"], plan_pair)
        if pair_id in asked:
            for p in st["pairs"]:
                if p.get("id") == pair_id:
                    p["asked"] = asked[pair_id]
        st["pairs"].sort(key=lambda p: (p.get("product", ""), p.get("id", "")))
        store.write(FIT_REL, st)
    return dict(plan_pair)


def plans():
    """Text summary of open, non-done build projects per product and current fit pairs (pure read, no gh)."""
    products = store.products()
    by_product = {}
    for p in store.projects():
        prod = p.get("product")
        if prod not in products or not _open_build(p):
            continue
        by_product.setdefault(prod, []).append(p)

    lines = []
    for prod in sorted(by_product):
        prod_name = products[prod].get("name") or prod
        lines.append(f"== {prod_name} ({prod}) ==")
        default_repo = (products[prod].get("repos") or [None])[0]
        for p in sorted(by_product[prod], key=lambda item: item["id"]):
            lines.append(f"- {p['id']}: {p.get('name') or p['id']}")
            phases = [
                f"{ph.get('name', '?')} {ph.get('merged', 0)}/{ph.get('total', 0)}"
                for ph in (p.get("phases") or [])
            ]
            lines.append(f"  phases: {', '.join(phases) if phases else 'none'}")
            nxt = [str(x) for x in (p.get("next") or []) if x is not None and str(x).strip()]
            lines.append(f"  next: {'; '.join(nxt) if nxt else 'none'}")
            refs = []
            for r in _project_pr_refs(p):
                try:
                    refs.append(sources.pr_key(r, default_repo))
                except FactoryError:
                    refs.append(str(r))
            lines.append(f"  prs: {', '.join(refs) if refs else 'none'}")
    if not lines:
        lines.append("No open build projects.")

    lines.append("")
    lines.append("== Current fit pairs ==")
    cur = data()
    if cur.get("error"):
        lines.append(f"error: {cur['error']}")
    elif cur.get("pairs"):
        for pair in cur["pairs"]:
            extra = f" (plan: {pair['reason']})" if pair.get("reason") else ""
            lines.append(f"- {pair['id']}: {pair.get('why') or ''}{extra}")
    else:
        lines.append("none")
    return "\n".join(lines)


def _compute(st, norm_projects, files_by_pr):
    """This run's pairs (tagged with the inbox id each was asked under), the asked map, and the hubs.
    A pair the owner answered Not a conflict stays out for good; it is not in `dismissed`, so
    Restore does not offer it."""
    asked = _asked(st)
    hidden = set(st["dismissed"]) | _answered_not_a_conflict(asked, _answers())
    hubs = {}
    pairs = fit_pairs(norm_projects, files_by_pr, hidden, hubs)
    eligible = {p["id"] for p in norm_projects}
    for pid, pp in (st.get("planPairs") or {}).items():
        if pid in hidden:
            continue
        if pp.get("a") not in eligible or pp.get("b") not in eligible:
            continue
        _merge_plan_pair(pairs, pp)
    pairs.sort(key=lambda p: (p.get("product", ""), p.get("id", "")))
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
               "dismissedPairs": dict(st["dismissedPairs"]), "asked": asked, "hubs": hubs,
               "planPairs": dict(st["planPairs"])}
        if warnings:
            new["skipped"] = warnings
        store.write(FIT_REL, new)
    try:
        thread = pm.agent_thread()
        if thread:
            shared = sum(1 for p in pairs if p.get("files"))
            msg = (
                f"Weekly fit check ran: {shared} pairs from shared files. "
                "Read the open plans with `factory pm fit --plans` and add the pairs that clash "
                'in behaviour with `factory pm fit-add A B --reason "..."`.'
            )
            relay.enqueue_message(thread, msg, kind=pm.PING_KIND, label="PM")
    except Exception as e:
        warnings.append(f"could not notify PM agent: {e or type(e).__name__}")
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
        # planPairs keeps the pair: `dismissed` hides it from every run, and Restore brings it back for good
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
    files = [store.strip_links(f) for f in (pair.get("files") or [])]
    first_file = files[0] if files else "shared files"
    raw_reason = pair.get("reason") or (pair.get("why") if pair.get("source") == "plan" else None)
    reason = store.strip_links(raw_reason) if raw_reason else None
    clean_a, clean_b = store.strip_links(name_a), store.strip_links(name_b)
    if files:
        title = f"Reconcile {clean_a} and {clean_b}: both change {first_file}"
        context = (f"Fit pair {pair_id}. Open PRs for {clean_a} ({pair['a']}) and {clean_b} ({pair['b']}) both touch:\n"
                   + "\n".join(f"- {f}" for f in files) + (f"\nFrom the plans: {reason}" if reason else ""))
    else:
        title = f"Reconcile {clean_a} and {clean_b}: their plans clash"
        context = f"Fit pair {pair_id}, read from the plans of {clean_a} ({pair['a']}) and {clean_b} ({pair['b']}): {reason}"
    options = [
        ["a", f"Change {clean_a}'s plan"],
        ["b", f"Change {clean_b}'s plan"],
        ["c", "Merge both into one plan"],
        [NOT_A_CONFLICT, "Not a conflict"],
    ]
    why = store.strip_links(pair.get("why")) if pair.get("why") else f"Both change {first_file}"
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
