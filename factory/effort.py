"""Whole-factory agent pool and effort dial allocation.

Maintains the shared pool of parallel agents across projects, per-project
effort levels (0-5), reviewers and capacity, project history pace,
and computes live delivery date recalculations.
"""
import datetime
import math
import re

from . import config, store
from .store import FactoryError

DEFAULT_POOL = 12
MIN_POOL = 2
MAX_POOL = 30
WARN_POOL = 18
QUOTA_WARN_MSG = "Above 18 agents the worker accounts run out of quota in about 3 days (quota board)."

DEFAULT_LEVEL = 1
MIN_LEVEL = 0
MAX_LEVEL = 5

DEFAULT_RATE = 0.5  # units per agent-day
CAP_PER_PROJECT = 6  # max parallel agents per project

DEFAULT_REVIEWER_ID = "you"
DEFAULT_REVIEWERS = [
    {"id": "you", "name": "You", "rate": 6},
    {"id": "alex", "name": "Alex", "rate": 4},
]
MIN_REVIEW_RATE = 1
MAX_REVIEW_RATE = 20

EFFORT_REL = "effort.json"


def load():
    """Load effort dictionary from effort.json (or defaults if missing/empty)."""
    cfg = store.read(EFFORT_REL, {})
    if not isinstance(cfg, dict):
        return {}
    return cfg


def pool_warning(pool):
    """Warning string if pool exceeds the quota cliff, otherwise None."""
    if isinstance(pool, (int, float)) and pool > WARN_POOL:
        return QUOTA_WARN_MSG
    return None


def get_pool():
    """Get current agent pool count (int between MIN_POOL and MAX_POOL)."""
    cfg = load()
    val = cfg.get("pool")
    if val is None:
        val = config.get("effort.pool", DEFAULT_POOL)
    try:
        val = int(val)
    except (TypeError, ValueError):
        val = DEFAULT_POOL
    return max(MIN_POOL, min(MAX_POOL, val))


def set_pool(count):
    """Set the agent pool count. Validates MIN_POOL <= count <= MAX_POOL."""
    if isinstance(count, bool) or not isinstance(count, (int, float, str)):
        raise FactoryError(f"pool must be an integer between {MIN_POOL} and {MAX_POOL}")
    try:
        if isinstance(count, float):
            if not count.is_integer():
                raise ValueError
            val = int(count)
        else:
            val = int(count)
    except (TypeError, ValueError):
        raise FactoryError(f"pool must be an integer between {MIN_POOL} and {MAX_POOL}")

    if val < MIN_POOL:
        raise FactoryError(f"pool must be at least {MIN_POOL} agents")
    if val > MAX_POOL:
        raise FactoryError(f"pool cannot exceed {MAX_POOL} agents")

    with store.lock():
        cfg = load()
        cfg["pool"] = val
        store.write(EFFORT_REL, cfg)
    return val


def validate_level(val):
    """Validate effort level: integer between MIN_LEVEL (0) and MAX_LEVEL (5)."""
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise FactoryError(f"level must be an integer between {MIN_LEVEL} and {MAX_LEVEL}")
    try:
        if isinstance(val, float):
            if not val.is_integer():
                raise ValueError
            lvl = int(val)
        else:
            lvl = int(val)
    except (TypeError, ValueError):
        raise FactoryError(f"level must be an integer between {MIN_LEVEL} and {MAX_LEVEL}")

    if lvl < MIN_LEVEL or lvl > MAX_LEVEL:
        raise FactoryError(f"level must be an integer between {MIN_LEVEL} and {MAX_LEVEL}")
    return lvl


