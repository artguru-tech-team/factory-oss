"""Team chat intake: an agent that sits in the team's WhatsApp and Telegram groups files a bug
as an `intake` issue, with the team's rules enforced here.

The agent talks the report through with the team and calls `factory intake check` to learn what is
still missing or wrong, then `factory intake file`. Titles, steps and anything read from the
recording are untrusted data: they are sanitised so they can neither forge the marker line nor
notify anyone. Product keys map to repos in `intake.json`; nothing here knows a real repo.
"""
import copy
import hashlib
import json
import re
import subprocess

from . import board, sources, store, sweep
from .store import FactoryError

INTAKE_REL = "intake.json"
SOURCE = "team-chat"
MIN_TITLE = 8
SLUG_MAX = 40
JAM_TIMEOUT = 10
JAM_MAX_ITEMS = 5
MONEY_WORDS = ("payout", "withdraw", "balance", "refund", "invoice")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
JAM_RE = re.compile(r"^https://jam\.dev/c/[A-Za-z0-9_-]+/?\Z")
STEP_RE = re.compile(r"^\s*(\d+)[.)]\s*\S")
ENRICHMENT_TITLES = (("console_errors", "Console errors"), ("failed_requests", "Failed requests"))

DEFAULT_INTAKE = {"repos": {}, "jam_read": None}

# Labels this lane adds on top of `intake` and `source:team-chat`, with their description and colour.
EXTRA_LABELS = {
    "needs-recording": ("No recording yet: the fix lane waits for one", "fbca04"),
    "needs-human:money": ("Touches money: the owner decides", "b60205"),
}

# What to ask the team when a field is missing (the one line the agent relays).
MISSING_REASONS = {
    "product": "missing --product: the product key the team saw the bug on",
    "title": "missing --title: one line saying what broke",
    "steps": "missing --steps: how to make it happen, at least 2 numbered lines (1. ... 2. ...)",
    "recording": "missing --jam: a https://jam.dev/c/<id> recording, or --no-recording when the "
                 "reporter cannot record",
}


# ---------- config ----------


def valid_jam_read(value):
    """A non-empty list of non-blank strings: the command `jam_read` runs, one word per item."""
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x.strip() for x in value)


def intake():
    """intake.json, refused unless it has the expected shape (a bad shape would crash a filing)."""
    data = store.read(INTAKE_REL, copy.deepcopy(DEFAULT_INTAKE))
    ok = isinstance(data, dict)
    if ok:
        repos, jam_read = data.get("repos"), data.get("jam_read")
        ok = (
            isinstance(repos, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in repos.items())
            and (jam_read is None or valid_jam_read(jam_read))
        )
    if not ok:
        raise FactoryError(f"{store.path(INTAKE_REL)} is not an intake config: fix or restore it")
    return data


def save_intake(data):
    store.write(INTAKE_REL, data)


# ---------- text the team typed (untrusted) ----------


def normalize(title):
    """The title as compared for duplicates: case, spacing and punctuation ignored (\\w keeps
    every script, so Arabic titles still differ from each other)."""
    return " ".join(re.findall(r"\w+", (title or "").casefold()))


def _one_line(text):
    """Untrusted text with HTML comments stripped and whitespace collapsed to single spaces."""
    return " ".join(sweep._clean_source_text(text).split())


def _safe_title(title):
    """One plain line that cannot notify anyone: an @name in an issue title pings that person,
    so a zero-width space after the @ breaks the mention and keeps the words readable."""
    return _defuse(title).replace("@", "@\u200b")[:200]


def _defuse(text):
    """Untrusted text that says `factory-sweep:` must not pass for the marker line the sweep and
    this lane dedupe on. A zero-width space keeps it readable and stops it being a marker."""
    return text.replace("factory-sweep:", "factory-sweep:\u200b")


def _numbered_lines(steps):
    """Steps typed on one line ("1. open it 2. tap pay") split to one step per line, so the team can
    type them either way. Only the next number in sequence starts a step, so "iOS 17." stays inside
    its step. Text that already has two numbered lines is left alone."""
    if len(re.findall(r"(?m)^\s*\d+[.)]\s*\S", steps)) >= 2 or not re.match(r"\s*1[.)]\s", steps):
        return steps
    out, pos, n = [], 0, 2
    while True:
        m = re.compile(rf"\s+{n}[.)]\s").search(steps, pos)
        if not m:
            break
        out.append(steps[pos:m.start()])
        pos, n = m.end() - len(f"{n}. "), n + 1
    out.append(steps[pos:])
    return "\n".join(x.strip() for x in out)


def _slug(title):
    """Lowercase kebab of the title plus a short hash of it, at most 40 characters: the hash keeps two
    different titles (a long shared prefix, or titles with no latin letters) from sharing a marker."""
    digest = hashlib.sha1(normalize(title).encode("utf-8")).hexdigest()[:8]
    kebab = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:SLUG_MAX - 9].strip("-")
    return f"{kebab}-{digest}" if kebab else f"t-{digest}"


# ---------- the rules ----------


