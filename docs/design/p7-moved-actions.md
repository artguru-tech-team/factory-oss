# Moved actions: Agents, Factory and Settings

Five tabs are now one page each: Agents > Live, Agents > Team, Factory > Spend & quota,
Factory > Health and Settings > Policies. Their pills are gone. Every old address still works: it
opens the page at that section, or opens that role's drawer.

Every button and control the removed screens had is listed here with its new place.
`tests/test_agents_browser.mjs` clicks many of them. Control, PR cost, review routing and the
supervisor toggle are clicked in their own `tests/test_*_browser.mjs`.

## Control and Sessions (were two pills under Agents > Live)

| Action | New place |
|---|---|
| Busy target and daily cap steppers, Fill now, Pause or resume all | Live, top section |
| Thread filters, search, show idle and ended threads | Live, top section |
| Stop, Relaunch (account picker, confirm, cancel), Steer (preset texts, send), Autopilot per thread | Live, top section |
| Fill queue: move up, move down, skip, send one | Live, top section |
| Copy fix command, Retry, Action levels banner link | Live, top section |
| Failure chips, "Failed only", model success rate filter, Clear | Live, "Sessions" |
| Message a session, Ask, Open in T3 | Live, "Sessions" rows |

## Org chart and Timeline 24 h (were two pills under Agents > Team)

| Action | New place |
|---|---|
| New here? Explain, the count filters, Retry | Team, "Org chart" |
| Click a role card: what it does, jobs, skills, failure rate, last actions | Same drawer. Supervisor, Product manager, Growth and Support sweep open their role drawer, where the same text is under "About this role" |
| "Show on timeline" | Same button; it scrolls to "Timeline" |
| Timeline filters (All, Asked you, Findings, Failures) and dots | Team, "Timeline" |

## Supervisor (was a pill)

| Action | New place |
|---|---|
| Live toggle, expand a card, open a thread in T3 | Team > Supervisor drawer |

## Product manager (was the PM "run" and "rules" pills)

| Action | New place |
|---|---|
| Run now, Retry, the memo's buttons (keep, iterate, roll back, approve an order, send an agent, snooze, undo), "See ..." links, "what may it do?" and the rule switches | Team > Product manager drawer |
| Talk box: write and send (Enter or Send), suggestion chips | Ask panel with the "Factory PM" chip. "Talk to the PM" in the drawer opens it; "/" or Ctrl+K opens it too while the drawer is open |
| Morning-run note: show or hide commands, "see Today" | Panel thread. "see Today" closes the panel and goes to the drawer's memo |
| Suggested actions: Undo (confirm, cancel), Unstick (preview, send, cancel), Open an Inbox item, Open a roadmap draft | Under the PM's reply in the panel, same buttons and same confirm step |
| Details, copy, Retry, Restart, open the thread, jump to new messages, expand to full screen | Panel talk box |
| "Product manager rules" box (Open Action levels, Back to PM) | Removed. It only linked to Action levels, which is the first section of Settings > Policies |

## Growth today and runs (were two pills)

| Action | New place |
|---|---|
| Refresh, Retry, idea buttons (why, edit, save, pin, snooze, reject, ask, start, stop, verdict, undo, autonomy) | Team > Growth drawer, "Today" |
| Run list and log | Team > Growth drawer, "Runs" |

## Support outputs: content, FAQ, battle cards, help gaps (were four pills)

| Action | New place |
|---|---|
| Switch kind, filter by state, Refresh, Retry | Team > Support sweep drawer |
| Approve, Edit, Save, Cancel, Discard | Same cards in the drawer |

## Spend & quota (eight pills)

| Action | New place |
|---|---|
| 24 h, 7 d, 30 d (was repeated on three pills) | One switch at the top of the page, "By PR and issue" included |
| By PR & issue's own 24 h, 7 d, 30 d switch | Removed. The switch at the top drives it |
| "Switch to 30 d window" on an empty PR list | Same button; it moves the top switch |
| Token source warning or error (was repeated per pill) | Once, under the switch |
| Budgets: Change, Save, Clear, Cancel | Section "Spend", first |
| Quota: Refresh now, Try again, provider filter, account rows | Section "Quota" |
| Quota hand entry: state, percent left, back on, Save, Cancel, "Use the reading" | Section "Quota", under the account's row |
| Dispatcher read | Section under Quota. Warnings that apply to both print once, in Quota |
| Dispatcher read: "Needs a Claude model", "Has private code", "Why not the others" | Same section |
| By day, By agent (show unpriced rows), Token sources | Their own sections |
| By PR & issue and Cost per PR: filters, sort, open a PR's cost drawer, retry the scan | Section "By PR and issue" |

## Health (four pills)

| Action | New place |
|---|---|
| Support digest row, job tables, link to the supervisor | Section "Jobs" |
| Monitor groups (open, close), inbox alerts and their links | Section "Uptime" |
| Infra and Incidents: Open project, See the prototype, Where did it go? | Their marked sections at the bottom |

## Policies (seven pills)

| Action | New place |
|---|---|
| Action levels: scope, filters, level switches, caps, reset, apply or dismiss an upgrade, undo | Section "Action levels", first |
| Review routing: lens toggles, models, max rounds, PR filter, overrides | Section "Review routing", second |
| Intake rules: Auto-promote switch, Rules list | Section "Intake rules", list always open. The same switch stays on the Intake board |
| Release comms rules, product selector, retry | Section "Release comms rules" |
| The "6. Rules" tab on the Pipeline > Launch comms screens | Same tab; it now lands on this section. Back, or Pipeline > Launch, returns to the comms screens |
| Growth steering: weights, focus product, standing rules (on, off, remove, add) | Section "Growth steering" |
