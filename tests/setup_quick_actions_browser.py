#!/usr/bin/env python3
"""Setup for the + New menu browser test: the Features test's factory, plus a second product with two repos,
one live session, and a GitHub that records issues instead of filing them."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import build, questions, serve, sources, store, uploads
from tests import setup_features_browser as base

seed, agents_data = base.seed, build.agents_data


def more():
    seed()
    ps = store.products()
    store.write("products.json", {**ps, "orbit": {"name": "Orbit", "workspaces": [], "repos": ["orbit/web", "orbit/app"],
                                                  "run_labels": []}})
    store.write("intake.json", {"repos": {"orbit": "orbit/web"}, "jam_read": None})
    base.save_proj("orbit-inv", "Team invitations", [base.phase("Build", 1, 4, base.day(9))], product="orbit")


def fake_run(*argv):
    if argv[:3] == ("gh", "issue", "create"):
        if "Server is down" in argv[argv.index("--title") + 1]:
            raise store.FactoryError("gh issue create failed: no network")
        return "https://github.com/acme/app/issues/431"
    return ""


def fake_ask(idea, product, project=None, repo=None):
    """One answer for each idea, so a test can see its own questions; an idea with "down" has no writer."""
    if "down" in idea:
        raise questions.QuestionsError("the question writer did not answer (no network)")
    return {"found": [f"{(project or {}).get('name', product)} has a plan."], "questions": [
        {"q": f"Who uses {idea}?", "why": "It sets the first screen.", "options": ["Shop owners", "Buyers <b>"], "need": True},
        {"q": "Is there an email?", "why": "It adds a template.", "options": ["Yes", "No"], "need": False},
        {"q": "Which page shows it?", "why": "It sets the menu.", "options": ["Settings", "Home"], "need": False}]}


questions.ask = fake_ask
base.seed = more
sources.run = fake_run
sources.gh_json = lambda *a, **k: [{"number": 7, "title": "Export button does nothing", "body": "", "state": "open",
                                    "state_reason": None, "closed_at": None}]
serve.live_agent_threads = lambda: {"t-live"}
uploads.KEEP_FREE = 0  # the test machine's disk is not the subject

if __name__ == "__main__":
    base.main()
