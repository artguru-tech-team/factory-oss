# Factory dashboard: decisions from prototype validation

Prototype `factory-linear.html` validated by the owner on 2026-10-28 ("it's good"). The product build follows it.

## Product
- One dashboard for every product (Acme, Widget, Gizmo, …), switchable; used on desktop and phone.
- T3 Code stays the control panel and is the agent registry (threads, subagents, provider sessions, runtime requests in `~/.t3/userdata/statev2.sqlite`, read-only). No Mission Control fork for now.
- Projects = Notion Product Roadmap rows (FEAT-N). Three kinds:
  - build: phases with merged / in PR / blocked / to do, due dates, project graph (scope vs merged, velocity, predicted finish), optional scopes (e.g. "Before the flip");
  - loop: metric vs baseline and target, experiments kept or discarded, running experiment;
  - run lane (one per product): intake vs closed over 14 days, oldest open item.
- Health: builds from predicted finish vs last due date (≤0 on track, 1–4 at risk, 5+ off track); loops from the latest agent update, "No update" after 3 idle days; run lanes at risk past 10 days oldest (RUN_MAX_AGE).
- Projects sorted by: has a decision waiting, off track, at risk, on track; quiet loops fold away; run lane last.

## Interface
- Visual authority: DESIGN.md (Linear style reference), dark only, embedded Inter, acid lime only on Save answer.
- Home: status line ("N waiting on you" first), inbox with answers in place, project cards. All view: one list per product.
- Project opens in a peek drawer (bottom sheet on phone), ←/→ and swipe between projects, project strip with health.
- Every chart carries its own key at both sizes.
- Keyboard: j/k, Enter, 1–4, Ctrl/⌘+Enter.
- Gamified view: Habblaud, fed from the same registry.

