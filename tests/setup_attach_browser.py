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
    store.add_ask_item("healthy", "action", "Ship the export button?", "Checks pass", "The button sits above the table.",
                       [["a", "Ship it"], ["b", "Not now"]], "a", "", "claude", "t-agent")
    store.add_ask_item("healthy", "action", "Allow the next step?", "A code gate", "Only the factory reads this one.",
                       [["a", "Allow"], ["b", "Not now"]], "a", "", "levels", None)
    with store.lock():
        store.insert_ask_item("healthy", "action", "Do it: tidy the table", "Do it by claude", "A held request",
                              [["approve", "Approve"], ["reject", "Reject"]], None, "", "ask", None,
                              extra={"ask_id": "q1", "ask_to": ["t-agent", "claude"]})
    roadmap.add("acme", "now", "Attach videos where you write to an agent")


base.seed = more
uploads.KEEP_FREE = 0  # the test machine's disk is not the subject

if __name__ == "__main__":
    base.main()
