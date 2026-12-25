"""Reads an instance's plan from a UNITS.md catalogue in a git repo; off unless config kit.repo is set, and deleted when no project uses source ds-kit."""

import os
import re
from datetime import date, timedelta

from . import config
from . import sources
from . import store
from .store import FactoryError


# ---------- DS migration kit (logic from the DS dashboard's build_progress.py) ----------

KIT_UNITS = "docs/ds-migration/UNITS.md"
# FAST-TRACK.md: "Week n still starts on 2026-09-28 + 7(n-1) days", except Phase 0 (v2 W1-W4), which
# it compresses into 2026-10-12 -> 2026-10-23 ("Where a Phase 0 ... date in another kit file differs, this file wins").
WEEK1 = date(2026, 9, 28)
COMPRESSED = (4, date(2026, 10, 12), date(2026, 10, 23))
PHASES = {"−1": "Prerequisites", "0": "Tools, tests, copy", "1": "Foundations", "2": "Primitives and shell",
          "FLIP": "Flip", "3": "Screens after the flip", "4": "Cleanup"}
PRE_FLIP = {"−1", "0", "1", "2", "FLIP"}  # progress.tpl.html: "Avant le flip (phases −1 à 2, FLIP)"


def kit_repo():
    """The design-kit git checkout. None on an added instance: it is a path on the machine, read with the machine's git."""
    v = None if store.added_instance() else config.get("kit.repo")
    return os.path.expanduser(v) if v else None


def kit_ref():
    return config.get("kit.ref", "main")


def kit_gh():
    return None if store.added_instance() else config.get("kit.gh")


def kit_notes():
    v = None if store.added_instance() else config.get("kit.notes")
    return os.path.expanduser(v) if v else None


def kit_bases():
    v = config.get("kit.bases") or []
    if not isinstance(v, list) or not all(isinstance(b, str) for b in v):
        raise FactoryError("kit.bases must be a JSON list of branch names (factory config set kit.bases --as-json '[...]')")
    return v


def kit_search_base():
    return config.get("kit.search_base", "develop")


def kit_search():
    return config.get("kit.search", "ds- in:head")


def show(path, ref=None):
    repo = kit_repo()
    if not repo:
        return ""
    ref = ref or kit_ref()
    try:
        return sources.run("git", "-C", repo, "show", f"{ref}:{path}")
    except FactoryError:
        return ""


def plain(cell):
    cell = re.sub(r"<br>\s*", " — ", cell)
    cell = re.sub(r"[*`]", "", cell)
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cell).strip()


def catalogue(text):
    units, on = [], False
    for line in text.splitlines():
        if line.startswith("## Catalogue"):
            on = True
            continue
        if on and line.startswith("## "):
            break
        if not on or not line.startswith("| ") or line.startswith("| ID") or line.startswith("|---"):
            continue
        c = [x.strip() for x in line.strip().strip("|").split(" | ")]
        if len(c) < 11:
            continue
        units.append({"id": plain(c[0]), "title": plain(c[2].split("<br>")[0]), "phase": plain(c[3]),
                      "week": plain(c[4]), "kitStatus": plain(c[10]).lower()})
    return units


def kit_prs():
    repo = kit_repo()
    gh = kit_gh()
    if not repo or not gh:
        return []
    out = []
    bases = kit_bases()
    search_base = kit_search_base()
    search_query = kit_search()
    for base in bases:
        search_arg = search_query if base == search_base else ""
        out += sources.gh_json("pr", "list", "--repo", gh, "--base", base, "--state", "all", "--limit", "300",
                       "--search", search_arg,
                       "--json", "number,state,headRefName,mergedAt")
    return out


def unit_match(unit_id, branch):
    return re.search(rf"/ds-{re.escape(unit_id.lower())}(-|$)", branch.lower()) is not None


def unit_status(u, mine):
    if any(p["state"] == "MERGED" for p in mine):
        return "merged"
    if any(p["state"] == "OPEN" for p in mine):
        return "in-pr"
    # "merged (PR #1081, ...)" and "done (answered ...)" count too; build_progress.py compares the whole
    # cell and reads them as to do, the one place this copy differs
    k = u["kitStatus"].split(" (")[0].strip()
    if k in ("released", "done", "merged", "in prod", "decided", "answered"):
        return "merged"
    if k.startswith("in review") or k.startswith("claimed"):
        return "in-pr"
    if "block" in k:
        return "blocked"
    return "todo"


