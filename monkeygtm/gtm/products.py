"""Products: create one with its research files, see how set up each one is, kick off its research, remove a mistake.

The setup checklist is what the agents need to work well on a product: a website, a repo, a goal,
the five research files, a data source, social channels and production checks.
"""
from __future__ import annotations

import json
import re
import shutil

from . import db
from .db import GtmError

TEMPLATE = db.ROOT / "templates" / "product"
RESEARCH = ("brief", "icp", "positioning", "competitors", "channels")
KICKOFF_LABEL = "kickoff"


def folder(p: dict) -> "db.Path":
    return db.ROOT / ("parked" if p["status"] == "parked" else "products") / p["id"]


def _get(pid: str) -> dict:
    p = next((x for x in db.products() if x["id"] == pid), None)
    if not p:
        raise GtmError(f"unknown product {pid}", 404)
    return p


def scaffold(p: dict) -> list[str]:
    """Copy templates/product into the product's folder (never overwrites). Returns the files made."""
    dest = folder(p)
    made = []
    for src in TEMPLATE.rglob("*"):
        if not src.is_file():
            continue
        out = dest / src.relative_to(TEMPLATE)
        if out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix == ".md":
            out.write_text(src.read_text(encoding="utf-8").replace("<Product>", p["name"]), encoding="utf-8")
        else:
            shutil.copyfile(src, out)
        made.append(str(out.relative_to(db.ROOT)).replace("\\", "/"))
    return made


def add(name: str, url: str = "", repo: str = "", tagline: str = "", goal_metric: str = "", goal_target=None,
        goal_due: str = "", prefix: str = "", research: bool = True) -> dict:
    name = (name or "").strip()
    if not name:
        raise GtmError("give the product a name")
    if url and not re.match(r"https?://", url.strip()):
        url = "https://" + url.strip()
    p = db.product_add(name, name, prefix=prefix, url=url.strip())
    fields = {k: v for k, v in {"repo": repo.strip(), "tagline": tagline.strip(), "goalMetric": goal_metric,
                                 "goalTarget": goal_target, "goalDue": goal_due}.items() if v not in ("", None)}
    if fields:
        p = db.product_update(p["id"], actor="owner", **fields)
    files = scaffold(p)
    task = kickoff(p["id"]) if research else None
    return {"product": p, "files": files, "kickoff": task}


def _open_kickoff(pid: str) -> dict | None:
    for t in db.tasks(pid):
        if KICKOFF_LABEL in t["labels"] and t["status"] not in ("done", "canceled"):
            return t
    return None


def kickoff(pid: str, actor: str = "owner") -> dict:
    """One To-do task for the Strategist: fill the research files and pitch the first experiments."""
    p = _get(pid)
    if p["status"] == "parked":
        raise GtmError(f"{p['name']} is parked: activate it first")
    if (t := _open_kickoff(pid)):
        return t
    scaffold(p)
    rel = str(folder(p).relative_to(db.ROOT)).replace("\\", "/")
    where = []
    if p["url"]:
        where.append(f"- Website: {p['url']}")
    if p["repo"]:
        where.append(f"- Repo: {p['repo']}")
    desc = f"""Get {p['name']} ready for the team. Facts only, with sources; write UNKNOWN rather than guess.

{chr(10).join(where) or "- No website or repo yet: ask the owner in this task's comments."}

## Do
1. Read the site{" and the repo" if p['repo'] else ""}. Fill `{rel}/brief.md` (what it is, features, pricing, numbers).
2. `{rel}/icp.md`: who buys, their words, where they hang out (cite the threads and pages).
3. `{rel}/competitors.md`: 5 to 8 real alternatives, their pricing and angle (URLs).
4. `{rel}/positioning.md`: one line, why us, proof we have and proof we lack.
5. `{rel}/channels.md`: the 3 channels most likely to work first, with why.
6. Set the tagline, stage, pricing and customer on the product (`bin/gtm product set {pid} …`). If there's no goal yet, ask the owner one decision for it.
7. Brand kit from the source, never guessed: follow `.claude/skills/gtm-posts/brand-kit.md` to write `{rel}/brand/` (tokens.json, brand.md, logos/, sheet.png).
8. Add `{rel}/health.json` with the home page and the main flow, and suggest a data source (GA4 or Search Console) to connect.
9. Pitch 1 to 3 first experiments (`bin/gtm ask … --product {pid}`, start-then-tell where allowed) and put 5 ideas in Ideas.

## Done when
The five files are filled and the first decisions are in the owner's inbox.
"""
    t = db.task_add(pid, f"Research {p['name']} and pitch its first experiments", actor=actor, description=desc,
                    status="todo", agent="strategist", priority=2, labels=[KICKOFF_LABEL, "research"])
    try:
        from . import scheduler
        scheduler.poke("product kickoff")
    except Exception:  # noqa: BLE001  (the CLI has no running scheduler; the next run picks it up)
        pass
    return t


