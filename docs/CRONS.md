# The factory's schedules (audited 2026-11-26)

One audit of everything the factory runs on a timer on its host, and how each run is watched. The source of
truth for the factory's own schedules is `deploy/crontab.txt` — installed on the host by
`factory cron sync`, which every factory release runs (a file line starting with `#` is not
installed). The audit compared that file with the installed host crontab (read-only) and the
systemd user timers.

## What the audit found

- **45 factory lines**: 40 installed (35 timed jobs and the 5 `@reboot` lines) plus 5 `#off`
  lines: the 3 support lines, the implement pipeline's `implement advance --all` (added
  2026-12-09) and `self-update`, which wait for the owner's go. `gtm-batch` is installed and does
  nothing until the gtm pack is on for a product. The dispatch route added two lines on 2026-12-05
  (its watchdog and boot line), turned on after the owner's go (d2736). Every installed line runs
  through `factory job run`, which records start, end and exit code in the factory state
  (`jobs.json`); the `#off` lines carry the wrapper too, so they turn on already recording.
- **Drift, now closed**: the installed crontab had four factory lines the repo file lacked
  (the PM memo, the release comms relay, the public-office watchdog and its boot line); the
  repo file now carries all of them, so the next cron sync converges the host to the audited
  list.
- **Nothing else factory-owned runs on a timer**: the one systemd user timer on the host
  (a package cache cleaner) belongs to the operating system, not the factory.
- **Other machines**: `deploy/collector-crontab.txt` (`factory-collect`, every minute) is installed
  by hand on machines that push telemetry to the host. The counts above leave it out, and it stays
  on cron.

## How a run is watched

A cron line is wrapped: `factory job run <id> --every N [--grace M] -- <command>`. The wrapper
records the start, runs the command, records the end and its exit code, and passes the exit code
through, so the cron log keeps working as before. `--every` is the schedule's own cadence; the
window a job must end within is `every + grace` minutes (grace defaults to `every`).

The supervisor (every 30 min) reads the records and raises a finding when:

- a job **missed its window** — no recorded end for `every + grace` minutes (`warn`,
  signature `jobrun:<id>:missed`, recorded only: visible on the tab and in
  `factory supervise list`, mute-able, never an inbox item); or
- a job **failed 3 runs in a row** — exit code not 0 three times consecutively (`crit`,
  signature `jobrun:<id>:failing`). Three verified failures in a row is the outage
  signature, so this one **files one inbox item** through the supervisor's escalation path
  (live mode only; quiet for the rest of the episode, which ends when a success clears the
  streak and the finding resolves).

`factory job list` shows every job's last end, exit code and streak; the Agents > Team > Supervisor
tab shows the same as the Job runs table. This is the answer to a past outage where a deploy left
a job failing silently run after run: the log kept being written, so a log-age check said "ok".
A record of what the run actually exited is the signal; a log's mtime is not.

Two limits, by design: a job that never started (bad deploy, host down) can only be caught by
the missed-window finding if the supervisor itself still runs, unless the job has an Uptime Kuma
push heartbeat (docs/COMMANDS.md, Job runs): Kuma watches it from outside and alerts when its pings stop.
And `jobs.json` is telemetry, never a gate: an unreadable record file is reset, so it can never
stop the jobs it measures.

## Several instances

