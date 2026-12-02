"""Daily triage digest for office feature suggestions.

Reads passed (screened=1) and held (screened=2) ideas since the last digested id
(or the last 24 hours on the first run), groups near-duplicate passed ideas per
product using token-set Jaccard similarity, checks roadmap fit via
`suggest_look.first_look` (at most 20 calls per run, passed groups only), and
posts one applied information item to the owner's inbox.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import os
import re
import unicodedata

from . import config, store, suggest_look, suggestions
from .store import FactoryError

SENDER = "suggest-digest"
CFG_PREFIX = "office.suggestDigest"
MAX_FIRST_LOOK = 20
TEXT_LIMIT = 300
TITLE_LIMIT = 79
JACCARD_THRESHOLD = 0.5


def _utc(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_ts(s: str | None) -> datetime | None:
    if not s or not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _last_id() -> int | None:
    v = config.get(f"{CFG_PREFIX}.lastId")
    if type(v) is int and v >= 0:
        return v
    if isinstance(v, str) and re.fullmatch(r"[0-9]+", v.strip()):
        return int(v.strip())
    return None


def already_posted_today(now: datetime) -> bool:
    """True if a suggestions digest has already been posted today (UTC)."""
    today = now.date()
    last_at = _parse_ts(config.get(f"{CFG_PREFIX}.lastRunAt"))
    if last_at is not None and last_at.date() == today:
        return True
    box = store.inbox()
    for it in box.get("items", []) + box.get("resolved", []):
        if isinstance(it, dict) and it.get("from") == SENDER:
            at = _parse_ts(it.get("at"))
            if at is not None and at.date() == today:
                return True
    return False


def _clean_text(text: str | None, limit: int | None = TEXT_LIMIT) -> str:
    """Keep untrusted text as plain single-line text, newlines -> spaces, clipped at a word boundary."""
    out = []
    for c in text or "":
        if c in ("\r", "\n", "\u2028", "\u2029"):
            out.append(" ")
        elif unicodedata.category(c) not in ("Cc", "Cf"):
            out.append(c)
    cleaned = re.sub(r" +", " ", "".join(out)).strip()
    if limit is None or len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    cut = cleaned[:limit - 3].rsplit(" ", 1)[0].rstrip(" ,:;")
    return (cut if cut and " " in cleaned[:limit] else cleaned[:limit - 3]) + "..."


_PHONE_RE = re.compile(r"(?:\+?\d[\s().-]*){8,}")


def _phone_sub(m: re.Match) -> str:
    """Same rule as the screen's _has_phone: ISO dates do not count, 8+ digits is a phone."""
    run = m.group(0)
    if len(re.sub(r"\D", "", re.sub(r"\d{4}-\d{2}-\d{2}", " ", run))) < 8:
        return run
    core = run.rstrip(" ().-\t")
    return "[phone]" + run[len(core):]


def _mask_contacts(text: str) -> str:
    """Held ideas are often held for contact details: keep emails, links and phone numbers out of the inbox.
    Folds look-alikes and drops invisible characters first, as the screen does, so they cannot split a match."""
    text = _clean_text(unicodedata.normalize("NFKC", text or ""), limit=None)
    text = suggestions._EMAIL_RE.sub("[email]", text)
    # the screen's URL pattern matches the last label only: fold the subdomains into the mask too
    text = re.sub(r"(?i)(?:[a-z0-9-]+\.)+\[link\]", "[link]", suggestions._URL_RE.sub("[link]", text))
    # the email pattern is ASCII-only: a non-ASCII name left in front of a masked domain is an email too
    text = re.sub(r"[^\s\"'<>()\[\]]+(?:@\[(?:link|email)\]|\[email\])", "[email]", text)
    text = store.strip_links(text)
    return _PHONE_RE.sub(_phone_sub, text)


def _project() -> str:
    """The configured target project; raises unless it is set and exists (an item without one is never shown)."""
    raw = config.get(f"{CFG_PREFIX}.project")
    pid = raw.strip() if isinstance(raw, str) else ""
    if not pid:
        raise FactoryError(f"suggestions digest project is not configured (factory config set {CFG_PREFIX}.project <id>)")
    if pid not in {p["id"] for p in store.projects()}:
        raise FactoryError(f"suggestions digest project {pid!r} does not exist (see: factory project list)")
    return pid


def _tokens(text: str) -> frozenset[str]:
    """Normalize text for near-duplicate matching: lowercase, strip punctuation, drop words < 3 chars."""
    cleaned = re.sub(r"[^\w\s]", " ", (text or "").lower(), flags=re.UNICODE).replace("_", " ")
    return frozenset(w for w in cleaned.split() if len(w) >= 3)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _fetch_new_ideas(last_id: int | None, now: datetime) -> list[dict]:
    """Fetch visible (hidden=0), screened 1 (passed) and 2 (held) ideas in the window, in id order. Never reads email/ip_hash."""
    if not os.path.exists(store.path("suggestions.db")):
        return []
    where, arg = (("id > ?", last_id) if last_id is not None
                  else ("created_at >= ?", store.iso(now - timedelta(hours=24))))
    with contextlib.closing(suggestions._connect()) as conn:
        rows = conn.execute(
            "SELECT id, product, text, status, created_at, screened "
            f"FROM ideas WHERE {where} AND screened IN (1, 2) AND COALESCE(hidden, 0) = 0 ORDER BY id ASC",
            (arg,),
        ).fetchall()
    return [dict(r) for r in rows]


