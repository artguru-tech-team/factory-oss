#!/usr/bin/env python3
"""Recover an interrupted `factory self-update` when the live checkout is too broken to start `factory`.

Every install copies this file to the factory home before it changes the checkout. Run that copy:
python3 ~/.factory/self-update-recover.py. It uses only the standard library and Git, never the checkout's code.
"""
import fcntl
import json
import os
import subprocess
import sys

HOME = os.path.dirname(os.path.realpath(__file__))
LIVE = os.path.realpath(os.path.expanduser("~/factory-live"))


def git(*args):
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=LIVE, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, text=True)  # Git's own errors go to the terminal
    if proc.returncode:
        sys.exit(f"self-update-recover: git {args[0]} failed; fix the error above and run this again")
    return proc.stdout.strip()


def main():
    lock = open(os.path.join(git("rev-parse", "--absolute-git-dir"), "self-update.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("self-update-recover: a self-update command is already running")
    try:
        with open(os.path.join(HOME, "self-update.json"), encoding="utf-8") as f:
            move = json.load(f).get("pending")
    except FileNotFoundError:
        move = None
    if not move:
        sys.exit("self-update-recover: no interrupted self-update is recorded; nothing was changed")
    if git("rev-parse", "HEAD") not in (move["previous"], move["target"]):
        sys.exit("self-update-recover: live HEAD has changed since the self-update; inspect git log first")
    # Finish the cut-short checkout first, so that going back also removes the files it added.
    git("checkout", "--force", "--detach", move["target"])
    git("checkout", "--detach", "--no-overwrite-ignore", move["previous"])
    os.environ["FACTORY_HOME"] = HOME
    os.chdir(LIVE)  # exec closes the lock, and rollback takes it again
    os.execv(sys.executable, [sys.executable, "bin/factory", "self-update", "rollback"])


if __name__ == "__main__":
    main()
