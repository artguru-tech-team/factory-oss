# GTM Factory: data model and API contract

Backend: Python stdlib + SQLite (`state/gtm.db`), `gtm/db.py` (schema + queries), `gtm/server.py` (HTTP), `gtm/cli.py` (agents).
Frontend: `gtm/web/` (no build step: `index.html`, `styles.css`, `app.js` + modules, vendored Preact + htm in `gtm/web/vendor/`). Served at `/` and `/static/<path>` (maps to `gtm/web/<path>`).

All times are ISO 8601 with offset. All ids are integers; `key` is the human id.

## Entities

### product
`{id:"acme", name:"Acme", status:"active"|"parked", url, prefix:"ACM", color:"#…", createdAt}`

### project (an initiative: experiment, campaign or ongoing channel)
```
{id, key:"ACM-P1", productId, name, kind:"experiment"|"campaign"|"ongoing",
 status:"idea"|"planned"|"active"|"paused"|"done"|"killed",
 health:"on_track"|"at_risk"|"off_track"|null, channel, hypothesis, description,
 metric, unit, baseline:number|null, target:number|null,
 startDate, dueDate, decision, legacyId:"E1",
 latest:{date,value}|null,            // last metric point
 taskCounts:{total, done},
 createdAt, updatedAt}
```

### task (kanban card)
```
{id, key:"ACM-12", productId, projectId|null, title, description,
 status:"backlog"|"todo"|"in_progress"|"review"|"owner"|"done"|"canceled",
 assignee:"agent"|"owner", agent:"builder"|…|"", priority:0|1|2|3|4,  // 0 none, 1 urgent, 2 high, 3 medium, 4 low
 dueDate|null, labels:[…], sort:number, link,
 commentCount, createdBy, createdAt, updatedAt, completedAt|null}
```
Board columns, in order, with their meaning:
| status | Column | Meaning |
|---|---|---|
| backlog | Ideas | pitched or parked ideas |
| todo | To do | approved, not started |
| in_progress | In progress | an agent is on it |
| review | Review | agent output waiting for the owner's approval |
| owner | Your move | human-only task for the owner (post, reply, call) |
| done | Done | shipped |
| canceled | (hidden by default) | |

### decision (inbox question)
```
{id, key:"D-001", productId|"all", projectId|null, taskId|null, title, body(md),
 options:[{key,label}], reco, why, effort, impact,
 status:"open"|"answered"|"resolved"|"expired",
 answer:{choice,note,at}|null, resolution, resolvedAt,
 createdBy, createdAt, expiresOn}
```

### report (brief)
`{id, productId|"all", kind:"daily"|"weekly"|"research", title, body(md), createdAt, readAt|null}`

### comment
`{id, entityType:"task"|"project"|"decision", entityId, author:"owner"|"<agent name>", body, createdAt}`

### metric point
`{id, projectId, date:"YYYY-MM-DD", value:number, note, source, createdAt}`

### activity
`{id, productId, entityType, entityId, entityKey, actor, action, text, createdAt}`