def project_metrics(p):
    """Extract (total, merged, in_pr, blocked, waiting, due) from project dict or phase list."""
    if "total" in p and "merged" in p:
        total = p.get("total", 0)
        merged = p.get("merged", 0)
        in_pr = p.get("inPR", p.get("in_pr", 0))
        blocked = p.get("blocked", 0)
        waiting = p.get("waiting", 0)
        due = p.get("due")
        return total, merged, in_pr, blocked, waiting, due

    phases = p.get("phases") or []
    total = 0
    merged = 0
    in_pr = 0
    blocked = 0
    due = None
    for ph in phases:
        if isinstance(ph, (list, tuple)):
            # [name, merged, total, start, due, inPR, blocked]
            if len(ph) > 1 and isinstance(ph[1], (int, float)):
                merged += ph[1]
            if len(ph) > 2 and isinstance(ph[2], (int, float)):
                total += ph[2]
            if len(ph) > 4 and ph[4]:
                due = ph[4]
            if len(ph) > 5 and isinstance(ph[5], (int, float)):
                in_pr += ph[5]
            if len(ph) > 6 and isinstance(ph[6], (int, float)):
                blocked += ph[6]
        elif isinstance(ph, dict):
            merged += ph.get("merged", 0)
            total += ph.get("total", 0)
            if ph.get("due"):
                due = ph.get("due")
            in_pr += ph.get("inPR", ph.get("in_pr", 0))
            blocked += ph.get("blocked", 0)
    waiting = p.get("waiting", 0)
    return total, merged, in_pr, blocked, waiting, due


def get_level(project_id, default=None):
    """Get effort level for a project (0-5)."""
    cfg = load()
    levels = cfg.get("levels", {})
    if project_id in levels:
        try:
            return validate_level(levels[project_id])
        except FactoryError:
            pass
    if default is not None:
        return default
    try:
        p = store.find_project(project_id)
        total, _, _, _, _, _ = project_metrics(p)
        return 0 if total == 0 else DEFAULT_LEVEL
    except Exception:
        return DEFAULT_LEVEL


def get_levels():
    """Get dictionary of all project effort levels."""
    cfg = load()
    levels = dict(cfg.get("levels", {}))
    for p in store.projects():
        pid = p["id"]
        if pid not in levels:
            total, _, _, _, _, _ = project_metrics(p)
            levels[pid] = 0 if total == 0 else DEFAULT_LEVEL
    return levels


def set_level(project_id, level, check_project=True):
    """Set effort level (0-5) for a project."""
    lvl = validate_level(level)
    if check_project:
        all_ps = store.projects()
        if all_ps:
            store.find_project(project_id)
    with store.lock():
        cfg = load()
        levels = cfg.setdefault("levels", {})
        levels[project_id] = lvl
        store.write(EFFORT_REL, cfg)
    return lvl


def set_levels(levels_dict):
    """Set multiple project levels at once."""
    if not isinstance(levels_dict, dict):
        raise FactoryError("levels must be a dictionary mapping project id to level")
    validated = {}
    for pid, lvl in levels_dict.items():
        if not isinstance(pid, str) or not pid:
            raise FactoryError(f"invalid project id: {pid!r}")
        validated[pid] = validate_level(lvl)
    with store.lock():
        cfg = load()
        levels = cfg.setdefault("levels", {})
        levels.update(validated)
        store.write(EFFORT_REL, cfg)
    return levels


def is_paused(project_id):
    """True if project effort level is 0 (paused)."""
    cfg = load()
    levels = cfg.get("levels", {})
    if project_id in levels:
        try:
            return validate_level(levels[project_id]) == 0
        except FactoryError:
            return False
    try:
        p = store.find_project(project_id)
        total, _, _, _, _, _ = project_metrics(p)
        return total > 0 and get_level(project_id) == 0
    except Exception:
        return False


def project_workers(project_id, allocation=None):
    """Integer parallel workers allocated to a project for dispatch/nudges.

    Returns 0 if project is paused (level 0), completed (done), or has no plan units.
    Otherwise returns round(eff) bounded between 1 and store.MAX_WORKERS (4).
    """
    if is_paused(project_id):
        return 0
    if allocation is None:
        try:
            p = store.find_project(project_id)
            total, merged, _, _, _, _ = project_metrics(p)
            if total == 0 or total <= merged:
                return 0
            allocation = calculate_allocation(projects=[p])
        except Exception:
            return 0
    info = allocation.get(project_id, {})
    kind = info.get("kind")
    if kind in ("paused", "done", "noplan"):
        return 0
    eff = info.get("eff")
    if eff is None:
        return 0
    return max(1, min(store.MAX_WORKERS, round(eff)))


