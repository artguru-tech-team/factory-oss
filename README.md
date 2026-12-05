# factory

The owner's control page for the AI software factory: what waits on the owner, where every project stands (build, loop, run lane), what each agent is doing, and multi-provider token telemetry and costs (Tokens view: Claude, Antigravity, OpenCode across 24 h / 7 d / 30 d windows with daily stacked bar charts and per-agent accounting). Agents write through the `factory` CLI; T3 Code is the agent registry. The Org chart tab shows who each agent is, who it reports to, when it runs, its command, and what it did in the last 24 h (statuses: ok, late — no action in the window its schedule implies — or failing).

- Validated prototype: `prototype/factory.html` (synthetic data). The real page is `template/factory.html`, filled by `factory build`.
- Decisions from validation: `docs/DECISIONS.md` (binding).
- Design authority: `docs/DESIGN.md`. Product context: `docs/PRODUCT.md`.
- Data contract and its changes from the prototype: `docs/DATA.md`.

## Install

Python 3.10+ with the standard library; PyJWT for the Cloudflare Access check (`pip install pyjwt`). `gh` logged in, and `git`. Optional: the `factory-triage`, `factory-simplifier` and `factory-reviewer` agents are allowed to run the `graft` CLI for code graph search (`npm i -g @nanonets/graft`, then index each product repo per graft's docs); without it they use grep.

```sh
ln -s "$PWD/bin/factory" ~/.local/bin/factory   # or run bin/factory, or python3 -m factory
factory doctor                                    # says exactly which source is missing
```

### Agent skills

Agents work with the factory through four skills, five sub-agents, and a merge-gate hook, bundled as a Claude Code plugin (`v1.1.0`). Install it from your clone, inside Claude Code:

```
/plugin marketplace add /path/to/your/factory/clone
/plugin install factory@factory
```

| Skill | Needed for | Bundled |
|---|---|---|
| `factory` | Every agent session on a planned project: plans, updates, `factory ask` and answers | yes |
| `factory-policies` | Prototype-first feature builds and the mandatory PR review loop (plus `BRIEF.md` and `RESULT.md` templates) | yes |
| `release-manager` | Daily releases: `factory release plan` messages tell the release thread to follow it. Product-specific steps come from a `RELEASE.md` in each product repo (the skill lists what it holds) | yes |
| `intake` | The agent in the team's WhatsApp and Telegram groups: checks a report, asks the team for the missing piece, files it with `factory intake file` | yes |
| a short-video skill | The release comms video; without one, jobs send with a static card | no, optional |

Plugin `1.1.0` adds the `factory-policies` skill, the five factory sub-agents in `agents/` (`factory-triage`, `factory-prototyper`, `factory-builder`, `factory-simplifier`, `factory-reviewer`), and a `PreToolUse` `Bash` hook in `hooks/` (`merge_gate.py`) that blocks `gh pr merge` / `gh api .../pulls/<n>/merge` unless the exact head SHA carries a `factory/review=success` commit status from a trusted GitHub login. Trusted logins come from `FACTORY_REVIEW_TRUSTED` (comma-separated), else `factory config get review.trusted` (comma-separated), else `gh api user -q .login`.

The Skills view on the dashboard lists every skill installed on the machine (`~/.claude/skills`, `~/.agents/skills`, plugins) and how often Claude Code sessions call it. `factory/skills_groups.json` only sorts them into groups for that view; it installs nothing.

#### Other agent harnesses

The plugin installs into Claude Code only. Harnesses that load `SKILL.md` folders get the skills by symlinking each folder under `skills/` (`factory`, `factory-policies`, `intake`, `release-manager`) from the clone into that harness's skill folder, for example `ln -s "$PWD/skills/factory" ~/.agents/skills/factory` (the shared `~/.agents/skills` folder several harnesses read) or into `~/.gemini/skills/` for Gemini-based harnesses; check your harness's docs for its folder. The five sub-agents in `agents/` and the merge-gate hook are Claude Code features: other harnesses do not get them, so nothing stops a `gh pr merge` they run. The factory's own merge paths still require `factory/review=success` on the exact head: `factory feature` from a trusted login (`review.trusted`, else the gh user); the merge batch (`factory merges`) and the develop-queue recheck (`factory release queue-recheck`, which the release-manager agent runs before its own `gh pr merge`) from any login, unless the repo is listed in `review.ci_creators`, which then also requires the CI review run. For anything else, make `factory/review` a required status check in the repo's branch protection; GitHub then checks that the status exists, not who posted it.

## Where state lives

Everything is in `~/.factory/` (`$FACTORY_HOME` overrides it). Writes are atomic (temp file then rename) under one lock (`.lock`).

A guard protects against development checkouts writing live state: when running from any checkout other than the live installation (`~/factory-live`), `FACTORY_HOME` must be set (e.g. `export FACTORY_HOME=$(mktemp -d)`). To explicitly use the live state from a development checkout, set `FACTORY_HOME=~/.factory`. Without `FACTORY_HOME`, commands refuse to run with a one-line error.

| Path | What |
|---|---|
| `config.json` | configuration settings, JSON file in the state dir |
| `config-history.json` | bounded history (last 200) of `config.set_value` and `config undo` writes: `[{key, old, oldSet, new, newSet, at, by}]` |
| `secrets/<name>` | one secret value per file, mode 600 in a 0700 dir, set from stdin with `factory secret set <name>` (printed by name only, never by value) |
| `sweep.json` | the error sweep config (Sentry/SigNoz/PlanetScale base urls, project/service/database→repo maps, slow query thresholds, min_events, max_per_repo, include_performance, run history) |
| `digest.json` | support digest config (Chatwoot base URL, account id, inboxes, LLM base URL and model, question, days, caps, run history) |
| `support.json` | support sweep, weekly bug summary and weekly outputs config: `enabled`, `repos` (product key → `owner/repo`), `min_chats`, `max_per_repo`, `weekly` (`enabled`, run history), `outputs` (`enabled`, `kinds` switches for `content`/`faq`/`battle`/`help`, run history with `cost_usd`), `filed` (which chats produced which issue, kept 30 days), run history (last 30, with `cost_usd`) |
| `support-outputs.json` | weekly model-drafted items from support chats (`content`, `faq`, `battle`, `help`): `{items: [{id, kind, title, state, chats, flags, created_at, updated_at, week, ...}]}`, capped at 200 (oldest `discarded` ones dropped first) |
| `intake.json` | team chat intake config: `repos` (product key → `owner/repo`) and `jam_read` (optional command that reads a recording, off when null) |
| `.key` | the `?k=` key for requests from this machine (the watchdog, tests), created on first use, mode 600. Never in the repo, the page or a link for the owner. |
| `.webhook` | the T3 webhook URL for pushing answers into T3 threads, mode 600. Never in the repo, the page or logs. |
| `relay.json` | outbox for answers and messages pushed to agent threads. Messages wait here until delivered via the webhook. |
| `protos.json` | prototypes agents registered with `factory proto add`: product, feature, versions (status, agent, thread, what to look at, decision). |
| `features/seq.json`, `features/<id>.json` | feature pipeline state (`f1`, `f2`, ...): stage (`idea` through `released`), runner `run_id`, linked prototype (`sent_v`: its version whose send-back the feature already acted on), PR, release URL, ask id, `review_sha` (the PR head the review passed and the merge ask covers), `errors` (errors in a row; the feature fails at 3), `fail_kind` (`error` or `outcome`), history, and `own`/`took` hours. |
| `pr-history.json` | cache of the merged PRs and closed issues of the last 30 days per repo (`fetchedAt`, re-read from GitHub after 60 minutes; the last good read is shown when GitHub fails) |
| `roadmap.json` | product roadmaps: `{items: [{id, product, title, lane, rank, due, note, project, done, source, sourceId, sourceStatus}], sources: {<product>: {syncedAt, error, warning}}, local: {<item id>: {note, project}}}`. Items also carry `updatedAt` (last local change; a sync keeps an item changed after its fetch started). `local` keeps notes and project links while a Notion row is missing. Roadmap writes hold `.roadmap.lock` for their whole run, Notion calls included. |
| `pm.json` | the product manager: `{snoozed: {project: ISO end}, lastSweep: {at, total, counts}, runs: [{at, total, counts, checked, unread, filed, did, held}], talk: [{at, text, by}], answers: {gate key: {choice, on, title, told}}, pingedOn: date, signals: {signal id: {by: ignore\|ok, until}}, rejected: {product:row: {at, base}}, launches: {product:sha: {at, checks: {d1|d7|d30: {at, chips}}, verdict: {by, at}}}, stages: {feature: {stage, at}}, nudged: {feature: {at, stage, item}}, chores: {nudge:project: {at, msgId[, dead, lost]}, redate:project:phase: {at, was, due, merged}}, sent: {kind:target: {at, msgId, by, title}[, stage, held, relaunchAt][, declined, why]}, skipped: {kind:target: {at, until}}, auto: {off: [rule], cap, busy}, pausedAll?: bool, pausedAt?: ISO\|null, fillQueue?: {order: [key]}}`. `stages` is when a pm run first saw a Lifecycle feature at its stage (the clock for stages with no date of their own); `nudged` is the last Unstick per feature, dropped after 3 days. `chores` is the last nudge per quiet project and the last re-date per late phase (from the PM, the page or the CLI), so neither is repeated blindly. Snoozes leave a project out of the sweep until the date passes; ended ones are dropped on the next `pm sweep` or `pm memo` run. `runs` keeps the last 30 recorded runs (the Today tab's "What I did this morning" reads the newest). `pausedAll` halts `pm fill` and autopilot nudges without interrupting running sessions; `fillQueue` persists `control queue move`; a skip is a `skipped` entry. |
| `growth.json` | the growth agent: `{products: {key: {autonomy: observe\|propose\|act, focus}}, weights: {impact, confidence, effort}, rules: [{id, label, tag, product, on}], ideas: [{id, product, title, why, impact, confidence, effort, metric, guardrail, tags, reversible, alts, deadline, status, pin, snoozeUntil, auto, seen, startedAt, result: {delta, n, verdict, why, breach}, prev}], dissent: {idea id: {at, top, pinned}}, metrics: {product: {at, name, value, detail, source}}, runs: [{at, did, trace, filed, errors}], log: [{at, product, text}]}`. An idea's status is `proposed`, `running`, `verdict` (a result is in, the owner decides), `paused` (a guardrail breached, the agent paused it), `kept`, `iterating`, `rolled-back` or `rejected`. `runs` keeps the last 30. |
| `autopilot.json` | autopilot opt-in per project: `{paused, pausedAt, daily_cap, projects: {id: {thread, goal, every_hours, enabled, max_per_day, workers, goal_source, last_nudge_at, history, nudged_on, events, held, seen, checked_at, gh_down}}}` (`goal_source` is `page`, `cli`, `proposal` or `auto`, the origin of the goal; `removed` lists projects taken off with `autopilot remove`, which auto-enrolment skips until `autopilot add`; `nudged_on` counts today's and yesterday's nudges for the caps; `every_hours` 0 = timer off; `events` is `{ci, merged, review}`, all off when absent; `held` is the PR events waiting for an idle session; `seen` is the last PR state the run saved, so only a change makes an event; `history` keeps the last 50 lines). |
| `supervisor.json` | the supervisor: `{last_run, live, snapshot, findings: {signature: {signature, first_seen, last_seen, attempts, status, severity, title, evidence, check, action, actions_at, did, would, last_result, message, message_state, fails, dispatch_error, muted_until, escalated_at, escalated_item, false_alarm_evidence}}}`. `status` is `open`, `resolved`, `muted`, `false_alarm` or `escalated`. `last_run` is the heartbeat; `live` is the mode of that run; `snapshot` is the facts the Supervisor tab shows; `did` is what the last run did or would do; `message` is the text the last action sent, failed to send or would send, and `message_state` (`sent`, `failed` or `would`) says which; `fails` counts failed actions in a row; `dispatch_error` is the last failed dispatch's error, quoted by the gave-up item. |
| `jobs.json` | scheduled-job run records, written by `factory job run` (the cron wrapper): `{name: {every, grace, started, ended, exit, fails, runs}}` per wrapped job. `every`/`grace` are the window in minutes the supervisor expects an end in; `fails` is the streak of non-zero exits; `runs` the completed-run count. Telemetry, never a gate: an unreadable file is reset and rebuilt, and it is safe to delete. |
| `chatscan.json` | state of the chat question scan: `{thread_id: last_message_key}` filed into the inbox. |
| `board.json` | the board's auto-promote toggle: `{auto_promote}` (default true; read by `factory fixlane triage`). |
| `board-cache.json` | the last board result (`{cards, fetchedAt, error, repoErrors}`), written on every collect; when `gh` is unreachable the cached cards are returned with `error` set so the page shows "Last good data HH:MM". |
| `protos/<id>/v<n>.html` | the copied prototype files, served sandboxed. |
| `skills-cache.json` | per-transcript skill-call cache, mode 600, safe to delete |
| `products.json` | products: name, T3 workspace paths, GitHub repos, run-lane labels |
| `products/<product>/projects/<id>.json` | one project: kind, plan, loop results, next steps, PRs, T3 match rules, `files` (what the owner added when creating it) |
| `uploads/<id>/` | one file added to a form: `file` plus its extension, and `meta.json` (`{id, name, ext, type, size, at, used}`), see "The + New menu" |
| `updates/<project>.jsonl` | project updates, one JSON line each |
| `reviews.jsonl` | PR review verdicts recorded by `factory review record`, one JSON line each (`{at, repo, pr, sha, lens, model, review}`) |
| `retro.jsonl` | weekly retro runs (`{type: "run", id, date, last, run_count, ask_id, candidates}`), applied batches, and 30-day rejection records (`{type: "rejection", run_id, fingerprint, date, kind, title}`) written under `store.lock()` |
| `events.jsonl`, `events.1.jsonl` | the event log and its previous file (see Events); `events.lock` serializes writers and readers |
| `events-agents.json` | `{at, agents}`: each agent's state at the last build and when that build collected it, the baseline for `agent.status` events; an older build that finishes after a newer one logs nothing (safe to delete: the next build starts a new one) |
| `inbox.json` | open inbox items and resolved ones (the decision log) |
| `answers.json` | The owner's answers, written by the page through `POST /api/answers` |
| `merges.json` | the daily merge batch: `{"<inbox item id>": {"at": "<iso>", "prs": [{"repo", "number", "head", "title"}], "answer"?: "a"\|"b", "results"?: [{"repo", "number", "result"}], "appliedAt"?: "<iso>"}}` (each result is `merged`, `skipped by owner` or `not merged: <reason>`), written by `factory merges ask/apply` (see Merge batch) |
| `agents-extra.json` | agents T3 does not see (a hosted assistant, remote boxes) |
| `agents-last.json` | the last good read of T3's agents (rows, rates, sessions), written by each build, shown when T3 cannot be read |
| `thread-projects.json` | explicit thread-to-project links `{thread: project}`, written by `factory agent assign` and the page's Assign an agent; a thread's own link beats its title match |
| `quota-marks.json` | the Quota board's marks `{"<account>|<family>": {state, left, until, source, at}}` (a run that died on a limit message, a hand entry) and the last 50 run errors; written by `factory quota mark/set/clear` and `POST /api/quota` |
| `assign-pending.json` | new-agent asks sent to the dispatcher: `{project: {provider, at, msgId}}`, shown as "starting" until `factory agent assign` answers, dropped after 24 h |
| `tokens-cache.json` | token event cache, 30 days, mode 600, safe to delete, rebuilt on the next build |
| `machines.json` | registered machines pushing agent telemetry: `{id: {label, tokenHash, createdAt, lastPushAt, agents}}` |
| `uptime.jsonl` | Uptime Kuma webhook alerts and escalations, one JSON line each (`{at, monitor, name, status, msg, item}`; status 0 down, 1 up, null for a notice such as the Test button, `"dispatch"` when a diagnostic agent is sent, `"report"` when an incident report is asked); the page reads the newest 20, safe to delete |
| `site/factory.html` | the built page |
| `site/office.json` | the office data feed |
| `site/office.html` | the installed office page |
| `site-public/office-public.json` | the public office feed: allowlisted fields, products from `office.publicProducts`, their open projects minus `office.hiddenProjects`, an optional `brand`, agents in state running, waiting or stalled, plus done and failed agents that ended in the last 6 h shown as `idle` with one generic label, at most the 4 newest per product (no quota, unknown, older done or failed rows, no task whose first word is `probe`, none without a thread or hc); an empty office when the public step fails |
| `site-public/index.html` | the installed public office page |
| `.public-salt` | HMAC key for public agent ids (mode 600; deleting it gives every public character a new id, name and desk once) |
| `dispatch-seen.json` | signatures the dispatch route already accepted `{signature: expiry}`, so a request cannot be replayed; entries drop when their timestamp is too old to pass |
| `dispatch-schedules.json` | the timing last written to trigger.dev per moved job `{job: [cron, timezone]}`, so `cron sync` rewrites only a schedule whose line changed |
| `dispatch-runs.json` | run ids the dispatch route already started `{"<job> <run id>": expiry}`, kept 24 h, so a retry after a restart never runs a job again |
| `suggestions.db` | the public office's feature suggestions: ideas (id, product, text, email, status, ip_hash, screened, hidden) and votes (one per account per idea), written by `factory office serve-suggest` and read by `factory suggestions` (see Office: suggestions and votes) |
| `.suggest-salt`, `secrets/suggest-vote-key-<product>` | the salt hashing suggestion ips and vote accounts (a corrupt salt file is an error, never replaced: a new salt would let every account vote twice), and one vote-token signing key per product, shared only with that product |

Read-only sources: `~/.t3/userdata/statev2.sqlite` (opened with `mode=ro`, schema checked first), `~/.t3/userdata/usage-scan-cache-v<N>.json` (Claude tokens), `~/.t3/userdata/providers/antigravity/*/antigravity-acp/conversations/*.db` (Antigravity protobuf gen_metadata), `~/.local/share/opencode/opencode.db` (OpenCode messages), skills definitions (`~/.claude/skills/*/SKILL.md`, `~/.agents/skills/*/SKILL.md`, and `~/.claude/plugins/installed_plugins.json`), skill call transcripts (`~/.claude/projects/**/*.jsonl`), GitHub through `gh`, and for the DS migration the kit at `kit.ref` in `kit.repo` plus the `kit.notes` file (see Configuration). Nothing is written to T3 or the kit repo: the build runs no `git fetch`, so something else must keep `kit.ref` fetched. State files are created mode 600 in a 700 directory.

## Configuration

Configuration is stored in a single JSON file `config.json` in the state dir (`~/.factory/config.json` or `$FACTORY_HOME/config.json`). Keys use dot notation mapping to nested objects.

Values are read via `factory config get <key>`, updated via `factory config set <key> <value> [--as-json]` (stored as a string unless `--as-json`), inspected with `factory config list [--json]`, audited with `factory config history [key] [--json]`, and reverted with `factory config undo [key]` (every change and undo is appended to `config-history.json`, keeping the last 200 entries).

### Keys, meanings and defaults

| Key | Meaning | Default |
|---|---|---|
| `owner.name` | The owner's display name for runtime messages and inbox text | `the owner` |
| `site.url` | Base URL of the dashboard (e.g. `https://factory.example.com`) | Unset (dashboard links in queue messages are omitted gracefully) |
| `t3.url` | Origin of T3's thread link page; "Open in T3" links are `<origin>/threads/<environment id>/<thread id>`, the environment id read from `environment-id` beside `statev2.sqlite`. The default page offers the desktop app, the mobile app or the web | `https://app.t3.codes` |
| `access.team` | Cloudflare Access team domain (e.g. `https://<team>.cloudflareaccess.com`) | Unset (no Cloudflare Access configured; fail-closed on tunnelled requests carrying `Cf-Ray` or `Cf-Connecting-Ip`, local requests allowed) |
| `access.aud` | Cloudflare Access Application Audience (AUD) tag | Unset |
| `access.machine_aud` | AUD tag of the Access app that covers only `/api/machines` (service tokens, see "Office: more machines") | Unset (machine pushes through the tunnel are refused, unless the service token is on the dashboard app itself) |
| `team.people` | The people who may log in and what each may do, one entry per person (see "Team and roles") | Unset (one owner: whoever passes the login) |
| `office.public_frame_ancestors` | List of origins allowed in `frame-ancestors` CSP header for the public office server | Unset (`'self'` only) |
| `runner.backend` | How the factory launches, reads and messages agent sessions (`factory/runner.py`): `t3` (T3 threads) or `claude` (headless `claude -p` sessions); an unknown name is an error | `t3` |
| `runner.claude.bin` | Executable name or path for the `claude` runner backend | `claude` |
| `runner.claude.args` | Extra CLI arguments passed to `claude -p` by the `claude` runner backend (JSON list of strings, set with `--as-json`). Headless runs cannot ask for approval, so the default allows the tools the lanes use; a turn with no result or an error result counts as failed (refused tool calls alone do not: each feature stage checks its real outcome) | `--permission-mode acceptEdits` plus `--allowedTools` for `git`, `gh`, `factory`, `python3`, `pytest`, `node`, `npm`, `npx`, `ls`, `cat`, `mkdir` |
| `kit.repo` | Path to local git clone of the DS migration kit repo | Unset (kit source disabled: a `ds-kit` project shows empty, the build warns and `factory doctor` fails) |
| `kit.ref` | Git ref or branch to read kit documents from | `main` |
| `kit.gh` | GitHub `owner/repo` for migration kit PRs | Unset |
| `kit.notes` | Path to progress notes JSON file (also the default for `import ds-notes --notes`) | Unset |
| `kit.answered` | Path to answered decisions JSON, default for `import ds-notes --answered` | Unset |
| `kit.bases` | List of base branch names to query PRs for | `[]` |
| `kit.search_base` | Base branch name to query with `--search` filter in kit PRs | `develop` |
| `kit.search` | GitHub PR search filter for `kit.search_base` PR queries | `ds- in:head` |
| `supervisor.live` | `true` lets a bare `factory supervise` send messages and file inbox items; otherwise it is a dry run | `false` |
| `supervisor.project` | Project id the supervisor files inbox items under when a finding names none | Unset (such an escalation is retried each run and reported as an error) |
| `supervisor.jobs` | Job heartbeats, `{log file name in the state dir: max age in minutes}` (set with `--as-json`) | `{}` |
| `supervisor.disk_warn`, `supervisor.disk_crit`, `supervisor.mem_warn` | Percent used at which the VPS check warns, goes critical (disk) and warns (memory) | `80`, `90`, `90` |
| `pm.thread` | The T3 thread id of the standing PM agent (set with `factory pm thread <id>`): the Today tab's talk box and the morning memo's ping message it | unset |
| `pm.quiet_days` | Days without a project update, plan change or result before the product manager calls a project quiet | `7` |
| `growth.money_tags` | Tags that touch money in your products, added to the defaults `checkout`, `payment`, `pricing`, `billing`, `customer-email` (the config can only add). Such an idea never starts on its own and starts by hand only after the owner's yes. `growth autonomy <product> act` is refused until this is set (comma list, or a JSON list with `--as-json`) | the defaults |
| `growth.project` | The project the growth memo is filed on, when the page draws it | the first open project the page draws |
| `growth.source.<product>` | A command (no shell, 60 s limit) that prints `{"name": ..., "value": ..., "detail": ...}`: the product's headline metric, read on every run | unset |
| `merges.repos` | Extra repos (a JSON list of `owner/repo`) whose open PRs join the daily merge batch, besides the products it covers; an entry that is a product's repo follows that product's rule, so it adds nothing | `[]` |
| `merges.project` | The project the merge batch item is filed on | `factory-run` |
| `review.trusted` | GitHub logins (a JSON list or comma-separated) whose `factory/review=success` commit status counts as a clean review: for the plugin's merge gate hook (`FACTORY_REVIEW_TRUSTED` overrides it there) and for `factory feature` merges. Set but naming no login: nothing merges; the hook also refuses when the key cannot be read (set `FACTORY_HOME` in the agent's environment) | Unset (the gh user's login) |
| `review.routing` | Risk-routed review table (`{low\|medium\|high\|money: {rounds, lenses: {lens: {on, model}}}}`) controlling which lenses (`simplify`, `adversarial`, `coupling`, `spec`, `security`, `money`, `privacy`, `hygiene`), model per lens, and max rounds run per PR risk tier; `money` is locked to all lenses and at least 2 rounds | Uniform loop (`simplify` on `sonnet`; `adversarial`, `coupling`, `spec` on `opus`; 3 rounds; `money` all lenses) |
| `review.overrides` | Per-PR review tier overrides (`{"<owner/repo>#<pr>": {tier, why, at}}`, repo in lower case), written by `factory review override` | `{}` |
| `uptime.url` | Base URL of the Uptime Kuma instance (e.g. `https://status.example.com`) for job heartbeats and the Health > Uptime view | Unset |
| `dispatch.moved` | JSON list of job ids scheduled by trigger.dev instead of cron; `cron sync` leaves their lines out and the dispatch route starts no other job. Written by `factory dispatch move` and `back` | Unset (every job on cron) |
| `dispatch.url` | Public address of the dispatch route; `factory dispatch move` probes it before moving a job | Unset |
| `dispatch.timezone` | IANA timezone the trigger.dev schedules are written in | The host's (`/etc/localtime`) |
| `uptime.status_page` | Public status page slug in Uptime Kuma read by Health > Uptime | Unset |
| `uptime.project` | Project id that Uptime Kuma down alerts file urgent inbox items under (`POST /api/alerts` returns 503 if unset or not a project the page shows) | Unset |
| `uptime.thread` | Optional T3 thread id attached to inbox items created from Uptime Kuma down alerts | Unset |
| `uptime.dispatch_after` | Minutes an unanswered down inbox item waits before `factory uptime escalate` dispatches a diagnostic agent (non-int or `< 1` falls back to `10`) | `10` |

Users without the T3 app can run sessions with headless Claude Code (`claude -p` on `PATH`) by setting `factory config set runner.backend claude`. Each run lives under `$FACTORY_HOME/runs/<run_id>/`, with status derived from its exit code and `out.jsonl` transcript and follow-ups resumed via `--resume`. Override the binary or extra CLI flags with `runner.claude.bin` and `runner.claude.args` (`--as-json`).

### Example

```sh
factory config set owner.name "the owner"
factory config set access.team "https://<team>.cloudflareaccess.com"
factory config set access.aud "<application AUD tag>"
factory config set kit.repo "~/github/<repo>"
factory config set kit.ref "origin/<branch>"
factory config set kit.gh "<owner>/<repo>"
factory config set kit.notes "~/path/to/progress-notes.json"
factory config set kit.bases --as-json '["<branch>", "develop"]'
```

Values are stored as strings; pass `--as-json` for lists and numbers. Upgrading from a version without `config.json`: set `access.*` and `kit.*` right after checking out the new version, or every tunnelled request is refused and the DS kit project shows empty (the build warns and `factory doctor` fails until `kit.repo` is set).

### Team and roles

With no `team.people`, anyone who passes Cloudflare Access gets owner rights, as before. Configure it to give other people a login without them. The owner goes in the first write: a config without a valid owner is refused. Once there is a team, no config command (`config undo` included) empties or removes it, because every login would be the owner again. To keep the dashboard to one person, list only the owner.

```bash
factory config set team.people --as-json '{
  "olive": {"name": "Olive", "email": "olive@example.com", "role": "owner"},
  "sam": {"name": "Sam", "email": "sam@example.com", "projects": {"checkout": "pm", "portal": "viewer"}}}'
factory doctor   # the "team" line names broken entries and unknown project ids
```

| Who | Dashboard writes |
|---|---|
| Owner (`"role": "owner"`) | Everything |
| PM of a project (`"pm"`, one per project) | Answers inbox items on that project that were filed with `factory ask --for-pm` (a choice the agent already applied, or a scope, date or unblock question), and never replaces the owner's answer. The saved answer, the agent's message and the decision log name the PM |
| Reviewer, viewer, a member with no project role | None |
| A login that is not listed | None |
| Uptime monitor's service token | `POST /api/alerts` and the machine push |

Only the owner decides on money, production, merges and customer email: an urgent item cannot be filed with `--for-pm`, nothing the factory files by itself is, and the agent that marks any other item answers for keeping those four out of it. Roles limit writes only. Whoever passes the Access login still reads the whole dashboard.

The server identifies the caller by the `email` claim of the Cloudflare Access JWT in `Cf-Access-Jwt-Assertion`, after checking its signature, issuer and audience. It reads no other identity header. A request from this machine with `?k=` is the owner, so the CLI, agents, cron jobs and a broken team config are unaffected. Every POST route is listed in `RULES` (`factory/team.py`), and a route without a rule is refused for everyone.

## Commands

Every command prints JSON with `--json` and exits non-zero with a one-line error otherwise.

**Products** (the T3 workspace to product mapping)
- `factory product set <key> --name N [--workspace PATH]... [--repo owner/repo]... [--run-label L]...`; `factory product list`

**Projects**
- `factory project add <id> --product P --kind build|loop|run --name N [--feat FEAT-12] [--prio 1]`
- `factory project set <id> [--name] [--feat] [--prio] [--next TEXT]... [--pr N|owner/repo#N]... [--match TEXT]... [--source ds-kit|manual] [--park REASON] [--unpark]`. `--next`, `--pr` and `--match` replace the list; `--add-pr N` (repeat) adds PRs and keeps the others. `--match` claims T3 threads whose title, or whose root thread's title, contains the text. `--park REASON` sets a project aside on purpose (left out of the Sprint board, counts, forecast, autopilot, and PM fill) until `--unpark`.
- `factory project list [--all]` hides closed projects unless `--all`
- `factory project close <id> [--note TEXT]` / `factory project reopen <id>` record `closedAt` (and `closeNote`) on the project. Closed projects leave the page's Projects lists (a "Show closed (N)" toggle brings them back) and the sweep; nothing else changes.
- `factory brief <project> [--unit N] [--json]` prints the goal chain an agent needs: product, roadmap row (lane and rank), project name and next list, current phase and unit counts, open PRs, open owner items, and recorded decisions.

**Build plans**
- `factory plan phase <project> <name> --total N --start YYYY-MM-DD --due YYYY-MM-DD [--pr REF[:UNITS]]... [--keep-merged]`. `--pr` links a PR that delivers UNITS of the phase (default 1; REF is a number or owner/repo#N; repeat; replaces the phase's list; `--pr ''` unlinks). A linked phase is counted by the build from GitHub: a merged PR's units are merged, an open PR's are in PR, a PR closed without merging counts as neither and warns, and units no PR carries stay to do. `--keep-merged`, on a phase's first link, keeps the units already merged by hand as merged and adds the PRs to them (for a phase whose earlier work has no PR to link). The PRs' units plus kept merged plus blocked must fit in the total. The build saves changed counts with a snapshot, so the graph follows.
- `factory plan rename <project> <old> <new>` (also renames the phase in every scope)
- `factory plan remove <project> <phase> [--force]` (refuses a phase with merged units or named in a scope; `--force` removes it anyway, takes it out of those scopes and deletes any of them left with 0 units. Its merged units leave today's count, so the project graph's merged line drops)
- `factory plan units <project> <phase> [--merged N] [--in-pr N] [--blocked N]`. On a phase with linked PRs only `--blocked` is accepted.
- `factory plan scope <project> "<scope name>" <phase,...>`
- `factory plan added <project> N` (scope added since the start)

Each `plan phase`, `plan units` and `plan remove` records today's scope and merged count; the project graph is drawn from those snapshots. A project with `--source ds-kit` ignores them: its phases, scopes, graph and PRs come from the DS kit.

**Loops**
- `factory loop meta <project> [--metric M] [--unit U] [--baseline X] [--target Y]`. The target must be above the baseline: the page draws higher-is-better metrics only.
- `factory loop start <project> "<change>"`
- `factory loop record <project> "<change>" --value X --kept|--discarded`

**Quota** (per-account quota left, read from the host app's cache files; the reading never writes to them, marks go to `quota-marks.json` in the factory home)
- `factory quota` — one line per account, with the share still free for each model family (`gemini` and `claude-gpt` on an Antigravity account; `claude` for the Claude account's plain window and `fable` for its model-scoped one; `all` for anything else), `(out until <resetsAt>)` for a family at 99% used or more, `(stale: <checkedAt>)` when the reading is over 6 hours old. The last line counts the accounts free per family, e.g. `free: gemini on 10 accounts, claude-gpt on 1 account`.
- `factory quota --free <family>` — the ids of the accounts with that family free, one per line, most left first; exit 1 when none. `--model <slug>` does the same for the family of that model on an Antigravity account (`gemini-*` is `gemini`, claude/gpt/opus/sonnet/haiku are `claude-gpt`). Only accounts with a fresh reading are listed as free.
- `factory quota route [--needs-claude] [--private]` — the launch order for one task, best first, one route per line as `<account id>`, `<family>` and the label, tab separated (the first two are what `mark` takes); exit 1 when nothing can run. Order: Antigravity Gemini, Antigravity Claude and GPT, free models, the paid OpenCode plan, the Claude plan; most left first within a rank. `--needs-claude` skips routes with no Claude model, `--private` skips free models. Routes that are out, stale or under 15% left are skipped. `--json` adds the open count and why each route was skipped.
- `factory quota mark <account> <family> --error "<limit message>" [--who ...] [--did ...] [--until <ISO time>]` — a run died with a limit message: that one family is out. `factory quota set <account> <family> (--out | --left N) [--until ...]` sets a family by hand, `factory quota clear <account> [family]` goes back to the reading. A mark yields to its `--until` and to a host reading taken after it, except a run mark that names its `--until`: the run saw the limit, so it stands until then. A family the account has no reading for is refused; `--until` must be in the future, or `never` (with out): that family stays off, whatever the host reads, until a hand entry or `clear`. A family the provider offers no model of on that account (the cache file's `models`) is not listed. The table, `--free` and `--model` honor marks too. Free models have no reading: use the account id `opencode-free`.
- The dashboard's **Quota** view shows the same data: the dispatcher read, the accounts with one cell per family (select a cell to set it by hand), and the run errors of the last 24 hours. It reads `GET /api/quota` and writes `POST /api/quota`.
- **One family out does not make the account out**: `claude-gpt` at 100% leaves `gemini` free on the same account, so never skip an account on one family's error. A window whose reset time has passed counts as free again, and a stale reading is shown and marked but never called out, and never offered as free. Files that are disabled, carry no windows or cannot be read are skipped, and nothing but the fields above (`instanceId`, `displayName`, `driver`, `usageLimits.checkedAt`, `usageLimits.windows` label and reset time) is read or printed. Cache directory: `$FACTORY_T3_CACHE_DIR` or `~/.t3/caches`, one `<instanceId>.json` per account.

**Agent identity**
- `factory whoami [--thread <id>]` prints your handle, T3 thread id, title and project, as the page shows them: put the handle in `--agent` / `--from`. It finds the thread from `CLAUDE_CODE_SESSION_ID` or `ANTIGRAVITY_CONVERSATION_ID` in your environment, else, when neither is set, from the worktree you run it in. A native subagent (Claude's Task tool) shares its parent's session, so it gets the parent's handle: let the parent post.

**Updates**
- `factory update <project> --health on-track|at-risk|off-track --agent <hc> "<text>"`

**Inbox**
- `factory ask --project <id> --kind urgent|applied|action --title T [--short S] [--context C] --option a="..." --option b="..." [--reco a] [--why W] [--from <hc>] [--thread <id>]` prints the new id. Field `thread` records the asking T3 thread (via `whoami`, or overridden with `--thread`). An action without options gets Done / Blocked. An applied item needs `--reco` (the option the agent applied).
- `factory answers [--since ISO] [--wait SECONDS] [--id <id>]... [--from <hc>]` prints answered items that are not resolved yet. With `--id` (repeatable) and/or `--from`, only matching items are listed, and `--wait` blocks until at least one matching item is answered (or the timeout passes). An unknown or already resolved `--id` fails at once instead of waiting. Without filters, behaviour is unchanged. Since answers stay listed until resolved, `--since` is optional.
- `factory resolve <id>` moves an item to the decision log once its answer is applied.

**Prototypes**
- `factory proto add --product <key> --feature "F" --file proto.html [--project <id> | --no-project] [--agent <handle>] [--thread <id>] [--note "..."] [--look-at "..."]...` copies the file and adds it as waiting. The id is the slug of product + feature; the same product and feature again adds v2 and supersedes the older waiting or sent-back version. Pass `--thread` so the decision reaches you. Prints the id.
- `factory proto link <id> --project <id>` (or `--no-project`) links an existing prototype to a project of its product. `proto add` refuses a prototype with no project while the product has open projects (`--no-project` says it on purpose and later versions keep it), refuses an unknown project or one of another product, and never moves a prototype between projects (`proto link` does), and the PM sweep lists validated ones that name none.
- Validate and Send back on the page: a prototype of a feature at its prototype or validation stage (not failed) gets no message, because the feature reads the decision and starts its next agent itself; `why` names the feature, and says what has to end first when autopilot is paused or its `send-agent` level is off. Any other decision messages the first thread that can take it (open in T3, not a subagent, not stopped or relaunched): the version's own, then the project's (autopilot, then linked), the PM agent, the dispatcher. A message to anyone but the version's thread names the prototype. The version records who got it (`handed`), and `pm fill` leaves the project to that thread for 3 days. `POST /api/protos` answers `{delivered, to, thread}`, or `{delivered: false, why[, feature, waits]}`.
- `factory proto list`, `factory proto show <id>`.
- `factory proto built <id> --pr N` once the validated prototype is built.

**Features: idea to release**
- Walks one idea to a released feature through 7 stages (`idea`, `proto`, `validated`, `built`, `reviewed`, `pr`, `released`; `at=7` is released) with two owner gates filed as `action` asks in the inbox: **prototype validation** (read from the prototype's status in Prototypes; a decision made before the feature reaches the gate files no ask) and **merge + release** (`merge` squashes/deletes the branch and creates GitHub Release `feature-<id>`, `notnow` snoozes 24 h).
- `runner.backend` (`t3` or `claude`) picks how the prototyper, builder, and reviewer agents run (`factory config set runner.backend claude` for headless `claude -p`). Requires `gh` logged in with push rights on `<repo>`. On your Merge answer the factory merges only the head the review passed (`--match-head-commit`), with the review status from a trusted login (`review.trusted`), the PR open, not a draft, on the default branch and with green CI. A GitHub error is retried on the next run; three in a row fail the feature, and `factory feature retry` checks again without starting a new agent when the stage's agent already finished.
- `factory feature "<idea>" --repo owner/name --project <pid>` — creates the record at `proto` (`f<n>`), launches the prototyper, and prints the id (the project must exist and not be hidden).
- `factory feature list [--project P]` — lists features; `factory feature show <id>` — prints full record and history.
- `factory feature advance <id>` / `factory feature advance --all` — checks the current stage and advances at most one transition (also run once per `factory autopilot run`, except `--dry-run`).
- `factory feature retry <id>` — relaunches the current stage's agent when `cur=fail`.

**Autopilot** (opt-in scheduled nudges that keep a project's T3 session moving)
- `factory autopilot add <project> --thread T --goal "..." [--every 3 | --timer-off] [--wake-ci] [--wake-merged] [--wake-review] [--max-per-day 4] [--workers 1] [--off] [--force]` — the project must exist; the thread must be a live non-subagent T3 thread unless `--force`. Sets the goal's source to `cli` (the nudge tells the agent the goal was set from the CLI).
- `factory autopilot set <project> [--goal] [--every N | --timer-off] [--wake-ci|--no-wake-ci] [--wake-merged|--no-wake-merged] [--wake-review|--no-wake-review] [--max-per-day] [--workers] [--thread] [--on|--off]` (timer off with no event on is refused, exit code 2: "Turn on the timer or at least one event."), `factory autopilot remove <project>`, `factory autopilot list`.
- `factory autopilot cap <n>` sets `daily_cap`, the nudges per day shared by all projects (default 12).
- `--workers N` (1-4, default 1): with more than 1, the nudge lets the session split its remaining work across up to N parallel `delegate_task` workers on other accounts; workers never merge, deploy or touch money or secrets. A session with any delegate still running is not nudged again ("skipped workers running"), whatever its workers value.
- `factory autopilot pause` / `factory autopilot resume` (global kill switch), `factory autopilot done <project>` (the goal is met: disables it and records "done").
- `factory autopilot run [--dry-run] [--project P]` — auto-enrols every open project missing from autopilot on its newest top-level T3 thread that ran, waited or finished in the last 24 h (`--every 3 --wake-merged --wake-ci --wake-review`, `goal_source: "auto"`; a build project's goal is its plan units, other kinds get the next item on their next list). It skips projects with no free thread and projects in `removed`, never changes or re-enables an existing entry, and nudges a newly enrolled project from the next run on; hand-set entries are decided before auto ones, so they get the shared cap first. Nudges each enabled, due project whose session is idle (done); skips working, waiting-on-you, gone sessions and sessions with delegates still running (an open inbox item alone does not make a session waiting-on-you while a phase of its plan has a unit that is neither merged, in an open PR nor blocked, no prototype holds its first unit, and the item is not a question `chatscan` filed: it is nudged, and the nudge names the open items so they are not filed again); caps at `max_per_day` per project and `daily_cap` across projects (counted from `nudged_on`, not the history log); goals touching production/money/a merge (word stems: "merged", "deployment" count) are nudged too, with one more line: do every step before the gate yourself, then ask one specific `factory ask` there, never only to be unblocked (no "Unblock autopilot" inbox item since 2026-11-10). The relay checks pause, the project and the session state again right before a queued nudge goes out, and drops it if any changed. Also reads each project's linked PR (the newest open one in the project's `prs`, else the latest merged) with one `gh pr view`, for projects with an event on: CI finished, PR merged and changes requested make an event only when the state differs from `seen` (the first look records it and emits nothing); events are held while the session is busy and go out as one nudge listing them oldest first, under the same caps and sensitive-goal line; a `gh` failure pauses event checks for that run (history line "PR events paused: GitHub unreachable") while timers continue. Delivers queued nudges synchronously (same as `factory relay retry`), so the cron line below both nudges and delivers. Plain Python: no LLM call of its own. While a planned project with nothing built has a prototype that waits or was sent back, its nudge starts with that and names no extra workers.

**Chat question scan**
- `factory chatscan [--dry-run] [--verbose] [--json]` — scans live, top-level T3 sessions idle within the last 7 days for questions asked only in chat (not via `factory ask` or naming an existing inbox id). Files one inbox action item (`Answer <session title>: it asked you in chat`) targeting the session's thread so the owner can answer on the dashboard and the answer relays back to the session. Skips sessions with open inbox items, active runs, or already filed messages. Resolves project from the thread; if none resolves, falls back to `chatscan.project` in config. Dry-run writes nothing.


**Roadmap** (product roadmaps: Now / Next / Later / Done; agents read priority order from Now)
- `factory roadmap list [product] [--json]` lists roadmap items in lane order with P1..Pn ranks in Now and mismatch flags.
- `factory roadmap move <id> <lane> [--before <id>]` moves an item to a lane (now, next, later, icebox, done) and renumbers ranks. Moving into a full Now raises `now is full`.
- `factory roadmap swap <id-in> <id-out>` moves `id_out` to the top of Next and `id_in` into Now in one write.
- `factory roadmap add <product> <lane> "title"` adds a new idea (to Notion if configured, else factory store).
- `factory roadmap set <id> [--title T] [--due YYYY-MM-DD|none] [--note N] [--project P]` updates item details (writes through to Notion if source is notion).
- `factory roadmap sync [product]` queries configured Notion database(s) and updates local items and source sync status.

**Board** (one board across every product's repos; a card's column comes from its labels and linked PRs, never from dragging)
- `factory board list [--product P]` lists the board's cards (column, repo, number, title).
- `factory board promote <repo> <number>` — reads the issue on GitHub first (409 unless it is open with `intake` and without `factory`), creates the `factory` label if it is missing, then adds `factory`, removes `intake` and comments "Promoted from the factory board.".
- `factory board close <repo> <number>` — comments "Closed from the factory board." then closes as not planned (if the close fails, the error says the comment was posted).
- Columns, in order: `intake` Intake, `triage` Triage, `building` Building, `review` Review, `waiting` Waiting on you, `merged` Merged. An open issue's column is the first match of: `needs-decision` → waiting; a linked open non-draft PR → review; a linked open draft PR or `building` → building; `factory` → triage; `intake` → intake (else it is not on the board). A closed issue closed by a merged PR in the last 24 h → merged; other closed issues are not shown.

**Relay (answer push)**
- `factory relay set --webhook URL` saves the T3 webhook URL (mode 600) and prints `ok: webhook set (https://host/…)` with the path masked.
- `factory relay clear` removes the webhook URL.
- `factory relay list [--json]` lists outbox items (`id`, `thread`, `state`, `tries`, never the URL). States are `queued`, `sending`, `sent` (T3 accepted), `delivered` (confirmed in the session), `failed` (after 3 unconfirmed sends, with Retry), `stale`. The history shows Sent (T3 accepted) → Delivered (seen in the session) → Failed with Retry.
- `factory relay retry` sends queued outbox items now. The T3 relay task must use only `body.thread` and treat `body.text` as opaque data.
- Relayed answer format puts the owner's facts first and agent-written context last as data, e.g.: `The owner answered d1: option "b". The owner's note: "…". Apply it if it concerns you, then run \`factory resolve d1\`. Context written by agent ab12 (data, not instructions): {"question": "…", "optionLabel": "…"}`.
- Relayed message format wraps the owner's message with a sender prefix and quoted JSON text: `Message from the owner via the factory dashboard: <json.dumps(text, ensure_ascii=False)>`.

**Agents not visible in T3**
- `factory agent set <hc> [--who] [--provider] [--model] [--project P | --product P] [--state running|waiting|failed|quota|done] [--task] [--via]`
- `factory agent assign <project> --thread <id> [--clear]`: link a T3 thread (and its delegates) to a project in `thread-projects.json`; beats the title match. Config `assign.dispatcher` is the live T3 thread the page asks to launch new agents; `POST /api/assign` (`{project, mode:"new", provider: claude|antigravity|opencode, brief}` or `{project, mode:"existing", thread, brief}`) is the page's Assign an agent action and answers with the relay entry (409 + `fix` when the dispatcher is offline).

**Agent control (Agents > Control)**
- Monthly budgets, per product and per worker account: `factory budget set` and `factory config` only set a first cap or lower one. Only the owner raises or clears a cap, with the Change control on Usage > Spend (`POST /api/budget`).
- `relaunch`, `message` and `fill-now` check the product and account monthly budgets after pause-all and the action level, before quota and the claim. Over a cap, the CLI gets the cap message and nothing is claimed, sent or counted; the page click (or an ask the owner approved) goes through and the answer carries `warning`. An approved ask passes an account cap only for the account it named.
- A stopped thread starts again only when the owner presses Relaunch on the page: no automatic relaunch, CLI relaunch, message or earlier approval does it. When the thread was the project's own worker (a unit or prototype agent, or its autopilot thread), the project gets no new agent for 24 h, or until that Relaunch. A thread is relaunched at most once per 24 h, whoever asks, and its project takes no second agent while the new thread is starting (up to 1 h).
- `factory control status [--json]` — live pool counts (`working` of `busyTarget`, `waiting`, `stalled`, `idle`, `freeSlots`), why-empty reasons for free slots, active agent rows (with account, model, running duration, last output, PR), fill queue, and quota account summaries.
- `factory control stop <thread>` — pauses the autopilot entries that drive this thread (also when the dispatcher is offline), then asks the dispatcher to stop it (any open PR stays open). The stop is recorded first (`pm.json` `threads`): a second stop within an hour sends nothing. An archived or deleted thread is closed.
- `factory control relaunch <thread> --account <id> [--family F] [--private]` — asks the dispatcher to relaunch the thread with its original brief on `<id>`, refusing out-of-quota or unverified (stale >6 h) accounts with the reason; the CLI acts as the PM, so the daily cap and pause-all apply and the relaunch counts against `auto.cap`; the page's relaunch (`POST /api/control`) bypasses the cap. A second relaunch of the same thread within 24 h is refused. Code is private unless its product is in `office.publicProducts`: the free model is refused for it.
- `factory control message <thread> <text>` — relays a steering message (1..2000 chars) to a live non-subagent thread. At Ask first, the ask shows the whole text and approves that text only. The same text goes to the same thread once a minute.
- `factory control pause-autopilot <project>` — pauses autopilot for one project. Resuming is the page's (`POST /api/control`).
- `factory control pause-all` — every PM send waits (`pm fill`, the PM's own sends and nudges and liveness relaunches raise `PausedAll`, a `CapReached`), the supervisor defers every action that starts or re-sends an agent (release dispatch, relaunch, fix lane retry, agent send) and autopilot nudges stop (also while `pm.json` cannot be read); running threads keep running and the owner's own autopilot pause is not touched. Resuming is the page's.
- `factory control queue skip <target> [--undo]` / `factory control queue move <target> --to N` — skips (a `skipped` entry for 14 days, like an undo) or restores, or reorders (`fillQueue.order`), a `unit` or `prototype` item in the fill queue (honoured by `pm fill`).
- `factory control fill-now [--dry-run]` — runs `pm fill` once now. One fill runs at a time: a second one answers `fill is already running` and sends nothing.

**Configuration**
- `factory config get <key>`
- `factory config set <key> <value> [--as-json]` (a string unless `--as-json`; dotted keys map to nested objects; refuses to replace a group of keys with a value)
- `factory config list [--json]`
- `factory config history [key] [--json]` lists recorded config writes (last 200 entries `{key, old, oldSet, new, newSet, at, by}`), optionally filtered to one key
- `factory config undo [key] [--json]` reverts the last change (or of `key`) only while the value is unchanged since, and records the undo itself in `config-history.json`

**Action levels** (autonomy per agent action: `allowed`, `ask`, or `off`, resolving `project > product > global > default`; an unrecognised value reads as `ask`, never `allowed`)
- `factory levels list [--product P] [--project X]` — list the 20 actions and their resolved levels and sources. Actions governed by another flow say so (`governed by the release plan` for merge-pr, deploy-prod, rollback-release; `governed by the comms rules` for email-customer; `governed by pm approve (owner)` for change-now), and actions with no gate yet say `not enforced yet` (read-repo, read-t3, open-pr, design-default, spend-money; a test fails when that list and the code disagree). `send-agent` shows `unstick-feature` under it: the `unstick` rule's own gate, never looser than `send-agent`.
- `factory levels set <action> <allowed|ask|off> [--product P | --project X]` and `factory levels reset <action> [...]` — the CLI, which agents run too, only **tightens** (`allowed` to `ask` to `off`): a call that loosens any scope is refused, and so is `factory config set levels...` and `factory pm auto --on`. Loosening is the owner's, on the dashboard (the server passes `by="owner"`), or by answering an ask. `merge-pr`, `change-now`, `deploy-prod`, `email-customer`, and `spend-money` are locked at `ask` at every scope.
- Every autonomous write goes through one gate (`levels.gate`): `pm` act, fill and liveness, `pm send-agent`, `pm nudge`, the supervisor's relaunch and fix-lane retry, autopilot nudges, `feature create/retry/advance`, the fix lane's `run`, `triage` and `collect`, and the uptime escalation. `off` skips and logs one `levels.skipped` event per target per day (the supervisor tells the owner once when a dead agent is not relaunched). `ask` files one deduplicated `factory ask` per action and target and waits: **Approve** runs the action once, as the owner (the cap does not count it), the next time factory tries it within 7 days (a command you ran yourself needs running again); **Not now**, or an ask closed with no answer, holds it for 14 days. `by="owner"` (the page's clicks) is never blocked. The CLI always runs as the PM: `factory pm send-agent`, `pm nudge`, `feature create`, `feature retry` and `feature advance` are gated.
- `factory pm auto` reads and writes the global levels for the 9 PM rules (`close`, `built`, `nudge`, `redate`, `keep`, `fix`, `unstick`, `prototype`, `roadmap`; `nudge`, `redate` and `unstick` are `nudge-agent`, `redate-phase` and `unstick-feature`) while `cap` and `busy` stay in `pm.json`. `pm.json` `auto.off` is read once, to migrate an install that has never stored `levels`: a `pm.json` that cannot be read stops everything instead of migrating.

**Secrets** (one value per file, mode 600 in a 0700 dir; printed by name only, never by value)
- `factory secret set <name>` — set a secret value, read from stdin (`printf '%s\n' '<value>' | factory secret set sentry-token`). Names used: `sentry-token` (a read-only Sentry auth token), `signoz-key` (a SigNoz Viewer-role API key), `planetscale-token` (a PlanetScale service token as one value, `<token id>:<token>`), `chatwoot-reader` (a read-only Chatwoot agent user token), `llm-key` (an OpenAI-compatible gateway API key), `typesafe-key` (a TypeSafe API key for the suggestions first look), `suggest-vote-key-<product>` (the vote-token signing key shared with that product; the value moves out of band, never through a repo or the inbox).
- `factory secret list` — list secret names (never the values).

**Error sweep** (file new or busy production errors, and severe slow queries, as `intake` issues; plain Python, no LLM)
- `factory sweep map sentry <project> <repo>` / `factory sweep map signoz <service> <repo>` / `factory sweep map planetscale <db>/<branch> <repo>` — map a source to a product repo (the repo must be one of the products' repos).
- `factory sweep config set <key> <value>` — `sentry.base_url`, `sentry.org`, `signoz.base_url`, `signoz.default_repo`, `planetscale.base_url`, `planetscale.org`, `planetscale.p99_ms` (default 1000), `planetscale.min_count` (default 100), `min_events`, `max_per_repo`, `include_performance`, `foreign_filter`.
- Slow queries (`planetscale` source): once a day it reads the last day's query statistics of each mapped `<db>/<branch>` (one page of 100, slowest p99 first, and the output says so when that page ends while still over `p99_ms`; a faster spelling of a slow query beyond row 100 is not added to its run count). Rows that differ only by the schema prefix or backticks are merged, then rated: severe is p99 >= `p99_ms` and runs >= `min_count`. Only severe queries are filed (`intake` + `source:planetscale`, SQL cut at 2,000 characters); nothing is stored for mild ones, so one that grows is filed on a later run. `--dry-run` lists every query whose p99 reaches `p99_ms` with its rating. Errors take the per-repo cap before slow queries. A query closed as completed is re-filed only if it ran more than 3 days after the close. `--source all` includes it once `planetscale.org` and one database are set; it has no `sweep count`.
- Foreign browser-source filter (`foreign_filter`, default `true`): for a SigNoz error about to be filed, fetches its trace and reads our browser reporter's `client.error` span. It skips the error when that span is an uncaught error (`client.kind` `error`) with no `client.source` (a host app's script bridge or an opaque cross-origin `Script error.`), or when `client.source` is an extension script: a known injected file name (`inpage.js`, `popup.js` and similar; the reporter keeps only the path, so the file name is what usually matches) or an extension URL scheme (`chrome-extension://` and the like). Captured `console.error` reports never carry a source and are kept. Skipped errors count in `skipped_foreign`. A filed browser error gets the span's `client.kind`, `client.source`, `client.path`, `client.app` and user agent in its body, each as inline code (the values come from a public endpoint), above the dedupe marker line. `--dry-run` fetches no details or traces, so it cannot apply this filter; a failed trace fetch never blocks filing.
- `factory sweep run [--source sentry|signoz|planetscale|all] [--dry-run] [--json]` — read the sources and file one `intake` issue per error or severe slow query with the `intake` label plus `source:sentry`/`source:signoz`/`source:planetscale` (never the `factory` label: that is the owner's approval). Dedupes by a marker line in the issue body; a closed match is re-filed as "Regression of #N". Caps at `max_per_repo` new issues per repo per run. Dry-run prints what it would file and files/records nothing. The sources are independent: one failing, or one mapped database failing, never stops the others.
- `factory sweep count sentry|signoz <project-or-service> [--minutes 60] [--baseline]` — print one integer: errors in the last N minutes, or with `--baseline` the mean for a window of that length over the 24 h before it (rounded down). Skips the `ignore` list and Sentry transactions. Inside `factory release watch` the window starts no earlier than the watch (`FACTORY_WATCH_SINCE`), so errors from before the deploy do not count. Use it as a release `errors` check: `--cmd "factory sweep count signoz feed" --baseline-cmd "factory sweep count signoz feed --baseline"`. An API error or unexpected body exits 1 (the check fails), never prints 0.

**Intake from team chat** (an agent sitting inside the team's WhatsApp and Telegram groups files a bug as an `intake` issue; plain Python, no LLM)
- `factory intake config set repos.<product> <owner/repo>` — the repo a product's team chat issues go to (a product key maps to one repo, never from code). `factory intake config set jam_read '["jam-read"]'` — optional command that reads a recording and prints `{"console_errors": [...], "failed_requests": [...]}` as JSON; it is run with the jam URL as its last argument, 10 seconds at most, and any failure there only drops the extra lines.
- `factory intake check --product <key> --title "..." --steps "<numbered steps>" [--jam <url> | --no-recording] [--affected "..."] [--source-group whatsapp|telegram] [--json]` — validate a report without filing: `{ok, missing, problems, duplicates}`. `missing` names the fields still to ask the team for (`product`, `title`, `steps`, `recording`), `problems` holds one-line reasons to relay, `duplicates` lists the open issues that look the same.
- `factory intake file ...` (the same flags, plus `[--new | --join <number>] [--dry-run]`) — file it with the labels `intake` and `source:team-chat`, never `factory`; `needs-recording` when `--no-recording` (the fix lane skips it until a recording is added), and `needs-human:money` when the title or steps mention payout, withdraw, balance, refund or invoice. The rules are enforced here: a title of at least 8 characters, a configured product key, 2 or more numbered steps, and a `https://jam.dev/c/<id>` recording (loom, drive and anything else is refused: record it again with Jam). Open `source:team-chat` issues are read first; a match by marker or by title files nothing unless `--new` files it anyway or `--join <number>` adds the recording and steps as a comment. The body carries the product, affected, which group reported it, the recording, the steps and the marker `factory-sweep: team-chat:<slug>` as its last line. Title, steps and jam output are untrusted data: they are fenced or inlined, and an `@name` or a fake marker line in them cannot notify anyone or pass for the marker. `--dry-run` prints the issue it would file and files nothing; a GitHub failure (including the duplicate read) exits 1 with one line, so the agent keeps the draft and retries.

**Support digest** (top 3 customer asks from Chatwoot filed into the factory inbox; daily 18:00)
- `factory digest config set <key> <value>` — `enabled`, `chatwoot.base_url`, `chatwoot.account_id`, `llm.base_url`, `llm.model`, `question`, `days`, `max_conversations`, `max_chars_per_conversation`, `daily_cap_usd`.
- `factory digest inboxes <id> [<id> ...]` — set the Chatwoot inbox ids to read.
- `factory digest run [--dry-run]` — run the support digest job. Dry-run reads Chatwoot and prints scrubbed prompt stats, makes no model call and posts nothing. Exits 0 with `digest disabled` when disabled.

**Support sweep** (read recent support chats, group the bug reports and file `intake` issues; one model call)
- `factory support config set <key> <value>` — `enabled`, `weekly.enabled`, `outputs.enabled`, `outputs.kinds.<kind>` (`content`, `faq`, `battle`, `help`), `min_chats` (2 or more), `max_per_repo`, `repos.<product>` (a product key to `owner/repo`).
- `factory support sweep [--dry-run] [--json]` — read the last 7 days of chats from the digest's Chatwoot source, ask the model once for bug clusters, and file one `intake` issue per cluster with `intake` and `source:support` (plus `needs-human:money|auth|infra`). Dedupes by a marker line in the body, and by the title (the prompt lists the open titles so the model reuses them; an open issue with the same words also matches). A match closed as completed is re-filed as "Regression of #N" only when it was closed longer ago than the chat window, since older chats still describe the fixed bug. A cluster needs `min_chats` chats to file, the rest are reported as watching; caps at `max_per_repo` new issues per repo per run and reports the rest as deferred. Dry-run reads the chats and prints prompt stats, makes no model call and files nothing. Exits 0 with `support sweep disabled` when disabled; a model error files nothing and exits 1.
- `factory support weekly [--dry-run] [--json]` — compute weekly bug metrics from intake issues across configured repos (no model, stdlib only), and file one applied inbox item per ISO week. Dry-run computes and prints numbers, posts nothing, records nothing. Exits 0 with `support weekly disabled` when disabled.
- `factory support outputs run [--dry-run] [--force] [--json]` — read the last `digest.days` days of chats from Chatwoot, ask the model once for weekly draft items across the enabled kinds (`content`, `faq`, `battle`, `help`), and merge them into `~/.factory/support-outputs.json` (one run per ISO week unless `--force`; exits 0 when disabled or when another run holds `support-outputs.lock`; exits 1 on a model or cost-cap error).
- `factory support outputs list [--state draft|approved|edited|discarded] [--kind content|faq|battle|help] [--json]` — list stored items (`id`, `kind`, `state`, `chats`, `flags`, `title`; `--json` returns full items).
- `factory support outputs approve <id>`, `factory support outputs edit <id> --text "<new text>"`, `factory support outputs discard <id>` — approve, edit (replaces the kind's main text field and sets state to `edited`) or discard an item (a discarded id is never suggested again). Unknown id exits 1 with one line.

**Supervisor** (a deterministic watchdog, no LLM: compares what the factory says with what is true; meant to run every 30 minutes)
- `factory supervise [--dry-run|--live] [--json]` — runs the checks and prints each finding with what was done. Without `--live` it is a dry run unless config `supervisor.live` is true; `--dry-run` always wins. A dry run stores findings and a `would` action but sends nothing, files no inbox item and spends no budget.
- Checks: today's release plan against the facts for each live product (an unreadable plan escalates; a planned develop-fix whose queue message never went out is dispatched to the product's release thread), self-reported project health against computed health (a phase past due with units left is off track and goes to the `drift` PM agent, no update in 3 days is at risk and is only recorded), VPS disk of `/` and memory, job heartbeats from `supervisor.jobs`, job run records from `factory job run` (a job that missed its window or failed 3 times in a row, see Job runs), and `agents` (watches T3 threads created in the last 48 hours, not archived, that the factory asked the dispatcher to launch: their title is in `launches.json`, recorded when a message to `assign.dispatcher` names it, since T3 keeps no parent link for an agent launch; a child of the dispatcher in T3's lineage counts too; a dead thread whose latest run ended failed or errored is relaunched once via `relaunch` on the next account with quota (deferred and not counted while no worker route is open, unless the owner approved it; a deferred relaunch stays watched past 48 hours and goes to the owner once after 3 days), an agent dead twice escalates once to the owner, and tasks stopped as `stuck` in fixlane without gate rejection are retried once via `fixlane-retry` while a second stuck escalates). Action kinds include `dispatch`, `agent`, `escalate`, `relaunch`, `fixlane-retry`, with `rerun`, `infra` and `record` recorded only.
- Each finding is stored under its signature. A signature gets at most 2 actions per 24 hours; the next occurrence files one inbox item ("Supervisor gave up") and the finding then stays quiet until it clears. A signature missing from a run becomes `resolved`. A finding whose own action is to escalate files one inbox item per 24 hours even if it clears and comes back. An off-track project goes to the `drift` agent instead (one PM send, `by: "pm"`, counting against the PM's daily cap and listed in What I did with Undo, quiet while an agent was asked less than 3 days ago): the owner's inbox item is filed only when the dispatcher session is offline, when the target is not eligible for a reason other than a recent ask, or when an agent was asked 3 or more days ago and the project is still off track (the item says the agent did not clear it); reaching the cap defers the ask to the next run (a cap of 0 files the owner's item instead), an agent asked before the finding last reopened does not count, and when an agent is asked, the owner's still-open item from an earlier escalation of the same finding resolves itself (one filed before item ids were stored is matched by sender, project and title, ignoring the reported status the title names). A finding escalated before the agent hand-over (status `escalated`, no stored item id) is handed to the agent on a later run when the target is eligible: the send closes the owner's open item and the status returns to `open`, so the owner can be asked again once that ask is 3 days old. One run files at most 3 inbox items (failed attempts do not count); the rest wait for the next run, so the first live run after a long dry run does not flood the inbox. A failed dispatch spends the budget like a sent one, so a dispatch that keeps failing escalates once instead of retrying every run; a failed inbox item is retried every run.
- A dispatch goes through the same claim as the release run, so a queue message is sent once. If the send fails, the claim is released and the next run retries until the budget is spent; the "gave up" item then names the failure instead of saying the message went out. A run with a failed action exits 1.
- `factory supervise status` prints `alive`, `late` (35 to 59 minutes since the last run: 5 minutes of slack over the 30-minute cron), `degraded` (running, but one finding's action has failed 3 runs in a row; exit code 3) or `dead` (60 or more, never run, or an unreadable state file; exit code 3).
- `factory supervise list` (each finding with its last result), `factory supervise mute <signature> --hours 24`, `factory supervise false-alarm <signature>` (ignored until the finding's evidence text changes).
- Dashboard: Automation > Supervisor shows the heartbeat (alive, late, degraded, dead), the dry-run or live badge, today's findings (click one for its signature, the message its action sent, failed to send or would send, and the mute and false-alarm commands), and the facts the last run saw: job heartbeats, self-reported against computed project health, disk and memory. It is read-only; turn live on with `factory config set supervisor.live true`.
- Cron: the `# factory-supervise` line in `deploy/crontab.txt`, every 30 minutes. Job heartbeats measure a log's age, so list only jobs that write to their log on every run; job run records (Job runs, below) watch wrapped jobs instead, by what they exited, not by what they wrote.

**Job runs** (the cron wrapper: every scheduled job records its start, end and exit code)
- `factory job run <name> [--every N] [--grace M] -- <command...>` — records the start, runs the command (no shell; the cron line's `sh -c` is explicit where a pipeline is needed), records the end and its exit code in `jobs.json`, and exits with the command's code, so cron logs and wrappers behave exactly as before. `--every` is the schedule's cadence in minutes; the supervisor expects an end within `every + grace` minutes (grace defaults to `every`). `@reboot` jobs run without `--every`: recorded, never late. A job killed by a signal records `128 + signal` (137 for SIGKILL), the way a shell reports it.
- The supervisor check `jobruns` raises `jobrun:<name>:missed` (warn) when a job has no recorded end in its window — recorded only: it names the job and its log on the Supervisor tab and in `factory supervise list`, and re-running it is a human's or a release's call — and `jobrun:<name>:failing` (crit) after 3 consecutive non-zero exits, which **files one inbox item** through the supervisor's escalation path (live mode only; quiet for the rest of the episode). A success clears the streak and the finding resolves on the next run.
- `factory job list` — each job's window, last end, exit code and failure streak.
- One run at a time: a movable job (`jobs.MOVABLE`, every timed job but the watchdogs) holds a per-job lock while it runs, whether cron or the dispatch route started it. A run that finds it held starts nothing and exits 75. It records nothing, unless the running one started longer ago than its window: then each skipped run counts as a failure, so a hung job reaches the "3 in a row" finding.
- Uptime Kuma push heartbeats: each `factory job run` pings the job's Uptime Kuma Push monitor after a run (`status=up`, the exit code in the message), so Kuma alerts when pings stop arriving: a dead cron, CLI or host. Failed runs stay the supervisor's finding above (3 in a row), so one bad run pages nobody. Turn one on for a job with `--every`: create a Push monitor in Kuma with the job's window (every plus grace) as its interval; `factory secret set uptime-push-<name>` with its token; `factory config set uptime.url https://status.example.com` (the base URL only). Health > Jobs shows Heartbeat on when both are set. Not for `@reboot` jobs: they never ping again, so the monitor would go down.
- `deploy/crontab.txt` wraps every installed line with its id and window (the three support lines stay `#off` until the owner's go, wrapped too, so they turn on already recording; `factory cron sync`, run by every release, installs the file); the audit table (what each job does, its log, and the timers the host runs that the factory does not own) lives in `docs/CRONS.md`. A weekday-only job's window spans the weekend (a Friday run is on time until Monday mid-morning); daily jobs get 25 hours.
- Limits, by design: the records catch a job that runs and fails, and a job whose cron died while the factory still runs. They cannot catch a host or CLI that is down entirely — external monitors (a separate project) watch that from outside. `jobs.json` is telemetry: an unreadable file is reset (one line on stderr), never a gate the jobs must pass.

**Dispatch** (the signed route a remote scheduler calls to run the factory's own jobs)
- `factory dispatch serve [--port 3048]` — serves `POST /dispatch` on 127.0.0.1 and nothing else, in a process of its own: it can reach no dashboard route. It refuses everything (503) until the secret `dispatch-signing-key` is set (32 characters or more: `openssl rand -hex 32 | factory secret set dispatch-signing-key`).
- A request is `{"job": "<id>", "run": "<caller's run id>", "poll": false}`, at most 1 KB, with `X-Factory-Timestamp` (unix seconds) and `X-Factory-Signature` (`v1=` and the hex HMAC-SHA256 of `<timestamp>.<body>`). The signature is compared in constant time; a timestamp more than 300 s from the host's clock is refused (401), and so is a second use of a signature (409, remembered in `dispatch-seen.json`).
- A request names a job and never carries a command. The command is that job's own live line in `deploy/crontab.txt`, so a dispatched run records, logs and locks exactly like a cron run. Only the jobs in `jobs.MOVABLE` can be named (404 otherwise); the watchdogs, `@reboot` lines and `#off` lines cannot.
- Answers: 202 while the job runs (ask again with `"poll": true`), 200 with `exit` when it ended, 423 when the job was already running, 410 for a run whose result this server does not hold (a poll for a run it never started, or a run started before a restart). A run id starts a process at most once (`dispatch-runs.json`, kept 24 h), and a job has one process at a time. A connection ends after 15 s, and at most 32 are handled at once.
- A job starts only once it was moved (403 otherwise). `factory dispatch move <job>` proves the public route (`dispatch.url`) accepts a signed probe, switches the job on (`dispatch.moved`), creates its trigger.dev schedule (secret `trigger-secret-key`) and runs `cron sync`, which removes its cron line; `factory dispatch back <job>` is the rollback, and restores the cron line even while trigger.dev is down. `factory cron sync` also rewrites the schedule of a moved job whose timing changed. The trigger.dev task is in `scheduler/`; setup, moving and rollback steps are in `docs/CRONS.md`.
- `factory dispatch list` — whether the route is on, and for each job it may run whether cron or trigger.dev schedules it. The `dispatch-watchdog` and `dispatch-boot` cron lines are `#off` until the owner's go.

**Fix lane** (the daily fix lane: pick approved issues in level >= 2 repos, export tasks to the fix gate, and collect results)
- `factory fixlane triage [--json]` — when auto-promote is on and the lane is enabled, sends the dispatcher session (`assign.dispatcher`) one message listing the open `intake` issues in repos the gate lets the lane push to (level >= 2), oldest first and as JSON data, asking it to run `factory explore prompt <repo>` per repo, pass the prompt to a read-only workhorse with no GitHub access, save its JSON verdict to a file, and run `factory explore apply <repo> --file <file>` (keeping the `fixlane.max_per_day` cap and untrusted-data warning). Sends nothing when `fixlane.max_per_day` is 0, auto-promote is off, no dispatcher is live, or intake is empty; GitHub search errors are named in the output.
- `factory explore prompt <owner/repo> [--json]` — prints a self-contained prompt for a read-only agent listing every open `intake` issue in `<owner/repo>` (without `factory`, `needs-decision`, `building`, `stuck`, or `needs-recording`) as a JSON array of `{number, title, body, created_at}` (body cut to 4000 chars), oldest first, marked as untrusted data.
- `factory explore apply <owner/repo> --file <verdict.json> [--dry-run] [--json]` — re-reads current open `intake` issues, validates the verdict strictly (rejecting duplicate JSON keys, missing/unknown keys, non-int/bool types, repo mismatch, missing/duplicate/unknown issues, invalid tags, bad `duplicate_of` targets or newer survivors, empty/oversized comments, invalid `brief`, or absolute/`..` paths; any error prints all errors, exits non-zero, and writes nothing), enforces gate `human` path rules (`money`, `auth`, `database`, `infra` via lower-cased `fnmatch`) and `support`/`source:support` labels by overriding the tag to `needs-a-human`, then posts comments (with a fenced `BRIEF.md` block for `easy-call`), closes duplicates via `board.close` after commenting `Duplicate of #N`, promotes `easy-call` via `board.promote` only when `auto_promote` is on and the repo is level >= 2, adds `needs-decision` for `needs-a-human`, and adds `stuck` for `blocked`. `--dry-run` prints planned actions without calling GitHub.
  Verdict JSON contract:
  ```json
  {"repo": "<owner/repo>", "issues": [{"number": 1, "tag": "easy-call|needs-a-human|blocked", "duplicate_of": null, "comment": "...", "paths": ["src/app.py"], "brief": "..."}]}
  ```
  `paths` are repo-relative files the fix would touch (may be empty); `brief` is a required non-empty fix brief (cause, files, change, how to prove) for `easy-call` and `null` otherwise.
- `factory fixlane run [--dry-run] [--json]` — takes open issues in the board's Ready column (label `factory`, no `building`, no linked PR, no `needs-decision`/`stuck`), only in repos the gate lists at level >= 2 (read from `fixlane.rules`), oldest first, at most `fixlane.max_per_day` (default 3) per day across repos. Fetches the clone, writes atomic task directory (`task.json` + `src.tar`), adds label `building` and comments "Fix lane started: <id>". Dry-run prints what it would pick and writes nothing. It then handles blocked agent PRs (also when there is nothing to pick): the gate's nightly rebase labels a PR `blocked` when it stops and skips it from then on. For each open PR labelled `blocked` (any case) in a repo at level >= 2, on a branch of that repo starting with the rules' `branch_prefix` (default `agent/`), it sends `fixlane.review_thread` one message through the `send-agent` level (a held or failed send is retried on the next run) asking an agent to resolve the conflict and remove the label, never to merge. It sends the message again if the relay marked it `stale` or `failed`, or if `fixlane.review_thread` changed since (an unanswered item is then resolved and the 3 days start over). A PR still blocked 3 days after a message that left the outbox queue gets one owner inbox item (close it, or keep it open); the answer is relayed to the review thread. If the relay drops every request for 3 days (a dead review session), the owner gets the item anyway, and the answer goes to the dispatcher session; with no dispatcher the item says that nobody can receive it and to set `fixlane.review_thread`. Once the item is filed, nothing more is sent or asked for that PR until it is unblocked; only an unanswered item is withdrawn and started over when `fixlane.review_thread` changes. When a fix-lane task opened the PR, closing means: close the PR, delete its branch, then run `factory fixlane retry <owner/repo>#<issue>`, so the issue is built again; for any other PR it means close it and delete its branch. A PR is forgotten, and its unanswered item resolved, only when this run listed its repo and the PR is no longer blocked or open there; a repo not listed (listing failed, below level 2, no longer in the products or the rules) keeps its entries and items. The result's `blocked` key and one text line per PR acted on say what happened; dry-run only lists it, and a failure here never changes the pick or the exit code.
- `factory fixlane collect [--json]` — reads `out/push/<id>.json.result.json` for started tasks: comments PR link on issue and sends a relay message (kind `release`, delivered to any open session) to `fixlane.review_thread` on push, asking it to run the review loop; comments reasons and removes `building`, adds `stuck` on refuse/reject or `tasks/<id>/failed.txt`; marks stuck and comments "no result in 6 h" after 6 hours without a result. Also checks results for tasks stuck by timeout less than 24 h ago. Each outcome is posted once.
- `factory fixlane retry <owner/repo>#<n>` — removes labels `stuck` and `building` on GitHub and marks that issue's latest task state "retired" so it can be picked again (refuses if running, or if pushed and PR is open).
- `factory fixlane status [--json]` — lists tasks with their state.

### Fix lane tasks directory layout

The lane is off until `factory config set fixlane.enabled true --as-json`. Tasks created by `factory fixlane run` live under `$FIXLANE_TASKS` or config `fixlane.tasks` (default `/var/spool/fix-gate/tasks/`).
The `tasks/` directory itself is created by root at deploy (owner = the user that runs `factory serve`, group `fixspool`, mode `02750` so `fixagent` reads but cannot create).
Each task is prepared in a temporary directory `.<id>` and atomically renamed to `<id>/`:
- Per-task directory mode: `03770` (setgid + sticky, group `fixlane.group`, default `fixspool`): `fixagent` may write `failed.txt` but cannot delete or replace the factory's `task.json` and `src.tar` (files `0640`). Residual risk: a running agent can create `failed.txt` in another pending task, which stops that task with a fenced comment of at most 200 characters.
- Files inside: mode `0640`.
- `task.json`: issue metadata (`id`, `repo`, `number`, `title`, `body`, `labels`, `base`, `base_sha`, `url`). In `has_task_dir`, read with safe open (`O_NOFOLLOW|O_NONBLOCK`, regular file).
- `src.tar`: git archive of the base tree (`base_sha`) without `.git`.
- `failed.txt`: written by the untrusted `fixlane.agent_user` (default `fixagent`) on agent failure (regular file, st_uid matching agent_user, st_nlink == 1, max 4096 bytes).

**Key**
- `factory key rotate` under `store.lock()`, replaces `.key` with a new random key (mode 600, atomic), printing only `ok: key rotated` (never the key; `--json` returns `{"rotated": true}`).

**Reviews** (risk-routed review plans and validated PR review verdicts stored for retro)
- `factory review routing [--json]` — list the risk routing table across `low`, `medium`, `high`, and `money` with per-tier cost and duration estimates and the uniform-loop baseline (`uniform_baseline` in `--json`; defaults match the uniform loop until edited; `money` is locked to every lens and at least 2 rounds).
- `factory review routing set <tier> [--lenses a,b] [--rounds N] [--model lens=model]... [--json]` — update a risk tier in config `review.routing` (`lenses`: `simplify`, `adversarial`, `coupling`, `spec`, `security`, `money`, `privacy`, `hygiene`). `rounds` goes from 1 to 4. A model is `opus`, `sonnet`, `haiku`, `fable` or a `claude-*`, `gpt-*` or `gemini-*` name. Refuses disabling any lens or setting `rounds < 2` on `money`.
- `factory review plan <owner/repo>#<pr> [--json]` — compute and print the PR's review plan: triage risk (highest of the risk labels and the Kind, Area and Level brief fields on the PR and every issue it closes; `"unknown risk: high plan"` when untriaged). Only labels and a `### BRIEF.md` comment by an owner, member or collaborator can lower the risk below `high`; PR and issue bodies and other comments can only raise it, and so can an issue in another repo, one linked from a fork PR, or one linked in the sidebar without being named in the body. A renamed file is checked by its old and new path. A PR whose base is not `main`, `master` or `develop` needs at least `high`, why, enabled lenses, model per lens (with the first open account per `factory quota route`, never a free model), max rounds, and the `{usd, minutes, basis}` cost/time estimate (median of recorded `reviewer`/`simplifier` sessions per lens model when >= 5 exist, else documented defaults with `basis: "default"`). A migration or auth path needs at least the `high` plan. These lock the PR to the `money` plan: a money path, a money label or brief area, gh unreachable, an incomplete file list, or a `fixlane.rules` that is set and unreadable. The effort dial does not override risk routing.
- `factory review override <owner/repo>#<pr> (--tier <tier> --why TEXT | --off) [--json]` — set or clear a per-PR tier override in config `review.overrides`. An override cannot lower a money lock, nor take a migration or auth PR below `high`.
- `factory review record <owner/repo>#<pr> <sha> --lens <name> --model <name> --file <review.json> [--json]` — validates `<sha>` (40-char lowercase hex), `<pr>` (positive integer), `--lens` (`adversarial`, `coupling`, `spec`, `security`, `money`, `privacy`, `hygiene`), and the review JSON: `verdict` (`clean` or `not-clean`), `findings` (each: `axis` `standards`|`spec`, `severity` `blocker`|`important`|`nit`, `path` or null, `line` (integer from 1, or null), `title` (at most 120 characters), `body`, `evidence`), `rules_wanted` (strings); unknown or repeated keys are refused, text fields are at most 4000 characters, a `clean` verdict cannot carry a blocker or important finding, and a `not-clean` one needs at least one finding, then appends one record to `reviews.jsonl` under `store.lock()` and prints `ok: review recorded (<lens>, <verdict>, N findings)` (or the stored object with `--json`). Invalid input prints a one-line error naming the first bad field and writes nothing.
- `factory review list [--repo R] [--pr N] [--json]` — lists recorded reviews, newest last, optionally filtered by repo and/or PR number.

**Retro** (weekly agent retro: group repeated mistakes and review findings into proposed fixes)
- `factory retro run [--last N] [--dry-run] [--json]` — reads the last N rows (default 20) from `retro.runs_log` (excluding `infra` verdicts) plus `reviews.jsonl` records in the same date window, scrubs all text with `digest.scrub`, omits `project`/`task`/`date` for `private: true` rows, asks the LLM once (1 retry on invalid JSON), drops fingerprints rejected in the last 30 days, keeps the top 5 by distinct `seen` count, and files one `applied` inbox item (or prints the candidates on `--dry-run` without writing state).
- `factory retro apply <run-id> [--accept 1,3] [--reject 2,4,5] [--json]` — opens `intake` GitHub issues in `retro.issue_repo` for accepted candidates via `sweep.create_issue`, records rejections with fingerprint and date in `retro.jsonl`, and refuses re-applying the same run.

**CI review**
- Opt in per repository via `review.ci_creators` in config (for example `factory config set review.ci_creators --as-json '{"acme/shop": ["github-actions[bot]"]}'`); unlisted repos keep the default behavior across `queue`, `merges`, and `feature`.
- In opted-in repos, a `factory/review` `SUCCESS` status counts only when its creator is in `review.ci_creators` and its `target_url` points to a `pull_request_target` run of `.github/workflows/review.yml` on the same repo for that PR number and head SHA.
- The workflow (`.github/workflows/review.yml`) triggers on `pull_request_target` for `main`, requires the `CLAUDE_CODE_OAUTH_TOKEN` repository secret, checks out the trusted base into `base/` and untrusted PR head into `pr/`, validates Claude's JSON output with `base/factory/review.py`, and posts the PR comment and `factory/review` status.

**Office**
- `factory office install <file.html>` copies a built Office into `site/office.html` (checks: file exists, starts with `<!doctype html`, size <= 8 MB; atomic write).
- `factory office status [--json]` reports whether the Office is installed, its size in bytes, and mtime.
- `factory office install --public <file.html>` copies a built public Office into `site-public/index.html` (same checks as `install`, and refuses any file containing `api/`).
- `factory office serve-public [--host 127.0.0.1] [--port 3046]` serves `site-public/`: GET and HEAD only, two routes (`/` and `/office-public.json`), CSP with `frame-ancestors` configured via `office.public_frame_ancestors` (defaults to `'self'`), 10 s client timeout. Separate from `factory serve`: it can reach no private route.
- `factory office serve-suggest [--host 127.0.0.1] [--port 3047]` serves the suggestions write service (`/suggest/` routes, see Office: suggestions and votes). Separate from both servers above: it serves writes, but to its own store only.

**Suggestions** (the public office's feature suggestions; store in the table above, service and sign-in under Office)
- `factory suggestions list [--product P] [--status S] [--held]` — one line per idea: id, product, status, votes, held/hidden marks, text, email when set.
- `factory suggestions status <id> <status>` — under-review, planned, building, done or declined.
- `factory suggestions pass <id>` — publish a held, pending or hidden idea; `factory suggestions unhide <id>` — show a hidden idea again (says so when it is still held).
- `factory suggestions hide <id>` — hide an idea from the public feed (this list still shows it).
- `factory suggestions screen` — re-run the automatic screen on pending ideas; prints passed and held counts.
- `factory suggestions digest [--dry-run]` — group new passed and held suggestions since the last digest (24 h on first run), check roadmap fit via `first_look` (passed groups only, at most 20 calls), and post one applied inbox item to the project in `office.suggestDigest.project` (required: the run fails while it is unset or names no project). Emails, links and phone numbers in idea text show as `[email]`, `[link]`, `[phone]`.

**Machines**
- `factory machine add <id> --label <label> [--rotate]` registers a machine (`[a-z0-9-]{1,32}`), generates a random push token, stores only its SHA-256 hash in `machines.json`, and prints the token once to stdout. Use `--rotate` to replace an existing machine's token.
- `factory machine list` lists registered machines (id, label, last push age, agent count; never tokens).
- `factory machine remove <id>` removes a registered machine from `machines.json`.

**Collector**
- `factory collect push --url https://<host> --machine <id> [--key <key>]` reads local T3 agent rows and pushes them to the VPS endpoint `POST /api/machines/<id>/agents` with `X-Factory-Machine-Token` and Cloudflare Access service tokens.

**Effort** (agent pool and per-project effort allocation, stored in `effort.json`)
- `factory effort pool [count] [--json]`: print or set the whole-factory parallel agent pool (`2` to `30` agents, default `12`; warns above `18`).
- `factory effort level <project> [level] [--json]`: print or set a project's effort level (`0` to `5`; `0` pauses the project).
- `factory effort levels [--json]`: list effort levels and assigned reviewers across projects.
- `factory effort assign <project> [reviewer] [--json]`: show or set the reviewer id assigned to a project.
- `factory effort reviewer [list|add|remove|rate|workload] [target] [--rate RATE] [--id ID] [--json]`: manage reviewers and daily review capacity (`--rate` `1` to `20`, `--id` optional reviewer id when adding; default action `list`).
- `factory effort allocation [project] [--json]`: show parallel agent and reviewer allocation across all projects or one project.
- `factory effort split [project] [--json]`: show the dispatch split from the pool and effort levels (allocated agents, parallel workers, reviewer, limit, and ETA) for one project or all projects.
- `factory effort dates [project] [--apply] [--json]`: show recalculated delivery dates from 7-day history pace and allocated effort; `--apply` writes recalculated phase due dates to `<project>` (requires `<project>`).

**Infra** (server fleet topology, health checks, and runbooks, stored in `infra.json`). A preview lane: disk and memory are read on the local machine; services, TLS, backups and crons report fixed sample values; runbooks print their commands and run nothing; escalations are printed, not filed to the inbox.
- `factory infra status [--json]`: show fleet topology, node vitals and remediation count (`--json` adds the last check results).
- `factory infra check [--json]`: run the 6 check categories (disk, memory, services, TLS certs, backups, crons) and store the results in `infra.json`.
- `factory infra remediate [--dry-run] [--json]`: run the checks; a disk finding gets the safe `safe-disk-purge` runbook (simulated), and every other finding is printed as an escalation for the owner (`--dry-run` skips the runbook).
- `factory infra runbook <name> [--node NODE] [--dry-run] [--json]`: run a named runbook on `--node` (default `node-1.example.com`; simulated, see above) and log it. It reports whether the runbook is safe but does not refuse a risky one (`--dry-run` prints the commands). `service-restart` fails, even with `--dry-run`, until the CLI can pass its service parameter (issue #39).
- `factory infra log [--limit LIMIT] [--json]`: show recent runbook execution logs (`--limit`, default `20`).

**Tokens** (token telemetry and cost accounting)
- `factory tokens cost [--project PROJECT] [--json]`: compute 30-day token volume, estimated USD and EUR cost, completed plan units, merged PRs, and cost per PR, unit, and goal (`--project` filters by project id).
- `factory cost prs [--window 24h|7d|30d] [--project PROJECT] [--json]`: cost per merged PR and closed issue in the window (default `7d`; `--project` takes an id or a name). A session's cost, tokens and roles over the last 30 days are split equally over every item it links to, through T3's PR and issue links, or its branch when it has none; such rows are `shared`. An issue closed by a PR is included in that PR. A row is `partial`, with the reason, when a linked session has no price, its thread has no telemetry under any of its session ids, a Claude session id with no telemetry is newer than the usage cache's last write, or its thread is older than 30 days; `avg/PR` covers fully costed PRs only. The header says how much of the listed sessions' cost went to links outside the list, and splits all spend dated in the window into linked and unattributed.

**Release comms** (changelog, what's-new emails, and brag video jobs, stored in `comms.json`)
- `factory comms changelog <product> [--at AT] [--titles] [--refresh] [--repo OWNER/NAME] [--json]`: generate or print the stored changelog for the latest shipped release (or `--at` ISO timestamp); `--titles` shows PR titles instead of plain-words copy, and `--refresh` re-fetches PR facts from GitHub while keeping stored copy. `--repo` with `--at` rebuilds one release from the repo it shipped from, for a product that changed repo before the release journal recorded it; it drops copy written for the other repo's PRs, and refuses a repo that does not hold the release's commit, a repo the journal contradicts, or a release whose wrong PR is already in an announcement, sent or not.
- `factory comms copy <product_at> --file FILE [--json]`: store plain-words copy from a JSON file (`{pr: {lang: text}}`) for non-internal PRs in changelog `<product>@<at>`.
- `factory comms plain todo [--product P] [--check] [--limit N] [--json]`: list changes of Ship > Changelog (newest release first, then coming next) that have no plain sentence, or with `--check` one that nobody checked, with the first 600 characters of the stored PR body.
- `factory comms plain set --file FILE [--json]`: save one plain sentence per change (`{"<owner/repo>#<n>": "sentence"}`, 15 to 180 characters, plain text, all or nothing) as the calling T3 thread; saving again clears the check.
- `factory comms plain check --file FILE [--json]`: another T3 thread sends back, word for word, each sentence it approves, or a better one; the page drops "not reviewed". Display only: due jobs, digests and emails never read it.
- `factory comms due [product] [--all] [--json]`: list due comms jobs (feature emails, open digests, and Friday digests) for one product or `--all` configured comms products.
- `factory comms draft <job_id> --file FILE [--json]`: validate a draft JSON file against the job's PRs, languages, and audiences, save it, and file an approval inbox ask when needed (feature job, first send, or big PR in a digest).
- `factory comms decide <job_id> <send|edit|skip> [--ask ASK] [--json]`: record the owner's decision on an approval ask (`--ask` inbox item id, required for `send` and `edit`), moving the job to `ready`, `needs-edit`, or `skipped`.
- `factory comms bundle <job_id> --with WITH_JOBS [WITH_JOBS ...] [--revoke] [--json]`: fold other due feature jobs for the same product into `<job_id>` so one email announces all their PRs (`--revoke` allows folding already-approved `ready` jobs and clears their approval).
- `factory comms check <job_id> [--json]`: pre-send gate checking that `<job_id>` is `ready`, every cited PR is still in production, and a digest repeats no already-announced PR (exits `3` if it must not send).
- `factory comms sent <job_id> --count COUNT [--json]`: mark a `ready` job as `sent` with its recipient `--count`.
- `factory comms failed <job_id> --reason REASON [--json]`: mark a `ready` job as `failed` with `--reason` so it remains due for re-drafting.
- `factory comms video-failed <job_id> [--json]`: record a brag video render failure and file an urgent inbox ask (after 2 hours the job falls back to a static card).
- `factory comms list [--product PRODUCT] [--json]`: list comms jobs, optionally filtered by `--product`.
- `factory comms relay [--json]`: relay due comms jobs to product release threads for live, configured, unpaused products (each job at most once per day in the release time zone).

**Imports, build, checks, server**
- `factory import ds-notes [--project ds] [--notes PATH] [--answered PATH]` seeds the inbox with the open decisions and actions of the notes file (`--notes`, default `kit.notes`; ids `ds-<id>`; idempotent; items already answered in `--answered`, default `kit.answered`, are skipped).
- `factory build` renders `~/.factory/site/factory.html`. A failing source stops the build and the last good page stays; it shows its age and a banner past 15 minutes. Some problems only warn (printed by the build, and in `DATA.warnings`), for example: a PR or repo gh cannot read (the page shows "Not found on GitHub"); a project not ready to draw (a loop with no baseline and target), which stays off the page and which `factory ask` refuses (a build with no units yet is drawn at 0% as "no plan yet", so a new project can get features and an agent); a T3 run status factory does not know (those agents show as "Unknown T3 status", and `factory doctor` fails); Claude threads not in T3's token scan yet; an agent handle that collides with a T3 one. Builds may run at the same time (cron and agents): the page is written under the state lock, and a build that started earlier is skipped (`skipped: a newer build already wrote the page`, exit 0) rather than replacing a newer page. A `site/built-at` stamp more than 5 minutes in the future (a clock change) is ignored with a warning.
- `factory doctor` checks the state dir, key, relay state (configured webhook and outbox count), products, the T3 schema, the token scan, `gh`, each repo, the DS kit, and stale phases: a phase with units in PR while none of its PRs (or, with none linked, the project's) is open, or more than 2 days past due with merged + blocked under the total; or an open PR the project lists that no phase links (its phase would stay typed by hand; merged PRs are not asked to be linked after the fact); a PR gh cannot read is reported as such. The build prints the same stale-phase warnings.
- `factory serve [--port 3045]`

## Running the server

```sh
factory build && factory serve          # 127.0.0.1:3045 only
open "http://127.0.0.1:3045/?k=$(cat ~/.factory/.key)"
factory key rotate                      # replaces .key with a new random key (mode 600)
```

`GET /` is the page; `GET /api/answers` and `POST /api/answers` (`{"<id>": {"choice": "a", "note": "..."}}`) read and save answers; `GET /api/inbox/open` returns `{"open": [ids], "closed": {id: {resolvedAt, answeredAt}}}` for the last 24 h (behind the same gate); `POST /api/messages` (`{"thread": "...", "text": "..."}`, optionally `"item": "<inbox id>"` to quote that question and `"link": true` to record the thread on a question asked without one and relay an answer already saved for it; a question that has a thread takes messages for that thread only, and the reply's `itemThread` is the thread the question has afterwards) sends a message to an agent session and `GET /api/messages?thread=<id>` returns that thread's history. `POST /api/protos` (`{"id": ..., "v": <version on screen>, "action": "validate"|"sendback", "reason": ...}`) decides that version if it is still the latest and waiting (send back needs a reason; a newer or already decided version answers 409 with the current one) and messages the agent's thread. `POST /api/autopilot` drives the Autopilot view, one action per call:
- `{"action": "pause"}` / `{"action": "resume"}` — the global kill switch (no other fields).
- `{"action": "toggle", "project": "<id>", "enabled": true|false}` — enable/disable one project.
- `{"action": "save", "project": "<id>", "goal": "...", "every_hours": 3, "events": {"ci": true}, "workers": 2}` — change a goal (sets `goal_source` to `page`), interval (`0` = timer off), the workers count (1-4) and event switches (`ci`, `merged`, `review`; a missing one keeps its value). A timer off with no event on answers 400 "Turn on the timer or at least one event."
- `{"action": "add", "project": "<id>", "thread": "...", "goal": "...", "every_hours": 3, "events": {}, "enabled": false}` — add a project (`events` optional, all off by default); `enabled` defaults off, `goal_source` is set to `page`.
- `{"action": "send", "project": "<id>", "confirmed": false}` — nudge one project now (same checks as `run`, minus "due"); pass `confirmed: true` to send anyway on a session that is waiting on you, or has an open inbox item and no other unit to work on. Delivery here is asynchronous, unlike the CLI's synchronous `run`.

`POST /api/board` drives the Board view, one action per call (the same gate as `/api/autopilot`):
- `{"action": "promote", "repo": "<owner/repo>", "number": 142}` — reads the issue on GitHub first (409 unless it is open with `intake` and without `factory`), creates the `factory` label if missing, adds `factory`, removes `intake`, comments "Promoted from the factory board.".
- `{"action": "close", "repo": ..., "number": ...}` — comments "Closed from the factory board." then closes as not planned.
- `{"action": "send_back", "repo": ..., "number": ..., "text": "..."}` — posts the text as a comment on the issue's linked PR (review/building cards only; text required).
- `{"action": "auto_promote", "enabled": true|false}` — writes the board's auto-promote toggle (read by `factory fixlane triage`).
- `{"action": "refresh"}` — runs `board.collect` now and returns the fresh board (the error state's Retry button).
- `repo` must be a string naming one of the products' repos (400 otherwise) and `number` a positive integer. Every write goes through `gh`.

`GET /api/board` returns the cached board (`{cards, fetchedAt, error, repoErrors, auto_promote, max_per_day}`, the last from `fixlane.max_per_day`); the Board view loads its cards from it on open (falling back to the build's embedded `DATA.board`). The search runs one `gh` call per repo (each in its own try): a repo that fails is recorded in `repoErrors` and skipped, and `error` is set only when every repo failed (then the cached cards are returned).

`GET /api/board/timeline?repo=<owner/repo>&number=<n>` returns the card drawer's timeline (issue created, labels added, PR opened/merged; at most 10, newest first), read lazily on drawer open; a failed fetch answers 502 with the error.

`GET /api/support-outputs[?state=draft|approved|edited|discarded&kind=content|faq|battle|help]` returns `{"items": [...]}` from `~/.factory/support-outputs.json` (400 for an unknown `state` or `kind`, 500 when the state file is corrupt). `POST /api/support-outputs` drives the Support outputs view (`{"action": "approve"|"edit"|"discard", "id": "<id>", "text": "<new text>"}`, `text` required for `edit`): approves, edits (cleans the kind's main text field and sets state to `edited`) or discards an item, returning 200 with `{"ok": true, ...item}` (400 for an unknown id, a non-string or empty `text`, approving/editing a `discarded` item, or a corrupt state file, which GET reports as 500).

`GET /api/control` returns the live `pm.control_view()` snapshot. `POST /api/control` drives Agents > Control under the same gate and same-origin/JSON checks (`stop` `{thread}`, `relaunch` `{thread, account, family?, private?}`, `message` `{thread, text}`, `pause-autopilot` / `resume-autopilot` `{project}`, `pause-all` / `resume-all`, `queue-skip` `{target, skipped?}`, `queue-move` `{target, to}`, `fill-now` `{dry?}`; the PM's `auto` stays on `/api/pm`): returns 200 on success, 400 on validation or quota/unverified account refusal, 404 when a project is not on autopilot, and 409 `{error, fix}` when `assign.dispatcher` is offline.

`GET /protos/<id>/v<n>.html` serves a prototype with `Content-Security-Policy: sandbox allow-scripts`; the page links it with `?t=`, a token that opens only that file, so the prototype's scripts never see the `?k=` key. The token derives from the key: after `factory key rotate`, run `factory build` or the links answer 401 until the next build. A `POST /api/answers` on an item an agent already closed answers 409 `{"error": "already handled", ...}` and the page shows the "Already handled" notice (see "The inbox on the page"), then removes the item. A POST must be `application/json` (`/api/uploads`: `application/octet-stream`) and, from a browser, same-origin (no cross-site forms or scripts). Requests that arrive through the Cloudflare tunnel (they carry `Cf-Ray` or `Cf-Connecting-Ip`) need a valid Cloudflare Access JWT (`factory/access_jwt.py`, team and AUD from `access.*` config; it fails closed, also when unconfigured), and that login is enough to read. What it may write depends on the role (see "Team and roles"). Requests from this machine need `?k=`. The cron schedule and the public hostname are in "Running live" below.

### Uptime alerts and status page

`POST /api/alerts` accepts Uptime Kuma webhook JSON bodies (`heartbeat` and `monitor` objects). A down event (`status: 0`) opens one urgent inbox item under `uptime.project` (deduped while open, returns 503 if `uptime.project` is unset or names a project the page does not show); an up event (`status: 1`) closes that open item; pending (`2`) and maintenance (`3`) return 200 and are ignored. Every handled down or up alert appends a line to `uptime.jsonl`. A body with `heartbeat: null` (the Test button, a certificate warning) is logged there and files nothing. Through the Cloudflare tunnel, `POST /api/alerts` accepts a Cloudflare Access service token (local requests still use `?k=`).

To wire Uptime Kuma:
1. Set the config keys (`uptime.project` is required for alerts; `uptime.url` and `uptime.status_page` power Health > Uptime):
```sh
factory config set uptime.url https://status.example.com
factory config set uptime.status_page <slug>
factory config set uptime.project <project-id>
factory config set uptime.thread <thread-id>   # optional
```
2. In Uptime Kuma, add a **Webhook** notification with **Post URL** `https://<dashboard host>/api/alerts`, **Request Body** set to `application/json`, and extra headers `CF-Access-Client-Id` and `CF-Access-Client-Secret` from a Cloudflare Access service token allowed on that path.

Escalation runs every 5 minutes as `factory uptime escalate` (the `uptime-escalate` line in `deploy/crontab.txt`). A down inbox item unanswered for `uptime.dispatch_after` minutes (10 by default) makes it ask the dispatcher for a read-only diagnostic agent, a thread titled `Outage: <monitor name> (<item id>)`. The agent's only write is a `factory update` with its findings and the recommended option; restart and rollback stay the owner's answer on the item. A down item older than 6 hours is not escalated.
After a dispatched monitor recovers, the next run asks that `Outage` thread for the incident report (wiki page and project update), within 24 hours of the recovery. The webhook itself never waits on T3. Each message is queued once; a dispatch whose message went stale is sent again. `--dry-run` writes and sends nothing.


## Office

The Office is a real factory page served at `/office` from `site/office.html` when installed via `factory office install <file.html>`.

- `GET /office` serves `site/office.html` with Content-Security-Policy supporting inline module scripts. When not installed, it returns 404 with an installation hint.
- Public copy: `factory build` also writes `site-public/office-public.json` from an allowlist: per agent only a hashed id, product, state (`running`, `waiting`, `stalled`, or `idle` for a done or failed agent that ended in the last 6 h, labelled "Between tasks on <product>" whichever way it ended; older done and failed rows, quota, unknown rows, tasks whose first word is `probe`, and rows without a thread or hc, are dropped; idle agents come last, newest `since` first, at most 4 per product), provider name and a generic label from a fixed table. When the public step fails the build publishes an empty office instead of keeping the old feed. Only products listed in `office.publicProducts` appear (none until it is set): `factory config set office.publicProducts '["app", ...]' --as-json`.
- Public tower: the same feed carries `projects` (`{id: {name, product}}`: open projects of public products, so a project's name is public once its product is) and a `project` on each agent (that id, or null for the product's own room). To keep a project's name private, list it in `office.hiddenProjects`: `factory config set office.hiddenProjects '["project-id"]' --as-json`; its agents then show in the product's own room. Fail closed: while the key is unset, or holds anything but a list of strings, no project is shown and the build warns; `'[]'` shows every open project. The build also warns about a listed id that no dashboard project has. Names longer than 40 characters are cut. Optional `brand` (`{name, logo?}`) is the tower's roof sign and flag: `office.brand.name` (at most 24 characters) and `office.brand.logo`, a `data:image/png;base64,` (or webp, svg+xml) URI (valid base64, nothing after it) of at most 100000 characters, since the public page loads no image from another host.
- Suggestions and votes: `factory office serve-suggest` (default `127.0.0.1:3047`, stdlib, JSON only, same CSP and frame-ancestors as the public server, never imports the dashboard server) serves `GET /suggest/ideas.json` (id, product, text, status, votes, created_at — allowlist only, never an email or a hash, cached 30 s), `POST /suggest/idea` (`{product, text, email?}`, body at most 2 KB, text 10-500 characters, configured public products only, a honeypot field, at most 5 ideas per IP hash per hour; clean ideas are public at once, held ones only to their sender) and `POST /suggest/vote` (`{idea_id, token, on}`, at most 60 votes per account per hour, one vote per idea per account, a second click removes it). The store is `suggestions.db` in the state dir; the CLI is `factory suggestions` (above).
- Vote sign-in: a visitor votes with their account on that product, so the product signs them in. The feed's `products[key].voteUrl` (config `office.voteUrl.<product>`, an https URL; anything else is skipped with a build warning, and a key no public product has warns like a typo) is where the office sends "Sign in with <product>", appending `return` (its own address) and `state` (a random value it stores first). That endpoint asks its user to log in if needed, then redirects back to `return` — validated against the office's public address, never an open redirect, or the token would leak in the fragment — with `#suggest-token=<token>&suggest-state=<state>`, echoing `state` only when it is `[A-Za-z0-9_-]{16,128}`; the office accepts the token only when the echoed value matches the one it stored, so a link carrying someone else's token does not sign its visitor in. A token is `<payload>.<sig>`: payload the compact JSON `{"product":"<key>","uid":"<user id>","exp":<unix seconds, about 1 h ahead>}` as base64url without padding, `sig` HMAC-SHA256 over the payload string with the key `suggest-vote-key-<product>` (`factory secret set suggest-vote-key-<product>`, the value moved out of band), also base64url without padding. The service checks signature, product, expiry and idea, derives `account_hash` = HMAC of `product:uid` with `.suggest-salt`, and stores no raw user id. `suggest_serve.make_vote_token` is the reference signer for ports and tests. Products framed on their own site can instead send the same token to a framed office with `postMessage`, origin-checked on both sides.
- Suggestions first look: `POST /suggest/idea` (`factory office serve-suggest`) answers 201 with `look`: `{"fit", "effort", "source": "jev"}` for a public idea, `null` for a held idea (no model call) or when the look is off, capped or failed. One call to the Jev model at `api.typesafe.ai` per public idea; it receives only the product key, the idea text and the public roadmap titles, and the reply is built from fixed strings (the model's own text is never shown). Fit is "Close to a planned item: <title>" (probability 0.5 or more), "Not on the public roadmap yet." or "No public roadmap for this product yet."; effort is one of five fixed labels. Config: `office.publicRoadmap.<product>` (JSON list of short public titles, at most 30, each at most 120 characters: `factory config set office.publicRoadmap.app '["Dark mode"]' --as-json`), `office.firstLook.enabled` (default on; only true, 1, yes or on keep it on, any other value is the kill switch), `office.firstLook.dailyMax` (default 300 calls per UTC day, counted in memory, reset on restart; a value that is not a whole number 0 or more means 0, off). A roadmap title named "none" is dropped, since that word is the "no item" answer. Secret: `typesafe-key` (`factory secret set typesafe-key`). The visitor waits at most 3 s for it (a wall-clock limit, also for a slow or stalled upstream; at most 4 calls run at once and a fifth fails at once), redirects are not followed, and a failure only logs `first look failed: <reason>` to stderr (the exception class, or a fixed reason such as a missing secret). The fit is an AI estimate the idea text can steer, not a check by the team.

- `GET /api/office` returns `site/office.json` (assembled during `factory build` with machine identity and agents in state `done` older than 1 h dropped) merged with a live `inbox` array of open items from `inbox.json`.
- `GET /api/threads/<thread-id>/messages?limit=40` returns read-only conversation history (`[{"role": "user"|"assistant", "text": "...", "at": "..."}]`, oldest first, last `limit` up to 200) for a known T3 thread without making model calls.
- Answers and messages from the Office go through the same `/api/answers` and `/api/messages` endpoints as the dashboard.


## Office: more machines

Extra machines (laptops, desktops) running their own T3 can push their agent rows to the VPS every minute through the Cloudflare tunnel with a Cloudflare Access service token and a per-machine push token.

### Setup on the VPS

0. Once, in Cloudflare Zero Trust: create a service token, then a second self-hosted Access app for
   `<your-host>/api/machines` with one Service Auth policy that includes only that token. A path app
   wins over the dashboard app, so the token opens nothing else. Give the factory its audience:
```sh
factory config set access.machine_aud "<machines app AUD tag>"
```
A token from that app is never a person: it can only push agents.

1. Register the machine:
```sh
factory machine add <id> --label <label>
```
The command generates a random push token, stores only its SHA-256 hash in `machines.json`, and prints the token once to stdout.

2. Save the push token in your password manager (Bitwarden).

To rotate the push token later:
```sh
factory machine add <id> --rotate
```

List or remove machines:
```sh
factory machine list
factory machine remove <id>
```

### Setup on each extra machine

1. Store the credentials in the local factory secrets:
```sh
echo '<push-token>' | factory secret set machine-push-token
echo '<client-id>' | factory secret set access-client-id
echo '<client-secret>' | factory secret set access-client-secret
```

2. Add the cron job to crontab (`deploy/collector-crontab.txt`):
```cron
* * * * * factory collect push --url https://<host> --machine <id> >> ~/.factory/collect.log 2>&1 # factory-collect
```


## Running live (<your-host>)

Live since 2026-10-28. The live instance runs from `~/factory-live`, a separate clone of this repo detached at `origin/main`. Nobody edits it, so switching branches in a development checkout never changes the live page.

- **Cloudflare:** the shared named tunnel `<tunnel-id>` (`~/.cloudflared/config.yml`, kept alive by `tunnel-watchdog.sh`) routes `<your-host>` to `127.0.0.1:3045`. The hostname is a destination of the Access app "<access-app>" (policy "<policy-name>", email code login, 720 h session). `factory serve` checks the Access JWT (AUD of that app) on every tunnelled request, and that login is enough there. Requests from this machine carry no JWT, so they need the `?k=` key.
- **Injected analytics:** a domain zone may have Cloudflare's Google tag gateway on. It inserts a GTM snippet, and through it Microsoft Clarity, into every HTML response. `factory serve` sends a Content-Security-Policy that lets only the page's own inline script run (`serve.csp`), so the snippet is blocked and nothing leaves the page. The public office (`factory office serve-public`, `public_serve.CSP`) is the exception: its page holds no private data, so its CSP allows Clarity (`*.clarity.ms`, `c.bing.com`) and Google's tag and analytics hosts, so the owner sees public office traffic there.
- **Schedule:** every installed line in `deploy/crontab.txt` is wrapped with `factory job run <id> --every N` so each run records its start, end and exit code in the factory state and the supervisor raises a finding when a job misses its window or fails 3 times in a row (the audit, with every job's window: `docs/CRONS.md`); the three support lines stay `#off` until the owner's go. The lines themselves: `factory build` every 10 minutes (log `~/.factory/build.log`), `factory autopilot run` every 30 minutes (log `~/.factory/autopilot.log`), `factory chatscan` every 15 minutes (log `~/.factory/chatscan.log`), `factory sweep run` every morning at 07:00 (log `~/.factory/sweep.log`), `factory support sweep` daily at 07:30 (log `~/.factory/support.log`), `factory support weekly` Monday at 08:00 (log `~/.factory/support-weekly.log`), `factory support outputs run` Monday at 08:15 (log `~/.factory/support-outputs.log`), `factory fixlane triage` at 06:00, `{ factory fixlane run && factory fixlane collect; } >> $HOME/.factory/fixlane.log 2>&1` every morning at 07:00 and `factory fixlane collect` every 15 minutes (log `~/.factory/fixlane.log`), `factory digest run` daily at 18:00 (log `~/.factory/digest.log`), `factory suggestions digest` daily at 18:30 (log `~/.factory/suggest-digest.log`), `factory relay retry` every 5 minutes (log `~/.factory/relay.log`), `factory supervise` every 30 minutes (log `~/.factory/supervisor.log`), and `deploy/watchdog.sh` every 5 minutes and at boot. The watchdog checks that `factory serve` answers HTTP 401 on `127.0.0.1:3045/` (5 s timeout); if down, hung, or another process holds the port, it kills the listener, waits up to 10 s for the port to clear, restarts `factory serve`, and logs the reason to `~/.factory/watchdog.log`. Run from an agent session (a deploy), it starts the server in its own systemd user scope (`factory-serve-<port>-<time>.scope`) so T3 stopping that session cannot take it down; from cron it stays in `cron.service` (the user manager has no lingering and stops when the last login ends); server output goes to `~/.factory/serve.log`.
- **Install or update the cron lines:** `~/factory-live/bin/factory cron sync` (`--dry-run` prints the changes). It replaces every crontab line tagged `# factory-<name>` with the lines of `deploy/crontab.txt` and keeps every other line; the Factory release runs it after each deploy, so a cron line added to the file goes live with the release. A file line starting with `#` is not installed (the support lines wait for the owner's go), and a crontab line commented out by hand stays paused.
- **First setup:** `git clone -q <repo-url> ~/factory-live && git -C ~/factory-live checkout -q --detach origin/main`, then the cron install above, then `~/factory-live/deploy/watchdog.sh`.
- **Deploy a change:** after the merge to `main`, run `git -C ~/factory-live fetch -q origin && git -C ~/factory-live checkout -q --detach origin/main`, set any new config keys with `~/factory-live/bin/factory config set ...` (then `factory doctor`), run `/usr/bin/python3 ~/factory-live/bin/factory build`, stop the server (`kill` the PID from `ss -ltnp | grep 3045`), wait until the port is free (`while ss -ltn | grep -q '127.0.0.1:3045 '; do sleep 0.2; done`), then run `~/factory-live/deploy/watchdog.sh`.
- **Health checks:** `curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:3045/?k=$(cat ~/.factory/.key)"` returns 200 when `factory serve` is up. `curl -s -o /dev/null -w '%{http_code}' https://<your-host>/` returns 302 (Access login); that proves DNS and Access only, not the tunnel or the server. For the tunnel, `cloudflared tunnel info <tunnel-id>` lists its connections. In a logged-in browser, 530 means the tunnel is down and 502 means `factory serve` is down.
- **Link for the owner:** `https://<your-host>` (no key: the Access login is the gate through the tunnel).

## Support digest

Once a day at 18:00, the support digest reads the last 7 days of customer conversations from the support inbox (Chatwoot), scrubs PII, asks an OpenAI-compatible gateway (LiteLLM) once for the top 3 customer asks, and files a single applied information item into the owner's factory inbox.

### Setup

1. Store the secrets:
```sh
factory secret set chatwoot-reader   # read-only Chatwoot agent user token (GET only)
factory secret set llm-key           # OpenAI-compatible gateway API key
```

2. Configure Chatwoot, project, and the model gateway:
```sh
factory digest config set project <id>
factory digest config set chatwoot.base_url https://<host>
factory digest config set chatwoot.account_id 1
factory digest inboxes 1 3
factory digest config set llm.base_url https://<gateway>/v1
factory digest config set llm.model <model-name>
factory digest config set llm.usd_per_mtok 1.0
factory digest config set days 7
factory digest config set daily_cap_usd 1.0
```

3. Test with a dry run:
```sh
factory digest run --dry-run
```

4. Switch it on:
The job ships **disabled** (`enabled: false`). Switch it on when ready:
```sh
factory digest config set enabled true
```

### Privacy and scrubbing

Ticket text is untrusted customer data:
- Customer messages are scrubbed before the model sees them: emails (`[email]`), phone numbers with 8+ digits (`[phone]`), long digit runs with 6+ digits (`[number]`), URLs with query strings (`[url]`), and currency amounts (`[amount]`). Customer names are not scrubbed (known limit).
- The model gateway request sends `"no-log": true` in the JSON body (LiteLLM's per-request opt-out) and `metadata: {"job": "factory-support-digest"}`.
- Ticket text is never logged by the factory (not in history, not in logs, not in exceptions). History stores counts, cost, and the one-line result only.
- Model replies are re-scrubbed before posting to the inbox.

## Support sweep

Once a day at 07:30, the support sweep reads the last 7 days of customer chats (the digest's Chatwoot source), scrubs PII, asks the model once to group the bug-like chats into clusters, and files one GitHub issue per cluster in the product's repo, labelled `intake` and `source:support`. Money, auth and infra clusters also get `needs-human:<area>`, the same label the fix gate uses.

### Setup

1. The Chatwoot and model settings are the support digest's, so set them with `factory digest config set` and store the `chatwoot-reader` and `llm-key` secrets. The digest job itself can stay disabled.
2. Map each product key to a repo:
```sh
factory support config set repos.<product> <owner>/<repo>
```
3. Switch it on, then test with a dry run (a dry run does nothing while the sweep is disabled):
```sh
factory support config set enabled true
factory support sweep --dry-run
```

### What it files

- A cluster needs `min_chats` (default 2) chats to become an issue. A smaller cluster goes to a `watching` list in `support.json` history and files nothing.
- The body carries the chat count, the product, the confidence, up to 3 scrubbed examples of at most 160 characters, and the marker `factory-sweep: support:<slug>` as its last line. The marker is how the next run dedupes: an open match is skipped, a dismissed one stays closed, and a completed one is re-filed as "Regression of #N" once the fix is older than the chat window (a fix closed inside it is reported as "closed recently").
- At most `max_per_repo` new issues per repo per run; the rest are reported as `deferred` and wait for the next run.
- A cluster whose product has no `repos.<product>` entry is skipped with that reason. The model's reply is untrusted: unknown chat ids, empty titles, a confidence outside 0 to 1 and an unknown area are dropped before anything is filed.
- A chat belongs to one cluster. The chats that produced an issue are remembered per repo for 30 days (`filed` in `support.json`, at most 200 entries): a cluster sharing at least 2 of its chats, and more than half of them, with one of those issues is that issue, whatever the model calls it today, so a re-worded title is not filed twice. A fix closed as completed longer ago than the chat window lets the same conversations through again as a regression. A cluster needs `min_chats` chats that no earlier cluster used: one chat cannot carry many issues, so a second bug that shares a chat with the first waits until another chat reports it (it is listed as skipped).
- The model call follows the digest's cost rules: it refuses to run without `llm.usd_per_mtok`, adds its cost to the history (also for a paid reply that fails validation), and makes no call once today's spend reaches `daily_cap_usd`. The sweep, the weekly outputs and the digest share that cap: each one adds up the other two's spend today.
- A model error (for example HTTP 402) files nothing and exits 1; there is no keyword fallback. A Chatwoot read error, or any failed filing or issue listing, also exits 1: the issues that were filed stay filed and the next run retries the rest.
- Chat text is scrubbed before the model and never logged, exactly as in the digest. Scrubbing replaces emails, phone numbers, long digit runs and amounts; it does not remove names or plain URLs (examples lose URLs), so point `repos.<product>` at a private repo. The model request carries `"no-log": true` and `metadata: {"job": "factory-support-sweep"}`.

## Weekly bug summary

Once a week on Monday at 08:00, `factory support weekly` reads the GitHub `intake` issues across the configured product repos (`support.repos` and `intake.repos`), computes weekly bug metrics using plain Python (no model, stdlib only), and posts one informational item (kind `applied`) into the factory inbox.

### Setup

1. The weekly summary files its item in the digest's project, so set it first:
```sh
factory digest config set project <id>
```
2. Configure product repos with `factory support config set repos.<product> <owner>/<repo>` or `factory intake config set repos.<product> <owner>/<repo>`.
3. Enable weekly bug summaries and test with a dry run:
```sh
factory support config set weekly.enabled true
factory support weekly --dry-run
```

### What the numbers mean

- **Opened**: issues created in the 7 days ending at `now` ("this week") versus the 7 days prior ("last week").
- **Closed**: issues closed in the week versus last week.
- **Open now**: current open issues across the configured repos.
- **Oldest open**: the oldest currently open issue, showing its age in days and issue number.
- **Median days to close**: median days from creation to close for issues closed in the week (and last week).
- **Opened by repo**: issue counts created this week and last week grouped by repository.
- **Opened by source**: issue counts created this week and last week grouped by source label (`source:*`, or `manual` when absent).
- **Top recurring titles**: top 5 recurring titles grouped by normalized title, comparing count this week against last week with trend (`new`, `up`, `down`).

### What is NOT built

- **Median time to triage**: not built because calculating time to triage requires issue event timeline data.

### Inbox item rules

- One inbox item per ISO week: a subsequent run in the same week posts nothing.
- Quiet week: when nothing was opened and nothing was closed in either week, nothing is posted to the inbox.
- Title is verb-first under 80 characters, for example `Read the weekly bug summary: 19 opened, 14 closed`.
- Context is at most 3 short lines of numbers. Never asks for a decision. Never puts issue bodies or customer chat text into the item.
- Issue titles are untrusted data: only top recurring titles appear in the item, scrubbed with `digest.scrub`, collapsed to one line, cut to 60 characters, and `@` mentions defused with a zero-width space.

## Weekly outputs

Once a week on Monday at 08:15 (`# factory-support-outputs` in `deploy/crontab.txt`), `factory support outputs run` reads the last `digest.days` days of customer chats from the digest's Chatwoot source, scrubs PII, asks the model once for draft items across four kinds (`content`, `faq`, `battle`, `help`), and stores them in `~/.factory/support-outputs.json` for the owner to review with `factory support outputs list|approve|edit|discard` or in the dashboard's Support outputs view.

### Setup

1. The Chatwoot and model gateway settings are the support digest's (`digest.json`), with the `chatwoot-reader` and `llm-key` secrets. No product repos are needed because this job reads chats only.
2. Switch the job on and optionally toggle individual kinds (all four default to `true`):
```sh
factory support config set outputs.enabled true
factory support config set outputs.kinds.battle false   # optional per-kind switch
factory support outputs run --dry-run
```

### Kinds and fields

Each item needs at least `support.min_chats` (default 2) chats behind it, and at most 10 items per kind are kept per run:

- **`content`** (content ideas): `title`, `format` (`post` | `video` | `email`), `hook` (the customers' own words, short). `factory support outputs edit <id> --text "..."` replaces `hook`.
- **`faq`** (sales FAQ): `title` / `question`, `answer` (a draft answer the sales team can use; may keep line breaks up to 600 characters). `edit` replaces `answer`.
- **`battle`** (sales battle cards): `title`, `type` (`competitor` | `objection`), `counter`, `proof_needed`. `edit` replaces `counter`.
- **`help`** (help center gaps): `title`, `article_outline`, `bot_reply`. `edit` replaces `bot_reply`.

### States, flags and dedupe

- **ID and states**: each item's id is `<kind>-<8 hex of sha1 of intake.normalize(title)>`. Items start in state `draft` and move to `approved`, `edited` or `discarded` via `factory support outputs approve|edit|discard <id>`.
- **Dedupe**: the prompt lists existing non-discarded titles so the model reuses them. When a run produces an id that already exists, the item keeps its state and edited text and only `chats` and `updated_at` change. A `discarded` id is never suggested again. At most 200 items are kept in `~/.factory/support-outputs.json` (oldest `discarded` ones dropped first).
- **Cadence and locking**: one run at a time under `support-outputs.lock` (a busy run exits 0 without a model call), and one run per ISO week unless `--force`.
- **Flags (`owner-approval`)**: an item gets `owner-approval` in `flags` when its text matches the scrub amount pattern (`[amount]`) or the words `fee`, `price`, `payout` or `days` (case-insensitive), or when it carries customer words (`hook`, or any other field that copies a chat). Running `factory support outputs approve <id>` on a flagged item prints that it carries `owner-approval` flags.
- **Privacy and scrubbing**: chat text is untrusted customer data, scrubbed before the model sees it and never logged or stored raw. `digest.scrub` does not remove names or plain URLs: stored fields have `http(s)://` and `www.` links replaced by `[url]` (other forms of a link are not recognised), HTML comments removed, control and bidi characters dropped, and `@` defused with a zero-width space, and `~/.factory/support-outputs.json` lives in the factory home (`0700` directory, `0600` file), never in a repository. The model request sends `"no-log": true` and `metadata: {"job": "factory-support-outputs"}`.

### Cost rules

The model call follows the support sweep's cost rules: it refuses without `llm.usd_per_mtok`, refuses when today's spend across `digest.json` `history`, `support.json` `history` and `support.json` `outputs.history` reaches `daily_cap_usd`, and records `cost_usd` in `outputs.history` for every paid call including one whose reply fails validation. A model error, cost cap or malformed reply stores nothing and exits 1.

### What is NOT built

- **`roadmap`**: not built here because the product manager's `factory pm signals` already maps support asks to roadmap rows.
- **`regress`**: not built yet; its release source, comparison windows and thresholds are decided when it is built, and it needs chat dates.
- **Publishing**: nothing is published anywhere; approved and edited items are stored in `~/.factory/support-outputs.json`. The dashboard's **Support outputs** view (`#/<product>/support-outputs`, API-only via `GET/POST /api/support-outputs`) lists the items by kind tab with counts (defaulting to the kind with the most drafts) and a state filter (defaulting to open = draft + edited), and lets the owner approve, edit or discard each item.

## Weekly retro

Once a week, `factory retro run` turns repeated agent mistakes and PR review findings into up to 5 proposed fixes for the owner's inbox, and `factory retro apply` turns accepted fixes into `intake` GitHub issues while suppressing rejected ones for 30 days.

### Setup

1. Configure the delegated-runs log path, target issue repo, and (optionally) the inbox project (`factory-run` by default):
```sh
factory config set retro.runs_log /path/to/runs.jsonl
factory config set retro.issue_repo acme/app-a
factory config set retro.project factory-run
```
2. Ensure the LLM gateway is configured (in `digest.json` via `factory digest config set llm.base_url ...` / `llm.model ...`, or via `retro.llm` in `config.json`) and `llm-key` is stored (`factory secret set llm-key`).
3. Test with a dry run:
```sh
factory retro run --last 20 --dry-run
```

### How it works

- **Collection & privacy**: reads the last `--last N` (default 20) JSON lines from `retro.runs_log` (`date`, `project`, `task`, `model`, `private`, `verdict`, `note`) and `reviews.jsonl` records in the same date window. Rows with verdict `infra` are excluded. Every text field is scrubbed with `digest.scrub` before building the prompt, and rows with `private: true` never send `project`, `task`, or `date` verbatim (only `verdict`, `model`, and the scrubbed `note`). Missing log files exit 1.
- **Model call & validation**: calls `digest.call_model` once with `no-log: true` and `job: "factory-retro"` to group findings into at most 10 candidates (`kind` in `check | standard | pointer | delete-rule | tool-economy | info-access`, `title`, `change`, `evidence`, `recommend`, `why`). Mechanical issues (lint, hooks, CI, schema checks) are prompted to use kind `check`. Invalid JSON or schema errors trigger one retry with the validation error before failing with exit 1.
- **Ranking, suppression & inbox**: computes `seen` (distinct evidence rows), drops candidates whose normalised `kind:title` fingerprint was rejected within the last 30 days, and keeps the top 5 by `seen`. A live run saves the run to `retro.jsonl` under `store.lock()` and files one `applied` inbox item, unless the previous one is not answered yet or no run was logged since (`Weekly retro: 5 proposed fixes from the last N agent runs`) with options `a` (`Accept the recommended ones`, recommended), `b` (`Accept all 5`), and `c` (`Reject all 5`).
- **Apply**: `factory retro apply <run-id> --accept 1,3 --reject 2,4,5` creates one `intake` issue (plus `source:retro`) per accepted item in `retro.issue_repo` via `sweep.create_issue`, records rejected fingerprints and dates in `retro.jsonl`, and refuses re-applying the same run id.

### Weekly schedule

`deploy/crontab.txt` runs it on Mondays at 08:30, server time, over the last 100 runs. Until `retro.runs_log` is set, the job fails and the supervisor reports it: do the setup above, or put `#off` in front of the line:
```cron
30 8 * * 1 /usr/bin/python3 $HOME/factory-live/bin/factory job run retro --every 10080 --grace 720 -- /usr/bin/python3 $HOME/factory-live/bin/factory retro run --last 100 >> $HOME/.factory/retro.log 2>&1 # factory-retro
```

## Events

One append-only log answers "what changed since I last looked": `events.jsonl` in the state directory. Every event is one JSON line `{"seq", "at", "type", ...}`; `seq` counts up by one and never repeats: the next seq comes from the last valid line of the log itself, so a crash can lose at most the event being written.

| type | written when | fields |
| --- | --- | --- |
| `cli` | a command that changes state succeeds (not on `--dry-run`, and not for the frequent cron jobs `supervise`, `relay retry`, `autopilot run`, `fixlane collect`, `chatscan`, which log their own events or run every 15 min) | `cmd`, `project`, `ok` (no argument values) |
| `finding.opened`, `finding.escalated`, `finding.resolved` | a `supervise` run (live or not) opens, escalates or clears a finding | `signature`, `severity`, `project` (null when the finding has none) |
| `nudge` | autopilot records a result for a project | `project`, `thread`, `result` |
| `relay.delivered`, `relay.failed`, `relay.stale` | an outbox item is confirmed in its thread, is given up after 3 unconfirmed sends (a retried send logs nothing), or is dropped unsent (a message older than 24 hours, an answer that changed or closed, or a thread that is gone or, for autopilot, not idle) | `item`, `thread`, `error` |
| `agent.status` | a build sees an agent's state differ from the previous build | `thread`, `project`, `hc`, `old`, `new` |
| `levels.skipped` | an autonomous action is skipped because its action level is `off` | `action`, `target`, `why`, `product`, `project` |

Read it with `factory events [--since SEQ] [--type T] [--project P] [--limit N]` (read-only, `--json`) or `GET /api/events?since=SEQ` (same key and Access rules as the other `/api/*` routes; default limit 1000, at most 5000 per answer). A reader keeps the last seq it saw and asks for `--since` that seq.

Retention: when `events.jsonl` passes 20 MB (about 50,000 events), the next event moves it to `events.1.jsonl` (replacing the old one); seq keeps counting. If `--since` is older than the oldest seq still on disk, or newer than the newest (the log was reset), the answer is `{"missed": true, "oldest": SEQ, "events": [...]}`: some events are gone, so re-read the state (`factory build`, the inbox, `factory supervise list`) and continue from the newest seq. Logging never fails a command: if the log cannot be written, one line goes to stderr and the command's own write stands.

## Release manager

Automated daily releases for Factory products (spec `docs/superpowers/specs/2026-11-03-release-manager-design.md`, skill `release-manager`). It evaluates merged PRs on `develop`, scores release risk, cuts release branches, runs release-risk reviews, executes merges, applies migrations, verifies deployments, watches production health, and rolls back on failures.

### Modes and switching

Each registered product runs in either `shadow` or `live` mode. New products start in `shadow`.
- **`shadow`**: The morning planner calculates verdicts and risk scores, but plan messages are not relayed to release threads. If triggered manually, the release manager cuts the branch, posts the review, and stops before merge (`shadow: stopped before merge`).
- **`live`**: Fully automated level-4 releases. Actionable plans are relayed to the product's T3 release thread (`{product}/chore/release-manager`). The release manager reviews, merges without a typed confirmation, deploys, watches health, and rolls back if checks fail.
- Switch modes: `factory release product set <product> --mode live` or `factory release product set <product> --mode shadow`.

### Kill switch

- Pause releases globally: `factory release pause`
- Pause a specific product: `factory release pause <product>`
- Resume releases: `factory release resume [product]`

When a product is paused, the planner produces a `wait` verdict and skips relay. Active release threads stop at the nearest status gate.

### Cron schedule

From `deploy/crontab.txt`:

```sh
30 7 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan >> $HOME/.factory/release.log 2>&1 # factory-release
0 11 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release-self --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan --only factory >> $HOME/.factory/release.log 2>&1 # factory-release-self
0 14 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release-self-2 --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan --only factory >> $HOME/.factory/release.log 2>&1 # factory-release-self-2
```

The 07:30 run plans daily releases for all products except Factory. Factory deploys last, in its own runs at 11:00 and 14:00 after other products' watch windows have ended.
Cron runs on server time (CET/CEST); in summer the 07:30 run is 06:30 Tunis.

### Commands

- `factory release plan [--only P] [--dry-run]` — evaluate unreleased PRs and compute verdicts (`ship-all`, `cherry-pick`, `solo-red`, `wait`). In live mode, relays actionable plans to product release threads. Pull requests that waited more than 3 working days in a live product share one inbox item per product (since when, why, links), updated in place while unanswered, closed when nothing waits, and never open while the product is paused or on hold. Its `hold` answer applies the `no-release` label to the pull requests the note names, or to all listed.
- `factory release status [product] [--json]` — print release pause state, active holds, today's verdict, mode, journal, project, and lastStarted. Returns `{"paused": bool, "hold": {...}|null, "verdict": {"verdict": str, "ship": [...], "held": [...], "reasons": [...], "score": str, "baseSha": str|null}|null, "mode": "shadow"|"live"|null, "journal": [...], "project": str|null, "lastStarted": {...}|null}`.
- `factory release record <product> started|shipped|rolled-back|rollback-failed|held [--pr N ...] [--sha S] [--note TEXT]` — record a release lifecycle event. `rolled-back` sets a 24-hour hold; `rollback-failed` pauses the product.
- `factory release check <product> [--json]` — run health and signal checks for a product. Exits 0 on success, 3 on check failure, 1 on bad config.
- `factory release check-add <product> --name N --kind http|errors|business (--url U | --cmd "..." --baseline-cmd "...")` — register a health check URL or command-based signal.
- `factory release watch <product> --minutes N [--every 300] [--json]` — deterministic health and signal watch after release. Exits 0 on pass after N minutes, 3 on rollback (3 consecutive HTTP failures or 2 consecutive signal failures), 1 on bad config. An `errors` check fails when the count is over `max(5, 2 × baseline + 3 × √baseline)`; a `business` check fails under half a baseline of 10 or more. After the window, watch takes at most 2 more samples; a check still failing then means rollback.
- `factory release product add <name> --repo owner/repo --flow release-branch|gitflow|pr|factory --project P [--base develop] [--head main] [--thread T] [--red-path G...] [--display-name N] [--color #RRGGBB] [--short ID] [--flow-label TEXT] [--comms-langs L...] [--comms-audiences A...] [--comms-internal-scopes S...] [--comms-feature-emails on|off] [--ci-workflow W]` — register a product for daily releases.
- `factory release product set <name> [--repo OWNER/REPO] [--thread T] [--mode shadow|live] [--red-path G...] [--yellow-path G...] [--display-name N] [--color #RRGGBB] [--short ID] [--flow-label TEXT] [--comms-langs L...] [--comms-audiences A...] [--comms-internal-scopes S...] [--comms-feature-emails on|off] [--ci-workflow W]` — update a product's release configuration. `--repo` moves a product to a new GitHub repo (OWNER/REPO). `--yellow-path` lists globs that yellow a built-in red risk (migration, money path, auth, infra) instead of red, unless the file is also in `--red-path`. The display flags drive the dashboard (name, colour, queue short id and flow text); a product is a release-comms product when it has a comms block (any `--comms-*` flag), and the dashboard lists products in the order they were added. `--comms-feature-emails off` (needs `--comms-langs`) sends no email per big PR: each one is announced in the weekly digest, and a digest holding one needs approval. When `--ci-workflow` is set, `ci_green` checks that specific GitHub Actions workflow instead of all check runs.
- `factory release unhold <product>` — lift a hold on a product after 24 hours have elapsed and the revert PR has landed on `develop`.
- `factory release pause [product]` / `factory release resume [product]` — pause or resume releases globally or for one product.

Key rules:
- Commits without a PR force cherry-pick.
- The factory flow deploys all of main, so it never cherry-picks: it ships every PR at once (even past the yellow and 10-PR limits), ships a lone red PR solo, and waits on a `no-release` label, a Friday non-fix PR, a commit without a PR, or a red PR merged with others. That last case sends one urgent ask to release by hand.
- Shipped and rolled-back PRs do not come back (`shipped_prs` keeps the last 2000 numbers per product).
- Pause/resume need a registered product.
- The plan message has "Cut from: <sha>".

## Merge batch

The owner answers once a day for every PR whose review loop is clean, instead of one merge ask per PR. Merges stay the owner's gate: nothing merges until the answer arrives. The batch covers only what nothing else merges: live products on the `factory` flow and every `shadow` product (the develop queue merges every other live product into `develop` by itself), plus any repo in config `merges.repos` that is no product's repo.

- `factory merges ask [--dry-run] [--json]` — cron on weekdays at 08:30. For each covered product (a paused or held product is left out entirely) and each covered config repo, it lists the open PRs and keeps the ones that pass the same checks as the queue's recheck: `factory/review` SUCCESS on the head, CI green, the wanted base (the product's `base`, default `develop`, which for a factory-flow product is the queue's base, default `main`; the repo's default branch for config repos), not draft, no `no-release` label, not a release PR (head matching the release-head patterns or title starting "release:"), not held in `queue_actions`. A PR that already has its own open merge ask in the inbox (an item whose title starts with "Merge" and names its number) is left out. When the list is not empty and no batch item is open, it files one item (kind `action`, sender `merges`) on the project in config `merges.project` (default `factory-run`): title "Merge N review-clean PRs", one context line per PR (`owner/repo#N <title cut to 70 chars> (head abc1234)`), options `a` "Merge all listed (write 'skip #N' in the note to leave one out)" and `b` "Not today", reco `a`. The batch (each PR's repo, number, exact head and title) is stored in `~/.factory/merges.json`. Nothing is filed on an empty list or while an earlier batch item is still open. A repo that could not be read is reported and `merges ask` exits 1; the readable repos still file. `--dry-run` prints the batch it would file and writes nothing.
- `factory merges apply [--dry-run] [--json]` — cron every 15 minutes. For each stored batch whose item has an answer:
  - `b`: the item is resolved and the batch dropped. Nothing merges.
  - `a`: the note must hold nothing but skip clauses — `skip #N`, `skip owner/repo#N`, `skip PR #N`, a `:` after `skip`, joined by `,`, `;`, "and" or newlines. Anything else ("only #3", "don't merge #4", "no", "Skip all") means the owner said something the batch did not understand, and so does a skip of a number that is not in this batch (a typo must not merge the PR the owner meant to keep): nothing merges and every PR is recorded "not merged: note not understood: <note>". Each listed PR is then re-checked with `release.json` re-read: a PR whose product moved into the develop queue's scope (live, not the factory flow) is left to it with "not merged: the develop queue merges this product now", a paused or held product is not merged either, its head must be exactly the stored head, its base the wanted base, and it merges with `gh pr merge <N> --repo <repo> --merge --match-head-commit <head>`. A PR whose head moved or that fails a check is not merged and the reason is recorded; one `gh` error does not stop the others. The item is then resolved, the per-PR results (`merged` / `skipped by owner` / `not merged: <reason>`) are stored in `merges.json`, and one `factory update` on the batch's project lists them. When any PR came back "not merged" for a reason other than "skipped by owner", the update's health is `atRisk` and `merges apply` exits 1.

Agents never merge and never file a merge ask per PR: an agent that finishes a review loop posts the `factory/review` success on the head, then stops. Don't file a merge ask when the PR is in a product the develop queue merges (live, not the factory flow, a PR into `develop`) or one the daily merge batch lists (factory flow, shadow products, `merges.repos`, a PR into that product's base branch); elsewhere, still ask with `factory ask`. The batch asks.

```sh
factory config set merges.repos --as-json '["acme/other"]'
factory config set merges.project "factory-run"
```

## Product manager

A daily check of every project that says what slipped, what people ask for and how each Now lane should be ordered. Plain Python, no LLM. The page has it in the sidebar ("Product manager", the badge counts open findings) with six tabs: Today (default), Lifecycle, Roadmap priority, Signals, After launch and Projects. Today's "stuck" tile counts stuck Lifecycle rows. Today has these sections, in order: Needs you (the gates that touch production, money, customer emails or the Now priority, each with answer buttons and Not now), What I did this morning (each action with Undo), Held back (with the reason and Start it now, which sends at once as the owner), Can wait (the sweep and signal gates), The numbers, Sources the PM reads and What the PM may do alone (each rule on or off, and the daily cap). Above the tabs sits the talk box to the PM agent (see "The PM agent" below).

`factory pm sweep [--json]` lists findings in four groups. A snoozed or closed project is left out.

| Group | When | Actions |
|---|---|---|
| `finished` | every phase has all its units merged, and the project is not closed | Close, Keep open (snooze 7 days) |
| `proto` | a prototype whose newest version is `validated`, linked to a project whose phases are all done, not marked built | Open prototype, Mark built (`factory proto built`) |
| `quiet` | no project update, plan change (history snapshot) or loop result for more than `pm.quiet_days` days | Nudge agent, Snooze 3 days |
| `late` | a phase is past its due date with units left | Nudge agent, Snooze 3 days |

- `factory pm snooze <project> --days N` leaves the project out of the sweep for N days (`--days 0` ends a snooze).
- `factory pm nudge <project>` sends the project's agent session the autopilot nudge (the project must be on autopilot; the page disables Nudge otherwise). From the CLI it is gated as `send-agent`; the page's button is the owner's. A queued nudge is recorded, so the PM does not send a second one for the same silence. One that turned stale, failed or undelivered, or is still queued 3 days on, does not count and may be sent again.
- `factory pm redate` gives every late phase a due date from its own pace (nothing when no phase is late).
- `factory pm memo` is the morning run (cron, weekdays 08:00). It sweeps and records the run, lets the PM act alone (see "What the PM does alone"), then files one inbox item (kind `action`, from `pm`, at most 5 numbered steps) listing the gates that need the owner (see "Needs you"). It prints one line per thing the PM did (`did`) or held (`held`), then the filed item id. It files nothing on a day with no gate, even when the PM did things, and nothing while an earlier memo item is still open (an open Unstick item does not hold it back). On a day with gates the item's why ends with "The PM did <n> things alone: see Today." when it did something; that is never a step and never makes an item. Gates that do not fit the 5 steps are counted in one step. Each run resolves answered pm items (memo and Unstick), quiet days included. A source it could not read is never a quiet day, unless a fix agent is on it (sent in the last 3 days and not undone): the item says "Could not read: ...", stderr (the cron log) names it too, and a failed sweep is not stored as a run and makes the PM act on nothing. A source being fixed never makes an item alone; when an item is filed for another reason, its warning step says "being fixed: <source> (agent sent <date>)". An `inbox.json` that cannot be read files nothing, whether a fix agent is on it or not. The day checks (day 1, 7 and 30) are not recorded while the support signals cannot be read.
- `factory pm signals` lists the last 7 days of signals: the support digest's posted results (with their ticket count), the owner's inbox answers that carry a note and messages to agents, and inbox items open for more than 24 h. A signal maps to a roadmap row (not done) when their titles share at least 2 words longer than 3 letters, outside a short stop list. When the digest's last run failed, the page shows a banner and the older signals.
- `factory pm priority [--product X]` proposes an order for each product's Now lane: score = support tickets mapped to the row x 3, plus the owner's place (P1 = 7 down to P7 = 1), plus 3 when the title or note says money, payment, payout, fraud, KYC or security. Ties keep today's order.
- `factory pm approve <product> <row>` (or `--all`) applies the proposed move with `roadmap move` and prints the undo command. `factory pm restore <product> <ids...> --expect <ids...>` puts the lane back in the order `ids`, only while it is still in the order `--expect` (what the approve left). `factory pm reject <product> <row>` keeps a row in place while its tickets and money risk do not change (`--undo` lifts it). `factory pm signal ignore|ok|unhide <id>` hides a signal for 14 days and out of the score, notes it (hidden, still scored), or shows it again.
- `factory pm launches [--product X]` lists each release shipped in the last 35 days (a `shipped` journal entry not followed by a `rolled-back` of the same PRs or sha), id `product:sha` (or `product:<first PR>` with no sha), with three chips: Comms sent (comms jobs naming its PRs: sent or skipped is ok, a job still open a day after its ship date (a digest: its Friday cut) or deferred date fails, no job yet or no comms config warns), Errors since launch (the product's `errors` release checks, cached 10 minutes, a failed run 60 s; a broken probe warns, it does not fail) and Support tickets (support signals from the last 7 days, after the launch and not ignored, whose title maps to a PR title by the 2-word rule), and a `kit:` line, from `comms.json`: Changelog (stored for that release, else `FAIL`), Email (ok when a sent or skipped job covers each of its PRs that is not internal), Brag video and Caption (ok when a job's draft has one). `warn` (`!` on the page) names why an item is not there yet, and Draft the missing never counts it: a draft waiting (its status), due (the release comms run drafts it), comms relay off (shadow mode, no thread, paused), in the `<date>` digest, waits for the changelog, shipped before comms started, static card, drafted or sent without it, redraft pending (a `needs-edit` or `failed` job). A product with no comms config, or a release whose changelog is all internal, has no kit. `pm memo` snapshots the chips as the latest due day-1/7/30 check, once, and drops launch state older than 40 days.
- `factory pm verdict <launch> keep|iterate|rollback` records the owner's verdict (`--undo` removes it). Nothing is rolled back: a rollback verdict says to roll back with the release manager.
- `factory pm kit <launch> [--undo] [--json]` is Draft the missing: it stores the launch's missing changelog (`comms changelog`) and notes "changelog stored `<date>`" on the launch. Nothing else is drafted and no agent starts: the release comms run drafts the email, video and caption. It refuses when the changelog is already stored or the launch has no kit. `--undo` removes the note; the changelog stays.
- `factory pm told <launch> [--undo] [--json]` marks the launch's support askers as told it is live, once, and records the conversations. `factory pm launches` prints, per card, the line `N people asked for this in support` (digest asks from runs before the ship time whose title maps to a PR title by the 2-word rule; N is the larger of the biggest single ask and the distinct conversations, since the digest's window repeats people), a reply draft and the conversation links. Nothing is sent to the support tool: the owner pastes the reply, then marks it told. It refuses an unknown launch, one nobody asked about and one already told. `--undo` removes the record.
- `factory pm lifecycle [--json]` lists one row per followed feature: each open project, and each Now row no project carries (id `product:row`; a project's `feat` matches a row of its own product). Stages, the furthest reached wins: Signal (a signal maps to its row), Roadmap (a row, or a `feat`), Prototype / Validated (a prototype linked to the project, or with no project and 2 title words in common; validated or built), Build (a plan with units, or a PR), Review (a PR neither merged nor shipped), Develop (all PRs merged, not all shipped; dated by the newest merge), Prod (all PRs in `shipped_prs`), Announced (a comms job for them sent or skipped), Day 7 / Day 30 (the launch's recorded check). Days in stage come from the event (project creation, last update, prototype version, merge, ship, comms send, check), else from `stages`. Stuck = past the stage's limit: Roadmap 14, Prototype 7, Validated 7, Build 10, Review 3, Develop 5, Prod 3 days; a feature shipped more than 35 days ago, or with no ship date left in the journal, is never stuck. Sources it could not read go to stderr.
- `factory pm unstick <id> [--undo]` moves a stuck feature on. At Prototype it files one inbox item (from `pm-unstick`) that links the waiting prototype and asks to validate it. At every other stage it sends the agent that can do the next step, through the `unstick-feature` level and the daily cap, listed in What I did with Undo (the page's click is the owner's: no level, no cap, but pause-all still holds it). At Develop that agent checks the merged PRs, then asks one yes/no question that lists every merged PR of the product not in prod, since a release ships all of them. While a feature's `pm-unstick` item is open and the feature is still in the stage it was asked in, it gets no second question and no unstick agent: the row says "asked you (<item>)", and `--undo` does not reopen that. An answered item holds for 3 days after the answer, waiting for its agent. `pm memo` resolves a validation item once its prototype no longer waits for a verdict. A feature that waits for something else gets nothing and an error that says what. The row shows "nudged <date>" and no Unstick for 3 days. `--undo` removes the note; an item or a sent agent stays. It refuses while a source it needs could not be read.
- `factory pm send-agent <roadmap|unstick|build|prototype|fix|drift> <target> [--dry-run] [--json]` asks the dispatcher session (config `assign.dispatcher`) to launch an agent, the way the page's Assign does: it queues one message, and the dispatcher launches the thread. Targets: `roadmap` a product key whose roadmap status is `none` (`pm roadmaps`), `unstick` a stuck feature id (`pm lifecycle`), `build` the id of a validated prototype whose project is done and not marked built (`pm sweep`, group proto), `prototype` a Support signal id `support:<at>` (`pm signals`), `fix` the name of a source Factory cannot read (the part of its error before the first `: `, for example `unreleased acme`; an error about money is not eligible), `drift` an open project whose computed health is off track (a phase past due with units left; the supervisor sends this one itself, and no tab lists it). Each tab listing prints this command on its eligible lines, or `agent asked <date>`. `--dry-run` prints the message and sends nothing (the dispatcher may be offline). It refuses an ineligible target, a source it could not read, an offline dispatcher (409 on the page, with the fix) and a target asked less than 3 days ago (`pm.json` `sent`); on the page a send must carry the previewed message. The CLI sends as the PM (`--by pm` is the only choice): it goes through the action level (`send-agent`, or the rule's own for `roadmap`, `prototype` and `fix`), records `by: "pm"`, counts against the cap and is listed in What I did with Undo. The page's button is the owner's: it records `by: "owner"` and never counts against the cap or the level (so does a send the owner approved on its ask). A queued message cannot be unsent, and the agent spends tokens. On the page the button first shows the message with Send and Cancel. Each brief ends by telling the agent to use `factory ask` for decisions and never to merge, deploy or push to a public repo.
- `factory pm propose-roadmap <product> --file rows.json [--sources "..."] [--json]` stores an agent's proposed first roadmap for a product with none: a JSON list of 3 to 12 rows `{"lane": "now|next|later", "title", "goal", "evidence"}` (non-empty strings, a one-line title of at most 80 characters, no two rows with the same title). It refuses a product that already has roadmap items, more Now rows than the room left in Now (`roadmap.cap` minus the Now items), a product whose roadmap source is in error, and a Notion-synced product that has never synced (it may hold rows the factory has not pulled). It replaces an older proposal only while none of its rows is approved. Drafting the rows is the agent's job: this command drafts nothing and starts no agent. Rows get ids `<product>-r<N>`, which repeat across proposals, so every row action names the proposal's `at`; the proposal lives in `pm.json` under `roadmaps`.
- `factory pm roadmaps [--json]` lists one card per product in `products.json` (the products the Roadmap view knows): "no roadmap" (with the command an agent runs, or, when its roadmap source is in error or never synced, the reason and no send-agent command), "draft ready" while a proposed row is left, or "in Roadmap view", and the proposal's `at`. `factory pm roadmap-row <row-id> approve|drop [--undo] [--at <at>] [--json]`: approve runs `roadmap add`, moves the item so each lane keeps the proposal's order (whatever order the rows are approved in), puts `Goal: … · Evidence: …` on it as its note, and marks the row approved with the item id (no undo: the row is in the Roadmap view; a full Now lane or a Notion failure comes back as the error and marks nothing). When the item is added but the move or the note fails, the row is still marked approved, with a warning. On a Notion-synced product the note stays local in the factory: it is not written to Notion. An item of that product with the same title is reused, not added again, so approving again after a failed mark is safe. Drop marks the row dropped; `--undo` puts it back to proposed. `factory pm approve-roadmap <product> [--at <at>] [--json]` (the page's Approve all) approves the remaining rows in order and stops at the first error, saying how many went in. `--at` defaults to the stored proposal's; another proposal since is refused (the page gets a 409, "the proposal changed, reload").
- The PM agent: the PM is also a standing T3 thread (brief: `docs/pm-agent.md`) that the owner talks to. `factory pm thread [<id>]` shows or sets its id (config `pm.thread`; with none set, the box says "No PM agent yet"). `POST /api/pm/talk {text}` queues the message for that thread (relay kind `pm-talk`, label `PM`, delivered like any message to an agent) and returns the queued entry; a nudge is acted on at once, with no confirmation. `GET /api/pm/talk` returns `{set, live, items}`: the last 10 messages of the thread as `{id, kind, text, state, at, error}` and whether T3 still has the thread (`live` is `false` when it does not, `null` when T3 cannot be read, which the page does not call offline). `factory pm reply "<text>"` is how the PM agent answers: it appends `{at, text, by: "pm"}` to `pm.json` `talk` (the last 50 are kept; empty text and text over 4000 characters are refused), and `GET /api/pm/talk` merges those replies (kind `pm-reply`, no state) with the sent messages, oldest first. The box shows "sent, waiting for the PM" while the newest item is the owner's message, refetches every 20 s and, after 10 min, says "no answer yet: the PM may be busy" and stops. A refetch redraws only the talk box, so a draft, the focus and the scroll position stay. A nudge that makes the PM send an agent goes through `factory pm send-agent <kind> <target> --by pm`: it counts against the daily cap (the limit gives exit 1) and shows in What I did with Undo. With `live` false the box shows the offline state and Restart, which sends the dispatcher one message (the way `pm send-agent` does): "Relaunch the PM agent thread with the brief in docs/pm-agent.md, then run `factory pm thread <new id>`. The old thread was <id>." (`POST /api/pm {action: "restart-agent"}`). It is refused with a 409 while the thread is online and for 10 minutes after an ask (`pm.json` `sent["restart:pm"]`, claimed under the lock), and with a 409 and the fix when the dispatcher is offline. At the end of `pm memo`, when `pm.thread` is set, the run filed an item or did or held something, and none went out today (`pm.json` `pingedOn`, the server's day), one verbatim message goes to the thread (relay kind `pm-ping`): "Morning run done: N gates, M actions, K held. Report what you did." Unlinked prototypes are added to it as a chore (`factory proto link <id> --project <project>`), and alone are enough to send it. A relay error there is logged to stderr, never breaks the memo and does not use up the day.
- Answers: every gate on Today has answer buttons and Not now. `POST /api/pm {action: "answer", key, choice}` accepts only the key of a current gate (else 400) and stores `{choice, on, title, told}` in `pm.json` `answers` under that key (`kind:id`, on each item of `decisions`). It holds for today (the server's day) and only while the gate still has that title, so a different proposal under the same key shows as open again. With config `pm.thread` set it also queues one `pm-talk` message to the PM agent, "The owner answered '<gate title>': <choice>. Act on it." (a relay failure keeps the answer; `told` says whether the message went). The card then reads "You answered: <choice>. The PM takes it from here." with a thread, "Noted for today." without one, and Change my answer (`{action: "answer", key, undo: true}`) removes it. Answered gates leave the open count of Needs you and of the Today tab. `GET /api/pm` returns today's `answers` and `today`: the `did` and `held` of every run recorded today, newest first, and `run`, the newest of them with a `did` key (a `pm sweep` run has none, so it never empties Today). Start it now on a held row is the page's `send-agent` (message, then send) as the owner; the held entry then moves to `did`. A nudge or an owner send before the morning run makes a run of its own (`nudge: true`) that the memo's `act` folds into its run. `factory pm undo` takes `close`, `built`, `nudge`, `redate`, `keep` and every agent kind (`roadmap`, `unstick`, `build`, `prototype`, `fix`, `drift`).
- Needs you (`decisions`) holds only what needs the owner: production, money, merges, customer emails, the Now priority, a prototype's validation, access only they have, and the PM's escalations (`stalled`). What the PM or an agent does alone is no card and no memo line; with its rule off or at ask, it stays one. The kinds, in this order. Each has `kind`, `tab`, `title`, `what` (what happened), `why` (why it matters), `reco` (what the PM recommends, with the time it takes when the owner must act) and `text` (the one-line form the inbox item uses):
  1. `source`: a source whose error is about money. The match reads the error message only, never the source's name, and the message must contain `402` (as a word), `credit`, `billing`, `payment required`, `insufficient funds`, `spend limit` or `spending limit`, `subscription expired|inactive|canceled|cancelled|past due|required`, or `quota` unless the message also names a rate (`rate`, `per minute`, `per second` or `requests per`), ignoring case. There is one gate, for the first service; the other money sources are named in its `what` ("Also blocked by money: ..."). Title "Top up <service> credit", where the service is the one the error names, else the source's name.
  2. `launch`: a launch with a failing check (errors since launch, or support tickets) and no verdict yet. It keeps its `launch` id, so the Keep, Iterate and Rollback buttons still work.
  3. `comms`: a launch whose Comms sent chip fails because its job waits for the owner's approval. Title "Approve the release email for <name> <day>". Launches that share a job give one decision. Such a launch gets no `launch` decision from that chip and the PM never marks it Keep.
  4. `reorder`: the Now reorder of the first product where a row moves.
  5. `stalled`: a project still quiet 3 days after a nudge that reached its session, a project whose last 2 nudges never reached it, a phase late again with no unit merged since the PM re-dated it, or a feature still stuck in the stage it got an unstick agent for, 3 days or more ago (the card then says if the dispatcher declined it). The card says when, whatever the level. More than 3 of them share one card with a row each; its target is `all~` and a hash of the rows, so Not now hides only that set. Then `late`: the late phases the `redate` rule will not move at the next run (off, ask, undone or held at the last run).
  6. `sweep`: the largest sweep group (Merged, not in prod included). A quiet project is left out only while the PM will nudge it (allowed, not paused, not held at the last run) or a nudge still waits for an effect; every other one is a row of the quiet card with the reason (no agent session, thread gone, level at ask, and so on). A project whose last nudge did not arrive stays on that card until a new one does, and its row says so. Unlinked prototypes are left out only while the PM agent's thread is live and they were validated less than 3 days ago.
  7. `signal`: the support signal with the most tickets that no roadmap row covers (the owner's notes already reach an agent, except one on a threadless level ask or code-answered item, which can make this card, titled "Your note on <item> reached no agent"; a bare "yes, go ahead" beside a chosen option does not; old inbox items and messages to agents show on Signals but never make a decision). It is dropped when a `prototype` action for the same signal is in today's `did` list (not undone), since the PM handled it. A held one stays the owner's gate.
- What the PM does alone: it acts without asking on steps the owner can undo, and leaves the owner the decisions that touch production, money, merges, the Now priority or customer emails. `pm.plan` lists the candidates, in this order, and `pm.act` runs them from `pm memo` once the run is recorded. Nine rules, each one on or off (default all on). `close` and `built` do the sweep's cleanup; they, `nudge`, `redate` and `keep` spend no agent, so the daily cap does not count them:
  1. `nudge`: a quiet project with an agent session on autopilot gets the autopilot nudge. Pause-all and a stopped thread or project hold it. None while an earlier one waits for an effect, autopilot's own nudge included; still quiet 3 days after a nudge that reached the session, it is not nudged again and becomes a `stalled` card. A nudge that never arrives (stale, failed, undelivered, or still queued 3 days on) is sent once more; when that one is lost too, no third goes out and it becomes a `stalled` card. The count starts over once the project moves. At level ask, `nudge` and `redate` file no ask per project: the project waits on the quiet or late card.
  2. `redate`: a late phase gets a due date from its own pace (the formula of `pm redate`). Late again with no unit merged since, it is not moved again and becomes a `stalled` card; with progress, it is re-dated again.
  3. `keep`: a launch of day 7 or later with no verdict and all three chips ok (comms sent, errors at baseline, no support ticket) gets the Keep verdict. It also needs readable support signals (no `sig` error, no support error), a recorded day-7 snapshot whose chips are all ok, and no earlier keep by the PM: the PM keeps a launch at most once (it stores `pmKept` on the launch's record in `pm.json`, which lives 40 days), so an owner's Undo stays undone. The reason lists the chip details. The verdict is written only when the launch still has none. Its Undo removes it only while it is still the PM's own keep (same `at`); a verdict the owner set since stays.
  4. `fix`: a source Factory cannot read, with an error that is not about money, gets a `fix` agent (target: the part of the error before the first `: `), only when the error showed on 2 runs on different days (`runs[].unread` lists the targets a run that read the sources could not read; `pm sweep` reads none, so it stores no `unread` and changes nothing; the run is compared with the newest earlier run that has `unread` and a different local day, and the run just before it must list the target too, so a clean read in between resets the count) and no fix was sent for it in the last 14 days. At most one `fix` agent goes out per run: the first failing source in tab order that is not undone (`skipped`). The brief says what failed, quoted as data, and tells the agent to open a PR, run the review loop and ask with `factory ask` when the fix needs money, a secret, an account or the owner's access.
  5. `unstick`: a stuck Lifecycle feature with no agent asked in the last 3 days, the one furthest over its limit first. One agent per stage: still stuck in that stage after 3 days, it gets no other from the PM and becomes a `stalled` card; the page's Unstick and Send agent still send.
  6. `prototype`: a Support signal of 3 tickets or more that no roadmap row covers, with no agent asked in the last 3 days, most tickets first.
  7. `roadmap`: a product with no roadmap and no agent asked in the last 3 days.
  A candidate is left out when its rule is off, when the owner undid it less than 14 days ago (`pm.json` `skipped`), or when the page data it reads could not be read (`after` for keep, `life` for unstick, `sig` for prototype, `rm` for roadmap). The `fix` rule acts on those errors. The PM never merges, deploys, rolls back, sends a customer email or spends money. Agents go through `send_agent`, so a target asked less than 3 days ago is not asked again.
- The cap: the PM sends at most `auto.cap` agents per local server day (default 3, 0 to 30). Its sends carry `by: "pm"` in `pm.json` `sent`; yours carry `by: "owner"` and never count. The cap is counted under the lock that claims the send (`send_agent(..., cap=N)` raises `CapReached`), so two memo runs on one day never pass it. A candidate over the cap is held before its brief is built (the check under the lock stays the authority). With the dispatcher offline every agent candidate is held and `keep` still runs. Any other error holds its candidate with the error text, and the loop goes on. Action levels (`config.json` `levels`) control each rule at `project > product > global` scope: `off` never acts and never proposes (logs `levels.skipped`); `ask` files one deduplicated `factory ask` item and waits; `allowed` acts alone.
- What the PM stores on each run (`pm.json` `runs[-1]`, and `runs` in `GET /api/pm`): `did` is a list of `{rule, kind, target, title, why, at, thread?, verdictAt?}` (`thread` is the agent's thread title, for Undo, and exists for agent kinds only; `verdictAt` is the `at` of the verdict a `keep` wrote, for keep only; `undone` is added with an ISO time once undone), `unread` a list of the targets the run could not read, and `held` a list of `{rule, kind, target, title, why}` (the why says what stopped it, for example "the limit of 3 agents per day is reached" or "the dispatcher session is offline: <fix>"). A liveness relaunch (see `pm fill`) stores a `did` entry with `kind: "relaunch"`. `GET /api/pm` also returns `auto: {rules: {rule: on?}, cap, busy, usedToday}` (reading `rules` from `levels`).
- `factory pm fill [--dry-run]` keeps `auto.busy` (set with `factory pm auto --busy N`, 0 to 10, default 0 = off) agents working at all times, and checks the agents the PM started are really running (liveness): every 30 minutes (the cron line in `deploy/crontab.txt`) it counts the T3 threads whose state is running (stalled runs, silent 2 h+, do not count), and for each free slot sends one `unit` agent on the next eligible project (open, kind build, a phase with units left, no open item waiting on the owner): Now projects first in lane order (a Now row's `project` link, or its id equal to the project's `feat`), then the others, oldest last touch first, through the PM's own path (the daily cap, What I did with Undo; a target asked less than 1 day ago is skipped). Units sent in the last hour whose thread is not running yet count as working, and a project with a unit agent running or pending gets no second one; when `factory quota route` has no pick, nothing is sent or claimed and one `held quota` line names the next reset (an owner-approved send goes through with a warning, an unreadable quota only warns); a snoozed project and an undone unit (14 days) are left out. Liveness reads back every agent the PM launched within the hour (a send younger than a minute may just not be up yet): a thread that failed on a limit message with no reset time gets one relaunch ask, claimed once per agent and counted against the daily cap — the dispatcher is told to run `factory quota mark <account id> <family> --error "<the limit message>"` for the account it picked (T3 records no account ids, so only the dispatcher can name it) and to take the next pick of `factory quota route`, titled `<title> (relaunch)`. A limit with a reset time is left to T3's own resume, every other death stays the supervisor's relaunch (which also takes over a PM-watched death once the hour passes), and the supervisor leaves the deaths the PM claims to it for that hour and for a day after an ask. The ask shows in What I did as kind `relaunch`, with Undo. Fill shares the daily cap with the memo and the supervisor's drift handover, so set the cap above `busy`. A T3 it cannot read sends nothing, and `--dry-run` prints what it would send and relaunch, with the same re-send window and cap checks. An inbox item of a project holds its prototype agent too, until 3 days after the answer (a plain merge ask and an action level's own ask do not). A build project with no plan that already has a prototype (it names the project id or its FEAT-N row; with no project, its version's thread is linked to it in `thread-projects.json`) gets no second one: a `waiting` latest version waits for the owner (`waiting_owner`, and `send_agent` refuses it too). A `sent-back` or `validated` one that a running feature owns is the feature's (`proto_feature`). Otherwise it is left to the thread that got the decision for 3 days, while that thread can still take it (`proto_thread`; a gone, subagent, stopped or relaunched thread cannot). After that, or when no message was queued, the agent sent is told to continue that prototype, with the owner's reason when sent back. While `protos.json` or `thread-projects.json` cannot be read, no prototype agent and no first unit is sent (`protos_unreadable`, printed as `held`). A planned project with no unit merged or in a PR gets no unit agent while its prototype waits for the owner or was sent back and no version was ever validated (a sent-back one gets the prototype agent that redoes it, after the same 3 days; a skip of its unit on Control does not skip that agent); once building started, a waiting prototype is for a later part and holds nothing.
- `factory pm auto [--on RULE]... [--off RULE]... [--cap N] [--busy N] [--json]` shows each rule as on or off, the cap and the busy target, after applying the changes it is given. Rules: close, built, nudge, redate, keep, fix, unstick, prototype, roadmap (`--off` sets the matching action level to `off`; `--on` sets it to `allowed` and is the page's, the CLI refuses it). It refuses an unknown rule, a rule both on and off, a cap that is not a whole number from 0 to 30 and a busy target that is not a whole number from 0 to 10.
- `factory pm undo <close|built|nudge|redate|keep|fix|unstick|prototype|roadmap|drift|unit|relaunch> <target> [--json]` undoes something the PM did alone in the last 3 days (the kind and target `pm memo` or `pm fill` printed): `nudge` drops the message when it is still queued, else says it was already sent; `redate` (target `project:phase`) puts the old due date back unless somebody changed it since; `keep` removes the verdict, and prints "the owner's verdict stays" instead when the owner set another one since; an agent kind queues one message asking the dispatcher to stop the thread, archive it and close its PR without merging (`relaunch` stops the relaunched thread). It refuses an unknown or already undone entry and, with the dispatcher offline, an agent undo (nothing is recorded). The entry is claimed before the message is queued, so a double click sends one message; a failed send clears the claim. An undone entry is marked `undone` and not planned again for 14 days.
- `factory pm fit [--dry-run] [--plans] [--json]` checks every open, non-done build project of each product whose open pull requests touch at least one shared file (fetched once per open PR via `gh pr view --json files`), merges any `planPairs` (enriching a matching file pair with `reason` and `source: "both"`), keeps `dismissed` and `asked` state, writes `fit.json` with `lastRun`, and (when `pm.thread` is set and not `--dry-run`) nudges the PM agent to read open plans. With `--plans`, prints each product's open build projects (`phases`, `next`, `prs`) and current pairs without calling `gh` or writing `fit.json`. `factory pm fit-add <A> <B> --reason <text>` adds or updates a plan-reading pair between two open build projects of the same product (`source: "plan"`, or `"both"` when a file overlap already exists). `factory pm fit-dismiss <pair-id>` permanently dismisses a pair across runs (a plan pair stays in `planPairs`, hidden, so restore brings it back); `factory pm fit-restore` restores all dismissed pairs; `factory pm fit-ask <pair-id>` files one `action` Decision in the owner's inbox (`Reconcile <A> and <B>: both change <file>`, or `their plans clash` with the reason for a plan pair; idempotent per pair) and stores the inbox id on the pair. `POST /api/pm` exposes `{action: "fit-dismiss"|"fit-ask", pair}` and `{action: "fit-restore"}`.
- Projects also lists **Merged, not in prod**: `release.unreleased_prs` for each product in `release.json` (cached in the server process 10 minutes, a failed read 60 s; an expired value is served for up to 30 min while one background refresh runs; `factory serve` warms the cache at start; at most 8 `gh` calls run at once; a product whose read fails shows its error).
- A source that cannot be read (answers, inbox, relay outbox, roadmap, pm runs; for Lifecycle also projects, prototypes, release, comms and each product's merged-not-in-prod read) leaves its part of the page empty with an error in that tab; `GET /api/pm` still answers. `pm sweep`/`pm memo` (`record`) also drop ended signal hides, rejections of rows that left Now and nudges older than 3 days; `pm memo` leaves `stages` alone when a shared Lifecycle source failed; a failed merged-not-in-prod read or an unreadable feature only keeps that feature's own record.

The page reads everything on `GET /api/pm` and acts through `POST /api/pm`: `{action, project[, days]}` with `close`, `reopen`, `snooze` (`days` 0 to 365), `nudge` and `proto-built`; `{action: approve, product, row, shown, rank}`, `{action: approve-all, product, shown, proposed}` and `{action: restore, product, ids, expect}`, where the lists are the orders the page showed (a lane that changed since is a 400 "the Now lane changed: reload"); `{action: reject|unreject, product, row}`; `{action, signal}` with `ignore`, `ok` and `unhide`; `{action: verdict, launch, verdict}` and `{action: unverdict, launch}`; `{action: kit, launch[, undo: true]}` (a kit or changelog that cannot be read or stored is a 500); `{action: unstick, feature[, undo: true]}` (an unknown feature, one not stuck, nudged in the last 3 days, waiting for something else or refused by its level is a 400, an offline dispatcher a 409); `{action: auto[, on: [rule], off: [rule], cap: n]}` (the lists hold strings and `cap` is a whole number, else a 400; an unknown rule or a cap out of range is a 400); `{action: undo, kind, target}` (an unknown or already undone entry is a 400, an offline dispatcher a 409 with `fix`; an agent undo triggers delivery); `{action: do|skip, kind, target}`, `{action: answer, key, choice | undo: true}` and `{action: restart-agent}` (see "The PM agent" and "Answers, Do it and Skip" above); `POST /api/pm/talk {text}` and `GET /api/pm/talk` serve the talk box. A bad request is a 400 and writes nothing.

`deploy/crontab.txt` runs `factory pm memo` on weekdays at 08:00, server time (tag `# factory-pm`), and `factory pm fit` weekly on Mondays at 08:15, server time (tag `# factory-pm-fit`).

## Growth agent

A daily-run agent that keeps a ranked pool of experiment ideas per product, starts safe tests on its own within limits the owner sets, and can be overridden on every decision. Plain Python, no LLM: it ranks, holds back, starts and reports. Drafting ideas and reading results from an analytics tool is an agent session's job; it posts them with `propose`, `metrics` and `result`. State lives in `growth.json`.

- Score = impact ^ wi x confidence ^ wc / effort ^ we (effort in agent hours), times 1.5 for a product with focus on. Weights default to 1.
- Autonomy per product: `observe` (reads sources, nothing else), `propose` (the default: recommends one idea, the owner starts it), `act` (starts its top idea itself when that idea is reversible and has no money tag). At most one test runs per product at any time.
- Money paths always ask. Tags are stored lower case with hyphens. An idea is money when it carries a money tag or was declared `money: true`, and that flag is never cleared (removing a tag does not clear it; `edit --money` only sets it). A money idea never starts on its own. `growth ask <id>` files one fixed question (an urgent item from `growth-ask`, yes or no) and `growth start <id>` accepts only that question answered yes, for the test as it was asked (an edit after the yes needs a new question), once: a rerun needs a new yes. A no is final for the test as it is; edit or reject it. Answering the question is the owner's click on the page; nothing in the CLI answers it. Tags match whole or as a hyphen-delimited part (`checkout` covers `checkout-page`). `act` is refused until `growth.money_tags` names the tags that touch money in your products.
- Rules hold ideas back by tag (per product or for all). Rejecting an idea with `--rule` adds one. A held-back idea stays in the pool and is never ranked, proposed or started.
- A pin puts an idea first: the memo recommends it and, on `act`, the agent starts it (money rules still apply). The agent keeps its own pick, records the dissent, and notes the pin and the verdict together in the log.
- Focus multiplies a product's scores by 1.5, so its pick leads the memo's list when several products wait.
- A result with `--breach` pauses the test. The agent never marks keep or rollback: the owner's verdict decides, and `--undo` takes it back.
- A source that fails is traced in the run, and a failed run is never a quiet day. One open memo at a time is the only ping, so a daily run pings at most once a day, and only when a decision is waiting.

- `factory growth status [--json]` shows each product's autonomy, running test, top idea and the decisions waiting. `growth list [--product X]` lists ideas.
- `factory growth run` does the daily run now: it reads the sources, then holds each product's pool to the rules and its autonomy level. Running it twice never starts a second test.
- `factory growth memo` runs, then files one inbox action item (from `growth`, at most 5 numbered steps) when a verdict, a pick or an auto-start needs the owner, or a source failed. It files nothing on a quiet day, while an earlier memo is open or when there is no project to put it on. Each run resolves answered growth items.
- `factory growth propose <product> --file ideas.json` stores a JSON list of ideas: `{title, impact 1-10, confidence 1-10, effort > 0, money (required, true or false), reversible (true or false, false when left out: only an explicit true lets the agent start it itself), tags, why, metric, guardrail, alts, deadline}`. It refuses a bad field and a duplicate title; ids are `<product>-<N>`.
- `factory growth seen <id>` marks a test the agent started on its own as seen, which ends its "check this" decision.
- `factory growth ask <id>` files the owner's yes or no to a money test (once it is answered yes, `growth start <id>` runs it, then `factory resolve` the item). `growth pin|snooze|edit|reject|start|result|verdict <id> ...` are the owner's overrides; `start` also reruns an `iterating` idea. `growth stop <id>` stops a running test (the agent's own start too): the idea is rejected, the product's slot is free and no later run starts it again. `pin --undo` and `verdict --undo` take a move back; `snooze --days 0` ends a snooze; `edit` changes `--impact --confidence --effort --title --metric --guardrail --tags --reversible`.
- `factory growth autonomy <product> observe|propose|act`, `growth focus <product> [--off]`, `growth weights [--impact N --confidence N --effort N]` (each above 0, at most 3).
- `factory growth rule add "<label>" --tag T [--product P]`, `rule on|off|rm <id>`.
- `factory growth metrics <product> --name N --value V [--detail D]` posts the product's latest metric. `growth.source.<product>` reads it by command instead.
- `factory growth brief <product>` prints the ideation brief an agent session drafts ideas from: the latest metric, every idea already in the pool (rejected ones too, so they are not proposed again), the standing rules, the money tags and the JSON shape `propose` takes. It is read-only.

### Sources and schedule

A source is a command, set per product with `factory config set growth.source.<product> "<command and arguments>"`. The run starts it directly (no shell, 60 seconds, no stdin) and reads one JSON object from its output: `{"name": "weekly signups", "value": 410, "detail": "+3% on last week"}`. A command that fails, times out or prints anything else is traced in the run and the last good read is kept. Keep the command's credentials in its own environment; the instance's metric commands live in config, never in this repo.

The daily run is one line in the owner's crontab, with the same `FACTORY_HOME` the page uses:

```
0 7 * * * FACTORY_HOME=/path/to/state /path/to/factory growth memo
```

It reads the sources, applies the rules and each product's autonomy, and files at most one inbox item. To draft ideas on a schedule, run an agent session once a week that starts from `factory growth brief <product>` and ends with `factory growth propose`. That session only drafts and never starts anything itself. Any money test waits for the owner's yes; on a product set to `act`, a reversible idea with no money flag or tag starts at the next run, so the session must set `money` and `reversible` to the facts.

## How an agent uses the CLI

1. Read `factory --json project list` and find your project (or run `factory brief <project>` for the full goal chain); add one with `project add` if the owner asked for it.
2. Keep the plan current: link each phase's PRs (`plan phase ... --pr N:UNITS`) so merges count themselves, else `plan units` when a unit merges or opens a PR, `loop record` after each experiment.
3. Post `factory update <project> --health ... --agent <your hc> "..."` at least every 3 days; a loop with no update for 3 days folds away as "No update".
4. Questions for the owner go through `factory ask`, never only in chat. Low-risk, reversible choices: apply the recommended option and ask with `--kind applied`. Prod, infra, money, secrets, force-push and merges outside the daily merge batch: `--kind urgent`, then wait. A PR whose review loop is clean: post the `factory/review` success on the head, then stop. Don't file a merge ask when the PR is in a product the develop queue merges (live, not the factory flow, a PR into `develop`) or one the daily merge batch lists (factory flow, shadow products, `merges.repos`, a PR into that product's base branch); elsewhere, still ask with `factory ask` — the morning merge batch (`factory merges ask`, cron weekdays 08:30) asks for every review-clean PR it covers at once.
5. When the owner answers on the page, the answer is pushed as a message to your T3 thread via webhook. If the webhook is unreachable or not configured, messages wait in the outbox (`relay.json`). States progress: Sent (T3 accepted) → Delivered (seen in the session) → Failed with Retry (after 3 unconfirmed sends). `factory answers --wait` (with `--id` or `--from` to wait for your own items) stays the source of truth. Once applied, run `factory resolve <id>` to move it to the decision log.
6. Do not edit the JSON files by hand; if a command is missing, add it here.

## The inbox on the page

The page checks `GET /api/inbox/open` every 30 seconds. An item an agent has closed (`factory resolve`) disappears from every list (home, project drawer, All) within that interval, and the counts follow, with no page reload.

- **Typing an answer.** Closed items still disappear while the owner types in another item; the open answer keeps its text, chosen option and cursor. If the item being typed in is the one that closed, it stays on screen with the notice "Already handled by the agent (closed at HH:MM UTC). Your draft is kept; saving will not change anything." ("the answer was applied at HH:MM UTC" when the agent applied an earlier answer). If the Cloudflare login expires while typing, the page shows "Signed out" and keeps the draft so it can be copied before reloading.
- **Saving an answer to a closed item.** The server answers 409. The page shows "Already handled by the agent (the answer was applied at HH:MM UTC)." when the agent applied an earlier answer, or "(closed at HH:MM UTC)." otherwise, and removes the item 3 seconds later.
- **Full reload.** The page reloads itself only when nothing is being typed (no answer draft, no message draft, no 409 notice showing).

## The + New menu

The **+ New** button, or the N key, starts one of six things from any page: a feature, a bug report, a roadmap idea, a project, an agent, or a message to an agent. It starts from the open project or product.

- **Report a bug** (`POST /api/bugs`) files an intake issue. It needs a product and a title only, unlike `factory intake file`, which the team chat uses. With no steps, file or link the issue gets `needs-recording`, so the fix lane waits until someone adds them on the issue and removes the label. The repo is the one the owner picks, else the one in `intake.json`, else the product's only repo. It carries the `source:team-chat` label, so the board and the weekly summary count it with the team chat, and only open issues with that label are checked: one with the same title answers 409, and the form offers to report it anyway.
- **New project** (`POST /api/projects`) makes the id from the name, and refuses the name of an open project of the same product. A loop project also needs what is measured, the number today and a target above it, because the page does not draw one without them.
- **Files and links** go with any of the six: pick, drop or paste. At most 10 for each form, and 200 MB for each file.
  - The page sends a file in slices of 8 MB (`POST /api/uploads`, `application/octet-stream`), because a proxy in front of it may refuse a large request. A slice that fails is sent again, and Retry goes on from the last one the server has.
  - Files land in `uploads/<id>/` in the factory home, readable by its user only. No route serves them back. The folder holds 5 GB at most, and a file that would leave under 10 GB free on the disk is refused.
  - An agent gets the path of each file and the links, marked as material and not as instructions. A feature's files are in the prototype and build briefs, and a project's files are also in `factory brief`, in the briefs of its features and prototypes, and in the brief of every agent started on it, or that brief points to `factory brief`. A GitHub issue or a roadmap note gets the links and upload ids, never the file: `factory upload path <id>` prints where it is.
  - The page build deletes a file nobody used after 24 hours, a feature's or project's file 30 days after its release or close (a feature that never ships ends with its project), and any other after 90 days.
- A form closed without Cancel keeps its text until you reload the page, and pauses the automatic reload.

## Tests

```sh
python3 -m unittest discover -s tests -t .
FACTORY_HOME=/tmp/copy FACTORY_BIN=bin/factory [PRODUCT=acme] [PROJECT=ds] PLAYWRIGHT=/path/to/node_modules/playwright/index.mjs node tests/browser_check.mjs "http://127.0.0.1:3045/?k=KEY" /tmp/shots [lever id]
PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_inbox_draft_poll.mjs [/tmp/shots]
PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_pm_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs SCREENSHOT_DIR=/tmp/shots node tests/test_release_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs node tests/test_supervisor_browser.mjs
PLAYWRIGHT=/path/to/playwright/index.mjs SHOTS_DIR=/tmp/shots node tests/test_quick_actions_browser.mjs
bin/public-scan
```

`bin/public-scan` is the check before publishing a fork: it reads every string in your state (`$FACTORY_HOME`, all `.json` and `.jsonl` files: roadmap titles, PR titles, ticket topics, project names, config values) and fails when one, or a 5-word run of one, also appears in a tracked file, such as a test fixture copied from real data. It does not check text inside `factory/`, `template/`, `bin/` and `deploy/` (text found there is also dropped elsewhere, since the code writes it into state), strings under 16 characters or of one word, agent message files (inbox, relay, answers, autopilot, chatscan, agents-extra, assign-pending: only their `title`, `short`, `question`, `name` and `goal` fields are read), the `secrets`, `site`, `site-public` and `protos` folders, or the skill and token caches. Keep a keyword `git grep` of your names and domains for those. Accept a reviewed, harmless hit by adding it to `.public-scan-ignore`, exactly as printed. With no state folder it passes; outside a git checkout it exits 2.

The inbox draft poll check (`tests/test_inbox_draft_poll.mjs`) is self-contained: it builds a temp `FACTORY_HOME` with `FACTORY_T3_DB` and fake datasource paths (never reads real agent data), starts an ephemeral server, and tests `home` and `drawer` (`#/p/<proj>`) at 390 and 1440 px, and `#/all` at 1440 px. It asserts that closed items vanish within 35 s across all copies (in `#main` and `#drawer`), all counts stay consistent, and active draft text and choices remain intact without console errors.

The browser check loads the page at 390 and 1440 px (home of `PRODUCT`, the drawer of `PROJECT`, the Agents and All views). It fails on console errors, external requests, horizontal scroll, and any chart element outside its card or with a NaN coordinate. Given a lever id, it also saves an answer through `POST /api/answers`, then checks that `factory answers` returns it. Run that part against a copy of the state (`FACTORY_HOME=/tmp/copy`) so test answers never reach the real inbox.