### run (an agent job run)
`{id, job:"daily"|"work"|"weekly"|"watch", status:"running"|"ok"|"failed", startedAt, finishedAt, summary, agent, step, stepAt, thread, threadUrl, threadState, task, reply, actor, model}`. `model` = the Claude model the run's thread used (gtm/t3.py `models`: work and weekly on Opus, the rest on Sonnet; the owner's `schedule set --model` overrides). `agent` = the lead agent (`--by` on `run start`, or the last step's agent); `step` = what it's doing now. `thread`/`threadUrl` = the T3 thread the run happens in; `threadState` its T3 status; `task` = the ticket key for a single-ticket run; `reply` = the agent's final message, copied from T3 when the thread ends.

### team member (fixed roster: scout, strategist, builder, analyst, reporter)
`{id, name, role, color, does, jobs:[job], working, step, runId, lastActiveAt, lastAction, actionsThisWeek, openTasks}`. Tasks name one with `agent` (empty = any agent).

### step (live progress line)
`{id, runId, agent, text, entityKey, createdAt}`

### learning (memory; agents read it at the start of every run)
`{id, productId|"all", kind:"pref"|"win"|"flop"|"fact", text, source, author, createdAt}`

### message (Chat)
`{id, author:"owner"|<agent id>, body, createdAt}`. Waiting for a reply = owner messages after the last agent message.

### alert (the Analyst's watch list)
`{id, productId, metric, kind:"jump"|"drop"|"first"|"source"|"goal", text, status:"open"|"done"|"dismissed", note, handledBy, createdAt, handledAt}`. Raised by the morning scan (last 7 full days vs the 7 before); at most one per product and kind per week.

## HTTP API

Guards: Host must be local. Every non-GET needs `Content-Type: application/json` and header `X-GTM: 1`; `Origin`, if present, must be local.
Errors: `{error:"one line"}` with 400 (bad input), 404, 409 (state conflict).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/budget` | | the `budget` object of `/api/bootstrap` (gtm/budget.py) |
| GET | `/api/bootstrap` | | `{products, projects, tasks, decisions, reports, runs, counts:{inbox, decisions, reviews, ownerTasks, unreadReports}, now}`. `decisions` = open + answered + resolved/expired from the last 30 days. `reports` = last 30, with body. `runs` = last 30. Tasks exclude `canceled` older than 30 days. |
| GET | `/api/activity?limit=100&entityType=task&entityId=12&productId=acme` | | `[activity]` newest first |
| GET | `/api/comments?entityType=task&entityId=12` | | `[comment]` oldest first |
| GET | `/api/projects/:id/metrics` | | `[metric point]` oldest first |
| POST | `/api/tasks` | `{productId, title, projectId?, description?, status?="backlog", assignee?="agent", priority?=0, dueDate?}` | task |
| PATCH | `/api/tasks/:id` | any of `{title, description, status, assignee, priority, projectId, dueDate, sort, labels}` | task |
| POST | `/api/tasks/:id/review` | `{action:"approve"|"changes", note?}` (note required for changes) | task. Approve → status `todo`, assignee agent, label `approved`, comment "Approved". Changes → status `todo`, comment with the note. |
| POST | `/api/tasks/:id/complete` | `{note?, link?}` | task (owner marks a "Your move" task done) |
| POST | `/api/comments` | `{entityType, entityId, body}` | comment (author owner) |
| POST | `/api/decisions/:id/answer` | `{choice, note?}` | decision ("no"/"skip" resolve immediately) |
| POST | `/api/decisions/:id/stop` | `{note?}` | stops a self-started decision (`auto: true`): cancels its open tasks (label = the decision key), resolves it, and leaves an owner comment asking the agents to undo what went live |
| POST | `/api/reports/:id/read` | `{}` | report |
| POST | `/api/projects` | `{productId, name, kind?, status?, channel?, hypothesis?, metric?, unit?, baseline?, target?, dueDate?}` | project |
| PATCH | `/api/projects/:id` | any project field | project |
| PATCH | `/api/products/:id` | any of `{name, status, stage, tagline, description, url, repo, color, goal*, pricing, budgetMonthly, currency, icp, links, notes, review, hideNumbers}` | product |
| GET | `/api/products/setup` | | `{id: {steps[], done, total, ready, files, kickoff, counts}}` |
| POST | `/api/products` | `{name, url?, repo?, tagline?, goalMetric?, goalTarget?, research?}` | `{product, files, kickoff}` |
| POST | `/api/products/:id/kickoff` | | research task (reuses an open one) |
| POST | `/api/products/:id/park` · `/activate` | | product |
| POST | `/api/products/:id/remove` | | `{removed}`; 409 once it has work (park instead) |
| GET | `/api/channels/available` | | `{accounts[{via, platform, account, externalId, name, handle, linkedTo[]}], errors, buffer}` (no tokens) |
| POST | `/api/channels` | `{productId, platform, name, via, account, externalId, handle}` | channel |
| POST | `/api/channels/:id/remove` | | `{removed}` |
| POST | `/api/channels/connect` | `{platform: instagram\|facebook}` | `{url}` Composio sign-in link |
| GET | `/api/connections[?refresh=1]` | | `{composio, toolkits[{id, label, state: connected|broken|missing, accounts[], picked}], buffer}` (cached 2 min) |
| POST | `/api/connections/:toolkit/connect` · `/test` · `/use` | `{}` · `{account}` · `{account}` | `{url}` sign-in link · `{ok, text}` read-only test · status |
| GET | `/api/reddit` | | `{config, items[], perProduct, toReview, queued, postedToday}` |
| POST | `/api/reddit/products/:id` | `{on?, subreddits?, keywords?, brief?, target?}` | config |
| POST | `/api/reddit/settings` | `{username?, perDay?, gapMinutes?, enabled?}` | config |
| POST | `/api/reddit/run` · `/refresh` | | starts a reddit run · re-reads scores |
| POST | `/api/reddit/items/:key/approve` | `{note?}` | posts now (or queues within limits): `{ok\|queued, item}` |
| POST | `/api/reddit/items/:key/skip` · `/edit` · `/manual` | `{note}` · `{title?, body?}` · `{url}` | item |
| GET | `/api/crm` | | `{config, leads[], perProduct, stages, kinds, due, toReview}` |
| GET | `/api/crm/leads/:key` | | lead with `person`, `touches[]` |
| POST | `/api/crm/products/:id` | `{on?, target?, kinds?, brief?}` | config |
| POST | `/api/crm/run` | | starts a prospects run |
| POST | `/api/crm/leads/:key/move` | `{action: approve\|skip\|sent\|replied\|meeting\|won\|lost\|reopen, note?, due?}` | lead |
| POST | `/api/crm/leads/:key/note` · `/message` · `/edit` | `{body}` · `{message}` · `{kind?, fit?, nextStep?, nextDue?}` | lead |
| GET | `/api/learnings?productId=P` | | `[learning]` newest first (P's plus `all`) |
| POST | `/api/learnings` | `{productId?="all", kind?="pref", text}` | learning (author owner) |
| POST | `/api/learnings/:id/remove` | `{}` | `{ok}` |
| POST | `/api/chat` | `{body}` | message (author owner); wakes an agent |
| POST | `/api/runs/trigger` | `{job?="work"}` | `{ok, job, run, via:"t3"\|"webhook"}` |
| POST | `/api/tasks/:id/run` | `{}` | `{ok, task, run}`: runs that one ticket in its own T3 thread (moves it to In progress). 409 if it's the owner's, done, in Review, already running, or 3 tickets are already running. |
| POST | `/api/alerts/:id/dismiss` | `{note?}` | alert |
| POST | `/api/schedule` | `{enabled?, wake_on_reply?, autopilot?, chain?, email?}` (booleans), `work_times?` (["HH:MM"]), `max_work_runs?` (0–20), `active_hours?` (["HH:MM","HH:MM"]) | schedule config (`email` switches the reminder emails) |
| POST | `/api/control/pause` | `{minutes?, until?, note?}` | pause every agent (no `minutes`/`until`: until resumed); returns the control state |
| POST | `/api/control/resume` | `{}` | lift the pause |
| POST | `/api/control/agent` | `{agent, on, minutes?, until?}` | switch one agent off or back on |
| POST | `/api/runs/:id/stop` | `{}` | stop a running run (marked "Stopped by you"; its ticket goes back to To do) |

Decisions carry `auto` (the agents started it on their own recommendation: `gtm ask --auto`, born `answered`) and `stoppedAt`.

**Posts** (gtm/posts.py): `GET /api/posts` → `{config, channels, posts, feedback, buffer}`. Writes: `POST /api/posts/:id/score {score 1–10, feedback}`, `/schedule {at?}`, `/unschedule`, `/reject`, `/publish`, `/caption {caption}`; `POST /api/posts/products/:pid {on?, switch?}` (rotation, post switch); `POST /api/posts/settings {enabled?, perRun?, everyHours?}`; `POST /api/posts/run` (start a posts run now); `POST /api/channels/:id {enabled}`. Media: `GET /media/posts/<KEY>/<file>`. Bootstrap adds `postsToScore`.

`/api/bootstrap` also returns `focus` (the owner's list ranked by gtm/flow.py: `[{uid, key, why, unblocks, waitsOn, min, urgent}]`, first = start here; `urgent` = something is down, ranked first), `parked` (To do tasks nobody can move yet, by task id: `{on: [open keys], until: due date}`; the board shows them in a folded **Waiting** column, which is a view and not a status), `budget` (the Claude budget, gtm/budget.py: `{agentsWeek, ownerWeek, agentsToday, ownerToday, ownerLastHour, paceNow, agentsShare, ownerBusy, byJob, weekStart, weekReset, weekResetAt, scannedAt, ready, enabled, limit: {kind, until} | null, hold, postScoresByModel}`; dollars are plan usage priced as API dollars; `limit` = Claude said a limit is reached, every start waits until `until`; `hold` = why scheduled runs wait now, or null), `ideas` (ready ideas per product, 5 wanted), `health` (`{checkedAt, checked, down: [{url, problem, since, task}]}` from gtm/health.py), `backup` (last database copy), `notes` (activity rows: `down`, `auto`, `stopped`), `plan` (forecast per autopilot slot), `reverts` and `outages` (activity rows), `runVia` ("t3", "webhook" or null), `team`, `steps` (last 60), `messages` (last 80), `alerts` (last 30), `learningsCount`, and `schedule: {enabled, wake, daily, weekly, watch, workEvery, active, pendingWake, workTimes, autopilot, lastSlot}`, and `email: {enabled, to (masked), times, last}`.

**Wake on reply:** a successful comment, decision answer, review, "Mark done", chat message, or a task created in / moved to `todo` for the agents makes the scheduler start a work run about 20 s later (debounced; it waits for a running run to finish, and skips if a run already started after the reply).

Inbox / **To do** (what the owner must handle) = open decisions + tasks in `review` + tasks in `owner`. Briefs are reading, not a to-do (they're on Progress).

## Agent side (CLI)
`gtm queue` lists what agents must act on: chat messages waiting for a reply, answered decisions, tasks in `todo` assigned to the agent, and tasks/projects with owner comments newer than the last agent comment.

## Runs in T3
MonkeyGTM starts every run with the `t3` CLI (`t3 thread start <repo> - --title "MonkeyGTM · …"`), in the repo folder (no worktree), and records the run at once with its thread id. Inside the thread, `gtm run start` reads `T3CODE_THREAD_ID` and returns that run. The scheduler follows open threads once a minute (`t3 thread show`): it stores the thread link and state and, when the thread ends, the agent's final reply; a run still marked running is closed (ok if the thread completed, failed otherwise). The agent settles its own thread, its subagents' threads and older finished MonkeyGTM threads before it ends. Without the `t3` CLI, runs fall back to the webhook task.

## Autopilot and reminder emails
- `state/schedule.json`: `chain: true` starts the next work run right after one that left doable work behind (not after a run that changed nothing), up to `max_work_runs` (6) a day. Tasks that are blocked (`## Blocked by` with an open key, or label `blocked`), `waiting` or `scheduled` never count as work.
- `products/<p>/health.json`: `[{url, contains?}]` pages the production check fetches every 4 hours inside the active hours; a failure (3 tries) becomes a priority-1 `Fix:` task, a repeat failure one email. State: `state/health.json`.
- Database copies: `~/GTMonkey-backups/gtm-YYYY-MM-DD.db` (or `GTM_BACKUP_DIR`), one a day, 14 kept.
- `state/schedule.json`: `work_times` (default 11:00, 15:00, 19:00) start a work run each; `autopilot: true` lets agents ship L3a work themselves (CLAUDE.md "Ship it yourself"). Ideas (`backlog`) count as work for these runs.
- `gtm/notify.py` + `state/notify.json`: at `times` (default 09:30, 19:45) the scheduler emails the owner the To do list (only when it isn't empty), from the agents' Gmail through Composio, to the fixed address in the config. Agents can send one urgent line with `gtm notify send` (max 3 a day).
- **The Chaser** (`gtm/chaser.py`, agent `chaser`, all code, no agent run): at `morning` (09:30) it picks the owner's few things for today from `flow.owner_items()` (yesterday's misses first, max `daily_max` 3 / `daily_minutes` 30, never an item that waits on something), then every `chase_every_hours` (3) while any is open sends one nudge (friendly → firm → last call, max `max_chases` 3), cheers once when all are done (streak +1), and at `evening` (20:00) sends the scorecard if some slipped (streak 0, they come back first tomorrow). Channels: `email` (the notify Gmail), `whatsapp` (CallMeBot, secrets `whatsapp-phone`, `whatsapp-callmebot-key`), `telegram` (secrets `telegram-bot-token`, `telegram-chat-id`). While it emails, it replaces the notify digest. Off with its agent switch or `chaser off`; `chaser quiet [--hours 24]` for a day off. Config `state/chaser.json`, memory `state/chaser-state.json`. Bootstrap field `chaser` (status: today's picks/done/open, streak, best, cleared, week). `POST /api/chaser` {enabled, channels, morning, evening, chase_every_hours, max_chases, daily_max, daily_minutes, quiet_hours, loud, test}.
- **Triage** (`gtm/triage.py`, job `triage`, side lane, `--by chaser`, gtm-triage skill): when owner tasks without the label `owner-checked` exist (live products), the scheduler starts a triage run at most every 3 h in active hours. Each task gets one verdict: `agent` (assignee agent, `--agent`, status todo, label `chaser-moved`, a `## How an agent does it (Chaser)` section, a comment), `unlock` (same, plus `## Blocked by` the small owner task, which gets `owner-checked`) or `owner` (label `owner-checked`, comment with the reason). Verdicts in `state/triage.json`. The Chaser only pushes owner tasks that are `owner-checked` or waited 24 h unchecked, and its morning message lists what was handed to agents. `chaser.status().triage` = {pending, movedThisWeek, keptThisWeek, recent}. `gtm composio search "<use case>"` wraps COMPOSIO_SEARCH_TOOLS (read-only).

## The owner's brakes (gtm/control.py, state/control.json)
`bootstrap.control` = `{paused, since, until, note, off: {agent: {since, until}}}`.
- **Pause:** no run starts (schedule, wake, Run buttons, `trigger`), scheduled posts and approved Reddit items wait, and `run step` refuses with `PAUSED` (it also ends the run as "Stopped by you: agents paused"). Sync, the scan, health checks, backups and emails keep going. An `until` lifts it by itself.
- **Agent off:** a job whose agents (`control.JOB_AGENTS`) are all off doesn't start; a shared run is told in its prompt to skip that agent, and `run step --by <agent>` refuses with `OFF`.
- **Stop a run:** the run is finished as "Stopped by you" (later `run finish` calls keep that), its ticket goes back to `todo`, and the next `run step` refuses with `STOPPED`.
T3's CLI can't interrupt a thread, so the brake lands at the agent's next `run step`.

## Safeguards (PC off, T3 closed, runs cut off)
- `scheduler._note_outage`: a gap of 20+ minutes between ticks is an outage; the runs and emails it skipped are logged (`action: outage`) and shown on Home (12 h) and Progress. Catch-up is one run, not one per slot.
- `notify.system_alert`: when a run can't start (T3 closed), one email per 6 hours.
- `t3._salvage`: a run whose T3 thread ends `interrupted`/`failed`/`cancelled` gets a priority-1 `todo` task for the builder: finish the half-done work and test production for anything it merged or deployed.

## Toolbox
`GET /api/toolbox[?refresh=1]` (cached 60 s, read-only): `{jobs, packs, skills, other, mcps, plugins, services, checkedAt, seoVersion}`. Each item: `{id, name, kind (job|skill|mcp|plugin|service|tool), desc, story, added, link, wiredIn: [docs that name it], usage: {count, last, refs: [{at, where, task, who, text}]}}`. Packs: `{id, name, source, added, story, rules, lead, members, used, wired, count}`. Stories come from `toolbox.json`; usage is every comment, run step, run summary, activity line and learning that names the item (jobs: their runs). No URLs or keys are returned.

Outreach (`#/outreach`) is a dashboard route only: it opens `#/crm` or `#/reddit` (the one with items waiting, else the last used).

## Review branch (per product)
Every product has `review: {on, branch, base, reviewer, note}` (default off, branch `monkeygtm`). `PATCH /api/products/:id` with `{"review": {...}}` merges the given keys. On: agents push code only to `branch`, merge their PRs there, and keep one open PR `branch → base` with `reviewer` (a GitHub login) requested; they never merge into `base` or deploy. CLI: `gtm product review P [on|off] [--branch --base --reviewer --note]`.

`hideNumbers: true` keeps a product out of what the owner sees (owner's switch, Settings → Goal & numbers): the "All products" analytics totals and by-product table, the Numbers product picker, Home goal cards and goal bars. Its own numbers are still synced and readable with `gtm analytics --product P`.