def validate_reviewer_rate(val):
    """Validate reviewer capacity: integer between MIN_REVIEW_RATE (1) and MAX_REVIEW_RATE (20)."""
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise FactoryError(f"reviewer rate must be an integer between {MIN_REVIEW_RATE} and {MAX_REVIEW_RATE}")
    try:
        if isinstance(val, float):
            if not val.is_integer():
                raise ValueError
            r = int(val)
        else:
            r = int(val)
    except (TypeError, ValueError):
        raise FactoryError(f"reviewer rate must be an integer between {MIN_REVIEW_RATE} and {MAX_REVIEW_RATE}")
    if r < MIN_REVIEW_RATE or r > MAX_REVIEW_RATE:
        raise FactoryError(f"reviewer rate must be between {MIN_REVIEW_RATE} and {MAX_REVIEW_RATE}")
    return r


def get_reviewers():
    """Get list of reviewers: [{id, name, rate}]. Always includes 'you'."""
    cfg = load()
    stored = cfg.get("reviewers")
    if not stored or not isinstance(stored, list):
        return [dict(r) for r in DEFAULT_REVIEWERS]
    res = []
    has_you = False
    for r in stored:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id", "")).strip()
        name = str(r.get("name", "")).strip() or rid
        rate = r.get("rate", 4)
        try:
            rate = validate_reviewer_rate(rate)
        except FactoryError:
            rate = 4
        if rid:
            res.append({"id": rid, "name": name, "rate": rate})
            if rid == DEFAULT_REVIEWER_ID:
                has_you = True
    if not has_you:
        res.insert(0, dict(DEFAULT_REVIEWERS[0]))
    return res


def get_reviewer(reviewer_id):
    """Find reviewer by id or name, or None."""
    for r in get_reviewers():
        if r["id"] == reviewer_id or r["name"].lower() == reviewer_id.lower():
            return r
    return None


def add_reviewer(name, rate=4, reviewer_id=None):
    """Add a new collaborator for reviews."""
    if not isinstance(name, str) or not name.strip():
        raise FactoryError("reviewer name cannot be empty")
    name = name.strip()
    rate = validate_reviewer_rate(rate)

    if reviewer_id is not None:
        if not isinstance(reviewer_id, str) or not reviewer_id.strip():
            raise FactoryError("reviewer id cannot be empty")
        rid = reviewer_id.strip().lower()
    else:
        slug = re.sub(r"[^a-z0-9_-]", "", name.lower().replace(" ", "_"))
        rid = slug or "reviewer"

    with store.lock():
        cfg = load()
        reviewers = get_reviewers()
        base_id = rid
        counter = 1
        while any(r["id"] == rid for r in reviewers):
            rid = f"{base_id}_{counter}"
            counter += 1

        new_rev = {"id": rid, "name": name, "rate": rate}
        reviewers.append(new_rev)
        cfg["reviewers"] = reviewers
        store.write(EFFORT_REL, cfg)
        return new_rev


def remove_reviewer(reviewer_id):
    """Remove a collaborator. Default reviewer 'you' cannot be removed."""
    if not reviewer_id or reviewer_id == DEFAULT_REVIEWER_ID:
        raise FactoryError("cannot remove default reviewer 'you'")
    with store.lock():
        cfg = load()
        reviewers = get_reviewers()
        new_revs = [r for r in reviewers if r["id"] != reviewer_id]
        if len(new_revs) == len(reviewers):
            raise FactoryError(f"no reviewer with id {reviewer_id!r}")
        cfg["reviewers"] = new_revs

        assignments = cfg.get("reviewer_assignments", {})
        changed_assignments = False
        for pid, rid in list(assignments.items()):
            if rid == reviewer_id:
                assignments[pid] = DEFAULT_REVIEWER_ID
                changed_assignments = True
        if changed_assignments:
            cfg["reviewer_assignments"] = assignments

        store.write(EFFORT_REL, cfg)
        return True


def set_reviewer_rate(reviewer_id, rate):
    """Set the daily review capacity for a reviewer."""
    r_val = validate_reviewer_rate(rate)
    with store.lock():
        cfg = load()
        reviewers = get_reviewers()
        target = None
        for r in reviewers:
            if r["id"] == reviewer_id:
                r["rate"] = r_val
                target = r
                break
        if not target:
            raise FactoryError(f"no reviewer with id {reviewer_id!r}")
        cfg["reviewers"] = reviewers
        store.write(EFFORT_REL, cfg)
        return target