## Access
- Cloudflare Access login in front of dash / app-dash (owner only), Access JWT checked at origin. Through the tunnel the Access login alone opens factory.example.com (2026-10-29: no key in the owner's links); requests from this machine still need `?k=`.

## Still open
- Project-management skill that makes agents keep plans, updates and Notion journals current (to build with the `factory` CLI).

## Message an agent (validated 2026-10-29)
Prototype: `~/factory-pages/proto-messages/factory-messages.html` (screenshots alongside). The owner: "proto ok", keeping the three recommended defaults.
- A **Message** action on each T3 agent in the Agents tab opens an **inline** compose box under that row (not a drawer); 2,000 characters, Ctrl/Cmd+Enter sends, Send is the one lime action.
- Delivery shows **queued → delivered / failed** (with reason and Retry). No "read" receipt.
- The agent's history under the box mixes the owner's messages and the **answers delivered to it** (one list per agent), each clearly tagged.
- Agents outside T3 show Message disabled: "not in T3: no way to deliver".
- Relay not configured: Send disabled with the real fix ("copy the Webhook URL from T3 Settings → Scheduled tasks → factory relay, then `factory relay set --webhook '<URL>'`"), not the prototype's T3 Connect wording.
- Transport: the same relay as answer push (factory outbox → T3 webhook task → `t3_thread_send`).

## Skills and Tokens views (validated 2026-10-29)
Prototype: `~/factory-pages/proto-skills-tokens/factory-skills-tokens.html` (screenshots alongside). The owner: "proto ok". The build follows it; defaults below settle the prototyper's open questions.
- **Skills** is one registry across products: the product tabs do not filter it. Grouped by purpose, with search and a group filter, as in the prototype. Source: the skill folders agents load (`~/.claude/skills/*/SKILL.md`, `~/.agents/skills/*/SKILL.md`, and installed plugins `~/.claude/plugins/installed_plugins.json` frontmatter: name, description). Group: a mapping in `factory/skills_groups.json`, anything unmapped goes to "Other". "Used by" and "last used" come from real skill calls in agent transcripts over 30 days (`tool_use` with name "Skill" and input.skill, or `<command-name>` commands), linked to T3 threads via `nativeThreadRef.nativeId` and handles via `t3.handles()`; when a skill has none, show "—", never invented data.
- **Tokens** stacks the daily bars by provider, with 24 h / 7 d / 30 d windows and the per-agent table (handle, provider, model, input, output, cache, est. cost). Antigravity and OpenCode tokens are read from their own stores (OpenCode `~/.local/share/opencode/opencode.db`; Antigravity `conversations/<id>.db` protobuf), linked to T3 threads by `nativeThreadRef.nativeId`, so they are not "Unrecorded". "No data" remains for agents outside T3 and for windows a source does not cover, saying why.
- **Cost** is an estimate in USD with the EUR figure beside it, as in the prototype, from a per-model price table in the repo; a model missing from the table shows "—".
- Empty, loading and error states as in the prototype.

## Assign an agent (validated 2026-11-07)
Prototype: `~/.factory/protos/factory-assign-an-agent-from-a-project-s-agents-box/v1.html`. The page follows it, with the template's lime primary button instead of the prototype's purple.
- On a project's page the Agents box has **Assign an agent** (empty box) or a small **+ Assign** in its header (non-empty). A sheet (the page's drawer pattern, a bottom sheet at 390 px) has two tabs: **New agent** (provider, brief) and **Existing session** (a live session with no project, plus a message). The brief is pre-filled from the project's latest update and Next items.
- **The page never launches threads.** A new agent is requested from a **dispatcher session**: a live T3 thread named in config `assign.dispatcher`. The page messages it the project, provider and brief, and the dispatcher launches a worktree thread (an account with quota, per the workhorse policy) and runs `factory agent assign <project> --thread <id>`. Dispatcher unset, a subagent, or not open in T3 (an idle dispatcher, quiet for days, still counts): "offline", and the API answers 409 with `factory config set assign.dispatcher <thread>`.
- **Explicit thread-to-project link**, in one place: `thread-projects.json` `{thread: project}`, written by `factory agent assign` (and by the page for an existing session). `t3.thread_project()` checks the thread's own link, then its own title, then an ancestor's link (so a delegate inherits it), then the root's title: a delegate whose title names a project keeps it, and a linked root's title never outvotes its link. With no link it is the plain title match, unchanged; a link to a project that no longer exists is ignored. Every caller passes the thread id and the links loaded once per loop, so a link can never be missed.
- Providers are a fixed list: `claude`, `antigravity`, `opencode`. `factory quota` gives the dispatcher the per-account quota, and the dispatch message names the accounts free for the default worker family, so one family at 100% never reads as the whole account being out. The page shows the same numbers on the Quota board (below).
- A new-agent ask is recorded in `assign-pending.json`. The Agents box shows it as a **"starting"** row (provider, "asked N min ago"). After **30 min** it turns red: "Not started: check the dispatcher session". It is dropped at **24 h**. It ends when the dispatcher runs `factory agent assign` for that project. Another agent already on the project taking a turn does not end it.
- A second new-agent ask while one is "starting" (under 30 min) is 409; the sheet then offers "Start another agent", which sends `force`.
- Existing session: the dispatcher thread is refused; re-sending to a thread already linked to the same project is allowed (Edit brief after a failed delivery); a thread linked to another project is 409, re-checked under the store lock.
- Delivery reuses the relay: the response is the outbox entry, and Retry is `/api/messages` `{retry: id}`. Existing session: the thread must be live, not a subagent, and on no other project.

## Session search and messaging from Waiting on you (validated 2026-11-10)
Prototype: `~/.factory/protos/factory-search-sessions-by-name-and-message-a-session-from-waiting-on-you/v1.html`. The owner answered: "do what you proposed".
- **Search** in Assign an agent › Existing session: a text box focused when the sheet opens, matching the session title and handle (case-insensitive substring), the match highlighted, "N of M match". Enter picks the first match, Escape clears the box. Running sessions are listed first, failed ones last.
- **Message the session** sits under Save answer on an open Waiting on you row, outside the answer form (typing there never marks the answer unsaved; Cmd/Ctrl+Enter there sends the message, not the answer).
- The message goes through `POST /api/messages` with `item`: the server quotes the question on one line (`About d32 (<title, cut at 120 characters>): <text>`) so the agent knows what it is about.
- A question with **no session** (asked outside T3) shows a searchable picker over every live session that can take a message. **Picking a session links the question to it by default** (checkbox on, `link: true`): the row's badge shows that session and later answers go there. An answer saved before the link is relayed to that session when the link is made. The link is written only after the message is queued, and never overwrites a thread the question already has.
- A question whose session is no longer open in T3 says so and offers no compose box.
- Follow-ups from the PR #93 spec check (issues #94 to #97): the server answers 400 when `item` has a thread and `thread` is another one, naming that thread; the row badge uses the thread the server reports (`itemThread`, on success and on that 400), not the one the page asked for, and the typed text stays; auto-refresh waits for typed text, a send in flight, or a message that failed in the last 5 minutes (counted from the failure, so a retry that fails again gets 5 more minutes), and no longer for a picked session alone. Browser test: `tests/test_session_msg_browser.mjs`.