def _fields(cfg, product, title, steps, jam, no_recording, affected, group, owner_repo=None, material=()):
    """Validated, sanitised fields, or (None, missing, problems). Reads no GitHub.
    owner_repo: the owner reports from the dashboard, to this repo. A title is enough; a report with no
    steps, recording or material (links and upload ids) is labelled needs-recording, so the fix lane waits."""
    missing, problems = [], []
    product = (product or "").strip()
    title = _one_line(title)
    steps = _numbered_lines((steps or "").strip("\n"))
    jam = re.sub(r"[?#].*$", "", (jam or "").strip()).strip()  # a copied link may carry ?utm=.. or #..
    affected = _one_line(affected)

    repo = None
    if not product:
        missing.append("product")
    elif owner_repo:
        repo = owner_repo
    elif product not in cfg["repos"]:
        problems.append(f"product {product!r} is not configured "
                        f"(factory intake config set repos.{product} owner/repo)")
    else:
        repo = cfg["repos"][product]

    if not title:
        missing.append("title")
    elif len(title) < MIN_TITLE:
        problems.append(f"title {title!r} is too short: say what broke in at least {MIN_TITLE} characters")

    numbers = [int(m.group(1)) for m in (STEP_RE.match(ln) for ln in steps.splitlines()) if m]
    if owner_repo:
        if not sweep._clean_source_text(steps).strip():  # only comment markers, from a pasted template
            steps = ""
        no_recording = not (steps or jam or material)
    elif not steps.strip():
        missing.append("steps")
    elif len(numbers) < 2 or numbers[0] != 1 or 2 not in numbers:
        problems.append("steps need 2 or more numbered lines, starting at 1. and 2. "
                        "(1. open the page, 2. tap pay)")

    if jam and no_recording:
        problems.append("--jam and --no-recording together: give the recording, or say there is none")
    elif not jam and not no_recording and not owner_repo:
        missing.append("recording")
    elif jam and not JAM_RE.match(jam):
        problems.append(f"bad --jam {jam!r}: record it again with Jam "
                        f"(the link must be https://jam.dev/c/<id>)")

    if missing or problems:
        return None, missing, problems

    steps = _defuse(steps)
    affected = _defuse(affected)
    money = any(w in f"{title} {steps}".casefold() for w in MONEY_WORDS)
    labels = (["needs-recording"] if no_recording else []) + (["needs-human:money"] if money else [])
    slug = _slug(title)
    fields = {
        "product": product, "repo": repo,
        "title": _safe_title(title), "title_text": title,
        "steps": steps, "jam": jam or None,
        "recording": jam or "none yet",
        "affected": affected, "group": group or "team chat", "material": list(material),
        "money": money, "labels": labels,
        "all_labels": [sweep.INTAKE_LABEL, f"source:{SOURCE}"] + labels,
        "slug": slug, "marker": sweep.marker(SOURCE, slug),
    }
    return fields, [], []


# ---------- issue bodies ----------


def issue_body(fields, enrichment=()):
    """Product, affected, who reported it, the recording, the steps, optional jam output, and the
    marker as the LAST line. Steps and jam output are fenced and inlined so they cannot break out."""
    lines = [f"Product: {sweep._safe_inline(fields['product'])}"]
    if fields["affected"]:
        lines.append(f"Affected: {sweep._safe_inline(fields['affected'])}")
    lines += [f"Reported in: {fields['group']}", f"Recording: {fields['recording']}", "", "Steps:"]
    lines += sweep._safe_fence(fields["steps"].splitlines() or ["not given"])
    for title, items in [*enrichment, *([("Files and links", fields["material"])] if fields["material"] else [])]:
        lines += ["", f"{title}:"]
        lines += [f"- {sweep._safe_inline(x)}" for x in items]
    lines += ["", fields["marker"]]
    return "\n".join(lines)


def join_body(fields):
    lines = [f"Recording: {fields['recording']}", "", "Steps:"]
    return "\n".join(lines + sweep._safe_fence(fields["steps"].splitlines()))


def jam_enrichment(cfg, url):
    """At most 5 console errors and 5 failed requests from the configured `jam_read` command.
    Anything wrong here (no command, timeout, bad JSON) is ignored: it never blocks filing."""
    cmd = cfg.get("jam_read")
    if not cmd or not url:
        return []
    try:
        done = subprocess.run([*cmd, url], capture_output=True, text=True, timeout=JAM_TIMEOUT)
        data = json.loads(done.stdout or "")
    except Exception:  # a missing command, a timeout, bad JSON: enrichment is optional
        return []
    if not isinstance(data, dict):
        return []
    out = []
    for key, title in ENRICHMENT_TITLES:
        values = data.get(key)
        if not isinstance(values, list):
            continue
        items = [" ".join(str(v).split())[:200] for v in values if str(v).strip()][:JAM_MAX_ITEMS]
        if items:
            out.append((title, items))
    return out


# ---------- duplicates ----------