def get_reviewer_assignment(project_id):
    """Get the assigned reviewer id for a project (default 'you')."""
    cfg = load()
    assignments = cfg.get("reviewer_assignments", {})
    return assignments.get(project_id, DEFAULT_REVIEWER_ID)


def project_reviewer(project_id):
    """Get the assigned reviewer dict {id, name, rate} for a project."""
    rid = get_reviewer_assignment(project_id)
    rev = get_reviewer(rid)
    if rev:
        return dict(rev)
    return dict(DEFAULT_REVIEWERS[0])


def reviewer_name(project_id):
    """Who agents are told reviews a project's PRs: the team's reviewers, else the dial's collaborator.
    Capacity and ETA stay with the collaborator."""
    from . import team  # late: team reads config, which this module must not need at load
    return ", ".join(team.reviewers(project_id)) or project_reviewer(project_id)["name"]


def reviewer_workloads(reviewers=None, reviewer_assignments=None, projects=None, levels=None, allocation=None):
    """Workload and bottleneck metrics for each reviewer across projects."""
    if reviewers is None:
        reviewers = get_reviewers()
    if reviewer_assignments is None:
        reviewer_assignments = get_reviewer_assignments()
    if projects is None:
        projects = store.projects()
    if levels is None:
        levels = get_levels()
    if allocation is None:
        allocation = calculate_allocation(
            projects=projects,
            levels=levels,
            reviewers=reviewers,
            reviewer_assignments=reviewer_assignments,
        )

    out = []
    for r in reviewers:
        rid = r["id"]
        assigned = [p["id"] for p in projects if reviewer_assignments.get(p["id"], DEFAULT_REVIEWER_ID) == rid]
        active = []
        tot_weight = 0
        bn_count = 0
        for pid in assigned:
            info = allocation.get(pid, {})
            lvl = levels.get(pid, 0)
            if info.get("kind") == "eta" or (lvl > 0 and info.get("rem", 1) > 0 and info.get("kind") != "done"):
                active.append(pid)
                tot_weight += lvl
            if info.get("bn") == "rev" and info.get("who") == rid:
                bn_count += 1
        out.append({
            "id": rid,
            "name": r["name"],
            "rate": r["rate"],
            "assigned_projects": assigned,
            "assigned_count": len(assigned),
            "active_projects": active,
            "active_count": len(active),
            "total_weight": tot_weight,
            "bottleneck_count": bn_count,
            "is_bottleneck": bn_count > 0,
        })
    return out


def reviewer_bottleneck_note(workloads=None, allocation=None):
    """Reviewer bottleneck summary note matching prototype v2.

    If any reviewer is bottlenecked:
      '<Name> is/are the limit on K project(s). More agents will not move those.'
    Otherwise:
      'Agents are the limit everywhere, not reviewers. Assign collaborators per project to relieve review load.'
    """
    if workloads is None:
        workloads = reviewer_workloads(allocation=allocation)
    bound = [(w["name"], w["bottleneck_count"]) for w in workloads if w.get("bottleneck_count", 0) > 0]
    if bound:
        clauses = [
            f"{name} {'are' if name == 'You' else 'is'} the limit on {k} project{'s' if k > 1 else ''}"
            for name, k in bound
        ]
        return ". ".join(clauses) + ". More agents will not move those."
    return "Agents are the limit everywhere, not reviewers. Assign collaborators per project to relieve review load."


def get_reviewer_assignments():
    """Get all project reviewer assignments {project_id: reviewer_id}."""
    cfg = load()
    assignments = dict(cfg.get("reviewer_assignments", {}))
    for p in store.projects():
        pid = p["id"]
        if pid not in assignments:
            assignments[pid] = DEFAULT_REVIEWER_ID
    return assignments


def set_reviewer_assignment(project_id, reviewer_id, check_project=True):
    """Assign a reviewer to a project."""
    if not isinstance(reviewer_id, str) or not reviewer_id.strip():
        raise FactoryError("reviewer id cannot be empty")
    reviewer_id = reviewer_id.strip()

    reviewers = get_reviewers()
    if not any(r["id"] == reviewer_id for r in reviewers):
        raise FactoryError(f"no reviewer with id {reviewer_id!r} (available: {', '.join(r['id'] for r in reviewers)})")

    if check_project:
        all_ps = store.projects()
        if all_ps:
            store.find_project(project_id)

    with store.lock():
        cfg = load()
        assignments = cfg.setdefault("reviewer_assignments", {})
        assignments[project_id] = reviewer_id
        store.write(EFFORT_REL, cfg)
        return reviewer_id


