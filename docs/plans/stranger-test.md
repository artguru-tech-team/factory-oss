# Stranger test

Goal: a person with an empty home directory installs the factory from this repo, runs
`factory feature "<idea>" --repo owner/name`, validates a prototype, gets a reviewed PR and
publishes a GitHub Release note on their fork, without any of the original instance's config.
The places where that run still needed the original instance's config are the v1 backlog
(last section).

## Units

| Unit | What | PR |
|---|---|---|
| U1 | `Runner` seam (`launch`, `status`, `send`) with a T3 backend, no behavior change | |
| U2 | `claude -p` backend: headless sessions, status from the exit code and the transcript | |
| U3 | `factory feature` and `factory feature advance`: a record per feature, 7 stages, owner gates as asks | |
| U4 | The repo's plugin carries the 5 factory agents, the merge gate hook and the two policies; version bump | |
| U5 | The ds-kit plan reader lives in its own module, off unless `kit.repo` is set | |
| U6 | Features strip on Home cards and a Features section on the project page | |
| U7 | A Features tab for the product manager; open feature gates listed with the other owner questions | |
| U8 | Stranger box: a new Unix user, install from the repo, a fork as the target | |
| U9 | One feature end to end as that user; gap list | |

## T3 call sites

T3 is read in 18 modules. Only `t3.connect()` and the functions that take its connection need
T3 installed; `t3.ts`, `t3.role_of`, `t3.handles` and `t3.handles_for` are plain helpers.

### Runner: launch, status and send for features

These go through `factory/runner.py`, so a stranger without T3 can pick the `claude` backend
(`factory config set runner.backend claude`).

| Call site | What it does | Runner method |
|---|---|---|
| `autopilot.py` `_apply` | sends a timer or PR-event nudge to the project's session | `send` |
| `cli.py` `autopilot set --ask` | sends the "what is your goal" message | `send` |
| `feature.py` (U3) | launches the agent for the next stage and reads its state | `launch`, `status`, `send` |
| `relay.py` outbox and webhook | the T3 backend's transport for `send` and `launch` | (inside the T3 backend) |

### T3-only: shown empty, or "T3 not installed", without T3

| Module | T3 reads |
|---|---|
| `build.py` | `agents`, `thread_attribution_map`, `success_rates`, `thread_handles` (Agents section) |
| `serve.py` | `agents` rows, `thread_exists`, `thread_messages` (session drawer), `relay.is_thread_live` |
| `assign.py` | dispatcher liveness (`relay.is_thread_live`): the page's "assign an agent" flow |
| `chatscan.py` | `load_threads`, `thread_product`, `thread_project` (chat-only questions) |
| `supervisor.py` | `load_threads`, `thread_ancestors`, `last_failure`, `failure_reason` (agent watch, relaunch) |
| `pm.py` | `load_threads`, `last_failure`, `failure_reason` (relaunch of PM agents) |
| `relay.py` | `load_threads`, `thread_user_messages` (delivery confirmation) |
| `tokens.py` | `thread_attribution_map` (token attribution) |
| `sources.py` | `agents`, `db_path` (`factory doctor`) |
| `skills.py` | `load_threads`, `handles_for` (skill usage per agent) |
| `roadmap.py` | `agents` (who works on a row) |
| `cli.py` | `whoami`, `agents` |
| `office.py`, `office_public.py`, `quota.py` | `t3.ts` only, or the T3 quota cache file (works without T3) |

Messages that lanes other than features send through `relay.enqueue_message` (release, comms,
fixlane, PM, supervisor, the dispatcher) stay on the relay: they are T3-only in v1.

Re-estimate after the list: U1 is the 3 call sites above plus `t3.thread_status`, about half a
day of agent time, as planned.

## Result (U9) and the v1 backlog

The run: an empty `HOME` under `env -i` (no agent or factory config), the factory installed from a clone as the
README says, the plugin installed from that clone, `runner.backend claude`, and only a GitHub login and a Claude
login passed as environment variables. Target: a fork of a small public library. One feature went idea →
prototype → validated → built → reviewed → merged → released (a GitHub Release on the fork) in 21 minutes, with
the owner's two gates answered through the stranger's own `factory serve`.

Every place the run needed something the original instance has, or failed for a stranger. This is the v1 backlog.

| # | Gap | Where |
|---|---|---|
| 1 | Every command refuses to run without `FACTORY_HOME`: the guard treats any checkout other than one fixed live path as a development checkout. A stranger's only checkout is their install. | `store.py` guard; README Install |
| 2 | README opening and Install describe T3 Code as the agent registry; running without T3 (`runner.backend claude`) appears only in the config table. | README |
| 3 | `factory doctor` fails on the T3 database and usage cache for a user without T3; it should say "not installed". | `sources.py` doctor checks |
| 4 | `factory feature` needs a product, a project and a phase with units first; the README does not list these steps for the feature flow. | README, `feature.create` |
| 5 | `runner.backend` defaults to `t3`; a stranger must know to set `claude`. | `runner.get` default |
| 6 | A `claude -p` run that is not logged in fails with only "prototyper run failed"; the result text is in the transcript but not in the feature's message. | `runner.status`, `feature._fail` messages |
| 7 | The merge gate hook needs `FACTORY_HOME` in Claude Code's environment, else every merge is refused. | plugin hook, README Install |
| 8 | No `factory feature cancel`: a feature started on a wrong idea can only fail. | `feature.py`, CLI |
| 9 | Nothing advances features for a stranger: no autopilot entry or cron line is set up by the install. | README, `autopilot` |
| 10 | Validating a prototype answers "delivered: false, not in T3": the verdict relay only knows T3 threads, so a `claude -p` agent never hears it (advance still picks it up). | `relay.py`, `serve.save_proto` |
| 11 | A run with some refused tool calls read as failed although the builder had opened its PR. Fixed in this unit's follow-up PR (outcome decides; runs may read the factory home). | `runner.py`, `feature._advance_built` |
| 12 | The headless reviewer ran one pass (tests and a smoke script): no simplifier and no multi-lens reviewer agents, so the review loop the policy describes is not what runs. | review brief, `factory-reviewer` agent |
| 13 | The default `runner.claude.args` allow list is too narrow for builders and reviewers: 14 tool calls refused in one review (`grep`, `cd`, `sed`, file reads). | `runner.DEFAULT_CLAUDE_ARGS` |
| 14 | The release title is the idea cut at 60 characters, mid-word; it should be the PR title. | `feature._publish_release` |
| 15 | The stranger needs a Unix user, a GitHub token scoped to the fork and a Claude login; none can be created by an agent, and none is described as a setup step. | README |
