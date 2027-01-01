"""Recover an interrupted `factory self-update` when the live checkout is too broken to start `factory`.

Each install, and each rollback of a finished update, copies this file to the factory home before it changes the
checkout. Run that copy: python3 ~/.factory/self-update-recover.py. It restores the previous commit with only the
standard library and Git, then runs the rollback of that version.
"""
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile


def git(repo, *args, allowed=(0,)):
    try:
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git {args[0]} failed: {e}") from e
    if proc.returncode not in allowed:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(proc.stderr).strip()}")
    return proc.stdout


def names(repo, command, *args):
    return set(filter(None, os.fsdecode(git(repo, command, "-z", *args)).split("\0")))


def parents(name):
    parts = name.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def in_the_way(repo, commit):
    """The untracked files and folders at a path that a checkout of `commit` writes. This looks at the disk, because
    Git's list of untracked files leaves out a socket, for example, or a file in a folder that it cannot list."""
    tracked = names(repo, "ls-files")
    tracked_folders = set().union(*map(parents, tracked))

    def is_folder(path):
        full = os.path.join(repo, path)
        return os.path.isdir(full) and not os.path.islink(full)

    found = set()
    for name in names(repo, "ls-tree", "-r", "--name-only", commit):
        # Whatever is in place of one of its folders, or at its own path.
        top = next((path for path in parents(name) if not is_folder(path)), name)
        todo = [(top, None)] if os.path.lexists(os.path.join(repo, top)) else []
        while todo:
            path, whole = todo.pop()
            if is_folder(path):
                if path not in tracked_folders:
                    whole = whole or path  # found as one, so that a nested repository stays whole
                try:
                    todo += [(f"{path}/{entry}", whole) for entry in os.listdir(os.path.join(repo, path))]
                except OSError:
                    if whole:  # it may hold anything; a tracked folder that cannot be listed stops Git itself
                        found.add(whole)
            elif path not in tracked:
                found.add(whole or path)
    return sorted(found)


def copy(source, to):
    """For a move to another disk, which deletes `source` next: a power cut must not lose both.
    On ext4, XFS and Btrfs the sync of a new file also saves its name and the new folders above it."""
    shutil.copyfile(source, to)
    with open(to, "rb") as f:
        shutil.copystat(source, to)
        os.fsync(f.fileno())


def set_aside(repo, home, commit, strict=False):
    """Move away the untracked files that clash with a file of `commit`. Moved, not deleted: one may not be Git's.
    Strict is for the commit to restore: its checkout would overwrite a file that cannot be moved, so stop there.
    Files that a checkout of `commit` cut short left behind can shadow the restored code and block the next update,
    but one that cannot be moved must not keep the servers down: the next install names it."""
    kept = None
    for name in in_the_way(repo, commit):
        source = os.path.join(repo, name)
        try:
            kept = kept or tempfile.mkdtemp(prefix="self-update-leftovers-", dir=home)
            to = os.path.join(kept, name)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.move(source, to, copy)
        except (OSError, RecursionError) as e:  # a move to another disk copies folder by folder
            if strict:
                raise RuntimeError(f"cannot move {source} out of the way: {e}") from e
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
        set_aside(live, home, move["previous"], strict=True)
        # Never check out `target` to finish it: the write that failed may fail again. Force only to replace changed
        # tracked files: otherwise Git usually refuses to overwrite what appeared after the search.
        changed = git(live, "status", "--porcelain", "--untracked-files=no")
        git(live, "checkout", "--force" if changed else "--no-overwrite-ignore", "--detach", move["previous"])
        set_aside(live, home, move["target"])
    os.environ["FACTORY_HOME"] = home
    # The machine's own home, also from a shell that works on an added instance: the rollback refuses any other.
    for name in ("FACTORY_MACHINE_HOME", "FACTORY_BOUND_INSTANCE", "FACTORY_INSTANCE"):
        os.environ.pop(name, None)
    os.chdir(live)
    # rollback takes the lock again. --interrupted: if another rollback got there first, do not undo one more update.
    os.execv(sys.executable, [sys.executable, "bin/factory", "self-update", "rollback", "--interrupted"])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"self-update-recover: {error}")