def set_reviewer_assignments(assignments_dict):
    """Set multiple reviewer assignments {project_id: reviewer_id}."""
    if not isinstance(assignments_dict, dict):
        raise FactoryError("assignments must be a dictionary")
    reviewers = {r["id"] for r in get_reviewers()}
    for pid, rid in assignments_dict.items():
        if not isinstance(pid, str) or not pid:
            raise FactoryError(f"invalid project id: {pid!r}")
        if rid not in reviewers:
            raise FactoryError(f"no reviewer with id {rid!r}")
    with store.lock():
        cfg = load()
        assignments = cfg.setdefault("reviewer_assignments", {})
        assignments.update(assignments_dict)
        store.write(EFFORT_REL, cfg)
        return assignments


def calculate_allocation(projects=None, pool=None, levels=None, reviewers=None, reviewer_assignments=None, today=None):
    """Compute agent and reviewer allocation across projects.

    Implements the validated allocation algorithm from the effort dial prototype.
    """
    if pool is None:
        pool = get_pool()
    if levels is None:
        levels = get_levels()
    if reviewers is None:
        reviewers = get_reviewers()
    if reviewer_assignments is None:
        reviewer_assignments = get_reviewer_assignments()
    if projects is None:
        projects = store.projects()
    if today is None:
        today = datetime.date.today()
    elif isinstance(today, str):
        today = datetime.date.fromisoformat(today[:10])

    rev_rate_map = {r["id"]: r["rate"] for r in reviewers}

    proj_info = {}
    for p in projects:
        pid = p["id"]
        total, merged, in_pr, blocked, waiting, due = project_metrics(p)
        rem = total - merged
        lvl = levels.get(pid, 0 if total == 0 else DEFAULT_LEVEL)
        who = reviewer_assignments.get(pid, DEFAULT_REVIEWER_ID)
        proj_info[pid] = {
            "total": total,
            "merged": merged,
            "rem": rem,
            "waiting": waiting,
            "due": due,
            "level": lvl,
            "who": who,
        }

    active = [pid for pid, info in proj_info.items() if info["level"] > 0 and info["rem"] > 0]
    total_weight = sum(proj_info[pid]["level"] for pid in active) or 1

    reviewer_weights = {}
    for pid in active:
        who = proj_info[pid]["who"]
        reviewer_weights[who] = reviewer_weights.get(who, 0) + proj_info[pid]["level"]

    used = 0.0
    res = {}

    for pid, info in proj_info.items():
        total = info["total"]
        rem = info["rem"]
        lvl = info["level"]
        who = info["who"]
        waiting = info["waiting"]
        due_str = info["due"]

        if total == 0:
            res[pid] = {"kind": "noplan"}
            continue
        if rem <= 0:
            res[pid] = {"kind": "done"}
            continue
        if lvl == 0:
            res[pid] = {"kind": "paused"}
            continue

        share = pool * lvl / total_weight
        cap = min(CAP_PER_PROJECT, max(1, math.ceil(rem / 2)))
        eff = min(share, cap)
        used += eff

        agent_rate = eff * DEFAULT_RATE
        total_rev_weight = reviewer_weights.get(who, 1)
        raw_rev_rate = rev_rate_map.get(who, 0)
        rev_rate = (raw_rev_rate * lvl / total_rev_weight) if total_rev_weight > 0 else 0.0

        eff_rev_rate = max(0.01, rev_rate)
        eff_agent_rate = max(0.01, agent_rate)
        pace = min(eff_agent_rate, eff_rev_rate)

        if rev_rate < agent_rate:
            bn = "rev"
        elif share > cap:
            bn = "cap"
        else:
            bn = "agents"

        days = math.ceil(rem / pace) + waiting
        eta_date = today + datetime.timedelta(days=days)
        eta_str = eta_date.isoformat()

        need = None
        if due_str:
            try:
                due_date = datetime.date.fromisoformat(due_str[:10])
                left = (due_date - today).days - waiting
                if left <= 0:
                    need = float("inf")
                else:
                    need = rem / left / DEFAULT_RATE
            except (ValueError, TypeError):
                need = None

        res[pid] = {
            "kind": "eta",
            "who": who,
            "share": round(share, 3),
            "eff": round(eff, 3),
            "cap": cap,
            "rate": round(pace, 3),
            "agentRate": round(agent_rate, 3),
            "revRate": round(rev_rate, 3),
            "bn": bn,
            "days": days,
            "eta": eta_str,
            "due": due_str,
            "need": round(need, 3) if need is not None and need != float("inf") else ("Infinity" if need == float("inf") else None),
        }

    res["_idle"] = round(max(0.0, pool - used), 3)
    return res


