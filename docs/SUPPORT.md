# Support lanes

Support digest, support sweep, weekly bug summary and weekly outputs.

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
- **Publishing**: nothing is published anywhere; approved and edited items are stored in `~/.factory/support-outputs.json`. The dashboard's **Support outputs** view (`#/<product>/agents/team/content`, API-only via `GET/POST /api/support-outputs`) lists the items by kind tab with counts (defaulting to the kind with the most drafts) and a state filter (defaulting to open = draft + edited), and lets the owner approve, edit or discard each item.
