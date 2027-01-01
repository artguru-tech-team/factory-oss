# Contributing

## Filing a bug

Open an issue in this repository with what happened, what you expected, and how to reproduce it (including any error output).

## Roadmap

The public roadmap lives in pinned issue #250 and is updated automatically every day. Comment on that issue to ask about an item or suggest a new one; bugs belong in their own issue.

## Pull requests and closing issues

An issue is closed automatically when the pull request that fixes it merges with `Fixes #N` in its description. The pull request template starts with `Fixes #`: fill in the issue number, or delete that line when there is no linked issue.

## Pull requests from a fork

The `public-scan` check fails on your fork's PR: it needs a secret that forks never receive. A maintainer reads your diff and mirrors your branch's head commit into this repository to run the scan and the tests on it, so you do not have to do anything about that red check. Your own pull request is the one we merge, so you stay the author of your work. If it needs a change we ask you, or push onto your branch when you allow maintainer edits. Keep your branch up to date with `main`: a branch whose workflow files differ from `main` cannot be mirrored.

## Running the tests

Requires Python 3.12+ with `pytest`, `PyJWT` and `cryptography`. The browser checks also need Playwright.

```sh
python3 -m pytest -q tests                  # same suite as the line below
python3 -m unittest discover -s tests -t .
FACTORY_HOME=/tmp/copy FACTORY_BIN=bin/factory [PRODUCT=acme] [PROJECT=ds] PLAYWRIGHT=/path/to/node_modules/playwright/index.mjs node tests/browser_check.mjs "http://127.0.0.1:3045/?k=KEY" /tmp/shots [lever id]
PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_inbox_draft_poll.mjs [/tmp/shots]
PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_pm_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs SCREENSHOT_DIR=/tmp/shots node tests/test_release_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_supervisor_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_empty_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_quick_actions_browser.mjs
bin/public-scan
```

`bin/public-scan` is the check before publishing a fork: it reads every string in your state (`$FACTORY_HOME`, all `.json` and `.jsonl` files: roadmap titles, PR titles, ticket topics, project names, config values) and fails when one, or a 5-word run of one, also appears in a tracked file, such as a test fixture copied from real data. It does not check text inside `factory/`, `template/`, `bin/` and `deploy/` (text found there is also dropped elsewhere, since the code writes it into state), strings under 16 characters or of one word, agent message files (inbox, relay, answers, autopilot, chatscan, agents-extra, assign-pending: only their `title`, `short`, `question`, `name` and `goal` fields are read), the `secrets`, `site`, `site-public` and `protos` folders, or the skill and token caches. Keep a keyword `git grep` of your names and domains for those. Accept a reviewed, harmless hit by adding it to `.public-scan-ignore`, exactly as printed. With no state folder it passes; outside a git checkout it exits 2.

The inbox draft poll check (`tests/test_inbox_draft_poll.mjs`) is self-contained: it builds a temp `FACTORY_HOME` with `FACTORY_T3_DB` and fake datasource paths (never reads real agent data), starts an ephemeral server, and tests `home` and `drawer` (`#/p/<proj>`) at 390 and 1440 px, and `#/all` at 1440 px. It asserts that closed items vanish within 35 s across all copies (in `#main` and `#drawer`), all counts stay consistent, and active draft text and choices remain intact without console errors.

The browser check loads the page at 390 and 1440 px (home of `PRODUCT`, the drawer of `PROJECT`, the Agents and All views). It fails on console errors, external requests, horizontal scroll, and any chart element outside its card or with a NaN coordinate. Given a lever id, it also saves an answer through `POST /api/answers`, then checks that `factory answers` returns it. Run that part against a copy of the state (`FACTORY_HOME=/tmp/copy`) so test answers never reach the real inbox.
