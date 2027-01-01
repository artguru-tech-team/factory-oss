# Factory dashboard: decisions from prototype validation

Prototype `factory-linear.html` validated by the owner on 2026-10-28 ("it's good"). The product build follows it.

## Product
- One dashboard for every product (Acme, Widget, Gizmo, …), switchable; used on desktop and phone.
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

## Still open
- Project-management skill that makes agents keep plans, updates and Notion journals current (to build with the `factory` CLI).

## Message an agent (validated 2026-10-29)
Prototype: `~/factory-pages/proto-messages/factory-messages.html` (screenshots alongside). The owner: "proto ok", keeping the three recommended defaults.
- A **Message** action on each T3 agent in the Agents tab opens an **inline** compose box under that row (not a drawer); 2,000 characters, Ctrl/Cmd+Enter sends, Send is the one lime action.
- Delivery shows **queued → delivered / failed** (with reason and Retry). No "read" receipt.
- The agent's history under the box mixes the owner's messages and the **answers delivered to it** (one list per agent), each clearly tagged.
- Agents outside T3 show Message disabled: "not in T3: no way to deliver".
- Relay not configured: Send disabled with the real fix ("copy the Webhook URL from T3 Settings → Scheduled tasks → factory relay, then `factory relay set --webhook '<URL>'`"), not the prototype's T3 Connect wording.

## Skills and Tokens views (validated 2026-10-29)
Prototype: `~/factory-pages/proto-skills-tokens/factory-skills-tokens.html` (screenshots alongside). The owner: "proto ok". The build follows it; defaults below settle the prototyper's open questions.
- **Skills** is one registry across products: the product tabs do not filter it. Grouped by purpose, with search and a group filter, as in the prototype. Source: the skill folders agents load (`~/.claude/skills/*/SKILL.md`, `~/.agents/skills/*/SKILL.md`, and installed plugins `~/.claude/plugins/installed_plugins.json` frontmatter: name, description). Group: a mapping in `factory/skills_groups.json`, anything unmapped goes to "Other". "Used by" and "last used" come from real skill calls in agent transcripts over 30 days (`tool_use` with name "Skill" and input.skill, or `<command-name>` commands), linked to T3 threads via `nativeThreadRef.nativeId` and handles via `t3.handles()`; when a skill has none, show "—", never invented data.
- **Tokens** stacks the daily bars by provider, with 24 h / 7 d / 30 d windows and the per-agent table (handle, provider, model, input, output, cache, est. cost). Antigravity and OpenCode tokens are read from their own stores (OpenCode `~/.local/share/opencode/opencode.db`; Antigravity `conversations/<id>.db` protobuf), linked to T3 threads by `nativeThreadRef.nativeId`, so they are not "Unrecorded". "No data" remains for agents outside T3 and for windows a source does not cover, saying why.
- **Cost** is an estimate in USD with the EUR figure beside it, as in the prototype, from a per-model price table in the repo; a model missing from the table shows "—".
- Empty, loading and error states as in the prototype.

## Assign an agent (validated 2026-11-07)
Prototype: `~/.factory/protos/factory-assign-an-agent-from-a-project-s-agents-box/v1.html`. The page follows it, with the template's lime primary button instead of the prototype's purple.
- On a project's page the Agents box has **Assign an agent** (empty box) or a small **+ Assign** in its header (non-empty). A sheet (the page's drawer pattern, a bottom sheet at 390 px) has two tabs: **New agent** (provider, brief) and **Existing session** (a live session with no project, plus a message). The brief is pre-filled from the project's latest update and Next items.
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
- A relaunched unit thread (`Next unit on X (relaunch)`) counts as its project's running unit, and the PM never asks twice for one death: the second death of a "(relaunch)" title is the supervisor's died-twice escalation.

