"""Install deploy/crontab.txt into the user's crontab.

Lines tagged `# factory-<name>` belong to the file: sync replaces them all with the file's lines.
Every other crontab line is kept as it is.
"""
import re
import subprocess
from pathlib import Path

from .store import FactoryError

FILE = Path(__file__).resolve().parent.parent / "deploy" / "crontab.txt"
TAG = "# factory-"


def _tag(line: str) -> str | None:
    i = line.rfind(TAG)
    return line[i + 2:].strip() if i >= 0 else None


def job_lines(text: str) -> list[tuple[str, str, str]]:
    """(job id, schedule, command) for every live line that runs through `factory job run` on a five-field
    schedule (not @reboot, not commented out)."""
    out = []
    for line in text.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6 or line.lstrip().startswith(("#", "@")):
            continue
        job = re.search(r" job run ([a-z0-9-]+) ", parts[5])
        if job:
            out.append((job.group(1), " ".join(parts[:5]), parts[5]))
    return out


def plan(current: str, wanted: str) -> tuple[str, list[tuple[str, str]]]:
    """The new crontab text and the changes, as (add|change|remove|dedupe|paused, tag).

    A tagged line commented out in the crontab is paused by hand: it stays as it is."""
    new = [l for l in wanted.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    untagged = [l for l in new if not _tag(l)]
    if untagged:
        raise FactoryError(f"crontab.txt line has no '{TAG}<name>' tag: {untagged[0]}")
    neu = {_tag(l): l for l in new}
    if len(neu) != len(new):
        raise FactoryError("crontab.txt has a tag twice")
    lines = current.splitlines()
    paused = {_tag(l) for l in lines if _tag(l) and l.lstrip().startswith("#")}
    active = [l for l in lines if _tag(l) and _tag(l) not in paused]
    old = {_tag(l): l for l in active}
    changes = [("add", t) for t in neu if t not in old and t not in paused]
    changes += [("change", t) for t in neu if t in old and old[t] != neu[t]]
    changes += [("remove", t) for t in old if t not in neu]
    changes += [("paused", t) for t in neu if t in paused]
    keep = [l for l in lines if not _tag(l) or _tag(l) in paused]
    text = "\n".join(keep + [l for l in new if _tag(l) not in paused]) + "\n"
    seen = set()
    changes += [("dedupe", t) for t in (_tag(l) for l in active) if t in seen or seen.add(t)]
    return text, changes


def _read() -> str:
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if r.returncode == 0:
        return r.stdout
    if "no crontab" in r.stderr:
        return ""
    raise FactoryError(f"crontab -l failed: {r.stderr.strip()}")


def sync(dry: bool = False, path: Path = FILE) -> list[tuple[str, str]]:
    text, changes = plan(_read(), path.read_text())
    if [c for c in changes if c[0] != "paused"] and not dry:
        r = subprocess.run(["crontab", "-"], input=text, capture_output=True, text=True)
        if r.returncode != 0:
            raise FactoryError(f"crontab - failed: {r.stderr.strip()}")
    return changes