# ---------- Unit 3: Project History Pace & Delivery Date Recalculation ----------

def project_history_pace(p, days=7, today=None):
    """Compute historical merge velocity and forecast from a project's history snapshots.

    Reads p['history'] recorded by plan snapshots:
      {date: [scope, merged]}
    Computes velocity over the specified window (default 7 days) and overall since start.
    """
    if today is None:
        today = datetime.date.today()
    elif isinstance(today, str):
        today = datetime.date.fromisoformat(today[:10])

    total, merged, in_pr, blocked, waiting, due = project_metrics(p)
    rem = max(0, total - merged)

    hist = sorted(p.get("history", {}).items())

    # Find earliest start date from phases or history
    start_date = None
    phases = p.get("phases") or []
    for ph in phases:
        st = None
        if isinstance(ph, (list, tuple)) and len(ph) > 3 and ph[3]:
            st = ph[3]
        elif isinstance(ph, dict) and ph.get("start"):
            st = ph.get("start")
        if st:
            try:
                d = datetime.date.fromisoformat(st[:10])
                if start_date is None or d < start_date:
                    start_date = d
            except (ValueError, TypeError):
                pass
    if start_date is None and hist:
        try:
            start_date = datetime.date.fromisoformat(hist[0][0][:10])
        except (ValueError, TypeError):
            pass
    if start_date is None:
        start_date = today

    earliest = min(start_date, today)
    span = max(1, (today - earliest).days)

    # Filter snapshots up to today
    snapshots_up_to_today = []
    for d_str, v in hist:
        if d_str[:10] <= today.isoformat():
            m_val = v[1] if isinstance(v, (list, tuple)) and len(v) > 1 else (v if isinstance(v, (int, float)) else 0)
            snapshots_up_to_today.append((datetime.date.fromisoformat(d_str[:10]), m_val))

    current_merged = merged
    if snapshots_up_to_today:
        current_merged = max(merged, snapshots_up_to_today[-1][1])

    window_start = today - datetime.timedelta(days=days)
    merged_at_window_start = 0
    if snapshots_up_to_today:
        for snap_d, snap_m in reversed(snapshots_up_to_today):
            if snap_d <= window_start:
                merged_at_window_start = snap_m
                break
        else:
            merged_at_window_start = snapshots_up_to_today[0][1]

    delta_merged = max(0, current_merged - merged_at_window_start)
    window_days = max(1, min(days, span))
    recent_velocity = delta_merged / window_days

    overall_velocity = current_merged / span

    no_forecast = (recent_velocity <= 0 or rem == 0)
    history_days = None
    history_eta = None
    if recent_velocity > 0 and rem > 0:
        history_days = math.ceil(rem / recent_velocity)
        history_eta = (today + datetime.timedelta(days=history_days)).isoformat()

    return {
        "velocity": round(recent_velocity, 3),
        "overall_velocity": round(overall_velocity, 3),
        "window_days": window_days,
        "merged_in_window": delta_merged,
        "no_forecast": no_forecast,
        "history_days": history_days,
        "history_eta": history_eta,
    }