With `instances.json` (see `factory instances init`), each instance has its own home and its own data.
`factory instances add <id> --name ... --owner-email ... --owner-name ... --product <key>` creates another one in
`instances/<id>`: its home holds its owner as the only person and its first product, and its registry entry is written
last, so a failed add leaves nothing behind. `--product-name` sets the product's display name (the key by default).
Unless `--no-sample` is given, the home also gets sample content: two build projects, three items applied by default
and one agent, so Today is not empty. Its owner clears them with `factory --instance <id> sample remove` (the items and
the agent go, the projects are closed so their ids are never reused, except one the owner put work on, which stays open) or `sample keep`; the Remove sample content and Keep it buttons of the Today banner do the same.
The next cron tick runs the jobs below on it too.
Seven jobs work on that data, so their cron lines run through `factory instances each --timeout <seconds> -- <command>`,
one run per instance with `FACTORY_HOME` set to that instance's home: `build`, `autopilot`, `sweep`, `relay`,
`inbox-tidy`, `gtm-batch` (each instance has its own GTM state and pack switches) and `phone-digest`. Runs go one after the other, instance #1 first and always; the added instances follow in registry order, rotated by the clock (the minute of the run, modulo their number), so a budget that reaches only a few of them does not starve the same ones every tick. Nothing is stored: the turns follow the time, not who ran. Every instance runs even when one fails, and `each`
exits 1 if any run failed, so the `factory job run` record shows it. `--timeout` (a little under the job's window;
default 540 s, and it must be more than 0) is the budget of the whole job, not of each instance: a run gets what
is left of it. A run still going when it ends is sent SIGTERM, and SIGKILL five seconds later to whatever of its
process group is still alive (a child that ignores SIGTERM, a grandchild that outlived its parent); `each` prints
`<id>: timed out` and the instances that were not started print `<id>: skipped, out of time`. Either one makes the
job exit 1. If `each` itself gets SIGTERM, SIGINT or SIGHUP (a deploy, a reboot, a `kill`), it kills the run in progress
the same way (the handler records the signal and starts the kill once, whichever of it and the timeout is first; it never raises, and the signals are held while a run is started and cleared), starts no other, reports the instances it did not start as `not started`, and exits 128 plus the signal, so the next cron tick never finds a second copy running.
A command that itself exits 124 or 125 is shown as `exit 124`, not as a timeout. A broken `instances.json` runs the command once on the machine home, so instance #1's jobs keep working,
prints the error, and exits 1 so the job shows as failed until the file is fixed. No added instance runs in that
case. With no `instances.json`, `each` runs the command once on the home, so the line behaves as it did.

`inbox-sweep` is not wrapped: `factory inbox sweep` walks the instances itself (one broken instance does not stop
the others, and it exits 1), so wrapping it would sweep every instance once per instance. Only wrap a command that
works on the home it is given and does not read `instances.json` to loop; a test checks this for the wrapped jobs.

The other jobs stay single and run on instance #1's home: they read the machine (T3, quota, tokens,
uptime, the public office) or send mail and GitHub traffic for the machine's products (`release*`,
`fixlane*`, `notify`, `digest`, `merges*`, `pm*`, `retro*`, `supervise*`, `chatscan`). A job moves
to `each` when its data is per instance and its reads are filtered, as the page build is: an added
instance's page keeps only the T3 threads linked to its own projects, with their tokens and costs.
The jobs idle until an instance has products with repos. Its build still writes the page that tells the owner to add one.

An added instance uses no machine credential, so these jobs do less there than on instance #1: no relay, no `claude`
run, and autopilot does nothing. It reaches GitHub only with its own token, saved by the machine's operator with
`factory --instance <id> secret set github-token` (the token on stdin). Every `gh` process of that instance then gets
`GH_TOKEN` set to it, its own empty `gh-config` folder as `GH_CONFIG_DIR` and `gh-home` folder as `HOME` (so no `~/.netrc`), and none of the machine's `GH_*`, `GITHUB_*` or
`SSH_*` variables, so it never uses the machine's `gh` login. The git of `factory implement` signs in through `gh` with that same environment. Through `sources.run` it runs `gh` only: git and any other command are refused there, because they would run with the machine's files and credentials. With no token saved, `sources.run` refuses `gh`, and
the build skips its GitHub reads and shows no data, not an error: PR rows, the board, PR and issue cost history,
review routing.
An added instance reads T3 and the usage caches only to show the threads the operator linked to its projects, and never acts on T3.

## The factory's own jobs

