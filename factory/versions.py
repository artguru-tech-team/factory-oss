"""Instruction versions: a short fingerprint of the skill, the agent file and the model behind a review or a
build, so the metrics can compare the work done before and after an instruction change."""
import hashlib
import os
import re
import stat

from .store import FactoryError

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
BARE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # the name without its plugin prefix: never '..' or empty


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_FILES, MAX_BYTES = 200, 5 << 20  # a skill folder is a few files: more means a wrong path, never a skill


def _by_name(name, kind):
    """The installed copy under ~/.claude, else this repo's own (a plugin install reads it from here)."""
    rel = ("skills", name) if kind == "skill" else ("agents", name + ".md")
    home = os.path.join(os.path.expanduser("~/.claude"), *rel)
    return home if _usable(home, kind) else os.path.join(REPO, *rel)


def _usable(path, kind):
    return os.path.isfile(os.path.join(path, "SKILL.md")) if kind == "skill" else os.path.isfile(path)


def _digest(path):
    """sha256 of a file, or of every file under a folder (relative path and bytes, in sorted order).
    None when the path does not exist. A file link is read wherever it points, within the caps; a folder link
    out of the folder is hashed by its target path, never walked."""
    h = hashlib.sha256()
    if os.path.isfile(path):
        root, files = os.path.dirname(os.path.realpath(path)), [(os.path.basename(path), path)]
    elif os.path.isdir(path):
        root = os.path.realpath(path)
        files = sorted((os.path.relpath(os.path.join(d, f), path), os.path.join(d, f))
                       for d, dirs, names in os.walk(path)
                       for f in names + [x for x in dirs if os.path.islink(os.path.join(d, x))])
    else:
        return None
    if len(files) > MAX_FILES:
        raise FactoryError(f"{path}: more than {MAX_FILES} files, not a skill folder")
    total = 0
    for rel, full in files:
        h.update(os.fsencode(rel) + b"\0")
        real = os.path.realpath(full)
        if os.path.isdir(real):  # a folder link inside is walked under its own name
            h.update(b"\1link " + os.fsencode(os.path.relpath(real, root) if _inside(root, real) else real))
        else:
            data = _read_regular(real, MAX_BYTES - total + 1)  # the cap holds even if the file grows meanwhile
            total += len(data)
            if total > MAX_BYTES:
                raise FactoryError(f"{path}: more than {MAX_BYTES >> 20} MB, not a skill or agent file")
            h.update(data)
        h.update(b"\0")
    return h.hexdigest()


def _read_regular(path, limit):
    """At most `limit` bytes of a regular file. A dangling link, a pipe, a device or an unreadable file gives a
    marker: opened non-blocking and checked on the open file, so a swap after any earlier check cannot block."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return b"\1unreadable"
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b"\1unreadable"
        try:
            return f.read(limit)
        except OSError:
            return b"\1unreadable"


def _inside(root, real):
    try:
        return os.path.commonpath([root, real]) == root
    except ValueError:  # another drive
        return False


def _part(value, kind):
    """'<name>@<8 hex>' for a skill (a folder) or an agent file, given by name or by path; '@missing' when the
    file is not there, so a lost file shows as its own version instead of failing the record."""
    if not isinstance(value, str) or not value.strip():
        raise FactoryError(f"{kind}: must be a name or a path")
    value = value.strip()
    if os.sep in value:
        path = os.path.abspath(os.path.expanduser(value))
        if kind == "skill" and os.path.basename(path) == "SKILL.md":
            path = os.path.dirname(path)  # the skill is its whole folder, references included
        if os.path.exists(path) and not _usable(path, kind):
            raise FactoryError(f"{kind}: {value!r} is not a skill folder with a SKILL.md" if kind == "skill"
                               else f"{kind}: {value!r} is not an agent .md file")
        if kind == "agent" and not path.endswith(".md"):
            raise FactoryError(f"{kind}: {value!r} is not an agent .md file")
        name = os.path.basename(path)
        name = name[:-3] if name.endswith(".md") else name
    elif NAME_RE.fullmatch(value) and BARE_RE.fullmatch(name := value.rsplit(":", 1)[-1].removesuffix(".md")):
        path = _by_name(name, kind)  # 'plugin:name' and 'name.md' are that name
    else:
        raise FactoryError(f"{kind}: {value!r} is neither a name nor a path")
    try:
        digest = _digest(path)
    except FactoryError:
        if os.sep in value:
            raise  # a wrong path given by hand
        digest = "toolarge"  # an installed skill past the caps: recorded as such, never blocks a launch or a record
    return f"{name}@{digest[:8] if digest else 'missing'}"


def instructions(skill, agent):
    """The skill and agent parts alone: taken when an agent starts, so an edit made while it runs is not
    credited to it."""
    return {"skill": _part(skill, "skill"), "agent": _part(agent, "agent")}


def fingerprint(skill, agent, model, held=None):
    """Return {skill, agent, model, fingerprint}: the parts and a 12-hex hash over all three. `held` is the
    instructions() taken at the agent's start; without it the files are hashed now."""
    if not isinstance(model, str) or not model.strip():
        raise FactoryError("model: must be a non-empty string")
    parts = {**(held or instructions(skill, agent)), "model": model.strip()}
    joined = "\n".join(parts.values())
    return {**parts, "fingerprint": hashlib.sha256(joined.encode()).hexdigest()[:12]}


def compare(rows):
    """Group review rows by fingerprint, oldest first: count, clean share and flagged share of clean verdicts.
    Rows recorded before versions existed group under 'none'."""
    groups = {}
    for r in rows:
        v = r.get("versions") or {}
        g = groups.setdefault(v.get("fingerprint", "none"), {
            "fingerprint": v.get("fingerprint", "none"), "skill": v.get("skill"), "agent": v.get("agent"),
            "model": v.get("model", r.get("model")), "first": r.get("at"), "last": r.get("at"),
            "reviews": 0, "clean": 0, "flagged": 0})
        if g["model"] != v.get("model", r.get("model")):
            g["model"] = "mixed"  # only the 'none' group of old rows can mix models
        g["last"] = r.get("at")
        g["reviews"] += 1
        if (r.get("review") or {}).get("verdict") == "clean":
            g["clean"] += 1
            g["flagged"] += bool(r.get("flags"))
    return sorted(groups.values(), key=lambda g: g["first"] or "")