def _filled(path, name: str) -> bool:
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    tpl = TEMPLATE / path.name
    blank = tpl.read_text(encoding="utf-8").replace("<Product>", name).strip() if tpl.exists() else ""
    return bool(text) and text != blank and len(text) > len(blank) + 80


def setup(p: dict, sources: dict, channels: dict, tasks: list[dict]) -> dict:
    d = folder(p)
    files = {f: _filled(d / f"{f}.md", p["name"]) for f in RESEARCH}
    g = p["goal"] or {}
    health = d / "health.json"
    try:
        checks = len(json.loads(health.read_text(encoding="utf-8"))) if health.exists() else 0
    except ValueError:
        checks = 0
    brand = (d / "brand" / "tokens.json").exists()
    mine = [t for t in tasks if t["productId"] == p["id"]]
    kick = next((t for t in mine if KICKOFF_LABEL in t["labels"]), None)
    steps = [
        {"id": "website", "label": "Website", "done": bool(p["url"]), "fix": "settings"},
        {"id": "goal", "label": "Goal", "done": bool(g.get("metric") and g.get("target")), "fix": "settings"},
        {"id": "research", "label": "Research files", "done": all(files.values()),
         "detail": f"{sum(files.values())} of {len(files)}", "fix": "kickoff"},
        {"id": "repo", "label": "Code repo", "done": bool(p["repo"]), "fix": "settings", "optional": True},
        {"id": "source", "label": "Data source", "done": sources.get(p["id"], 0) > 0,
         "detail": f"{sources.get(p['id'], 0)} connected", "fix": "sources"},
        {"id": "channels", "label": "Social channels", "done": channels.get(p["id"], 0) > 0,
         "detail": f"{channels.get(p['id'], 0)} linked", "fix": "posts", "optional": True},
        {"id": "brand", "label": "Design system", "done": brand, "detail": "brand kit",
         "fix": "brand", "optional": True},
        {"id": "health", "label": "Production checks", "done": checks > 0, "detail": f"{checks} pages",
         "fix": "kickoff", "optional": True},
    ]
    need = [s for s in steps if not s.get("optional")]
    return {
        "productId": p["id"], "folder": str(d.relative_to(db.ROOT)).replace("\\", "/"), "files": files,
        "steps": steps, "done": sum(s["done"] for s in steps), "total": len(steps),
        "ready": all(s["done"] for s in need),
        "kickoff": {"key": kick["key"], "id": kick["id"], "status": kick["status"]} if kick else None,
        "counts": {
            "open": sum(t["status"] in ("todo", "in_progress", "review", "owner") for t in mine),
            "doneWeek": sum(t["status"] == "done" and (t.get("completedAt") or "") >= db.days_ago(7) for t in mine),
        },
    }


def setup_all() -> dict:
    from . import growth, posts
    src, ch = {}, {}
    for s in growth.sources():
        if s.get("enabled", True):
            src[s["productId"]] = src.get(s["productId"], 0) + 1
    for c in posts.channels():
        if c.get("enabled", True):
            ch[c["productId"]] = ch.get(c["productId"], 0) + 1
    tasks = db.tasks()
    return {p["id"]: setup(p, src, ch, tasks) for p in db.products()}


def set_status(pid: str, status: str) -> dict:
    """Park or activate, and move its research folder between products/ and parked/."""
    p = _get(pid)
    if p["status"] == status:
        return p
    old = folder(p)
    p = db.product_update(pid, actor="owner", status=status)
    new = folder(p)
    if old.exists() and not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(old), str(new))
        except OSError:
            pass  # a file is open somewhere: the folder stays where it is, nothing breaks
    return p


