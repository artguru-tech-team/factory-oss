# Releases and merges

The release manager and the daily merge batch.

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
0 12 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release-2 --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan --later-cut >> $HOME/.factory/release.log 2>&1 # factory-release-2
0 11 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release-self --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan --only factory >> $HOME/.factory/release.log 2>&1 # factory-release-self
0 14 * * 1-5 /usr/bin/python3 $HOME/factory-live/bin/factory job run release-self-2 --every 1440 --grace 3000 -- /usr/bin/python3 $HOME/factory-live/bin/factory release plan --only factory >> $HOME/.factory/release.log 2>&1 # factory-release-self-2
```

The 07:30 run plans daily releases for all products except Factory. The 12:00 run (`--later-cut`) plans only products with `cuts_per_day` above 1, and waits while the factory's own 11:00 release is relayed or still open (that day has no second cut); other products keep their morning plan. Factory deploys last, in its own runs at 11:00 and 14:00 after other products' watch windows have ended.
Cron runs on server time (CET/CEST); in summer the 07:30 run is 06:30 Tunis.

### Commands

- `factory release plan [--only P] [--dry-run] [--later-cut]` — evaluate unreleased PRs and compute verdicts (`ship-all`, `cherry-pick`, `wait`; `solo-red` on the factory flow only). Outside the factory flow it cuts from the newest base commit whose CI ran and passed (a commit where no CI ran, or a green commit over one whose CI failed, does not count), among the newest 30. In live mode, relays actionable plans to product release threads. When a live product's plan is `wait` and its oldest waiting PR is older than 3 working days, the release thread (never the owner's inbox) gets at most one notice a day with the count and the reason; none while the product is paused or on hold, and none for a wait that ends by itself (nothing to release, a weekend, the Friday filter, today's release done or still open, a rollback hold). A plan closes any unanswered "Ship or hold" inbox item an older version filed. A plan that ships a red release (a red PR, or 4 or more yellows) says `Watch: 60 minutes`, and `release watch` runs at least 60 minutes for a product whose verdict today ships a red release.
- `factory release status [product] [--json]` — print release pause state, active holds, today's verdict, mode, journal, project, and lastStarted. Returns `{"paused": bool, "hold": {...}|null, "verdict": {"verdict": str, "ship": [...], "held": [...], "reasons": [...], "score": str, "baseSha": str|null}|null, "mode": "shadow"|"live"|null, "journal": [...], "project": str|null, "lastStarted": {...}|null}`.
- `factory release version <product> --sha S [--dry-run]` — for a product with `--semver`: tag `S` with the next `X.Y.Z` (from the highest published `X.Y.Z` release; `!:` or a `BREAKING CHANGE:` footer bumps major, minor before 1.0.0; `feat` bumps minor; else patch; first release `0.1.0`), create the GitHub release, post the version and PR titles to the Discord webhook stored in the `--discord-secret` secret (mentions disabled), then record it in `release.json` `versioned` (not in the journal). A failed post leaves it unrecorded: rerun, or the next version run, finishes it. Releases made any other way are never announced. One run per product at a time; `--sha` is a commit SHA. No new commits, or already recorded: does nothing.
- `factory release record <product> started|shipped|rolled-back|rollback-failed|held [--pr N ...] [--sha S] [--note TEXT]` — record a release lifecycle event. `rolled-back` sets a 24-hour hold; `rollback-failed` pauses the product.
- `factory release check <product> [--json]` — run health and signal checks for a product. Exits 0 on success, 3 on check failure, 1 on bad config.
- `factory release check-add <product> --name N --kind http|errors|business (--url U | --cmd "..." --baseline-cmd "...")` — register a health check URL or command-based signal.
- `factory release watch <product> --minutes N [--every 300] [--json]` — deterministic health and signal watch after release. Exits 0 on pass after N minutes, 3 on rollback (3 consecutive HTTP failures or 2 consecutive signal failures), 1 on bad config. An `errors` check fails when the count is over `max(5, 2 × baseline + 3 × √baseline)` (with `FACTORY_WATCH_MERGED` set to the merge time, `sweep count --baseline` is at least the errors of the hour before it, unless that time falls inside the judged window); a `business` check fails under half a baseline of 10 or more. After the window, watch takes at most 2 more samples; a check still failing then means rollback.
- `factory release product add <name> --repo owner/repo --flow release-branch|gitflow|pr|factory --project P [--base develop] [--head main] [--thread T] [--red-path G...] [--display-name N] [--color #RRGGBB] [--short ID] [--flow-label TEXT] [--comms-langs L...] [--comms-audiences A...] [--comms-internal-scopes S...] [--comms-feature-emails on|off] [--ci-workflow W] [--pr-cap N] [--cuts-per-day N]` — register a product for daily releases.
- `factory release product set <name> [--repo OWNER/REPO] [--thread T] [--mode shadow|live] [--red-path G...] [--yellow-path G...] [--display-name N] [--color #RRGGBB] [--short ID] [--flow-label TEXT] [--comms-langs L...] [--comms-audiences A...] [--comms-internal-scopes S...] [--comms-feature-emails on|off] [--ci-workflow W] [--pr-cap N] [--cuts-per-day N] [--semver|--no-semver] [--discord-secret NAME]` — update a product's release configuration. `--semver` turns on `release version`; `--discord-secret` names the secret holding its Discord webhook URL (empty clears). `--pr-cap` sets the most PRs in one cut (default 10). `--cuts-per-day` (default 1) lets the 12:00 plan run (`--later-cut`) cut again once the day's earlier cut has shipped (a rollback holds the product for 24 h). `--repo` moves a product to a new GitHub repo (OWNER/REPO). `--yellow-path` lists globs that yellow a built-in red risk (migration, money path, auth, infra) instead of red, unless the file is also in `--red-path`. The display flags drive the dashboard (name, colour, queue short id and flow text); a product is a release-comms product when it has a comms block (any `--comms-*` flag), and the dashboard lists products in the order they were added. `--comms-feature-emails off` (needs `--comms-langs`) sends no email per big PR: each one is announced in the weekly digest, and a digest holding one needs approval. When `--ci-workflow` is set, `ci_green` checks that specific GitHub Actions workflow instead of all check runs.
- `factory release unhold <product>` — lift a hold on a product after 24 hours have elapsed and the revert PR has landed on `develop`.
- `factory release override-ask <product>... --why TEXT` opens the one ask a day override accepts (a = release these products today). `factory release allow <product> --ask <id>` then skips the weekend wait and the Friday bug/fix filter for that product, today only (Africa/Tunis), when the owner answered that ask "a" today (no `by` field). One grant per product per ask. Every other gate still applies. `release status` shows it as `override`; the journal records `day-override`.
- `factory release pause [product]` / `factory release resume [product]` — pause or resume releases globally or for one product.

Key rules:
- Commits without a PR force cherry-pick.
- A plan ships the oldest PRs up to the cap whatever their colour (the factory flow is the exception below).
- Outside the factory flow, the plan cuts from the newest CI-green commit of the base branch (30 first parents), not the tip.
- The factory flow deploys all of main, so it never cherry-picks: it ships every PR at once (even past the yellow and PR-cap limits), ships a lone red PR solo, and waits on a `no-release` label, a Friday non-fix PR, a commit without a PR, or a red PR merged with others. That last case sends one urgent ask to release by hand.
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
