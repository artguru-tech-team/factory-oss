"""Recover an interrupted `factory self-update` when the live checkout is too broken to start `factory`.

Every install copies this file to the factory home before it changes the checkout. Run that copy:
python3 ~/.factory/self-update-recover.py. It uses only the standard library and Git, never the checkout's code.
"""
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata


def git(repo, *args, allowed=(0,)):
    try:
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git {args[0]} failed: {e}") from e
    if proc.returncode not in allowed:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(proc.stderr).strip()}")
    return proc.stdout


def parents(name):
    parts = name.split("/")
    return {"/".join(parts[:i]) for i in range(1, len(parts))}


def folded(name):
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def same(repo, a, b):
    """Whether two names reach one file. Case and accents can differ on macOS and Windows disks."""
    try:
        return a == b or os.path.samestat(*(os.lstat(os.path.join(repo, name)) for name in (a, b)))
    except OSError:
        return False


def files_in(repo, folder):
    for root, folders, files in os.walk(os.path.join(repo, folder)):
        links = [name for name in folders if os.path.islink(os.path.join(root, name))]
        yield from (os.path.relpath(os.path.join(root, name), repo) for name in files + links)


def in_the_way(repo, old, new):
    """With `old` checked out: the untracked files, ignored ones too, that clash with a file `new` adds. They are
    at its path, inside a folder at its path, or in place of one of its folders."""
    names = git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=A", "-z", old, new)
    names = set(filter(None, os.fsdecode(names).split("\0")))
    added, folders = {}, {}
    for known, paths in (added, names), (folders, set().union(*map(parents, names))):
        for path in paths:
            known.setdefault(folded(path), []).append(path)

    def at(path, known):
        return any(same(repo, path, other) for other in known.get(folded(path), ()))

    untracked = []
    for name in filter(None, os.fsdecode(git(repo, "ls-files", "--others", "-z")).split("\0")):
        # Git lists a nested repository as one name ending in /, and adds files to it like to any other folder.
        path = name.rstrip("/")
        untracked += files_in(repo, path) if path != name and at(path, folders) else [path]
    return [path for path in untracked
            if at(path, added) or at(path, folders) or any(at(folder, added) for folder in parents(path))]


def set_aside(repo, home, previous, target):
    """With `previous` checked out again, move away the files of `target` that a checkout cut short left untracked.
    They can shadow the restored code and block the next update. Moved, not deleted: one may not be Git's.
    A file that cannot be moved must not keep the servers down: the next install names it."""
    kept = None
    for name in in_the_way(repo, previous, target):
        source = os.path.join(repo, name)
        try:
            kept = kept or tempfile.mkdtemp(prefix="self-update-leftovers-", dir=home)
            to = os.path.join(kept, name)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.move(source, to)
        except OSError as e:
            print(f"self-update: left {source} in place: {e}", file=sys.stderr)
            continue
        print(f"self-update: moved {source} to {to}", file=sys.stderr)
        try:
            os.removedirs(os.path.dirname(source))  # only the folders this left empty
        except OSError:
            pass


def main():
    home = os.path.dirname(os.path.realpath(__file__))
    live = os.path.realpath(os.path.expanduser("~/factory-live"))
    git_dir = os.fsdecode(git(live, "rev-parse", "--absolute-git-dir")).strip()
    with open(os.path.join(git_dir, "self-update.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("a self-update command is already running") from None
        try:
            with open(os.path.join(home, "self-update.json"), encoding="utf-8") as f:
                move = json.load(f).get("pending")
        except FileNotFoundError:
            move = None
        if not move:
            raise RuntimeError("no interrupted self-update is recorded; nothing was changed")
        detach = f"git -C {shlex.quote(live)} checkout --detach"
        if git(live, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)):
            raise RuntimeError(f"the live checkout is on a branch; save any work there, then run {detach}")
        if os.fsdecode(git(live, "rev-parse", "HEAD")).strip() not in (move["previous"], move["target"]):
            raise RuntimeError("live HEAD has changed since the self-update; inspect git log and save any work in "
                               f"the live checkout, run {detach} --no-overwrite-ignore {move['previous']}, "
                               "then run this script again")
        # Never check out `target` to finish it: the write that failed may fail again.
        git(live, "checkout", "--force", "--detach", move["previous"])
        set_aside(live, home, move["previous"], move["target"])
    os.environ["FACTORY_HOME"] = home
    os.chdir(live)
    # rollback takes the lock again. --interrupted: if another rollback got there first, do not undo one more update.
    os.execv(sys.executable, [sys.executable, "bin/factory", "self-update", "rollback", "--interrupted"])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"self-update-recover: {error}")
