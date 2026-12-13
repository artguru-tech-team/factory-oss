# Moved actions: Settings > Products & sources and Where did it go?

The last phase of the navigation rework adds the setup checklist, rebuilds Where did it go? and removes the code
the earlier phases left behind. Every address that worked before still opens its page. `tests/test_empty_browser.mjs`
runs the checklist's Refresh and opens every row of Where did it go?.

## Products & sources (was Agents > Growth > Sources)

| Action | New place |
|---|---|
| The metric source of each product, its latest reading, whether the last run read it cleanly | Products & sources, "Metric sources", last section |
| Refresh, and Retry when the growth agent cannot load | Same buttons, in that section |
| Which checks fail, and how to fix them | New: Products & sources, "Setup checklist", first section. Refresh runs the `factory doctor` checks again |
| The command that adds a product | New: Products & sources, "Products", when there is none |

## Settings > Where did it go? (was Settings > Coverage)

| Action | New place |
|---|---|
| The map of every group, tab and pill with its mark | Same page, first table |
| The old section names, each linked to its new place | Same page, second table. It now has a row for every screen of the seven-group layout, and a note ("Removed", "Office button") where a screen has no place |

## Code removed

Nothing a person could press was removed. Four definitions and eight style rules that no screen reached any more
are gone: `dlOpts`, `AP_NUDGE`, `GR_TABS`, `getRcTunisNow` and the rules for `.tok-bar`, `.og-tip`, `.lvl-empty-ico`,
`.badge.ctrl-quota`, `.pm-agent-row .pm-agent` and the three `.rc-warning-flag-*` classes.
`tests/test_template_dead_code.py` fails when a `view*` function is left without a caller or a style rule without a
user, so the next removed screen cannot leave code behind.
