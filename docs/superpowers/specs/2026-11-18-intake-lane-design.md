# Intake lane design

Status: validated by the owner on 2026-11-18 after three prototype rounds. Sections 3 and 1 are
built in PRs #180 and #181 (stacked, not merged yet) and match that code; sections 2 and 4 are
built and match the code.
Where the build found the first draft wrong, this file now says what the code does.

## What it is

Two commands file bugs into the fix lane: the support sweep (section 1) and team chat intake
(section 3). A weekly read of the support chats (section 2) makes written items for the owner and
can file one more kind of issue (`regress`). A dashboard view (section 4) shows the weekly items.

All the issues carry the `intake` label and never the `factory` label. Auto-triage promotes them,
as it does for the error sweep, but only in lane repos at gate level 2 or higher, with
`fixlane.enabled`, board auto-promote on, a positive `fixlane.max_per_day` and a live dispatcher.
A repo named in `support.repos` or `intake.repos` that is not a lane repo keeps its issues in
`intake`.

Shared code: filing goes through `factory/sweep.py` (`ensure_labels` and `create_issue`, both take
extra labels; `list_source_issues` and `marker_map` (team chat intake) and `list_sweep_issues`, the two combined (support sweep); `marker`).
The support sweep and the weekly read also use `factory/digest.py`: `read_conversations`, `scrub`,
and `call_model` (takes a system prompt and a job name). Team chat intake reads no chats and calls
no model.

Slug and marker, shared by both commands: `<kebab>-<hash>`, where `<kebab>` is the title in
lowercase kebab case (at most 31 characters) and `<hash>` is the first 8 hex characters of the
SHA-1 of the title with case, spacing and punctuation ignored (`t-<hash>` when no latin letter or
digit remains). The marker line is `factory-sweep: <source>:<slug>`, always the last line of the body.

### 1. Support sweep (`factory support sweep`)

- Runs daily at 07:30 when `support.enabled` is true (default false). Reads the last
  `digest.days` (default 7) days of customer messages from the digest's Chatwoot source (customer
  messages only; agent replies are not read), scrubbed before the model.
- One model call groups bug-like chats into clusters: title, product key, chat ids, confidence,
  area (`money`, `auth`, `infra` or none). The prompt lists the open issue titles to reuse.
- A cluster needs `support.min_chats` (default 2, at least 2) chats; a smaller one is recorded as
  `watching` in `support.json` history. A cluster of at least `min_chats` chats also needs
  `min_chats` chats that no earlier cluster used, otherwise it is skipped as "shares chats with another cluster" (its
  chats stay free for later clusters): a second bug that shares a chat with the first waits for one more chat. `max_per_repo` bounds what a
  prompt-injected reply can file.
- Labels: `intake`, `source:support`, plus `needs-human:<area>` for the three areas. Body: chat
  count, product, confidence, up to 3 excerpts of at most 160 characters, then the marker line.
- Scrubbing (`digest.scrub`) replaces emails, phone numbers, digit runs of 6 or more, amounts and
  URLs with query strings. It does not remove names; the sweep also replaces any remaining URL in
  excerpts. Operator rule, not checked by code: `support.repos` points at private repos.
- Dedupe, in this order: (1) the chats that produced an issue are remembered per repo for 30 days
  (at most 200 entries); a cluster sharing at least 2 of its chats, and more than half of them, with
  one of those issues is that issue, whatever the model called it, unless that issue was fixed
  (closed as completed) longer ago than the chat window, which lets a regression through;
  (2) a marker match, or an open issue with the same normalized title. Open: skipped. Closed as not
  planned or with no reason: skipped as dismissed. Closed as completed: re-filed as "Regression of
  #N" only when closed longer ago than the chat window, otherwise reported as "closed recently"
  (chats carry no date, so chats from before the fix are still in the window).