## Infra lane: VPS and servers run by an agent (validated 2026-11-25)
Prototype: `prototype/infra.html` (v4). The owner validated Approach B ("B") on ask `a1746`.
- **Layout (Approach B - Server Fleet Topology)**: Host-centric operational matrix (`db-01.example.com`, `node-1.example.com`, `worker-01.example.com`) showing machine vitals (RAM, disk, CPU progress meters with safety thresholds), active runbooks, and inline action levers.
- **Runbook Execution**: Automatic runbook restarts use exponential backoff (`[1.5, 3.0, 6.0, 12.0, 30.0, 60.0]` seconds) per d1229 and never rerun a task that changes state. Terminal logs of unattended runs are preserved and inspectable.
- **Health Checks Matrix**: 6 check categories polled every 30 minutes across all nodes: Disk, Memory, Services, TLS certificates, Backups, and Crons.

## Videos and images where the owner writes to an agent (validated 2026-12-09)
Prototype: v3 on the Prototypes tab.
- Three fields: inbox answers, the roadmap "what done means" note, prototype send-backs. On an inbox item the files go with the answer, never as a new ask. On a prototype they sit next to the comment.
- Videos and images only: MP4, MOV, WebM, PNG, JPG, GIF, WebP. Picked, dropped or pasted. A paste of text only, or of text plus a picture of it, stays text.
- At most 10 files per message, 200 MB each, no total per message. Each uploads on its own; a refused file does not cancel the others. Save refuses until every upload has succeeded or been removed.
- The agent gets the files and no transcript. No screen recording from the page.
- In the build: the summary of what an agent receives appears only with an attachment, so a plain answer looks as before.

## Snooze an inbox item (validated 2026-12-09)
The owner validated version 2 of the prototype.
- Presets: a day ahead; the coming Monday; one month ahead on an equal date (clamped when the month is shorter); or any later date. The clock button or `s` opens them.
- Snoozed work sits in its own **Snoozed** section, out of every waiting count. Answering, moving and waking it stay possible.
- Wake-up is **08:00 UTC** on the chosen date, Saturdays and Sundays too, and a woken item takes the first place. Waking by hand behaves alike.
- The PM's morning run lists what sleeps in a single sentence under its steps ("Snoozed, nothing to do"), keeping the 5-step cap for decisions. Sleeping items never cause a memo by themselves.
- A memo has no snooze: while one stays open, no newer one gets filed.

Chosen while building, not part of the validation:
- The growth memo, the merge batch and the retro have no snooze either, for the memo's reason.
- A session whose only open question sleeps can still file a new one from chat, from a message written after the snooze.
- Only an owner snoozes.
- Agents of a project with a sleeping question remain held, since nobody answered it.

## Inbox Focus mode (validated 2026-12-25)
The owner validated version 1 of the prototype, with nine acceptance cases.
- A **Focus** button on the Inbox opens one waiting item at a time, full width, with "N of M left". Keys: `1` to `4` pick an option, `Enter` answers (the note is optional), `S` snoozes, `N` sends the item to the end of the queue, `Esc` exits. Enter with no option picked answers nothing and says so.
- Order: the item with the most agents, projects and PRs waiting on it first; a tie goes to the sooner deadline; no deadline last; then the one asked first. Each card says why it is first.
- When the queue is empty, "Inbox clear" shows the answered, snoozed and skipped counts and when the next snoozed item returns.
- Focus is disabled while the inbox is empty, loading or in error (error offers Retry). At 390 px the Snooze, Next and Answer bar stays at the bottom of a long card, and nothing scrolls sideways.

Chosen while building, not part of the validation:
- The Inbox items carry no blocking or deadline data, so the build derives it (`build.focus_data`): agents are the waiting sessions that asked the item (and the session that started the asking one); a project counts as 1 when it is live and a phase has blocked units; PRs are the open PRs the item names, by link or `#N` of its project. The deadline is the soonest due day of an unfinished phase of its project.
- Focus answers and snoozes through the Inbox's own requests and role checks. A viewer reads the card and gets no options, Answer or Snooze. A member sees only the items the Inbox lets them answer; only the owner snoozes.
- The Focus snooze times follow the browser's clock: "1 h" is an hour from now, "Tonight" is 20:00 (three hours on, on the hour, once 20:00 is under an hour away or past), "Tomorrow" is 09:00 and "Next week" is 09:00 seven days ahead. The page converts them to a UTC timestamp, so `POST /api/inbox/snooze` also takes `YYYY-MM-DDTHH:MM:SSZ` in the future and within 14 days. The sheet, the toast and the Snoozed list show the return time in the browser's time zone. The day form still comes back at 08:00 UTC and is now capped at 365 days.
- A redraw of the open card (the 30 s poll, window focus) leaves an unchanged card alone, and keeps the scroll, the note, the caret and the picked option when the card is rebuilt. Esc keeps a half-typed Inbox answer. Opening Focus moves keyboard focus into the card, Tab stays inside the overlay, and Esc returns focus to the Focus button.
- "Why this is first" says "Next after the ones you skipped" when a skipped item would have ranked above, and "same deadline; it has waited longer" for equal deadlines. A bare `#N` in an item counts as a PR only when the project has one PR with that number (two repos with the same number count none).
- Attachments are not in Focus: a card takes a text note only. Open the item in the Inbox to attach a video or an image.