def week_dates(week):
    m = re.search(r"\bW(\d+)", week or "")
    if not m:
        return None
    if int(m.group(1)) <= COMPRESSED[0]:
        return COMPRESSED[1], COMPRESSED[2]
    start = WEEK1 + timedelta(days=7 * (int(m.group(1)) - 1))
    return start, start + timedelta(days=4)


def kit_history():
    """([(day, unit count)], {unit id: first day its kit status read merged}) from every commit that touched UNITS.md.

    The status cell says what a unit is, not when it got there (its dates can be plans, like "scheduled 2026-11-09"),
    so a unit with no merged PR is dated by the commit that first marked it merged."""
    # ponytail: the commit day is when the kit recorded the unit, which trails the real day when status batches lag
    # (BASELINE, P1.06 and TRIAGE-DS land on 2026-11-08); a per-unit done date column would fix it if it matters
    repo = kit_repo()
    if not repo:
        return [], {}
    hist, done_on = [], {}
    log = sources.run("git", "-C", repo, "log", "--reverse", "--format=%H %cI", kit_ref(), "--", KIT_UNITS)
    for line in log.splitlines():
        sha, when = line.split()
        units = catalogue(show(KIT_UNITS, sha))
        hist.append((when[:10], len(units)))
        for u in units:
            # a reopened unit loses its date, so a mark that was later reverted never dates it
            if unit_status(u, []) == "merged":
                done_on.setdefault(u["id"], when[:10])
            else:
                done_on.pop(u["id"], None)
    return hist, done_on


def scope_history():
    """[(day, unit count)] from every commit that touched UNITS.md."""
    return kit_history()[0]


def ds_kit(today=None):
    """Phases, scopes, project-graph series, scope added and open PRs of the DS migration."""
    # no git fetch here: the DS dashboard cron fetches this ref every 10 minutes, and the build stays read-only
    repo = kit_repo()
    if not repo:
        return {}
    today = today or date.today()
    ref = kit_ref()
    units = catalogue(show(KIT_UNITS))
    if not units:
        raise FactoryError(f"no unit catalogue at {ref}:{KIT_UNITS}")
    prs = kit_prs()
    notes_path = kit_notes()
    notes = sources.read_json_file(notes_path) if notes_path else {}
    gh = kit_gh() or ""
    hist, done_on = kit_history()
    merged_on, open_prs = {}, set()
    for u in units:
        mine = [p for p in prs if unit_match(u["id"], p["headRefName"])]
        over = notes.get("status", {})
        u["status"] = over[u["id"]] if u["id"] in over else unit_status(u, mine)
        dates = sorted(sources.iso_day(p["mergedAt"]) for p in mine if p["state"] == "MERGED" and p["mergedAt"])
        merged_on[u["id"]] = dates[0] if dates else done_on.get(u["id"])
        if u["status"] == "in-pr" and gh:
            open_prs |= {f"{gh}#{p['number']}" for p in mine if p["state"] == "OPEN"}

    order = list(dict.fromkeys(u["phase"] for u in units))
    all_weeks = [w for w in (week_dates(u["week"]) for u in units) if w]
    phases = []
    for ph in order:
        mine = [u for u in units if u["phase"] == ph]
        weeks = [w for w in (week_dates(u["week"]) for u in mine) if w] or all_weeks
        n = lambda s: sum(1 for u in mine if u["status"] == s)  # noqa: E731
        phases.append([PHASES.get(ph, "Phase " + ph), n("merged"), len(mine), min(w[0] for w in weeks).isoformat(),
                       max(w[1] for w in weeks).isoformat(), n("in-pr"), n("blocked")])
    start = min(date.fromisoformat(p[3]) for p in phases)
    if today < start:
        raise FactoryError(f"the DS kit starts on {start}, after today")

    series = []
    for i in range((today - start).days + 1):
        d = (start + timedelta(days=i)).isoformat()
        scope = next((c for day, c in reversed(hist) if day <= d), hist[0][1] if hist else len(units))
        # merged units with no merged PR and no merged status in the UNITS.md history have no date: counted from the start
        done = sum(1 for u in units if u["status"] == "merged" and (merged_on[u["id"]] or "") <= d)
        series.append([scope, done])
    series[-1][0] = len(units)
    return {"phases": phases,
            "scopes": [["Whole programme", list(range(len(phases)))],
                       ["Before the flip", [i for i, ph in enumerate(order) if ph in PRE_FLIP]]],
            "added": len(units) - (hist[0][1] if hist else len(units)),
            "series": series, "prs": sorted(open_prs), "next": notes.get("next", []),
            "undatedMerged": sum(1 for u in units if u["status"] == "merged" and not merged_on[u["id"]])}
