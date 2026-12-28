"""Recover an interrupted `factory self-update` when the live checkout is too broken to start `factory`.

Every install copies this file to the factory home before it changes the checkout. Run that copy:
python3 ~/.factory/self-update-recover.py. It uses only the standard library and Git, never the checkout's code.
"""
import fcntl
import json
import os
import subprocess
import sys


def git(repo, *args, allowed=(0,)):
    try:
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git {args[0]} failed: {e}") from e
    if proc.returncode not in allowed:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(proc.stderr).strip()}")
    return proc.stdout


def restore(repo, previous, target):
    """Put `previous` back over a checkout of `target` that was cut short. It never writes `target` again: the
    write that failed may fail again. Uncommitted changes to tracked files are lost."""
    git(repo, "checkout", "--force", "--detach", previous)
    # Files that `target` adds are untracked when Git stopped before it saved its index, so the checkout above
    # leaves them. Delete one only when Git wrote it: it holds the start, or all, of the committed file.
    added = git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=A", "-z", previous, target)
    for name in filter(None, os.fsdecode(added).split("\0")):
        path = os.path.join(os.path.realpath(repo), name)
        folder = os.path.dirname(path)
        if not os.path.lexists(path) or os.path.realpath(folder) != folder:
            continue
        try:
            if os.path.islink(path):
                found = os.fsencode(os.readlink(path))
            else:
                with open(path, "rb") as f:
                    found = f.read()
            if not git(repo, "cat-file", "blob", f"{target}:{name}").startswith(found):
                raise RuntimeError("its content is not from the update")
            os.unlink(path)
        except (OSError, RuntimeError) as e:
            print(f"self-update: left {path} in place: {e}", file=sys.stderr)
            continue
        try:
            os.removedirs(folder)  # only the folders this left empty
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
        if git(live, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)):
            raise RuntimeError("the live checkout is on a branch; save any work there, then run git checkout --detach")
        if os.fsdecode(git(live, "rev-parse", "HEAD")).strip() not in (move["previous"], move["target"]):
            raise RuntimeError("live HEAD has changed since the self-update; inspect git log first")
        restore(live, move["previous"], move["target"])
    os.environ["FACTORY_HOME"] = home
    os.chdir(live)
    # rollback takes the lock again. --interrupted: if another rollback got there first, do not undo one more update.
    os.execv(sys.executable, [sys.executable, "bin/factory", "self-update", "rollback", "--interrupted"])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"self-update-recover: {error}")
