# Page data contract

`factory build` injects one `DATA` object at `/*DATA*/null` in `template/factory.html`. Its shape is the prototype's `DATA` (`prototype/factory.html`). This file lists every place where real data needed a change, and where each value comes from.

## Changes from the prototype

| Field | Prototype | Real page | Why |
|---|---|---|---|
| `NOW` | fixed 2026-10-27 14:06 | the browser clock at load | real ages |
| build `series` | synthesized in the page (easing curve) | `projects[].series`: daily `[scope, merged]` from the start to today, computed by the build | the prototype curve was invented |
| `projects[].parked` | none | `{"reason": str, "at": iso}` (or `null`) | set by `factory project set <id> --park "<reason>"`, cleared by `--unpark`; left out of the Sprint board, counts, forecast, autopilot, and PM fill |
| build dates | first phase start, last listed phase due | earliest phase start, latest phase due, whatever the list order; a build whose first phase starts after today is "Not started", on track; the graph axis always covers today | phases can be added in any order |
| build `scopes` | first scope = whole programme | the first scope is always the whole project: "Whole programme" for the DS kit (then "Before the flip"), "Whole project" for a manual build (then its named scopes); a scope over 0-unit phases is refused | the page reads `scopes[0]` as the whole project |
| loops | higher is better | still higher is better; `loop meta` refuses a target at or below the baseline | a lower-is-better metric was drawn as 0% progress |
| `warnings` | none | build warnings, for example PRs gh cannot read, projects not ready to draw, inbox items on hidden projects, unknown T3 run statuses, Claude threads not in the token scan, colliding agent handles; not shown on the page (render warnings such as a skipped or clock-shifted page write are printed by the CLI, not embedded in `DATA.warnings`) | printed by `factory build` |
| build series start | first phase start | the earlier of the first phase start and today (a build that has not started yet still plots today's merges; a one-day series is a dot) | merges can land before the plan's start |
| build forecast | speed floored at 0.2 units/day | no forecast when nothing merged in the last 7 days; health is then at risk, or off track past the last due date. A project with every unit merged shows "All N units merged", on track | a floor invents a finish date |
| loop `lastActive` | always set | `null` until the first `loop start`, `loop record` or update; the page then counts idle days from `createdAt` | no invented activity |
| build `undatedMerged` | none | merged units with no PR merge date, counted from the start; named in the graph key | so the graph says what it assumes |
| `agents[].product` | derived from `project` | its own field | T3 threads that match no project still belong to a product |
| `agents[].project` | always set | may be `null` ("No project") | same |
| `agents[].tokens` | always a number | `null` when unknown, shown as "—" | Claude, Antigravity, and OpenCode tokens from their respective stores; agents outside T3 have no token source |
| `agents[].state` | running, waiting, failed, quota, done | adds `stalled` ("Silent 2 h+") and `unknown` ("Unknown T3 status": a run status factory does not know, never shown as done; `factory doctor` fails and the build warns); T3 statuses map as: preparing, queued, starting, pending, running = running (or stalled); waiting = waiting (until its thread is silent 24 h, then it leaves the page); failed, interrupted, rolled_back = failed; completed, cancelled, idle = done (the full lists of T3 0.1.3) | a T3 run still marked running with no thread activity for 2 h; no ghost "running" rows |
| `agents[].t3Status` | none | the T3 run status as T3 wrote it (T3 rows only) | the build warning and `factory doctor` count the `unknown` rows by it, so they agree with the page |
| `agents[].hc` | typed | role digit (1 thread, 2 delegate, 3 subagent) + the shortest sha1 prefix of the thread id (3+ characters) not already taken, older threads first | unique, and a newer thread never changes an older one's handle |
| `agents[].thread` | none | the T3 thread id | traceability |
| `agents[].phase` | the phase index the agent works on | dropped | T3 has no such link, and the page never read it |
| `tokens` | none | `{window, scannedAt, claudeAll, note}` | the Tokens view says what the counts cover and how old the scan is |
| `t3` | none | `{"url", "env", "closed"}` from config `t3.url` (default `https://app.t3.codes`) and `environment-id` beside `statev2.sqlite`, `closed` = the thread ids the page names that T3 no longer has open (empty when T3 cannot be read); `null` when the env id cannot be read or the address is invalid (never included in `office-public.json`) | "Open in T3" session links (`<url>/threads/<env>/<thread>`) |
| `agentRates` | none | `[{provider, model, runs, ok}]`, worst first | the Agents view's 7-day success rate strip (`t3.success_rates`: completed / completed, failed, interrupted or rolled back, over runs finished in 7 days) |
| `agentsDown` | none | `{error, at}` or null | T3 could not be read: the Agents view shows the last good read (`agents-last.json`, time `at`) with every state Unavailable; every row's `state` is `unknown` |
| `tokenHistory` | none | `{"24h": {...}, "7d": {...}, "30d": {...}}` | Tokens view KPI metrics, stacked bar chart, and per-window agent tables |
| `agentTokens` | none | array of 24 h agent table rows (`hc`, `who`, `provider`, `model`, `project`, `parent`, `thread`, `parentThread`, `input`, `output`, `cache`, `cache_write`, `tot`, `cost`, `unmetered`, `why`) | Tokens view 24 h per-agent token and cost breakdown (per-window tables stored in `tokenHistory[window].agents`) |
| `tokenWarnings` | none | array of token-source warning strings | shown as a banner above the Tokens view; error box only when no source loaded at all |
| `projectCosts` | none | `{"summary": {...}, "projects": [...]}` | Cost accounting joined to projects: token volume, cost in USD/EUR, completed plan units, merged PR count, autopilot goals, cost per merged PR, cost per plan unit, cost per goal |
| "Tokens today" | calendar day | "last 24 h" | a rolling window does not empty at midnight UTC |
| `prs` keys | PR number | `owner/repo#N` | numbers collide across repos |
| run lane `items[i][3]` | Todo, In review | always "Open" | GitHub issues carry no such status; a linked-PR status would be a guess |
| `provColors` | Claude, Antigravity, OpenCode, LiteLLM | adds Codex (`var(--lav)`); a provider with no colour gets `var(--ash)` | T3 can run Codex |
| `updates` | all | the 10 newest per project | the page shows two; the rest only grow the page |
| `prs[k][1]` (CI) | pass, fail, run | adds `none` (no checks), grey dot | real PRs can have no checks |
| `inbox[].thread` | none | T3 thread id of the asking agent; null when unknown | answer push targets this thread via webhook |
| `answers` | `localStorage` | embedded at build time, then `GET /api/answers`; saved with `POST /api/answers` | answers must reach the agents |
| `relayConfigured` | none | boolean only: `true` if webhook URL is configured in `~/.factory/.webhook` | whether agent messaging can send via relay |
| `agents[].canReceive` | none | boolean: `true` if agent has a live T3 thread | agents outside T3 show Message disabled ("not in T3: no way to deliver") |
| `log` | typed | resolved inbox items (you or default), open applied items (default), loop records (loop) | computed |
| `exps[i]` | `[change, value, kept]` | the CLI also stores a time as a 4th item; the page gets the first three | the decision log needs the time |
| prototype states panel | toggles | removed; the stale banner shows by itself past 15 min, "signed out" on a 403 | real states |
| Office button | `alert()` | link to `office` carrying `location.search` when `officeInstalled` is true; otherwise disabled button | wired to installed Office |
| `officeInstalled` | none | boolean: true if `site/office.html` is installed | enables Office button |
| `fmtV` units | `%` or `€` | `%` or the project's own unit | loops with other units |
| `protos` | none | array of `{id, product, feature, project, versions: [{v, status, date, agent, note, look_at, thread, file, decisions, sent_back_reason, pr, token}]}` | agent prototypes to validate or send back |
| `protoError` | none | `null`, or error string if `protos.json` is corrupt or invalid shape | error banner shown on Prototypes view |
| `agents[].machine` | none | machine id where the agent runs (local machine id or remote machine id); remote rows get `canReceive: false` | multi-machine Office support |
| `machines` | none | array of `{id, label, online, lastSeen}` in `office.json` and `/api/office` | switcher for multiple office machines |
| `effort` | none | `{pool, warning, levels, reviewers, reviewer_assignments, reviewer_workloads, reviewer_note, allocation, dates, split}` | whole-factory parallel agent pool (default 12), quota warning, per-project effort levels (0-5), reviewers, reviewer assignments, reviewer workloads and bottleneck notes, computed allocations, delivery date recalculations, and per-project dispatch split consumed across automation, PM fill, and direct assignment |

## Sources

| Value | Source |
|---|---|
| products | `~/.factory/products.json` |
| config | `~/.factory/config.json` and `~/.factory/config-history.json` (`[{key, old, new, at, by}]`, last 200 writes from `config.set_value` and `config.undo`) |
| projects, plans, loops, next, PRs | `~/.factory/products/<p>/projects/<id>.json` through the CLI |
| DS migration phases, scopes, series, added, open PRs, next | `--source ds-kit`: `UNITS.md` on `origin/feat/ds-migration` (same parsing and status rules as the DS dashboard's `build_progress.py`), its git history for the scope, `gh pr list` for PR states and merge dates, `progress-notes.json` for `next` and status overrides. Phase dates: week *n* starts on 2026-09-28 + 7(n−1), except v2 W1–W4, which FAST-TRACK.md compresses into 2026-10-12 → 10-23 (that file wins for Phase 0); a phase runs from its earliest unit week's Monday to its latest unit week's Friday. "Before the flip" = phases −1, 0, 1, 2 and FLIP (as in `progress.tpl.html`). One deliberate difference from `build_progress.py`: a kit status such as `merged (PR #1081, …)` counts as merged (the DS dashboard reads the whole cell and shows it as to do). |
| run lane `daily`, `items` | `gh issue list --label <run label>` on the product repos: came in = open at the window start plus created since; closed = closed since the window start |
| agents | T3 `statev2.sqlite`: one row per thread (native subagents through `projection_subagents`, since they have no runs) that is waiting (open runtime request or run status waiting), running, stalled, failed, or done in the last 24 h. Product from the T3 project's workspace path; project from the thread's own link in `thread-projects.json`; else, with no linked ancestor, `--match` on its title or its root thread's title (unchanged); else its own title's `--match`, then the nearest linked ancestor. A failed row adds `reason` (quota, capacity, timeout, plan, provider, stopped, unknown), `raw` (the error text, 300 characters) and `resetAt`, from the run's last `error` turn item with status `failed` (`failure.class`, `code`, `resetAt`, `message`; one indexed query per failed thread). |
| assign | `DATA.assign` = `{dispatcher: "online"\|"offline", fix, providers, free, pending}`. `dispatcher`: config `assign.dispatcher` is a top-level thread open in T3. `free`: live T3 rows that can receive and have no project (the dispatcher left out). `pending`: `~/.factory/assign-pending.json` asks younger than 24 h, `stale` after 30 min. |
| tokens | Multi-provider stores joined to T3 threads through `nativeThreadRef.nativeId`: Claude (`~/.t3/userdata/usage-scan-cache-v<N>.json`), Antigravity (`~/.t3/userdata/providers/antigravity/*/antigravity-acp/conversations/<id>.db`), and OpenCode (`~/.local/share/opencode/opencode.db`). Input + cache writes + output. Cache reads tracked separately. |
| quota | the host app's per-account cache files (`$FACTORY_T3_CACHE_DIR` or `~/.t3/caches/*.json`, `usageLimits.windows`): read only by `factory quota` and `GET /api/quota`, which never write to them. Marks (a run that died with a limit message, a hand entry) and the last 50 run errors live in `quota-marks.json`, written by `factory quota mark/set/clear` and `POST /api/quota` |
| skills | Registry: `~/.claude/skills/*/SKILL.md`, `~/.agents/skills/*/SKILL.md`, and installed plugins `~/.claude/plugins/installed_plugins.json` (frontmatter `name` and `description`). Purpose groups mapped via `factory/skills_groups.json` (`orchestration`, `review`, `operations`, `browsing`, `design`, `security`, `other`). Triggers extracted from description text. Usage: real skill calls (`name: "Skill"` with `input.skill`, or `<command-name>`) scanned from `~/.claude/projects/**/*.jsonl` modified in last 30 days, mapped to T3 threads via `nativeThreadRef.nativeId` and agent handles via `t3.handles()`. Antigravity and OpenCode skill calls are not recorded in this format and not counted. |
| PR rows | `gh pr list` / `gh pr view`: title, CI from `statusCheckRollup`, status from state, draft and review decision |
| relay outbox | `~/.factory/relay.json` (answers and messages pushed to asking T3 threads via webhook in `~/.factory/.webhook`). States: `queued`, `sending`, `sent` (T3 accepted), `delivered` (confirmed in the session), `failed` (after 3 unconfirmed sends, with Retry), `stale`. |
| launches | `~/.factory/launches.json`: `[{title, at}]`, the thread titles the factory asked the dispatcher session to launch (from `titled "X"` or `Title the new thread "X"` in a message to `assign.dispatcher`), kept 7 days. T3 records no parent link for a thread an agent launches, so the supervisor's `agents` check finds the threads to watch through this list. |
| supervisor | `~/.factory/supervisor.json`: `{last_run, live, findings: {signature: {signature, check, first_seen, opened_at (when the current episode opened: set on first sight and on each reopen after resolved), last_seen, attempts, status, severity, title, evidence, action, actions_at, did, would, last_result, message, message_state, fails, dispatch_error, muted_until, escalated_at, escalated_item, false_alarm_evidence}}, snapshot}`. `live` is the mode of the last run; `message` is the text the last action sent, failed to send or would send, `message_state` (`sent`, `failed`, `would`) which of the three; `did` is what the last run did or would do with the finding (cleared when it resolves or the owner mutes it or marks it a false alarm); `escalated_item` is the id of the inbox item an escalation filed, resolved by the store's resolve path once an agent is asked for the same finding; a finding the old code escalated before an agent ask (status `escalated`, no `escalated_item`) is handed to the agent on a later run when the target is eligible: the send resolves the owner's still-open item (matched by sender, project and title, ignoring the reported status the title names) and the status returns to `open`, so a still-off-track project can escalate again once that ask is 3 days old. Checks include `release`, `health`, `vps`, `jobs`, `jobruns`, and `agents` (watches dispatcher child threads in the last 48 h; dead threads trigger `relaunch` on the next account with quota, dying twice escalates to the owner; fixlane tasks stopped as `stuck` without gate rejection trigger `fixlane-retry` once, a second stuck escalates). Action kinds are `dispatch`, `agent`, `escalate`, `relaunch`, `fixlane-retry`, `rerun`, `infra`, and `record`. An off-track project's action is `agent` (`agent: "drift"`, `project`): one PM send (counted against the PM's daily cap), falling back to one inbox item only when the dispatcher is offline, the target is not eligible for a reason other than a recent ask, or an agent asked 3 or more days ago did not clear it. `snapshot` is what the last run saw: `{at, jobs: [{name, max_min, last, stale}], runs: [{name, every, window, ended, exit, fails, runs, late, failing}], health: [{project, reported, computed, why}], vps: {disk_pct, mem_pct, thresholds}}` (`runs` are the wrapped-job records from `jobs.json`: `window` is the minutes an end is expected in, `late` true past it, `failing` true at a 3-run failure streak); it may be missing. Written only by `factory supervise` and its owner commands. Shown on the Automation > Supervisor tab. |
| autopilot | `~/.factory/autopilot.json`: `{paused, pausedAt, daily_cap, removed, projects: {id: {thread, goal, every_hours, enabled, max_per_day, workers, goal_source, last_nudge_at, history, nudged_on, events, held, seen, checked_at, gh_down}}}`. `every_hours` 0 = timer off. `events` = `{ci, merged, review}` booleans (missing = all off); `held` = PR events waiting for the next nudge (`{at, type, pr, text, nudge}`; `nudge` = the text of the nudge that carried them, kept until the outbox shows it sent, then dropped, or stale/failed, then held again); `seen` = the linked PR state the last run saw (`{pr, ci, merged, reviewId, reviewAt}`); `gh_down` = the last read of that PR failed. `history` keeps 50 lines. `factory autopilot run` holds `.autopilot-run.lock` so two runs never overlap. `DATA.autopilot` adds one row per project with the thread's live state (from `autopilot.agent_rows`, i.e. `t3.agents()` plus threads it dropped, and `autopilot.open_inbox_threads()`), a state label ("Idle 2h 40m" / "Working" / "Waiting on you" / "Failed: check the session" / "Unknown" / "Thread gone"), the nudge badge, `last_result` + time, `next_due`, `workers` and `workersRunning` (running delegate or subagent children of the session), and a footer summary (`next_run`, `last_nudged`, `last_skipped`). When T3 cannot be read, `DATA.autopilot.t3Error` is set and every row shows state "unknown". |
| chatscan | `~/.factory/chatscan.json`: `{thread_id: last_filed_message_key}`: records the last assistant message key filed into the inbox for each T3 thread so duplicate questions are not filed. |
| board | `factory/board.py`: one `gh api search/issues` per repo (open issues with label `intake`/`factory`/`needs-decision`/`building` plus `is:issue`, and closed in the last 24 h), each in its own try, and one `gh api graphql` per repo for its PRs' `closingIssuesReferences` (keyed by `repository.nameWithOwner` + number) and merged PRs of the last 24 h. `DATA.board` is `{cards, fetchedAt, error, repoErrors, auto_promote, max_per_day}` (`max_per_day` from `fixlane.max_per_day`, shown in the board's Rules). A card is `{id, num, col, repo, repoShort, product, source, title, auto, stuck, pr, url, body}`. A repo whose search fails is recorded in `repoErrors` and skipped; `error` is set only when every repo failed (then the cached cards are returned with `fetchedAt` = the cache time). The last result is cached in `board-cache.json`. `auto_promote` comes from `board.json` (default true, read by the triage agent). |
| protos, protoError | `~/.factory/protos.json`: list of prototypes (`{id, product, feature, project, versions}`). Real files copied to `protos/<id>/v<n>.html`. Each version gets a per-file HMAC token `token` from `store.proto_token()`. If corrupt or invalid shape, `protos` is `[]` and `protoError` is the error string (build warning added, page error banner shown). |
| org (Org chart view) | `DATA.org` = `{agents, actions, error}` built by `factory/org.py`. `agents`: the registry of Factory's own agents (owner, leads, their reports, including the five session roles under `dispatcher`: `prototyper`, `builder`, `reviewer`, `simplifier`, `triage-session`) in code, plus config `org.extra` — a JSON list of agents with the same fields (`id`, `name`, `ini`, `reports`, `lead`, `group`, `grp`, `job`, `when`, `every`, `at`, `days`, `log`, `reads`, `writes`, `cli`, `quiet`, `multi`, `skills`) for instance-specific agents (a store's shop manager, a product's own agent), set with `factory config set org.extra ... --as-json`; a bad or dangling entry warns and is skipped. Each agent carries `status` (`ok`, `late`: no action in the window its schedule implies — the last scheduled time past a 30 min grace for daily jobs, 2x `every` for recurring ones, or a stale job heartbeat from config `supervisor.jobs` log mtimes — or `failing`: its last run errored, from `supervisor.heartbeat`, a state file's newest history entry (`digest.json`, `support.json`, `sweep.json`) or a `relay.failed`/`relay.stale` event) and `problem`, the reason; session roles also carry `skills`, `sessions` (`{live, last24h}` from attributed T3/extra sessions, with unattributed sessions falling back to `builder`), and `failRate` (`failed / finished` in 24 h, `None` when none finished). `actions`: the last 24 h of `events.jsonl` mapped to agents — `cli` (by command), `agent.status` (attributed to the matching session role, falling back to `builder`), `relay.delivered` (the relay delivered; an item id matching `^[ad]\d` also labels the owner's "Answered" action), `relay.failed`/`relay.stale`, `nudge`, `finding.opened`/`resolved`/`escalated`; other commands (the owner's, the sessions') are not mapped. `error` is set when the event log cannot be read: the view shows the roles only, plus a build warning. |
| `machines.json` | `~/.factory/machines.json`: registered machines pushing telemetry: `{<id>: {label, tokenHash, createdAt, lastPushAt, agents}}`. |
| `office.json` | `~/.factory/site/office.json` written by `factory build`: `{"builtAt", "machine": {"id", "label"}, "machines": [{id, label, online, lastSeen}], "products", "projects", "agents", "tokens", "provColors", "relayConfigured"}`. Drops agents in state `done` older than 1 h. |
| `roadmap` | `~/.factory/roadmap.json`: `{"items": [...], "sources": {"<product>": {"syncedAt", "error", "warning"}}, "local": {"<item id>": {"note", "project"}}}`; items carry `updatedAt`. `error` makes the product read-only (Notion unreachable, bad config); `warning` does not (Notion returned no rows: the last copy is kept). `DATA.roadmap` provides `items` (with flags, progress, running agents, late indicator), `flags`, `sources`, `cap`, and `error`. Lanes: `now`, `next`, `later`, `icebox`, `done`. Products with configured Notion sources (`roadmap.sources.<product>`) sync on `factory build` and `factory roadmap sync`. If corrupt or unreadable, `items` is `[]` and `error` is the error message string (build warning added, page error banner shown). |
| `fit` (`fit.json`) | `~/.factory/fit.json`: `{"lastRun": "<iso>" \| null, "pairs": [{"id", "product", "a", "b", "files", "why", "source"?: "plan" \| "both", "reason"?, "at"?, "asked"?}], "planPairs": {"<pair id>": {"id", "product", "a", "b", "files": [], "why", "source": "plan", "at"}}, "dismissed": ["<pair id>"], "dismissedPairs": {"<pair id>": {...}}, "asked": {"<pair id>": "<inbox id>"}}`. Written by `factory pm fit`, `fit-add`, `fit-dismiss`, `fit-restore`, and `fit-ask` under `store.lock()`. `DATA.fit` passes `{lastRun, pairs, dismissed, asked}` to the Projects > Sprint > Fit check page (or `{lastRun: null, pairs: [], dismissed: [], asked: {}, error}` on a corrupt file). |

## Error sweep (state, not page data)

The sweep writes issues onto the board; it is not rendered directly. Its state lives in `~/.factory/sweep.json` and `~/.factory/secrets/<name>`:

- `sweep.json` — `{sentry: {base_url, org, projects: {project slug → owner/repo}}, signoz: {base_url, services: {service name → owner/repo}, default_repo}, min_events, max_per_repo, include_performance, history: [{at, source, swept, filed, skipped, error}]}` (history keeps the last 30 runs).
- `secrets/sentry-token` (read-only Sentry auth token) and `secrets/signoz-key` (SigNoz Viewer API key) — one value per file, mode 600 in a 0700 dir, set from stdin with `factory secret set <name>`, printed by name only.

The sweep files one `intake` issue per error with the `intake` label plus `source:sentry`/`source:signoz`; the board's `SOURCE_LABELS` map (`source:sentry` → "sentry", `source:signoz` → "signoz") and the template's `BOARD_SOURCE` filter (`SigNoz`) surface the source on the Board view.

## Send agent buttons (state and page data)

`GET /api/pm` adds `dispatcher` (`"online"` or `"offline"`, from `assign.dispatcher()`; a failure reads as offline) and `dispatcherFix` (the command that sets it). Each item an agent can be asked about carries `agent: {kind, target, sent}`: a Roadmaps card with status `none` (`roadmap`, target the product key), a stuck Lifecycle row that is not `unread` (`unstick`, the feature id), a Projects finding in group `proto` (`build`, the prototype id) and a Support signal that is not hidden (`prototype`, the signal id). `sent` is `{at, msgId, by}` while the record is younger than 3 days, else `null`.

`~/.factory/pm.json` gains `sent: {"<kind>:<target>": {at, msgId, by, title}}`: the last message `pm send-agent` queued to the dispatcher session for that target (`title`: the thread it asked for, so `pm fill` can read it back). There is no undo (a queued message cannot be unsent). `POST /api/pm {action: "send-agent", kind, target, dry: true}` (preview) answers 200 with the message `text`; `{action: "send-agent", kind, target, text}` (send, `text` = the previewed message) answers 200 with the `sent` record; 400 for an unknown or ineligible target, an unreadable source, a target asked less than 3 days ago or a send without `text`; 409 `{error, fix}` when the dispatcher session is offline. The server rebuilds the message and answers 409 `{error: "the message changed: preview again"}` when it differs.

## The PM acts alone (state and page data)

`~/.factory/pm.json` gains these keys. Phase 6b renders them; every field here is stable.

- `auto: {off: [rule], cap: n, busy: n}`: the policy. Rules are `keep`, `fix`, `unstick`, `prototype`, `roadmap`. `off` lists the rules the PM leaves alone (default none); `cap` is the number of agents the PM may send per local server day (default 3, 0 to 30); `busy` is how many the PM keeps working (default 0, 0 to 10: `factory pm fill` sends one `unit` agent per free slot, every 30 minutes from cron). A value of another shape reads as the default.
- `skipped: {"<kind>:<target>": {at, until}}`: what the owner undid. The PM does not plan it again until `until` (14 days after the undo). `pm memo` drops ended entries.
- `sent.<kind>:<target>.by`: `"pm"` for an agent the PM sent alone, `"owner"` for a click or the CLI. Only `"pm"` counts against the cap. The agent kinds are now `roadmap`, `unstick`, `build`, `prototype`, `fix`, `drift` and `unit` (an open build project with a phase with units left, Now projects first; `pm fill` sends it, and a target asked less than 1 day ago — not 3 — is not asked again). `title` is the thread the send asked for; `relaunchAt`, set on an entry whose thread died on a limit message, is when `pm fill`'s liveness asked the dispatcher to mark the account and relaunch it (the matching `relaunch:<kind>:<target>` entry, `by: "pm"`, counts the ask against the cap).
- Each entry of `runs` (the last 30) gains `did`, `held` and, in propose-only mode, `ready`:
  - `unread: [target]`: the sources the run could not read (every kind, money errors too). Only a run that read the sources stores it (`pm sweep` does not). The `fix` rule needs a target on 2 runs on different local days: the run is compared with the newest earlier run that has `unread` and another day, and the run just before it must list the target too (a clean read in between resets the count). At most one `fix` agent goes out per run; a source in `skipped` does not take that slot.
  - `did: [{rule, kind, target, title, why, at, thread?, verdictAt?, undone?}]`: what the PM did. For `keep`, `kind` is `keep` and `target` the launch id; for the others `kind` is the agent kind and `target` its target. `thread` is the thread title the brief gave the agent (agent kinds only). `verdictAt` is the `at` of the verdict a `keep` wrote (keep only): undo removes the verdict only while it still has that `at`, and the PM keeps a launch at most once: it stores `pmKept` (ISO time) on `launches.<id>`, which is kept 40 days and survives an undo. `undone` is the ISO time of the owner's undo, set before the stop message is queued (a failed send clears it). A liveness relaunch stores `kind: "relaunch"` with the relaunched thread title: `pm fill` reads back the thread of every agent the PM launched within the hour, and a death on a limit message gets one such ask.
  - `held: [{rule, kind, target, title, why}]`: candidates that did not run. `why` is the reason in a plain sentence.
  - `ready: [{rule, kind, target, title, why}]`: with every rule off, what the PM would have done.

A `fix` entry waits 14 days after a send (not 3). `send_agent(..., cap=N)` with `by="pm"` counts the PM's sends of the day under the lock that claims the record and raises `CapReached` over the cap. Money errors give one `source` gate (the first service, the others named in its `what`); the money match reads the error message, never the source name, and needs `402` (as a word), `credit`, `billing`, `payment required`, `insufficient funds`, `spend limit` or `spending limit`, `subscription expired|inactive|canceled|cancelled|past due|required`, or `quota` unless the message also names a rate (`rate`, `per minute`, `per second` or `requests per`), ignoring case. `undo keep` returns `removed` (false when the owner set another verdict since, which stays).

`GET /api/pm` adds `auto: {rules: {rule: bool}, cap, busy, usedToday}` (`usedToday` is the agents the PM sent today, local server date). `runs` carries `did`, `held` and `ready`. Each item of `decisions` (the gates, at most 3) has `kind`, `tab`, `title`, `what`, `why`, `reco` and `text`. The kinds are, in order, `source` (also `source`: the source's name), `launch` (also `launch`: the launch id), `comms` (also `launch` and `job`), `reorder` (also `product`), `sweep` (also `group`) and `signal` (also `signal`: the signal id).

`POST /api/pm {action: "auto", on: [rule], off: [rule], cap: n}` sets the policy (all three optional) and answers 200 with `{off, cap, busy}`; 400 for a list that is not strings, a cap that is not an integer, an unknown rule or a cap outside 0 to 30. `POST /api/pm {action: "undo", kind, target}` undoes an entry of `did` from the last 3 days and answers 200 with it; 400 for an unknown or already undone entry, 409 `{error, fix}` when an agent undo finds the dispatcher offline (nothing is written). An agent undo queues one message that asks the dispatcher to stop the thread and close its PR unmerged. The phase 5 `send-agent` action is unchanged and records `by: "owner"`.

## The PM agent and the talk box (state and page data)

- Config `pm.thread`: the T3 thread id of the standing PM agent (`factory pm thread <id>`). Unset means no PM agent.
- Relay kinds `pm-talk` (the owner's message to the PM, wrapped as a message from the dashboard) and `pm-ping` (the morning ping, stored verbatim). Both are in `relay.MESSAGE_KINDS`: they expire after 24 h, need a live thread and can be retried like any message.
- `pm.json` keys:
  - `talk: [{at, text, by: "pm"}]`: the PM agent's replies (`factory pm reply`), the last 50.
  - `answers: {"<gate key>": {choice, on, title, told}}`: the owner's answers to current gates. `on` is today's date (the server's day) and an answer holds only that day; `title` is the gate's title, and the page shows the answer only while the gate still has that title; `told` is whether the PM agent was messaged.
  - `pingedOn: "<date>"`: the day (the server's) the morning ping went out, one per day.
  - `sent["restart:pm"]: {at}`: the last Restart; another is refused for 10 minutes.
- `GET /api/pm/talk` answers `{set, live, items: [{id, kind, text, state, at, error}]}`: the owner's messages (`pm-talk`), the pings (`pm-ping`) and the replies (`pm-reply`, `state` null), oldest first, the last 10. `live` is `false` with no thread or when T3 no longer has it, `null` when T3 cannot be read. `POST /api/pm/talk {text}` (1 to 2000 characters) queues a `pm-talk` message and returns its relay entry; 409 with "No PM agent yet" when `pm.thread` is unset.
- `GET /api/pm` adds `answers` (today's), `today` (`{run, did, held, ready}`: the lists of every run recorded today, newest run first; `run` is the newest of them with a `did` key) and a `key` (`kind:id`) on each item of `decisions`. A run made by a nudge or an owner send before the morning run has `nudge: true`; the memo's `act` folds it into its own run.
- `POST /api/pm` actions: `restart-agent` (409 while the PM agent is online, within 10 minutes of the last ask, or with the dispatcher offline), `answer` `{key, choice}` (only the key of a current gate; 400 otherwise) or `{key, undo: true}`, `do` `{kind, target}` and `skip` `{kind, target}` (propose-only mode: run or put off one current candidate; `skip` takes a target of at most 200 characters).

## Support digest (state, not page data)

The support digest reads customer conversations from Chatwoot and files an `applied` information item into the factory inbox; its state lives in `~/.factory/digest.json` and `~/.factory/secrets/<name>`:

- `digest.json` — `{"enabled": false, "project": "<project-id>", "chatwoot": {"base_url": "https://<host>", "account_id": 1, "inboxes": [1, 3]}, "llm": {"base_url": "https://<gateway>/v1", "model": "<model name>", "usd_per_mtok": 1.0}, "question": "Top 3 customer asks this week", "days": 7, "max_conversations": 300, "max_chars_per_conversation": 1200, "daily_cap_usd": 1.0, "history": [{"at", "conversations", "cost_usd", "result", "error", "posted", "asks"?}]}` (history keeps the last 30 runs; `posted` marks the run that put the day's digest in the inbox, one per UTC day; a posted run also keeps `asks: [{title, count, conversation_ids}]`, the scrubbed titles and at most 3 example conversation ids each, which the Product manager's After launch cards match against launches).
- `DATA.digest` — `{enabled, daily_cap_usd, spend_today, at, result, error, last_run}` built by `factory build` for the Automation view.
- `secrets/chatwoot-reader` (read-only Chatwoot agent user token) and `secrets/llm-key` (OpenAI-compatible gateway API key) — mode 600 in a 0700 dir, set from stdin with `factory secret set <name>`, printed by name only.

`~/.factory/support.json` (the support sweep, weekly bug summary and weekly outputs) — `{"enabled": false, "repos": {"<product>": "<owner>/<repo>"}, "min_chats": 2, "max_per_repo": 5, "outputs": {"enabled": false, "kinds": {"content": true, "faq": true, "battle": true, "help": true}, "history": [{"at", "week", "chats", "added", "updated", "skipped_discarded", "cost_usd", "result"?, "error"?}]}, "weekly": {"enabled": false, "history": [{"at", "week", "opened", "closed", "posted"}]}, "filed": [{"at", "repo", "number", "ids"}], "history": [{"at", "chats", "cost_usd", "filed", "deferred", "watching", "skipped", "error"}]}`. `outputs` keeps the weekly outputs configuration (`enabled`, per-kind switches `kinds.content|faq|battle|help`) and run history (last 30 runs with ISO week, counts and `cost_usd`, which counts toward `daily_cap_usd` alongside `digest.json` `history` and `support.json` `history`). `weekly` keeps the weekly bug summary configuration and run history (last 30 runs with ISO week and counts). `filed` remembers which chat ids produced or matched which issue for 30 days (at most 200), so the same chats are never filed twice under a re-worded title. History keeps the last 30 runs and at most 20 watching or skipped items per run. `~/.factory/support-outputs.json` — `{"items": [{"id", "kind", "title", "state", "chats", "flags", "created_at", "updated_at", "week", ...per-kind fields}]}` (at most 200 items, oldest `discarded` ones dropped first; per-kind fields: `content` `{format, hook}`, `faq` `{question, answer}`, `battle` `{type, counter, proof_needed}`, `help` `{article_outline, bot_reply}`; `state` is `draft` | `approved` | `edited` | `discarded`; `flags` carries `"owner-approval"` when text matches amounts, `fee`/`price`/`payout`/`days`, or customer words). `~/.factory/intake.json` — `{"repos": {"<product>": "<owner>/<repo>"}, "jam_read": null | ["<command>", ...]}`. Issues filed from the team chat carry `source:team-chat`, the sweep's carry `source:support`.

Customer conversation text is scrubbed for PII before the model sees it, gateway requests send `"no-log": true` with `metadata: {"job": "factory-support-digest"}`, and ticket text is never stored in history, logs, or exceptions.
The Support outputs dashboard view (`#/<product>/support-outputs`) is API-only (no `DATA` key embedded at build time): it reads `GET /api/support-outputs[?state=&kind=]` and writes `POST /api/support-outputs` (`approve`, `edit`, `discard`).

## Board view data contract

`DATA.board` drives the Automation → Board sub-tab. Columns are fixed (`intake`, `triage`, `building`, `review`, `waiting`, `merged`); a card's column is the first match of the open-issue rule, and `merged` for a closed issue closed by a merged PR in the last 24 h. `gh pr list --json` has no `closingIssuesReferences` field in the bundled gh, so the PR link reads it through GraphQL instead (each closing reference is keyed by repo + number, so a PR in one repo that closes an issue in another links to the issue, never to a same-number issue in the PR's repo). Writes go through `POST /api/board` (promote / close / send_back / auto_promote / refresh), `GET /api/board` returns the cached board, and the timeline through `GET /api/board/timeline`; after a write the cached card is updated so the next page load shows the new column.

## Tokens view data contract

`DATA.tokenHistory` contains aggregated token telemetry and charts data across three windows: `24h`, `7d`, and `30d`.
`DATA.agentTokens` contains the 24 h per-agent token breakdown table rows without a `windows` map (each window's table rows are stored in `DATA.tokenHistory[window].agents`).

### Counting rules and sources per provider

All providers follow the exact same counting rule:
**Total Tokens = Input tokens + Cache write tokens + Output tokens**
Cache read tokens are tracked and displayed separately, never added into the total.

| Provider | Data Source | Details & Counting |
|---|---|---|
| **Claude** | T3 usage scan cache (`~/.t3/userdata/usage-scan-cache-v<N>.json`, last written one, read-only) | Per-session token records (`input_tokens`, `cache_write_tokens` and their 1-hour part, `cache_read_tokens`, `output_tokens`). Joined to T3 threads via `nativeThreadRef.nativeId`. |
| **Antigravity** | Per-conversation SQLite databases (`~/.t3/userdata/providers/antigravity/*/antigravity-acp/conversations/<id>.db`, `mode=ro`) | Table `gen_metadata` (data protobuf BLOB decoded via stdlib varint wire parser). Tag 1 -> sub-message tag 4 (`UsageMetadata`): tag 2 is the uncached prompt (input), tag 3 `candidatesTokenCount` (output, tag 9 thoughts excluded), tag 5 `cachedContentTokenCount` (cache read). Tag 9 -> 4 -> 1 provides epoch seconds timestamp; tag 21 provides the model name. Joined to T3 threads via `nativeThreadRef.nativeId`. |
| **OpenCode** | OpenCode SQLite database (`~/.local/share/opencode/opencode.db`, `mode=ro`) | Tables `session_message` and `message` (de-duplicated) with `time_created` (epoch ms) and `data` JSON containing `modelID` and `tokens` object: `input` (input tokens), `output` + `reasoning` (output tokens), `cache.write` (cache write tokens), `cache.read` (cache read tokens). Joined to T3 threads via `nativeThreadRef.nativeId` matching session id. |

### Cost estimation

Estimated cost is calculated from a per-model pricing table in USD (`factory/tokens.py`), based on published per-million input, output, cache-read, and cache-write rates.
- If a model is not listed in the pricing table, its cost is `null` and displayed as `"—"`.
- EUR cost is converted using a fixed exchange rate constant: `EUR_USD_RATE = 0.92` (1 USD = 0.92 EUR).

## Office data contract

`site/office.json` is generated by `factory build` alongside `site/factory.html`. It contains:
- `builtAt`: ISO timestamp of the build.
- `machine`: `{"id", "label"}` identifying the host machine (from config `machine.id`/`machine.label` or hostname defaults), preserved for backwards compatibility.
- `machines`: array of `{id, label, online, lastSeen}`. Starts with the local machine (`online: true`, `lastSeen: builtAt`), followed by registered machines from `machines.json` (`online: lastPushAt within 3 minutes`, `lastSeen: lastPushAt`). With no registered machines, `machines` contains one entry and the client shows no switcher.
- `products`: product definitions.
- `projects`: project definitions and metrics.
- `agents`: agent rows identical to the dashboard page, each tagged with `machine: <id>` (local machine id or remote machine id). Remote rows have `canReceive: false`. Agents in state `done` older than 1 hour are dropped (applies to remote rows too). Offline machines contribute no agents.
- `tokens`: token telemetry snapshot.
- `provColors`: provider color mappings.
- `relayConfigured`: boolean indicating if webhook relay is configured.

`~/.factory/machines.json` stores registered extra machines:
`{<id>: {"label": <label>, "tokenHash": <sha256>, "createdAt": <iso>, "lastPushAt": <iso|null>, "agents": [...rows...]}}`.

`POST /api/machines/<id>/agents` accepts JSON `{"agents": [...rows...], "sentAt": <iso>}` from extra machines, validates `X-Factory-Machine-Token` against the stored hash, validates up to 300 rows keeping known agent keys cut to 500 characters, sets `canReceive: false` and `machine: <id>`, updates `lastPushAt` with the server timestamp, and returns `{"ok": true, "accepted": N}`.

`GET /api/office` serves `site/office.json` merged dynamically with the latest `machines` online status and remote agent rows from `machines.json`, plus live `inbox` items and `answers`.
`officeInstalled` in `DATA` is a boolean indicating whether `site/office.html` is installed, enabling the Office button.



## Merge batch (state, not page data)

The daily merge batch files one inbox item each morning for every review-clean PR nothing else merges — live products on the `factory` flow and every `shadow` product (the develop queue merges every other live product), plus `merges.repos` repos that are no product's repo. Its state lives in `~/.factory/merges.json`:

- `merges.json` — `{"<inbox item id>": {"at": "<iso>", "prs": [{"repo", "number", "head", "title"}], "answer"?: "a"|"b", "results"?: [{"repo", "number", "result"}], "appliedAt"?: "<iso>"}}`. `factory merges ask` (cron, weekdays 08:30) writes one entry per filed batch with the PRs' exact heads. `factory merges apply` (cron, every 15 min) reads it: answer `b` resolves the item and drops the entry; answer `a` merges each PR on its stored head (`--match-head-commit`) — `release.json` is re-read first, so a PR whose product moved into the develop queue's scope (live, not the factory flow) is left with "not merged: the develop queue merges this product now" — stores `results` (each PR's `result` is `merged`, `skipped by owner` or `not merged: <reason>`; a note that holds anything but skip clauses records every PR "not merged: note not understood: <note>"), sets `appliedAt` and resolves the item. A PR "not merged" for a reason other than "skipped by owner" makes the batch update `atRisk` and `merges apply` exit 1. A batch whose item was resolved without results is dropped by the next `ask`.
- Config keys in `config.json`: `merges.repos` — a JSON list of extra `owner/repo` whose open PRs join the batch; an entry that is a product's repo follows that product's rule, so it adds nothing; `merges.project` — the project the batch item is filed on, default `factory-run`. The project must exist and be drawable, or `merges ask` refuses with one line.
- The batch item (kind `action`, sender `merges`) lists one line per PR: `owner/repo#N <title cut to 70 chars> (head abc1234)`; its options are `a` "Merge all listed (write 'skip #N' in the note to leave one out)" and `b` "Not today". A PR with its own open merge ask in the inbox (a title starting with "Merge" naming its number) is left out of the batch.

## Roadmap view data contract

`DATA.roadmap` drives the Roadmap view. Lanes are `now`, `next`, `later`, `icebox`, and `done`. Now holds at most `roadmap.cap` items (default 7). `DATA.roadmap.items` provides:
- `id`: unique item id (`FEAT-N` for Notion rows or `<product>-<slug>` for local items).
- `product`: product key.
- `title`: title (with `P<n> — ` prefix stripped; re-added in Now when rank_prefix is enabled).
- `lane`: current lane (`now`, `next`, `later`, `icebox`, `done`).
- `rank`: 1..n order within lane (P1..Pn in Now).
- `due`: optional target launch date (`YYYY-MM-DD`).
- `note`: optional context / definition of done.
- `project`: optional linked factory project id (auto-linked when project `feat` matches `id`).
- `done`: completion date (`YYYY-MM-DD`) when in Done.
- `prog`: `[merged, total]` units from linked build project, or `null`.
- `agents`: count of running/waiting/stalled agents on the linked project.
- `late`: boolean true if `due < today` and lane is not `done`.
- `flag`: mismatch flag (`building` when outside Now/Done with active agents; `finished` when build plan is 100% merged and lane is not Done).
- `flagTxt`: explanation text for the mismatch flag.
- `source`: `"notion"` or `"factory"`.
- `sourceId`, `sourceStatus`, `url`: Notion page id, status name, and URL.

Sources configured in `config.json` under `roadmap.sources.<product>` sync from Notion databases via the Notion API (`Notion-Version: 2022-06-28`) with token from `secrets/notion-token`. Stale/unreachable sources mark `DATA.roadmap.sources[product].error` and show the product read-only.

## SigNoz OTLP trace telemetry

Agent turn traces stream to SigNoz via standard OpenTelemetry Protocol over HTTP JSON (`POST <endpoint>/v1/traces`), one trace per turn.

- **Configuration**:
  - Endpoint: `config.json` key `signoz.otlp_endpoint` (or `telemetry.signoz_endpoint`), e.g. `http://signoz.internal:4318` or `https://ingest.signoz.cloud`. When unset or empty, the exporter is a safe no-op.
  - Secret key: `secrets/signoz-key` (`SIGNOZ-API-KEY` request header).
- **Trace hierarchy**:
  - Root span: `agent.turn` (`service.name: factory-agent`, `agent.handle`, `agent.model`, `t3.thread_id`, `factory.project`, `factory.unit`, `turn`, `cost`, `status`).
  - Child spans: `llm.generate:<model>`, `tool:run_command`, `tool:edit_file`, `git.commit`, `otlp.export`.
- **CLI Commands**:
  - `factory telemetry status` (or `factory metrics telemetry`): prints exporter endpoint, key configuration status, and enabled status.
  - `factory telemetry test [--dry-run] [--project <id>]` (or `factory metrics trace`): builds and exports a sample turn trace or prints the OTLP payload in dry-run mode.
  - `factory telemetry export <path.json>`: exports an OTLP trace payload from a JSON file.

## Agent hygiene: goal briefs and config history

- **`factory brief <project> [--unit N] [--json]`**: reads `products.json`, `roadmap.json`, the project's JSON file, open PRs (`sources.prs_for`), `inbox.json`, `answers.json`, and `build.log_rows` to print the project's full goal chain (product, roadmap lane and rank, project name and next list, current unfinished phase and unit counts, open PRs, open owner items, and recorded decisions). Unit agent briefs in `pm._agent_brief("unit", ...)` point agents at `factory brief <project>`.
- **Config history and undo (`config-history.json`)**: every `config.set_value` and `config.undo` write appends `{"key", "old", "oldSet", "new", "newSet", "at", "by"}` under a single `store.lock()` and bounds the list to the newest 200 entries. `factory config history [key] [--json]` lists entries; `factory config undo [key] [--json]` reverts the last change (or of `key`, removing the key when `oldSet` is false) only while the value is unchanged since, and appends the undo itself to history.

## Review routing (state and config, not page data)

Risk-routed review planning lives in `factory/review.py` and reads `config.json`:

- **Config key `review.routing`**: `{low|medium|high|money: {"rounds": 1-4, "lenses": {<lens>: {"on": bool, "model": str}}}}` across the 8 plan lenses (`simplify`, `adversarial`, `coupling`, `spec`, `security`, `money`, `privacy`, `hygiene`). Defaults equal the uniform loop (`simplify` on `sonnet`; `adversarial`, `coupling`, `spec` on `opus`; `rounds: 3`; `money` tier locked to all 8 lenses and `rounds >= 2`). Updated via `factory review routing set <tier> --lenses ... --rounds N --model lens=model` or `factory config set`.
- **Config key `review.overrides`**: `{"<owner/repo>#<pr>": {"tier": "low|medium|high|money", "why": str, "at": iso}}` (repo in lower case), written by `factory review override <owner/repo>#<pr> --tier <tier> --why TEXT` and cleared by `--off`.
- **Safety rules**: the highest signal wins. Untriaged PRs use the `high` plan; only labels and a team member's `### BRIEF.md` comment can go below it, all other text only raises. A migration or auth path (old or new name of a renamed file) and a base other than `main`, `master` or `develop` need at least `high`. Money paths, money labels or brief areas, gh unreachable, an incomplete file list and an unreadable `fixlane.rules` lock the PR to all 8 lenses and at least 2 rounds; no override lowers that lock. Quota routing picks an account per lens model via `factory quota route` with private code only. The per-project effort dial never overrides risk routing.