- Cap: `support.max_per_repo` (default 5) new issues per repo per run; the rest are deferred.
- `--dry-run` (only when `support.enabled` is true; otherwise the command prints "support sweep
  disabled") reads the chats and no GitHub, prints the chat count and prompt size, makes no model
  call and files nothing. Enable the sweep first (this also arms the 07:30 run, so do it after 07:30), then dry-run it.
- The model call follows the digest's cost rules: it refuses without `llm.usd_per_mtok`, records
  its cost in history, and makes no call once the day's spend (digest, sweep and weekly outputs together) reaches
  `daily_cap_usd`. The sweep, the weekly outputs and the digest share that cap: each adds up the
  other two's spend today (a call that starts under the cap can still end above it). A model error, a cost cap, a Chatwoot read error or any failed filing or issue
  listing exits 1; the issues that were filed stay filed and the next run retries the rest.
- Product key to repo comes from config (`support.repos`), never from code.

### 2. Weekly bug summary (`factory support weekly`) and weekly outputs (`factory support outputs`)

Two separate Monday jobs run here: the weekly bug summary at Monday 08:00 (`factory support weekly`,
plain Python from GitHub `intake` issues, no model) and the weekly support outputs at Monday 08:15
(`factory support outputs run`, one model read of the last `digest.days` days of customer chats from
Chatwoot).

Four output kinds are built, each switched on or off in config (`support.outputs.kinds.<kind>`, with
`support.outputs.enabled` as the job switch, default `false`):

| Item | Default | Status | What it is |
|---|---|---|---|
| `content` | on | built | Content ideas: `title`, `format` (`post`\|`video`\|`email`), `hook` (customers' own words, short; main field for `edit`) |
| `faq` | on | built | Sales FAQ: `title`/`question`, `answer` (draft answer for sales; main field for `edit`, keeps line breaks up to 600 chars) |
| `battle` | on | built | Sales battle cards: `title`, `type` (`competitor`\|`objection`), `counter` (main field for `edit`), `proof_needed` |
| `help` | on | built | Help center gaps: `title`, `article_outline`, `bot_reply` (main field for `edit`) |
| `roadmap` | — | not built | Not built here: the product manager's `factory pm signals` already maps support asks to roadmap rows |
| `regress` | — | not built | Not built yet: its release source, comparison windows and thresholds are decided when it is built, and it needs chat dates |

- Each built item needs at least `support.min_chats` (default 2) chats behind it and is capped at 10
  items per kind per run. Its id is `<kind>-<8 hex of sha1 of intake.normalize(title)>`.
- Each item starts as `draft`. States: `draft`, `approved`, `edited`, `discarded`. Existing
  non-discarded item titles are listed in the prompt so the model reuses them. Dedupe is by id: an
  existing item keeps its state and edited text (only `chats` and `updated_at` change), and a
  `discarded` id is never re-suggested. At most 200 items are kept in `~/.factory/support-outputs.json`
  (discarded items go first, then untouched drafts, then approved and edited ones; the id of a
  discarded item is kept apart, so it is never suggested again).
- An item whose text matches the scrub amount pattern or the words `fee`, `price`, `payout` or
  `days` (case-insensitive), or that carries customer words (`hook`, or any other field
  that copies a chat), gets `owner-approval` in `flags`. Nothing is published automatically; `approve` prints when
  an item carries `owner-approval` flags.
- CLI: `factory support outputs run [--dry-run] [--force] [--json]`, `list [--state ...] [--kind ...]`,
  `approve <id>`, `edit <id> --text "<new text>"`, `discard <id>`. One run at a time under
  `support-outputs.lock`; one run per ISO week unless `--force`.
- The weekly bug analysis (`factory support weekly`) is computed from GitHub `intake` issues with no model.
  It computes opened (created in the week), closed (closed in the week), open now, oldest open (age in days and issue number),
  median days from created to closed for issues closed in the week, opened by repo, opened by source (`source:*` label, `manual` when none),
  and top 5 recurring titles (grouped by normalized title, comparing count this week against last week and `new` / `up` / `down`),
  each for this week and last week. Median time to triage is not built because it needs issue events.
- Monday 08:00 `factory support weekly` files one information item (kind `applied`) in the owner inbox per ISO week.
- The model call in `factory support outputs run` follows the cost rules of section 1: it refuses without
  `llm.usd_per_mtok`, records `cost_usd` in `support.json` `outputs.history` (including for a paid reply that
  fails validation), and checks today's spend across `digest.json` `history`, `support.json` `history`, and
  `support.json` `outputs.history` against `daily_cap_usd`.
- Output state lives in `~/.factory/support-outputs.json` through `factory/store.py`.

### 3. Team chat intake (`factory intake check`, `factory intake file`)

An agent sits in the team's WhatsApp and Telegram groups. It talks the bug through with the team
and files it through these commands. It never answers customers. Draft handling (ask at most 3
times; after the third unanswered question keep the draft 24 hours, then drop it) is the agent's job
and lives in `skills/intake/SKILL.md`.

- Required: a title of at least 8 characters, a product key from `intake.json` `repos`, a
  `https://jam.dev/c/<id>` recording (query and fragment are stripped; other recording links are
  refused with "record it again with Jam"), and 2 or more numbered steps starting at `1.` and `2.`
  (`1)` also works; steps typed on one line are split on the next number in sequence).
- A reporter who cannot record can file with `--no-recording`: the issue gets the `needs-recording`
  label. Triage does not list it, `factory board promote` refuses it (409) and `fixlane run` does
  not pick it, until `--join` adds a recording and removes the label.
- Open `source:team-chat` issues in the product's repo are read first. A match by marker or by
  normalized title is returned as a duplicate candidate and nothing is filed until the caller
  passes `--new` (file anyway) or `--join <number>`. `<number>` must be one of the listed
  duplicates, and `--join` needs `--jam`. It comments the recording and steps on that issue, adds
  the money label when money words appear, and removes `needs-recording`. `--new` and `--join`
  cannot be combined. `factory intake check` runs the same checks and the duplicate read and files
  nothing; it answers `{ok, missing, problems, duplicates}`.
- Money words (payout, withdraw, balance, refund, invoice) anywhere in the title or steps, as
  substrings, add the `needs-human:` label with the area `money` (a label named as in section 1).
- Labels: `intake`, `source:team-chat`, plus the above. Marker `factory-sweep: team-chat:<slug>`.
  The board shows `source:team-chat` as "Team chat" (added with section 1).
- Optional enrichment: when `intake.json` `jam_read` (a JSON list of strings, the command with its
  arguments) is set, it runs with the jam URL as its last argument for at most 10 seconds and must
  print `{"console_errors": [...], "failed_requests": [...]}`. Up to 5 of each go into the body.
  Off when null. A failure there never blocks filing.
- A GitHub failure exits non-zero with one line; the agent keeps the draft and retries.

### 4. Dashboard view (built)

A view of the weekly items (`#/<product>/support-outputs`, API-only via `GET /api/support-outputs` and `POST /api/support-outputs`) with kind tabs and counts, a state filter (defaulting to open = `draft` + `edited`), and approve, edit and discard per item, as in the prototype. CLI first:
`factory support outputs list|approve|edit|discard` ship with section 2, so agents operate it
without the page.

## Not in this build

- Keyword fallback when the model fails (the run stops and says why).
- Customer quotes and churn signals (they need a consent rule first).
- Publishing to a content queue or sales page: approved items are stored, a later step moves them.
- Dedupe across sources: the same bug filed by the sweep and from team chat is two issues; triage
  closes exact duplicates.

## Public rules

Everything here is public: no names, real domains, real repos or customer text. Tests use `acme/app`,
`example.com` and invented chats. Instance values live in config.
