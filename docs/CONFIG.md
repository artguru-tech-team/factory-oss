# Configuration

Every config key, its meaning and default, and team roles.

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
| `access.machine_aud` | AUD tag of the Access app that covers only `/api/machines` (service tokens, see "Office: more machines" in [Office](OFFICE.md)) | Unset (machine pushes through the tunnel are refused, unless the service token is on the dashboard app itself) |
| `team.people` | The people who may log in and what each may do, one entry per person (see "Team and roles") | Unset (one owner: whoever passes the login) |
| `office.public_frame_ancestors` | List of origins allowed in `frame-ancestors` CSP header for the public office server | Unset (`'self'` only) |
| `share.url` | The address outsiders reach `factory share serve` at. Read from instance #1 only: set on an added instance, it is ignored | `http://127.0.0.1:3049` |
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
| `self_update.auto` | `true` lets `factory self-update run` install a new commit; otherwise it only checks and files an inbox item (set with `--as-json`) | `false` |
| `pm.thread` | The T3 thread id of the standing PM agent (set with `factory pm thread <id>`): the Today tab's talk box and the morning memo's ping message it | unset |
| `pm.threads.<product>` | The T3 thread id of one product's PM agent (`factory pm thread <id> --product <p>`): the Ask panel asks it about that product, and the factory PM otherwise | unset |
| `pm.quiet_days` | Days without a project update, plan change or result before the product manager calls a project quiet | `7` |
| `growth.money_tags` | Tags that touch money in your products, added to the defaults `checkout`, `payment`, `pricing`, `billing`, `customer-email` (the config can only add). Such an idea never starts on its own and starts by hand only after the owner's yes. `growth autonomy <product> act` is refused until this is set (comma list, or a JSON list with `--as-json`) | the defaults |
| `packs.<pack>.<product>` | `true` or `false`: a feature pack on or off for one product; set it with `factory pack on\|off <pack> --product <id>` (not `config set`, which would store the text "false") (`factory pack list` shows each pack's state, `factory pack doctor` checks every `pack.json`). Off: the pack's commands and actions refuse that product and its runs skip it. Settings > Packs switches through the core `POST /api/packs`, so it works while a pack is off everywhere | the pack's `default` (growth: on, gtm: off) |
| `growth.project` | The project the growth memo is filed on, when the page draws it (closed projects included) | the first open project the page draws |
| `growth.source.<product>` | A command (no shell, 60 s limit) that prints `{"name": ..., "value": ..., "detail": ...}`: the product's headline metric, read on every run | unset |
| `merges.repos` | Extra repos (a JSON list of `owner/repo`) whose open PRs join the daily merge batch, besides the products it covers; an entry that is a product's repo follows that product's rule, so it adds nothing | `[]` |
| `merges.project` | The project the merge batch item is filed on | `factory-run` |
| `review.trusted` | GitHub logins (a JSON list or comma-separated) whose `factory/review=success` commit status counts as a clean review: for the plugin's merge gate hook (`FACTORY_REVIEW_TRUSTED` overrides it there) and for `factory feature` merges. Set but naming no login: nothing merges; the hook also refuses when the key cannot be read (set `FACTORY_HOME` in the agent's environment) | Unset (the gh user's login) |
| `review.routing` | Risk-routed review table (`{low\|medium\|high\|money: {rounds, lenses: {lens: {on, model}}}}`) controlling which lenses (`simplify`, `adversarial`, `coupling`, `spec`, `security`, `money`, `privacy`, `hygiene`), model per lens, and max rounds run per PR risk tier; `money` is locked to all lenses and at least 2 rounds | Uniform loop (`simplify` on `sonnet`; `adversarial`, `coupling`, `spec` on `opus`; 3 rounds; `money` all lenses) |
| `review.overrides` | Per-PR review tier overrides (`{"<owner/repo>#<pr>": {tier, why, at}}`, repo in lower case), written by `factory review override` | `{}` |
| `uptime.url` | Base URL of the Uptime Kuma instance (e.g. `https://status.example.com`) for job heartbeats and the Factory > Health > Uptime view | Unset |
| `dispatch.moved` | JSON list of job ids scheduled by trigger.dev instead of cron; `cron sync` leaves their lines out and the dispatch route starts no other job. Written by `factory dispatch move` and `back` | Unset (every job on cron) |
| `proto.gate` | Enable the prototype gate on `factory proto add` (`--evidence`, `--cases`, render/detector checks, held submission, and automatic design review) | `true` |
| `proto.browser` | Path to a Chromium-family executable used by `factory proto add` for headless render checks (1440x900 and 390x844) and passed as `IMPECCABLE_BROWSER` to the detector. On a host without a usable Chromium sandbox, point it at a wrapper script that adds `--no-sandbox` | Unset (render check skipped) |
| `proto.detector` | Detector command (path string or JSON list of args, e.g. Impeccable CLI) run as `<cmd> detect --json --no-config --viewport WxH <url>` on `factory proto add` | Unset (detector check skipped) |
| `dispatch.url` | Public address of the dispatch route; `factory dispatch move` probes it before moving a job | Unset |
| `dispatch.timezone` | IANA timezone the trigger.dev schedules are written in | The host's (`/etc/localtime`) |
| `uptime.status_page` | Public status page slug in Uptime Kuma read by Factory > Health > Uptime | Unset |
| `uptime.project` | Project id that Uptime Kuma down alerts file urgent inbox items under (`POST /api/alerts` returns 503 if unset or not a project the page shows) | Unset |
| `uptime.thread` | Optional T3 thread id attached to inbox items created from Uptime Kuma down alerts | Unset |
| `uptime.dispatch_after` | Minutes an unanswered down inbox item waits before `factory uptime escalate` dispatches a diagnostic agent (non-int or `< 1` falls back to `10`) | `10` |
| `fixlane.max_per_day` | Maximum number of tasks the sandboxed runner gets per day across all repos: fix-lane tasks plus isolated implement spool tasks (`0` starts nothing) | `3` |
| `fixlane.max_open_prs` | Maximum number of the fix lane's own open PRs across all lane repos (including `needs-human` PRs) before `factory fixlane run` stops starting new tasks (`0` means no limit) | `10` |
| `fixlane.pr_author` | GitHub login of the agent/app that opens fix-lane PRs (e.g. `app/acme-fix-agent`), counted via GitHub PR search across lane repos (5 repos per query); when unset/empty, falls back to task state, which counts only PRs that close their issue | Unset |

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
| PM of a project (`"pm"`, one per project) | Sets who reviews and views that project. Answers inbox items on it that were filed with `factory ask --for-pm` (a choice the agent already applied, or a scope, date or unblock question), and never replaces the owner's answer. The saved answer, the agent's message and the decision log name the PM |
| Member (`"role": "member"`, the default) | Sends on an item that waits on them, to a person (see "Sending an item on"). Otherwise only what their project roles give |
| Instance viewer (`"role": "viewer"`) | None. Reads the dashboard, and reads an item sent to them (marked read-only: no answer, send or hand back). Cannot be a PM |
| Reviewer, viewer on a project, a member with no project role | None, except answering or handing back an item the owner sent them (see "Sending an item on") |
| A login that is not listed | None |
| Uptime monitor's service token | `POST /api/alerts` and the machine push |

Only the owner decides on money, production, merges and customer email: an urgent item cannot be filed with `--for-pm`, nothing the factory files by itself is, and the agent that marks any other item answers for keeping those four out of it. Roles limit writes. Whoever passes the Access login still reads the dashboard, except the Ask panel, the PM talk box, the Flow view and a session's full chat, which are the owner's alone. Messages sent into a session, and the last thing each agent said (in Control), stay readable.

The server identifies the caller by the `email` claim of the Cloudflare Access JWT in `Cf-Access-Jwt-Assertion`, after checking its signature, issuer and audience. It reads no other identity header. A request from this machine with `?k=` is the owner, so the CLI, agents, cron jobs and a broken team config are unaffected. Every POST route is listed in `RULES` (`factory/team.py`), and a route without a rule is refused for everyone.

**Inviting and removing.** The Invite button on the People & instances screen adds a person with status `invited`, the role you pick and the invite's time and sender (`invitedAt`, `invitedBy`). The invite works as a login at once and becomes `active` on the person's first visit. It is mailed when `notify.url` (the dashboard's https address), `notify.from` and the `mail-key` secret are set; otherwise the screen shows the link to copy. Removing a person takes back every item sent to them. An instance always keeps at least one owner: removing or demoting the only owner is refused.

**Inbox routing.** Once roles are on, an item filed with `--for-pm` waits on that project's PM. Every other item, and any item on a project with no PM, waits on the owner. The Inbox count and every count of items waiting on you follow this (the count of sessions paused for you does not). An owner or a PM gets a "My items / All items" switch when something waits on someone else, a routed item names the PM, and a login that cannot answer an open item is told who can.

**Sending an item on.** The owner can send an open question an agent session asked to a teammate or to an autopilot worker (`Send to...` on the page, or `factory inbox send <item> --to <person|worker>`). It leaves the owner's Waiting on me list for Delegated, keeps its context, links, notes and history, and comes back with a note if nobody answers within the return time (24 h by default, editable per send; `factory inbox sweep`, a cron job, does the return). The person it was sent to can answer it or hand it back with a note; only they and the owner can answer. Roles limit who can act, not who can read: by design, every login can read a sent item's notes and history, as it can its context. A worker has its own queue (`factory inbox queue|pick|done|return`). Gates, items applied by default and anything the factory files by itself (merge batches, approvals, releases) cannot be sent: they stay with the owner. See `docs/DATA.md`.

**Team notifications.** Each person picks how they hear about asks that wait on them, in the Notifications column of Settings > People & instances (an owner sets anyone's, a person their own; saved as `team.people.<id>.notify` and `digest_time`): `inbox` (the default, nothing is mailed), `digest` (one mail each weekday after `digest_time`, 08:00, 09:00 or 17:00 UTC, listing what waits on them; no mail on a day with nothing waiting) or `instant` (the digest, plus one mail as soon as an urgent gate waits on them). What waits on whom is the Inbox routing rule above. `factory notify run [--dry-run]` sends what is due and runs every 5 minutes from cron; it sends nothing while everyone is on `inbox`. Mail goes through SendGrid or Resend: `printf '%s\n' '<key>' | factory secret set mail-key`, `factory config set notify.from <an address the provider has verified>`, and `factory config set notify.provider resend` for Resend (SendGrid is the default). A mail carries item ids, titles and project ids only, never an item's context. A person who chose mail while the key or sender is missing makes the job fail with that fix, and the supervisor reports three failures in a row.

**Team screen.** Settings > People & instances edits the same config from the dashboard: add a person, give each one role per project (by person or in a matrix), replace a PM after a confirmation, and remove someone while handing their projects to somebody else. Once roles are on, the project cards of a product also show who manages, reviews and views each one. Each row of the All products list names the PM. Each project has its own drawer, opened from its card or from the Team screen: its health, progress and due date, its PM, reviewers and viewers, who answers what, and buttons to the previous and next project. The people with the reviewer role on a project are the ones agents are told review its PRs (the pm briefs, autopilot nudges and assign text); with nobody in that role it is the effort dial's reviewer, whose capacity still drives the ETA either way. An owner can save everything. A project's PM can only add or remove that project's reviewers and viewers, and the server checks that again while it holds the config lock. Adding the first person turns roles on and makes the caller an owner. Changing the team sends no email and creates no login: grant access where your logins are managed. It never takes away the caller's own owner access, and it refuses to save while the team config has problems. A save that names a person is refused when the page shows that person's old project roles, and the screen reloads the team. That check does not cover a PM being replaced or whoever takes over a removed person's projects. Other people's email addresses are sent to owners only.