| Job id | Cron | Window | What it does | Log |
|---|---|---|---|---|
| `build` | `*/10` | 20 min | render the dashboard page | `build.log` |
| `autopilot` | `*/30` | 60 min | nudge due autopilot projects | `autopilot.log` |
| `chatscan` | `*/15` | 30 min | file chat-only questions from T3 sessions | `chatscan.log` |
| `uptime-escalate` | `*/5` | 10 min | send a read-only diagnostic agent for a down alert unanswered 10 min; ask its incident report on recovery | `uptime.log` |
| `sweep` | daily 07:00 | 25 h | file production errors as intake issues | `sweep.log` |
| `support` | daily 07:30 (`#off`) | 25 h | sweep support chats for bug clusters | `support.log` |
| `support-weekly` | Mon 08:00 (`#off`) | 7.5 d | weekly bug summary inbox item | `support-weekly.log` |
| `support-outputs` | Mon 08:15 (`#off`) | 7.5 d | weekly model-drafted support items | `support-outputs.log` |
| `release` | Mon-Fri 07:30 | 74 h | the daily release plan, every product | `release.log` |
| `release-2` | Mon-Fri 12:00 | 74 h | second release cut, products with `cuts_per_day` > 1 | `release.log` |
| `release-self` | Mon-Fri 11:00 | 74 h | the release plan for the factory itself | `release.log` |
| `release-self-2` | Mon-Fri 14:00 | 74 h | second factory release-plan pass | `release.log` |
| `fixlane-triage` | daily 06:00 | 25 h | triage the board into the fix lane | `fixlane.log` |
| `fixlane-run` | daily 07:00 | 25 h | start fix tasks for ready issues, hand blocked agent PRs to the review agent (owner item after 3 days), collect results | `fixlane.log` |
| `fixlane-collect` | `*/15` | 30 min | collect fix-lane task results | `fixlane.log` |
| `implement` | `*/10` (`#off`) | 20 min | advance every filed, building or reviewing implementation: merge built tickets, launch builders, open and follow the integration PR | `implement.log` |
| `self-update` | daily 05:30 (`#off`) | 25 h | check for a new `origin/main` and install when `self_update.auto` is true | `self-update.log` |
| `digest` | daily 18:00 | 25 h | the customer support digest | `digest.log` |
| `suggest-digest` | daily 18:30 | 25 h | the daily office suggestions digest | `suggest-digest.log` |
| `relay` | `*/5` | 10 min | retry queued relay messages | `relay.log` |
| `notify` | `*/5` | 10 min | email the digests and urgent gates each person chose | `notify.log` |
| `phone-digest` | `*/15` | 30 min | each paired phone's one daily notice (yesterday's CI runs and merges) at its local time; per instance | `phone.log` |
| `supervise` | `*/30` | 60 min | the supervisor run itself | `supervisor.log` |
| `supervise-stuck` | `*/5` | 10 min | check running agent threads for silent or looping sessions (`--only stuck`) | `supervisor.log` |
| `pm-memo` | Mon-Fri 08:00 | 74 h | the morning PM memo and gates | `pm.log` |
| `pm-fit` | Mon 08:15 | 7.5 d | weekly fit check for overlapping open PRs | `pm.log` |
| `retro` | Mon 08:30 | 7.5 d | weekly retro over the last 100 agent runs | `retro.log` |
| `retro-apply` | `*/15` | 30 min | apply the owner's retro answers | `retro.log` |
| `pm-fill` | `*/30` | 60 min | keep the busy target agents working | `pm.log` |
| `comms-relay` | Mon-Fri 09-19 | 74 h | release comms relay | `comms.log` |
| `merges-ask` | Mon-Fri 08:30 | 74 h | the daily merge batch question | `merges.log` |
| `merges-apply` | `*/15` | 30 min | apply the owner's merge answers | `merges.log` |
| `inbox-sweep` | `*/15` | 30 min | return the inbox items sent to a person or worker that nobody answered, picked up or finished in time | `inbox.log` |
| `inbox-tidy` | daily 07:15 | 25 h | resolve acknowledgement-only items, remind live asking threads once when answered 3 to 14 days ago, and list stale answered items | `inbox.log` |
| `gtm-batch` | daily 07:00 | 25 h | morning batch prep (`factory gtm batch memo`): file one inbox action item when drafts wait in Today's batch; it skips every product with the gtm pack off | `gtm.log` |
| `dispatch-watchdog` | `*/5` | 10 min | the dispatch route watchdog | `dispatch.log` |
| `dispatch-boot` | `@reboot` | — | boot the dispatch route | `dispatch.log` |
| `watchdog` | `*/5` | 10 min | the dashboard watchdog | cron mail / script |
| `watchdog-boot` | `@reboot` | — | the watchdog after a reboot | cron mail / script |
| `public-watchdog` | `*/5` | 10 min | the public-office watchdog | `serve-public.log` |
| `roadmap-publish` | daily 06:30 | 26 h | rewrite the public roadmap issue (#250) from the factory roadmap, titles only | `roadmap-publish.log` |
| `public-boot` | `@reboot` | — | boot the public office page | `serve-public.log` |
| `suggest-watchdog` | `*/5` | 10 min | the suggestions write service watchdog | `serve-suggest.log` |
| `suggest-boot` | `@reboot` | — | boot the suggestions write service | `serve-suggest.log` |
| `share-watchdog` | `*/5` | 10 min | the shared prototype links server watchdog | `serve-share.log` |
| `share-boot` | `@reboot` | — | boot the shared prototype links server | `serve-share.log` |

Every job above except `self-update`, the watchdogs and `@reboot` lines holds a per-job lock while
it runs: a run that finds it held starts nothing (exit 75), and past the job's window counts as a failure.

Windows worth noting: weekday-only jobs get a 74-hour window (a Friday run covers the weekend
and still counts as on time until Monday mid-morning — a weekend gap is the schedule, not an
outage). Daily jobs get 25 hours, weekly 7.5 days (half a day of slack over the week). `@reboot` jobs record runs but have no window:
nothing is "late" about a job that only runs at boot; their every-5-minute watchdogs are the
health check. Jobs whose own steps hold a lock (the fix lane, the supervisor) keep it: the
wrapper's per-job lock sits outside theirs.

## Self-update

`factory-self-update` ships commented out. To schedule it on the live host, copy the line from
`deploy/crontab.txt` into `crontab -e` without the leading `#off` or trailing `# factory-self-update`
tag. This keeps it active across `factory cron sync` and the live checkout stays clean. Keep one
copy of the job on the host: delete yours if a later version ships the line enabled.

`factory self-update run` checks for new commits and files an inbox item. Set
`factory config set self_update.auto true --as-json` to let a scheduled run install updates.
The job runs on the live host because it restarts the server and syncs its crontab.

Keep `self_update.auto` off on a host where `release-self` and `release-self-2` deploy the factory:
self-update requires green CI on the target but skips the risk review and journal of the release lane,
and a Factory release cannot start while a self-update is pending. `factory self-update install --skip-ci`
skips the CI check for one manual install.

## Timers on the host the factory does not own

The host runs other products' timers (dashboards and their tunnel watchdogs, a nightly visual
test suite, a store's missed-run helper), host maintenance (stale-worktree cleanup, an inbox
router, a PR review detector, monthly reminders, one systemd user timer that cleans a package
cache) and a few expired one-off lines. The audit counted them; they stay listed here only for
completeness. Each product owns its own schedules and their migration — the factory neither
installs nor watches them, and a few already carry their own watchdogs.