def group_ideas(passed: list[dict]) -> list[dict]:
    """Greedily group near-duplicate passed ideas per product in id order."""
    groups: list[dict] = []
    for idea in passed:
        prod, toks = idea["product"], _tokens(idea["text"])
        g = next((g for g in groups if g["product"] == prod and _jaccard(toks, g["tokens"]) >= JACCARD_THRESHOLD), None)
        if g is not None:
            g["count"] += 1
            g["ids"].append(idea["id"])
        else:
            groups.append({"product": prod, "count": 1, "first_id": idea["id"],
                           "first_text": idea["text"], "status": idea.get("status") or "under-review",
                           "tokens": toks, "ids": [idea["id"]]})
    groups.sort(key=lambda g: (-g["count"], g["first_id"]))
    return groups


def _attach_fits(groups: list[dict], dry: bool) -> None:
    """Attach roadmap fit string to each passed group (never called for dry-run or held ideas)."""
    for idx, g in enumerate(groups):
        if dry or idx >= MAX_FIRST_LOOK:
            g["fit"] = "fit not checked"
            continue
        try:
            res = suggest_look.first_look(g["product"], g["first_text"])
        except Exception:
            res = None
        fit = res.get("fit") if isinstance(res, dict) else None
        g["fit"] = _clean_text(fit, limit=160) if isinstance(fit, str) and fit.strip() else "fit unknown"


def _build_item(groups: list[dict], held: list[dict]) -> tuple[str, str]:
    total = sum(g["count"] for g in groups) + len(held)
    noun = "suggestion" if total == 1 else "suggestions"
    suffix = f" ({len(held)} held)" if held else ""
    title = f"Read {total} new office {noun}{suffix}"
    if len(title) > TITLE_LIMIT:
        title = f"Read {total} new office {noun}"[:TITLE_LIMIT]
    blocks = []
    for idx, g in enumerate(groups, 1):
        id_list = ", ".join(f"#{i}" for i in g["ids"])
        similar = f" · {g['count']} similar" if g["count"] > 1 else ""
        status = store.strip_links(_clean_text(g.get("status") or "under-review", 30))
        text_clean = _clean_text(_mask_contacts(g["first_text"]), TEXT_LIMIT).replace("](", "] (")
        fit_clean = store.strip_links(_clean_text(g["fit"], 160))
        fit_line = fit_clean if fit_clean.endswith((".", "!", "?")) else f"{fit_clean}."
        blocks.append("\n".join([
            f"{idx}. {store.strip_links(_clean_text(g['product'], 40))} · {id_list}{similar} · status: {status}",
            text_clean,
            f"Roadmap fit: {fit_line}",
        ]))
    if held:
        held_lines = ["Held for review (not public yet):"]
        for h in held:
            h_status = store.strip_links(_clean_text(h.get("status") or "under-review", 30))
            h_text = _clean_text(_mask_contacts(h["text"]), TEXT_LIMIT).replace("](", "] (")
            held_lines.append(f"- #{h['id']} {store.strip_links(_clean_text(h['product'], 40))} · status: {h_status}: {h_text}")
        held_lines.append("Review held items with: factory suggestions pass <id> / factory suggestions hide <id>")
        blocks.append("\n".join(held_lines))
    blocks.append("Details: each new suggestion and its status is listed above; run factory suggestions list to inspect all or update status.")
    return title, "\n\n".join(blocks)


def _run_once(dry: bool, now: datetime) -> tuple[dict, str]:
    if not dry and already_posted_today(now):
        return {"posted": False, "dry": False, "result": "already posted today"}, "already posted today"

    rows = _fetch_new_ideas(_last_id(), now)
    passed = [r for r in rows if r["screened"] == 1]
    held = [r for r in rows if r["screened"] == 2]
    if not passed and not held:
        return {
            "posted": False,
            "dry": dry,
            "count": 0,
            "passed": 0,
            "held": 0,
            "result": "no new suggestions",
        }, "no new suggestions"

    project = None if dry else _project()  # before any first_look call
    groups = group_ideas(passed)
    _attach_fits(groups, dry)
    title, context = _build_item(groups, held)
    max_id = max(r["id"] for r in rows)

    summary_groups = [
        {"product": g["product"], "count": g["count"], "first_id": g["first_id"], "fit": g["fit"]}
        for g in groups
    ]
    base = {
        "dry": dry,
        "count": len(rows),
        "passed": len(passed),
        "held": len(held),
        "groups": summary_groups,
        "max_id": max_id,
        "project": project,
        "title": title,
        "context": context,
    }
    if dry:
        return {**base, "posted": False, "result": "dry-run"}, f"dry-run: {title}\n{context}"

    item = store.add_ask_item(
        project=project,
        kind="applied",
        title=title,
        short="Suggestions digest",
        context=context,
        options=[["seen", "Seen"]],
        reco="seen",
        why="",
        sender=SENDER,
        thread=None,
        at=store.iso(now),
    )
    config.set_value(f"{CFG_PREFIX}.lastId", str(max_id), as_json=True, by=SENDER)
    config.set_value(f"{CFG_PREFIX}.lastRunAt", store.iso(now), by=SENDER)
    return {**base, "posted": True, "item": item["id"], "result": title}, f"ok: {item['id']} {title}"


def run(dry: bool = False, now: datetime | None = None) -> tuple[dict, str]:
    """Run the daily suggestions digest. Returns (summary_dict, text_output)."""
    now = _utc(now)
    if dry:
        return _run_once(True, now)
    with store.lock("suggest-digest.lock", wait=False) as got:
        if not got:
            return {
                "posted": False,
                "dry": False,
                "busy": True,
                "result": "another digest run is in progress",
            }, "another digest run is in progress"
        return _run_once(False, now)