def recalculate_project_dates(p, effort_info=None, today=None, window_days=7):
    """Recalculate delivery dates for a single project comparing history pace vs effort pace."""
    if today is None:
        today = datetime.date.today()
    elif isinstance(today, str):
        today = datetime.date.fromisoformat(today[:10])

    pid = p["id"]
    total, merged, in_pr, blocked, waiting, due = project_metrics(p)
    rem = max(0, total - merged)
    hist_pace = project_history_pace(p, days=window_days, today=today)

    if effort_info is None:
        alloc = calculate_allocation(projects=[p], today=today)
        effort_info = alloc.get(pid, {})

    kind = effort_info.get("kind", "eta")
    effort_pace = effort_info.get("rate")
    effort_days = effort_info.get("days")
    effort_eta = effort_info.get("eta")

    slip_days = None
    if due and effort_eta:
        try:
            due_date = datetime.date.fromisoformat(due[:10])
            eta_date = datetime.date.fromisoformat(effort_eta[:10])
            slip_days = (eta_date - due_date).days
        except (ValueError, TypeError):
            pass

    days_saved = None
    if hist_pace.get("history_days") is not None and effort_days is not None:
        days_saved = hist_pace["history_days"] - effort_days

    # Recalculate per-phase dates based on allocated effort pace
    recalculated_phases = []
    phases = p.get("phases") or []
    cur_date = today
    for ph in phases:
        if isinstance(ph, dict):
            ph_name = ph.get("name", "")
            ph_tot = ph.get("total", 0)
            ph_mrg = ph.get("merged", 0)
            ph_start = ph.get("start", "")
            ph_due = ph.get("due", "")
        elif isinstance(ph, (list, tuple)):
            ph_name = ph[0] if len(ph) > 0 else ""
            ph_mrg = ph[1] if len(ph) > 1 else 0
            ph_tot = ph[2] if len(ph) > 2 else 0
            ph_start = ph[3] if len(ph) > 3 else ""
            ph_due = ph[4] if len(ph) > 4 else ""
        else:
            continue

        ph_rem = max(0, ph_tot - ph_mrg)
        if effort_pace and effort_pace > 0 and ph_rem > 0:
            ph_days = math.ceil(ph_rem / effort_pace)
            new_due_date = cur_date + datetime.timedelta(days=ph_days)
            cur_date = new_due_date
            new_due = new_due_date.isoformat()
        elif ph_rem == 0:
            new_due = ph_due or today.isoformat()
        else:
            new_due = ph_due

        recalculated_phases.append({
            "name": ph_name,
            "total": ph_tot,
            "merged": ph_mrg,
            "remaining": ph_rem,
            "original_start": ph_start,
            "original_due": ph_due,
            "recalculated_due": new_due,
        })

    return {
        "project": pid,
        "name": p.get("name", pid),
        "product": p.get("product", ""),
        "total": total,
        "merged": merged,
        "remaining": rem,
        "status": kind,
        "due": due,
        "history_pace": hist_pace,
        "effort_pace": effort_pace,
        "effort_eta": effort_eta,
        "effort_days": effort_days,
        "slip_days": slip_days,
        "days_saved": days_saved,
        "bottleneck": effort_info.get("bn"),
        "phases": recalculated_phases,
    }


def recalculate_dates(project_id=None, today=None, window_days=7):
    """Recalculate delivery dates across all projects or for a single project."""
    if today is None:
        today = datetime.date.today()
    elif isinstance(today, str):
        today = datetime.date.fromisoformat(today[:10])

    if project_id:
        p = store.find_project(project_id)
        alloc = calculate_allocation(projects=[p], today=today)
        return recalculate_project_dates(p, effort_info=alloc.get(project_id), today=today, window_days=window_days)

    projects = store.projects()
    alloc = calculate_allocation(projects=projects, today=today)
    results = []
    for p in projects:
        pid = p["id"]
        effort_info = alloc.get(pid, {})
        results.append(recalculate_project_dates(p, effort_info=effort_info, today=today, window_days=window_days))
    return results


def apply_recalculated_dates(project_id, today=None):
    """Apply recalculated delivery dates to a project's phases in the plan."""
    recalc = recalculate_dates(project_id=project_id, today=today)
    if not recalc or recalc.get("status") in ("noplan", "paused", "done"):
        raise FactoryError(f"project {project_id} cannot apply dates (status: {recalc.get('status')})")

    phase_map = {ph["name"]: ph["recalculated_due"] for ph in recalc.get("phases", []) if ph.get("recalculated_due")}

    with store.lock():
        p = store.find_project(project_id)
        updated = False
        phases = p.get("phases") or []
        for ph in phases:
            if isinstance(ph, dict):
                name = ph.get("name")
                if name in phase_map and phase_map[name] != ph.get("due"):
                    ph["due"] = phase_map[name]
                    updated = True
            elif isinstance(ph, list) and len(ph) > 4:
                name = ph[0]
                if name in phase_map and phase_map[name] != ph[4]:
                    ph[4] = phase_map[name]
                    updated = True
        if updated:
            store.snapshot(p)
            store.save_project(p)
    return recalc