## Moving a job to trigger.dev (d1112)

trigger.dev holds the schedule, the retries and the alerts. The job still runs on the host: the one
task in `scheduler/` calls the signed dispatch route (`factory dispatch serve`, docs/COMMANDS.md "Dispatch"),
which runs that job's own line from `deploy/crontab.txt`. Jobs move one at a time, and a job that
was not moved stays on cron.

What stays on cron for good: `self-update`, the watchdogs and the `@reboot` lines. They restart the
services, the dispatch route included, so they must not depend on it.

### Set up once (each step is a production change that waits for the owner's go)

1. A trigger.dev project for the factory alone, and a production API key of that project (it can
   write schedules and deploy, and reaches no other project): `factory secret set trigger-secret-key`.
2. The signing key, the same value on both sides: `factory secret set dispatch-signing-key` on the
   host (`openssl rand -hex 32`), `FACTORY_DISPATCH_KEY` in the project's production environment.
3. The route: the `factory-dispatch-watchdog` and `factory-dispatch-boot` lines are on in
   `deploy/crontab.txt` (they only start the route, which refuses everything until the signing key
   is set). The next release installs them.
4. A public hostname for `127.0.0.1:3048`, with no login in front (the signature is the login) and
   a rate limit at the edge, because strangers' connections count against the route's cap of 32:
   `factory config set dispatch.url https://<host>`, and `FACTORY_DISPATCH_URL` (the same address)
   in the project's production environment.
