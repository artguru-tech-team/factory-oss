"""The `factory doctor` checks, kept for the dashboard.

Some checks call the network (gh) or scan disk, so the page never runs them per load: GET /api/doctor returns the
last run, and the Refresh button (POST /api/doctor) runs them again. The last run is saved, so a restart keeps it.
"""
import os
import threading

from . import store

REL = "doctor.json"
_busy = threading.Lock()

# A check with nothing set up is fine, not broken: it says so in these words.
OFF = ("not configured", "not installed", "disabled", "no people configured")

# How to fix a check, by name or name prefix. Where the check's own message already says it, there is no entry.
FIX = (
    ("state", "Restrict the key file: chmod 600 on the .key file in the factory home."),
    ("relay", "Point it at a webhook: factory relay set --webhook <url>."),
    ("t3 database", "Open the T3 app once so it creates its database, or set FACTORY_T3_DB to its path."),
    ("token scan", "Old numbers: open T3's usage view. No cache found: set FACTORY_USAGE_CACHE to its path. A changed format: update factory."),
    ("gh", "Instance #1: sign in to GitHub with gh auth login. An added instance: factory --instance <id> secret set github-token."),
    ("repo ", "Check the owner/repo name given to factory product set, and that gh can read it."),
    ("access", "factory config set access.team https://<team>.cloudflareaccess.com and access.aud <tag>."),
)


def checks():
    """(name, ok, detail) for every check, as `factory doctor` prints them."""
    from . import digest, sources, support
    return [*sources.doctor_checks(), *digest.doctor_checks(), *support.doctor_checks(), *instances_checks(), *packs_checks()]


def packs_checks():
    """One row per pack directory, from `packs.doctor()`: a broken manifest or route fails here, not only in `pack doctor`."""
    from . import packs
    return [(f"pack {r['name']}", r["ok"], r["error"] or f"on: {', '.join(r['on_products']) or 'none'}") for r in packs.doctor()]


def instances_checks():
    """The registry parses, every instance home exists with mode 700, and every instance has an owner."""
    from . import team
    try:
        reg = store.instances()
        if reg is None:  # one instance: the output stays what it was
            return []
        if not store.is_primary():  # the other instances' ids and paths are the machine operator's to see
            return []
        bad = []
        for iid in reg:
            d = store.instance_dir(iid)
            if not os.path.isdir(d):
                bad.append(f"{iid}: {d} does not exist")
            elif (mode := os.stat(d).st_mode & 0o777) != 0o700:
                bad.append(f"{iid}: {d} has mode {oct(mode)}, want 0o700")
            else:
                with store.bind(d, iid):
                    if not team.has_owner():
                        bad.append(f"{iid}: no owner in team.people")
        return [("instances", not bad, "; ".join(bad) or f"{len(reg)} instance(s)"), *machine_repos_checks()]
    except store.FactoryError as e:
        return [("instances", False, str(e))]


def machine_repos_checks():
    """`machine_repos` in config.json must be {"<instance id>": ["owner/repo"]}: an old list grants no instance anything."""
    from . import sources
    if sources.machine_repos_shape_ok():
        return []
    return [("machine_repos", False, 'config.json machine_repos must be {"<instance id>": ["owner/repo", ...]}; the old list shape '
                                      "grants no added instance anything. Fix: factory config set machine_repos '{\"acme\": [\"org/repo\"]}'")]


def row(name, ok, detail):
    detail = str(detail)
    state = "fail" if not ok else "off" if detail.startswith(OFF) else "ok"
    fix = next((hint for prefix, hint in FIX if name.startswith(prefix)), "") if state != "ok" else ""
    return {"check": name, "ok": ok, "state": state, "detail": detail, "fix": fix}


def data():
    """The last run: {at, checks, running}. `at` is None until the first run."""
    last = store.read(REL, None)
    if not isinstance(last, dict) or not isinstance(last.get("checks"), list):  # none yet, or a broken file: as if never run
        last = {"at": None, "checks": []}
    return {"at": last.get("at"), "checks": [c for c in last["checks"] if isinstance(c, dict)], "running": _busy.locked()}


def run():
    """Run every check, save the result and return it. A run already under way is not started twice."""
    if not _busy.acquire(blocking=False):
        return data()
    try:
        try:
            rows = [row(*c) for c in checks()]
        except Exception as e:  # each check in sources catches its own errors; this guards the rest (digest, support): one 'doctor' row says why
            rows = [row("doctor", False, f"{type(e).__name__}: {e}")]
        store.write(REL, {"at": store.now_iso(), "checks": rows})
    finally:
        _busy.release()
    return data()