## Roadmap view (validated 2026-11-09)
Prototype: `~/factory-pages/proto-roadmap/factory-roadmap.html` (screenshots `rm-*.png` beside it). The owner validated v1 from the Prototypes tab. Defaults below settle the two questions left open.
- New nav entry **Roadmap**, product tabs as elsewhere plus "All products". Four lanes: **Now** (1–2 months, being built), **Next** (3–6 months, to decide), **Later** (6+ months, with a folded **Icebox**), **Done** (in prod, newest first, 4 shown then "Show N older").
- The owner manages it: drag between lanes and reorder, or the ⋯ menu (up one, down one, move to a lane, mark done, open details). The order in Now is the priority agents follow, shown as P1…Pn.
- **Now holds at most 7 per product, for every product** (default; config `roadmap.cap`). Moving an 8th in opens "Now is full": pick one to move to the top of Next, then Swap.
- Mark done on an item whose plan is not finished asks for confirmation ("is at m/t units. Mark it done anyway?").
- Add an idea at the top of Next and Later. A product with no items shows the empty state with one input that adds to Next.
- Details drawer: title, lane, target date, "Why it matters / what done means (agents read this)", read-only source status, progress (units), agents running now, links (project page, source row), journal. Save writes through.
- **Mismatch flag kept** (default): "Built, not in Now" (lane is not Now and the linked project has a running agent) and "Finished, not marked done" (linked plan has all units merged, lane is not Done). A banner counts them with "Show only these"; the drawer offers Move to Now / Ask agents to pause it (relay message to the project's thread) / Mark done.
- Every change shows a toast "… Agents see it at their next session start." with Undo. A failed source write rolls the card back and shows the error with Try again.
- A product whose roadmap lives in Notion reads it on build and writes moves back to Notion. Notion unreachable: that product turns read-only with "Notion did not answer…, shows the copy from HH:MM" and other products still work.
- Agents read the roadmap with `factory roadmap list <product>`.

## Quota board (validated 2026-11-18)
Prototype: `~/.factory/protos/factory-quota-board-remaining-quota-per-worker-account/v3.html` (v1 and v2 were sent back for wrong data and for ignoring the design system). A **Quota** view in the dashboard, dark only, on the page's own tokens (lime only on Save).
- **Dispatcher read** comes first: one sentence ("N of M routes are open. The next launch goes to X, then Y, Z"), or "Nothing can run" when every route is closed (the route command exits 1 and the dispatcher files one `factory ask`). A computed banner above it appears when one family is out on most accounts and names the accounts still open.
- **Try a task** has two checkboxes, *Needs a Claude model* and *Has private code*, and a "Why not the others" list with one reason per skipped route.
- **Route order**: Antigravity Gemini, Antigravity Claude and GPT, OpenCode free, OpenCode paid plan, Claude. Within a rank the most left first. A route is skipped when the task needs a Claude model and the route has none, when the task has private code and the route is a free model, when it is out, when its quota is unknown (never assumed open), or when it has under 15% left (kept for small tasks).
- **Sources, in order**: (1) the per-account readings the host app already writes (no probe, no quota spent); (2) a run that dies with a limit message marks that one family Out until the reset it names, which also covers plans with no reading; (3) a hand entry, set from a cell. A newer reading replaces a mark that is older than it, except a run mark that names its reset, which stands until then.
- **One error marks one family**, never the whole account. An unreadable source shows Unknown, never a stale number as fine.
- **Accounts** are a list with one cell per family (meter, percent, window, back-on date, source and age). The source line is shown once per section and only on a cell that comes from a run error or a hand entry. A cell opens an inline editor under its row (no modal), Esc closes it, and focus returns to the cell.
- **Run errors the board caught** lists the last 24 hours: who, the error text, what the board did.
- States: loading, nothing set up, source unreachable. On a phone the accounts list is long; it is collapsed by default (the dispatcher read and the banner stay in the first screen).
- Agents never read the page; they run `factory quota route` for the ordered picks and `factory quota mark` when a run dies on a limit message. The dispatch message says so, with `--private` and `--needs-claude` for the task. A mark names a family the account has; a back-on time must be in the future and at most 35 days away.
- **Deviation from the prototype**: the hand-entry editor has State (*Has quota* or *Out*), *Percent left* and *Back on*, plus *Use the reading* to drop a mark. The prototype's *Low* state is gone because it invented a number; *Low* is any percent under 15.

## Autopilot event wakeups (validated 2026-11-19)
Prototype: `~/factory-pages/proto-wakeups/factory-wakeups.html` (screenshots `wakeups-*.png` beside it). The owner validated v1 from the Prototypes tab.
- Besides the timer, an autopilot project can wake on three events on its **linked PR** (the newest open PR in the project's `prs`; after a merge, the PR that merged): **CI finished** (green or red, naming the failing checks), **PR merged**, **Changes requested** (a new review in that state, naming the comment count). All three are **off by default**.
- The timer can be **Off**. Saving a project with the timer off and no event on is refused: "Turn on the timer or at least one event."
- Events are found by `factory autopilot run` (cron, every 30 min): it reads the linked PR's state and compares it with the last state it saved for that project. Only a change makes an event, so the same CI result or review never wakes twice.
- A session that is working or waiting on the owner does not get the event at once: the event is **held**. When the session is idle, the project gets **one nudge** that lists every held event, oldest first. A failed session keeps them held (same rule as the timer: "check the session").
- Event wakes **share the timer caps** (4 per project per day, 12 per day overall). At the cap the events stay held until the next day.
- The sensitive-goal gate applies to event nudges as to timer nudges.
- Nudge texts: "CI finished on #95: 2 checks failed (test, lint). Fix them and continue." / "CI finished on #95: all checks passed. Continue with the next step." / "#95 merged. Continue with the next step of the plan." / "Review on #95 asked for changes: 3 comments. Address them."
- **GitHub unreachable**: event checks pause (chips shown as paused, history line "PR events paused: GitHub unreachable"); timer nudges continue.
- Page: a **Wakes on** column with chips (Timer Nh / Timer off, CI finished, PR merged, Changes requested; greyed with "No PR linked yet" when the project has none), a **Held** count column, a strip above the table naming held events per project, and the next timer time plus the last event check under it. A row opens a **history** drawer (woke, held, skipped, cap). The Edit dialog has the three event checkboxes and a preview of the nudge text for each source.
- On a phone each project is a card.

## Agents view: failure reason and 7-day success rate (validated 2026-11-19)
Prototype: `~/factory-pages/proto-fail-reason/factory-fail-reason.html` (screenshots `fail-*.png` beside it). The owner validated v1 from the Prototypes tab.
- A **failed** row reads `Failed · <reason>` with a one-line hint under it. Clicking the state (tap on a phone) opens the raw error text and its source ("last item · type error"). A failed run with no error item reads `Failed · Unknown`, "No reason recorded."
- The reason comes from T3's own typed failure on the run's last `error` turn item (`failure.class`, `failure.code`, `failure.resetAt`, `failure.message`), not from parsing text where a code exists. Reasons, in display order:
  - **Quota used up**: class `usage_limit`, or code `provider.quota` / `provider.free-limit`. Hint "Resets in 6 d 18 h. Relaunch on another account." from `resetAt`; without one, "Relaunch on another account."
  - **No capacity**: code `UNAVAILABLE` or a "No capacity" message. Hint "Provider busy. Retry in a few minutes."
  - **Startup timeout**: a "timed out" or "sent nothing for" message, or code `provider.transport`. Hint "Retry the turn."
  - **Plan limit**: code `provider.go-limit` (5-hour, weekly or monthly). Hint "Switch to a free model." (The prototype said "Monthly limit"; the real data has three windows, so the label names the plan.)
  - **Provider error**: any other failure. Hint "Open the thread to read the log."
  - **Stopped**: an interrupted run with no error item (stopped by hand). Hint "Stopped before it finished. Send a message to continue." (Added in review: 41 interrupted runs in 30 days had no error and read as Unknown.)
  - **Unknown**: no error item for the failed run.
- A toolbar line above the table: "Last 24 h: N failed · 5 quota · 2 no capacity…". Each reason is a button that filters the table to it. A **Failed only** switch, a "N of M" count and Clear when a filter is on.
- A **7-day success rate** strip, one chip per provider · model seen in the list, worst first: provider, model, "55% ok · 68 runs", a meter. Clicking a chip filters the table to that provider · model; clicking it again clears. Rate = completed runs / (completed + failed + interrupted + rolled back) over runs finished in the last 7 days, across every T3 thread (not per product). Cancelled runs do not count.
- **T3 database unreadable**: the page keeps the last list it read, with every state shown as "Unavailable", the strip and the 24 h line hidden, and a banner naming the error and the time of the last good read.
- **No tokens box** above the Agents table (the Tokens view has it); tokens stay as a column.
- On a phone each agent is a card; the strip scrolls sideways.

## PM liveness: the PM verifies the agents it launched (2026-11-26)
The plan's phase 6c: after the PM starts an agent, it reads the thread back and, when the death was a quota one, relaunches it — the dispatcher's own rule (read each new thread about a minute after launch; on a limit failure mark the account, then take the next route pick), driven by the engine instead of trusted to the dispatcher noticing.
- `factory pm fill` (cron, every 30 min, busy 0 included) reads back the thread of every agent the PM launched within the hour (`pm.json` `sent` carries the thread title; a send younger than a minute may just not be up yet). Nothing sent, no T3 read. An agent the owner undid or skipped, and a send on a snoozed project, are left alone.
- A thread that failed on a limit message with no reset time gets **one** relaunch ask, claimed per agent under the lock and counted against the daily cap; it shows in What I did as kind `relaunch`, with Undo. A limit with a reset time is left to T3's own resume; every other death stays the supervisor's relaunch; a send with no thread is still starting.
- The ask tells the dispatcher to run `factory quota mark <account id> <family> --error "<the limit message>"` for the account **it** picked, then relaunch on the next pick of `factory quota route`, titled `<title> (relaunch)`. The engine cannot name the account itself: T3 records no account ids, so the mark goes through the dispatcher, the one party that knows it — the same rule the dispatch brief already gives it.
- The supervisor yields what the PM claims (`pm.death_claims`): a dead thread the PM sent in the last hour, or one whose relaunch was asked in the last day, is the PM's; every other death stays the supervisor's. Without the hand-off both would relaunch the same thread in the same cron minute.
- A relaunched unit thread (`Next unit on X (relaunch)`) counts as its project's running unit, and the PM never asks twice for one death: the second death of a "(relaunch)" title is the supervisor's died-twice escalation.

## Infra lane: VPS and servers run by an agent (validated 2026-11-25)
Prototype: `prototype/infra.html` (v4). The owner validated Approach B ("B") on ask `a1746`.
- **Layout (Approach B - Server Fleet Topology)**: Host-centric operational matrix (`db-01.example.com`, `node-1.example.com`, `worker-01.example.com`) showing machine vitals (RAM, disk, CPU progress meters with safety thresholds), active runbooks, and inline action levers.
- **Auto-Remediation Policy (d1127)**:
  - **Safe fixes run unattended**: Restarts of non-stateful services, purging journal logs older than 7 days (`journalctl --vacuum-time=7d`), and unlinking idle worktrees (`factory sweep worktrees --idle 7d`) run automatically without waking the owner.
  - **Risky fixes require owner approval**: Package installation, firewall changes, config file edits (e.g. `/etc/keydb/keydb.conf`), and production stateful database actions wait for owner approval via inbox action items with visual diffs and expected impact analysis.
- **Runbook Execution**: Automatic runbook restarts use exponential backoff (`[1.5, 3.0, 6.0, 12.0, 30.0, 60.0]` seconds) per d1229 and never rerun a task that changes state. Terminal logs of unattended runs are preserved and inspectable.
- **Health Checks Matrix**: 6 check categories polled every 30 minutes across all nodes: Disk, Memory, Services, TLS certificates, Backups, and Crons.