5. The task: `cd scheduler && npm ci`, then
   `TRIGGER_ACCESS_TOKEN=<that API key> TRIGGER_PROJECT_REF=<proj_...> npm run deploy -- --env prod`,
   then add an alert destination for failed runs in the project.

### Move one job

1. `factory supervisor silence <job> --why "moving to trigger.dev"`
2. `factory dispatch move <job>`: it first proves the public route accepts this host's signature,
   then switches the job on, creates its schedule (its own cron line, in the host's timezone) and
   runs `cron sync`, which removes the cron line. If a step fails, nothing stays changed.
3. Watch the first run end in the trigger.dev dashboard and in `factory job list`.
4. `factory supervisor silence <job> --off`: the missed-window and failure findings watch the job
   exactly as before.

Start with `build` (running it twice is harmless) and move `supervise` last.

### Rollback

`factory dispatch back <job>` switches the job off (the route refuses it at once), puts the cron
line back with `cron sync`, and deletes the schedule. The first two work while trigger.dev is
unreachable. A line someone commented out by hand in the installed crontab stays paused: the
command prints it, and `move` refuses a job paused that way.

Before rolling a release back, run `factory dispatch back` for every moved job, whatever the older
version is, check out the older version, then stop the process on port 3048. An older route may lack
a job in its allowlist, or its watchdog line may still be `#off`. A version without the route is
worse: its `cron sync` puts every cron line back and its `job run` takes no lock, so a job could
otherwise run twice at once. Write down every job you brought back: once the fix ships, move each
one again with `factory dispatch move <job>`.

### While jobs are moved

- trigger.dev or the public hostname down means moved jobs do not run. While `supervise` is still on
  cron, its missed-window findings show it on the page (they file no inbox item). An Uptime Kuma
  heartbeat alerts where one is configured: set one up before moving `supervise`.
  `factory dispatch back <job>` brings a job home.
- A run that failed on the host fails in trigger.dev and is not run again there. Retries cover only
  a host that did not answer. They attach to the process already started; if the route restarted in
  between, the run fails with "unknown run" and the job is not started again: read its log.
- A release that changes a moved job's timing in `deploy/crontab.txt` updates its schedule: `factory
  cron sync` does it. If trigger.dev cannot be reached then, the sync prints a warning and the job
  keeps its old timing until the next sync or `factory dispatch move <job>`.
- trigger.dev spreads runs over an hour unless a schedule asks for no window, which `move` does. Its
  free plan may still apply a 60-minute window (never past the next run); `move` prints a warning
  when it does.
- The running route keeps the code it started with. After a factory release, stop the process on
  port 3048 and its watchdog starts the new one. With the watchdog line `#off` or paused, start it
  with the command of the `factory-dispatch-boot` line.
