#!/usr/bin/env python3
"""Setup for the attachments browser test: the Features test's factory plus one open ask and one roadmap row."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import roadmap, store, uploads
from tests import setup_features_browser as base

seed = base.seed


def more():
    seed()
    store.add_ask_item("healthy", "action", "Merge the relaunch fix?", "Review is clean", "The fix lane stalled for 2 days.",
                       [["a", "Merge it"], ["b", "Not now"]], "a", "", "claude", "t-agent")
    store.add_ask_item("healthy", "action", "Allow the next step?", "A code gate", "Only the factory reads this one.",
                       [["a", "Allow"], ["b", "Not now"]], "a", "", "levels", None)
    roadmap.add("acme", "now", "Attach videos where you write to an agent")


base.seed = more
uploads.KEEP_FREE = 0  # the test machine's disk is not the subject

if __name__ == "__main__":
    base.main()