def project_split(project_id=None, today=None):
    """Dispatch split from pool and effort levels.

    Returns structured data for the dispatcher and autopilot to know:
    - pool size, used agents, idle agents
    - per-project allocation: level, paused, allocated agents (eff), workers, reviewer, pace, bottleneck, status
    """
    if today is None:
        today = datetime.date.today()
    elif isinstance(today, str):
        today = datetime.date.fromisoformat(today[:10])

    pool = get_pool()
    levels = get_levels()
    reviewers = get_reviewers()
    reviewer_assignments = get_reviewer_assignments()

    if project_id:
        p = store.find_project(project_id)
        target_projects = [p]
    else:
        target_projects = store.projects()

    alloc = calculate_allocation(
        projects=store.projects(),
        pool=pool,
        levels=levels,
        reviewers=reviewers,
        reviewer_assignments=reviewer_assignments,
        today=today,
    )

    splits = []
    for p in target_projects:
        pid = p["id"]
        lvl = levels.get(pid, 0)
        info = alloc.get(pid, {})
        kind = info.get("kind", "eta")
        who = reviewer_assignments.get(pid, DEFAULT_REVIEWER_ID)
        workers = project_workers(pid, allocation=alloc)

        rev = project_reviewer(pid)

        split_entry = {
            "project": pid,
            "name": p.get("name", pid),
            "product": p.get("product", ""),
            "level": lvl,
            "paused": lvl == 0,
            "pool": pool,
            "share": info.get("share", 0.0),
            "eff": info.get("eff", 0.0),
            "agents": info.get("eff", 0.0),
            "workers": workers,
            "cap": info.get("cap"),
            "reviewer": who,
            "reviewer_name": rev["name"],
            "reviewer_rate": rev["rate"],
            "agent_rate": info.get("agentRate"),
            "rev_rate": info.get("revRate"),
            "rate": info.get("rate"),
            "bottleneck": info.get("bn"),
            "status": kind,
            "eta": info.get("eta"),
            "due": info.get("due"),
            "need": info.get("need"),
            "days": info.get("days"),
        }
        splits.append(split_entry)

    if project_id:
        return splits[0]

    workloads = reviewer_workloads(
        reviewers=reviewers,
        reviewer_assignments=reviewer_assignments,
        allocation=alloc,
        levels=levels,
    )
    note = reviewer_bottleneck_note(workloads=workloads)

    return {
        "pool": pool,
        "used": round(pool - alloc.get("_idle", 0.0), 3),
        "idle": alloc.get("_idle", 0.0),
        "projects": splits,
        "reviewers": workloads,
        "reviewer_note": note,
    }


def data(warnings=None, include_allocation=True, include_dates=False, include_split=False):
    """Data block for factory build / dashboard / API."""
    pool = get_pool()
    levels = get_levels()
    reviewers = get_reviewers()
    reviewer_assignments = get_reviewer_assignments()
    workloads = reviewer_workloads(reviewers=reviewers, reviewer_assignments=reviewer_assignments, levels=levels)
    note = reviewer_bottleneck_note(workloads=workloads)
    res = {
        "pool": pool,
        "warning": pool_warning(pool),
        "levels": levels,
        "reviewers": reviewers,
        "reviewer_assignments": reviewer_assignments,
        "reviewer_workloads": workloads,
        "reviewer_note": note,
    }
    if include_allocation:
        try:
            res["allocation"] = calculate_allocation(
                pool=pool,
                levels=levels,
                reviewers=reviewers,
                reviewer_assignments=reviewer_assignments
            )
        except Exception:
            pass
    if include_dates:
        try:
            res["dates"] = recalculate_dates()
        except Exception:
            pass
    if include_split:
        try:
            res["split"] = project_split()
        except Exception:
            pass
    return res
