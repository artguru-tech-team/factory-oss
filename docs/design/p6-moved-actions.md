# Moved actions: lifecycle, sprint board and PR views

These views are removed. Every button and control they had is listed here with its new place.
`tests/test_pipeline_browser.mjs` clicks the moved ones.

"Flow" means Pipeline > Flow. The Flow drawers are Idea, Prototypes and Slipped. They open from the
"Idea" column header, the "Prototype" column header and the "Slipped" button above the table.

## Sprint board (was Pipeline > Flow > Sprint)

| Action | New place |
|---|---|
| Open a project (drawer with previous and next) | Flow row, then "Open the project". Pipeline > Projects > Burn-up cards open the same drawer. |
| "waiting on you: open in Inbox" | Flow row drawer, "Answer in Today" |
| Parked (N) list, open a parked project | Pipeline > Projects > Burn-up, "Parked (N)" under the cards |
| Columns by stage, units, due date, forecast, PR state | Flow row (stage cells and wait time). The project card and drawer keep units, due date and forecast. |
| Shipped this week | Today > "Shipped this week", and the closed toggle on the project cards |

## Lifecycle: stages (was Pipeline > Flow > Stages)

| Action | New place |
|---|---|
| Unstick | Flow row drawer, "Unstick". Not offered at the Prototype stage, where the drawer offers "Validate" for the waiting version (a row with no project offers neither: validate it in the Prototypes drawer), or when a feature record puts the row in another stage than the last PM run |
| Undo an unstick | Flow row drawer, "Undo unstick" |
| Send agent (preview, Send, Cancel) | Flow row drawer, same panel |
| "asked you" link | Flow row drawer, "Answer in Today" |
| Run now | Top of the Idea and Slipped drawers |

## Lifecycle: features (was Pipeline > Flow > Features)

| Action | New place |
|---|---|
| Validate | Flow row drawer, and the project drawer's Features box |
| Send back with a note, Cancel | Project drawer, Features box |
| Open prototype | Project drawer, Features box |
| Merge, Not now | Project drawer, Features box |
| Retry a failed stage | Project drawer, Features box |
| Project link on a feature | Flow row drawer, "Open the project" |

## Lifecycle: sweep (was Pipeline > Flow > Sweep)

| Action | New place |
|---|---|
| Filter tiles | Flow, Slipped drawer |
| Close, Keep open, Nudge agent, Snooze, Open prototype, Mark built, Undo | Flow, Slipped drawer |
| Close all finished | Flow, Slipped drawer |
| Send agent (preview, Send, Cancel) | Flow, Slipped drawer |
| Merged but not in production list | Flow, Slipped drawer |
| Run now | Flow, Slipped drawer |
| A finding about one project | Also a tag on that project's Flow row; the tag opens the Slipped drawer |

## Signals (was Pipeline > Flow > Signals)

| Action | New place |
|---|---|
| OK, Ignore, Undo | Flow, Idea drawer |
| Queue prototype | Flow, Idea drawer |
| Run now | Flow, Idea drawer |
| Restore an ignored or accepted signal | Flow, Idea drawer, "Restore" |

## Fit check (was Pipeline > Flow > Fit check)

| Action | New place |
|---|---|
| Open the check | "Fit check" button on each Flow row in the Idea column opens the Fit check drawer (every pair of the selected product) |
| Ask agent to reconcile | Flow, Idea drawer |
| Not a conflict, Restore dismissed | Flow, Idea drawer |
| Inbox link, feature links | Flow, Idea drawer |

## Prototypes (was Pipeline > Flow > Prototypes)

| Action | New place |
|---|---|
| Status filter, search, Clear filters | Flow, Prototypes drawer |
| Show older versions, version history | Flow, Prototypes drawer |
| Open a prototype's detail drawer, Open prototype | Flow, Prototypes drawer |
| Validate, Send back with a note | Flow, Prototypes drawer, then the detail drawer |
| Built prototypes, and prototypes with no project | Flow, Prototypes drawer: the "Built" filter; a prototype with no project shows a dash |

## Priority (was Pipeline > Projects > Priority)

| Action | New place |
|---|---|
| Now, Next, Later as columns | Pipeline > Projects > Roadmap lanes |
| Approve, Reject, Undo, Approve whole order | Pipeline > Projects > Roadmap, "Proposed Now order" |
| Run now | Pipeline > Projects > Roadmap, "Proposed Now order" |

## PR pipeline (was Pipeline > Flow > PRs)

| Action | New place |
|---|---|
| Product chips | Pipeline > Launch & grow > Release plans |
| Stage panels (open, develop, release, production) | Release plans. The "open" panel now lists that product's open PRs. |
| Release train PR chips, dependency-bots chip, Retry | Release plans |

## Open PRs (was Pipeline > Flow > Open PRs)

| Action | New place |
|---|---|
| Product chips, collapse a group | Flow, "Other PRs" drawer under the table |
| PR panel: OK to merge, Merge first, Hold, Unhold, Send agent, Close, Retarget, Open on GitHub | Flow, "Other PRs", and the "Pull requests" buttons in a Flow row drawer |
| Keys J, K, Enter, Esc | Flow with "Other PRs" open |
| Retry after a read error | Flow, "Other PRs" |