def remove(pid: str) -> dict:
    """Delete a product added by mistake. Refused once anything hangs off it (park it instead)."""
    p = _get(pid)
    with db.tx() as c:
        busy = []
        for table, label in (("tasks", "tasks"), ("projects", "projects"), ("decisions", "decisions"),
                             ("posts", "posts"), ("sources", "data sources"), ("post_channels", "channels"),
                             ("series", "numbers"), ("reports", "reports")):
            n = c.execute(f"SELECT COUNT(*) FROM {table} WHERE product_id=?", (pid,)).fetchone()[0]
            if table == "tasks":
                n -= c.execute("SELECT COUNT(*) FROM tasks WHERE product_id=? AND labels LIKE ? AND status IN "
                               "('todo','canceled')", (pid, f'%"{KICKOFF_LABEL}"%')).fetchone()[0]
            if n:
                busy.append(f"{n} {label}")
        if busy:
            raise GtmError(f"{p['name']} already has {', '.join(busy)}. Park it instead (nothing is lost).", 409)
        c.execute("DELETE FROM comments WHERE entity_type='task' AND entity_id IN "
                  "(SELECT id FROM tasks WHERE product_id=?)", (pid,))
        c.execute("DELETE FROM tasks WHERE product_id=?", (pid,))
        c.execute("DELETE FROM products WHERE id=?", (pid,))
        db._log(c, pid, "product", None, pid, "owner", "deleted", f"Product {p['name']} removed")
    d = folder(p)
    if d.exists() and all(not _filled(f, p["name"]) for f in d.glob("*.md")):
        shutil.rmtree(d, ignore_errors=True)  # only template files: safe to drop
    return {"removed": pid}


# ------------------------------------------------------------------ brand kit (design system), read-only for the dashboard

BRAND_TYPES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff2", ".woff", ".ttf", ".otf"}


def brand_dir(pid: str):
    return folder(_get(pid)) / "brand"


def brand(pid: str) -> dict:
    p = _get(pid)
    d = folder(p) / "brand"
    if not (d / "tokens.json").exists():
        task = next((t for t in db.tasks(pid) if "brand" in t["labels"] and t["status"] not in ("done", "canceled")), None)
        return {"exists": False, "folder": str(d.relative_to(db.ROOT)).replace("\\", "/"),
                "task": {"id": task["id"], "key": task["key"], "status": task["status"]} if task else None}
    try:
        tokens = json.loads((d / "tokens.json").read_text(encoding="utf-8"))
    except ValueError as e:
        raise GtmError(f"brand/tokens.json is broken: {e}", 500)
    files = sorted(str(f.relative_to(d)).replace("\\", "/") for f in d.rglob("*")
                   if f.is_file() and f.suffix.lower() in BRAND_TYPES)
    md = d / "brand.md"
    return {"exists": True, "folder": str(d.relative_to(db.ROOT)).replace("\\", "/"), "tokens": tokens, "files": files,
            "sheet": (d / "sheet.png").exists(), "updatedAt": db.dt.datetime.fromtimestamp(
                (d / "tokens.json").stat().st_mtime).astimezone().isoformat(timespec="seconds"),
            "notes": md.read_text(encoding="utf-8") if md.exists() else ""}


def brand_file(pid: str, rel: str):
    """A file inside the product's brand folder, or None (no path escapes)."""
    try:
        root = brand_dir(pid).resolve()
    except GtmError:
        return None
    target = (root / rel).resolve()
    if root not in target.parents or not target.is_file() or target.suffix.lower() not in BRAND_TYPES:
        return None
    return target


def brand_refresh(pid: str, actor: str = "owner") -> dict:
    """A To-do task for the Designer: (re)build the brand kit from the product's repo."""
    p = _get(pid)
    for t in db.tasks(pid):
        if "brand" in t["labels"] and t["status"] not in ("done", "canceled"):
            return t
    rel = str((folder(p) / "brand").relative_to(db.ROOT)).replace("\\", "/")
    t = db.task_add(pid, f"{'Refresh' if (folder(p) / 'brand' / 'tokens.json').exists() else 'Build'} the {p['name']} brand kit",
                    actor=actor, status="todo", agent="designer", priority=2, labels=["brand"],
                    description=f"Follow `.claude/skills/gtm-posts/brand-kit.md` and write `{rel}/` from the product's repo "
                                f"({p['repo'] or 'no repo set: use the live site ' + (p['url'] or '(none)')}): tokens.json, brand.md, "
                                "logos/, fonts/, sheet.png. Every value cites its source file; never guess.")
    try:
        from . import scheduler
        scheduler.poke("brand kit")
    except Exception:  # noqa: BLE001
        pass
    return t