## The phone app (validated 2026-12-25, prototype `factory-f4-pwa-for-the-factory` v2)
The owner's answers: the Inbox comes up first (messages, snooze, waiting approvals); no key in any address, rework sign-in; one daily digest notice of CI and merge results, nothing else; one install per product team instance.
- An installable app per instance at `<instance>/m/`, tabs Inbox, Digest, Settings. Inbox: approvals, urgent items and messages with their options, Snooze (later today, tomorrow 09:00, Monday 09:00, a date), Snoozed list with Bring back, Undo.
- Pairing from the desktop (Settings › Phones › Add a phone): a QR for `<instance>/pair?r=<request id>` that any scanner opens, or an 8-character code (XXXX-XXXX) typed in the app; 5 minutes, once. The phone shows a number, the desktop picks it among three; a wrong pick or Deny cancels. Nobody gets in by scanning alone.
- One notice a day at the phone's time (default 08:00): yesterday's CI passes and failures and the merged PRs; tapping it opens the Digest. Offline: the last saved inbox with a banner, answers queued and sent when back online. Removed in Settings › Phones: the next request is refused and the app wipes what it saved.

Chosen while building (recorded as applied asks d3479 and d3480):
- No passkey: the session is an HttpOnly cookie, renewed on use, ended after 30 days unused (the prototype's Skip path).
- The digest day is yesterday in UTC over the products' repos; an empty day sends no notice. Answers and snoozes leave the phone 5 s later, so Undo cancels them.
- The manifest names the app "Factory" on instance #1 and "Factory <instance id>" elsewhere, with its own icon colour, so it never says which instances exist.
- The desktop on this machine keeps `?k=` as before: a cookie on `127.0.0.1` goes to every port of the machine, and dropping `?k=` from the address turns every scripted hash navigation into a full reload. A one-time local login is the follow-up (ask d3485).
- A push subscription is dropped only on 404 or 410 (the Web Push meaning of "gone"). Any other refusal keeps it and the day unsent and makes `factory phone digest` exit 1 with the status and the push service, since a bad VAPID key or subject hits every phone alike. A 4xx that will not change on retry (not 404, 410 or 429) marks the day as attempted for that phone (`failed`), so later runs that day skip it instead of failing 96 times; the next day, or a new subscription, tries again. The app compares its subscription's key with the server's each time it opens and subscribes again when they differ, so a changed key heals once the phone is opened.
- A phone paired with the machine key stops being an owner when `factory key rotate` changes the key (`phone.who` compares the fingerprint of the machine's key, never an instance's own `.key`, saved at pairing). The typed code is 8 characters from the Crockford base32 alphabet (no I, L, O, U), shown as XXXX-XXXX, case, dash and spaces ignored: about 1.1e12 codes, so guessing is hopeless at 10 tries per 5 minutes per /64 (typed codes only: the QR link carries a 128-bit token and is not counted, so a stranger on the same network cannot block the owner's scan) and no request has a miss budget. A wrong code never touches anyone else's request; a typed code that starts nothing (unknown, closed, expired or already scanned) always answers the same 400 "wrong code". The attempts file keeps at most 500 clients, expired windows first, then the oldest; a table that is full never refuses a new client. A second typed code on a request already scanned is refused and cancels nothing; a second scan of the QR link still cancels it. A digest day that is empty with a repo GitHub did not answer is not marked sent and is tried again.
- Every typed code (wrong, expired, used or right) counts against its client: 10 in 5 minutes, kept in a file in the machine's home so a restart does not reset it, never per instance, so nobody can block the owner's pairing. The client is the tunnel's `Cf-Connecting-Ip` only on a request from this machine that carries `Cf-Ray`, else the socket's address.
- A phone answer on an item already answered elsewhere is refused (409), so a late offline answer never replaces a newer one.
- Each instance's app keeps its offline data under its own address in the shared storage, and signing out wipes only that.
- Only an owner pairs a phone, and the phone acts as that owner, checked again on every request.
- The phone digest reads GitHub with the machine's login on every instance, added ones too (owner decision d3509). It is the one read that passes the added-instance door (`sources.run(..., machine=True)`), and only as `gh run list` or `gh pr list` on a repo listed under its own id in `machine_repos` of the machine's config.json for an added instance (`{"<instance id>": ["owner/repo"]}`; PM decision, applied and reversible: an added instance never reads instance #1's product repos or another instance's, and an old list-shaped value grants nothing, with a doctor warning naming the new shape), and on instance #1's own products too (`sources.machine_repos`, enforced in `run`, whoever calls); a repo an added instance lists that is not allowed shows as "Not read" in its digest, never as a GitHub outage; every other gh call on an added instance is still refused. A push service that does not answer leaves the day unsent, so the next run tries again.
- The phone's Inbox is what waits on the person who paired it, by the desktop's rule (`team.waiting_on`): no `applied` items, and no items sent to a teammate or a worker.

## Share a prototype outside the factory (validated 2026-12-28)
The owner validated version 5 of the prototype, with ten acceptance cases (c62 to c71, c71 manual).
- The person outside sees one prototype, chosen each time the owner shares it, and nothing else from the factory.
- The owner picks who opens it: anyone with the link, or only people invited by email, who confirm their address with a 6-digit code sent to it.
- The owner picks how long it works: until switched off, for a set time (1, 7 or 30 days) or until a date. Any link can be switched off at any time, and switched on again; a link whose time is up asks for more days.
- They can try the prototype; nothing they do is saved. A note says so, and Start over or a reload returns it to its first state.
- A link shows the version picked when sharing. Versions added later are not shared: the row says "vN is newer, not shared", and "Show vN instead" moves the same link to it.
- Sharing lives in the prototype's panel on the Prototypes screen (a "Share outside the factory" box); the list row shows "Shared · N" for the working links.

Chosen while building, not part of the validation:
- Outsiders reach a separate server, `factory share serve` (port 3049), like the public office: it has no route into the dashboard. Its public host and `share.url` are set up by the owner.
- Tokens are derived, not stored (HMAC of the link id with a per-instance key; `shares.json` keeps a SHA-256), so the owner can copy a link again later. Codes last 10 minutes with 5 tries and 3 mails per 15 minutes; a session lasts 12 hours. The prototype frame has no network and no form target.
- Mail uses the instance's existing mail settings (`notify`); invited people are mailed the link when it is created. While `share.url` is unset nobody is mailed (the link would be 127.0.0.1): the owner sends it.
- Only the owner sees and changes links (`/api/shares`, reads too): a link is a credential and the invited emails are personal data.
- Daily caps per link: 10 codes and 20 wrong codes per address, 50 wrong codes in all (link-wide: past it no invitee can get in that day, so whoever knows invited addresses can block the link for a day; a new link is the way out), and 100 asks from addresses that are not invited. Past those 100 asks, every address gets "If <address> is invited, we sent it a code" (the check and the code run in the background for every address), so neither the answer nor its timing shows who is invited (inbox d3593). At most 4 of those background checks run at once per instance home (one share server serves every instance, so one instance cannot use up another's); a flood of strangers' asks past the cap can keep every slot busy, so an invitee's code is then lost, not only late, while the flood lasts. past that an ask is dropped with the same answer, so a flood never piles threads onto the json lock. Below the cap an address not invited is told so (case c64), which tells it apart from an invited one: the 100 asks bound that. The cap hides who is invited on the email form only: on the code form a wrong code for an address that holds a code is recorded (a write) and one for any other address is not, so the answer time still tells them apart. Equal work there would mean a json write under the instance lock for every stranger's try, which is the flood the cap exists to stop, so it is left as is.
- Views are counted in `share-opens.json` under their own lock, so outsiders opening a link never wait on or hold the instance's json lock.
- Deleting an instance's `.share-key` kills all its links; the owner's screen then shows each as "Key deleted, make a new link".

## Prototype gate (2026-12-28)
- `factory proto add` runs a multi-step gate by default (`proto.gate`, disable with `false`): `evidence.json` (captured current app screens or `new_surface`, design system files or `none`, related prototypes from `factory proto context`, `shape` brief, `answers` when the newest version was sent back, optional `waive`; `base` and `design_system` may be inherited while the prior capture is under 14 days old), 5 to 10 acceptance cases (`--cases`, unless copied from the previous version), headless Chromium render checks at 1440x900 and 390x844 (`proto.browser`), and detector checks (`proto.detector`, exit 0 clean, exit 2 findings, any other exit refused as `scan failed`).
- Passing submissions are held in `proto-checks.json` (`state: reviewing`) and launch one read-only `factory-design-reviewer` agent with a one-time token (`proto-checks.json` keeps its SHA-256; the brief carries it, so this stops an author approving by habit, not a determined one). Clean reviews (and round 3 `not-clean`) register the version as `waiting` with `checks`; rounds 1–2 `not-clean` return findings to the author (`changes`); `protogate.tick` on `factory build` relaunches a dead/timed-out review once after 60 minutes and registers with `checks.review = "missing"` after a second failure.
- A `not-clean` review the author leaves unanswered for 24 h registers anyway with its open findings, so a dead author never hides a prototype from the owner. A detector run that prints nothing, or exits 2 with no finding, is a failed scan and never counts as clean.
- While a submission of a project is held, the PM starts no other prototype agent for that project (`proto_review`). Projects of kind `run` hold unrelated small work, so sharing one does not make two prototypes related.
- Every submission since the last registered version counts as a round, also one replaced before its verdict. A held submission is replaced, not registered, when the owner validated or sent back the version it follows, or a newer version came, during the review. It registers in the project it was submitted for, unless `proto link` moved the prototype during the review. A closed project still takes a prototype, as before the gate: the owner can add a feature to a finished project. A held page that changed makes the submission `failed`, with a build warning.
- The render check runs in the author's own page, so it catches mistakes, not a page built to cheat it. The design reviewer opens the page in a real browser for that.
- Product and global prototype rules live in `proto-rules/<product|all>.md` managed via `factory proto rules set/show`, printed by `factory proto context`, and included in the design reviewer brief.

## Inbox search and item links (f9, 2026-12-29)
Decided by the owner while validating the prototype:
- An item link is the path `/i/<id>` (d3702): Cloudflare Access keeps a path through its sign-in, while an address after `#` can be lost.
- Search matches item ids, prototype names, project names and item titles (d3703); titles are the weakest match.
- Search covers every tab (Waiting on me, snoozed, Delegated, Worker queue, Decisions) and every product, whatever pill is selected (d3704).
- A link to a snoozed or delegated item opens it in Focus, first, with a note (d3705). An answered one shows a read-only card; an unknown id says "No inbox item <id>".
- Only the owner may open an item link or use the search (answers 1 and 2 of the feature).

Chosen while building, not part of the validation:
- The server never puts an item in the answer to `/i/<id>`: the owner is redirected to the page with `?open=<id>` (the page drops it from the address and opens Focus); anyone else gets a 403 page naming nothing of the item. An answered item that only the decision log holds comes from `GET /api/inbox/item`, owner only.
- With several instances, `/i/<x>` stays the instance `x` when one has that id; otherwise `/i/a3702` is a link to an item of instance #1. Links to items of another instance are `/i/<instance>/i/<id>`.
- A search with one bare digit lists nothing: it would match almost every id.
- Prototype names come from the prototype the item's chip links (`plRefs`: its id, `Prototype <id> v<N>`, its case or `none_of`), so items in the decision log, which keeps no context, are found by id, project and title only.
