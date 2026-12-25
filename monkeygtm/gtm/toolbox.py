"""Toolbox: which skills, MCP servers, plugins and services MonkeyGTM's agents use, and the proof they used them.

Read-only. Finds what is on this PC (the repo's job skills, ~/.claude/skills, MCP servers in .mcp.json and
~/.claude.json, Claude Code plugins), works out which ones MonkeyGTM is wired to (named in CLAUDE.md, a job skill or
the SEO house rules), adds the story from `toolbox.json` (when and why a tool was adopted), and counts real use: every
comment, run step, run summary, activity line and learning that names it. Never returns URLs, keys or tokens.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import db

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.path.expanduser("~"))
SKILLS = HOME / ".claude" / "skills"
JOB_AGENTS = {"gtm-daily": ["scout", "strategist", "reporter"], "gtm-work": ["builder"], "gtm-watch": ["analyst"],
              "gtm-weekly": ["analyst", "reporter"], "gtm-posts": ["designer"], "gtm-reels": ["editor", "copywriter"], "gtm-copy": ["copywriter"], "gtm-prospects": ["connector"],
              "gtm-reddit": ["community"]}
MCP_ALIASES = {"openseo": ["open seo"], "composio-personal": []}
_cache: dict = {"at": 0.0, "data": None}
TTL = 60


def _front(text: str) -> dict:
    """name and description from a SKILL.md frontmatter (single-line values are enough here)."""
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    out = {}
    for line in (m[1] if m else "").splitlines():
        k, _, v = line.partition(":")
        if k.strip() in ("name", "description") and v.strip():
            out[k.strip()] = v.strip().strip('"')
    return out


def _skills(folder: Path) -> list[dict]:
    out = []
    if not folder.is_dir():
        return out
    for d in sorted(folder.iterdir()):
        f = d / "SKILL.md"
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fm = _front(text)
        out.append({"id": d.name, "name": fm.get("name") or d.name, "desc": fm.get("description", ""), "text": text})
    return out


def _short(s: str, n: int = 170) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def _pat(name: str, loose: bool = False) -> re.Pattern:
    # Plain one-word names ("changelog", "sql", "intro") only count when written as `name`, unless toolbox.json
    # names them (`loose`: humanizer, impeccable…); hyphenated names count as a whole word.
    if "-" not in name and not loose:
        return re.compile(r"`" + re.escape(name) + r"`", re.I)
    return re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", re.I)


def _mcps() -> list[dict]:
    out, seen = [], set()

    def add(name, cfg, scope):
        if name in seen:
            return
        seen.add(name)
        out.append({"id": name, "name": name, "kind": "mcp", "scope": scope,
                    "transport": (cfg or {}).get("type") or ("stdio" if (cfg or {}).get("command") else "http")})
    try:
        for k, v in (json.loads((REPO / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {}).items():
            add(k, v, "this project")
    except (OSError, ValueError):
        pass
    try:
        cj = json.loads((HOME / ".claude.json").read_text(encoding="utf-8"))
        here = str(REPO).replace("\\", "/").lower()
        for p, v in (cj.get("projects") or {}).items():
            if p.replace("\\", "/").lower() == here:
                for k, x in (v.get("mcpServers") or {}).items():
                    add(k, x, "this project")
        for k, v in (cj.get("mcpServers") or {}).items():
            add(k, v, "all projects")
    except (OSError, ValueError):
        pass
    return out


def _plugins() -> list[dict]:
    try:
        d = json.loads((HOME / ".claude" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for key, inst in (d.get("plugins") or {}).items():
        i = inst[0] if isinstance(inst, list) and inst else {}
        name = key.split("@")[0]
        out.append({"id": name, "name": name, "kind": "plugin", "version": i.get("version") or "",
                    "from": key.split("@")[1] if "@" in key else ""})
    return out


def _evidence() -> list[dict]:
    """Every line the agents wrote that could name a tool: {at, where, href, text, who}."""
    rows = []
    with db.connect() as c:
        for r in c.execute("""SELECT c.body, c.created_at, c.author, c.entity_type, t.key FROM comments c
                              LEFT JOIN tasks t ON c.entity_type='task' AND t.id=c.entity_id"""):
            rows.append({"text": r[0], "at": r[1], "who": r[2], "where": r[4] or r[3], "task": r[4] or ""})
        for r in c.execute("SELECT s.text, s.created_at, s.agent, s.run_id, s.entity_key, r.job FROM run_steps s LEFT JOIN runs r ON r.id=s.run_id"):
            rows.append({"text": r[0], "at": r[1], "who": r[2], "where": r[4] or f"{r[5] or 'run'} run #{r[3]}", "task": r[4] or ""})
        for r in c.execute("SELECT summary, coalesce(finished_at, started_at), job, id FROM runs WHERE summary != ''"):
            rows.append({"text": r[0], "at": r[1], "who": "", "where": f"{r[2]} run #{r[3]}", "task": ""})
        for r in c.execute("SELECT text, created_at, actor, entity_key FROM activity"):
            rows.append({"text": r[0], "at": r[1], "who": r[2], "where": r[3] or "log", "task": r[3] or ""})
        for r in c.execute("SELECT text, created_at, author, source FROM learnings"):
            rows.append({"text": r[0], "at": r[1], "who": r[2], "where": "memory" + (f" ({r[3]})" if r[3] else ""), "task": ""})
    for r in rows:
        r["low"] = (r["text"] or "").lower()
    rows.sort(key=lambda r: r["at"] or "", reverse=True)
    return rows


def _usage(names: list[str], ev: list[dict], loose: bool = False) -> dict:
    pats = [(n.lower(), _pat(n, loose)) for n in names if n]
    hits = []
    for r in ev:
        for low, p in pats:
            if (low.strip("`") in r["low"]) and (m := p.search(r["text"])):
                a = max(0, m.start() - 70)
                hits.append({"at": r["at"], "where": r["where"], "task": r["task"], "who": r["who"],
                             "text": ("…" if a else "") + _short(r["text"][a:], 180)})
                break
    return {"count": len(hits), "last": hits[0]["at"] if hits else None, "refs": hits[:6]}


def _notes() -> dict:
    try:
        return json.loads((REPO / "toolbox.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def summary(force: bool = False) -> dict:
    if not force and _cache["data"] and time.monotonic() - _cache["at"] < TTL:
        return _cache["data"]
    cfg = _notes()
    notes = cfg.get("notes") or {}
    jobs = _skills(REPO / ".claude" / "skills")
    installed = _skills(SKILLS)
    house = next((s["text"] for s in installed if s["id"] == "seo-house-rules"), "")
    docs = {"CLAUDE.md": (REPO / "CLAUDE.md").read_text(encoding="utf-8", errors="replace") if (REPO / "CLAUDE.md").is_file() else ""}
    docs.update({j["id"]: j["text"] for j in jobs})
    if house:
        docs["seo-house-rules"] = house
    ev = _evidence()

    def wired(name, aliases=(), loose=True):
        ps = [_pat(n, loose) for n in (name, *aliases)]
        return [d for d, t in docs.items() if d != name and any(p.search(t) for p in ps)]

    def finish(item, aliases=()):
        n = notes.get(item["id"]) or {}
        item.update(story=n.get("story", ""), added=n.get("added", ""), link=n.get("link", ""))
        loose = bool(n) or item["kind"] != "skill"
        item["wiredIn"] = item.get("wiredIn") if "wiredIn" in item else wired(item["id"], aliases, loose)
        item["usage"] = _usage([item["id"], *aliases], ev, loose=loose)
        return item

    runs = {}
    with db.connect() as c:
        for r in c.execute("SELECT job, id, status, coalesce(finished_at, started_at), summary FROM runs ORDER BY id DESC"):
            runs.setdefault(r[0], []).append({"at": r[3], "where": f"{r[0]} run #{r[1]}", "task": "", "who": r[2],
                                              "text": _short(r[4] or r[2], 180)})
    out_jobs = []
    for j in jobs:
        uses = [s["id"] for s in installed if s["id"] != j["id"] and _pat(s["id"]).search(j["text"])]
        out_jobs.append(finish({"id": j["id"], "name": j["id"], "kind": "job", "desc": _short(j["desc"], 220),
                                "agents": JOB_AGENTS.get(j["id"], []), "uses": uses, "wiredIn": ["MonkeyGTM"]}))
        rs = runs.get(j["id"].removeprefix("gtm-"), [])
        out_jobs[-1]["usage"] = {"count": len(rs), "last": rs[0]["at"] if rs else None, "refs": rs[:6]}

    packs = []
    member_of = {}
    for p in cfg.get("packs") or []:
        how, _, val = (p.get("match") or "").partition(":")
        members = [s["id"] for s in installed if (how == "marker" and val in s["text"]) or (how == "prefix" and s["id"].startswith(val))]
        if p.get("lead") and p["lead"] not in members:
            members.insert(0, p["lead"])
        for m in members:
            member_of.setdefault(m, p["id"])
        packs.append({k: p.get(k) for k in ("id", "name", "source", "added", "story", "rules", "lead")} | {"members": members})

    skills, other = [], []
    for s in installed:
        it = finish({"id": s["id"], "name": s["id"], "kind": "skill", "desc": _short(s["desc"]), "pack": member_of.get(s["id"], "")})
        (skills if (it["wiredIn"] or it["story"] or it["usage"]["count"]) else other).append(it)
    for p in packs:
        used = [s for s in skills + other if s["pack"] == p["id"]]
        p["used"] = sum(1 for s in used if s["usage"]["count"])
        p["wired"] = sum(1 for s in used if s["wiredIn"])
        p["count"] = sum(s["usage"]["count"] for s in used)

    mcps = [finish(m, MCP_ALIASES.get(m["id"], [])) for m in _mcps()]
    plugins = [finish(p) for p in _plugins() if p["id"] not in {m["id"] for m in mcps}]
    services = [finish({"id": s["id"], "name": s["name"], "kind": s.get("kind", "service"), "desc": s.get("desc", ""),
                        "wiredIn": []}, s.get("patterns", [])) for s in cfg.get("services") or []]
    for s, src in zip(services, cfg.get("services") or []):
        s["wiredIn"] = wired(s["id"], src.get("patterns", []))
    data = {"jobs": out_jobs, "packs": packs, "skills": skills,
            "other": [{"id": o["id"], "desc": o["desc"], "pack": o["pack"]} for o in other],
            "mcps": mcps, "plugins": plugins, "services": services, "checkedAt": db.now(),
            "seoVersion": ((SKILLS / ".seo-skills-version").read_text(encoding="utf-8").strip()[:7]
                           if (SKILLS / ".seo-skills-version").is_file() else "")}
    _cache.update(at=time.monotonic(), data=data)
    return data
