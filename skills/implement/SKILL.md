---
name: implement
description: "Use to turn one spec issue into a merged-ready PR with the `factory implement` pipeline: a decompose agent splits the spec into tickets, builder agents build them on an integration branch, a reviewer runs the review loop and the spec check, and the owner merges. Triggers: 'implement this spec', 'split the spec into tickets', 'build spec #N', an implementation stuck at decompose-failed, a merge conflict ask from `implement`, a builder that never returns."
---

# implement: from a spec issue to one PR the owner merges

Use it for a spec issue with a `## What` per part that agents can build in parallel. A small fix or one
ticket of work does not need it: use the fix lane or a single builder.

Every agent the pipeline launches or messages (decompose agent, builders, send-backs, reviewer) goes
through the owner's `send-agent` level, and opening the PR goes through the `open-pr` level
(`factory levels list --project <id>`). At `ask`, the step files one owner item and waits; after
**Approve**, the next `advance` (or `retry`) runs it. At `off`, nothing launches. Run
`factory implement <command> --help` before guessing a flag; add `--json` when you parse the output.

## The commands, in order

1. `factory implement start OWNER/REPO#SPEC --project <id>`: checks the spec issue, writes record
   `i<n>` and launches the decompose agent.
2. Wait for the decompose agent. It writes the tickets JSON and runs
   `factory implement decompose-record i<n> --file <path>` itself. `factory implement show i<n>`
   shows the stage and the ticket list.
3. The owner checks the tickets in `show i<n>` (titles, `## What`, `## Done when`, dependencies).
   Nothing is filed before that.
4. `factory implement file i<n>` (`--dry-run` first prints each `gh` call): one issue per ticket,
   the integration branch `factory/impl/i<n>` and a comment on the spec issue.
5. `factory implement advance i<n>`, or let the cron line run `advance --all` every 10 minutes. Each
   run merges built tickets, launches builders for ready tickets (at most `implement.max_builders`,
   default 3), then opens the PR and follows its review. Builders return their work with
   `factory implement result i<n> <pos> --patch <file> --result <RESULT.md> --model <model>`. The reviewer records
   its `/prd-verify` verdict with
   `factory implement spec-check i<n> --verdict pass|fail --sha <PR head SHA> --note "<one line>"`.
   A repo listed in `implement.isolated` (a JSON list, empty by default: `factory config set implement.isolated
   '["owner/repo"]' --json`) gets no builder session: each ticket becomes a fix-lane spool task (`kind: implement`)
   that the fix agent builds in its sandbox, and only the gate's verdict in `<spool>/out/implement/` brings its
   patch back. A refused or silent build (6 h, a failed one included) is an invalid patch and goes back as a new spool task.
6. The owner merges the PR on GitHub. The pipeline never merges it: when the review is clean and the
   spec check passed on the current head, it files a merge ask for the owner.

`factory implement list` shows every record. `factory implement plan-sync i<n>` counts the tickets as
units of the phase `Tickets i<n>` of the build project; `advance` already does it on each run.
`factory implement merge i<n> <pos>` merges one built ticket by hand, the same way `advance` does.

## The stages

| Stage | Means | Next |
|---|---|---|
| `decompose` | the decompose agent is splitting the spec | wait for it |
| `decompose-failed` | the launch failed or the JSON was refused | see below |
| `decomposed` | tickets stored, nothing on GitHub yet | owner checks, then `file` |
| `filed` | issues and integration branch exist | `advance` |
| `building` | builders run; built tickets merge onto the integration branch | `advance` (cron) |
| `reviewing` | all tickets merged, PR open, reviewer and spec check on its head | `advance` (cron) |
|  | (all tickets merged but still `building`: the `open-pr` level blocked or opening the PR failed; `show` says why) | `advance` (cron) |
| `done` | review clean and spec check passed on this head, merge ask filed | owner merges |

A ticket goes `waiting`, `building`, `built`, `merged`, or `conflict` / `invalid` when its patch did
not apply (see below). A ticket starts when all its `depends_on`
are merged. Each merge runs in a fresh temporary clone of the integration branch, deleted afterwards.
The cron skips `done` records. After a new push to a `done` PR, run `factory implement advance i<n>`
by hand: it sends the record back to `reviewing`, closes the old merge ask and relaunches the reviewer once the previous reviewer run has ended (through
the launch level).

## When it goes wrong

**`decompose-failed`.** `factory implement show i<n>` prints the one-line error (a refused field, or
`launch failed: ...`). If the decompose agent is still running, it fixes the file and reruns
`decompose-record`. If it ended, run `factory implement retry i<n>`: it relaunches the agent with the
error in its brief.

**A conflict or invalid patch that reached the owner.** The first conflict or invalid patch on a ticket
goes back to its builder for a new patch. The second files an owner item ("Resolve the merge
conflict of i<n> t<pos>" or "Fix the invalid patch ..."). To fix it by hand: fetch
`factory/impl/i<n>`, rebase the ticket's branch on it, make the patch with
`git format-patch origin/factory/impl/i<n> --stdout > <file>`, then return it with
`factory implement result i<n> <pos> --patch <file> --result <RESULT.md> --model <your model id>`, adding `--attempt <token>` when
the ticket had a fresh builder (the token is `fresh_attempt` in `factory --json implement show i<n>`). The next `advance` merges it.
The item's "Drop the ticket" answer has no command behind it, and no command stops an implementation:
returning a patch is the only way forward. Until then the cron keeps checking the record.

**A stuck builder.** A ticket stays `building` until its builder runs `result`; `advance` does not
time it out, and each stuck ticket holds one of the builder slots. Read the run id with
`factory --json implement show i<n>` and look at that run. If it is alive, message it to finish and
run `result`. If it died, build the ticket yourself from the issue on a branch of `factory/impl/i<n>`
and return it with `factory implement result i<n> <pos> ... --model <your model id>` (with `--attempt <fresh_attempt>` if the JSON lists one).

**A stalled review.** When the reviewer run ends on the PR head without a clean review and a passing
spec check, or the spec check fails, the pipeline files one owner item per head ("Review of PR #N
stalled"). A push to the PR relaunches the reviewer on the new head once the previous reviewer
run has ended: one reviewer per PR at a time.