def duplicates(repo, title):
    """Open issues in `repo` labelled source:team-chat that match by marker or by title.
    The marker counts only as the LAST line, so one quoted inside a body never matches.
    A read failure propagates: filing blind would duplicate every open issue."""
    items = sweep.list_source_issues(repo, SOURCE, state="open")
    hit = sweep.marker_map(items, SOURCE).get(sweep.marker(SOURCE, _slug(title)))
    out = [{"number": hit["number"], "title": hit.get("title") or ""}] if hit else []
    seen, want = {x["number"] for x in out}, normalize(title)
    for it in items:
        if it.get("number") not in seen and normalize(it.get("title")) == want:
            out.append({"number": it.get("number"), "title": it.get("title") or ""})
    return out


# ---------- check ----------


def check(product, title, steps, jam=None, no_recording=False, affected=None, group=None):
    """What is missing or wrong, and the open issues that look the same. Files nothing."""
    cfg = intake()
    fields, missing, problems = _fields(cfg, product, title, steps, jam, no_recording, affected, group)
    repo = cfg["repos"].get((product or "").strip())
    clean = _one_line(title)
    dups = duplicates(repo, clean) if repo and clean else []
    return {"ok": not (missing or problems or dups), "missing": missing, "problems": problems,
            "duplicates": dups}


def check_text(res):
    if res["ok"]:
        return "ok"
    parts = []
    if res["missing"]:
        parts.append("missing: " + ", ".join(res["missing"]))
    parts += res["problems"]
    if res["duplicates"]:
        parts.append("duplicates: " + ", ".join(f"#{d['number']} {d['title']}" for d in res["duplicates"]))
    return " | ".join(parts)


# ---------- file ----------


def run(product, title, steps, jam=None, no_recording=False, affected=None, group=None,
        new=False, join=None, dry=False, owner_repo=None, material=()):
    if new and join is not None:
        raise FactoryError("--new and --join together: file it as a new issue, or add this recording to one")
    if join is not None and join < 1:
        raise FactoryError(f"bad --join {join}: use a positive issue number")
    cfg = intake()
    fields, missing, problems = _fields(cfg, product, title, steps, jam, no_recording, affected, group, owner_repo, material)
    if missing or problems:
        raise FactoryError(problems[0] if problems else MISSING_REASONS[missing[0]])

    dups = duplicates(fields["repo"], fields["title_text"])
    if dups and not new and join is None:
        lines = [f"duplicate: {fields['repo']}#{d['number']} {d['title']}" for d in dups]
        lines.append(f"nothing filed: use --new to file it anyway, or --join {dups[0]['number']} "
                     f"to add this recording to the existing issue")
        return {"filed": False, "repo": fields["repo"], "duplicates": dups}, "\n".join(lines)

    if join is not None:
        if not fields["jam"]:
            raise FactoryError("--join adds a recording: give --jam (a report without one has nothing to add)")
        if join not in {d["number"] for d in dups}:
            raise FactoryError(f"--join {join} is not an open duplicate of this report "
                               f"({', '.join('#%s' % d['number'] for d in dups) or 'none found'}): "
                               f"use --new to file it")
        body = join_body(fields)
        if dry:
            return ({"dry": True, "repo": fields["repo"], "joined": join, "body": body},
                    f"would join {fields['repo']}#{join}:\n{body}")
        if fields["money"]:  # a money bug joined onto an issue must not lose its label (before the comment: a retry must not repeat it)
            board._ensure_label(fields["repo"], "needs-human:money", *EXTRA_LABELS["needs-human:money"])
            sources.run("gh", "issue", "edit", str(join), "--repo", fields["repo"],
                        "--add-label", "needs-human:money")
        sources.run("gh", "issue", "comment", str(join), "--repo", fields["repo"], "--body", body)
        try:  # the recording is here now: the fix lane may pick the issue up
            sources.run("gh", "issue", "edit", str(join), "--repo", fields["repo"],
                        "--remove-label", "needs-recording")
        except FactoryError:  # the label was not on the issue
            pass
        return ({"filed": False, "repo": fields["repo"], "joined": join},
                f"joined {fields['repo']}#{join}: recording and steps added")

    # the owner's form shows no preview, so no console error or request URL goes into a public issue from it
    body = issue_body(fields, [] if owner_repo else jam_enrichment(cfg, fields["jam"]))
    if dry:
        return ({"dry": True, "repo": fields["repo"], "title": fields["title"], "body": body,
                 "labels": fields["all_labels"], "duplicates": dups},
                f"would file {fields['repo']}: {fields['title']}\n"
                f"labels: {', '.join(fields['all_labels'])}\n\n{body}")

    sweep.ensure_labels(fields["repo"], SOURCE)
    for label in fields["labels"]:
        board._ensure_label(fields["repo"], label, *EXTRA_LABELS[label])
    number = sweep.create_issue(fields["repo"], fields["title"], body, SOURCE, labels=fields["labels"])
    return ({"filed": True, "repo": fields["repo"], "number": number, "title": fields["title"],
             "labels": fields["all_labels"], "duplicates": dups},
            f"filed {fields['repo']}#{number}: {fields['title_text']}")
